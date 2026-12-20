"""Offscreen Qt dispatch with simulated Win32 and Carbon APIs; no keyboard input."""
import ctypes as ct
from ctypes import wintypes
import sys
import unittest
from unittest.mock import patch

from PySide6.QtCore import QByteArray, QEvent, QObject, QThread
from PySide6.QtWidgets import QApplication
from shiboken6 import VoidPtr

from duologue import hotkey
from duologue.hotkey import INTERRUPT_SHORTCUT, InterruptHotkey, MUTE_SHORTCUT, MuteHotkey


class _ShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test_hotkey', '-platform', 'offscreen'])

    def setUp(self):
        self.enterContext(patch.object(hotkey, 'sys', platform=self.platform))
        self.win = self.enterContext(patch.object(ct, 'WinDLL', create=True))
        self.mac = self.enterContext(patch.object(ct, 'CDLL'))
        self.parent = QObject()
        self.shortcut = MuteHotkey(self.parent)
        self.addCleanup(self.shortcut.unregister)
        presses = self.presses = []
        self.shortcut.triggered.connect(lambda: presses.append(QThread.isMainThread()))

    def destroy_parent(self):
        self.parent.deleteLater()
        self.app.sendPostedEvents(self.parent, QEvent.DeferredDelete)
        self.app.processEvents()


class WindowsTests(_ShortcutTests):
    platform = 'win32'

    def setUp(self):
        super().setUp()
        self.api = self.win.return_value
        self.api.RegisterHotKey.return_value = 1
        self.install = self.enterContext(patch.object(self.app, 'installNativeEventFilter',
                                                      wraps=self.app.installNativeEventFilter))
        self.remove = self.enterContext(patch.object(self.app, 'removeNativeEventFilter',
                                                     wraps=self.app.removeNativeEventFilter))

    def event(self, event_type=b'windows_generic_MSG', **fields):
        token = self.api.RegisterHotKey.call_args.args[1]
        values = dict(message=0x0312, wParam=token, lParam=0x004D0003, time=100)
        msg = wintypes.MSG(**(values | fields))
        receiver = self.install.call_args.args[0]
        # Qt supplies a size-zero VoidPtr, which is false even at a valid address.
        return receiver.nativeEventFilter(QByteArray(event_type), VoidPtr(ct.addressof(msg), 0, False))

    def test_display_and_exact_thread_shortcut(self):
        self.assertEqual(MUTE_SHORTCUT, 'Control+Option+M' if sys.platform == 'darwin' else 'Ctrl+Alt+M')
        self.win.assert_not_called()
        self.assertTrue(self.shortcut.register())
        self.assertTrue(self.shortcut.register())
        token = self.api.RegisterHotKey.call_args.args[1]
        self.assertTrue(0 < token < 0xC000)
        self.api.RegisterHotKey.assert_called_once_with(None, token, 0x4003, ord('M'))
        self.install.assert_called_once()
        receiver = self.install.call_args.args[0]
        self.assertEqual(receiver.nativeEventFilter(b'windows_generic_MSG', 0), (False, 0))
        self.assertEqual(self.event(b'other'), (False, 0))
        for fields in (dict(message=0x0100), dict(wParam=token + 1), dict(hWnd=123),
                       dict(lParam=0x004D0002), dict(lParam=0x004E0003)):
            self.assertEqual(self.event(**fields), (False, 0))
        self.assertEqual(self.event(), (True, 0))
        self.assertEqual(self.event(b'windows_dispatcher_MSG'), (True, 0))  # same native press
        self.assertEqual(self.event(b'windows_dispatcher_MSG', time=200, lParam=0x004D4003), (True, 0))
        self.app.processEvents()
        self.assertEqual(self.presses, [True, True])
        self.shortcut.unregister()
        self.shortcut.unregister()
        self.api.UnregisterHotKey.assert_called_once_with(None, token)
        self.remove.assert_called_once_with(self.install.call_args.args[0])
        self.assertEqual(self.event(time=300), (False, 0))

    def test_conflict_never_unregisters_another_owner_and_can_retry(self):
        self.api.RegisterHotKey.return_value = 0
        self.assertFalse(self.shortcut.register())
        self.shortcut.unregister()
        self.install.assert_not_called()
        self.api.UnregisterHotKey.assert_not_called()
        self.api.RegisterHotKey.return_value = 1
        self.assertTrue(self.shortcut.register())
        self.assertFalse(self.presses)

    def test_missing_api_or_filter_failure_rolls_back(self):
        self.win.side_effect = OSError('unavailable')
        self.assertFalse(self.shortcut.register())
        self.win.side_effect = None
        self.install.side_effect = RuntimeError('no dispatcher')
        self.assertFalse(self.shortcut.register())
        self.api.UnregisterHotKey.assert_called_once_with(None, self.api.RegisterHotKey.call_args.args[1])

    def test_stop_cancels_queued_press_and_old_native_messages(self):
        self.assertTrue(self.shortcut.register())
        old = self.api.RegisterHotKey.call_args.args[1]
        self.assertEqual(self.event(), (True, 0))
        self.shortcut.unregister()
        self.assertTrue(self.shortcut.register())
        self.assertEqual(self.event(wParam=old), (False, 0))
        self.app.processEvents()
        self.assertFalse(self.presses)
        self.assertEqual(self.event(), (True, 0))
        self.destroy_parent()
        self.assertFalse(self.presses)
        self.assertEqual(self.remove.call_count, 2)
        self.assertEqual(self.api.UnregisterHotKey.call_count, 2)
        self.assertEqual(self.event(time=200), (False, 0))

    def test_interrupt_hotkey_coexists_with_mute_hotkey(self):
        self.assertEqual(INTERRUPT_SHORTCUT, 'Control+Option+X' if sys.platform == 'darwin' else 'Ctrl+Alt+X')
        interrupt = InterruptHotkey(self.parent)
        self.addCleanup(interrupt.unregister)
        hits = []
        interrupt.triggered.connect(lambda: hits.append(True))
        self.assertTrue(self.shortcut.register())
        self.assertTrue(interrupt.register())
        mute_token = self.api.RegisterHotKey.call_args_list[0].args[1]
        int_token = self.api.RegisterHotKey.call_args_list[1].args[1]
        self.assertNotEqual(mute_token, int_token)
        self.assertEqual(self.api.RegisterHotKey.call_args_list[1].args[3], ord('X'))
        msg = wintypes.MSG(message=0x0312, wParam=int_token, lParam=(ord('X') << 16 | 0x0003), time=500)
        int_filter = self.install.call_args_list[1].args[0]
        mute_filter = self.install.call_args_list[0].args[0]
        self.assertEqual(mute_filter.nativeEventFilter(QByteArray(b'windows_generic_MSG'), VoidPtr(ct.addressof(msg), 0, False)), (False, 0))
        self.assertEqual(int_filter.nativeEventFilter(QByteArray(b'windows_generic_MSG'), VoidPtr(ct.addressof(msg), 0, False)), (True, 0))
        self.app.processEvents()
        self.assertEqual(hits, [True])
        self.assertFalse(self.presses)


def _write_handle(value):
    def write(*args):
        ct.cast(args[-1], ct.POINTER(ct.c_void_p))[0] = value
        return 0
    return write


class MacTests(_ShortcutTests):
    platform = 'darwin'

    def setUp(self):
        super().setUp()
        self.api = self.mac.return_value
        self.api.GetApplicationEventTarget.return_value = 0x100000001
        self.api.RegisterEventHotKey.side_effect = _write_handle(0x100000002)
        self.api.InstallEventHandler.side_effect = _write_handle(0x100000003)

    def event(self, kind=5, *, signature=0x44756F6C, identity=None, context=None, status=0):
        _, callback, _, _, token, _ = self.api.InstallEventHandler.call_args.args

        def read(*args):
            words = ct.cast(args[-1], ct.POINTER(ct.c_uint32))
            words[0] = signature
            words[1] = token if identity is None else identity
            return status

        self.api.GetEventParameter.side_effect = read
        self.api.GetEventKind.return_value = kind
        return callback(None, 0x100000004, token if context is None else context)

    def test_registration_and_one_press_per_release(self):
        self.mac.assert_not_called()
        self.assertTrue(self.shortcut.register())
        self.assertTrue(self.shortcut.register())
        self.api.RegisterEventHotKey.assert_called_once()
        code, modifiers, identity, target, options, _ = self.api.RegisterEventHotKey.call_args.args
        self.assertEqual((code, modifiers, target, options), (0x2E, 0x1800, 0x100000001, 0))
        self.assertIs(self.api.GetApplicationEventTarget.restype, ct.c_void_p)
        self.assertEqual((identity.signature, ct.sizeof(identity)), (0x44756F6C, 8))
        self.api.InstallEventHandler.assert_called_once()
        receiver, _, count, types, token, _ = self.api.InstallEventHandler.call_args.args
        self.assertEqual((receiver, count, token), (target, 2, identity.id))
        self.assertEqual([(t.eventClass, t.eventKind) for t in types], [(0x6B657962, 5), (0x6B657962, 6)])
        for mismatch in (dict(signature=123), dict(identity=token + 1), dict(status=-1), dict(kind=7)):
            self.assertEqual(self.event(**mismatch), -9874)
        for kind in (5, 5, 5, 6, 5):
            self.assertEqual(self.event(kind), 0)
        self.assertEqual(self.api.GetEventParameter.call_args.args[1:6], (0x2D2D2D2D, 0x686B6964, None, 8, None))
        self.app.processEvents()
        self.assertEqual(self.presses, [True, True])
        self.shortcut.unregister()
        self.shortcut.unregister()
        self.api.UnregisterEventHotKey.assert_called_once()
        self.api.RemoveEventHandler.assert_called_once()
        self.assertEqual(self.api.UnregisterEventHotKey.call_args.args[0].value, 0x100000002)
        self.assertEqual(self.api.RemoveEventHandler.call_args.args[0].value, 0x100000003)

    def test_conflict_does_not_touch_an_existing_registration(self):
        self.api.RegisterEventHotKey.side_effect = None
        self.api.RegisterEventHotKey.return_value = -9878
        self.assertFalse(self.shortcut.register())
        self.shortcut.unregister()
        self.api.InstallEventHandler.assert_not_called()
        self.api.UnregisterEventHotKey.assert_not_called()
        self.api.RemoveEventHandler.assert_not_called()

    def test_partial_installation_releases_only_our_key(self):
        self.api.InstallEventHandler.side_effect = None
        self.api.InstallEventHandler.return_value = -1
        self.assertFalse(self.shortcut.register())
        self.shortcut.unregister()
        self.api.UnregisterEventHotKey.assert_called_once()
        self.api.RemoveEventHandler.assert_not_called()
        self.assertEqual(self.event(), -9874)

    def test_late_callback_and_queued_presses_after_stop_or_destruction(self):
        self.assertTrue(self.shortcut.register())
        old = self.api.InstallEventHandler.call_args.args[4]
        self.assertEqual(self.event(), 0)
        self.shortcut.unregister()
        self.assertEqual(self.event(), -9874)
        self.assertTrue(self.shortcut.register())
        self.assertEqual(self.event(context=old), -9874)
        self.assertEqual(self.event(identity=old), -9874)
        self.app.processEvents()
        self.assertFalse(self.presses)
        self.assertEqual(self.event(), 0)
        self.destroy_parent()
        self.assertEqual(self.event(), -9874)
        self.assertFalse(self.presses)
        self.assertEqual(self.api.UnregisterEventHotKey.call_count, 2)
        self.assertEqual(self.api.RemoveEventHandler.call_count, 2)

    def test_mac_interrupt_hotkey_uses_x_keycode(self):
        interrupt = InterruptHotkey(self.parent)
        self.addCleanup(interrupt.unregister)
        self.assertTrue(interrupt.register())
        code, modifiers, _, _, _, _ = self.api.RegisterEventHotKey.call_args.args
        self.assertEqual((code, modifiers), (0x07, 0x1800))


if __name__ == '__main__':
    unittest.main()
