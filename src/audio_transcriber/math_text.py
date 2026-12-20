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


def _code_ranges(text: str) -> list[tuple[int, int]]:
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
    for match in re.finditer(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", text, re.DOTALL):
        if "\n\n" not in match[2]:
            ranges.append((match.start(), match.end()))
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
        blank = text.find("\n\n", start, index)
        if blank >= 0 or (not multiline and "\n" in text[start:index]):
            return -1
        if not _escaped(text, index):
            return index
        index += 1


def find_formulas(text: str) -> list[Formula]:
    """The formulas in `text`, in order, that are safe to typeset."""
    code = _code_ranges(text)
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
            found.append(formula)
            index = formula.end
        else:
            index += 2 if pair in ("\\(", "\\[", "$$") else 1
    return found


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
