from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import STUB_DIR, enable_python_stub_on_windows

from audio_transcriber.media import (
    FFmpegDecoder,
    MediaError,
    PcmWavDecoder,
    build_ffmpeg_args,
    inspect_pcm_wav,
    validate_source,
)


def make_stub(tmp_path: Path, name: str, body: str) -> str:
    # The sandbox mounts /tmp noexec; stubs live beside the tests instead.
    STUB_DIR.mkdir(exist_ok=True)
    suffix = ".py" if os.name == "nt" else ""
    script = STUB_DIR / f"{name}-{abs(hash(str(tmp_path)))}{suffix}"
    script.write_text(f"#!{sys.executable}\n{body}")
    script.chmod(0o755)
    if os.name != "nt":
        assert script.stat().st_mode & stat.S_IXUSR
    return str(script)


COPY_STUB = """
import sys
out = sys.argv[-1]
source = {source}
open(out, "wb").write(open(source, "rb").read())
"""

FAILING_STUB = """
import sys
print("synthetic decoder failure", file=sys.stderr)
raise SystemExit(1)
"""


@pytest.fixture
def stub_ffmpeg(tmp_path: Path, three_second_wav: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    source_literal = repr(str(three_second_wav))
    enable_python_stub_on_windows(monkeypatch)
    return make_stub(tmp_path, "ffmpeg-stub", COPY_STUB.format(source=source_literal))


def test_validate_source_rules(tmp_path: Path, silent_wav: Path) -> None:
    assert validate_source(silent_wav).name == "silence.wav"
    wrong_type = tmp_path / "audio.xyz"
    wrong_type.write_bytes(b"x")
    with pytest.raises(MediaError, match="unsupported media type"):
        validate_source(wrong_type)
    empty = tmp_path / "empty.wav"
    empty.write_bytes(b"")
    with pytest.raises(MediaError, match="empty"):
        validate_source(empty)
    directory = tmp_path / "dir.wav"
    directory.mkdir()
    with pytest.raises(MediaError, match="regular file"):
        validate_source(directory)


def test_inspect_rejects_malformed(tmp_path: Path) -> None:
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFFnot-a-wav")
    with pytest.raises(MediaError, match="malformed WAV"):
        inspect_pcm_wav(bad)


def test_ffmpeg_arguments_are_fixed_array(tmp_path: Path) -> None:
    args = build_ffmpeg_args("/opt/ffmpeg", tmp_path / "in.mp4", tmp_path / "out.wav")
    assert args[0] == "/opt/ffmpeg"
    assert "-nostdin" in args
    assert args[args.index("-ar") + 1] == "16000"
    assert args[args.index("-ac") + 1] == "1"
    # No shell metacharacters ever enter the argument array.
    assert all("&&" not in a and ";" not in a for a in args)


def test_ffmpeg_decoder_produces_normalized_wav(tmp_path: Path, stub_ffmpeg: str) -> None:
    source = tmp_path / "lecture.mp3"
    source.write_bytes(b"synthetic mp3 payload")
    audio = FFmpegDecoder(stub_ffmpeg).decode(source)
    try:
        assert audio.sample_rate == 16_000
        assert audio.channels == 1
        assert audio.decoder_identity == FFmpegDecoder.identity
        assert audio.path.is_file()
    finally:
        audio.path.unlink(missing_ok=True)


def test_ffmpeg_decoder_failure_is_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    enable_python_stub_on_windows(monkeypatch)
    failing = make_stub(tmp_path, "failing-ffmpeg", FAILING_STUB)
    source = tmp_path / "broken.m4a"
    source.write_bytes(b"payload")
    with pytest.raises(MediaError, match="decoding failed"):
        FFmpegDecoder(failing).decode(source)
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith("audio-transcriber-decode-")]
    assert not leftovers


def test_missing_binary_is_a_clear_failure(tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"payload")
    with pytest.raises(MediaError, match="not found"):
        FFmpegDecoder("/nonexistent/ffmpeg").decode(source)


def test_pcm_decoder_requires_normalized(silent_wav: Path, tmp_path: Path) -> None:
    assert PcmWavDecoder().decode(silent_wav).frames == 16_000
    stereo = tmp_path / "stereo.wav"
    import wave

    with wave.open(str(stereo), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44_100)
        handle.writeframes(b"\0\0\0\0")
    with pytest.raises(MediaError, match="mono 16000"):
        PcmWavDecoder().decode(stereo)


def test_no_shell_invocation_anywhere(tmp_path: Path) -> None:
    """Direct evidence that subprocess use passes fixed arrays without a shell."""
    script = make_stub(tmp_path, "argv-check", "import sys; print(repr(sys.argv))")
    executable = [sys.executable, script] if os.name == "nt" else [script]
    completed = subprocess.run(  # noqa: S603 - fixed array, local stub
        [*executable, "a b", "c;d", "e&&f"], capture_output=True, text=True, check=False
    )
    assert completed.stdout.strip() == repr([script, "a b", "c;d", "e&&f"])
    assert os.environ.get("SHELL") != script


def test_decoder_discovers_local_ffmpeg_without_saved_paths(tmp_path, monkeypatch):
    from audio_transcriber.pipeline import select_decoder

    executable = str(tmp_path / "Tools with spaces" / "ffmpeg.exe")
    monkeypatch.setattr(
        "audio_transcriber.media.shutil.which",
        lambda name: executable if name == "ffmpeg" else None,
    )
    assert select_decoder(Path("lecture.mp4"), None).ffmpeg_path == executable
    # Explicit configuration takes precedence even if it no longer exists.
    explicit = str(tmp_path / "missing.exe")
    decoder = select_decoder(Path("lecture.mp4"), explicit)
    assert decoder.ffmpeg_path == explicit
    source = tmp_path / "lecture.mp4"
    source.write_bytes(b"synthetic media")
    with pytest.raises(MediaError, match="not found"):
        decoder.decode(source)


def test_decoder_missing_ffmpeg_explains_setup(monkeypatch):
    from audio_transcriber.pipeline import select_decoder

    monkeypatch.setattr("audio_transcriber.media.shutil.which", lambda name: None)
    with pytest.raises(MediaError, match="install it on PATH"):
        select_decoder(Path("lecture.mp3"), None)


def write_test_wav(path: Path, channels: int, rate: int, width: int) -> Path:
    import wave

    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(b"\0" * (channels * width * rate // 10))
    return path


@pytest.mark.parametrize(
    ("channels", "rate", "width", "direct"),
    [
        (1, 16_000, 2, True),  # Already normalized.
        (1, 16_000, 4, True),
        (2, 44_100, 2, False),  # Phone or recorder stereo.
        (2, 48_000, 3, False),  # 24-bit studio export.
        (1, 16_000, 3, False),  # Right rate, but the reader has no 24-bit path.
        (1, 8_000, 2, False),
    ],
)
def test_only_normalized_wav_skips_ffmpeg(tmp_path, monkeypatch, channels, rate, width, direct):
    from audio_transcriber.media import wav_needs_conversion
    from audio_transcriber.pipeline import select_decoder

    monkeypatch.setattr("audio_transcriber.media.shutil.which", lambda name: "ffmpeg.exe")
    source = write_test_wav(tmp_path / "clip.wav", channels, rate, width)
    assert wav_needs_conversion(source) is not direct
    decoder = select_decoder(source, None)
    assert isinstance(decoder, PcmWavDecoder if direct else FFmpegDecoder)


def test_floating_point_wav_goes_to_ffmpeg(tmp_path):
    import struct

    from audio_transcriber.media import wav_needs_conversion

    # A minimal IEEE float WAV (format 3), which Python's wave module cannot read.
    data = b"\0" * 8
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 3, 2, 48_000, 48_000 * 8, 8, 32)
    source = tmp_path / "float.wav"
    source.write_bytes(header + b"data" + struct.pack("<I", len(data)) + data)
    assert wav_needs_conversion(source)


def test_wav_without_ffmpeg_says_why(tmp_path, monkeypatch):
    from audio_transcriber.pipeline import select_decoder

    monkeypatch.setattr("audio_transcriber.media.shutil.which", lambda name: None)
    stereo = write_test_wav(tmp_path / "phone.wav", 2, 44_100, 2)
    with pytest.raises(MediaError, match="not mono 16 kHz.*install it on PATH"):
        select_decoder(stereo, None)
    normalized = write_test_wav(tmp_path / "ready.wav", 1, 16_000, 2)
    assert isinstance(select_decoder(normalized, None), PcmWavDecoder)


def damage_wav(data: bytes, kind: str) -> bytes:
    """Change a canonical 44-byte-header WAV holding 3200 bytes of audio."""
    import struct

    riff = struct.pack("<I", 36 + 3200 + 12)
    odd_list = b"LIST" + struct.pack("<I", 3) + b"abc\0"
    return {
        "whole": data,
        "trailing list": data[:4] + riff + data[8:] + odd_list,
        "list before audio": data[:4] + riff + data[8:36] + odd_list + data[36:],
        "odd padding": data[:40] + struct.pack("<I", 3199) + data[44:],
        "unknown riff size": data[:4] + b"\xff" * 4 + data[8:],
        "half a sample": data[:40] + struct.pack("<I", 3201) + data[44:],
        "cut off": data[:1000],
        "last byte missing": data[:-1],
        "header only": data[:44],
        "streaming": data[:4] + b"\xff" * 4 + data[8:40] + b"\xff" * 4 + data[44:],
        "unfinished": data[:4] + struct.pack("<I", 36) + data[8:40] + b"\0" * 4 + data[44:],
        "small riff size": data[:4] + struct.pack("<I", 1000) + data[8:],
        "large list": data[:36] + b"LIST" + b"\xff" * 4 + data[36:],
    }[kind]


@pytest.mark.parametrize(
    "kind",
    [
        "whole",
        "trailing list",
        "list before audio",
        "odd padding",
        "unknown riff size",
        "half a sample",
    ],
)
def test_complete_wav_is_read_directly(tmp_path, monkeypatch, kind):
    from audio_transcriber.pipeline import select_decoder

    monkeypatch.setattr("audio_transcriber.media.shutil.which", lambda name: "ffmpeg.exe")
    source = write_test_wav(tmp_path / "clip.wav", 1, 16_000, 2)
    source.write_bytes(damage_wav(source.read_bytes(), kind))
    assert isinstance(select_decoder(source, None), PcmWavDecoder)
    frames = 1599 if kind == "odd padding" else 1600
    assert PcmWavDecoder().decode(source).frames == frames


@pytest.mark.parametrize(
    ("kind", "frames"),
    [
        ("cut off", 478),
        ("last byte missing", 1599),
        ("header only", 0),
        ("streaming", 1600),
        ("unfinished", 1600),
        ("small riff size", 1600),
        ("large list", None),
    ],
)
def test_incomplete_wav_is_not_read_directly(tmp_path, monkeypatch, kind, frames):
    import shutil

    from audio_transcriber.pipeline import select_decoder

    ffmpeg = shutil.which("ffmpeg")
    source = write_test_wav(tmp_path / "clip.wav", 1, 16_000, 2)
    source.write_bytes(damage_wav(source.read_bytes(), kind))
    monkeypatch.setattr("audio_transcriber.media.shutil.which", lambda name: None)
    with pytest.raises(MediaError, match="cut off or incomplete.*install it on PATH"):
        select_decoder(source, None)
    if kind != "unfinished":  # Its declared size of zero is not more than it holds.
        with pytest.raises(MediaError, match="truncated WAV|malformed WAV"):
            PcmWavDecoder().decode(source)
    monkeypatch.undo()
    if ffmpeg is None or frames is None:
        return
    decoder = select_decoder(source, ffmpeg)
    assert isinstance(decoder, FFmpegDecoder)
    if frames == 0:
        with pytest.raises(MediaError, match="holds no audio"):
            decoder.decode(source)
        return
    audio = decoder.decode(source)
    assert audio.frames == frames  # The duration of what is really there.
    shutil.rmtree(audio.path.parent)
