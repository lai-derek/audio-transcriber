"""Import one recording through the real desktop window and time each result.

Opens the source desktop app on a new, separate library (`--data-dir`) with the
already installed models (`--model-root`, read only), imports `--media` with the
app's defaults, and records when Original, the AI transcript, Notes and Summary
appear. Every second it samples the memory of the app and its model processes
(Windows private bytes and working set, summed over the process tree, with each
process counted once) and the system's available memory. After the first
recording it waits for the idle lecture worker to exit and records the idle
memory, then imports the same file `--repeats` more times to measure the reload
cost of a later job.

Nothing is downloaded. The library holds the recording and its text: keep
`--data-dir` outside Git and sync. The JSON report holds timings and memory only.
Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

RESULTS = (
    ("transcript", "raw-transcript.json"),
    ("ai_transcript", "ai-transcript.json"),
    ("notes", "formatted-transcript.json"),
    ("summary", "summary-transcript.json"),
)
GIB = 1024**3


class ProcessEntry(ctypes.Structure):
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
        ("szExeFile", ctypes.c_char * 260),
    ]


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
        ("PrivateUsage", ctypes.c_size_t),
    ]


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
psapi = ctypes.WinDLL("psapi") if os.name == "nt" else None


def process_tree(root: int) -> dict[int, str]:
    """The root process and all of its descendants, by process id."""
    assert kernel32 is not None  # noqa: S101 - Windows only, checked in main
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    parents: dict[int, tuple[int, str]] = {}
    entry = ProcessEntry()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        found = kernel32.Process32First(snapshot, ctypes.byref(entry))
        while found:
            parents[entry.th32ProcessID] = (
                entry.th32ParentProcessID,
                entry.szExeFile.decode(errors="replace"),
            )
            found = kernel32.Process32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    tree = {root: parents.get(root, (0, "?"))[1]}
    changed = True
    while changed:
        changed = False
        for pid, (parent, name) in parents.items():
            if parent in tree and pid not in tree and pid != parent:
                tree[pid] = name
                changed = True
    return tree


def process_memory(pid: int) -> tuple[int, int] | None:
    """(private bytes, working set) of one process."""
    assert kernel32 is not None and psapi is not None  # noqa: S101
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return counters.PrivateUsage, counters.WorkingSetSize
    finally:
        kernel32.CloseHandle(handle)


def system_memory() -> tuple[float, float]:
    """(available physical GiB, available commit GiB)."""
    assert kernel32 is not None  # noqa: S101
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPhys / GIB, status.ullAvailPageFile / GIB


class Sampler:
    def __init__(self) -> None:
        self.samples: list[dict[str, Any]] = []
        self.started = time.perf_counter()

    def sample(self, phase: str) -> None:
        tree = process_tree(os.getpid())
        private = working = 0
        names: dict[str, float] = {}
        for pid, name in tree.items():
            memory = process_memory(pid)
            if memory is None:
                continue
            private += memory[0]
            working += memory[1]
            names[f"{name}:{pid}"] = round(memory[0] / GIB, 3)
        available, commit = system_memory()
        self.samples.append(
            {
                "t": round(time.perf_counter() - self.started, 1),
                "phase": phase,
                "processes": len(tree),
                "private_gib": round(private / GIB, 3),
                "working_set_gib": round(working / GIB, 3),
                "available_gib": round(available, 2),
                "available_commit_gib": round(commit, 2),
                "private_by_process_gib": names,
            }
        )

    def peak(self, phase: str) -> dict[str, Any]:
        rows = [row for row in self.samples if row["phase"] == phase]
        if not rows:
            return {}
        return {
            "samples": len(rows),
            "peak_private_gib": max(row["private_gib"] for row in rows),
            "peak_working_set_gib": max(row["working_set_gib"] for row in rows),
            "min_available_gib": min(row["available_gib"] for row in rows),
            "max_processes": max(row["processes"] for row in rows),
        }


PRIVATE_SETTINGS = ("model_root", "ffmpeg", "window_geometry", "library_split", "last_lecture")


def settings(data_dir: Path) -> dict[str, Any] | None:
    """The library's desktop settings, without paths or window state."""
    path = data_dir / "desktop-settings.json"
    if not path.is_file():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    return {key: value for key, value in saved.items() if key not in PRIVATE_SETTINGS}


def on_ac_power() -> bool | None:
    class Status(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("SystemStatusFlag", ctypes.c_byte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    assert kernel32 is not None  # noqa: S101
    status = Status()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    return {0: False, 1: True}.get(status.ACLineStatus)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True, help="new, empty library")
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1, help="later imports of the same file")
    parser.add_argument("--idle-seconds", type=int, default=150, help="wait for idle exit")
    parser.add_argument("--timeout-seconds", type=int, default=1800)
    parser.add_argument("--show", action="store_true", help="show the window (default offscreen)")
    args = parser.parse_args()
    if platform.system() != "Windows":
        parser.error("Windows only")
    data_dir = args.data_dir.resolve()
    if data_dir.exists() and any(data_dir.iterdir()):
        parser.error("--data-dir must be new or empty")
    from audio_transcriber.cli import default_data_dir

    if data_dir == default_data_dir().resolve() or default_data_dir().resolve() in data_dir.parents:
        parser.error("--data-dir must be separate from your library")
    data_dir.mkdir(parents=True, exist_ok=True)
    if not args.show:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from audio_transcriber import __version__
    from audio_transcriber.acquisition import DEFAULT_SPEECH_MODEL
    from audio_transcriber.desktop_ui import LectureWindow

    app = QApplication(sys.argv)
    sampler = Sampler()
    sampler.sample("startup")
    window_started = time.perf_counter()
    window = LectureWindow(data_dir, args.model_root.resolve(), args.ffmpeg)
    # A new library has no speech model chosen until first-run setup picks the default.
    window.model.setCurrentIndex(window.model.findData(DEFAULT_SPEECH_MODEL))
    window.open_desktop(False)
    app.processEvents()
    window_seconds = time.perf_counter() - window_started
    jobs: list[dict[str, Any]] = []
    state: dict[str, Any] = {"phase": "idle-before", "job": None, "until": time.time() + 20}

    def lectures() -> set[Path]:
        root = data_dir / "lectures"
        return {p for p in root.iterdir() if p.is_dir()} if root.is_dir() else set()

    def start_job() -> None:
        index = len(jobs)
        before = lectures()
        started = time.perf_counter()
        window.start_import(args.media.resolve())
        job = {"index": index, "started": started, "before": before, "times": {}}
        jobs.append(job)
        state.update(phase=f"job-{index}", job=job, until=time.time() + args.timeout_seconds)

    def tick() -> None:
        phase = state["phase"]
        sampler.sample(phase)
        job = state["job"]
        if phase.startswith("job-") and job is not None:
            new = lectures() - job["before"]
            if new:
                folder = next(iter(new))
                job["folder"] = folder
                for name, file in RESULTS:
                    if name not in job["times"] and (folder / file).is_file():
                        job["times"][name] = round(time.perf_counter() - job["started"], 1)
            done = "summary" in job["times"] and not window.processing
            if done or time.time() > state["until"]:
                job["timed_out"] = not done
                if job["index"] == 0 and args.idle_seconds:
                    state.update(phase="idle-after-first", until=time.time() + args.idle_seconds)
                elif job["index"] < args.repeats:
                    start_job()
                else:
                    state.update(phase="done")
        elif phase == "idle-before" and time.time() > state["until"]:
            start_job()
        elif phase == "idle-after-first" and time.time() > state["until"]:
            if args.repeats:
                start_job()
            else:
                state.update(phase="done")
        if state["phase"] == "done":
            timer.stop()
            window.exiting = True
            window.close()
            app.quit()

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(1000)
    app.exec()

    report = {
        "app_version": __version__,
        "python": platform.python_version(),
        "ac_power": on_ac_power(),
        "media_bytes": args.media.stat().st_size,
        "window_open_seconds": round(window_seconds, 2),
        "settings": settings(data_dir),
        "jobs": [
            {
                "index": job["index"],
                "seconds_after_import": job["times"],
                "timed_out": job.get("timed_out", True),
            }
            for job in jobs
        ],
        "memory": {
            phase: sampler.peak(phase)
            for phase in dict.fromkeys(row["phase"] for row in sampler.samples)
        },
        "samples": sampler.samples,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, indent=2))
    return 0 if jobs and all(not job.get("timed_out", True) for job in jobs) else 1


if __name__ == "__main__":
    sys.exit(main())
