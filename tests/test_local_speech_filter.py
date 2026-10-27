"""Offline tests of local wording correction and the real delivery entry point."""
import ast
import datetime
from pathlib import Path
import json
import sys
import time
from types import SimpleNamespace
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import gemini_client as gc
from momotalk import persona_loader


def correct(key, messages):
    return getattr(gc, 'correct_student_messages', lambda key, messages: messages)(key, messages)


tree = ast.parse((SOURCE / 'main.py').read_text(encoding='utf-8-sig'))
app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
methods = [n for n in app.body if isinstance(n, ast.FunctionDef) and n.name in ('on_message', '_deliver_after_typing')]
namespace = {'time': time, 'datetime': datetime, 'persona_loader': persona_loader,
             'correct_student_messages': correct}
exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])), 'main.py', 'exec'), namespace)


def delivery_app():
    return SimpleNamespace(_last_delivered={}, _last_spoken={}, _msg_queue=[],
                           _delivering=False, DEDUPE_WINDOW_SEC=30,
                           _begin_typing=lambda: None)


class LocalSpeechFilter(unittest.TestCase):
    def test_reported_serika_stutter(self):
        original = '어, 어머…… 아니, 그런 별명으로 부르지 마! 부끄럽잖아!'
        self.assertEqual(['뭐, 뭐야…… 아니, 그런 별명으로 부르지 마! 부끄럽잖아!'], correct('serika', [original]))

    def test_all_twenty_three_students_and_three_exceptions(self):
        count = 0
        for path in (SOURCE / 'prompts').glob('*.json'):
            key = json.loads(path.read_text(encoding='utf-8-sig'))['key']
            original = ['어머, 선생님.', '어머나!', '어머머……']
            actual = correct(key, original)
            if key in ('nagisa', 'nonomi', 'noa'):
                self.assertEqual(original, actual, key)
            else:
                self.assertTrue(all('어머' not in text for text in actual), key)
                count += 1
        self.assertEqual(23, count)

    def test_normal_words_and_mentions_are_not_interjections(self):
        messages = ['어머니와 어머님께 인사했어요.', '어머님의 말씀.',
                    '어머라는 말은 쓰지 않아.', '어머라고 말하지 마.',
                    '그 표현은 어머나가 아니라 다른 말이야.']
        self.assertEqual(messages, correct('yuuka', messages))

    def test_sentence_boundaries_and_multiple_interjections(self):
        self.assertEqual(['어라! 아하하. 어라, 선생님.', '어라\n괜찮아?'],
                         correct('mika', ['어머! 아하하. 어머나, 선생님.', '어머머\n괜찮아?']))

    def test_unknown_student_input_list_and_unrelated_text_are_preserved(self):
        messages = ['어머, 선생님.', '힘들긴 했지만, 기운이 나네.']
        self.assertEqual(messages, correct('future_student', messages))
        changed = correct('serika', messages)
        self.assertEqual('어머, 선생님.', messages[0])
        self.assertEqual(messages[1], changed[1])
        self.assertEqual([], correct('serika', []))

    def test_correction_is_idempotent_and_keeps_register(self):
        for key in ('serika', 'iori', 'aris', 'hina', 'yuuka', 'kuroko'):
            result = correct(key, ['어, 어머…… 선생님!', '어머나. 괜찮으세요?'])
            self.assertEqual(result, correct(key, result))
            self.assertTrue(result[1].endswith('괜찮으세요?'))

    def test_every_delivery_reason_queues_corrected_text_and_dedupes_it(self):
        for reason in ('live', 'proactive', 'proactive_debug', 'wake', 'event', 'legacy_schedule'):
            with self.subTest(reason=reason):
                instance = delivery_app()
                messages = gc.parse_messages('{"messages":["어, 어머…… 아니, 부끄럽잖아!","고마워."]}')
                namespace['on_message'](instance, 'serika', messages, reason)
                self.assertEqual([('serika', '뭐, 뭐야…… 아니, 부끄럽잖아!', reason),
                                  ('serika', '고마워.', reason)], instance._msg_queue)
                namespace['on_message'](instance, 'serika', ['뭐, 뭐야…… 아니, 부끄럽잖아!', '고마워.'], reason)
                self.assertEqual(2, len(instance._msg_queue))

    def test_corrected_text_is_stored_and_notified_without_changing_user_history(self):
        instance = delivery_app()
        user = ('send', '어머?', '2026-10-19T21:45:57')
        instance.store = {'serika': [user]}
        instance.window = None
        instance.unread = {}
        instance._window_active = lambda: False
        instance.icon = SimpleNamespace(receive_message=lambda count: None)
        instance._update_tray_tooltip = lambda: None
        notified, saved = [], []
        instance._notify_tray_message = lambda key, text, **kwargs: notified.append((key, text))
        instance._save_history = lambda: saved.append(instance.store['serika'][-1])
        namespace['on_message'](instance, 'serika', ['어, 어머…… 아니, 부끄럽잖아!'], 'live')
        namespace['_deliver_after_typing'](instance)
        self.assertEqual(user, instance.store['serika'][0])
        self.assertEqual('뭐, 뭐야…… 아니, 부끄럽잖아!', saved[0][1])
        self.assertEqual('live', saved[0][3])
        self.assertEqual([('serika', saved[0][1])], notified)


if __name__ == '__main__':
    unittest.main(verbosity=1)
