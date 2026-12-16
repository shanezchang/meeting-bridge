"""Offline only: synthetic PCM, fake devices, credential and Gemini transport."""
import asyncio
import base64
import json
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from duologue import audition, live
from tests.test_live import Socket

MIC = b'\xe8\x03\x18\xfc' * 600
ENGLISH = b'\xd0\x07\x30\xf8' * 600
END = {'realtimeInput': {'audioStreamEnd': True}}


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
        self.enterContext(patch.multiple(audition, _FRAME_SECONDS=0, _QUIET_SECONDS=.02, _DRAIN_TIMEOUT=.5))
        self.socket(lambda ws: ws.answer(ENGLISH, 'Hello'))

    def socket(self, answer):
        ws = self.ws = self.connect.return_value = Socket()

        async def send(data):
            await Socket.send(ws, data)
            if ws.sent[-1] == END:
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

    def run_preview(self, mic='physical', *, probe=None, preview=None):
        return audition.audition(mic, self.cancel, self.status.append,
                                 probe_inputs=probe or self.probe, preview_player=preview or self.preview)

    def test_mic_only_fresh_english_session_and_audio_tail_without_turn_complete(self):
        def answer(ws):
            ws.answer(ENGLISH, 'First')  # a completed caption is not the end of the stream
            ws.frame(inputTranscription={'languageCode': 'cmn', 'text': '后半句'},
                     outputTranscription={'languageCode': 'en', 'text': 'Last'})
            part = {'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': 'YWI='}}
            asyncio.get_running_loop().call_later(.005, lambda: ws.frame(modelTurn={'parts': [part]}))

        self.socket(answer)
        self.frames.append(b'late')
        self.assertIsNone(self.run_preview())
        self.assertEqual(self.trace, ['phones', ('physical', None), ('released', True), 'key',
                                      ('write', True), ('write', True), 'closed'])
        self.connect.assert_called_once()
        self.assertEqual(self.ws.sent[0], json.loads(live._setup('me')))
        self.assertNotIn('speechConfig', str(self.ws.sent[0]))
        self.assertEqual(self.ws.sent[-1], END)
        frames = [msg['realtimeInput']['audio'] for msg in self.ws.sent[1:-1]]
        self.assertEqual([base64.b64decode(f['data']) for f in frames], [MIC] * 100)
        self.assertTrue(all(f['mimeType'] == 'audio/pcm;rate=24000' for f in frames))
        self.assertEqual([c.args[0] for c in self.player.write.call_args_list], [ENGLISH, b'ab'])
        self.assertNotIn('后半句', ''.join(self.status))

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

    def test_permission_wait_does_not_shorten_recording(self):
        def delayed(mic, meeting, take, remote, done):
            clock.monotonic.return_value = audition._STARTUP_TIMEOUT - .5
            take(MIC)
            clock.monotonic.return_value += 5
            self.probe(mic, meeting, take, remote, done)

        with patch.object(audition, 'time') as clock:
            clock.monotonic.return_value = 0
            self.assertIsNone(self.run_preview(probe=delayed))
        self.player.write.assert_called_once_with(ENGLISH)

    def test_cancel_recording_does_not_upload(self):
        def stop(mic, meeting, take, remote, done):
            take(MIC)
            self.cancel.set()
            self.trace.append(done())

        self.assertIsNone(self.run_preview(probe=stop))
        self.assertEqual(self.trace, ['phones', True, 'closed'])
        self.credential.assert_not_called()
        self.connect.assert_not_called()

    def test_cancel_blocked_setup_closes_socket_without_sending_audio(self):
        async def blocked():
            self.cancel.set()
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                self.trace.append('cancelled')
                raise

        self.ws.recv = blocked
        self.assertIsNone(self.run_preview())
        self.assertIn('cancelled', self.trace)
        self.assertTrue(self.ws.closed)
        self.assertEqual(self.ws.sent, [json.loads(live._setup('me'))])
        self.player.write.assert_not_called()

    def test_cancel_during_send_or_receive_never_plays(self):
        async def stop_send(ws, pcm):
            self.cancel.set()

        with patch.object(live, '_send_frame', side_effect=stop_send) as send:
            self.assertIsNone(self.run_preview())
            send.assert_awaited_once_with(self.ws, MIC)
        self.assertTrue(self.ws.closed)
        self.cancel.clear()
        self.socket(lambda ws: self.cancel.set())
        self.assertIsNone(self.run_preview())
        self.assertTrue(self.ws.closed)
        self.player.write.assert_not_called()

    def test_cancel_between_playback_chunks_aborts(self):
        self.socket(lambda ws: ws.answer(ENGLISH * 2, 'Hello'))
        self.player.write.side_effect = lambda _: self.cancel.set()
        self.assertIsNone(self.run_preview())
        self.player.write.assert_called_once_with(ENGLISH)
        self.player.abort.assert_called_once_with()

    def test_gap_interrupt_goaway_and_invalid_audio_discard_partial_replies(self):
        for fail in (lambda ws: ws.frame(interrupted=True),
                     lambda ws: ws.frame(inputTranscription={'languageCode': 'zh', 'text': '再见'}, turnComplete=True),
                     lambda ws: ws.frames.put_nowait('{"goAway":{}}'),
                     lambda ws: ws.answer(b'x', 'Broken'),
                     lambda ws: ws.answer(ENGLISH, 'Wrong', target='ja')):
            def reply(ws):
                ws.answer(ENGLISH, 'First')
                fail(ws)

            self.socket(reply)
            with self.assertRaises(live.CallError):
                self.run_preview()
            self.assertTrue(self.ws.closed)
        self.socket(lambda ws: ws.frame(outputTranscription={'text': 'No voice'}))
        with patch.object(audition, '_DRAIN_TIMEOUT', .05), self.assertRaises(live.CallError):
            self.run_preview()
        self.player.write.assert_not_called()

    def test_oversized_reply_is_not_replayed_on_next_attempt(self):
        with patch.object(audition, '_MAX_REPLY', len(ENGLISH) - 2), self.assertRaises(live.CallError):
            self.run_preview()
        self.socket(lambda ws: ws.answer(b'ok', 'Again'))
        self.assertIsNone(self.run_preview())
        self.player.write.assert_called_once_with(b'ok')

    def test_raw_transport_error_never_reaches_caller_or_progress(self):
        self.connect.side_effect = OSError('wss://example.invalid/?key=synthetic-key')
        with self.assertRaises(live.CallError) as caught:
            self.run_preview()
        self.assertIsNone(caught.exception.__context__)
        self.assertNotRegex(str(caught.exception) + ''.join(self.status), 'wss:|synthetic-key|example.invalid')
        self.player.write.assert_not_called()
