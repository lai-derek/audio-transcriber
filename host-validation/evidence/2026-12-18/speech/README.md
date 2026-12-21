# Speech models on public and synthetic audio (December 18, 2026)

Source revision: the `claude/audio-transcriber-100-local` branch based on
`8696604` (0.10.1), with the scoring changes in this commit. Every run used the
stock `audio-transcriber evaluate` command on an explicit CPU request, so the
pipeline, pause-v1 cuts (Parakeet) and fixed 30-second cuts (Whisper) are the
app's own. Models stayed loaded across cases, as in the desktop's resident
worker; each model's load time is reported separately.

## Host

Lenovo ThinkPad 21V7CTO1WW, Intel Core Ultra 5 335 (8 cores), Intel Graphics
(driver 32.0.101.8991), Intel AI Boost NPU, 31.5 GiB usable RAM, Windows 11
Home 10.0.26300, Balanced power plan. Python 3.14.10, sherpa-onnx 2.0.3,
OpenVINO 2026.4.1, OpenVINO GenAI 2026.4.1.0, NumPy 2.5.5. Browser, music and
note apps stayed open. All runs in this folder were on AC power except
`ted-battery-first-pass.report.json`, which started on battery, ran before the
evaluator kept models loaded, and is kept only to show the outputs repeat.

| Model | Revision | Runtime, threads |
|---|---|---|
| `parakeet-tdt-0.6b-v2-int8` (default) | `csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8` @ `84b478d` | sherpa-onnx, CPU, 2 |
| `whisper-small.en-int4-ov` | `OpenVINO/whisper-small.en-int4-ov` @ `00df888` | OpenVINO GenAI, CPU |
| `whisper-base.en-int4-ov` | `OpenVINO/whisper-base.en-int4-ov` @ `b0da25f` | OpenVINO GenAI, CPU |

## Scoring

Both sides are normalized the same way (`metrics.NORMALIZATION`): casefolded,
punctuation removed, digits, decimals, ordinals, years, percent and dollar
amounts written out, fillers dropped. A model's WER is its total word edits
divided by the total reference words (pooled), so a long recording counts by its
length. Recognition RTF is the recorded recognition time over audio time;
end-to-end RTF is the wall time from import to a saved transcript (copying,
hashing, decoding, cutting, recognition, Balanced) over audio time.

Before this change the evaluator scored strict, punctuation-sensitive WER,
ranked models by the mean of per-case rates, rejected a model if any single case
was slower than real time, and rebuilt the speech model for every case outside
the desktop. On the TED talk, strict scoring gave Whisper Small 16.1% and
Parakeet 16.9%, the reverse of the normalized ranking below. On the NPTEL clips,
the per-case real-time rule selected Whisper Base, the least accurate model,
because fixed per-job time dominated the other models' 5–16 s clips, and the
per-case model rebuild added about 1.6 s to every clip (Parakeet's recognition
RTF on those clips fell from 0.306 to 0.043 once the model stayed loaded, with
identical text).

## Results

**TED talk** (TED-LIUM 3 Craig Venter, 907.8 s, 2,398 human-transcribed words;
two passes in reversed model order, identical text in both):

| Model | Word edits | WER | Recognition RTF | End-to-end RTF | Load |
|---|---:|---:|---:|---:|---:|
| Parakeet v2 | 71 | **2.96%** | 0.042 | 0.046 | 1.5–1.6 s |
| Whisper Small | 90 | 3.75% | 0.065–0.069 | 0.070–0.074 | 1.1–1.2 s |
| Whisper Base | 133 | 5.55% | 0.023 | 0.027 | 0.7–0.8 s |

The same talk with pink noise added at 10 dB SNR: Parakeet 74 edits (3.09%),
Small 117 (4.88%), Base 137 (5.71%), at the same speed.

**Cut boundaries** (`Analyze-Seams.py`): on the clean talk Parakeet lost no
words at its 33 pause-placed cuts; Whisper Small lost 9 words in 6 runs and Base
7 in 3 at their 30 fixed cuts. With noise, Parakeet lost 4 words in 3 runs.

**NPTEL lecture clips** (AI4Bharat NPTEL2020 Pure Set, the same 100 clips from
100 videos as the 2026-09-30 pilot, 838.4 s, 1,886 scored words, Indian-English
technical lectures):

| Model | All-word WER | Interior WER | Recognition RTF | End-to-end RTF |
|---|---:|---:|---:|---:|
| Parakeet v2 | 14.26% | 10.03% | 0.043 | 0.054 |
| Whisper Small | **12.35%** | **9.42%** | 0.099 | 0.110 |
| Whisper Base | 17.82% | 14.94% | 0.032 | 0.044 |

The clips were cut from subtitled lectures and start and end mid-word.
Interior WER counts edits away from the first and last two reference words
(1,486 words). Paired by clip, Parakeet minus Small is +0.6 points (95%
bootstrap interval −1.6 to +2.5): no measurable difference. Parakeet minus Base
is −4.9 points (−9.5 to −1.5). Parakeet's extra all-word errors are mostly
insertions of the partial words at clip edges (89 insertions against Small's 55).

**Silence and noise** (four 10 s inputs: digital silence, pink noise at −50
and −35 dBFS, white noise at −45 dBFS): Parakeet output no words. Whisper Small
invented 7 words (on digital silence, the louder pink noise and the white noise) and Base 2 (silence and white noise).

**Synthetic dictation** (20 clips from `dictation-phrases.json` spoken by two
Windows voices, 116.9 s, 273 words with names, numbers, pauses and
corrections): Parakeet 13 edits (4.8%), Small 17 (6.2%), Base 20 (7.3%).
Synthetic voices are cleaner than people; these numbers check names and
numbers, not real dictation accuracy.

## Limits

- One talk is the only long-form human reference; 71 against 90 edits on one
  talk does not establish a general ranking. The NPTEL clips are short excerpts.
- The noisy version adds stationary synthetic noise; real rooms differ.
- No quiet lecture-hall audio, overlapping speakers or private recordings were
  used. Hand-labeled difficult passages are still pending (see
  [benchmarks](../../../../docs/BENCHMARKS.md#what-is-still-pending)).
- One computer; other apps stayed open. Timings are single runs per pass.

## Reproduce

Prepare the inputs outside Git (the NPTEL archive or an extracted copy, a
TED-LIUM long-form WAV and its transcript), then:

```powershell
$m = "$env:LOCALAPPDATA\audio-transcriber\models"
python host-validation\Prepare-NptelPilot.py NPTEL_ARCHIVE_OR_FOLDER D:\eval\nptel
python host-validation\Prepare-LocalCase.py --id tedlium-craig-venter --audio TED.wav `
  --reference TED.txt --license "CC BY-NC-ND 3.0; local noncommercial evaluation only" `
  --source https://huggingface.co/datasets/distil-whisper/tedlium-long-form `
  --provenance "TED-LIUM release 3 manual transcript" --output D:\eval\ted\manifest.json
python host-validation\Make-NoiseCases.py D:\eval\noise
python host-validation\Make-NoiseCases.py D:\eval\ted-noisy --noisy-copy D:\eval\ted\manifest.json --snr 10
pwsh -File host-validation\Make-DictationSamples.ps1 -Output D:\eval\dictation
foreach ($set in 'nptel', 'ted', 'ted-noisy', 'noise', 'dictation') {
  audio-transcriber --data-dir D:\eval\run-$set --model-root $m evaluate D:\eval\$set\manifest.json `
    --model parakeet-tdt-0.6b-v2-int8 --model whisper-small.en-int4-ov `
    --model whisper-base.en-int4-ov --device CPU
}
python host-validation\Analyze-Seams.py --data-dir D:\eval\run-ted --manifest D:\eval\ted\manifest.json
python host-validation\Analyze-Seams.py --data-dir D:\eval\run-nptel --manifest D:\eval\nptel\manifest.json `
  --edge-words 2 --compare parakeet-tdt-0.6b-v2-int8 whisper-small.en-int4-ov
```

Each report is written to `<data-dir>\evaluation\reports`. The data folders hold
audio copies and transcripts; keep them outside Git and sync.
