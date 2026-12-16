"""Duologue desktop control window; capture, translation and playback are owned by main."""

import sys
from collections import deque
from html import escape

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QSizePolicy, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from duologue.hotkey import MUTE_SHORTCUT
from duologue.overlay import CaptionOverlay

WINDOW_TITLE = "Duologue"
_LIGHT = dict(canvas="#F4F6F7", surface="#FFFFFF", control="#E6ECEF", ink="#172629",
              secondary="#40565A", muted="#53686D", rule="#D1DDDE", danger="#A03225",
              accent="#00675D", hover="#00584F", on_accent="#FFFFFF")
_DARK = dict(canvas="#151C20", surface="#1E282D", control="#29383C", ink="#EEF5F5",
             secondary="#C5D3D4", muted="#9FB6B8", rule="#3A4B4F", danger="#FFAB98",
             accent="#72DECD", hover="#91EBDD", on_accent="#072F2C")
MACOS = sys.platform == 'darwin'
_FONTS = (["PingFang SC", "Helvetica Neue"] if MACOS else
          ["Microsoft YaHei UI", "Source Han Sans CN", "Noto Sans SC", "Microsoft YaHei"])
_STYLE = """
QMainWindow { background: %(canvas)s; }
QWidget { color: %(ink)s; selection-color: %(on_accent)s; selection-background-color: %(accent)s; }
QPushButton, QComboBox, QLabel, QAbstractItemView, QLineEdit, QHeaderView::section { font-family: %(fonts)s; font-size: 14px; }
QLabel#note { color: %(muted)s; font-size: 13px; }
QLabel#guide { color: %(muted)s; font-size: 12px; }
QLabel#field { color: %(secondary)s; font-size: 13px; }
QLabel#brand { font-size: 18px; font-weight: bold; }
QFrame#panel { background: %(surface)s; border: 1px solid %(rule)s; border-radius: 8px; }
QPushButton#duplex { border-top-right-radius: 0; border-bottom-right-radius: 0; }
QPushButton#subtitles { border-top-left-radius: 0; border-bottom-left-radius: 0; }
QPushButton, QComboBox {
    background: %(surface)s; border: 1px solid %(rule)s; border-radius: 7px;
    padding: 0 11px; min-height: 32px;
}
QPushButton:hover, QComboBox:hover { background: %(control)s; }
QPushButton:pressed, QPushButton:checked { background: %(control)s; color: %(accent)s; border-color: %(accent)s; }
QPushButton:disabled, QComboBox:disabled { background: %(control)s; color: %(muted)s; }
QPushButton:checked:disabled { color: %(accent)s; background: %(surface)s; }
QPushButton:focus, QComboBox:focus { border-color: %(accent)s; }
QComboBox::drop-down { width: 26px; border: none; }
QComboBox QAbstractItemView { background: %(surface)s; border: 1px solid %(rule)s; padding: 3px; }
QPushButton#small { padding: 0 8px; min-height: 26px; font-size: 12px; }
QPushButton#ghost { background: transparent; border: 1px solid transparent; color: %(secondary)s; padding: 0 9px; min-height: 30px; }
QPushButton#ghost:hover { background: %(control)s; color: %(ink)s; }
QPushButton#ghost:checked { background: %(control)s; color: %(accent)s; border-color: %(rule)s; }
QPushButton#ghost:disabled { background: transparent; color: %(muted)s; }
QPushButton#primary { min-width: 112px; min-height: 38px; border-width: 2px; font-weight: bold; }
QPushButton#primary:enabled { background: %(accent)s; color: %(on_accent)s; border-color: %(accent)s; }
QPushButton#primary:hover { background: %(hover)s; }
QPushButton#primary:pressed, QPushButton#primary:focus { border-color: %(ink)s; }
QPushButton#mute:checked { color: %(danger)s; border-color: %(danger)s; }
QPushButton#zoom_left { border-top-right-radius: 0; border-bottom-right-radius: 0; padding: 0 8px; min-height: 26px; font-size: 12px; }
QPushButton#zoom_right { border-top-left-radius: 0; border-bottom-left-radius: 0; padding: 0 8px; min-height: 26px; font-size: 12px; border-left: none; }
QStackedWidget { background: %(surface)s; border: 1px solid %(rule)s; border-radius: 8px; padding: 4px; }
QTextEdit { background: %(surface)s; border: none; }
QLabel#empty { color: %(secondary)s; font-size: 16px; }
"""
_SAMPLE = "本机已测合成样本，非实时通话"
_STATUS = dict(idle="待机", starting="正在连接", live="同传中", demo="样本体验",
               stopping="正在停止", error="出错了")


class BrandMark(QWidget):
    """Brand mark: two staggered subtitle lines (short on top), themed with the palette."""

    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.setFixedSize(22, 22)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            w, h = self.width(), self.height()
            painter.setBrush(QColor(self.colors["accent"]))
            painter.drawRoundedRect(1, h * .20, w * .62, h * .25, h * .125, h * .125)
            painter.setBrush(QColor(self.colors["ink"]))
            painter.drawRoundedRect(1, h * .60, w - 2, h * .25, h * .125, h * .125)


class _StatusDot(QWidget):
    """State dot: outline while idle/connecting, filled while live/error; text state stays alongside."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(10, 10)
        self.color, self.filled = "#53686D", False

    def set(self, color, filled):
        self.color, self.filled = color, filled
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(self.color), 1.6))
            painter.setBrush(QColor(self.color) if self.filled else Qt.NoBrush)
            painter.drawEllipse(2, 2, 6, 6)


class _Empty(QLabel):
    """Empty transcript page: centred direction statement and a faint top-left watermark."""

    def __init__(self, colors):
        super().__init__()
        self.colors = colors

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setOpacity(.12)
            painter.setBrush(QColor(self.colors["ink"]))
            painter.drawRoundedRect(18, 18, 15, 6, 3, 3)
            painter.drawRoundedRect(18, 28, 25, 6, 3, 3)


def text_label(text, name="note"):
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.PlainText)
    return label


class ChoiceBox(QComboBox):
    def wheelEvent(self, event):
        # Scrolling over a device menu while reviewing captions must not change the capture target.
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(self.palette().text(), 1.5))
            painter.translate(self.width() - 16, self.height() // 2)
            painter.drawPolyline([QPoint(-4, -2), QPoint(0, 2), QPoint(4, -2)])


class _Transcript(QTextEdit):
    """One text block per utterance; two unfinalised legs may interleave."""

    term_requested = Signal(str)
    allow_add_term = False

    def contextMenuEvent(self, event):
        word = self.textCursor().selectedText().strip()
        if not self.allow_add_term or not 1 <= len(word) <= 60 or not word.isprintable():
            return super().contextMenuEvent(event)
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        add = menu.addAction("将选中文字加入术语库…")
        chosen = menu.exec(event.globalPos())
        menu.deleteLater()
        if chosen == add:
            self.term_requested.emit(word)

    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.pending = {}
        self.setReadOnly(True)
        self.setAccessibleName("双语字幕")
        self.setFont(QFont(_FONTS, 11))
        self.document().setMaximumBlockCount(200)
        self.document().setDocumentMargin(9)
        self.follow = True
        self.verticalScrollBar().valueChanged.connect(self._track)
        self.verticalScrollBar().rangeChanged.connect(self._scroll)

    def _track(self, value):
        self.follow = self.verticalScrollBar().maximum() - value < 4

    def _scroll(self, minimum, maximum):
        if self.follow:
            self.verticalScrollBar().setValue(maximum)

    def reset(self):
        self.pending.clear()
        self.follow = True
        self.clear()

    def update_line(self, leg, original, translation, final):
        doc = self.document()
        block = self.pending.pop(leg, None)
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        if block is not None:
            cursor.setPosition(block.position())
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        elif not doc.isEmpty():
            # Qt recycles blocks scrolled out of the buffer and reuses their handles for new lines.
            if doc.blockCount() == doc.maximumBlockCount():
                self.pending = {k: b for k, b in self.pending.items() if b != doc.begin()}
            cursor.movePosition(QTextCursor.End)
            cursor.insertBlock()
            fmt = cursor.blockFormat()
            fmt.setTopMargin(13)
            cursor.setBlockFormat(fmt)

        mine = leg == "me"
        zh, en = (original, translation) if mine else (translation, original)
        title = "我说普通话 · 对方听英语" if mine else "对方说英语 · 我看简体中文"
        tone = self.colors["secondary" if mine else "accent"]
        parts = [f'<small style="color:{tone}"><b>{title}</b>{"" if final else " …"}</small>']
        if zh:
            parts.append(f'<span style="font-size:x-large">{escape(zh)}</span>')
        if en:
            parts.append(f'<span style="color:{self.colors["muted"]}">{escape(en)}</span>')
        cursor.insertHtml("<br>".join(parts))
        cursor.endEditBlock()
        if not final:
            self.pending[leg] = cursor.block()


class Window(QMainWindow):
    refresh_requested = Signal()
    install_requested = Signal()
    start_requested = Signal(object)
    stop_requested = Signal()
    mute_requested = Signal(bool)
    demo_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(560, 612)
        self.setMinimumWidth(460)
        self.colors = _DARK if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else _LIGHT
        self.setStyleSheet(_STYLE % dict(self.colors, fonts=", ".join(_FONTS)))
        self._state, self._message, self._sample = "idle", "", False
        self._devices = None
        self._disconnected = set()
        self._scan_error = False
        self.overlay = None
        self._recent = deque(maxlen=3)
        self._updating_line = False
        self._incoming = self._outgoing = self._warning = ''
        self.hotkey_available = None
        self._notice_timer = QTimer(self, singleShot=True, interval=8000)
        self._notice_timer.timeout.connect(self._clear_notice)

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        top = QHBoxLayout()
        layout.addLayout(top)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(7)
        brand_row.addWidget(BrandMark(self.colors))
        brand = QLabel("Duologue")
        brand.setObjectName("brand")
        brand_row.addWidget(brand)
        top.addLayout(brand_row)
        segments = QHBoxLayout()
        segments.setSpacing(0)
        segments.setContentsMargins(4, 0, 0, 0)
        top.addLayout(segments)
        modes = QButtonGroup(self)
        self.duplex = QPushButton("双向同传")
        self.subtitles = QPushButton("只看字幕")
        for button, name in ((self.duplex, "duplex"), (self.subtitles, "subtitles")):
            button.setObjectName(name)
            button.setCheckable(True)
            modes.addButton(button)
            segments.addWidget(button)
        self.duplex.setChecked(True)
        top.addStretch()
        self.refresh = QPushButton("刷新设备")
        self.refresh.setObjectName("ghost")
        self.refresh.setToolTip("待机时每 3 秒自动检测。点击立即刷新，并检查本机 Gemini 凭据。")
        self.refresh.clicked.connect(self.refresh_requested)
        self.pin = QPushButton("置顶")
        self.pin.setObjectName("ghost")
        self.pin.setCheckable(True)
        self.pin.toggled.connect(self._pin)
        top.addWidget(self.refresh)
        top.addWidget(self.pin)

        self.setup = QFrame()
        self.setup.setObjectName("panel")
        layout.addWidget(self.setup)
        grid = QGridLayout(self.setup)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setSpacing(8)
        grid.setColumnStretch(1, 1)
        self.meeting, self.mic, self.cable = ChoiceBox(), ChoiceBox(), ChoiceBox()
        self._duplex_widgets = []
        for row, (name, box) in enumerate((("会议应用", self.meeting), ("麦克风", self.mic), ("虚拟线", self.cable))):
            label = QLabel(name)
            label.setObjectName("field")
            label.setFixedWidth(56)
            if box is not self.meeting:
                self._duplex_widgets.extend((label, box))
            label.setBuddy(box)
            box.setAccessibleName(name)
            box.addItem("正在检测…")
            box.setEnabled(False)
            box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            box.currentTextChanged.connect(lambda text, b=box: b.setToolTip(escape(text)))
            box.currentIndexChanged.connect(self._render)
            grid.addWidget(label, row, 0)
            grid.addWidget(box, row, 1, 1, 1 if box is self.cable else 2)
        self.install = QPushButton("获取 BlackHole" if MACOS else "获取 VB-CABLE")
        self.install.setObjectName("small")
        self.install.setToolTip("查看虚拟麦克风安装说明和官方下载入口")
        self.install.clicked.connect(self.install_requested)
        grid.addWidget(self.install, 2, 2)
        self.guide = text_label("", "guide")
        self.guide.setWordWrap(True)
        layout.addWidget(self.guide)

        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.dot = _StatusDot()
        toolbar.addWidget(self.dot)
        self.status = QLabel()
        self.detail = text_label("")
        self.detail.setWordWrap(True)
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        toolbar.addWidget(self.status)
        toolbar.addWidget(self.detail, 1)
        self.key_button = QPushButton("设置密钥")
        self.key_button.setObjectName("small")
        store = "Mac 登录钥匙串" if MACOS else "Windows 凭据管理器"
        self.key_button.setToolTip(f"在{store}中保存或替换 Gemini API 密钥")
        toolbar.addWidget(self.key_button)
        self.glossary = QPushButton("术语库")
        self.glossary.setObjectName("small")
        self.glossary.setToolTip("设置常用名称和指定译法，下次开始时生效")
        toolbar.addWidget(self.glossary)
        self.pages = QStackedWidget()
        self.empty = _Empty(self.colors)
        self.empty.setObjectName("empty")
        self.empty.setAlignment(Qt.AlignCenter)
        self.transcript = _Transcript(self.colors)
        self.pages.addWidget(self.empty)
        self.pages.addWidget(self.transcript)
        layout.addWidget(self.pages, 1)
        self.zoom = QWidget()
        zoom_layout = QHBoxLayout(self.zoom)
        zoom_layout.setContentsMargins(0, 0, 0, 0)
        zoom_layout.setSpacing(0)
        for text, hint, delta, key, name in (("A−", "缩小字幕", -1, "Ctrl+-", "zoom_left"),
                                              ("A+", "放大字幕", 1, "Ctrl+=", "zoom_right")):
            button = QPushButton(text)
            button.setObjectName(name)
            button.setToolTip(f"{hint} ({key})")
            button.setAccessibleName(hint)
            button.clicked.connect(lambda _, d=delta: self._zoom(d))
            QShortcut(QKeySequence(key), self, activated=lambda d=delta: self._zoom(d))
            zoom_layout.addWidget(button)
        toolbar.addWidget(self.zoom)

        self.notice = text_label('')
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f'color: {self.colors["danger"]};')
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.preflight = QPushButton("会前检查")
        self.preflight.setToolTip("检查设备和输入电平，或单独确认后试听自己的英文声线")
        self.compact = QPushButton("悬浮字幕")
        self.compact.setToolTip("置顶显示最近三句对方字幕，按 Esc 返回主窗口")
        self.compact.clicked.connect(self._open_overlay)
        self.demo = QPushButton("样本体验")
        self.demo.setObjectName("ghost")
        self.demo.setToolTip("由本机播放器播放合成音频并展示字幕，不接入会议")
        self.demo.clicked.connect(self._demo)
        self.sample_note = text_label(_SAMPLE)
        self.mute = QPushButton("静音本机译出")
        self.mute.setObjectName("mute")
        self.mute.setCheckable(True)
        self.mute.setToolTip("停止发送我的语音并清空译音，不控制会议软件静音。对方字幕继续。")
        self.mute.clicked.connect(self._mute)
        self.primary = QPushButton()
        self.primary.setObjectName("primary")
        self.primary.clicked.connect(self._toggle)
        actions.addWidget(self.preflight)
        actions.addWidget(self.demo)
        actions.addWidget(self.sample_note)
        actions.addWidget(self.compact)
        actions.addWidget(self.mute)
        actions.addStretch()
        actions.addWidget(self.primary)
        self.footer = text_label('')
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)
        self.duplex.toggled.connect(self._render)
        self._render()

    def _pin(self, checked):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, checked)
        self.show()

    def _zoom(self, delta):
        size = self.transcript.document().defaultFont().pointSize() + delta
        if 9 <= size <= 20:
            self.transcript.zoomIn(delta)
            self.empty.setStyleSheet(f"font-size: {size + 5}px;")

    @Slot(object)
    def set_devices(self, devices: dict | None):
        if devices is None:
            self._scan_error = True
            self._render()
            return
        if devices == self._devices and not self._scan_error:
            return
        self._scan_error = False
        cable_name = "BlackHole 2ch" if MACOS else "VB-CABLE"
        for box, key, empty in ((self.meeting, "meetings", "请打开会议应用，列表会自动更新"),
                                (self.mic, "mics", "请连接实体麦克风"),
                                (self.cable, "cables", f"未检测到 {cable_name}")):
            choices = devices.get(key, [])
            if self._devices is not None and self._devices.get(key, []) == choices:
                continue
            old = box.currentData()
            if old is not None:
                self._disconnected.discard(key)
                if not any(identifier == old for identifier, _ in choices):
                    self._disconnected.add(key)
            with QSignalBlocker(box):
                box.clear()
                if not choices:
                    box.addItem(empty)
                elif key in self._disconnected:
                    box.addItem("原会议进程已退出，请重新选择" if box is self.meeting else "原设备已断开，请重新选择")
                elif box is self.meeting:
                    box.addItem("请选择会议应用或浏览器" if MACOS else "请选择会议应用，优先选「正在播放」的进程")
                for identifier, name in choices:
                    box.addItem(name, identifier)
                index = box.findData(old) if old is not None else -1
                if index < 0 and box is self.mic and key not in self._disconnected:
                    index = next((i for i, (_, name) in enumerate(choices) if "rog delta" in name.lower()), 0)
                box.setCurrentIndex(max(0, index))
                box.setEnabled(bool(choices))
                box.setToolTip(escape(box.currentText()))
        self._devices = devices
        self._render()

    def selection(self):
        both = self.duplex.isChecked()
        return dict(meeting=self.meeting.currentData(), mic=self.mic.currentData() if both else None,
                    cable=self.cable.currentData() if both else None)

    @Slot(str)
    @Slot(str, str)
    def set_state(self, state: str, message: str = ""):
        new_session = state in ("starting", "demo") or (state == "live" and self._state != "starting")
        if state != self._state and new_session:
            self.transcript.reset()
            self._recent.clear()
            self._updating_line = False
            self.pages.setCurrentWidget(self.empty)
            self._sample = state == "demo"
        self._state, self._message = state, message
        if state != "live":
            self.mute.setChecked(False)
        if state not in ("live", "demo"):
            self.restore_window()
        if state not in ("live", "starting"):
            self._notice_timer.stop()
            self._incoming = self._outgoing = self._warning = ''
            self.hotkey_available = None
        self._render()

    def set_routes(self, incoming, outgoing, warning):
        self._incoming, self._outgoing = incoming, outgoing
        if warning:
            self._warning = warning
            self._notice_timer.start()
        self._render()

    def _clear_notice(self):
        self._warning = ''
        self._render()

    def _open_overlay(self):
        if self.overlay or self._state not in ('live', 'demo'):
            return
        overlay = self.overlay = CaptionOverlay(self.colors, self.duplex.isChecked() and not self._sample)
        overlay.setAttribute(Qt.WA_DontShowOnScreen, self.testAttribute(Qt.WA_DontShowOnScreen))
        overlay.restore_requested.connect(self.restore_window)
        overlay.mute_requested.connect(self.mute.click)
        overlay.stop_requested.connect(self.primary.click)
        overlay.set_lines(self._recent)
        self._render()
        overlay.show()
        overlay.raise_()
        self.hide()

    def restore_window(self):
        if self.overlay:
            overlay, self.overlay = self.overlay, None
            self.showNormal()
            self.raise_()
            self.activateWindow()
            overlay.hide()
            overlay.deleteLater()

    @Slot(str, str, str, bool)
    def caption(self, leg: str, original: str, translation: str, final: bool):
        self.transcript.update_line(leg, original, translation, final)
        self.pages.setCurrentWidget(self.transcript)
        if leg == 'them':
            if self._updating_line:
                self._recent.pop()
            self._recent.append((original, translation))
            self._updating_line = not final
            if self.overlay:
                self.overlay.set_lines(self._recent)

    def _render(self):
        state = self._state
        both = self.duplex.isChecked()
        idle = state in ("idle", "error")
        self.setup.setVisible(idle)
        self.guide.setVisible(idle)
        self.preflight.setVisible(idle)
        self.preflight.setEnabled(self._devices is not None and not self._scan_error)
        self.compact.setVisible(state in ('live', 'demo'))
        self.refresh.setVisible(idle)
        self.glossary.setVisible(idle)
        self.transcript.allow_add_term = idle and not self._sample
        self.duplex.setEnabled(idle)
        self.subtitles.setEnabled(idle)
        for widget in self._duplex_widgets:
            widget.setVisible(both)
        devices = self._devices or {}
        missing_cable = self._devices is not None and not devices.get("cables")
        self.install.setVisible(both and missing_cable and not self._scan_error)
        issue = ""
        self.key_button.setVisible(idle)
        if self._scan_error:
            issue = ("设备检测失败，正在重试。请检查 Mac 声音设置。" if MACOS else
                     "设备检测失败，正在重试。请检查 Windows 音频服务。")
        elif both and devices.get("cable_default"):
            issue = ("请将 Mac 默认播放和系统提示音都改为实体设备，避免其他声音外发。" if MACOS else
                     "虚拟线是默认播放设备。请立即在会议中静音，将默认播放和通信设备改回耳机。")
        elif both and devices.get("cable_default_unknown"):
            issue = "无法核实默认播放设备。请先在会议中静音，检查声音设置后刷新。"
        elif both and self.meeting.currentData() in devices.get('cable_meetings', ()):
            issue = "会议正向虚拟线播放。请先在会议中静音，把会议扬声器改为耳机。"
        elif not devices.get("credential", True):
            issue = ("点「设置密钥」，将 Gemini API 密钥存入本机钥匙串。" if MACOS else
                     "点「设置密钥」保存 Gemini API 密钥。")
        elif both and not missing_cable and not devices.get("cable_output", True):
            issue = ("请检查 BlackHole 2ch 输入和输出端，或选择「只看字幕」。" if MACOS else
                     "请在 Windows 声音设置中启用 CABLE Output，或选择「只看字幕」。")
        if not both:
            guide = "会议内请自行静音麦克风，否则对方仍会听到你的原声。"
        elif missing_cable:
            driver = "BlackHole 2ch" if MACOS else "VB-CABLE"
            guide = f"双向同传需安装 {driver}，暂不安装可选「只看字幕」。"
        else:
            endpoint = "BlackHole 2ch" if MACOS else "CABLE Output"
            guide = f"会议内：麦克风选 {endpoint} · 扬声器选耳机"
        if MACOS:
            guide += "\n首次请允许屏幕与系统音频录制，双向模式另需麦克风权限。"
        scope = "应用" if MACOS else "进程"
        self.guide.setText(guide + f"\n浏览器按{scope}采集，其他标签页的声音也可能发送至 Gemini。")
        self.empty.setText("对方说英语   →   我看简体字幕" + ("\n我说普通话   →   对方听英语" if both else ""))
        title = "字幕中" if state == "live" and not both else _STATUS[state]
        tone = "danger" if state == "error" else "muted" if state == "idle" else "accent"
        if idle and issue:
            title, tone = "需检查", "danger"
        reconnecting = '重连中' in (self._incoming, self._outgoing)
        if reconnecting:
            title, tone = '重连中', 'danger'
        warning = self._warning
        if self._outgoing == '重连中' and not self.mute.isChecked():
            warning = '英文译音正在重连，请先暂停发言。'
        elif self._incoming == '重连中':
            warning = '对方字幕正在重连，这段话可能缺失。'
        self.notice.setVisible(bool(warning))
        self.notice.setText(warning)
        self.zoom.setVisible(not (idle and issue and self.transcript.document().isEmpty()))
        self.dot.set(self.colors[tone], state in ("live", "error"))
        self.status.setText(title)
        self.status.setStyleSheet(f'color: {self.colors[tone]}; font-weight: bold;')
        detail = " ".join(self._message.split())
        if idle and issue:
            detail = issue
        if self._sample:
            detail = _SAMPLE + (f" · {detail}" if detail else "")
        elif not detail and state == "error":
            detail = "请检查设备和连接后重试"
        elif not detail and idle:
            activity = "尚未采集音频" if self.transcript.document().isEmpty() else "已停止采集音频"
            detail = f"自动检测中 · {activity}"
        elif not detail and state == "live":
            detail = self.meeting.currentText()
        self.detail.setText(detail if len(detail) <= 90 else detail[:89] + "…")
        self.detail.setToolTip(f"<qt>{escape(detail)}</qt>")
        self.detail.setMinimumHeight(0)
        self.detail.setMinimumHeight(max(0, self.detail.heightForWidth(250)))
        self.demo.setVisible(idle)
        if idle and not self._sample:
            doc = self.transcript.document()
            self.sample_note.setText('仅耳机试听' if doc.isEmpty() else f'{doc.blockCount()} 条字幕')
            self.sample_note.setToolTip(_SAMPLE if doc.isEmpty() else '最多保留 200 条。关闭窗口、开始新会话或试听样本后清空。')
        self.sample_note.setVisible(idle and not self._sample)
        self.mute.setVisible(state == 'live' and both)
        self.mute.setText('恢复本机译出' if self.mute.isChecked() else '静音本机译出')
        if state == 'live' and both:
            shortcut = (f'{MUTE_SHORTCUT} 切换本机译出' if self.hotkey_available else
                        '全局快捷键不可用，请用窗口按钮')
            self.footer.setText(f'{shortcut} · 不控制会议软件静音')
        else:
            self.footer.setText('字幕仅在本人桌面显示 · 通话音频发送至 Gemini · 不保存录音')
        if self.overlay:
            self.overlay.set_status('合成样本' if self._sample else self._incoming, self._outgoing,
                                    self.mute.isChecked(), warning)
        if idle:
            self.primary.setText("开始同传" if both else "开始字幕")
            ready = self.meeting.currentData() is not None and (not both or (
                self.mic.currentData() is not None and self.cable.currentData() is not None))
            self.primary.setEnabled(ready and not issue)
        else:
            self.primary.setText("正在停止…" if state == "stopping" else "停止")
            self.primary.setEnabled(state != "stopping")

    def _toggle(self):
        if self._state in ("idle", "error"):
            options = self.selection()
            self.set_state("starting")
            self.start_requested.emit(options)
        else:
            self.set_state("stopping")
            self.stop_requested.emit()

    def _mute(self, checked):
        self.mute_requested.emit(checked)
        self._render()

    def _demo(self):
        self.set_state("demo")
        self.demo_requested.emit()
