import errno
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contenttags_chapters.chapters import Chapter
from contenttags_chapters.media import MediaError, check_output, probe, replace_file, write_chapters
from tests.media_fixtures import make_mp4, top_level_boxes

DESIRED = [Chapter(0, "Start"), Chapter(3000, "beach, kiss")]


class MediaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, src: Path, chapters=DESIRED, name="out.mp4") -> Path:
        dst = self.dir / name
        write_chapters(src, dst, chapters, probe(src).duration_ms)
        return dst

    def test_probe_plain(self):
        p = probe(make_mp4(self.dir / "in.mp4"))
        self.assertAlmostEqual(p.duration_ms, 10_000, delta=100)
        self.assertEqual([(s.kind, s.codec) for s in p.streams], [("video", "h264"), ("audio", "aac")])
        self.assertEqual(p.chapters, [])
        self.assertFalse(p.has_marker)

    def test_write_and_check(self):
        src = make_mp4(self.dir / "in.mp4")
        dst = self.write(src)
        new = probe(dst)
        self.assertEqual(new.chapters, DESIRED)
        self.assertTrue(new.has_marker)
        self.assertEqual(new.tags.get("title"), "Fixture")
        self.assertEqual(check_output(probe(src, count_packets=True), probe(dst, count_packets=True), DESIRED), [])
        boxes = top_level_boxes(dst)
        self.assertLess(boxes.index("moov"), boxes.index("mdat"))
        self.assertEqual([p.name for p in self.dir.iterdir() if p.suffix == ".ffmeta"], [])

    def test_name_with_spaces_and_quote(self):
        src = make_mp4(self.dir / "it's a test é.mp4")
        dst = self.write(src, name="it's out é.mp4")
        self.assertEqual(check_output(probe(src), probe(dst), DESIRED), [])

    def test_source_with_hint_tracks(self):
        src = make_mp4(self.dir / "in.mp4", hint=True)
        self.assertTrue(any(s.kind == "data" for s in probe(src).streams))
        new = probe(self.write(src), count_packets=True)
        self.assertEqual(check_output(probe(src, count_packets=True), new, DESIRED), [])
        self.assertNotIn("rtp ", [s.tag for s in new.streams])

    def test_audio_before_video_keeps_order(self):
        src = make_mp4(self.dir / "in.mp4", audio_first=True)
        self.assertEqual([s.kind for s in probe(src).streams], ["audio", "video"])
        dst = self.write(src)
        self.assertEqual(check_output(probe(src, count_packets=True), probe(dst, count_packets=True), DESIRED), [])

    def test_rewrite_of_tool_output(self):
        first = self.write(make_mp4(self.dir / "in.mp4"))
        second_chapters = [Chapter(0, "Start"), Chapter(2000, "a"), Chapter(6000, "b")]
        second = probe(self.write(first, second_chapters, name="again.mp4"))
        self.assertEqual([s.tag for s in second.streams if s.kind == "data"], ["text"])
        self.assertEqual(second.chapters, second_chapters)
        self.assertEqual(check_output(probe(first), second, second_chapters), [])

    def test_check_rejects_broken(self):
        src = make_mp4(self.dir / "in.mp4")
        dst = self.write(src)
        self.assertIn("chapters", " ".join(check_output(probe(src), probe(dst), [Chapter(0, "Start")])))
        with dst.open("r+b") as f:
            f.truncate(dst.stat().st_size // 2)
        try:
            problems = check_output(probe(src, count_packets=True), probe(dst, count_packets=True), DESIRED)
        except MediaError:
            return
        self.assertNotEqual(problems, [])

    def test_write_failure_raises(self):
        with self.assertRaises(MediaError):
            write_chapters(self.dir / "missing.mp4", self.dir / "out.mp4", DESIRED, 10_000)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_replace_keeps_mode(self):
        target = make_mp4(self.dir / "in.mp4")
        os.chmod(target, 0o640)
        new = self.write(target)
        content = new.read_bytes()
        replace_file(new, target, target.stat())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertEqual(target.read_bytes(), content)
        self.assertFalse(new.exists())

    def test_replace_refuses_changed_target(self):
        target = make_mp4(self.dir / "in.mp4")
        probed = target.stat()
        new = self.write(target)
        os.utime(target, ns=(probed.st_atime_ns, probed.st_mtime_ns + 1_000_000_000))
        with self.assertRaises(MediaError):
            replace_file(new, target, probed)
        self.assertTrue(new.exists())
        self.assertTrue(target.exists())

    def test_replace_keeps_selinux_label(self):
        target = make_mp4(self.dir / "in.mp4")
        label = b"system_u:object_r:container_file_t:s0"
        try:
            os.setxattr(target, "security.selinux", label)
        except OSError as err:
            if err.errno in (errno.ENOTSUP, errno.EPERM, errno.EACCES, errno.EINVAL):
                self.skipTest(f"can't set SELinux labels here: {err}")
            raise
        new = self.write(target)
        self.assertNotEqual(os.getxattr(new, "security.selinux").rstrip(b"\0"), label)
        replace_file(new, target, target.stat())
        self.assertEqual(os.getxattr(target, "security.selinux").rstrip(b"\0"), label)

    def test_replace_syncs_file_and_folder(self):
        target = make_mp4(self.dir / "in.mp4")
        new = self.write(target)
        synced = []
        real_fsync = os.fsync

        def record(fd):
            synced.append(os.readlink(f"/proc/self/fd/{fd}"))
            real_fsync(fd)

        with mock.patch("contenttags_chapters.media.os.fsync", side_effect=record):
            replace_file(new, target, target.stat())
        self.assertIn(str(new), synced)
        self.assertIn(str(self.dir), synced)


if __name__ == "__main__":
    unittest.main()
