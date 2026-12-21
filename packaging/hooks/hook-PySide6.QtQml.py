"""QtQml without the QML import tree.

PyInstaller's own hook also collects every module under PySide6/qml with the Qt
libraries their plugins need (about a hundred). The app shows no QML; the spec keeps
QtQml out with `excludes`, and this hook makes sure the tree stays out if anything
imports QtQml anyway. The spec's allowlist still checks every Qt library collected.
"""

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
