"""The resident worker runs jobs in one process and reuses each loaded model."""

import io
import json

import pytest

from audio_transcriber import resident
from audio_transcriber.ai_cleanup import DEFAULT_MODEL
from audio_transcriber.storage import SessionStore


def requests(*items):
    """Requests with ids "0", "1", …; a string is sent as it is."""
    return io.StringIO(
        "".join(
            (item if isinstance(item, str) else json.dumps({"id": str(number), **item})) + "\n"
            for number, item in enumerate(items)
        )
    )


def replies(output):
    markers = (resident.STARTED, resident.DONE, resident.UNREADABLE)
    return [line for line in output.splitlines() if line.startswith(markers)]


def test_jobs_reuse_one_loaded_model_and_report_exit_codes(
    tmp_path, three_second_wav, monkeypatch, capsys
):
    made = []

    class Fixture:
        device = "CPU"

        def generate(self, text, mode, style):
            return text.capitalize() + "."

    def factory(*args):
        made.append(args)
        return Fixture()

    monkeypatch.setattr("audio_transcriber.cli.make_model", factory)
    data = tmp_path / "library"
    common = ["--data-dir", str(data), "--model-root", str(tmp_path / "models")]
    transcribe = [*common, "transcribe", str(three_second_wav), "--model", "mock"]
    transcribe += ["--cleanup", "medium", "--cleanup-mode", "dictation", "--formatting", "prose"]
    assert (
        resident.serve(
            requests(
                {"load": []},
                {"run": transcribe},
                {"run": transcribe},
                {"run": [*common, "summarize", "missing-session"]},
                {"run": ["--no-such-flag"]},
                {"quit": True},
                {"run": transcribe},  # Never reached: quit ends the worker.
            )
        )
        == 0
    )
    assert replies(capsys.readouterr().out) == [
        reply
        for number, code in enumerate([0, 0, 0, 1, 2])
        for reply in (f"{resident.STARTED}{number}", f"{resident.DONE}{number} {code}")
    ]
    # One load served both jobs; a one-off CLI run would have loaded it twice.
    assert len(made) == 1 and made[0][0] == DEFAULT_MODEL
    assert len(list(SessionStore(data).lectures.iterdir())) == 2
    assert resident.CACHE is None  # Exiting unloads everything.


def test_load_skips_missing_models_and_unload_releases_them(tmp_path, capsys):
    resident.CACHE = {}
    try:
        resident.CACHE[("speech", "x", "old-model", "CPU")] = object()
        resident.load(
            [
                {
                    "kind": "cleanup",
                    "model": DEFAULT_MODEL,
                    "device": "AUTO",
                    "model_root": str(tmp_path / "models"),
                    "data_dir": str(tmp_path),
                }
            ]
        )
        # The new selection is not installed, so nothing loads and the old model is released.
        assert resident.CACHE == {}
        assert resident.LOADED not in capsys.readouterr().out
    finally:
        resident.CACHE = None


@pytest.mark.parametrize(
    "stray",
    [
        "Input #0, wav, from 'C:/library/source/original.wav':",
        '  Duration: 00:00:03.00, bitrate: 256 kb/s{"id": "1", "sync": true}',
        "{}",
        "[]",
        "null",
        "7",
        '"text"',
        '{"run": ["status"]}',
        '{"id": 1, "sync": true}',
        '{"id": "1"}',
        '{"id": "1", "quit": "true"}',
        '{"id": "1", "run": "status"}',
        '{"id": "1", "run": [null]}',
        '{"id": "1", "load": [null]}',
        '{"id": "1", "load": [{"kind": "cleanup", "model": "mock"}]}',
        '{"id": "1", "sync": true, "run": ["status"]}',
        r'{"id": "line\nfeed", "sync": true}',
        '{"quit": true}',
        pytest.param("[" * 100_000, id="too-deep"),
        pytest.param("9" * 5_000, id="too-long-number"),
    ],
)
def test_a_line_that_is_not_a_request_is_reported_and_runs_nothing(monkeypatch, capsys, stray):
    ran = []
    monkeypatch.setattr(resident, "run", lambda arguments: ran.append(arguments) or 0)
    assert resident.serve(requests({"run": ["a"]}, stray, {"run": ["b"]}, {"quit": True})) == 0
    assert ran == [["a"], ["b"]]
    assert replies(capsys.readouterr().out) == [
        f"{resident.STARTED}0",
        f"{resident.DONE}0 0",
        f"{resident.UNREADABLE}{len(stray) + 1} characters",
        f"{resident.STARTED}2",
        f"{resident.DONE}2 0",
    ]


def test_resident_releases_unread_batch_results_at_job_end(monkeypatch, tmp_path):
    from audio_transcriber import cli
    from audio_transcriber.ai_cleanup import ANSWER_CACHE, LocalCleanupModel

    model = LocalCleanupModel(tmp_path, "CPU")
    monkeypatch.setattr(model, "_generate", lambda texts, *args: texts)
    monkeypatch.setattr(resident, "CACHE", {("cleanup",): model})

    def cancelled_after_prefetch(arguments):
        model.generate_many([str(index) for index in range(300)], "lecture", "light")
        assert model.generate("0", "lecture", "light") == "0"
        assert model._prefetched
        return 130

    monkeypatch.setattr(cli, "main", cancelled_after_prefetch)
    assert resident.run(["cleanup"]) == 130
    assert not model._prefetched
    assert len(model.answers) == ANSWER_CACHE


def test_preloading_the_text_model_hashes_its_files_once(tmp_path, monkeypatch):
    import hashlib
    from dataclasses import replace

    from audio_transcriber import acquisition, ai_cleanup

    data = b"weights"
    entry = acquisition.ModelFile("model.bin", hashlib.sha256(data).hexdigest(), len(data))
    spec = replace(acquisition.MANIFEST[DEFAULT_MODEL], id="tiny-text", files=(entry,))
    monkeypatch.setitem(acquisition.MANIFEST, spec.id, spec)
    folder = tmp_path / "models" / spec.id
    folder.mkdir(parents=True)
    (folder / entry.name).write_bytes(data)
    hashed = []
    real = acquisition._sha256
    monkeypatch.setattr(acquisition, "_sha256", lambda path: hashed.append(path) or real(path))
    monkeypatch.setattr(ai_cleanup.LocalCleanupModel, "load", lambda self: None)
    monkeypatch.setattr(resident, "CACHE", {})
    item = {"kind": "cleanup", "model": spec.id, "device": "AUTO", "data_dir": str(tmp_path)}
    resident.load([item])
    assert len(hashed) == 1
    resident.unload()
    resident.load([item])  # Unloading forgets the check, as before a repair.
    assert len(hashed) == 2
    monkeypatch.setattr(resident, "CACHE", None)
    ai_cleanup.make_model(spec.id, tmp_path / "models", "CPU", tmp_path / "cache")
    assert len(hashed) == 3  # A one-off command always checks.
