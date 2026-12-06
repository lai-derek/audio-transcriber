"""Show how much space the library uses and clear generated AI caches."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .link_import import LINK_DOWNLOADS
from .storage import SessionStore


def ai_cache_locations(store: SessionStore) -> tuple[Path, Path]:
    return (
        store.data_dir / "cache" / "cleanup",
        store.data_dir / "dictation" / "engine" / "cache" / "cleanup",
    )


def folder_bytes(root: Path) -> int:
    """Count files under the given folder without following redirects."""
    if root.is_symlink() or root.is_junction() or not root.exists():
        return 0
    total = 0
    for child in root.iterdir():
        if child.is_symlink() or child.is_junction():
            continue
        try:
            total += folder_bytes(child) if child.is_dir() else child.stat().st_size
        except FileNotFoundError:
            continue  # A pending download or model file was renamed while measuring.
    return total


def storage_size(size: int) -> str:
    for unit, factor in (("GiB", 1024**3), ("MiB", 1024**2), ("KiB", 1024)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} B"


class StorageDialog(QDialog):
    def __init__(
        self,
        store: SessionStore,
        models: Path,
        clear_cache: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Storage")
        self.clear_cache = clear_cache
        self.cache_size = 0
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
        layout = QVBoxLayout(self)
        rows = QFormLayout()
        for name, label in self.labels.items():
            label.setToolTip("\n".join(map(str, self.locations[name])))
            rows.addRow(name, label)
        layout.addLayout(rows)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.clear_button = QPushButton("Clear AI cache…")
        buttons.addButton(self.clear_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.clear_button.clicked.connect(self.clear)
        layout.addWidget(buttons)
        self.refresh()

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
        self.clear_button.setEnabled(self.cache_size > 0)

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
