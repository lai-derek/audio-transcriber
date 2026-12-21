"""Qt Positioning without the unused position plugins.

Qt WebEngine links against Qt Positioning, which the app never uses for location.
PyInstaller's own hook collects PySide6/plugins/position, and qtposition_nmea.dll
pulls in Qt6SerialPort.dll. Leaving those plugins out keeps Qt6SerialPort.dll out
before the dependency scan runs.
"""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [
    item for item in binaries if Path(item[1]).parts[:3] != ("PySide6", "plugins", "position")
]
