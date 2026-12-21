"""Cleanup validation, publication, and CLI boundaries without model/network I/O."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from audio_transcriber.ai_cleanup import (
    DEFAULT_MODEL,
    PIPELINE_CACHE_ID,
    CleanupCancelled,
    CleanupError,
    check_candidate,
    cleanup_session,
    cleanup_text,
    compiled_cache,
    source_blocks,
    split_text,
)
from audio_transcriber.cleanup import deterministic_cleanup
from audio_transcriber.cli import main
from audio_transcriber.engines import MockSpeechEngine
from audio_transcriber.models import Segment
from audio_transcriber.pipeline import BatchOptions, BatchRunner
from audio_transcriber.storage import SessionStore, sha256_file


class Formatter:
    def generate(self, text, mode, style):
        return text.replace("um ", "").capitalize() + "."


@pytest.fixture
def ready(tmp_path, three_second_wav):
    store = SessionStore(tmp_path / "library")
    session = BatchRunner(
        store,
        lambda device: MockSpeechEngine(),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    return store, session


def test_rule_cleanup_keeps_context_and_technical_command_words():
    assert (
        deterministic_cleanup("I actually disagree with this period of oscillation")
        == "I actually disagree with this period of oscillation."
    )
    assert (
        deterministic_cleanup("Keep the red board. I mean the blue board.")
        == "Keep the red board. I mean the blue board."
    )


@pytest.mark.parametrize(
    "source,candidate,mode,reason",
    [
        ("Use 5 volts", "Use 50 volts", "lecture", "quantity-change"),
        ("Do not change it", "Change it", "dictation", "negation-change"),
        ("It cannot oscillate", "It can oscillate", "lecture", "negation-change"),
        ("It doesn't oscillate", "It oscillates", "lecture", "negation-change"),
        ("The result is uncertain", "", "lecture", "empty-output"),
        (
            "This is a lecture with many details that must all remain in the result",
            "A lecture",
            "lecture",
            "large-deletion",
        ),
    ],
)
def test_concrete_content_regressions_are_detected(source, candidate, mode, reason):
    assert reason in check_candidate(source, candidate, mode)


def test_dictation_allows_corrected_value_but_not_new_value():
    assert not check_candidate("meet at 2 actually 3", "Meet at 3.", "dictation")
    assert "quantity-change" in check_candidate("meet at 2 actually 3", "Meet at 4.", "dictation")
    assert not check_candidate(
        "first email Alex second call Jamie", "1. Email Alex.\n2. Call Jamie.", "dictation"
    )


def test_explicit_no_sorry_correction_is_not_factual_negation():
    assert not check_candidate("Friday no sorry Monday", "Monday.", "dictation")
    assert "negation-change" in check_candidate("do not change it", "Change it.", "dictation")


def test_guarded_block_retains_raw_text_and_warning():
    class Bad:
        def generate(self, *args):
            return "Use 50 volts."

    text, records = cleanup_text("Use 5 volts", Bad(), "lecture", "light")
    assert text == "Use 5 volts"
    assert records[0]["used_source"]
    assert records[0]["warnings"] == ["quantity-change"]


def test_long_text_blocks_cover_all_words_and_have_source_intervals():
    text = " ".join(f"word{i}" for i in range(500))
    blocks = split_text(text)
    assert " ".join(blocks) == text
    assert all(len(block) <= 1200 for block in blocks)
    groups = source_blocks((Segment(10, 30, text),))
    assert len(groups) > 1
    assert all(group.start == 10 and group.end == 30 and group.uncertain for group in groups)
    with pytest.raises(CleanupError, match="token"):
        split_text("x" * 1201)


def test_ai_versions_preserve_raw_balanced_and_prior_results(ready):
    store, session = ready
    raw = store.session_dir(session.id) / "raw-transcript.json"
    balanced = store.session_dir(session.id) / "balanced-transcript.json"
    before = [sha256_file(path) for path in (raw, balanced)]
    first = cleanup_session(store, session.id, Formatter())
    first_payload = json.loads(first.read_text())
    cleanup_session(store, session.id, Formatter(), mode="dictation", style="medium")
    history = list((store.session_dir(session.id) / "ai-cleanup-history").glob("*.json"))
    assert len(history) == 2
    assert any(json.loads(path.read_text()) == first_payload for path in history)
    assert before == [sha256_file(path) for path in (raw, balanced)]
    result = store.load_transcript(session.id, "ai")
    assert result.transformation["source_sha256"] == before[0]
    assert result.transformation["mode"] == "dictation"
    assert result.provenance.model == DEFAULT_MODEL
    assert store.load_session(session.id).status == "ready"


def test_cancellation_or_model_error_does_not_replace_previous_version(ready):
    store, session = ready
    output = cleanup_session(store, session.id, Formatter())
    before = output.read_bytes()
    with pytest.raises(CleanupCancelled):
        cleanup_session(store, session.id, Formatter(), cancel_requested=lambda: True)

    class Failure:
        def generate(self, *args):
            raise RuntimeError("model failed")

    with pytest.raises(RuntimeError, match="model failed"):
        cleanup_session(store, session.id, Failure())
    assert output.read_bytes() == before
    assert len(list((output.parent / "ai-cleanup-history").glob("*.json"))) == 1


def test_cancel_after_generation_does_not_publish(ready):
    store, session = ready
    cancelled = False

    class Stop:
        def generate(self, text, *args):
            nonlocal cancelled
            cancelled = True
            return text

    with pytest.raises(CleanupCancelled):
        cleanup_session(store, session.id, Stop(), cancel_requested=lambda: cancelled)
    assert not (store.session_dir(session.id) / "ai-transcript.json").exists()


def test_cli_session_cleanup_exports_all_formats(ready, monkeypatch):
    store, session = ready
    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *args: Formatter())
    base = ["--data-dir", str(store.data_dir)]
    assert main(base + ["cleanup", session.id]) == 0
    for fmt in ("text", "markdown", "json", "srt"):
        assert main(base + ["export", session.id, "--layer", "ai", "--format", fmt]) == 0
    exported = json.loads((store.exports_dir(session.id) / f"{session.id}.ai.json").read_text())
    assert exported["transformation"]["source_layer"] == "raw"
    assert exported["transformation"]["model_revision"]


def test_cli_text_cleanup_preserves_input_and_refuses_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *args: Formatter())
    source = tmp_path / "input.txt"
    source.write_text("um keep 5 volts")
    output = tmp_path / "output.json"
    base = [
        "--data-dir",
        str(tmp_path / "library"),
        "cleanup-text",
        str(source),
        "--output",
        str(output),
        "--format",
        "json",
        "--mode",
        "dictation",
    ]
    assert main(base) == 0
    assert json.loads(output.read_text())["text"] == "Keep 5 volts."
    assert source.read_text() == "um keep 5 volts"
    assert main(base) == 1
    assert main(base + ["--overwrite"]) == 0
    assert main(["cleanup-text", str(source), "--output", str(source), "--overwrite"]) == 1


def test_cli_requires_cleanup_model_and_never_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "audio_transcriber.acquisition.https_fetcher", lambda *args: pytest.fail("network")
    )
    assert main(["--data-dir", str(tmp_path), "cleanup", "unknown-session"]) == 1
    assert (
        main(
            [
                "--data-dir",
                str(tmp_path),
                "transcribe",
                "--cleanup",
                "off",
                "--formatting",
                "off",
                "file.wav",
                "--model",
                DEFAULT_MODEL,
            ]
        )
        == 1
    )


def test_formatted_exports_keep_paragraphs_and_lists():
    from audio_transcriber.export import plain_text, render
    from audio_transcriber.models import InferenceProvenance, Transcript

    transcript = Transcript(
        (Segment(0, 10, "Hello.\n\n1. First.\n2. Second."), Segment(10, 20, "Another paragraph.")),
        InferenceProvenance("cleanup", "fixture", "CPU", "CPU"),
        transformation={"mode": "dictation"},
    )
    assert plain_text(transcript) == "Hello.\n\n1. First.\n2. Second.\n\nAnother paragraph.\n"
    markdown = render(transcript, "ai", "markdown", "Test")
    assert "\n1. First.\n2. Second.\n\nAnother paragraph." in markdown
    assert "- [" not in markdown


@pytest.mark.parametrize(
    ("mode", "level", "override"),
    [
        ("lecture", "medium", False),
        ("dictation", "medium", False),
        ("lecture", "light", True),
        ("dictation", "light", True),
    ],
)
def test_transcribe_chains_selected_cleanup(
    mode, level, override, tmp_path, three_second_wav, monkeypatch
):
    import audio_transcriber.cli as cli

    monkeypatch.setattr(cli, "make_model", lambda *args: Formatter())
    library = tmp_path / "library"
    assert (
        main(
            [
                "--data-dir",
                str(library),
                "transcribe",
                str(three_second_wav),
                "--model",
                "mock",
                "--cleanup-mode",
                mode,
                *(["--cleanup", level] if override else []),
            ]
        )
        == 0
    )
    store = SessionStore(library)
    session_id = next(store.lectures.iterdir()).name
    ai = store.load_transcript(session_id, "ai")
    assert ai.transformation["style"] == level
    formatted = store.load_transcript(session_id, "formatted")
    assert formatted.transformation["style"] == ("mixed" if mode == "lecture" else "prose")
    assert store.load_session(session_id).status == "ready"
    assert store.load_transcript(session_id, "raw").text == "synthetic transcript"


def test_off_never_loads_cleanup_and_failure_keeps_transcript(
    tmp_path, three_second_wav, monkeypatch, capsys
):
    import audio_transcriber.cli as cli

    def unavailable(*args):
        raise CleanupError("model missing")

    monkeypatch.setattr(cli, "make_model", unavailable)
    library = tmp_path / "library"
    command = [
        "--data-dir",
        str(library),
        "transcribe",
        "--cleanup",
        "off",
        "--formatting",
        "off",
        str(three_second_wav),
        "--model",
        "mock",
    ]
    assert main([*command, "--cleanup", "off"]) == 0
    assert main([*command, "--cleanup", "light"]) == 1
    assert "Transcription is ready and can be exported" in capsys.readouterr().err
    store = SessionStore(library)
    for directory in store.lectures.iterdir():
        assert store.load_session(directory.name).status == "ready"
        assert store.load_transcript(directory.name, "raw").text
        assert not (directory / "ai-transcript.json").exists()


def fake_runtime(monkeypatch, devices, load_failure=False, generate_failure=False, cancelled=None):
    import sys
    from types import SimpleNamespace

    from audio_transcriber.ai_cleanup import LocalCleanupModel

    loads = []
    answer = "<think>\n\n</think>\n\nThe result."  # The think block is stripped before use.

    class History(list):
        extra = None

        def set_extra_context(self, value):
            self.extra = value

    class Pipeline:  # NPU: one request at a time.
        def __init__(self, folder, device, config):
            loads.append(device)
            self.device = device

        def generate(self, *args, **kwargs):
            assert args[0].extra == {"enable_thinking": False}
            return SimpleNamespace(
                texts=[answer],
                perf_metrics=SimpleNamespace(get_num_generated_tokens=lambda: 4),
            )

    class Handle:
        def __init__(self, ids):
            self.ids, self.status = ids, 0

        def get_status(self):
            return self.status

        def cancel(self):
            self.status = 2

        def read_all(self):
            return [SimpleNamespace(generated_ids=self.ids)]

    class Tokenizer:
        def apply_chat_template(self, chat, add_generation_prompt, extra_context):
            assert add_generation_prompt and extra_context == {"enable_thinking": False}
            return f"{chat[0]['content']}|{chat[1]['content']}"

        def decode(self, ids):
            return answer if ids else ""

    class Batching:  # CPU and GPU: requests sent together.
        def __init__(self, folder, scheduler, device, config):
            loads.append(device)
            self.device, self.config, self.handles, self.steps = device, config, [], 0
            if device == "GPU" and load_failure:
                raise RuntimeError("driver failure")

        def get_tokenizer(self):
            return Tokenizer()

        def get_config(self):
            return SimpleNamespace()

        def add_request(self, number, prompt, config):
            if self.device == "GPU" and generate_failure:
                raise RuntimeError("generation failure")
            assert config.max_new_tokens == 1024 and not config.apply_chat_template
            # "runaway" fills the whole output limit.
            handle = Handle([7] * (1024 if prompt.endswith("|runaway") else 4))
            self.handles.append(handle)
            return handle

        def has_non_finished_requests(self):
            return any(h.status == 0 for h in self.handles)

        def step(self):
            self.steps += 1
            next(h for h in self.handles if h.status == 0).status = 1

    monkeypatch.setitem(
        sys.modules,
        "openvino",
        SimpleNamespace(Core=lambda: SimpleNamespace(available_devices=devices)),
    )
    monkeypatch.setitem(
        sys.modules,
        "openvino_genai",
        SimpleNamespace(
            LLMPipeline=Pipeline,
            ContinuousBatchingPipeline=Batching,
            SchedulerConfig=SimpleNamespace,
            GenerationStatus=SimpleNamespace(RUNNING=0),
            ChatHistory=History,
            StreamingStatus=SimpleNamespace(STOP=1, RUNNING=0),
        ),
    )
    return LocalCleanupModel(
        __import__("pathlib").Path("fixture"), cancel_requested=cancelled
    ), loads


@pytest.mark.parametrize("devices,expected", [(["CPU"], "CPU"), (["CPU", "GPU.0", "NPU"], "GPU")])
def test_cleanup_auto_uses_gpu_or_cpu(monkeypatch, devices, expected):
    model, loads = fake_runtime(monkeypatch, devices)
    assert model.generate("the result", "lecture", "light") == "The result."
    assert model.device == expected
    assert loads == [expected]
    assert model.fallback_reason is None


@pytest.mark.parametrize("load_failure,generate_failure", [(True, False), (False, True)])
def test_auto_retries_original_on_cpu_and_records_fallback(
    monkeypatch, load_failure, generate_failure, ready
):
    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"], load_failure, generate_failure)
    store, session = ready
    cleanup_session(store, session.id, model, device="AUTO")
    ai = store.load_transcript(session.id, "ai")
    assert loads == ["GPU", "CPU"]
    assert ai.provenance.requested_device == "AUTO"
    assert ai.provenance.actual_device == "CPU"
    assert "GPU failed" in ai.transformation["device_fallback"]
    assert ai.transformation["blocks"][0]["actual_device"] == "CPU"
    model.generate("again", "lecture", "light")
    assert loads == ["GPU", "CPU"]


def test_fallback_is_announced_when_it_happens(monkeypatch):
    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"], load_failure=True)
    told = []
    model.on_fallback = told.append
    model.generate("the result", "lecture", "light")
    assert loads == ["GPU", "CPU"]
    assert len(told) == 1 and told[0].startswith("GPU failed")


def test_compiled_cache_is_named_for_the_pipeline_and_drops_older_ones(tmp_path):
    root = tmp_path / "AUTO"
    current_cpu = f"CPU-{PIPELINE_CACHE_ID}-ov2026.4.0"
    for stale in (
        "GPU",
        "CPU",
        "GPU-one-request-v0-ov2026.4.0",
        f"GPU-{PIPELINE_CACHE_ID}-ov2026.3.0",
    ):
        (root / stale).mkdir(parents=True)
        (root / stale / "model.blob").write_bytes(b"old")
        (root / stale / "model.blob").chmod(0o444)  # OpenVINO saves its blob read-only.
    (root / current_cpu).mkdir()
    cache = compiled_cache(root, "GPU", "2026.4.0-22959-99c81491cc3-releases/2026/4")
    assert cache == root / f"GPU-{PIPELINE_CACHE_ID}-ov2026.4.0"
    # Another device's folder for this pipeline stays; every older folder goes.
    assert sorted(p.name for p in root.iterdir()) == sorted([cache.name, current_cpu])
    (cache / "kept.blob").write_bytes(b"new")
    assert compiled_cache(root, "GPU", "2026.4.0") == cache
    assert (cache / "kept.blob").exists()


def test_gpu_retries_with_fresh_cache_before_falling_back(monkeypatch, tmp_path):
    import sys
    from pathlib import Path

    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"])
    model.cache_dir = tmp_path
    monkeypatch.setattr(sys.modules["openvino"], "get_version", lambda: "2026.4.0", raising=False)
    folder = compiled_cache(tmp_path, "GPU", "2026.4.0")
    broken = folder / "broken.blob"
    broken.write_bytes(b"stale")
    genai = sys.modules["openvino_genai"]
    build = genai.ContinuousBatchingPipeline

    def build_checked(path, scheduler, device, config):
        pipeline = build(path, scheduler, device, config)
        if (Path(config["CACHE_DIR"]) / broken.name).exists():
            raise RuntimeError("Incorrect block size for Paged Attention")
        return pipeline

    monkeypatch.setattr(genai, "ContinuousBatchingPipeline", build_checked)
    assert model.generate("the result", "lecture", "light") == "The result."
    assert loads == ["GPU", "GPU"]
    assert not broken.exists() and folder.is_dir()
    assert model.fallback_reason is None


def test_gpu_can_run_without_cache_when_disk_is_full(monkeypatch, tmp_path):
    import errno
    import sys

    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"])
    model.cache_dir = tmp_path
    monkeypatch.setattr(sys.modules["openvino"], "get_version", lambda: "2026.4.0", raising=False)
    genai = sys.modules["openvino_genai"]
    build = genai.ContinuousBatchingPipeline

    def build_checked(path, scheduler, device, config):
        pipeline = build(path, scheduler, device, config)
        if "CACHE_DIR" in config:
            raise OSError(errno.ENOSPC, "No space left on device")
        return pipeline

    monkeypatch.setattr(genai, "ContinuousBatchingPipeline", build_checked)
    assert model.generate("the result", "lecture", "light") == "The result."
    assert loads == ["GPU", "GPU"]
    assert model.fallback_reason is None


def test_text_model_reports_a_fallback_for_each_job(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    from audio_transcriber import cli, resident

    model = SimpleNamespace(fallback_reason=None)
    monkeypatch.setattr(cli, "make_model", lambda *args: model)
    monkeypatch.setattr(resident, "CACHE", {})
    assert cli.text_model(DEFAULT_MODEL, tmp_path, "AUTO", tmp_path, None) is model
    assert "cleanup_fallback" not in capsys.readouterr().out
    model.on_fallback("GPU failed: RuntimeError: block size\nCheck failed")
    assert capsys.readouterr().out == "cleanup_fallback: GPU failed: RuntimeError: block size\n"
    # A resident model that already moved is reported again for the next job.
    model.fallback_reason = "GPU failed: RuntimeError: block size"
    cli.text_model(DEFAULT_MODEL, tmp_path, "AUTO", tmp_path, None)
    assert capsys.readouterr().out.startswith("cleanup_fallback: GPU failed")


def test_explicit_device_failure_and_cancellation_do_not_fall_back(monkeypatch):
    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"], load_failure=True)
    model.device = model.requested_device = "GPU"
    with pytest.raises(RuntimeError, match="driver failure"):
        model.generate("source", "lecture", "light")
    assert loads == ["GPU"]
    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"], cancelled=lambda: True)
    with pytest.raises(CleanupCancelled):
        model.generate("source", "lecture", "light")
    assert loads == []


def test_requests_are_batched_reused_and_runaways_flagged(monkeypatch):
    from audio_transcriber.ai_cleanup import RunawayOutput

    model, loads = fake_runtime(monkeypatch, ["CPU", "GPU"])
    seen = []
    answers = model.generate_many(
        ["a", "runaway", "a"], "lecture", "light", lambda done, total: seen.append((done, total))
    )
    assert answers == ["The result.", None, "The result."]
    assert loads == ["GPU"]
    assert model.pipeline.config["KV_CACHE_PRECISION"] == "f16"
    assert len(model.pipeline.handles) == 2  # The repeated request was sent once.
    assert seen == [(1, 2), (2, 2)]
    assert model.generate("a", "lecture", "light") == "The result."
    assert len(model.pipeline.handles) == 2  # Answered from the earlier result.
    with pytest.raises(RunawayOutput):
        model.generate("runaway", "lecture", "light")


def test_batch_stops_between_steps(monkeypatch):
    def stop():
        return model.pipeline is not None and model.pipeline.steps >= 1

    model, _ = fake_runtime(monkeypatch, ["CPU"], cancelled=stop)
    with pytest.raises(CleanupCancelled):
        model.generate_many(["a", "b", "c"], "lecture", "light")
    assert model.pipeline.steps == 1  # Stopped at the next step.
    assert not model.pipeline.has_non_finished_requests()
    assert not model.answers


def counting_model(monkeypatch, cancel=False):
    """The real answer cache over a fake generator, and the batches that reach it."""
    from audio_transcriber.ai_cleanup import LocalCleanupModel

    batches = []

    def generate(texts, mode, style, progress=None):
        batches.append(list(texts))
        if cancel:
            raise CleanupCancelled("stopped")
        return [None if "runaway" in text else f"{style} {text}" for text in texts]

    model = LocalCleanupModel(Path("fixture"), "CPU")
    monkeypatch.setattr(model, "_generate", generate)
    return model, batches


def read_back(model, texts):
    """What the callers do after prefetching a job: one generate() per block, in order."""
    from audio_transcriber.ai_cleanup import generate_or_none

    return [generate_or_none(model, text, "lecture", "light") for text in texts]


@pytest.mark.parametrize("count", [256, 257, 320, 900])
def test_a_job_larger_than_the_answer_cache_is_sent_once(monkeypatch, count):
    from audio_transcriber.ai_cleanup import ANSWER_CACHE

    model, batches = counting_model(monkeypatch)
    texts = [f"runaway {i}" if i % 7 == 0 else f"block {i}" for i in range(count)]
    job = [*texts, texts[0], texts[1]]  # Repeats far apart.
    expected = [None if "runaway" in text else f"light {text}" for text in job]
    assert model.generate_many(job, "lecture", "light") == expected
    assert len(model.answers) <= ANSWER_CACHE
    assert read_back(model, job) == expected
    assert batches == [texts]  # Each distinct request once and together, runaways included.
    assert not model._prefetched
    evicted = [text for text in texts if ("lecture", "light", text) not in model.answers]
    assert model.generate_many(job, "lecture", "light") == expected
    assert batches[1:] == ([evicted] if evicted else [])
    assert read_back(model, job) == expected


@pytest.mark.parametrize("cached,other,new", [(100, 156, 50), (40, 216, 1), (100, 0, 250)])
def test_a_jobs_cached_answers_outlast_its_new_ones(monkeypatch, cached, other, new):
    model, batches = counting_model(monkeypatch)
    old = [f"old {i}" for i in range(cached)]
    fresh = [f"new {i}" for i in range(new)]
    model.generate_many(old, "lecture", "light")  # The oldest answers in the cache.
    model.generate_many([f"other {i}" for i in range(other)], "lecture", "heavy")
    del batches[:]
    job = [*fresh, *old]
    expected = [f"light {text}" for text in job]
    assert model.generate_many(job, "lecture", "light") == expected
    assert read_back(model, job) == expected
    assert batches == [fresh]


def test_a_cancelled_large_job_keeps_earlier_answers_and_can_run_again(monkeypatch):
    model, batches = counting_model(monkeypatch)
    job = [f"block {i}" for i in range(320)]
    expected = [f"light {text}" for text in job]
    assert model.generate_many(job[:20], "lecture", "light") == expected[:20]
    stopped, tried = counting_model(monkeypatch, cancel=True)
    with monkeypatch.context() as patch:
        patch.setattr(model, "_generate", stopped._generate)
        with pytest.raises(CleanupCancelled):
            model.generate_many(job, "lecture", "light")
    assert tried == [job[20:]] and len(model.answers) == 20
    assert read_back(model, job[:20]) == expected[:20]
    assert model.generate_many(job, "lecture", "light") == expected
    assert read_back(model, job) == expected
    assert batches == [job[:20], job[20:]]


def test_npu_sends_one_request_at_a_time(monkeypatch):
    model, loads = fake_runtime(monkeypatch, ["CPU", "NPU"])
    model.device = model.requested_device = "NPU"
    assert model.generate_many(["a", "b"], "lecture", "light") == ["The result."] * 2
    assert loads == ["NPU"]


def test_resume_chains_cleanup_only_after_ready(tmp_path, three_second_wav, monkeypatch):
    import audio_transcriber.cli as cli

    calls = []

    def fixture(*args):
        calls.append(args[2])
        return Formatter()

    monkeypatch.setattr(cli, "make_model", fixture)
    library = tmp_path / "library"
    stop = tmp_path / "pause"
    stop.touch()
    common = ["--data-dir", str(library)]
    assert (
        main(
            [
                *common,
                "transcribe",
                "--cleanup",
                "off",
                "--formatting",
                "off",
                str(three_second_wav),
                "--model",
                "mock",
                "--cleanup",
                "light",
                "--stop-file",
                str(stop),
            ]
        )
        == 130
    )
    assert calls == []
    session_id = next((library / "lectures").iterdir()).name
    stop.unlink()
    assert (
        main(
            [
                *common,
                "resume",
                session_id,
                "--model",
                "mock",
                "--cleanup",
                "light",
                "--stop-file",
                str(stop),
            ]
        )
        == 0
    )
    assert calls == ["AUTO"]
    assert SessionStore(library).load_transcript(session_id, "ai").text


@pytest.mark.parametrize(
    "source,candidate",
    [
        (
            "If a test fails, try it yourself and you'll",
            "If a test fails, try it yourself and you'll see where you went wrong.",
        ),
        (
            "We have not measured power use yet, so",
            "We have not measured power use yet, so it might be efficient.",
        ),
    ],
)
def test_lecture_clipped_end_cannot_be_completed(source, candidate):
    assert "unfinished-tail-change" in check_candidate(source, candidate, "lecture")


def test_clipped_ending_allows_punctuation_hesitation_and_repeat_cleanup():
    source = "um if a test fails you try it yourself and and you'll uh"
    candidate = "If a test fails, you try it yourself and you'll"
    assert not check_candidate(source, candidate, "lecture")
    assert not check_candidate("It is ready for you", "It is ready for you.", "lecture")
    assert not check_candidate("send the reply", "Send the reply.", "dictation")


def test_new_uncertainty_annotation_is_guarded_but_source_labels_are_retained():
    assert "invented-annotation" in check_candidate(
        "The supply is five volts", "The supply is [inaudible] volts", "lecture"
    )
    assert not check_candidate(
        "The supply is [inaudible] volts", "The supply is [inaudible] volts.", "lecture"
    )


def test_unsafe_clipped_completion_retains_full_source_block():
    class Completes:
        def generate(self, *args):
            return "If a test fails, try it yourself and you'll see where you went wrong."

    source = "If a test fails try it yourself and you'll"
    text, records = cleanup_text(source, Completes(), "lecture", "light")
    assert text == source
    assert records[0]["used_source"]
    assert "unfinished-tail-change" in records[0]["warnings"]


@pytest.mark.parametrize(
    "source,candidate",
    [
        (
            "It looked like there would be enough demand to open a section.",
            "There would be enough demand to open a section.",
        ),
        ("The supply might be faulty.", "The supply is faulty."),
        ("I think the result is useful.", "The result is useful."),
    ],
)
def test_lecture_uncertainty_cannot_be_dropped(source, candidate):
    assert "uncertainty-loss" in check_candidate(source, candidate, "lecture")


def test_uncertainty_punctuation_and_equivalent_marker_are_allowed():
    assert not check_candidate(
        "um the supply might be faulty", "The supply might be faulty.", "lecture"
    )
    assert not check_candidate("The supply might be faulty", "The supply may be faulty.", "lecture")
    assert not check_candidate("maybe call Alex", "Call Alex.", "dictation")


def test_each_cleanup_level_has_its_own_instructions_and_example():
    from audio_transcriber.ai_cleanup import STYLES, cleanup_examples, system_prompt

    assert STYLES == ("light", "medium", "heavy")
    prompts = {style: system_prompt("lecture", style) for style in STYLES}
    assert len(set(prompts.values())) == 3
    assert "Rewrite for easy reading" in prompts["heavy"]
    examples = [cleanup_examples("lecture", style)[0][1] for style in STYLES]
    assert len(examples[2]) < len(examples[1])  # Heavy goes further than medium.


def test_cli_accepts_heavy_cleanup(ready, monkeypatch):
    store, session = ready
    styles = []

    class Fixture:
        def generate(self, text, mode, style):
            styles.append(style)
            return text

    monkeypatch.setattr("audio_transcriber.cli.make_model", lambda *args: Fixture())
    common = ["--data-dir", str(store.data_dir), "cleanup", session.id, "--summary", "off"]
    assert main([*common, "--style", "heavy"]) == 0
    assert styles == ["heavy"]
    assert store.load_transcript(session.id, "ai").transformation["style"] == "heavy"


def test_dropping_a_dangling_connector_is_not_an_invented_ending():
    source = "all those goals are things that I'd very much agree with and"
    assert (
        check_candidate(source, "All those goals are things I'd very much agree with.", "lecture")
        == []
    )
    invented = "All those goals are things I'd agree with and pursue next year."
    assert "unfinished-tail-change" in check_candidate(source, invented, "lecture")


def test_thousands_separators_are_the_same_quantity():
    from audio_transcriber.ai_cleanup import numeric_values

    assert numeric_values("10,000 lines, not 1000") == numeric_values("10000 lines, not 1,000")


def test_copied_example_text_is_rejected():
    source = "want to work on it while I'm here"
    leaked = (
        "The period is not constant, and the 5 volt supply cannot be replaced with 50 volts. "
        + source
    )
    assert "example-leak" in check_candidate(source, leaked, "lecture")


@pytest.mark.parametrize(("style", "kept"), [("light", False), ("medium", True), ("heavy", True)])
def test_dropped_filler_hedges_are_flagged_not_discarded_above_light(style, kept):
    from audio_transcriber.ai_cleanup import clean_segments

    source = "I don't know, I guess the pump is loud and we measured it twice last week."

    class Trims:
        def generate(self, text, mode, style):
            return "The pump is loud, and we measured it twice last week."

    output, records = clean_segments((Segment(0, 1, source),), Trims(), "lecture", style)
    assert (output[0].text != source) is kept
    assert output[0].uncertain
    assert set(records[0]["warnings"]) == {"negation-change", "uncertainty-loss"}


def test_reworded_command_example_is_rejected():
    source = "all those goals are things that I'd very much agree with and wanna work on"
    leaked = "All those goals are things I'd like to achieve. New paragraph, then stop. Period."
    assert "example-leak" in check_candidate(source, leaked, "dictation")
    assert "example-leak" not in check_candidate(
        source,
        "All those goals are things I'd very much agree with and want to work on.",
        "dictation",
    )


def test_examples_are_instructions_not_conversation_turns():
    from audio_transcriber.ai_cleanup import instructions, system_prompt

    text = instructions("dictation", "medium")
    assert text.startswith(system_prompt("dictation", "medium"))
    assert "never copy their wording" in text
    assert "Example input:\nI need the red cable" in text
    assert instructions("summary", "part") == system_prompt("summary", "part")


def test_a_runaway_block_keeps_its_source_and_the_rest_proceed():
    from audio_transcriber.ai_cleanup import RunawayOutput, clean_segments

    class OneRunaway:
        def generate(self, text, mode, style):
            if "second" in text:
                raise RunawayOutput("too long")
            return text.capitalize() + "."

    first = "the first block " * 60
    second = "the second block " * 60
    output, records = clean_segments(
        (Segment(0, 1, first), Segment(1, 2, second)), OneRunaway(), "lecture", "light"
    )
    assert [r["used_source"] for r in records] == [False, True]
    assert records[1]["warnings"] == ["runaway-output"]
    assert output[1].text.strip() == second.strip()


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("call at 10.30", "Call at 10:30."),
        ("call at 10 30", "Call at 10:30."),
        ("call at 1030", "Call at 10:30."),
        ("call at 10:30", "Call at 10:30."),
        ("standup at 9.15", "Standup at 9:15."),
        ("meet at 10.30am", "Meet at 10:30 a.m."),
        ("meet at 10 am", "Meet at 10:00 AM."),
        ("meet at 10 o'clock", "Meet at 10:00."),
        ("we need 1030 chairs", "We need 1,030 chairs."),
    ],
)
def test_equivalent_time_formats_are_the_same_quantity(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "quantity-change" not in check_candidate(source, candidate, mode)


@pytest.mark.parametrize("mode", ["lecture", "dictation"])
@pytest.mark.parametrize(
    "source,candidate,warning",
    [
        ("Meet at 10:30 AM.", "Meet at 10:30 PM.", "quantity-change"),
        ("The measured value is 10.30.", "The measured value is 10:30.", "quantity-change"),
        (
            "Set the first channel to 5 volts and the second to 12 watts.",
            "Set the first channel to 5 watts and the second to 12 volts.",
            "unit-added",
        ),
        ("Meet at 10.30 AM.", "Meet at 10:30 AM.", ""),
        ("call at 1215", "Call at 12:15.", ""),
        ("growth was 12 percent", "Growth was 12%.", ""),
        ("Use 5 volts and 12 watts.", "Use 5 V and 12 W.", ""),
        ("Use the 5-volt board.", "Use the 5V board.", ""),
        ("It travels at 50 miles per hour.", "It travels at 50 mph.", ""),
        ("Use 5 watts.", "Use 5 kW.", "unit-added"),
        ("Use 5 volts.", "Use 5.", "unit-added"),
    ],
)
def test_medium_cleanup_keeps_time_meaning_and_units_with_their_amounts(
    tmp_path, three_second_wav, mode, source, candidate, warning
):
    class FixedModel:
        def generate(self, *_):
            return candidate

    store = SessionStore(tmp_path / "library")
    session = BatchRunner(
        store,
        lambda _: MockSpeechEngine([Segment(0, 1, source)]),
        [],
        BatchOptions(model_id="mock", requested_device="CPU"),
    ).run_new(three_second_wav)
    cleanup_session(store, session.id, FixedModel(), mode=mode, style="medium")
    result = store.load_transcript(session.id, "ai")
    assert result.text == (source if warning else candidate)
    (block,) = result.transformation["blocks"]
    assert block["used_source"] == bool(warning)
    assert block["warnings"] == ([warning] if warning else [])


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("call at 10.30", "Call at 10:35."),
        ("call at 10.30", "Call at 22:30."),
        ("call at 1030", "Call at 11:30."),
        ("call at 10", "Call at 10:00."),  # An hour alone might not be a time.
        ("it costs $10.30", "It costs $10:30."),
        ("pages 10 30", "Pages 10 and 31."),
        ("version 3.10", "Version 3.1."),
        ("say 1215 then", "Say 12:15, then."),
        ("pages 10 30", "Pages 10:30."),
        ("meet at 10.30 pm", "Meet at 10:30."),
        ("meet at 10:30", "Meet at 10:30 PM."),
    ],
)
def test_different_times_and_numbers_are_still_rejected(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "quantity-change" in check_candidate(source, candidate, mode)


def test_medium_dictation_preserves_explicit_self_correction():
    candidate = "Set it to 12 watts."

    class FixedModel:
        def generate(self, *_):
            return candidate

    text, records = cleanup_text(
        "Set it to 5 volts, no sorry, 12 watts.", FixedModel(), "dictation", "medium"
    )
    assert text == candidate and not records[0]["used_source"]


def test_spaced_numbers_stay_separate_unless_written_as_that_time():
    assert not check_candidate("pages 10 30 and 45", "Pages 10, 30, and 45.", "lecture")


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("the total is 62,500, I think", "The total is $62,500, I think."),
        ("it grew 12", "It grew 12%."),
        ("it was 30 outside", "It was 30° outside."),
        ("it costs 40", "It costs £40."),
        ("it costs 40", "It costs 40 euros."),
        ("we ran 5", "We ran 5 km."),
        ("the file is 200", "The file is 200 MB."),
        ("wait 10", "Wait 10 minutes."),
    ],
)
def test_added_unit_or_currency_is_rejected(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "unit-added" in check_candidate(source, candidate, mode)


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("it cost 340 dollars", "It cost $340."),
        ("it cost $340", "It cost 340 dollars."),
        ("it grew 12 percent and then 14 percent", "It grew 12 percent, then 14 percent."),
        ("it was 30 degrees", "It was 30°."),
        ("20 degrees celsius", "20 °C"),
        ("we ran 5 kilometers", "We ran 5 km."),
        ("a 200 megabyte file", "A 200 MB file."),
        ("second we need the drives", "Second, we need the drives."),
    ],
)
def test_spoken_units_may_be_written_as_symbols(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "unit-added" not in check_candidate(source, candidate, mode)


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("growth was 12 percent", "Growth was 12%."),
        ("growth was 12 %", "Growth was 12 per cent."),
        ("growth was 10.30 per cent", "Growth was 10.30%."),
    ],
)
def test_equivalent_percentage_formats_are_accepted(source, candidate):
    for mode in ("lecture", "dictation"):
        assert not check_candidate(source, candidate, mode)


@pytest.mark.parametrize(
    "source,candidate",
    [
        ("growth was 12 percent", "Growth was 13%."),
        ("growth was 12 percent", "Growth was 12."),
        ("growth was 12", "Growth was 12%."),
        ("growth was 12 percentage points", "Growth was 12%."),
    ],
)
def test_changed_percentages_are_rejected(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "quantity-change" in check_candidate(source, candidate, mode)


def test_added_unit_keeps_the_source_block():
    class Dollar:
        def generate(self, *args):
            return "The total is $62,500, I think."

    text, records = cleanup_text("the total is 62,500, I think", Dollar(), "dictation", "medium")
    assert text == "the total is 62,500, I think"
    assert records[0]["used_source"] and "unit-added" in records[0]["warnings"]


@pytest.mark.parametrize(
    ("source", "candidate"),
    [
        ("It weighs 5kg", "It weighs 50kg"),
        ("She finished 3rd", "She finished 4th"),
        ("We ran 10km", "We ran 100km"),
        ("It is 2x faster", "It is 10x faster"),
        ("Back in the 1990s", "Back in the 1980s"),
        ("It took fifteen minutes", "It took fifty minutes"),
        ("About 5 million people", "About 5 billion people"),
    ],
)
def test_digits_with_suffixes_and_number_or_scale_words_are_checked(source, candidate):
    for mode in ("lecture", "dictation"):
        assert "quantity-change" in check_candidate(source, candidate, mode)


@pytest.mark.parametrize(
    ("source", "candidate"),
    [
        ("This is the one I mean, you know.", "This is what I mean."),
        ("Well, no one came to the talk.", "Well, nobody came to the talk."),
        ("One of the reasons is cost.", "A reason is cost."),
        ("It costs about a hundred dollars.", "It costs about one hundred dollars."),
    ],
)
def test_one_that_is_not_a_quantity_can_change(source, candidate):
    for mode in ("lecture", "dictation"):
        assert check_candidate(source, candidate, mode) == []


@pytest.mark.parametrize(
    ("source", "candidate", "modes"),
    [
        ("It weighs one kg.", "It weighs two kg.", ("lecture", "dictation")),
        ("We need one hundred chairs.", "We need two hundred chairs.", ("lecture", "dictation")),
        ("Pick one or two examples.", "Pick two or three examples.", ("lecture", "dictation")),
        ("About a hundred people came.", "About a thousand people came.", ("lecture", "dictation")),
        ("It took 15 minutes.", "It took 50 minutes.", ("lecture", "dictation")),
        # Dropping a number is refused in lecture mode only; dictation may shorten.
        ("It weighs one kg.", "It weighs a kg.", ("lecture",)),
        ("Count one, two, three.", "Count two, three.", ("lecture",)),
        ("The lecture ran twenty-one minutes.", "The lecture ran twenty minutes.", ("lecture",)),
    ],
)
def test_one_as_a_quantity_and_other_number_words_are_still_checked(source, candidate, modes):
    for mode in modes:
        assert "quantity-change" in check_candidate(source, candidate, mode)
