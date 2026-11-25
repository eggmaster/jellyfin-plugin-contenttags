import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from contenttags_chapters.media import MediaError
from contenttags_chapters.supercut_media import (
    Profile, check_encoder, check_supercut, encode_clip, has_supercut_marker, install, join_clips,
)
from contenttags_chapters.supercut_plan import Clip, Source, supercut_chapters
from tests.media_fixtures import make_mp4

SMALL = Profile("libx264", 320, 180, 30)


def streams(path: Path) -> list[dict]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)["streams"]


def duration_ms(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return round(float(out) * 1000)


class SupercutMediaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def source(self, name: str, seconds: int = 10, **kwargs) -> Source:
        path = make_mp4(self.root / f"{name}.mp4", seconds, **kwargs)
        return Source(name * 8, name, path, seconds * 1000)

    def build(self, clips: list[Clip], name: str = "tag") -> tuple[Path, list, list[int]]:
        parts, durations = [], []
        for index, clip in enumerate(clips):
            part = self.root / f"{name}-part{index}.mp4"
            durations.append(encode_clip(clip, part, SMALL))
            parts.append(part)
        chapters = supercut_chapters(clips, durations)
        out = self.root / f"{name}.mp4"
        join_clips(parts, chapters, name, out)
        return out, chapters, durations

    def test_mixed_sources_join_in_sync(self):
        a = self.source("a", size="160x120", rate=10, sample_rate=44100)
        b = self.source("b", size="320x180", rate=24, sample_rate=48000)
        c = self.source("c", size="640x480", rate=30, sample_rate=22050)
        clips = [Clip(a, 1000, 4000, 2000), Clip(b, 2000, 5000, 3000), Clip(c, 0, 3000, 1000)]
        out, chapters, durations = self.build(clips)
        self.assertEqual(check_supercut(out, chapters, sum(durations)), [])
        video = [s for s in streams(out) if s["codec_type"] == "video"]
        audio = [s for s in streams(out) if s["codec_type"] == "audio"]
        self.assertEqual((video[0]["width"], video[0]["height"], video[0]["r_frame_rate"]), (320, 180, "30/1"))
        self.assertEqual((audio[0]["sample_rate"], audio[0]["channels"]), ("48000", 2))
        self.assertEqual([ch.start_ms for ch in chapters], [0, durations[0], durations[0] + durations[1]])
        self.assertTrue(has_supercut_marker(out))

    def test_many_clips_stay_in_sync(self):
        a = self.source("a", seconds=12, sample_rate=44100)
        clips = [Clip(a, i * 1000, i * 1000 + 1000, i * 1000) for i in range(10)]
        out, chapters, durations = self.build(clips)
        self.assertEqual(check_supercut(out, chapters, sum(durations)), [])
        by_kind = {s["codec_type"]: float(s["duration"]) * 1000 for s in streams(out)}
        self.assertLessEqual(abs(by_kind["audio"] - by_kind["video"]), 100)
        self.assertLessEqual(abs(by_kind["video"] - 10000), 100)

    def test_audio_longer_than_video_last_clip(self):
        a = self.source("a", seconds=10, audio_seconds=11)
        a = Source(a.item_id, a.name, a.path, duration_ms(a.path))
        self.assertGreaterEqual(a.duration_ms, 10900)
        out, chapters, durations = self.build([Clip(a, 1000, 3000, 1000), Clip(a, 6000, a.duration_ms, 6000)])
        self.assertEqual(check_supercut(out, chapters, sum(durations)), [])

    def test_short_clip(self):
        a = self.source("a")
        self.assertAlmostEqual(encode_clip(Clip(a, 4000, 5000, 4000), self.root / "p.mp4", SMALL), 1000, delta=50)

    def test_clip_to_end(self):
        a = self.source("a")
        self.assertAlmostEqual(encode_clip(Clip(a, 7000, 10000, 7000), self.root / "p.mp4", SMALL), 3000, delta=50)

    def test_letterbox(self):
        a = self.source("a", size="160x120")
        part = self.root / "p.mp4"
        encode_clip(Clip(a, 0, 1000, 0), part, SMALL)
        video = [s for s in streams(part) if s["codec_type"] == "video"][0]
        self.assertEqual((video["width"], video["height"]), (320, 180))
        self.assertEqual(video.get("sample_aspect_ratio", "1:1"), "1:1")

    def test_no_audio_refused(self):
        a = self.source("a", audio=False)
        with self.assertRaises(MediaError) as caught:
            encode_clip(Clip(a, 0, 1000, 0), self.root / "p.mp4", SMALL)
        self.assertIn("no audio stream", str(caught.exception))
        self.assertFalse((self.root / "p.mp4").exists())

    def test_install_sets_mode_and_marker_guard(self):
        a = self.source("a")
        out, _, _ = self.build([Clip(a, 0, 2000, 0)])
        os.chmod(out, 0o600)
        target_dir = self.root / "cuts"
        target_dir.mkdir()
        target = target_dir / "tag.mp4"
        install(out, target)
        self.assertFalse(out.exists())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertTrue(has_supercut_marker(target))

        foreign = target_dir / "other.mp4"
        make_mp4(foreign)
        before = foreign.read_bytes()
        again, _, _ = self.build([Clip(a, 0, 2000, 0)], name="again")
        with self.assertRaises(MediaError) as caught:
            install(again, foreign)
        self.assertIn("not written by this tool", str(caught.exception))
        self.assertEqual(foreign.read_bytes(), before)

        install(again, target)  # replacing our own file is fine
        self.assertTrue(has_supercut_marker(target))

    def test_check_supercut_finds_problems(self):
        a = self.source("a")
        out, chapters, durations = self.build([Clip(a, 0, 2000, 0), Clip(a, 5000, 7000, 5000)])
        self.assertTrue(any("duration" in p for p in check_supercut(out, chapters, sum(durations) + 5000)))
        self.assertTrue(any("chapters" in p for p in check_supercut(out, chapters[:1], sum(durations))))
        plain = make_mp4(self.root / "plain.mp4")
        self.assertTrue(any("marker" in p for p in check_supercut(plain, [], duration_ms(plain))))

    def test_has_marker_false_for_unreadable(self):
        junk = self.root / "junk.mp4"
        junk.write_bytes(b"nope")
        self.assertFalse(has_supercut_marker(junk))

    def test_check_encoder_unknown(self):
        with self.assertRaises(MediaError):
            check_encoder(Profile("no_such_encoder"))
        check_encoder(Profile("libx264"))
