"""Offline checks for preserving a student's opening message at the API boundary."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk.gemini_client import _sanitize_contents
from momotalk.persona_loader import build_history, build_continuity_note


class ProactiveHistoryTests(unittest.TestCase):
    def test_truncated_assistant_first_history_does_not_claim_student_initiated_contact(self):
        history = [{'role': 'model', 'parts': [{'text': 'PAST_REPLY'}]},
                   {'role': 'user', 'parts': [{'text': 'NEW_TEACHER_MESSAGE'}]}]
        transmitted = _sanitize_contents(history)
        self.assertNotIn('학생이 먼저 연락한', transmitted[0]['parts'][0]['text'])
        self.assertEqual(history, transmitted[1:])

    def test_opening_student_messages_survive_api_preparation(self):
        rows = [
            ["recv", "선생님, 지금 잠시 시간 괜찮으세요?", "2026-10-02T16:45:40", "proactive"],
            ["recv", "사후 점검 기록을 정리하고 있습니다.", "2026-10-02T16:45:43", "proactive"],
            ["send", "아야네 안녕!", "2026-10-02T16:46:04"],
            ["send", "혹시 어떤 걸까?", "2026-10-02T16:46:09"],
        ]
        history = build_history(rows)
        transmitted = _sanitize_contents(history)
        self.assertEqual("user", transmitted[0]["role"])
        self.assertEqual(history, transmitted[1:])
        self.assertEqual("model", history[0]["role"])

    def test_normal_and_empty_history_are_unchanged(self):
        history = [{"role": "user", "parts": [{"text": "안녕"}]}]
        self.assertEqual(history, _sanitize_contents(history))
        self.assertEqual([], _sanitize_contents([]))

    def test_first_reply_does_not_restart_or_invent_a_request(self):
        note = build_continuity_note(["기록을 정리하고 있습니다."])
        self.assertIn("인사나 자기소개", note)
        self.assertIn("숨겨진 용건", note)


if __name__ == "__main__":
    unittest.main()
