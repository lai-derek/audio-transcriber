"""Manifest-driven evaluation of candidate models on public lecture material.

Evaluation media is never bundled: manifests reference official sources with
license, checksum, and expected size. Downloads are explicit evaluation actions;
ordinary transcription remains offline.

Scoring: both sides are normalized (`metrics.NORMALIZATION`); a case's WER is its
word edits over its reference words, and a model's WER pools edits and reference
words over all cases, so long cases weigh by their length. `rtf` is recognition
time over audio time; `rtf_end_to_end` is the wall time from import to a saved
transcript, decoding included, over audio time.

Selection policy (recorded per candidate):
1. compare at least two models on identical measured cases and one device;
2. reject a model whose pooled end-to-end RTF (all wall time over all audio) is
   >= 1.0 and prefer <= 0.5; a single short clip's RTF is mostly fixed per-job cost,
   so it decides nothing on its own;
3. among eligible models choose the lowest pooled word error rate.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

from .metrics import NORMALIZATION, cer, normalized_words, wer, word_edits

EVAL_SCHEMA_VERSION = 1
READ_CHUNK = 1024 * 1024


class EvaluationError(Exception):
    pass


@dataclass
class CaseResult:
    case_id: str
    model_id: str
    requested_device: str
    actual_device: str
    wer: float | None = None
    cer: float | None = None
    rtf: float | None = None
    word_edits: int | None = None
    reference_words: int | None = None
    strict_wer: float | None = None
    elapsed_seconds: float | None = None
    rtf_end_to_end: float | None = None
    load_seconds: float | None = None
    inference_seconds: float | None = None
    audio_seconds: float | None = None
    peak_memory_mb: float | None = None
    runtime_version: str | None = None
    status: str = "measured"
    notes: str = ""


@dataclass
class EvaluationReport:
    schema_version: int = EVAL_SCHEMA_VERSION
    manifest_name: str = ""
    results: list[CaseResult] = field(default_factory=list)
    selection: dict[str, Any] = field(default_factory=dict)
    model_loads: dict[str, float | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "manifest": self.manifest_name,
            "scoring": {
                "normalization": NORMALIZATION,
                "wer": "word edits / reference words; pooled over cases per model",
                "rtf": "recognition seconds / audio seconds",
                "rtf_end_to_end": "import to saved transcript, decoding included",
            },
            "results": [asdict(r) for r in self.results],
            "model_load_seconds": self.model_loads,
            "pooled": pooled(self.results),
            "selection": self.selection,
        }


def load_manifest(path: Path) -> dict[str, Any]:
    value: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    if value.get("schema_version") != EVAL_SCHEMA_VERSION:
        raise EvaluationError("unsupported evaluation manifest schema version")
    if not isinstance(value.get("cases"), list) or not value["cases"]:
        raise EvaluationError("evaluation manifest must declare at least one case")
    required = {
        "id",
        "audio_url",
        "audio_sha256",
        "expected_size_bytes",
        "license",
        "official_source",
        "reference_text",
        "reference_provenance",
    }
    for index, case in enumerate(value["cases"]):
        missing = required - set(case)
        if missing:
            raise EvaluationError(f"case {index} is missing fields: {sorted(missing)}")
    return cast(dict[str, Any], value)


def fetch_case_audio(case: dict[str, Any], destination_dir: Path) -> Path:
    """Explicit download of one declared public evaluation file, verified on arrival."""
    parsed = urllib.parse.urlsplit(str(case["audio_url"]))
    if parsed.scheme not in ("https", "file"):
        raise EvaluationError("evaluation audio URL must use https or file")
    destination_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(case["audio_url"].encode()).hexdigest()[:16]
    suffix = Path(str(case["audio_url"]).split("?")[0]).suffix or ".bin"
    target = destination_dir / f"{case['id']}-{digest}{suffix}"
    if target.is_file():
        _verify_file(target, case)
        return target
    temporary = destination_dir / f".{target.name}.part"
    received = 0
    try:
        with (
            urllib.request.urlopen(  # noqa: S310 - scheme validated to https/file above
                str(case["audio_url"]), timeout=300
            ) as response,
            temporary.open("wb") as out,
        ):
            while chunk := response.read(READ_CHUNK):
                received += len(chunk)
                if received > int(case["expected_size_bytes"]) * 2 + 1024 * 1024:
                    raise EvaluationError(
                        f"download for case '{case['id']}' exceeded its size limit"
                    )
                out.write(chunk)
        _verify_file(temporary, case)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    temporary.rename(target)
    return target


def _verify_file(path: Path, case: dict[str, Any]) -> None:
    size = path.stat().st_size
    if size != int(case["expected_size_bytes"]):
        raise EvaluationError(
            f"'{case['id']}' size mismatch ({size} != {case['expected_size_bytes']})"
        )
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(READ_CHUNK):
            digest.update(chunk)
    if digest.hexdigest() != case["audio_sha256"]:
        raise EvaluationError(f"'{case['id']}' failed its SHA-256 check")


def peak_memory_mb() -> float | None:
    if sys.platform == "win32":
        # The Windows validation harness measures process peak working set.
        return None
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        # Linux reports KiB; macOS reports bytes.
        scale = 1024.0 if sys.platform != "darwin" else 1024.0 * 1024.0
        return round(usage.ru_maxrss / scale, 2)
    except OSError, ValueError:
        return None


def _speed(item: CaseResult) -> float | None:
    return item.rtf_end_to_end if item.rtf_end_to_end is not None else item.rtf


def pooled(results: list[CaseResult]) -> dict[str, dict[str, Any]]:
    """Per model: pooled WER, total audio and times, and mean case WER for comparison."""
    summary: dict[str, dict[str, Any]] = {}
    for model_id in dict.fromkeys(item.model_id for item in results):
        group = [r for r in results if r.model_id == model_id and r.status == "measured"]
        edits = sum(r.word_edits or 0 for r in group)
        words = sum(r.reference_words or 0 for r in group)
        audio = sum(r.audio_seconds or 0.0 for r in group)
        recognition = sum(r.inference_seconds or 0.0 for r in group)
        elapsed = sum(r.elapsed_seconds or 0.0 for r in group)
        summary[model_id] = {
            "cases": len(group),
            "failed_cases": sum(r.model_id == model_id and r.status != "measured" for r in results),
            "word_edits": edits,
            "reference_words": words,
            "pooled_wer": round(edits / words, 4) if words else None,
            "mean_case_wer": (
                round(sum(r.wer or 0.0 for r in group) / len(group), 4) if group else None
            ),
            "audio_seconds": round(audio, 3),
            "recognition_seconds": round(recognition, 3),
            "elapsed_seconds": round(elapsed, 3),
            "rtf": round(recognition / audio, 4) if audio else None,
            "rtf_end_to_end": round(elapsed / audio, 4) if audio and elapsed else None,
        }
    return summary


def select_model(results: list[CaseResult]) -> dict[str, Any]:
    """Compare complete, matched case sets on the same device by pooled WER."""
    groups: dict[str, list[CaseResult]] = {}
    for result in results:
        groups.setdefault(result.model_id, []).append(result)
    case_ids = {result.case_id for result in results}
    comparable = len(groups) >= 2 and bool(case_ids)
    for group in groups.values():
        comparable &= (
            len(group) == len(case_ids)
            and {item.case_id for item in group} == case_ids
            and all(
                item.status == "measured"
                and item.word_edits is not None
                and item.reference_words is not None
                and _speed(item) is not None
                for item in group
            )
        )
    comparable &= len({item.actual_device for item in results}) == 1
    totals = pooled(results)

    def speed(model_id: str) -> float | None:
        total = totals[model_id]
        value = total["rtf_end_to_end"] if total["rtf_end_to_end"] is not None else total["rtf"]
        return None if value is None else float(value)

    rejected_rtf = sorted(
        model_id for model_id in groups if (value := speed(model_id)) is not None and value >= 1.0
    )
    eligible = sorted(model_id for model_id in groups if model_id not in rejected_rtf)
    if not comparable:
        return {
            "rejected_real_time_or_slower": rejected_rtf,
            "eligible_ids": [],
            "preferred_rtf_le_05": False,
            "selected_model_id": None,
            "note": "Compare at least two models on identical measured cases and one device.",
        }
    preferred = [
        model_id for model_id in eligible if (value := speed(model_id)) is not None and value <= 0.5
    ]
    pool = preferred or eligible
    chosen = min(pool, key=lambda model_id: totals[model_id]["pooled_wer"] or 0.0) if pool else None
    return {
        "rejected_real_time_or_slower": rejected_rtf,
        "eligible_ids": eligible,
        "preferred_rtf_le_05": bool(preferred),
        "selected_model_id": chosen,
        "note": (
            "No eligible model met the measured real-time requirement."
            if chosen is None
            else "Provisional selection by pooled WER on matched cases; review reference quality."
        ),
    }


def evaluate_case(
    case: dict[str, Any],
    audio_path: Path,
    transcribe: Callable[[Path], tuple[str, float, float | None, str, str]],
) -> CaseResult:
    """Measure one case. `transcribe` returns (hypothesis, inference s, load s|None,
    actual device, runtime version)."""
    result = CaseResult(
        case_id=str(case["id"]),
        model_id=str(case.get("model_id", "")),
        requested_device=str(case.get("device", "auto")),
        actual_device="unmeasured",
    )
    try:
        started = time.perf_counter()
        hypothesis, inference_seconds, load_seconds, device, runtime = transcribe(audio_path)
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        result.actual_device = device
        result.runtime_version = runtime
        result.load_seconds = load_seconds
        result.inference_seconds = round(inference_seconds, 3)
        result.audio_seconds = float(case.get("audio_seconds", 0.0)) or None
        if result.audio_seconds:
            result.rtf = round(inference_seconds / result.audio_seconds, 4)
            result.rtf_end_to_end = round(result.elapsed_seconds / result.audio_seconds, 4)
        reference = str(case["reference_text"])
        result.word_edits, result.reference_words = word_edits(reference, hypothesis)
        result.wer = round(result.word_edits / max(1, result.reference_words), 4)
        result.strict_wer = round(wer(reference, hypothesis), 4)
        result.cer = round(
            cer(" ".join(normalized_words(reference)), " ".join(normalized_words(hypothesis))),
            4,
        )
        result.peak_memory_mb = peak_memory_mb()
    except Exception as error:  # noqa: BLE001 - a failed case is data, not a crash
        result.status = "failed"
        result.notes = type(error).__name__
    return result


def write_report(report: EvaluationReport, destination: Path) -> None:
    from .storage import atomic_json

    atomic_json(destination, report.to_dict())
