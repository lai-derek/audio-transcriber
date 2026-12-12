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

Everything the app needs is included. On first launch it downloads its models
(631 MB for speech, then 4.2 GB for AI cleanup). The AI features can be turned
off under **Settings → AI features**, which skips that download.

**Requirements:** 64-bit Windows and about 6 GB of free disk space. The AI
features need about 16 GB of RAM and run fastest on Intel integrated graphics;
on other computers they use the CPU, which is several times slower.
Transcription alone works on any 64-bit Windows PC.

## Use it

- **Transcribe a file:** click **Import audio…** and choose a WAV, MP3, M4A, or
  MP4 file. Read the result, fix anything by typing, and click **Export**.
- **Import from a link:** click **Import from link…** and paste a recording's
  address, such as a Canvas lecture page.
- **Dictate:** open **Live dictation…**, tick **Enable global shortcuts**, and
  dictate into a text box. Turn on **Settings → Keep dictation running in the tray**
  to use the shortcut with both Audio Transcriber windows closed. Word, email, and
  chat use Medium cleanup by default. Code editors and terminals use Off.
  Dictation history is kept for 30 days.
- **Customize wording:** in **Settings → Words and snippets…**, fix recurring
  transcription errors or give a phrase a saved dictation expansion.

Each recording has tabs for the **Original** transcript, the AI-cleaned
**Transcript**, study **Notes**, and a **Summary**. Each Transcript passage, Notes
heading, and Summary point the app can place has a time you can click to hear that
part of the recording.
The AI can make mistakes, so check anything important against the recording.

The [user guide](docs/USER_GUIDE.md) covers each step, settings, updates, and
[common problems](docs/USER_GUIDE.md#common-problems).

## How it works

- **Speech recognition:** NVIDIA's Parakeet TDT 0.6B (int8) runs on the CPU
  through sherpa-onnx. It was chosen after benchmarking several local models:
  3.0% word error on a TED talk, about 20× faster than real time on two CPU
  threads, and no text invented from silence or background noise. Long
  recordings are cut at quiet points and checkpointed, so a stopped job resumes
  where it left off.
- **Local language model:** Qwen2.5 7B Instruct (INT4) runs on Intel's OpenVINO
  GenAI and writes the cleaned transcript, notes, and summaries. Batching
  requests, prompt-lookup decoding (drafting tokens from the input, since
  cleanup mostly copies it), and a 16-bit key/value cache cut the AI work for a
  15-minute talk from about 16 minutes to 3. Each output is checked against its
  source, and numbers the recording never mentioned are flagged.
- **Import from link:** the app drives Chrome or Edge through the Chrome DevTools
  Protocol over a private pipe, detects the HLS stream when the video plays, and
  verifies and downloads it with FFmpeg. Sign-in cookies are only sent to the
  site that issued them.
- **Desktop and packaging:** Python 3.14 with a Qt (PySide6) interface. Models
  stay loaded in a background worker process. PyInstaller and Inno Setup build
  the installer, CI compiles a bundled FFmpeg, and in-app updates check each
  download's SHA-256 checksum. [CI](.github/workflows/ci.yml) runs the automated
  test suite on Windows.

[Architecture](ARCHITECTURE.md) explains the design, and
[tested decisions](docs/TESTED_DECISIONS.md) has the measurements behind each
choice.

## Privacy

Your recordings and transcripts stay on your computer, and the app has no
analytics. It goes online only to download models and updates, or when you
import from a link. [Privacy](PRIVACY.md) lists what is stored and where.

## Development

[Development](DEVELOPMENT.md) covers running from source and contributor checks,
and [packaging](packaging/README.md) covers building the installer.

Code is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md)
for dependencies and models.
