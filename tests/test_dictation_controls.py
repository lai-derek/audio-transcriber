"""Shortcuts change by pressing them, safely, and the dictation indicator never takes focus
or shows the dictated words."""

from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QFocusEvent, QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from audio_transcriber import desktop_dictation  # noqa: E402
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.dictation import (  # noqa: E402
    DEFAULT_HOTKEY,
    DEFAULT_SPEECH_HOTKEY,
    Hotkey,
    check_hotkey,
    format_hotkey,
    parse_hotkey,
)

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")

CTRL, SHIFT, ALT = (
    Qt.KeyboardModifier.ControlModifier,
    Qt.KeyboardModifier.ShiftModifier,
    Qt.KeyboardModifier.AltModifier,
)


class FakeInput:
    """RegisterHotKey stand-in: records what is registered; `refuse` makes it fail."""

    def __init__(self) -> None:
        self.registered: dict[int, Hotkey] = {}
        self.refuse: set[Hotkey] = set()
        self.refuse_all = False

    def register(self, ident: int, hotkey: Hotkey) -> None:
        if self.refuse_all or hotkey in self.refuse:
            raise OSError("Shortcut is unavailable or already in use. Choose another shortcut.")
        self.registered[ident] = hotkey

    def unregister(self, ident: int) -> None:
        self.registered.pop(ident, None)

    def held(self, _key: int) -> bool:
        return False


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def native(monkeypatch):
    fake = FakeInput()
    monkeypatch.setattr(desktop_dictation, "WindowsInput", lambda: fake)
    return fake


@pytest.fixture
def dictation(app, tmp_path, native):
    (tmp_path / "models").mkdir()
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    window.model.addItem("Test fixture", "mock")
    window.model.setCurrentIndex(window.model.findData("mock"))
    select(window.cleanup_style, "off")
    window.background_enabled = False
    window.open_dictation()
    result = window.dictation_window
    result.model.setCurrentIndex(result.model.findData("mock"))
    yield result
    result.overlay.hide_now()
    result.close()
    window.close()


def saved(dictation) -> dict[str, object]:
    return json.loads(dictation.settings_path.read_text(encoding="utf-8"))


def press(field, key, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    QTest.keyClick(field, key, modifiers)


# -- shortcut text ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "normal"),
    [
        ("ctrl+alt+space", "Ctrl+Alt+Space"),
        ("Alt+Ctrl+k", "Ctrl+Alt+K"),
        ("Shift+Win+F9", "Shift+Win+F9"),
        ("Ctrl+Shift+Up", "Ctrl+Shift+Up"),
    ],
)
def test_shortcuts_are_shown_in_one_normal_form(text, normal):
    assert check_hotkey(text) == normal
    assert parse_hotkey(format_hotkey(parse_hotkey(text))) == parse_hotkey(text)


@pytest.mark.parametrize(
    ("text", "other", "reason"),
    [
        ("Ctrl+C", "", "Copy"),
        ("Alt+Tab", "", "switches windows"),
        ("Win+L", "", "belongs to Windows"),
        ("Shift+A", "", "ordinary typing"),
        ("Ctrl+Esc", "", "Esc"),
        ("Ctrl+F12", "", "F12"),
        ("K", "", "Include Ctrl"),
        ("Ctrl+Alt+Space", "ctrl+alt+space", "same"),
        ("", "", "can't be empty"),
    ],
)
def test_unusable_shortcuts_are_refused_with_a_reason(text, other, reason):
    with pytest.raises(ValueError, match=reason):
        check_hotkey(text, other)


def test_an_empty_speech_only_shortcut_means_off():
    assert check_hotkey("", DEFAULT_HOTKEY, optional=True) == ""


# -- capturing --------------------------------------------------------------------


def test_pressing_a_new_shortcut_while_enabled_pauses_and_applies_it(app, dictation, native):
    dictation.enable.setChecked(True)
    assert set(native.registered) == {0x4E53, 0x4E54}
    field = dictation.hotkey_text
    assert field.isEnabled() and dictation.mode.isEnabled()  # Editable while enabled.
    QTest.mouseClick(field, Qt.MouseButton.LeftButton)
    assert field.capturing and not native.registered  # The old shortcut cannot fire.
    QTest.keyPress(field, Qt.Key.Key_Control, CTRL)
    assert field.text() == "Ctrl+…"  # Held modifiers show while waiting for the key.
    press(field, Qt.Key.Key_K, CTRL | SHIFT)
    assert not field.capturing and field.text() == "Ctrl+Shift+K"
    assert native.registered[0x4E53] == Hotkey(6, ord("K"))
    assert native.registered[0x4E54] == parse_hotkey(DEFAULT_SPEECH_HOTKEY)
    assert saved(dictation)["hotkey"] == "Ctrl+Shift+K"
    assert "Ctrl+Shift+K" in dictation.status.text()


@pytest.mark.parametrize("how", ["escape", "focus", "close"])
def test_cancelling_restores_the_old_shortcut(app, dictation, native, how):
    dictation.show()
    dictation.enable.setChecked(True)
    before = dict(native.registered)
    field = dictation.speech_key
    field.setFocus()
    press(field, Qt.Key.Key_Return)  # Keyboard only: Enter starts recording a shortcut.
    assert field.capturing and not native.registered
    if how == "escape":
        press(field, Qt.Key.Key_Escape)
        assert dictation.isVisible()  # Esc cancelled the capture, not the window.
    elif how == "focus":
        # Offscreen windows are never active, so focus moving away is sent directly.
        QApplication.sendEvent(
            field, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason)
        )
    else:
        dictation.hide()
    assert not field.capturing
    assert field.text() == DEFAULT_SPEECH_HOTKEY
    assert native.registered == before


def test_a_duplicate_or_reserved_shortcut_changes_nothing(app, dictation, native):
    dictation.enable.setChecked(True)
    dictation._save_settings()
    before = saved(dictation)
    field = dictation.speech_key
    field.start_capture()
    press(field, Qt.Key.Key_Space, CTRL | ALT)  # The dictation shortcut itself.
    assert field.text() == DEFAULT_SPEECH_HOTKEY
    assert "same" in dictation.status.text()
    field.start_capture()
    press(field, Qt.Key.Key_C, CTRL)
    assert field.text() == DEFAULT_SPEECH_HOTKEY and "Copy" in dictation.status.text()
    assert saved(dictation) == before
    assert set(native.registered) == {0x4E53, 0x4E54}


def test_a_shortcut_windows_refuses_rolls_back_both(app, dictation, native):
    dictation.enable.setChecked(True)
    dictation._save_settings()
    before = saved(dictation)
    native.refuse.add(Hotkey(3, ord("J")))
    field = dictation.hotkey_text
    field.start_capture()
    press(field, Qt.Key.Key_J, CTRL | ALT)
    assert field.text() == DEFAULT_HOTKEY
    assert native.registered[0x4E53] == parse_hotkey(DEFAULT_HOTKEY)
    assert native.registered[0x4E54] == parse_hotkey(DEFAULT_SPEECH_HOTKEY)
    assert saved(dictation) == before
    assert dictation.enable.isChecked()
    assert "previous shortcuts are still in use" in dictation.status.text()


def test_when_even_the_old_shortcut_fails_the_window_says_shortcuts_are_off(app, dictation, native):
    dictation.enable.setChecked(True)
    field = dictation.hotkey_text
    field.start_capture()
    native.refuse_all = True
    press(field, Qt.Key.Key_J, CTRL | ALT)
    assert not native.registered
    assert not dictation.enable.isChecked()
    assert "Global shortcuts are now off" in dictation.status.text()
    assert field.text() == DEFAULT_HOTKEY


def test_speech_only_can_be_turned_off_but_dictation_cannot(app, dictation, native):
    dictation.enable.setChecked(True)
    dictation.speech_key.start_capture()
    press(dictation.speech_key, Qt.Key.Key_Backspace)
    assert dictation.speech_key.text() == "" and 0x4E54 not in native.registered
    assert saved(dictation)["speech_hotkey"] == ""
    dictation.hotkey_text.start_capture()
    press(dictation.hotkey_text, Qt.Key.Key_Backspace)
    assert dictation.hotkey_text.text() == DEFAULT_HOTKEY
    assert "can't be empty" in dictation.status.text()
    dictation.reset_shortcut_defaults()
    assert dictation.speech_key.text() == DEFAULT_SPEECH_HOTKEY
    assert set(native.registered) == {0x4E53, 0x4E54}


def test_shortcuts_are_locked_during_a_take_and_survive_a_restart(app, dictation, native):
    dictation.hotkey_text.start_capture()
    press(dictation.hotkey_text, Qt.Key.Key_F9, CTRL | SHIFT)
    dictation.mode.setCurrentText("Hold to talk")
    dictation._state("recording")
    assert not dictation.hotkey_text.isEnabled() and not dictation.mode.isEnabled()
    dictation.hotkey_text.start_capture()
    assert not dictation.hotkey_text.capturing
    dictation._idle("Recording cancelled.")
    restored = desktop_dictation.DictationWindow(dictation.owner)
    try:
        assert restored.hotkey_text.text() == "Ctrl+Shift+F9"
        assert restored.mode.currentText() == "Hold to talk"
    finally:
        restored.overlay.hide_now()
        restored.close()


# -- indicator --------------------------------------------------------------------


def test_the_indicator_follows_a_take_without_taking_focus(app, dictation):
    overlay = dictation.overlay
    flags = overlay.windowFlags()
    for flag in (
        Qt.WindowType.WindowDoesNotAcceptFocus,
        Qt.WindowType.WindowTransparentForInput,
        Qt.WindowType.WindowStaysOnTopHint,
        Qt.WindowType.Tool,
    ):
        assert flags & flag
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert overlay.focusPolicy() == Qt.FocusPolicy.NoFocus
    dictation.owner.show()
    dictation.owner.activateWindow()
    focus = QApplication.focusWidget()
    dictation._state("preparing")
    assert overlay.isVisible() and overlay.state == "starting"
    dictation.started = time.monotonic() - 65
    dictation._state("recording")
    assert overlay.caption().startswith("Recording  1:0")
    overlay.set_level(70)
    assert overlay.level == 70
    overlay.set_level(10)  # Within a tenth of a second: no repaint.
    assert overlay.level == 70
    dictation._state("processing")
    assert overlay.state == "transcribing"
    assert QApplication.focusWidget() is focus
    area = QGuiApplication.screenAt(overlay.geometry().center()) or app.primaryScreen()
    assert area.availableGeometry().contains(overlay.geometry())

    dictation.text.setPlainText("private dictated words")
    dictation.outcome = "inserted"
    dictation._idle("Text saved and input sent to the target field.")
    assert overlay.state == "inserted" and "private" not in overlay.caption()


def test_a_finished_takes_timer_never_hides_the_next_take(app, dictation):
    overlay = dictation.overlay
    overlay.show_state("inserted", linger_ms=20)
    dictation._state("preparing")
    deadline = time.monotonic() + 0.2
    while time.monotonic() < deadline:
        app.processEvents()
    assert overlay.isVisible() and overlay.state == "starting"
    dictation._idle("Recording cancelled.")
    assert not overlay.isVisible()


def test_a_skipped_insertion_says_where_the_text_is(app, dictation):
    from types import SimpleNamespace

    dictation._state("inserting")
    dictation._inserted(SimpleNamespace(inserted=False, reason="The target window changed."))
    assert dictation.overlay.state == "skipped"
    assert "Recovered text" in dictation.overlay.caption()


def test_the_indicator_can_be_hidden_and_stays_hidden(app, dictation):
    dictation.show()
    dictation.indicator.setChecked(False)
    dictation._state("preparing")
    assert not dictation.overlay.isVisible()
    assert saved(dictation)["indicator"] == "off"
    restored = desktop_dictation.DictationWindow(dictation.owner)
    try:
        assert not restored.indicator.isChecked() and not restored.overlay.allowed
    finally:
        restored.close()
