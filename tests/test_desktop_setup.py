from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from audio_transcriber.desktop_setup import choice  # noqa: E402
from audio_transcriber.desktop_ui import LectureWindow  # noqa: E402
from audio_transcriber.updates import Release  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")

PARAKEET = "parakeet-tdt-0.6b-v2-int8"
SMALL = "whisper-small.en-int4-ov"
BASE = "whisper-base.en-int4-ov"
TINY = "whisper-tiny.en-int4-ov"


def install(root: Path, *model_ids: str) -> None:
    from audio_transcriber.acquisition import MANIFEST

    for model_id in model_ids:
        folder = root / model_id
        folder.mkdir(parents=True, exist_ok=True)
        for entry in MANIFEST[model_id].files:
            (folder / entry.name).touch()


def offered(combo) -> list[str]:
    return [combo.itemData(i) for i in range(combo.count()) if combo.itemData(i)]


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = LectureWindow(tmp_path / "library")
    yield app, window
    window.close()


def wait(app, predicate):
    deadline = time.monotonic() + 10
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert predicate()


def fake_downloads(monkeypatch, calls, fail=None, before_install=None, after_install=None):
    """Install the manifest's file names (empty) instead of downloading."""
    from audio_transcriber.acquisition import MANIFEST, AcquisitionError

    def download(model_id, root, *, progress, cancelled, checking=None):
        calls.append(model_id)
        if before_install:
            before_install(model_id, cancelled)
        if model_id == fail:
            raise AcquisitionError("network down")
        folder = root / model_id
        folder.mkdir(parents=True, exist_ok=True)
        for entry in MANIFEST[model_id].files:
            (folder / entry.name).touch()
        if after_install:
            after_install(model_id)
        progress(4, 4)
        return folder

    monkeypatch.setattr("audio_transcriber.desktop_setup.download_model", download)


@pytest.mark.parametrize(
    "outcome",
    ["complete", "restart", "off", "cancel", "cancel processing", "failed", "saved choices"],
)
def test_speech_finishes_before_optional_model(tmp_path, three_second_wav, monkeypatch, outcome):
    import threading

    from test_desktop import NOTES_FIXTURE, use_fixture_model

    from audio_transcriber.acquisition import DownloadInterrupted
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL
    from audio_transcriber.desktop_setup import select

    app = QApplication.instance() or QApplication([])
    data = tmp_path / "library"
    if outcome == "saved choices":
        write_settings(data, {"cleanup_style": "off", "format_style": "prose"})
    owner = LectureWindow(data)
    owner.background_enabled = False
    release = threading.Event()
    files_ready = threading.Event()
    notify_ui = threading.Event()

    def hold(model_id, cancelled):
        if model_id == DEFAULT_MODEL:
            while not release.wait(0.02):
                if cancelled():
                    raise DownloadInterrupted("stopped")

    def before_notification(model_id):
        if outcome == "restart" and model_id == DEFAULT_MODEL:
            files_ready.set()
            assert notify_ui.wait(10)

    fake_downloads(
        monkeypatch, [], DEFAULT_MODEL if outcome == "failed" else None, hold, before_notification
    )
    use_fixture_model(monkeypatch, owner, tmp_path, NOTES_FIXTURE)
    try:
        owner.first_launch()
        dialog = owner.setup_dialog
        wait(app, lambda: dialog.current == DEFAULT_MODEL and owner.model.currentData() == PARAKEET)
        owner.model.addItem("Fixture", "mock")
        select(owner.model, "mock")
        owner.queue_imports([three_second_wav])
        wait(app, lambda: bool(owner.sessions) and not owner.processing)
        sid = owner.selected_id()
        directory = owner.store.session_dir(sid)
        assert (directory / "raw-transcript.json").is_file()
        if outcome != "saved choices":
            assert owner.pending_setup_ai == [sid] and "Waiting for the AI" in owner.details.text()
        if outcome in ("complete", "restart"):
            owner.mode_buttons["dictation"].click()
            assert not owner.processing
        if outcome == "off":
            owner.set_ai_enabled(False)
        elif outcome == "cancel":
            dialog.cancel_download()
        elif outcome == "cancel processing":
            assert owner.cancel_button.isVisibleTo(owner)
            owner.cancel_button.click()
            assert not owner.pending_setup_ai
            assert dialog.current == DEFAULT_MODEL  # Other recordings may need this model.
        elif outcome == "restart":
            owner.close()
            wait(app, lambda: dialog.task is None)
            owner = LectureWindow(data)
            owner.background_enabled = False
            assert owner.pending_setup_ai == [sid]
            owner.first_launch()
            dialog = owner.setup_dialog
        release.set()
        if outcome == "restart":
            # Let the startup timer run after the files land but before the
            # download worker tells the UI to restore the saved import settings.
            assert files_ready.wait(10)
            app.processEvents()
            assert owner.pending_setup_ai == [sid] and not owner.processing
            notify_ui.set()
        wait(
            app, lambda: dialog.task is None and not owner.processing and not owner.pending_setup_ai
        )
        app.processEvents()
        for layer, history in (
            ("ai", "ai-cleanup"),
            ("formatted", "formatting"),
            ("summary", "summary"),
        ):
            expected = outcome in ("complete", "restart") or (
                outcome == "saved choices" and layer == "formatted"
            )
            assert (directory / f"{layer}-transcript.json").exists() == expected
            assert len(list((directory / f"{history}-history").glob("*.json"))) == int(expected)
        if outcome in ("complete", "restart"):
            assert choice(owner.cleanup_mode) == "dictation"
            assert owner.store.load_transcript(sid, "ai").transformation["mode"] == "lecture"
        if outcome == "saved choices":
            assert choice(owner.cleanup_style) == "off" and choice(owner.format_style) == "prose"
        if outcome == "cancel processing":
            assert owner.cleanup_available
            assert "Processing cancelled" in owner.details.text()
    finally:
        release.set()
        notify_ui.set()
        wait(app, lambda: not owner.busy)
        owner.close()


def test_first_launch_downloads_parakeet_and_ai_and_enables_ai(window, monkeypatch):
    import json

    from audio_transcriber.ai_cleanup import DEFAULT_MODEL
    from audio_transcriber.desktop_setup import MODEL_SETUP_VERSION

    app, owner = window
    calls = []
    fake_downloads(monkeypatch, calls)
    owner.first_launch()
    dialog = owner.setup_dialog
    assert dialog.isVisible()
    wait(app, lambda: dialog.task is None)
    # Speech first, so transcription can start while the AI model downloads. The other
    # speech models are optional and stay unchecked.
    assert calls == [PARAKEET, DEFAULT_MODEL]
    assert owner.model.currentData() == PARAKEET
    assert choice(owner.cleanup_style) == "medium"
    assert owner.format_style.currentData() == "mixed"
    assert not dialog.checked()
    assert dialog.model_item(SMALL).text().startswith("Speech — Whisper Small (optional)")
    assert "Models ready" in dialog.status.text()
    saved = json.loads(owner.settings_path.read_text())
    assert saved["model_setup"] == MODEL_SETUP_VERSION
    assert saved["speech_default"] == PARAKEET
    dialog.close()
    calls.clear()
    owner.first_launch()  # Completed setup is not repeated.
    assert calls == []


def test_failed_queue_stops_and_resumes_on_next_launch(window, monkeypatch):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    calls = []
    fake_downloads(monkeypatch, calls, fail=DEFAULT_MODEL)
    owner.first_launch()
    dialog = owner.setup_dialog
    wait(app, lambda: dialog.task is None)
    assert calls == [PARAKEET, DEFAULT_MODEL]
    assert "AI cleanup (optional): network down" in dialog.status.text()
    assert owner.model_installed(PARAKEET)
    # The finished model is unchecked; the failed one stays queued.
    assert dialog.checked() == [DEFAULT_MODEL]
    assert not owner.model_setup_done
    calls.clear()
    fake_downloads(monkeypatch, calls)
    owner.first_launch()
    wait(app, lambda: dialog.task is None)
    assert PARAKEET not in calls  # Installed models are not repeated.
    assert owner.model_setup_done


def test_downloads_do_not_block_transcription_controls(window):
    _, owner = window
    owner.manage_models()
    dialog = owner.setup_dialog

    class Running:
        pass

    dialog.task = Running()
    owner._buttons()
    assert owner.import_button.isEnabled()
    assert not owner.models_action.isEnabled()
    assert owner.busy and not owner.processing
    dialog.task = None


def test_stopping_setup_keeps_it_from_restarting(window, monkeypatch):
    _, owner = window
    owner.manage_models()
    dialog = owner.setup_dialog

    class Running:
        import threading

        cancelled = threading.Event()

    dialog.task = Running()
    dialog.cancel_download()
    assert Running.cancelled.is_set()
    assert owner.model_setup_done
    dialog.task = None


def test_update_waits_for_work_and_cancel_is_reversible(window, tmp_path):
    _, owner = window
    dialog = owner.updates
    dialog.release = Release("0.2.1", "", "", 1, "0" * 64)
    dialog.installer = tmp_path / "installer.exe"
    dialog.waiting = True
    owner._job_active = True
    dialog.install_when_idle()
    assert dialog.waiting
    assert not (tmp_path / "request.json").exists()
    dialog.cancel_update()
    owner._job_active = False
    assert not dialog.waiting
    assert dialog.check.isEnabled()
    assert dialog.update_button.isEnabled()


def test_later_postpones_a_pending_update(window, tmp_path):
    _, owner = window
    dialog = owner.updates
    dialog.release = Release("0.2.1", "", "", 1, "0" * 64)
    dialog.installer = tmp_path / "installer.exe"
    dialog.waiting = True
    dialog.poll.start()
    dialog.show()
    dialog.defer()
    assert not dialog.waiting
    assert not dialog.poll.isActive()
    assert not dialog.isVisible()


def test_update_handoff_preserves_library_and_runs_cached_helper(window, tmp_path, monkeypatch):
    import json
    import sys

    from PySide6.QtCore import QProcess

    _, owner = window
    install = tmp_path / "installed"
    install.mkdir()
    executable = install / "Audio Transcriber.exe"
    executable.touch()
    (install / "audio-transcriber-updater.exe").write_bytes(b"helper fixture")
    monkeypatch.setattr(sys, "executable", str(executable))
    cache = tmp_path / "cache"
    cache.mkdir()
    calls = []
    monkeypatch.setattr(QProcess, "startDetached", lambda *args: (calls.append(args) is None, 123))
    dialog = owner.updates
    dialog.release = Release("0.2.1", "", "", 1, "0" * 64)
    dialog.installer = cache / dialog.release.filename
    dialog.waiting = True
    dialog.install_when_idle()
    request = json.loads((cache / "request.json").read_text())
    assert request["arguments"][:2] == ["--data-dir", str(owner.store.data_dir)]
    assert request["install_dir"] == str(install)
    assert Path(calls[0][0]).parent == cache
    assert (cache / "audio-transcriber-updater.exe").read_bytes() == b"helper fixture"


def test_network_failure_is_shown_and_retry_enabled(window, monkeypatch):
    import sys

    app, owner = window
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def fail(_):
        raise OSError("offline")

    monkeypatch.setattr("audio_transcriber.desktop_setup.latest_release", fail)
    owner.updates.check_now(True)
    wait(app, lambda: owner.updates.task is None)
    assert "offline" in owner.updates.status.text()
    assert owner.updates.check.isEnabled()


def test_status_names_models_and_separates_checking(window):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    _, owner = window
    owner.manage_models()
    dialog = owner.setup_dialog
    dialog.started(1, 2, DEFAULT_MODEL)
    assert dialog.status.text() == "Downloading the AI cleanup model…"
    dialog.checking(True)
    assert dialog.status.text() == "Checking the files for the AI cleanup model…"
    dialog.checking(False)
    assert dialog.status.text() == "Downloading the AI cleanup model…"


def test_offers_parakeet_small_and_base_but_never_tiny(window, monkeypatch):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    assert offered(owner.model) == [PARAKEET, SMALL, BASE]
    assert owner.model.itemText(owner.model.findData(PARAKEET)) == "Parakeet v2 (recommended)"
    # Tiny installed from an older version is neither offered nor picked.
    install(owner.model_root, TINY, BASE)
    owner.manage_models()
    dialog = owner.setup_dialog
    listed = [dialog.models.item(i).data(256) for i in range(dialog.models.count())]
    assert listed == [PARAKEET, SMALL, BASE, DEFAULT_MODEL]
    assert dialog.models.item(0).text().startswith("Speech — Parakeet v2 (recommended)")
    calls = []
    fake_downloads(monkeypatch, calls)
    dialog.close()
    owner.first_launch()
    wait(app, lambda: dialog.task is None)
    assert calls == [PARAKEET, DEFAULT_MODEL]
    owner.open_dictation()
    assert offered(owner.dictation_window.model) == [PARAKEET, SMALL, BASE]
    owner.dictation_window.close()


def test_restore_recommended_selects_parakeet(window):
    _, owner = window
    install(owner.model_root, PARAKEET, BASE)
    owner.model.setCurrentIndex(owner.model.findData(BASE))
    owner.restore_recommended()
    assert owner.model.currentData() == PARAKEET


def test_device_choice_does_not_apply_to_parakeet(window):
    from audio_transcriber.desktop_setup import CPU_ONLY_HINT, DEVICE_HINT

    _, owner = window
    owner.model.setCurrentIndex(owner.model.findData(PARAKEET))
    assert not owner.device.isEnabled()
    assert owner.device.toolTip() == CPU_ONLY_HINT
    owner.model.setCurrentIndex(owner.model.findData(SMALL))
    assert owner.device.isEnabled()
    assert owner.device.toolTip() == DEVICE_HINT
    owner.open_dictation()
    dictation = owner.dictation_window
    dictation.model.setCurrentIndex(dictation.model.findData(PARAKEET))
    assert not dictation.device.isEnabled()
    dictation.model.setCurrentIndex(dictation.model.findData(BASE))
    assert dictation.device.isEnabled()
    dictation.close()


def write_settings(data: Path, lecture: dict, dictation: dict | None = None) -> None:
    import json

    data.mkdir(parents=True, exist_ok=True)
    (data / "desktop-settings.json").write_text(json.dumps(lecture), encoding="utf-8")
    if dictation is not None:
        (data / "dictation").mkdir(exist_ok=True)
        (data / "dictation" / "settings.json").write_text(json.dumps(dictation), encoding="utf-8")


@pytest.mark.parametrize("parakeet_installed", [False, True])
def test_existing_install_switches_to_parakeet_once(tmp_path, monkeypatch, parakeet_installed):
    import json

    from audio_transcriber.ai_cleanup import DEFAULT_MODEL
    from audio_transcriber.desktop_setup import MODEL_SETUP_VERSION

    app = QApplication.instance() or QApplication([])
    data = tmp_path / "library"
    # Settings from before Parakeet v2 was offered: setup "done", Whisper Base chosen.
    write_settings(
        data,
        {"model_setup": "done", "model": BASE, "device": "CPU"},
        {"model": BASE, "device": "CPU", "cleanup": "off"},
    )
    install(data / "models", TINY, BASE, DEFAULT_MODEL, *([PARAKEET] if parakeet_installed else []))
    owner = LectureWindow(data)
    try:
        assert not owner.model_setup_done
        assert owner.model.currentData() == BASE
        calls = []
        fake_downloads(monkeypatch, calls)
        owner.first_launch()
        wait(app, lambda: owner.setup_dialog is None or owner.setup_dialog.task is None)
        # Only Parakeet downloads, if it is missing; the AI model is already here.
        assert calls == ([] if parakeet_installed else [PARAKEET])
        assert owner.model.currentData() == PARAKEET
        dictation = json.loads((data / "dictation" / "settings.json").read_text())
        assert dictation["model"] == PARAKEET
        assert dictation["cleanup"] == "off"  # Other dictation choices are kept.
        saved = json.loads(owner.settings_path.read_text())
        assert saved["model_setup"] == MODEL_SETUP_VERSION
        # The user's later choice stays.
        owner.model.setCurrentIndex(owner.model.findData(BASE))
        owner._save_settings()
    finally:
        if owner.setup_dialog is not None:
            owner.setup_dialog.close()
        owner.close()
    again = LectureWindow(data)
    try:
        calls.clear()
        again.first_launch()
        app.processEvents()
        assert calls == []
        assert again.model.currentData() == BASE
    finally:
        again.close()


def test_stopped_migration_does_not_switch_later(tmp_path):
    QApplication.instance() or QApplication([])
    data = tmp_path / "library"
    write_settings(data, {"model_setup": "done", "model": BASE})
    install(data / "models", BASE)
    owner = LectureWindow(data)
    try:
        owner.finish_model_setup()  # As Stop download does.
        install(owner.model_root, PARAKEET)
        owner.manage_models()
        owner.setup_dialog.installed(PARAKEET)  # A later manual download.
        assert owner.model.currentData() == BASE
    finally:
        owner.setup_dialog.close()
        owner.close()


def record_loads(owner):
    """The model selections the window asks the model process for, without a process."""
    loads = []

    def load(selection, *, force=False):
        loads.append(selection)

    owner.worker.load = load
    owner.worker.restart = lambda between=None: pytest.fail("the worker was restarted")
    return loads


def text_models(selection) -> list[str]:
    return [item["model"] for item in selection if item["kind"] == "cleanup"]


def test_ai_off_skips_downloading_and_loading_and_survives_a_restart(window, monkeypatch):
    import json

    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    loads = record_loads(owner)
    owner.ai_action.trigger()  # Off: the AI model is not installed, so nothing to ask.
    assert not owner.ai_enabled
    assert json.loads(owner.settings_path.read_text())["ai_features"] == "off"
    calls = []
    fake_downloads(monkeypatch, calls)
    owner.first_launch()
    wait(app, lambda: owner.setup_dialog.task is None)
    assert calls == [PARAKEET]  # Setup downloads speech only.
    assert owner.model_setup_done
    install(owner.model_root, DEFAULT_MODEL)  # Even with the AI model here.
    owner._buttons()
    assert not owner.cleanup_available and choice(owner.cleanup_style) == "off"
    assert not owner.cleanup_hint.isVisibleTo(owner)  # Off by choice: no nagging.
    owner._preload_now()
    assert loads and not text_models(loads[-1])
    owner.setup_dialog.close()
    owner.close()
    reopened = LectureWindow(owner.store.data_dir)
    try:
        assert not reopened.ai_enabled and not reopened.ai_action.isChecked()
        reopened.manage_models()
        assert not reopened.setup_dialog.ai_switch.isChecked()
        assert not reopened.setup_dialog.checked()  # Nothing queued for download.
        assert not text_models(reopened.model_selection())
        assert not reopened.summary_action.isEnabled()
    finally:
        reopened.close()


def test_model_repair_after_bad_size_or_worker_hash_failure(window, monkeypatch):
    from audio_transcriber.acquisition import MANIFEST
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    install(owner.model_root, PARAKEET, DEFAULT_MODEL)
    file = owner.model_root / DEFAULT_MODEL / MANIFEST[DEFAULT_MODEL].files[0].name
    file.write_bytes(b"wrong size")
    owner.manage_models()
    dialog = owner.setup_dialog
    item = dialog.model_item(DEFAULT_MODEL)
    assert "Needs repair" in item.text() and not owner.cleanup_available
    file.write_bytes(b"")
    dialog.refresh()
    assert "Files present" in item.text()
    owner._model_status(
        f"Could not load {DEFAULT_MODEL}: {DEFAULT_MODEL} fails its integrity check"
    )
    assert "Needs repair" in item.text() and not owner.cleanup_available
    calls = []
    fake_downloads(monkeypatch, calls)
    dialog.download_now(DEFAULT_MODEL)
    wait(app, lambda: dialog.task is None)
    assert calls == [DEFAULT_MODEL]
    assert owner.cleanup_available and "Files present" in item.text()


def test_startup_without_the_ai_model_loads_no_ai(window):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    _, owner = window
    install(owner.model_root, PARAKEET)
    owner.model.setCurrentIndex(owner.model.findData(PARAKEET))
    assert owner.ai_enabled and not owner.cleanup_available
    assert [item["model"] for item in owner.model_selection()] == [PARAKEET]
    install(owner.model_root, DEFAULT_MODEL)
    owner.enable_ai_defaults()
    assert text_models(owner.model_selection()) == [DEFAULT_MODEL]  # The check works.


def test_turning_ai_off_releases_the_model_without_restarting(window):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    _, owner = window
    install(owner.model_root, PARAKEET, DEFAULT_MODEL)
    owner.enable_ai_defaults()
    loads = record_loads(owner)
    owner._preload_now()
    assert text_models(loads[-1]) == [DEFAULT_MODEL]
    owner.set_ai_enabled(False)
    owner._preload_now()
    assert not text_models(loads[-1])  # Released in the same process (no restart).
    assert "stay readable" in owner.status.text()


def test_turning_ai_on_without_the_model_offers_its_download(window, monkeypatch):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    install(owner.model_root, PARAKEET)
    owner.set_ai_enabled(False)
    asked = []
    monkeypatch.setattr(owner, "confirm_ai_download", lambda: asked.append(1) or False)
    owner.ai_action.trigger()
    assert asked and not owner.ai_enabled and not owner.ai_action.isChecked()
    assert "4.2 GB" in owner.ai_model_size()
    calls = []
    fake_downloads(monkeypatch, calls)
    monkeypatch.setattr(owner, "confirm_ai_download", lambda: True)
    owner.ai_action.trigger()
    wait(app, lambda: owner.setup_dialog.task is None)
    assert calls == [DEFAULT_MODEL]
    assert owner.ai_enabled and owner.cleanup_available
    assert choice(owner.cleanup_style) == "medium"
    owner.setup_dialog.close()


def test_an_explicit_off_is_kept_when_the_ai_model_finishes_downloading(window, monkeypatch):
    import threading

    from audio_transcriber.acquisition import MANIFEST, DownloadInterrupted
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    app, owner = window
    record_loads(owner)
    started, release = threading.Event(), threading.Event()
    calls = []

    def download(model_id, root, *, progress, cancelled, checking=None):
        calls.append(model_id)
        started.set()
        while not release.is_set():
            if cancelled():
                raise DownloadInterrupted("stopped")
            time.sleep(0.01)
        folder = root / model_id
        folder.mkdir(parents=True, exist_ok=True)
        for entry in MANIFEST[model_id].files:
            (folder / entry.name).touch()
        return folder

    monkeypatch.setattr("audio_transcriber.desktop_setup.download_model", download)
    owner.first_launch()  # Parakeet, then the AI model.
    dialog = owner.setup_dialog
    assert dialog.downloading(DEFAULT_MODEL)
    started.wait(5)
    owner.set_ai_enabled(False)  # While Parakeet downloads: the AI model is skipped.
    assert not dialog.downloading(DEFAULT_MODEL)
    release.set()
    wait(app, lambda: dialog.task is None)
    assert calls == [PARAKEET]
    assert not owner.model_installed(DEFAULT_MODEL)
    # Downloading it by hand while AI is off installs it but leaves AI off.
    dialog.download_now(DEFAULT_MODEL)
    wait(app, lambda: dialog.task is None)
    assert owner.model_installed(DEFAULT_MODEL)
    assert not owner.ai_enabled and not owner.cleanup_available
    assert choice(owner.cleanup_style) == "off"
    assert owner.format_style.currentData() == "off"
    dialog.close()


def test_stopping_the_ai_model_mid_download_when_ai_is_turned_off(window, monkeypatch):
    import threading

    from audio_transcriber.acquisition import DownloadInterrupted

    app, owner = window
    install(owner.model_root, PARAKEET)
    record_loads(owner)
    started = threading.Event()

    def download(model_id, root, *, progress, cancelled, checking=None):
        started.set()
        deadline = time.monotonic() + 10
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise DownloadInterrupted("stopped")

    monkeypatch.setattr("audio_transcriber.desktop_setup.download_model", download)
    owner.first_launch()
    started.wait(5)
    owner.set_ai_enabled(False)
    dialog = owner.setup_dialog
    wait(app, lambda: dialog.task is None)
    assert "AI features are off" in dialog.status.text()
    assert "did not finish" not in owner.status.text()
    dialog.close()


def test_uninstall_removes_the_model_and_its_cache_and_waits_for_work(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from audio_transcriber.ai_cleanup import DEFAULT_MODEL
    from audio_transcriber.desktop_storage import ai_cache_locations

    app, owner = window
    install(owner.model_root, PARAKEET, DEFAULT_MODEL)
    owner.enable_ai_defaults()
    partial = owner.model_root / f".partial-{DEFAULT_MODEL}-0123456789abcdef"
    partial.mkdir()
    (partial / "piece").write_bytes(b"y" * 100)
    for cache in ai_cache_locations(owner.store):
        cache.mkdir(parents=True)
        blob = cache / "model.blob"
        blob.write_bytes(b"cache")
        blob.chmod(0o444)  # OpenVINO writes read-only files.
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    asked = []

    def question(*args):
        asked.append(args[2])
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    restarts = []
    owner.worker.restart = lambda between=None: restarts.append(between) or True
    # Refused while a job runs or a model downloads.
    owner._job_active = True
    owner.uninstall_ai_model()
    owner._job_active = False
    owner.manage_models()
    dialog = owner.setup_dialog

    class Running:
        pass

    dialog.task = Running()
    owner.uninstall_ai_model()
    dialog.refresh_ai()
    assert not dialog.uninstall_ai.isEnabled()
    dialog.task = None
    assert len(told) == 2 and not asked and not restarts
    assert owner.model_installed(DEFAULT_MODEL)
    # Parakeet can never be removed here.
    dialog.models.setCurrentItem(dialog.model_item(PARAKEET))
    assert not dialog.remove.isEnabled()
    dialog.models.setCurrentItem(dialog.model_item(DEFAULT_MODEL))
    assert dialog.remove.isEnabled() and dialog.uninstall_ai.isEnabled()
    dialog.uninstall_ai.click()
    assert asked and "frees" in asked[0]
    assert not owner.ai_enabled and not dialog.ai_switch.isChecked()
    # The model process restarts; the files go once the old one has exited.
    [between] = restarts
    assert owner.model_installed(DEFAULT_MODEL)
    assert not text_models(owner.worker.selection)
    between()
    assert not (owner.model_root / DEFAULT_MODEL).exists() and not partial.exists()
    assert not any(cache.exists() for cache in ai_cache_locations(owner.store))
    assert owner.model_installed(PARAKEET)
    assert "Uninstalled the AI model and freed" in owner.status.text()
    assert not dialog.uninstall_ai.isEnabled()
    dialog.close()


def test_optional_speech_models_can_be_removed_unless_selected(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    _, owner = window
    install(owner.model_root, PARAKEET, SMALL)
    owner.model.setCurrentIndex(owner.model.findData(SMALL))
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    owner.manage_models()
    dialog = owner.setup_dialog
    dialog.models.setCurrentItem(dialog.model_item(SMALL))
    dialog.remove.click()
    assert told and "selected" in told[0]
    assert owner.model_installed(SMALL)
    owner.model.setCurrentIndex(owner.model.findData(PARAKEET))
    dialog.remove.click()
    assert not (owner.model_root / SMALL).exists()
    assert "freed" in dialog.status.text()
    assert not dialog.remove.isEnabled()  # Nothing left to remove for Small.
    dialog.close()


def test_uninstall_waits_for_a_background_step_to_stop(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    _, owner = window
    install(owner.model_root, PARAKEET, DEFAULT_MODEL)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: pytest.fail(a[2]))
    restarts = []
    owner.worker.restart = lambda between=None: restarts.append(between) or True
    owner.bg_job = ("lecture", ["format", "lecture", "--style", "mixed"])
    owner.uninstall_ai_model()
    assert not owner.ai_enabled and not restarts
    assert "background work stops" in owner.status.text()
    owner.bg_job = None  # As when the paused step reports back (_bg_done).
    owner._remove_ai_model()
    [between] = restarts
    between()
    assert not owner.model_installed(DEFAULT_MODEL)
