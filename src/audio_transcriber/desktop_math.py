"""The reading view's HTML for Notes and Summary.

The text box (Edit) shows Markdown with each formula's LaTeX source exactly as saved
(see desktop_markdown, which also saves it back). The reading view (Read) gets HTML
rebuilt here from the saved Markdown with plain text tags only, and the formulas as
separate data for KaTeX.
"""

from __future__ import annotations

import html
import importlib.util
import os
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

from PySide6.QtGui import QPalette

from .desktop_markdown import (
    LINE_SEPARATOR,
    MARKDOWN,
    OfflineDocument,
    document_markdown,
    set_markdown,
)
from .math_text import protect

__all__ = [
    "LINE_SEPARATOR",
    "document_markdown",
    "reader_assets",
    "reading_html",
    "reading_theme",
    "reading_view_available",
    "set_markdown",
]
ASSETS = Path(__file__).resolve().parent / "assets" / "reader"
KATEX_VERSION = "0.19.1"


def reader_assets() -> Path:
    return ASSETS


def reading_view_available() -> bool:
    """Whether the bundled renderer can be offered: Qt WebEngine installed, the page and
    KaTeX present, and not turned off (AUDIO_TRANSCRIBER_NO_READING_VIEW=1)."""
    if os.environ.get("AUDIO_TRANSCRIBER_NO_READING_VIEW") == "1":
        return False
    try:
        found = importlib.util.find_spec("PySide6.QtWebEngineWidgets") is not None
    except ImportError, ValueError:
        found = False
    return (
        found
        and (ASSETS / "reader.html").is_file()
        and (ASSETS / "katex" / "katex.min.js").is_file()
    )


ALLOWED = {
    "p",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "br",
    "hr",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
}
VOID = {"br", "hr"}
SKIPPED = {"head", "style", "script", "title", "template", "noscript"}


class _Rebuild(HTMLParser):
    """Qt's HTML for the document, rebuilt with plain tags and no attributes but a list's
    depth and start, and play links the caller accepts."""

    def __init__(self, seek: Callable[[str], str | None]) -> None:
        super().__init__(convert_charrefs=True)
        self.seek = seek
        self.out: list[str] = []
        self.open: list[tuple[str, list[str]]] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIPPED:
            self.skipping += 1
            return
        if self.skipping:
            return
        values = {name: value or "" for name, value in attrs}
        style = values.get("style", "").replace(" ", "").casefold()
        if tag == "span":
            wraps = []
            weight = re.search(r"font-weight:(\d+)", style)
            if (weight and int(weight[1]) >= 600) or "font-weight:bold" in style:
                wraps.append("strong")
            if "font-style:italic" in style:
                wraps.append("em")
            if "line-through" in style:
                wraps.append("s")
            if re.search(r"font-family:[^;]*(mono|courier|consol)", style):
                wraps.append("code")
            self.out.extend(f"<{wrap}>" for wrap in wraps)
            self.open.append(("span", wraps))
            return
        if tag == "a":
            seconds = self.seek(values.get("href", ""))
            if seconds is not None:
                self.out.append(
                    f'<a class="play" data-seek="{html.escape(seconds)}" role="button" '
                    'tabindex="0">'
                )
                self.open.append(("a", ["a"]))
            else:
                self.open.append(("a", []))  # Text kept; outside links are not followed.
            return
        if tag not in ALLOWED:
            return
        extra = ""
        if tag in ("ul", "ol"):
            depth = re.search(r"-qt-list-indent:(\d+)", style)
            level = min(6, max(1, int(depth[1]))) if depth else 1
            extra = f' class="lvl{level}"'
            start = values.get("start", "")
            if tag == "ol" and start.isdigit() and len(start) < 10:
                extra += f' start="{int(start)}"'
        self.out.append(f"<{tag}{extra}>")
        if tag not in VOID:
            self.open.append((tag, [tag]))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID and tag not in SKIPPED:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIPPED:
            self.skipping = max(0, self.skipping - 1)
            return
        if self.skipping:
            return
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index][0] == tag:
                for _, closes in reversed(self.open[index:]):
                    self.out.extend(f"</{name}>" for name in reversed(closes))
                del self.open[index:]
                return

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.out.append(html.escape(data, quote=False))

    def result(self) -> str:
        for _, closes in reversed(self.open):
            self.out.extend(f"</{name}>" for name in reversed(closes))
        self.open.clear()
        return "".join(self.out)


def reading_html(
    markdown: str, seek: Callable[[str], str | None] | None = None
) -> tuple[str, list[dict[str, object]]]:
    """HTML for the reading view and its formulas (tex, display, source). `seek` returns
    the seconds of a play link it accepts, or None; links it does not accept and all
    other links become plain text."""
    protected = protect(markdown)
    document = OfflineDocument()  # Images are dropped below; never load them.
    document.setMarkdown(protected.text, MARKDOWN)
    parser = _Rebuild(seek or (lambda _href: None))
    parser.feed(document.toHtml())
    parser.close()
    body = parser.result()
    formulas = [
        {"tex": formula.tex, "display": formula.display, "source": source}
        for formula, source in zip(protected.formulas, protected.sources, strict=True)
    ]

    def placeholder(index: int) -> str:
        kind = "math display" if protected.formulas[index].display else "math"
        return f'<span class="{kind}" data-i="{index}"></span>'

    return protected.restore(body, placeholder), formulas


def reading_theme(palette: QPalette, font_family: str, size: int) -> dict[str, str]:
    """CSS values for the reading view from the app's colours and text size."""
    role = QPalette.ColorRole
    family = re.sub(r"[^\w \-]", "", font_family)[:80] or "Segoe UI"
    return {
        "--text": palette.color(role.Text).name(),
        "--base": palette.color(role.Base).name(),
        "--link": palette.color(role.Link).name(),
        "--muted": palette.color(role.PlaceholderText).name(),
        "--highlight": palette.color(role.Highlight).name(),
        "--highlight-text": palette.color(role.HighlightedText).name(),
        "--font-family": f'"{family}", sans-serif',
        "--font-size": f"{int(size)}px",
    }
