"""ctypes boundary to the in-process macOS bridge. Handles belong to the caller."""
import ctypes as ct
from functools import cache
import json
from pathlib import Path
import sys

_Cancelled = ct.CFUNCTYPE(ct.c_int)


@cache
def _lib():
    directory = (Path(sys._MEIPASS) if getattr(sys, 'frozen', False)
                 else Path(__file__).resolve().parents[2] / 'build' / 'macos')
    lib = ct.CDLL(str(directory / 'libDuologue.dylib'))
    ptr, string, number = ct.c_void_p, ct.c_char_p, ct.c_int
    for name, result, args in (
        ('MBApplications', ptr, []), ('MBDevices', ptr, []),
        ('MBStartCapture', ptr, [number, string, _Cancelled, ptr, number]),
        ('MBStartHardware', ptr, [string, string, _Cancelled, ptr, number]),
        ('MBRead', number, [ptr, ptr, number, ptr, number]),
        ('MBPlay', number, [ptr, ptr, number]), ('MBClear', None, [ptr]), ('MBQueuedBytes', number, [ptr]),
        ('MBStop', None, [ptr]),
        ('MBTestCrypto', number, []), ('MBHasKey', number, []),
        ('MBGetKey', ptr, []), ('MBSetKey', number, [string]),
        ('MBProtect', ptr, [ptr, number, ct.POINTER(number)]),
        ('MBUnprotect', ptr, [ptr, number, ct.POINTER(number)]), ('MBFree', None, [ptr, number]),
    ):
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib


def _take(pointer, length=-1):
    if not pointer:
        raise OSError('无法读取 macOS 本机数据。')
    try:
        return ct.string_at(pointer, length)
    finally:
        _lib().MBFree(pointer, max(length, 0))


def applications():
    return json.loads(_take(_lib().MBApplications()))


def devices():
    return json.loads(_take(_lib().MBDevices()))


def _start(function, *args):
    error = ct.create_string_buffer(512)
    handle = function(*args, error, len(error))
    if not handle:
        raise RuntimeError(error.value.decode('utf-8', 'replace') or '未能打开指定音频设备。')
    return handle


def _identifier(value):
    # Never let a NUL-terminated C string silently select a different device or app.
    if not isinstance(value, str) or not value or '\0' in value:
        raise ValueError('请明确选择有效的音频设备或会议应用。')
    return value.encode()


def open_capture(pid, bundle, cancelled):
    return _start(_lib().MBStartCapture, pid, _identifier(bundle), _Cancelled(cancelled))


def open_hardware(mic, output, cancelled):
    if mic is None and output is None:
        raise ValueError('请明确选择有效的音频设备。')
    return _start(_lib().MBStartHardware, _identifier(mic) if mic is not None else None,
                  _identifier(output) if output is not None else None, _Cancelled(cancelled))


def read(handle):
    data = ct.create_string_buffer(2400)  # 50 ms at 24 kHz, mono signed 16-bit
    error = ct.create_string_buffer(512)
    length = _lib().MBRead(handle, data, len(data), error, len(error))
    if length < 0:
        raise RuntimeError(error.value.decode('utf-8', 'replace') or '音频设备已断开。')
    if length and length != len(data):
        raise RuntimeError('音频采集帧不完整，请重新开始。')
    return data.raw if length else b''


def play(handle, pcm):
    if _lib().MBPlay(handle, pcm, len(pcm)):
        return False


def clear(handle):
    _lib().MBClear(handle)


def queued_bytes(handle):
    return int(_lib().MBQueuedBytes(handle))


def stop(handle):
    _lib().MBStop(handle)


def test_crypto():
    return bool(_lib().MBTestCrypto())


def has_key():
    return bool(_lib().MBHasKey())


def read_key():
    pointer = _lib().MBGetKey()
    if not pointer:
        raise OSError('无法读取钥匙串。')
    data = ct.string_at(pointer)
    _lib().MBFree(pointer, len(data))
    return data.decode('utf-8')


def set_key(value):
    if not value or not value.isascii() or any(not 33 <= ord(c) <= 126 for c in value):
        raise ValueError('请填写有效的 Gemini API 密钥。')
    if not _lib().MBSetKey(value.encode()):
        raise OSError('无法保存到登录钥匙串，请检查访问权限。')


def _crypt(function, data):
    size = ct.c_int()
    pointer = function(data, len(data), ct.byref(size))
    return _take(pointer, size.value)


def protect(data):
    return _crypt(_lib().MBProtect, data)


def unprotect(data):
    return _crypt(_lib().MBUnprotect, data)
