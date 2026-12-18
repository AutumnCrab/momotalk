"""Short activity questions and reciprocal chat replies preserve their intent."""
import copy
import datetime as dt
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl, event_loader as el
from momotalk.gemini_client import correct_student_messages
from momotalk.register_guard import register_policy, register_violations


class TokiCasualInputTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(el, '_events_cache', []), patch.object(el, '_save_dates'),
                  patch.object(pl.weather, 'describe', return_value=''),
                  patch.object(pl.weather, 'is_bad_weather', return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.now = dt.datetime(2026, 12, 15, 22, 40)

    def test_short_question_reaches_prompt_without_rewriting_history(self):
        for text in ('므함', '무함', '뭐행'):
            rows = [['send', '뿅', (self.now-dt.timedelta(minutes=2)).isoformat(), 'request_end'],
                    ['recv', '뿅.', (self.now-dt.timedelta(seconds=90)).isoformat(), 'live'],
                    ['send', text, self.now.isoformat(), 'request_end']]
            before = copy.deepcopy(rows)
            prompt, history = pl.assemble('toki', rows, now=self.now)
            self.assertEqual(text, pl.latest_teacher_input(rows))
            self.assertTrue(history[-1]['parts'][0]['text'].endswith(text))
            self.assertTrue('므함' in prompt and '현재 행동을 묻는' in prompt)
            self.assertTrue('용건을 되묻지' in prompt)
            self.assertEqual(before, rows)

    def test_split_reply_is_one_answer_and_has_a_correct_first_person_example(self):
        rows = [['recv', '선생님은 무엇을 하고 계십니까?',
                 (self.now-dt.timedelta(seconds=10)).isoformat(), 'live'],
                ['send', '토키랑', (self.now-dt.timedelta(seconds=1)).isoformat()],
                ['send', '이야기', self.now.isoformat(), 'request_end']]
        before = copy.deepcopy(rows)
        prompt, history = pl.assemble('toki', rows, now=self.now)
        self.assertEqual('토키랑\n이야기', pl.latest_teacher_input(rows))
        self.assertTrue(history[-1]['parts'][0]['text'].endswith('토키랑\n이야기'))
        self.assertTrue('저도 그렇습니다.' in prompt)
        self.assertTrue('기쁨·감사 문장을 의례적으로 덧붙이지 않는다' in prompt)
        self.assertEqual(before, rows)

    def test_examples_keep_toki_register_short_play_and_bank_size(self):
        persona = pl.load_persona('toki')
        examples = {example['user']: example['reply'] for example in persona['few_shot']}
        self.assertEqual(['저도 그렇습니다.'], examples['토키랑\n이야기'])
        self.assertEqual(['뿅.'], examples['뿅'])
        self.assertEqual(12, len(persona['few_shot']))
        for example in persona['few_shot']:
            self.assertFalse(register_violations(register_policy(persona), example['reply']))
        reply = examples['토키랑\n이야기']
        self.assertEqual(reply, correct_student_messages('toki', reply))


if __name__ == '__main__':
    unittest.main()
