"""Affectionate bids are answered as requests, in each student's own voice."""
import copy
import datetime as dt
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl, event_loader as el
from momotalk.persona_features import select_few_shots
from momotalk.student_registry import registered_keys
from momotalk.register_guard import register_policy, register_violations


class AffectionateRequestTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(el, '_events_cache', []), patch.object(el, '_save_dates'),
                  patch.object(pl.weather, 'describe', return_value=''),
                  patch.object(pl.weather, 'is_bad_weather', return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.now = dt.datetime(2026, 12, 18, 21, 15, 39)

    def test_all_students_get_affection_acceptance_guidance_and_keep_their_register(self):
        for key in registered_keys():
            persona = pl.load_persona(key)
            rows = [['send', '안아줘\n어엉ㅇ', self.now.isoformat(), 'request_end']]
            before = copy.deepcopy(rows)
            prompt, history = pl.assemble(key, rows, now=self.now)
            for required in ('무릎베개', '부탁받은 행동을 먼저', '학생마다', '구체적인 위험', '다음에 만날 때'):
                self.assertTrue(required in prompt, (key, 'missing affectionate-request guidance'))
            self.assertTrue(persona['speech_style'] in prompt, key)
            self.assertTrue('[이번 답변의 친밀한 부탁]' in prompt, key)
            self.assertTrue('안아줘\n어엉ㅇ' in history[-1]['parts'][0]['text'])
            self.assertEqual(before, rows)

    def test_rio_example_accepts_the_reported_request_briefly_without_advice(self):
        persona = pl.load_persona('rio')
        example = next(e for e in persona['few_shot'] if e['user'] == '리오\n무릎베개\n어엉ㅇ')
        self.assertEqual(['그… 어쩔 수 없네. 다음에 만나면… 내 무릎이라도 괜찮으면 빌려줄게, 선생.'], example['reply'])
        self.assertFalse(register_violations(register_policy(persona), example['reply']))
        self.assertIn(example, select_few_shots(persona, example['user']))
        self.assertEqual(12, len(persona['few_shot']))
        self.assertTrue('받아주는 말' in persona['teacher_relationship']['when_teacher_shows_affection'])

    def test_remote_affection_examples_offer_the_next_meeting(self):
        for key, teacher in (('rio', '선생'), ('serika', '선생님'), ('toki', '선생님')):
            persona = pl.load_persona(key)
            example = next(e for e in persona['few_shot'] if e['user'] == (
                '리오\n무릎베개\n어엉ㅇ' if key == 'rio' else '안아줘ㅠㅠ'))
            self.assertTrue(any('다음에 만나면' in line for line in example['reply']), key)
            self.assertFalse(any('이리 와' in line or '이리 오십시오' in line for line in example['reply']), key)
            self.assertFalse(register_violations(register_policy(persona), example['reply']), key)

    def test_reported_fragmented_input_and_previous_bad_advice_remain_history_only(self):
        rows = [['send', '리오의 무릎베개르,ㄹ 받고싶어',
                 (self.now-dt.timedelta(seconds=22)).isoformat(), 'request_end'],
                ['recv', '너무 자책하지 마. 내가 옆에 있다고 상상해봐.',
                 (self.now-dt.timedelta(seconds=10)).isoformat(), 'live'],
                ['send', '리오', (self.now-dt.timedelta(seconds=4)).isoformat()],
                ['send', '무릎베개', (self.now-dt.timedelta(seconds=2)).isoformat()],
                ['send', '어엉ㅇ', self.now.isoformat(), 'request_end']]
        before = copy.deepcopy(rows)
        prompt, history = pl.assemble('rio', rows, now=self.now)
        self.assertEqual('리오\n무릎베개\n어엉ㅇ', pl.latest_teacher_input(rows))
        self.assertTrue(history[-1]['parts'][0]['text'].endswith('리오\n무릎베개\n어엉ㅇ'))
        self.assertTrue('상상해봐' in str(history))
        self.assertTrue('심호흡·진정부터 요구' in prompt)
        self.assertTrue('학생이 앞서 추측한 피로·자책' in prompt)
        self.assertEqual(before, rows)

    def test_definitions_translations_and_general_distress_are_not_treated_as_affection_requests(self):
        for text in ('무릎베개가 무슨 뜻이야?', '안아줘라는 표현을 영어로 번역해줘.',
                     '무릎베개 하는법을 설명해줘.', '그냥 슬퍼. 내 얘기 좀 들어줘.',
                     '무릎베개는 싫어.', '무릎베개 그만해.'):
            rows = [['send', text, self.now.isoformat(), 'request_end']]
            self.assertEqual('', pl.build_affection_request_note(rows))
        rows = [['send', '안아줘ㅠㅠ', self.now.isoformat(), 'request_end']]
        before = copy.deepcopy(rows)
        self.assertTrue(pl.build_affection_request_note(rows))
        self.assertEqual(before, rows)
        prompt, _ = pl.assemble('rio', rows, now=self.now, proactive_note='학생이 먼저 보낸다.')
        self.assertNotIn('[이번 답변의 친밀한 부탁]', prompt)


if __name__ == '__main__':
    unittest.main()
