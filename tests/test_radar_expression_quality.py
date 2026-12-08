import unittest

from tools.radar_expression_quality import score_enrollment, score_work


def observation(work_id, indicator, *, occasion=None, channel="group", **extra):
    return {
        "work_id": work_id, "channel": channel, "indicator": indicator,
        "rationale": "独立评阅的表现摘要", "independent_id": occasion, **extra,
    }


class ShadowExpressionRubricTests(unittest.TestCase):
    def test_common_scale_accepts_brief_evidence_and_ignores_word_counts(self):
        for channel in ("ai", "group", "reply"):
            short = observation("w1", "worked_example", channel=channel, message_count=1)
            chatty = observation("w2", "coordination", channel=channel, message_count=100)
            self.assertEqual(75, score_work(short))
            self.assertIsNone(score_work(chatty))

    def test_single_work_and_unverified_independence_are_provisional(self):
        single = observation("w1", "justified_comparison", occasion="topic")
        unknown = observation("w2", "worked_example")
        report = score_enrollment([single, unknown])
        self.assertEqual(1, report["independent_count"])
        self.assertEqual(100, report["highest_observed"])
        self.assertEqual("provisional", report["state"])
        self.assertIsNone(report["score"])

    def test_replies_to_one_topic_cannot_establish_a_stable_level(self):
        works = [observation(f"w{i}", "reasoned_explanation", channel="reply", occasion="topic")
                 for i in range(8)]
        report = score_enrollment(works)
        self.assertEqual(8, report["assessed_work_count"])
        self.assertEqual(1, report["independent_count"])
        self.assertIsNone(report["score"])

    def test_second_highest_improves_only_with_corroboration(self):
        work = observation("w1", "specific_question", occasion="topic-a", channel="ai")
        second = observation("w2", "justified_comparison", occasion="topic-b")
        self.assertEqual(50, score_enrollment([work, second])["score"])
        third = observation("w3", "actionable_feedback", occasion="topic-c")
        low = observation("w4", "position", occasion="topic-d")
        self.assertEqual(75, score_enrollment([work, second, third, low])["score"])

    def test_retries_ignore_duplicate_imports_and_require_conflicts_to_be_resolved(self):
        row = observation("w1", "targeted_response", occasion="a")
        self.assertEqual(1, score_enrollment([row, row])["work_count"])
        with self.assertRaisesRegex(ValueError, "Conflicting reviews"):
            score_enrollment([row, {**row, "indicator": "worked_example"}])

    def test_no_evidence_and_unscorable_records_leave_scores_empty(self):
        for rows in ([], [observation("w1", "source_only"), observation("w2", "insufficient_context")]):
            report = score_enrollment(rows)
            self.assertEqual("no_assessable_work", report["state"])
            self.assertIsNone(report["highest_observed"])
            self.assertIsNone(report["score"])

    def test_mixed_enrollments_invalid_codes_and_unexplained_reviews_are_rejected(self):
        row = observation("w1", "position", enrollment_id="one")
        with self.assertRaisesRegex(ValueError, "Mixed enrollments"):
            score_enrollment([row, {**row, "work_id": "w2", "enrollment_id": "two"}])
        for change in ({"indicator": "keyword_count"}, {"channel": "private"}, {"rationale": " "}):
            with self.assertRaises(ValueError):
                score_work({**row, **change})
