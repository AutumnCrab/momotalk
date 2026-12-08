"""Receiving a reply is not evidence that the teacher waited for the student's contact."""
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

NOW = dt.datetime(2026, 11, 22, 23, 47, 19)
tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8-sig'))
app = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == 'MomoApp')
method = next(x for x in app.body if isinstance(x, ast.FunctionDef) and x.name == 'on_message')
namespace = {'time': time, 'datetime': SimpleNamespace(datetime=SimpleNamespace(now=lambda: NOW)),
             'persona_loader': pl, 'correct_student_messages': correct_student_messages}
exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), 'main.py', 'exec'), namespace)


def deliver(messages, teacher='오늘 늦게 돌아왔네. 무슨 일 있었어?'):
    rows = [('recv', '아리스는 집에 돌아와 취침 준비 중입니다.', '2026-11-22T23:46:59', 'proactive'),
            ('send', teacher, '2026-11-22T23:47:10')]
    before = copy.deepcopy(rows)
    instance = SimpleNamespace(store={'aris': rows}, _last_delivered={}, _last_spoken={},
                               _msg_queue=[], _delivering=False, DEDUPE_WINDOW_SEC=120,
                               _begin_typing=lambda: None)
    namespace['on_message'](instance, 'aris', messages, 'live')
    assert rows == before
    return [r[1] for r in instance._msg_queue]


class UnconfirmedWaitingTests(unittest.TestCase):
    def test_guard_is_shared_by_all_registered_students(self):
        rows = [('send', '안녕, 오늘 어땠어?', '2026-11-22T23:47:10')]
        for path in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
            persona = pl.load_persona(path.stem)
            candidate = [persona['name'] + '의 연락을 기다리고 계셨군요!', '본론의 답변입니다.']
            self.assertEqual(['본론의 답변입니다.'], pl.filter_unconfirmed_waiting_acknowledgements(
                persona, rows, candidate, now=NOW), path.stem)

    def test_reported_assumption_is_removed_but_answer_and_natural_politeness_survive(self):
        answer = '동료들과 게임을 하다가 조금 늦어졌습니다.'
        output = deliver(['와아! 선생님, 아리스의 연락을 기다리고 계셨나요? 정말 기쁩니다!', answer])
        self.assertFalse(any('기다리고' in s for s in output))
        self.assertIn(answer, output)
        self.assertEqual(['네, 선생님도 편안한 밤 보내세요!'], deliver(['네, 선생님도 편안한 밤 보내세요!']))

    def test_recipient_acknowledgement_is_not_removed_when_the_teacher_said_they_waited(self):
        messages = ['와아! 아리스의 연락을 기다리고 계셨군요!', '정말 기쁩니다!']
        self.assertEqual(messages, deliver(messages, teacher='아리스 연락을 기다리고 있었어.'))

    def test_own_waiting_and_other_factual_clauses_are_not_erased(self):
        own = '아리스는 선생님의 답장을 기다리고 있었습니다.'
        self.assertEqual([own], deliver([own]))
        output = deliver(['동료들과 게임을 했습니다. 아리스의 연락을 기다리고 계셨군요!'])
        self.assertEqual(['동료들과 게임을 했습니다.'], output)

    def test_only_assumption_is_not_changed_to_an_empty_delivery(self):
        messages = ['아리스의 연락을 기다리고 계셨나요?']
        self.assertTrue(deliver(messages))


if __name__ == '__main__':
    unittest.main()
