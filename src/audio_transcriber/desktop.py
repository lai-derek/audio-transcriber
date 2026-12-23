from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

from .cli import default_data_dir


def worker_command(arguments: list[str]) -> tuple[str, list[str]]:
    """Use a console worker beside the frozen GUI, or this Python environment."""
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).with_name("audio-transcriber-worker.exe")), arguments
    return sys.executable, ["-m", "audio_transcriber.cli", *arguments]


def main() -> int:
    parser = argparse.ArgumentParser(prog="audio-transcriber-desktop")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--model-root", type=Path, default=None)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument(
        "--tray",
        action="store_true",
        help="start in the Windows notification area if tray dictation is already enabled",
    )
    args = parser.parse_args()
    data_dir = (args.data_dir or default_data_dir()).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        from PySide6.QtCore import QLockFile, QTimer
        from PySide6.QtNetwork import QLocalServer, QLocalSocket
        from PySide6.QtWidgets import QApplication, QMessageBox

        from .desktop_ui import LectureWindow
        from .desktop_widgets import install_wheel_guard
    except ImportError as error:
        import traceback

        log = data_dir / "startup-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        error_message = (
            "Desktop dependencies could not load"
            if getattr(sys, "frozen", False)
            else ("Install the 'desktop' extra to run the Windows application")
        )
        raise SystemExit(f"{error_message}. Details: {log}") from error

    app = QApplication(sys.argv)
    install_wheel_guard(app)
    app.setApplicationName("Audio Transcriber")
    endpoint = (
        "audio-transcriber-"
        + hashlib.sha256(os.fsencode(os.path.normcase(str(data_dir)))).hexdigest()[:32]
    )

    def reopen_running() -> bool:
        socket = QLocalSocket()
        socket.connectToServer(endpoint)
        connected = socket.waitForConnected(350)
        socket.disconnectFromServer()
        return connected

    app_mutex = None
    if os.name == "nt" and getattr(sys, "frozen", False):
        from .update_helper import APP_MUTEX, UPDATE_MUTEX, WindowsMutex

        updating = WindowsMutex(UPDATE_MUTEX)
        app_mutex = WindowsMutex(APP_MUTEX)
        update_idle = updating.acquire()
        allowed = update_idle and app_mutex.acquire()
        updating.close()
        if not allowed:
            app_mutex.close()
            if args.tray or (update_idle and reopen_running()):
                return 0
            QMessageBox.information(
                None, "Audio Transcriber", "The app or its updater is already open."
            )
            return 1
    lock = QLockFile(str(data_dir / "desktop.lock"))
    if not lock.tryLock(0):
        if app_mutex:
            app_mutex.close()
        if args.tray or reopen_running():
            return 0
        message = QMessageBox()
        message.setWindowTitle("Audio Transcriber")
        message.setIcon(QMessageBox.Icon.Warning)
        message.setText("This lecture library is already open in another window.")
        message.exec()
        return 1
    from .desktop_log import DesktopLog

    desktop_log = DesktopLog(data_dir)  # Only once this library is ours.
    desktop_log.start()
    from .storage import SessionStore

    # A lecture left "processing" by a job that crashed or was killed (its job lock is
    # free) is shown as interrupted, ready to resume; running jobs are left alone.
    try:
        store = SessionStore(data_dir)
        store.recover_interrupted()
        store.remove_unfinished_imports()
    except OSError, ValueError:
        pass
    trim = QTimer(app)
    trim.timeout.connect(desktop_log.trim_faults)
    trim.start(10 * 60 * 1000)
    window = LectureWindow(data_dir, args.model_root, args.ffmpeg)
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def reopen_window() -> None:
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if connection is not None:
                connection.close()
                connection.deleteLater()
        if not window.exiting:
            window._bring_to_front()

    server.newConnection.connect(reopen_window)
    server.listen(endpoint)
    window.open_desktop(args.tray)
    QTimer.singleShot(0, window.first_launch)
    result = app.exec()
    desktop_log.clean_exit(int(result))
    lock.unlock()
    if app_mutex:
        app_mutex.close()
    return int(result)


if __name__ == "__main__":
    sys.exit(main())
