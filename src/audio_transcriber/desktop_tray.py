"""Notification area controls and a recording indicator that leaves focus alone."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QMenu, QSystemTrayIcon, QVBoxLayout, QWidget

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
        self.menu.addAction("Dictation and recovered text…", owner.open_dictation)
        self.menu.addAction("Words and snippets…", self.open_words)
        self.menu.addSeparator()
        self.record = self.menu.addAction("Record a copy", dictation.record_or_stop)
        self.cancel = self.menu.addAction("Cancel take", dictation.cancel)
        self.menu.addSeparator()
        self.menu.addAction("Quit Audio Transcriber", owner.close)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activate)
        self.icon.messageClicked.connect(owner._bring_to_front)

        flags = (
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.pill = QWidget(None, flags)
        self.pill.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.pill.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pill.setObjectName("dictationStatus")
        self.pill.setStyleSheet(
            "QWidget#dictationStatus { background: #202124; border-radius: 14px; }"
            "QLabel { color: white; padding: 4px; }"
        )
        layout = QVBoxLayout(self.pill)
        layout.setContentsMargins(10, 3, 10, 3)
        self.label = QLabel()
        self.label.setAccessibleName("Dictation status")
        layout.addWidget(self.label)
        self.timer = QTimer(self.pill)
        self.timer.setInterval(200)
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
        if state == "idle" or self.dictation.isVisible():
            self.timer.stop()
            self.pill.hide()
            return
        self.label.setText(caption)
        self.pill.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.pill.move(
                area.center().x() - self.pill.width() // 2, area.bottom() - self.pill.height() - 40
            )
            self.pill.show()
        if state == "recording" and not self.timer.isActive():
            self.timer.start()

    def feedback(self, message: str) -> None:
        if not self.dictation.isVisible() and not message.startswith("Text saved and input sent"):
            self.icon.showMessage("Audio Transcriber", message, self.icon.icon(), 5000)

    def close(self) -> None:
        self.dictation.changed.disconnect(self.refresh)
        self.dictation.feedback.disconnect(self.feedback)
        self.timer.stop()
        self.pill.close()
        self.pill.deleteLater()
        self.icon.hide()
        self.icon.deleteLater()
        self.menu.deleteLater()
