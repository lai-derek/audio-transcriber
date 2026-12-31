"""Local recording sounds and timing for the microphone's startup interval."""

import time
import wave
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QSoundEffect
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
)

SOUNDS = Path(__file__).with_name("sounds")


class RecordingCues(QGroupBox):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__("Recording sounds")
        layout = QFormLayout(self)
        self.recording = QCheckBox("Start")
        self.ending = QCheckBox("Stop")
        self.failure = QCheckBox("Failures")
        self.recording.setChecked(True)
        self.ending.setChecked(True)
        self.failure.setChecked(True)
        switches = QHBoxLayout()
        switches.addWidget(self.recording)
        switches.addWidget(self.ending)
        switches.addWidget(self.failure)
        layout.addRow(switches)
        self.theme = QComboBox()
        for label, key in (
            ("Soft beep", "beep"),
            ("Toggle switch", "switch"),
            ("Wind chimes", "chimes"),
        ):
            self.theme.addItem(label, key)
        self.theme.setAccessibleName("Sound theme")
        self.preview = QPushButton("Preview")
        self.preview.setToolTip("Play start, stop and failure sounds.")
        row = QHBoxLayout()
        row.addWidget(self.theme, 1)
        row.addWidget(self.preview)
        layout.addRow("Theme", row)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("Recording sound volume")
        self.volume.setRange(0, 100)
        self.volume.setValue(70)
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.volume)
        self.percent = QLabel("70%")
        volume_row.addWidget(self.percent)
        layout.addRow("Volume", volume_row)
        self.effects: dict[str, QSoundEffect] = {}
        self.start_duration = 0.0
        self.quiet_at = 0.0
        self.sequence = 0
        self.preview.clicked.connect(self.audition)
        self.volume.valueChanged.connect(self._volume)
        self.theme.currentIndexChanged.connect(self.reset)
        for box in (self.recording, self.ending, self.failure):
            box.toggled.connect(self.changed)
        self.recording.toggled.connect(self.prepare_start)

    def _volume(self, value: int) -> None:
        self.percent.setText(f"{value}%")
        for effect in self.effects.values():
            effect.setVolume(value / 100)
        self.changed.emit()

    def reset(self) -> None:
        self.stop()
        for effect in self.effects.values():
            effect.deleteLater()
        self.effects.clear()
        self.prepare_start()
        self.changed.emit()

    def stop(self) -> None:
        self.sequence += 1
        for effect in self.effects.values():
            effect.stop()

    def _effect(self, event: str) -> QSoundEffect:
        if event not in self.effects:
            effect = QSoundEffect(self)
            effect.setVolume(self.volume.value() / 100)
            effect.setSource(
                QUrl.fromLocalFile(str(SOUNDS / f"{self.theme.currentData()}-{event}.wav"))
            )
            self.effects[event] = effect
        return self.effects[event]

    def prepare_start(self) -> None:
        """Decode ahead of the shortcut. This only prepares output, never input."""
        if not self.recording.isChecked():
            return
        self._effect("start")
        try:
            with wave.open(str(SOUNDS / f"{self.theme.currentData()}-start.wav")) as sound:
                self.start_duration = sound.getnframes() / sound.getframerate()
        except OSError, EOFError, wave.Error:
            self.start_duration = 0.0

    def begin(self) -> bool:
        """Overlap sound with device startup. Never queue a late beep over speech."""
        self.stop()
        effect = self.effects.get("start")
        if not (
            self.recording.isChecked()
            and self.volume.value()
            and self.start_duration
            and effect
            and effect.status() == QSoundEffect.Status.Ready
        ):
            return False
        effect.play()
        # Include output buffering, acoustic decay and the microphone's input buffer.
        self.quiet_at = time.monotonic() + self.start_duration + 0.18
        return True

    def starting(self) -> bool:
        effect = self.effects.get("start")
        if effect is None:
            return False
        now = time.monotonic()
        if now < self.quiet_at:
            return True
        if effect.isPlaying():
            if now < self.quiet_at + 0.5:
                return True
            effect.stop()
            self.quiet_at = now + 0.18
            return True
        return False

    def play(self, event: str, *, preview: bool = False) -> None:
        if not preview:
            self.stop()
            switch = {"failure": self.failure, "start": self.recording, "stop": self.ending}
            if not switch[event].isChecked():
                return
        if self.volume.value():
            self._effect(event).play()

    def audition(self) -> None:
        self.stop()
        generation = self.sequence

        def sound(event: str) -> None:
            if generation == self.sequence:
                self.play(event, preview=True)

        sound("start")
        gap = 1950 if self.theme.currentData() == "chimes" else 800
        QTimer.singleShot(gap, self, lambda: sound("stop"))
        QTimer.singleShot(2 * gap, self, lambda: sound("failure"))

    def settings(self) -> dict[str, object]:
        return {
            "theme": self.theme.currentData(),
            "volume": self.volume.value(),
            "recording": self.recording.isChecked(),
            "stop": self.ending.isChecked(),
            "failure": self.failure.isChecked(),
        }

    def restore(self, values: Any) -> bool:
        if not isinstance(values, dict):
            return False
        theme = values.get("theme", "beep")
        volume = values.get("volume", 70)
        if (
            theme not in ("beep", "switch", "chimes")
            or type(volume) is not int
            or not 0 <= volume <= 100
            or any(
                type(values.get(key, True)) is not bool for key in ("recording", "stop", "failure")
            )
        ):
            return False
        self.theme.setCurrentIndex(self.theme.findData(theme))
        self.volume.setValue(volume)
        self.recording.setChecked(values.get("recording", True))
        self.ending.setChecked(values.get("stop", self.recording.isChecked()))
        self.failure.setChecked(values.get("failure", True))
        return True
