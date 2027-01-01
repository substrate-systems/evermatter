from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run_import_probe(code: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env["EVERMATTER_DISABLE_EMBEDDINGS"] = "1"
    env["EVERMATTER_DISABLE_MEDIA_EXTRACTION"] = "1"
    env["EVERMATTER_DISABLE_RELEVANCE_CHECK"] = "1"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_commands_import_does_not_load_media_numpy_stack() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter import commands
assert "numpy" not in sys.modules
assert "evermatter.preserve" not in sys.modules
assert "evermatter.extract" not in sys.modules
assert "evermatter.video_frames" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_commands_import_does_not_load_store_libraries() -> None:
    # Every CLI call imports commands without opening a collection store;
    # SQLAlchemy and Alembic cost each such cold start about 120 ms.
    result = _run_import_probe(
        """
import sys
from evermatter import commands
assert "sqlalchemy" not in sys.modules
assert "alembic" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_server_import_does_not_load_media_numpy_stack() -> None:
    result = _run_import_probe(
        """
import sys
import evermatter.server
assert "numpy" not in sys.modules
assert "evermatter.preserve" not in sys.modules
assert "evermatter.extract" not in sys.modules
assert "evermatter.video_frames" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_cli_entry_import_does_not_load_numpy() -> None:
    # The CLI entry is the other process root a module-level numpy edge could
    # ship through; pin it alongside commands and server so the next eager
    # import is caught before CI.
    result = _run_import_probe(
        """
import importlib
import sys
importlib.import_module("evermatter.__main__")
assert "numpy" not in sys.modules
assert "evermatter.embeddings" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_extract_import_and_media_type_check_do_not_load_numpy() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter import extract
assert extract.media_type_for("demo.pdf") == "pdf"
assert "numpy" not in sys.modules
assert "evermatter.semantic_segments" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_a_caller_that_owns_no_upload_does_not_load_the_sign_in_stack() -> None:
    # A command-line owner has no login to read, and asks for its held uploads' owner all the same.
    result = _run_import_probe(
        """
import sys
from evermatter import held_uploads
from evermatter.governance import principal
assert held_uploads.login_binding(principal.owner_principal(surface="cli")) is None
assert "evermatter.auth_sessions" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_governance_tool_import_does_not_load_membership_only_modules() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter.governance import tool
assert "evermatter.claims" not in sys.modules
assert "evermatter.voice_profiles" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


_TORCH_TRIPWIRE = """
from pathlib import Path
Path({marker!r}).write_text(__name__)
raise ImportError("tripwire: " + __name__)
"""


def _run_with_torch_tripwire(tmp_path: Path, code: str, **env_overrides: str) -> Path:
    """Run `code` where importing torch or its model stack leaves a marker file.

    The marker survives every `except ImportError` on the way, so a probe that catches the failed
    import and degrades still shows here that it tried.
    """
    marker = tmp_path / "torch-imported"
    shadow = tmp_path / "shadow"
    for name in ("torch", "transformers", "sentence_transformers"):
        (shadow / name).mkdir(parents=True)
        (shadow / name / "__init__.py").write_text(_TORCH_TRIPWIRE.format(marker=str(marker)))
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "CUDA_VISIBLE_DEVICES",
            "EVERMATTER_DEVICE",
            "EVERMATTER_MODE",
            "EVERMATTER_EMBED_DEVICE",
            "EVERMATTER_DISABLE_EMBEDDINGS",
            "EVERMATTER_DISABLE_RANKING",
            "EVERMATTER_PRELOAD_RERANKER",
        }
    }
    env["EVERMATTER_STATE_ROOT"] = str(tmp_path / "state")
    env["PROBE_VAULT"] = str(tmp_path / "vault")
    env.update(env_overrides)
    env["PYTHONPATH"] = os.pathsep.join([str(shadow), str(ROOT / "src")])
    env["EVERMATTER_CONFIG_PATH"] = str(tmp_path / "absent-config.json")
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return marker


_DEVICE_PROBES = """
import os, time
from pathlib import Path
from evermatter import accel, embedding_backend, find, model_reaper, readiness, warmup
from evermatter.governance.principal import library_scope

vault = Path(os.environ["PROBE_VAULT"])
(vault / "Knowledge Base").mkdir(parents=True)
# Exercise backend selection without downloading weights or requiring an ONNX runtime in lean CI.
embedding_backend.ensure_served_artifact = lambda name: None
embedding_backend.require_tokenizer = lambda name: None
embedding_backend._OnnxEncoder = lambda *args: object()
with library_scope():
    steps = warmup.warm_all(vault)
    assert "model_bge" in steps, steps
    if not os.environ.get("EVERMATTER_PRELOAD_RERANKER"):
        assert "model_reranker" not in steps and readiness.is_ready("reranker"), steps
    find.find(vault, query="sample")
    model_reaper._reap_once(model_reaper.default_slots(), time.monotonic(), 0)
assert accel.select_device(override_env="EVERMATTER_EMBED_DEVICE") == "cpu"
assert find.auto_rerank_allowed_by_policy() is False
accel.empty_cache()
assert accel.gpu_mem() is None
"""


@pytest.mark.skipif(
    sys.platform == "darwin", reason="macOS reaches its GPU through torch's MPS check"
)
@pytest.mark.parametrize(
    "setting",
    [{"EVERMATTER_DEVICE": "gpu"}, {"EVERMATTER_MODE": "performance"}],
    ids=["gpu-device-setting", "performance-mode"],
)
def test_device_probes_import_no_torch_when_no_cuda_device_is_visible(tmp_path, setting) -> None:
    marker = _run_with_torch_tripwire(
        tmp_path, _DEVICE_PROBES, CUDA_VISIBLE_DEVICES="", EVERMATTER_PRELOAD_MODELS="1", **setting
    )

    assert not marker.exists(), marker.read_text()


@pytest.mark.skipif(
    sys.platform == "darwin", reason="macOS reaches its GPU through torch's MPS check"
)
def test_the_torch_tripwire_fires_when_a_cuda_device_may_be_visible(tmp_path) -> None:
    marker = _run_with_torch_tripwire(
        tmp_path,
        'from evermatter import accel\nassert accel.select_device() == "cpu"\n',
        EVERMATTER_DEVICE="gpu",
    )

    assert marker.exists()


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS uses its own device policy")
def test_reranker_preload_opt_in_reaches_the_model_import(tmp_path):
    marker = _run_with_torch_tripwire(
        tmp_path, _DEVICE_PROBES, CUDA_VISIBLE_DEVICES="", EVERMATTER_PRELOAD_MODELS="1",
        EVERMATTER_PRELOAD_RERANKER="1",
    )
    assert marker.read_text() == "sentence_transformers"
