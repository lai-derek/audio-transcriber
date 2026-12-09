"""Media decoding boundary.

Ordinary transcription accepts WAV, MP3, M4A, and MP4 here and always receives
normalized mono 16 kHz PCM. A WAV that is already mono 16 kHz PCM is read directly
without an external decoder; every other file, including stereo, 44.1/48 kHz,
24-bit, or floating-point WAV, goes through FFmpeg (bundled with the installer,
selected explicitly, or discovered on PATH). So does a WAV whose header does not
match its audio (cut off, or written as a stream): FFmpeg decodes what is there.

Security rules enforced in this module:
- FFmpeg is never invoked through a shell; arguments are a fixed array.
- User input never becomes command syntax, only one validated positional input.
- Inputs must be regular files within the size limit with a supported extension.
- Decoding output is written to a private temporary directory.
- Temporary data is removed after both success and failure.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # noqa: S404 - arguments are a fixed array without shell
import sys
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SUPPORTED_SUFFIXES = {".wav", ".mp3", ".m4a", ".mp4"}
DEFAULT_MAX_INPUT_BYTES = 2 * 1024 * 1024 * 1024  # two-hour-class sources stay far below this
TARGET_RATE = 16_000
MAX_STDERR_BYTES = 8_192


class MediaError(Exception):
    """Clear, sanitized failure for unsupported, malformed, or truncated media."""


@dataclass(frozen=True)
class NormalizedAudio:
    path: Path
    sample_rate: int
    channels: int
    frames: int
    decoder_identity: str

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate


class MediaDecoder(Protocol):
    identity: str

    def decode(self, source: Path) -> NormalizedAudio: ...


def validate_source(source: Path, max_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> Path:
    if not isinstance(source, Path):
        raise MediaError("input path must be a filesystem path")
    resolved = source.resolve()
    if not resolved.is_file():
        raise MediaError(f"input is not a regular file: {resolved.name}")
    if resolved.suffix.casefold() not in SUPPORTED_SUFFIXES:
        raise MediaError(
            f"unsupported media type '{resolved.suffix or 'none'}'; "
            f"supported: {', '.join(sorted(SUPPORTED_SUFFIXES))}"
        )
    size = resolved.stat().st_size
    if size <= 0:
        raise MediaError("input file is empty")
    if size > max_bytes:
        raise MediaError("input file exceeds the configured maximum size")
    return resolved


def inspect_pcm_wav(path: Path) -> tuple[int, int, int]:
    """Return (sample_rate, channels, frames) for a PCM WAV file."""
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getcomptype() != "NONE":
                raise MediaError("compressed WAV is unsupported")
            if not _holds_declared_audio(handle):
                raise MediaError("truncated WAV file: its header declares more audio than it holds")
            return handle.getframerate(), handle.getnchannels(), handle.getnframes()
    except (wave.Error, EOFError, RuntimeError) as error:
        raise MediaError(f"malformed WAV file: {error}") from error


def _holds_declared_audio(handle: wave.Wave_read) -> bool:
    """Whether the last declared frame can be read, so every earlier one can too."""
    frames = handle.getnframes()
    if frames == 0:
        return True
    try:
        handle.setpos(frames - 1)
        last = handle.readframes(1)
    except RuntimeError:  # The frame lies beyond the RIFF chunk.
        return False
    return len(last) == handle.getnchannels() * handle.getsampwidth()


DIRECT_SAMPLE_WIDTHS = (1, 2, 4)  # Bytes per sample the chunk reader converts itself.


def wav_needs_conversion(path: Path) -> bool:
    """False only for a complete, uncompressed mono 16 kHz WAV the app can read directly.

    A declared size of zero is a placeholder that FFmpeg reads to the end of the file.
    """
    try:
        with wave.open(str(path), "rb") as handle:
            return not (
                handle.getcomptype() == "NONE"
                and handle.getnchannels() == 1
                and handle.getframerate() == TARGET_RATE
                and handle.getsampwidth() in DIRECT_SAMPLE_WIDTHS
                and handle.getnframes() > 0
                and _holds_declared_audio(handle)
            )
    except wave.Error, EOFError, RuntimeError:
        # Floating-point, extensible, or compressed WAVs the wave module cannot read;
        # FFmpeg decodes them or reports a clear error.
        return True


class PcmWavDecoder:
    """Direct decoder for validated mono 16 kHz PCM WAV."""

    identity = "pcm-wav-direct-v1"

    def decode(self, source: Path) -> NormalizedAudio:
        rate, channels, frames = inspect_pcm_wav(validate_source(source))
        if channels != 1 or rate != TARGET_RATE:
            raise MediaError(
                f"WAV must already be mono {TARGET_RATE} Hz PCM; use --ffmpeg for other audio"
            )
        return NormalizedAudio(source.resolve(), rate, channels, frames, self.identity)


def resolve_ffmpeg(configured: str | None = None) -> str | None:
    """Prefer an explicit executable; otherwise discover this machine's FFmpeg.

    Invalid explicit paths are preserved so decoding reports an error rather
    than silently substituting a different executable.
    """
    if configured:
        expanded = str(Path(configured).expanduser())
        return shutil.which(expanded) or expanded
    if getattr(sys, "frozen", False):
        bundled = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "ffmpeg/ffmpeg.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which("ffmpeg")


def build_ffmpeg_args(ffmpeg_path: str, source: Path, destination: Path) -> list[str]:
    """Fixed argument array; the only caller-supplied value is one validated path."""
    return [
        ffmpeg_path,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(source),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(TARGET_RATE),
        "-acodec",
        "pcm_s16le",
        "-f",
        "wav",
        str(destination),
    ]


VIDEO_SUFFIXES = {".mp4"}


def build_audio_copy_args(ffmpeg_path: str, source: Path, destination: Path) -> list[str]:
    """Copy, without re-encoding, the audio stream the decoder reads (FFmpeg's default
    choice, as in build_ffmpeg_args) into an MP4 audio file; video is dropped."""
    return [
        ffmpeg_path,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-i",
        str(source),
        "-vn",
        "-sn",
        "-dn",
        "-c:a",
        "copy",
        "-f",
        "mp4",
        str(destination),
    ]


def copy_audio_track(ffmpeg_path: str, source: Path, destination: Path) -> None:
    """Write `source`'s audio, unchanged, to `destination` (.m4a); MediaError on failure."""
    resolved = validate_source(source)
    try:
        completed = subprocess.run(  # noqa: S603 - fixed array, no shell
            build_audio_copy_args(ffmpeg_path, resolved, destination),
            capture_output=True,
            timeout=3600,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        destination.unlink(missing_ok=True)
        raise MediaError(f"could not copy the audio: {error}") from error
    stderr = completed.stderr[:MAX_STDERR_BYTES].decode("utf-8", "replace").strip()
    if completed.returncode != 0 or not destination.is_file() or not destination.stat().st_size:
        destination.unlink(missing_ok=True)
        raise MediaError(f"could not copy the audio ({completed.returncode}): {stderr}")


class FFmpegDecoder:
    """Adapter around the bundled, user-selected, or locally discovered FFmpeg binary."""

    identity = "ffmpeg-adapter-v1"

    def __init__(
        self, ffmpeg_path: str | os.PathLike[str], max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES
    ):
        self.ffmpeg_path = os.fspath(ffmpeg_path)
        self.max_input_bytes = max_input_bytes

    def decode(self, source: Path) -> NormalizedAudio:
        resolved = validate_source(source, self.max_input_bytes)
        if not shutil.which(self.ffmpeg_path) and not Path(self.ffmpeg_path).is_file():
            raise MediaError("configured FFmpeg binary was not found")
        work = Path(tempfile.mkdtemp(prefix="audio-transcriber-decode-"))
        destination = work / "normalized.wav"
        try:
            completed = subprocess.run(  # noqa: S603 - fixed array, no shell
                build_ffmpeg_args(self.ffmpeg_path, resolved, destination),
                capture_output=True,
                timeout=3600,
                check=False,
                shell=False,
            )
            stderr = completed.stderr[:MAX_STDERR_BYTES].decode("utf-8", "replace").strip()
            if completed.returncode != 0 or not destination.is_file():
                raise MediaError(f"media decoding failed ({completed.returncode}): {stderr}")
            rate, channels, frames = inspect_pcm_wav(destination)
            if rate != TARGET_RATE or channels != 1:
                raise MediaError("decoder produced non-normalized output")
            if frames <= 0:
                destination.unlink()
                raise MediaError("the file holds no audio")
            return NormalizedAudio(destination, rate, channels, frames, self.identity)
        except subprocess.TimeoutExpired as error:
            raise MediaError("media decoding timed out") from error
        finally:
            # On success ownership of `destination` transfers to the caller's pipeline,
            # which keeps it inside its own session workspace; here we only clean up
            # when the decode failed before returning.
            if not destination.exists():
                shutil.rmtree(work, ignore_errors=True)


def adopt_normalized(audio: NormalizedAudio) -> None:
    """Remove the private staging directory of a consumed normalized result."""
    shutil.rmtree(audio.path.parent, ignore_errors=True)
