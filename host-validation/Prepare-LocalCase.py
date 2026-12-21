"""Build a one-case evaluation manifest for a local, shareable recording.

Use it for public material already on disk (for example a TED-LIUM talk and its
manual transcript) or a recording you are allowed to evaluate. The manifest pins
the audio by size and SHA-256 and records its licence and the reference's
provenance. It contains the reference text, so keep it outside Git with the audio.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import wave
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True)
    parser.add_argument("--audio", type=Path, required=True, help="mono 16 kHz PCM WAV")
    parser.add_argument("--reference", type=Path, required=True, help="UTF-8 reference text")
    parser.add_argument("--license", required=True)
    parser.add_argument("--source", required=True, help="official source URL")
    parser.add_argument("--provenance", required=True, help="who wrote the reference, and how")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with wave.open(str(args.audio), "rb") as recording:
        if recording.getnchannels() != 1 or recording.getframerate() != 16000:
            raise ValueError("Convert the audio to mono 16 kHz PCM WAV first")
        seconds = recording.getnframes() / recording.getframerate()
    reference = args.reference.read_text(encoding="utf-8").strip()
    case = {
        "id": args.id,
        "audio_url": args.audio.resolve().as_uri(),
        "audio_sha256": sha256(args.audio),
        "expected_size_bytes": args.audio.stat().st_size,
        "license": args.license,
        "official_source": args.source,
        "reference_text": reference,
        "reference_provenance": args.provenance,
        "reference_sha256": hashlib.sha256(reference.encode("utf-8")).hexdigest(),
        "audio_seconds": round(seconds, 5),
    }
    manifest = {"schema_version": 1, "name": args.id, "cases": [case]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"{args.id}: {seconds:.2f} s, {len(reference.split())} reference words")
    print(f"audio {case['audio_sha256']}  reference {case['reference_sha256']}")


if __name__ == "__main__":
    main()
