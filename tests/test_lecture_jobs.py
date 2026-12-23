"""One job per lecture, with real processes: a second job on a lecture another process
is working on is refused with a clear message, a finished lecture is never marked
failed by a job that lost a race, and a job that was killed leaves the lecture free to
resume."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import write_wav

from audio_transcriber.cli import main
from audio_transcriber.media import resolve_ffmpeg
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import (
    LectureBusy,
    SessionStore,
    lecture_job,
    lecture_job_holder,
)

# Runs the command line with the synthetic speech engine held at its first chunk until
# the gate file exists, so a test can start a second job while this one is working.
HELD_CLI = """
import sys, time
from pathlib import Path
from audio_transcriber import engines
gate, entered = Path(sys.argv[1]), Path(sys.argv[2])
original = engines.MockSpeechEngine.transcribe_samples
def held(self, samples, device="CPU"):
    entered.touch()
    while not gate.exists():
        time.sleep(0.02)
    return original(self, samples, device)
engines.MockSpeechEngine.transcribe_samples = held
from audio_transcriber.cli import main
raise SystemExit(main(sys.argv[3:]))
"""
RUN = ["--model", "mock", "--device", "CPU", "--cleanup", "off", "--formatting", "off"]


def _interrupted_lecture(tmp_path: Path, data: Path | None = None) -> tuple[Path, str]:
    """A 6 s lecture in 2 s chunks that needs decoding (22.05 kHz), paused before its
    first chunk, so a resume reads work/normalized.wav chunk by chunk. A mono 16 kHz WAV
    is read in place and has no work/normalized.wav, so these races need FFmpeg."""
    if resolve_ffmpeg() is None:
        pytest.skip("needs FFmpeg to decode the lecture into work/normalized.wav")
    data = data or tmp_path / "library"
    before = set((data / "lectures").iterdir()) if (data / "lectures").is_dir() else set()
    wav = write_wav(tmp_path / f"lecture-{len(before)}.wav", 6, rate=22050, frequency=440)
    stop = tmp_path / "stop"
    stop.touch()
    code = main(
        [
            "--data-dir",
            str(data),
            "transcribe",
            str(wav),
            *RUN,
            "--chunk-seconds",
            "2",
            "--chunk-strategy",
            "fixed",
            "--stop-file",
            str(stop),
        ]
    )
    assert code == 130
    [folder] = set((data / "lectures").iterdir()) - before
    session = SessionStore(data).load_session(folder.name)
    assert session.status == "interrupted"
    assert (SessionStore(data).work_dir(session.id) / "normalized.wav").is_file()
    return data, session.id


def _held(tmp_path: Path, name: str, *arguments: str) -> tuple[subprocess.Popen[str], Path, Path]:
    script = tmp_path / "held_cli.py"
    script.write_text(HELD_CLI, encoding="utf-8")
    gate, entered = tmp_path / f"{name}.gate", tmp_path / f"{name}.entered"
    process = subprocess.Popen(  # noqa: S603 - fixed script, this interpreter
        [sys.executable, str(script), str(gate), str(entered), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return process, gate, entered


def _wait_for(path: Path, process: subprocess.Popen[str], seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if process.poll() is not None:
            raise AssertionError(process.communicate())
        assert time.monotonic() < deadline, "the job never reached its first chunk"
        time.sleep(0.02)


def _run_now(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Another real process, not held."""
    script = tmp_path / "held_cli.py"
    script.write_text(HELD_CLI, encoding="utf-8")
    gate = tmp_path / "open.gate"
    gate.touch()
    return subprocess.run(  # noqa: S603 - fixed script, this interpreter
        [sys.executable, str(script), str(gate), str(tmp_path / "open.entered"), *arguments],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_a_second_job_is_refused_and_the_first_one_finishes(tmp_path):
    data, session_id = _interrupted_lecture(tmp_path)
    store = SessionStore(data)
    first, gate, entered = _held(
        tmp_path, "first", "--data-dir", str(data), "resume", session_id, *RUN
    )
    try:
        _wait_for(entered, first)
        assert store.load_session(session_id).status == "processing"
        holder = lecture_job_holder(store.session_dir(session_id))
        # (The process id is the interpreter's; a virtual environment's python.exe on
        # Windows starts it as a child, so it is not first.pid.)
        assert holder is not None and holder.startswith("process ")
        second = _run_now(tmp_path, "--data-dir", str(data), "resume", session_id, *RUN)
        assert second.returncode == 1
        assert "already being processed" in second.stderr
        assert f"({holder})" in second.stderr
        assert store.load_session(session_id).status == "processing"  # Untouched.
        gate.touch()
        out, err = first.communicate(timeout=120)
    finally:
        if first.poll() is None:
            first.kill()
    assert first.returncode == 0, (out, err)
    assert store.load_session(session_id).status == "ready"
    assert lecture_job_holder(store.session_dir(session_id)) is None
    # A later resume is refused because the lecture is finished, not for a mismatch.
    later = _run_now(tmp_path, "--data-dir", str(data), "resume", session_id, *RUN)
    assert later.returncode == 1 and "'ready' and cannot be resumed" in later.stderr
    assert store.load_session(session_id).status == "ready"


def test_a_killed_job_leaves_the_lecture_free_to_resume(tmp_path):
    data, session_id = _interrupted_lecture(tmp_path)
    store = SessionStore(data)
    held, _gate, entered = _held(
        tmp_path, "killed", "--data-dir", str(data), "resume", session_id, *RUN
    )
    try:
        _wait_for(entered, held)
        holder = lecture_job_holder(store.session_dir(session_id))
        assert holder is not None
        assert store.recover_interrupted() == []  # A running job is not interrupted.
        # Kill the process that holds the lock (on Windows, TerminateProcess), as a
        # crash or Task Manager would; it has no chance to clean up.
        os.kill(int(holder.split()[1].rstrip(",")), signal.SIGTERM)
        held.communicate(timeout=60)
    finally:
        if held.poll() is None:
            held.kill()
            held.communicate(timeout=60)
    assert store.load_session(session_id).status == "processing"  # As the crash left it.
    deadline = time.monotonic() + 10
    while lecture_job_holder(store.session_dir(session_id)) is not None:
        assert time.monotonic() < deadline, "the killed job's lock was never released"
        time.sleep(0.05)
    assert (store.session_dir(session_id) / "job.lock").exists()  # Left behind, harmless.
    assert store.recover_interrupted() == [session_id]
    assert store.load_session(session_id).status == "interrupted"
    again = _run_now(tmp_path, "--data-dir", str(data), "resume", session_id, *RUN)
    assert again.returncode == 0, again.stderr
    assert store.load_session(session_id).status == "ready"


def test_a_lock_in_the_same_process_is_refused_too(tmp_path):
    directory = tmp_path / "lecture"
    directory.mkdir()
    with lecture_job(directory):
        with pytest.raises(LectureBusy, match=f"process {os.getpid()}"):
            with lecture_job(directory):
                pass
        assert lecture_job_holder(directory) is not None
    assert lecture_job_holder(directory) is None


def test_a_failing_job_never_marks_a_ready_lecture_failed(tmp_path):
    data, session_id = _interrupted_lecture(tmp_path)
    store = SessionStore(data)
    session = store.load_session(session_id)
    finished = store.load_session(session_id)
    finished.status = "ready"
    store.save_session(finished)  # Another job finished it meanwhile.
    runner = BatchRunner(store, lambda device: None, [], BatchOptions(model_id="mock"))
    runner._fail(session, "transcribe", OSError("work/normalized.wav is gone"))
    assert store.load_session(session_id).status == "ready"
    stopped = store.load_session(session_id)
    stopped.status = "processing"
    store.save_session(stopped)
    runner._fail(stopped, "transcribe", OSError("disk full"))
    assert store.load_session(session_id).status == "failed"  # Unfinished: marked.


def _settle(app, until, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not until():
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_the_desktop_and_the_command_line_take_turns(tmp_path, monkeypatch, tiny_desktop_models):
    """The window offers no Resume while the command line works on a lecture, and the
    app's own worker holds a lecture so that the command line is refused."""
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from audio_transcriber.desktop_setup import select
    from audio_transcriber.desktop_ui import LectureWindow

    app = QApplication.instance() or QApplication([])
    data, by_cli = _interrupted_lecture(tmp_path)
    _, by_app = _interrupted_lecture(tmp_path, data)
    script = tmp_path / "held_cli.py"
    script.write_text(HELD_CLI, encoding="utf-8")
    app_gate, app_entered = tmp_path / "app.gate", tmp_path / "app.entered"
    monkeypatch.setattr(
        "audio_transcriber.desktop_worker.worker_command",
        lambda args: (sys.executable, [str(script), str(app_gate), str(app_entered), *args]),
    )
    (tmp_path / "models").mkdir()
    window = LectureWindow(data, tmp_path / "models")
    store = window.store

    def show(session_id: str) -> None:
        window.refresh()
        for row in range(window.library.count()):
            if window.library.item(row).data(Qt.ItemDataRole.UserRole) == session_id:
                window.library.setCurrentRow(row)
        window.show_selected()

    try:
        select(window.cleanup_style, "off")
        window.format_style.setCurrentIndex(window.format_style.findData("off"))
        window.background_enabled = False
        # The command line works on one lecture: the window says so, offers no Resume.
        cli, cli_gate, cli_entered = _held(
            tmp_path, "cli", "--data-dir", str(data), "resume", by_cli, *RUN
        )
        try:
            _wait_for(cli_entered, cli)
            show(by_cli)
            assert not window.resumable(window.sessions[by_cli])
            assert "Another job is working on this lecture (process" in window.details.text()
            cli_gate.touch()
            assert cli.wait(timeout=120) == 0
        finally:
            if cli.poll() is None:
                cli.kill()
        show(by_cli)
        assert window.sessions[by_cli].status == "ready"
        # The app's worker resumes the other lecture; the command line is refused.
        show(by_app)
        assert window.resumable(window.sessions[by_app])
        window.resume_selected()
        _settle(app, app_entered.exists)
        refused = _run_now(tmp_path, "--data-dir", str(data), "resume", by_app, *RUN)
        assert refused.returncode == 1 and "already being processed" in refused.stderr
        app_gate.touch()
        _settle(app, lambda: not window.busy)
        assert store.load_session(by_app).status == "ready"
    finally:
        window.close()


def test_a_new_lecture_is_held_before_startup_recovery_can_see_it(
    tmp_path, three_second_wav, monkeypatch
):
    """The app may start while the command line creates a lecture: recovery must not
    mark that lecture interrupted."""
    from audio_transcriber.engines import MockSpeechEngine

    store = SessionStore(tmp_path / "library")
    original = SessionStore.create_imported_session
    recovered: list[list[str]] = []

    def create_then_recover(self, session, source, note=None, on_folder=None):
        result = original(self, session, source, note, on_folder)
        recovered.append(store.recover_interrupted())  # The app starts in this gap.
        return result

    monkeypatch.setattr(SessionStore, "create_imported_session", create_then_recover)
    session = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    assert recovered == [[]]
    assert store.load_session(session.id).status == "ready"


def test_a_failed_import_leaves_no_lecture_folder(tmp_path, monkeypatch):
    from audio_transcriber.engines import MockSpeechEngine

    store = SessionStore(tmp_path / "library")
    runner = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    )
    with pytest.raises(FileNotFoundError):
        runner.run_new(tmp_path / "missing.wav")
    assert not store.lectures.exists() or list(store.lectures.iterdir()) == []


KILLED_IMPORT = """
import os, sys
from pathlib import Path
from audio_transcriber import pipeline, storage
from audio_transcriber.engines import MockSpeechEngine

library, source, stage = sys.argv[1:]
if stage == "copying":
    storage.os.fsync = lambda descriptor: os._exit(9)
else:
    storage.sha256_file = lambda path: os._exit(9)
options = pipeline.BatchOptions(model_id="mock", requested_device="CPU")
store = storage.SessionStore(Path(library))
pipeline.BatchRunner(store, lambda device: MockSpeechEngine(), [], options).run_new(Path(source))
"""


@pytest.mark.parametrize("stage", ["copying", "hashing"])
def test_a_killed_import_is_cleared_at_the_next_start(tmp_path, three_second_wav, stage):
    library = tmp_path / "library"
    command = [sys.executable, "-c", KILLED_IMPORT, str(library), str(three_second_wav), stage]
    assert subprocess.run(command).returncode == 9  # noqa: S603 - fixed test command
    store = SessionStore(library)
    [folder] = store.lectures.iterdir()
    with lecture_job(folder):
        assert store.remove_unfinished_imports() == 0  # Still being imported.
    (folder / "note.txt").write_text("mine")
    assert store.remove_unfinished_imports() == 0  # Not only an import's own files.
    (folder / "note.txt").unlink()
    assert store.remove_unfinished_imports() == 1
    assert list(store.lectures.iterdir()) == [] and three_second_wav.is_file()


def test_clearing_killed_imports_leaves_other_folders(tmp_path, three_second_wav):
    store = SessionStore(tmp_path / "library")
    kept = store.lectures / "copied"
    (kept / "source").mkdir(parents=True)
    (kept / "job.lock").write_bytes(b"\0")
    (kept / "source" / "original.wav").write_bytes(b"audio")
    (kept / "source" / "source.json").write_text("{}")  # The copy was verified.
    (store.lectures / "starting").mkdir()  # No lock yet: it may be starting right now.
    assert store.remove_unfinished_imports() == 0
    assert kept.is_dir() and (store.lectures / "starting").is_dir()
