# Dictation job timing (December 18, 2026)

Host and runtimes as in the [speech results](../speech/README.md), on AC power.
`Measure-DictationJobs.py` started the desktop's two resident model processes
with the `serve` protocol, loaded Parakeet (and for `medium.json`, Qwen2.5 7B on
AUTO, which used the GPU), then ran each of the 20 synthetic dictation clips
(2.8–8.9 s, `Make-DictationSamples.ps1`) the way the dictation window does after
Stop: speech with dictation formatting, then `cleanup --mode dictation --style
medium`. Three passes; cleanup timing uses the first pass only, because the
worker reuses its answer to a repeated request (later passes took 0.04 s).

| | Speech only (`off.json`) | With Medium cleanup (`medium.json`) |
|---|---:|---:|
| Speech worker start / model load | 0.3 s / 2.1 s | 0.2 s / 1.9 s |
| Text model load (new compiled cache) | — | 17.8 s |
| Speech job, median (clips < 6 s / ≥ 6 s) | 0.42 s (0.37 / 0.48) | 0.38–0.42 s |
| Cleanup job, median first pass (max) | — | 0.56 s (1.58 s) |
| Speech + cleanup, median (max) | — | 0.94 s (1.96 s) |
| Speech WER, 273 words | 4.8% | 4.8% |

Cleanup kept the raw text for one take ("moved to Thursday at 3.30", rewritten as
3:30): the time check only accepts that change after a scheduling cue such as
"meet at", so a decimal is never silently turned into a time. One take resolved
"Tuesday. No wait. Wednesday" and was marked for review (negation change).

This is the stop-to-text path when no audio was recognized during recording;
live dictation usually recognizes most of a long take before Stop. It excludes
microphone capture, focus checks and typing into another app, which need the
owner's [manual checks](../../../README.md).

```powershell
python host-validation\Measure-DictationJobs.py --manifest D:\eval\dictation\manifest.json `
  --data-dir D:\eval\dict-medium --model-root "$env:LOCALAPPDATA\audio-transcriber\models" `
  --report D:\eval\dict-medium.json --style medium --passes 3
```
