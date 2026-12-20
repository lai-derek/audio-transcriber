"""Choosing saved AI results and planning background runs for the lecture window.

Versions the user might pick next are prepared in the background for imported
lectures, so picking one later shows a saved result instead of waiting for the
model. By default these are the other note and summary styles of the cleanup
shown; Settings can add the other cleanup levels or leave styles out. Lookups go
through `versions.saved_results`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from .acquisition import MANIFEST
from .ai_cleanup import STYLES as LEVELS
from .ai_cleanup import CleanupError
from .storage import SessionStore
from .summary import relayout_summary
from .versions import SavedResult, saved_results

FORMATS = ("prose", "mixed", "structured")
# Background order: the default style first, then the others (user's order).
BACKGROUND_STYLES = ("mixed", "prose", "structured")
# What background preparation makes, and the default for each (Settings menu).
PREPARE = {"notes": True, "levels": False}


def current_info(store: SessionStore, session_id: str, layer: str) -> dict[str, Any]:
    """The transformation record of the version shown for `layer` (empty if none)."""
    path = store.session_dir(session_id) / f"{layer}-transcript.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    value = payload.get("transformation") if isinstance(payload, dict) else None
    return value if isinstance(value, dict) else {}


def usable(result: SavedResult) -> bool:
    return result.current_prompt and result.source_available


def matches_model(result: SavedResult, model: str) -> bool:
    spec = MANIFEST.get(model)
    return spec is None or (result.model == model and result.model_revision == spec.revision)


def find_cleanup(
    results: list[SavedResult],
    level: str,
    mode: str,
    edit: str | None = None,
    *,
    source: str | None = None,
    model: str = "",
) -> SavedResult | None:
    """The newest usable cleanup at `level`; `results` comes from saved_results(..., "ai")."""
    matches = [
        r
        for r in results
        if r.style == level
        and r.mode == mode
        and r.source_revision_id == edit
        and (source is None or r.source_layer == source)
        and usable(r)
        and matches_model(r, model)
    ]
    return next((r for r in matches if r.is_current), matches[0] if matches else None)


def find_derived(
    results: list[SavedResult],
    ai_revision: str | None,
    style: str | None = None,
    source: str = "ai",
    *,
    model: str = "",
    any_prompt: bool = False,
) -> SavedResult | None:
    """Find the newest result matching the source layer, revision and requested style.
    With `any_prompt`, a result made with an earlier prompt still counts."""
    matches = []
    for result in results:
        # Summaries made before styles existed were outlines (structured).
        if style is not None and (result.style or "structured") != style:
            continue
        if not (result.source_available if any_prompt else usable(result)):
            continue
        uses_model = (result.layer, result.style) != ("formatted", "prose")
        if (
            result.source_layer == source
            and result.source_revision_id == ai_revision
            and (not uses_model or matches_model(result, model))
        ):
            matches.append(result)
    return next((r for r in matches if r.is_current), matches[0] if matches else None)


def made_after(result: SavedResult, since: datetime | None) -> bool:
    """Whether a result is newer than `since` (a Redo); history mixes UTC and local times."""
    if since is None:
        return True
    try:
        made = datetime.fromisoformat(result.created_at)
    except ValueError:
        return False
    if made.tzinfo is None:
        made = made.replace(tzinfo=UTC)
    return made >= since


def reuse_summary_layout(
    store: SessionStore,
    session_id: str,
    ai_revision: str | None,
    style: str,
    source: str = "ai",
    *,
    model: str = "",
    since: datetime | None = None,
) -> SavedResult | None:
    """Find or lay out an existing summary in `style` without asking the model again.

    The source, prompt and model must match. `since` limits reuse to results after Redo.
    """
    style = style or "structured"
    results = [r for r in saved_results(store, session_id, "summary") if made_after(r, since)]
    if existing := find_derived(results, ai_revision, style, source, model=model):
        return existing
    for result in results:
        if (
            result.style
            and result.source_layer == source
            and result.source_revision_id == ai_revision
            and usable(result)
            and matches_model(result, model)
        ):
            try:
                revision = relayout_summary(store, session_id, result.revision_id, style)
            except CleanupError, OSError, ValueError, KeyError, TypeError:
                continue  # Try an older sibling; otherwise the model makes it.
            return next(
                (
                    r
                    for r in saved_results(store, session_id, "summary")
                    if r.revision_id == revision
                ),
                None,
            )
    return None


def reuse_summary_job(
    store: SessionStore,
    arguments: list[str],
    model: str,
    since: datetime | None = None,
) -> bool:
    """Whether a queued `summarize` job was met by laying out a sibling summary."""
    if arguments[0] != "summarize":
        return False

    def option(name: str, default: str | None = None) -> str | None:
        return arguments[arguments.index(name) + 1] if name in arguments[:-1] else default

    return (
        reuse_summary_layout(
            store,
            arguments[1],
            option("--source-revision"),
            option("--style", "structured") or "structured",
            option("--source", "ai") or "ai",
            model=option("--model", model) or model,
            since=since,
        )
        is not None
    )


def background_plan(
    store: SessionStore,
    session_id: str,
    model: str,
    default_format: str,
    since: datetime | None = None,
    notes: bool = True,
    levels: bool = True,
) -> list[list[str]]:
    """Worker arguments for the versions not saved yet, most likely picks first: the
    current cleanup's note styles and its summary, then (with `levels`) the other
    cleanup levels with their note styles and summary. With `since` (after Redo), older
    results count as missing. A version made with an earlier prompt is never remade in
    the background: only Redo, or picking it again, asks the model for a new one."""
    current = current_info(store, session_id, "ai")
    revision, mode = current.get("revision_id"), current.get("mode")
    if not revision or not mode:
        return []  # Without a cleanup there is nothing to vary.
    want_notes = notes
    cleanups = [r for r in saved_results(store, session_id, "ai") if made_after(r, since)]
    made_notes = [r for r in saved_results(store, session_id, "formatted") if made_after(r, since)]
    made_summaries = [
        r for r in saved_results(store, session_id, "summary") if made_after(r, since)
    ]

    def derived_from(ai_revision: str) -> list[list[str]]:
        # Each style's notes in the background order; the one summary after the first.
        jobs: list[list[str]] = []
        for style in BACKGROUND_STYLES:
            if (
                want_notes
                and find_derived(made_notes, ai_revision, style, model=model, any_prompt=True)
                is None
            ):
                jobs.append(
                    [
                        "format",
                        session_id,
                        "--source",
                        "ai",
                        "--style",
                        style,
                        "--source-revision",
                        ai_revision,
                        "--model",
                        model,
                        "--save-only",
                    ]
                )
            if (
                style == BACKGROUND_STYLES[0]
                and find_derived(made_summaries, ai_revision, model=model, any_prompt=True) is None
            ):
                jobs.append(
                    [
                        "summarize",
                        session_id,
                        "--style",
                        style,
                        "--source-revision",
                        ai_revision,
                        "--model",
                        model,
                        "--save-only",
                    ]
                )
        return jobs

    jobs = derived_from(str(revision))
    for level in LEVELS if levels else ():
        if level == current.get("style"):
            continue
        edit = current.get("source_revision_id")
        saved = find_cleanup(
            cleanups, level, mode, edit, source=current.get("source_layer"), model=model
        )
        if saved is None:
            # Its note styles and summary are planned once this cleanup is saved.
            jobs.append(
                [
                    "cleanup",
                    session_id,
                    "--model",
                    model,
                    "--mode",
                    mode,
                    "--style",
                    level,
                    "--formatting",
                    default_format,
                    "--summary",
                    "off",
                    "--save-only",
                    *(["--edited-revision", edit] if edit else []),
                ]
            )
        else:
            jobs += derived_from(saved.revision_id)
    return jobs
