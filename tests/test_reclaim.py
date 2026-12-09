"""Freeing regenerable or unneeded library space: video, temporary audio, browser caches."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from audio_transcriber.media import MediaError, build_audio_copy_args, copy_audio_track
from audio_transcriber.models import Session
from audio_transcriber.pipeline import BatchOptions, _import_copy
from audio_transcriber.reclaim import (
    browser_cache_folders,
    clear_browser_caches,
    clear_work_folders,
    idle_work_folders,
    keep_audio_only,
    video_recordings,
)
from audio_transcriber.storage import SessionStore, sha256_file


def lecture(
    store: SessionStore, tmp_path: Path, name: str, status: str = "ready", **diagnostics: object
) -> str:
    video = tmp_path / f"{name}.mp4"
    video.write_bytes(b"v" * 400_000)
    session = Session(name, name, status, video.name, diagnostics=dict(diagnostics))  # type: ignore[arg-type]
    store.create_imported_session(session, video)
    return name


def test_audio_copy_arguments_are_a_fixed_array(tmp_path: Path) -> None:
    args = build_audio_copy_args("/opt/ffmpeg", tmp_path / "in.mp4", tmp_path / "out.m4a")
    assert args[0] == "/opt/ffmpeg"
    assert args[args.index("-i") + 1] == str(tmp_path / "in.mp4")
    assert args[-1] == str(tmp_path / "out.m4a")
    assert "-vn" in args and args[args.index("-c:a") + 1] == "copy"


def test_failed_audio_copy_leaves_nothing(tmp_path: Path) -> None:
    source = tmp_path / "talk.mp4"
    source.write_bytes(b"video")
    destination = tmp_path / "talk.m4a"
    with pytest.raises(MediaError, match="could not copy the audio"):
        copy_audio_track(str(tmp_path / "missing-ffmpeg.exe"), source, destination)
    assert not destination.exists()


def test_import_keeps_only_audio_when_asked(tmp_path: Path, stub_media: str) -> None:
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"v" * 400_000)
    staging = tmp_path / "staging"
    staging.mkdir()
    kept, note = _import_copy(video, staging, BatchOptions(ffmpeg_path=stub_media, audio_only=True))
    assert kept.suffix == ".m4a" and note == {"video_removed_from": "talk.mp4"}
    assert _import_copy(video, staging, BatchOptions(ffmpeg_path=stub_media)) == (video, {})
    audio = tmp_path / "talk.m4a"
    audio.write_bytes(b"a" * 10)
    options = BatchOptions(ffmpeg_path=stub_media, audio_only=True)
    assert _import_copy(audio, staging, options) == (audio, {})  # Not a video.


def test_import_keeps_the_whole_file_when_the_audio_cannot_be_copied(tmp_path: Path) -> None:
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"v" * 100)
    options = BatchOptions(ffmpeg_path=str(tmp_path / "missing.exe"), audio_only=True)
    kept, note = _import_copy(video, tmp_path, options)
    assert kept == video and "could not copy" in note["audio_only_error"]


def test_only_finished_lectures_offer_their_video(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "library")
    lecture(store, tmp_path, "ready1")
    lecture(store, tmp_path, "paused", "interrupted")
    lecture(store, tmp_path, "playing")
    lecture(store, tmp_path, "unfinished")
    store.checkpoint_path("unfinished").write_text("{}")
    found = [video.session_id for video in video_recordings(store, {"playing"})]
    assert found == ["ready1"]


def test_keep_audio_only_replaces_the_recording(tmp_path: Path, stub_media: str) -> None:
    store = SessionStore(tmp_path / "library")
    session_id = lecture(store, tmp_path, "talk", source_duration_seconds=3.0)
    freed = keep_audio_only(store, session_id, stub_media)
    copy = store.source_copy(session_id)
    assert copy.name == "original.m4a" and freed == 400_000 - copy.stat().st_size
    assert [p.name for p in copy.parent.iterdir()] == ["original.m4a", "source.json"]
    record = json.loads((copy.parent / "source.json").read_text("utf-8"))
    assert record["sha256"] == sha256_file(copy) == store.recorded_fingerprint(session_id)
    assert record["video_removed_from"] == "original.mp4"
    assert video_recordings(store) == []


def test_keep_audio_only_refuses_a_copy_of_another_length(tmp_path: Path, stub_media: str) -> None:
    store = SessionStore(tmp_path / "library")
    session_id = lecture(store, tmp_path, "talk", source_duration_seconds=5.0)
    with pytest.raises(MediaError, match="the video was kept"):
        keep_audio_only(store, session_id, stub_media)
    copy = store.source_copy(session_id)
    assert copy.name == "original.mp4" and copy.stat().st_size == 400_000
    assert sorted(p.name for p in copy.parent.iterdir()) == ["original.mp4", "source.json"]


def test_source_copy_follows_the_record_while_two_copies_exist(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "library")
    session_id = lecture(store, tmp_path, "talk")
    folder = store.source_copy(session_id).parent
    (folder / "original.m4a").write_bytes(b"left by an interrupted change")
    assert store.source_copy(session_id).name == "original.mp4"


def test_idle_work_folders_skip_running_transcriptions(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "library")
    for name, status in (("paused", "interrupted"), ("running", "processing"), ("mine", "failed")):
        lecture(store, tmp_path, name, status)
        (store.work_dir(name) / "normalized.wav").write_bytes(b"w" * 100)
    dictation = SessionStore(store.data_dir / "dictation" / "engine")
    lecture(dictation, tmp_path, "spoken", "interrupted")
    (dictation.work_dir("spoken") / "normalized.wav").write_bytes(b"w" * 50)
    folders = idle_work_folders(store, {"mine"})
    assert [f.parent.name for f in folders] == ["paused", "spoken"]
    assert clear_work_folders(folders) == 150
    assert not (store.lectures / "paused" / "work").exists()
    assert (store.lectures / "running" / "work" / "normalized.wav").exists()
    assert (store.lectures / "paused" / "session.json").exists()


def test_browser_cache_clear_keeps_sign_ins(tmp_path: Path) -> None:
    profile = tmp_path / "browser-profile"
    for name in ("Default/Cache/data_1", "Default/Code Cache/js/index", "GrShaderCache/a"):
        (profile / name).parent.mkdir(parents=True, exist_ok=True)
        (profile / name).write_bytes(b"c" * 10)
    cookies = profile / "Default" / "Network" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_bytes(b"session")
    assert len(browser_cache_folders(tmp_path)) == 3
    assert clear_browser_caches(tmp_path) == 30
    assert browser_cache_folders(tmp_path) == []
    assert cookies.read_bytes() == b"session"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg with test encoders")
def test_real_video_keeps_its_audio_unchanged(tmp_path: Path) -> None:
    ffmpeg = str(shutil.which("ffmpeg"))
    video = tmp_path / "talk.mp4"
    subprocess.run(  # noqa: S603 - fixed arguments
        [
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-c:v", "mpeg4",
            "-q:v", "2", "-c:a", "aac", "-shortest", str(video),
        ],
        check=True,
    )  # fmt: skip
    from audio_transcriber.media import FFmpegDecoder, adopt_normalized

    original = FFmpegDecoder(ffmpeg).decode(video)
    adopt_normalized(original)
    store = SessionStore(tmp_path / "library")
    session = Session("talk", "talk", "ready", video.name)
    session.diagnostics["source_duration_seconds"] = original.duration
    store.create_imported_session(session, video)
    assert keep_audio_only(store, "talk", ffmpeg) > 0
    copy = store.source_copy("talk")
    audio = FFmpegDecoder(ffmpeg).decode(copy)
    adopt_normalized(audio)
    assert copy.suffix == ".m4a" and copy.stat().st_size < video.stat().st_size
    assert audio.frames == original.frames


def test_a_video_left_by_an_earlier_change_is_removed_later(
    tmp_path: Path, stub_media: str
) -> None:
    store = SessionStore(tmp_path / "library")
    session_id = lecture(store, tmp_path, "talk", source_duration_seconds=3.0)
    video = store.source_copy(session_id)
    shutil.copy(video, tmp_path / "kept.mp4")
    keep_audio_only(store, session_id, stub_media)
    shutil.copy(tmp_path / "kept.mp4", video)  # As if the old file could not be deleted.
    assert [v.size_bytes for v in video_recordings(store)] == [400_000]
    assert keep_audio_only(store, session_id, stub_media) == 400_000
    assert not video.exists() and video_recordings(store) == []
