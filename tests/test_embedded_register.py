"""Register checks include recipient honorifics inside otherwise informal sentences."""
import json
from pathlib import Path
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.register_guard import enforce_register, register_policy, register_violations

REPORTED = '선생님이 그렇게 말씀해주시니까, 나도 복받은 것 같아. 늘 곁에서 챙겨주셔서 고마워, 선생님.'
CORRECTED = '선생님이 그렇게 말해주니까, 나도 복받은 것 같아. 늘 곁에서 챙겨줘서 고마워, 선생님.'
ROOT = Path(__file__).resolve().parents[1]


class EmbeddedRegisterTests(unittest.TestCase):
    def test_reported_hina_both_sentences_are_detected(self):
        p = register_policy(pl.load_persona('hina'))
        self.assertEqual(2, len(register_violations(p, [REPORTED])))
        self.assertEqual([], register_violations(p, [CORRECTED]))

    def test_every_informal_student_detects_inner_honorifics(self):
        for path in (ROOT / 'prompts').glob('*.json'):
            persona = pl.load_persona(path.stem)
            policy = register_policy(persona)
            if policy['mode'] != 'informal':
                continue
            for text in ['선생님이 말씀해주시니까 힘이 나.', '늘 챙겨주셔서 고마워.',
                         '선생님이 계시면 든든해.', '선생님이 드시고 싶은 걸 골라.',
                         '선생님께 편지를 드릴게.', '선생님이 린에게 말씀해주신 거야.', '선생님 말씀대로 할게.']:
                with self.subTest(student=path.stem, text=text):
                    self.assertTrue(register_violations(policy, [text]))

    def test_quotes_third_parties_and_ordinary_words_need_no_correction(self):
        cases = [
            ('hina', ["'말씀해주셔서 감사합니다'라는 대사였어.", '할머니가 말씀하신 거야.',
                      '선생님, 어머니께서 챙겨주셔서 고마워.', '선생님이 할머니께 말씀드린 거야.',
                      '나는 할머니를 뵈러 갈 거야.', '나는 엄마를 뵈러 갈 거야.',
                      '부장님을 뵙고 올게.', '할머니께 편지를 드릴게.',
                      '할머니 말씀이 맞더라.', '부장님 말씀대로 했어.',
                      '나는 할머니께 들은 말씀을 기억해.', '나 지금 화면을 예의주시하고 있어.',
                      '차를 마시는 중이야.', '드리블 연습 중이야.', '보신탕이 무슨 음식이야?',
                      '오늘도 역시 시원하네. 시간 참 잘 가.', '고마워, 선생님.']),
            ('mika', ['미안해요, 선생님.']),
            ('noa', ['선생님께서 말씀해주셔서 감사해요.']),
        ]
        for key, messages in cases:
            with self.subTest(student=key):
                def forbidden(*args):
                    self.fail('An allowed expression must not cause a paid correction')
                self.assertEqual(messages, enforce_register(register_policy(pl.load_persona(key)), messages, forbidden))

    def test_only_the_mismatching_bubble_is_repaired_once(self):
        original = ['그렇게 칭찬하면 부끄러워지잖아…….', REPORTED]
        calls = []
        def rewrite(prompt, contents):
            calls.append(True)
            self.assertIn('말씀해주시니까', prompt)
            self.assertIn('챙겨줘서', prompt)
            self.assertIn('제삼자', prompt)
            self.assertEqual([REPORTED], json.loads(contents[0]['parts'][0]['text'])['messages'])
            return [CORRECTED]
        self.assertEqual([original[0], CORRECTED], enforce_register(register_policy(pl.load_persona('hina')), original, rewrite))
        self.assertEqual(1, len(calls))

    def test_trailing_recipient_does_not_hide_an_ending_mismatch(self):
        self.assertTrue(register_violations(register_policy(pl.load_persona('hina')), ['정말 기뻐요, 선생님.']))
        self.assertTrue(register_violations(register_policy(pl.load_persona('noa')), ['정말 고마워, 선생님.']))
        self.assertFalse(register_violations(register_policy(pl.load_persona('aris')), ['좋은 하루 보내세요, 선생님.']))

    def test_shared_generation_rule_matches_only_the_informal_students(self):
        for path in (ROOT / 'prompts').glob('*.json'):
            persona = pl.load_persona(path.stem)
            prompt = pl.build_system_prompt(persona)
            self.assertEqual(register_policy(persona)['mode'] == 'informal', '[반말 높임 표현]' in prompt, path.stem)


if __name__ == '__main__':
    unittest.main()
