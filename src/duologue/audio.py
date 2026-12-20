"""Windows 11 audio for Meeting Bridge. No default endpoint or system loopback.

All shared-mode WASAPI streams use mono PCM16 at 24 kHz. Only start() and
probe_inputs() open streams. Keep callbacks short: they run on the audio worker.
"""

import ctypes as ct
import os
import re
import struct
import threading
import time
from contextlib import ExitStack, contextmanager
from uuid import UUID

import psutil
import pywintypes
import win32api
import win32con
import win32event as event
import win32gui
import win32process


_RATE = 24_000
_CHUNK = _RATE * 2 // 20  # 50 ms, mono int16
_MAX_PLAY = _RATE * 2 * 30  # up to 30 seconds of queued translated speech for continuous long utterances

# Core Audio COM ABI. Slots include IUnknown. Every owned interface enters the
# audio thread's ExitStack, so partial initialization also unwinds in reverse.
_PTR, _U32, _I32 = ct.c_void_p, ct.c_uint32, ct.c_int32
_ole = ct.WinDLL("ole32")
_mm = ct.WinDLL("Mmdevapi")
_ole.CoTaskMemFree.argtypes = [_PTR]
_ole.PropVariantClear.argtypes = [_PTR]
_ole.CoCreateInstance.argtypes = [_PTR, _PTR, _U32, _PTR, _PTR]
_mm.ActivateAudioInterfaceAsync.argtypes = [ct.c_wchar_p, _PTR, _PTR, _PTR, _PTR]


def _guid(value):
    return UUID(value).bytes_le


_ENUM_CLASS = _guid("bcde0395-e52f-467c-8e3d-c4579291692e")
_ENUM_IID = _guid("a95664d2-9614-4f35-a746-de8db63617e6")
_CLIENT = _guid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")
_CAPTURE = _guid("c8adbd64-e71e-48a0-a4de-185c395cd317")
_RENDER = _guid("f294acfc-3146-4483-a7bf-addca7c260e2")
_MANAGER = _guid("77aa99a0-1bd6-484f-8bc7-2c654c9a9b6f")
_SESSION = _guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")


def _check(hr, name):
    if hr < 0:
        raise OSError(f"{name} 失败 (HRESULT 0x{hr & 0xffffffff:08X})")
    return hr


def _method(slot, name, *args):
    fn = ct.WINFUNCTYPE(_I32, *args)(slot, name)
    fn.__name__ = name
    fn.errcheck = lambda hr, func, params: _check(hr, name)
    return fn


_release = ct.WINFUNCTYPE(_U32)(2, "Release")
_query = _method(0, "QueryInterface", _PTR, _PTR)
_enum = _method(3, "EnumAudioEndpoints", _U32, _U32, _PTR)
_default = _method(4, "GetDefaultAudioEndpoint", _U32, _U32, _PTR)
_count = _method(3, "GetCount", _PTR)
_item = _method(4, "Item", _U32, _PTR)
_activate = _method(3, "Activate", _PTR, _U32, _PTR, _PTR)
_properties = _method(4, "OpenPropertyStore", _U32, _PTR)
_get_id = _method(5, "GetId", _PTR)
_get_state = _method(6, "GetState", _PTR)
_get_value = _method(5, "GetValue", _PTR, _PTR)
_sessions = _method(5, "GetSessionEnumerator", _PTR)
_session = _method(4, "GetSession", _I32, _PTR)
_session_state = _method(3, "IAudioSessionControl.GetState", _PTR)
_session_pid = _method(14, "GetProcessId", _PTR)
_system_sounds = _method(15, "IsSystemSoundsSession")
_result = _method(3, "GetActivateResult", _PTR, _PTR)
_initialize = _method(3, "Initialize", _U32, _U32, ct.c_int64, ct.c_int64, _PTR, _PTR)
_size = _method(4, "GetBufferSize", _PTR)
_padding = _method(6, "GetCurrentPadding", _PTR)
_start = _method(10, "Start")
_stop = _method(11, "Stop")
_reset = _method(12, "Reset")
_set_event = _method(13, "SetEventHandle", _PTR)
_service = _method(14, "GetService", _PTR, _PTR)
_read = _method(3, "IAudioCaptureClient.GetBuffer", _PTR, _PTR, _PTR, _PTR, _PTR)
_read_done = _method(4, "IAudioCaptureClient.ReleaseBuffer", _U32)
_write = _method(3, "IAudioRenderClient.GetBuffer", _U32, _PTR)
_write_done = _method(4, "IAudioRenderClient.ReleaseBuffer", _U32, _U32)


@contextmanager
def _com():
    hr = _ole.CoInitializeEx(None, 0)  # MTA; Qt may already own an STA
    if hr != -2147417850:  # RPC_E_CHANGED_MODE
        _check(hr, "CoInitializeEx")
    try:
        yield
    finally:
        if hr >= 0:
            _ole.CoUninitialize()


def _own(stack, method, *args):
    ptr = _PTR()
    _check(method(*args, ct.byref(ptr)), method.__name__)
    if not ptr:
        raise OSError("Windows 未返回音频接口")
    stack.callback(_release, ptr)
    return ptr


class _Variant(ct.Structure):
    # PROPVARIANT: the largest union member needed here is BLOB.
    _fields_ = [("vt", ct.c_uint16), ("reserved", ct.c_uint16 * 3),
                ("value", _PTR), ("data", _PTR)]


def _prop(store, fmtid, pid):
    value = _Variant()
    _get_value(store, _guid(fmtid) + pid.to_bytes(4, "little"), ct.byref(value))
    try:
        if value.vt == 31 and value.value:  # VT_LPWSTR
            return ct.wstring_at(value.value)
        if value.vt == 19:  # VT_UI4
            return value.value or 0
        return None
    finally:
        _ole.PropVariantClear(ct.byref(value))


_DEVICE = "a45c254e-df1c-4efd-8020-67d146a850e0"
_INTERFACE = "026e516e-b814-414b-83cd-856d6fef4822"
_ENDPOINT = "1da5d803-d492-4edd-8c23-e0c0ffee7f0e"


def _endpoint_id(dev):
    key = ct.c_wchar_p()
    _get_id(dev, ct.byref(key))
    try:
        return key.value
    finally:
        _ole.CoTaskMemFree(key)


def _endpoints(stack, flow):
    enum = _own(stack, _ole.CoCreateInstance, _ENUM_CLASS, None, 1, _ENUM_IID)
    devices = _own(stack, _enum, enum, flow, 1)  # DEVICE_STATE_ACTIVE only
    count = _U32()
    _count(devices, ct.byref(count))
    for i in range(count.value):
        dev = _own(stack, _item, devices, i)
        store = _own(stack, _properties, dev, 0)
        yield _endpoint_id(dev), dev, store


def _is_cable(desc, interface, bus, *, capture=False):
    # Device_FriendlyName alone is user-editable; require both the actual pin
    # name and its driver interface. Reject real hardware even if renamed.
    return (desc == ("CABLE Output" if capture else "CABLE Input") and bus not in _HARDWARE and
            bool(re.fullmatch(r"(?:\d+- )?VB-Audio Virtual Cable", interface or "", re.I)))


_HARDWARE = {"USB", "HDAUDIO", "INTELAUDIO", "BTHENUM", "BTHHFENUM", "BTHLEDEVICE"}


def headphone_names() -> set[str]:
    """Unique render names for exact WASAPI matching, never a default fallback."""
    names = {}
    with _com(), ExitStack() as stack:
        for ident, _, store in _endpoints(stack, 0):
            name = _prop(store, _DEVICE, 14)
            if not name or not name.strip():
                continue
            # The friendly name is editable. Require a hardware bus and a
            # Headphones/Headset pin, and reject collisions even with non-phones.
            key = name.casefold()
            bus = (_prop(store, _DEVICE, 24) or "").upper()
            if key in names or not ident or bus not in _HARDWARE or _prop(store, _ENDPOINT, 0) not in (3, 5):
                names[key] = None
            else:
                names[key] = name
    return {name for name in names.values() if name}


def _active(dev):
    state = _U32()
    _get_state(dev, ct.byref(state))
    return state.value == 1  # DEVICE_STATE_ACTIVE


class _PlaybackGuard:
    def __init__(self, stack, cables):
        self._owner, self._cables = stack, cables
        self._enum = None
        self._safe = set()
        self._meeting = self._manager = None

    def watch_meeting(self, pid, cable, outputs):
        self._meeting = pid, cable, outputs

    def _classify(self, stack, ident, dev):
        if not ident or not ident.strip():
            return None
        if ident in self._cables:
            return True
        if not _active(dev):
            return None
        if ident in self._safe:
            return False
        # A different cable can become the default after hotplug.
        store = _own(stack, _properties, dev, 0)
        pin = _prop(store, _DEVICE, 2)
        driver = _prop(store, _INTERFACE, 2)
        bus = _prop(store, _DEVICE, 24)
        if not all(isinstance(s, str) and s.strip() for s in (pin, driver, bus)):
            return None
        return _is_cable(pin, driver, bus.upper())

    def cable_default(self):
        """True for any VB-CABLE default, None if a role cannot be verified."""
        try:
            if self._enum is None:
                self._enum = _own(self._owner, _ole.CoCreateInstance, _ENUM_CLASS, None, 1, _ENUM_IID)
            current = set()
            # Keep just the enumerator and verified IDs between polls, not the
            # IMMDevice or property store references returned on each pass.
            with ExitStack() as probe:
                for role in range(3):  # Console, multimedia, communications
                    dev = _own(probe, _default, self._enum, 0, role)
                    ident = _endpoint_id(dev)
                    if ident not in current:
                        conflict = self._classify(probe, ident, dev)
                        if conflict is not False:
                            return conflict
                        current.add(ident)
            self._safe = current
            return False
        except OSError:
            return None

    def check(self):
        conflict = self.cable_default()
        if conflict is not False:
            reason = "默认播放为 VB-CABLE。" if conflict else "无法核实默认播放设备。"
            raise RuntimeError(reason + "请立即在会议中静音，将 Windows 默认播放和通信设备改回实体耳机。"
                               "系统声音仍可能直接进入会议。")
        if self._meeting is None:
            return
        pid, cable, outputs = self._meeting
        try:
            if not any(_active(dev) for dev in outputs):
                raise RuntimeError("VB-CABLE 的 CABLE Output 已断开或未启用。请立即在会议中静音，检查虚拟线。")
            # Retain only the manager for the selected cable. Each poll gets a
            # fresh session snapshot; the target's process handle is still held.
            if self._manager is None:
                self._manager = _own(self._owner, _activate, cable, _MANAGER, 1, None)
            if pid in _renderers(self._manager):
                raise RuntimeError("会议正在向 VB-CABLE 播放。请立即在会议中静音，将会议扬声器改为实体耳机。")
        except OSError as exc:
            raise RuntimeError("无法核实 VB-CABLE 播放回路或 CABLE Output。请立即在会议中静音，检查虚拟线。") from exc


def _renderers(manager):
    # Metadata only: accept active, non-system, single-PID sessions. A browser
    # window and its audio process can have the same name but distinct routes.
    active = set()
    with ExitStack() as stack:
        sessions = _own(stack, _sessions, manager)
        count, state, pid = _U32(), _U32(), _U32()
        _count(sessions, ct.byref(count))
        for i in range(count.value):
            control = _own(stack, _session, sessions, i)
            _session_state(control, ct.byref(state))
            if state.value != 1:
                continue
            session = _own(stack, _query, control, _SESSION)
            if _system_sounds(session) == 1 and _session_pid(session, ct.byref(pid)) == 0:
                if pid.value and pid.value != os.getpid():
                    active.add(pid.value)
    return active


def _routes(stack, capture, active=None, cable_outputs=None, cable_active=None):
    for ident, dev, store in _endpoints(stack, int(capture)):
        bus = (_prop(store, _DEVICE, 24) or "").upper()
        name = _prop(store, _DEVICE, 14)
        if not ident or not name:
            continue
        if capture:
            if bus not in _HARDWARE:
                if cable_outputs is not None and _is_cable(_prop(store, _DEVICE, 2), _prop(store, _INTERFACE, 2), bus, capture=True):
                    cable_outputs.append(dev)
                continue
            if _prop(store, _ENDPOINT, 0) not in (4, 5):
                continue  # physical microphones and headsets only
        else:
            cable = _is_cable(_prop(store, _DEVICE, 2), _prop(store, _INTERFACE, 2), bus)
            if active is not None:
                try:
                    manager = _own(stack, _activate, dev, _MANAGER, 1, None)
                    pids = _renderers(manager)
                    active.update(pids)
                    if cable and cable_active is not None:
                        cable_active.update(pids)
                except OSError:
                    pass  # endpoint/session closed; ordinary windows remain selectable
            if not cable:
                continue
        yield ident, name, dev


def _device(stack, selected, capture, *, cable_outputs=None):
    # For duplex, finish the capture enumeration even when the mic comes first:
    # keep the verified CABLE Output IMMDevice(s) to poll without rescanning.
    found = None
    for ident, _, dev in _routes(stack, capture, cable_outputs=cable_outputs):
        if selected == ident:
            found = dev
            if cable_outputs is None:
                break
    if found is not None:
        return found
    if capture:
        raise RuntimeError("未找到所选物理麦克风，请检查连接后刷新设备")
    raise RuntimeError("未找到所选 VB-CABLE 的 CABLE Input。请立即在会议中静音，检查虚拟线后刷新设备。")


def _excluded():
    # Never capture our own translation stream, including via an ancestor.
    return {os.getpid(), *(p.pid for p in psutil.Process().parents())}


def _token(process):
    return f"{process.pid}:{round(process.create_time() * 1_000_000)}"


_CONFERENCING = {
    "wemeetapp.exe": "腾讯会议", "wemeet.exe": "腾讯会议", "voovmeeting.exe": "VooV Meeting",
    "feishu.exe": "飞书", "lark.exe": "Lark", "zoom.exe": "Zoom",
    "ms-teams.exe": "Teams", "teams.exe": "Teams",
}
_BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}


def _meetings(active):
    windows = set()

    def visit(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            # For our own windows GetWindowTextLength sends a synchronous message
            # to Qt, which may already be waiting for this scan during shutdown.
            if (pid != os.getpid() and win32gui.GetWindowTextLength(hwnd)
                    and not win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW):
                windows.add(pid)
        except pywintypes.error:
            pass  # a window can disappear during enumeration

    win32gui.EnumWindows(visit, None)
    items = []
    for pid in (windows | active) - _excluded():
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            if name.lower() in {"explorer.exe", "shellexperiencehost.exe", "textinputhost.exe", "svchost.exe"}:
                continue
            prefix = "正在播放 · " if pid in active else ""
            app = _CONFERENCING.get(name.lower())
            label = f"{app} · {name}" if app else name
            rank = (pid not in active, not app, name.lower() not in _BROWSERS, name.casefold(), pid)
            items.append((rank, _token(proc), f"{prefix}{label} · PID {pid}"))
        except psutil.Error:
            pass
    return [(token, label) for _, token, label in sorted(items)]


def devices() -> dict:
    """Enumerate metadata only; playback sessions reveal no meeting mic selection."""
    active, cable_active, outputs = set(), set(), []
    with _com(), ExitStack() as stack:
        mics = [(i, n) for i, n, _ in _routes(stack, True, cable_outputs=outputs)]
        cables = [(i, n) for i, n, _ in _routes(stack, False, active, cable_active=cable_active)]
        conflict = _PlaybackGuard(stack, {i for i, _ in cables}).cable_default() if cables else False
    meetings = _meetings(active)

    def tokens(pids):
        # Use the exact, birth-stamped choices, excluding filtered/self PIDs.
        observed = {str(pid) for pid in pids}
        return [key for key, _ in meetings if key.partition(":")[0] in observed]

    return {"mics": mics, "meetings": meetings, "cables": cables,
            "playing_meetings": tokens(active), "cable_meetings": tokens(cable_active),
            "cable_output": bool(outputs), "cable_default": conflict is True,
            "cable_default_unknown": conflict is None}


def _target(stack, meeting):
    if not re.fullmatch(r"[1-9]\d{0,9}(:\d+)?", str(meeting)):
        raise ValueError("请选择会议进程")
    pid = int(str(meeting).partition(":")[0])
    if pid <= 4 or pid > 0xffffffff or pid in _excluded():
        raise ValueError("不能回采系统、当前程序或其父进程，请重新选择会议")
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
        stack.callback(handle.Close)
        if ":" in str(meeting) and _token(psutil.Process(pid)) != meeting:
            raise RuntimeError("会议进程已更换，请刷新后重新选择")
        if event.WaitForSingleObject(handle, 0) != event.WAIT_TIMEOUT:
            raise RuntimeError("会议进程已退出")
    except (pywintypes.error, psutil.Error) as exc:
        raise RuntimeError("会议进程已退出或无法访问，请重新选择") from exc
    return pid, handle


# IActivateAudioInterfaceCompletionHandler + IAgileObject. Windows may release
# its reference *after* a timeout. Keep the callback object pinned until its
# actual final Release, and never hand a late callback a closed event handle.
_HANDLER_IIDS = {_guid(s) for s in ("00000000-0000-0000-c000-000000000046",
                                    "41d949ab-9862-444a-80f6-c261334da5eb",
                                    "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")}
_handlers = {}


@ct.WINFUNCTYPE(_U32, _PTR)
def _addref(this):
    obj = _handlers[this]
    obj.refs += 1
    return obj.refs


@ct.WINFUNCTYPE(_U32, _PTR)
def _drop(this):
    obj = _handlers[this]
    obj.refs -= 1
    if not obj.refs:
        del _handlers[this]
    return obj.refs


@ct.WINFUNCTYPE(_I32, _PTR, _PTR, ct.POINTER(_PTR))
def _qi(this, iid, out):
    if ct.string_at(iid, 16) not in _HANDLER_IIDS:
        out[0] = None
        return -2147467262  # E_NOINTERFACE
    _addref(this)
    out[0] = this
    return 0


@ct.WINFUNCTYPE(_I32, _PTR, _PTR)
def _completed(this, operation):
    event.SetEvent(_handlers[this].done)
    return 0


_VTABLE = (_PTR * 4)(*(ct.cast(fn, _PTR) for fn in (_qi, _addref, _drop, _completed)))


class _ProbeCancelled(Exception):
    pass


def _wait_activation(cancel, target, done):
    if not callable(cancel):  # live calls signal a native event
        return event.WaitForMultipleObjects([cancel, target, done], False, 5000)
    # A synchronous probe has only a cancellation predicate. Do not strand
    # its worker for the full activation timeout, or start a watcher thread.
    deadline = time.monotonic() + 5
    while not cancel():
        index = event.WaitForMultipleObjects([target, done], False, 50)
        if cancel():
            break
        if index != event.WAIT_TIMEOUT:
            return index + 1  # same target/done indices as the native wait
        if time.monotonic() >= deadline:
            return event.WAIT_TIMEOUT
    raise _ProbeCancelled


def _loopback(stack, pid, target, cancel):
    # AUDIOCLIENT_ACTIVATION_PARAMS: PROCESS_LOOPBACK, PID, INCLUDE_TARGET_PROCESS_TREE.
    params = (_U32 * 3)(1, pid, 0)
    blob = _Variant(vt=65, value=ct.sizeof(params), data=ct.addressof(params))  # VT_BLOB
    handler = _PTR(ct.addressof(_VTABLE))
    handler.refs = 1
    handler.done = event.CreateEvent(None, False, False, None)
    _handlers[ct.addressof(handler)] = handler
    try:
        with ExitStack() as pending:
            op = _own(pending, _mm.ActivateAudioInterfaceAsync, r"VAD\Process_Loopback",
                      _CLIENT, ct.byref(blob), ct.byref(handler))
            result = _wait_activation(cancel, target, handler.done)
            if result == 0:
                raise RuntimeError("已取消启动")
            if result == 1:
                raise RuntimeError("会议进程已退出")
            if result != 2:
                raise TimeoutError("激活 Windows 进程回采超时")
            hr, obj = _I32(), _PTR()
            _result(op, ct.byref(hr), ct.byref(obj))
            if obj:
                pending.callback(_release, obj)
            _check(hr.value, "Windows 进程回采")
            if not obj:
                raise RuntimeError("Windows 未返回会议回采接口")
            return _own(stack, _query, obj, _CLIENT)
    finally:
        _drop(ct.addressof(handler))


_PCM = struct.pack("<HHIIHHH", 1, 1, _RATE, _RATE * 2, 2, 16, 0)  # WAVEFORMATEX
_AUTO_PCM, _EVENT, _LOOPBACK, _SILENT = 0x80000000, 0x40000, 0x20000, 2


class _Stream:
    def __init__(self, stack, label, *, process=None, endpoint=None, output=False):
        self.label, self.endpoint = label, endpoint
        self.signal = event.CreateEvent(None, False, False, None)
        stack.callback(self.signal.Close)  # keep valid through IAudioClient.Release
        self.buffer = bytearray()
        self.frames = _U32()
        flags = _AUTO_PCM | _EVENT
        if process is not None and endpoint is None and not output:
            self.client = _loopback(stack, *process)
            flags |= _LOOPBACK
        elif endpoint is not None and process is None:
            self.client = _own(stack, _activate, endpoint, _CLIENT, 1, None)
        else:
            raise ValueError("必须明确指定音频端点或会议进程")
        _initialize(self.client, 0, flags, 0, 0, _PCM, None)
        _set_event(self.client, int(self.signal))
        self.port = _own(stack, _service, self.client, _RENDER if output else _CAPTURE)
        if output:
            _size(self.client, ct.byref(self.frames))

    def start(self, stack):
        _start(self.client)
        stack.callback(self.close)

    def close(self):
        try:
            _stop(self.client)
        except OSError:
            pass  # invalidated clients still need Release; preserve original error

    def check(self):
        if not _active(self.endpoint):
            raise RuntimeError(f"{self.label}已断开，请重新连接并刷新设备")
        _padding(self.client, ct.byref(_U32()))  # also detects a lost audio session

    def capture(self, callback):
        data, frames, flags = _PTR(), _U32(), _U32()
        for _ in range(16):  # bounded drain so the other streams cannot starve
            hr = _read(self.port, ct.byref(data), ct.byref(frames), ct.byref(flags), None, None)
            if hr == 0x08890001:  # AUDCLNT_S_BUFFER_EMPTY; do not release
                break
            try:
                size = frames.value * 2
                if flags.value & _SILENT:
                    self.buffer.extend(bytes(size))
                elif size:
                    if not data:
                        raise RuntimeError(f"{self.label}返回了无效音频缓冲区")
                    self.buffer.extend(ct.string_at(data, size))
            finally:
                _read_done(self.port, frames)
            while len(self.buffer) >= _CHUNK:
                chunk = bytes(self.buffer[:_CHUNK])
                del self.buffer[:_CHUNK]
                callback(chunk)

    def render(self, take):
        padding = _U32()
        _padding(self.client, ct.byref(padding))
        count = self.frames.value - padding.value
        if count <= 0:
            return
        nbytes = count * 2
        chunk = take(nbytes)
        data = _PTR()
        _write(self.port, count, ct.byref(data))
        if chunk:
            ct.memmove(data, chunk.ljust(nbytes, b"\x00"), nbytes)
        _write_done(self.port, count, 0 if chunk else _SILENT)

    def flush(self):
        _stop(self.client)
        _reset(self.client)
        _start(self.client)


def probe_inputs(mic, meeting, on_mic, on_remote, cancelled):
    """Capture only the requested inputs synchronously on the caller's worker."""
    if mic is None and meeting is None:
        raise ValueError("请至少选择物理麦克风或会议应用")
    if cancelled():
        return

    def forward(callback):
        def deliver(chunk):
            if cancelled():  # one drain can contain several complete chunks
                raise _ProbeCancelled
            callback(chunk)
        return deliver

    label = "会议进程回采"
    try:
        with _com(), ExitStack() as stack:
            # Validate all choices before opening any stream. Unlike the legacy
            # AudioIO PID path, a probe only accepts a birth-stamped selection.
            target = microphone = None
            handles, inputs = [], []
            if meeting is not None:
                if not isinstance(meeting, str) or ":" not in meeting:
                    raise RuntimeError("请刷新后重新选择会议进程")
                try:
                    pid, target = _target(stack, meeting)
                except ValueError as exc:
                    raise RuntimeError(str(exc)) from exc
                handles.append(target)
            if mic is not None:
                label = "物理麦克风"
                mic_dev = _device(stack, mic, True)
            if cancelled():
                return
            if target is not None:
                label = "会议进程回采"
                remote = _Stream(stack, label, process=(pid, target, cancelled))
                inputs.append((remote, forward(on_remote)))
            if mic is not None:
                if cancelled():
                    return
                label = "物理麦克风"
                microphone = _Stream(stack, label, endpoint=mic_dev)
                inputs.append((microphone, forward(on_mic)))
            for stream, _ in inputs:
                if cancelled():
                    return
                if target is not None and event.WaitForSingleObject(target, 0) == 0:
                    raise RuntimeError("会议进程已退出，请重新选择会议")
                label = stream.label
                stream.start(stack)
                handles.append(stream.signal)

            check_at = time.monotonic() + 0.5
            while not cancelled():
                index = event.WaitForMultipleObjects(handles, False, 50)
                if cancelled():
                    return
                if target is not None:
                    if index == 0:
                        raise RuntimeError("会议进程已退出，请重新选择会议")
                    # As in live capture, drain loopback on a missed signal.
                    index = 0 if index == event.WAIT_TIMEOUT else index - 1
                if microphone is not None and time.monotonic() >= check_at:
                    label = microphone.label
                    microphone.check()
                    check_at = time.monotonic() + 0.5
                if index != event.WAIT_TIMEOUT:
                    stream, callback = inputs[index]
                    label = stream.label
                    stream.capture(callback)
    except _ProbeCancelled:
        return
    except OSError as exc:
        raise RuntimeError(f"{label}不可用，请检查设备或权限：{exc}") from exc


class AudioIO:
    """One explicit start per instance. Use None/None for captions only."""

    def __init__(self, mic, meeting, cable, on_mic, on_remote, on_error):
        self._mic, self._meeting, self._cable = mic, meeting, cable
        self._on_mic, self._on_remote, self._on_error = on_mic, on_remote, on_error
        self._lock = threading.Lock()
        self._pcm = bytearray()
        self._ready = threading.Event()
        self._failure = self._thread = self._cancel = self._flush = None
        self._running = self._closed = False

    def start(self):
        with self._lock:
            if self._closed or self._thread is not None:
                raise RuntimeError("该音频会话已启动或已结束，请创建新会话")
            self._cancel = event.CreateEvent(None, True, False, None)
            self._flush = event.CreateEvent(None, False, False, None)
            self._thread = threading.Thread(target=self._worker, name="Meeting-WASAPI", daemon=True)
            self._thread.start()
        if not self._ready.wait(8):
            self.stop()
            raise TimeoutError("启动音频超时，请检查 Windows 音频服务")
        if self._failure:
            self.stop()
            raise RuntimeError(self._failure)

    def play(self, pcm: bytes):
        """Return False only if the four-second bound discarded translated PCM."""
        with self._lock:
            if not self._running or self._cable is None:
                return
            if len(pcm) % 2:
                raise ValueError("译音需要完整的 16 位 PCM 采样")
            truncated = len(self._pcm) + len(pcm) > _MAX_PLAY
            self._pcm.extend(pcm[-_MAX_PLAY:])
            if truncated:
                del self._pcm[:-_MAX_PLAY]
                return False

    def _take(self, nbytes):
        with self._lock:
            data = bytes(self._pcm[:nbytes])
            del self._pcm[:nbytes]
            return data

    def queued_seconds(self) -> float:
        with self._lock:
            return len(self._pcm) / (_RATE * 2) if self._running and self._cable is not None else 0.0

    def clear(self):
        with self._lock:
            self._pcm.clear()
            if self._running and self._cable is not None:
                event.SetEvent(self._flush)

    def stop(self):
        with self._lock:
            self._running = False
            self._closed = True
            self._pcm.clear()
            if self._cancel is not None:
                event.SetEvent(self._cancel)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(5)
            if self._thread.is_alive():
                raise TimeoutError("音频线程未能及时退出，请检查设备和回调")

    def _worker(self):
        error = None
        try:
            with _com(), ExitStack() as stack:
                self._run(stack)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            with self._lock:
                notify = self._running and error is not None
                self._running = False
                self._closed = True
                self._pcm.clear()
                self._cancel.Close()
                self._flush.Close()
                self._cancel = self._flush = None
                if not self._ready.is_set():
                    self._failure = error or "已取消启动"
                    self._ready.set()
            if notify:
                self._on_error(error)  # all streams and COM references released

    def _run(self, stack):
        if (self._mic is None) != (self._cable is None):
            raise ValueError("双向同传需要同时指定物理麦克风和 VB-CABLE 的 CABLE Input")
        pid, target = _target(stack, self._meeting)
        playback = _PlaybackGuard(stack, {self._cable}) if self._cable is not None else None
        output = mic = None
        try:
            if playback:
                # Resolve BOTH selections before activating either endpoint.
                label = "VB-CABLE 的 CABLE Input"
                cable_dev = _device(stack, self._cable, False)
                label = "物理麦克风"
                outputs = []
                mic_dev = _device(stack, self._mic, True, cable_outputs=outputs)
                playback.watch_meeting(pid, cable_dev, outputs)
                playback.check()
            label = "会议进程回采"
            remote = _Stream(stack, label, process=(pid, target, self._cancel))
            handles = [self._cancel, target, remote.signal]
            streams = [remote]
            if playback:
                label = "VB-CABLE 的 CABLE Input"
                output = _Stream(stack, label, endpoint=cable_dev, output=True)
                label = "物理麦克风"
                mic = _Stream(stack, label, endpoint=mic_dev)
                # Process-loopback activation can take seconds. Recheck before Start.
                playback.check()
                handles += [self._flush, output.signal, mic.signal]
                streams += [output, mic]
            for stream in streams:
                if event.WaitForSingleObject(self._cancel, 0) == 0:
                    return
                if event.WaitForSingleObject(target, 0) == 0:
                    raise RuntimeError("会议进程已退出")
                label = stream.label
                stream.start(stack)
            with self._lock:
                if self._closed:
                    return
                self._running = True
                self._ready.set()

            check_at = time.monotonic() + 0.5
            while self._running:
                index = event.WaitForMultipleObjects(handles, False, 250)
                if index == 0:
                    return
                if index == 1:
                    raise RuntimeError("会议进程已退出，请重新选择会议")
                # A role can change even while muted. Check before dispatching
                # the next audio event, including a pending render or flush.
                if playback and time.monotonic() >= check_at:
                    playback.check()
                    for stream in (output, mic):
                        label = stream.label
                        stream.check()
                    check_at = time.monotonic() + 0.5
                if index in (2, event.WAIT_TIMEOUT):
                    label = remote.label
                    remote.capture(self._on_remote)
                elif index == 3:
                    label = output.label
                    output.flush()
                elif index == 4:
                    label = output.label
                    output.render(self._take)
                elif index == 5:
                    label = mic.label
                    mic.capture(self._on_mic)
        except OSError as exc:
            # An unplug may invalidate a stream before the next poll.
            if playback:
                playback.check()
            raise RuntimeError(f"{label}不可用，请检查设备或权限：{exc}") from exc
