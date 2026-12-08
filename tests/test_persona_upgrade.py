import copy
import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from momotalk import persona_loader as pl, event_loader as el
from momotalk.paths import get_base_dir
from momotalk.persona_features import BLOCKS, select_few_shots, structured_persona_lines
from momotalk.student_registry import registered_keys, roster, group_peers
from momotalk.student_validation import validate_persona, derive_awake, DAYS
from momotalk import student_pipeline as sp

ROOT = Path(get_base_dir())
NOW = dt.datetime(2026, 9, 23, 17, 15)

def read(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def digest(value): return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

class PersonaTests(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.object(el, "_events_cache", []), patch.object(el, "_save_dates", side_effect=AssertionError("must not write dates")),
                        patch.object(pl.weather, "_cache", None)]
        for p in self.patches: p.start(); self.addCleanup(p.stop)

    def test_original_nineteen_remain_registered(self):
        self.assertTrue(set(read(ROOT/"tests/legacy_field_hashes.json")).issubset(registered_keys()))
        self.assertEqual(19, len(read(ROOT/"tests/legacy_field_hashes.json")))
        self.assertEqual(set(registered_keys()), {p.stem for p in (ROOT/"prompts").glob("*.json")})

    def test_every_original_field_preserved(self):
        for key, fields in read(ROOT/"tests/legacy_field_hashes.json").items():
            data = pl.load_persona(key)
            for field, original in fields.items():
                with self.subTest(key=key, field=field): self.assertEqual(original, digest(data[field]))

    def test_all_new_profiles_validate(self):
        places = read(ROOT/"data/places.json")
        for key in registered_keys():
            with self.subTest(key=key):
                result = validate_persona(pl.load_persona(key), registered_keys(), places)
                self.assertTrue(result["ok"], result["errors"])

    def test_all_new_blocks_reach_real_system_prompt(self):
        for key in registered_keys():
            with self.subTest(key=key):
                prompt = pl.build_system_prompt(pl.load_persona(key), NOW)
                for field, title in BLOCKS: self.assertIn("["+title+"]", prompt)
                self.assertNotIn("설정이 너무 길어 생략됨", prompt)
                self.assertNotIn("existing_project_persona_and_examples", prompt)

    def test_distinct_teacher_and_constraints(self):
        values = [pl.load_persona(k) for k in read(ROOT/"tests/legacy_field_hashes.json")]
        for field in ("teacher_relationship", "speech_constraints", "teacher_few_shot"):
            self.assertEqual(19, len({digest(v[field]) for v in values}))
        self.assertEqual(152, sum(len(v["teacher_few_shot"]) for v in values))

    def test_example_selection_context_and_budget(self):
        for key in registered_keys():
            data = pl.load_persona(key)
            for ex in data["teacher_few_shot"]:
                with self.subTest(key=key, scenario=ex["scenario"]):
                    selected = select_few_shots(data, ex["user"])
                    self.assertIn(ex, selected)
                    self.assertLessEqual(len(selected), 5)
                    self.assertLessEqual(sum(len(x["user"])+sum(map(len,x["reply"])) for x in selected), 1800)
                    self.assertEqual(selected, select_few_shots(data, ex["user"]))

    def test_legacy_profile_without_new_fields_works(self):
        data = pl.load_persona("hoshino")
        for field,_ in BLOCKS: data.pop(field, None)
        data.pop("teacher_few_shot", None)
        prompt = pl.build_system_prompt(data, NOW)
        self.assertIn(data["persona"], prompt)
        self.assertIn("[대화 예시]", prompt)

    def test_malformed_optional_fields_do_not_crash(self):
        data = {"speech_patterns": [], "teacher_relationship": None, "few_shot": [None, {"user":"x", "reply":None}], "teacher_few_shot":"bad"}
        self.assertEqual([], structured_persona_lines(data))
        self.assertEqual([], select_few_shots(data))

    def test_persona_key_traversal_rejected(self):
        self.assertIsNone(pl.load_persona("../config"))
        self.assertIsNone(pl.load_persona("/config"))

    def test_hina_address_preserved(self):
        data = pl.load_persona("hina")
        self.assertEqual(data["address_terms"]["teacher"], data["teacher_relationship"]["address"])
        for ex in data["teacher_few_shot"]:
            self.assertNotIn("너", " ".join(ex["reply"]))

    def test_haruka_no_exclamation_examples(self):
        for ex in pl.load_persona("haruka")["teacher_few_shot"]: self.assertNotIn("!", "".join(ex["reply"]))

    def test_prompt_example_facts_guard_and_context(self):
        data = pl.load_persona("momoi"); ex = next(x for x in data["teacher_few_shot"] if x["scenario"] == "comfort")
        prompt, history = pl.assemble("momoi", [["send", ex["user"], NOW.isoformat()]], NOW)
        self.assertIn(ex["reply"][0], prompt)
        self.assertIn("공식 대사 인용이나 현재 사실이 아니다", prompt)
        self.assertIn("[지금 하는 일]", prompt)
        self.assertEqual(ex["user"], history[-1]["parts"][0]["text"])

    def test_history_filters_ui_errors_and_merges_messages(self):
        rows = [["send","안녕",NOW.isoformat()], ["send","뭐 해?",NOW.isoformat()],
                ["recv","오류",NOW.isoformat(),"live_error"], ["recv","응",NOW.isoformat()], ["recv","응",NOW.isoformat()]]
        h=pl.build_history(rows)
        self.assertEqual(2, len(h)); self.assertIn("안녕\n뭐 해?", h[0]["parts"][0]["text"])
        self.assertNotIn("오류", str(h))

    def test_proactive_continuity_and_empty_history(self):
        rows=[["recv","시간 괜찮아?",NOW.isoformat(),"proactive"],["send","무슨 일이야?",NOW.isoformat()]]
        prompt, h=pl.assemble("shiroko", rows, NOW)
        self.assertIn("[방금 먼저 말 건 상황 - 사실]", prompt)
        _, h=pl.assemble("shiroko", [], NOW, proactive_note="검토용 선톡")
        self.assertEqual("user", h[0]["role"])

    def test_birthday_examples_remain_used(self):
        for key in registered_keys():
            data=pl.load_persona(key)
            note=pl.build_event_note("teacher_birthday", persona=data)
            self.assertIsInstance(note, str)
            self.assertTrue(data.get("birthday_few_shot"))

    def test_weather_fallback_drops_stale_companions(self):
        entry={"text":"밖", "place":"야외", "with":["shiroko"], "tag":"W", "weather_fallback":{"text":"쉼", "place":"집", "tag":None}}
        before=copy.deepcopy(entry)
        with patch.object(pl.weather,"is_bad_weather",return_value=True): changed=pl._apply_weather_fallback(entry)
        self.assertEqual([],changed["with"]);self.assertEqual(before,entry)
        entry["weather_fallback"]["with"]=["ayane"]
        with patch.object(pl.weather,"is_bad_weather",return_value=True):self.assertEqual(["ayane"],pl._apply_weather_fallback(entry)["with"])

    def test_group_boundaries_preserved(self):
        self.assertIn("kei",group_peers("momoi"))
        self.assertNotIn("hina",group_peers("momoi"))
        self.assertEqual(5,len(group_peers("shiroko")))

class EventTests(unittest.TestCase):
    def setUp(self):
        self.day=dt.date(2026,9,23)
        self.events=[{"id":"a","name":"A","participants":["aru"],"trigger":{"duration_days":2},"schedules":{"aru":{"day1":{"08:00":{"text":"A"}}}},"awake_override":{"aru":{"day1":["07:00-23:00"]}},"event_message_window":[["08:00","09:00"]]},
                     {"id":"b","name":"B","participants":["hoshino"],"trigger":{"duration_days":2},"schedules":{"hoshino":{"day1":{"08:00":{"text":"B"}}}},"awake_override":{"hoshino":{"day1":["08:00-23:00"]}},"event_message_window":[["09:00","10:00"]]}]
        for p in [patch.object(el,"_events_cache",self.events),patch.object(el,"_dates_cache",{"a":{"2026":"2026-09-23"},"b":{"2026":"2026-09-23"}}),patch.object(el,"_save_dates",side_effect=AssertionError("no date writes"))]:p.start();self.addCleanup(p.stop)

    def test_overlapping_groups_receive_their_own_event(self):
        self.assertEqual("A",el.activity_for("aru",self.day)["08:00"]["text"])
        self.assertEqual("B",el.activity_for("hoshino",self.day)["08:00"]["text"])
        self.assertEqual(["08:00-23:00"],el.awake_for("hoshino",self.day))
        self.assertIn("B",el.event_note_for("hoshino",self.day))

    def test_nonparticipant_no_override_or_window(self):
        for f in (el.activity_for,el.awake_for):self.assertIsNone(f("hina",self.day))
        self.assertIsNone(el.message_window_for(self.day,char_key="hina"))
        self.assertEqual("",el.event_note_for("hina",self.day))

    def test_message_window_scoped_and_legacy_call_compatible(self):
        self.assertEqual([(540,600)],el.message_window_for(self.day,char_key="hoshino"))
        self.assertEqual([(480,540)],el.message_window_for(self.day))

    def test_event_windows_do_not_send_while_busy_or_asleep(self):
        p=pl.load_persona("hoshino")
        with patch.object(pl,"availability_status",side_effect=lambda persona, now:"busy" if now.minute<30 else None):
            mask=pl._event_allowed_minutes(p,self.day)
        self.assertFalse(mask[540]);self.assertTrue(mask[570]);self.assertFalse(mask[600])

    def test_end_of_event_returns_regular_schedule(self):
        self.assertIsNone(el.activity_for("hoshino",self.day+dt.timedelta(days=2)))

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"project";(self.root/"data").mkdir(parents=True);(self.root/"prompts").mkdir()
        for rel in ("data/dialogues.json","data/places.json","data/student_groups.json"):
            (self.root/rel).write_bytes((ROOT/rel).read_bytes())
        self.out=Path(self.tmp.name)/"review"
        self.source=Path(self.tmp.name)/"source.md"
        self.source.write_text("# 선생과 모모톡\n_unit_test_: 선생님, 안녕하세요.\n선생: 반가워.\n# 스킬\n공격력 9000\n# 성격\n차분하게 판단한다.\n",encoding="utf-8")

    def make_candidate(self):
        request=sp.prepare("_unit_test_","test_student",self.out,self.root,self.source)
        student=copy.deepcopy(pl.load_persona("chinatsu"));student.update(key="test_student",name="_unit_test_")
        student["activity"]={day:{"00:00":{"text":"fixture sleep", "place":"집", "with":[], "tag":"S"},
            "07:00":{"text":"fixture morning", "place":"집", "with":[], "tag":None},
            "12:00":{"text":"fixture activity "+str(i % 3), "place":"집", "with":[], "tag":None},
            "22:00":{"text":"fixture sleep", "place":"집", "with":[], "tag":"S"}} for i,day in enumerate(DAYS)}
        student["awake"]=derive_awake(student["activity"])
        draft={"student":student,"ui":{"name":"_unit_test_","full_name":"_unit_test_","profile_img":"","intro":"test only","schedule":[]},"group":"prefect_team", "identity":{"original_name":"TEST", "school":"TEST", "club":"TEST", "role":"TEST"}, "evidence":[{"field":f,"basis":"simulation" if f=="activity" else "inferred","source_ids":["provided_1"],"summary":"unit fixture, not a real character"} for f in ("persona","speech_style","teacher_relationship","activity")],"annual_event_candidates":[]}
        path=Path(self.tmp.name)/"draft.json";sp._dump(path,draft)
        return sp.build_candidate(self.out/"request.json",path,self.root)

    def test_prepare_requires_explicit_name(self):
        with self.assertRaises(sp.PipelineError):sp.prepare("","test_student",self.out,self.root)
        self.assertFalse(self.out.exists())

    def test_prepare_existing_student_rejected(self):
        with self.assertRaises(sp.PipelineError):sp.prepare("호시노","hoshino",self.out,self.root)

    def test_prepare_never_registers(self):
        before=(self.root/"data/dialogues.json").read_bytes()
        value=sp.prepare("_unit_test_","test_student",self.out,self.root,self.source)
        self.assertEqual(before,(self.root/"data/dialogues.json").read_bytes())
        self.assertEqual([],list((self.root/"prompts").iterdir()))
        self.assertEqual("needs_source_review",value["status"])

    def test_source_filter_preserves_context_not_other_voice(self):
        d=sp.clean_source(self.source.read_text(encoding="utf-8"),"_unit_test_")
        speech=[r for r in d["records"] if r["kind"]=="teacher_dialogue"]
        self.assertEqual(1,len(speech));self.assertEqual("_unit_test_",speech[0]["speaker"])
        self.assertNotIn("공격력",str(d["records"]));self.assertIn("차분하게",str(d["records"]))

    def test_source_label_is_not_dialogue(self):
        d=sp.clean_source("메모리얼 로비 4\n일반 문장\n선택 A: 가자\n", "_unit_test_")
        self.assertEqual("unclassified",d["records"][0]["kind"])
        self.assertEqual("메모리얼 로비 4",d["records"][0]["context"])
        self.assertNotEqual("teacher_dialogue",d["records"][1]["kind"])

    def test_name_only_creates_research_request_not_persona(self):
        d=sp.prepare("_unit_test_","test_student",self.out,self.root)
        self.assertEqual("needs_research",d["status"]);self.assertNotIn("student",d)
        self.assertFalse((self.out/"candidate.json").exists())

    def test_production_directory_and_bad_keys_rejected(self):
        for key in ("../evil", "ABS", "한글"):
            with self.assertRaises(sp.PipelineError):sp.prepare("_unit_test_",key,self.out,self.root)
        with self.assertRaises(sp.PipelineError):sp.prepare("_unit_test_","test_student",self.root/"prompts",self.root)

    def test_url_access_is_restricted(self):
        for url in ("http://namu.wiki/a","https://localhost/a","https://127.0.0.1/a","https://namu.wiki.evil.com/a","https://x@namu.wiki/a"):
            with self.assertRaises(sp.PipelineError):sp.validate_url(url)
        self.assertEqual("https://namu.wiki/w/test",sp.validate_url("https://namu.wiki/w/test"))

    def test_api_not_called_without_explicit_permission(self):
        with self.assertRaises(sp.PipelineError):sp._client("test-model",False)

    def test_awake_derived_consistently_including_naps(self):
        activity={day:{"00:00":{"text":"sleep","tag":"S"},"07:00":{"text":"awake","tag":None},"13:00":{"text":"nap","tag":"S"},"14:00":{"text":"awake","tag":None},"22:00":{"text":"sleep","tag":"S"}} for day in DAYS}
        awake=derive_awake(activity)
        self.assertEqual(["07:00-13:00","14:00-22:00"],awake["mon"])

    def test_build_produces_reviewable_candidate_not_registration(self):
        result=self.make_candidate()
        self.assertTrue(result["validation"]["ok"],result["validation"]["errors"])
        self.assertEqual(len(roster(ROOT)),len(roster(self.root)))
        self.assertTrue((self.out/"REVIEW.md").exists())

    def test_register_requires_exact_name_and_review_hash(self):
        r=self.make_candidate()
        with self.assertRaises(sp.PipelineError):sp.register(r["candidate"],self.root,"wrong",r["sha256"])
        with self.assertRaises(sp.PipelineError):sp.register(r["candidate"],self.root,"_unit_test_","bad")
        self.assertEqual(len(roster(ROOT)),len(roster(self.root)))

    def test_changed_candidate_invalidates_approval(self):
        r=self.make_candidate();path=Path(r["candidate"]);path.write_bytes(path.read_bytes()+b"\n")
        with self.assertRaises(sp.PipelineError):sp.register(path,self.root,"_unit_test_",r["sha256"])

    def test_approved_registration_only_in_temporary_project(self):
        r=self.make_candidate(); result=sp.register(r["candidate"],self.root,"_unit_test_",r["sha256"])
        self.assertEqual("test_student",result["registered"]);self.assertEqual(len(roster(ROOT))+1,len(roster(self.root)))
        self.assertIn("test_student",group_peers("hina",self.root))
        self.assertEqual(0,result["annual_events_activated"])
        self.assertTrue((Path(result["backup"])/"journal.json").exists())
        self.assertNotIn("test_student",roster(ROOT))

    def test_register_rollback_on_partial_io_failure(self):
        r=self.make_candidate(); before=(self.root/"data/dialogues.json").read_bytes();original=sp._atomic_bytes;calls=[]
        def fail_once(path,data):
            calls.append(str(path))
            if len(calls)==2: raise OSError("simulated disk failure")
            return original(path,data)
        with patch.object(sp,"_atomic_bytes",side_effect=fail_once):
            with self.assertRaises(OSError):sp.register(r["candidate"],self.root,"_unit_test_",r["sha256"])
        self.assertEqual(before,(self.root/"data/dialogues.json").read_bytes())
        self.assertFalse((self.root/"prompts/test_student.json").exists())
        self.assertFalse((self.root/".student-registration.lock").exists())

    def test_unknown_source_or_simulation_as_canon_rejected(self):
        r=self.make_candidate();c=read(r["candidate"])
        c["evidence"]=[{"field":"activity","basis":"canon","source_ids":["missing"]}]
        self.assertFalse(sp.validate_candidate(c,self.root)["ok"])

    def test_strict_schedule_rejects_no_sleep(self):
        r=self.make_candidate();c=read(r["candidate"])
        c["student"]["awake"]={d:["00:00-24:00"] for d in DAYS}
        self.assertFalse(sp.validate_candidate(c,self.root)["ok"])

    def test_registry_does_not_auto_discover_orphan_files(self):
        (self.root/"prompts/unapproved.json").write_text("{}")
        self.assertEqual(len(registered_keys(ROOT)),len(registered_keys(self.root)))

class ExtraRegressionTests(unittest.TestCase):
    def test_latest_teacher_input_ignores_previous_turn(self):
        from momotalk.persona_features import latest_teacher_input
        self.assertEqual("이번 질문\n추가 질문", latest_teacher_input([["send","이전 질문"],["recv","이전 답"],["send","이번 질문"],["send","추가 질문"]]))
        self.assertEqual("", latest_teacher_input([["send","이전 질문"],["recv","이전 답"]]))

    def test_plain_text_excluded_sections_end_at_known_heading(self):
        cleaned=sp.clean_source("스킬\n공격력 999\n성능\n메타 평가\n성격\n책임감 있다", "TEST")
        self.assertNotIn("999",str(cleaned["records"]))
        self.assertIn("책임감",str(cleaned["records"]))

    def test_equal_awake_endpoints_are_not_all_day(self):
        from momotalk.student_validation import _awake_minutes
        awake={day:["00:00-00:00"] for day in DAYS}
        self.assertFalse(any(_awake_minutes(awake,0)))

    def test_sleep_text_marker_fallback_matches_runtime(self):
        from momotalk.student_validation import _tag
        self.assertEqual("S",_tag({"text":"취침 (S)","tag":None}))

    def test_normal_anniversary_windows_exclude_busy_and_sleep(self):
        persona={"key":"test_student","awake":{day:["07:00-22:00"] for day in DAYS},"activity":{day:{"07:00":{"text":"업무", "tag":"W"},"10:00":{"text":"낮잠", "tag":"S"},"12:00":{"text":"휴식","tag":None}} for day in DAYS}}
        with patch.object(el,"_events_cache",[]):
            mask=pl._event_allowed_minutes(persona,NOW.date())
        self.assertFalse(mask[8*60]);self.assertFalse(mask[11*60]);self.assertTrue(mask[13*60]);self.assertFalse(mask[22*60])
