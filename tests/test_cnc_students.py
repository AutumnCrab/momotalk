"""The five requested C&C students are complete, distinct and safe to load without photos."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import data_loader as dl, persona_loader as pl
from momotalk.gemini_client import correct_student_messages
from momotalk.register_guard import register_policy, register_violations
from momotalk.student_registry import registered_keys, groups
from momotalk.student_validation import validate_persona

ROOT=Path(__file__).resolve().parents[1]
KEYS=('neru','asuna','karin','akane','toki')


class CNCStudentsTests(unittest.TestCase):
    def test_all_five_are_registered_in_their_group_with_the_hoshino_schema(self):
        template=pl.load_persona('hoshino')
        self.assertTrue(set(KEYS)<=set(registered_keys()))
        self.assertTrue(set(KEYS)<=set(groups()['cleaning_clearing']))
        for key in KEYS:
            p=pl.load_persona(key)
            self.assertEqual(set(template),set(p),key)
            self.assertEqual('voice_reference',p['few_shot_selection'])
            self.assertEqual(12,len(p['few_shot']))
            self.assertEqual(12,len(pl.select_few_shots(p,'안녕')))
            self.assertEqual([],p['teacher_few_shot'])
            for leftover in ('아비도스','아저씨','으헤'):
                self.assertNotIn(leftover,json.dumps(p,ensure_ascii=False),key)

    def test_source_based_registers_and_private_teacher_addresses(self):
        expected={'neru':('informal','선생'),'asuna':('informal','주인님'),'karin':('informal','선생님'),
                  'akane':('polite','주인님'),'toki':('polite','선생님')}
        places=json.loads((ROOT/'data/places.json').read_text(encoding='utf-8'))
        for key,(mode,teacher) in expected.items():
            p=pl.load_persona(key)
            self.assertEqual(mode,register_policy(p)['mode'],key)
            self.assertEqual(teacher,p['address_terms']['teacher'],key)
            self.assertTrue(validate_persona(p,registered_keys(),places,strict=True)['ok'],key)
            for ex in p['few_shot']:
                self.assertFalse(register_violations(register_policy(p),ex['reply']),(key,ex['user']))

    def test_only_akane_of_the_new_students_can_use_eomeo(self):
        for key in KEYS:
            teacher=pl.load_persona(key)['address_terms']['teacher']
            raw=['어머, '+teacher+'.','어머나!']
            actual=correct_student_messages(key,raw)
            if key=='akane':self.assertEqual(raw,actual)
            else:self.assertTrue(all('어머' not in text for text in actual),key)

    def test_school_and_public_forms_remain_context_specific(self):
        asuna=pl.load_persona('asuna');akane=pl.load_persona('akane')
        self.assertNotIn('상황 한정 호칭',pl.build_address_terms_line(asuna,'안녕'))
        self.assertIn('선생님',pl.build_address_terms_line(asuna,'교복 차림으로 인사해줘'))
        self.assertIn('선생님',pl.build_address_terms_line(akane,'공적인 자리에서는 어떻게 불러?'))
        self.assertIn('토키 양',pl.build_address_terms_line(akane,'토키를 처음 만났을 때?'))
        self.assertEqual(['주인님, 안녕하세요.'],correct_student_messages('akane',['선생님, 안녕하세요.']))
        self.assertEqual(['선생님, 안녕하세요.'],correct_student_messages('akane',['선생님, 안녕하세요.'],'공적인 자리에서 인사해줘'))

    def test_weekly_schedules_use_half_hours_and_mutual_companions(self):
        profiles={key:pl.load_persona(key) for key in KEYS}
        for key,p in profiles.items():
            for day,slots in p['activity'].items():
                for clock,e in slots.items():
                    self.assertIn(clock[-2:],('00','30'),(key,day,clock))
                    for peer in e['with']:
                        self.assertIn(peer,KEYS)
                        other_slots=profiles[peer]['activity'][day]
                        other=other_slots[max(t for t in other_slots if t<=clock)]
                        self.assertEqual(e['place'],other['place'],(key,peer,day,clock))
                        self.assertIn(key,other['with'])
                        self.assertNotEqual('S',other['tag'])
                        if 'weather_fallback' in e:
                            self.assertEqual(e['weather_fallback']['place'],other['weather_fallback']['place'])
                            self.assertIn(key,other['weather_fallback']['with'])

    def test_photos_are_blank_in_data_and_resolve_to_future_canonical_files(self):
        roster=json.loads((ROOT/'data/dialogues.json').read_text(encoding='utf-8'))['characters']
        loaded={c['key']:c for c in dl.load_characters()}
        for key in KEYS:
            self.assertEqual('',roster[key]['profile_img'])
            self.assertEqual((ROOT/'assets/profiles'/f'{key}.png').resolve(),Path(loaded[key]['profile_img']).resolve())
        # A user-selected existing path still takes precedence over the fallback.
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder);(base/'data').mkdir()
            (base/'data/dialogues.json').write_text(json.dumps({'characters':{'neru':{'name':'네루','profile_img':'custom/portrait.png'}}}),encoding='utf-8')
            with patch.object(dl,'BASE_DIR',folder):
                self.assertEqual(base/'custom/portrait.png',Path(dl.load_characters()[0]['profile_img']))

    def test_cleaning_and_maintenance_do_not_silently_become_busy_slots(self):
        for key in KEYS:
            for day,slots in pl.load_persona(key)['activity'].items():
                for clock,e in slots.items():
                    if any(word in e['text'] for word in ('정리','정비','점검')):
                        self.assertNotEqual('W',e['tag'],(key,day,clock))


if __name__=='__main__':unittest.main()
