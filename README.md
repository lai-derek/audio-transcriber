# Audio Transcriber

Review lectures without scrubbing through the recording. Read the **Summary**
for the main ideas, then click a timestamp under a heading in **Notes** to
hear the explanation again.

Audio Transcriber turns English recordings into editable transcripts, study
notes, and summaries on your Windows PC. No account required.

[**Download for Windows x64**](https://github.com/lai-derek/audio-transcriber/releases/latest) ·
[User guide](docs/USER_GUIDE.md) · [Privacy](PRIVACY.md)

## Demo

[![Import a lecture, review equations, and replay a passage](https://raw.githubusercontent.com/lai-derek/audio-transcriber/main/media/preview.gif)](https://github.com/lai-derek/audio-transcriber/blob/main/media/demo.mp4)

[Full video with sound · 22 seconds](https://github.com/lai-derek/audio-transcriber/blob/main/media/demo.mp4) · [Lecture credit](https://github.com/lai-derek/audio-transcriber/blob/main/media/README.md)

## Get started

Run the installer ending in `-windows-x64.exe`. [Windows may warn you](docs/USER_GUIDE.md#install-on-windows)
because it's unsigned. Allow 10–12 GiB for setup with both models.
After model setup, local files and dictation work offline.

Drag in a recording or [import a lecture from Canvas](docs/USER_GUIDE.md#import-from-a-link).
Edit the transcript, check the notes against the audio, and export as text,
Markdown, subtitles, or JSON.

## Live dictation

Dictate directly into a text box or use **Record a copy** to paste the text
wherever you need it. Enable global shortcuts and use **Ctrl+Alt+Space** or
set your own shortcut. Shortcuts stay active with **Dictation settings** closed and
are remembered across restarts. Open **Dictations** to search, play, or copy
past takes, or assign **Copy last dictation** to copy without switching apps. Enable
[tray mode](docs/USER_GUIDE.md#dictate-from-the-tray) to close the main window too.

Choose how much AI cleanup to apply in each app. Use [custom words and
snippets](docs/USER_GUIDE.md#words-and-snippets) to correct spellings and
expand spoken phrases into saved text.

## On-device AI and performance

- **Speech recognition.** NVIDIA Parakeet (INT8) transcribed a 15-minute TED talk
  in **44 seconds** on a laptop CPU with a **3% word error rate**.
  [Benchmarks against Whisper Small and Base](docs/BENCHMARKS.md#speech-accuracy-and-speed)
  also cover lecture clips, noise, and silence.
- **Local LLM inference.** Qwen2.5 7B (INT4) runs on Intel integrated graphics
  via OpenVINO GenAI. Request batching and prompt lookup decoding cut cleanup
  time on the same talk from [**about 135 seconds to 14 seconds**](docs/BENCHMARKS.md#text-model-batching-prompt-lookup-and-keyvalue-precision).

[Architecture](ARCHITECTURE.md) · [Benchmarks](docs/BENCHMARKS.md) ·
[Development](DEVELOPMENT.md) · [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
