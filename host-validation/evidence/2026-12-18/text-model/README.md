# Text-model pipeline configurations (December 18, 2026)

Host and runtimes as in the [speech results](../speech/README.md): Core Ultra 5
335 ThinkPad on AC power, Intel Graphics driver 32.0.101.8991, OpenVINO and
OpenVINO GenAI 2026.4.1. Model: Qwen2.5 7B Instruct INT4
(`OpenVINO/qwen2.5-7b-instruct-int4-ov` @ `51f38f0`), requested and reported on
the GPU every run, no fallback. Prompts `cleanup-v4` and `format-v6`.

## Workload and method

One input for every run: the Parakeet `raw-transcript.json` of the TED-LIUM
Craig Venter talk from the speech evaluation (SHA-256 `6e0229d9…`, 2.96% WER
against the human transcript). `Benchmark-TextModel.py` ran Medium lecture
cleanup (12 blocks) and, in the second file, Mixed notes (6 blocks) from that
cleanup with the same loaded model. Each run is a fresh process with one
configuration; runs alternated configurations. `cleanup-runs.jsonl` has 9 runs
(cleanup only), `cleanup-and-notes-runs.jsonl` has 7. Each line records load,
cleanup and notes seconds, the app's block checks, stray "!" counts, WER of the
cleanup against the human transcript, output hashes and peak process memory,
never text. Only `current` used a compiled-model cache (first run cold).

## Results

| Configuration | Load | Cleanup | Notes | Cleanup WER | Kept source | Repeatable |
|---|---:|---:|---:|---:|---:|---|
| `current` (shipping) | 12.6 s cold, 1.2–1.4 s cached | 13.5–15.3 s | 22.4–22.5 s | 5.5% | 0 | yes (5 identical hashes) |
| `batching` (no prompt lookup) | 4.5–4.7 s | 22.4–23.0 s | 18.1–18.3 s | 6.3% | 2 cleanup blocks (quantity change) | yes |
| `lookup-u8kv` | 4.7–5.0 s | 14.2–14.8 s | 22.6–29.2 s | 6.4–6.8% | 0 | no (4 different hashes) |
| `sequential` | 4.8 s | 134.3–134.9 s | 68.1 s | 7.0% | 0 | yes |

No configuration produced stray "!" tokens, runaway outputs or rejected notes
blocks. Every notes run flagged the same one unsupported number; `lookup-u8kv`
flagged two. Peak working set: 6.06 GiB (`current`), 5.75 GiB (`batching`),
6.32 GiB (`lookup-u8kv`), 5.38 GiB (`sequential`). Notes for each configuration
came from that configuration's own cleanup, so notes inputs differ slightly
between configurations (identical within one).

A per-request switch to skip prompt lookup for notes was tried: GenAI 2026.4.1
rejects such a request in a lookup pipeline (`sampling_params.is_prompt_lookup()`
check), so it would need a second pipeline.

## Limits

One talk, one cleanup level and one notes layout, GPU only. WER against the
human transcript also counts intended cleanup edits. These runs did not
reproduce the November 8-bit cache corruption; they do not show it is gone in
other workloads.

## Reproduce

```powershell
$q = "$env:LOCALAPPDATA\audio-transcriber\models\qwen2.5-7b-instruct-int4-ov"
foreach ($c in 'current', 'batching', 'lookup-u8kv', 'sequential', 'sequential', 'lookup-u8kv', 'batching', 'current') {
  python host-validation\Benchmark-TextModel.py --config $c --with-notes --model-dir $q `
    --transcript D:\eval\run-ted\lectures\SESSION\raw-transcript.json --reference TED.txt `
    --cache-root D:\eval\textcache --report D:\eval\text.jsonl
}
```
