"""Notification area controls and a recording indicator that leaves focus alone."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

if TYPE_CHECKING:
    from .desktop_dictation import DictationWindow
    from .desktop_ui import LectureWindow


def state_icon(color: str) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(1, 1, 30, 30)
    painter.setBrush(Qt.GlobalColor.white)
    painter.drawRoundedRect(12, 5, 8, 15, 4, 4)
    painter.drawRoundedRect(15, 18, 2, 8, 1, 1)
    painter.drawRoundedRect(11, 24, 10, 2, 1, 1)
    painter.end()
    return QIcon(pixmap)


class DictationTray:
    def __init__(self, owner: LectureWindow, dictation: DictationWindow) -> None:
        self.owner = owner
        self.dictation = dictation
        self.icons = {
            "idle": state_icon("#355372"),
            "recording": state_icon("#b82031"),
            "working": state_icon("#a65d13"),
        }
        self.icon = QSystemTrayIcon(self.icons["idle"], owner)
        self.menu = QMenu(owner)
        self.menu.addAction("Open Audio Transcriber", owner._bring_to_front)
        self.menu.addAction("Dictations", owner.open_dictations)
        self.menu.addAction("Dictation settings…", owner.open_dictation)
        self.menu.addAction("Words and snippets…", self.open_words)
        self.menu.addSeparator()
        self.record = self.menu.addAction("Record a copy", dictation.record_or_stop)
        self.cancel = self.menu.addAction("Cancel take", dictation.cancel)
        self.menu.addSeparator()
        self.menu.addAction("Quit Audio Transcriber", owner.close)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activate)
        self.icon.messageClicked.connect(owner._bring_to_front)

        # The on-screen status is the dictation window's indicator (desktop_overlay).
        self.pill = dictation.overlay
        self.timer = QTimer(owner)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        dictation.changed.connect(self.refresh)
        dictation.feedback.connect(self.feedback)
        self.refresh()
        self.icon.show()

    def open_words(self) -> None:
        self.owner._bring_to_front()
        self.owner.open_word_settings()

    def activate(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.owner._bring_to_front()

    def refresh(self) -> None:
        state = self.dictation.state
        icon = state if state in self.icons else "working"
        self.icon.setIcon(self.icons[icon])
        shortcut = self.dictation.shortcut
        if state == "recording":
            seconds = int(time.monotonic() - self.dictation.started)
            label = "Speech only" if self.dictation.speech_only else "Recording"
            caption = f"{label}  {seconds // 60}:{seconds % 60:02d}"
        else:
            idle = (
                self.dictation.hotkey_text.text()
                if shortcut and shortcut.enabled
                else "Shortcut off"
            )
            caption = {
                "idle": idle,
                "preparing": "Checking the target field…",
                "converting": "Preparing audio…",
                "processing": "Transcribing…",
                "inserting": "Typing…",
            }[state]
        self.icon.setToolTip(f"Audio Transcriber · {caption}")
        self.record.setText("Stop recording" if state == "recording" else "Record a copy")
        self.record.setEnabled(state in ("idle", "recording"))
        self.cancel.setEnabled(state != "idle")
        if state == "recording" and not self.timer.isActive():
            self.timer.start()  # The tooltip's elapsed time.
        elif state != "recording":
            self.timer.stop()

    def feedback(self, message: str) -> None:
        if not self.dictation.isVisible() and not message.startswith("Text saved and input sent"):
            self.icon.showMessage("Audio Transcriber", message, self.icon.icon(), 5000)

    def close(self) -> None:
        self.dictation.changed.disconnect(self.refresh)
        self.dictation.feedback.disconnect(self.feedback)
        self.timer.stop()
        self.icon.hide()
        self.icon.deleteLater()
        self.menu.deleteLater()
