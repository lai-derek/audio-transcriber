# Audio Transcriber 0.3.0 — Windows x64

Audio Transcriber turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a summary, and type what you say
into other apps.

## Install

Download `audio-transcriber-0.3.0-windows-x64.exe` and run it. The installer
isn't signed, so Windows may say **Windows protected your PC**; choose **More
info → Run anyway**. Everything the app needs is included. On first launch it
downloads its models (about 890 MB for speech, then about 4.5 GB for AI cleanup);
**Manage models** shows progress.

## New in this version

- **Import from link:** paste a recording's address, such as a Canvas or
  BruinLearn lecture page. For pages that need a sign-in, the app opens Chrome
  (or Edge, under **Settings → Browser for link imports**), you sign in and play
  the video, and the app downloads the recording.
- **Storage:** **Settings → Storage…** shows how much space recordings, models,
  and caches use, and can clear the AI cache.
- **Faster AI after updates:** the app rebuilds its AI cache when the AI engine
  changes, instead of quietly falling back to the much slower CPU. If the AI
  does run on the CPU, the status line says so.
- **Notes and Summary** are separate tabs, and interrupted recordings recover
  more reliably.
- **Simpler guide:** the README and user guide were rewritten for installing
  and using the app without a terminal.

## Updating

Earlier test builds: close the app and run this installer once. Your lectures,
models, and settings are kept. After that, use **Help → Check for updates…**.

This is an early release. AI cleanup, dictation, and link import are still
experimental, and the AI can get names and numbers wrong, so check important
text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-0.3.0-library-sources.zip`.
