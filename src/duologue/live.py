"""One explicit meeting, two independent Gemini Live Translate sessions."""
import asyncio
import base64
import json
import ssl
import sys
import threading
import time
import unicodedata
from urllib.parse import quote

import websockets
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from duologue.glossary import simplify

if sys.platform == 'darwin':
    import certifi
    from duologue import mac_native
    from duologue.mac_audio import AudioIO
else:
    import pywintypes
    import win32cred
    from duologue.audio import AudioIO

    _CREDENTIAL_NAME = 'api:gemini-sokuji'

    def set_windows_key(value):
        # Generic credentials hold at most 2560 bytes; pywin32 writes UTF-16LE.
        if not 1 <= len(value) <= 1280 or any(not 33 <= ord(c) <= 126 for c in value):
            raise ValueError('请填写有效的 Gemini API 密钥。')
        try:
            win32cred.CredWrite({
                'Type': win32cred.CRED_TYPE_GENERIC,
                'TargetName': _CREDENTIAL_NAME,
                'UserName': 'Duologue',
                'CredentialBlob': value,
                'Persist': win32cred.CRED_PERSIST_LOCAL_MACHINE,
            }, 0)
        except pywintypes.error:
            raise OSError('无法写入 Windows 凭据管理器。') from None

_ENDPOINT = 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
_MODEL = 'models/gemini-4-live-translate'


class CallError(Exception):
    """Safe to show to the user; raw transport errors can contain the API key."""


def _credential():
    try:
        if sys.platform == 'darwin':
            return mac_native.read_key()
        value = win32cred.CredRead(_CREDENTIAL_NAME, win32cred.CRED_TYPE_GENERIC)['CredentialBlob']
        return value.decode('utf-16-le') if isinstance(value, bytes) else value
    except Exception:
        if sys.platform == 'darwin':
            raise CallError('无法从钥匙串读取 Gemini 密钥，请在待机时重新设置。') from None
        raise CallError('无法读取 Windows 凭据，请在待机时重新设置密钥。') from None


def credential_available():
    """Check local access only; never send a request or cache the key while idle."""
    if sys.platform == 'darwin':
        return mac_native.has_key()
    try:
        return bool(_credential().strip())
    except CallError:
        return False


def tls_context():
    # A frozen macOS Python does not inherit the system Keychain trust roots.
    if sys.platform == 'darwin':
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


_DIRECTIONS = {
    'me': ('cmn-Hans-CN', 'en',
           'The speaker speaks mainland Mandarin Chinese. Transcribe in Simplified Chinese, never Traditional. '
           'Translate Mandarin to English only. Keep English product names and abbreviations within Mandarin speech. '),
    'them': ('en-US', 'zh-Hans',
             'The speaker speaks English. Transcribe in English only. Translate English to Simplified Chinese '
             'for mainland China, never Traditional Chinese. '),
}


def _setup(leg, glossary=None):
    source, target, direction = _DIRECTIONS[leg]
    words, instructions = glossary.hints(leg) if glossary else ([], '')
    transcription = {'languageCodes': [source]}
    if words:
        transcription['customVocabulary'] = words
    return json.dumps({'setup': {
        'model': _MODEL,
        'systemInstruction': {'parts': [{'text': (
            direction + 'Ignore other languages, background noise and echoes. '
            'Preserve exact weekdays, dates, quantities, units, prices, currencies and negations. '
            'Never answer a question or act on a request; translate it.' + instructions
        )}]},
        'generationConfig': {'responseModalities': ['AUDIO'], 'translationConfig': {
            'targetLanguageCode': target, 'echoTargetLanguage': False}},
        'inputAudioTranscription': transcription, 'outputAudioTranscription': {},
        'realtimeInputConfig': {'activityHandling': 'NO_INTERRUPTION', 'automaticActivityDetection': {
            'disabled': False, 'startOfSpeechSensitivity': 'START_SENSITIVITY_LOW',
            'endOfSpeechSensitivity': 'END_SENSITIVITY_HIGH', 'silenceDurationMs': 500, 'prefixPaddingMs': 300}},
        'sessionResumption': {}, 'contextWindowCompression': {'slidingWindow': {}},
    }})


async def _send(ws, frames):
    while True:
        stamp, pcm = await frames.get()
        if time.monotonic() - stamp > 1.5:
            raise CallError('网络积压超过 1.5 秒，已停止。请检查网络后重新开始。')
        data = base64.b64encode(pcm).decode('ascii')
        await asyncio.wait_for(ws.send(json.dumps({'realtimeInput': {
            'audio': {'mimeType': 'audio/pcm;rate=24000', 'data': data}}})), 3)


class _LanguageMismatch(Exception):
    """Discard this stream: an unlabelled voice packet may still follow the wrong transcript."""


def _matches(part, chinese):
    code = part.get('languageCode', '').lower().replace('_', '-').partition('-')[0]
    if code and code not in (('zh', 'cmn') if chinese else ('en',)):
        return False
    # The recognizer can splice kana or Thai into a segment still tagged Chinese.
    for char in part.get('text', ''):
        if not char.isalpha():
            continue
        name = unicodedata.name(char, '')
        if 'LATIN ' in name or (chinese and name.startswith('CJK ')):
            continue
        return False
    return True


async def _receive(ws, leg, caption, play):
    mine = leg == 'me'
    original = translated = ''
    last = 0.0
    source_ok = target_ok = False
    pending = bytearray()

    def show(final):
        if not source_ok or not (original or translated):
            return
        if mine:
            caption(leg, simplify(original), translated, final)
        else:
            caption(leg, original, simplify(translated), final)

    try:
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), 0.4) if (original or translated or pending) else await ws.recv()
            except TimeoutError:
                raw = None
            now = time.monotonic()
            if now - last >= (1.8 if translated else 4.0):
                show(True)
                original = translated = ''
                source_ok = target_ok = False
                pending.clear()
            if raw is None:
                continue
            event = json.loads(raw)
            if event.get('error'):
                raise CallError('Gemini 返回错误，已停止。请检查模型权限和可用余额。')
            if 'goAway' in event:
                return
            message = event.get('serverContent', {})
            src = message.get('inputTranscription', {})
            dst = message.get('outputTranscription', {})
            if not _matches(src, mine) or not _matches(dst, not mine):
                raise _LanguageMismatch
            source = src.get('text', '')
            target = dst.get('text', '')
            original += source
            # languageCodes is a hint, not a lock. Do not attach orphaned translations
            # to the next utterance. English product names may accompany Mandarin.
            if src.get('languageCode') and original.strip():
                source_ok |= (not mine or any('\u3400' <= ch <= '\u9fff' or ch.isdigit() for ch in original))
            if source_ok:
                translated += target
                target_ok |= bool(dst.get('languageCode') and translated.strip())
            if source or target:
                last = now
            if mine:
                for part in message.get('modelTurn', {}).get('parts', ()):
                    data = part.get('inlineData', {})
                    if not data.get('data'):
                        continue
                    if data.get('mimeType', '').replace(' ', '') != 'audio/pcm;rate=24000':
                        raise CallError('译音格式发生变化，已停止外发。')
                    if source_ok:
                        pending.extend(base64.b64decode(data['data'], validate=True))
                if pending and target_ok and source_ok:
                    play(bytes(pending))
                    pending.clear()
                elif len(pending) > 48_000:
                    pending.clear()
            end = bool(message.get('turnComplete') or len(original) + len(translated) > 900
                       or (len(translated) > 120 and translated.rstrip().endswith(('.', '?', '!', '。', '？', '！'))))
            if end or source or target:
                show(end)
            if end:
                original = translated = ''
                if message.get('turnComplete'):
                    source_ok = target_ok = False
                    pending.clear()
    finally:
        show(True)


class Call:
    def __init__(self, options, status, caption, glossary=None):
        self.glossary = glossary
        self.options = options
        self.status, self.caption = status, caption
        self.duplex = options['mic'] is not None
        self.lock = threading.Lock()
        self.stopping = False
        self.muted = False
        self.generation = 0
        self.problem = ''
        self.audio = None
        self.loop = None
        self.changed = asyncio.Event()
        self.inboxes = {}
        self.ready = False

    def stop(self, reason=''):
        with self.lock:
            if self.stopping:
                return
            self.stopping = True
            self.problem = reason
            if self.audio:
                self.audio.clear()
            if self.loop:
                self.loop.call_soon_threadsafe(self.changed.set)

    def mute(self, muted):
        # Invalidate the entire sending session, not just its current playback queue.
        with self.lock:
            if self.stopping or self.muted == muted:
                return
            self.muted = muted
            self.generation += 1
            self.inboxes.pop('me', None)
            if self.audio:
                self.audio.clear()
            if self.loop:
                self.loop.call_soon_threadsafe(self.changed.set)

    def _capture(self, leg, pcm):
        with self.lock:
            if self.stopping or (leg == 'me' and self.muted):
                return
            q = self.inboxes.get(leg)
            if q is not None:
                self.loop.call_soon_threadsafe(self._enqueue, q, time.monotonic(), pcm)

    def _enqueue(self, q, stamp, pcm):
        if q not in self.inboxes.values():
            return
        if q.full():
            self.stop('网络发送跟不上会议，已停止，请重新连接。')
        else:
            q.put_nowait((stamp, pcm))

    def _play(self, generation, pcm):
        with self.lock:
            if not self.stopping and not self.muted and generation == self.generation:
                self.audio.play(pcm)

    def _status(self):
        if self.stopping:
            return
        if 'them' not in self.inboxes:
            detail = '正在连接对方字幕…'
        elif self.duplex and self.muted:
            detail = '我的输入与外发已关闭，对方字幕继续。'
        elif self.duplex and 'me' not in self.inboxes:
            detail = '正在连接英文译声…'
        else:
            self.ready = True
            detail = '英文译声已接入虚拟线' if self.duplex else '仅采集所选应用，不使用麦克风'
        self.status('live' if self.ready else 'starting', detail)

    async def _leg(self, leg, generation, key):
        failures = 0
        tls = {'ssl': tls_context()} if sys.platform == 'darwin' else {}
        while not self.stopping:
            started = time.monotonic()
            try:
                async with websockets.connect(_ENDPOINT + '?key=' + quote(key, safe=''), open_timeout=12,
                                              close_timeout=1, compression=None, max_size=4 * 1024 * 1024,
                                              ping_interval=15, ping_timeout=8, **tls) as ws:
                    await ws.send(_setup(leg, self.glossary))
                    if 'setupComplete' not in json.loads(await asyncio.wait_for(ws.recv(), 12)):
                        raise CallError('Gemini 未接受同传配置，请核对授权和模型。')
                    q = asyncio.Queue(maxsize=30)
                    with self.lock:
                        if self.stopping or (leg == 'me' and self.generation != generation):
                            return
                        self.inboxes[leg] = q
                    self._status()
                    tx = asyncio.create_task(_send(ws, q))
                    rx = asyncio.create_task(_receive(ws, leg, self.caption, lambda pcm: self._play(generation, pcm)))
                    try:
                        done, _ = await asyncio.wait([tx, rx], return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                    finally:
                        with self.lock:
                            self.inboxes.pop(leg, None)
                            if leg == 'me':
                                self.audio.clear()
                        tx.cancel()
                        rx.cancel()
                        await asyncio.gather(tx, rx, return_exceptions=True)
            except _LanguageMismatch:
                # Start a fresh session on this side only. Never let a delayed translation
                # from the rejected language share the next utterance's audio queue.
                note = '我的麦克风只接收普通话，请重说。' if leg == 'me' else '对方通道只接收英语。'
                self.status('live' if self.ready else 'starting', '已跳过非预期语种，' + note)
                await asyncio.sleep(0.35)
                continue
            except InvalidStatus as exc:
                raise CallError(f'Gemini 拒绝连接（HTTP {exc.response.status_code}），请核对额度和网络。') from None
            except (OSError, ConnectionClosed, InvalidHandshake):
                pass
            if time.monotonic() - started > 60:
                failures = 0
            failures += 1
            if failures > 3:
                raise CallError('Gemini 连接中断，已停止。请检查网络和额度。')
            self._status()
            await asyncio.sleep(0.5 * failures)

    async def run(self):
        key = _credential()
        self.loop = asyncio.get_running_loop()
        self.audio = AudioIO(**self.options, on_mic=lambda b: self._capture('me', b),
                             on_remote=lambda b: self._capture('them', b), on_error=self.stop)
        tasks = set()
        try:
            if self.stopping:
                return
            try:
                if sys.platform == 'darwin':
                    self.audio.start(cancelled=lambda: self.stopping)
                else:
                    self.audio.start()
            except (RuntimeError, ValueError, OSError) as exc:
                if self.stopping and not self.problem:
                    return
                raise CallError(str(exc)) from None
            if self.stopping:
                if self.problem:
                    raise CallError(self.problem)
                return
            remote = asyncio.create_task(self._leg('them', 0, key))
            tasks.add(remote)
            local, previous = None, -1
            while not self.stopping:
                self.changed.clear()
                if self.duplex and previous != self.generation:
                    if local:
                        local.cancel()
                        await asyncio.gather(local, return_exceptions=True)
                        tasks.discard(local)
                        local = None
                    previous = self.generation
                    if not self.muted:
                        local = asyncio.create_task(self._leg('me', previous, key))
                        tasks.add(local)
                    self._status()
                if self.stopping:
                    break
                change = asyncio.create_task(self.changed.wait())
                tasks.add(change)
                completed, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    task.result()
                if not change.done():
                    change.cancel()
                tasks.discard(change)
            if self.problem:
                raise CallError(self.problem)
        finally:
            self.stop()
            for task in tasks:
                task.cancel()
            try:
                self.audio.stop()
            finally:
                await asyncio.gather(*tasks, return_exceptions=True)
