import contextlib
import errno
import fcntl
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contenttags_chapters import supercuts
from contenttags_chapters.jellyfin import Item, JellyfinClient, Settings
from contenttags_chapters.media import MediaError, probe
from contenttags_chapters.run import RunLocked
from contenttags_chapters.supercut_media import Profile, check_supercut, has_supercut_marker
from contenttags_chapters.supercut_plan import set_key
from contenttags_chapters.supercuts import SupercutsNotReady, main, run
from tests.fakes import FakeJellyfin, make_db
from tests.media_fixtures import make_mp4

ID1, ID2 = "1" * 32, "2" * 32
LIB_ID = "l" * 32
S = 10_000_000  # ticks per second
SMALL = Profile("libx264", 320, 180, 30)


class SupercutsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.cuts = self.root / "supercuts"
        self.cuts.mkdir()
        self.scratch = self.root / "scratch"
        self.db = self.root / "contenttags.db"
        make_mp4(self.lib / "one.mp4")
        make_mp4(self.lib / "two.mp4")
        # a: 3 s and 6 s in One; b: 6 s in One and 4 s in Two.
        make_db(self.db, [("u1", ID1, 3 * S, ["a"]), ("u1", ID1, 6 * S, ["a", "b"]), ("u1", ID2, 4 * S, ["b"])])
        items = {ID1: Item(ID1, "One", "/media/videos/one.mp4"), ID2: Item(ID2, "Two", "/media/videos/two.mp4")}
        self.fake = FakeJellyfin(items).__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)
        self.fake.library = (LIB_ID, "/media/supercuts", self.cuts)
        self.fake.scan_delay = 1
        self.settings = Settings(self.fake.url, self.fake.key,
                                 [("/media/videos", self.lib), ("/media/supercuts", self.cuts)],
                                 self.db, self.scratch, self.cuts)
        patcher = mock.patch.object(supercuts, "SYNC_POLL_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_tool(self, **kwargs):
        out = io.StringIO()
        kwargs.setdefault("profile", SMALL)
        kwargs.setdefault("require_container_label", False)
        outcomes, sync_failed = run(self.settings, JellyfinClient(self.fake.url, self.fake.key), out=out, **kwargs)
        return {o.tag: o for o in outcomes}, sync_failed, out.getvalue()

    def main(self, *args):
        env = self.root / "tool.env"
        env.write_text(f"JELLYFIN_URL={self.fake.url}\nJELLYFIN_API_KEY={self.fake.key}\n"
                       f"CHAPTERS_PATH_MAP=/media/videos={self.lib},/media/supercuts={self.cuts}\n"
                       f"CHAPTERS_DB={self.db}\nCHAPTERS_TMP={self.scratch}\nSUPERCUTS_DIR={self.cuts}\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(supercuts, "_label_ok", return_value=True):
            code = main([*args, "--env-file", str(env)])
        return code, out.getvalue(), err.getvalue()

    def delete_tag(self, name: str) -> None:
        with sqlite3.connect(self.db) as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("DELETE FROM tags WHERE name = ?", (name,))
            db.execute("DELETE FROM moments WHERE id NOT IN (SELECT moment_id FROM moment_tags)")
        db.close()

    def test_full_run_builds_each_tag(self):
        outcomes, sync_failed, out = self.run_tool()
        self.assertEqual({t: o.status for t, o in outcomes.items()}, {"a": "rewritten", "b": "rewritten", "a+b": "rewritten"})
        self.assertFalse(sync_failed)
        a, b = probe(self.cuts / "a.mp4"), probe(self.cuts / "b.mp4")
        self.assertEqual([c.title for c in a.chapters], ["One 0:00:03", "One 0:00:06"])
        self.assertEqual([c.title for c in b.chapters], ["One 0:00:06", "Two 0:00:04"])
        self.assertEqual(check_supercut(self.cuts / "a.mp4", a.chapters, outcomes["a"].length_ms), [])
        self.assertTrue(has_supercut_marker(self.cuts / "b.mp4"))
        posts = self.fake.posts()
        self.assertEqual(posts.count("/Library/Refresh"), 1)
        full = [p for p in posts if "FullRefresh" in p]
        self.assertEqual(len(full), 3)
        self.assertIn("clip 2/2", out)
        self.assertIn("3 tag(s): 3 rewritten", out)
        self.assertEqual(list(self.scratch.glob("supercut-*")), [])

    def test_dry_run_writes_nothing(self):
        outcomes, _, out = self.run_tool(dry_run=True)
        self.assertEqual({t: o.status for t, o in outcomes.items()}, {"a": "would write", "b": "would write", "a+b": "would write"})
        self.assertEqual(list(self.cuts.iterdir()), [])
        self.assertEqual(self.fake.posts(), [])
        self.assertFalse(self.scratch.exists())
        self.assertIn("    One  0:00:00–0:00:01", out)
        self.assertIn("    Two  0:00:00–0:00:10", out)
        self.assertEqual(outcomes["a"].clips, 2)
        self.assertEqual(outcomes["a"].length_ms, 10000)

    def test_untagged_tag_removed(self):
        self.run_tool()
        self.delete_tag("b")
        outcomes, sync_failed, _ = self.run_tool()
        self.assertEqual(outcomes["b"].status, "removed")
        self.assertFalse((self.cuts / "b.mp4").exists())
        self.assertTrue((self.cuts / "a.mp4").exists())
        self.assertFalse(sync_failed)

    def test_dry_run_reports_stale(self):
        self.run_tool()
        self.delete_tag("b")
        outcomes, _, _ = self.run_tool(dry_run=True)
        self.assertEqual(outcomes["b"].status, "would remove")
        self.assertTrue((self.cuts / "b.mp4").exists())

    def test_foreign_file_left_alone(self):
        notes = make_mp4(self.cuts / "notes.mp4")
        before = notes.read_bytes()
        outcomes, _, _ = self.run_tool()
        self.assertEqual(outcomes["notes"].status, "left alone")
        self.assertEqual(notes.read_bytes(), before)

    def test_foreign_file_named_like_a_tag_not_replaced(self):
        foreign = make_mp4(self.cuts / "a.mp4")
        before = foreign.read_bytes()
        outcomes, _, _ = self.run_tool()
        self.assertEqual(outcomes["a"].status, "failed")
        self.assertIn("not written by this tool", outcomes["a"].detail)
        self.assertEqual(foreign.read_bytes(), before)

    def test_unreadable_source_keeps_old_and_blocks_removal(self):
        self.run_tool()
        old_b = (self.cuts / "b.mp4").read_bytes()
        (self.lib / "two.mp4").unlink()
        self.delete_tag("a")
        code, out, _ = self.main()
        self.assertEqual(code, 1)
        self.assertIn("failed", out)
        self.assertIn("source unreadable: Two", out)
        self.assertEqual((self.cuts / "b.mp4").read_bytes(), old_b)
        self.assertTrue((self.cuts / "a.mp4").exists())
        self.assertIn("not removing", out)

    def test_video_gone_from_jellyfin_counts_as_untagged(self):
        self.run_tool()
        del self.fake.items[ID2]
        self.delete_tag("a")
        outcomes, _, out = self.run_tool()
        self.assertIn("ignored: 1 moment(s) on videos Jellyfin no longer has", out)
        self.assertEqual(outcomes["b"].status, "rewritten")
        self.assertEqual(outcomes["b"].clips, 1)
        self.assertEqual(outcomes["a"].status, "removed")
        self.assertFalse((self.cuts / "a.mp4").exists())

    def test_only_one_tag(self):
        outcomes, _, _ = self.run_tool(only="a")
        self.assertEqual(list(outcomes), ["a"])
        self.assertTrue((self.cuts / "a.mp4").exists())
        self.assertFalse((self.cuts / "b.mp4").exists())
        code, _, err = self.main("--only", "zzz")
        self.assertEqual(code, 2)
        self.assertIn("zzz", err)

    def test_only_does_not_remove(self):
        self.run_tool()
        self.delete_tag("b")
        outcomes, _, _ = self.run_tool(only="a")
        self.assertEqual(list(outcomes), ["a"])
        self.assertTrue((self.cuts / "b.mp4").exists())

    def test_set_supercut_built_with_title(self):
        with mock.patch.object(supercuts, "join_clips", wraps=supercuts.join_clips) as join:
            outcomes, _, _ = self.run_tool(only="a+b")
        self.assertEqual(list(outcomes), ["a+b"])
        self.assertEqual([c.title for c in probe(self.cuts / "a+b.mp4").chapters], ["One 0:00:06"])
        self.assertEqual(join.call_args.args[2], "a + b")

    def test_name_too_long_fails_before_encoding(self):
        long_tags = ["x" * 60 + s for s in "abcd"]
        make_db(self.db, [("u1", ID1, 8 * S, long_tags)])
        with mock.patch.object(supercuts, "encode_clip", wraps=supercuts.encode_clip) as enc:
            outcomes, _, _ = self.run_tool(only=set_key(long_tags))
        (outcome,) = outcomes.values()
        self.assertEqual(outcome.status, "failed")
        self.assertIn("name too long", outcome.detail)
        enc.assert_not_called()

    def test_main_only_accepts_set(self):
        code, out, _ = self.main("--dry-run", "--only", "B+A")
        self.assertEqual(code, 0)
        self.assertIn("a+b", out)

    def test_main_dry_run(self):
        code, out, _ = self.main("--dry-run", "--cpu")
        self.assertEqual(code, 0)
        self.assertIn("would write", out)

    def test_leftover_scratch_cleared(self):
        (self.scratch / "supercut-old").mkdir(parents=True)
        (self.scratch / "supercut-old" / "x.mp4").write_bytes(b"left over")
        self.run_tool(only="a")
        self.assertFalse((self.scratch / "supercut-old").exists())

    def test_failed_tag_scratch_removed(self):
        real = supercuts.encode_clip

        def flaky(clip, dst, profile):
            if dst.parent.name == "supercut-b":
                raise MediaError("boom")
            return real(clip, dst, profile)

        with mock.patch.object(supercuts, "encode_clip", side_effect=flaky):
            outcomes, _, _ = self.run_tool()
        self.assertEqual(outcomes["b"].status, "failed")
        self.assertIn("boom", outcomes["b"].detail)
        self.assertEqual(outcomes["a"].status, "rewritten")
        self.assertFalse((self.scratch / "supercut-b").exists())
        self.assertFalse((self.cuts / "b.mp4").exists())

    def test_folder_not_ready(self):
        self.cuts.rmdir()
        with mock.patch.object(supercuts, "encode_clip") as encode:
            with self.assertRaises(SupercutsNotReady):
                self.run_tool()
            encode.assert_not_called()

    def test_folder_label_checked(self):
        try:
            label = os.getxattr(self.cuts, "security.selinux")
        except OSError as err:
            if err.errno in (errno.ENOTSUP, errno.ENODATA):
                self.skipTest("no SELinux labels here")
            raise
        if b"container_file_t" in label:
            self.skipTest("temp folder already has the container label")
        with self.assertRaises(SupercutsNotReady) as caught:
            self.run_tool(require_container_label=True)
        self.assertIn("container_file_t", str(caught.exception))

    def test_moments_in_supercuts_ignored(self):
        cut_id = "c" * 32
        make_mp4(self.cuts / "zz.mp4")
        self.fake.items[cut_id] = Item(cut_id, "zz", "/media/supercuts/zz.mp4")
        make_db(self.db, [("u1", cut_id, 2 * S, ["a"])])
        outcomes, _, out = self.run_tool(dry_run=True)
        self.assertEqual(outcomes["a"].clips, 2)
        self.assertIn("ignored: 1 moment(s) in the supercuts folder", out)

    def test_sync_timeout_reported(self):
        self.fake.scan_delay = 10_000
        with mock.patch.object(supercuts, "SYNC_TIMEOUT_S", 0.05):
            outcomes, sync_failed, out = self.run_tool(only="a")
        self.assertEqual(outcomes["a"].status, "rewritten")
        self.assertTrue(sync_failed)
        self.assertIn("sync failed", out)

    def test_file_jellyfin_never_lists_does_not_block_sync(self):
        make_mp4(self.cuts / "x_sample.mp4")
        self.fake.unlisted = {"x_sample.mp4"}
        outcomes, sync_failed, _ = self.run_tool()
        self.assertFalse(sync_failed)
        self.assertEqual(len([p for p in self.fake.posts() if "FullRefresh" in p]), 3)

    def test_sync_timeout_still_refreshes_listed(self):
        self.run_tool()
        self.delete_tag("b")
        self.fake.requests.clear()
        self.fake.scan_delay = 10_000  # b stays listed: the removal is never seen
        with mock.patch.object(supercuts, "SYNC_TIMEOUT_S", 0.05):
            outcomes, sync_failed, out = self.run_tool()
        self.assertEqual(outcomes["a"].status, "rewritten")
        self.assertEqual(outcomes["b"].status, "removed")
        self.assertTrue(sync_failed)
        self.assertIn("sync failed", out)
        a_id = self.fake_children_id("a")
        self.assertEqual(len([p for p in self.fake.posts() if "FullRefresh" in p and a_id in p]), 1)

    def fake_children_id(self, tag: str) -> str:
        return next(i.id for i in self.fake.items.values() if i.path == f"/media/supercuts/{tag}.mp4")

    def test_no_library_reported(self):
        self.fake.library = None
        _, sync_failed, out = self.run_tool(only="a")
        self.assertTrue(sync_failed)
        self.assertIn("no Jellyfin library", out)

    def test_no_refresh(self):
        _, sync_failed, _ = self.run_tool(only="a", refresh=False)
        self.assertFalse(sync_failed)
        self.assertEqual(self.fake.posts(), [])

    def test_concurrent_run_refused(self):
        self.scratch.mkdir()
        with open(self.scratch / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(RunLocked):
                self.run_tool()
