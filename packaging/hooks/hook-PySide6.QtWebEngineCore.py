"""Qt WebEngine for the reading view, without the debug-build resources.

The same as PyInstaller's own hook (the helper process, its resources and Chromium's
locales), except that the Windows wheel's *.debug.pak and *.debug.bin files, which only
a debug build of Qt loads (about 80 MB), are never collected.
"""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

hiddenimports, binaries, datas = [], [], []
if pyside6_library_info.version is not None:
    hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
    webengine_binaries, webengine_datas = pyside6_library_info.collect_qtwebengine_files()
    binaries += webengine_binaries
    for source, destination in webengine_datas:
        folder = Path(source)
        if not folder.is_dir():
            datas.append((source, destination))
            continue
        for item in sorted(folder.rglob("*")):
            if item.is_file() and ".debug." not in item.name:
                target = Path(destination) / item.parent.relative_to(folder)
                datas.append((str(item), str(target)))
    hiddenimports += ["PySide6.QtPrintSupport"]
