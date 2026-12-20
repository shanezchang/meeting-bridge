"""Offscreen tests: inject mock devices, state and captions into the control window only."""

import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from duologue import main
from duologue.glossary import Glossary, Term
from duologue.glossary_dialog import GlossaryDialog
from duologue.ui import Window


DEVICES = {"meetings": [("42:111", "Meeting"), ("57:200", "Other")],
           "mics": [("mic1", "Headset"), ("mic2", "ROG Delta Origin")],
           "cables": [("line", "CABLE Input")], "cable_output": True}


@unittest.skipUnless(sys.platform == 'win32', 'Windows release self-check')
class PackageTests(unittest.TestCase):
    def test_no_key_still_checks_packaged_resources(self):
        # check_package owns its QApplication and event loop.
        program = '''
import sys
from pathlib import Path
from duologue import main
main.devices = lambda: {}
main.credential_available = lambda: False
if sys.argv[1] == "missing-icon":
    main._resource = lambda *parts: Path("absent-test-icon.png")
sys.exit(main.check_package())
'''
        for case, expected in (('complete', 0), ('missing-icon', 7)):
            with self.subTest(case=case):
                result = subprocess.run([sys.executable, '-I', '-B', '-c', program, case],
                                        env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), timeout=20)
                self.assertEqual(result.returncode, expected)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test_ui", "-platform", "offscreen"])
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")

    def setUp(self):
        self.settings_path = Path(self.enterContext(TemporaryDirectory())) / 'settings.json'
        self.enterContext(patch.object(main, 'SETTINGS_PATH', self.settings_path))
        self.enterContext(patch.object(main, 'detect_os_lang', return_value='zh'))
        self.w = Window()
        self.w.setAttribute(Qt.WA_DontShowOnScreen)
        self.w.show()
        self.addCleanup(self.w.close)
        self.starts = []
        self.w.start_requested.connect(self.starts.append)

    def test_brand_window_title(self):
        self.assertEqual(self.w.windowTitle(), "Duologue")

    def test_voice_and_engine_choices_persist_and_hide_in_subtitles_mode(self):
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        self.enterContext(patch.object(main, 'credential_available', return_value=True))
        terms = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        ctl = main.Controller(self.w, terms, self.settings_path)
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        # Advanced tuning drawer starts collapsed for a calmer idle workspace, showing a 1-line summary.
        self.assertFalse(self.w.advanced_box.isVisible())
        self.assertIn('自动复刻本人声线', self.w.tuning_summary.text())
        self.w.more_btn.click()
        self.assertTrue(self.w.voice.isVisible())
        self.assertTrue(self.w.engine.isVisible())
        self.assertEqual(self.w.voice.currentData(), 'auto')
        self.assertEqual(self.w.engine.currentData(), 'fast')
        self.w.voice.setCurrentIndex(self.w.voice.findData('Kore'))
        self.w.engine.setCurrentIndex(self.w.engine.findData('smart'))
        self.assertEqual(self.w.selection()['voice'], 'Kore')
        self.assertEqual(self.w.selection()['engine'], 'smart')
        self.w.subtitles.click()
        self.assertFalse(self.w.voice.isVisible())
        self.w.duplex.click()
        self.assertTrue(self.w.voice.isVisible())
        # Instant bilingual toggle switches UI to English and persists across reload.
        self.w.lang_btn.click()
        self.assertEqual(self.w.lang, 'en')
        self.assertEqual(self.w.duplex.text(), 'Two-way')
        self.assertEqual(self.w.primary.text(), 'Start Two-way')
        # Reload in a fresh window and verify saved settings restore.
        w2 = Window()
        w2.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(w2.close)
        ctl2 = main.Controller(w2, terms, self.settings_path)
        self.addCleanup(ctl2.shutdown)
        self.assertEqual(w2.voice.currentData(), 'Kore')
        self.assertEqual(w2.engine.currentData(), 'smart')
        self.assertEqual(w2.lang, 'en')

    def test_english_os_locale_auto_selects_english_ui(self):
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        self.enterContext(patch.object(main, 'credential_available', return_value=True))
        self.enterContext(patch.object(main, 'detect_os_lang', return_value='en'))
        terms = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        ctl = main.Controller(self.w, terms, self.settings_path)
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        self.assertEqual(self.w.lang, 'en')
        self.assertIn('Auto Clone My Voice', self.w.tuning_summary.text())
        self.assertEqual(self.w.duplex.text(), 'Two-way')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows Credential Manager only')
    def test_first_key_is_private_and_refreshes_devices(self):
        w = self.w
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        ready = self.enterContext(patch.object(main, 'credential_available', return_value=False))
        dialog = self.enterContext(patch.object(main, 'QInputDialog')).return_value
        write = self.enterContext(patch.object(main, 'set_windows_key'))
        path = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        ctl = main.Controller(w, path)
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        w.meeting.setCurrentIndex(1)
        self.assertFalse(w.primary.isEnabled())
        self.assertTrue(w.key_button.isVisible())
        self.assertIn('设置密钥', w.detail.text())
        dialog.exec.return_value = False
        w.key_button.click()
        write.assert_not_called()
        dialog.exec.return_value = True
        dialog.textValue.return_value = '  synthetic-key  '
        ready.return_value = True
        w.key_button.click()
        self.pump(lambda: ctl.scan is None)
        write.assert_called_once_with('synthetic-key')
        dialog.setTextEchoMode.assert_called_with(QLineEdit.Password)
        self.assertTrue(all(c.args == ('',) for c in dialog.setTextValue.call_args_list))
        self.assertNotIn('synthetic-key', w.detail.text())
        self.assertTrue(w.primary.isEnabled())
        w.set_state('live')
        self.assertFalse(w.key_button.isVisible())

    def test_browser_scope_is_visible_before_start_in_both_modes(self):
        w = self.w
        w.set_devices(dict(DEVICES, meetings=[('42:111', 'Chrome')]))
        w.meeting.setCurrentIndex(1)
        for mode in (w.duplex, w.subtitles):
            mode.click()
            self.assertTrue(w.guide.isVisible())
            self.assertIn('其他标签页', w.guide.text())
            self.assertIn('Gemini', w.guide.text())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows WASAPI only')
    def test_preview_requires_a_unique_confirmed_hardware_headphone(self):
        import sounddevice as sd
        self.enterContext(patch.object(main, 'headphone_names', return_value={'Headphones (USB)'}))
        apis = ['Windows WASAPI', 'MME']
        self.enterContext(patch.object(sd, 'query_hostapis', side_effect=lambda i: {'name': apis[i]}))
        stream = self.enterContext(patch.object(sd, 'RawOutputStream'))
        devices = self.enterContext(patch.object(sd, 'query_devices'))
        valid = dict(max_output_channels=2, name='Headphones (USB)', hostapi=0, index=17)
        devices.return_value = [dict(valid, name='Headphones'), dict(valid, hostapi=1)]
        with self.assertRaises(main.CallError):
            main._preview_player(threading.Event())
        devices.return_value = [valid, dict(valid, index=20)]
        with self.assertRaises(main.CallError):
            main._preview_player(threading.Event())
        stream.assert_not_called()
        devices.return_value = [dict(valid, name='CABLE Input'), valid]
        main._preview_player(threading.Event())
        self.assertEqual(stream.call_args.kwargs['device'], 17)

    def test_preflight_snapshots_selected_input_and_pauses_discovery(self):
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        self.enterContext(patch.object(main, 'credential_available', return_value=True))
        dialog = self.enterContext(patch.object(main, 'PreflightDialog'))
        ctl = main.Controller(self.w, Path(self.enterContext(TemporaryDirectory())) / 'terms.dat')
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        self.w.subtitles.click()
        self.w.meeting.setCurrentIndex(1)
        timer_states = []
        dialog.return_value.exec.side_effect = lambda: timer_states.append(ctl.timer.isActive())
        self.w.preflight.click()
        self.assertEqual(timer_states, [False])
        self.assertTrue(ctl.timer.isActive())
        self.assertEqual(dialog.call_args.args[1], dict(meeting='42:111', mic=None, cable=None,
                                                        voice='auto', engine='fast', context='',
                                                        cloned_voice_id='', cloned_voice_name='', duplex=False))
        self.assertIsNone(ctl.worker)
        dialog.return_value.shutdown.assert_called_once()

    def test_virtual_speaker_blocks_only_matching_duplex_session(self):
        w = self.w
        w.set_devices(dict(DEVICES, cable_meetings=['42:111']))
        w.meeting.setCurrentIndex(1)
        self.assertFalse(w.primary.isEnabled())
        self.assertIn('扬声器', w.detail.text())
        w.subtitles.click()
        self.assertTrue(w.primary.isEnabled())
        w.duplex.click()
        w.meeting.setCurrentIndex(2)
        self.assertTrue(w.primary.isEnabled())

    def test_overlay_and_hotkey_share_one_session_and_stop(self):
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        self.enterContext(patch.object(main, 'credential_available', return_value=True))
        hotkey = self.enterContext(patch.object(main, 'MuteHotkey')).return_value
        hotkey.register.return_value = True
        w = self.w
        ctl = main.Controller(w, Path(self.enterContext(TemporaryDirectory())) / 'terms.dat')
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        worker = Mock(cancel=threading.Event(), error='')
        ctl.worker = worker
        worker.call.duplex = True
        w.set_state('starting')
        ctl.on_status('live', '已连接')
        ctl.on_routes('已连接', '已连接', '')
        self.assertIn('不控制会议', w.footer.text())
        self.assertTrue(w.compact.isVisible())
        w.caption('them', 'First', '第一句', True)
        w.caption('them', 'Draft', '草稿', False)
        w.compact.click()
        self.addCleanup(w.restore_window)
        overlay = w.overlay
        self.assertTrue(overlay.isVisible())
        self.assertFalse(w.isVisible())
        w.caption('me', '不显示', 'Not shown', True)
        w.caption('them', 'Second', '第二句', True)
        self.assertEqual(overlay._lines, (('First', '第一句'), ('Second', '第二句')))
        ctl.toggle_mute()
        worker.call.mute.assert_called_with(True)
        self.assertTrue(w.mute.isChecked())
        overlay.mute_requested.emit()
        worker.call.mute.assert_called_with(False)
        ctl.on_status('live', '正在连接')
        ctl.on_routes('已连接', '重连中', '')
        self.assertEqual(w.status.text(), '重连中')
        self.assertIn('暂停发言', overlay._warning.text())
        ctl.on_routes('已连接', '已连接', '中断时请重说')
        self.assertIn('重说', overlay._warning.text())
        hotkey.register.assert_called_once()
        overlay.close()
        self.assertTrue(w.isVisible())
        self.assertIsNone(w.overlay)
        self.assertIn('第二句', w.transcript.toPlainText())
        w.compact.click()
        w.overlay.stop_requested.emit()
        self.assertTrue(w.isVisible())
        self.assertIsNone(w.overlay)
        self.assertEqual(w._state, 'stopping')
        worker.stop.assert_called_once()
        hotkey.unregister.assert_called_once()
        ctl.finished()
        self.assertFalse(w.notice.isVisible())
        w.set_state('starting')
        self.assertFalse(w._recent)

    def test_no_hardware(self):
        w = self.w
        self.assertFalse(w.install.isVisible())
        w.set_devices({})
        events = []
        w.refresh_requested.connect(lambda: events.append("refresh"))
        w.install_requested.connect(lambda: events.append("install"))
        w.demo_requested.connect(lambda: events.append("demo"))
        w.stop_requested.connect(lambda: events.append("stop"))
        w.primary.click()
        self.assertFalse(self.starts)
        self.assertTrue(w.install.isVisible())
        w.refresh.click()
        w.install.click()
        w.demo.click()
        self.assertIn("非实时通话", w.detail.text())
        w.caption("me", "示例", "Example", True)
        w.primary.click()
        w.primary.click()
        self.assertEqual(events, ["refresh", "install", "demo", "stop"])
        w.set_state("idle")
        self.assertIn("非实时通话", w.detail.text())
        w.pin.click()
        self.assertTrue(w.windowFlags() & Qt.WindowStaysOnTopHint)

    def test_subtitles_need_explicit_process(self):
        w = self.w
        w.subtitles.click()
        self.assertIn("自行静音", w.guide.text())
        self.assertFalse(w.install.isVisible())
        w.set_devices({"meetings": [("42:111", "Meeting")]})
        self.assertFalse(w.primary.isEnabled())
        w.meeting.setCurrentIndex(1)
        w.set_devices({"meetings": [("42:222", "Meeting")]})
        self.assertFalse(w.primary.isEnabled())
        w.meeting.setCurrentIndex(1)
        w.primary.click()
        self.assertEqual(self.starts, [{"mic": None, "meeting": "42:222", "cable": None,
                                        "voice": "auto", "engine": "fast", "context": "",
                                        "cloned_voice_id": "", "cloned_voice_name": ""}])
        w.set_state("live")
        self.assertFalse(w.mute.isVisible())
        self.assertFalse(w.interrupt.isVisible())

    def test_duplex_and_mute(self):
        w = self.w
        mutes = []
        w.mute_requested.connect(mutes.append)
        devices = {"meetings": [(0, "Meeting")], "mics": [(1, "Other"), ("0", "ROG Delta S")]}
        w.set_devices(devices)
        w.meeting.setCurrentIndex(1)
        self.assertFalse(w.primary.isEnabled())
        w.set_devices(dict(devices, cables=[("c", "CABLE Input")]))
        self.assertFalse(w.install.isVisible())
        w.primary.click()
        self.assertEqual(self.starts, [{"mic": "0", "meeting": 0, "cable": "c",
                                        "voice": "auto", "engine": "fast", "context": "",
                                        "cloned_voice_id": "", "cloned_voice_name": ""}])
        w.set_state("live")
        self.assertTrue(w.interrupt.isVisible())
        interrupts = []
        w.interrupt_requested.connect(lambda: interrupts.append(True))
        w.interrupt.click()
        self.assertEqual(interrupts, [True])
        w.mute.click()
        self.assertEqual(mutes, [True])
        w.set_state("live", "继续接收对方字幕")
        self.assertTrue(w.mute.isChecked())
        w.mute.click()
        self.assertEqual(mutes, [True, False])
        w.set_state("error", "连接已中断")
        self.assertTrue(w.primary.isEnabled())
        self.assertEqual(w.detail.text(), "连接已中断")

    def test_refresh_keeps_exact_selection_and_stopped_transcript(self):
        w = self.w
        w.set_devices(DEVICES)
        w.meeting.setCurrentIndex(1)
        w.mic.setCurrentIndex(0)
        w.caption("them", "Sample", "样品", True)
        w.set_state("error", "已断开连接")
        changed = dict(DEVICES, meetings=[("57:200", "Other"), ("42:111", "正在播放 · Meeting")])
        w.set_devices(changed)
        self.assertEqual(w.meeting.currentData(), "42:111")
        self.assertIn("正在播放", w.meeting.currentText())
        self.assertEqual(w.mic.currentData(), "mic1")
        self.assertIn("样品", w.transcript.toPlainText())
        self.assertIn("1 条字幕", w.sample_note.text())
        self.assertEqual(w.detail.text(), "已断开连接")
        w.set_devices(dict(changed, mics=[]))
        w.set_devices(dict(changed, mics=[("mic2", "ROG Delta Origin")]))
        self.assertIsNone(w.mic.currentData())
        self.assertFalse(w.primary.isEnabled())
        w.mic.setCurrentIndex(1)
        self.assertTrue(w.primary.isEnabled())
        w.set_devices(dict(DEVICES, meetings=[("42:112", "Meeting")]))
        self.assertIsNone(w.meeting.currentData())
        self.assertIn("重新选择", w.meeting.currentText())
        self.assertFalse(self.starts)

    def test_readiness_checks_and_recovery(self):
        w = self.w
        w.set_devices(DEVICES)
        w.meeting.setCurrentIndex(1)
        cable = "BlackHole 2ch" if main.MACOS else "CABLE Output"
        for change, hint in (({"cable_output": False}, cable), ({"cable_default": True}, "默认播放"),
                             ({"cable_default_unknown": True}, "无法核实")):
            w.set_devices(dict(DEVICES, **change))
            self.assertFalse(w.primary.isEnabled())
            self.assertIn(hint, w.detail.text())
            w.subtitles.click()
            self.assertTrue(w.primary.isEnabled())
            w.duplex.click()
        w.set_devices(dict(DEVICES, credential=False))
        w.subtitles.click()
        self.assertFalse(w.primary.isEnabled())
        self.assertIn("Gemini", w.detail.text())
        w.set_devices(DEVICES)
        w.set_devices(None)
        self.assertFalse(w.primary.isEnabled())
        self.assertIn("重试", w.detail.text())
        w.set_devices(DEVICES)
        self.assertTrue(w.primary.isEnabled())
        self.assertEqual(w.meeting.currentData(), "42:111")
        self.assertIn("自动检测", w.detail.text())
        self.assertFalse(self.starts)

    def pump(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)

    def test_periodic_discovery_does_not_interrupt_picker_or_start_audio(self):
        scan = self.enterContext(patch.object(main, "devices", return_value=DEVICES))
        key = self.enterContext(patch.object(main, "credential_available", return_value=True))
        worker = self.enterContext(patch.object(main, "Worker"))
        ctl = main.Controller(self.w, Path(self.enterContext(TemporaryDirectory())) / 'terms.dat')
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        self.assertEqual(ctl.timer.interval(), 3000)
        self.assertIsNone(self.w.meeting.currentData())
        self.w.meeting.setCurrentIndex(1)
        scan.return_value = dict(DEVICES, meetings=[("57:200", "Other")])
        with patch.object(QApplication, "activePopupWidget", return_value=self.w.meeting):
            ctl.timer.timeout.emit()
            self.assertEqual(scan.call_count, 1)
        ctl.timer.setInterval(30)
        self.pump(lambda: self.w.meeting.currentData() is None)
        self.assertEqual(key.call_count, 1)
        self.assertFalse(self.w.primary.isEnabled())
        worker.assert_not_called()

    def test_late_scan_during_demo_is_discarded(self):
        release, playing = threading.Event(), threading.Event()
        def slow_scan():
            release.wait(2)
            return DEVICES

        scan = self.enterContext(patch.object(main, "devices", side_effect=slow_scan))
        self.enterContext(patch.object(main, "credential_available", return_value=True))
        self.enterContext(patch.object(main, "preview", lambda cancel, caption: playing.wait(2)))
        ctl = main.Controller(self.w, Path(self.enterContext(TemporaryDirectory())) / 'terms.dat')
        self.addCleanup(ctl.shutdown)
        self.addCleanup(playing.set)
        self.addCleanup(release.set)
        ctl.refresh()
        self.w.demo.click()
        self.assertFalse(ctl.timer.isActive())
        release.set()
        self.pump(lambda: ctl.scan is None)
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(self.w._state, "demo")
        self.assertIsNone(self.w._devices)
        playing.set()
        self.pump(lambda: ctl.worker is None and ctl.scan is None)
        self.assertTrue(ctl.timer.isActive())
        self.assertEqual(self.w.mic.currentData(), "mic2")
        self.assertIn("非实时通话", self.w.detail.text())

    def test_glossary_word_list_optional_translation_and_cancel(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        d = GlossaryDialog(self.w, Glossary(), path)
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.show()
        self.addCleanup(d.close)
        d.paste_rows('术语\t指定译法\nBlueport Labs\t星澜科技\n起订量\tMOQ\nGitHub')
        self.assertEqual(d.table.rowCount(), 3)
        self.assertEqual(d.table.columnCount(), 4)
        self.assertEqual(d.table.item(2, 1).text(), 'GitHub')
        self.assertEqual(d.table.item(2, 2).text(), '')
        d.table.item(1, 0).setCheckState(Qt.Unchecked)
        self.assertEqual(d._draft().active, (Term('星澜科技', 'Blueport Labs'), Term(en='GitHub')))
        d.search.setText('git')
        self.assertTrue(d.table.isRowHidden(1))
        d.table.selectRow(2)
        d.remove.click()
        self.assertEqual(d.table.rowCount(), 2)
        d.cancel.click()
        self.assertFalse(path.exists())

    def test_glossary_edit_save_reload_and_conflict(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        d = GlossaryDialog(self.w, Glossary(), path)
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.show()
        self.addCleanup(d.close)
        d.add.click()
        self.app.processEvents()
        editor = d.table.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        editor.setText('星澜科技')
        QTest.keyClick(editor, Qt.Key_Return)
        self.app.processEvents()
        d.table.item(0, 2).setText('Blueport Labs')
        d.paste_rows('星澜科技\tOther')
        d.save.click()
        self.assertIn('冲突', d.error.text())
        self.assertFalse(path.exists())
        d.table.item(1, 0).setCheckState(Qt.Unchecked)
        d.save.click()
        self.assertEqual(d.result(), GlossaryDialog.Accepted)
        self.assertTrue(path.exists())
        book = Glossary.load(path)
        self.assertEqual(book.active, (Term('星澜科技', 'Blueport Labs'),))
        self.assertEqual(len(book.terms), 2)
        self.enterContext(patch.object(main, 'devices', return_value=DEVICES))
        self.enterContext(patch.object(main, 'credential_available', return_value=True))
        ctl = main.Controller(self.w, path)
        self.addCleanup(ctl.shutdown)
        self.pump(lambda: ctl.scan is None)
        self.assertIn('1', self.w.glossary.text())
        self.w.meeting.setCurrentIndex(1)
        with patch.object(main, 'Worker') as worker:
            self.w.primary.click()
            self.assertFalse(self.w.glossary.isVisible())
            self.assertFalse(self.w.transcript.allow_add_term)
            self.assertEqual(worker.call_args.args[1].active, book.active)

    def test_term_from_selection_is_only_a_draft(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'terms.dat'
        d = GlossaryDialog(self.w, Glossary(), path, 'Blueport')
        self.addCleanup(d.close)
        self.assertEqual(d.table.item(0, 1).text(), 'Blueport')
        self.assertEqual(d.table.item(0, 2).text(), '')
        known = GlossaryDialog(self.w, Glossary([Term(en='Blueport')]), path, 'blueport')
        self.addCleanup(known.close)
        self.assertEqual(known.table.rowCount(), 1)
        self.assertEqual(known.table.currentRow(), 0)
        self.assertFalse(path.exists())
        self.w.set_state('live')
        self.assertFalse(self.w.transcript.allow_add_term)
        self.w.set_state('idle')
        self.assertTrue(self.w.transcript.allow_add_term)
        self.w.set_state('demo')
        self.w.set_state('idle')
        self.assertFalse(self.w.transcript.allow_add_term)

    def test_interleaved_captions(self):
        w = self.w
        w.set_state("demo")
        w.caption("them", "Draft", "草稿", False)
        w.caption("me", "临时", "Interim", False)
        w.caption("them", "<b>Hello</b>", "你好", True)
        w.caption("me", "早上好", "Morning", True)
        text = w.transcript.toPlainText()
        self.assertIn("你好\n<b>Hello</b>", text)
        self.assertNotIn("草稿", text)
        self.assertNotIn("临时", text)
        doc = w.transcript.document()
        self.assertEqual(doc.blockCount(), 2)
        w.set_state("starting")
        self.assertTrue(doc.isEmpty())
        w.caption("me", "未完成", "Pending", False)
        for i in range(doc.maximumBlockCount() + 2):
            w.caption("them", str(i), str(i), True)
        w.caption("me", "结束", "Done", True)
        self.assertIn("结束", doc.lastBlock().text())
        self.assertEqual(doc.blockCount(), doc.maximumBlockCount())

    def test_mismatch_verification_highlights_caption_and_notice(self):
        w = self.w
        w.set_state("live")
        w.caption("me", "我们的起订量是500件，不是5000件，单价12.5美元。", "Our MOQ is 5,000 units at 12.5 RMB.", True)
        text = w.transcript.toPlainText()
        self.assertIn("核对：", text)
        self.assertIn("数字", text)
        self.assertIn("币种", text)
        self.assertIn("否定", text)
        self.assertTrue(w.notice.isVisible())
        self.assertIn("请核对", w.notice.text())

    def test_context_and_cloned_voice_auto_smart_switch(self):
        from duologue.prefs import Settings
        w = self.w
        emitted = []
        w.settings_changed.connect(emitted.append)
        w.apply_settings(Settings(
            voice="auto", engine="fast", context="北美大客户报价谈判",
            cloned_voice_id="voice_my999", cloned_voice_name="我的声线",
        ))
        self.assertEqual(w.context_input.text(), "北美大客户报价谈判")
        idx = w.voice.findData("voice_my999")
        self.assertEqual(idx, 1)
        w.voice.setCurrentIndex(idx)
        self.assertEqual(w.engine.currentData(), "smart")
        self.assertTrue(emitted and emitted[-1].engine == "smart" and emitted[-1].voice == "voice_my999")
        self.assertEqual(w.selection()["context"], "北美大客户报价谈判")
        self.assertEqual(w.selection()["cloned_voice_id"], "voice_my999")


if __name__ == "__main__":
    unittest.main()
