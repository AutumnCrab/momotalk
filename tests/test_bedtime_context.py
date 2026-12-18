"""Pre-sleep chat hints use the same schedule boundaries as reply availability."""
import copy
import datetime as dt
import unittest
from unittest.mock import patch

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl, event_loader as el
from momotalk.student_registry import registered_keys


class BedtimeContextTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(el, '_events_cache', []),
                  patch.object(el, '_save_dates', side_effect=AssertionError('no state writes')),
                  patch.object(pl.weather, 'describe', return_value=''),
                  patch.object(pl.weather, 'is_bad_weather', return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.persona = {
            'key': 'bedtime_fixture',
            'awake': {day: ['08:00-23:30'] for day in pl.WEEKDAY_KEYS},
            'activity': {day: {
                '00:00': {'text': '수면', 'tag': 'S'},
                '08:00': {'text': '개인 시간', 'tag': None},
                '23:30': {'text': '수면', 'tag': 'S'},
            } for day in pl.WEEKDAY_KEYS},
        }

    def test_exact_fifteen_minute_window_preserves_sleep_boundary(self):
        for clock, expected in [('23:14:59', False), ('23:15:00', True),
                                ('23:29:59', True), ('23:30:00', False),
                                ('23:31:00', False), ('12:00:00', False)]:
            now = dt.datetime.fromisoformat('2026-12-07T' + clock)
            with self.subTest(clock=clock):
                self.assertEqual(expected, bool(pl.build_bedtime_note(self.persona, now)))
        self.assertEqual('sleep', pl.availability_status(
            self.persona, dt.datetime(2026, 12, 7, 23, 30)))

    def test_midnight_and_cross_midnight_wake_ranges(self):
        for bedtime in (dt.datetime(2026, 12, 7), dt.datetime(2026, 12, 8, 2)):
            p = copy.deepcopy(self.persona)
            clock = bedtime.strftime('%H:%M')
            for day in pl.WEEKDAY_KEYS:
                p['awake'][day] = ['08:00-24:00' if clock == '00:00' else '08:00-02:00']
                p['activity'][day] = {
                    clock: {'text': '수면', 'tag': 'S'},
                    '08:00': {'text': '개인 시간', 'tag': None},
                }
            with self.subTest(bedtime=bedtime):
                self.assertTrue(pl.build_bedtime_note(p, bedtime-dt.timedelta(minutes=15)))
                self.assertFalse(pl.build_bedtime_note(p, bedtime-dt.timedelta(minutes=16)))
                self.assertFalse(pl.build_bedtime_note(p, bedtime))

    def test_continuous_awake_midnight_and_missing_schedule_have_no_hint(self):
        p = {'awake': {day: ['00:00-24:00'] for day in pl.WEEKDAY_KEYS}}
        for persona in (p, {}):
            self.assertEqual('', pl.build_bedtime_note(persona, dt.datetime(2026, 12, 7, 23, 50)))

    def test_busy_status_is_preserved_and_sleep_tags_work_without_awake(self):
        p = copy.deepcopy(self.persona)
        p['activity']['mon']['23:00'] = {'text': '업무', 'tag': 'W'}
        now = dt.datetime(2026, 12, 7, 23, 20)
        self.assertEqual('', pl.build_bedtime_note(p, now))
        self.assertEqual('busy', pl.availability_status(p, now))
        p = copy.deepcopy(self.persona)
        p.pop('awake')
        self.assertTrue(pl.build_bedtime_note(p, now))

    def test_event_overrides_shift_the_hint_with_the_actual_sleep_time(self):
        later = {'00:30': {'text': '이벤트 수면', 'tag': 'S'},
                 '08:00': {'text': '이벤트 휴식', 'tag': None}}
        with patch.object(el, 'activity_for', return_value=later), patch.object(
                el, 'awake_for', return_value=['00:00-00:30', '08:00-24:00']):
            self.assertFalse(pl.build_bedtime_note(self.persona, dt.datetime(2026, 12, 7, 23, 15)))
            self.assertTrue(pl.build_bedtime_note(self.persona, dt.datetime(2026, 12, 8, 0, 15)))

    def test_all_students_receive_the_hint_through_real_prompt_assembly(self):
        for key in registered_keys():
            persona = pl.load_persona(key)
            bedtime = None
            for offset in range(7):
                date = dt.date(2026, 12, 7) + dt.timedelta(days=offset)
                midnight = dt.datetime.combine(date, dt.time())
                candidates = {midnight + dt.timedelta(minutes=pl._parse_hhmm(clock))
                              for clock in (persona.get('activity') or {}).get(pl.WEEKDAY_KEYS[offset], {})}
                candidates.update(midnight + dt.timedelta(minutes=end + (1440 if start > end else 0))
                                  for start, end in (pl._awake_ranges(persona, date) or []))
                for candidate in sorted(candidates):
                    if (pl.availability_status(persona, candidate) == 'sleep'
                            and pl.availability_status(persona, candidate-dt.timedelta(minutes=15)) is None):
                        bedtime = candidate
                        break
                if bedtime:
                    break
            with self.subTest(student=key):
                self.assertIsNotNone(bedtime, 'need a real available-to-sleep boundary')
                now = bedtime-dt.timedelta(minutes=15)
                rows = [['send', '지금 뭐 해?', now.isoformat()]]
                prompt, history = pl.assemble(key, rows, now=now)
                for required in ('[취침 전 대화]', '하암', '하품 소리', '말투와 호칭',
                                 '질문이나 부탁', persona['speech_style']):
                    self.assertTrue(required in prompt, (key, 'missing prompt rule'))
                self.assertIn('지금 뭐 해?', str(history))
                self.assertEqual('', pl.build_bedtime_note(persona, bedtime))


if __name__ == '__main__':
    unittest.main()
