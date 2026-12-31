"""A small dictation status near the bottom centre of the screen that leaves focus alone.

It never activates, takes no clicks (they go to the window under it), stays out of
Alt+Tab and the taskbar, and never shows the dictated words: only the stage, the elapsed
time and the microphone level.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPaintEvent,
    QScreen,
)
from PySide6.QtWidgets import QWidget

LABELS = {
    "cancelled": "Recording cancelled",
    "copied": "Dictation copied",
    "empty": "No dictation to copy",
    "failed": "Dictation failed · check Dictations",
    "saved": "Saved in Dictations",
    "no_speech": "No speech recognized",
    "no_mic": "Check your microphone",
    "no_model": "Select an installed speech model",
    "no_focus": "Focus an editable text field",
    "storage": "Check available storage",
    "unsaved": "Not saved · copy text in Dictations",
    "hold": "Hold until Recording appears",
    "processing_file": "File processing · try speech-only",
    "wait": "Wait for file processing to finish",
    "starting": "Starting…",
    "recording": "Recording",
    "transcribing": "Transcribing…",
    "cleaning": "Cleaning up…",
    "typing": "Typing…",
    "inserted": "Inserted",
    "skipped": "Not typed · saved in Dictations",
}
BOTTOM_GAP = 48  # Logical pixels above the bottom of the screen's usable area.
LEVEL_INTERVAL = 0.1  # Seconds between microphone-level repaints.


def clock(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


class DictationOverlay(QWidget):
    def __init__(self) -> None:
        flags = (
            Qt.WindowType.Tool  # No taskbar button, not in Alt+Tab.
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus  # Never the foreground window.
            | Qt.WindowType.WindowTransparentForInput  # Clicks pass through.
            | Qt.WindowType.NoDropShadowWindowHint
        )
        super().__init__(None, flags)
        self.setObjectName("dictationStatus")
        self.setAccessibleName("Dictation status")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.allowed = True  # The "Show the recording indicator" setting.
        self.state = "hidden"
        self.started = 0.0
        self.level = 0
        self.level_at = 0.0
        self.generation = 0  # A timer from an earlier take never hides a later one.
        self.target: QScreen | None = None
        self.clock = QTimer(self)
        self.clock.setInterval(250)
        self.clock.timeout.connect(self.update)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.screenRemoved.connect(self._screen_removed)
            app.screenAdded.connect(lambda _screen: self._place())

    # -- state -------------------------------------------------------------------------

    def set_enabled(self, on: bool) -> None:
        self.allowed = on
        if not on:
            self.hide_now()

    def show_state(self, state: str, *, started: float = 0.0, linger_ms: int = 0) -> None:
        """Show a stage; `linger_ms` hides it again after that long unless a later state
        replaced it."""
        self.generation += 1
        if state not in LABELS or not self.allowed:
            self.hide_now()
            return
        new_take = state == "starting"
        if new_take or not self.isVisible():
            self.target = self._pointer_screen()
        self.state = state
        if started:
            self.started = started
        if state != "recording":
            self.level = 0
        self.setAccessibleDescription(LABELS[state])
        self.resize(self.sizeHint())
        self._place()
        if not self.isVisible():
            self.show()
        self.update()
        if state == "recording":
            self.clock.start()
        else:
            self.clock.stop()
        if linger_ms:
            generation = self.generation
            QTimer.singleShot(linger_ms, self, lambda: self._linger_over(generation))

    def _linger_over(self, generation: int) -> None:
        if generation == self.generation:
            self.hide_now()

    def hide_now(self) -> None:
        self.generation += 1
        self.state = "hidden"
        self.clock.stop()
        self.hide()

    def set_level(self, level: int) -> None:
        """The real microphone level, repainted at most ten times a second."""
        now = time.monotonic()
        if self.state != "recording" or now - self.level_at < LEVEL_INTERVAL:
            return
        self.level_at = now
        level = max(0, min(100, level))
        if level != self.level:
            self.level = level
            self.update()

    # -- placement ---------------------------------------------------------------------

    @staticmethod
    def _pointer_screen() -> QScreen | None:
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    def _screen_removed(self, screen: QScreen) -> None:
        if screen is self.target:
            self.target = self._pointer_screen()
        self._place()

    def _place(self) -> None:
        screen = self.target
        if screen is None or screen not in QGuiApplication.screens():
            screen = self.target = self._pointer_screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        size = self.size().boundedTo(area.size())
        x = area.center().x() - size.width() // 2
        y = area.bottom() - size.height() - BOTTOM_GAP
        place = QRect(x, max(area.top(), y), size.width(), size.height())
        if self.geometry() != place:
            self.setGeometry(place)

    # -- drawing -----------------------------------------------------------------------

    def caption(self) -> str:
        if self.state == "recording":
            return f"{LABELS['recording']}  {clock(time.monotonic() - self.started)}"
        return LABELS.get(self.state, "")

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        if self.state == "recording":
            width = metrics.horizontalAdvance("Recording  99:59") + 22 + 64
        else:
            width = metrics.horizontalAdvance(self.caption())
        return QSize(width + 32, metrics.height() + 18)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(32, 33, 36, 235))
        painter.drawRoundedRect(bounds, bounds.height() / 2, bounds.height() / 2)
        x = 16.0
        middle = bounds.center().y()
        if self.state == "recording":
            painter.setBrush(QColor("#e5484d"))
            painter.drawEllipse(QRectF(x, middle - 5, 10, 10))
            x += 22
        painter.setPen(QColor("white"))
        text_width = self.width() - x - (80 if self.state == "recording" else 16)
        painter.drawText(
            QRectF(x, 0, text_width, self.height()),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self.caption(),
        )
        if self.state == "recording":
            track = QRectF(self.width() - 76, middle - 3, 56, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 60))
            painter.drawRoundedRect(track, 3, 3)
            painter.setBrush(QColor("#7ee787"))
            painter.drawRoundedRect(
                QRectF(track.x(), track.y(), track.width() * self.level / 100, track.height()), 3, 3
            )
        painter.end()
