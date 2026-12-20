"""Offline unit tests for 15-second personal voice cloning dialog & Voices API helpers."""
import io
import json
import math
from array import array
import unittest
from unittest.mock import patch
import wave

from PySide6.QtWidgets import QApplication, QMessageBox

from duologue import http_stream, live, voice_clone
from duologue.prefs import DEFAULT_VOICE, Settings
from duologue.ui import _LIGHT


def _voiced_frame(amp: int = 4000) -> bytes:
    return array('h', (int(amp * math.sin(2 * math.pi * 220 * i / 24_000)) for i in range(1200))).tobytes()


class VoicesApiTests(unittest.TestCase):
    def test_wav_header_is_24khz_mono_16bit(self):
        wav_bytes = voice_clone.pcm24_to_wav(_voiced_frame() * 4)
        with wave.open(io.BytesIO(wav_bytes), 'rb') as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 24_000)
            self.assertEqual(wf.getnframes(), 4800)

    def test_create_list_delete_replicated_voice_rest_contract(self):
        calls = []

        class FakeClient:
            def request_json(self, method, path, key, payload=None, *, cancel=None):
                calls.append((method, path, key, payload))
                if method == 'POST':
                    return 200, {'id': 'voice_test12345', 'display_name': 'Mine'}
                if method == 'GET':
                    return 200, {'voices': [{'id': 'voice_test12345', 'type': 'replicated'}]}
                if method == 'DELETE':
                    return 204, {}
                return 500, {}

            def close(self):
                pass

        client = FakeClient()
        vid = http_stream.create_replicated_voice('k-secret', b'RIFFsrc', b'RIFFcon', display_name='My Voice', client=client)
        self.assertEqual(vid, 'voice_test12345')
        self.assertEqual(calls[0][0], 'POST')
        self.assertEqual(calls[0][1], '/v1beta/voices')
        self.assertTrue(calls[0][3]['store'])
        self.assertEqual(calls[0][3]['voice']['type'], 'replicated')
        self.assertEqual(calls[0][3]['voice']['model'], 'gemini-3.8-flash-tts')

        listed = http_stream.list_replicated_voices('k-secret', client=client)
        self.assertEqual(listed[0]['id'], 'voice_test12345')

        http_stream.delete_replicated_voice('k-secret', 'voice_test12345', client=client)
        self.assertEqual(calls[2][0], 'DELETE')
        self.assertEqual(calls[2][1], '/v1beta/voices/voice_test12345')

        with self.assertRaises(http_stream.StreamError):
            http_stream.delete_replicated_voice('k-secret', '../bad', client=client)


class VoiceCloneDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test_voice_clone', '-platform', 'offscreen'])

    def _wait_worker(self, dlg):
        while dlg.worker is not None:
            self.app.processEvents()
            w = dlg.worker
            if w is not None:
                w.wait(50)
        self.app.processEvents()

    def test_full_record_create_auto_smart_and_delete_flow(self):
        frame = _voiced_frame(5000)

        def fake_probe(mic, meeting, on_mic, on_remote, cancelled):
            self.assertIsNone(meeting)
            while not cancelled():
                on_mic(frame)

        parent = type('P', (), {'colors': _LIGHT})()
        # Use None parent for QDialog, apply light colors directly via style test.
        updated = []
        dlg = voice_clone.VoiceCloneDialog(None, Settings(), 'mic-1', fake_probe, lambda _: None)
        dlg.settings_updated.connect(updated.append)
        self.addCleanup(dlg.shutdown)

        # Verify verbatim Google zh-CN and en-US consent phrases.
        self.assertEqual(dlg.consent_box.text(), '我是此声音的拥有者并授权谷歌使用此声音创建语音合成模型')
        dlg.lang_btn.click()
        self.assertEqual(
            dlg.consent_box.text(),
            'I am the owner of this voice and I consent to Google using this voice to create a synthetic voice model.',
        )
        dlg.lang_btn.click()

        self.assertFalse(dlg.create_btn.isEnabled())
        # Record reference speech & consent clip via mocked probe_inputs.
        with patch.object(voice_clone, '_SOURCE_MIN_SEC', 0.2), patch.object(voice_clone, '_SOURCE_MAX_SEC', 0.25), \
             patch.object(voice_clone, '_CONSENT_MIN_SEC', 0.15), patch.object(voice_clone, '_CONSENT_MAX_SEC', 0.2):
            dlg.rec_source_btn.click()
            self._wait_worker(dlg)
            self.assertIsNotNone(dlg._source_pcm)
            self.assertFalse(dlg.create_btn.isEnabled())

            dlg.rec_consent_btn.click()
            self._wait_worker(dlg)
            self.assertIsNotNone(dlg._consent_pcm)
            self.assertTrue(dlg.create_btn.isEnabled())

        # Create replicated voice -> wipes RAM buffers and auto-switches engine to 'smart'.
        with patch.object(live, '_credential', return_value='test-key'), \
             patch.object(voice_clone, 'create_replicated_voice', return_value='voice_myclone99') as create_mock:
            dlg.name_input.setText('我的测试声线')
            dlg.create_btn.click()
            self._wait_worker(dlg)
        create_mock.assert_called_once()
        self.assertIsNone(dlg._source_pcm)
        self.assertIsNone(dlg._consent_pcm)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].voice, 'voice_myclone99')
        self.assertEqual(updated[0].engine, 'smart')
        self.assertEqual(updated[0].cloned_voice_id, 'voice_myclone99')
        self.assertEqual(updated[0].cloned_voice_name, '我的测试声线')
        self.assertFalse(dlg.existing_panel.isHidden())

        # Delete cloud voice -> reverts to 'auto' and clears cloned_voice_id.
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes), \
             patch.object(live, '_credential', return_value='test-key'), \
             patch.object(voice_clone, 'delete_replicated_voice') as del_mock:
            dlg.delete_btn.click()
            self._wait_worker(dlg)
        del_mock.assert_called_once_with('test-key', 'voice_myclone99', cancel=unittest.mock.ANY)
        self.assertEqual(len(updated), 2)
        self.assertEqual(updated[1].voice, DEFAULT_VOICE)
        self.assertEqual(updated[1].cloned_voice_id, '')

    def test_silent_recording_is_rejected_locally(self):
        silent = bytes(2400)

        def fake_probe(mic, meeting, on_mic, on_remote, cancelled):
            while not cancelled():
                on_mic(silent)

        dlg = voice_clone.VoiceCloneDialog(None, Settings(), 'mic-1', fake_probe, lambda _: None)
        self.addCleanup(dlg.shutdown)
        with patch.object(voice_clone, '_SOURCE_MIN_SEC', 0.15), patch.object(voice_clone, '_SOURCE_MAX_SEC', 0.2):
            dlg.rec_source_btn.click()
            self._wait_worker(dlg)
        self.assertIsNone(dlg._source_pcm)
        self.assertIn('未录到清晰人声', dlg.status.text())


if __name__ == '__main__':
    unittest.main()
