"""Keep the initiating student and confirmed facts in the actual reply prompt."""
import datetime as dt
from pathlib import Path
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class ConversationStateTests(unittest.TestCase):
    def test_all_students_keep_initiator_after_greeting_and_question(self):
        rows = [('recv', '선생, 아직 안 자고 있었어?', '2026-11-06T03:44:55', 'proactive'),
                ('recv', '이제 집으로 돌아가는 길이야.', '2026-11-06T03:44:57', 'proactive'),
                ('send', '안녕! 날이 추운데 오늘도 순찰이야?', '2026-11-06T03:45:10')]
        for path in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
            prompt, history = pl.assemble(path.stem, rows, now=dt.datetime(2026, 11, 6, 3, 45, 15))
            self.assertTrue('[발신자와 대화 상태 유지]' in prompt, path.stem)
            self.assertTrue('답장이 왔으므로 깨어 있는지도 다시 묻지 않는다' in prompt)
            self.assertGreater(prompt.index('[방금 먼저 말 건 상황 - 사실]'), prompt.index('[출력 형식'))
            self.assertEqual(rows[-1][1], history[-1]['parts'][0]['text'])
            self.assertEqual(rows[1][1], history[1]['parts'][0]['text'])


if __name__ == '__main__':
    unittest.main()
