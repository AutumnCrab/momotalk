"""Kei separates ordinary concern, light teasing and overwhelming embarrassment."""
import copy
import datetime as dt
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl, event_loader as el
from momotalk.register_guard import register_policy, register_violations
from tests.test_nickname_reactions import delivery, NOW


class KeiReactionIntensityTests(unittest.TestCase):
    def test_concern_light_teasing_and_peak_examples_are_distinct(self):
        persona = pl.load_persona('kei')
        examples = {e['user']: e for e in persona['few_shot']}
        concern = examples['요즘 무리한다고 들었는데 괜찮지?']
        nickname = examples['그래그래 고맙구나 케이쨩. 케이쨩도 무리하지마렴~~']
        praise = examples['케이쨩, 귀여워!']
        for example in (concern, nickname, praise):
            self.assertFalse(any('으아' in s or '죽' in s for s in example['reply']))
            self.assertFalse(register_violations(register_policy(persona), example['reply']))
        self.assertTrue(concern['reply'][0].startswith('네? 제가 무리한다고요?'))
        self.assertTrue('누가 케이쨩입니까?!' in nickname['reply'])
        peaks = [e for e in persona['few_shot'] if any('으아' in s or '죽' in s for s in e['reply'])]
        self.assertEqual(1, len(peaks))
        self.assertTrue('녹음' in peaks[0]['user'] and '모두 앞' in peaks[0]['user'])
        self.assertTrue('극도의 당황' in peaks[0]['voice_tone'])
        self.assertEqual(12, len(persona['few_shot']))

    def test_first_nickname_protest_survives_but_repeated_protest_keeps_the_actual_reply(self):
        now = NOW
        nickname = '그래그래 고맙구나 케이쨩. 케이쨩도 무리하지마렴~~'
        care = '뭐, 어쨌든 알겠습니다. 선생님도 무리하지 마세요.'
        rows = [('recv', '네? 제가 무리한다고요?', (now-dt.timedelta(seconds=30)).isoformat(), 'live'),
                ('send', nickname, now.isoformat())]
        self.assertEqual(['누가 케이쨩입니까?!', care],
                         [r[1] for r in delivery(rows, ['누가 케이쨩입니까?!', care])._msg_queue])
        repeated = [('recv', '누가 케이쨩입니까?! ' + care,
                     (now-dt.timedelta(seconds=20)).isoformat(), 'live'),
                    ('send', '케이쨩도 잘 쉬어', now.isoformat())]
        before = copy.deepcopy(repeated)
        actual = delivery(repeated, ['누가 케이쨩입니까?!', '선생님도 잘 쉬세요.'])
        self.assertEqual(['선생님도 잘 쉬세요.'], [r[1] for r in actual._msg_queue])
        self.assertEqual(before, repeated)

    def test_rules_and_examples_reach_reported_concern_prompt_without_rewriting_history(self):
        now = dt.datetime(2026, 12, 17, 21, 41, 10)
        rows = [('recv', '식사는 챙기셨나요?', (now-dt.timedelta(seconds=17)).isoformat(), 'live'),
                ('send', '응', (now-dt.timedelta(seconds=14)).isoformat()),
                ('send', '둘 다 문제없단다', (now-dt.timedelta(seconds=12)).isoformat()),
                ('send', '케이', (now-dt.timedelta(seconds=6)).isoformat()),
                ('send', '요즘 무리한다고 들었는데 괜찮지?', now.isoformat(), 'request_end')]
        before = copy.deepcopy(rows)
        with patch.object(el, '_events_cache', []), patch.object(el, '_save_dates'), patch.object(
                pl.weather, 'describe', return_value=''), patch.object(pl.weather, 'is_bad_weather', return_value=False):
            prompt, history = pl.assemble('kei', rows, now=now)
        for required in ('평범한 걱정', '단순한 애칭이나 귀엽다는 칭찬', '극도의 당황',
                         '네? 제가 무리한다고요?', '누가 케이쨩입니까?!'):
            self.assertTrue(required in prompt, 'missing reaction-intensity guidance')
        self.assertTrue('무리한다고 들었는데' in str(history))
        self.assertEqual(before, rows)


if __name__ == '__main__':
    unittest.main()
