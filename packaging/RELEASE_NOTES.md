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

- **Readable summaries:** Summary is written as prose, from a few sentences for
  a short clip to a few short paragraphs for a long lecture, with no timestamps.
  Notes keep their structure and playback links. Existing summaries keep their
  wording until you regenerate them.
- **Equations:** Notes and Summary can show formulas typeset, offline. Use
  **Read** to see them and **Edit** to change the LaTeX source.
- **Small windows:** the whole page scrolls, so the controls and the text box
  stay usable in a short window.
- **Live dictation:** click a shortcut field and press the keys you want, even
  while global shortcuts are on. Shortcuts that typing needs are refused. A small
  indicator near the bottom of the screen shows when dictation is recording,
  transcribing and done. You can turn it off.
- **Your edits are safer:** text you didn't change in Notes and Summary is saved
  exactly as it was. If a draft can't be saved, the app offers to save it as a
  file, copy it, discard it or keep editing. After you regenerate a version, your
  earlier edited copies can still be opened.
- **Storage:** an optional setting in **Settings → Storage** deletes old versions
  and edit history after 7, 14, 30 or 90 days. It's off by default.
- **Crash log:** the app keeps a small local log of errors in the library's
  `logs` folder, without your text or file names. Open it from **Help → Open log
  folder**. Nothing is sent anywhere.
- **Fixes:** one job at a time can work on a lecture, Esc no longer cancels
  dictation while it is being cleaned up, a damaged dictation settings file is
  backed up instead of replaced, and AI cleanup catches more changed numbers.

## Updating

Use **Help → Check for updates…**, or quit the app and run this installer. Your
lectures, models, and settings are kept. If you are updating from 0.5.0 or
earlier, the first launch deletes dictation takes older than 30 days; copy any
you need from **Recovered text** first.

AI cleanup, notes, summaries, dictation, and link import can get names and
numbers wrong, so check important text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-1.0.0-library-sources.zip`.
