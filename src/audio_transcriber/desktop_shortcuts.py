"""A field that records a keyboard shortcut when the student presses it."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QLineEdit

from .dictation import KEY_NAMES, Hotkey, format_hotkey

MODIFIER_KEYS = {
    Qt.Key.Key_Control: 2,
    Qt.Key.Key_Alt: 1,
    Qt.Key.Key_AltGr: 1,
    Qt.Key.Key_Shift: 4,
    Qt.Key.Key_Meta: 8,
    Qt.Key.Key_Super_L: 8,
    Qt.Key.Key_Super_R: 8,
}
QT_KEYS = {
    Qt.Key.Key_Space: 32,
    Qt.Key.Key_Return: 13,
    Qt.Key.Key_Enter: 13,
    Qt.Key.Key_Tab: 9,
    Qt.Key.Key_Backtab: 9,
    Qt.Key.Key_Escape: 27,
    Qt.Key.Key_Backspace: 8,
    Qt.Key.Key_Home: 36,
    Qt.Key.Key_End: 35,
    Qt.Key.Key_Insert: 45,
    Qt.Key.Key_Delete: 46,
    Qt.Key.Key_Left: 37,
    Qt.Key.Key_Up: 38,
    Qt.Key.Key_Right: 39,
    Qt.Key.Key_Down: 40,
}


def held_names(bits: int, *, altgr: bool = False) -> str:
    """The modifiers held so far, as the field shows them while waiting for a key."""
    names: list[str] = []
    if altgr:
        names.append("AltGr")
    else:
        if bits & 2:
            names.append("Ctrl")
        if bits & 1:
            names.append("Alt")
    if bits & 4:
        names.append("Shift")
    if bits & 8:
        names.append("Win")
    return "+".join([*names, "…"]) if names else ""


def event_modifiers(modifiers: Qt.KeyboardModifier) -> int:
    """Windows hotkey bits: Alt 1, Ctrl 2, Shift 4, Win 8."""
    bits = 0
    for flag, bit in (
        (Qt.KeyboardModifier.AltModifier, 1),
        (Qt.KeyboardModifier.ControlModifier, 2),
        (Qt.KeyboardModifier.ShiftModifier, 4),
        (Qt.KeyboardModifier.MetaModifier, 8),
    ):
        if modifiers & flag:
            bits |= bit
    return bits


def virtual_key(event: QKeyEvent) -> int | None:
    """The Windows virtual-key code of a key the shortcut fields accept, or None."""
    native = event.nativeVirtualKey() if sys.platform == "win32" else 0
    if native:
        if 0x30 <= native <= 0x39 or 0x41 <= native <= 0x5A or 0x70 <= native <= 0x87:
            return native
        return native if native in KEY_NAMES else None
    key = event.key()
    if Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value or Qt.Key.Key_0.value <= key <= (
        Qt.Key.Key_9.value
    ):
        return int(key)
    if Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F24.value:
        return 0x70 + key - Qt.Key.Key_F1.value
    return QT_KEYS.get(Qt.Key(key))


class ShortcutField(QLineEdit):
    """Shows a shortcut. Click it, or press Enter or Space while it has focus, then press
    the new combination; Esc or leaving the field cancels. Backspace clears an optional
    shortcut."""

    capture_started = Signal()
    captured = Signal(str)
    capture_cancelled = Signal()
    rejected = Signal(str)

    def __init__(self, text: str, *, optional: bool = False) -> None:
        super().__init__(text)
        self.optional = optional
        self.capturing = False
        self._altgr_held = False
        self.before = text  # The shortcut shown before recording started.
        self.setReadOnly(True)
        self.setPlaceholderText("Off" if optional else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def start_capture(self) -> None:
        if self.capturing or not self.isEnabled():
            return
        self.capturing = True
        self.before = self.text()
        self.clear()
        self.setPlaceholderText("Press the new shortcut · Esc cancels")
        self.capture_started.emit()

    def _end(self) -> None:
        self.capturing = False
        self._altgr_held = False
        self.setPlaceholderText("Off" if self.optional else "")

    def cancel_capture(self) -> None:
        if not self.capturing:
            return
        self._end()
        self.setText(self.before)
        self.capture_cancelled.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.start_capture()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self.cancel_capture()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        bits = event_modifiers(event.modifiers())
        if not self.capturing:
            if not bits and event.key() in (
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
                Qt.Key.Key_Space,
                Qt.Key.Key_F2,
            ):
                self.start_capture()
                event.accept()
                return
            super().keyPressEvent(event)
            return
        event.accept()  # While recording, no key reaches the dialog (Esc would close it).
        key = Qt.Key(event.key())
        if key in MODIFIER_KEYS:
            if key == Qt.Key.Key_AltGr:
                self._altgr_held = True
            self.setText(held_names(bits | MODIFIER_KEYS[key], altgr=self._altgr_held))
            return
        if not bits and key == Qt.Key.Key_Escape:
            self.cancel_capture()
            return
        if not bits and key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._end()
            self.clear()
            self.captured.emit("")
            return
        code = virtual_key(event)
        if code is None:
            self.clear()
            self.rejected.emit("Choose a letter, number, Space, arrow or function key.")
            return
        if not bits:
            self.clear()
            self.rejected.emit("Include Ctrl, Alt, Shift or Win in the shortcut.")
            return
        text = format_hotkey(Hotkey(bits, code))
        self._end()
        self.setText(text)
        self.captured.emit(text)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if self.capturing:
            bits = event_modifiers(event.modifiers())
            key = Qt.Key(event.key())
            released = MODIFIER_KEYS.get(key, 0)
            if key == Qt.Key.Key_AltGr:
                self._altgr_held = False
                released |= 3
            self.setText(held_names(bits & ~released, altgr=self._altgr_held))
            event.accept()
            return
        super().keyReleaseEvent(event)
