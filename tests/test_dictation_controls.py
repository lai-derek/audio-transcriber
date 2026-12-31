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

from audio_transcriber import desktop_dictation, desktop_ui  # noqa: E402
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
        if any(other != ident and bound == hotkey for other, bound in self.registered.items()):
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
        ("Ctrl+Shift+F10", "Ctrl+Shift+F10"),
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
    dictation.cancelled = True
    dictation._idle("Recording cancelled.")
    assert overlay.state == "cancelled"


def test_a_skipped_insertion_says_where_the_text_is(app, dictation):
    from types import SimpleNamespace

    dictation._state("inserting")
    dictation._inserted(SimpleNamespace(inserted=False, reason="The target window changed."))
    assert dictation.overlay.state == "skipped"
    assert "Dictations" in dictation.overlay.caption()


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


# -- audit reproductions (items 6-10) ---------------------------------------------


def test_esc_is_registered_only_while_starting_or_recording(app, dictation, native):
    dictation._state("preparing")
    assert 0x4E55 in native.registered
    dictation._state("recording")
    assert 0x4E55 in native.registered
    for stage in ("converting", "processing", "inserting", "idle"):
        dictation._state("recording")
        assert 0x4E55 in native.registered
        dictation._state(stage)
        assert 0x4E55 not in native.registered, f"Esc stayed registered in {stage}"


def test_cancel_after_recording_still_saves_cleaned_text_to_history(app, dictation):
    from PySide6.QtCore import QProcess

    from audio_transcriber.models import InferenceProvenance, Segment, Transcript

    session_id = "cancel-cleaned-session"
    session_dir = dictation.store.lectures / session_id
    session_dir.mkdir(parents=True)
    prov = InferenceProvenance(
        engine="mock",
        model="mock",
        requested_device="CPU",
        actual_device="CPU",
    )
    dictation.store.save_transcript(
        session_id,
        "raw",
        Transcript(segments=(Segment(0.0, 1.0, "um raw words"),), provenance=prov),
    )
    formatted_payload = {
        "schema_version": 1,
        "created_at": "2026-12-20T18:00:00+00:00",
        "provenance": prov.__dict__,
        "segments": [{"start": 0.0, "end": 1.0, "text": "Cleaned words."}],
    }
    (session_dir / "formatted-transcript.json").write_text(
        json.dumps(formatted_payload),
        encoding="utf-8",
    )
    dictation.ident = "cancel-cleaned-take"
    dictation.created_at = "2026-12-20T18:00:00+00:00"
    dictation.job = dictation.root / "jobs" / dictation.ident
    dictation.job.mkdir(parents=True, exist_ok=True)
    dictation.take_level, dictation.take_reason = "medium", "Word"
    dictation._state("processing")
    dictation.cancelled = True
    dictation._finished(0, QProcess.ExitStatus.NormalExit, session_id=session_id)
    records = dictation.history.records()
    assert len(records) == 1
    assert records[0]["status"] == "cancelled"
    assert records[0]["raw"] == "um raw words"
    assert records[0]["text"] == "Cleaned words."


def test_damaged_settings_load_and_the_first_change_saves_them(app, dictation, native):
    dictation.root.mkdir(parents=True, exist_ok=True)
    original = json.dumps(
        {
            "hotkey": None,
            "speech_hotkey": "Ctrl+Shift+F9",
            "microphone": "not-hex",
            "indicator": "off",
            "app_rules": [{"program": "Notion.exe", "level": "heavy"}],
            "mode": "Hold to talk",
        }
    )
    dictation.settings_path.write_text(original, encoding="utf-8")
    notices: list[str] = []
    broken = desktop_dictation.DictationWindow(dictation.owner)
    broken.feedback.connect(notices.append)
    try:
        assert broken._settings_corrupt
        # Valid fields after the bad microphone entry still loaded.
        assert broken.speech_key.text() == "Ctrl+Shift+F9"
        assert broken.mode.currentText() == "Hold to talk"
        assert not broken.indicator.isChecked()
        assert broken.app_rules == [("Notion.exe", "heavy")]
        # Null hotkey must never display "None".
        assert broken.hotkey_text.text() == DEFAULT_HOTKEY
        # Backup created once with original contents.
        backups = list(dictation.root.glob("settings.damaged-*.json"))
        assert len(backups) == 1
        assert backups[0].read_text(encoding="utf-8") == original
        # Enabling shortcuts (as tray start does) does not overwrite the damaged file.
        broken.enable.setChecked(True)
        assert dictation.settings_path.read_text(encoding="utf-8") == original
        # Problem survives status updates and is emitted for tray mode.
        assert notices and any("damaged" in n.lower() for n in notices)
        broken._idle("Ready.")
        assert "damaged" in broken.status.text().lower()
        # Starting a take is not a change of settings: the damaged file stays.
        broken.start_recording(insert=False)
        assert dictation.settings_path.read_text(encoding="utf-8") == original
        broken.cancel()
        # The student's first explicit change saves every current setting, since the
        # original is backed up, and the damaged-file notice clears.
        broken.keep_days.setCurrentIndex(broken.keep_days.findData(7))
        written = saved(broken)
        assert written["history_days"] == 7
        assert written["mode"] == "Hold to talk"
        assert written["speech_hotkey"] == "Ctrl+Shift+F9"
        assert written["indicator"] == "off"
        assert written["app_rules"] == [{"program": "Notion.exe", "level": "heavy"}]
        assert not broken._settings_corrupt
        assert "Settings file is damaged" not in broken.status.text()
        assert backups[0].read_text(encoding="utf-8") == original
        # Later changes keep saving.
        broken.reset_shortcut_defaults()
        assert saved(broken)["speech_hotkey"] == DEFAULT_SPEECH_HOTKEY
        broken.app_rules = [("Notion.exe", "light")]
        broken._rules_saved()
        assert saved(broken)["app_rules"] == [{"program": "Notion.exe", "level": "light"}]
        # Still only one backup file.
        assert len(list(dictation.root.glob("settings.damaged-*.json"))) == 1
    finally:
        broken.overlay.hide_now()
        broken.close()


def test_a_tray_start_never_writes_over_damaged_settings(app, tmp_path, native, monkeypatch):
    (tmp_path / "models").mkdir()
    root = tmp_path / "library" / "dictation"
    root.mkdir(parents=True)
    original = '{"hotkey": 5, "mode": "Hold to talk"'  # Cut short: not JSON.
    (root / "settings.json").write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        desktop_ui.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True)
    )
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    window.background_enabled = False
    try:
        window.set_tray_dictation(True)  # As a tray start at sign-in does.
        dictation = window.dictation_window
        assert dictation is not None and dictation.enable.isChecked()
        assert dictation._settings_corrupt
        assert (root / "settings.json").read_text(encoding="utf-8") == original
        assert len(list(root.glob("settings.damaged-*.json"))) == 1
    finally:
        window.set_tray_dictation(False)
        if window.dictation_window is not None:
            window.dictation_window.overlay.hide_now()
            window.dictation_window.close()
        window.close()


def test_a_shortcut_change_after_a_damaged_load_is_saved(app, dictation, native):
    dictation.root.mkdir(parents=True, exist_ok=True)
    original = json.dumps({"hotkey": 5, "speech_hotkey": "Ctrl+Shift+F9"})
    dictation.settings_path.write_text(original, encoding="utf-8")
    broken = desktop_dictation.DictationWindow(dictation.owner)
    try:
        assert broken._settings_corrupt
        broken._use_shortcuts(
            broken.hotkey_text.text(), broken.speech_key.text(), "Ctrl+Alt+F8", "Ctrl+Alt+F7"
        )
        written = saved(broken)
        assert (written["hotkey"], written["speech_hotkey"]) == ("Ctrl+Alt+F8", "Ctrl+Alt+F7")
        [backup] = dictation.root.glob("settings.damaged-*.json")
        assert backup.read_text(encoding="utf-8") == original
    finally:
        broken.overlay.hide_now()
        broken.close()


def test_a_change_is_not_saved_over_damaged_settings_without_a_backup(
    app, dictation, native, monkeypatch
):
    dictation.root.mkdir(parents=True, exist_ok=True)
    original = json.dumps({"hotkey": 5})
    dictation.settings_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        desktop_dictation.DictationWindow, "_backup_damaged_settings", lambda self: ""
    )
    broken = desktop_dictation.DictationWindow(dictation.owner)
    try:
        broken.keep_days.setCurrentIndex(broken.keep_days.findData(7))
        assert dictation.settings_path.read_text(encoding="utf-8") == original
        assert "could not be backed up" in broken.status.text()
    finally:
        broken.overlay.hide_now()
        broken.close()


def test_saved_invalid_shortcuts_fall_back_and_are_not_registered(app, dictation, native):
    dictation.root.mkdir(parents=True, exist_ok=True)
    raw = json.dumps({"hotkey": "Ctrl+C", "speech_hotkey": "Shift+A"})
    dictation.settings_path.write_text(raw, encoding="utf-8")
    broken = desktop_dictation.DictationWindow(dictation.owner)
    try:
        assert broken.hotkey_text.text() == DEFAULT_HOTKEY
        assert broken.speech_key.text() == DEFAULT_SPEECH_HOTKEY
        assert "Ctrl+C" in broken.status.text() or "Copy" in broken.status.text()
        broken.enable.setChecked(True)
        assert native.registered.get(0x4E53) == parse_hotkey(DEFAULT_HOTKEY)
        assert native.registered.get(0x4E54) == parse_hotkey(DEFAULT_SPEECH_HOTKEY)
        # Even if tampered in memory, enabling must refuse to register Ctrl+C.
        broken.enable.setChecked(False)
        broken.hotkey_text.setText("Ctrl+C")
        broken.enable.setChecked(True)
        assert not native.registered
        assert not broken.enable.isChecked()
    finally:
        broken.overlay.hide_now()
        broken.close()


@pytest.mark.parametrize(
    "text",
    [
        "Shift+Left",
        "Shift+Right",
        "Shift+Up",
        "Shift+Down",
        "Shift+Home",
        "Shift+End",
        "Shift+Enter",
        "Shift+Tab",
        "Shift+Backspace",
        "Shift+Delete",
        "Shift+Insert",
        "Ctrl+Left",
        "Ctrl+Right",
        "Ctrl+Up",
        "Ctrl+Down",
        "Ctrl+Home",
        "Ctrl+End",
        "Ctrl+Enter",
        "Ctrl+Tab",
        "Ctrl+Backspace",
        "Ctrl+Delete",
        "Ctrl+Insert",
        "Ctrl+Shift+Left",
        "Ctrl+Shift+Right",
        "Ctrl+Shift+Up",
        "Ctrl+Shift+Down",
        "Alt+Space",
        "Alt+Tab",
        "Win+Left",
        "Win+Right",
        "Win+Up",
        "Win+Down",
    ],
)
def test_typing_and_window_shortcuts_are_refused(text):
    with pytest.raises(ValueError):
        check_hotkey(text)


def test_ctrl_alt_letter_refused_when_layout_produces_character(monkeypatch):
    from audio_transcriber import dictation as dictation_mod

    assert isinstance(dictation_mod.altgr_character(ord("Q")), str)
    monkeypatch.setattr(
        dictation_mod, "altgr_character", lambda key: "@" if key == ord("Q") else ""
    )
    with pytest.raises(ValueError, match="AltGr|types|@"):
        check_hotkey("Ctrl+Alt+Q")
    assert check_hotkey("Ctrl+Alt+J") == "Ctrl+Alt+J"


def test_altgr_shows_as_altgr_while_held(app, dictation):
    field = dictation.hotkey_text
    field.start_capture()
    QTest.keyPress(field, Qt.Key.Key_AltGr)
    assert field.text() == "AltGr+…"
    QTest.keyRelease(field, Qt.Key.Key_AltGr)
    assert field.text() == ""


def test_reset_succeeds_when_speech_shortcut_holds_default_dictation(app, dictation, native):
    dictation.hotkey_text.setText("Ctrl+Alt+Shift+K")
    dictation.speech_key.setText(DEFAULT_HOTKEY)
    dictation.enable.setChecked(True)
    assert native.registered[0x4E53] == parse_hotkey("Ctrl+Alt+Shift+K")
    assert native.registered[0x4E54] == parse_hotkey(DEFAULT_HOTKEY)
    dictation.reset_shortcut_defaults()
    assert dictation.hotkey_text.text() == DEFAULT_HOTKEY
    assert dictation.speech_key.text() == DEFAULT_SPEECH_HOTKEY
    assert native.registered[0x4E53] == parse_hotkey(DEFAULT_HOTKEY)
    assert native.registered[0x4E54] == parse_hotkey(DEFAULT_SPEECH_HOTKEY)


def test_enable_global_shortcuts_locked_during_take(app, dictation):
    assert dictation.enable.isEnabled()
    dictation._state("recording")
    assert not dictation.enable.isEnabled()
    dictation._idle("Done.")
    assert dictation.enable.isEnabled()


def test_inserted_after_cancel_race_reports_inserted(app, dictation):
    from types import SimpleNamespace

    dictation._state("inserting")
    dictation.cancelled = True
    dictation._inserted(SimpleNamespace(inserted=True, reason=""))
    assert dictation.overlay.state == "inserted"
    assert "input sent" in dictation.status.text()


def test_saved_shortcuts_without_tray_and_explicit_disable(app, tmp_path, native):
    root = tmp_path / "restart"
    first = LectureWindow(root)
    first.open_dictation()
    d = first.dictation_window
    d.enable.setChecked(True)
    d.copy_key.start_capture()
    press(d.copy_key, Qt.Key.Key_F8, CTRL | SHIFT)
    assert native.registered[0x4E56] == parse_hotkey("Ctrl+Shift+F8")
    d.copy_key.start_capture()
    press(d.copy_key, Qt.Key.Key_Space, CTRL | ALT)
    assert d.copy_key.text() == "Ctrl+Shift+F8"
    first.close()
    assert not native.registered
    second = LectureWindow(root)
    second.open_desktop()
    d = second.dictation_window
    assert d.enable.isChecked() and not d.isVisible()
    assert len(native.registered) == 3
    assert DEFAULT_HOTKEY in second.shortcut_label.text()
    d.enable.setChecked(False)
    assert not native.registered
    second.close()
    third = LectureWindow(root)
    third.open_desktop()
    assert not native.registered
    third.close()


def test_dictation_library_search_copy_delete_and_return(app, dictation, monkeypatch):
    import shutil

    from PySide6.QtWidgets import QMessageBox

    from audio_transcriber.desktop_cues import SOUNDS

    d = dictation
    w = d.owner
    w.show()
    d.close()
    for i, text in enumerate(["First text", "Second text"]):
        d.history.save(
            {
                "id": str(i),
                "text": text,
                "raw": f"unprocessed {i}",
                "created_at": f"2026-12-1{i}T10:00:00+00:00",
            }
        )
        folder = d.root / "jobs" / str(i)
        folder.mkdir(parents=True)
        shutil.copyfile(SOUNDS / "beep-start.wav", folder / "recording.wav")
    d._refresh_history()
    assert w.library_tabs.currentIndex() == 0
    w.library_tabs.setCurrentIndex(1)
    assert d.takes.isVisible() and not d.isVisible()
    assert d.text.toPlainText() == "Second text"
    assert d.takes.player.source == d.root / "jobs" / "1" / "recording.wav"
    d.takes.search.setText("unprocessed 0")
    assert d.text.toPlainText() == "First text"
    d.raw.setChecked(True)
    assert d.text.toPlainText() == "unprocessed 0"
    copied = []

    class Clipboard:
        def setText(self, text):
            copied.append(text)

    monkeypatch.setattr(QApplication, "clipboard", lambda: Clipboard())
    d.copy.click()
    d.copy_last()
    assert copied == ["unprocessed 0", "Second text"]
    d.takes.search.setText("no results")
    assert not d.copy.isEnabled() and not d.takes.delete.isEnabled()
    d.takes.search.clear()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    assert d.takes.delete.isEnabled() and d.results.currentRow() == 0
    d.takes.delete.click()
    if not d.takes.delete.isEnabled():
        QTest.qWait(350)
    assert d.takes.message.text() == "Dictation deleted."
    assert [r["id"] for r in d.history.records()] == ["0"]
    assert (d.root / "jobs" / "0" / "recording.wav").is_file()
    w.library_tabs.setCurrentIndex(0)
    assert w.split.isVisible() and d.takes.player.source is None


def test_sound_choices_and_cues_are_persistent(dictation, monkeypatch):
    import wave

    from audio_transcriber.desktop_cues import SOUNDS, RecordingCues

    cues = dictation.cues
    assert cues.settings() == {
        "theme": "beep",
        "volume": 70,
        "recording": True,
        "stop": True,
        "failure": True,
    }
    for theme in ("beep", "switch", "chimes"):
        for event in ("start", "stop", "failure"):
            with wave.open(str(SOUNDS / f"{theme}-{event}.wav")) as w:
                assert 0 < w.getnframes() < 2 * w.getframerate()
    cues.theme.setCurrentIndex(2)
    cues.recording.setChecked(False)
    cues.volume.setValue(35)
    restored = RecordingCues()
    assert restored.restore(saved(dictation)["sounds"])
    assert restored.settings() == cues.settings()
    restored.play("start")
    assert not restored.effects["start"].isPlaying()
    events = []
    monkeypatch.setattr(cues, "play", events.append)
    dictation.model.setCurrentIndex(-1)
    dictation.start_recording(True)
    assert dictation.overlay.state == "no_model" and events == ["failure"]


def test_old_sound_preferences_and_independent_stop(dictation):
    cues = dictation.cues
    assert cues.restore({"recording": False})
    assert not cues.recording.isChecked() and not cues.ending.isChecked()
    cues.ending.setChecked(True)
    assert not cues.begin()
    assert saved(dictation)["sounds"]["stop"] is True
    assert saved(dictation)["sounds"]["recording"] is False
    assert cues.restore({"recording": True, "stop": False})
    assert cues.recording.isChecked() and not cues.ending.isChecked()


def test_only_stopped_matching_microphone_is_reused(dictation, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtMultimedia import QtAudio

    class Source:
        def __init__(self, device, fmt, owner):
            self.running = False
            self.released = False
            self.stream = QBuffer(owner)
            self.stream.open(QIODevice.OpenModeFlag.ReadOnly)

        def setBufferSize(self, size):
            pass

        def start(self):
            assert not self.running
            self.running = True
            return self.stream

        def error(self):
            return QtAudio.Error.NoError

        def state(self):
            return QtAudio.State.ActiveState if self.running else QtAudio.State.StoppedState

        def stop(self):
            self.running = False

        def deleteLater(self):
            self.released = True

    def device(name):
        return SimpleNamespace(id=lambda: QByteArray(name), isFormatSupported=lambda fmt: True)

    devices = [device(b"one"), device(b"two")]
    monkeypatch.setattr(
        desktop_dictation, "QMediaDevices", SimpleNamespace(audioInputs=lambda: devices)
    )
    monkeypatch.setattr(desktop_dictation, "QAudioSource", Source)
    mic = dictation.mic
    mic.start(b"one", tmp_path / "first", lambda: None)
    first = mic.source
    mic.stop()
    assert mic.stream is None and mic.source is None and not first.running
    mic.start(b"one", tmp_path / "second", lambda: None)
    assert mic.source is first and first.running
    mic.stop()
    mic.start(b"two", tmp_path / "third", lambda: None)
    assert first.released and mic.source is not first
    second = mic.source
    mic.failure = "device lost"
    mic.stop()
    assert second.released and mic.standby is None


def test_dictation_view_matches_lecture_controls(app, dictation, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog

    d = dictation
    w = d.owner
    w.show()
    d.hide()
    d.history.save(
        {"id": "sample", "text": "one two one", "raw": "raw words", "created_at": "2026-12-30"}
    )
    d._refresh_history()
    w.library_tabs.setCurrentIndex(1)
    view = d.takes
    app.processEvents()
    assert w.library_toggle_button.isVisible() and view.sidebar.isVisible()
    w.library_toggle_button.click()
    assert view.sidebar.isHidden() and not w.library_action.isChecked()
    w.library_action.trigger()
    assert view.sidebar.isVisible()
    smaller, reset, larger = view.zoom_buttons
    larger.click()
    assert reset.text() == w.zoom_reset_button.text() != "100%"
    assert d.text.styleSheet() == w.transcript.styleSheet()
    reset.click()
    assert reset.text() == "100%"
    view.find_field.setText("one")
    w.find_text()
    assert d.text.textCursor().selectionStart() == 0
    w.find_text()
    assert d.text.textCursor().selectionStart() == 8
    w.popout_action.trigger()
    app.processEvents()
    assert view.popout and view.pane.window() is view.popout
    assert d.text.textCursor().selectionStart() == 8
    d.raw.click()
    output = tmp_path / "take.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    view.export.click()
    assert output.read_text() == "raw words"
    view.popout.close()
    app.processEvents()
    assert view.popout is None and view.pane.isVisible()
    view.pop.click()
    w.library_tabs.setCurrentIndex(0)
    assert view.popout is None and w.split.isVisible()
    assert w.library_panel.isVisible()
