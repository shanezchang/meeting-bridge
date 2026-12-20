"""60-second zero-cable onboarding wizard: API key -> 5s voice try -> join any meeting."""
import threading

from PySide6.QtCore import QThread, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
)

from duologue.i18n import tr
from duologue.live import CallError
from duologue.ui import MACOS, text_label

_API_KEY_URL = 'https://aistudio.google.com/apikey'

_STYLE = """
QDialog { background: %(canvas)s; }
QFrame#step_card { background: %(surface)s; border: 1px solid %(rule)s; border-radius: 8px; }
QLabel#step_title { color: %(accent)s; font-size: 13px; font-weight: bold; }
QLabel#ok_badge { color: %(accent)s; font-size: 13px; font-weight: bold; }
QLabel#warn_badge { color: %(danger)s; font-size: 13px; font-weight: bold; }
QPushButton#try_btn {
    background: %(accent)s; color: %(on_accent)s; border: 2px solid %(accent)s;
    border-radius: 7px; padding: 0 14px; min-height: 36px; font-weight: bold;
}
QPushButton#try_btn:hover { background: %(hover)s; border-color: %(hover)s; }
QPushButton#try_btn:disabled { background: %(control)s; color: %(muted)s; border-color: %(rule)s; }
"""


def _wrapped(text: str, name: str = 'note') -> QLabel:
    label = text_label(text, name)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


class _TryWorker(QThread):
    progress = Signal(str)

    def __init__(self, parent, mic, audition_fn):
        super().__init__(parent)
        self.mic = mic
        self.audition_fn = audition_fn
        self.cancel = threading.Event()
        self.error = ''

    def run(self):
        try:
            if not self.cancel.is_set():
                self.audition_fn(self.mic, self.cancel, self._report)
        except CallError as exc:
            self.error = str(exc)
        except Exception:
            self.error = '试听失败，请确认已连接实体麦克风和实体耳机后重试。'

    def _report(self, message: str):
        if not self.cancel.is_set():
            self.progress.emit(message)


class QuickStartDialog(QDialog):
    use_subtitles_requested = Signal()

    def __init__(
        self,
        parent,
        *,
        has_key: bool,
        mic_id,
        mic_label: str,
        audition_fn,
        on_set_key,
        on_install_cable,
        has_cable: bool,
    ):
        super().__init__(parent)
        self.lang = getattr(parent, 'lang', 'zh')
        colors = getattr(parent, 'colors', None)
        if colors:
            self.setStyleSheet(_STYLE % colors)
        self.setWindowTitle(tr('qs_title', self.lang))
        self._has_key = has_key
        self._mic_id = mic_id
        self._mic_label = mic_label
        self._audition_fn = audition_fn
        self._on_set_key = on_set_key
        self._on_install_cable = on_install_cable
        self._has_cable = has_cable
        self.worker: _TryWorker | None = None
        self._closed = False

        font = self.font()
        font.setFeature(QFont.Tag.fromString('tnum'), 1)
        self.setFont(font)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(text_label(tr('qs_heading', self.lang), 'brand'))
        head.addWidget(_wrapped(tr('qs_sub', self.lang), 'field'))
        layout.addLayout(head)

        # Step 1: API Key
        s1 = QFrame()
        s1.setObjectName('step_card')
        l1 = QVBoxLayout(s1)
        l1.setContentsMargins(12, 10, 12, 10)
        l1.setSpacing(6)
        l1.addWidget(text_label(tr('qs_step1', self.lang), 'step_title'))
        self.key_desc = _wrapped('', 'field')
        l1.addWidget(self.key_desc)
        r1 = QHBoxLayout()
        r1.setSpacing(8)
        self.key_btn = QPushButton(tr('btn_key', self.lang))
        self.key_btn.setObjectName('small')
        self.get_key_btn = QPushButton(tr('qs_get_key', self.lang))
        self.get_key_btn.setObjectName('small')
        r1.addWidget(self.key_btn)
        r1.addWidget(self.get_key_btn)
        r1.addStretch()
        l1.addLayout(r1)
        layout.addWidget(s1)

        # Step 2: 60-second zero-cable Aha Moment
        s2 = QFrame()
        s2.setObjectName('step_card')
        l2 = QVBoxLayout(s2)
        l2.setContentsMargins(12, 10, 12, 10)
        l2.setSpacing(6)
        l2.addWidget(text_label(tr('qs_step2', self.lang), 'step_title'))
        l2.addWidget(_wrapped(tr('qs_try_desc', self.lang), 'field'))
        mic_note = (
            f'当前麦克风：{mic_label}' if self.lang != 'en' else f'Active mic: {mic_label}'
        ) if mic_id else (
            '尚未检测到实体麦克风，请先插上耳机麦。' if self.lang != 'en' else 'No physical microphone detected yet.'
        )
        l2.addWidget(_wrapped(mic_note))
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        self.try_btn = QPushButton(tr('qs_try_btn', self.lang))
        self.try_btn.setObjectName('try_btn')
        self.stop_try_btn = QPushButton(tr('qs_try_stop', self.lang))
        self.stop_try_btn.hide()
        r2.addWidget(self.try_btn)
        r2.addWidget(self.stop_try_btn)
        r2.addStretch()
        l2.addLayout(r2)
        self.try_status = _wrapped(
            '点击后仅采集 5 秒本人语音发送至 Gemini，英文只回放至实体耳机，不进入会议、不保存录音。'
            if self.lang != 'en'
            else 'Sends only this 5s voice clip to Gemini and plays English back in your headphones. Nothing is saved.'
        )
        l2.addWidget(self.try_status)
        layout.addWidget(s2)

        # Step 3: Two paths into live meetings
        s3 = QFrame()
        s3.setObjectName('step_card')
        l3 = QVBoxLayout(s3)
        l3.setContentsMargins(12, 10, 12, 10)
        l3.setSpacing(6)
        l3.addWidget(text_label(tr('qs_step3', self.lang), 'step_title'))
        l3.addWidget(_wrapped(tr('qs_path_sub', self.lang), 'field'))
        driver = 'BlackHole 2ch' if MACOS else 'VB-CABLE'
        endpoint = 'BlackHole 2ch' if MACOS else 'CABLE Output'
        l3.addWidget(_wrapped(tr('qs_path_dup', self.lang, driver=driver, endpoint=endpoint), 'field'))
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        self.sub_btn = QPushButton(tr('qs_use_sub', self.lang))
        self.sub_btn.setObjectName('small')
        self.cable_btn = QPushButton(tr('btn_install_mac' if MACOS else 'btn_install_win', self.lang))
        self.cable_btn.setObjectName('small')
        self.cable_btn.setVisible(not has_cable)
        r3.addWidget(self.sub_btn)
        r3.addWidget(self.cable_btn)
        r3.addStretch()
        l3.addLayout(r3)
        layout.addWidget(s3)

        foot = QHBoxLayout()
        foot.addStretch()
        self.close_btn = QPushButton(tr('qs_close', self.lang))
        foot.addWidget(self.close_btn)
        layout.addLayout(foot)

        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

        self.key_btn.clicked.connect(self._click_key)
        self.get_key_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(_API_KEY_URL)))
        self.try_btn.clicked.connect(self._start_try)
        self.stop_try_btn.clicked.connect(self._stop_try)
        self.sub_btn.clicked.connect(self._pick_subtitles)
        self.cable_btn.clicked.connect(self._on_install_cable)
        self.close_btn.clicked.connect(self.accept)

        self._sync_ui()
        self.ensurePolished()
        self.setMinimumSize(480, layout.heightForWidth(480))
        self.resize(560, self.minimumHeight())

    def _sync_ui(self):
        busy = self.worker is not None
        self.key_desc.setText(tr('qs_key_ok' if self._has_key else 'qs_key_missing', self.lang))
        self.key_btn.setEnabled(not busy)
        self.try_btn.setEnabled(not busy and self._has_key and self._mic_id is not None)
        self.stop_try_btn.setVisible(busy)
        self.stop_try_btn.setEnabled(busy and not self.worker.cancel.is_set())
        self.sub_btn.setEnabled(not busy)

    def _click_key(self):
        if self._on_set_key:
            ok = self._on_set_key()
            if ok:
                self._has_key = True
                self._sync_ui()

    def _start_try(self):
        if self.worker is not None or not self._has_key or self._mic_id is None:
            return
        self.try_status.setText('正在准备 5 秒试听…' if self.lang != 'en' else 'Starting 5-second voice try…')
        task = self.worker = _TryWorker(self, self._mic_id, self._audition_fn)
        task.progress.connect(self._on_progress)
        task.finished.connect(self._on_finished)
        self._sync_ui()
        task.start()

    def _stop_try(self):
        if self.worker is not None:
            self.worker.cancel.set()
            self._sync_ui()

    @Slot(str)
    def _on_progress(self, msg: str):
        if self.worker is not None and not self.worker.cancel.is_set():
            self.try_status.setText(msg)

    @Slot()
    def _on_finished(self):
        task = self.worker
        if task is None or self.sender() is not task:
            return
        self.worker = None
        task.wait()
        task.deleteLater()
        if task.cancel.is_set():
            self.try_status.setText('已停止试听。' if self.lang != 'en' else 'Voice try stopped.')
        elif task.error:
            self.try_status.setText(task.error)
        else:
            self.try_status.setText(
                '试听完成！这就是对方在会议里听到的英文效果。' if self.lang != 'en'
                else 'Done! That is what the other side hears in a live meeting.'
            )
        self._sync_ui()

    def _pick_subtitles(self):
        self.use_subtitles_requested.emit()
        self.accept()

    def done(self, result):
        if self._closed:
            return
        self._closed = True
        if self.worker is not None:
            self.worker.cancel.set()
            self.worker.wait()
            self.worker.deleteLater()
            self.worker = None
        super().done(result)

    @Slot()
    def shutdown(self):
        if not self._closed:
            self.reject()
