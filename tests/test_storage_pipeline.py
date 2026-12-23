from __future__ import annotations

import json
from pathlib import Path

import pytest

from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.models import Segment, Session
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore, safe_child


def test_saved_layers_cannot_be_replaced(tmp_path: Path, silent_wav: Path) -> None:
    store = SessionStore(tmp_path / "data")
    engine = MockSpeechEngine([Segment(0, 1, "um hello hello")])
    options = BatchOptions(model_id="mock", requested_device="CPU")
    session = BatchRunner(store, lambda device: engine, [], options).run_new(silent_wav)
    assert session.status == "ready"
    folder = store.session_dir(session.id)
    raw = json.loads((folder / "raw-transcript.json").read_text())
    balanced = json.loads((folder / "balanced-transcript.json").read_text())
    assert raw["segments"][0]["text"] == "um hello hello"
    assert balanced["segments"][0]["text"] == "Hello."
    with pytest.raises(FileExistsError):
        store.save_transcript(session.id, "raw", engine.transcribe(silent_wav))


def test_recovery_and_path_safety(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    session = Session("recover", "Test", "processing", "source.wav")
    store.create(session)
    assert store.recover_interrupted() == ["recover"]
    with pytest.raises(ValueError):
        safe_child(tmp_path, "../escape")


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"{not json",
        b"\xff\xfe",
        b"[]",
        b"null",
        b"{}",
        b'{"status": ["processing"], "id": "a"}',
        b'{"status": "processing"}',
    ],
)
def test_recovery_skips_a_malformed_record(tmp_path: Path, bad: bytes) -> None:
    store = SessionStore(tmp_path)
    for session_id, status in (("a", "ready"), ("b", "processing"), ("c", "ready")):
        store.create(Session(session_id, "Test", status, "source.wav"))
    damaged = store.session_dir("a") / "session.json"
    damaged.write_bytes(bad)
    untouched = (store.session_dir("c") / "session.json").read_bytes()
    assert store.recover_interrupted() == ["b"]
    assert store.load_session("b").status == "interrupted"
    assert damaged.read_bytes() == bad
    assert (store.session_dir("c") / "session.json").read_bytes() == untouched
