"""Verify cross-turn repetition instructions without invoking a model API."""
import datetime as dt
from pathlib import Path
import sys
from pathlib import Path
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class CrossTurnRepetition(unittest.TestCase):
    def test_reported_proactive_exchange_reaches_the_shared_semantic_rule(self):
        rows = [
            ('recv', '선생님, 지금 잠시 시간 괜찮으신가요?', '2026-10-27T14:29:31', 'proactive'),
            ('recv', '식당에서 점심을 먹으며 회의 내용을 정리하고 있습니다.', '2026-10-27T14:29:33', 'proactive'),
            ('send', '안녕안녕 아코쨩', '2026-10-27T14:37:29'),
            ('send', '좋은 한 주 보내고있니?', '2026-10-27T14:37:34'),
        ]
        prompt, history = pl.assemble('ako', rows, now=dt.datetime(2026, 10, 27, 14, 37, 40))
        self.assertTrue('[턴 간 의미 중복 금지' in prompt)
        self.assertTrue('단어·어순을 바꾸거나 문장을 합쳐도' in prompt)
        self.assertFalse('다시 할 거면 새 디테일을 덧붙이거나 다르게 말한다' in prompt)
        self.assertTrue('[방금 먼저 말 건 상황 - 사실]' in prompt)
        self.assertTrue('회의 내용을 정리' in history[1]['parts'][0]['text'])
        self.assertEqual('안녕안녕 아코쨩\n좋은 한 주 보내고있니?', history[-1]['parts'][0]['text'])

    def test_all_students_allow_reasked_questions_without_inventing_new_facts(self):
        for path in (SOURCE / 'prompts').glob('*.json'):
            prompt, _ = pl.assemble(path.stem, [('send', '지금 뭐 하고 있어?', '2026-10-27T14:37:34')],
                                    now=dt.datetime(2026, 10, 27, 14, 37, 40))
            for rule in ('[턴 간 의미 중복 금지', '명시적으로 다시 묻거나',
                         '반복을 피하려고 새 장소·업무·사건을 지어내지 않는다',
                         '인사·일반적인 안부에는 이미 말한 근황을 다시 보고하지 않는다',
                         '새 정보가 필요 없으면 짧게 반응하고 끝낸다'):
                self.assertTrue(rule in prompt, (path.stem, rule))
            self.assertTrue('[끝인사]' in prompt)
            self.assertTrue('[적극적인 걱정]' in prompt)


if __name__ == '__main__':
    unittest.main(verbosity=1)
