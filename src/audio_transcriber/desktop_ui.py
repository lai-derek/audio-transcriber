"""Imported lecture library; inference runs in a child CLI process."""

from __future__ import annotations

import json
import sys
import uuid
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QMimeData,
    QPoint,
    QProcess,
    QSignalBlocker,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPalette,
    QShortcut,
    QStandardItemModel,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextListFormat,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTabBar,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .acquisition import (
    DEFAULT_SPEECH_MODEL,
    MANIFEST,
    AcquisitionError,
    check_model_files,
    cpu_only,
)
from .ai_cleanup import DEFAULT_MODEL, CleanupError, remove_cache_tree
from .config import PROCESSING_DEFAULTS
from .desktop_dictation import DictationWindow, set_saved_model
from .desktop_editing import RevisionHistoryDialog, SegmentEditDialog
from .desktop_history import HistoryPass
from .desktop_link_import import LinkImportDialog, ask_for_link
from .desktop_log import describe_exception, log_folder
from .desktop_log import event as log_event
from .desktop_log import log as desktop_log
from .desktop_markdown import (
    LoadedMarkdown,
    clear_marks,
    document_markdown,
    offline,
    set_markdown,
)
from .desktop_math import reading_html, reading_theme, reading_view_available
from .desktop_player import LecturePlayer
from .desktop_setup import (
    AI_DEVICES,
    CLEANUP_LEVELS,
    CLEANUP_MODELS,
    CPU_ONLY_HINT,
    DEVICE_HINT,
    MODEL_SETUP_VERSION,
    SETUP_MODELS,
    SPEECH_DEVICES,
    SPEECH_MODELS,
    ModelDialog,
    UpdateDialog,
    add_choices,
    choice,
    model_choice,
    select,
    size_text,
)
from .desktop_storage import StorageDialog, ai_cache_locations
from .desktop_text_view import (
    PageScrollArea,
    PopoutTextWindow,
    WheelRouter,
    WrappingControls,
    ensure_usable_splitter,
)
from .desktop_trash import TrashDialog
from .desktop_tray import DictationTray
from .desktop_versions import (
    PREPARE,
    background_plan,
    current_info,
    find_cleanup,
    find_derived,
    reuse_summary_job,
    reuse_summary_layout,
)
from .desktop_widgets import (
    clamp_rect_to_screen,
    encode_geometry,
    restore_usable_geometry,
    screen_for_rect,
)
from .desktop_words import WordSettingsDialog
from .desktop_worker import ResidentWorker
from .dictation import history_days, remove_takes
from .dictionary import WordSettings
from .editing import (
    EditRevision,
    current_revision,
    edit_history,
    load_revision,
    save_segment_edit,
    save_segment_edits,
)
from .export import ExportError, prepare_export
from .formatting import (
    PLAY_LINK,
    linked_notes,
    linked_transcript,
    strip_play_links,
)
from .link_import import (
    DEFAULT_LINK_BROWSER,
    LINK_BROWSERS,
    LinkBrowser,
    LinkError,
    check_import_space,
    is_link_download,
    pending_link_downloads,
    remove_link_download,
    safe_filename,
    validate_link,
)
from .math_text import has_formulas
from .media import resolve_ffmpeg
from .models import Segment, Session
from .pipeline import RESUMABLE_STATUSES
from .reclaim import folder_bytes, model_folders, remove_model
from .retention import Cleanup, parse_days
from .storage import (
    CHECKPOINT_FILE,
    SAFE_ID,
    SessionStore,
    atomic_json,
    atomic_write,
    lecture_job_holder,
    safe_child,
)
from .summary import summary_review_message
from .trash import BUSY_STATUSES, TRASH_DAYS, TrashError, empty_trash, trash_lecture
from .versions import (
    UserText,
    UserTextConflict,
    discard_user_text,
    edited_revisions,
    load_user_text,
    save_user_text,
    saved_results,
    use_saved,
)
from .windows_startup import set_startup, startup_enabled

if TYPE_CHECKING:
    from .desktop_reader import ReadView

AI_STAGES = {"cleanup": "Cleaning up", "format": "Formatting", "summarize": "Writing summary"}
AI_STEP_NAMES = {"cleanup": "AI cleanup", "format": "Notes", "summarize": "Summary"}
SPEECH_STAGES = {
    "prepare": "Preparing audio and speech model",
    "transcribe": "Transcribing",
    "finalize": "Saving transcript",
}
RECORDING_MODES = {"lecture": "Lecture", "dictation": "Dictation"}
# Shown while an Automatic AI device job runs on the CPU because the GPU failed.
CPU_FALLBACK_NOTE = " The GPU could not run the AI, so it is using the CPU, which is slower."


@dataclass
class PausedAIJob:
    arguments: list[str]
    followups: list[list[str]]
    keep_layer: str
    device: str
    failure: str = ""

    @classmethod
    def read(cls, path: Path, session_id: str) -> PausedAIJob:
        value = json.loads(path.read_text(encoding="utf-8"))
        job = cls(**value)
        if not isinstance(job.followups, list) or not isinstance(job.failure, str):
            raise ValueError("invalid saved follow-up steps")
        allowed = {
            "--model",
            "--style",
            "--source",
            "--mode",
            "--formatting",
            "--summary",
            "--source-revision",
            "--edited-revision",
        }
        for args in [job.arguments, *job.followups]:
            if (
                not isinstance(args, list)
                or len(args) < 2
                or len(args) % 2
                or not all(isinstance(part, str) for part in args)
                or args[0] not in AI_STAGES
                or args[1] != session_id
                or len(set(args[2::2])) != len(args[2::2])
                or "--model" not in args[2::2]
                or (args[0] == "cleanup" and "--formatting" not in args[2::2])
                or not all(
                    flag in allowed
                    and (
                        arg in CLEANUP_MODELS
                        if flag == "--model"
                        else SAFE_ID.fullmatch(arg) and not arg.startswith("-")
                    )
                    for flag, arg in zip(args[2::2], args[3::2], strict=True)
                )
            ):
                raise ValueError("invalid saved processing step")
        if job.device not in ("AUTO", "CPU", "GPU", "NPU") or job.keep_layer not in (
            "",
            *VERSION_TABS,
        ):
            raise ValueError("invalid saved processing settings")
        return job


def getting_started_page() -> Path | None:
    """The bundled help page (installed app) or its source copy (development)."""
    bundle = getattr(sys, "_MEIPASS", None)
    candidates = [Path(bundle) / "help"] if bundle else []
    candidates.append(Path(__file__).resolve().parents[2] / "packaging")
    for folder in candidates:
        page = folder / "GettingStarted.html"
        if page.is_file():
            return page
    return None


# Version tabs in display order. Words appears when the Balanced layer has custom corrections.
VERSION_TABS = {
    "Raw": "Original",
    "Balanced": "Words",
    "Edited": "Edited",
    "AI": "Transcript",
    "Formatted": "Notes",
    "Summary": "Summary",
}
# Versions with a whole-document user copy (layer -> versions.py name).
USER_COPIES = {"AI": "ai", "Formatted": "formatted", "Summary": "summary"}
BEST_VERSIONS = ("Formatted", "AI", "Edited", "Balanced", "Raw")
FORMAT_NAMES = {"prose": "Mostly prose", "mixed": "Mixed", "structured": "Mostly structured"}
SOURCE_NAMES = {
    "raw": "Original",
    "balanced": "Words",
    "ai": "the generated Transcript",
    "edited": "Edited",
}


MEDIA_SUFFIXES = (".wav", ".mp3", ".m4a", ".mp4")
DEFAULT_TEXT_SIZE = 14
EDITOR_MIN_HEIGHT = 220  # Logical pixels: several readable lines at the default size.
DICTATION_PRUNE_MS = 60 * 60 * 1000  # How often old dictation takes are looked for.


def display_title(title: str) -> str:
    """Lecture names without the audio file's extension."""
    suffix = Path(title).suffix
    return title.removesuffix(suffix) if suffix.casefold() in MEDIA_SUFFIXES else title


def short_date(created_at: str) -> str:
    try:
        moment = datetime.fromisoformat(created_at)
    except ValueError:
        return created_at[:10]
    year = f", {moment.year}" if moment.year != datetime.now().year else ""
    return f"{moment:%b} {moment.day}{year}"


def timestamp(seconds: float) -> str:
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def play_link_format(link: QTextCharFormat, palette: QPalette, href: str = "") -> None:
    """A play link: link-coloured, small, not underlined. (No tooltip: a typed copy
    would save it as the link's Markdown title.)"""
    link.setAnchor(True)
    if href:
        link.setAnchorHref(href)
    link.setForeground(palette.color(QPalette.ColorRole.Link))
    link.setFontUnderline(False)
    link.setProperty(QTextFormat.Property.FontSizeAdjustment, -1)


def space_summary(document: QTextDocument) -> None:
    """Even line spacing and paragraph gaps for a summary, every paragraph the same size.
    Only formats are set, so typed copies, copying and Markdown export keep the same
    text."""
    block = document.begin()
    while block.isValid():
        cursor = QTextCursor(block)
        spacing = block.blockFormat()
        spacing.setLineHeight(112, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        spacing.setBottomMargin(12 if block.textList() is None else 6)
        cursor.setBlockFormat(spacing)
        block = block.next()


def style_markdown(
    document: QTextDocument, text: str, palette: QPalette, summary: bool = False
) -> None:
    """Notes and summaries; headings a modest step above the text instead of Qt's
    default, which made top headings about twice the body size. Formulas show their
    LaTeX source exactly as saved (see desktop_math)."""
    set_markdown(document, text)
    document.setIndentWidth(22)  # Qt's 40 px per level pushed bullets far right.
    if summary:
        space_summary(document)
    links: list[tuple[int, int]] = []  # (position, length) of each play link
    block = document.begin()
    while block.isValid():
        listed = block.textList()
        if listed is not None:
            # Every list is styled by its depth. (Skipping lists already seen by id()
            # failed: Qt hands out fresh wrappers whose ids get reused.)
            marker = listed.format()
            if marker.style() in (
                QTextListFormat.Style.ListDisc,
                QTextListFormat.Style.ListCircle,
                QTextListFormat.Style.ListSquare,
            ):
                marker.setStyle(
                    (
                        QTextListFormat.Style.ListDisc,
                        QTextListFormat.Style.ListCircle,
                        QTextListFormat.Style.ListSquare,
                    )[min(2, max(0, marker.indent() - 1))]
                )
                listed.setFormat(marker)
        fragments = block.begin()
        while not fragments.atEnd():
            fragment = fragments.fragment()
            if fragment.charFormat().anchorHref().startswith("seek:"):
                links.append((fragment.position(), fragment.length()))
            fragments += 1
        level = block.blockFormat().headingLevel()
        if level:
            heading = QTextCharFormat()
            # Size steps: 1 = large, 0 = normal (bold still marks lower levels).
            heading.setProperty(QTextFormat.Property.FontSizeAdjustment, 1 if level <= 2 else 0)
            cursor = QTextCursor(block)
            cursor.movePosition(
                QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
            )
            cursor.mergeCharFormat(heading)
        block = block.next()
    for position, length in links:
        cursor = QTextCursor(document)
        cursor.setPosition(position)
        cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        quiet = QTextCharFormat()
        play_link_format(quiet, palette)
        cursor.mergeCharFormat(quiet)


def play_links(document: QTextDocument) -> list[tuple[int, int, str]]:
    """(position, length, href) of each play link, in document order."""
    found = []
    block = document.begin()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            fragment = fragments.fragment()
            href = fragment.charFormat().anchorHref()
            if fragment.charFormat().isAnchor() and href.startswith("seek:"):
                found.append((fragment.position(), fragment.length(), href))
            fragments += 1
        block = block.next()
    return found


def seek_seconds(href: str) -> float | None:
    try:
        seconds = float(href.removeprefix("seek:"))
    except ValueError:
        return None
    return seconds if href.startswith("seek:") and 0 <= seconds < float("inf") else None


class TranscriptBox(QTextEdit):
    """The transcript text. Ctrl + mouse wheel asks for bigger or smaller text; clicking
    a play link ("seek:<seconds>") asks to play from there, and Ctrl+Enter asks to play
    from the text cursor."""

    zoom = Signal(int)
    play = Signal(float)
    play_here = Signal()

    def __init__(self) -> None:
        super().__init__()
        # Never loads an image or other resource: not a local file, not a file:/// link,
        # and not a //host/share path that would make Windows contact the host.
        offline(self)
        self.viewport().setMouseTracking(True)  # The hand cursor over play links.
        self.pressed_link = ""
        self.over_link = False
        self.text_cursor_shape = Qt.CursorShape.IBeamCursor
        self.currentCharFormatChanged.connect(self._leave_link)
        # Scrolls the surrounding page once the text has reached its top or bottom.
        self.overscroll: Callable[[QWheelEvent], bool] | None = None

    def loadResource(self, kind: int, name: QUrl | str) -> None:  # noqa: N802 (Qt's name)
        """Images in Notes show as their Markdown; nothing is ever fetched."""
        return None

    def play_link(self, position: QPoint) -> str:
        link = self.anchorAt(position)
        return link if seek_seconds(link) is not None else ""

    def _leave_link(self, current: QTextCharFormat) -> None:
        """Typing next to a play link must not become part of it, and typing next to a
        formula or image is ordinary text."""
        if self.textCursor().hasSelection():
            return  # Setting the format would reformat the selection.
        plain = QTextCharFormat(current)
        changed = clear_marks(plain)
        if current.isAnchor() and current.anchorHref().startswith("seek:"):
            for link_property in (
                QTextFormat.Property.IsAnchor,
                QTextFormat.Property.AnchorHref,
                QTextFormat.Property.AnchorName,
            ):
                plain.clearProperty(link_property)  # An empty link is still saved as one.
            plain.clearForeground()
            plain.setFontUnderline(False)
            plain.clearProperty(QTextFormat.Property.FontSizeAdjustment)
            changed = True
        if changed:
            self.setCurrentCharFormat(plain)

    def linked_text(self) -> str:
        """The plain text with each play link written as "[▶ 0:00](seek:0.00)"."""
        text = self.document().toPlainText()
        for position, length, href in reversed(play_links(self.document())):
            end = position + length
            text = f"{text[:position]}[{text[position:end]}]({href}){text[end:]}"
        return text

    def show_linked_text(self, text: str) -> None:
        """Plain text whose "[▶ 0:00](seek:0.00)" links become play links."""
        cursor = QTextCursor(self.document())
        plain = QTextCharFormat()
        start = 0
        for match in PLAY_LINK.finditer(text):
            cursor.insertText(text[start : match.start()], plain)
            label, _, href = match[0][1:-1].partition("](")
            link = QTextCharFormat()
            play_link_format(link, self.palette(), href.split()[0])
            cursor.insertText(label, link)
            start = match.end()
        cursor.insertText(text[start:], plain)

    def link_before_cursor(self) -> float | None:
        """The time of the last play link at or before the text cursor; on a heading, its
        own link (on the line below it)."""
        block = self.textCursor().block()
        position = self.textCursor().position()
        if block.blockFormat().headingLevel() and block.next().isValid():
            position = block.next().position()
        before = [href for at, _, href in play_links(self.document()) if at <= position]
        return seek_seconds(before[-1]) if before else None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.pressed_link = self.play_link(event.position().toPoint())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        link, self.pressed_link = self.pressed_link, ""
        seconds = seek_seconds(link)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and seconds is not None
            and link == self.play_link(event.position().toPoint())
            and not self.textCursor().hasSelection()  # A drag selects instead.
        ):
            self.play.emit(seconds)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        over = bool(self.play_link(event.position().toPoint()))
        if over != self.over_link:
            self.over_link = over
            if over:
                self.text_cursor_shape = self.viewport().cursor().shape()
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
                self.viewport().setToolTip("Play from here (Ctrl+Enter from the keyboard)")
            else:
                self.viewport().setCursor(self.text_cursor_shape)
                self.viewport().setToolTip("")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            == Qt.KeyboardModifier.ControlModifier
        ):
            self.play_here.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom.emit(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)
        if not event.isAccepted() and self.overscroll is not None and self.overscroll(event):
            event.accept()


class LectureWindow(QMainWindow):
    def __init__(
        self, data_dir: Path, model_root: Path | None = None, ffmpeg: str | None = None
    ) -> None:
        super().__init__()
        self.store = SessionStore(data_dir)
        self.settings_path = self.store.data_dir / "desktop-settings.json"
        settings: dict[str, str] = {}
        settings_error = ""
        if self.settings_path.exists():
            try:
                value = json.loads(self.settings_path.read_text(encoding="utf-8"))
                if not isinstance(value, dict) or not all(
                    isinstance(v, str) for v in value.values()
                ):
                    raise ValueError("settings must contain text values")
                settings = value
            except (OSError, ValueError) as error:
                settings_error = f"Could not read settings: {error}"
        # Saved folders and programs may be gone (another PC, a removed tool);
        # fall back to the library's own models folder and the bundled decoder.
        self.default_model_root = (self.store.data_dir / "models").resolve()
        saved_root = settings.get("model_root", "")
        if saved_root and not Path(saved_root).expanduser().is_dir():
            settings_error = settings_error or (
                f"The saved model folder was not found ({saved_root}); using the default."
            )
            saved_root = ""
        self.model_root = (
            Path(model_root or saved_root or self.default_model_root).expanduser().resolve()
        )
        self.damaged_models: set[tuple[Path, str]] = set()
        saved_ffmpeg = settings.get("ffmpeg", "")
        if saved_ffmpeg and not Path(saved_ffmpeg).expanduser().is_file():
            settings_error = settings_error or (
                f"The saved FFmpeg program was not found ({saved_ffmpeg}); using the default."
            )
            saved_ffmpeg = ""
        self.model_setup_done = settings.get("model_setup") == MODEL_SETUP_VERSION
        # Automatic setup switches to a newly offered default speech model once.
        self.default_speech_pending = (
            not self.model_setup_done and settings.get("speech_default") != DEFAULT_SPEECH_MODEL
        )
        # Only a user-chosen decoder is saved; discovery runs again on each launch.
        self.chosen_ffmpeg = ffmpeg or saved_ffmpeg
        self.ffmpeg = resolve_ffmpeg(self.chosen_ffmpeg or None) or ""
        if self.ffmpeg and Path(self.ffmpeg).expanduser().is_file():
            self.ffmpeg = str(Path(self.ffmpeg).expanduser().resolve())
        self.sessions: dict[str, Session] = {}
        self.active_id: str | None = None
        self.before_ids: set[str] = set()
        self.stop_file: Path | None = None
        self.output = ""
        self._job_active = False
        self.cancel_requested = False
        self.failed_import: list[str] | None = None
        self.speech_failure: tuple[str, str] | None = None
        self.speech_stage = SPEECH_STAGES["prepare"]
        self.dictation_window: DictationWindow | None = None
        self.closing = False
        self.exiting = False
        self.hidden_in_tray = False
        self.dictation_tray: DictationTray | None = None
        self.tray_preference = settings.get("tray_dictation", "")
        self.shortcut_preference = settings.get("global_shortcuts", "")
        # Settings → Storage: delete old versions and edit history after this many days.
        # None (Never) unless the student chose a period.
        self.history_days = parse_days(settings.get("history_days", ""))
        # The pass that deletes them runs off this thread (desktop_history).
        self.history_pass: HistoryPass | None = None
        self.history_result: Cleanup | None = None  # The last pass's, for tests and status.
        self._history_again = False
        self._history_callbacks: list[Callable[[Cleanup], None]] = []
        self.setup_dialog: ModelDialog | None = None
        # Settings → AI features. Off: no AI steps, the AI model is neither loaded nor
        # downloaded, and earlier AI results stay readable.
        self.ai_enabled = settings.get("ai_features") != "off"
        self.pending_setup_ai = list(dict.fromkeys(settings.get("pending_setup_ai", "").split()))
        self.pending_uninstall = ""  # The AI model to remove once background work stops.
        self.job_kind = "transcription"
        self.cleanup_written = False
        self.ai_step = ""
        self.ai_completed_step = ""
        self.job_cleaned_revision = ""
        self.ai_stage = ""
        self.job_on_cpu = False  # This AI job's GPU failed and it runs on the CPU.
        self.bg_on_cpu = False  # The same, for the running background version.
        self.job_arguments: list[str] = []
        self.job_device = ""
        # AI steps paused this session, by lecture, so Resume can start them again.
        self.paused_jobs: dict[str, PausedAIJob] = {}
        self.shown_id = ""  # The lecture whose version was last chosen for display.
        self.job_reported = False  # A finished job's message is showing in the status line.
        self.guide_dialog: QDialog | None = None
        self.showing_copy = False  # The box shows the user's typed copy of an AI version.
        self.pending_trash = ""  # A lecture to delete once its background step stops.
        self.redo_since: dict[str, datetime] = {}  # Redo all: older versions are remade.
        # Jobs to run after the current one (notes, then summary) and the tab to keep.
        self.followups: list[list[str]] = []
        self.keep_layer = ""
        self.text_size: int = DEFAULT_TEXT_SIZE
        # Versions prepared in the background: (lecture, worker arguments), oldest first.
        self.background: list[tuple[str, list[str]]] = []
        self.background_enabled = True  # Tests turn this off to keep runs predictable.
        # What to prepare (Settings → Prepare in the background). An "off" saved by the
        # earlier single switch keeps everything off.
        was_off = settings.get("background_versions") == "off"
        self.background_prepare = {
            kind: settings.get(f"background_{kind}", "on" if on and not was_off else "off") == "on"
            for kind, on in PREPARE.items()
        }
        self.bg_job: tuple[str, list[str]] | None = None
        self.bg_stop: Path | None = None
        self.bg_superseded = False
        self.bg_output = ""
        # Dictation speech can run while the lecture/cleanup process loads AI.
        self.worker = ResidentWorker(self)
        self.worker.idle_timer.setInterval(120_000)
        self.speech_worker = ResidentWorker(self)
        self.worker.status.connect(self._model_status)
        self.speech_worker.status.connect(self._model_status)
        self.preload_timer = QTimer(self)
        self.preload_timer.setSingleShot(True)
        self.preload_timer.setInterval(300)  # One load after several quick changes.
        self.preload_timer.timeout.connect(self._preload_now)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._poll_job)
        self.polled: tuple[object, ...] | None = None  # What the last tick saw.
        self.placed_notes: tuple[tuple[object, ...], str] | None = None
        self.setWindowTitle("Audio Transcriber — Lecture library")
        self.resize(1100, 760)
        self.setMinimumHeight(420)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 18, 20, 18)
        self.manage_models_button = QPushButton("Manage models…")
        self.manage_models_button.setToolTip("Download or repair the speech and AI models.")
        self.manage_models_button.clicked.connect(self.manage_models)
        controls = WrappingControls()
        # Rarely changed choices (models, devices, recording type) live in the Settings
        # menu; these dropdowns stay the source of truth but are not shown in the window.
        self.model = QComboBox()
        self.model.setAccessibleName("Speech model")
        self.model.setObjectName("speechModel")
        self.model.setToolTip("The model that turns speech into text.")
        self.model.addItem("Choose a speech model", "")
        add_choices(
            self.model,
            (model_choice(m) for m in SPEECH_MODELS),
            recommended=DEFAULT_SPEECH_MODEL,
        )
        self.model.setCurrentIndex(max(0, self.model.findData(settings.get("model", ""))))
        self.device = QComboBox()
        self.device.setAccessibleName("Transcription device")
        self.device.setObjectName("transcriptionDevice")
        self.device.setToolTip(DEVICE_HINT)
        add_choices(
            self.device,
            (
                *SPEECH_DEVICES,
                ("auto", "Automatic", "Tests each chip first and uses the fastest."),
            ),
            recommended="CPU",
        )
        select(self.device, settings.get("device", "CPU"))
        self.import_button = QPushButton("Import audio…")
        self.import_button.setToolTip("Transcribe an audio or video file (WAV, MP3, M4A, or MP4).")
        self.import_button.clicked.connect(self.choose_import)
        controls.addWidget(self.import_button)
        self.link_button = QPushButton("Import from link…")
        self.link_button.setToolTip(
            "Transcribe a recording from a web link, including ones behind a sign-in."
        )
        self.link_button.clicked.connect(self.import_from_link)
        controls.addWidget(self.link_button)
        self.dictation_button = QPushButton("Dictation settings…")
        self.dictation_button.setToolTip("Speak and have the text typed into any app.")
        self.dictation_button.clicked.connect(self.open_dictation)
        controls.addWidget(self.dictation_button)
        # The switch sets the preference. Redo applies it to an existing recording.
        controls.addSpacing(16)
        self.mode_buttons: dict[str, QPushButton] = {}
        mode_group = QButtonGroup(self)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(0)
        for value, label, tip in (
            ("lecture", "Lecture", "Keeps everything that was said."),
            (
                "dictation",
                "Dictation",
                'When the speaker corrects themselves ("no, I mean…"), keeps only the correction.',
            ),
        ):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setToolTip(tip + " Used for new imports. Use Redo to apply it here.")
            button.clicked.connect(lambda _=False, v=value: self.set_recording_type(v))
            mode_group.addButton(button)
            mode_row.addWidget(button)
            self.mode_buttons[value] = button
        controls.addLayout(mode_row)
        # Pause shows only while something runs; Resume only for a lecture that stopped.
        self.pause_button = QPushButton("Pause")
        self.pause_button.setToolTip("Stop after the current part. Resume continues from there.")
        self.pause_button.clicked.connect(self.pause)
        controls.addWidget(self.pause_button)
        self.resume_button = QPushButton("Resume")
        self.resume_button.setToolTip("Continue the selected lecture from where it stopped.")
        self.resume_button.clicked.connect(self.resume_selected)
        controls.addWidget(self.resume_button)
        self.redo_button = QPushButton("Redo")
        self.redo_button.clicked.connect(self.redo_selected)
        controls.addWidget(self.redo_button)
        self.cancel_button = QPushButton("Cancel processing")
        self.cancel_button.setToolTip(
            "Stop this recording's processing after the current part. Keep completed work."
        )
        self.cancel_button.clicked.connect(self.cancel_processing)
        controls.addWidget(self.cancel_button)
        controls.addStretch(1)
        self.background_label = QLabel()
        self.background_label.setToolTip(
            "Other cleanup levels and note styles are prepared while the app is open, so "
            "picking one later is instant. Anything you start yourself runs first."
        )
        self.background_label.hide()
        controls.addWidget(self.manage_models_button)
        layout.addLayout(controls)
        self.cleanup_model = QComboBox()
        self.cleanup_model.setAccessibleName("Cleanup model")
        self.cleanup_model.setToolTip("The AI model for cleanup, formatting, and summaries.")
        add_choices(
            self.cleanup_model,
            (model_choice(m) for m, spec in MANIFEST.items() if spec.task == "text-cleanup"),
        )
        self.cleanup_model.setCurrentIndex(
            max(0, self.cleanup_model.findData(settings.get("cleanup_model", DEFAULT_MODEL)))
        )
        self.cleanup_mode = QComboBox()
        self.cleanup_mode.setAccessibleName("Cleanup mode")
        self.cleanup_mode.setToolTip("What kind of recording this is.")
        add_choices(
            self.cleanup_mode,
            (
                ("lecture", "Lecture", "Keeps everything that was said."),
                (
                    "dictation",
                    "Dictation",
                    'When you correct yourself ("no, I mean…"), keeps only the correction.',
                ),
            ),
        )
        select(self.cleanup_mode, settings.get("cleanup_mode", "lecture"))
        self.cleanup_mode.currentIndexChanged.connect(self._sync_mode_buttons)
        self._sync_mode_buttons()
        self.cleanup_style = QComboBox()
        self.cleanup_style.setAccessibleName("Cleanup style")
        self.cleanup_style.setToolTip(
            "How much the AI tidies the wording. Runs automatically after each import."
        )
        add_choices(
            self.cleanup_style, CLEANUP_LEVELS, recommended=PROCESSING_DEFAULTS["lecture"][0]
        )
        select(self.cleanup_style, settings.get("cleanup_style", PROCESSING_DEFAULTS["lecture"][0]))
        self.cleanup_device = QComboBox()
        self.cleanup_device.setAccessibleName("Cleanup device")
        self.cleanup_device.setToolTip("Which part of the computer runs the AI.")
        add_choices(self.cleanup_device, AI_DEVICES, recommended="AUTO")
        select(self.cleanup_device, settings.get("cleanup_device", "AUTO"))
        self.format_style = QComboBox()
        self.format_style.setAccessibleName("Formatting style")
        self.format_style.setToolTip(
            "How the Notes version is laid out. Runs automatically after each import."
        )
        add_choices(
            self.format_style,
            (
                ("off", "Off", "No Notes version."),
                ("prose", "Mostly prose", "Plain paragraphs. Quick, and needs no AI."),
                ("mixed", "Mixed", "Headings with short paragraphs, by the AI."),
                (
                    "structured",
                    "Mostly structured",
                    "Headings with bullet points, by the AI.",
                ),
            ),
            recommended=PROCESSING_DEFAULTS["lecture"][1],
        )
        select(self.format_style, settings.get("format_style", PROCESSING_DEFAULTS["lecture"][1]))
        self.preferred_cleanup = choice(self.cleanup_style)
        self.preferred_format = choice(self.format_style)
        self.cleanup_hint = QLabel(
            "AI cleanup, summaries, and Mixed or Structured formatting need the optional "
            "AI cleanup model. Download it from Manage models…"
        )
        self.cleanup_hint.setWordWrap(True)
        layout.addWidget(self.cleanup_hint)
        library_bar = QHBoxLayout()
        library_bar.setContentsMargins(0, 0, 0, 0)
        self.library_toggle_button = QPushButton("Hide library")
        self.library_toggle_button.setObjectName("libraryToggle")
        self.library_toggle_button.setAccessibleName("Toggle library")
        self.library_toggle_button.setStyleSheet("padding: 4px 10px;")
        self.library_toggle_button.clicked.connect(self.toggle_library)
        self.library_tabs = QTabBar()
        self.library_tabs.setExpanding(False)
        self.library_tabs.addTab("Lectures")
        self.library_tabs.addTab("Dictations")
        self.library_tabs.currentChanged.connect(self._switch_library)
        library_bar.addWidget(self.library_tabs)
        library_bar.addWidget(self.library_toggle_button)
        self.shortcut_label = QLabel("Shortcuts off")
        self.shortcut_label.setTextFormat(Qt.TextFormat.PlainText)
        self.shortcut_label.setToolTip(
            "Global dictation shortcuts. The microphone opens only when recording."
        )
        library_bar.addWidget(self.shortcut_label)
        library_bar.addStretch(1)
        self.background_label.setWordWrap(True)
        library_bar.addWidget(self.background_label)
        layout.addLayout(library_bar)
        self.split = QSplitter()
        split = self.split
        self.library_panel = QWidget()
        library_panel = self.library_panel
        library_layout = QVBoxLayout(library_panel)
        library_layout.setContentsMargins(0, 0, 0, 0)
        self.library_search = QLineEdit()
        self.library_search.setPlaceholderText("Search lectures")
        self.library_search.setAccessibleName("Search lectures")
        self.library_search.setClearButtonEnabled(True)
        self.library_search.textChanged.connect(self._filter_library)
        self.library_search.hide()  # Shown once the library is long enough to need it.
        library_layout.addWidget(self.library_search)
        self.library = QListWidget()
        self.library.setAccessibleName("Lecture library")
        self.library.setObjectName("lectureLibrary")
        self.library.setMinimumWidth(260)
        self.library.currentItemChanged.connect(self.show_selected)
        self.library.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.library.customContextMenuRequested.connect(self._library_menu)
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch(1)
        empty_text = QLabel("No lectures yet.\n\nImport audio, or drag an audio file here.")
        empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_text.setWordWrap(True)
        empty_text.setStyleSheet("font-size: 16px;")
        empty_layout.addWidget(empty_text)
        empty_import = QPushButton("Import audio…")
        empty_import.setAccessibleName("Import your first audio file")  # Unlike the top one.
        empty_import.clicked.connect(self.choose_import)
        empty_layout.addWidget(empty_import, 0, Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch(2)
        self.library_stack = QStackedWidget()
        self.library_stack.addWidget(empty)
        self.library_stack.addWidget(self.library)
        library_layout.addWidget(self.library_stack, 1)
        split.addWidget(library_panel)
        split.setCollapsible(0, True)
        split.splitterMoved.connect(self._splitter_moved)
        self.viewer_pane = QWidget()
        viewer = self.viewer_pane
        right = QVBoxLayout(viewer)
        right.setContentsMargins(0, 0, 0, 0)
        self.details = QLabel("Import audio or select a lecture from the library.")
        self.details.setWordWrap(True)
        # A long recording name without spaces must not widen the page.
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(self.details)
        tools = WrappingControls()
        self.layer = QComboBox()
        self.layer.setAccessibleName("Transcript layer")
        self.layer.setObjectName("transcriptLayer")
        # Item data is the layer's internal name; "AI" alone reads like "Al" in Segoe UI.
        add_choices(
            self.layer,
            (
                ("Raw", "Raw", "Exactly what the speech model heard."),
                ("Balanced", "Balanced", "Speech with custom words and basic cleanup."),
                ("Edited", "Edited", "Your own corrections."),
                ("AI", "AI cleanup", "The full text, tidied by the AI."),
                ("Formatted", "Formatted", "Condensed study notes of the whole lecture."),
                ("Summary", "Summary", "A short overview of the whole lecture."),
            ),
        )
        self.layer.setToolTip("Which version of the transcript to show and export.")
        self.layer.currentIndexChanged.connect(self.show_selected)
        # Tabs show only the versions this lecture has; the hidden dropdown stays in charge.
        self.version_tabs = QTabBar()
        self.version_tabs.setAccessibleName("Transcript version")
        self.version_tabs.setDocumentMode(True)
        self.version_tabs.setExpanding(False)
        self.version_tabs.currentChanged.connect(self._tab_chosen)
        self.search = QLineEdit()
        self.search.setAccessibleName("Find in transcript")
        self.search.setObjectName("transcriptSearch")
        self.search.setPlaceholderText("Find in transcript")
        self.search.setToolTip("Enter or F3 finds the next match; Ctrl+F jumps here.")
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self.find_text)
        tools.addWidget(self.search, 1)
        self.zoom_out_button, self.zoom_reset_button, self.zoom_in_button = self.add_zoom_buttons(
            tools
        )
        self.copy_button = QPushButton("Copy all")
        self.copy_button.setToolTip("Copy the version shown, ready to paste into notes or a doc.")
        self.copy_button.clicked.connect(self.copy_all)
        tools.addWidget(self.copy_button)
        self.export_format = QComboBox()
        self.export_format.setAccessibleName("Export format")
        self.export_format.setObjectName("exportFormat")
        self.export_format.setToolTip("File type for Export.")
        add_choices(
            self.export_format,
            (
                ("text", "Text (.txt)", "Plain text that opens anywhere."),
                ("markdown", "Markdown (.md)", "Keeps headings and bullets for note apps."),
                ("srt", "Subtitles (.srt)", "Timed captions for video players."),
                ("json", "Data (.json)", "Full detail for other programs."),
            ),
        )
        # The file types live in the Export menu; this hidden dropdown stays in charge.
        export_menu = QMenu(self)
        export_menu.setToolTipsVisible(True)
        self.export_actions: dict[str, QAction] = {}
        for row in range(self.export_format.count()):
            value = str(self.export_format.itemData(row))
            action = export_menu.addAction(self.export_format.itemText(row) + "…")
            action.setToolTip(
                str(self.export_format.itemData(row, Qt.ItemDataRole.ToolTipRole) or "")
            )
            action.triggered.connect(lambda _=False, v=value: self.export_as(v))
            self.export_actions[value] = action
        self.export_button = QPushButton("Export")
        self.export_button.setToolTip("Save the version shown as a file.")
        self.export_button.setMenu(export_menu)
        tools.addWidget(self.export_button)
        right.addLayout(tools)
        self.player = LecturePlayer()
        self.player.seek_button.clicked.connect(self.seek_selected_segment)
        self.player.seek_button.hide()  # Clicking a line in Original or Edited seeks there.
        self.player.play_button.setToolTip(
            "Play or pause the recording (Ctrl+Space). Ctrl+Enter plays from the text cursor."
        )
        self.player.player.positionChanged.connect(self._highlight_playing)
        self.segment_starts: list[float] = []
        self.cursor_segment = -1
        self.playing_segment = -1
        right.addWidget(self.player)
        edit_controls = WrappingControls()
        # Typing in the text replaces the old edit dialog; the method stays for the
        # one-segment flow (uncertainty flag) and its tests.
        self.edit_button = QPushButton("Edit selected segment…")
        self.edit_button.clicked.connect(self.edit_selected_segment)
        self.history_button = QPushButton("Revision history…")
        self.history_button.setToolTip("See your earlier saved edits.")
        self.history_button.clicked.connect(self.show_history)
        edit_controls.addWidget(self.history_button)
        # Cleanup and formatting run automatically after import; these rerun them on
        # the selected lecture with the choice picked here.
        # A level or style already made for this lecture is shown at once; Redo runs it
        # again. The checkmark marks the version on screen.
        cleanup_menu = QMenu("Clean up", self)
        cleanup_menu.setToolTipsVisible(True)
        self.cleanup_action = cleanup_menu.menuAction()
        self.cleanup_choices: dict[str, QAction] = {}
        for value, label, explanation in CLEANUP_LEVELS[1:]:
            action = cleanup_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, v=value: self.pick_cleanup(v))
            action.setToolTip(explanation)
            self.cleanup_choices[value] = action
        cleanup_menu.addSeparator()
        # One Redo for everything, at the bottom of both menus.
        self.redo_actions = [cleanup_menu.addAction("Redo all", self.redo_all)]
        cleanup_menu.aboutToShow.connect(self._mark_choices)
        format_menu = QMenu("Format", self)
        format_menu.setToolTipsVisible(True)
        self.format_action = format_menu.menuAction()
        self.format_choices: dict[str, QAction] = {}
        for row in range(1, self.format_style.count()):
            value = str(self.format_style.itemData(row))
            action = format_menu.addAction(
                self.format_style.itemText(row).removesuffix(" (recommended)")
            )
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, v=value: self.pick_format(v))
            action.setToolTip(
                str(self.format_style.itemData(row, Qt.ItemDataRole.ToolTipRole) or "")
            )
            self.format_choices[value] = action
        format_menu.addSeparator()
        self.summary_action = format_menu.addAction("Write a summary")
        self.summary_action.setToolTip("Write a short summary of the main takeaways.")
        self.summary_action.triggered.connect(lambda: self.start_summary())
        self.redo_actions.append(format_menu.addAction("Redo all", self.redo_all))
        for redo in self.redo_actions:
            redo.setToolTip(
                "Make this lecture's cleanup, notes, and summary again; other levels "
                "and styles are then remade in the background."
            )
        format_menu.aboutToShow.connect(self._mark_choices)
        self.cleanup_button = QPushButton("Clean up")
        self.cleanup_button.setToolTip("Tidy this lecture's wording again at the level you pick.")
        self.cleanup_button.setMenu(cleanup_menu)
        edit_controls.addWidget(self.cleanup_button)
        self.format_button = QPushButton("Format")
        self.format_button.setToolTip("Lay out this lecture's notes in a style.")
        self.format_button.setMenu(format_menu)
        edit_controls.addWidget(self.format_button)
        self.revert_button = QPushButton("Undo my edits")
        self.revert_button.setToolTip("Show the AI's version again. Your edits stay in history.")
        self.revert_button.clicked.connect(self.revert_edits)
        self.revert_button.hide()
        edit_controls.addWidget(self.revert_button)
        # A copy typed on an earlier AI version stays one click from the newer version.
        self.other_copy_button = QPushButton("Open my edited copy")
        self.other_copy_button.setToolTip(
            "Switch between your edited copy of an earlier AI version and the newer one. "
            "Both are kept."
        )
        self.other_copy_button.clicked.connect(self.switch_edited_copy)
        self.other_copy_button.hide()
        edit_controls.addWidget(self.other_copy_button)
        self.opened_copy: dict[tuple[str, str], str] = {}  # (lecture, version): AI revision
        edit_controls.addStretch(1)
        right.addLayout(edit_controls)
        self.transcript = TranscriptBox()
        self.transcript.setAccessibleName("Transcript")
        self.transcript.setObjectName("transcript")
        self.transcript.setReadOnly(True)
        self.transcript.setPlaceholderText("The transcript appears here once it is ready.")
        # Several readable lines at any window height; a short window scrolls the page.
        self.transcript.setMinimumHeight(EDITOR_MIN_HEIGHT)
        # Typing is saved shortly after it stops, and before switching away.
        self.rendering = False
        self.dirty = False  # Typing not yet saved.
        self.rendered: tuple[str, str] | None = None  # (lecture, version) in the box
        self.rendered_key: tuple[object, ...] | None = None
        self.rendered_ai_rev: str | None = None
        self.rendered_user_rev: str | None = None
        # Notes and Summary: the Markdown shown, kept so saving rewrites only typing.
        self.loaded_markdown: LoadedMarkdown | None = None
        self.saved_markdown = ""  # What the shown version holds on disk now.
        # A draft that cannot be saved: why, whether it conflicts with a change made
        # elsewhere, and whether the student was already asked what to do with it.
        self.save_problem = ""
        self.save_conflict = False
        self.draft_offered = False
        self.resolving_draft = False
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(1500)
        self.save_timer.timeout.connect(self._autosave)
        self.transcript.textChanged.connect(self._text_edited)
        self.transcript.cursorPositionChanged.connect(self._cursor_moved)
        self.transcript.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.transcript.customContextMenuRequested.connect(self._transcript_menu)
        self.transcript.zoom.connect(lambda step: self.set_text_size(self.text_size + step))
        self.transcript.play.connect(self.play_from)
        self.transcript.play_here.connect(self.play_from_cursor)
        # Copy all builds its clipboard text here, without the play links.
        self.copy_box = QTextEdit(self)
        offline(self.copy_box)
        self.copy_box.hide()
        # Version tabs sit on the top edge of the text they switch.
        page = QVBoxLayout()
        page.setSpacing(0)
        tabs_row = QHBoxLayout()
        tabs_row.addWidget(self.version_tabs)
        tabs_row.addStretch(1)
        self.saved_label = QLabel("")
        self.saved_label.setStyleSheet("color: palette(placeholder-text);")
        tabs_row.addWidget(self.saved_label)
        # Notes and Summary: Read typesets formulas; Edit is the text box with their source.
        self.read_button = QPushButton("Read")
        self.read_button.setObjectName("readButton")
        self.read_button.setStyleSheet("padding: 5px 10px;")
        self.read_button.clicked.connect(self.toggle_reading)
        self.read_button.hide()
        tabs_row.addWidget(self.read_button)
        self.popout_button = QPushButton("Pop out")
        self.popout_button.setObjectName("popoutButton")
        self.popout_button.setAccessibleName("Pop out text view")
        self.popout_button.setToolTip("Open the active text tab in a separate resizable window.")
        self.popout_button.setStyleSheet("padding: 5px 10px;")
        self.popout_button.clicked.connect(self.toggle_popout)
        tabs_row.addWidget(self.popout_button)
        page.addLayout(tabs_row)
        self.text_stack = QStackedWidget()
        self.text_stack.addWidget(self.transcript)
        self.read_view: ReadView | None = None  # Made the first time Read is used.
        self.reading = False
        self.read_choice: dict[tuple[str, str], bool] = {}  # Read or Edit, as last chosen.
        self.reading_failed = ""  # Why the reading view is unavailable this session.
        page.addWidget(self.text_stack, 1)
        right.addLayout(page, 1)
        self.popout_placeholder = QWidget()
        placeholder_layout = QVBoxLayout(self.popout_placeholder)
        placeholder_layout.addStretch(1)
        self.popout_status_label = QLabel("Text view is open in a separate window.")
        self.popout_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.popout_status_label.setWordWrap(True)
        self.popout_status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        placeholder_layout.addWidget(self.popout_status_label)
        placeholder_buttons = QVBoxLayout()
        self.show_popout_button = QPushButton("Show text window")
        self.show_popout_button.setObjectName("showPopoutButton")
        self.show_popout_button.clicked.connect(self.show_popout_window)
        placeholder_buttons.addWidget(self.show_popout_button, 0, Qt.AlignmentFlag.AlignCenter)
        self.dock_back_button = QPushButton("Dock back")
        self.dock_back_button.setObjectName("dockBackButton")
        self.dock_back_button.clicked.connect(self.dock_text_view)
        placeholder_buttons.addWidget(self.dock_back_button, 0, Qt.AlignmentFlag.AlignCenter)
        placeholder_layout.addLayout(placeholder_buttons)
        placeholder_layout.addStretch(2)
        self.viewer_host = QStackedWidget()
        self.viewer_host.addWidget(self.viewer_pane)
        self.viewer_host.addWidget(self.popout_placeholder)
        split.addWidget(self.viewer_host)
        split.setCollapsible(1, False)
        split.setStretchFactor(1, 3)
        self.library_pages = QStackedWidget()
        self.library_pages.addWidget(split)
        layout.addWidget(self.library_pages, 1)
        self.mode_status = QLabel()
        self.mode_status.setWordWrap(True)
        layout.addWidget(self.mode_status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.hide()  # Shown only while a job runs.
        self.status = QLabel(settings_error or "Ready.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.updates = UpdateDialog(self)
        file_menu = self.menuBar().addMenu("File")
        file_menu.setToolTipsVisible(True)
        link_action = file_menu.addAction("Import from link…", self.import_from_link)
        link_action.setToolTip("Transcribe a recording from a web link.")
        file_menu.addAction("Pending link downloads…", self.choose_pending_link_download)
        file_menu.addSeparator()
        library_action = file_menu.addAction("Open library folder", self.open_library_folder)
        library_action.setToolTip("Where your recordings and transcripts are stored.")
        self.show_recording_action = file_menu.addAction(
            "Show recording in folder", self.show_recording
        )
        self.show_recording_action.setToolTip("Open the folder with the selected lecture's audio.")
        trash = file_menu.addAction("Trash…", self.show_trash)
        trash.setToolTip(f"Restore deleted lectures within {TRASH_DAYS} days.")
        file_menu.addSeparator()
        file_menu.addAction("Exit", self.close)
        view_menu = self.menuBar().addMenu("View")
        view_menu.setToolTipsVisible(True)
        self.library_action = view_menu.addAction("Show library")
        self.library_action.setCheckable(True)
        self.library_action.setChecked(True)
        self.library_action.setShortcut(QKeySequence("Ctrl+B"))
        self.library_action.setToolTip("Show or hide the library sidebar.")
        self.library_action.triggered.connect(
            lambda checked: self.set_library_collapsed(not checked)
        )
        self.popout_action = view_menu.addAction("Pop out text view")
        self.popout_action.setToolTip("Open the active text tab in a separate resizable window.")
        self.popout_action.triggered.connect(self.toggle_popout)
        view_menu.addSeparator()
        self.zoom_in_action = view_menu.addAction("Zoom in")
        self.zoom_in_action.setShortcut(QKeySequence("Ctrl++"))
        self.zoom_in_action.triggered.connect(lambda: self.set_text_size(self.text_size + 1))
        self.zoom_out_action = view_menu.addAction("Zoom out")
        self.zoom_out_action.setShortcut(QKeySequence("Ctrl+-"))
        self.zoom_out_action.triggered.connect(lambda: self.set_text_size(self.text_size - 1))
        self.zoom_reset_action = view_menu.addAction("Reset zoom")
        self.zoom_reset_action.setShortcut(QKeySequence("Ctrl+0"))
        self.zoom_reset_action.triggered.connect(lambda: self.set_text_size(DEFAULT_TEXT_SIZE))
        settings_menu = self.menuBar().addMenu("Settings")
        settings_menu.setToolTipsVisible(True)
        self.choice_menus = [
            self._choice_menu(settings_menu, "Cleanup for new imports", self.cleanup_style),
            self._choice_menu(settings_menu, "Formatting for new imports", self.format_style),
        ]
        prepare_menu = settings_menu.addMenu("Prepare in the background")
        prepare_menu.setToolTipsVisible(True)
        self.background_actions: dict[str, QAction] = {}
        for kind, label, tip in (
            (
                "notes",
                "Other note styles",
                "After cleanup, also make the cleanup's notes in each style (Mostly prose, "
                "Mixed, Mostly structured) so switching style is instant.",
            ),
            (
                "levels",
                "Other cleanup levels",
                "Also clean up at the other levels (Light, Medium, Heavy), each with a "
                "summary and the note styles chosen above. Keeps the AI model busy much longer.",
            ),
        ):
            action = prepare_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.background_prepare[kind])
            action.setToolTip(tip + " Runs on battery too.")
            action.toggled.connect(lambda on, kind=kind: self.set_background(kind, on))
            self.background_actions[kind] = action
        settings_menu.addSeparator()
        self.choice_menus += [
            self._choice_menu(settings_menu, "Speech model", self.model),
            self._choice_menu(settings_menu, "Speech device", self.device),
        ]
        settings_menu.addSeparator()
        self.ai_action = settings_menu.addAction("AI features")
        self.ai_action.setCheckable(True)
        self.ai_action.setChecked(self.ai_enabled)
        self.ai_action.setToolTip(
            "AI cleanup, notes with headings, summaries, and dictation cleanup. Off: the AI "
            "model is not loaded or downloaded; earlier AI results stay readable."
        )
        self.ai_action.toggled.connect(self.set_ai_enabled)
        self.uninstall_ai_action = settings_menu.addAction(
            "Uninstall AI model…", self.uninstall_ai_model
        )
        self.uninstall_ai_action.setToolTip(
            "Delete the AI model and its compiled cache to free space, and turn AI features off."
        )
        self.choice_menus += [
            self._choice_menu(settings_menu, "AI model", self.cleanup_model),
            self._choice_menu(settings_menu, "AI device", self.cleanup_device),
        ]
        settings_menu.addSeparator()
        self.defaults_action = settings_menu.addAction(
            "Restore recommended settings", self.restore_recommended
        )
        self.defaults_action.setToolTip("Put every setting back to its recommended choice.")
        settings_menu.addSeparator()
        self.manage_models_action = settings_menu.addAction("Manage models…", self.manage_models)
        self.manage_models_action.setToolTip(self.manage_models_button.toolTip())
        self.models_action = settings_menu.addAction("Model folder…", self.choose_models)
        self.ffmpeg_action = settings_menu.addAction("FFmpeg program…", self.choose_ffmpeg)
        settings_menu.addAction("Storage…", self.show_storage)
        settings_menu.addAction("Words and snippets…", lambda: self.open_word_settings())
        self.tray_action = settings_menu.addAction("Keep dictation running in the tray")
        self.tray_action.setCheckable(True)
        self.tray_action.setEnabled(QSystemTrayIcon.isSystemTrayAvailable())
        self.tray_action.triggered.connect(self.set_tray_dictation)
        self.startup_action = settings_menu.addAction("Start with Windows")
        self.startup_action.setCheckable(True)
        self.startup_action.setChecked(startup_enabled())
        self.startup_action.setEnabled(sys.platform == "win32")
        self.startup_action.triggered.connect(self.set_windows_startup)
        self.keep_video_action = settings_menu.addAction("Keep video when importing")
        self.keep_video_action.setCheckable(True)
        self.keep_video_action.setChecked(settings.get("keep_video") == "on")
        self.keep_video_action.setToolTip(
            "The app plays audio only. Off: an imported video's audio is kept unchanged "
            "and its video is not saved, which takes much less space."
        )
        self.keep_video_action.toggled.connect(lambda _: self._save_settings())
        self.link_browser = QComboBox(self)
        self.link_browser.hide()
        self.link_browser.setToolTip("Choose the browser the app opens for web recordings.")
        for key, browser in LINK_BROWSERS.items():
            self.link_browser.addItem(browser.name, key)
        saved_browser = settings.get("link_browser", DEFAULT_LINK_BROWSER)
        select(
            self.link_browser,
            saved_browser if saved_browser in LINK_BROWSERS else DEFAULT_LINK_BROWSER,
        )
        self._choice_menu(settings_menu, "Browser for link imports", self.link_browser)
        settings_menu.addAction("Reset browser sign-in…", self.reset_browser_sign_in)
        help_menu = self.menuBar().addMenu("Help")
        guide = getting_started_page()
        if guide is not None:
            help_menu.addAction("Getting started", lambda: self.show_guide(guide))
        help_menu.addAction("Check for updates…", self.show_updates)
        help_menu.addAction("Open log folder", self.open_log_folder)
        self.model.currentIndexChanged.connect(self._buttons)  # The device may not apply.
        self.cleanup_style.currentIndexChanged.connect(self._cleanup_preference_changed)
        self.format_style.currentIndexChanged.connect(self._format_preference_changed)
        self.export_format.currentIndexChanged.connect(self._buttons)
        for selector in (
            self.model,
            self.device,
            self.cleanup_model,
            self.cleanup_device,
            self.cleanup_style,
            self.format_style,
        ):
            selector.currentIndexChanged.connect(self.preload_models)
        # The page scrolls when the window is too short; progress and status stay in view
        # below it.
        layout.setContentsMargins(20, 18, 20, 8)
        self.page_scroll = PageScrollArea(central)
        self.wheel_router = WheelRouter(self.page_scroll)
        self.wheel_router.watch_control(self.player.slider)
        self.wheel_router.watch_control(self.version_tabs)
        self.transcript.overscroll = self._overscroll
        frame = QWidget()
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(0)
        frame_layout.addWidget(self.page_scroll, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(20, 0, 20, 12)
        footer.addWidget(self.progress)
        footer.addWidget(self.status)
        frame_layout.addLayout(footer)
        self.setCentralWidget(frame)
        self.setStyleSheet(
            # Combo-box padding would clip item text: Qt sizes boxes without it.
            "QPushButton { padding: 7px 12px; } QLineEdit { padding: 5px; }"
        )
        self._folder_labels()
        for keys, slot in (
            ("Ctrl+F", self._focus_search),
            ("F3", self.find_text),
            ("Ctrl+Space", self._toggle_active_audio),
            ("Ctrl+=", lambda: self.set_text_size(self.text_size + 1)),
            ("Ctrl+E", self.toggle_reading),
        ):
            QShortcut(QKeySequence(keys), self, slot)
        delete_key = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self.library)
        delete_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_key.activated.connect(self.delete_lecture)
        self.setAcceptDrops(True)
        self.import_queue: list[Path] = []
        self.link_dialog: LinkImportDialog | None = None
        try:
            pending_link_downloads(self.store.data_dir, sweep=True)
        except OSError:
            pass  # Retry on the next launch.
        self.tray: QSystemTrayIcon | None = None
        self.popout_window: PopoutTextWindow | None = None
        self.popped_out = False
        self._closing_popout = False
        self.popout_geometry = settings.get("popout_geometry", "")
        self.library_collapsed = False
        self.expanded_library_split = QByteArray()
        # Size, layout, text size, and the last lecture and version come back next time.
        self.text_size = DEFAULT_TEXT_SIZE
        try:
            self.text_size = int(settings.get("text_size", DEFAULT_TEXT_SIZE))
        except ValueError:
            pass  # A damaged text size just means the default size.
        restore_usable_geometry(
            self,
            settings.get("window_geometry", ""),
            default_size=(1100, 760),
            min_size=(560, 420),
        )
        if settings.get("library_split"):
            try:
                raw_split = QByteArray.fromHex(settings["library_split"].encode())
                if not raw_split.isEmpty() and self.split.restoreState(raw_split):
                    self.expanded_library_split = raw_split
            except ValueError:
                pass  # A damaged layout setting just means the default layout.
        if settings.get("library_collapsed") == "on":
            self.set_library_collapsed(True)
        else:
            ensure_usable_splitter(self.split, min_left=260, min_right=240)
        self.set_text_size(self.text_size)
        self.restore_lecture = settings.get("last_lecture", "")
        self.restore_version = settings.get("last_version", "")
        try:
            expired = empty_trash(self.store)
        except OSError, TrashError:
            expired = 0  # Tried again at the next start.
        # Old dictation takes go at startup and every hour (dictation window setting).
        self.prune_dictation()
        self.dictation_prune_timer = QTimer(self)
        self.dictation_prune_timer.setInterval(DICTATION_PRUNE_MS)
        self.dictation_prune_timer.timeout.connect(self.prune_dictation)
        self.dictation_prune_timer.start()
        # So do old versions and edit history, once a period is chosen (Settings → Storage).
        self.prune_history()
        self.history_prune_timer = QTimer(self)
        self.history_prune_timer.setInterval(DICTATION_PRUNE_MS)
        self.history_prune_timer.timeout.connect(self.prune_history)
        self.history_prune_timer.start()
        self.refresh()
        for session_id, item in self.sessions.items():
            marker = self.store.session_dir(session_id) / "pending-ai.json"
            handoff = marker.with_name("pending-setup-ai.json")
            cancelled = self._cancelled_marker(session_id).exists()
            if marker.is_file() and not cancelled:
                try:
                    self.paused_jobs[session_id] = PausedAIJob.read(marker, session_id)
                except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
                    self.status.setText(f"Could not read the saved processing step: {error}")
            if cancelled or session_id in self.paused_jobs or not self.ai_enabled:
                # An interrupted handoff may leave both records. The specific step wins.
                if session_id in self.pending_setup_ai:
                    self.pending_setup_ai.remove(session_id)
                if handoff.is_file():
                    try:
                        handoff.unlink()
                    except OSError as error:
                        self.status.setText(f"Could not clear a saved setup request: {error}")
            elif item.status == "ready" and handoff.is_file():
                if session_id not in self.pending_setup_ai:
                    self.pending_setup_ai.append(session_id)
        if self.paused_jobs or self.pending_setup_ai:
            self.refresh()
        if expired:
            self.status.setText(
                f"Removed {expired} lecture(s) that were in the Trash for over {TRASH_DAYS} days."
            )

    def prune_dictation(self) -> int:
        """Delete dictation takes older than the saved setting (30 days by default)."""
        root = self.store.data_dir / "dictation"
        days = history_days(root)
        if not days:
            return 0
        dictation = self.dictation_window
        busy = dictation is not None and dictation.busy
        try:
            removed = remove_takes(root, days, {dictation.ident} if dictation and busy else ())
        except OSError:
            return 0  # Tried again within the hour.
        if removed and dictation is not None and not busy:
            dictation._refresh_history()
        return removed

    def prune_history(self, done: Callable[[Cleanup], None] | None = None) -> None:
        """Delete saved AI versions and edit history older than the Storage setting
        (Never by default), off this thread. Lectures a job or an unsaved draft uses are
        left alone. `done` gets the result; a pass already running is followed by one
        more, so a new setting always takes effect."""
        if done is not None:
            self._history_callbacks.append(done)
        if self.history_days is None or self.exiting:
            if self.history_pass is None:
                self._history_finished(None)  # Nothing to delete; tell whoever asked.
            return
        if self.history_pass is not None:
            self._history_again = True
            return
        work = HistoryPass(self.store, self.history_days, self._history_skip(), parent=self)
        work.finished.connect(self._history_finished)
        self.history_pass = work
        work.start()

    def _history_finished(self, result: Cleanup | None) -> None:
        work, self.history_pass = self.history_pass, None
        if work is not None:
            work.deleteLater()
        result = result or Cleanup()
        self.history_result = result
        if self.rendered is not None and self.rendered[0] in result.lectures and not self.dirty:
            self.rendered_key = None  # An edited copy it offered may be gone.
            self.show_selected()
        if self._history_again and not self.exiting:
            self._history_again = False
            self.prune_history()  # Callbacks wait for the pass with the newest setting.
            return
        callbacks, self._history_callbacks = self._history_callbacks, []
        for callback in callbacks:
            callback(result)

    def _claim_from_history(self, session_id: str | None) -> None:
        """The student is now using this lecture: a running pass leaves it alone."""
        if session_id and self.history_pass is not None:
            self.history_pass.claim(session_id)

    def _stop_history(self) -> None:
        if self.history_pass is not None:
            self.history_pass.stop()  # Waits about a second at most.

    def _history_skip(self) -> set[str]:
        busy = self._lectures_in_use()
        if self.dirty and self.rendered is not None:
            busy.add(self.rendered[0])
        return busy

    def set_history_days(
        self, days: int | None, done: Callable[[Cleanup], None] | None = None
    ) -> None:
        """Settings → Storage: save the period, then delete what is older than it now;
        `done` gets what was deleted."""
        self.history_days = days
        self._save_settings()
        self.prune_history(done)

    @property
    def processing(self) -> bool:
        """A transcription, AI job, or dictation is running; model downloads are separate."""
        return self._job_active or bool(self.dictation_window and self.dictation_window.busy)

    @property
    def busy(self) -> bool:
        return self.processing or bool(self.setup_dialog and self.setup_dialog.task)

    def model_installed(self, model_id: str) -> bool:
        if self.setup_dialog and model_id in self.setup_dialog.pending_installs:
            return False
        spec = MANIFEST.get(model_id)
        if spec is None or (self.model_root, model_id) in self.damaged_models:
            return False
        try:
            return check_model_files(self.model_root, spec) is not None
        except AcquisitionError, OSError:
            return False

    def _check_model_failure(self, message: str) -> None:
        for model in MANIFEST:
            if f"{model} fails its integrity check" in message:
                self.damaged_models.add((self.model_root, model))
                if self.setup_dialog:
                    self.setup_dialog.refresh(keep_status=True)
                self._buttons()

    @property
    def cleanup_available(self) -> bool:
        """AI features are on and the AI model is installed."""
        return self.ai_enabled and self.model_installed(str(self.cleanup_model.currentData()))

    def ai_ready(self, model_id: str) -> bool:
        """Whether AI steps may use this text model (AI features on, model installed)."""
        return self.ai_enabled and self.model_installed(model_id)

    def setup_models(self) -> tuple[str, ...]:
        """What automatic setup downloads; not the AI model while AI features are off."""
        return tuple(m for m in SETUP_MODELS if self.ai_enabled or m != DEFAULT_MODEL)

    @property
    def ai_model_downloading(self) -> bool:
        dialog = self.setup_dialog
        return dialog is not None and dialog.downloading(str(self.cleanup_model.currentData()))

    def ai_model_size(self) -> str:
        spec = MANIFEST.get(str(self.cleanup_model.currentData()))
        return size_text(spec.download_bytes) if spec else "several GB"

    def set_ai_enabled(self, enabled: bool) -> None:
        """Settings → AI features. Turning it on without the AI model offers its download."""
        model = str(self.cleanup_model.currentData())
        if enabled and not self.ai_enabled:
            downloading = self.ai_model_downloading
            if not self.model_installed(model) and not downloading:
                if not self.confirm_ai_download():
                    self._sync_ai_controls()
                    self.status.setText("AI features stay off.")
                    return
                self.ai_enabled = True
                self._save_ai_setting()
                self.manage_models()
                if self.setup_dialog is not None:
                    self.setup_dialog.download_now(model)
                self.status.setText(
                    "Downloading the AI model. You can keep working; Manage models shows "
                    "progress. AI features start once it is ready."
                )
            else:
                self.ai_enabled = True
                self._save_ai_setting()
                self.enable_ai_defaults()
                self.status.setText(
                    "AI features are on. They start once the AI model finishes downloading."
                    if downloading
                    else "AI features are on."
                )
        elif not enabled and self.ai_enabled:
            self.ai_enabled = False
            if self.pending_setup_ai:
                self.pending_setup_ai.clear()
                self.refresh()
            self._save_ai_setting()
            # Nothing more is prepared in the background; a running step stops after its
            # current block and is not tried again.
            self.background.clear()
            self.pause_background()
            self._update_background_label()
            if self.setup_dialog is not None:
                self.setup_dialog.skip(model)  # Setup no longer downloads it.
            self.status.setText(
                "AI features are off. Earlier cleanups, notes, and summaries stay readable."
            )
        self._sync_ai_controls()
        self._buttons()
        self.preload_models()  # Loads or unloads the AI model.

    def _save_ai_setting(self) -> None:
        try:
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save settings: {error}")

    def _sync_ai_controls(self) -> None:
        with QSignalBlocker(self.ai_action):
            self.ai_action.setChecked(self.ai_enabled)
        if self.setup_dialog is not None:
            self.setup_dialog.refresh_ai()

    def confirm_ai_download(self) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Turn on AI features?")
        box.setText("AI features need the AI model, which isn't downloaded.")
        box.setInformativeText(
            f"It is a {self.ai_model_size()} download. You can keep working while it "
            "downloads, and afterwards it runs offline. It needs several GB of memory."
        )
        download = box.addButton(
            f"Download ({self.ai_model_size()})", QMessageBox.ButtonRole.AcceptRole
        )
        box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(download)
        box.exec()
        return box.clickedButton() is download

    def ai_files(self) -> list[Path]:
        """The AI model's folders and compiled caches: what Uninstall AI model removes."""
        return [
            *model_folders(self.model_root, str(self.cleanup_model.currentData())),
            *ai_cache_locations(self.store),
        ]

    def ai_removal_blocked(self) -> str:
        """Why the AI model cannot be removed now, or ""."""
        if self.setup_dialog is not None and self.setup_dialog.task:
            return "Wait for the model download to finish or stop it first."
        if self.processing:
            return "Pause or finish the current work first."
        if self.pending_uninstall:
            return "The AI model is already being removed."
        return ""

    def uninstall_ai_model(self, parent: QWidget | None = None) -> None:
        """Delete the AI model and its compiled cache, and turn AI features off."""
        parent = parent or self
        reason = self.ai_removal_blocked()
        if reason:
            QMessageBox.information(parent, "Uninstall AI model", reason)
            return
        try:
            present = [path for path in self.ai_files() if path.exists()]
            size = sum(map(folder_bytes, present))
        except OSError as error:
            QMessageBox.warning(parent, "Uninstall AI model", str(error))
            return
        if not present:
            QMessageBox.information(parent, "Uninstall AI model", "The AI model is not installed.")
            return
        answer = QMessageBox.question(
            parent,
            "Uninstall AI model",
            f"Delete the AI model and its compiled cache? This frees {size_text(size)}.\n\n"
            "AI features turn off. Your cleanups, notes, and summaries stay readable, and "
            f"turning AI features on again downloads the model ({self.ai_model_size()}).",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.set_ai_enabled(False)
        self.pending_uninstall = str(self.cleanup_model.currentData())
        if self.bg_job is not None:
            self.status.setText("Removing the AI model once its background work stops…")
            return  # _bg_done continues.
        self._remove_ai_model()

    def _remove_ai_model(self) -> None:
        """Restart the model process without the AI model (unloading alone leaves much of
        its memory held), and delete the files between the two processes, once nothing
        has them open. Work started meanwhile waits for the new process."""
        model = self.pending_uninstall
        if not model or self.exiting:
            return
        if self.busy or self.bg_job is not None:
            self.pending_uninstall = ""
            self.status.setText(
                "The AI model was not uninstalled: pause or finish the current work, then try "
                "again."
            )
            self._buttons()
            return

        def remove() -> None:
            self.pending_uninstall = ""
            try:
                size = sum(map(folder_bytes, self.ai_files()))
                for cache in ai_cache_locations(self.store):
                    if cache.resolve() != cache:
                        raise OSError(f"Cache location redirects to another folder: {cache}")
                    remove_cache_tree(cache)
                remove_model(self.model_root, model)
                self.status.setText(f"Uninstalled the AI model and freed {size_text(size)}.")
            except OSError as error:
                self.status.setText(f"Could not uninstall the AI model: {error}")
            self._sync_ai_controls()
            self._buttons()

        self.preload_timer.stop()
        self.worker.selection = self.model_selection()  # Without the AI model (AI is off).
        if self.worker.restart(remove):
            if self.pending_uninstall:  # The callback can run immediately if already parked.
                self.status.setText("Uninstalling the AI model…")
        else:
            self.pending_uninstall = ""
            self.status.setText("The AI model was not uninstalled: the model process is busy.")
        self._buttons()

    def manage_models(self) -> None:
        if self.setup_dialog is None:
            self.setup_dialog = ModelDialog(self)
        self.setup_dialog.show()
        self.setup_dialog.raise_()

    def enable_ai_defaults(self) -> None:
        """Restore the chosen import settings after the text model becomes available."""
        if not self.cleanup_available:
            return
        select(self.cleanup_style, self.preferred_cleanup)
        select(self.format_style, self.preferred_format)
        self._buttons()
        QTimer.singleShot(0, self._next_import)

    def _cleanup_preference_changed(self) -> None:
        self.preferred_cleanup = choice(self.cleanup_style)
        self._buttons()

    def _format_preference_changed(self) -> None:
        self.preferred_format = choice(self.format_style)
        self._buttons()

    def show_updates(self) -> None:
        self.updates.show()
        self.updates.check_now(True)

    def first_launch(self) -> None:
        self.adopt_default_speech()  # Already downloaded, for example by an earlier setup.
        installed = [m for m in SPEECH_MODELS if self.model_installed(m)]
        if installed and not self.model_installed(str(self.model.currentData() or "")):
            self.model.setCurrentIndex(self.model.findData(installed[0]))
        missing = [m for m in self.setup_models() if not self.model_installed(m)]
        if missing and not self.model_setup_done:
            # Setup downloads the models every feature needs until it finishes or the
            # user stops it; an interrupted setup continues on the next launch.
            if self.hidden_in_tray and not installed:
                self._bring_to_front()
            self.manage_models()
            if self.setup_dialog is not None:
                self.setup_dialog.start()
        elif not self.model_setup_done:
            self.finish_model_setup()  # Everything setup downloads is already here.
        elif not installed and not self.sessions:
            if self.hidden_in_tray:
                self._bring_to_front()
            self.manage_models()
        self.preload_models()
        self.updates.auto_check()
        QTimer.singleShot(0, self._next_import)

    def preload_models(self, *_: object) -> None:
        """Load the selected models in the background (after a short pause for more changes)."""
        if not self.closing and not self.exiting:
            self.job_reported = False  # A new choice: its load result may be shown.
            self.preload_timer.start()

    def _preload_now(self) -> None:
        if not self.closing and not self.exiting:
            self._preload_workers()

    def _restore_tray_standby(self) -> None:
        if (
            self.hidden_in_tray
            and not self.closing
            and not self.exiting
            and not self.busy
            and self.bg_job is None
        ):
            self._preload_workers(force=True)

    def _preload_workers(self, *, force: bool = False) -> None:
        self.worker.load(self.model_selection(), force=force)
        speech = self.dictation_speech_selection()
        if speech or self.speech_worker.running:
            self.speech_worker.load(speech, force=force)
        else:
            self.speech_worker.selection = []

    def dictation_speech_selection(self) -> list[dict[str, str]]:
        dictation = self.dictation_window
        if dictation is None or not (
            dictation.isVisible() or dictation.busy or dictation.background_enabled
        ):
            return []
        live = dictation.live_take
        chunks = live.chunks if live is not None else None
        model = chunks.model if chunks is not None else str(dictation.model.currentData() or "")
        if not self.model_installed(model):
            return []
        return [
            {
                "kind": "speech",
                "model": model,
                "device": chunks.device if chunks is not None else choice(dictation.device),
                "model_root": str(chunks.model_root if chunks is not None else self.model_root),
                "data_dir": str(dictation.store.data_dir),
            }
        ]

    def model_selection(self) -> list[dict[str, str]]:
        """The models the lecture and cleanup process should keep loaded now."""
        selection: list[dict[str, str]] = []

        def add(kind: str, model: object, device: str, data_dir: Path) -> None:
            item = {
                "kind": kind,
                "model": str(model or ""),
                "device": device,
                "model_root": str(self.model_root),
                "data_dir": str(data_dir),
            }
            if self.model_installed(item["model"]) and item not in selection:
                selection.append(item)

        if not self.hidden_in_tray:
            add("speech", self.model.currentData(), choice(self.device), self.store.data_dir)
        # The AI model is large; load it only when cleanup or AI formatting will use it.
        if (
            self.ai_enabled
            and not self.hidden_in_tray
            and (
                choice(self.cleanup_style) != "off"
                or self.format_style.currentData() in ("mixed", "structured")
            )
        ):
            add(
                "cleanup",
                self.cleanup_model.currentData(),
                choice(self.cleanup_device),
                self.store.data_dir,
            )
        dictation = self.dictation_window
        if dictation is not None and (
            dictation.isVisible() or dictation.busy or dictation.background_enabled
        ):
            needs_cleanup = dictation.state in (
                "recording",
                "converting",
                "processing",
            ) and dictation.take_level not in ("", "off")
            if self.ai_enabled and (
                needs_cleanup or dictation.isVisible() and dictation.uses_cleanup()
            ):
                add(
                    "cleanup",
                    dictation.cleanup_model.currentData(),
                    choice(dictation.cleanup_device),
                    dictation.store.data_dir,
                )
        return selection

    def _model_status(self, message: str) -> None:
        self._check_model_failure(message)
        # A finished job's result stays on screen; a late background load message
        # (often about the same problem) must not replace it.
        if not self.processing and not self.job_reported:
            # "Loaded whisper-base… on CPU" is detail; failures keep their full text.
            self.status.setText("Ready." if message.startswith("Loaded ") else message)

    def adopt_default_speech(self) -> None:
        """During automatic setup, once: use the default speech model for lectures and dictation.

        Later choices are the user's; setup finishing (or being stopped) ends this.
        """
        if not self.default_speech_pending or not self.model_installed(DEFAULT_SPEECH_MODEL):
            return
        self.default_speech_pending = False
        select(self.model, DEFAULT_SPEECH_MODEL)
        dictation = self.dictation_window
        try:
            if dictation is not None:
                select(dictation.model, DEFAULT_SPEECH_MODEL)
                dictation._save_settings()
            else:
                set_saved_model(self.store.data_dir / "dictation", DEFAULT_SPEECH_MODEL)
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save settings: {error}")

    def finish_model_setup(self) -> None:
        self.model_setup_done = True
        self.default_speech_pending = False
        try:
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save settings: {error}")

    def _get_dictation(self) -> DictationWindow:
        if self.dictation_window is None:
            self.dictation_window = DictationWindow(self)
            self.dictation_window.changed.connect(self._dictation_changed)
            self.library_pages.addWidget(self.dictation_window.takes)
            self.dictation_window.takes.sidebar.setVisible(not self.library_collapsed)
            self.set_text_size(self.text_size)
        return self.dictation_window

    def _switch_library(self, index: int) -> None:
        for widget in (
            self.redo_button,
            self.mode_status,
            *self.mode_buttons.values(),
        ):
            widget.setVisible(index == 0)
        if index == 1:
            d = self._get_dictation()
            self.player.player.pause()
            self.library_pages.setCurrentWidget(d.takes)
            d.takes.show()
            d.takes.show_record(d.results.currentRow())
        else:
            if self.dictation_window:
                self.dictation_window.takes.dock()
                self.dictation_window.takes.player.load(None)
            self.library_pages.setCurrentWidget(self.split)
        self._sync_view_controls()

    def open_dictations(self) -> None:
        if self.dictation_window:
            self.dictation_window.hide()
        self.library_tabs.setCurrentIndex(1)
        self._bring_to_front()

    def save_shortcut_preference(self, enabled: bool) -> None:
        self.shortcut_preference = "on" if enabled else "off"
        try:
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save shortcut preference: {error}")

    def open_dictation(self) -> None:
        dictation = self._get_dictation()
        dictation.show()
        dictation.raise_()
        dictation.activateWindow()

    def open_word_settings(self, parent: QWidget | None = None) -> None:
        parent = parent or self
        try:
            settings = WordSettings.load(self.store.data_dir)
        except (OSError, ValueError) as error:
            QMessageBox.warning(parent, "Words and snippets", f"Could not open settings: {error}")
            return
        WordSettingsDialog(self.store.data_dir, settings, parent).exec()

    def _dictation_changed(self) -> None:
        d = self.dictation_window
        if d:
            active = d.shortcut is not None and d.shortcut.enabled
            self.shortcut_label.setText(
                "Shortcuts paused"
                if d.suspended
                else f"Dictate · {d.hotkey_text_value()}"
                if active
                else "Shortcuts off"
            )
        self._buttons()
        QTimer.singleShot(0, self._next_import)
        if self.dictation_window is not None and self.dictation_window.background_enabled:
            self.preload_models()
        QTimer.singleShot(0, self._run_background_next)  # Resume after dictation.
        if self.closing and not self.busy:
            QTimer.singleShot(0, self.close)

    def open_desktop(self, start_in_tray: bool = False) -> None:
        if self.tray_preference == "on":
            self.set_tray_dictation(True)
        if self.shortcut_preference == "on" and self.dictation_tray is None:
            self._get_dictation().enable.setChecked(True)
        if start_in_tray and self.dictation_tray is not None:
            self._hide_to_tray()
        else:
            self.show()

    def set_tray_dictation(self, enabled: bool) -> None:
        if enabled and not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_action.setChecked(False)
            return
        self.tray_preference = "on" if enabled else "off"
        self.tray_action.setChecked(enabled)
        if enabled and self.dictation_tray is None:
            dictation = self._get_dictation()
            self.dictation_tray = DictationTray(self, dictation)
            if self.shortcut_preference != "off":
                dictation.enable.setChecked(True)
        elif not enabled and self.dictation_tray is not None:
            self._stop_dictation_tray()
            if self.hidden_in_tray:
                self._bring_to_front()
        try:
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save the tray setting: {error}")
        self.preload_models()

    def set_windows_startup(self, enabled: bool) -> None:
        try:
            self._save_settings()
            set_startup(enabled, self.store.data_dir)
        except (OSError, ValueError) as error:
            self.startup_action.setChecked(startup_enabled())
            self.status.setText(f"Could not change Start with Windows: {error}")
            return
        self.startup_action.setChecked(enabled)

    def _stop_dictation_tray(self) -> None:
        tray, self.dictation_tray = self.dictation_tray, None
        if tray is not None:
            tray.close()

    def _hide_to_tray(self) -> None:
        self.hidden_in_tray = True
        self.player.player.stop()
        if self.dictation_window is not None:
            self.dictation_window.hide()
            self.dictation_window.takes.dock()
            self.dictation_window.takes.player.load(None)
        if self.popout_window is not None:
            self._remember_popout_geometry()
            self.popout_window.hide()
        self.hide()
        if self.dictation_tray is not None:
            self.dictation_tray.refresh()
        self.preload_models()

    def _tray_close_requested(self) -> bool:
        """Return whether the X request was handled without quitting."""
        if not QSystemTrayIcon.isSystemTrayAvailable() or self.tray_preference == "off":
            return False
        if self.dictation_tray is None:
            prompt = QMessageBox(self)
            prompt.setWindowTitle("Close Audio Transcriber")
            prompt.setText("Keep dictation running in the Windows tray when the window closes?")
            keep = prompt.addButton("Keep running in tray", QMessageBox.ButtonRole.AcceptRole)
            quit_app = prompt.addButton(
                "Quit Audio Transcriber", QMessageBox.ButtonRole.DestructiveRole
            )
            prompt.addButton(QMessageBox.StandardButton.Cancel)
            prompt.setDefaultButton(keep)
            prompt.exec()
            if prompt.clickedButton() is quit_app:
                self.set_tray_dictation(False)
                return False
            if prompt.clickedButton() is not keep:
                return True
            self.set_tray_dictation(True)
        if self._saved_or_resolved():
            self._hide_to_tray()
        elif self.popped_out and self.popout_window is not None:
            self.show_popout_window()
        return True

    def _folder_labels(self) -> None:
        self.models_action.setToolTip(
            f"Use models stored in another folder. Now: {self.model_root}"
        )
        decoder = self.ffmpeg or "not found"
        self.ffmpeg_action.setToolTip(
            f"The program that reads audio files. Not normally changed. Now: {decoder}"
        )

    def _choice_menu(self, parent: QMenu, title: str, combo: QComboBox) -> QMenu:
        """A Settings submenu for a dropdown kept off the window; the dropdown stays in charge."""
        menu = parent.addMenu(title)
        menu.setToolTipsVisible(True)
        group = QActionGroup(menu)
        for row in range(combo.count()):
            value = combo.itemData(row)
            if not value:
                continue  # The "Choose a speech model" placeholder is not a choice.
            action = menu.addAction(combo.itemText(row))
            action.setCheckable(True)
            action.setData(value)
            action.setToolTip(str(combo.itemData(row, Qt.ItemDataRole.ToolTipRole) or ""))

            def choose(_: bool = False, value: str = value) -> None:
                select(combo, value)
                # Off can already be displayed while setup temporarily disables AI.
                if combo is self.format_style:
                    self.preferred_format = value
                elif combo is self.cleanup_style:
                    self.preferred_cleanup = value

            action.triggered.connect(choose)
            group.addAction(action)

        def show_current(*_: object) -> None:
            menu.menuAction().setToolTip(combo.toolTip())  # It can change, as for devices.
            label = combo.currentText().removesuffix(" (recommended)")
            menu.setTitle(f"{title}: {label}" if combo.currentData() else title)
            items = cast(QStandardItemModel, combo.model())
            for action in group.actions():
                action.setChecked(action.data() == combo.currentData())
                item = items.item(combo.findData(action.data()))
                action.setEnabled(combo.isEnabled() and item is not None and item.isEnabled())

        combo.currentIndexChanged.connect(show_current)
        menu.aboutToShow.connect(show_current)  # Some choices change without a signal.
        show_current()
        return menu

    def restore_recommended(self) -> None:
        cleanup, layout = PROCESSING_DEFAULTS["lecture"]
        for combo, value in (
            (self.device, "CPU"),
            (self.cleanup_model, DEFAULT_MODEL),
            (self.cleanup_device, "AUTO"),
            (self.cleanup_mode, "lecture"),
            (self.cleanup_style, cleanup),
            (self.format_style, layout),
            (self.link_browser, DEFAULT_LINK_BROWSER),
        ):
            select(combo, value)
        if self.model_installed(DEFAULT_SPEECH_MODEL):
            select(self.model, DEFAULT_SPEECH_MODEL)
        for kind, on in PREPARE.items():
            self.background_actions[kind].setChecked(on)  # Saves and replans if changed.
        self._buttons()  # Turns AI choices back off if the AI model is not downloaded.
        self.status.setText("Recommended settings restored.")

    # -- library ---------------------------------------------------------------------

    def _filter_library(self, text: str = "") -> None:
        needle = text.casefold().strip()
        for row in range(self.library.count()):
            item = self.library.item(row)
            item.setHidden(bool(needle) and needle not in item.text().casefold())

    def _lecture_busy(self, session_id: str) -> bool:
        return self._job_active and self.active_id == session_id

    def _library_menu(self, position: QPoint) -> None:
        item = self.library.itemAt(position)
        if item is None:
            return
        self.library.setCurrentItem(item)
        if self.library.currentItem() != item:
            return  # An unsaved draft kept the previous lecture selected.
        session_id = str(item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self)
        rename = menu.addAction("Rename…", self.rename_lecture)
        rename.setEnabled(not self._lecture_busy(session_id))
        menu.addAction("Show recording in folder", self.show_recording)
        export = menu.addMenu("Export")
        for value, action in self.export_actions.items():
            entry = export.addAction(action.text())
            entry.setEnabled(action.isEnabled())
            entry.triggered.connect(lambda _=False, v=value: self.export_as(v))
        menu.addSeparator()
        delete = menu.addAction("Delete…", self.delete_lecture)
        delete.setEnabled(not self._lecture_busy(session_id))
        menu.exec(self.library.viewport().mapToGlobal(position))

    def delete_lecture(self) -> None:
        """Move the selected lecture to the Trash, after asking."""
        session = self.sessions.get(self.selected_id() or "")
        if session is None:
            return
        name = display_title(session.title)
        if self._lecture_busy(session.id):
            self.status.setText(f"Pause or wait for {name} to finish before deleting it.")
            return
        answer = QMessageBox.question(
            self,
            "Delete lecture",
            f"Move “{name}” to the Trash?\n\n"
            f"You can restore it from File → Trash for {TRASH_DAYS} days.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self._saved_or_resolved():
            return
        self.background = [job for job in self.background if job[0] != session.id]
        self._update_background_label()
        if self.bg_job is not None and self.bg_job[0] == session.id:
            # A background step is writing into this lecture; delete once it stops.
            self.pending_trash = session.id
            self.pause_background()
            self.status.setText(f"Deleting {name} once the current background step stops…")
            return
        self._trash_now(session.id)

    def _trash_now(self, session_id: str) -> None:
        self.pending_trash = ""
        session = self.sessions.get(session_id)
        name = display_title(session.title) if session else "the lecture"
        starting = self._job_active and self.active_id is None  # A new import, not known yet.
        if self._lecture_busy(session_id) or (starting and session_id not in self.before_ids):
            self.status.setText(f"Pause or wait for {name} to finish before deleting it.")
            return
        if self.selected_id() == session_id:
            self.player.load(None)  # The player keeps the audio file open.
        self._claim_from_history(session_id)  # A history pass holds the same job lock.
        try:
            trash_lecture(self.store, session_id)
        except (OSError, TrashError) as error:
            self.status.setText(f"Could not delete {name}: {error}")
            self.show_selected()
            return
        self.sessions.pop(session_id, None)
        self.paused_jobs.pop(session_id, None)
        if self.active_id == session_id:
            self.active_id = None
        if self.shown_id == session_id:
            self.shown_id = ""
            self.rendered = None
            self.rendered_key = None
        self.refresh()
        self.status.setText(
            f"Moved {name} to the Trash. Restore it from File → Trash within {TRASH_DAYS} days."
        )

    def show_trash(self) -> None:
        TrashDialog(self.store, self._trash_changed, self).exec()

    def _trash_changed(self, message: str) -> None:
        self.refresh()
        self.status.setText(message)

    def rename_lecture(self) -> None:
        session = self.sessions.get(self.selected_id() or "")
        if session is None or self._lecture_busy(session.id):
            return
        name, accepted = QInputDialog.getText(
            self, "Rename lecture", "Name:", text=display_title(session.title)
        )
        name = name.strip()
        if not accepted or not name or name == display_title(session.title):
            return
        try:
            fresh = self.store.load_session(session.id)
            fresh.title = name
            self.store.save_session(fresh)
        except (OSError, ValueError, KeyError) as error:
            self.status.setText(f"Could not rename the lecture: {error}")
            return
        self.refresh()
        self.status.setText(f"Renamed to {name}.")

    def queue_imports(self, files: list[Path]) -> None:
        """Import files one after another; each starts when the previous one finishes."""
        if not files:
            return
        if not self.model.currentData():
            dialog = self.setup_dialog
            if dialog and any(dialog.downloading(model) for model in SPEECH_MODELS):
                self.import_queue.extend(files)
                self.status.setText(
                    f"{len(self.import_queue)} file(s) waiting for the speech model."
                )
            else:
                self.status.setText(
                    "No speech model is ready. Choose or download one, then select the files again."
                )
            return
        self.import_queue += files
        if self.processing and self.import_queue:
            self.status.setText(
                f"{len(self.import_queue)} file(s) will import after the current job."
            )
        self._next_import()

    def _next_import(self) -> None:
        if self.processing or self.closing or self.exiting:
            return
        for session_id in self.pending_setup_ai.copy():
            if not self.cleanup_available:
                break
            if session_id in self.paused_jobs:
                # Saving the specific job may still be failing. Keep its durable queue entry.
                continue
            if not self._save_edits():
                return
            session = self.sessions.get(session_id)
            if (
                session
                and session.status == "ready"
                and not self._cancelled_marker(session_id).exists()
            ):
                if self.preferred_cleanup != "off":
                    self._run_cleanup(session_id)
                    return
                if self.preferred_format in ("mixed", "structured"):
                    layer = "edited" if session.edited_transcript else session.speech_layer
                    self._run_formatting(session_id, layer)
                    return
            if session:
                try:
                    (self.store.session_dir(session_id) / "pending-setup-ai.json").unlink(
                        missing_ok=True
                    )
                except OSError as error:
                    self.status.setText(f"Could not clear a saved setup request: {error}")
                    return
            self.pending_setup_ai.remove(session_id)
        if not self.import_queue:
            return
        if not self.model.currentData():
            return
        source = self.import_queue.pop(0)
        self.start_import(source)
        if not self._job_active:
            self._stop_import_queue()
            return
        if self.import_queue and self._job_active:
            self.status.setText(
                f"{self.status.text()} {len(self.import_queue)} more waiting to import."
            )

    def _stop_import_queue(self) -> None:
        if self.import_queue:
            count = len(self.import_queue)
            self.import_queue.clear()
            self.status.setText(
                f"{self.status.text()} {count} queued file(s) did not start. "
                "Select them again to retry."
            )

    def _dropped_files(self, data: QMimeData) -> list[Path]:
        return [
            Path(url.toLocalFile())
            for url in data.urls()
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.casefold() in MEDIA_SUFFIXES
        ]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dropped_files(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        files = self._dropped_files(event.mimeData())
        if files:
            event.acceptProposedAction()
            self.queue_imports(files)

    def _notify_finished(self) -> None:
        """Tell the user a job finished when the window is minimized or in the background."""
        if self.hidden_in_tray and self.dictation_tray is not None:
            tray_icon = self.dictation_tray.icon
            tray_icon.showMessage(
                "Audio Transcriber", self.status.text() or "Finished.", tray_icon.icon(), 8000
            )
            return
        if not self.isVisible() or (self.isActiveWindow() and not self.isMinimized()):
            return
        QApplication.alert(self)  # Flashes the taskbar button.
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self.tray is None:
            icon = self.windowIcon()
            if icon.isNull():
                icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume)
            self.tray = QSystemTrayIcon(icon, self)
            self.tray.messageClicked.connect(self._bring_to_front)
        self.tray.show()
        self.tray.showMessage(
            "Audio Transcriber", self.status.text() or "Finished.", self.tray.icon(), 8000
        )
        QTimer.singleShot(20_000, self.tray.hide)

    def _bring_to_front(self) -> None:
        self.hidden_in_tray = False
        self.showNormal()
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            self.dictation_window.takes.show_record(self.dictation_window.results.currentRow())
        self.raise_()
        self.activateWindow()
        if self.popped_out and self.popout_window is not None:
            self.show_popout_window()
        self.preload_models()

    # -- transcript box -------------------------------------------------------------

    def _toggle_active_audio(self) -> None:
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            player = self.dictation_window.takes.player
            if player.play_button.isEnabled():
                player.toggle()
        else:
            self.player.toggle()

    def _focus_search(self) -> None:
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            self.dictation_window.takes.focus_find()
            return
        self._focus_lecture_search()

    def _focus_lecture_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def add_zoom_buttons(
        self, tools: WrappingControls
    ) -> tuple[QPushButton, QPushButton, QPushButton]:
        smaller = QPushButton("−")
        smaller.setObjectName("zoomOut")
        smaller.setAccessibleName("Zoom out")
        smaller.setToolTip("Smaller text (Ctrl+- or Ctrl+scroll down)")
        smaller.setStyleSheet("padding: 7px 9px;")
        smaller.clicked.connect(lambda: self.set_text_size(self.text_size - 1))
        tools.addWidget(smaller)
        reset = QPushButton("100%")
        reset.setObjectName("zoomReset")
        reset.setAccessibleName("Reset zoom")
        reset.setStyleSheet("padding: 7px 9px;")
        reset.clicked.connect(lambda: self.set_text_size(DEFAULT_TEXT_SIZE))
        tools.addWidget(reset)
        larger = QPushButton("+")
        larger.setObjectName("zoomIn")
        larger.setAccessibleName("Zoom in")
        larger.setToolTip("Larger text (Ctrl++ or Ctrl+scroll up)")
        larger.setStyleSheet("padding: 7px 9px;")
        larger.clicked.connect(lambda: self.set_text_size(self.text_size + 1))
        tools.addWidget(larger)
        return smaller, reset, larger

    def set_text_size(self, size: int) -> None:
        self.text_size = max(10, min(32, size))
        self.transcript.setStyleSheet(f"QTextEdit {{ font-size: {self.text_size}px; }}")
        if self.read_view is not None:
            self.read_view.setZoomFactor(self.text_size / DEFAULT_TEXT_SIZE)
        percent = round(self.text_size * 100 / DEFAULT_TEXT_SIZE)
        self.zoom_reset_button.setText(f"{percent}%")
        self.zoom_reset_button.setToolTip(
            f"Reset text size to default (Ctrl+0). Now: {self.text_size} px ({percent}%)."
        )
        self.zoom_out_button.setEnabled(self.text_size > 10)
        self.zoom_in_button.setEnabled(self.text_size < 32)
        self.zoom_out_action.setEnabled(self.text_size > 10)
        self.zoom_in_action.setEnabled(self.text_size < 32)
        if self.dictation_window:
            d = self.dictation_window
            d.text.setStyleSheet(self.transcript.styleSheet())
            smaller, reset, larger = d.takes.zoom_buttons
            reset.setText(self.zoom_reset_button.text())
            reset.setToolTip(self.zoom_reset_button.toolTip())
            smaller.setEnabled(self.text_size > 10)
            larger.setEnabled(self.text_size < 32)

    def _splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self.split.sizes()
        if len(sizes) == 2 and sizes[0] == 0 and not self.library_collapsed:
            self.set_library_collapsed(True)
        elif not self.library_collapsed and len(sizes) == 2 and sizes[0] > 0:
            self.expanded_library_split = self.split.saveState()

    def toggle_library(self) -> None:
        self.set_library_collapsed(not self.library_collapsed)

    def set_library_collapsed(self, collapsed: bool) -> None:
        if self.dictation_window:
            self.dictation_window.takes.sidebar.setVisible(not collapsed)
        if collapsed == self.library_collapsed:
            return
        if collapsed:
            sizes = self.split.sizes()
            if len(sizes) == 2 and sizes[0] > 0:
                self.expanded_library_split = self.split.saveState()
            self.library_collapsed = True
            self.library_panel.hide()
            self.library_toggle_button.setText("Show library")
            self.library_toggle_button.setToolTip("Show the library sidebar (Ctrl+B).")
            with QSignalBlocker(self.library_action):
                self.library_action.setChecked(False)
            return
        self.library_collapsed = False
        self.library_panel.show()
        if not self.expanded_library_split.isEmpty():
            self.split.restoreState(self.expanded_library_split)
        ensure_usable_splitter(self.split, min_left=260, min_right=240)
        self.library_toggle_button.setText("Hide library")
        self.library_toggle_button.setToolTip(
            "Collapse the library to give the text more width (Ctrl+B)."
        )
        with QSignalBlocker(self.library_action):
            self.library_action.setChecked(True)

    def _remember_popout_geometry(self, encoded: str = "") -> None:
        if encoded:
            self.popout_geometry = encoded
        elif self.popout_window is not None and (
            self.popout_window.isVisible() or not self.popout_geometry
        ):
            self.popout_geometry = encode_geometry(self.popout_window)

    def _active_view_parent(self) -> QWidget:
        if self.popped_out and self.popout_window is not None and self.popout_window.isVisible():
            return self.popout_window
        return self

    def toggle_popout(self) -> None:
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            self.dictation_window.takes.toggle_popout()
            return
        if self.popped_out:
            self.dock_text_view()
        else:
            self.pop_out_text_view()

    def pop_out_text_view(self) -> None:
        """Move the live transcript editor and its controls into an independent window."""
        if self.popped_out:
            self.show_popout_window()
            return
        if self.popout_window is None:
            self.popout_window = PopoutTextWindow(
                on_dock=self.dock_text_view,
                on_geometry_changed=self._remember_popout_geometry,
                on_search=self._focus_lecture_search,
                on_find_next=self._find_lecture_text,
                on_toggle_play=self.player.toggle,
                on_zoom=lambda step: self.set_text_size(self.text_size + step),
                on_reset_zoom=lambda: self.set_text_size(DEFAULT_TEXT_SIZE),
                is_closing_app=lambda: self._closing_popout,
            )
        anchor = self.frameGeometry() if self.isVisible() else None
        restore_usable_geometry(
            self.popout_window,
            self.popout_geometry,
            default_size=(820, 720),
            min_size=(480, 340),
            anchor_rect=anchor,
        )
        self.popped_out = True
        self.viewer_host.setCurrentWidget(self.popout_placeholder)
        self.popout_window.attach_view(self.viewer_pane)
        self._sync_view_controls()
        if self.popout_window.windowState() & Qt.WindowState.WindowMaximized:
            self.popout_window.showMaximized()
        else:
            self.popout_window.show()
            self.popout_window.ensure_on_screen()
        self.popout_window.raise_()
        self.popout_window.activateWindow()
        self.transcript.setFocus()

    def dock_text_view(self) -> None:
        """Return the live transcript editor and its controls to the main window."""
        if not self.popped_out:
            return
        self._remember_popout_geometry()
        self.popped_out = False
        if self.popout_window is not None:
            self.popout_window.detach_view(self.viewer_pane)
            self.popout_window.hide()
        if self.viewer_host.indexOf(self.viewer_pane) < 0:
            self.viewer_host.insertWidget(0, self.viewer_pane)
        self.viewer_host.setCurrentWidget(self.viewer_pane)
        self.viewer_pane.show()
        self._sync_view_controls()
        if not self.hidden_in_tray and not self.exiting:
            if self.isMinimized():
                self.showNormal()
            self.raise_()
            self.activateWindow()

    def show_popout_window(self) -> None:
        if not self.popped_out or self.popout_window is None:
            return
        if self.popout_window.isMinimized():
            self.popout_window.showNormal()
        elif self.popout_window.windowState() & Qt.WindowState.WindowMaximized:
            self.popout_window.showMaximized()
        else:
            self.popout_window.show()
        self.popout_window.ensure_on_screen()
        self.popout_window.raise_()
        self.popout_window.activateWindow()

    def _sync_view_controls(self) -> None:
        session = self.sessions.get(self.selected_id() or "")
        ready = session is not None and session.status == "ready"
        tab_name = VERSION_TABS.get(self._layer(), "")
        if self.popped_out:
            self.popout_button.setText("Dock back")
            self.popout_button.setAccessibleName("Dock text view back")
            self.popout_button.setToolTip("Move the text view back into the main window.")
            self.popout_button.setEnabled(True)
            self.popout_action.setText("Dock text view")
            self.popout_action.setEnabled(True)
            if session is not None:
                title = display_title(session.title)
                detail = f"{title} — {tab_name}" if ready and tab_name else title
                window_title = f"{detail} · Audio Transcriber"
                placeholder_text = f"“{detail}” is open in a separate window."
            else:
                window_title = "Text view · Audio Transcriber"
                placeholder_text = "Text view is open in a separate window."
            if self.popout_window is not None:
                self.popout_window.setWindowTitle(window_title)
            self.popout_status_label.setText(placeholder_text)
        else:
            self.popout_button.setText("Pop out")
            self.popout_button.setAccessibleName("Pop out text view")
            target = f" ({tab_name})" if ready and tab_name else ""
            tip = f"Open the active text tab{target} in a separate resizable window."
            self.popout_button.setToolTip(tip)
            self.popout_button.setEnabled(ready)
            self.popout_action.setText("Pop out text view")
            self.popout_action.setToolTip(tip)
            self.popout_action.setEnabled(ready)
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            self.popout_action.setEnabled(True)
            self.popout_action.setText(self.dictation_window.takes.pop.text())
            self.popout_action.setToolTip("Move the dictation view between windows.")

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange) and hasattr(
            self, "read_view"
        ):
            self._reading_theme_changed()
        if event.type() == QEvent.Type.WindowStateChange and not (
            self.windowState() & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowMinimized)
        ):
            screen = screen_for_rect(self.geometry(), self.screen())
            if screen is not None:
                clamped = clamp_rect_to_screen(
                    self.geometry(), screen.availableGeometry(), (560, 420)
                )
                if clamped != self.geometry():
                    self.setGeometry(clamped)

    def copy_all(self) -> None:
        """Copy the version shown; documents get the formatting, plain editors the text.
        Qt's own copy builds the clipboard data (a Python-made QMimeData handed to the
        clipboard crashed the app at exit)."""
        layer = self.rendered[1] if self.rendered else ""
        if layer in USER_COPIES:
            # Without the play links, which would be dead links in a document.
            box = self.copy_box
            box.clear()
            box.setCurrentCharFormat(QTextCharFormat())
            if layer == "AI":
                box.setPlainText(strip_play_links(self.transcript.linked_text()))
            else:
                markdown = self._current_markdown()
                style_markdown(box.document(), strip_play_links(markdown), self.palette())
            box.selectAll()
            box.copy()
            self.status.setText("Copied. Paste it into your notes or a document.")
            return
        cursor = self.transcript.textCursor()
        scroll = self.transcript.verticalScrollBar().value()
        self.rendering = True  # Selecting everything must not move the audio.
        try:
            self.transcript.selectAll()
            self.transcript.copy()
            self.transcript.setTextCursor(cursor)
        finally:
            self.rendering = False
        self.transcript.verticalScrollBar().setValue(scroll)
        self.status.setText("Copied. Paste it into your notes or a document.")

    def export_as(self, fmt: str) -> None:
        select(self.export_format, fmt)
        self.choose_export()

    def _cursor_moved(self) -> None:
        """Clicking (or moving to) a line in Original or Edited moves the audio there."""
        if self.rendering or not self.segment_starts:
            return
        index = self.transcript.textCursor().blockNumber() // 2
        if index != self.cursor_segment and 0 <= index < len(self.segment_starts):
            self.cursor_segment = index
            self.player.seek(self.segment_starts[index])

    def _highlight_playing(self, position: int) -> None:
        """Shade the line the audio is on."""
        index = bisect_right(self.segment_starts, position / 1000) - 1
        if not self.segment_starts:
            index = -1
        if index == self.playing_segment:
            return
        self.playing_segment = index
        if index < 0:
            self.transcript.setExtraSelections([])
            return
        shade = QTextCharFormat()
        colour = self.palette().color(QPalette.ColorRole.Highlight)
        colour.setAlpha(70)
        shade.setBackground(colour)
        shade.setProperty(QTextFormat.Property.FullWidthSelection, True)
        line = QTextEdit.ExtraSelection()
        line.cursor = QTextCursor(self.transcript.document().findBlockByNumber(2 * index))
        line.format = shade
        self.transcript.setExtraSelections([line])

    def _transcript_menu(self, position: QPoint) -> None:
        menu = self.transcript.createStandardContextMenu(position)
        session = self.sessions.get(self.selected_id() or "")
        if self.segment_starts and self._editable(session, self._layer()):
            index = self.transcript.cursorForPosition(position).blockNumber() // 2
            try:
                segments = self.store.load_transcript(
                    session.id if session else "", self._layer().lower()
                ).segments
                unclear = segments[index].uncertain
            except OSError, ValueError, KeyError, IndexError:
                unclear = None
            if unclear is not None:
                menu.addSeparator()
                toggle = menu.addAction("Mark line as clear" if unclear else "Mark line as unclear")
                toggle.triggered.connect(lambda: self.toggle_unclear(index))
        menu.exec(self.transcript.viewport().mapToGlobal(position))

    def toggle_unclear(self, index: int) -> None:
        """Flip a line's "[unclear]" marker; saved as an Edited version like typing."""
        if not self._saved_or_resolved():
            return
        session_id = self.selected_id()
        if session_id is None:
            return
        layer = self._layer()
        try:
            segment = self.store.load_transcript(session_id, layer.lower()).segments[index]
            expected = current_revision(self.store, session_id)
            base = load_revision(self.store, session_id).base_layer if expected else layer.lower()
            save_segment_edit(
                self.store,
                session_id,
                index,
                segment.text,
                not segment.uncertain,
                base_layer=base,
                expected_revision=expected,
            )
        except (OSError, ValueError, KeyError, IndexError) as error:
            self.status.setText(f"Could not change that line: {error}")
            return
        self.sessions[session_id] = self.store.load_session(session_id)
        self._show_layer("Edited")
        self.rendered_key = None
        self.show_selected()
        self.saved_label.setText("Saved")

    def show_guide(self, page: Path) -> None:
        """The bundled Getting started page, in an app window rather than a browser."""
        if self.guide_dialog is None:
            self.guide_dialog = QDialog(self)
            self.guide_dialog.setWindowTitle("Getting started")
            self.guide_dialog.resize(760, 680)
            layout = QVBoxLayout(self.guide_dialog)
            viewer = QTextBrowser()
            viewer.setOpenExternalLinks(True)  # The user-guide link opens on the web.
            viewer.setSource(QUrl.fromLocalFile(str(page)))
            layout.addWidget(viewer)
            close = QPushButton("Close")
            close.clicked.connect(self.guide_dialog.close)
            layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.guide_dialog.show()
        self.guide_dialog.raise_()

    def open_library_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.data_dir)))

    def open_log_folder(self) -> None:
        """The local crash and error log (see desktop_log); nothing is sent anywhere."""
        folder = log_folder(self.store.data_dir)
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def show_recording(self) -> None:
        session_id = self.selected_id()
        if session_id is None:
            return
        try:
            recording = self.store.source_copy(session_id)
        except (OSError, ValueError, KeyError) as error:
            self.status.setText(f"Could not find this lecture's recording: {error}")
            return
        if sys.platform == "win32":
            QProcess.startDetached("explorer.exe", ["/select,", str(recording)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(recording.parent)))

    def _save_settings(self) -> None:
        locations = {}
        if self.model_root != self.default_model_root:
            locations["model_root"] = str(self.model_root)
        if self.chosen_ffmpeg:
            locations["ffmpeg"] = self.chosen_ffmpeg
        if self.model_setup_done:
            locations["model_setup"] = MODEL_SETUP_VERSION
        if not self.default_speech_pending:
            locations["speech_default"] = DEFAULT_SPEECH_MODEL
        split_bytes = (
            self.expanded_library_split
            if self.library_collapsed and not self.expanded_library_split.isEmpty()
            else self.split.saveState()
        )
        extra_view = {"popout_geometry": self.popout_geometry} if self.popout_geometry else {}
        atomic_json(
            self.settings_path,
            {
                **locations,
                **extra_view,
                "ai_features": "on" if self.ai_enabled else "off",
                "tray_dictation": self.tray_preference,
                "global_shortcuts": self.shortcut_preference,
                "cleanup_model": str(self.cleanup_model.currentData()),
                "cleanup_mode": str(self.cleanup_mode.currentData()),
                "cleanup_style": self.preferred_cleanup,
                "cleanup_device": choice(self.cleanup_device),
                "format_style": self.preferred_format,
                "pending_setup_ai": " ".join(self.pending_setup_ai),
                "link_browser": choice(self.link_browser),
                "keep_video": "on" if self.keep_video_action.isChecked() else "off",
                "history_days": str(self.history_days or "never"),
                "model": self.model.currentData(),
                "device": choice(self.device),
                "text_size": str(self.text_size),
                "library_collapsed": "on" if self.library_collapsed else "off",
                **{
                    f"background_{kind}": "on" if on else "off"
                    for kind, on in self.background_prepare.items()
                },
                "window_geometry": encode_geometry(self),
                "library_split": bytes(split_bytes.toHex().data()).decode(),
                "last_lecture": self.selected_id() or "",
                "last_version": self._layer(),
            },
        )

    def choose_models(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Folder containing approved models", str(self.model_root)
        )
        if folder:
            self.model_root = Path(folder).resolve()
            self._folder_labels()
            self.enable_ai_defaults()
            self._buttons()
            self.preload_models()

    def choose_ffmpeg(self) -> None:
        file, _ = QFileDialog.getOpenFileName(
            self, "Choose FFmpeg executable", self.ffmpeg, "Executable (*.exe);;All files (*)"
        )
        if file:
            self.chosen_ffmpeg = self.ffmpeg = file
            self._folder_labels()

    def choose_import(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Import audio",
            "",
            "Media (*.wav *.mp3 *.m4a *.mp4);;All files (*)",
        )
        self.queue_imports([Path(file) for file in files])

    def show_storage(self) -> None:
        StorageDialog(
            self.store,
            self.model_root,
            self.clear_ai_cache,
            self,
            ffmpeg=self.ffmpeg,
            in_use=self._lectures_in_use,
            release_recordings=self._release_recordings,
            history_days=self.history_days,
            set_history_days=self.set_history_days,
            history_skip=self._history_skip,
            browser_in_use=lambda: (
                "Finish or cancel the link import before clearing the browser cache."
                if self.link_dialog is not None
                else ""
            ),
        ).exec()

    def _lectures_in_use(self) -> set[str]:
        """Lectures a job of this window is working on now."""
        busy = {self.active_id} if self._job_active and self.active_id else set()
        if self.bg_job is not None:
            busy.add(self.bg_job[0])
        return busy

    def _release_recordings(self, releasing: bool) -> None:
        """Close the open recording while recordings change; afterwards open it again."""
        session_id = self.selected_id()
        if releasing or session_id is None:
            self.player.load(None)
            return
        try:
            self.player.load(self.store.source_copy(session_id))
        except OSError, ValueError, KeyError:
            self.player.load(None)

    def clear_ai_cache(self) -> None:
        if self.busy or self.bg_job is not None:
            raise OSError("Pause or finish the current work before clearing the AI cache.")
        self.preload_timer.stop()
        self.worker.stop()
        for cache in ai_cache_locations(self.store):
            if cache.resolve() != cache:
                raise OSError(f"Cache location redirects to another folder: {cache}")
            remove_cache_tree(cache)

    def reset_browser_sign_in(self) -> None:
        if self.link_dialog is not None:
            self.status.setText(
                "Finish or cancel the link import before resetting browser sign-in."
            )
            return
        browser = self._selected_link_browser()
        profile = self.store.data_dir / browser.profile_folder
        if not profile.exists():
            self.status.setText(f"There is no saved sign-in for {browser.name}.")
            return
        if (
            QMessageBox.question(
                self,
                "Reset browser sign-in",
                f"Clear the saved sign-ins and site data from the app’s {browser.name} profile?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            remove_cache_tree(profile)
        except OSError as error:
            QMessageBox.warning(self, "Could not reset browser sign-in", str(error))
            return
        self.status.setText(f"Sign-in cleared for {browser.name}.")

    def _selected_link_browser(self) -> LinkBrowser:
        return LINK_BROWSERS[choice(self.link_browser)]

    def choose_pending_link_download(self) -> None:
        try:
            pending = pending_link_downloads(self.store.data_dir)
        except OSError as error:
            self.status.setText(f"Could not read the pending downloads: {error}")
            return
        active = (
            self.job_arguments[1]
            if self._job_active and self.job_arguments[:1] == ["transcribe"]
            else ""
        )
        pending = [
            path for path in pending if path not in self.import_queue and str(path) != active
        ]
        if not pending:
            self.status.setText("There are no pending link downloads to import.")
            return
        labels = [f"{index}. {path.stem}" for index, path in enumerate(pending, 1)]
        selected, accepted = QInputDialog.getItem(
            self, "Pending link downloads", "Choose a saved recording to import:", labels, 0, False
        )
        if accepted:
            self.queue_imports([pending[labels.index(selected)]])

    def import_from_link(self) -> None:
        if self.link_dialog is not None:
            self.link_dialog.raise_()  # One sign-in window at a time shares the profile.
            self.link_dialog.activateWindow()
            return
        text = ask_for_link(self)
        if text is None:
            return
        try:
            link = validate_link(text)
        except LinkError as error:
            QMessageBox.warning(self, "Import from link", str(error))
            return
        if not self.ffmpeg:
            self.status.setText("Importing from a link needs FFmpeg. Choose it in Settings.")
            return
        self.link_dialog = LinkImportDialog(
            self, link, self.ffmpeg, self.store.data_dir, self._selected_link_browser
        )
        self.link_dialog.imported.connect(lambda path: self.queue_imports([path]))
        self.link_dialog.finished.connect(self._link_import_finished)
        self.link_dialog.show()

    def _link_import_finished(self, _result: int) -> None:
        dialog, self.link_dialog = self.link_dialog, None
        if dialog is not None:
            dialog.deleteLater()
        if self.closing:
            QTimer.singleShot(0, self.close)

    def start_import(self, source: Path) -> None:
        if self.processing:
            return
        model_id = self.model.currentData()
        if not model_id:
            self.status.setText(
                "No speech model is ready. Download one from Manage models, "
                "or pick one under Settings → Speech model."
            )
            return
        if is_link_download(source, self.store.data_dir):
            try:
                check_import_space(source, self.store.data_dir)
            except LinkError as error:
                self.status.setText(f"{error} The recording is in File → Pending link downloads.")
                return
        self.active_id = None
        arguments = [
            "transcribe",
            str(source.expanduser().resolve()),
            "--model",
            model_id,
            "--cleanup-mode",
            choice(self.cleanup_mode),
        ]
        if not self.keep_video_action.isChecked():
            arguments.append("--audio-only")
        self._start(arguments)

    def selected_id(self) -> str | None:
        item = self.library.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def status_label(self, session: Session) -> str:
        running = self._job_active and self.active_id == session.id
        if session.status in BUSY_STATUSES:
            if not running:
                return "Stopped"
            percent = getattr(self, "job_percent", None)
            stage = self.speech_stage
            return f"{stage}…" if percent is None else f"{stage}… {percent}%"
        if session.status == "ready" and running and self.job_kind != "transcription":
            return f"Ready · {self.ai_stage or 'AI step'}…"
        if self._cancelled_marker(session.id).exists():
            return "Ready · Processing cancelled" if session.status == "ready" else "Cancelled"
        if session.status == "ready" and session.id in self.paused_jobs:
            job = self.paused_jobs[session.id]
            return "Ready · Step failed" if job.failure else "Ready · AI step paused"
        if session.id in self.pending_setup_ai:
            return "Ready · Waiting for the AI model"
        return {"ready": "Ready", "interrupted": "Paused", "failed": "Stopped by an error"}.get(
            session.status, session.status.capitalize()
        )

    def resumable(self, session: Session | None) -> bool:
        """A lecture whose transcription or AI step stopped partway and can continue
        (not while another job, such as the command line, is processing it)."""
        if session is None or self.processing:
            return False
        job = self.paused_jobs.get(session.id)
        return (session.status in RESUMABLE_STATUSES and not self._busy_elsewhere(session)) or (
            job is not None and self._job_allowed(job.arguments)
        )

    def _busy_elsewhere(self, session: Session) -> str:
        """Why another job holds this lecture (the command line, say), or ""."""
        if session.status not in RESUMABLE_STATUSES:
            return ""
        try:
            directory = self.store.session_dir(session.id)
        except OSError, ValueError:
            return ""  # Gone from the library; nothing runs there.
        return lecture_job_holder(directory) or ""

    def _job_allowed(self, arguments: list[str]) -> bool:
        if arguments[0] not in AI_STAGES:
            return True
        if arguments[0] == "format" and "--style" in arguments:
            if arguments[arguments.index("--style") + 1] == "prose":
                return True
        model = arguments[arguments.index("--model") + 1]
        return self.ai_ready(model)

    def resume_selected(self) -> None:
        session_id = self.selected_id()
        session = self.sessions.get(session_id or "")
        if self.failed_import and not self.resumable(session):
            if not self.processing and self._saved_or_resolved():
                arguments = self.failed_import.copy()
                model = self.model.currentData()
                if model:
                    arguments[3] = str(model)
                self.active_id = None
                self._start(arguments)
            return
        if session is None or not self.resumable(session) or not self._saved_or_resolved():
            return
        if session.status == "ready":
            # A paused AI step starts that step again; earlier versions are kept.
            job = self.paused_jobs[session.id]
            self.active_id = session.id
            self._start(
                job.arguments,
                followups=job.followups,
                keep_layer=job.keep_layer,
                ai_device=job.device,
            )
            return
        diag = session.diagnostics
        model_id = diag.get("model_id") or self.model.currentData()
        if not model_id:
            self.status.setText("Select an installed speech model before resuming this lecture.")
            return
        arguments = ["resume", session.id, "--model", str(model_id)]
        for key in ("chunk_seconds", "overlap_seconds", "chunk_strategy"):
            if diag.get(key) is not None:
                arguments.extend(["--" + key.replace("_", "-"), str(diag[key])])
        self.active_id = session.id
        self._start(arguments)

    def start_cleanup(self, style: str = "") -> None:
        """Rerun cleanup on the selected lecture at `style` (default: the import setting)."""
        session_id = self.selected_id()
        if self.processing or not session_id or not self.cleanup_action.isEnabled():
            return
        if self._saved_or_resolved():
            self._run_cleanup(session_id, style)

    def _applied_mode(self, session_id: str) -> str:
        mode = current_info(self.store, session_id, "ai").get("mode")
        return mode if isinstance(mode, str) and mode in RECORDING_MODES else ""

    def _import_mode(self, session_id: str) -> str:
        mode = self.sessions[session_id].diagnostics.get("cleanup_mode")
        return mode if isinstance(mode, str) and mode in RECORDING_MODES else "lecture"

    def _run_cleanup(
        self,
        session_id: str,
        style: str = "",
        *,
        keep_layer: str = "",
        mode: str = "",
        paused: bool = False,
    ) -> None:
        if not style or style == "off":
            style = choice(self.cleanup_style)
        if style == "off":
            style = PROCESSING_DEFAULTS["lecture"][0]
        self.active_id = session_id
        edit = current_revision(self.store, session_id)
        arguments = [
            "cleanup",
            session_id,
            "--model",
            choice(self.cleanup_model),
            "--mode",
            mode or self._applied_mode(session_id) or self._import_mode(session_id),
            "--style",
            style,
            "--formatting",
            str(
                current_info(self.store, session_id, "formatted").get("style")
                or self.format_style.currentData()
            ),
            # Imported recordings get a summary in either mode.
            "--summary",
            "on",
            *(["--edited-revision", edit] if edit else []),
        ]
        if paused:
            self._remember_paused_ai_job(
                PausedAIJob(arguments, [], keep_layer, choice(self.cleanup_device))
            )
        else:
            self._start(arguments, keep_layer=keep_layer)

    def start_formatting(self, style: str = "") -> None:
        """Re-lay out the version shown in `style` (default: the import setting)."""
        session_id = self.selected_id()
        if self.processing or not session_id or not self.format_action.isEnabled():
            return
        if style and not self.format_choices[style].isEnabled():
            return
        if self._saved_or_resolved():
            source, revision = self._generation_source(session_id)
            self._run_formatting(session_id, source, style, revision)

    def _generation_source(self, session_id: str) -> tuple[str, str | None]:
        layer = self._layer().lower()
        if layer == "edited":
            return layer, current_revision(self.store, session_id)
        if layer in ("raw", "balanced"):
            return layer, None
        info = current_info(self.store, session_id, "ai")
        edit = current_revision(self.store, session_id)
        if layer != "ai" and edit and info.get("source_revision_id") != edit:
            return "edited", edit
        if info:
            return "ai", info.get("revision_id")
        return ("edited", edit) if edit else (self.sessions[session_id].speech_layer, None)

    def _run_formatting(
        self,
        session_id: str,
        source: str,
        style: str = "",
        revision: str | None = None,
        *,
        paused: bool = False,
    ) -> None:
        if not style or style == "off":
            style = str(self.format_style.currentData())
        if style == "off":
            style = "prose"
        self.active_id = session_id
        arguments = [
            "format",
            session_id,
            "--source",
            source,
            *(["--source-revision", revision] if revision else []),
            "--style",
            style,
            "--model",
            choice(self.cleanup_model),
        ]
        if paused:
            self._remember_paused_ai_job(
                PausedAIJob(arguments, [], "", choice(self.cleanup_device))
            )
        else:
            self._start(arguments)

    def _ready_session(self) -> str | None:
        session = self.sessions.get(self.selected_id() or "")
        if session is None or session.status != "ready" or self.processing:
            return None
        return session.id

    def _mark_choices(self) -> None:
        """Check the level and style on screen."""
        session_id = self.selected_id() or ""
        level = current_info(self.store, session_id, "ai").get("style") if session_id else None
        style = (
            current_info(self.store, session_id, "formatted").get("style") if session_id else None
        )
        for value, action in self.cleanup_choices.items():
            action.setChecked(value == level)
        for value, action in self.format_choices.items():
            action.setChecked(value == style)
        for redo in self.redo_actions:
            redo.setEnabled(bool(level) and self.cleanup_action.isEnabled())

    def _use_saved_style(
        self, session_id: str, ai_revision: str | None, style: str, source: str = "ai"
    ) -> list[str]:
        """Make the saved notes and summary in `style` (made from that cleanup) current;
        returns the layers still missing ("formatted", "summary")."""
        missing = []
        for layer in ("formatted", "summary"):
            if layer == "formatted" and style == "off":
                continue
            saved = find_derived(
                saved_results(self.store, session_id, layer),
                ai_revision,
                "structured" if style == "off" else style,
                source,
                model=choice(self.cleanup_model),
            )
            if saved is None and layer == "summary":
                # The same takeaways in another layout need no new model pass.
                saved = reuse_summary_layout(
                    self.store,
                    session_id,
                    ai_revision,
                    "structured" if style == "off" else style,
                    source,
                    model=choice(self.cleanup_model),
                )
            if saved is None:
                missing.append(layer)
            elif not saved.is_current:
                use_saved(self.store, session_id, layer, saved.revision_id)
        if "summary" in missing and not self.cleanup_available:
            missing.remove("summary")  # Summaries need the AI model.
        return missing

    def _make_missing(
        self,
        session_id: str,
        missing: list[str],
        style: str,
        source: str = "ai",
        revision: str | None = None,
    ) -> None:
        """Make the notes and then the summary that are not saved yet, keeping the tab."""
        model = str(self.cleanup_model.currentData())
        jobs = []
        source_args = ["--source", source]
        if revision:
            source_args += ["--source-revision", revision]
        if "formatted" in missing:
            jobs.append(["format", session_id, *source_args, "--style", style, "--model", model])
        if "summary" in missing:
            jobs.append(
                [
                    "summarize",
                    session_id,
                    *source_args,
                    "--style",
                    "structured" if style == "off" else style,
                    "--model",
                    model,
                ]
            )
        if not jobs:
            return
        self.active_id = session_id
        self._start(jobs[0], followups=jobs[1:], keep_layer=self._layer())

    def pick_cleanup(self, level: str) -> None:
        """Show `level`: the saved result if there is one, otherwise run it."""
        session_id = self._ready_session()
        if session_id is None or not self.cleanup_action.isEnabled():
            return
        if not self._saved_or_resolved():
            self._mark_choices()
            return
        current = current_info(self.store, session_id, "ai")
        edit = current_revision(self.store, session_id)
        mode = self._applied_mode(session_id) or self._import_mode(session_id)
        try:
            saved = find_cleanup(
                saved_results(self.store, session_id, "ai"),
                level,
                mode,
                edit,
                source="edited" if edit else self.sessions[session_id].speech_layer,
                model=choice(self.cleanup_model),
            )
            if saved is None:
                self.start_cleanup(level)
                return
            if saved.is_current and current.get("style") == level:
                self._show_layer("AI")
                return
            use_saved(self.store, session_id, "ai", saved.revision_id)
            # Bring the notes and summary made from that cleanup with it, when saved.
            style = self._notes_style(session_id)
            missing = self._use_saved_style(session_id, saved.revision_id, style)
        except (CleanupError, OSError, ValueError) as error:
            self.status.setText(f"Could not show that cleanup: {error}")
            return
        self.show_selected()
        self.status.setText(f"Showing the saved {level.capitalize()} cleanup.")
        self._make_missing(session_id, missing, style, revision=saved.revision_id)

    def redo_all(self) -> None:
        """Make the shown cleanup, notes, and summary again in one job; afterwards the
        background remakes the other levels and styles (older results count as missing)."""
        session_id = self._ready_session()
        if session_id is None or not self.cleanup_action.isEnabled():
            return
        if not self._saved_or_resolved():
            return
        self.redo_since[session_id] = datetime.now(UTC)
        self.background = [job for job in self.background if job[0] != session_id]
        self._update_background_label()
        self.start_cleanup(str(current_info(self.store, session_id, "ai").get("style") or ""))

    def _notes_style(self, session_id: str) -> str:
        style = str(
            current_info(self.store, session_id, "formatted").get("style")
            or self.format_style.currentData()
        )
        return style if style in FORMAT_NAMES else "mixed"

    def pick_format(self, style: str) -> None:
        """Show Notes and Summary in `style`: saved ones from this cleanup, otherwise make
        the missing ones (notes first, then the summary)."""
        session_id = self._ready_session()
        if session_id is None or not self.format_choices[style].isEnabled():
            return
        if not self._saved_or_resolved():
            self._mark_choices()
            return
        source, revision = self._generation_source(session_id)
        try:
            missing = self._use_saved_style(session_id, revision, style, source)
        except (CleanupError, OSError, ValueError) as error:
            self.status.setText(f"Could not show that style: {error}")
            return
        if self._layer() not in ("Formatted", "Summary"):
            self._show_layer("Formatted")
        self.show_selected()
        if missing:
            self._make_missing(session_id, missing, style, source, revision)
        else:
            self.status.setText(f"Showing the saved {FORMAT_NAMES[style]} notes and summary.")

    def set_recording_type(self, mode: str) -> None:
        """Remember the selected processing mode without altering any recording."""
        if mode not in RECORDING_MODES:
            return
        changed = mode != choice(self.cleanup_mode)
        select(self.cleanup_mode, mode)
        self._sync_mode_buttons()
        if changed:
            try:
                self._save_settings()
            except OSError as error:
                self.status.setText(f"Could not save settings: {error}")

    def redo_selected(self) -> None:
        """Apply the selected mode, reusing compatible saved stages when possible."""
        session_id = self._ready_session()
        if session_id is None or not self.cleanup_available or not self._saved_or_resolved():
            return
        mode = choice(self.cleanup_mode)
        current = current_info(self.store, session_id, "ai")
        self.background = [job for job in self.background if job[0] != session_id]
        if self.bg_job and self.bg_job[0] == session_id:
            self.bg_superseded = True
            self.pause_background()
        self._update_background_label()
        level = str(current.get("style") or choice(self.cleanup_style))
        if level == "off":
            level = PROCESSING_DEFAULTS["lecture"][0]
        style = str(
            current_info(self.store, session_id, "formatted").get("style")
            or choice(self.format_style)
        )
        try:
            edit = current_revision(self.store, session_id)
            saved = find_cleanup(
                saved_results(self.store, session_id, "ai"),
                level,
                mode,
                edit,
                source="edited" if edit else self.sessions[session_id].speech_layer,
                model=choice(self.cleanup_model),
            )
            if saved is None:
                self._run_cleanup(session_id, level, keep_layer=self._layer(), mode=mode)
                return
            if not saved.is_current:
                use_saved(self.store, session_id, "ai", saved.revision_id)
            missing = self._use_saved_style(session_id, saved.revision_id, style)
        except (CleanupError, OSError, ValueError) as error:
            self.status.setText(f"Could not apply {RECORDING_MODES[mode]} processing: {error}")
            return
        self.show_selected()
        if missing:
            self._make_missing(session_id, missing, style, revision=saved.revision_id)
            return
        try:
            self._clear_pending_ai(session_id)
            self._cancelled_marker(session_id).unlink(missing_ok=True)
        except OSError as error:
            self.status.setText(f"Could not clear the earlier processing request: {error}")
            return
        self.refresh()
        self.status.setText(f"Showing saved {RECORDING_MODES[mode]} results.")
        self.schedule_background(session_id)

    def _sync_mode_buttons(self, *_: object) -> None:
        for value, button in self.mode_buttons.items():
            button.setChecked(value == choice(self.cleanup_mode))
        if hasattr(self, "mode_status"):
            self._show_processing_mode()

    def _show_processing_mode(self) -> None:
        selected_mode = RECORDING_MODES[choice(self.cleanup_mode)]
        session = self.sessions.get(self.selected_id() or "")
        text = f"New imports: {selected_mode}."
        if session:
            applied = RECORDING_MODES.get(self._applied_mode(session.id), "None yet")
            text += f" Applied cleanup: {applied}."
            if applied != selected_mode and self.redo_button.isEnabled():
                text += f" Use Redo to apply {selected_mode}."
        self.mode_status.setText(text)
        self.redo_button.setToolTip(
            f"Apply {selected_mode} processing to the selected recording. "
            "Reuse valid saved results."
            if self.cleanup_available
            else "Enable AI features and install the text model to use Redo."
        )

    @property
    def background_setting(self) -> bool:
        """Whether Settings asks for anything to be prepared in the background."""
        return any(self.background_prepare.values())

    def _wanted(self, arguments: list[str]) -> bool:
        """Whether a planned background step is still among the chosen kinds."""
        if arguments[0] == "summarize":  # Each cleanup's one summary.
            return self.background_setting
        kind = {"format": "notes", "cleanup": "levels"}
        return self.background_prepare.get(kind.get(arguments[0], ""), False)

    def schedule_background(self, session_id: str | None) -> None:
        """Queue the versions chosen under Settings that this lecture does not have yet."""
        if not session_id or self.closing or not self.cleanup_available:
            return
        if not self.background_enabled or not self.background_setting:
            return
        if session_id in self.paused_jobs or self._cancelled_marker(session_id).exists():
            return
        if self._job_active and self.active_id == session_id:
            return
        try:
            plan = background_plan(
                self.store,
                session_id,
                str(self.cleanup_model.currentData()),
                PROCESSING_DEFAULTS["lecture"][1],
                self.redo_since.get(session_id),
                notes=self.background_prepare["notes"],
                levels=self.background_prepare["levels"],
            )
        except OSError, ValueError, KeyError, TypeError:
            return  # Background versions are a convenience; never block the window.
        for arguments in plan:
            job = (session_id, arguments)
            if job not in self.background and job != self.bg_job:
                self.background.append(job)
        self._update_background_label()
        QTimer.singleShot(0, self._run_background_next)

    def pause_background(self) -> None:
        """Let something the user started run first; the paused step runs again later."""
        if self.bg_stop is not None:
            try:
                self.bg_stop.touch()
            except OSError:
                pass

    def _run_background_next(self) -> None:
        if (
            self.closing
            or self.exiting
            or self._job_active
            or self.processing
            or self.bg_job is not None
            or not self.background
            or not self.background_setting
        ):
            return
        session_id, arguments = self.background.pop(0)
        if (
            session_id not in self.sessions
            or session_id in self.paused_jobs
            or self._cancelled_marker(session_id).exists()
        ):
            self._update_background_label()
            QTimer.singleShot(0, self._run_background_next)
            return
        try:
            if reuse_summary_job(
                self.store,
                arguments,
                str(self.cleanup_model.currentData()),
                self.redo_since.get(session_id),
            ):
                self._update_background_label()
                QTimer.singleShot(0, self._run_background_next)
                return
        except CleanupError, OSError, ValueError, KeyError, TypeError:
            pass  # Fall back to asking the model.
        try:
            jobs = self.store.data_dir / "jobs"
            jobs.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        self._claim_from_history(session_id)
        self.bg_job = (session_id, arguments)
        self.bg_superseded = False
        self.bg_stop = jobs / f"{uuid.uuid4().hex}.stop"
        self.bg_output = ""
        self.bg_on_cpu = False
        self._update_background_label()
        self.worker.run(self._command(arguments, self.bg_stop), self._bg_read, self._bg_done)

    def _bg_read(self, text: str = "") -> None:
        self.bg_output = (self.bg_output + text)[-8192:]
        if not self.bg_on_cpu and any(
            line.startswith("cleanup_fallback: ") for line in text.splitlines()
        ):
            self.bg_on_cpu = True
            self._update_background_label()

    def _bg_done(self, code: int, crashed: bool) -> None:
        if code:
            self._check_model_failure(self.bg_output)
        job, stop = self.bg_job, self.bg_stop
        self.bg_job = self.bg_stop = None
        paused = stop is not None and stop.exists()
        if stop is not None:
            try:
                stop.unlink(missing_ok=True)
            except OSError:
                pass
        if job is not None:
            session_id, arguments = job
            if code == 0:
                if arguments[0] == "cleanup":
                    self.schedule_background(session_id)  # Note styles for the new level.
            elif paused and not crashed and self.bg_superseded:
                self.schedule_background(session_id)
            elif paused and not crashed:
                if (
                    session_id != self.pending_trash
                    and self._wanted(arguments)
                    and self.cleanup_available
                    and not self._cancelled_marker(session_id).exists()
                    and not (self._job_active and self.active_id == session_id)
                ):
                    self.background.insert(0, job)  # Something else ran first; try again.
            else:
                # Usually the AI model cannot run; stop rather than fail every step.
                self.background = [j for j in self.background if j[0] != session_id]
                lines = [line for line in self.bg_output.splitlines() if line.strip()]
                self.background_label.setToolTip(
                    "Preparing other versions stopped: "
                    + (lines[-1] if lines else self.worker.error_text)
                )
        self._update_background_label()
        if self.pending_trash:
            QTimer.singleShot(0, lambda sid=self.pending_trash: self._trash_now(sid))
        if self.pending_uninstall:
            QTimer.singleShot(0, self._remove_ai_model)
        QTimer.singleShot(0, self._run_background_next)
        if self.hidden_in_tray:
            QTimer.singleShot(0, self._restore_tray_standby)

    def _update_background_label(self) -> None:
        left = len(self.background) + (self.bg_job is not None)
        on_cpu = " · on the CPU, slower" if self.bg_on_cpu and self.bg_job is not None else ""
        self.background_label.setText(
            "" if not left else f"Preparing other versions… {left} left{on_cpu}"
        )
        self.background_label.setVisible(bool(left))
        self._update_cancel_button()

    def set_background(self, kind: str, enabled: bool) -> None:
        """One Settings choice for what to prepare in the background."""
        self.background_prepare[kind] = enabled
        try:
            self._save_settings()
        except OSError as error:
            self.status.setText(f"Could not save settings: {error}")
        # Plan again from the new choices; a running step no longer wanted stops after
        # its current block.
        self.background.clear()
        if self.bg_job is not None and not self._wanted(self.bg_job[1]):
            self.pause_background()
        self.schedule_background(self.selected_id())
        self._update_background_label()

    def start_summary(self, style: str = "") -> None:
        session_id = self.selected_id()
        if self.processing or not session_id or not self.summary_action.isEnabled():
            return
        if not self._saved_or_resolved():
            return
        self.active_id = session_id
        source, revision = self._generation_source(session_id)
        self._start(
            [
                "summarize",
                session_id,
                "--source",
                source,
                *(["--source-revision", revision] if revision else []),
                "--style",
                style or self._notes_style(session_id),
                "--model",
                str(self.cleanup_model.currentData()),
            ]
        )

    def _save_pending_job(self, job: PausedAIJob) -> None:
        """Commit the restart record before retiring either form of the setup queue."""
        session_id = job.arguments[1]
        folder = self.store.session_dir(session_id)
        atomic_json(folder / "pending-ai.json", asdict(job))
        (folder / "pending-setup-ai.json").unlink(missing_ok=True)
        if session_id in self.pending_setup_ai:
            self.pending_setup_ai.remove(session_id)
            self._save_settings()

    def _start(
        self,
        arguments: list[str],
        *,
        followups: list[list[str]] | None = None,
        keep_layer: str = "",
        ai_device: str | None = None,
    ) -> None:
        if self.exiting:
            return
        if not self._job_allowed(arguments):
            self.status.setText("Enable AI features and install the model for this step.")
            return
        job = None
        if arguments[0] in AI_STAGES:
            job = PausedAIJob(
                arguments, followups or [], keep_layer, ai_device or choice(self.cleanup_device)
            )
        try:
            self._save_settings()
            jobs = self.store.data_dir / "jobs"
            jobs.mkdir(parents=True, exist_ok=True)
            self.stop_file = jobs / f"{uuid.uuid4().hex}.stop"
            if job is not None:
                self._save_pending_job(job)
            if self.active_id:
                self._cancelled_marker(self.active_id).unlink(missing_ok=True)
        except OSError as error:
            if job is not None:
                job.failure = f"Could not start processing: {error}"
                self._remember_paused_ai_job(job)
                return
            self.status.setText(f"Could not start processing: {error}")
            return
        self.job_kind = arguments[0] if arguments[0] in AI_STAGES else "transcription"
        self.before_ids = set(self.sessions)
        self.job_arguments = arguments
        self.failed_import = None
        if self.speech_failure and self.speech_failure[0] == self.active_id:
            self.speech_failure = None
        self.cancel_requested = False
        self.paused_jobs.pop(self.active_id or "", None)  # A new run replaces a paused one.
        self.followups = followups or []
        self.keep_layer = keep_layer
        self.job_device = ai_device or choice(self.cleanup_device)
        self.output = ""
        self.cleanup_written = False
        self.ai_step = self.job_kind if self.job_kind in AI_STAGES else ""
        self.ai_completed_step = ""
        self.job_cleaned_revision = ""
        self.ai_stage = AI_STAGES.get(self.job_kind, "")
        self.speech_stage = SPEECH_STAGES["prepare"]
        self.job_on_cpu = False
        self.pause_background()  # What the user started runs before background versions.
        command = self._command(arguments, self.stop_file, ai_device=self.job_device)
        self.status.setText(
            (
                "Preparing the summary…"
                if self.job_kind == "summarize"
                else "Preparing transcript layout…"
                if self.job_kind == "format"
                else "Preparing local AI cleanup…"
            )
            + " Earlier versions stay available."
            if self.job_kind in ("cleanup", "summarize", "format")
            else f"{self.speech_stage}…"
        )
        self.progress.setFormat(self.ai_stage or self.speech_stage)
        self.progress.setRange(0, 0)
        self._claim_from_history(self.active_id)
        self._job_active = True
        self.polled = None
        self.timer.start()
        self._buttons()
        self.worker.run(command, self._read_output, self._job_done)

    def _command(
        self, arguments: list[str], stop_file: Path, *, ai_device: str | None = None
    ) -> list[str]:
        ai_job = arguments[0] in AI_STAGES
        command = [
            "--data-dir",
            str(self.store.data_dir),
            "--model-root",
            str(self.model_root),
            *arguments,
            "--device",
            (ai_device or choice(self.cleanup_device)) if ai_job else choice(self.device),
            "--stop-file",
            str(stop_file),
        ]
        if not ai_job:
            command += ["--cleanup", "off", "--formatting", "off"]
            if (
                self.ai_enabled
                and (
                    self.cleanup_available
                    or (self.ai_model_downloading and not self.model_setup_done)
                )
                and (
                    self.preferred_cleanup != "off"
                    or self.preferred_format in ("mixed", "structured")
                )
            ):
                command.append("--desktop-followup")
            if self.ffmpeg:
                command += ["--ffmpeg", self.ffmpeg]
        return command

    def pause(self) -> None:
        if self._job_active and self.stop_file and not self.cancel_requested:
            try:
                self.stop_file.touch()
                self.status.setText(
                    "Pausing after the current part finishes…"
                    if self.job_kind == "transcription"
                    else "Pausing after the current block of text finishes…"
                )
                self._buttons()
            except OSError as error:
                self.status.setText(f"Could not request pause: {error}")

    def _cancelled_marker(self, session_id: str) -> Path:
        return safe_child(self.store.lectures, session_id) / "processing-cancelled.json"

    def _clear_pending_ai(self, session_id: str) -> None:
        (self.store.session_dir(session_id) / "pending-ai.json").unlink(missing_ok=True)
        self.paused_jobs.pop(session_id, None)

    def _discard_pending_processing(self, session_id: str) -> None:
        # Keep the cancellation across restart and prevent background work requeuing it.
        atomic_json(self._cancelled_marker(session_id), {"cancelled": True})
        self._clear_pending_ai(session_id)
        self.background = [job for job in self.background if job[0] != session_id]
        if self.bg_job and self.bg_job[0] == session_id:
            self.pause_background()
        if session_id in self.pending_setup_ai:
            self.pending_setup_ai.remove(session_id)
            self._save_ai_setting()
        self._update_background_label()

    def cancel_processing(self) -> None:
        if self._job_active and self.stop_file:
            try:
                self.stop_file.touch()
            except OSError as error:
                self.status.setText(f"Could not request cancellation: {error}")
                return
            self.cancel_requested = True
            self.status.setText("Cancelling after the current part finishes…")
            # The stop marker works between blocks; keep the cancellation if the app
            # closes before the worker replies.
            if self.active_id:
                try:
                    self._discard_pending_processing(self.active_id)
                except OSError as error:
                    self.status.setText(f"Cancelling. Could not save that request yet: {error}")
            self._buttons()
            return
        session_id = self.selected_id()
        if not session_id or not self._can_discard_processing(session_id):
            return
        try:
            self._discard_pending_processing(session_id)
        except OSError as error:
            self.status.setText(f"Could not clear processing: {error}")
            return
        self.refresh()
        self.status.setText("Processing cancelled. Completed versions are kept.")

    def _can_discard_processing(self, session_id: str) -> bool:
        return not self._cancelled_marker(session_id).exists() and (
            session_id in self.paused_jobs
            or session_id in self.pending_setup_ai
            or bool(self.bg_job and self.bg_job[0] == session_id)
            or any(job[0] == session_id for job in self.background)
        )

    def _update_cancel_button(self) -> None:
        target_id = self.active_id if self._job_active else self.selected_id()
        can_cancel = (
            self.stop_file is not None
            if self._job_active
            else bool(target_id and self._can_discard_processing(target_id))
        )
        self.cancel_button.setVisible(can_cancel)
        self.cancel_button.setEnabled(can_cancel and not self.cancel_requested)
        session = self.sessions.get(target_id or "")
        target = f"“{display_title(session.title)}”" if session else "this import"
        self.cancel_button.setToolTip(
            f"Stop processing {target} after the current part. Keep completed work."
        )

    def _read_output(self, text: str) -> None:
        self.output = (self.output + text)[-8192:]
        if self.job_kind not in AI_STAGES:
            for line in text.splitlines():
                key, _, value = line.partition(": ")
                if key != "work_stage" or value not in SPEECH_STAGES:
                    continue
                self.speech_stage = SPEECH_STAGES[value]
                self.progress.setRange(0, 0)
                self.progress.setFormat(self.speech_stage)
                if self.stop_file is None or not self.stop_file.exists():
                    self.status.setText(f"{self.speech_stage}…")
            return
        pausing = self.stop_file is not None and self.stop_file.exists()
        for line in text.splitlines():
            if line.startswith("AI cleanup ready: "):
                self.cleanup_written = True
            key, _, value = line.partition(": ")
            if key == "cleanup_fallback" and not self.job_on_cpu:
                self.job_on_cpu = True
                if not pausing:
                    stage = self.ai_stage or "Preparing local AI"
                    self.status.setText(f"{stage}…{CPU_FALLBACK_NOTE}")
            if key == "work_stage" and value in AI_STAGES:
                changed = self.ai_step != value
                self.ai_step = value
                self.ai_stage = AI_STAGES[value]
                self.progress.setRange(0, 0)
                self.progress.setFormat(self.ai_stage)
                if not pausing:
                    note = CPU_FALLBACK_NOTE if self.job_on_cpu else ""
                    self.status.setText(f"{self.ai_stage}… Earlier versions stay available.{note}")
                if changed and not self.cancel_requested:
                    self._save_ai_progress()
            elif key in ("cleanup_blocks", "format_blocks", "summary_blocks"):
                try:
                    done, total = map(int, value.split("/"))
                except ValueError:
                    continue
                self.progress.setRange(0, max(1, total))
                self.progress.setValue(done)
                self.progress.setFormat(f"{self.ai_stage}: {done} / {total}")
            elif key == "saved_revision":
                layer, _, revision = value.partition(" ")
                expected_layer = {
                    "cleanup": "ai",
                    "format": "formatted",
                    "summarize": "summary",
                }.get(self.ai_step)
                if layer != expected_layer or not SAFE_ID.fullmatch(revision):
                    continue
                if layer == "ai":
                    self.job_cleaned_revision = revision
                self.ai_completed_step = self.ai_step
                if not self.cancel_requested:
                    self._save_ai_progress()

    def _save_ai_progress(self) -> None:
        if not self.active_id:
            return
        try:
            job = self._paused_ai_job()
            if job is None:
                self._clear_pending_ai(self.active_id)
            else:
                marker = self.store.session_dir(self.active_id) / "pending-ai.json"
                atomic_json(marker, asdict(job))
        except OSError as error:
            self.status.setText(f"Could not save restart progress: {error}")

    def _paused_ai_job(self) -> PausedAIJob | None:
        arguments, followups = self.job_arguments, self.followups
        step = self.ai_step
        if step and step == self.ai_completed_step:
            step = ""
            if self.job_kind == "cleanup":
                formatting = arguments[arguments.index("--formatting") + 1]
                if self.ai_completed_step == "cleanup" and formatting != "off":
                    step = "format"
                elif self.ai_completed_step != "summarize" and "--summary" in arguments:
                    if arguments[arguments.index("--summary") + 1] == "on":
                        step = "summarize"
            if not step:
                if not followups:
                    return None
                arguments, *followups = followups
                return PausedAIJob(arguments, followups, self.keep_layer, self.job_device)
        if self.job_kind == "cleanup" and step in ("format", "summarize"):
            session_id = arguments[1]
            model = arguments[arguments.index("--model") + 1]
            formatting = arguments[arguments.index("--formatting") + 1]
            summary_style = formatting if formatting != "off" else "structured"
            summary = [
                "summarize",
                session_id,
                "--source",
                "ai",
                "--model",
                model,
                "--style",
                summary_style,
            ]
            revision = self.job_cleaned_revision or current_info(self.store, session_id, "ai").get(
                "revision_id"
            )
            pinned_source = ["--source-revision", revision] if revision else []
            summary.extend(pinned_source)
            if step == "format":
                arguments = [
                    "format",
                    session_id,
                    "--source",
                    "ai",
                    "--model",
                    model,
                    "--style",
                    formatting,
                    *pinned_source,
                ]
                followups = [summary, *followups]
            else:
                arguments = summary
        return PausedAIJob(arguments, followups, self.keep_layer, self.job_device)

    def _job_done(self, code: int, crashed: bool) -> None:
        self._finished(
            code, QProcess.ExitStatus.CrashExit if crashed else QProcess.ExitStatus.NormalExit
        )

    def _finished(self, code: int, exit_status: QProcess.ExitStatus) -> None:
        self._job_active = False
        if code:
            self._check_model_failure(self.output)
        self.job_reported = True
        self.timer.stop()
        cleanup_error = ""
        was_paused = self.stop_file is not None and self.stop_file.exists()
        if self.stop_file:
            try:
                self.stop_file.unlink(missing_ok=True)
            except OSError as error:
                cleanup_error = f" Could not remove the completed job's pause marker: {error}"
        self.stop_file = None
        self.refresh()
        if self.job_arguments[:1] == ["transcribe"] and set(self.sessions) - self.before_ids:
            # The library holds its own copy now; drop a downloaded link's original.
            remove_link_download(Path(self.job_arguments[1]), self.store.data_dir)
        session = self.sessions.get(self.active_id or "")
        self.progress.setRange(0, 1)
        if self.cancel_requested:
            if self.active_id:
                try:
                    self._discard_pending_processing(self.active_id)
                    self.refresh()
                except OSError as error:
                    cleanup_error += f" Could not save the cancellation: {error}"
            self.status.setText("Processing cancelled. Completed work is kept.")
            self.cancel_requested = False
        elif (code == 0 and exit_status == QProcess.ExitStatus.NormalExit) or (
            self.job_kind == "transcription" and session and session.status == "ready"
        ):
            self.progress.setValue(1)
            self.progress.setFormat("Complete")
            if self.job_kind in ("cleanup", "summarize", "format"):
                if self.active_id and not self.followups:
                    try:
                        self._clear_pending_ai(self.active_id)
                    except OSError as error:
                        cleanup_error += f" Could not clear the saved processing step: {error}"
                self._show_ai_result()
                summary_status = (
                    "Summary review needed."
                    if "The summary has validation warnings" in self.output
                    else "Summary ready."
                )
                self.status.setText(
                    (
                        f"{summary_status} Check it against the Original tab."
                        if self.job_kind == "summarize"
                        else "Notes ready. Check them against the Original tab."
                        if self.job_kind == "format"
                        or "Formatted transcript ready: " in self.output
                        else "AI cleanup ready. Check it against the Original tab."
                    )
                    + (
                        f" {summary_status}"
                        if self.job_kind == "cleanup" and "Summary ready: " in self.output
                        else ""
                    )
                )
                if self.followups:
                    job, *remaining = self.followups
                    next_job = PausedAIJob(job, remaining, self.keep_layer, self.job_device)
                    if not (was_paused or self.closing):
                        self._start(
                            job,
                            followups=remaining,
                            keep_layer=self.keep_layer,
                            ai_device=self.job_device,
                        )
                        if self._job_active:
                            return
                        if self._job_allowed(job):
                            next_job.failure = self.status.text()
                    self._remember_paused_ai_job(next_job)
                elif self.active_id:
                    self.background = [job for job in self.background if job[0] != self.active_id]
                    self.schedule_background(self.active_id)
                    self._update_background_label()
            else:
                source = session.speech_layer if session else "raw"
                self._show_layer(source.capitalize())
                if self.active_id:
                    for row in range(self.library.count()):
                        if self.library.item(row).data(Qt.ItemDataRole.UserRole) == self.active_id:
                            self.library.setCurrentRow(row)
                            break
                waiting = (
                    not was_paused
                    and self.ai_enabled
                    and not self.cleanup_available
                    and self.ai_model_downloading
                    and not self.model_setup_done
                    and (
                        self.preferred_cleanup != "off"
                        or self.preferred_format in ("mixed", "structured")
                    )
                    and self.active_id is not None
                )
                if waiting and self.active_id and self.active_id not in self.pending_setup_ai:
                    self.pending_setup_ai.append(self.active_id)
                    try:
                        self._save_settings()
                        (self.store.session_dir(self.active_id) / "pending-setup-ai.json").unlink(
                            missing_ok=True
                        )
                    except OSError as error:
                        cleanup_error += f" Could not update the setup queue: {error}"
                    self.refresh()
                if self.active_id and choice(self.cleanup_style) != "off":
                    self._run_cleanup(self.active_id, paused=was_paused or self.closing)
                    if self._job_active:
                        return
                elif self.active_id and not waiting and choice(self.format_style) != "off":
                    self._run_formatting(self.active_id, source, paused=was_paused or self.closing)
                    if self._job_active:
                        return
                else:
                    self.status.setText(
                        "Transcript ready. Waiting for the AI model."
                        if waiting
                        else "Transcript ready."
                    )
        elif code == 130 and exit_status == QProcess.ExitStatus.NormalExit:
            if self.job_kind in AI_STAGES:
                if self.job_kind == "cleanup" and self.cleanup_written and self.active_id:
                    self._show_ai_result()
                pending = self._paused_ai_job()
                if pending is not None:
                    self._remember_paused_ai_job(pending)
                else:
                    self.status.setText("The processing step finished before it could pause.")
            else:
                self.status.setText(
                    "Transcription paused. Press Resume to continue where it stopped."
                )
        else:
            self.progress.setValue(0)
            lines = [line.strip() for line in self.output.splitlines() if line.strip()]
            error_line = next(
                (
                    line
                    for line in reversed(lines)
                    if line.startswith(("error: ", "AI cleanup is ready. The summary failed: "))
                ),
                "",
            )
            reason = (
                error_line.removeprefix("error: ").removeprefix(
                    "AI cleanup is ready. The summary failed: "
                )
                or self.worker.error_text
            )
            reason = reason or f"The worker exited with code {code}."
            if self.job_kind == "transcription":
                if not self.active_id and self.job_arguments[:1] == ["transcribe"]:
                    self.failed_import = self.job_arguments.copy()
                elif self.active_id:
                    self.speech_failure = self.active_id, reason
                self.status.setText(
                    f"Speech processing failed during {self.speech_stage.lower()}. {reason} "
                    "Resolve the error, then press Retry."
                )
                self._stop_import_queue()
            elif self.active_id:
                if self.cleanup_written:
                    self._show_ai_result()
                pending = self._paused_ai_job()
                if pending is not None:
                    pending.failure = reason
                    self._remember_paused_ai_job(pending)
                else:
                    self.status.setText(f"The worker stopped. {reason} Completed work is kept.")
        self.followups = []
        self.keep_layer = ""
        self._buttons()
        if cleanup_error:
            self.status.setText(self.status.text() + cleanup_error)
        if not self._job_active and not self.closing:
            self._notify_finished()
            QTimer.singleShot(0, self._next_import)
            QTimer.singleShot(0, self._run_background_next)
            if self.hidden_in_tray:
                QTimer.singleShot(0, self._restore_tray_standby)
        if self.closing:
            self.close()

    def _remember_paused_ai_job(self, job: PausedAIJob) -> None:
        self.paused_jobs[job.arguments[1]] = job
        self.refresh()  # Show the paused state in the library and enable Resume.
        title = AI_STEP_NAMES[job.arguments[0]]
        if job.failure:
            self.status.setText(
                f"{title} failed. {job.failure.rstrip('.')}. Resolve the error, then press Retry. "
                "Completed work is kept."
            )
        else:
            action = (
                "Press Resume to start that step again."
                if self._job_allowed(job.arguments)
                else "Enable AI features and install the model for this step to resume."
            )
            self.status.setText(f"{title} paused. {action} Earlier versions are kept.")
        try:
            self._save_pending_job(job)
        except OSError as error:
            self.status.setText(f"{self.status.text()} Could not save restart progress: {error}")

    def _show_ai_result(self) -> None:
        """Show the finished result when the user is still on that recording."""
        if self.selected_id() != self.active_id or not self._save_edits():
            return
        if self.keep_layer:
            # A style or level pick: stay on the tab the user was reading.
            session = self.sessions.get(self.active_id or "")
            if session is not None and self._existing_layers(session).get(self.keep_layer):
                self._show_layer(self.keep_layer)
                self.show_selected()
                return
        target_layer = "Summary" if self.job_kind == "summarize" else "AI"
        if self.job_kind == "format" or (
            self.job_kind == "cleanup"
            and self.active_id
            and (notes := current_info(self.store, self.active_id, "formatted"))
            and notes.get("source_revision_id")
            == current_info(self.store, self.active_id, "ai").get("revision_id")
        ):
            target_layer = "Formatted"
        self._show_layer(target_layer)
        self.show_selected()

    def _poll_job(self) -> None:
        """The timer during a job: refresh only when a lecture's record, the running
        transcription's progress, or the job's stage has changed since the last tick."""
        stamp: list[object] = [self.active_id, self.speech_stage, self.ai_stage]
        try:
            paths = [folder / "session.json" for folder in self.store.lectures.iterdir()]
        except OSError:
            paths = []
        if self.active_id:
            paths.append(self.store.lectures / self.active_id / CHECKPOINT_FILE)
        for path in paths:
            try:
                info = path.stat()
                stamp.append((path, info.st_mtime_ns, info.st_size))
            except OSError:
                stamp.append((path, None))
        if self.polled == tuple(stamp):
            return
        self.polled = tuple(stamp)
        self.refresh()

    def refresh(self) -> None:
        selected = self.selected_id()
        sessions: dict[str, Session] = {}
        errors = 0
        try:
            folders = list(self.store.lectures.iterdir()) if self.store.lectures.exists() else []
        except OSError as error:
            self.status.setText(f"Could not read the lecture library: {error}")
            self._buttons()
            return
        if folders:
            for folder in folders:
                if not folder.is_dir():
                    continue
                try:
                    session = self.store.load_session(folder.name)
                    if (
                        session.id != folder.name
                        or not isinstance(session.title, str)
                        or not isinstance(session.created_at, str)
                        or not isinstance(session.diagnostics, dict)
                    ):
                        raise ValueError("invalid session metadata")
                    sessions[session.id] = session
                except (
                    OSError,
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                ):
                    errors += 1
        if errors:
            self.polled = None  # Perhaps being replaced just now: look again next tick.
        self.sessions = sessions
        target = selected
        if self.active_id is None:
            created = set(sessions) - self.before_ids
            if len(created) == 1:
                self.active_id = next(iter(created))
                target = self.active_id
        if target is None and self.restore_lecture in sessions:
            target = self.restore_lecture  # The lecture open when the app last closed.
        self.restore_lecture = ""
        self.job_percent: int | None = None
        if (
            self._job_active
            and self.active_id in sessions
            and self.job_kind == "transcription"
            and self.speech_stage == SPEECH_STAGES["transcribe"]
        ):
            checkpoint = self.store.checkpoint_path(str(self.active_id))
            if checkpoint.exists():
                try:
                    value = json.loads(checkpoint.read_text(encoding="utf-8"))
                    total = int(value["total_chunks"])
                    done = len(value["completed_chunks"])
                    self.progress.setRange(0, max(1, total))
                    self.progress.setValue(done)
                    self.progress.setFormat(f"Transcribing: {done} / {total} parts")
                    self.job_percent = round(100 * done / max(1, total))
                except OSError, ValueError, KeyError, TypeError:
                    # Atomic replacements can briefly be unavailable on Windows.
                    self.polled = None
        scroll = self.library.verticalScrollBar().value()
        self.library.blockSignals(True)
        self.library.clear()
        for session in sorted(sessions.values(), key=lambda s: s.created_at, reverse=True):
            facts = [self.status_label(session)]
            duration = session.diagnostics.get("source_duration_seconds")
            if isinstance(duration, (int, float)) and duration > 0:
                facts.append(timestamp(duration))
            facts.append(short_date(session.created_at))
            item = QListWidgetItem(f"{display_title(session.title)}\n{' · '.join(facts)}")
            item.setData(Qt.ItemDataRole.UserRole, session.id)
            self.library.addItem(item)
            if session.id == target:
                self.library.setCurrentItem(item)
        self.library.blockSignals(False)
        # Rebuilding the list during a job must not jump it back to the top.
        self.library.verticalScrollBar().setValue(scroll)
        self.library_stack.setCurrentIndex(1 if sessions else 0)
        self.library_search.setVisible(len(sessions) > 8 or bool(self.library_search.text()))
        self._filter_library(self.library_search.text())
        self.show_selected()
        if errors and not self.processing:
            self.status.setText(
                f"Skipped {errors} unreadable session(s). Their files were left intact."
            )
        self._buttons()

    def _buttons(self) -> None:
        for action in (
            self.manage_models_action,
            self.models_action,
            self.ffmpeg_action,
            self.defaults_action,
            *(menu.menuAction() for menu in self.choice_menus),
        ):
            action.setEnabled(not self.processing)
        for control in (
            self.import_button,
            self.manage_models_button,
            self.model,
            self.device,
            self.cleanup_model,
            self.cleanup_mode,
            self.cleanup_style,
            self.cleanup_device,
            self.format_style,
        ):
            control.setEnabled(not self.processing)
        # Parakeet always runs on the CPU, so its device choice is shown but disabled.
        cpu_model = cpu_only(choice(self.model))
        self.device.setEnabled(not self.processing and not cpu_model)
        self.device.setToolTip(CPU_ONLY_HINT if cpu_model else DEVICE_HINT)
        # Downloads write into the model folder, so it cannot change during one.
        self.models_action.setEnabled(not self.busy)
        # The AI switch waits for running work; uninstalling also waits for downloads.
        self.ai_action.setEnabled(not self.processing)
        self.uninstall_ai_action.setEnabled(not self.busy and not self.pending_uninstall)
        # AI stages need the separately downloaded text model; settle choices before use.
        # With AI features off by choice there is nothing to point out.
        cleanup_ready = self.cleanup_available
        self.cleanup_hint.setVisible(self.ai_enabled and not cleanup_ready)
        self.cleanup_style.setEnabled(not self.processing and cleanup_ready)
        format_items = cast(QStandardItemModel, self.format_style.model())
        for value in ("mixed", "structured"):
            item = format_items.item(self.format_style.findData(value))
            item.setEnabled(cleanup_ready)
        if not cleanup_ready:
            turn_off = [(self.cleanup_style, self.cleanup_style.findData("off"))]
            if self.format_style.currentData() in ("mixed", "structured"):
                turn_off.append((self.format_style, self.format_style.findData("off")))
            for combo, off in turn_off:
                combo.blockSignals(True)
                combo.setCurrentIndex(off)
                combo.blockSignals(False)
        if self.dictation_window is not None:
            self.dictation_window._buttons()
        pausing = self.stop_file is not None and self.stop_file.exists()
        self.pause_button.setVisible(self._job_active)
        self.pause_button.setEnabled(
            self._job_active and self.stop_file is not None and not pausing
        )
        self.pause_button.setText(
            "Pause" if not pausing else "Cancelling…" if self.cancel_requested else "Pausing…"
        )
        session = self.sessions.get(self.selected_id() or "")
        resumable = self.resumable(session)
        retry_import = self.failed_import is not None and not self.processing and not resumable
        self.resume_button.setVisible(resumable or retry_import)
        self.resume_button.setEnabled(resumable or retry_import)
        self.resume_button.setText(
            "Retry" if retry_import or self._processing_failure(session) else "Resume"
        )
        self.resume_button.setToolTip(
            "Retry importing the file that could not start."
            if retry_import
            else "Continue this recording from the last completed part or step."
        )
        self.show_recording_action.setEnabled(session is not None)
        completed = session is not None and session.status == "ready"
        self.redo_button.setEnabled(not self.processing and completed and cleanup_ready)
        self._update_cancel_button()
        self._show_processing_mode()
        edited = session is not None and session.edited_transcript is not None
        ai_ready = (
            session is not None
            and (self.store.session_dir(session.id) / "ai-transcript.json").is_file()
        )
        summary_ready = (
            session is not None
            and (self.store.session_dir(session.id) / "summary-transcript.json").is_file()
        )
        self.cleanup_action.setEnabled(not self.processing and completed and cleanup_ready)
        self.summary_action.setEnabled(not self.processing and completed and cleanup_ready)
        self.format_action.setEnabled(not self.processing and completed)
        for value, action in self.format_choices.items():
            action.setEnabled(value == "prose" or cleanup_ready)
        self.progress.setVisible(self._job_active)
        self.cleanup_button.setEnabled(self.cleanup_action.isEnabled())
        self.format_button.setEnabled(self.format_action.isEnabled())
        formatted_ready = (
            session is not None
            and (self.store.session_dir(session.id) / "formatted-transcript.json").is_file()
        )
        shown_exists = (
            completed
            and (self._layer() != "Edited" or edited)
            and (self._layer() != "AI" or ai_ready)
            and (self._layer() != "Formatted" or formatted_ready)
            and (self._layer() != "Summary" or summary_ready)
        )
        self.export_button.setEnabled(shown_exists)
        self.copy_button.setEnabled(shown_exists)
        for value, action in self.export_actions.items():
            # Notes, summaries, and typed copies have no timing for subtitles.
            no_timing = self._layer() in ("Formatted", "Summary") or self.showing_copy
            action.setEnabled(shown_exists and not (value == "srt" and no_timing))
            if value == "srt":
                action.setToolTip(
                    "Approximate timing for whole AI transcript blocks."
                    if self._layer() == "AI" and not self.showing_copy
                    else "Requires a timed transcript."
                    if no_timing
                    else "Uses source segment times."
                )
        self.edit_button.setEnabled(
            not self.processing
            and completed
            and self._layer() not in ("AI", "Summary", "Formatted")
            and ((self._layer() == "Edited") == edited)
        )
        self.history_button.setEnabled(edited)
        self.history_button.setVisible(edited)
        self._sync_view_controls()

    def show_selected(self, *_: object) -> None:
        # Typing not yet saved belongs to the version still in the box; save it first.
        # If it cannot be saved and the student asked for another lecture or version,
        # they choose what happens to the draft; otherwise the box stays as it is.
        if not self._save_edits() and (
            self.rendered is None
            or (self.selected_id(), self._layer()) == self.rendered
            or not self._resolve_draft(reload=False)
        ):
            if self.rendered is not None:
                session_id, layer = self.rendered
                if self.selected_id() != session_id:
                    with QSignalBlocker(self.library):
                        for row in range(self.library.count()):
                            if self.library.item(row).data(Qt.ItemDataRole.UserRole) == session_id:
                                self.library.setCurrentRow(row)
                                break
                with QSignalBlocker(self.layer):
                    self._show_layer(layer)
                with QSignalBlocker(self.version_tabs):
                    for index in range(self.version_tabs.count()):
                        if self.version_tabs.tabData(index) == layer:
                            self.version_tabs.setCurrentIndex(index)
                            break
            return
        session = self.sessions.get(self.selected_id() or "")
        if session is None:
            self.player.load(None)
            self.segment_starts = []
            self._render(None, "", lambda: self.transcript.clear())
            self.version_tabs.hide()
            self.revert_button.hide()
            self.other_copy_button.hide()
            self.details.setText("Import audio or select a lecture from the library.")
            self.details.setToolTip("")
            self.shown_id = ""
            self._buttons()
            return
        if session.id != self.shown_id:
            # A lecture coming into view (clicked, or picked at startup) opens on its most
            # finished version; later refreshes keep whatever the user or a job chose.
            self.shown_id = session.id
            if session.status == "ready":
                exists = self._existing_layers(session)
                version = (
                    self.restore_version
                    if exists.get(self.restore_version)
                    else self._best_layer(session, exists)
                )
                with QSignalBlocker(self.layer):
                    self._show_layer(version)
                QTimer.singleShot(0, lambda sid=session.id: self.schedule_background(sid))
            self.restore_version = ""
        diag = session.diagnostics
        try:
            self.player.load(self.store.source_copy(session.id))
        except OSError, ValueError, KeyError:
            self.player.load(None)
        self.segment_starts = []
        lines = [f"{display_title(session.title)} · {self.status_label(session)}"]
        # Model and device details are for the curious; they stay in the hover text.
        technical = [
            f"Speech model: {diag.get('model_id', 'unknown')} "
            f"on {diag.get('actual_device', 'pending')}"
        ]
        failure = self._processing_failure(session)
        pending = self.paused_jobs.get(session.id)
        if pending and not self._job_allowed(pending.arguments):
            lines.append("Enable AI features and install the model for this step to continue.")
        elif not self.processing and (busy := self._busy_elsewhere(session)):
            lines.append(
                f"Another job is working on this lecture ({busy}). Resume is offered "
                "here once it stops."
            )
        elif self.resumable(session):
            lines.append(
                f"{failure} Resolve the error, then press Retry."
                if failure
                else "Press Resume to continue processing."
            )
        mine = False
        other_copy = ""  # "earlier": a copy of an earlier AI version; "newer": showing it.
        earlier_count = 0
        if session.status == "ready":
            self._offer_existing_layers(session)
            layer = self._layer()
            try:
                transcript = self.store.load_transcript(session.id, layer.lower())
                if layer in USER_COPIES:
                    # Notes headings and Transcript blocks start with a link that plays
                    # their passage; headings are placed by the words they share with the
                    # Original transcript. A summary is read as prose, without links.
                    if layer == "AI":
                        text = linked_transcript(transcript.segments, timestamp)
                    elif layer == "Formatted":
                        text = self._linked_notes(session, transcript.segments)
                    else:
                        text = "\n\n".join(segment.text for segment in transcript.segments)
                    raw_metadata = transcript.transformation
                    if raw_metadata is not None and not isinstance(raw_metadata, dict):
                        raise ValueError("transcript metadata is damaged")
                    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
                    cleaned = current_info(self.store, session.id, "ai")
                    if (
                        layer in ("Formatted", "Summary")
                        and metadata.get("source_layer") == "ai"
                        and metadata.get("source_revision_id")
                        and metadata["source_revision_id"] != cleaned.get("revision_id")
                    ):
                        lines.append("This version was made from an earlier cleanup.")
                    records = metadata.get("blocks", [])
                    if not isinstance(records, list) or not all(
                        isinstance(record, dict) for record in records
                    ):
                        raise ValueError("transcript block records are damaged")
                    retained = sum(bool(record.get("used_source")) for record in records)
                    provenance = transcript.provenance
                    if layer == "Formatted":
                        technical.append(
                            "Notes: "
                            + FORMAT_NAMES.get(str(metadata.get("style")), "unknown style")
                            + ", from "
                            + SOURCE_NAMES.get(str(metadata.get("source_layer")), "unknown")
                            + (
                                ", no AI"
                                if provenance.actual_device == "none"
                                else f", {provenance.model} on {provenance.actual_device}"
                            )
                        )
                    else:
                        technical.append(
                            ("Summary: " if layer == "Summary" else "AI cleanup: ")
                            + f"{provenance.model} on {provenance.actual_device}, from "
                            + SOURCE_NAMES.get(str(metadata.get("source_layer")), "Original")
                        )
                    # The user's own copy is shown over the AI version it was typed on. A
                    # copy of an earlier AI version of the same kind stays reachable.
                    ai_revision = metadata.get("revision_id")
                    shown_revision = ai_revision
                    earlier = self._earlier_copies(session.id, layer, ai_revision)
                    opened = self.opened_copy.get((session.id, layer))
                    copy: UserText | None
                    if opened in earlier:
                        copy = earlier[opened]
                        shown_revision = opened
                        other_copy = "newer"
                    else:
                        self.opened_copy.pop((session.id, layer), None)
                        copy = load_user_text(
                            self.store,
                            session.id,
                            USER_COPIES[layer],
                            based_on_revision=ai_revision,
                        )
                        other_copy = "earlier" if earlier else ""
                    earlier_count = len(earlier)
                    if copy is not None:
                        # Copies typed over older summaries kept their play links; they
                        # stay saved but are not shown.
                        text = strip_play_links(copy.text) if layer == "Summary" else copy.text
                        mine = True
                        lines.append(
                            "Showing your edited copy of an earlier AI version. The newer "
                            "AI version is kept."
                            if other_copy == "newer"
                            else "Showing your edited copy."
                        )
                    elif retained:
                        lines.append(
                            f"{retained} part(s) kept the original text after a check failed. "
                            "Review them against the Original tab."
                        )
                    if other_copy == "earlier":
                        lines.append(
                            "You edited an earlier AI version of this; your edited copy is "
                            "kept. Open my edited copy shows it again."
                            if earlier_count == 1
                            else f"You edited {earlier_count} earlier AI versions of this; "
                            "your edited copies are kept. Open an earlier edited copy… "
                            "lists them."
                        )
                    if (
                        layer == "Summary"
                        and not mine
                        and (review := summary_review_message(transcript))
                    ):
                        lines.append(review)
                    fill = (
                        self.transcript.show_linked_text
                        if layer == "AI"
                        else partial(self._show_markdown, summary=layer == "Summary")
                    )
                    self._render(
                        session,
                        layer,
                        lambda: fill(text),
                        ai_revision=shown_revision,
                        user_revision=copy.revision_id if copy else None,
                    )
                else:
                    self._render(session, layer, lambda: self._show_segments(transcript.segments))
                    self.segment_starts = [s.start for s in transcript.segments]
                if layer == "Edited":
                    lines.append("Edited by user; the original is kept.")
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RecursionError,
            ) as err:
                self.polled = None  # Perhaps being replaced just now: look again next tick.
                message = f"Could not read transcript: {err}"
                lines = [message]
                self._render(None, "", lambda: self.transcript.setPlainText(message))
        else:
            self._render(None, "", lambda: self.transcript.clear())
            self.version_tabs.hide()
        self.revert_button.setVisible(mine)
        self.showing_copy = mine
        self.other_copy_button.setText(
            "Show the newer AI version"
            if other_copy == "newer"
            else "Open an earlier edited copy…"
            if other_copy == "earlier" and earlier_count > 1
            else "Open my edited copy"
        )
        self.other_copy_button.setVisible(bool(other_copy))
        self.details.setText("\n".join(lines))
        self.details.setToolTip("\n".join(technical))
        self._buttons()
        self.player.seek_button.setEnabled(bool(self.segment_starts))
        self._highlight_playing(self.player.player.position())

    def _linked_notes(self, session: Session, segments: tuple[Segment, ...]) -> str:
        """Notes with their play links; placing them again takes a tenth of a second, so
        the last result is kept. (Original never changes.) It is kept by the notes' text:
        a job can replace the file just after it was read."""
        key = (session.id, segments)
        if self.placed_notes is None or self.placed_notes[0] != key:
            source = self.store.load_transcript(session.id, "raw").segments
            self.placed_notes = key, linked_notes(segments, timestamp, source)
        return self.placed_notes[1]

    def _processing_failure(self, session: Session | None) -> str:
        if session is None:
            return ""
        pending = self.paused_jobs.get(session.id)
        if pending:
            return pending.failure
        if self.speech_failure and self.speech_failure[0] == session.id:
            return self.speech_failure[1]
        if session.status == "failed":
            stage = session.diagnostics.get("failure_stage")
            if stage == "prepare-source":
                return "Could not read the audio. Check the file and the FFmpeg setting."
            if stage == "finalize":
                return "Could not save the transcript. Check the library folder and free space."
            return "Speech processing failed. Check the speech model and device."
        return ""

    def _editable(self, session: Session | None, layer: str) -> bool:
        if session is None or session.status != "ready":
            return False
        if layer == "Raw":
            # Once an Edited version exists, edits continue there; Original stays as heard.
            return session.edited_transcript is None
        return layer in ("Edited", *USER_COPIES)

    def _version_stamp(self, session: Session, layer: str) -> tuple[object, ...]:
        """Changes when the version's files change, so a refresh never resets typing."""
        path = self.store.session_dir(session.id) / f"{layer.lower()}-transcript.json"
        return session.edited_transcript, path.stat().st_mtime_ns if path.is_file() else 0

    def _render(
        self,
        session: Session | None,
        layer: str,
        fill: Callable[[], None],
        *,
        ai_revision: str | None = None,
        user_revision: str | None = None,
    ) -> None:
        """Replace the box's text unless it already shows this exact version."""
        key = (session.id, layer, self._version_stamp(session, layer)) if session else None
        if (
            key is not None
            and key == self.rendered_key
            and ai_revision == self.rendered_ai_rev
            and user_revision == self.rendered_user_rev
        ):
            return
        self.rendering = True
        try:
            # Plain text takes the formatting at the cursor; after Notes that is a heading,
            # which made the whole Transcript large and bold. Start from a blank box.
            self.transcript.clear()
            self.transcript.setCurrentCharFormat(QTextCharFormat())
            self.loaded_markdown = None
            fill()
            # Replacing the document keeps the old scroll position; start at the top.
            self.transcript.moveCursor(QTextCursor.MoveOperation.Start)
            self.dirty = False
            self.draft_offered = False
        finally:
            self.rendering = False
        self.rendered_key = key
        self.rendered = (session.id, layer) if session else None
        self.rendered_ai_rev = ai_revision
        self.rendered_user_rev = user_revision
        self.transcript.setReadOnly(not self._editable(session, layer))
        self._choose_reading(session, layer)
        self.cursor_segment = 0
        self.playing_segment = -1
        self.transcript.setExtraSelections([])
        self.saved_label.setText("")

    def _text_edited(self) -> None:
        if not self.rendering and not self.transcript.isReadOnly():
            # Any change the app did not make itself is an edit. Qt's own "modified" flag
            # is not used: replacing the whole text in one step (accessibility tools) clears it
            # after this signal.
            if not self.dirty and self.rendered is not None:
                self._claim_from_history(self.rendered[0])
            self.dirty = True
            self.saved_label.setText("Saving…")
            self.save_timer.start()

    def _save_edits(self) -> bool:
        """Save typing in the box as the user's copy (Notes, Summary, Transcript) or as
        Edited segments (Original); nothing to do when the text is unchanged."""
        self.save_timer.stop()
        if self.rendered is None or not self.dirty:
            return True
        session_id, layer = self.rendered
        self.dirty = False
        self.save_conflict = False
        try:
            if layer in USER_COPIES:
                text = (
                    self.transcript.linked_text()  # Plain text that keeps its play links.
                    if layer == "AI"
                    else self._current_markdown()  # Untouched parts exactly as saved.
                )
                if layer != "AI" and text == self.saved_markdown:
                    self.saved_label.setText("Saved")  # Typing undone: nothing changed.
                    return True
                copy = save_user_text(
                    self.store,
                    session_id,
                    USER_COPIES[layer],
                    text,
                    self.rendered_user_rev,
                    based_on_revision=self.rendered_ai_rev,
                )
                self.rendered_user_rev = copy.revision_id
                if layer != "AI":
                    self.saved_markdown = text
                self.revert_button.show()
                self.showing_copy = True
                self._buttons()  # Whole-document edits no longer have subtitle timing.
            else:
                if not self._save_segment_edits(session_id, layer):
                    self.dirty = True
                    self.saved_label.setText("Not saved")
                    self.save_problem = self.status.text()
                    return False
                session = self.sessions.get(session_id)
                if session is not None and self.rendered == (session_id, layer):
                    # The box already shows what was saved: no reload, cursor stays put.
                    self.rendered_key = (session_id, layer, self._version_stamp(session, layer))
            self.saved_label.setText("Saved")
            self.save_problem = ""
            self.draft_offered = False
            if self.pending_setup_ai:
                QTimer.singleShot(0, self._next_import)
            return True
        except UserTextConflict:
            self.save_conflict = True
            self.status.setText(
                "The saved copy was changed elsewhere. Your unsaved typing is still in this tab."
            )
        except (CleanupError, OSError, ValueError, TypeError, KeyError) as error:
            self.status.setText(f"Could not save your edits: {error}")
        self.dirty = True  # Try again on the next pause in typing.
        self.saved_label.setText("Not saved")
        self.save_problem = self.status.text()
        return False

    def _autosave(self) -> None:
        """The pause after typing: save, and ask once what to do with a draft that a
        change made elsewhere keeps from being saved."""
        if not self._save_edits() and self.save_conflict and not self.draft_offered:
            self._resolve_draft()

    def _saved_or_resolved(self, reload: bool = True) -> bool:
        """Before leaving the box or acting on the lecture: save, or let the student say
        what happens to a draft that cannot be saved. True once nothing unsaved is left."""
        return self._save_edits() or self._resolve_draft(reload)

    def _draft_text(self) -> tuple[str, str]:
        """The unsaved draft as text, and its file extension."""
        layer = self.rendered[1] if self.rendered else ""
        if layer == "AI":
            return strip_play_links(self.transcript.linked_text()), "txt"
        if layer in USER_COPIES:
            return strip_play_links(self._current_markdown()), "md"
        return self.transcript.toPlainText(), "txt"

    def _ask_about_draft(self, message: str) -> str:
        """The student's choice for a draft that cannot be saved: "file", "copy",
        "discard" or "stay"."""
        box = QMessageBox(self._active_view_parent())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Your edits are not saved")
        box.setText(message)
        box.setInformativeText(
            "Your typing is still in the text box. Save it as a file or copy it, or "
            "discard it and show the saved version. Nothing saved elsewhere is replaced."
        )
        keep = box.addButton("Save my draft as a file…", QMessageBox.ButtonRole.AcceptRole)
        copy = box.addButton("Copy my draft", QMessageBox.ButtonRole.ActionRole)
        discard = box.addButton(
            "Discard my draft and reload", QMessageBox.ButtonRole.DestructiveRole
        )
        stay = box.addButton("Keep editing", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(stay)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep:
            return "file"
        if clicked is copy:
            return "copy"
        if clicked is discard:
            return "discard"
        return "stay"

    def _save_draft_file(self) -> Path | None:
        """Write the draft to a file the student picks outside the library."""
        text, suffix = self._draft_text()
        session_id, layer = self.rendered or ("", "")
        session = self.sessions.get(session_id)
        title = safe_filename(display_title(session.title) if session else "", "Lecture")
        version = VERSION_TABS.get(layer, "Transcript")
        file, _ = QFileDialog.getSaveFileName(
            self._active_view_parent(),
            "Save your draft",
            f"{title} - {version} draft.{suffix}",
            f"{suffix} (*.{suffix})",
        )
        if not file:
            return None
        path = Path(file)
        try:
            if path.resolve().is_relative_to(self.store.data_dir.resolve()):
                raise ValueError("choose a folder outside the library, which the app manages")
            atomic_write(path, text.encode("utf-8"))
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self._active_view_parent(), "Draft not saved", str(error))
            return None
        return path

    def _resolve_draft(self, reload: bool = True) -> bool:
        """Offer the choices for a draft that cannot be saved. True when the draft is
        safe in a file or discarded (and the saved version is shown again unless
        `reload` is False); False when the student keeps editing."""
        if self.rendered is None or not self.dirty:
            return True
        if self.resolving_draft:
            return False  # Already asking; a refresh meanwhile changes nothing.
        self.resolving_draft = True
        self.draft_offered = True
        self.save_timer.stop()
        message = self.save_problem or "Your edits could not be saved."
        try:
            while True:
                answer = self._ask_about_draft(message)
                if answer == "copy":
                    QApplication.clipboard().setText(self._draft_text()[0])
                    message = f"Your draft is copied. {self.save_problem}".strip()
                    continue
                if answer == "file":
                    path = self._save_draft_file()
                    if path is None:
                        continue
                    note = f"Your draft is saved as {path}."
                elif answer == "discard":
                    note = "Your draft was discarded."
                else:
                    return False
                break
        finally:
            self.resolving_draft = False
        desktop_log.info("Unsaved draft resolved: %s", answer)
        self.dirty = False
        self.save_problem = ""
        self.save_conflict = False
        self.rendered_key = None  # Shown again from what is saved.
        if reload:
            self.show_selected()
        self.status.setText(f"{note} Showing the saved version.")
        return True

    def _save_segment_edits(self, session_id: str, layer: str) -> bool:
        """Original and Edited keep one paragraph per time stamp; save each changed line."""
        expected = current_revision(self.store, session_id)
        session = self.store.load_session(session_id)
        if self.rendered_key != (session_id, layer, self._version_stamp(session, layer)):
            self.save_conflict = True
            self.status.setText("The saved transcript was changed elsewhere.")
            return False
        transcript = self.store.load_transcript(session_id, layer.lower())
        segments = transcript.segments
        document = self.transcript.document()
        if (
            document.blockCount() != max(1, 2 * len(segments) - 1)
            or any(
                document.findBlockByNumber(i).text().strip()
                for i in range(1, document.blockCount(), 2)
            )
            or (not segments and document.toPlainText().strip())
        ):
            self.status.setText(
                "Not saved yet: move your text into a timestamped paragraph. "
                "Leave one blank line between timestamps."
            )
            return False
        changed: list[tuple[int, str, bool]] = []
        for index, segment in enumerate(segments):
            line = document.findBlockByNumber(2 * index).text()
            stamp = timestamp(segment.start) + "   "
            if not line.startswith(stamp):
                self.status.setText(
                    "Not saved yet: keep each time stamp at the start of its paragraph."
                )
                return False
            body = line[len(stamp) :]
            uncertain = body.startswith("[unclear] ")
            text = " ".join(body.removeprefix("[unclear] ").split())
            if text != " ".join(segment.text.split()) or uncertain != segment.uncertain:
                changed.append((index, text, uncertain))
        if not changed:
            return True
        base = load_revision(self.store, session_id).base_layer if expected else layer.lower()
        save_segment_edits(
            self.store, session_id, changed, base_layer=base, expected_revision=expected
        )
        self.sessions[session_id] = self.store.load_session(session_id)
        if layer == "Raw" and self.selected_id() == session_id and self._layer() == "Raw":
            # The edits now live in Edited; show it with the cursor where it was.
            position = self.transcript.textCursor().position()
            self._show_layer("Edited")
            cursor = self.transcript.textCursor()
            cursor.setPosition(min(position, self.transcript.document().characterCount() - 1))
            self.transcript.setTextCursor(cursor)
        self.status.setText("Your edits are saved as the Edited version. Original is unchanged.")
        self.saved_label.setText("Saved")
        return True

    def revert_edits(self) -> None:
        """Show the AI's version again; the user's copy stays in its history."""
        if self.rendered is None or self.rendered[1] not in USER_COPIES:
            return
        if not self._save_edits():
            # The student chooses what happens to the draft; nothing is undone now, as
            # the version shown afterwards may be a change made elsewhere.
            self._resolve_draft()
            return
        if self.rendered_user_rev is None:
            return
        session_id, layer = self.rendered
        try:
            discard_user_text(
                self.store, session_id, USER_COPIES[layer], expected_revision=self.rendered_user_rev
            )
        except (CleanupError, OSError, ValueError, KeyError, TypeError) as error:
            self.status.setText(f"Could not undo your edits: {error}")
            return
        self.dirty = False
        self.rendered_key = None
        self.show_selected()
        self.status.setText("Showing the AI version again. Your edits are kept in history.")

    def _earlier_copies(
        self, session_id: str, layer: str, ai_revision: str | None
    ) -> dict[str, UserText]:
        """Edited copies typed on other AI versions of the same kind (cleanup level and
        recording type, or notes or summary style) as the one shown, by AI revision,
        the most recently edited first."""
        stored = USER_COPIES[layer]
        try:
            edited = [
                rev
                for rev in edited_revisions(self.store, session_id, stored)
                if rev and rev != ai_revision
            ]
            if not edited or not ai_revision:
                return {}
            results = {r.revision_id: r for r in saved_results(self.store, session_id, stored)}
        except CleanupError, OSError, ValueError, TypeError, KeyError:
            return {}
        current = results.get(ai_revision)
        if current is None:
            return {}
        found: dict[str, UserText] = {}
        for revision in edited:
            result = results.get(revision)
            if (
                revision == ai_revision
                or result is None
                or (result.style or "") != (current.style or "")
                or (layer == "AI" and result.mode != current.mode)
            ):
                continue
            try:
                copy = load_user_text(self.store, session_id, stored, based_on_revision=revision)
            except CleanupError, OSError, ValueError, TypeError, KeyError:
                continue
            if copy is not None:
                found[revision] = copy
        newest = sorted(found.values(), key=lambda copy: copy.created_at, reverse=True)
        return {copy.based_on_revision or "": copy for copy in newest}

    def _pick_copy(self, earlier: dict[str, UserText]) -> str | None:
        """Which earlier edited copy to open: each by when it was edited and when the AI
        version it was typed on was made."""
        session_id, layer = self.rendered or ("", "")
        try:
            made = {
                r.revision_id: r.created_at
                for r in saved_results(self.store, session_id, USER_COPIES.get(layer, ""))
            }
        except CleanupError, OSError, ValueError, TypeError, KeyError:
            made = {}
        labels = [
            f"Edited {short_date(copy.created_at)}, on the AI version from "
            f"{short_date(made[revision]) if made.get(revision) else 'an unknown date'}"
            for revision, copy in earlier.items()
        ]
        label, accepted = QInputDialog.getItem(
            self, "Open an earlier edited copy", "Your edited copies:", labels, 0, False
        )
        if not accepted or label not in labels:
            return None
        return list(earlier)[labels.index(label)]

    def switch_edited_copy(self) -> None:
        """Open the edited copy of an earlier AI version, or go back to the newer one."""
        if self.rendered is None or self.rendered[1] not in USER_COPIES:
            return
        if not self._saved_or_resolved():
            return
        session_id, layer = self.rendered
        key = (session_id, layer)
        if key in self.opened_copy:
            del self.opened_copy[key]
        else:
            info = current_info(self.store, session_id, USER_COPIES[layer])
            earlier = self._earlier_copies(session_id, layer, info.get("revision_id"))
            if not earlier:
                return
            chosen = next(iter(earlier)) if len(earlier) == 1 else self._pick_copy(earlier)
            if chosen is None:
                return
            self.opened_copy[key] = chosen
        self.rendered_key = None
        self.show_selected()

    def _show_markdown(self, text: str, summary: bool = False) -> None:
        """Notes and summaries (see style_markdown), with the Markdown kept so saving
        rewrites only what is typed."""
        document = self.transcript.document()
        style_markdown(document, text, self.palette(), summary)
        self.loaded_markdown = LoadedMarkdown(document, text)
        self.saved_markdown = text

    def _current_markdown(self) -> str:
        """Notes or Summary as Markdown: the saved source with any typing applied."""
        document = self.transcript.document()
        if self.loaded_markdown is None:
            return document_markdown(document)
        return self.loaded_markdown.markdown(document)

    # -- reading view (Notes and Summary) ---------------------------------------------

    @property
    def reading_offered(self) -> bool:
        return not self.read_button.isHidden()

    def _choose_reading(self, session: Session | None, layer: str) -> None:
        """Offer Read for Notes and Summary; open in Read when the text has formulas,
        unless Read or Edit was chosen for this version earlier."""
        offered = (
            session is not None
            and layer in ("Formatted", "Summary")
            and not self.reading_failed
            and reading_view_available()
        )
        self.read_button.setVisible(offered)
        if not offered or session is None:
            self._set_reading(False)
            return
        choice = self.read_choice.get((session.id, layer))
        if choice is None:
            choice = has_formulas(self._current_markdown())
        self._set_reading(choice)

    def toggle_reading(self) -> None:
        """The Read/Edit button and Ctrl+E."""
        if not self.reading_offered or self.rendered is None:
            return
        self.read_choice[self.rendered] = not self.reading
        self._set_reading(not self.reading)
        target: QWidget | None = self.read_view if self.reading else self.transcript
        if target is not None:
            target.setFocus()

    def _editor_fraction(self) -> float:
        bar = self.transcript.verticalScrollBar()
        return bar.value() / bar.maximum() if bar.maximum() > 0 else 0.0

    def _set_reading(self, on: bool) -> None:
        if on and self.read_view is None and not self._make_read_view():
            on = False
        view = self.read_view
        if on and view is not None:
            fraction = view.scroll_fraction() if self.reading else self._editor_fraction()
            self._render_reading(view, fraction)
            self.text_stack.setCurrentWidget(view)
        else:
            if self.reading and view is not None:
                fraction = view.scroll_fraction()
                view.clear_document()
                self.text_stack.setCurrentWidget(self.transcript)
                bar = self.transcript.verticalScrollBar()
                QTimer.singleShot(0, lambda: bar.setValue(round(fraction * bar.maximum())))
            self.text_stack.setCurrentWidget(self.transcript)
            on = False
        self.reading = on
        self.read_button.setText("Edit" if on else "Read")
        self.read_button.setAccessibleName("Edit text" if on else "Read with formulas")
        self.read_button.setToolTip(
            "Edit the text; formulas show their LaTeX source (Ctrl+E)."
            if on
            else "Read with formulas typeset (Ctrl+E). Your text is unchanged."
        )

    def _make_read_view(self) -> bool:
        """The one reading view, made the first time it is needed."""
        try:
            view = self._new_read_view()
        except Exception as error:  # A missing or broken WebEngine leaves the text box.
            desktop_log.error("Reading view could not start: %s", describe_exception(error))
            self._reading_failed(f"The reading view is unavailable ({error}).")
            return False
        log_event("Reading view created")
        view.setMinimumHeight(EDITOR_MIN_HEIGHT)
        view.setZoomFactor(self.text_size / DEFAULT_TEXT_SIZE)
        view.overscroll = self._overscroll
        view.seek.connect(self.play_from)
        view.failed.connect(self._reading_failed)
        view.rendered.connect(self._reading_rendered)
        view.zoom_step.connect(lambda step: self.set_text_size(self.text_size + step))
        view.edit_requested.connect(self.toggle_reading)
        self.text_stack.addWidget(view)
        self.read_view = view
        return True

    def _overscroll(self, event: QWheelEvent) -> bool:
        """A wheel turn past the end of the text scrolls the page (not while popped out)."""
        return self.transcript.window() is self and self.page_scroll.scroll_by_wheel(event)

    def _new_read_view(self) -> ReadView:
        from .desktop_reader import ReadView  # Loads Qt WebEngine on first use only.

        return ReadView()

    def _render_reading(self, view: ReadView, scroll: float) -> None:
        session_id, layer = self.rendered or ("", "")
        notes = layer == "Formatted"

        def accepted(seconds: float) -> bool:
            duration = self.player.player.duration() / 1000
            return (
                notes
                and self.rendered == (session_id, layer)
                and 0 <= seconds
                and (duration <= 0 or seconds <= duration + 1)
            )

        def link(href: str) -> str | None:
            seconds = seek_seconds(href)
            return f"{seconds:.2f}" if seconds is not None and accepted(seconds) else None

        html, formulas = reading_html(self._current_markdown(), link)
        theme = reading_theme(self.palette(), self.transcript.font().family(), DEFAULT_TEXT_SIZE)
        view.show_document(
            html,
            formulas,
            theme,
            zoom=self.text_size / DEFAULT_TEXT_SIZE,
            scroll=scroll,
            summary=layer == "Summary",
            seek_allowed=accepted,
        )

    def _reading_failed(self, message: str) -> None:
        """The text box takes over; nothing saved or typed is touched."""
        desktop_log.warning("Reading view failed; the text box is shown instead")
        self.reading_failed = message
        self.read_button.hide()
        if self.reading:
            self._set_reading(False)
        self.status.setText(f"{message} The text box is shown instead; your text is unchanged.")

    def _reading_rendered(self, typeset: int, failed: int) -> None:
        if failed:
            log_event("Reading view: %d formulas typeset, %d shown as source", typeset, failed)
            self.status.setText(
                f"{failed} formula{'s' if failed != 1 else ''} could not be typeset, so "
                "the source is shown. Edit shows and changes it."
            )

    def _reading_theme_changed(self) -> None:
        if self.read_view is not None and self.reading:
            theme = reading_theme(
                self.palette(), self.transcript.font().family(), DEFAULT_TEXT_SIZE
            )
            self.read_view.set_theme(theme)

    def _show_segments(self, segments: Iterable[Segment]) -> None:
        """One paragraph per segment with a light start time; the blank line between
        segments keeps block number // 2 equal to the segment index for seeking."""
        self.transcript.clear()
        cursor = QTextCursor(self.transcript.document())
        stamp = QTextCharFormat()
        stamp.setForeground(self.palette().color(QPalette.ColorRole.PlaceholderText))
        plain = QTextCharFormat()
        for index, segment in enumerate(segments):
            if index:
                cursor.insertBlock()
                cursor.insertBlock()
            cursor.insertText(timestamp(segment.start), stamp)
            # The spacing is plain so words typed right after the time are not grey.
            cursor.insertText(
                "   "
                + ("[unclear] " if segment.uncertain else "")
                + " ".join(segment.text.split()),
                plain,
            )
        self.transcript.moveCursor(QTextCursor.MoveOperation.Start)

    def _layer(self) -> str:
        """Internal name of the transcript version shown (Raw, Balanced, Edited, AI, ...)."""
        return str(self.layer.currentData())

    def _show_layer(self, name: str) -> None:
        self.layer.setCurrentIndex(self.layer.findData(name))

    def _existing_layers(self, session: Session) -> dict[str, bool]:
        directory = self.store.session_dir(session.id)
        return {
            name: (
                session.edited_transcript is not None
                if name == "Edited"
                else (directory / f"{name.lower()}-transcript.json").is_file()
            )
            for name in (str(self.layer.itemData(row)) for row in range(self.layer.count()))
        }

    def _best_layer(self, session: Session, exists: dict[str, bool]) -> str:
        return next(
            (
                name
                for name in BEST_VERSIONS
                if exists.get(name) and (name != "Balanced" or session.speech_layer == "balanced")
            ),
            "Raw",
        )

    def _tab_chosen(self, index: int) -> None:
        name = self.version_tabs.tabData(index)
        if name and name != self._layer():
            self._show_layer(str(name))
            if name == "Raw" and self._layer() == "Raw" and self.playing_segment >= 0:
                # Center once on entry. Moving the caret must not seek to the segment start.
                box = self.transcript
                block = box.document().findBlockByNumber(2 * self.playing_segment)
                self.cursor_segment = self.playing_segment
                with QSignalBlocker(box):
                    box.setTextCursor(QTextCursor(block))
                bar = box.verticalScrollBar()
                offset = box.cursorRect().center().y() - box.viewport().height() // 2
                bar.setValue(bar.value() + offset)

    def _offer_existing_layers(self, session: Session) -> None:
        """Only versions this lecture has can be chosen; a missing choice shows the best one."""
        exists = self._existing_layers(session)
        items = cast(QStandardItemModel, self.layer.model())
        for row in range(self.layer.count()):
            items.item(row).setEnabled(exists[str(self.layer.itemData(row))])
        if not exists.get(self._layer()):
            with QSignalBlocker(self.layer):
                self._show_layer(self._best_layer(session, exists))
        wanted = [
            name
            for name in VERSION_TABS
            if exists.get(name) and (name != "Balanced" or session.speech_layer == "balanced")
        ]
        shown = [self.version_tabs.tabData(i) for i in range(self.version_tabs.count())]
        with QSignalBlocker(self.version_tabs):
            if wanted != shown:
                while self.version_tabs.count():
                    self.version_tabs.removeTab(0)
                for name in wanted:
                    index = self.version_tabs.addTab(VERSION_TABS[name])
                    self.version_tabs.setTabData(index, name)
                    tip = self.layer.itemData(
                        self.layer.findData(name), Qt.ItemDataRole.ToolTipRole
                    )
                    self.version_tabs.setTabToolTip(index, str(tip or ""))
            if self._layer() in wanted:
                self.version_tabs.setCurrentIndex(wanted.index(self._layer()))
        self.version_tabs.setVisible(len(wanted) > 1)

    def play_from(self, seconds: float) -> None:
        """A play link: hear the passage its block came from."""
        if not self.player.play_button.isEnabled():
            self.status.setText(
                self.player.message.text() or "The recording is not ready to play yet."
            )
            return
        self.player.seek(seconds)
        self.player.player.play()

    def play_from_cursor(self) -> None:
        """Ctrl+Enter: play from the line (Original, Edited) or the play link before the
        text cursor (Notes, Transcript)."""
        if self.segment_starts:
            index = self.transcript.textCursor().blockNumber() // 2
            if 0 <= index < len(self.segment_starts):
                self.play_from(self.segment_starts[index])
            return
        seconds = self.transcript.link_before_cursor()
        if seconds is None:
            self.status.setText("This text has no time to play from.")
        else:
            self.play_from(seconds)

    def seek_selected_segment(self) -> None:
        index = self.transcript.textCursor().blockNumber() // 2
        if 0 <= index < len(self.segment_starts):
            self.player.seek(self.segment_starts[index])

    def find_text(self) -> None:
        if self.library_tabs.currentIndex() == 1 and self.dictation_window:
            self.dictation_window.takes.find_next()
            return
        self._find_lecture_text()

    def _find_lecture_text(self) -> None:
        query = self.search.text()
        if query and self.reading and self.read_view is not None:
            self.read_view.findText(query)
            return
        if query and not self.transcript.find(query):
            self.transcript.moveCursor(QTextCursor.MoveOperation.Start)
            self.transcript.find(query)

    def edit_selected_segment(self) -> None:
        session_id = self.selected_id()
        if self.processing or session_id is None or not self.edit_button.isEnabled():
            return
        if not self._saved_or_resolved():
            return
        try:
            layer = self._layer().lower()
            expected = current_revision(self.store, session_id)
            base = load_revision(self.store, session_id).base_layer if expected else layer
            transcript = self.store.load_transcript(session_id, layer)
            index = self.transcript.textCursor().blockNumber() // 2
            if not 0 <= index < len(transcript.segments):
                return

            def commit(text: str, uncertain: bool) -> EditRevision:
                return save_segment_edit(
                    self.store,
                    session_id,
                    index,
                    text,
                    uncertain,
                    base_layer=base,
                    expected_revision=expected,
                )

            dialog = SegmentEditDialog(transcript.segments[index], commit)
            dialog.exec()
            if dialog.saved:
                self.sessions[session_id] = self.store.load_session(session_id)
                self._show_layer("Edited")
                self.show_selected()
                self.status.setText("Edit saved. The original stays unchanged.")
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.status.setText(f"Could not open edit: {error}")

    def show_history(self) -> None:
        session_id = self.selected_id()
        if session_id:
            try:
                records, trimmed = edit_history(self.store, session_id)
                RevisionHistoryDialog(records, trimmed=trimmed).exec()
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.status.setText(f"Could not open history: {error}")

    def choose_export(self) -> None:
        session_id = self.selected_id()
        if not session_id:
            return
        if not self._saved_or_resolved():
            return
        fmt = choice(self.export_format)
        if not self.export_actions[fmt].isEnabled():
            return
        suffix = {"markdown": "md", "text": "txt"}.get(fmt, fmt)
        title = safe_filename(display_title(self.sessions[session_id].title), "Lecture")
        layer = self._layer()
        version = VERSION_TABS[layer]
        if self.showing_copy:
            version += " (edited copy)"
        try:
            content = prepare_export(
                self.store,
                session_id,
                layer.lower(),
                fmt,
                # The edited copy shown, even one typed on an earlier AI version.
                based_on_revision=self.rendered_ai_rev if self.showing_copy else False,
            )
        except (OSError, ValueError, RuntimeError, ExportError, KeyError, TypeError) as error:
            QMessageBox.warning(self._active_view_parent(), "Export failed", str(error))
            return
        file, _ = QFileDialog.getSaveFileName(
            self._active_view_parent(),
            "Export transcript",
            f"{title} - {version}.{suffix}",
            f"{fmt} (*.{suffix})",
        )
        if file:
            try:
                path = Path(file)
                atomic_write(path, content.encode("utf-8"))
                self.status.setText(f"Exported: {path}")
            except (OSError, ValueError, RuntimeError, ExportError) as error:
                QMessageBox.warning(self._active_view_parent(), "Export failed", str(error))

    def closeEvent(self, event: QCloseEvent) -> None:
        if event.spontaneous() and not self.exiting and self._tray_close_requested():
            event.ignore()
            return
        if not self._saved_or_resolved(reload=False):
            self.closing = False
            self.exiting = False
            if self.popped_out and self.popout_window is not None:
                self.show_popout_window()
            event.ignore()
            return
        self.exiting = True
        if self.dictation_window:
            self.dictation_window.takes.dock()
            self.dictation_window.takes.player.load(None)
        self.player.player.stop()
        if self.link_dialog is not None:
            self.closing = True
            self.link_dialog.reject()
            event.ignore()
            return
        if self.updates.task or (self.setup_dialog and self.setup_dialog.task):
            self.updates.pending_close = True
            if self.updates.task:
                self.updates.task.cancelled.set()
            if self.setup_dialog and self.setup_dialog.task:
                self.setup_dialog.task.cancelled.set()
                self.setup_dialog.task.finished.connect(self.close)
            event.ignore()
            return
        if self.busy:
            self.closing = True
            if self.dictation_window is not None:
                self.dictation_window.close()
            if self._job_active:
                self.pause()
            event.ignore()
        else:
            self.closing = False
            self._stop_dictation_tray()
            if self.dictation_window is not None:
                self.dictation_window.close()
            if self.popout_window is not None:
                self._remember_popout_geometry()
            try:
                self._save_settings()  # Window size, layout, and last lecture.
            except OSError:
                pass
            if self.popout_window is not None:
                self._closing_popout = True
                try:
                    self.popout_window.close()
                finally:
                    self._closing_popout = False
            self._stop_history()  # Between lectures; nothing is left half removed.
            # Exiting unloads every model: the model process ends with the app.
            self.background.clear()
            self.pause_background()
            self.preload_timer.stop()
            self.speech_worker.stop()
            self.worker.stop()
            event.accept()
            if self.hidden_in_tray:
                QTimer.singleShot(0, QApplication.quit)
