import unittest

import oncall_time as ot

WEEKLY = {"type": "weekly", "length": 1, "start": "2026-01-05T09:00", "timezone": "Europe/Berlin",
          "participants": ["a", "b", "c"], "offset": 0}


class RotationTest(unittest.TestCase):
    def test_weekly_hands_over_on_monday_morning(self):
        # 09:00 in Berlin is 08:00 UTC in winter.
        self.assertEqual(ot.rotation_oncall(WEEKLY, "2026-01-05T08:00:00Z"), "a")
        self.assertEqual(ot.rotation_oncall(WEEKLY, "2026-01-12T07:59:00Z"), "a")
        self.assertEqual(ot.rotation_oncall(WEEKLY, "2026-01-12T08:00:00Z"), "b")
        self.assertEqual(ot.rotation_oncall(WEEKLY, "2026-01-26T08:00:00Z"), "a")

    def test_before_the_start_counts_backwards(self):
        self.assertEqual(ot.rotation_oncall(WEEKLY, "2026-01-04T12:00:00Z"), "c")

    def test_daily_hand_off_keeps_wall_clock_time_across_daylight_saving(self):
        daily = {**WEEKLY, "type": "daily", "start": "2026-03-27T09:00"}
        # Summer time from 29 March: 09:00 in Berlin is 07:00 UTC.
        self.assertEqual(ot.shift_start(daily, 3), ot.parse_time("2026-03-30T07:00:00Z"))
        self.assertEqual(ot.rotation_oncall(daily, "2026-03-30T06:59:00Z"), "c")
        self.assertEqual(ot.rotation_oncall(daily, "2026-03-30T07:00:00Z"), "a")

    def test_hourly_counts_real_hours(self):
        hourly = {**WEEKLY, "type": "hourly", "length": 8, "start": "2026-01-05T00:00", "timezone": "UTC"}
        self.assertEqual(ot.rotation_oncall(hourly, "2026-01-05T07:59:00Z"), "a")
        self.assertEqual(ot.rotation_oncall(hourly, "2026-01-05T08:00:00Z"), "b")
        self.assertEqual(ot.rotation_oncall(hourly, "2026-01-05T16:00:00Z"), "c")

    def test_make_active_moves_the_order_not_the_hand_off(self):
        at = "2026-01-07T10:00:00Z"
        offset = ot.active_offset(WEEKLY, 2, at)
        moved = {**WEEKLY, "offset": offset}
        self.assertEqual(ot.rotation_oncall(moved, at), "c")
        self.assertEqual(ot.rotation_oncall(moved, "2026-01-12T08:00:00Z"), "a")
        self.assertEqual(ot.next_handoff(moved, at), ot.parse_time("2026-01-12T08:00:00Z"))

    def test_shifts(self):
        shifts = ot.rotation_shifts(WEEKLY, "2026-01-07T00:00:00Z", "2026-01-20T00:00:00Z")
        self.assertEqual([shift["user"] for shift in shifts], ["a", "b", "c"])
        self.assertEqual(shifts[1], {"user": "b", "start": "2026-01-12T08:00:00Z", "end": "2026-01-19T08:00:00Z"})

    def test_no_participants(self):
        self.assertIsNone(ot.rotation_oncall({**WEEKLY, "participants": []}, "2026-01-07T00:00:00Z"))
        self.assertEqual(ot.rotation_shifts({**WEEKLY, "participants": []}, "2026-01-07T00:00:00Z", "2026-01-20T00:00:00Z"), [])


class ScheduleTest(unittest.TestCase):
    def schedule(self, *rules):
        return {"timezone": "UTC", "rules": list(rules)}

    def test_office_hours(self):
        schedule = self.schedule({"target": {"type": "user", "id": "lead"}, "days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"})
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-05T09:00:00Z"), ["lead"])
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-05T18:00:00Z"), [])
        # Saturday.
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-10T10:00:00Z"), [])

    def test_overnight_counts_on_the_day_it_starts(self):
        schedule = self.schedule({"target": {"type": "user", "id": "night"}, "days": [4], "start": "20:00", "end": "08:00"})
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-09T21:00:00Z"), ["night"])
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-10T07:00:00Z"), ["night"])
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-11T07:00:00Z"), [])

    def test_whole_day(self):
        schedule = self.schedule({"target": {"type": "user", "id": "x"}, "days": [6], "start": "00:00", "end": "00:00"})
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-11T23:59:00Z"), ["x"])
        self.assertEqual(ot.schedule_oncall(schedule, {}, [], "2026-01-12T00:00:00Z"), [])

    def test_rotation_rule_and_overrides(self):
        schedule = self.schedule({"target": {"type": "rotation", "id": "r"}, "days": list(range(7)), "start": "00:00", "end": "00:00"})
        rotations = {"r": {**WEEKLY, "timezone": "UTC", "start": "2026-01-05T00:00"}}
        at = "2026-01-06T12:00:00Z"
        self.assertEqual(ot.schedule_oncall(schedule, rotations, [], at), ["a"])
        overrides = [
            {"type": "replace", "user": "z", "replace": "a", "start": "2026-01-06T00:00:00Z", "end": "2026-01-07T00:00:00Z"},
            {"type": "add", "user": "y", "start": "2026-01-06T10:00:00Z", "end": "2026-01-06T14:00:00Z"},
        ]
        self.assertEqual(ot.schedule_oncall(schedule, rotations, overrides, at), ["z", "y"])
        removed = [{"type": "remove", "user": "a", "start": "2026-01-06T00:00:00Z", "end": "2026-01-07T00:00:00Z"}]
        self.assertEqual(ot.schedule_oncall(schedule, rotations, removed, at), [])

    def test_shifts_merge_and_split(self):
        schedule = {"timezone": "Europe/Berlin", "rules": [
            {"target": {"type": "user", "id": "lead"}, "days": [0, 1], "start": "09:00", "end": "18:00"},
            {"target": {"type": "user", "id": "night"}, "days": [0], "start": "18:00", "end": "09:00"},
        ]}
        overrides = [{"type": "add", "user": "extra", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"}]
        shifts = ot.schedule_shifts(schedule, {}, overrides, "2026-01-05T00:00:00Z", "2026-01-07T00:00:00Z")
        self.assertEqual(shifts, [
            {"user": "lead", "start": "2026-01-05T08:00:00Z", "end": "2026-01-05T17:00:00Z"},
            {"user": "extra", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"},
            {"user": "night", "start": "2026-01-05T17:00:00Z", "end": "2026-01-06T08:00:00Z"},
            {"user": "lead", "start": "2026-01-06T08:00:00Z", "end": "2026-01-06T17:00:00Z"},
        ])


if __name__ == "__main__":
    unittest.main()
