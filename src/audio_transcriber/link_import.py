"""Import a recording from a web link (prototype).

A pasted link is first checked directly: an HTTP request classifies the response
(sign-in or error status, web page, or media), and FFmpeg confirms that media holds
audio and reports its duration. Links that need a sign-in open in an app-controlled
Chrome or Edge window with a dedicated profile; the app watches that window's network
traffic over the Chrome DevTools Protocol for media streams, then tests and downloads
each one itself, outside the browser.

Rules carried over from `media.py`:
- FFmpeg is never run through a shell; arguments are fixed arrays.
- A link is only ever one validated http(s) value after `-i`; header values are
  checked for line breaks so they cannot add headers.
- FFmpeg may only open network protocols here, never local files.
- Downloads go to a private folder under the library.

The DevTools connection is a pair of anonymous pipes inherited by the browser
(`--remote-debugging-pipe`), so no local port is opened.
"""

from __future__ import annotations

import hashlib
import json
import math
import ntpath
import os
import re
import shutil
import subprocess  # noqa: S404 - arguments are a fixed array without shell
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .link_http import (
    HTTP_TIMEOUT_SECONDS,
    BrowserCookie,
    BrowserCredentials,
    authenticated_input,
    http_opener,
    origin,
)
from .link_http import LinkError as LinkError
from .link_http import RequestHeaders as RequestHeaders
from .link_http import validate_link as validate_link
from .media import TARGET_RATE
from .updates import UpdateError, open_url

# Network protocols FFmpeg may open for a link; `file` is deliberately absent so a
# playlist cannot point FFmpeg at local files.
NETWORK_PROTOCOLS = "https,http,tls,tcp,crypto"
RW_TIMEOUT_MICROSECONDS = "30000000"  # Only for a stalled connection, not a slow download.
MAX_STDERR_BYTES = 65_536
LINK_DOWNLOADS = "link-downloads"
IMPORT_FOLDER = re.compile(r"import-[0-9a-f]{32}")
SPACE_RESERVE = 16 * 1024**2
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
MANIFEST_MIME_TYPES = {
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
    "application/dash+xml",
}
SEGMENT_MIME_TYPES = {"video/mp2t", "video/iso.segment", "audio/iso.segment"}
SEGMENT_SUFFIXES = (".ts", ".m4s", ".m4f", ".aac", ".vtt", ".webvtt", ".key")


class DownloadCancelled(LinkError):
    """The user canceled before the download was handed to the library."""


@dataclass(frozen=True)
class ProbeResult:
    duration: float
    title: str = ""
    audio_kbps: int | None = None


@dataclass(frozen=True)
class Candidate:
    """A media request seen in the browser."""

    url: str
    kind: str  # "manifest" or "media"
    headers: RequestHeaders
    page_title: str = ""
    identity: tuple[str, ...] | None = None

    @property
    def key(self) -> tuple[str, ...]:
        return self.identity or recording_key(self.url)


def _header_value(value: str) -> str:
    if "\r" in value or "\n" in value:
        raise LinkError("A captured request header contains a line break.")
    return value


def header_lines(headers: RequestHeaders) -> dict[str, str]:
    lines = {"User-Agent": _header_value(headers.user_agent or DEFAULT_USER_AGENT)}
    if headers.referer:
        lines["Referer"] = _header_value(headers.referer)
    return lines


def ffmpeg_input_args(url: str, headers: RequestHeaders) -> list[str]:
    lines = header_lines(headers)
    args = [
        "-protocol_whitelist",
        NETWORK_PROTOCOLS,
        "-rw_timeout",
        RW_TIMEOUT_MICROSECONDS,
        "-user_agent",
        lines.pop("User-Agent"),
    ]
    if lines:
        args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in lines.items())]
    return [*args, "-i", validate_link(url)]


def build_probe_args(ffmpeg: str, url: str, headers: RequestHeaders) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", *ffmpeg_input_args(url, headers)]


def build_download_args(
    ffmpeg: str, url: str, headers: RequestHeaders, destination: Path, *, reencode: bool
) -> list[str]:
    codec = ["-c:a", "aac", "-b:a", "96k"] if reencode else ["-c:a", "copy"]
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-progress",
        "pipe:1",
        "-v",
        "error",
        "-y",
        *ffmpeg_input_args(url, headers),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        *codec,
        "-f",
        "ipod",
        str(destination),
    ]


_DURATION = re.compile(r"^\s*Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)", re.MULTILINE)
_TITLE = re.compile(r"^\s{2,6}title\s*:\s*(.+)$", re.MULTILINE)
_HTTP_STATUS = re.compile(r"Server returned (\d{3})|HTTP error (\d{3})")


def parse_probe(stderr: str) -> ProbeResult:
    """Read FFmpeg's input report; raise LinkError when it shows no usable audio."""
    status_match = _HTTP_STATUS.search(stderr)
    if status_match:
        raise status_error(int(status_match.group(1) or status_match.group(2)))
    if "Protocol not found" in stderr or "Protocol not on whitelist" in stderr:
        raise LinkError(
            "This FFmpeg cannot open web links. Choose a full FFmpeg build under "
            "Settings → FFmpeg program."
        )
    audio = re.search(r"Stream #\d+:\d+.*: Audio:.*", stderr)
    if audio is None:
        raise LinkError("No audio was found at this link.", needs_browser=True)
    duration = _DURATION.search(stderr)
    if not duration:
        raise LinkError("This stream has no fixed length (it may be live).")
    hours, minutes, seconds = duration.groups()
    total = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    if total <= 0:
        raise LinkError("This stream has no fixed length (it may be live).")
    title = _TITLE.search(stderr)
    bitrate = re.search(r", (\d+) kb/s\b", audio.group())
    return ProbeResult(
        total, title.group(1).strip() if title else "", int(bitrate[1]) if bitrate else None
    )


def status_error(status: int) -> LinkError:
    if status in (401, 403):
        return LinkError(f"The server refused access ({status}).", needs_browser=True)
    if status in (404, 410):
        return LinkError(f"Nothing was found at this link ({status}).", needs_browser=True)
    return LinkError(f"The server returned an error ({status}).", needs_browser=status >= 400)


def classify_response(status: int, content_type: str) -> LinkError | None:
    """Why a direct response cannot be imported, or None if it may be media."""
    if status >= 400:
        return status_error(status)
    mime = content_type.split(";", 1)[0].strip().casefold()
    if mime in ("text/html", "application/xhtml+xml"):
        return LinkError("The link opens a web page, not a recording.", needs_browser=True)
    return None


def check_http(url: str, headers: RequestHeaders) -> None:
    """Request the link once and reject sign-in pages and error statuses."""
    url = validate_link(url)
    fields = header_lines(headers)
    fields.pop("Referer", None)
    request = urllib.request.Request(url, headers=fields)  # noqa: S310 - validated above
    try:
        with http_opener(url, headers).open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            problem = classify_response(response.status, response.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as error:
        problem = status_error(error.code)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise LinkError(f"Could not reach the link: {reason}") from error
    if problem:
        raise problem


def _run(
    args: list[str],
    timeout: float,
    cancelled: threading.Event | None = None,
    *,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    program = Path(args[0]).stem
    try:
        with subprocess.Popen(  # noqa: S603 - fixed array without shell
            args,
            stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        ) as process:
            deadline = time.monotonic() + timeout
            try:
                while True:
                    if cancelled is not None:
                        _check_cancelled(cancelled)
                    remaining = max(0.0, deadline - time.monotonic())
                    try:
                        output, errors = process.communicate(timeout=min(0.15, remaining))
                        return subprocess.CompletedProcess(args, process.returncode, output, errors)
                    except subprocess.TimeoutExpired:
                        if not remaining:
                            raise
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
    except subprocess.TimeoutExpired as error:
        raise LinkError(f"{program} stopped responding.") from error
    except OSError as error:
        raise LinkError(f"Could not run {program}: {error}") from error


def youtube_video(link: str) -> str | None:
    """Pass only a single video ID to the public YouTube resolver."""
    parts = urlsplit(validate_link(link))
    host = parts.hostname or ""
    path = parts.path.strip("/").split("/")
    if host in {"youtu.be", "www.youtu.be"}:
        video = path[0]
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if path == ["watch"]:
            video = parse_qs(parts.query).get("v", [""])[0]
        elif len(path) == 2 and path[0] in {"shorts", "embed", "live"}:
            video = path[1]
        else:
            video = ""
    else:
        return None
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video):
        raise LinkError("Paste a link to a single YouTube video.")
    return f"https://www.youtube.com/watch?v={video}"


YT_RELEASE = "2026.12.12"
YT_SIZE = 23_676_803
YT_SHA256 = "4ecf269cf8d492df9a1e5c8b52658a2b531bb18cb7739045229707fa3d8c76b6"


def _verified_helper(path: Path) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != YT_SIZE:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == YT_SHA256


def _youtube_helper(cancelled: threading.Event) -> Path:
    """Fetch a pinned standalone executable only for YouTube imports."""
    _check_cancelled(cancelled)
    try:
        folder = Path(os.environ["LOCALAPPDATA"]) / "AudioTranscriberTools" / YT_RELEASE
        helper = folder / "yt-dlp.exe"
        if _verified_helper(helper):
            return helper
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / f"{uuid.uuid4().hex}.part"
        url = f"https://github.com/yt-dlp/yt-dlp/releases/download/{YT_RELEASE}/yt-dlp.exe"
        try:
            with open_url(url) as response, partial.open("xb") as output:
                while chunk := response.read(1024**2):
                    _check_cancelled(cancelled)
                    if output.tell() + len(chunk) > YT_SIZE:
                        raise LinkError("Unexpected YouTube helper size.")
                    output.write(chunk)
            if not _verified_helper(partial):
                raise LinkError("YouTube helper verification failed.")
            _check_cancelled(cancelled)
            partial.replace(helper)
            return helper
        finally:
            partial.unlink(missing_ok=True)
    except (OSError, KeyError, UpdateError) as error:
        raise LinkError("Could not prepare the YouTube helper. Check your connection.") from error


def _youtube_args(cancelled: threading.Event) -> list[str]:
    helper = _youtube_helper(cancelled)
    return [
        str(helper),
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-cache-dir",
        "--no-playlist",
        "--js-runtimes",
        "node",
        "--encoding",
        "utf-8",
    ]


def download_youtube(ffmpeg: str, video: str, folder: Path, cancelled: threading.Event) -> Path:
    """Let yt-dlp keep its own request context for the entire transfer."""
    _check_cancelled(cancelled)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _check_space(folder, 0)
        partial = folder / "audio.partial"
        args = [
            *_youtube_args(cancelled),
            "--no-progress",
            "--no-simulate",
            "--match-filter",
            "!is_live",
            "-f",
            "bestaudio[ext=m4a][protocol=https]",
            "--print",
            "after_move:%(.{title,duration})j",
            "-o",
            str(partial.resolve()).replace("%", "%%"),
            "--",
            video,
        ]
        result = _run(args, 4 * 3600, cancelled, capture_output=True)
        _check_cancelled(cancelled)
        if result.returncode or not partial.is_file():
            raise LinkError("YouTube download failed.")
        info = json.loads(result.stdout)
        expected = float(info["duration"])
        saved = saved_duration(ffmpeg, partial, cancelled)
        if (
            not math.isfinite(expected)
            or expected <= 0
            or saved <= 0
            or not is_complete(saved, expected)
        ):
            raise LinkError("YouTube returned an incomplete recording.")
        normalized = int(saved * TARGET_RATE * 2)
        _check_space(folder, partial.stat().st_size + normalized)
        _check_space(Path(tempfile.gettempdir()), normalized)
        destination = folder / (safe_filename(str(info["title"])) + ".m4a")
        partial.replace(destination)
        return destination
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise LinkError("Could not save the YouTube recording.") from exc


def probe_youtube(video: str, cancelled: threading.Event) -> ProbeResult:
    """Read metadata only. The downloader must obtain its own fresh media URL."""
    args = [
        *_youtube_args(cancelled),
        "--skip-download",
        "--print",
        "%(.{title,duration})j",
        "--",
        video,
    ]
    result = _run(args, 90, cancelled, capture_output=True)
    try:
        info = json.loads(result.stdout)
        duration = float(info["duration"])
        if result.returncode or not math.isfinite(duration) or duration <= 0:
            raise ValueError
        return ProbeResult(duration, str(info["title"]))
    except ValueError, TypeError, KeyError:
        raise LinkError("Couldn’t read this YouTube video.") from None


def _run_download(
    args: list[str],
    cancelled: threading.Event,
    progress: Callable[[float], None],
    timeout: float,
) -> tuple[int, str]:
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(  # noqa: S603 - fixed array without shell
            args, stdout=subprocess.PIPE, stderr=errors, creationflags=_NO_WINDOW
        ) as process:
            stream = process.stdout
            if stream is None:
                process.kill()
                raise LinkError("Could not read download progress from FFmpeg.")

            def read_progress() -> None:
                for line in stream:
                    key, _, value = line.partition(b"=")
                    if key == b"out_time_us" and value.strip().isdigit():
                        progress(int(value) / 1_000_000)

            reader = threading.Thread(target=read_progress, daemon=True)
            reader.start()
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if cancelled.wait(0.15):
                        raise DownloadCancelled("Download canceled.")
                    if time.monotonic() >= deadline:
                        raise LinkError("The download timed out. Try again.")
            finally:
                if process.poll() is None:
                    process.kill()
                code = process.wait()
                reader.join()
        errors.seek(max(0, errors.tell() - MAX_STDERR_BYTES))
        return code, errors.read().decode("utf-8", "replace")


if sys.platform == "win32":
    _NO_WINDOW = subprocess.CREATE_NO_WINDOW
else:
    _NO_WINDOW = 0


def probe(
    ffmpeg: str, url: str, headers: RequestHeaders, cancelled: threading.Event | None = None
) -> ProbeResult:
    if cancelled is not None:
        _check_cancelled(cancelled)
    check_http(url, headers)
    with _ffmpeg_input(url, headers) as (input_url, input_headers):
        completed = _run(
            build_probe_args(ffmpeg, input_url, input_headers), timeout=300, cancelled=cancelled
        )
    return parse_probe(completed.stderr[-MAX_STDERR_BYTES:].decode("utf-8", "replace"))


@contextmanager
def _ffmpeg_input(url: str, headers: RequestHeaders) -> Iterator[tuple[str, RequestHeaders]]:
    if headers.credentials is None:
        yield url, headers
        return
    with authenticated_input(
        url, replace(headers, user_agent=headers.user_agent or DEFAULT_USER_AGENT)
    ) as local:
        yield local, RequestHeaders()


def safe_filename(title: str, fallback: str = "Linked recording") -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title)
    name = re.sub(r"\s+", " ", name).strip(" .")[:80].strip(" .")
    if not name or ntpath.isreserved(name):
        return fallback
    return name


def download_audio(
    ffmpeg: str,
    url: str,
    headers: RequestHeaders,
    folder: Path,
    title: str,
    expected: float,
    *,
    audio_kbps: int | None = None,
    library_import: bool = False,
    cancelled: threading.Event | None = None,
    progress: Callable[[float], None] | None = None,
) -> Path:
    """Save the first audio stream as .m4a, copying it when the codec allows.

    The saved file must be about as long as the probe reported; FFmpeg can end some
    streams early without an error, and a partial lecture must not be imported.
    """
    cancelled = cancelled or threading.Event()
    _check_cancelled(cancelled)
    destination = folder / f"{safe_filename(title)}.m4a"
    partial = folder / f"{uuid.uuid4().hex}.part"
    normalized_bytes = int(expected * TARGET_RATE * 2) if library_import else 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with _ffmpeg_input(url, headers) as (input_url, input_headers):
            for reencode in (False, True):
                _check_cancelled(cancelled)
                kbps = 96 if reencode else (audio_kbps or 0)
                estimated = int(expected * kbps * 125)
                _check_space(folder, estimated * (2 if library_import else 1) + normalized_bytes)
                code, detail = _run_download(
                    build_download_args(
                        ffmpeg, input_url, input_headers, partial, reencode=reencode
                    ),
                    cancelled,
                    progress or _ignore_progress,
                    4 * 3600,
                )
                _check_cancelled(cancelled)
                status = _HTTP_STATUS.search(detail)
                if status:
                    raise status_error(int(status.group(1) or status.group(2)))
                if "no space left" in detail.casefold():
                    raise LinkError("The drive ran out of space during the download.")
                if code == 0 and partial.is_file() and (size := partial.stat().st_size):
                    saved = saved_duration(ffmpeg, partial, cancelled)
                    _check_cancelled(cancelled)
                    if not is_complete(saved, expected):
                        raise LinkError(
                            f"The download stopped early ({format_duration(saved)} of "
                            f"{format_duration(expected)}). Try again."
                        )
                    if library_import:
                        _check_space(folder, size + normalized_bytes)
                        _check_space(Path(tempfile.gettempdir()), normalized_bytes)
                    partial.replace(destination)
                    return destination
                partial.unlink(missing_ok=True)
            raise LinkError(
                "FFmpeg could not save this recording. Try opening it in the browser again."
            )
    except OSError as error:
        raise LinkError(
            f"Could not save the recording: {error.strerror or type(error).__name__}"
        ) from error
    finally:
        with suppress(OSError):
            partial.unlink(missing_ok=True)


def _check_cancelled(cancelled: threading.Event) -> None:
    if cancelled.is_set():
        raise DownloadCancelled("Download canceled.")


def _ignore_progress(_seconds: float) -> None:
    pass


def _check_space(folder: Path, required: int) -> None:
    usage = shutil.disk_usage(folder)
    required += SPACE_RESERVE
    if usage.free < required:
        raise LinkError(
            f"Not enough free space on {folder.anchor}. "
            f"Need about {required / 1024**2:.0f} MiB; {usage.free / 1024**2:.0f} MiB available."
        )


def check_import_space(path: Path, data_dir: Path) -> None:
    """Recheck the library copy at the time a pending download is imported."""
    try:
        _check_space(data_dir, path.stat().st_size)
    except OSError as error:
        raise LinkError(f"Could not check the saved download: {error}") from error


def new_link_folder(data_dir: Path) -> Path:
    return data_dir / LINK_DOWNLOADS / f"import-{uuid.uuid4().hex}"


def pending_link_downloads(data_dir: Path, *, sweep: bool = False) -> list[Path]:
    """Find verified downloads and remove incomplete attempts when the library opens."""
    root = data_dir / LINK_DOWNLOADS
    if root.is_symlink() or root.is_junction():
        return []
    ready: list[Path] = []
    for folder in root.iterdir() if root.is_dir() else ():
        if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
            continue
        # The earlier prototype wrote directly to .m4a, so those files cannot
        # be identified as incomplete by name.
        if not IMPORT_FOLDER.fullmatch(folder.name):
            continue
        files = [path for path in folder.glob("*.m4a") if not path.is_symlink() and path.is_file()]
        ready.extend(files)
        if sweep and not files:
            shutil.rmtree(folder, ignore_errors=True)
    return sorted(ready, key=lambda path: (path.name.casefold(), path.parent.name))


def is_link_download(path: Path, data_dir: Path) -> bool:
    root = data_dir / LINK_DOWNLOADS
    try:
        return (
            not root.is_symlink()
            and not root.is_junction()
            and path.resolve().parent.parent == root.resolve()
        )
    except OSError:
        return False


def remove_link_download(path: Path, data_dir: Path) -> None:
    """Remove a downloaded link's private folder once the library holds its copy."""
    if is_link_download(path, data_dir):
        shutil.rmtree(path.resolve().parent, ignore_errors=True)


def saved_duration(ffmpeg: str, path: Path, cancelled: threading.Event | None = None) -> float:
    completed = _run(
        [ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)], timeout=120, cancelled=cancelled
    )
    match = _DURATION.search(completed.stderr[-MAX_STDERR_BYTES:].decode("utf-8", "replace"))
    if not match:
        return 0.0
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def is_complete(saved: float, expected: float) -> bool:
    return saved >= expected * 0.98 - 2.0


def probe_with_fallback(
    ffmpeg: str, url: str, headers: RequestHeaders, cancelled: threading.Event | None = None
) -> tuple[ProbeResult, RequestHeaders]:
    """Try without cookies first, so they are sent only when a stream needs them."""
    plain = headers.without_credentials()
    try:
        return probe(ffmpeg, url, plain, cancelled), plain
    except DownloadCancelled:
        raise
    except LinkError as error:
        if headers.credentials is None or not error.needs_browser:
            raise
    return probe(ffmpeg, url, headers, cancelled), headers


# --- Candidate detection ---------------------------------------------------------


def candidate_kind(url: str, resource_type: str, mime_type: str) -> str | None:
    """Classify a browser request as a playlist, a whole media file, or neither."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None  # blob:, data:, and extension URLs cannot be fetched outside.
    path = parts.path.casefold()
    mime = mime_type.split(";", 1)[0].strip().casefold()
    if path.endswith((".m3u8", ".mpd")) or "/playmanifest/" in path or mime in MANIFEST_MIME_TYPES:
        return "manifest"
    if mime in SEGMENT_MIME_TYPES or path.endswith(SEGMENT_SUFFIXES):
        return None
    # A <video>/<audio> element loading a whole file reports type Media; players that
    # fetch segments with XHR/Fetch report those instead, and are covered above.
    if resource_type == "Media" and mime.startswith(("audio/", "video/")):
        return "media"
    return None


def _kaltura_identity(url: str) -> tuple[str, ...] | None:
    """Kaltura origin, CDN, and delivery flavors can share a partner and entry."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if host != "kaltura.com" and not host.endswith(".kaltura.com"):
        return None
    partner = re.search(r"(?:^|/)p/([0-9]+)(?:/|$)", parts.path, re.I)
    entry = re.search(r"(?:^|/)entry_?id/([0-9]+_[A-Za-z0-9]+)(?:/|$)", parts.path, re.I)
    if partner and entry:
        return ("kaltura", partner[1], entry[1])
    return None


def recording_key(url: str) -> tuple[str, ...]:
    return _kaltura_identity(url) or (url,)


def format_duration(seconds: float) -> str:
    total = round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


# --- Chrome and Edge over the DevTools pipe ---------------------------------------


@dataclass(frozen=True)
class LinkBrowser:
    name: str
    executable: Path
    profile_folder: str


DEFAULT_LINK_BROWSER = "chrome"
LINK_BROWSERS = {
    "chrome": LinkBrowser(
        "Google Chrome", Path("Google/Chrome/Application/chrome.exe"), "browser-profile-chrome"
    ),
    "edge": LinkBrowser(
        "Microsoft Edge", Path("Microsoft/Edge/Application/msedge.exe"), "browser-profile"
    ),
}


def find_browser(browser: LinkBrowser) -> Path | None:
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base:
            candidate = Path(base) / browser.executable
            if candidate.is_file():
                return candidate
    found = shutil.which(browser.executable.name)
    return Path(found) if found else None


@dataclass
class _Request:
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cookies: tuple[BrowserCookie, ...] = field(default=(), repr=False)
    identity: tuple[str, ...] | None = None
    redirected: bool = False
    has_extra: bool = False
    media: tuple[str, str, str] | None = None


class BrowserSession:
    """A Chrome or Edge window on a dedicated profile, reporting media requests.

    Callbacks run on a background reader thread; the caller marshals them to its own.
    """

    def __init__(
        self,
        executable: Path,
        profile: Path,
        start_url: str,
        on_candidate: Callable[[Candidate], None],
        on_closed: Callable[[], None],
    ) -> None:
        self.start_url = validate_link(start_url)
        self.on_candidate = on_candidate
        self.on_closed = on_closed
        self._lock = threading.Lock()
        self._next_id = 0
        self._requests: dict[tuple[str, str], _Request] = {}
        self._titles: dict[str, str] = {}  # targetId -> page title
        self._navigated = False
        self._closing = False
        profile.mkdir(parents=True, exist_ok=True)
        self.process, self._to_browser, self._from_browser = _launch_with_pipe(executable, profile)
        self._reader = threading.Thread(target=self._read, name="browser-cdp", daemon=True)
        self._reader.start()
        self.send("Target.setDiscoverTargets", {"discover": True})
        self.send("Target.setAutoAttach", _AUTO_ATTACH)

    def send(self, method: str, params: dict[str, Any] | None = None, session: str = "") -> None:
        with self._lock:
            self._next_id += 1
            message: dict[str, Any] = {"id": self._next_id, "method": method}
            if params:
                message["params"] = params
            if session:
                message["sessionId"] = session
            try:
                self._to_browser.write(json.dumps(message).encode() + b"\0")
            except OSError:
                pass  # The reader reports the closed window.

    def close(self) -> None:
        self._closing = True
        self.send("Browser.close")
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        try:
            self._to_browser.close()
        except OSError:
            pass

    def page_title(self) -> str:
        titles = [t for t in self._titles.values() if t]
        return titles[-1] if titles else ""

    def _read(self) -> None:
        buffer = b""
        try:
            while True:
                chunk = self._from_browser.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while b"\0" in buffer:
                    raw, buffer = buffer.split(b"\0", 1)
                    try:
                        self._handle(json.loads(raw))
                    except ValueError, KeyError, TypeError:
                        continue
        except OSError:
            pass
        finally:
            self._from_browser.close()
            if not self._closing:
                self.on_closed()

    def _handle(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params") or {}
        session = message.get("sessionId", "")
        if method == "Target.attachedToTarget":
            child = params["sessionId"]
            info = params.get("targetInfo", {})
            if info.get("type") != "browser":
                self.send("Network.enable", {}, child)
                self.send("Target.setAutoAttach", _AUTO_ATTACH, child)
                self.send("Runtime.runIfWaitingForDebugger", {}, child)
            # The browser may also open internal pages (sync or welcome dialogs); load the link
            # in the blank tab the window started with.
            if (
                info.get("type") == "page"
                and info.get("url") == "about:blank"
                and not self._navigated
            ):
                self._navigated = True
                self.send("Page.navigate", {"url": self.start_url}, child)
        elif method in ("Target.targetCreated", "Target.targetInfoChanged"):
            info = params.get("targetInfo", {})
            if info.get("type") == "page" and info.get("url", "").startswith(("http:", "https:")):
                self._titles[info["targetId"]] = info.get("title", "")
        elif method == "Target.targetDestroyed":
            self._titles.pop(params.get("targetId", ""), None)
        elif method == "Network.requestWillBeSent":
            request = self._requests.setdefault((session, params["requestId"]), _Request())
            request.url = params["request"]["url"]
            request.identity = request.identity or _kaltura_identity(request.url)
            if params.get("redirectResponse"):
                # Chromium reuses request IDs across a redirect. ExtraInfo
                # cannot safely be paired with a specific hop by that ID alone.
                request.redirected = True
                request.cookies = ()
                request.headers.clear()
            request.headers.update(_media_headers(params["request"].get("headers", {})))
        elif method == "Network.requestWillBeSentExtraInfo":
            key = (session, params["requestId"])
            request = self._requests.setdefault(key, _Request())
            request.has_extra = True
            if not request.redirected:
                request.cookies = _included_cookies(params.get("associatedCookies", ()))
                request.headers.update(_media_headers(params.get("headers", {})))
            if request.media is not None:
                self._emit_media(self._requests.pop(key))
        elif method == "Network.responseReceived":
            key = (session, params["requestId"])
            request = self._requests.setdefault(key, _Request())
            response = params.get("response", {})
            url = response.get("url") or request.url
            kind = candidate_kind(url, params.get("type", ""), response.get("mimeType", ""))
            if kind and 200 <= int(response.get("status", 0)) < 300:
                request.media = (url, kind, self.page_title())
                if not params.get("hasExtraInfo") or request.has_extra or request.redirected:
                    self._emit_media(self._requests.pop(key))
            else:
                self._requests.pop(key, None)
        elif method in ("Network.loadingFailed", "Network.loadingFinished"):
            completed = self._requests.pop((session, params.get("requestId", "")), None)
            if method == "Network.loadingFinished" and completed is not None:
                self._emit_media(completed)

    def _emit_media(self, request: _Request) -> None:
        if request.media is None:
            return
        url, kind, title = request.media
        credentials = None
        if request.cookies and request.url and not request.redirected:
            if origin(request.url) == origin(url):
                credentials = BrowserCredentials(origin(url), request.cookies)
        self.on_candidate(
            Candidate(
                url, kind, _pick_headers(request.headers, credentials), title, request.identity
            )
        )


_AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}


def _included_cookies(associated: list[dict[str, Any]]) -> tuple[BrowserCookie, ...]:
    cookies = []
    for item in associated:
        if item.get("blockedReasons") != []:
            continue
        data = item.get("cookie", {})
        name, value, path = data.get("name"), data.get("value"), data.get("path")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", name):
            continue
        if not isinstance(value, str) or any(
            ord(c) < 0x21 or ord(c) > 0x7E or c == ";" for c in value
        ):
            continue
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        expires = data.get("expires", -1)
        if isinstance(expires, int | float):
            cookies.append(BrowserCookie(name, value, path, expires))
    return tuple(cookies)


def _media_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k.casefold(): v for k, v in headers.items() if k.casefold() in ("referer", "user-agent")
    }


def _pick_headers(
    headers: dict[str, str], credentials: BrowserCredentials | None = None
) -> RequestHeaders:
    referer = ""
    with suppress(LinkError):
        source = urlsplit(validate_link(headers.get("referer", "")))
        referer = source._replace(query="", fragment="").geturl()
    return RequestHeaders(
        referer=referer,
        user_agent=headers.get("user-agent", ""),
        credentials=credentials,
    )


def _launch_with_pipe(executable: Path, profile: Path) -> tuple[subprocess.Popen[bytes], Any, Any]:
    """Start the browser with two inherited handles for its DevTools pipe on Windows."""
    if sys.platform != "win32":
        raise LinkError("Opening a sign-in window is only supported on Windows.")
    import msvcrt

    browser_reads, app_writes = os.pipe()
    app_reads, browser_writes = os.pipe()
    handles = [msvcrt.get_osfhandle(browser_reads), msvcrt.get_osfhandle(browser_writes)]
    for handle in handles:
        os.set_handle_inheritable(handle, True)
    startup = subprocess.STARTUPINFO()
    startup.lpAttributeList = {"handle_list": handles}
    args = [
        str(executable),
        f"--user-data-dir={profile}",
        "--remote-debugging-pipe",
        f"--remote-debugging-io-pipes={handles[0]},{handles[1]}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "about:blank",
    ]
    try:
        process = subprocess.Popen(args, startupinfo=startup, close_fds=True)  # noqa: S603
    except OSError as error:
        for fd in (browser_reads, app_writes, app_reads, browser_writes):
            os.close(fd)
        raise LinkError(f"Could not start {executable.name}: {error}") from error
    os.close(browser_reads)
    os.close(browser_writes)
    return (
        process,
        os.fdopen(app_writes, "wb", buffering=0),
        os.fdopen(app_reads, "rb", buffering=0),
    )
