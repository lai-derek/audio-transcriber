from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FocusTarget:
    handle: int
    process_id: int
    application: str
    editable: bool
    password: bool = False
    elevated: bool = False
    identity: str = ""
    # The focused field's program file (such as msedgewebview2.exe inside new Outlook);
    # `application` is the foreground window's (olk.exe). Rules check both.
    focus_application: str = ""


@dataclass(frozen=True)
class InsertResult:
    inserted: bool
    fallback_text: str
    reason: str | None = None
