"""Old versions and edit history are deleted (or counted) off the window's thread.

A pass can take seconds on a large library. The window decides which lectures are in
use before it starts one and passes them as data; while it runs, the window claims any
lecture the student starts using, and stops it when the app closes (see
retention.PassGuard). The result comes back through `finished` on the window's thread.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable

from PySide6.QtCore import QObject, Signal

from .retention import Cleanup, PassGuard, clean_history, plan_cleanup
from .storage import SessionStore

STOP_WAIT = 1.0  # Seconds closing the app may wait for a pass to stop.


class HistoryPass(QObject):
    """One deletion pass, or with `plan_only` one count of what it would delete."""

    finished = Signal(object)  # Cleanup, or None if the library could not be read

    def __init__(
        self,
        store: SessionStore,
        days: int,
        skip: Iterable[str],
        *,
        plan_only: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.skip = frozenset(skip)
        self.guard = PassGuard(self.skip)
        self.result: Cleanup | None = None
        self.done = False
        self._thread = threading.Thread(
            target=self._run, args=(store, days, plan_only), name="history-pass", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def _run(self, store: SessionStore, days: int, plan_only: bool) -> None:
        work = plan_cleanup if plan_only else clean_history
        try:
            result: Cleanup | None = work(store, days, self.skip, guard=self.guard)
        except OSError:
            result = None  # Tried again within the hour.
        try:
            self.finished.emit(result)
        except RuntimeError:
            pass  # The window is gone; nothing to report to.

    def claim(self, session_id: str) -> bool:
        """The student is using this lecture now: keep the pass away from it."""
        return self.guard.claim(session_id)

    def stop(self, wait: float = STOP_WAIT) -> bool:
        """Stop between lectures; True once the pass has ended."""
        self.guard.stop()
        self._thread.join(wait)
        return not self._thread.is_alive()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()
