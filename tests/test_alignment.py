from audio_transcriber.alignment import content_words, heading_times
from audio_transcriber.formatting import linked_notes, strip_play_links
from audio_transcriber.models import Segment


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02}"


def spoken(*lines):
    """Source segments of four seconds each, about as long as the app's."""
    return tuple(Segment(4.0 * i, 4.0 * (i + 1), line) for i, line in enumerate(lines))


LECTURE = spoken(
    "Welcome everyone, please take a seat.",
    "Today we cover a lot.",
    "So, first.",
    "Right then.",
    "Centrifugal pumps move water through the pipes.",
    "Each pump has an impeller that spins fast.",
    "Right, moving on.",
    "Next one.",
    "Valves control the pressure in the network.",
    "A gate valve closes slowly to avoid hammer.",
    "And finally.",
    "Lastly.",
    "It comes to two thousand four hundred in total.",
)


def test_each_heading_starts_where_the_transcript_says_its_words():
    notes = Segment(
        0.0,
        52.0,
        "## Introduction\n\n- Welcome\n\n"
        "## Pumps\n\n- Centrifugal pumps move water\n- The impeller spins fast\n\n"
        "## Valves\n\n- Control network pressure\n- Gate valves close slowly\n\n"
        "## Costs\n\n- About 2,400 each",  # Said only in words: matched by its value.
    )
    # The opening heading keeps the block start; each later one starts a few seconds
    # before its first words, where a lead-in ("Right, moving on.") usually is.
    assert heading_times((notes,), LECTURE) == [[0.0, 8.0, 24.0, 40.0]]
    linked = linked_notes((notes,), clock, LECTURE)
    assert linked.startswith("## Introduction\n\n[▶ 0:00](seek:0.00)\n\n- Welcome")
    assert "## Valves\n\n[▶ 0:24](seek:24.00)\n\n- Control network pressure" in linked
    assert "## Costs\n\n[▶ 0:40](seek:40.00)\n\n- About 2,400 each" in linked
    assert strip_play_links(linked) == notes.text


def test_headings_stay_in_order_and_an_unsupported_one_gets_no_time():
    notes = Segment(
        0.0,
        52.0,
        "## Valves\n\n- Control network pressure\n\n"
        "## Pumps\n\n- Centrifugal pumps move water\n\n"  # Said before the valves.
        "## Questions\n\n- None were asked",  # Never said.
    )
    (times,) = heading_times((notes,), LECTURE)
    assert times[0] == 0.0
    assert times[1] is None or times[1] >= times[0]
    assert times[2] is None
    linked = linked_notes((notes,), clock, LECTURE)
    assert "## Questions\n\n- None were asked" in linked  # No link of its own.


def test_one_heading_bare_headings_and_text_before_the_first_heading():
    opening_only = Segment(0.0, 24.0, "## Pumps\n\n- Centrifugal pumps move water")
    # Headings with no points: one the speaker names, one never said.
    bare = Segment(24.0, 52.0, "- Moving on\n\n## Valves\n\n## Summary")
    assert heading_times((opening_only, bare), LECTURE) == [[0.0], [24.0, None]]
    linked = linked_notes((opening_only, bare), clock, LECTURE)
    assert linked.endswith(
        "[▶ 0:24](seek:24.00)\n\n- Moving on\n\n## Valves\n\n[▶ 0:24](seek:24.00)\n\n## Summary"
    )


def test_empty_blocks_and_blocks_without_a_transcript_keep_only_the_block_time():
    blocks = (
        Segment(0.0, 24.0, ""),
        Segment(24.0, 24.0, "## No time range"),
        Segment(24.0, 52.0, "## Valves\n\n- Gate valves\n\n## Costs\n\n- 2,400"),
    )
    # The transcript does not reach the last block, or there is none.
    assert heading_times(blocks, LECTURE[:2]) == [[], [None], [24.0, None]]
    assert heading_times(blocks, ()) == [[], [None], [24.0, None]]
    assert linked_notes(blocks, clock, ()) == (
        "\n\n## No time range\n\n## Valves\n\n[▶ 0:24](seek:24.00)\n\n- Gate valves\n\n"
        "## Costs\n\n- 2,400"
    )


def test_older_notes_with_shared_block_times_place_the_opening_heading_too():
    # Format-v3 notes split one passage into several blocks with the same time range.
    blocks = (
        Segment(0.0, 52.0, "Welcome everyone."),
        Segment(0.0, 52.0, "## Valves\n\n- Valves control the pressure"),
    )
    assert heading_times(blocks, LECTURE) == [[], [24.0]]


def test_content_words_drop_filler_endings_and_small_numbers():
    assert content_words("The pumps were pumping, like, 24 liters... one or two!") == {
        "pump",
        "liter",
        "#24",
    }
    assert content_words("twenty four liters") == {"liter", "#24"}
