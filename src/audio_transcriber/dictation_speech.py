"""Speculative dictation recognition and validation against the finished WAV."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from .acquisition import MANIFEST
from .chunking import (
    DEFAULT_CHUNK_SECONDS,
    ChunkSpec,
    ChunkWindow,
    next_window,
    validate_segment_times,
)
from .dictation import CapturePCM
from .models import Segment
from .pipeline import ChunkRecognizer, ChunkResult
from .storage import atomic_json


def dictation_chunk_spec(model: str) -> ChunkSpec:
    spec = MANIFEST.get(model)
    # Keep each engine's tested maximum. Favor a quiet boundary in a long take.
    return ChunkSpec(spec.chunk_seconds if spec else DEFAULT_CHUNK_SECONDS, strategy="pause-v1")


@dataclass(frozen=True)
class LiveChunks:
    job: Path
    model: str
    model_root: Path | None
    device: str

    @property
    def spec(self) -> ChunkSpec:
        return dictation_chunk_spec(self.model)

    def ready(self, pcm: CapturePCM, size: int, start: int) -> bool:
        # Leave one native frame for interpolation and require audio beyond the
        # proposed cut so that the finalized plan makes the same pause decision.
        return pcm.output_frames(pcm.source_frames(size) - 1) > start + round(
            self.spec.chunk_seconds * self.spec.sample_rate
        )

    @property
    def stop_file(self) -> Path:
        return self.job / "stop"

    def path(self, index: int) -> Path:
        return self.job / f"live-chunk-{index}.json"

    def recognize(
        self, pcm: CapturePCM, size: int, index: int, start: int, recognizer: ChunkRecognizer
    ) -> int | None:
        if self.stop_file.exists() or not self.ready(pcm, size, start):
            return None
        frames = pcm.source_frames(size)
        available = pcm.output_frames(frames)
        with pcm.source.open("rb") as raw:

            def samples(first: int, last: int) -> list[float]:
                return [
                    value / 32768.0
                    for block in pcm.blocks(raw, frames, first, last)
                    for value in block
                ]

            window = next_window(index, start, available, self.spec, samples)
            audio = samples(window.start_frame, window.end_frame)
        if self.stop_file.exists():
            return None
        result = recognizer.recognize(audio, window, available / self.spec.sample_rate)
        if self.stop_file.exists():
            return None
        atomic_json(
            self.path(index),
            {
                "selection": self.selection,
                "window": asdict(window),
                "result": asdict(result),
            },
        )
        return window.end_frame

    @property
    def selection(self) -> list[str]:
        return [self.model, str(self.model_root), self.device]

    def read(self, window: ChunkWindow) -> ChunkResult | None:
        try:
            blob = json.loads(self.path(window.index).read_text(encoding="utf-8"))
            if blob["selection"] != self.selection or blob["window"] != asdict(window):
                return None
            result = ChunkResult(**blob["result"])
            if not isinstance(result.segments, list):
                return None
            for item in result.segments:
                segment = Segment(**item)
                if (
                    not math.isfinite(segment.start)
                    or not math.isfinite(segment.end)
                    or not isinstance(segment.text, str)
                ):
                    return None
            validate_segment_times(result.segments, window, window.end_seconds)
            if (
                not isinstance(result.device, str)
                or not math.isfinite(result.seconds)
                or result.seconds < 0
                or not isinstance(result.fallback_events, list)
                or any(
                    not isinstance(event["requested_device"], str)
                    or not isinstance(event["error_category"], str)
                    for event in result.fallback_events
                )
            ):
                return None
            return result
        except OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError:
            return None
