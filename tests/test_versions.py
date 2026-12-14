"""Saved results, background (save-only) runs, and the user's own copies."""

import json

import pytest

from audio_transcriber.ai_cleanup import DEFAULT_MODEL, CleanupError, cleanup_session
from audio_transcriber.cli import main
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.export import ExportError, write_export
from audio_transcriber.formatting import format_session
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore, atomic_json, sha256_file
from audio_transcriber.versions import (
    UserTextConflict,
    discard_user_text,
    load_user_text,
    save_user_text,
    saved_results,
    use_saved,
)


@pytest.fixture
def ready(tmp_path, three_second_wav):
    store = SessionStore(tmp_path / "library")
    session = BatchRunner(
        store,
        lambda _: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    return store, session


class Fixture:
    device = "CPU"

    def generate(self, text, mode, style):
        if mode == "format":
            return f"- {style}: {text}"
        return f"{style}: {text.capitalize()}."


def clean(store, session, style, publish=True):
    return cleanup_session(
        store, session.id, Fixture(), DEFAULT_MODEL, "CPU", "lecture", style, publish=publish
    )


def revision(path):
    return json.loads(path.read_text(encoding="utf-8"))["transformation"]["revision_id"]


def test_save_only_keeps_the_current_version_and_can_be_used_later(ready):
    store, session = ready
    current = clean(store, session, "medium")
    before = sha256_file(current)
    heavy = revision(clean(store, session, "heavy", publish=False))
    assert sha256_file(current) == before  # The background run replaced nothing.
    results = {r.style: r for r in saved_results(store, session.id, "ai")}
    assert results["medium"].is_current and not results["heavy"].is_current
    assert all(r.current_prompt and r.source_available for r in results.values())
    use_saved(store, session.id, "ai", heavy)
    assert store.load_transcript(session.id, "ai").text.startswith("heavy:")
    assert {r.style: r.is_current for r in saved_results(store, session.id, "ai")} == {
        "medium": False,
        "heavy": True,
    }


def test_notes_from_a_saved_cleanup_record_which_cleanup_they_came_from(ready):
    store, session = ready
    medium = revision(clean(store, session, "medium"))
    heavy = revision(clean(store, session, "heavy", publish=False))
    format_session(store, session.id, "mixed", "ai", Fixture(), DEFAULT_MODEL)
    path = format_session(
        store,
        session.id,
        "mixed",
        "ai",
        Fixture(),
        DEFAULT_MODEL,
        publish=False,
        source_revision=heavy,
    )
    assert "heavy:" in json.loads(path.read_text(encoding="utf-8"))["segments"][0]["text"]
    sources = {r.source_revision_id for r in saved_results(store, session.id, "formatted")}
    assert sources == {medium, heavy}
    with pytest.raises(CleanupError):
        format_session(store, session.id, "mixed", "raw", Fixture(), source_revision=heavy)


def test_cli_save_only_chain_formats_and_summarizes_the_new_cleanup(ready, monkeypatch, capsys):
    store, session = ready
    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *a: Fixture())
    common = ["--data-dir", str(store.data_dir)]
    assert main(common + ["cleanup", session.id, "--style", "medium", "--summary", "off"]) == 0
    current = store.load_transcript(session.id, "ai").text
    args = ["cleanup", session.id, "--style", "heavy", "--formatting", "mixed", "--save-only"]
    assert main(common + args) == 0
    out = capsys.readouterr().out
    saved = dict(
        line.removeprefix("saved_revision: ").split(" ", 1)
        for line in out.splitlines()
        if line.startswith("saved_revision: ")
    )
    assert set(saved) == {"ai", "formatted", "summary"}
    assert store.load_transcript(session.id, "ai").text == current  # Nothing replaced.
    notes = {r.revision_id: r for r in saved_results(store, session.id, "formatted")}
    assert notes[saved["formatted"]].source_revision_id == saved["ai"]
    summaries = {r.revision_id: r for r in saved_results(store, session.id, "summary")}
    assert summaries[saved["summary"]].source_revision_id == saved["ai"]


def test_user_copy_is_kept_beside_the_ai_version_and_exported(ready):
    store, session = ready
    clean(store, session, "medium")
    ai_text = store.load_transcript(session.id, "ai").text
    first = save_user_text(store, session.id, "ai", "My own wording.", None)
    assert (
        first.based_on_revision
        == store.load_transcript(session.id, "ai").transformation["revision_id"]
    )
    with pytest.raises(UserTextConflict):
        save_user_text(store, session.id, "ai", "Stale edit.", None)
    second = save_user_text(store, session.id, "ai", "My own wording, again.", first.revision_id)
    assert load_user_text(store, session.id, "ai") == second
    assert store.load_transcript(session.id, "ai").text == ai_text  # AI output untouched.
    text = write_export(store, session.id, "ai", "text").read_text(encoding="utf-8")
    assert text == "My own wording, again.\n"
    exported = json.loads(write_export(store, session.id, "ai", "json").read_text("utf-8"))
    assert exported["edit_provenance"]["author"] == "user"
    with pytest.raises(ExportError, match="no timing"):
        write_export(store, session.id, "ai", "srt")
    discard_user_text(store, session.id, "ai")
    assert load_user_text(store, session.id, "ai") is None
    srt = write_export(store, session.id, "ai", "srt").read_text(encoding="utf-8")
    assert "-->" in srt
    history = store.session_dir(session.id) / "ai-user-history"
    assert len(list(history.glob("*.json"))) == 2  # Discarded copies stay recoverable.


@pytest.mark.parametrize("layer", ["ai", "formatted", "summary"])
def test_export_uses_edits_only_for_the_selected_version(ready, layer):
    store, session = ready
    source = clean(store, session, "medium")
    path = store.session_dir(session.id) / f"{layer}-transcript.json"
    original = json.loads(source.read_text(encoding="utf-8"))
    atomic_json(path, original)
    copy = save_user_text(store, session.id, layer, "My medium-version edits.", None)
    assert write_export(store, session.id, layer, "text").read_text("utf-8") == copy.text + "\n"

    other = json.loads(source.read_text(encoding="utf-8"))
    other["transformation"]["revision_id"] = "another-version"
    other["segments"][0]["text"] = "The newly selected version."
    atomic_json(path, other)
    exported = write_export(store, session.id, layer, "text", overwrite=True).read_text("utf-8")
    assert exported.strip() == store.load_transcript(session.id, layer).text
    assert copy.text not in exported
    # Switching back restores the edited copy, which was never deleted.
    atomic_json(path, original)
    assert load_user_text(store, session.id, layer) == copy
    assert (
        write_export(store, session.id, layer, "text", overwrite=True).read_text("utf-8")
        == copy.text + "\n"
    )


@pytest.mark.parametrize("undo_latest", [True, False])
def test_undo_only_discards_one_versions_edits(ready, undo_latest):
    store, session = ready
    sid = session.id
    first = save_user_text(store, sid, "formatted", "Lecture edits", None, based_on_revision="a")
    second = save_user_text(store, sid, "formatted", "Dictation edits", None, based_on_revision="b")
    with pytest.raises(UserTextConflict):
        save_user_text(store, sid, "formatted", "Stale edits", None, based_on_revision="a")

    if undo_latest:
        discard_user_text(store, sid, "formatted")
        kept, discarded = first, second
    else:
        discard_user_text(store, sid, "formatted", expected_revision=first.revision_id)
        kept, discarded = second, first

    assert load_user_text(store, sid, "formatted") == kept
    assert (
        load_user_text(store, sid, "formatted", based_on_revision=discarded.based_on_revision)
        is None
    )
    with pytest.raises(UserTextConflict):
        discard_user_text(store, sid, "formatted", expected_revision=discarded.revision_id)
    assert load_user_text(store, sid, "formatted") == kept


@pytest.mark.parametrize(
    "damage",
    [
        "{",
        "[]",
        "null",
        "[" * 100_000,
        {"transformation": None},
        {"transformation": "x"},
        {"segments": None},
        {"segments": [{"start": 0, "end": 1, "text": None}]},
        {"provenance": {}},
        ("created_at", None),
        ("created_at", 5),
        ("style", 5),
        ("mode", []),
        ("source_layer", "../../other"),
        ("source_layer", None),
        ("source_sha256", 5),
        ("source_revision_id", "../../other"),
        ("source_revision_id", 5),
        ("prompt_version", None),
    ],
    ids=range(19),
)
def test_damaged_history_record_is_skipped_and_never_used(ready, damage):
    store, session = ready
    current = clean(store, session, "medium")
    good = revision(current)
    history = store.session_dir(session.id) / "ai-cleanup-history"
    value = json.loads(current.read_text(encoding="utf-8"))
    if isinstance(damage, tuple):
        value["transformation"][damage[0]] = damage[1]
    elif isinstance(damage, dict):
        value |= damage
    text = damage if isinstance(damage, str) else json.dumps(value)
    (history / "damaged.json").write_text(text, encoding="utf-8")
    before = current.read_bytes()
    assert [r.revision_id for r in saved_results(store, session.id, "ai")] == [good]
    with pytest.raises(CleanupError):
        use_saved(store, session.id, "ai", "damaged")
    assert current.read_bytes() == before
    use_saved(store, session.id, "ai", good)


def test_older_history_record_without_optional_fields_is_still_used(ready):
    store, session = ready
    current = clean(store, session, "medium")
    value = json.loads(current.read_text(encoding="utf-8"))
    for key in ("style", "mode", "created_at", "prompt_version", "source_revision_id"):
        value["transformation"].pop(key, None)
    for segment in value["segments"]:
        del segment["confidence"], segment["uncertain"]
    older = store.session_dir(session.id) / "ai-cleanup-history" / "older.json"
    atomic_json(older, value)
    [result] = [r for r in saved_results(store, session.id, "ai") if r.revision_id == "older"]
    assert result.style is None and result.created_at == "" and result.source_available
    use_saved(store, session.id, "ai", "older")
    assert current.read_bytes() == older.read_bytes()


def test_one_unreadable_file_does_not_hide_the_other_results(ready, monkeypatch):
    store, session = ready
    clean(store, session, "medium")
    heavy = revision(clean(store, session, "heavy"))
    notes = revision(format_session(store, session.id, "mixed", "ai", Fixture(), DEFAULT_MODEL))
    path = store.session_dir(session.id) / "formatting-history" / f"{notes}.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    del value["transformation"]["source_revision_id"]  # Recorded before this field existed.
    atomic_json(path, value)
    (store.session_dir(session.id) / "ai-cleanup-history" / "gone.json").touch()

    def unreadable(file):
        if file.name in ("gone.json", "formatted-transcript.json"):
            raise PermissionError(13, "in use by another process")
        return sha256_file(file)

    monkeypatch.setattr("audio_transcriber.versions.sha256_file", unreadable)
    [result] = saved_results(store, session.id, "formatted")
    assert result.source_revision_id == heavy and result.source_available


def test_derived_version_cannot_reuse_changed_ai_history_with_the_same_revision_id(ready):
    from audio_transcriber.versions import saved_path

    store, session = ready
    ai_revision = revision(clean(store, session, "medium"))
    notes = revision(format_session(store, session.id, "mixed", "ai", Fixture(), DEFAULT_MODEL))
    source = saved_path(store, session.id, "ai", ai_revision)
    value = json.loads(source.read_text(encoding="utf-8"))
    value["segments"][0]["text"] = "Changed text with the same revision ID."
    atomic_json(source, value)
    [result] = saved_results(store, session.id, "formatted")
    assert result.source_revision_id == ai_revision and not result.source_available
    with pytest.raises(CleanupError, match="source|made from"):
        use_saved(store, session.id, "formatted", notes)


@pytest.mark.parametrize("layer", ["formatted", "ai"])
def test_exported_typed_copies_drop_the_play_links(ready, layer):
    store, session = ready
    if layer == "ai":
        cleanup_session(store, session.id, Fixture(), style="light")
    else:
        format_session(store, session.id, "prose", "raw")
    based_on = store.load_transcript(session.id, layer).transformation["revision_id"]
    typed = (
        "[▶ 0:00](seek:0.00)\n\nSynthetic transcript, with my fix.\n"
        if layer == "formatted"
        else "[▶ 0:00](seek:0.00) Synthetic transcript, with my fix.\n"
    )
    save_user_text(store, session.id, layer, typed, None, based_on_revision=based_on)
    text = write_export(store, session.id, layer, "text").read_text("utf-8")
    assert text == "Synthetic transcript, with my fix.\n"
    exported = write_export(store, session.id, layer, "markdown").read_text("utf-8")
    assert "seek:" not in exported and "Synthetic transcript, with my fix." in exported
    data = json.loads(write_export(store, session.id, layer, "json").read_text("utf-8"))
    assert data["text"] == "Synthetic transcript, with my fix.\n"
    assert load_user_text(store, session.id, layer).text == typed  # Kept in the app.
