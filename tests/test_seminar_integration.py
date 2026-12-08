import copy
import datetime as dt
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from momotalk import persona_loader as pl, event_loader as el
from momotalk.paths import get_base_dir
from momotalk.student_registry import registered_keys, groups, group_peers, roster
from momotalk.student_validation import validate_persona, DAYS, minute
from momotalk.persona_features import BLOCKS, select_few_shots, MAX_FIELD_CHARS
from momotalk.data_loader import load_characters
import check_schedule as checker

ROOT=Path(get_base_dir());KEYS=('yuuka','noa','koyuki','rio')
MONDAY=dt.datetime(2026,9,21)
def read(rel): return json.loads((ROOT/rel).read_text(encoding='utf-8'))

class SeminarIntegrationTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(el,'_events_cache',[]),patch.object(el,'_save_dates',side_effect=AssertionError('No event-date writes in tests')),patch.object(pl.weather,'_cache',None)):
            p.start();self.addCleanup(p.stop)
        self.students={key:pl.load_persona(key) for key in KEYS}

    def test_original_nineteen_and_four_active_events_byte_preserved(self):
        hashes=read('tests/seminar_preservation_hashes.json')
        for rel,expected in hashes.items():
            with self.subTest(file=rel):self.assertEqual(expected,hashlib.sha256((ROOT/rel).read_bytes()).hexdigest())

    def test_named_students_and_group_reach_ui_loader(self):
        loaded={c['key']:c for c in load_characters()}
        self.assertTrue(set(KEYS).issubset(loaded))
        expected={'yuuka':'하야세 유우카','noa':'우시오 노아','koyuki':'쿠로사키 코유키','rio':'츠카츠키 리오'}
        for key,name in expected.items():
            self.assertEqual(name,loaded[key]['full_name']);self.assertEqual([],loaded[key]['schedule'])
            self.assertEqual('',loaded[key]['profile_img'])
            self.assertEqual(set(KEYS)-{key},set(group_peers(key)))
        self.assertNotIn('yuuka',group_peers('momoi'))

    def test_identity_dates_and_grade_are_not_copied(self):
        expected={'yuuka':('03-14',16,2),'noa':('04-13',16,2),'koyuki':('02-14',15,1),'rio':('06-06',17,3)}
        for key,(birthday,age,grade) in expected.items():
            s=self.students[key];c=read('student_review/seminar_20260923/'+key+'/candidate.json')
            self.assertEqual(birthday,s['birthday']);self.assertEqual(age,s['age']);self.assertEqual(grade,c['identity']['grade'])

    def test_new_students_strict_schema_and_sleep_have_zero_warnings(self):
        for key,s in self.students.items():
            r=validate_persona(s,registered_keys(),read('data/places.json'),strict=True)
            self.assertTrue(r['ok'],(key,r));self.assertEqual([],r['warnings'])

    def test_all_six_blocks_fit_and_reach_prompt(self):
        now=MONDAY.replace(hour=18)
        for key,s in self.students.items():
            prompt=pl.build_system_prompt(s,now)
            for field,title in BLOCKS:
                self.assertLessEqual(len(json.dumps(s[field],ensure_ascii=False,separators=(',',':'))),MAX_FIELD_CHARS)
                self.assertIn('['+title+']',prompt)
            self.assertNotIn('설정이 너무 길어 생략됨',prompt)
            self.assertNotIn('https://',prompt)
            self.assertNotIn('student_review/',prompt)

    def test_fourteen_reconstructed_examples_per_student(self):
        for s in self.students.values():
            self.assertEqual(14,len(s['teacher_few_shot']))
            self.assertEqual(14,len({e['user'] for e in s['teacher_few_shot']}))
            self.assertTrue(all(e['basis']=='inferred_reconstructed_not_official_quote' for e in s['teacher_few_shot']))
        self.assertEqual(56,sum(len(s['teacher_few_shot']) for s in self.students.values()))

    def test_same_comfort_input_has_four_distinct_designed_replies(self):
        replies=[]
        for s in self.students.values():
            ex=next(e for e in s['teacher_few_shot'] if e['user']=='오늘 너무 힘들었어.')
            replies.append(tuple(ex['reply']))
            self.assertIn(ex,select_few_shots(s,ex['user']))
        self.assertEqual(4,len(set(replies)))

    def test_rio_address_is_not_the_other_students_register(self):
        self.assertEqual(['선생'],self.students['rio']['address_terms']['teacher'])
        for e in self.students['rio']['teacher_few_shot']:
            self.assertNotIn('선생님',' '.join(e['reply']))
        for key in KEYS[:3]:self.assertEqual(['선생님'],self.students[key]['address_terms']['teacher'])
        for key,s in self.students.items():self.assertEqual(s['address_terms']['teacher'],s['teacher_relationship']['address'])

    def test_runtime_awake_matches_every_minute_of_all_four_weeks(self):
        for key,s in self.students.items():
            for d,day in enumerate(DAYS):
                entries=sorted((minute(t),e) for t,e in s['activity'][day].items())
                self.assertEqual(0,entries[0][0])
                index=0
                for m in range(1440):
                    while index+1<len(entries) and entries[index+1][0]<=m:index+=1
                    expected=entries[index][1].get('tag')!='S'
                    now=MONDAY+dt.timedelta(days=d,minutes=m)
                    self.assertEqual(expected,pl.is_awake(s,now),(key,day,m))

    def test_busy_sleep_and_free_time_use_existing_runtime(self):
        for key,s in self.students.items():
            for d,day in enumerate(DAYS):
                for time,e in s['activity'][day].items():
                    now=MONDAY+dt.timedelta(days=d,minutes=minute(time))
                    expected={'S':'sleep','W':'busy'}.get(e.get('tag'))
                    self.assertEqual(expected,pl.availability_status(s,now),(key,day,time))

    def test_explicit_physical_companions_reciprocal_at_every_boundary(self):
        for key,s in self.students.items():
            for d,day in enumerate(DAYS):
                slots=sorted((minute(t),e) for t,e in s['activity'][day].items())
                for i,(start,e) in enumerate(slots):
                    end=slots[i+1][0] if i+1<len(slots) else 1440
                    for peer in e.get('with',[]):
                        for m in (start,end-1):
                            now=MONDAY+dt.timedelta(days=d,minutes=m)
                            _,pe=pl.current_activity_entry(self.students[peer],now)
                            self.assertEqual(e['place'],pe['place'],(key,peer,day,m))
                            self.assertIn(key,pe['with'])
                            self.assertNotEqual('S',pe.get('tag'))

    def test_remote_rio_not_rendered_as_physically_together(self):
        now=MONDAY+dt.timedelta(days=2,hours=17,minutes=10)
        for key in KEYS[:3]:
            note=pl.build_co_present_note(key,now)
            together=note.split('[지금 따로 있는 사람]')[0]
            self.assertNotIn('\n  리오:',together)
            self.assertIn('\n  리오:',note)
            self.assertIn('원격',pl.current_activity(self.students[key],now)[1])
        note=pl.build_co_present_note('rio',now)
        self.assertNotIn('[지금 같이 있는 사람]',note)
        self.assertIn('[지금 따로 있는 사람]',note)

    def test_private_homes_are_not_shared_locations(self):
        now=MONDAY.replace(hour=22,minute=15)
        for key in KEYS:self.assertNotIn('[지금 같이 있는 사람]',pl.build_co_present_note(key,now))

    def test_rain_fallback_uses_real_target_and_no_stale_peers(self):
        s=self.students['yuuka'];now=MONDAY+dt.timedelta(days=5,hours=15,minutes=50)
        with patch.object(pl.weather,'is_bad_weather',return_value=True):
            _,e=pl.current_activity_entry(s,now)
        self.assertEqual('집',e['place']);self.assertEqual([],e['with'])
        with patch.object(pl.weather,'is_bad_weather',return_value=False):
            _,e=pl.current_activity_entry(s,now)
        self.assertEqual('밀레니엄 산책로',e['place'])

    def test_new_event_candidates_remain_outside_active_events(self):
        p=read('data/event_candidates/seminar_candidates.json')
        self.assertFalse(p['active']);self.assertEqual(2,len(p['candidates']))
        newids={x['id'] for x in p['candidates']}
        active=[json.loads(f.read_text()) for f in (ROOT/'data/events').glob('*.json')]
        self.assertFalse(newids & {x['id'] for x in active})
        self.assertTrue(all(not(set(KEYS)&set(x.get('participants',[]))) for x in active))

    def test_nonparticipant_keeps_regular_activity(self):
        event={'id':'fixture','name':'fixture','participants':['aru'],'trigger':{'duration_days':2},'schedules':{'aru':{'day1':{'08:00':{'text':'fixture'}}}}}
        now=MONDAY.replace(hour=15,minute=10)
        with patch.object(el,'_events_cache',[event]),patch.object(el,'_dates_cache',{'fixture':{'2026':'2026-09-21'}}):
            for key in KEYS:
                self.assertIsNone(el.activity_for(key,now.date()))
                self.assertEqual(self.students[key]['activity']['mon']['15:00']['text'] if key!='rio' else self.students[key]['activity']['mon']['14:00']['text'],pl.current_activity(self.students[key],now)[1])

    def test_short_name_is_not_matched_inside_unrelated_word(self):
        self.assertFalse(checker.mentions_name('시나리오를 검토하기','리오'))
        self.assertTrue(checker.mentions_name('리오와 원격으로 이야기하기','리오'))
        self.assertTrue(checker.mentions_name('유우카·노아와 이야기하기','노아'))

    def test_existing_schedule_warnings_not_increased(self):
        warnings=checker.check()
        self.assertEqual(2,len(warnings),warnings)
        self.assertTrue(all(('shiroko' in w or 'kuroko' in w) for w in warnings))

    def test_review_sources_present_and_production_matches_review(self):
        for key,s in self.students.items():
            c=read('student_review/seminar_20260923/'+key+'/candidate.json')
            self.assertEqual(s,c['student'])
            self.assertTrue(c['request']['sources'])
            self.assertTrue(all(x['status']=='paraphrased_analysis_not_quote' for x in c['request']['source_records']))
            self.assertFalse(s['persona_revision']['live_model_tested'])