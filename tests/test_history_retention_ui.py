"""Settings → Storage → Delete old versions and edit history after, in the window: the
setting, its confirmation, start-up runs, and what the student sees afterwards."""

from __future__ import annotations

import json
import os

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
    open_window, library, clock, monkeypatch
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
    assert len(asked) == 1 and dialog.history_choice.currentText() == "Never"
    assert window.history_days is None and plan_cleanup(store, 30).items == plan.items

    asked = _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    before = history_size(store)
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(30))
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
    assert asked == [] and window.history_days == 90
    dialog.history_choice.setCurrentIndex(dialog.history_choice.findData(7))
    assert len(asked) == 1 and "Nothing is old enough to delete now." in asked[0]
    dialog.history_choice.setCurrentIndex(0)
    assert window.history_days is None


def test_a_saved_period_runs_at_start_up(open_window, library, clock):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    library.joinpath("desktop-settings.json").write_text(
        json.dumps({"history_days": "14"}), encoding="utf-8"
    )
    window = open_window()
    assert window.history_days == 14
    assert {r.revision_id for r in saved_results(store, "lec", "formatted")} == {"second"}
    assert window.history_prune_timer.isActive()
    assert window.history_prune_timer.interval() == 60 * 60 * 1000


@pytest.mark.parametrize("opened", [False, True])
def test_open_my_edited_copy_after_its_copy_was_deleted(open_window, library, clock, opened):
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
    result = window.prune_history()

    assert result.items == 2
    assert edited_revisions(store, "lec", "formatted") == []
    assert not window.other_copy_button.isVisibleTo(window)
    assert "edited an earlier" not in window.details.text()
    assert "My notes on the first version." not in window.transcript.toPlainText()
    assert window.rendered_ai_rev == "second"
    window.switch_edited_copy()  # A stale click does nothing.
    assert window.rendered_ai_rev == "second"
    assert "Could not" not in window.status.text()


def test_undo_my_edits_after_pruning(open_window, library, clock):
    store = SessionStore(library)
    _notes_with_an_older_copy(store, clock)
    clock(100)
    copy(store, "formatted", "My notes on the second version.", "second")
    window = open_window()
    window.history_days = 30
    assert window.prune_history().items == 2
    _select(window, "lec")
    window._show_layer("Formatted")
    assert window.showing_copy
    assert "My notes on the second version." in window.transcript.toPlainText()
    window.revert_edits()
    assert window.status.text().startswith("Showing the AI version again.")
    assert not window.showing_copy


def test_revision_history_says_older_revisions_were_removed(
    open_window, library, clock, monkeypatch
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
    window.prune_history()
    window.show_history()

    assert [r.revision for r in shown[1].records] == [third]
    assert not shown[1].trimmed_note.isHidden()
    assert "Could not" not in window.status.text()
    shown[1].show_revision(0)
    assert "Edit three." in shown[1].preview.toPlainText()
