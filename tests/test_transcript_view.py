"""Tests for pop-out transcript view, collapsible library, zoom UI, and safe geometry."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QSystemTrayIcon  # noqa: E402

from audio_transcriber import desktop_widgets  # noqa: E402
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import (  # noqa: E402
    DEFAULT_TEXT_SIZE,
    VERSION_TABS,
    LectureWindow,
)
from audio_transcriber.editing import save_segment_edit  # noqa: E402
from audio_transcriber.models import InferenceProvenance, Segment, Session, Transcript  # noqa: E402
from audio_transcriber.storage import SCHEMA_VERSION, SessionStore, atomic_json  # noqa: E402
from audio_transcriber.versions import load_user_text  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _provenance(model: str = "synthetic") -> InferenceProvenance:
    return InferenceProvenance(
        engine="synthetic",
        model=model,
        requested_device="CPU",
        actual_device="CPU",
    )


def _write_derived(
    store: SessionStore,
    session_id: str,
    layer: str,
    text: str,
    transformation: dict[str, object],
) -> None:
    atomic_json(
        store.session_dir(session_id) / f"{layer}-transcript.json",
        {
            "schema_version": SCHEMA_VERSION,
            "created_at": datetime.now(UTC).isoformat(),
            "provenance": _provenance("cleanup-mock").__dict__,
            "segments": [Segment(start=0.0, end=3.0, text=text).__dict__],
            "transformation": transformation,
        },
    )


def _create_synthetic_lecture(
    store: SessionStore,
    session_id: str,
    title: str,
    *,
    with_words: bool = True,
    with_edited: bool = False,
    with_ai: bool = True,
    with_notes: bool = True,
    with_summary: bool = True,
) -> Session:
    raw_segments = (
        Segment(start=0.0, end=1.5, text="First synthetic sentence."),
        Segment(start=1.5, end=3.0, text="Second synthetic sentence."),
    )
    session = Session(
        id=session_id,
        title=title,
        status="ready",
        source_audio=f"{title}.wav",
        created_at=datetime.now(UTC).isoformat(),
        diagnostics={
            "model_id": "mock",
            "actual_device": "CPU",
            "custom_words_applied": with_words,
        },
    )
    store.create(session)
    store.save_transcript(
        session_id,
        "raw",
        Transcript(
            segments=raw_segments,
            provenance=_provenance("mock"),
        ),
    )
    if with_words:
        balanced_segments = (
            Segment(start=0.0, end=1.5, text="First custom word sentence."),
            Segment(start=1.5, end=3.0, text="Second synthetic sentence."),
        )
        store.save_transcript(
            session_id,
            "balanced",
            Transcript(
                segments=balanced_segments,
                provenance=_provenance("mock"),
            ),
        )
    if with_edited:
        save_segment_edit(
            store,
            session_id,
            0,
            "First edited sentence.",
            False,
            base_layer="raw",
            expected_revision=None,
        )
    if with_ai:
        _write_derived(
            store,
            session_id,
            "ai",
            "Cleaned transcript text.",
            {"revision_id": "ai-rev-1", "style": "medium", "source_layer": "raw"},
        )
    if with_notes:
        _write_derived(
            store,
            session_id,
            "formatted",
            "## Key Points\n\nFirst synthetic sentence.",
            {"revision_id": "fmt-rev-1", "style": "mixed", "source_layer": "ai"},
        )
    if with_summary:
        _write_derived(
            store,
            session_id,
            "summary",
            "- First synthetic sentence.",
            {"revision_id": "sum-rev-1", "style": "mixed", "source_layer": "ai"},
        )
    return store.load_session(session_id)


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "models").mkdir()
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    result.model.addItem("Test fixture", "mock")
    result.model.setCurrentIndex(result.model.findData("mock"))
    select(result.cleanup_style, "off")
    result.format_style.setCurrentIndex(result.format_style.findData("off"))
    result.background_enabled = False
    yield result
    result.dirty = False
    result.close()


def test_detached_view_allows_narrow_main_window_without_overlapping_controls(app, window):
    _create_synthetic_lecture(window.store, "lec-compact", "Compact")
    window.refresh()
    window.show()
    window.pop_out_text_view()
    for _ in range(3):
        app.processEvents()
    controls = [
        window.import_button,
        window.link_button,
        window.dictation_button,
        *window.mode_buttons.values(),
        window.redo_button,
        window.manage_models_button,
        window.library_toggle_button,
    ]
    for width in (640, 1400, 640):
        window.resize(width, 440)
        for _ in range(3):
            app.processEvents()
        assert window.width() == width
        for index, button in enumerate(controls):
            assert button.isVisible()
            rect = button.geometry()
            assert window.centralWidget().rect().contains(rect)
            assert rect.width() >= button.minimumSizeHint().width()
            assert not any(rect.intersects(other.geometry()) for other in controls[:index])
            if window.cleanup_hint.isVisible():
                assert not rect.intersects(window.cleanup_hint.geometry())
    window.dock_text_view()
    app.processEvents()
    assert window.transcript.isVisible()


def test_export_freezes_layer_and_contents_before_save_dialog(window, tmp_path, monkeypatch):
    session = _create_synthetic_lecture(window.store, "lec-exports", "Exports")
    window.refresh()
    window._show_layer("AI")
    window.transcript.setPlainText("Before the dialog.")
    destination = tmp_path / "selected.txt"

    def choose(*args):
        assert "Transcript (edited copy)" in args[2]
        window.transcript.setPlainText("A later edit.")
        assert window._save_edits()
        window._show_layer("Formatted")
        return str(destination), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.export_as("text")
    assert destination.read_text().strip() == "Before the dialog."
    assert "A later edit." in load_user_text(window.store, session.id, "ai").text


def test_undo_preserves_pending_typing_and_blocks_on_write_error(
    window, monkeypatch, keep_editing_drafts
):
    session = _create_synthetic_lecture(window.store, "lec-undo", "Undo")
    window.refresh()
    window._show_layer("AI")
    window.pop_out_text_view()
    original = window.transcript.toPlainText()
    window.transcript.setPlainText("First change.")
    assert window._save_edits()
    window.transcript.setPlainText("The latest correction.")
    assert window.save_timer.isActive()

    def no_space(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("audio_transcriber.desktop_ui.save_user_text", no_space)
        window.revert_button.click()
        assert window.dirty and window.saved_label.text() == "Not saved"
        assert window.transcript.toPlainText() == "The latest correction."
        assert keep_editing_drafts == ["Could not save your edits: disk full"]
    window.revert_button.click()
    assert not window.dirty and window.transcript.toPlainText() == original
    history = window.store.session_dir(session.id) / "ai-user-history"
    assert any(
        "The latest correction." in p.read_text(encoding="utf-8") for p in history.glob("*.json")
    )


def test_popout_fits_shown_frame_on_narrow_display(app, window, monkeypatch):
    _create_synthetic_lecture(window.store, "lec-small", "Small", with_edited=True)
    window.refresh()
    window.show()
    available = QRect(0, 0, 500, 620)
    screen = SimpleNamespace(availableGeometry=lambda: available)
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "screens", lambda: [screen])
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "primaryScreen", lambda: screen)
    window.pop_out_text_view()
    for _ in range(4):
        app.processEvents()
    assert available.contains(window.popout_window.frameGeometry())
    assert window.transcript.isVisible() and window.transcript.height() > 0
    assert not window.history_button.geometry().intersects(window.format_button.geometry())


def test_popout_and_dock_back_for_all_tabs_reuses_live_editor(app, window):
    _create_synthetic_lecture(
        window.store,
        "lec-all",
        "All Layers Lecture",
        with_words=True,
        with_edited=True,
        with_ai=True,
        with_notes=True,
        with_summary=True,
    )
    window.refresh()
    window.show()
    app.processEvents()

    live_editor = window.transcript
    live_player = window.player
    live_search = window.search

    for layer, label in VERSION_TABS.items():
        window._show_layer(layer)
        app.processEvents()
        assert window._layer() == layer
        assert not window.popout_button.isHidden()
        assert window.popout_button.isEnabled()
        assert window.popout_button.text() == "Pop out"

        window.popout_button.click()
        app.processEvents()

        assert window.popped_out
        assert window.popout_window is not None
        assert window.popout_window.isVisible()
        assert window.popout_window.parent() is None
        flags = window.popout_window.windowFlags()
        assert flags & Qt.WindowType.WindowMaximizeButtonHint
        assert label in window.popout_window.windowTitle()
        assert "All Layers Lecture" in window.popout_window.windowTitle()
        assert window.transcript is live_editor
        assert window.player is live_player
        assert window.search is live_search
        assert window.transcript.isVisibleTo(window.popout_window)
        assert window.viewer_host.currentWidget() is window.popout_placeholder
        assert window.popout_button.text() == "Dock back"
        assert window.dock_back_button.isVisibleTo(window)

        # Dock back via the button inside the pop-out window.
        window.popout_button.click()
        app.processEvents()
        assert not window.popped_out
        assert not window.popout_window.isVisible()
        assert window.transcript is live_editor
        assert window.transcript.isVisibleTo(window)
        assert window.viewer_host.currentWidget() is window.viewer_pane
        assert window.popout_button.text() == "Pop out"


def test_popout_available_when_only_original_exists_and_placeholder_dock_works(app, window):
    _create_synthetic_lecture(
        window.store,
        "lec-raw",
        "Raw Only",
        with_words=False,
        with_edited=False,
        with_ai=False,
        with_notes=False,
        with_summary=False,
    )
    window.refresh()
    window.show()
    app.processEvents()

    assert window._layer() == "Raw"
    assert window.version_tabs.isHidden()
    assert not window.popout_button.isHidden()
    assert window.popout_button.isEnabled()

    window.popout_button.click()
    app.processEvents()
    assert window.popped_out
    assert "Original" in window.popout_window.windowTitle()

    # Dock back via the main window placeholder button.
    window.dock_back_button.click()
    app.processEvents()
    assert not window.popped_out
    assert window.viewer_host.currentWidget() is window.viewer_pane


def test_closing_popout_window_docks_back_without_losing_pane_or_edits(app, window):
    _create_synthetic_lecture(
        window.store,
        "lec-edits",
        "Draft Lecture",
        with_words=False,
        with_edited=False,
        with_ai=True,
        with_notes=True,
        with_summary=False,
    )
    window.refresh()
    window._show_layer("Raw")
    window.show()
    app.processEvents()

    # Start typing an unsaved valid edit before popping out.
    cursor = QTextCursor(window.transcript.document().findBlockByNumber(0))
    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
    cursor.insertText(" unsaved-1")
    window.save_timer.stop()
    assert window.dirty

    window.popout_button.click()
    app.processEvents()
    assert window.popped_out
    assert "unsaved-1" in window.transcript.toPlainText()

    # Type an invalid multi-paragraph draft while popped out ("Not saved").
    end_cursor = window.transcript.textCursor()
    end_cursor.movePosition(QTextCursor.MoveOperation.End)
    end_cursor.insertBlock()
    end_cursor.insertText("Extra unaligned paragraph.")
    assert not window._save_edits()
    assert window.dirty and window.saved_label.text() == "Not saved"
    draft_text = window.transcript.toPlainText()

    # Switching processing mode in the main window must leave the detached draft alone.
    window.mode_buttons["dictation"].click()
    assert not window.processing
    assert window.dirty and window.transcript.toPlainText() == draft_text
    assert window.saved_label.text() == "Not saved"
    assert window.popped_out

    # Closing the pop-out window docks back and preserves the live pane and unsaved draft.
    window.popout_window.close()
    app.processEvents()
    assert not window.popped_out
    assert not window.popout_window.isVisible()
    assert window.viewer_host.currentWidget() is window.viewer_pane
    assert window.transcript.toPlainText() == draft_text
    assert window.dirty
    assert window.saved_label.text() == "Not saved"


def test_unsaved_draft_blocks_tab_lecture_and_app_close_while_popped_out(
    app, window, keep_editing_drafts
):
    _create_synthetic_lecture(
        window.store,
        "lec-one",
        "First Lecture",
        with_words=False,
        with_ai=True,
        with_notes=False,
        with_summary=False,
    )
    _create_synthetic_lecture(
        window.store,
        "lec-two",
        "Second Lecture",
        with_words=False,
        with_ai=True,
        with_notes=False,
        with_summary=False,
    )
    window.refresh()
    for row in range(window.library.count()):
        if window.library.item(row).data(Qt.ItemDataRole.UserRole) == "lec-one":
            window.library.setCurrentRow(row)
            break
    window._show_layer("Raw")
    window.show()
    window.pop_out_text_view()
    app.processEvents()

    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertBlock()
    cursor.insertText("Broken layout draft.")
    draft = window.transcript.toPlainText()
    assert not window._save_edits()

    # Switching tab, switching lecture, and closing the main window each ask what to
    # do with the draft; keeping on editing leaves everything in place.
    window.version_tabs.setCurrentIndex(1)
    assert window._layer() == "Raw"
    other_row = 1 - window.library.currentRow()
    window.library.setCurrentRow(other_row)
    assert window.selected_id() == "lec-one"
    assert not window.close()
    assert window.popped_out
    assert window.popout_window.isVisible()
    assert window.transcript.toPlainText() == draft
    assert len(keep_editing_drafts) == 3


def test_popout_preserves_readonly_playback_search_copy_export_history_and_layers(
    app, window, tmp_path, monkeypatch
):
    _create_synthetic_lecture(
        window.store,
        "lec-full",
        "Full Features",
        with_words=True,
        with_edited=True,
        with_ai=True,
        with_notes=True,
        with_summary=True,
    )
    window.refresh()
    window.show()
    window.pop_out_text_view()
    app.processEvents()

    # Read-only rules: Words is read-only; Original is read-only because Edited exists.
    window._show_layer("Balanced")
    assert window.transcript.isReadOnly()
    window._show_layer("Raw")
    assert window.transcript.isReadOnly()

    # Playback & timestamps in Edited.
    window._show_layer("Edited")
    assert not window.transcript.isReadOnly()
    seeks: list[float] = []
    window.player.seek = seeks.append
    window.cursor_segment = 0
    block2 = window.transcript.document().findBlockByNumber(2)
    window.transcript.setTextCursor(QTextCursor(block2))
    assert seeks == [1.5]
    assert window.history_button.isEnabled()

    # A summary reads as prose without play links; Notes keep theirs for Ctrl+Enter.
    window._show_layer("Summary")
    assert not window.transcript.isReadOnly()
    assert "▶" not in window.transcript.toPlainText()
    played: list[float] = []
    window.play_from = played.append  # type: ignore[method-assign]
    window.play_from_cursor()
    assert played == []
    window._show_layer("Formatted")
    window.transcript.moveCursor(QTextCursor.MoveOperation.End)
    window.play_from_cursor()
    assert len(played) == 1

    # Edit Notes while popped out, save, verify user copy and revert button.
    window._show_layer("Formatted")
    assert not window.transcript.isReadOnly()
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(" Added in popout.")
    assert window._save_edits()
    copy = load_user_text(window.store, "lec-full", "formatted")
    assert copy is not None and "Added in popout." in copy.text
    assert window.revert_button.isVisibleTo(window.popout_window)

    # Search inside popped-out window.
    window.search.setText("popout")
    window.find_text()
    assert window.transcript.textCursor().selectedText() == "popout"

    # Copy all & Export inside popped-out window.
    window.copy_all()
    assert "Added in popout." in QApplication.clipboard().text()
    exported_path = tmp_path / "exported.md"
    seen_parents = []

    def fake_save(parent, *_args):
        seen_parents.append(parent)
        return (str(exported_path), "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", fake_save)
    window.export_as("markdown")
    assert seen_parents == [window.popout_window]
    assert exported_path.is_file()

    # Revert edits while popped out.
    window.revert_edits()
    assert "Added in popout." not in window.transcript.toPlainText()


def test_zoom_discoverability_and_persistence(app, tmp_path):
    (tmp_path / "models").mkdir()
    win = LectureWindow(tmp_path / "library", tmp_path / "models")
    win.show()
    app.processEvents()

    assert win.text_size == DEFAULT_TEXT_SIZE
    assert win.zoom_reset_button.text() == "100%"
    assert win.zoom_out_button.isEnabled()
    assert win.zoom_in_button.isEnabled()

    win.zoom_in_button.click()
    assert win.text_size == DEFAULT_TEXT_SIZE + 1
    assert f"font-size: {DEFAULT_TEXT_SIZE + 1}px" in win.transcript.styleSheet()
    assert win.zoom_reset_button.text() != "100%"

    win.zoom_reset_button.click()
    assert win.text_size == DEFAULT_TEXT_SIZE
    assert win.zoom_reset_button.text() == "100%"

    # Zoom bounds via menu actions and wheel.
    win.set_text_size(32)
    assert not win.zoom_in_button.isEnabled()
    assert not win.zoom_in_action.isEnabled()
    win.set_text_size(10)
    assert not win.zoom_out_button.isEnabled()
    assert not win.zoom_out_action.isEnabled()

    win.transcript.zoom.emit(6)
    assert win.text_size == 16
    win.close()

    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    assert reopened.text_size == 16
    assert reopened.zoom_reset_button.text() == f"{round(16 * 100 / DEFAULT_TEXT_SIZE)}%"
    reopened.close()


def test_collapsible_library_expands_viewer_and_persists_split(app, tmp_path):
    (tmp_path / "models").mkdir()
    win = LectureWindow(tmp_path / "library", tmp_path / "models")
    win.resize(1000, 700)
    win.show()
    app.processEvents()

    win.split.setSizes([320, 640])
    app.processEvents()
    expanded_viewer_width = win.viewer_host.width()
    assert not win.library_collapsed
    assert not win.library_panel.isHidden()
    assert win.library_toggle_button.text() == "Hide library"

    win.library_toggle_button.click()
    app.processEvents()
    assert win.library_collapsed
    assert win.library_panel.isHidden()
    assert not win.library_action.isChecked()
    assert win.library_toggle_button.text() == "Show library"
    assert win.viewer_host.width() > expanded_viewer_width + 200

    # Persists collapsed state while keeping the prior expanded split width intact.
    win.close()
    saved = json.loads((tmp_path / "library" / "desktop-settings.json").read_text())
    assert saved["library_collapsed"] == "on"
    assert all(isinstance(v, str) for v in saved.values())

    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    reopened.show()
    app.processEvents()
    assert reopened.library_collapsed
    assert reopened.library_panel.isHidden()

    reopened.library_toggle_button.click()
    app.processEvents()
    assert not reopened.library_collapsed
    assert not reopened.library_panel.isHidden()
    assert reopened.split.sizes()[0] >= 260
    reopened.close()


def test_geometry_persistence_and_safe_restoration_across_screens_and_scales(
    app, tmp_path, monkeypatch
):
    (tmp_path / "models").mkdir()
    win = LectureWindow(tmp_path / "library", tmp_path / "models")
    _create_synthetic_lecture(win.store, "lec-geom", "Geometry Test", with_words=False)
    win.refresh()
    win.setGeometry(40, 50, 740, 520)
    win.show()
    win.pop_out_text_view()
    win.popout_window.setGeometry(60, 70, 680, 480)
    app.processEvents()
    win.close()

    saved = json.loads((tmp_path / "library" / "desktop-settings.json").read_text())
    assert saved.get("window_geometry")
    assert saved.get("popout_geometry")
    assert all(isinstance(v, str) for v in saved.values())

    # Simulate reopening on a smaller / high-DPI-scaled primary screen where saved
    # coordinates/sizes would otherwise overflow or be offscreen.
    small_avail = QRect(0, 0, 620, 460)
    fake_screen = SimpleNamespace(availableGeometry=lambda: small_avail)
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "screens", lambda: [fake_screen])
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "primaryScreen", lambda: fake_screen)
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "screenAt", lambda _pt: None)

    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    main_rect = reopened.geometry()
    assert small_avail.contains(main_rect)
    assert main_rect.width() <= small_avail.width()
    assert main_rect.height() <= small_avail.height()

    reopened.pop_out_text_view()
    pop_rect = reopened.popout_window.geometry()
    assert small_avail.contains(pop_rect)
    assert pop_rect.width() <= small_avail.width()
    assert pop_rect.height() <= small_avail.height()
    reopened.close()


def test_offscreen_maximized_geometry_relocates_to_valid_screen(app, tmp_path, monkeypatch):
    (tmp_path / "models").mkdir()
    win = LectureWindow(tmp_path / "library", tmp_path / "models")
    _create_synthetic_lecture(win.store, "lec-max", "Max Test", with_words=False)
    win.refresh()
    win.pop_out_text_view()
    win.popout_window.setGeometry(40, 40, 600, 440)
    win.popout_window.setWindowState(Qt.WindowState.WindowMaximized)
    app.processEvents()
    win.dock_text_view()  # Must remember popout geometry even after docking back.
    win.close()

    # Simulate an off-screen monitor layout where saved rect doesn't intersect primary.
    primary_avail = QRect(2000, 200, 800, 600)
    fake_screen = SimpleNamespace(availableGeometry=lambda: primary_avail)
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "screens", lambda: [fake_screen])
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "primaryScreen", lambda: fake_screen)
    monkeypatch.setattr(desktop_widgets.QGuiApplication, "screenAt", lambda _pt: None)

    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    assert primary_avail.intersects(reopened.geometry())
    reopened.pop_out_text_view()
    assert reopened.popout_window.windowState() & Qt.WindowState.WindowMaximized
    reopened.close()


def test_tray_hide_and_restore_preserves_popout_and_edits(app, window, monkeypatch):
    _create_synthetic_lecture(
        window.store,
        "lec-tray",
        "Tray Lecture",
        with_words=False,
        with_ai=True,
        with_notes=False,
        with_summary=False,
    )
    window.refresh()
    window.show()
    window.pop_out_text_view()
    app.processEvents()

    # Make an unsaved valid edit in the pop-out before minimizing to tray.
    window._show_layer("AI")
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(" tray-edit")
    window.save_timer.stop()
    assert window.dirty

    # Pretend tray is already active and hide to tray.
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    window.tray_preference = "on"
    window.dictation_tray = SimpleNamespace(refresh=lambda: None, close=lambda: None)
    monkeypatch.setattr(QMessageBox, "exec", lambda *a, **k: None)
    assert window._tray_close_requested()
    assert window.hidden_in_tray
    assert not window.isVisible()
    assert not window.popout_window.isVisible()
    assert window.popped_out  # State stays popped out while hidden in tray.

    # Valid edit was saved cleanly when hiding to tray.
    copy = load_user_text(window.store, "lec-tray", "ai")
    assert copy is not None and "tray-edit" in copy.text

    # Restoring from tray brings both windows back.
    window._bring_to_front()
    app.processEvents()
    assert not window.hidden_in_tray
    assert window.isVisible()
    assert window.popped_out
    assert window.popout_window.isVisible()
    assert "tray-edit" in window.transcript.toPlainText()
    window.dictation_tray = None


def test_switching_lectures_and_independent_resize_while_popped_out(app, window):
    from PySide6.QtGui import QShortcut

    _create_synthetic_lecture(
        window.store,
        "lec-alpha",
        "Alpha Lecture",
        with_words=False,
        with_ai=True,
        with_notes=False,
        with_summary=False,
    )
    _create_synthetic_lecture(
        window.store,
        "lec-beta",
        "Beta Lecture",
        with_words=True,
        with_ai=False,
        with_notes=False,
        with_summary=False,
    )
    window.refresh()
    window.resize(window.minimumSizeHint().width(), 440)
    window.show()
    window.pop_out_text_view()
    main_size_before = window.size()
    window.popout_window.resize(640, 560)
    app.processEvents()
    assert window.popout_window.size().width() == 640
    assert window.popout_window.size().height() == 560
    assert window.size() == main_size_before

    window.popout_window.resize(760, 520)
    app.processEvents()
    assert window.popout_window.size().width() == 760
    assert window.popout_window.size().height() == 520
    assert window.size() == main_size_before
    shortcuts = {sc.key().toString() for sc in window.popout_window.findChildren(QShortcut)}
    assert {"Ctrl+F", "F3", "Ctrl+Space", "Ctrl++", "Ctrl+-", "Ctrl+0"}.issubset(shortcuts)

    # Select each lecture explicitly and confirm pop-out updates without detaching.
    for row in range(window.library.count()):
        if window.library.item(row).data(Qt.ItemDataRole.UserRole) == "lec-alpha":
            window.library.setCurrentRow(row)
            break
    app.processEvents()
    assert window.popped_out
    assert "Alpha Lecture" in window.popout_window.windowTitle()

    for row in range(window.library.count()):
        if window.library.item(row).data(Qt.ItemDataRole.UserRole) == "lec-beta":
            window.library.setCurrentRow(row)
            break
    app.processEvents()
    assert window.popped_out
    assert "Beta Lecture" in window.popout_window.windowTitle()
    assert window._layer() == "Balanced"
    assert window.transcript.isReadOnly()

    # Docking back and popping out again preserves the pop-out size in the same session.
    remembered_size = window.popout_window.size()
    window.dock_text_view()
    app.processEvents()
    window.pop_out_text_view()
    app.processEvents()
    assert window.popout_window.size() == remembered_size


def test_damaged_view_settings_fall_back_safely(app, tmp_path):
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "desktop-settings.json").write_text(
        json.dumps(
            {
                "window_geometry": "not-valid-hex",
                "popout_geometry": "zzz",
                "library_split": "bad",
                "library_collapsed": "unexpected",
                "text_size": "not-a-number",
            }
        ),
        encoding="utf-8",
    )
    win = LectureWindow(lib, tmp_path / "models")
    _create_synthetic_lecture(win.store, "lec-safe", "Safe Fallback", with_words=False)
    win.refresh()
    assert win.text_size == DEFAULT_TEXT_SIZE
    assert not win.library_collapsed
    win.pop_out_text_view()
    assert win.popout_window.width() >= 480
    assert win.popout_window.height() >= 340
    win.close()


def test_new_dictation_and_library_tabs_preserve_unsaved_lecture(app, window):
    _create_synthetic_lecture(window.store, "draft", "Draft lecture", with_words=False)
    window.refresh()
    window._show_layer("Raw")
    window.show()
    app.processEvents()
    cursor = QTextCursor(window.transcript.document().findBlockByNumber(0))
    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
    cursor.insertText(" unsaved lecture edit")
    window.save_timer.stop()
    original = window.transcript.toPlainText()
    assert window.dirty

    d = window._get_dictation()
    d.history.save({"id": "take", "text": "dictated words", "created_at": "2026-12-30T12:00:00Z"})
    d._refresh_history()
    d.ident = "take"
    d._mark_insertion("skipped")
    assert d.history.records()[0]["insertion"] == "Not typed"
    assert window.library_tabs.currentIndex() == 0
    window.library_tabs.setCurrentIndex(1)
    assert d.text.toPlainText() == "dictated words"
    window.library_tabs.setCurrentIndex(0)
    assert window.dirty and window.transcript.toPlainText() == original
