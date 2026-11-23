import sqlite3
import tempfile
import unittest
from pathlib import Path

from contenttags_chapters.chapters import Moment
from contenttags_chapters.store import connect_ro, read_moments
from tests.fakes import make_db

A, B = "a" * 32, "b" * 32


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = make_db(Path(self._tmp.name) / "contenttags.db", [
            ("u1", A, 600_000_000, ["beach", "kiss"]),
            ("u1", B, 100_000_000, ["kiss"]),
            ("u2", A, 900_000_000, ["sunset"]),
        ])

    def tearDown(self):
        self._tmp.cleanup()

    def test_reads_grouped_moments(self):
        moments = read_moments(self.db)
        self.assertEqual(set(moments), {A, B})
        self.assertEqual(sorted(moments[A], key=lambda m: m.position_ticks), [
            Moment(A, 600_000_000, frozenset({"beach", "kiss"})),
            Moment(A, 900_000_000, frozenset({"sunset"})),
        ])
        self.assertEqual(moments[B], [Moment(B, 100_000_000, frozenset({"kiss"}))])

    def test_opens_read_only(self):
        read_moments(self.db)
        db = connect_ro(self.db)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO tags (user_id, name) VALUES ('u3', 'x')")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
