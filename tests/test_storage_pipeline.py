from __future__ import annotations

import json
from pathlib import Path

import pytest

from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.models import Segment, Session
from audio_transcriber.pipeline import run_lecture
from audio_transcriber.storage import SessionStore, safe_child


def test_atomic_layers_and_recovery(tmp_path: Path, silent_wav: Path) -> None:
    store = SessionStore(tmp_path / "data")
    session = Session("session-1", "Synthetic", "recording", "source.wav")
    store.create(session)
    result = run_lecture(
        session, store, MockSpeechEngine([Segment(0, 1, "um hello hello")]), silent_wav
    )
    assert result.status == "ready"
    raw = json.loads((tmp_path / "data/lectures/session-1/raw-transcript.json").read_text())
    balanced = json.loads(
        (tmp_path / "data/lectures/session-1/balanced-transcript.json").read_text()
    )
    assert raw["segments"][0]["text"] == "um hello hello"
    assert balanced["segments"][0]["text"] == "Hello."
    with pytest.raises(FileExistsError):
        run_lecture(session, store, MockSpeechEngine(), silent_wav)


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
