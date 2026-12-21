"""Settings → Storage → Delete old versions and edit history after, in the window: the
setting, its confirmation, start-up runs, and what the student sees afterwards."""

from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
from test_history_retention import _edit, copy, make_lecture, version  # noqa: E402

from audio_transcriber import desktop_editing, desktop_storage, editing, versions  # noqa: E402
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_storage import storage_size  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.retention import history_size, plan_cleanup  # noqa: E402
from audio_transcriber.storage import SessionStore  # noqa: E402
from audio_transcriber.versions import edited_revisions, saved_results  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def clock(monkeypatch):
    from test_history_retention import ago

    stamp = {"value": ago(0)}
    monkeypatch.setattr(versions, "utc_now", lambda: stamp["value"])
    monkeypatch.setattr(editing, "utc_now", lambda: stamp["value"])

    def set_age(days: float) -> None:
        stamp["value"] = ago(days)

    return set_age


@pytest.fixture
def library(tmp_path):
    (tmp_path / "models").mkdir()
    return tmp_path / "library"


@pytest.fixture
def open_window(app, library):
    opened: list[LectureWindow] = []

    def make() -> LectureWindow:
        window = LectureWindow(library, library.parent / "models")
        select(window.cleanup_style, "off")
        window.format_style.setCurrentIndex(window.format_style.findData("off"))
        window.background_enabled = False
        opened.append(window)
        return window

    yield make
    for window in opened:
        window.dirty = False
        window.close()


def _select(window: LectureWindow, session_id: str) -> None:
    window.refresh()
    for row in range(window.library.count()):
        if window.library.item(row).data(Qt.ItemDataRole.UserRole) == session_id:
            window.library.setCurrentRow(row)
            return
    raise AssertionError(session_id)


def _notes_with_an_older_copy(store: SessionStore, clock) -> None:
    make_lecture(store)
    version(store, "formatted", "first", 200)
    clock(150)
    copy(store, "formatted", "My notes on the first version.", "first")
    version(store, "formatted", "second", 120, publish=True)


def _storage_dialog(window: LectureWindow, monkeypatch) -> desktop_storage.StorageDialog:
    shown: list[desktop_storage.StorageDialog] = []
    monkeypatch.setattr(desktop_storage.StorageDialog, "exec", lambda self: shown.append(self))
    window.show_storage()
    return shown[0]


def _finish(app, window: LectureWindow, dialog=None, timeout: float = 30.0) -> None:
    """Let the history pass (and the dialog's count) running off the window's thread
    finish and report back."""
    deadline = time.monotonic() + timeout
    while window.history_pass is not None or (dialog is not None and dialog.history_plan):
        assert time.monotonic() < deadline, "the history pass did not finish"
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()


def _prune(app, window: LectureWindow):
    window.prune_history()
    _finish(app, window)
    return window.history_result


def _answer(monkeypatch, answer: QMessageBox.StandardButton) -> list[str]:
    asked: list[str] = []

    def question(parent, title, text, *args):
        asked.append(text)
        return answer

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def test_existing_libraries_default_to_never(open_window, library, clock):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    before = history_size(store)
    window = open_window()
    assert window.history_days is None
    window.prune_history()
    assert history_size(store) == before
    window._save_settings()
    saved = json.loads((library / "desktop-settings.json").read_text(encoding="utf-8"))
    assert saved["history_days"] == "never"


def test_choosing_a_period_confirms_the_count_then_deletes_exactly_that(
    app, open_window, library, clock, monkeypatch
):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    clock(60)
    first = _edit(store, "Edit one.", None)
    clock(1)
    _edit(store, "Edit two.", first)
    window = open_window()
    dialog = _storage_dialog(window, monkeypatch)
    assert dialog.history_choice.currentText() == "Never"
    assert dialog.history_label.text() == storage_size(history_size(store))
    plan = plan_cleanup(store, 30)
    assert plan.items == 3  # The first notes, the copy of them, and one old edit.

    # No: nothing changes and the setting stays Never.
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(30))
    _finish(app, window, dialog)
    assert len(asked) == 1 and dialog.history_choice.currentText() == "Never"
    assert window.history_days is None and plan_cleanup(store, 30).items == plan.items

    asked = _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    before = history_size(store)
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(30))
    _finish(app, window, dialog)
    expected = f"{plan.items} saved versions and revisions ({storage_size(plan.size_bytes)})"
    assert len(asked) == 1 and expected in asked[0]
    assert "Always kept" in asked[0]
    assert before - history_size(store) == plan.size_bytes
    assert dialog.status.text() == f"Freed {storage_size(plan.size_bytes)}."
    assert dialog.history_label.text() == storage_size(history_size(store))
    assert window.history_days == 30
    saved = json.loads((library / "desktop-settings.json").read_text(encoding="utf-8"))
    assert saved["history_days"] == "30"

    # A longer period deletes less: no question. A shorter one asks again.
    asked.clear()
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(90))
    _finish(app, window, dialog)
    assert asked == [] and window.history_days == 90
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(7))
    _finish(app, window, dialog)
    assert len(asked) == 1 and "Nothing is old enough to delete now." in asked[0]
    dialog.history_choice.setCurrentIndex(0)
    _finish(app, window, dialog)
    assert window.history_days is None


def test_a_saved_period_runs_at_start_up(app, open_window, library, clock):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    library.joinpath("desktop-settings.json").write_text(
        json.dumps({"history_days": "14"}), encoding="utf-8"
    )
    window = open_window()
    assert window.history_days == 14
    _finish(app, window)  # It runs off the window's thread.
    assert {r.revision_id for r in saved_results(store, "lec", "formatted")} == {"second"}
    assert window.history_prune_timer.isActive()
    assert window.history_prune_timer.interval() == 60 * 60 * 1000


@pytest.mark.parametrize("opened", [False, True])
def test_open_my_edited_copy_after_its_copy_was_deleted(app, open_window, library, clock, opened):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    window = open_window()
    _select(window, "lec")
    window._show_layer("Formatted")
    window.show()
    assert window.other_copy_button.isVisibleTo(window)
    assert "edited an earlier" in window.details.text()
    if opened:
        window.other_copy_button.click()
        assert "My notes on the first version." in window.transcript.toPlainText()

    window.history_days = 30
    result = _prune(app, window)

    assert result.items == 2
    assert edited_revisions(store, "lec", "formatted") == []
    assert not window.other_copy_button.isVisibleTo(window)
    assert "edited an earlier" not in window.details.text()
    assert "My notes on the first version." not in window.transcript.toPlainText()
    assert window.rendered_ai_rev == "second"
    window.switch_edited_copy()  # A stale click does nothing.
    assert window.rendered_ai_rev == "second"
    assert "Could not" not in window.status.text()


def test_undo_my_edits_after_pruning(app, open_window, library, clock):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    clock(100)
    copy(store, "formatted", "My notes on the second version.", "second")
    window = open_window()
    window.history_days = 30
    assert _prune(app, window).items == 2
    _select(window, "lec")
    window._show_layer("Formatted")
    assert window.showing_copy
    assert "My notes on the second version." in window.transcript.toPlainText()
    window.revert_edits()
    assert window.status.text().startswith("Showing the AI version again.")
    assert not window.showing_copy


def test_revision_history_says_older_revisions_were_removed(
    app, open_window, library, clock, monkeypatch
):
    store = SessionStore(library)
    make_lecture(store)
    clock(60)
    first = _edit(store, "Edit one.", None)
    clock(50)
    second = _edit(store, "Edit two.", first)
    clock(1)
    third = _edit(store, "Edit three.", second)
    shown: list[desktop_editing.RevisionHistoryDialog] = []
    monkeypatch.setattr(
        desktop_editing.RevisionHistoryDialog, "exec", lambda self: shown.append(self)
    )
    window = open_window()
    _select(window, "lec")
    window.show_history()
    assert len(shown[0].records) == 3 and shown[0].trimmed_note.isHidden()

    window.history_days = 7
    _prune(app, window)
    window.show_history()

    assert [r.revision for r in shown[1].records] == [third]
    assert not shown[1].trimmed_note.isHidden()
    assert "Could not" not in window.status.text()
    shown[1].show_revision(0)
    assert "Edit three." in shown[1].preview.toPlainText()


# -- the pass runs off the window's thread --------------------------------------------


def _slow(monkeypatch, seconds: float, calls: list[str]):
    """A pass that takes `seconds`, stopping early when asked, as a big library would."""
    from audio_transcriber import desktop_history
    from audio_transcriber.retention import Cleanup

    running = [0]

    def work(store, days, skip, *, guard):
        running[0] += 1
        calls.append(f"start {running[0]}")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not guard.stopped:
            time.sleep(0.01)
        running[0] -= 1
        return Cleanup()

    monkeypatch.setattr(desktop_history, "clean_history", work)
    monkeypatch.setattr(desktop_history, "plan_cleanup", work)


def test_a_slow_pass_leaves_the_window_responsive(app, open_window, monkeypatch):
    from PySide6.QtCore import QTimer

    calls: list[str] = []
    _slow(monkeypatch, 1.0, calls)
    window = open_window()
    window.history_days = 30
    started = time.monotonic()
    window.prune_history()
    assert time.monotonic() - started < 0.2  # It returned at once.
    ticks: list[bool] = []
    QTimer.singleShot(20, lambda: ticks.append(window.history_pass is not None))
    deadline = time.monotonic() + 0.5
    while not ticks and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.002)
    assert ticks == [True]  # The window handled events while the pass ran.
    _finish(app, window)
    assert calls == ["start 1"]


def test_only_one_pass_runs_and_a_new_setting_gets_a_pass_of_its_own(app, open_window, monkeypatch):
    calls: list[str] = []
    _slow(monkeypatch, 0.3, calls)
    window = open_window()
    window.history_days = 30
    window.prune_history()
    first = window.history_pass
    results = []
    window.set_history_days(14, results.append)  # While the first pass runs.
    window.prune_history()
    assert window.history_pass is first
    _finish(app, window)
    assert calls == ["start 1", "start 1"]  # One after the other, never two at once.
    assert len(results) == 1  # Told once the pass with the new period has finished.


def test_closing_during_a_pass_stops_it_within_a_second(app, open_window, monkeypatch):
    calls: list[str] = []
    _slow(monkeypatch, 30.0, calls)
    window = open_window()
    window.history_days = 30
    window.prune_history()
    work = window.history_pass
    started = time.monotonic()
    window.close()
    assert time.monotonic() - started < 1.5
    assert work is not None and not work.running


def test_a_lecture_used_during_a_pass_is_left_alone(app, open_window, library, clock, monkeypatch):
    import threading

    from audio_transcriber import retention

    store = SessionStore(library)
    for session_id in ("lec", "lec2"):
        make_lecture(store, session_id)
        version(store, "formatted", "first", 200, session_id=session_id)
        version(store, "formatted", "second", 120, publish=True, session_id=session_id)
    reached, release = threading.Event(), threading.Event()
    original = retention._plan_lecture

    def planned(store, session_id, directory, cutoff, guard=None):
        if session_id == "lec":
            reached.set()
            release.wait(10)
        return original(store, session_id, directory, cutoff, guard)

    monkeypatch.setattr(retention, "_plan_lecture", planned)
    window = open_window()
    window.history_days = 30
    window.prune_history()
    assert reached.wait(10)
    window._claim_from_history("lec2")  # The student starts using it mid-pass.
    release.set()
    _finish(app, window)
    assert {r.revision_id for r in saved_results(store, "lec", "formatted")} == {"second"}
    assert {r.revision_id for r in saved_results(store, "lec2", "formatted")} == {
        "first",
        "second",
    }


def test_the_storage_dialog_counts_without_freezing_and_then_asks(app, open_window, monkeypatch):
    calls: list[str] = []
    _slow(monkeypatch, 0.3, calls)
    window = open_window()
    dialog = _storage_dialog(window, monkeypatch)
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(30))
    assert dialog.status.text() == "Working out what would be removed…"
    assert not dialog.history_choice.isEnabled() and asked == []
    _finish(app, window, dialog)
    assert len(asked) == 1 and "Nothing is old enough to delete now." in asked[0]
    assert dialog.history_choice.isEnabled()
    assert dialog.history_choice.currentText() == "Never" and window.history_days is None


def test_every_earlier_edited_copy_can_be_opened_and_still_deleted(
    app, open_window, library, clock, monkeypatch
):
    from audio_transcriber import desktop_ui

    store = SessionStore(library)
    make_lecture(store)
    # Three regenerations, each edited before the next one came.
    for number, age in ((1, 200), (2, 180), (3, 160)):
        version(store, "formatted", f"v{number}", age, publish=True)
        clock(age - 5)
        copy(store, "formatted", f"My notes on version {number}.", f"v{number}")
    version(store, "formatted", "v4", 140, publish=True)
    window = open_window()
    _select(window, "lec")
    window._show_layer("Formatted")
    window.show()
    assert window.other_copy_button.text() == "Open an earlier edited copy…"
    assert "You edited 3 earlier AI versions" in window.details.text()

    offered: list[list[str]] = []

    def pick(parent, title, label, items, current, editable):
        offered.append(list(items))
        return items[2], True  # The oldest copy.

    monkeypatch.setattr(desktop_ui.QInputDialog, "getItem", pick)
    window.other_copy_button.click()
    assert len(offered[0]) == 3
    assert all(
        item.startswith("Edited ") and "on the AI version from" in item for item in offered[0]
    )
    assert "My notes on version 1." in window.transcript.toPlainText()
    assert window.other_copy_button.text() == "Show the newer AI version"
    window.other_copy_button.click()
    assert "My notes on version" not in window.transcript.toPlainText()

    # Deleting history after a period still removes all three, and the list goes.
    window.history_days = 30
    result = _prune(app, window)
    assert edited_revisions(store, "lec", "formatted") == []
    assert result.items == 6  # Three old versions and the three copies on them.
    assert not window.other_copy_button.isVisibleTo(window)
