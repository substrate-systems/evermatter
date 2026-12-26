"""Soft-fail + happy-path contract for the diarization sidecar subprocess boundary.

These are hermetic: they mock the subprocess boundary (`extract.subprocess.run`) or launch the test
interpreter as the sidecar, so no real sidecar venv / pyannote / GPU is needed. The real end-to-end worker
run lives in `test_diarizer_worker_smoke.py` (gated on the sidecar venv being present).

The contract under test: `extract._run_diarization` raises `DiarizationUnavailable` with the reason
on EVERY failure mode (sidecar absent, spawn error, nonzero exit, timeout, unparseable output), so
`_transcribe` falls back to the plain transcript and a job that asked for labels can say why.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import asr_runtime, diarizer_sidecar, extract


def _fake_python(monkeypatch) -> None:
    """Make the sidecar locator return a real file so `_run_diarization` proceeds to spawn, and
    short-circuit the PyAV duration probe via the timeout override (keeps the test hermetic)."""
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setenv("EVERMATTER_DIARIZE_TIMEOUT", "30")


def test_sidecar_absent_fails_without_spawning(monkeypatch) -> None:
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)

    def _boom(*a, **k):
        raise AssertionError("subprocess.run must not be called when the sidecar is absent")

    monkeypatch.setattr(extract.subprocess, "run", _boom)
    with pytest.raises(extract.DiarizationUnavailable, match="not installed"):
        extract._run_diarization(Path("x.wav"))


def test_sidecar_absent_logs_warning(monkeypatch, caplog) -> None:
    # _run_diarization only runs when EVERMATTER_DIARIZE is on, so a missing venv is a
    # misconfiguration the operator must see — WARNING, not DEBUG (it hid for days).
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)
    with caplog.at_level(logging.WARNING, logger="evermatter.extract"), pytest.raises(extract.DiarizationUnavailable):
        extract._run_diarization(Path("x.wav"))
    assert any("sidecar venv is not provisioned" in r.getMessage() for r in caplog.records)


def test_nonzero_exit_fails_with_the_last_error_line(monkeypatch) -> None:
    _fake_python(monkeypatch)
    monkeypatch.setattr(
        extract.subprocess,
        "run",
        lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom\nmore"),
    )
    with pytest.raises(extract.DiarizationUnavailable, match="exited 1: more"):
        extract._run_diarization(Path("x.wav"))


def test_empty_outfile_fails(monkeypatch) -> None:
    # returncode 0 but the worker wrote nothing → the (mkstemp-created, empty) out-file is not
    # valid JSON → soft-fail.
    _fake_python(monkeypatch)
    monkeypatch.setattr(
        extract.subprocess,
        "run",
        lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    with pytest.raises(extract.DiarizationUnavailable):
        extract._run_diarization(Path("x.wav"))


def test_bad_json_fails(monkeypatch) -> None:
    _fake_python(monkeypatch)

    def _run(cmd, *a, **k):
        Path(cmd[3]).write_text("not json", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(extract.subprocess, "run", _run)
    with pytest.raises(extract.DiarizationUnavailable):
        extract._run_diarization(Path("x.wav"))


def test_timeout_fails(monkeypatch) -> None:
    _fake_python(monkeypatch)

    def _run(cmd, *a, **k):
        raise subprocess.TimeoutExpired(cmd, 30)

    monkeypatch.setattr(extract.subprocess, "run", _run)
    with pytest.raises(extract.DiarizationUnavailable):
        extract._run_diarization(Path("x.wav"))


def test_spawn_oserror_fails(monkeypatch) -> None:
    _fake_python(monkeypatch)

    def _run(cmd, *a, **k):
        raise OSError("exec format error")

    monkeypatch.setattr(extract.subprocess, "run", _run)
    with pytest.raises(extract.DiarizationUnavailable):
        extract._run_diarization(Path("x.wav"))


def test_happy_path_parses_turns(monkeypatch) -> None:
    _fake_python(monkeypatch)

    def _run(cmd, *a, **k):
        Path(cmd[3]).write_text(
            json.dumps(
                {
                    "turns": [
                        {"start": 0.0, "end": 1.5, "label": "SPEAKER_00"},
                        {"start": 1.5, "end": 2.0, "label": "SPEAKER_01"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(extract.subprocess, "run", _run)
    turns = extract._run_diarization(Path("x.wav"))
    assert turns == [(0.0, 1.5, "SPEAKER_00"), (1.5, 2.0, "SPEAKER_01")]


def test_outfile_cleaned_up_after_run(monkeypatch) -> None:
    _fake_python(monkeypatch)
    captured: dict[str, str] = {}

    def _run(cmd, *a, **k):
        captured["out"] = cmd[3]
        Path(cmd[3]).write_text(json.dumps({"turns": []}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(extract.subprocess, "run", _run)
    extract._run_diarization(Path("x.wav"))
    assert not Path(captured["out"]).exists()  # temp out-file removed in the finally block


def test_child_env_cpu_forces_cuda_off(monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE_DEVICE", "cpu")
    env = extract._diarizer_child_env()
    assert env["CUDA_VISIBLE_DEVICES"] == ""  # CPU forced
    assert env.get("HF_HUB_DISABLE_PROGRESS_BARS") == "1"
    assert any(k.upper() == "PATH" for k in env)  # merged with the parent env


_ENV_DUMP = """
import json, os, sys
with open(os.environ["DIARIZER_ENV_DUMP"], "w", encoding="utf-8") as fh:
    json.dump(dict(os.environ), fh)
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    json.dump({"turns": [{"start": 0.0, "end": 1.0, "label": "SPEAKER_00"}]}, fh)
"""


@pytest.mark.parametrize("device", ["cuda", "cpu"])
def test_sidecar_child_gets_none_of_this_environments_cuda_libraries(monkeypatch, tmp_path, device) -> None:
    """Defect: the media child put its own cuDNN first on LD_LIBRARY_PATH, the sidecar inherited it,
    and the sidecar's torch failed on a cuDNN version mismatch."""
    wheels = tmp_path / "parent-venv" / "site-packages" / "nvidia"
    for package in ("cublas", "cuda_runtime", "cudnn"):
        for leaf in ("lib", "bin"):
            (wheels / package / leaf).mkdir(parents=True)
    host = tmp_path / "host-cuda" / "lib"
    host.mkdir(parents=True)
    monkeypatch.setattr(asr_runtime, "_nvidia_roots", lambda: [wheels])
    # As the media child is launched on Linux, and as the speech engine extends PATH on Windows.
    media_child = asr_runtime.cuda_runtime_child_env({"LD_LIBRARY_PATH": str(host)}, platform_name="linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", media_child["LD_LIBRARY_PATH"])
    monkeypatch.setenv("PATH", os.pathsep.join([str(wheels / "cudnn" / "bin"), str(host), os.environ["PATH"]]))
    monkeypatch.setenv("EVERMATTER_DIARIZE_DEVICE", device)
    dump = tmp_path / "child-env.json"
    monkeypatch.setenv("DIARIZER_ENV_DUMP", str(dump))
    worker = tmp_path / "worker.py"
    worker.write_text(_ENV_DUMP, encoding="utf-8")
    monkeypatch.setattr(extract, "_diarizer_worker_script", lambda: worker)
    _fake_python(monkeypatch)
    assert str(wheels / "cudnn" / "lib") in os.environ["LD_LIBRARY_PATH"]

    assert extract._run_diarization(tmp_path / "x.wav") == [(0.0, 1.0, "SPEAKER_00")]

    child = json.loads(dump.read_text(encoding="utf-8"))
    for key in ("LD_LIBRARY_PATH", "PATH"):
        entries = child[key].split(os.pathsep)
        assert str(host) in entries
        assert not [entry for entry in entries if entry.startswith(str(wheels))]


def test_child_env_default_follows_mode_cpu_in_normal(monkeypatch) -> None:
    """With no explicit EVERMATTER_DIARIZE_DEVICE, the sidecar follows the compute mode:
    normal (default) → CPU, so it doesn't spin the GPU up mid-game."""
    from evermatter import accel

    monkeypatch.delenv("EVERMATTER_DIARIZE_DEVICE", raising=False)
    monkeypatch.setattr(accel, "gpu_usable", lambda *a, **k: True)
    env = extract._diarizer_child_env()
    assert env["CUDA_VISIBLE_DEVICES"] == ""  # CPU by default


def test_child_env_default_gpu_in_performance(monkeypatch) -> None:
    from evermatter import accel

    monkeypatch.delenv("EVERMATTER_DIARIZE_DEVICE", raising=False)
    monkeypatch.setenv("EVERMATTER_MODE", "performance")
    monkeypatch.setattr(accel, "gpu_usable", lambda *a, **k: True)
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/x/nvidia/cublas/bin"]))
    env = extract._diarizer_child_env()
    assert env.get("CUDA_VISIBLE_DEVICES", "x") != ""  # GPU stays visible in performance mode


def test_run_diarization_passes_device_env(monkeypatch) -> None:
    _fake_python(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DIARIZE_DEVICE", "cpu")
    captured: dict[str, dict] = {}

    def _run(cmd, *a, **k):
        captured["env"] = k.get("env") or {}
        Path(cmd[3]).write_text(json.dumps({"turns": []}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(extract.subprocess, "run", _run)
    extract._run_diarization(Path("x.wav"))
    assert captured["env"]["CUDA_VISIBLE_DEVICES"] == ""  # device knob flows into the subprocess


def test_sidecar_python_override_missing_returns_none(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE_SIDECAR_PYTHON", str(tmp_path / "nope.exe"))
    assert extract._diarizer_sidecar_python() is None


def test_timeout_override_and_floor(monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE_TIMEOUT", "123")
    assert extract._diarizer_timeout(Path("x.wav")) == 123.0
    monkeypatch.delenv("EVERMATTER_DIARIZE_TIMEOUT", raising=False)
    # Unprobeable path → the generous floor.
    assert extract._diarizer_timeout(Path("does-not-exist.wav")) >= 900.0


def test_built_sidecar_is_the_one_the_service_finds(monkeypatch, tmp_path) -> None:
    """Defect: the venv was built where the installed service never looked (sidecar_venv=False)."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("EVERMATTER_DIARIZE_SIDECAR_PYTHON", raising=False)
    monkeypatch.setattr(diarizer_sidecar.shutil, "which", lambda name: "/usr/bin/uv")

    ran, folders = [], []

    def _run(cmd, env=None, check=False, cwd=None):
        ran.append(cmd)
        folders.append(cwd)
        if cmd[0] == "/usr/bin/uv":  # uv sync creates the interpreter in UV_PROJECT_ENVIRONMENT
            interpreter = Path(env["UV_PROJECT_ENVIRONMENT"]) / diarizer_sidecar._PYTHON
            interpreter.parent.mkdir(parents=True)
            interpreter.write_text("")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(diarizer_sidecar.subprocess, "run", _run)
    assert extract._diarizer_sidecar_python() is None
    monkeypatch.setenv("HF_TOKEN", "synthetic")
    built = diarizer_sidecar.build(prewarm=True)
    assert extract._diarizer_sidecar_python() == built
    assert [cmd[:2] for cmd in ran[1:]] == [[str(built), "-P"]] * 2
    assert folders[-1] == diarizer_sidecar.PROJECT
    assert extract._diarizer_worker_script().is_file()
