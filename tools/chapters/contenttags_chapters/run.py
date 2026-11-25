"""One run: make every tagged video's chapters match the tag database."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TextIO

from .chapters import Chapter, Moment, classify, plan_chapters
from .jellyfin import DEFAULT_ENV_FILE, ApiError, Item, JellyfinClient, Settings, SettingsError, is_in, load_settings, map_path
from .media import MediaError, check_output, probe, replace_file, write_chapters
from .store import read_moments

STATUSES = ("rewritten", "unchanged", "would write", "skipped", "failed")


class RunLocked(Exception):
    pass


@contextlib.contextmanager
def _run_lock(tmp_dir: Path):
    """One writing run at a time: two runs sharing scratch files could swap a half-written file in."""
    tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(tmp_dir / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunLocked(f"another run is in progress (lock held on {tmp_dir / '.lock'})") from None
        yield


@dataclass
class Outcome:
    item_id: str
    name: str
    status: str
    detail: str = ""
    chapters: int = 0
    refresh_failed: bool = False


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def _device(path: Path) -> int:
    """The filesystem of path, or of its nearest existing parent (the scratch folder may not exist yet)."""
    while not path.exists():
        path = path.parent
    return path.stat().st_dev


def _matches(only: str, item_id: str, item: Item | None) -> bool:
    return only == item_id or (item is not None and PurePosixPath(item.path).name == only)


def _print(outcome: Outcome, out: TextIO, chapters: list[Chapter] | None = None) -> None:
    line = f"{outcome.status:<11}  {outcome.name}"
    if outcome.chapters:
        line += f"  ({outcome.chapters} chapters)"
    if outcome.detail:
        line += f" — {outcome.detail}"
    print(line, file=out, flush=True)
    for chapter in chapters or []:
        print(f"    {_clock(chapter.start_ms)}  {chapter.title}", file=out)


def _one(settings: Settings, client: JellyfinClient, item_id: str, item: Item | None, moments: list[Moment],
         dry_run: bool, refresh: bool, out: TextIO) -> Outcome:
    name = item.name if item else item_id
    if item is None:
        return Outcome(item_id, name, "skipped", "not in Jellyfin")
    host = map_path(item.path, settings.path_map)
    if host is None:
        return Outcome(item_id, name, "skipped", f"path outside the library folders ({item.path})")
    if is_in(host, settings.supercuts_dir):
        return Outcome(item_id, name, "skipped", "in the supercuts folder")
    if host.suffix.lower() != ".mp4":
        return Outcome(item_id, name, "skipped", "not an MP4")
    if not host.is_file():
        return Outcome(item_id, name, "skipped", f"file missing on the host ({host})")
    if _device(settings.tmp_dir) != host.parent.stat().st_dev:
        return Outcome(item_id, name, "skipped", f"scratch folder {settings.tmp_dir} is on another filesystem")

    scratch = settings.tmp_dir / f"{item_id}.mp4"
    try:
        probed = host.stat()
        original = probe(host)
        desired, late = plan_chapters(moments, original.duration_ms)
        notes = [f"{len(late)} moment(s) past the end skipped"] if late else []
        action = classify(original.has_marker, original.chapters, desired)
        if action == "foreign":
            return Outcome(item_id, name, "skipped", "has chapters this tool didn't write")
        if action == "unchanged":
            return Outcome(item_id, name, "unchanged", "; ".join(notes), len(desired))
        if dry_run:
            outcome = Outcome(item_id, name, "would write", "; ".join(notes), len(desired))
            _print(outcome, out, desired)
            return outcome

        settings.tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_chapters(host, scratch, desired, original.duration_ms)
        problems = check_output(probe(host, count_packets=True), probe(scratch, count_packets=True), desired)
        if problems:
            scratch.unlink(missing_ok=True)
            return Outcome(item_id, name, "failed", "check failed: " + "; ".join(problems))
        replace_file(scratch, host, probed)
    except (MediaError, OSError) as err:
        scratch.unlink(missing_ok=True)
        return Outcome(item_id, name, "failed", str(err))

    outcome = Outcome(item_id, name, "rewritten", "", len(desired))
    if refresh:
        try:
            client.refresh(item_id)
        except ApiError as err:
            notes.append(f"refresh failed: {err}")
            outcome.refresh_failed = True
    outcome.detail = "; ".join(notes)
    return outcome


def run(settings: Settings, client: JellyfinClient, *, dry_run: bool = False, refresh: bool = True,
        only: str | None = None, out: TextIO | None = None) -> list[Outcome]:
    """Raises ApiError (before touching any file) when Jellyfin can't be asked for the videos' paths."""
    out = out or sys.stdout
    moments = read_moments(settings.db_path)
    items = client.items(sorted(moments))
    ids = [i for i in moments if only is None or _matches(only, i, items.get(i))]
    ids.sort(key=lambda i: (items[i].name.lower() if i in items else "", i))

    outcomes = []
    with contextlib.nullcontext() if dry_run else _run_lock(settings.tmp_dir):
        for item_id in ids:
            outcome = _one(settings, client, item_id, items.get(item_id), moments[item_id], dry_run, refresh, out)
            if outcome.status != "would write":
                _print(outcome, out)
            outcomes.append(outcome)
    counts = ", ".join(f"{sum(o.status == s for o in outcomes)} {s}" for s in STATUSES)
    print(f"\n{len(outcomes)} video(s): {counts}", file=out)
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m contenttags_chapters",
        description="Write tagged moments into the videos' MP4 files as chapters, then refresh them in Jellyfin.")
    parser.add_argument("--dry-run", action="store_true", help="show the chapters each video would get; change nothing")
    parser.add_argument("--no-refresh", action="store_true", help="rewrite files but don't ask Jellyfin to refresh them")
    parser.add_argument("--only", metavar="ITEM_ID_OR_FILE_NAME", help="limit the run to one video")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help=f"settings file (default {DEFAULT_ENV_FILE})")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.env_file)
        client = JellyfinClient(settings.url, settings.api_key)
        outcomes = run(settings, client, dry_run=args.dry_run, refresh=not args.no_refresh, only=args.only)
    except (SettingsError, ApiError, RunLocked) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.only and not outcomes:
        print(f"error: no tagged video matches {args.only!r}", file=sys.stderr)
        return 2
    return 1 if any(o.status == "failed" or o.refresh_failed for o in outcomes) else 0
