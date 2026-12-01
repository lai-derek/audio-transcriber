"""Deleted lectures go to a Trash, can be restored, and expire after 30 days."""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.models import Session
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore
from audio_transcriber.trash import (
    TRASH_DAYS,
    TrashError,
    empty_trash,
    list_trash,
    restore_lecture,
    trash_dir,
    trash_lecture,
)


@pytest.fixture
def ready(tmp_path, three_second_wav):
    store = SessionStore(tmp_path / "library")
    session = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    return store, session


def test_trash_and_restore_keep_the_lecture_intact(ready):
    store, session = ready
    files = sorted(p.name for p in store.session_dir(session.id).rglob("*"))
    entry = trash_lecture(store, session.id)
    assert entry.size_bytes > 0 and entry.title == session.title
    assert not (store.lectures / session.id).exists()
    assert [e.id for e in list_trash(store)] == [session.id]
    restore_lecture(store, session.id)
    assert sorted(p.name for p in store.session_dir(session.id).rglob("*")) == files
    assert list_trash(store) == []
    with pytest.raises(TrashError):
        restore_lecture(store, session.id)


def test_busy_lectures_are_refused(ready):
    store, session = ready
    session.status = "processing"
    store.save_session(session)
    with pytest.raises(TrashError, match="transcribed"):
        trash_lecture(store, session.id)
    assert store.session_dir(session.id).is_dir()


def test_only_expired_entries_are_emptied_unless_asked(ready, tmp_path, three_second_wav):
    store, old = ready
    recent = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    trash_lecture(store, old.id)
    trash_lecture(store, recent.id)
    record = trash_dir(store) / f"{old.id}.json"
    value = json.loads(record.read_text(encoding="utf-8"))
    value["deleted_at"] = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    record.write_text(json.dumps(value), encoding="utf-8")
    assert empty_trash(store) == 1
    assert [e.id for e in list_trash(store)] == [recent.id]
    assert empty_trash(store, None) == 1
    assert list_trash(store) == []
    assert list(trash_dir(store).iterdir()) == []


def trashed(store, session_id, deleted_at=None):
    """A lecture deleted now, last changed 40 days ago; `deleted_at` replaces its date."""
    folder = store.create(Session(session_id, session_id, "ready", "a.wav"))
    long_ago = time.time() - 40 * 86400
    for path in (folder / "session.json", folder):
        os.utime(path, (long_ago, long_ago))
    trash_lecture(store, session_id)
    record = trash_dir(store) / f"{session_id}.json"
    if deleted_at is not None:
        value = json.loads(record.read_text(encoding="utf-8"))
        record.write_text(json.dumps({**value, "deleted_at": deleted_at}), encoding="utf-8")
    return record


EXPIRED = (datetime.now(UTC) - timedelta(days=31)).isoformat()


@pytest.mark.parametrize("damage", [None, "", "[]", "[" * 100_000, "{}"], ids=range(5))
def test_missing_or_damaged_record_starts_a_new_30_days(tmp_path, damage):
    store = SessionStore(tmp_path / "library")
    record = trashed(store, "lec1")
    if damage is None:
        record.unlink()
    else:
        record.write_text(damage)
    trashed(store, "expired", EXPIRED)
    assert empty_trash(store) == 1  # Only the control.
    [entry] = list_trash(store)
    left = datetime.fromisoformat(entry.expires_at) - datetime.now(UTC)
    assert entry.title == "lec1"
    assert timedelta(days=TRASH_DAYS - 0.1) < left <= timedelta(days=TRASH_DAYS)
    value = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps({**value, "deleted_at": EXPIRED}))
    assert empty_trash(store) == 1  # The new record expires like any other.


def test_record_that_cannot_be_read_now_is_left_alone(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "library")
    record = trashed(store, "lec1")
    before = record.read_bytes()
    read = Path.read_text

    def locked(path, *args, **kwargs):
        if path == record:
            raise PermissionError(13, "in use by another process")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    assert empty_trash(store) == 0
    assert [e.expires_at for e in list_trash(store)] == [""]
    monkeypatch.undo()
    assert record.read_bytes() == before
    assert list_trash(store)[0].expires_at
    restore_lecture(store, "lec1")


@pytest.mark.parametrize(
    "value",
    [
        "yesterday",
        "2026-06-01",
        "2026-06-01T10:00:00",
        "1970-01-01T00:00:00+00:00",
        "0001-01-01T00:00:00+14:00",
        "9999-12-31T23:59:59+00:00",
        "FUTURE",
        5,
        False,
        [],
    ],
)
def test_bad_date_neither_expires_nor_blocks_other_entries(tmp_path, value):
    if value == "FUTURE":
        value = (datetime.now(UTC) + timedelta(days=400)).isoformat()
    store = SessionStore(tmp_path / "library")
    trashed(store, "bad", value)
    trashed(store, "expired", EXPIRED)
    trashed(store, "recent")
    assert all(e.expires_at for e in list_trash(store) if e.id != "bad")
    assert empty_trash(store) == 1
    assert sorted(e.id for e in list_trash(store)) == ["bad", "recent"]
    assert empty_trash(store) == 0
    restore_lecture(store, "bad")
    assert store.load_session("bad").title == "bad"


def test_null_date_starts_a_new_30_days(tmp_path):
    store = SessionStore(tmp_path / "library")
    record = trashed(store, "bad")
    value = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps({**value, "deleted_at": None}), encoding="utf-8")
    assert empty_trash(store) == 0 and list_trash(store)[0].expires_at


def test_folders_the_app_did_not_create_are_left_alone(tmp_path):
    store = SessionStore(tmp_path / "library")
    trashed(store, "expired", EXPIRED)
    long_ago = time.time() - 40 * 86400
    for name in ("lec1 - Copy", "notes", "lec1-copy"):
        folder = trash_dir(store) / name
        folder.mkdir()
        (folder / "session.json").write_text('{"id": "lec1"}')
        os.utime(folder, (long_ago, long_ago))
    copied = {"id": "lec1 - Copy", "deleted_at": EXPIRED}
    (trash_dir(store) / "lec1 - Copy.json").write_text(json.dumps(copied))
    assert [e.id for e in list_trash(store)] == ["expired"]
    assert empty_trash(store) == 1
    assert empty_trash(store, None) == 0
    assert len(list(trash_dir(store).iterdir())) == 4
    for name in ("lec1 - Copy", "notes", "../lectures", ""):
        with pytest.raises(TrashError):
            restore_lecture(store, name)


def test_an_earlier_record_does_not_date_a_later_deletion(tmp_path):
    store = SessionStore(tmp_path / "library")
    record = trashed(store, "lec1", EXPIRED)
    stale = record.read_text(encoding="utf-8")
    restore_lecture(store, "lec1")
    record.write_text(stale, encoding="utf-8")  # It could not be removed at the time.
    trash_lecture(store, "lec1")
    assert empty_trash(store) == 0 and list_trash(store)[0].deleted_at > EXPIRED
    restore_lecture(store, "lec1")
    record.write_text(stale, encoding="utf-8")
    other = trash_dir(store) / "mine.json"
    other.write_text('{"id": "other"}')
    empty_trash(store)
    assert not record.exists() and other.exists()


@pytest.mark.parametrize("status", ["recording", "processing"])
def test_stuck_lecture_can_be_deleted_but_one_changing_now_cannot(ready, status):
    store, session = ready
    session.status = status
    store.save_session(session)
    with pytest.raises(TrashError, match="transcribed"):
        trash_lecture(store, session.id)  # Perhaps another program is transcribing it.
    folder = store.session_dir(session.id)
    for path in (*folder.iterdir(), folder):
        os.utime(path, (time.time() - 3600,) * 2)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    trash_lecture(store, session.id)
    restore_lecture(store, session.id)
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
    store.save_session(session)
    trash_lecture(store, session.id, stopped=True)  # The window ran it and it ended.
