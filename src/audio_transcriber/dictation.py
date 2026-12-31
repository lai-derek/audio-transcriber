"""Audio normalization and durable, bounded dictation results."""

from __future__ import annotations

import array
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import wave
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from .storage import SAFE_ID, atomic_json, safe_child

MAX_SECONDS = 600
DICTATION_RATE = 16000


@dataclass(frozen=True)
class Hotkey:
    modifiers: int
    key: int


def parse_hotkey(text: str) -> Hotkey:
    parts = [p.strip().upper() for p in text.split("+")]
    modifiers = 0
    for part in parts[:-1]:
        value = {"CTRL": 2, "ALT": 1, "SHIFT": 4, "WIN": 8, "META": 8}.get(part)
        if value is None or modifiers & value:
            raise ValueError("Use one shortcut such as Ctrl+Alt+Space or Ctrl+Shift+F9.")
        modifiers |= value
    key = parts[-1]
    keys = {
        "SPACE": 32,
        "RETURN": 13,
        "ENTER": 13,
        "TAB": 9,
        "ESC": 27,
        "ESCAPE": 27,
        "BACKSPACE": 8,
        "HOME": 36,
        "END": 35,
        "INSERT": 45,
        "DELETE": 46,
        "LEFT": 37,
        "UP": 38,
        "RIGHT": 39,
        "DOWN": 40,
    }
    if re.fullmatch(r"F(?:[1-9]|1[0-9]|2[0-4])", key):
        code = 111 + int(key[1:])
    elif len(key) == 1 and key.isascii() and key.isalnum():
        code = ord(key)
    elif key in keys:
        code = keys[key]
    else:
        raise ValueError("Choose a letter, number, Space, or function key.")
    if not modifiers:
        raise ValueError("Include Ctrl, Alt, Shift, or Win in the shortcut.")
    return Hotkey(modifiers, code)


DEFAULT_HOTKEY = "Ctrl+Alt+Space"
DEFAULT_SPEECH_HOTKEY = "Ctrl+Alt+Shift+Space"
KEY_NAMES = {
    32: "Space",
    13: "Enter",
    9: "Tab",
    27: "Esc",
    8: "Backspace",
    36: "Home",
    35: "End",
    45: "Insert",
    46: "Delete",
    37: "Left",
    38: "Up",
    39: "Right",
    40: "Down",
}
ARROWS = frozenset({37, 38, 39, 40})
NAVIGATION_KEYS = frozenset({37, 38, 39, 40, 36, 35, 13, 9, 8, 45, 46})
# (modifiers, key) pairs Windows or everyday typing already uses; Ctrl=2, Alt=1,
# Shift=4, Win=8. RegisterHotKey refuses many of these anyway; the reason is clearer.
RESERVED = {
    (1, 9): "Alt+Tab switches windows.",
    (1, 32): "Alt+Space opens the window menu.",
    (5, 9): "Alt+Shift+Tab switches windows.",
    (1, 115): "Alt+F4 closes windows.",
    (1, 27): "Alt+Esc switches windows.",
    (2, 27): "Ctrl+Esc opens Start.",
    (6, 27): "Ctrl+Shift+Esc opens Task Manager.",
    (3, 46): "Ctrl+Alt+Delete belongs to Windows.",
    **{(8, ord(key)): f"Win+{key} belongs to Windows." for key in "ADEILMRSVX"},
    **{(8, key): f"Win+{KEY_NAMES[key]} snaps windows." for key in sorted(ARROWS)},
    (8, 9): "Win+Tab belongs to Windows.",
    (8, 32): "Win+Space switches keyboard layouts.",
    **{
        (2, ord(key)): f"Ctrl+{key} is used for {use} in most apps."
        for key, use in (
            ("A", "Select all"),
            ("C", "Copy"),
            ("V", "Paste"),
            ("X", "Cut"),
            ("Z", "Undo"),
            ("Y", "Redo"),
        )
    },
}


def altgr_character(key: int) -> str:
    """The character typed by Ctrl+Alt (AltGr) with `key` on the active keyboard layout."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    user: Any = ctypes.WinDLL("user32", use_last_error=True)
    user.GetKeyboardLayout.argtypes = [wintypes.DWORD]
    user.GetKeyboardLayout.restype = wintypes.HKL
    user.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.HKL]
    user.MapVirtualKeyExW.restype = wintypes.UINT
    user.ToUnicodeEx.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_ubyte),
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.HKL,
    ]
    user.ToUnicodeEx.restype = ctypes.c_int
    layout = user.GetKeyboardLayout(0)
    scan = user.MapVirtualKeyExW(key, 0, layout)
    state = (ctypes.c_ubyte * 256)()
    for vk in (0x11, 0xA2, 0x12, 0xA5):  # Ctrl, LCtrl, Alt, RAlt (AltGr)
        state[vk] = 0x80
    buffer = ctypes.create_unicode_buffer(8)
    # 0x4 keeps the thread's dead-key state unchanged (Windows 10 1607+).
    count = user.ToUnicodeEx(key, scan, state, buffer, len(buffer), 0x4, layout)
    if count < 0:
        return buffer.value[:1] or "a dead key"
    if count > 0:
        text = buffer.value[:count]
        if any(char.isprintable() for char in text):
            return text
    return ""


def format_hotkey(hotkey: Hotkey) -> str:
    """The shortcut as the settings save it and parse_hotkey reads it back."""
    names = [
        name
        for bit, name in ((2, "Ctrl"), (1, "Alt"), (4, "Shift"), (8, "Win"))
        if hotkey.modifiers & bit
    ]
    if 112 <= hotkey.key <= 135:
        key = f"F{hotkey.key - 111}"
    else:
        key = KEY_NAMES.get(hotkey.key) or chr(hotkey.key)
    return "+".join([*names, key])


def check_hotkey(text: str, other: str = "", *, optional: bool = False) -> str:
    """The normalized shortcut, or ValueError saying why it can't be used. An empty
    `optional` shortcut is allowed (the speech-only shortcut can be off)."""
    if not text.strip():
        if optional:
            return ""
        raise ValueError("The dictation shortcut can't be empty.")
    hotkey = parse_hotkey(text)
    if hotkey.key == 27:
        raise ValueError("Esc cancels a take, so it can't start one.")
    if hotkey.key == 123:
        raise ValueError("Windows keeps F12 for debuggers.")
    if hotkey.modifiers == 4 and (hotkey.key == 32 or chr(hotkey.key).isalnum()):
        raise ValueError("Shift with a letter, number or Space is ordinary typing.")
    if hotkey.modifiers in (2, 4) and hotkey.key in NAVIGATION_KEYS:
        mod = "Ctrl" if hotkey.modifiers == 2 else "Shift"
        raise ValueError(f"{mod}+{KEY_NAMES[hotkey.key]} is used for editing and navigation.")
    if hotkey.modifiers == 6 and hotkey.key in ARROWS:
        raise ValueError(
            f"Ctrl+Shift+{KEY_NAMES[hotkey.key]} is used for text selection in most apps."
        )
    if reason := RESERVED.get((hotkey.modifiers, hotkey.key)):
        raise ValueError(reason + " Choose another shortcut.")
    if (
        hotkey.modifiers == 3
        and (ord("A") <= hotkey.key <= ord("Z") or ord("0") <= hotkey.key <= ord("9"))
        and (typed := altgr_character(hotkey.key))
    ):
        raise ValueError(
            f"{format_hotkey(hotkey)} types {typed!r} on the current keyboard layout (AltGr)."
        )
    normalized = format_hotkey(hotkey)
    if other.strip():
        try:
            same = parse_hotkey(other) == hotkey
        except ValueError:
            same = False
        if same:
            raise ValueError("Both shortcuts would be the same. Choose a different one.")
    return normalized


def normalize_capture(
    source: Path,
    destination: Path,
    rate: int,
    channels: int,
    sample_type: str,
    *,
    require_sound: bool = False,
) -> Path:
    """Convert a take a second at a time, including high-rate multi-channel audio."""
    capture = CapturePCM(source, rate, channels, sample_type)
    frames = capture.source_frames(source.stat().st_size)
    output_frames = capture.output_frames(frames)
    if output_frames < DICTATION_RATE // 10:
        raise ValueError("Recording was too short. Hold the shortcut a little longer.")
    has_sound = not require_sound
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging, source.open("rb") as raw:
        converted = Path(staging) / "recording.wav"
        with wave.open(str(converted), "wb") as target:
            target.setnchannels(1)
            target.setsampwidth(2)
            target.setframerate(DICTATION_RATE)
            for output in capture.blocks(raw, frames, 0, output_frames):
                if not has_sound:
                    has_sound = any(abs(value) >= 32 for value in output)
                if sys.byteorder != "little":
                    output.byteswap()
                target.writeframesraw(output.tobytes())
        if not has_sound:
            raise ValueError("Recording is too quiet. Check the microphone, mute, and input level.")
        converted.replace(destination)
    return destination


@dataclass(frozen=True)
class CapturePCM:
    """Read bounded ranges on the same absolute sample grid as the final WAV."""

    source: Path
    rate: int
    channels: int
    sample_type: str

    @property
    def sample_format(self) -> tuple[str, float]:
        types = {
            "int16": ("h", 32768.0),
            "int32": ("i", 2147483648.0),
            "float": ("f", 1.0),
            "uint8": ("B", 128.0),
        }
        if (
            self.sample_type not in types
            or not 8000 <= self.rate <= 192000
            or not 1 <= self.channels <= 8
        ):
            raise ValueError("Unsupported microphone format.")
        return types[self.sample_type]

    def source_frames(self, size: int) -> int:
        frame_bytes = array.array(self.sample_format[0]).itemsize * self.channels
        if size > MAX_SECONDS * self.rate * frame_bytes:
            raise ValueError("Recording exceeds the ten-minute limit.")
        if size <= 0 or size % frame_bytes:
            raise ValueError("No complete audio frames were recorded.")
        return size // frame_bytes

    def output_frames(self, frames: int) -> int:
        return frames * DICTATION_RATE // self.rate

    def blocks(
        self, raw: BinaryIO, frames: int, start: int, end: int
    ) -> Iterator[array.array[Any]]:
        kind, scale = self.sample_format
        frame_bytes = array.array(kind).itemsize * self.channels
        direct = self.rate == DICTATION_RATE and self.channels == 1 and kind == "h"
        for block_start in range(start, end, DICTATION_RATE):
            block_end = min(block_start + DICTATION_RATE, end)
            first = block_start * self.rate // DICTATION_RATE
            last = (
                block_end
                if direct
                else min(frames, (block_end - 1) * self.rate // DICTATION_RATE + 2)
            )
            raw.seek(first * frame_bytes)
            data = raw.read((last - first) * frame_bytes)
            if len(data) != (last - first) * frame_bytes:
                raise ValueError("The microphone capture ended early.")
            samples = array.array(kind, data)
            if sys.byteorder != "little":
                samples.byteswap()
            yield (
                samples
                if direct
                else _resample(
                    samples, block_start, block_end, first, self.rate, self.channels, scale
                )
            )


def _resample(
    samples: array.array[Any],
    start: int,
    end: int,
    first: int,
    rate: int,
    channels: int,
    scale: float,
) -> array.array[Any]:
    output = array.array("h")
    for index in range(start, end):
        position, remainder = divmod(index * rate, DICTATION_RATE)
        left = (position - first) * channels
        right = min(left + channels, len(samples) - channels)
        fraction = remainder / DICTATION_RATE
        value = (
            sum(
                samples[left + channel] * (1 - fraction) + samples[right + channel] * fraction
                for channel in range(channels)
            )
            / channels
        )
        value = (value - (128 if samples.typecode == "B" else 0)) / scale
        output.append(max(-32768, min(32767, round(value * 32768))) if math.isfinite(value) else 0)
    return output


# -- cleanup level by the program that receives the text -------------------------------

# (program file, level). Users can edit these rules in the dictation window.
# Names confirmed on one Windows 11 computer: WINWORD.EXE, OUTLOOK.EXE, olk.exe,
# slack.exe, Discord.exe, ms-teams.exe, Code.exe, WindowsTerminal.exe, cmd.exe,
# powershell.exe, pwsh.exe. The others are the vendors' usual names, not checked here.
DEFAULT_APP_RULES: tuple[tuple[str, str], ...] = (
    ("WINWORD.EXE", "medium"),
    ("OUTLOOK.EXE", "medium"),
    ("olk.exe", "medium"),
    ("thunderbird.exe", "medium"),
    ("slack.exe", "medium"),
    ("Discord.exe", "medium"),
    ("ms-teams.exe", "medium"),
    ("WhatsApp.exe", "medium"),
    ("WhatsApp.Root.exe", "medium"),
    ("Code.exe", "off"),
    ("devenv.exe", "off"),
    ("idea64.exe", "off"),
    ("pycharm64.exe", "off"),
    ("WindowsTerminal.exe", "off"),
    ("cmd.exe", "off"),
    ("powershell.exe", "off"),
    ("pwsh.exe", "off"),
)
APP_LABELS = {
    "winword": "Word",
    "outlook": "Outlook",
    "olk": "Outlook",
    "thunderbird": "Thunderbird",
    "slack": "Slack",
    "discord": "Discord",
    "ms-teams": "Teams",
    "whatsapp": "WhatsApp",
    "whatsapp.root": "WhatsApp",
    "code": "VS Code",
    "devenv": "Visual Studio",
    "idea64": "IntelliJ IDEA",
    "pycharm64": "PyCharm",
    "windowsterminal": "Windows Terminal",
    "cmd": "Command Prompt",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
}
RULE_LEVELS = ("off", "light", "medium", "heavy")


def program_key(name: str) -> str:
    """Program names compare without case or a trailing .exe ("WINWORD" is WINWORD.EXE)."""
    key = Path(name.strip()).name.casefold()
    return key.removesuffix(".exe")


def app_label(name: str) -> str:
    return APP_LABELS.get(program_key(name), Path(name.strip()).name)


def parse_rules(value: object) -> list[tuple[str, str]]:
    """Saved rules, or the defaults when none were saved; damaged entries are skipped."""
    if not isinstance(value, list):
        return list(DEFAULT_APP_RULES)
    rules: list[tuple[str, str]] = []
    for item in value:
        if isinstance(item, dict):
            program, level = str(item.get("program", "")).strip(), item.get("level")
            if program_key(program) and level in RULE_LEVELS:
                rules.append((program, str(level)))
    return rules


def rule_level(
    rules: list[tuple[str, str]], programs: tuple[str, ...], normal: str
) -> tuple[str, str]:
    """(level, why) for text going to the first of `programs` that has a rule, else the
    normal dictation level. The first rule for a program wins."""
    for program in programs:
        key = program_key(program)
        for name, level in rules:
            if key and program_key(name) == key:
                return level, app_label(name)  # As the rule names it.
    named = next((Path(p).name for p in programs if program_key(p)), "")
    return normal, f"no rule for {named}" if named else "dictation setting"


# -- automatic deletion of old dictation takes -----------------------------------------

HISTORY_DAYS = (7, 30, 90, 0)  # 0 keeps everything.
DEFAULT_HISTORY_DAYS = 30  # Also for libraries saved before this setting existed.


def _now() -> datetime:
    return datetime.now(UTC)


def history_days(root: Path) -> int:
    """Read the retention period, suspending automatic deletion if the policy is damaged."""
    path = root / "settings.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0 if path.is_symlink() else DEFAULT_HISTORY_DAYS
    except OSError, ValueError, RecursionError:
        return 0
    if not isinstance(value, dict):
        return 0
    days = value.get("history_days", DEFAULT_HISTORY_DAYS)
    return days if type(days) is int and days in HISTORY_DAYS else 0


def _newest_change(path: Path) -> datetime:
    times = [path.stat().st_mtime]
    if path.is_dir():
        times += [child.stat().st_mtime for child in path.iterdir()]
    return datetime.fromtimestamp(max(times), UTC)


def _remove_tree(path: Path) -> None:
    def retry(function: Callable[[str], object], name: str, error: BaseException) -> None:
        if not isinstance(error, PermissionError):
            raise error
        os.chmod(name, stat.S_IWRITE)
        function(name)

    if path.is_symlink() or path.is_junction():
        raise OSError(f"Refusing to follow a link: {path}")
    if path.exists():
        shutil.rmtree(path, onexc=retry)


def remove_takes(
    root: Path, days: int | None, keep: Collection[str] = (), *, only: str | None = None
) -> int:
    """Delete dictation takes (recording, recovered text, and the model process's
    session) older than `days`, or all of them when `days` is None; 0 deletes nothing.

    `root` is the library's dictation folder. Ids in `keep` (a take or session in
    progress) are never deleted, and neither is anything changed within the period.
    Returns how many takes were deleted; one that cannot be deleted now stays.
    """
    if days == 0:
        return 0
    cutoff = None if days is None else _now() - timedelta(days=days)
    jobs, history, sessions = root / "jobs", root / "history", root / "engine" / "lectures"

    def old(made: datetime) -> bool:
        return cutoff is None or made < cutoff

    removed = 0
    referenced: set[str] = set()
    for record_path in sorted(history.glob("*.json")) if history.is_dir() else []:
        ident, session = record_path.stem, ""
        if only is not None and ident != only:
            continue
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record = record if isinstance(record, dict) else {}
            session = str(record.get("session_id", ""))
            try:
                made = datetime.fromisoformat(str(record.get("created_at", "")))
                made = made if made.tzinfo else made.replace(tzinfo=UTC)
            except ValueError:
                made = _newest_change(record_path)
            if not SAFE_ID.fullmatch(ident) or ident in keep or session in keep or not old(made):
                referenced.add(session)
                continue
            # The recording and session go first, so a failure leaves the record to retry.
            _remove_tree(safe_child(jobs, ident))
            if SAFE_ID.fullmatch(session):
                _remove_tree(safe_child(sessions, session))
            record_path.unlink()
            removed += 1
        except OSError, ValueError, RecursionError:
            referenced.add(session)
            continue
    if only is not None:
        return removed  # Never sweep unrelated jobs during individual deletion.
    recorded = {path.stem for path in history.glob("*.json")} if history.is_dir() else set()
    # Cancelled or failed takes without a record, by their last change.
    for folder, skip in ((jobs, recorded), (sessions, referenced)):
        for path in sorted(folder.iterdir()) if folder.is_dir() else []:
            try:
                if (
                    SAFE_ID.fullmatch(path.name)
                    and path.name not in skip
                    and path.name not in keep
                    and old(_newest_change(path))
                ):
                    _remove_tree(path)
                    removed += folder == jobs
            except OSError:
                continue
    return removed


class DictationHistory:
    def __init__(self, root: Path):
        self.root = root / "history"

    def save(self, record: dict[str, Any]) -> None:
        folder = safe_child(self.root, str(record["id"]))
        atomic_json(folder.with_suffix(".json"), record)

    def records(self) -> list[dict[str, Any]]:
        result = []
        for path in self.root.glob("*.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict) and isinstance(value.get("text"), str):
                    stamp = value.get("created_at")
                    try:
                        datetime.fromisoformat(stamp if isinstance(stamp, str) else "")
                    except ValueError:
                        value["created_at"] = ""
                    value["id"] = path.stem
                    result.append(value)
            except OSError, ValueError, RecursionError:
                continue
        return sorted(result, key=lambda r: str(r["created_at"]), reverse=True)
