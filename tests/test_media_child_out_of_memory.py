"""A speech stage that runs out of GPU memory, through real media child processes.

The children are the real `python -m evermatter.media_worker_child`. Only what sits below them is planted, on
their own import path and PATH: CTranslate2, nvidia-smi, and a faster-whisper whose batched decode fails with
the error that CTranslate2 raises for a failed CUDA allocation. The recording is a real WAV file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest
import yaml

from evermatter import asr_runtime, extract, media_jobs, media_models, media_worker, preserve

pytest.importorskip("av")  # the child decodes the recording through PyAV, which only the media extras install

_CTRANSLATE2 = """
def get_cuda_device_count():
    return 1


def get_supported_compute_types(device, device_index=0):
    return {"float16"} if device == "cuda" else {"int8"}
"""

_FASTER_WHISPER = """
import json
import os
from types import SimpleNamespace


def _note(event):
    with open(os.environ["PLANTED_ENGINE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(event) + "\\n")


class WhisperModel:
    supported_languages = ("en",)

    def __init__(self, name, *, device, **options):
        _note({"load": device})
        self.model = SimpleNamespace(device=device)

    def transcribe(self, audio, **options):
        _note({"sequential": self.model.device, "samples": len(audio)})
        seconds = len(audio) / 16000
        info = SimpleNamespace(language="en", duration=seconds, duration_after_vad=seconds)
        return iter([SimpleNamespace(text=" spoken words", start=0.0, end=seconds)]), info


class BatchedInferencePipeline:
    def __init__(self, model):
        self.model = model

    def transcribe(self, audio, **options):
        _note({"batched": options["batch_size"]})
        raise RuntimeError("CUDA failed with error out of memory")
"""

_VAD = """
class VadOptions:
    speech_pad_ms = 400
"""

_NVIDIA_SMI = """#!/bin/sh
echo "8.9, 6000, 8192"
"""


def _plant(root: Path) -> dict[str, str]:
    """Write the planted engine under `root` and return the child's environment."""
    for name, text in {
        "faster_whisper/__init__.py": _FASTER_WHISPER, "faster_whisper/vad.py": _VAD, "ctranslate2/__init__.py": _CTRANSLATE2,
    }.items():
        (root / "packages" / name).parent.mkdir(parents=True, exist_ok=True)
        (root / "packages" / name).write_text(text, encoding="utf-8")
    smi = root / "bin" / "nvidia-smi"
    smi.parent.mkdir(parents=True)
    smi.write_text(_NVIDIA_SMI, encoding="utf-8")
    smi.chmod(0o755)
    env = {
        key: value for key, value in os.environ.items()
        if key not in {"EVERMATTER_DISABLE_MEDIA_EXTRACTION", "KB_MCP_DISABLE_MEDIA_EXTRACTION", "EVERMATTER_DIARIZE",
                       asr_runtime.ASR_DEVICE_ENV, extract.ASR_LANGUAGE_ENV}
    }
    env.update(
        PYTHONPATH=os.pathsep.join(filter(None, [str(root / "packages"), os.environ.get("PYTHONPATH")])),
        PATH=os.pathsep.join([str(smi.parent), os.environ.get("PATH", "")]),
        PLANTED_ENGINE_LOG=str(root / "engine.jsonl"),
        EVERMATTER_ASR_BACKEND="faster-whisper",
        EVERMATTER_WRITER_LEASE_STATE_DIR=str(root / "writer-state"),
    )
    return env


def _child(vault: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "evermatter.media_worker_child", "--vault", str(vault),
         "--parent-pid", str(os.getpid()), "--idle-seconds", "0.1"],
        env=env, capture_output=True, encoding="utf-8", timeout=120, check=False,
    )


def test_a_child_that_runs_out_of_gpu_memory_pins_its_job_and_the_next_child_decodes_it_unbatched(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches an exit that a real child does not report or pin, so the job fails, spends an attempt, or meets the batch again."""
    env = _plant(tmp_path)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", env["EVERMATTER_WRITER_LEASE_STATE_DIR"])
    recording = tmp_path / "speech.wav"
    with wave.open(str(recording), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\0\0" * 16000)
    stub = preserve.preserve_bytes(vault, scope="Rental", category="audio", filename="speech.wav", data=recording.read_bytes())
    store = media_jobs.MediaJobStore(vault)
    job_id = store.enqueue(
        media_jobs.MediaJob(binary_path=vault / stub.path, sidecar_path=vault / stub.sidecar_path, media_type="audio")
    )

    first = _child(vault, env)
    assert first.returncode == media_worker._OUT_OF_MEMORY_EXIT_CODE, first.stderr
    pinned = store.get(job_id)
    assert (pinned.state, pinned.attempts, pinned.gpu_oom_exits, pinned.gpu_oom_free_mib) == (media_jobs.PENDING, 0, 1, 6000)
    second = _child(vault, env)
    assert second.returncode == 0, second.stderr
    media_worker.MediaWorker(vault, execution_mode="process")._drain_parent_results()

    batch = media_models.model_spec("speech")["faster_whisper"]["batched"]["batch_size"]
    events = [json.loads(line) for line in (tmp_path / "engine.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events == [{"load": "cuda"}, {"batched": batch}, {"load": "cuda"}, {"sequential": "cuda", "samples": 16000}]
    assert media_jobs.status(vault)["jobs"] == []  # a completed job leaves the queue
    page = (vault / stub.sidecar_path).read_text(encoding="utf-8")
    facts = yaml.safe_load(page.removeprefix("---\n").split("\n---\n", 1)[0])
    assert (facts["asr_decoding"], facts["asr_decoding_reason"]) == ("sequential", "out-of-memory")
    assert "spoken words" in page
