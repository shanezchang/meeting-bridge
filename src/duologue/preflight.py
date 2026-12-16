"""Read-only setup snapshot, opt-in local input levels and a separate cloud audition."""
import asyncio
import threading
from html import escape
from math import log10
from struct import iter_unpack
from time import monotonic

from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QSizePolicy, QVBoxLayout,
)

from duologue.live import CallError, check_connection
from duologue.ui import MACOS, text_label

_FLOOR_DB = -60
_AUDIBLE_DB = -50
_STYLE = """
QDialog { background: %(canvas)s; }
QLabel#warning { color: %(danger)s; }
QProgressBar { background: %(control)s; border: none; border-radius: 3px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 3px; }
"""
_CONSENT = (
    '请先退出会议或在会议软件里静音，戴好实体耳机，确保只有你本人的声音。\n\n'
    '将采集约 5 秒本人语音，发送到 Google Gemini 翻译，可能计费。只通过实体耳机回听英文，'
    '不采集对方声音，不接入虚拟线。\n\n'
    '声线默认由 Gemini 即时复现，不保证精确还原。Duologue 不保存音频，也不建立长期音色。'
)


def _dbfs(pcm):
    # One 50 ms mono PCM16LE block. Only the RMS level leaves the callback.
    power = sum(x * x for x, in iter_unpack('<h', pcm)) / (len(pcm) // 2)
    return max(_FLOOR_DB, round(10 * log10(max(1, power) / 32768 ** 2)))


class _Check(QThread):
    level = Signal(str, int)
    progress = Signal(str)

    def __init__(self, parent, action):
        super().__init__(parent)
        self.action = action
        self.probe_inputs, self.audition = parent._probe_inputs, parent._audition
        self.mic, self.meeting = parent.mic, parent.meeting
        self.cancel = threading.Event()
        self.error = ''
        self.complete = False

    def run(self):
        try:
            if self.cancel.is_set():
                return
            if self.action == 'voice':
                self.audition(self.mic, self.cancel, self._report)
            elif self.action == 'verify':
                asyncio.run(check_connection(self.cancel))
            else:
                self._probe()
        except (Exception, asyncio.CancelledError) as exc:
            # Only CallError is safe to show. Provider errors may include a key.
            message = str(exc) if isinstance(exc, CallError) else ''
            self.error = message or {
                'voice': '试听失败，请检查麦克风、耳机和网络后重试。',
                'verify': '无法连接 Gemini，请检查网络和密钥后重试。',
                'probe': '无法检测输入，请检查所选设备、应用和录制权限后重试。',
            }[self.action]
        finally:
            self.complete = True

    def _report(self, message):
        if not self.complete and not self.cancel.is_set():
            self.progress.emit(message)

    def _probe(self):
        # Allow for two macOS permission panels. The five seconds start on the
        # first audio block (including silence), not on the button press.
        deadline = monotonic() + (135 if MACOS else 8)
        started = False

        def cancelled():
            return self.complete or self.cancel.is_set() or monotonic() >= deadline

        def measure(source, pcm):
            nonlocal started, deadline
            if not pcm or cancelled():
                return
            if not started:
                started = True
                deadline = monotonic() + 5
            self.level.emit(source, _dbfs(pcm))

        self.probe_inputs(self.mic, self.meeting, lambda pcm: measure('mic', pcm),
                          lambda pcm: measure('meeting', pcm), cancelled)


def _wrapped(text, name='note'):
    label = text_label(text, name)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


class _DeviceName(QLabel):
    def __init__(self, name):
        super().__init__()
        self.name = ' '.join(name.split())
        self.setTextFormat(Qt.PlainText)
        self.setText(self.name)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setAccessibleName(self.name)
        self.setToolTip(escape(self.name))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.name, Qt.ElideMiddle, self.width()))


def _selection(devices, key, token, missing):
    choices = devices.get(key)
    if choices is None:
        return None, '无法核实，请关闭后刷新设备'
    if token is None:
        return None, '未选择，请在主窗口选择' if choices else missing
    for identifier, name in choices:
        if identifier == token:
            return token, name
    return None, '所选项已不在列表中，请重新选择'


def _playback(devices, meeting):
    if MACOS:
        return '请本人核实应用是否在播放、扬声器是否为实体耳机', False
    playing, cable = devices.get('playing_meetings'), devices.get('cable_meetings')
    if cable is not None and meeting in cable:
        return '检测到应用向虚拟线播放，请立即静音并将会议扬声器改为耳机', True
    activity = '播放状态未知' if playing is None else ('检测到播放活动' if meeting in playing else '暂未检测到播放')
    route = '无法核实是否向虚拟线播放' if cable is None else '未发现向虚拟线播放'
    return f'{activity} · {route}', False


def _defaults(devices):
    default = devices.get('cable_default')
    if default:
        if MACOS:
            return '无法确认安全，请将默认输出和系统提示音改为实体耳机', True
        return '虚拟线是默认播放设备，请立即静音并将默认播放和通信设备改为耳机', True
    if default is None or devices.get('cable_default_unknown') or not devices.get('cables'):
        return '无法核实，请确认系统默认播放为实体耳机', False
    return '未发现虚拟线用作默认播放设备', False


class PreflightDialog(QDialog):
    def __init__(self, parent, options, snapshot, probe_inputs, audition):
        super().__init__(parent)
        self.setWindowTitle('Duologue · 会前检查')
        self.setStyleSheet(_STYLE % parent.colors)
        self._probe_inputs, self._audition = probe_inputs, audition
        self.worker = self.confirmation = None
        self._closed = False
        self._meters, self._peaks = {}, {}
        font = self.font()
        font.setFeature(QFont.Tag.fromString('tnum'), 1)
        self.setFont(font)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        self._summary(layout, options, snapshot or {})
        self._input_actions(layout, options['duplex'])
        layout.addStretch()
        footer = QHBoxLayout()
        self.status = _wrapped('尚未采集音频。' if self._meters else '请在主窗口选择要检测的输入。', 'field')
        footer.addWidget(self.status, 1)
        self.stop = QPushButton('停止')
        self.close_button = QPushButton('关闭')
        footer.addWidget(self.stop)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.probe.clicked.connect(lambda: self._start('probe'))
        self.verify.clicked.connect(lambda: self._start('verify'))
        self.listen.clicked.connect(self._ask)
        self.stop.clicked.connect(self._stop)
        self.close_button.clicked.connect(self.reject)
        self.close_button.setFocus()
        self._actions()
        self.ensurePolished()
        # Reserve enough height for wrapped safety warnings at the main window's narrowest width.
        self.setMinimumSize(460, layout.heightForWidth(460))
        self.resize(560, self.minimumHeight())

    def _summary(self, layout, options, devices):
        duplex = options['duplex']
        self.meeting, app = _selection(devices, 'meetings', options['meeting'], '请先打开会议应用')
        self.mic, mic = _selection(devices, 'mics', options['mic'] if duplex else None, '请先连接物理麦克风')
        credential = devices.get('credential')
        self._can_listen = self.mic is not None and credential is True
        header = QHBoxLayout()
        header.addWidget(text_label('双向同传' if duplex else '只看字幕', 'brand'))
        header.addStretch()
        header.addWidget(text_label('打开时的设备状态 · 更改后请重新检查'))
        layout.addLayout(header)

        panel = QFrame()
        panel.setObjectName('panel')
        grid = QGridLayout(panel)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setSpacing(8)
        grid.setColumnStretch(1, 1)

        def row(title, text, warning=False, device=False):
            index = grid.rowCount()
            grid.addWidget(text_label(title, 'field'), index, 0, Qt.AlignTop)
            value = _DeviceName(text) if device else _wrapped(text, 'warning' if warning else 'value')
            grid.addWidget(value, index, 1)
            return value

        row('会议应用', app.removeprefix('正在播放 · '), device=self.meeting is not None)
        if self.meeting is not None:
            row('应用播放', *_playback(devices, self.meeting))
        if duplex:
            write_end = 'BlackHole 2ch' if MACOS else 'CABLE Input'
            read_end = 'BlackHole 2ch' if MACOS else 'CABLE Output'
            cable, name = _selection(devices, 'cables', options['cable'], f'未检测到 {write_end}')
            if cable is not None and write_end not in name:
                name = f'{write_end} · {name}'
            row('物理麦克风', mic, device=self.mic is not None)
            row('虚拟线写入端', name, device=cable is not None)
            output = devices.get('cable_output')
            state = '无法核实' if output is None else ('已检测到' if output else '未检测到')
            row('虚拟线读取端', f'{state} {read_end}')
            guide = f'需本人确认：会议内麦克风选 {read_end}，扬声器选实体耳机。'
        else:
            guide = '只看字幕无需麦克风或虚拟线。请本人确认会议内已静音，避免对方听到原声。'
        row('默认播放', *_defaults(devices))
        self._has_key = credential is True
        self.key_status = row('Gemini 凭据', '本机可读 · 未联网验证' if self._has_key else
                              ('未能读取，请在主窗口设置密钥' if credential is False else '尚未核实'))
        layout.addWidget(panel)
        layout.addWidget(_wrapped(guide, 'field'))

    def _input_actions(self, layout, duplex):
        tools = QGridLayout()
        tools.setSpacing(8)
        tools.setColumnStretch(1, 1)
        layout.addLayout(tools)
        self.probe = QPushButton('本地检测 5 秒')
        tools.addWidget(self.probe, 0, 0)
        notice = '只显示输入电平，不保存、不外发。\n请勿在正式会议中或未经允许时采集。'
        if MACOS and (self.mic is not None or self.meeting is not None):
            permissions = []
            if self.meeting is not None:
                permissions.append('屏幕与系统音频录制')
            if self.mic is not None:
                permissions.append('麦克风')
            notice += f'\n首次需允许{"、".join(permissions)}权限。等待授权不计时，可点「停止」。'
        tools.addWidget(_wrapped(notice), 0, 1)
        levels = QGridLayout()
        levels.setSpacing(8)
        levels.setColumnStretch(1, 1)
        for key, title, token in (('mic', '物理麦克风', self.mic), ('meeting', '会议应用', self.meeting)):
            if token is None:
                continue
            bar = QProgressBar()
            bar.setRange(_FLOOR_DB, 0)
            bar.setValue(_FLOOR_DB)  # The default (-1) would look almost full before capture.
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setAccessibleName(f'{title}输入电平（dBFS）')
            result = text_label('未检测', 'field')
            result.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            result.setMinimumWidth(result.fontMetrics().horizontalAdvance('有声 · 峰值 −50 dBFS'))
            index = len(self._meters)
            levels.addWidget(text_label(title, 'field'), index, 0)
            levels.addWidget(bar, index, 1)
            levels.addWidget(result, index, 2, Qt.AlignRight)
            self._meters[key] = (bar, result)
        tools.addLayout(levels, 1, 0, 1, 2)
        self.verify = QPushButton('验证 Gemini')
        tools.addWidget(self.verify, 2, 0)
        tools.addWidget(_wrapped('仅联网验证模型连接，不上传音频或术语。'), 2, 1)
        self.listen = QPushButton('试听我的英文声线')
        tools.addWidget(self.listen, 3, 0)
        hint = _wrapped('确认后向 Gemini 发送本人语音，可能计费。' if self._can_listen else
                        '试听需要物理麦克风和可读取的 Gemini 凭据。')
        tools.addWidget(hint, 3, 1)
        self.listen.setVisible(duplex)
        hint.setVisible(duplex)

    def _actions(self):
        idle = not self._closed and self.worker is None and self.confirmation is None
        self.probe.setEnabled(idle and bool(self._meters))
        self.verify.setEnabled(idle and self._has_key)
        self.listen.setEnabled(idle and self._can_listen)
        self.stop.setEnabled(self.worker is not None and not self.worker.cancel.is_set())

    def _ask(self):
        if not self.listen.isEnabled():
            return
        box = self.confirmation = QMessageBox(self)
        box.setWindowTitle('试听我的英文声线')
        box.setTextFormat(Qt.PlainText)
        box.setText(_CONSENT)
        box.addButton('发送并试听', QMessageBox.AcceptRole)
        cancel = box.addButton('取消', QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.finished.connect(self._confirmed)
        self._actions()
        box.open()

    @Slot(int)
    def _confirmed(self, result):
        box = self.confirmation
        if box is None or self.sender() is not box:
            return
        self.confirmation = None
        box.deleteLater()
        self._actions()
        if box.clickedButton() and box.buttonRole(box.clickedButton()) == QMessageBox.AcceptRole:
            self._start('voice')

    def _start(self, action):
        if not {'voice': self.listen, 'verify': self.verify, 'probe': self.probe}[action].isEnabled():
            return
        if action == 'voice':
            self.status.setText('正在准备试听…')
        elif action == 'verify':
            self.status.setText('正在验证 Gemini 模型连接…')
        else:
            self._peaks.clear()
            for bar, result in self._meters.values():
                bar.setValue(_FLOOR_DB)
                result.setText('等待输入')
            self.status.setText('正在等待授权或输入，可点「停止」。' if MACOS else '正在等待输入…')
        task = self.worker = _Check(self, action)
        task.progress.connect(self._progress)
        task.level.connect(self._level)
        task.finished.connect(self._finished)
        self._actions()
        task.start()

    @Slot(str)
    def _progress(self, message):
        if self.worker is not None and self.sender() is self.worker and not self.worker.cancel.is_set():
            self.status.setText(message)

    @Slot(str, int)
    def _level(self, key, db):
        if self.worker is None or self.sender() is not self.worker or self.worker.cancel.is_set():
            return
        if key not in self._meters:
            return
        if not self._peaks:
            prompts = {'mic': '说一句话', 'meeting': '确认所选应用正通过耳机播放'}
            self.status.setText('请' + '，并'.join(prompts[k] for k in self._meters) + '。')
        peak = self._peaks[key] = max(db, self._peaks.get(key, _FLOOR_DB))
        bar, result = self._meters[key]
        bar.setValue(db)
        result.setText(f'有声 · 峰值 {peak} dBFS' if peak >= _AUDIBLE_DB else '未检测到明显声音')

    def _stop(self):
        if self.worker is not None:
            self.worker.cancel.set()
            self.status.setText('正在停止…')
            self._actions()

    def _release(self):
        task, self.worker = self.worker, None
        task.wait()
        task.deleteLater()
        self._actions()

    @Slot()
    def _finished(self):
        task = self.worker
        if task is None or self.sender() is not task:
            return
        self._release()
        cancelled = task.cancel.is_set()
        if task.action == 'probe':
            for key, (bar, result) in self._meters.items():
                bar.setValue(self._peaks.get(key, _FLOOR_DB))
                if key not in self._peaks:
                    result.setText('未检测' if cancelled or task.error else '未收到音频数据')
        if cancelled:
            self.status.setText('已停止。')
        elif task.error:
            if task.action == 'verify':
                self.key_status.setText('本机可读 · 模型连接失败')
            self.status.setText(task.error)
        elif task.action == 'verify':
            self.key_status.setText('模型已接受连接')
            self.status.setText('Gemini 连接成功。未发送音频，不代表账户余额充足。')
        elif task.action == 'voice':
            self.key_status.setText('模型已接受连接')
            self.status.setText('英文译音已在实体耳机播放，不代表对方已收到。')
        elif all(self._peaks.get(key, _FLOOR_DB) >= _AUDIBLE_DB for key in self._meters):
            self.status.setText('本地检测完成，仅反映所选输入的电平。')
        else:
            self.status.setText('本地检测结束。无声时请检查静音状态或应用是否在播放。')

    def done(self, result):
        if self._closed:
            return
        self._closed = True
        if self.confirmation is not None:
            self.confirmation.reject()
        if self.worker is not None:
            self.worker.cancel.set()
            self._release()
        self._actions()
        super().done(result)

    @Slot()
    def shutdown(self):
        if not self._closed:
            self.reject()
