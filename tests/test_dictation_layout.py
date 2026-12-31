"""Focused tests for Live dictation layout, geometry persistence, and wheel guard."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from audio_transcriber.desktop_dictation import DictationWindow  # noqa: E402
from audio_transcriber.desktop_setup import select  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.desktop_widgets import (  # noqa: E402
    encode_geometry,
    install_wheel_guard,
    restore_usable_geometry,
)

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    guard = install_wheel_guard(application)
    yield application
    application.removeEventFilter(guard)
    guard.setParent(None)
    guard.deleteLater()


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "models").mkdir()
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    result.model.addItem("Test fixture", "mock")
    result.model.setCurrentIndex(result.model.findData("mock"))
    select(result.cleanup_style, "off")
    result.format_style.setCurrentIndex(result.format_style.findData("off"))
    result.background_enabled = False
    yield result
    result.close()


@pytest.fixture
def dictation(window):
    window.open_dictation()
    result = window.dictation_window
    result.model.setCurrentIndex(result.model.findData("mock"))
    select(result.cleanup, "off")
    yield result
    result.close()


def _wheel_event(target: QWidget, delta_y: int = -120) -> QWheelEvent:
    center = target.rect().center()
    return QWheelEvent(
        QPointF(center),
        QPointF(target.mapToGlobal(center)),
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_dictation_default_size_matches_lecture_window_within_screen(dictation):
    avail = dictation.screen().availableGeometry()
    assert dictation.DEFAULT_SIZE == (1100, 760)
    expected_w = min(1100, max(360, avail.width() - 48))
    expected_h = min(760, max(280, avail.height() - 64))
    assert dictation.size().toTuple() == (expected_w, expected_h)
    assert dictation.width() <= avail.width()
    assert dictation.height() <= avail.height()


def test_dictation_responsive_two_column_layout_and_small_screen_scroll(app, dictation):
    dictation.show()
    dictation.resize(1100, 760)
    app.processEvents()
    app.processEvents()

    assert dictation._two_columns is True
    assert dictation.scroll_area.verticalScrollBar().maximum() == 0
    assert dictation.scroll_area.horizontalScrollBar().maximum() == 0
    assert dictation._primary_column.x() < dictation._settings_column.x()
    assert dictation._primary_column.width() >= dictation._settings_column.width()

    titles = {box.title() for box in dictation.findChildren(QGroupBox)}
    expected_groups = {
        "Recording",
        "History",
        "Recording sounds",
        "Shortcuts",
        "Cleanup and models",
        "Cleanup by program",
    }
    assert expected_groups <= titles

    # Narrow / short size collapses to single column with vertical scroll and no horizontal scroll.
    dictation.resize(600, 360)
    app.processEvents()
    app.processEvents()
    assert dictation._two_columns is False
    assert dictation._settings_column.y() > dictation._primary_column.y()
    assert dictation.scroll_area.horizontalScrollBar().maximum() == 0
    assert dictation.scroll_area.verticalScrollBar().maximum() > 0

    for control in (
        dictation.cues.preview,
        dictation.history_button,
        dictation.model,
        dictation.rules,
    ):
        dictation.scroll_area.ensureWidgetVisible(control)
        app.processEvents()
        viewport = dictation.scroll_area.viewport()
        assert viewport.rect().contains(control.mapTo(viewport, control.rect().center()))


def test_dictation_geometry_persists_and_clamps_to_screen(app, window, dictation):
    dictation.show()
    dictation.resize(980, 680)
    dictation.move(12, 16)
    app.processEvents()
    dictation.close()

    saved = json.loads(dictation.settings_path.read_text(encoding="utf-8"))
    assert isinstance(saved.get("window_geometry"), str) and saved["window_geometry"]

    reopened = DictationWindow(window)
    reopened.show()
    app.processEvents()
    avail = reopened.screen().availableGeometry()
    assert reopened.width() <= avail.width()
    assert reopened.height() <= avail.height()
    assert avail.contains(reopened.frameGeometry().center())
    reopened.close()

    # Offscreen / oversized saved geometry is clamped cleanly into the active screen.
    oversized = QWidget()
    oversized.resize(2400, 1800)
    oversized.move(9000, 9000)
    encoded = encode_geometry(oversized)
    clamped = QWidget()
    assert restore_usable_geometry(clamped, encoded, (1100, 760))
    clamped_avail = clamped.screen().availableGeometry()
    assert clamped.width() <= clamped_avail.width()
    assert clamped.height() <= clamped_avail.height()
    assert clamped_avail.contains(clamped.frameGeometry().center())

    # Invalid geometry falls back to default size without crashing.
    fallback = QWidget()
    assert not restore_usable_geometry(fallback, "not-valid-hex", (1100, 760))


def test_dictation_corrupt_settings_are_not_overwritten_on_close(app, window, dictation):
    dictation.root.mkdir(parents=True, exist_ok=True)
    dictation.settings_path.write_text("{corrupt", encoding="utf-8")
    broken = DictationWindow(window)
    broken.show()
    app.processEvents()
    broken.close()
    assert dictation.settings_path.read_text(encoding="utf-8") == "{corrupt"


def test_wheel_guard_protects_dictation_and_table_selectors_while_scrolling(app, dictation):
    dictation.resize(600, 360)
    dictation.show()
    app.processEvents()

    assert dictation.cleanup.count() >= 2
    before_index = dictation.cleanup.currentIndex()
    dictation.cleanup.setFocus()
    dictation.scroll_area.verticalScrollBar().setValue(0)
    dictation.scroll_area.ensureWidgetVisible(dictation.cleanup)
    app.processEvents()
    sb_before = dictation.scroll_area.verticalScrollBar().value()

    app.sendEvent(dictation.cleanup, _wheel_event(dictation.cleanup, -120))
    app.processEvents()
    assert dictation.cleanup.currentIndex() == before_index
    assert dictation.scroll_area.verticalScrollBar().value() > sb_before

    # Dynamically created combo box in Cleanup by program is also protected.
    rule_combo = dictation.rules.cellWidget(0, 1)
    assert isinstance(rule_combo, QComboBox)
    rule_before = rule_combo.currentIndex()
    dictation.scroll_area.verticalScrollBar().setValue(0)
    app.sendEvent(rule_combo, _wheel_event(rule_combo, -120))
    app.processEvents()
    assert rule_combo.currentIndex() == rule_before
    assert dictation.scroll_area.verticalScrollBar().value() > 0

    # Keyboard navigation still changes an enabled selector, and open popup stays usable.
    before_days = dictation.keep_days.currentIndex()
    dictation.scroll_area.verticalScrollBar().setValue(0)
    dictation.scroll_area.ensureWidgetVisible(dictation.keep_days)
    app.processEvents()
    sb_days = dictation.scroll_area.verticalScrollBar().value()
    app.sendEvent(dictation.keep_days, _wheel_event(dictation.keep_days, -120))
    app.processEvents()
    assert dictation.keep_days.currentIndex() == before_days
    assert dictation.scroll_area.verticalScrollBar().value() > sb_days

    dictation.keep_days.setFocus()
    QTest.keyClick(dictation.keep_days, Qt.Key.Key_Down)
    assert dictation.keep_days.currentIndex() != before_days

    dictation.keep_days.showPopup()
    app.processEvents()
    assert dictation.keep_days.view().isVisible()
    sb_popup = dictation.scroll_area.verticalScrollBar().value()
    app.sendEvent(dictation.keep_days, _wheel_event(dictation.keep_days, -120))
    app.processEvents()
    assert dictation.scroll_area.verticalScrollBar().value() == sb_popup
    dictation.keep_days.hidePopup()


def test_wheel_guard_global_and_spinboxes_scroll_container_and_keep_keyboard(app):
    scroll = QScrollArea()
    scroll.resize(320, 140)
    content = QWidget()
    layout = QVBoxLayout(content)
    combo = QComboBox()
    combo.addItems(["One", "Two", "Three"])
    spin = QSpinBox()
    spin.setValue(10)
    dspin = QDoubleSpinBox()
    dspin.setValue(3.5)
    layout.addWidget(combo)
    layout.addWidget(spin)
    layout.addWidget(dspin)
    for _ in range(8):
        layout.addWidget(QComboBox())
    scroll.setWidget(content)
    scroll.setWidgetResizable(True)
    scroll.show()
    app.processEvents()

    assert install_wheel_guard(app) is install_wheel_guard(app)
    try:
        # Closed combo wheel scrolls the scroll area without changing selection.
        scroll.verticalScrollBar().setValue(0)
        app.sendEvent(combo, _wheel_event(combo, -120))
        app.processEvents()
        assert combo.currentIndex() == 0
        assert scroll.verticalScrollBar().value() > 0

        # Spin box (both outer widget and internal QLineEdit) ignores wheel and scrolls container.
        scroll.verticalScrollBar().setValue(0)
        app.sendEvent(spin.lineEdit(), _wheel_event(spin.lineEdit(), -120))
        app.processEvents()
        assert spin.value() == 10
        assert scroll.verticalScrollBar().value() > 0

        scroll.verticalScrollBar().setValue(0)
        app.sendEvent(dspin, _wheel_event(dspin, -120))
        app.processEvents()
        assert dspin.value() == 3.5
        assert scroll.verticalScrollBar().value() > 0

        # Keyboard still works on spin boxes and combo boxes.
        spin.setFocus()
        QTest.keyClick(spin, Qt.Key.Key_Up)
        assert spin.value() == 11
        dspin.setFocus()
        QTest.keyClick(dspin, Qt.Key.Key_Down)
        assert dspin.value() == 2.5
    finally:
        scroll.close()
