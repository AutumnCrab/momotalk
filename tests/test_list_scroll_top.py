"""Real Qt scroll checks, offscreen so the user's desktop is never touched."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
try:
    from PyQt5.QtWidgets import QApplication, QPushButton, QLabel
    from PyQt5.QtTest import QTest
    from momotalk.chat_window import ChatWindow, _BounceScroll
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, 'Qt widgets unavailable; run with the installed PyQt path')
class ListScrollTopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.win = ChatWindow([{'key': 'shiroko', 'name': '테스트', 'snippet': '', 'profile_img': ''}], {})
        self.page, layout = self.win._list_scaffold('메시지', '#F3F7F8')
        self.page.resize(290, 400)
        for i in range(31):
            label = QLabel(str(i))
            label.setFixedHeight(60)
            layout.addWidget(label)
        self.page.show()
        self.app.processEvents()
        self.scroll = self.page.findChild(_BounceScroll)
        self.button = self.page.findChild(QPushButton, 'list_scroll_top')
        self.bar = self.scroll.verticalScrollBar()

    def tearDown(self):
        self.page.close()
        self.win.close()
        self.page.deleteLater()
        self.win.deleteLater()
        self.app.processEvents()

    def test_threshold_animation_and_reappearance(self):
        self.assertTrue(self.button.isHidden())
        self.bar.setValue(179)
        self.assertTrue(self.button.isHidden())
        self.bar.setValue(300)
        self.assertFalse(self.button.isHidden())
        self.button.click()
        self.assertTrue(self.button.isHidden())
        QTest.qWait(90)
        self.assertGreater(self.bar.value(), 0)
        self.assertLess(self.bar.value(), 300)
        self.assertTrue(self.button.isHidden())
        QTest.qWait(330)
        self.assertEqual(self.bar.minimum(), self.bar.value())
        self.assertTrue(self.button.isHidden())
        self.bar.setValue(400)
        self.assertFalse(self.button.isHidden())
        self.page.resize(290, 700)
        self.app.processEvents()
        self.assertLessEqual(self.button.geometry().right(), self.page.width())
        self.assertLessEqual(abs(self.button.geometry().center().x() - self.page.width() / 2), 1)

    def test_both_student_list_headers_have_the_button(self):
        self.assertEqual(2, len(self.win.stack.findChildren(QPushButton, 'list_scroll_top')))
        self.assertIsNone(self.win._scroll.findChild(QPushButton, 'list_scroll_top'))


if __name__ == '__main__':
    unittest.main()
