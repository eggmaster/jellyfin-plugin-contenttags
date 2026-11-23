"""Pure rules: which chapters a video gets from its tagged moments."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

LEAD_IN_MS = 5000
"""Chapters start this long before the moment, like the Tags view's playback."""
MERGE_MS = 1000
"""Chapters starting less than this after a chapter's start join that chapter."""
START_TITLE = "Start"
MARKER_KEY = "content_tags_chapters"
MARKER_VALUE = "1"
DURATION_TOLERANCE_MS = 100
START_TOLERANCE_MS = 1

TICKS_PER_MS = 10_000


@dataclass(frozen=True)
class Moment:
    item_id: str
    position_ticks: int
    tags: frozenset[str]


@dataclass(frozen=True)
class Chapter:
    start_ms: int
    title: str


def chapter_title(tags: Iterable[str]) -> str:
    """Tags lowercase, alphabetical, joined with ", ".

    A title with no letter or "_" gets a "#" prefix: Jellyfin renames chapters whose title parses as a
    .NET TimeSpan (e.g. "12") to "Chapter N".
    """
    title = ", ".join(sorted({tag.lower() for tag in tags}))
    return title if re.search("[a-z_]", title) else "#" + title


def plan_chapters(moments: Iterable[Moment], duration_ms: int) -> tuple[list[Chapter], list[Moment]]:
    """The chapters for one video, and the moments skipped for being at or past its end."""
    skipped: list[Moment] = []
    starts: list[tuple[int, frozenset[str]]] = []
    for moment in moments:
        position_ms = moment.position_ticks // TICKS_PER_MS
        if position_ms >= duration_ms:
            skipped.append(moment)
        else:
            starts.append((max(0, position_ms - LEAD_IN_MS), moment.tags))

    groups: list[tuple[int, set[str]]] = [(0, set())]
    for start, tags in sorted(starts, key=lambda s: (s[0], sorted(s[1]))):
        if start - groups[-1][0] < MERGE_MS:
            groups[-1][1].update(tags)
        else:
            groups.append((start, set(tags)))

    chapters = [Chapter(start, chapter_title(tags) if tags else START_TITLE) for start, tags in groups]
    return chapters, skipped


def escape_ffmetadata(text: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", text)


def to_ffmetadata(chapters: list[Chapter], duration_ms: int) -> str:
    parts = [";FFMETADATA1\n"]
    for index, chapter in enumerate(chapters):
        end = chapters[index + 1].start_ms if index + 1 < len(chapters) else duration_ms
        parts.append(
            f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={chapter.start_ms}\nEND={end}\n"
            f"title={escape_ffmetadata(chapter.title)}\n")
    return "".join(parts)


def same_chapters(a: list[Chapter], b: list[Chapter]) -> bool:
    return len(a) == len(b) and all(
        x.title == y.title and abs(x.start_ms - y.start_ms) <= START_TOLERANCE_MS for x, y in zip(a, b))


def classify(has_marker: bool, current: list[Chapter], desired: list[Chapter]) -> Literal["unchanged", "foreign", "write"]:
    """What to do with a file: chapters without our marker are someone else's and are left alone."""
    if not has_marker:
        return "foreign" if current else "write"
    return "unchanged" if same_chapters(current, desired) else "write"
