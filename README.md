# Audio Transcriber

A Windows app that turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a short summary, and type what you
say into other apps.

It's free, needs no account, and works offline once its models are downloaded.
This is an early version; AI cleanup, dictation, and importing from a link are
still experimental.

## Install

1. Download `audio-transcriber-<version>-windows-x64.exe` from the
   [latest release](https://github.com/lai-derek/audio-transcriber/releases/latest).
2. Run it. Windows may say **Windows protected your PC** because the installer
   isn't signed. Choose **More info → Run anyway**.

Everything the app needs is included. On first launch it downloads its models
(about 890 MB for speech, then about 4.5 GB for AI cleanup).

## Use it

- **Transcribe a file:** click **Import audio…** and choose a WAV, MP3, M4A, or
  MP4 file. Read the result, fix anything by typing, and click **Export**.
- **Import from a link:** click **Import from link…** and paste a recording's
  address, such as a Canvas lecture page. Sign in when asked and play the video.
- **Dictate:** open **Live dictation…**, turn on the shortcut, and speak into
  any text box.

Each lecture has tabs for the **Original** transcript, the AI-cleaned
**Transcript**, study **Notes**, and a **Summary**. The AI can make mistakes, so
check anything important against the recording.

The [user guide](docs/USER_GUIDE.md) covers each step, settings, updates, and
[common problems](docs/USER_GUIDE.md#common-problems).

## Privacy

Your recordings and transcripts stay on your computer, and the app has no
analytics. It goes online only to download models and updates, or when you
import from a link. [Privacy](PRIVACY.md) lists what is stored and where.

## Development

[Development](DEVELOPMENT.md) covers running from source and contributor checks,
[Architecture](ARCHITECTURE.md) explains how the app is built, and
[packaging](packaging/README.md) covers building the installer.

Code is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md)
for dependencies and models.
