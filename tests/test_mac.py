"""Mac routing contract. No real capture, network, user key or meeting needed."""
import ctypes as ct
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit

from duologue import mac_audio, mac_native, main, ui


class MacAudioTests(unittest.TestCase):
    def setUp(self):
        self.bridge = self.enterContext(patch.object(mac_audio, 'bridge'))
        self.process = Mock(pid=12345)
        self.process.create_time.return_value = 12.25
        self.process.is_running.return_value = True
        self.enterContext(patch.object(mac_audio.psutil, 'Process', return_value=self.process))
        self.token = '12345:12250000:us.zoom.xos'
        self.bridge.open_capture.return_value = 101
        self.bridge.open_hardware.return_value = 102
        self.bridge.read.return_value = b''
        self.mic, self.remote, self.failures = [], [], []
        self.failed = threading.Event()

    def make(self, mic='mic-uid', cable='cable-uid'):
        def fail(reason):
            self.failures.append(reason)
            self.failed.set()
        audio = mac_audio.AudioIO(mic, self.token, cable, self.mic.append, self.remote.append, fail)
        self.addCleanup(audio.stop)
        return audio

    def test_enumeration_has_no_streams_or_self(self):
        self.bridge.applications.return_value = [(os.getpid(), 'own', 'Self'), (12345, 'us.zoom.xos', 'Zoom')]
        self.bridge.devices.return_value = {'mics': [], 'cables': [], 'phones': []}
        self.assertEqual(mac_audio.devices()['meetings'], [(self.token, 'Zoom · PID 12345')])
        self.bridge.open_capture.assert_not_called()
        self.bridge.open_hardware.assert_not_called()

    def test_stale_pid_and_partial_routes_refused(self):
        with self.assertRaises(ValueError):
            self.make(cable=None).start()
        self.process.create_time.return_value = 13
        with self.assertRaisesRegex(RuntimeError, '重新选择'):
            self.make().start()
        self.bridge.open_capture.assert_not_called()
        self.bridge.open_hardware.assert_not_called()

    def test_subtitles_never_activate_hardware_and_stop_on_process_exit(self):
        audio = self.make(None, None)
        audio.start()
        self.bridge.open_capture.assert_called_once_with(12345, 'us.zoom.xos', audio._stop.is_set)
        audio.play(b'translated')
        self.process.is_running.return_value = False
        self.assertTrue(self.failed.wait(1.5))
        audio.stop()
        self.assertIn('退出', self.failures[0])
        self.bridge.open_hardware.assert_not_called()
        self.bridge.play.assert_not_called()
        self.bridge.stop.assert_called_once_with(101)
        self.assertFalse(self.mic)

    def test_start_failure_never_falls_back(self):
        self.bridge.open_capture.side_effect = RuntimeError('拒绝授权')
        with self.assertRaisesRegex(RuntimeError, '拒绝授权'):
            self.make().start()
        self.bridge.open_hardware.assert_not_called()
        self.bridge.open_capture.side_effect = None
        self.bridge.open_hardware.side_effect = RuntimeError('默认播放为虚拟线')
        with self.assertRaisesRegex(RuntimeError, '默认播放'):
            self.make().start()
        self.bridge.stop.assert_called_once_with(101)
        self.bridge.play.assert_not_called()

    def test_stop_during_permission_does_not_start_mic_or_read(self):
        cancelled = threading.Event()

        def wait_for_permission(pid, bundle, should_stop):
            cancelled.set()
            self.assertTrue(should_stop())
            return 101

        self.bridge.open_capture.side_effect = wait_for_permission
        with self.assertRaisesRegex(RuntimeError, '取消'):
            self.make().start(cancelled.is_set)
        self.bridge.open_hardware.assert_not_called()
        self.bridge.read.assert_not_called()
        self.bridge.stop.assert_called_once_with(101)

    def test_process_replaced_while_authorizing_closes_both_handles(self):
        self.process.create_time.side_effect = [12.25, 13]
        with self.assertRaises(RuntimeError):
            self.make().start()
        self.assertEqual([x.args[0] for x in self.bridge.stop.call_args_list], [102, 101])
        self.bridge.read.assert_not_called()

    def test_separate_streams_only_explicit_english_is_played(self):
        packets = {101: [b'R' * 2400], 102: [b'M' * 2400]}
        read_both = threading.Event()
        disconnect = threading.Event()

        def read(handle):
            if disconnect.is_set():
                raise RuntimeError('设备已断开')
            if packets[handle]:
                return packets[handle].pop()
            if self.remote and self.mic:
                read_both.set()
            return b''

        self.bridge.read.side_effect = read
        audio = self.make()
        audio.start()
        self.assertTrue(read_both.wait(1))
        self.assertEqual(self.mic, [b'M' * 2400])
        self.assertEqual(self.remote[0], b'R' * 2400)
        self.bridge.play.assert_not_called()
        audio.play(b'EN')
        audio.clear()
        self.bridge.clear.assert_called_once_with(102)
        disconnect.set()
        self.assertTrue(self.failed.wait(1))
        audio.stop()
        audio.stop()
        audio.play(b'late')
        self.bridge.play.assert_called_once_with(102, b'EN')
        self.assertEqual(self.bridge.stop.call_count, 2)
        self.assertEqual(self.failures, ['设备已断开'])

    def test_preview_uses_only_verified_headphones(self):
        self.bridge.devices.return_value = {'phones': [], 'cables': [('virtual', 'BlackHole 2ch')]}
        with self.assertRaises(RuntimeError), mac_audio.PreviewPlayer(threading.Event()):
            self.fail('unexpected playback')
        self.bridge.devices.return_value['phones'].append(('phones', 'Headphones'))
        cancel = threading.Event()
        with mac_audio.PreviewPlayer(cancel) as output:
            output.write(b'xx')
            output.abort()
        self.bridge.open_hardware.assert_called_once_with(None, 'phones', cancel.is_set)
        self.bridge.stop.assert_called_once_with(102)


class NativeBoundaryTests(unittest.TestCase):
    def test_no_invalid_or_empty_key_is_forwarded(self):
        with patch.object(mac_native, '_lib') as lib:
            for invalid in ('', 'secret\0injection', 'two words', 'not\nvalid'):
                with self.assertRaises(ValueError):
                    mac_native.set_key(invalid)
            lib.assert_not_called()

    def test_handles_and_variable_length_bytes_cross_ffi_without_truncation(self):
        storage = ct.create_string_buffer(b'\x01\x00\x02\x00')
        with patch.object(mac_native, '_lib') as lib:
            pointer = ct.addressof(storage)
            self.assertEqual(mac_native._take(pointer, 4), b'\x01\x00\x02\x00')
            lib.return_value.MBFree.assert_called_once_with(pointer, 4)
            with self.assertRaises(OSError):
                mac_native._take(None)

    @unittest.skipUnless(sys.platform == 'darwin', 'requires Apple frameworks')
    def test_real_native_metadata_and_ephemeral_encryption(self):
        self.assertTrue(mac_native.test_crypto())
        self.assertIsInstance(mac_native.applications(), list)
        self.assertTrue({'mics', 'cables', 'cable_output', 'cable_default', 'phones'} <= mac_native.devices().keys())


class MacWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test_mac', '-platform', 'offscreen'])

    def test_no_automatic_capture_and_no_windows_labels(self):
        self.enterContext(patch.object(ui, 'MACOS', True))
        w = ui.Window()
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        starts = []
        w.start_requested.connect(starts.append)
        snapshot = {'meetings': [('1:2:bundle', 'Meeting')], 'mics': [('m', 'Mac mic')], 'credential': False}
        w.set_devices(snapshot)
        self.assertTrue(w.key_button.isVisible())
        self.assertIn('钥匙串', w.detail.text())
        self.assertIn('BlackHole', w.install.text())
        self.assertNotIn('正在播放', w.meeting.currentText())
        w.meeting.setCurrentIndex(1)
        w.subtitles.click()
        self.assertFalse(w.primary.isEnabled())
        w.set_devices(dict(snapshot, credential=True))
        self.assertTrue(w.primary.isEnabled())
        w.duplex.click()
        self.assertFalse(w.primary.isEnabled())
        ready = dict(snapshot, credential=True, cables=[('bh', 'BlackHole 2ch')], cable_output=True)
        w.set_devices(dict(ready, cable_default=True))
        self.assertFalse(w.primary.isEnabled())
        self.assertIn('默认播放', w.detail.text())
        w.set_devices(ready)
        self.assertIn('BlackHole 2ch', w.guide.text())
        self.assertIn('屏幕与系统音频录制', w.guide.text())
        self.assertIn('浏览器按应用采集', w.guide.text())
        self.assertFalse(starts)
        w.primary.click()
        self.assertFalse(w.key_button.isVisible())
        self.assertEqual(starts, [{'mic': 'm', 'cable': 'bh', 'meeting': '1:2:bundle'}])

    def test_key_never_prefilled_or_shown_and_cancel_does_not_save(self):
        self.enterContext(patch.object(ui, 'MACOS', True))
        self.enterContext(patch.object(main, 'MACOS', True))
        native = self.enterContext(patch.object(main, 'mac_native', create=True))
        self.enterContext(patch.object(main, 'devices', return_value={}))
        self.enterContext(patch.object(main, 'credential_available', return_value=False))
        dialog = self.enterContext(patch.object(main, 'QInputDialog')).return_value
        folder = self.enterContext(tempfile.TemporaryDirectory())
        w = ui.Window()
        self.addCleanup(w.close)
        ctl = main.Controller(w, Path(folder) / 'test.dat')
        self.addCleanup(ctl.shutdown)
        dialog.exec.return_value = False
        w.key_button.click()
        native.set_key.assert_not_called()
        dialog.exec.return_value = True
        dialog.textValue.return_value = '  test-value  '
        w.key_button.click()
        native.set_key.assert_called_once_with('test-value')
        dialog.setTextEchoMode.assert_called_with(QLineEdit.Password)
        self.assertTrue(all(c.args == ('',) for c in dialog.setTextValue.call_args_list))
        self.assertNotIn('test-value', w.detail.text())


if __name__ == '__main__':
    unittest.main()
