import unittest

from contenttags_chapters.chapters import (
    Chapter, Moment, chapter_title, classify, escape_ffmetadata, plan_chapters, same_chapters, to_ffmetadata,
)


def M(ms, *tags):
    return Moment("a" * 32, ms * 10_000, frozenset(tags))


class ChapterTitleTests(unittest.TestCase):
    def test_title_sorted_lowercase_joined(self):
        self.assertEqual(chapter_title(["Kiss", "beach", "kiss"]), "beach, kiss")

    def test_title_digits_get_hash(self):
        self.assertEqual(chapter_title(["12"]), "#12")
        self.assertEqual(chapter_title(["1", "2"]), "#1, 2")
        self.assertEqual(chapter_title(["a1"]), "a1")
        self.assertEqual(chapter_title(["_1"]), "_1")


class PlanChaptersTests(unittest.TestCase):
    def test_start_plus_lead_in(self):
        self.assertEqual(plan_chapters([M(60_000, "beach")], 600_000),
                         ([Chapter(0, "Start"), Chapter(55_000, "beach")], []))

    def test_early_moment_names_start(self):
        self.assertEqual(plan_chapters([M(3_000, "intro")], 600_000)[0], [Chapter(0, "intro")])
        self.assertEqual(plan_chapters([M(5_500, "x")], 600_000)[0], [Chapter(0, "x")])

    def test_near_same_merge(self):
        self.assertEqual(plan_chapters([M(60_000, "a"), M(60_900, "b"), M(90_000, "c")], 600_000)[0],
                         [Chapter(0, "Start"), Chapter(55_000, "a, b"), Chapter(85_000, "c")])
        self.assertEqual(plan_chapters([M(60_000, "a"), M(60_900, "b"), M(61_800, "c")], 600_000)[0],
                         [Chapter(0, "Start"), Chapter(55_000, "a, b"), Chapter(56_800, "c")])

    def test_input_order_irrelevant(self):
        moments = [M(60_000, "a"), M(60_900, "b"), M(90_000, "c"), M(2_000, "d")]
        self.assertEqual(plan_chapters(moments, 600_000), plan_chapters(list(reversed(moments)), 600_000))

    def test_past_end_skipped(self):
        late = [M(100_000, "x"), M(150_000, "y")]
        chapters, skipped = plan_chapters(late, 100_000)
        self.assertEqual(chapters, [Chapter(0, "Start")])
        self.assertEqual(sorted(skipped, key=lambda m: m.position_ticks), late)


class FfmetadataTests(unittest.TestCase):
    def test_ffmetadata_layout(self):
        self.assertEqual(
            to_ffmetadata([Chapter(0, "Start"), Chapter(55_000, "a, b")], 600_000),
            ";FFMETADATA1\n\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=55000\ntitle=Start\n"
            "\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=55000\nEND=600000\ntitle=a, b\n")

    def test_escape(self):
        self.assertEqual(escape_ffmetadata("a=b;c#d\\e\nf"), "a\\=b\;c\\#d\\\\e\\\nf")


class CompareTests(unittest.TestCase):
    def test_same_chapters_tolerance(self):
        a = [Chapter(0, "Start"), Chapter(1000, "x")]
        self.assertTrue(same_chapters(a, [Chapter(0, "Start"), Chapter(1001, "x")]))
        self.assertFalse(same_chapters(a, [Chapter(0, "Start"), Chapter(1002, "x")]))
        self.assertFalse(same_chapters(a, [Chapter(0, "Start"), Chapter(1000, "y")]))
        self.assertFalse(same_chapters(a, a[:1]))

    def test_classify(self):
        desired = [Chapter(0, "Start"), Chapter(1000, "x")]
        old = [Chapter(0, "Start")]
        self.assertEqual(classify(True, desired, desired), "unchanged")
        self.assertEqual(classify(False, [], desired), "write")
        self.assertEqual(classify(False, [Chapter(0, "x")], desired), "foreign")
        self.assertEqual(classify(True, old, desired), "write")
        self.assertEqual(classify(False, desired, desired), "foreign")


if __name__ == "__main__":
    unittest.main()
