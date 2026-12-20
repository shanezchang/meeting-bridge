"""One explicit meeting, two independent Gemini real-time translation legs.

Supports two outgoing (Mandarin -> English) engines:
- 'fast': Cleaned Gemini 4 Live Translate (16 kHz / 100 ms, locked voice,
  native continuous streaming without aggressive VAD or transcript-gated playback).
- 'smart': Cascaded Gemini Transcribe Live 1 -> Gemini 3.5 Flash-Lite (with
  rolling meeting context) -> Gemini 3.8 Flash-Lite TTS streaming.

Incoming (English -> Simplified Chinese) captions always use the high-accuracy
Transcribe Live 1 + Gemini 3.5 Flash-Lite streaming pipeline (better quality,
instant interim preview, 1,000-term custom vocabulary, ~6x lower cost).
"""
import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
import json
import re
import ssl
import sys
import threading
import time
import unicodedata
from urllib.parse import quote

import websockets
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from duologue.dsp import AudioPreprocessor, INPUT_RATE, TempoCatchup
from duologue.glossary import simplify
from duologue.http_stream import KeepAliveClient, StreamError, synthesize_speech, translate_text
from duologue.prefs import DEFAULT_ENGINE, DEFAULT_VOICE, VOICE_IDS, Settings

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
_TRANSLATE_MODEL = 'models/gemini-4-live-translate'
_TRANSCRIBE_MODEL = 'models/gemini-transcribe-live-1'
_MODEL = _TRANSLATE_MODEL  # backward-compatible alias

# Gemini Transcribe Live 1 has a 10-minute per-session limit; rotate cleanly at 8.5 min.
_TRANSCRIBE_ROTATE_SECONDS = 510.0


class CallError(Exception):
    """Safe to show to the user; raw transport errors can contain the API key."""


class _StreamDegraded(Exception):
    """Raised when repeated output corruption warrants a clean session reset."""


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
           'Translate spoken mainland Mandarin Chinese (including mixed English product names) '
           'into natural, concise, fluent spoken business English. '
           'Preserve exact weekdays, dates, quantities, units, prices, currencies and negations.'),
    'them': ('en-US', 'zh-Hans',
             'Translate spoken English into natural, concise Simplified Chinese for mainland China. '
             'Preserve exact weekdays, dates, quantities, units, prices, currencies and negations.'),
}


def _setup(leg, glossary=None, *, voice=DEFAULT_VOICE, meeting_context=''):
    """Build clean Gemini 4 Live Translate setup matching official continuous streaming spec."""
    source, target, direction = _DIRECTIONS[leg]
    words, instructions = glossary.hints(leg) if glossary else ([], '')
    transcription = {'languageCodes': [source]}
    if words:
        transcription['customVocabulary'] = words
    gen_config = {
        'responseModalities': ['AUDIO'],
        'translationConfig': {'targetLanguageCode': target, 'echoTargetLanguage': False},
    }
    clean = Settings(voice=voice, context=meeting_context).normalized()
    if leg == 'me' and clean.voice != 'auto' and clean.voice in VOICE_IDS:
        gen_config['speechConfig'] = {
            'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': clean.voice}}
        }
    ctx_note = f' Meeting background context: {clean.context}.' if clean.context else ''
    return json.dumps({'setup': {
        'model': _TRANSLATE_MODEL,
        'systemInstruction': {'parts': [{'text': direction + ctx_note + instructions}]},
        'generationConfig': gen_config,
        'inputAudioTranscription': transcription,
        'outputAudioTranscription': {},
    }})


def _setup_transcribe(leg, glossary=None):
    """Build Gemini Transcribe Live 1 setup for real-time ASR with interim streaming."""
    source = 'cmn-Hans-CN' if leg == 'me' else 'en-US'
    words, _ = glossary.hints(leg) if glossary else ([], '')
    transcription = {'languageCodes': [source], 'mode': 'VERBATIM'}
    if words:
        transcription['customVocabulary'] = words
    return json.dumps({'setup': {
        'model': _TRANSCRIBE_MODEL,
        'generationConfig': {'responseModalities': ['TEXT']},
        'inputAudioTranscription': transcription,
        'realtimeInputConfig': {
            'automaticActivityDetection': {
                'disabled': False,
                'startOfSpeechSensitivity': 'START_SENSITIVITY_HIGH',
                'prefixPaddingMs': 300,
                'silenceDurationMs': 550 if leg == 'me' else 500,
            }
        },
    }})


@asynccontextmanager
async def _open_ws(key, setup_payload):
    tls = {'ssl': tls_context()} if sys.platform == 'darwin' else {}
    async with websockets.connect(_ENDPOINT + '?key=' + quote(key, safe=''), open_timeout=12,
                                  close_timeout=1, compression=None, max_size=4 * 1024 * 1024,
                                  ping_interval=15, ping_timeout=8, **tls) as ws:
        await ws.send(setup_payload)
        if 'setupComplete' not in json.loads(await asyncio.wait_for(ws.recv(), 12)):
            raise CallError('Gemini 未接受同传配置，请核对授权和模型。')
        yield ws


@asynccontextmanager
async def _session(key, leg, glossary=None, *, voice=DEFAULT_VOICE, meeting_context=''):
    async with _open_ws(key, _setup(leg, glossary, voice=voice, meeting_context=meeting_context)) as ws:
        yield ws


@asynccontextmanager
async def _transcribe_session(key, leg, glossary=None):
    async with _open_ws(key, _setup_transcribe(leg, glossary)) as ws:
        yield ws


async def check_connection(cancel):
    """Explicit preflight only. Verify setup without sending any media or glossary."""
    async def connect():
        if not cancel.is_set():
            key = _credential()
            if not cancel.is_set():
                async with _transcribe_session(key, 'them', None):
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


async def _send_frame(ws, pcm, *, rate=INPUT_RATE):
    data = base64.b64encode(pcm).decode('ascii')
    await asyncio.wait_for(ws.send(json.dumps({'realtimeInput': {
        'audio': {'mimeType': f'audio/pcm;rate={rate}', 'data': data}}})), 4)


async def _send(ws, frames, *, rate=INPUT_RATE):
    stale_since = None
    while True:
        stamp, pcm = await frames.get()
        age = time.monotonic() - stamp
        if age > 2.5:
            # Drop stale buffered audio rather than crashing the meeting on a brief network hiccup.
            if stale_since is None:
                stale_since = time.monotonic()
            elif time.monotonic() - stale_since > 8.0:
                raise OSError('send stalled')
            continue
        stale_since = None
        await _send_frame(ws, pcm, rate=rate)


def _output_ok(part, chinese):
    """Guard only against genuinely hallucinated foreign scripts in output, never input jitter."""
    code = part.get('languageCode', '').lower().replace('_', '-').partition('-')[0]
    if code and code not in (('zh', 'cmn') if chinese else ('en',)):
        return False
    for char in part.get('text', ''):
        if not char.isalpha():
            continue
        name = unicodedata.name(char, '')
        if 'LATIN ' in name or (chinese and name.startswith('CJK ')):
            continue
        return False
    return True


def _is_leading_click(pcm: bytes) -> bool:
    return len(pcm) <= 4 and not any(pcm)


async def _receive_s2s(
    ws, leg, caption, play, *, on_gap=None, on_interrupt=None,
    should_suppress=None, on_turn_boundary=None, on_final=None,
):
    """Low-latency continuous receiver for Gemini 4 Live Translate.

    Streams valid 24 kHz translated PCM straight to playback without waiting on
    asynchronous transcript packets, and never tears down the socket on isolated
    input language-tag jitter.
    """
    mine = leg == 'me'
    original = translated = ''
    last_text = last_audio = rotate_by = None
    heard_audio = False
    bad_streak = 0

    def show(final):
        nonlocal original, translated
        if original.strip() or translated.strip():
            disp_src = simplify(original) if mine else original
            disp_dst = translated if mine else simplify(translated)
            caption(leg, disp_src, disp_dst, final)
            if final and on_final and disp_src.strip() and disp_dst.strip():
                on_final(leg, disp_src, disp_dst)
        if final:
            original = translated = ''

    try:
        while True:
            active = last_text is not None or last_audio is not None
            try:
                raw = await asyncio.wait_for(ws.recv(), .25) if active or rotate_by else await ws.recv()
            except TimeoutError:
                raw = None
            now = time.monotonic()
            if last_text is not None and now - last_text >= 1.6:
                show(True)
                last_text = None
            if last_audio is not None and now - last_audio >= 1.8:
                last_audio = None
                heard_audio = False
                if on_turn_boundary:
                    on_turn_boundary()
            if rotate_by is not None and (now >= rotate_by or (last_text is None and last_audio is None)):
                if last_text is not None or last_audio is not None:
                    show(True)
                    if on_gap:
                        on_gap('连接切换中，如刚有发言请确认对方已听到。' if mine else '连接切换中。')
                return
            if raw is None:
                continue
            event = json.loads(raw)
            if event.get('error'):
                raise CallError('Gemini 返回错误，已停止。请检查模型权限和可用余额。')
            if 'goAway' in event:
                try:
                    left = float(str(event['goAway'].get('timeLeft', '')).removesuffix('s'))
                except ValueError:
                    left = 0
                if left <= 3 or (last_text is None and last_audio is None):
                    show(True)
                    return
                rotate_by = now + min(left - 3, 8)
                continue
            message = event.get('serverContent')
            if not message:
                continue
            if message.get('interrupted'):
                if mine and on_interrupt:
                    on_interrupt()
                if on_turn_boundary:
                    on_turn_boundary()
                show(True)
                last_text = last_audio = None
                heard_audio = False
                continue

            src = message.get('inputTranscription') or {}
            dst = message.get('outputTranscription') or {}
            bad_output = bool(dst) and not _output_ok(dst, not mine)
            if bad_output:
                bad_streak += 1
                if bad_streak >= 5:
                    raise _StreamDegraded
                continue
            if dst.get('text'):
                bad_streak = 0

            source, target = src.get('text', ''), dst.get('text', '')
            if source:
                # Fresh speech from the user ends any one-shot interrupt suppression on the prior turn.
                if on_turn_boundary:
                    on_turn_boundary()
                original += source
                last_text = now
            if target:
                translated += target
                last_text = now

            if mine:
                suppressed = bool(should_suppress and should_suppress())
                for part in message.get('modelTurn', {}).get('parts', ()):
                    data = part.get('inlineData') or {}
                    if not data.get('data'):
                        continue
                    if data.get('mimeType', '').replace(' ', '') != 'audio/pcm;rate=24000':
                        raise CallError('译音格式发生变化，已停止外发。')
                    pcm = base64.b64decode(data['data'], validate=True)
                    if not heard_audio and _is_leading_click(pcm):
                        continue
                    if len(pcm) % 2:
                        pcm = pcm[:-1]
                    if not pcm:
                        continue
                    heard_audio = True
                    last_audio = now
                    if suppressed:
                        continue
                    if play(pcm) is False and on_gap:
                        on_gap('译音缓冲已满，已自动快进以保持同步。')

            if message.get('turnComplete'):
                show(True)
                last_text = last_audio = None
                heard_audio = False
                if on_turn_boundary:
                    on_turn_boundary()
                if rotate_by is not None:
                    return
            elif source or target:
                split = len(original) + len(translated) > 360 or (
                    len(translated) >= 60 and translated.rstrip().endswith(('.', '?', '!', '。', '？', '！')))
                show(split)
    finally:
        show(True)


# Backward-compatible alias for tests/audition helpers that import _receive directly.
_receive = _receive_s2s


_SENTENCE_BOUNDARY = re.compile(r'([。？！?!]|\.(?=\s|$))')
_CLAUSE_BOUNDARY = re.compile(r'([，,;；])')
_SKIP_AFTER_SLICE = ' \t\r\n,.;:!?，。！？；：、'


def _content_len(text: str) -> int:
    return sum(1 for c in text if c.isalnum())


def _slice_after_content(text: str, count: int) -> str:
    """Slice text immediately after `count` alphanumeric/CJK chars, immune to space/punctuation drift."""
    if count <= 0:
        return text.strip()
    seen = 0
    pos = 0
    for i, ch in enumerate(text):
        if ch.isalnum():
            seen += 1
            if seen == count:
                pos = i + 1
                break
    else:
        return ''
    while pos < len(text) and text[pos] in _SKIP_AFTER_SLICE:
        pos += 1
    return text[pos:].strip()


class _ClauseTracker:
    """Tracks committed prefix in content-character space so interim vs final punctuation never drops words."""

    def __init__(self, *, allow_comma_split: bool = False):
        self.allow_comma_split = allow_comma_split
        self.committed = 0

    def reset(self):
        self.committed = 0

    def check_interim(self, interim_text: str) -> tuple[str, str]:
        """Return (early_clause_to_dispatch, remaining_live_draft)."""
        tail = _slice_after_content(interim_text, self.committed)
        if not tail:
            return '', ''
        match = _SENTENCE_BOUNDARY.search(tail)
        if match:
            head = tail[:match.end()].strip()
            rest = tail[match.end():].strip()
            if _content_len(head) >= 8 and _content_len(rest) >= 3:
                self.committed += _content_len(head)
                return head, rest
        if self.allow_comma_split:
            for match in _CLAUSE_BOUNDARY.finditer(tail):
                head = tail[:match.end()].strip()
                rest = tail[match.end():].strip()
                if _content_len(head) >= 14 and _content_len(rest) >= 4:
                    self.committed += _content_len(head)
                    return head, rest
        return '', tail

    def consume_final(self, final_text: str) -> str:
        remainder = _slice_after_content(final_text, self.committed)
        self.committed = 0
        return remainder


class Call:
    def __init__(self, options, status, caption, glossary=None, *, routes=None):
        self.glossary = glossary
        self.options = options
        self.settings = Settings(
            voice=options.get('voice', DEFAULT_VOICE),
            engine=options.get('engine', DEFAULT_ENGINE),
            context=options.get('context', ''),
            cloned_voice_id=options.get('cloned_voice_id', ''),
            cloned_voice_name=options.get('cloned_voice_name', ''),
        ).normalized()
        self.status, self.caption, self.routes = status, caption, routes
        self.connected_once = set()
        self.started = False
        self.duplex = options['mic'] is not None
        self.lock = threading.Lock()
        self._play_lock = threading.Lock()
        self.stopping = False
        self.muted = False
        self.generation = 0
        self.outgoing_flush_gen = 0
        self._s2s_suppressed_gen = -1
        self._active_tts_client = None
        self.problem = ''
        self.audio = None
        self.loop = None
        self.changed = asyncio.Event()
        self.inboxes = {}
        self.ready = False
        self._dialogue = deque(maxlen=12)
        self._tempo = TempoCatchup()
        self._dsp = {
            'me': AudioPreprocessor(enable_denoise=True, enable_agc=True, enable_gate=True),
            'them': AudioPreprocessor(enable_denoise=False, enable_agc=True, enable_gate=False),
        }

    def stop(self, reason=''):
        with self.lock:
            if self.stopping:
                return
            self.stopping = True
            self.problem = reason
            self.outgoing_flush_gen += 1
            tts_client = self._active_tts_client
            if self.audio:
                self.audio.clear()
            if self.loop:
                self.loop.call_soon_threadsafe(self.changed.set)
        with self._play_lock:
            self._tempo.reset()
        if tts_client is not None:
            tts_client.close()

    def mute(self, muted):
        # Invalidate the entire sending session, not just its current playback queue.
        with self.lock:
            if self.stopping or self.muted == muted:
                return
            self.muted = muted
            self.generation += 1
            self.outgoing_flush_gen += 1
            self._s2s_suppressed_gen = -1
            tts_client = self._active_tts_client
            self.inboxes.pop('me', None)
            self.connected_once.discard('me')
            self._dsp['me'].reset()
            if self.audio:
                self.audio.clear()
            if self.loop:
                self.loop.call_soon_threadsafe(self.changed.set)
        with self._play_lock:
            self._tempo.reset()
        if tts_client is not None:
            tts_client.close()

    def interrupt_outgoing(self) -> bool:
        """Immediately silence queued & in-flight outgoing English speech without muting or reconnecting."""
        with self.lock:
            if self.stopping or not self.duplex:
                return False
            self.outgoing_flush_gen += 1
            self._s2s_suppressed_gen = self.outgoing_flush_gen
            tts_client = self._active_tts_client
            if self.audio:
                self.audio.clear()
            loop = self.loop
        with self._play_lock:
            self._tempo.reset()
        if tts_client is not None:
            tts_client.close()
        if loop is not None:
            loop.call_soon_threadsafe(self._status, '已打断当前译音，可继续随时发言。')
        return True

    def _record_turn(self, leg: str, src: str, dst: str) -> None:
        s, t = (src or '').strip(), (dst or '').strip()
        if not s or not t:
            return
        speaker = 'Me' if leg == 'me' else 'Other party'
        with self.lock:
            self._dialogue.append((speaker, s, t))

    def _snapshot_dialogue(self) -> list[tuple[str, str, str]]:
        with self.lock:
            return list(self._dialogue)[-8:]

    def _clear_s2s_suppression(self) -> None:
        with self.lock:
            self._s2s_suppressed_gen = -1

    def _s2s_is_suppressed(self) -> bool:
        with self.lock:
            return self._s2s_suppressed_gen == self.outgoing_flush_gen and self._s2s_suppressed_gen > 0

    def _capture(self, leg, pcm):
        with self.lock:
            if self.stopping or (leg == 'me' and self.muted):
                return
            q = self.inboxes.get(leg)
            if q is None:
                return
            chunks = self._dsp[leg].process(pcm)
            if not chunks:
                return
            now = time.monotonic()
            for chunk in chunks:
                self.loop.call_soon_threadsafe(self._enqueue, q, now, chunk)

    def _enqueue(self, q, stamp, pcm):
        if q not in self.inboxes.values():
            return
        if q.full():
            try:
                q.get_nowait()  # Drop oldest frame on transient network jitter instead of killing call.
            except asyncio.QueueEmpty:
                pass
        q.put_nowait((stamp, pcm))

    @staticmethod
    def _catchup_speed(queued_seconds: float) -> float:
        if queued_seconds <= 3.0:
            return 1.0
        if queued_seconds <= 6.0:
            return 1.08
        if queued_seconds <= 10.0:
            return 1.14
        return 1.20

    def _play(self, generation, pcm, *, flush_gen=None):
        with self.lock:
            if self.stopping or self.muted or generation != self.generation:
                return None
            if flush_gen is not None and flush_gen != self.outgoing_flush_gen:
                return None
            audio = self.audio
        if audio is None:
            return None
        queued = audio.queued_seconds() if hasattr(audio, 'queued_seconds') else 0.0
        speed = self._catchup_speed(queued)
        with self._play_lock:
            processed = self._tempo.process(pcm, speed)
        if not processed:
            return None
        with self.lock:
            if self.stopping or self.muted or generation != self.generation:
                return None
            if flush_gen is not None and flush_gen != self.outgoing_flush_gen:
                return None
            return audio.play(processed)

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

    def _active_leg(self, leg, generation) -> bool:
        if self.stopping:
            return False
        if leg == 'me' and (self.muted or self.generation != generation):
            return False
        return True

    async def _leg(self, leg, generation, key):
        use_cascade = (leg == 'them') or (leg == 'me' and self.settings.engine == 'smart')
        if use_cascade:
            await self._run_cascade_leg(leg, generation, key)
        else:
            await self._run_s2s_leg(leg, generation, key)

    async def _run_s2s_leg(self, leg, generation, key):
        mine = leg == 'me'
        failures = 0
        recovered = ''

        def gap(message):
            if self._active_leg(leg, generation):
                self._status(message)

        while self._active_leg(leg, generation):
            started = time.monotonic()
            rotating = False
            try:
                async with _session(
                    key, leg, self.glossary,
                    voice=self.settings.voice, meeting_context=self.settings.context,
                ) as ws:
                    q = asyncio.Queue(maxsize=25)
                    with self.lock:
                        if not self._active_leg(leg, generation):
                            return
                        self.inboxes[leg] = q
                        self.connected_once.add(leg)
                    self._status(recovered)
                    recovered = ''
                    tx = asyncio.create_task(_send(ws, q))
                    def on_server_interrupt():
                        with self._play_lock:
                            self._tempo.reset()
                        self.audio.clear()
                    rx = asyncio.create_task(_receive_s2s(
                        ws, leg, self.caption, lambda pcm: self._play(generation, pcm),
                        on_gap=gap, on_interrupt=on_server_interrupt,
                        should_suppress=self._s2s_is_suppressed if mine else None,
                        on_turn_boundary=self._clear_s2s_suppression if mine else None,
                        on_final=self._record_turn,
                    ))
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
                        tx.cancel()
                        rx.cancel()
                        if self._active_leg(leg, generation):
                            self._status()
                        await asyncio.gather(tx, rx, return_exceptions=True)
            except _StreamDegraded:
                gap('检测到异常输出，正在自动重建通道…')
                await asyncio.sleep(.3)
                continue
            except InvalidStatus as exc:
                raise CallError(f'Gemini 拒绝连接（HTTP {exc.response.status_code}），请核对额度和网络。') from None
            except CallError:
                raise
            except (OSError, ConnectionClosed, InvalidHandshake, TimeoutError):
                pass
            if not self._active_leg(leg, generation):
                return
            if leg in self.connected_once:
                recovered = ('英文译音已恢复。重连期间若有发言，请重说。' if mine else
                             '对方字幕已恢复，重连期间可能有遗漏。')
            if time.monotonic() - started > 60:
                failures = 0
            failures += 1
            if failures > 4:
                raise CallError('Gemini 连接中断，已停止。请检查网络和额度。')
            self._status()
            if not rotating:
                await asyncio.sleep(.5 * failures)

    async def _run_cascade_leg(self, leg, generation, key):
        """High-accuracy pipeline: Transcribe Live 1 -> 3.5-flash-lite -> (optional) 3.8-flash-lite-tts."""
        mine = leg == 'me'
        direction = 'zh2en' if mine else 'en2zh'
        tts_voice = self.settings.tts_voice()
        loop = asyncio.get_running_loop()

        clause_q = asyncio.Queue(maxsize=32)
        tts_q = asyncio.Queue(maxsize=32) if mine else None
        translating = False

        llm_client = KeepAliveClient()
        tts_client = KeepAliveClient() if mine else None
        if mine:
            with self.lock:
                self._active_tts_client = tts_client

        def cancelled():
            return not self._active_leg(leg, generation)

        def gap(message):
            if self._active_leg(leg, generation):
                self._status(message)

        async def llm_worker():
            nonlocal translating
            while not cancelled():
                try:
                    item = await clause_q.get()
                except asyncio.CancelledError:
                    return
                if item is None:
                    return
                item_gen, source_text = item
                if mine and item_gen != self.outgoing_flush_gen:
                    continue
                display_src = simplify(source_text) if mine else source_text
                translating = True
                try:
                    def on_partial(partial_text):
                        if not cancelled() and (not mine or item_gen == self.outgoing_flush_gen):
                            disp = partial_text if mine else simplify(partial_text)
                            loop.call_soon_threadsafe(self.caption, leg, display_src, disp, False)

                    translated = await loop.run_in_executor(
                        None,
                        lambda s=source_text, h=self._snapshot_dialogue(), g=item_gen: translate_text(
                            llm_client, key, s, direction=direction, glossary=self.glossary,
                            meeting_context=self.settings.context, history=h,
                            on_partial=None if mine else on_partial,
                            cancel=(lambda: cancelled() or (mine and self.outgoing_flush_gen != g)),
                        ),
                    )
                except StreamError as exc:
                    gap(str(exc))
                    continue
                finally:
                    translating = False
                if cancelled() or not translated or (mine and item_gen != self.outgoing_flush_gen):
                    continue
                final_tr = translated if mine else simplify(translated)
                self._record_turn(leg, display_src, final_tr)
                self.caption(leg, display_src, final_tr, True)
                if mine and tts_q is not None:
                    await tts_q.put((item_gen, final_tr))

        async def tts_worker():
            while not cancelled():
                try:
                    item = await tts_q.get()
                except asyncio.CancelledError:
                    return
                if item is None:
                    return
                item_gen, en_text = item
                if item_gen != self.outgoing_flush_gen:
                    continue
                try:
                    def deliver(pcm, g=item_gen):
                        if not cancelled() and self.outgoing_flush_gen == g:
                            if self._play(generation, pcm, flush_gen=g) is False:
                                loop.call_soon_threadsafe(gap, '译音缓冲已满，已自动快进以保持同步。')

                    await loop.run_in_executor(
                        None,
                        lambda t=en_text, g=item_gen: synthesize_speech(
                            tts_client, key, t, voice=tts_voice, on_chunk=lambda p: deliver(p, g),
                            cancel=lambda: cancelled() or self.outgoing_flush_gen != g,
                        ),
                    )
                except StreamError as exc:
                    if self.outgoing_flush_gen == item_gen:
                        gap(str(exc))

        workers = [asyncio.create_task(llm_worker())]
        if mine:
            workers.append(asyncio.create_task(tts_worker()))

        failures = 0
        recovered = ''
        try:
            while self._active_leg(leg, generation):
                started = time.monotonic()
                rotating = False
                tracker = _ClauseTracker(allow_comma_split=mine)
                try:
                    async with _transcribe_session(key, leg, self.glossary) as ws:
                        q = asyncio.Queue(maxsize=25)
                        with self.lock:
                            if not self._active_leg(leg, generation):
                                return
                            self.inboxes[leg] = q
                            self.connected_once.add(leg)
                        self._status(recovered)
                        recovered = ''
                        tx = asyncio.create_task(_send(ws, q))

                        async def rx_transcribe():
                            rotate_by = started + _TRANSCRIBE_ROTATE_SECONDS
                            last_interim = None
                            while True:
                                wait_s = 0.4 if (last_interim is not None or time.monotonic() >= rotate_by - 5) else 2.0
                                try:
                                    raw = await asyncio.wait_for(ws.recv(), wait_s)
                                except TimeoutError:
                                    now = time.monotonic()
                                    if now >= rotate_by and (last_interim is None or now - last_interim >= 1.2):
                                        return  # Proactive rotation well before 10-minute server cap.
                                    continue
                                event = json.loads(raw)
                                if event.get('error'):
                                    raise CallError('Gemini 识别服务返回错误，已停止。请检查额度和权限。')
                                if 'goAway' in event:
                                    return
                                sc = event.get('serverContent') or {}
                                iit = sc.get('interimInputTranscription') or {}
                                if iit.get('text'):
                                    last_interim = time.monotonic()
                                    early, draft = tracker.check_interim(iit['text'])
                                    if early:
                                        await clause_q.put((self.outgoing_flush_gen, early))
                                    if draft and not translating and clause_q.empty():
                                        shown = simplify(draft) if mine else draft
                                        self.caption(leg, shown, '', False)
                                it = sc.get('inputTranscription') or {}
                                if it.get('text'):
                                    last_interim = None
                                    tail = tracker.consume_final(it['text'])
                                    if tail:
                                        await clause_q.put((self.outgoing_flush_gen, tail))
                                    if time.monotonic() >= rotate_by:
                                        return

                        rx = asyncio.create_task(rx_transcribe())
                        try:
                            done, _ = await asyncio.wait([tx, rx], return_when=asyncio.FIRST_COMPLETED)
                            for task in done:
                                task.result()
                            rotating = rx in done
                        finally:
                            with self.lock:
                                self.inboxes.pop(leg, None)
                            tx.cancel()
                            rx.cancel()
                            if self._active_leg(leg, generation) and not rotating:
                                self._status()
                            await asyncio.gather(tx, rx, return_exceptions=True)
                except InvalidStatus as exc:
                    raise CallError(f'Gemini 拒绝连接（HTTP {exc.response.status_code}），请核对额度和网络。') from None
                except CallError:
                    raise
                except (OSError, ConnectionClosed, InvalidHandshake, TimeoutError):
                    pass
                if not self._active_leg(leg, generation):
                    return
                if not rotating and leg in self.connected_once:
                    recovered = ('英文译音已恢复。重连期间若有发言，请重说。' if mine else
                                 '对方字幕已恢复，重连期间可能有遗漏。')
                if time.monotonic() - started > 60:
                    failures = 0
                if not rotating:
                    failures += 1
                    if failures > 4:
                        raise CallError('Gemini 连接中断，已停止。请检查网络和额度。')
                    self._status()
                    await asyncio.sleep(.5 * failures)
        finally:
            if mine:
                with self.lock:
                    if self._active_tts_client is tts_client:
                        self._active_tts_client = None
            llm_client.close()
            if tts_client is not None:
                tts_client.close()
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def run(self):
        key = _credential()
        self.loop = asyncio.get_running_loop()
        self.audio = AudioIO(
            mic=self.options['mic'], meeting=self.options['meeting'], cable=self.options['cable'],
            on_mic=lambda b: self._capture('me', b),
            on_remote=lambda b: self._capture('them', b),
            on_error=self.stop,
        )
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
