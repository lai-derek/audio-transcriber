from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .storage import atomic_json


@dataclass(frozen=True)
class DictionaryEntry:
    spoken: str
    written: str


class PersonalDictionary:
    def __init__(self, entries: list[DictionaryEntry] | None = None):
        self.entries = entries or []
        keys = [e.spoken.casefold() for e in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate or conflicting dictionary entries")

    def punctuation_pattern(self) -> re.Pattern[str] | None:
        phrases = [
            re.escape(entry.spoken)
            for entry in sorted(self.entries, key=lambda e: len(e.spoken), reverse=True)
            if re.search(r"[,.?!]", entry.spoken)
        ]
        return re.compile("|".join(phrases), re.IGNORECASE) if phrases else None

    def apply(self, text: str) -> tuple[str, tuple[str, ...]]:
        applied: list[str] = []
        for entry in sorted(self.entries, key=lambda e: len(e.spoken), reverse=True):
            # Look outside the phrase even when it starts or ends with punctuation.
            first = re.escape(entry.spoken[:1])
            last = re.escape(entry.spoken[-1:])
            text, count = re.subn(
                rf"(?<![\w{first}]){re.escape(entry.spoken)}(?![\w{last}])",
                entry.written,
                text,
                flags=re.IGNORECASE,
            )
            if count:
                applied.append(entry.spoken)
        return text, tuple(applied)

    def export(self, path: Path) -> None:
        atomic_json(path, {"schema_version": 1, "entries": [e.__dict__ for e in self.entries]})

    @classmethod
    def load(cls, path: Path) -> PersonalDictionary:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1 or not isinstance(data.get("entries"), list):
            raise ValueError("unsupported dictionary schema")
        return cls([DictionaryEntry(str(e["spoken"]), str(e["written"])) for e in data["entries"]])


SETTINGS_FILE = "words-and-snippets.json"
SNIPPET_RESULT = "dictation-snippet.txt"


def snippet_key(phrase: str) -> str:
    return " ".join(phrase.strip().rstrip(".!?…").casefold().split())


@dataclass(frozen=True)
class WordSettings:
    words: tuple[DictionaryEntry, ...] = ()
    snippets: tuple[DictionaryEntry, ...] = ()

    def __post_init__(self) -> None:
        for entries, label in ((self.words, "word"), (self.snippets, "snippet")):
            keys = set()
            for entry in entries:
                key = (
                    snippet_key(entry.spoken)
                    if label == "snippet"
                    else entry.spoken.strip().casefold()
                )
                if not key or not entry.written.strip():
                    raise ValueError(f"Every {label} needs a spoken phrase and written text.")
                if key in keys:
                    raise ValueError(f"Duplicate {label} phrase: {entry.spoken}")
                keys.add(key)

    @classmethod
    def load(cls, library: Path) -> WordSettings:
        try:
            data = json.loads((library / SETTINGS_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("Unsupported words and snippets settings.")

        def read(name: str) -> tuple[DictionaryEntry, ...]:
            items = data.get(name, [])
            if not isinstance(items, list):
                raise ValueError(f"Invalid {name} list.")
            entries = []
            for item in items:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("spoken"), str)
                    or not isinstance(item.get("written"), str)
                ):
                    raise ValueError(f"Invalid entry in {name}.")
                entries.append(DictionaryEntry(item["spoken"].strip(), item["written"]))
            return tuple(entries)

        return cls(read("entries"), read("snippets"))

    def save(self, library: Path) -> None:
        atomic_json(
            library / SETTINGS_FILE,
            {
                "schema_version": 1,
                "entries": [entry.__dict__ for entry in self.words],
                "snippets": [entry.__dict__ for entry in self.snippets],
            },
        )

    def dictionary(self) -> PersonalDictionary:
        # The existing dictionary uses regex replacement strings. UI text is literal.
        return PersonalDictionary(
            [DictionaryEntry(e.spoken.strip(), e.written.replace("\\", r"\\")) for e in self.words]
        )

    def expand_snippet(self, text: str) -> str | None:
        key = snippet_key(text)
        return next((e.written for e in self.snippets if snippet_key(e.spoken) == key), None)
