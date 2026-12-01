"""In-app Trash for deleted lectures.

Deleting moves the whole lecture folder, unchanged, into `trash/` beside a small
record. It can be restored for TRASH_DAYS; after that `empty_trash` removes it
for good. Nothing in the live library is ever removed automatically, and neither
is a trashed lecture whose deletion date is not known for certain or a folder the
app did not put here.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import stat
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .storage import SAFE_ID, SessionStore, atomic_json, remove_checkpoint, safe_child

TRASH_DAYS = 30
BUSY_STATUSES = {"recording", "processing"}
# A run saves its progress after each part (at most 30 seconds of audio). One unchanged for
# this long has stopped, even on a slow device that was still loading its model.
ACTIVE_MINUTES = 10
# The Trash did not exist before this, so an earlier deletion date is a wrong clock.
EARLIEST = datetime(2026, 1, 1, tzinfo=UTC)


class TrashError(Exception):
    pass


@dataclass(frozen=True)
class TrashedLecture:
    id: str
    title: str
    deleted_at: str  # ISO 8601, UTC; empty when it is not known for certain
    size_bytes: int

    @property
    def expires_at(self) -> str:
        if not self.deleted_at:
            return ""
        return (datetime.fromisoformat(self.deleted_at) + timedelta(days=TRASH_DAYS)).isoformat()


def trash_dir(store: SessionStore) -> Path:
    return store.data_dir / "trash"


def _folder_size(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def _move(source: Path, destination: Path) -> None:
    """Rename a folder; Windows may briefly deny it while a scanner reads a file."""
    for attempt in range(6):
        try:
            os.replace(source, destination)
            return
        except PermissionError as error:
            if attempt == 5:
                raise TrashError(
                    "a file in this lecture is in use; stop playback and any job using it, "
                    f"then try again ({error})"
                ) from error
            time.sleep(0.05 * 2**attempt)


def _minutes_unchanged(folder: Path) -> float:
    newest = max(p.stat().st_mtime for p in (folder, *folder.iterdir()))
    return abs(time.time() - newest) / 60


def trash_lecture(store: SessionStore, session_id: str, stopped: bool = False) -> TrashedLecture:
    """Move a lecture to the Trash; refused while it is being transcribed.

    `stopped`: the caller ran this transcription and knows it has ended. Otherwise an
    unfinished one may still be running elsewhere (the command line, or a model process
    that outlived the app). It keeps no file open between parts, so only recent changes
    show that it is.
    """
    folder = store.session_dir(session_id)
    session = store.load_session(session_id)
    if session.status in BUSY_STATUSES and not stopped:
        wait = ACTIVE_MINUTES - _minutes_unchanged(folder)
        if wait > 0:
            raise TrashError(
                "this lecture may still be being transcribed by another program; stop it "
                f"there, or try again in {math.ceil(wait)} minute(s)"
            )
    trash = trash_dir(store)
    trash.mkdir(parents=True, exist_ok=True)
    destination = safe_child(trash, session_id)
    if destination.exists():
        raise TrashError("a lecture with this id is already in the Trash")
    entry = TrashedLecture(
        session_id, session.title, datetime.now(UTC).isoformat(), _folder_size(folder)
    )
    record = trash / f"{session_id}.json"
    # The record is written first, so a moved folder always has one.
    atomic_json(record, {"schema_version": 1, **entry.__dict__})
    try:
        _move(folder, destination)
    except BaseException:
        _remove_record(record)
        raise
    return entry


def _remove_record(record: Path) -> None:
    try:
        remove_checkpoint(record)
    except OSError:
        pass  # empty_trash removes a record without a folder later.


def _read_object(path: Path) -> dict[str, Any] | None:
    """The JSON object in `path`, or None if missing or damaged (OSError: try again later)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError, RecursionError:
        return None
    return value if isinstance(value, dict) else None


def _utc(value: object) -> datetime | None:
    """A complete date and time; one without a time zone could be off by hours."""
    try:
        date = datetime.fromisoformat(value)  # type: ignore[arg-type]
        return date.astimezone(UTC) if date.tzinfo is not None else None
    except ValueError, TypeError, OverflowError:
        return None


def _entry(trash: Path, folder: Path) -> tuple[TrashedLecture, bool] | None:
    """One trashed lecture and whether its days must start again, or None for anything
    the app did not put here."""
    name = folder.name
    if not SAFE_ID.fullmatch(name) or folder.is_symlink() or folder.is_junction():
        return None
    if not folder.is_dir():
        return None
    path = trash / f"{name}.json"
    record, readable = None, True
    try:
        record = _read_object(path)
    except OSError:
        readable = False  # Perhaps a scanner is reading it; nothing is decided now.
    try:
        session = _read_object(folder / "session.json") or {}
    except OSError:
        session = {}
    if record is None and session.get("id") != name and not path.exists():
        return None
    record = record or {}
    ours = name in (record.get("id"), session.get("id"))
    deleted = _utc(record.get("deleted_at")) if record.get("id") == name else None
    if deleted is not None and deleted < EARLIEST:
        deleted = None
    # A date still to come means this clock or the one that wrote it is wrong. The record
    # is kept: starting again from a wrong clock could make the lecture expire early.
    future = deleted is not None and deleted > datetime.now(UTC) + timedelta(days=1)
    title = record.get("title") or session.get("title")
    size = record.get("size_bytes")
    if not isinstance(size, int) or not 0 <= size < 2**63:
        try:
            size = _folder_size(folder)
        except OSError:
            size = 0
    entry = TrashedLecture(
        name,
        title if isinstance(title, str) else name,
        "" if deleted is None or future else deleted.isoformat(),
        size,
    )
    return entry, readable and ours and deleted is None


def _entries(store: SessionStore) -> list[tuple[TrashedLecture, bool]]:
    trash = trash_dir(store)
    if not trash.is_dir():
        return []
    found = []
    for folder in trash.iterdir():
        try:
            entry = _entry(trash, folder)
        except OSError:
            continue
        if entry is not None:
            found.append(entry)
    return found


def list_trash(store: SessionStore) -> list[TrashedLecture]:
    """Trashed lectures, most recently deleted first."""
    entries = [entry for entry, _ in _entries(store)]
    return sorted(entries, key=lambda e: e.deleted_at, reverse=True)


def restore_lecture(store: SessionStore, session_id: str) -> None:
    trash = trash_dir(store)
    source = trash / session_id
    if not SAFE_ID.fullmatch(session_id) or _entry(trash, source) is None:
        raise TrashError("this lecture is no longer in the Trash")
    store.lectures.mkdir(parents=True, exist_ok=True)
    destination = safe_child(store.lectures, session_id)
    if destination.exists():
        raise TrashError("a lecture with the same id is already in the library")
    _move(source, destination)
    _remove_record(trash / f"{session_id}.json")


def _remove_readonly(function: object, path: str, _error: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)


def empty_trash(store: SessionStore, older_than_days: int | None = TRASH_DAYS) -> int:
    """Permanently remove trashed lectures (all of them when older_than_days is None).

    Returns how many were removed; one that cannot be removed now stays for next time.
    By age, one whose deletion date is not known stays, and its days start again now if
    its record is missing or damaged.
    """
    trash = trash_dir(store)
    now = datetime.now(UTC)
    removed = 0
    for entry, start_again in _entries(store):
        record = trash / f"{entry.id}.json"
        if older_than_days is not None:
            if start_again:
                fresh = {**entry.__dict__, "deleted_at": now.isoformat()}
                try:
                    atomic_json(record, {"schema_version": 1, **fresh})
                except OSError, ValueError:
                    pass  # Tried again next time.
                continue
            deleted = _utc(entry.deleted_at)
            if deleted is None or now - deleted < timedelta(days=older_than_days):
                continue
        try:
            shutil.rmtree(safe_child(trash, entry.id), onexc=_remove_readonly)
        except OSError:
            continue
        _remove_record(record)
        removed += 1
    _remove_stale_records(trash)
    return removed


def _remove_stale_records(trash: Path) -> None:
    """Drop records whose folder is gone, so none can date a later deletion."""
    for path in trash.glob("*.json"):
        try:
            record = _read_object(path) or {}
            if record.get("id") == path.stem and not (trash / path.stem).exists():
                path.unlink()
        except OSError:
            continue
