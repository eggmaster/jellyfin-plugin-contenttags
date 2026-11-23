"""Reads tagged moments from the Content Tags plugin's database, read-only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .chapters import Moment

QUERY = """
SELECT m.item_id, m.position_ticks, m.user_id, t.name
FROM moments m
JOIN moment_tags mt ON mt.moment_id = m.id
JOIN tags t ON t.id = mt.tag_id
ORDER BY m.item_id, m.position_ticks, m.user_id
"""


def connect_ro(db_path: Path) -> sqlite3.Connection:
    """The server writes this database while it runs, so it is only ever opened read-only."""
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def read_moments(db_path: Path) -> dict[str, list[Moment]]:
    """All users' moments with their tags, grouped by item id."""
    tags: dict[tuple[str, int, str], set[str]] = {}
    db = connect_ro(db_path)
    try:
        for item_id, ticks, user_id, name in db.execute(QUERY):
            tags.setdefault((item_id, ticks, user_id), set()).add(name)
    finally:
        db.close()
    moments: dict[str, list[Moment]] = {}
    for (item_id, ticks, _user), names in tags.items():
        moments.setdefault(item_id, []).append(Moment(item_id, ticks, frozenset(names)))
    return moments
