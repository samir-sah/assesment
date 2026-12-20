from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from alcovia.operations import escalate, record_feedback, reschedule
from alcovia.queries import ordered_sessions
from alcovia.state import StateStore
from alcovia.time_utils import Clock


DATA = Path(__file__).resolve().parents[1] / "data"


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.seed = DATA / "sessions.json"
        self.store = StateStore(self.directory, self.seed)
        self.clock = Clock.from_meta(json.loads((DATA / "meta.json").read_text()))

    def test_reschedule_restart_and_reset(self):
        original = self.store.read()["sessions"]
        updated = reschedule(self.store, "S005", "2026-12-28T17:30:00+05:30", self.clock)
        restarted = StateStore(self.directory, self.seed)
        sessions = [r for r in restarted.read()["sessions"] if r["student_id"] == "ST014"]
        visible = next(r for r in ordered_sessions(sessions, self.clock, "upcoming") if r["session_id"] == "S005")
        self.assertEqual(visible["start"], updated["start"])
        self.assertNotEqual(original, restarted.read()["sessions"])
        restarted.reset()
        self.assertEqual(self.store.read()["sessions"], original)
        self.assertEqual(json.loads(self.seed.read_text()), original)

    def test_task_and_feedback_persist_and_reset(self):
        task = escalate(self.store, {"student_id": "ST001", "coach_id": "C01"}, "timing", "Discuss timing")
        feedback = record_feedback(self.store, "ST001", "More time would help.")
        state = StateStore(self.directory, self.seed).read()
        self.assertEqual(state["tasks"], [task])
        self.assertEqual(state["feedback"], [feedback])
        self.store.reset()
        self.assertEqual(self.store.read()["tasks"], [])
        self.assertEqual(self.store.read()["feedback"], [])

    def test_failed_changes_leave_state_unchanged(self):
        record_feedback(self.store, "ST001", "Initial")
        before = self.store.read()

        def fail(state):
            state["feedback"].clear()
            raise ValueError("Cancelled")

        with self.assertRaises(ValueError):
            self.store.update(fail)
        self.assertEqual(self.store.read(), before)
        with self.assertRaises(ValueError):
            reschedule(self.store, "S005", "2026-12-20T10:00:00+05:30", self.clock)
        self.assertEqual(self.store.read(), before)
        with self.assertRaises(ValueError):
            record_feedback(self.store, "ST001", " ")
        self.assertEqual(self.store.read(), before)

    def test_serialization_failure_leaves_state_unchanged(self):
        record_feedback(self.store, "ST001", "Initial")
        before = self.store.read()
        with self.assertRaises(TypeError):
            self.store.update(lambda state: state.update({"invalid": object()}))
        self.assertEqual(self.store.read(), before)
        self.assertEqual({p.name for p in self.directory.iterdir()}, {"state.json", "state.lock"})

    def test_parallel_updates_preserve_all_records(self):
        def record(number):
            store = StateStore(self.directory, self.seed)
            return record_feedback(store, "ST001", f"Feedback {number}")

        with ThreadPoolExecutor(max_workers=6) as pool:
            records = list(pool.map(record, range(20)))
        saved = self.store.read()["feedback"]
        self.assertEqual(len(saved), 20)
        self.assertEqual({r["feedback_id"] for r in saved}, {r["feedback_id"] for r in records})

    def test_duplicate_reschedule_does_not_change_state(self):
        new_time = "2026-12-28T17:30:00+05:30"
        reschedule(self.store, "S005", new_time, self.clock)
        before = self.store.read()
        with self.assertRaises(ValueError):
            reschedule(self.store, "S005", new_time, self.clock)
        self.assertEqual(self.store.read(), before)


if __name__ == "__main__":
    unittest.main()
