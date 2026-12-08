import ast
import datetime as dt
import json
from pathlib import Path
import unittest
import time
from types import SimpleNamespace

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.gemini_client import parse_messages, correct_student_messages
from momotalk.register_guard import register_policy, register_violations, enforce_register

ROOT = Path(__file__).resolve().parents[1]


class ConversationalStyleTests(unittest.TestCase):
    def test_reciprocal_interest_survives_the_real_delivery_path(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
        app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
        node = next(n for n in app.body if isinstance(n, ast.FunctionDef) and n.name == 'on_message')
        ns = dict(time=time, datetime=dt, persona_loader=pl,
                  correct_student_messages=correct_student_messages)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
                     'main.py', 'exec'), ns)
        cases = [
            ('asuna', '안녕 아스나. 뭐하고 있어?',
             ['주인님!', '나 음악 듣고 있었지!', '주인님은 뭐하고 있어?']),
            ('mika', '안녕 미카. 뭐해?',
             ['선생님!', '산책하고 돌아가는 중이야. 걷기 좋아서 기분 전환했어♪', '선생님은?']),
            ('toki', '안녕 토키. 무하고 있니?',
             ['차를 마시고 있습니다.', '선생님께서는 무엇을 하고 계십니까?']),
            ('asuna', '뭐해?', ['나 음악 듣고 있어~']),
        ]
        for key, question, response in cases:
            with self.subTest(student=key, response=response):
                fake = SimpleNamespace(store={key: [('send', question, dt.datetime.now().isoformat(), 'request_end')]},
                                       _last_delivered={}, _last_spoken={}, _msg_queue=[], _delivering=False,
                                       DEDUPE_WINDOW_SEC=120, _begin_typing=lambda: None)
                ns['on_message'](fake, key, response, 'live')
                self.assertEqual(response, [r[1] for r in fake._msg_queue])

    def test_short_bubbles_survive_parser_and_local_filters(self):
        raw = ['뿅', '뭐', '뭐ㄷㅈㅂㄱㄱ', '으아아아아!!']
        self.assertEqual(raw, parse_messages(json.dumps({'messages': raw})))
        self.assertEqual(raw, correct_student_messages('kei', raw))
        self.assertFalse(register_violations(register_policy(pl.load_persona('toki')), ['뿅.', '앗.']))

    def test_toki_formal_check_catches_the_screenshot_without_affecting_aris(self):
        p = register_policy(pl.load_persona('toki'))
        for text in ['선생님, 갑자기 왜 그러세요?', '의외네요.', '오늘 어떠셨나요?', '안녕하세요.', '주무세요.', '그렇죠.']:
            self.assertTrue(register_violations(p, [text]), text)
        self.assertFalse(register_violations(p, ['안녕하십니까.', '무엇을 하십니까?', '뿅.', '주무십시오.', '좋습니다.']))
        aris = register_policy(pl.load_persona('aris'))
        self.assertFalse(register_violations(aris, ['어떠셨나요?', '좋은 하루 보내세요!']))

    def test_toki_repair_is_once_and_explicitly_formal(self):
        calls = []
        def repair(prompt, contents):
            calls.append(prompt)
            self.assertIn('~세요/~해요/~네요/~나요/~죠', prompt)
            self.assertIn('허용 예외 표현·어미 ["군요"]는 교정하지 않고 그대로 유지한다', prompt)
            self.assertEqual(['갑자기 왜 그러세요?'], json.loads(contents[0]['parts'][0]['text'])['messages'])
            return ['갑자기 왜 그러십니까?']
        self.assertEqual(['뿅.', '갑자기 왜 그러십니까?'], enforce_register(
            register_policy(pl.load_persona('toki')), ['뿅.', '갑자기 왜 그러세요?'], repair))
        self.assertEqual(1, len(calls))

    def test_every_student_gets_short_reply_and_optional_question_rules(self):
        for path in (ROOT / 'prompts').glob('*.json'):
            p = pl.load_persona(path.stem)
            prompt = pl.build_system_prompt(p, now=dt.datetime(2026, 12, 4, 17), user_text='뿅')
            self.assertIn('[짧은 반응과 단답]', prompt, path.stem)
            self.assertIn('[일상 대화]', prompt, path.stem)
            self.assertIn('자연스러운 되물음도 가능하다', prompt, path.stem)
            self.assertIn('이미 말해준 근황을 다시 묻지 말고', prompt, path.stem)
            self.assertIn('순서나 개수를 맞추는 답변 형식이 아니다', prompt, path.stem)
            self.assertIn('짧고 반가운 인사·호명·감탄으로 시작한 뒤', prompt, path.stem)
            self.assertIn('일정에 적힌 모든 동작·', prompt, path.stem)
            self.assertIn('[끝인사]', prompt, path.stem)
            self.assertNotIn('의례적으로 되묻지 않는다', prompt, path.stem)
            self.assertIn('성격에 맞는 큰 당황·장난에서만 드물게', prompt, path.stem)

    def test_neru_laugh_uses_existing_quote_safe_normalization(self):
        self.assertEqual(['크하하, 해보자고.', '크하하!', '크하하.', '"하하"라는 말.'],
                         correct_student_messages('neru', ['하하, 해보자고.', '하하하!', '크하하.', '"하하"라는 말.']))
        self.assertEqual(['하하.'], correct_student_messages('mika', ['하하.']))

    def test_toki_examples_model_deadpan_short_reactions_in_formal_register(self):
        p = pl.load_persona('toki')
        for ex in p['few_shot']:
            self.assertFalse(register_violations(register_policy(p), ex['reply']), ex)
            self.assertFalse(any('…' in s or '...' in s for s in ex['reply']))
        self.assertEqual(['뿅.'], p['few_shot'][5]['reply'])
        self.assertFalse(any('무승부' in s for ex in p['few_shot'] for s in ex['reply']))
        self.assertNotIn('?', ''.join(p['few_shot'][0]['reply']))

    def test_kei_screams_are_emotional_examples_not_the_everyday_default(self):
        p = pl.load_persona('kei')
        self.assertIn('애칭 하나에 매번 비명을 지르지 않는다', p['speech_style'])
        examples = [ex for ex in p['few_shot'] if any('으아아아아!!' in s for s in ex['reply'])]
        self.assertTrue(examples)
        for ex in examples:
            self.assertIn('reconstructed', ex['basis'])
            self.assertFalse(register_violations(register_policy(p), ex['reply']))


if __name__ == '__main__':
    unittest.main()
