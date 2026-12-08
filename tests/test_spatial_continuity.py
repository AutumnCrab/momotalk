import datetime as dt
from pathlib import Path
import unittest
from unittest.mock import patch
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class SpatialContinuityTests(unittest.TestCase):
    def test_outdoor_opening_survives_with_weather_without_window_assumption(self):
        rows = [('recv', '지금 밖인데 비가 오네. 돌아가는 길이야.', '2026-11-08T16:17:56', 'proactive'),
                ('send', '잠깐 멍때리고 있었지.', '2026-11-08T16:19:46')]
        with patch.object(pl.weather, 'describe', return_value='비'), patch.object(pl.weather, 'is_bad_weather', return_value=False):
            for path in (Path(__file__).resolve().parents[1] / 'prompts').glob('*.json'):
                prompt, history = pl.assemble(path.stem, rows, now=dt.datetime(2026, 11, 8, 16, 19, 50))
                self.assertTrue('[장소·행동의 연속성]' in prompt, path.stem)
                self.assertFalse('창밖을 본 정도의 정보' in prompt)
                self.assertEqual(rows[0][1], history[0]['parts'][0]['text'])
                self.assertEqual(rows[1][1], history[1]['parts'][0]['text'])


if __name__ == '__main__':
    unittest.main()
