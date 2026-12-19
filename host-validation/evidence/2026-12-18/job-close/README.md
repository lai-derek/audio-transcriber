# Close during a job and resume, 1.0.0 candidate

`result.json` is the unedited report of `host-validation/Test-FrozenJobClose.py`
on December 18, 2026 (same ThinkPad and bundle as the
[installer run](../installer/README.md); the GUI and worker hashes match).

The test repeats a 60-second public TED-LIUM excerpt into a 10-minute WAV, imports
it through the native file picker into a scratch library, closes the frozen app
while Parakeet is transcribing on CPU, reopens it and presses Resume. The job
closed after 2 of 23 chunks with status `interrupted` and its model processes
gone, resumed to `ready` with the 23 chunks in order, kept the transcript segments
saved before the close unchanged, and left the source file's hash unchanged.

The test still assumed Whisper Tiny with fixed 30-second chunks (20 chunks); the
window no longer offers Tiny and Parakeet cuts at pauses. It now uses the default
speech model, checks the chunk count the job itself reported, and seeds the
current setup version so it never starts the first-run download.

Not covered: close during the AI steps, a power loss, or another computer.

```powershell
python host-validation\Test-FrozenJobClose.py "dist\Audio Transcriber\Audio Transcriber.exe" `
  --excerpt <60-second public excerpt> --ffmpeg build\ffmpeg\ffmpeg.exe `
  --model-root "$env:LOCALAPPDATA\audio-transcriber\models" --work-dir .scratch\job-close
```
