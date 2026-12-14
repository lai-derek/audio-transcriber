"""Desktop flow for importing a recording from a link."""

from __future__ import annotations

import shutil
import threading
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .link_import import (
    DEFAULT_LINK_BROWSER,
    LINK_BROWSERS,
    BrowserSession,
    Candidate,
    LinkBrowser,
    LinkError,
    ProbeResult,
    RequestHeaders,
    download_audio,
    find_browser,
    format_duration,
    new_link_folder,
    probe_with_fallback,
)

NOTHING_FOUND_SECONDS = 15


@dataclass
class Recording:
    candidate: Candidate
    result: ProbeResult
    item: QListWidgetItem
    error: str = ""

    @property
    def title(self) -> str:
        return (
            self.result.title or self.candidate.page_title or _title_from_link(self.candidate.url)
        )

    def show(self) -> None:
        label = f"{self.title} · {format_duration(self.result.duration)}"
        self.item.setText(f"{label} · Retry available" if self.error else label)


class LinkImportDialog(QDialog):
    imported = Signal(Path)
    invoke = Signal(object)

    def __init__(
        self,
        parent: QWidget | None,
        link: str,
        ffmpeg: str,
        data_dir: Path,
        browser_choice: Callable[[], LinkBrowser] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import from link")
        self.resize(580, 340)
        self.link = link
        self.ffmpeg = ffmpeg
        self.data_dir = data_dir
        self.browser_choice = browser_choice or (lambda: LINK_BROWSERS[DEFAULT_LINK_BROWSER])
        self.browser: BrowserSession | None = None
        self.seen: dict[tuple[str, RequestHeaders], tuple[str, ...]] = {}
        self.to_probe: deque[Candidate] = deque()
        self.probing = False
        self.found: dict[tuple[str, ...], Recording] = {}
        self.downloading: Recording | None = None
        self.cancelled = threading.Event()
        self.finished_flow = False
        self.invoke.connect(self._call, Qt.ConnectionType.QueuedConnection)

        layout = QVBoxLayout(self)
        self.status = QLabel("Checking the link…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.guidance = QLabel()
        self.guidance.setTextFormat(Qt.TextFormat.PlainText)
        self.guidance.setWordWrap(True)
        self.guidance.hide()
        layout.addWidget(self.guidance)
        self.list = QListWidget()
        self.list.setAccessibleName("Recordings found")
        self.list.hide()
        self.list.currentRowChanged.connect(self._buttons)
        layout.addWidget(self.list)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Download progress")
        self.progress.hide()
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.browser_button = QPushButton(f"Open {self._browser_name()}")
        self.browser_button.hide()
        self.browser_button.clicked.connect(self._open_browser)
        buttons.addWidget(self.browser_button)
        self.retry_button = QPushButton("Check link again")
        self.retry_button.hide()
        self.retry_button.clicked.connect(self._start_direct)
        buttons.addWidget(self.retry_button)
        self.import_button = QPushButton("Download and import")
        self.import_button.hide()
        self.import_button.clicked.connect(self.confirm)
        buttons.addWidget(self.import_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.hint_timer = QTimer(self, singleShot=True, interval=NOTHING_FOUND_SECONDS * 1000)
        self.hint_timer.timeout.connect(self._nothing_found)
        self._start_direct()

    @Slot(object)
    def _call(self, function: Callable[[], None]) -> None:
        if not self.finished_flow:
            function()

    def _later(self, function: Callable[[], None]) -> None:
        if not self.finished_flow:
            with suppress(RuntimeError):  # The parent window can close concurrently.
                self.invoke.emit(function)

    def _browser_name(self) -> str:
        return self.browser_choice().name

    def _sync_browser_button(self) -> None:
        self.browser_button.setText(f"Open {self._browser_name()}")

    def _start_direct(self) -> None:
        self.retry_button.hide()
        self.browser_button.hide()
        self.guidance.hide()
        self.status.setText("Checking the link…")

        def check() -> None:
            candidate = Candidate(self.link, "media", RequestHeaders())
            try:
                result, headers = probe_with_fallback(
                    self.ffmpeg, self.link, candidate.headers, self.cancelled
                )
            except LinkError as error:
                self._later(partial(self._direct_failed, error))
                return
            candidate = Candidate(self.link, "media", headers)
            self._later(lambda: self._download(self._usable(candidate, result)))

        threading.Thread(target=check, daemon=True).start()

    def _direct_failed(self, error: LinkError) -> None:
        if not error.needs_browser:
            self.guidance.hide()
            self.status.setText(str(error))
            self.retry_button.show()
            return
        browser = self.browser_choice()
        self._sync_browser_button()
        self.status.setText(str(error))
        prompt = QMessageBox(self)
        prompt.setWindowTitle("Import from link")
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        prompt.setText("We couldn't import audio directly from this link.")
        prompt.setInformativeText(
            f"Open the page in {browser.name}. Sign in if asked, then press Play on the "
            "recording you want to transcribe. Leave the browser window open until the "
            "download finishes.\n\nThe app's browser profile remembers your sign-in."
        )
        prompt.setDetailedText(str(error))
        open_button = prompt.addButton(f"Open {browser.name}", QMessageBox.ButtonRole.AcceptRole)
        prompt.addButton(QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(open_button)
        prompt.exec()
        if prompt.clickedButton() is open_button:
            self._open_browser()
        else:
            self.browser_button.show()
            self.retry_button.show()
            self.guidance.setText(
                f"Click Open {browser.name} to sign in and press Play on the recording you want "
                "to transcribe, or Check link again to retry direct import."
            )
            self.guidance.show()

    def _open_browser(self) -> None:
        choice = self.browser_choice()
        self.guidance.hide()
        self.browser_button.setText(f"Open {choice.name}")
        executable = find_browser(choice)
        if executable is None:
            self.status.setText(
                f"{choice.name} was not found. Install it or choose another browser under "
                f"Settings → Browser for link imports, then try Open {choice.name} again."
            )
            self.browser_button.show()
            return
        try:
            self.browser = BrowserSession(
                executable,
                self.data_dir / choice.profile_folder,
                self.link,
                on_candidate=lambda candidate: self._later(partial(self._candidate, candidate)),
                on_closed=lambda: self._later(self._browser_closed),
            )
        except (LinkError, OSError) as error:
            self.status.setText(f"Could not open {choice.name}: {error}")
            self.browser_button.show()
            return
        self.seen.clear()
        self.retry_button.hide()
        self.browser_button.hide()
        self.hint_timer.start()
        self.status.setText(
            f"{choice.name} is open. Sign in if asked, then press Play on the recording you want "
            "to transcribe."
        )
        self._show_playback_guidance()
        self.list.show()

    def _show_playback_guidance(self) -> None:
        self.guidance.setText(
            f"Leave the {self._browser_name()} window open until the download finishes.\n"
            "When the recording appears below, select it and click Download and import."
        )
        self.guidance.show()

    def _candidate(self, candidate: Candidate) -> None:
        key = candidate.url, candidate.headers
        if self.browser is None or key in self.seen:
            return
        self.seen[key] = candidate.key
        self.to_probe.append(candidate)
        self._next_candidate()

    def _next_candidate(self) -> None:
        if self.probing or not self.to_probe:
            return
        self.probing = True
        if not self.found and self.browser is not None:
            self.status.setText("Checking the recording stream…")
        candidate = self.to_probe.popleft()

        def check() -> None:
            try:
                result, headers = probe_with_fallback(
                    self.ffmpeg, candidate.url, candidate.headers, self.cancelled
                )
            except LinkError as error:
                self._later(partial(self._probed, candidate, None, str(error)))
                return
            self._later(partial(self._probed, replace(candidate, headers=headers), result))

        threading.Thread(target=check, daemon=True).start()

    def _probed(self, candidate: Candidate, result: ProbeResult | None, error: str = "") -> None:
        self.probing = False
        if result is not None:
            self._usable(candidate, result)
        else:
            self.seen.pop((candidate.url, candidate.headers), None)
            if not self.found and not self.to_probe:
                self.status.setText(
                    f"Could not read the recording stream. {error} Press Play on the recording "
                    "again to retry."
                )
        self._next_candidate()

    def _usable(self, candidate: Candidate, result: ProbeResult) -> Recording:
        key = candidate.key
        entry = self.found.get(key)
        if entry is None:
            entry = Recording(candidate, result, QListWidgetItem())
            self.found[key] = entry
            self.list.addItem(entry.item)
        elif result.duration >= entry.result.duration - 2:
            # Variants can round differently. Keep a longer capture if offered.
            entry.candidate, entry.result, entry.error = candidate, result, ""
        entry.show()
        self.list.show()
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)
        self.hint_timer.stop()
        if self.downloading is None:
            if self.browser is not None:
                count = len(self.found)
                if not entry.error:
                    self._show_playback_guidance()
                self.status.setText(
                    "Recording ready below." if count == 1 else f"{count} recordings found below."
                )
            else:
                self.status.setText("Select the recording below and click Download and import.")
        self._buttons()
        return entry

    def _nothing_found(self) -> None:
        if not self.found:
            browser_name = self._browser_name()
            self.status.setText(
                f"No readable recording streams yet. Press Play on the recording in "
                f"{browser_name}. If it keeps playing without appearing here, try the player's "
                "download option."
            )

    def _browser_closed(self) -> None:
        browser, self.browser = self.browser, None
        if browser is not None:
            browser.close()
        self.hint_timer.stop()
        browser_name = self._browser_name()
        self.guidance.hide()
        self._sync_browser_button()
        self.browser_button.show()
        self._buttons()
        if self.downloading is None and not self.found:
            self.status.setText(
                f"{browser_name} closed before a recording was found. "
                f"Click Open {browser_name} to try again."
            )
            self.guidance.setText(
                f"Click Open {browser_name}, sign in if asked, and press Play on the recording "
                "you want to transcribe."
            )
            self.guidance.show()
        elif self.downloading is None and self.found:
            self.status.setText(
                f"{browser_name} closed. Select a recording below and click Download and import, "
                f"or click Open {browser_name} to refresh sign-in."
            )

    def _selected(self) -> Recording | None:
        selected = self.list.currentItem()
        return next((entry for entry in self.found.values() if entry.item is selected), None)

    def _buttons(self, *_: object) -> None:
        selected = self._selected()
        available = self.downloading is None
        self.import_button.setVisible(bool(self.found))
        self.import_button.setEnabled(selected is not None and available)
        self.import_button.setText(
            "Retry download" if selected and selected.error else "Download and import"
        )
        self.browser_button.setEnabled(available)

    def confirm(self) -> None:
        entry = self._selected()
        if entry is not None and self.downloading is None:
            self._download(entry)

    def _download(self, entry: Recording) -> None:
        self.downloading = entry
        candidate, result, title = entry.candidate, entry.result, entry.title
        self.status.setText(f"Downloading “{title}”…")
        if self.browser is not None:
            self.guidance.setText(
                f"Leave the {self._browser_name()} window open until the download finishes."
            )
            self.guidance.show()
        self.progress.setRange(0, 0)
        self.progress.setFormat("Starting download…")
        self.progress.show()
        self._buttons()
        folder = new_link_folder(self.data_dir)

        def report(seconds: float) -> None:
            self._later(partial(self._download_progress, seconds, result.duration))

        def work() -> None:
            try:
                path = download_audio(
                    self.ffmpeg,
                    candidate.url,
                    candidate.headers,
                    folder,
                    title,
                    result.duration,
                    audio_kbps=result.audio_kbps,
                    library_import=True,
                    cancelled=self.cancelled,
                    progress=report,
                )
            except LinkError as error:
                shutil.rmtree(folder, ignore_errors=True)
                self._later(partial(self._downloaded, entry, None, error))
                return
            self._later(partial(self._downloaded, entry, path, None))

        threading.Thread(target=work, daemon=True).start()

    def _download_progress(self, seconds: float, total: float) -> None:
        if self.downloading is None or self.cancelled.is_set():
            return
        self.progress.setRange(0, 100)
        self.progress.setValue(min(99, int(100 * seconds / total)))
        self.progress.setFormat(f"{format_duration(seconds)} of {format_duration(total)} · %p%")

    def _downloaded(self, entry: Recording, path: Path | None, error: LinkError | None) -> None:
        self.downloading = None
        if self.cancelled.is_set():
            if path is not None:
                shutil.rmtree(path.parent, ignore_errors=True)
            self.reject()
        elif path is not None:
            self._finish()
            self.imported.emit(path)
            self.accept()
        elif error is not None:
            entry.error = str(error)
            entry.show()
            self.progress.hide()
            hint = ""
            if error.needs_browser:
                self.seen = {
                    key: group for key, group in self.seen.items() if group != entry.candidate.key
                }
                browser_name = self._browser_name()
                self._sync_browser_button()
                self.browser_button.setVisible(self.browser is None)
                if self.browser is not None:
                    self.guidance.setText(
                        f"Leave the {browser_name} window open until the download finishes.\n"
                        "Press Play on the recording again, then select it below and click "
                        "Retry download."
                    )
                    self.guidance.show()
                else:
                    hint = f" Click Open {browser_name} and press Play to refresh the link."
            self.status.setText(str(error) + hint)
            self._buttons()

    def _finish(self) -> None:
        self.finished_flow = True
        self.hint_timer.stop()
        self.to_probe.clear()
        browser, self.browser = self.browser, None
        if browser is not None:
            browser.close()

    def reject(self) -> None:
        self.cancelled.set()
        if self.downloading is not None:
            self.status.setText("Canceling download…")
            self.cancel_button.setEnabled(False)
            return
        self._finish()
        super().reject()


def _title_from_link(link: str) -> str:
    stem = Path(unquote(urlsplit(link).path)).stem
    return stem if stem and stem not in ("a", "index", "playlist", "master") else "Linked recording"


def ask_for_link(parent: QWidget) -> str | None:
    text, ok = QInputDialog.getText(
        parent,
        "Import from link",
        "Paste a link to a recording, or to the page that plays it:",
        QLineEdit.EchoMode.Normal,
    )
    return text if ok and text.strip() else None
