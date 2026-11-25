import contextlib
import fcntl
import io
import socket
import tempfile
import unittest
from pathlib import Path

from contenttags_chapters.chapters import Chapter, Moment, plan_chapters
from contenttags_chapters.jellyfin import Item, JellyfinClient, Settings
from contenttags_chapters.media import probe
from contenttags_chapters.run import main, run
from tests.fakes import FakeJellyfin, make_db
from tests.media_fixtures import make_mp4

ID1, ID2 = "1" * 32, "2" * 32
S = 10_000_000  # ticks per second


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.lib = root / "lib"
        self.lib.mkdir()
        self.scratch = root / "scratch"
        self.db = root / "contenttags.db"
        self.one = make_mp4(self.lib / "one.mp4")
        self.two = make_mp4(self.lib / "two vids.mp4")
        make_db(self.db, [("u1", ID1, 6 * S, ["beach"]), ("u1", ID2, 3 * S, ["kiss"]), ("u2", ID2, 8 * S, ["sunset"])])
        self.items = {ID1: Item(ID1, "One", "/media/videos/one.mp4"), ID2: Item(ID2, "Two", "/media/videos/two vids.mp4")}
        self.fake = FakeJellyfin(self.items).__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)
        self.settings = Settings(self.fake.url, self.fake.key, [("/media/videos", self.lib)], self.db, self.scratch)
        self.root = root

    def tearDown(self):
        self._tmp.cleanup()

    def run_tool(self, **kwargs):
        out = io.StringIO()
        outcomes = run(self.settings, JellyfinClient(self.fake.url, self.fake.key), out=out, **kwargs)
        return {o.item_id: o for o in outcomes}, out.getvalue()

    def env_file(self, url=None) -> Path:
        env = self.root / "tool.env"
        env.write_text(f"JELLYFIN_URL={url or self.fake.url}\nJELLYFIN_API_KEY={self.fake.key}\n"
                       f"CHAPTERS_PATH_MAP=/media/videos={self.lib}\nCHAPTERS_DB={self.db}\nCHAPTERS_TMP={self.scratch}\n")
        return env

    def main(self, *args, url=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*args, "--env-file", str(self.env_file(url))])
        return code, out.getvalue(), err.getvalue()

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.lib.iterdir()}

    def test_full_run_rewrites_and_refreshes(self):
        code, out, _ = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(probe(self.one).chapters, [Chapter(0, "Start"), Chapter(1000, "beach")])
        self.assertEqual(probe(self.two).chapters, [Chapter(0, "kiss"), Chapter(3000, "sunset")])
        expected = plan_chapters([Moment(ID1, 6 * S, frozenset({"beach"}))], probe(self.one).duration_ms)[0]
        self.assertEqual(probe(self.one).chapters, expected)
        self.assertEqual(sorted(p.split("/")[2] for p in self.fake.posts()), [ID1, ID2])
        self.assertEqual([p.name for p in self.scratch.iterdir() if p.name != ".lock"], [])
        self.assertIn("rewritten", out)

    def test_second_run_unchanged(self):
        self.run_tool()
        before = self.snapshot()
        posts = len(self.fake.posts())
        outcomes, _ = self.run_tool()
        self.assertEqual({o.status for o in outcomes.values()}, {"unchanged"})
        self.assertEqual(len(self.fake.posts()), posts)
        self.assertEqual(self.snapshot(), before)

    def test_new_moment_rewrites(self):
        self.run_tool()
        make_db(self.db, [("u1", ID1, 9 * S, ["kiss"])])
        outcomes, _ = self.run_tool()
        self.assertEqual(outcomes[ID1].status, "rewritten")
        self.assertEqual(outcomes[ID2].status, "unchanged")
        self.assertEqual(probe(self.one).chapters, [Chapter(0, "Start"), Chapter(1000, "beach"), Chapter(4000, "kiss")])

    def test_dry_run_changes_nothing(self):
        before = self.snapshot()
        outcomes, out = self.run_tool(dry_run=True)
        self.assertEqual({o.status for o in outcomes.values()}, {"would write"})
        self.assertIn("0:00:01  beach", out)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.fake.posts(), [])
        self.assertFalse(self.scratch.exists())

    def test_only_by_file_name_and_id(self):
        outcomes, _ = self.run_tool(only="two vids.mp4")
        self.assertEqual(list(outcomes), [ID2])
        outcomes, _ = self.run_tool(only=ID1)
        self.assertEqual(list(outcomes), [ID1])
        code, _, err = self.main("--only", "nothing.mp4")
        self.assertEqual(code, 2)
        self.assertIn("nothing.mp4", err)

    def test_no_refresh(self):
        outcomes, _ = self.run_tool(refresh=False)
        self.assertEqual({o.status for o in outcomes.values()}, {"rewritten"})
        self.assertEqual(self.fake.posts(), [])

    def test_skips(self):
        gone, mkv, outside, foreign = "a" * 32, "b" * 32, "c" * 32, "d" * 32
        (self.lib / "x.mkv").write_bytes(b"not really")
        make_mp4(self.lib / "foreign.mp4", chapters=[Chapter(0, "Intro"), Chapter(4000, "Main")])
        self.fake.items.update({
            mkv: Item(mkv, "Mkv", "/media/videos/x.mkv"),
            outside: Item(outside, "Outside", "/elsewhere/x.mp4"),
            "e" * 32: Item("e" * 32, "Gone", "/media/videos/gone.mp4"),
            foreign: Item(foreign, "Foreign", "/media/videos/foreign.mp4"),
        })
        make_db(self.db, [("u1", i, 2 * S, ["t"]) for i in (gone, mkv, outside, "e" * 32, foreign)])
        before = self.snapshot()
        outcomes, _ = self.run_tool(only=None)
        expect = {gone: "not in Jellyfin", mkv: "not an MP4", outside: "outside", "e" * 32: "missing",
                  foreign: "has chapters this tool didn't write"}
        for item_id, words in expect.items():
            self.assertEqual(outcomes[item_id].status, "skipped", item_id)
            self.assertIn(words, outcomes[item_id].detail)
        for name in ("x.mkv", "foreign.mp4"):
            self.assertEqual(self.snapshot()[name], before[name])

    def test_supercut_moments_ignored(self):
        cuts = self.root / "supercuts"
        cuts.mkdir()
        cut = make_mp4(cuts / "beach.mp4")
        self.settings.path_map.append(("/media/supercuts", cuts))
        self.settings.supercuts_dir = cuts
        cut_id = "c" * 32
        self.fake.items[cut_id] = Item(cut_id, "beach", "/media/supercuts/beach.mp4")
        make_db(self.db, [("u1", cut_id, 6 * S, ["beach"])])
        before = cut.read_bytes()
        outcomes, _ = self.run_tool()
        self.assertEqual(outcomes[cut_id].status, "skipped")
        self.assertEqual(outcomes[cut_id].detail, "in the supercuts folder")
        self.assertEqual(cut.read_bytes(), before)

    def test_refresh_failure_reported(self):
        self.fake.fail_refresh = True
        code, out, _ = self.main()
        self.assertEqual(code, 1)
        self.assertIn("refresh failed", out)
        self.assertIn("rewritten", out)

    def test_api_down_touches_nothing(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{s.getsockname()[1]}"
        before = self.snapshot()
        code, out, err = self.main(url=url)
        self.assertEqual(code, 1)
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn(self.fake.key, out + err)
        self.assertIn("error", err.lower())

    def test_leftover_scratch_file(self):
        self.scratch.mkdir()
        (self.scratch / f"{ID1}.mp4").write_bytes(b"junk from an interrupted run")
        outcomes, _ = self.run_tool(only=ID1)
        self.assertEqual(outcomes[ID1].status, "rewritten")
        self.assertEqual([p.name for p in self.scratch.iterdir() if p.name != ".lock"], [])

    def test_past_end_reported(self):
        make_db(self.db, [("u1", ID1, 60 * S, ["late"])])
        outcomes, _ = self.run_tool(only=ID1)
        self.assertIn("1 moment(s) past the end skipped", outcomes[ID1].detail)
        self.assertEqual(probe(self.one).chapters, [Chapter(0, "Start"), Chapter(1000, "beach")])

    def test_second_concurrent_run_refused(self):
        self.scratch.mkdir()
        with open(self.scratch / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = self.snapshot()
            code, _, err = self.main()
            self.assertEqual(code, 1)
            self.assertIn("another run", err)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.main("--dry-run")[0], 0)


if __name__ == "__main__":
    unittest.main()
