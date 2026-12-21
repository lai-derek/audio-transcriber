"""Focused UI tests for Import from link fallback guidance, progress, and errors."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from audio_transcriber import desktop_link_import as dli  # noqa: E402
from audio_transcriber.link_import import (  # noqa: E402
    LINK_BROWSERS,
    Candidate,
    LinkError,
    ProbeResult,
    RequestHeaders,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("browser_key", ["chrome", "edge"])
def test_direct_failure_prompt_explains_reason_names_browser_and_guides_playback(
    app, tmp_path, monkeypatch, browser_key
):
    browser = LINK_BROWSERS[browser_key]
    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    dialog = dli.LinkImportDialog(
        None,
        "https://example.edu/lecture",
        "ffmpeg",
        tmp_path,
        browser_choice=lambda: browser,
    )
    prompts: list[tuple[str, str]] = []

    def decline(prompt):
        prompts.append((prompt.windowTitle(), prompt.informativeText()))
        assert "couldn't import audio directly" in prompt.text()
        assert "403" in prompt.detailedText()
        assert prompt.defaultButton().text() == f"Open {browser.name}"
        prompt.button(QMessageBox.StandardButton.Cancel).click()

    monkeypatch.setattr(dli.QMessageBox, "exec", decline)
    dialog._direct_failed(LinkError("The server refused access (403).", needs_browser=True))

    assert len(prompts) == 1
    title, prompt = prompts[0]
    assert title == "Import from link"
    assert browser.name in prompt
    assert "Sign in if asked" in prompt
    assert "Play" in prompt
    assert "browser profile remembers your sign-in" in prompt

    assert not dialog.browser_button.isHidden()
    assert dialog.browser_button.text() == f"Open {browser.name}"
    assert not dialog.retry_button.isHidden()
    assert not dialog.guidance.isHidden()
    assert browser.name in dialog.guidance.text()
    dialog.reject()


def test_browser_fallback_keeps_next_step_visible_through_playback_and_selection(
    app, tmp_path, monkeypatch
):
    browser = LINK_BROWSERS["chrome"]
    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    monkeypatch.setattr(dli, "find_browser", lambda _choice: Path("C:/fake/chrome.exe"))

    closed_sessions: list[bool] = []

    class FakeSession:
        def __init__(self, executable, profile, start_url, on_candidate, on_closed) -> None:
            self.executable = executable
            self.profile = profile
            self.start_url = start_url
            self.on_candidate = on_candidate
            self.on_closed = on_closed

        def close(self) -> None:
            closed_sessions.append(True)

    monkeypatch.setattr(dli, "BrowserSession", FakeSession)
    monkeypatch.setattr(dli.QMessageBox, "exec", lambda prompt: prompt.defaultButton().click())

    dialog = dli.LinkImportDialog(
        None,
        "https://example.edu/lecture",
        "ffmpeg",
        tmp_path,
        browser_choice=lambda: browser,
    )
    dialog._direct_failed(
        LinkError("The link opens a web page, not a recording.", needs_browser=True)
    )

    assert dialog.browser is not None
    assert browser.name in dialog.status.text()
    assert "Play" in dialog.status.text()
    assert not dialog.guidance.isHidden()
    assert "Keep the browser open" in dialog.status.text()
    assert "Click Refresh" in dialog.guidance.text()
    assert not dialog.list.isHidden()

    # After a recording is found, the next-step guidance stays visible alongside the list.
    dialog._usable(
        Candidate("https://cdn.example/lecture.m3u8", "manifest", RequestHeaders()),
        ProbeResult(1200.0, "Week 1 Lecture"),
    )
    assert dialog.list.count() == 1
    assert not dialog.import_button.isHidden()
    assert dialog.import_button.isEnabled()
    assert dialog.import_button.text() == "Download and import"
    assert not dialog.guidance.isHidden()
    assert "Click Refresh" in dialog.guidance.text()

    dialog._browser_closed()
    assert dialog.guidance.isHidden()
    assert "closed" in dialog.status.text()
    assert dialog.import_button.isEnabled()
    dialog.reject()
    assert closed_sessions == [True]


def test_timeout_offers_browser_and_direct_retry(app, tmp_path, monkeypatch):
    started: list[str] = []

    def fake_start(self):
        started.append(self.link)
        self.retry_button.hide()
        self.status.setText("Checking the link…")

    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", fake_start)
    dialog = dli.LinkImportDialog(None, "https://example.edu/lecture.mp4", "ffmpeg", tmp_path)
    started.clear()
    monkeypatch.setattr(
        dli.QMessageBox,
        "exec",
        lambda prompt: prompt.reject(),
    )
    dialog._direct_failed(LinkError("Could not reach the link: timed out", needs_browser=False))

    assert "timed out" in dialog.status.text()
    assert not dialog.browser_button.isHidden()
    assert not dialog.retry_button.isHidden()

    dialog.retry_button.click()
    assert started == ["https://example.edu/lecture.mp4"]
    assert dialog.retry_button.isHidden()
    assert dialog.status.text() == "Checking the link…"
    dialog.reject()


def test_missing_browser_and_early_close_name_selected_browser(app, tmp_path, monkeypatch):
    edge = LINK_BROWSERS["edge"]
    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    monkeypatch.setattr(dli, "find_browser", lambda _choice: None)

    dialog = dli.LinkImportDialog(
        None,
        "https://example.edu/lecture",
        "ffmpeg",
        tmp_path,
        browser_choice=lambda: edge,
    )
    dialog._open_browser()
    assert edge.name in dialog.status.text()
    assert dialog.browser_button.text() == f"Open {edge.name}"
    assert not dialog.browser_button.isHidden()

    # Early browser close before any recording is found explains what happened.
    dialog._browser_closed()
    assert edge.name in dialog.status.text()
    assert edge.name in dialog.guidance.text()
    assert not dialog.browser_button.isHidden()
    dialog.reject()


def test_identical_stream_can_be_replayed_after_failed_probe(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    dialog = dli.LinkImportDialog(None, "https://example.edu/lecture", "ffmpeg", tmp_path)
    dialog.browser = SimpleNamespace(close=lambda: None)
    stream = Candidate("https://example.edu/audio", "media", RequestHeaders())
    checks = []
    monkeypatch.setattr(
        dli.threading,
        "Thread",
        lambda **kw: SimpleNamespace(start=lambda: checks.append(kw["target"])),
    )
    dialog._candidate(stream)
    dialog._candidate(stream)
    assert len(checks) == 1
    dialog._probed(stream, None, "timeout")
    dialog._candidate(stream)
    assert len(checks) == 2
    dialog._probed(stream, ProbeResult(45.0, "Lecture"))
    dialog._candidate(stream)
    assert len(checks) == 2
    assert dialog.import_button.isEnabled()
    assert dialog.import_button.text() == "Download and import"
    dialog.reject()


def test_direct_import_progress_retry_on_error_and_cancellation(app, tmp_path, monkeypatch):
    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    edge = LINK_BROWSERS["edge"]
    dialog = dli.LinkImportDialog(
        None,
        "https://example.edu/lecture",
        "ffmpeg",
        tmp_path,
        browser_choice=lambda: edge,
    )
    entry = dialog._usable(
        Candidate("https://cdn.example/lecture.mp4", "media", RequestHeaders()),
        ProbeResult(100.0, "Lecture 1"),
    )

    # Progress update switches progress bar to percentage mode.
    dialog.downloading = entry
    dialog._download_progress(50.0, 100.0)
    assert dialog.progress.maximum() == 100
    assert dialog.progress.value() == 50
    assert "50%" in dialog.progress.text()

    # Cancellation while downloading disables Cancel and updates status.
    dialog.reject()
    assert dialog.cancelled.is_set()
    assert "Canceling download" in dialog.status.text()
    assert not dialog.cancel_button.isEnabled()

    # A browser-sourced download keeps the selected stream for retry.
    dialog.browser_mode = True
    dialog.cancelled.clear()
    dialog.cancel_button.setEnabled(True)
    dialog._downloaded(
        entry, None, LinkError("The server refused access (403).", needs_browser=True)
    )
    assert "Retry available" in entry.item.text()
    assert dialog.import_button.text() == "Retry download"
    assert edge.name in dialog.status.text()
    assert not dialog.browser_button.isHidden()

    # Successful completion emits imported path and accepts.
    imported_paths: list[Path] = []
    dialog.imported.connect(imported_paths.append)
    saved_file = tmp_path / "link-downloads" / "import-1" / "Lecture 1.m4a"
    saved_file.parent.mkdir(parents=True)
    saved_file.write_bytes(b"m4a")
    dialog.downloading = entry
    dialog._downloaded(entry, saved_file, None)
    assert imported_paths == [saved_file]
    assert dialog.result() == dli.QDialog.DialogCode.Accepted


def test_refresh_rechecks_replayed_stream_and_ignores_old_probe(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    dialog = dli.LinkImportDialog(None, "https://example.edu", "ffmpeg", tmp_path)
    assert dialog.refresh_button.isHidden()
    browser = SimpleNamespace(close=lambda: None)
    dialog.browser = browser
    jobs = []
    monkeypatch.setattr(
        dli.threading,
        "Thread",
        lambda **kw: SimpleNamespace(start=lambda: jobs.append(kw["target"])),
    )
    monkeypatch.setattr(dialog, "_later", lambda callback: callback())
    monkeypatch.setattr(
        dli, "probe_with_fallback", lambda *args: (ProbeResult(551, "Lecture"), RequestHeaders())
    )
    ad = Candidate("https://example.edu/ad", "media", RequestHeaders())
    stream = Candidate("https://example.edu/video", "media", RequestHeaders())
    dialog._usable(ad, ProbeResult(15, "Ad"))
    assert "Click Refresh" in dialog.guidance.text()
    dialog._candidate(stream)
    dialog._candidate(ad)
    dialog.refresh_button.click()
    assert dialog.browser is browser and dialog.hint_timer.isActive()
    assert dialog.list.count() == 0 and not dialog.import_button.isEnabled()
    assert not dialog.to_probe
    dialog._candidate(stream)
    assert len(jobs) == 2
    jobs[0]()
    assert dialog.probing and not dialog.found
    jobs[1]()
    assert dialog.list.count() == 1 and dialog._selected().title == "Lecture"
    dialog._browser_closed()
    assert dialog.refresh_button.isHidden()
    dialog.reject()


def test_direct_download_failure_offers_browser(app, tmp_path, monkeypatch):
    monkeypatch.setattr(dli.LinkImportDialog, "_start_direct", lambda self: None)
    monkeypatch.setattr(dli.QMessageBox, "exec", lambda prompt: prompt.reject())
    dialog = dli.LinkImportDialog(None, "https://example.edu/lecture.mp4", "ffmpeg", tmp_path)
    entry = dialog._usable(Candidate(dialog.link, "media", RequestHeaders()), ProbeResult(590))
    dialog.downloading = entry
    dialog._downloaded(entry, None, LinkError("Expired"))
    assert not dialog.found and dialog.list.count() == 0
    assert not dialog.retry_button.isHidden()
    assert not dialog.browser_button.isHidden()
    dialog.reject()


def test_youtube_failure_opens_browser_and_refresh_resolves_again(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    video = "https://www.youtube.com/watch?v=jxstE6A_CYQ"
    attempts = []

    def fail(*args):
        raise LinkError("YouTube download failed.")

    def resolve(url, cancelled):
        attempts.append(url)
        return ProbeResult(550, "Lecture")

    monkeypatch.setattr(dli, "download_youtube", fail)
    monkeypatch.setattr(dli, "probe_youtube", resolve)
    monkeypatch.setattr(dli, "find_browser", lambda choice: tmp_path / "browser.exe")
    monkeypatch.setattr(dli, "BrowserSession", lambda *a, **kw: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(dli.QMessageBox, "exec", lambda prompt: prompt.defaultButton().click())
    monkeypatch.setattr(dli, "probe_with_fallback", lambda *a: (ProbeResult(550), RequestHeaders()))
    monkeypatch.setattr(dli.threading, "Thread", lambda **kw: SimpleNamespace(start=kw["target"]))
    monkeypatch.setattr(dli.LinkImportDialog, "_later", lambda self, callback: callback())
    dialog = dli.LinkImportDialog(None, video, "ffmpeg", tmp_path)
    assert dialog.browser is not None and dialog.list.count() == 1
    dialog._probed(
        Candidate("https://example.org/cue", "media", RequestHeaders()), ProbeResult(0.5)
    )
    assert dialog.list.count() == 1 and dialog._selected().candidate.url == video
    dialog.refresh_button.click()
    assert attempts == [video, video] and dialog.list.count() == 1
    dialog.reject()
