"""Formulas in the Notes and Summary text box, and the reading view's HTML.

The text box (Edit) shows Markdown with each formula's LaTeX source exactly as saved;
saving writes it back unchanged. The reading view (Read) gets HTML rebuilt here from
Markdown with plain text tags only, and the formulas as separate data for KaTeX.
"""

from __future__ import annotations

import html
import importlib.util
import os
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

from PySide6.QtGui import (
    QFont,
    QFontInfo,
    QGuiApplication,
    QPalette,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)

from .math_text import Formula, find_formulas, protect

MARKDOWN = QTextDocument.MarkdownFeature.MarkdownNoHTML
LINE_SEPARATOR = "\u2028"  # A line break inside one paragraph of the text box.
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


def set_markdown(document: QTextDocument, text: str) -> None:
    """Fill the text box from Markdown, each formula shown as its source."""
    protected = protect(text)
    document.setMarkdown(protected.text, MARKDOWN)
    for index, token in reversed(list(protected.tokens())):
        cursor = document.find(token, 0, QTextDocument.FindFlag.FindCaseSensitively)
        if cursor.isNull():
            continue  # Markdown dropped it (an image alt text, say); nothing to restore.
        source = protected.sources[index].replace("\r\n", "\n").replace("\n", LINE_SEPARATOR)
        cursor.insertText(source)


def _raw_text(document: QTextDocument) -> str:
    """The document's characters, one for one with cursor positions."""
    raw = document.toRawText()
    return re.sub("[\u2028\u2029\ufdd0\ufdd1]", "\n", raw).replace("\u00a0", " ")


def _in_code(document: QTextDocument, position: int) -> bool:
    cursor = QTextCursor(document)
    cursor.setPosition(min(position + 1, max(0, document.characterCount() - 1)))
    block = cursor.block()
    return cursor.charFormat().fontFixedPitch() or bool(block.blockFormat().nonBreakableLines())


def text_formulas(document: QTextDocument) -> tuple[str, list[Formula]]:
    text = _raw_text(document)
    return text, [f for f in find_formulas(text) if not _in_code(document, f.start)]


def _lost_marker(fmt: QTextCharFormat) -> str:
    """The Markdown emphasis Qt's writer would drop for this text. The writer goes by
    the font actually resolved (QFontInfo), so a font with no italic or bold face (as
    under Windows' offscreen platform) would save *run* as plain run."""
    if QGuiApplication.instance() is None:
        return ""  # No fonts to resolve without an application; nothing is lost.
    info = QFontInfo(fmt.font())
    italic = fmt.fontItalic() and not info.italic()
    bold = fmt.fontWeight() >= QFont.Weight.Bold and not info.bold()
    return "*" * (italic + 2 * bold)


def _keep_emphasis(document: QTextDocument, mark: str) -> None:
    """Write the emphasis the writer would drop as `mark` characters, one for each
    asterisk, so the writer still wraps its lines exactly where it would."""
    spans: list[tuple[int, int, str]] = []
    block = document.begin()
    while block.isValid():
        if block.blockFormat().headingLevel() == 0 and not block.blockFormat().nonBreakableLines():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                fmt = fragment.charFormat()
                marker = "" if fmt.fontFixedPitch() else _lost_marker(fmt)
                text = fragment.text()
                core = text.strip()
                if marker and core and "\ufffc" not in core:
                    start = fragment.position() + len(text) - len(text.lstrip())
                    spans.append((start, start + len(core), marker))
                it += 1
        block = block.next()
    for start, end, marker in reversed(spans):
        token = mark * len(marker)
        cursor = QTextCursor(document)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        plain = QTextCharFormat()
        plain.setFontItalic(False)
        plain.setFontWeight(QFont.Weight.Normal)
        cursor.mergeCharFormat(plain)  # So no writer adds its own markers as well.
        cursor.setPosition(end)
        cursor.insertText(token)
        cursor.setPosition(start)
        cursor.insertText(token)


def document_markdown(document: QTextDocument) -> str:
    """The text box as Markdown, each formula written back exactly as shown. Qt's
    Markdown writer would escape its backslashes and underscores."""
    clone = document.clone()
    text, formulas = text_formulas(clone)
    protected = protect(text, formulas)
    for index in reversed(range(len(formulas))):
        formula = formulas[index]
        cursor = QTextCursor(clone)
        cursor.setPosition(formula.start)
        cursor.setPosition(formula.end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(protected.token(index))
    mark = next((c for c in map(chr, range(0xF8FF, 0xF7FF, -1)) if c not in text), "")
    if mark:  # A private-use character the text doesn't hold.
        _keep_emphasis(clone, mark)
    markdown = clone.toMarkdown(MARKDOWN)
    if mark:
        markdown = markdown.replace(mark, "*")
    return protected.restore(markdown) if formulas else markdown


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
    document = QTextDocument()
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
