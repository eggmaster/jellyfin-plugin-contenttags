import unittest
from pathlib import Path

from contenttags_chapters.chapters import Chapter, Moment
from contenttags_chapters.supercut_plan import (
    Clip, Source, clock, parse_key, plan_clips, set_key, set_title, supercut_chapters, supercut_sets, unreadable_keys,
)

ID1, ID2 = "1" * 32, "2" * 32
S = 10_000_000  # ticks per second


def src(item_id: str, name: str, dur_s: float) -> Source:
    return Source(item_id, name, Path(f"/lib/{name}.mp4"), int(dur_s * 1000))


def m(item_id: str, seconds: float, *tags: str) -> Moment:
    return Moment(item_id, int(seconds * S), frozenset(tags))


class PlanTests(unittest.TestCase):
    def test_clip_runs_to_next_chapter(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a"), m(ID1, 50, "b")]}, {ID1: one})
        self.assertEqual(clips["a"], [Clip(one, 15000, 45000, 20000)])
        self.assertEqual(clips["b"], [Clip(one, 45000, 100000, 50000)])

    def test_last_chapter_runs_to_end(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 95, "a")]}, {ID1: one})
        self.assertEqual(clips["a"], [Clip(one, 90000, 100000, 95000)])

    def test_start_chapter_never_a_clip(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 60, "a")]}, {ID1: one})
        self.assertEqual(clips, {"a": [Clip(one, 55000, 100000, 60000)]})

    def test_moment_in_first_seconds(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 3, "a"), m(ID1, 50, "b")]}, {ID1: one})
        self.assertEqual(clips["a"], [Clip(one, 0, 45000, 3000)])

    def test_multi_tag_chapter_shared(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a", "b")]}, {ID1: one})
        self.assertEqual(clips["a"], clips["b"])
        self.assertEqual(clips["a+b"], clips["a"])
        self.assertEqual(clips["a"], [Clip(one, 15000, 100000, 20000)])

    def test_same_tag_neighbours_contiguous(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a"), m(ID1, 40, "a")]}, {ID1: one})
        self.assertEqual([(c.start_ms, c.end_ms) for c in clips["a"]], [(15000, 35000), (35000, 100000)])

    def test_merged_moments_earliest_time(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20.5, "a"), m(ID1, 20, "a")]}, {ID1: one})
        self.assertEqual(clips["a"], [Clip(one, 15000, 100000, 20000)])

    def test_merged_chapter_time_is_per_tag(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a"), m(ID1, 20.5, "b")]}, {ID1: one})
        self.assertEqual(clips["a"][0].moment_ms, 20000)
        self.assertEqual(clips["b"][0].moment_ms, 20500)

    def test_order_by_source_name_then_start(self):
        beta, alpha = src(ID1, "beta", 100), src(ID2, "Alpha", 100)
        clips = plan_clips({ID1: [m(ID1, 10, "a")], ID2: [m(ID2, 60, "a"), m(ID2, 30, "a")]}, {ID1: beta, ID2: alpha})
        self.assertEqual([(c.source.name, c.moment_ms) for c in clips["a"]],
                         [("Alpha", 30000), ("Alpha", 60000), ("beta", 10000)])

    def test_past_end_skipped(self):
        one = src(ID1, "One", 100)
        self.assertEqual(plan_clips({ID1: [m(ID1, 120, "a")]}, {ID1: one}), {})

    def test_missing_source_left_out(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a")], ID2: [m(ID2, 20, "a", "b")]}, {ID1: one})
        self.assertEqual(clips, {"a": [Clip(one, 15000, 100000, 20000)]})

    def test_unreadable_keys(self):
        moments = {ID1: [m(ID1, 20, "a")], ID2: [m(ID2, 20, "b", "c"), m(ID2, 40, "a")]}
        sets = supercut_sets(moments)
        self.assertEqual(unreadable_keys(moments, {ID2}, sets), {"a", "b", "c", "b+c"})
        self.assertEqual(unreadable_keys(moments, set(), sets), set())

    def test_supercut_sets_singles_plus_exact_multis(self):
        moments = {ID1: [m(ID1, 10, "a"), m(ID1, 20, "b", "a"), m(ID1, 30, "a", "b", "c")]}
        self.assertEqual([set_key(s) for s in supercut_sets(moments)], ["a", "a+b", "a+b+c", "b", "c"])

    def test_set_contains_superset_moments(self):
        one = src(ID1, "One", 100)
        clips = plan_clips({ID1: [m(ID1, 20, "a", "b"), m(ID1, 60, "a", "b", "c")]}, {ID1: one})
        self.assertEqual([c.moment_ms for c in clips["a+b"]], [20000, 60000])
        self.assertEqual([c.moment_ms for c in clips["a+b+c"]], [60000])

    def test_set_needs_one_moment_carrying_all(self):
        one = src(ID1, "One", 100)
        sets = [frozenset("a"), frozenset("b"), frozenset("ab")]
        clips = plan_clips({ID1: [m(ID1, 20, "a"), m(ID1, 20.5, "b")]}, {ID1: one}, sets)
        self.assertNotIn("a+b", clips)
        self.assertIn("a", clips)

    def test_keys_titles_and_parsing(self):
        self.assertEqual(set_key({"chase", "action"}), "action+chase")
        self.assertEqual(set_title("action+chase"), "action + chase")
        self.assertEqual(parse_key("Chase + action"), "action+chase")

    def test_supercut_chapters(self):
        beta, alpha = src(ID1, "beta", 100), src(ID2, "Alpha", 100)
        clips = [Clip(alpha, 15000, 45000, 20000), Clip(beta, 45000, 100000, 50000)]
        self.assertEqual(supercut_chapters(clips, [30010, 54990]),
                         [Chapter(0, "Alpha 0:00:20"), Chapter(30010, "beta 0:00:50")])

    def test_clock(self):
        self.assertEqual(clock(3_725_999), "1:02:05")
