"""Exercise the Qt workflow with real child processes; Qt remains optional."""

from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox  # noqa: E402

from audio_transcriber.desktop_editing import RevisionHistoryDialog, SegmentEditDialog  # noqa: E402
from audio_transcriber.desktop_player import LecturePlayer, clock  # noqa: E402
from audio_transcriber.desktop_setup import choice, select  # noqa: E402
from audio_transcriber.desktop_ui import (  # noqa: E402
    CPU_FALLBACK_NOTE,
    LectureWindow,
    PausedAIJob,
)
from audio_transcriber.editing import revision_history  # noqa: E402
from audio_transcriber.models import Segment  # noqa: E402
from audio_transcriber.storage import lecture_job, sha256_file  # noqa: E402

pytestmark = pytest.mark.usefixtures("tiny_desktop_models")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "models").mkdir()
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    # The mock is a test fixture, never offered in the production model selector.
    result.model.addItem("Test fixture", "mock")
    result.model.setCurrentIndex(result.model.findData("mock"))
    select(result.cleanup_style, "off")
    result.format_style.setCurrentIndex(result.format_style.findData("off"))
    result.background_enabled = False  # Tests that need background versions turn it on.
    yield result
    if result.busy:
        result.pause()
        wait_finished(app, result)
    result.close()


def test_browser_import_lists_equal_length_recordings_before_download(app, tmp_path, monkeypatch):
    from audio_transcriber.desktop_link_import import LinkImportDialog
    from audio_transcriber.link_import import Candidate, ProbeResult, RequestHeaders

    monkeypatch.setattr(LinkImportDialog, "_start_direct", lambda self: None)
    dialog = LinkImportDialog(None, "https://example.edu", "ffmpeg", tmp_path)
    started = []
    monkeypatch.setattr(dialog, "_download", started.append)
    for name in ("first", "second"):
        dialog._usable(
            Candidate(f"https://example.edu/{name}.mp4", "media", RequestHeaders()),
            ProbeResult(3600, name),
        )
    assert dialog.list.count() == 2
    assert started == []
    dialog.list.setCurrentRow(1)
    dialog.confirm()
    assert [entry.title for entry in started] == ["second"]
    dialog.reject()


def test_browser_import_groups_known_variants_and_keeps_full_recording(app, tmp_path, monkeypatch):
    from audio_transcriber.desktop_link_import import LinkImportDialog
    from audio_transcriber.link_import import Candidate, ProbeResult, RequestHeaders

    monkeypatch.setattr(LinkImportDialog, "_start_direct", lambda self: None)
    dialog = LinkImportDialog(None, "https://example.edu", "ffmpeg", tmp_path)
    original = Candidate(
        "https://cdnapisec.kaltura.com/p/1/sp/100/playManifest/entryId/1_abc/master.m3u8",
        "manifest",
        RequestHeaders(),
    )
    variant = Candidate(
        "https://cfvod.kaltura.com/hls/p/1/sp/100/serveFlavor/entryId/1_abc/master.m3u8",
        "manifest",
        RequestHeaders(),
    )
    entry = dialog._usable(original, ProbeResult(3600, "Lecture"))
    assert dialog._usable(variant, ProbeResult(1800, "Lecture")) is entry
    assert entry.candidate == original
    assert dialog._usable(variant, ProbeResult(3600, "Lecture")) is entry
    assert entry.candidate == variant
    assert dialog.list.count() == 1
    dialog.reject()


def test_link_browser_defaults_to_chrome_and_persists_edge(window):
    from audio_transcriber.link_import import LINK_BROWSERS

    assert window._selected_link_browser() == LINK_BROWSERS["chrome"]
    settings = window.menuBar().findChildren(QMenu)
    browser_menu = next(
        menu for menu in settings if menu.title().startswith("Browser for link imports")
    )
    edge_action = next(action for action in browser_menu.actions() if action.data() == "edge")
    edge_action.trigger()
    assert window._selected_link_browser() == LINK_BROWSERS["edge"]
    window._save_settings()
    reopened = LectureWindow(window.store.data_dir, window.model_root)
    assert reopened._selected_link_browser() == LINK_BROWSERS["edge"]
    reopened.restore_recommended()
    assert reopened._selected_link_browser() == LINK_BROWSERS["chrome"]
    reopened.close()


def test_reset_link_browser_sign_in_clears_only_selected_profile(window, monkeypatch):
    from audio_transcriber.link_import import LINK_BROWSERS

    profiles = {
        key: window.store.data_dir / browser.profile_folder
        for key, browser in LINK_BROWSERS.items()
    }
    for folder in profiles.values():
        folder.mkdir(parents=True)
        (folder / "fixture").touch()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    window.reset_browser_sign_in()
    assert not profiles["chrome"].exists()
    assert (profiles["edge"] / "fixture").is_file()


def test_clear_cache_preserves_models_and_pending_downloads(window):
    from audio_transcriber.desktop_storage import StorageDialog, ai_cache_locations
    from audio_transcriber.link_import import new_link_folder

    for cache in ai_cache_locations(window.store):
        cache.mkdir(parents=True)
        file = cache / "model.blob"
        file.write_bytes(b"cache")
        file.chmod(0o444)
    model = window.model_root / "model.bin"
    model.write_bytes(b"weights")
    pending = new_link_folder(window.store.data_dir) / "lecture.m4a"
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"recording")
    dialog = StorageDialog(window.store, window.model_root, window.clear_ai_cache, window)
    assert dialog.cache_size == 10
    window.clear_ai_cache()
    dialog.refresh()
    assert dialog.cache_size == 0
    assert model.exists() and pending.exists()


def test_imports_keep_only_audio_unless_video_is_kept(window, three_second_wav, monkeypatch):
    started = []
    monkeypatch.setattr(window, "_start", started.append)
    window.start_import(three_second_wav)
    window.keep_video_action.setChecked(True)
    window.start_import(three_second_wav)
    assert "--audio-only" in started[0] and "--audio-only" not in started[1]
    saved = json.loads(window.settings_path.read_text(encoding="utf-8"))
    assert saved["keep_video"] == "on"


def test_storage_dialog_frees_temporary_audio_and_browser_cache(window, tmp_path):
    from audio_transcriber.desktop_storage import StorageDialog
    from audio_transcriber.models import Session

    video = tmp_path / "talk.mp4"
    video.write_bytes(b"v" * 1000)
    for name, status in (("paused", "interrupted"), ("active", "interrupted")):
        window.store.create_imported_session(Session(name, name, status, video.name), video)
        (window.store.work_dir(name) / "normalized.wav").write_bytes(b"w" * 100)
    cache = window.store.data_dir / "browser-profile" / "Default" / "Cache" / "data_1"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"c" * 10)
    cookies = cache.parents[1] / "Network" / "Cookies"
    cookies.parent.mkdir()
    cookies.write_bytes(b"signed in")
    dialog = StorageDialog(
        window.store, window.model_root, window.clear_ai_cache, window, in_use=lambda: {"active"}
    )
    assert (dialog.work_size, dialog.browser_cache_size) == (100, 10)
    dialog.clear_work()
    dialog.clear_browser_cache()
    assert (dialog.work_size, dialog.browser_cache_size) == (0, 0)
    assert (window.store.lectures / "active" / "work" / "normalized.wav").exists()
    assert cookies.exists() and not cache.exists()


def install_cleanup_placeholder(window):
    """Present the cleanup model's file names; contents are not valid model weights."""
    from audio_transcriber.acquisition import MANIFEST
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    folder = window.model_root / DEFAULT_MODEL
    folder.mkdir(parents=True, exist_ok=True)
    for entry in MANIFEST[DEFAULT_MODEL].files:
        (folder / entry.name).touch()
    window._buttons()
    return folder


def use_fixture_model(monkeypatch, window, tmp_path, fixture):
    """Run the app's model process with `fixture` (a class named Fixture) as the text model."""
    import sys

    worker = tmp_path / "fixture-worker.py"
    worker.write_text(
        "import sys\nimport audio_transcriber.cli as cli\n"
        + fixture
        + "\ncli.make_model = lambda *args: Fixture()\n"
        + "raise SystemExit(cli.main(sys.argv[1:]))\n"
    )
    monkeypatch.setattr(
        "audio_transcriber.desktop_worker.worker_command",
        lambda args: (sys.executable, [str(worker), *args]),
    )
    window.worker.stop()  # The next request starts the process with the fixture.


def wait_finished(app, window):
    deadline = time.monotonic() + 30
    while window.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert not window.busy, window.output


def wait_seekable(app, player):
    deadline = time.monotonic() + 10
    while not player.player.isSeekable() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert player.player.isSeekable(), player.message.text()


def test_player_local_media_seek_clamp_and_no_reload(app, three_second_wav):
    player = LecturePlayer()
    player.audio.setMuted(True)
    player.load(three_second_wav)
    wait_seekable(app, player)
    assert 2900 <= player.player.duration() <= 3100
    player.seek(1.2)
    assert player.player.position() == 1200
    player.load(three_second_wav)
    assert player.player.position() == 1200
    player.seek(-1)
    assert player.player.position() == 0
    player.seek(100)
    assert player.player.position() == player.player.duration()
    player.load(None)
    assert not player.play_button.isEnabled()
    assert clock(3_661_999) == "01:01:01"
    player.close()


def test_slider_keyboard_and_accessibility_value_seek(app, three_second_wav):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    player = LecturePlayer()
    player.audio.setMuted(True)
    player.load(three_second_wav)
    wait_seekable(app, player)
    # Accessibility providers change the slider value without dragging it.
    player.slider.setValue(1200)
    assert player.player.position() == 1200
    QTest.keyClick(player.slider, Qt.Key.Key_Right)
    assert player.player.position() == 1200 + player.slider.singleStep()
    player.close()


def test_transcript_seek_uses_preserved_source(app, window, three_second_wav, monkeypatch):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    wait_seekable(app, window.player)
    session = next(iter(window.sessions.values()))
    assert window.player.source == window.store.source_copy(session.id).resolve()
    recorded = []
    monkeypatch.setattr(window.player, "seek", recorded.append)
    window.seek_selected_segment()
    assert recorded == [window.segment_starts[0]]
    source = window.player.source
    window.layer.setCurrentText("Balanced")
    assert window.player.source == source


def test_import_search_layers_export_and_reopen(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    window.start_import(three_second_wav)
    assert window.busy
    assert not window.import_button.isEnabled()
    wait_finished(app, window)
    assert len(window.sessions) == 1
    session = next(iter(window.sessions.values()))
    assert session.status == "ready", window.status.text()
    assert window.transcript.toPlainText()
    window.layer.setCurrentText("Balanced")
    text = window.transcript.toPlainText()
    window.search.setText(text.split()[-1])
    window.find_text()
    assert window.transcript.textCursor().hasSelection()
    destination = tmp_path / "lecture.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(destination), ""))
    select(window.export_format, "json")
    window.choose_export()
    assert '"layer": "balanced"' in destination.read_text()
    reopened = LectureWindow(window.store.data_dir)
    assert len(reopened.sessions) == 1
    assert reopened.model_root == window.model_root
    reopened.library.setCurrentRow(0)
    assert reopened.transcript.toPlainText()
    reopened.close()


def test_pause_and_resume_in_child_process(app, window, three_second_wav):
    window.start_import(three_second_wav)
    window.pause()
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    assert session.status == "interrupted", window.status.text()
    assert window.store.checkpoint_path(session.id).exists()
    assert window.resume_button.isEnabled()
    assert not window.resume_button.isHidden()
    assert window.pause_button.isHidden()  # Nothing is running.
    assert window.status_label(session) == "Paused"
    assert window.progress.maximum() > 0
    window.resume_selected()
    wait_finished(app, window)
    session = window.store.load_session(session.id)
    assert session.status == "ready", window.status.text()
    assert not window.store.checkpoint_path(session.id).exists()
    assert window.transcript.toPlainText()


def test_close_waits_for_safe_pause(app, window, three_second_wav):
    window.show()
    window.start_import(three_second_wav)
    window.close()
    assert window.closing
    wait_finished(app, window)
    assert not window.isVisible()
    assert next(iter(window.sessions.values())).status == "interrupted"


def test_invalid_model_does_not_start(app, window, three_second_wav):
    window.model.setCurrentIndex(0)
    window.start_import(three_second_wav)
    assert not window.busy
    assert "No speech model is ready" in window.status.text()
    window.model.setCurrentIndex(1)
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert "failed" in window.status.text()
    assert not window.sessions
    assert window.import_button.isEnabled()
    assert window.resume_button.isEnabled() and window.resume_button.text() == "Retry"
    select(window.model, "mock")
    window.resume_button.click()
    wait_finished(app, window)
    assert len(window.sessions) == 1 and next(iter(window.sessions.values())).status == "ready"


def test_bad_metadata_and_settings_are_visible(app, tmp_path):
    root = tmp_path / "library"
    folder = root / "lectures" / "broken"
    folder.mkdir(parents=True)
    (folder / "session.json").write_text("[]")
    (root / "desktop-settings.json").write_text("[]")
    result = LectureWindow(root)
    assert "Skipped 1" in result.status.text()
    assert not result.sessions
    assert (folder / "session.json").read_text() == "[]"
    result.close()


def test_missing_saved_locations_fall_back_and_defaults_are_not_saved(app, tmp_path):
    import json

    root = tmp_path / "library"
    root.mkdir()
    settings = root / "desktop-settings.json"
    settings.write_text(
        json.dumps(
            {
                "model_root": str(tmp_path / "other-pc" / "models"),
                "ffmpeg": str(tmp_path / "other-pc" / "ffmpeg.exe"),
                "device": "GPU",
            }
        )
    )
    result = LectureWindow(root)
    assert result.model_root == (root / "models").resolve()
    assert "saved model folder was not found" in result.status.text()
    assert "other-pc" not in result.ffmpeg
    assert choice(result.device) == "GPU"
    result._save_settings()
    saved = json.loads(settings.read_text())
    assert "model_root" not in saved and "ffmpeg" not in saved
    assert saved["device"] == "GPU"
    result.close()


def test_chosen_locations_are_saved(app, tmp_path, monkeypatch):
    import json

    decoder = tmp_path / "tools" / "ffmpeg.exe"
    decoder.parent.mkdir()
    decoder.touch()
    models = tmp_path / "shared-models"
    models.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(models))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(decoder), ""))
    result = LectureWindow(tmp_path / "library")
    result.choose_models()
    result.choose_ffmpeg()
    result._save_settings()
    result.close()
    saved = json.loads((tmp_path / "library" / "desktop-settings.json").read_text())
    assert saved["model_root"] == str(models.resolve())
    assert saved["ffmpeg"] == str(decoder)
    reopened = LectureWindow(tmp_path / "library")
    assert reopened.model_root == models.resolve()
    assert reopened.ffmpeg == str(decoder.resolve())
    reopened.close()


def test_gui_edit_save_reopen_history_and_export(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    raw = window.store.session_dir(session_id) / "raw-transcript.json"
    raw_hash = sha256_file(raw)

    def edit_dialog(dialog):
        dialog.text.setPlainText("Manual correction for the GUI test.")
        dialog.uncertain.setChecked(True)
        dialog.save()
        return dialog.result()

    monkeypatch.setattr(SegmentEditDialog, "exec", edit_dialog)
    window.edit_selected_segment()
    assert window.layer.currentText() == "Edited"
    assert "Edited by user" in window.details.text()
    assert "Manual correction" in window.transcript.toPlainText()
    assert "[unclear]" in window.transcript.toPlainText()
    assert sha256_file(raw) == raw_hash
    window.layer.setCurrentText("Raw")
    assert not window.edit_button.isEnabled()
    window.layer.setCurrentText("Edited")
    assert window.edit_button.isEnabled()
    history = RevisionHistoryDialog(revision_history(window.store, session_id))
    assert history.preview.isReadOnly()
    assert "Manual correction" in history.preview.toPlainText()
    history.close()
    reopened = LectureWindow(window.store.data_dir)
    reopened.library.setCurrentRow(0)
    reopened.layer.setCurrentText("Edited")
    assert "Manual correction" in reopened.transcript.toPlainText()
    destination = tmp_path / "edited.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    select(reopened.export_format, "json")
    reopened.choose_export()
    assert '"edit_provenance"' in destination.read_text()
    reopened.close()


def test_edit_dialog_keeps_draft_when_save_fails(app):
    def failed_commit(text, uncertain):
        raise PermissionError("synthetic write denial")

    dialog = SegmentEditDialog(Segment(0, 1, "original"), failed_commit)
    dialog.show()
    dialog.text.setPlainText("Keep this unsaved draft")
    dialog.save()
    assert dialog.isVisible()
    assert dialog.saved is None
    assert dialog.text.toPlainText() == "Keep this unsaved draft"
    assert "not saved" in dialog.error.text()
    dialog.reject()


def test_desktop_ai_cleanup_worker_review_export_and_reopen(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL

    assert window.model.findData(DEFAULT_MODEL) == -1
    assert window.cleanup_model.findData(DEFAULT_MODEL) >= 0
    window.mode_buttons["dictation"].click()
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    before = sha256_file(window.store.session_dir(session.id) / "raw-transcript.json")
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    def generate(self, text, mode, style):
        assert (mode, style) == ('dictation', 'medium')
        return text.capitalize()+'.'
""",
    )
    placeholder = install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.cleanup_device, "NPU")
    window.start_cleanup()
    assert window.busy
    wait_finished(app, window)
    assert window.layer.currentText() == "AI cleanup"
    # Each block starts with a link that plays its passage.
    assert window.transcript.toPlainText() == "▶ 0:00 Synthetic transcript."
    assert not window.edit_button.isEnabled()
    assert not window.player.seek_button.isEnabled()
    assert window.export_button.isEnabled()
    assert before == sha256_file(window.store.session_dir(session.id) / "raw-transcript.json")
    destination = tmp_path / "ai-export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(destination), ""))
    select(window.export_format, "json")
    window.choose_export()
    assert '"transformation"' in destination.read_text()
    import shutil

    shutil.rmtree(placeholder)
    reopened = LectureWindow(window.store.data_dir)
    assert reopened.cleanup_mode.currentData() == "dictation"
    # Missing cleanup weights disable AI on reopen without losing the saved choice.
    assert choice(reopened.cleanup_style) == "off"
    assert choice(reopened.cleanup_device) == "NPU"
    reopened.library.setCurrentRow(0)
    reopened.layer.setCurrentText("AI cleanup")
    assert reopened.transcript.toPlainText() == "▶ 0:00 Synthetic transcript."
    reopened.close()


def test_ai_controls_require_the_cleanup_model(app, window, three_second_wav):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    mixed = window.format_style.model().item(window.format_style.findData("mixed"))
    select(window.cleanup_style, "light")
    assert choice(window.cleanup_style) == "off"
    assert not window.cleanup_style.isEnabled()
    assert not window.summary_action.isEnabled()
    assert not window.cleanup_action.isEnabled()
    assert not mixed.isEnabled()
    assert window.cleanup_hint.isVisibleTo(window)
    install_cleanup_placeholder(window)
    assert window.cleanup_style.isEnabled()
    assert window.summary_action.isEnabled()
    assert mixed.isEnabled()
    assert not window.cleanup_hint.isVisibleTo(window)


def test_choosing_a_model_folder_updates_ai_controls(app, window, tmp_path, monkeypatch):
    other = LectureWindow(tmp_path / "other-library", tmp_path / "other-models")
    install_cleanup_placeholder(other)
    other.close()
    assert window.cleanup_hint.isVisibleTo(window)
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path / "other-models")
    )
    window.choose_models()
    assert not window.cleanup_hint.isVisibleTo(window)
    assert window.cleanup_style.isEnabled()


def test_automatic_cleanup_failure_preserves_raw(app, window, three_second_wav):
    install_cleanup_placeholder(window)  # Present but unusable: the worker rejects it.
    select(window.cleanup_style, "light")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    assert session.status == "ready"
    assert window.status.text().startswith("AI cleanup failed.")
    assert "damaged or incomplete" in window.status.text()
    assert "Manage models" in window.status.text()
    assert "\n" not in window.status.text()
    assert window.resume_button.text() == "Retry"
    assert window.layer.currentText() == "Raw"
    assert window.export_button.isEnabled()


def test_layer_menu_offers_only_existing_versions(app, window, three_second_wav):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    items = window.layer.model()
    enabled = {
        window.layer.itemText(row): items.item(row).isEnabled()
        for row in range(window.layer.count())
    }
    assert enabled == {
        "Raw": True,
        "Balanced": True,
        "Edited": False,
        "AI cleanup": False,
        "Formatted": False,
        "Summary": False,
    }
    window.layer.setCurrentText("Edited")
    assert window.layer.currentText() == "Raw"
    assert "Could not read" not in window.transcript.toPlainText()
    assert "synthetic transcript" in window.transcript.toPlainText()


def test_cleanup_defaults_and_off_persist(app, tmp_path):
    window = LectureWindow(tmp_path / "library")
    assert choice(window.cleanup_style) == "off"
    assert choice(window.cleanup_device) == "AUTO"
    assert choice(window.device) == "CPU"
    assert window.format_style.currentData() == "off"
    window.open_dictation()
    assert choice(window.dictation_window.cleanup) == "off"
    window.dictation_window.close()
    select(window.cleanup_style, "off")
    window.format_style.setCurrentIndex(window.format_style.findData("off"))
    select(window.device, "GPU")
    window._save_settings()
    window.close()
    reopened = LectureWindow(tmp_path / "library")
    assert choice(reopened.cleanup_style) == "off"
    assert choice(reopened.device) == "GPU"
    assert reopened.format_style.currentData() == "off"
    reopened.close()


def test_desktop_summary_keeps_ai_and_disallows_subtitles(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    def generate(self, text, mode, style):
        return '- Synthetic transcript.\\n- Another point has 42 samples.'
""",
    )
    install_cleanup_placeholder(window)
    assert window.summary_action in window.format_button.menu().actions()
    window.summary_action.trigger()
    wait_finished(app, window)
    assert window.layer.currentText() == "Summary"
    # A summary reads as prose: the model's list becomes sentences, with no play links.
    shown = window.transcript.toPlainText()
    assert shown == "Synthetic transcript. Another point has 42 samples. ⚠ check this number"
    assert window.transcript.document().lastBlock().textList() is None
    assert "Summary review needed." in window.details.text()
    assert window.status.text().startswith("Summary review needed.")
    assert window.summary_action.isEnabled()
    assert not window.edit_button.isEnabled()
    assert not window.player.seek_button.isEnabled()
    # Notes and summaries have no timing, so the Export menu offers no subtitles.
    assert not window.export_actions["srt"].isEnabled()
    assert window.export_actions["markdown"].isEnabled()
    assert window.export_button.isEnabled()
    assert window.store.load_transcript(session.id, "raw").text == "synthetic transcript"


def test_automatic_cleanup_success_after_import(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    device='CPU'
    def generate(self, text, mode, style):
        return text.capitalize()+'.'
""",
    )
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    assert window.layer.currentText() == "AI cleanup"
    assert window.transcript.toPlainText() == "▶ 0:00 Synthetic transcript."
    assert window.store.load_transcript(session.id, "ai").transformation["style"] == "medium"
    assert window.store.load_transcript(session.id, "raw").text == "synthetic transcript"
    # Turning cleanup off for new imports does not stop rerunning it on this lecture.
    select(window.cleanup_style, "off")
    assert window.cleanup_action.isEnabled()
    assert window.summary_action.isEnabled()


def test_cleanup_progress_names_each_stage_and_keeps_cleanup_when_summary_fails(
    app, window, three_second_wav
):
    from PySide6.QtCore import QProcess

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    window.job_kind, window.active_id, window.stop_file = "cleanup", session.id, None
    window.job_arguments = [
        "cleanup",
        session.id,
        "--model",
        window.cleanup_model.currentData(),
        "--formatting",
        "mixed",
        "--summary",
        "on",
    ]
    window.cleanup_written, window.ai_stage = False, ""
    stages = []
    for line in (
        "work_stage: cleanup\ncleanup_blocks: 1/4",
        "AI cleanup ready: x\nwork_stage: format\nformat_blocks: 2/5",
        "work_stage: summarize\nsummary_blocks: 1/3",
    ):
        window._read_output(line + "\n")
        stages.append(window.progress.format())
    assert stages == ["Cleaning up: 1 / 4", "Formatting: 2 / 5", "Writing summary: 1 / 3"]
    assert window.status.text().startswith("Writing summary…")
    window.output += "AI cleanup is ready. The summary failed: model stopped\n"
    window.format_style.setCurrentIndex(window.format_style.findData("off"))
    window._finished(1, QProcess.ExitStatus.NormalExit)
    assert window.status.text().startswith("Summary failed. model stopped.")
    assert "press Retry" in window.status.text()
    marker = window.store.session_dir(session.id) / "pending-ai.json"
    failed = PausedAIJob.read(marker, session.id)
    assert failed.arguments[:2] == ["summarize", session.id]
    assert failed.failure == "model stopped"


def test_ai_job_on_the_cpu_after_a_gpu_failure_says_so(window):
    window.job_kind, window.stop_file, window.ai_stage = "cleanup", None, ""
    window.job_on_cpu = False
    window._read_output("cleanup_fallback: GPU failed: RuntimeError: block size\n")
    assert window.status.text().endswith(CPU_FALLBACK_NOTE)
    # The note stays as later stages replace the status line.
    window._read_output("work_stage: format\n")
    assert window.status.text().startswith("Formatting…")
    assert window.status.text().endswith(CPU_FALLBACK_NOTE)

    window.bg_job, window.bg_on_cpu = ("lecture", ["format"]), False
    window._bg_read("work_stage: format\ncleanup_fallback: GPU failed\n")
    assert window.background_label.text().endswith("on the CPU, slower")
    window.bg_job = None
    window._update_background_label()
    assert "CPU" not in window.background_label.text()


def test_job_stays_busy_until_completion_is_handled(app, window, three_second_wav):
    # Hold completion delivery to exercise a finished job before the UI updates.
    held = []
    window._job_done = lambda code, crashed: held.append((code, crashed))
    try:
        window.start_import(three_second_wav)
        deadline = time.monotonic() + 30
        while not held and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert held == [(0, False)], window.output
        assert window.busy
        assert not window.import_button.isEnabled()
    finally:
        del window._job_done
        window._job_done(*(held[0] if held else (1, True)))
    assert not window.busy
    assert window.import_button.isEnabled()
    assert window.layer.currentText() == "Raw"
    assert "synthetic transcript" in window.transcript.toPlainText()


def test_pause_at_speech_completion_does_not_start_cleanup(app, window, three_second_wav):
    from PySide6.QtCore import QProcess

    window.start_import(three_second_wav)
    wait_finished(app, window)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    assert choice(window.cleanup_style) == "light"
    window.job_kind = "transcription"
    window.stop_file = window.store.data_dir / "jobs" / "pause-before-finished.stop"
    window.stop_file.touch()
    window._finished(0, QProcess.ExitStatus.NormalExit)
    assert not window.busy
    session = next(iter(window.sessions.values()))
    assert not (window.store.session_dir(session.id) / "ai-transcript.json").exists()
    assert window.paused_jobs[session.id].arguments[0] == "cleanup"
    assert window.resume_button.text() == "Resume"


def test_automatic_prose_formatting_with_cleanup_off(app, window, three_second_wav):
    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    assert window.layer.currentText() == "Formatted"
    # Each notes block starts with a link that plays its passage.
    assert window.transcript.toPlainText() == "▶ 0:00\nsynthetic transcript"
    assert (
        window.store.load_transcript(session.id, "formatted").transformation["source_layer"]
        == "raw"
    )
    assert not window.edit_button.isEnabled()
    assert not window.player.seek_button.isEnabled()
    # Notes and summaries have no timing, so the Export menu offers no subtitles.
    assert not window.export_actions["srt"].isEnabled()
    assert window.export_actions["markdown"].isEnabled()
    assert window.export_button.isEnabled()


def test_desktop_cleanup_then_format_and_rerun_keep_sources(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    device='CPU'
    def generate(self, text, mode, style):
        if mode == 'format':
            return '- ' + text
        return text.capitalize()+'.'
""",
    )
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    window.format_style.setCurrentIndex(window.format_style.findData("mixed"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = next(iter(window.sessions.values()))
    output = window.store.load_transcript(session.id, "formatted")
    assert output.text == "- Synthetic transcript."
    assert output.transformation["source_layer"] == "ai"
    assert window.layer.currentText() == "Formatted"
    assert "Synthetic transcript." in window.transcript.toPlainText()
    directory = window.store.session_dir(session.id)
    hashes = {layer: sha256_file(directory / f"{layer}-transcript.json") for layer in ("raw", "ai")}
    window.layer.setCurrentText("AI cleanup")
    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_formatting()
    wait_finished(app, window)
    assert len(list((directory / "formatting-history").glob("*.json"))) == 2
    assert all(
        sha256_file(directory / f"{layer}-transcript.json") == digest
        for layer, digest in hashes.items()
    )


@pytest.fixture
def dictation(window):
    window.open_dictation()
    result = window.dictation_window
    result.model.setCurrentIndex(result.model.findData("mock"))
    select(result.cleanup, "off")
    yield result
    if result.busy:
        result.cancel()
        wait_finished(QApplication.instance(), result)
    result.close()


def test_dictation_controls_fit_and_scroll_on_a_short_window(app, dictation):
    from PySide6.QtWidgets import QScrollArea

    dictation.resize(600, 360)
    app.processEvents()
    scroll = dictation.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.verticalScrollBar().maximum() > 0
    assert scroll.horizontalScrollBar().maximum() == 0

    for control in (dictation.refresh_mics, dictation.hotkey_text, dictation.speech_key):
        assert control.height() >= control.sizeHint().height()

    scroll.ensureWidgetVisible(dictation.history_button)
    app.processEvents()
    viewport = scroll.viewport()
    assert viewport.rect().contains(
        dictation.history_button.mapTo(viewport, dictation.history_button.rect().center())
    )


def prepare_dictation(dictation, wav):
    import uuid
    from datetime import UTC, datetime

    dictation.ident = uuid.uuid4().hex
    dictation.job = dictation.root / "jobs" / dictation.ident
    dictation.job.mkdir(parents=True)
    dictation.created_at = datetime.now(UTC).isoformat()
    dictation.cancelled = False
    dictation._start_worker(wav)


@pytest.fixture
def feed_dictation(dictation, monkeypatch):
    """Feed native PCM through Qt's normal capture reader without a hardware microphone."""
    from PySide6.QtCore import QByteArray
    from PySide6.QtMultimedia import QAudioFormat

    dictation.microphone.addItem("Fixture microphone", b"fixture")
    dictation.microphone.setCurrentIndex(dictation.microphone.findData(b"fixture"))

    class Stream:
        data = b""

        def readAll(self):
            result = QByteArray(self.data)
            self.data = b""
            return result

    def start(device_id, path, failed):
        mic = dictation.mic
        assert device_id == b"fixture"
        mic.format.setSampleRate(16000)
        mic.format.setChannelCount(1)
        mic.format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        mic.stream = Stream()
        mic.file = path.open("wb")
        mic.bytes_written = 0
        mic.failure = ""
        mic.limit = 600 * 16000 * 2

    def feed(frames):
        dictation.mic.stream.data = b"\x00\x20" * frames
        dictation.mic._read(dictation._microphone_stopped)
        dictation._tick()

    monkeypatch.setattr(dictation.mic, "start", start)
    monkeypatch.setattr(dictation.cues, "begin", lambda: False)
    return feed


def wait_until(app, predicate):
    deadline = time.monotonic() + 15
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert predicate()


def test_live_dictation_speech_and_tail_finish_with_a_blocked_cleanup_preload(
    app, window, dictation, feed_dictation, tmp_path, monkeypatch
):
    entered, release = tmp_path / "cleanup-entered", tmp_path / "cleanup-release"
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        f"""
import time
from pathlib import Path
from audio_transcriber import resident

load = resident.load

def blocked_load(items):
    if not any(item["kind"] == "cleanup" for item in items):
        return load(items)
    Path({str(entered)!r}).touch()
    deadline = time.monotonic() + 25
    while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.01)

resident.load = blocked_load

class Fixture:
    device = "CPU"

    def generate(self, text, mode, style):
        return text
""",
    )
    install_cleanup_placeholder(window)
    select(dictation.cleanup, "light")
    dictation.start_recording(insert=False)
    try:
        window._preload_now()
        wait_until(app, entered.exists)
        feed_dictation(30 * 16000 + 3200)
        wait_until(app, lambda: dictation.live_take.index == 1)
        assert dictation.state == "recording"
        assert not release.exists()
        assert not dictation.history.records()
        assert not dictation.text.toPlainText()
        assert not list(dictation.store.lectures.glob("*"))

        feed_dictation(16000)
        dictation.stop_recording()
        wait_until(app, lambda: dictation.status.text().startswith("Cleaning the complete take"))
        assert not release.exists()
        assert not dictation.history.records()
        session_id = dictation._session_id()
        session = dictation.store.load_session(session_id)
        assert session.diagnostics["live_chunks_reused"] == 1
        assert session.diagnostics["source_duration_seconds"] == 31.2
        raw = dictation.store.load_transcript(session_id, "raw")
        assert raw.text == "synthetic transcript synthetic transcript"
        assert [segment.start for segment in raw.segments] == [0, 30]
    finally:
        release.touch()
    wait_finished(app, dictation)
    record = dictation.history.records()[0]
    assert record["status"] == "ready"
    assert record["cleanup"] == "light"
    assert record["session_id"] == session_id
    assert "synthetic transcript" in record["text"].lower()
    assert not list(dictation.job.glob("live-chunk-*.json"))


@pytest.mark.parametrize("lose_result", [False, True], ids=["restart", "missing-result"])
def test_live_dictation_recovers_after_worker_restart_or_missing_chunk(
    app, window, dictation, feed_dictation, lose_result
):
    dictation.start_recording(insert=False)
    feed_dictation(31 * 16000)
    wait_until(app, lambda: dictation.live_take.index == 1)
    speech = window.speech_worker
    original = speech.process.processId()
    if lose_result:
        dictation.live_take.chunks.path(0).unlink()
    else:
        speech.process.kill()
        wait_until(app, lambda: not speech.running)
    dictation.stop_recording()
    wait_finished(app, dictation)
    record = dictation.history.records()[0]
    assert record["status"] == "ready"
    assert record["raw"] == "synthetic transcript synthetic transcript"
    diag = dictation.store.load_session(record["session_id"]).diagnostics
    assert diag.get("live_chunks_reused", 0) == (0 if lose_result else 1)
    if not lose_result:
        assert speech.running and speech.process.processId() != original


def test_live_dictation_recovers_from_speech_model_load_failure(
    app, window, dictation, feed_dictation, tmp_path, monkeypatch
):
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
provider = cli.make_engine_provider
failed = False

def fail_live_model(*args):
    global failed
    if not failed:
        failed = True
        raise RuntimeError("speech model load failed")
    return provider(*args)

cli.make_engine_provider = fail_live_model
""",
    )
    dictation.start_recording(insert=False)
    feed_dictation(31 * 16000)
    wait_until(app, lambda: dictation.live_take.unavailable)
    assert not dictation.history.records()
    dictation.stop_recording()
    wait_finished(app, dictation)
    record = dictation.history.records()[0]
    assert record["status"] == "ready"
    assert record["raw"] == "synthetic transcript synthetic transcript"
    assert (dictation.job / "recording.wav").is_file()


def test_cancel_during_a_live_chunk_then_finish_a_short_take(
    app, window, dictation, feed_dictation, tmp_path, monkeypatch
):
    entered, release = tmp_path / "speech-entered", tmp_path / "speech-release"
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        f"""
import time
from pathlib import Path
from audio_transcriber import resident

run = resident.run

def slow_live(arguments):
    if "dictation-chunk" in arguments:
        Path({str(entered)!r}).touch()
        deadline = time.monotonic() + 25
        while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    return run(arguments)

resident.run = slow_live
""",
    )
    dictation.start_recording(insert=False)
    try:
        feed_dictation(31 * 16000)
        wait_until(app, entered.exists)
        old_take = dictation.live_take
        dictation.cancel()
        assert not dictation.busy
        assert old_take.chunks.stop_file.is_file()
        assert old_take.pcm.source.is_file()
        assert not dictation.history.records()

        dictation.start_recording(insert=False)
        feed_dictation(3 * 16000)
        assert dictation.live_take.index == 0
        dictation.stop_recording()
    finally:
        release.touch()
    wait_finished(app, dictation)
    assert not old_take.chunks.path(0).exists()
    (record,) = dictation.history.records()
    assert record["status"] == "ready"
    assert record["id"] != old_take.chunks.job.name
    assert record["raw"] == "synthetic transcript"
    diag = dictation.store.load_session(record["session_id"]).diagnostics
    assert len(diag["chunk_records"]) == 1
    assert "live_chunks_reused" not in diag


def test_live_dictation_restarts_if_speech_worker_dies_with_final_job_queued(
    app, window, dictation, feed_dictation, tmp_path, monkeypatch
):
    entered = tmp_path / "speech-entered"
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        f"""
import time
from pathlib import Path
from audio_transcriber import resident

run = resident.run

def slow_live(arguments):
    if "dictation-chunk" in arguments:
        Path({str(entered)!r}).touch()
        time.sleep(20)
    return run(arguments)

resident.run = slow_live
""",
    )
    speech = window.speech_worker
    dictation.start_recording(insert=False)
    try:
        feed_dictation(31 * 16000)
        wait_until(app, entered.exists)
        original = speech.process.processId()
        dictation.stop_recording()
        wait_until(
            app,
            lambda: any("transcribe" in entry.request.get("run", []) for entry in speech.pending),
        )
    finally:
        speech.process.kill()
    wait_finished(app, dictation)
    (record,) = dictation.history.records()
    assert record["status"] == "ready"
    assert record["raw"] == "synthetic transcript synthetic transcript"
    assert speech.running and speech.process.processId() != original


def test_dictation_pipeline_saves_history_before_insertion(
    app, window, dictation, three_second_wav
):
    from audio_transcriber.insertion import FocusTarget, InsertResult

    class Native:
        def insert(self, text, target, allowed):
            assert allowed()
            assert dictation.history.records()[0]["text"] == text
            return InsertResult(True, text)

    dictation.native = Native()
    dictation.intended = FocusTarget(1, 2, "Test", True)
    prepare_dictation(dictation, three_second_wav)
    assert window.busy
    assert not window.import_button.isEnabled()
    wait_finished(app, dictation)
    assert "input sent" in dictation.status.text()
    assert dictation.text.toPlainText()
    record = dictation.history.records()[0]
    assert record["raw"] == dictation.text.toPlainText()
    assert dictation.store.load_transcript(record["session_id"], "formatted").text == record["text"]
    assert not window.sessions  # Dictation has its own store, outside the file library.
    assert window.import_button.isEnabled()


def test_custom_words_in_lecture_and_dictation(app, window, dictation, three_second_wav):
    from audio_transcriber.desktop_words import WordSettingsDialog
    from audio_transcriber.dictionary import DictionaryEntry, WordSettings

    library = window.store.data_dir
    dialog = WordSettingsDialog(library, WordSettings(), window)
    dialog.words.set_entry(0, DictionaryEntry("synthetic transcript", "PyTorch"))
    dialog.words.set_entry(1, DictionaryEntry("Synthetic Transcript", "Duplicate"))
    dialog.save()
    assert "Duplicate word" in dialog.error.text()
    assert WordSettings.load(library) == WordSettings()
    dialog.words.table.removeRow(1)
    dialog.snippets.set_entry(0, DictionaryEntry("synthetic", "Partial trigger"))
    dialog.save()
    assert dialog.result() == dialog.DialogCode.Accepted

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    original = window.store.load_transcript(session_id, "raw")
    corrected = window.store.load_transcript(session_id, "balanced")
    assert original.text == "synthetic transcript"
    assert corrected.text == "PyTorch."
    assert original.segments[0].start == corrected.segments[0].start
    assert original.segments[0].end == corrected.segments[0].end
    assert "Words" in [window.version_tabs.tabText(i) for i in range(window.version_tabs.count())]
    assert "PyTorch" in window.transcript.toPlainText()

    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    take = dictation.history.records()[0]
    assert take["raw"] == "synthetic transcript"
    assert take["text"] == "PyTorch."


@pytest.mark.parametrize("expansion", ["student@example.edu", "Best,\nDerek"])
def test_dictation_snippet_uses_standalone_raw_phrase(
    app, window, dictation, three_second_wav, expansion
):
    from audio_transcriber.dictionary import DictionaryEntry, WordSettings
    from audio_transcriber.insertion import FocusTarget, InsertResult

    class Native:
        def insert(self, text, target, allowed):
            assert allowed()
            assert dictation.history.records()[0]["text"] == expansion
            inserted.append(text)
            return InsertResult(True, text)

    inserted = []
    WordSettings(
        words=(DictionaryEntry("synthetic transcript", "Overridden"),),
        snippets=(DictionaryEntry("Synthetic Transcript!", expansion),),
    ).save(window.store.data_dir)
    install_cleanup_placeholder(window)
    select(dictation.cleanup, "medium")
    dictation.native = Native()
    dictation.intended = FocusTarget(1, 2, "Test", True)
    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    take = dictation.history.records()[0]
    assert take["raw"] == "synthetic transcript"
    assert take["text"] == expansion
    assert (take["status"], take["cleanup"], take["cleanup_reason"]) == ("ready", "off", "snippet")
    assert dictation.text.toPlainText() == expansion
    assert inserted == ([] if "\n" in expansion else [expansion])


def test_dictation_focus_change_recovers_without_insertion(app, dictation, three_second_wav):
    from audio_transcriber.insertion import FocusTarget, InsertResult

    class Native:
        def insert(self, text, target, allowed):
            return InsertResult(False, text, "Focus changed; text was saved instead.")

    dictation.native = Native()
    dictation.intended = FocusTarget(1, 2, "Test", True)
    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    assert "Focus changed" in dictation.status.text()
    assert dictation.text.toPlainText() == dictation.history.records()[0]["text"]


def test_dictation_failed_cleanup_keeps_raw_and_skips_insertion(app, dictation, three_second_wav):
    class Native:
        def insert(self, *args):
            raise AssertionError("A failed job must not insert text")

    dictation.native = Native()
    install_cleanup_placeholder(dictation.owner)  # Selectable, but the worker rejects it.
    select(dictation.cleanup, "light")
    assert choice(dictation.cleanup) == "light"
    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    assert "Processing failed" in dictation.status.text()
    record = dictation.history.records()[0]
    assert record["status"] == "failed"
    assert record["raw"] and record["text"] == record["raw"]


def test_dictation_history_write_failure_skips_insertion(
    app, dictation, three_second_wav, monkeypatch
):
    class Native:
        def insert(self, *args):
            raise AssertionError("Unsaved text must not be inserted")

    def fail(record):
        raise OSError("disk unavailable")

    monkeypatch.setattr(dictation.history, "save", fail)
    dictation.native = Native()
    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    assert "insertion skipped" in dictation.status.text()
    assert dictation.text.toPlainText()
    assert dictation.copy.isEnabled()


def test_dictation_toggle_hold_and_repeat_behavior(dictation, monkeypatch):
    calls = []
    shortcut = type("Shortcut", (), {"enabled": True, "released": lambda self: True})()
    dictation.shortcut = shortcut
    monkeypatch.setattr(
        dictation, "start_recording", lambda insert: calls.append(("start", insert))
    )
    monkeypatch.setattr(dictation, "stop_recording", lambda: calls.append(("stop",)))
    dictation.activate_shortcut()
    dictation.state = "preparing"
    dictation.activate_shortcut()
    assert calls == [("start", True)]
    dictation.state = "recording"
    dictation.activate_shortcut()
    assert calls[-1] == ("stop",)
    calls.clear()
    dictation.mode.setCurrentText("Hold to talk")
    dictation.state = "idle"
    dictation.activate_shortcut()
    assert dictation.holding
    dictation.state = "recording"
    dictation.started = time.monotonic()
    dictation.lock_until = 0  # Release of a normal hold after the double-tap window.
    dictation.activate_shortcut()  # Repeated key-down is ignored in hold mode.
    dictation._tick()  # Release ends it.
    assert calls == [("start", True), ("stop",)]
    dictation.state = "idle"
    dictation.shortcut = None


def test_dictation_recording_limit_and_cancel(dictation, monkeypatch):
    from audio_transcriber.dictation import MAX_SECONDS

    stopped = []
    monkeypatch.setattr(dictation.mic, "stop", lambda: stopped.append(True))
    dictation._state("recording")
    dictation.cancel()
    assert stopped and not dictation.busy
    assert "cancelled" in dictation.status.text()
    calls = []
    monkeypatch.setattr(dictation, "stop_recording", lambda: calls.append(True))
    dictation.state = "recording"
    dictation.started = time.monotonic() - MAX_SECONDS - 1
    dictation._tick()
    assert calls == [True]
    dictation.state = "idle"


def test_speech_only_double_tap_keeps_recording_until_next_press(dictation, monkeypatch):
    calls = []
    dictation.speech_shortcut = type("Shortcut", (), {"enabled": True})()
    dictation.mode.setCurrentText("Hold to talk")
    monkeypatch.setattr(
        dictation, "start_recording", lambda insert: calls.append(("start", insert))
    )
    monkeypatch.setattr(dictation, "stop_recording", lambda: calls.append(("stop",)))
    dictation.activate_shortcut(speech_only=True)
    assert dictation.take_cleanup() == ("off", "speech-only shortcut")
    dictation.state = "preparing"
    dictation.activate_shortcut(speech_only=True)
    assert not dictation.holding
    dictation.state = "recording"
    dictation.activate_shortcut(speech_only=True)
    assert calls == [("start", True), ("stop",)]
    dictation.state = "idle"
    dictation.speech_shortcut = None


@pytest.fixture
def registered_shortcuts(monkeypatch):
    from PySide6.QtWidgets import QSystemTrayIcon

    from audio_transcriber.desktop_dictation import WindowsInput

    registered = set()
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    monkeypatch.setattr(
        WindowsInput, "register", lambda _self, ident, hotkey: registered.add(ident)
    )
    monkeypatch.setattr(WindowsInput, "unregister", lambda _self, ident: registered.discard(ident))
    return registered


def test_only_speech_shortcut_can_dictate_during_file_processing(
    app, window, dictation, feed_dictation, three_second_wav, registered_shortcuts, monkeypatch
):
    from dataclasses import replace

    from audio_transcriber.insertion import FocusTarget
    from audio_transcriber.models import Session

    install_cleanup_placeholder(window)
    select(dictation.cleanup, "heavy")
    select(window.format_style, "prose")
    window.set_tray_dictation(True)
    dictation.hide()
    messages = []
    monkeypatch.setattr(
        window.dictation_tray.icon,
        "showMessage",
        lambda title, message, *args: messages.append(message),
    )
    file_jobs = []
    monkeypatch.setattr(
        window.worker, "run", lambda args, read, done: file_jobs.append((args, done))
    )
    window.start_import(three_second_wav)
    [(file_args, file_done)] = file_jobs
    assert "transcribe" in file_args and window._job_active
    window.store.create_imported_session(
        Session("lecture", "Lecture", "ready", three_second_wav.name), three_second_wav
    )

    window.dictation_tray.record.trigger()
    dictation.activate_shortcut()
    assert not dictation.busy and dictation.job is None
    assert len(messages) == 2 and all("File processing is running" in msg for msg in messages)

    original = FocusTarget(1, 2, "Test", True, identity="original")
    monkeypatch.setattr(dictation.native, "current", lambda: original)
    dictation.activate_shortcut(speech_only=True)
    wait_until(app, lambda: dictation.state == "recording")
    assert dictation.take_cleanup() == ("off", "speech-only shortcut")
    feed_dictation(31 * 16000)
    wait_until(app, lambda: dictation.live_take.index == 1)
    assert window._job_active and len(file_jobs) == 1

    # Use the real insertion guard, with no native input API available.
    monkeypatch.setattr(dictation.native, "current", lambda: replace(original, identity="changed"))
    monkeypatch.setattr(dictation.native, "api", None)
    run_speech = window.speech_worker.run
    file_notifications = []
    monkeypatch.setattr(window, "_notify_finished", lambda: file_notifications.append(True))

    def finish_file_during_final_speech(args, read, done):
        assert window._job_active and "transcribe" in args
        assert args[args.index("--cleanup") + 1] == "off"
        run_speech(args, read, done)
        window.pause()
        file_done(0, False)

    monkeypatch.setattr(window.speech_worker, "run", finish_file_during_final_speech)
    dictation.activate_shortcut(speech_only=True)
    wait_finished(app, dictation)
    assert file_notifications == [True] and not window._job_active
    assert len(file_jobs) == 1 and window.paused_jobs["lecture"].arguments[0] == "format"
    (record,) = dictation.history.records()
    assert record["text"] and record["status"] == "ready" and record["cleanup"] == "off"
    assert "Focus changed" in dictation.status.text()


def test_tray_window_can_hide_and_quit_and_only_warms_cleanup_for_a_take(
    app, window, monkeypatch, registered_shortcuts
):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    registered = registered_shortcuts
    monkeypatch.setattr(window, "model_installed", lambda model: bool(model))
    install_cleanup_placeholder(window)
    window.show()
    window.set_tray_dictation(True)
    assert len(registered) == 2
    dictation = window.dictation_window
    assert window._tray_close_requested()
    assert window.hidden_in_tray and not window.isVisible() and not dictation.isVisible()
    assert not window.model_selection()
    assert {item["kind"] for item in window.dictation_speech_selection()} == {"speech"}
    dictation.take_level = "medium"
    dictation._state("recording")
    assert len(registered) == 3
    assert {item["kind"] for item in window.model_selection()} == {"cleanup"}
    assert {item["kind"] for item in window.dictation_speech_selection()} == {"speech"}
    assert window.dictation_tray.pill.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    dictation._idle("Cancelled.")
    assert len(registered) == 2
    assert not window.model_selection()
    assert {item["kind"] for item in window.dictation_speech_selection()} == {"speech"}
    window.open_dictation()
    QTest.keyClick(dictation, Qt.Key.Key_Escape)
    assert not dictation.isVisible() and dictation.enable.isChecked()
    window._bring_to_front()
    window.close()
    assert not registered and window.dictation_tray is None


def test_shortcuts_and_indicator_survive_closing_dictation_without_tray(
    app, window, dictation, feed_dictation, registered_shortcuts, monkeypatch
):
    from audio_transcriber.insertion import FocusTarget

    window.show()
    assert window.dictation_tray is None
    monkeypatch.setattr(dictation.native, "current", lambda: FocusTarget(1, 2, "Test", True))
    dictation.enable.setChecked(True)
    dictation.close()
    assert not dictation.isVisible() and len(registered_shortcuts) == 2
    dictation.activate_shortcut()
    wait_until(app, lambda: dictation.state == "recording")
    assert dictation.overlay.isVisible() and dictation.overlay.state == "recording"
    assert not dictation.isVisible()
    dictation.cancel()
    wait_finished(app, dictation)
    assert dictation.overlay.state == "cancelled"
    window.close()
    assert not registered_shortcuts


def test_escape_closes_idle_dictation_and_cancels_an_active_take(
    dictation, registered_shortcuts, monkeypatch
):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    monkeypatch.setattr(dictation.mic, "stop", lambda: None)
    dictation.enable.setChecked(True)
    assert len(registered_shortcuts) == 2
    QTest.keyClick(dictation, Qt.Key.Key_Escape)
    assert not dictation.isVisible() and len(registered_shortcuts) == 2

    dictation.show()
    assert dictation.enable.isChecked()
    dictation._state("recording")
    assert len(registered_shortcuts) == 3
    QTest.keyClick(dictation, Qt.Key.Key_Escape)
    assert not dictation.busy
    assert dictation.isVisible() and "cancelled" in dictation.status.text()
    assert len(registered_shortcuts) == 2


@pytest.mark.parametrize("preference", [None, "off", "on"], ids=["unset", "off", "enabled"])
def test_windows_startup_respects_saved_tray_opt_in(
    app, tmp_path, monkeypatch, registered_shortcuts, preference
):
    from audio_transcriber import desktop_ui

    monkeypatch.setattr(desktop_ui, "startup_enabled", lambda: True)
    monkeypatch.setattr(
        desktop_ui, "set_startup", lambda *_: pytest.fail("Startup should not write the registry")
    )
    root = tmp_path / "library"
    root.mkdir()
    settings = {} if preference is None else {"tray_dictation": preference}
    (root / "desktop-settings.json").write_text(json.dumps(settings), encoding="utf-8")
    window = LectureWindow(root)
    try:
        assert window.startup_action.isChecked()
        window.open_desktop(start_in_tray=True)

        in_tray = preference == "on"
        assert window.tray_preference == (preference or "")
        assert window.hidden_in_tray is in_tray
        assert window.isVisible() is not in_tray
        assert (window.dictation_tray is not None) is in_tray
        assert len(registered_shortcuts) == (2 if in_tray else 0)
    finally:
        window.close()


def test_hidden_quit_does_not_restart_worker_after_dictation_settles(
    app, window, registered_shortcuts
):
    window.tray_preference = "on"
    window.open_desktop(start_in_tray=True)
    dictation = window.dictation_window
    # Settling a normal take restores standby using the real worker process.
    dictation._state("preparing")
    dictation._idle("Finished.")
    app.processEvents()
    pid = window.worker.process.processId()
    assert pid and window.hidden_in_tray
    started = []
    window.worker.process.started.connect(lambda: started.append(window.worker.process.processId()))

    dictation._state("preparing")
    assert not window.close()
    assert window.exiting and window.closing and dictation.cancelled
    dictation._idle("Cancelled.")
    try:
        app.processEvents()
        app.processEvents()
        assert not window.worker.running
        assert started == []
        assert not registered_shortcuts
    finally:
        window.worker.stop()


def test_tray_startup_displays_recovery_with_a_bad_timestamp(window, registered_shortcuts):
    root = window.store.data_dir / "dictation"
    from audio_transcriber.dictation import DictationHistory

    history = DictationHistory(root)
    history.save({"id": "bad-date", "text": "Recovered despite invalid date", "created_at": None})
    history.save(
        {"id": "valid-date", "text": "Valid neighbor", "created_at": "2099-01-02T12:00:00"}
    )
    window.tray_preference = "on"
    window.open_desktop()
    assert window.isVisible() and window.dictation_tray is not None
    dictation = window.dictation_window
    assert dictation.results.count() == 2
    assert dictation.text.toPlainText() == "Valid neighbor"
    dictation.results.setCurrentRow(1)
    assert "Unknown date" in dictation.results.currentItem().text()
    assert dictation.text.toPlainText() == "Recovered despite invalid date"


def test_dictation_normalization_then_worker(app, dictation, three_second_wav):
    import uuid
    import wave
    from datetime import UTC, datetime

    dictation.ident = uuid.uuid4().hex
    dictation.created_at = datetime.now(UTC).isoformat()
    dictation.job = dictation.root / "jobs" / dictation.ident
    dictation.job.mkdir(parents=True)
    with wave.open(str(three_second_wav), "rb") as wav:
        (dictation.job / "capture.pcm").write_bytes(b"\x00\x10" * wav.getnframes())
    dictation.mic.stop = lambda: (16000, 1, "int16")
    dictation._state("recording")
    dictation.stop_recording()
    wait_finished(app, dictation)
    assert dictation.history.records()[0]["status"] == "ready"
    assert not (dictation.job / "capture.pcm").exists()
    assert (dictation.job / "recording.wav").is_file()


def test_dictation_settings_restore_without_enabling_shortcut(window, dictation):
    from audio_transcriber.desktop_dictation import DictationWindow

    dictation.hotkey_text.setText("Ctrl+Shift+F9")
    dictation.mode.setCurrentText("Hold to talk")
    select(dictation.device, "GPU")
    dictation._save_settings()
    restored = DictationWindow(window)
    assert restored.hotkey_text.text() == "Ctrl+Shift+F9"
    assert restored.mode.currentText() == "Hold to talk"
    assert choice(restored.device) == "GPU"
    assert choice(restored.cleanup) == "off"
    assert not restored.enable.isChecked()
    restored.close()


def test_dictation_close_cancels_worker_without_destroying_it(
    app, window, dictation, three_second_wav
):
    prepare_dictation(dictation, three_second_wav)
    window.close()
    assert dictation.closing and dictation.cancelled
    assert (dictation.job / "stop").is_file()
    wait_finished(app, dictation)
    app.processEvents()
    assert not window.busy
    assert dictation.history.records()[0]["status"] == "cancelled"


def test_dictation_worker_requires_result_identifier(dictation):
    import uuid

    from PySide6.QtCore import QProcess

    dictation.ident = uuid.uuid4().hex
    dictation._state("processing")
    dictation._finished(0, QProcess.ExitStatus.NormalExit)
    assert "no session identifier" in dictation.status.text()
    assert dictation.history.records()[0]["status"] == "failed"


@pytest.mark.parametrize("segments", [[], [{"text": "Keep the recognized words."}]])
def test_dictation_recovers_from_malformed_worker_result(dictation, segments):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from PySide6.QtCore import QProcess

    from audio_transcriber.insertion import FocusTarget
    from audio_transcriber.storage import atomic_json

    dictation.ident = "malformed-result"
    dictation.created_at = datetime.now(UTC).isoformat()
    dictation.job = dictation.root / "jobs" / dictation.ident
    dictation.job.mkdir(parents=True)
    recording = dictation.job / "recording.wav"
    recording.write_bytes(b"RIFF")
    directory = dictation.store.lectures / "test-result"
    directory.mkdir(parents=True)
    atomic_json(directory / "raw-transcript.json", {"segments": segments})
    dictation.output = "session: test-result\n"
    dictation.intended = FocusTarget(1, 2, "Test", True)
    dictation.native = SimpleNamespace(insert=lambda *_: pytest.fail("Invalid result inserted"))
    dictation._state("processing")
    try:
        dictation._finished(0, QProcess.ExitStatus.NormalExit)
        assert not dictation.busy and not dictation.owner.busy
        assert "Processing failed" in dictation.status.text()
        assert "raw transcript" in dictation.status.text()
        (record,) = dictation.history.records()
        assert record["status"] == "failed"
        assert "raw transcript" in record["diagnostics"]
        assert record["raw"] == record["text"] == (segments[0]["text"] if segments else "")
        assert record["recording"] == str(recording) and recording.read_bytes() == b"RIFF"
    finally:
        if dictation.busy:
            dictation._state("idle")


def test_dictation_cancellation_while_preparing_does_not_capture(app, dictation, monkeypatch):
    from audio_transcriber.insertion import FocusTarget

    captured = []
    monkeypatch.setattr(dictation, "_begin_capture", lambda: captured.append(True))
    dictation._state("preparing")
    dictation._task(lambda: FocusTarget(1, 2, "Test", True), dictation._target_ready)
    dictation.cancel()
    wait_finished(app, dictation)
    assert not captured


def test_microphone_polling_reports_device_error(dictation):
    from PySide6.QtMultimedia import QtAudio

    class BrokenSource:
        def error(self):
            return QtAudio.Error.IOError

        def stop(self):
            pass

        def deleteLater(self):
            pass

    dictation.mic.source = BrokenSource()
    dictation._state("recording")
    dictation._tick()
    assert not dictation.busy
    assert "stopped unexpectedly" in dictation.status.text()


def test_native_shortcut_accepts_both_qt_windows_event_routes(app):
    import ctypes
    from ctypes import wintypes

    from PySide6.QtCore import QByteArray

    from audio_transcriber.desktop_dictation import Shortcut

    called = []
    shortcut = Shortcut(None, lambda: called.append(True))
    shortcut.enabled = True
    msg = wintypes.MSG()
    msg.message = 0x0312
    msg.wParam = shortcut.IDENT
    for route in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
        assert shortcut.nativeEventFilter(QByteArray(route), ctypes.addressof(msg)) == (True, 0)
        app.processEvents()
    assert called == [True, True]
    msg.wParam += 1
    assert shortcut.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)) == (False, 0)


def test_dropdowns_mark_defaults_explain_choices_and_save_values(window):
    from PySide6.QtCore import Qt

    assert window.cleanup_style.itemText(window.cleanup_style.findData("medium")) == (
        "Medium (recommended)"
    )
    assert window.format_style.itemText(window.format_style.findData("mixed")) == (
        "Mixed (recommended)"
    )
    assert window.cleanup_device.itemText(0) == "Automatic (recommended)"
    for combo in (window.cleanup_style, window.format_style, window.layer, window.export_format):
        assert combo.toolTip()
        assert all(combo.itemData(row, Qt.ItemDataRole.ToolTipRole) for row in range(combo.count()))
    select(window.export_format, "srt")
    assert window.export_format.currentText() == "Subtitles (.srt)"
    assert choice(window.export_format) == "srt"


def test_settings_menu_mirrors_hidden_choices_and_restores_recommended(window):
    menu = next(m for m in window.choice_menus if m.title().startswith("AI device"))
    assert menu.title() == "AI device: Automatic"  # The current choice is in the name.
    next(a for a in menu.actions() if a.data() == "GPU").trigger()
    assert choice(window.cleanup_device) == "GPU"
    select(window.cleanup_device, "NPU")
    assert next(a for a in menu.actions() if a.isChecked()).data() == "NPU"
    window.restore_recommended()
    assert choice(window.cleanup_device) == "AUTO"
    assert choice(window.device) == "CPU"


def test_stopped_transcription_and_paused_ai_step_offer_resume(window):
    from audio_transcriber.models import Session

    stale = Session(id="stale", title="Stale", status="processing", source_audio="")
    assert window.resumable(stale)  # The app closed mid-transcription.
    assert window.status_label(stale) == "Stopped"
    done = Session(id="done", title="Done", status="ready", source_audio="")
    assert not window.resumable(done)
    model = choice(window.cleanup_model)
    window.paused_jobs["done"] = PausedAIJob(
        ["summarize", "done", "--model", model], [], "", "AUTO"
    )
    install_cleanup_placeholder(window)
    assert window.resumable(done)
    assert window.status_label(done) == "Ready · AI step paused"


def test_transcript_times_are_short_and_versions_show_as_tabs(app, window, three_second_wav):
    from audio_transcriber.desktop_ui import timestamp

    assert (timestamp(5.92), timestamp(754), timestamp(3725)) == ("0:05", "12:34", "1:02:05")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert window.transcript.toPlainText().startswith("0:00   synthetic transcript")
    # Only Original exists, so there is nothing to switch between.
    tabs = [window.version_tabs.tabText(i) for i in range(window.version_tabs.count())]
    assert tabs == ["Original"]
    assert window.version_tabs.isHidden()
    assert "whisper" not in window.details.text().lower()
    assert window.progress.isHidden()


def test_ai_tools_rerun_with_the_chosen_level(app, window, three_second_wav, tmp_path, monkeypatch):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    def generate(self, text, mode, style):
        return text.capitalize()+'.'
""",
    )
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    heavy = next(a for a in window.cleanup_action.menu().actions() if a.text() == "Heavy")
    heavy.trigger()
    wait_finished(app, window)
    assert (
        window.store.load_transcript(window.selected_id(), "ai").transformation["style"] == "heavy"
    )
    assert choice(window.cleanup_style) == "light"  # The import setting is unchanged.
    tabs = [window.version_tabs.tabText(i) for i in range(window.version_tabs.count())]
    assert "Transcript" in tabs and "Original" in tabs


def test_getting_started_opens_in_an_app_window(window):
    from PySide6.QtWidgets import QTextBrowser

    from audio_transcriber.desktop_ui import getting_started_page

    page = getting_started_page()
    assert page is not None
    window.show_guide(page)
    viewer = window.guide_dialog.findChild(QTextBrowser)
    assert window.guide_dialog.isVisible()
    assert "Import audio" in viewer.toPlainText()
    window.guide_dialog.close()


NOTES_FIXTURE = """
class Fixture:
    device='CPU'
    def generate(self, text, mode, style):
        if mode == 'format':
            return '- ' + text
        return text.capitalize()+'.'
"""


def wait_background(app, window, seconds=120):
    deadline = time.monotonic() + seconds
    while (window.background or window.bg_job) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not window.background and window.bg_job is None, window.bg_output


def test_background_prepares_every_version_and_picks_are_instant(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.desktop_versions import current_info
    from audio_transcriber.versions import saved_results

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    window.background_enabled = True
    window.background_actions["levels"].setChecked(True)  # Not on by default.
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    wait_background(app, window)
    session_id = window.selected_id()
    levels = {r.style for r in saved_results(window.store, session_id, "ai")}
    assert levels == {"light", "medium", "heavy"}
    notes = saved_results(window.store, session_id, "formatted")
    assert {(r.source_revision_id, r.style) for r in notes} >= {
        (r.revision_id, style)
        for r in saved_results(window.store, session_id, "ai")
        for style in ("prose", "mixed", "structured")
    }
    window.pick_cleanup("heavy")
    assert not window.busy  # Shown from the saved result, no model run.
    ai = current_info(window.store, session_id, "ai")
    assert ai["style"] == "heavy"
    formatted = current_info(window.store, session_id, "formatted")
    assert (formatted["style"], formatted["source_revision_id"]) == ("mixed", ai["revision_id"])
    window.pick_format("structured")
    assert not window.busy
    assert current_info(window.store, session_id, "formatted")["style"] == "structured"
    assert window.layer.currentText() == "Formatted"
    # Every level also has its summary ready.
    summaries = {r.source_revision_id for r in saved_results(window.store, session_id, "summary")}
    assert summaries >= {r.revision_id for r in saved_results(window.store, session_id, "ai")}
    # Redo all remakes what is shown now, then plans the rest again (older ones are stale).
    from audio_transcriber.desktop_versions import background_plan

    window.background_enabled = False
    before = current_info(window.store, session_id, "ai")["revision_id"]
    window.mode_buttons["dictation"].click()
    window.redo_all()
    wait_finished(app, window)
    after = current_info(window.store, session_id, "ai")
    assert after["revision_id"] != before and after["style"] == "heavy"
    assert after["mode"] == "lecture"  # Redo all regenerates the applied mode.
    plan = background_plan(window.store, session_id, "m", "mixed", window.redo_since[session_id])
    levels_planned = sorted(job[job.index("--style") + 1] for job in plan if job[0] == "cleanup")
    assert levels_planned == ["light", "medium"]


def test_notes_lists_use_bullet_then_circle_then_square(window):
    from PySide6.QtGui import QTextListFormat

    window._show_markdown("## Topic\n\n- point\n  - detail\n    - finer\n")
    styles = []
    block = window.transcript.document().begin()
    while block.isValid():
        if block.textList() is not None:
            styles.append(block.textList().format().style())
        block = block.next()
    assert styles == [
        QTextListFormat.Style.ListDisc,
        QTextListFormat.Style.ListCircle,
        QTextListFormat.Style.ListSquare,
    ]


def test_typing_in_notes_saves_my_copy_and_undo_restores_the_ai_version(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from PySide6.QtGui import QTextCursor

    from audio_transcriber.versions import load_user_text

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert window.layer.currentText() == "Formatted"
    assert not window.transcript.isReadOnly()
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(" My own addition.")
    window._save_edits()
    copy = load_user_text(window.store, window.selected_id(), "formatted")
    assert copy is not None and "My own addition." in copy.text
    assert window.revert_button.isVisibleTo(window)
    window.rendered_key = None  # Force a reload from disk.
    window.show_selected()
    assert "My own addition." in window.transcript.toPlainText()
    window.revert_edits()
    assert "My own addition." not in window.transcript.toPlainText()
    assert load_user_text(window.store, window.selected_id(), "formatted") is None


def test_typing_in_original_saves_an_edited_version(app, window, three_second_wav):
    from PySide6.QtGui import QTextCursor

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    assert window.layer.currentText() == "Raw"
    assert not window.transcript.isReadOnly()
    cursor = QTextCursor(window.transcript.document().findBlockByNumber(0))
    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
    cursor.insertText(" fixed")
    window._save_edits()
    assert window.layer.currentText() == "Edited"
    edited = window.store.load_session(session_id).edited_transcript
    assert edited is not None
    assert "synthetic transcript fixed" in window.transcript.toPlainText()
    assert window.store.load_transcript(session_id, "raw").text == "synthetic transcript"


def test_library_lines_rename_search_and_remembered_place(
    app, window, three_second_wav, monkeypatch
):
    from PySide6.QtWidgets import QInputDialog

    assert window.library_stack.currentIndex() == 0  # Empty library: the import prompt.
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert window.library_stack.currentIndex() == 1
    line = window.library.item(0).text()
    assert ".wav" not in line.splitlines()[0]
    assert "Ready" in line and "0:03" in line
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Week 1 lecture", True))
    window.rename_lecture()
    assert window.library.item(0).text().startswith("Week 1 lecture")
    window._filter_library("nothing like this")
    assert window.library.item(0).isHidden()
    window._filter_library("week")
    assert not window.library.item(0).isHidden()
    window._save_settings()
    reopened = LectureWindow(window.store.data_dir)
    assert reopened.selected_id() == window.selected_id()
    reopened.close()


def test_original_tab_centers_playback_without_seeking(app, window, three_second_wav, monkeypatch):
    from dataclasses import replace

    window.show()
    window.start_import(three_second_wav)
    wait_finished(app, window)
    window.toggle_unclear(0)
    assert window._layer() == "Edited"
    raw = window.store.load_transcript(window.selected_id(), "raw")
    segments = tuple(Segment(i / 50, (i + 1) / 50, f"Line {i}") for i in range(150))
    monkeypatch.setattr(window.store, "load_transcript", lambda *_: replace(raw, segments=segments))
    monkeypatch.setattr(window.player.player, "position", lambda: 2010)
    seeks = []
    window.player.seek = seeks.append
    tabs = window.version_tabs
    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabData(i) == "Raw"))
    app.processEvents()
    box = window.transcript
    assert box.textCursor().blockNumber() == 200
    assert abs(box.cursorRect().center().y() - box.viewport().height() // 2) < 10
    assert seeks == []
    box.verticalScrollBar().setValue(0)
    window._highlight_playing(2200)
    assert box.verticalScrollBar().value() == 0


def test_clicking_a_line_seeks_and_unclear_marker_toggles(app, window, three_second_wav):
    from PySide6.QtGui import QTextCursor

    window.start_import(three_second_wav)
    wait_finished(app, window)
    seeks = []
    window.player.seek = seeks.append
    window.segment_starts = [0.0, 1.5]
    window.cursor_segment = 0
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)  # Block 0 only exists in this fixture.
    window._cursor_moved()
    assert seeks == []  # Still on the first line: no jump.
    window.cursor_segment = 1
    window.transcript.setTextCursor(QTextCursor(window.transcript.document().findBlockByNumber(0)))
    assert seeks == [0.0]
    window.toggle_unclear(0)
    assert window.layer.currentText() == "Edited"
    assert "[unclear]" in window.transcript.toPlainText()
    window.toggle_unclear(0)
    assert "[unclear]" not in window.transcript.toPlainText()


def test_text_size_copy_and_export_menu(app, window, three_second_wav):
    from PySide6.QtWidgets import QApplication

    window.set_text_size(40)
    assert window.text_size == 32
    window.set_text_size(16)
    window.start_import(three_second_wav)
    wait_finished(app, window)
    window.copy_all()
    assert "synthetic transcript" in QApplication.clipboard().text()
    assert set(window.export_actions) == {"text", "markdown", "srt", "json"}
    assert window.export_actions["srt"].isEnabled()  # Original keeps its timing.


def test_delete_moves_to_trash_and_restore_brings_it_back(
    app, window, three_second_wav, monkeypatch
):
    from PySide6.QtWidgets import QMessageBox

    from audio_transcriber.desktop_trash import TrashDialog
    from audio_transcriber.trash import list_trash

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    window.delete_lecture()
    assert session_id in window.sessions  # Cancel keeps it.
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    window.delete_lecture()
    assert session_id not in window.sessions
    assert window.library_stack.currentIndex() == 0  # Library now empty.
    assert "Trash" in window.status.text()
    assert [entry.id for entry in list_trash(window.store)] == [session_id]
    dialog = TrashDialog(window.store, window._trash_changed, window)
    assert dialog.list.count() == 1 and dialog.restore_button.isEnabled()
    dialog.restore()
    assert session_id in window.sessions
    assert window.status.text().startswith("Restored")
    assert list_trash(window.store) == []
    dialog.close()


def test_background_choices_decide_what_is_prepared(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    # Default: the shown cleanup level's other note styles, no other levels.
    assert {k: a.isChecked() for k, a in window.background_actions.items()} == {
        "notes": True,
        "levels": False,
    }
    window.background_enabled = True
    for action in window.background_actions.values():
        action.setChecked(False)  # Settings → nothing.
    select(window.cleanup_style, "medium")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert not window.background and window.bg_job is None

    def planned():
        app.processEvents()
        jobs = [*window.background, *([window.bg_job] if window.bg_job else [])]
        return {arguments[0] for _, arguments in jobs}

    window.background_actions["notes"].setChecked(True)
    assert planned() <= {"format", "summarize"} and "format" in planned()
    window.background_actions["levels"].setChecked(True)
    assert "cleanup" in planned()
    for action in window.background_actions.values():
        action.setChecked(False)
    assert not window.background
    saved = json.loads(window.settings_path.read_text(encoding="utf-8"))
    assert [saved[f"background_{kind}"] for kind in ("notes", "levels")] == ["off", "off"]


def test_earlier_background_off_setting_is_kept(app, tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    (root / "desktop-settings.json").write_text('{"background_versions": "off"}')
    window = LectureWindow(root)
    try:
        assert not any(a.isChecked() for a in window.background_actions.values())
    finally:
        window.close()


def test_replacing_the_whole_text_saves_like_typing(app, window, three_second_wav):
    # Accessibility tools and paste-over-all replace the text in one step; Qt then reports
    # the document as unmodified, so the app keeps its own record of unsaved typing.
    window.start_import(three_second_wav)
    wait_finished(app, window)
    window.transcript.setPlainText("0:00   replaced in one step")
    window._save_edits()
    assert window.layer.currentText() == "Edited"
    assert "replaced in one step" in window.transcript.toPlainText()


def test_transcript_does_not_inherit_the_notes_heading_style(app, window, three_second_wav):
    from PySide6.QtGui import QFont, QTextCursor, QTextDocument

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = window.sessions[window.selected_id()]
    window._render(
        session,
        "Formatted",
        lambda: window.transcript.document().setMarkdown(
            "## A heading\n\nbody", QTextDocument.MarkdownFeature.MarkdownNoHTML
        ),
    )  # The cursor now sits on the heading.
    window._render(session, "AI", lambda: window.transcript.setPlainText("plain words"))
    cursor = QTextCursor(window.transcript.document())
    cursor.movePosition(QTextCursor.MoveOperation.NextCharacter)
    assert cursor.charFormat().fontWeight() <= QFont.Weight.Normal
    assert cursor.blockFormat().headingLevel() == 0


def test_headings_are_modest_and_typing_after_a_time_is_not_grey(app, window, three_second_wav):
    from PySide6.QtGui import QTextCursor, QTextFormat

    window._show_markdown("# Top\n\n## Second\n\n### Third\n\nbody")
    document = window.transcript.document()
    sizes = []
    for number in (0, 1, 2):
        cursor = QTextCursor(document.findBlockByNumber(number))
        cursor.movePosition(QTextCursor.MoveOperation.NextCharacter)
        sizes.append(cursor.charFormat().intProperty(QTextFormat.Property.FontSizeAdjustment))
    assert sizes == [1, 1, 0]
    window.start_import(three_second_wav)
    wait_finished(app, window)
    stamp_colour = window.palette().color(window.palette().ColorRole.PlaceholderText)
    line = window.transcript.document().findBlockByNumber(0)
    cursor = QTextCursor(line)
    cursor.setPosition(line.position() + len("0:00") + 1)  # Just after the time.
    assert cursor.charFormat().foreground().color() != stamp_colour


def test_dictation_mode_lecture_still_gets_a_summary(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_mode, "dictation")
    select(window.cleanup_style, "medium")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    directory = window.store.session_dir(window.selected_id())
    assert (directory / "summary-transcript.json").is_file()
    assert window.mode_buttons["dictation"].isChecked()  # The switch shows the mode.


def test_every_nested_list_gets_the_sub_bullet_style(window):
    from PySide6.QtGui import QTextListFormat

    # Two sections, several points each with details: every detail list is ○.
    window._show_markdown(
        "## One\n\n- a\n  - a1\n  - a2\n- b\n  - b1\n- c\n  - c1\n  - c2\n\n"
        "## Two\n\n- d\n  - d1\n- e\n  - e1\n"
    )
    seen = {}
    block = window.transcript.document().begin()
    while block.isValid():
        if block.textList() is not None:
            seen[block.text()] = block.textList().format().style()
        block = block.next()
    for text, style in seen.items():
        expected = (
            QTextListFormat.Style.ListCircle if len(text) == 2 else QTextListFormat.Style.ListDisc
        )
        assert style == expected, text


def test_tabs_order_and_format_applies_to_notes_and_summary(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.desktop_versions import current_info

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    tabs = [window.version_tabs.tabText(i) for i in range(window.version_tabs.count())]
    assert tabs == ["Original", "Transcript", "Notes", "Summary"]
    session_id = window.selected_id()
    window.layer.setCurrentText("Summary")
    window.pick_format("structured")  # Not saved yet: notes, then the summary, are made.
    wait_finished(app, window)
    assert current_info(window.store, session_id, "formatted")["style"] == "structured"
    assert current_info(window.store, session_id, "summary")["style"] == "structured"
    assert window.layer.currentText() == "Summary"  # Stayed on the tab being read.
    window.pick_format("mixed")  # Both saved from the import: shown without a job.
    assert not window.busy
    assert current_info(window.store, session_id, "summary")["style"] == "mixed"


def test_recording_type_is_only_a_preference_until_redo_and_redo_reuses_results(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.desktop_versions import current_info

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    layers = ("ai", "formatted", "summary")

    def revisions():
        return tuple(
            current_info(window.store, session_id, layer)["revision_id"] for layer in layers
        )

    lecture = revisions()
    window.transcript.insertPlainText("My synthetic correction.")
    draft = window.transcript.toPlainText()
    tab = window._layer()
    assert window.dirty
    window.mode_buttons["dictation"].click()
    assert not window.processing and revisions() == lecture
    assert window.dirty and window._layer() == tab and window.transcript.toPlainText() == draft
    assert "Applied cleanup: Lecture" in window.mode_status.text()
    assert "Use Redo to apply Dictation" in window.mode_status.text()
    saved = json.loads(window.settings_path.read_text(encoding="utf-8"))
    assert saved["cleanup_mode"] == "dictation"
    window.redo_button.click()
    wait_finished(app, window)
    dictation = revisions()
    assert dictation != lecture
    assert current_info(window.store, session_id, "ai")["mode"] == "dictation"
    for layer in ("formatted", "summary"):
        assert current_info(window.store, session_id, layer)["source_revision_id"] == dictation[0]

    alternate = "Separate Dictation correction."
    window.transcript.insertPlainText(alternate)
    assert window._save_edits()
    alternate_draft = window.transcript.toPlainText()
    window.mode_buttons["lecture"].click()
    assert not window.processing and revisions() == dictation
    window.redo_button.click()
    assert not window.processing and revisions() == lecture
    assert current_info(window.store, session_id, "ai")["mode"] == "lecture"
    window.redo_button.click()
    assert not window.processing and revisions() == lecture
    layer = window._layer()
    assert window.transcript.toPlainText() == draft
    window.close()
    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    reopened.background_enabled = False
    try:
        from audio_transcriber.export import write_export

        for mode, expected in (("dictation", alternate_draft), ("lecture", draft)):
            reopened.set_recording_type(mode)
            reopened.redo_selected()
            assert not reopened.processing
            reopened._show_layer(layer)
            assert reopened.transcript.toPlainText() == expected
            path = write_export(reopened.store, session_id, layer.lower(), "text", overwrite=True)
            exported = path.read_text(encoding="utf-8")
            assert (alternate in exported) == (mode == "dictation")
            assert ("My synthetic correction." in exported) == (mode == "lecture")
    finally:
        reopened.close()


def test_cached_redo_does_not_restart_superseded_background_mode(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    window.set_recording_type("dictation")
    window.redo_selected()
    wait_finished(app, window)
    sid = window.selected_id()
    window.background_enabled = True
    window.background_prepare["levels"] = True
    window.schedule_background(sid)
    done = []
    monkeypatch.setattr(window.worker, "run", lambda _cmd, _read, callback: done.append(callback))
    window._run_background_next()
    assert window.bg_job and len(done) == 1
    window.set_recording_type("lecture")
    window.redo_selected()
    assert not window.processing and window.bg_stop.exists()
    done.pop()(130, False)
    assert window.background
    for _, args in window.background:
        if "--mode" in args:
            assert args[args.index("--mode") + 1] == "lecture"
    window.background.clear()


@pytest.mark.parametrize("failure", ["before_callback", "marker", "both_records", "persistent"])
def test_automatic_ai_handoff_survives_restart(
    app, window, three_second_wav, tmp_path, monkeypatch, failure
):
    from audio_transcriber import desktop_ui

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    # Hold the real speech worker's completion callback at the ready boundary.
    completed = []
    with monkeypatch.context() as gate:
        gate.setattr(window, "_job_done", lambda code, crashed: completed.append((code, crashed)))
        window.start_import(three_second_wav)
        deadline = time.monotonic() + 15
        while not completed and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    assert completed == [(0, False)]
    window.timer.stop()
    window._job_active = False
    window.refresh()
    sid = window.selected_id()
    folder = window.store.session_dir(sid)
    assert (folder / "pending-setup-ai.json").is_file()
    if failure != "before_callback":
        window.pending_setup_ai = [sid]
        window._save_settings()
        write = desktop_ui.atomic_json
        failed = []

        def fail_marker(path, value):
            if path.name == "pending-ai.json" and (not failed or failure == "persistent"):
                failed.append(path)
                raise OSError("synthetic write failure")
            write(path, value)

        with monkeypatch.context() as patch:
            patch.setattr(desktop_ui, "atomic_json", fail_marker)
            if failure == "persistent":
                # Model setup previously persisted the queue and retired the speech marker.
                (folder / "pending-setup-ai.json").unlink()
            window._next_import()
        assert failed and not window.processing
        assert not window.resume_button.isHidden() and window.resume_button.text() == "Retry"
        if failure == "persistent":
            window._next_import()
            assert window.pending_setup_ai == [sid]
            assert not (folder / "pending-ai.json").exists()
        else:
            assert (folder / "pending-ai.json").is_file()
        if failure == "both_records":
            window.pending_setup_ai = [sid]
            write(folder / "pending-setup-ai.json", {})
    window.close()
    reopened = LectureWindow(tmp_path / "library", tmp_path / "models")
    reopened.background_enabled = False
    try:
        if failure in ("before_callback", "persistent"):
            assert reopened.pending_setup_ai == [sid]
            reopened._next_import()
        else:
            assert sid in reopened.paused_jobs and not reopened.pending_setup_ai
            assert reopened.resume_button.text() == "Retry"
            reopened.resume_button.click()
        wait_finished(app, reopened)
        assert not reopened.pending_setup_ai and not reopened.paused_jobs
        assert not (folder / "pending-ai.json").exists()
        assert not (folder / "pending-setup-ai.json").exists()
        for layer in ("ai", "formatted", "summary"):
            assert (folder / f"{layer}-transcript.json").is_file()
    finally:
        reopened.close()


def test_redo_uses_latest_edited_transcript_and_rebuilds_only_stale_notes(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.desktop_versions import current_info
    from audio_transcriber.editing import save_segment_edit
    from audio_transcriber.versions import saved_path

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    original = current_info(window.store, session_id, "ai")["revision_id"]
    edit = save_segment_edit(
        window.store,
        session_id,
        0,
        "Synthetic source correction.",
        False,
        base_layer="raw",
        expected_revision=None,
    )
    window.refresh()
    window.redo_button.click()
    wait_finished(app, window)
    cleaned = current_info(window.store, session_id, "ai")
    assert cleaned["revision_id"] != original and cleaned["source_layer"] == "edited"
    assert cleaned["source_revision_id"] == edit.revision

    notes = current_info(window.store, session_id, "formatted")
    summary = current_info(window.store, session_id, "summary")
    stale = saved_path(window.store, session_id, "formatted", notes["revision_id"])
    data = json.loads(stale.read_text(encoding="utf-8"))
    data["transformation"]["model_revision"] = "obsolete-model"
    stale.write_text(json.dumps(data), encoding="utf-8")
    window.redo_button.click()
    assert window.job_arguments[0] == "format" and not window.followups
    wait_finished(app, window)
    assert current_info(window.store, session_id, "ai") == cleaned
    assert current_info(window.store, session_id, "summary") == summary
    regenerated = current_info(window.store, session_id, "formatted")
    assert regenerated["revision_id"] != notes["revision_id"]
    assert regenerated["source_revision_id"] == cleaned["revision_id"]


@pytest.fixture
def slow_speech(monkeypatch, window, tmp_path):
    """Transcribe two parts, then wait until the returned file exists."""
    import sys

    go = tmp_path / "go"
    worker = tmp_path / "slow-worker.py"
    worker.write_text(
        "import pathlib, sys, time\nimport audio_transcriber.cli as cli\n"
        "from audio_transcriber.engines import MockSpeechEngine\n"
        "class Slow(MockSpeechEngine):\n"
        "    cuts = 0\n"
        "    def transcribe_samples(self, *args):\n"
        "        self.cuts += 1\n"
        f"        while self.cuts > 2 and not pathlib.Path({str(go)!r}).exists():\n"
        "            time.sleep(0.02)\n"
        "        return super().transcribe_samples(*args)\n"
        "cli.MockSpeechEngine = Slow\n"
        "raise SystemExit(cli.main(sys.argv[1:]))\n"
    )
    monkeypatch.setattr(
        "audio_transcriber.desktop_worker.worker_command",
        lambda args: (sys.executable, [str(worker), *args]),
    )
    window.worker.stop()
    yield go
    go.touch()


def test_cancel_speech_keeps_checkpoint_and_import_mode(
    app, window, tmp_path, slow_speech, monkeypatch
):
    from conftest import write_wav

    window.start_import(write_wav(tmp_path / "cancel.wav", 150))
    deadline = time.monotonic() + 15
    while not getattr(window, "job_percent", None) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    session_id = window.active_id
    assert window.progress.format().startswith("Transcribing:")
    assert window.job_percent > 0
    window.mode_buttons["dictation"].click()
    window.cancel_button.click()
    slow_speech.touch()
    wait_finished(app, window)
    path = window.store.checkpoint_path(session_id)
    assert json.loads(path.read_text(encoding="utf-8"))["completed_chunks"]
    assert window.status_label(window.sessions[session_id]) == "Cancelled"
    assert window.sessions[session_id].diagnostics["cleanup_mode"] == "lecture"
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    window.resume_button.click()
    wait_finished(app, window)
    assert window.sessions[session_id].status == "ready" and not path.exists()
    assert choice(window.cleanup_mode) == "dictation"
    assert window.store.load_transcript(session_id, "ai").transformation["mode"] == "lecture"


@pytest.mark.parametrize("external_resume", [False, True])
def test_trash_after_model_process_dies(app, window, tmp_path, slow_speech, external_resume):
    from conftest import write_wav

    from audio_transcriber.desktop_trash import TrashDialog
    from audio_transcriber.trash import list_trash

    window.start_import(write_wav(tmp_path / "long.wav", 150))
    deadline = time.monotonic() + 30
    checkpoint = {}
    while len(checkpoint.get("completed_chunks", ())) < 2 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
        if window.active_id and window.store.checkpoint_path(window.active_id).exists():
            path = window.store.checkpoint_path(window.active_id)
            try:
                checkpoint = json.loads(path.read_text(encoding="utf-8"))
            except PermissionError:
                continue  # Being replaced by the model process.
    session_id = window.active_id
    # No file is open or changes while a part takes long; only the window protects its job.
    folder = window.store.session_dir(session_id)
    for path in (*folder.iterdir(), folder):
        os.utime(path, (time.time() - 3600,) * 2)
    window._trash_now(session_id)
    window.active_id = None  # Before the new lecture is recognized as the one running.
    window._trash_now(session_id)
    window.active_id = session_id
    assert list_trash(window.store) == [] and folder.is_dir(), window.status.text()

    window.worker.process.kill()
    wait_finished(app, window)
    assert window.store.load_session(session_id).status == "processing"
    if external_resume:
        with lecture_job(folder):
            window.refresh()
            window._trash_now(session_id)
        assert folder.is_dir() and list_trash(window.store) == []
        assert "another program" in window.status.text()
        return
    os.utime(folder)  # It changed only now, but this window knows the job ended.
    window._trash_now(session_id)
    assert session_id not in window.sessions, window.status.text()
    dialog = TrashDialog(window.store, window._trash_changed, window)
    dialog.restore()
    dialog.close()
    saved = window.store.checkpoint_path(session_id)
    assert json.loads(saved.read_text(encoding="utf-8")) == checkpoint

    window.library.setCurrentRow(0)
    assert window.resumable(window.sessions[session_id])
    slow_speech.touch()
    window.resume_selected()
    wait_finished(app, window)
    assert window.store.load_session(session_id).status == "ready", window.status.text()


def test_lecture_resumed_by_another_program_is_not_deleted(app, window, three_second_wav):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = window.sessions[window.active_id]  # This window ran its last job.
    other = window.store.load_session(session.id)
    other.status = "processing"
    window.store.save_session(other)
    window.refresh()
    with lecture_job(window.store.session_dir(session.id)):
        window._trash_now(session.id)
    assert window.store.session_dir(session.id).is_dir()


def test_resume_legacy_recording_with_selected_speech_model(app, window, three_second_wav):
    from audio_transcriber.chunking import DEFAULT_CHUNK_SECONDS, DEFAULT_OVERLAP_SECONDS
    from audio_transcriber.models import Session

    window.store.create_imported_session(
        Session("legacy", "Legacy recording", "recording", three_second_wav.name), three_second_wav
    )
    window.refresh()
    window.library.setCurrentRow(0)
    assert window.resume_button.isEnabled()
    window.resume_selected()
    wait_finished(app, window)
    session = window.store.load_session("legacy")
    assert session.status == "ready", window.status.text()
    assert session.diagnostics["model_id"] == "mock"
    assert session.diagnostics["chunk_seconds"] == DEFAULT_CHUNK_SECONDS
    assert session.diagnostics["overlap_seconds"] == DEFAULT_OVERLAP_SECONDS
    assert session.diagnostics["chunk_strategy"] == "fixed"


def gate_text_model(monkeypatch, window, tmp_path, mode, call=1):
    """Hold one model request open at a known step, with a bounded wait."""
    entered, release = tmp_path / "entered", tmp_path / "release"
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        f"""
import time
from pathlib import Path

class Fixture:
    calls = 0

    def generate(self, text, mode, style):
        if mode == {mode!r}:
            self.calls += 1
            if self.calls == {call}:
                Path({str(entered)!r}).touch()
                end = time.monotonic() + 15
                while not Path({str(release)!r}).exists() and time.monotonic() < end:
                    time.sleep(0.01)
        return '- Second summary.' if mode == 'summary' else text
""",
    )
    return entered, release


def wait_for_file(app, path):
    end = time.monotonic() + 15
    while not path.is_file() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert path.is_file()


@pytest.mark.parametrize(
    ("failed_mode", "retry_command"), [("format", "format"), ("summary", "summarize")]
)
def test_retry_after_reopening_keeps_stages_that_already_finished(
    app, window, three_second_wav, tmp_path, monkeypatch, failed_mode, retry_command
):
    from audio_transcriber.desktop_versions import current_info

    allow_retry = tmp_path / "allow-retry"
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        f"""
from pathlib import Path

class Fixture:
    device = 'CPU'

    def generate(self, text, mode, style):
        if mode == {failed_mode!r} and not Path({str(allow_retry)!r}).exists():
            raise RuntimeError('fixture processing error')
        return '- ' + text if mode == 'format' else text
""",
    )
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    cleaned = current_info(window.store, session_id, "ai")
    notes = current_info(window.store, session_id, "formatted")
    assert cleaned and bool(notes) == (failed_mode == "summary")
    assert not current_info(window.store, session_id, "summary")
    assert window.resume_button.text() == "Retry"
    assert "fixture processing error" in window.status.text()
    window.close()

    reopened = LectureWindow(window.store.data_dir, window.model_root)
    reopened.background_enabled = False
    try:
        assert reopened.resume_button.isEnabled() and reopened.resume_button.text() == "Retry"
        assert "fixture processing error" in reopened.details.text()
        allow_retry.touch()
        reopened.resume_button.click()
        assert reopened.job_arguments[0] == retry_command
        wait_finished(app, reopened)
        assert current_info(reopened.store, session_id, "ai") == cleaned
        formatted = current_info(reopened.store, session_id, "formatted")
        assert formatted["source_revision_id"] == cleaned["revision_id"]
        if notes:
            assert formatted == notes
        summary = current_info(reopened.store, session_id, "summary")
        assert summary["source_revision_id"] == cleaned["revision_id"]
        assert not (reopened.store.session_dir(session_id) / "pending-ai.json").exists()
    finally:
        reopened.close()


def test_cancel_during_notes_keeps_cleanup_and_discards_summary_across_restart(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.desktop_versions import current_info

    entered, release = gate_text_model(monkeypatch, window, tmp_path, "format")
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_for_file(app, entered)
    session_id = window.selected_id()
    cleaned = current_info(window.store, session_id, "ai")
    assert cleaned
    window.cancel_button.click()
    assert "Cancelling" in window.status.text()
    release.touch()
    wait_finished(app, window)
    assert "cancelled" in window.status.text()
    assert not window.resume_button.isVisibleTo(window)
    directory = window.store.session_dir(session_id)
    assert (directory / "raw-transcript.json").exists()
    assert not (directory / "pending-ai.json").exists()
    window.close()

    reopened = LectureWindow(window.store.data_dir, window.model_root)
    try:
        app.processEvents()
        assert not (reopened.paused_jobs or reopened.bg_job or reopened.background)
        assert "Processing cancelled" in reopened.details.text()
        assert current_info(reopened.store, session_id, "ai") == cleaned
        assert not current_info(reopened.store, session_id, "formatted")
        assert not current_info(reopened.store, session_id, "summary")
        reopened.background_enabled = False
        reopened.redo_button.click()
        assert reopened.job_arguments[0] == "format"
        wait_finished(app, reopened)
        assert current_info(reopened.store, session_id, "ai") == cleaned
        assert current_info(reopened.store, session_id, "summary")
    finally:
        reopened.close()


def test_cancel_background_preparation_for_selected_recording(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "medium")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    entered, release = gate_text_model(monkeypatch, window, tmp_path, "format")
    window.background_enabled = True
    window.schedule_background(session_id)
    wait_for_file(app, entered)
    assert window.bg_job[0] == session_id and window.cancel_button.isVisibleTo(window)
    window.cancel_button.click()
    release.touch()
    wait_background(app, window)
    assert not window.cancel_button.isVisibleTo(window)
    assert "Processing cancelled" in window.details.text()
    assert not window.resume_button.isVisibleTo(window)
    assert (window.store.session_dir(session_id) / "summary-transcript.json").exists()


@pytest.mark.parametrize(
    "format_style,mode,long,call",
    [
        ("off", "summary", False, 1),
        ("mixed", "summary", False, 1),
        ("mixed", "format", False, 1),
        ("mixed", "summary", True, 1),
        ("mixed", "summary", True, 2),
    ],
)
def test_pause_cleanup_chain_at_actual_step(
    app, window, three_second_wav, tmp_path, monkeypatch, format_style, mode, long, call
):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    directory = window.store.session_dir(session_id)
    if long:
        raw = directory / "raw-transcript.json"
        payload = json.loads(raw.read_text(encoding="utf-8"))
        payload["segments"] = [
            {"start": i / 100, "end": (i + 1) / 100, "text": "Pumps move water today. " * 40}
            for i in range(20)
        ]
        raw.write_text(json.dumps(payload), encoding="utf-8")
    entered, release = gate_text_model(monkeypatch, window, tmp_path, mode, call)
    install_cleanup_placeholder(window)
    select(window.cleanup_device, "CPU")
    select(window.format_style, format_style)
    window.start_cleanup("light")
    wait_for_file(app, entered)
    window.pause()
    release.touch()
    wait_finished(app, window)
    step = "summarize" if mode == "summary" else "format"
    assert window.paused_jobs[session_id].arguments[0] == step
    if mode == "summary":
        assert ("summary_blocks: " in window.output) == (call > 1)
    assert not (directory / "summary-transcript.json").exists()
    cleaned = window.store.load_transcript(session_id, "ai").transformation["revision_id"]
    select(window.cleanup_device, "AUTO")
    select(window.format_style, "prose")
    window.resume_selected()
    wait_finished(app, window)
    assert session_id not in window.paused_jobs
    assert window.store.load_transcript(session_id, "ai").transformation["revision_id"] == cleaned
    summary = window.store.load_transcript(session_id, "summary")
    assert summary.transformation["style"] == ("structured" if format_style == "off" else "mixed")
    assert summary.provenance.requested_device == "CPU"
    assert (directory / "formatted-transcript.json").exists() == (format_style != "off")
    if format_style != "off":
        assert (
            window.store.load_transcript(session_id, "formatted").transformation["style"] == "mixed"
        )


def test_pause_format_action_keeps_summary_followup(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    install_cleanup_placeholder(window)
    window.start_formatting("prose")
    wait_finished(app, window)
    assert window._layer() == "Formatted"
    entered, release = gate_text_model(monkeypatch, window, tmp_path, "format")
    window.format_choices["structured"].trigger()
    wait_for_file(app, entered)
    window.pause()
    release.touch()
    wait_finished(app, window)
    assert window.paused_jobs[session_id].arguments[0] == "format"
    window.resume_selected()
    wait_finished(app, window)
    for layer in ("formatted", "summary"):
        assert (
            window.store.load_transcript(session_id, layer).transformation["style"] == "structured"
        )
    assert window._layer() == "Formatted"


@pytest.mark.parametrize("action", ["tab", "lecture", "close", "summary", "cleanup", "format"])
def test_unsavable_original_draft_stays_visible(
    app, window, three_second_wav, action, keep_editing_drafts
):
    from PySide6.QtGui import QTextCursor

    window.start_import(three_second_wav)
    wait_finished(app, window)
    if action == "lecture":
        window.start_import(three_second_wav)
        wait_finished(app, window)
    session_id = window.selected_id()
    install_cleanup_placeholder(window)
    if action == "tab":
        window.start_formatting("prose")
        wait_finished(app, window)
        window._show_layer("Raw")
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertBlock()
    cursor.insertText("Extra paragraph in draft.")
    draft = window.transcript.toPlainText()
    assert not window._save_edits()
    if action == "tab":
        window.version_tabs.setCurrentIndex(1)
        assert window.version_tabs.currentIndex() == 0
    elif action == "lecture":
        window.library.setCurrentRow(1 - window.library.currentRow())
    elif action == "close":
        assert not window.close()
    elif action == "summary":
        window.summary_action.trigger()
    elif action == "cleanup":
        window.cleanup_choices["light"].trigger()
    else:
        window.format_choices["mixed"].trigger()
    assert window.selected_id() == session_id
    assert window._layer() == "Raw"
    assert window.transcript.toPlainText() == draft
    assert window.dirty and window.saved_label.text() == "Not saved"
    assert not window.busy
    # The student was asked what to do with the draft, and chose to keep editing.
    assert len(keep_editing_drafts) == 1 and "Not saved yet" in keep_editing_drafts[0]
    window.dirty = False  # The fixture can close without trying to save invalid layout.


@pytest.mark.parametrize("save_fails", [False, True])
def test_summary_published_during_edit_keeps_the_rendered_revision(
    app, window, three_second_wav, tmp_path, monkeypatch, save_fails, keep_editing_drafts
):
    from PySide6.QtGui import QTextCursor

    from audio_transcriber.versions import load_user_text

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    def generate(self, text, mode, style):
        return '- First summary.'
""",
    )
    install_cleanup_placeholder(window)
    window.start_summary()
    wait_finished(app, window)
    first = window.store.load_transcript(session_id, "summary").transformation["revision_id"]
    entered, release = gate_text_model(monkeypatch, window, tmp_path, "summary")
    window.start_summary()
    window.timer.stop()  # Exercise the first refresh in the completion handler.
    wait_for_file(app, entered)
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(" My correction.")
    window.save_timer.stop()

    def out_of_space(*args, **kwargs):
        raise OSError(28, "No space left")

    with monkeypatch.context() as patch:
        if save_fails:
            patch.setattr("audio_transcriber.desktop_ui.save_user_text", out_of_space)
        release.touch()
        wait_finished(app, window)
        if save_fails:
            assert window.dirty
            assert "My correction." in window.transcript.toPlainText()
            assert load_user_text(window.store, session_id, "summary") is None
            window.summary_action.trigger()
            assert not window.busy
            assert "My correction." in window.transcript.toPlainText()
    if save_fails:
        window.show_selected()  # Retry after storage becomes writable.
    current = window.store.load_transcript(session_id, "summary")
    assert current.transformation["revision_id"] != first
    copy = load_user_text(window.store, session_id, "summary")
    assert copy is not None and copy.based_on_revision == first
    assert "My correction." in copy.text
    assert window.transcript.toPlainText() == "Second summary."
    assert not window.dirty


def test_bad_trash_entries_do_not_stop_the_app(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from audio_transcriber.desktop_trash import TrashDialog
    from audio_transcriber.models import Session
    from audio_transcriber.storage import SessionStore
    from audio_transcriber.trash import trash_dir, trash_lecture

    store = SessionStore(tmp_path / "library")
    dates = {"good": None, "naive": "2026-11-30T10:00:00", "future": "9999-12-31T00:00:00Z"}
    dates |= {"word": "yesterday", "number": 5, "expired": "2026-02-01T00:00:00+00:00"}
    for name, date in dates.items():
        store.create(Session(name, name, "ready", "a.wav"))
        trash_lecture(store, name)
        record = trash_dir(store) / f"{name}.json"
        if date is not None:
            value = json.loads(record.read_text(encoding="utf-8")) | {"deleted_at": date}
            record.write_text(json.dumps(value), encoding="utf-8")
    foreign = trash_dir(store) / "lec1 - Copy"
    foreign.mkdir()
    record = trash_dir(store) / "good.json"
    value = json.loads(record.read_text(encoding="utf-8")) | {"size_bytes": 10**400}
    record.write_text(json.dumps(value), encoding="utf-8")
    os.utime(foreign, (time.time() - 40 * 86400,) * 2)
    result = LectureWindow(tmp_path / "library", tmp_path / "models")
    assert result.status.text().startswith("Removed 1 lecture(s)")
    dialog = TrashDialog(result.store, result._trash_changed, result)
    texts = [dialog.list.item(row).text() for row in range(dialog.list.count())]
    assert sorted(t.splitlines()[0] for t in texts) == ["future", "good", "naive", "number", "word"]
    assert sum("Deletion date unknown" in t for t in texts) == 1  # The others start again.
    dialog.restore()
    assert result.status.text().startswith("Restored")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    dialog.empty()
    assert result.status.text() == "Permanently deleted 4 lecture(s)."
    assert list(trash_dir(store).iterdir()) == [foreign]
    dialog.close()
    result.close()


def test_damaged_history_record_does_not_break_the_cleanup_and_format_menus(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        "class Fixture:\n    def generate(self, text, mode, style):\n        return text\n",
    )
    window.start_import(three_second_wav)
    wait_finished(app, window)
    install_cleanup_placeholder(window)
    session_id = window.selected_id()
    for folder in ("ai-cleanup-history", "formatting-history", "summary-history"):
        history = window.store.session_dir(session_id) / folder
        history.mkdir()
        (history / "damaged.json").write_text('{"transformation": null}')
    window.pick_cleanup("light")
    wait_finished(app, window)
    window.pick_format("structured")
    wait_finished(app, window)
    layers = window._existing_layers(window.sessions[session_id])
    assert layers["AI"] and layers["Formatted"], window.status.text()


def wait_playing(app, player):
    from PySide6.QtMultimedia import QMediaPlayer

    deadline = time.monotonic() + 5
    while (
        player.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
        and time.monotonic() < deadline
    ):
        app.processEvents()
        time.sleep(0.01)
    return player.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState


def test_clicking_a_notes_time_plays_its_passage_and_typed_copies_keep_it(
    app, window, three_second_wav, monkeypatch
):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    from audio_transcriber.versions import load_user_text

    window.player.audio.setMuted(True)
    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    assert window.layer.currentText() == "Formatted"
    wait_seekable(app, window.player)
    document = window.transcript.document()
    link = document.firstBlock()
    assert link.text() == "▶ 0:00"
    assert link.begin().fragment().charFormat().anchorHref() == "seek:0.00"
    played = []
    window.transcript.play.connect(played.append)
    window.show()
    # Clicking plain text only moves the cursor.
    text_rect = window.transcript.cursorRect(QTextCursor(document.lastBlock()))
    QTest.mouseClick(
        window.transcript.viewport(), Qt.MouseButton.LeftButton, pos=text_rect.center()
    )
    app.processEvents()
    assert played == []
    assert not window.player.player.isPlaying()
    rect = window.transcript.cursorRect(QTextCursor(link))
    point = QPoint(rect.right() + 4, rect.center().y())
    QTest.mouseClick(window.transcript.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert played == [0.0]
    assert wait_playing(app, window.player)
    window.player.player.stop()
    # Ctrl+Enter plays from the time before the text cursor.
    keyboard = []
    monkeypatch.setattr(window, "play_from", keyboard.append)
    cursor = QTextCursor(document)
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)
    QTest.keyClick(window.transcript, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert keyboard == [0.0]
    assert window.transcript.toPlainText() == "▶ 0:00\nsynthetic transcript"  # No new line.
    # A typed copy keeps the link, so the time still plays after an edit.
    window.transcript.insertPlainText(" My addition.")
    assert window._save_edits()
    assert (
        "[▶ 0:00](seek:0.00)"
        in load_user_text(window.store, window.selected_id(), "formatted").text
    )
    window.rendered_key = None
    window.show_selected()
    first = window.transcript.document().firstBlock()
    assert first.begin().fragment().charFormat().anchorHref() == "seek:0.00"
    # Copy all leaves the links out, so a pasted copy has no dead links.
    window.copy_all()
    clipboard = QApplication.clipboard().mimeData()
    assert "▶" not in clipboard.text() and "synthetic transcript My addition." in clipboard.text()
    assert "seek:" not in clipboard.html()
    window.hide()


def test_each_notes_heading_of_a_saved_lecture_plays_from_its_own_time(
    app, window, three_second_wav, monkeypatch
):
    import json

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    from audio_transcriber.desktop_ui import play_links

    window.player.audio.setMuted(True)
    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    wait_seekable(app, window.player)
    # A lecture saved before 0.5.0: one notes block with two headings, nothing else saved.
    directory = window.store.session_dir(window.selected_id())
    spoken = ["Welcome everyone.", "Good to see you.", "Right then.", "Moving on."]
    spoken += ["Next part.", "Valves control the pressure."]
    for layer, segments in (
        ("raw", [(i * 0.5, i * 0.5 + 0.5, line) for i, line in enumerate(spoken)]),
        (
            "formatted",
            [
                (
                    0.0,
                    3.0,
                    "## Introduction\n\n- Welcome everyone\n\n"
                    "## Valves\n\n- Valves control the pressure",
                )
            ],
        ),
    ):
        path = directory / f"{layer}-transcript.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["segments"] = [{"start": s, "end": e, "text": t} for s, e, t in segments]
        path.write_text(json.dumps(saved), encoding="utf-8")
    window.rendered_key = None
    window.show_selected()
    document = window.transcript.document()
    links = play_links(document)
    assert [href for _, _, href in links] == ["seek:0.00", "seek:1.50"]
    played = []
    window.transcript.play.connect(played.append)
    window.show()
    second = document.findBlock(links[1][0])
    rect = window.transcript.cursorRect(QTextCursor(second))
    QTest.mouseClick(
        window.transcript.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(rect.right() + 4, rect.center().y()),
    )
    assert played == [1.5]
    assert wait_playing(app, window.player)
    assert window.player.player.position() >= 1400
    window.player.player.stop()
    # Ctrl+Enter on a heading plays from that heading's own time, below it.
    keyboard = []
    monkeypatch.setattr(window, "play_from", keyboard.append)
    window.transcript.setTextCursor(QTextCursor(second.previous()))
    assert window.transcript.textCursor().block().text() == "Valves"
    QTest.keyClick(window.transcript, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert keyboard == [1.5]
    window.hide()


def test_a_summary_reads_as_prose_without_play_links_even_in_older_copies(
    app, window, three_second_wav, monkeypatch
):
    from audio_transcriber.desktop_ui import play_links
    from audio_transcriber.versions import load_user_text, save_user_text

    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    directory = window.store.session_dir(session_id)
    spoken = ["Welcome everyone.", "Valves control the pressure."]
    raw = json.loads((directory / "raw-transcript.json").read_text(encoding="utf-8"))
    raw["segments"] = [
        {"start": i * 0.5, "end": i * 0.5 + 0.5, "text": line} for i, line in enumerate(spoken)
    ]
    (directory / "raw-transcript.json").write_text(json.dumps(raw), encoding="utf-8")
    summary = json.loads((directory / "formatted-transcript.json").read_text(encoding="utf-8"))
    summary["segments"] = [
        {
            "start": 0.0,
            "end": 3.0,
            "text": "Valves control the pressure at 2:00 each day, and budget needs a vote.",
        }
    ]
    summary["transformation"] = {**summary.get("transformation", {}), "revision_id": "sum1"}
    (directory / "summary-transcript.json").write_text(json.dumps(summary), encoding="utf-8")
    window._show_layer("Summary")
    window.rendered_key = None
    window.show_selected()
    document = window.transcript.document()
    assert not play_links(document)
    assert "2:00 each day" in window.transcript.toPlainText()  # Ordinary times stay.
    keyboard = []
    monkeypatch.setattr(window, "play_from", keyboard.append)
    window.play_from_cursor()
    assert keyboard == [] and "no time" in window.status.text()

    # A copy typed over an older summary kept its links: they stay saved, unseen.
    older = "[▶ 0:01](seek:0.50) Valves control the pressure."
    save_user_text(window.store, session_id, "summary", older, None, based_on_revision="sum1")
    window.rendered_key = None
    window.show_selected()
    assert window.transcript.toPlainText() == "Valves control the pressure."
    assert not window.dirty
    kept = load_user_text(window.store, session_id, "summary", based_on_revision="sum1")
    assert kept is not None and kept.text == older
    window.copy_all()
    assert "▶" not in QApplication.clipboard().text()


def test_transcript_tab_times_play_copy_and_survive_typing(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    from audio_transcriber.versions import load_user_text

    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    window._show_layer("AI")
    assert window.transcript.toPlainText() == "▶ 0:00 Synthetic transcript."
    window.copy_all()
    clipboard = QApplication.clipboard().mimeData()
    assert clipboard.text() == "Synthetic transcript." and "seek:" not in clipboard.html()
    keyboard = []
    monkeypatch.setattr(window, "play_from", keyboard.append)
    window.transcript.setFocus()
    cursor = QTextCursor(window.transcript.document())
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)
    QTest.keyClick(window.transcript, Qt.Key.Key_Enter, Qt.KeyboardModifier.ControlModifier)
    assert keyboard == [0.0]
    QTest.keyClicks(window.transcript, " Mine.")
    assert window._save_edits()
    typed = load_user_text(window.store, window.selected_id(), "ai").text
    assert typed == "[▶ 0:00](seek:0.00) Synthetic transcript. Mine."
    window.rendered_key = None
    window.show_selected()
    assert window.transcript.toPlainText() == "▶ 0:00 Synthetic transcript. Mine."
    assert window.transcript.linked_text() == typed
    destination = tmp_path / "typed.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(destination), ""))
    window.export_as("text")
    assert destination.read_text(encoding="utf-8") == "Synthetic transcript. Mine.\n"


@pytest.mark.parametrize("markdown", [False, True])
def test_typing_right_after_a_time_does_not_extend_it(app, markdown):
    from PySide6.QtGui import QTextCursor, QTextDocument
    from PySide6.QtTest import QTest

    from audio_transcriber.desktop_ui import TranscriptBox, style_markdown

    box = TranscriptBox()
    if markdown:
        style_markdown(box.document(), "[▶ 0:00](seek:0.00)\n\nNotes.", box.palette())
    else:
        box.show_linked_text("[▶ 0:00](seek:0.00) Words.")
    for position, typed in ((len("▶ 0:00"), "X"), (0, "Y")):
        cursor = QTextCursor(box.document())
        cursor.setPosition(position)
        box.setTextCursor(cursor)
        QTest.keyClicks(box, typed)
    if markdown:
        saved = box.document().toMarkdown(QTextDocument.MarkdownFeature.MarkdownNoHTML)
        assert saved.startswith("Y[▶ 0:00](seek:0.00)X\n")
    else:
        assert box.linked_text() == "Y[▶ 0:00](seek:0.00)X Words."
    box.deleteLater()


def test_older_typed_copies_and_plain_text_without_times_still_load(app, window, three_second_wav):
    from audio_transcriber.versions import save_user_text

    window.format_style.setCurrentIndex(window.format_style.findData("prose"))
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    save_user_text(window.store, session_id, "formatted", "My notes, typed before 0.5.0.\n", None)
    window.rendered_key = None
    window.show_selected()
    assert window.transcript.toPlainText() == "My notes, typed before 0.5.0."
    assert window.transcript.link_before_cursor() is None
    window.play_from_cursor()  # Nothing to play from: says so instead of failing.
    assert "no time" in window.status.text()


def test_quitting_ends_the_model_process(app, tmp_path):
    (tmp_path / "models").mkdir()
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    window.worker.load([])
    deadline = time.monotonic() + 15
    while not window.worker.running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert window.worker.running
    process = window.worker.process
    window.close()
    assert not window.worker.running
    assert process.exitStatus() == process.ExitStatus.NormalExit  # It exited; not killed.


def test_dictation_level_comes_from_the_receiving_program(app, window, dictation):
    from audio_transcriber.insertion import FocusTarget

    install_cleanup_placeholder(window)
    select(dictation.cleanup, "medium")
    dictation.intended = FocusTarget(1, 2, "WINWORD.EXE", True)
    assert dictation.take_cleanup() == ("medium", "Word")
    dictation.intended = FocusTarget(1, 2, "olk.exe", True, focus_application="msedgewebview2.exe")
    assert dictation.take_cleanup() == ("medium", "Outlook")
    dictation.intended = FocusTarget(1, 2, "chrome.exe", True)
    assert dictation.take_cleanup() == ("medium", "no rule for chrome.exe")
    dictation.intended = None  # Record a copy: no receiving program.
    assert dictation.take_cleanup() == ("medium", "dictation setting")
    assert dictation.rules.isEnabled() and dictation.rules_note.isHidden()
    assert dictation.uses_cleanup()
    # With AI features off every program gets Off; the rules stay but do nothing.
    window.set_ai_enabled(False)
    dictation.intended = FocusTarget(1, 2, "WINWORD.EXE", True)
    assert dictation.take_cleanup() == ("off", "AI features are off")
    assert not dictation.rules.isEnabled() and not dictation.add_rule.isEnabled()
    assert not dictation.rules_note.isHidden()
    assert "AI features are off" in dictation.rules_note.text()
    assert dictation.rules.rowCount() == len(dictation.app_rules) > 0
    assert not any(item["kind"] == "cleanup" for item in window.model_selection())


def test_dictation_program_rules_edit_save_and_restore(app, window, dictation, monkeypatch):
    from audio_transcriber.desktop_dictation import DictationWindow
    from audio_transcriber.dictation import DEFAULT_APP_RULES

    install_cleanup_placeholder(window)
    select(dictation.cleanup, "medium")
    monkeypatch.setattr(
        "audio_transcriber.desktop_dictation.QInputDialog.getText",
        lambda *args: ("Notion.exe", True),
    )
    dictation.add_program()
    row = dictation.rules.rowCount() - 1
    assert dictation.app_rules[row] == ("Notion.exe", "medium")
    select(dictation.rules.cellWidget(row, 1), "heavy")
    dictation.add_program()  # The same program again selects its row, not a second rule.
    assert dictation.rules.rowCount() == row + 1
    dictation.rules.item(0, 0).setText("winword")  # Edit the first program's name.
    assert dictation.app_rules[0] == ("winword", "medium")
    dictation.rules.item(1, 0).setText("WINWORD.EXE")  # A duplicate is refused.
    assert dictation.app_rules[1] == ("OUTLOOK.EXE", "medium")
    dictation.rules.selectRow(1)
    dictation.remove_program()
    assert all(p != "OUTLOOK.EXE" for p, _ in dictation.app_rules)
    saved = json.loads(dictation.settings_path.read_text(encoding="utf-8"))
    assert {"program": "Notion.exe", "level": "heavy"} in saved["app_rules"]
    assert saved["app_rules"][0] == {"program": "winword", "level": "medium"}
    reopened = DictationWindow(window)
    assert reopened.app_rules == dictation.app_rules
    assert reopened.rules.rowCount() == len(dictation.app_rules)
    reopened.close()
    monkeypatch.setattr(
        "audio_transcriber.desktop_dictation.QMessageBox.question",
        lambda *args: QMessageBox.StandardButton.Yes,
    )
    dictation.restore_default_rules()
    assert dictation.app_rules == list(DEFAULT_APP_RULES)
    saved = json.loads(dictation.settings_path.read_text(encoding="utf-8"))
    assert len(saved["app_rules"]) == len(DEFAULT_APP_RULES)


def test_dictation_rule_sets_the_jobs_cleanup_level(app, window, dictation, three_second_wav):
    from audio_transcriber.insertion import FocusTarget, InsertResult

    class Native:
        def insert(self, text, target, allowed):
            return InsertResult(True, text)

    # Light would fail with the placeholder model; the VS Code rule (Off) is what runs.
    install_cleanup_placeholder(window)
    select(dictation.cleanup, "light")
    dictation.native = Native()
    dictation.intended = FocusTarget(1, 2, "Code.exe", True)
    prepare_dictation(dictation, three_second_wav)
    wait_finished(app, dictation)
    assert "input sent" in dictation.status.text()
    assert "Cleanup: Off (VS Code)" in dictation.status.text()
    record = dictation.history.records()[0]
    assert (record["status"], record["cleanup"], record["cleanup_reason"]) == (
        "ready",
        "off",
        "VS Code",
    )
    assert "Off (VS Code)" in dictation.results.item(0).text()


def write_take(root, ident, created):
    from audio_transcriber.storage import atomic_json

    (root / "jobs" / ident).mkdir(parents=True)
    (root / "jobs" / ident / "recording.wav").write_bytes(b"RIFF")
    atomic_json(
        root / "history" / f"{ident}.json",
        {"id": ident, "created_at": created.isoformat(), "text": ident, "session_id": ""},
    )


def test_old_dictation_takes_are_deleted_at_startup(app, tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from audio_transcriber.desktop_ui import DICTATION_PRUNE_MS

    now = datetime(2027, 3, 1, tzinfo=UTC)
    monkeypatch.setattr("audio_transcriber.dictation._now", lambda: now)
    root = tmp_path / "library" / "dictation"
    write_take(root, "old", now - timedelta(days=31))
    write_take(root, "new", now - timedelta(days=2))
    window = LectureWindow(tmp_path / "library", tmp_path / "models")
    try:
        # 30 days applies without a saved setting, as for libraries from 0.5.0.
        assert [p.stem for p in (root / "history").glob("*.json")] == ["new"]
        assert [p.name for p in (root / "jobs").iterdir()] == ["new"]
        assert window.dictation_prune_timer.isActive()
        assert window.dictation_prune_timer.interval() == DICTATION_PRUNE_MS == 3_600_000
        # Later checks (hourly) use the same rule.
        monkeypatch.setattr("audio_transcriber.dictation._now", lambda: now + timedelta(days=29))
        assert window.prune_dictation() == 1
        assert not list((root / "history").glob("*.json"))
    finally:
        window.close()


def test_corrupt_retention_policy_after_never_keeps_old_takes_at_startup(
    app, tmp_path, monkeypatch, registered_shortcuts
):
    from datetime import UTC, datetime, timedelta

    library, models = tmp_path / "library", tmp_path / "models"
    root = library / "dictation"
    window = LectureWindow(library, models)
    window.open_dictation()
    dictation = window.dictation_window
    dictation.keep_days.setCurrentIndex(dictation.keep_days.findData(0))
    write_take(root, "old", datetime.now(UTC) - timedelta(days=365))
    assert window.prune_dictation() == 0
    window.close()
    (root / "settings.json").write_text('{"history_days":', encoding="utf-8")

    window = LectureWindow(library, models)
    try:
        recording = root / "jobs" / "old" / "recording.wav"
        assert recording.read_bytes() == b"RIFF"
        assert (root / "history" / "old.json").is_file()
        window.tray_preference = "on"
        window.open_desktop()  # Registering shortcuts also saves dictation settings.
        assert window.prune_dictation() == 0
        assert recording.is_file()
        dictation = window.dictation_window
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        dictation.clear_history()
        assert not dictation.history.records()
        assert not recording.exists()
    finally:
        window.close()


def test_dictation_history_setting_and_clear_now(app, window, dictation, monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    write_take(dictation.root, "week-old", now - timedelta(days=8))
    write_take(dictation.root, "today", now)
    dictation._refresh_history()
    assert dictation.keep_days.currentData() == 30
    dictation.keep_days.setCurrentIndex(dictation.keep_days.findData(7))
    saved = json.loads(dictation.settings_path.read_text(encoding="utf-8"))
    assert saved["history_days"] == 7
    assert [r["id"] for r in dictation.history.records()] == ["today"]
    assert dictation.results.count() == 1
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(
        "audio_transcriber.desktop_dictation.QMessageBox.question", lambda *args: answers.pop(0)
    )
    dictation.clear_history()
    assert dictation.history.records()
    dictation.clear_history()
    assert not dictation.history.records() and dictation.results.count() == 0
    assert "Deleted 1 dictation take" in dictation.status.text()
    dictation.keep_days.setCurrentIndex(dictation.keep_days.findData(0))
    write_take(dictation.root, "ancient", now - timedelta(days=4000))
    assert window.prune_dictation() == 0  # Never.


def test_separator_draft_survives_navigation_export_and_save_failure(
    app, window, three_second_wav, tmp_path, monkeypatch, keep_editing_drafts
):
    from PySide6.QtGui import QTextCursor

    from audio_transcriber import editing

    for _ in range(2):
        window.start_import(three_second_wav)
        wait_finished(app, window)
    sid = window.selected_id()
    store = window.store
    raw = store.session_dir(sid) / "raw-transcript.json"
    payload = json.loads(raw.read_text("utf-8"))
    payload["segments"] = [
        {"start": 0, "end": 1, "text": "First"},
        {"start": 1, "end": 3, "text": "Second"},
    ]
    raw.write_text(json.dumps(payload), encoding="utf-8")
    window.rendered_key = None
    window.show_selected()
    cursor = QTextCursor(window.transcript.document().findBlockByNumber(1))
    cursor.insertText("Professor Okafor")
    draft = window.transcript.toPlainText()
    destination = tmp_path / "corrected.txt"
    asked = []

    def choose(*args):
        asked.append(args[2])
        return str(destination), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.export_as("text")
    window.library.setCurrentRow(1 - window.library.currentRow())
    assert window.selected_id() == sid
    assert not window.close()
    assert window.dirty and window.transcript.toPlainText() == draft
    assert not asked and not destination.exists()
    assert len(keep_editing_drafts) == 3  # Export, the other lecture, and closing asked.
    assert not store.load_session(sid).edited_transcript
    corrected = draft.replace("First\nProfessor Okafor\n", "First Professor Okafor\n\n")
    window.transcript.setPlainText(corrected.replace("Second", "Corrected second"))
    real_write = editing.atomic_json
    writes = []

    def fail_second(path, value):
        writes.append(path)
        if len(writes) == 2:
            raise OSError("disk full")
        real_write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(editing, "atomic_json", fail_second)
        assert not window._save_edits() and window.dirty
        assert not store.load_session(sid).edited_transcript
    window.export_as("text")
    assert "Professor Okafor" in destination.read_text("utf-8")
    assert "Edited" in asked[0] and window._layer() == "Edited"
    window.close()
    reopened = LectureWindow(store.data_dir)
    try:
        assert "Corrected second" in reopened.transcript.toPlainText()
        assert "Professor Okafor" in reopened.transcript.toPlainText()
        assert store.load_transcript(sid, "raw").segments[0].text == "First"
    finally:
        reopened.close()


def test_batch_import_rejected_without_model_and_failed_start_keeps_no_stale_tail(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent

    files = [tmp_path / f"{letter}.wav" for letter in "ABC"]
    for path in files:
        path.write_bytes(three_second_wav.read_bytes())
    window.model.setCurrentIndex(0)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in files[:2]])
    drop = QDropEvent(
        QPointF(),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    window.dropEvent(drop)
    assert drop.isAccepted() and not window.import_queue
    assert "select the files again" in window.status.text()
    select(window.model, "mock")

    def failed():
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(window, "_save_settings", failed)
        window.queue_imports(files[:2])
    assert not window.import_queue and "disk full" in window.status.text()
    window.queue_imports(files[2:])
    wait_finished(app, window)
    assert [s.title for s in window.sessions.values()] == ["C.wav"]


def test_resume_summary_requires_ai_after_reopen(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    sid = window.selected_id()
    entered, release = gate_text_model(monkeypatch, window, tmp_path, "summary")
    install_cleanup_placeholder(window)
    window.start_summary("mixed")
    wait_for_file(app, entered)
    window.pause()
    release.touch()
    wait_finished(app, window)
    window.set_ai_enabled(False)
    window.resume_selected()
    assert not window.processing
    window.close()
    reopened = LectureWindow(window.store.data_dir, window.model_root)
    try:
        assert sid in reopened.paused_jobs and not reopened.resume_button.isEnabled()
        reopened.resume_selected()
        path = reopened.store.session_dir(sid) / "summary-transcript.json"
        assert not reopened.processing and not path.exists()
        reopened.set_ai_enabled(True)
        reopened.resume_selected()
        wait_finished(app, reopened)
        assert path.is_file() and sid not in reopened.paused_jobs
        assert not (path.parent / "pending-ai.json").exists()
    finally:
        reopened.close()


def test_regenerate_from_edited_revision_ignores_older_cache(
    app, window, three_second_wav, tmp_path, monkeypatch
):
    from audio_transcriber.editing import current_revision
    from audio_transcriber.versions import saved_results

    use_fixture_model(
        monkeypatch,
        window,
        tmp_path,
        """
class Fixture:
    def generate(self, text, mode, style):
        return "- " + text if mode == "summary" else text
""",
    )
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    select(window.format_style, "prose")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    sid = window.selected_id()
    store = window.store
    raw = store.load_transcript(sid, "raw")
    window._show_layer("Formatted")
    window.transcript.setPlainText("My own study notes")
    assert window._save_edits()
    window._show_layer("Raw")
    window.transcript.setPlainText(
        window.transcript.toPlainText().replace("synthetic transcript", "Professor Okafor")
    )
    window.pick_format("prose")
    wait_finished(app, window)
    edit = current_revision(store, sid)
    assert edit
    for layer in ("formatted", "summary"):
        t = store.load_transcript(sid, layer)
        assert "Professor Okafor" in t.text
        assert t.transformation["source_revision_id"] == edit
        assert t.transformation["source_layer"] == "edited"
        assert next(r for r in saved_results(store, sid, layer) if r.is_current).source_available
    # Switching style on Notes must not reintroduce the old AI cleanup.
    window._show_layer("Formatted")
    window.start_summary("mixed")
    wait_finished(app, window)
    assert "Professor Okafor" in store.load_transcript(sid, "summary").text
    window.pick_cleanup("light")
    wait_finished(app, window)
    ai = store.load_transcript(sid, "ai")
    assert ai.transformation["source_revision_id"] == edit
    assert ai.transformation["source_layer"] == "edited"
    for layer in ("ai", "formatted", "summary"):
        assert "Professor Okafor" in store.load_transcript(sid, layer).text
    assert store.load_transcript(sid, "raw") == raw
    assert store.load_transcript(sid, "edited").segments[0].start == raw.segments[0].start
    window._show_layer("Formatted")
    file = tmp_path / "notes.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(file), ""))
    window.export_as("text")
    assert "Professor Okafor" in file.read_text("utf-8")
    assert "My own study notes" in (store.session_dir(sid) / "formatted-user.json").read_text(
        "utf-8"
    )
    window.close()
    reopened = LectureWindow(store.data_dir)
    try:
        assert "Professor Okafor" in reopened.transcript.toPlainText()
    finally:
        reopened.close()


def test_bad_restart_record_does_not_hide_the_recording(window, app, three_second_wav):
    window.start_import(three_second_wav)
    wait_finished(app, window)
    sid = window.selected_id()
    store = window.store
    window.close()
    path = store.session_dir(sid) / "pending-ai.json"
    path.write_text(
        json.dumps(
            {
                "arguments": ["cleanup", sid, "--model", window.cleanup_model.currentData()],
                "followups": [],
                "device": "CPU",
                "keep_layer": "",
            }
        ),
        encoding="utf-8",
    )
    reopened = LectureWindow(store.data_dir)
    try:
        assert "Could not read the saved processing step" in reopened.status.text()
        assert not reopened.paused_jobs and not reopened.resume_button.isEnabled()
        assert "synthetic transcript" in reopened.transcript.toPlainText()
    finally:
        reopened.close()


def test_export_filename_and_subtitle_timing(window, app, three_second_wav, tmp_path, monkeypatch):
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session = window.sessions[window.selected_id()]
    session.title = "Physics: Energy / work?.wav"
    asked = []

    def choose(*args):
        asked.append(args[2])
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window._show_layer("Raw")
    window.export_as("srt")
    window._show_layer("AI")
    assert "Approximate" in window.export_actions["srt"].toolTip()
    window.export_as("srt")
    window.transcript.setPlainText("My replacement")
    assert window._save_edits()
    window.export_as("srt")
    window.export_as("text")
    assert asked == [
        "Physics Energy work - Original.srt",
        "Physics Energy work - Transcript.srt",
        "Physics Energy work - Transcript (edited copy).txt",
    ]


@pytest.mark.parametrize("layer", ["Summary", "Formatted", "AI"])
def test_an_edited_copy_stays_reachable_after_regenerating(
    app, window, three_second_wav, tmp_path, monkeypatch, layer
):
    from PySide6.QtGui import QTextCursor

    from audio_transcriber.export import prepare_export
    from audio_transcriber.versions import load_user_text, saved_results

    stored = {"Summary": "summary", "Formatted": "formatted", "AI": "ai"}[layer]
    use_fixture_model(monkeypatch, window, tmp_path, NOTES_FIXTURE)
    install_cleanup_placeholder(window)
    select(window.cleanup_style, "light")
    select(window.format_style, "mixed")
    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()

    def regenerate() -> None:
        if layer == "Summary":
            window.start_summary()
        elif layer == "Formatted":
            window.start_formatting("mixed")
        else:
            window.start_cleanup("light")
        wait_finished(app, window)
        window._show_layer(layer)

    if layer == "Summary":
        regenerate()  # Make a summary to edit.
    window._show_layer(layer)
    cursor = window.transcript.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    window.transcript.setTextCursor(cursor)
    window.transcript.insertPlainText(" My own sentence.")
    assert window._save_edits()
    edited_on = window.rendered_ai_rev
    regenerate()
    newer = window.rendered_ai_rev
    assert newer != edited_on
    assert "My own sentence." not in window.transcript.toPlainText()
    # The newer version says an edited copy exists and opens it on request.
    assert "edited an earlier" in window.details.text()
    assert window.other_copy_button.isVisibleTo(window)
    assert window.other_copy_button.text() == "Open my edited copy"
    window.other_copy_button.click()
    assert "My own sentence." in window.transcript.toPlainText()
    assert window.showing_copy and window.rendered_ai_rev == edited_on
    exported = prepare_export(
        window.store, session_id, stored, "text", based_on_revision=window.rendered_ai_rev
    )
    assert "My own sentence." in exported
    # Typing in the opened copy saves to it; the newer AI version stays current.
    window.transcript.insertPlainText(" More.")
    assert window._save_edits()
    copy = load_user_text(window.store, session_id, stored, based_on_revision=edited_on)
    assert copy is not None and "More." in copy.text
    assert load_user_text(window.store, session_id, stored, based_on_revision=newer) is None
    revisions = {r.revision_id for r in saved_results(window.store, session_id, stored)}
    assert {edited_on, newer} <= revisions  # Neither version is merged or deleted.
    # And the newer AI version is one click away.
    assert window.other_copy_button.text() == "Show the newer AI version"
    window.other_copy_button.click()
    assert window.rendered_ai_rev == newer and not window.showing_copy
    assert "My own sentence." not in window.transcript.toPlainText()


def test_job_timer_refreshes_only_when_something_changed(window, monkeypatch):
    from audio_transcriber.models import Session

    session = Session("one", "First", "processing", "a.wav")
    window.store.create(session)
    for _ in range(3):
        window._poll_job()  # Finds the lecture, then recognizes it as the running one.
    assert window.active_id == "one"
    refreshed = []
    refresh = window.refresh
    monkeypatch.setattr(window, "refresh", lambda: refreshed.append(1) or refresh())
    window._poll_job()
    assert refreshed == []
    session.title = "Renamed elsewhere"
    window.store.save_session(session)
    window._poll_job()
    window._poll_job()
    assert len(refreshed) == 1 and "Renamed" in window.library.item(0).text()
    window.ai_stage = "Writing notes"
    window._poll_job()
    assert len(refreshed) == 2
    # An unreadable record may be a file being replaced: every tick looks again.
    (window.store.session_dir("one") / "session.json").write_text("{")
    window._poll_job()
    window._poll_job()
    assert len(refreshed) == 4


@pytest.fixture
def shown_notes(app, window, three_second_wav):
    """A lecture showing its Notes, and a function that replaces them as a job would."""
    from audio_transcriber.storage import atomic_json

    window.start_import(three_second_wav)
    wait_finished(app, window)
    folder = window.store.session_dir(window.selected_id())
    raw = json.loads((folder / "raw-transcript.json").read_text(encoding="utf-8"))

    def replace_notes(revision, text):
        notes = raw | {
            "segments": [{"start": 0.0, "end": 3.0, "text": text}],
            "transformation": {"revision_id": revision, "style": "mixed", "source_layer": "raw"},
        }
        atomic_json(folder / "formatted-transcript.json", notes)

    replace_notes("first", "## Pumps\n\nfirst notes")
    window.refresh()
    window._show_layer("Formatted")
    window.show_selected()
    assert "first notes" in window.transcript.toPlainText()
    return replace_notes


def test_notes_replaced_while_being_read_are_shown_at_the_next_refresh(
    window, shown_notes, monkeypatch
):
    shown_notes("second", "## Pumps\n\nsecond notes")
    load = window.store.load_transcript
    replaced = []

    def load_then_replace(session_id, layer):
        transcript = load(session_id, layer)
        if layer == "formatted" and not replaced:
            replaced.append(True)
            shown_notes("third", "## Pumps\n\nthe third notes")
        return transcript

    monkeypatch.setattr(window.store, "load_transcript", load_then_replace)
    window.refresh()
    window.refresh()
    assert replaced and "the third notes" in window.transcript.toPlainText()


def test_a_briefly_unreadable_transcript_comes_back_at_the_next_tick(
    window, shown_notes, monkeypatch
):
    load = window.store.load_transcript
    failures = [PermissionError(13, "in use")]

    def fail_once(session_id, layer):
        if layer == "formatted" and failures:
            raise failures.pop()
        return load(session_id, layer)

    window._poll_job()
    monkeypatch.setattr(window.store, "load_transcript", fail_once)
    window.ai_stage = "Writing summary"
    window._poll_job()
    assert "Could not read transcript" in window.transcript.toPlainText()
    window._poll_job()
    assert "first notes" in window.transcript.toPlainText()


def test_delete_waits_for_a_history_pass_on_the_lecture(app, window, three_second_wav, monkeypatch):
    import threading

    from audio_transcriber import retention

    window.start_import(three_second_wav)
    wait_finished(app, window)
    session_id = window.selected_id()
    entered = threading.Event()
    plan = retention._plan_lecture

    def slow_plan(*args, **kwargs):
        entered.set()
        time.sleep(0.3)
        return plan(*args, **kwargs)

    monkeypatch.setattr(retention, "_plan_lecture", slow_plan)
    window.history_days = 30
    window.prune_history()
    assert entered.wait(5)
    window._trash_now(session_id)
    deadline = time.monotonic() + 10
    while window.history_pass is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert session_id not in window.sessions, window.status.text()


def test_start_cue_is_excluded_before_live_audio(dictation, feed_dictation, monkeypatch):
    d = dictation
    monkeypatch.setattr(d.cues, "begin", lambda: True)
    monkeypatch.setattr(d.cues, "starting", lambda: True)
    d.start_recording(insert=False)
    assert d.state == "preparing" and d.mic.discarding
    feed_dictation(4800)
    assert d.mic.bytes_written == 0 and d.live_take is None
    d.mic.stream.data = b"\x01\x00" * 80
    monkeypatch.setattr(d.cues, "starting", lambda: False)
    d._tick()
    assert d.state == "recording" and not d.mic.discarding
    assert not d.mic.stream.data
    feed_dictation(640)
    d.cancel()
    assert (d.job / "capture.pcm").read_bytes() == b"\x00\x20" * 640


def test_cancel_during_start_cue_closes_mic_without_saving_audio(
    dictation, feed_dictation, monkeypatch
):
    d = dictation
    monkeypatch.setattr(d.cues, "begin", lambda: True)
    monkeypatch.setattr(d.cues, "starting", lambda: True)
    d.start_recording(insert=False)
    feed_dictation(1600)
    d.cancel()
    d._tick()
    assert not d.busy and d.mic.stream is None and not d.mic.discarding
    assert (d.job / "capture.pcm").stat().st_size == 0
