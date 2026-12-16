"""One explicitly confirmed, microphone-only English audition on the preflight worker."""
import asyncio
import json
import sys
import time

from duologue import live

_FRAME_BYTES = 2_400  # 50 ms of mono 24 kHz PCM16
_FRAME_SECONDS = .05
_FRAME_COUNT = 100
_STARTUP_TIMEOUT = 65 if sys.platform == 'darwin' else 5  # allow the macOS permission prompt
_CAPTURE_TIMEOUT = 6  # from the first frame, with scheduling slack
_QUIET_SECONDS = 4.5  # let _receive reject an unconfirmed turn after four seconds
_DRAIN_TIMEOUT = 15
_MAX_REPLY = 20 * 48_000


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


async def _translate(frames, cancel):
    audio = bytearray()
    loop = asyncio.get_running_loop()
    last = loop.time()

    def activity(*_):
        nonlocal last
        last = loop.time()

    def incomplete(*_):
        raise live.CallError('未收到完整的英文译声。')

    def collect(pcm):
        if len(pcm) % 2 or len(audio) + len(pcm) > _MAX_REPLY:
            incomplete()
        audio.extend(pcm)
        activity()

    async def receive(ws):
        await live._receive(ws, 'me', activity, collect, on_gap=incomplete, on_interrupt=incomplete)
        incomplete()  # goAway: never retry this recording or play a partial reply

    async def watch_cancel():
        while not cancel.is_set():
            await asyncio.sleep(.05)
        # Fail the task group even during a blocked handshake, send or receive.
        raise live.CallError('已取消试听。')

    key = live._credential()
    if cancel.is_set():
        return b''
    if not key.strip():
        incomplete()
    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        watcher = tasks.create_task(watch_cancel())
        async with live._session(key, 'me', None) as ws:
            listener = tasks.create_task(receive(ws))
            for frame in frames:
                if cancel.is_set():
                    incomplete()
                await live._send_frame(ws, frame)
                await asyncio.sleep(_FRAME_SECONDS)
            frames.clear()
            if cancel.is_set():
                incomplete()
            await asyncio.wait_for(ws.send(json.dumps({'realtimeInput': {'audioStreamEnd': True}})), 3)
            # A continuous translation stream may have no turnComplete, and captions
            # can finish before speech. Require quiet after BOTH EOF and the last packet.
            activity()
            async with asyncio.timeout(_DRAIN_TIMEOUT):
                while not audio or loop.time() - last < _QUIET_SECONDS:
                    await asyncio.sleep(.05)
            listener.cancel()
        watcher.cancel()
    return bytes(audio)


def audition(mic, cancel_event, report, *, probe_inputs, preview_player):
    """Run only after separate consent. Neither the mic nor the session survives into playback."""
    if cancel_event.is_set():
        return
    if not mic:
        raise live.CallError('请先选择实体麦克风。')
    problem = '无法打开安全的试听输出，请连接实体耳机后重试。'
    try:
        with preview_player(cancel_event) as player:
            if cancel_event.is_set():
                return
            problem = '未录到清晰完整的声音，未上传。请检查麦克风后重试。'
            frames = _record(mic, cancel_event, report, probe_inputs)
            if cancel_event.is_set():
                return
            problem = '未收到完整英文译声，请检查密钥和网络后用普通话重试。'
            report('录音已结束，正在生成英文译声…')
            if cancel_event.is_set():
                return
            voice = asyncio.run(_translate(frames, cancel_event))
            if cancel_event.is_set():
                return
            problem = '英文译声播放失败，请检查耳机连接。'
            report('正在通过耳机播放英文译声…')
            try:
                for start in range(0, len(voice), _FRAME_BYTES):
                    if cancel_event.is_set():
                        break
                    player.write(voice[start:start + _FRAME_BYTES])
            finally:
                if cancel_event.is_set():
                    player.abort()
        return
    except (Exception, asyncio.CancelledError):
        if cancel_event.is_set():
            return
    # Raise outside the handler: even __context__ must not carry a URL or credential.
    raise live.CallError(problem)
