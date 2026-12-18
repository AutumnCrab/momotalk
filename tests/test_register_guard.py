"""A register mismatch gets one repair, never an unbounded regeneration loop."""
import ast
import copy
import json
from pathlib import Path
import sys
import time
import datetime as dt
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.gemini_client import parse_messages, correct_student_messages, REQUEST_TIMEOUT_MS
from momotalk.openai_client import _to_openai_messages
from momotalk.register_guard import enforce_register, register_policy, register_violations, RegisterCorrectionError
from momotalk.student_validation import validate_persona

ROOT = Path(__file__).resolve().parents[1]


class RegisterGuardTests(unittest.TestCase):
    def test_explicit_policy_and_negative_style_statements_are_unambiguous(self):
        self.assertEqual('polite', register_policy({'speech_style': '반말을 하지 않는다.'})['mode'])
        self.assertEqual('informal', register_policy({'speech_style': '존댓말을 하지 않는다.'})['mode'])
        self.assertEqual('polite', register_policy({'speech_style': '차분하고 부드럽게 말한다.',
                                                  'speech_register': 'polite'})['mode'])

    def test_new_profiles_with_unclear_register_warn_until_a_mode_is_declared(self):
        p = copy.deepcopy(pl.load_persona('serika'))
        p['speech_style'] = '차분하고 부드럽게 말한다.'
        self.assertTrue(any('basic register is unclear' in x for x in validate_persona(p)['warnings']))
        p['speech_register'] = 'informal'
        self.assertFalse(any('basic register is unclear' in x for x in validate_persona(p)['warnings']))

    def test_all_roster_modes_match_their_declared_register(self):
        informal = {'neru', 'asuna', 'karin', 'aru', 'hina', 'hoshino', 'iori', 'kayoko', 'kuroko', 'mika',
                    'momoi', 'mutsuki', 'rio', 'serika', 'shiroko'}
        for path in (ROOT / 'prompts').glob('*.json'):
            policy = register_policy(pl.load_persona(path.stem))
            self.assertIsNotNone(policy, path.stem)
            self.assertEqual('informal' if path.stem in informal else 'polite', policy['mode'], path.stem)

    def test_valid_output_quotes_fragments_and_allowed_exceptions_need_no_request(self):
        cases = [('serika', ['선생님! 지금 뭐 해?', '라멘 한 그릇 할래?', "'뭐 하고 계세요?'라고 했네.", '필요!', '가요.']),
                 ('nagisa', ['선생님, 오늘 어떠셨나요?', '아야네!', '편지.', '오징어!']),
                 ('aris', ['오늘은 즐거웠습니다!', '어떠셨나요?', '편안한 밤 보내세요!']),
                 ('mika', ['미안해요. 다음에는 먼저 물어볼게.']),
                 ('kei', ['아, 진짜! 왜 이러는 거야?!'])]
        for key, messages in cases:
            with self.subTest(key=key):
                policy = register_policy(pl.load_persona(key))
                def forbidden(*args):
                    self.fail('valid output must not trigger a paid correction')
                self.assertEqual(messages, enforce_register(policy, messages, forbidden))

    def test_both_directions_repair_once_without_changing_input_or_bubble_count(self):
        for key, bad, good in [('serika', ['선생님! 지금 뭐 하고 계세요?', '라멘 한 그릇 하실래요?'],
                               ['선생님! 지금 뭐 해?', '라멘 한 그릇 할래?']),
                              ('nagisa', ['선생님, 지금 뭐해?'], ['선생님, 지금 뭐 하세요?'])]:
            with self.subTest(key=key):
                original = copy.deepcopy(bad)
                calls = []
                def rewrite(prompt, contents):
                    calls.append((prompt, contents))
                    self.assertEqual(bad, json.loads(contents[0]['parts'][0]['text'])['messages'])
                    return good
                self.assertEqual(good, enforce_register(register_policy(pl.load_persona(key)), bad, rewrite))
                self.assertEqual(1, len(calls))
                self.assertEqual(original, bad)

    def test_bad_or_partial_correction_is_rejected_after_one_request(self):
        policy = register_policy(pl.load_persona('serika'))
        for corrected in (['어디 계세요?'], [], ['어디야?', '새로운 이야기']):
            calls = []
            def rewrite(*args):
                calls.append(True)
                return corrected
            with self.assertRaises(RegisterCorrectionError):
                enforce_register(policy, ['어디 계세요?'], rewrite)
            self.assertEqual(1, len(calls))

    def test_transport_failure_in_the_correction_is_not_retried(self):
        calls = []
        def rewrite(*args):
            calls.append(True)
            raise RuntimeError('transport failed')
        with self.assertRaisesRegex(RegisterCorrectionError, 'request failed'):
            enforce_register(register_policy(pl.load_persona('serika')), ['어디 계세요?'], rewrite)
        self.assertEqual(1, len(calls))

    def test_repair_cannot_add_a_new_sentence_inside_an_existing_bubble(self):
        original = ['자료 정리하고 있었어. 같이 봐줄래?']
        def rewrite(*args):
            return ['자료 정리하고 있었어요. 같이 봐주시겠어요? 선생님 곁에서요.']
        with self.assertRaises(RegisterCorrectionError):
            enforce_register(register_policy(pl.load_persona('noa')), original, rewrite)

    def test_original_emotional_punctuation_is_retained(self):
        result = enforce_register(register_policy(pl.load_persona('aris')), ['정말 기뻐요!!!'],
                                  lambda *a: ['정말 기쁩니다.'])
        self.assertEqual(['정말 기쁩니다!!!'], result)

    def test_correction_cannot_hide_a_mismatch_by_adding_quotes(self):
        with self.assertRaises(RegisterCorrectionError):
            enforce_register(register_policy(pl.load_persona('serika')), ['어디 계세요?'],
                             lambda *a: ["'어디 계세요?'"])

    def test_formal_declarative_rule_preserves_aris_questions_and_farewells(self):
        p = register_policy(pl.load_persona('aris'))
        self.assertTrue(register_violations(p, ['정말 기뻐요!']))
        self.assertFalse(register_violations(p, ['어떠셨나요?', '좋은 꿈 꾸세요!']))

    def test_aris_meal_repair_identifies_the_exact_ending_and_keeps_the_other_bubble(self):
        original = ['아리스도 방금 저녁 식사를 마쳤습니다! 선생님도 식사 중이시군요. 무엇을 드시고 계신가요?',
                    '아리스는 지금 HP가 가득 찬 기분입니다!']
        expected = [original[0].replace('식사 중이시군요.', '식사 중이십니다.'), original[1]]
        calls = []
        def rewrite(prompt, contents):
            calls.append(prompt)
            self.assertIn('평서문의 ~군요', prompt)
            self.assertIn('식사 중이십니다.', prompt)
            self.assertIn('검출된 위반 문장', prompt)
            self.assertIn('선생님도 식사 중이시군요.', prompt)
            self.assertEqual([original[0]], json.loads(contents[0]['parts'][0]['text'])['messages'])
            return expected[:1]
        self.assertEqual(expected, enforce_register(register_policy(pl.load_persona('aris')), original, rewrite))
        self.assertEqual(1, len(calls))

    def test_aris_generation_and_repair_share_the_declarative_target(self):
        prompt = pl.build_system_prompt(pl.load_persona('aris'), now=dt.datetime(2026, 12, 6, 19, 19))
        self.assertIn('평서문의 ~군요', prompt)
        self.assertIn('식사 중이십니다.', prompt)
        toki = pl.build_system_prompt(pl.load_persona('toki'), now=dt.datetime(2026, 12, 6, 19, 19))
        self.assertNotIn('평서문의 ~군요', toki)

    def test_common_informal_questions_are_detected_for_polite_students(self):
        p = register_policy(pl.load_persona('noa'))
        for text in ('요즘 어떻게 지내?', '오늘 어때?', '같이 차 마실래?', '다녀올게.'):
            self.assertTrue(register_violations(p, [text]), text)
        self.assertFalse(register_violations(p, ['오늘 어떠세요?', '같이 차 마실래요?']))

    def test_only_mismatching_bubbles_are_sent_for_repair(self):
        p = register_policy(pl.load_persona('aris'))
        messages = ['정말 기뻐요!', '어떠셨나요?', '편안한 밤 보내세요!']
        def rewrite(prompt, contents):
            self.assertEqual(['정말 기뻐요!'], json.loads(contents[0]['parts'][0]['text'])['messages'])
            return ['정말 기쁩니다!']
        self.assertEqual(['정말 기쁩니다!'] + messages[1:], enforce_register(p, messages, rewrite))


class TokiAcknowledgementTests(unittest.TestCase):
    def test_gunyo_is_preserved_without_a_paid_correction(self):
        messages = ['네루 선배와 아리스랑 같이 게임이군요.', '저도 끼겠습니다.']
        def forbidden(*args):
            self.fail('Allowed acknowledgement must not trigger a correction')
        self.assertEqual(messages, enforce_register(register_policy(pl.load_persona('toki')), messages, forbidden))

    def test_only_the_disallowed_ending_changes_in_a_mixed_bubble(self):
        original = ['같이 게임이군요. 좋아요.']
        expected = ['같이 게임이군요. 좋습니다.']
        calls = []
        def rewrite(prompt, contents):
            calls.append(prompt)
            self.assertIn('허용 예외 표현·어미 ["군요"]는 교정하지 않고 그대로 유지한다', prompt)
            self.assertNotIn('치시는군요', prompt)
            return expected
        self.assertEqual(expected, enforce_register(register_policy(pl.load_persona('toki')), original, rewrite))
        self.assertEqual(1, len(calls))

    def test_other_endings_remain_strict_and_generation_has_the_same_exception(self):
        policy = register_policy(pl.load_persona('toki'))
        self.assertFalse(register_violations(policy, ['그렇게 하시는군요.']))
        for text in ['의외네요.', '뭐 하세요?', '좋아요.', '어떠셨나요?']:
            self.assertTrue(register_violations(policy, [text]), text)
        prompt = pl.build_system_prompt(pl.load_persona('toki'), now=dt.datetime(2026,12,5,21))
        self.assertIn('[격식 어미]', prompt)
        self.assertIn('허용 예외 표현·어미 ["군요"]는 교정하지 않고 그대로 유지한다', prompt)
        self.assertNotIn('~네요/~군요', prompt)


class WorkerRegisterTests(unittest.TestCase):
    def test_each_new_request_can_receive_a_failure_notice_without_duplicate_callbacks(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
        app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
        node = next(n for n in app.body if isinstance(n, ast.FunctionDef) and n.name == 'on_message')
        ns = dict(persona_loader=pl, correct_student_messages=correct_student_messages, time=time, datetime=dt)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), 'main.py', 'exec'), ns)
        notice = ['지금은 답장하기 어려워요.', '잠시 후 다시 말 걸어줘요.']
        for reason in ('live_failed', 'live_timeout', 'wake_failed', 'wake_timeout'):
            with self.subTest(reason=reason):
                rows = [('send', '아리스도 밥 먹었니?', '2026-12-06T19:19:18', 'request_end')]
                instance = SimpleNamespace(store={'aris': rows}, _last_delivered={}, _last_spoken={},
                                           _msg_queue=[], _delivering=False, DEDUPE_WINDOW_SEC=120,
                                           _begin_typing=lambda: None)
                ns['on_message'](instance, 'aris', notice, reason)
                rows.append(('send', '아리스야?', '2026-12-06T19:20:39', 'request_end'))
                ns['on_message'](instance, 'aris', notice, reason)
                self.assertEqual(4, len(instance._msg_queue))
                ns['on_message'](instance, 'aris', notice, reason)
                self.assertEqual(4, len(instance._msg_queue))

    def test_failure_notice_uses_the_students_basic_register_without_another_api_call(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
        app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
        node = next(n for n in app.body if isinstance(n, ast.FunctionDef) and n.name == 'on_message')
        ns = {'persona_loader': pl, 'correct_student_messages': correct_student_messages, 'time': time, 'datetime': dt}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), 'main.py', 'exec'), ns)
        original = ['지금은 답장하기 어려워요.', '잠시 후 다시 말 걸어줘요.']
        for key, expected in [('serika', ['지금은 답장하기 어려워.', '잠시 후 다시 말 걸어줘.']),
                              ('aris', ['지금은 답장하기 어렵습니다.', '잠시 후 다시 말 걸어주세요.']),
                              ('noa', original)]:
            instance = SimpleNamespace(store={}, _last_delivered={}, _last_spoken={}, _msg_queue=[],
                                       _delivering=False, DEDUPE_WINDOW_SEC=120, _begin_typing=lambda: None)
            ns['on_message'](instance, key, original, 'live_failed')
            self.assertEqual(expected, [r[1] for r in instance._msg_queue])

    def test_event_correction_failure_does_not_schedule_another_generation(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
        app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
        node = next(n for n in app.body if isinstance(n, ast.FunctionDef) and n.name == '_on_event_failed')
        ns = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), 'main.py', 'exec'), ns)
        retries = []
        instance = SimpleNamespace(state=SimpleNamespace(end=lambda *a: None),
                                   _retry_event_if_possible=lambda key: retries.append(key))
        ns['_on_event_failed'](instance, 'serika', 'REGISTER_CORRECTION_FAILED')
        self.assertEqual([], retries)
        ns['_on_event_failed'](instance, 'serika', 'network failed')
        self.assertEqual(['serika'], retries)

    def test_both_workers_make_at_most_one_correction_and_do_not_retry_a_bad_repair(self):
        for provider, filename, class_name in [('gemini', 'gemini_client.py', 'GeminiWorker'),
                                                ('openai', 'openai_client.py', 'OpenAIWorker')]:
            source = (ROOT / 'momotalk' / filename).read_text(encoding='utf-8-sig')
            cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == class_name)
            run = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'run')
            ns = {'parse_messages': parse_messages, 'correct_student_messages': correct_student_messages,
                  'enforce_register': enforce_register, '_to_openai_messages': _to_openai_messages,
                  'MAX_ATTEMPTS': 3, 'RETRY_DELAY_SEC': 0, 'REQUEST_TIMEOUT_MS': REQUEST_TIMEOUT_MS,
                  'time': SimpleNamespace(monotonic=lambda: 0,
                                          sleep=lambda *a: self.fail('correction failure must not restart generation'))}
            exec(compile(ast.fix_missing_locations(ast.Module(body=[run], type_ignores=[])), filename, 'exec'), ns)
            for original, repaired, expected_calls, success in [
                (['지금 뭐 해?'], None, 1, True),
                (['지금 뭐 하고 계세요?'], ['지금 뭐 하고 있어?'], 2, True),
                (['지금 뭐 하고 계세요?'], ['계속 존댓말이에요.'], 2, False),
            ]:
                with self.subTest(provider=provider, original=original, repaired=repaired):
                    calls, done, failed = [], [], []
                    def request(**kwargs):
                        calls.append(kwargs)
                        text = json.dumps({'messages': original if len(calls) == 1 else repaired}, ensure_ascii=False)
                        return SimpleNamespace(text=text, choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
                    client = SimpleNamespace(models=SimpleNamespace(generate_content=request),
                                             chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
                    genai = SimpleNamespace(Client=lambda **kw: client,
                                            types=SimpleNamespace(GenerateContentConfig=lambda **kw: kw,
                                                                  HttpOptions=lambda **kw: SimpleNamespace(**kw),
                                                                  HttpRetryOptions=lambda **kw: SimpleNamespace(**kw)))
                    modules = {'google': SimpleNamespace(genai=genai), 'google.genai': genai,
                               'openai': SimpleNamespace(OpenAI=lambda **kw: client)}
                    worker = SimpleNamespace(char_key='serika', api_key='offline-placeholder', model='offline-model',
                                             system_prompt='system', contents=[{'role': 'user', 'parts': [{'text': '안녕'}]}],
                                             _register_policy=register_policy(pl.load_persona('serika')),
                                             done=SimpleNamespace(emit=lambda *a: done.append(a)),
                                             failed=SimpleNamespace(emit=lambda *a: failed.append(a)))
                    with patch.dict(sys.modules, modules):
                        ns['run'](worker)
                    self.assertEqual(expected_calls, len(calls))
                    self.assertEqual(success, bool(done))
                    self.assertEqual(not success, bool(failed))
                    if success:
                        self.assertEqual(original if repaired is None else repaired, done[0][1])


if __name__ == '__main__':
    unittest.main()
