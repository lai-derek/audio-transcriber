"""Reusable Qt widget helpers for wheel scrolling and usable window geometry."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QEvent, QObject, QPointF, QRect, Qt
from PySide6.QtGui import QGuiApplication, QScreen, QWheelEvent
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QWidget


def _guarded_control(widget: QWidget) -> QComboBox | QAbstractSpinBox | None:
    if isinstance(widget, (QComboBox, QAbstractSpinBox)):
        return widget
    parent = widget.parentWidget()
    if isinstance(parent, (QComboBox, QAbstractSpinBox)):
        return parent
    return None


def _clone_wheel_event(event: QWheelEvent, target: QWidget) -> QWheelEvent:
    local_pos = QPointF(target.mapFromGlobal(event.globalPosition().toPoint()))
    return QWheelEvent(
        local_pos,
        event.globalPosition(),
        event.pixelDelta(),
        event.angleDelta(),
        event.buttons(),
        event.modifiers(),
        event.phase(),
        event.inverted(),
        event.source(),
        event.pointingDevice(),
    )


class WheelScrollGuard(QObject):
    """Ignore mouse wheel events on closed selectors/spin boxes and scroll the parent instead.

    Keyboard input and open combo-box popups remain active.
    """

    _forwarding = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            self._forwarding
            or event.type() != QEvent.Type.Wheel
            or not isinstance(watched, QWidget)
        ):
            return False
        control = _guarded_control(watched)
        if control is None:
            return False
        if isinstance(control, QComboBox) and control.view().isVisible():
            return False
        if not isinstance(event, QWheelEvent):
            return False

        accepted = False
        self._forwarding = True
        try:
            parent = control.parentWidget()
            while parent is not None:
                if parent.isEnabled():
                    forwarded = _clone_wheel_event(event, parent)
                    forwarded.ignore()
                    QApplication.sendEvent(parent, forwarded)
                    if forwarded.isAccepted():
                        accepted = True
                        break
                if parent.isWindow():
                    break
                parent = parent.parentWidget()
        finally:
            self._forwarding = False
        event.setAccepted(accepted)
        return True


def install_wheel_guard(app: QApplication) -> WheelScrollGuard:
    """Cover existing and dynamically created controls across the application."""
    guard = app.findChild(WheelScrollGuard, "", Qt.FindChildOption.FindDirectChildrenOnly)
    if guard is None:
        guard = WheelScrollGuard(app)
        app.installEventFilter(guard)
    return guard


def _intersection_area(a: QRect, b: QRect) -> int:
    overlap = a.intersected(b)
    if overlap.isEmpty():
        return 0
    return overlap.width() * overlap.height()


def screen_for_rect(rect: QRect, fallback: QScreen | None = None) -> QScreen | None:
    """Return the screen with the largest overlap with rect, or a valid fallback screen."""
    screens = QGuiApplication.screens()
    if rect.isValid() and screens:
        best: QScreen | None = None
        best_area = 0
        for screen in screens:
            area = _intersection_area(rect, screen.availableGeometry())
            if area > best_area:
                best_area = area
                best = screen
        if best is not None:
            return best
        center_screen = QGuiApplication.screenAt(rect.center())
        if center_screen is not None:
            return center_screen
    return QGuiApplication.primaryScreen() or fallback or (screens[0] if screens else None)


def rect_intersects_any_screen(rect: QRect) -> bool:
    """Return whether rect has a positive intersection with any current screen."""
    if not rect.isValid():
        return False
    return any(
        _intersection_area(rect, screen.availableGeometry()) > 0
        for screen in QGuiApplication.screens()
    )


def clamp_rect_to_screen(rect: QRect, available: QRect, min_size: tuple[int, int]) -> QRect:
    """Keep a window rectangle inside available screen space with a usable minimum size."""
    if not available.isValid() or available.width() <= 0 or available.height() <= 0:
        return rect
    min_w = min(min_size[0], available.width())
    min_h = min(min_size[1], available.height())
    width = max(min_w, min(rect.width(), available.width()))
    height = max(min_h, min(rect.height(), available.height()))
    max_x = available.x() + available.width() - width
    max_y = available.y() + available.height() - height
    x = max(available.x(), min(rect.x(), max_x))
    y = max(available.y(), min(rect.y(), max_y))
    return QRect(x, y, width, height)


def encode_geometry(widget: QWidget) -> str:
    """Serialize a window's Qt geometry to hex ASCII for settings persistence."""
    return bytes(widget.saveGeometry().toHex().data()).decode("ascii")


def restore_usable_geometry(
    widget: QWidget,
    encoded: str,
    default_size: tuple[int, int],
    min_size: tuple[int, int] = (360, 280),
    *,
    anchor_rect: QRect | None = None,
) -> bool:
    """Return whether saved geometry restored, with a usable default on failure."""
    anchor = anchor_rect if anchor_rect is not None and anchor_rect.isValid() else widget.geometry()
    base_screen = screen_for_rect(anchor, widget.screen())
    if base_screen is not None:
        avail = base_screen.availableGeometry()
        if avail.isValid() and avail.width() > 0 and avail.height() > 0:
            width = min(default_size[0], max(min(min_size[0], avail.width()), avail.width() - 48))
            height = min(
                default_size[1], max(min(min_size[1], avail.height()), avail.height() - 64)
            )
            default_rect = QRect(0, 0, width, height)
            if anchor_rect is not None and anchor_rect.isValid():
                default_rect.moveCenter(anchor_rect.center())
            else:
                default_rect.moveCenter(avail.center())
            widget.setGeometry(clamp_rect_to_screen(default_rect, avail, min_size))
    if not encoded:
        return False
    try:
        raw = QByteArray(bytes.fromhex(encoded))
    except ValueError:
        return False
    if raw.isEmpty() or not widget.restoreGeometry(raw):
        return False
    if widget.windowState() & Qt.WindowState.WindowMinimized:
        widget.setWindowState(widget.windowState() & ~Qt.WindowState.WindowMinimized)
    is_maximized = bool(widget.windowState() & Qt.WindowState.WindowMaximized)
    candidate = (
        widget.normalGeometry()
        if is_maximized and widget.normalGeometry().isValid()
        else widget.geometry()
    )
    on_screen = rect_intersects_any_screen(candidate)
    target_screen = (
        screen_for_rect(candidate, base_screen)
        if on_screen
        else (QGuiApplication.primaryScreen() or base_screen)
    )
    if target_screen is None:
        return True
    avail = target_screen.availableGeometry()
    if not avail.isValid() or avail.width() <= 0 or avail.height() <= 0:
        return True
    clamped = clamp_rect_to_screen(candidate, avail, min_size)
    if is_maximized:
        if not on_screen:
            # Move offscreen maximized windows onto a real screen while keeping maximized state.
            widget.setWindowState(widget.windowState() & ~Qt.WindowState.WindowMaximized)
            widget.setGeometry(clamped)
            widget.setWindowState(widget.windowState() | Qt.WindowState.WindowMaximized)
        return True
    if clamped != widget.geometry():
        widget.setGeometry(clamped)
    return True
