"""A valid generation plus register repair must fit inside the UI deadline."""
import ast
import contextlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import gemini_client as gc, persona_loader as pl
from momotalk.register_guard import register_policy

ROOT = Path(__file__).resolve().parents[1]
TREE = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8-sig'))
APP = next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == 'MomoApp')
INIT = next(n for n in APP.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
TIMEOUT = next(n.value for n in ast.walk(INIT) if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Attribute) and t.attr == 'GEMINI_TIMEOUT_MS' for t in n.targets))
HANDLERS = [n for n in APP.body if isinstance(n, ast.FunctionDef)
            and n.name in ('_on_reply', '_check_live_timeout')]
HANDLER_NS = {}
exec(compile(ast.fix_missing_locations(ast.Module(body=HANDLERS, type_ignores=[])), 'main.py', 'exec'), HANDLER_NS)
RUN = next(n for n in ast.parse((ROOT / 'momotalk/gemini_client.py').read_text(encoding='utf-8')).body
           if isinstance(n, ast.ClassDef) and n.name == 'GeminiWorker')
RUN = next(n for n in RUN.body if isinstance(n, ast.FunctionDef) and n.name == 'run')


class Worker(SimpleNamespace):
    __hash__ = object.__hash__
    __eq__ = object.__eq__


class ReplyTimeoutBudgetTests(unittest.TestCase):
    def run_worker(self, durations, responses):
        elapsed = [0.0]
        calls, options, delivered, failures = [], [], [], []
        deadline = eval(compile(ast.Expression(TIMEOUT), 'timeout', 'eval'), vars(gc)) / 1000
        app = SimpleNamespace(_workers=[], _abandoned_workers=set(), window=None,
                              state=SimpleNamespace(end=lambda key: None), _sync_input_lock=lambda: None,
                              on_message=lambda key, messages, reason: delivered.append((messages, reason)))
        worker = Worker(char_key='hina', api_key='offline-secret', model='offline-model',
                        system_prompt='private-prompt', contents=[], _context_text='',
                        _register_policy=register_policy(pl.load_persona('hina')))
        worker.done = SimpleNamespace(emit=lambda key, messages: HANDLER_NS['_on_reply'](app, key, messages, worker))
        worker.failed = SimpleNamespace(emit=lambda *args: failures.append(args))
        app._workers.append(worker)

        def advance(seconds):
            elapsed[0] += seconds
            if elapsed[0] >= deadline and worker not in app._abandoned_workers:
                HANDLER_NS['_check_live_timeout'](app, worker, 'hina')

        def request(**kwargs):
            index = len(calls)
            calls.append(kwargs)
            advance(durations[index])
            response = responses[index]
            if isinstance(response, Exception):
                raise response
            return SimpleNamespace(text=json.dumps({'messages': response}, ensure_ascii=False))

        def client(**kwargs):
            options.append(kwargs)
            return SimpleNamespace(models=SimpleNamespace(generate_content=request))

        fake_types = SimpleNamespace(GenerateContentConfig=lambda **kw: kw,
                                     HttpOptions=lambda **kw: SimpleNamespace(**kw),
                                     HttpRetryOptions=lambda **kw: SimpleNamespace(**kw))
        genai = SimpleNamespace(Client=client, types=fake_types)
        namespace = dict(vars(gc), time=SimpleNamespace(monotonic=lambda: elapsed[0], sleep=advance))
        exec(compile(ast.fix_missing_locations(ast.Module(body=[RUN], type_ignores=[])), 'gemini_client.py', 'exec'), namespace)
        output = io.StringIO()
        with patch.dict(sys.modules, {'google': SimpleNamespace(genai=genai), 'google.genai': genai}), contextlib.redirect_stdout(output):
            namespace['run'](worker)
        return SimpleNamespace(delivered=delivered, failures=failures, calls=calls, options=options,
                               elapsed=elapsed[0], deadline=deadline, output=output.getvalue())

    def test_valid_reply_with_one_repair_is_not_discarded_at_twenty_five_seconds(self):
        result = self.run_worker([15, 12], [['고마워요, 선생님.'], ['고마워, 선생님.']])
        self.assertEqual([(['고마워, 선생님.'], 'live')], result.delivered)
        self.assertEqual([], result.failures)
        self.assertEqual(2, len(result.calls))
        self.assertLess(result.elapsed, result.deadline)

    def test_transport_retry_budget_is_bounded_and_stage_logs_contain_no_payload(self):
        result = self.run_worker([15, 3], [TimeoutError('offline timeout'), ['고마워, 선생님.']])
        self.assertEqual([(['고마워, 선생님.'], 'live')], result.delivered)
        self.assertEqual(2, len(result.calls))
        for kwargs in result.options:
            http = kwargs.get('http_options')
            self.assertIsNotNone(http)
            self.assertEqual(15000, http.timeout)
            self.assertEqual(1, http.retry_options.attempts)
        budget = (gc.MAX_ATTEMPTS + 1) * gc.REQUEST_TIMEOUT_MS / 1000 + (gc.MAX_ATTEMPTS - 1) * gc.RETRY_DELAY_SEC
        self.assertGreater(result.deadline, budget)
        self.assertIn('generate_start', result.output)
        self.assertIn('request_failed', result.output)
        self.assertNotIn('private-prompt', result.output)
        self.assertNotIn('offline-secret', result.output)
        self.assertNotIn('고마워', result.output)

    def test_reply_after_the_actual_ui_deadline_stays_abandoned(self):
        result = self.run_worker([80], [['고마워, 선생님.']])
        self.assertEqual(1, len(result.delivered))
        self.assertEqual('live_timeout', result.delivered[0][1])
        self.assertNotIn('고마워', str(result.delivered))


if __name__ == '__main__':
    unittest.main()
