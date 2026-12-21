"""Short windows scroll, Notes and Summary formulas read and edit as LaTeX, and the
reading view stays offline and safe."""

from __future__ import annotations

import json
import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QFont, QTextDocument, QTextFormat, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from test_transcript_view import _create_synthetic_lecture, _write_derived  # noqa: E402

from audio_transcriber import desktop_ui  # noqa: E402
from audio_transcriber.desktop_math import (  # noqa: E402
    LINE_SEPARATOR,
    document_markdown,
    reading_html,
    set_markdown,
)
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import EDITOR_MIN_HEIGHT, LectureWindow  # noqa: E402
from audio_transcriber.versions import load_user_text  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")

NOTES = (
    "## Phase \\(\\phi\\)\n\n"
    "The ratio is \\[\\phi = \\frac{n \\times a \\times b}{k}\\] for each *run*.\n\n"
    "- Greek \\(\\alpha_1 + \\beta^2\\) and $x_i^2$, not $5 or $10.\n"
    "- An integral \\(\\int_0^1 f(x)\\,dx\\).\n"
)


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


def settle(app, rounds: int = 4) -> None:
    for _ in range(rounds):
        app.processEvents()


def wheel(target: QWidget, notches: int) -> QWheelEvent:
    centre = QPointF(target.width() / 2, target.height() / 2)
    return QWheelEvent(
        centre,
        QPointF(target.mapToGlobal(centre.toPoint())),
        QPoint(0, 0),
        QPoint(0, 120 * notches),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


# -- short windows ------------------------------------------------------------------


@pytest.mark.parametrize("collapsed", [False, True], ids=["library", "no-library"])
def test_a_short_window_scrolls_the_page_to_a_usable_editor(app, window, collapsed):
    _create_synthetic_lecture(window.store, "lec-short", "Short")
    window.refresh()
    window.show()
    window.set_library_collapsed(collapsed)
    window.resize(640, 420)
    settle(app)
    bar = window.page_scroll.verticalScrollBar()
    assert bar.maximum() > 0  # The page scrolls instead of squeezing the text.
    assert window.page_scroll.horizontalScrollBar().maximum() == 0
    assert window.transcript.height() >= EDITOR_MIN_HEIGHT
    assert window.menuBar().isVisible()
    assert window.status.isVisible()  # Status stays below the scrolling page.
    window.page_scroll.ensureWidgetVisible(window.transcript)
    settle(app)
    top = window.transcript.mapTo(window.page_scroll.viewport(), QPoint(0, 0)).y()
    assert top + EDITOR_MIN_HEIGHT <= window.page_scroll.viewport().height() + bar.maximum()

    window.resize(1100, 760)
    settle(app)
    assert bar.maximum() == 0  # Ordinary sizes need no outer scroll bar.
    assert window.transcript.height() > EDITOR_MIN_HEIGHT


def test_long_recording_names_do_not_widen_the_page(app, window):
    window.show()
    window.resize(700, 600)
    settle(app)
    before = window.page_scroll.widget().minimumSizeHint().width()
    window.details.setText("Recording_2026-12-20_15-30-22_" * 12 + ".m4a · Ready")
    settle(app)
    assert window.page_scroll.widget().minimumSizeHint().width() == before
    assert window.page_scroll.horizontalScrollBar().maximum() == 0


def test_the_wheel_moves_on_to_the_page_at_the_editor_end(app, window):
    _create_synthetic_lecture(window.store, "lec-wheel", "Wheel")
    window.refresh()
    window.show()
    window.resize(640, 420)
    settle(app)
    window.transcript.setPlainText("Line\n" * 400)
    settle(app)
    editor_bar = window.transcript.verticalScrollBar()
    page_bar = window.page_scroll.verticalScrollBar()
    editor_bar.setValue(editor_bar.maximum())
    page_bar.setValue(0)
    QApplication.sendEvent(window.transcript.viewport(), wheel(window.transcript.viewport(), -1))
    assert editor_bar.value() == editor_bar.maximum()
    assert page_bar.value() > 0  # The editor was at its end, so the page scrolled.


def test_the_wheel_over_the_player_scrolls_the_page_not_the_position(app, window):
    window.show()
    window.resize(640, 420)
    settle(app)
    slider = window.player.slider
    slider.setRange(0, 1000)
    slider.setValue(500)
    page_bar = window.page_scroll.verticalScrollBar()
    page_bar.setValue(0)
    window.setFocus()
    QApplication.sendEvent(slider, wheel(slider, -1))
    assert slider.value() == 500
    assert page_bar.value() > 0


# -- formulas in the text box ---------------------------------------------------------


def test_the_text_box_shows_and_saves_formulas_exactly(app):
    document = QTextDocument()
    set_markdown(document, NOTES)
    shown = document.toPlainText()
    assert "\\(\\phi\\)" in shown
    assert "\\[\\phi = \\frac{n \\times a \\times b}{k}\\]" in shown
    assert "$x_i^2$" in shown and "$5 or $10" in shown
    saved = document_markdown(document)
    for formula in (
        "\\(\\phi\\)",
        "\\[\\phi = \\frac{n \\times a \\times b}{k}\\]",
        "\\(\\alpha_1 + \\beta^2\\)",
        "$x_i^2$",
        "\\(\\int_0^1 f(x)\\,dx\\)",
    ):
        assert formula in saved
    assert "*run*" in saved  # Ordinary Markdown is still Markdown.


@pytest.mark.parametrize("with_formulas", [True, False])
def test_emphasis_is_saved_even_when_the_font_has_no_italic_or_bold_face(
    app, monkeypatch, with_formulas
):
    """Qt's Markdown writer goes by the font actually found; with no italic or bold face
    (Windows' offscreen platform, or such a font) it would save *run* as plain run."""
    from audio_transcriber import desktop_math

    text = (NOTES if with_formulas else "Plain notes.\n\n") + (
        "Keep *this*, **that** and ***both***, with `*code*` left alone.\n"
    )
    document = QTextDocument()
    set_markdown(document, text)
    expected = document_markdown(document)

    def no_faces(fmt):
        italic = fmt.fontItalic()
        bold = fmt.fontWeight() >= QFont.Weight.Bold
        return "*" * (italic + 2 * bold)

    monkeypatch.setattr(desktop_math, "_lost_marker", no_faces)
    saved = document_markdown(document)
    # The same Markdown; Qt may wrap a line one word earlier or later.
    assert "".join(saved.split()) == "".join(expected.split())
    for marked in ("*this*", "**that**", "***both***"):
        assert marked in saved
    if with_formulas:
        assert "*run*" in saved and "\\(\\phi\\)" in saved
        assert saved.startswith("## Phase")  # A heading adds no bold markers.


def test_a_multiline_display_formula_stays_one_paragraph_and_keeps_its_lines():
    document = QTextDocument()
    text = "Before.\n\n\\[\na = b\n\\]\n\nAfter."
    set_markdown(document, text)
    assert LINE_SEPARATOR in document.toRawText()
    assert "\\[\na = b\n\\]" in document_markdown(document)


def test_reading_html_keeps_only_plain_tags_and_formula_data():
    markdown = (
        "<script>alert(1)</script> <b onclick=x>raw</b>\n\n"
        "[site](https://example.com) ![pic](https://example.com/a.png) "
        "[▶ 0:12](seek:12.00) [▶ 9:99](seek:9999.00)\n\n" + NOTES
    )
    html, formulas = reading_html(markdown, lambda h: "12.00" if h == "seek:12.00" else None)
    tags = re.findall(r"<[^>]*>", html)
    assert not any("script" in tag or "onclick" in tag or tag.startswith("<b ") for tag in tags)
    assert "&lt;script&gt;" in html  # Raw HTML shows as text.
    assert "https://" not in html and "<img" not in html
    assert html.count('data-seek="12.00"') == 1 and "9999" not in html.split("data-seek")[-1]
    assert "style=" not in html and "href" not in html
    assert [f["display"] for f in formulas] == [False, True, False, False, False]
    assert formulas[1]["tex"] == "\\phi = \\frac{n \\times a \\times b}{k}"
    assert formulas[3]["source"] == "$x_i^2$"
    assert html.count('class="math') == len(formulas)
    assert "\\frac" not in html  # Formulas travel as data, not markup.


# -- the reading view ---------------------------------------------------------------


class FakeReadView(QWidget):
    seek = Signal(float)
    failed = Signal(str)
    rendered = Signal(int, int)
    zoom_step = Signal(int)
    edit_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.shown: list[dict[str, object]] = []
        self.cleared = 0
        self.zoom = 1.0
        self.found: list[str] = []
        self.overscroll = None

    def show_document(self, html, formulas, theme, *, zoom, scroll, summary, seek_allowed):
        self.shown.append(
            {
                "html": html,
                "formulas": formulas,
                "seek": seek_allowed,
                "theme": theme,
                "summary": summary,
            }
        )
        return len(self.shown)

    def clear_document(self):
        self.cleared += 1

    def scroll_fraction(self):
        return 0.5

    def setZoomFactor(self, zoom):  # noqa: N802
        self.zoom = zoom

    def set_theme(self, theme):
        pass

    def findText(self, text):  # noqa: N802
        self.found.append(text)


@pytest.fixture
def reading(window, monkeypatch):
    monkeypatch.setattr(desktop_ui, "reading_view_available", lambda: True)
    views: list[FakeReadView] = []

    def make() -> FakeReadView:
        views.append(FakeReadView())
        return views[-1]

    monkeypatch.setattr(window, "_new_read_view", make)
    return views


def _math_lecture(window) -> None:
    _create_synthetic_lecture(window.store, "lec-math", "Math")
    _write_derived(
        window.store,
        "lec-math",
        "formatted",
        NOTES,
        {"revision_id": "fmt-math", "style": "mixed", "source_layer": "ai"},
    )
    window.refresh()


def test_notes_with_formulas_open_in_read_and_switch_to_editable_source(app, window, reading):
    _math_lecture(window)
    window.show()
    window._show_layer("Formatted")
    settle(app)
    [view] = reading
    assert window.reading and window.text_stack.currentWidget() is view
    assert window.read_button.text() == "Edit"
    assert len(view.shown[-1]["formulas"]) == 5
    window.toggle_reading()
    assert not window.reading and window.text_stack.currentWidget() is window.transcript
    assert "\\[\\phi = \\frac{n \\times a \\times b}{k}\\]" in window.transcript.toPlainText()
    assert not window.dirty  # Switching changes nothing that is saved.
    assert view.cleared == 1

    # Unsaved typing is read as typed, and stays unsaved until the usual save.
    window.transcript.moveCursor(window.transcript.textCursor().MoveOperation.End)
    window.transcript.insertPlainText(" Plus \\(\\gamma\\).")
    assert window.dirty
    window.toggle_reading()
    assert window.reading and len(view.shown[-1]["formulas"]) == 6
    assert window.transcript.document().isUndoAvailable()
    assert window._save_edits()
    saved = load_user_text(window.store, "lec-math", "formatted", based_on_revision="fmt-math")
    assert saved is not None and "\\(\\gamma\\)" in saved.text
    assert "\\[\\phi = \\frac{n \\times a \\times b}{k}\\]" in saved.text

    # Zoom, find and the Edit request reach the reading view.
    window.set_text_size(21)
    assert view.zoom == 1.5
    window.search.setText("ratio")
    window.find_text()
    assert view.found == ["ratio"]
    view.edit_requested.emit()
    assert not window.reading


def test_play_links_in_read_are_checked_against_the_recording_shown(app, window, reading):
    _math_lecture(window)
    window.show()
    window._show_layer("Formatted")
    settle(app)
    [view] = reading
    allowed = view.shown[-1]["seek"]
    assert allowed(0.0)
    window._show_layer("Raw")  # Another version: the old document's links are dead.
    assert not window.reading
    assert not allowed(0.0)


def test_summary_without_formulas_opens_in_the_text_box_and_read_is_offered(app, window, reading):
    _create_synthetic_lecture(window.store, "lec-plain", "Plain")
    window.refresh()
    window.show()
    window._show_layer("Summary")
    settle(app)
    assert not window.reading and not reading  # Nothing loaded without a formula.
    assert window.read_button.isVisibleTo(window)
    window.toggle_reading()
    assert window.reading and reading[0].shown[-1]["formulas"] == []
    window._show_layer("Raw")
    assert not window.read_button.isVisibleTo(window)


SUMMARY = (
    "The lecture opens with how valves set the pressure in a pipe, and why each one "
    "must be sized for the flow it carries.\n\n"
    "Next it compares gate and globe valves, weighing cost against control.\n\n"
    "- Gate valves open fully.\n"
    "- Globe valves throttle well.\n\n"
    "It closes with the budget vote set for Friday."
)


def test_every_summary_paragraph_has_one_size_and_uses_the_full_width(app, window, reading):
    _create_synthetic_lecture(window.store, "lec-sum", "Summary sizes")
    _write_derived(
        window.store,
        "lec-sum",
        "summary",
        SUMMARY,
        {"revision_id": "sum-sizes", "source_layer": "formatted"},
    )
    window.refresh()
    window.show()
    window.resize(1400, 800)
    window._show_layer("Summary")
    settle(app)
    document = window.transcript.document()
    sizes = set()
    paragraphs = 0
    block = document.begin()
    while block.isValid():
        if block.text().strip():
            paragraphs += 1
            fragments = block.begin()
            while not fragments.atEnd():
                fmt = fragments.fragment().charFormat()
                sizes.add(fmt.intProperty(QTextFormat.Property.FontSizeAdjustment))
                fragments += 1
            # The even line spacing and paragraph gaps stay.
            assert block.blockFormat().lineHeight() == 112
            assert block.blockFormat().bottomMargin() in (12, 6)
        block = block.next()
    assert paragraphs == 5 and sizes == {0}
    margins = window.transcript.viewportMargins()
    assert (margins.left(), margins.right()) == (0, 0)  # No narrow reading column.

    window.toggle_reading()
    shown = reading[0].shown[-1]
    assert shown["summary"] is True
    assert "--reading-width" not in shown["theme"]
    window.set_text_size(21)  # A new size keeps the full width too.
    assert window.transcript.viewportMargins().right() == 0


def test_a_reading_view_failure_keeps_the_text_box_and_the_text(app, window, reading):
    _math_lecture(window)
    window.show()
    window._show_layer("Formatted")
    settle(app)
    before = window.transcript.toPlainText()
    reading[0].failed.emit("The reading view could not load.")
    assert not window.reading and window.read_button.isHidden()
    assert window.transcript.toPlainText() == before
    assert "unchanged" in window.status.text()


def test_without_webengine_notes_stay_in_the_text_box(app, window, monkeypatch):
    monkeypatch.setattr(desktop_ui, "reading_view_available", lambda: False)
    _math_lecture(window)
    window.show()
    window._show_layer("Formatted")
    assert not window.reading and window.read_view is None
    assert "\\(\\phi\\)" in window.transcript.toPlainText()


def test_copy_all_keeps_formula_source(app, window):
    _math_lecture(window)
    window.show()
    window._show_layer("Formatted")
    window.copy_all()
    assert "\\(\\alpha_1 + \\beta^2\\)" in QApplication.clipboard().text()


@pytest.mark.skipif(
    os.environ.get("AUDIO_TRANSCRIBER_TEST_WEBENGINE") != "1",
    reason="set AUDIO_TRANSCRIBER_TEST_WEBENGINE=1 to start Qt WebEngine",
)
def test_real_reading_view_typesets_offline_and_shows_bad_formulas_as_source(app):
    from PySide6.QtCore import QEventLoop, QTimer

    from audio_transcriber.desktop_reader import ReadView

    view = ReadView()
    view.resize(700, 500)
    view.show()
    results: list[object] = []
    loop = QEventLoop()
    view.rendered.connect(lambda ok, bad: (results.append((ok, bad)), loop.quit()))
    view.failed.connect(lambda message: (results.append(message), loop.quit()))
    html, formulas = reading_html(NOTES + "\n\nBad \\(\\frac{1}{\\) here.")
    seen: list[float] = []
    view.seek.connect(seen.append)
    generation = view.show_document(
        html, formulas, {}, zoom=1.0, scroll=0.0, summary=False, seek_allowed=lambda s: True
    )
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    assert results == [(5, 1)]
    # Requests outside the bundled folder are refused; only the page reports clicks.
    view._seek_message(generation - 1, "1.00")
    view._seek_message(generation, "2.50")
    assert seen == [2.5]
    text: list[str] = []
    view.page().runJavaScript(
        "JSON.stringify([document.body.innerText, document.querySelectorAll('.katex').length])",
        0,
        lambda value: (text.append(value), loop.quit()),
    )
    loop.exec()
    body, typeset = json.loads(text[0])
    assert typeset == 5 and "\\frac{1}{" in body
    view.close()
    view.deleteLater()


@pytest.mark.skipif(
    os.environ.get("AUDIO_TRANSCRIBER_TEST_WEBENGINE") != "1",
    reason="set AUDIO_TRANSCRIBER_TEST_WEBENGINE=1 to start Qt WebEngine",
)
def test_real_reading_view_shows_every_summary_paragraph_at_one_size_full_width(app):
    from PySide6.QtCore import QEventLoop, QTimer

    from audio_transcriber.desktop_reader import ReadView

    view = ReadView()
    view.resize(1400, 500)
    view.show()
    loop = QEventLoop()
    view.rendered.connect(lambda ok, bad: loop.quit())
    view.failed.connect(lambda message: loop.quit())
    html, formulas = reading_html(SUMMARY + "\n\nAnd \\(\\phi\\) to end.")
    view.show_document(
        html, formulas, {}, zoom=1.0, scroll=0.0, summary=True, seek_allowed=lambda s: True
    )
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    found: list[str] = []
    view.page().runJavaScript(
        "JSON.stringify(["
        "Array.from(document.querySelectorAll('main p, main li'),"
        " e => getComputedStyle(e).fontSize),"
        "getComputedStyle(document.querySelector('main')).maxWidth,"
        "document.querySelector('main').getBoundingClientRect().width,"
        "document.body.clientWidth])",
        0,
        lambda value: (found.append(value), loop.quit()),
    )
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    sizes, max_width, main_width, body_width = json.loads(found[0])
    assert len(sizes) == 6 and len(set(sizes)) == 1
    assert max_width == "none" and main_width == body_width
    view.close()
    view.deleteLater()
