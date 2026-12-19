# In-app import timing and memory (December 18, 2026)

Host and runtimes as in the [speech results](../speech/README.md), on AC power.
`Measure-InAppLecture.py` opened the real desktop window (source run, offscreen)
on a new library with the installed models, selected the default speech model
as first-run setup does, waited 20 s, imported the 907.8 s TED-LIUM WAV with the
default settings, waited 150 s after the job, then imported it again. Memory was
sampled every second over the app and its model processes (private bytes and
working set, each process once).

| Seconds after import | First import | After idle retirement |
|---|---:|---:|
| Original | 44.1 | 50.4 |
| AI transcript | 59.1 | 70.5 |
| Notes | 83.2 | 94.5 |
| Summary | 105.3 | 116.7 |

- At launch the app preloaded both models into its lecture worker: 5.5 GiB
  private within 12 s, before any import.
- Peak private memory of the whole process tree: 8.16 GiB (first job), 8.01 GiB
  (second); the window process itself held 0.06 GiB. System available memory
  stayed at 8.2 GiB or more, with everyday apps open.
- The idle lecture worker exited about 140 s after the first job ended, and the
  tree fell to 0.06 GiB. The second job reloaded the speech model (6.3 s later
  Original) and then the text model from its cache: 11.4 s later Summary, about
  11% of the wait. That is the cost of the two-minute idle release chosen in
  0.9.1; it is below the 15% change threshold, so nothing was changed.
- GPU memory, page-file use and the dictation speech worker (not started here)
  are not included.

```powershell
python host-validation\Measure-InAppLecture.py --media TED.wav --data-dir D:\inapp\run1 `
  --model-root "$env:LOCALAPPDATA\audio-transcriber\models" --report D:\inapp\run1.json --repeats 1
```
