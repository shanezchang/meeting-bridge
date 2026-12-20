"""Duologue — local desktop meeting interpreter. Starts idle, no meeting bot or server."""
import asyncio
import json
import sys
import threading
import wave
from functools import partial
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QThread, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox

from duologue import __version__
from duologue.audition import audition
from duologue.glossary import Glossary, PATH as GLOSSARY_PATH, simplify
from duologue.glossary_dialog import GlossaryDialog
from duologue.hotkey import InterruptHotkey, MuteHotkey
from duologue.i18n import detect_os_lang
from duologue.live import Call, CallError, credential_available, tls_context
from duologue.onboarding import QuickStartDialog
from duologue.preflight import PreflightDialog
from duologue.prefs import PATH as SETTINGS_PATH, Settings, load_settings, save_settings
from duologue.ui import WINDOW_TITLE, Window
from duologue.voice_clone import VoiceCloneDialog

MACOS = sys.platform == 'darwin'
if MACOS:
    from duologue import mac_native
    from duologue.mac_audio import devices, probe_inputs, PreviewPlayer
else:
    import win32api
    import win32event
    import win32gui
    import winerror
    from duologue.audio import devices, headphone_names, probe_inputs
    from duologue.live import set_windows_key

SAMPLES = (Path(sys._MEIPASS) / 'samples' if getattr(sys, 'frozen', False)
           else Path(__file__).resolve().parent / 'samples')


def _resource(*parts):
    base = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2]
    return base.joinpath(*parts)


def show_about(window):
    box = QMessageBox(window)
    box.setWindowTitle('关于 Duologue')
    box.setTextFormat(Qt.RichText)
    box.setText('<h3 style="margin:0 0 6px">Duologue</h3>'
                '<p style="margin:0">本地会议同传 · 普通话与英语</p>'
                f'<p style="margin:4px 0 0">版本 {QApplication.applicationVersion()}</p>'
                '<p style="margin:10px 0 0;color:#53686D">© 2026 Shane Chang</p>')
    box.setIconPixmap(QIcon(str(_resource('assets', 'icon.png'))).pixmap(112, 112))
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()


def _build_menu(window, control):
    menu = window.menuBar()
    app_menu = menu.addMenu('Duologue')
    about = app_menu.addAction('关于 Duologue')
    about.setMenuRole(QAction.MenuRole.AboutRole)
    about.triggered.connect(lambda: show_about(window))
    key = app_menu.addAction('设置密钥…')
    key.setShortcut(QKeySequence('Ctrl+,'))
    key.setMenuRole(QAction.MenuRole.PreferencesRole)
    key.triggered.connect(lambda: control.set_key())
    glossary = app_menu.addAction('术语库…')
    glossary.triggered.connect(lambda: control.edit_glossary())
    app_menu.addSeparator()
    quit_action = app_menu.addAction('退出 Duologue')
    quit_action.setShortcut(QKeySequence.Quit)
    quit_action.setMenuRole(QAction.MenuRole.QuitRole)
    quit_action.triggered.connect(QApplication.instance().quit)


def _preview_player(cancel):
    if MACOS:
        return PreviewPlayer(cancel)
    import sounddevice as sd

    # A friendly name alone can be changed on virtual endpoints. Never use the default.
    hardware = headphone_names()
    phones = [d for d in sd.query_devices() if d['max_output_channels'] and d['name'] in hardware and
              sd.query_hostapis(d['hostapi'])['name'] == 'Windows WASAPI']
    if len(phones) != 1:
        raise CallError('请只连接一副可识别的实体耳机，再试一次。')
    device = phones[0]
    return sd.RawOutputStream(device=device['index'], samplerate=24000, channels=1, dtype='int16',
                              extra_settings=sd.WasapiSettings(auto_convert=True))


def preview(cancel, caption):
    streams = json.loads((SAMPLES / 'result.json').read_text(encoding='utf-8'))['streams']
    with _preview_player(cancel) as player:
        for leg, data, filename in [('me', streams[0], 'zh-to-en.wav'), ('them', streams[1], 'en-source.wav')]:
            if cancel.is_set():
                return
            original, translation = data['input_text'], data['translation']
            if leg == 'me':
                original = simplify(original)
            else:
                translation = simplify(translation)
            caption(leg, original, translation, True)
            with wave.open(str(SAMPLES / filename), 'rb') as source:
                while block := source.readframes(1200):
                    if cancel.is_set():
                        player.abort()
                        return
                    player.write(block)


class Worker(QThread):
    status = Signal(str, str)
    routes = Signal(str, str, str)
    line = Signal(str, str, str, bool)

    def __init__(self, options, glossary):
        super().__init__()
        self.cancel = threading.Event()
        self.error = ''
        self.call = (Call(options, self.status.emit, self.line.emit, glossary, routes=self.routes.emit)
                     if options else None)

    def run(self):
        try:
            if self.call:
                asyncio.run(self.call.run())
            else:
                preview(self.cancel, self.line.emit)
        except CallError as e:
            self.error = str(e)
        except Exception:
            # Never expose URLs, control frames or provider messages in the UI or a file.
            self.error = '连接或音频处理失败，已停止。请刷新设备并检查网络。' if self.call else '无法播放示例，请检查耳机连接。'

    def stop(self):
        self.cancel.set()
        if self.call:
            self.call.stop()


class DeviceScan(QThread):
    def __init__(self, parent, credential_ready):
        super().__init__(parent)
        self.credential_ready = credential_ready
        self.result = None
        self.stale = False

    def run(self):
        try:
            self.result = dict(devices(), credential=self.credential_ready or credential_available())
        except Exception:
            self.result = None


class Controller(QObject):
    def __init__(self, window, glossary_path=GLOSSARY_PATH, settings_path=SETTINGS_PATH):
        super().__init__(window)
        self.window = window
        self.worker = self.scan = self.check_dialog = None
        self.shutting_down = False
        self.hotkey = MuteHotkey(self)
        self.hotkey.triggered.connect(self.toggle_mute)
        self.interrupt_hotkey = InterruptHotkey(self)
        self.interrupt_hotkey.triggered.connect(self.interrupt_outgoing)
        window.preflight.clicked.connect(self.check_devices)
        window.clone_voice.clicked.connect(self.open_voice_clone)
        window.guide_btn.clicked.connect(self.open_quickstart)
        self.credential_ready = False
        self._did_auto_quickstart = False
        self.glossary_path = glossary_path
        self.settings_path = settings_path
        self.settings = load_settings(
            self.settings_path,
            default_lang=detect_os_lang() if settings_path == SETTINGS_PATH else 'zh',
        )
        window.apply_settings(self.settings)
        window.settings_changed.connect(self.update_settings)
        self.glossary = None
        self.load_glossary()
        window.glossary.clicked.connect(self.edit_glossary)
        window.transcript.term_requested.connect(self.edit_glossary)
        window.refresh_requested.connect(self.refresh)
        window.start_requested.connect(self.start)
        window.demo_requested.connect(lambda: self.start(None))
        window.mute_requested.connect(self.mute)
        window.interrupt_requested.connect(self.interrupt_outgoing)
        window.stop_requested.connect(self.stop)
        window.install_requested.connect(self.install)
        window.key_button.clicked.connect(self.set_key)
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.refresh(manual=False))
        self.timer.start(3000)
        self.refresh()

    def load_glossary(self):
        try:
            self.glossary = Glossary.load(self.glossary_path)
        except ValueError as exc:
            self.glossary = None
            self.window.set_glossary_badge(0, str(exc))
            return
        self.window.set_glossary_badge(len(self.glossary.active))

    @Slot()
    @Slot(str)
    def edit_glossary(self, selected=''):
        if self.worker or self.check_dialog:
            return
        if self.glossary is None:
            self.load_glossary()
            if self.glossary is None:
                self.window.set_state('error', self.window.glossary.toolTip())
                return
        editor = GlossaryDialog(self.window, self.glossary, self.glossary_path, selected)
        if editor.exec():
            self.load_glossary()
        editor.deleteLater()

    @Slot(object)
    def update_settings(self, settings: Settings):
        self.settings = settings.normalized()
        save_settings(self.settings, self.settings_path)

    @Slot()
    def open_quickstart(self):
        if self.worker or self.check_dialog or self.shutting_down:
            return
        w = self.window
        options = w.selection()
        devices_snap = w._devices or {}
        mics = devices_snap.get('mics') or []
        mic_id = w.mic.currentData() or (mics[0][0] if mics else None)
        mic_label = next((name for mid, name in mics if mid == mic_id), '') if mic_id else ''
        listen = partial(
            audition, probe_inputs=probe_inputs, preview_player=_preview_player,
            voice=options['voice'], engine=options['engine'], glossary=self.glossary,
            context=options.get('context', ''),
            cloned_voice_id=options.get('cloned_voice_id', ''),
            cloned_voice_name=options.get('cloned_voice_name', ''),
        )

        def set_key_inline() -> bool:
            self._save_key_modal(parent=dialog)
            return credential_available()

        dialog = QuickStartDialog(
            w,
            has_key=self.credential_ready or credential_available(),
            mic_id=mic_id,
            mic_label=mic_label,
            audition_fn=listen,
            on_set_key=set_key_inline,
            on_install_cable=self.install,
            has_cable=bool(devices_snap.get('cables')),
        )
        dialog.use_subtitles_requested.connect(w.subtitles.click)
        was_running = self.timer.isActive()
        self.timer.stop()
        if self.scan:
            self.scan.stale = True
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            if not self.settings.onboarding_seen:
                self.update_settings(Settings(
                    voice=self.settings.voice, engine=self.settings.engine, context=self.settings.context,
                    cloned_voice_id=self.settings.cloned_voice_id, cloned_voice_name=self.settings.cloned_voice_name,
                    lang=self.settings.lang, onboarding_seen=True,
                ))
            if was_running and not self.shutting_down:
                self.timer.start()
                self.refresh()

    @Slot()
    def open_voice_clone(self, parent_dialog=None):
        if self.worker or self.shutting_down:
            return
        if parent_dialog is None and self.check_dialog is not None:
            return
        w = self.window
        mic = w.mic.currentData()
        if not mic:
            QMessageBox.information(parent_dialog or w, '请先选择实体麦克风', '声线克隆需要使用已连接的物理麦克风，请先连接并选择麦克风。')
            return
        if not self.credential_ready and not credential_available():
            QMessageBox.information(parent_dialog or w, '请先设置 Gemini 密钥', '声线克隆需要有效的 Gemini API 密钥，请先在主窗口点击「设置密钥」。')
            return
        host = parent_dialog or w
        dialog = VoiceCloneDialog(host, self.settings, mic, probe_inputs, _preview_player)

        def on_updated(new_settings: Settings):
            self.update_settings(new_settings)
            self.window.apply_settings(self.settings)

        dialog.settings_updated.connect(on_updated)
        was_running = self.timer.isActive()
        self.timer.stop()
        if self.scan:
            self.scan.stale = True
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            if was_running and not self.shutting_down and self.check_dialog is None:
                self.timer.start()
                self.refresh()

    @Slot()
    def check_devices(self):
        if self.worker or self.check_dialog or self.shutting_down:
            return
        w = self.window
        options = dict(w.selection(), duplex=w.duplex.isChecked())
        snapshot = None if w._scan_error else w._devices
        listen = partial(
            audition, probe_inputs=probe_inputs, preview_player=_preview_player,
            voice=options['voice'], engine=options['engine'], glossary=self.glossary,
            context=options.get('context', ''),
            cloned_voice_id=options.get('cloned_voice_id', ''),
            cloned_voice_name=options.get('cloned_voice_name', ''),
        )
        dialog = self.check_dialog = PreflightDialog(
            w, options, snapshot, probe_inputs, listen, on_clone=self.open_voice_clone,
        )
        self.timer.stop()
        if self.scan:
            self.scan.stale = True
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            self.check_dialog = None
            if not self.shutting_down:
                self.timer.start()
                self.refresh()

    def refresh(self, manual=True):
        if self.worker or self.scan or self.check_dialog or self.shutting_down or QApplication.activePopupWidget():
            return
        self.scan = DeviceScan(self, self.credential_ready and not manual)
        self.scan.finished.connect(self.scanned)
        self.scan.start()

    @Slot()
    def scanned(self):
        task, self.scan = self.scan, None
        task.deleteLater()
        if task.stale:
            if self.timer.isActive():
                self.refresh()
            return
        if self.worker or QApplication.activePopupWidget():
            return
        if task.result is not None:
            self.credential_ready = task.result['credential']
        self.window.set_devices(task.result)
        # Offer Quick Start once automatically only for brand-new users with no saved API key.
        if (not self._did_auto_quickstart and task.result is not None
                and not self.credential_ready and not self.settings.onboarding_seen
                and self.window.isVisible() and not self.window.testAttribute(Qt.WA_DontShowOnScreen)):
            self._did_auto_quickstart = True
            QTimer.singleShot(150, self.open_quickstart)

    @Slot(object)
    def start(self, options):
        if self.worker or self.check_dialog or self.shutting_down:
            return
        self.timer.stop()
        if self.scan:
            self.scan.stale = True
        task = self.worker = Worker(options, self.glossary)
        task.line.connect(self.on_line)
        task.status.connect(self.on_status)
        task.routes.connect(self.on_routes)
        task.finished.connect(self.finished)
        if options and MACOS:
            permissions = '屏幕与系统音频录制' + ('及麦克风' if options['mic'] is not None else '')
            self.window.set_state('starting', f'正在连接，首次请允许{permissions}权限。')
        task.start()

    @Slot(str, str, str, bool)
    def on_line(self, leg, source, target, final):
        if self.worker and not self.worker.cancel.is_set():
            self.window.caption(leg, source, target, final)

    @Slot(str, str)
    def on_status(self, name, detail):
        if self.worker and not self.worker.cancel.is_set():
            if (name == 'live' and self.worker.call and self.worker.call.duplex
                    and self.window.hotkey_available is None):
                self.window.hotkey_available = self.hotkey.register()
                self.window.interrupt_hotkey_available = self.interrupt_hotkey.register()
            self.window.set_state(name, detail)

    @Slot(str, str, str)
    def on_routes(self, incoming, outgoing, warning):
        if self.worker and not self.worker.cancel.is_set():
            self.window.set_routes(incoming, outgoing, warning)

    @Slot()
    def finished(self):
        task, self.worker = self.worker, None
        self.hotkey.unregister()
        self.interrupt_hotkey.unregister()
        self.window.set_state('error' if task.error else 'idle', task.error)
        task.deleteLater()
        if not self.shutting_down:
            self.timer.start()
            self.refresh()

    @Slot()
    def toggle_mute(self):
        if (self.worker and self.worker.call and self.worker.call.duplex
                and not self.worker.cancel.is_set() and self.window._state == 'live'):
            self.window.mute.click()

    @Slot()
    def interrupt_outgoing(self):
        if (self.worker and self.worker.call and self.worker.call.duplex
                and not self.worker.cancel.is_set() and self.window._state == 'live'):
            self.worker.call.interrupt_outgoing()

    @Slot(bool)
    def mute(self, muted):
        if self.worker and self.worker.call:
            self.worker.call.mute(muted)

    @Slot()
    def stop(self):
        self.hotkey.unregister()
        self.interrupt_hotkey.unregister()
        if self.worker:
            self.worker.stop()

    @Slot()
    def shutdown(self):
        self.shutting_down = True
        self.timer.stop()
        self.hotkey.unregister()
        self.interrupt_hotkey.unregister()
        if self.check_dialog:
            self.check_dialog.shutdown()
        if self.scan:
            self.scan.stale = True
            self.scan.wait()
        if self.worker:
            self.worker.stop()
            self.worker.wait()

    def _save_key_modal(self, parent=None):
        host = parent or self.window
        dialog = QInputDialog(host)
        dialog.setWindowTitle('Gemini API 密钥')
        store = '此 Mac 的登录钥匙串' if MACOS else '当前用户的 Windows 凭据管理器'
        dialog.setLabelText(f'仅保存到{store}。\n输入新密钥并保存会替换原值。')
        dialog.setTextEchoMode(QLineEdit.Password)
        dialog.setOkButtonText('保存到钥匙串' if MACOS else '保存到凭据管理器')
        dialog.setCancelButtonText('取消')
        try:
            if not dialog.exec():
                return
            try:
                save = mac_native.set_key if MACOS else set_windows_key
                save(dialog.textValue().strip())
            except (OSError, ValueError):
                QMessageBox.warning(host, '未能保存', f'请检查密钥格式和{store}的访问权限。')
                return
            if self.scan:
                self.scan.stale = True
            self.credential_ready = False
            self.window.set_state('idle')
            self.refresh()
        finally:
            dialog.setTextValue('')
            dialog.deleteLater()

    @Slot()
    def set_key(self):
        if self.worker or self.check_dialog:
            return
        self._save_key_modal()

    @Slot()
    def install(self):
        if self.worker:
            return
        if MACOS:
            answer = QMessageBox.question(self.window, '获取 BlackHole 2ch',
                '双向同传需单独安装 BlackHole 2ch。安装后请保持 Mac 输出为实体耳机，仅在会议中将麦克风选为 BlackHole 2ch。'
                '\n\n只看字幕无需安装。要打开官方下载页吗？',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer == QMessageBox.Yes:
                QDesktopServices.openUrl(QUrl('https://existential.audio/blackhole/'))
            return
        answer = QMessageBox.question(self.window, '获取 VB-CABLE',
            '双向同传需要单独安装 VB-CABLE。若已安装，请先在 Windows 声音设置中启用 CABLE Input 和 CABLE Output。\n\n'
            '安装驱动前请退出会议。安装并重启后，检查系统默认播放仍为耳机或音箱。\n\n要打开 VB-Audio 官方下载页吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl('https://vb-audio.com/Cable/'))


def check_package():
    """Offline release check, independent of any open meeting or existing instance."""
    from tempfile import TemporaryDirectory

    import websockets
    from PySide6.QtCore import Qt

    app = QApplication([sys.argv[0]])
    window = Window()
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.show()
    with TemporaryDirectory(prefix='duologue-check-') as folder:
        path = Path(folder) / 'test.dat'
        settings_file = Path(folder) / 'settings.json'
        editor = GlossaryDialog(window, Glossary(), path)
        editor.paste_rows('Northlight\n星澜科技\tBlueport Labs')
        if MACOS:
            # Do not create a persistent Keychain item or require an API key at build time.
            if not mac_native.test_crypto():
                return 6
        else:
            editor.save.click()
        control = Controller(window, path, settings_file)
        control.scan.finished.connect(app.quit, Qt.QueuedConnection)
        if control.scan.isFinished():
            QTimer.singleShot(0, app.quit)
        app.exec()
        book = editor._draft() if MACOS else control.glossary
        if (not book or book.hints('me')[0] != ['Northlight', '星澜科技']
                or book.hints('them')[0] != ['Northlight', 'Blueport Labs']):
            return 6
        from duologue.dsp import AudioPreprocessor, TempoCatchup
        from duologue.glossary import Term
        from duologue.i18n import tr
        from duologue.verify import check_critical_mismatch
        dsp = AudioPreprocessor()
        out = dsp.process(bytes(2400)) + dsp.process(bytes(2400)) + dsp.process(bytes(2400))
        if len(out) < 1 or len(out[0]) != 3200:
            return 10
        if not TempoCatchup().process(bytes(4800), 1.14):
            return 10
        if '数字' not in check_critical_mismatch('me', '起订量500件', 'MOQ is 5,000 units'):
            return 10
        if tr('mode_duplex', 'en') != 'Two-way':
            return 10
        portable = Glossary([Term('起订量', 'MOQ', True, '外贸')]).export_portable('check-1234')
        if len(Glossary.import_portable(portable, 'check-1234').terms) != 1:
            return 10
    if control.scan or window._devices is None or window.primary.isEnabled() or window.meeting.currentData() is not None:
        return 1
    if not MACOS:
        import sounddevice
        import win32timezone  # CredRead imports this only when a credential exists.
        sounddevice.get_portaudio_version()
        if not control.credential_ready and not window.key_button.isVisible():
            return 5
    if simplify('會議') != '会议' or not callable(websockets.connect):
        return 2
    tls_context()
    if len(json.loads((SAMPLES / 'result.json').read_text(encoding='utf-8'))['streams']) != 2:
        return 3
    for name in ('zh-to-en.wav', 'en-source.wav'):
        with wave.open(str(SAMPLES / name), 'rb') as file:
            if file.getframerate() != 24000 or not file.readframes(1):
                return 4
    if QIcon(str(_resource('assets', 'icon.png'))).isNull():
        return 7
    # Exercise both optional surfaces without opening devices, registering keys or connecting.
    check = PreflightDialog(window, dict(window.selection(), duplex=True), window._devices,
                            probe_inputs, partial(audition, probe_inputs=probe_inputs, preview_player=_preview_player))
    if check.worker is not None or check.confirmation is not None:
        return 8
    check.shutdown()
    window.set_state('demo')
    window.caption('them', 'Test', '测试', True)
    window.compact.click()
    if not window.overlay or not window.overlay.isVisible():
        return 9
    window.restore_window()
    return 0


def main():
    if sys.argv[1:] == ['--self-check']:
        return check_package()
    if MACOS:
        GLOSSARY_PATH.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(GLOSSARY_PATH.with_name('session.lock')))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            return 0
    else:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('dev.walle.yisheng')
        # Both installations target the same meeting cable. Never run them together.
        locks = []
        for name, title in (('Local\\Duologue', WINDOW_TITLE), ('Local\\WalleMeetingBridge', '译声')):
            locks.append(win32event.CreateMutex(None, False, name))
            if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
                continue
            hwnd = win32gui.FindWindow(None, title)
            if title == WINDOW_TITLE and hwnd and not win32gui.IsWindowVisible(hwnd):
                hwnd = win32gui.FindWindow(None, 'Duologue · 会议字幕') or hwnd
            if hwnd:
                win32gui.ShowWindow(hwnd, 9)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except win32gui.error:
                    win32gui.FlashWindow(hwnd, True)
            return 0
    app = QApplication(sys.argv)
    app.setApplicationName('Duologue')
    app.setApplicationDisplayName('Duologue')
    app.setApplicationVersion(__version__)
    app.setWindowIcon(QIcon(str(_resource('assets', 'icon.png'))))
    window = Window()
    control = Controller(window)
    if MACOS:
        _build_menu(window, control)
    window.show()
    result = app.exec()
    if MACOS:
        lock.unlock()
    else:
        for mutex in locks:
            mutex.Close()
    return result


if __name__ == '__main__':
    sys.exit(main())
