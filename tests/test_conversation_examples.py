"""Every student's real prompt receives a balanced bank, regardless of word overlap."""
import datetime as dt
from pathlib import Path
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.register_guard import register_policy, register_violations
from momotalk.student_registry import registered_keys


class ConversationExamplesTests(unittest.TestCase):
    def test_fragment_and_clear_reason_reach_the_model_as_one_unchanged_turn(self):
        now=dt.datetime(2026,12,6,0,20,26)
        rows=[('recv','무슨 일이야?','2026-12-06T00:20:18','live'),
              ('send','고냥','2026-12-06T00:20:24'),
              ('send','보고싶어서 연락했음',now.isoformat(),'request_end')]
        prompt,history=pl.assemble('mutsuki',rows,now=now)
        self.assertEqual('고냥\n보고싶어서 연락했음',history[-1]['parts'][0]['text'])
        self.assertIn('그 분명한 뜻을 기준으로 반응한다',prompt)
        self.assertIn('그 말만으로 자신도 같은 것을 보았다고 동조하지 않는다',prompt)
        self.assertIn('그냥\n보고 싶어서 연락했어.',prompt)
        _,literal=pl.assemble('mutsuki',[('send','고양이 얘기하고 싶어.',now.isoformat(),'request_end')],now=now)
        self.assertEqual('고양이 얘기하고 싶어.',literal[-1]['parts'][0]['text'])

    def test_daily_greeting_and_farewell_do_not_replace_the_voice_bank(self):
        for key in registered_keys():
            with self.subTest(student=key):
                p = pl.load_persona(key)
                self.assertEqual('voice_reference', p['few_shot_selection'])
                self.assertEqual(12, len(p['few_shot']))
                self.assertEqual([], p['teacher_few_shot'])
                for question in ['오늘 하루는 어땠니?', '안녕. 지금 뭐 하고 있어?', '심심해서 연락했어.', '잘 자.']:
                    self.assertEqual(p['few_shot'], pl.select_few_shots(p, question))
                self.assertTrue(all(not ex.get('context') for ex in p['few_shot']))

    def test_all_twelve_examples_reach_the_actual_prompt_without_becoming_history(self):
        now = dt.datetime(2026, 12, 4, 23, 54)
        for key in registered_keys():
            with self.subTest(student=key):
                p = pl.load_persona(key)
                prompt, history = pl.assemble(key, [('send', '오늘 하루는 어땠니?', now.isoformat(), 'request_end')], now=now)
                for ex in p['few_shot']:
                    self.assertIn(ex['user'], prompt)
                    for reply in ex['reply']:
                        self.assertIn(reply, prompt)
                self.assertEqual('오늘 하루는 어땠니?', history[-1]['parts'][0]['text'])
                note = pl.build_proactive_note('현재 활동', '최근 일정', persona=p)
                self.assertIn('현재 활동은 사실 확인용', note)

    def test_schedule_instructions_distinguish_actions_from_a_day_check_in(self):
        prompt, _ = pl.assemble('rio', [('send', '오늘 하루는 어땠니?', '2026-12-04T23:54:00')],
                                now=dt.datetime(2026,12,4,23,54))
        self.assertIn('이 목록을 보고할 필요가 없다', prompt)
        self.assertIn('안부에는 일과를 나열하지 않고', prompt)
        self.assertIn('실제 행동이나 계획을 묻는 질문에는', prompt)

    def test_examples_obey_existing_character_registers_and_allow_short_reactions(self):
        for key in registered_keys():
            p = pl.load_persona(key)
            with self.subTest(student=key):
                for ex in p['few_shot']:
                    self.assertFalse(register_violations(register_policy(p), ex['reply']), ex['user'])
        for key, reaction in [('ako', '네?'), ('noa', '아.'), ('haruka', '네.'), ('toki', '뿅.')]:
            self.assertFalse(register_violations(register_policy(pl.load_persona(key)), [reaction]))


if __name__ == '__main__':
    unittest.main()
