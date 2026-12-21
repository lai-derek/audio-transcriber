# Benchmarks

Measured results for the 1.0 candidate, each with its workload, method, outcome
and limits, plus how to reproduce it. Earlier measurements and the decisions
they led to are in [tested decisions](TESTED_DECISIONS.md); the
[historical results](#historical-results-not-re-measured) section lists the ones
quoted most often, without mixing their samples with these.

All current results come from one computer: a Lenovo ThinkPad (Intel Core Ultra
5 335, 8 cores, Intel Graphics, Intel AI Boost NPU, 31.5 GiB usable RAM, Windows
11 Home 10.0.26300, Balanced power plan, on AC power) on December 18, 2026, with
Python 3.14.10, sherpa-onnx 2.0.3, OpenVINO and OpenVINO GenAI 2026.4.1 and the
pinned models in `acquisition.py`. Everyday apps stayed open. Timings are wall
time on that computer and will differ elsewhere.

## How to reproduce

The default test suite (`pytest -m "not live"`, see [development](../DEVELOPMENT.md#checks))
uses synthetic media and a mock speech engine: it checks behavior, not speed.
Mock timings are never performance results.

Measurements with real models use the installed models (nothing is downloaded)
and a separate data folder outside Git and sync. There are three tiers of input:

1. **Synthetic, shareable:** `host-validation/Make-NoiseCases.py` (silence and
   noise) and `host-validation/Make-DictationSamples.ps1` (20 dictation phrases
   from [`dictation-phrases.json`](../host-validation/dictation-phrases.json),
   spoken by built-in Windows voices).
2. **Public recordings with references:** the AI4Bharat NPTEL2020 Pure Set
   (`Prepare-NptelPilot.py`, CC BY clips) and a TED-LIUM release 3 talk
   (`Prepare-LocalCase.py`, CC BY-NC-ND, local noncommercial evaluation only).
   Manifests pin each file by size and SHA-256 and record its licence and the
   reference's provenance; the audio and text stay out of Git.
3. **Owner-run private recordings:** the same commands with your own manifest.
   Keep those results out of the repository.

The one evaluation command compares speech models on identical cases:

```powershell
audio-transcriber --data-dir D:\eval\run --model-root "$env:LOCALAPPDATA\audio-transcriber\models" `
  evaluate D:\eval\ted\manifest.json --model parakeet-tdt-0.6b-v2-int8 `
  --model whisper-small.en-int4-ov --model whisper-base.en-int4-ov --device CPU
```

Its report (in `D:\eval\run\evaluation\reports`) gives each case's word edits,
reference words, normalized and strict WER, recognition and end-to-end real-time
factors, each model's load time, pooled totals per model and a provisional
selection. The full sequence for every result below is in the evidence READMEs.

## Speech accuracy and speed

- **Revision:** 1.0 candidate; Parakeet TDT 0.6B v2 int8 (default), Whisper
  Small and Base INT4 as baselines, all on CPU through the app's own pipeline.
- **Workload:** one 15.1-minute TED talk with a human transcript (2,398 words);
  the same talk with pink noise at 10 dB SNR; 100 NPTEL lecture clips from 100
  videos (14.0 minutes, 1,886 words); four 10-second silence and noise inputs;
  20 synthetic dictation phrases (1.9 minutes, 273 words).
- **Method:** text normalized on both sides (`metrics.NORMALIZATION`); WER is
  total word edits over total reference words. Recognition RTF is recognition
  time over audio time; end-to-end RTF is import to saved transcript, decoding
  included. Each model stays loaded across cases; its load time is separate.

| Workload | Parakeet v2 | Whisper Small | Whisper Base |
|---|---:|---:|---:|
| TED talk WER (edits) | **2.96% (71)** | 3.75% (90) | 5.55% (133) |
| TED with noise, WER | **3.09%** | 4.88% | 5.71% |
| TED end-to-end RTF | 0.046 | 0.070–0.074 | 0.027 |
| Words lost at cuts, TED | 0 at 33 cuts | 9 at 30 | 7 at 30 |
| NPTEL clips, interior WER | 10.0% | 9.4% | 14.9% |
| NPTEL clips, all-word WER | 14.3% | **12.4%** | 17.8% |
| Words invented on silence/noise (4 inputs) | **0** | 7 | 2 |
| Synthetic dictation WER | **4.8%** | 6.2% | 7.3% |

The two TED passes, in reversed model order, gave identical text. On the NPTEL
clips, which start and end mid-word, Parakeet and Small are not measurably
different away from the clip edges (Parakeet minus Small +0.6 points, 95%
bootstrap interval −1.6 to +2.5, paired by clip); Parakeet's extra all-word
errors are partial edge words it transcribes. Parakeet is better than Base there
(−4.9 points, −9.5 to −1.5).

**Limits:** one long-form human reference; short excerpts; synthetic noise and
voices; no quiet lecture-hall audio or overlapping speakers.
[Evidence and reproduction](../host-validation/evidence/2026-12-18/speech/README.md).

## Fair scoring changed the ranking

- **Revision:** before and after the scoring change on this branch; same
  transcripts.
- **Outcome:** with the earlier strict, punctuation-sensitive WER, the TED
  talk scored Whisper Small 16.1% and Parakeet 16.9%, the reverse of the
  normalized result (3.75% and 2.96%). The earlier selection rule (a model was
  only preferred if every case ran at under half real time) picked Whisper Base,
  the least accurate model, on the NPTEL clips because fixed per-job time
  dominates a 5-second clip. The earlier evaluator also rebuilt the speech model
  for every case, which added about 1.6 s per clip: Parakeet's recognition RTF on
  the clips was 0.306 before and 0.043 after, with identical text.
- **Now:** normalized text, pooled WER, a real-time rule on pooled time, and
  models kept loaded as in the desktop's resident worker. Strict WER is still
  reported per case.

## Text model: batching, prompt lookup and key/value precision

- **Revision:** 1.0 candidate; Qwen2.5 7B Instruct INT4 (OpenVINO export
  `51f38f0`) on the Intel GPU, prompt `cleanup-v4`, notes `format-v6`.
- **Workload:** the Parakeet transcript of the TED talk (identical file for
  every run), Medium lecture cleanup (12 blocks), then Mixed notes (6 blocks)
  from that cleanup with the same loaded model.
- **Method:** `host-validation/Benchmark-TextModel.py`, one configuration per
  fresh process, run in alternating order (seven to nine runs; two or more per
  configuration). Load time is reported separately; only the shipping
  configuration used a compiled cache.

| Configuration | Cleanup | Notes | Cleanup WER (raw 2.96%) | Blocks kept as source | Same text on repeat |
|---|---:|---:|---:|---:|---|
| **Shipping: batching, prompt lookup, 16-bit KV cache** | **13.5–15.3 s** | **22.4–22.5 s** | 5.5% | 0 | yes |
| Batching, 16-bit KV, no prompt lookup | 22.4–23.0 s | 18.1–18.3 s | 6.3% | 2 (number changes) | yes |
| Batching, prompt lookup, default 8-bit KV | 14.2–14.8 s | 22.6–29.2 s | 6.4–6.8% | 0 | no |
| One request at a time (stateful pipeline) | 134.3–134.9 s | 68.1 s | 7.0% | 0 | yes |

- One request at a time took 9.3 times as long for cleanup and 3 times as long
  for notes. Both pipelines did the same requests; the difference is scheduling
  and drafting, not faster kernels, and the outputs differ in wording.
- Prompt lookup made cleanup 1.6 times as fast (cleanup mostly copies its input),
  while notes took about 4 s longer with it (notes condense, so most drafted
  tokens are rejected; each configuration's notes came from its own, slightly
  different cleanup). OpenVINO GenAI 2026.4.1 refuses a request without lookup in
  a lookup pipeline, so skipping it for notes would need a second pipeline, about
  4 GB more memory and another compiled cache, to save about 4 s of the 86–97 s
  wait for Notes below (about 5%). Not adopted.
- The default 8-bit cache was no faster, and its outputs changed between
  identical runs. The stray "!" tokens it produced in November did not appear in
  these four runs, so this run alone no longer shows the corruption; the app
  keeps the 16-bit cache, which gave repeatable output here.
- Peak process working set: 6.1 GiB (shipping), 5.4 GiB (one at a time).
- Model load: 12.6 s while compiling a new cache, 1.2–1.4 s from that cache,
  4.5–5.0 s without a cache.

**Limits:** one talk, one cleanup level, GPU only; quality checks are the app's
own heuristics plus WER against the human transcript, which penalizes intended
cleanup edits as well as errors. [Evidence](../host-validation/evidence/2026-12-18/text-model/README.md).

## Time to transcript, Notes and Summary

- **Revision:** 1.0 candidate, stock CLI with the desktop's lecture defaults
  (Medium cleanup, Mixed notes, Summary), Parakeet on CPU and Qwen2.5 7B on AUTO
  (the GPU every time).
- **Workload:** the 15.1-minute TED talk, imported as WAV; three runs, the first
  with an empty compiled-model cache.
- **Method:** `host-validation/Replay-Lecture.py`, one CLI process for all stages,
  seconds from the start of the import until each result was saved.

| Result ready | Empty cache | Cached (2 runs) |
|---|---:|---:|
| Original transcript | 44.4 s | 44.8–45.3 s |
| AI transcript (cleanup) | 73.3 s | 62.9–63.9 s |
| Notes | 96.7 s | 86.0–89.5 s |
| Summary | 117.7 s | 106.7–110.3 s |

Speech recognition took 39.8–40.7 s of the first 45 s. The text model loaded in
11.2 s while compiling its cache and 1.3–1.4 s from it; cleanup, notes and
summary took about 14, 23–26 and 21 s. Peak working set of the process was
6.1–6.3 GiB. The 15-minute recording had all four results in under two minutes,
0.12–0.13 of its length.

**Limits:** a CLI process rather than the desktop window (see the in-app result
for that); one recording. [Evidence](../host-validation/evidence/2026-12-18/replay/README.md).

## In the desktop app: timing and memory

- **Revision:** 1.0 candidate, source desktop window (offscreen) on a new
  library with the installed models and default settings.
- **Workload:** the TED talk imported twice: 20 s after launch, then again after
  the idle lecture worker had exited.
- **Method:** `host-validation/Measure-InAppLecture.py`; seconds from import until
  each result file appeared; private bytes summed once per process over the app
  and its model processes, sampled every second.

| Result ready | First import | After the worker's idle exit |
|---|---:|---:|
| Original | 44.1 s | 50.4 s |
| AI transcript | 59.1 s | 70.5 s |
| Notes | 83.2 s | 94.5 s |
| Summary | 105.3 s | 116.7 s |

- At launch the app loaded both models: 5.5 GiB within 12 s. The process tree
  peaked at 8.2 GiB private while writing Notes, under the 10 GB target for the
  32 GB laptop; available system memory stayed at 8.2 GiB or more with everyday
  apps open.
- The lecture worker exited about 140 s after the job and memory fell to
  0.06 GiB. The next import paid 11.4 s (11%) to reload both models, the
  trade-off chosen in 0.9.1 for releasing about 5.5 GiB while idle. Below the 15%
  threshold for a change, so none was made.

**Limits:** one run of each; GPU memory and the dictation speech worker are not
counted. [Evidence](../host-validation/evidence/2026-12-18/in-app/README.md).

## Dictation after Stop

- **Revision:** 1.0 candidate, the desktop's two resident model processes.
- **Workload:** the 20 synthetic dictation clips (2.8–8.9 s).
- **Method:** `host-validation/Measure-DictationJobs.py` runs each clip as the
  dictation window does after Stop, with no audio recognized during recording
  (the slowest case); three passes, cleanup timed on the first pass only because
  repeated requests reuse saved answers.

| | Speech only | Medium cleanup (GPU) |
|---|---:|---:|
| Median job after Stop | 0.42 s | 0.94 s (speech 0.38–0.42 s + cleanup 0.56 s) |
| Slowest take | 0.59 s | 1.96 s |
| Model load when the worker starts | 2.1 s | 1.9 s speech, 17.8 s text with a new compiled cache |

Cleanup kept the raw text of one take, where "Thursday at 3.30" became 3:30: the
check accepts that only after a scheduling cue such as "meet at", so it never
turns a decimal into a time.

**Limits:** no microphone capture, focus checks or insertion into another app;
synthetic voices. [Evidence](../host-validation/evidence/2026-12-18/dictation/README.md).

## Import formats and the installer

- **Formats:** a 60-second excerpt of the talk as WAV, MP3, M4A and MP4 went
  through the restricted FFmpeg build the installer ships. All four gave the same
  words and segment start times as the WAV. A text file renamed `.mp3` and a
  truncated M4A failed with a decoding error and kept their source for a retry.
  [Evidence](../host-validation/evidence/2026-12-18/formats/README.md).
- **Installer:** `host-validation/Test-WindowsInstaller.py` built the 1.0.0
  installer from a PyInstaller bundle, then, under a separate validation identity,
  checked a fresh install, the desktop shortcut, installed CPU transcription with
  cleanup, Notes, Summary and exports, reinstall, an upgrade to 1.0.1 through the
  updater, the frozen GUI review, and uninstall with every library file kept.
  [Evidence](../host-validation/evidence/2026-12-18/installer/README.md).
- **Close during a job:** the same bundle, closed while transcribing a 10-minute
  file, stopped after 2 of 23 chunks and resumed to a complete transcript with the
  earlier segments unchanged.
  [Evidence](../host-validation/evidence/2026-12-18/job-close/README.md).

**Limits:** no visual installer wizard, display scaling, real microphone or second
computer; no timestamp accuracy against hand-marked times.

## Historical results (not re-measured)

These come from earlier tests and different sample sets. Do not combine them
with the results above or with each other.

- **Text replay, November 18** (Core Ultra 5 335, GPU): every text-model request
  for all three cleanup levels, both note layouts and three summary styles of the
  TED talk took 987 s sent one at a time and 247 s with batching, prompt lookup
  and a 16-bit cache (a replay of logged requests); the app's own run, which
  reuses repeated summary requests, took 186 s. The 186 s includes less work
  and is not a kernel speedup.
- **Speech in the app, November 18:** Parakeet processed 46 minutes (the TED talk
  plus 15 private phone recordings) at 0.051 of real time including decoding.
  Its 3.0% WER was on the TED talk alone; the phone recordings were compared
  with a hosted transcript, not a human one.
- **Whisper Tiny on the NPU, October:** reusing the NPU pipeline returned stale,
  truncated text. Rebuilding it per chunk cut the mean caption-relative WER on
  four lecture clips from 75.4% to 12.9% (strict scoring, published captions as
  the reference). That was an alternative engine; speech does not
  use the NPU by default and no NPU speedup is claimed.

## What is still pending

- **Human labels.** Nobody has yet marked difficult passages, key claims,
  qualifications, examples and their timestamps in a recording before seeing
  the generated output, so Notes and Summary fidelity is checked only by the
  app's number and hedge heuristics.
- **Six-recording set.** Available now: a full-length talk, its noisy copy,
  technical lecture clips, silence and noise, and synthetic dictation. Missing:
  a voice memo and a multi-topic recording with redistribution rights, a
  similar-topic pair, and two recordings held out from tuning.
- **Hours of public speech.** The current public sample is 29 minutes of speech
  (15.1-minute talk and 14.0 minutes of clips).
- **Energy.** No calibrated power telemetry was available; no joules per audio
  minute are reported.
- **People and devices.** Real microphone dictation, other computers, and the
  installed app's behavior need owner runs; see the
  [host validation guide](../host-validation/README.md).
