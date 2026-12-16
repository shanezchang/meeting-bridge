"""No microphone, cable, network or real key needed for the default tests."""
import asyncio
import base64
import json
import os
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from duologue import live
from duologue.glossary import Glossary, Term

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'src' / 'duologue' / 'samples'
BOTH = {'mic': 'test mic', 'meeting': 'test meeting', 'cable': 'test cable'}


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
        out = self.sent[0]['setup']['generationConfig']['translationConfig']['targetLanguageCode']
        if source is None:
            source = ('zh-Hans', '價格') if out == 'en' else ('en-US', 'Price')
        self.frame(modelTurn={'parts': [{'inlineData': data}]},
                   inputTranscription={'languageCode': source[0], 'text': source[1]},
                   outputTranscription={'text': text, 'languageCode': target or out}, turnComplete=True)


async def until(predicate, seconds=3):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(.01)


class TestCalls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sockets = []
        self.lines = []
        self.enterContext(patch.object(live, 'AudioIO', TestDevices))
        self.enterContext(patch.object(live, '_credential', lambda: 'test'))
        self.enterContext(patch.object(live.websockets, 'connect', self.connect))

    def connect(self, *args, **kwargs):
        s = Socket()
        self.sockets.append(s)
        return s

    async def open(self, duplex=True, glossary=None):
        opts = BOTH if duplex else dict(BOTH, mic=None, cable=None)
        self.call = live.Call(opts, lambda *_: None, lambda *line: self.lines.append(line), glossary)
        self.task = asyncio.create_task(self.call.run())
        await until(lambda: self.call.ready)
        return self.call.audio

    async def test_only_english_reaches_cable(self):
        dev = await self.open()
        dev.mic(b'original')
        dev.remote(b'caller')
        await until(lambda: all(len(ws.sent) == 2 for ws in self.sockets))
        for ws in self.sockets:
            config = ws.sent[0]['setup']['generationConfig']['translationConfig']
            self.assertFalse(config['echoTargetLanguage'])
            mine = config['targetLanguageCode'] == 'en'
            chunk = ws.sent[1]['realtimeInput']['audio']['data']
            self.assertEqual(base64.b64decode(chunk), b'original' if mine else b'caller')
            ws.answer(b'english!' if mine else b'chinese!', 'price' if mine else '价格')
        await until(lambda: len(self.lines) == 2)
        self.assertEqual(dev.output, b'english!')
        self.call.mute(True)
        self.assertFalse(dev.output)
        await until(lambda: any(s.closed for s in self.sockets))
        self.call.mute(False)
        await until(lambda: len(self.sockets) == 3 and 'me' in self.call.inboxes)
        self.call._play(0, b'late')
        self.assertFalse(dev.output)
        self.call.stop()
        await self.task
        self.assertTrue(dev.stopped and all(s.closed for s in self.sockets))

    async def test_directional_recognition_and_simplified_chinese(self):
        dev = await self.open()
        for ws in self.sockets:
            setup = ws.sent[0]['setup']
            dest = setup['generationConfig']['translationConfig']['targetLanguageCode']
            hint = 'cmn-Hans-CN' if dest == 'en' else 'en-US'
            self.assertEqual(setup['inputAudioTranscription']['languageCodes'], [hint])
            if dest == 'en':
                ws.answer(b'good', 'We use AI.', source=('zh-Hant', '我們用 AI。'))
            else:
                ws.answer(b'mute', '運費是 15 美元。', source=('en-GB', 'Shipping is $15.'))
        await until(lambda: len(self.lines) == 2)
        self.assertIn(('me', '我们用 AI。', 'We use AI.', True), self.lines)
        self.assertIn(('them', 'Shipping is $15.', '运费是 15 美元。', True), self.lines)
        self.assertEqual(dev.output, b'good')
        self.call.stop()
        await self.task

    async def test_glossary_is_directional_and_kept_on_reconnect(self):
        book = Glossary([Term('星澜科技', 'Blueport Labs'),
                         Term('未启用', 'Disabled', enabled=False)])
        dev = await self.open(glossary=book)
        for ws in self.sockets:
            setup = ws.sent[0]['setup']
            mine = setup['generationConfig']['translationConfig']['targetLanguageCode'] == 'en'
            pair = ['星澜科技', 'Blueport Labs'] if mine else ['Blueport Labs', '星澜科技']
            self.assertEqual(setup['inputAudioTranscription']['customVocabulary'], pair[:1])
            self.assertIn(json.dumps(pair, ensure_ascii=False, separators=(',', ':')), setup['systemInstruction']['parts'][0]['text'])
            for local_only in ('未启用', 'Disabled', '星岚科技', 'Blue Port Labs'):
                self.assertNotIn(local_only, str(setup))
            if mine:
                ws.frame(inputTranscription={'languageCode': 'zh-Hans', 'text': '我是星'})
                ws.answer(b'voice!', 'Blue Port Labs', source=('zh-Hans', '岚科技'))
            else:
                ws.answer(b'ignored', '星嵐科技', source=('en-US', 'Blue Port Labs'))
        await until(lambda: sum(end for *_, end in self.lines) == 2)
        # Glossary hints must not make the displayed translation differ from the voice.
        self.assertIn(('me', '我是星岚科技', 'Blue Port Labs', True), self.lines)
        self.assertIn(('them', 'Blue Port Labs', '星岚科技', True), self.lines)
        self.assertEqual(dev.output, b'voice!')
        self.call.mute(True)
        await until(lambda: any(ws.closed for ws in self.sockets))
        self.call.mute(False)
        await until(lambda: len(self.sockets) == 3 and self.sockets[-1].sent)
        self.assertEqual(self.sockets[-1].sent[0], json.loads(live._setup('me', book)))
        self.call.stop()
        await self.task

    async def test_wrong_input_cannot_leak_english_audio(self):
        dev = await self.open()
        mine = next(s for s in self.sockets if s.sent[0]['setup']['generationConfig']['translationConfig']['targetLanguageCode'] == 'en')
        mine.answer(b'bad!', 'Japan Financial News', source=('ja', '日本財経通信'))
        await until(lambda: mine.closed)
        self.assertEqual(self.lines, [])
        self.assertFalse(dev.output)
        await until(lambda: len(self.sockets) == 3 and 'me' in self.call.inboxes)
        self.assertFalse(self.sockets[0].closed)
        self.sockets[-1].answer(b'good', 'Hello', source=('cmn-Hans-CN', '你好'))
        await until(lambda: dev.output)
        self.assertEqual(dev.output, b'good')
        self.call.stop()
        await self.task

    async def test_reject_wrong_script_or_language_and_untagged_audio(self):
        for leg, src, dst in [('me', ('zh-Hans', '我あ正在测试'), ('en', 'Testing')),
                              ('me', ('th', 'อันนี้'), ('en', 'This')),
                              ('them', ('zh-Hans', '测试'), ('zh-Hans', '测试')),
                              ('them', ('fr', 'merci'), ('zh-Hans', '谢谢')),
                              ('me', ('zh-Hans', '对'), ('ja', 'はい'))]:
            ws = Socket()
            await ws.recv()
            pcm = {'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': 'YWI='}}]}
            ws.frame(modelTurn=pcm)
            ws.frame(inputTranscription={'languageCode': src[0], 'text': src[1]},
                     outputTranscription={'languageCode': dst[0], 'text': dst[1]}, modelTurn=pcm)
            with self.assertRaises(live._LanguageMismatch):
                await asyncio.wait_for(live._receive(ws, leg, lambda *a: self.lines.append(a), self.fail), .6)
            self.assertEqual(self.lines, [])

    async def test_audio_waits_for_english_translation_and_resets_after_turn(self):
        ws = Socket()
        await ws.recv()
        pcm = {'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': 'YWI='}}]}
        out = []
        task = asyncio.create_task(live._receive(ws, 'me', lambda *line: self.lines.append(line), out.append))
        ws.frame(inputTranscription={'languageCode': 'zh-Hans', 'text': '會議'}, modelTurn=pcm)
        await until(lambda: len(self.lines) == 1)
        self.assertFalse(out)
        ws.frame(outputTranscription={'languageCode': 'en', 'text': 'Meeting.'}, turnComplete=True)
        ws.frame(modelTurn=pcm)
        ws.frames.put_nowait(json.dumps({'goAway': {}}))
        await task
        self.assertEqual(out, [b'ab'])
        self.assertEqual(self.lines[-1], ('me', '会议', 'Meeting.', True))

    async def test_caption_only_and_process_exit(self):
        dev = await self.open(False)
        self.assertEqual(len(self.sockets), 1)
        self.sockets[0].answer(b'not sent', '样本')
        await until(lambda: self.lines)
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


@unittest.skipUnless(os.getenv('BRIDGE_TEST_GEMINI') == '1', 'Explicit paid synthetic API check')
class TestLiveModel(unittest.IsolatedAsyncioTestCase):
    async def test_real_duplex_with_fixture_devices(self):
        self.enterContext(patch.object(live, 'AudioIO', TestDevices))
        captions = {'me': [], 'them': []}
        def record(side, src, trg, end):
            if end:
                captions[side].append(trg)
        call = live.Call(BOTH, lambda *_: None, record)
        task = asyncio.create_task(call.run())
        try:
            await until(lambda: call.ready or task.done(), 30)
            if task.done():
                await task
                self.fail('Not connected')
            zh = ROOT.parent / 'sokuji-research/gemini-test-20261215-154657/zh-source.wav'
            en = SAMPLES / 'en-source.wav'
            with wave.open(str(zh)) as mic, wave.open(str(en)) as remote:
                for _ in range(350):
                    call.audio.mic(mic.readframes(1200).ljust(2400, b'\0'))
                    call.audio.remote(remote.readframes(1200).ljust(2400, b'\0'))
                    await asyncio.sleep(.05)
            self.assertGreater(len(call.audio.output), 48_000)
            self.assertRegex(''.join(captions['me']), '[a-zA-Z]')
            self.assertRegex(''.join(captions['them']), '[一-龥]')
            print('Synthetic captions:', captions, 'translated PCM bytes:', len(call.audio.output))
        finally:
            call.stop()
            await task


@unittest.skipUnless(os.getenv('BRIDGE_TEST_PROCESS') == '1', 'Explicit Gemini, UI and headphone loopback test')
class TestDesktop(unittest.TestCase):
    def test_process_to_chinese_captions(self):
        import subprocess
        import sys
        import time
        from duologue import audio, main

        playback = '''
from array import array
import sys, wave, time
sys.path.insert(0, sys.argv[1] + '/Lib/site-packages')
import sounddevice as sd
idx, = [d['index'] for d in sd.query_devices() if d['max_output_channels'] and
        'ROG Delta Origin' in d['name'] and sd.query_hostapis(d['hostapi'])['name'] == 'Windows WASAPI']
with sd.RawOutputStream(device=idx, samplerate=24000, channels=1, dtype='int16', extra_settings=sd.WasapiSettings(auto_convert=True)) as out:
    out.write(bytes(4800))
    print('ready', flush=True)
    if sys.stdin.buffer.read(1) == b'x':
        with wave.open(sys.argv[2], 'rb') as f:
            while chunk := f.readframes(1200):
                out.write(array('h', (v // 12 for v in array('h', chunk))).tobytes())
        for _ in range(120):
            out.write(bytes(2400))
    sys.stdin.buffer.read(1)
'''
        app = main.QApplication.instance() or main.QApplication([])
        window = main.Window()
        ctl = main.Controller(window)

        def pump(condition, timeout):
            deadline = time.monotonic() + timeout
            while not condition():
                app.processEvents()
                if time.monotonic() > deadline:
                    self.fail(window.status.text() + ': ' + window.detail.text())
                time.sleep(.015)

        proc = subprocess.Popen([sys._base_executable, '-I', '-B', '-c', playback, sys.prefix,
                                 str(SAMPLES / 'en-source.wav')], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), b'ready')
            app.processEvents()
            ctl.refresh()
            window.subtitles.click()
            token = audio._token(audio.psutil.Process(proc.pid))
            pump(lambda: window.meeting.findData(token) > 0, 8)
            idx = window.meeting.findData(token)
            window.meeting.setCurrentIndex(idx)
            window.primary.click()
            pump(lambda: ctl.worker and ctl.worker.call.ready, 25)
            self.assertFalse(ctl.worker.call.duplex)
            proc.stdin.write(b'x')
            proc.stdin.flush()
            pump(lambda: '运费' in window.transcript.toPlainText(), 20)
            text = window.transcript.toPlainText()
            self.assertIn('样品', text)
            print('Real process capture in Qt:', text)
            window.primary.click()
            pump(lambda: ctl.worker is None, 6)
            self.assertEqual(window._state, 'idle')
        finally:
            ctl.shutdown()
            window.close()
            proc.communicate(timeout=18)


if __name__ == '__main__':
    unittest.main()
