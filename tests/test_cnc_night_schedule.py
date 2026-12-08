import datetime as dt
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.student_validation import derive_awake

KEYS=('neru','asuna','karin','akane','toki')


class CNCNightScheduleTests(unittest.TestCase):
    def test_cross_midnight_bedtimes_change_status_at_the_actual_boundary(self):
        cases=[('neru',dt.datetime(2026,12,12,1,30)),
               ('toki',dt.datetime(2026,12,12,2,0)),
               ('asuna',dt.datetime(2026,12,9,0,30)),
               ('karin',dt.datetime(2026,12,7,23,30)),
               ('akane',dt.datetime(2026,12,10,23,30)),
               ('neru',dt.datetime(2026,12,7,0,0)),
               ('toki',dt.datetime(2026,12,6,2,0))]
        for key,bedtime in cases:
            with self.subTest(student=key,bedtime=bedtime):
                p=pl.load_persona(key)
                self.assertIsNone(pl.availability_status(p,bedtime-dt.timedelta(minutes=1)))
                self.assertTrue(pl.is_awake(p,bedtime-dt.timedelta(minutes=1)))
                self.assertEqual('sleep',pl.availability_status(p,bedtime))
                self.assertFalse(pl.is_awake(p,bedtime))

    def test_awake_matches_sleep_slots_and_weekdays_are_varied(self):
        for key in KEYS:
            p=pl.load_persona(key)
            self.assertEqual(derive_awake(p['activity']),p['awake'],key)
            starts={clock for day in p['activity'].values() for clock,e in day.items() if e['tag']=='S'}
            self.assertGreaterEqual(len(starts),3,key)
            for slots in p['activity'].values():
                for clock,e in slots.items():
                    if '19:00'<=clock<'23:00' and e['tag'] is None:
                        self.assertFalse(any(s in e['text'] for s in ('잠들','취침','잠자리')),(key,clock,e))


if __name__=='__main__':unittest.main()
