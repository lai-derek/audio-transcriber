"""Times for notes headings, found in the transcript by the words they share.

A notes block covers a few minutes of the recording and often several headings. Each
heading's section (the heading and its points) is matched to the transcript segments of
its block by shared content words and numbers, weighted by how rare they are in the
recording, with the headings kept in order: a heading never starts before the one above
it. A heading opening a block keeps the block's start. A heading whose words barely
appear where it lands gets no time of its own. The cutoff and its accuracy on saved
lectures are in docs/TESTED_DECISIONS.md.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence

from .formatting import ORDINALS, SCALES, SMALL, TENS, source_numbers
from .models import Segment

HEADINGS = re.compile(r"(?m)^#{1,6}[ \t][^\n]*")
SUPPORT = 0.3  # Below this a heading gets no time of its own (docs/TESTED_DECISIONS.md).
STOPWORDS = frozenset(
    """a about above after again against all also am an and any are aren as at be because
    been before being below between both but by can cannot could did do does doing don down
    during each few for from further had has have having he her here hers herself him
    himself his how i if in into is isn it its itself just let me more most my myself no nor
    not now of off on once only or other our ours ourselves out over own same she should so
    some such than that the their theirs them themselves then there these they this those
    through to too under until up very was we were what when where which while who whom why
    will with would you your yours yourself yourselves yeah yes okay ok oh um uh like really
    actually basically gonna wanna kind sort thing things stuff get got going go know think
    mean said say says right well lot way even still much many one ones us dont im example
    examples etc via per vs""".split()
) | frozenset((*SMALL, *TENS, *ORDINALS, *SCALES))  # Numbers are matched by value.


def content_words(text: str) -> set[str]:
    """Lowercase content words with plural and tense endings dropped, plus each number
    above ten (in digits or words) by value, so "24 million" finds "twenty four million"."""
    words = set()
    for word in re.findall(r"[a-z]+(?:'[a-z]+)?", text.casefold()):
        word = word.split("'")[0]
        if word in STOPWORDS or len(word) < 3:
            continue
        for ending in ("ings", "ing", "edly", "ed", "ies", "es", "s", "ly"):
            if word.endswith(ending) and len(word) - len(ending) >= 4:
                word = word[: -len(ending)]
                break
        words.add(word)
    words.update(f"#{value:g}" for value in source_numbers(text) if value > 10 or value % 1)
    return words


def weighted_words(
    source: Sequence[Segment],
) -> tuple[list[set[str]], Callable[[str], float]]:
    """Each segment's content words, and a word's weight: higher the rarer it is in the
    recording, from 0 to 1 for words it says."""
    spoken = [content_words(segment.text) for segment in source]
    counts = Counter(word for words in spoken for word in words)
    scale = math.log(1 + len(source)) or 1.0

    def weight(word: str) -> float:
        return math.log(1 + len(source) / counts.get(word, 0.5)) / scale

    return spoken, weight


def heading_times(blocks: Sequence[Segment], source: Sequence[Segment]) -> list[list[float | None]]:
    """For each notes block, the start time of each heading in its text (None when no
    passage supports it), from the source segments with their times."""
    spoken, weight = weighted_words(source)
    times: list[list[float | None]] = []
    previous_end = -math.inf
    for block in blocks:
        text = block.text.strip()
        headings = list(HEADINGS.finditer(text))
        valid = 0 <= block.start < block.end != math.inf
        # Older notes gave several blocks one shared time range; their opening heading
        # is placed like the others.
        anchored = valid and block.start >= previous_end - 0.01
        previous_end = max(previous_end, block.end)
        found: list[float | None] = [None] * len(headings)
        indexes = [
            index
            for index, segment in enumerate(source)
            if block.start <= (segment.start + segment.end) / 2 < block.end
        ]
        opens = bool(headings) and anchored and headings[0].start() == 0
        if opens:
            found[0] = block.start
        if not valid or not indexes or len(headings) <= opens:
            times.append(found)
            continue
        sections = [
            content_words(text[match.start() : later])
            for match, later in zip(
                headings, [*(match.start() for match in headings[1:]), len(text)], strict=True
            )
        ]
        if not opens:  # Text before the first heading takes the block's opening.
            sections.insert(0, content_words(text[: headings[0].start()]))
        placed = align(sections, [spoken[index] for index in indexes], weight)
        for heading, (position, support) in enumerate(placed[len(placed) - len(headings) :]):
            if found[heading] is None and support >= SUPPORT:
                found[heading] = source[indexes[position]].start
        times.append(found)
    return times


def align(
    sections: list[set[str]], segments: list[set[str]], weight: Callable[[str], float]
) -> list[tuple[int, float]]:
    """Where each section starts among the segments (the first at 0), in order, and how
    well its first few segments support it.

    Each segment goes to one section, in order, maximising how well the sections match
    their segments; a section's words often come just after its start, so each segment
    also counts the next one's match.
    """
    norms = [math.sqrt(sum(weight(word) ** 2 for word in words)) or 1.0 for words in sections]
    match = [
        [round(sum(weight(word) ** 2 for word in words & said) / norm, 9) for said in segments]
        for words, norm in zip(sections, norms, strict=True)
    ]
    count = len(segments)
    score = [
        [row[j] + (row[j + 1] if j + 1 < count else 0.0) for j in range(count)] for row in match
    ]
    total = [[-math.inf] * count for _ in sections]
    came = [[0] * count for _ in sections]
    total[0][0] = score[0][0]
    for j in range(1, count):
        best, chosen = -math.inf, 0
        for k in range(len(sections)):
            if total[k][j - 1] > best:  # On a tie the earlier section keeps the segment.
                best, chosen = total[k][j - 1], k
            total[k][j] = score[k][j] + best
            came[k][j] = chosen
    section = max(range(len(sections)), key=lambda k: (total[k][-1], k))
    owner = [0] * count
    for j in range(count - 1, -1, -1):
        owner[j] = section
        section = came[section][j]
    starts: dict[int, int] = {}
    for j, k in enumerate(owner):
        starts.setdefault(k, j)
    for k in range(len(sections) - 1, -1, -1):
        starts.setdefault(k, starts.get(k + 1, count))  # An empty section: where the next starts.
    placed = []
    for k in range(len(sections)):
        first = min(starts[k], count - 1)
        support = sum(match[k][first : first + 4])
        # One segment earlier catches the lead-in ("Moving on to...") before the words.
        position = 0 if k == 0 else min(max(starts[k - 1], first - 1), count - 1)
        placed.append((position, support))
    return placed
