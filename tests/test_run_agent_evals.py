import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.run_agent_evals import load_cases, run_case


def reply(conversation_id="conversation-1", status="answer"):
    return {"conversation_id": conversation_id, "message_id": "message", "text": "Ответ",
            "status": status, "offers": [], "sources": [{"source_id": "verified"}],
            "requirements": {}, "manager_reason": None}


class AgentEvalTests(unittest.TestCase):
    def setUp(self):
        self.case = {"case_id": "test-case", "validation_status": "approved", "split": "dev",
                     "messages": [{"role": "user", "text": "Первый вопрос"},
                                  {"role": "user", "text": "Уточнение"}]}

    def test_pending_and_holdout_cases_are_excluded_from_dev(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            rows = [self.case, dict(self.case, validation_status="pending_review"),
                    dict(self.case, split="holdout")]
            path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
            cases, digest = load_cases(path, "dev")
            self.assertEqual(cases, [self.case])
            self.assertEqual(len(digest), 64)
            path.write_text(json.dumps(rows[1]), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "No approved cases"):
                load_cases(path, "dev")

    def test_followup_reuses_conversation_and_checks_final_response(self):
        requests = []

        def send(payload):
            requests.append(payload)
            return reply()

        self.case["automated_checks"] = {"statuses": ["answer"], "source_ids": ["verified"]}
        result = run_case(self.case, send)
        self.assertIsNone(requests[0]["conversation_id"])
        self.assertEqual(requests[1]["conversation_id"], "conversation-1")
        self.assertNotEqual(requests[0]["request_id"], requests[1]["request_id"])
        self.assertEqual(result["expectation_check"], "passed")
        self.assertEqual(result["semantic_review"], "pending")

    def test_invalid_response_shape_and_changed_conversation_are_reported(self):
        replies = iter([reply(), reply(conversation_id="new", status=[])])
        result = run_case(self.case, lambda _: next(replies))
        self.assertIn("turn_2:conversation_id_changed", result["formal_errors"])
        self.assertIn("turn_2:invalid_status", result["formal_errors"])
        self.assertEqual(result["expectation_check"], "not_configured")

    def test_missing_expected_source_is_detected(self):
        self.case["automated_checks"] = {"source_ids": ["required"]}
        result = run_case(self.case, lambda _: reply())
        self.assertIn("missing_expected_source_ids", result["formal_errors"])
        self.assertEqual(result["expectation_check"], "failed")
