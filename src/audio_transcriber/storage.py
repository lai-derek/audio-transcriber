from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from .models import SCHEMA_VERSION, Session, Transcript

SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")
IMMUTABLE_LAYERS = {"raw", "balanced"}
CHUNK_SIZE = 1024 * 1024


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except OSError as error:
                # Antivirus/sync readers can briefly deny an atomic replacement
                # on Windows. Retry only those OS codes; persistent denial fails.
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 5:
                    raise
                time.sleep(0.02 * 2**attempt)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def atomic_json(path: Path, value: Any) -> None:
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


def remove_checkpoint(path: Path) -> None:
    """Allow a concurrent Windows progress reader to release a finished checkpoint."""
    for attempt in range(6):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.02 * 2**attempt)


# -- one job per lecture ---------------------------------------------------------------

JOB_LOCK = "job.lock"
# All a killed import can leave before its copy is verified (see create_imported_session).
UNFINISHED_IMPORT = re.compile(
    r"job\.lock|source|source/original\.[a-z0-9]+|\.import-original\.[a-z0-9]+"
    r"|source/\.source\.json\.[a-z0-9_]+"
)


class LectureBusy(RuntimeError):
    """Another job (the command line, or the app's worker) is processing the lecture."""

    def __init__(self, holder: str) -> None:
        self.holder = holder
        super().__init__(
            f"this lecture is already being processed ({holder}); "
            "wait for that job to finish, then try again"
        )


def _lock_byte(handle: Any, locked: bool) -> None:
    """Lock or unlock the first byte of an open file, without waiting. The operating
    system releases the lock when the process ends, even if it is killed."""
    handle.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if locked else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), (fcntl.LOCK_EX | fcntl.LOCK_NB) if locked else fcntl.LOCK_UN)


def _holder(handle: Any) -> str:
    """Who holds the lock, as written after the locked byte (best effort)."""
    try:
        handle.seek(1)
        value = json.loads(handle.read(400).decode("utf-8") or "{}")
        process = int(value["pid"])
        started = str(value.get("started", ""))[:19].replace("T", " ")
    except OSError, ValueError, TypeError, KeyError:
        return "another job"
    return f"process {process}" + (f", started {started}" if started else "")


@contextmanager
def lecture_job(directory: Path, *, record: bool = True) -> Iterator[None]:
    """Hold the lecture in `directory` for one job; raises LectureBusy if another
    process holds it. A lock left by a process that crashed or was killed is free
    again, because the operating system released it; only the small file remains."""
    lock_path = directory / JOB_LOCK
    if lock_path.is_symlink():
        raise LectureBusy("its job lock is a link, which is not supported")
    handle = lock_path.open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        try:
            _lock_byte(handle, True)
        except OSError as error:
            raise LectureBusy(_holder(handle)) from error
        try:
            if record:
                # Who holds it, for a second job's busy message; after the locked byte.
                handle.seek(1)
                handle.truncate()
                stamp = {"pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
                handle.write(json.dumps(stamp).encode("utf-8"))
                handle.flush()
            yield
        finally:
            with suppress(OSError):
                _lock_byte(handle, False)
    finally:
        handle.close()


def lecture_job_holder(directory: Path) -> str | None:
    """None when no job holds the lecture, otherwise who does. (It checks by taking the
    lock for a moment, so call it only to decide what to offer, not to guard a job.)"""
    try:
        with lecture_job(directory, record=False):
            return None
    except LectureBusy as busy:
        return busy.holder
    except OSError:
        return None  # No folder or no lock file to check: nothing is running there.


def safe_child(root: Path, name: str) -> Path:
    if not SAFE_ID.fullmatch(name):
        raise ValueError("unsafe identifier")
    root = root.resolve()
    child = (root / name).resolve()
    if root not in child.parents:
        raise ValueError("path escapes data directory")
    return child


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


class SessionStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir.resolve()
        self.lectures = self.data_dir / "lectures"

    # -- ordinary session metadata -----------------------------------------------

    def create(self, session: Session) -> Path:
        directory = safe_child(self.lectures, session.id)
        directory.mkdir(parents=True, exist_ok=False)
        atomic_json(directory / "session.json", session.to_dict())
        return directory

    def save_session(self, session: Session) -> None:
        directory = safe_child(self.lectures, session.id)
        if not directory.is_dir():
            raise FileNotFoundError(session.id)
        atomic_json(directory / "session.json", session.to_dict())

    def load_session(self, session_id: str) -> Session:
        metadata = safe_child(self.lectures, session_id) / "session.json"
        if not metadata.is_file():
            raise FileNotFoundError(session_id)
        value = json.loads(metadata.read_text(encoding="utf-8"))
        known = set(Session.__dataclass_fields__)
        return Session(**{k: v for k, v in value.items() if k in known})

    def session_dir(self, session_id: str) -> Path:
        directory = safe_child(self.lectures, session_id)
        if not directory.is_dir():
            raise FileNotFoundError(session_id)
        return directory

    # -- imported source preservation ------------------------------------------------

    def create_imported_session(
        self,
        session: Session,
        source: Path,
        note: dict[str, Any] | None = None,
        on_folder: Callable[[Path], None] | None = None,
    ) -> tuple[Path, str]:
        """Copy the original media into durable storage so moving or deleting the
        original can never break the session. Returns (copy path, sha-256).

        `note` is saved with the copy's record, e.g. that only its audio was kept.
        `on_folder` gets the new lecture folder before anything else is in it, so a job
        can hold the lecture before its session.json makes it visible."""
        resolved = source.resolve()
        if not resolved.is_file():
            raise MediaMissing(resolved.name)
        directory = safe_child(self.lectures, session.id)
        directory.mkdir(parents=True, exist_ok=False)
        if on_folder is not None:
            try:
                on_folder(directory)
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
        source_dir = directory / "source"
        source_dir.mkdir()
        copy_name = f"original{resolved.suffix.casefold()}"
        destination = source_dir / copy_name
        temporary = directory / f".import-{copy_name}"
        try:
            with resolved.open("rb") as reader, temporary.open("wb") as writer:
                while chunk := reader.read(CHUNK_SIZE):
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            os.replace(temporary, destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            raise
        digest = sha256_file(destination)
        atomic_json(
            source_dir / "source.json",
            {
                "schema_version": SCHEMA_VERSION,
                "copy_name": copy_name,
                "size_bytes": destination.stat().st_size,
                "sha256": digest,
                **(note or {}),
            },
        )
        atomic_json(directory / "session.json", session.to_dict())
        return destination, digest

    def source_copy(self, session_id: str) -> Path:
        source_dir = self.session_dir(session_id) / "source"
        # The record names the copy; replace_source can briefly leave two.
        try:
            record = json.loads((source_dir / "source.json").read_text(encoding="utf-8"))
            named = source_dir / str(record["copy_name"])
            if named.name.startswith("original.") and named.parent == source_dir:
                if named.is_file():
                    return named
        except OSError, ValueError, KeyError, TypeError:
            pass
        copies = list(source_dir.glob("original.*"))
        if len(copies) != 1:
            raise FileNotFoundError(f"expected one preserved source copy for {session_id}")
        return copies[0]

    def replace_source(self, session_id: str, replacement: Path, note: dict[str, Any]) -> int:
        """Make `replacement` (a file in this session's folder) the preserved copy and
        delete the old one. Returns the bytes freed.

        Only for finished lectures: a resume checks the copy's fingerprint."""
        source_dir = self.session_dir(session_id) / "source"
        old = self.source_copy(session_id)
        record_path = source_dir / "source.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        destination = source_dir / f"original{replacement.suffix.casefold()}"
        if destination == old:
            raise ValueError("the replacement must have a different file type")
        os.replace(replacement, destination)
        size = destination.stat().st_size
        # The record moves to the new copy before the old one goes, so a crash in
        # between leaves a lecture that still plays.
        atomic_json(
            record_path,
            {
                **record,
                **note,
                "copy_name": destination.name,
                "size_bytes": size,
                "sha256": sha256_file(destination),
            },
        )
        freed = old.stat().st_size - size
        try:
            remove_checkpoint(old)  # Retries briefly while a scanner or player releases it.
        except OSError as error:
            raise OSError(
                f"the new copy is saved, but {old.name} could not be deleted yet; "
                f"try again later ({error})"
            ) from error
        return freed

    def recorded_fingerprint(self, session_id: str) -> str:
        record = json.loads(
            (self.session_dir(session_id) / "source" / "source.json").read_text(encoding="utf-8")
        )
        return str(record["sha256"])

    def work_dir(self, session_id: str) -> Path:
        directory = self.session_dir(session_id) / "work"
        directory.mkdir(exist_ok=True)
        return directory

    # -- immutable transcripts ----------------------------------------------------

    def save_transcript(self, session_id: str, layer: str, transcript: Transcript) -> Path:
        if layer not in IMMUTABLE_LAYERS:
            raise ValueError("immutable transcript layer must be raw or balanced")
        path = safe_child(self.lectures, session_id) / f"{layer}-transcript.json"
        if path.exists():
            raise FileExistsError(f"{layer} transcript is immutable")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "created_at": transcript.created_at,
            "provenance": transcript.provenance.__dict__,
            "segments": [segment.__dict__ for segment in transcript.segments],
        }
        if transcript.transformation is not None:
            payload["transformation"] = transcript.transformation
        atomic_json(path, payload)
        return path

    def load_transcript(self, session_id: str, layer: str) -> Transcript:
        from .models import InferenceProvenance, Segment

        if layer == "edited":
            from .editing import load_revision

            return load_revision(self, session_id).transcript
        if layer not in IMMUTABLE_LAYERS | {"ai", "summary", "formatted"}:
            raise ValueError("unknown transcript layer")
        path = safe_child(self.lectures, session_id) / f"{layer}-transcript.json"
        if not path.is_file():
            raise FileNotFoundError(f"no {layer} transcript for {session_id}")
        value = json.loads(path.read_text(encoding="utf-8"))
        provenance = InferenceProvenance(**value["provenance"])
        segments = tuple(Segment(**s) for s in value["segments"])
        return Transcript(
            segments, provenance, str(value.get("created_at", "")), value.get("transformation")
        )

    # -- checkpoints and exports ---------------------------------------------------

    def checkpoint_path(self, session_id: str) -> Path:
        return self.session_dir(session_id) / CHECKPOINT_FILE

    def exports_dir(self, session_id: str) -> Path:
        directory = self.session_dir(session_id) / "exports"
        directory.mkdir(exist_ok=True)
        return directory

    # -- recovery ------------------------------------------------------------------

    def recover_interrupted(self) -> list[str]:
        recovered: list[str] = []
        if not self.lectures.exists():
            return recovered
        for metadata in sorted(self.lectures.glob("*/session.json")):
            try:
                value = json.loads(metadata.read_text(encoding="utf-8"))
                if value["status"] in ("recording", "processing"):
                    if lecture_job_holder(metadata.parent) is not None:
                        continue  # A job is still running there; it was not interrupted.
                    session_id = str(value["id"])
                    value["status"] = "interrupted"
                    atomic_json(metadata, value)
                    recovered.append(session_id)
            except OSError, ValueError, TypeError, KeyError:
                continue  # One unreadable lecture must not block the others.
        return recovered

    def remove_unfinished_imports(self) -> int:
        """Delete lecture folders whose import was killed while copying the recording.

        Such a folder holds only a partial or unverified private copy; the student's own
        file is untouched. One with source.json, session.json, or any other file stays, as
        does one a job holds or one without a job lock (it may be starting right now)."""
        removed = 0
        for folder in list(self.lectures.iterdir()) if self.lectures.is_dir() else []:
            try:
                if (
                    not SAFE_ID.fullmatch(folder.name)
                    or folder.is_symlink()
                    or folder.is_junction()
                ):
                    continue
                if not (folder / JOB_LOCK).is_file():
                    continue
                files = [p.relative_to(folder).as_posix() for p in folder.rglob("*")]
                if not all(UNFINISHED_IMPORT.fullmatch(name) for name in files):
                    continue
                with lecture_job(folder, record=False):
                    pass
                shutil.rmtree(folder)
                removed += 1
            except LectureBusy, OSError:
                continue  # Being imported, or in use; looked at again at the next start.
        return removed


class MediaMissing(FileNotFoundError):
    pass


CHECKPOINT_FILE = "checkpoint.json"
