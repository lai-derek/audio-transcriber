"""A draft that cannot be saved (changed elsewhere, or a save that keeps failing) is
never a trap: the student can keep it as a file, copy it, or discard it and reload,
when the save fails, when switching recordings, on Undo my edits, and when closing."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402
from test_transcript_view import _create_synthetic_lecture  # noqa: E402

from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.editing import save_segment_edits  # noqa: E402
from audio_transcriber.versions import load_user_text, save_user_text  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")

LAYERS = ["Raw", "AI", "Formatted", "Summary"]
STORED = {"AI": "ai", "Formatted": "formatted", "Summary": "summary"}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "models").mkdir()
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    select(result.cleanup_style, "off")
    result.format_style.setCurrentIndex(result.format_style.findData("off"))
    result.background_enabled = False
    yield result
    result.dirty = False
    result.close()


def _choose(window, monkeypatch, *answers: str) -> list[str]:
    """Answer the draft dialog with `answers` in turn; returns the messages shown."""
    shown: list[str] = []
    queue = list(answers)

    def ask(message: str) -> str:
        shown.append(message)
        assert queue, f"unexpected draft dialog: {message}"
        return queue.pop(0)

    monkeypatch.setattr(window, "_ask_about_draft", ask)
    return shown


def _select(window, session_id: str) -> None:
    for row in range(window.library.count()):
        if window.library.item(row).data(Qt.ItemDataRole.UserRole) == session_id:
            window.library.setCurrentRow(row)
            return
    raise AssertionError(session_id)


def _conflict(window, layer: str) -> tuple[str, str]:
    """Type in `layer` of lec-one, then save another change to it from outside the window
    (as the command line would). Returns the draft and the other change."""
    for session_id, title in (("lec-one", "First"), ("lec-two", "Second")):
        _create_synthetic_lecture(window.store, session_id, title, with_words=False)
    window.refresh()
    _select(window, "lec-one")
    window._show_layer(layer)
    window.show()
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)
    window.transcript.insertPlainText(" My draft words.")
    assert window.dirty
    draft = window.transcript.toPlainText()
    if layer == "Raw":
        other = "Changed by the command line."
        save_segment_edits(
            window.store, "lec-one", [(0, other, False)], base_layer="raw", expected_revision=None
        )
    else:
        other = "Changed elsewhere."
        save_user_text(
            window.store,
            "lec-one",
            STORED[layer],
            other,
            None,
            based_on_revision=window.rendered_ai_rev,
        )
    assert not window._save_edits()
    assert window.dirty
    return draft, other


def _on_disk(window, layer: str) -> str:
    if layer == "Raw":
        edited = window.store.load_transcript("lec-one", "edited")
        return " ".join(segment.text for segment in edited.segments)
    copy = load_user_text(window.store, "lec-one", STORED[layer], based_on_revision=False)
    assert copy is not None
    return copy.text


@pytest.mark.parametrize("layer", LAYERS)
def test_keep_my_draft_as_a_file_then_switch_recordings(window, monkeypatch, tmp_path, layer):
    draft, other = _conflict(window, layer)
    target = tmp_path / "kept" / "draft.txt"
    target.parent.mkdir()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    shown = _choose(window, monkeypatch, "file")
    _select(window, "lec-two")
    assert window.selected_id() == "lec-two" and window.rendered[0] == "lec-two"
    assert shown and "changed elsewhere" in shown[0]
    kept = target.read_text(encoding="utf-8")
    assert "My draft words." in kept
    assert other in _on_disk(window, layer)  # The other change is not overwritten.
    assert not window.dirty


@pytest.mark.parametrize("layer", LAYERS)
def test_discard_my_draft_when_closing_the_window(window, monkeypatch, layer):
    _, other = _conflict(window, layer)
    _choose(window, monkeypatch, "discard")
    assert window.close()
    assert other in _on_disk(window, layer)
    assert "My draft words." not in _on_disk(window, layer)


@pytest.mark.parametrize("layer", LAYERS)
def test_copy_my_draft_and_keep_editing_then_reload(window, monkeypatch, layer):
    draft, other = _conflict(window, layer)
    _choose(window, monkeypatch, "copy", "stay")
    window._autosave()  # The pause after typing finds the conflict and asks once.
    assert "My draft words." in QApplication.clipboard().text()
    assert window.dirty and window.transcript.toPlainText() == draft
    _choose(window, monkeypatch)  # Not asked again while typing.
    window._autosave()
    _choose(window, monkeypatch, "stay")
    assert not window.close()  # Keep editing: the window stays, with the draft.
    assert window.transcript.toPlainText() == draft
    _choose(window, monkeypatch, "discard")
    _select(window, "lec-two")
    _select(window, "lec-one")
    window.refresh()  # As the app's periodic refresh would, after the outside change.
    window._show_layer("Edited" if layer == "Raw" else layer)  # Original edits go to Edited.
    assert other in window.transcript.toPlainText()
    assert "My draft words." not in window.transcript.toPlainText()


@pytest.mark.parametrize("layer", ["AI", "Formatted", "Summary"])
def test_undo_my_edits_after_a_conflict_offers_the_choices(window, monkeypatch, layer):
    _, other = _conflict(window, layer)
    _choose(window, monkeypatch, "discard")
    window.revert_edits()
    assert not window.dirty
    assert other in window.transcript.toPlainText()  # The other change shows, not undone.
    assert _on_disk(window, layer) == other


def test_a_save_that_keeps_failing_offers_the_choices(window, monkeypatch, tmp_path):
    _create_synthetic_lecture(window.store, "lec-one", "First", with_words=False)
    _create_synthetic_lecture(window.store, "lec-two", "Second", with_words=False)
    window.refresh()
    _select(window, "lec-one")
    window._show_layer("Summary")
    window.transcript.insertPlainText("Typed. ")

    def no_space(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("audio_transcriber.desktop_ui.save_user_text", no_space)
    assert not window._save_edits()
    _choose(window, monkeypatch)
    window._autosave()  # Not a conflict: typing goes on without a dialog.
    library_file = window.store.data_dir / "draft.md"
    choices = iter([(str(library_file), ""), (str(tmp_path / "draft.md"), "")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: next(choices))
    warnings: list[str] = []
    monkeypatch.setattr(
        "audio_transcriber.desktop_ui.QMessageBox.warning",
        lambda parent, title, text: warnings.append(text),
    )
    shown = _choose(window, monkeypatch, "file", "file")
    _select(window, "lec-two")
    assert "disk full" in shown[0]
    assert warnings and "library" in warnings[0]  # Never written into the library.
    assert not library_file.exists()
    assert "Typed." in (tmp_path / "draft.md").read_text(encoding="utf-8")
    assert window.selected_id() == "lec-two"
