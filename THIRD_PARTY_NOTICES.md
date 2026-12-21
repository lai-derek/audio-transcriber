# Third-party notices

Audio Transcriber source is MIT-licensed. The Windows bundle includes these runtime
components from the build environment. The exact Python and package versions in
each build are recorded in its `runtime-inventory.json`, described below.

- Python — PSF license and notices.
- platformdirs — MIT.
- PySide6 / Qt for Python and Shiboken — LGPL-3.0 or the alternative
  licenses supplied by Qt. Qt libraries remain separate, replaceable DLLs.
  The matching Qt and PySide sources are pinned in
  [`packaging/third-party-sources.json`](packaging/third-party-sources.json).
- OpenVINO, OpenVINO GenAI, and OpenVINO Tokenizers — Apache-2.0.
- OpenVINO Telemetry — Apache-2.0; installed as an upstream dependency.
  This application does not use its telemetry API.
- NumPy — BSD and included component notices.
- sherpa-onnx and sherpa-onnx-core — Apache-2.0
  ([source](https://github.com/k2-fsa/sherpa-onnx)). They run the Parakeet speech
  model. sherpa-onnx's LICENSE covers sherpa-onnx-core, which ships none of its own.
- ONNX Runtime 1.28.2 (`onnxruntime.dll`, shipped inside sherpa-onnx-core) — MIT,
  Copyright (c) Microsoft Corporation; the text is in `_internal/licenses/onnxruntime-MIT.txt`.
  ONNX Runtime's own third-party notices are in
  `_internal/licenses/onnxruntime-ThirdPartyNotices.txt`, copied unchanged from the
  prebuilt archive that sherpa-onnx 2.0.3 pins,
  [`onnxruntime-win-x64-MT-Release-1.28.2.tar.bz2`](https://github.com/csukuangfj/onnxruntime-libs/releases/tag/v1.28.2).
- KaTeX 0.19.1 (`audio_transcriber/assets/reader/katex/`: `katex.min.js`,
  `katex.min.css`, `contrib/copy-tex.min.js` and the WOFF2 fonts) — MIT,
  Copyright (c) 2013-2020 Khan Academy and other contributors; the text is in
  `katex/LICENSE` beside the files. Copied unchanged from the npm package
  `katex-0.19.1.tgz` (SHA-256
  `24da5a599eb2fcede2e270b99a6ff48bca816beecc95feeb84e8cccbd1bb34fd`, matching
  the registry's published integrity). It typesets formulas in the Notes and
  Summary reading view.
- Qt WebEngine 6.140.0 (Chromium 140-based, from `PySide6_WebEngine` 6.12.1.140)
  for the reading view, together with Qt Declarative (Quick/QML), Qt WebChannel
  and Qt Positioning 6.12.1. Qt WebEngine's own code is LGPL-3.0 (or GPL-2.0 or
  GPL-3.0). The Chromium code it contains is under several licenses, the most
  restrictive being LGPL-2.1, according to Qt's
  [Qt WebEngine Licensing](https://doc.qt.io/qt-6/qtwebengine-licensing.html)
  page, which lists WebKit and FFmpeg among the parts under LGPL-2.1. Chromium's notices are the license files each component's
  `README.chromium` names. Qt Declarative, Qt WebChannel and Qt Positioning are
  LGPL-3.0.
  Their matching source archives are pinned in
  [`packaging/third-party-sources.json`](packaging/third-party-sources.json).
- Qt Multimedia's FFmpeg 9.0.2 playback libraries — LGPL-2.1 or later.
  Their reported configuration uses shared libraries, zlib 1.3.1, and does not
  enable GPL or nonfree components.
- FFmpeg 9.0.2 (`_internal/ffmpeg/ffmpeg.exe`) — LGPL-2.1 or later. A minimal
  build that decodes WAV, MP3, M4A, and MP4 audio and saves audio from web links
  (HTTPS through Windows Schannel, HLS playlists) as M4A, with GPL and nonfree
  components disabled.
  The app runs it as a separate program; its build settings are in
  [`packaging/build_ffmpeg.sh`](packaging/build_ffmpeg.sh).

The bundle's `_internal/licenses/` folder contains Python's license, package
license files and notices, GPL/LGPL texts, and `runtime-inventory.json` with exact
Python and package versions and notice hashes. OpenVINO's native component notices and
NumPy's bundled component licenses are copied from their installed packages.
PyInstaller and its hooks build the app; the
[bootloader license exception](https://pyinstaller.org/en/stable/license.html)
permits distributing the generated application under its own license.
Inno Setup is a build tool, not an installed runtime dependency.

Binary releases are accompanied by `audio-transcriber-VERSION-library-sources.zip`
(for example `audio-transcriber-0.7.4-library-sources.zip`), with
pinned Qt/PySide, FFmpeg and zlib sources, upstream build recipes, and
[rebuild instructions](packaging/LIBRARY_BUILD.md). The installer includes those
instructions, the source manifest, and upstream attribution/license files in
`_internal/licenses/`. You may replace the shared libraries with compatible
modified builds and reverse-engineer the app to debug those modifications.
Audio Transcriber makes no local changes to the upstream libraries.

The bundle excludes the unused Qt Virtual Keyboard and PDF plugins and the
software OpenGL renderer. It uses the Widgets interface and native media plugins.
See [Qt for Python licensing](https://doc.qt.io/qtforpython-6/licenses.html) and
[FFmpeg's distribution guidance](https://ffmpeg.org/legal.html).

## Separately downloaded files

Source installations use an FFmpeg executable that you install yourself; its
license depends on that build. Model weights are downloaded separately and do not
inherit the application's MIT license.

The default speech model is NVIDIA's
[Parakeet TDT 0.6B v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2), licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The app downloads the sherpa-onnx
project's conversion, `csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8` at revision
`84b478d541cdbf0c296a7ab5f1e20a6f8f998114`: the original weights exported to ONNX and
quantized to int8. Audio Transcriber does not modify them further.

The cleanup manifest pins `OpenVINO/Qwen2.5-7B-Instruct-int4-ov` at revision
`51f38f02586876c08ca2a604224da20ea61685b8`, derived from Qwen2.5-7B-Instruct
under Apache-2.0. See the [artifact model card](https://huggingface.co/OpenVINO/Qwen2.5-7B-Instruct-int4-ov)
and [original model license](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/blob/main/LICENSE).

## Bundled FFmpeg decoder

Installer builds include a separate FFmpeg 9.0.2 executable for local decoding,
built under LGPLv2.1 or later with GPL/nonfree features disabled. Its source,
configuration, and rebuild scripts accompany binary releases in the library-source
ZIP. See [rebuild instructions](packaging/LIBRARY_BUILD.md#bundled-command-line-decoder).
This software uses FFmpeg; its source is available with the binary release.

## YouTube imports

The app downloads [yt-dlp 2026.12.12](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12)
separately for YouTube links. See its [licensing information](https://github.com/yt-dlp/yt-dlp#licensing)
and [source](https://github.com/yt-dlp/yt-dlp/tree/2026.12.12).
