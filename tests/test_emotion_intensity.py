"""Casual agreement can be brief without dismissing real distress."""
import copy
import datetime as dt
from pathlib import Path
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl

NOW = dt.datetime(2026, 11, 30, 20, 22, 21)


def casual_rows(text='ㅠㅠ\n그,러게말이야'):
    return [('send', '일 중이야. 오늘 잘 보냈어?', '2026-11-30T20:21:57', 'request_end'),
            ('recv', '저는 평온하게 보냈어요. 조금 여유가 있으시면 좋겠네요.', '2026-11-30T20:22:08', 'live'),
            ('send', text, '2026-11-30T20:22:16', 'request_end')]


class EmotionIntensityTests(unittest.TestCase):
    def test_reported_casual_agreement_gets_a_final_reply_instruction_for_all_students(self):
        rows = casual_rows()
        before = copy.deepcopy(rows)
        note = pl.build_emotion_intensity_note(rows)
        self.assertTrue(note)
        for p in (Path(__file__).resolve().parents[1]/'prompts').glob('*.json'):
            prompt, _ = pl.assemble(p.stem, rows, now=NOW)
            self.assertIn(note, prompt, p.stem)
            self.assertGreater(prompt.index(note), prompt.index('[현재 응답 경로 - 사실]'), p.stem)
        self.assertEqual(before, rows)

    def test_emoticons_alone_or_a_substantive_request_are_not_forced_to_be_light(self):
        for text in ('ㅠㅠ', 'ㅜㅜ', '응', '맞아', '진짜 울고 있어. 들어줄래?', '응ㅠㅠ 도와줘', '그러게. 너무 힘들어.'):
            self.assertEqual('', pl.build_emotion_intensity_note(casual_rows(text)), text)

    def test_unidentified_or_bereavement_context_is_not_assumed_to_be_casual(self):
        for text in ('말씀해주셔서 고마워요.', '할머니가 하늘나라로 가셔서 보고 싶으시겠어요.',
                     '업무보다 장례를 잘 치르는 게 우선이에요.'):
            rows = casual_rows()
            rows[1] = ('recv', text, rows[1][2], 'live')
            self.assertEqual('', pl.build_emotion_intensity_note(rows))

    def test_prior_real_distress_blocks_light_mode_even_for_simple_agreement(self):
        for text in ('진짜 눈물이 나.', '너무 힘들어서 못 견디겠어.', '많이 지쳤어. 내 얘기 좀 들어줘.',
                     '살려줘.', '사고가 났어. 도와줘.', '무서워. 와줄 수 있어?'):
            rows = casual_rows()
            rows[0] = ('send', text, rows[0][2], 'request_end')
            self.assertEqual('', pl.build_emotion_intensity_note(rows), text)

    def test_agreeing_to_a_students_distress_question_is_not_downgraded(self):
        rows = casual_rows('응ㅠㅠ')
        rows[1] = ('recv', '선생님, 지금 울고 있는 거예요?', rows[1][2], 'live')
        self.assertEqual('', pl.build_emotion_intensity_note(rows))

    def test_old_distress_is_not_assumed_to_continue_into_a_new_conversation(self):
        rows = [('send', '너무 힘들어.', '2026-11-29T19:00:00', 'request_end'),
                ('recv', '듣고 있어요.', '2026-11-29T19:00:10', 'live')] + casual_rows()
        self.assertTrue(pl.build_emotion_intensity_note(rows))

    def test_missing_or_invalid_times_and_unverifiable_distress_are_conservative(self):
        for stamp in (None, 'invalid'):
            rows = casual_rows()
            rows[-1] = ('send', 'ㅠㅠ 그러게', stamp)
            self.assertEqual('', pl.build_emotion_intensity_note(rows))
            rows = [('send', '눈물이 나.', stamp)] + casual_rows()
            self.assertEqual('', pl.build_emotion_intensity_note(rows))

    def test_later_or_mixed_timezone_context_does_not_force_light_mode(self):
        for stamp in ('2026-11-30T20:23:00', '2026-11-30T20:21:57+09:00'):
            rows = casual_rows()
            rows[0] = ('send', '진짜 눈물이 나.', stamp, 'request_end')
            self.assertEqual('', pl.build_emotion_intensity_note(rows))

    def test_student_initiated_generation_does_not_get_a_teacher_reply_intensity(self):
        prompt, _ = pl.assemble('noa', casual_rows(), now=NOW, proactive_note='[선톡 상황] 먼저 말한다.')
        self.assertNotIn('[이번 답변의 반응 강도]', prompt)

    def test_actual_model_response_keeps_light_teasing_and_removes_repeated_advice(self):
        messages = ['후후, 일이 선생님을 너무 좋아하는 모양이네요. 그래도 잠시 숨을 고르면서 하시는 건 어떨까요?',
                    '너무 무리하지 마세요, 선생님.']
        before = list(messages)
        result = pl.filter_overstated_casual_reactions(pl.load_persona('noa'), casual_rows(), messages)
        self.assertEqual(['후후, 일이 선생님을 너무 좋아하는 모양이네요.'], result)
        self.assertEqual(before, messages)

    def test_wholly_overstated_response_uses_a_brief_acknowledgement_in_the_students_register(self):
        messages = ['어머, 울고 계신 건가요?', '정말 많이 힘드셨나 봐요. 지금 일을 멈추고 쉬어가요.']
        for key, expected in [('noa', '그러게요.'), ('serika', '그러게.'), ('aris', '그렇습니다.')]:
            self.assertEqual([expected], pl.filter_overstated_casual_reactions(pl.load_persona(key), casual_rows(), messages))

    def test_genuine_distress_and_unknown_context_keep_the_original_support(self):
        messages = ['많이 힘드셨겠어요. 잠시 쉬세요. 제가 듣고 있을게요.']
        rows = casual_rows()
        rows[0] = ('send', '지금 진짜 눈물이 나.', rows[0][2], 'request_end')
        self.assertEqual(messages, pl.filter_overstated_casual_reactions(pl.load_persona('noa'), rows, messages))
        self.assertEqual(messages, pl.filter_overstated_casual_reactions(pl.load_persona('noa'), [], messages))

    def test_light_affection_quotes_and_non_directive_words_are_preserved(self):
        for messages in (['선생님이 바쁘시다니 아쉽네요. 후후.'],
                         ["'울고 계세요?'라고 하기엔 너무 호들갑이겠지요. 후후."]):
            self.assertEqual(messages, pl.filter_overstated_casual_reactions(pl.load_persona('noa'), casual_rows(), messages))


if __name__ == '__main__':
    unittest.main()
