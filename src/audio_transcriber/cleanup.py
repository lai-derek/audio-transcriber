from __future__ import annotations

import re

FILLERS = re.compile(r"\b(?:um+|uh+|erm|you know)\b[,.]?\s*", re.IGNORECASE)
REPETITION = re.compile(r"\b([\w'-]+)(?:\s+\1\b)+", re.IGNORECASE)


def deterministic_cleanup(
    text: str, *, preserve_punctuation_in: re.Pattern[str] | None = None
) -> str:
    text = text.strip()
    text = FILLERS.sub("", text)
    text = REPETITION.sub(r"\1", text)
    # Context-dependent self-corrections belong to the AI dictation mode.
    # The rule layer retains their source wording and ordinary technical words.
    text = re.sub(r"[ \t]+", " ", text)
    if preserve_punctuation_in is None:
        text = re.sub(r"\s+([,.?!])", r"\1", text)
        text = re.sub(r"([,.?!])(?=\w)", r"\1 ", text)
    else:
        # Keep configured phrases recognizable until the dictionary applies whole-token rules.
        protected = {
            index
            for match in preserve_punctuation_in.finditer(text)
            for index in range(match.start(), match.end())
        }

        def space_punctuation(match: re.Match[str]) -> str:
            if match.start(1) in protected:
                return match[0]
            return match[1] + (" " if match["joined"] is not None else "")

        text = re.sub(r"\s*([,.?!])(?P<joined>(?=\w))?", space_punctuation, text)
    text = text.strip()
    if text:
        text = text[0].upper() + text[1:]
        if text[-1] not in ".?!\u201d":
            text += "."
    return text
