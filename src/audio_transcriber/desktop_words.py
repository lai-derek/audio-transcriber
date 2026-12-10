"""Edit the library's custom words and dictation snippets."""

from pathlib import Path
from typing import cast

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .dictionary import DictionaryEntry, WordSettings


class EntryList(QWidget):
    def __init__(self, entries: tuple[DictionaryEntry, ...], *, snippets: bool) -> None:
        super().__init__()
        self.snippets = snippets
        layout = QVBoxLayout(self)
        help_text = QLabel(
            "Say the phrase by itself. For example, “my email” inserts your saved address."
            if snippets
            else "Correct phrases in lectures and dictation, such as “pie torch” → “PyTorch”."
        )
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        self.table = QTableWidget(0, 2)
        self.table.setAccessibleName("Dictation snippets" if snippets else "Custom words")
        self.table.setHorizontalHeaderLabels(
            ["Spoken phrase", "Saved text" if snippets else "Write as"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.cellDoubleClicked.connect(lambda row, _column: self.edit(row))
        for entry in entries:
            self.set_entry(self.table.rowCount(), entry)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        add = QPushButton("Add…")
        add.clicked.connect(lambda: self.edit(self.table.rowCount()))
        buttons.addWidget(add)
        self.edit_button = QPushButton("Edit…")
        self.edit_button.clicked.connect(lambda: self.edit(self.table.currentRow()))
        buttons.addWidget(self.edit_button)
        self.remove_button = QPushButton("Remove")
        self.remove_button.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()))
        buttons.addWidget(self.remove_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.update_buttons()

    def update_buttons(self) -> None:
        selected = bool(self.table.selectedItems())
        self.edit_button.setEnabled(selected)
        self.remove_button.setEnabled(selected)

    def entry(self, row: int) -> DictionaryEntry:
        spoken = cast(QTableWidgetItem, self.table.item(row, 0))
        written = cast(QTableWidgetItem, self.table.item(row, 1))
        return DictionaryEntry(spoken.text(), written.text())

    def entries(self) -> tuple[DictionaryEntry, ...]:
        return tuple(self.entry(row) for row in range(self.table.rowCount()))

    def set_entry(self, row: int, entry: DictionaryEntry) -> None:
        if row == self.table.rowCount():
            self.table.insertRow(row)
        for column, value in enumerate((entry.spoken, entry.written)):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            self.table.setItem(row, column, item)

    def edit(self, row: int) -> None:
        if row < 0:
            return
        entry = self.entry(row) if row < self.table.rowCount() else DictionaryEntry("", "")
        editor = QDialog(self)
        editor.setWindowTitle("Dictation snippet" if self.snippets else "Custom word")
        editor.setMinimumWidth(430)
        layout = QFormLayout(editor)
        spoken = QLineEdit(entry.spoken)
        layout.addRow("Spoken phrase", spoken)
        if self.snippets:
            expansion = QPlainTextEdit(entry.written)
            layout.addRow("Saved text", expansion)
            read = expansion.toPlainText
            changed = expansion.textChanged
        else:
            written = QLineEdit(entry.written)
            layout.addRow("Write as", written)
            read = written.text
            changed = written.textChanged
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)

        def update() -> None:
            ok.setEnabled(bool(spoken.text().strip() and read().strip()))

        spoken.textChanged.connect(update)
        changed.connect(update)
        update()
        buttons.accepted.connect(editor.accept)
        buttons.rejected.connect(editor.reject)
        layout.addRow(buttons)
        if editor.exec():
            text = read() if self.snippets else read().strip()
            self.set_entry(row, DictionaryEntry(spoken.text().strip(), text))
            self.table.selectRow(row)


class WordSettingsDialog(QDialog):
    def __init__(self, library: Path, settings: WordSettings, parent: QWidget) -> None:
        super().__init__(parent)
        self.library = library
        self.setWindowTitle("Words and snippets")
        self.resize(550, 410)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        self.words = EntryList(settings.words, snippets=False)
        self.snippets = EntryList(settings.snippets, snippets=True)
        tabs.addTab(self.words, "Words")
        tabs.addTab(self.snippets, "Snippets")
        layout.addWidget(tabs)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def save(self) -> None:
        try:
            WordSettings(self.words.entries(), self.snippets.entries()).save(self.library)
        except (OSError, ValueError) as error:
            self.error.setText(str(error))
            return
        self.accept()
