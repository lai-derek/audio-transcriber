# Experimental Windows recipe; see packaging/README.md before redistribution.
from pathlib import Path
import os
import runpy
import sys

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

root = Path(SPECPATH).parent
# Avoid resolving Qt dependencies from unrelated tools on the developer's PATH.
windows = Path(os.environ["WINDIR"])
os.environ["PATH"] = os.pathsep.join(
    str(path) for path in (Path(sys.executable).parent, Path(sys.base_prefix), windows / "System32", windows)
)
ov_data, ov_bins, ov_hidden = collect_all("openvino")
genai_data, genai_bins, genai_hidden = collect_all("openvino_genai")
# GenAI loads this extension dynamically; import analysis does not collect its DLL.
tokenizer_bins = collect_dynamic_libs("openvino_tokenizers")
# Parakeet runs through sherpa-onnx; its extension loads onnxruntime.dll and the
# sherpa-onnx DLLs from its own folder, which import analysis does not collect.
sherpa_bins = collect_dynamic_libs("sherpa_onnx")
assets = runpy.run_path(str(root / "packaging" / "bundle_assets.py"))
notice_data = assets["collect_notices"](root, Path(workpath) / "notices")
notice_data.append((str(root / "packaging" / "GettingStarted.html"), "help"))
# The Notes and Summary reading view: its page, script, styles and pinned KaTeX.
reader_data = [
    (str(path), str(Path("audio_transcriber") / path.parent.relative_to(root / "src" / "audio_transcriber")))
    for path in (root / "src" / "audio_transcriber" / "assets" / "reader").rglob("*")
    if path.is_file()
]
decoder = root / "build/ffmpeg/ffmpeg.exe"
if not decoder.is_file():
    raise RuntimeError("Build the bundled decoder with packaging/build_ffmpeg.sh first.")
notice_data.append((str(decoder), "ffmpeg"))


# Qt WebEngine's library links against Qt Quick, and PyInstaller's PySide6 hooks follow
# that to the QtQuick and QtQml Python modules, whose hook collects the whole QML import
# tree (PySide6/qml) and the 100-odd Qt libraries its plugins need. The app shows no QML:
# keep those Python modules out so the tree is never collected. The Qt Quick and QML
# libraries Qt6WebEngineCore.dll itself loads are still found by the DLL dependency scan
# and checked against the allowlist below.
UNUSED_QT_MODULES = [
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtQuick3D", "PySide6.QtWebEngineQuick", "PySide6.QtQuickTest",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.Qt3DCore", "PySide6.QtScxml",
    "PySide6.QtSensors", "PySide6.QtLocation", "PySide6.QtRemoteObjects",
    "PySide6.QtVirtualKeyboard", "PySide6.QtWebView", "PySide6.QtWebSockets",
]

a = Analysis(
    [str(root / "packaging" / "desktop_entry.py")],
    pathex=[str(root / "src")],
    hookspath=[str(root / "packaging" / "hooks")],
    binaries=ov_bins + genai_bins + tokenizer_bins + sherpa_bins,
    datas=ov_data + genai_data + notice_data + reader_data
    + [
        (str(root / "src/audio_transcriber/sounds" / f"{theme}-{event}.wav"), "audio_transcriber/sounds")
        for theme in ("beep", "switch", "chimes")
        for event in ("start", "stop", "failure")
    ],
    hiddenimports=ov_hidden + genai_hidden + ["sherpa_onnx"],
    excludes=UNUSED_QT_MODULES,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Audio Transcriber", console=False)

worker = Analysis(
    [str(root / "packaging" / "worker_entry.py")],
    pathex=[str(root / "src")],
    hookspath=[str(root / "packaging" / "hooks")],
    binaries=ov_bins + genai_bins + tokenizer_bins + sherpa_bins,
    datas=ov_data + genai_data + notice_data,
    hiddenimports=ov_hidden + genai_hidden + ["sherpa_onnx"],
    # The worker never shows text; keep the reading view's WebEngine out of it.
    excludes=UNUSED_QT_MODULES + [
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
        "audio_transcriber.desktop_reader",
    ],
)
worker_pyz = PYZ(worker.pure)
worker_exe = EXE(
    worker_pyz, worker.scripts, [], exclude_binaries=True,
    name="audio-transcriber-worker", console=True,
)
# Widgets uses raster rendering; the optional Mesa software-OpenGL DLL is unused.
for analysis in (a, worker):
    analysis.binaries = [
        item for item in analysis.binaries
        if Path(item[0]).name.lower() != "opengl32sw.dll"
    ]
    allowed_qt = {
        "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Network.dll",
        "Qt6Multimedia.dll", "Qt6MultimediaWidgets.dll", "Qt6Svg.dll",
    }
    if analysis is a:
        # The reading view (Notes and Summary formulas). Anything else WebEngine pulls
        # in still stops the build for review; QtWebEngineProcess.exe and its
        # resources come from PyInstaller's PySide6 hooks.
        allowed_qt |= {
            "Qt6WebEngineCore.dll", "Qt6WebEngineWidgets.dll", "Qt6WebChannel.dll",
            "Qt6Positioning.dll", "Qt6Quick.dll", "Qt6QuickWidgets.dll", "Qt6Qml.dll",
            "Qt6QmlModels.dll", "Qt6QmlMeta.dll", "Qt6QmlWorkerScript.dll",
            "Qt6OpenGL.dll", "Qt6OpenGLWidgets.dll", "Qt6PrintSupport.dll",
        }
    unexpected = {
        Path(item[0]).name for item in analysis.binaries
        if Path(item[0]).name.startswith("Qt6") and Path(item[0]).name not in allowed_qt
    }
    if unexpected:
        raise RuntimeError(f"Review newly collected Qt libraries and their sources: {unexpected}")
    # No QML import tree either (see UNUSED_QT_MODULES); its plugins would need review.
    # TOC entries are (destination, source, kind).
    qml = sorted(
        item[0] for item in analysis.binaries + analysis.datas
        if Path(item[0]).parts[:2] == ("PySide6", "qml")
    )
    if qml:
        raise RuntimeError(f"Review the collected QML tree: {qml[:5]}")
    debug = sorted(item[0] for item in analysis.datas if ".debug." in Path(item[0]).name)
    if debug:
        raise RuntimeError(f"Debug-build Qt resources were collected: {debug[:5]}")
    if analysis is worker:
        webengine = {
            item[0] for item in analysis.binaries + analysis.datas
            if Path(item[0]).parts[:1] == ("PySide6",) and "webengine" in item[0].lower()
        }
        if webengine:
            raise RuntimeError(f"The worker must not carry Qt WebEngine: {webengine}")
coll = COLLECT(
    exe, worker_exe, a.binaries, a.datas, worker.binaries, worker.datas,
    name="Audio Transcriber",
)
# One-file helper must remain runnable while the onedir application is replaced.
updater = Analysis(
    [str(root / "packaging" / "updater_entry.py")],
    pathex=[str(root / "src")], binaries=[], datas=[], hiddenimports=[],
)
updater_pyz = PYZ(updater.pure)
updater_exe = EXE(
    updater_pyz, updater.scripts, updater.binaries, updater.datas, [],
    name="audio-transcriber-updater", console=False,
)
import shutil
shutil.copy2(str(Path(DISTPATH) / "audio-transcriber-updater.exe"),
             str(Path(DISTPATH) / "Audio Transcriber" / "audio-transcriber-updater.exe"))
