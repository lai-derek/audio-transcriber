"""Microphone dictation using Qt capture and the existing isolated CLI worker."""

from __future__ import annotations

import array
import json
import math
import re
import sys
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QByteArray,
    QEvent,
    QIODevice,
    QObject,
    QProcess,
    QSignalBlocker,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QCloseEvent, QHideEvent, QMouseEvent, QResizeEvent, QShowEvent
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices, QtAudio
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .acquisition import MANIFEST, cpu_only
from .ai_cleanup import DEFAULT_MODEL
from .config import PROCESSING_DEFAULTS
from .desktop_cues import RecordingCues
from .desktop_overlay import DictationOverlay
from .desktop_setup import (
    AI_DEVICES,
    CLEANUP_LEVELS,
    CPU_ONLY_HINT,
    DEVICE_HINT,
    SPEECH_DEVICES,
    add_choices,
    choice,
    model_choice,
    select,
)
from .desktop_shortcuts import ShortcutField
from .desktop_takes import DictationText, TakesView
from .desktop_widgets import encode_geometry, restore_usable_geometry
from .dictation import (
    DEFAULT_APP_RULES,
    DEFAULT_HOTKEY,
    DEFAULT_SPEECH_HOTKEY,
    DICTATION_RATE,
    HISTORY_DAYS,
    MAX_SECONDS,
    CapturePCM,
    DictationHistory,
    Hotkey,
    app_label,
    check_hotkey,
    history_days,
    normalize_capture,
    parse_hotkey,
    parse_rules,
    program_key,
    remove_takes,
    rule_level,
)
from .dictation_speech import LiveChunks
from .dictionary import SNIPPET_RESULT
from .insertion import FocusTarget
from .storage import SessionStore, atomic_json, safe_child
from .windows_dictation import WindowsInput

if TYPE_CHECKING:
    from .desktop_ui import LectureWindow


def set_saved_model(root: Path, model_id: str) -> None:
    """Change the saved dictation speech model while the window is closed.

    Without saved settings the window starts from the lecture window's model.
    """
    path = root / "settings.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError:
        return
    if isinstance(value, dict):
        atomic_json(path, {**value, "model": model_id})


class CheckLabel(QLabel):
    """A check box's text that wraps; clicking it toggles the box."""

    def __init__(self, text: str, box: QCheckBox) -> None:
        super().__init__(text)
        self.box = box
        self.setWordWrap(True)
        self.setBuddy(box)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(80)
        box.installEventFilter(self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.box.isEnabled():
            self.box.toggle()
            self.box.setFocus()
        super().mousePressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.box and event.type() == QEvent.Type.EnabledChange:
            self.setEnabled(self.box.isEnabled())
        return False


def wrapping_check(text: str, tip: str) -> tuple[QCheckBox, QWidget]:
    """A check box whose text wraps at narrow widths and large text sizes (a plain
    QCheckBox keeps its whole text on one line and widens the window)."""
    box = QCheckBox()
    box.setAccessibleName(text)
    box.setAccessibleDescription(tip)
    box.setToolTip(tip)
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)
    label = CheckLabel(text, box)
    label.setToolTip(tip)
    layout.addWidget(label, 1)
    return box, row


class Task(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, action: Callable[[], Any], parent: QDialog) -> None:
        super().__init__(parent)
        self.action = action

    def run(self) -> None:
        try:
            self.result.emit(self.action())
        except Exception as error:
            self.failed.emit(str(error))


class Microphone:
    """Write native PCM promptly while the speech worker reads flushed audio."""

    def __init__(self, owner: QDialog) -> None:
        self.owner = owner
        self.source: QAudioSource | None = None
        self.standby: QAudioSource | None = None
        self.device_id = b""
        self._ready_read: Callable[[], None] | None = None
        self.stream: QIODevice | None = None
        self.file: BinaryIO | None = None
        self.format = QAudioFormat()
        self.bytes_written = 0
        self.discarding = False
        self.failure = ""
        self.limit = 0
        self.level = 0

    def release_standby(self) -> None:
        if self.standby is not None:
            self.standby.deleteLater()
            self.standby = None
        self.device_id = b""

    def start(self, device_id: bytes, path: Path, failed: Callable[[], None]) -> None:
        devices = QMediaDevices.audioInputs()
        device = next((d for d in devices if d.id().data() == device_id), None)
        if device is None:
            self.release_standby()
            raise OSError("Microphone is unavailable. Refresh the microphone list.")
        fmt = QAudioFormat()
        fmt.setSampleRate(DICTATION_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
        if (
            not 8000 <= fmt.sampleRate() <= 192000
            or not 1 <= fmt.channelCount() <= 8
            or fmt.sampleFormat() == QAudioFormat.SampleFormat.Unknown
        ):
            raise OSError("This microphone has an unsupported recording format.")
        if self.device_id != device_id or self.format != fmt:
            self.release_standby()
        self.device_id = device_id
        self.format = fmt
        self.failure = ""
        self.bytes_written = 0
        self.limit = MAX_SECONDS * fmt.sampleRate() * fmt.bytesPerFrame()
        self.file = path.open("wb")
        self.source, self.standby = self.standby, None
        if self.source is None:
            self.source = QAudioSource(device, fmt, self.owner)
            self.source.setBufferSize(fmt.bytesForDuration(100000))
        self.stream = self.source.start()
        if self.stream is None or self.source.error() != QtAudio.Error.NoError:
            self.failure = "Could not start the microphone. Check Windows microphone permissions."
            self.stop()
            raise OSError(self.failure)

        def read() -> None:
            self._read(failed)

        self._ready_read = read
        self.stream.readyRead.connect(read)

    def check_error(self) -> bool:
        if self.source is not None and self.source.error() != QtAudio.Error.NoError:
            self.failure = "Microphone stopped unexpectedly. Check its connection and permissions."
            return True
        return False

    def _read(self, failed: Callable[[], None]) -> None:
        if self.stream is None or self.file is None:
            return
        try:
            data = self.stream.readAll().data()
            if self.discarding:
                return
            remaining = self.limit - self.bytes_written
            frame = self.format.bytesPerFrame()
            data = data[: max(0, remaining // frame * frame)]
            self.file.write(data)
            self.bytes_written += len(data)
            kind, scale, offset = {
                QAudioFormat.SampleFormat.Int16: ("h", 32768, 0),
                QAudioFormat.SampleFormat.Int32: ("i", 2147483648, 0),
                QAudioFormat.SampleFormat.Float: ("f", 1, 0),
                QAudioFormat.SampleFormat.UInt8: ("B", 128, 128),
            }[self.format.sampleFormat()]
            samples = array.array(kind)
            samples.frombytes(data[: len(data) // samples.itemsize * samples.itemsize])
            if sys.byteorder != "little":
                samples.byteswap()
            peak = max(
                (abs(float(v) - offset) / scale for v in samples if math.isfinite(v)), default=0
            )
            self.level = max(
                0, min(100, round((20 * math.log10(max(peak, 1e-10)) + 60) / 60 * 100))
            )
            if self.bytes_written >= self.limit:
                QTimer.singleShot(0, failed)
        except OSError as error:
            self.failure = f"Could not save the recording: {error}"
            QTimer.singleShot(0, failed)

    def stop(self) -> tuple[int, int, str]:
        if self.stream is not None:
            if self._ready_read is not None:
                self.stream.readyRead.disconnect(self._ready_read)
                self._ready_read = None
            self._read(lambda: None)
        self.discarding = False
        source, self.source = self.source, None
        self.stream = None
        if source is not None:
            source.stop()
            # Keep the stopped backend, never a suspended or running input stream.
            if not self.failure and self.device_id and source.state() == QtAudio.State.StoppedState:
                self.standby = source
            else:
                source.deleteLater()
        if self.file is not None:
            file, self.file = self.file, None
            try:
                file.close()
            except OSError as error:
                self.failure = f"Could not finish saving the recording: {error}"
        return self.format_info()

    def format_info(self) -> tuple[int, int, str]:
        kind = {
            QAudioFormat.SampleFormat.Int16: "int16",
            QAudioFormat.SampleFormat.Int32: "int32",
            QAudioFormat.SampleFormat.Float: "float",
            QAudioFormat.SampleFormat.UInt8: "uint8",
        }.get(self.format.sampleFormat(), "")
        return self.format.sampleRate(), self.format.channelCount(), kind


@dataclass
class LiveTake:
    chunks: LiveChunks
    pcm: CapturePCM
    index: int = 0
    next_frame: int = 0
    unavailable: bool = False


class Shortcut(QAbstractNativeEventFilter):
    IDENT = 0x4E53

    def __init__(self, api: WindowsInput, activate: Callable[[], None], ident: int = IDENT) -> None:
        super().__init__()
        self.api = api
        self.activate = activate
        self.ident = ident
        self.enabled = False
        self.hotkey: Hotkey | None = None

    def enable(self, text: str | Hotkey) -> None:
        self.disable()
        hotkey = parse_hotkey(text) if isinstance(text, str) else text
        self.api.register(self.ident, hotkey)
        app = QApplication.instance()
        if app is None:
            self.api.unregister(self.ident)
            raise RuntimeError("The desktop application is unavailable.")
        app.installNativeEventFilter(self)
        self.hotkey = hotkey
        self.enabled = True

    def disable(self) -> None:
        if self.enabled:
            self.api.unregister(self.ident)
            app = QApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self)
        self.enabled = False
        self.hotkey = None

    def released(self) -> bool:
        if self.hotkey is None or not self.api.held(self.hotkey.key):
            return True
        return any(
            self.hotkey.modifiers & mask and not self.api.held(key)
            for mask, key in ((1, 18), (2, 17), (4, 16))
        ) or bool(self.hotkey.modifiers & 8 and not (self.api.held(91) or self.api.held(92)))

    def nativeEventFilter(
        self, event_type: QByteArray | bytes | bytearray | memoryview, message: int
    ) -> tuple[bool, int]:
        if self.enabled and event_type in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == self.ident:
                QTimer.singleShot(0, self.activate)
                return True, 0
        return False, 0


class DictationWindow(QDialog):
    """Nonmodal controls; never raise the window when a shortcut completes."""

    DEFAULT_SIZE = (1100, 760)
    TWO_COLUMN_WIDTH = 960

    changed = Signal()
    feedback = Signal(str)

    def __init__(self, owner: LectureWindow) -> None:
        super().__init__(owner)
        self.owner = owner
        self.root = owner.store.data_dir / "dictation"
        self.history = DictationHistory(self.root)
        self.store = SessionStore(self.root / "engine")
        self.settings_path = self.root / "settings.json"
        self.state = "idle"
        self.closing = False
        self.cancelled = False
        self.holding = False
        self.speech_only = False
        self.lock_until = 0.0
        self.intended: FocusTarget | None = None
        self.job: Path | None = None
        self.live_take: LiveTake | None = None
        self.ident = ""
        self.output = ""
        self.created_at = ""
        # This take's cleanup level and why, from the program that will receive the text.
        self.take_level = ""
        self.take_reason = ""
        self.app_rules: list[tuple[str, str]] = list(DEFAULT_APP_RULES)
        self.task: Task | None = None
        self.task_result: Any = None
        self.task_error = ""
        self.task_done: Callable[[Any], None] | None = None
        self._has_shown = False
        self._settings_corrupt = False
        self._settings_problem = ""
        self._damaged_backup = ""
        self._saved_geometry = ""
        self._two_columns: bool | None = None
        self.mic = Microphone(self)
        self.native: WindowsInput | None = None
        self.shortcut: Shortcut | None = None
        self.speech_shortcut: Shortcut | None = None
        self.copy_shortcut: Shortcut | None = None
        self.cancel_shortcut: Shortcut | None = None
        # Shortcuts paused while a new one is pressed, and the ones to restore.
        self.suspended = False
        self.saved_bindings = (DEFAULT_HOTKEY, DEFAULT_SPEECH_HOTKEY, "")
        # Status near the bottom of the screen during a take; never takes focus.
        self.overlay = DictationOverlay()
        self.destroyed.connect(self.overlay.deleteLater)
        self.outcome = ""  # How the last take ended, for the indicator: inserted, skipped.
        native_error = ""
        try:
            self.native = WindowsInput()
            self.shortcut = Shortcut(self.native, self.activate_shortcut)
            self.speech_shortcut = Shortcut(
                self.native, lambda: self.activate_shortcut(True), 0x4E54
            )
            self.copy_shortcut = Shortcut(self.native, self.copy_last, 0x4E56)
            self.cancel_shortcut = Shortcut(self.native, self.cancel, 0x4E55)
        except (OSError, RuntimeError) as error:
            native_error = str(error)
        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        self.started = 0.0
        self.setWindowTitle("Audio Transcriber — Dictation settings")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(8)
        description = QLabel(
            "Focus a text field in another app and use a shortcut. Wait for Recording "
            "before speaking. Takes can last up to ten minutes and are saved in Dictations."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        self._columns_layout = QGridLayout()
        self._columns_layout.setContentsMargins(0, 0, 0, 0)
        self._columns_layout.setHorizontalSpacing(12)
        self._columns_layout.setVerticalSpacing(8)
        layout.addLayout(self._columns_layout, 1)

        # Primary column: microphone, sounds and history preferences.
        self._primary_column = QWidget()
        primary_layout = QVBoxLayout(self._primary_column)
        primary_layout.setContentsMargins(0, 0, 0, 0)
        primary_layout.setSpacing(8)

        recording_box = QGroupBox("Recording")
        recording_layout = QVBoxLayout(recording_box)
        recording_layout.setContentsMargins(10, 8, 10, 8)
        recording_layout.setSpacing(6)

        self.microphone = QComboBox()
        self.microphone.setAccessibleName("Microphone")
        self.microphone.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.microphone.setMinimumContentsLength(8)
        mic_row = QHBoxLayout()
        mic_row.addWidget(QLabel("Microphone"))
        mic_row.addWidget(self.microphone, 1)
        self.refresh_mics = QPushButton("Refresh")
        self.refresh_mics.setToolTip("Look for newly connected microphones.")
        self.refresh_mics.clicked.connect(self.load_microphones)
        mic_row.addWidget(self.refresh_mics)
        recording_layout.addLayout(mic_row)

        self.status = QLabel(native_error or "Global shortcuts are off.")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        recording_layout.addWidget(self.status)

        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setValue(0)
        self.level.setFormat("Microphone input")
        self.level.setAccessibleName("Microphone input level")
        recording_layout.addWidget(self.level)

        self.record = QPushButton("Record a copy")
        self.record.setToolTip("Record here and show the text below, without typing it anywhere.")
        self.record.clicked.connect(self.record_or_stop)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.cancel)
        self.indicator, indicator_row = wrapping_check(
            "Show the recording indicator",
            "A small status near the bottom of the screen while you dictate. It never "
            "takes focus and never shows your words.",
        )
        self.indicator.setChecked(True)
        self.indicator.toggled.connect(self._indicator_changed)
        recording_layout.addWidget(indicator_row)
        primary_layout.addWidget(recording_box)

        self.cues = RecordingCues()
        primary_layout.addWidget(self.cues)
        recovery_box = QGroupBox("History")
        recovery_layout = QVBoxLayout(recovery_box)
        recovery_layout.setContentsMargins(10, 8, 10, 8)
        recovery_layout.setSpacing(6)

        history_row = QHBoxLayout()
        history_row.addWidget(QLabel("Delete after"))
        self.keep_days = QComboBox()
        self.keep_days.setAccessibleName("Delete dictation history after")
        self.keep_days.setToolTip(
            "Recordings and recovered text older than this are deleted when the app "
            "starts and every hour while it runs."
        )
        for days in HISTORY_DAYS:
            self.keep_days.addItem(f"{days} days" if days else "Never", days)
        self.keep_days.setCurrentIndex(self.keep_days.findData(history_days(self.root)))
        history_row.addWidget(self.keep_days)
        history_row.addStretch(1)
        self.clear_history_button = QPushButton("Clear history…")
        self.clear_history_button.setAccessibleName("Clear dictation history now")
        self.clear_history_button.setToolTip(
            "Delete every dictation recording and its recovered text."
        )
        self.clear_history_button.clicked.connect(self.clear_history)
        history_row.addWidget(self.clear_history_button)
        recovery_layout.addLayout(history_row)

        self.results = QListWidget()
        self.results.setMinimumHeight(72)
        self.results.currentRowChanged.connect(self._show_record)

        self.text = DictationText()
        self.text.setReadOnly(True)
        self.text.setMinimumHeight(110)

        self.raw = QCheckBox("Show unedited transcript")
        self.raw.setToolTip("Show what was heard before AI cleanup.")
        self.raw.toggled.connect(lambda: self._show_record(self.results.currentRow()))
        self.copy = QPushButton("Copy all")
        self.copy.clicked.connect(self.copy_text)
        self.history_button = QPushButton("Open dictation history")
        self.history_button.clicked.connect(owner.open_dictations)
        recovery_layout.addWidget(self.history_button)
        primary_layout.addWidget(recovery_box)
        primary_layout.addStretch()
        self.takes = TakesView(self)

        # Secondary column: shortcuts and grouped settings.
        self._settings_column = QWidget()
        settings_layout = QVBoxLayout(self._settings_column)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(5)

        shortcuts_box = QGroupBox("Shortcuts")
        shortcuts_layout = QVBoxLayout(shortcuts_box)
        shortcuts_layout.setContentsMargins(10, 8, 10, 8)
        shortcuts_layout.setSpacing(6)

        self.enable, enable_row = wrapping_check(
            "Enable global shortcuts",
            "Keep shortcuts active with settings closed and restore them on startup.",
        )
        self.enable.toggled.connect(self._enable_shortcut)
        self.enable.setEnabled(self.shortcut is not None)
        enable_line = QHBoxLayout()
        enable_line.setContentsMargins(0, 0, 0, 0)
        enable_line.addWidget(enable_row, 1)
        # Short, flat and on this line, so the group neither widens nor grows taller.
        self.reset_shortcuts = QPushButton("Reset")
        self.reset_shortcuts.setAccessibleName("Reset shortcuts to defaults")
        self.reset_shortcuts.setStyleSheet("padding: 1px 8px;")
        self.reset_shortcuts.setToolTip(
            f"Restore {DEFAULT_HOTKEY} and {DEFAULT_SPEECH_HOTKEY} and clear Copy last dictation."
        )
        self.reset_shortcuts.clicked.connect(self.reset_shortcut_defaults)
        enable_line.addWidget(self.reset_shortcuts, 0, Qt.AlignmentFlag.AlignTop)
        shortcuts_layout.addLayout(enable_line)

        shortcuts_form = QFormLayout()
        # Narrow windows and large text put a field under its label instead of widening.
        shortcuts_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        shortcuts_form.setVerticalSpacing(4)
        self.mode = QComboBox()
        self.mode.addItems(["Toggle", "Hold to talk"])
        self.mode.setItemData(0, "Press once to start, again to stop.", Qt.ItemDataRole.ToolTipRole)
        self.mode.setItemData(
            1,
            "Hold to record. Double-tap to keep recording, then press again to stop.",
            Qt.ItemDataRole.ToolTipRole,
        )
        self.mode.setAccessibleName("Shortcut mode")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        shortcuts_form.addRow("Shortcut mode", self.mode)
        # Click a field (or press Enter on it) and press the new combination; the global
        # shortcuts pause meanwhile, so pressing the old one never starts a take.
        self.hotkey_text = ShortcutField(DEFAULT_HOTKEY)
        self.speech_key = ShortcutField(DEFAULT_SPEECH_HOTKEY, optional=True)
        self.copy_key = ShortcutField("", optional=True)
        for label, field, hint in (
            (
                "Dictation shortcut",
                self.hotkey_text,
                "Uses your cleanup setting or the rule for the receiving app.",
            ),
            (
                "Speech-only shortcut",
                self.speech_key,
                "Skips AI cleanup. Custom words and snippets still apply. Backspace turns it off.",
            ),
            (
                "Copy last dictation",
                self.copy_key,
                "Copies the newest available text. Backspace turns it off.",
            ),
        ):
            field.setAccessibleName(label)
            field.setAccessibleDescription(
                hint + " Press Enter, then the new shortcut; Esc cancels."
            )
            field.setToolTip(hint + " Click, then press the new shortcut; Esc cancels.")
            field.capture_started.connect(self._suspend_shortcuts)
            field.capture_cancelled.connect(self._resume_shortcuts)
            field.captured.connect(lambda text, f=field: self._apply_shortcut(f, text))
            field.rejected.connect(self._notice)
            shortcuts_form.addRow(label, field)
        shortcuts_layout.addLayout(shortcuts_form)
        settings_layout.addWidget(shortcuts_box)

        processing_box = QGroupBox("Cleanup and models")
        processing_form = QFormLayout(processing_box)
        processing_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        processing_form.setContentsMargins(10, 8, 10, 8)
        processing_form.setVerticalSpacing(4)

        self.cleanup = QComboBox()
        add_choices(self.cleanup, CLEANUP_LEVELS, recommended=PROCESSING_DEFAULTS["dictation"][0])
        select(self.cleanup, PROCESSING_DEFAULTS["dictation"][0])
        processing_form.addRow("Cleanup", self.cleanup)

        processing_form.addRow("Formatting", QLabel("Mostly prose"))
        words = QPushButton("Words and snippets…")
        words.clicked.connect(lambda: owner.open_word_settings(self))
        processing_form.addRow(words)

        self.model = QComboBox()
        self.model.setToolTip(owner.model.toolTip())
        for i in range(owner.model.count()):
            self.model.addItem(owner.model.itemText(i), owner.model.itemData(i))
            self.model.setItemData(
                i, owner.model.itemData(i, Qt.ItemDataRole.ToolTipRole), Qt.ItemDataRole.ToolTipRole
            )
        self.model.setCurrentIndex(owner.model.currentIndex())
        processing_form.addRow("Speech model", self.model)

        self.device = QComboBox()
        self.device.setToolTip(DEVICE_HINT)
        add_choices(self.device, SPEECH_DEVICES, recommended="CPU")
        processing_form.addRow("Speech device", self.device)

        self.cleanup_model = QComboBox()
        self.cleanup_model.setToolTip(owner.cleanup_model.toolTip())
        add_choices(
            self.cleanup_model,
            (model_choice(m) for m, spec in MANIFEST.items() if spec.task == "text-cleanup"),
        )
        self.cleanup_model.setCurrentIndex(max(0, self.cleanup_model.findData(DEFAULT_MODEL)))
        processing_form.addRow("Cleanup model", self.cleanup_model)

        self.cleanup_device = QComboBox()
        self.cleanup_device.setToolTip("Which part of the computer runs the AI.")
        add_choices(self.cleanup_device, AI_DEVICES, recommended="AUTO")
        processing_form.addRow("Cleanup device", self.cleanup_device)
        settings_layout.addWidget(processing_box)

        rules_box = QGroupBox("Cleanup by program")
        rules_layout = QVBoxLayout(rules_box)
        rules_layout.setContentsMargins(10, 8, 10, 8)
        rules_layout.setSpacing(6)
        rules_help = QLabel(
            "Overrides the default cleanup level (browser rules apply to all sites)."
        )
        rules_help.setWordWrap(True)
        rules_layout.addWidget(rules_help)
        self.rules = QTableWidget(0, 2)
        self.rules.setAccessibleName("Cleanup by program")
        self.rules.setHorizontalHeaderLabels(["Program file", "Cleanup"])
        self.rules.verticalHeader().hide()
        self.rules.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.rules.horizontalHeader().setMinimumSectionSize(70)
        self.rules.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rules.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rules.setMinimumHeight(84)
        self.rules.setMaximumHeight(160)
        self.rules.setToolTip("Double-click a program file name to change it.")
        self.rules.itemChanged.connect(self._rule_renamed)
        self.rules.itemSelectionChanged.connect(self._buttons)
        rules_layout.addWidget(self.rules, 1)
        rules_row = QHBoxLayout()
        self.add_rule = QPushButton("Add…")
        self.add_rule.setAccessibleName("Add program")
        self.add_rule.setToolTip("Give a program file name, such as WINWORD.EXE, and its level.")
        self.add_rule.clicked.connect(self.add_program)
        rules_row.addWidget(self.add_rule)
        self.remove_rule = QPushButton("Remove")
        self.remove_rule.clicked.connect(self.remove_program)
        rules_row.addWidget(self.remove_rule)
        rules_row.addStretch(1)
        self.restore_rules = QPushButton("Restore defaults")
        self.restore_rules.setToolTip("Word, email, and chat Medium, code and terminals Off.")
        self.restore_rules.clicked.connect(self.restore_default_rules)
        rules_row.addWidget(self.restore_rules)
        rules_layout.addLayout(rules_row)
        self.rules_note = QLabel()
        self.rules_note.setWordWrap(True)
        rules_layout.addWidget(self.rules_note)
        settings_layout.addWidget(rules_box, 1)

        for combo in (
            self.mode,
            self.cleanup,
            self.model,
            self.device,
            self.cleanup_model,
            self.cleanup_device,
        ):
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(8)

        self.scroll_area.setWidget(content)
        outer.addWidget(self.scroll_area)
        # The Windows style can squeeze padded form controls below their text height.
        for widget in (self.refresh_mics, self.hotkey_text, self.speech_key, self.copy_key):
            widget.setMinimumHeight(widget.sizeHint().height())
        self.unsaved_text = ""
        self.records: list[dict[str, Any]] = []
        self.load_microphones()
        self._load_settings()
        self.cues.prepare_start()
        self.cues.changed.connect(self._save_visible_change)
        self.microphone.activated.connect(self._save_visible_change)
        restore_usable_geometry(self, self._saved_geometry, self.DEFAULT_SIZE)
        self._update_columns(self.width())
        self.preferred_cleanup = choice(self.cleanup)
        self.cleanup.currentIndexChanged.connect(self._remember_cleanup)
        self._fill_rules()
        self.keep_days.currentIndexChanged.connect(self._keep_days_changed)
        self._refresh_history()
        self._buttons()
        self.model.currentIndexChanged.connect(self._buttons)  # The device may not apply.
        # The app's model process keeps this window's selected models loaded too.
        for selector in (
            self.model,
            self.device,
            self.cleanup,
            self.cleanup_model,
            self.cleanup_device,
        ):
            selector.currentIndexChanged.connect(owner.preload_models)
            selector.activated.connect(self._save_visible_change)

    def _update_columns(self, available_width: int) -> None:
        two_columns = available_width >= self.TWO_COLUMN_WIDTH
        if self._two_columns == two_columns:
            return
        self._two_columns = two_columns
        if two_columns:
            self._columns_layout.addWidget(self._primary_column, 0, 0)
            self._columns_layout.addWidget(self._settings_column, 0, 1)
            self._columns_layout.setColumnStretch(0, 6)
            self._columns_layout.setColumnStretch(1, 5)
            self._columns_layout.setRowStretch(0, 1)
            self._columns_layout.setRowStretch(1, 0)
        else:
            self._columns_layout.addWidget(self._primary_column, 0, 0)
            self._columns_layout.addWidget(self._settings_column, 1, 0)
            self._columns_layout.setColumnStretch(0, 1)
            self._columns_layout.setColumnStretch(1, 0)
            self._columns_layout.setRowStretch(0, 0)
            self._columns_layout.setRowStretch(1, 0)
        self._columns_layout.invalidate()
        if content := self.scroll_area.widget():
            content.updateGeometry()
            if content_layout := content.layout():
                content_layout.invalidate()
                content_layout.activate()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_columns(self.scroll_area.viewport().width() or self.width())

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._has_shown = True
        self._update_columns(self.scroll_area.viewport().width() or self.width())
        self.owner.preload_models()
        self.changed.emit()

    @property
    def busy(self) -> bool:
        return self.state != "idle"

    @property
    def background_enabled(self) -> bool:
        return self.enable.isChecked() or self.owner.dictation_tray is not None

    def load_microphones(self) -> None:
        self.mic.release_standby()
        selected = self.microphone.currentData()
        self.microphone.clear()
        default = QMediaDevices.defaultAudioInput().id().data()
        for device in QMediaDevices.audioInputs():
            self.microphone.addItem(device.description(), device.id().data())
        self.microphone.setCurrentIndex(max(0, self.microphone.findData(selected or default)))

    def _set_status(self, message: str) -> None:
        if self._settings_problem and self._settings_problem not in message:
            message = f"{message}\n{self._settings_problem}" if message else self._settings_problem
        self.status.setText(message)
        self.takes.message.setText(message)
        self.takes.message.setVisible(bool(message))

    def _backup_damaged_settings(self) -> str:
        if self._damaged_backup:
            return self._damaged_backup
        try:
            if not self.settings_path.is_file():
                return ""
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            candidate = self.root / f"settings.damaged-{stamp}.json"
            counter = 1
            while candidate.exists():
                candidate = self.root / f"settings.damaged-{stamp}-{counter}.json"
                counter += 1
            candidate.write_bytes(self.settings_path.read_bytes())
            self._damaged_backup = candidate.name
        except OSError:
            return ""
        return self._damaged_backup

    def _load_settings(self) -> None:
        self._settings_corrupt = False
        self._settings_problem = ""
        self._damaged_backup = ""
        self._saved_geometry = ""
        problems: list[str] = []
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError) as error:
            self._mark_settings_damaged([f"unreadable file ({error})"])
            return
        if not isinstance(value, dict):
            self._mark_settings_damaged(["settings must be a JSON object"])
            return
        for name in ("model", "device", "cleanup", "cleanup_model", "cleanup_device"):
            if name in value:
                raw = value[name]
                if isinstance(raw, str):
                    select(getattr(self, name), raw)
                else:
                    problems.append(f"invalid {name}")
        if "mode" in value:
            raw_mode = value["mode"]
            index = self.mode.findText(raw_mode) if isinstance(raw_mode, str) else -1
            if index >= 0:
                self.mode.setCurrentIndex(index)
            else:
                problems.append("invalid shortcut mode")
        main = DEFAULT_HOTKEY
        if "hotkey" in value:
            raw_main = value["hotkey"]
            if isinstance(raw_main, str):
                try:
                    main = check_hotkey(raw_main)
                except ValueError as error:
                    problems.append(f"dictation shortcut {raw_main!r} ({error})")
            else:
                problems.append("invalid dictation shortcut")
        self.hotkey_text.setText(main)
        try:
            speech_default = check_hotkey(DEFAULT_SPEECH_HOTKEY, main, optional=True)
        except ValueError:
            speech_default = ""
        speech = speech_default
        if "speech_hotkey" in value:
            raw_speech = value["speech_hotkey"]
            if isinstance(raw_speech, str):
                try:
                    speech = check_hotkey(raw_speech, main, optional=True)
                except ValueError as error:
                    problems.append(f"speech-only shortcut {raw_speech!r} ({error})")
            else:
                problems.append("invalid speech-only shortcut")
        self.speech_key.setText(speech)
        copy_key = value.get("copy_hotkey", "")
        try:
            if not isinstance(copy_key, str):
                raise ValueError
            copy_key = check_hotkey(copy_key, main, optional=True)
            self.copy_key.setText(check_hotkey(copy_key, speech, optional=True))
        except ValueError:
            problems.append("invalid copy shortcut")
        if not self.cues.restore(value.get("sounds", {})):
            problems.append("invalid recording sounds")
        if "indicator" in value:
            raw_indicator = value["indicator"]
            if raw_indicator in ("on", "off"):
                self.indicator.setChecked(raw_indicator == "on")
            else:
                problems.append("invalid indicator setting")
        if "microphone" in value:
            raw_mic = value["microphone"]
            if isinstance(raw_mic, str):
                try:
                    saved_mic = bytes.fromhex(raw_mic)
                except ValueError:
                    problems.append("invalid microphone")
                else:
                    index = self.microphone.findData(saved_mic)
                    if index >= 0:
                        self.microphone.setCurrentIndex(index)
            else:
                problems.append("invalid microphone")
        if "app_rules" in value:
            raw_rules = value["app_rules"]
            if isinstance(raw_rules, list):
                parsed = parse_rules(raw_rules)
                if len(parsed) != len(raw_rules):
                    problems.append("some program rules were invalid")
                self.app_rules = parsed
            else:
                problems.append("invalid program rules")
        if "history_days" in value:
            raw_days = value["history_days"]
            if type(raw_days) is not int or raw_days not in HISTORY_DAYS:
                problems.append("invalid history retention")
        if "window_geometry" in value:
            raw_geometry = value["window_geometry"]
            if isinstance(raw_geometry, str):
                self._saved_geometry = raw_geometry
            else:
                problems.append("invalid window geometry")
        if problems:
            self._mark_settings_damaged(problems)

    def _mark_settings_damaged(self, problems: list[str]) -> None:
        self._settings_corrupt = True
        backup = self._backup_damaged_settings()
        detail = "; ".join(problems)
        saved_note = f" Backed up to {backup}." if backup else ""
        self._settings_problem = (
            f"Settings file is damaged ({detail}). Original left untouched.{saved_note}"
        )
        self._set_status(self._settings_problem)
        self.feedback.emit(self.status.text())

    def _remember_cleanup(self) -> None:
        self.preferred_cleanup = choice(self.cleanup)

    def _save_settings(self, *, retention_days: int | None = None) -> None:
        value: dict[str, object] = {
            name: choice(getattr(self, name))
            for name in ("model", "device", "cleanup", "cleanup_model", "cleanup_device")
        }
        value["mode"] = self.mode.currentText()
        value["cleanup"] = self.preferred_cleanup
        value["hotkey"] = self.hotkey_text_value()
        value["copy_hotkey"] = (
            self.copy_key.before if self.copy_key.capturing else self.copy_key.text()
        )
        value["sounds"] = self.cues.settings()
        value["speech_hotkey"] = self.speech_key_value()
        value["indicator"] = "on" if self.indicator.isChecked() else "off"
        value["microphone"] = bytes(self.microphone.currentData() or b"").hex()
        value["app_rules"] = [{"program": p, "level": level} for p, level in self.app_rules]
        # Only an explicit retention choice may replace an unreadable policy with deletion.
        days = history_days(self.root) if retention_days is None else retention_days
        value["history_days"] = days
        value["window_geometry"] = encode_geometry(self)
        atomic_json(self.settings_path, value)
        self._settings_corrupt = False
        self._settings_problem = ""
        with QSignalBlocker(self.keep_days):
            self.keep_days.setCurrentIndex(self.keep_days.findData(days))

    def _save_change(self, *, retention_days: int | None = None) -> None:
        """Save a change the student made. Loading and automatic actions never write over
        a damaged settings file; the first explicit change does, once the original is
        backed up. Raises OSError, and saves nothing, if the backup can't be made."""
        damaged = self._settings_corrupt and self.settings_path.exists()
        backup = self._backup_damaged_settings() if damaged else ""
        if damaged and not backup:
            raise OSError(
                "the damaged settings file could not be backed up, so this change is not saved"
            )
        self._save_settings(retention_days=retention_days)
        if damaged:
            self._set_status(f"Dictation settings saved. The damaged file is kept as {backup}.")

    def _save_geometry(self) -> None:
        if not self._has_shown or self._settings_corrupt:
            return
        encoded = encode_geometry(self)
        try:
            if self.settings_path.exists():
                value = json.loads(self.settings_path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    atomic_json(self.settings_path, {**value, "window_geometry": encoded})
            else:
                self._save_settings()
        except OSError, ValueError, RecursionError:
            pass

    def _enable_shortcut(self, enabled: bool) -> None:
        if self.shortcut is None:
            return
        if enabled:
            try:
                main = check_hotkey(self.hotkey_text.text())
                if not self._settings_corrupt:
                    self._save_settings()
                self.shortcut.enable(main)
                self._set_status(
                    "Global shortcuts are on. Focus another app's text field before recording."
                )
            except (OSError, ValueError, RuntimeError) as error:
                with QSignalBlocker(self.enable):
                    self.enable.setChecked(False)
                self._notice(str(error))
            else:
                if self._settings_problem:
                    self.feedback.emit(self.status.text())
                self._enable_optional()
        else:
            self._unregister()
            if not self.closing:
                self._set_status("Global shortcuts are off.")
            if self.state == "recording" and self.holding:
                self.stop_recording()
        if not self.owner.exiting and not self.closing and enabled == self.enable.isChecked():
            self.owner.save_shortcut_preference(enabled)
        self._buttons()
        self.changed.emit()

    def _enable_optional(self) -> None:
        for name, key, field in (
            ("Speech-only", self.speech_shortcut, self.speech_key),
            ("Copy", self.copy_shortcut, self.copy_key),
        ):
            if key and field.text():
                try:
                    key.enable(field.text())
                except (OSError, ValueError, RuntimeError) as error:
                    self._notice(f"{name} shortcut unavailable: {error}")

    def _unregister(self) -> None:
        for key in (self.shortcut, self.speech_shortcut, self.copy_shortcut):
            if key:
                key.disable()

    def _register(self, main: str, speech: str = "", copy: str = "") -> str:
        if self.shortcut is None:
            return "Global shortcuts need Windows."
        self._unregister()
        try:
            self.shortcut.enable(main)
            if speech and self.speech_shortcut:
                self.speech_shortcut.enable(speech)
            if copy and self.copy_shortcut:
                self.copy_shortcut.enable(copy)
        except (OSError, ValueError, RuntimeError) as error:
            self._unregister()
            return str(error)
        return ""

    def _suspend_shortcuts(self) -> None:
        self.saved_bindings = (
            self.hotkey_text_value(),
            self.speech_key_value(),
            self.copy_key.before if self.copy_key.capturing else self.copy_key.text(),
        )
        self.suspended = self.enable.isChecked() and self.shortcut is not None
        if self.suspended:
            self._unregister()
        self._set_status(
            "Press the new shortcut. Esc cancels."
            + (" Shortcuts are paused until you finish." if self.suspended else "")
        )
        self.changed.emit()

    def hotkey_text_value(self) -> str:
        field = self.hotkey_text
        return field.before if field.capturing else field.text()

    def speech_key_value(self) -> str:
        field = self.speech_key
        return field.before if field.capturing else field.text()

    def _resume_shortcuts(self, message: str = "") -> None:
        if self.suspended:
            self.suspended = False
            error = self._register(self.saved_bindings[0])
            if error:
                self._shortcuts_lost(error)
                return
            self._set_status(message or "Shortcut unchanged.")
            self._enable_optional()
        else:
            self._set_status(message or "Shortcut unchanged.")
        self.changed.emit()

    def _shortcuts_lost(self, error: str) -> None:
        with QSignalBlocker(self.enable):
            self.enable.setChecked(False)
        self._notice(
            f"Global shortcuts are now off: the previous shortcuts could not be registered "
            f"again ({error}). Turn them on to try again."
        )
        self._buttons()
        self.changed.emit()

    def _apply_shortcut(self, field: ShortcutField, text: str) -> None:
        """Check a newly pressed shortcut and use it at once; on any failure, both
        shortcuts, the fields and the saved settings stay as they were."""
        main, speech, copy = self.saved_bindings
        new_main = text if field is self.hotkey_text else main
        new_speech = text if field is self.speech_key else speech
        new_copy = text if field is self.copy_key else copy
        try:
            new_main = check_hotkey(new_main, new_speech)
            new_speech = check_hotkey(new_speech, new_main, optional=True)
            new_copy = check_hotkey(new_copy, new_main, optional=True)
            check_hotkey(new_copy, new_speech, optional=True)
        except ValueError as error:
            self._set_bindings(main, speech, copy)
            self._resume_shortcuts()
            self._notice(f"{error} The shortcut was not changed.")
            return
        self._use_shortcuts(main, speech, new_main, new_speech, copy, new_copy)

    def _set_bindings(self, main: str, speech: str, copy: str) -> None:
        self.hotkey_text.setText(main)
        self.speech_key.setText(speech)
        self.copy_key.setText(copy)

    def _use_shortcuts(
        self,
        main: str,
        speech: str,
        new_main: str,
        new_speech: str,
        copy: str = "",
        new_copy: str = "",
    ) -> None:
        was_suspended = self.suspended
        self.suspended = False
        if was_suspended or (self.enable.isChecked() and self.shortcut is not None):
            error = self._register(new_main, new_speech, new_copy)
            if error:
                self._set_bindings(main, speech, copy)
                restored = self._register(main, speech, copy)
                if restored:
                    self._shortcuts_lost(restored)
                else:
                    self._notice(f"{error} The previous shortcuts are still in use.")
                    self.changed.emit()
                return
        self._set_bindings(new_main, new_speech, new_copy)
        try:
            self._save_change()
        except OSError as error:
            self._notice(f"The shortcut works now but could not be saved: {error}")
            return
        self._notice(
            f"Dictation shortcut: {new_main}. Speech-only shortcut: {new_speech or 'off'}. "
            f"Copy last dictation: {new_copy or 'off'}."
        )
        self.changed.emit()

    def reset_shortcut_defaults(self) -> None:
        if self.busy:
            return
        for field in (self.hotkey_text, self.speech_key, self.copy_key):
            field.cancel_capture()
        main, speech = self.hotkey_text.text(), self.speech_key.text()
        self._use_shortcuts(
            main, speech, DEFAULT_HOTKEY, DEFAULT_SPEECH_HOTKEY, self.copy_key.text(), ""
        )

    def _mode_changed(self) -> None:
        if self.isVisible():
            self._save_visible_change()

    def _indicator_changed(self, on: bool) -> None:
        self.overlay.set_enabled(on)
        if self.isVisible():
            self._save_visible_change()

    def _save_visible_change(self) -> None:
        try:
            self._save_change()
        except OSError as error:
            self._set_status(f"Could not save dictation settings: {error}")

    @property
    def active_shortcut(self) -> Shortcut | None:
        return self.speech_shortcut if self.speech_only else self.shortcut

    def activate_shortcut(self, speech_only: bool = False) -> None:
        shortcut = self.speech_shortcut if speech_only else self.shortcut
        if self.closing or self.owner.exiting or shortcut is None or not shortcut.enabled:
            return
        if self.state in ("preparing", "recording") and speech_only == self.speech_only:
            if self.holding and time.monotonic() <= self.lock_until:
                self.holding = False  # A second distinct key press locks a short hold.
            elif self.state == "recording" and not self.holding:
                self.stop_recording()
        elif self.state == "idle":
            self.holding = self.mode.currentText() == "Hold to talk"
            self.lock_until = time.monotonic() + 0.30
            self.speech_only = speech_only
            self.start_recording(insert=True)

    def record_or_stop(self) -> None:
        if self.state == "recording":
            self.stop_recording()
        elif not self.busy:
            self.holding = False
            self.speech_only = False
            self.start_recording(insert=False)

    def _state(self, value: str) -> None:
        self.state = value
        stage = {
            "preparing": "starting",
            "recording": "recording",
            "converting": "transcribing",
            "processing": "transcribing",
            "inserting": "typing",
        }.get(value)
        if stage is not None:
            self.overlay.show_state(stage, started=self.started if stage == "recording" else 0)
        if self.cancel_shortcut is not None:
            if value not in ("preparing", "recording"):
                self.cancel_shortcut.disable()
            elif not self.cancel_shortcut.enabled:
                try:
                    self.cancel_shortcut.enable(
                        Hotkey(0, 27)
                    )  # Escape only while starting/recording.
                except OSError, RuntimeError:
                    pass  # The Cancel button remains available.
        self._buttons()
        self.changed.emit()

    def _buttons(self) -> None:
        for control in (
            self.microphone,
            self.refresh_mics,
            self.model,
            self.device,
            self.cleanup,
            self.cleanup_model,
            self.cleanup_device,
        ):
            control.setEnabled(not self.busy)
        cpu_model = cpu_only(choice(self.model))
        self.device.setEnabled(not self.busy and not cpu_model)
        self.device.setToolTip(CPU_ONLY_HINT if cpu_model else DEVICE_HINT)
        cleanup_ready = self.owner.ai_ready(str(self.cleanup_model.currentData()))
        self.cleanup.setEnabled(not self.busy and cleanup_ready)
        self.cleanup.setToolTip(
            "How much the AI tidies the wording before it is typed."
            if cleanup_ready
            else "AI features are off (Settings → AI features)."
            if not self.owner.ai_enabled
            else "Download the AI cleanup model from Manage models first."
        )
        if not self.busy:
            with QSignalBlocker(self.cleanup):
                select(self.cleanup, self.preferred_cleanup if cleanup_ready else "off")
        for widget in (self.rules, self.add_rule, self.restore_rules):
            widget.setEnabled(not self.busy and cleanup_ready)
        self.remove_rule.setEnabled(
            not self.busy and cleanup_ready and self.rules.currentRow() >= 0
        )
        self.rules_note.setText(
            ""
            if cleanup_ready
            else "AI features are off, so no program gets cleanup. These rules apply again "
            "when AI is on."
            if not self.owner.ai_enabled
            else "These rules apply once the AI cleanup model is downloaded."
        )
        self.rules_note.setVisible(not cleanup_ready)
        self.clear_history_button.setEnabled(not self.busy and not self.closing)
        # Shortcuts can change while idle, even when they are on; never during a take.
        for field in (self.hotkey_text, self.speech_key, self.copy_key):
            if self.busy:
                field.cancel_capture()
            field.setEnabled(not self.busy and not self.closing)
        self.enable.setEnabled(self.shortcut is not None and not self.busy and not self.closing)
        self.mode.setEnabled(not self.busy)
        self.reset_shortcuts.setEnabled(not self.busy and not self.closing)
        self.record.setText("Stop recording" if self.state == "recording" else "Record a copy")
        self.record.setEnabled(self.state in ("idle", "recording") and not self.closing)
        self.cancel_button.setEnabled(self.busy and not self.cancelled)
        self.copy.setEnabled(bool(self.text.toPlainText()))
        self.takes.delete.setEnabled(
            not self.busy and not self.unsaved_text and self.results.currentRow() >= 0
        )
        self.cues.preview.setEnabled(not self.busy)
        self.cues.theme.setEnabled(not self.busy)

    def _blocked(self, message: str, reason: str) -> None:
        self._notice(message)
        self.overlay.show_state(reason, linger_ms=3500)
        self.cues.play("failure")

    def start_recording(self, insert: bool) -> None:
        if self.busy or self.closing or self.owner.exiting:
            return
        if self.owner._job_active:
            if not (insert and self.speech_only):
                shortcut = self.speech_shortcut
                hint = (
                    f" Use {self.speech_key.text().strip()} for speech-only dictation."
                    if shortcut is not None and shortcut.enabled
                    else ""
                )
                self._blocked(
                    f"File processing is running. Wait to use this recording mode.{hint}",
                    "processing_file" if hint else "wait",
                )
                return
        model = str(self.model.currentData() or "")
        if not model:
            self._blocked("Choose an installed speech model first.", "no_model")
            return
        if model in MANIFEST and not self.owner.model_installed(model):
            self._blocked(
                "Download the selected speech model from Manage models first.", "no_model"
            )
            return
        if self.microphone.currentData() is None:
            self._blocked("No microphone is available. Connect one and press Refresh.", "no_mic")
            return
        if not self.owner._job_active:
            # Pause background versions so any final cleanup can run promptly.
            self.owner.pause_background()
        self.takes.player.player.stop()
        self.cues.stop()
        self.cancelled = False
        self.intended = None
        self.output = ""
        try:
            self.ident = uuid.uuid4().hex
            self.job = safe_child(self.root / "jobs", self.ident)
            self.job.mkdir(parents=True, exist_ok=False)
            self.created_at = datetime.now(UTC).isoformat()
        except (OSError, ValueError) as error:
            self._blocked(f"Could not prepare recording storage: {error}", "storage")
            return
        if insert and self.native is not None:
            self._state("preparing")
            self._set_status("Checking the target field…")
            self.timer.start()
            self._task(self.native.current, self._target_ready)
        else:
            self._begin_capture()

    def _task(self, action: Callable[[], Any], done: Callable[[Any], None]) -> None:
        self.task_result = None
        self.task_error = ""
        self.task_done = done
        self.task = Task(action, self)
        self.task.result.connect(self._task_result)
        self.task.failed.connect(self._task_failed)
        self.task.finished.connect(self._task_finished)
        self.task.start()

    def _task_result(self, value: Any) -> None:
        self.task_result = value

    def _task_failed(self, message: str) -> None:
        self.task_error = message

    def _task_finished(self) -> None:
        task, self.task = self.task, None
        if task is not None:
            task.deleteLater()
        if self.cancelled:
            self._idle("Cancelled. Any captured audio remains in dictation/jobs.")
        elif self.task_error:
            self._stop_live_speech()
            self._idle(f"Dictation stopped: {self.task_error}")
        elif self.task_done is not None:
            self.task_done(self.task_result)

    def _target_ready(self, target: FocusTarget) -> None:
        self.intended = target
        self.outcome = "no_focus"
        if self._hold_ended():
            self.outcome = "hold"
            self._idle("Hold the shortcut until recording starts, then speak.")
        elif target.elevated:
            self._idle("This app runs as administrator. Use Record a copy and paste manually.")
        elif not target.editable or target.password:
            self._idle(
                "Focus an editable text field in another app, then try again. "
                "Password fields are not supported."
            )
        else:
            self._begin_capture()

    def _begin_capture(self) -> None:
        if self.job is None:
            return
        if self.state == "idle":
            self._state("preparing")
        self._set_status("Starting microphone…")
        self.mic.discarding = self.cues.begin()
        try:
            self.mic.start(
                bytes(self.microphone.currentData()),
                self.job / "capture.pcm",
                self._microphone_stopped,
            )
        except (OSError, ValueError) as error:
            self.mic.discarding = False
            self.outcome = "no_mic"
            self._idle(str(error))
            return
        if self.mic.discarding and self.cues.starting():
            self.timer.start()
            return
        self._ready_to_record()

    def _ready_to_record(self) -> None:
        if self.job is None:
            self.mic.stop()
            self._idle("Recording folder unavailable.")
            return
        if self._hold_ended():
            self.mic.stop()
            self.outcome = "hold"
            self._idle("Hold the shortcut until recording starts, then speak.")
            return
        if self.mic.discarding:
            # Flush queued input before publishing Recording, never trim a live take.
            if self.mic.stream is not None:
                self.mic.stream.readAll()
            self.mic.discarding = False
        self.started = time.monotonic()
        self.live_take = LiveTake(
            self._speech_selection(self.job),
            CapturePCM(self.job / "capture.pcm", *self.mic.format_info()),
        )
        self.take_level, self.take_reason = self.take_cleanup()
        self.outcome = ""
        self._state("recording")
        self._set_status(f"Recording… speak now. Cleanup: {self.cleanup_label()}.")
        self.timer.start()

    def _microphone_stopped(self) -> None:
        if self.state != "recording":
            return
        if self.mic.failure:
            message = self.mic.failure
            self.mic.stop()
            self._stop_live_speech()
            self.outcome = "no_mic"
            self._idle(message + " Captured audio remains in dictation/jobs.")
        else:
            self.stop_recording()

    def _tick(self) -> None:
        if self.state == "preparing" and self.mic.discarding:
            if self.mic.check_error():
                self.mic.stop()
                self.outcome = "no_mic"
                self._idle(self.mic.failure)
            elif not self.cues.starting():
                self._ready_to_record()
            return
        if self.state != "recording":
            return
        if self.mic.check_error():
            self._microphone_stopped()
            return
        self.level.setValue(self.mic.level)
        self.overlay.set_level(self.mic.level)
        elapsed = time.monotonic() - self.started
        if elapsed >= MAX_SECONDS or self._hold_ended():
            self.stop_recording()
        else:
            self._advance_speech()
            if self.state != "recording":
                return
            self._set_status(
                f"Recording… {int(elapsed)} s / {MAX_SECONDS} s. Cleanup: {self.cleanup_label()}."
            )

    def _speech_selection(self, job: Path) -> LiveChunks:
        return LiveChunks(
            job, str(self.model.currentData()), self.owner.model_root, choice(self.device)
        )

    def _command(self, model_root: Path | None, arguments: list[str]) -> list[str]:
        model_arg = ["--model-root", str(model_root)] if model_root is not None else []
        return ["--data-dir", str(self.store.data_dir), *model_arg, *arguments]

    def _advance_speech(self) -> None:
        take = self.live_take
        worker = self.owner.speech_worker
        if take is None or take.unavailable or self.mic.file is None or not worker.idle:
            return
        frame_bytes = self.mic.format.bytesPerFrame()
        size = self.mic.bytes_written // frame_bytes * frame_bytes
        if not size or not take.chunks.ready(take.pcm, size, take.next_frame):
            return
        try:
            self.mic.file.flush()
        except OSError as error:
            self.mic.failure = f"Could not save the recording: {error}"
            self._microphone_stopped()
            return

        end = 0

        def read(line: str) -> None:
            nonlocal end
            if match := re.fullmatch(r"live_chunk_end: ([0-9]{1,8})\n", line):
                end = int(match[1])

        def done(code: int, crashed: bool) -> None:
            if self.live_take is take:
                if code == 0 and not crashed and end > take.next_frame:
                    take.next_frame = end
                    take.index += 1
                else:
                    take.unavailable = True  # The finished WAV supplies the remaining chunks.

        chunks, pcm = take.chunks, take.pcm
        worker.run(
            self._command(
                chunks.model_root,
                [
                    "dictation-chunk",
                    str(pcm.source),
                    str(size),
                    str(pcm.rate),
                    str(pcm.channels),
                    pcm.sample_type,
                    str(take.index),
                    str(take.next_frame),
                    "--model",
                    chunks.model,
                    "--device",
                    chunks.device,
                ],
            ),
            read,
            done,
        )

    def _stop_live_speech(self) -> None:
        if self.live_take is not None:
            with suppress(OSError):
                self.live_take.chunks.stop_file.touch()

    def _hold_ended(self) -> bool:
        shortcut = self.active_shortcut
        return (
            self.holding
            and shortcut is not None
            and time.monotonic() > self.lock_until
            and shortcut.released()
        )

    def stop_recording(self) -> None:
        if self.state != "recording" or self.job is None:
            return
        rate, channels, kind = self.mic.stop()
        if self.mic.failure:
            self._stop_live_speech()
            self.outcome = "no_mic"
            self._idle(self.mic.failure + " Captured audio remains in dictation/jobs.")
            return
        self.timer.stop()
        self.cues.play("stop")
        self._state("converting")
        self._set_status("Preparing recorded audio…")
        source, destination = self.job / "capture.pcm", self.job / "recording.wav"
        self._task(
            lambda: normalize_capture(
                source, destination, rate, channels, kind, require_sound=True
            ),
            self._start_worker,
        )

    def _start_worker(self, wav: Path) -> None:
        if self.owner.exiting:
            self._idle("Cancelled. Captured audio remains in dictation/jobs.")
            return
        if self.job is None:
            return
        chunks = (
            self.live_take.chunks
            if self.live_take is not None
            else self._speech_selection(self.job)
        )
        # Same target as at the start of the take; AI may have been turned off since.
        self.take_level, self.take_reason = self.take_cleanup()
        args = self._command(
            chunks.model_root,
            [
                "transcribe",
                str(wav),
                "--dictation-library",
                str(self.owner.store.data_dir),
                "--dictation-chunks",
                "--model",
                chunks.model,
                "--device",
                chunks.device,
                "--cleanup",
                "off",
                "--cleanup-mode",
                "dictation",
                "--formatting",
                PROCESSING_DEFAULTS["dictation"][1] if self.take_level == "off" else "off",
                "--stop-file",
                str(chunks.stop_file),
            ],
        )
        self._state("processing")
        self._set_status("Finishing speech recognition…")
        self._run_speech(args, retry=True)

    def _run_speech(self, args: list[str], *, retry: bool) -> None:
        self.output = ""
        self.owner.speech_worker.run(
            args,
            self._read_output,
            lambda code, crashed: self._speech_done(args, retry, code, crashed),
        )

    def _session_id(self) -> str:
        match = re.search(r"^session: ([A-Za-z0-9_-]+)\r?$", self.output, re.MULTILINE)
        return match.group(1) if match else ""

    def _speech_done(self, args: list[str], retry: bool, code: int, crashed: bool) -> None:
        if (
            crashed
            and retry
            and not self.cancelled
            and not self.owner.exiting
            and not self._session_id()
        ):
            # Defer until ResidentWorker has finished dispatching the crash.
            QTimer.singleShot(0, lambda: self._run_speech(args, retry=False))
            return
        job = self.job
        if self.state != "processing" or job is None:
            return
        with suppress(OSError):
            (job / "capture.pcm").unlink(missing_ok=True)
            if code == 0 and not crashed:
                for path in job.glob("live-chunk-*.json"):
                    path.unlink(missing_ok=True)
        if (
            code == 0
            and not crashed
            and not self.speech_only
            and self.take_level != "off"
            and not self.cancelled
        ):
            if session_id := self._session_id():
                try:
                    snippet = (self.store.session_dir(session_id) / SNIPPET_RESULT).is_file()
                except OSError, ValueError:
                    self._job_done(1, False, self.owner.speech_worker.error_text)
                    return
                if not snippet:
                    self._cleanup_take(job, session_id)
                    return
        self._job_done(code, crashed, self.owner.speech_worker.error_text)

    def _cleanup_take(self, job: Path, session_id: str) -> None:
        self._set_status(f"Cleaning the complete take ({self.cleanup_label()})…")
        self.overlay.show_state("cleaning")
        args = self._command(
            self.owner.model_root,
            [
                "cleanup",
                session_id,
                "--mode",
                "dictation",
                "--style",
                self.take_level,
                "--model",
                str(self.cleanup_model.currentData()),
                "--device",
                choice(self.cleanup_device),
                "--formatting",
                PROCESSING_DEFAULTS["dictation"][1],
                "--stop-file",
                str(job / "stop"),
            ],
        )
        self.owner.worker.run(
            args,
            self._read_output,
            lambda code, crashed: self._job_done(
                code, crashed, self.owner.worker.error_text, session_id
            ),
        )

    def _read_output(self, text: str = "") -> None:
        self.output = (self.output + text)[-32000:]

    def _job_done(self, code: int, crashed: bool, worker_error: str, session_id: str = "") -> None:
        self._finished(
            code,
            QProcess.ExitStatus.CrashExit if crashed else QProcess.ExitStatus.NormalExit,
            worker_error=worker_error,
            session_id=session_id,
        )

    def _recover_raw_text(self, session_id: str) -> str:
        """Read any usable segment text when the worker's raw transcript is damaged."""
        try:
            path = self.store.session_dir(session_id) / "raw-transcript.json"
            value = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError, RecursionError:
            return ""
        segments = value.get("segments") if isinstance(value, dict) else None
        if not isinstance(segments, list):
            return ""
        return " ".join(
            text.strip()
            for segment in segments
            if isinstance(segment, dict)
            and isinstance(text := segment.get("text"), str)
            and text.strip()
        )

    def _finished(
        self,
        code: int,
        status: QProcess.ExitStatus,
        *,
        worker_error: str = "",
        session_id: str = "",
    ) -> None:
        if self.state != "processing":
            return
        self._read_output()
        if code:
            self.owner._check_model_failure(self.output or worker_error)
        text = raw = ""
        snippet = False
        error = ""
        session_id = session_id or self._session_id()
        completed = code == 0 and status == QProcess.ExitStatus.NormalExit
        success = completed and not self.cancelled
        if success and not session_id:
            success = False
            error = "Worker returned no session identifier."
        result = "raw transcript"
        try:
            if session_id:
                raw = self.store.load_transcript(session_id, "raw").text
                text = raw
                if completed:
                    result = "dictation output"
                    expansion = self.store.session_dir(session_id) / SNIPPET_RESULT
                    try:
                        text = expansion.read_text(encoding="utf-8")
                    except FileNotFoundError:
                        result = "formatted transcript"
                        try:
                            text = self.store.load_transcript(session_id, "formatted").text
                        except FileNotFoundError:
                            if not self.cancelled:
                                raise
                    else:
                        snippet = True
                        self.take_level, self.take_reason = "off", "snippet"
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as caught:
            success = False
            if result == "raw transcript":
                raw = self._recover_raw_text(session_id)
            text = raw
            error = f"Could not read the worker's {result}: {caught}"
        record = {
            "id": self.ident,
            "created_at": self.created_at,
            "raw": raw,
            "text": text,
            "session_id": session_id,
            "recording": str(self.job / "recording.wav") if self.job else "",
            "status": "cancelled" if self.cancelled else "ready" if success else "failed",
            "cleanup": self.take_level,
            "cleanup_reason": self.take_reason,
            "diagnostics": "\n".join(filter(None, (error, self.output[-4000:]))) or worker_error,
        }
        try:
            self.history.save(record)
        except (OSError, ValueError) as caught:
            self.outcome = "unsaved"
            self.unsaved_text = text or raw
            self.text.setPlainText(self.unsaved_text)
            self._idle(
                f"Could not save recovery history: {caught}. "
                "Copy the text below; insertion skipped."
            )
            return
        self.unsaved_text = ""
        self._refresh_history()
        if success and snippet and ("\n" in text or "\r" in text):
            self.outcome = "skipped" if self.intended is not None else "saved"
            self._idle("Multiline snippet saved. Use Copy all to paste it.")
        elif success and text.strip() and self.intended is not None and self.native is not None:
            # History is durable before the focus check or any generated keystrokes.
            self._state("inserting")
            self._set_status("Checking focus before insertion…")
            intended = self.intended
            self._task(
                lambda: (
                    self.native.insert(
                        text,
                        intended,
                        lambda: not (self.cancelled or self.closing or self.owner.exiting),
                    )
                    if self.native
                    else None
                ),
                self._inserted,
            )
        elif success:
            self.outcome = "saved" if text.strip() else "no_speech"
            self._idle(
                f"Text saved. Use Copy all to paste it. Cleanup: {self.cleanup_label()}."
                if text.strip()
                else "No speech was recognized."
            )
        else:
            message = "Cancelled." if self.cancelled else "Processing failed."
            self._idle(
                f"{message} Recovered text and audio are retained. "
                f"{error or self.output[-1200:] or worker_error}"
            )

    def _inserted(self, result: Any) -> None:
        # Only a confirmed insertion counts; otherwise the words wait in Recovered text.
        self.outcome = "inserted" if result and result.inserted else "skipped"
        self._idle(
            (
                "Text saved and input sent to the target field."
                if result and result.inserted
                else f"Text saved. {result.reason if result else 'Use Copy all to paste it.'}"
            )
            + f" Cleanup: {self.cleanup_label()}."
        )

    def cancel(self) -> None:
        if not self.busy:
            return
        self.cancelled = True
        if self.state == "preparing" and self.mic.discarding:
            self.mic.stop()
            self._idle("Recording cancelled.")
            return
        if self.state == "converting":
            self._stop_live_speech()
        if self.state == "recording":
            self.mic.stop()
            self._stop_live_speech()
            self._idle("Recording cancelled. Captured audio remains in dictation/jobs.")
        elif self.state == "processing" and self.job is not None:
            try:
                (self.job / "stop").touch()
                self._set_status(
                    "Stopping after the current step… model loading may need to finish first."
                )
            except OSError as error:
                self._set_status(f"Could not request cancellation: {error}")
                self.cancelled = False
        self._buttons()

    def _idle(self, message: str) -> None:
        outcome, self.outcome = self.outcome, ""
        if self.closing or self.owner.exiting:
            self.overlay.hide_now()
        else:
            outcome = (
                outcome
                if outcome == "inserted"
                else "cancelled"
                if self.cancelled
                else outcome or "failed"
            )
            if outcome in ("inserted", "skipped"):
                self._mark_insertion(outcome)
            if outcome not in ("inserted", "saved", "cancelled"):
                self.cues.play("failure")
            elif outcome == "cancelled":
                self.cues.stop()
            self.overlay.show_state(
                outcome, linger_ms=1500 if outcome in ("inserted", "saved", "cancelled") else 5000
            )
        self.timer.stop()
        self.level.setValue(0)
        self.holding = False
        self.speech_only = False
        self.live_take = None
        self._state("idle")
        self._notice(message)
        if self.owner.hidden_in_tray:
            QTimer.singleShot(0, self.owner._restore_tray_standby)
        if self.closing:
            QTimer.singleShot(0, self.close)

    def _mark_insertion(self, outcome: str) -> None:
        for i, record in enumerate(self.records):
            if record.get("id") == self.ident:
                record["insertion"] = "Inserted" if outcome == "inserted" else "Not typed"
                with suppress(OSError, ValueError):
                    self.history.save(record)
                self.takes.update_item(self.results.item(i), record)
                if i == self.results.currentRow():
                    self.takes.show_record(i)
                break

    def _notice(self, message: str) -> None:
        self._set_status(message)
        self.feedback.emit(self.status.text())

    def _refresh_history(self) -> None:
        self.records = self.history.records()
        self.results.clear()
        for record in self.records:
            self.takes.add_record(record)
        self.takes.filter_rows()

    def _show_record(self, row: int) -> None:
        self.takes.show_record(row)

    def copy_last(self) -> None:
        if self.busy or self.owner.exiting:
            return
        text = self.unsaved_text or next(
            (
                str(r.get("text") or r.get("raw"))
                for r in self.records
                if str(r.get("text") or r.get("raw") or "").strip()
            ),
            "",
        )
        if text:
            QApplication.clipboard().setText(text)
        self.overlay.show_state("copied" if text else "empty", linger_ms=2000)
        self._set_status("Copied last dictation." if text else "No dictation to copy.")

    # -- cleanup by program ----------------------------------------------------------

    def take_cleanup(self) -> tuple[str, str]:
        """(level, why) for the current take, from the program that will receive it.

        The target is the field focused when the take started; insertion only goes to
        that same field, so it is also the program that receives the text."""
        if self.speech_only:
            return "off", "speech-only shortcut"
        if not self.owner.ai_ready(str(self.cleanup_model.currentData())):
            return "off", (
                "AI features are off" if not self.owner.ai_enabled else "AI model not downloaded"
            )
        target = self.intended
        programs = (target.application, target.focus_application) if target else ()
        return rule_level(self.app_rules, programs, choice(self.cleanup))

    def cleanup_label(self) -> str:
        """Such as "Heavy (Word)": the level this take uses and why."""
        return f"{(self.take_level or 'off').capitalize()} ({self.take_reason})"

    def uses_cleanup(self) -> bool:
        """Whether a take could need the AI model: the level above or any rule."""
        return choice(self.cleanup) != "off" or any(level != "off" for _, level in self.app_rules)

    def _fill_rules(self) -> None:
        self.rules.blockSignals(True)
        self.rules.setRowCount(0)
        for program, level in self.app_rules:
            row = self.rules.rowCount()
            self.rules.insertRow(row)
            item = QTableWidgetItem(program)
            item.setToolTip(app_label(program))
            self.rules.setItem(row, 0, item)
            levels = QComboBox()
            levels.setAccessibleName(f"Cleanup for {app_label(program)}")
            add_choices(levels, CLEANUP_LEVELS)
            select(levels, level)
            levels.currentIndexChanged.connect(self._rule_levels_changed)
            self.rules.setCellWidget(row, 1, levels)
        self.rules.blockSignals(False)
        self._buttons()

    def _read_rules(self) -> None:
        rules = []
        for row in range(self.rules.rowCount()):
            item, levels = self.rules.item(row, 0), self.rules.cellWidget(row, 1)
            if item is not None and isinstance(levels, QComboBox):
                rules.append((item.text().strip(), choice(levels)))
        self.app_rules = rules
        self._rules_saved()

    def _rules_saved(self) -> None:
        try:
            self._save_change()
        except (OSError, ValueError) as error:
            self._set_status(f"Could not save dictation settings: {error}")
        self._buttons()
        self.owner.preload_models()  # A rule may now need the AI model.

    def _rule_levels_changed(self) -> None:
        self._read_rules()

    def _rule_renamed(self, item: QTableWidgetItem) -> None:
        name = item.text().strip()
        others = [p for row, (p, _) in enumerate(self.app_rules) if row != item.row()]
        if not program_key(name) or any(program_key(p) == program_key(name) for p in others):
            # Empty or a second rule for the same program: keep the old name.
            self.rules.blockSignals(True)
            item.setText(self.app_rules[item.row()][0])
            self.rules.blockSignals(False)
            self._set_status("Each program needs a file name and only one rule.")
            return
        item.setToolTip(app_label(name))
        self._read_rules()

    def add_program(self) -> None:
        name, accepted = QInputDialog.getText(
            self,
            "Add program",
            "Program file name, such as WINWORD.EXE. Task Manager → Details lists them.",
        )
        name = name.strip()
        if not accepted or not program_key(name):
            return
        existing = next(
            (
                row
                for row, (p, _) in enumerate(self.app_rules)
                if program_key(p) == program_key(name)
            ),
            None,
        )
        if existing is None:
            self.app_rules.append((name, choice(self.cleanup) or "medium"))
            self._fill_rules()
            self._rules_saved()
            existing = len(self.app_rules) - 1
        self.rules.selectRow(existing)
        self._set_status(f"Choose the cleanup level for {app_label(name)}.")

    def remove_program(self) -> None:
        row = self.rules.currentRow()
        if 0 <= row < len(self.app_rules):
            del self.app_rules[row]
            self._fill_rules()
            self._rules_saved()

    def restore_default_rules(self) -> None:
        answer = QMessageBox.question(
            self,
            "Restore defaults",
            "Replace the program list with the defaults? Your changes to it are lost.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.app_rules = list(DEFAULT_APP_RULES)
            self._fill_rules()
            self._rules_saved()

    # -- history ----------------------------------------------------------------------

    def _keep_days_changed(self) -> None:
        try:
            self._save_change(retention_days=int(self.keep_days.currentData()))
        except (OSError, ValueError) as error:
            with QSignalBlocker(self.keep_days):  # Show the period still in effect.
                self.keep_days.setCurrentIndex(self.keep_days.findData(history_days(self.root)))
            self._set_status(f"Could not save dictation settings: {error}")
            return
        self.owner.prune_dictation()

    def clear_history(self) -> None:
        if self.busy:
            return
        answer = QMessageBox.question(
            self,
            "Clear dictation history",
            "Delete every dictation recording and its recovered text? This can't be undone.",
        )
        if answer != QMessageBox.StandardButton.Yes or self.busy:
            return
        self.unsaved_text = ""
        self.takes.player.load(None)
        removed = remove_takes(self.root, None)
        self._refresh_history()
        self._set_status(f"Deleted {removed} dictation take(s).")
        self._buttons()

    def copy_text(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())
        self._set_status("Copied text to the clipboard.")

    def reject(self) -> None:
        if self.busy:
            self.cancel()
        else:
            self.close()

    def hideEvent(self, event: QHideEvent) -> None:
        for field in (self.hotkey_text, self.speech_key, self.copy_key):
            field.cancel_capture()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        for field in (self.hotkey_text, self.speech_key, self.copy_key):
            field.cancel_capture()
        if (
            self.background_enabled or self.busy and self.takes.isVisible()
        ) and not self.owner.exiting:
            self._save_geometry()
            event.ignore()
            self.hide()
            self.changed.emit()
            return
        self.closing = True
        self.cues.stop()
        self.enable.setChecked(False)
        if self.shortcut is not None:
            self._unregister()
        if self.busy:
            self.cancel()
            event.ignore()
        else:
            self._save_geometry()
            self.overlay.hide_now()
            event.accept()
            self.closing = False
            self.changed.emit()
            self.owner.preload_models()  # Drops models only this window used.
