"""Replay one lecture through the stock transcribe/cleanup CLI and report timings.

Runs the app's own CLI (`python -m audio_transcriber.cli`) in a child process, with
the desktop's lecture defaults (medium cleanup, mixed layout, summary on). Speech
comes from --audio; text stages come from --raw-transcript when given, otherwise
from the fresh speech result. Nothing is downloaded and the GUI is not used.

Results contain no transcript text, but --output holds the session (audio copy and
transcripts). Keep it outside Git and any synced folder. Windows only for memory.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

MARKERS = (
    "status: ready",
    *(f"saved_revision: {layer}" for layer in ("ai", "formatted", "summary")),
)


def within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def tree_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def link_cache(data_dir: Path, shared: Path | None) -> None:
    """Point the stock cleanup cache location at the shared validation cache."""
    if shared is None:
        return
    shared.mkdir(parents=True, exist_ok=True)
    parent = data_dir / "cache"
    parent.mkdir(parents=True, exist_ok=True)
    link = parent / "cleanup"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(shared), str(link))
    else:
        link.symlink_to(shared, target_is_directory=True)


class Peak:
    """Peak working set and private commit of one child process (not its children)."""

    def __init__(self, pid: int) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        self.counters = Counters()
        self.counters.cb = ctypes.sizeof(Counters)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.handle = kernel.OpenProcess(0x0410, False, self.worker_pid(pid))  # query + read

    def worker_pid(self, pid: int) -> int:
        """A venv's python.exe is a launcher that starts the real interpreter as a child."""
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        if sys.prefix == sys.base_prefix:
            return pid  # Not a virtual environment: no launcher.
        kernel = self.kernel
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for read_entry in (kernel.Process32FirstW, kernel.Process32NextW):
            read_entry.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        for _ in range(50):
            snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
            if snapshot == ctypes.c_void_p(-1).value:
                return pid
            entry = Entry()
            entry.dwSize = ctypes.sizeof(Entry)
            found = None
            ok = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                if entry.th32ParentProcessID == pid and entry.szExeFile.lower() == "python.exe":
                    found = entry.th32ProcessID
                ok = kernel.Process32NextW(snapshot, ctypes.byref(entry))
            kernel.CloseHandle(snapshot)
            if found:
                return found
            time.sleep(0.1)
        return pid

    def read(self) -> dict[str, float | None]:
        if not self.handle:
            return {"peak_working_set_mib": None, "peak_private_commit_mib": None}
        import ctypes
        from ctypes import wintypes

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        ok = psapi.GetProcessMemoryInfo(self.handle, ctypes.byref(self.counters), self.counters.cb)
        self.kernel.CloseHandle(self.handle)
        if not ok:
            return {"peak_working_set_mib": None, "peak_private_commit_mib": None}
        mib = 1024 * 1024
        return {
            "peak_working_set_mib": round(self.counters.PeakWorkingSetSize / mib, 1),
            "peak_private_commit_mib": round(self.counters.PeakPagefileUsage / mib, 1),
        }


def run_cli(source_root: Path, run_dir: Path, model_root: Path, cli_args: list[str]) -> dict:
    """One stock CLI process, with each output line timed from process start."""
    data_dir = run_dir / "data"
    env = dict(os.environ, PYTHONPATH=str(source_root / "src"), PYTHONIOENCODING="utf-8")
    env["AUDIO_TRANSCRIBER_DATA_DIR"] = str(data_dir)
    command = [
        sys.executable,
        "-u",
        "-m",
        "audio_transcriber.cli",
        "--data-dir",
        str(data_dir),
        "--model-root",
        str(model_root),
        *cli_args,
    ]
    started = time.perf_counter()
    process = subprocess.Popen(  # noqa: S603 - this interpreter and explicit arguments
        command,
        cwd=run_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    peak = Peak(process.pid)
    marks: dict[str, float] = {}
    session = None
    if process.stdout is None:
        raise RuntimeError("CLI output pipe was not created")
    with (
        process.stdout,
        (run_dir / "cli-output.txt").open("w", encoding="utf-8", buffering=1) as log,
    ):
        for line in process.stdout:
            now = time.perf_counter() - started
            log.write(line)
            if line.startswith("session: "):
                session = line.removeprefix("session: ").strip()
            for marker in MARKERS:
                if line.startswith(marker):
                    marks.setdefault(marker, round(now, 2))
    code = process.wait()
    wall = round(time.perf_counter() - started, 2)
    return {
        "exit_code": code,
        "wall_seconds": wall,
        "marks_seconds": marks,
        "session": session,
        "data_dir": data_dir,
        "memory": peak.read(),
    }


def layer(data_dir: Path, session: str, name: str) -> dict | None:
    path = data_dir / "lectures" / session / f"{name}-transcript.json"
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    info = value.get("transformation") or {}
    return {
        "model": value["provenance"]["model"],
        "requested_device": value["provenance"]["requested_device"],
        "actual_device": value["provenance"]["actual_device"],
        "load_seconds": value["provenance"].get("load_seconds"),
        "inference_seconds": value["provenance"].get("inference_seconds"),
        "prompt_version": info.get("prompt_version"),
        "revision_id": info.get("revision_id"),
        "source_revision_id": info.get("source_revision_id"),
        "device_fallback": info.get("device_fallback"),
        "words": len(" ".join(s["text"] for s in value["segments"]).split()),
    }


def supplied_session(source_root: Path, data_dir: Path, raw: Path) -> str:
    """A ready session whose raw layer is the supplied transcript (stock storage API)."""
    sys.path.insert(0, str(source_root / "src"))
    from audio_transcriber.models import InferenceProvenance, Segment, Session, Transcript
    from audio_transcriber.storage import SessionStore, atomic_json

    if raw.stat().st_size > 8 * 1024 * 1024:
        raise SystemExit("--raw-transcript exceeds 8 MB")
    store = SessionStore(data_dir)
    session = Session("replay-supplied-text", "Supplied transcript", "ready", "")
    store.create(session)
    provenance = InferenceProvenance("supplied-text", "supplied", "none", "none")
    if raw.suffix.lower() == ".json":
        value = json.loads(raw.read_text(encoding="utf-8"))
        segments = tuple(Segment(**s) for s in value["segments"])
        provenance = InferenceProvenance(**value.get("provenance", provenance.__dict__))
    else:
        text = raw.read_text(encoding="utf-8")
        paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
        segments = tuple(Segment(0.0, 0.0, p) for p in paragraphs)
    if not segments:
        raise SystemExit("--raw-transcript has no text")
    store.save_transcript(session.id, "raw", Transcript(segments, provenance))
    atomic_json(store.session_dir(session.id) / "session.json", session.to_dict())
    return session.id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True, help="fresh directory for results")
    parser.add_argument(
        "--model-root", type=Path, required=True, help="existing model install root"
    )
    parser.add_argument("--audio", type=Path, help="local audio file measured with stock speech")
    parser.add_argument("--raw-transcript", type=Path, help="UTF-8 text or raw-transcript.json")
    parser.add_argument("--speech-model", default=None, help="manifest ID (default: app default)")
    parser.add_argument("--text-model", default=None, help="manifest ID (default: app default)")
    parser.add_argument("--text-device", default="auto", type=str.upper)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--cache-root",
        type=Path,
        help="external compiled-model cache reused across runs (default: fresh, so cold)",
    )
    args = parser.parse_args()

    if not args.audio and not args.raw_transcript:
        parser.error("give --audio and/or --raw-transcript")
    if args.text_device not in ("AUTO", "CPU", "GPU", "NPU"):
        parser.error("--text-device must be CPU, GPU, NPU, or auto")
    source_root = args.source_root.resolve()
    if not (source_root / "src" / "audio_transcriber" / "cli.py").is_file():
        parser.error("--source-root is not an app checkout")
    model_root = args.model_root.resolve()
    if not model_root.is_dir():
        parser.error("--model-root does not exist")
    for name in ("audio", "raw_transcript"):
        path = getattr(args, name)
        if path is not None and not path.is_file():
            parser.error(f"--{name.replace('_', '-')} is not a file")
    output = args.output.resolve()
    cache_root = args.cache_root.resolve() if args.cache_root else None
    sys.path.insert(0, str(source_root / "src"))
    from platformdirs import user_data_path

    from audio_transcriber.cli import default_data_dir

    protected = (
        source_root,
        Path(__file__).resolve().parents[1],
        model_root,
        default_data_dir().resolve(),
        user_data_path("audio-transcriber", appauthor=False).resolve(),
    )
    for path, label in ((output, "--output"), (cache_root, "--cache-root")):
        if path is None:
            continue
        if any(within(path, root) or within(root, path) for root in protected):
            parser.error(f"{label} must be separate from the app checkouts, library and model root")
    if output.exists() and any(output.iterdir()):
        parser.error("--output must be a new or empty directory")
    if cache_root and (within(cache_root, output) or within(output, cache_root)):
        parser.error("--cache-root must be separate from --output")
    output.mkdir(parents=True, exist_ok=True)

    from audio_transcriber import __version__
    from audio_transcriber.acquisition import DEFAULT_SPEECH_MODEL
    from audio_transcriber.ai_cleanup import DEFAULT_MODEL
    from audio_transcriber.config import PROCESSING_DEFAULTS

    cleanup, formatting = PROCESSING_DEFAULTS["lecture"]
    text_model = args.text_model or DEFAULT_MODEL
    speech_model = args.speech_model or DEFAULT_SPEECH_MODEL
    text_args = [
        "--model",
        text_model,
        "--device",
        args.text_device,
        "--mode",
        "lecture",
        "--style",
        cleanup,
        "--formatting",
        formatting,
        "--summary",
        "on",
    ]
    cache_before = tree_bytes(cache_root) if cache_root else 0
    report: dict = {
        "app_version": __version__,
        "source_root_head": subprocess.run(  # noqa: S603 - fixed git query
            ["git", "-C", str(source_root), "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip(),
        "processing": {"cleanup": cleanup, "formatting": formatting, "summary": "on"},
        "text_input": "supplied raw transcript" if args.raw_transcript else "fresh speech result",
        "process_state": "every stage runs in a new process: model load time is included",
        "cache": {
            "location": "external validation cache" if cache_root else "fresh, inside --output",
            "state": (
                "cold (empty)"
                if cache_before == 0
                else f"reused ({round(cache_before / 2**20, 1)} MiB present before run)"
            ),
        },
        "runs": {},
    }

    def prepare(name: str) -> Path:
        run_dir = output / name
        (run_dir / "data").mkdir(parents=True)
        link_cache(run_dir / "data", cache_root)
        return run_dir

    status = 0
    if args.audio:
        run_dir = prepare("speech")
        speech_args = ["transcribe", str(args.audio.resolve()), "--model", speech_model]
        speech_args += ["--cleanup-mode", "lecture"]
        if args.raw_transcript:
            speech_args += ["--cleanup", "off", "--formatting", "off", "--summary", "off"]
        else:
            speech_args += [
                "--cleanup",
                cleanup,
                "--formatting",
                formatting,
                "--summary",
                "on",
                "--cleanup-model",
                text_model,
                "--cleanup-device",
                args.text_device,
            ]
        result = run_cli(source_root, run_dir, model_root, speech_args)
        report["runs"]["speech"] = result
        status = result["exit_code"]
    if args.raw_transcript and status == 0:
        run_dir = prepare("text")
        session = supplied_session(source_root, run_dir / "data", args.raw_transcript)
        result = run_cli(source_root, run_dir, model_root, ["cleanup", session, *text_args])
        result["session"] = session
        report["runs"]["text"] = result
        status = result["exit_code"]

    # Artifacts are the source of truth for models, devices, and prompt revisions.
    for result in report["runs"].values():
        data_dir, session = result.pop("data_dir"), result["session"]
        if session is None:
            continue
        result["layers"] = {
            key: layer(data_dir, session, key) for key in ("raw", "ai", "formatted", "summary")
        }
        result["layers"] = {k: v for k, v in result["layers"].items() if v}
        ai = result["layers"].get("ai")
        summary = result["layers"].get("summary")
        if ai and summary:
            result["summary_uses_cleanup_revision"] = (
                summary["source_revision_id"] == (ai["revision_id"])
            )
    report["disk_mib"] = {
        "speech_model": round(tree_bytes(model_root / speech_model) / 2**20, 1)
        if args.audio
        else None,
        "text_model": round(tree_bytes(model_root / text_model) / 2**20, 1),
        "compiled_cache_after": round(
            tree_bytes(cache_root) / 2**20
            if cache_root
            else sum(tree_bytes(p / "data" / "cache") for p in output.iterdir() if p.is_dir())
            / 2**20,
            1,
        ),
    }
    report["exit_code"] = status
    path = output / "replay-report.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    return status


if __name__ == "__main__":
    sys.exit(main())
