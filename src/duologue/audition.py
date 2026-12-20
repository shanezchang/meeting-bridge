"""One explicitly confirmed, microphone-only English audition on the preflight worker."""
import asyncio
import json
import sys
import time

from duologue import live
from duologue.dsp import AudioPreprocessor, CHUNK_BYTES, INPUT_RATE
from duologue.glossary import simplify
from duologue.http_stream import KeepAliveClient, synthesize_speech, translate_text
from duologue.prefs import DEFAULT_ENGINE, DEFAULT_VOICE, Settings

_FRAME_BYTES = 2_400  # 50 ms of mono 24 kHz PCM16
_CHUNK_SECONDS = .10  # 100 ms of mono 16 kHz PCM16
_FRAME_COUNT = 100  # 5 seconds of 50 ms capture
_STARTUP_TIMEOUT = 65 if sys.platform == 'darwin' else 5  # allow the macOS permission prompt
_CAPTURE_TIMEOUT = 6  # from the first frame, with scheduling slack
_QUIET_SECONDS = 3.0
_DRAIN_TIMEOUT = 15
_MAX_REPLY = 25 * 48_000


def _audible(frame):
    samples = memoryview(frame).cast('h')
    return sum(v * v for v in samples) >= len(samples) * 104 ** 2  # ~-50 dBFS RMS


def _record(mic, cancel, report, probe_inputs):
    frames = []
    deadline = time.monotonic() + _STARTUP_TIMEOUT

    def done():
        return cancel.is_set() or len(frames) >= _FRAME_COUNT or time.monotonic() >= deadline

    def take(pcm):
        nonlocal deadline
        if done():
            return
        if len(pcm) != _FRAME_BYTES:
            raise ValueError('Incomplete microphone frame')
        if not frames:
            deadline = time.monotonic() + _CAPTURE_TIMEOUT
        if len(frames) % 20 == 0:
            report(f'请用普通话说一句短句，还剩 {(_FRAME_COUNT - len(frames)) // 20} 秒')
        frames.append(bytes(pcm))

    probe_inputs(mic, None, take, lambda _: None, done)
    if cancel.is_set():
        return []
    # Reject a stalled device, silence and isolated clicks before even reading a key.
    if len(frames) != _FRAME_COUNT or sum(map(_audible, frames)) < 4:
        raise ValueError('Incomplete or silent recording')
    return frames


def _condition_chunks(frames):
    dsp = AudioPreprocessor(enable_agc=True, enable_gate=True)
    chunks = []
    for frame in frames:
        chunks.extend(dsp.process(frame))
    tail = dsp.flush()
    if tail:
        chunks.append(tail.ljust(CHUNK_BYTES, b'\x00'))
    return chunks


async def _translate_s2s(chunks, cancel, *, voice, glossary, meeting_context=''):
    audio = bytearray()
    heard = []
    spoken = []
    loop = asyncio.get_running_loop()
    last = loop.time()

    def activity(leg, orig, trans, final):
        nonlocal last
        last = loop.time()
        if final:
            if orig.strip():
                heard.append(orig.strip())
            if trans.strip():
                spoken.append(trans.strip())

    def incomplete(*_):
        raise live.CallError('未收到完整的英文译声。')

    def collect(pcm):
        if len(pcm) % 2 or len(audio) + len(pcm) > _MAX_REPLY:
            incomplete()
        audio.extend(pcm)
        nonlocal last
        last = loop.time()

    async def receive(ws):
        await live._receive_s2s(ws, 'me', activity, collect, on_gap=None, on_interrupt=incomplete)
        incomplete()

    async def watch_cancel():
        while not cancel.is_set():
            await asyncio.sleep(.05)
        raise live.CallError('已取消试听。')

    key = live._credential()
    if cancel.is_set():
        return b'', '', ''
    if not key.strip():
        incomplete()
    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        watcher = tasks.create_task(watch_cancel())
        async with live._session(key, 'me', glossary, voice=voice, meeting_context=meeting_context) as ws:
            listener = tasks.create_task(receive(ws))
            for chunk in chunks:
                if cancel.is_set():
                    incomplete()
                await live._send_frame(ws, chunk, rate=INPUT_RATE)
                await asyncio.sleep(_CHUNK_SECONDS)
            # Trailing 1.2s of silence lets continuous Live Translate finish cleanly without cutoff.
            silence = bytes(CHUNK_BYTES)
            for _ in range(12):
                if cancel.is_set():
                    incomplete()
                await live._send_frame(ws, silence, rate=INPUT_RATE)
                await asyncio.sleep(_CHUNK_SECONDS)
            last = loop.time()
            async with asyncio.timeout(_DRAIN_TIMEOUT):
                while not audio or loop.time() - last < _QUIET_SECONDS:
                    await asyncio.sleep(.05)
            listener.cancel()
        watcher.cancel()
    return bytes(audio), ' '.join(heard), ' '.join(spoken)


async def _translate_cascade(chunks, cancel, *, voice, glossary, meeting_context=''):
    key = live._credential()
    if cancel.is_set():
        return b'', '', ''
    if not key.strip():
        raise live.CallError('未收到完整的英文译声。')

    finals = []
    last_interim = ['']
    loop = asyncio.get_running_loop()

    async def watch_cancel():
        while not cancel.is_set():
            await asyncio.sleep(.05)
        raise live.CallError('已取消试听。')

    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        watcher = tasks.create_task(watch_cancel())
        async with live._transcribe_session(key, 'me', glossary) as ws:
            async def rx():
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get('error'):
                        raise live.CallError('Gemini 识别返回错误。')
                    sc = ev.get('serverContent') or {}
                    iit = sc.get('interimInputTranscription') or {}
                    if iit.get('text'):
                        last_interim[0] = iit['text']
                    it = sc.get('inputTranscription') or {}
                    if it.get('text'):
                        finals.append(it['text'].strip())

            listener = tasks.create_task(rx())
            for chunk in chunks:
                if cancel.is_set():
                    raise live.CallError('已取消试听。')
                await live._send_frame(ws, chunk, rate=INPUT_RATE)
                await asyncio.sleep(_CHUNK_SECONDS)
            silence = bytes(CHUNK_BYTES)
            for _ in range(8):
                if cancel.is_set():
                    raise live.CallError('已取消试听。')
                await live._send_frame(ws, silence, rate=INPUT_RATE)
                await asyncio.sleep(_CHUNK_SECONDS)
            await asyncio.wait_for(ws.send(json.dumps({'realtimeInput': {'audioStreamEnd': True}})), 3)
            deadline = loop.time() + 4.0
            while not finals and loop.time() < deadline:
                await asyncio.sleep(.05)
            listener.cancel()
        watcher.cancel()

    zh = simplify(' '.join(finals).strip() or last_interim[0].strip())
    if not zh:
        raise live.CallError('未识别出清晰普通话内容，请重试。')

    client = KeepAliveClient()
    audio = bytearray()
    try:
        en = await loop.run_in_executor(
            None, lambda: translate_text(
                client, key, zh, direction='zh2en', glossary=glossary,
                meeting_context=meeting_context, cancel=cancel.is_set,
            )
        )
        if cancel.is_set():
            return b'', '', ''
        if not en:
            raise live.CallError('未能生成英文译文，请重试。')

        def collect(pcm):
            if len(pcm) % 2 or len(audio) + len(pcm) > _MAX_REPLY:
                raise live.CallError('译声长度异常。')
            audio.extend(pcm)

        await loop.run_in_executor(
            None, lambda: synthesize_speech(client, key, en, voice=voice, on_chunk=collect, cancel=cancel.is_set)
        )
    finally:
        client.close()
    if not audio:
        raise live.CallError('未收到完整英文译声。')
    return bytes(audio), zh, en


def audition(mic, cancel_event, report, *, probe_inputs, preview_player,
             voice=DEFAULT_VOICE, engine=DEFAULT_ENGINE, glossary=None,
             context='', cloned_voice_id='', cloned_voice_name=''):
    """Run only after separate consent. Neither the mic nor the session survives into playback."""
    if cancel_event.is_set():
        return
    if not mic:
        raise live.CallError('请先选择实体麦克风。')
    clean = Settings(
        voice=voice, engine=engine, context=context,
        cloned_voice_id=cloned_voice_id, cloned_voice_name=cloned_voice_name,
    ).normalized()
    problem = '无法打开安全的试听输出，请连接实体耳机后重试。'
    try:
        with preview_player(cancel_event) as player:
            if cancel_event.is_set():
                return
            problem = '未录到清晰完整的声音，未上传。请检查麦克风后重试。'
            frames = _record(mic, cancel_event, report, probe_inputs)
            if cancel_event.is_set():
                return
            chunks = _condition_chunks(frames)
            frames.clear()
            problem = '未收到完整英文译声，请检查密钥和网络后用普通话重试。'
            report('录音已结束，正在生成英文译声…')
            if cancel_event.is_set():
                return
            if clean.engine == 'smart':
                voice_pcm, zh, en = asyncio.run(
                    _translate_cascade(chunks, cancel_event, voice=clean.tts_voice(),
                                       glossary=glossary, meeting_context=clean.context)
                )
            else:
                voice_pcm, zh, en = asyncio.run(
                    _translate_s2s(chunks, cancel_event, voice=clean.voice,
                                   glossary=glossary, meeting_context=clean.context)
                )
            if cancel_event.is_set():
                return
            problem = '英文译声播放失败，请检查耳机连接。'
            preview_text = f'正在播放：{en}' if en else '正在通过耳机播放英文译声…'
            report(preview_text if len(preview_text) <= 84 else preview_text[:83] + '…')
            try:
                for start in range(0, len(voice_pcm), _FRAME_BYTES):
                    if cancel_event.is_set():
                        break
                    player.write(voice_pcm[start:start + _FRAME_BYTES])
            finally:
                if cancel_event.is_set():
                    player.abort()
        return
    except (Exception, asyncio.CancelledError):
        if cancel_event.is_set():
            return
    # Raise outside the handler: even __context__ must not carry a URL or credential.
    raise live.CallError(problem)
