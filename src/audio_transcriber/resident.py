"""Resident worker: one long-lived process that keeps the selected models loaded.

The desktop app starts it when it opens and asks it to load the selected models.
Jobs are ordinary CLI argument lists run in this process, so they reuse the
loaded models instead of loading them again. Exiting the process unloads all
of them.

Protocol, one JSON object per line on stdin, each with a unique string "id":
  {"load": [{"kind": "speech" | "cleanup", "model": id, "device": name,
             "model_root": path, "data_dir": path}, ...]}
      Keep exactly these models loaded; anything else is unloaded first.
  {"unload": true}   Unload every model (for example before a model download).
  {"run": [CLI arguments]}   Run one job; its output streams on stdout.
  {"sync": true}     Do nothing; the reply shows that every earlier line was read.
  {"quit": true}     Exit, which unloads every model (or close stdin to exit).
Each request begins with one stdout line, STARTED and its id, and ends with another:
DONE, its id, and its exit code (always 0 for load, unload, and sync). Load results
are LOADED or LOAD_FAILED lines. A line that is not a request, such as stray text or
a damaged request, runs nothing and is answered with UNREADABLE.
"""

from __future__ import annotations

import gc
import json
import sys
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, TextIO

STARTED = "resident_started: "
DONE = "resident_done: "
UNREADABLE = "resident_unreadable: "
LOADED = "resident_loaded: "
LOAD_FAILED = "resident_load_failed: "

# None outside the resident worker, so one-off CLI runs load and release as before.
CACHE: dict[tuple[str, ...], Any] | None = None


def cached[T](key: tuple[str, ...], make: Callable[[], T]) -> T:
    """Reuse a loaded object in the resident worker; build it fresh otherwise."""
    if CACHE is None:
        return make()
    if key not in CACHE:
        value = make()
        if value is None:  # Not installed (yet); look again next time.
            return value
        CACHE[key] = value
    return CACHE[key]  # type: ignore[no-any-return]


def speech_key(install: Path, model_id: str, device: str) -> tuple[str, ...]:
    return ("speech", str(install), model_id, device.upper())


def cleanup_key(model_id: str, models_root: Path, device: str) -> tuple[str, ...]:
    return ("cleanup", model_id, str(Path(models_root).resolve()), device.upper())


def unload(keep: set[tuple[str, ...]] | None = None) -> None:
    """Drop cached models (and install checks) not in `keep`; memory is freed on release."""
    if CACHE is None:
        return
    for key in [k for k in CACHE if keep is None or k not in keep]:
        del CACHE[key]
    gc.collect()


def load(items: list[dict[str, Any]]) -> None:
    from .acquisition import cpu_only, get_spec, verify_installed
    from .cli import benchmark_devices, make_engine_provider, text_model
    from .devices import device_order

    keep: set[tuple[str, ...]] = set()
    loaders: list[tuple[tuple[str, ...], str, str, Callable[[], None]]] = []
    for item in items:
        model_id, device = str(item["model"]), str(item["device"])
        data_dir = Path(item["data_dir"])
        root = Path(item.get("model_root") or data_dir / "models")
        try:
            installed_key = ("installed", str(root), model_id)
            install = cached(installed_key, partial(verify_installed, root, get_spec(model_id)))
            if install is None:
                continue  # Not downloaded yet; nothing to load.
            keep.add(installed_key)
            if item["kind"] == "speech":
                provider = make_engine_provider(model_id, data_dir, root)
                if cpu_only(model_id):
                    device = "CPU"
                elif device.lower() == "auto":
                    # Load where the job will start: the fastest benchmarked device.
                    order = device_order(benchmark_devices(provider, model_id, data_dir, root))
                    device = (order or ["CPU"])[0]
                key = speech_key(install, model_id, device)
                loaders.append((key, model_id, device, partial(_load_speech, provider, device)))
            else:
                key = cleanup_key(model_id, root, device)
                cache_root = data_dir / "cache" / "cleanup"
                load_text = partial(_load_text, text_model, model_id, root, device, cache_root)
                loaders.append((key, model_id, device, load_text))
            keep.add(key)
        except Exception as error:  # noqa: BLE001 - report and keep serving
            print(f"{LOAD_FAILED}{model_id}: {error}", flush=True)
    # Release what is no longer selected before loading the new selection.
    unload(keep)
    for key, model_id, device, loader in loaders:
        try:
            loader()
            print(f"{LOADED}{model_id} on {device.upper()}", flush=True)
        except Exception as error:  # noqa: BLE001 - a failed preload must not stop jobs
            if CACHE is not None:
                CACHE.pop(key, None)
            print(f"{LOAD_FAILED}{model_id}: {error}", flush=True)


def _load_speech(provider: Callable[[str], Any], device: str) -> None:
    provider(device).load(device)


def _load_text(
    text_model: Callable[..., Any], model_id: str, root: Path, device: str, cache_root: Path
) -> None:
    text_model(model_id, root, device, cache_root, None).load()


def run(arguments: list[str]) -> int:
    from .ai_cleanup import LocalCleanupModel
    from .cli import main

    try:
        return main(arguments)
    except SystemExit as exit:  # Argument errors exit through argparse.
        return exit.code if isinstance(exit.code, int) else 2
    except Exception as error:  # noqa: BLE001 - one failed job must not end the worker
        traceback.print_exc(file=sys.stdout)
        print(f"error: {error}", flush=True)
        return 1
    finally:
        if CACHE is not None:
            for value in CACHE.values():
                if isinstance(value, LocalCleanupModel):
                    value.clear_prefetch()


def parse(line: str) -> dict[str, Any] | None:
    """The request on this line, or None if the line is not a request."""
    try:
        # Re-encode strictly to reject bytes read with surrogateescape.
        request = json.loads(line.encode("utf-8"))
    except ValueError, RecursionError:
        return None
    if not isinstance(request, dict):
        return None
    ident = request.get("id")
    if not isinstance(ident, str) or not ident.isascii() or not ident.isalnum():
        return None
    commands = request.keys() - {"id"}
    if commands == {"run"}:
        args = request["run"]
        valid = isinstance(args, list) and all(isinstance(arg, str) for arg in args)
    elif commands == {"load"}:
        items = request["load"]
        valid = isinstance(items, list) and all(_valid_selection(item) for item in items)
    else:
        valid = len(commands) == 1 and any(
            request.get(command) is True for command in ("unload", "sync", "quit")
        )
    return request if valid else None


def _valid_selection(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and item.get("kind") in ("speech", "cleanup")
        and all(isinstance(item.get(key), str) for key in ("model", "device", "data_dir"))
        and isinstance(item.get("model_root"), (str, type(None)))
    )


def serve(requests: TextIO | None = None) -> int:
    global CACHE
    source = requests or sys.stdin
    reconfigure = getattr(source, "reconfigure", None)
    if reconfigure is not None:
        # Stray bytes affect their own line only.
        reconfigure(encoding="utf-8", errors="surrogateescape")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # type: ignore[union-attr]
    # One ordered stream: the app reads job errors and progress from the same pipe.
    stderr, sys.stderr = sys.stderr, sys.stdout
    CACHE = {}
    try:
        while line := source.readline():
            if not line.strip():
                continue
            request = parse(line)
            if request is None:
                print(f"{UNREADABLE}{len(line)} characters", flush=True)
                continue
            if request.get("quit"):
                break
            print(f"{STARTED}{request['id']}", flush=True)
            code = 0
            if "load" in request:
                load(request["load"])
            elif request.get("unload"):
                unload()
            elif "run" in request:
                code = run(request["run"])
            print(f"{DONE}{request['id']} {code}", flush=True)
    finally:
        unload()
        CACHE = None
        sys.stderr = stderr
    return 0
