# Audio Transcriber 0.7.4 — Windows x64

Audio Transcriber turns lecture recordings into text on your own computer. It
can also tidy the text, write study notes and a summary, and type what you say
into other apps.

## Install

Download `audio-transcriber-0.7.4-windows-x64.exe` and run it. The installer
isn't signed, so Windows may say **Windows protected your PC**; choose **More
info → Run anyway**. Everything the app needs is included. On first launch it
downloads its models (631 MB for speech, then 4.2 GB for AI cleanup);
**Manage models** shows progress.

## Before you update: dictation history older than 30 days is deleted

Dictation recordings and their recovered text are now deleted after 30 days.
If you are updating from 0.5.0 or earlier, **the first launch deletes dictation
takes older than 30 days**, before you can change the setting. To keep them, copy their text from
**Recovered text** in the dictation window before updating, or copy the
`dictation` folder out of `%LOCALAPPDATA%\audio-transcriber` after quitting the app.
Lectures, notes, and summaries are not affected.

Afterwards, change the period (7, 30, or 90 days, or **Never**) under **Delete
after** in the dictation window. **Clear history…** deletes every
take at once.

## New in 0.7.4

- **Live dictation.** Recording controls and recovered text sit beside settings
  on wider screens. On smaller screens, scroll over a setting without changing it.
- **More room to read.** Use **Pop out** to read or edit any transcript tab in a
  separate window. Close it to dock the text again. The zoom buttons and
  **Hide library** also give you more control over the reading area.
- **Manual Redo.** Switching between **Lecture** and **Dictation** sets the mode
  for future imports. Click **Redo** to apply it to the selected recording.
  Matching saved results and your edits to each version are kept.
- **Processing and recovery.** See which step is running. **Retry** restarts a
  failed step. **Cancel processing** keeps completed versions and saved speech
  progress. Pending AI work survives interruptions during model setup.
- **Import from link.** When direct import fails, the app explains what to play
  in your browser and when you can close it. If a check fails, press Play again.
- **Editing and export.** Undo saves your latest typing in history. Export keeps
  the text you selected even if processing finishes while you choose a filename.

## Also included from 0.7.3

- **Transcript corrections.** Text typed between timestamps now stays visible
  with a **Not saved** warning until you move it into a timestamped paragraph.
  Edits to several paragraphs save together.
- **Updated notes and summaries.** Choose **Clean up** on the **Edited** tab
  to regenerate results from your corrections. **Format** on that tab makes
  notes directly from the corrected text. The original stays available.
- **First-time setup.** You can read the transcript while the AI model downloads.
  With the default settings, cleanup, notes, and a summary follow automatically.
  If a batch cannot start, the app tells you when to select the files again.
- **Recovery.** Reopen the app and choose **Resume** to restart a paused AI
  step. Steps that need AI wait until you turn it back on. If a model is
  damaged, select it in **Manage models** and choose **Download or repair**.
- **Exports.** Suggested filenames include the lecture title and tab name.
  The subtitle menu explains when timing is approximate or unavailable.

## Also included from 0.7.2

- **Live dictation fits shorter displays.** The window scrolls to keep the
  controls and recovered text reachable, including at higher display scaling.
- **Clearer shortcut settings.** The regular shortcut uses your cleanup
  setting or the rule for the receiving app. The speech-only shortcut skips AI
  cleanup and still applies custom words and snippets.
- **Browser cleanup rules.** The dictation window explains that a rule for a
  browser applies to all sites in that browser.

## Also included from 0.7.1

- **Earlier speech recognition for long dictation.** The app starts recognizing
  audio while you record, cutting near a quiet point when possible. It processes
  the rest of the audio when you stop. The optional AI cleanup runs on the
  complete take before text is saved or inserted.
- Speech recognition continues while the cleanup model loads. Short takes are
  still recognized when you stop.

## Also included from 0.7.0

- **Tray dictation.** Close the main window and choose **Keep running in tray**
  to dictate with both windows closed. The tray menu has **Open Audio Transcriber**,
  **Dictation and recovered text…**, and **Words and snippets…**. Use **Record a
  copy** to save a take in **Recovered text** for manual copying. Choose
  **Quit Audio Transcriber** from the tray or **File → Exit** to quit and release
  model memory.
- **Start with Windows.** This setting is off by default and replaces the
  installer's startup option. An existing startup shortcut carries over on upgrade.
  At sign-in, the app starts in the tray with shortcuts on if tray dictation is
  already enabled. If it is off or unset, the main window opens with shortcuts off.
- **Dictation shortcuts.** **Ctrl+Alt+Space** is the regular shortcut.
  **Ctrl+Alt+Shift+Space** skips AI cleanup and still applies custom words and
  snippets. In Hold to talk, double-tap to keep recording and press the shortcut
  again to stop. While the global cancel shortcut is active, Audio Transcriber
  receives **Esc** to cancel the take. Takes can last up to ten minutes.
- **Faster focus checks.** The app checks the focused field directly through
  Windows UI Automation. While idle in the tray, it keeps the speech model ready.

## Also included from 0.6.0

- Under **Settings → Words and snippets…**, use **Words** to correct names,
  acronyms, and technical terms in both lecture imports and dictation. When a
  correction applies to a lecture, it appears in a timestamped **Words** tab.
- Use **Snippets** to turn a standalone dictation into saved text, for example
  saying “my email” to insert your email address. Multiline snippets are
  available in **Recovered text** for copying.

## Also included from 0.5.1

- **Dictation cleanup by program:** Word, Outlook, Thunderbird, Slack, Discord,
  new Teams, and WhatsApp use **Medium** by default. Code editors and terminals
  use **Off**. Other programs, including web browsers, use the dictation window's
  **Cleanup** setting. The status line shows the level used, such as **Medium
  (Word)**. Edit the list under **Cleanup by program** in the dictation window.
  With AI features off, nothing is cleaned up.
- **Fewer rejected cleanups:** the AI can reformat a recognized time
  ("meet at 10.30 AM" to "meet at 10:30 AM") or percentage ("12 percent" to
  "12%") without triggering the changed-number check.
- **Quantity checks:** the app keeps the original wording when cleanup adds
  a unit, changes AM or PM, or attaches a unit to the wrong amount.
- **Dictation recovery:** if saved retention settings can't be read, the app
  pauses automatic deletion. It also preserves recovered text when a history
  entry has an invalid date.

## Updating

From 0.3.0 or later, use **Help → Check for updates…**. From an earlier
version, quit the app and run this installer. Your lectures, models, and
settings are kept; dictation history older than 30 days is deleted (see above).

This is an early release. AI cleanup, dictation, and link import are still
experimental, and the AI can get names and numbers wrong, so check important
text against the recording.

`SHA256SUMS.txt` contains attachment checksums. Third-party sources and rebuild
instructions are in `audio-transcriber-0.7.4-library-sources.zip`.
