"""Duologue desktop control window; capture, translation and playback are owned by main."""

import sys
from collections import deque
from html import escape

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QPushButton, QSizePolicy, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from duologue.hotkey import INTERRUPT_SHORTCUT, MUTE_SHORTCUT
from duologue.i18n import DEFAULT_LANG, tr
from duologue.overlay import CaptionOverlay
from duologue.prefs import DEFAULT_ENGINE, DEFAULT_VOICE, ENGINES, MAX_CONTEXT_CHARS, Settings
from duologue.verify import check_critical_mismatch, format_mismatch_badge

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
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border-color: %(accent)s; }
QLineEdit {
    background: %(surface)s; color: %(ink)s; placeholder-text-color: %(muted)s;
    border: 1px solid %(rule)s; border-radius: 7px; padding: 0 10px; min-height: 30px;
}
QLineEdit:disabled { background: %(control)s; color: %(muted)s; }
QComboBox::drop-down { width: 26px; border: none; }
QComboBox QAbstractItemView { background: %(surface)s; border: 1px solid %(rule)s; padding: 3px; }
QPushButton#small { padding: 0 8px; min-height: 26px; font-size: 12px; }
QPushButton#inline_btn { padding: 0 9px; min-height: 32px; font-size: 13px; }
QPushButton#ghost { background: transparent; border: 1px solid transparent; color: %(secondary)s; padding: 0 7px; min-height: 30px; }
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
        add = menu.addAction(tr('tr_add_term', self.lang))
        chosen = menu.exec(event.globalPos())
        menu.deleteLater()
        if chosen == add:
            self.term_requested.emit(word)

    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.lang = DEFAULT_LANG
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

    def update_line(self, leg, original, translation, final, warnings=()):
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
        title = tr("tr_me" if mine else "tr_them", self.lang)
        tone = self.colors["secondary" if mine else "accent"]
        badge = ""
        if final and warnings:
            badge_text = format_mismatch_badge(list(warnings), self.lang)
            if badge_text:
                badge = f' &nbsp;<span style="color:{self.colors["danger"]};font-weight:bold">⚠ {escape(badge_text)}</span>'
        parts = [f'<small style="color:{tone}"><b>{title}</b>{"" if final else " …"}{badge}</small>']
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
    interrupt_requested = Signal()
    demo_requested = Signal()
    settings_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(560, 616)
        self.setMinimumWidth(460)
        self.colors = _DARK if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else _LIGHT
        self.setStyleSheet(_STYLE % dict(self.colors, fonts=", ".join(_FONTS)))
        self.lang = DEFAULT_LANG
        self._state, self._message, self._sample = "idle", "", False
        self._devices = None
        self._disconnected = set()
        self._scan_error = False
        self.overlay = None
        self._recent = deque(maxlen=3)
        self._updating_line = False
        self._incoming = self._outgoing = self._warning = ''
        self.hotkey_available = None
        self.interrupt_hotkey_available = None
        self._settings = Settings()
        self._glossary_count = 0
        self._glossary_error = ''
        self._notice_timer = QTimer(self, singleShot=True, interval=8000)
        self._notice_timer.timeout.connect(self._clear_notice)

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(4)
        layout.addLayout(top)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(7)
        brand_row.addWidget(BrandMark(self.colors))
        brand = QLabel("Duologue")
        brand.setObjectName("brand")
        brand.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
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
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            modes.addButton(button)
            segments.addWidget(button)
        self.duplex.setChecked(True)
        top.addStretch()
        self.lang_btn = QPushButton("EN")
        self.lang_btn.setObjectName("ghost")
        self.lang_btn.clicked.connect(self._toggle_lang)
        self.refresh = QPushButton("刷新")
        self.refresh.setObjectName("ghost")
        self.refresh.clicked.connect(self.refresh_requested)
        self.pin = QPushButton("置顶")
        self.pin.setObjectName("ghost")
        self.pin.setCheckable(True)
        self.pin.toggled.connect(self._pin)
        top.addWidget(self.lang_btn)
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
        self.install = QPushButton("获取 BlackHole" if MACOS else "获取 VB-CABLE")
        self.install.setObjectName("inline_btn")
        self.install.clicked.connect(self.install_requested)
        self._duplex_widgets = []
        self._field_labels = {}
        for row, (key, box) in enumerate((("lbl_meeting", self.meeting), ("lbl_mic", self.mic), ("lbl_cable", self.cable))):
            label = QLabel(tr(key, self.lang))
            label.setObjectName("field")
            label.setFixedWidth(56)
            self._field_labels[key] = label
            label.setBuddy(box)
            box.setAccessibleName(label.text())
            box.addItem(tr("detecting", self.lang))
            box.setEnabled(False)
            box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            box.currentTextChanged.connect(lambda text, b=box: b.setToolTip(escape(text)))
            box.currentIndexChanged.connect(self._render)
            grid.addWidget(label, row, 0)
            if box is self.cable:
                cable_row = QWidget()
                cable_layout = QHBoxLayout(cable_row)
                cable_layout.setContentsMargins(0, 0, 0, 0)
                cable_layout.setSpacing(6)
                cable_layout.addWidget(box, 1)
                cable_layout.addWidget(self.install)
                grid.addWidget(cable_row, row, 1, 1, 2)
                self._duplex_widgets.extend((label, cable_row))
            else:
                grid.addWidget(box, row, 1, 1, 2)
                if box is not self.meeting:
                    self._duplex_widgets.extend((label, box))

        # Compact tuning summary row (progressive disclosure keeps the main panel calm by default).
        summary_row = QWidget()
        summary_layout = QHBoxLayout(summary_row)
        summary_layout.setContentsMargins(0, 2, 0, 0)
        summary_layout.setSpacing(8)
        self.tuning_summary = text_label("", "note")
        self.tuning_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.more_btn = QPushButton("更多设置 ▾")
        self.more_btn.setObjectName("small")
        self.more_btn.setCheckable(True)
        self.more_btn.toggled.connect(self._toggle_advanced)
        summary_layout.addWidget(self.tuning_summary, 1)
        summary_layout.addWidget(self.more_btn)
        grid.addWidget(summary_row, 3, 0, 1, 3)

        # Collapsible advanced tuning drawer (voice, engine, personal clone, meeting context).
        self.advanced_box = QWidget()
        adv_grid = QGridLayout(self.advanced_box)
        adv_grid.setContentsMargins(0, 2, 0, 0)
        adv_grid.setSpacing(8)
        adv_grid.setColumnStretch(1, 1)

        self._voice_label = QLabel(tr("lbl_voice", self.lang))
        self._voice_label.setObjectName("field")
        self._voice_label.setFixedWidth(56)
        self.voice = ChoiceBox()
        self.voice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.engine = ChoiceBox()
        self.engine.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.clone_voice = QPushButton(tr("btn_clone_voice", self.lang))
        self.clone_voice.setObjectName("inline_btn")
        self._voice_label.setBuddy(self.voice)
        tune_row = QWidget()
        tune_layout = QHBoxLayout(tune_row)
        tune_layout.setContentsMargins(0, 0, 0, 0)
        tune_layout.setSpacing(6)
        tune_layout.addWidget(self.voice, 3)
        tune_layout.addWidget(self.engine, 2)
        tune_layout.addWidget(self.clone_voice)
        adv_grid.addWidget(self._voice_label, 0, 0)
        adv_grid.addWidget(tune_row, 0, 1)
        self._duplex_widgets.extend((self._voice_label, tune_row))

        self._context_label = QLabel(tr("lbl_context", self.lang))
        self._context_label.setObjectName("field")
        self._context_label.setFixedWidth(56)
        self.context_input = QLineEdit()
        self.context_input.setMaxLength(MAX_CONTEXT_CHARS)
        self.context_input.setClearButtonEnabled(True)
        self._context_label.setBuddy(self.context_input)
        adv_grid.addWidget(self._context_label, 1, 0)
        adv_grid.addWidget(self.context_input, 1, 1)
        grid.addWidget(self.advanced_box, 4, 0, 1, 3)
        self.advanced_box.hide()

        self._populate_tuning(self._settings)
        self.voice.currentIndexChanged.connect(self._on_tuning_changed)
        self.engine.currentIndexChanged.connect(self._on_tuning_changed)
        self.context_input.editingFinished.connect(self._on_tuning_changed)
        self._sync_tuning_tips()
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
        self.guide_btn = QPushButton("引导")
        self.guide_btn.setObjectName("ghost")
        self.compact = QPushButton("悬浮字幕")
        self.compact.setToolTip("置顶显示最近三句对方字幕，按 Esc 返回主窗口")
        self.compact.clicked.connect(self._open_overlay)
        self.demo = QPushButton("样本体验")
        self.demo.setObjectName("ghost")
        self.demo.setToolTip("由本机播放器播放合成音频并展示字幕，不接入会议")
        self.demo.clicked.connect(self._demo)
        self.sample_note = text_label(_SAMPLE)
        self.interrupt = QPushButton("打断译音")
        self.interrupt.setToolTip(f"立即清空当前正在播报的英文译音（不静音，可随时继续说）({INTERRUPT_SHORTCUT})")
        self.interrupt.clicked.connect(self.interrupt_requested)
        self.mute = QPushButton("静音本机译出")
        self.mute.setObjectName("mute")
        self.mute.setCheckable(True)
        self.mute.setToolTip("停止发送我的语音并清空译音，不控制会议软件静音。对方字幕继续。")
        self.mute.clicked.connect(self._mute)
        self.primary = QPushButton()
        self.primary.setObjectName("primary")
        self.primary.clicked.connect(self._toggle)
        actions.addWidget(self.preflight)
        actions.addWidget(self.guide_btn)
        actions.addWidget(self.demo)
        actions.addWidget(self.sample_note)
        actions.addWidget(self.compact)
        actions.addWidget(self.interrupt)
        actions.addWidget(self.mute)
        actions.addStretch()
        actions.addWidget(self.primary)
        self.footer = text_label('')
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)
        self.duplex.toggled.connect(self._render)
        self._retranslate()
        self._render()

    def _toggle_advanced(self, checked: bool):
        self.advanced_box.setVisible(checked)
        self.more_btn.setText(tr("btn_more_close" if checked else "btn_more_open", self.lang))

    def _toggle_lang(self):
        new_lang = 'en' if self.lang == 'zh' else 'zh'
        updated = Settings(
            voice=self._settings.voice,
            engine=self._settings.engine,
            context=self.context_input.text(),
            cloned_voice_id=self._settings.cloned_voice_id,
            cloned_voice_name=self._settings.cloned_voice_name,
            lang=new_lang,
            onboarding_seen=self._settings.onboarding_seen,
        ).normalized()
        self.apply_settings(updated)
        self.settings_changed.emit(updated)

    def set_glossary_badge(self, count: int = 0, error: str = ''):
        self._glossary_count = count
        self._glossary_error = error
        if error:
            self.glossary.setText(tr('btn_glossary_err', self.lang))
            self.glossary.setToolTip(error)
        else:
            self.glossary.setText(
                tr('btn_glossary_count', self.lang, count=count) if count else tr('btn_glossary', self.lang)
            )
            self.glossary.setToolTip(
                f'{count} active terms. Applied on next session start.' if self.lang == 'en'
                else f'已启用 {count} 条。设置常用名称和指定译法，下次开始时生效。'
            )

    def _retranslate(self):
        L = self.lang
        self.transcript.lang = L
        self.duplex.setText(tr('mode_duplex', L))
        self.subtitles.setText(tr('mode_subtitles', L))
        self.guide_btn.setText(tr('btn_guide', L))
        self.guide_btn.setToolTip(tr('tip_guide', L))
        self.lang_btn.setText(tr('btn_lang_toggle', L))
        self.lang_btn.setToolTip(tr('tip_lang_toggle', L))
        self.refresh.setText(tr('btn_refresh', L))
        self.refresh.setToolTip(tr('tip_refresh', L))
        self.pin.setText(tr('btn_pin', L))
        for key, lbl in self._field_labels.items():
            lbl.setText(tr(key, L))
        self._voice_label.setText(tr('lbl_voice', L))
        self._context_label.setText(tr('lbl_context', L))
        self.install.setText(tr('btn_install_mac' if MACOS else 'btn_install_win', L))
        self.install.setToolTip(tr('tip_install', L))
        self.clone_voice.setText(tr('btn_clone_voice', L))
        self.clone_voice.setToolTip(tr('tip_clone_voice', L))
        self.more_btn.setText(tr('btn_more_close' if self.more_btn.isChecked() else 'btn_more_open', L))
        self.more_btn.setToolTip(tr('tip_more', L))
        self.context_input.setPlaceholderText(tr('ph_context', L))
        self.context_input.setToolTip(tr('tip_context', L))
        self.key_button.setText(tr('btn_key', L))
        self.preflight.setText(tr('btn_preflight', L))
        self.preflight.setToolTip(tr('tip_preflight', L))
        self.demo.setText(tr('btn_demo', L))
        self.demo.setToolTip(tr('tip_demo', L))
        self.compact.setText(tr('btn_compact', L))
        self.compact.setToolTip(tr('tip_compact', L))
        self.interrupt.setText(tr('btn_interrupt', L))
        self.interrupt.setToolTip(tr('tip_interrupt', L, key=INTERRUPT_SHORTCUT))
        self.mute.setToolTip(tr('tip_mute', L))
        self.set_glossary_badge(self._glossary_count, self._glossary_error)
        self._populate_tuning(self._settings)
        self._sync_tuning_tips()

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

    def _populate_tuning(self, settings: Settings):
        v_cur = settings.voice
        e_cur = settings.engine
        with QSignalBlocker(self.voice), QSignalBlocker(self.engine):
            self.voice.clear()
            for idx, (vid, label, desc) in enumerate(settings.voice_choices(self.lang)):
                self.voice.addItem(label, vid)
                self.voice.setItemData(idx, desc, Qt.ToolTipRole)
            self.engine.clear()
            for idx, (eid, label, desc) in enumerate(settings.engine_choices(self.lang)):
                self.engine.addItem(label, eid)
                self.engine.setItemData(idx, desc, Qt.ToolTipRole)
            v_idx = self.voice.findData(v_cur)
            if v_idx >= 0:
                self.voice.setCurrentIndex(v_idx)
            e_idx = self.engine.findData(e_cur)
            if e_idx >= 0:
                self.engine.setCurrentIndex(e_idx)

    def _sync_tuning_tips(self):
        v_desc = self.voice.currentData(Qt.ToolTipRole) or self.voice.currentText()
        e_desc = self.engine.currentData(Qt.ToolTipRole) or self.engine.currentText()
        sep = ': ' if self.lang == 'en' else '：'
        self.voice.setToolTip(escape(f"{self.voice.currentText()}{sep}{v_desc}"))
        self.engine.setToolTip(escape(f"{self.engine.currentText()}{sep}{e_desc}"))

    def _on_tuning_changed(self):
        updated = self.current_settings()
        self._settings = updated
        # Sync engine dropdown back when selecting a cloned voice enforces 'smart' mode.
        with QSignalBlocker(self.engine):
            e_idx = self.engine.findData(updated.engine)
            if e_idx >= 0:
                self.engine.setCurrentIndex(e_idx)
        self._sync_tuning_tips()
        self.settings_changed.emit(updated)
        self._render()

    def apply_settings(self, settings: Settings):
        clean = settings.normalized()
        self._settings = clean
        lang_changed = clean.lang != self.lang
        self.lang = clean.lang
        self._populate_tuning(clean)
        with QSignalBlocker(self.context_input):
            self.context_input.setText(clean.context)
        if lang_changed:
            self._retranslate()
        else:
            self._sync_tuning_tips()
        self._render()

    def current_settings(self) -> Settings:
        return Settings(
            voice=self.voice.currentData() or DEFAULT_VOICE,
            engine=self.engine.currentData() or DEFAULT_ENGINE,
            context=self.context_input.text(),
            cloned_voice_id=self._settings.cloned_voice_id,
            cloned_voice_name=self._settings.cloned_voice_name,
            lang=self.lang,
            onboarding_seen=self._settings.onboarding_seen,
        ).normalized()

    def selection(self):
        both = self.duplex.isChecked()
        settings = self.current_settings()
        return dict(meeting=self.meeting.currentData(), mic=self.mic.currentData() if both else None,
                    cable=self.cable.currentData() if both else None,
                    voice=settings.voice, engine=settings.engine, context=settings.context,
                    cloned_voice_id=settings.cloned_voice_id, cloned_voice_name=settings.cloned_voice_name)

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
            self.interrupt_hotkey_available = None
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
        overlay = self.overlay = CaptionOverlay(self.colors, self.duplex.isChecked() and not self._sample, lang=self.lang)
        overlay.setAttribute(Qt.WA_DontShowOnScreen, self.testAttribute(Qt.WA_DontShowOnScreen))
        overlay.restore_requested.connect(self.restore_window)
        overlay.mute_requested.connect(self.mute.click)
        overlay.interrupt_requested.connect(self.interrupt_requested)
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
        issues = check_critical_mismatch(leg, original, translation) if final and not self._sample else []
        self.transcript.update_line(leg, original, translation, final, warnings=issues)
        self.pages.setCurrentWidget(self.transcript)
        if issues:
            if self.lang == 'en':
                from duologue.i18n import ISSUE_LABELS_EN
                joined = ' / '.join(ISSUE_LABELS_EN.get(i, i) for i in issues)
            else:
                joined = '/'.join(issues)
            self.set_routes(self._incoming, self._outgoing, tr('mismatch_banner', self.lang, items=joined))
        if leg == 'them':
            if self._updating_line:
                self._recent.pop()
            self._recent.append((original, translation))
            self._updating_line = not final
            if self.overlay:
                self.overlay.set_lines(self._recent)

    def _render(self):
        L = self.lang
        state = self._state
        both = self.duplex.isChecked()
        idle = state in ("idle", "error")
        self.setup.setVisible(idle)
        self.guide.setVisible(idle)
        self.preflight.setVisible(idle)
        self.preflight.setEnabled(self._devices is not None and not self._scan_error)
        self.compact.setVisible(state in ('live', 'demo'))
        self.guide_btn.setVisible(idle)
        self.lang_btn.setVisible(idle)
        self.refresh.setVisible(idle)
        self.glossary.setVisible(idle)
        self.transcript.allow_add_term = idle and not self._sample
        self.duplex.setEnabled(idle)
        self.subtitles.setEnabled(idle)
        for widget in self._duplex_widgets:
            widget.setVisible(both)
        # Update compact tuning summary bar so users see active voice/engine/context even when collapsed.
        ctx_text = ' '.join(self.context_input.text().split())
        if both:
            summary_parts = [self.voice.currentText(), self.engine.currentText()]
            if ctx_text:
                summary_parts.append(ctx_text if len(ctx_text) <= 22 else ctx_text[:21] + '…')
            self.tuning_summary.setText(' · '.join(summary_parts))
        else:
            prefix = 'Context: ' if L == 'en' else '会议背景：'
            empty_ctx = 'Optional (click Options)' if L == 'en' else '选填（点右侧展开）'
            shown = ctx_text if len(ctx_text) <= 32 else ctx_text[:31] + '…'
            self.tuning_summary.setText(prefix + (shown or empty_ctx))

        devices = self._devices or {}
        missing_cable = self._devices is not None and not devices.get("cables")
        self.install.setVisible(both and missing_cable and not self._scan_error)
        issue = ""
        self.key_button.setVisible(idle)
        if self._scan_error:
            issue = tr('err_scan_mac' if MACOS else 'err_scan_win', L)
        elif both and devices.get("cable_default"):
            issue = tr('err_cable_default_mac' if MACOS else 'err_cable_default_win', L)
        elif both and devices.get("cable_default_unknown"):
            issue = tr('err_cable_unknown', L)
        elif both and self.meeting.currentData() in devices.get('cable_meetings', ()):
            issue = tr('err_cable_loop', L)
        elif not devices.get("credential", True):
            issue = tr('err_no_key_mac' if MACOS else 'err_no_key_win', L)
        elif both and not missing_cable and not devices.get("cable_output", True):
            issue = tr('err_no_output_mac' if MACOS else 'err_no_output_win', L)
        if not both:
            guide = tr('guide_subtitles', L)
        elif missing_cable:
            driver = "BlackHole 2ch" if MACOS else "VB-CABLE"
            guide = tr('guide_missing_cable', L, driver=driver)
        else:
            endpoint = "BlackHole 2ch" if MACOS else "CABLE Output"
            guide = tr('guide_duplex', L, endpoint=endpoint)
        if MACOS:
            guide += "\n" + tr('guide_mac_perm', L)
        scope = tr('scope_mac' if MACOS else 'scope_win', L)
        self.guide.setText(guide + "\n" + tr('guide_browser', L, scope=scope))
        self.empty.setText(tr('empty_them', L) + ("\n" + tr('empty_me', L) if both else ""))
        title = tr('st_subtitles', L) if state == "live" and not both else tr(f'st_{state}', L)
        tone = "danger" if state == "error" else "muted" if state == "idle" else "accent"
        if idle and issue:
            title, tone = tr('st_check', L), "danger"
        reconnecting = '重连中' in (self._incoming, self._outgoing)
        if reconnecting:
            title, tone = tr('st_reconnecting', L), 'danger'
        warning = self._warning
        if self._outgoing == '重连中' and not self.mute.isChecked():
            warning = tr('warn_out_reconnect', L)
        elif self._incoming == '重连中':
            warning = tr('warn_in_reconnect', L)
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
            sample_banner = tr('sample_banner', L)
            detail = sample_banner + (f" · {detail}" if detail else "")
        elif not detail and state == "error":
            detail = tr('detail_error_fallback', L)
        elif not detail and idle:
            detail = tr('detail_idle_empty' if self.transcript.document().isEmpty() else 'detail_idle_stopped', L)
        elif not detail and state == "live":
            detail = self.meeting.currentText()
        self.detail.setText(detail if len(detail) <= 90 else detail[:89] + "…")
        self.detail.setToolTip(f"<qt>{escape(detail)}</qt>")
        self.detail.setMinimumHeight(0)
        self.detail.setMinimumHeight(max(0, self.detail.heightForWidth(250)))
        self.demo.setVisible(idle)
        if idle and not self._sample:
            doc = self.transcript.document()
            self.sample_note.setText(
                tr('sample_ear_only', L) if doc.isEmpty() else tr('caption_count', L, count=doc.blockCount())
            )
            self.sample_note.setToolTip(tr('sample_banner', L) if doc.isEmpty() else tr('caption_count_tip', L))
        self.sample_note.setVisible(idle and not self._sample)
        self.interrupt.setVisible(state == 'live' and both)
        self.mute.setVisible(state == 'live' and both)
        self.mute.setText(tr('btn_unmute' if self.mute.isChecked() else 'btn_mute', L))
        if state == 'live' and both:
            parts = []
            if self.hotkey_available:
                parts.append(tr('hk_mute', L, key=MUTE_SHORTCUT))
            if self.interrupt_hotkey_available:
                parts.append(tr('hk_interrupt', L, key=INTERRUPT_SHORTCUT))
            if parts:
                self.footer.setText(f"{' · '.join(parts)} · {tr('footer_live_tail', L)}")
            else:
                self.footer.setText(tr('footer_live_no_hotkey', L))
        else:
            self.footer.setText(tr('footer_idle', L))
        if self.overlay:
            self.overlay.set_status('合成样本' if self._sample else self._incoming, self._outgoing,
                                    self.mute.isChecked(), warning)
        if idle:
            self.primary.setText(tr('btn_start_duplex' if both else 'btn_start_subtitles', L))
            ready = self.meeting.currentData() is not None and (not both or (
                self.mic.currentData() is not None and self.cable.currentData() is not None))
            self.primary.setEnabled(ready and not issue)
        else:
            self.primary.setText(tr('btn_stopping' if state == "stopping" else 'btn_stop', L))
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
