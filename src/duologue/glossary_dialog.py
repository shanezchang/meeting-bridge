"""Edit a private glossary draft with scene groups and encrypted cross-platform import/export."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QHeaderView,
    QHBoxLayout, QInputDialog, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from duologue.glossary import Glossary, MAX_ACTIVE, MAX_ROWS, Term
from duologue.i18n import tr
from duologue.ui import text_label

_STYLE = """
QDialog { background: %(canvas)s; }
QLineEdit { border: 1px solid %(rule)s; border-radius: 6px; background: %(surface)s;
            min-height: 31px; padding: 0 9px; placeholder-text-color: %(muted)s; }
QLineEdit:focus { border-color: %(accent)s; }
QComboBox { border: 1px solid %(rule)s; border-radius: 6px; background: %(surface)s;
            min-height: 28px; padding: 0 8px; }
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
        self.lang = getattr(parent, 'lang', 'zh')
        self.setWindowTitle(tr('gl_title', self.lang))
        self.resize(720, 560)
        self.setMinimumSize(580, 430)
        self.setStyleSheet(_STYLE % parent.colors)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(text_label(tr('gl_heading', self.lang), 'brand'))
        self.count = text_label('', 'count')
        self.count.setToolTip(
            f'Up to {MAX_ACTIVE} active terms per session.' if self.lang == 'en'
            else f'每次最多启用 {MAX_ACTIVE} 条，优先选择本场会议会用到的词。'
        )
        head.addWidget(self.count)
        head.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('gl_search', self.lang))
        self.search.setAccessibleName(tr('gl_search', self.lang))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(180)
        head.addWidget(self.search)
        layout.addLayout(head)

        tip = text_label(tr('gl_tip', self.lang))
        tip.setWordWrap(True)
        layout.addWidget(tip)

        # Scene group filter bar
        group_bar = QHBoxLayout()
        group_bar.setSpacing(8)
        group_bar.addWidget(text_label(tr('gl_col_group', self.lang), 'field'))
        self.group_filter = QComboBox()
        self.group_filter.setMinimumWidth(130)
        self.enable_group_btn = QPushButton(tr('gl_enable_group', self.lang))
        self.enable_group_btn.setObjectName('small')
        self.disable_group_btn = QPushButton(tr('gl_disable_group', self.lang))
        self.disable_group_btn.setObjectName('small')
        group_bar.addWidget(self.group_filter)
        group_bar.addWidget(self.enable_group_btn)
        group_bar.addWidget(self.disable_group_btn)
        group_bar.addStretch()
        self.export_btn = QPushButton(tr('gl_export', self.lang))
        self.export_btn.setObjectName('small')
        self.import_btn = QPushButton(tr('gl_import', self.lang))
        self.import_btn.setObjectName('small')
        group_bar.addWidget(self.export_btn)
        group_bar.addWidget(self.import_btn)
        layout.addLayout(group_bar)

        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName(tr('gl_heading', self.lang))
        self.table.setHorizontalHeaderLabels((
            tr('gl_col_use', self.lang),
            tr('gl_col_term', self.lang),
            tr('gl_col_map', self.lang),
            tr('gl_col_group', self.lang),
        ))
        rows = self.table.verticalHeader()
        rows.setMinimumSectionSize(34)
        rows.setSectionResizeMode(QHeaderView.ResizeToContents)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 52)
        self.table.setColumnWidth(3, 108)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked |
                                   QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        self.empty = text_label('', 'empty')
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        QVBoxLayout(self.table.viewport()).addWidget(self.empty)
        layout.addWidget(self.table, 1)

        tools = QHBoxLayout()
        self.add = QPushButton(tr('gl_add', self.lang))
        self.paste = QPushButton(tr('gl_paste', self.lang))
        self.paste.setToolTip('每行一个词，或从表格复制 2–3 列（术语、译法、分组）。' if self.lang != 'en'
                              else 'One term per line, or paste 2–3 tab columns (term, translation, group).')
        self.remove = QPushButton(tr('gl_remove', self.lang))
        for button in (self.add, self.paste, self.remove):
            tools.addWidget(button)
        tools.addStretch()
        tools.addWidget(text_label(tr('gl_dblclick', self.lang)))
        layout.addLayout(tools)

        self.error = text_label('', 'warning')
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)

        foot = QHBoxLayout()
        notice = text_label(tr('gl_notice', self.lang))
        notice.setWordWrap(True)
        foot.addWidget(notice, 1)
        self.cancel = QPushButton(tr('gl_cancel', self.lang))
        self.save = QPushButton(tr('gl_save', self.lang))
        self.save.setObjectName('primary')
        foot.addWidget(self.cancel)
        foot.addWidget(self.save)
        layout.addLayout(foot)

        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

        self.add.clicked.connect(lambda: self._append([Term(group=self._active_group_for_new())], edit=True))
        self.paste.clicked.connect(lambda: self.paste_rows(QApplication.clipboard().text()))
        self.remove.clicked.connect(self._remove)
        self.enable_group_btn.clicked.connect(lambda: self._set_visible_enabled(True))
        self.disable_group_btn.clicked.connect(lambda: self._set_visible_enabled(False))
        self.export_btn.clicked.connect(self._export_portable)
        self.import_btn.clicked.connect(self._import_portable)
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self._save)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemChanged.connect(self._changed)
        self.search.textChanged.connect(self._filter)
        self.group_filter.currentIndexChanged.connect(self._filter)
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

    def _active_group_for_new(self) -> str:
        val = self.group_filter.currentData()
        return '' if val in (None, '__all__', '') else val

    def _rebuild_groups(self):
        current = self.group_filter.currentData()
        groups = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 3)
            g = (item.text().strip() if item else '')
            if g and g not in (tr('gl_default_group', 'zh'), tr('gl_default_group', 'en')) and g not in groups:
                groups.append(g)
        with QSignalBlocker(self.group_filter):
            self.group_filter.clear()
            self.group_filter.addItem(tr('gl_all_groups', self.lang), '__all__')
            self.group_filter.addItem(tr('gl_default_group', self.lang), '')
            for g in groups:
                self.group_filter.addItem(g, g)
            idx = self.group_filter.findData(current)
            self.group_filter.setCurrentIndex(max(0, idx))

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
                self.table.setItem(row, 3, QTableWidgetItem(term.group))
        self._changed()
        if edit:
            self.table.setCurrentCell(start, 1)
            self.table.setFocus()
            self.table.editItem(self.table.currentItem())

    def paste_rows(self, text):
        terms = []
        default_group = self._active_group_for_new()
        for line in text.splitlines():
            if not line.strip():
                continue
            fields = [word.strip() for word in line.split('\t')]
            if not terms and fields in (
                ['术语'], ['术语', '指定译法'], ['术语', '指定译法（选填）'],
                ['术语', '指定译法', '分组'], ['术语', '指定译法（选填）', '分组'],
                ['Term'], ['Term', 'Translation'], ['Term', 'Translation', 'Group'],
            ):
                continue
            if len(fields) > 3 or len(line) > 220 or len(terms) >= MAX_ROWS:
                self._warn(f'请每行粘贴 1–3 列（术语、译法、分组），最多 {MAX_ROWS} 行。')
                return
            word = fields[0]
            trans = fields[1] if len(fields) >= 2 else ''
            grp = fields[2] if len(fields) >= 3 else default_group
            terms.append(Term.from_words(word, trans, True, grp))
        if not terms:
            self._warn('请先复制术语，每行一个。')
            return
        self._append(terms)
        self.table.scrollToBottom()

    def _set_visible_enabled(self, enabled: bool):
        state = Qt.Checked if enabled else Qt.Unchecked
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                if not self.table.isRowHidden(row):
                    self.table.item(row, 0).setCheckState(state)
        self._changed()

    def _export_portable(self):
        try:
            book = self._draft()
        except ValueError as exc:
            self._warn(str(exc))
            return
        pwd, ok = QInputDialog.getText(
            self,
            '加密导出词库' if self.lang != 'en' else 'Export Encrypted Glossary',
            '设置迁移口令（至少 4 位，用于在另一台 Windows/Mac 导入）：' if self.lang != 'en'
            else 'Enter a transfer passphrase (4+ chars) to import on Windows/macOS:',
            QLineEdit.Password,
        )
        if not ok:
            return
        try:
            blob = book.export_portable(pwd)
        except ValueError as exc:
            self._warn(str(exc))
            return
        target, _ = QFileDialog.getSaveFileName(
            self,
            '保存加密词库' if self.lang != 'en' else 'Save Encrypted Glossary',
            str(Path.home() / 'duologue-glossary.dlg'),
            'Duologue Glossary (*.dlg);;All Files (*)',
        )
        if not target:
            return
        try:
            Path(target).write_bytes(blob)
            QMessageBox.information(
                self,
                '已导出' if self.lang != 'en' else 'Exported',
                f'已加密导出 {len(book.terms)} 条术语。' if self.lang != 'en'
                else f'Exported {len(book.terms)} encrypted terms.',
            )
        except OSError:
            self._warn('写入文件失败，请检查目标路径权限。' if self.lang != 'en' else 'Failed to write export file.')

    def _import_portable(self):
        src, _ = QFileDialog.getOpenFileName(
            self,
            '选择加密词库文件' if self.lang != 'en' else 'Select Encrypted Glossary',
            str(Path.home()),
            'Duologue Glossary (*.dlg);;All Files (*)',
        )
        if not src:
            return
        pwd, ok = QInputDialog.getText(
            self,
            '输入迁移口令' if self.lang != 'en' else 'Enter Transfer Passphrase',
            '输入导出时设置的口令：' if self.lang != 'en' else 'Passphrase used during export:',
            QLineEdit.Password,
        )
        if not ok:
            return
        try:
            current = self._draft() if self.table.rowCount() else Glossary()
            incoming = Glossary.import_portable(Path(src).read_bytes(), pwd)
            merged, added = current.merge(incoming)
        except (OSError, ValueError) as exc:
            self._warn(str(exc))
            return
        with QSignalBlocker(self.table):
            self.table.setRowCount(0)
        self._append(merged.terms)
        QMessageBox.information(
            self,
            '导入完成' if self.lang != 'en' else 'Imported',
            f'已合并新增 {added} 条术语，点「保存术语库」生效。' if self.lang != 'en'
            else f'Merged {added} new terms. Click Save Glossary to apply.',
        )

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
        group_sel = self.group_filter.currentData()
        self.table.clearSelection()
        for row in range(self.table.rowCount()):
            cols = [self.table.item(row, c).text() if self.table.item(row, c) else '' for c in (1, 2, 3)]
            text_ok = not query or any(query in txt.casefold() for txt in cols)
            row_group = cols[2].strip()
            if row_group in (tr('gl_default_group', 'zh'), tr('gl_default_group', 'en')):
                row_group = ''
            group_ok = (group_sel in (None, '__all__')) or (row_group == group_sel)
            self.table.setRowHidden(row, not (text_ok and group_ok))
        self._empty_state()

    def _empty_state(self):
        total = self.table.rowCount()
        self.empty.setVisible(all(self.table.isRowHidden(r) for r in range(total)))
        self.empty.setText(tr('gl_empty_match' if total else 'gl_empty_init', self.lang))

    def _changed(self):
        total = self.table.rowCount()
        active = sum(self.table.item(r, 0).checkState() == Qt.Checked for r in range(total))
        self.count.setText(tr('gl_count', self.lang, active=active, total=total))
        self._rebuild_groups()
        self._filter()
        self._selection()
        self.error.hide()

    def _draft(self):
        terms = []
        for row in range(self.table.rowCount()):
            word = self.table.item(row, 1).text().strip()
            if not word:
                raise ValueError(f'第 {row + 1} 行：请填写术语。')
            trans = self.table.item(row, 2).text() if self.table.item(row, 2) else ''
            grp = self.table.item(row, 3).text() if self.table.item(row, 3) else ''
            terms.append(Term.from_words(
                word, trans, self.table.item(row, 0).checkState() == Qt.Checked, grp,
            ))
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
