"""Offline only: synthetic PCM, fake devices, credential and Gemini transport."""
import asyncio
import base64
from contextlib import contextmanager
import json
import threading
import unittest
from unittest.mock import Mock, patch

from duologue import audition, live
from tests.test_live import Socket

MIC = b'\xe8\x03\x18\xfc' * 600
ENGLISH = b'\xd0\x07\x30\xf8' * 600


class AuditionTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.trace, self.status = [], []
        self.frames = [MIC] * 100
        self.player = Mock()
        self.player.write.side_effect = lambda _: self.trace.append(('write', self.ws.closed))
        self.credential = self.enterContext(patch.object(live, '_credential', side_effect=self.key))
        self.connect = self.enterContext(patch.object(live.websockets, 'connect'))
        self.enterContext(patch.object(live, 'AudioIO', side_effect=AssertionError('No meeting I/O')))
        self.enterContext(patch.multiple(audition, _CHUNK_SECONDS=0, _QUIET_SECONDS=.02, _DRAIN_TIMEOUT=.5))
        self.socket(lambda ws: ws.answer(ENGLISH, 'Hello'))

    def socket(self, answer):
        ws = self.ws = self.connect.return_value = Socket()
        answered = [False]

        async def send(data):
            await Socket.send(ws, data)
            if not answered[0] and len(ws.sent) >= 50:
                answered[0] = True
                answer(ws)

        ws.send = send

    def key(self):
        self.trace.append('key')
        return 'synthetic-key'

    @contextmanager
    def preview(self, cancel):
        self.trace.append('phones')
        try:
            yield self.player
        finally:
            self.trace.append('closed')

    def probe(self, mic, meeting, take, remote, done):
        self.trace.append((mic, meeting))
        remote(b'never upload this')
        for frame in self.frames:
            if done():
                break
            take(frame)
        self.trace.append(('released', done()))

    def run_preview(self, mic='physical', *, probe=None, preview=None, voice='Erinome', engine='fast'):
        return audition.audition(
            mic, self.cancel, self.status.append,
            probe_inputs=probe or self.probe, preview_player=preview or self.preview,
            voice=voice, engine=engine,
        )

    def test_fast_mode_audition_uses_16khz_and_locked_voice(self):
        self.assertIsNone(self.run_preview(voice='Kore', engine='fast'))
        self.assertEqual(self.trace[:4], ['phones', ('physical', None), ('released', True), 'key'])
        self.assertEqual(self.trace[-1], 'closed')
        self.connect.assert_called_once()
        setup = self.ws.sent[0]['setup']
        self.assertEqual(
            setup['generationConfig']['speechConfig']['voiceConfig']['prebuiltVoiceConfig']['voiceName'],
            'Kore',
        )
        audio_msgs = [m['realtimeInput']['audio'] for m in self.ws.sent[1:] if 'audio' in m.get('realtimeInput', {})]
        self.assertTrue(audio_msgs)
        self.assertTrue(all(f['mimeType'] == 'audio/pcm;rate=16000' for f in audio_msgs))
        self.player.write.assert_called_once_with(ENGLISH)

    def test_smart_mode_audition_runs_asr_llm_and_tts_in_locked_voice(self):
        def answer_asr(ws):
            ws.frame(inputTranscription={'text': '你好，测试一下。'})

        self.socket(answer_asr)
        with patch.object(audition, 'translate_text', return_value='Hello, testing.') as tr, \
                patch.object(audition, 'synthesize_speech',
                             side_effect=lambda c, k, t, *, voice, on_chunk, cancel=None: on_chunk(ENGLISH) or len(ENGLISH)) as tts:
            self.assertIsNone(self.run_preview(voice='Sulafat', engine='smart'))
        self.assertEqual(self.ws.sent[0]['setup']['model'], live._TRANSCRIBE_MODEL)
        tr.assert_called_once()
        self.assertEqual(tts.call_args.kwargs['voice'], 'Sulafat')
        self.player.write.assert_called_once_with(ENGLISH)
        self.assertTrue(any('Hello, testing.' in s for s in self.status))

    def test_no_mic_or_unsafe_output_never_starts_recording(self):
        with self.assertRaises(live.CallError):
            self.run_preview(None)
        with self.assertRaises(live.CallError):
            self.run_preview(preview=Mock(side_effect=OSError('unsafe output')))
        self.cancel.set()
        self.assertIsNone(self.run_preview())
        self.assertFalse(self.trace)
        self.credential.assert_not_called()
        self.connect.assert_not_called()

    def test_silence_clicks_partial_capture_and_timeout_stay_local(self):
        for frames in ([bytes(2400)] * 100, [MIC] + [b'\x01\x00' * 1200] * 99, [MIC] * 99, [b'bad']):
            self.frames = frames
            with self.assertRaisesRegex(live.CallError, '未上传'):
                self.run_preview()
        self.frames = [MIC] * 100
        for timeout in ('_STARTUP_TIMEOUT', '_CAPTURE_TIMEOUT'):
            with patch.object(audition, timeout, 0), self.assertRaises(live.CallError):
                self.run_preview()
            self.assertEqual(self.trace[-2:], [('released', True), 'closed'])
        self.credential.assert_not_called()
        self.connect.assert_not_called()

    def test_cancel_recording_does_not_upload(self):
        def stop(mic, meeting, take, remote, done):
            take(MIC)
            self.cancel.set()
            self.trace.append(done())

        self.assertIsNone(self.run_preview(probe=stop))
        self.assertEqual(self.trace, ['phones', True, 'closed'])
        self.credential.assert_not_called()
        self.connect.assert_not_called()

    def test_cancel_between_playback_chunks_aborts(self):
        self.socket(lambda ws: ws.answer(ENGLISH * 2, 'Hello'))
        self.player.write.side_effect = lambda _: self.cancel.set()
        self.assertIsNone(self.run_preview())
        self.player.write.assert_called_once_with(ENGLISH)
        self.player.abort.assert_called_once_with()

    def test_raw_transport_error_never_reaches_caller_or_progress(self):
        self.connect.side_effect = OSError('wss://example.invalid/?key=synthetic-key')
        with self.assertRaises(live.CallError) as caught:
            self.run_preview()
        self.assertIsNone(caught.exception.__context__)
        self.assertNotRegex(str(caught.exception) + ''.join(self.status), 'wss:|synthetic-key|example.invalid')
        self.player.write.assert_not_called()
