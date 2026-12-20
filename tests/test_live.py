"""No microphone, cable, network or real key needed for the default tests."""
import asyncio
import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from duologue import live
from duologue.glossary import Glossary, Term
from duologue.http_stream import StreamError

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'src' / 'duologue' / 'samples'
BOTH = {'mic': 'test mic', 'meeting': 'test meeting', 'cable': 'test cable'}
FRAME_50MS = b'\xe8\x03\x18\xfc' * 600  # 2400 bytes @ 24 kHz


@unittest.skipUnless(os.name == 'nt', 'Windows Credential Manager only')
class WindowsKeyTests(unittest.TestCase):
    def test_write_and_read_same_local_credential(self):
        with patch.object(live.win32cred, 'CredWrite') as write:
            live.set_windows_key('synthetic-key')
        entry, flags = write.call_args.args
        self.assertEqual(flags, 0)
        self.assertEqual(entry['TargetName'], 'api:gemini-sokuji')
        self.assertEqual(entry['Type'], live.win32cred.CRED_TYPE_GENERIC)
        self.assertEqual(entry['Persist'], live.win32cred.CRED_PERSIST_LOCAL_MACHINE)
        blob = entry['CredentialBlob'].encode('utf-16-le')
        with patch.object(live.win32cred, 'CredRead', return_value={'CredentialBlob': blob}) as read:
            self.assertEqual(live._credential(), 'synthetic-key')
            read.assert_called_once_with(entry['TargetName'], entry['Type'])

    def test_invalid_input_never_replaces_credential(self):
        with patch.object(live.win32cred, 'CredWrite') as write:
            for value in ('', 'a b', 'a\nb', '中文', 'a' * 1281):
                with self.assertRaises(ValueError):
                    live.set_windows_key(value)
            write.assert_not_called()
            write.side_effect = live.pywintypes.error(5, 'CredWrite', 'synthetic-key')
            with self.assertRaises(OSError) as error:
                live.set_windows_key('synthetic-key')
            self.assertNotIn('synthetic-key', str(error.exception))


class TestDevices:
    def __init__(self, on_mic, on_remote, on_error, **_):
        self.mic, self.remote, self.error = on_mic, on_remote, on_error
        self.output = bytearray()
        self.stopped = False

    def start(self, cancelled=None):
        pass

    def play(self, pcm):
        self.output.extend(pcm)

    def clear(self):
        self.output.clear()

    def stop(self):
        self.stopped = True


class Socket:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.frames.put_nowait(json.dumps({'setupComplete': {}}))
        self.sent = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def recv(self):
        return await self.frames.get()

    async def send(self, msg):
        self.sent.append(json.loads(msg))

    def frame(self, **message):
        self.frames.put_nowait(json.dumps({'serverContent': message}))

    def answer(self, pcm, text, *, source=None, target=None):
        data = {'mimeType': 'audio/pcm;rate=24000', 'data': base64.b64encode(pcm).decode()}
        setup = self.sent[0]['setup']
        if 'translationConfig' in setup.get('generationConfig', {}):
            out = setup['generationConfig']['translationConfig']['targetLanguageCode']
            if source is None:
                source = ('zh-Hans', '價格') if out == 'en' else ('en-US', 'Price')
            self.frame(modelTurn={'parts': [{'inlineData': data}]},
                       inputTranscription={'languageCode': source[0], 'text': source[1]},
                       outputTranscription={'text': text, 'languageCode': target or out}, turnComplete=True)
        else:
            self.frame(inputTranscription={'text': text})


async def until(predicate, seconds=3):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(.01)


class SetupAndClauseTrackerTests(unittest.TestCase):
    def test_clean_s2s_setup_locks_voice_and_drops_aggressive_vad(self):
        setup = json.loads(live._setup('me', voice='Kore', meeting_context='TikTok Shop 达人报价'))['setup']
        self.assertEqual(setup['model'], 'models/gemini-4-live-translate')
        self.assertNotIn('realtimeInputConfig', setup)
        self.assertNotIn('sessionResumption', setup)
        self.assertNotIn('contextWindowCompression', setup)
        self.assertIn('TikTok Shop 达人报价', setup['systemInstruction']['parts'][0]['text'])
        self.assertEqual(
            setup['generationConfig']['speechConfig'],
            {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': 'Kore'}}},
        )
        auto = json.loads(live._setup('me', voice='auto'))['setup']
        self.assertNotIn('speechConfig', auto['generationConfig'])
        them = json.loads(live._setup('them', voice='Kore'))['setup']
        self.assertNotIn('speechConfig', them['generationConfig'])

    def test_transcribe_setup_uses_verbatim_and_custom_vocabulary(self):
        book = Glossary([Term('星澜科技', 'Blueport Labs'), Term(en='Northlight')])
        me_setup = json.loads(live._setup_transcribe('me', book))['setup']
        self.assertEqual(me_setup['model'], 'models/gemini-transcribe-live-1')
        self.assertEqual(me_setup['generationConfig']['responseModalities'], ['TEXT'])
        self.assertEqual(me_setup['inputAudioTranscription']['mode'], 'VERBATIM')
        self.assertEqual(me_setup['inputAudioTranscription']['languageCodes'], ['cmn-Hans-CN'])
        self.assertEqual(me_setup['inputAudioTranscription']['customVocabulary'], ['星澜科技', 'Northlight'])

    def test_clause_tracker_preserves_words_across_interim_space_punctuation_drift(self):
        tracker = live._ClauseTracker(allow_comma_split=True)
        # Reproduces the exact space/punctuation mismatch between interim and final ASR.
        c1, draft = tracker.check_interim(
            '你好, 我们这边主要用 Northlight 和 CreatoHub 做达人建联, 起订量是 500 件'
        )
        self.assertIn('达人建联', c1)
        self.assertIn('起订量', draft)
        c2, draft2 = tracker.check_interim(
            '你好, 我们这边主要用 Northlight 和 CreatoHub 做达人建联, 起订量是 500 件, 不是 5000 件, 单价 12.5 美 元。下周二上午'
        )
        self.assertIn('12.5 美 元。', c2)
        self.assertEqual(draft2, '下周二上午')
        final = '你好，我们这边主要用 Northlight 和 CreatoHub 做达人建联。起订量是 500 件，不是 5000 件，单价 12.5 美元。下周二上午 10 点前可以发样品。'
        tail = tracker.consume_final(final)
        self.assertEqual(tail, '下周二上午 10 点前可以发样品。')
        self.assertEqual(tracker.committed, 0)


class StreamTimingTests(unittest.IsolatedAsyncioTestCase):
    source = {'languageCode': 'zh-Hans', 'text': '交货时间是周二上午十点。'}
    target = {'languageCode': 'en', 'text': 'Delivery is Tuesday at ten.'}

    async def asyncSetUp(self):
        self.lines, self.warnings, self.played = [], [], []
        self.ws = Socket()
        await self.ws.recv()
        self.now = 0.0
        self.enterContext(patch.object(live, 'time', SimpleNamespace(monotonic=lambda: self.now)))
        recv = self.ws.recv

        async def next_frame():
            data = await recv()
            self.now += .05
            return data

        self.ws.recv = next_frame

    def audio(self, count, sample=1):
        frame = bytes((sample, 0)) * 1200
        for _ in range(count):
            self.ws.frame(modelTurn={'parts': [{'inlineData': {
                'mimeType': 'audio/pcm;rate=24000', 'data': base64.b64encode(frame).decode()}}]})
        return frame * count

    async def receive(self, **callbacks):
        self.ws.frames.put_nowait(json.dumps({'goAway': {}}))
        await asyncio.wait_for(live._receive_s2s(self.ws, 'me', lambda *line: self.lines.append(line),
                                                 self.played.append, on_gap=self.warnings.append, **callbacks), 3)

    async def test_audio_streams_immediately_without_waiting_for_transcripts(self):
        # Leading zero click (<= 4 bytes) is dropped; real audio plays right away before text arrives.
        click = base64.b64encode(b'\x00\x00\x00\x00').decode()
        self.ws.frame(modelTurn={'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': click}}]})
        expected = self.audio(5, 7)
        self.ws.frame(inputTranscription=self.source, outputTranscription=self.target, turnComplete=True)
        await self.receive()
        self.assertEqual(b''.join(self.played), expected)
        self.assertFalse(self.warnings)

    async def test_input_language_jitter_does_not_disconnect_or_drop_audio(self):
        self.ws.frame(inputTranscription={'languageCode': 'en', 'text': 'OK Northlight'})
        expected = self.audio(3, 5)
        self.ws.frame(outputTranscription={'languageCode': 'en', 'text': 'Okay, Northlight.'}, turnComplete=True)
        await self.receive()
        self.assertEqual(b''.join(self.played), expected)
        self.assertTrue(any('Okay, Northlight.' in line[2] for line in self.lines))

    async def test_isolated_foreign_output_is_skipped_without_disconnect(self):
        self.ws.frame(outputTranscription={'languageCode': 'ja', 'text': '日本語'},
                      modelTurn={'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': 'YWI='}}]})
        expected = self.audio(2, 4)
        self.ws.frame(outputTranscription=self.target, turnComplete=True)
        await self.receive()
        self.assertEqual(b''.join(self.played), expected)
        self.assertFalse(any('日本語' in line[2] for line in self.lines))

    async def test_repeated_corrupted_output_triggers_degraded_reset(self):
        for _ in range(5):
            self.ws.frame(outputTranscription={'languageCode': 'ja', 'text': '日本語'})
        with self.assertRaises(live._StreamDegraded):
            await self.receive()

    async def test_three_seconds_of_audio_after_caption_never_truncates(self):
        self.ws.frame(inputTranscription=self.source, outputTranscription=self.target)
        expected = self.audio(60)
        self.ws.frame(turnComplete=True)
        await self.receive()
        self.assertEqual(b''.join(self.played), expected)
        self.assertFalse(self.warnings)

    async def test_interrupted_turn_clears_playback(self):
        self.audio(4)
        self.ws.frame(interrupted=True)
        self.ws.frame(turnComplete=True)
        interrupted = []
        await self.receive(on_interrupt=lambda: interrupted.append(True))
        self.assertEqual(interrupted, [True])


class TestCalls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sockets = []
        self.lines = []
        self.translate_calls = []
        self.enterContext(patch.object(live, 'AudioIO', TestDevices))
        self.enterContext(patch.object(live, '_credential', lambda: 'test'))
        self.enterContext(patch.object(live.websockets, 'connect', self.connect))
        self.translate_mock = self.enterContext(
            patch.object(live, 'translate_text', side_effect=self._fake_translate)
        )
        self.tts_mock = self.enterContext(
            patch.object(live, 'synthesize_speech', side_effect=self._fake_tts)
        )

    def _fake_translate(
        self, client, key, text, *, direction, glossary=None, meeting_context='',
        history=None, on_partial=None, cancel=None,
    ):
        self.translate_calls.append((direction, text, meeting_context, list(history or [])))
        out = 'Translated EN' if direction == 'zh2en' else '已翻译中文'
        if on_partial:
            on_partial(out)
        return out

    def _fake_tts(self, client, key, text, *, voice, on_chunk, cancel=None):
        on_chunk(b'tts-pcm!')
        return 8

    def connect(self, *args, **kwargs):
        s = Socket()
        self.sockets.append(s)
        return s

    async def open(self, duplex=True, glossary=None, *, voice='Erinome', engine='fast', context=''):
        opts = (dict(BOTH, voice=voice, engine=engine, context=context) if duplex
                else dict(BOTH, mic=None, cable=None, voice=voice, engine=engine, context=context))
        self.call = live.Call(opts, lambda *_: None, lambda *line: self.lines.append(line), glossary)
        self.task = asyncio.create_task(self.call.run())
        await until(lambda: self.call.ready)
        return self.call.audio

    async def test_fast_mode_uses_s2s_for_me_and_cascade_for_them(self):
        dev = await self.open(duplex=True, voice='Kore', engine='fast')
        # Feed 2 x 50ms 24kHz frames -> 1 x 100ms 16kHz chunk per leg.
        for _ in range(3):
            dev.mic(FRAME_50MS)
            dev.remote(FRAME_50MS)
        await until(lambda: all(len(ws.sent) >= 2 for ws in self.sockets))
        s2s = next(s for s in self.sockets if s.sent[0]['setup']['model'] == live._TRANSLATE_MODEL)
        asr = next(s for s in self.sockets if s.sent[0]['setup']['model'] == live._TRANSCRIBE_MODEL)
        self.assertEqual(
            s2s.sent[0]['setup']['generationConfig']['speechConfig']['voiceConfig']['prebuiltVoiceConfig']['voiceName'],
            'Kore',
        )
        self.assertEqual(s2s.sent[1]['realtimeInput']['audio']['mimeType'], 'audio/pcm;rate=16000')
        self.assertEqual(asr.sent[1]['realtimeInput']['audio']['mimeType'], 'audio/pcm;rate=16000')

        s2s.answer(b'english!', 'Hello there.', source=('cmn-Hans-CN', '你好'))
        asr.answer(b'', 'Good morning.')
        await until(lambda: len(dev.output) >= 8 and any(l[0] == 'them' and l[3] for l in self.lines))
        self.assertEqual(dev.output, b'english!')
        self.assertTrue(any(l == ('them', 'Good morning.', '已翻译中文', True) for l in self.lines))
        self.call.mute(True)
        self.assertFalse(dev.output)
        await until(lambda: s2s.closed)
        self.call.mute(False)
        await until(lambda: len(self.sockets) == 3 and 'me' in self.call.inboxes)
        self.call._play(0, b'stale')
        self.assertFalse(dev.output)
        self.call.stop()
        await self.task
        self.assertTrue(dev.stopped and all(s.closed for s in self.sockets))

    async def test_smart_mode_uses_cascade_asr_llm_and_streaming_tts_for_me(self):
        dev = await self.open(duplex=True, voice='Sulafat', engine='smart')
        self.assertTrue(all(s.sent[0]['setup']['model'] == live._TRANSCRIBE_MODEL for s in self.sockets))
        mine = next(s for s in self.sockets if s.sent[0]['setup']['inputAudioTranscription']['languageCodes'] == ['cmn-Hans-CN'])
        mine.frame(interimInputTranscription={'text': '正在说'})
        await until(lambda: any(l == ('me', '正在说', '', False) for l in self.lines))
        mine.frame(inputTranscription={'text': '起订量是五百件。'})
        await until(lambda: dev.output == b'tts-pcm!')
        self.assertTrue(any(l == ('me', '起订量是五百件。', 'Translated EN', True) for l in self.lines))
        self.assertEqual(self.tts_mock.call_args.kwargs['voice'], 'Sulafat')
        self.call.stop()
        await self.task

    async def test_playback_overflow_warns_without_wiping_buffer(self):
        dev = await self.open(duplex=True, engine='fast')
        routes = []
        self.call.routes = lambda *state: routes.append(state)
        dev.output.extend(b'existing')
        dev.play = lambda _: False
        mine = next(s for s in self.sockets if s.sent[0]['setup']['model'] == live._TRANSLATE_MODEL)
        mine.answer(b'more-pcm', 'Test')
        await until(lambda: any('缓冲已满' in r[2] for r in routes))
        # Must NOT wipe existing audio queue on overflow.
        self.assertEqual(dev.output, b'existing')
        self.call.stop()
        await self.task

    async def test_connection_probe_never_sends_audio_or_user_terms(self):
        import threading
        with patch.object(live, 'AudioIO', side_effect=AssertionError):
            await live.check_connection(threading.Event())
        self.assertEqual(len(self.sockets), 1)
        ws = self.sockets[0]
        self.assertTrue(ws.closed)
        self.assertEqual(ws.sent, [json.loads(live._setup_transcribe('them'))])
        self.assertNotIn('customVocabulary', ws.sent[0]['setup']['inputAudioTranscription'])

    async def test_caption_only_and_process_exit(self):
        dev = await self.open(False)
        self.assertEqual(len(self.sockets), 1)
        self.sockets[0].answer(b'', 'Sample sentence.')
        await until(lambda: any(l[3] for l in self.lines))
        self.assertFalse(dev.output)
        dev.error('会议退出')
        with self.assertRaisesRegex(live.CallError, '会议退出'):
            await self.task
        self.assertTrue(dev.stopped)

    async def test_stop_before_connection(self):
        self.call = live.Call(BOTH, lambda *_: None, lambda *_: None)
        self.call.stop()
        await self.call.run()
        self.assertEqual(self.sockets, [])

    async def test_cross_leg_shared_dialogue_and_meeting_context(self):
        await self.open(duplex=True, voice='Sulafat', engine='smart', context='北美大客户年度框架协议')
        them_ws = next(s for s in self.sockets if s.sent[0]['setup']['inputAudioTranscription']['languageCodes'] == ['en-US'])
        me_ws = next(s for s in self.sockets if s.sent[0]['setup']['inputAudioTranscription']['languageCodes'] == ['cmn-Hans-CN'])
        them_ws.frame(inputTranscription={'text': 'What is your MOQ for this SKU?'})
        await until(lambda: any(c[0] == 'en2zh' for c in self.translate_calls))
        me_ws.frame(inputTranscription={'text': '起订量是五百件。'})
        await until(lambda: any(c[0] == 'zh2en' for c in self.translate_calls))
        zh_call = next(c for c in self.translate_calls if c[0] == 'zh2en')
        self.assertEqual(zh_call[2], '北美大客户年度框架协议')
        # Outgoing leg sees what the other party just asked in chronological cross-leg memory.
        self.assertTrue(any(turn[0] == 'Other party' and 'MOQ' in turn[1] for turn in zh_call[3]))
        self.call.stop()
        await self.task

    async def test_interrupt_outgoing_silences_current_turn_without_muting_next_turn(self):
        dev = await self.open(duplex=True, voice='Kore', engine='fast')
        s2s = next(s for s in self.sockets if s.sent[0]['setup']['model'] == live._TRANSLATE_MODEL)
        s2s.frame(modelTurn={'parts': [{'inlineData': {
            'mimeType': 'audio/pcm;rate=24000',
            'data': base64.b64encode(b'\x01\x00' * 1200).decode(),
        }}]})
        await until(lambda: len(dev.output) == 2400)
        self.assertTrue(self.call.interrupt_outgoing())
        self.assertFalse(self.call.muted)
        self.assertEqual(len(dev.output), 0)
        # Trailing audio belonging to the interrupted old turn must be suppressed.
        s2s.frame(modelTurn={'parts': [{'inlineData': {
            'mimeType': 'audio/pcm;rate=24000',
            'data': base64.b64encode(b'\x02\x00' * 1200).decode(),
        }}]})
        await asyncio.sleep(0.08)
        self.assertEqual(len(dev.output), 0)
        # Next turn starts cleanly without reconnecting the WebSocket.
        s2s.frame(turnComplete=True)
        s2s.answer(b'\x03\x00' * 600, 'Next turn.')
        await until(lambda: len(dev.output) == 1200)
        self.assertEqual(len(self.sockets), 2)
        self.call.stop()
        await self.task

    async def test_tempo_catchup_accelerates_when_playback_queue_builds_up(self):
        dev = await self.open(duplex=True, voice='Kore', engine='fast')
        dev.queued_seconds = lambda: 7.5  # Triggers 1.14x catch-up.
        chunk = bytes(48000)  # 1.0 second @ 24 kHz
        self.call._play(self.call.generation, chunk)
        # 1.14x WSOLA output is noticeably shorter than raw 1.0s input.
        self.assertGreater(len(dev.output), 0)
        self.assertLess(len(dev.output), int(len(chunk) * 0.94))
        self.call.stop()
        await self.task


if __name__ == '__main__':
    unittest.main()
