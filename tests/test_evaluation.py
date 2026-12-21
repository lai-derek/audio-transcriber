from __future__ import annotations

import hashlib
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from audio_transcriber import cli
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.evaluate import (
    CaseResult,
    EvaluationError,
    EvaluationReport,
    evaluate_case,
    fetch_case_audio,
    load_manifest,
    pooled,
    select_model,
    write_report,
)
from audio_transcriber.metrics import normalized_words, wer, word_edits


def valid_case(tmp_path: Path, audio: Path) -> dict:
    return {
        "id": "case-1",
        "audio_url": audio.as_uri(),
        "audio_sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
        "expected_size_bytes": audio.stat().st_size,
        "license": "CC-BY",
        "official_source": "https://example.com/lecture",
        "reference_text": "the integral of x is x squared over two",
        "reference_provenance": "official lecture transcript",
        "preparation": "decode to mono 16 kHz",
        "audio_seconds": 10.0,
        "model_id": "mock",
    }


def manifest_file(tmp_path: Path, case: dict) -> Path:
    path = tmp_path / "eval-manifest.json"
    path.write_text(
        json.dumps({"schema_version": 1, "name": "synthetic", "cases": [case]}),
        encoding="utf-8",
    )
    return path


def test_manifest_validation(tmp_path: Path, silent_wav: Path) -> None:
    load_manifest(manifest_file(tmp_path, valid_case(tmp_path, silent_wav)))
    bad = {"schema_version": 1, "name": "x", "cases": [{"id": "incomplete"}]}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(EvaluationError, match="missing fields"):
        load_manifest(path)
    path.write_text(json.dumps({"schema_version": 9, "cases": []}))
    with pytest.raises(EvaluationError, match="schema version"):
        load_manifest(path)


def test_fetch_verifies_checksum_and_size(tmp_path: Path, silent_wav: Path) -> None:
    case = valid_case(tmp_path, silent_wav)
    fetched = fetch_case_audio(case, tmp_path / "media")
    assert fetched.is_file()
    # Cached second fetch skips the network entirely.
    again = fetch_case_audio(case, tmp_path / "media")
    assert again == fetched
    tampered = dict(case)
    tampered["expected_size_bytes"] = 999
    with pytest.raises(EvaluationError, match="size mismatch"):
        fetch_case_audio(tampered, tmp_path / "media2")
    wrong_hash = dict(case)
    wrong_hash["audio_sha256"] = "0" * 64
    with pytest.raises(EvaluationError, match="SHA-256"):
        fetch_case_audio(wrong_hash, tmp_path / "media3")


def test_evaluate_case_measures_accuracy_and_speed(tmp_path: Path, silent_wav: Path) -> None:
    case = valid_case(tmp_path, silent_wav)
    case["reference_text"] = "hello world"

    def transcribe(path: Path):
        return ("hello world", 2.0, 0.5, "CPU", "test-runtime")

    result = evaluate_case(case, silent_wav, transcribe)
    assert result.status == "measured"
    assert result.wer == 0.0
    assert (result.word_edits, result.reference_words) == (0, 2)
    assert result.rtf == pytest.approx(0.2)
    assert result.elapsed_seconds is not None
    assert result.rtf_end_to_end == pytest.approx(result.elapsed_seconds / 10.0, abs=1e-4)
    assert result.actual_device == "CPU"
    assert result.runtime_version == "test-runtime"
    if sys.platform == "win32":
        assert result.peak_memory_mb is None
    else:
        assert result.peak_memory_mb and result.peak_memory_mb > 0


def scored(case: str, model: str, edits: int, words: int, rtf: float) -> CaseResult:
    return CaseResult(
        case, model, "CPU", "CPU", wer=edits / words, rtf=rtf, word_edits=edits,
        reference_words=words, audio_seconds=100.0, inference_seconds=rtf * 100,
        elapsed_seconds=rtf * 100, rtf_end_to_end=rtf,
    )  # fmt: skip


def test_selection_policy_rejects_real_time_or_slower() -> None:
    results = [
        scored("a", "slow-model", 5, 100, 1.2),
        scored("b", "slow-model", 2, 100, 1.0),
        scored("a", "mid-model", 8, 100, 0.7),
        scored("b", "mid-model", 8, 100, 0.7),
        scored("a", "good-model", 12, 100, 0.4),
        scored("b", "good-model", 12, 100, 0.4),
        scored("a", "better-wer", 3, 100, 0.45),
        scored("b", "better-wer", 13, 100, 0.45),
    ]
    selection = select_model(results)
    assert selection["rejected_real_time_or_slower"] == ["slow-model"]
    assert selection["preferred_rtf_le_05"] is True
    # Among complete preferred models, lowest pooled WER wins.
    assert selection["selected_model_id"] == "better-wer"


def test_selection_pools_word_edits_instead_of_averaging_case_rates() -> None:
    # A short clip's rate must not outweigh a long recording.
    results = [
        scored("short", "a", 1, 10, 0.1),
        scored("long", "a", 100, 1000, 0.1),
        scored("short", "b", 5, 10, 0.1),
        scored("long", "b", 50, 1000, 0.1),
    ]
    totals = pooled(results)
    assert totals["a"]["pooled_wer"] == pytest.approx(101 / 1010, abs=1e-4)
    assert totals["b"]["pooled_wer"] == pytest.approx(55 / 1010, abs=1e-4)
    assert totals["a"]["mean_case_wer"] < totals["b"]["mean_case_wer"]
    assert select_model(results)["selected_model_id"] == "b"


def test_real_time_eligibility_uses_pooled_time_not_one_short_clip() -> None:
    # Fixed per-job cost makes one 5-second clip slow; over all audio the model is fast.
    results = [
        scored("short", "a", 1, 10, 0.7),
        scored("long", "a", 5, 100, 0.1),
        scored("short", "b", 3, 10, 0.2),
        scored("long", "b", 20, 100, 0.2),
    ]
    for item in results:
        item.audio_seconds = 5.0 if item.case_id == "short" else 300.0
        item.elapsed_seconds = item.rtf_end_to_end * item.audio_seconds
    selection = select_model(results)
    assert selection["preferred_rtf_le_05"] is True
    assert selection["selected_model_id"] == "a"


def test_end_to_end_time_decides_real_time_eligibility() -> None:
    fast_recognition_slow_decode = CaseResult(
        "a", "m", "CPU", "CPU", wer=0.1, rtf=0.2, word_edits=1, reference_words=10,
        audio_seconds=10.0, inference_seconds=2.0, elapsed_seconds=15.0, rtf_end_to_end=1.5,
    )  # fmt: skip
    selection = select_model([fast_recognition_slow_decode, scored("a", "n", 2, 10, 0.3)])
    assert selection["rejected_real_time_or_slower"] == ["m"]
    assert selection["selected_model_id"] == "n"


def test_scoring_ignores_punctuation_case_and_number_form() -> None:
    reference = "In 1995 we spent forty-two dollars, about 3.5 percent; um, okay."
    hypothesis = "in nineteen ninety five, we spent $42 -- about three point five % OK"
    assert normalized_words(reference) == normalized_words(hypothesis)
    assert word_edits(reference, hypothesis) == (0, len(normalized_words(reference)))
    assert word_edits("the 2nd test", "the second best") == (1, 3)
    assert wer("Hello, world.", "hello world") == 1.0  # The strict form still counts them.


def test_selection_without_representative_results_declares_nothing() -> None:
    empty = select_model([])
    assert empty["selected_model_id"] is None
    assert "at least two models" in empty["note"]
    only_slow = select_model([CaseResult("a", "m", "auto", "CPU", wer=0.1, rtf=2.0)])
    assert only_slow["eligible_ids"] == []
    only_fast = select_model([CaseResult("a", "m", "CPU", "CPU", wer=0.1, rtf=0.2)])
    assert only_fast["selected_model_id"] is None


def test_selection_requires_matched_cases() -> None:
    results = [
        scored("a", "tiny", 1, 10, 0.3),
        scored("a", "base", 1, 20, 0.4),
        scored("b", "base", 1, 20, 0.4),
    ]
    assert select_model(results)["selected_model_id"] is None


def test_report_write_is_atomic_json(tmp_path: Path) -> None:
    report = EvaluationReport(manifest_name="demo", results=[], selection={})
    destination = tmp_path / "report.json"
    write_report(report, destination)
    value = json.loads(destination.read_text())
    assert value["manifest"] == "demo"


def test_failed_evaluation_writes_report_and_returns_failure(
    tmp_path: Path, silent_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingEngine(MockSpeechEngine):
        def transcribe_samples(self, samples: list[float], device: str = "CPU"):
            raise RuntimeError("synthetic inference failure")

    monkeypatch.setattr(
        cli,
        "make_engine_provider",
        lambda model_id, data_dir, model_root=None: lambda device: FailingEngine(),
    )
    monkeypatch.setattr(cli, "resolve_device", lambda *args: ("CPU", []))
    manifest = manifest_file(tmp_path, valid_case(tmp_path, silent_wav))
    result = cli.run_evaluate(
        Namespace(manifest=manifest, model=["mock"], device="CPU"), tmp_path / "data"
    )
    report = json.loads(
        (tmp_path / "data" / "evaluation" / "reports" / "eval-manifest.report.json").read_text()
    )
    assert result == 1
    assert report["results"][0]["status"] == "failed"
    assert report["selection"]["selected_model_id"] is None


def test_evaluate_compares_models_on_the_same_cases(tmp_path: Path, silent_wav: Path) -> None:
    case = valid_case(tmp_path, silent_wav)
    case["audio_seconds"] = 1.0
    manifest = manifest_file(tmp_path, case)
    data = tmp_path / "data"
    result = cli.run_evaluate(
        Namespace(manifest=manifest, model=["mock", "mock"], device="CPU"), data
    )
    report = json.loads((data / "evaluation" / "reports" / "eval-manifest.report.json").read_text())
    assert result == 0
    assert len(report["results"]) == 2
    assert report["pooled"]["mock"]["cases"] == 2
    assert "normalization" in report["scoring"]
    assert report["model_load_seconds"]["mock"] is not None
