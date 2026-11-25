"""Tiny generated MP4s for the media tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

from contenttags_chapters.chapters import Chapter, to_ffmetadata


def make_mp4(path: Path, seconds: int = 10, *, hint: bool = False, chapters: list[Chapter] | None = None,
             audio_first: bool = False, size: str = "160x120", rate: int = 10, sample_rate: int = 44100,
             audio: bool = True, audio_seconds: int | None = None) -> Path:
    """A test-pattern video with a tone and a title tag; hint adds RTP hint tracks; chapters are
    written without the tool's marker (a "foreign" file)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=d={seconds}:s={size}:r={rate}",
           "-f", "lavfi", "-i", f"sine=d={audio_seconds or seconds}:sample_rate={sample_rate}"]
    meta = path.with_name(path.name + ".fixture.ffmeta")
    if chapters:
        meta.write_text(to_ffmetadata(chapters, seconds * 1000))
        cmd += ["-f", "ffmetadata", "-i", str(meta), "-map_chapters", "2"]
    if audio:
        cmd += ["-map", "1" if audio_first else "0", "-map", "0" if audio_first else "1"]
    else:
        cmd += ["-map", "0"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-metadata", "title=Fixture"]
    if audio_seconds is None:
        cmd.append("-shortest")
    if hint:
        cmd += ["-movflags", "+rtphint"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True, capture_output=True)
    meta.unlink(missing_ok=True)
    return path


def top_level_boxes(path: Path) -> list[str]:
    """The MP4's top-level box types in file order."""
    boxes = []
    with path.open("rb") as f:
        while header := f.read(8):
            size, kind = int.from_bytes(header[:4], "big"), header[4:].decode("latin-1")
            boxes.append(kind)
            if size == 1:
                size = int.from_bytes(f.read(8), "big") - 8
            elif size == 0:
                break
            f.seek(size - 8, 1)
    return boxes
