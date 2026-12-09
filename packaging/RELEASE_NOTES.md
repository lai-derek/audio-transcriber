# Audio Transcriber 0.4.0 — Windows x64

Audio Transcriber turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a summary, and type what you say
into other apps.

## Install

Download `audio-transcriber-0.4.0-windows-x64.exe` and run it. The installer
isn't signed, so Windows may say **Windows protected your PC**; choose **More
info → Run anyway**. Everything the app needs is included. On first launch it
downloads its models (about 660 MB for speech, then about 4.5 GB for AI cleanup);
**Manage models** shows progress.

## New in this version

- **Smaller videos:** when you import a video, the app keeps only its audio,
  unchanged, which takes much less space. To keep the whole video, turn on
  **Settings → Keep video when importing**.
- **More ways to free space:** **Settings → Storage…** can now remove the video
  from finished lectures (**Keep audio only…**), clear temporary audio left by
  paused transcriptions, and clear the link-import browser's cache without
  signing you out.
- **Smaller first download:** setup downloads only the recommended speech model
  and the AI model. The Whisper speech models are optional downloads in
  **Manage models**.
- **Updated AI engine and interface libraries.** The first AI run after
  updating takes a few extra minutes while the app rebuilds its AI cache.

## Updating

From 0.3.0, use **Help → Check for updates…**. From an earlier version, close
the app and run this installer. Your lectures, models, and settings are kept.

This is an early release. AI cleanup, dictation, and link import are still
experimental, and the AI can get names and numbers wrong, so check important
text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-0.4.0-library-sources.zip`.
