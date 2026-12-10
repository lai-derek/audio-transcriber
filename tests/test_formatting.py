"""Formatting condenses the source into notes, marks unsaid numbers, and protects prior versions."""

import pytest

from audio_transcriber.ai_cleanup import DEFAULT_MODEL, CleanupCancelled, CleanupError
from audio_transcriber.cli import main
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.export import ExportError, write_export
from audio_transcriber.formatting import NOTES_CHARS, check_notes, format_session, tidy_notes
from audio_transcriber.models import InferenceProvenance, Segment
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore, atomic_json, sha256_file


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


SOURCE = (
    "so the first pump moves 5 liters per minute and the second one moves 8 but it is "
    "louder and we have not measured the power use of either pump yet"
)


@pytest.mark.parametrize(
    ("notes", "reason"),
    [
        ("", "empty-output"),
        ("- Pumps\n" * 80, "large-addition"),
        ("## Pumps\n\n- First pump: 5 liters per minute\n- Second: 9, louder", "new-number"),
    ],
)
def test_notes_that_fail_checks_are_reported(notes, reason):
    assert check_notes(SOURCE, notes) == [reason]


def test_condensed_notes_may_drop_details_and_reword_numbers():
    # Dropping a number is condensing, not an error.
    assert check_notes(SOURCE, "## Pumps\n\n- Second pump is louder") == []
    source = (
        "We made pieces of five to seven thousand letters, then 24,000, out of three and a "
        "half billion years of evolution, for six and a half billion people."
    )
    notes = "- Pieces: 5,000-7k, then 24k\n- 3.5 billion years\n- 6.5B people"
    assert check_notes(source, notes) == []


def test_only_lines_with_unsaid_numbers_are_marked():
    from audio_transcriber.formatting import FLAG, write_notes

    class Model:
        def generate(self, *args):
            return "## Pumps\n- First moves 5 liters\n- Second moves 9, louder\n- Not measured"

    notes, warnings = write_notes(Model(), "structured", SOURCE, "")
    assert warnings == ["new-number"]
    assert notes.splitlines() == [
        "## Pumps",
        "- First moves 5 liters",
        "- Second moves 9, louder" + FLAG,
        "- Not measured",
    ]


def test_tidy_notes_strips_fences_and_a_repeated_heading():
    assert tidy_notes("```markdown\n## A\n\n- x\n```", "") == "## A\n\n- x"
    previous = "## Intro\n\n- a\n\n## Pumps\n\n- b"
    assert tidy_notes("## Pumps\n\n- more", previous) == "- more"
    assert tidy_notes("## Power\n\n- more", previous).startswith("## Power")
    # The same topic reworded only in case or punctuation is still one section.
    assert tidy_notes("## pumps:\n### Noise\n- loud", previous + "\n### Noise") == "- loud"


def test_outline_bullets_are_normalized_to_two_levels():
    from audio_transcriber.formatting import normalize_outline

    notes = "## A\n* point\n    * detail\n        - deeper\n\t+ tabbed\nplain line"
    assert normalize_outline(notes) == (
        "## A\n- point\n  - detail\n  - deeper\n  - tabbed\nplain line"
    )


def test_rejected_structured_block_keeps_the_outline(ready):
    store, session = ready

    class Bad:
        def generate(self, *args):
            return ""

    format_session(store, session.id, "structured", "raw", Bad(), DEFAULT_MODEL)
    output = store.load_transcript(session.id, "formatted")
    raw = store.load_transcript(session.id, "raw").text
    assert output.text == f"- {raw}"
    assert output.transformation["blocks"][0]["used_source"]


def test_prose_needs_no_model_and_keeps_history_and_source(ready):
    store, session = ready
    directory = store.session_dir(session.id)
    before = {
        layer: sha256_file(directory / f"{layer}-transcript.json") for layer in ("raw", "balanced")
    }
    format_session(store, session.id, source_layer="raw")
    format_session(store, session.id, source_layer="raw")
    output = store.load_transcript(session.id, "formatted")
    assert output.provenance.actual_device == "none"
    assert output.transformation["source_layer"] == "raw"
    assert output.text == store.load_transcript(session.id, "raw").text
    assert len(list((directory / "formatting-history").glob("*.json"))) == 2
    assert all(
        sha256_file(directory / f"{layer}-transcript.json") == digest
        for layer, digest in before.items()
    )
    for fmt in ("text", "markdown", "json"):
        assert write_export(store, session.id, "formatted", fmt).is_file()
    with pytest.raises(ExportError, match="not subtitles"):
        write_export(store, session.id, "formatted", "srt")


def test_rejected_notes_fall_back_to_complete_source(ready):
    store, session = ready

    class Bad:
        device = "GPU"

        def generate(self, *args):
            return ""

    format_session(store, session.id, "mixed", "raw", Bad(), DEFAULT_MODEL)
    output = store.load_transcript(session.id, "formatted")
    assert output.text == store.load_transcript(session.id, "raw").text
    assert output.transformation["blocks"][0]["used_source"]
    assert output.provenance.actual_device == "GPU"


def test_cancellation_failure_and_source_change_do_not_publish(ready):
    store, session = ready
    target = format_session(store, session.id, source_layer="raw")
    before = sha256_file(target)
    with pytest.raises(CleanupCancelled):
        format_session(store, session.id, source_layer="raw", cancel_requested=lambda: True)

    class Broken:
        def generate(self, *args):
            raise RuntimeError("device failed")

    with pytest.raises(RuntimeError):
        format_session(store, session.id, "mixed", "raw", Broken(), DEFAULT_MODEL)

    class ChangesSource:
        def generate(self, *args):
            source = store.session_dir(session.id) / "raw-transcript.json"
            source.write_text(source.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            return "- synthetic transcript"

    with pytest.raises(CleanupError, match="source changed"):
        format_session(store, session.id, "mixed", "raw", ChangesSource(), DEFAULT_MODEL)
    assert sha256_file(target) == before
    assert len(list((target.parent / "formatting-history").glob("*.json"))) == 1


def test_format_reads_ai_not_raw_and_records_source_hash(ready):
    store, session = ready
    directory = store.session_dir(session.id)
    source = {
        "provenance": InferenceProvenance("fixture", "fixture", "CPU", "CPU").__dict__,
        "segments": [Segment(0, 3, "Do not change the 5 volt supply.").__dict__],
    }
    atomic_json(directory / "ai-transcript.json", source)

    class Notes:
        device = "CPU"

        def generate(self, text, mode, style):
            assert "5 volt" in text and mode == "format" and style == "structured"
            return "- Do not change the 5 volt supply."

    format_session(store, session.id, "structured", "ai", Notes(), DEFAULT_MODEL)
    output = store.load_transcript(session.id, "formatted")
    assert output.text == "- Do not change the 5 volt supply."
    assert output.transformation["source_sha256"] == sha256_file(directory / "ai-transcript.json")


def test_cli_cleanup_reuses_one_model_for_notes_and_summary(ready, monkeypatch):
    store, session = ready
    common = ["--data-dir", str(store.data_dir)]
    assert main(common + ["format", session.id, "--source", "raw"]) == 0
    calls = []

    class Shared:
        device = "GPU"

        def generate(self, text, mode, style):
            calls.append(mode)
            return "- " + text if mode == "format" else text

    made = []

    def factory(*args):
        made.append(1)
        return Shared()

    monkeypatch.setattr("audio_transcriber.cli.make_model", factory)
    assert main(common + ["cleanup", session.id, "--formatting", "structured"]) == 0
    # One model load serves cleanup, notes, and the automatic lecture summary.
    assert made == [1] and calls == ["lecture", "format", "summary"]
    assert store.load_transcript(session.id, "formatted").transformation["source_layer"] == "ai"
    assert store.load_transcript(session.id, "summary").transformation["source_layer"] == "ai"
    calls.clear()
    assert main(common + ["cleanup", session.id, "--summary", "off"]) == 0
    assert calls == ["lecture"]


def test_transcribe_off_cleanup_can_format_without_text_model(
    tmp_path, three_second_wav, monkeypatch
):
    def forbidden(*args):
        raise AssertionError("prose must not load a text model")

    monkeypatch.setattr("audio_transcriber.cli.make_model", forbidden)
    data = tmp_path / "library"
    assert (
        main(
            [
                "--data-dir",
                str(data),
                "transcribe",
                "--cleanup",
                "off",
                str(three_second_wav),
                "--model",
                "mock",
                "--formatting",
                "prose",
            ]
        )
        == 0
    )
    store = SessionStore(data)
    session = next(store.lectures.iterdir()).name
    assert store.load_transcript(session, "formatted").transformation["source_layer"] == "raw"


def test_long_sources_are_split_into_bounded_requests(ready):
    store, session = ready
    text = " ".join(f"Passage {i} must remain." for i in range(300))
    path = store.session_dir(session.id) / "ai-transcript.json"
    atomic_json(
        path,
        {
            "provenance": InferenceProvenance("fixture", "fixture", "CPU", "CPU").__dict__,
            "segments": [Segment(0, 3, text).__dict__],
        },
    )
    requests = []

    class Echo:
        def generate(self, request, mode, style):
            requests.append(request)
            return "- " + request

    format_session(store, session.id, "mixed", "ai", Echo(), DEFAULT_MODEL)
    output = store.load_transcript(session.id, "formatted")
    assert len(requests) > 1 and all(len(r) <= NOTES_CHARS for r in requests)
    assert not any(record["used_source"] for record in output.transformation["blocks"])
    # Blocks may split a sentence; together they still carry the whole source once.
    assert " ".join(output.text.replace("- ", "").split()) == text


def test_invented_abbreviation_expansions_are_removed():
    from audio_transcriber.formatting import strip_invented_expansions

    source = "She is now the CTO and the team joins ACM, the Association for Computing Machinery."
    notes = (
        "- She is the CTO (Chief Technology Officer)\n"
        "- Team joins ACM (Association for Computing Machinery)"
    )
    assert strip_invented_expansions(notes, source) == (
        "- She is the CTO\n- Team joins ACM (Association for Computing Machinery)"
    )


def test_runaway_notes_fall_back_to_source_without_failing_the_job(ready):
    from audio_transcriber.ai_cleanup import RunawayOutput

    store, session = ready

    class Runaway:
        def generate(self, *args):
            raise RunawayOutput("too long")

    format_session(store, session.id, "mixed", "raw", Runaway(), DEFAULT_MODEL)
    output = store.load_transcript(session.id, "formatted")
    assert output.text == store.load_transcript(session.id, "raw").text
    assert output.transformation["blocks"][0]["warnings"] == ["runaway-output"]


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02}"


def test_linked_notes_put_a_play_link_at_each_block_start():
    from audio_transcriber.formatting import linked_notes, strip_play_links

    segments = (
        Segment(0.0, 60.0, "## Pumps\n\n- First pump: 5 liters per minute"),
        Segment(60.0, 125.5, "- The second pump is louder"),
        Segment(125.5, 125.5, "## Saved without a time range"),  # Older or odd data.
    )
    notes = linked_notes(segments, clock)
    assert notes == (
        "## Pumps\n\n[▶ 0:00](seek:0.00)\n\n- First pump: 5 liters per minute\n\n"
        "[▶ 1:00](seek:60.00)\n\n- The second pump is louder\n\n"
        "## Saved without a time range"
    )
    assert strip_play_links(notes) == "\n\n".join(segment.text for segment in segments)
    # A typed copy may join text to a link, or change the link's text; only the link goes.
    assert strip_play_links("[▶ 2:05](seek:125.50) Typed after it.") == "Typed after it."
    assert strip_play_links("[ 2:0](seek:125.50)Typed") == "Typed"
    assert strip_play_links('[▶ 2:05](seek:125.50 "a title")\n\nText') == "Text"
    assert strip_play_links("[a web link](https://example.com)") == (
        "[a web link](https://example.com)"
    )


def test_linked_transcript_starts_each_paragraph_with_its_time():
    from audio_transcriber.formatting import linked_transcript, strip_play_links

    segments = (
        Segment(0.0, 30.0, "First paragraph."),
        Segment(30.0, 30.0, "No time range."),
        Segment(754.2, 790.0, "Later paragraph."),
    )
    text = linked_transcript(segments, clock)
    assert text == (
        "[▶ 0:00](seek:0.00) First paragraph.\n\nNo time range.\n\n"
        "[▶ 12:34](seek:754.20) Later paragraph."
    )
    assert strip_play_links(text) == "First paragraph.\n\nNo time range.\n\nLater paragraph."
    assert linked_transcript((), clock) == ""


def test_saved_notes_keep_each_block_time_range(ready):
    store, session = ready
    format_session(store, session.id, "prose", "raw")
    notes = store.load_transcript(session.id, "formatted")
    raw = store.load_transcript(session.id, "raw")
    assert [(s.start, s.end) for s in notes.segments] == [
        (raw.segments[0].start, raw.segments[-1].end)
    ]
    assert notes.segments[0].end > notes.segments[0].start


def test_exports_of_notes_have_no_times_but_json_keeps_them(ready):
    import json

    store, session = ready
    format_session(store, session.id, "prose", "raw")
    for fmt in ("text", "markdown"):
        exported = write_export(store, session.id, "formatted", fmt).read_text("utf-8")
        assert "seek:" not in exported and "▶" not in exported
        assert "synthetic transcript" in exported.lower()
    data = json.loads(write_export(store, session.id, "formatted", "json").read_text("utf-8"))
    notes = store.load_transcript(session.id, "formatted")
    assert [(s["start"], s["end"]) for s in data["segments"]] == [
        (s.start, s.end) for s in notes.segments
    ]
