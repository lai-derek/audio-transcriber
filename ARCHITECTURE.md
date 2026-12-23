# Architecture

Audio Transcriber is one Python 3.14 application with two front ends: a PySide6
desktop app and a command-line interface. Both use the same processing pipeline
and library format. Speech recognition runs locally through sherpa-onnx (the
default Parakeet model) or OpenVINO GenAI (Whisper models); AI cleanup, notes, and
summaries use a local Qwen2.5 7B model through OpenVINO GenAI.

A single Python application keeps one runtime and one test suite. C# or Tauri front
ends with a Python inference service were considered during planning, but would add
a second runtime and communication between processes; C++/Qt would need more native
code. Measured model, device, and default choices are in
[tested decisions](docs/TESTED_DECISIONS.md); current results are in
[benchmarks](docs/BENCHMARKS.md).

## From recording to transcript

```
import WAV/MP3/M4A/MP4
  └─ validate the file, copy it into the lecture folder, record its SHA-256
decode
  ├─ complete mono 16 kHz PCM WAV (header checked against the audio) is read directly
  └─ anything else, including stereo, 44.1/48 kHz, or cut-off WAV, goes through FFmpeg
     (bundled in installers; on PATH or chosen for source installs) with a fixed
     argument list, no shell, and a private temporary folder
transcribe in cuts (only one cut in memory at a time)
  ├─ Parakeet: 28-second cuts placed at pauses, CPU, two threads
  └─ Whisper: fixed 30-second cuts on CPU, GPU, or NPU
  after each cut: convert to absolute times, validate, save a checkpoint
finish
  ├─ Original (raw) transcript, written once and never changed
  ├─ Balanced: deterministic rule-based tidy of Original
  └─ optional AI steps: cleanup → notes → summary
```

Speech starts on CPU. **Automatic** device choice benchmarks devices on synthetic
audio and tries the next working device if one fails; a manual choice never
switches. Each cut records the device that produced it.

## Versions of a transcript

Every lecture keeps separate versions, so a later step never overwrites an
earlier one:

- **Original** (raw) and **Balanced** are written once.
- **Edited** holds typed corrections to Original as revisions with the source
  hash. A multi-segment edit publishes one pointer after all its revision files
  are written. Generated results record the source layer and revision so that
  an earlier result cannot stand in for a new correction.
- **Transcript** (AI cleanup), **Notes**, and **Summary** each keep the latest
  complete result plus a history of earlier ones. Results for each cleanup level
  and notes style are saved, so switching between them is instant.
- Typing in Transcript, Notes, or Summary saves the user's own copy, tied to the
  AI result it was typed on. Notes and Summary keep the Markdown they were loaded
  from (`desktop_markdown.py`): a save writes untouched paragraphs, headings and
  list items byte for byte, patches the ones with typing in them, and writes new
  ones fresh. Read renders the saved Markdown, not a regenerated copy.
- Transcript and Notes blocks keep their source start and end times. The window
  starts each Transcript block, and puts under each Notes heading, a
  `[▶ 12:34](seek:754.20)` link the player follows. A heading's time is worked
  out when the notes are shown, from the saved notes and the Original
  transcript (`alignment.heading_times`): the heading sections of a block are
  matched in order to its transcript segments by shared rare words and
  numbers, and a heading with weak support gets no link. Nothing extra is saved,
  so older notes get the links too. Summaries read as prose and have no links;
  ones kept in an older typed copy are hidden. Typed copies of Notes and
  Transcript keep the links, while Copy all and text and Markdown exports drop
  them (`formatting.strip_play_links`). JSON exports keep the block times, not
  the estimated heading times.
- Deleting a lecture moves its whole folder to the Trash for 30 days.
- History is kept forever unless the student chooses a period under Settings →
  Storage (`retention.py`). Then the window deletes, at start-up and hourly,
  non-current AI versions and their edited copies, and superseded copy and Edited
  revisions, older than it, holding each lecture's job lock (and the edit lock)
  while it does. The pass, and the Storage dialog's count before it asks, run on a
  background thread (`desktop_history.py`): the window passes the lectures in use
  as data, claims a lecture the student starts using mid-pass (`PassGuard`: the
  pass skips it, or the window waits for the lecture being changed), runs one pass
  at a time, and stops it between lectures when the app closes. Each lecture's
  scan hashes a history file and the Edited base transcript once. The current version of each layer, the copy over it, the current
  Edited revision, and any version a kept one was made from stay. Indexes change
  first: `<layer>-user.json` stops listing a copy, and `edits/trimmed.json` names
  where the Edited chain now stops, before files are removed, so a crash leaves only
  unreferenced files for the next run.

## AI text steps

Each step sends the text in bounded blocks to the local text model and checks
the result before keeping it.

- **Cleanup** (Light, Medium, Heavy; lecture or dictation mode) edits wording.
  Checks for changed numbers, added units or currency, and large deletions keep
  the source text for a failing block. Negation and hedge changes also keep the
  source text at Light, and mark the block for review at Medium and Heavy. Clock
  times count as one value however they are written (10.30, 1030, 10 30, and
  10:30 are the same), and a unit counts its symbol and its word alike ($ and
  dollars). AUTO tries the GPU, then the CPU.
- **Notes** (Mixed or Mostly structured) condense each block into topics and
  points. A line giving a number the recording never said, in digits or words,
  is marked "⚠ check this number". Mostly prose needs no model.
- **Summary** distills the cleanup (or Original before cleanup exists) into a few
  takeaways in the chosen layout. Longer recordings are condensed in parts and
  merged in bounded requests. A part the model finds nothing to note in, such as
  goodbyes at the end, is left out; if it is longer than about a minute of speech,
  the summary carries a review warning. Any other empty answer, an over-limit answer,
  or a merge that makes too little progress stops the run before publication. Final
  takeaways with unsupported numeric values carry a review warning.

Requests within a job are sent together; on the GPU the model also drafts tokens
from the input itself (prompt lookup). Checks catch concrete changes such as
numbers, not every change in meaning, so AI text still needs review.

## Desktop process model

The desktop uses resident model processes (`resident.py`, driven by
`desktop_worker.py`). The lecture worker runs lecture jobs and optional AI
cleanup, including cleanup for dictation. A separate speech worker handles
dictation speech so it can run during a cleanup load. The lecture worker exits
after two minutes without requests and starts again for the next job. The
dictation speech worker stays ready for dictation. When lecture and dictation
use the same speech model, each process can hold its own copy while both are
active. Turning AI off unloads its model. Uninstalling it releases the lecture
worker's file handles before deleting the model. Jobs check
a stop file between cuts or text blocks. Speech resumes at the last checkpoint.
For foreground AI work the desktop saves the current step and any follow-ups
in the lecture's `pending-ai.json`. Resume restarts that step after checking the
current AI setting and model availability. The final successful step clears the file.

Live dictation captures native PCM with Qt (`desktop_dictation.py`). Once a
model-sized window is available, the speech worker reads the flushed frames,
normalizes them on the same sample grid as the final WAV, and uses the lecture
pipeline's pause search and recognition. Only one live chunk runs at a time.
After stop, the batch pipeline keeps the contiguous prefix of saved chunk
results that matches the final WAV's windows and recognizes any remaining
audio. An invalid or missing result falls back to recognition from that window.
The original and custom-word transcripts, snippet matching, formatting, and
optional cleanup use the complete take. Text is saved to dictation history before
Windows Unicode input (`windows_dictation.py`). Changed focus or a failed
insertion leaves the saved copy available. Windows focus checks use UI Automation
on a worker thread.

When the app hides in the tray, it retains the dictation speech model and requests
AI cleanup preloading when a take that needs it starts.

The cleanup level of a take comes from the program that will receive its text
(`dictation.rule_level`). When a take starts, the window records the focused field
and, through `GetWindowThreadProcessId`, `OpenProcess`, and
`QueryFullProcessImageNameW`, the program files of the foreground window and of the
focused field's process. Rules are checked against the window's program first (new
Outlook and Teams put their text boxes in `msedgewebview2.exe`), then the field's
(Store apps run inside `ApplicationFrameHost.exe`). The level is chosen at the
start rather than at insertion because insertion only goes to that same field and
cleanup has to finish before insertion. Rules are saved in
`dictation/settings.json`; with AI features off every take gets Off.

The lecture window deletes dictation takes older than the saved period (30 days by
default) at startup and hourly (`dictation.remove_takes`): the take's
`jobs/<take>` folder, its `engine/lectures/<session>` folder, then its history
record, so a failed deletion leaves the record to try again. Folders without a
record go by their last change. A take in progress is never deleted.

First-run setup (`desktop_setup.py`) downloads the models. Model downloads
(`acquisition.py`) use a pinned manifest, an HTTPS host allowlist, staging, and
per-file size and SHA-256 checks before installing. In-app updates
(`updates.py`, `update_helper.py`) download a GitHub release installer, verify
its SHA-256, wait for current work, and run a separate updater that reinstalls
and reopens the app.

## Recovery

- Interrupted transcription resumes only on request, and only if the source
  fingerprint, model identity, decoder, and cut settings all match the checkpoint.
- An interruption before the first checkpoint, between cuts, or after the last cut
  resumes from the latest saved state; resumed runs give the same Original text as
  uninterrupted ones in the exercised checks. An Original or Balanced already written
  by the interrupted run is kept; resume refuses if Original differs from the checkpoint
  or Balanced does not match Original's segment times.
- An error during transcription marks the lecture failed; it can be resumed once the
  cause, such as a missing FFmpeg, is fixed. An error never marks a lecture failed
  once it is ready.
- One speech job works on a lecture at a time. The command line and the app's worker
  hold the lecture's `job.lock` (an operating-system lock on its first byte) from
  the start of a transcription or resume until its cleanup, notes, and summary end;
  a second job is refused with a message naming the process that has it. The
  operating system releases the lock of a process that crashes or is killed, so its
  lecture can be resumed at once, and the app shows such a lecture as paused when it
  starts. The app offers Resume only while no other job holds the lecture.
- The Trash uses the same lock: a lecture is refused only while a job holds it.
- An import that was killed while copying leaves a folder with a partial private copy
  and no lecture record. The app deletes it at the next start
  (`SessionStore.remove_unfinished_imports`) if its lock is free and it holds only
  the import's own files; the student's own recording is never touched.
- Cancelled or failed AI steps leave the previous complete result in place.
- All metadata is written to a temporary file and renamed into place.

## Modules

Code is in [`src/audio_transcriber`](src/audio_transcriber).

| Area | Modules |
|---|---|
| Records and storage | `models.py` (records), `storage.py` (library, atomic writes, path checks), `editing.py` (Edited revisions), `versions.py` (saved AI results, user copies), `retention.py` (deleting old history), `trash.py`, `reclaim.py` (freeing space) |
| Speech | `media.py` (decoding), `chunking.py`, `checkpoint.py`, `engines.py` (sherpa-onnx and OpenVINO engines), `devices.py` (benchmarks), `pipeline.py` (`BatchRunner`) |
| Text | `cleanup.py` (Balanced rules), `dictionary.py`, `ai_cleanup.py` (text model, prompts, checks), `formatting.py` (notes), `alignment.py` (heading times), `summary.py`, `math_text.py` (finding formulas) |
| Output | `export.py` (text, Markdown, SRT, JSON) |
| Models and updates | `acquisition.py`, `updates.py`, `update_helper.py` |
| Desktop | `desktop.py` (launcher), `desktop_ui.py` (main window), `desktop_player.py`, `desktop_text_view.py` (pop-out view), `desktop_reader.py` (reading view), `desktop_markdown.py` (Notes and Summary Markdown in the text box), `desktop_math.py` (reading view HTML), `desktop_editing.py`, `desktop_versions.py`, `desktop_trash.py`, `desktop_history.py` (history deletion), `desktop_storage.py`, `desktop_setup.py`, `desktop_words.py` (custom words, snippets), `desktop_shortcuts.py` (shortcut field), `desktop_widgets.py` (shared helpers), `desktop_tray.py`, `windows_startup.py` (sign-in entry), `desktop_log.py` (crash log), `desktop_worker.py` |
| Model processes | `resident.py`, `cli.py` (commands, also run inside the model process) |
| Link import (prototype) | `link_import.py` (link checks, FFmpeg download, Chrome and Edge over a DevTools pipe), `link_http.py`, `desktop_link_import.py` |
| Dictation | `desktop_dictation.py`, `desktop_overlay.py` (status), `windows_focus.py` (focused field), `dictation.py`, `dictation_speech.py`, `windows_dictation.py`, `insertion.py`, `config.py` |
| Evaluation | `evaluate.py`, `metrics.py` |

To follow a feature into its tests, search both folders, for example
`rg 'save_transcript' src tests`.

## Library layout

```
<library>/lectures/<id>/
    session.json               status and diagnostics
    source/original.<ext>      private copy of the import (only the audio of a video
                               by default), with source.json (hash)
    checkpoint.json            progress while transcribing
    raw-transcript.json        Original, written once
    balanced-transcript.json   Balanced, written once
    edits/                     Edited revisions
    ai-transcript.json         latest cleanup, history in ai-cleanup-history/
    formatted-transcript.json  latest notes, history in formatting-history/
    summary-transcript.json    latest summary, history in summary-history/
    *-user.json                the user's typed copies
    exports/                   exports, never silently overwritten
<library>/dictation/           dictation settings; per take: jobs/<take>/ (recording),
                               history/<take>.json (recovered text),
                               engine/lectures/<session>/; kept 30 days by default
<library>/trash/               deleted lectures, kept for 30 days
<library>/models/<model-id>/   verified model installs
<library>/cache/cleanup/       compiled text-model caches
```

The default library is `%LOCALAPPDATA%\audio-transcriber` (from `platformdirs`);
`--data-dir` or `AUDIO_TRANSCRIBER_DATA_DIR` overrides it. See [Privacy](PRIVACY.md).

## Packaging

PyInstaller builds the desktop app, the model-process worker, and the updater into
one folder, and Inno Setup installs it per user without administrator rights. The
installer bundles Python and FFmpeg; models download on first launch. See the
[packaging guide](packaging/README.md).
