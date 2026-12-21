"""The reading view for Notes and Summary: KaTeX typesetting in Qt WebEngine, offline.

Imported only when a reading view is first needed, so the app starts without loading
WebEngine and the worker processes never load it. One view serves the main window.
It loads one page from the bundled assets and nothing else: every other request,
navigation, download, popup and permission is refused. Documents arrive as data (see
desktop_math.reading_html) and the page reports only play-link clicks back.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QUrl, Signal
from PySide6.QtGui import QContextMenuEvent, QWheelEvent
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
    QWebEngineUrlRequestInfo,
    QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMenu, QWidget

from .desktop_log import event, log
from .desktop_math import reader_assets

SEEK_MESSAGE = re.compile(r"atx:seek:(\d{1,9}):(\d{1,7}(?:\.\d{1,3})?)")


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except OSError, ValueError:
        return False
    return True


class AssetsOnly(QWebEngineUrlRequestInterceptor):
    """Refuse every request except files inside the bundled reader folder."""

    def __init__(self, root: Path, parent: QObject) -> None:
        super().__init__(parent)
        self.root = root.resolve()

    def interceptRequest(self, info: QWebEngineUrlRequestInfo) -> None:
        url = info.requestUrl()
        if not (url.isLocalFile() and _within(Path(url.toLocalFile()), self.root)):
            info.block(True)


SETTINGS = {
    "JavascriptEnabled": True,
    "JavascriptCanOpenWindows": False,
    "JavascriptCanAccessClipboard": False,
    "JavascriptCanPaste": False,
    "LocalStorageEnabled": False,
    "LocalContentCanAccessRemoteUrls": False,
    "LocalContentCanAccessFileUrls": True,  # The page's own scripts, styles and fonts.
    "PluginsEnabled": False,
    "FullScreenSupportEnabled": False,
    "ScreenCaptureEnabled": False,
    "WebGLEnabled": False,
    "Accelerated2dCanvasEnabled": False,
    "AutoLoadIconsForPage": False,
    "TouchIconsEnabled": False,
    "FocusOnNavigationEnabled": False,
    "AllowRunningInsecureContent": False,
    "AllowGeolocationOnInsecureOrigins": False,
    "AllowWindowActivationFromJavaScript": False,
    "PlaybackRequiresUserGesture": True,
    "PdfViewerEnabled": False,
    "NavigateOnDropEnabled": False,
    "ErrorPageEnabled": False,
    "DnsPrefetchEnabled": False,
    "HyperlinkAuditingEnabled": False,
    "SpatialNavigationEnabled": False,
}


class ReaderPage(QWebEnginePage):
    def __init__(
        self,
        profile: QWebEngineProfile,
        page_url: QUrl,
        script_url: QUrl,
        on_seek: Callable[[int, str], None],
        parent: QObject,
    ) -> None:
        super().__init__(profile, parent)
        self.page_url = page_url
        self.script_url = script_url
        self.on_seek = on_seek
        settings = self.settings()
        for name, value in SETTINGS.items():
            attribute = getattr(QWebEngineSettings.WebAttribute, name, None)
            if attribute is not None:
                settings.setAttribute(attribute, value)
        permission = getattr(self, "permissionRequested", None)
        if permission is not None:
            permission.connect(lambda request: request.deny())

    def acceptNavigationRequest(
        self, url: QUrl | str, kind: QWebEnginePage.NavigationType, is_main_frame: bool
    ) -> bool:
        target = QUrl(url)
        return (
            is_main_frame
            and kind
            in (
                QWebEnginePage.NavigationType.NavigationTypeTyped,
                QWebEnginePage.NavigationType.NavigationTypeReload,
                QWebEnginePage.NavigationType.NavigationTypeOther,
            )
            and target.isLocalFile()
            and target.toLocalFile() == self.page_url.toLocalFile()
        )

    def createWindow(self, _kind: QWebEnginePage.WebWindowType) -> QWebEnginePage:
        return None  # type: ignore[return-value]  # No popups: Qt refuses the window.

    def javaScriptConsoleMessage(
        self,
        _level: QWebEnginePage.JavaScriptConsoleMessageLevel,
        message: str,
        _line: int,
        source: str,
    ) -> None:
        if QUrl(source) != self.script_url:
            return
        if match := SEEK_MESSAGE.fullmatch(message):
            self.on_seek(int(match[1]), match[2])


class ReadView(QWebEngineView):
    """Formatted reading of Markdown with formulas, in place of the text box."""

    seek = Signal(float)
    failed = Signal(str)
    rendered = Signal(int, int)  # Formulas typeset, formulas shown as source.
    zoom_step = Signal(int)
    edit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("readingView")
        self.setAccessibleName("Reading view")
        root = reader_assets()
        self.page_url = QUrl.fromLocalFile(str(root / "reader.html"))
        script_url = QUrl.fromLocalFile(str(root / "reader.js"))
        # Off the record: nothing is cached or stored on disk. The profile must outlive its
        # page, which the view deletes, so the application keeps it.
        self.profile = QWebEngineProfile(QCoreApplication.instance())
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
        )
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.profile.setSpellCheckEnabled(False)
        self.interceptor = AssetsOnly(root, self)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.profile.downloadRequested.connect(lambda download: download.cancel())
        self.reader_page = ReaderPage(
            self.profile, self.page_url, script_url, self._seek_message, self
        )
        self.setPage(self.reader_page)
        self.generation = 0
        self.seek_allowed: Callable[[float], bool] = lambda _seconds: False
        # Scrolls the surrounding page when a wheel turn goes past the top or bottom.
        self.overscroll: Callable[[QWheelEvent], bool] | None = None
        self.loaded = False
        self.load_failed = False
        self.pending: dict[str, Any] | None = None
        self.loadFinished.connect(self._load_finished)
        self.reader_page.renderProcessTerminated.connect(self._renderer_ended)
        self.load(self.page_url)

    def _load_finished(self, ok: bool) -> None:
        if not ok:
            log.error("Reading view: the page did not load")
            self.load_failed = True
            self.failed.emit("The reading view could not load.")
            return
        if not self.loaded:
            event("Reading view: renderer started and the page loaded")
        self.loaded = True
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)
        if self.pending is not None:
            payload, self.pending = self.pending, None
            self._run(payload)

    def _renderer_ended(
        self, status: QWebEnginePage.RenderProcessTerminationStatus, code: int
    ) -> None:
        normal = status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus
        (event if normal else log.error)(
            "Reading view: renderer ended (%s, exit code %d)", status.name, code
        )
        if not normal:
            self.load_failed = True  # The text box takes over; nothing is lost.
            self.failed.emit("The reading view stopped unexpectedly.")

    def show_document(
        self,
        html: str,
        formulas: list[dict[str, object]],
        theme: dict[str, str],
        *,
        zoom: float,
        scroll: float,
        summary: bool,
        seek_allowed: Callable[[float], bool],
    ) -> int:
        """Show a document; returns its generation, which later callbacks must match."""
        self.generation += 1
        self.seek_allowed = seek_allowed
        self.setZoomFactor(max(0.25, min(5.0, zoom)))
        payload = {
            "gen": self.generation,
            "html": html,
            "math": formulas,
            "theme": theme,
            "scroll": max(0.0, min(1.0, scroll)),
            "summary": summary,
        }
        if self.load_failed:
            self.failed.emit("The reading view could not load.")
        elif self.loaded:
            self._run(payload)
        else:
            self.pending = payload
        return self.generation

    def _run(self, payload: dict[str, Any]) -> None:
        generation = int(payload["gen"])
        script = f"window.atxRender ? window.atxRender({json.dumps(payload)}) : null"
        self.reader_page.runJavaScript(
            script, 0, lambda result, gen=generation: self._done(gen, result)
        )

    def _done(self, generation: int, result: object) -> None:
        if generation != self.generation:
            return  # A later document replaced this one.
        try:
            parsed = json.loads(result) if isinstance(result, str) else None
        except ValueError:
            parsed = None
        values = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
        if values.get("gen") != generation or values.get("failures") == -1:
            self.failed.emit("The reading view could not typeset this text.")
            return
        failures = int(values.get("failures", 0))
        self.rendered.emit(int(values.get("formulas", 0)) - failures, failures)

    def set_theme(self, theme: dict[str, str]) -> None:
        if self.loaded:
            self.reader_page.runJavaScript(f"window.atxTheme({json.dumps(theme)})", 0)

    def clear_document(self) -> None:
        """Forget the shown document so a late click or result is ignored."""
        self.generation += 1
        self.seek_allowed = lambda _seconds: False

    def _seek_message(self, generation: int, seconds: str) -> None:
        try:
            value = float(seconds)
        except ValueError:
            return
        if generation == self.generation and self.seek_allowed(value):
            self.seek.emit(value)

    def scroll_fraction(self) -> float:
        page = self.reader_page
        room = page.contentsSize().height() - self.height() / max(0.25, self.zoomFactor())
        return 0.0 if room <= 1 else max(0.0, min(1.0, page.scrollPosition().y() / room))

    def at_edge(self, wheel: QWheelEvent) -> bool:
        """Whether a wheel turn would go past the top or bottom of the document."""
        delta = wheel.pixelDelta().y() or wheel.angleDelta().y()
        page = self.reader_page
        position = page.scrollPosition().y()
        room = page.contentsSize().height() - self.height() / max(0.25, self.zoomFactor())
        return (delta > 0 and position <= 0.5) or (delta < 0 and position >= room - 1)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            wheel = cast(QWheelEvent, event)
            if wheel.modifiers() & wheel.modifiers().ControlModifier:
                step = wheel.angleDelta().y()
                if step:
                    self.zoom_step.emit(1 if step > 0 else -1)
                return True  # The app's zoom, not the page's own.
            if self.overscroll is not None and self.at_edge(wheel):
                self.overscroll(wheel)
                return True
        return super().eventFilter(watched, event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.show_menu(event.pos())

    def show_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        copy = menu.addAction(
            "Copy", lambda: self.reader_page.triggerAction(QWebEnginePage.WebAction.Copy)
        )
        copy.setEnabled(self.reader_page.hasSelection())
        menu.addAction(
            "Select all",
            lambda: self.reader_page.triggerAction(QWebEnginePage.WebAction.SelectAll),
        )
        menu.addSeparator()
        menu.addAction("Edit text", self.edit_requested.emit)
        menu.exec(self.mapToGlobal(position))
