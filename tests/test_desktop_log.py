"""The local crash and error log: rotation, redaction and the unclean-exit marker."""

from __future__ import annotations

import os
import sys
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from audio_transcriber import desktop_log  # noqa: E402
from audio_transcriber.desktop_log import (  # noqa: E402
    BACKUPS,
    FAULTS_NAME,
    LOG_NAME,
    MAX_BYTES,
    QT_MESSAGES_PER_MINUTE,
    QT_REPEATS,
    DesktopLog,
    QtMessages,
    event,
    redact,
)

PRIVATE = (
    "Thermodynamics week 3",  # A recording title.
    "the valves set the pressure",  # Transcript text.
    "example.com",  # An imported link.
    "Avery",  # A user folder.
)


@pytest.fixture
def opened(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *args: None)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    logs: list[DesktopLog] = []

    def start(qt: bool = False) -> DesktopLog:
        log = DesktopLog(tmp_path)
        log.start(qt=qt)
        logs.append(log)
        return log

    yield start
    for log in logs:
        log.close(clean=False)


def text(tmp_path) -> str:
    return (tmp_path / "logs" / LOG_NAME).read_text(encoding="utf-8")


def test_the_log_rotates_and_stays_a_few_megabytes(tmp_path, opened):
    opened()
    for number in range(6000):
        event("Line %d %s", number, "x" * 900)
    files = sorted((tmp_path / "logs").glob(LOG_NAME + "*"))
    assert [path.name for path in files] == [LOG_NAME, f"{LOG_NAME}.1", f"{LOG_NAME}.2"]
    assert len(files) == BACKUPS + 1
    assert all(path.stat().st_size <= MAX_BYTES for path in files)
    assert sum(path.stat().st_size for path in files) <= (BACKUPS + 1) * MAX_BYTES


def test_start_and_clean_exit_are_recorded_with_the_version(tmp_path, opened):
    from audio_transcriber import __version__

    log = opened()
    log.clean_exit(0)
    written = text(tmp_path)
    assert f"Start: Audio Transcriber {__version__}" in written
    assert "Clean exit, code 0" in written
    assert not (tmp_path / "logs" / "desktop.running").exists()
    assert not (tmp_path / "logs" / FAULTS_NAME).exists()


def test_a_session_that_never_exited_cleanly_is_reported_on_the_next_launch(tmp_path, opened):
    first = opened()
    assert first.running_marker.is_file()
    first.close(clean=False)  # As if the app was killed or crashed.
    second = opened()
    assert text(tmp_path).count("did not exit cleanly") == 1
    second.clean_exit(0)
    third = opened()
    third.clean_exit(0)
    assert text(tmp_path).count("did not exit cleanly") == 1


def test_a_hard_crash_is_copied_in_and_the_windows_com_notice_is_left_out(tmp_path, opened):
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / FAULTS_NAME).write_text(
        "Windows fatal exception: code 0x8001010d\n\nThread 0x1 (most recent call first):\n"
        '  File "desktop_ui.py", line 10 in harmless\n\n'
        "Windows fatal exception: access violation\n\nThread 0x2 (most recent call first):\n"
        '  File "desktop_reader.py", line 20 in crashed\n',
        encoding="utf-8",
    )
    log = opened()
    written = text(tmp_path)
    assert "previous session crashed" in written and "access violation" in written
    assert "crashed" in written and "0x8001010d" not in written and "harmless" not in written
    assert (folder / FAULTS_NAME).read_text(encoding="utf-8") == ""  # This session's.
    log.clean_exit(0)


def test_exceptions_keep_type_and_stack_but_never_their_message(tmp_path, opened):
    opened()

    def open_recording():
        raise FileNotFoundError(
            "C:\\Users\\Avery\\Thermodynamics week 3.wav: the valves set the pressure "
            "https://example.com/lecture"
        )

    try:
        try:
            open_recording()
        except FileNotFoundError as error:
            raise RuntimeError("Thermodynamics week 3 failed") from error
    except RuntimeError as error:
        sys.excepthook(type(error), error, error.__traceback__)

    def worker():
        raise ValueError("the valves set the pressure")

    thread = threading.Thread(target=worker, name="example.com")
    thread.start()
    thread.join()
    written = text(tmp_path)
    assert "Unhandled exception: RuntimeError (message withheld" in written
    assert "FileNotFoundError (message withheld" in written
    assert "test_desktop_log.py" in written and "in open_recording" in written
    assert "Unhandled exception in thread" in written and "ValueError" in written
    for secret in PRIVATE:
        assert secret not in written


def test_qt_messages_are_redacted_and_rate_limited(tmp_path, opened):
    from PySide6.QtCore import qWarning

    opened(qt=True)
    qWarning(
        "QFile::open: cannot open 'Thermodynamics week 3.wav' in C:\\Users\\Avery\\library "
        "or /home/Avery/library/x.json for https://example.com/watch?v=1"
    )
    written = text(tmp_path)
    assert "Qt warning" in written and "QFile::open: cannot open" in written
    for secret in PRIVATE:
        assert secret not in written

    now = [0.0]
    messages = QtMessages(clock=lambda: now[0])
    for number in range(QT_MESSAGES_PER_MINUTE + 20):
        messages.record("warning", "qt.widgets", f"distinct message {number}")
    for _ in range(QT_REPEATS + 10):
        messages.record("warning", "qt.widgets", "the same message again")
    now[0] = 61.0
    messages.record("warning", "qt.widgets", "after a minute")
    written = text(tmp_path)
    assert written.count("distinct message") == QT_MESSAGES_PER_MINUTE
    # 20 distinct messages and the 5 repeats allowed came after the minute's limit.
    assert "25 more messages in the last minute were not logged" in written
    assert "after a minute" in written


def test_redact_takes_out_links_paths_and_quoted_text():
    assert redact("load https://example.com/a?b=c failed") == "load <link>"
    assert redact('title "Thermodynamics week 3" missing') == 'title "…" missing'
    assert redact("at C:\\Users\\Avery\\x.wav now") == "at <path>"
    assert redact("at \\\\server\\share\\x.wav now") == "at <path>"
    assert redact("at /home/Avery/lib/x.json now") == "at <path>"
    assert redact("can't open file") == "can't open file"
    assert redact("QWidget::setMinimumSize: (300/200)") == "QWidget::setMinimumSize: (300/200)"
    assert len(redact("x" * 1000)) == 301


def test_help_menu_opens_the_log_folder(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from audio_transcriber import desktop_ui

    QApplication.instance() or QApplication([])
    (tmp_path / "models").mkdir()
    window = desktop_ui.LectureWindow(tmp_path / "library", tmp_path / "models")
    opened: list[str] = []
    monkeypatch.setattr(desktop_ui.QDesktopServices, "openUrl", lambda url: opened.append(url))
    actions = {
        action.text(): action
        for menu in window.menuBar().findChildren(desktop_ui.QMenu)
        for action in menu.actions()
    }
    actions["Open log folder"].trigger()
    assert opened and opened[0].toLocalFile().endswith("library/logs")
    assert (tmp_path / "library" / "logs").is_dir()
    window.close()
    assert desktop_log.log.propagate is False  # Nothing reaches other handlers.


# -- audit reproductions (item 11) ------------------------------------------------


@pytest.mark.parametrize(
    ("message", "sentinels"),
    [
        (
            r"cannot open C:\Users\Avery\My Lectures\Week 3 lecture.m4a",
            ("Avery", "My Lectures", "Week 3", "lecture.m4a"),
        ),
        (
            r"cannot open \\server\Avery Share\Week 3 lecture.m4a",
            ("server", "Avery", "Share", "Week 3", "lecture.m4a"),
        ),
        (
            "cannot open /home/Avery/My Lectures/Week 3 lecture.m4a",
            ("Avery", "My Lectures", "Week 3", "lecture.m4a"),
        ),
        (
            "load https://example.com/My Lectures/Week 3 lecture.m4a failed",
            ("example.com", "My Lectures", "Week 3", "lecture.m4a"),
        ),
        (
            "load file:///C:/Users/Avery/Week 3 lecture.m4a",
            ("Avery", "Week 3", "lecture.m4a"),
        ),
        (
            'cannot open "C:\\Users\\Avery\\Week 3 lecture.m4a',
            ("Avery", "Week 3", "lecture.m4a"),
        ),
        (
            "cannot open 'C:\\Users\\Avery\\Week 3 lecture.m4a",
            ("Avery", "Week 3", "lecture.m4a"),
        ),
        (
            "cannot open C:\\Users\\Avery\\Thermodynamics week 3",
            ("Avery", "Thermodynamics", "week 3"),
        ),
        (
            "cannot open /My Lectures/week 3.m4a for reading",
            ("My Lectures", "week 3", "m4a"),
        ),
        (
            "cannot open Lectures\\Week 3 lecture.m4a now",
            ("Lectures", "Week 3", "lecture.m4a"),
        ),
        (
            "moved .\\Sentinel Folder\\Secret Title.m4a",
            ("Sentinel Folder", "Secret Title"),
        ),
    ],
)
def test_redact_removes_paths_and_urls_with_spaces_and_unclosed_quotes(message, sentinels):
    cleaned = redact(message)
    for sentinel in sentinels:
        assert sentinel not in cleaned, f"{sentinel!r} leaked in {cleaned!r}"


def test_fault_handler_paths_are_reduced_to_filenames(tmp_path, opened):
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / FAULTS_NAME).write_text(
        "Windows fatal exception: access violation\n\n"
        "Thread 0x00001234 (most recent call first):\n"
        '  File "C:\\Users\\Avery\\My Lectures\\src\\audio_transcriber\\desktop_reader.py", '
        "line 20 in crashed\n"
        '  File "/home/Avery/Week 3/desktop_ui.py", line 10 in caller\n',
        encoding="utf-8",
    )
    opened()
    written = text(tmp_path)
    assert 'File "desktop_reader.py", line 20 in crashed' in written
    assert 'File "desktop_ui.py", line 10 in caller' in written
    for sentinel in ("Avery", "My Lectures", "Week 3"):
        assert sentinel not in written


def test_start_line_and_previous_session_report_survive_rotation(tmp_path, opened):
    first = opened()
    first.close(clean=False)
    opened()
    for number in range(6000):
        event("Line %d %s", number, "x" * 900)
    current = text(tmp_path)
    assert "Start: Audio Transcriber" in current
    assert "did not exit cleanly" in current


def test_qt_repeat_counter_is_bounded(tmp_path, opened):
    opened()
    messages = QtMessages(clock=lambda: 0.0)
    for number in range(2000):
        messages.record("warning", "qt.test", f"unique warning {number}")
    assert len(messages.repeats) <= desktop_log.QT_REPEAT_TRACK_LIMIT


def test_redact_keeps_ordinary_words_slashes_and_contractions():
    for text in (
        "can't open file; it isn't ready",
        "QWidget::setMinimumSize: (300/200)",
        "read and/or write 1 / 2 of the frames",
        "the model's output",
    ):
        assert redact(text) == text
