# Lecture replay timings (December 18, 2026)

Host and runtimes as in the [speech results](../speech/README.md), on AC power.
`Replay-Lecture.py` ran the stock CLI from this branch (head `848afc5`, version
then 0.10.1) with the desktop's lecture defaults: Parakeet on CPU, Medium
cleanup, Mixed notes and Summary with Qwen2.5 7B on AUTO (GPU every time),
prompts `cleanup-v4`, `format-v6`, `summary-v10`. Input: the 907.8 s TED-LIUM
Craig Venter WAV. `cold.json` started with an empty compiled-model cache;
`warm1.json` and `warm2.json` reused it.

| Seconds after the import started | cold | warm1 | warm2 |
|---|---:|---:|---:|
| Original ready | 44.4 | 45.3 | 44.8 |
| AI transcript saved | 73.3 | 63.9 | 62.9 |
| Notes saved | 96.7 | 89.5 | 86.0 |
| Summary saved | 117.7 | 110.3 | 106.7 |
| Text-model load | 11.2 s | 1.4 s | 1.3 s |
| Peak working set | 6.26 GiB | 6.08 GiB | 6.08 GiB |

Every run produced results of the same length: Original 2,336 words, cleanup
2,309, notes 1,088 and summary 56. Memory is the CLI process's peak
working set, excluding FFmpeg; disk: speech model 631 MiB, text model 4,275 MiB,
compiled cache 4,275 MiB.

```powershell
python host-validation\Replay-Lecture.py --output D:\replay\cold --model-root "$env:LOCALAPPDATA\audio-transcriber\models" `
  --audio TED.wav --text-device auto --cache-root D:\replay\cache
```
