import importlib.util
import math
import os
import struct
import sys
import wave
from pathlib import Path

import pytest

STUB_DIR = Path(__file__).parent / ".stubs"


@pytest.fixture(autouse=True)
def text_box_instead_of_reading_view(monkeypatch):
    """Notes and Summary open in the text box: Qt WebEngine is not started unless a test
    asks for it, or AUDIO_TRANSCRIBER_TEST_WEBENGINE=1 runs the real reading view."""
    if os.environ.get("AUDIO_TRANSCRIBER_TEST_WEBENGINE") != "1":
        monkeypatch.setenv("AUDIO_TRANSCRIBER_NO_READING_VIEW", "1")


@pytest.fixture(autouse=True)
def no_unexpected_draft_dialog(monkeypatch):
    """The dialog for a draft that cannot be saved would wait forever offscreen. Unless a
    test answers it (or uses keep_editing_drafts), it keeps the draft ("stay") and the
    test fails afterwards."""
    asked: list[str] = []
    expected: list[bool] = []
    module = sys.modules.get("audio_transcriber.desktop_ui")
    if module is not None:

        def ask(self, message: str) -> str:
            asked.append(message)
            return "stay"

        monkeypatch.setattr(module.LectureWindow, "_ask_about_draft", ask)
    yield asked, expected
    if asked and not expected:
        pytest.fail(f"unexpected draft dialog: {asked}")


@pytest.fixture
def keep_editing_drafts(no_unexpected_draft_dialog):
    """Answer every draft dialog with Keep editing; the messages asked, in order."""
    asked, expected = no_unexpected_draft_dialog
    expected.append(True)
    return asked


@pytest.fixture
def tiny_desktop_models(monkeypatch):
    """Use empty synthetic weights for the desktop's manifest-size checks."""
    from dataclasses import replace

    from audio_transcriber import desktop_ui
    from audio_transcriber.acquisition import check_model_files

    def check(root, spec):
        files = tuple(replace(entry, size=0) for entry in spec.files)
        return check_model_files(root, replace(spec, files=files))

    monkeypatch.setattr(desktop_ui, "check_model_files", check)


def enable_python_stub_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Launch test decoder scripts through Python where shebangs are not executable."""
    if os.name != "nt":
        return
    from audio_transcriber import media

    for name in ("build_ffmpeg_args", "build_audio_copy_args"):
        build_args = getattr(media, name)

        def python_args(
            ffmpeg_path: str, source: Path, destination: Path, build_args=build_args
        ) -> list[str]:
            return [sys.executable, *build_args(ffmpeg_path, source, destination)]

        monkeypatch.setattr(media, name, python_args)


@pytest.fixture(scope="session", autouse=True)
def deny_network_by_default():
    """The default suite must never touch the network.

    Live runs opt out explicitly via AUDIO_TRANSCRIBER_RUN_LIVE=1. Blocking happens at
    the raw socket layer so any unexpected DNS/HTTP/dataset access fails loudly
    instead of silently succeeding.
    """
    if os.environ.get("AUDIO_TRANSCRIBER_RUN_LIVE") == "1":
        yield
        return
    import socket as socket_module

    class DeniedSocket(socket_module.socket):
        def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
            raise AssertionError(
                "network socket created during the default (network-free) test suite"
            )

    original_socket = socket_module.socket

    def denied_create_connection(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("network disabled in the default test suite")

    original_create_connection = socket_module.create_connection
    socket_module.socket = DeniedSocket
    socket_module.create_connection = denied_create_connection
    yield
    socket_module.socket = original_socket
    socket_module.create_connection = original_create_connection


@pytest.fixture(scope="session", autouse=True)
def ffmpeg_log_outside_capture(pytestconfig):
    """Keep Windows Qt media logs out of pipes that reuse pytest's closed stderr handle."""
    if sys.platform != "win32" or pytestconfig.getoption("capture") != "fd":
        return
    spec = importlib.util.find_spec("PySide6")
    if spec is None or not spec.submodule_search_locations:
        return
    library = next(Path(spec.submodule_search_locations[0]).glob("avutil-*.dll"), None)
    if library is None:
        return

    import ctypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [ctypes.c_uint32]
    kernel.GetStdHandle.restype = ctypes.c_void_p
    kernel.SetStdHandle.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    stderr = 0xFFFFFFF4  # STD_ERROR_HANDLE
    captured = kernel.GetStdHandle(stderr)
    # avutil's CRT snapshots the handle on load. Keep this one open until process exit.
    fd = os.open(os.devnull, os.O_WRONLY)
    if not kernel.SetStdHandle(stderr, msvcrt.get_osfhandle(fd)):
        os.close(fd)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ctypes.CDLL(str(library))
    finally:
        if not kernel.SetStdHandle(stderr, captured):
            raise ctypes.WinError(ctypes.get_last_error())


def write_wav(path: Path, seconds: float, rate: int = 16_000, frequency: float = 0.0) -> Path:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        if frequency:
            data = b"".join(
                struct.pack(
                    "<h",
                    int(20000 * math.sin(2 * math.pi * frequency * i / rate)),
                )
                for i in range(frames)
            )
            target.writeframes(data)
        else:
            target.writeframes(b"\0\0" * frames)
    return path


@pytest.fixture
def silent_wav(tmp_path: Path) -> Path:
    return write_wav(tmp_path / "silence.wav", 1)


@pytest.fixture
def three_second_wav(tmp_path: Path) -> Path:
    return write_wav(tmp_path / "three-seconds.wav", 3)


@pytest.fixture
def stub_media(tmp_path: Path, three_second_wav: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Executable FFmpeg stand-in that emits a valid normalized WAV.

    The sandbox mounts /tmp noexec, so stubs live beside the tests on the
    overlay filesystem; the directory is gitignored and disposable.
    """
    STUB_DIR.mkdir(exist_ok=True)
    suffix = ".py" if os.name == "nt" else ""
    script = STUB_DIR / f"ffmpeg-stub-{abs(hash(str(tmp_path)))}{suffix}"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open(sys.argv[-1], 'wb').write(open({str(three_second_wav)!r}, 'rb').read())\n"
    )
    script.chmod(0o755)
    enable_python_stub_on_windows(monkeypatch)
    return str(script)
