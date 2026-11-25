"""Pure rules: which clips each tag's supercut is made of, and the supercut's chapters."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .chapters import LEAD_IN_MS, TICKS_PER_MS, Chapter, Moment, plan_chapters


@dataclass(frozen=True)
class Source:
    """A source video that could be read."""
    item_id: str
    name: str
    path: Path
    duration_ms: int


@dataclass(frozen=True)
class Clip:
    source: Source
    start_ms: int
    end_ms: int
    moment_ms: int
    """The earliest moment of the clip's tag in this chapter, shown in the supercut's chapter title."""


def clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def _source_clips(moments: list[Moment], source: Source) -> dict[str, list[Clip]]:
    chapters, _late = plan_chapters(moments, source.duration_ms)
    ends = [c.start_ms for c in chapters[1:]] + [source.duration_ms]
    earliest: dict[tuple[int, str], int] = {}
    for moment in moments:
        position_ms = moment.position_ticks // TICKS_PER_MS
        if position_ms >= source.duration_ms:
            continue
        lead = max(0, position_ms - LEAD_IN_MS)
        index = max(i for i, c in enumerate(chapters) if c.start_ms <= lead)
        for tag in moment.tags:
            key = (index, tag)
            earliest[key] = min(earliest.get(key, position_ms), position_ms)
    clips: dict[str, list[Clip]] = {}
    for (index, tag), moment_ms in sorted(earliest.items()):
        clips.setdefault(tag, []).append(Clip(source, chapters[index].start_ms, ends[index], moment_ms))
    return clips


def plan_clips(moments: dict[str, list[Moment]], sources: dict[str, Source]) -> dict[str, list[Clip]]:
    """Tag → its clips in supercut order (source name, then start). Items without a Source are left out."""
    clips: dict[str, list[Clip]] = {}
    for item_id, item_moments in moments.items():
        source = sources.get(item_id)
        if source is None:
            continue
        for tag, tag_clips in _source_clips(item_moments, source).items():
            clips.setdefault(tag, []).extend(tag_clips)
    for tag_clips in clips.values():
        tag_clips.sort(key=lambda c: (c.source.name.lower(), c.source.item_id, c.start_ms))
    return clips


def unreadable_tags(moments: dict[str, list[Moment]], unreadable: set[str]) -> set[str]:
    """Every tag with a moment on one of the unreadable items."""
    return {tag for item_id in unreadable for moment in moments.get(item_id, []) for tag in moment.tags}


def supercut_chapters(clips: list[Clip], durations_ms: list[int]) -> list[Chapter]:
    """One chapter per clip, starting where the clip starts in the joined video (from probed durations)."""
    chapters, start = [], 0
    for clip, duration in zip(clips, durations_ms, strict=True):
        chapters.append(Chapter(start, f"{clip.source.name} {clock(clip.moment_ms)}"))
        start += duration
    return chapters
