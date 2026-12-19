# Import formats with the shipped decoder (December 18, 2026)

A 60-second excerpt (120–180 s) of the public TED-LIUM Craig Venter talk was
written as 16 kHz mono WAV, then encoded with a full FFmpeg 9.0.2 build as MP3
(LAME, 128 kb/s), M4A (AAC, 128 kb/s) and MP4 (H.264 gray video with the same
AAC audio). Two broken inputs were added: 16 bytes of text named `.mp3`, and the
first 100,000 bytes of the M4A. Each went through `audio-transcriber transcribe`
from this branch with Parakeet on CPU, cleanup and formatting off, `--audio-only`,
and the restricted FFmpeg build the installer bundles (`build/ffmpeg`, LGPL
configuration: WAV, MP3, MOV/MP4, HLS, MPEG-TS and AAC demuxers only).

| Input | Result | Stored source | Words vs WAV | Segment starts vs WAV |
|---|---|---|---:|---:|
| WAV | ready (read directly) | `original.wav` | 0 edits / 157 | identical |
| MP3 | ready (FFmpeg) | `original.mp3` | 0 edits | identical |
| M4A | ready (FFmpeg) | `original.m4a` | 0 edits | identical |
| MP4 | ready (FFmpeg) | `original.m4a` (audio only) | 0 edits | identical |
| Text named `.mp3` | failed: "media decoding failed … Invalid data found" | kept, resumable | — | — |
| Truncated M4A | failed: "… moov atom not found" | kept, resumable | — | — |

The failures marked their lectures failed at `prepare-source` with
`decode-failure`, as designed. This checks decoding and timestamps relative to
the WAV, not timestamp accuracy against the audio itself, which still needs
hand-marked times. HLS link import and its errors are covered by the automated
tests (`tests/test_link_import.py`) and were not exercised against a live site.
