"""Notes and Summary Markdown in the text box, saved back exactly as written.

The text box shows the Markdown rendered, with each formula as its LaTeX source. Qt's
own Markdown writer would rebuild the whole text on every save (doubling backslashes in
code, dropping emphasis in headings, joining lines), so it is not used. Instead the
loaded source is kept with a map from its paragraphs, headings and list items
("chunks") to the document blocks each one became. On save, a chunk whose blocks are
unchanged is written as it was, byte for byte; a chunk with typing inside is patched
where the typing is, when parsing the patched source gives back exactly what the box
shows; anything else is written fresh by `serialize`, which escapes only what Markdown
would otherwise read as markup.

Formula and image spans carry their source in a character property, so the writer can
tell a formula from text that merely looks like one (an escaped \\$x\\$, or dollars
around code) and an image's Markdown from typed text.
"""

from __future__ import annotations

import bisect
import difflib
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from PySide6.QtCore import QSizeF
from PySide6.QtGui import (
    QPyTextObject,
    QTextBlock,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextImageFormat,
    QTextListFormat,
)
from PySide6.QtWidgets import QTextEdit

from .math_text import code_ranges, find_formulas, protect

MARKDOWN = QTextDocument.MarkdownFeature.MarkdownNoHTML
LINE_SEPARATOR = "\u2028"  # A line break inside one paragraph of the text box.
_USER = int(QTextFormat.Property.UserProperty.value)
FORMULA = _USER + 1  # str: the formula's source as shown (line breaks as LINE_SEPARATOR)
LITERAL = _USER + 2  # bool: looks like a formula, but the source made it text
SOURCE = _USER + 3  # str: an image's Markdown, shown as text and never loaded
MARKS = (FORMULA, LITERAL, SOURCE)
_PROPERTY = QTextFormat.Property
_BULLETS = (
    QTextListFormat.Style.ListDisc,
    QTextListFormat.Style.ListCircle,
    QTextListFormat.Style.ListSquare,
)
_PUNCTUATION = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_ENTITY = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
_AUTOLINK = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{1,31}:[^\s<>]*")
_LINE_PREFIX = re.compile(r"[ \t]*(?:>[ \t]?)*[ \t]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)?")


class _NoImages(QPyTextObject):
    """Lays out every image as nothing. Qt's own image handler would load the file
    named by the image itself, without asking loadResource."""

    def intrinsicSize(self, doc: object, position: int, fmt: object) -> QSizeF:  # noqa: N802
        return QSizeF(0, 0)

    def drawObject(  # noqa: N802 (Qt's names)
        self, painter: object, rect: object, doc: object, position: int, fmt: object
    ) -> None:
        return None


class OfflineDocument(QTextDocument):
    """A document that never loads a resource through loadResource: not a local file,
    not a file:/// link, and not a //host/share path that would make Windows contact
    the host. (Images are kept from loading in a text box by `offline`.)"""

    def loadResource(self, kind: int, name: object) -> None:  # noqa: N802 (Qt's name)
        return None


def offline(edit: QTextEdit) -> None:
    """Give a text box a document that never loads images or other resources."""
    document = OfflineDocument(edit)
    edit.setDocument(document)
    handler = _NoImages(document)
    document.documentLayout().registerHandler(
        int(QTextFormat.ObjectTypes.ImageObject.value), handler
    )


# -- loading ------------------------------------------------------------------------


def set_markdown(document: QTextDocument, text: str) -> None:
    """Fill the text box from Markdown, each formula shown as its source and each image
    as its Markdown (never loaded)."""
    protected = protect(text)
    document.setMarkdown(protected.text, MARKDOWN)
    _show_images_as_text(document)
    for index, token in reversed(list(protected.tokens())):
        cursor = document.find(token, 0, QTextDocument.FindFlag.FindCaseSensitively)
        if cursor.isNull():
            continue  # Markdown dropped it (an image alt text, say); nothing to restore.
        source = protected.sources[index].replace("\r\n", "\n").replace("\n", LINE_SEPARATOR)
        fmt = cursor.charFormat()
        fmt.setProperty(FORMULA, source)
        cursor.insertText(source, fmt)
    _mark_literal_formulas(document)


def _image_markdown(fmt: QTextImageFormat) -> str:
    source = fmt.name()
    if re.search(r"[\s()<>]", source):
        source = "<" + source.replace("<", "\\<").replace(">", "\\>") + ">"
    title = fmt.stringProperty(_PROPERTY.ImageTitle)
    if title:
        source += ' "' + title.replace('"', '\\"') + '"'
    alt = fmt.stringProperty(_PROPERTY.ImageAltText).replace("]", "\\]")
    return f"![{alt}]({source})"


def _show_images_as_text(document: QTextDocument) -> None:
    images: list[tuple[int, QTextImageFormat]] = []
    for block in blocks(document):
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            fmt = fragment.charFormat()
            if fmt.isImageFormat():
                for offset in range(fragment.length()):
                    images.append((fragment.position() + offset, fmt.toImageFormat()))
            it += 1
    for position, image in reversed(images):
        shown = _image_markdown(image)
        plain = QTextCharFormat(image)
        for name in (
            _PROPERTY.ObjectType,
            _PROPERTY.ImageName,
            _PROPERTY.ImageAltText,
            _PROPERTY.ImageTitle,
            _PROPERTY.ImageWidth,
            _PROPERTY.ImageHeight,
        ):
            plain.clearProperty(name)
        plain.setProperty(SOURCE, shown)
        cursor = QTextCursor(document)
        cursor.setPosition(position)
        cursor.setPosition(position + 1, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(shown, plain)


def _mark_literal_formulas(document: QTextDocument) -> None:
    """Text that looks like a formula but was not one in the source (escaped dollars,
    dollars around code) is marked, so it is never saved as a formula."""
    for block in blocks(document):
        chars = _chars(block)
        text = "".join(c.text for c in chars).replace(LINE_SEPARATOR, "\n")
        verbatim = _intact_spans(chars)
        for formula in find_formulas(text):
            if any(span == (formula.start, formula.end) for span, _ in verbatim):
                continue
            cursor = QTextCursor(document)
            cursor.setPosition(block.position() + formula.start)
            cursor.setPosition(block.position() + formula.end, QTextCursor.MoveMode.KeepAnchor)
            mark = QTextCharFormat()
            mark.setProperty(LITERAL, True)
            cursor.mergeCharFormat(mark)


def clear_marks(fmt: QTextCharFormat) -> bool:
    """Drop the loading marks from a typing format; True when there were any."""
    found = False
    for mark in MARKS:
        if fmt.hasProperty(mark):
            fmt.clearProperty(mark)
            found = True
    return found


# -- reading the document -----------------------------------------------------------


def blocks(document: QTextDocument) -> Iterator[QTextBlock]:
    block = document.begin()
    while block.isValid():
        yield block
        block = block.next()


@dataclass(frozen=True)
class _Char:
    text: str
    bold: bool
    italic: bool
    code: bool
    href: str
    title: str
    formula: str  # FORMULA property, or ""
    source: str  # SOURCE property, or ""
    literal: bool
    image: str  # Markdown for an image object, or ""


_BREAK = _Char("\n", False, False, False, "", "", "", "", False, "")  # Between blocks.


def _chars(block: QTextBlock) -> list[_Char]:
    found: list[_Char] = []
    it = block.begin()
    while not it.atEnd():
        fragment = it.fragment()
        fmt = fragment.charFormat()
        image = _image_markdown(fmt.toImageFormat()) if fmt.isImageFormat() else ""
        values = (
            fmt.fontWeight() >= 600,
            fmt.fontItalic(),
            fmt.fontFixedPitch(),
            fmt.anchorHref() if fmt.isAnchor() else "",
            fmt.toolTip() if fmt.isAnchor() else "",
            fmt.stringProperty(FORMULA),
            fmt.stringProperty(SOURCE),
            fmt.boolProperty(LITERAL),
            image,
        )
        found.extend(_Char(char, *values) for char in fragment.text())
        it += 1
    return found


def _intact_spans(chars: list[_Char]) -> list[tuple[tuple[int, int], str]]:
    """Formula and image spans still exactly as loaded, with their saved text."""
    spans: list[tuple[tuple[int, int], str]] = []
    index = 0
    while index < len(chars):
        char = chars[index]
        value = char.formula or char.source
        end = index + 1
        if value:
            while end < len(chars) and (chars[end].formula or chars[end].source) == value:
                end += 1
            if "".join(c.text for c in chars[index:end]) == value:
                spans.append(((index, end), value.replace(LINE_SEPARATOR, "\n")))
        index = end
    return spans


def _list_kind(block: QTextBlock) -> tuple[str, int]:
    listed = block.textList()
    if listed is None:
        return "", 0
    fmt = listed.format()
    return ("bullet" if fmt.style() in _BULLETS else "ordered"), fmt.indent()


_RunKey = tuple[bool, bool, bool, str, bool]


def _runs(block: QTextBlock) -> tuple[tuple[_RunKey, int], ...]:
    """The block's emphasis, code, links and images, as (format, length) runs."""
    runs: list[tuple[_RunKey, int]] = []
    it = block.begin()
    while not it.atEnd():
        fragment = it.fragment()
        fmt = fragment.charFormat()
        key: _RunKey = (
            fmt.fontWeight() >= 600,
            fmt.fontItalic(),
            fmt.fontFixedPitch(),
            fmt.anchorHref() if fmt.isAnchor() else "",
            fmt.isImageFormat(),
        )
        if runs and runs[-1][0] == key:
            runs[-1] = (key, runs[-1][1] + fragment.length())
        else:
            runs.append((key, fragment.length()))
        it += 1
    return tuple(runs)


def _is_code(block: QTextBlock) -> bool:
    return block.blockFormat().nonBreakableLines()


def _is_rule(block: QTextBlock) -> bool:
    return block.blockFormat().hasProperty(_PROPERTY.BlockTrailingHorizontalRulerWidth)


def _quote(block: QTextBlock) -> int:
    return block.blockFormat().intProperty(_PROPERTY.BlockQuoteLevel)


def _content(block: QTextBlock) -> tuple[object, ...]:
    """What a block shows: its text and emphasis, heading level, code and rule."""
    fmt = block.blockFormat()
    return (block.text(), _runs(block), fmt.headingLevel(), _is_code(block), _is_rule(block))


def _structure(block: QTextBlock) -> tuple[object, ...]:
    fmt = block.blockFormat()
    return (
        fmt.headingLevel(),
        _quote(block),
        fmt.indent(),
        _is_code(block),
        fmt.stringProperty(_PROPERTY.BlockCodeLanguage),
        fmt.stringProperty(_PROPERTY.BlockCodeFence),
        _is_rule(block),
        _list_kind(block),
    )


def _fingerprint(block: QTextBlock) -> tuple[object, ...]:
    return (_structure(block), block.text(), _runs(block))


def _parsed(source: str) -> list[tuple[object, ...]]:
    """What `source` shows on its own: one entry per block, none for no text at all."""
    document = OfflineDocument()
    set_markdown(document, source)
    found = [_content(block) for block in blocks(document)]
    if len(found) == 1 and found[0][0] == "" and not found[0][3] and not found[0][4]:
        return []
    return found


# -- the source map -----------------------------------------------------------------

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_ITEM = re.compile(r"^( {0,3})([-+*]|[0-9]{1,9}[.)])([ \t]+|$)")


def _spans(text: str) -> list[tuple[int, int]]:
    """Candidate chunks: paragraphs, headings, fenced code and list items, each from
    its first character to the end of its last line."""
    spans: list[tuple[int, int]] = []
    start: int | None = None
    end = 0
    fence = ""
    item_column = -1
    after_heading = False
    position = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        line_start, line_end = position, position + len(body)
        position += len(line)
        if fence:
            end = line_end
            close = _FENCE.match(body)
            if (
                close
                and close[2][0] == fence[0]
                and len(close[2]) >= len(fence)
                and not body[close.end() :].strip()
            ):
                spans.append((start if start is not None else line_start, end))
                start, fence = None, ""
            continue
        if not body.strip():
            if start is not None:
                spans.append((start, end))
            start = None
            continue
        opens = _FENCE.match(body)
        item = _ITEM.match(body)
        indent = len(body) - len(body.lstrip(" "))
        if (
            start is None
            or after_heading
            or _HEADING.match(body)
            or opens
            or (item and (item_column < 0 or indent < item_column))
        ):
            if start is not None:
                spans.append((start, end))
            start = line_start
            item_column = -1
            if item:
                gap = len(item[3])
                item_column = len(item[1]) + len(item[2]) + (gap if 1 <= gap <= 4 else 1)
        end = line_end
        after_heading = bool(_HEADING.match(body))
        if opens:
            fence = opens[2]
    if start is not None:
        spans.append((start, end))
    return spans


@dataclass
class _Chunk:
    start: int  # Source offsets, end of the last line without its line break.
    end: int
    first: int  # The first document block it became, and how many.
    count: int


def _map_chunks(text: str, shown: list[tuple[object, ...]]) -> list[_Chunk]:
    """Each chunk with the blocks it became. A chunk whose blocks differ when parsed on
    its own (a lazy continuation, a reference link) is joined with its neighbours."""
    spans = _spans(text)
    chunks: list[_Chunk] = []
    position = 0
    index = 0
    while index < len(spans):
        found: _Chunk | None = None
        merged_back = 0
        for back in range(min(2, len(chunks)) + 1):
            first = chunks[-back].first if back else position
            start = chunks[-back].start if back else spans[index][0]
            for last in range(index, min(len(spans), index + 8)):
                end = spans[last][1]
                got = _parsed(text[start:end])
                if got and shown[first : first + len(got)] == got:
                    found = _Chunk(start, end, first, len(got))
                    index = last + 1
                    break
            if found is not None:
                merged_back = back
                break
        if found is None:
            # Nothing lines up: the rest is one chunk, written fresh once changed.
            start = chunks[-1].start if chunks else spans[index][0]
            first = chunks[-1].first if chunks else position
            if chunks:
                chunks.pop()
            chunks.append(_Chunk(start, spans[-1][1], first, len(shown) - first))
            return chunks
        del chunks[len(chunks) - merged_back :]
        chunks.append(found)
        position = found.first + found.count
    if chunks and position < len(shown):
        chunks[-1].count += len(shown) - position
    return chunks


class LoadedMarkdown:
    """The Markdown a text box was filled from, and the way back to it."""

    def __init__(self, document: QTextDocument, text: str) -> None:
        self.text = text
        loaded = list(blocks(document))
        self.old = [_fingerprint(block) for block in loaded]
        self.old_texts = [block.text() for block in loaded]
        self.chunks = _map_chunks(text, [_content(block) for block in loaded]) if text else []
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self._alignments: dict[int, tuple[list[int], list[int]]] = {}

    def markdown(self, document: QTextDocument) -> str:
        """The box as Markdown: unchanged chunks exactly as loaded."""
        current = list(blocks(document))
        new = [_fingerprint(block) for block in current]
        if new == self.old:
            return self.text
        target: dict[int, int] = {}
        matcher = difflib.SequenceMatcher(None, self.old, new, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal" or (
                tag == "replace"
                and i2 - i1 == j2 - j1
                and all(self.old[i1 + k][0] == new[j1 + k][0] for k in range(i2 - i1))
            ):
                target.update((i1 + k, j1 + k) for k in range(i2 - i1))
        starts: dict[int, int] = {}
        for number, chunk in enumerate(self.chunks):
            mapped = [target.get(chunk.first + k) for k in range(chunk.count)]
            if chunk.count and mapped[0] is not None:
                first = mapped[0]
                if all(mapped[k] == first + k for k in range(chunk.count)):
                    starts[first] = number
        # Pieces in document order: ("chunk", number, first block) or ("fresh", start, end).
        pieces: list[tuple[str, int, int]] = []
        index = 0
        fresh = -1
        while index < len(current):
            number = starts.get(index, -1)
            if number < 0:
                fresh = index if fresh < 0 else fresh
                index += 1
                continue
            if fresh >= 0:
                pieces.append(("fresh", fresh, index))
                fresh = -1
            pieces.append(("chunk", number, index))
            index += self.chunks[number].count
        if fresh >= 0:
            pieces.append(("fresh", fresh, len(current)))

        out: list[str] = []
        previous: tuple[str, int, int] | None = None
        previous_last: QTextBlock | None = None
        for kind, a, b in pieces:
            if kind == "chunk":
                chunk = self.chunks[a]
                span = current[b : b + chunk.count]
                if new[b : b + chunk.count] == self.old[chunk.first : chunk.first + chunk.count]:
                    text = self.text[chunk.start : chunk.end]
                else:
                    patched = self._patch(a, span)
                    text = patched if patched is not None else self._fresh(span)
            else:
                span = current[a:b]
                text = self._fresh(span)
                if not text:
                    continue
            if previous is None:
                if kind == "chunk" and a == 0:
                    out.append(self.text[: self.chunks[0].start])
            elif previous[0] == "chunk" and kind == "chunk" and a == previous[1] + 1:
                out.append(self.text[self.chunks[previous[1]].end : self.chunks[a].start])
            elif previous_last is not None:
                out.append(_separator(previous_last, span[0]).replace("\n", self.newline))
            out.append(text)
            previous, previous_last = (kind, a, b), span[-1]
        if previous is not None and previous[0] == "chunk" and previous[1] == len(self.chunks) - 1:
            out.append(self.text[self.chunks[-1].end :])
        elif out and self.text.endswith(("\n", "\r\n")):
            out.append(self.newline)
        return "".join(out)

    def _fresh(self, span: list[QTextBlock]) -> str:
        return serialize(span).replace("\n", self.newline)

    # A chunk with typing inside: change only what was typed, if that parses back right.

    def _alignment(self, number: int) -> tuple[list[int], list[int]]:
        """For each shown character of a chunk, the source characters it came from."""
        if number not in self._alignments:
            chunk = self.chunks[number]
            shown = "\n".join(self.old_texts[chunk.first : chunk.first + chunk.count])
            source = self.text[chunk.start : chunk.end]
            low = [0] * len(shown)
            high = [0] * len(shown)
            matcher = difflib.SequenceMatcher(None, shown, source, autojunk=False)
            for tag, i1, i2, k1, k2 in matcher.get_opcodes():
                for i in range(i1, i2):
                    if tag == "equal" or (tag == "replace" and i2 - i1 == k2 - k1):
                        low[i] = k1 + i - i1
                        high[i] = low[i] + 1
                    elif tag == "replace":
                        low[i], high[i] = k1, k2
                    else:  # Shown but not in the source.
                        low[i] = high[i] = k1
            self._alignments[number] = (low, high)
        return self._alignments[number]

    def _patch(self, number: int, span: list[QTextBlock]) -> str | None:
        chunk = self.chunks[number]
        source = self.text[chunk.start : chunk.end]
        shown = "\n".join(self.old_texts[chunk.first : chunk.first + chunk.count])
        if not shown:
            return None
        chars: list[_Char] = []
        for k, block in enumerate(span):
            if k:
                chars.append(_BREAK)
            chars.extend(_chars(block))
        typed = "".join(c.text for c in chars)
        formulas = _typed_formulas(typed, chars)
        protected = [*code_ranges(source), *((f.start, f.end) for f in find_formulas(source))]
        low, high = self._alignment(number)
        edits: list[tuple[int, int, str]] = []
        matcher = difflib.SequenceMatcher(None, shown, typed, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if i1 < i2:
                start, end = low[i1], high[i2 - 1]
            else:
                start = end = high[i1 - 1] if i1 else low[0]
            inserted = typed[j1:j2]
            if "\n" in inserted or LINE_SEPARATOR in inserted:
                return None  # A new line changes the structure.
            raw = any(a < start < b or a < end < b for a, b in protected)
            pieces: list[str] = []
            k = j1
            while k < j2:
                keep = raw or chars[k].code or k in formulas
                m = k
                while m < j2 and (raw or chars[m].code or m in formulas) == keep:
                    m += 1
                if keep:
                    pieces.append(typed[k:m])
                else:
                    head = source[start - 1 : start] if k == j1 else typed[k - 1]
                    tail = source[end:] if m == j2 else typed[m:]
                    literal = [c.literal for c in chars[k:m]]
                    pieces.append(
                        escape_text(
                            head + typed[k:m] + tail,
                            len(head),
                            len(head) + m - k,
                            literal,
                            k == j1 and _at_line_start(source, start),
                            "unbalanced" if chars[k].href else "",
                        )
                    )
                k = m
            text = "".join(pieces)
            edits.append((start, end, text))
        result = source
        limit = len(source) + 1
        for start, end, text in reversed(edits):
            if end > limit or start > end:
                return None
            result = result[:start] + text + result[end:]
            limit = start
        if _parsed(result) != [_content(block) for block in span]:
            return None
        return result


def _at_line_start(source: str, position: int) -> bool:
    line = source[source.rfind("\n", 0, position) + 1 : position]
    match = _LINE_PREFIX.match(line)
    return match is not None and match.end() == len(line)


def _typed_formulas(text: str, chars: list[_Char]) -> set[int]:
    """Positions inside formulas the box shows: as loaded, or typed (not over code or
    text that was literal in the source)."""
    inside: set[int] = set()
    for formula in find_formulas(text.replace(LINE_SEPARATOR, "\n")):
        span = chars[formula.start : formula.end]
        if any(c is _BREAK or c.code or c.literal for c in span):
            continue
        inside.update(range(formula.start, formula.end))
    return inside


# -- writing blocks fresh -----------------------------------------------------------


def serialize(span: list[QTextBlock]) -> str:
    """Markdown for whole blocks, escaping only what would otherwise be markup."""
    out: list[str] = []
    previous: QTextBlock | None = None
    index = 0
    while index < len(span):
        block = span[index]
        if _is_code(block):
            group = [block]
            while (
                index + len(group) < len(span)
                and _is_code(span[index + len(group)])
                and _structure(span[index + len(group)]) == _structure(block)
            ):
                group.append(span[index + len(group)])
            text = _code_block(group)
        else:
            group = [block]
            text = _block_markdown(block)
        index += len(group)
        if not text:
            continue
        if previous is not None:
            out.append(_separator(previous, block))
        out.append(text)
        previous = group[-1]
    return "".join(out)


def document_markdown(document: QTextDocument) -> str:
    """The whole box as Markdown, without a kept source (every block written fresh)."""
    text = serialize(list(blocks(document)))
    return text + "\n" if text else ""


def _separator(before: QTextBlock, after: QTextBlock) -> str:
    if before.textList() is not None and after.textList() is not None:
        return "\n"
    if after.textList() is not None and before.blockFormat().indent() > 0:
        return "\n"
    level = min(_quote(before), _quote(after))
    if level and not _is_code(before) and not _is_code(after):
        return "\n" + ">" * level + "\n"
    return "\n\n"


def _marker(block: QTextBlock) -> str:
    listed = block.textList()
    if listed is None:
        return ""
    fmt = listed.format()
    if fmt.style() in _BULLETS:
        return "-"
    suffix = fmt.numberSuffix() if fmt.numberSuffix() in (".", ")") else "."
    return f"{fmt.start() + listed.itemNumber(block)}{suffix}"


def _column(block: QTextBlock, level: int) -> int:
    """Columns before the text of the list item at `level` that holds `block`."""
    if level <= 0:
        return 0
    probe = block
    while probe.isValid():
        listed = probe.textList()
        if listed is not None:
            depth = listed.format().indent()
            if depth == level:
                return _column(probe, level - 1) + len(_marker(probe)) + 1
            if depth < level:
                break
        probe = probe.previous()
    return _column(block, level - 1) + 2


def _prefixes(block: QTextBlock) -> tuple[str, str]:
    """The prefix of a block's first line and of its later lines."""
    quote = "> " * _quote(block)
    listed = block.textList()
    if listed is not None:
        depth = listed.format().indent()
        indent = " " * _column(block, depth - 1)
        marker = _marker(block)
        return quote + indent + marker + " ", quote + indent + " " * (len(marker) + 1)
    indent = " " * _column(block, block.blockFormat().indent())
    return quote + indent, quote + indent


def _code_block(group: list[QTextBlock]) -> str:
    fmt = group[0].blockFormat()
    fence_char = fmt.stringProperty(_PROPERTY.BlockCodeFence) or "`"
    if fence_char not in "`~":
        fence_char = "`"
    lines = "\n".join(block.text() for block in group).replace(LINE_SEPARATOR, "\n")
    longest = max((len(run) for run in re.findall(re.escape(fence_char) + "+", lines)), default=0)
    fence = fence_char * max(3, longest + 1)
    language = fmt.stringProperty(_PROPERTY.BlockCodeLanguage)
    first, rest = _prefixes(group[0])
    body = "\n".join(
        (rest + line).rstrip() if not line else rest + line for line in lines.split("\n")
    )
    return f"{first}{fence}{language}\n{body}\n{rest}{fence}"


def _block_markdown(block: QTextBlock) -> str:
    first, rest = _prefixes(block)
    level = block.blockFormat().headingLevel()
    inline = _inline(_chars(block), rest, heading=bool(level))
    if _is_rule(block):
        # Text typed on a rule's line follows the rule as a paragraph of its own.
        return first + "---" + (f"\n\n{rest}{inline}" if inline else "")
    if level:
        return f"{first}{'#' * min(6, level)} {inline}".rstrip()
    if not inline:
        return ""  # An empty paragraph or list item has no Markdown (a lone - is a rule).
    return first + inline


def _inline(chars: list[_Char], rest: str, heading: bool = False) -> str:
    """One block's text as Markdown: formulas and images as saved, code as code spans,
    emphasis and links as markers, and everything else escaped only where needed."""
    # Markdown has no line break or spaces at the ends of a paragraph.
    while chars and chars[-1].text in (LINE_SEPARATOR, " ", "\t"):
        chars = chars[:-1]
    while chars and chars[0].text in (LINE_SEPARATOR, " ", "\t"):
        chars = chars[1:]
    text = "".join(c.text for c in chars)
    verbatim: dict[int, tuple[int, str]] = {}
    images: set[int] = set()
    for (start, end), saved in _intact_spans(chars):
        verbatim[start] = (end, saved)
        if chars[start].source:
            images.add(start)
    covered = {i for start, (end, _) in verbatim.items() for i in range(start, end)}
    for formula in find_formulas(text.replace(LINE_SEPARATOR, "\n")):
        span = range(formula.start, formula.end)
        if any(i in covered or chars[i].code or chars[i].literal for i in span):
            continue
        verbatim[formula.start] = (formula.end, formula.source(text).replace(LINE_SEPARATOR, "\n"))
        covered.update(span)

    # Spaces at the edge of emphasis go outside it, where Markdown needs them.
    bold = [c.bold and not heading for c in chars]
    italic = [c.italic for c in chars]
    solid = [i for i, c in enumerate(chars) if not c.text.isspace()]
    for i, c in enumerate(chars):
        if c.text.isspace():
            k = bisect.bisect(solid, i)
            left = solid[k - 1] if k else -1
            right = solid[k] if k < len(solid) else -1
            for flags in (bold, italic):
                flags[i] = flags[i] and left >= 0 and right >= 0 and flags[left] and flags[right]
    # Markdown cannot mark emphasis that starts after a letter on punctuation (an**&b**),
    # or ends the same way; such a run is written without it rather than as stray stars.
    for flags in (bold, italic):
        start = 0
        while start < len(flags):
            if not flags[start]:
                start += 1
                continue
            end = start
            while end < len(flags) and flags[end]:
                end += 1
            if not _flanking(text, start, end):
                flags[start:end] = [False] * (end - start)
            start = end

    def build(strict: bool) -> str:
        out: list[str] = []
        index = 0
        line_start = True
        while index < len(chars):
            href = chars[index].href
            end = index
            while end < len(chars) and chars[end].href == href:
                end += 1
            shown = text[index:end]
            styled = (chars, text, bold, italic, verbatim, rest, strict)
            if href and shown == href and _AUTOLINK.fullmatch(href):
                out.append(f"<{href}>")
            elif href:
                balanced = _balanced(shown)
                inner, _ = _styled(*styled, index, end, False, balanced)
                out.append(f"[{inner}]{_destination(href, chars[index].title)}")
            else:
                inner, line_start = _styled(*styled, index, end, line_start, "")
                out.append(inner)
                index = end
                continue
            line_start = False
            index = end
        return "".join(out).rstrip(" \t")

    # Escapes can join with what follows (\[ then \] is a display formula), so the
    # formulas the source would hold are checked; if they differ, every dollar and
    # bracket is escaped in a way no formula can start from.
    expected = [saved for start, (end, saved) in sorted(verbatim.items()) if start not in images]
    result = build(False)
    if [f.source(result) for f in find_formulas(result)] != expected:
        result = build(True)
    return result


def _balanced(text: str) -> str:
    depth = 0
    for char in text:
        depth += {"[": 1, "]": -1}.get(char, 0)
        if depth < 0:
            return "unbalanced"
    return "balanced" if depth == 0 else "unbalanced"


def _punctuation(char: str) -> bool:
    return char in _PUNCTUATION or unicodedata.category(char)[0] in "PS"


def _flanking(text: str, start: int, end: int) -> bool:
    """Whether `*` markers around text[start:end] open and close emphasis there."""
    before = text[start - 1] if start else " "
    after = text[end] if end < len(text) else " "
    first, last = text[start], text[end - 1]
    opens = not first.isspace() and (
        not _punctuation(first) or before.isspace() or _punctuation(before)
    )
    closes = not last.isspace() and (
        not _punctuation(last) or after.isspace() or _punctuation(after)
    )
    return opens and closes


def _styled(
    chars: list[_Char],
    text: str,
    bold: list[bool],
    italic: list[bool],
    verbatim: dict[int, tuple[int, str]],
    rest: str,
    strict: bool,
    start: int,
    stop: int,
    line_start: bool,
    link: str,
) -> tuple[str, bool]:
    """chars[start:stop] with emphasis markers; returns the text and whether the next
    character starts a line."""
    out: list[str] = []
    emphasis: list[str] = []

    def close(keep: set[str]) -> None:
        while emphasis and not set(emphasis) <= keep:
            out.append(emphasis.pop())

    index = start
    while index < stop:
        char = chars[index]
        if char.text == LINE_SEPARATOR and index not in verbatim:
            close(set())
            out.append("\\\n" + rest)
            index += 1
            line_start = True
            continue
        wanted = {marker for marker, on in (("**", bold[index]), ("*", italic[index])) if on}
        close(wanted)
        for marker in ("**", "*"):
            if marker in wanted and marker not in emphasis:
                out.append(marker)
                emphasis.append(marker)
        if index in verbatim:
            end, saved = verbatim[index]
            out.append(saved)
        elif char.image:
            end = index + 1
            out.append(char.image)
        elif char.code:
            end = index
            while (
                end < stop
                and chars[end].code
                and end not in verbatim
                and chars[end].text != LINE_SEPARATOR
                and (bold[end], italic[end]) == (bold[index], italic[index])
            ):
                end += 1
            out.append(_code_span(text[index:end]))
        else:
            end = index
            while (
                end < stop
                and end not in verbatim
                and not chars[end].code
                and not chars[end].image
                and chars[end].text != LINE_SEPARATOR
                and (bold[end], italic[end]) == (bold[index], italic[index])
            ):
                end += 1
            literal = [c.literal for c in chars[index:end]]
            escaped = escape_text(text, index, end, literal, line_start, link, strict)
            out.append(escaped)
            if not escaped:
                index = end
                continue  # Only spaces at a line start: still at the line start.
        line_start = False
        index = end
    close(set())
    return "".join(out), line_start


def _destination(href: str, title: str) -> str:
    if re.search(r"[\s()<>]", href):
        href = "<" + href.replace("<", "\\<").replace(">", "\\>") + ">"
    if title:
        return f'({href} "{title.replace(chr(34), chr(92) + chr(34))}")'
    return f"({href})"


def _code_span(content: str) -> str:
    longest = max((len(run) for run in re.findall("`+", content)), default=0)
    fence = "`" * (longest + 1)
    pad = (
        " "
        if content.startswith("`")
        or content.endswith("`")
        or (content.startswith(" ") and content.endswith(" ") and content.strip())
        else ""
    )
    return f"{fence}{pad}{content}{pad}{fence}"


def escape_text(
    text: str,
    start: int,
    stop: int,
    literal: list[bool],
    line_start: bool = False,
    link: str = "",
    strict: bool = False,
) -> str:
    """text[start:stop], shown as is, as Markdown source. Only what Markdown would read
    as markup is escaped; `literal` marks dollars that must not open a formula, and
    `strict` escapes every dollar and bracket so that none can. `link` is "balanced" or
    "unbalanced" inside link text, by its brackets."""
    out: list[str] = []
    index = start
    if line_start:
        while index < stop and text[index] in " \t":
            index += 1  # Markdown drops spaces at the start of a line.
        if index < stop:
            number = re.match(r"[0-9]{1,9}(?=[.)])", text[index:stop])
            if number:
                out.append(number[0] + "\\")
                index += len(number[0])
            elif text[index] in "#>+-=~|":
                out.append("\\")
    while index < stop:
        char = text[index]
        before = text[index - 1] if index else ""
        after = text[index + 1] if index + 1 < len(text) else ""
        if char == "\\":
            char = "\\\\" if not after or after in _PUNCTUATION or after == LINE_SEPARATOR else char
        elif char in "[]" and link == "balanced":
            pass  # Balanced brackets inside link text need no escape.
        elif char == "[":
            # Only a bracket that could open a link or a link definition is escaped. A
            # backslash would make \[ open a display formula if a \] follows, so the
            # entity is used then; inside link text Qt ends the link at an entity.
            rest = text[index + 1 :]
            if strict or link or "](" in rest or "][" in rest or "]:" in rest:
                entity = not link and (strict or "\\]" in rest)
                char = "&#91;" if entity else "\\["
        elif char == "]" and (link or strict):
            entity = not link and (strict or "\\[" in text[:index])
            char = "&#93;" if entity else "\\]"
        elif char in "*`":
            char = "\\" + char
        elif char == "_":
            char = char if before.isalnum() and after.isalnum() else "\\_"
        elif char == "<":
            char = "\\<" if after and (after.isalpha() or after in "/!?") else char
        elif char == "&":
            char = "\\&" if _ENTITY.match(text, index) else char
        elif char == "$" and (strict or literal[index - start] or before == "\\"):
            char = "\\$"  # (After a backslash, which is escaped, it would open a formula.)
        out.append(char)
        index += 1
    return "".join(out)
