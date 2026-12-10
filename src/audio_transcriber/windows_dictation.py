"""Windows shortcuts and Unicode insertion. No clipboard transaction is needed."""

from __future__ import annotations

import ctypes
import os
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .dictation import Hotkey
from .insertion import FocusTarget, InsertResult
from .windows_focus import focused_field


def process_name(pid: int) -> str:
    """The program file name of process `pid` ("WINWORD.EXE"), or "" if unavailable.

    Limited query access works for other users' and most elevated processes too."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return Path(buffer.value).name
    finally:
        kernel.CloseHandle(handle)


def window_process_id(handle: int) -> int:
    if sys.platform != "win32" or not handle:
        return 0
    user: Any = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    pid = wintypes.DWORD()
    if not user.GetWindowThreadProcessId(handle, ctypes.byref(pid)):
        return 0
    return pid.value


def window_process_name(handle: int) -> str:
    return process_name(window_process_id(handle))


def process_elevated(pid: int) -> bool:
    if pid <= 0:
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    security.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    security.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        token = wintypes.HANDLE()
        if not security.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
            return False
        try:
            elevated, size = wintypes.DWORD(), wintypes.DWORD()
            found = security.GetTokenInformation(
                token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)
            )
            return bool(found and elevated.value)
        finally:
            kernel.CloseHandle(token)
    finally:
        kernel.CloseHandle(handle)


class KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("vk", wintypes.WORD),
        ("scan", wintypes.WORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("data", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class InputUnion(ctypes.Union):
    _fields_ = [("keyboard", KeyboardInput), ("mouse", MouseInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("value", InputUnion)]


class WindowsInput:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Global shortcuts and automatic insertion require Windows.")
        self.api: Any = ctypes.WinDLL("user32", use_last_error=True)
        self.api.GetForegroundWindow.restype = wintypes.HWND
        self.api.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self.api.GetAsyncKeyState.restype = ctypes.c_short
        self.api.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self.api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self.api.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        self.api.SendInput.restype = wintypes.UINT

    def register(self, ident: int, hotkey: Hotkey) -> None:
        if not self.api.RegisterHotKey(None, ident, hotkey.modifiers | 0x4000, hotkey.key):
            raise OSError("Shortcut is unavailable or already in use. Choose another shortcut.")

    def unregister(self, ident: int) -> None:
        self.api.UnregisterHotKey(None, ident)

    def held(self, key: int) -> bool:
        return bool(self.api.GetAsyncKeyState(key) & 0x8000)

    def current(self) -> FocusTarget:
        before = int(self.api.GetForegroundWindow() or 0)
        pid = window_process_id(before)
        if process_elevated(pid):
            return FocusTarget(before, pid, process_name(pid), False, elevated=True)
        field = focused_field()
        after = int(self.api.GetForegroundWindow() or 0)
        editable = bool(before and before == after and field.editable and field.pid != os.getpid())
        return FocusTarget(
            after,
            field.pid,
            process_name(pid),
            editable,
            field.password,
            identity=field.identity,
            focus_application=process_name(field.pid),
        )

    def insert(
        self, text: str, intended: FocusTarget, allowed: Callable[[], bool] = lambda: True
    ) -> InsertResult:
        if not text or not intended.editable or intended.password or intended.elevated:
            return InsertResult(False, text, "Target is not a supported editable field.")
        try:
            current = self.current()
        except OSError, ValueError:
            return InsertResult(False, text, "Could not verify the target field.")
        if (
            (current.handle, current.process_id, current.identity)
            != (intended.handle, intended.process_id, intended.identity)
            or not current.editable
            or current.password
            or current.elevated
        ):
            return InsertResult(False, text, "Focus changed; text was saved instead.")
        if any(self.held(key) for key in (16, 17, 18, 91, 92)):
            return InsertResult(False, text, "Release modifier keys and use the recovered copy.")
        if not allowed():
            return InsertResult(False, text, "Insertion cancelled; text was saved instead.")
        if int(self.api.GetForegroundWindow() or 0) != intended.handle:
            return InsertResult(False, text, "Focus changed; text was saved instead.")
        # Some Windows edit frameworks dispatch surrogate pairs through the input
        # method ahead of queued BMP characters. Flush between those groups.
        runs: list[str] = []
        plain = ""
        for char in text.replace("\r\n", "\n").replace("\n", "\r"):
            if ord(char) > 0xFFFF:
                if plain:
                    runs.append(plain)
                    plain = ""
                runs.append(char)
            else:
                plain += char
        if plain:
            runs.append(plain)
        for index, run in enumerate(runs):
            if not allowed() or int(self.api.GetForegroundWindow() or 0) != intended.handle:
                return InsertResult(
                    False, text, "Insertion stopped; review the field before copying."
                )
            units = run.encode("utf-16-le")
            events = []
            for i in range(0, len(units), 2):
                unit = int.from_bytes(units[i : i + 2], "little")
                for flag in (4, 6):
                    events.append(Input(1, InputUnion(keyboard=KeyboardInput(0, unit, flag, 0, 0))))
            batch = (Input * len(events))(*events)
            count = self.api.SendInput(len(batch), batch, ctypes.sizeof(Input))
            if count != len(batch):
                return InsertResult(
                    False, text, "Windows rejected some input; review the field before copying."
                )
            if index < len(runs) - 1:
                time.sleep(0.05)
        return InsertResult(True, text)
