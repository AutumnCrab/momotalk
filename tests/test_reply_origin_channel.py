"""Use delivery records for the initiator; a text chat provides no face or voice."""
import copy
import datetime as dt
from pathlib import Path
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class ReplyOriginChannelTests(unittest.TestCase):
    def test_all_students_keep_teacher_initiation_after_old_conversation(self):
        rows = [('recv', 'OLD_STUDENT_OPENING', '2026-11-08T16:17:57', 'proactive'),
                ('send', 'OLD_TEACHER_REPLY', '2026-11-08T16:19:46'),
                ('recv', 'OLD_STUDENT_REPLY', '2026-11-08T16:20:32', 'live'),
                ('send', '미카~', '2026-11-16T10:44:39'),
                ('send', '뭐해?', '2026-11-16T10:44:41')]
        for path in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
            prompt, history = pl.assemble(path.stem, rows, now=dt.datetime(2026, 11, 16, 10, 44, 46))
            self.assertTrue('[현재 응답 경로 - 사실]' in prompt, path.stem)
            self.assertTrue('선생님이 먼저 연락해서 시작된 대화' in prompt, path.stem)
            self.assertTrue('[대화 매체 - 사실]' in prompt, path.stem)
            self.assertEqual('미카~\n뭐해?', history[-1]['parts'][0]['text'].split('경과]\n')[-1])

    def test_followup_does_not_change_origin_or_treat_wrong_generated_claim_as_evidence(self):
        rows = [('send', '미카~ 뭐해?', '2026-11-16T10:44:41'),
                ('recv', '목소리 듣고 싶어서 연락해봤어.', '2026-11-16T10:44:52', 'live'),
                ('send', '나도 보고 싶어서 연락했지.', '2026-11-16T10:45:53')]
        before = copy.deepcopy(rows)
        prompt, history = pl.assemble('mika', rows, now=dt.datetime(2026, 11, 16, 10, 45, 58))
        self.assertTrue('선생님이 먼저 연락해서 시작된 대화' in prompt)
        self.assertTrue('얼굴·표정·목소리를 직접 관찰한 정보는 없다' in prompt)
        self.assertEqual(rows, before)
        self.assertTrue('목소리 듣고 싶어서 연락해봤어' in str(history), 'do not rewrite saved conversations')

    def test_recent_and_late_replies_to_student_opening_keep_the_student_origin(self):
        for stamp in ('2026-11-16T10:44:00', '2026-11-15T14:00:00'):
            rows = [('recv', 'STUDENT_CONTACT', stamp, 'proactive'),
                    ('send', '늦었네. 무슨 일이야?', '2026-11-16T10:45:00')]
            prompt, _ = pl.assemble('nagisa', rows, now=dt.datetime(2026, 11, 16, 10, 45, 5))
            self.assertTrue('학생이 먼저 보낸 연락에 선생님이 답한 상황' in prompt)
            self.assertFalse('선생님이 먼저 연락해서 시작된 대화' in prompt)

    def test_metadata_fallback_and_proactive_generation_do_not_invent_teacher_contact(self):
        prompt, _ = pl.assemble('mika', [('send', '안녕')], now=dt.datetime(2026, 11, 16, 10, 45))
        self.assertTrue('[현재 응답 경로 - 사실]' in prompt)
        prompt, _ = pl.assemble('mika', [], now=dt.datetime(2026, 11, 16, 10, 45),
                               proactive_note='[선톡 상황] 학생이 먼저 말한다.')
        self.assertFalse('[현재 응답 경로 - 사실]' in prompt)
        self.assertTrue('[대화 매체 - 사실]' in prompt)


if __name__ == '__main__':
    unittest.main()
