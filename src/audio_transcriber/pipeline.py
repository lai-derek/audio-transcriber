"""Batch transcription pipeline: import, decode, chunked transcription,
durable checkpoints, explicit resume, immutable layers, Balanced cleanup."""

from __future__ import annotations

import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack, nullcontext, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import acquisition
from .checkpoint import (
    Checkpoint,
    CheckpointError,
    load_checkpoint,
    save_checkpoint,
    validate_resume,
)
from .chunking import (
    DEFAULT_CHUNK_SECONDS,
    DEFAULT_OVERLAP_SECONDS,
    ChunkSpec,
    ChunkWindow,
    iter_source_windows,
    merge_overlap,
    read_chunk,
    restore_windows,
    validate_segment_times,
)
from .cleanup import deterministic_cleanup
from .devices import Benchmark, device_order
from .dictionary import PersonalDictionary
from .engines import SpeechEngine
from .link_import import IMPORT_FOLDER, remove_link_download
from .media import (
    VIDEO_SUFFIXES,
    FFmpegDecoder,
    MediaDecoder,
    MediaError,
    PcmWavDecoder,
    copy_audio_track,
    resolve_ffmpeg,
    wav_needs_conversion,
)
from .models import InferenceProvenance, Segment, Session, Transcript
from .storage import SessionStore, atomic_json, lecture_job, remove_checkpoint

# "recording" is left only by earlier versions that stopped before decoding began.
RESUMABLE_STATUSES = {"interrupted", "processing", "failed", "recording"}


@dataclass(frozen=True)
class BatchOptions:
    model_id: str = "mock"
    requested_device: str = "auto"
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS
    ffmpeg_path: str | None = None
    chunk_strategy: str = "fixed"
    audio_only: bool = False  # Keep only the audio of an imported video.
    cleanup_mode: str = "lecture"
    desktop_followup: bool = False


EngineProvider = Callable[[str], Any]


class PipelineError(Exception):
    pass


def error_category(error: BaseException) -> str:
    text = str(error).lower()
    if "unavailable" in text or "enumerate" in text:
        return "device-unavailable"
    if isinstance(error, MediaError):
        return "decode-failure"
    if "timeout" in text:
        return "inference-timeout"
    return "inference-failure"


def new_session_id() -> str:
    return uuid.uuid4().hex[:12]


def select_decoder(source: Path, ffmpeg_path: str | None) -> MediaDecoder:
    """Read a mono 16 kHz WAV directly; convert everything else with FFmpeg.

    The choice depends only on the file, so a resumed session picks the same decoder.
    """
    suffix = source.suffix.casefold()
    if suffix == ".wav" and not wav_needs_conversion(source):
        return PcmWavDecoder()
    executable = resolve_ffmpeg(ffmpeg_path)
    if not executable:
        what = (
            "this WAV (it is not mono 16 kHz, or is cut off or incomplete)"
            if suffix == ".wav"
            else f"'{suffix}' media"
        )
        raise MediaError(
            f"decoding {what} requires FFmpeg; install it on PATH, choose it under "
            "Settings → FFmpeg program, or pass --ffmpeg"
        )
    return FFmpegDecoder(executable)


def start_transcription(
    store: SessionStore,
    source: Path,
    options: BatchOptions,
    on_folder: Callable[[Path], None] | None = None,
) -> tuple[Session, str]:
    """Create a session, preserve the source, and return it ready to run.

    The settings a resume must match are saved from the start; the decoder is added
    once the file has been read. `on_folder` gets the lecture folder before the
    lecture is visible (see SessionStore.create_imported_session).
    """
    session_id = new_session_id()
    session = Session(
        session_id, source.name, "processing", source.name, diagnostics=_run_settings(options)
    )
    with tempfile.TemporaryDirectory(prefix="audio-transcriber-import-") as staging:
        kept, note = _import_copy(source, Path(staging), options)
        _, fingerprint = store.create_imported_session(session, kept, note, on_folder)
    return session, fingerprint


def _import_copy(source: Path, staging: Path, options: BatchOptions) -> tuple[Path, dict[str, Any]]:
    """The file to preserve: the source, or its audio alone when asked for a video.

    The app plays audio only, and the transcript is made from the preserved copy, so
    its timings match. If the audio cannot be copied, the whole file is kept.
    """
    executable = resolve_ffmpeg(options.ffmpeg_path)
    if not options.audio_only or source.suffix.casefold() not in VIDEO_SUFFIXES or not executable:
        return source, {}
    audio = staging / "audio.m4a"
    try:
        copy_audio_track(executable, source, audio)
    except MediaError as error:
        return source, {"audio_only_error": str(error)[:500]}
    if audio.stat().st_size >= source.stat().st_size:
        return source, {}  # Nothing to save: the file has no video.
    return audio, {"video_removed_from": source.name}


def _run_settings(options: BatchOptions) -> dict[str, Any]:
    return {
        "model_id": options.model_id,
        "requested_device": options.requested_device,
        "chunk_spec_identity": _spec_identity(options),
        "chunk_seconds": options.chunk_seconds,
        "overlap_seconds": options.overlap_seconds,
        "chunk_strategy": options.chunk_strategy,
        "cleanup_mode": options.cleanup_mode,
    }


def _spec_identity(options: BatchOptions) -> str:
    return ChunkSpec(
        options.chunk_seconds, options.overlap_seconds, strategy=options.chunk_strategy
    ).identity


def _normalized_audio(store: SessionStore, session: Session, options: BatchOptions) -> Any:
    copy_path = store.source_copy(session.id)
    decoder = select_decoder(copy_path, options.ffmpeg_path)
    audio = decoder.decode(copy_path)
    if decoder.identity != PcmWavDecoder.identity:
        # Move the staged result into session workspace and clean the staging dir.
        destination = store.work_dir(session.id) / "normalized.wav"
        shutil.move(str(audio.path), destination)
        from .media import adopt_normalized

        adopt_normalized(audio)
        from .media import NormalizedAudio

        audio = NormalizedAudio(
            destination, audio.sample_rate, audio.channels, audio.frames, audio.decoder_identity
        )
    return audio


def _initial_checkpoint(
    store: SessionStore,
    session: Session,
    fingerprint: str,
    audio_info: dict[str, Any],
    options: BatchOptions,
    total_chunks: int,
) -> Checkpoint:
    spec = acquisition.MANIFEST.get(options.model_id)
    return Checkpoint(
        session_id=session.id,
        source_fingerprint=fingerprint,
        source_copy_name=session.source_audio,
        source_duration_seconds=float(audio_info.get("duration", 0.0)),
        normalized_properties=dict(audio_info),
        model_id=options.model_id,
        model_revision=spec.revision if spec else "n/a",
        model_integrity=spec.integrity if spec else "n/a",
        requested_device=options.requested_device,
        decoder_identity=str(session.diagnostics["decoder_identity"]),
        chunk_spec_identity=_spec_identity(options),
        chunk_seconds=options.chunk_seconds,
        overlap_seconds=options.overlap_seconds,
        chunk_strategy=options.chunk_strategy,
        total_chunks=total_chunks,
    )


@dataclass(frozen=True)
class ChunkResult:
    segments: list[dict[str, Any]]
    device: str
    seconds: float
    fallback_events: list[dict[str, Any]]


class ChunkRecognizer:
    """Run speech on an ordered set of devices, staying on the last working one."""

    def __init__(
        self, provider: EngineProvider, requested: str, benchmarks: list[Benchmark]
    ) -> None:
        self.provider = provider
        self.devices = (
            [requested.upper()]
            if requested not in ("auto", "", None)
            else device_order(benchmarks) or ["CPU"]
        )
        self.device = self.devices[0]
        self.engines: dict[str, Any] = {}

    def recognize(
        self, samples: list[float], window: ChunkWindow, duration: float | None
    ) -> ChunkResult:
        fallback_events = []
        while True:
            started = time.perf_counter()
            try:
                if self.device not in self.engines:
                    self.engines[self.device] = self.provider(self.device)
                transcript = self.engines[self.device].transcribe_samples(samples, self.device)
                break
            except Exception as error:
                category = error_category(error)
                fallback_events.append(
                    {
                        "requested_device": self.device,
                        "failed_stage": f"chunk-{window.index}",
                        "error_category": category,
                        "fallback_reason": category,
                    }
                )
                next_device = self.devices.index(self.device) + 1
                if next_device == len(self.devices):
                    raise PipelineError(
                        f"all verified devices failed at chunk {window.index}: {category}"
                    ) from error
                self.device = self.devices[next_device]
        elapsed = time.perf_counter() - started
        segments = [
            {
                "start": float(s.start) + window.start_seconds,
                "end": float(s.end) + window.start_seconds,
                "text": s.text,
                "confidence": s.confidence,
                "uncertain": s.uncertain,
            }
            for s in transcript.segments
        ]
        if duration is not None:
            validate_segment_times(segments, window, duration)
        return ChunkResult(segments, self.device, round(elapsed, 4), fallback_events)


class BatchRunner:
    """Runs (or resumes) one batch session with verified device fallback."""

    def __init__(
        self,
        store: SessionStore,
        engine_provider: EngineProvider,
        benchmarks: list[Benchmark],
        options: BatchOptions,
        dictionary: Any | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        work_stage: Callable[[str], None] | None = None,
        hold: ExitStack | None = None,
    ):
        self.store = store
        self.engine_provider = engine_provider
        self.benchmarks = benchmarks
        self.options = options
        self.dictionary = dictionary
        self.cancel_requested = cancel_requested
        self.work_stage = work_stage
        # The lecture's job lock is kept here when the caller's job goes on after the
        # speech (the command line's cleanup, notes and summary); else it ends with it.
        self.hold = hold

    def _claim(self, session_id: str) -> AbstractContextManager[None]:
        """Hold the lecture for this job (LectureBusy if another job has it)."""
        return self._claim_folder(self.store.session_dir(session_id))

    def _claim_folder(self, directory: Path) -> AbstractContextManager[None]:
        lock = lecture_job(directory)
        if self.hold is None:
            return lock
        self.hold.enter_context(lock)
        return nullcontext()

    # -- public API -----------------------------------------------------------------

    def run_new(
        self,
        source: Path,
        previous_chunk: Callable[[ChunkWindow], ChunkResult | None] | None = None,
    ) -> Session:
        # The lecture is held from the moment its folder exists, so the app starting in
        # the meantime never takes the new lecture for an interrupted one.
        claimed = ExitStack()
        folders: list[Path] = []

        def hold(directory: Path) -> None:
            folders.append(directory)
            claimed.enter_context(self._claim_folder(directory))

        try:
            session, fingerprint = start_transcription(
                self.store, source, self.options, on_folder=hold
            )
        except BaseException:
            claimed.close()
            for directory in folders:  # Windows keeps a held lock file until released.
                if not (directory / "session.json").exists():
                    shutil.rmtree(directory, ignore_errors=True)
            raise
        with claimed:
            return self._run_new(session, fingerprint, source, previous_chunk)

    def _run_new(
        self,
        session: Session,
        fingerprint: str,
        source: Path,
        previous_chunk: Callable[[ChunkWindow], ChunkResult | None] | None,
    ) -> Session:
        # A browser download can be discarded as soon as the session owns its
        # copy, even if decoding or transcription later needs to resume.
        if IMPORT_FOLDER.fullmatch(source.parent.name):
            remove_link_download(source, self.store.data_dir)
        try:
            audio = _normalized_audio(self.store, session, self.options)
            session.diagnostics["decoder_identity"] = audio.decoder_identity
            info = {
                "duration": audio.duration,
                "sample_rate": audio.sample_rate,
                "channels": audio.channels,
                "frames": audio.frames,
            }
            spec = ChunkSpec(
                self.options.chunk_seconds,
                self.options.overlap_seconds,
                strategy=self.options.chunk_strategy,
            )
            windows = list(iter_source_windows(audio, spec))
            checkpoint = _initial_checkpoint(
                self.store, session, fingerprint, info, self.options, len(windows)
            )
            checkpoint.chunk_plan = [asdict(window) for window in windows]
            save_checkpoint(self.store.checkpoint_path(session.id), checkpoint)
            session.diagnostics["source_duration_seconds"] = info["duration"]
            self.store.save_session(session)
        except Exception as error:
            self._fail(session, "prepare-source", error)
            raise
        return self._run(session, checkpoint, windows, previous_chunk)

    def resume(self, session_id: str) -> Session:
        # The status is read once the lecture is ours: a job that finished meanwhile
        # leaves it ready, and a ready lecture is not resumed.
        with self._claim(session_id):
            return self._resume(session_id)

    def _resume(self, session_id: str) -> Session:
        session = self.store.load_session(session_id)
        if session.status not in RESUMABLE_STATUSES:
            raise PipelineError(
                f"session {session_id} is '{session.status}' and cannot be resumed; "
                "start a new session instead"
            )
        try:
            checkpoint, windows = self._prepare_resume(session)
            session.status = "processing"
            self.store.save_session(session)
        except CheckpointError:
            raise  # A refused resume leaves the lecture as it was.
        except Exception as error:
            self._fail(session, "prepare-source", error)
            raise
        return self._run(session, checkpoint, windows)

    # -- internals --------------------------------------------------------------------

    def _prepare_resume(self, session: Session) -> tuple[Checkpoint, list[ChunkWindow]]:
        session_id = session.id
        recorded = self.store.recorded_fingerprint(session_id)
        current = self.store.source_copy(session_id)
        from .storage import sha256_file

        if sha256_file(current) != recorded:
            raise CheckpointError(
                "resume refused; preserved source no longer matches its fingerprint"
            )
        path = self.store.checkpoint_path(session_id)
        diag = session.diagnostics
        if "model_id" not in diag and not path.is_file():
            # Earlier versions could stop before recording any settings. Nothing was
            # transcribed yet, so this run's settings become the lecture's.
            diag.update(_run_settings(self.options))
        expected_model = diag.get("model_id")
        if expected_model != self.options.model_id:
            raise CheckpointError(
                f"resume refused; model mismatch ({expected_model} != {self.options.model_id})"
            )
        spec = acquisition.MANIFEST.get(str(expected_model))
        expected_decoder = diag.get("decoder_identity")
        expected_chunking = diag.get("chunk_spec_identity")

        if path.is_file():
            checkpoint = load_checkpoint(path)
        else:
            # Interrupted before the first checkpoint: rebuild from session metadata.
            checkpoint = Checkpoint(
                session_id=session_id,
                source_fingerprint=recorded,
                source_copy_name=session.source_audio,
                model_id=str(expected_model),
                model_revision=spec.revision if spec else "recovered",
                model_integrity=spec.integrity if spec else "recovered",
                requested_device=str(diag.get("requested_device", "auto")),
                decoder_identity=str(expected_decoder or ""),
                chunk_spec_identity=str(expected_chunking),
                chunk_seconds=float(diag.get("chunk_seconds", DEFAULT_CHUNK_SECONDS)),
                overlap_seconds=float(diag.get("overlap_seconds", DEFAULT_OVERLAP_SECONDS)),
                chunk_strategy=str(diag.get("chunk_strategy", "fixed")),
            )
        validate_resume(
            checkpoint,
            session_id=session_id,
            source_fingerprint=recorded,
            model_id=str(expected_model or ""),
            model_revision=spec.revision if spec else checkpoint.model_revision,
            model_integrity=spec.integrity if spec else checkpoint.model_integrity,
            decoder_identity=str(expected_decoder or checkpoint.decoder_identity),
            chunk_spec_identity=str(expected_chunking or checkpoint.chunk_spec_identity),
        )
        self._unsaved_layers(session_id, self._final_layers(checkpoint))
        decoder = select_decoder(current, self.options.ffmpeg_path).identity
        if checkpoint.decoder_identity not in ("", decoder):
            raise CheckpointError(
                "resume refused; decoder mismatch: this recording is now read with "
                f"{decoder}, but its progress used {checkpoint.decoder_identity}; "
                "import the recording again"
            )
        checkpoint.decoder_identity = diag["decoder_identity"] = decoder
        audio_info = _normalized_audio(self.store, session, self.options)
        diag["source_duration_seconds"] = audio_info.duration
        if not checkpoint.normalized_properties:
            checkpoint.normalized_properties = {
                "duration": audio_info.duration,
                "sample_rate": audio_info.sample_rate,
                "channels": audio_info.channels,
                "frames": audio_info.frames,
            }
            checkpoint.source_duration_seconds = audio_info.duration
        spec_chunk = ChunkSpec(
            checkpoint.chunk_seconds, checkpoint.overlap_seconds, strategy=checkpoint.chunk_strategy
        )
        if checkpoint.chunk_plan:
            try:
                windows = restore_windows(checkpoint.chunk_plan, audio_info.frames, spec_chunk)
            except (TypeError, ValueError) as error:
                raise CheckpointError(f"resume refused; {error}") from error
        else:
            if checkpoint.chunk_strategy != "fixed" and checkpoint.completed_chunks:
                raise CheckpointError("resume refused; pause chunk plan is missing")
            windows = list(iter_source_windows(audio_info, spec_chunk))
            checkpoint.chunk_plan = [asdict(window) for window in windows]
        if spec_chunk.identity != checkpoint.chunk_spec_identity:
            raise CheckpointError("resume refused; chunk strategy identity mismatch")
        save_checkpoint(self.store.checkpoint_path(session.id), checkpoint)
        if any(i < 0 or i >= len(windows) for i in checkpoint.completed_chunks):
            raise CheckpointError("resume refused; completed chunks exceed the planned chunk count")
        return checkpoint, windows

    def _run(
        self,
        session: Session,
        checkpoint: Checkpoint,
        windows: list[ChunkWindow],
        previous_chunk: Callable[[ChunkWindow], ChunkResult | None] | None = None,
    ) -> Session:
        try:
            return self._run_cuts(session, checkpoint, windows, previous_chunk)
        except Exception as error:
            if session.status != "failed":  # A cut that failed on every device is recorded.
                done = len(checkpoint.completed_chunks) >= len(windows)
                self._fail(session, "finalize" if done else "transcribe", error)
            raise

    def _run_cuts(
        self,
        session: Session,
        checkpoint: Checkpoint,
        windows: list[ChunkWindow],
        previous_chunk: Callable[[ChunkWindow], ChunkResult | None] | None,
    ) -> Session:
        checkpoint.total_chunks = len(windows)
        if self.work_stage:
            self.work_stage("transcribe")
        recognizer = ChunkRecognizer(
            self.engine_provider, self.options.requested_device, self.benchmarks
        )
        duration = float(checkpoint.normalized_properties.get("duration", 0.0)) or None
        accumulated = list(checkpoint.segments)
        pending = [w for w in windows if w.index not in set(checkpoint.completed_chunks)]
        reused = 0
        for window in pending:
            if self.cancel_requested is not None and self.cancel_requested():
                session.status = "interrupted"
                save_checkpoint(self.store.checkpoint_path(session.id), checkpoint)
                self.store.save_session(session)
                return session
            result = previous_chunk(window) if previous_chunk is not None else None
            if result is not None and result.device in recognizer.devices:
                recognizer.device = result.device
                reused += 1
            else:
                # Only reuse a contiguous prefix from the live take.
                previous_chunk = None
                samples = read_chunk(_audio_path(self.store, session), window)
                try:
                    result = recognizer.recognize(samples, window, duration)
                except PipelineError as error:
                    self._fail(session, f"chunk-{window.index}", error.__cause__ or error)
                    raise
            checkpoint.fallback_events.extend(result.fallback_events)
            incoming = result.segments
            boundary = window.start_seconds + checkpoint.overlap_seconds
            merged, dropped = merge_overlap(accumulated, incoming, boundary)
            accumulated = merged
            checkpoint.segments = accumulated
            checkpoint.completed_chunks.append(window.index)
            checkpoint.chunk_records.append(
                {
                    "index": window.index,
                    "device_used": result.device,
                    "seconds": result.seconds,
                    "dropped_duplicates": dropped,
                    "segments": len(incoming) - dropped,
                }
            )
            session.updated_at = checkpoint.updated_at
            save_checkpoint(self.store.checkpoint_path(session.id), checkpoint)
        if reused:
            session.diagnostics["live_chunks_reused"] = reused
        if self.work_stage:
            self.work_stage("finalize")
        self._finalize(session, checkpoint)
        return session

    def _final_layers(self, checkpoint: Checkpoint) -> dict[str, Transcript]:
        """The Original and Balanced transcripts this progress produces."""
        devices_used = [r["device_used"] for r in checkpoint.chunk_records]
        actual = devices_used[0] if devices_used else checkpoint.requested_device
        fallback_summary = None
        if checkpoint.fallback_events:
            fallback_summary = "; ".join(
                f"{e['requested_device']}:{e['error_category']}" for e in checkpoint.fallback_events
            )
        inference_seconds = round(sum(r["seconds"] for r in checkpoint.chunk_records), 3)
        provenance = InferenceProvenance(
            "batch-v1",
            checkpoint.model_id,
            checkpoint.requested_device,
            actual,
            fallback_summary,
            None,
            inference_seconds,
        )
        raw_segments = tuple(Segment(**s) for s in checkpoint.segments)
        balanced_segments = []
        words_applied = False
        punctuated = (
            self.dictionary.punctuation_pattern()
            if isinstance(self.dictionary, PersonalDictionary)
            else None
        )
        for s in raw_segments:
            cleaned = text = (
                deterministic_cleanup(s.text, preserve_punctuation_in=punctuated)
                if punctuated is not None
                else deterministic_cleanup(s.text)
            )
            if self.dictionary is not None:
                text, _applied = self.dictionary.apply(text)
                words_applied |= text != cleaned
            balanced_segments.append(Segment(s.start, s.end, text, s.confidence, s.uncertain))
        return {
            "raw": Transcript(raw_segments, provenance),
            "balanced": Transcript(
                tuple(balanced_segments),
                provenance,
                transformation={"custom_words_applied": True} if words_applied else None,
            ),
        }

    def _unsaved_layers(
        self, session_id: str, layers: dict[str, Transcript]
    ) -> dict[str, Transcript]:
        """Layers an interrupted finish has not written yet; refuse any that differ.

        A saved Balanced only has to follow the saved Original's times: an update may
        have changed the wording its rules produce since it was written.
        """
        unsaved: dict[str, Transcript] = {}
        for layer, transcript in layers.items():
            try:
                saved = self.store.load_transcript(session_id, layer)
            except FileNotFoundError:
                unsaved[layer] = transcript
                continue
            except (ValueError, TypeError, KeyError) as error:
                raise CheckpointError(
                    f"resume refused; the saved {layer} transcript cannot be read: {error}"
                ) from error
            if layer == "raw":
                matches = saved.segments == transcript.segments
            else:
                matches = "raw" not in unsaved and (
                    [(s.start, s.end) for s in saved.segments]
                    == [(s.start, s.end) for s in transcript.segments]
                )
            if not matches:
                raise CheckpointError(
                    f"resume refused; the saved {layer} transcript does not match this "
                    "lecture's progress"
                )
        return unsaved

    def _finalize(self, session: Session, checkpoint: Checkpoint) -> None:
        layers = self._final_layers(checkpoint)
        for layer, transcript in self._unsaved_layers(session.id, layers).items():
            self.store.save_transcript(session.id, layer, transcript)

        provenance = layers["raw"].provenance
        session.raw_transcript = "raw-transcript.json"
        session.cleaned_transcript = "balanced-transcript.json"
        balanced = self.store.load_transcript(session.id, "balanced")
        if (balanced.transformation or {}).get("custom_words_applied"):
            session.diagnostics["custom_words_applied"] = True
        session.diagnostics["actual_device"] = provenance.actual_device
        session.diagnostics["requested_device"] = checkpoint.requested_device
        session.diagnostics["fallback_events"] = checkpoint.fallback_events
        session.diagnostics["chunk_records"] = checkpoint.chunk_records
        session.diagnostics["inference_seconds"] = provenance.inference_seconds
        if self.options.desktop_followup:
            # The desktop can exit before it sees the ready session. Leave a durable
            # handoff until the UI has saved the concrete AI step or waiting queue.
            atomic_json(self.store.session_dir(session.id) / "pending-setup-ai.json", {})
        session.status = "ready"
        self.store.save_session(session)

        # Terminal state: the checkpoint is no longer needed; work files are cleaned.
        # A file still in use must not turn the complete lecture into a failure.
        with suppress(OSError):
            shutil.rmtree(self.store.work_dir(session.id), ignore_errors=True)
            remove_checkpoint(self.store.checkpoint_path(session.id))

    def _fail(self, session: Session, stage: str, error: BaseException) -> None:
        try:
            if self.store.load_session(session.id).status == "ready":
                # Never turn a finished lecture into a failed one; its result stands.
                return
        except Exception:  # noqa: BLE001, S110 - an unreadable record is still marked
            pass
        session.status = "failed"
        session.diagnostics["failure_stage"] = stage
        session.diagnostics["failure_category"] = error_category(error)
        try:
            self.store.save_session(session)
        except Exception:  # noqa: BLE001, S110 - never mask the original failure
            pass


def _audio_path(store: SessionStore, session: Session) -> Path:
    """Normalized WAV inside session workspace, or a direct-PCM source copy."""
    normalized = store.work_dir(session.id) / "normalized.wav"
    if normalized.is_file():
        return normalized
    return store.source_copy(session.id)


# Retained compatibility helper used by earlier orchestration tests.
def run_lecture(
    session: Session, store: SessionStore, engine: SpeechEngine, audio: Path
) -> Session:
    session.status = "processing"
    store.save_session(session)
    transcript = engine.transcribe(audio)
    store.save_transcript(session.id, "raw", transcript)
    balanced = Transcript(
        tuple(
            Segment(
                s.start,
                s.end,
                deterministic_cleanup(s.text),
                s.confidence,
                s.uncertain,
            )
            for s in transcript.segments
        ),
        transcript.provenance,
    )
    store.save_transcript(session.id, "balanced", balanced)
    session.raw_transcript = "raw-transcript.json"
    session.cleaned_transcript = "balanced-transcript.json"
    session.status = "ready"
    store.save_session(session)
    return session
