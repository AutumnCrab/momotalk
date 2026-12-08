"""Pilot voice references must not become scripted replies or false history."""
import ast
import copy
import datetime as dt
import json
from pathlib import Path
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.persona_features import MAX_FIELD_CHARS, select_few_shots
from momotalk.student_validation import validate_persona

ROOT = Path(__file__).resolve().parents[1]
PILOT = ('hina', 'hoshino', 'mika')
NOW = dt.datetime(2026, 10, 28, 14, 0)


class VoiceReferenceTests(unittest.TestCase):
    def test_pilot_uses_twelve_short_voice_pairs_without_story_bank(self):
        for key in PILOT:
            p = pl.load_persona(key)
            self.assertEqual('voice_reference', p.get('few_shot_selection'), key)
            self.assertEqual(12, len(p['few_shot']))
            self.assertEqual([], p['teacher_few_shot'])
            self.assertEqual(3, sum(e.get('voice_anchor') is True for e in p['few_shot']))
            self.assertFalse(any(e.get('context') for e in p['few_shot']))

    def test_voice_selection_keeps_all_pairs_without_question_matching(self):
        for key in PILOT:
            p = pl.load_persona(key)
            selected = select_few_shots(p, p['few_shot'][-1]['user'])
            self.assertEqual(selected, select_few_shots(p, 'UNRELATED_INPUT'))
            self.assertEqual(p['few_shot'], selected)
            self.assertLessEqual(len(select_few_shots(p, limit=1)), 1)
            self.assertEqual([], select_few_shots(p, limit=0))
            self.assertEqual([], select_few_shots(p, budget=1))

    def test_voice_prompt_contains_question_reply_pairs_but_not_story_history(self):
        p = copy.deepcopy(pl.load_persona('hina'))
        p['few_shot_selection'] = 'voice_reference'
        p['few_shot'] = [{'user': 'QUESTION_SENTINEL', 'reply': ['EXPRESSION_SENTINEL'],
                          'voice_anchor': True, 'voice_tone': '평상시'}]
        p['teacher_few_shot'] = [{'user': 'STORY_SENTINEL', 'reply': ['STORY_REPLY']}]
        prompt = pl.build_system_prompt(p, now=NOW, user_text='QUESTION_SENTINEL')
        self.assertTrue('[대화 예시]' in prompt)
        self.assertTrue('EXPRESSION_SENTINEL' in prompt)
        self.assertTrue('QUESTION_SENTINEL' in prompt)
        self.assertFalse('STORY_SENTINEL' in prompt)
        self.assertFalse('STORY_REPLY' in prompt)

    def test_voice_mode_skips_story_examples_and_dedupes_whole_pairs(self):
        p = {'few_shot_selection': 'voice_reference', 'few_shot': [
            {'user': 'a', 'reply': ['same'], 'voice_anchor': True},
            {'user': 'a', 'reply': ['same'], 'voice_anchor': True},
            {'user': 'b', 'reply': ['same'], 'voice_anchor': True},
            {'user': 'c', 'reply': ['hidden'], 'voice_anchor': True,
             'context': [{'speaker': 'student', 'text': 'past story'}]}]}
        self.assertEqual(['a', 'b'], [x['user'] for x in select_few_shots(p)])

    def test_voice_budget_includes_rendered_questions(self):
        p = {'few_shot_selection': 'voice_reference', 'few_shot': [
            {'user': 'QUESTION_TOO_LONG_FOR_THE_BUDGET', 'reply': ['x']},
            {'user': 'short', 'reply': ['ok']}]}
        self.assertEqual(['short'], [x['user'] for x in select_few_shots(p, budget=10)])

    def test_assembled_pilot_prompt_contains_every_short_pair(self):
        for key in PILOT:
            p = pl.load_persona(key)
            prompt, history = pl.assemble(key, [('send', 'NEW_INPUT', NOW.isoformat())], now=NOW)
            for ex in p['few_shot']:
                self.assertIn(ex['user'], prompt)
                for reply in ex['reply']:
                    self.assertIn(reply, prompt)
            self.assertEqual('NEW_INPUT', history[-1]['parts'][0]['text'])

    def test_shared_rules_do_not_suppress_all_personal_expression(self):
        for key in ('hoshino', 'mutsuki'):
            prompt = pl.build_system_prompt(pl.load_persona(key), now=NOW)
            self.assertNotIn('선생님 말에 오직 그 말에만 대답한다', prompt)
            self.assertNotIn('가장 자연스러운 한 마디로 끝낸다', prompt)
            self.assertNotIn('주어진 사실만 담백하게 반영해 말한다', prompt)
            self.assertIn('[끝인사]', prompt)
            self.assertIn('[턴 간 의미 중복 금지', prompt)
            self.assertIn('[사실 기반 발화]', prompt)

    def test_proactive_voice_mode_does_not_force_an_activity_report(self):
        legacy = pl.build_proactive_note('서류 정리', '최근 일정')
        legacy_persona = dict(pl.load_persona('mutsuki'), few_shot_selection='legacy')
        self.assertEqual(legacy, pl.build_proactive_note('서류 정리', '최근 일정', persona=legacy_persona))
        for key in PILOT:
            note = pl.build_proactive_note('서류 정리', '최근 일정', persona=pl.load_persona(key))
            self.assertTrue('현재 활동은 사실 확인용' in note)
            self.assertTrue('근황 보고로 이어갈 필요는 없다' in note)
            self.assertFalse('그냥 지금 하는 일이나 근황을' in note)
            self.assertTrue('설명할 내용 없는 용건 암시' in note)

    def test_replies_keep_real_history_and_focus_on_actual_feedback(self):
        rows = [('recv', 'REPORT_SENTINEL 검토해줄래?', NOW.isoformat(), 'proactive'),
                ('send', '두 항목을 나누는 게 좋겠어.', NOW.isoformat())]
        for key in PILOT:
            prompt, history = pl.assemble(key, rows, now=NOW)
            self.assertTrue('[이번 답변의 초점]' in prompt)
            self.assertTrue('안부에는 하루의 느낌이나 상태' in prompt)
            self.assertTrue('검토 의견·수락·거절' in prompt)
            self.assertTrue('[방금 먼저 말 건 상황 - 사실]' in prompt)
            self.assertEqual(rows[0][1], history[0]['parts'][0]['text'])
            self.assertEqual(rows[1][1], history[-1]['parts'][0]['text'])

    def test_new_profiles_validate_without_omitting_rule_blocks(self):
        roster = json.loads((ROOT / 'data/dialogues.json').read_text(encoding='utf-8'))['characters']
        places = json.loads((ROOT / 'data/places.json').read_text(encoding='utf-8'))
        for key in PILOT:
            p = pl.load_persona(key)
            report = validate_persona(p, roster, places)
            self.assertTrue(report['ok'], report['errors'])
            for field in ('speech_patterns', 'speech_constraints', 'teacher_relationship', 'behavior_rules'):
                self.assertLessEqual(len(json.dumps(p[field], ensure_ascii=False, separators=(',', ':'))), MAX_FIELD_CHARS)
            bad = copy.deepcopy(p)
            bad['few_shot'] = []
            self.assertFalse(validate_persona(bad, roster, places)['ok'])

    def test_legacy_examples_still_include_their_original_anchor(self):
        p = pl.load_persona('mutsuki')
        self.assertIn(p['few_shot'][0], select_few_shots(p, '오늘도 고마워'))

    def test_proactive_caller_passes_the_current_persona(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == 'build_proactive_note']
        self.assertTrue(calls)
        self.assertTrue(all(any(k.arg == 'persona' for k in call.keywords) for call in calls))


if __name__ == '__main__':
    unittest.main()
