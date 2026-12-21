"""Find LaTeX formulas in Notes and Summary Markdown and keep them out of Markdown's way.

The saved text is UTF-8 Markdown with the formula delimiters as written: \\(...\\) and
$...$ inline, \\[...\\] and $$...$$ on their own. Markdown would read the backslashes,
underscores and asterisks inside a formula as escapes and emphasis, so each formula is
swapped for a plain placeholder word while Markdown is parsed or written, then put back
exactly. Anything that only might be a formula (prices, code, a lone dollar sign) stays
literal text.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

MAX_FORMULA_CHARS = 4000  # Longer spans stay literal text; KaTeX is never asked.
MAX_FORMULAS = 2000  # Per document; the rest stay literal text.
FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
# A LaTeX command, sub- or superscript, or relation: a $...$ span needs one to count.
MATHLIKE = re.compile(r"\\[A-Za-z]+|[\^_=]")
QUOTE = re.compile(r"^(?:[ ]{0,3}>[ ]?)+")
# A blank line, or one with only quote markers, ends a paragraph and anything in it.
PARAGRAPH_END = re.compile(r"\n[ \t>]*\r?\n")


@dataclass(frozen=True)
class Formula:
    start: int  # Offsets of the whole span, delimiters included.
    end: int
    tex: str  # Between the delimiters.
    display: bool

    def source(self, text: str) -> str:
        return text[self.start : self.end]


def _escaped(text: str, index: int) -> bool:
    """Whether the character at `index` follows an odd run of backslashes."""
    count = 0
    while index - count - 1 >= 0 and text[index - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def code_ranges(text: str) -> list[tuple[int, int]]:
    """Fenced code blocks and `inline code` spans, where nothing is a formula."""
    ranges: list[tuple[int, int]] = []
    offset = 0
    fence = ""
    fence_start = 0
    for line in text.splitlines(keepends=True):
        match = FENCE.match(line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence):
                ranges.append((fence_start, offset + len(line)))
                fence = ""
        elif match:
            fence, fence_start = match[1], offset
        offset += len(line)
    if fence:
        ranges.append((fence_start, len(text)))
    fenced = list(ranges)
    index = 0
    while index < len(text):
        if text[index] != "`" or _inside(fenced, index):
            index += 1
            continue
        opener = index
        while index < len(text) and text[index] == "`":
            index += 1
        if _escaped(text, opener):
            index = opener + 1  # \` is a literal backtick; the rest of the run may open.
            continue
        width = index - opener
        close = index
        while True:
            close = text.find("`" * width, close)
            if close < 0:
                break
            end = close
            while end < len(text) and text[end] == "`":
                end += 1
            if end - close == width:
                break
            close = end
        # A code span ends at its paragraph: an unmatched run is literal backticks.
        if close >= 0 and not PARAGRAPH_END.search(text, index, close):
            ranges.append((opener, close + width))
            index = close + width
    return sorted(ranges)


def _inside(ranges: list[tuple[int, int]], index: int) -> bool:
    return any(start <= index < end for start, end in ranges)


def _closing(text: str, start: int, closer: str, multiline: bool) -> int:
    """Index of an unescaped `closer` after `start`, or -1; a blank line ends the search."""
    index = start
    while True:
        index = text.find(closer, index)
        if index < 0:
            return -1
        if PARAGRAPH_END.search(text, start, index) or (
            not multiline and "\n" in text[start:index]
        ):
            return -1
        if not _escaped(text, index):
            return index
        index += 1


def find_formulas(text: str) -> list[Formula]:
    """The formulas in `text`, in order, that are safe to typeset."""
    code = code_ranges(text)
    found: list[Formula] = []
    index = 0
    while index < len(text) and len(found) < MAX_FORMULAS:
        char = text[index]
        if char not in "\\$" or _inside(code, index) or _escaped(text, index):
            index += 1
            continue
        pair = text[index : index + 2]
        formula: Formula | None = None
        if pair in ("\\(", "\\["):
            closer = "\\)" if pair == "\\(" else "\\]"
            end = _closing(text, index + 2, closer, multiline=pair == "\\[")
            if end > index + 2:
                formula = Formula(index, end + 2, text[index + 2 : end], pair == "\\[")
        elif pair == "$$":
            end = _closing(text, index + 2, "$$", multiline=True)
            if end > index + 2:
                formula = Formula(index, end + 2, text[index + 2 : end], True)
        elif char == "$":
            formula = _dollar_formula(text, index)
        if (
            formula is not None
            and formula.tex.strip()
            and len(formula.tex) <= MAX_FORMULA_CHARS
            and not _inside(code, formula.end - 1)
        ):
            found.append(_unquoted(text, formula))
            index = formula.end
        else:
            index += 2 if pair in ("\\(", "\\[", "$$") else 1
    return found


def _unquoted(text: str, formula: Formula) -> Formula:
    """A formula over several lines of a blockquote, without the quote markers that
    start its later lines (they belong to the Markdown, not the LaTeX)."""
    if "\n" not in formula.tex:
        return formula
    line = text[text.rfind("\n", 0, formula.start) + 1 : formula.start]
    prefix = QUOTE.match(line)
    depth = prefix[0].count(">") if prefix else 0
    if not depth:
        return formula
    marker = re.compile(rf"^(?:[ ]{{0,3}}>[ ]?){{1,{depth}}}")
    first, *rest = formula.tex.split("\n")
    tex = "\n".join([first, *(marker.sub("", part, count=1) for part in rest)])
    return Formula(formula.start, formula.end, tex, formula.display)


def _dollar_formula(text: str, index: int) -> Formula | None:
    """$x^2$ counts; $5 and $10, a lone $ and $ x $ stay text."""
    following = text[index + 1 : index + 2]
    if not following or following.isspace() or following.isdigit() or following == "$":
        return None
    end = _closing(text, index + 1, "$", multiline=False)
    if end < 0:
        return None
    tex = text[index + 1 : end]
    after = text[end + 1 : end + 2]
    if tex[-1].isspace() or after.isdigit() or not MATHLIKE.search(tex):
        return None
    return Formula(index, end + 1, tex, False)


def has_formulas(text: str) -> bool:
    return bool(find_formulas(text))


ESCAPABLE = re.compile(r"\\([!-/:-@\[-`{-~])|\\(?=\r?\n)|&#9([13]);")


def _unescape(match: re.Match[str]) -> str:
    if match[2]:
        return "[" if match[2] == "1" else "]"
    return match[1] or ""


def without_escapes(text: str) -> str:
    """Markdown with its backslash escapes removed (`C:\\\\Users` -> `C:\\Users`,
    `\\[ref 3]` -> `[ref 3]`), as the text box shows it. Code and formulas keep every
    backslash."""
    kept = sorted([*code_ranges(text), *((f.start, f.end) for f in find_formulas(text))])
    parts: list[str] = []
    last = 0
    for start, end in kept:
        if start < last:
            continue
        parts.append(ESCAPABLE.sub(_unescape, text[last:start]))
        parts.append(text[start:end])
        last = end
    parts.append(ESCAPABLE.sub(_unescape, text[last:]))
    return "".join(parts)


@dataclass(frozen=True)
class Protected:
    """Text with each formula replaced by a placeholder word, and the way back."""

    text: str
    formulas: tuple[Formula, ...]
    sources: tuple[str, ...]  # Each formula as written, delimiters included.
    nonce: str

    def token(self, index: int) -> str:
        return f"MATH{self.nonce}N{index}E"

    def tokens(self) -> Iterator[tuple[int, str]]:
        for index in range(len(self.sources)):
            yield index, self.token(index)

    def restore(self, text: str, replace: Callable[[int], str] | None = None) -> str:
        """Put each formula back where its placeholder is (or `replace(index)`)."""
        pattern = re.compile(rf"MATH{self.nonce}N(\d+)E")

        def back(match: re.Match[str]) -> str:
            index = int(match[1])
            if not 0 <= index < len(self.sources):
                return match[0]
            return replace(index) if replace is not None else self.sources[index]

        return pattern.sub(back, text)


def protect(text: str, formulas: list[Formula] | None = None) -> Protected:
    """Swap each formula for a placeholder of letters and digits, which Markdown keeps
    as an ordinary word."""
    nonce = uuid.uuid4().hex[:10].upper()
    while nonce in text:
        nonce = uuid.uuid4().hex[:10].upper()
    found = find_formulas(text) if formulas is None else formulas
    parts: list[str] = []
    last = 0
    for index, formula in enumerate(found):
        parts.append(text[last : formula.start])
        parts.append(f"MATH{nonce}N{index}E")
        last = formula.end
    parts.append(text[last:])
    return Protected(
        "".join(parts),
        tuple(found),
        tuple(formula.source(text) for formula in found),
        nonce,
    )
