"""HTTP requests for link import, including a local input for cookie-gated media."""

from __future__ import annotations

import http.server
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

HTTP_TIMEOUT_SECONDS = 30
MAX_LINK_LENGTH = 8192
MAX_MANIFEST_BYTES = 8 * 1024**2
URI_ATTRIBUTE = re.compile(r'(?<=[,:])URI="([^"]+)"')


class LinkError(Exception):
    """A link import failed with a reason suitable for display."""

    def __init__(self, message: str, *, needs_browser: bool = False) -> None:
        super().__init__(message)
        self.needs_browser = needs_browser


def validate_link(text: str) -> str:
    link = text.strip()
    if not link:
        raise LinkError("Paste a link first.")
    if len(link) > MAX_LINK_LENGTH:
        raise LinkError("The link is too long.")
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in link) or "\\" in link:
        raise LinkError("The link contains spaces, control characters, or backslashes.")
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError as error:
        raise LinkError("The link is malformed.") from error
    if parts.scheme not in ("http", "https") or not parts.hostname or port == 0:
        raise LinkError("Only valid http:// and https:// links can be imported.")
    if parts.username is not None or parts.password is not None:
        raise LinkError("Use a link without a username or password.")
    return parts._replace(fragment="").geturl()


type Origin = tuple[str, str, int]


def origin(url: str) -> Origin:
    parts = urlsplit(validate_link(url))
    return (
        parts.scheme,
        parts.hostname or "",
        parts.port or (443 if parts.scheme == "https" else 80),
    )


@dataclass(frozen=True)
class BrowserCookie:
    name: str
    value: str = field(repr=False)
    path: str = "/"
    expires: float = -1

    def applies_to(self, path: str, now: float) -> bool:
        return (self.expires < 0 or self.expires > now) and (
            path == self.path or path.startswith(self.path.rstrip("/") + "/")
        )


@dataclass(frozen=True)
class BrowserCredentials:
    origin: Origin
    cookies: tuple[BrowserCookie, ...] = field(repr=False)

    def cookie_header(self, url: str) -> str:
        if origin(url) != self.origin:
            return ""
        path = urlsplit(url).path or "/"
        decoded_path = unquote(path)
        if "\\" in decoded_path or any(part in (".", "..") for part in decoded_path.split("/")):
            return ""
        now = time.time()
        return "; ".join(f"{c.name}={c.value}" for c in self.cookies if c.applies_to(path, now))


@dataclass(frozen=True)
class RequestHeaders:
    """Request context captured from one recording or supplied by the CLI."""

    referer: str = ""
    user_agent: str = ""
    credentials: BrowserCredentials | None = field(default=None, repr=False)

    def without_credentials(self) -> RequestHeaders:
        return replace(self, credentials=None)


class _ScopedHeaders(urllib.request.BaseHandler):
    """Apply captured headers anew for every request, including redirect hops."""

    handler_order = 450

    def __init__(self, url: str, headers: RequestHeaders) -> None:
        self.origin = origin(url)
        self.headers = headers

    def http_request(self, request: urllib.request.Request) -> urllib.request.Request:
        url = validate_link(request.full_url)
        if origin(url) == self.origin and self.headers.referer:
            request.add_unredirected_header("Referer", self.headers.referer)
        if self.headers.credentials:
            cookie = self.headers.credentials.cookie_header(url)
            if cookie:
                request.add_unredirected_header("Cookie", cookie)
        return request

    https_request = http_request


class _WebRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        return super().redirect_request(req, fp, code, msg, headers, validate_link(newurl))


def http_opener(url: str, headers: RequestHeaders) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_ScopedHeaders(url, headers), _WebRedirect())


@contextmanager
def authenticated_input(url: str, headers: RequestHeaders) -> Iterator[str]:
    """Stream authorized media to FFmpeg without giving its process any browser cookies."""
    upstream = http_opener(url, headers)
    token = uuid.uuid4().hex
    resources: dict[str, str] = {}
    routes: dict[str, str] = {}
    lock = threading.Lock()

    def local_url(remote: str) -> str:
        remote = validate_link(remote)
        with lock:
            route = routes.get(remote)
            if route is None:
                suffix = PurePosixPath(urlsplit(remote).path).suffix
                if not re.fullmatch(r"\.[A-Za-z0-9]{1,8}", suffix):
                    suffix = ""
                route = f"/{token}/{uuid.uuid4().hex}{suffix}"
                routes[remote] = route
                resources[route] = remote
        return f"http://127.0.0.1:{server.server_port}{route}"

    class MediaHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler method
            with lock:
                remote = resources.get(self.path)
            if remote is None:
                self.send_error(404)
                return
            fields = {"User-Agent": headers.user_agent} if headers.user_agent else {}
            if byte_range := self.headers.get("Range"):
                fields["Range"] = byte_range
            request = urllib.request.Request(remote, headers=fields)  # noqa: S310 - validated media URL
            responding = False
            try:
                with upstream.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                    mime = response.headers.get_content_type()
                    if mime == "application/dash+xml" or urlsplit(response.geturl()).path.endswith(
                        ".mpd"
                    ):
                        self.send_error(415, "Cookie-protected DASH is unsupported")
                        return
                    start = response.read(16)
                    if start.removeprefix(b"\xef\xbb\xbf").startswith(b"#EXTM3U"):
                        data = start + response.read(MAX_MANIFEST_BYTES + 1)
                        if len(data) > MAX_MANIFEST_BYTES:
                            raise LinkError("The media playlist is too large.")
                        text = data.decode("utf-8-sig")
                        location = validate_link(response.geturl())

                        def resource(value: str) -> str:
                            return local_url(urljoin(location, value))

                        lines = []
                        for raw in text.splitlines():
                            if raw.startswith("#"):
                                raw = URI_ATTRIBUTE.sub(lambda m: f'URI="{resource(m[1])}"', raw)
                            elif raw.strip():
                                raw = resource(raw.strip())
                            lines.append(raw)
                        payload = ("\n".join(lines) + "\n").encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(payload)))
                        responding = True
                        self.end_headers()
                        self.wfile.write(payload)
                    else:
                        self.send_response(response.status)
                        for key in (
                            "Content-Type",
                            "Accept-Ranges",
                            "Content-Range",
                            "Content-Length",
                        ):
                            if value := response.headers.get(key):
                                self.send_header(key, value)
                        responding = True
                        self.end_headers()
                        self.wfile.write(start)
                        shutil.copyfileobj(response, self.wfile, length=128 * 1024)
            except urllib.error.HTTPError as error:
                error.close()
                self.send_error(error.code)
            except BrokenPipeError, ConnectionResetError:
                pass  # FFmpeg finished probing or canceled.
            except OSError, LinkError, ValueError:
                if not responding:
                    self.send_error(502, "Could not read the recording stream")

    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
    except OSError as error:
        raise LinkError("Could not open the browser recording for FFmpeg.") from error
    with server:
        entry = local_url(url)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1})
        worker.start()
        try:
            yield entry
        finally:
            server.shutdown()
            worker.join()
