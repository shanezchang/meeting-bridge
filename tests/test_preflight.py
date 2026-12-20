"""Offscreen, synthetic inputs only. No main controller, devices, key store or service."""
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from duologue import preflight, ui
from duologue.live import CallError


OPTIONS = dict(duplex=True, mic='headset', meeting='23:42', cable='line')
DEVICES = dict(mics=[('headset', 'USB Mic')], meetings=[('23:42', '正在播放 · Meeting · PID 23')],
               cables=[('line', 'CABLE Input')], cable_output=True, cable_default=False,
               cable_default_unknown=False, credential=True, playing_meetings={'23:42'}, cable_meetings=set())
SILENCE = bytes(2400)
SIGNAL = b'\x00\xc0' * 1200  # -16384 (about -6 dBFS), signed LE


class PreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test_preflight', '-platform', 'offscreen'])
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')

    def setUp(self):
        self.enterContext(patch.object(preflight, 'MACOS', False))
        self.parent = ui.Window()
        self.parent.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.parent.close)
        self.probe, self.audition = Mock(), Mock()

    def dialog(self, options=OPTIONS, devices=DEVICES, *, show=True):
        dialog = preflight.PreflightDialog(self.parent, options, devices, self.probe, self.audition)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(dialog.shutdown)
        if show:
            dialog.show()
            self.app.processEvents()
        return dialog

    def pump(self, condition):
        limit = time.monotonic() + 3
        while not condition():
            self.app.processEvents()
            self.assertLess(time.monotonic(), limit)
            time.sleep(.002)

    @staticmethod
    def text(dialog):
        return '\n'.join(label.text() for label in dialog.findChildren(QLabel) if label.isVisible())

    @staticmethod
    def confirm(dialog):
        box = dialog.confirmation
        button = next(b for b in box.buttons() if box.buttonRole(b) == QMessageBox.AcceptRole)
        button.click()

    def test_snapshot_is_passive_plain_and_does_not_stretch_the_window(self):
        for colors in (ui._DARK, ui._LIGHT):
            self.parent.colors = colors
            self.parent.setStyleSheet(ui._STYLE % dict(colors, fonts=', '.join(ui._FONTS)))
            d = self.dialog(devices=dict(DEVICES, mics=[('headset', '<b>USB Mic</b>' + 'x' * 1000)]))
            text = self.text(d)
            for phrase in ('双向同传', 'Meeting · PID 23', '检测到播放活动', '未发现向虚拟线播放',
                           '<b>USB Mic</b>', 'CABLE Input', 'CABLE Output', '本人确认', '未联网验证',
                           '不保存、不外发', '正式会议', '未经允许'):
                self.assertIn(phrase, text)
            self.assertNotIn('x' * 100, text)
            self.assertLessEqual(d.width(), 560)
            self.assertLessEqual(d.height(), 620)
            self.assertEqual(d.palette().window().color().name(), colors['canvas'].lower())
            self.assertTrue(all(label.textFormat() == Qt.PlainText for label in d.findChildren(QLabel)))
            self.assertTrue(all(bar.value() == bar.minimum() for bar, _ in d._meters.values()))
            QTest.keyClick(d, Qt.Key_Return)
            self.assertFalse(d.stop.isEnabled())
            d.close()
        self.probe.assert_not_called()
        self.audition.assert_not_called()

    def test_explicit_model_check_never_selects_audio_or_runs_audition(self):
        check = self.enterContext(patch.object(preflight, 'check_connection'))
        d = self.dialog(dict(OPTIONS, duplex=False))
        check.assert_not_called()
        d.verify.click()
        self.pump(lambda: d.worker is None)
        check.assert_awaited_once()
        self.assertIn('连接成功', d.status.text())
        self.assertNotIn('未联网验证', self.text(d))
        self.probe.assert_not_called()
        self.audition.assert_not_called()
        self.assertFalse(self.dialog(devices=dict(DEVICES, credential=False)).verify.isEnabled())

    def test_routing_is_by_token_and_unknown_is_not_safe(self):
        uncertain = dict(DEVICES, cable_output=False, cable_default_unknown=True)
        del uncertain['playing_meetings'], uncertain['cable_meetings']
        text = self.text(self.dialog(devices=uncertain))
        for phrase in ('播放状态未知', '无法核实是否向虚拟线播放', '无法核实，请确认系统', '未检测到 CABLE Output'):
            self.assertIn(phrase, text)
        self.assertNotIn('正在播放', text)
        other = dict(DEVICES, playing_meetings={'23:18'}, cable_meetings={'23:18'})
        self.assertIn('暂未检测到播放', self.text(self.dialog(devices=other)))
        conflict = dict(DEVICES, cable_default=True, cable_meetings={'23:42'})
        d = self.dialog(devices=conflict)
        d.resize(d.minimumSize())
        self.app.processEvents()
        for warning in d.findChildren(QLabel, 'warning'):
            self.assertGreaterEqual(warning.height(), warning.heightForWidth(warning.width()))
        text = self.text(d)
        self.assertIn('检测到应用向虚拟线播放', text)
        self.assertIn('虚拟线是默认播放设备', text)
        self.assertIn('需本人确认', text)
        self.probe.assert_not_called()

    def test_unverified_sources_cannot_fall_back_to_another_device(self):
        for devices in (None, dict(DEVICES, mics=[('other', 'USB Mic')], meetings=[('23:41', 'Meeting')])):
            d = self.dialog(devices=devices)
            self.assertFalse(d.probe.isEnabled())
            self.assertFalse(d.listen.isEnabled())
        for changes in (dict(mic=None), dict(mic='line'), dict(duplex=False)):
            d = self.dialog(options=dict(OPTIONS, **changes))
            self.assertFalse(d.listen.isEnabled())
            d.listen.click()
            self.assertIsNone(d.confirmation)
        for value in (False, None):
            d = self.dialog(devices=dict(DEVICES, credential=value))
            self.assertFalse(d.listen.isEnabled())
            self.assertTrue(d.probe.isEnabled())
        self.audition.assert_not_called()

    def test_subtitles_only_passes_explicit_app_even_with_hidden_mic_selection(self):
        self.probe.side_effect = lambda mic, app, local, remote, cancelled: remote(SILENCE)
        d = self.dialog(options=dict(OPTIONS, duplex=False))
        self.assertIn('只看字幕无需麦克风或虚拟线', self.text(d))
        self.assertNotIn('USB Mic', self.text(d))
        self.assertNotIn('CABLE Output', self.text(d))
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertEqual(self.probe.call_args.args[:2], (None, '23:42'))
        self.assertIn('未检测到明显声音', self.text(d))
        self.assertNotIn('断线', self.text(d))
        self.audition.assert_not_called()

    def test_mac_permission_delay_excluded_and_first_silent_block_starts_five_seconds(self):
        preflight.MACOS = True
        clock = self.enterContext(patch.object(preflight, 'monotonic', return_value=0))
        observed = []

        def probe(mic, app, local, remote, cancelled):
            clock.return_value = 75
            observed.extend([threading.get_ident(), cancelled()])
            local(SILENCE)
            clock.return_value = 79.99
            observed.append(cancelled())
            remote(SIGNAL)
            remote(SILENCE)
            clock.return_value = 80
            observed.append(cancelled())
            local(SIGNAL)  # Rejected after the deadline.

        self.probe.side_effect = probe
        d = self.dialog(devices=dict(DEVICES, cables=[('line', 'BlackHole 2ch')], cable_meetings={'23:42'}))
        for phrase in ('BlackHole 2ch', '本人核实', '屏幕与系统音频录制', '等待授权不计时', '停止'):
            self.assertIn(phrase, self.text(d))
        self.assertNotIn('检测到应用向虚拟线播放', self.text(d))
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertEqual(self.probe.call_args.args[:2], ('headset', '23:42'))
        self.assertNotEqual(observed[0], threading.get_ident())
        self.assertEqual(observed[1:], [False, False, True])
        self.assertEqual(d._meters['mic'][0].value(), -60)
        self.assertEqual(d._meters['meeting'][0].value(), -6)
        self.assertIn('有声', self.text(d))
        self.assertIn('未检测到明显声音', self.text(d))
        self.audition.assert_not_called()

    def test_mac_no_frames_after_permission_clears_old_readings_without_diagnosing_failure(self):
        preflight.MACOS = True
        d = self.dialog(dict(OPTIONS, duplex=False))
        self.assertNotIn('麦克风权限', self.text(d))
        self.probe.side_effect = lambda mic, app, local, remote, cancelled: remote(SIGNAL)
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertIn('有声', self.text(d))
        self.probe.side_effect = None
        self.probe.return_value = None  # ScreenCaptureKit sent no packets after authorization.
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertIn('未收到音频数据', self.text(d))
        self.assertEqual(d._meters['meeting'][0].value(), -60)
        for phrase in ('断开', '断线', '有声', '失败'):
            self.assertNotIn(phrase, self.text(d))

    def test_mic_only_without_credentials_cable_or_frames(self):
        clock = self.enterContext(patch.object(preflight, 'monotonic', return_value=0))
        observed = []

        def probe(mic, app, local, remote, cancelled):
            clock.return_value = 8
            observed.append(cancelled())

        self.probe.side_effect = probe
        d = self.dialog(dict(OPTIONS, meeting=None, cable=None, mic=0), dict(mics=[(0, 'Mic')]))
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertEqual(self.probe.call_args.args[:2], (0, None))
        self.assertEqual(observed, [True])
        self.assertIn('未收到音频数据', self.text(d))
        self.assertNotIn('断开', self.text(d))

    def test_audition_requires_new_consent_each_time_and_runs_on_worker(self):
        release = threading.Event()
        seen = []

        def audition(mic, cancel, report):
            seen.append((mic, cancel, threading.get_ident()))
            report('请用普通话说一句话…')
            release.wait(2)

        self.audition.side_effect = audition
        d = self.dialog(dict(OPTIONS, meeting=None, cable=None), dict(mics=DEVICES['mics'], credential=True))
        self.addCleanup(release.set)
        self.assertEqual(d.listen.text(), '试听我的英文声线')
        d.listen.click()
        box = d.confirmation
        for phrase in ('退出会议', '静音', '本人', '5 秒', 'Google Gemini', '翻译', '可能计费', '实体耳机',
                       '不采集对方', '不接入虚拟线', '不保存音频', '长期音色', '即时复现', '不保证精确还原',
                       '男女声不会漂移'):
            self.assertIn(phrase, box.text())
        self.assertEqual(box.defaultButton().text(), '取消')
        self.assertFalse(d.probe.isEnabled())
        box.defaultButton().click()
        self.assertIsNone(d.confirmation)
        self.audition.assert_not_called()
        d.listen.click()
        self.confirm(d)
        self.pump(lambda: '请用普通话' in d.status.text())
        self.assertEqual(seen[0][0], 'headset')
        self.assertIsInstance(seen[0][1], threading.Event)
        self.assertNotEqual(seen[0][2], threading.get_ident())
        d.listen.click()
        d.probe.click()
        self.assertIsNone(d.confirmation)
        release.set()
        self.pump(lambda: d.worker is None)
        self.assertIn('实体耳机播放', d.status.text())
        self.assertIn('不代表对方已收到', d.status.text())
        d.listen.click()
        self.assertIsNotNone(d.confirmation)
        d.shutdown()
        self.assertIsNone(d.confirmation)
        self.audition.assert_called_once()
        self.probe.assert_not_called()

    def test_stop_blocks_reentry_and_ignores_late_results(self):
        started = threading.Event()

        def audition(mic, cancel, report):
            started.set()
            cancel.wait(2)
            report('过时进度')
            raise CallError('过时错误')

        self.audition.side_effect = audition
        d = self.dialog()
        d.listen.click()
        self.confirm(d)
        self.pump(started.is_set)
        d.stop.click()
        d.probe.click()
        d.listen.click()
        self.assertFalse(d.stop.isEnabled())
        self.pump(lambda: d.worker is None)
        self.assertEqual(d.status.text(), '已停止。')
        self.assertTrue(d.listen.isEnabled())
        self.audition.call_args.args[2]('迟到的播放进度')
        self.assertEqual(d.status.text(), '已停止。')
        self.probe.assert_not_called()

    def test_shutdown_joins_audition_and_discards_queued_progress(self):
        started, cancelled = threading.Event(), threading.Event()

        def audition(mic, cancel, report):
            report('排队中的进度')
            started.set()
            if cancel.wait(2):
                cancelled.set()

        self.audition.side_effect = audition
        d = self.dialog()
        d.listen.click()
        self.confirm(d)
        self.assertTrue(started.wait(1))
        d.shutdown()
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(d.worker)
        self.app.processEvents()
        self.assertNotIn('排队中的进度', d.status.text())
        self.assertNotIn('已在实体耳机播放', d.status.text())
        self.assertFalse(d.isVisible())

    def test_only_safe_call_errors_are_shown(self):
        d = self.dialog()
        self.audition.side_effect = [CallError('请连接实体耳机。'), RuntimeError('secret-provider-url')]
        for expected in ('请连接实体耳机。', '试听失败'):
            d.listen.click()
            self.confirm(d)
            self.pump(lambda: d.worker is None)
            self.assertIn(expected, d.status.text())
            self.assertNotIn('secret-provider-url', self.text(d))
        self.probe.side_effect = OSError('private-device-id')
        d.probe.click()
        self.pump(lambda: d.worker is None)
        self.assertIn('无法检测输入', d.status.text())
        self.assertNotIn('private-device-id', self.text(d))

    def test_modal_escape_close_and_shutdown_join_even_during_permission_wait(self):
        started, ended = threading.Event(), threading.Event()

        def probe(mic, app, local, remote, cancelled):
            started.set()
            limit = time.monotonic() + 2
            while not cancelled() and time.monotonic() < limit:
                time.sleep(.002)
            if cancelled():
                local(SIGNAL)
                ended.set()

        self.probe.side_effect = probe
        for action in ('escape', 'close', 'shutdown'):
            with self.subTest(action=action):
                started.clear()
                ended.clear()
                d = self.dialog(show=False)

                def start_and_close():
                    d.probe.click()
                    d.probe.click()
                    started.wait(1)
                    if action == 'escape':
                        QTest.keyClick(d, Qt.Key_Escape)
                    else:
                        getattr(d, action)()

                QTimer.singleShot(0, start_and_close)
                d.exec()
                self.assertTrue(ended.is_set())
                self.assertIsNone(d.worker)
                self.assertFalse(any(t.isRunning() for t in d.findChildren(QThread)))
                d.shutdown()
                d.probe.click()
                self.app.processEvents()
                self.assertNotIn('有声', d._meters['mic'][1].text())
        self.assertEqual(self.probe.call_count, 3)
        self.audition.assert_not_called()
