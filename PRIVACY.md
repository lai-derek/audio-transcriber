# Privacy and local data

Transcription, AI cleanup, dictation, playback, editing, and export operate locally.
Importing from a link is a network action you start; see
[Downloads and update checks](#downloads-and-update-checks).
The application has no telemetry, analytics, crash upload, or cloud speech API.
Default tests block network sockets, including tests of ordinary CLI commands.

## Library and recordings

The default library is `%LOCALAPPDATA%\audio-transcriber` on Windows. Override it with
`--data-dir` or `AUDIO_TRANSCRIBER_DATA_DIR`. Models can use a separate `--model-root`.
The app copies imported recordings into the library and retains transcripts,
manual-edit revisions, AI cleanup history, settings, checkpoints, and exports there.
Custom words and dictation snippets live in `words-and-snippets.json` in the
library. Expanded snippets are also kept in the corresponding dictation take.
Cleanup compilation caches are stored under `cache/cleanup` in the library.
Selected models remain loaded in memory while the app is open, including when
minimized. With tray dictation enabled, closing the main window with **X** keeps
the dictation speech model loaded. **File → Exit** and **Quit Audio Transcriber**
in the tray menu stop the app and its model worker, releasing that memory.
**Settings → AI features** turned off keeps the AI model from loading or downloading;
**Uninstall AI model** deletes the model and its compilation caches.

Choose a folder outside the repository. The app does not prevent an override
from pointing into Git or a synced directory, and it does not yet warn about
OneDrive redirection. Files in a synced library can be uploaded by the sync
service independently of Audio Transcriber. Local files use ordinary filesystem
permissions; the application does not encrypt them.

## Dictation

The microphone opens only when recording starts through **Record a copy** or an
enabled shortcut. It closes when the take stops, reaches the ten-minute limit,
or is cancelled. Between takes the app keeps a stopped audio device ready for reuse. Windows
capture is inactive. While **Starting…** is displayed, input during the start
sound is discarded before audio is written to the recording.
With **Settings → Keep dictation running in the tray** enabled, Audio Transcriber
continues running with both windows closed. Enabled shortcuts remain active
until you disable them or exit. The app remembers your choice on restart.
**Copy last dictation** is optional and writes the latest available text to
the system clipboard only when pressed. Clearing history does not clear the
system clipboard.

**Settings → Start with Windows** is off by default. Enabling it adds the
`AudioTranscriber` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
with the command Windows runs at sign-in. Turning it off removes the value.
At sign-in, tray mode starts the app in the background. Otherwise the main
window opens. Both use your saved shortcut preference.

Each dictation take keeps its recording in `dictation/jobs/<take>`, the model
process's session (a copy of the recording and its transcripts) in
`dictation/engine/lectures/<session>`, and raw and cleaned recovery copies in
`dictation/history/<take>.json`. Temporary native PCM is removed after successful
conversion to WAV. Failed or cancelled capture can leave its PCM for recovery.

By default, the app deletes all three parts of a take after **30 days**.
It checks existing history at startup, before you can change the setting, and
every hour afterward. It skips takes being recorded or processed. Change
the period (7, 30, or 90 days, or Never) under **Delete after** in the dictation
window. **Clear history…** deletes every take at once. Deleted takes
do not go to the Trash and cannot be restored. The AI model's compilation cache in
`dictation/engine/cache` is not part of the history and is kept.

The desktop app calls Windows UI Automation to check the focused field's process, editability, password
flag, and field identifier. It does not read that app's text. To choose the
cleanup level, the app reads the program file names (such as `WINWORD.EXE`) of
the focused field's process and of the foreground window's process; it does not
read window titles. The level used and the program's name are saved with each
take in the dictation history. Automatic insertion
sends Unicode input without using the clipboard. **Copy text** writes the selected
recovered text to the clipboard when you request it. Dictation diagnostics may
contain transcript text and local paths; review them before sharing.

## Downloads and update checks

- **Manage models** and `models download` request approved files from `huggingface.co`. The HTTP
  client can follow redirects to the hosting service's download/CDN endpoints.
  Installed files must match the manifest's checksums and sizes.
- `evaluate` reads a supplied manifest and fetches its declared audio using
  HTTPS or a local `file:` URL. HTTPS evaluation sources are not restricted to
  Hugging Face. Review the manifest and source before running it.

- Installed apps check GitHub for new releases at startup, at most once a day.
  Disable automatic checks in **Help → Check for updates**. Clicking **Update**
  downloads an installer from GitHub; no recordings or transcript content is sent.
  Downloaded installers and update logs are cached separately from your library.

- **Public YouTube imports** download the pinned yt-dlp helper from GitHub
  on first use and verify its SHA-256 checksum. It is cached under
  `%LOCALAPPDATA%\AudioTranscriberTools`. The helper requests the video from
  YouTube without using your browser cookies. It can use an installed JavaScript
  runtime. Removing the helper folder resets this cache.
- **Import from link** (and the `fetch-link` command) requests the pasted link,
  and FFmpeg downloads the recording's audio from it. If the link needs a sign-in,
  the app opens Chrome or Edge with a dedicated profile in the library.
  Chrome uses `browser-profile-chrome` and Edge uses `browser-profile`.
  You enter your sign-in details in the browser itself.
  While that window is open, the app reads the addresses of the requests it makes
  and the User-Agent, referring page, and cookies used by media requests. The app
  first tries to read the stream without cookies. If needed, it sends the browser
  cookies only to the same origin and matching cookie paths. FFmpeg reads that
  media through a temporary loopback connection without receiving the browser
  cookies. Each app profile remembers its own sign-ins. Use
  **Settings → Reset browser sign-in** to clear the selected browser's profile.
  The window's own traffic follows that browser's settings, such as diagnostic data.
  Downloads are kept in `link-downloads` until the library has its copy.
  Completed downloads can be imported later from **File → Pending link downloads**.
  Incomplete downloads from an interrupted session are removed on the next launch.

These actions request downloads; they do not intentionally upload your lecture
recordings or transcripts. Remote services receive the normal request metadata,
including the requesting IP address. Ordinary transcription and cleanup do not download
missing models automatically. The desktop app's first launch downloads the speech
model and, unless **Settings → AI features** is off, the AI model.

## Crash and error log

The desktop app keeps a local log in `logs` inside the library (**Help → Open log
folder**). `desktop.log` records when the app starts and exits cleanly, its version,
the Python and Windows versions, whether the reading view's renderer started or
failed, unhandled errors with their type and stack (file, line and function), and
Qt warnings. A start after a session that never exited cleanly says so, and a hard
crash's stack, kept in `faults.log` while the app runs, is copied into
`desktop.log` at the next start. The log rotates at about 1 MB and keeps two older
files, about 3 MB in all.

The log never contains transcript, notes, summary or dictated text, file contents,
recording titles, imported links or shortcut keystrokes. Error messages are left
out (only their type and length are kept), and Qt warnings have quoted text, links
and paths removed (removing the rest of the message when a boundary is uncertain).
Stack lines give source files by name only, without their folder, and the current
session's start line and previous-session report are kept across log rotation.
Nothing is sent anywhere:
there is no telemetry or crash upload. Delete the folder at any time.

## Sharing diagnostics and deleting data

Console messages and operating-system errors can contain local paths or source
filenames. A failed desktop start saves `startup-error.log` in the library.
Review these diagnostics, and the crash and error log above, before sharing. Host validation tools sanitize their
published reports, but inspect any report for private paths, audio, transcripts,
and credentials before copying it into Git or an issue.

Right-click a lecture and choose **Delete** to move its recording, transcripts,
edits, and internal exports into **File → Trash**. It can be restored for 30 days;
expired items are removed when the app starts. **Empty Trash** permanently
removes the deleted lectures immediately. Exported copies elsewhere remain separate.

Earlier AI versions of each Transcript, Notes, and Summary, your edited copies of
them, and earlier revisions of your edits are kept until you choose otherwise.
**Settings → Storage → Delete old versions and edit history after** is
**Never** by default; with 7, 14, 30, or 90 days chosen, the app permanently deletes
(without the Trash) those that are older than the period, at start-up and every
hour: AI versions that are not current (`ai-cleanup-history/`,
`formatting-history/`, `summary-history/`), edited copies of them in
`*-user-history/` (measured from the last edit, and only together with their AI
version), and superseded revisions in `*-user-history/` and `edits/`. Always kept:
the current version of each layer and the edited copy over it, the current Edited
transcript, versions a kept one was made from, recordings, the Original and
Transcript layers, and lectures that are busy, unfinished, or in the Trash. A
history file that can't be read, a date that isn't certain, and anything reached
through a link are left as they are.

Quit the desktop app and ensure its worker has stopped before manually managing
or backing up library files. Uninstalling keeps the library, including recordings,
models, dictation history (still subject to its automatic deletion the next time
the app runs), and Trash.
