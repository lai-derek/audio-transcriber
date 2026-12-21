"""Optional deletion of old AI versions and edit history (Settings → Storage).

Off (Never) by default. With a period chosen, the app deletes each lecture's history
older than it at start-up and every hour:

- AI versions of Transcript, Notes, and Summary that are not current, by when each was
  made;
- the student's edited copy of such a version, by its last edit, together with it;
- superseded revisions of edited copies and of the Edited transcript.

Always kept, at any age: the current AI version of each layer and the edited copy over
it; the current Edited transcript and the revisions newer than the period; any version a
kept one was made from; recordings, the Original, and everything that is not history.
A lecture that is not finished, has a paused AI step, or has a job running (its job
lock) is left alone, as is the Trash. A damaged record, a link, or a date that is not
certain (no time zone, before the app existed, or in the future) is never deleted.

An index is updated, atomically, before the files it named are removed (`<layer>-user.json`
before the copies it lists, `edits/trimmed.json` before the revisions below it), so a
crash leaves files nothing points to, which the next run deletes. A file Windows will
not let go of now is tried again on the next run.

The app runs a pass off its window's thread with a PassGuard: the window can claim a
lecture the student starts using (it is then skipped, or the window waits the moment
it takes to finish that lecture), and stop the pass between lectures when it closes.
"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .ai_cleanup import CleanupError
from .editing import REVISION, TRIMMED, EditError, edit_history, edit_lock
from .storage import (
    SAFE_ID,
    LectureBusy,
    SessionStore,
    atomic_json,
    lecture_job,
    lecture_job_holder,
    remove_checkpoint,
)
from .trash import EARLIEST, _utc
from .versions import (
    HISTORY,
    _history_copy,
    _read_user_copy,
    _user_heads,
    drop_user_copies,
    saved_results,
)

RETENTION_DAYS = (7, 14, 30, 90)
# Markers of a paused or pending AI step, which may name the versions it works from.
PENDING = ("pending-ai.json", "pending-setup-ai.json")
_DAMAGED = (OSError, ValueError, TypeError, KeyError, RecursionError, CleanupError)


@dataclass(frozen=True)
class Cleanup:
    """What a run removed (or, for a plan, would remove now)."""

    items: int = 0
    size_bytes: int = 0
    failed: int = 0  # Could not be removed now; tried again on the next run.
    lectures: frozenset[str] = frozenset()  # Lectures with something removed.


class PassGuard:
    """Shared by the window (claim, stop) and the thread running a pass (enter, leave)."""

    def __init__(self, skip: Iterable[str] = ()) -> None:
        self._skip = set(skip)
        self._current: str | None = None
        self._changed = threading.Condition()
        self._stop = threading.Event()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()

    def claim(self, session_id: str, timeout: float = 2.0) -> bool:
        """Keep the pass away from `session_id` from now on. If it is working on that
        lecture now, wait until it is done (True), or give up after `timeout` (False)."""
        with self._changed:
            self._skip.add(session_id)
            return self._changed.wait_for(lambda: self._current != session_id, timeout)

    def enter(self, session_id: str) -> bool:
        with self._changed:
            if self._stop.is_set() or session_id in self._skip:
                return False
            self._current = session_id
            return True

    def leave(self) -> None:
        with self._changed:
            self._current = None
            self._changed.notify_all()


class _Stopped(Exception):
    """The pass was stopped before it changed the lecture it was planning."""


@dataclass
class _Plan:
    files: list[Path] = field(default_factory=list)
    copies: dict[str, set[str]] = field(default_factory=dict)  # layer: copies to unindex
    trim_at: str | None = None  # Where the Edited history will stop.


def parse_days(value: str) -> int | None:
    """A saved setting: a period from RETENTION_DAYS, or None for Never."""
    try:
        days = int(value)
    except ValueError:
        return None
    return days if days in RETENTION_DAYS else None


def _regular(path: Path) -> bool:
    """A plain file, never a link or junction (lstat does not follow it)."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _old(stamp: object, cutoff: datetime) -> bool:
    """Made before `cutoff`, by a date known for certain. A date from before the app
    existed, or without a time zone, may come from a wrong clock and is kept."""
    date = _utc(stamp)
    return date is not None and EARLIEST <= date < cutoff


def _history_folders(directory: Path) -> Iterator[Path]:
    for layer, folder in HISTORY.items():
        yield directory / folder
        yield directory / f"{layer}-user-history"
    yield directory / "edits"


def history_size(store: SessionStore) -> int:
    """Bytes the saved versions and edit history of every lecture use now."""
    total = 0
    if not store.lectures.is_dir() or _linked(store.lectures):
        return 0
    for directory in store.lectures.iterdir():
        if not SAFE_ID.fullmatch(directory.name) or _linked(directory) or not directory.is_dir():
            continue
        for folder in _history_folders(directory):
            if _linked(folder) or not folder.is_dir():
                continue
            for path in folder.glob("*.json"):
                if folder.name == "edits" and not REVISION.fullmatch(path.stem):
                    continue
                if _regular(path):
                    try:
                        total += path.lstat().st_size
                    except OSError:
                        continue
    return total


def _lectures(store: SessionStore, skip: Iterable[str]) -> Iterator[tuple[str, Path]]:
    """Finished lectures that no job holds and that have no AI step waiting."""
    skipped = set(skip)
    if not store.lectures.is_dir() or _linked(store.lectures):
        return
    for directory in sorted(store.lectures.iterdir()):
        session_id = directory.name
        if session_id in skipped or not SAFE_ID.fullmatch(session_id):
            continue
        if _linked(directory) or not directory.is_dir():
            continue
        try:
            session = store.load_session(session_id)
            if session.status != "ready":
                continue
            if any((directory / name).exists() for name in PENDING):
                continue
        except _DAMAGED:
            continue
        yield session_id, directory


def _add_source(required: dict[str, set[str]], layer: object, revision: object) -> None:
    if layer in ("ai", "edited") and isinstance(revision, str) and revision:
        required[str(layer)].add(revision)


def _plan_layer(
    store: SessionStore,
    session_id: str,
    directory: Path,
    layer: str,
    cutoff: datetime,
    required: dict[str, set[str]],
    plan: _Plan,
    hashes: dict[Path, str | None],
) -> None:
    """Add one layer's old versions and copies to `plan`; raises when the layer cannot
    be read safely (nothing of it is planned then). `hashes` is shared by the layers of
    one lecture so each file is hashed once."""
    history = directory / HISTORY[layer]
    index = directory / f"{layer}-user.json"
    copies = directory / f"{layer}-user-history"
    current_file = directory / f"{layer}-transcript.json"
    if any(_linked(path) for path in (history, index, copies, current_file)):
        raise ValueError("links are not followed")
    current_revision = None
    if current_file.exists():
        value = json.loads(current_file.read_text(encoding="utf-8"))
        info = value.get("transformation") or {}
        if not isinstance(info, dict):
            raise ValueError("unreadable current version")
        current_revision = info.get("revision_id")
        _add_source(required, info.get("source_layer"), info.get("source_revision_id"))
    results = {r.revision_id: r for r in saved_results(store, session_id, layer, hashes=hashes)}
    current = {r for r, result in results.items() if result.is_current or r == current_revision}
    heads: dict[str, str] = {}  # AI revision: the active copy over it
    edited: dict[str, str] = {}  # copy: its last edit
    if index.exists():
        indexed = _read_user_copy(index)
        heads = _user_heads(index)
        edited[str(indexed["revision_id"])] = str(indexed.get("created_at", ""))
        for copy in heads.values():
            if copy not in edited:
                try:
                    edited[copy] = str(_history_copy(index, layer, copy).get("created_at", ""))
                except _DAMAGED:
                    edited[copy] = ""  # Its age is not known, so it stays.
    keep = set(current) | (required[layer] if layer == "ai" else set())
    keep |= {r for r, result in results.items() if not _old(result.created_at, cutoff)}
    for base, copy in heads.items():
        if not _old(edited[copy], cutoff):
            keep.add(base)  # A copy edited within the period keeps its AI version.
    drop = set(results) - keep
    gone_heads = set()
    for base, copy in heads.items():
        if not base or not SAFE_ID.fullmatch(base) or base == current_revision or base in keep:
            continue
        if base in drop:
            gone_heads.add(copy)
        elif not (history / f"{base}.json").exists() and _old(edited[copy], cutoff):
            gone_heads.add(copy)  # Its AI version is already gone.
    for revision in sorted(drop):
        path = history / f"{revision}.json"
        if _regular(path):
            plan.files.append(path)
    for revision, result in results.items():
        if revision not in drop:
            _add_source(required, result.source_layer, result.source_revision_id)
    if gone_heads:
        plan.copies[layer] = gone_heads
    kept_heads = set(heads.values()) - gone_heads
    if not copies.is_dir():
        return
    for path in sorted(copies.glob("*.json")):
        name = path.stem
        if not SAFE_ID.fullmatch(name) or name in kept_heads or not _regular(path):
            continue
        if name in gone_heads:
            plan.files.append(path)
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["revision_id"] != name:
                continue
        except _DAMAGED:
            continue  # A damaged record is skipped, never deleted.
        if _old(record.get("created_at"), cutoff):
            plan.files.append(path)  # A superseded or undone copy.


def _plan_edits(
    store: SessionStore,
    session_id: str,
    directory: Path,
    cutoff: datetime,
    required: set[str],
    plan: _Plan,
) -> None:
    """Add superseded Edited revisions older than the period. The chain from the current
    revision is cut below the oldest revision kept, never in the middle."""
    edits = directory / "edits"
    if _linked(edits) or not edits.is_dir():
        return
    chain, _ = edit_history(store, session_id, bases={})  # Each base is read once.
    revisions = [record.revision for record in chain]
    # Keep everything down to the last revision that is not old (the current one always).
    last_kept = 0
    for position, record in enumerate(chain):
        if not _old(record.transcript.created_at, cutoff):
            last_kept = position
    removed_chain = set(revisions[last_kept + 1 :])
    if removed_chain:
        plan.trim_at = revisions[last_kept + 1]
    kept = set(revisions[: last_kept + 1]) | required
    in_chain = set(revisions)
    for path in sorted(edits.glob("*.json")):
        name = path.stem
        if not REVISION.fullmatch(name) or name in kept or not _regular(path):
            continue
        if name in removed_chain:
            plan.files.append(path)
            continue
        if name in in_chain:
            continue
        try:  # Not in the chain: an edit that was never published, or one cut earlier.
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["revision"] != name:
                continue
        except _DAMAGED:
            continue
        if _old(record.get("created_at"), cutoff):
            plan.files.append(path)


def _plan_lecture(
    store: SessionStore,
    session_id: str,
    directory: Path,
    cutoff: datetime,
    guard: PassGuard | None = None,
) -> _Plan:
    plan = _Plan()
    required: dict[str, set[str]] = {"ai": set(), "edited": set()}
    hashes: dict[Path, str | None] = {}
    known = True
    # Notes and Summary first: the AI versions they were made from are kept.
    for layer in ("formatted", "summary", "ai"):
        if guard is not None and guard.stopped:
            raise _Stopped
        if layer == "ai" and not known:
            return plan
        layer_plan = _Plan()
        try:
            _plan_layer(store, session_id, directory, layer, cutoff, required, layer_plan, hashes)
        except _DAMAGED:
            known = False  # What this layer was made from is not known: keep its sources.
            continue
        plan.files += layer_plan.files
        plan.copies.update(layer_plan.copies)
    if not known:
        return plan
    if guard is not None and guard.stopped:
        raise _Stopped
    edits_plan = _Plan()
    try:
        _plan_edits(store, session_id, directory, cutoff, required["edited"], edits_plan)
    except _DAMAGED:
        return plan
    plan.files += edits_plan.files
    plan.trim_at = edits_plan.trim_at
    return plan


def _cutoff(days: int, now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)) - timedelta(days=days)


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def plan_cleanup(
    store: SessionStore,
    days: int,
    skip: Iterable[str] = (),
    now: datetime | None = None,
    guard: PassGuard | None = None,
) -> Cleanup:
    """What clean_history would delete now, without changing anything. A stopped
    `guard` ends the count early."""
    cutoff = _cutoff(days, now)
    items = size = 0
    lectures = set()
    for session_id, directory in _lectures(store, skip):
        if guard is not None and not guard.enter(session_id):
            if guard.stopped:
                break
            continue
        try:
            if lecture_job_holder(directory) is not None:
                continue
            files = _plan_lecture(store, session_id, directory, cutoff, guard).files
        except _Stopped:
            break
        finally:
            if guard is not None:
                guard.leave()
        if files:
            lectures.add(session_id)
        items += len(files)
        size += sum(map(_size, files))
    return Cleanup(items, size, 0, frozenset(lectures))


def clean_history(
    store: SessionStore,
    days: int,
    skip: Iterable[str] = (),
    now: datetime | None = None,
    guard: PassGuard | None = None,
) -> Cleanup:
    """Delete history older than `days` from every lecture (see the module notes). A
    `guard` can keep lectures out while the pass runs, and stop it between lectures."""
    cutoff = _cutoff(days, now)
    items = size = failed = 0
    lectures = set()
    for session_id, directory in _lectures(store, skip):
        if guard is not None and not guard.enter(session_id):
            if guard.stopped:
                break
            continue
        edits = directory / "edits"
        try:
            with ExitStack() as held:
                held.enter_context(lecture_job(directory))
                if edits.is_dir() and not _linked(edits):
                    held.enter_context(edit_lock(edits))
                plan = _plan_lecture(store, session_id, directory, cutoff, guard)
                files = list(plan.files)
                for layer, gone in plan.copies.items():
                    try:
                        drop_user_copies(store, session_id, layer, gone)
                    except _DAMAGED:
                        # The index still names them: keep their files.
                        folder = directory / f"{layer}-user-history"
                        files = [f for f in files if f.parent != folder or f.stem not in gone]
                if plan.trim_at is not None:
                    try:
                        atomic_json(
                            edits / TRIMMED, {"schema_version": 1, "removed_from": plan.trim_at}
                        )
                    except OSError:
                        files = [f for f in files if f.parent != edits]
                for path in files:
                    bytes_ = _size(path)
                    try:
                        remove_checkpoint(path)
                    except OSError:
                        failed += 1
                        continue
                    items += 1
                    size += bytes_
                    lectures.add(session_id)
        except LectureBusy, EditError, OSError:
            continue  # Busy or unavailable now; tried again on the next run.
        except _Stopped:
            break  # Nothing of this lecture was changed yet.
        finally:
            if guard is not None:
                guard.leave()
    return Cleanup(items, size, failed, frozenset(lectures))
