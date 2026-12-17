"""The app matches the model process's replies to its requests, whatever else is in the pipe."""

from __future__ import annotations

import sys
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication  # noqa: E402

from audio_transcriber.desktop_worker import Pending, ResidentWorker  # noqa: E402
from audio_transcriber.resident import DONE, STARTED  # noqa: E402

# The real serve loop. Each job waits for its go file, then prints its name and exits with
# its code; "die" ends the process and "forge" first prints another request's reply. Loads
# only report their selection.
WORKER = """
import os, sys, time
from pathlib import Path
import audio_transcriber.resident as resident

def run(arguments):
    name, code, go = arguments
    if name == "forge":
        print(f"{resident.STARTED}other\\n{resident.DONE}other 0", flush=True)
    deadline = time.monotonic() + 20
    while not Path(go).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    print(f"ran {name}", flush=True)
    if name == "die":
        os._exit(9)
    return int(code)

resident.run = run
resident.load = lambda items: print(f"{resident.LOADED}{items}", flush=True)
raise SystemExit(resident.serve())
"""
SELECTION = [{"kind": "cleanup", "model": "chosen", "data_dir": "fixture", "device": "CPU"}]
STRAY = b"Input #0, wav, from 'C:/library/source/original.wav':\n"


class Job:
    def __init__(self, worker, tmp_path, name, code=0):
        self.output, self.results = "", []
        self.go = tmp_path / f"{name}.go"
        worker.run([name, str(code), str(self.go)], self.read, self.done)

    def read(self, text):
        self.output += text

    def done(self, code, crashed):
        self.results.append((code, crashed))


@pytest.fixture(scope="module")
def app():
    existing = QCoreApplication.instance()
    if existing is not None:
        yield existing
        return
    application = QCoreApplication([])
    try:
        yield application
    finally:
        application.shutdown()  # Let later desktop tests create a QApplication.


@pytest.fixture
def worker(app, tmp_path, monkeypatch):
    script = tmp_path / "worker.py"
    script.write_text(WORKER)
    monkeypatch.setattr(
        "audio_transcriber.desktop_worker.worker_command",
        lambda args: (sys.executable, [str(script)]),
    )
    result = ResidentWorker()
    result.statuses = []
    result.status.connect(result.statuses.append)
    yield result
    result.stop()


def until(app, done, seconds=20.0):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    return done()


def settle(app, seconds=0.2):
    until(app, lambda: False, seconds)


@pytest.mark.parametrize(
    "stray,when",
    [
        (STRAY * 2, "before"),
        (STRAY * 2, "during"),
        (STRAY * 2, "between"),
        (b'{"sync": true}\n', "between"),
        (b"\xff\xfe\x00 bytes\n", "between"),
    ],
)
def test_stray_lines_never_complete_or_shift_a_job(app, worker, tmp_path, stray, when):
    worker.load([])
    if when == "before":
        worker.process.write(stray)
    first = Job(worker, tmp_path, "first", 1)
    if when == "during":
        settle(app)
    if when != "before":
        worker.process.write(stray)
    second = Job(worker, tmp_path, "second", 0)
    settle(app)
    assert not first.results and not second.results  # Neither was allowed to finish yet.
    first.go.touch()
    assert until(app, lambda: first.results)
    settle(app)
    assert not second.results
    second.go.touch()
    assert until(app, lambda: second.results)
    third = Job(worker, tmp_path, "third", 3)  # Later requests are not shifted either.
    settle(app)
    assert not third.results
    third.go.touch()
    assert until(app, lambda: third.results and not worker.pending)
    jobs = (first, second, third)
    assert [job.results for job in jobs] == [[(1, False)], [(0, False)], [(3, False)]]
    assert [job.output.strip() for job in jobs] == ["ran first", "ran second", "ran third"]


@pytest.mark.parametrize("queued", [0, 1])
def test_a_job_whose_line_was_damaged_fails_instead_of_hanging(app, worker, tmp_path, queued):
    worker.load([])
    running = Job(worker, tmp_path, "running")
    worker.process.write(STRAY.rstrip())  # No line ending: the next request joins this line.
    damaged = Job(worker, tmp_path, "damaged")
    later = [Job(worker, tmp_path, f"later{i}") for i in range(queued)]
    for job in (running, damaged, *later):
        job.go.touch()
    assert until(app, lambda: damaged.results and not worker.pending)
    assert running.results == [(0, False)]
    assert damaged.results == [(1, False)]
    assert damaged.output == "error: the job did not reach the model process; try again\n"
    assert [job.results for job in later] == [[(0, False)]] * queued
    assert [job.output.strip() for job in later] == [f"ran later{i}" for i in range(queued)]


def test_a_request_split_by_a_stray_line_fails_once(app, worker, tmp_path):
    worker.load([])
    assert until(app, lambda: worker.running and not worker.pending)
    process = worker.process

    class SplitOnce:
        def write(self, data):
            worker.process = process
            process.write(data[:20] + STRAY + data[20:])
            return len(data)

        def __getattr__(self, name):
            return getattr(process, name)

    worker.process = SplitOnce()
    damaged = Job(worker, tmp_path, "damaged")
    damaged.go.touch()
    assert until(app, lambda: damaged.results and not worker.pending)
    assert damaged.results == [(1, False)]
    after = Job(worker, tmp_path, "after")
    after.go.touch()
    assert until(app, lambda: after.results)
    assert after.results == [(0, False)]


def test_a_damaged_load_is_sent_again(app, worker):
    worker.load([])
    assert until(app, lambda: worker.running and not worker.pending)
    del worker.statuses[:]
    worker.process.write(STRAY.rstrip())
    worker.load(SELECTION)
    assert until(app, lambda: worker.statuses and not worker.pending)
    assert worker.statuses == [f"Loaded {SELECTION}."]
    worker.load(SELECTION)  # Already loaded: nothing to send.
    assert not worker.pending
    worker.load(SELECTION, force=True)  # A job may have loaded another model on demand.
    assert until(app, lambda: not worker.pending)
    assert worker.statuses == [f"Loaded {SELECTION}."] * 2


def test_a_crash_still_fails_every_waiting_job_and_the_next_one_restarts(app, worker, tmp_path):
    worker.load(SELECTION)
    jobs = [Job(worker, tmp_path, name) for name in ("die", "waiting")]
    worker.process.write(STRAY)
    jobs[0].go.touch()
    assert until(app, lambda: all(job.results for job in jobs))
    assert [job.results for job in jobs] == [[(9, True)], [(9, True)]]
    assert "stopped unexpectedly (exit 9)" in jobs[1].output
    after = Job(worker, tmp_path, "after")
    after.go.touch()
    assert until(app, lambda: after.results)
    assert after.results == [(0, False)] and after.output.strip() == "ran after"
    assert worker.statuses == [f"Loaded {SELECTION}."] * 2


def test_stopping_works_with_trailing_garbage(app, worker, tmp_path):
    job = Job(worker, tmp_path, "unused")
    job.go.touch()
    assert until(app, lambda: job.results)
    worker.process.write(STRAY.rstrip())
    worker.stop()
    assert not worker.running and not worker.pending
    assert worker.process.exitCode() == 0  # It exited by itself; it was not killed.
    assert job.results == [(0, False)]


def test_a_reply_to_another_request_does_not_finish_the_running_job(app, worker, tmp_path):
    job = Job(worker, tmp_path, "forge", 5)
    settle(app, 1)
    assert not job.results
    job.go.touch()
    assert until(app, lambda: job.results)
    assert job.results == [(5, False)]


def test_reading_again_from_a_finished_callback_keeps_the_order(worker):
    seen = []

    def replies(name, code):
        return f"{STARTED}{name}\n{name} output\n{DONE}{name} {code}\n"

    def finished(name):
        def done(code, crashed):
            seen.append((name, code, crashed))
            if name == "a":  # As when the callback runs an event loop and more has arrived.
                worker.buffer += replies("c", 3).encode()
                worker._read()

        return done

    for name in "abc":
        worker.pending.append(Pending(name, {}, (seen.append, finished(name))))
    worker.buffer = (replies("a", 0) + replies("b", 2)).encode()
    worker._read()
    assert seen == [
        "a output\n",
        ("a", 0, False),
        "b output\n",
        ("b", 2, False),
        "c output\n",
        ("c", 3, False),
    ]
    assert not worker.pending and not worker.buffer


def test_output_before_start_and_a_wrong_completion_leave_the_job_pending(worker):
    seen = []
    worker.pending.append(Pending("job", {}, (seen.append, lambda *result: seen.append(result))))
    worker.buffer = f"stray output\n{DONE}job 0\n{STARTED}job\n{DONE}other 3\n".encode()
    worker._read()
    assert len(worker.pending) == 1
    assert not seen

    line = "ready é\n".encode()
    worker.buffer = line[:-2]
    worker._read()
    worker.buffer += line[-2:] + f"{DONE}job -1\n".encode()
    worker._read()
    assert seen == ["ready é\n", (-1, False)]
    assert not worker.pending


def test_a_restart_frees_the_process_and_runs_what_was_asked_meanwhile(app, worker, tmp_path):
    worker.load(SELECTION)
    assert until(app, lambda: worker.statuses and not worker.pending)
    old = worker.process.processId()
    between = []
    assert worker.restart(lambda: between.append(worker.running))
    queued = Job(worker, tmp_path, "queued")  # Asked for while the old process exits.
    assert worker.waiting
    speech_only = [{**SELECTION[0], "kind": "speech"}]
    worker.load(speech_only)  # The new process loads the latest selection.
    queued.go.touch()
    assert until(app, lambda: queued.results)
    assert between == [False]  # Ran once the old process had exited.
    assert queued.results == [(0, False)] and queued.output.strip() == "ran queued"
    assert worker.process.processId() != old
    assert worker.statuses == [f"Loaded {SELECTION}.", f"Loaded {speech_only}."]


def test_a_restart_waits_for_running_jobs(app, worker, tmp_path):
    running = Job(worker, tmp_path, "running")
    assert not worker.restart()
    running.go.touch()
    assert until(app, lambda: running.results)
    assert worker.restart()
    assert until(app, lambda: not worker.restarting and worker.running)


def test_idle_retirement_waits_for_done_and_wakes_for_a_job_queued_during_exit(
    app, worker, tmp_path
):
    worker.idle_timer.setInterval(80)
    worker.load(SELECTION)
    running = Job(worker, tmp_path, "running")
    settle(app)
    assert worker.running and not worker.restarting and not running.results
    running.go.touch()
    assert until(app, lambda: running.results and not worker.running and not worker.restarting)
    assert running.results == [(0, False)]
    assert worker.process.exitCode() == 0

    new_selection = [{**SELECTION[0], "model": "another"}]
    worker.load(new_selection, force=True)
    settle(app)
    assert not worker.running and worker.selection == new_selection

    resumed = Job(worker, tmp_path, "resumed")
    assert until(app, lambda: worker.active is not None)
    old = worker.process.processId()
    queued = []

    def queue_on_exit():
        worker.idle_timer.timeout.disconnect(queue_on_exit)
        assert worker.restarting
        job = Job(worker, tmp_path, "queued")
        assert worker.waiting
        queued.append(job)
        job.go.touch()

    worker.idle_timer.timeout.connect(queue_on_exit)
    resumed.go.touch()
    assert until(app, lambda: queued and queued[0].results)
    assert resumed.results == [(0, False)]
    assert queued[0].results == [(0, False)] and queued[0].output.strip() == "ran queued"
    assert worker.process.processId() != old
    assert worker.statuses == [f"Loaded {SELECTION}."]
