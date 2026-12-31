# Using Audio Transcriber

Audio Transcriber turns recordings into text on your own computer. It can also
tidy the text, write study notes and a summary, and type what you say into
other apps.

## Install on Windows

1. Download `audio-transcriber-<version>-windows-x64.exe` from the
   [latest release](https://github.com/lai-derek/audio-transcriber/releases/latest).
2. Run it. Windows may say **Windows protected your PC** because the installer
   isn't signed. Choose **More info → Run anyway**. Only do this for installers
   from this project's releases.
3. Click through the installer. It doesn't need administrator access.

Everything the app needs is included. It runs on 64-bit Windows.

## First launch

First launch downloads about 631 MiB for speech and 4.2 GiB for optional AI
cleanup. Those models and the compiled lecture AI cache used about 9 GiB after
first GPU use on the tested ThinkPad. Allow about 10–12 GiB free for setup and
AI use, plus space for recordings. **Manage models** shows progress and
downloads continue when you close that window. **Settings → AI features**
can skip the optional download. [Turn AI off](#turn-ai-off-or-remove-models)

You can start transcribing as soon as the speech model is ready. If a transcript
finishes during the first AI download, you can read and correct it while you
wait. With the default settings, cleanup, notes, and the summary start
automatically when the model is ready. Closing the app during setup keeps your
place. **Stop download** cancels the waiting work. If setup fails, finish the
download and use **Clean up** on the recording to run those steps.

If a model says **Needs repair** or won't load, check its box in **Manage
models** and choose **Download or repair**. The app verifies the files and
downloads replacements if needed.

Once the models are installed, local files, dictation, AI processing, playback,
and export work offline. Link imports, downloads, and update checks need internet access.

## Transcribe a recording

1. Click **Import audio…** and choose a WAV, MP3, M4A, or MP4 file. You can also
   drag files onto the window. Several files import one after another.
2. Wait for the transcript. **Pause** stops after the current part; select the
   lecture and click **Resume** to continue later, even after reopening the app.
   Speech resumes from its last checkpoint. A paused AI step restarts that step
   and keeps earlier results. To resume an AI step, leave AI features on.
   If a step fails, the status names the step and gives the error. **Retry**
   starts from the failed step. **Cancel processing** stops after the current
   part and clears pending AI work for that recording. Completed versions and
   saved speech progress stay in the library.
3. Read and correct the text (see below).
4. Click **Export** to save it as text, Markdown, subtitles (SRT), or data
   (JSON). **Copy all** copies the version you're looking at.

## Read and fix the transcript

The available versions of each lecture appear as tabs:

| Tab | What it is |
|---|---|
| **Original** | What the speech model heard, with times. |
| **Words** | The read-only transcript with custom word corrections and times. Appears when a correction applies. |
| **Edited** | Your corrections to Original. |
| **Transcript** | The AI-cleaned text. |
| **Notes** | Study notes with headings. |
| **Summary** | A short overview in prose: the main idea, how the key points connect, and the conclusion. It uses one text size and the full width of the window. |

Use **Hide library** or **Ctrl+B** to make more room for the text. Choose
**Pop out** to move the text and playback controls into a separate window
you can resize or maximize. **Dock back** or close that window to return to
the main view. Use **−** and **+** to change the text size, or click the
percentage to reset it. In a short window the whole page scrolls, so the
text area always keeps room for several lines; the scroll wheel moves on to the
page once the text reaches its top or bottom.

Type in Original, Edited, Transcript, Notes, or Summary to correct the text.
Changes save automatically. On Original and Edited, type after each timestamp
and leave one blank line between paragraphs. If you see **Not saved**, move any
text on a separator line into a timestamped paragraph before leaving the tab.

To use your corrections in new results, open **Edited** and choose **Clean up**
to regenerate the transcript, notes, and summary, or **Format** to generate
notes directly from Edited. Corrections to a generated Transcript, Notes, or
Summary are separate copies and only change that document. **Undo my edits**
brings back the AI's version, and **Revision history** shows earlier edits.

If you regenerate a Transcript, Notes, or Summary you had edited, the new AI
version is shown and your edited copy is kept. The details above the text say
so: choose **Open my edited copy** to see and keep editing it, and **Show the
newer AI version** to go back. If you edited several earlier versions, the button
reads **Open an earlier edited copy…** and lists each copy by when you edited it
and when its AI version was made. Neither version is changed or removed, unless
you choose a period under **Delete old versions and edit history after** (see
[Library, Trash, and storage](#library-trash-and-storage)).

If your typing can't be saved, for example because the same lecture was changed
from the command line or another window, or the disk is full, the app asks what
to do with your draft: **Save my draft as a file…** (anywhere outside the
library), **Copy my draft**, **Discard my draft and reload** to show what is
saved, or **Keep editing**. It asks as soon as a change made elsewhere stops the
save, and whenever you switch lectures or versions, choose **Undo my edits**, or
close the window with a draft that isn't saved. Nothing saved elsewhere is
replaced.

Switch to **Original** during playback to see the current passage highlighted.
You can scroll freely while the recording continues.

On **Original**, **Words**, or **Edited**, click a line to move the recording there. On
**Transcript**, each passage starts with a small **▶ 12:34** link, and on **Notes**,
each heading has one under it. Click it to play the recording from there. The
app finds where each heading's topic starts by the words it shares with the
recording, so a heading the recording doesn't clearly match gets no link of its
own. **Summary** reads as prose and has no play links; links that an older
edited copy of a summary kept are hidden but stay saved. From the keyboard,
**Ctrl+Enter** plays from the line, passage, or heading the text cursor is in,
and **Ctrl+Space** plays or pauses. The links stay in your edited copy, but
**Copy all** and exports leave them out.

### Equations in Notes and Summary

Notes and summaries keep formulas as LaTeX between `\(` and `\)` (inline) or
`\[` and `\]` (on their own line); `$$…$$` and `$x^2$` also work, but a price
such as `$5` stays text. A Notes or Summary tab with a formula opens in **Read**,
which typesets the formulas offline with the bundled KaTeX. Choose **Edit** (or
press **Ctrl+E**, or right-click and choose **Edit text**) to change the text: the
text box shows each formula's LaTeX exactly as saved, and switching back and
forth without typing changes nothing. Saving rewrites only what you typed: the
rest of the Markdown, including code, tables, line breaks and escapes, stays
exactly as it was. An image in the Markdown shows as its Markdown text and is
never loaded. A formula KaTeX can't read is shown as its source. Copying a
selected formula in **Read** copies its LaTeX; **Copy all** and Markdown export
keep the source. Text and JSON exports of an edited Notes or Summary copy hold the
text as the app shows it, without Markdown's backslash escapes; an edited
Transcript copy is exported exactly as saved. If the reading view can't start, the tab stays
in the text box with your text unchanged. For SRT subtitles, **Original**,
**Words**, and **Edited** use the source segment times. A generated **Transcript**
has approximate timing for whole passages. Notes, summaries, and typed copies
of AI documents have no subtitle timing.

## AI cleanup, notes, and summaries

When the AI model is installed, new recordings are cleaned up, turned into
notes, and summarized automatically. To change a lecture, use the buttons
above its text:

- **Clean up** chooses how much the text is changed:
  - **Light** removes ums, repeats, and filler, and fixes punctuation.
  - **Medium** also fixes false starts and run-on sentences.
  - **Heavy** rewrites for easy reading. It keeps every point but is usually
    shorter.
- **Format** chooses the style of Notes: **Mostly prose**,
  **Mixed** (headings with short paragraphs), or **Mostly structured**
  (headings with bullet points). The Summary is prose whose length follows the
  recording instead: a few sentences for a short clip, one paragraph for a
  typical lecture, and two to four short paragraphs for a long one, with topic
  headings only when the topics are clearly separate. **Write a summary** makes
  a new summary; summaries you already have stay as they are.
- **Lecture** keeps everything that was said. **Dictation** keeps only the
  correction when the speaker corrects themselves ("no, I mean…"). The switch
  sets the mode for new imports. To apply it to the selected recording, click
  **Redo** beside the processing controls. The window shows the mode already
  applied. Redo uses the latest Edited transcript when available and reuses
  matching saved results. **Redo all** in the cleanup and formatting menus
  regenerates the current mode's results and prepares other enabled styles again.

The settings for new recordings are under **Settings → Cleanup for new
imports** and **Formatting for new imports**. Choose **Off** to skip a step.

While the app is open, it also prepares the other note styles so switching is
instant. Choose what it prepares under **Settings → Prepare in the
background**. Anything you start yourself goes first.

The AI can get names, numbers, or meaning wrong. Numbers it can't find in the
recording are marked "⚠ check this number". Check anything important against
**Original** or the recording.

## Turn AI off or remove models

**Settings → AI features** turns all AI work on or off. The same switch is in
**Manage models**, next to **Uninstall AI model…**. With AI off:

- New recordings get no AI cleanup, notes with headings, or summary, and
  dictation isn't cleaned up. **Mostly prose** notes still work.
- The app unloads the AI model, which frees most of its memory at once, and
  skips downloading it. Quitting the app frees the rest.
- Cleanups, notes, and summaries you already have stay readable and editable.

Turning AI back on loads the model again. If it isn't downloaded, the app
offers to download it (4.2 GB).

**Uninstall AI model…** deletes the AI model and its AI cache to free space,
and turns AI off. It waits until nothing is using the model and no download is
running. To remove an optional Whisper speech model, select it in **Manage
models** and click **Remove…**. Parakeet can't be removed, because
transcription needs it.

## Import from a link

**Import from link…** downloads a recording from a web address. It works with
a direct link to an audio or video file, or with a page that plays the
recording, such as a Canvas or BruinLearn lecture page.

For a public YouTube video, paste the individual video link. The first use
downloads [yt-dlp](https://github.com/yt-dlp/yt-dlp) from GitHub (23 MB).
The app verifies the download before use. Some videos require a compatible
JavaScript runtime such as Node.js or may be unavailable.

1. Click **Import from link…** and paste the address.
2. Direct audio and video links start downloading automatically. If the app
   needs a browser, choose **Open Google Chrome** or **Open Microsoft Edge**.
   Sign in if asked and press **Play** on the recording you want to transcribe.
   The app's browser profile remembers your sign-in.
3. Leave the browser open until the download finishes. In Audio Transcriber,
   select the recording by its title and length and click **Download and import**.

To use Edge instead of Chrome, choose **Settings → Browser for link imports**.
**Settings → Reset browser sign-in…** signs the app's browser out. If a
download finishes but the import doesn't start, find it under **File →
Pending link downloads…**.

If the recording is missing, click **Refresh**, then press **Play** again.
Refresh clears the results without closing the browser.

Some players can't be saved this way, such as protected streaming services. If
nothing appears in the list, use the player's own download button if it has one.

## Live dictation

Dictation types what you say into a text field in another app.

1. Click **Dictation settings…** and choose your microphone.
2. Choose **Toggle** or **Hold to talk**, and tick **Enable global shortcuts**.
   The **Dictation shortcut** (**Ctrl+Alt+Space** by default) uses your cleanup
   setting or the rule for the receiving app. The **Speech-only shortcut**
   (**Ctrl+Alt+Shift+Space**) skips AI cleanup and still applies custom words and snippets.
   To change a shortcut, click its field (or press **Enter** on it) and press the
   new combination; **Esc** cancels and **Backspace** clears either optional shortcut. The shortcuts pause while you choose, so the old one can't start
   a recording, and a new one works at once. A combination Windows or another
   app already uses, or one typing or navigation needs (such as **Ctrl+C**,
   **Shift** or **Ctrl** with letters, numbers, Space, arrows, **Home**,
   **End**, **Enter**, **Tab**, **Backspace**, **Delete** or **Insert** where
   applicable, **Ctrl+Shift** with arrows, **Alt+Space**, **Alt+Tab**, **Win**
   with arrows, **Esc**, **F12**, or **Ctrl+Alt**/**AltGr** combinations that
   type a character on your keyboard layout), is refused with the reason and the
   old shortcut stays. **Reset**, beside **Enable global shortcuts**, restores
   both recording defaults and clears **Copy last dictation**.
   Shortcuts, **Enable global shortcuts**, and the mode can change whenever no
   take is running.
3. Click into a text box in another app, press either shortcut, wait for
   **Recording**, and speak. In **Toggle** mode, press again to stop. In
   **Hold to talk**, release to stop or double-tap to keep recording, then
   press again to stop. Recordings stop after ten minutes.

For longer takes, speech recognition starts after the first 28–30 seconds,
depending on the speech model. Once you stop, the app processes any remaining
audio and applies the selected cleanup to the complete take.

While a file is processing, use the speech-only shortcut to dictate. The
regular shortcut and **Record a copy** are available after file processing ends.

While you dictate, a small indicator near the bottom of the screen shows
**Starting…**, then a red dot, **Recording**, the time and your microphone
level, then **Transcribing…** and **Cleaning up…**, and **Inserted** once the
text is typed. It never takes focus and never shows your words; clicks go to
the window under it. Turn it off with **Show the recording indicator** under
**Recording**.

If insertion fails, the indicator says **Not typed · saved in Dictations**.
Select **Dictations** and click **Copy all**, or assign **Copy last dictation**
in **Dictation settings** to copy the latest available text without switching
apps. This optional shortcut starts unassigned. It replaces the clipboard only
when you use it and text is available. Password fields and elevated apps
cannot receive automatic insertion.

**Recording sounds** starts with **Soft beep** at 70% volume. Choose
**Toggle switch** or **Wind chimes** and use **Preview** to hear start, stop,
and failure in order. Mute **Start**, **Stop** or **Failures** independently.
The app plays the start sound while opening the microphone, discards input
during the cue and briefly waits for the sound to fade. Wait for **Recording**
before speaking. Turn off **Start** for the quickest response, especially with
Wind chimes. High-latency speakers may still leave an echo.

Press **Esc** while starting or recording to cancel a take. During that time,
Audio Transcriber receives **Esc** even when you're in another app; once
recording stops, **Esc** goes to your active app as usual.

**Enable global shortcuts** is remembered across restarts. Close Dictation
settings or minimize the app and the shortcuts still work. The label beside
the library tabs shows the active shortcut. To disable shortcuts, uncheck
**Enable global shortcuts**. Exiting releases the keys until the next launch.

### Dictate from the tray

Turn on **Settings → Keep dictation running in the tray**. You can also choose
**Keep running in tray** when prompted the first time you close the main window
with **X**. The first tray opt-in enables shortcuts if you have never chosen a preference. Closing the main window with **X** keeps background dictation and its
speech model running. The microphone is closed between recordings, and the
recording indicator shows when a take is recording or processing.

Right-click the tray icon for **Open Audio Transcriber**, **Dictations**, **Dictation settings…**, and **Record a copy**. To quit and release model memory,
choose **File → Exit** or **Quit Audio Transcriber** in the tray menu.

**Settings → Start with Windows** is off by default. When you turn it on, the
app starts at Windows sign-in. If **Keep dictation running in the tray** is
enabled, it starts in the tray. Otherwise the main window opens. Both use your saved shortcut preference.

### Words and snippets

Open **Settings → Words and snippets…** in the main window or click **Words
and snippets…** in **Dictation settings**.

- In **Words**, enter the phrase the speech model recognizes and the spelling
  you want, for example “pie torch” → “PyTorch”. New imports and dictation
  share this list and apply corrections with AI features off. A lecture's
  **Words** tab keeps the corrected text alongside **Original**. AI cleanup and
  automatically generated notes can use the corrected text.
- In **Snippets**, enter a trigger such as “my email” and the text to insert.
  Say the trigger by itself in one take. Matching ignores case and final
  sentence punctuation. A match inserts the saved wording without AI cleanup.
  If the snippet spans multiple lines, copy it from **Dictations**.

Saved changes apply to later takes and imports. Both lists are stored in your
local library.

### Cleanup by program

How much the AI tidies dictation depends on the program you're typing into. The
level is chosen when you start speaking, from the program that has the text box:

| Programs | Cleanup |
|---|---|
| Word, Outlook (classic and new), Thunderbird | **Medium** |
| Slack, Discord, new Teams, WhatsApp | **Medium** |
| VS Code, Visual Studio, IntelliJ IDEA, PyCharm, Windows Terminal, Command Prompt, PowerShell | **Off** |
| Everything else, including web browsers | The **Cleanup** setting above |

The status line says which level was used and why, such as **Medium (Word)**, and
so does each take under **Dictations**. Under **Cleanup by program**, choose
**Add…** and enter the program's file name. You can find it in Task Manager →
**Details**, for example `WINWORD.EXE`. Use the drop-down to set its level,
double-click a name to change it, or choose **Restore defaults** to bring
back the list above. A browser rule applies to all sites in that browser. With
**Settings → AI features** off, every program gets **Off** and the list does
nothing until AI is on again.

Heavy rewrites the most. Check dictated email and documents before sending them.

### Dictation history

Use **Hide library** (**Ctrl+B**) and the same zoom controls as Lectures.
**Ctrl+F** finds text in the selected take and **F3** advances to the next
match. **Pop out** moves the text and player into a separate window.
**Copy all** and **Export…** use the version on screen, including raw text
when selected. Switching to Lectures docks the dictation again.

Switch between **Lectures** and **Dictations** above the library. New takes
appear newest first without opening the tab. Search the original or cleaned
text and use **Show unedited transcript** to choose which version to copy.
**Play** is available when the original recording is present. **Delete…**
permanently removes just the selected take and its recording.

Use **Record a copy** on this tab or in the tray menu to record without
typing into another app. Press **Stop recording** when finished.

Recordings and their recovered text are kept for **30 days**, then deleted when
the app starts or during its hourly check. To change that, choose 7, 30, or 90
days or **Never** under **Delete after** in **Dictation settings**. **Clear
history…** deletes every take. Deleted takes can't be restored.

To back up dictation history, quit the app and copy the `dictation` folder
from `%LOCALAPPDATA%\audio-transcriber` before the retention period expires.

## Library, Trash, and storage

- Right-click a lecture to rename, export, or delete it.
- Deleted lectures go to **File → Trash…** for 30 days, where you can restore
  them.
- **Settings → Storage…** shows how much space recordings, models, and caches
  use, and frees what the app does not need:
  - **Clear AI cache…**: the next AI run takes a few extra minutes to rebuild it.
    To remove the AI model itself, use **Uninstall AI model…** (see above).
  - **Keep audio only…**: removes the video from finished lectures. The app
    plays audio only, and the audio is kept unchanged. The video cannot be
    restored.
  - **Temporary transcription audio → Clear**: removes audio prepared for
    paused or stopped transcriptions. Resuming prepares it again.
  - **Browser cache → Clear**: keeps your sign-ins.
  - **Earlier versions and edit history** shows the space taken by earlier AI
    versions of Transcript, Notes, and Summary, your edited copies, and earlier
    revisions of your edits. It grows slowly (a lecture's history is usually far
    smaller than its recording).
  - **Delete old versions and edit history after**: **Never** (the default), 7,
    14, 30, or 90 days. Choosing a period, or a shorter one, first asks you to
    confirm and says how many items and how much space it removes now (on a large
    library it shows **Working out what would be removed…** first); after that the
    app checks at start-up and every hour, in the background, so the window stays
    usable. It deletes, once older than
    the period: AI versions that are not the one shown (by when they were made),
    your edited copies of those versions (by your last edit, together with the
    version, so **Open my edited copy** is no longer offered for them), and
    earlier revisions of your edited copies and of **Edited**. A copy you edited
    within the period keeps the AI version it is based on.
    It always keeps the version each Transcript, Notes, and Summary shows and
    your edited copy of it, the current **Edited** transcript (**Revision
    history** then says older revisions were removed), any version that a kept
    one was made from, recordings, Original, and everything else that isn't
    history. It skips a lecture while a job is working on it, while an AI step
    is paused or it isn't finished, and while it has unsaved typing, including a
    lecture you start working on while the check runs, and it
    leaves the Trash to its own 30 days. Deleted versions can't be restored.
- When you import a video, the app keeps only its audio. To keep the whole
  video, turn on **Settings → Keep video when importing**.
- **Settings → Model folder…** stores models on another drive.

Your lectures and models are stored in `%LOCALAPPDATA%\audio-transcriber`.
**File → Open library folder** opens it. Updating or uninstalling the app keeps
this folder. See [Privacy](../PRIVACY.md) for what is stored.

## Speed and memory

The app keeps its models in memory while it's open, even when minimized.
With tray dictation enabled, closing the main window with **X** keeps the
dictation speech model ready. Use **File → Exit** or **Quit Audio Transcriber**
in the tray menu to release model memory. The AI model needs several GB of RAM.

AI cleanup runs on your computer's graphics chip when it can, and otherwise on
the CPU, which is slower. If the AI is slow or your computer runs short of
memory, set **Cleanup for new imports** to **Off**, turn off **Prepare in the
background**, or turn off **Settings → AI features**.

**Settings → Speech model** and **AI device** offer other choices; download the
optional Whisper speech models from **Manage models** first. The default speech
model, Parakeet, was the fastest and most accurate in our tests. The
[test results](TESTED_DECISIONS.md) explain why.

## Update the app

Open **Help → Check for updates…** and click **Update and reopen**. The app also
checks once a day. Your lectures, models, and settings stay in place.

If you used to run the app from source code, install it with the installer
above. It uses the same library.

## Common problems

| Problem | What to do |
|---|---|
| **Windows protected your PC** | The installer isn't signed. Choose **More info → Run anyway**. |
| An early test version can't update itself | Quit the app and run the new installer. Your lectures and models are kept. |
| A model is not installed | Open **Manage models** and download it. |
| **Clean up** and summaries are greyed out | Check that **Settings → AI features** is on. |
| AI cleanup is very slow | The status line says if the AI is using the CPU. Try **Settings → Storage… → Clear AI cache…**, then run it again. |
| "Google Chrome was not found" | Install Chrome, or switch to Edge under **Settings → Browser for link imports**. |
| "This lecture library is already open in another window" | Quit the other Audio Transcriber instance via **File → Exit** or **Quit Audio Transcriber** in the tray menu. |
| "Another job is working on this lecture" or "this lecture is already being processed" | The command line (or the app) is transcribing it. Wait for that job to finish; if it was stopped, **Resume** is offered again. |
| The app closed unexpectedly | **Help → Open log folder** opens a local log of starts, exits and errors. It holds no transcript text, titles or links, and nothing is sent anywhere. See [privacy](../PRIVACY.md#crash-and-error-log). |
| Live dictation says its settings file is damaged | The settings it could read are in use, and the damaged file is kept as `settings.damaged-<time>.json` in the library's `dictation` folder. Your next change in **Dictation settings** saves all current settings. |
| Dictation doesn't type anything | Copy the text from **Dictations**. Check the microphone in Windows settings if the level meter doesn't move. |
| Dictation text has "um"s left in it | The AI's change was rejected (for example a number it changed), or the program's level is **Off** (see **Cleanup by program**). The status line shows the level used. |
| Transcript misses or mishears words | Correct it by typing, or check the recording. |

Command-line use is covered in the [command-line guide](CLI_GUIDE.md).
