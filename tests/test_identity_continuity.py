import copy
import datetime as dt
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl
from momotalk.gemini_client import correct_student_messages
from momotalk.persona_text_rules import normalize_persona_messages


class PersonaIdentityTests(unittest.TestCase):
    def test_reported_mika_expression_and_address_are_corrected_together(self):
        self.assertEqual(['와오~ 정말? 나기쨩이나 세이아쨩이랑 같이 얘기하자☆'],
                         correct_student_messages('mika', ['와오, 정말? 나기쨩이나 세이아랑 같이 얘기하자☆']))

    def test_stretched_forms_and_name_particles_are_grammatical_and_idempotent(self):
        p = copy.deepcopy(pl.load_persona('mika'))
        p['address_terms']['seia'] = ['세이아쨩']
        p['speech_constraints']['fixed_expressions'] = {'와오': '와오~'}
        raw = ['와오~~~☆ 세이아가 세이아를 세이아는 세이아와 세이아랑 세이아에게 세이아로 세이아도']
        expected = ['와오~~~☆ 세이아쨩이 세이아쨩을 세이아쨩은 세이아쨩과 세이아쨩이랑 세이아쨩에게 세이아쨩으로 세이아쨩도']
        self.assertEqual(expected, normalize_persona_messages(p, raw))
        self.assertEqual(expected, normalize_persona_messages(p, expected))

    def test_quotes_longer_names_and_permitted_alternative_addresses_are_preserved(self):
        p = pl.load_persona('hoshino')
        raw = ["'선생님이 세리카를 불렀어.' 히나타 이야기야. 큰 시로코쨩과 시로코쨩도 왔네."]
        self.assertEqual(raw, normalize_persona_messages(p, raw))
        self.assertEqual(['선생님, 용사!'], normalize_persona_messages(pl.load_persona('aris'), ['선생님, 용사!']))
        self.assertEqual(['나기쨩과 나기쨩이'], normalize_persona_messages(pl.load_persona('mika'), ['나기사와 나기쨩이']))
        self.assertEqual(['아야네와 아야네쨩도'], normalize_persona_messages(pl.load_persona('serika'), ['아야네와 아야네쨩도']))

    def test_configured_roster_addresses_are_enforced_for_every_student(self):
        from momotalk.student_registry import display_names
        names = display_names()
        for key in names:
            p = pl.load_persona(key)
            for target, value in p.get('address_terms', {}).items():
                aliases = value if isinstance(value, list) else [value]
                base = '선생' if target == 'teacher' else names[target]
                expected = base if base in aliases else aliases[0]
                self.assertEqual([expected], normalize_persona_messages(p, [base]), (key, target))

    def test_fixed_interjections_do_not_rewrite_quotes_or_longer_words(self):
        p = copy.deepcopy(pl.load_persona('mika'))
        p['speech_constraints']['fixed_expressions'] = {'와오': '와오~'}
        self.assertEqual(['와오~ 정말!', '와오~☆', '와오~~~☆', "'와오,'라는 표현", '와오미'],
                         normalize_persona_messages(p, ['와오,정말!', '와오~☆', '와오~~~☆', "'와오,'라는 표현", '와오미']))

    def test_first_meeting_and_maid_forms_are_not_added_to_an_ordinary_prompt(self):
        from momotalk.persona_text_rules import active_address_contexts
        h = pl.load_persona('hoshino')
        m = pl.load_persona('midori')
        self.assertEqual({}, active_address_contexts(h, '노노미는 잘 지내?'))
        self.assertEqual({}, active_address_contexts(m, '오늘 잘 지냈어?'))
        self.assertNotIn('이자요이 노노미 씨', pl.build_address_terms_line(h, '노노미는 잘 지내?'))
        self.assertNotIn('주인님', pl.build_address_terms_line(m, '오늘 잘 지냈어?'))
        self.assertIn('이자요이 노노미 씨', pl.build_address_terms_line(h, '노노미를 처음 만났을 때는?'))
        self.assertIn('주인님', pl.build_address_terms_line(m, '메이드복일 때 어떻게 불러?'))

    def test_name_discussions_and_verified_crisis_forms_are_preserved_in_their_context(self):
        p = pl.load_persona('midori')
        raw = ['케이가 아니라 키<Key>가 아닐까?', '케이란 이름이야.']
        self.assertEqual(raw, normalize_persona_messages(p, raw, '케이 이름은 어떻게 정했어?'))
        self.assertEqual(['아코쨩이 왔어.'], correct_student_messages('iori', ['아코가 왔어.']))
        self.assertEqual(['아코가 위험해.'], correct_student_messages('iori', ['아코가 위험해.'], '아코가 위험한 상황이야.'))

    def test_user_defined_business_and_shiroko_addresses_are_preserved(self):
        for key, raw in [('aru', ['무츠키 실장과 카요코 과장, 하루카 사원이야.']),
                         ('hoshino', ['큰 시로코쨩과 시로코쨩이 있네.']),
                         ('shiroko', ['살 찐 시로코와 큰 시로코야.']),
                         ('kuroko', ['작은 시로코와 약한 시로코야.'])]:
            self.assertEqual(raw, correct_student_messages(key, raw), key)

    def test_valid_titles_with_unusual_endings_are_never_duplicated(self):
        for line in ('하루카 사원이야.', '하루카 사원이니까.', '카요코 과장인가 봐.', '무츠키 실장이라고 했어.'):
            self.assertEqual([line], correct_student_messages('aru', [line]))

    def test_unfounded_glasses_hobby_is_removed_and_teasing_is_ayane_specific(self):
        p = pl.load_persona('mutsuki')
        self.assertNotIn('소재를 유독 좋아', p['persona'])
        self.assertEqual(['안경쨩'], p['address_contexts']['ayane']['teasing'])
        self.assertNotIn('안경쨩', pl.build_address_terms_line(p, '안녕 무츠키'))
        self.assertIn('안경쨩', pl.build_address_terms_line(p, '아야네를 놀릴 때?'))
        prompt, _ = pl.assemble('mutsuki', [('send','밤샘 업무 중이야.','2026-12-04T13:20:57')], now=dt.datetime(2026,12,4,13,21))
        self.assertNotIn('안경쨩', prompt)


class ReplyContinuityTests(unittest.TestCase):
    def test_student_opening_keeps_reply_direction_for_every_opening_reason(self):
        p = pl.load_persona('mika')
        for reason in ('proactive', 'proactive_debug', 'event', 'legacy_schedule'):
            rows = [('recv', '선생님, 잘 지냈어?', '2026-12-04T13:20:40', reason),
                    ('send', '오랜만이야. 잘 지내고 있지?', '2026-12-04T13:20:57', 'request_end')]
            raw = ['응, 잘 지내고 있어☆', '선생님은 어떻게 지냈어? 갑자기 연락받으니까 너무 기뻐서 어떻게 해야 할지 모르겠어!']
            self.assertEqual(['응, 잘 지내고 있어☆', '선생님은 어떻게 지냈어?'], pl.filter_reply_state_mistakes(p, rows, raw), reason)

    def test_normal_reply_changes_only_the_wrong_direction_phrase_and_preserves_quotes(self):
        rows = [('recv', '안녕!', '2026-12-04T13:20:40', 'proactive'),
                ('send', '안녕!', '2026-12-04T13:20:57')]
        self.assertEqual(['답장받으니까 반갑다!'], pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, ['갑자기 연락받으니까 반갑다!']))
        quoted = ["'갑자기 연락받으니까'라고 말했었지."]
        self.assertEqual(quoted, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, quoted))

    def test_teacher_initiated_and_genuine_emotional_reunions_are_not_clipped(self):
        raw = ['너무 기뻐서 어떻게 해야 할지 모르겠어!']
        rows = [('send', '오랜만이야. 잘 지내?', '2026-12-04T13:20:57')]
        self.assertEqual(raw, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))
        rows = [('recv', '안녕!', '2026-12-04T13:20:40', 'proactive'),
                ('send', '오랜만이야. 보고 싶어서 눈물이 나.', '2026-12-04T13:20:57')]
        self.assertEqual(raw, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))

    def test_reunion_does_not_repeat_the_already_explained_opening_reason(self):
        rows = [('recv', '선생님 생각이 나서 연락해 봤어☆', '2026-12-04T13:20:40', 'proactive'),
                ('send', '오랜만이야. 잘 지내고 있지?', '2026-12-04T13:20:57')]
        raw = ['응, 잘 지내고 있어☆', '나도 얘기하고 싶어서 연락해 본 거야. 보고 싶었어!']
        self.assertEqual(['응, 잘 지내고 있어☆', '보고 싶었어!'], pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))
        rows[-1] = ('send', '오랜만이야. 왜 연락했어?', '2026-12-04T13:20:57')
        self.assertEqual(raw, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))

    def test_explicit_teacher_initiation_claim_is_corrected_but_real_past_is_preserved(self):
        rows = [('recv', '안녕!', '2026-12-04T13:20:40', 'proactive'), ('send', '안녕!', '2026-12-04T13:20:57')]
        self.assertEqual(['선생님이 답장해 주니 반가워!'], pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, ['선생님이 먼저 연락해 주니 반가워!']))
        raw = ['예전에 선생님이 먼저 연락해 줬을 때도 기뻤어.']
        self.assertEqual(raw, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))

    def test_conditional_visit_is_not_a_promise_or_a_group_waiting_plan(self):
        p = pl.load_persona('mika')
        for teacher in ('나중에 트리니티에 갈 일이 있으면 보러 갈게!', '시간 나면 꼭 갈게.'):
            rows = [('send', teacher, '2026-12-04T13:22:20')]
            raw = correct_student_messages('mika', ['와오, 정말? 나기쨩이나 세이아랑 같이 선생님 기다리고 있을게☆',
                                                  '꼭 와야 해! 약속한 거니까, 나중에 진짜로 보러 와주기야♪'])
            self.assertEqual(['와오~ 정말?'], pl.filter_reply_state_mistakes(p, rows, raw))
        self.assertEqual(['기회 되면 만나자.'], pl.filter_reply_state_mistakes(p, rows, ['꼭 와야 해! 약속한 거니까!']))
        self.assertEqual(['기회 되면 만나자.'], pl.filter_reply_state_mistakes(p, rows, ['약속이야!']))

    def test_fixed_appointments_conditional_wishes_and_questions_are_preserved(self):
        p = pl.load_persona('mika')
        rows = [('send', '금요일 세 시에 꼭 갈게. 약속이야.', '2026-12-04T13:22:20')]
        raw = ['약속한 거니까 기대할게☆']
        self.assertEqual(raw, pl.filter_reply_state_mistakes(p, rows, raw))
        rows = [('send', '시간 나면 보러 갈게.', '2026-12-04T13:22:20')]
        raw = ['시간 되면 보러 와줘☆', '나기쨩도 불러봐도 될까?', '나기쨩이랑 같이 기다려도 돼?☆', '확정된 약속이 아니니까 부담 갖지 마.']
        self.assertEqual(raw, pl.filter_reply_state_mistakes(p, rows, raw))

    def test_explicit_agreement_of_the_named_friends_is_preserved(self):
        rows = [('send', '나기쨩과 세이아쨩이 같이 기다린대. 시간 나면 보러 갈게.', '2026-12-04T13:22:20')]
        raw = ['나기쨩이랑 세이아쨩과 같이 기다릴게☆']
        self.assertEqual(raw, pl.filter_reply_state_mistakes(pl.load_persona('mika'), rows, raw))

    def test_new_spelling_and_context_schema_reports_bad_profile_data(self):
        from momotalk.student_validation import validate_persona
        p = copy.deepcopy(pl.load_persona('mika'))
        p['speech_constraints']['fixed_expressions'] = ['와오']
        self.assertTrue(any('fixed_expressions' in s for s in validate_persona(p)['errors']))
        p = copy.deepcopy(pl.load_persona('mika'))
        p['address_contexts']['seia'] = {'unknown_mode': ['세이아 씨']}
        self.assertTrue(any('address_contexts' in s for s in validate_persona(p)['errors']))


if __name__ == '__main__':
    unittest.main()
