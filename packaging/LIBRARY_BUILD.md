# Library sources and rebuilds

The Windows app uses unmodified PyPI wheels for PySide6/Shiboken 6.12.1 and
Qt 6.12.1. `third-party-sources.json` lists the upstream archives and SHA-256
hashes. The release's `audio-transcriber-0.7.4-library-sources.zip` contains those
archives, this guide, and notices. Qt DLLs and plugins remain separate files;
compatible rebuilt libraries can replace them in `_internal/PySide6/`.
Replace Shiboken in `_internal/shiboken6/`. Close the app before replacing files.
Keep a backup of the original bundle. No signature check prevents replacements.

## Qt and PySide

Extract the Qt module archives side by side into a Qt source folder. With a
Windows x64 MSVC 2022 developer shell, CMake and Ninja, build Qt Base first.
The example assumes the extracted Qt Base source is in `C:\Qt\src`:

```powershell
New-Item -ItemType Directory -Force C:\Qt\build-base | Out-Null
Set-Location C:\Qt\build-base
C:\Qt\src\qtbase-everywhere-src-6.12.1\configure.bat -prefix C:\Qt\custom -release -shared -opensource -confirm-license -nomake examples -nomake tests
cmake --build . --parallel
cmake --install .
```

Then build the supplied add-on modules with
`C:\Qt\custom\bin\qt-configure-module.bat SOURCE_FOLDER`, followed by the
same CMake build/install commands. Build Qt Multimedia against the FFmpeg
libraries described below. Build PySide/Shiboken from the supplied pyside-setup
archive with Python 3.14, the rebuilt Qt's qtpaths, and its documented LLVM/Clang
prerequisites:

```powershell
python setup.py bdist_wheel --qtpaths=C:\Qt\custom\bin\qtpaths.exe --parallel=4
```

The archives include the detailed build documentation. The Qt build-recipes
archive contains upstream provisioning scripts and compiler configurations.
These are rebuild instructions; we have not rebuilt the upstream wheels locally.

## FFmpeg and zlib

The playback DLLs report FFmpeg 9.0.2. Qt's v6.12.1 Windows provisioning recipe
uses the unmodified upstream `ffmpeg-9.0.2.tar.gz` (SHA-1
`40c70cddcdc2e32b1b0fad2c85915c9145532452`). It decompresses to the same tar
archive as the included `ffmpeg-9.0.2.tar.xz`, which is also the source of the
bundled decoder below. The recipe and `ffmpeg_config_options.txt` are inside the
Qt build-recipes archive under `coin/provisioning/common/`.

The binary reports this configuration:

```text
--prefix=/c/FFmpeg-n9.0.2/build/msvc/installed --disable-programs --disable-doc --disable-debug --enable-network --disable-lzma --enable-pic --disable-vulkan --disable-v4l2-m2m --disable-decoder=truemotion1 --disable-avdevice --disable-avfilter --enable-zlib --extra-cflags=-I/c/zlib-1.3.1/build/amd64 --extra-ldflags='-LIBPATH:/c/zlib-1.3.1/build/amd64' --toolchain=msvc --enable-shared --disable-static
```

Use an MSVC x64 developer shell, MSYS2, Make and NASM. Run configure from a
separate FFmpeg build directory, adjusting the prefix and zlib paths, then
`make -j4 install`. Qt's `windows/zlib.ps1` builds zlib 1.3.1 and applies two
build fixes: remove the unistd.h include from zconf.h and the fixed DLL base
address from win32/Makefile.msc. Both fixes and their build commands are supplied
in that recipe. No local FFmpeg patches were made.

Qt Multimedia's attribution metadata, the DLLs' reported version and
configuration, and the versioned provisioning recipe all identify FFmpeg 9.0.2.

Qt/PySide are used under LGPLv3 and FFmpeg under LGPLv2.1 or later. Their source
archives contain their licenses and third-party notices. You may modify the
libraries and reverse-engineer the app to debug those modifications. Audio Transcriber's
own source and packaging recipe are available in the same release and repository.

## Qt WebEngine and Qt Quick

The Notes and Summary reading view bundles Qt WebEngine 6.140.0 (from
`PySide6_WebEngine` 6.12.1.140, based on Chromium 140) and the Qt 6.12.1
libraries it loads: Qt Quick and Qt QML (`qtdeclarative`), Qt WebChannel and
Qt Positioning. Their upstream source archives are pinned and SHA-256 verified
in `third-party-sources.json`:

- `qtdeclarative-everywhere-src-6.12.1.tar.xz`,
  `qtwebchannel-everywhere-src-6.12.1.tar.xz` and
  `qtpositioning-everywhere-src-6.12.1.tar.xz` from
  `https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/`.
- `qtwebengine-everywhere-src-6.140.0.tar.xz` from
  `https://download.qt.io/official_releases/qtwebengine/6.140/6.140.0/src/`
  (matching the `6.140.0.0` file version of `Qt6WebEngineCore.dll` and
  `Qt6WebEngineWidgets.dll`; Qt ships WebEngine under the `6.140` series rather
  than `6.12.1`).

`collect_sources.py` collects both named license/notice/attribution files and
each Qt module's top-level `LICENSES/*.txt` files into `qt-third-party-notices.txt`,
including Chromium's third-party notices from `qtwebengine`.

Rebuilding Qt WebEngine follows the same `qt-configure-module.bat` steps after Qt
Base, Qt Declarative, Qt WebChannel and Qt Positioning; it also needs the Chromium
build prerequisites listed in Qt WebEngine's own documentation in the archive.

## Bundled command-line decoder

The separate `_internal/ffmpeg/ffmpeg.exe` decoder is built from FFmpeg 9.0.2,
whose exact archive and SHA-256 are recorded in `third-party-sources.json`.
It is a separate build from Qt's playback DLLs described above, from the same
source release.

Run `prepare_ffmpeg.py`, then `build_ffmpeg.sh` in an MSYS2 UCRT64 environment
with Make and the UCRT64 GCC toolchain. In the repository, these scripts are under
`packaging/`; the source ZIP includes copies. The build disables GPL, nonfree,
network protocols, and automatic detection of external libraries. It enables
local WAV/MP3/MOV demuxing, supported audio decoders, resampling, and PCM WAV
output. Its license is LGPLv2.1 or later. Replace the executable with a compatible
modified build to use your changes; the application invokes it as a separate process.
