"""Dictations library, independent of the selected lecture and its editor."""

from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QTextCursor, QWheelEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .desktop_player import LecturePlayer
from .desktop_text_view import PopoutTextWindow, WrappingControls
from .dictation import remove_takes
from .storage import SAFE_ID, atomic_write, safe_child

if TYPE_CHECKING:
    from .desktop_dictation import DictationWindow


class DictationText(QTextEdit):
    zoom = Signal(int)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom.emit(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)


class TakesView(QSplitter):
    def __init__(self, dialog: DictationWindow) -> None:
        super().__init__(dialog.owner)
        self.hide()
        self.dialog = dialog
        self.sidebar = left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search dictations")
        self.search.setAccessibleName("Search dictations")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        column.addWidget(self.search)
        dialog.results.setMinimumWidth(250)
        dialog.results.setAccessibleName("Saved dictations")
        dialog.results.setTextElideMode(Qt.TextElideMode.ElideRight)
        dialog.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column.addWidget(dialog.results, 1)
        self.addWidget(left)
        self.pane = right = QWidget()
        panel = QVBoxLayout(right)
        panel.setContentsMargins(8, 0, 0, 0)
        actions = WrappingControls()
        actions.addWidget(dialog.record)
        actions.addWidget(dialog.cancel_button)
        actions.addStretch()
        self.pop = QPushButton("Pop out")
        self.pop.clicked.connect(self.toggle_popout)
        actions.addWidget(self.pop)
        panel.addLayout(actions)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        panel.addWidget(self.message)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        panel.addWidget(self.details)
        dialog.text.setAccessibleName("Dictation text")
        owner = dialog.owner
        tools = WrappingControls()
        self.find_field = QLineEdit()
        self.find_field.setPlaceholderText("Find in dictation")
        self.find_field.setAccessibleName("Find in dictation")
        self.find_field.setClearButtonEnabled(True)
        self.find_field.returnPressed.connect(self.find_next)
        tools.addWidget(self.find_field, 1)
        self.zoom_buttons = owner.add_zoom_buttons(tools)
        dialog.text.zoom.connect(lambda step: owner.set_text_size(owner.text_size + step))
        tools.addWidget(dialog.copy)
        self.export = QPushButton("Export…")
        self.export.clicked.connect(self.export_text)
        dialog.text.textChanged.connect(
            lambda: self.export.setEnabled(not dialog.text.document().isEmpty())
        )
        self.export.setEnabled(False)
        tools.addWidget(self.export)
        panel.addLayout(tools)
        self.player = LecturePlayer()
        self.player.seek_button.hide()
        panel.addWidget(self.player)
        footer = QHBoxLayout()
        footer.addWidget(dialog.raw)
        footer.addStretch()
        self.delete = QPushButton("Delete…")
        self.delete.clicked.connect(self.delete_selected)
        footer.addWidget(self.delete)
        panel.addLayout(footer)
        panel.addWidget(dialog.text, 1)
        self.host = QStackedWidget()
        self.host.addWidget(right)
        self.dock_button = QPushButton("Dock dictation view")
        self.dock_button.clicked.connect(self.dock)
        self.host.addWidget(self.dock_button)
        self.addWidget(self.host)
        self.popout: PopoutTextWindow | None = None
        self.setChildrenCollapsible(False)
        self.setStretchFactor(1, 3)
        self.setSizes([300, 760])

    def focus_find(self) -> None:
        if self.popout:
            self.popout.raise_()
            self.popout.activateWindow()
        self.find_field.setFocus()
        self.find_field.selectAll()

    def find_next(self) -> None:
        query = self.find_field.text()
        box = self.dialog.text
        if query and not box.find(query):
            box.moveCursor(QTextCursor.MoveOperation.Start)
            box.find(query)

    def export_text(self) -> None:
        text = self.dialog.text.toPlainText()
        path, _ = QFileDialog.getSaveFileName(
            self.pane, "Export dictation", "dictation.txt", "Text (*.txt)"
        )
        if path:
            try:
                atomic_write(Path(path), text.encode("utf-8"))
            except OSError as error:
                QMessageBox.warning(self.pane, "Export dictation", str(error))

    def toggle_popout(self) -> None:
        if self.popout:
            self.dock()
            return
        owner = self.dialog.owner
        self.popout = PopoutTextWindow(
            on_dock=self.dock,
            on_geometry_changed=lambda _: None,
            on_search=self.focus_find,
            on_find_next=self.find_next,
            on_toggle_play=self.player.toggle,
            on_zoom=lambda step: owner.set_text_size(owner.text_size + step),
            on_reset_zoom=owner.zoom_reset_button.click,
            is_closing_app=lambda: owner.exiting,
        )
        self.popout.setWindowTitle("Dictation · Audio Transcriber")
        self.popout.resize(820, 600)
        self.host.setCurrentWidget(self.dock_button)
        self.popout.attach_view(self.pane)
        self.pop.setText("Dock back")
        self.popout.ensure_on_screen()
        self.popout.show()
        owner._sync_view_controls()

    def dock(self) -> None:
        if self.popout is None:
            return
        window, self.popout = self.popout, None
        window.detach_view(self.pane)
        self.host.addWidget(self.pane)
        self.host.setCurrentWidget(self.pane)
        self.pop.setText("Pop out")
        window.hide()
        window.deleteLater()
        self.dialog.owner._sync_view_controls()

    def add_record(self, record: dict[str, Any]) -> None:
        item = QListWidgetItem()
        self.update_item(item, record)
        self.dialog.results.addItem(item)

    def update_item(self, item: QListWidgetItem, record: dict[str, Any]) -> None:
        try:
            stamp = (
                datetime.fromisoformat(record["created_at"])
                .astimezone()
                .strftime("%b %d, %Y  %I:%M %p")
            )
        except ValueError, OverflowError, OSError:
            stamp = "Unknown date"
        status = record.get("insertion") or record.get("status", "saved")
        level = record.get("cleanup")
        used = (
            f" · {level.capitalize()} ({record.get('cleanup_reason', '')})"
            if isinstance(level, str) and level
            else ""
        )
        preview = " ".join(str(record.get("text") or record.get("raw") or "No text").split())[:100]
        label = f"{stamp} · {status}{used}"
        item.setText(f"{label}\n{preview}")
        item.setData(Qt.ItemDataRole.UserRole, label)
        item.setToolTip(escape(label))

    def filter_rows(self) -> None:
        d = self.dialog
        query = self.search.text().casefold().strip()
        first = -1
        for i, record in enumerate(d.records):
            item = d.results.item(i)
            matches = not query or any(
                query in str(v).casefold()
                for v in (item.text(), record.get("text"), record.get("raw"))
            )
            item.setHidden(not matches)
            if first < 0 and matches:
                first = i
        current = d.results.currentItem()
        if not current or current.isHidden():
            d.results.setCurrentRow(first)
        if first < 0:
            self.show_record(-1)

    def show_record(self, row: int) -> None:
        d = self.dialog
        record = d.records[row] if 0 <= row < len(d.records) else {}
        ident = str(record.get("id", ""))
        self.details.setText(
            d.results.item(row).data(Qt.ItemDataRole.UserRole)
            if record
            else "No matching dictations."
            if self.search.text()
            else "Record a copy or use a dictation shortcut to save text here."
        )
        text = record.get("text") or record.get("raw")
        if d.raw.isChecked() and record.get("raw"):
            text = record["raw"]
        if d.unsaved_text:
            text = d.unsaved_text
            self.details.setText("Unsaved dictation · copy this text before recording again.")
        d.text.setPlainText(str(text or ""))
        d.copy.setEnabled(bool(text))
        d.raw.setEnabled(bool(record.get("raw")))
        self.delete.setEnabled(bool(ident) and not d.busy and not d.unsaved_text)
        source = None
        if not d.unsaved_text and SAFE_ID.fullmatch(ident) and self.isVisible():
            try:
                wav = safe_child(d.root / "jobs", ident) / "recording.wav"
                if wav.is_file() and not wav.is_symlink():
                    source = wav
            except OSError, ValueError:
                pass
        self.player.load(source)
        self.player.setVisible(source is not None)

    def delete_selected(self) -> None:
        d = self.dialog
        row = d.results.currentRow()
        if d.busy or row < 0:
            return
        ident = str(d.records[row]["id"])
        answer = QMessageBox.question(
            self, "Delete dictation", "Permanently delete this recording and its text?"
        )
        if answer != QMessageBox.StandardButton.Yes or d.busy:
            return
        self.player.load(None)
        self._remove(ident, retry=True)

    def _remove(self, ident: str, *, retry: bool) -> None:
        d = self.dialog
        removed = remove_takes(d.root, None, only=ident)
        if not removed and retry:
            # Qt may still be releasing the file on its decoder thread on Windows.
            self.delete.setEnabled(False)
            QTimer.singleShot(200, self, lambda: self._remove(ident, retry=False))
            return
        d._refresh_history()
        self.message.show()
        self.message.setText(
            "Dictation deleted." if removed else "Could not delete this take. Try again."
        )
