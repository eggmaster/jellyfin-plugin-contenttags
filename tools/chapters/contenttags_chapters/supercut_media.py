"""Supercut encoding: each clip re-encoded to one format, then joined by stream copy with chapters."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .chapters import Chapter, same_chapters, to_ffmetadata
from .media import MediaError, _copy_selinux_label, _fsync, _tail, probe
from .supercut_plan import Clip

SUPERCUT_MARKER_KEY = "content_tags_supercut"
SUPERCUT_MARKER_VALUE = "1"
AUDIO_RATE = 48000
SYNC_TOLERANCE_MS = 100


@dataclass(frozen=True)
class Profile:
    encoder: str
    width: int = 1920
    height: int = 1080
    fps: int = 30


NVENC = Profile("h264_nvenc")
CPU = Profile("libx264")

_ENCODER_ARGS = {
    "h264_nvenc": ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-profile:v", "high"],
    "libx264": ["-preset", "veryfast", "-crf", "20", "-profile:v", "high"],
}


def _ffmpeg(args: list[str], what: str) -> None:
    result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise MediaError(f"{what} failed: {_tail(result.stderr) or result.returncode}")


def _video_args(profile: Profile) -> list[str]:
    return ["-c:v", profile.encoder, *_ENCODER_ARGS.get(profile.encoder, []), "-g", str(profile.fps * 2),
            "-pix_fmt", "yuv420p"]


def check_encoder(profile: Profile) -> None:
    """A 1 s test encode: NVENC can be listed by ffmpeg yet unusable (no GPU access, driver mismatch)."""
    try:
        _ffmpeg(["-f", "lavfi", "-i", f"testsrc=d=1:s=256x144:r={profile.fps}", *_video_args(profile), "-f", "null", "-"],
                "test encode")
    except MediaError as err:
        raise MediaError(f"{profile.encoder} isn't usable: {err}") from None


def encode_clip(clip: Clip, dst: Path, profile: Profile) -> int:
    """Encodes the clip to dst in the common format; returns dst's probed duration in ms."""
    if not any(s.kind == "audio" for s in probe(clip.source.path).streams):
        raise MediaError(f"{clip.source.name}: no audio stream")
    w, h, length = profile.width, profile.height, f"{(clip.end_ms - clip.start_ms) / 1000:.3f}"
    video_filter = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                    f"setsar=1,fps={profile.fps},tpad=stop_mode=clone:stop=-1,format=yuv420p")
    try:
        _ffmpeg(["-ss", f"{clip.start_ms / 1000:.3f}", "-i", str(clip.source.path), "-t", length,
                 "-map", "0:v:0", "-map", "0:a:0", "-vf", video_filter,
                 "-af", f"aresample={AUDIO_RATE}:async=1,apad", "-ac", "2", "-ar", str(AUDIO_RATE),
                 *_video_args(profile), "-c:a", "aac", "-b:a", "192k",
                 "-map_metadata", "-1", "-map_chapters", "-1", "-t", length, str(dst)],
                f"encoding {clip.source.name}")
        return probe(dst).duration_ms
    except MediaError:
        dst.unlink(missing_ok=True)
        raise


def join_clips(parts: list[Path], chapters: list[Chapter], title: str, dst: Path) -> None:
    """Joins identically encoded parts without re-encoding, with these chapters, a title and the marker."""
    listing, meta = dst.with_suffix(".concat"), dst.with_suffix(".ffmeta")
    listing.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8")
    total = sum(probe(p).duration_ms for p in parts)
    meta.write_text(to_ffmetadata(chapters, total), encoding="utf-8")
    try:
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-f", "ffmetadata", "-i", str(meta),
                 "-map", "0", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
                 "-metadata", f"title={title}", "-metadata", f"{SUPERCUT_MARKER_KEY}={SUPERCUT_MARKER_VALUE}",
                 "-movflags", "+faststart+use_metadata_tags", str(dst)], "joining")
    except MediaError:
        dst.unlink(missing_ok=True)
        raise
    finally:
        listing.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)


def _stream_durations_ms(path: Path) -> dict[str, float]:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json",
                             str(path)], check=False, capture_output=True, text=True)
    try:
        return {s["codec_type"]: float(s["duration"]) * 1000 for s in json.loads(result.stdout)["streams"]
                if "duration" in s}
    except (ValueError, KeyError, TypeError):
        return {}


def check_supercut(path: Path, chapters: list[Chapter], expected_ms: int) -> list[str]:
    """Why the joined file must not be installed; empty when it's fine."""
    try:
        joined = probe(path)
    except MediaError as err:
        return [str(err)]
    problems = []
    kinds = [(s.kind, s.codec) for s in joined.streams if s.kind != "data"]
    if kinds != [("video", "h264"), ("audio", "aac")]:
        problems.append(f"streams are {kinds}")
    if abs(joined.duration_ms - expected_ms) > 100 + 20 * len(chapters):
        problems.append(f"duration {joined.duration_ms} ms, expected {expected_ms} ms")
    if not same_chapters(joined.chapters, chapters):
        problems.append("chapters don't match what was written")
    if joined.tags.get(SUPERCUT_MARKER_KEY) != SUPERCUT_MARKER_VALUE:
        problems.append("marker missing")
    durations = _stream_durations_ms(path)
    if "audio" in durations and "video" in durations and abs(durations["audio"] - durations["video"]) > SYNC_TOLERANCE_MS:
        problems.append(f"audio {durations['audio']:.0f} ms vs video {durations['video']:.0f} ms")
    return problems


def has_supercut_marker(path: Path) -> bool:
    try:
        return probe(path).tags.get(SUPERCUT_MARKER_KEY) == SUPERCUT_MARKER_VALUE
    except MediaError:
        return False


def install(new: Path, target: Path) -> None:
    """Puts new in target's place: mode 0644, the folder's SELinux label, on disk before and after the rename.
    Refuses to replace a file this tool didn't write."""
    if target.exists() and not has_supercut_marker(target):
        raise MediaError(f"{target.name} not written by this tool; left alone")
    os.chmod(new, 0o644)
    _copy_selinux_label(target.parent, new)
    _fsync(new)
    os.replace(new, target)
    _fsync(target.parent, os.O_RDONLY | os.O_DIRECTORY)
