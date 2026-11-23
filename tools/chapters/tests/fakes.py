"""Test doubles: a fake Jellyfin server and a tag database with the plugin's schema."""

from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from contenttags_chapters.jellyfin import Item

SCHEMA = """
CREATE TABLE tags (id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL, UNIQUE (user_id, name));
CREATE TABLE moments (id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, item_id TEXT NOT NULL,
    position_ticks INTEGER NOT NULL, UNIQUE (user_id, item_id, position_ticks));
CREATE TABLE moment_tags (moment_id INTEGER NOT NULL REFERENCES moments (id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE, PRIMARY KEY (moment_id, tag_id));
"""


def make_db(path: Path, rows: list[tuple[str, str, int, list[str]]]) -> Path:
    """Creates (or adds to) a tag database. Each row is (user_id, item_id, position_ticks, tags)."""
    new = not path.exists()
    with sqlite3.connect(path) as db:
        if new:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
        for user_id, item_id, ticks, tags in rows:
            moment_id = db.execute(
                "INSERT INTO moments (user_id, item_id, position_ticks) VALUES (?, ?, ?)",
                (user_id, item_id, ticks)).lastrowid
            for name in tags:
                db.execute("INSERT OR IGNORE INTO tags (user_id, name) VALUES (?, ?)", (user_id, name))
                (tag_id,) = db.execute("SELECT id FROM tags WHERE user_id = ? AND name = ?", (user_id, name)).fetchone()
                db.execute("INSERT INTO moment_tags (moment_id, tag_id) VALUES (?, ?)", (moment_id, tag_id))
    db.close()
    return path


class FakeJellyfin:
    """Serves GET /Items?Ids=… and POST /Items/{id}/Refresh on 127.0.0.1, checking the API key."""

    def __init__(self, items: dict[str, Item], key: str = "k" * 32):
        self.items = dict(items)
        self.key = key
        self.fail_refresh = False
        self.requests: list[tuple[str, str]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status: int, body: object | None = None):
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self) -> bool:
                return self.headers.get("Authorization") == f'MediaBrowser Token="{fake.key}"'

            def do_GET(self):
                fake.requests.append(("GET", self.path))
                if not self._authorized():
                    return self._reply(401)
                url = urlsplit(self.path)
                if url.path != "/Items":
                    return self._reply(404)
                ids = ",".join(parse_qs(url.query).get("Ids", [""])).split(",")
                found = [{"Id": i.id, "Name": i.name, "Path": i.path, "Type": "Video"}
                         for i in (fake.items.get(x) for x in ids) if i]
                self._reply(200, {"Items": found, "TotalRecordCount": len(found), "StartIndex": 0})

            def do_POST(self):
                fake.requests.append(("POST", self.path))
                if not self._authorized():
                    return self._reply(401)
                parts = urlsplit(self.path).path.split("/")
                if len(parts) != 4 or parts[1] != "Items" or parts[3] != "Refresh" or parts[2] not in fake.items:
                    return self._reply(404)
                self._reply(500 if fake.fail_refresh else 204)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> FakeJellyfin:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def posts(self) -> list[str]:
        return [path for method, path in self.requests if method == "POST"]
