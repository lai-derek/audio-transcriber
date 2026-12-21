"""Damaged-file robustness checks (audit item 16)."""

from __future__ import annotations

import json
import os

import pytest

from audio_transcriber.checkpoint import CheckpointError, load_checkpoint
from audio_transcriber.editing import EditError, save_segment_edits
from audio_transcriber.export import prepare_export
from audio_transcriber.models import InferenceProvenance, Segment, Session, Transcript
from audio_transcriber.storage import SessionStore, atomic_json
from audio_transcriber.versions import saved_results

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _make_ready_store(tmp_path) -> SessionStore:
    store = SessionStore(tmp_path / "library")
    store.create(Session("lec1", "Lecture 1", "ready", "original.wav"))
    prov = InferenceProvenance("mock", "mock", "CPU", "CPU")
    store.save_transcript(
        "lec1",
        "raw",
        Transcript(
            (Segment(0.0, 1.0, "First sentence."), Segment(1.0, 2.0, "Second sentence.")),
            prov,
        ),
    )
    return store


@pytest.mark.parametrize(
    "transformation",
    [
        ["not", "a", "dict"],
        {"revision_id": "rev1", "style": "mixed", "source_layer": "raw", "blocks": [None]},
        {"revision_id": "rev1", "style": "mixed", "source_layer": "raw", "blocks": ["bad"]},
        {"revision_id": "rev1", "style": "mixed", "source_layer": "raw", "blocks": "bad"},
    ],
)
def test_damaged_transformation_in_ui_and_export_does_not_crash(tmp_path, transformation):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from audio_transcriber.desktop_ui import LectureWindow

    store = _make_ready_store(tmp_path)
    prov = InferenceProvenance("mock", "mock", "CPU", "CPU")
    atomic_json(
        store.session_dir("lec1") / "summary-transcript.json",
        {
            "schema_version": 1,
            "created_at": "2026-12-20T18:00:00+00:00",
            "provenance": prov.__dict__,
            "segments": [{"start": 0.0, "end": 1.0, "text": "Summary body."}],
            "transformation": transformation,
        },
    )
    # Export must handle damaged transformation without AttributeError.
    for fmt in ("text", "markdown", "json"):
        result = prepare_export(store, "lec1", "summary", fmt)
        assert result

    QApplication.instance() or QApplication([])
    (tmp_path / "models").mkdir(exist_ok=True)
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    try:
        window.refresh()
        window.active_id = "lec1"
        window.details.setText("Previous lecture details")
        window._show_layer("Summary")
        assert window.details.text() != "Previous lecture details"
        assert "Could not read transcript" in window.details.text()
    finally:
        window.dirty = False
        window.close()


@pytest.mark.parametrize("bad_blocks", [[None], ["bad"], "bad", 123])
def test_versions_saved_results_rejects_malformed_blocks(tmp_path, bad_blocks):
    store = _make_ready_store(tmp_path)
    prov = InferenceProvenance("mock", "mock", "CPU", "CPU")
    history = store.session_dir("lec1") / "ai-cleanup-history"
    history.mkdir(parents=True)
    atomic_json(
        history / "badrev.json",
        {
            "schema_version": 1,
            "created_at": "2026-12-20T18:00:00+00:00",
            "provenance": prov.__dict__,
            "segments": [{"start": 0.0, "end": 1.0, "text": "Cleaned."}],
            "transformation": {
                "revision_id": "badrev",
                "source_layer": "raw",
                "source_sha256": "",
                "prompt_version": "1",
                "created_at": "2026-12-20T18:00:00+00:00",
                "blocks": bad_blocks,
            },
        },
    )
    assert saved_results(store, "lec1", "ai") == []


def test_deeply_nested_session_json_does_not_crash_refresh(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from audio_transcriber.desktop_ui import LectureWindow

    store = _make_ready_store(tmp_path)
    nested = store.lectures / "deep"
    nested.mkdir()
    (nested / "session.json").write_text("[" * 50000 + "]" * 50000, encoding="utf-8")

    QApplication.instance() or QApplication([])
    (tmp_path / "models").mkdir(exist_ok=True)
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    try:
        window.refresh()
        assert "lec1" in window.sessions
        assert "deep" not in window.sessions
    finally:
        window.dirty = False
        window.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": 2, "session_id": "abc", "chunk_records": "bad"},
        {"schema_version": 2, "session_id": "abc", "chunk_records": [None]},
        {"schema_version": 2, "session_id": "abc", "completed_chunks": "bad"},
        {"schema_version": 2, "session_id": "abc", "segments": "bad"},
        {"schema_version": 2, "session_id": "abc", "total_chunks": "bad"},
    ],
)
def test_malformed_checkpoint_fields_raise_checkpoint_error(tmp_path, payload):
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(CheckpointError):
        load_checkpoint(path)


def test_refused_multiline_edit_leaves_no_orphan_revision_file(tmp_path):
    store = _make_ready_store(tmp_path)
    edits_dir = store.session_dir("lec1") / "edits"
    with pytest.raises(EditError):
        save_segment_edits(
            store,
            "lec1",
            [(0, "Valid change.", False), (99, "Out of range.", False)],
            base_layer="raw",
            expected_revision=None,
        )
    assert list(edits_dir.glob("*.json")) == []
