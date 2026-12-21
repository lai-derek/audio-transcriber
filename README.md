# Audio Transcriber

A Windows app that uses local AI to turn audio, such as lecture recordings, into
text, study notes, and summaries. It can also import recordings from a link and
type what you say into other apps.

It's free, needs no account, and runs on your own computer: once its models are
downloaded, it works offline.

## Install

1. Download `audio-transcriber-<version>-windows-x64.exe` from the
   [latest release](https://github.com/lai-derek/audio-transcriber/releases/latest).
2. Run it. Windows may say **Windows protected your PC** because the installer
   isn't signed. Choose **More info → Run anyway**.

The installer is the latest release. The `main` branch can include changes that
haven't been released yet; [Development](DEVELOPMENT.md) covers running it from source.

The app runs on 64-bit Windows. First launch downloads about 631 MiB for
speech and 4.2 GiB for optional AI cleanup. **Settings → AI features** can turn
off the AI model download.

**Disk space:** allow about 10–12 GiB free for setup and AI use, plus space for
recordings. The two default models and the compiled lecture AI cache occupied
about 9 GiB on the tested ThinkPad after first GPU use. Cache size varies by device.

## Use it

- **Transcribe a file:** click **Import audio…** and choose a WAV, MP3, M4A, or
  MP4 file. Read the result, fix anything by typing, and click **Export**.
- **Import from a link:** click **Import from link…** and paste a recording's
  address, such as a Canvas lecture page.
- **Dictate:** open **Live dictation…**, tick **Enable global shortcuts**, and
  dictate into a text box. Turn on **Settings → Keep dictation running in the tray**
  to use the shortcut with both Audio Transcriber windows closed. Change a shortcut
  by clicking its field and pressing the new keys; **Reset** restores the defaults.
  A small indicator near the bottom of the screen shows each take's stage without
  taking focus. Word, email, and
  chat use Medium cleanup by default. Code editors and terminals use Off.
  Dictation history is kept for 30 days.
- **Customize wording:** in **Settings → Words and snippets…**, fix recurring
  transcription errors or give a phrase a saved dictation expansion.

Each recording has tabs for the **Original** transcript, the AI-cleaned
**Transcript**, study **Notes**, and a **Summary**. Each Transcript passage and Notes
heading the app can place has a time you can click to hear that part of the
recording. Notes follow the style chosen under **Format**. The Summary is prose whose
length follows the recording: a few sentences for a short clip, one paragraph for a
typical lecture, and two to four short paragraphs for a long one. Formulas in Notes and
the Summary are typeset offline in **Read** and edited as LaTeX in **Edit**. You can
type corrections into any tab; the original and the AI's versions are kept.
The AI can make mistakes, so check anything important against the recording.

## What to expect

Measured in the app on a 32 GB ThinkPad (Intel Core Ultra 5, integrated GPU) for a
15-minute talk, counting from the import:

- **Transcript:** about 45 seconds. Speech recognition had 3.0% word error
  against a human transcript of that talk and 10% on short Indian-English
  lecture clips, away from their cut edges.
- **Notes and Summary:** Notes at about 85 seconds and the Summary at about 105–
  115. The first AI run on a new device adds about 10 seconds while the model is
  compiled for it.
- **Memory:** the app's model process holds about 5.5 GiB with both models loaded
  and peaked at 8.2 GiB while writing Notes. It's released after two idle minutes,
  which added about 11 seconds to the next recording.

These are single measurements on one computer; the [benchmarks](docs/BENCHMARKS.md)
give the methods, the limits, and the commands to repeat them.

Limitations:

- Windows x64 only, and speech recognition is English only.
- Summaries and notes can leave out or misstate points; numbers the recording never
  mentioned are flagged, but other errors aren't.
- **Import from link** depends on the site playing a standard HLS stream in Chrome
  or Edge. Sites that block that need a downloaded file instead.

The [user guide](docs/USER_GUIDE.md) covers each step, settings, updates, and
[common problems](docs/USER_GUIDE.md#common-problems).

## How it works

- **Speech recognition:** NVIDIA's Parakeet TDT 0.6B (int8) runs on the CPU
  through sherpa-onnx. It was chosen after benchmarking several local models:
  3.0% word error on a TED talk (Whisper Small: 3.8%), about 20× faster than
  real time on two CPU threads, and no text invented from silence or background
  noise. Long
  recordings are cut at quiet points and checkpointed, so a stopped job resumes
  where it left off.
- **Local language model:** Qwen2.5 7B Instruct (INT4) runs on Intel's OpenVINO
  GenAI and writes the cleaned transcript, notes, and summaries. Sending a job's
  requests together, prompt-lookup decoding (drafting tokens from the input, since
  cleanup mostly copies it), and a 16-bit key/value cache make cleanup of a
  15-minute talk take about 14 seconds instead of 135 one request at a time, with
  repeatable output. Each output is checked against its source, and numbers the
  recording never mentioned are flagged.
- **Import from link:** the app drives Chrome or Edge through the Chrome DevTools
  Protocol over a private pipe, detects the HLS stream when the video plays, and
  verifies and downloads it with FFmpeg. Sign-in cookies are only sent to the
  site that issued them.
- **Desktop and packaging:** Python 3.14 with a Qt (PySide6) interface. Models
  run in background workers. Formulas are typeset by a bundled, pinned KaTeX in an
  offline Qt WebEngine view that loads only the app's own files. PyInstaller and Inno Setup build
  the installer, CI compiles a bundled FFmpeg, and in-app updates check each
  download's SHA-256 checksum. [CI](.github/workflows/ci.yml) runs the automated
  test suite on Windows.

[Architecture](ARCHITECTURE.md) explains the design, and
[tested decisions](docs/TESTED_DECISIONS.md) has the measurements behind each
choice.

## Privacy

Your recordings and transcripts stay on your computer, and the app has no
analytics. It goes online only to download models and updates, or when you
import from a link. A local crash and error log (**Help → Open log folder**) holds no
transcript text, titles or links and is never sent anywhere. [Privacy](PRIVACY.md)
lists what is stored and where.

## Development

[Development](DEVELOPMENT.md) covers running from source and contributor checks,
and [packaging](packaging/README.md) covers building the installer.

Code is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md)
for dependencies and models.
