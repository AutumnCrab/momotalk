"""Data and runtime integration contracts, not a live Gemini voice-quality benchmark."""
import copy
import datetime as dt
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from momotalk import persona_loader as pl, event_loader as el
from momotalk.paths import get_base_dir
from momotalk.student_registry import registered_keys, group_peers, groups, roster
from momotalk.student_validation import DAYS, minute, validate_persona, derive_awake
from momotalk.persona_features import BLOCKS, MAX_FIELD_CHARS, MAX_EXAMPLES, select_few_shots
from momotalk.student_batch import _load_manifest
from momotalk.data_loader import load_characters
import check_schedule as checker

ROOT=Path(get_base_dir());KEYS=('mika','seia','nagisa')
MONDAY=dt.datetime(2026,9,21)
BATCH='student_review/teaparty_20260923/'
def read(rel):return json.loads((ROOT/rel).read_text(encoding='utf-8'))
def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def now(day,m):return MONDAY+dt.timedelta(days=day,minutes=m)

class TeaPartyIntegrationTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(el,'_events_cache',[]),patch.object(el,'_save_dates',side_effect=AssertionError('no state writes')),patch.object(pl.weather,'_cache',None)):
            p.start();self.addCleanup(p.stop)
        self.students={k:pl.load_persona(k) for k in KEYS}

    def test_previous_twenty_three_prompts_and_four_events_byte_identical(self):
        hashes=read('tests/teaparty_preservation_hashes.json')
        self.assertEqual(27,len(hashes))
        self.assertEqual(23,sum(p.startswith('prompts/') for p in hashes))
        for rel,expected in hashes.items():
            self.assertEqual(expected,hashlib.sha256((ROOT/rel).read_bytes()).hexdigest(),rel)

    def test_baseline_roster_entries_groups_places_and_runtime_unchanged(self):
        hashes=read('tests/teaparty_baseline_data_hashes.json')
        for label,current in [('roster',roster()),('groups',groups()),('places',read('data/places.json'))]:
            for key,expected in hashes[label].items():self.assertEqual(expected,digest(current[key]),(label,key))
        for rel,expected in hashes['runtime'].items():self.assertEqual(expected,hashlib.sha256((ROOT/rel).read_bytes()).hexdigest(),rel)

    def test_exactly_three_requested_new_keys_and_twenty_six_ui_members(self):
        base=set(read('tests/teaparty_baseline_data_hashes.json')['roster'])
        self.assertEqual(set(KEYS),set(registered_keys())-base)
        self.assertEqual(base|set(KEYS),{p.stem for p in (ROOT/'prompts').glob('*.json')})
        self.assertEqual(26,len(load_characters()))

    def test_canonical_full_names_and_seia_input_alias_audited(self):
        expected={'mika':'미소노 미카','seia':'유리조노 세이아','nagisa':'키리후지 나기사'}
        for k,name in expected.items():self.assertEqual(name,roster()[k]['full_name'])
        req=read(BATCH+'seia/request.json')
        self.assertEqual('유라조노 세이아',req['user_supplied_name'])
        self.assertEqual('유리조노 세이아',req['requested_name'])
        self.assertNotIn('유라조노 세이아',[r['full_name'] for r in roster().values()])

    def test_profiles_birthdays_roles_and_base_versions_not_new_variants(self):
        dates={'mika':'05-08','seia':'09-29','nagisa':'07-04'}
        for k,s in self.students.items():
            c=read(BATCH+k+'/candidate.json')
            self.assertEqual(17,s['age']);self.assertEqual(3,c['identity']['grade'])
            self.assertEqual(dates[k],s['birthday']);self.assertIn('기본',c['identity']['versions'])
            self.assertEqual('트리니티 종합학원',c['identity']['school'])
        self.assertIn('전 파테르',read(BATCH+'mika/candidate.json')['identity']['role'])
        self.assertFalse(any(k.startswith(('mika_','seia_','nagisa_')) for k in registered_keys()))

    def test_group_exact_and_no_cross_academy_false_members(self):
        self.assertEqual(set(KEYS),set(groups()['tea_party']))
        for k in KEYS:self.assertEqual(set(KEYS)-{k},set(group_peers(k)))
        for k in ('rio','noa','hina','hoshino'):self.assertFalse(set(KEYS)&set(group_peers(k)))

    def test_new_ui_entries_use_optional_asset_fallback_and_activity(self):
        for k in KEYS:
            ui=roster()[k]
            self.assertEqual('',ui['profile_img']);self.assertEqual([],ui['schedule'])
            self.assertTrue(ui['intro'].strip());self.assertEqual(self.students[k]['name'],ui['name'])

    def test_strict_schema_and_sleep_have_no_errors_or_warnings(self):
        for k,s in self.students.items():
            result=validate_persona(s,registered_keys(),read('data/places.json'),strict=True)
            self.assertTrue(result['ok'],(k,result));self.assertEqual([],result['warnings'])

    def test_six_blocks_are_distinct_within_prompt_budget_and_actually_injected(self):
        for field,title in BLOCKS:
            self.assertEqual(3,len({digest(s[field]) for s in self.students.values()}))
            for k,s in self.students.items():
                self.assertLessEqual(len(json.dumps(s[field],ensure_ascii=False,separators=(',',':'))),MAX_FIELD_CHARS)
                prompt=pl.build_system_prompt(s,MONDAY.replace(hour=18))
                self.assertIn('['+title+']',prompt);self.assertNotIn('설정이 너무 길어 생략됨',prompt)
                self.assertNotIn('https://',prompt);self.assertNotIn('student_review/',prompt)

    def test_sixteen_reconstructed_examples_per_student_not_claimed_quotes(self):
        for s in self.students.values():
            self.assertEqual(16,len(s['teacher_few_shot']))
            self.assertEqual(16,len({e['user'] for e in s['teacher_few_shot']}))
            self.assertTrue(all(e['basis']=='inferred_reconstructed_not_official_quote' for e in s['teacher_few_shot']))
        self.assertEqual(48,sum(len(s['teacher_few_shot']) for s in self.students.values()))

    def test_each_exact_input_can_select_its_authored_example(self):
        for k,s in self.students.items():
            for ex in s['teacher_few_shot']:
                chosen=select_few_shots(s,ex['user'])
                self.assertIn(ex,chosen,(k,ex['user']));self.assertLessEqual(len(chosen),MAX_EXAMPLES)

    def test_shared_comfort_praise_affection_questions_have_different_replies(self):
        for question in ('오늘 너무 힘들었어.','너 진짜 멋있었어.','나 좋아해?','오늘 네가 배려해 준 거 고마웠어.'):
            replies=[next(e['reply'] for e in s['teacher_few_shot'] if e['user']==question) for s in self.students.values()]
            self.assertEqual(3,len({tuple(r) for r in replies}),question)

    def test_korean_teacher_address_and_localization_are_explicit(self):
        for s in self.students.values():
            self.assertEqual(['선생님'],s['address_terms']['teacher'])
            self.assertEqual(s['address_terms']['teacher'],s['teacher_relationship']['address'])
            self.assertEqual('ko-KR/global',s['persona_revision']['localization'])
        self.assertIn('반말',self.students['mika']['speech_style'])
        self.assertIn('존댓말',self.students['seia']['speech_style'])
        self.assertIn('존댓말',self.students['nagisa']['speech_style'])

    def test_seia_examples_do_not_use_japanese_derived_archaic_korean_register(self):
        text=' '.join(line for e in self.students['seia']['teacher_few_shot'] for line in e['reply'])
        for wrong in ('그대','자네','일세','하게나'):self.assertNotIn(wrong,text)
        self.assertIn('seia_kr_capture',self.students['seia']['persona_revision']['source_ids'])

    def test_mika_decorative_tics_not_repeated_in_all_examples(self):
        es=self.students['mika']['teacher_few_shot']
        self.assertLessEqual(sum(any('☆' in x or '♡' in x for x in e['reply']) for e in es),3)
        for e in es:
            if e['scenario'] in ('serious','comfort','failure'):
                self.assertNotIn('☆',' '.join(e['reply']))

    def test_no_omniscience_and_no_mika_office_restoration_in_data(self):
        self.assertIn('전 파테르',self.students['mika']['persona'])
        self.assertIn('예지했다고 주장하지',self.students['seia']['persona'])
        ex=next(e for e in self.students['seia']['teacher_few_shot'] if e['scenario']=='unknown')
        self.assertIn('알 수 없습니다',' '.join(ex['reply']))
        for a in self.students['mika']['activity'].values():
            for e in a.values():self.assertNotIn('결재',e['text'])

    def test_awake_derived_and_runtime_matches_every_minute(self):
        for k,s in self.students.items():
            self.assertEqual(derive_awake(s['activity']),s['awake'])
            for d,day in enumerate(DAYS):
                rows=sorted((minute(t),e) for t,e in s['activity'][day].items());idx=0
                self.assertEqual(0,rows[0][0])
                for m in range(1440):
                    while idx+1<len(rows) and rows[idx+1][0]<=m:idx+=1
                    self.assertEqual(rows[idx][1]['tag']!='S',pl.is_awake(s,now(d,m)),(k,day,m))

    def test_sleep_busy_free_states_at_all_boundaries(self):
        for k,s in self.students.items():
            for d,day in enumerate(DAYS):
                for t,e in s['activity'][day].items():
                    self.assertEqual({'S':'sleep','W':'busy'}.get(e['tag']),pl.availability_status(s,now(d,minute(t))),(k,day,t))

    def test_seia_nap_returns_to_awake_at_exact_end(self):
        s=self.students['seia']
        for d in (2,6):
            self.assertTrue(pl.is_awake(s,now(d,839)))
            self.assertFalse(pl.is_awake(s,now(d,840)))
            self.assertFalse(pl.is_awake(s,now(d,869)))
            self.assertTrue(pl.is_awake(s,now(d,870)))

    def test_weekdays_weekends_and_personal_timelines_are_not_name_copies(self):
        profiles=[]
        for s in self.students.values():
            self.assertEqual(7,len({digest(a) for a in s['activity'].values()}))
            profiles.append(tuple(tuple((t,e['tag']) for t,e in s['activity'][day].items()) for day in DAYS))
            self.assertNotEqual(s['awake']['mon'],s['awake']['sun'])
        self.assertEqual(3,len(set(profiles)))

    def test_physical_companions_reciprocal_at_union_of_all_boundaries_and_rain(self):
        for bad_weather in (False,True):
            with patch.object(pl.weather,'is_bad_weather',return_value=bad_weather):
                for d,day in enumerate(DAYS):
                    points={0,1439}
                    for s in self.students.values():
                        for t in s['activity'][day]:
                            m=minute(t);points.add(m)
                            if m:points.add(m-1)
                    for m in sorted(points):
                        entries={k:pl.current_activity_entry(s,now(d,m))[1] for k,s in self.students.items()}
                        for k,e in entries.items():
                            for peer in e['with']:
                                self.assertIn(peer,KEYS);p=entries[peer]
                                self.assertEqual(e['place'],p['place'],(bad_weather,day,m,k,peer))
                                self.assertIn(k,p['with']);self.assertNotIn(p['tag'],('S','W'))

    def test_shared_physical_zones_never_create_unlisted_companions(self):
        for bad_weather in (False,True):
            with patch.object(pl.weather,'is_bad_weather',return_value=bad_weather):
                for d,day in enumerate(DAYS):
                    points=sorted({minute(t) for s in self.students.values() for t in s['activity'][day]})
                    for m in points:
                        entries={k:pl.current_activity_entry(s,now(d,m))[1] for k,s in self.students.items()}
                        for k,e in entries.items():
                            if not e['place'] or e['place']=='집' or e['tag']=='S':continue
                            for peer,p in entries.items():
                                if peer!=k and p['tag']!='S' and p['place']==e['place']:
                                    self.assertIn(peer,e['with'],(day,m,k,peer,bad_weather))

    def test_regular_tea_meetings_render_all_three_and_end_together(self):
        for d in (0,2,4):
            for k in KEYS:
                note=pl.build_co_present_note(k,now(d,975))
                self.assertIn('[지금 같이 있는 사람]',note)
                for peer in set(KEYS)-{k}:self.assertIn('\n  '+self.students[peer]['name']+':',note.split('[지금 따로 있는 사람]')[0])
                self.assertNotIn('[지금 같이 있는 사람]',pl.build_co_present_note(k,now(d,1025)))

    def test_tuesday_official_discussion_does_not_add_mika(self):
        time=now(1,885)
        for k in ('seia','nagisa'):
            note=pl.build_co_present_note(k,time)
            together=note.split('[지금 따로 있는 사람]')[0]
            self.assertIn('[지금 같이 있는 사람]',together)
            self.assertNotIn('\n  미카:',together)
        self.assertNotIn('[지금 같이 있는 사람]',pl.build_co_present_note('mika',time))

    def test_weekend_group_weather_fallback_moves_everyone_together(self):
        for bad,expected in ((False,'트리니티 정원'),(True,'티파티 응접실')):
            with patch.object(pl.weather,'is_bad_weather',return_value=bad):
                for k,s in self.students.items():
                    _,e=pl.current_activity_entry(s,now(5,915))
                    self.assertEqual(expected,e['place']);self.assertEqual(set(KEYS)-{k},set(e['with']))
                    self.assertIn('[지금 같이 있는 사람]',pl.build_co_present_note(k,now(5,915)))

    def test_independent_rain_fallback_has_no_stale_companions_and_no_mutation(self):
        cases=[('mika',6,930,'카페'),('seia',2,800,'트리니티 도서관 휴게실'),('nagisa',3,950,'트리니티 온실')]
        for k,d,m,target in cases:
            s=self.students[k];before=copy.deepcopy(s)
            with patch.object(pl.weather,'is_bad_weather',return_value=True):
                _,e=pl.current_activity_entry(s,now(d,m))
            self.assertEqual(target,e['place']);self.assertEqual([],e['with']);self.assertEqual(before,s)

    def test_private_home_does_not_make_students_roommates(self):
        for k in KEYS:
            note=pl.build_co_present_note(k,MONDAY.replace(hour=21,minute=30))
            self.assertNotIn('[지금 같이 있는 사람]',note)

    def test_explicit_travel_intervals_cover_existing_matrix_in_both_weathers(self):
        places=read('data/places.json');travel=read('data/travel_times.json')
        for k,s in self.students.items():
            for day,a in s['activity'].items():
                rows=sorted((minute(t),e) for t,e in a.items())
                last=None;transit=None
                for m,e in rows:
                    if e['place'] is None:
                        if transit is None:transit=m
                        self.assertEqual([],e['with']);continue
                    if last:
                        pm,pe=last
                        need=max(checker._travel_minutes(p,q,places,travel) for p in {pe['place'],pe.get('weather_fallback',{}).get('place',pe['place'])} for q in {e['place'],e.get('weather_fallback',{}).get('place',e['place'])})
                        if need:
                            self.assertIsNotNone(transit,(k,day,m))
                            self.assertGreaterEqual(m-transit,need,(k,day,m,need))
                    last=(m,e);transit=None

    def test_only_reviewed_new_zones_added_and_existing_warning_count_stays_two(self):
        before=read('tests/teaparty_baseline_data_hashes.json')['places']
        added=read(BATCH+'new_places.json')['places']
        self.assertEqual(set(added),set(read('data/places.json'))-set(before))
        self.assertEqual(12,len(added))
        warnings=checker.check();self.assertEqual(2,len(warnings),warnings)
        self.assertTrue(all('shiroko' in w or 'kuroko' in w for w in warnings))

    def test_two_annual_candidates_inactive_with_only_requested_participants(self):
        file=read('data/event_candidates/teaparty_candidates.json')
        self.assertFalse(file['active']);self.assertEqual(2,len(file['candidates']))
        active=[read(str(p.relative_to(ROOT))) for p in (ROOT/'data/events').glob('*.json')]
        self.assertEqual(4,len(active))
        for candidate in file['candidates']:
            self.assertEqual('proposal_not_active',candidate['status'])
            self.assertEqual(set(KEYS),set(candidate['participants']))
            self.assertNotIn(candidate['id'],{x['id'] for x in active})

    def test_other_group_event_does_not_override_these_students(self):
        event={'id':'fixture','name':'fixture','participants':['aru'],'trigger':{'duration_days':2},'schedules':{'aru':{'day1':{'08:00':{'text':'fixture'}}}}}
        with patch.object(el,'_events_cache',[event]),patch.object(el,'_dates_cache',{'fixture':{'2026':'2026-09-21'}}):
            for k,s in self.students.items():
                self.assertIsNone(el.activity_for(k,MONDAY.date()))
                self.assertNotEqual('fixture',pl.current_activity(s,MONDAY.replace(hour=16,minute=15))[1])

    def test_student_birthdays_and_examples_reach_existing_event_prompt(self):
        for k,s in self.students.items():
            month,day=map(int,s['birthday'].split('-'));birthday=dt.datetime(2026,month,day,18)
            self.assertTrue(pl.is_persona_birthday(s,birthday))
            self.assertFalse(pl.is_persona_birthday(s,birthday+dt.timedelta(days=1)))
            for kind in ('own_birthday','teacher_birthday'):
                note=pl.build_event_note(kind,persona=s)
                for line in s['birthday_few_shot'][kind]:self.assertIn(line,note)

    def test_manifest_candidate_hashes_and_production_exactly_match(self):
        manifest,candidates,blobs,sha=_load_manifest(ROOT/BATCH/'batch_manifest.json')
        registration=read(BATCH+'registration_result.json')
        self.assertEqual(set(KEYS),set(registration['registered']))
        self.assertEqual(0,registration['annual_events_activated'])
        self.assertEqual(sha,registration['review_sha256'])
        for c in candidates:self.assertEqual(self.students[c['student']['key']],c['student'])

    def test_sources_resolve_and_simulation_does_not_establish_canon(self):
        for k in KEYS:
            c=read(BATCH+k+'/candidate.json');ids={x['id'] for x in c['request']['sources']}
            self.assertTrue(ids)
            for e in c['evidence']:
                self.assertTrue(set(e['source_ids'])<=ids)
                if e['field'] in ('activity','awake'):self.assertEqual('simulation',e['basis'])
                if e['field'] in ('persona','speech_style'):self.assertEqual('inferred',e['basis'])
            records=c['request']['source_records']
            self.assertTrue(all(x['status']=='paraphrased_analysis_not_quote' for x in records))
            self.assertFalse(self.students[k]['persona_revision']['live_model_tested'])
            self.assertNotIn('api_key',json.dumps(c).lower())