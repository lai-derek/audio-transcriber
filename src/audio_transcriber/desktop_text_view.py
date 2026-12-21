"""Pop-out transcript view window and safe multi-screen geometry helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtGui import (
    QCloseEvent,
    QKeySequence,
    QMoveEvent,
    QResizeEvent,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QMainWindow,
    QScrollArea,
    QSplitter,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from .desktop_widgets import clamp_rect_to_screen, encode_geometry, screen_for_rect


class WrappingControls(QHBoxLayout):
    """Keep the normal toolbar layout when it fits, wrapping whole controls otherwise."""

    _row_height = 0

    def minimumSize(self) -> QSize:
        size = super().minimumSize()
        widths = (
            item.minimumSize().width()
            for i in range(self.count())
            if (item := self.itemAt(i)) is not None
        )
        size.setWidth(max(widths, default=0))
        size.setHeight(max(size.height(), self._row_height))
        return size

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        size.setHeight(max(size.height(), self._row_height))
        return size

    def maximumSize(self) -> QSize:
        size = super().maximumSize()
        size.setHeight(max(size.height(), self._row_height))
        return size

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        height = self._arrange(rect)
        # Qt does not include heightForWidth in the window's minimum height.
        # Reserve all rows even when the user drags the bottom edge upwards.
        if height != self._row_height:
            self._row_height = height
            self.invalidate()

    def _arrange(self, rect: QRect) -> int:
        full = super().minimumSize()
        if rect.width() >= full.width():
            return full.height()
        # On narrow windows drop decorative spacers, keeping the mode pair together.
        x = y = 0
        gap = max(0, self.spacing())
        for i in range(self.count()):
            item = self.itemAt(i)
            if item is None or item.isEmpty():
                continue
            width = min(rect.width(), item.sizeHint().width())
            if x and x + width > rect.width():
                x = 0
                y += full.height() + gap
            item.setGeometry(QRect(rect.x() + x, rect.y() + y, width, full.height()))
            x += width + gap
        return y + full.height()


class PageScrollArea(QScrollArea):
    """The main window's page: scrolls vertically when the window is too short for the
    controls and a usable text area, never sideways. At ordinary sizes the page fits and
    no scroll bar shows."""

    def __init__(self, content: QWidget) -> None:
        super().__init__()
        self.setObjectName("pageScroll")
        self._reserved: bool | None = None  # Whether the scroll bar's width is reserved.
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setWidget(content)

    def _bar(self) -> int:
        return self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self)

    def _needs_bar(self) -> bool:
        """Whether the page is taller than the window shows, so a scroll bar takes width."""
        content = self.widget()
        return content is not None and (
            content.minimumSizeHint().height() > self.height() - 2 * self.frameWidth()
        )

    def minimumSizeHint(self) -> QSize:
        # Narrower than the page's controls would clip them, since nothing scrolls
        # sideways; any height works because the page scrolls. The scroll bar's width is
        # reserved only while the page is too tall to fit.
        content = self.widget()
        width = content.minimumSizeHint().width() if content is not None else 0
        bar = self._bar() if self._needs_bar() else 0
        return QSize(width + bar + 2 * self.frameWidth(), 120)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        needs = self._needs_bar()
        if needs != self._reserved:
            self._reserved = needs
            self.updateGeometry()

    def sizeHint(self) -> QSize:
        content = self.widget()
        if content is None:
            return super().sizeHint()
        hint = content.sizeHint()
        return QSize(hint.width() + self._bar() + 2 * self.frameWidth(), hint.height())

    def scroll_by_wheel(self, event: QWheelEvent) -> bool:
        """Scroll the page as a wheel turn would; True when it moved."""
        bar = self.verticalScrollBar()
        pixels = event.pixelDelta().y()
        if not pixels:
            notches = event.angleDelta().y() / 120
            pixels = round(notches * bar.singleStep() * QApplication.wheelScrollLines())
        before = bar.value()
        bar.setValue(before - pixels)
        return bar.value() != before


class WheelRouter(QObject):
    """Sends wheel turns to the page instead of to controls that would change a value
    under the pointer (the player position, the version tabs) unless they have keyboard
    focus, and to the page when a reading view has reached its top or bottom. Ctrl+wheel
    is left alone for zoom."""

    def __init__(
        self,
        page: PageScrollArea,
        at_edge: Callable[[QObject, QWheelEvent], bool] | None = None,
    ) -> None:
        super().__init__(page)
        self.page = page
        self.at_edge = at_edge
        self.views: set[QObject] = set()

    def watch_control(self, widget: QWidget) -> None:
        widget.installEventFilter(self)

    def watch_view(self, widget: QObject) -> None:
        self.views.add(widget)
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel:
            return False
        wheel = cast(QWheelEvent, event)
        if wheel.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        if watched in self.views:
            if self.at_edge is not None and self.at_edge(watched, wheel):
                self.page.scroll_by_wheel(wheel)
                return True
            return False
        if isinstance(watched, QWidget) and watched.hasFocus():
            return False
        self.page.scroll_by_wheel(wheel)
        return True


def ensure_usable_splitter(split: QSplitter, min_left: int, min_right: int) -> None:
    """Ensure a visible expanded splitter does not strand either pane at zero width."""
    sizes = split.sizes()
    if len(sizes) != 2:
        return
    total = sum(sizes)
    if total <= 0:
        return
    if sizes[0] > 0 and sizes[1] > 0:
        return
    if total < min_left + min_right:
        left = total // 2
    else:
        left = max(min_left, min(total - min_right, total // 3))
    split.setSizes([left, max(1, total - left)])


class PopoutTextWindow(QMainWindow):
    """Independent resizable/maximizable window hosting the live transcript view."""

    def __init__(
        self,
        *,
        on_dock: Callable[[], None],
        on_geometry_changed: Callable[[str], None],
        on_search: Callable[[], None],
        on_find_next: Callable[[], None],
        on_toggle_play: Callable[[], None],
        on_zoom: Callable[[int], None],
        on_reset_zoom: Callable[[], None],
        is_closing_app: Callable[[], bool],
    ) -> None:
        super().__init__(None)
        self._on_dock = on_dock
        self._on_geometry_changed = on_geometry_changed
        self._is_closing_app = is_closing_app
        self._min_size = (480, 340)
        self.setWindowTitle("Text view · Audio Transcriber")
        self.setStyleSheet("QPushButton { padding: 7px 12px; } QLineEdit { padding: 5px; }")
        container = QWidget()
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(16, 14, 16, 14)
        self.setCentralWidget(container)
        for keys, slot in (
            ("Ctrl+F", on_search),
            ("F3", on_find_next),
            ("Ctrl+Space", on_toggle_play),
            ("Ctrl+=", lambda: on_zoom(1)),
            ("Ctrl++", lambda: on_zoom(1)),
            ("Ctrl+-", lambda: on_zoom(-1)),
            ("Ctrl+0", on_reset_zoom),
        ):
            QShortcut(QKeySequence(keys), self, slot)

    def attach_view(self, widget: QWidget) -> None:
        if self._layout.indexOf(widget) < 0:
            self._layout.addWidget(widget, 1)
        widget.show()

    def detach_view(self, widget: QWidget) -> None:
        self._layout.removeWidget(widget)

    def ensure_on_screen(self) -> None:
        """Clamp non-maximized geometry inside the current screen's available space."""
        if self.windowState() & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowMinimized):
            return
        screen = screen_for_rect(self.geometry(), self.screen())
        if screen is None:
            return
        avail = screen.availableGeometry()
        if self.isVisible():
            client = self.geometry()
            frame = self.frameGeometry()
            if frame.isValid() and client.isValid():
                usable = avail.adjusted(
                    max(0, client.x() - frame.x()),
                    max(0, client.y() - frame.y()),
                    -max(0, frame.right() - client.right()),
                    -max(0, frame.bottom() - client.bottom()),
                )
                if usable.isValid() and usable.width() > 0 and usable.height() > 0:
                    avail = usable
        clamped = clamp_rect_to_screen(self.geometry(), avail, self._min_size)
        if clamped != self.geometry():
            self.setGeometry(clamped)

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        if self.isVisible() and not self.isMinimized():
            self._on_geometry_changed(encode_geometry(self))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.isVisible() and not self.isMinimized():
            self._on_geometry_changed(encode_geometry(self))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if not (
                self.windowState()
                & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowMinimized)
            ):
                self.ensure_on_screen()
            if self.isVisible() and not self.isMinimized():
                self._on_geometry_changed(encode_geometry(self))

    def closeEvent(self, event: QCloseEvent) -> None:
        self._on_geometry_changed(encode_geometry(self))
        if not self._is_closing_app():
            self._on_dock()
        event.accept()
