import datetime as dt
from pathlib import Path
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class OpeningBoundariesTests(unittest.TestCase):
    def test_unanswered_old_opening_is_not_part_of_current_opening_for_any_student(self):
        old = [('recv', 'OLD_EVENING', '2026-11-01T18:17:01', 'proactive')]
        latest = [('recv', 'CURRENT_OPENING', '2026-11-15T14:24:53', 'proactive'),
                  ('recv', 'CURRENT_REASON', '2026-11-15T14:24:56', 'proactive')]
        rows = old + latest + [('send', '좋은 하루 보내고 있니?', '2026-11-15T14:25:09')]
        self.assertEqual([r[1] for r in latest], pl._detect_proactive_burst(rows))
        for path in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
            prompt, history = pl.assemble(path.stem, rows, now=dt.datetime(2026, 11, 15, 14, 25, 14))
            self.assertFalse('OLD_EVENING' in prompt, path.stem)
            self.assertTrue('CURRENT_REASON' in prompt)
            self.assertTrue('[이번 답변의 초점]' in prompt, path.stem)
            self.assertTrue('안부를 업무 보고로 대체하지 않는다' in prompt, path.stem)
            self.assertTrue('OLD_EVENING' in str(history), 'preserve actual past conversation')

    def test_boundary_keeps_a_single_burst_crossing_midnight_and_rejects_unverifiable_old_rows(self):
        cases = (
            ('2026-11-14T23:59:59', '2026-11-15T00:00:01', ['first', 'second']),
            ('2026-11-15T12:00:00', '2026-11-15T13:00:00', ['second']),
            ('invalid', '2026-11-15T13:00:00', ['second']),
            ('2026-11-15T14:00:00', '2026-11-15T13:00:00', ['second']),
        )
        for earlier, later, expected in cases:
            rows = [('recv', 'first', earlier, 'proactive'), ('recv', 'second', later, 'proactive'),
                    ('send', 'answer', '2026-11-15T13:00:20')]
            self.assertEqual(expected, pl._detect_proactive_burst(rows))


if __name__ == '__main__':
    unittest.main()
