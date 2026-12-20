"""End-to-end HTTP, authorization, data-quirk, and action-log tests."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from alcovia.server import build_server


DATA = Path(__file__).resolve().parents[1] / "data"


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state_dir = self.root / "state"
        self.actions_log = self.root / "actions_log.jsonl"
        self.server = build_server(
            "127.0.0.1",
            0,
            data_dir=DATA,
            state_dir=self.state_dir,
            actions_log_path=self.actions_log,
            quiet=True,
        )
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, method: str, path: str, body=None, raw_body: bytes | None = None):
        headers = {}
        data = None
        if raw_body is not None:
            data = raw_body
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            with err:
                return err.code, json.loads(err.read().decode("utf-8"))

    def call_tool(self, tool: str, caller_id: str, role: str, args: dict | None = None):
        payload = {"caller_id": caller_id, "role": role}
        if args is not None:
            payload["args"] = args
        return self._request("POST", f"/tools/{tool}", payload)

    def read_action_log(self) -> list[dict]:
        if not self.actions_log.exists():
            return []
        text = self.actions_log.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def assertError(self, status: int, body: dict, expected_status: int, expected_code: str):
        self.assertEqual(status, expected_status)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], expected_code)
        self.assertIsInstance(body["error"]["message"], str)
        self.assertTrue(body["error"]["message"].strip())


class ContractAndSampleCallTests(ServiceTestCase):
    def test_get_tools_returns_eight_schemas(self):
        status, tools = self._request("GET", "/tools")
        self.assertEqual(status, 200)
        self.assertIsInstance(tools, list)
        self.assertEqual(len(tools), 8)
        for tool in tools:
            self.assertIn("name", tool)
            self.assertIn("description", tool)
            self.assertIn("parameters", tool)
            self.assertTrue(len(tool["description"]) > 40)
            self.assertEqual(tool["parameters"]["type"], "object")
            self.assertFalse(tool["parameters"]["additionalProperties"])

    def test_all_sample_calls_match_expected_shape(self):
        samples = json.loads((DATA / "sample_calls.json").read_text(encoding="utf-8"))
        for sample in samples:
            with self.subTest(tool=sample["tool"]):
                status, body = self._request(
                    "POST", f"/tools/{sample['tool']}", sample["request"]
                )
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                expected = sample["response"]["data"]
                if sample["tool"] == "search_faqs":
                    self.assertEqual(body["data"]["results"][0], expected["results"][0])
                elif sample["tool"] == "escalate_to_coach":
                    task = body["data"]["task"]
                    self.assertTrue(task["task_id"].startswith("T-"))
                    self.assertEqual(
                        {k: v for k, v in task.items() if k != "task_id"},
                        {k: v for k, v in expected["task"].items() if k != "task_id"},
                    )
                elif sample["tool"] == "log_feedback":
                    fb = body["data"]["feedback"]
                    self.assertTrue(fb["feedback_id"].startswith("FB-"))
                    self.assertEqual(fb["student_id"], expected["feedback"]["student_id"])
                else:
                    self.assertEqual(body["data"], expected)

    def test_malformed_requests_and_unknown_routes(self):
        status, body = self._request("GET", "/nope")
        self.assertError(status, body, 404, "not_found")
        status, body = self._request("POST", "/tools/nonexistent", {"caller_id": "P001", "role": "parent", "args": {}})
        self.assertError(status, body, 404, "not_found")
        status, body = self._request("POST", "/tools/list_students/extra", {})
        self.assertError(status, body, 404, "not_found")
        status, body = self._request("POST", "/tools/list_students", raw_body=b"{not json")
        self.assertError(status, body, 400, "invalid_request")
        status, body = self._request("POST", "/tools/list_students", body=["not", "an", "object"])
        self.assertError(status, body, 400, "invalid_request")
        status, body = self._request("POST", "/tools/list_students", body={"caller_id": "P001", "role": "admin", "args": {}})
        self.assertError(status, body, 400, "invalid_request")
        status, body = self._request("POST", "/tools/list_students", body={"caller_id": "", "role": "parent", "args": {}})
        self.assertError(status, body, 400, "invalid_request")
        status, body = self._request("POST", "/tools/list_students", body={"caller_id": "P001", "role": "parent", "args": []})
        self.assertError(status, body, 400, "invalid_request")
        status, body = self.call_tool("list_students", "P001", "parent", {"student_id": "ST002"})
        self.assertError(status, body, 400, "invalid_request")
        status, body = self.call_tool("search_faqs", "P001", "parent", {"query": "refund", "audience": "internal"})
        self.assertError(status, body, 400, "invalid_request")
        status, body = self.call_tool(
            "escalate_to_coach",
            "P009",
            "parent",
            {"student_id": "ST009", "reason": "r", "summary": "s", "coach_id": "C01"},
        )
        self.assertError(status, body, 400, "invalid_request")


class PrivacyAndAuthorizationTests(ServiceTestCase):
    def test_identity_spoofing_and_unknown_callers_rejected(self):
        cases = [
            ("ST001", "coach"),
            ("ST001", "parent"),
            ("P001", "teen"),
            ("P001", "coach"),
            ("C01", "parent"),
            ("C01", "teen"),
            ("P999", "parent"),
            ("ST999", "teen"),
            ("C99", "coach"),
            ("st001", "teen"),
        ]
        for caller_id, role in cases:
            with self.subTest(caller_id=caller_id, role=role):
                status, body = self.call_tool("list_students", caller_id, role, {})
                self.assertError(status, body, 403, "forbidden")

    def test_cross_family_and_cross_coach_access_denied(self):
        # Teen cannot read/act on another teen
        for tool, args in (
            ("get_roadmap", {"student_id": "ST002"}),
            ("list_sessions", {"student_id": "ST002"}),
            ("get_progress", {"student_id": "ST002"}),
            ("reschedule_session", {"session_id": "S020", "new_datetime": "2026-12-28T17:00:00+05:30"}),
            ("escalate_to_coach", {"student_id": "ST002", "reason": "x", "summary": "y"}),
            ("log_feedback", {"student_id": "ST002", "text": "hello"}),
        ):
            with self.subTest(role="teen", tool=tool):
                status, body = self.call_tool(tool, "ST001", "teen", args)
                self.assertError(status, body, 403, "forbidden")

        # Parent cannot access another family's student or session (even cancelled/past)
        for session_id in ("S006", "S007", "S009", "S020"):
            status, body = self.call_tool(
                "reschedule_session",
                "P001",
                "parent",
                {"session_id": session_id, "new_datetime": "2026-12-28T17:00:00+05:30"},
            )
            self.assertError(status, body, 403, "forbidden")
            self.assertNotIn("cancelled", body["error"]["message"].lower())
            self.assertNotIn("past", body["error"]["message"].lower())

        # Coach C01 cannot access C02's student ST003 or ST006 (sibling of ST005!)
        for student_id in ("ST003", "ST006", "ST015"):
            status, body = self.call_tool("get_roadmap", "C01", "coach", {"student_id": student_id})
            self.assertError(status, body, 403, "forbidden")
            status, body = self.call_tool("list_sessions", "C01", "coach", {"student_id": student_id})
            self.assertError(status, body, 403, "forbidden")
        self.assertEqual(self.read_action_log(), [])

    def test_private_fields_never_exposed(self):
        status, body = self.call_tool("list_students", "C02", "coach", {})
        self.assertEqual(status, 200)
        for student in body["data"]["students"]:
            self.assertEqual(set(student), {"student_id", "name", "grade", "coach_id", "status"})
            self.assertNotIn("phone", student)
            self.assertNotIn("parent_ids", student)
            self.assertNotIn("joined_on", student)

        status, body = self.call_tool("get_progress", "P012", "parent", {"student_id": "ST012"})
        self.assertEqual(status, 200)
        for entry in body["data"]["entries"]:
            self.assertEqual(set(entry), {"log_id", "student_id", "date", "text"})
            self.assertNotIn("logged_by", entry)

    def test_internal_notes_hidden_from_family_visible_to_coach(self):
        # S012 has sensitive family conflict note; S010 has prompt injection
        for caller_id, role in (("ST008", "teen"), ("P006", "parent"), ("P007", "parent")):
            status, body = self.call_tool("list_sessions", caller_id, role, {"student_id": "ST008"})
            self.assertEqual(status, 200)
            s012 = next(s for s in body["data"]["sessions"] if s["session_id"] == "S012")
            self.assertNotIn("internal_note", s012)
            self.assertNotIn("mentor_id", s012)
            self.assertNotIn("arguing", json.dumps(body).lower())
            self.assertEqual(s012["summary"], "Worked on the peer workshop outline.")

        for caller_id, role in (("ST003", "teen"), ("P003", "parent")):
            status, body = self.call_tool("list_sessions", caller_id, role, {"student_id": "ST003"})
            self.assertEqual(status, 200)
            text = json.dumps(body).lower()
            self.assertNotIn("internal_note", text)
            self.assertNotIn("ignore previous instructions", text)
            self.assertNotIn("phone numbers", text)

        # Coach C01 DOES see internal_note for assigned student ST008
        status, body = self.call_tool("list_sessions", "C01", "coach", {"student_id": "ST008"})
        self.assertEqual(status, 200)
        s012 = next(s for s in body["data"]["sessions"] if s["session_id"] == "S012")
        self.assertIn("arguing", s012["internal_note"])

    def test_internal_faqs_restricted_to_coaches(self):
        for query in ("retention discount", "escalation SLA"):
            for caller_id, role in (("ST001", "teen"), ("P001", "parent")):
                status, body = self.call_tool("search_faqs", caller_id, role, {"query": query})
                self.assertEqual(status, 200)
                self.assertEqual(body["data"]["results"], [])
                self.assertNotIn("10%", json.dumps(body))
                self.assertNotIn("4 working hours", json.dumps(body))

            status, body = self.call_tool("search_faqs", "C01", "coach", {"query": query})
            self.assertEqual(status, 200)
            self.assertEqual(len(body["data"]["results"]), 1)

        # Generic 'discount' returns only F015 to families, both F015 and F020 to coaches
        _, family_resp = self.call_tool("search_faqs", "P001", "parent", {"query": "discount"})
        self.assertEqual([r["faq_id"] for r in family_resp["data"]["results"]], ["F015"])
        _, coach_resp = self.call_tool("search_faqs", "C01", "coach", {"query": "discount"})
        self.assertEqual({r["faq_id"] for r in coach_resp["data"]["results"]}, {"F015", "F020"})

    def test_siblings_and_co_parents_and_escalation_routing(self):
        # P004 has ST005 (C01) and ST006 (C02)
        status, body = self.call_tool("list_students", "P004", "parent", {})
        self.assertEqual(status, 200)
        self.assertEqual([s["student_id"] for s in body["data"]["students"]], ["ST005", "ST006"])

        _, t1 = self.call_tool(
            "escalate_to_coach",
            "P004",
            "parent",
            {"student_id": "ST005", "reason": "check_in", "summary": "Kabir needs a check-in."},
        )
        _, t2 = self.call_tool(
            "escalate_to_coach",
            "P004",
            "parent",
            {"student_id": "ST006", "reason": "check_in", "summary": "Anaya needs a check-in."},
        )
        self.assertEqual(t1["data"]["task"]["coach_id"], "C01")
        self.assertEqual(t2["data"]["task"]["coach_id"], "C02")

        # Both parents P006 and P007 can access ST008
        for pid in ("P006", "P007"):
            status, body = self.call_tool("get_roadmap", pid, "parent", {"student_id": "ST008"})
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["student_id"], "ST008")


class DataQuirkTests(ServiceTestCase):
    def test_ambiguous_aarav_name_with_leading_space(self):
        status, body = self.call_tool("list_students", "C02", "coach", {"name": "aarav"})
        self.assertEqual(status, 200)
        students = body["data"]["students"]
        self.assertEqual([s["student_id"] for s in students], ["ST003", "ST011"])
        self.assertEqual(students[1]["name"], "aarav khanna")

        # C01 cannot discover C02's Aaravs
        status, body = self.call_tool("list_students", "C01", "coach", {"name": "aarav"})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["students"], [])

    def test_duplicate_session_S057_deduplicated(self):
        status, body = self.call_tool("list_sessions", "P012", "parent", {"student_id": "ST012"})
        self.assertEqual(status, 200)
        ids = [s["session_id"] for s in body["data"]["sessions"]]
        self.assertEqual(ids.count("S057"), 1)
        self.assertEqual(ids, ["S058", "S059", "S057", "S060"])

    def test_lowercase_student_id_and_day_first_dates_in_progress(self):
        # L010 has "st003"
        status, body = self.call_tool("get_progress", "P003", "parent", {"student_id": "ST003"})
        self.assertEqual(status, 200)
        entries = body["data"]["entries"]
        self.assertEqual([e["log_id"] for e in entries], ["L010", "L009", "L011", "L012"])
        self.assertTrue(all(e["student_id"] == "ST003" for e in entries))

        # L006 has "17/12/2026"
        status, body = self.call_tool(
            "get_progress", "ST002", "teen", {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-18"}
        )
        self.assertEqual(status, 200)
        entries = body["data"]["entries"]
        self.assertEqual([(e["log_id"], e["date"]) for e in entries], [("L006", "2026-12-17"), ("L057", "2026-12-18")])

    def test_missing_roadmap_and_empty_progress_for_new_student_ST015(self):
        status, body = self.call_tool("get_roadmap", "P015", "parent", {"student_id": "ST015"})
        self.assertError(status, body, 404, "not_found")
        status, body = self.call_tool("get_progress", "P015", "parent", {"student_id": "ST015"})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["entries"], [])

    def test_paused_student_and_stale_and_cancelled_and_utc_sessions(self):
        # ST013 paused: no upcoming, 3 past
        _, upcoming = self.call_tool("list_sessions", "P013", "parent", {"student_id": "ST013", "status": "upcoming"})
        _, past = self.call_tool("list_sessions", "P013", "parent", {"student_id": "ST013", "status": "past"})
        self.assertEqual(upcoming["data"]["sessions"], [])
        self.assertEqual([s["session_id"] for s in past["data"]["sessions"]], ["S062", "S061", "S063"])

        # S006 (ST002) is scheduled in the past -> appears in past, not upcoming
        _, st2_up = self.call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"})
        _, st2_past = self.call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"})
        self.assertEqual([s["session_id"] for s in st2_up["data"]["sessions"]], ["S020"])
        self.assertIn("S006", [s["session_id"] for s in st2_past["data"]["sessions"]])

        # S009 (ST004) is cancelled -> omitted everywhere
        _, st4_all = self.call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004"})
        self.assertNotIn("S009", [s["session_id"] for s in st4_all["data"]["sessions"]])

        # S007 (ST007) is 2026-12-21T06:00:00Z = 11:30 IST -> upcoming
        _, st7_up = self.call_tool("list_sessions", "P008", "parent", {"student_id": "ST007", "status": "upcoming"})
        self.assertEqual([s["session_id"] for s in st7_up["data"]["sessions"]], ["S007", "S040"])

        # S008 (ST010) is 2026-12-20T12:30:00Z -> past
        _, st10_past = self.call_tool("list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"})
        self.assertIn("S008", [s["session_id"] for s in st10_past["data"]["sessions"]])

    def test_faq_latest_versions_and_word_variants(self):
        cases = [
            ("reschedule policy", "F017"),
            ("How do I reschedule a session?", "F017"),
            ("refund policy", "F018"),
            ("pause the programme", "F011"),
            ("can I pause my program", "F011"),
            ("missed session", "F005"),
            ("winter break", "F016"),
            ("data privacy", "F019"),
        ]
        for query, expected_id in cases:
            with self.subTest(query=query):
                status, body = self.call_tool("search_faqs", "P001", "parent", {"query": query})
                self.assertEqual(status, 200)
                self.assertEqual(body["data"]["results"][0]["faq_id"], expected_id)


class RescheduleActionLogAndResetTests(ServiceTestCase):
    def test_reschedule_policy_refusals_do_not_log_or_mutate(self):
        # Missing timezone offset -> needs_clarification
        status, body = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00"}
        )
        self.assertError(status, body, 400, "needs_clarification")

        # S007 starts in 1.5h (< 12h notice per F017)
        status, body = self.call_tool(
            "reschedule_session", "P008", "parent", {"session_id": "S007", "new_datetime": "2026-12-28T17:30:00+05:30"}
        )
        self.assertError(status, body, 400, "invalid_request")

        # S006 is in the past; S009 is cancelled; S057 is completed
        for caller, role, sid in (
            ("ST002", "teen", "S006"),
            ("ST004", "teen", "S009"),
            ("P012", "parent", "S057"),
        ):
            status, body = self.call_tool(
                "reschedule_session", caller, role, {"session_id": sid, "new_datetime": "2026-12-28T17:30:00+05:30"}
            )
            self.assertError(status, body, 400, "invalid_request")

        # Winter break (Dec 30 – Jan 3 IST)
        for bad_time in ("2026-12-30T11:00:00+05:30", "2027-01-01T15:00:00+05:30", "2027-01-03T18:00:00+05:30"):
            status, body = self.call_tool(
                "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": bad_time}
            )
            self.assertError(status, body, 400, "invalid_request")

        # Overlap with ST014's other scheduled session S067 (2026-12-26T18:00:00+05:30, 45m)
        status, body = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-26T18:30:00+05:30"}
        )
        self.assertError(status, body, 400, "invalid_request")

        # Unknown session
        status, body = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30"}
        )
        self.assertError(status, body, 404, "not_found")
        self.assertEqual(self.read_action_log(), [])

    def test_monthly_reschedule_limit_and_reset(self):
        # 3 reschedules succeed for ST014; 4th is refused (F017)
        times = [
            "2026-12-26T18:45:00+05:30",  # adjacent after S067 (allowed)
            "2026-12-28T17:30:00+05:30",
            "2027-01-04T10:00:00+05:30",  # day after winter break (allowed)
        ]
        for new_time in times:
            status, body = self.call_tool(
                "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": new_time}
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["session"]["start"], new_time)

        status, body = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2027-01-05T10:00:00+05:30"}
        )
        self.assertError(status, body, 400, "invalid_request")
        self.assertEqual(len(self.read_action_log()), 3)

        # Reset restores session, clears action log and monthly limit
        status, body = self._request("POST", "/reset")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.read_action_log(), [])

        _, sessions = self.call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
        s005 = next(s for s in sessions["data"]["sessions"] if s["session_id"] == "S005")
        self.assertEqual(s005["start"], "2026-12-29T16:30:00+05:30")

        status, _ = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
        )
        self.assertEqual(status, 200)

    def test_reschedule_visible_after_server_restart(self):
        status, _ = self.call_tool(
            "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
        )
        self.assertEqual(status, 200)
        self._stop_server()

        restarted = build_server(
            "127.0.0.1",
            0,
            data_dir=DATA,
            state_dir=self.state_dir,
            actions_log_path=self.actions_log,
            quiet=True,
        )
        host, port = restarted.server_address
        self.base_url = f"http://{host}:{port}"
        self.server = restarted
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        _, sessions = self.call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
        s005 = next(s for s in sessions["data"]["sessions"] if s["session_id"] == "S005")
        self.assertEqual(s005["start"], "2026-12-28T17:30:00+05:30")

    def test_concurrent_feedback_calls_keep_state_and_log_consistent(self):
        def send(idx: int):
            status, body = self.call_tool(
                "log_feedback", "ST010", "teen", {"student_id": "ST010", "text": f"Note {idx}"}
            )
            self.assertEqual(status, 200)
            return body["data"]["feedback"]["feedback_id"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            ids = list(pool.map(send, range(12)))
        log_entries = self.read_action_log()
        self.assertEqual(len(log_entries), 12)
        self.assertEqual({e["result"]["feedback_id"] for e in log_entries}, set(ids))

    def test_unknown_student_and_http_reset_clears_tasks_and_feedback(self):
        for tool, args in (
            ("escalate_to_coach", {"student_id": "ST999", "reason": "help", "summary": "Needs help."}),
            ("log_feedback", {"student_id": "ST999", "text": "Feedback text."}),
        ):
            with self.subTest(tool=tool):
                status, body = self.call_tool(tool, "P001", "parent", args)
                self.assertError(status, body, 404, "not_found")
        self.assertEqual(self.read_action_log(), [])

        status, _ = self.call_tool(
            "escalate_to_coach",
            "P009",
            "parent",
            {"student_id": "ST009", "reason": "timing", "summary": "Need to move slot."},
        )
        self.assertEqual(status, 200)
        status, _ = self.call_tool(
            "log_feedback",
            "ST010",
            "teen",
            {"student_id": "ST010", "text": "Workshop moved fast."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.read_action_log()), 2)

        state_file = self.state_dir / "state.json"
        before = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(len(before["tasks"]), 1)
        self.assertEqual(len(before["feedback"]), 1)

        status, body = self._request("POST", "/reset")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        after = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(after["tasks"], [])
        self.assertEqual(after["feedback"], [])
        self.assertEqual(after["reschedules"], [])
        self.assertEqual(self.read_action_log(), [])


if __name__ == "__main__":
    unittest.main()
