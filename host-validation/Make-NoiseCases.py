"""Write silence and noise inputs, with an evaluation manifest whose references are empty.

Every word a model outputs for these is invented, so `audio-transcriber evaluate`
reports it as an edit; with no reference words the case WER equals the number of
invented words. Inputs: 10 s of digital silence, of pink noise at -50 dBFS and
-35 dBFS RMS, and of white noise at -45 dBFS RMS (fixed seeds).

With `--noisy-copy MANIFEST --snr DB`, it instead adds pink noise to each case of an
existing speech manifest at that signal-to-noise ratio (speech RMS over noise RMS)
and writes a manifest with the same references, for a noisy version of a public
recording. Output stays outside Git.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import struct
import wave
from pathlib import Path

RATE = 16000
SECONDS = 10


def pink(count: int, seed: int) -> list[float]:
    """Paul Kellett's filtered white noise, a standard pink-noise approximation."""
    generator = random.Random(seed)  # noqa: S311 - repeatable noise, not security
    b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
    values = []
    for _ in range(count):
        white = generator.uniform(-1.0, 1.0)
        b0 = 0.99886 * b0 + white * 0.0555179
        b1 = 0.99332 * b1 + white * 0.0750759
        b2 = 0.96900 * b2 + white * 0.1538520
        b3 = 0.86650 * b3 + white * 0.3104856
        b4 = 0.55000 * b4 + white * 0.5329522
        b5 = -0.7616 * b5 - white * 0.0168980
        values.append(b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362)
        b6 = white * 0.115926
    return values


def at_level(values: list[float], dbfs: float) -> list[float]:
    rms = math.sqrt(sum(v * v for v in values) / len(values)) or 1.0
    scale = 10 ** (dbfs / 20) / rms
    return [v * scale for v in values]


def write(path: Path, values: list[float]) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(
            b"".join(struct.pack("<h", max(-32768, min(32767, round(v * 32767)))) for v in values)
        )


def noisy_copy(source: Path, snr: float, output: Path) -> None:
    import numpy as np

    manifest = json.loads(source.read_text(encoding="utf-8"))
    cases = []
    for index, case in enumerate(manifest["cases"]):
        with wave.open(case["audio_url"].removeprefix("file:///"), "rb") as recording:
            if recording.getnchannels() != 1 or recording.getframerate() != RATE:
                raise ValueError("Speech must be mono 16 kHz PCM WAV")
            speech = np.frombuffer(recording.readframes(recording.getnframes()), "<i2")
        speech = speech.astype(np.float64) / 32768
        noise = np.asarray(pink(len(speech), 100 + index))
        speech_rms = float(np.sqrt(np.mean(speech**2)))
        noise *= speech_rms / 10 ** (snr / 20) / float(np.sqrt(np.mean(noise**2)))
        mixed = np.clip(np.round((speech + noise) * 32767), -32768, 32767).astype("<i2")
        path = output / f"{case['id']}-snr{snr:g}.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(mixed.tobytes())
        data = path.read_bytes()
        cases.append(
            {
                **case,
                "id": f"{case['id']}-snr{snr:g}",
                "audio_url": path.resolve().as_uri(),
                "audio_sha256": hashlib.sha256(data).hexdigest(),
                "expected_size_bytes": len(data),
                "preparation": f"pink noise added at {snr:g} dB SNR (seed {100 + index})",
            }
        )
    name = f"{manifest.get('name', source.stem)}-snr{snr:g}"
    result = {"schema_version": 1, "name": name, "cases": cases}
    (output / "manifest.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Wrote {len(cases)} noisy cases to {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--noisy-copy", type=Path, help="speech manifest to add noise to")
    parser.add_argument("--snr", type=float, default=10.0)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.noisy_copy:
        noisy_copy(args.noisy_copy, args.snr, args.output)
        return
    count = RATE * SECONDS
    white = random.Random(7)  # noqa: S311 - repeatable noise, not security
    inputs = {
        "silence-digital": [0.0] * count,
        "pink-noise-50dbfs": at_level(pink(count, 1), -50),
        "pink-noise-35dbfs": at_level(pink(count, 2), -35),
        "white-noise-45dbfs": at_level([white.uniform(-1, 1) for _ in range(count)], -45),
    }
    cases = []
    for name, values in inputs.items():
        path = args.output / f"{name}.wav"
        write(path, values)
        data = path.read_bytes()
        cases.append(
            {
                "id": name,
                "audio_url": path.resolve().as_uri(),
                "audio_sha256": hashlib.sha256(data).hexdigest(),
                "expected_size_bytes": len(data),
                "license": "Synthetic, generated by Make-NoiseCases.py",
                "official_source": "host-validation/Make-NoiseCases.py",
                "reference_text": "",
                "reference_provenance": "No speech: any output word is invented",
                "audio_seconds": SECONDS,
            }
        )
    manifest = {"schema_version": 1, "name": "silence-and-noise", "cases": cases}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {len(cases)} cases to {args.output}")


if __name__ == "__main__":
    main()
