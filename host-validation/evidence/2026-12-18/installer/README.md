# Windows installer validation, 1.0.0 candidate

`results.json` is the unedited report from one run of
`host-validation/Test-WindowsInstaller.py` on December 18, 2026: Lenovo ThinkPad
(Intel Core Ultra 5 335, 32 GB), Windows 11 Home 10.0.26300, on AC power. It
contains no paths or user data.

- PyInstaller 6.22.3 bundle of the 1.0.0 source; Inno Setup 6.7.3; installer
  440 MB with `BundleCompression=none` (the validation build, not the release
  compression).
- The test installs under a separate validation identity
  (`Audio Transcriber Validation`) into scratch folders, so the owner's installed
  app, library and shortcuts were not touched. The identity was uninstalled at the
  end and its registry key is absent.
- Media: a 60-second excerpt of the public TED-LIUM talk used in the benchmarks.
  Models: read from the owner's installed model folder; nothing was downloaded
  (`installed_worker_model_download: not requested`).
- Passed: compile, fresh install (1,310 payload files verified), desktop shortcut
  open and removal, installed worker CPU transcription with Medium cleanup, Notes,
  Summary and exports, reinstall, versioned reinstall 1.0.0 to 1.0.1, independent
  updater with reopen, uninstall with library files preserved, and the frozen GUI
  review (`frozen_window`).

Not covered: the visual installer wizard, a real microphone, display scaling, a
second Windows computer, and the items under `frozen_window.unverified`.

## Fixes this run needed

Earlier runs on this candidate failed at the desktop-shortcut and updater-reopen
checks. A new library asks the tray question on its first close, and an empty
library starts the first-run model download. The test now seeds those libraries
with `model_setup` set to the current setup version and `tray_dictation: off`.
Two earlier attempts had begun downloading the speech model into scratch libraries
before this fix; the partial files were deleted.

## Repeat

```powershell
pip install pyinstaller==6.22.3
python -m PyInstaller --noconfirm packaging\audio-transcriber.spec   # needs build\ffmpeg and build\source-materials, see packaging\README.md
python host-validation\Test-WindowsInstaller.py `
  --compiler "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" `
  --bundle "dist\Audio Transcriber" --validation-dir .scratch\installer-check `
  --media <60-second public excerpt> `
  --model-root "$env:LOCALAPPDATA\audio-transcriber\models" `
  --ffmpeg build\ffmpeg\ffmpeg.exe --check-cleanup --check-updater
```

The run needs about 14 GB of free disk space while it works.
