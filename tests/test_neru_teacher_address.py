"""Neru keeps her informal voice while calling the teacher '선생'."""
import datetime as dt
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl, event_loader as el
from momotalk.gemini_client import correct_student_messages
from momotalk.register_guard import enforce_register, register_policy, register_violations


class NeruTeacherAddressTests(unittest.TestCase):
    def test_reported_reply_corrects_only_the_address_words(self):
        raw = ['야, 선생. 갑자기 웬일이야?',
               '방금 저녁 먹고 느긋하게 쉬고 있었지. 너는 뭐 하고 있었는데?']
        expected = ['선생. 갑자기 웬일이야?',
                    '방금 저녁 먹고 느긋하게 쉬고 있었지. 선생은 뭐 하고 있었는데?']
        self.assertEqual(expected, correct_student_messages('neru', raw))
        self.assertEqual(expected, correct_student_messages('neru', expected))

    def test_user_provided_voice_example_stays_intact(self):
        messages = ['오, 선생이잖아!', '나? 그냥 집에서 멍하니 있었지. 크하하!',
                    '선생은 무슨 일이라도 있었어?']
        self.assertEqual(messages, correct_student_messages('neru', messages))
        self.assertEqual(['요, 선생!'], correct_student_messages('neru', ['요, 선생!']))

    def test_yo_greeting_is_not_mistaken_for_a_polite_verb_ending(self):
        policy = register_policy(pl.load_persona('neru'))
        greeting = ['요, 선생!', '잘 지냈어?']
        self.assertFalse(register_violations(policy, greeting))
        self.assertEqual(greeting, enforce_register(policy, greeting, lambda *args: self.fail('greeting needs no paid repair')))
        self.assertTrue(register_violations(policy, ['안녕하세요, 선생!']))
        self.assertTrue(register_violations(policy, ['요, 선생! 잘 지내셨어요?']))

    def test_stock_laughter_is_not_attached_to_ordinary_examples(self):
        persona = pl.load_persona('neru')
        examples = persona['few_shot']
        laughter = [e for e in examples if any('크하하' in s for s in e['reply'])]
        self.assertLess(len(laughter), len(examples) / 3)
        for e in examples:
            if e['user'] in ('네 덕분에 도움이 됐어.', '아니, 선생님도 일해야지. 흑흑.'):
                self.assertFalse(any('크하하' in s for s in e['reply']))
        self.assertTrue('웃음 없이도' in persona['speech_style'])

    def test_adjacent_address_is_not_repeated_after_pronoun_correction(self):
        raw = ['뭐야, 이 시간에 일이라니... 야, 선생! 너는 주말 밤에 도대체 뭘 그렇게까지 하는 거야?',
               '너무 무리하지 마. 적당히 하다가 얼른 쉬어야지, 안 그러면 내일 아침에 골골댈 거 뻔하잖아.']
        expected = ['뭐야, 이 시간에 일이라니... 선생! 주말 밤에 도대체 뭘 그렇게까지 하는 거야?', raw[1]]
        self.assertEqual(expected, correct_student_messages('neru', raw))
        for separator in (', ', '. ', '! ', '? ', '… ', '\n'):
            line = '선생' + separator + '선생은 괜찮아?'
            result = correct_student_messages('neru', [line])
            self.assertEqual(['선생' + separator + '괜찮아?'], result)
            self.assertEqual(result, correct_student_messages('neru', result))
        quoted = ['"오, 선생! 선생은 뭐 해?"라는 대사야.']
        self.assertEqual(quoted, correct_student_messages('neru', quoted))

    def test_quotes_compound_words_and_other_students_are_preserved(self):
        messages = ["'야, 선생. 너는 뭐 해?'라는 대사.",
                    '네루야, 하는 소리 들었어. 야경도 좋지. 이건 내 이야기야.']
        self.assertEqual(messages, correct_student_messages('neru', messages))
        self.assertEqual(['야, 너는 뭐 해?'], correct_student_messages('hoshino', ['야, 너는 뭐 해?']))

    def test_question_examples_use_the_user_corrected_ending(self):
        persona = pl.load_persona('neru')
        self.assertTrue('~거야?·~했어?·~있어?' in persona['speech_style'])
        self.assertFalse('~냐' in persona['speech_style'])
        replies = [line for example in persona['few_shot'] for line in example['reply']]
        replies += [line for values in persona['birthday_few_shot'].values() for line in values]
        self.assertFalse(any('냐?' in line for line in replies))
        self.assertTrue('아직도 일하고 있는 거야? 선생도 고생이네.' in replies)
        self.assertTrue('요, 선생! 잘 지냈어?' in replies)

    def test_address_rule_and_user_example_reach_the_real_prompt(self):
        now = dt.datetime(2026, 12, 13, 19, 48)
        rows = [['send', '네루쟌\n안녕\n무하니', now.isoformat()]]
        with patch.object(el, '_events_cache', []), patch.object(el, '_save_dates'), patch.object(
                pl.weather, 'describe', return_value=''), patch.object(pl.weather, 'is_bad_weather', return_value=False):
            persona = pl.load_persona('neru')
            prompt, history = pl.assemble('neru', rows, now=now)
        for required in ('오, 선생이잖아!', '나? 그냥 집에서 멍하니 있었지. 크하하!',
                         '선생은 무슨 일이라도 있었어?', '선생을 야라고 부르거나 너는으로 지칭하지 않는다'):
            self.assertTrue(required in prompt, 'missing Neru voice/address guidance')
        self.assertTrue('무하니' in str(history))
        self.assertNotIn('[취침 전 대화]', prompt)
        self.assertEqual(12, len(persona['few_shot']))

    def test_opening_examples_do_not_become_a_continuing_reply_instruction(self):
        now = dt.datetime(2026, 12, 13, 23, 21)
        sent = lambda text, seconds: ['send', text, (now+dt.timedelta(seconds=seconds)).isoformat()]
        with patch.object(el, '_events_cache', []), patch.object(el, '_save_dates'), patch.object(
                pl.weather, 'describe', return_value=''), patch.object(pl.weather, 'is_bad_weather', return_value=False):
            opening, _ = pl.assemble('neru', [sent('네루, 안녕!', 0)], now=now)
            self.assertNotIn('[네루의 이번 대화 차례]', opening)
            rows = [sent('안녕', -30), ['recv', '오, 선생이잖아!', (now-dt.timedelta(seconds=20)).isoformat(), 'live'],
                    sent('아니, 선생님도 일해야지. 흑흑', 0)]
            prompt, history = pl.assemble('neru', rows, now=now)
            self.assertTrue('[네루의 이번 대화 차례]' in prompt)
            self.assertTrue('이미 대화가 이어지는 중' in prompt)
            self.assertTrue('첫 인사 예시를 다시 끼워 넣지 않는다' in prompt)
            self.assertTrue('요, 선생!' in prompt)
            self.assertTrue('일해야지' in str(history))
            other, _ = pl.assemble('hoshino', rows, now=now)
            self.assertNotIn('[네루의 이번 대화 차례]', other)
            reopened = [rows[1][:2]+[(now-dt.timedelta(hours=2)).isoformat(), 'live'], sent('안녕', 0)]
            prompt, _ = pl.assemble('neru', reopened, now=now)
            self.assertNotIn('[네루의 이번 대화 차례]', prompt)


if __name__ == '__main__':
    unittest.main()
