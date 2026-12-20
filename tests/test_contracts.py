import json
from pathlib import Path
import re
import unittest

from alcovia.actions import prepare_escalation, prepare_feedback
from alcovia.time_utils import parse_date, parse_timestamp
from alcovia.tool_definitions import tool_definitions


DATA = Path(__file__).resolve().parents[1] / "data"


class ContractTests(unittest.TestCase):
    def test_definitions_match_supplied_calls(self):
        definitions = tool_definitions()
        by_name = {item["name"]: item["parameters"] for item in definitions}
        examples = json.loads((DATA / "sample_calls.json").read_text())
        self.assertEqual(len(definitions), 8)
        self.assertEqual(set(by_name), {example["tool"] for example in examples})
        for example in examples:
            with self.subTest(tool=example["tool"]):
                schema = by_name[example["tool"]]
                args = example["request"]["args"]
                self.assertEqual(schema["type"], "object")
                self.assertTrue(set(schema["required"]) <= set(args))
                self.assertTrue(set(args) <= set(schema["properties"]))
                for key, value in args.items():
                    prop = schema["properties"][key]
                    self.assertIsInstance(value, str)
                    if "pattern" in prop:
                        self.assertIsNotNone(re.search(prop["pattern"], value))
                    if "enum" in prop:
                        self.assertIn(value, prop["enum"])
                    if prop.get("format") == "date":
                        self.assertIsNotNone(parse_date(value))
                    if key == "new_datetime":
                        self.assertIsNotNone(parse_timestamp(value))

    def test_definitions_are_independent(self):
        first = tool_definitions()
        first[0]["parameters"]["properties"].clear()
        self.assertIn("name", tool_definitions()[0]["parameters"]["properties"])


class ActionPreparationTests(unittest.TestCase):
    def test_escalation_record(self):
        student = {"student_id": "ST001", "coach_id": "C01"}
        task = prepare_escalation(student, "  scheduling  ", "Session timing needs discussion.")
        self.assertTrue(task["task_id"].startswith("T-"))
        self.assertEqual(task["student_id"], "ST001")
        self.assertEqual(task["coach_id"], "C01")
        self.assertEqual(task["reason"], "scheduling")
        self.assertEqual(task["summary"], "Session timing needs discussion.")
        self.assertNotEqual(task["task_id"], prepare_escalation(student, "scheduling", "Details")["task_id"])

    def test_escalation_requires_complete_record_and_text(self):
        student = {"student_id": "ST001", "coach_id": "C01"}
        for row, reason, summary in (
            ({"student_id": "ST001"}, "reason", "summary"),
            (student, "", "summary"),
            (student, "reason", "  "),
            (student, "x" * 121, "summary"),
            (student, "reason", "x" * 2001),
        ):
            with self.subTest(reason=reason[:10]), self.assertRaises(ValueError):
                prepare_escalation(row, reason, summary)

    def test_feedback_record_preserves_text(self):
        text = "  The exercise took longer.\nMore time would help.  "
        feedback = prepare_feedback("ST001", text)
        self.assertTrue(feedback["feedback_id"].startswith("FB-"))
        self.assertEqual(feedback["student_id"], "ST001")
        self.assertEqual(feedback["text"], text)
        self.assertNotEqual(feedback["feedback_id"], prepare_feedback("ST001", text)["feedback_id"])

    def test_feedback_requires_text(self):
        for text in ("", " \n ", None, "x" * 4001):
            with self.subTest(text_type=type(text)), self.assertRaises(ValueError):
                prepare_feedback("ST001", text)


if __name__ == "__main__":
    unittest.main()
