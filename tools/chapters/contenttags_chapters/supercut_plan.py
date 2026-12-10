"""Pure rules: which tag sets get a supercut, which clips each is made of, and the supercut's chapters.

A supercut is made for every single tag and every multi-tag set some moment has exactly. The supercut for
set S holds every moment whose tags include all of S ("contains"), decided per moment."""

from __future__ import annotations

from collections.abc import Iterable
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


def set_key(tags: Iterable[str]) -> str:
    """A set's key and file stem: tags sorted, joined with "+" (tag names can't contain "+")."""
    return "+".join(sorted(tags))


def set_title(key: str) -> str:
    return key.replace("+", " + ")


def parse_key(text: str) -> str:
    """A user-typed set ("B + a") as a key ("a+b")."""
    return set_key({part.strip() for part in text.lower().split("+") if part.strip()})


def supercut_sets(moments: dict[str, list[Moment]]) -> list[frozenset[str]]:
    """Every single tag, plus every exact multi-tag set a moment has, sorted by key."""
    sets = {frozenset([tag]) for item_moments in moments.values() for moment in item_moments for tag in moment.tags}
    sets |= {moment.tags for item_moments in moments.values() for moment in item_moments if len(moment.tags) > 1}
    return sorted(sets, key=set_key)


def _source_clips(moments: list[Moment], source: Source, sets: list[frozenset[str]]) -> dict[str, list[Clip]]:
    chapters, _late = plan_chapters(moments, source.duration_ms)
    ends = [c.start_ms for c in chapters[1:]] + [source.duration_ms]
    earliest: dict[tuple[int, str], int] = {}
    for moment in moments:
        position_ms = moment.position_ticks // TICKS_PER_MS
        if position_ms >= source.duration_ms:
            continue
        lead = max(0, position_ms - LEAD_IN_MS)
        index = max(i for i, c in enumerate(chapters) if c.start_ms <= lead)
        for tag_set in sets:
            if tag_set <= moment.tags:
                key = (index, set_key(tag_set))
                earliest[key] = min(earliest.get(key, position_ms), position_ms)
    clips: dict[str, list[Clip]] = {}
    for (index, key), moment_ms in sorted(earliest.items()):
        clips.setdefault(key, []).append(Clip(source, chapters[index].start_ms, ends[index], moment_ms))
    return clips


def plan_clips(moments: dict[str, list[Moment]], sources: dict[str, Source],
               sets: list[frozenset[str]] | None = None) -> dict[str, list[Clip]]:
    """Set key → its clips in supercut order (source name, then start). Items without a Source are left out.
    sets defaults to supercut_sets(moments)."""
    if sets is None:
        sets = supercut_sets(moments)
    clips: dict[str, list[Clip]] = {}
    for item_id, item_moments in moments.items():
        source = sources.get(item_id)
        if source is None:
            continue
        for tag, tag_clips in _source_clips(item_moments, source, sets).items():
            clips.setdefault(tag, []).extend(tag_clips)
    for tag_clips in clips.values():
        tag_clips.sort(key=lambda c: (c.source.name.lower(), c.source.item_id, c.start_ms))
    return clips


def unreadable_keys(moments: dict[str, list[Moment]], unreadable: set[str], sets: list[frozenset[str]]) -> set[str]:
    """Every set with a moment on one of the unreadable items."""
    return {set_key(tag_set) for item_id in unreadable for moment in moments.get(item_id, [])
            for tag_set in sets if tag_set <= moment.tags}


def supercut_chapters(clips: list[Clip], durations_ms: list[int]) -> list[Chapter]:
    """One chapter per clip, starting where the clip starts in the joined video (from probed durations)."""
    chapters, start = [], 0
    for clip, duration in zip(clips, durations_ms, strict=True):
        chapters.append(Chapter(start, f"{clip.source.name} {clock(clip.moment_ms)}"))
        start += duration
    return chapters
