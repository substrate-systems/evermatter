"""Voice embedding — speechbrain ECAPA voiceprints (deterministic transduction, not a brain).

A frozen ECAPA-TDNN model (`speechbrain/spkrec-ecapa-voxceleb`) turns an audio span into a
192-dim speaker-embedding vector — the same category of measurement as bge/CLIP/Whisper: a
fixed audio→vector function, no reasoning, no generation. `extract._diarize` uses it to embed
each anonymous diarization cluster so `speaker_attribution` can match it against enrolled
profiles by cosine. Pure-substrate "measure," not "judge."

Soft-import seam (mirrors `extract._load_diarization_pipeline`): a box without the
`[diarization]` extra's `speechbrain` raises ImportError inside the lazy loader. `embed_clusters`
turns every failure that leaves nothing compared (missing dep, unloadable model, GPU/cuDNN
error, every span failing inference, undecodable audio) into `EmbedderUnavailable` with the
reason, so the caller records attribution as unavailable rather than anonymous; `embed_spans`
keeps the never-raises contract for enrolment and returns None instead.

Device follows the CLIP precedent (`embeddings._clip_device`): ECAPA runs on torch, whose
cuDNN can be shadowed by faster-whisper's PATH-prepended CUDA-12 cuDNN when ASR is active —
the bug that broke CLIP's ViT. So `_voice_device()` returns CPU whenever ASR/media extraction
is enabled in this process, with a `EVERMATTER_VOICE_DEVICE` override. TF32 is disabled before
inference so a voiceprint computed here matches one computed elsewhere (embedding parity).
"""
from __future__ import annotations

import functools
import importlib
import importlib.util
import logging
import os
import re
import subprocess
import sys
import threading

import numpy as np

from . import accel, model_cache

log = logging.getLogger(__name__)

# Frozen ECAPA speaker-embedding checkpoint; override for a pinned/local copy.
VOICE_EMBED_MODEL = os.environ.get(
    "EVERMATTER_VOICE_EMBED_MODEL", "speechbrain/spkrec-ecapa-voxceleb"
)
# ECAPA produces 192-dim speaker embeddings.
VOICE_EMBED_DIM = 192
# ECAPA was trained on 16 kHz mono audio; spans are resampled to this before inference.
_TARGET_SR = 16000

_VOICE_MODEL = None  # speechbrain EncoderClassifier singleton
_VOICE_LOCK = threading.Lock()

#: The module that holds the ECAPA loader. Importing it imports torch and torchaudio, so it is
#: what fails when torchaudio was built for another CUDA version than torch.
_EMBEDDER_MODULE = "speechbrain.inference.speaker"
#: Importing torch and speechbrain cold takes seconds; past this the probe counts as failed.
_IMPORT_PROBE_TIMEOUT_SECONDS = 120.0


class EmbedderUnavailable(RuntimeError):
    """The voice embedder could not load, read the audio or embed any span; the message says why."""


def _voice_device() -> str:
    """Device for ECAPA. Honors EVERMATTER_VOICE_DEVICE; otherwise CUDA when available
    (never under active ASR — the cuDNN-shadow clash), else CPU.

    Same CUDA rationale as `embeddings._clip_device()`: faster-whisper's CUDA-12 cuDNN
    wheels get PATH-prepended (extract._ensure_cuda_dll_path) so ctranslate2 can load,
    which then shadows torch-cu132's bundled cuDNN 13 and makes torch conv/inference die
    with CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH. So `avoid_cuda_when_asr` keeps ECAPA
    off CUDA while ASR is active.

    Unlike CLIP, ECAPA does **not** auto-select MPS (`auto_mps=False`): a voiceprint is
    matched by cosine against profiles that may have been computed on another machine,
    and MPS float32 kernels differ numerically from CPU — so the parity-safe default is
    CPU, mirroring `_disable_tf32`. Set `EVERMATTER_VOICE_DEVICE=mps` to opt into the Apple
    GPU on a single-machine setup where parity across hosts doesn't matter.
    """
    return accel.select_device(
        override_env="EVERMATTER_VOICE_DEVICE", avoid_cuda_when_asr=True, auto_mps=False
    )


def _disable_tf32() -> None:
    """Disable TF32 matmul before inference so voiceprints are bit-stable across machines.

    TF32 trades mantissa bits for speed on Ampere+ GPUs; with it on, the same audio + model can
    yield slightly different embeddings on different hardware, drifting the cosine scores that
    attribution thresholds depend on. Embedding parity matters more than the marginal speed.
    """
    import torch

    torch.backends.cuda.matmul.allow_tf32 = False
    torch.set_float32_matmul_precision("highest")


def installed() -> bool:
    """True when the `[diarization]` extra's `speechbrain` can be found (importability is not
    proven: a broken install still reports True; `import_failure` proves it). Never raises; a
    probe error reads as False."""
    try:
        return importlib.util.find_spec("speechbrain") is not None
    except Exception:  # noqa: BLE001 — a diagnostics probe must never break the caller
        return False


@functools.cache
def import_failure() -> str | None:
    """Why the voice embedder does not import in this environment, or None when it imports.

    The import runs in a throwaway interpreter, the same one as this process: it imports torch and
    torchaudio, whose memory this process would keep, and a native library that fails to load can
    end the process instead of raising. No model weights load. One verdict per process, since the
    installed packages do not change under a running service. Never raises.
    """
    if not installed():
        return "speechbrain is not installed: install the 'diarization' extra"
    try:
        _require_embedder_release()
    except Exception as exc:  # noqa: BLE001 - each load stops here too, and a readiness probe never raises
        return str(exc)[:300]
    try:
        probe = subprocess.run(  # noqa: S603 - fixed interpreter and fixed program
            [sys.executable, "-P", "-c", f"import {_EMBEDDER_MODULE}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_IMPORT_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"importing {_EMBEDDER_MODULE} took longer than {_IMPORT_PROBE_TIMEOUT_SECONDS:g} s"
    except (OSError, ValueError) as exc:
        return f"could not start the import check: {exc}"
    if probe.returncode == 0:
        return None
    lines = (probe.stderr or "").strip().splitlines()
    return lines[-1][:300] if lines else f"importing {_EMBEDDER_MODULE} exited {probe.returncode}"


def _require_embedder_release() -> None:
    """Refuse a speechbrain that a package upgrade without the extra left below the extra's floor.

    An older release keeps model files in a folder below the working directory.
    """
    from importlib import metadata

    try:
        installed = metadata.version("speechbrain")
    except metadata.PackageNotFoundError:
        return  # the import that follows says what is missing
    if tuple(int(part) for part in re.findall(r"\d+", installed)[:2]) < (1, 1):
        raise ImportError(
            f"speechbrain {installed} is older than 1.1: install the 'diarization' extra again"
        )


def _load_voice_model():
    """Lazy-import + load the pretrained ECAPA speaker-embedding model.

    Soft-import seam (patched in tests): a box without the `[diarization]` extra's `speechbrain`
    raises ImportError here, which `embed_clusters` reports as `EmbedderUnavailable`. The checkpoint is gated like
    pyannote's, so `HUGGINGFACE_TOKEN`/`HF_TOKEN` is honored if set.
    """
    model_cache.require_hub_name(VOICE_EMBED_MODEL)
    _require_embedder_release()
    encoder = importlib.import_module(_EMBEDDER_MODULE).EncoderClassifier  # soft dep — only when used

    device = _voice_device()
    log.info("loading voice-embedding model %s on %s", VOICE_EMBED_MODEL, device)
    return encoder.from_hparams(
        source=model_cache.require_hub_name(VOICE_EMBED_MODEL), run_opts={"device": device}
    )


def _get_voice_model():
    """Lazy singleton for the ECAPA model (one load per process)."""
    global _VOICE_MODEL
    if _VOICE_MODEL is not None:
        return _VOICE_MODEL
    with _VOICE_LOCK:
        if _VOICE_MODEL is None:
            _VOICE_MODEL = _load_voice_model()
    return _VOICE_MODEL


def _load_audio(audio_path):
    """Load `audio_path` as a mono 16 kHz float waveform `(1, N)` torch tensor + sample rate.

    Decodes via the shared PyAV decoder (handles wav/mp3/m4a/video; already a
    media dep, present whenever ASR/diarization runs) — NOT torchaudio, whose 2.x decode routes
    through `torchcodec`, whose native lib fails to load against torch-cu132 (the diarization
    blocker diagnosed 2026-06-28). `decode_audio` returns a mono float32 array already resampled
    to the target rate. absent/undecodable → `embed_clusters` reports it as `EmbedderUnavailable`.
    """
    import torch

    from .onnx_asr_runtime import decode_audio  # soft dep: PyAV, no torchcodec

    samples = decode_audio(audio_path, _TARGET_SR)
    waveform = torch.from_numpy(np.ascontiguousarray(samples, dtype=np.float32)).unsqueeze(0)
    return waveform, _TARGET_SR


def embed_clusters(audio_path, spans_by_label: dict) -> dict:
    """One mean 192-dim voiceprint per label from its `(start, end)` second-spans of `audio_path`.

    A label whose spans are all too short to embed maps to None: the embedder ran, and that voice has
    nothing to compare. Raises `EmbedderUnavailable` as `embed_turns` does.
    """
    return {label: cluster_mean(vectors) for label, vectors in embed_turns(audio_path, spans_by_label).items()}


def cluster_mean(vectors) -> np.ndarray | None:
    """A cluster's voiceprint: the mean of its embedded spans, None when none embedded."""
    found = [vector for vector in vectors if vector is not None]
    return np.mean(np.stack(found), axis=0).astype(np.float32) if found else None


def embed_turns(audio_path, spans_by_label: dict) -> dict:
    """Each span's 192-dim voiceprint, per label and in the given order; None for a span too short to embed.

    Loads the model and decodes the audio once for every label and span of a recording, so matching single
    turns costs no second decode. Raises `EmbedderUnavailable` when a voice could not be compared: the model
    does not load (missing `speechbrain`, a torchaudio built for another CUDA version, a gated checkpoint),
    the audio does not decode, or every span of a voice that was long enough to embed failed inference.
    """
    try:
        model = _get_voice_model()
    except Exception as exc:  # noqa: BLE001 — missing dep / unloadable model
        raise EmbedderUnavailable(f"the voice-embedding model did not load: {_reason(exc)}") from exc
    try:
        waveform, sr = _load_audio(audio_path)
    except Exception as exc:  # noqa: BLE001 — undecodable audio
        raise EmbedderUnavailable(f"the audio did not decode for voice embedding: {_reason(exc)}") from exc
    _disable_tf32()
    total = waveform.shape[-1]
    # ECAPA's TDNN convolutions need a minimum input length; sub-~0.4s spans (common when a
    # diarizer over-splits on backchannels/crosstalk) either error in F.pad or carry no usable
    # voiceprint. Skip them — a real speaker has longer spans to embed; a speaker with only
    # tiny spans stays anonymous, which is the right degradation.
    min_samples = int(0.4 * sr)
    out: dict = {}
    for label, spans in spans_by_label.items():
        vectors: list[np.ndarray | None] = []
        failure: Exception | None = None
        for start, end in spans:
            a = max(0, int(float(start) * sr))
            b = min(total, int(float(end) * sr))
            if b - a < min_samples:
                vectors.append(None)
                continue
            try:
                emb = model.encode_batch(waveform[:, a:b])
            except Exception as exc:  # noqa: BLE001 — one bad span must not kill the whole cluster
                failure = exc
                vectors.append(None)
                continue
            arr = emb.detach().cpu().numpy() if hasattr(emb, "detach") else np.asarray(emb)
            vectors.append(np.asarray(arr, dtype=np.float32).reshape(-1))
        if failure is not None and all(vector is None for vector in vectors):
            raise EmbedderUnavailable(f"voice-embedding inference failed: {_reason(failure)}") from failure
        out[label] = vectors
    return out


def _reason(exc: BaseException) -> str:
    """The exception's type and first line, bounded: what a log line or a page can carry."""
    first = (str(exc).strip().splitlines() or [""])[0]
    return f"{type(exc).__name__}: {first}"[:300] if first else type(exc).__name__


def embed_spans(audio_path, spans) -> np.ndarray | None:
    """Embed the given `(start, end)` second-spans of `audio_path` → a mean 192-dim voiceprint.

    The one-voice form of `embed_clusters`, for enrolment. Returns None on ANY failure — missing
    `speechbrain`/torchaudio, an unloadable or gated model, a GPU/cuDNN error, an inference
    exception, undecodable audio, or no usable spans — and logs why. Never raises.
    """
    if not spans:
        return None
    try:
        return embed_clusters(audio_path, {None: spans})[None]
    except EmbedderUnavailable as exc:
        log.warning("voice embedding unavailable for %s: %s", audio_path, exc, exc_info=True)
        return None
    except Exception:  # noqa: BLE001 — never raises
        log.warning("voice embedding failed for %s", audio_path, exc_info=True)
        return None
