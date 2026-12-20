"""Floating incoming captions. The main window owns the session and all control state."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor, QTextFormat, QTextOption
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from duologue.i18n import DEFAULT_LANG, route_label, tr
_STYLE = """
QWidget#overlay { background: %(canvas)s; }
QLabel { color: %(secondary)s; font-size: 13px; }
QLabel#incoming { color: %(accent)s; font-weight: bold; }
QLabel#warning { color: %(danger)s; }
QTextEdit { background: %(surface)s; color: %(ink)s; placeholder-text-color: %(muted)s;
    selection-color: %(on_accent)s; selection-background-color: %(accent)s;
    border: 1px solid %(rule)s; border-radius: 8px; }
QScrollBar:vertical { background: %(surface)s; width: 12px; margin: 4px 2px; }
QScrollBar::handle:vertical { background: %(muted)s; min-height: 24px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QPushButton { background: %(surface)s; color: %(ink)s; border: 1px solid %(rule)s;
    border-radius: 7px; padding: 0 10px; min-height: 30px; }
QPushButton:hover { background: %(control)s; }
QPushButton:pressed, QPushButton:checked { background: %(control)s; color: %(accent)s; }
QPushButton:focus, QTextEdit:focus { border-color: %(accent)s; }
QPushButton#stop { background: %(accent)s; color: %(on_accent)s; border: 2px solid %(accent)s;
    min-width: 52px; font-weight: bold; }
QPushButton#stop:hover { background: %(hover)s; }
QPushButton#stop:focus, QPushButton#stop:pressed { border-color: %(ink)s; }
"""


def _label(text, name):
    label = QLabel()
    label.setObjectName(name)
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    return label


class CaptionOverlay(QWidget):
    restore_requested = Signal()
    mute_requested = Signal()
    interrupt_requested = Signal()
    stop_requested = Signal()

    def __init__(self, colors, duplex, lang: str = DEFAULT_LANG):
        # A normal, independent native window keeps title-bar dragging and edge resizing.
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint)
        self.lang = lang
        self.setWindowTitle(tr("ov_title", lang))
        self.setObjectName("overlay")
        font = QFont(["PingFang SC", "Microsoft YaHei UI", "Source Han Sans CN", "Noto Sans SC", "Microsoft YaHei"])
        font.setPixelSize(14)
        self.setFont(font)
        self.setStyleSheet(_STYLE % colors)
        self.resize(600, 212)
        self._colors = colors
        self._lines = ()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        status = QHBoxLayout()
        self._incoming = _label(tr("ov_incoming", lang), "incoming")
        self._outgoing = _label(tr("ov_outgoing" if duplex else "ov_subtitles_only", lang), "outgoing")
        status.addWidget(self._incoming)
        status.addStretch()
        status.addWidget(self._outgoing)
        layout.addLayout(status)
        self._warning = _label("", "warning")
        self._warning.setWordWrap(True)
        self._warning.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._warning.hide()
        layout.addWidget(self._warning)

        self._captions = QTextEdit()
        self._captions.setAccessibleName(tr("ov_incoming", lang))
        self._captions.setReadOnly(True)
        self._captions.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self._captions.setUndoRedoEnabled(False)  # Never retain previous drafts in the edit history.
        self._captions.setTabChangesFocus(True)
        self._captions.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self._captions.setPlaceholderText(tr("ov_placeholder", lang))
        self._captions.document().setDocumentMargin(8)
        layout.addWidget(self._captions, 1)
        self._formats = {}
        for role, size in (("ink", 21), ("secondary", 18), ("muted", 15)):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(colors[role]))
            fmt.setProperty(QTextFormat.FontPixelSize, size)
            self._formats[role] = fmt
        self._formats["ink"].setFontWeight(QFont.DemiBold)
        self._follow = True
        scroll = self._captions.verticalScrollBar()
        scroll.valueChanged.connect(self._track)
        scroll.rangeChanged.connect(self._scroll)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        layout.addLayout(controls)
        restore = QPushButton(tr("ov_restore", lang))
        restore.setToolTip(tr("ov_restore_tip", lang))
        restore.clicked.connect(self.restore_requested)
        controls.addWidget(restore)
        self._english = QPushButton(tr("ov_english", lang))
        self._english.setCheckable(True)
        self._english.toggled.connect(self._render)
        controls.addWidget(self._english)
        pin = QPushButton(tr("btn_pin", lang))
        pin.setCheckable(True)
        pin.setChecked(True)
        pin.toggled.connect(self._pin)
        controls.addWidget(pin)
        controls.addStretch()
        self._interrupt = QPushButton(tr("btn_interrupt", lang)) if duplex else None
        if self._interrupt is not None:
            self._interrupt.clicked.connect(self.interrupt_requested)
            controls.addWidget(self._interrupt)
        self._mute = QPushButton(tr("btn_mute", lang)) if duplex else None
        if self._mute is not None:
            self._mute.clicked.connect(self.mute_requested)
            controls.addWidget(self._mute)
        stop = QPushButton(tr("btn_stop", lang))
        stop.setObjectName("stop")
        stop.clicked.connect(self.stop_requested)
        controls.addWidget(stop)
        restore.setFocus()

    def set_status(self, incoming: str, outgoing: str, muted: bool, warning: str = ""):
        L = self.lang
        self._incoming.setText(f"{tr('ov_incoming', L)} · {route_label(incoming, L)}")
        if self._mute is not None:
            state = tr("ov_muted" if muted else "ov_unmuted", L)
            self._outgoing.setText(f"{tr('ov_outgoing', L)} · {route_label(outgoing, L)} · {state}")
            self._outgoing.setStyleSheet(f'color: {self._colors["danger" if muted else "secondary"]};')
            self._mute.setText(tr("btn_unmute" if muted else "btn_mute", L))
        self._warning.setText(warning)
        self._warning.setVisible(bool(warning))

    def set_lines(self, lines):
        self._lines = tuple(lines)[-3:]
        self._render()

    def _render(self):
        english = self._english.isChecked()
        visible = [(en, zh) for en, zh in self._lines if zh or (english and en)]
        rows = []
        for i, (en, zh) in enumerate(visible, 1):
            if zh:
                rows.append((zh, "ink" if i == len(visible) else "secondary"))
            if english and en:
                rows.append((en, "muted"))

        # One block per displayed row. Replace only changed text, not a selection in an older row.
        cursor = QTextCursor(self._captions.document())
        cursor.beginEditBlock()
        for i, (text, role) in enumerate(rows):
            if i and not cursor.movePosition(QTextCursor.NextBlock):
                cursor.insertBlock()
            text = "\u2028".join(text.splitlines())
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            if cursor.selectedText() != text or cursor.charFormat() != self._formats[role]:
                cursor.insertText(text, self._formats[role])
            else:
                cursor.clearSelection()
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        cursor.endEditBlock()

    def _track(self, value):
        self._follow = self._captions.verticalScrollBar().maximum() - value < 4

    def _scroll(self, minimum, maximum):
        if maximum == minimum:
            self._follow = True
        if self._follow:
            self._captions.verticalScrollBar().setValue(maximum)

    def _pin(self, checked):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, checked)
        self.show()

    def closeEvent(self, event):
        # Never hide the only controls until the owner can restore the main window.
        event.ignore()
        self.restore_requested.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.restore_requested.emit()
        else:
            super().keyPressEvent(event)
