import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from audio_transcriber import link_http as network
from audio_transcriber import link_import as li

KALTURA = (
    "https://cdnapisec.kaltura.com/p/1/sp/100/playManifest/entryId/1_x/protocol/https/"
    "format/applehttp/flavorIds/1_a/ks/token/a.m3u8?uiConfId=2&referrer=aHR0cHM6"
)

HLS_REPORT = """Input #0, hls, from 'https://cdn.example/master.m3u8':
  Duration: 00:15:26.02, start: 0.000000, bitrate: 0 kb/s
  Program 0
  Stream #0:0[0x100]: Video: h264 (High), yuv420p, 1280x720, 30 fps
  Stream #0:1[0x101](und): Audio: aac (LC) ([15][0][0][0] / 0x000F), 44100 Hz, stereo
At least one output file must be specified
"""


@pytest.mark.parametrize(
    "link",
    ["https://example.edu/a.m3u8", " http://example.edu/x.mp3 ", KALTURA],
)
def test_validate_link_accepts_http_links(link: str) -> None:
    assert li.validate_link(link) == link.strip()


@pytest.mark.parametrize(
    "link",
    [
        "",
        "file:///C:/Windows/win.ini",
        "C:\\lecture.mp4",
        "-i https://example.edu/a.mp4",
        "https://example.edu/a b.mp4",
        "https://example.edu/a\r\nb",
        "https:///nohost",
        "https://user:password@example.edu/recording.m4a",
        "https://example.edu:invalid/a.m4a",
        "concat:https://a|https://b",
    ],
)
def test_validate_link_rejects_other_input(link: str) -> None:
    with pytest.raises(li.LinkError):
        li.validate_link(link)


def test_probe_args_keep_link_as_one_value_and_block_local_files() -> None:
    headers = li.RequestHeaders(
        referer="https://kaf.example.edu/",
        credentials=network.BrowserCredentials(
            network.origin(KALTURA), (network.BrowserCookie("test", "fixture"),)
        ),
    )
    args = li.build_probe_args("ffmpeg", KALTURA, headers)
    assert args[-4:] == [
        "-headers",
        "Referer: https://kaf.example.edu/\r\n",
        "-i",
        KALTURA,
    ]
    whitelist = args[args.index("-protocol_whitelist") + 1].split(",")
    assert "file" not in whitelist
    assert args.index("-protocol_whitelist") < args.index("-i")
    assert all("test=fixture" not in arg for arg in args)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://media.example.edu/lectures/clip.m4a", "test=fixture"),
        ("https://media.example.edu/lectures", "test=fixture"),
        ("https://media.example.edu/lectures-new/clip.m4a", ""),
        ("https://media.example.edu/lectures/../private", ""),
        ("https://media.example.edu:8443/lectures/clip.m4a", ""),
        ("http://media.example.edu/lectures/clip.m4a", ""),
        ("https://static.example.edu/lectures/clip.m4a", ""),
    ],
)
def test_browser_credentials_are_scoped_to_origin_and_path(url: str, expected: str) -> None:
    credentials = network.BrowserCredentials(
        ("https", "media.example.edu", 443),
        (network.BrowserCookie("test", "fixture", "/lectures"),),
    )
    assert credentials.cookie_header(url) == expected


def test_redirect_dispatch_omits_browser_credentials_on_other_origins() -> None:
    start = "https://media.example.edu/lectures/clip.m4a"
    headers = li.RequestHeaders(
        credentials=network.BrowserCredentials(
            network.origin(start), (network.BrowserCookie("test", "fixture"),)
        )
    )
    opener = network.http_opener(start, headers)
    scoped = next(
        handler for handler in opener.handlers if isinstance(handler, network._ScopedHeaders)
    )
    redirect = next(
        handler for handler in opener.handlers if isinstance(handler, network._WebRedirect)
    )
    request = scoped.https_request(urllib.request.Request(start))
    assert request.get_header("Cookie") == "test=fixture"
    redirected = redirect.redirect_request(
        request, None, 302, "Found", {}, "https://static.example.edu/clip.m4a"
    )
    assert redirected is not None
    assert scoped.https_request(redirected).get_header("Cookie") is None


def test_header_values_cannot_add_headers() -> None:
    with pytest.raises(li.LinkError):
        li.build_probe_args("ffmpeg", KALTURA, li.RequestHeaders(referer="https://a/\r\nX-Evil: 1"))


def test_download_args_copy_first_audio_then_reencode(tmp_path: Path) -> None:
    out = tmp_path / "Lecture.m4a"
    copy = li.build_download_args("ffmpeg", KALTURA, li.RequestHeaders(), out, reencode=False)
    again = li.build_download_args("ffmpeg", KALTURA, li.RequestHeaders(), out, reencode=True)
    assert copy[-1] == again[-1] == str(out)
    assert copy[copy.index("-map") + 1] == "0:a:0"
    assert copy[copy.index("-c:a") + 1] == "copy"
    assert again[again.index("-c:a") + 1] == "aac"


def test_parse_probe_reads_duration() -> None:
    assert li.parse_probe(HLS_REPORT).duration == pytest.approx(926.02)


@pytest.mark.parametrize(
    ("stderr", "needs_browser", "text"),
    [
        ("[https @ 0] HTTP error 403 Forbidden\nServer returned 403 Forbidden", True, "403"),
        ("Error opening input: Server returned 404 Not Found", True, "404"),
        ("Input #0, mp3\n  Stream #0:0: Video: mjpeg\n", True, "No audio"),
        ("[in#0] Error opening input: Protocol not found", False, "cannot open web links"),
        (HLS_REPORT.replace("00:15:26.02", "N/A"), False, "fixed length"),
    ],
)
def test_parse_probe_failures(stderr: str, needs_browser: bool, text: str) -> None:
    with pytest.raises(li.LinkError, match=text) as caught:
        li.parse_probe(stderr)
    assert caught.value.needs_browser is needs_browser


@pytest.mark.parametrize(
    ("status", "content_type", "needs_browser"),
    [
        (200, "text/html; charset=utf-8", True),
        (200, "application/xhtml+xml", True),
        (401, "", True),
        (403, "text/plain", True),
        (404, "", True),
        (500, "", True),
    ],
)
def test_classify_response_problems(status: int, content_type: str, needs_browser: bool) -> None:
    problem = li.classify_response(status, content_type)
    assert problem is not None and problem.needs_browser is needs_browser


@pytest.mark.parametrize(
    "content_type", ["audio/mpeg", "video/mp4", "application/vnd.apple.mpegurl", ""]
)
def test_classify_response_lets_media_through(content_type: str) -> None:
    assert li.classify_response(200, content_type) is None


@pytest.mark.parametrize(
    ("url", "resource_type", "mime", "kind"),
    [
        (KALTURA, "XHR", "application/vnd.apple.mpegurl", "manifest"),
        ("https://cdn.example/p/1/playManifest/entryId/x/a", "Fetch", "", "manifest"),
        ("https://cdn.example/index.m3u8?sig=1", "XHR", "text/plain", "manifest"),
        ("https://cdn.example/stream.mpd", "Fetch", "", "manifest"),
        ("https://cdn.example/lecture.mp4", "Media", "video/mp4", "media"),
        ("https://cdn.example/lecture.mp3", "Media", "audio/mpeg", "media"),
        ("https://cdn.example/seg-12.ts", "XHR", "video/mp2t", None),
        ("https://cdn.example/seg-12.m4s", "Fetch", "video/mp4", None),
        ("https://cdn.example/chunk.mp4", "XHR", "video/mp4", None),
        ("https://cdn.example/page", "Document", "text/html", None),
        ("blob:https://kaf.example/1234", "Media", "video/mp4", None),
    ],
)
def test_candidate_kind(url: str, resource_type: str, mime: str, kind: str | None) -> None:
    assert li.candidate_kind(url, resource_type, mime) == kind


def test_variants_of_one_recording_are_grouped() -> None:
    refreshed = KALTURA.replace("/1_a/ks/token/", "/1_b/ks/fresh/")
    cdn = "https://cfvod.kaltura.com/hls/p/1/sp/100/serveFlavor/entryId/1_x/index.m3u8"
    assert li.recording_key(KALTURA) == li.recording_key(refreshed) == li.recording_key(cdn)
    assert li.recording_key(cdn.replace("/p/1/", "/p/2/")) != li.recording_key(KALTURA)
    assert li.recording_key(KALTURA) != li.recording_key(KALTURA.replace("/1_x/", "/1_y/"))
    assert li.recording_key("https://example.edu/a.mp4") != li.recording_key(
        "https://example.edu/b.mp4"
    )


@pytest.mark.parametrize(
    ("saved", "expected", "complete"),
    [(926.0, 926.0, True), (925.0, 926.0, True), (6.0, 600.0, False), (580.0, 600.0, False)],
)
def test_short_downloads_are_rejected(saved: float, expected: float, complete: bool) -> None:
    assert li.is_complete(saved, expected) is complete


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("18 Wednesday, December 2: Wrapup", "18 Wednesday, December 2 Wrapup"),
        ('a<b>c"d/e\\f|g?h*', "a b c d e f g h"),
        ("...", "Linked recording"),
        ("CON", "Linked recording"),
        ("x" * 200, "x" * 80),
    ],
)
def test_safe_filename(title: str, name: str) -> None:
    assert li.safe_filename(title) == name


def test_format_duration() -> None:
    assert li.format_duration(926.02) == "15:26"
    assert li.format_duration(3725) == "1:02:05"


@pytest.mark.parametrize("extra_first", [True, False])
def test_browser_session_reports_media_with_request_headers(extra_first: bool) -> None:
    """Feed DevTools events straight into the handler, without starting a browser."""
    found: list[li.Candidate] = []
    session = li.BrowserSession.__new__(li.BrowserSession)
    session.on_candidate = found.append
    session._requests = {}
    session._titles = {"t1": "Week 9 lecture"}
    session._navigated = True
    events = [
        {
            "method": "Network.requestWillBeSent",
            "sessionId": "s",
            "params": {
                "requestId": "r1",
                "type": "XHR",
                "request": {
                    "url": KALTURA,
                    "headers": {"Referer": "https://kaf.example/?token=fixture"},
                },
            },
        },
        {
            "method": "Network.requestWillBeSentExtraInfo",
            "sessionId": "s",
            "params": {
                "requestId": "r1",
                "headers": {"user-agent": "Edg", "cookie": "k=v"},
                "associatedCookies": [
                    {"blockedReasons": [], "cookie": {"name": "k", "value": "v", "path": "/p/1"}},
                    {
                        "blockedReasons": ["SecureOnly"],
                        "cookie": {"name": "blocked", "value": "v", "path": "/"},
                    },
                ],
            },
        },
        {
            "method": "Network.responseReceived",
            "sessionId": "s",
            "params": {
                "requestId": "r1",
                "type": "XHR",
                "hasExtraInfo": True,
                "response": {
                    "url": KALTURA,
                    "status": 200,
                    "mimeType": "application/vnd.apple.mpegurl",
                },
            },
        },
        {
            "method": "Network.responseReceived",
            "sessionId": "s",
            "params": {
                "requestId": "r2",
                "type": "XHR",
                "response": {"url": "https://cdn/seg1.ts", "status": 200, "mimeType": "video/mp2t"},
            },
        },
    ]
    if not extra_first:
        events[1], events[2] = events[2], events[1]
    for event in events:
        session._handle(event)
    assert found == [
        li.Candidate(
            KALTURA,
            "manifest",
            li.RequestHeaders(
                referer="https://kaf.example/",
                user_agent="Edg",
                credentials=network.BrowserCredentials(
                    network.origin(KALTURA), (network.BrowserCookie("k", "v", "/p/1"),)
                ),
            ),
            "Week 9 lecture",
            li.recording_key(KALTURA),
        )
    ]
    assert session._requests == {}


def test_redirected_kaltura_stream_keeps_recording_identity() -> None:
    found = []
    session = li.BrowserSession.__new__(li.BrowserSession)
    session.on_candidate = found.append
    session._requests = {}
    session._titles = {}
    cdn = "https://media.example.edu/lecture.m3u8"
    events = [
        ("Network.requestWillBeSent", {"request": {"url": KALTURA}}),
        (
            "Network.requestWillBeSent",
            {"request": {"url": cdn}, "redirectResponse": {"status": 302}},
        ),
        (
            "Network.responseReceived",
            {
                "type": "XHR",
                "response": {
                    "url": cdn,
                    "status": 200,
                    "mimeType": "application/vnd.apple.mpegurl",
                },
            },
        ),
    ]
    for method, params in events:
        session._handle({"method": method, "params": {"requestId": "1", **params}})
    assert len(found) == 1
    assert found[0].url == cdn and found[0].key == li.recording_key(KALTURA)


def test_link_browsers_discover_their_own_executables(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "programs"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "programs-x86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PATH", "")
    chrome = li.LINK_BROWSERS["chrome"]
    edge = li.LINK_BROWSERS["edge"]
    installed = tmp_path / "programs" / chrome.executable
    installed.parent.mkdir(parents=True)
    installed.touch()
    assert li.find_browser(chrome) == installed
    assert li.find_browser(edge) is None
    assert chrome.profile_folder != edge.profile_folder
    assert edge.profile_folder == "browser-profile"  # Reuse the existing Edge sign-ins.


def test_link_download_cleanup_only_touches_its_own_folder(tmp_path: Path) -> None:
    folder = tmp_path / "link-downloads" / "abc"
    folder.mkdir(parents=True)
    download = folder / "Lecture.m4a"
    download.write_bytes(b"x")
    elsewhere = tmp_path / "Lecture.m4a"
    elsewhere.write_bytes(b"x")
    li.remove_link_download(elsewhere, tmp_path)
    assert elsewhere.exists()
    li.remove_link_download(download, tmp_path)
    assert not folder.exists()


def test_sweep_preserves_verified_downloads(tmp_path: Path) -> None:
    abandoned = li.new_link_folder(tmp_path)
    abandoned.mkdir(parents=True)
    (abandoned / "download.part").write_bytes(b"unfinished")
    ready = li.new_link_folder(tmp_path) / "Lecture.m4a"
    ready.parent.mkdir()
    ready.write_bytes(b"complete")
    legacy = ready.parent.parent / "older-unknown"
    legacy.mkdir()
    (legacy / "old.m4a").write_bytes(b"untouched")
    assert li.pending_link_downloads(tmp_path, sweep=True) == [ready]
    assert ready.is_file() and legacy.is_dir()
    assert not abandoned.exists()


def test_running_download_emits_progress_and_can_be_killed() -> None:
    cancelled = threading.Event()
    seen = []

    def report(seconds: float) -> None:
        seen.append(seconds)
        cancelled.set()

    commands = [
        sys.executable,
        "-c",
        "import time; print('out_time_us=1500000', flush=True); time.sleep(30)",
    ]
    with pytest.raises(li.DownloadCancelled):
        li._run_download(commands, cancelled, report, timeout=5)
    assert seen == [1.5]


def test_download_preserves_old_file_if_verification_fails(tmp_path: Path, monkeypatch) -> None:
    destination = tmp_path / "Lecture.m4a"
    destination.write_bytes(b"previous good copy")

    def write_partial(args, *_):
        Path(args[-1]).write_bytes(b"short")
        return 0, ""

    monkeypatch.setattr(li, "_run_download", write_partial)
    monkeypatch.setattr(li, "saved_duration", lambda *_: 1)
    with pytest.raises(li.LinkError, match="stopped early"):
        li.download_audio("ffmpeg", KALTURA, li.RequestHeaders(), tmp_path, "Lecture", 30)
    assert destination.read_bytes() == b"previous good copy"
    assert list(tmp_path.iterdir()) == [destination]


def test_low_space_blocks_download_before_ffmpeg_runs(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(li.shutil, "disk_usage", lambda _: SimpleNamespace(free=1024))
    with pytest.raises(li.LinkError, match="Not enough free space"):
        li.download_audio("ffmpeg", KALTURA, li.RequestHeaders(), tmp_path, "Lecture", 30)


@pytest.mark.parametrize(
    "link",
    [
        "https://www.youtube.com/watch?v=nCDOa63Jd6M&list=other",
        "https://youtu.be/nCDOa63Jd6M?t=90",
        "https://m.youtube.com/shorts/nCDOa63Jd6M",
    ],
)
def test_single_youtube_video(link):
    assert li.youtube_video(link) == "https://www.youtube.com/watch?v=nCDOa63Jd6M"


def test_youtube_only_handles_single_videos():
    assert li.youtube_video("https://youtube.com.example.org/watch?v=nCDOa63Jd6M") is None
    assert li.youtube_video(KALTURA) is None
    with pytest.raises(li.LinkError):
        li.youtube_video("https://www.youtube.com/playlist?list=abc")


def test_youtube_retry_uses_metadata_without_reusing_a_media_url(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    monkeypatch.setattr(li, "_youtube_helper", lambda _: tmp_path / "yt-dlp.exe")
    video = "https://www.youtube.com/watch?v=nCDOa63Jd6M"

    def run(args, *a, **kw):
        assert "--skip-download" in args and args[-1] == video
        return CompletedProcess(args, 0, b'{"title":"Lecture","duration":590}')

    monkeypatch.setattr(li, "_run", run)
    assert li.probe_youtube(video, threading.Event()) == li.ProbeResult(590, "Lecture")


def test_youtube_rejects_partial_audio(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    monkeypatch.setattr(li, "_youtube_helper", lambda _: tmp_path / "yt-dlp.exe")

    def run(args, *a, **kw):
        Path(args[args.index("-o") + 1]).write_bytes(b"partial")
        return CompletedProcess(args, 0, b'{"title":"Lecture","duration":590}')

    monkeypatch.setattr(li, "_run", run)
    monkeypatch.setattr(li, "saved_duration", lambda *a: 12)
    folder = li.new_link_folder(tmp_path)
    with pytest.raises(li.LinkError, match="incomplete"):
        li.download_youtube("ffmpeg", "https://youtu.be/nCDOa63Jd6M", folder, threading.Event())
    assert not li.pending_link_downloads(tmp_path)


def test_youtube_helper_verifies_download_and_cache(monkeypatch, tmp_path):
    import hashlib
    import io

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(li, "YT_SIZE", 4)
    monkeypatch.setattr(li, "YT_SHA256", hashlib.sha256(b"good").hexdigest())
    monkeypatch.setattr(li, "open_url", lambda url: io.BytesIO(b"good"))
    helper = li._youtube_helper(threading.Event())
    monkeypatch.setattr(li, "open_url", lambda url: io.BytesIO(b"fake"))
    assert li._youtube_helper(threading.Event()) == helper
    helper.write_bytes(b"fake")
    with pytest.raises(li.LinkError, match="verification"):
        li._youtube_helper(threading.Event())
    assert not list(helper.parent.glob("*.part"))
