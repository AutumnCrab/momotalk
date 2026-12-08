"""Calendar facts must stay explicit even when an activity mentions the weekend."""
import datetime as dt
import unittest

import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class CalendarContextTests(unittest.TestCase):
    def test_reported_friday_momoi_proactive_has_explicit_weekday_facts(self):
        now = dt.datetime(2026, 10, 30, 8, 2)
        p = pl.load_persona('momoi')
        _, entry = pl.current_activity_entry(p, now)
        activity = entry['text']
        self.assertTrue('주말을 기대하며' in activity)
        note = pl.build_proactive_note(
            activity, pl.recent_schedule_context(p, now, hours=12), persona=p)
        prompt, _ = pl.assemble('momoi', [], now=now, proactive_note=note)
        self.assertTrue('[오늘 날짜] 2026-10-30 (금요일)' in prompt, 'date and weekday must be explicit')
        self.assertTrue('[요일 구분] 평일 (월~금). 오늘은 주말이 아니다.' in prompt,
                        'anticipating the weekend must not make Friday a weekend')
        self.assertTrue('주말을 기대하며' in prompt, 'keep the original activity')
        self.assertTrue('[지금 시각] 금요일 아침 08:00' in prompt, 'keep existing time formatting')
        self.assertTrue('[날짜·요일]' in prompt, 'calendar facts need a shared interpretation rule')

    def test_weekend_boundaries_use_today_even_with_previous_day_activities(self):
        cases = (
            (dt.datetime(2026, 10, 30, 23, 59), '2026-10-30 (금요일)', '평일 (월~금). 오늘은 주말이 아니다.'),
            (dt.datetime(2026, 10, 31, 0, 0), '2026-10-31 (토요일)', '주말 (토·일).'),
            (dt.datetime(2026, 11, 1, 23, 59), '2026-11-01 (일요일)', '주말 (토·일).'),
            (dt.datetime(2026, 11, 2, 0, 0), '2026-11-02 (월요일)', '평일 (월~금). 오늘은 주말이 아니다.'),
        )
        for key in ('momoi', 'hoshino'):
            for now, date_label, day_type in cases:
                with self.subTest(key=key, now=now):
                    prompt = pl.build_system_prompt(pl.load_persona(key), now=now)
                    self.assertTrue('[오늘 날짜] ' + date_label in prompt, 'wrong calendar date')
                    self.assertTrue('[요일 구분] ' + day_type in prompt, 'wrong weekday/weekend classification')


if __name__ == '__main__':
    unittest.main()
