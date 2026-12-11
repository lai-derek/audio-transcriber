"""The growing capture and final batch cover the same normalized frames."""

from __future__ import annotations

import array
import sys
import wave
from dataclasses import asdict

import pytest

from audio_transcriber.chunking import iter_source_windows
from audio_transcriber.dictation import CapturePCM, normalize_capture
from audio_transcriber.dictation_speech import LiveChunks
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.media import PcmWavDecoder
from audio_transcriber.models import Segment
from audio_transcriber.pipeline import BatchOptions, BatchRunner, ChunkRecognizer
from audio_transcriber.storage import SessionStore, atomic_json


@pytest.mark.parametrize("quiet_boundary", [False, True])
@pytest.mark.parametrize(
    ("kind", "code", "rate", "channels", "base", "offset"),
    [
        ("int16", "h", 16000, 1, 16000, 0),
        ("uint8", "B", 8000, 2, 64, 128),
        ("int32", "i", 44100, 2, 1000000000, 0),
        ("float", "f", 48000, 2, 0.5, 0),
    ],
)
def test_finished_take_covers_every_frame_once(
    tmp_path, monkeypatch, quiet_boundary, kind, code, rate, channels, base, offset
):
    monkeypatch.setattr("audio_transcriber.dictation_speech.DEFAULT_CHUNK_SECONDS", 1.5)
    pcm = CapturePCM(tmp_path / "capture.pcm", rate, channels, kind)
    chunks = LiveChunks(tmp_path, "mock", None, "CPU")
    # Vary the signal so duplicated/missing frames or a shifted resampling grid matter.
    samples = array.array(code)
    for frame in range(rate * 302 // 100):
        quiet = quiet_boundary and rate * 12 // 10 <= frame < rate * 144 // 100
        amplitude = 0 if quiet else base + (frame % 7 if code != "f" else frame % 7 / 100)
        samples.extend(
            [offset + amplitude - channel for channel in range(channels)]
            if code != "f"
            else [amplitude] * channels
        )
    if sys.byteorder != "little":
        samples.byteswap()
    data = samples.tobytes()
    frame_bytes = samples.itemsize * channels
    first_snapshot = rate * 151 // 100 * frame_bytes
    pcm.source.write_bytes(data[:first_snapshot])

    fed = []

    class Engine(MockSpeechEngine):
        def transcribe_samples(self, samples, device="CPU"):
            fed.extend(samples)
            return MockSpeechEngine([Segment(0, 1, "part")]).transcribe_samples(samples, device)

    recognizer = ChunkRecognizer(lambda _: Engine(), "CPU", [])
    first_end = chunks.recognize(pcm, first_snapshot, 0, 0, recognizer)
    assert first_end == (21120 if quiet_boundary else 24000)

    with pcm.source.open("ab") as target:
        target.write(data[first_snapshot:])
    second_end = chunks.recognize(pcm, len(data), 1, first_end, recognizer)
    assert second_end == first_end + 24000

    wav = normalize_capture(pcm.source, tmp_path / "recording.wav", rate, channels, kind)
    store = SessionStore(tmp_path / "engine")
    runner = BatchRunner(
        store,
        lambda _: Engine(),
        [],
        BatchOptions(requested_device="CPU", chunk_seconds=1.5, chunk_strategy="pause-v1"),
    )
    session = runner.run_new(wav, chunks.read)
    assert session.diagnostics["live_chunks_reused"] == 2
    with wave.open(str(wav), "rb") as source:
        expected = array.array("h", source.readframes(source.getnframes()))
    if sys.byteorder != "little":
        expected.byteswap()
    assert fed == [value / 32768.0 for value in expected]
    transcript = store.load_transcript(session.id, "raw")
    assert transcript.text == "part part part"
    assert [s.start for s in transcript.segments] == [0, first_end / 16000, second_end / 16000]
    assert transcript.segments[-1].end == len(expected) / 16000


def test_final_batch_ignores_invalid_or_missing_live_results(tmp_path, monkeypatch):
    monkeypatch.setattr("audio_transcriber.dictation_speech.DEFAULT_CHUNK_SECONDS", 1.5)
    chunks = LiveChunks(tmp_path, "mock", None, "CPU")
    pcm = CapturePCM(tmp_path / "capture.pcm", 16000, 1, "int16")
    pcm.source.write_bytes(b"\x00\x20" * (16000 * 4))
    wav = normalize_capture(pcm.source, tmp_path / "recording.wav", 16000, 1, "int16")
    windows = list(iter_source_windows(PcmWavDecoder().decode(wav), chunks.spec))
    recognizer = ChunkRecognizer(lambda _: MockSpeechEngine(), "CPU", [])
    for first, second in zip(windows, windows[1:], strict=False):
        end = chunks.recognize(
            pcm, pcm.source.stat().st_size, first.index, first.start_frame, recognizer
        )
        assert end == second.start_frame
    invalid = {
        "selection": chunks.selection,
        "window": asdict(windows[1]),
        "result": {
            "device": "CPU",
            "seconds": 0.1,
            "fallback_events": [],
            "segments": [{"start": 0, "end": 1, "text": "outside the window"}],
        },
    }
    atomic_json(chunks.path(1), invalid)
    assert chunks.read(windows[1]) is None
    assert chunks.read(windows[-1]) is None

    store = SessionStore(tmp_path / "engine")
    runner = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(requested_device="CPU", chunk_seconds=1.5, chunk_strategy="pause-v1"),
    )
    session = runner.run_new(wav, chunks.read)
    assert session.diagnostics["live_chunks_reused"] == 1
    assert (
        store.load_transcript(session.id, "raw").text
        == "synthetic transcript " * 2 + "synthetic transcript"
    )
