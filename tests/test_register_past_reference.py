"""Past messages remain dated evidence when their wording or meaning is queried."""
import datetime as dt
from pathlib import Path
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class RegisterPastReferenceTests(unittest.TestCase):
    def test_late_question_keeps_the_time_of_the_original_opening_for_every_student(self):
        rows = [('recv', '창밖을 보다가 선생님 생각이 났어.', '2026-11-19T00:32:59', 'proactive'),
                ('send', '연락했었구나 미안. 어떤 생각을 했었어?', '2026-11-19T18:23:04')]
        for p in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
            prompt, _ = pl.assemble(p.stem, rows, now=dt.datetime(2026, 11, 19, 18, 23, 9))
            self.assertTrue('"시각": "2026-11-19T00:32:59"' in prompt, p.stem)
            self.assertTrue('[이전 발언을 묻는 질문]' in prompt)
            self.assertTrue('[말실수 지적에 대한 대응]' in prompt)

    def test_aru_has_unambiguous_basic_register_and_admits_a_real_register_slip(self):
        p = pl.load_persona('aru')
        self.assertEqual('선생님에게 항상 반말을 쓴다', p['speech_style'].split('.')[0])
        bank = p['few_shot'] + p.get('teacher_few_shot', [])
        self.assertTrue(any('존댓말' in x['user'] and '존댓말' in ''.join(x['reply'])
                            and '내가 언제' not in ''.join(x['reply']) for x in bank))

    def test_register_correction_uses_actual_sent_wording_without_inventing_a_slip(self):
        for previous, expected in (('선생님, 어디 계신가요?', True), ('감사해요.', True),
                                   ('선생님, 어디야?', False), ('가요.', False)):
            rows = [('recv', previous, '2026-11-19T19:21:49', 'proactive'),
                    ('send', '왜 존댓말을 써?', '2026-11-19T19:22:23')]
            prompt, _ = pl.assemble('aru', rows, now=dt.datetime(2026, 11, 19, 19, 22, 28))
            self.assertEqual(expected, '[실제 어미 확인]' in prompt)

    def test_old_polite_reply_is_not_used_to_admit_a_new_nonexistent_slip(self):
        rows = [('recv', '어디 계신가요?', '2026-11-18T10:00:00', 'live'),
                ('send', '다음에 봐.', '2026-11-18T10:01:00'),
                ('recv', '선생님, 안녕!', '2026-11-19T19:21:49', 'proactive'),
                ('send', '왜 존댓말을 써?', '2026-11-19T19:22:23')]
        prompt, _ = pl.assemble('aru', rows, now=dt.datetime(2026, 11, 19, 19, 22, 28))
        self.assertFalse('[실제 어미 확인]' in prompt)


if __name__ == '__main__':
    unittest.main()
