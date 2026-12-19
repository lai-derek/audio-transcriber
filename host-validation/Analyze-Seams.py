"""Count words lost where the app cut the audio, for `audio-transcriber evaluate` runs.

Reads the sessions an evaluation left in `--data-dir` and the manifest it ran.
Each output word is tagged with the cut that produced it (from the session's
chunk records). After aligning the normalized reference to the output, a run of
missing reference words counts as a seam deletion when the output words on its
two sides came from different cuts. With `--edge-words N`, it also counts the
edits away from the first and last N reference words: clips cut from longer
recordings start and end mid-word, so their edges measure the cut, not the model.
`--compare A B` adds the paired difference in interior WER (A minus B) with a 95%
bootstrap interval over cases (10,000 resamples, fixed seed). Prints counts only,
never text.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from audio_transcriber.metrics import normalized_words


def align(reference: list[str], hypothesis: list[str]) -> list[tuple[str, int, int]]:
    """Edit operations (M, S, D, I) with reference and hypothesis positions, in order."""
    previous = list(range(len(hypothesis) + 1))
    moves = [bytearray([3] * (len(hypothesis) + 1))]
    for i, word in enumerate(reference, 1):
        current = [i]
        move = bytearray(len(hypothesis) + 1)
        move[0] = 2
        for j, candidate in enumerate(hypothesis, 1):
            cost, step = previous[j - 1] + (word != candidate), int(word != candidate)
            if previous[j] + 1 < cost:
                cost, step = previous[j] + 1, 2
            if current[-1] + 1 < cost:
                cost, step = current[-1] + 1, 3
            current.append(cost)
            move[j] = step
        moves.append(move)
        previous = current
    operations = []
    i, j = len(reference), len(hypothesis)
    while i or j:
        step = moves[i][j]
        if i and j and step in (0, 1):
            i, j = i - 1, j - 1
            operations.append(("S" if step else "M", i, j))
        elif i and step == 2:
            i -= 1
            operations.append(("D", i, j))
        else:
            j -= 1
            operations.append(("I", i, j))
    return operations[::-1]


def tagged_words(session_dir: Path) -> tuple[list[str], list[int], int]:
    session = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    raw = json.loads((session_dir / "raw-transcript.json").read_text(encoding="utf-8"))
    counts = [int(record["segments"]) for record in session["diagnostics"]["chunk_records"]]
    if sum(counts) != len(raw["segments"]):
        raise ValueError(f"{session_dir.name}: chunk records do not cover the transcript")
    chunks = [index for index, count in enumerate(counts) for _ in range(count)]
    words: list[str] = []
    owner: list[int] = []
    for chunk, segment in zip(chunks, raw["segments"], strict=True):
        found = normalized_words(segment["text"])
        words += found
        owner += [chunk] * len(found)
    return words, owner, len(counts)


def analyze(
    reference: list[str], words: list[str], owner: list[int], cuts: int, edge: int = 0
) -> dict[str, Any]:
    totals = {"M": 0, "S": 0, "D": 0, "I": 0}
    seam_runs = seam_words = interior_edits = 0
    run: list[tuple[str, int, int]] = []
    operations = align(reference, words)
    for index, operation in enumerate([*operations, ("M", -1, len(words))]):
        if index < len(operations):
            totals[operation[0]] += 1
            # An insertion sits before reference word i; it is interior between words.
            low = operation[1] - 1 if operation[0] == "I" else operation[1]
            if operation[0] != "M" and edge <= low and operation[1] < len(reference) - edge:
                interior_edits += 1
        if operation[0] == "D":
            run.append(operation)
            continue
        if run:
            after = run[-1][2]  # The output position following the missing words.
            if 0 < after < len(words) and owner[after - 1] != owner[after]:
                seam_runs += 1
                seam_words += len(run)
            run = []
    return {
        "reference_words": len(reference),
        "output_words": len(words),
        "cuts": cuts,
        "substitutions": totals["S"],
        "deletions": totals["D"],
        "insertions": totals["I"],
        "seam_deletion_runs": seam_runs,
        "seam_deleted_words": seam_words,
        "interior_reference_words": max(0, len(reference) - 2 * edge),
        "interior_edits": interior_edits,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--edge-words", type=int, default=0)
    parser.add_argument("--compare", nargs=2, metavar=("MODEL_A", "MODEL_B"))
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in manifest["cases"]}
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for session_dir in sorted((args.data_dir / "lectures").iterdir()):
        path = session_dir / "session.json"
        if not path.is_file() or not (session_dir / "raw-transcript.json").is_file():
            continue
        session = json.loads(path.read_text(encoding="utf-8"))
        case_id = next((c for c in cases if session.get("title", "").startswith(c + "-")), None)
        if case_id is None or session.get("status") != "ready":
            continue
        words, owner, cuts = tagged_words(session_dir)
        reference = normalized_words(cases[case_id]["reference_text"])
        row = analyze(reference, words, owner, cuts, args.edge_words)
        by_model[session["diagnostics"]["model_id"]].append({"case": case_id, **row})
    summary = {}
    for model, rows in by_model.items():
        keys = [k for k in rows[0] if k != "case"]
        totals = {k: sum(r[k] for r in rows) for k in keys}
        if args.edge_words:
            totals["interior_wer"] = round(
                totals["interior_edits"] / max(1, totals["interior_reference_words"]), 4
            )
        summary[model] = {"cases": len(rows), **totals}
    result: dict[str, Any] = {"summary": summary}
    if args.compare:
        result["comparison"] = compare(by_model, *args.compare)
    print(json.dumps({**result, "cases": by_model}, indent=2))


def compare(by_model: dict[str, list[dict[str, Any]]], first: str, second: str) -> dict[str, Any]:
    a = {row["case"]: row for row in by_model[first]}
    b = {row["case"]: row for row in by_model[second]}
    cases = sorted(a.keys() & b.keys())

    def difference(sample: list[str]) -> float:
        words = sum(a[c]["interior_reference_words"] for c in sample) or 1
        edits = sum(a[c]["interior_edits"] - b[c]["interior_edits"] for c in sample)
        return edits / words

    generator = random.Random(0)  # noqa: S311 - repeatable resampling, not security
    draws = sorted(difference([generator.choice(cases) for _ in cases]) for _ in range(10_000))
    return {
        "a": first,
        "b": second,
        "cases": len(cases),
        "interior_wer_difference": round(difference(cases), 4),
        "interval_95": [round(draws[249], 4), round(draws[9749], 4)],
        "cases_a_better": sum(a[c]["interior_edits"] < b[c]["interior_edits"] for c in cases),
        "cases_b_better": sum(a[c]["interior_edits"] > b[c]["interior_edits"] for c in cases),
    }


if __name__ == "__main__":
    main()
