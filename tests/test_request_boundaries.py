"""Failed requests keep their history without becoming the next teacher question."""
import ast
import copy
import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import history_store, persona_loader as pl
from momotalk import persona_features as pf

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 11, 23, 19, 7, 28)


def send(text, second):
    return ('send', text, (NOW + dt.timedelta(seconds=second)).isoformat())


class RequestBoundaries(unittest.TestCase):
    def test_error_notice_removal_does_not_merge_questions_or_change_the_current_focus(self):
        for reason in pl.NON_DIALOGUE_REASONS:
            rows = [send('OLD_QUESTION', -180),
                    ('recv', 'TECHNICAL_FAILURE', (NOW-dt.timedelta(seconds=170)).isoformat(), reason),
                    send('안녕 미카', -6), send('뭐행', -5)]
            before = copy.deepcopy(rows)
            note = pl.build_reply_context_note(rows)
            self.assertIn('안녕 미카\\n뭐행', note, reason)
            self.assertNotIn('OLD_QUESTION', note, reason)
            history = pl.build_history(rows)
            self.assertNotIn('OLD_QUESTION', history[-1]['parts'][0]['text'], reason)
            self.assertIn('OLD_QUESTION', str(history), 'keep past teacher messages as history')
            self.assertNotIn('TECHNICAL_FAILURE', str(history))
            self.assertEqual(before, rows)

    def test_retry_receipts_work_even_when_the_second_failure_notice_is_suppressed(self):
        rows = [send('딸', -193), send('무하니', -192)]
        pf.mark_request_end(rows)
        rows += [('recv', 'TECHNICAL_FAILURE', (NOW-dt.timedelta(seconds=180)).isoformat(), 'live_failed'),
                 send('에', -174), send('왜지', -172)]
        pf.mark_request_end(rows)
        # The existing UI deduper may suppress the identical failure notice.
        rows += [send('안녕 미카', -6), send('뭐행', -5)]
        pf.mark_request_end(rows)
        before = copy.deepcopy(rows)
        self.assertEqual('안녕 미카\n뭐행', pf.latest_teacher_input(rows))
        for path in (ROOT/'prompts').glob('*.json'):
            prompt, history = pl.assemble(path.stem, rows, now=NOW)
            note = pl.build_reply_context_note(rows)
            self.assertNotIn('무하니', note, path.stem)
            self.assertNotIn('왜지', note, path.stem)
            self.assertTrue(history[-1]['parts'][0]['text'].endswith('안녕 미카\n뭐행'), path.stem)
            self.assertNotIn('왜지', history[-1]['parts'][0]['text'], path.stem)
            self.assertTrue('무하니' in str(history) and '왜지' in str(history))
            self.assertIn('뜻이 분명한 오타·줄임말', prompt, path.stem)
            self.assertIn('핵심 정보가 실제로 부족할 때만', prompt, path.stem)
        self.assertEqual(before, rows)

    def test_current_burst_stays_whole_with_and_without_its_receipt(self):
        rows = [send('첫 문장', -10), send('두 번째 문장', -9)]
        self.assertEqual('첫 문장\n두 번째 문장', pf.latest_teacher_input(rows))
        pf.mark_request_end(rows)
        self.assertEqual('첫 문장\n두 번째 문장', pf.latest_teacher_input(rows))
        rows += [send('다음 질문', -2), send('추가 설명', -1)]
        self.assertEqual('다음 질문\n추가 설명', pf.latest_teacher_input(rows))
        pf.mark_request_end(rows)
        self.assertEqual('다음 질문\n추가 설명', pf.latest_teacher_input(rows))
        self.assertEqual(2, len(pl.build_history(rows)))

    def test_absence_keeps_queued_messages_together_for_a_wake_reply(self):
        rows = [send('자는구나', -1800), ('absent', '(취침중)', (NOW-dt.timedelta(seconds=1790)).isoformat(), 'sleep'),
                send('일어나면 연락해', -1200), ('absent', '(취침중)', (NOW-dt.timedelta(seconds=1190)).isoformat(), 'sleep')]
        pf.mark_request_end(rows)
        self.assertEqual('자는구나\n일어나면 연락해', pf.latest_teacher_input(rows))
        self.assertEqual(1, len(pl.build_history(rows)))
        self.assertNotIn('취침중', str(pl.build_history(rows)))

    def test_recording_is_idempotent_and_survives_save_load_without_text_or_time_changes(self):
        rows = [send('메시지 그대로', -1)]
        before = rows[0][:3]
        self.assertTrue(pf.mark_request_end(rows))
        self.assertFalse(pf.mark_request_end(rows))
        self.assertEqual(before, rows[0][:3])
        with tempfile.TemporaryDirectory() as folder, patch.object(history_store, 'HISTORY_PATH', str(Path(folder)/'history.json')):
            history_store.save({'mika': rows}, {'mika': 0}, {})
            restored, _, _ = history_store.load()
        self.assertEqual(rows, restored['mika'])
        restored['mika'].append(send('새 질문', 1))
        self.assertEqual('새 질문', pf.latest_teacher_input(restored['mika']))
        self.assertEqual('오래된 형식', pf.latest_teacher_input([('send', '오래된 형식')]))
        self.assertFalse(pf.mark_request_end([('recv', '이미 답했어')]))

    def test_both_live_and_wake_record_the_request_before_starting_a_worker(self):
        tree = ast.parse((ROOT/'main.py').read_text(encoding='utf-8-sig'))
        app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
        for name in ('_process_user_message', '_process_next_wake'):
            method = next(n for n in app.body if isinstance(n, ast.FunctionDef) and n.name == name)
            calls = [n for n in ast.walk(method) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
            mark = next(n for n in calls if n.func.attr == 'mark_request_end')
            assemble = next(n for n in calls if n.func.attr == 'assemble')
            start = next(n for n in calls if n.func.attr == 'start')
            self.assertLess(mark.lineno, assemble.lineno, name)
            self.assertLess(assemble.lineno, start.lineno, name)
            self.assertTrue(any(mark.lineno < n.lineno < start.lineno and n.func.attr == '_save_history' for n in calls), name)


if __name__ == '__main__':
    unittest.main()
