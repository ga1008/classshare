import unittest

from tools.radar_expression_quality_compare import compare, enrollment_table


class PilotComparisonTests(unittest.TestCase):
    def setUp(self):
        self.index = {
            "enrollments": [{"enrollment_id": "E1", "course_id": 1, "course_name": "课程",
                             "old_score": 0, "published_count": 2}],
            "works": [{"work_id": key, "channel": "ai", "enrollment_id": "E1",
                       "occasion_id": key, "text_equivalence": key} for key in ("a", "b")],
        }
        self.reviews = [
            {"work_id": "a", "channel": "ai", "indicator": "specific_question", "rationale": "定位某个步骤"},
            {"work_id": "b", "channel": "ai", "indicator": "worked_example", "rationale": "对比具体输入与观察"},
        ]
        self.links = [{"work_id": key, "independent_id": key, "reason": "分别对应两个独立的问题"}
                      for key in ("a", "b")]

    def test_comparison_keeps_real_zero_and_missing_separate(self):
        result = compare(self.index, self.reviews, self.links)
        row = result["enrollments"][0]
        self.assertEqual((row["old_score"], row["score"], row["difference"]), (0, 50, 50))
        self.assertIn("AI75", enrollment_table(result))
        self.reviews[1]["indicator"] = "source_only"
        row = compare(self.index, self.reviews, [])["enrollments"][0]
        self.assertEqual((row["highest_observed"], row["score"], row["difference"]), (50, None, None))

    def test_incomplete_or_mismatched_review_cannot_drop_a_record(self):
        with self.assertRaises(ValueError):
            compare(self.index, self.reviews[:1], self.links)
        with self.assertRaises(ValueError):
            compare(self.index, self.reviews, self.links[:1])
        self.index["enrollments"][0]["published_count"] = 3
        with self.assertRaises(ValueError):
            compare(self.index, self.reviews, self.links)

    def test_repeated_contribution_never_supplies_two_independent_observations(self):
        self.index["works"][1]["text_equivalence"] = "a"
        with self.assertRaises(ValueError):
            compare(self.index, self.reviews, self.links)
        self.links[1]["independent_id"] = "a"
        row = compare(self.index, self.reviews, self.links)["enrollments"][0]
        self.assertEqual((row["independent_count"], row["highest_observed"], row["score"]), (1, 75, None))
