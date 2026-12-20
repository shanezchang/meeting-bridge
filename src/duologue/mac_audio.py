"""macOS: explicit application audio, optional physical mic and BlackHole 2ch."""
import os
import threading
import time
from contextlib import ExitStack

import psutil

from duologue import mac_native as bridge

_MEETINGS = {'us.zoom.xos', 'com.tencent.meeting', 'com.microsoft.teams2',
             'com.microsoft.teams', 'com.electron.lark', 'com.electron.larkinternational'}
_BROWSERS = {'com.google.chrome', 'com.apple.safari', 'com.microsoft.edgemac',
             'org.mozilla.firefox', 'com.brave.browser'}


def _token(process, bundle):
    return f'{process.pid}:{round(process.create_time() * 1_000_000)}:{bundle}'


def devices():
    snapshot = bridge.devices()
    apps = []
    for pid, bundle, name in bridge.applications():
        if pid <= 1 or pid == os.getpid() or not bundle:
            continue
        try:
            token = _token(psutil.Process(pid), bundle)
        except psutil.Error:
            continue
        key = bundle.lower()
        rank = (key not in _MEETINGS, key not in _BROWSERS, name.casefold(), pid)
        apps.append((rank, token, f'{name} · PID {pid}'))
    snapshot['meetings'] = [(token, name) for _, token, name in sorted(apps)]
    return snapshot


def _target(token):
    if not isinstance(token, str):
        raise ValueError('请选择会议应用。')
    try:
        pid, _, bundle = token.split(':', 2)
        process = psutil.Process(int(pid))
        if process.pid > 1 and process.pid != os.getpid() and bundle and _token(process, bundle) == token:
            return process, bundle
    except (ValueError, OverflowError, psutil.Error):
        pass
    raise RuntimeError('会议应用已退出或更换，请重新选择。')


def _exited(process):
    try:
        return process is not None and not process.is_running()
    except psutil.Error:
        return True  # fail closed, including inside the native permission wait callback


def probe_inputs(mic, meeting, on_mic, on_remote, cancelled):
    """Pull only selected inputs on the caller's worker; never play or synthesize frames."""
    if mic is None and meeting is None:
        raise ValueError('请至少选择一个实体麦克风或会议应用。')
    if cancelled():
        return
    process, bundle = _target(meeting) if meeting is not None else (None, None)

    def stop_start():
        return cancelled() or _exited(process)

    with ExitStack() as stack:
        sources = []
        try:
            if process is not None:
                remote = bridge.open_capture(process.pid, bundle, stop_start)
                stack.callback(bridge.stop, remote)
                sources.append((remote, on_remote))
            if mic is not None and not stop_start():
                hardware = bridge.open_hardware(mic, None, stop_start)
                stack.callback(bridge.stop, hardware)
                sources.append((hardware, on_mic))
        except RuntimeError:
            if cancelled():
                return
            if _exited(process):
                raise RuntimeError('会议应用已退出，请重新选择。') from None
            raise
        if cancelled():
            return
        if process is not None:
            _target(meeting)  # permissions may have outlived the selected process
        # ScreenCaptureKit may emit nothing at all for a silent application.
        # Start the no-data timeout only after permissions, never after a real frame.
        first_frame_by = time.monotonic() + 5
        check_at = 0
        while not cancelled():
            now = time.monotonic()
            if process is not None and now >= check_at:
                if _exited(process):
                    raise RuntimeError('会议应用已退出，请重新选择。')
                check_at = now + .25
            received = False
            for handle, callback in sources:
                if cancelled():
                    return
                frame = bridge.read(handle)
                if frame and not cancelled():
                    first_frame_by = None
                    callback(frame)
                    received = True
            if not received:
                if first_frame_by is not None and now >= first_frame_by:
                    return
                time.sleep(.01)


class AudioIO:
    def __init__(self, mic, meeting, cable, on_mic, on_remote, on_error):
        self.mic, self.meeting, self.cable = mic, meeting, cable
        self.on_mic, self.on_remote, self.on_error = on_mic, on_remote, on_error
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._remote = self._hardware = self._thread = None

    def start(self, cancelled=None):
        if (self.mic is None) != (self.cable is None):
            raise ValueError('双向同传需同时选择实体麦克风和 BlackHole 2ch。')
        process, bundle = _target(self.meeting)
        cancelled = cancelled or self._stop.is_set
        try:
            self._remote = bridge.open_capture(process.pid, bundle, cancelled)
            if cancelled():
                raise RuntimeError('已取消启动。')
            if self.mic is not None:
                self._hardware = bridge.open_hardware(self.mic, self.cable, cancelled)
            # Permission dialogs can outlive the original process. No data has been read yet.
            if cancelled():
                raise RuntimeError('已取消启动。')
            _target(self.meeting)
            self._thread = threading.Thread(target=self._pump, args=(process,), name='Meeting-CoreAudio', daemon=True)
            self._thread.start()
        except Exception:
            self.stop()
            raise

    def _pump(self, process):
        try:
            check_at = 0
            next_silence = time.monotonic() + .15
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= check_at:
                    if _exited(process):
                        raise RuntimeError('会议应用已退出，请重新选择。')
                    check_at = now + .25
                remote = bridge.read(self._remote)
                if remote:
                    self.on_remote(remote)
                    next_silence = now + .15
                elif now >= next_silence:
                    # ScreenCaptureKit can stop delivering buffers during silence.
                    self.on_remote(bytes(2400))
                    next_silence = now + .05
                mic = bridge.read(self._hardware) if self._hardware else None
                if mic:
                    self.on_mic(mic)
                if not (remote or mic):
                    self._stop.wait(.01)
        except Exception as error:
            if not self._stop.is_set():
                self.on_error(str(error) if isinstance(error, RuntimeError) else '音频读取失败，请检查设备和权限。')

    def play(self, pcm):
        with self._lock:
            if self._hardware and not self._stop.is_set():
                if len(pcm) % 2:
                    raise ValueError('译音采样数据不完整。')
                return bridge.play(self._hardware, pcm)

    def queued_seconds(self) -> float:
        with self._lock:
            if self._hardware and not self._stop.is_set() and hasattr(bridge, 'queued_bytes'):
                return bridge.queued_bytes(self._hardware) / 48000.0
            return 0.0

    def clear(self):
        with self._lock:
            if self._hardware:
                bridge.clear(self._hardware)

    def stop(self):
        self._stop.set()
        self.clear()
        if self._thread and self._thread.ident is not None and self._thread is not threading.current_thread():
            self._thread.join()
        with self._lock:
            hardware, self._hardware = self._hardware, None
            remote, self._remote = self._remote, None
        if hardware:
            bridge.stop(hardware)
        if remote:
            bridge.stop(remote)


class PreviewPlayer:
    """Play synthetic samples only to a verified physical headphone output."""
    def __init__(self, cancel):
        self.cancel = cancel

    def __enter__(self):
        phones = bridge.devices()['phones']
        if not phones:
            raise RuntimeError('未找到可安全试听的实体耳机，请连接耳机后重试。')
        self.handle = bridge.open_hardware(None, phones[0][0], self.cancel.is_set)
        return self

    def write(self, data):
        bridge.read(self.handle)  # surface device loss; preview has no recording stream
        bridge.play(self.handle, data)
        self.cancel.wait(len(data) / 48000)

    def abort(self):
        bridge.clear(self.handle)

    def __exit__(self, kind, value, traceback):
        if not kind:
            self.cancel.wait(.2)
        bridge.stop(self.handle)
