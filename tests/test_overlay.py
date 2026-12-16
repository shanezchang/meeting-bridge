"""Exercise only the floating widget, with synthetic status and caption snapshots."""

import unittest

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit

from duologue.overlay import CaptionOverlay
from duologue.ui import _DARK, _LIGHT


def button(window, text):
    return next(b for b in window.findChildren(QPushButton) if b.text() == text)


class OverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test_overlay", "-platform", "offscreen"])
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")

    def overlay(self, duplex=True, colors=_LIGHT):
        window = CaptionOverlay(colors, duplex)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.dispose, window)
        window.show()
        self.app.processEvents()
        return window

    def dispose(self, window):
        window.hide()
        window.deleteLater()
        self.app.sendPostedEvents(window, QEvent.DeferredDelete)

    def test_independent_native_resizable_window_and_pin(self):
        w = self.overlay()
        self.assertIsNone(w.parent())
        self.assertEqual(w.windowType(), Qt.Window)
        self.assertFalse(w.windowFlags() & (Qt.FramelessWindowHint | Qt.MSWindowsFixedSizeDialogHint))
        self.assertTrue(w.windowFlags() & Qt.WindowStaysOnTopHint)
        w.move(42, 55)
        w.resize(602, 270)
        self.assertEqual((w.x(), w.y(), w.width(), w.height()), (42, 55, 602, 270))
        pin = button(w, "置顶")
        for checked in (False, True):
            QTest.keyClick(pin, Qt.Key_Space)
            self.assertEqual(bool(w.windowFlags() & Qt.WindowStaysOnTopHint), checked)
            self.assertTrue(w.isVisible())

    def test_latest_three_live_updates_and_original_text_are_literal(self):
        w = self.overlay()
        view = w.findChild(QTextEdit)
        self.assertTrue(view.isReadOnly())
        self.assertTrue(view.textInteractionFlags() & Qt.TextSelectableByKeyboard)
        lines = [("Old", "更早"), ("One", "第一句"), ("Two", "第二句"), ("Draft", "未定")]
        w.set_lines(lines)
        self.assertEqual(view.toPlainText(), "第一句\n第二句\n未定")
        lines[-1] = ("<b>Three</b>", "<i>第三句</i>\n下一行")
        w.set_lines(lines)
        self.assertEqual(view.toPlainText(), "第一句\n第二句\n<i>第三句</i>\n下一行")
        original = button(w, "英文原文")
        QTest.keyClick(original, Qt.Key_Space)
        self.assertEqual(view.toPlainText(), "第一句\nOne\n第二句\nTwo\n<i>第三句</i>\n下一行\n<b>Three</b>")
        w.set_lines([("Incoming draft", "")])
        self.assertEqual(view.toPlainText(), "Incoming draft")
        original.click()
        self.assertEqual(view.toPlainText(), "")
        w.set_lines([("Incoming draft", "新译文")])
        self.assertEqual(view.toPlainText(), "新译文")
        w.set_lines([])
        self.assertTrue(view.document().isEmpty())
        self.assertEqual(view.document().availableUndoSteps(), 0)

    def test_long_lines_follow_tail_but_allow_review_during_updates(self):
        w = self.overlay(colors=_DARK)
        view = w.findChild(QTextEdit)
        scroll = view.verticalScrollBar()
        first = ("Review", "前句")
        text = "一段合成的长句" * 80 + "A" * 300 + "结束。"
        w.set_lines([first, ("Draft", text)])
        self.app.processEvents()
        self.assertGreater(scroll.maximum(), 0)
        self.assertEqual(scroll.value(), scroll.maximum())
        self.assertEqual(view.horizontalScrollBar().maximum(), 0)
        self.assertTrue(view.toPlainText().endswith(text))
        cursor = QTextCursor(view.document())
        cursor.select(QTextCursor.BlockUnderCursor)
        view.setTextCursor(cursor)
        scroll.setValue(0)
        w.set_lines([first, ("More", text * 2)])
        self.app.processEvents()
        self.assertEqual(view.textCursor().selectedText(), "前句")
        self.assertEqual(scroll.value(), 0)
        w.set_lines([first])
        w.set_lines([first, ("New", text)])
        self.app.processEvents()
        self.assertEqual(scroll.value(), scroll.maximum())

    def test_duplex_status_is_authoritative_and_independent_of_requests(self):
        w = self.overlay(colors=_DARK)
        mutes, stops = QSignalSpy(w.mute_requested), QSignalSpy(w.stop_requested)
        incoming = w.findChild(QLabel, "incoming")
        outgoing = w.findChild(QLabel, "outgoing")
        warning = w.findChild(QLabel, "warning")
        w.set_status("已连接", "重连中", False, "<b>检查译出</b>")
        self.assertIn("对方英语 → 简体中文 · 已连接", incoming.text())
        self.assertIn("本机译出：中 → 英 · 重连中 · 未静音", outgoing.text())
        self.assertTrue(all(label.textFormat() == Qt.PlainText for label in w.findChildren(QLabel)))
        self.assertEqual(warning.text(), "<b>检查译出</b>")
        self.assertTrue(warning.isVisible())
        button(w, "静音本机译出").click()
        self.assertIn("未静音", outgoing.text())
        w.set_status("重连中", "已暂停", True)
        self.assertIn("重连中", incoming.text())
        self.assertIn("已暂停 · 已静音", outgoing.text())
        self.assertFalse(warning.isVisible())
        button(w, "恢复本机译出").click()
        button(w, "停止").click()
        self.assertEqual((mutes.count(), stops.count()), (2, 1))
        self.assertEqual((mutes.at(0), stops.at(0)), ([], []))

    def test_subtitles_have_no_outgoing_controls_or_status(self):
        w = self.overlay(duplex=False)
        w.set_status("重连中", "不应显示此状态", True)
        text = " ".join(label.text() for label in w.findChildren(QLabel))
        self.assertIn("对方英语 → 简体中文 · 重连中", text)
        self.assertIn("仅字幕 · 本机不译出", text)
        self.assertNotIn("不应显示此状态", text)
        self.assertFalse(any("译出" in b.text() for b in w.findChildren(QPushButton)))
        self.assertTrue(button(w, "停止").isEnabled())

    def test_close_escape_and_return_request_restore_without_hiding_on_their_own(self):
        w = self.overlay()
        restores = QSignalSpy(w.restore_requested)
        button(w, "回主窗").click()
        QTest.keyClick(w.findChild(QTextEdit), Qt.Key_Escape)
        w.close()
        self.assertEqual(restores.count(), 3)
        self.assertEqual(restores.at(0), [])
        self.assertTrue(w.isVisible())

    def test_owner_cleanup_never_requests_restore(self):
        w = CaptionOverlay(_LIGHT, False)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        restores = QSignalSpy(w.restore_requested)
        self.dispose(w)
        self.assertEqual(restores.count(), 0)
