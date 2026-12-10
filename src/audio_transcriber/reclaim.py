"""Free space the library can regenerate or does not need.

- Video in finished lectures: the app plays audio only, so the video can be dropped
  and the audio kept unchanged (no re-encoding).
- Temporary audio of transcriptions that are not running: a resume decodes the
  recording again, and the saved progress stays.
- Browser caches in the app's own browser profiles: sign-ins and site data stay.
- Optional models: their install, an unfinished download, and replaced copies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .acquisition import get_spec
from .ai_cleanup import remove_cache_tree
from .link_import import LINK_BROWSERS
from .media import VIDEO_SUFFIXES, FFmpegDecoder, MediaError, adopt_normalized, copy_audio_track
from .storage import CHECKPOINT_FILE, SessionStore
from .trash import BUSY_STATUSES

# A recording's audio decodes to the same length after its video is dropped; this
# allows for how a container rounds its first or last audio frame.
DURATION_TOLERANCE_SECONDS = 0.25
# Folders Chromium-based browsers rebuild as needed; cookies, local storage, and
# other site data (the sign-ins) are elsewhere and are kept.
BROWSER_CACHE_FOLDERS = (
    "GrShaderCache",
    "ShaderCache",
    "GraphiteDawnCache",
    "component_crx_cache",
    "BrowserMetrics",
    "Default/Cache",
    "Default/Code Cache",
    "Default/GPUCache",
    "Default/DawnWebGPUCache",
    "Default/DawnGraphiteCache",
    "Default/Service Worker/CacheStorage",
    "Default/Service Worker/ScriptCache",
)


def folder_bytes(root: Path) -> int:
    """Count files under the given folder without following redirects."""
    if root.is_symlink() or root.is_junction() or not root.exists():
        return 0
    if root.is_file():
        return root.stat().st_size
    total = 0
    for child in root.iterdir():
        if child.is_symlink() or child.is_junction():
            continue
        try:
            total += folder_bytes(child) if child.is_dir() else child.stat().st_size
        except FileNotFoundError:
            continue  # A pending download or model file was renamed while measuring.
    return total


def model_folders(models_root: Path, model_id: str) -> list[Path]:
    """A model's install, unfinished download (.partial-), and replaced copies (.previous-)."""
    spec = get_spec(model_id)
    if not models_root.is_dir():
        return []
    named = re.compile(rf"\.(?:partial|previous)-{re.escape(spec.id)}-[0-9a-f]+")
    return sorted(
        child
        for child in models_root.iterdir()
        if child.name == spec.id or named.fullmatch(child.name)
    )


def remove_model(models_root: Path, model_id: str) -> int:
    """Delete a model's folders (see model_folders); returns the bytes freed. A folder
    that redirects elsewhere is refused rather than followed."""
    freed = 0
    for folder in model_folders(models_root, model_id):
        size = folder_bytes(folder)
        remove_cache_tree(folder)
        freed += size
    return freed


def _stores(store: SessionStore) -> list[SessionStore]:
    """The library and dictation's own lectures."""
    return [store, SessionStore(store.data_dir / "dictation" / "engine")]


# -- video in finished lectures -----------------------------------------------------


@dataclass(frozen=True)
class VideoRecording:
    session_id: str
    path: Path
    size_bytes: int


def _stray_videos(copy: Path) -> list[Path]:
    """Videos beside the preserved copy, left when an earlier change could not delete them."""
    return [
        path
        for path in copy.parent.glob("original.*")
        if path != copy and path.suffix.casefold() in VIDEO_SUFFIXES and path.is_file()
    ]


def video_recordings(store: SessionStore, skip: set[str] | None = None) -> list[VideoRecording]:
    """Finished lectures whose preserved recording is a video. A lecture that can still
    be resumed keeps its file: the resume checks it is unchanged."""
    found: list[VideoRecording] = []
    if not store.lectures.is_dir():
        return found
    for folder in sorted(store.lectures.iterdir()):
        session_id = folder.name
        if session_id in (skip or set()) or (folder / CHECKPOINT_FILE).exists():
            continue
        try:
            if store.load_session(session_id).status != "ready":
                continue
            copy = store.source_copy(session_id)
            videos = [copy] if copy.suffix.casefold() in VIDEO_SUFFIXES else []
            videos += _stray_videos(copy)
            if videos:
                size = sum(video.stat().st_size for video in videos)
                found.append(VideoRecording(session_id, videos[0], size))
        except OSError, ValueError, TypeError, KeyError:
            continue  # Damaged or half-written lectures are left alone.
    return found


def keep_audio_only(store: SessionStore, session_id: str, ffmpeg: str) -> int:
    """Replace a finished lecture's video with its audio track; returns bytes freed.

    The new copy must decode to the length the transcript was made from."""
    session = store.load_session(session_id)
    if session.status != "ready" or store.checkpoint_path(session_id).exists():
        raise MediaError("only a finished lecture's recording can be changed")
    video = store.source_copy(session_id)
    if video.suffix.casefold() not in VIDEO_SUFFIXES:
        freed = 0
        for stray in _stray_videos(video):
            size = stray.stat().st_size
            stray.unlink()
            freed += size
        return freed
    audio = video.with_name(".audio-only.m4a")
    try:
        copy_audio_track(ffmpeg, video, audio)
        expected = session.diagnostics.get("source_duration_seconds")
        if isinstance(expected, int | float):
            decoded = FFmpegDecoder(ffmpeg).decode(audio)
            adopt_normalized(decoded)
            if abs(decoded.duration - expected) > DURATION_TOLERANCE_SECONDS:
                raise MediaError(
                    f"the audio copy is {decoded.duration:.2f} s long, not "
                    f"{expected:.2f} s; the video was kept"
                )
        if audio.stat().st_size >= video.stat().st_size:
            return 0  # The file held no video.
        return store.replace_source(session_id, audio, {"video_removed_from": video.name})
    finally:
        audio.unlink(missing_ok=True)


# -- temporary audio ------------------------------------------------------------------


def idle_work_folders(store: SessionStore, skip: set[str] | None = None) -> list[Path]:
    """Work folders of lectures that are not being transcribed."""
    found: list[Path] = []
    for library in _stores(store):
        if not library.lectures.is_dir():
            continue
        for work in sorted(library.lectures.glob("*/work")):
            session_id = work.parent.name
            if session_id in (skip or set()) or not work.is_dir():
                continue
            try:
                if library.load_session(session_id).status in BUSY_STATUSES:
                    continue
            except OSError, ValueError, TypeError, KeyError:
                continue
            found.append(work)
    return found


def clear_work_folders(folders: list[Path]) -> int:
    """Remove the given work folders; returns bytes freed. One in use stays."""
    freed = 0
    for folder in folders:
        size = folder_bytes(folder)
        try:
            remove_cache_tree(folder)
        except OSError:
            continue
        freed += size
    return freed


# -- browser caches -------------------------------------------------------------------


def browser_profiles(data_dir: Path) -> list[Path]:
    return [data_dir / browser.profile_folder for browser in LINK_BROWSERS.values()]


def browser_cache_folders(data_dir: Path) -> list[Path]:
    return [
        profile / name
        for profile in browser_profiles(data_dir)
        for name in BROWSER_CACHE_FOLDERS
        if (profile / name).exists()
    ]


def clear_browser_caches(data_dir: Path) -> int:
    """Remove the app's browser caches; returns bytes freed. Raises if one is in use."""
    freed = 0
    for folder in browser_cache_folders(data_dir):
        size = folder_bytes(folder)
        remove_cache_tree(folder)
        freed += size
    return freed
