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
import wave
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .storage import SAFE_ID, atomic_json, safe_child

MAX_SECONDS = 120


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


def normalize_capture(
    source: Path,
    destination: Path,
    rate: int,
    channels: int,
    sample_type: str,
    *,
    require_sound: bool = False,
) -> Path:
    """Convert a bounded native microphone buffer to the engine's PCM WAV format."""
    types = {
        "int16": ("h", 32768.0),
        "int32": ("i", 2147483648.0),
        "float": ("f", 1.0),
        "uint8": ("B", 128.0),
    }
    if sample_type not in types or not 8000 <= rate <= 192000 or not 1 <= channels <= 8:
        raise ValueError("Unsupported microphone format.")
    kind, scale = types[sample_type]
    samples = array.array(kind)
    size = source.stat().st_size
    if size > min(64 * 1024 * 1024, MAX_SECONDS * rate * channels * samples.itemsize):
        raise ValueError("Recording exceeds the two-minute limit.")
    if not size or size % (samples.itemsize * channels):
        raise ValueError("No complete audio frames were recorded.")
    samples.frombytes(source.read_bytes())
    if sys.byteorder != "little":
        samples.byteswap()
    frames = len(samples) // channels
    output = array.array("h")
    for i in range(frames * 16000 // rate):
        position = i * rate / 16000
        left = int(position)
        right = min(left + 1, frames - 1)
        fraction = position - left
        value = sum(
            samples[left * channels + c] * (1 - fraction) + samples[right * channels + c] * fraction
            for c in range(channels)
        )
        value = value / channels
        value = (value - 128) / scale if sample_type == "uint8" else value / scale
        value = value if math.isfinite(value) else 0.0
        output.append(max(-32768, min(32767, round(value * 32768))))
    if len(output) < 1600:
        raise ValueError("Recording was too short. Hold the shortcut a little longer.")
    if require_sound and max(abs(v) for v in output) < 32:
        raise ValueError("Recording is too quiet. Check the microphone, mute, and input level.")
    if sys.byteorder != "little":
        output.byteswap()
    with wave.open(str(destination), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(output.tobytes())
    return destination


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


def remove_takes(root: Path, days: int | None, keep: Collection[str] = ()) -> int:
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
                    result.append(value)
            except OSError, ValueError, RecursionError:
                continue
        return sorted(result, key=lambda r: str(r["created_at"]), reverse=True)
