"""Time dictation jobs through the desktop's two resident model processes.

Starts a speech worker and a lecture (cleanup) worker with the app's `serve`
protocol, loads the models the way the desktop does, then runs each clip of a
dictation manifest (see Make-DictationSamples.ps1) as the window runs a take after
Stop: speech with the dictation formatting, then, for cleanup, `cleanup` on the
lecture worker. It records worker start and model-load times (cold), each job's
time from request to completion, and repeats every pass `--passes` times.

This is the stop-to-text path when no live chunk was reused (the whole take is
recognized after Stop), without the microphone, focus checks or typing into
another app; those need a person (see the host-validation README). The report
holds timings, word counts and checks, never text. `--data-dir` must be a new
folder outside Git and sync; models are read from `--model-root`.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from audio_transcriber.metrics import word_edits
from audio_transcriber.resident import DONE, LOAD_FAILED, LOADED, STARTED

SPEECH_MODEL = "parakeet-tdt-0.6b-v2-int8"
TEXT_MODEL = "qwen2.5-7b-instruct-int4-ov"


class Worker:
    def __init__(self, data_dir: Path, model_root: Path) -> None:
        self.prefix = ["--data-dir", str(data_dir), "--model-root", str(model_root)]
        started = time.perf_counter()
        self.process = subprocess.Popen(  # noqa: S603 - fixed local command
            [sys.executable, "-m", "audio_transcriber.cli", "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.count = 0
        self.output = ""
        self.request({"sync": True})
        self.start_seconds = time.perf_counter() - started

    def request(self, body: dict[str, Any]) -> tuple[int, float]:
        """Send one request; (exit code, seconds until its DONE line)."""
        assert self.process.stdin and self.process.stdout  # noqa: S101
        self.count += 1
        ident = f"r{self.count}"
        started = time.perf_counter()
        self.process.stdin.write(json.dumps({"id": ident, **body}) + "\n")
        self.process.stdin.flush()
        self.output = ""
        while line := self.process.stdout.readline():
            if line.startswith(f"{DONE}{ident} "):
                return int(line.split()[-1]), time.perf_counter() - started
            if line.startswith(LOAD_FAILED):
                raise RuntimeError(line.strip())
            if not line.startswith((STARTED, LOADED)):
                self.output += line
        raise RuntimeError("worker exited")

    def run(self, arguments: list[str]) -> tuple[int, float]:
        return self.request({"run": [*self.prefix, *arguments]})

    def close(self) -> None:
        assert self.process.stdin  # noqa: S101
        self.process.stdin.write(json.dumps({"id": "quit", "quit": True}) + "\n")
        self.process.stdin.close()
        self.process.wait(60)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--cleanup-device", default="AUTO", choices=("AUTO", "CPU", "GPU"))
    parser.add_argument("--style", default="medium", choices=("off", "light", "medium", "heavy"))
    parser.add_argument("--passes", type=int, default=2)
    args = parser.parse_args()
    data_dir = args.data_dir.resolve()
    if data_dir.exists() and any(data_dir.iterdir()):
        parser.error("--data-dir must be new or empty")
    data_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = manifest["cases"]
    common = {"data_dir": str(data_dir), "model_root": str(args.model_root.resolve())}

    speech = Worker(data_dir, args.model_root.resolve())
    _, speech_load = speech.request(
        {"load": [{"kind": "speech", "model": SPEECH_MODEL, "device": "CPU", **common}]}
    )
    text = None
    text_load = None
    if args.style != "off":
        text = Worker(data_dir, args.model_root.resolve())
        _, text_load = text.request(
            {
                "load": [
                    {"kind": "cleanup", "model": TEXT_MODEL, "device": args.cleanup_device} | common
                ]
            }
        )
    rows: list[dict[str, Any]] = []
    for number in range(args.passes):
        for case in cases:
            wav = case["audio_url"].removeprefix("file:///")
            code, speech_seconds = speech.run(
                [
                    "transcribe", wav, "--model", SPEECH_MODEL, "--device", "CPU",
                    "--cleanup", "off", "--cleanup-mode", "dictation",
                    "--formatting", "prose" if text is None else "off",
                ]
            )  # fmt: skip
            match = re.search(r"^session: ([A-Za-z0-9_-]+)\r?$", speech.output, re.MULTILINE)
            if code or match is None:
                rows.append({"pass": number, "case": case["id"], "failed": "speech"})
                continue
            session = match.group(1)
            row: dict[str, Any] = {
                "pass": number,
                "case": case["id"],
                "audio_seconds": case["audio_seconds"],
                "speech_seconds": round(speech_seconds, 3),
            }
            folder = data_dir / "lectures" / session
            raw = json.loads((folder / "raw-transcript.json").read_text(encoding="utf-8"))
            heard = " ".join(s["text"] for s in raw["segments"])
            reference = case["reference_text"]
            row["word_edits"], row["reference_words"] = word_edits(reference, heard)
            if text is not None:
                code, cleanup_seconds = text.run(
                    [
                        "cleanup", session, "--mode", "dictation", "--style", args.style,
                        "--model", TEXT_MODEL, "--device", args.cleanup_device,
                        "--formatting", "prose",
                    ]
                )  # fmt: skip
                row["cleanup_seconds"] = round(cleanup_seconds, 3)
                ai = folder / "ai-transcript.json"
                if code or not ai.is_file():
                    row["failed"] = "cleanup"
                else:
                    saved = json.loads(ai.read_text(encoding="utf-8"))
                    cleaned = " ".join(s["text"] for s in saved["segments"])
                    blocks = saved["transformation"]["blocks"]
                    row["cleanup_kept_source"] = sum(b["used_source"] for b in blocks)
                    row["cleanup_device"] = saved["provenance"]["actual_device"]
                    row["cleanup_word_edits"] = word_edits(reference, cleaned)[0]
                    row["cleanup_warnings"] = sorted({w for b in blocks for w in b["warnings"]})
            rows.append(row)
    speech.close()
    if text is not None:
        text.close()

    def median(key: str, subset: list[dict[str, Any]]) -> float | None:
        values = [r[key] for r in subset if key in r]
        return round(statistics.median(values), 3) if values else None

    first = [r for r in rows if r["pass"] == 0]
    repeat = [r for r in rows if r["pass"] > 0]
    short = [r for r in repeat if r.get("audio_seconds", 0) < 6]
    longer = [r for r in repeat if r.get("audio_seconds", 0) >= 6]
    measured = [r for r in rows if "word_edits" in r and r["pass"] == 0]
    report = {
        "speech_model": SPEECH_MODEL,
        "text_model": TEXT_MODEL if text is not None else None,
        "style": args.style,
        "cleanup_device_requested": args.cleanup_device,
        "clips": len(cases),
        "passes": args.passes,
        "audio_seconds": round(sum(c["audio_seconds"] for c in cases), 1),
        "speech_worker_start_seconds": round(speech.start_seconds, 2),
        "speech_model_load_seconds": round(speech_load, 2),
        "text_model_load_seconds": round(text_load, 2) if text_load is not None else None,
        "median_speech_seconds": {
            "first_pass": median("speech_seconds", first),
            "repeat": median("speech_seconds", repeat),
            "repeat_clips_under_6s": median("speech_seconds", short),
            "repeat_clips_6s_or_more": median("speech_seconds", longer),
        },
        # The worker reuses its answer to a repeated request, so later passes over the
        # same text skip generation: only the first pass times cleanup.
        "median_cleanup_seconds": {
            "first_pass": median("cleanup_seconds", first),
            "first_pass_clips_under_6s": median(
                "cleanup_seconds", [r for r in first if r.get("audio_seconds", 0) < 6]
            ),
            "first_pass_clips_6s_or_more": median(
                "cleanup_seconds", [r for r in first if r.get("audio_seconds", 0) >= 6]
            ),
            "repeat_answer_reused": median("cleanup_seconds", repeat),
        },
        "pooled_speech_wer": round(
            sum(r["word_edits"] for r in measured)
            / max(1, sum(r["reference_words"] for r in measured)),
            4,
        ),
        "failures": [r for r in rows if "failed" in r],
        "rows": rows,
    }
    if text is not None:
        report["pooled_cleanup_wer"] = round(
            sum(r.get("cleanup_word_edits", 0) for r in measured)
            / max(1, sum(r["reference_words"] for r in measured)),
            4,
        )
        report["takes_with_warnings"] = sum(bool(r.get("cleanup_warnings")) for r in measured)
        report["takes_kept_source"] = sum(bool(r.get("cleanup_kept_source")) for r in measured)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
