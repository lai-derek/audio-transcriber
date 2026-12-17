"""A resident model process with optional idle retirement.

Jobs run one at a time (see `resident.py` for the protocol); pause and cancel
still work through each job's stop file. Exiting the process releases all its
memory, including what remains after unloading models.
"""

from __future__ import annotations

import json
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any, NamedTuple

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .desktop import worker_command
from .resident import DONE, LOAD_FAILED, LOADED, STARTED, UNREADABLE

type Output = Callable[[str], None]
type Finished = Callable[[int, bool], None]  # exit code, crashed


class Pending(NamedTuple):
    """A request the model process has not finished; a job carries its callbacks."""

    ident: str
    request: dict[str, Any]
    job: tuple[Output, Finished] | None


class ResidentWorker(QObject):
    status = Signal(str)  # A model loaded or failed to load.

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.finished.connect(self._exited)
        self.process.errorOccurred.connect(self._error)
        self.buffer = b""
        self.selection: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] | None = None
        self.pending: deque[Pending] = deque()  # Awaiting their DONE line, oldest first.
        self.active: str | None = None
        # Requests wait while the old process exits, whether retiring or restarting.
        self.restarting = False
        self.parked = False  # Next job wakes the process and loads what it needs.
        self.waiting: list[tuple[dict[str, Any], tuple[Output, Finished] | None]] = []
        self.between: Callable[[], None] | None = None  # Runs once the old process exits.
        self.idle_timer = QTimer(self)
        self.idle_timer.setSingleShot(True)
        self.idle_timer.timeout.connect(self._retire)
        self.exit_timer = QTimer(self)
        self.exit_timer.setSingleShot(True)
        self.exit_timer.timeout.connect(self.process.kill)

    @property
    def running(self) -> bool:
        return self.process.state() != QProcess.ProcessState.NotRunning

    @property
    def error_text(self) -> str:
        return self.process.errorString()

    @property
    def idle(self) -> bool:
        """No job is running or waiting."""
        return not any(entry.job for entry in self.pending) and not any(
            job for _, job in self.waiting
        )

    def restart(self, between: Callable[[], None] | None = None) -> bool:
        """Exit the process, which returns all its memory, run `between` (for example to
        delete model files it had open), and start a fresh process with the current
        selection if the worker was warm. Requests made meanwhile wait for the new
        process. Returns whether the idle process accepted the restart and callback."""
        if not self.idle:
            return False
        if self.restarting:
            if not self.parked or self.between is not None:
                return False
            self.between = between  # Retirement is already releasing the model files.
            return True
        if not self.running:
            if between is not None:
                between()
            return True
        self.between = between
        self._close_async()
        return True

    def _retire(self) -> None:
        if self.running and not self.restarting and not self.pending and not self.waiting:
            self.parked = True
            self._close_async()

    def _close_async(self) -> None:
        self.idle_timer.stop()
        self.restarting = True
        self.exit_timer.start(15_000)
        self.process.closeWriteChannel()  # EOF after any request already in the pipe.

    def load(self, selection: list[dict[str, Any]], *, force: bool = False) -> None:
        """Set the selection to preload while warm, or remember it while parked."""
        self.selection = selection
        if self.restarting or self.parked:
            return
        if not force and selection == self.sent and self.running:
            return
        self._send({"load": selection})

    def run(self, arguments: list[str], output: Output, finished: Finished) -> None:
        self._send({"run": arguments}, (output, finished))

    def stop(self) -> None:
        """Exit the process, which unloads every model."""
        self.idle_timer.stop()
        self.exit_timer.stop()
        self.restarting = False
        self.parked = False
        self.waiting.clear()
        self.between = None
        if not self.running:
            return
        self.pending.clear()  # Nothing waits on replies once the app is closing.
        self.active = None
        self.process.closeWriteChannel()
        if not self.process.waitForFinished(5000):
            self.process.kill()
            self.process.waitForFinished(2000)
        self.sent = None

    def _send(self, request: dict[str, Any], job: tuple[Output, Finished] | None = None) -> None:
        if self.restarting:
            self.waiting.append((request, job))
            return
        if not self.running:
            program, arguments = worker_command(["serve"])
            self.buffer = b""
            self.sent = None
            self.process.start(program, arguments)
            if not self.running:  # Some launch failures are reported within start().
                if job is not None:
                    job[0](f"error: the model process could not start: {self.error_text}\n")
                    job[1](1, True)
                return
            # QProcess buffers writes while starting. After retirement the job
            # loads its own models through the CLI's cache.
            if not self.parked and "load" not in request and self.selection:
                self._write({"load": self.selection}, None)
            self.parked = False
        self._write(request, job)

    def _write(self, request: dict[str, Any], job: tuple[Output, Finished] | None) -> None:
        self.idle_timer.stop()
        if "load" in request:
            self.sent = request["load"]
        ident = uuid.uuid4().hex
        self.pending.append(Pending(ident, request, job))
        payload = (json.dumps({"id": ident, **request}) + "\n").encode("utf-8")
        if self.process.write(payload) != len(payload) and self.running:
            self.process.kill()  # The stream is incomplete; _exited fails the waiting jobs.

    def _read(self) -> None:
        self.buffer += bytes(self.process.readAllStandardOutput().data())
        # Remove a line before calling back. A callback may itself process more output.
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            text = line.decode("utf-8", errors="replace").rstrip("\r")
            if text.startswith(STARTED):
                self._started(text.removeprefix(STARTED))
            elif text.startswith(DONE):
                ident, _, code = text.removeprefix(DONE).partition(" ")
                if self.active == ident:
                    self.active = None
                    job = self.pending.popleft().job
                    if job is not None:
                        digits = code.removeprefix("-")
                        valid = len(digits) <= 10 and digits.isascii() and digits.isdecimal()
                        job[1](int(code) if valid else 1, False)
                    if (
                        self.running
                        and not self.restarting
                        and not self.pending
                        and self.idle_timer.interval() > 0
                    ):
                        self.idle_timer.start()
            elif text.startswith(UNREADABLE):
                if self.pending and self.running:
                    # A sync gives us a later STARTED even when the last job was lost.
                    self._write({"sync": True}, None)
            elif self.active is not None:
                if text.startswith(LOADED):
                    self.status.emit(f"Loaded {text.removeprefix(LOADED)}.")
                elif text.startswith(LOAD_FAILED):
                    self.status.emit(f"Could not load {text.removeprefix(LOAD_FAILED)}")
                elif (job := self.pending[0].job) is not None:
                    job[0](text + "\n")

    def _started(self, ident: str) -> None:
        """Requests run in order, so any sent before this one did not arrive intact."""
        if self.active == ident or all(entry.ident != ident for entry in self.pending):
            return
        previous = self.active
        lost = []
        while self.pending[0].ident != ident:
            lost.append(self.pending.popleft())
        self.active = ident
        for lost_id, request, job in lost:
            if job is not None:
                reason = (
                    "the model process did not report the job's result"
                    if lost_id == previous
                    else "the job did not reach the model process"
                )
                job[0](f"error: {reason}; try again\n")
                job[1](1, False)
            elif "load" in request and request["load"] == self.sent:
                self.sent = None
                if self.running:
                    self.load(self.selection)

    def _exited(self, code: int, status: QProcess.ExitStatus) -> None:
        self.idle_timer.stop()
        self.exit_timer.stop()
        self._read()
        trailing, self.buffer = self.buffer, b""
        jobs = [(entry.ident, entry.job) for entry in self.pending if entry.job is not None]
        active, self.active = self.active, None
        self.pending.clear()
        self.sent = None
        if self.restarting:
            # Run the callback after exit, then send requests that waited for the pipe.
            self.restarting = False
            between, self.between = self.between, None
            waiting, self.waiting = self.waiting, []
            try:
                if between is not None:
                    between()
            finally:
                if not self.parked:
                    self._send({"load": self.selection})
                for request, job in waiting:
                    if "load" not in request:
                        self._send(request, job)
            return
        failure = f"the model process stopped unexpectedly (exit {code})"
        if self.process.error() == QProcess.ProcessError.FailedToStart:
            failure = f"the model process could not start: {self.error_text}"
        for ident, (output, finished) in jobs:
            if trailing and ident == active:
                output(trailing.decode("utf-8", errors="replace"))
            output(f"error: {failure}\n")
            finished(code or 1, True)

    def _error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._exited(1, QProcess.ExitStatus.CrashExit)
        elif error in (QProcess.ProcessError.ReadError, QProcess.ProcessError.WriteError):
            if self.running:
                self.process.kill()
