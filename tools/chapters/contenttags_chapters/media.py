"""ffprobe/ffmpeg wrappers, the output check and the atomic swap."""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .chapters import DURATION_TOLERANCE_MS, MARKER_KEY, MARKER_VALUE, Chapter, same_chapters, to_ffmetadata

CHAPTER_TRACK_TAG = "text"
"""ffmpeg's MP4 muxer stores a copy of the chapters as a data stream with this codec tag."""


class MediaError(Exception):
    pass


@dataclass
class Stream:
    kind: str
    codec: str
    tag: str


@dataclass
class Probe:
    duration_ms: int
    streams: list[Stream]
    chapters: list[Chapter]
    tags: dict[str, str]
    packets: list[int] | None = None
    """Packets read per stream (same order as streams), when probed with count_packets."""

    @property
    def has_marker(self) -> bool:
        return self.tags.get(MARKER_KEY) == MARKER_VALUE


def _tail(text: str, lines: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-lines:])


def probe(path: Path, count_packets: bool = False) -> Probe:
    """count_packets reads the whole file, which catches truncated media data that the header hides."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", *(["-count_packets"] if count_packets else []),
         "-show_format", "-show_streams", "-show_chapters", "-of", "json", str(path)],
        check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise MediaError(f"ffprobe failed: {_tail(result.stderr) or result.returncode}")
    try:
        data = json.loads(result.stdout)
        fmt = data["format"]
        return Probe(
            duration_ms=round(float(fmt["duration"]) * 1000),
            streams=[Stream(s.get("codec_type", "unknown"), s.get("codec_name", "unknown"), s.get("codec_tag_string", ""))
                     for s in data.get("streams", [])],
            chapters=[Chapter(round(float(c["start_time"]) * 1000), c.get("tags", {}).get("title", ""))
                      for c in data.get("chapters", [])],
            tags=dict(fmt.get("tags", {})),
            packets=[int(s.get("nb_read_packets", -1)) for s in data.get("streams", [])] if count_packets else None,
        )
    except (ValueError, KeyError, TypeError) as err:
        raise MediaError(f"ffprobe output unreadable: {err}") from None


def write_chapters(src: Path, dst: Path, chapters: list[Chapter], duration_ms: int) -> None:
    """Copies src's streams (no re-encoding) to dst with exactly these chapters and the marker."""
    meta = dst.with_suffix(".ffmeta")
    meta.write_text(to_ffmetadata(chapters, duration_ms), encoding="utf-8")
    try:
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-f", "ffmetadata", "-i", str(meta),
             "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0", "-map_chapters", "1",
             "-metadata", f"{MARKER_KEY}={MARKER_VALUE}", "-c", "copy",
             "-movflags", "+faststart+use_metadata_tags", str(dst)],
            check=False, capture_output=True, text=True)
    finally:
        meta.unlink(missing_ok=True)
    if result.returncode != 0:
        dst.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg failed: {_tail(result.stderr) or result.returncode}")


def check_output(original: Probe, new: Probe, desired: list[Chapter]) -> list[str]:
    """Why new must not replace original; empty when it's fine."""
    problems = []
    if abs(new.duration_ms - original.duration_ms) > DURATION_TOLERANCE_MS:
        problems.append(f"duration {original.duration_ms} ms became {new.duration_ms} ms")
    before = [(s.kind, s.codec) for s in original.streams if s.kind != "data"]
    after = [(s.kind, s.codec) for s in new.streams if s.kind != "data"]
    if before != after:
        problems.append(f"streams {before} became {after}")
    if original.packets is not None and new.packets is not None:
        counts_before = [n for s, n in zip(original.streams, original.packets) if s.kind != "data"]
        counts_after = [n for s, n in zip(new.streams, new.packets) if s.kind != "data"]
        if counts_before != counts_after:
            problems.append(f"packet counts {counts_before} became {counts_after}")
    if any(s.tag != CHAPTER_TRACK_TAG for s in new.streams if s.kind == "data"):
        problems.append("unexpected data stream in output")
    if not same_chapters(new.chapters, desired):
        problems.append("chapters don't match what was written")
    if not new.has_marker:
        problems.append("marker missing")
    return problems


SELINUX_XATTR = "security.selinux"


def _copy_selinux_label(source: Path, dest: Path) -> None:
    """The Jellyfin container may only read files labelled like the library's (container_file_t);
    a file made in the scratch folder has the home folder's label, and a rename keeps it."""
    try:
        label = os.getxattr(source, SELINUX_XATTR)
    except OSError as err:
        if err.errno in (errno.ENOTSUP, errno.ENODATA):
            return
        raise
    os.setxattr(dest, SELINUX_XATTR, label)
    if os.getxattr(dest, SELINUX_XATTR) != label:
        raise MediaError("couldn't copy the SELinux label")


def _fsync(path: Path, flags: int = os.O_RDONLY) -> None:
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_file(new: Path, target: Path, probed: os.stat_result) -> None:
    """Atomically puts new in target's place, keeping target's permissions and SELinux label,
    unless target changed. new is on disk before the rename, and the rename before returning."""
    now = target.stat()
    if (now.st_size, now.st_mtime_ns, now.st_ino) != (probed.st_size, probed.st_mtime_ns, probed.st_ino):
        raise MediaError("changed during run")
    os.chmod(new, stat.S_IMODE(now.st_mode))
    _copy_selinux_label(target, new)
    _fsync(new)
    os.replace(new, target)
    _fsync(target.parent, os.O_RDONLY | os.O_DIRECTORY)
