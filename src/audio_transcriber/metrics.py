from __future__ import annotations

import re

# Scored text is normalized the same way on both sides, so a model is not charged
# for punctuation, capitals, or writing "42" where the reference says "forty-two".
NORMALIZATION = (
    "casefold; markup and punctuation removed; hyphens split words; digits, decimals, "
    "ordinals, years, percent, and dollar amounts written out; okay as ok; fillers "
    "(um, uh, hmm, ...) dropped"
)
FILLERS = frozenset({"um", "uh", "umm", "uhh", "hmm", "mm", "mhm", "ah", "er", "erm", "eh"})
ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
ORDINALS = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}


def _distance(left: list[str], right: list[str]) -> int:
    row = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        next_row = [i]
        for j, b in enumerate(right, 1):
            next_row.append(min(next_row[-1] + 1, row[j] + 1, row[j - 1] + (a != b)))
        row = next_row
    return row[-1]


def wer(reference: str, hypothesis: str) -> float:
    """Strict word error rate: casefolded, punctuation and number forms count."""
    words = reference.casefold().split()
    return _distance(words, hypothesis.casefold().split()) / max(1, len(words))


def cer(reference: str, hypothesis: str) -> float:
    chars = list(reference.casefold())
    return _distance(chars, list(hypothesis.casefold())) / max(1, len(chars))


def _number(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + _number(n % 100))
    for value, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= value:
            rest = n % value
            return _number(n // value) + " " + name + ("" if rest == 0 else " " + _number(rest))
    return str(n)


def _year(n: int) -> str:
    if 1100 <= n <= 1999 and n % 100:
        tail = n % 100
        return _number(n // 100) + " " + ("oh " + ONES[tail] if tail < 10 else _number(tail))
    return _number(n)


def _ordinal(n: int) -> str:
    parts = _number(n).split()
    last = parts[-1]
    parts[-1] = ORDINALS.get(last, last[:-1] + "ieth" if last.endswith("y") else last + "th")
    return " ".join(parts)


def _decade(n: int) -> str:
    spoken = _year(n)
    return spoken[:-1] + "ies" if spoken.endswith("y") else spoken + "s"


def normalized_words(text: str) -> list[str]:
    """Words for scoring; see NORMALIZATION. Years 1100-1999 read as "nineteen ninety"."""
    t = text.casefold().replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"<[^>]*>", " ", t)
    while re.search(r"(\d),(\d{3})", t):
        t = re.sub(r"(\d),(\d{3})", r"\1\2", t)
    t = re.sub(r"\$(\d+(?:\.\d+)?)", r"\1 dollars", t)
    t = t.replace("%", " percent ").replace("&", " and ").replace("+", " plus ")
    t = re.sub(r"\b(\d{4})s\b", lambda m: _decade(int(m[1])), t)
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: _ordinal(int(m[1])), t)
    t = re.sub(
        r"\b(\d+)\.(\d+)\b",
        lambda m: _number(int(m[1])) + " point " + " ".join(ONES[int(d)] for d in m[2]),
        t,
    )
    t = re.sub(r"\b(1[1-9]\d\d)\b", lambda m: _year(int(m[1])), t)
    t = re.sub(r"\b\d+\b", lambda m: _number(int(m[0])) if len(m[0]) < 13 else m[0], t)
    t = re.sub(r"[-/_]", " ", t)
    t = re.sub(r"[^\w\s']", " ", t)
    t = re.sub(r"(?<!\w)'|'(?!\w)", " ", t)
    t = t.replace("okay", "ok")
    return [word for word in t.split() if word not in FILLERS]


def word_edits(reference: str, hypothesis: str) -> tuple[int, int]:
    """(word edits, reference words) after normalization, for pooling across cases."""
    words = normalized_words(reference)
    return _distance(words, normalized_words(hypothesis)), len(words)
