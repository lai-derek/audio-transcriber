# Audio Transcriber 0.5.0 — Windows x64

Audio Transcriber turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a summary, and type what you say
into other apps.

## Install

Download `audio-transcriber-0.5.0-windows-x64.exe` and run it. The installer
isn't signed, so Windows may say **Windows protected your PC**; choose **More
info → Run anyway**. Everything the app needs is included. On first launch it
downloads its models (631 MB for speech, then 4.2 GB for AI cleanup);
**Manage models** shows progress.

## New in this version

- **Play from your notes, summary, and transcript:** each heading on the
  **Notes** tab, each passage on the **Transcript** tab, and summary points the
  app can place on the **Summary** tab have a small **▶ 12:34** time. Click it
  to hear that part of the recording, or press **Ctrl+Enter** to play from the
  text cursor. Notes and summaries you already have get the times too. A
  heading or point the recording doesn't clearly match gets no time of its own.
  The times stay in your edited copies; **Copy all** and exports leave them out.
- **Turn AI off:** **Settings → AI features** (also in **Manage models**) turns
  off AI cleanup, notes with headings, summaries, and dictation cleanup. The AI
  model is then not loaded, which frees most of its memory, and not downloaded.
  Your existing AI results stay readable. Turning it back on offers the
  download if the model isn't there.
- **Remove models:** **Uninstall AI model…**, next to the switch, deletes the
  AI model and its cache, frees all of its memory, and turns AI off. Optional
  Whisper speech models can be removed with **Remove…** in **Manage models**.
- Download sizes in the guides now match what the app shows.

## Updating

From 0.3.0 or later, use **Help → Check for updates…**. From an earlier
version, close the app and run this installer. Your lectures, models, and
settings are kept.

This is an early release. AI cleanup, dictation, and link import are still
experimental, and the AI can get names and numbers wrong, so check important
text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-0.5.0-library-sources.zip`.
