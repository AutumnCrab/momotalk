"""Repeated nickname objections must not replace the answer to a real proposal."""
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

NOW = dt.datetime(2026, 11, 20, 16, 12, 55)
ROOT = Path(__file__).resolve().parents[1]
tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
app = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == 'MomoApp')
method = next(x for x in app.body if isinstance(x, ast.FunctionDef) and x.name == 'on_message')
namespace = {'time': time, 'datetime': SimpleNamespace(datetime=SimpleNamespace(now=lambda: NOW)),
             'persona_loader': pl, 'correct_student_messages': correct_student_messages}
exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), 'main.py', 'exec'), namespace)


def rows(previous='2026-11-20T16:11:14', teacher='같이 차 마실까 케이쨩'):
    return [('send', '케이쨩 오늘 어땠어?', '2026-11-20T16:11:05'),
            ('recv', '케이입니다! 그 호칭은 정정해주셔야죠.', previous, 'live'),
            ('send', teacher, '2026-11-20T16:12:47')]


def delivery(history, messages):
    instance = SimpleNamespace(store={'kei': history}, _last_delivered={}, _last_spoken={},
                               _msg_queue=[], _delivering=False, DEDUPE_WINDOW_SEC=120,
                               _begin_typing=lambda: None)
    namespace['on_message'](instance, 'kei', messages, 'live')
    return instance


class NicknameReactionsTests(unittest.TestCase):
    def test_reported_repeat_objection_is_removed_before_queuing_without_changing_history(self):
        history = rows()
        before = copy.deepcopy(history)
        actual = delivery(history, ['……케이입니다. 그 호칭도, 이제는 지적하기 지칠 지경이네요.',
                                    '하지만 같이 차를 마시는 건 괜찮아요.'])
        self.assertEqual([('kei', '하지만 같이 차를 마시는 건 괜찮아요.', 'live')], actual._msg_queue)
        self.assertEqual(before, history)

    def test_same_bubble_retains_the_substantive_answer(self):
        actual = delivery(rows(), ['케이입니다! 같이 마시는 건 괜찮겠네요.'])
        self.assertEqual([('kei', '같이 마시는 건 괜찮겠네요.', 'live')], actual._msg_queue)

    def test_old_correction_or_explicit_name_question_does_not_mute_a_reply(self):
        original = ['케이입니다! 차는 괜찮아요.']
        for history in (rows(previous='2026-11-19T16:11:14'),
                        rows(teacher='왜 케이쨩이라고 부르면 싫어?'),
                        rows(teacher='케이쨩 자기소개 해줘.'),
                        rows(teacher='같이 차 마실까?')):
            self.assertEqual(original, [r[1] for r in delivery(history, original)._msg_queue])

    def test_name_inside_a_substantive_description_is_kept(self):
        original = ['초현상특무부 소속인 케이입니다.', '지금은 기록을 정리하고 있어요.']
        self.assertEqual(original, [r[1] for r in delivery(rows(), original)._msg_queue])

    def test_no_substantive_answer_is_not_replaced_with_an_empty_batch(self):
        original = ['케이입니다!']
        self.assertEqual(original, [r[1] for r in delivery(rows(), original)._msg_queue])


if __name__ == '__main__':
    unittest.main()
