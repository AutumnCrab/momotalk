"""Past plans stay attached to their original calendar date after more replies."""
import datetime as dt
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class HistoryDateTests(unittest.TestCase):
    def test_old_visit_has_dates_even_without_a_new_reengagement_note(self):
        rows = [
            ('send', '오늘 8시에 밀레니엄에 가는데 잠깐 만나러갈게.', '2026-12-01T16:08:29', 'request_end'),
            ('recv', '8시까지 부실에서 기다리고 있겠습니다.', '2026-12-01T16:08:41', 'live'),
            ('recv', '선생님, 저녁 식사는 하셨나요?', '2026-12-06T19:18:51', 'proactive'),
            ('send', '지금 밥 먹고 있어.', '2026-12-06T19:19:18', 'request_end'),
            ('recv', '맛있게 드세요.', '2026-12-06T20:00:35', 'live'),
            ('send', '오늘도 기운차서 좋네.', '2026-12-06T20:00:45', 'request_end'),
        ]
        prompt, history = pl.assemble('aris', rows, now=dt.datetime(2026, 12, 6, 20, 0, 45))
        self.assertNotIn('[대화 재개]', prompt)
        self.assertIn('[대화 날짜: 2026-12-01', history[0]['parts'][0]['text'])
        self.assertIn('[대화 날짜: 2026-12-06', history[2]['parts'][0]['text'])
        self.assertIn('선생님의 실제 발화 날짜와 명시된 대상 날짜', prompt)
        self.assertIn('학생이 기다리겠다고 한 말', prompt)
        self.assertTrue(history[0]['parts'][0]['text'].endswith(rows[0][1]))

    def test_truncated_window_and_old_only_history_keep_their_date(self):
        rows = [('send', '오늘 8시에 갈게.', '2026-12-01T16:00:00'),
                ('recv', '8시까지 기다리겠습니다.', '2026-12-01T16:00:10'),
                ('send', '반가워.', '2026-12-06T20:00:00')]
        p, history = pl.assemble('aris', rows, history_limit=2, now=dt.datetime(2026, 12, 6, 20))
        self.assertEqual(['model', 'user'], [r['role'] for r in history])
        self.assertIn('[대화 날짜: 2026-12-01', history[0]['parts'][0]['text'])
        self.assertIn('[대화 날짜: 2026-12-06', history[1]['parts'][0]['text'])
        _, old = pl.assemble('aris', rows[:2], now=dt.datetime(2026, 12, 6, 20))
        self.assertIn('[대화 날짜: 2026-12-01', old[0]['parts'][0]['text'])

    def test_future_dated_plans_and_same_day_user_bursts_are_not_deleted(self):
        rows = [('send', '12월 10일에 만나러 갈게.', '2026-12-01T16:00:00'),
                ('recv', '알겠습니다.', '2026-12-01T16:00:10'),
                ('send', '응응', '2026-12-06T20:00:00'),
                ('send', '잘 지냈어?', '2026-12-06T20:00:02', 'request_end')]
        prompt, history = pl.assemble('aris', rows, now=dt.datetime(2026, 12, 6, 20))
        self.assertIn(rows[0][1], history[0]['parts'][0]['text'])
        self.assertIn('명시된 미래 날짜나 반복 일정은 원래 범위대로', prompt)
        self.assertTrue(history[-1]['parts'][0]['text'].endswith('응응\n잘 지냈어?'))
        same_day = rows[-2:]
        _, recent = pl.assemble('aris', same_day, now=dt.datetime(2026, 12, 6, 20))
        self.assertEqual('응응\n잘 지냈어?', recent[-1]['parts'][0]['text'])
        self.assertEqual('옛 인사', pl.build_history([('send', '옛 인사')])[0]['parts'][0]['text'])

    def test_identical_student_greetings_on_different_days_keep_both_dates(self):
        rows = [('recv', '선생님.', '2026-12-01T16:00:00', 'proactive'),
                ('recv', '선생님.', '2026-12-06T16:00:00', 'proactive')]
        _, history = pl.assemble('aris', rows, now=dt.datetime(2026, 12, 6, 16))
        self.assertEqual(2, len(history))
        self.assertIn('[대화 날짜: 2026-12-01', history[0]['parts'][0]['text'])
        self.assertIn('[대화 날짜: 2026-12-06', history[1]['parts'][0]['text'])


if __name__ == '__main__':
    unittest.main()
