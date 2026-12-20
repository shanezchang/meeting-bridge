"""System global shortcuts for Duologue's outgoing mute and instant interrupt, owned by the Qt main thread."""
import ctypes as ct
from ctypes import wintypes
from itertools import count
import sys

from PySide6.QtCore import (QAbstractNativeEventFilter, QCoreApplication, QObject, QThread,
                            Qt, Signal, Slot)

MUTE_SHORTCUT = 'Control+Option+M' if sys.platform == 'darwin' else 'Ctrl+Alt+M'
INTERRUPT_SHORTCUT = 'Control+Option+X' if sys.platform == 'darwin' else 'Ctrl+Alt+X'
_ids = count(0x444C)  # Fresh native IDs keep old messages out of the next call.


class _GlobalHotkey(QObject):
    """Register only during a live two-way call. Failure leaves the window button available."""
    triggered = Signal()
    _pressed = Signal(int)

    def __init__(self, vk: int, mac_keycode: int, parent=None):
        super().__init__(parent)
        # Leave the native callback before entering UI code, and recheck ownership
        # in case the call ends while the press is in Qt's queue.
        self._pressed.connect(self._deliver, Qt.QueuedConnection)
        if sys.platform == 'win32':
            driver = _WindowsHotkey(self._pressed.emit, vk=vk)
        elif sys.platform == 'darwin':
            driver = _MacHotkey(self._pressed.emit, keycode=mac_keycode)
        else:
            driver = None
        self._driver = driver
        if driver is not None:
            self.destroyed.connect(lambda: driver.unregister())

    def register(self) -> bool:
        if self._driver is None or not QThread.isMainThread() or QCoreApplication.instance() is None:
            return False
        try:
            return self.thread().isCurrentThread() and (bool(self._driver.token) or self._driver.register())
        except (OSError, AttributeError, RuntimeError, ct.ArgumentError):
            # The platform API or Qt dispatcher may be unavailable.
            return False

    def unregister(self) -> None:
        if self._driver is not None and self._driver.token:
            if not QThread.isMainThread():
                raise RuntimeError('Unregister global shortcut on the Qt main thread.')
            self._driver.unregister()

    @Slot(int)
    def _deliver(self, token):
        if self._driver is not None and self._driver.token == token:
            self.triggered.emit()


class MuteHotkey(_GlobalHotkey):
    """Ctrl+Alt+M (Windows) / Control+Option+M (macOS) to toggle outgoing mute."""

    def __init__(self, parent=None):
        super().__init__(ord('M'), 0x2E, parent)


class InterruptHotkey(_GlobalHotkey):
    """Ctrl+Alt+X (Windows) / Control+Option+X (macOS) to immediately flush outgoing speech."""

    def __init__(self, parent=None):
        super().__init__(ord('X'), 0x07, parent)


_WM_HOTKEY = 0x0312
_CTRL_ALT = 0x0002 | 0x0001
_MOD_NOREPEAT = 0x4000


class _WindowsHotkey(QAbstractNativeEventFilter):
    def __init__(self, press, *, vk: int = ord('M')):
        super().__init__()
        self.press = press
        self.vk = vk
        self.token = 0

    def register(self):
        api = self.api = ct.WinDLL('user32')
        api.RegisterHotKey.argtypes = [wintypes.HWND, ct.c_int, wintypes.UINT, wintypes.UINT]
        api.UnregisterHotKey.argtypes = [wintypes.HWND, ct.c_int]
        api.RegisterHotKey.restype = api.UnregisterHotKey.restype = wintypes.BOOL
        # NULL HWND binds to this thread, not to a window that Qt may recreate.
        token = next(_ids) % 0xBFFF + 1  # Application IDs are below 0xC000.
        if not api.RegisterHotKey(None, token, _CTRL_ALT | _MOD_NOREPEAT, self.vk):
            return False
        try:
            QCoreApplication.instance().installNativeEventFilter(self)
        except Exception:
            api.UnregisterHotKey(None, token)
            raise
        self.token = token
        self.last_time = None
        return True

    def unregister(self):
        token, self.token = self.token, 0
        if token:
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self)
            self.api.UnregisterHotKey(None, token)

    def nativeEventFilter(self, event_type, message):
        if not self.token or event_type not in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            return False, 0
        # PySide's size-zero VoidPtr is false even when it points to a valid MSG.
        address = int(message) if message is not None else 0
        if not address:
            return False, 0
        msg = wintypes.MSG.from_address(address)
        if (msg.message != _WM_HOTKEY or msg.hWnd or msg.wParam != self.token or
                msg.lParam & ~_MOD_NOREPEAT != (self.vk << 16 | _CTRL_ALT)):
            return False, 0
        if msg.time != self.last_time:
            self.last_time = msg.time
            self.press(self.token)
        return True, 0


class _HotKeyID(ct.Structure):
    _fields_ = [('signature', ct.c_uint32), ('id', ct.c_uint32)]


class _EventType(ct.Structure):
    _fields_ = [('eventClass', ct.c_uint32), ('eventKind', ct.c_uint32)]


_KEYBOARD = int.from_bytes(b'keyb', 'big')
_SIGNATURE = int.from_bytes(b'Duol', 'big')
_DIRECT_OBJECT = int.from_bytes(b'----', 'big')
_HOTKEY_ID = int.from_bytes(b'hkid', 'big')
_PRESSED, _RELEASED = 5, 6
_NOT_HANDLED = -9874
_Handler = ct.CFUNCTYPE(ct.c_int32, ct.c_void_p, ct.c_void_p, ct.c_void_p)
_active = {}


# Carbon retains the function pointer. Keep it alive for the process and pass
# only an integer token as user data, never a pointer to a Python/Qt object.
@_Handler
def _carbon_event(_next, event, token):
    try:
        driver = _active.get(token)
        if driver is not None and event:
            return driver.handle(event)
    except Exception:
        pass  # No Python exception may cross the C callback boundary.
    return _NOT_HANDLED


def _carbon():
    api = ct.CDLL('/System/Library/Frameworks/Carbon.framework/Carbon')
    ptr, uint, status = ct.c_void_p, ct.c_uint32, ct.c_int32
    for name, result, args in (
        ('GetApplicationEventTarget', ptr, []),
        ('RegisterEventHotKey', status, [uint, uint, _HotKeyID, ptr, uint, ct.POINTER(ptr)]),
        ('UnregisterEventHotKey', status, [ptr]),
        ('InstallEventHandler', status, [ptr, _Handler, uint, ct.POINTER(_EventType), ptr, ct.POINTER(ptr)]),
        ('RemoveEventHandler', status, [ptr]),
        ('GetEventKind', uint, [ptr]),
        ('GetEventParameter', status, [ptr, uint, uint, ptr, ct.c_size_t, ptr, ptr]),
    ):
        function = getattr(api, name)
        function.argtypes, function.restype = args, result
    return api


class _MacHotkey:
    def __init__(self, press, *, keycode: int = 0x2E):
        self.press = press
        self.keycode = keycode
        self.token = 0

    def register(self):
        api = self.api = _carbon()
        target = api.GetApplicationEventTarget()
        if not target:
            return False
        token = next(_ids)
        identity = _HotKeyID(_SIGNATURE, token)
        key, handler = ct.c_void_p(), ct.c_void_p()
        events = (_EventType * 2)((_KEYBOARD, _PRESSED), (_KEYBOARD, _RELEASED))
        # controlKey | optionKey. No event taps or permission prompts.
        if api.RegisterEventHotKey(self.keycode, 0x1000 | 0x0800, identity, target, 0, ct.byref(key)) or not key:
            return False
        try:
            if api.InstallEventHandler(target, _carbon_event, 2, events, token, ct.byref(handler)) or not handler:
                return False
            self.key, self.handler = key, handler
            self.down = False
            self.token = token
            _active[token] = self
            return True
        finally:
            if not self.token:
                api.UnregisterEventHotKey(key)

    def unregister(self):
        token, self.token = self.token, 0
        if token:
            _active.pop(token, None)
            self.api.UnregisterEventHotKey(self.key)
            self.api.RemoveEventHandler(self.handler)

    def handle(self, event):
        identity = _HotKeyID()
        status = self.api.GetEventParameter(event, _DIRECT_OBJECT, _HOTKEY_ID, None,
                                            ct.sizeof(identity), None, ct.byref(identity))
        if status or identity.signature != _SIGNATURE or identity.id != self.token:
            return _NOT_HANDLED
        kind = self.api.GetEventKind(event)
        if kind == _RELEASED:
            self.down = False
        elif kind == _PRESSED:
            if not self.down:
                self.down = True
                self.press(self.token)
        else:
            return _NOT_HANDLED
        return 0
