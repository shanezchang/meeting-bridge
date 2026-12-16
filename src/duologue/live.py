"""One explicit meeting, two independent Gemini Live Translate sessions."""
import asyncio
import base64
import json
import ssl
import sys
import threading
import time
import unicodedata
from contextlib import asynccontextmanager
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


def _setup(leg, glossary=None, handle=None):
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
        'sessionResumption': {'handle': handle} if handle else {},
        'contextWindowCompression': {'slidingWindow': {}},
    }})


@asynccontextmanager
async def _session(key, leg, glossary, handle=None):
    # No speechConfig: Live Translate mirrors the current speaker, not a saved voice ID.
    tls = {'ssl': tls_context()} if sys.platform == 'darwin' else {}
    async with websockets.connect(_ENDPOINT + '?key=' + quote(key, safe=''), open_timeout=12,
                                  close_timeout=1, compression=None, max_size=4 * 1024 * 1024,
                                  ping_interval=15, ping_timeout=8, **tls) as ws:
        await ws.send(_setup(leg, glossary, handle))
        if 'setupComplete' not in json.loads(await asyncio.wait_for(ws.recv(), 12)):
            raise CallError('Gemini 未接受同传配置，请核对授权和模型。')
        yield ws


async def check_connection(cancel):
    """Explicit preflight only. Verify setup without sending any media or glossary."""
    async def connect():
        if not cancel.is_set():
            key = _credential()
            if not cancel.is_set():
                async with _session(key, 'them', None):
                    pass

    task = asyncio.create_task(connect())
    try:
        async with asyncio.timeout(15):
            while not task.done():
                if cancel.is_set():
                    return
                await asyncio.wait([task], timeout=.1)
            task.result()
    except InvalidStatus as exc:
        raise CallError(f'Gemini 拒绝连接（HTTP {exc.response.status_code}），请核对密钥和模型权限。') from None
    except CallError:
        raise
    except Exception:
        raise CallError('无法连接 Gemini，请检查网络和密钥后重试。') from None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _send_frame(ws, pcm):
    data = base64.b64encode(pcm).decode('ascii')
    await asyncio.wait_for(ws.send(json.dumps({'realtimeInput': {
        'audio': {'mimeType': 'audio/pcm;rate=24000', 'data': data}}})), 3)


async def _send(ws, frames):
    while True:
        stamp, pcm = await frames.get()
        if time.monotonic() - stamp > 1.5:
            raise CallError('网络积压超过 1.5 秒，已停止。请检查网络后重新开始。')
        await _send_frame(ws, pcm)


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


_PENDING_SECONDS = 3
_PCM_PER_SECOND = 24_000 * 2


async def _receive(ws, leg, caption, play, *, on_gap=None, on_interrupt=None, on_resume=None):
    mine = leg == 'me'
    original = translated = ''
    last_text = last_audio = pending_since = rotate_by = None
    source_ok = target_ok = dropped = played = False
    pending = bytearray()

    def show(final):
        nonlocal original, translated
        if source_ok and (original or translated):
            if mine:
                caption(leg, simplify(original), translated, final)
            else:
                caption(leg, original, simplify(translated), final)
        if final:
            original = translated = ''

    def discard(reason):
        nonlocal dropped
        pending.clear()
        if not dropped and on_gap:
            on_gap(reason)
        dropped = True

    def finish_turn():
        nonlocal source_ok, target_ok, last_text, last_audio, pending_since, dropped, played
        show(True)
        if mine and (pending or (source_ok and not played)):
            discard('本句没有完整的英文译音，请重说。')
        source_ok = target_ok = dropped = played = False
        last_text = last_audio = pending_since = None

    try:
        while True:
            active = last_text is not None or last_audio is not None
            try:
                raw = await asyncio.wait_for(ws.recv(), .25) if active or rotate_by else await ws.recv()
            except TimeoutError:
                raw = None
            now = time.monotonic()
            if pending and now - pending_since > _PENDING_SECONDS:
                discard('英文确认超时，已跳过本句译音，请重说。')
            # A caption may be final while audio for that same turn is still arriving.
            if active:
                quiet = 1.8 if target_ok and (not mine or played) else 4.0
                if now - max(t for t in (last_text, last_audio) if t is not None) >= quiet:
                    finish_turn()
                elif source_ok and translated and now - last_text >= 1.8:
                    show(True)
            if rotate_by is not None and (now >= rotate_by or (last_text is None and last_audio is None)):
                if last_text is not None or last_audio is not None:
                    discard('连接切换时译音可能不完整，请重说。' if mine else '连接切换时字幕可能不完整。')
                return
            if raw is None:
                continue
            event = json.loads(raw)
            if event.get('error'):
                raise CallError('Gemini 返回错误，已停止。请检查模型权限和可用余额。')
            if on_resume and 'sessionResumptionUpdate' in event:
                update = event['sessionResumptionUpdate']
                handle = update.get('newHandle') if update.get('resumable') is True else None
                on_resume(handle if isinstance(handle, str) and handle else None)
            if 'goAway' in event:
                # Live Translate rotates its transport itself. For an announced close,
                # finish the current turn if possible, leaving time for the next handshake.
                try:
                    left = float(str(event['goAway'].get('timeLeft', '')).removesuffix('s'))
                except ValueError:
                    left = 0
                if left <= 3 or (last_text is None and last_audio is None):
                    if pending:
                        discard('连接切换时译音未送出，请重说。')
                    return
                rotate_by = now + min(left - 3, 8)
                continue
            message = event.get('serverContent')
            if not message:
                continue
            if message.get('interrupted'):
                if mine:
                    if on_interrupt:
                        on_interrupt()
                    discard('译音被中断，请重说。')
                finish_turn()
                continue
            src = message.get('inputTranscription', {})
            dst = message.get('outputTranscription', {})
            if not _matches(src, mine) or not _matches(dst, not mine):
                raise _LanguageMismatch
            source, target = src.get('text', ''), dst.get('text', '')
            # After a soft caption boundary, only the audio tail may reuse the
            # old language checks. A new utterance needs its own confirmation.
            if source.strip() and source_ok and not original.strip():
                finish_turn()
            original += source
            if src.get('languageCode') and original.strip():
                source_ok |= not mine or any('\u3400' <= ch <= '\u9fff' or ch.isdigit() for ch in original)
            if original.strip() or source_ok:
                translated += target
                target_ok |= bool(dst.get('languageCode') and translated.strip())
            if source or target:
                last_text = now
            if mine:
                for part in message.get('modelTurn', {}).get('parts', ()):
                    data = part.get('inlineData', {})
                    if not data.get('data'):
                        continue
                    if data.get('mimeType', '').replace(' ', '') != 'audio/pcm;rate=24000':
                        raise CallError('译音格式发生变化，已停止外发。')
                    if not (original.strip() or source_ok):
                        # An unanchored packet must not be queued for (or cancel) the next speaker turn.
                        if last_audio is None and on_gap:
                            on_gap('已跳过来源未确认的音频，若刚才有发言请重说。')
                        last_audio = now
                        continue
                    last_audio = now
                    if dropped:
                        continue
                    pcm = base64.b64decode(data['data'], validate=True)
                    if not pending:
                        pending_since = now
                    if not (source_ok and target_ok) and len(pending) + len(pcm) > _PCM_PER_SECOND * _PENDING_SECONDS:
                        discard('英文译音等待过长，已跳过本句，请重说。')
                    else:
                        pending.extend(pcm)
                if pending and source_ok and target_ok:
                    if play(bytes(pending)) is False:
                        discard('译音播放积压，本句可能不完整，请重说。')
                    else:
                        played = True
                    pending.clear()
            if message.get('turnComplete'):
                finish_turn()
                if rotate_by is not None:
                    return
            elif source or target:
                split = len(original) + len(translated) > 900 or (
                    len(translated) > 120 and translated.rstrip().endswith(('.', '?', '!', '。', '？', '！')))
                show(split)
    finally:
        show(True)


class Call:
    def __init__(self, options, status, caption, glossary=None, *, routes=None):
        self.glossary = glossary
        self.options = options
        self.status, self.caption, self.routes = status, caption, routes
        self.connected_once = set()
        self.started = False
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
            self.connected_once.discard('me')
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
                if self.audio.play(pcm) is False:
                    self.audio.clear()
                    return False

    def _status(self, warning=''):
        if self.stopping:
            return

        def label(leg):
            if leg in self.inboxes:
                return '已连接'
            return '重连中' if leg in self.connected_once else '连接中'

        incoming = label('them')
        outgoing = ('已暂停' if self.muted else label('me')) if self.duplex else ''
        self.ready = 'them' in self.inboxes and (not self.duplex or self.muted or 'me' in self.inboxes)
        self.started |= self.ready
        detail = f'对方字幕 {incoming}'
        if outgoing:
            detail += f'  /  我的译音 {outgoing}'
        self.status('live' if self.started else 'starting', detail)
        if self.routes:
            self.routes(incoming, outgoing, warning)

    async def _leg(self, leg, generation, key):
        mine = leg == 'me'
        failures = mismatches = 0
        handle = None
        recovered = ''

        def caption(side, source, text, final):
            nonlocal mismatches
            if source.strip() and text.strip():
                mismatches = 0
            self.caption(side, source, text, final)

        def update_handle(value):
            nonlocal handle
            handle = value

        def gap(message):
            if not mine or (not self.muted and self.generation == generation):
                self._status(message)

        while not self.stopping:
            started = time.monotonic()
            # Handles never cross directions or mute generations. Try each only once.
            resume, handle = handle, None
            opened = rotating = False
            try:
                async with _session(key, leg, self.glossary, resume) as ws:
                    opened = True
                    q = asyncio.Queue(maxsize=30)
                    with self.lock:
                        if self.stopping or (mine and self.generation != generation):
                            return
                        self.inboxes[leg] = q
                        self.connected_once.add(leg)
                    self._status(recovered)
                    recovered = ''
                    tx = asyncio.create_task(_send(ws, q))
                    rx = asyncio.create_task(_receive(
                        ws, leg, caption, lambda pcm: self._play(generation, pcm),
                        on_gap=gap, on_interrupt=self.audio.clear, on_resume=update_handle))
                    try:
                        done, _ = await asyncio.wait([tx, rx], return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                        rotating = rx in done
                    finally:
                        with self.lock:
                            self.inboxes.pop(leg, None)
                            if mine and not rotating:
                                self.audio.clear()
                        # Never replay queued speech into a replacement session.
                        tx.cancel()
                        rx.cancel()
                        if not self.stopping and (not mine or generation == self.generation):
                            self._status()
                        await asyncio.gather(tx, rx, return_exceptions=True)
            except _LanguageMismatch:
                handle = None
                mismatches += 1
                if mismatches > 3:
                    raise CallError('连续多次识别到错误语种，已停止。请检查麦克风和会议来源。') from None
                gap('我的麦克风只接收普通话，请重说。' if mine else '已跳过非英语内容，正在恢复字幕。')
                await asyncio.sleep(.35 * mismatches)
                continue
            except InvalidStatus as exc:
                if not (resume and not opened and exc.response.status_code == 400):
                    raise CallError(f'Gemini 拒绝连接（HTTP {exc.response.status_code}），请核对额度和网络。') from None
            except CallError:
                if not resume or opened:
                    raise
            except (OSError, ConnectionClosed, InvalidHandshake):
                pass
            if self.stopping or (mine and generation != self.generation):
                return
            if leg in self.connected_once:
                recovered = ('英文译音已恢复。重连期间若有发言，请重说。' if mine else
                             '对方字幕已恢复，重连期间可能有遗漏。')
            if time.monotonic() - started > 60:
                failures = 0
            failures += 1
            if failures > 3:
                raise CallError('Gemini 连接中断，已停止。请检查网络和额度。')
            self._status()
            if not rotating and not (resume and not opened):
                await asyncio.sleep(.5 * failures)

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
