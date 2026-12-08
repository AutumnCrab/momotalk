"""Offline checks for resuming a conversation without reviving an old situation."""
import datetime as dt
from pathlib import Path
import sys
from pathlib import Path
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl

OLD = dt.datetime(2026, 10, 17, 19, 9, 27)
NOW = dt.datetime(2026, 10, 20, 1, 31, 15)


def rows(reason='live', current='빰빠카밤', previous=OLD):
    return [('recv', '여유가 생기시면 말씀해 주세요.', previous.isoformat(), reason),
            ('send', current, NOW.isoformat())]


class ConversationResume(unittest.TestCase):
    def test_reported_aris_gap_is_promoted_from_history_to_system_context(self):
        prompt, history = pl.assemble('aris', rows(), now=NOW)
        self.assertTrue('[대화 재개]' in prompt)
        for value in ('2026-10-17 19:09', '2026-10-20 01:31', '2일 6시간', '하루 이상 지난 일', '기다렸'):
            self.assertTrue(value in prompt, value)
        self.assertEqual('[대화 날짜: 2026-10-20 01:31]\n[2일 6시간 경과]\n빰빠카밤', history[-1]['parts'][0]['text'])
        self.assertTrue('여유가 생기시면' in str(history))

    def test_expired_proactive_message_is_not_described_as_just_sent(self):
        prompt, history = pl.assemble('aris', rows(reason='proactive'), now=NOW)
        self.assertTrue('[대화 재개]' in prompt)
        self.assertFalse('[방금 먼저 말 건 상황 - 사실]' in prompt)
        self.assertEqual('model', history[0]['role'])

    def test_recent_proactive_continuity_and_sixty_minute_boundary(self):
        recent = NOW - dt.timedelta(minutes=59, seconds=59)
        prompt, _ = pl.assemble('aris', rows(reason='proactive', previous=recent), now=NOW)
        self.assertFalse('[대화 재개]' in prompt)
        self.assertTrue('[방금 먼저 말 건 상황 - 사실]' in prompt)
        prompt, _ = pl.assemble('aris', rows(previous=NOW-dt.timedelta(minutes=60)), now=NOW)
        self.assertTrue('[대화 재개]' in prompt)

    def test_batched_current_messages_share_the_same_reentry(self):
        current = rows()
        current.append(('send', '아리스, 안녕!', (NOW+dt.timedelta(seconds=3)).isoformat()))
        prompt, history = pl.assemble('aris', current, now=NOW+dt.timedelta(seconds=8))
        self.assertTrue('[대화 재개]' in prompt)
        self.assertTrue(history[-1]['parts'][0]['text'].endswith('빰빠카밤\n아리스, 안녕!'))
        self.assertEqual('빰빠카밤\n아리스, 안녕!', pl.latest_teacher_input(current))

    def test_ui_notices_do_not_hide_the_gap_and_legacy_timestamps_do_not_crash(self):
        current = rows()
        current.insert(1, ('absent', '자는 중', (NOW-dt.timedelta(seconds=10)).isoformat()))
        current.insert(2, ('recv', '오류', (NOW-dt.timedelta(seconds=5)).isoformat(), 'live_error'))
        prompt, _ = pl.assemble('aris', current, now=NOW)
        self.assertTrue('[대화 재개]' in prompt)
        for current in ([], [('send', '안녕')], [('recv', '응'), ('send', '안녕')],
                        [('recv', '응', 'invalid'), ('send', '안녕', NOW.isoformat())]):
            prompt, _ = pl.assemble('aris', current, now=NOW)
            self.assertFalse('[대화 재개]' in prompt)

    def test_all_students_keep_history_and_can_explicitly_continue_an_old_topic(self):
        for path in sorted((SOURCE / 'prompts').glob('*.json')):
            current = rows(current='지난번 이야기 이어서 하자.')
            before = list(current)
            prompt, history = pl.assemble(path.stem, current, now=NOW)
            self.assertTrue('[대화 재개]' in prompt, path.stem)
            self.assertTrue('예전 용건을 명시적으로 이어 말하면' in prompt, path.stem)
            self.assertTrue('지난번 이야기 이어서 하자.' in history[-1]['parts'][0]['text'])
            self.assertEqual(before, current)


if __name__ == '__main__':
    unittest.main(verbosity=1)
