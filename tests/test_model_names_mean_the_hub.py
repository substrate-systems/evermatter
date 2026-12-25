"""A model name means the hub model, whatever folder the process runs in.

Every lane that hands a model name to a library asks `model_cache.require_hub_name` first. The
library is a recorder here, so "the library was not called" is what each lane test decides.
"""

from __future__ import annotations

import ast
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from evermatter import (
    accel,
    bounded_rerank,
    claims,
    diarizer_sidecar,
    doctor,
    embedding_backend,
    embeddings,
    extract,
    logging_config,
    media_engines,
    media_jobs,
    model_cache,
    runtime_resources,
    sensing_nli,
    service_upgrade,
    voice_embed,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "evermatter"
MODEL = "BAAI/bge-base-en-v1.5"


class _Recorder:
    """A library constructor that only records its calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return types.SimpleNamespace(max_seq_length=512, half=lambda: None)

    @property
    def names(self) -> list[str]:
        return [args[0] for args, _ in self.calls]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("_MODEL", "_RERANKER", "_CLIP_MODEL"):
        monkeypatch.setattr(embeddings, name, None)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    monkeypatch.setattr(extract, "_WHISPER", None)
    monkeypatch.setattr(voice_embed, "_VOICE_MODEL", None)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "cache" / "hub"))
    monkeypatch.setattr(accel, "select_device", lambda *_a, **_k: "cpu")
    monkeypatch.setattr(runtime_resources, "configure_torch", lambda *_a, **_k: None)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The working directory of the process."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    recorder = _Recorder()
    module = types.ModuleType("sentence_transformers")
    module.SentenceTransformer = module.CrossEncoder = recorder
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    monkeypatch.setattr(embedding_backend, "require_tokenizer", lambda _name: "tokenizer.json")
    monkeypatch.setattr(
        embedding_backend, "profile_from_sentence_transformer",
        lambda *_a: types.SimpleNamespace(max_seq=512),
    )
    monkeypatch.setattr(embedding_backend, "resolve_backend", lambda: embedding_backend.TORCH)
    return recorder


# ------------------------------------------------------------------ the helper


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_a_name_that_the_folder_holds_is_refused(folder: Path, kind: str) -> None:
    entry = folder / "org" / "model"
    entry.parent.mkdir()
    entry.mkdir() if kind == "folder" else entry.write_text("x", encoding="utf-8")

    with pytest.raises(model_cache.ModelNameShadowed) as refusal:
        model_cache.require_hub_name("org/model")

    assert "org/model" in str(refusal.value)
    assert "start the process from another folder" in str(refusal.value)
    assert "Only if that folder is your own" in str(refusal.value)
    assert str(folder) not in str(refusal.value), "a job's stored reason carries no private path"


def test_a_short_name_is_also_checked_under_the_organization_it_resolves_to(folder: Path) -> None:
    (folder / "sentence-transformers" / "clip-ViT-B-32").mkdir(parents=True)
    with pytest.raises(model_cache.ModelNameShadowed):
        model_cache.require_hub_name("clip-ViT-B-32")


def test_other_names_and_paths_go_on(folder: Path, tmp_path: Path) -> None:
    (folder / "model").mkdir()
    for name in ("org/model", str(folder / "model"), "./model", "../work/model", "~/model"):
        assert model_cache.require_hub_name(name) == name


def test_a_backslash_path_is_a_path_on_windows_only() -> None:
    assert model_cache.is_path(".\\model", windows=True)
    assert model_cache.is_path("..\\model", windows=True)
    assert model_cache.is_path("C:" + "\\models\\model", windows=True)
    assert not model_cache.is_path("C:model", windows=True)
    assert not model_cache.is_path(".\\model", windows=False)
    assert not model_cache.is_path("org/model", windows=True)


# --------------------------------------------------------------- recall lanes


def test_the_encoder_is_unavailable_and_recovers_in_another_folder(
    folder: Path, tmp_path: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folder / MODEL).mkdir(parents=True)
    monkeypatch.setattr(embeddings, "MODEL_NAME", MODEL)

    assert embeddings.backend_unavailable() == "embedding_model_load_failed"
    assert library.calls == []

    monkeypatch.chdir(tmp_path)
    assert embeddings.backend_unavailable() is None, "the refusal is not remembered"
    assert library.names == [MODEL]


@pytest.mark.parametrize("backend", ["torch", "onnx"])
def test_the_reranker_is_unavailable(
    folder: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    (folder / embeddings.RERANKER_NAME).mkdir(parents=True)
    monkeypatch.setattr(embeddings, "RERANKER_BACKEND", backend)

    with pytest.raises(model_cache.ModelNameShadowed) as refusal:
        embeddings.get_reranker()

    assert library.calls == []
    assert bounded_rerank.failed(refusal.value)["decision"] == "failed"
    assert "your own" not in str(refusal.value), "this lane loads from the hub only"


def test_a_reranker_that_loads_in_the_background_logs_the_reason_and_the_remedy(
    folder: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (folder / embeddings.RERANKER_NAME).mkdir(parents=True)
    monkeypatch.setattr(bounded_rerank, "_failure", None)

    bounded_rerank._load()

    assert library.calls == []
    assert "an entry with the model's name" in caplog.text
    assert "start the process from another folder" in caplog.text


@pytest.mark.parametrize("lane", ["encoder", "reranker"])
def test_an_entry_that_appears_during_a_load_is_refused(
    folder: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    def tokenizer(name: str) -> str:
        (folder / name).mkdir(parents=True)
        return "tokenizer.json"

    monkeypatch.setattr(embedding_backend, "require_tokenizer", tokenizer)
    with pytest.raises(model_cache.ModelNameShadowed):
        if lane == "encoder":
            embedding_backend.load_encoder(MODEL, backend=embedding_backend.TORCH)
        else:
            embeddings.get_reranker()
    assert library.calls == []


def test_the_image_model_is_unavailable(folder: Path, library: _Recorder) -> None:
    (folder / embeddings.CLIP_MODEL_NAME).mkdir()
    with pytest.raises(embeddings.ClipUnavailable, match="start the process from another folder"):
        embeddings._clip_image_tower()
    assert library.calls == []


# ------------------------------------------------------ snapshots given as paths


def _snapshot(root: Path, class_ref: str, *, router: str | None = None) -> Path:
    root.mkdir(parents=True)
    module = "sentence_transformers.base.modules.Router" if router else class_ref
    (root / "modules.json").write_text(
        json.dumps([{"idx": 0, "name": "0", "path": "", "type": module}]), encoding="utf-8"
    )
    if router:
        (root / router).write_text(
            json.dumps({"types": {"query": class_ref}}), encoding="utf-8"
        )
    return root


@pytest.mark.parametrize("router", [None, "router_config.json", "config.json"])
def test_a_snapshot_that_names_its_own_classes_is_not_handed_over_as_a_path(
    tmp_path: Path, router: str | None
) -> None:
    own = _snapshot(tmp_path / "own", "local_code.Custom", router=router)
    plain = _snapshot(tmp_path / "plain", "sentence_transformers.models.Pooling", router=router)
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "config.json").write_text('{"types": null}', encoding="utf-8")

    with pytest.raises(model_cache.ModelFilesUnavailable, match="local_code.Custom"):
        model_cache.require_library_classes(own)
    assert model_cache.require_library_classes(plain) == plain
    assert model_cache.require_library_classes(bare) == bare


def test_the_onnx_reranker_passes_the_name_when_the_snapshot_names_its_own_classes(
    folder: Path, tmp_path: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = model_cache.hub_dir() / model_cache.snapshot_dirname(embeddings.RERANKER_NAME)
    _snapshot(root / "snapshots" / "abc", "local_code.Custom")
    (root / "refs").mkdir()
    (root / "refs" / "main").write_text("abc", encoding="ascii")
    monkeypatch.setattr(embeddings, "RERANKER_BACKEND", "onnx")

    embeddings.get_reranker()

    assert library.names == [embeddings.RERANKER_NAME]
    assert not library.calls[0][1].get("trust_remote_code")


def test_the_verifiers_refuse_a_snapshot_that_names_its_own_classes(
    tmp_path: Path, library: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _snapshot(tmp_path / "own", "local_code.Custom")
    pin = claims._active_pin()
    monkeypatch.setattr(claims, "_resolve_weights", lambda _pin: (pin.weights_sha256, str(own)))
    monkeypatch.setattr(claims, "_VERIFIER_MODEL", None)
    monkeypatch.setitem(
        sys.modules, "torch", types.SimpleNamespace(set_num_threads=lambda _count: None)
    )
    ident = types.SimpleNamespace(
        label_map_version=pin.label_map_version, instrument_id="test", fixture_set=pin.fixture_set
    )
    monkeypatch.setattr(sensing_nli, "identity", lambda: ident)
    monkeypatch.setattr(sensing_nli.sensing, "label_map", lambda _version: None)

    assert claims._load_verifier_predictor(pin) is None
    with pytest.raises(sensing_nli.Refused, match="local_code.Custom"):
        sensing_nli.admit()
    assert library.calls == []


# --------------------------------------------------------------- speech lanes


def _speech_library(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    recorder = _Recorder()
    module = types.ModuleType("faster_whisper")
    module.WhisperModel = recorder
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(
        extract.asr_runtime, "select_asr_runtime",
        lambda: types.SimpleNamespace(device="cpu", compute_type="int8"),
    )
    monkeypatch.setattr(extract, "_ensure_cuda_dll_path", lambda: None)
    return recorder


def test_speech_is_unavailable_and_says_why(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _speech_library(monkeypatch)
    (folder / extract.WHISPER_MODEL).mkdir()

    with pytest.raises(extract.ExtractionUnavailable) as refusal:
        extract._get_whisper()
    assert "start the process from another folder" in str(refusal.value)
    assert recorder.calls == []

    monkeypatch.chdir(tmp_path)
    extract._get_whisper()
    assert recorder.names == [extract.WHISPER_MODEL]


def test_an_entry_that_appears_while_the_speech_library_loads_is_refused(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _speech_library(monkeypatch)
    monkeypatch.setattr(
        extract, "_ensure_cuda_dll_path", lambda: (folder / extract.WHISPER_MODEL).mkdir()
    )
    with pytest.raises(extract.ModelNameRefused):
        extract._get_whisper()
    assert recorder.calls == []


def test_a_speech_model_path_still_loads(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _speech_library(monkeypatch)
    (folder / "model").mkdir()
    for name in (str(folder / "model"), "./model"):
        monkeypatch.setattr(extract, "WHISPER_MODEL", name)
        monkeypatch.setattr(extract, "_WHISPER", None)
        extract._get_whisper()
    assert recorder.names == [str(folder / "model"), "./model"]


def test_mlx_speech_is_unavailable(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _Recorder()
    module = types.ModuleType("mlx_whisper")
    module.transcribe = recorder
    monkeypatch.setitem(sys.modules, "mlx_whisper", module)
    monkeypatch.setattr(extract.MlxWhisperBackend, "_load_audio", staticmethod(str))
    (folder / extract.MLX_WHISPER_MODEL).mkdir(parents=True)
    backend = extract.MlxWhisperBackend()

    with pytest.raises(extract.ExtractionUnavailable):
        backend.transcribe(Path("recording.wav"))
    with pytest.raises(extract.ExtractionUnavailable):
        backend.prewarm()
    assert recorder.calls == []


def test_a_blocked_job_says_which_step_helps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media_engines.cloud_cell, "cloud_mode_enabled", lambda: False)
    row = {
        "id": 1, "binary_rel": "a.wav", "sidecar_rel": "a.md", "media_type": "audio",
        "state": media_jobs.BLOCKED, "attempts": 1, "blocked_context": None,
        "blocked_reason": media_jobs.ENGINE_UNAVAILABLE, "readings_cut": 0,
        "last_error": f"{extract.ModelNameRefused.__name__}: the folder holds an entry",
    }
    steps = (
        "start Evermatter from another folder, or give the model setting the full path of the "
        "folder with the model's name (only if that folder is your own, because its files can run code), then "
    )
    assert media_jobs._status_job(row)["next_action"] == f"{steps}retry"
    # A retry finds the earlier transcript complete, so a stopped reprocess names the new request.
    assert media_jobs._status_job({**row, "reprocess": 1})["next_action"] == f"{steps}reprocess the file again"
    row["last_error"] = "ExtractionUnavailable: no engine"
    assert "install" in media_jobs._status_job(row)["next_action"]


def test_doctor_shows_the_remedy_of_a_refused_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = "the model 'm' is not loaded; start the process from another folder"
    jobs = [{"error": f"{extract.ModelNameRefused.__name__}: {refusal}"}]
    status = {"healthy": True, "counts": {"blocked": 1, "failed": 0}, "jobs": jobs}
    monkeypatch.setattr(media_jobs, "status", lambda *_args, **_kwargs: status)

    assert doctor._check_media_runtime(tmp_path).remediation == f"{refusal}."

    jobs.append({"error": "ExtractionUnavailable: no engine"})
    status["counts"]["blocked"] = 2
    both = doctor._check_media_runtime(tmp_path).remediation
    assert both.startswith(f"{refusal}. Install the missing media engine")


# ---------------------------------------------------------------- voice lanes


class _Encoder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def from_hparams(self, **kwargs):
        self.calls.append(kwargs)
        return "MODEL"


@pytest.fixture
def voice(monkeypatch: pytest.MonkeyPatch) -> _Encoder:
    encoder = _Encoder()
    modules = {
        voice_embed._EMBEDDER_MODULE: types.SimpleNamespace(EncoderClassifier=encoder),
    }
    fake = types.SimpleNamespace(import_module=modules.__getitem__)
    monkeypatch.setattr(voice_embed, "importlib", fake)
    monkeypatch.setattr(voice_embed, "_voice_device", lambda: "cpu")
    return encoder


def test_the_voice_model_is_unavailable(folder: Path, voice: _Encoder) -> None:
    (folder / voice_embed.VOICE_EMBED_MODEL).mkdir(parents=True)
    with pytest.raises(voice_embed.EmbedderUnavailable, match="from another folder"):
        voice_embed.embed_clusters(Path("recording.wav"), {"A": [(0.0, 1.0)]})
    assert voice.calls == []


@pytest.mark.parametrize("installed, loads", [("1.0.3", False), ("1.1.0", True), ("2.0", True)])
def test_an_older_voice_library_is_refused(
    folder: Path, voice: _Encoder, monkeypatch: pytest.MonkeyPatch, installed: str, loads: bool
) -> None:
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: installed)
    if loads:
        assert voice_embed._load_voice_model() == "MODEL"
        return
    with pytest.raises(ImportError, match="older than 1.1"):
        voice_embed._load_voice_model()
    assert voice.calls == []


def test_a_voice_model_path_loads_as_the_operator_gave_it(
    folder: Path, voice: _Encoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folder / "model").mkdir()
    for name in (str(folder / "model"), "./model"):
        monkeypatch.setattr(voice_embed, "VOICE_EMBED_MODEL", name)
        voice_embed._load_voice_model()
    assert [call["source"] for call in voice.calls] == [str(folder / "model"), "./model"]


# ------------------------------------------------------------ diarizer sidecar


_FAKE_PYANNOTE = """
import json, os
class Pipeline:
    @classmethod
    def from_pretrained(cls, model, token=None):
        with open(os.environ["RECORD"], "a", encoding="utf-8") as out:
            out.write(json.dumps([model, os.getcwd()]) + "\\n")
"""


def _run_worker(tmp_path: Path, folder: Path, model: str | None) -> tuple[str, list]:
    package = tmp_path / "fakes"
    (package / "pyannote").mkdir(parents=True, exist_ok=True)
    (package / "pyannote" / "audio.py").write_text(_FAKE_PYANNOTE, encoding="utf-8")
    (package / "torch.py").write_text("float32 = None\n", encoding="utf-8")
    (package / "drive.py").write_text(
        "import runpy, sys\n"
        "worker = runpy.run_path(sys.argv[1])\n"
        "worker['main'].__globals__['_decode'] = lambda path: path\n"
        "raise SystemExit(worker['main'](['worker', 'a.wav', 'out.json']))\n",
        encoding="utf-8",
    )
    record = tmp_path / "record"
    env = {**os.environ, "RECORD": str(record), "PYTHONPATH": str(package)}
    env.pop("EVERMATTER_DIARIZE_MODEL", None)
    if model is not None:
        env["EVERMATTER_DIARIZE_MODEL"] = model
    done = subprocess.run(
        [sys.executable, str(package / "drive.py"), str(diarizer_sidecar.worker_script())],
        cwd=folder, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode != 0  # the recorder returns no pipeline
    lines = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
    return done.stderr, [json.loads(line) for line in lines]


def test_the_diarizer_worker_refuses_a_name_that_the_folder_holds(
    folder: Path, tmp_path: Path
) -> None:
    (folder / diarizer_sidecar.DEFAULT_MODEL).mkdir(parents=True)
    stderr, calls = _run_worker(tmp_path, folder, None)
    assert "start the process from another folder" in stderr
    assert calls == []


def test_the_diarizer_worker_loads_in_its_own_folder(folder: Path, tmp_path: Path) -> None:
    # A pipeline names further hub models, which the library looks up the same way.
    (folder / "model").mkdir()
    _stderr, calls = _run_worker(tmp_path, folder, None)
    _stderr, calls = _run_worker(tmp_path, folder, "./model")
    own = str(diarizer_sidecar.worker_script().parent)
    assert calls == [[diarizer_sidecar.DEFAULT_MODEL, own], [str(folder / "model"), own]]


def test_the_diarizer_prewarm_refuses_a_name_that_the_folder_holds(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[list[str]] = []
    monkeypatch.setattr(diarizer_sidecar.shutil, "which", lambda _name: "uv")
    monkeypatch.setattr(diarizer_sidecar, "venv_dir", lambda: folder / "venv")
    monkeypatch.setattr(diarizer_sidecar.subprocess, "run", lambda argv, **_k: runs.append(argv))
    monkeypatch.setenv("HF_TOKEN", "x")
    monkeypatch.delenv("EVERMATTER_DIARIZE_MODEL", raising=False)
    (folder / diarizer_sidecar.DEFAULT_MODEL).mkdir(parents=True)

    with pytest.raises(SystemExit, match="start the process from another folder"):
        diarizer_sidecar.build(prewarm=True)
    assert not [argv for argv in runs if diarizer_sidecar._PREWARM in argv]


def test_only_a_relative_cache_setting_becomes_absolute(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASE", str(tmp_path))
    for home, hub, expected in [
        (None, None, {}),
        (str(tmp_path / "hf"), str(tmp_path / "hub"), {}),
        ("$BASE/hf", "~/hub", {}),
        # The token file lies in HF_HOME, so that setting itself becomes absolute.
        ("hf", None, {"HF_HOME": str(folder / "hf")}),
        ("$BASE/hf", "hub", {"HF_HUB_CACHE": str(folder / "hub")}),
    ]:
        for name, value in (("HF_HOME", home), ("HF_HUB_CACHE", hub)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        monkeypatch.setenv("HUGGINGFACE_HUB_CACHE", "older")
        assert model_cache.absolute_cache() == expected


# --------------------------------------------------- programs come from elsewhere


def test_uv_comes_from_the_packages_own_checkout_only(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_UV", raising=False)
    monkeypatch.setattr(service_upgrade.shutil, "which", lambda _name: "/path/uv")
    for root in (folder, tmp_path / "checkout"):
        (root / ".uvbin").mkdir(parents=True)
        (root / ".uvbin" / "uv").write_text("", encoding="utf-8")
        (root / "pyproject.toml").write_text("", encoding="utf-8")

    installed = tmp_path / "lib" / "site-packages" / "evermatter" / "service_upgrade.py"
    for module in (service_upgrade, logging_config):
        monkeypatch.setattr(module, "__file__", str(installed))
    assert service_upgrade.resolve_uv() == "/path/uv"

    own = tmp_path / "checkout" / "src" / "evermatter" / "service_upgrade.py"
    for module in (service_upgrade, logging_config):
        monkeypatch.setattr(module, "__file__", str(own))
    assert service_upgrade.resolve_uv() == str(tmp_path / "checkout" / ".uvbin" / "uv")


@pytest.mark.skipif(os.name == "nt", reason="upgrade.sh is the POSIX launcher")
@pytest.mark.parametrize("exported, pinned, expected", [
    ({}, True, "{root}/.uvbin/uv"),
    ({"EVERMATTER_UV": "/own/uv"}, True, "/own/uv"),
    ({"EXOMEM_UV": "/own/uv"}, True, "/own/uv"),
    ({}, False, "none"),
])
def test_the_upgrade_script_names_the_pinned_uv_of_its_checkout(
    tmp_path: Path, exported: dict[str, str], pinned: bool, expected: str
) -> None:
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    text = (scripts / "upgrade.sh").read_text(encoding="utf-8")
    choice = text[text.index('UPGRADE_UV="$('):text.index('LABEL="$(')]
    if pinned:
        uv = tmp_path / ".uvbin" / "uv"
        uv.parent.mkdir()
        uv.touch(mode=0o755)
    env = {"PATH": os.environ["PATH"], "REPO_ROOT": str(tmp_path), **exported}
    program = (
        f'. "{scripts}/_service-common.sh"\n{choice}\n'
        'printf %s "${EVERMATTER_UV:-${EXOMEM_UV:-none}}"'
    )
    named = subprocess.run(
        ["bash", "-euc", program], env=env,
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    assert named.stdout == expected.format(root=tmp_path)


def test_windows_program_lookup_leaves_out_the_working_directory() -> None:
    from evermatter import program_lookup

    name = "NoDefaultCurrentDirectoryInExePath"
    windows: dict[str, str] = {}
    program_lookup.leave_out_working_directory(windows, "nt")
    assert windows[name] == "1"
    chosen = {name: "0"}
    program_lookup.leave_out_working_directory(chosen, "nt")
    assert chosen == {name: "0"}
    posix: dict[str, str] = {}
    program_lookup.leave_out_working_directory(posix, "posix")
    assert posix == {}


def test_every_entry_point_sets_the_lookup_rule() -> None:
    package = (SRC / "__init__.py").read_text(encoding="utf-8")
    assert "_program_lookup.leave_out_working_directory()" in package
    # These files start without the package: a client's hook, an older release, the sidecar's venv.
    # A hook that starts no program needs no rule.
    hooks = [
        path for path in (SRC / "_hooks").glob("*.py")
        if "import subprocess" in path.read_text(encoding="utf-8")
    ]
    assert hooks
    alone = [*hooks, SRC / "_legacy_worker_bootstrap.py",
             SRC / "_sidecars" / "diarizer" / "worker.py"]
    missing = [
        path.name for path in alone
        if '__name__ == "__main__"' in (text := path.read_text(encoding="utf-8"))
        and 'os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")' not in text
    ]
    assert missing == []


# ------------------------------------------------------------------- the guard

#: Calls that load a model by name or path in the libraries this package uses.
_CONSTRUCTORS = {
    "SentenceTransformer", "CrossEncoder", "WhisperModel", "from_hparams", "from_pretrained",
}
#: A load names one of these in its text, so a file without any of them needs no parse.
_LOAD_WORDS = (*_CONSTRUCTORS, "path_or_hf_repo", "load_model", "load_vad")
_HELPERS = {"require_hub_name", "resolved_name", "require_library_classes", "_require_hub_name"}


def _called(node: ast.Call) -> str:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _loads_a_model(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if any(keyword.arg == "path_or_hf_repo" for keyword in node.keywords):
        return True  # mlx-whisper loads inside `transcribe`
    if _called(node) in {"load_model", "load_vad"} and isinstance(node.func, ast.Attribute):
        return len(node.args) < 2  # onnx-asr looks up a name unless it gets the folder too
    return _called(node) in _CONSTRUCTORS


def _unguarded(source: str) -> list[int]:
    """Lines of model loads whose outermost function never asks a helper."""
    if not any(word in source for word in _LOAD_WORDS):
        return []
    tree = ast.parse(source)
    programs = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and re.search(rf"\b({'|'.join(_CONSTRUCTORS)})\(", node.value.value)
        for target in node.targets if isinstance(target, ast.Name)
    }
    found: list[int] = []
    scopes = [
        item for node in tree.body
        for item in (node.body if isinstance(node, ast.ClassDef) else [node])
    ]
    for scope in scopes:
        nodes = list(ast.walk(scope))
        if any(isinstance(node, ast.Call) and _called(node) in _HELPERS for node in nodes):
            continue
        found += [
            node.lineno for node in nodes
            if _loads_a_model(node)
            or isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in programs
        ]
    return found


def test_every_model_load_asks_the_helper() -> None:
    skipped = {
        str(path.relative_to(SRC)): lines
        for path in sorted(SRC.rglob("*.py"))
        if (lines := _unguarded(path.read_text(encoding="utf-8")))
    }
    assert skipped == {}, "call model_cache.require_hub_name before a library loads a model by name"


def test_the_guard_sees_a_load_that_skips_the_helper() -> None:
    assert _unguarded("def f():\n    return SentenceTransformer(NAME)\n") == [2]
    assert _unguarded("class Lane:\n    def f(self):\n        lib.WhisperModel(NAME)\n") == [3]
    assert _unguarded("P = 'Pipeline.from_pretrained(m)'\ndef f():\n    run(P)\n") == [3]
    assert _unguarded("def f():\n    require_hub_name(N)\n    return CrossEncoder(N)\n") == []
