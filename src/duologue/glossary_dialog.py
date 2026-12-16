"""Edit a private draft; changes apply on the next explicit start."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHeaderView, QHBoxLayout,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from duologue.glossary import Glossary, MAX_ACTIVE, MAX_ROWS, Term
from duologue.ui import text_label

_STYLE = """
QDialog { background: %(canvas)s; }
QLineEdit { border: 1px solid %(rule)s; border-radius: 6px; background: %(surface)s;
            min-height: 31px; padding: 0 9px; placeholder-text-color: %(muted)s; }
QLineEdit:focus { border-color: %(accent)s; }
QTableWidget { background: %(surface)s; border: 1px solid %(rule)s; gridline-color: %(rule)s;
               selection-background-color: %(control)s; selection-color: %(ink)s; outline: none; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: %(control)s; color: %(ink)s; }
QTableWidget::item:focus { border: 1px solid %(accent)s; }
QTableWidget QLineEdit { min-height: 0; padding: 0 5px; border-radius: 0; }
QHeaderView::section, QTableCornerButton::section { background: %(control)s; color: %(secondary)s;
            border: none; border-right: 1px solid %(rule)s; border-bottom: 1px solid %(rule)s; padding: 6px; }
QLabel#count { font-size: 13px; color: %(accent)s; }
QLabel#warning { color: %(danger)s; font-size: 13px; }
QLabel#brand { font-size: 18px; font-weight: bold; }
QPushButton#primary { min-width: 104px; min-height: 32px; border: 2px solid %(accent)s; border-radius: 7px; background: %(accent)s; color: %(on_accent)s; font-weight: bold; }
QPushButton#primary:hover { background: %(hover)s; border-color: %(hover)s; }
"""


class GlossaryDialog(QDialog):
    def __init__(self, parent, book, path, selected=''):
        super().__init__(parent)
        self.path = path
        self.setWindowTitle('Duologue · 个人术语库')
        self.resize(660, 530)
        self.setMinimumSize(560, 410)
        self.setStyleSheet(_STYLE % parent.colors)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(text_label('个人术语库', 'brand'))
        self.count = text_label('', 'count')
        self.count.setToolTip(f'每次最多启用 {MAX_ACTIVE} 条，优先选择本场会议会用到的词。')
        head.addWidget(self.count)
        head.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索术语或译法')
        self.search.setAccessibleName('搜索术语')
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(165)
        head.addWidget(self.search)
        layout.addLayout(head)
        tip = text_label('名称只填一次，例如 GitHub。需要固定译法时再填「指定译法」，例如 起订量 ↔ MOQ。')
        tip.setWordWrap(True)
        layout.addWidget(tip)

        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName('个人术语')
        self.table.setHorizontalHeaderLabels(('启用', '术语', '指定译法（选填）'))
        rows = self.table.verticalHeader()
        rows.setMinimumSectionSize(35)
        rows.setSectionResizeMode(QHeaderView.ResizeToContents)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 55)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked |
                                   QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        self.empty = text_label('', 'empty')
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        QVBoxLayout(self.table.viewport()).addWidget(self.empty)
        layout.addWidget(self.table, 1)
        tools = QHBoxLayout()
        self.add = QPushButton('添加术语')
        self.paste = QPushButton('批量粘贴')
        self.paste.setToolTip('每行一个词。也可从表格复制「术语、指定译法」两列。')
        self.remove = QPushButton('删除选中')
        for button in (self.add, self.paste, self.remove):
            tools.addWidget(button)
        tools.addStretch()
        tools.addWidget(text_label('双击编辑 · 每行一个词'))
        layout.addLayout(tools)
        self.error = text_label('', 'warning')
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        foot = QHBoxLayout()
        notice = text_label('本机加密保存。下次开始时，启用的术语和译法会发送给 Gemini，作为识别和翻译提示。')
        notice.setWordWrap(True)
        foot.addWidget(notice, 1)
        self.cancel = QPushButton('取消')
        self.save = QPushButton('保存术语库')
        self.save.setObjectName('primary')
        foot.addWidget(self.cancel)
        foot.addWidget(self.save)
        layout.addLayout(foot)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.add.clicked.connect(lambda: self._append([Term()], edit=True))
        self.paste.clicked.connect(lambda: self.paste_rows(QApplication.clipboard().text()))
        self.remove.clicked.connect(self._remove)
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self._save)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemChanged.connect(self._changed)
        self.search.textChanged.connect(self._filter)
        QShortcut(QKeySequence.Save, self, activated=self._save)
        QShortcut(QKeySequence.Find, self, activated=self.search.setFocus)
        self._append(book.terms)
        if selected:
            for row, term in enumerate(book.terms):
                if selected.casefold() in (s.casefold() for s in term.fields):
                    self.table.setCurrentCell(row, 1)
                    break
            else:
                self._append([Term.from_words(selected)], edit=True)

    def _append(self, terms, edit=False):
        start = self.table.rowCount()
        if len(terms) + start > MAX_ROWS:
            self._warn(f'最多保存 {MAX_ROWS} 条术语。')
            return
        self.search.clear()
        with QSignalBlocker(self.table):
            self.table.setRowCount(start + len(terms))
            for row, term in enumerate(terms, start):
                use = QTableWidgetItem()
                use.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                use.setCheckState(Qt.Checked if term.enabled else Qt.Unchecked)
                self.table.setItem(row, 0, use)
                for col, text in enumerate(term.fields, 1):
                    self.table.setItem(row, col, QTableWidgetItem(text))
        self._changed()
        if edit:
            self.table.setCurrentCell(start, 1)
            self.table.setFocus()
            self.table.editItem(self.table.currentItem())

    def paste_rows(self, text):
        terms = []
        for line in text.splitlines():
            if not line.strip():
                continue
            fields = [word.strip() for word in line.split('\t')]
            if not terms and fields in (['术语'], ['术语', '指定译法'], ['术语', '指定译法（选填）']):
                continue
            if len(fields) > 2 or len(line) > 200 or len(terms) >= MAX_ROWS:
                self._warn(f'请每行粘贴一个词，或复制术语和译法两列，最多 {MAX_ROWS} 行。')
                return
            terms.append(Term.from_words(*fields))
        if not terms:
            self._warn('请先复制术语，每行一个。')
            return
        self._append(terms)
        self.table.scrollToBottom()

    def _selection(self):
        self.remove.setEnabled(bool(self.table.selectionModel().selectedRows()))

    def _remove(self):
        with QSignalBlocker(self.table):
            for row in sorted((i.row() for i in self.table.selectionModel().selectedRows()), reverse=True):
                if not self.table.isRowHidden(row):
                    self.table.removeRow(row)
        self._changed()

    def _filter(self):
        query = self.search.text().strip().casefold()
        self.table.clearSelection()
        for row in range(self.table.rowCount()):
            found = any(query in self.table.item(row, col).text().casefold() for col in (1, 2))
            self.table.setRowHidden(row, not found)
        self._empty_state()

    def _empty_state(self):
        total = self.table.rowCount()
        self.empty.setVisible(all(self.table.isRowHidden(r) for r in range(total)))
        self.empty.setText('没有匹配的词条' if total else '添加常用名称，或粘贴一列术语')

    def _changed(self):
        total = self.table.rowCount()
        active = sum(self.table.item(r, 0).checkState() == Qt.Checked for r in range(total))
        self.count.setText(f'已启用 {active} 条  ·  共 {total} 条')
        self._empty_state()
        self._selection()
        self.error.hide()

    def _draft(self):
        terms = []
        for row in range(self.table.rowCount()):
            word = self.table.item(row, 1).text().strip()
            if not word:
                raise ValueError(f'第 {row + 1} 行：请填写术语。')
            terms.append(Term.from_words(word, self.table.item(row, 2).text(),
                                         self.table.item(row, 0).checkState() == Qt.Checked))
        return Glossary(terms)

    def _warn(self, message):
        self.error.setText(message)
        self.error.show()

    def _save(self):
        self.save.setFocus()
        try:
            self._draft().save(self.path)
        except ValueError as exc:
            self.search.clear()
            self._warn(str(exc))
            return
        self.accept()
