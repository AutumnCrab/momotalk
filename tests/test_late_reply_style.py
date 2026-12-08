import datetime as dt
import unittest
import run_offline_tests
run_offline_tests.install_test_qt_stub()
from momotalk import persona_loader as pl


class LateReplyStyleTests(unittest.TestCase):
    def test_late_reply_keeps_original_contact_reason_and_register(self):
        for key in ('momoi', 'nagisa'):
            rows = [('recv', '문득 생각나서 연락했어.', '2026-11-14T14:21:10', 'proactive'),
                    ('send', '답이 늦었네. 무슨 일이야?', '2026-11-14T15:51:32')]
            prompt, contents = pl.assemble(key, rows, now=dt.datetime(2026, 11, 14, 15, 51, 37))
            self.assertTrue('[대화 재개]' in prompt)
            self.assertFalse('[방금 먼저 말 건 상황 - 사실]' in prompt)
            self.assertTrue('[발화자별 실제 내용]' in prompt)
            self.assertTrue('[이번 답변의 기본 어체]' in prompt)
            style = pl.load_persona(key)['speech_style'].split('.')[0]
            self.assertTrue(prompt.endswith('[이번 답변의 기본 어체] ' + style + '.'))
            self.assertEqual(rows[-1][1], contents[-1]['parts'][0]['text'].split('\n')[-1])


if __name__ == '__main__':
    unittest.main()
