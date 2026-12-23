"""The written summary covers the whole session, never invents numbers silently, and is safe."""

import json
import re

import pytest

from audio_transcriber.ai_cleanup import (
    DEFAULT_MODEL,
    CleanupCancelled,
    CleanupError,
    RunawayOutput,
)
from audio_transcriber.cli import main
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.export import ExportError, write_export
from audio_transcriber.models import InferenceProvenance, Segment
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore, atomic_json, sha256_file
from audio_transcriber.summary import (
    PART_CHARS,
    known_numbers,
    summarize_session,
    summary_review_message,
    unsupported_number,
)
from audio_transcriber.versions import read_saved, save_result, save_user_text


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


def write_ai(store, session_id, text):
    atomic_json(
        store.session_dir(session_id) / "ai-transcript.json",
        {
            "provenance": InferenceProvenance("fixture", "fixture", "CPU", "CPU").__dict__,
            "segments": [Segment(0, 3, text).__dict__],
        },
    )


class Notes:
    device = "GPU"

    def __init__(self):
        self.calls = []

    def generate(self, text, mode, style):
        assert mode == "summary"
        self.calls.append((style, text))
        return "- " + text


def test_cli_summary_is_separate_markdown_and_not_subtitles(ready, monkeypatch):
    store, session = ready
    write_ai(store, session.id, "The pump moves 5 liters per minute.")
    directory = store.session_dir(session.id)
    hashes = {layer: sha256_file(directory / f"{layer}-transcript.json") for layer in ("raw", "ai")}
    model = Notes()
    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *args: model)
    assert main(["--data-dir", str(store.data_dir), "summarize", session.id]) == 0
    summary = store.load_transcript(session.id, "summary")
    # A list the model wrote anyway reads as prose.
    assert summary.text == "The pump moves 5 liters per minute."
    assert model.calls == [("final-brief", "The pump moves 5 liters per minute.")]
    assert summary.transformation["source_layer"] == "ai"
    assert summary.transformation["prompt_version"] == "summary-v11"
    assert summary.transformation["style"] == "structured"
    assert summary.provenance.actual_device == "GPU"
    assert len(list((directory / "summary-history").glob("*.json"))) == 1
    model.calls.clear()
    common = ["--data-dir", str(store.data_dir), "summarize", session.id]
    assert main([*common, "--style", "prose", "--save-only"]) == 0
    assert model.calls == [("final-brief", "The pump moves 5 liters per minute.")]
    assert store.load_transcript(session.id, "summary").text == summary.text  # Not replaced.
    histories = list((directory / "summary-history").glob("*.json"))
    assert len(histories) == 2
    # The shape follows the recording, not the style.
    assert {read_saved(path).text for path in histories} == {summary.text}
    assert all(
        sha256_file(directory / f"{layer}-transcript.json") == digest
        for layer, digest in hashes.items()
    )
    assert summary.text in write_export(store, session.id, "summary", "markdown").read_text()
    with pytest.raises(ExportError, match="not subtitles"):
        write_export(store, session.id, "summary", "srt")


def test_long_sessions_are_summarized_in_bounded_parts_then_merged(ready):
    store, session = ready
    write_ai(store, session.id, " ".join(f"Idea {i} matters." for i in range(2000)))

    class TraceParts:
        def __init__(self):
            self.calls = []
            self.part_ids = []

        def generate(self, text, mode, style):
            self.calls.append((style, text))
            if style == "part":
                label = f"part_{len(self.part_ids)}"
                self.part_ids.append(label)
                return f"- {label} " + "evidence " * 320
            if style == "merge":
                return "- " + " ".join(re.findall(r"part_\d+", text))
            if style == "label":
                return "Alpha topic" if text.startswith("- part_0") else "Beta topic"
            if style.startswith("group-"):
                return f"1-1: Alpha topic\n2-{len(self.part_ids)}: Beta topic"
            if style == "section":
                topic = text.split("\n")[0].split()[1]
                return f"**Main claims:**\n- {topic} one.\n- {topic} two.\n- Four."
            return "- Final takeaways."

    model = TraceParts()
    progress = []
    summarize_session(
        store,
        session.id,
        model,
        DEFAULT_MODEL,
        progress=lambda done, total: progress.append((done, total)),
    )
    assert all(
        len(request) <= (4 if stage == "section" else 1) * PART_CHARS
        for stage, request in model.calls
    )
    assert len(model.part_ids) > 1
    # 6,000 words (about 40 minutes): a topic label per part, one grouping request,
    # then one request per topic with only its parts' notes; no merge rounds.
    stages = [stage for stage, _ in model.calls]
    assert "merge" in stages  # Only for a section past four parts' notes.
    assert stages[-2:] == ["section", "section"]
    assert stages.index("group-3") < stages.index("merge")
    assert model.calls[stages.index("group-3")][1].startswith("1. Alpha topic\n2. Beta topic\n")
    stage, request = model.calls[-1]
    assert request.startswith("Topic: Beta topic\n\n- part_1")
    assert re.findall(r"part_\d+", request) == model.part_ids[1:]
    summary = store.load_transcript(session.id, "summary").text
    # Each topic is a short paragraph under its heading; a sentence an earlier topic
    # already has ("Four.") is not repeated, and labels are dropped.
    assert summary == (
        "## Alpha topic\n\nAlpha one. Alpha two. Four.\n\n## Beta topic\n\nBeta one. Beta two."
    )
    assert progress[-1][0] == progress[-1][1] == len(model.calls)
    assert len(store.load_transcript(session.id, "summary").segments) == 1


@pytest.mark.parametrize(
    ("failed_stage", "failure", "message"),
    [
        ("part", "all-empty", r"empty output during summary part 4/4"),
        ("part", "runaway", r"output limit during summary part 2/"),
        ("merge", "empty", r"empty output during summary merge 2/"),
        ("merge", "runaway", r"output limit during summary merge 2/"),
        ("merge", "echo", r"did not condense the whole recording enough"),
        ("final-long", "empty", r"empty output during summary final-long 1/1"),
    ],
)
def test_incomplete_round_refuses_to_publish_over_a_saved_v7_summary(
    ready, failed_stage, failure, message
):
    store, session = ready
    target = summarize_session(store, session.id, Notes(), DEFAULT_MODEL)
    legacy = json.loads(target.read_text(encoding="utf-8"))
    legacy["transformation"]["prompt_version"] = "summary-v7"
    save_result(store, session.id, "summary", legacy, publish=True)
    previous = target.read_bytes()
    history = target.parent / "summary-history"
    previous_history = {path.name: path.read_bytes() for path in history.glob("*.json")}
    write_ai(store, session.id, "A recorded decision with supporting details. " * 350)

    class Incomplete:
        failed_stage_calls = 0

        def generate(self, text, mode, style):
            if style == failed_stage:
                self.failed_stage_calls += 1
                if failure == "echo":
                    return text
                if failure == "all-empty" or style == "final-long" or self.failed_stage_calls == 2:
                    if failure == "runaway":
                        raise RunawayOutput("token limit")
                    return "# Overview\n\n1."
            return "- " + ("Evidence " * 320 if style == "part" else "Merged notes.")

    with pytest.raises(CleanupError, match=message + r".*no summary was saved"):
        summarize_session(store, session.id, Incomplete(), DEFAULT_MODEL)
    assert target.read_bytes() == previous
    assert {path.name: path.read_bytes() for path in history.glob("*.json")} == previous_history


@pytest.mark.parametrize("empty", ["goodbyes", "middle", "first"])
def test_a_part_with_nothing_to_note_is_left_out(ready, empty):
    store, session = ready
    sentence = "The pump moves water through the pipes. "
    text = sentence * 260 + "See you all on Thursday."  # Two full parts and a short leftover.
    write_ai(store, session.id, text)
    index = {"first": 0, "middle": 1, "goodbyes": 2}[empty]

    class Model:
        parts = 0
        merged = ""

        def generate(self, text, mode, style):
            if style == "part":
                self.parts += 1
                return "-" if self.parts == index + 1 else f"- Point {'abc'[self.parts - 1]}."
            self.merged = text
            return "The lecture covers pumps."

    model = Model()
    summarize_session(store, session.id, model, DEFAULT_MODEL)
    assert model.parts == 3
    kept = [f"- Point {name}." for i, name in enumerate("abc") if i != index]
    assert model.merged == "\n\n".join(kept)
    summary = store.load_transcript(session.id, "summary")
    assert summary.text == "The lecture covers pumps."
    blocks = summary.transformation["blocks"]
    assert [bool(block["warnings"]) for block in blocks[:3]] == [i == index for i in range(3)]
    # A few minutes left out ask for a review; a short goodbye does not.
    assert bool(summary_review_message(summary)) == (empty != "goodbyes")


def test_parts_are_sent_together_and_their_time_is_recorded(ready):
    import time

    store, session = ready
    write_ai(store, session.id, " ".join(f"Idea {i} matters." for i in range(2000)))

    class Batching:
        device = "GPU"

        def __init__(self):
            self.batches = []

        def generate_many(self, texts, mode, style, progress=None):
            self.batches.append((style, len(texts)))
            time.sleep(0.05)  # The time is spent here, not in generate().

        def generate(self, text, mode, style):
            return "- Merged." if style == "final-long" else "- " + text[:40]

    model = Batching()
    summarize_session(store, session.id, model, DEFAULT_MODEL)
    assert model.batches[0][0] == "part" and model.batches[0][1] > 1
    summary = store.load_transcript(session.id, "summary")
    assert summary.provenance.inference_seconds >= 0.05


def test_invented_numbers_are_flagged_for_review(ready):
    store, session = ready
    write_ai(store, session.id, "The pump moves 5 liters per minute.")

    class Inventor:
        def generate(self, text, mode, style):
            return "1. The pump moves five liters per minute.\n2. The spare moves fifty."

    summarize_session(store, session.id, Inventor(), DEFAULT_MODEL)
    summary = store.load_transcript(session.id, "summary")
    assert summary.transformation["warnings"] == ["new-number"]
    assert summary.segments[0].uncertain
    assert summary.text == (
        "The pump moves five liters per minute. The spare moves fifty. ⚠ check this number"
    )
    for fmt in ("text", "markdown"):
        exported = write_export(store, session.id, "summary", fmt).read_text(encoding="utf-8")
        assert "Summary review needed." in exported
        assert summary.text in exported
    save_user_text(store, session.id, "summary", "My checked summary.", expected_revision=None)
    exported = write_export(store, session.id, "summary", "text", overwrite=True)
    assert exported.read_text(encoding="utf-8") == "My checked summary.\n"


@pytest.mark.parametrize(
    ("source", "same", "different"),
    [
        (
            "81 rose to 84 on 20 samples",
            "eighty-one to eighty-four on twenty samples",
            "eighty-two",
        ),
        ("Twenty-five samples", "25 samples; 25 samples again", "twenty samples"),
        ("Five and five were recorded", "5 and five", "ten"),
        ("2.6 million", "two point six million or 2,600,000", "two million"),
        ("Five to seven million", "5,000,000–7,000,000", "5"),
        ("twelve hundred; six and a half", "1,200 and 6.5", "half of 6"),
        ("negative seven; five milligrams", "−7, 5mg", "7"),
        ("The trials were short", "one of the pilots", "one sample"),
        (
            "Use the old layout until the replacement passes",
            "Use it until the new one passes",
            "one replacement",
        ),
        ("A single trial; half a day", "one trial; 0.5 days", "quarter of 3 days"),
        ("5 meters; 3 million units", "5m; 3 m units", "4m"),
        ("two dozen; half a million", "24 and 500,000", "twelve"),
    ],
)
def test_final_numeric_values_match_individual_source_values(source, same, different):
    values = known_numbers(source)
    assert not unsupported_number(same, values)
    assert unsupported_number(different, values)


def test_summary_layout_keeps_priority_numbered_points_and_standalone_headings(ready):
    store, session = ready
    write_ai(store, session.id, "#1 priority is the permit. Then check timing and open the gate.")

    class Outline:
        def generate(self, text, mode, style):
            return (
                "## Takeaways\n#1 priority is the permit.\n"
                "1. Check timing.\n123) Open the gate.\n"
                "## Assign responsibility\n### Keep the gate staffed"
            )

    summarize_session(store, session.id, Outline(), DEFAULT_MODEL)
    summary = store.load_transcript(session.id, "summary")
    assert summary.text.startswith("#1 priority is the permit.\n\nCheck timing. Open the gate.")
    assert summary.transformation["points"] == [
        "#1 priority is the permit.",
        "Check timing. Open the gate.",
        "Assign responsibility",
        "Keep the gate staffed",
    ]
    assert summary.transformation["warnings"] == []


def test_summary_uses_raw_before_cleanup_exists(ready):
    store, session = ready
    model = Notes()
    summarize_session(store, session.id, model, DEFAULT_MODEL)
    summary = store.load_transcript(session.id, "summary")
    assert summary.transformation["source_layer"] == "raw"
    assert "synthetic transcript" in model.calls[0][1]


def test_cancellation_keeps_the_previous_summary(ready):
    store, session = ready
    target = summarize_session(store, session.id, Notes(), DEFAULT_MODEL)
    previous = target.read_bytes()

    class Cancel:
        def generate(self, *args):
            raise CleanupCancelled("stopped")

    with pytest.raises(CleanupCancelled):
        summarize_session(store, session.id, Cancel(), DEFAULT_MODEL)
    assert target.read_bytes() == previous


def test_dictation_does_not_summarize_by_default(ready, monkeypatch):
    store, session = ready
    model = Notes()
    model.generate = lambda text, mode, style: (model.calls.append(mode), text)[1]
    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *args: model)
    common = ["--data-dir", str(store.data_dir), "cleanup", session.id]
    assert main([*common, "--mode", "dictation"]) == 0
    assert model.calls == ["dictation"]
    assert main([*common, "--mode", "dictation", "--summary", "on"]) == 0
    assert model.calls[1:] == ["dictation", "summary"]


def test_other_layouts_reuse_the_saved_takeaways_without_another_model_pass(ready):
    from audio_transcriber.desktop_versions import reuse_summary_layout
    from audio_transcriber.versions import saved_results

    store, session = ready
    model = Notes()
    path = summarize_session(store, session.id, model, DEFAULT_MODEL, style="structured")
    original = path.read_bytes()
    info = read_saved(path).transformation
    args = (store, session.id, info["source_revision_id"], "mixed", info["source_layer"])
    mixed = reuse_summary_layout(*args, model=DEFAULT_MODEL)
    prose = reuse_summary_layout(*args[:3], "prose", args[4], model=DEFAULT_MODEL)
    assert len(model.calls) == 1  # No new model pass.
    assert not mixed.is_current and path.read_bytes() == original  # Saved, not published.
    assert (mixed.style, prose.style) == ("mixed", "prose")
    assert mixed.prompt_version == info["prompt_version"]
    assert reuse_summary_layout(*args, model=DEFAULT_MODEL).revision_id == mixed.revision_id
    saved = {r.style: r for r in saved_results(store, session.id, "summary")}
    assert len(saved) == 3
    reused = read_saved(path.parent / "summary-history" / f"{prose.revision_id}.json")
    assert reused.transformation["layout_of_revision_id"] == info["revision_id"]
    assert reused.transformation["points"] == info["points"]
    assert reused.provenance == read_saved(path).provenance
    assert reused.segments[0].confidence == read_saved(path).segments[0].confidence
    assert reused.segments[0].uncertain == read_saved(path).segments[0].uncertain

    # The shape follows the recording, so another style keeps the same text, even for
    # an older result saved without its points.
    history = path.parent / "summary-history"
    record = json.loads((history / f"{prose.revision_id}.json").read_text(encoding="utf-8"))
    record["segments"][0]["text"] = "Intro. One. Two."
    del record["transformation"]["points"]
    atomic_json(history / f"{prose.revision_id}.json", record)
    from audio_transcriber.summary import relayout_summary

    revision = relayout_summary(store, session.id, prose.revision_id, "mixed")
    assert read_saved(history / f"{revision}.json").segments[0].text == "Intro. One. Two."


def test_summary_prompts_ask_for_prose_and_keep_formulas():
    from audio_transcriber.summary import summary_prompt

    assert "one paragraph of plain prose" in summary_prompt("final")
    assert "two to four short paragraphs" in summary_prompt("final-long")
    assert "two or three short sentences" in summary_prompt("final-brief")
    assert "plain prose" in summary_prompt("section")
    for stage in ("final", "final-long", "final-brief", "section", "part"):
        assert "\\(" in summary_prompt(stage) and "never add a formula" in summary_prompt(stage)
    # Intermediate notes stay lists.
    assert "Markdown bullets" in summary_prompt("part")
    assert "Markdown bullets" in summary_prompt("merge")


@pytest.mark.parametrize(
    ("answer", "prose"),
    [
        ("- One.\n- Two", "One. Two."),
        ("Para one.\n\nPara two.", "Para one.\n\nPara two."),
        (
            "Intro.\n\\[\n\\phi = \\frac{n \\times a}{k}\n- x\n\\]\nAfter.",
            "Intro.\n\n\\[\n\\phi = \\frac{n \\times a}{k}\n- x\n\\]\n\nAfter.",
        ),
        ("- Uses \\(a_1 - b^2\\)\n- Then $$x$$", "Uses \\(a_1 - b^2\\). Then $$x$$"),
        ("- Wrapped item\n  continues here.", "Wrapped item continues here."),
        ("## Topic\n- A.\n- B.", "## Topic\n\nA. B."),
    ],
)
def test_summary_prose_turns_lists_into_sentences_without_touching_formulas(answer, prose):
    from audio_transcriber.summary import summary_prose

    assert summary_prose(answer) == prose


def test_summary_flags_only_the_sentence_with_a_new_number():
    from audio_transcriber.summary import shape_summary

    shaped = shape_summary(
        "The pump moves 5 liters. The spare moves fifty. It stops at night.",
        known_numbers("The pump moves 5 liters."),
    )
    assert shaped == (
        "The pump moves 5 liters. The spare moves fifty. ⚠ check this number It stops at night."
    )


def test_a_repetitive_podcast_summary_drops_a_repeated_section_sentence():
    from audio_transcriber.summary import section_paragraph

    seen: set[str] = set()
    first = section_paragraph("- Sleep matters.\n- Sleep matters.\n- Naps help.", seen)
    second = section_paragraph("Sleep matters. Caffeine delays sleep.", seen)
    assert first == "Sleep matters. Naps help."
    assert second == "Caffeine delays sleep."
