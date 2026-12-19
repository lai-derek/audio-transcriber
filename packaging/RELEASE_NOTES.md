# Audio Transcriber 1.0.0 — Windows x64

Audio Transcriber turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a summary, and type what you say
into other apps.

## Install

Download `audio-transcriber-1.0.0-windows-x64.exe` and run it. The installer
isn't signed, so Windows may say **Windows protected your PC**; choose **More
info → Run anyway**. Everything the app needs is included. On first launch it
downloads about 631 MiB for speech and, for optional AI cleanup, 4.2 GiB.
Allow about 10–12 GiB for setup and AI use, plus room for recordings.

## Changes since 0.10.0

- **Summaries follow the recording's length:** a few sentences for a short clip,
  up to five bullets for a typical lecture, and short topic sections for
  recordings of 30 minutes or more. Summaries no longer depend on the Notes
  format, so the "Other summary styles" background option is gone.
- **Summary view:** tighter spacing and a left-aligned reading column.
- **Measured results:** on the tested ThinkPad, a 15-minute talk had its
  transcript in about 45 seconds and its Notes and Summary within two minutes.
  The [benchmarks](https://github.com/lai-derek/audio-transcriber/blob/v1.0.0/docs/BENCHMARKS.md)
  describe the method, limits, and how to repeat them.

## Updating

Use **Help → Check for updates…**, or quit the app and run this installer. Your
lectures, models, and settings are kept. If you are updating from 0.5.0 or
earlier, the first launch deletes dictation takes older than 30 days; copy any
you need from **Recovered text** first.

AI cleanup, notes, summaries, dictation, and link import can get names and
numbers wrong, so check important text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-1.0.0-library-sources.zip`.
