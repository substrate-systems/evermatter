#!/usr/bin/env python
"""Evermatter diarization sidecar — standalone, runs in the isolated CUDA-torch sidecar venv.

Reads an audio/video path + an output-file path, decodes to 16 kHz mono, runs the pyannote
speaker-diarization pipeline (on GPU when available, else CPU), and writes
``{"turns":[{"start","end","label"}, ...]}`` as UTF-8 JSON to the output file. Any failure → a
message on stderr + a nonzero exit; the caller (``extract._run_diarization`` in the main cu132
venv) keeps that message as the reason and publishes the plain transcript. This file MUST NOT
import ``kb_mcp`` — it runs under a *different* interpreter/venv.

Why a separate venv: the main service runs a custom torch-2.12+cu132 (Blackwell) build that is
incompatible with the pyannote/torchaudio ecosystem. This sidecar pins a proven stack
(pyannote 4 package loading the 3.1 model, torch 2.9.1+cu130 → sm_120) where pyannote runs on the
GPU. ``KB_MCP_DIARIZE_DEVICE`` = ``cpu`` | ``cuda`` | ``auto`` (default auto → cuda if available).

The result channel is the OUT-FILE (plus the exit code), never stdout: pyannote/lightning/tqdm/
torchcodec print to stdout/stderr during load; ``main`` redirects stdout to stderr and writes JSON
to the out-file. torchcodec's libtorchcodec load failure on Windows is a harmless warning — we
pre-decode and hand pyannote a waveform dict, so its decoder is never used.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import warnings
from pathlib import Path

if os.name == "nt":  # program lookup leaves out the working directory
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

# Quiet HF/torchcodec/lightning chatter before the heavy imports. (The parent also sets these in
# the child env; setdefault keeps the worker robust when run directly.)
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("PYTHONWARNINGS", "ignore")
warnings.filterwarnings("ignore")


def _by_path(name: str):
    """A module of the package by its path: standard library only, and no package import."""
    path = Path(__file__).resolve().parents[2] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_exomem_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _decode(path: str):
    """Decode any audio/video to a ``(1, N)`` float32 16 kHz mono torch tensor, with the shared reader
    and the resampler settings of the main ASR (``onnx_asr_runtime``), so turns share its timebase."""
    import av
    import numpy as np
    import torch

    resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
    with _by_path("media_open").open_media(path) as container:
        pieces = [piece.to_ndarray()[0] for frame in container.decode(audio=0) for piece in resampler.resample(frame)]
        pieces += [piece.to_ndarray()[0] for piece in resampler.resample(None)]
    samples = np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)
    return torch.as_tensor(samples, dtype=torch.float32)[None]


def _device() -> str:
    """Resolve the run device. EVERMATTER_DIARIZE_DEVICE (or legacy KB_MCP_DIARIZE_DEVICE)
    = cpu | cuda | mps | auto (default auto → cuda if available, else cpu).

    `auto` never picks MPS: pyannote on this pinned sidecar stack is validated on
    CUDA/CPU, and diarization feeds cross-machine voiceprint attribution, so Apple
    Silicon Metal is an explicit opt-in (`=mps`) rather than an automatic choice.
    """
    import torch

    pref = (
        os.environ.get("EVERMATTER_DIARIZE_DEVICE")
        or os.environ.get("KB_MCP_DIARIZE_DEVICE")
        or "auto"
    ).lower()
    if pref == "cpu":
        return "cpu"
    if pref == "mps":
        backend = getattr(torch.backends, "mps", None)
        if backend is not None and backend.is_available():
            os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
            return "mps"
        return "cpu"
    if pref in ("cuda", "gpu", "auto"):
        return "cuda" if torch.cuda.is_available() else "cpu"
    return "cpu"


def _load_pipeline():
    """Load the pretrained pyannote diarization pipeline (model + HF token from env)."""
    model = (
        os.environ.get("EVERMATTER_DIARIZE_MODEL")
        or os.environ.get("KB_MCP_DIARIZE_MODEL")
        or "pyannote/speaker-diarization-3.1"
    )
    model_cache = _by_path("model_cache")
    model = model_cache.resolved_name(model)
    # The pipeline names further hub models, so it loads where no entry has such a name.
    # The hub client reads its cache settings at import, which therefore comes after this.
    os.environ.update(model_cache.absolute_cache())
    os.chdir(Path(__file__).resolve().parent)
    from pyannote.audio import Pipeline

    token = os.environ.get("HUGGINGFACE_TOKEN") or os.environ.get("HF_TOKEN")
    # pyannote 4.x uses `token`; 3.x used `use_auth_token`. Support both.
    try:
        pipeline = Pipeline.from_pretrained(model, token=token)
    except TypeError:
        pipeline = Pipeline.from_pretrained(model, use_auth_token=token)
    # Optional clustering-threshold override (pyannote's clustering threshold). Applied
    # only when set, so default pyannote behaviour is unchanged. Higher → fewer clusters (merge
    # similar voices); lower → more sensitive. Tune to curb over-splitting on conversational audio.
    thr = os.environ.get("EVERMATTER_DIARIZE_CLUSTERING_THRESHOLD") or os.environ.get(
        "KB_MCP_DIARIZE_CLUSTERING_THRESHOLD"
    )
    if thr and pipeline is not None:
        try:
            clustering = getattr(pipeline, "clustering", None)
            if clustering is not None and hasattr(clustering, "threshold"):
                clustering.threshold = float(thr)
                print(f"[worker] clustering.threshold={thr}", file=sys.stderr)
        except Exception:  # noqa: BLE001 — an optional knob must never break diarization
            pass
    return pipeline


def _annotation(output):
    """Normalize the pipeline result to an Annotation with ``.itertracks()``.

    pyannote 3.x returns an Annotation directly; pyannote 4.x wraps it in a DiarizeOutput exposing
    ``.exclusive_speaker_diarization`` (non-overlapping, preferred) / ``.speaker_diarization``.
    """
    if hasattr(output, "itertracks"):
        return output
    for attr in ("exclusive_speaker_diarization", "speaker_diarization"):
        ann = getattr(output, attr, None)
        if ann is not None and hasattr(ann, "itertracks"):
            return ann
    return output


def _diarize(audio_path: str) -> list[dict]:
    import torch

    waveform = _decode(audio_path)
    pipeline = _load_pipeline()
    if pipeline is None:
        # pyannote returns None (not raises) for an unloadable gated checkpoint — usually a missing
        # HF token or un-accepted conditions. Make that explicit for the caller's stderr log.
        raise RuntimeError(
            "pyannote pipeline failed to load — gated model needs a valid HUGGINGFACE_TOKEN "
            "and accepted conditions for speaker-diarization-3.1 + segmentation-3.0"
        )
    dev = _device()
    if dev in ("cuda", "mps"):
        pipeline.to(torch.device(dev))
    print(f"[worker] device={dev}", file=sys.stderr)
    annotation = _annotation(pipeline({"waveform": waveform, "sample_rate": 16000}))
    return [
        {"start": float(t.start), "end": float(t.end), "label": str(label)}
        for t, _track, label in annotation.itertracks(yield_label=True)
    ]


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: worker.py <audio_path> <out_json_path>", file=sys.stderr)
        return 2
    audio_path, out_path = os.path.abspath(argv[1]), os.path.abspath(argv[2])
    # Redirect stdout → stderr so any pyannote/lightning/tqdm/torchcodec print can't corrupt the
    # result; the contract is the out-file (+ exit code), never stdout.
    sys.stdout = sys.stderr
    t0 = time.time()
    turns = _diarize(audio_path)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"turns": turns}, fh)
    print(f"[worker] {len(turns)} turns in {time.time() - t0:.1f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — any failure → nonzero exit + stderr; caller soft-fails
        print(f"diarizer worker failed: {type(e).__name__}: {e}", file=sys.stderr)
        raise SystemExit(1) from e
