import json
from datetime import date, timedelta, timezone
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from alcovia.faq import search_faqs
from alcovia.queries import (
    find_roadmap, ordered_sessions, progress_in_range, proposed_reschedule,
    students_by_name,
)
from alcovia.time_utils import Clock, parse_date, parse_timestamp


DATA = Path(__file__).resolve().parents[1] / "data"


def load(name):
    return json.loads((DATA / f"{name}.json").read_text())


class TimeTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock.from_meta(load("meta"))

    def test_dataset_clock(self):
        self.assertEqual(self.clock.today, date(2026, 12, 21))
        self.assertEqual(self.clock.now.utcoffset(), timedelta(hours=5, minutes=30))
        self.assertEqual(self.clock.zone.key, "Asia/Kolkata")

    def test_dates(self):
        self.assertEqual(parse_date("2026-12-17"), date(2026, 12, 17))
        self.assertEqual(parse_date("17/12/2026", stored=True), date(2026, 12, 17))
        for value in ("17/12/2026", "2026-02-29", "2026-1-01", "", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_date(value)
        with self.assertRaises(ValueError):
            parse_date("31/02/2026", stored=True)

    def test_explicit_offsets(self):
        first = parse_timestamp("2026-12-21T10:00:00+05:30")
        second = parse_timestamp("2026-12-21T04:30:00Z")
        self.assertEqual(first.astimezone(timezone.utc), second)
        self.assertEqual(parse_timestamp("2026-12-21T10:00+05:30"), first)
        for value in (
            "2026-12-21", "2026-12-21T10:00:00", "2026-02-30T10:00:00Z",
            "2026-12-21T10:00:00-00:00", "2026-12-21T10:00:00+14:30",
            "2026-12-21T10:00:00+05:99", None,
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_timestamp(value)

    def test_local_times(self):
        self.assertEqual(
            self.clock.stored_timestamp("2026-12-21T10:00:00"), self.clock.now
        )
        london = ZoneInfo("Europe/London")
        for value in ("2026-03-29T01:30:00", "2026-10-25T01:30:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_timestamp(value, local_zone=london)
        self.assertEqual(
            parse_timestamp("2026-10-25T01:30:00+01:00").utcoffset(), timedelta(hours=1)
        )


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock.from_meta(load("meta"))

    def test_name_filter(self):
        rows = [{"name": "Asha Rao"}, {"name": "Asha Shah"}, {"name": None}]
        self.assertEqual(len(students_by_name(rows)), 3)
        self.assertEqual(students_by_name(rows, "  aSHa  "), rows[:2])
        self.assertEqual(students_by_name(rows, "missing"), [])
        for value in ("  ", 12):
            with self.subTest(value=value), self.assertRaises(ValueError):
                students_by_name(rows, value)

    def test_roadmap_lookup(self):
        rows = load("roadmaps")
        self.assertEqual(find_roadmap(rows, "ST001")["student_id"], "ST001")
        self.assertIsNone(find_roadmap(rows, "not-present"))
        with self.assertRaises(ValueError):
            find_roadmap([{"student_id": "x"}, {"student_id": "x"}], "x")

    def test_session_order_and_boundaries(self):
        rows = [
            {"session_id": "b", "status": "scheduled", "start": "2026-12-21T04:30:00Z"},
            {"session_id": "a", "status": "scheduled", "start": "2026-12-21T10:00:00+05:30"},
            {"session_id": "p", "status": "completed", "start": "2026-12-21T09:59:59+05:30"},
            {"session_id": "f", "status": "scheduled", "start": "2026-12-21T10:00:01+05:30"},
            {"session_id": "c", "status": "cancelled", "start": "2026-12-22T10:00:00+05:30"},
            {"session_id": "bad", "status": "scheduled", "start": None},
        ]
        ids = lambda status: [row["session_id"] for row in ordered_sessions(rows, self.clock, status)]
        self.assertEqual(ids("upcoming"), ["a", "b", "f"])
        self.assertEqual(ids("past"), ["p"])
        self.assertEqual(ids(None), ["p", "a", "b", "f"])
        with self.assertRaises(ValueError):
            ids("cancelled")

    def test_dataset_sessions(self):
        rows = [r for r in load("sessions") if r["student_id"] == "ST001"]
        self.assertEqual(
            [r["session_id"] for r in ordered_sessions(rows, self.clock, "upcoming")],
            ["S001", "S016"],
        )

    def test_progress_ranges(self):
        rows = [
            {"log_id": "b", "date": "17/12/2026"},
            {"log_id": "a", "date": "2026-12-17"},
            {"log_id": "p", "date": "2026-12-01"},
            {"log_id": "bad", "date": "not a date"},
        ]
        ids = lambda *bounds: [r["log_id"] for r in progress_in_range(rows, *bounds)]
        self.assertEqual(ids(), ["p", "a", "b"])
        self.assertEqual(ids("2026-12-17"), ["a", "b"])
        self.assertEqual(ids(None, "2026-12-01"), ["p"])
        self.assertEqual(ids("2026-12-17", "2026-12-17"), ["a", "b"])
        self.assertEqual(ids("2027-01-01"), [])
        for bounds in (("2026-12-18", "2026-12-17"), ("2026-02-30", None), ("17/12/2026", None)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                ids(*bounds)

    def test_dataset_progress(self):
        rows = [r for r in load("progress_logs") if r["student_id"] == "ST012"]
        actual = progress_in_range(rows, "2026-11-01", "2026-12-21")
        self.assertEqual([r["log_id"] for r in actual], ["L045", "L046", "L047", "L048"])
        self.assertIn("L006", [r["log_id"] for r in progress_in_range(load("progress_logs"))])


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock.from_meta(load("meta"))
        self.session = {
            "session_id": "one", "student_id": "student", "status": "scheduled",
            "start": "2026-12-23T10:00:00+05:30", "duration_min": 45,
        }
        self.other = {
            "session_id": "two", "student_id": "student", "status": "scheduled",
            "start": "2026-12-24T10:00:00+05:30", "duration_min": 45,
        }

    def test_proposal_does_not_mutate(self):
        new = "2026-12-24T10:45:00+05:30"
        result = proposed_reschedule(self.session, [self.session, self.other], new, self.clock)
        self.assertEqual(result["start"], new)
        self.assertEqual(self.session["start"], "2026-12-23T10:00:00+05:30")
        self.assertEqual(result["duration_min"], 45)
        rows = ordered_sessions([result, self.other], self.clock, "upcoming")
        self.assertEqual([r["session_id"] for r in rows], ["two", "one"])

    def test_invalid_proposals(self):
        for value in (
            "", "2026-12-24T10:00:00", "2026-12-20T10:00:00+05:30",
            "2026-12-23T04:30:00Z", "2026-12-24T09:30:00+05:30",
            "2026-12-24T10:44:00+05:30",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                proposed_reschedule(self.session, [self.other], value, self.clock)
        self.assertEqual(self.session["start"], "2026-12-23T10:00:00+05:30")

    def test_ineligible_session(self):
        for change in (
            {"status": "cancelled"}, {"status": "completed"}, {"duration_min": 0},
            {"start": "2026-12-20T10:00:00+05:30"}, {"start": None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                proposed_reschedule(
                    {**self.session, **change}, [], "2026-12-25T10:00:00+05:30", self.clock
                )

    def test_other_students_and_cancelled_sessions_do_not_conflict(self):
        new = "2026-12-24T10:00:00+05:30"
        for other in ({**self.other, "student_id": "other"}, {**self.other, "status": "cancelled"}):
            with self.subTest(other=other):
                self.assertEqual(proposed_reschedule(self.session, [other], new, self.clock)["start"], new)

    def test_incomplete_conflict_record(self):
        with self.assertRaises(ValueError):
            proposed_reschedule(
                self.session, [{**self.other, "start": None}],
                "2026-12-25T10:00:00+05:30", self.clock,
            )

    def test_supplied_reschedule_example(self):
        example = next(c for c in load("sample_calls") if c["tool"] == "reschedule_session")
        args = example["request"]["args"]
        rows = load("sessions")
        session = next(row for row in rows if row["session_id"] == args["session_id"])
        proposal = proposed_reschedule(session, rows, args["new_datetime"], self.clock)
        self.assertEqual(proposal["start"], example["response"]["data"]["session"]["start"])
        self.assertNotEqual(session["start"], proposal["start"])


class FaqTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock.from_meta(load("meta"))
        self.rows = [row for row in load("faqs") if row["audience"] == "all"]

    def search(self, query):
        return search_faqs(self.rows, query, as_of=self.clock.today)

    def test_sample_and_normalization(self):
        self.assertEqual(self.search("  HOW long is a mentor session?! ")[0]["faq_id"], "F004")
        self.assertEqual(set(self.search("mentor session")[0]), {"faq_id", "question", "answer", "updated_at"})
        example = next(c for c in load("sample_calls") if c["tool"] == "search_faqs")
        self.assertEqual(self.search(example["request"]["args"]["query"])[0], example["response"]["data"]["results"][0])

    def test_latest_duplicate(self):
        self.assertEqual(self.search("How do I reschedule a session?")[0]["faq_id"], "F017")
        self.assertEqual(self.search("refund policy")[0]["faq_id"], "F018")
        earlier = search_faqs(self.rows, "refund policy", as_of=date(2026, 6, 1))
        self.assertEqual(earlier[0]["faq_id"], "F003")

    def test_no_guess(self):
        for query in ("session", "the", "purple elephants", "mentor refund weather"):
            with self.subTest(query=query):
                self.assertEqual(self.search(query), [])
        for query in ("", "   ", None, 7):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.search(query)

    def test_conflicting_same_date_and_invalid_records(self):
        rows = [
            {"faq_id": "1", "question": "Refund policy?", "answer": "A", "updated_at": "2026-01-01"},
            {"faq_id": "2", "question": "Refund policy?", "answer": "B", "updated_at": "2026-01-01"},
            {"faq_id": "3", "question": "Refund policy?", "answer": "C", "updated_at": None},
        ]
        self.assertEqual(search_faqs(rows, "refund policy", as_of=self.clock.today), [])


if __name__ == "__main__":
    unittest.main()
