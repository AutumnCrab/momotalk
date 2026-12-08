"""A new proactive exchange remains detectable after older conversations."""
import datetime as dt
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class ReplyFlowTests(unittest.TestCase):
    def test_old_reply_does_not_cancel_new_opening_and_acceptance(self):
        old = [('send', '좋은 밤 보내.', '2026-11-08T14:48:12'),
               ('recv', '네, 선생님.', '2026-11-08T14:48:25', 'live')]
        opening = [('recv', '자료 검토를 부탁드려도 될까요?', '2026-11-10T15:21:04', 'proactive'),
                   ('recv', '남은 질문을 보내드리고 싶어요.', '2026-11-10T15:21:06', 'proactive')]
        answer = [('send', '안녕 노아', '2026-11-10T15:21:15'),
                  ('send', '보내주면 검토할게! 고생이 많아.', '2026-11-10T15:21:19')]
        self.assertEqual([r[1] for r in opening], pl._detect_proactive_burst(old + opening + answer))
        prompt, history = pl.assemble('noa', old + opening + answer,
                                      now=dt.datetime(2026, 11, 10, 15, 21, 25))
        self.assertTrue('[방금 먼저 말 건 상황 - 사실]' in prompt)
        self.assertTrue('[발화자별 실제 내용]' in prompt)
        self.assertTrue('학생인 네가 먼저 보낸 말' in prompt)
        self.assertTrue('이번에 선생님이 답한 말' in prompt)
        self.assertTrue('검토 완료로 바꾸지 않는다' in prompt)
        self.assertTrue(answer[-1][1] in history[-1]['parts'][0]['text'])
        self.assertEqual('[대화 날짜: 2026-11-08 14:48]\n' + old[0][1], history[0]['parts'][0]['text'])
        self.assertIsNone(pl._detect_proactive_burst(old + opening + answer + [
            ('recv', '네, 보내드릴게요.', '2026-11-10T15:21:28', 'live')]))


if __name__ == '__main__':
    unittest.main()
