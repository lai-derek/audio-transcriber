"""Transcript exports: versioned JSON, Markdown, plain text, and SRT."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from .formatting import strip_play_links
from .math_text import without_escapes
from .models import SCHEMA_VERSION, Transcript
from .storage import atomic_write
from .summary import summary_review_message

FORMATS = {"json", "markdown", "text", "srt"}
LAYERS = {"raw", "balanced", "edited", "ai", "summary", "formatted"}


class ExportError(Exception):
    pass


def plain_text(transcript: Transcript) -> str:
    if isinstance(transcript.transformation, dict) and transcript.transformation:
        return "\n\n".join(s.text.strip() for s in transcript.segments if s.text.strip()) + "\n"
    return transcript.text + "\n"


def markdown(transcript: Transcript, title: str) -> str:
    lines = [f"# {title}", "", f"Layer: {transcript.provenance.model}", ""]
    lines.extend(f"- [{_stamp(s.start)}] {s.text}" for s in transcript.segments)
    return "\n".join(lines) + "\n"


def srt(transcript: Transcript) -> str:
    blocks = [
        f"{i}\n{_srt_stamp(s.start)} --> {_srt_stamp(s.end)}\n"
        + "\n".join(line.strip() for line in s.text.splitlines() if line.strip())
        for i, s in enumerate((s for s in transcript.segments if s.text.strip()), 1)
    ]
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def validate_srt(content: str) -> None:
    """Reject malformed cue numbering or timestamps before anything is published."""
    blocks = [b for b in content.strip().split("\n\n") if b]
    previous_start = -1.0
    for expected_index, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if len(lines) < 2 or lines[0].strip() != str(expected_index):
            raise ExportError(f"SRT cue {expected_index} has invalid sequence numbering")
        timing = lines[1]
        if " --> " not in timing:
            raise ExportError(f"SRT cue {expected_index} has no timing arrow")
        start_text, end_text = timing.split(" --> ", 1)
        start = _parse_srt_stamp(start_text)
        end = _parse_srt_stamp(end_text)
        if start is None or end is None:
            raise ExportError(f"SRT cue {expected_index} has malformed timestamps")
        if end < start or start < previous_start:
            raise ExportError(f"SRT cue {expected_index} is out of order")
        previous_start = start


def structured_json(transcript: Transcript, layer: str) -> str:
    value = {
        "schema_version": SCHEMA_VERSION,
        "layer": layer,
        "created_at": transcript.created_at,
        "provenance": asdict(transcript.provenance),
        "segments": [asdict(segment) for segment in transcript.segments],
    }
    if isinstance(transcript.transformation, dict) and transcript.transformation:
        value["transformation"] = transcript.transformation
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def render(transcript: Transcript, layer: str, fmt: str, title: str) -> str:
    if layer not in LAYERS:
        raise ExportError(f"unknown transcript layer '{layer}'")
    if layer in ("summary", "formatted") and fmt == "srt":
        raise ExportError(
            "summaries and formatted documents are not subtitles; choose text, markdown, or json"
        )
    if fmt == "json":
        return structured_json(transcript, layer)
    review = summary_review_message(transcript) if layer == "summary" else ""
    if fmt == "markdown":
        header = (
            f"# {title}\n\n"
            f"- layer: {layer}\n"
            f"- model: {transcript.provenance.model}\n"
            f"- actual device: {transcript.provenance.actual_device}\n"
        )
        if isinstance(transcript.transformation, dict) and transcript.transformation:
            header += "- timing: source blocks; AI words are not individually aligned\n"
        if review:
            header += f"\n> **{review}**\n"
        if isinstance(transcript.transformation, dict) and transcript.transformation:
            body = "\n\n".join(s.text for s in transcript.segments)
        else:
            body = "\n".join(
                f"- [{_stamp(s.start)}] {s.text}{' (uncertain)' if s.uncertain else ''}"
                for s in transcript.segments
            )
        return header + "\n" + body + "\n"
    if fmt == "text":
        return (f"{review}\n\n" if review else "") + plain_text(transcript)
    if fmt == "srt":
        content = srt(transcript)
        validate_srt(content)
        return content
    raise ExportError(f"unknown export format '{fmt}'")


def write_export(
    store: Any,
    session_id: str,
    layer: str,
    fmt: str,
    overwrite: bool = False,
    out_path: Path | None = None,
    use_user_copy: bool = True,
) -> Path:
    """Deterministic, atomic export; existing files are never silently replaced.

    When the user has their own copy of an AI version, the export is that copy
    (what the app shows), unless use_user_copy is False.
    """
    content = prepare_export(store, session_id, layer, fmt, use_user_copy=use_user_copy)
    return _publish(store, session_id, layer, fmt, content, overwrite, out_path)


def prepare_export(
    store: Any,
    session_id: str,
    layer: str,
    fmt: str,
    *,
    use_user_copy: bool = True,
    based_on_revision: str | None | Literal[False] = False,
) -> str:
    """Freeze the selected version before a save dialog can yield to other events. A
    user copy is the one typed on the current AI version, or on `based_on_revision`
    (an earlier AI version whose copy the window shows)."""
    revision = None
    if layer == "edited":
        from .editing import load_revision

        revision = load_revision(store, session_id)
        transcript = revision.transcript
    else:
        transcript = store.load_transcript(session_id, layer)
    if use_user_copy and layer in ("ai", "formatted", "summary"):
        from .versions import load_user_text

        revision_id = (
            transcript.transformation.get("revision_id")
            if isinstance(transcript.transformation, dict)
            else None
        )
        if based_on_revision is not False:
            revision_id = based_on_revision
        user = load_user_text(store, session_id, layer, based_on_revision=revision_id)
        if user is not None:
            return render_user_copy(store, session_id, layer, fmt, user)
    session = store.load_session(session_id)
    content = render(transcript, layer, fmt, session.title)
    if revision is not None and fmt == "json":
        payload = json.loads(content)
        payload["edit_provenance"] = {
            "author": "user",
            "operation": "manual-segment-edit",
            "revision": revision.revision,
            "parent": revision.parent,
            "base_layer": revision.base_layer,
            "base_sha256": revision.base_sha256,
            "changed_segment": revision.changed_segment,
        }
        content = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return content


def render_user_copy(store: Any, session_id: str, layer: str, fmt: str, user: Any) -> str:
    """The user's whole-document copy, marked as edited by the user."""
    if fmt == "srt":
        raise ExportError(
            "your edited copy has no timing for subtitles; choose text, markdown, or json"
        )
    if fmt not in FORMATS:
        raise ExportError(f"unknown export format '{fmt}'")
    # Exports match exports of the AI version: the app's play links are dropped. Text
    # and JSON hold the text as the app shows it: Notes and Summary are Markdown, shown
    # without its backslash escapes; the Transcript copy is plain text, kept as saved.
    markdown_text = strip_play_links(str(user.text))
    shown = without_escapes(markdown_text) if layer in ("formatted", "summary") else markdown_text
    text = markdown_text.strip() + "\n"
    if fmt == "text":
        return shown.strip() + "\n"
    if fmt == "markdown":
        title = str(store.load_session(session_id).title)
        return f"# {title}\n\n- layer: {layer}\n- edited by the user\n\n{text}"
    ai_provenance = None
    try:
        ai_provenance = asdict(store.load_transcript(session_id, layer).provenance)
    except FileNotFoundError:
        pass
    value = {
        "schema_version": SCHEMA_VERSION,
        "layer": layer,
        "created_at": user.created_at,
        "text": shown,
        "edit_provenance": {
            "author": "user",
            "operation": "whole-document-edit",
            "revision": user.revision_id,
            "based_on_revision": user.based_on_revision,
            "ai_provenance": ai_provenance,
        },
    }
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _publish(
    store: Any,
    session_id: str,
    layer: str,
    fmt: str,
    content: str,
    overwrite: bool,
    out_path: Path | None,
) -> Path:
    extension = {"markdown": "md"}.get(fmt, fmt)
    destination = out_path or store.exports_dir(session_id) / f"{session_id}.{layer}.{extension}"
    if destination.exists() and not overwrite:
        raise ExportError(f"export already exists: {destination.name}; pass --overwrite to replace")
    atomic_write(destination, content.encode("utf-8"))
    return destination


def _stamp(seconds: float) -> str:
    minutes, second = divmod(int(seconds), 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{second:02}"


def _srt_stamp(seconds: float) -> str:
    whole, millis = divmod(round(seconds * 1000), 1000)
    return f"{_stamp(whole)},{millis:03}"


def _parse_srt_stamp(text: str) -> float | None:
    parts = text.strip().split(",")
    if len(parts) != 2 or not parts[1].isdigit() or len(parts[1]) != 3:
        return None
    clock = parts[0].split(":")
    if len(clock) != 3 or not all(c.isdigit() and len(c) == 2 for c in clock):
        return None
    hours, minutes, secs = (int(c) for c in clock)
    return hours * 3600 + minutes * 60 + secs + int(parts[1]) / 1000.0
