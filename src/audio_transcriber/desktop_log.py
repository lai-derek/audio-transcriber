"""A local crash and error log for the desktop app, in `logs/` inside the library.

`desktop.log` (rotated, about 3 MB at most) records starts, clean exits, the app
version, the reading view's renderer starting or failing, Python exceptions with their
stack, and Qt warnings. `faults.log` holds a hard crash's stack from `faulthandler`;
the next launch copies it into `desktop.log`. A marker file left by a session that
never reached a clean exit is reported on the next launch.

Nothing here leaves the machine, and nothing the user wrote or opened is logged: no
transcript, notes, summary or dictated text, file contents, recording titles, imported
links or keystrokes. Exception messages are withheld (only their type and length are
kept), and Qt messages lose quoted text, links and paths.
"""

from __future__ import annotations

import faulthandler
import logging
import os
import platform
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import IO, Any

from . import __version__

LOG_FOLDER = "logs"
LOG_NAME = "desktop.log"
FAULTS_NAME = "faults.log"
RUNNING_NAME = "desktop.running"
MAX_BYTES = 1_000_000
MAX_HEADER_BYTES = 16_384  # Start line and previous-session report kept across rotations.
BACKUPS = 2  # desktop.log plus two older files: about 3 MB in all.
FAULTS_MAX_BYTES = 1_000_000
# Windows reports this COM notice (RPC_E_CANTCALLOUT_ININPUTSYNCCALL) through
# faulthandler although nothing crashed; it is left out.
HARMLESS_FAULTS = ("0x8001010d",)
QT_MESSAGES_PER_MINUTE = 30
QT_REPEATS = 5  # The same Qt message is logged this many times per session.
QT_REPEAT_TRACK_LIMIT = 500  # Bound the per-session repeated-message map.

log = logging.getLogger("audio_transcriber.desktop")
log.addHandler(logging.NullHandler())
log.propagate = False


def log_folder(data_dir: Path) -> Path:
    return data_dir / LOG_FOLDER


def event(message: str, *values: object) -> None:
    """Record an app event; `message` and `values` must hold no user content."""
    log.info(message, *values)


_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[\s\S]*", re.IGNORECASE)
_QUOTED = re.compile(r"\"[^\"]*\"|(?<!\w)'[^']*'|“[^”]*”|‘[^’]*’|(?:\"|[“‘]|(?<!\w)')[\s\S]*")
_WINDOWS_PATH = re.compile(r"\b[a-z]:[\\/][\s\S]*", re.IGNORECASE)
_UNC_PATH = re.compile(r"(?:\\\\|(?<![\w:])//)[\s\S]*")
_POSIX_PATH = re.compile(r"(?<![\w.])/(?:[^\s/,;)]+/)+[\s\S]*")
# A path from the root whose first folder has a space ("/My Lectures/week 3.m4a"): a
# slash that starts a word, not one between numbers or words ("300/200", "and/or").
_ROOTED_PATH = re.compile(r"(?<![\w.:/])/(?=[\w~.-])[\s\S]*")
# A relative Windows path ("Lectures\\Week 3 lecture.m4a", ".\\Notes\\x.m4a").
_RELATIVE_WINDOWS_PATH = re.compile(r"(?<![\w\\])[\w.~-]+\\(?=\S)[\s\S]*")
_FAULT_FILE_LINE = re.compile(r'^(\s*File\s+)"([^"]+)"(.*)$')


def redact(text: str, limit: int = 300) -> str:
    """Qt's own message with links, paths and anything quoted taken out.

    When a path, link or quote boundary is uncertain (for example spaces in a
    recording name or an unclosed quote), the rest of the message is removed."""
    text = _URL.sub("<link>", text)
    text = _QUOTED.sub('"…"', text)
    text = _UNC_PATH.sub("<path>", text)
    text = _WINDOWS_PATH.sub("<path>", text)
    text = _POSIX_PATH.sub("<path>", text)
    text = _ROOTED_PATH.sub("<path>", text)
    text = _RELATIVE_WINDOWS_PATH.sub("<path>", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _sanitize_fault_block(block: str) -> str:
    """Keep fault headers and stack file names while stripping folders and paths."""
    cleaned: list[str] = []
    for line in block.splitlines():
        match = _FAULT_FILE_LINE.match(line)
        if match:
            indent, raw_path, rest = match.groups()
            name = raw_path.replace("\\", "/").rsplit("/", 1)[-1]
            cleaned.append(f'{indent}File "{name}"{rest}')
        elif line.strip():
            cleaned.append(redact(line, limit=500))
        else:
            cleaned.append("")
    return "\n".join(cleaned)


def _frames(tb: TracebackType | None) -> str:
    """The stack as file, line and function only; source lines and values stay out."""
    lines = []
    for frame in traceback.extract_tb(tb):
        path = Path(frame.filename)
        where = "/".join(path.parts[-2:]) if "audio_transcriber" in path.parts else path.name
        lines.append(f"  {where}:{frame.lineno} in {frame.name}")
    return "\n".join(lines)


def describe_exception(error: BaseException) -> str:
    """The exception's type and stack, with its message withheld. Chained causes too."""
    parts = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = type(current)
        name = kind.__qualname__
        if kind.__module__ not in ("builtins", "__main__"):
            name = f"{kind.__module__}.{name}"
        length = len(str(current))
        withheld = f" (message withheld, {length} characters)" if length else ""
        parts.append(f"{name}{withheld}\n{_frames(current.__traceback__)}".rstrip())
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return "\nwhich came from\n".join(parts)


def harmless_fault(block: str) -> bool:
    return any(code in block.lower() for code in HARMLESS_FAULTS)


def fault_blocks(text: str) -> list[str]:
    """faulthandler's reports, one per crash or notice."""
    starts = [
        match.start()
        for match in re.finditer(r"^(?:Windows fatal exception|Fatal Python error)", text, re.M)
    ]
    if not starts:
        return [text.strip()] if text.strip() else []
    return [
        text[start:end].strip() for start, end in zip(starts, [*starts[1:], len(text)], strict=True)
    ]


class QtMessages:
    """Qt's warnings and errors, redacted and rate-limited."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.window_start = clock()
        self.in_window = 0
        self.dropped = 0
        self.repeats: OrderedDict[str, int] = OrderedDict()

    def record(self, kind: str, category: str, message: str) -> None:
        text = redact(message)
        key = f"{kind}|{category}|{text[:80]}"
        count = self.repeats.get(key, 0) + 1
        self.repeats[key] = count
        self.repeats.move_to_end(key)
        while len(self.repeats) > QT_REPEAT_TRACK_LIMIT:
            self.repeats.popitem(last=False)
        if count > QT_REPEATS:
            return
        now = self.clock()
        if now - self.window_start >= 60:
            if self.dropped:
                log.warning("Qt: %d more messages in the last minute were not logged", self.dropped)
            self.window_start, self.in_window, self.dropped = now, 0, 0
        if self.in_window >= QT_MESSAGES_PER_MINUTE:
            self.dropped += 1
            return
        self.in_window += 1
        level = logging.ERROR if kind in ("critical", "fatal") else logging.WARNING
        if kind in ("debug", "info"):
            level = logging.INFO
        label = f"Qt {kind}" + (f" [{category}]" if category and category != "default" else "")
        suffix = " (further repeats are not logged)" if count == QT_REPEATS else ""
        log.log(level, "%s: %s%s", label, text, suffix)


class _SessionLogHandler(RotatingFileHandler):
    """Rotating log handler that keeps the current session's start and prior-crash header."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.header_mode: str = ""  # "", "report", or "start"
        self.report_header = ""
        self.start_header = ""

    def emit(self, record: logging.LogRecord) -> None:
        if self.header_mode:
            try:
                line = self.format(record) + self.terminator
                if self.header_mode == "start":
                    self.start_header = line
                elif len(self.report_header) + len(line) <= MAX_HEADER_BYTES:
                    self.report_header += line
            except Exception:  # noqa: BLE001, S110 - header tracking must never break logging.
                pass
        super().emit(record)

    def doRollover(self) -> None:
        super().doRollover()
        header = self.report_header + self.start_header
        if header and self.stream is not None:
            self.stream.write(header)
            self.stream.flush()


class DesktopLog:
    """Set up once the app holds its library lock, and close on a clean exit."""

    def __init__(self, data_dir: Path) -> None:
        self.folder = log_folder(data_dir)
        self.handler: _SessionLogHandler | None = None
        self.faults: IO[str] | None = None
        self.qt = QtMessages()
        self.previous_qt_handler: Any = None
        self.qt_installed = False
        self.faulthandler_was_on = False
        self.previous_excepthook = sys.excepthook
        self.previous_thread_hook = threading.excepthook

    @property
    def running_marker(self) -> Path:
        return self.folder / RUNNING_NAME

    def start(self, qt: bool = True) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        handler = _SessionLogHandler(
            self.folder / LOG_NAME, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        self.handler = handler
        handler.header_mode = "report"
        try:
            self._report_previous_session()
            self.running_marker.write_text(
                f"pid {os.getpid()} started {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n",
                encoding="utf-8",
            )
            handler.header_mode = "start"
            event(
                "Start: Audio Transcriber %s, Python %s, %s%s",
                __version__,
                platform.python_version(),
                platform.platform(terse=True),
                ", packaged" if getattr(sys, "frozen", False) else "",
            )
        finally:
            handler.header_mode = ""
        self._open_faults()
        sys.excepthook = self._excepthook
        threading.excepthook = self._thread_hook
        if qt:
            self._install_qt_handler()

    def _report_previous_session(self) -> None:
        if self.running_marker.is_file():
            try:
                started = self.running_marker.read_text(encoding="utf-8").strip()
            except OSError:
                started = "unknown"
            log.warning("The previous session did not exit cleanly (%s)", redact(started, 80))
        faults = self.folder / FAULTS_NAME
        try:
            size = faults.stat().st_size
            with faults.open("rb") as stream:
                stream.seek(max(0, size - FAULTS_MAX_BYTES))
                text = stream.read().decode("utf-8", errors="replace")
        except OSError:
            return
        for block in fault_blocks(text):
            if not harmless_fault(block):
                log.error("The previous session crashed:\n%s", _sanitize_fault_block(block))

    def _open_faults(self) -> None:
        self.faulthandler_was_on = self.faulthandler_was_on or faulthandler.is_enabled()
        try:
            self.faults = (self.folder / FAULTS_NAME).open("w", encoding="utf-8")
            faulthandler.enable(self.faults, all_threads=True)
        except OSError, RuntimeError, ValueError:
            self.faults = None

    def trim_faults(self) -> None:
        """Start the fault file again if harmless notices have grown it too large."""
        if self.faults is None:
            return
        try:
            large = (self.folder / FAULTS_NAME).stat().st_size > FAULTS_MAX_BYTES
        except OSError:
            return
        if large:
            faulthandler.disable()
            self.faults.close()
            self._open_faults()

    def _excepthook(
        self,
        kind: type[BaseException],
        error: BaseException,
        tb: TracebackType | None,
    ) -> None:
        if error.__traceback__ is None:
            error.__traceback__ = tb
        log.error("Unhandled exception: %s", describe_exception(error))
        self.previous_excepthook(kind, error, tb)

    def _thread_hook(self, arguments: threading.ExceptHookArgs) -> None:
        if arguments.exc_value is not None:
            name = arguments.thread.name if arguments.thread is not None else ""
            if not re.fullmatch(r"[\w() -]{1,60}", name):
                name = "unnamed"  # Only the app's own plain thread names.
            log.error(
                "Unhandled exception in thread %s: %s",
                name,
                describe_exception(arguments.exc_value),
            )
        self.previous_thread_hook(arguments)

    def _install_qt_handler(self) -> None:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        kinds = {
            QtMsgType.QtDebugMsg: "debug",
            QtMsgType.QtInfoMsg: "info",
            QtMsgType.QtWarningMsg: "warning",
            QtMsgType.QtCriticalMsg: "critical",
            QtMsgType.QtFatalMsg: "fatal",
        }

        def handle(kind: QtMsgType, context: Any, message: str) -> None:
            name = kinds.get(kind, "message")
            if name != "debug":
                try:
                    self.qt.record(name, str(getattr(context, "category", "") or ""), message)
                except Exception:  # noqa: BLE001, S110 - logging must never break the app.
                    pass
            if self.previous_qt_handler is not None:
                self.previous_qt_handler(kind, context, message)
            elif sys.stderr is not None:
                print(message, file=sys.stderr)

        self.previous_qt_handler = qInstallMessageHandler(handle)
        self.qt_installed = True

    def clean_exit(self, code: int) -> None:
        event("Clean exit, code %d", code)
        self.close()

    def close(self, clean: bool = True) -> None:
        if self.qt_installed:
            from PySide6.QtCore import qInstallMessageHandler

            qInstallMessageHandler(self.previous_qt_handler)
            self.qt_installed = False
        sys.excepthook = self.previous_excepthook
        threading.excepthook = self.previous_thread_hook
        if self.faults is not None:
            faulthandler.disable()
            self.faults.close()
            self.faults = None
            if self.faulthandler_was_on and sys.__stderr__ is not None:
                faulthandler.enable(sys.__stderr__)  # As it was, for whoever had it on.
            if clean:
                (self.folder / FAULTS_NAME).unlink(missing_ok=True)
        if clean:
            self.running_marker.unlink(missing_ok=True)
        if self.handler is not None:
            log.removeHandler(self.handler)
            self.handler.close()
            self.handler = None
