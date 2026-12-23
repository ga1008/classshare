import unittest

from fastapi import HTTPException

from classroom_app.services.group_order_service import normalize_plan, schedule


class DefenseScheduleTests(unittest.TestCase):
    plan = {"start": "2026-12-23T11:50", "min": 10, "max": 15, "gap": 2,
            "breaks": [{"start": "2026-12-23T14:20", "end": "2026-12-23T14:30"},
                       {"start": "2026-12-23T12:00", "end": "2026-12-23T14:00"}]}

    def test_whole_slots_boundary_and_overlapping_gap(self):
        result = schedule(normalize_plan(self.plan), 3)
        first, second, last = result["slots"]
        self.assertEqual(first["end"], ["2026-12-23T12:00", "2026-12-23T14:15"])
        self.assertEqual(second["start"], ["2026-12-23T14:00", "2026-12-23T14:30"])
        self.assertEqual(last["end"], ["2026-12-23T14:40", "2026-12-23T15:02"])
        self.assertEqual(result["minutes"], [170, 192])

    def test_midnight_inside_break_and_no_final_gap(self):
        plan = {**self.plan, "start": "2026-12-31T23:58",
                "breaks": [{"start": "2026-12-31T23:45", "end": "2027-01-01T00:05"}]}
        result = schedule(normalize_plan(plan), 1)
        self.assertEqual(result["minutes"], [17, 22])
        self.assertEqual(result["slots"][0]["end"], ["2027-01-01T00:15", "2027-01-01T00:20"])

    def test_reject_invalid_fields_and_breaks(self):
        a, b = self.plan["breaks"]
        for change in ({"start": "2026-12-23T11:50:12"}, {"gap": -1}, {"min": True}, {"min": 15},
                       {"max": 20.5}, {"breaks": [b, b]}, {"breaks": [{"start": a["end"], "end": b["end"]}]},
                       {"breaks": [None]}, {"breaks": [a] * 65}, {"start": "2026-12-24T13:30"}):
            with self.subTest(change=change), self.assertRaises(HTTPException):
                normalize_plan({**self.plan, **change})
