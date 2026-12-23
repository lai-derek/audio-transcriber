"""Audio conversion, recovery persistence, and Windows insertion contracts."""

from __future__ import annotations

import array
import ctypes
import math
import sys
import wave
from types import SimpleNamespace

import pytest

from audio_transcriber.dictation import (
    MAX_SECONDS,
    DictationHistory,
    Hotkey,
    normalize_capture,
    parse_hotkey,
)
from audio_transcriber.insertion import FocusTarget
from audio_transcriber.windows_dictation import Input, WindowsInput


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ctrl+Alt+Space", Hotkey(3, 32)),
        ("Ctrl+Shift+F9", Hotkey(6, 120)),
        ("Win+Z", Hotkey(8, 90)),
        ("Alt+F24", Hotkey(1, 135)),
    ],
)
def test_shortcut_parsing(text, expected):
    assert parse_hotkey(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "Space", "Ctrl+Ctrl+Z", "Ctrl+F25", "Hyper+A", "Ctrl+é", "Ctrl+A, Ctrl+B", "Ctrl+Alt+"],
)
def test_shortcut_rejects_ambiguous_or_unmodified_input(text):
    with pytest.raises(ValueError):
        parse_hotkey(text)


@pytest.mark.parametrize(
    ("kind", "code", "amplitude", "rate", "channels"),
    [
        ("int16", "h", 8192, 16000, 1),
        ("int32", "i", 536870912, 48000, 2),
        ("float", "f", 0.25, 48000, 2),
        ("uint8", "B", 160, 8000, 1),
    ],
)
def test_capture_normalization_duration_channels_and_scale(
    tmp_path, kind, code, amplitude, rate, channels
):
    samples = array.array(code, [amplitude] * (rate * channels))
    if sys.byteorder != "little":
        samples.byteswap()
    source = tmp_path / "capture.pcm"
    source.write_bytes(samples.tobytes())
    result = normalize_capture(source, tmp_path / "recording.wav", rate, channels, kind)
    with wave.open(str(result), "rb") as audio:
        assert (
            audio.getnchannels(),
            audio.getsampwidth(),
            audio.getframerate(),
            audio.getnframes(),
        ) == (1, 2, 16000, 16000)
        values = array.array("h", audio.readframes(16000))
        if sys.byteorder != "little":
            values.byteswap()
        assert min(values) == max(values) == 8192


def test_capture_downmix_and_nonfinite_values(tmp_path):
    values = array.array("f", [math.nan, math.inf, -0.25, 0.25] * 2400)
    if sys.byteorder != "little":
        values.byteswap()
    source = tmp_path / "capture.pcm"
    source.write_bytes(values.tobytes())
    result = normalize_capture(source, tmp_path / "recording.wav", 48000, 2, "float")
    with wave.open(str(result), "rb") as audio:
        assert set(audio.readframes(audio.getnframes())) == {0}


@pytest.mark.parametrize(
    ("data", "message"), [(b"", "complete"), (b"a", "complete"), (b"00", "too short")]
)
def test_invalid_capture_remains_recoverable(tmp_path, data, message):
    source = tmp_path / "capture.pcm"
    source.write_bytes(data)
    with pytest.raises(ValueError, match=message):
        normalize_capture(source, tmp_path / "recording.wav", 16000, 1, "int16")
    assert source.read_bytes() == data
    assert not (tmp_path / "recording.wav").exists()


def test_capture_limit_checked_before_read(tmp_path):
    source = tmp_path / "capture.pcm"
    with source.open("wb") as target:
        target.truncate(MAX_SECONDS * 16000 * 2 + 2)
    with pytest.raises(ValueError, match="limit"):
        normalize_capture(source, tmp_path / "recording.wav", 16000, 1, "int16")


def test_capture_longer_than_two_minutes_can_be_normalized(tmp_path):
    source = tmp_path / "capture.pcm"
    frames = 121 * 16000 + 15
    sample = (1500).to_bytes(2, "little", signed=True)
    source.write_bytes(sample * frames)
    result = normalize_capture(source, tmp_path / "long.wav", 16000, 1, "int16", require_sound=True)
    with wave.open(str(result), "rb") as audio:
        assert audio.getnframes() == frames
        assert audio.readframes(frames) == sample * frames


def test_history_survives_restart_and_bad_neighbor_file(tmp_path):
    history = DictationHistory(tmp_path)
    history.save({"id": "first", "text": "Original", "raw": "Original", "created_at": "2026-10-01"})
    history.save(
        {"id": "second", "text": "Cleaned", "raw": "um Cleaned", "created_at": "2026-10-02"}
    )
    (history.root / "invalid.json").write_text("{", encoding="utf-8")
    loaded = DictationHistory(tmp_path).records()
    assert [r["id"] for r in loaded] == ["second", "first"]
    assert loaded[0]["raw"] == "um Cleaned"
    with pytest.raises(ValueError):
        history.save({"id": "../escape", "text": "bad"})


class InputAPI:
    def __init__(self):
        self.events = []
        self.count = None
        self.foreground = 123
        self.keys = set()

    def GetForegroundWindow(self):
        return self.foreground

    def GetAsyncKeyState(self, key):
        return 0x8000 if key in self.keys else 0

    def SendInput(self, count, batch, size):
        assert size == ctypes.sizeof(Input)
        self.events.extend((e.value.keyboard.scan, e.value.keyboard.flags) for e in batch)
        return count if self.count is None else self.count


@pytest.fixture
def native():
    value = WindowsInput.__new__(WindowsInput)
    value.api = InputAPI()
    target = FocusTarget(123, 456, "Test editor", True, identity="field1")
    value.current = lambda: target
    return SimpleNamespace(adapter=value, target=target, api=value.api)


def test_unicode_insertion_preserves_clipboard_without_paste(native):
    result = native.adapter.insert("Café 😀\nNext", native.target)
    assert result.inserted
    encoded = "Café 😀\rNext".encode("utf-16-le")
    expected = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
    assert native.api.events == [(unit, flag) for unit in expected for flag in (4, 6)]


@pytest.mark.parametrize(
    "target",
    [
        FocusTarget(123, 456, "Test", False),
        FocusTarget(123, 456, "Test", True, password=True),
        FocusTarget(123, 456, "Test", True, elevated=True),
    ],
)
def test_unsafe_insertion_targets_receive_no_input(native, target):
    assert not native.adapter.insert("Text", target).inserted
    assert not native.api.events


def test_same_window_different_field_is_rejected(native):
    native.adapter.current = lambda: FocusTarget(123, 456, "Test", True, identity="field2")
    result = native.adapter.insert("Text", native.target)
    assert not result.inserted and "Focus changed" in result.reason
    assert not native.api.events


def test_focus_race_modifier_and_cancellation_receive_no_input(native):
    native.api.foreground = 999
    assert not native.adapter.insert("Text", native.target).inserted
    native.api.foreground = 123
    native.api.keys.add(17)
    assert not native.adapter.insert("Text", native.target).inserted
    native.api.keys.clear()
    assert not native.adapter.insert("Text", native.target, lambda: False).inserted
    assert not native.api.events


def test_partial_windows_input_failure_keeps_recoverable_text(native):
    native.api.count = 1
    result = native.adapter.insert("Text", native.target)
    assert not result.inserted
    assert result.fallback_text == "Text"
    assert "review" in result.reason


def test_quiet_capture_does_not_reach_recognition(tmp_path):
    source = tmp_path / "capture.pcm"
    source.write_bytes(b"\x01\x00" * 16000)
    with pytest.raises(ValueError, match="too quiet"):
        normalize_capture(source, tmp_path / "recording.wav", 16000, 1, "int16", require_sound=True)
    assert not (tmp_path / "recording.wav").exists()
    assert source.is_file()


def test_intermediate_focus_change_stops_unicode_groups(native):
    original = native.api.SendInput

    def change_focus(count, batch, size):
        result = original(count, batch, size)
        native.api.foreground = 999
        return result

    native.api.SendInput = change_focus
    result = native.adapter.insert("Before 😀 after", native.target)
    assert not result.inserted
    assert "review" in result.reason
    assert len(native.api.events) == 14  # Only the seven BMP characters preceding the emoji.


# -- cleanup level by program ------------------------------------------------------------


def test_program_rules_match_case_insensitively_and_without_exe():
    from audio_transcriber.dictation import DEFAULT_APP_RULES, rule_level

    rules = list(DEFAULT_APP_RULES)
    assert rule_level(rules, ("winword.exe",), "off") == ("medium", "Word")
    assert rule_level(rules, ("WINWORD",), "off") == ("medium", "Word")
    assert rule_level(rules, ("SLACK.EXE",), "off") == ("medium", "Slack")
    assert rule_level(rules, ("ms-teams.exe",), "off") == ("medium", "Teams")
    assert rule_level(rules, ("teams.exe",), "off") == ("off", "no rule for teams.exe")
    assert rule_level(rules, ("code.exe",), "medium") == ("off", "VS Code")
    assert rule_level(rules, ("pwsh.exe",), "light") == ("off", "PowerShell")
    # A browser has no rule and keeps the normal dictation level.
    assert rule_level(rules, ("chrome.exe",), "medium") == ("medium", "no rule for chrome.exe")
    assert rule_level(rules, (), "light") == ("light", "dictation setting")
    # The window's program is checked first, then the focused field's (WebView2 hosts).
    assert rule_level(rules, ("olk.exe", "msedgewebview2.exe"), "off") == ("medium", "Outlook")
    assert rule_level(rules, ("ApplicationFrameHost.exe", "WhatsApp.exe"), "off") == (
        "medium",
        "WhatsApp",
    )


def test_program_rules_edits_and_saved_values():
    from audio_transcriber.dictation import DEFAULT_APP_RULES, parse_rules, rule_level

    assert parse_rules(None) == list(DEFAULT_APP_RULES)  # Nothing saved yet: defaults.
    assert parse_rules([]) == []  # All removed stays removed.
    saved = [
        {"program": "Notion.exe", "level": "heavy"},
        {"program": "", "level": "light"},
        {"program": "x.exe", "level": "extreme"},
        "junk",
        {"program": "winword.exe", "level": "light"},
    ]
    rules = parse_rules(saved)
    assert rules == [("Notion.exe", "heavy"), ("winword.exe", "light")]
    assert rule_level(rules, ("NOTION.EXE",), "off") == ("heavy", "Notion.exe")
    assert rule_level(rules, ("WINWORD.EXE",), "off") == ("light", "Word")
    assert rule_level(rules, ("OUTLOOK.EXE",), "medium")[0] == "medium"  # Rule removed.


def test_program_name_of_a_throwaway_process():
    import subprocess
    from pathlib import Path

    from audio_transcriber.windows_dictation import process_name

    if sys.platform != "win32":
        pytest.skip("Windows process names")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert process_name(child.pid).casefold() == Path(sys.executable).name.casefold()
    finally:
        child.kill()
        child.wait()
    assert process_name(child.pid) == ""  # Gone.
    assert process_name(0) == ""


# -- automatic deletion of old takes -------------------------------------------------------


def make_take(root, ident, session, created):
    from audio_transcriber.storage import atomic_json

    (root / "jobs" / ident).mkdir(parents=True)
    (root / "jobs" / ident / "recording.wav").write_bytes(b"RIFF")
    (root / "engine" / "lectures" / session).mkdir(parents=True)
    (root / "engine" / "lectures" / session / "raw-transcript.json").write_text("{}")
    atomic_json(
        root / "history" / f"{ident}.json",
        {"id": ident, "created_at": created.isoformat(), "text": "t", "session_id": session},
    )


@pytest.fixture
def takes(tmp_path, monkeypatch):
    import os
    from datetime import UTC, datetime, timedelta

    import audio_transcriber.dictation as dictation

    now = datetime(2027, 3, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(dictation, "_now", lambda: now)
    root = tmp_path / "dictation"
    make_take(root, "old", "s-old", now - timedelta(days=31))
    make_take(root, "new", "s-new", now - timedelta(days=29))
    make_take(root, "busy", "s-busy", now - timedelta(days=40))
    # A cancelled take never got a record; its age is its last change.
    orphan = root / "jobs" / "cancelled"
    orphan.mkdir()
    (orphan / "capture.pcm").write_bytes(b"pcm")
    stamp = (now - timedelta(days=45)).timestamp()
    for path in (orphan / "capture.pcm", orphan):
        os.utime(path, (stamp, stamp))
    (root / "engine" / "cache" / "cleanup").mkdir(parents=True)  # Compiled model: kept.
    return root


def test_old_takes_are_deleted_and_new_or_busy_ones_kept(takes):
    from audio_transcriber.dictation import remove_takes

    assert remove_takes(takes, 30, keep={"busy"}) == 2  # "old" and the orphan.
    assert sorted(p.stem for p in (takes / "history").glob("*.json")) == ["busy", "new"]
    assert sorted(p.name for p in (takes / "jobs").iterdir()) == ["busy", "new"]
    assert sorted(p.name for p in (takes / "engine" / "lectures").iterdir()) == [
        "s-busy",
        "s-new",
    ]
    assert (takes / "engine" / "cache" / "cleanup").is_dir()


def test_never_deletes_nothing_and_clear_now_deletes_all_but_busy(takes):
    from audio_transcriber.dictation import remove_takes

    assert remove_takes(takes, 0) == 0
    assert len(list((takes / "history").glob("*.json"))) == 3
    assert remove_takes(takes, None, keep={"busy"}) == 3
    assert [p.stem for p in (takes / "history").glob("*.json")] == ["busy"]
    assert [p.name for p in (takes / "engine" / "lectures").iterdir()] == ["s-busy"]
    assert (takes / "engine" / "cache" / "cleanup").is_dir()


def test_history_days_setting_defaults_to_thirty(tmp_path):
    from audio_transcriber.dictation import history_days
    from audio_transcriber.storage import atomic_json

    assert history_days(tmp_path) == 30  # No settings yet.
    atomic_json(tmp_path / "settings.json", {"hotkey": "Ctrl+Alt+Space"})
    assert history_days(tmp_path) == 30  # Saved before the setting existed.
    for days in (7, 90, 0):
        atomic_json(tmp_path / "settings.json", {"history_days": days})
        assert history_days(tmp_path) == days


@pytest.mark.parametrize(
    "invalid",
    [
        "{",
        "[]",
        '"settings"',
        '{"history_days": 5}',
        '{"history_days": false}',
        '{"history_days": "7"}',
    ],
)
def test_invalid_history_policy_suspends_automatic_deletion(tmp_path, invalid):
    from audio_transcriber.dictation import history_days

    (tmp_path / "settings.json").write_text(invalid, encoding="utf-8")
    assert history_days(tmp_path) == 0


def test_unreadable_history_policy_suspends_automatic_deletion(tmp_path):
    from audio_transcriber.dictation import history_days

    (tmp_path / "settings.json").mkdir()
    assert history_days(tmp_path) == 0


WINDOW_CHILD = """
import ctypes, sys
from ctypes import wintypes
user = ctypes.WinDLL("user32")
user.CreateWindowExW.restype = wintypes.HWND
user.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
    wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
# Hidden (no WS_VISIBLE): it never takes the foreground or any input.
handle = user.CreateWindowExW(0, "STATIC", "throwaway", 0, 0, 0, 10, 10, None, None, None, None)
print(int(handle or 0), flush=True)
sys.stdin.readline()
user.DestroyWindow.argtypes = [wintypes.HWND]
if not user.DestroyWindow(handle):
    sys.exit(1)
"""


def test_program_name_of_a_throwaway_window():
    import subprocess
    from pathlib import Path

    from audio_transcriber.windows_dictation import process_name, window_process_id

    if sys.platform != "win32":
        pytest.skip("Windows process names")
    with subprocess.Popen(  # noqa: S603 -- fixed script, this interpreter
        [sys.executable, "-c", WINDOW_CHILD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            handle = int(child.stdout.readline())
            assert handle
            assert (
                process_name(window_process_id(handle)).casefold()
                == Path(sys.executable).name.casefold()
            )
            child.stdin.close()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
    assert process_name(window_process_id(handle)) == ""
    assert process_name(window_process_id(0)) == ""
