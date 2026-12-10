"""One run: rebuild every tag set's supercut video and sync the Tag Supercuts library."""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .chapters import Moment
from .jellyfin import (
    DEFAULT_ENV_FILE, ApiError, Item, JellyfinClient, Settings, SettingsError, is_in, load_settings, map_path, unmap_path,
)
from .media import SELINUX_XATTR, MediaError, probe
from .run import RunLocked, _device, _run_lock
from .store import read_moments
from .supercut_media import (
    CPU, NVENC, Profile, check_encoder, check_supercut, encode_clip, has_supercut_marker, install, join_clips,
)
from .supercut_plan import (
    Clip, Source, clock, parse_key, plan_clips, set_title, supercut_chapters, supercut_sets, unreadable_keys,
)

STATUSES = ("rewritten", "would write", "removed", "would remove", "left alone", "failed")
SCRATCH_PREFIX = "supercut-"
CONTAINER_LABEL = b"container_file_t"
SYNC_TIMEOUT_S = 120
SYNC_POLL_S = 2
MAX_NAME_BYTES = 200


class SupercutsNotReady(Exception):
    pass


@dataclass
class TagOutcome:
    tag: str
    status: str
    detail: str = ""
    clips: int = 0
    length_ms: int = 0


def _print(outcome: TagOutcome, out: TextIO) -> None:
    line = f"{outcome.status:<12}  {outcome.tag}"
    if outcome.clips:
        line += f"  ({outcome.clips} clips, {clock(outcome.length_ms)})"
    if outcome.detail:
        line += f" — {outcome.detail}"
    print(line, file=out, flush=True)


def _source(settings: Settings, item_id: str, item: Item | None) -> tuple[Source | None, str]:
    """The readable source, or None and why not."""
    if item is None:
        return None, "not in Jellyfin"
    host = map_path(item.path, settings.path_map)
    if host is None:
        return None, f"path outside the library folders ({item.path})"
    if host.suffix.lower() != ".mp4":
        return None, "not an MP4"
    if not host.is_file():
        return None, f"file missing on the host ({host})"
    try:
        probed = probe(host)
    except MediaError as err:
        return None, str(err)
    if not any(s.kind == "audio" for s in probed.streams):
        return None, "no audio stream"
    return Source(item_id, item.name, host, probed.duration_ms), ""


def _label_ok(folder: Path) -> bool:
    try:
        return CONTAINER_LABEL in os.getxattr(folder, SELINUX_XATTR)
    except OSError as err:
        if err.errno in (errno.ENOTSUP, errno.ENODATA):
            return True  # no SELinux here
        raise


def _check_ready(settings: Settings, profile: Profile, require_container_label: bool) -> None:
    cuts = settings.supercuts_dir
    if not cuts.is_dir():
        raise SupercutsNotReady(f"supercuts folder {cuts} doesn't exist (create it and mount it into the container)")
    if require_container_label and not _label_ok(cuts):
        raise SupercutsNotReady(f"supercuts folder {cuts} isn't labelled container_file_t "
                                "(mount it with :z and restart the server)")
    if _device(settings.tmp_dir) != cuts.stat().st_dev:
        raise SupercutsNotReady(f"scratch folder {settings.tmp_dir} is on another filesystem than {cuts}")
    try:
        check_encoder(profile)
    except MediaError as err:
        raise SupercutsNotReady(f"{err} (use --cpu to encode without the GPU, much slower)") from None


def _build(tag: str, clips: list[Clip], settings: Settings, profile: Profile, out: TextIO) -> TagOutcome:
    work = settings.tmp_dir / f"{SCRATCH_PREFIX}{tag}"
    try:
        work.mkdir(mode=0o700, parents=True)
        parts, durations = [], []
        for index, clip in enumerate(clips, 1):
            print(f"  clip {index}/{len(clips)}  {clip.source.name} {clock(clip.moment_ms)}", file=out, flush=True)
            part = work / f"part{index:04}.mp4"
            durations.append(encode_clip(clip, part, profile))
            parts.append(part)
        chapters = supercut_chapters(clips, durations)
        joined = work / f"{tag}.mp4"
        join_clips(parts, chapters, set_title(tag), joined)
        problems = check_supercut(joined, chapters, sum(durations))
        if problems:
            return TagOutcome(tag, "failed", "check failed: " + "; ".join(problems), len(clips))
        install(joined, settings.supercuts_dir / f"{tag}.mp4")
        return TagOutcome(tag, "rewritten", "", len(clips), sum(durations))
    except (MediaError, OSError) as err:
        return TagOutcome(tag, "failed", str(err), len(clips))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _sync(settings: Settings, client: JellyfinClient, rewritten: list[str], removed: list[str], out: TextIO) -> bool:
    """Scans the library and waits until it lists every rewritten file and none of the removed ones, then
    re-reads each rewritten file it lists (FullRefresh: a scan alone may drop a replaced file's chapters).
    Files this run didn't touch are not waited for: Jellyfin never lists some names (extras like x_sample.mp4).
    True when something went wrong."""
    container = unmap_path(settings.supercuts_dir, settings.path_map)
    if container is None:
        print(f"sync failed: {settings.supercuts_dir} isn't in CHAPTERS_PATH_MAP", file=out)
        return True
    want = {f"{container}/{tag}.mp4": tag for tag in rewritten}
    gone = {f"{container}/{tag}.mp4" for tag in removed}
    failed = False
    try:
        library = client.library_id(container)
        if library is None:
            print(f"sync failed: no Jellyfin library has the folder {container}", file=out)
            return True
        client.scan()
        deadline = time.monotonic() + SYNC_TIMEOUT_S
        while True:
            children = client.children(library)
            missing = [want[p] for p in want if p not in children]
            lingering = sorted(p.rsplit("/", 1)[1] for p in gone if p in children)
            if not missing and not lingering:
                break
            if time.monotonic() > deadline:
                print(f"sync failed: after {SYNC_TIMEOUT_S} s Jellyfin still "
                      + "; ".join(filter(None, [missing and "doesn't list " + ", ".join(missing),
                                                lingering and "lists removed " + ", ".join(lingering)])), file=out)
                failed = True
                break
            time.sleep(SYNC_POLL_S)
        for path, tag in want.items():
            if path in children:
                client.refresh(children[path].id)
    except ApiError as err:
        print(f"sync failed: {err}", file=out)
        return True
    return failed


def run(settings: Settings, client: JellyfinClient, *, dry_run: bool = False, refresh: bool = True,
        only: str | None = None, profile: Profile = NVENC, require_container_label: bool = True,
        out: TextIO | None = None) -> tuple[list[TagOutcome], bool]:
    """Returns the tags' outcomes and whether syncing Jellyfin failed. Raises ApiError (before touching any file)
    when Jellyfin can't be asked for the videos' paths, SupercutsNotReady before any encode."""
    out = out or sys.stdout
    all_moments = read_moments(settings.db_path)
    items = client.items(sorted(all_moments))

    moments: dict[str, list[Moment]] = {}
    ignored = gone = 0
    for item_id, item_moments in all_moments.items():
        item = items.get(item_id)
        host = map_path(item.path, settings.path_map) if item else None
        if item is None:
            gone += len(item_moments)  # the Tags tab hides these, so they can't be untagged: treat as untagged
        elif host is not None and is_in(host, settings.supercuts_dir):
            ignored += len(item_moments)
        else:
            moments[item_id] = item_moments
    if ignored:
        print(f"ignored: {ignored} moment(s) in the supercuts folder", file=out)
    if gone:
        print(f"ignored: {gone} moment(s) on videos Jellyfin no longer has", file=out)

    sources: dict[str, Source] = {}
    unreadable: dict[str, str] = {}
    for item_id in sorted(moments, key=lambda i: (items[i].name.lower() if i in items else "", i)):
        source, why = _source(settings, item_id, items.get(item_id))
        if source:
            sources[item_id] = source
        else:
            name = items[item_id].name if item_id in items else item_id
            unreadable[item_id] = name
            print(f"unreadable    {name} — {why}", file=out)

    sets = supercut_sets(moments)
    clips = plan_clips(moments, sources, sets)
    blocked = unreadable_keys(moments, set(unreadable), sets)
    tags = sorted(set(clips) | blocked)
    if only is not None:
        if only not in tags:
            return [], False
        tags = [only]

    if not dry_run:
        _check_ready(settings, profile, require_container_label)

    outcomes: list[TagOutcome] = []
    with contextlib.nullcontext() if dry_run else _run_lock(settings.tmp_dir):
        if not dry_run:
            for leftover in settings.tmp_dir.glob(f"{SCRATCH_PREFIX}*"):
                shutil.rmtree(leftover, ignore_errors=True)
        for tag in tags:
            tag_clips = clips.get(tag, [])
            planned_ms = sum(c.end_ms - c.start_ms for c in tag_clips)
            name_bytes = len(f"{tag}.mp4".encode())
            if name_bytes > MAX_NAME_BYTES:
                outcome = TagOutcome(tag, "failed", f"name too long ({name_bytes} bytes, max {MAX_NAME_BYTES})",
                                     len(tag_clips))
            elif tag in blocked:
                names = sorted({unreadable[i] for i in unreadable if tag in unreadable_keys(moments, {i}, sets)})
                outcome = TagOutcome(tag, "failed", "source unreadable: " + ", ".join(names), len(tag_clips))
            elif dry_run:
                outcome = TagOutcome(tag, "would write", "", len(tag_clips), planned_ms)
                _print(outcome, out)
                for clip in tag_clips:
                    print(f"    {clip.source.name}  {clock(clip.start_ms)}–{clock(clip.end_ms)}", file=out)
                outcomes.append(outcome)
                continue
            else:
                print(f"building      {tag}  ({len(tag_clips)} clips, {clock(planned_ms)})", file=out, flush=True)
                outcome = _build(tag, tag_clips, settings, profile, out)
            _print(outcome, out)
            outcomes.append(outcome)

        if only is None and settings.supercuts_dir.is_dir():
            stale = [p for p in sorted(settings.supercuts_dir.glob("*.mp4")) if p.stem not in tags]
            if stale and unreadable:
                print(f"not removing {len(stale)} old supercut(s) while a source is unreadable", file=out)
            for path in [] if unreadable else stale:
                if not has_supercut_marker(path):
                    outcome = TagOutcome(path.stem, "left alone", "not written by this tool")
                elif dry_run:
                    outcome = TagOutcome(path.stem, "would remove")
                else:
                    path.unlink()
                    outcome = TagOutcome(path.stem, "removed")
                _print(outcome, out)
                outcomes.append(outcome)

    sync_failed = False
    changed = [o for o in outcomes if o.status in ("rewritten", "removed")]
    if refresh and not dry_run and changed:
        sync_failed = _sync(settings, client, [o.tag for o in changed if o.status == "rewritten"],
                            [o.tag for o in changed if o.status == "removed"], out)

    counts = ", ".join(f"{sum(o.status == s for o in outcomes)} {s}" for s in STATUSES)
    total = sum(o.length_ms for o in outcomes)
    print(f"\n{len(outcomes)} tag(s): {counts}; total length {clock(total)}", file=out)
    return outcomes, sync_failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m contenttags_chapters.supercuts",
        description="Build one video per tag and tag set from its tagged moments, then sync the Tag Supercuts library.")
    parser.add_argument("--dry-run", action="store_true", help="show each tag's clips; change nothing")
    parser.add_argument("--no-refresh", action="store_true", help="write files but don't tell Jellyfin")
    parser.add_argument("--only", metavar="TAG", help="build just this tag or set, e.g. a+b (removes nothing)")
    parser.add_argument("--cpu", action="store_true", help="encode with libx264 instead of the GPU (much slower)")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help=f"settings file (default {DEFAULT_ENV_FILE})")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.env_file)
        client = JellyfinClient(settings.url, settings.api_key)
        outcomes, sync_failed = run(settings, client, dry_run=args.dry_run, refresh=not args.no_refresh,
                                    only=parse_key(args.only) if args.only else None, profile=CPU if args.cpu else NVENC)
    except (SettingsError, ApiError, RunLocked, SupercutsNotReady, OSError, sqlite3.Error) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.only and not outcomes:
        print(f"error: no tag with moments matches {args.only!r}", file=sys.stderr)
        return 2
    return 1 if sync_failed or any(o.status == "failed" for o in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
