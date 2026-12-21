"""Settings → Storage → Delete old versions and edit history after: what goes, what is
always kept, and how damaged files, busy lectures, links and crashes are handled."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from audio_transcriber import editing, retention, versions
from audio_transcriber.editing import edit_history, save_segment_edits
from audio_transcriber.models import InferenceProvenance, Segment, Session, Transcript
from audio_transcriber.retention import clean_history, history_size, parse_days, plan_cleanup
from audio_transcriber.storage import SessionStore, atomic_json, lecture_job, sha256_file
from audio_transcriber.trash import trash_lecture
from audio_transcriber.versions import (
    discard_user_text,
    edited_revisions,
    load_user_text,
    save_result,
    save_user_text,
    saved_results,
)

NOW = datetime.now(UTC)


def ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


PROVENANCE = InferenceProvenance(
    engine="synthetic", model="mock", requested_device="CPU", actual_device="CPU"
)


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    return SessionStore(tmp_path / "library")


@pytest.fixture
def clock(monkeypatch):
    """Set when the next edited copy or Edited revision is saved: clock(days_ago)."""
    stamp = {"value": NOW.isoformat()}
    monkeypatch.setattr(versions, "utc_now", lambda: stamp["value"])
    monkeypatch.setattr(editing, "utc_now", lambda: stamp["value"])

    def set_age(days: float) -> None:
        stamp["value"] = ago(days)

    return set_age


def make_lecture(store: SessionStore, session_id: str = "lec") -> Path:
    store.create(
        Session(
            id=session_id,
            title="Synthetic lecture",
            status="ready",
            source_audio="synthetic.wav",
            created_at=ago(400),
        )
    )
    store.save_transcript(
        session_id,
        "raw",
        Transcript(
            (Segment(0.0, 1.5, "First sentence."), Segment(1.5, 3.0, "Second sentence.")),
            PROVENANCE,
            ago(400),
        ),
    )
    directory = store.session_dir(session_id)
    (directory / "original.wav").write_bytes(b"RIFF synthetic audio")
    return directory


def version(
    store: SessionStore,
    layer: str,
    revision: str,
    days: float,
    *,
    publish: bool = False,
    session_id: str = "lec",
    source: tuple[str, str | None] = ("raw", None),
    created_at: str | None = None,
) -> Path:
    """Save one AI version of `layer` made `days` ago; `publish` makes it current."""
    directory = store.session_dir(session_id)
    source_layer, source_revision = source
    if source_layer == "ai" and source_revision:
        source_file = directory / "ai-cleanup-history" / f"{source_revision}.json"
    else:
        source_file = directory / f"{source_layer}-transcript.json"
    payload = {
        "schema_version": 1,
        "created_at": created_at or ago(days),
        "provenance": PROVENANCE.__dict__,
        "segments": [Segment(0.0, 3.0, f"{layer} {revision}").__dict__],
        "transformation": {
            "revision_id": revision,
            "style": "mixed",
            "mode": "lecture",
            "source_layer": source_layer,
            "source_sha256": sha256_file(source_file),
            "source_revision_id": source_revision,
            "prompt_version": "test",
            "created_at": created_at or ago(days),
        },
    }
    save_result(store, session_id, layer, payload, publish)
    return directory / versions.HISTORY[layer] / f"{revision}.json"


def copy(store: SessionStore, layer: str, text: str, base: str, session_id: str = "lec") -> str:
    """Save an edited copy over AI version `base`, continuing the copy already there."""
    existing = load_user_text(store, session_id, layer, based_on_revision=base)
    saved = save_user_text(
        store,
        session_id,
        layer,
        text,
        existing.revision_id if existing else None,
        based_on_revision=base,
    )
    return saved.revision_id


def revisions(store: SessionStore, layer: str, session_id: str = "lec") -> set[str]:
    return {r.revision_id for r in saved_results(store, session_id, layer)}


def history_files(directory: Path) -> set[str]:
    return {
        str(path.relative_to(directory)).replace("\\", "/")
        for folder in retention._history_folders(directory)
        if folder.is_dir()
        for path in folder.glob("*.json")
    }


def test_the_setting_is_never_unless_a_listed_period_was_saved():
    assert parse_days("") is None
    assert parse_days("never") is None
    assert parse_days("3") is None
    assert [parse_days(str(days)) for days in (7, 14, 30, 90)] == [7, 14, 30, 90]


@pytest.mark.parametrize("days", [7, 14, 30, 90])
def test_each_period_deletes_only_what_is_older_than_it(store, days):
    directory = make_lecture(store)
    current = version(store, "summary", "current", days * 5, publish=True)
    old = version(store, "summary", "old", days + 1)
    young = version(store, "summary", "young", days - 1)
    before = history_size(store)

    result = clean_history(store, days)

    assert not old.exists()
    assert current.exists() and young.exists()
    assert result.items == 1 and result.lectures == {"lec"}
    assert result.size_bytes == before - history_size(store)
    assert (directory / "summary-transcript.json").is_file()
    assert (directory / "original.wav").is_file()


def test_never_deletes_nothing(store):
    directory = make_lecture(store)
    version(store, "formatted", "current", 300, publish=True)
    version(store, "formatted", "old", 300)
    before = history_files(directory)
    # Never is no period at all: the window does not call clean_history (see the desktop
    # tests); the longest period still keeps anything newer than it.
    assert parse_days("never") is None
    clean_history(store, 90, now=NOW - timedelta(days=300))
    assert history_files(directory) == before


def test_old_versions_and_their_copies_go_while_the_current_version_and_copy_stay(store, clock):
    directory = make_lecture(store)
    version(store, "formatted", "first", 200)
    clock(150)
    old_copy = copy(store, "formatted", "My notes on the first version.", "first")
    clock(140)
    old_head = copy(store, "formatted", "My notes on the first version, revised.", "first")
    version(store, "formatted", "second", 120, publish=True)
    clock(100)
    current_copy = copy(store, "formatted", "My notes on the second version.", "second")
    assert set(edited_revisions(store, "lec", "formatted")) == {"first", "second"}

    result = clean_history(store, 30)

    assert revisions(store, "formatted") == {"second"}
    assert edited_revisions(store, "lec", "formatted") == ["second"]
    assert load_user_text(store, "lec", "formatted", based_on_revision="first") is None
    kept = load_user_text(store, "lec", "formatted", based_on_revision="second")
    assert kept is not None and kept.revision_id == current_copy
    assert kept.text == "My notes on the second version."
    copies = directory / "formatted-user-history"
    assert not (copies / f"{old_copy}.json").exists()
    assert not (copies / f"{old_head}.json").exists()
    assert (copies / f"{current_copy}.json").is_file()
    assert result.items == 3
    # Undo my edits still works on the copy that was kept.
    discard_user_text(store, "lec", "formatted", expected_revision=current_copy)
    assert load_user_text(store, "lec", "formatted", based_on_revision="second") is None


def test_the_copy_over_the_current_version_keeps_its_place_in_the_index(store, clock):
    """The index holds the copy of an older version; it moves to the current one's copy."""
    make_lecture(store)
    version(store, "ai", "current", 200, publish=True)
    clock(190)
    mine = copy(store, "ai", "My cleanup of the current version.", "current")
    version(store, "ai", "older", 180)
    clock(170)
    copy(store, "ai", "My cleanup of the older version.", "older")  # Now in the index.

    clean_history(store, 30)

    assert edited_revisions(store, "lec", "ai") == ["current"]
    kept = load_user_text(store, "lec", "ai", based_on_revision=False)
    assert kept is not None and kept.revision_id == mine
    assert "other_copies" not in json.loads(
        (store.session_dir("lec") / "ai-user.json").read_text(encoding="utf-8")
    )


def test_a_recently_edited_copy_keeps_its_old_ai_version(store, clock):
    make_lecture(store)
    version(store, "summary", "first", 200)
    clock(3)
    mine = copy(store, "summary", "My summary.", "first")
    version(store, "summary", "second", 100, publish=True)

    clean_history(store, 7)

    assert revisions(store, "summary") == {"first", "second"}
    kept = load_user_text(store, "lec", "summary", based_on_revision="first")
    assert kept is not None and kept.revision_id == mine


def test_superseded_and_undone_copy_revisions_go_by_their_own_age(store, clock):
    directory = make_lecture(store)
    version(store, "formatted", "current", 300, publish=True)
    clock(60)
    first = copy(store, "formatted", "Draft one.", "current")
    clock(20)
    second = copy(store, "formatted", "Draft two.", "current")
    clock(10)
    head = copy(store, "formatted", "Draft three.", "current")

    clean_history(store, 30)

    copies = directory / "formatted-user-history"
    assert not (copies / f"{first}.json").exists()
    assert (copies / f"{second}.json").is_file()
    assert (copies / f"{head}.json").is_file()
    kept = load_user_text(store, "lec", "formatted")
    assert kept is not None and kept.text == "Draft three."


def test_versions_a_kept_version_was_made_from_are_kept(store):
    make_lecture(store)
    version(store, "ai", "cleanup-old", 200)
    version(store, "ai", "cleanup-new", 150, publish=True)
    version(store, "formatted", "notes", 190, publish=True, source=("ai", "cleanup-old"))

    clean_history(store, 30)

    assert revisions(store, "ai") == {"cleanup-old", "cleanup-new"}
    (notes,) = saved_results(store, "lec", "formatted")
    assert notes.source_available


def _edit(store: SessionStore, text: str, expected: str | None) -> str:
    return save_segment_edits(
        store, "lec", [(0, text, False)], base_layer="raw", expected_revision=expected
    ).revision


def test_edited_history_is_cut_below_the_oldest_kept_revision(store, clock):
    directory = make_lecture(store)
    clock(60)
    first = _edit(store, "Edit one.", None)
    clock(50)
    second = _edit(store, "Edit two.", first)
    clock(5)
    third = _edit(store, "Edit three.", second)
    clock(40)
    orphan_path = directory / "edits" / ("f" * 32 + ".json")
    atomic_json(
        orphan_path,
        {**json.loads((directory / "edits" / f"{first}.json").read_text()), "revision": "f" * 32},
    )

    result = clean_history(store, 30)

    records, trimmed = edit_history(store, "lec")
    assert [r.revision for r in records] == [third] and trimmed
    assert not (directory / "edits" / f"{first}.json").exists()
    assert not (directory / "edits" / f"{second}.json").exists()
    assert not orphan_path.exists()
    assert result.items == 3
    assert store.load_transcript("lec", "edited").segments[0].text == "Edit three."
    # Editing goes on from the kept revision, and the history still loads.
    clock(0)
    fourth = _edit(store, "Edit four.", third)
    records, trimmed = edit_history(store, "lec")
    assert [r.revision for r in records] == [fourth, third] and trimmed


def test_the_current_edited_revision_is_kept_at_any_age(store, clock):
    directory = make_lecture(store)
    clock(300)
    first = _edit(store, "Edit one.", None)
    clock(200)
    current = _edit(store, "Edit two.", first)

    clean_history(store, 7)

    records, trimmed = edit_history(store, "lec")
    assert [r.revision for r in records] == [current] and trimmed
    assert (directory / "raw-transcript.json").is_file()


def test_edits_a_kept_version_was_made_from_are_kept(store, clock):
    directory = make_lecture(store)
    clock(300)
    first = _edit(store, "Edit one.", None)
    clock(200)
    _edit(store, "Edit two.", first)
    edits_file = directory / "edits" / f"{first}.json"
    path = version(store, "formatted", "notes", 190, publish=True, source=("raw", None))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["transformation"].update(
        source_layer="edited",
        source_revision_id=first,
        source_sha256=sha256_file(edits_file),
    )
    save_result(store, "lec", "formatted", value, True)

    clean_history(store, 30)

    assert edits_file.is_file()  # Notes made from it can still show where they came from.
    (notes,) = saved_results(store, "lec", "formatted")
    assert notes.source_available


def test_a_busy_lecture_is_skipped(store):
    directory = make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    old = version(store, "summary", "old", 300)
    with lecture_job(directory):
        assert plan_cleanup(store, 7).items == 0
        assert clean_history(store, 7).items == 0
    assert old.exists()
    assert clean_history(store, 7).items == 1


@pytest.mark.parametrize("state", ["processing", "pending-ai", "skip"])
def test_lectures_with_work_in_progress_are_left_alone(store, state):
    directory = make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    old = version(store, "summary", "old", 300)
    skip: set[str] = set()
    if state == "processing":
        session = store.load_session("lec")
        session.status = "processing"
        store.save_session(session)
    elif state == "pending-ai":
        atomic_json(directory / "pending-ai.json", {"arguments": ["summary"]})
    else:
        skip = {"lec"}  # The window has an unsaved draft or a job there.
    assert clean_history(store, 7, skip).items == 0
    assert old.exists()


def test_the_trash_keeps_its_own_days(store):
    make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    version(store, "summary", "old", 300)
    trash_lecture(store, "lec")
    trashed = store.data_dir / "trash" / "lec"
    before = history_files(trashed)
    assert clean_history(store, 7).items == 0
    assert history_files(trashed) == before and "summary-history/old.json" in before


def test_damaged_history_files_are_skipped(store, clock):
    directory = make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    old = version(store, "summary", "old", 300)
    damaged = directory / "summary-history" / "damaged.json"
    damaged.write_text("{not json", encoding="utf-8")
    clock(300)
    copy(store, "summary", "Mine.", "current")
    bad_copy = directory / "summary-user-history" / "badcopy.json"
    bad_copy.write_text("[1, 2", encoding="utf-8")

    result = clean_history(store, 7)

    assert damaged.exists() and bad_copy.exists()
    assert not old.exists() and result.items == 1


def test_a_damaged_index_leaves_its_layer_and_the_versions_it_could_need(store, clock):
    directory = make_lecture(store)
    version(store, "ai", "cleanup-current", 300, publish=True)
    old_cleanup = version(store, "ai", "cleanup-old", 300)
    version(store, "formatted", "current", 300, publish=True)
    old_notes = version(store, "formatted", "old", 300)
    (directory / "formatted-user.json").write_text("{damaged", encoding="utf-8")
    old_summary = version(store, "summary", "old", 300)
    version(store, "summary", "current", 300, publish=True)

    clean_history(store, 7)

    assert old_notes.exists()  # Its copies are unknown.
    assert old_cleanup.exists()  # The notes' sources are unknown.
    assert not old_summary.exists()  # Another layer is unaffected.


def test_dates_that_are_not_certain_are_not_removed(store):
    make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    future = version(store, "summary", "future", -400)
    naive = version(
        store,
        "summary",
        "naive",
        0,
        created_at=(NOW - timedelta(days=300)).replace(tzinfo=None).isoformat(),
    )
    ancient = version(store, "summary", "ancient", 0, created_at="2001-01-01T00:00:00+00:00")
    assert clean_history(store, 7).items == 0
    assert future.exists() and naive.exists() and ancient.exists()


def _junction(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_links_out_of_the_lecture_folder_are_not_followed(store, tmp_path):
    directory = make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (directory / "summary-history").rename(outside / "summary-history")
    _junction(directory / "summary-history", outside / "summary-history")
    before = sorted(p.name for p in (outside / "summary-history").iterdir())
    assert len(before) == 1
    version(store, "formatted", "current", 300, publish=True)
    version(store, "formatted", "old", 300)

    clean_history(store, 7)

    assert sorted(p.name for p in (outside / "summary-history").iterdir()) == before
    assert history_size(store) > 0


def test_a_crash_between_the_index_and_the_files_leaves_a_loadable_lecture(
    store, clock, monkeypatch
):
    directory = make_lecture(store)
    version(store, "formatted", "first", 200)
    clock(150)
    old_copy = copy(store, "formatted", "My old notes.", "first")
    version(store, "formatted", "second", 120, publish=True)
    clock(100)
    mine = copy(store, "formatted", "My current notes.", "second")
    clock(60)
    first = _edit(store, "Edit one.", None)
    clock(5)
    second = _edit(store, "Edit two.", first)

    def crash(path: Path) -> None:
        raise KeyboardInterrupt  # The process stops before any file is removed.

    monkeypatch.setattr(retention, "remove_checkpoint", crash)
    with pytest.raises(KeyboardInterrupt):
        clean_history(store, 30)
    # The index no longer names what was going to be removed, and everything loads.
    assert edited_revisions(store, "lec", "formatted") == ["second"]
    kept = load_user_text(store, "lec", "formatted", based_on_revision="second")
    assert kept is not None and kept.revision_id == mine
    assert load_user_text(store, "lec", "formatted", based_on_revision="first") is None
    records, trimmed = edit_history(store, "lec")
    assert [r.revision for r in records] == [second] and trimmed
    assert (directory / "formatted-user-history" / f"{old_copy}.json").exists()

    monkeypatch.undo()
    result = clean_history(store, 30)
    assert result.items == 3  # The old version, its copy and the old edit.
    assert not (directory / "formatted-user-history" / f"{old_copy}.json").exists()
    assert revisions(store, "formatted") == {"second"}


def test_a_file_that_cannot_be_removed_now_is_tried_again(store, monkeypatch):
    make_lecture(store)
    version(store, "summary", "current", 300, publish=True)
    old = version(store, "summary", "old", 300)
    real = retention.remove_checkpoint

    def in_use(path: Path) -> None:
        raise PermissionError(13, "in use", str(path))

    monkeypatch.setattr(retention, "remove_checkpoint", in_use)
    result = clean_history(store, 7)
    assert (result.items, result.failed) == (0, 1) and old.exists()
    monkeypatch.setattr(retention, "remove_checkpoint", real)
    assert clean_history(store, 7).items == 1 and not old.exists()


def test_the_plan_counts_exactly_what_is_removed(store, clock):
    make_lecture(store)
    make_lecture(store, "lec-two")
    for session_id in ("lec", "lec-two"):
        version(store, "ai", "a1", 200, session_id=session_id)
        version(store, "ai", "a2", 100, publish=True, session_id=session_id)
        version(store, "summary", "s1", 90, session_id=session_id)
        version(store, "summary", "s2", 80, publish=True, session_id=session_id)
        clock(85)
        copy(store, "summary", "Mine.", "s1", session_id=session_id)
    clock(60)
    first = _edit(store, "Edit one.", None)
    clock(50)
    _edit(store, "Edit two.", first)
    before = history_size(store)

    plan = plan_cleanup(store, 30)
    result = clean_history(store, 30)

    assert (plan.items, plan.size_bytes) == (result.items, result.size_bytes)
    assert plan.items == 7  # Per lecture a1, s1 and its copy; one old edit.
    assert before - history_size(store) == result.size_bytes
    assert plan_cleanup(store, 30).items == 0


def test_history_size_counts_only_history(store):
    directory = make_lecture(store)
    path = version(store, "summary", "current", 1, publish=True)
    assert history_size(store) == path.stat().st_size
    assert os.path.getsize(directory / "original.wav") > 0


def test_a_claim_waits_for_the_lecture_the_pass_is_on_and_keeps_it_out_after():
    import threading
    import time

    guard = retention.PassGuard(skip={"busy"})
    assert not guard.enter("busy")
    assert guard.enter("lec")
    finished: list[float] = []
    started = time.monotonic()
    claimer = threading.Thread(target=lambda: finished.append(guard.claim("lec")))
    claimer.start()
    time.sleep(0.2)
    assert not finished  # Still waiting: the pass is changing that lecture now.
    guard.leave()
    claimer.join(2)
    assert finished == [True] and time.monotonic() - started >= 0.2
    assert not guard.enter("lec")  # Claimed: the rest of the pass leaves it alone.
    assert guard.enter("other")
    guard.leave()
    guard.stop()
    assert not guard.enter("other2") and guard.stopped


def test_a_stopped_pass_changes_no_more_lectures(store, clock):
    for session_id in ("lec", "lec2"):
        make_lecture(store, session_id)
        version(store, "formatted", "first", 200, session_id=session_id)
        version(store, "formatted", "second", 120, publish=True, session_id=session_id)
    guard = retention.PassGuard()
    original = retention._plan_lecture

    def plan_then_stop(store, session_id, directory, cutoff, guard=None):
        plan = original(store, session_id, directory, cutoff, guard)
        guard.stop()  # Asked to stop once the first lecture was planned.
        return plan

    retention._plan_lecture = plan_then_stop
    try:
        result = clean_history(store, 30, guard=guard)
    finally:
        retention._plan_lecture = original
    assert result.lectures == {"lec"}
    assert revisions(store, "formatted", "lec2") == {"first", "second"}
