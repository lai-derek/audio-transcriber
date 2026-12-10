"""The per-user Windows sign-in entry for the desktop app."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_ENTRY = "AudioTranscriber"


def startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_ENTRY)
    except OSError:
        return False
    return isinstance(value, str) and bool(value)


def startup_command(data_dir: Path) -> str:
    executable = Path(sys.executable)
    arguments = [str(executable)]
    if not getattr(sys, "frozen", False):
        windowless = executable.with_name("pythonw.exe")
        if windowless.is_file():
            arguments[0] = str(windowless)
        arguments.extend(("-m", "audio_transcriber.desktop"))
    return subprocess.list2cmdline([*arguments, "--data-dir", str(data_dir), "--tray"])


def set_startup(enabled: bool, data_dir: Path) -> None:
    import winreg

    if enabled:
        command = startup_command(data_dir)
        if len(command) > 260:
            raise ValueError("The app or library path is too long for Windows sign-in.")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_ENTRY, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_ENTRY)
        except FileNotFoundError:
            pass
