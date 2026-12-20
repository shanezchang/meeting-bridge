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

    def test_probe_only_pulls_selected_sources_on_the_calling_thread(self):
        caller = threading.current_thread()
        packets = {101: b'R' * 2400, 102: b'M' * 2400}
        for mic, meeting, handles in [('mic-uid', None, [102]), (None, self.token, [101]),
                                      ('mic-uid', self.token, [101, 102])]:
            with self.subTest(mic=mic, meeting=meeting):
                self.bridge.reset_mock()
                self.bridge.read.side_effect = packets.__getitem__
                received = {}

                def accept(source, frame):
                    self.assertIs(threading.current_thread(), caller)
                    self.assertNotIn(source, received)
                    received[source] = frame

                mac_audio.probe_inputs(mic, meeting, lambda b: accept(102, b), lambda b: accept(101, b),
                                       lambda: len(received) == len(handles))
                self.assertEqual(received, {h: packets[h] for h in handles})
                if meeting:
                    self.assertEqual(self.bridge.open_capture.call_args.args[:2], (12345, 'us.zoom.xos'))
                else:
                    self.bridge.open_capture.assert_not_called()
                if mic:
                    self.assertEqual(self.bridge.open_hardware.call_args.args[:2], ('mic-uid', None))
                else:
                    self.bridge.open_hardware.assert_not_called()
                self.assertEqual([c.args[0] for c in self.bridge.stop.call_args_list], handles[::-1])
                self.bridge.devices.assert_not_called()
                self.bridge.applications.assert_not_called()
                self.bridge.play.assert_not_called()
                self.bridge.clear.assert_not_called()

    def test_probe_requires_a_valid_explicit_source_and_never_falls_back(self):
        with self.assertRaises(ValueError):
            mac_audio.probe_inputs(None, None, None, None, lambda: False)
        mac_audio.probe_inputs('mic', self.token, None, None, lambda: True)
        self.process.create_time.return_value = 13
        with self.assertRaisesRegex(RuntimeError, '重新选择'):
            mac_audio.probe_inputs('mic', self.token, None, None, lambda: False)
        self.bridge.open_capture.assert_not_called()
        self.bridge.open_hardware.assert_not_called()

    def test_probe_cancel_during_permissions_closes_late_handle_before_reading(self):
        cancelled = threading.Event()

        def authorized_late(pid, bundle, stop):
            cancelled.set()
            self.assertTrue(stop())
            return 101

        self.bridge.open_capture.side_effect = authorized_late
        mac_audio.probe_inputs('mic', self.token, None, None, cancelled.is_set)
        self.bridge.open_hardware.assert_not_called()
        self.bridge.read.assert_not_called()
        self.bridge.stop.assert_called_once_with(101)

    def test_probe_target_exit_interrupts_second_permission(self):
        def request_mic(mic, output, stop):
            self.process.is_running.return_value = False
            self.assertTrue(stop())
            raise RuntimeError('已取消启动。')

        self.bridge.open_hardware.side_effect = request_mic
        with self.assertRaisesRegex(RuntimeError, '退出'):
            mac_audio.probe_inputs('mic', self.token, None, None, lambda: False)
        self.bridge.read.assert_not_called()
        self.bridge.stop.assert_called_once_with(101)

    def test_probe_rechecks_identity_after_permissions_and_stops_both_sources(self):
        self.process.create_time.side_effect = [12.25, 13]
        with self.assertRaisesRegex(RuntimeError, '重新选择'):
            mac_audio.probe_inputs('mic', self.token, None, None, lambda: False)
        self.bridge.read.assert_not_called()
        self.assertEqual([c.args[0] for c in self.bridge.stop.call_args_list], [102, 101])

    def test_probe_silent_application_does_not_fake_frames_or_miss_exit(self):
        def read(handle):
            self.process.is_running.return_value = False
            return b''

        self.bridge.read.side_effect = read
        with patch.object(mac_audio, 'time') as clock, self.assertRaisesRegex(RuntimeError, '退出'):
            clock.monotonic.side_effect = [1., 1., 1.2, 1.3]
            mac_audio.probe_inputs(None, self.token, None, self.remote.append, lambda: False)
        self.assertFalse(self.remote)
        self.bridge.stop.assert_called_once_with(101)

    def test_probe_waits_five_seconds_for_first_frame_only_after_authorization(self):
        with patch.object(mac_audio, 'time') as clock:
            clock.monotonic.return_value = 0

            def authorize(pid, bundle, stop):
                clock.monotonic.return_value = 55
                return 101

            def advance(delay):
                clock.monotonic.return_value += 1

            self.bridge.open_capture.side_effect = authorize
            clock.sleep.side_effect = advance
            mac_audio.probe_inputs(None, self.token, None, self.remote.append, lambda: clock.monotonic() > 60)
            self.assertEqual(clock.monotonic(), 60)
        self.assertFalse(self.remote)
        self.bridge.stop.assert_called_once_with(101)

    def test_probe_real_all_zero_frame_disables_first_frame_timeout(self):
        self.bridge.read.side_effect = [bytes(2400), b'', b'R' * 2400]
        with patch.object(mac_audio, 'time') as clock:
            clock.monotonic.side_effect = [0., 0., 6., 7.]
            mac_audio.probe_inputs(None, self.token, None, self.remote.append, lambda: len(self.remote) == 2)
        self.assertEqual(self.remote, [bytes(2400), b'R' * 2400])

    def test_probe_cancel_in_first_callback_does_not_deliver_more_frames(self):
        self.bridge.read.side_effect = [b'R' * 2400]
        mac_audio.probe_inputs('mic', self.token, self.mic.append, self.remote.append, lambda: bool(self.remote))
        self.assertFalse(self.mic)
        self.bridge.read.assert_called_once_with(101)
        self.assertEqual([c.args[0] for c in self.bridge.stop.call_args_list], [102, 101])

    def test_stale_pid_and_partial_routes_refused(self):
        with self.assertRaises(ValueError):
            self.make(cable=None).start()
        with self.assertRaises(ValueError):
            self.make(mic=None).start()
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

    def test_play_reports_only_the_enqueue_that_trimmed_speech(self):
        audio = self.make()
        with patch.object(mac_native, '_lib') as lib:
            self.bridge.play.side_effect = mac_native.play
            lib.return_value.MBPlay.side_effect = [0, 1, 0]
            audio.start()
            self.assertIsNone(audio.play(b'EN'))
            self.assertIs(audio.play(b'EN'), False)
            self.assertIsNone(audio.play(b'EN'))
            with self.assertRaises(ValueError):
                audio.play(b'x')
            audio.stop()
            self.assertIsNone(audio.play(b'EN'))
            self.assertEqual(lib.return_value.MBPlay.call_count, 3)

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
    def test_input_only_ffi_sends_null_output_and_reads_complete_pcm_frames(self):
        with patch.object(mac_native, '_lib') as lib:
            native = lib.return_value
            native.MBStartHardware.return_value = 102
            handle = mac_native.open_hardware('mic-uid', None, lambda: False)
            self.assertEqual(native.MBStartHardware.call_args.args[:2], (b'mic-uid', None))
            self.assertEqual(handle, 102)
            native.MBRead.side_effect = [0, 2400, 2]
            self.assertEqual(mac_native.read(handle), b'')
            self.assertEqual(mac_native.read(handle), bytes(2400))
            with self.assertRaisesRegex(RuntimeError, '帧不完整'):
                mac_native.read(handle)
            native.MBPlay.assert_not_called()

    def test_empty_and_truncated_identifiers_cannot_select_another_route(self):
        with patch.object(mac_native, '_lib') as lib:
            for mic, output in [(None, None), ('', None), ('mic\0suffix', None), ('mic', '')]:
                with self.assertRaises(ValueError):
                    mac_native.open_hardware(mic, output, lambda: False)
            with self.assertRaises(ValueError):
                mac_native.open_capture(12345, 'app\0suffix', lambda: False)
            lib.return_value.MBStartHardware.assert_not_called()
            lib.return_value.MBStartCapture.assert_not_called()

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
        self.assertEqual(starts, [{'mic': 'm', 'cable': 'bh', 'meeting': '1:2:bundle',
                                   'voice': 'auto', 'engine': 'fast', 'context': '',
                                   'cloned_voice_id': '', 'cloned_voice_name': ''}])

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
