"""Show how much space the library uses and free what it can regenerate or does not need."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .desktop_history import HistoryPass
from .link_import import LINK_DOWNLOADS
from .media import MediaError
from .reclaim import (
    browser_cache_folders,
    browser_profiles,
    clear_browser_caches,
    clear_work_folders,
    folder_bytes,
    idle_work_folders,
    keep_audio_only,
    video_recordings,
)
from .retention import RETENTION_DAYS, Cleanup, history_size
from .storage import SessionStore

__all__ = ["StorageDialog", "ai_cache_locations", "folder_bytes", "storage_size"]


def ai_cache_locations(store: SessionStore) -> tuple[Path, Path]:
    return (
        store.data_dir / "cache" / "cleanup",
        store.data_dir / "dictation" / "engine" / "cache" / "cleanup",
    )


def storage_size(size: int) -> str:
    for unit, factor in (("GiB", 1024**3), ("MiB", 1024**2), ("KiB", 1024)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} B"


class _AudioOnlyTask(QThread):
    """Replace each video with its audio off the interface thread."""

    done = Signal(int, list)  # (bytes freed, error lines)

    def __init__(self, store: SessionStore, ids: list[str], ffmpeg: str, parent: QDialog):
        super().__init__(parent)
        self.store, self.ids, self.ffmpeg = store, ids, ffmpeg

    def run(self) -> None:
        freed, errors = 0, []
        for session_id in self.ids:
            try:
                freed += keep_audio_only(self.store, session_id, self.ffmpeg)
            except (OSError, ValueError, MediaError) as error:
                try:
                    title = self.store.load_session(session_id).title
                except OSError, ValueError, TypeError:
                    title = session_id
                errors.append(f"{title}: {error}")
        self.done.emit(freed, errors)


class StorageDialog(QDialog):
    def __init__(
        self,
        store: SessionStore,
        models: Path,
        clear_cache: Callable[[], None],
        parent: QWidget | None = None,
        *,
        ffmpeg: str = "",
        in_use: Callable[[], set[str]] = set,
        release_recordings: Callable[[bool], None] = lambda releasing: None,
        browser_in_use: Callable[[], str] = lambda: "",
        history_days: int | None = None,
        set_history_days: Callable[[int | None, Callable[[Cleanup], None]], None] = (
            lambda days, done: done(Cleanup())
        ),
        history_skip: Callable[[], set[str]] | None = None,
    ) -> None:
        """`in_use`: lectures the app is working on now; their files are left alone.
        `release_recordings(True)` lets go of open recordings before they change, and
        `(False)` opens them again. `browser_in_use` gives why the browser profile cannot
        change now, or "". `history_days` is the period after which old versions and
        edit history are deleted (None: never); `set_history_days` saves a new one and
        deletes what is older now, leaving alone the lectures `history_skip` names, then
        calls back with what it deleted."""
        super().__init__(parent)
        self.setWindowTitle("Storage")
        self.store = store
        self.clear_cache = clear_cache
        self.ffmpeg = ffmpeg
        self.in_use = in_use
        self.release_recordings = release_recordings
        self.browser_in_use = browser_in_use
        self.history_days = history_days
        self.set_history_days = set_history_days
        self.history_skip = history_skip or in_use
        self.task: _AudioOnlyTask | None = None
        self.history_plan: HistoryPass | None = None  # Counting what a period would delete.
        self.history_pending: int | None = None  # The period being counted or applied.
        self.closed = False
        self.cache_size = 0
        self.video_size = 0
        self.work_size = 0
        self.browser_cache_size = 0
        self.locations = {
            "Recordings and transcripts": (store.lectures,),
            "Model folder": (models,),
            "Compiled AI caches": ai_cache_locations(store),
            "Pending link downloads": (store.data_dir / LINK_DOWNLOADS,),
            "Trash": (store.data_dir / "trash",),
        }
        default_models = store.data_dir / "models"
        if (
            models != default_models
            and default_models not in models.parents
            and models not in default_models.parents
        ):
            self.locations["Default model folder"] = (default_models,)
        self.labels = {name: QLabel() for name in self.locations}
        self.video_label = QLabel()
        self.work_label = QLabel()
        self.browser_cache_label = QLabel()
        self.sign_in_label = QLabel()
        self.history_label = QLabel()
        self.history_label.setToolTip(
            "Earlier AI versions of Transcript, Notes, and Summary, your edited copies of "
            "them, and earlier revisions of your edits."
        )
        self.history_choice = QComboBox()
        self.history_choice.setAccessibleName("Delete old versions and edit history after")
        self.history_choice.addItem("Never", 0)
        for days in RETENTION_DAYS:
            self.history_choice.addItem(f"{days} days", days)
        self.history_choice.setCurrentIndex(max(0, self.history_choice.findData(history_days or 0)))
        self.history_choice.setToolTip(
            "Checked at start-up and every hour. Always kept: the version each Transcript, "
            "Notes, and Summary shows, your edited copy of it, the current Edited "
            "transcript, recordings, and the Original."
        )
        self.history_choice.currentIndexChanged.connect(self._history_changed)
        self.video_button = QPushButton("Keep audio only…")
        self.video_button.setToolTip(
            "The app plays audio only. Keeps each finished lecture's audio exactly as it "
            "is and removes the video."
        )
        self.video_button.clicked.connect(self.keep_audio_only)
        self.work_button = QPushButton("Clear")
        self.work_button.setToolTip(
            "Removes audio prepared for transcriptions that are not running. "
            "Resuming prepares it again; progress is kept."
        )
        self.work_button.clicked.connect(self.clear_work)
        self.browser_button = QPushButton("Clear")
        self.browser_button.setToolTip("Sign-ins and site data are kept.")
        self.browser_button.clicked.connect(self.clear_browser_cache)
        self.clear_button = QPushButton("Clear AI cache…")
        self.clear_button.clicked.connect(self.clear)

        layout = QVBoxLayout(self)
        rows = QFormLayout()
        for name, label in self.labels.items():
            label.setToolTip("\n".join(map(str, self.locations[name])))
            if name == "Recordings and transcripts":
                rows.addRow(name, label)
                video = self._with(self.video_label, self.video_button)
                rows.addRow("  Video in finished lectures", video)
                work = self._with(self.work_label, self.work_button)
                rows.addRow("  Temporary transcription audio", work)
                rows.addRow("  Earlier versions and edit history", self.history_label)
                rows.addRow("  Delete old versions and edit history after", self.history_choice)
            elif name == "Compiled AI caches":
                rows.addRow(name, self._with(label, self.clear_button))
            else:
                rows.addRow(name, label)
        rows.addRow("Browser cache", self._with(self.browser_cache_label, self.browser_button))
        rows.addRow("Browser sign-ins and site data", self.sign_in_label)
        layout.addLayout(rows)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    @staticmethod
    def _with(label: QLabel, button: QPushButton) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(label, 1)
        line.addWidget(button)
        return row

    def refresh(self) -> None:
        for name, folders in self.locations.items():
            try:
                size = sum(folder_bytes(folder) for folder in folders)
                self.labels[name].setText(storage_size(size))
            except OSError:
                size = 0
                self.labels[name].setText("Unavailable")
            if name == "Compiled AI caches":
                self.cache_size = size
        try:
            videos = video_recordings(self.store, self.in_use())
            self.video_size = sum(video.size_bytes for video in videos)
            self.video_label.setText(
                f"{storage_size(self.video_size)} in {len(videos)} "
                + ("lecture" if len(videos) == 1 else "lectures")
            )
        except OSError:
            self.video_size = 0
            self.video_label.setText("Unavailable")
        try:
            self.work_size = sum(map(folder_bytes, idle_work_folders(self.store, self.in_use())))
            self.work_label.setText(storage_size(self.work_size))
        except OSError:
            self.work_size = 0
            self.work_label.setText("Unavailable")
        try:
            self.history_label.setText(storage_size(history_size(self.store)))
        except OSError:
            self.history_label.setText("Unavailable")
        try:
            data_dir = self.store.data_dir
            self.browser_cache_size = sum(map(folder_bytes, browser_cache_folders(data_dir)))
            profiles = sum(map(folder_bytes, browser_profiles(data_dir)))
            self.browser_cache_label.setText(storage_size(self.browser_cache_size))
            self.sign_in_label.setText(storage_size(profiles - self.browser_cache_size))
        except OSError:
            self.browser_cache_size = 0
            self.browser_cache_label.setText("Unavailable")
            self.sign_in_label.setText("Unavailable")
        idle = self.task is None
        self.clear_button.setEnabled(idle and self.cache_size > 0)
        self.video_button.setEnabled(idle and self.video_size > 0 and bool(self.ffmpeg))
        if not self.ffmpeg:
            self.video_button.setToolTip("Needs FFmpeg: choose it under Settings → FFmpeg program.")
        self.work_button.setEnabled(idle and self.work_size > 0)
        self.browser_button.setEnabled(idle and self.browser_cache_size > 0)

    def clear(self) -> None:
        answer = QMessageBox.question(
            self,
            "Clear AI cache",
            f"Remove about {storage_size(self.cache_size)} of compiled AI data? "
            "The next AI use will rebuild its cache, which can take a few minutes.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.clear_cache()
        except OSError as error:
            QMessageBox.warning(self, "Could not clear the AI cache", str(error))
        self.refresh()

    def _history_changed(self, _index: int) -> None:
        days = int(self.history_choice.currentData() or 0) or None
        previous = self.history_days
        if days == previous:
            return
        if days is not None and (previous is None or days < previous):
            # Counting can take a while on a large library: do it off this thread.
            self.history_pending = days
            self.history_choice.setEnabled(False)
            self.status.setText("Working out what would be removed…")
            plan = HistoryPass(self.store, days, self.history_skip(), plan_only=True, parent=self)
            plan.finished.connect(self._history_counted)
            self.history_plan = plan
            plan.start()
            return
        self._apply_history(days)

    def _restore_history_choice(self) -> None:
        self.history_choice.blockSignals(True)
        self.history_choice.setCurrentIndex(
            max(0, self.history_choice.findData(self.history_days or 0))
        )
        self.history_choice.blockSignals(False)

    def _history_counted(self, plan: Cleanup | None) -> None:
        work, self.history_plan = self.history_plan, None
        if work is not None:
            work.deleteLater()
        days, self.history_pending = self.history_pending, None
        self.history_choice.setEnabled(True)
        self.status.setText("")
        if days is None or self.closed:
            self._restore_history_choice()  # Closed while counting: nothing changes.
            return
        if plan is None:
            self._restore_history_choice()
            self.status.setText("Could not read the library to count old versions.")
            return
        now = (
            f"{plan.items} saved "
            + ("version or revision" if plan.items == 1 else "versions and revisions")
            + f" ({storage_size(plan.size_bytes)}) will be deleted now."
            if plan.items
            else "Nothing is old enough to delete now."
        )
        answer = QMessageBox.question(
            self,
            "Delete old versions and edit history",
            f"Delete earlier AI versions, edited copies of them, and earlier revisions "
            f"of your edits once they are {days} days old? {now} From now on this "
            "happens at start-up and every hour.\n\nAlways kept: the version each "
            "Transcript, Notes, and Summary shows and your edited copy of it, the "
            "current Edited transcript, recordings, and the Original. Deleted "
            "versions cannot be restored.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._restore_history_choice()
            return
        self._apply_history(days)

    def _apply_history(self, days: int | None) -> None:
        self.history_days = days
        if days is not None:
            self.status.setText("Deleting old versions…")
        self.set_history_days(days, self._history_deleted)

    def _history_deleted(self, result: Cleanup) -> None:
        if self.closed:
            return
        self.status.setText("")
        if result.items or result.failed:
            message = f"Freed {storage_size(result.size_bytes)}."
            if result.failed:
                message += (
                    f" {result.failed} file(s) are in use and will be deleted on a later try."
                )
            self.status.setText(message)
        self.refresh()

    def keep_audio_only(self) -> None:
        if self.task is not None:
            return
        videos = video_recordings(self.store, self.in_use())
        if not videos:
            self.refresh()
            return
        count = len(videos)
        answer = QMessageBox.question(
            self,
            "Keep audio only",
            f"Remove the video from {count} finished "
            + ("lecture" if count == 1 else "lectures")
            + f" ({storage_size(sum(v.size_bytes for v in videos))} now)? The audio is kept "
            "exactly as it is, so playback and transcripts do not change. The video cannot "
            "be restored.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.release_recordings(True)
        self.task = _AudioOnlyTask(self.store, [v.session_id for v in videos], self.ffmpeg, self)
        self.task.done.connect(self._audio_only_done)
        self.status.setText("Removing video…")
        self.refresh()
        self.task.start()

    def _audio_only_done(self, freed: int, errors: list[str]) -> None:
        task, self.task = self.task, None
        if task is not None:
            task.wait()
            task.deleteLater()
        self.release_recordings(False)
        message = f"Freed {storage_size(max(freed, 0))}."
        if errors:
            message += " Kept the video of: " + "; ".join(errors)
        self.status.setText(message)
        self.refresh()

    def clear_work(self) -> None:
        freed = clear_work_folders(idle_work_folders(self.store, self.in_use()))
        self.status.setText(f"Freed {storage_size(freed)}.")
        self.refresh()

    def clear_browser_cache(self) -> None:
        reason = self.browser_in_use()
        if reason:
            self.status.setText(reason)
            return
        try:
            freed = clear_browser_caches(self.store.data_dir)
            self.status.setText(f"Freed {storage_size(freed)}. Sign-ins are kept.")
        except OSError as error:
            self.status.setText(f"Could not clear the browser cache (is it open?): {error}")
        self.refresh()

    def _stop_counting(self) -> None:
        self.closed = True
        if self.history_plan is not None:
            self.history_pending = None  # Its result restores the choice and asks nothing.
            self.history_plan.stop()

    def reject(self) -> None:
        if self.task is not None:
            self.status.setText("Wait until the video is removed, then close.")
            return
        self._stop_counting()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.task is not None:
            event.ignore()
            self.status.setText("Wait until the video is removed, then close.")
            return
        self._stop_counting()
        super().closeEvent(event)
