"""Notes and Summary keep their saved Markdown: only what the student changes is
rewritten, Read shows the saved source, and the text box never loads files."""

from __future__ import annotations

import json
import os
import struct
import zlib

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QTextCursor, QTextDocument  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from test_reading_view import FakeReadView  # noqa: E402
from test_transcript_view import _create_synthetic_lecture, _write_derived  # noqa: E402

from audio_transcriber import desktop_ui  # noqa: E402
from audio_transcriber.desktop_markdown import LoadedMarkdown, set_markdown  # noqa: E402
from audio_transcriber.desktop_math import reading_html  # noqa: E402
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.export import prepare_export  # noqa: E402
from audio_transcriber.math_text import find_formulas  # noqa: E402
from audio_transcriber.versions import load_user_text, save_user_text  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")

LONG_LINE = (
    "This line is deliberately much longer than eighty characters so that a writer which "
    "wraps text would move its last words onto a second line."
)
CASES = {
    "code": "Paths `C:\\data\\x_1` and `a*b` and `\\(x_1\\)` stay as typed.",
    "heading": "## The *main* idea",
    "table": "| a | b |\n|:--|--:|\n| 1 | 2 |",
    "hard break": "First line  \nsecond line\\\nthird line",
    "quote": "> quoted one\n> quoted two",
    "long line": LONG_LINE,
    "escaped dollars": "Price \\$x^2\\$ and \\\\(a_b\\\\) are text.",
    "code inside dollars": "Cost $a=`b$` here",
    "soft breaks": "one\ntwo\nthree",
    "entities": "AT&amp;T &copy; 2026",
    "list": "- first\n- second\n  - nested",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "models").mkdir()
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    select(result.cleanup_style, "off")
    result.format_style.setCurrentIndex(result.format_style.findData("off"))
    result.background_enabled = False
    yield result
    result.dirty = False
    result.close()


@pytest.fixture
def reading(window, monkeypatch):
    monkeypatch.setattr(desktop_ui, "reading_view_available", lambda: True)
    views: list[FakeReadView] = []

    def make() -> FakeReadView:
        views.append(FakeReadView())
        return views[-1]

    monkeypatch.setattr(window, "_new_read_view", make)
    return views


def _summary(window, text: str, session_id: str = "lec-src") -> None:
    _create_synthetic_lecture(window.store, session_id, "Source")
    _write_derived(
        window.store,
        session_id,
        "summary",
        text,
        {"revision_id": "sum-src", "source_layer": "formatted"},
    )
    window.refresh()
    window.show()
    window._show_layer("Summary")


def _type_at_end(window, typed: str) -> None:
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)
    window.transcript.insertPlainText(typed)
    assert window.dirty


def _saved(window, session_id: str = "lec-src") -> str:
    copy = load_user_text(window.store, session_id, "summary", based_on_revision="sum-src")
    assert copy is not None
    return copy.text


def _reload(window) -> None:
    window.rendered_key = None
    window.show_selected()
    assert not window.dirty


@pytest.mark.parametrize("case", list(CASES))
def test_untouched_markdown_is_saved_exactly_through_repeated_edits(app, window, case):
    original = CASES[case] + "\n\nEdit here."
    _summary(window, original)
    for cycle in range(1, 4):
        _type_at_end(window, "x")
        assert window._save_edits()
        saved = _saved(window)
        assert saved == original + "x" * cycle
        _reload(window)


def test_an_edit_inside_a_block_keeps_the_rest_of_its_source(app, window):
    original = "| a | b |\n|:--|--:|\n| 1 | 2 |\n\n" + LONG_LINE + "\n\none\ntwo `C:\\x`"
    _summary(window, original)
    document = window.transcript.document()
    for word, replacement in (("deliberately", "intentionally"), ("two", "zwei")):
        cursor = document.find(word)
        assert not cursor.isNull()
        cursor.insertText(replacement)
    assert window._save_edits()
    expected = original.replace("deliberately", "intentionally").replace("two", "zwei")
    assert _saved(window) == expected


def _edit(source: str, change) -> tuple[str, QTextDocument]:
    """Load `source` as the text box would, apply `change(document)`, and save."""
    document = QTextDocument()
    set_markdown(document, source)
    loaded = LoadedMarkdown(document, source)
    assert loaded.markdown(document) == source
    change(document)
    return loaded.markdown(document), document


def _replace(word: str, replacement: str):
    def change(document: QTextDocument) -> None:
        cursor = document.find(word)
        assert not cursor.isNull(), word
        cursor.insertText(replacement)

    return change


def _shown(markdown: str) -> str:
    document = QTextDocument()
    set_markdown(document, markdown)
    return document.toPlainText()


ALL_CASES = "\n\n".join(CASES.values()) + "\n"


def test_a_typo_fixed_inside_any_block_changes_only_that_word():
    for word, replacement in (
        ("deliberately", "intentionally"),
        ("quoted two", "quoted 2"),
        ("Price", "Cost"),
        ("Paths", "Folders"),
        ("second line", "2nd line"),
        ("nested", "inner"),
        ("main", "core"),
        ("three", "drei"),
    ):
        saved, document = _edit(ALL_CASES, _replace(word, replacement))
        assert saved == ALL_CASES.replace(word, replacement, 1), word
        assert _shown(saved) == document.toPlainText()


def test_new_and_removed_paragraphs_leave_the_rest_exactly():
    def split(document: QTextDocument) -> None:
        cursor = document.find("eighty characters")
        cursor.clearSelection()
        cursor.insertBlock()

    saved, document = _edit(ALL_CASES, split)
    first, second = LONG_LINE.split(" eighty characters", 1)
    assert saved == ALL_CASES.replace(LONG_LINE, f"{first} eighty characters\n\n{second.lstrip()}")

    def remove(document: QTextDocument) -> None:
        cursor = document.find("Cost $a=b$ here")
        cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
        cursor.removeSelectedText()

    saved, _ = _edit(ALL_CASES, remove)
    assert saved == ALL_CASES.replace(CASES["code inside dollars"] + "\n\n", "")


def test_windows_line_endings_stay_in_untouched_text():
    source = ALL_CASES.replace("\n", "\r\n")
    saved, _ = _edit(source, _replace("Price", "Cost"))
    assert saved == source.replace("Price", "Cost")


def test_typed_link_syntax_stays_text_and_typed_brackets_stay_plain():
    saved, document = _edit("Start.\n", _replace("Start.", "See [ref 3] and [x](y) and a_b_c."))
    assert "[ref 3]" in saved  # Brackets that cannot form a link are not escaped.
    assert _shown(saved) == document.toPlainText() == "See [ref 3] and [x](y) and a_b_c."


def test_notes_with_play_links_keep_their_headings_through_edits(app, window):
    _create_synthetic_lecture(window.store, "lec-notes", "Notes")
    notes = "## The *main* idea\n\nPaths `C:\\data\\x_1` stay.\n\nEdit here."
    _write_derived(
        window.store,
        "lec-notes",
        "formatted",
        notes,
        {"revision_id": "fmt-notes", "style": "mixed", "source_layer": "ai"},
    )
    window.refresh()
    window.show()
    window._show_layer("Formatted")
    first = None
    for cycle in range(1, 4):
        _type_at_end(window, "x")
        assert window._save_edits()
        copy = load_user_text(window.store, "lec-notes", "formatted", based_on_revision="fmt-notes")
        assert copy is not None
        first = first or copy.text[:-cycle]
        assert copy.text == first + "x" * cycle
        assert "## The *main* idea" in copy.text and "`C:\\data\\x_1`" in copy.text
        assert "](seek:" in copy.text  # The play links stay with their headings.
        _reload(window)


def test_typed_markdown_characters_and_formulas_save_as_shown(app, window):
    _summary(window, "Start.")
    _type_at_end(window, " A*b, [ref 3], AT&T and \\(x_1\\) plus $y^2$ cost $5.")
    assert window._save_edits()
    _reload(window)
    shown = window.transcript.toPlainText()
    assert shown == "Start. A*b, [ref 3], AT&T and \\(x_1\\) plus $y^2$ cost $5."
    saved = _saved(window)
    assert [f.source(saved) for f in find_formulas(saved)] == ["\\(x_1\\)", "$y^2$"]


def test_read_edit_read_without_typing_changes_nothing(app, window, reading):
    original = CASES["code"] + "\n\n" + CASES["escaped dollars"] + "\n\n" + CASES["heading"]
    _summary(window, original)
    window.toggle_reading()
    [view] = reading
    first = view.shown[-1]
    assert "C:\\data\\x_1" in first["html"] and "C:\\\\data" not in first["html"]
    assert "a*b" in first["html"] and "a\\*b" not in first["html"]
    assert first["formulas"] == []  # The escaped dollars and code are not formulas.
    assert "<em>main</em>" in first["html"]
    for _ in range(3):
        window.toggle_reading()
        assert not window.dirty
        window.toggle_reading()
        assert view.shown[-1]["html"] == first["html"]
        assert view.shown[-1]["formulas"] == first["formulas"]
    assert not window.dirty
    window.toggle_reading()
    assert window._save_edits()
    assert load_user_text(window.store, "lec-src", "summary", based_on_revision="sum-src") is None


def test_read_shows_unsaved_typing_from_the_kept_source(app, window, reading):
    _summary(window, CASES["code"] + "\n\nEdit here.")
    _type_at_end(window, " More \\(\\gamma\\).")
    window.toggle_reading()
    shown = reading[0].shown[-1]
    assert "C:\\data\\x_1" in shown["html"] and "C:\\\\data" not in shown["html"]
    assert [f["source"] for f in shown["formulas"]] == ["\\(\\gamma\\)"]


def test_a_quoted_display_formula_has_no_quote_markers():
    text = "> $$\n> x^2 +\n> y\n> $$"
    [formula] = find_formulas(text)
    assert formula.tex == "\nx^2 +\ny\n"
    assert formula.source(text) == text[2:]  # Saved as written, markers included.
    html, formulas = reading_html(text)
    assert formulas[0]["tex"] == "\nx^2 +\ny\n"


def test_exports_of_an_edited_copy_have_the_text_the_student_sees(app, window):
    _create_synthetic_lecture(window.store, "lec-export", "Export")
    _write_derived(
        window.store,
        "lec-export",
        "summary",
        "Start.",
        {"revision_id": "sum-export", "source_layer": "formatted"},
    )
    # A copy saved by the earlier writer, which escaped what it did not need to.
    old = "See C:\\\\Users, \\[ref 3], AT\\&T and \\#1 with `C:\\\\x` and \\(a\\_1\\)."
    save_user_text(window.store, "lec-export", "summary", old, None, based_on_revision="sum-export")
    text = prepare_export(window.store, "lec-export", "summary", "text")
    assert text == "See C:\\Users, [ref 3], AT&T and #1 with `C:\\\\x` and \\(a\\_1\\).\n"
    payload = json.loads(prepare_export(window.store, "lec-export", "summary", "json"))
    assert payload["text"] == text.strip()
    markdown = prepare_export(window.store, "lec-export", "summary", "markdown")
    assert old in markdown  # Markdown export stays Markdown.


def _png(path):
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\x00\x00")
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )
    return path


def test_the_text_box_never_loads_local_images(app, window, tmp_path, monkeypatch):
    image = _png(tmp_path / "secret.png")
    url = QUrl.fromLocalFile(str(image))
    text = (
        f"Look ![x]({image.as_posix()}) and ![y]({url.toString()}) here.\n\n"
        "Share ![z](//host/share/x.png)."
    )
    requested: list[str] = []
    original = QTextDocument.loadResource

    def spy(self, kind, name):
        requested.append(name.toString())
        return original(self, kind, name)

    monkeypatch.setattr(QTextDocument, "loadResource", spy)
    _summary(window, text)
    window.resize(900, 700)
    for _ in range(4):
        app.processEvents()
    window.transcript.viewport().repaint()
    document = window.transcript.document()
    assert document.resource(QTextDocument.ResourceType.ImageResource, url) is None
    assert window.transcript.loadResource(QTextDocument.ResourceType.ImageResource, url) is None
    shown = document.toPlainText()
    assert f"![x]({image.as_posix()})" in shown and "![z](//host/share/x.png)" in shown
    assert "\ufffc" not in shown
    assert not requested
    _type_at_end(window, "!")
    assert window._save_edits()
    assert _saved(window) == text + "!"  # The image Markdown stays as written.


@pytest.mark.skipif(
    os.environ.get("AUDIO_TRANSCRIBER_TEST_WEBENGINE") != "1",
    reason="set AUDIO_TRANSCRIBER_TEST_WEBENGINE=1 to start Qt WebEngine",
)
def test_real_reading_view_shows_the_saved_source_as_written(app):
    from PySide6.QtCore import QEventLoop, QTimer

    from audio_transcriber.desktop_reader import ReadView

    view = ReadView()
    view.resize(700, 500)
    view.show()
    loop = QEventLoop()
    results: list[object] = []
    view.rendered.connect(lambda ok, bad: (results.append((ok, bad)), loop.quit()))
    view.failed.connect(lambda message: (results.append(message), loop.quit()))
    source = "\n\n".join(
        (CASES["code"], CASES["escaped dollars"], CASES["code inside dollars"], "Real \\(x_1\\).")
    )
    html, formulas = reading_html(source)
    view.show_document(
        html, formulas, {}, zoom=1.0, scroll=0.0, summary=False, seek_allowed=lambda s: True
    )
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    assert results == [(1, 0)]  # Only the real formula is typeset.
    found: list[str] = []
    view.page().runJavaScript(
        "document.body.innerText", 0, lambda value: (found.append(value), loop.quit())
    )
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    body = found[0]
    assert "C:\\data\\x_1" in body and "a*b" in body and "\\(x_1\\)" in body
    assert "$x^2$" in body and "\\(a_b\\)" in body and "Cost $a=b$ here" in body
    view.close()
    view.deleteLater()
