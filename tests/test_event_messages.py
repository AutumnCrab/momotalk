"""Offline regressions for scheduled events and duplicate event delivery."""
import ast
import copy
import datetime as dt
from pathlib import Path
import time
from types import SimpleNamespace
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.gemini_client import correct_student_messages

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 10, 31, 19, 15)
BATCH = ['OLD_REPLY_ONE', 'OLD_REPLY_TWO', 'OLD_REPLY_THREE']


class Clock(dt.datetime):
    @classmethod
    def now(cls):
        return NOW


class Signal:
    def connect(self, callback):
        pass


class Worker:
    def __init__(self, key, api_key, model, prompt, contents):
        self.prompt, self.contents = prompt, contents
        self.done, self.failed, self.finished = Signal(), Signal(), Signal()

    def start(self):
        pass


tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
methods = [n for n in app.body if isinstance(n, ast.FunctionDef)
           and n.name in ('on_message', '_send_event_message')]
namespace = {'time': time, 'datetime': SimpleNamespace(datetime=Clock), 'persona_loader': pl,
             'correct_student_messages': correct_student_messages,
             'QTimer': SimpleNamespace(singleShot=lambda *args: None)}
exec(compile(ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])),
             'main.py', 'exec'), namespace)


def delivery_app(rows):
    return SimpleNamespace(store={'mutsuki': rows}, _last_delivered={}, _last_spoken={},
                           _msg_queue=[], _delivering=False, DEDUPE_WINDOW_SEC=120,
                           _begin_typing=lambda: None)


class EventMessagesTests(unittest.TestCase):
    def test_no_teacher_reply_is_not_marked_as_first_reply(self):
        rows = [('recv', 'OLD_MORNING_GREETING', '2026-10-30T08:02:36', 'proactive')]
        note = pl.build_event_note('world_holiday', '할로윈')
        prompt, _ = pl.assemble('momoi', rows, now=NOW, event_note=note)
        self.assertFalse('[방금 먼저 말 건 상황 - 사실]' in prompt)
        self.assertIsNone(pl._detect_proactive_burst(rows))

    def test_real_reply_on_a_holiday_keeps_history_and_respects_the_gap(self):
        note = pl.build_event_note('world_holiday', '할로윈')
        for timestamp, expected in (('2026-10-31T19:14:00', '[방금 먼저 말 건 상황 - 사실]'),
                                    ('2026-10-30T08:02:36', '[대화 재개]')):
            rows = [('recv', 'OLD_GREETING', timestamp, 'proactive'),
                    ('send', 'ACTUAL_REPLY', NOW.isoformat())]
            before = copy.deepcopy(rows)
            prompt, contents = pl.assemble('momoi', rows, now=NOW, event_note=note)
            self.assertTrue(expected in prompt, 'wrong continuity on holiday')
            dated = '' if timestamp[:10] == NOW.date().isoformat() else '[대화 날짜: 2026-10-30 08:02]\n'
            self.assertEqual(dated + 'OLD_GREETING', contents[0]['parts'][0]['text'])
            self.assertTrue(contents[-1]['parts'][0]['text'].endswith('ACTUAL_REPLY'))
            self.assertEqual(before, rows)

    def test_scheduled_event_starts_a_new_message_at_the_worker_boundary(self):
        for key, rows in (
            ('momoi', [('recv', 'OLD_MORNING_GREETING', '2026-10-30T08:02:36', 'proactive')]),
            ('momoi', [('recv', 'YESTERDAY_EVENT', '2026-10-30T19:15:00', 'event')]),
            ('mutsuki', [('send', 'OLD_USER_MESSAGE', '2026-10-31T15:26:00')]
             + [('recv', text, '2026-10-31T15:26:28', 'live') for text in BATCH]),
        ):
            before = copy.deepcopy(rows)
            instance = SimpleNamespace(
                store={key: rows}, state=SimpleNamespace(begin=lambda *args: True),
                _workers=[], GEMINI_TIMEOUT_MS=60000,
                _provider_worker_args=lambda: (Worker, 'offline-placeholder', 'offline-model'))
            for name in ('_on_event_reply', '_on_event_failed', '_cleanup_worker', '_check_event_timeout'):
                setattr(instance, name, lambda *args: None)
            event = {'kind': 'world_holiday', 'extra': '할로윈', 'sent': False}
            namespace['_send_event_message'](instance, key, event)
            worker = instance._workers[0]
            self.assertFalse('[방금 먼저 말 건 상황 - 사실]' in worker.prompt)
            self.assertTrue('[기념일 선톡]' in worker.prompt)
            self.assertTrue('선생님이 새 메시지를 보낸 상황이 아니다' in worker.prompt)
            for row in rows:
                self.assertFalse(row[1] in str(worker.contents), 'old messages were replayed as the current request')
            self.assertEqual('user', worker.contents[-1]['role'])
            self.assertEqual(before, instance.store[key])
            self.assertTrue(event['sent'])

    def test_restart_does_not_regenerate_an_event_already_delivered_today(self):
        instance = SimpleNamespace(store={'mutsuki': [
            ('recv', 'TODAY_EVENT', '2026-10-31T13:32:00', 'event')]})
        event = {'kind': 'world_holiday', 'extra': '할로윈', 'sent': False}
        # No worker factory is installed: delivery history must stop the API path.
        namespace['_send_event_message'](instance, 'mutsuki', event)
        self.assertTrue(event['sent'])

    def test_identical_event_batch_is_blocked_hours_later_without_changing_history(self):
        rows = [('recv', text, '2026-10-31T15:26:28', 'live') for text in BATCH]
        instance = delivery_app(rows)
        before = copy.deepcopy(rows)
        namespace['on_message'](instance, 'mutsuki', BATCH, 'event')
        self.assertEqual([], instance._msg_queue)
        self.assertEqual({}, instance._last_delivered)
        self.assertEqual({}, instance._last_spoken)
        self.assertEqual(before, instance.store['mutsuki'])

    def test_event_batch_matches_any_earlier_contiguous_batch_today(self):
        rows = [('recv', text, '2026-10-31T15:26:28', 'live') for text in BATCH]
        rows += [('send', 'OTHER_QUESTION', '2026-10-31T16:00:00'),
                 ('recv', 'OTHER_ANSWER', '2026-10-31T16:00:10', 'live')]
        instance = delivery_app(rows)
        namespace['on_message'](instance, 'mutsuki', BATCH, 'event')
        self.assertEqual([], instance._msg_queue)

    def test_dedupe_preserves_real_replies_new_event_content_and_other_days(self):
        today = [('recv', text, '2026-10-31T15:26:28', 'live') for text in BATCH]
        yesterday = [('recv', text, '2026-10-30T15:26:28', 'event') for text in BATCH]
        cases = ((today, BATCH, 'live'), (today, [BATCH[0], 'NEW_EVENT_TEXT'], 'event'),
                 (yesterday, BATCH, 'event'), ([], BATCH, 'event'))
        for rows, messages, reason in cases:
            with self.subTest(rows=rows, reason=reason):
                instance = delivery_app(rows)
                namespace['on_message'](instance, 'mutsuki', messages, reason)
                self.assertEqual([('mutsuki', text, reason) for text in messages], instance._msg_queue)


if __name__ == '__main__':
    unittest.main()
