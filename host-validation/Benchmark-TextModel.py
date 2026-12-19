"""Time one AI cleanup job under one text-pipeline configuration, in a fresh process.

The input is a saved Original transcript (`raw-transcript.json`); every run of a
comparison uses the same file, model folder, prompt version, level and device.
Configurations:

- `current`: what the app ships (requests sent together, prompt lookup, 16-bit
  key/value cache on the GPU)
- `batching`: requests sent together, no prompt lookup
- `lookup-u8kv`: as `current`, but with the GPU's default (8-bit) key/value cache
- `sequential`: one request at a time through a stateful pipeline (before batching)

Each run appends one JSON line to `--report` with timings, the process's peak
memory, block checks, stray "!" counts and text hashes, never text. With
`--reference`, it adds the cleanup's word error against that human transcript.
`--private-output` keeps the cleaned text for review; keep it outside Git.
`--with-notes` then writes Mixed notes from the cleaned text with the same loaded
model, as the app does next, and reports their time and checks separately.
Only `current` uses `--cache-root` (one compiled cache, about 4 GB); the others
compile without a cache, so their load time is reported but not comparable.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import platform
import time
from collections import Counter
from ctypes import wintypes
from pathlib import Path
from typing import Any

from audio_transcriber import ai_cleanup
from audio_transcriber.ai_cleanup import LocalCleanupModel, clean_segments
from audio_transcriber.metrics import word_edits
from audio_transcriber.models import Segment

CONFIGS = ("current", "batching", "lookup-u8kv", "sequential")


class BenchModel(LocalCleanupModel):
    def __init__(self, config: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.config = config

    def _load(self) -> None:
        if self.config == "current" or self.pipeline is not None:
            super()._load()
            return
        import openvino_genai as genai  # type: ignore[import-untyped]

        started = time.perf_counter()
        try:
            if self.config == "sequential":
                self.pipeline = genai.LLMPipeline(str(self.model_dir), self.device, {})
                return
            config: dict[str, Any] = {}
            if self.config == "batching" and self.device == "GPU":
                config["KV_CACHE_PRECISION"] = "f16"
            if self.config == "lookup-u8kv":
                config["prompt_lookup"] = True
            scheduler = genai.SchedulerConfig()
            scheduler.cache_size = ai_cleanup.KV_CACHE_GB
            self.pipeline = genai.ContinuousBatchingPipeline(
                str(self.model_dir), scheduler, self.device, config
            )
        finally:
            self.load_seconds += time.perf_counter() - started

    def _generate(self, texts, mode, style, progress=None):  # type: ignore[no-untyped-def]
        if self.config != "sequential":
            return super()._generate(texts, mode, style, progress)
        self._load()
        return [self._generate_one(text, mode, style) for text in texts]


class Memory(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def memory_gib() -> dict[str, float] | None:
    if platform.system() != "Windows":
        return None
    counters = Memory()
    counters.cb = ctypes.sizeof(counters)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi")
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    if not psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        return None
    gib = 1024**3
    return {
        "peak_working_set_gib": round(counters.PeakWorkingSetSize / gib, 2),
        "peak_private_gib": round(counters.PeakPagefileUsage / gib, 2),
    }


def on_ac_power() -> bool | None:
    class Status(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("SystemStatusFlag", ctypes.c_byte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    if platform.system() != "Windows":
        return None
    status = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):  # type: ignore[attr-defined]
        return None
    return {0: False, 1: True}.get(status.ACLineStatus)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", choices=CONFIGS, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--transcript", type=Path, required=True, help="raw-transcript.json")
    parser.add_argument("--device", default="GPU", choices=("CPU", "GPU"))
    parser.add_argument("--style", default="medium", choices=ai_cleanup.STYLES)
    parser.add_argument("--mode", default="lecture", choices=ai_cleanup.MODES)
    parser.add_argument("--reference", type=Path, help="UTF-8 human transcript")
    parser.add_argument("--cache-root", type=Path, help="compiled cache, `current` only")
    parser.add_argument("--report", type=Path, required=True, help="JSON lines, appended")
    parser.add_argument("--private-output", type=Path, help="folder for the cleaned text")
    parser.add_argument("--label", default="", help="free text stored with the run")
    parser.add_argument("--with-notes", action="store_true", help="also write Mixed notes")
    args = parser.parse_args()

    started = time.perf_counter()
    import openvino as ov  # type: ignore[import-untyped]
    import openvino_genai as genai

    saved = json.loads(args.transcript.read_text(encoding="utf-8"))
    segments = tuple(
        Segment(float(s["start"]), float(s["end"]), str(s["text"])) for s in saved["segments"]
    )
    if args.config == "batching":
        # Without prompt lookup the pipeline takes no drafted tokens.
        ai_cleanup.LOOKUP_TOKENS, ai_cleanup.LOOKUP_NGRAM = 0, 0
    cache = args.cache_root if args.config == "current" else None
    cache_was_warm = bool(cache and cache.is_dir() and any(cache.rglob("*.blob")))
    model = BenchModel(args.config, args.model_dir, args.device, cache)
    model.load()
    loaded = time.perf_counter()
    output, records = clean_segments(segments, model, args.mode, args.style)
    finished = time.perf_counter()
    notes: list[str] = []
    notes_warnings: Counter[str] = Counter()
    notes_seconds = None
    if args.with_notes:
        from audio_transcriber.ai_cleanup import prefetch
        from audio_transcriber.formatting import FALLBACK, notes_blocks, write_notes

        started_notes = time.perf_counter()
        blocks = notes_blocks(output)
        prefetch(model, [block.text for block in blocks], "format", "mixed")
        kept_source = 0
        for block in blocks:
            body, found = write_notes(model, "mixed", block.text, "\n\n".join(notes))
            notes.append(body)
            notes_warnings.update(found)
            kept_source += bool(set(found) & FALLBACK)
        notes_seconds = time.perf_counter() - started_notes

    source_text = " ".join(s.text for s in segments)
    cleaned_text = " ".join(s.text for s in output)
    reasons = Counter(reason for record in records for reason in record["warnings"])
    groups = ai_cleanup.source_blocks(segments)
    stray = sum(
        max(0, new.text.count("!") - old.text.count("!"))
        for old, new in zip(groups, output, strict=True)
    )
    run: dict[str, Any] = {
        "label": args.label,
        "config": args.config,
        "requested_device": args.device,
        "actual_device": model.device,
        "fallback": model.fallback_reason,
        "style": args.style,
        "mode": args.mode,
        "prompt_version": ai_cleanup.PROMPT_VERSION,
        "openvino": ov.get_version(),
        "openvino_genai": genai.__version__,
        "model": args.model_dir.name,
        "transcript_sha256": hashlib.sha256(args.transcript.read_bytes()).hexdigest(),
        "compiled_cache": "none" if cache is None else ("warm" if cache_was_warm else "cold"),
        "ac_power": on_ac_power(),
        "startup_seconds": round(loaded - started - model.load_seconds, 2),
        "load_seconds": round(model.load_seconds, 2),
        "cleanup_seconds": round(finished - loaded, 2),
        "blocks": len(records),
        "blocks_kept_source": sum(record["used_source"] for record in records),
        "runaway_blocks": reasons.get("runaway-output", 0),
        "warnings": dict(sorted(reasons.items())),
        "stray_exclamations": stray,
        "output_sha256": digest(cleaned_text),
        "memory": memory_gib(),
    }
    if args.with_notes:
        joined = "\n\n".join(notes)
        run.update(
            notes_seconds=round(notes_seconds or 0.0, 2),
            notes_blocks=len(notes),
            notes_kept_source=kept_source,
            notes_warnings=dict(sorted(notes_warnings.items())),
            notes_number_flags=joined.count("check this number"),
            notes_stray_exclamations=max(0, joined.count("!") - cleaned_text.count("!")),
            notes_sha256=digest(joined),
        )
    if args.reference:
        reference = args.reference.read_text(encoding="utf-8")
        for name, text in (("source", source_text), ("cleanup", cleaned_text)):
            edits, words = word_edits(reference, text)
            run[f"{name}_wer"] = round(edits / max(1, words), 4)
    if args.private_output:
        args.private_output.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S")
        (args.private_output / f"{stamp}-{args.config}.txt").write_text(
            "\n\n".join(s.text for s in output), encoding="utf-8"
        )
        if notes:
            (args.private_output / f"{stamp}-{args.config}-notes.md").write_text(
                "\n\n".join(notes), encoding="utf-8"
            )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(run) + "\n")
    print(json.dumps(run, indent=2))


if __name__ == "__main__":
    main()
