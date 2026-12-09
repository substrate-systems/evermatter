"""Server-side media extraction — deterministic modality→text (transduction, not a brain).

ASR (audio/video via faster-whisper), OCR (images via Tesseract), and embedded-text
(PDF via PDFium, with a rasterize+OCR fallback for scanned pages). This is "measure,"
not "reason" — the same category as the bge-base embedder already running on the GPU;
Claude still does all the thinking. The extracted text feeds the Evidence sidecar so an
otherwise-opaque binary becomes findable by its content.

Each engine is **soft-imported** and lazily loaded: a lean box without the `[media]`
extra (or with `EVERMATTER_DISABLE_MEDIA_EXTRACTION` set) simply raises `ExtractionUnavailable`,
and the caller skips server extraction — the model-driven `/upload` `text` path still works.

Engines are swappable behind `extract_text(path, media_type=...) -> ExtractResult`. ASR
specifically runs behind a `TranscriptionBackend` seam (see `get_transcriber`): faster-
whisper (CTranslate2, CUDA/CPU) or mlx-whisper (Apple Silicon Metal GPU), selected by
platform, without touching callers.

Optional speaker diarization (`EVERMATTER_DIARIZE`) labels transcript turns with
a pretrained clustering model. It defaults to off and falls back to plain
transcription when the model is unavailable.
"""

from __future__ import annotations

import bisect
import codecs
import functools
import html
import io
import itertools
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import (
    asr_runtime,
    capture_metadata,
    diarizer_sidecar,
    runtime_resources,
    speech_tracks,
)
from .asr_facts import (
    DECODING_BATCHED,
    DECODING_SEQUENTIAL,
    ENGINE_FASTER_WHISPER,
    ENGINE_MLX,
    LANGUAGE_CONFIGURED,
    LANGUAGE_DETECTED,
    LANGUAGE_MODE_MULTILINGUAL,
    LANGUAGE_MODE_SINGLE,
    LANGUAGE_REQUESTED,
    AsrFacts,
    check_settings,
    derive_language_facts,
    switch_choice,
    vad_groups,
)
from .capture_metadata import CaptureFacts
from .media_types import (
    DOC_READERS as _DOC_READERS,
)
from .media_types import (
    PDF_READERS,
    damaged_pdf_page_texts,
    has_text_layer,
    pdf_page_text,
)
from .media_types import (
    media_type_for as _registry_media_type_for,
)
from .ocr_facts import OcrFacts
from .speech_tracks import Track

if TYPE_CHECKING:
    from .ocr_models import OcrReading

log = logging.getLogger(__name__)

_SEMANTIC_SEGMENTS_FALSY = {"", "0", "false", "no", "off"}
_TIMED_LINE_RE = re.compile(
    r"^\[(?:(\d+):)?(\d{1,2}):(\d{2})\](?:\s\[([^\]\n]+)\]:)?\s?(.*)$"
)


def _semantic_segments_enabled() -> bool:
    return (
        os.environ.get("EVERMATTER_SEMANTIC_SEGMENTS", "").strip().lower()
        not in _SEMANTIC_SEGMENTS_FALSY
    )


def _semantic_segments_module():
    from . import semantic_segments

    return semantic_segments

# Documents → MarkItDown (Microsoft, MIT) renders office/html/EPUB to markdown, fully
# local. PDF deliberately stays on PDFium (markitdown's PDF path is its weakest).
# MarkItDown reads no OpenDocument or RTF, so those use odfdo and striprtf; the
# registry (`media_types.DOC_READERS`) names the library for each kind. The rest are
# tiny native parsers — no dependency. Only formats the vault actually holds.

WHISPER_MODEL = os.environ.get("EVERMATTER_WHISPER_MODEL", "large-v3")


#: What `## Extracted text` holds when an extraction found no text at all.
NO_TEXT_DETECTED = "(no text detected)"


@dataclass
class ExtractResult:
    text: str
    media_type: str           # audio|video|image|pdf|docx|xlsx|pptx|html|text|subtitles|email|calendar
    engine: str               # provenance, e.g. "faster-whisper:large-v3", "tesseract", "pdfium"
    warnings: list[str] = field(default_factory=list)
    # Optional speaker-diarized turns from ASR (EVERMATTER_DIARIZE). Each entry is
    # `{"speaker": "Speaker A", "start": float, "end": float, "text": str}`. Default
    # None so every existing call site and engine is unchanged; only set when
    # diarization is enabled AND succeeds (else the plain transcript flows through).
    speakers: list[dict] | None = None
    # Governed attribution state. Automatic media processing persists this alongside
    # the transcript; profile matching is deliberately distinct from human review.
    speaker_verification: str | None = None
    # What the speech engine decided (language, speech seconds, policy). None for every
    # other media type and for an engine that reports nothing.
    asr: AsrFacts | None = None
    # What image OCR measured and kept out of `text`: the mean word confidence and the words
    # under the floor. None for every other media type, and for PDF pages, which keep whole text.
    ocr: OcrFacts | None = None
    # What an image or video states about its own capture. None for every other media type and
    # for a file that states nothing; the sidecar then records no capture fields.
    capture: CaptureFacts | None = None

    @property
    def sidecar_text(self) -> str:
        """What the sidecar's `## Extracted text` holds for this result.

        An empty extraction takes a placeholder, so that it is not read as unfinished. When OCR read
        words and every one fell under the floor, the section that holds them is the record, and the
        text stays empty.
        """
        text = self.text.strip()
        if text or (self.ocr is not None and self.ocr.low_confidence_text):
            return text
        return NO_TEXT_DETECTED


class ExtractionUnavailable(Exception):
    """No engine is installed/importable for this media type (soft-fail signal)."""

    @property
    def missing_module(self) -> str | None:
        """The top-level module whose import failed anywhere in the cause chain, else None."""
        return _missing_module(self)


class UnsupportedLanguage(Exception):
    """The language asked for, by a caller or by configuration, is not one the speech model publishes.

    The job fails and says so; it never falls back to detecting another language.
    """

    def __init__(self, code: str, supported: Iterable[str]) -> None:
        self.code = code
        self.supported = sorted(supported)
        super().__init__(
            f"language {code!r} is not supported by the speech model; supported codes: "
            f"{', '.join(self.supported) or 'none published'}"
        )


class MultilingualUnsupported(Exception):
    """The speech engine reads one language for a whole file, so it cannot honour the multilingual mode.

    The job fails and says so; it never reads the file as one language, because that returns
    the wrong-language text the caller declared several languages to avoid.
    """

    def __init__(self, engine: str) -> None:
        super().__init__(
            f"the {engine} speech engine reads one language per file; give a language code "
            "or use the faster-whisper engine for a recording in several languages"
        )


class TimestampRenderingUnavailable(Exception):
    """ASR succeeded but the required canonical timestamp rendering did not."""


class MediaMemoryExhausted(MemoryError):
    """A native engine could not allocate memory, such as under the media child's limit."""


class EngineDisabled(Exception):
    """The artifact needs an engine that this deployment switched off.

    A PDF with no text layer needs OCR. Raised so that the media waits for that
    engine instead of completing without its text.
    """

    def __init__(self, engine: str, message: str) -> None:
        super().__init__(message)
        self.engine = engine


@dataclass(frozen=True)
class _ResolvedSpeakerLabels:
    labels: dict[str, str]
    profile_matched: bool


# ---------------- public API ----------------


def media_type_for(path: str | Path) -> str | None:
    """Coarse extraction kind for a path's extension, else None (not extractable).

    audio/video → ASR, image → OCR (+CLIP), pdf → PDFium, docx/xlsx/pptx/html →
    MarkItDown, text → plain read, email → stdlib parse, calendar → VEVENT parse.
    """
    return _registry_media_type_for(path)


def is_extractable(path: str | Path) -> bool:
    return media_type_for(path) is not None


def extraction_enabled() -> bool:
    """False when EVERMATTER_DISABLE_MEDIA_EXTRACTION is set (mirrors the embeddings flag)."""
    return not os.environ.get("EVERMATTER_DISABLE_MEDIA_EXTRACTION")


def extract_text(
    path: str | Path,
    *,
    media_type: str | None = None,
    vault_root: Path | None = None,
    timestamps: bool = False,
    language: str | None = None,
    multilingual: bool | None = None,
    diarize: bool | None = None,
    tracks: object = None,
    scene_frame: bool = False,
) -> ExtractResult:
    """Extract text from a media file. Raises ExtractionUnavailable if no engine fits/installed.

    `vault_root` (optional) tells named-speaker attribution which vault's voice-profile
    store to match against; without it attribution falls back to env resolution
    (`EVERMATTER_VAULT_PATH`), which the CLI does not populate from `--vault`.

    `language` is a code the caller asks the speech engine to use. `multilingual` declares
    the detection mode: `True` asks for per-window detection, `False` for one language per
    file, and an omitted mode means the default — per window on engines that support it.
    Only audio and video read either, and a caller gives at most one.

    `diarize` requests or skips speaker labeling for this audio or video item. An omitted
    choice uses the deployment default.

    `tracks` declares the recording's separate microphones, a list of `{name, stream, channel,
    single_voice}` (`speech_tracks.declaration`). Without it, published fields that the speech
    data maps to a microphone decide; the shipped data maps none, so the file is read as one mix
    from its first audio stream.
    """
    p = Path(path)
    mt = media_type or media_type_for(p)
    if mt in ("audio", "video"):
        options: dict[str, object] = {"timestamps": True} if timestamps else {}
        if language is not None:
            options["language"] = language
        if multilingual is not None:
            options["multilingual"] = multilingual
        if diarize is not None:
            options["diarize"] = diarize
        if tracks is not None:
            options["tracks"] = tracks
        result = _transcribe(p, mt, vault_root=vault_root, **options)
        if mt == "video":
            result.capture = capture_metadata.read(p, mt)
        return result
    if mt == "image":
        result = _ocr_image(p, scene_frame=scene_frame)
        result.capture = capture_metadata.read(p, mt)
        return result
    if mt == "pdf":
        return _extract_pdf(p)
    # The registry names each document kind's library; each one has its own code here.
    match _DOC_READERS.get(mt):
        case "markitdown":
            return _extract_document(p, mt)
        case "odfdo":
            return _extract_opendocument(p, mt)
        case "striprtf":
            return _extract_rtf(p, mt)
    if mt == "text":
        return _extract_textfile(p)
    if mt == "subtitles":
        return _extract_subtitles(p)
    if mt == "email":
        return _extract_eml(p)
    if mt == "calendar":
        return _extract_ics(p)
    raise ExtractionUnavailable(f"no extractor for media_type={mt!r} (path {p.name!r})")


def dependencies_present(media_type: str | None) -> bool:
    """Whether the extractor for `media_type` has what it imports. Loads nothing.

    Mirrors the imports of the extractors below; the media worker uses it to requeue
    work that waited for a missing engine once that engine is installed.
    """
    from importlib.util import find_spec

    if media_type in ("audio", "video"):
        if (os.environ.get("EVERMATTER_ASR_BACKEND") or "").strip().lower() == "onnx":
            return find_spec("onnx_asr") is not None and find_spec("av") is not None
        return (
            find_spec("faster_whisper") is not None or _mlx_available()
            or (find_spec("onnx_asr") is not None and find_spec("av") is not None)
        )
    if media_type == "image":
        return find_spec("PIL") is not None and resolve_tesseract_cmd() is not None
    if media_type == "pdf":
        return all(find_spec(module) is not None for module in PDF_READERS)
    if media_type in _DOC_READERS:
        return find_spec(_DOC_READERS[media_type]) is not None
    return True


# ---------------- engines (lazy singletons, soft-imported) ----------------

_WHISPER = None  # faster-whisper WhisperModel singleton
_CUDA_DLL_PATH_DONE = False


def _ensure_cuda_dll_path() -> None:
    """Register the nvidia-* wheel bin dirs on Windows' DLL search path.

    ctranslate2 (faster-whisper's backend) is built against CUDA 12 and loads
    `cublas64_12.dll` / cuDNN at runtime. The `nvidia-cublas-cu12` /
    `nvidia-cudnn-cu12` wheels ship those DLLs under `site-packages/nvidia/*/bin`,
    which Windows does NOT search by default — so we add them explicitly before the
    first faster-whisper import. (torch+cu132 ships cuBLAS *13*, a different major,
    so we can't borrow its copy.) No-op off Windows; the Linux wheels resolve via RPATH.
    """
    global _CUDA_DLL_PATH_DONE
    if _CUDA_DLL_PATH_DONE or os.name != "nt":
        return
    # Register every nvidia-* wheel's bin dir (cublas, cudnn, cuda_runtime, cuda_nvrtc, …).
    # cublas64_12.dll in turn loads cudart64_12.dll, so all the CUDA-12 component dirs must
    # be on the search path — not just cuBLAS. Glob `nvidia/*/bin` off the namespace package.
    try:
        import nvidia

        roots = list(getattr(nvidia, "__path__", []))
    except Exception as e:  # noqa: BLE001 — no nvidia wheels → nothing to register
        log.debug("nvidia CUDA wheels not importable: %s", e)
        roots = []
    extra_path: list[str] = []
    for root in roots:
        for bindir in Path(root).glob("*/bin"):
            if bindir.is_dir():
                extra_path.append(str(bindir))
                try:
                    os.add_dll_directory(str(bindir))
                except OSError as e:
                    log.debug("could not add dll dir %s: %s", bindir, e)
    # add_dll_directory alone doesn't reach ctranslate2's transitive LoadLibrary calls
    # for cublas/cudart on Windows — prepending PATH does (LoadLibrary always searches it).
    if extra_path:
        os.environ["PATH"] = os.pathsep.join([*extra_path, os.environ.get("PATH", "")])
    _CUDA_DLL_PATH_DONE = True


def _device() -> str:
    """ASR (faster-whisper / CTranslate2) compute device — mode-aware, CPU by default.

    CUDA only in `performance` mode with a capable GPU (via `accel.cuda_if_performance`),
    so a normal/quiet server never preloads the ~3 GB Whisper model onto the GPU at boot
    — the idle VRAM the accel-routed models (bge/reranker/CLIP) already avoid. CTranslate2
    can't use MPS, so this is strictly cuda-or-cpu. `EVERMATTER_ASR_DEVICE` (cpu | cuda | auto)
    is an explicit override.
    """
    from . import accel

    pref = (os.environ.get("EVERMATTER_ASR_DEVICE") or "").strip().lower()
    if pref in ("cpu", "cuda"):
        return pref
    if pref in ("auto", "gpu"):
        return "cuda" if accel.gpu_usable() else "cpu"
    return accel.cuda_if_performance()


_WHISPER_LOCK = threading.Lock()


def _get_whisper():
    global _WHISPER
    with runtime_resources.model_execution():
        if _WHISPER is not None:
            return _WHISPER
        # Serialize the load so a prewarm thread and a real job can't double-load the model
        # (two ~3 GB WhisperModels briefly in VRAM). Double-checked: skip the lock once warm.
        with _WHISPER_LOCK:
            if _WHISPER is not None:
                return _WHISPER
            selection = asr_runtime.select_asr_runtime()
            _ensure_cuda_dll_path()
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise ExtractionUnavailable(f"faster-whisper not installed: {e}") from e
            log.info(
                "loading faster-whisper %s on %s (%s)",
                WHISPER_MODEL,
                selection.device,
                selection.compute_type,
            )

            def load(chosen: asr_runtime.ASRSelection):
                return WhisperModel(
                    WHISPER_MODEL,
                    device=chosen.device,
                    compute_type=chosen.compute_type,
                    cpu_threads=runtime_resources.resolve_policy().cpu_threads,
                    num_workers=1,
                )

            try:
                try:
                    _WHISPER = load(selection)
                except Exception as exc:
                    cpu = asr_runtime.cpu_selection_after_cuda_oom(selection, exc)
                    if cpu is None:
                        raise
                    log.warning("the GPU ran out of memory while loading ASR; this media process runs ASR on the CPU: %s", exc)
                    _WHISPER = load(cpu)
            except Exception as exc:
                # Out of memory first: cuBLAS reports it as a CUDA runtime failure, which would block the job.
                busy = asr_runtime.as_gpu_busy(exc)
                if busy is not None:
                    raise busy from exc
                typed = asr_runtime.as_compute_runtime_error(exc)
                if typed is not None:
                    raise typed from exc
                raise
        return _WHISPER


def asr_prewarm_enabled() -> bool:
    """Whether the media worker should eagerly load the ASR backend at start."""
    if _env_flag("EVERMATTER_DISABLE_ASR_PREWARM"):
        return False
    override = os.environ.get("EVERMATTER_ASR_PREWARM")
    if override is not None:
        return _env_flag("EVERMATTER_ASR_PREWARM")
    legacy_enable = os.environ.get("EVERMATTER_ENABLE_ASR_PREWARM")
    if legacy_enable is not None:
        return _env_flag("EVERMATTER_ENABLE_ASR_PREWARM")
    return False


def prewarm() -> asr_runtime.ASRComputeRuntimeError | None:
    """Eagerly load the ASR model so the first real transcription isn't a cold-start.

    `WHISPER_MODEL` (default large-v3, ~3 GB) loads lazily on first use; with a single
    GPU-serialized media worker that first job otherwise blocks for minutes while the
    model reads in. The server calls this off the request path at start (a background
    thread) so the model warms during boot/idle, not on the user's first audio/video
    upload. Soft-fail: a box without the engine (or with media extraction disabled)
    just stays lazy and transcribes nothing until configured.
    """
    if not extraction_enabled():
        return None
    if not asr_prewarm_enabled():
        log.info("ASR prewarm skipped by policy; model will lazy-load on first media job")
        return None
    try:
        get_transcriber().prewarm()
        return None
    except asr_runtime.ASRComputeRuntimeError as e:
        log.warning("ASR prewarm hit a compute runtime failure; worker will circuit-break: %s", e)
        return e
    except asr_runtime.ASRGpuBusy as e:
        log.info("ASR prewarm skipped (GPU busy); model will load on the first media job: %s", e)
    except ExtractionUnavailable as e:
        log.info("ASR prewarm skipped (engine unavailable): %s", e)
    except Exception:  # noqa: BLE001 — prewarm must never crash startup
        log.warning("ASR prewarm failed; will retry lazily on first job", exc_info=True)
    return None


# ---------------- ASR backend seam ----------------
#
# Transcription runs behind a swappable backend so the engine can vary by platform
# without touching `_transcribe`. Two backends ship:
#   - FasterWhisperBackend (CTranslate2): CUDA or CPU. No Metal path.
#   - MlxWhisperBackend (mlx-whisper): Apple Silicon Metal GPU, from the optional
#     `[media-mlx]` extra.
# `get_transcriber()` auto-selects MLX on Apple Silicon when it's installed, else
# faster-whisper; `EVERMATTER_ASR_BACKEND=mlx|faster-whisper` forces the choice.

# Default MLX model repo (HF). large-v3 for quality parity with faster-whisper's default;
# override to e.g. `mlx-community/whisper-large-v3-turbo` for a lighter, faster run on a Mac.
MLX_WHISPER_MODEL = os.environ.get(
    "EVERMATTER_MLX_WHISPER_MODEL", "mlx-community/whisper-large-v3-mlx"
)


class TranscriptionSegment(Protocol):
    """The per-segment fields `_transcribe` consumes (text + timing)."""

    text: str
    start: float
    end: float


class TranscriptionBackend(Protocol):
    def transcribe(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        language: str | None = None,
        multilingual: bool = False,
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        """Transcribe `path` → ``(segments, engine_label)``.

        ``vault_root`` lets a backend that resumes keep this input's progress in
        the vault's state directory; other backends ignore it. ``language`` is a code
        to force instead of detecting one. ``multilingual`` detects the language per
        decoding window, and a backend that cannot raises `MultilingualUnsupported`.
        ``report`` receives what the engine decided once the segments have been read.
        ``track`` reads that audio stream or channel alone; only a recording with declared tracks
        passes it, and without it the backend reads the first audio stream as one mix.

        A backend that decodes each window in its own detected language declares
        ``supports_per_window = True`` on the class; the extractor passes ``multilingual=True``
        only to those (or to any backend when the caller declared the mode — a backend that
        cannot decode per window raises `MultilingualUnsupported` there).

        ``segments`` yields objects exposing ``.text`` / ``.start`` / ``.end``;
        ``engine_label`` is the provenance string stored on the sidecar (e.g.
        ``faster-whisper:large-v3``).
        """
        ...

    def prewarm(self) -> None:
        """Eagerly load the model so the first real job isn't a cold start."""
        ...


def _decode_audio_float32(path: Path, track: Track | None = None):
    """Mono float32 samples at the speech model's rate, from audio or video, through PyAV.

    One decoder serves every backend that decodes for itself; it keeps loud samples
    unclipped, which faster-whisper's own int16 path does not. A track selects its stream or channel.
    """
    from . import media_models, onnx_asr_runtime

    rate = media_models.model_spec("speech")["sample_rate"]
    if track is None:
        return onnx_asr_runtime.decode_audio(path, rate)
    return onnx_asr_runtime.decode_audio(path, rate, track.stream, track.channel)


def _seconds(value: object) -> float | None:
    """A reported duration or probability as a plain float; anything else is unknown."""
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _runs_on_cuda(model) -> bool:
    """Whether the loaded model decodes on a GPU; the engine itself reports where it runs."""
    return getattr(getattr(model, "model", None), "device", None) == "cuda"


def _primed(segments: Iterable):
    """The same segments, with the first one already decoded; an error in the first batch surfaces here."""
    iterator = iter(segments)
    try:
        first = next(iterator)
    except StopIteration:
        return iter(())
    return itertools.chain((first,), iterator)


class _WindowDetections:
    """Every per-window `detect_language` call of one decode, in call order.

    `phase` is "file" while the library detects once for the whole file (eagerly,
    inside `transcribe()`); the pipeline's `forward` or the first pull of the
    sequential generator turns it to "chunk". The file detection seeds the switch
    rule's `previous`; only chunk-phase calls become window entries. With `switch`,
    a window decodes in the language `switch_choice` picks from its own detection,
    `previous` and the next window of its batch; the result it returns leads with the
    chosen language, which is what the library decodes with. Without `switch` (a
    path that detects each window just before decoding it) every window keeps its
    own top-1 language.
    """

    def __init__(self, policy: dict, window_seconds: float, *, switch: bool):
        self.policy = policy
        self.window_seconds = window_seconds
        self.switch = switch
        self.phase = "file"
        # {"language","probability","chosen","chosen_probability","overridden","round","slices","groups"}
        self.items: list[dict] = []
        self.previous: str | None = None
        self.round = 0  # >0 while a batch of tail-resume windows decodes
        self.parents: list[str | None] | None = None  # each tail's parent decode's chosen language
        self.ahead: list[str | None] | None = None  # each tail's next main window's top-1 language
        self.by_seek: dict[int, int] = {}  # batched path: a window's seek -> items index
        self.last_chunk: int | None = None  # sequential path: the latest window's items index
        self.precomputed: list | None = None  # this batch's first window's detection, scored with the previous batch
        self.lookahead: list | None = None  # the next batch's first window's detection, scored with this batch
        self.forced: str | None = None  # a re-decode in one named language needs no rule and no record
        self.speech: list[tuple[float, float]] = []  # the VAD speech intervals, in original seconds
        self.speech_ends: list[float] = []  # each speech interval's end, in the same order
        self.window_chunks: list[list[dict]] | None = None  # each batch window's VAD chunks, window and original times

    def record(self, encoder_output, detect) -> list:
        """Record one `detect_language(encoder_output)` call's result, reordered for the rule.

        `detect` is the real CTranslate2 call; slice detections for `language_mixed`
        go through it too, but they are not recorded as windows.
        """
        if self.phase == "chunk" and self.forced is not None:
            results = detect(encoder_output)
            forced_token = f"<|{self.forced}|>"
            shown = []
            for window in results:
                ordered = [entry for entry in window if entry[0] == forced_token] + [
                    entry for entry in window if entry[0] != forced_token
                ]
                if not ordered or ordered[0][0] != forced_token:
                    raise ExtractionUnavailable(f"the speech model's detection holds no entry for {self.forced!r}")
                shown.append(ordered)
            return shown
        if self.precomputed is not None and self.phase == "chunk" and not self.round:
            first, self.precomputed = self.precomputed, None
            results = [first] + self._detect_after_first(encoder_output, detect)
        else:
            results = detect(encoder_output)
        if self.phase != "chunk":
            dists = [window[0] for window in results if window]
            if dists:
                self.previous = dists[0][0][2:-2]
            return results
        switch_p = float(self.policy.get("switch_probability") or 0.0) if self.switch else 0.0
        slices = self._detect_slices(encoder_output, detect)
        groups = self._detect_groups(encoder_output, detect)
        lookahead = self.lookahead[0][0][2:-2] if self.lookahead and self.lookahead[0] else None
        shown = []
        for position, window in enumerate(results):
            dist = [(token[2:-2], float(prob)) for token, prob in window]
            before = (
                self.parents[position]
                if self.round and self.parents and position < len(self.parents)
                else self.previous
            )
            before_probability = dict(dist).get(before, 0.0) if before is not None else None
            if not dist:
                # The model scored no language for this window's speech. The decode
                # still needs a token: hold the language the switch rule would keep,
                # and record the window as undetected so it flags `language_uncertain`.
                # One item per window keeps the batch's `by_seek`/`main` alignment.
                # With no earlier window to hold there is no language to decode in.
                if before is None:
                    raise ExtractionUnavailable("the speech model scored no language for the first window of speech")
                chosen = before
                self.items.append(
                    {
                        "language": None,
                        "probability": 0.0,
                        "chosen": chosen,
                        "chosen_probability": 0.0,
                        "overridden": False,
                        "round": self.round,
                        "following": None,
                        "before": before,
                        "before_probability": before_probability,
                        "slices": slices[position] if slices else None,
                        "groups": self._group_records(groups[position], chosen) if groups else None,
                    }
                )
                self.last_chunk = len(self.items) - 1
                if not self.round:
                    self.previous = chosen
                shown.append([(f"<|{chosen}|>", 0.0)])
                continue
            top, probability = dist[0]
            if self.round:  # a tail looks ahead to the main window after its own
                following = self.ahead[position] if self.ahead and position < len(self.ahead) else None
            else:  # the library detects a whole batch in this one call
                upcoming = results[position + 1] if position + 1 < len(results) else None
                # At the batch's edge the look-ahead is the next batch's first window: the
                # batch size must not change the decision.
                following = upcoming[0][0][2:-2] if upcoming else lookahead
            threshold = switch_p
            if self.round and switch_p > 0 and "tail_switch_probability" in self.policy:
                threshold = float(self.policy["tail_switch_probability"])
            chosen = switch_choice(
                top,
                probability,
                before,
                following,
                threshold,
                before_probability=before_probability,
                hold_min=float(self.policy.get("hold_min_probability") or 0.0),
                hold_top=float(self.policy.get("hold_min_top_probability") or 0.0),
                last_probability=self.policy.get("last_window_probability"),
            )
            self.items.append(
                {
                    "language": top,
                    "probability": probability,
                    "chosen": chosen,
                    "chosen_probability": dict(dist).get(chosen, 0.0),
                    "overridden": chosen != top,
                    "round": self.round,
                    "following": following,
                    "before": before,
                    "before_probability": before_probability,
                    "slices": slices[position] if slices else None,
                    "groups": self._group_records(groups[position], chosen) if groups else None,
                }
            )
            self.last_chunk = len(self.items) - 1
            if not self.round:
                self.previous = chosen  # a tail never moves the language the next main window compares with
            if chosen != top:
                chosen_token = f"<|{chosen}|>"
                window = [entry for entry in window if entry[0] == chosen_token] + [
                    entry for entry in window if entry[0] != chosen_token
                ]
                if not window or window[0][0] != chosen_token:
                    raise ExtractionUnavailable(f"the speech model's detection holds no entry for {chosen!r}")
            shown.append(window)
        return shown

    def _detect_after_first(self, encoder_output, detect) -> list:
        """`detect` on every window of `encoder_output` after the first.

        The first window's language was already scored when the previous batch looked
        ahead, so the batch's own call covers the rest — no window is detected twice.
        A StorageView has no subscripting, so the rest goes through the host the way
        `_detect_slices` moves slices.
        """
        import ctranslate2
        import numpy as np

        device = getattr(encoder_output, "device", "cpu")
        device_name = device if isinstance(device, str) else getattr(device, "name", str(device))
        off_host = str(device_name).lower() != "cpu"
        if off_host:
            host = np.asarray(encoder_output.to_device(ctranslate2.Device.cpu))
        else:
            host = np.asarray(encoder_output)
        rest = host[1:]
        if not rest.shape[0]:
            return []
        view = ctranslate2.StorageView.from_array(np.ascontiguousarray(rest))
        if off_host:
            view = view.to_device(getattr(ctranslate2.Device, str(device_name).lower()))
        return detect(view)

    @staticmethod
    def _group_records(groups, chosen: str) -> list[dict] | None:
        """A window's group detections in their recorded shape, with `chosen` scored in each group."""
        if groups is None:
            return None
        records = []
        for group in groups:
            distribution = group.get("distribution") or ()
            records.append(
                {
                    "start": float(group["start"]),
                    "end": float(group["end"]),
                    "speech_seconds": float(group["speech_seconds"]),
                    "top5": [[code, probability] for code, probability in distribution[:5]],
                    "chosen_probability": dict(distribution).get(chosen, 0.0),
                }
            )
        return records

    def _detect_groups(self, encoder_output, detect) -> list | None:
        """Per-window voice-activity group language distributions, without window padding.

        CTranslate2 batches rectangularly, so groups batch by their exact frame count; no frame
        outside a group's speech is added to make the batch rectangular.
        """
        seconds = self.policy.get("group_min_seconds")
        chunks = self.window_chunks
        if not seconds or not chunks:
            return None
        import ctranslate2
        import numpy as np

        device = encoder_output.device
        device_name = device if isinstance(device, str) else getattr(device, "name", str(device))
        off_host = str(device_name).lower() != "cpu"
        if off_host:
            host = np.asarray(encoder_output.to_device(ctranslate2.Device.cpu))
        else:
            host = np.asarray(encoder_output)
        frames_per_second = host.shape[1] / self.window_seconds
        windows: list[list] = [[] for _ in range(host.shape[0])]
        pieces: list[tuple[int, int, object]] = []
        for position, entries in enumerate(chunks[: host.shape[0]]):
            intervals = [(entry["window_start"], entry["window_end"]) for entry in entries]
            consumed = 0
            for group in vad_groups(intervals, float(seconds)):
                members = entries[consumed : consumed + len(group)]
                consumed += len(group)
                arrays = []
                for start, end in group:
                    begin = max(0, int(np.floor(start * frames_per_second)))
                    finish = min(host.shape[1], int(np.ceil(end * frames_per_second)))
                    if finish > begin:
                        arrays.append(host[position : position + 1, begin:finish])
                if not arrays or not members:
                    continue
                piece = arrays[0] if len(arrays) == 1 else np.concatenate(arrays, axis=1)
                index = len(windows[position])
                windows[position].append(
                    {
                        "start": members[0]["original_start"],
                        "end": members[-1]["original_end"],
                        "speech_seconds": sum(member["original_end"] - member["original_start"] for member in members),
                    }
                )
                pieces.append((position, index, piece))
        if not pieces:
            return [tuple(each) for each in windows]
        by_length: dict[int, list[tuple[int, int, object]]] = {}
        for piece in pieces:
            by_length.setdefault(piece[2].shape[1], []).append(piece)
        for batch_pieces in by_length.values():
            batch = ctranslate2.StorageView.from_array(
                np.ascontiguousarray(np.concatenate([piece for _position, _index, piece in batch_pieces], axis=0))
            )
            if off_host:
                batch = batch.to_device(getattr(ctranslate2.Device, str(device_name).lower()))
            results = detect(batch)
            for (position, index, _piece), window in zip(batch_pieces, results, strict=True):
                distribution = sorted(
                    ((token[2:-2], float(probability)) for token, probability in window),
                    key=lambda entry: entry[1],
                    reverse=True,
                )
                windows[position][index]["distribution"] = distribution
        return [tuple(each) for each in windows]

    def _detect_slices(self, encoder_output, detect) -> list | None:
        """Per-window lists of `(code, probability)` — one per `slice_seconds` slice of encoder output.

        Detection on a slice reuses the encoder output decoding computed: one extra
        `detect_language` call for the whole batch's slices, and no encoder pass.
        """
        seconds = self.policy.get("slice_seconds")
        if not seconds:
            return None
        import ctranslate2
        import numpy as np

        device = encoder_output.device
        # `StorageView.device` is the string "cpu"/"cuda" or a `Device` member, by version.
        device_name = device if isinstance(device, str) else getattr(device, "name", str(device))
        off_host = str(device_name).lower() != "cpu"
        if off_host:
            host = np.asarray(encoder_output.to_device(ctranslate2.Device.cpu))
        else:
            host = np.asarray(encoder_output)
        frames_per_second = host.shape[1] / self.window_seconds
        stride = max(1, round(float(seconds) * frames_per_second))
        windows: list[list] = [[] for _ in range(host.shape[0])]
        pieces: list[tuple[int, object]] = []
        for position in range(host.shape[0]):
            for begin in range(0, host.shape[1], stride):
                pieces.append((position, host[position : position + 1, begin : begin + stride]))
        if not pieces:
            return None
        batch = ctranslate2.StorageView.from_array(
            np.ascontiguousarray(np.concatenate([piece for _position, piece in pieces]))
        )
        if off_host:
            batch = batch.to_device(getattr(ctranslate2.Device, str(device_name).lower()))
        results = detect(batch)
        for (position, _piece), window in zip(pieces, results, strict=True):
            if window:
                token, prob = window[0]
                windows[position].append((token[2:-2], float(prob)))
        return [tuple(windows_for_window) for windows_for_window in windows]


class _RecordingModel:
    """A CTranslate2 model proxy that routes every `detect_language` through a recorder."""

    def __init__(self, real, detections: _WindowDetections):
        self._real = real
        self._detections = detections

    def __getattr__(self, name):
        return getattr(self._real, name)

    def detect_language(self, encoder_output, *args, **kwargs):
        return self._detections.record(
            encoder_output, lambda view: self._real.detect_language(view, *args, **kwargs)
        )


def _hooked_model(model, detections: _WindowDetections):
    """A shallow copy of the cached WhisperModel whose `.model` is the recording proxy.

    The shared model is never touched, so concurrent work sees the plain model.
    """
    import copy

    hooked = copy.copy(model)
    hooked.model = _RecordingModel(model.model, detections)
    return hooked


def _window_repeats(segments: list, run: int) -> bool:
    """Whether a window's decoded segments repeat one normalised text in `run` adjacent segments.

    The decoder's own per-segment compression check does not see it, because each
    segment alone is short; a window decoded in the wrong language repeats the same
    line across several segments.
    """
    streak, last = 0, None
    for segment in segments:
        text = " ".join(str(segment.get("text") or "").split()).casefold()
        streak = streak + 1 if text == last else 1
        last = text
        if text and streak >= run:
            return True
    return False


def _loops(segments: list, threshold: float | None) -> bool:
    """Whether a window's decoded text is a repetition loop under the decoder's compression rule."""
    if threshold is None:
        return False
    for segment in segments:
        ratio = segment.get("compression_ratio")
        if isinstance(ratio, int | float) and ratio > threshold:
            return True
    text = "".join(segment.get("text") or "" for segment in segments)
    if not text.strip():
        return False
    from faster_whisper.transcribe import get_compression_ratio

    return get_compression_ratio(text) > threshold


def _start_at_first_timestamp(segments: list, timestamp_begin: int | None, offset: float, precision: float) -> None:
    """Move each segment's start to the time its first timestamp token states."""
    if timestamp_begin is None:
        return
    for segment in segments:
        tokens = segment.get("tokens") or []
        if tokens and tokens[0] >= timestamp_begin:
            # faster-whisper 1.2.x `_split_segments_by_timestamps` starts a decode that has no consecutive timestamps at the window offset, whatever its first timestamp says.
            stamped = offset + (tokens[0] - timestamp_begin) * precision
            segment["start"] = max(segment.get("start", stamped), min(segment.get("end", stamped), stamped))


def _window_speech_chunks(clips, meta: dict, rate: int) -> list[dict]:
    """A decoding window's VAD chunks, in both encoder-input window time and original file seconds.

    `clips` are the batched options' sample-indexed speech regions; `meta`'s offset and duration are
    on the joined-audio timeline. faster-whisper 1.2.1 `collect_chunks` leaves the first chunk of
    every window after the first out of `meta["segments"]`.
    """
    if not isinstance(clips, list) or not all(isinstance(clip, dict) for clip in clips):
        return []
    low, high = round(meta["offset"] * rate), round((meta["offset"] + meta["duration"]) * rate)
    entries, joined = [], 0
    for clip in clips:
        length = clip["end"] - clip["start"]
        first, last = max(joined, low), min(joined + length, high)
        if last > first:
            entries.append(
                {
                    "window_start": (first - low) / rate,
                    "window_end": (last - low) / rate,
                    "original_start": (clip["start"] + first - joined) / rate,
                    "original_end": (clip["start"] + last - joined) / rate,
                }
            )
        joined += length
    return entries


def _speech_start(
    start: float, end: float, speech: list[tuple[float, float]], speech_ends: list[float], snap: float
) -> float:
    """Move a start that restoration left before a removed span to the next speech interval."""
    if not speech:
        return start
    at = bisect.bisect_left(speech_ends, start)
    candidates = sorted({index for index in (at - 1, at) if 0 <= index < len(speech)})
    for index in candidates:
        interval_end = speech[index][1]
        if index + 1 >= len(speech) or abs(start - interval_end) > snap:
            continue
        next_start = speech[index + 1][0]
        # faster-whisper 1.2.x SpeechTimestampsMap maps a start on, or a rounding step before, a chunk boundary into the earlier speech chunk.
        if next_start > interval_end and end > next_start:
            return next_start
    return start


def _confident_top(item: dict, policy: dict) -> bool:
    """Whether a held window's own top-1 is confident enough to decode in.

    A weak top-1 over a weak held language means the model reads neither: decoding in the
    top-1 would write the speech as a translation, so the window keeps its first decode.
    """
    floor = float(policy.get("hold_min_top_probability") or 0.0)
    return float(item.get("probability") or 0.0) >= floor


def _tag_segments(segments: Iterable, detections: _WindowDetections | None):
    """Yield each segment with its decoding window's language tags set on it."""
    for segment in segments:
        index = None
        if detections is not None:
            # The batched segment names its window by `seek` (int(chunk_offset*fps));
            # the sequential path reads the latest detection at yield time.
            index = detections.by_seek.get(getattr(segment, "seek", -1), detections.last_chunk)
            snap = float(detections.policy.get("start_snap_seconds") or 0.0)
            segment.start = _speech_start(segment.start, segment.end, detections.speech, detections.speech_ends, snap)
        if index is not None:
            item = detections.items[index]
            # A tail whose text was dropped keeps its span for the flag but claims no language.
            dropped = bool(item.get("dropped"))
            segment.language = None if dropped else item["chosen"]
            segment.detected_language = item["language"]
            segment.language_probability = None if dropped else item["chosen_probability"]
            segment.window = index
            segment.window_slices = item["slices"]
            segment.window_redecoded = bool(item.get("redecoded"))
            segment.window_loops = bool(item.get("loops"))
            segment.text_dropped = bool(item.get("dropped"))
        yield segment


def _per_window_pipeline(
    base, detections: _WindowDetections, policy: dict, *, compression_ratio_threshold: float | None = None
) -> type:
    """A BatchedInferencePipeline that keeps each window's detection and resumes early stops.

    After a batch decodes, each window whose last segment ends more than
    `tail_min_seconds` before the window's speech ends is decoded again from there:
    the window's own mel frames, padded as the library pads them, through `forward`
    itself so every tail detects its own language. A window with no decoded segment
    is not resumed; a resumed segment ends no later than its window's speech; at
    most `tail_rounds` rounds per window.
    """

    tail_min = float(policy.get("tail_min_seconds") or 0.0)
    tail_rounds = int(policy.get("tail_rounds") or 0)
    repeats = int(policy.get("redecode_repeats") or 0)

    class PerWindowPipeline(base):
        def _detect_next(self, features, count: int):
            """The next batch's first window's language detection, or None at the recording's end.

            `features` is a slice of the recording's stacked chunk features, so the first
            window of the batch after this one sits in the same array; it is encoded and
            detected the same way its own batch does it, so the switch rule's look-ahead
            reaches across the batch boundary. The result is reused for its window's own
            record call, so no window is detected twice.
            """
            base = getattr(features, "base", None)
            if base is None:
                return None
            start, rem = divmod(features.ctypes.data - base.ctypes.data, features.strides[0])
            if rem or base.shape[1:] != features.shape[1:]:
                raise ExtractionUnavailable("a batch's feature view does not align with the recording's stack")
            position = start + count
            if position >= base.shape[0]:
                return None
            encoder_output = self.model.encode(base[position : position + 1])
            return self.model.model._real.detect_language(encoder_output)[0]

        def _redecode(self, features, tokenizer, chunks_metadata, options, outputs, main):
            """Decode a looping window once more in the other candidate language.

            A held window decodes again in its own top-1 when that top-1 is confident; a window
            taken in its top-1 decodes again in the previous window's language when the window
            scores that language at least the hold floor. The second decode runs the
            window alone through the same `forward`, with the recorder forcing the chosen
            language, so it adds no window record.
            """
            timestamp_begin = getattr(tokenizer, "timestamp_begin", None)
            precision = getattr(self.model, "time_precision", 0.02)
            hold_floor = float(policy.get("hold_min_probability") or 0.0)
            for position, index in enumerate(main):
                item = detections.items[index]
                output = outputs[position]
                held = item.get("overridden") and item.get("language") is not None
                if (
                    held
                    and _confident_top(item, policy)
                    and ((repeats and _window_repeats(output, repeats)) or _loops(output, compression_ratio_threshold))
                ):
                    forced = item["language"]
                elif (
                    not item.get("overridden")
                    and _loops(output, compression_ratio_threshold)
                    and item.get("before") not in (None, item.get("chosen"))
                    # A fluent decode in a language the window barely hears is a translation; the loop keeps its `repetition` flag instead.
                    and float(item.get("before_probability") or 0.0) >= hold_floor
                ):
                    forced = item["before"]
                else:
                    continue
                meta = dict(chunks_metadata[position])
                meta.pop("segments", None)
                detections.forced = forced
                try:
                    redone = super().forward(features[position : position + 1], tokenizer, [meta], options)
                finally:
                    detections.forced = None
                _start_at_first_timestamp(redone[0], timestamp_begin, meta["offset"], precision)
                if held:
                    outputs[position] = redone[0]
                    item.update(chosen=item["language"], chosen_probability=item["probability"], redecoded=True)
                elif not _loops(redone[0], compression_ratio_threshold):
                    outputs[position] = redone[0]
                    item.update(chosen=item["before"], chosen_probability=item["before_probability"], redecoded=True)
            if main:
                detections.previous = detections.items[main[-1]]["chosen"]

        def resume_tails(self, features, tokenizer, chunks_metadata, options, outputs, main):
            import numpy as np
            from faster_whisper.audio import pad_or_trim

            fps = self.model.frames_per_second
            start: dict[int, float] = {}  # chunk position -> where its next tail starts, seconds into the chunk
            used: dict[int, str | None] = {}  # chunk position -> the language its latest decode chose
            for position, (meta, segments) in enumerate(zip(chunks_metadata, outputs, strict=True)):
                used[position] = detections.items[main[position]]["chosen"] if main[position] is not None else None
                if segments and meta["duration"] - (segments[-1]["end"] - meta["offset"]) > tail_min:
                    start[position] = segments[-1]["end"] - meta["offset"]
            for number in range(1, tail_rounds + 1):
                if not start:
                    break
                positions, windows, metas = list(start), [], []
                for position in positions:
                    meta, begin = chunks_metadata[position], start[position]
                    last = min(round(meta["duration"] * fps), features.shape[-1])
                    windows.append(pad_or_trim(features[position][:, round(begin * fps) : last]))
                    metas.append({"offset": meta["offset"] + begin, "duration": meta["duration"] - begin})
                detections.round, detections.parents = number, [used[position] for position in positions]
                # A tail of the batch's last window looks ahead to the next batch's first,
                # the same look-ahead the switch rule gets for that window itself.
                edge = (
                    detections.lookahead[0][0][2:-2]
                    if detections.lookahead and detections.lookahead[0]
                    else None
                )
                detections.ahead = [
                    detections.items[main[position + 1]]["language"]
                    if position + 1 < len(main) and main[position + 1] is not None
                    else edge
                    for position in positions
                ]
                before = len(detections.items)
                began = time.monotonic()
                if detections.policy.get("group_min_seconds"):
                    rate = getattr(self.model.feature_extractor, "sampling_rate", 16000)
                    detections.window_chunks = [
                        _window_speech_chunks(getattr(options, "clip_timestamps", None), meta, rate) for meta in metas
                    ]
                try:
                    results = super().forward(np.stack(windows), tokenizer, metas, options)
                finally:
                    detections.round, detections.parents, detections.ahead = 0, None, None
                timestamp_begin = getattr(tokenizer, "timestamp_begin", None)
                precision = getattr(self.model, "time_precision", 0.02)
                for tail_segments, tail_meta in zip(results, metas, strict=True):
                    _start_at_first_timestamp(tail_segments, timestamp_begin, tail_meta["offset"], precision)
                indices = range(before, len(detections.items))
                if len(indices) != len(positions):
                    raise ExtractionUnavailable(
                        f"{len(indices)} language detections for {len(positions)} resumed windows"
                    )
                tail_call = {
                    "tails": len(positions),
                    "generated_tokens": sum(len(segment["tokens"]) for segments in results for segment in segments),
                    "seconds": round(time.monotonic() - began, 6),
                }
                for index in indices:
                    detections.items[index]["tail_call"] = dict(tail_call)
                begun, start = start, {}
                for tail_number, (position, segments, index, tail_meta) in enumerate(
                    zip(positions, results, indices, metas, strict=True)
                ):
                    detections.by_seek.setdefault(int(tail_meta["offset"] * fps), index)
                    item = detections.items[index]
                    used[position] = item["chosen"]
                    meta, begin = chunks_metadata[position], begun[position]
                    # A tail is padded to the full window; the decoder can stamp a segment's end into the padding.
                    for segment in segments:
                        segment["end"] = min(segment["end"], meta["offset"] + meta["duration"])
                    if _loops(segments, compression_ratio_threshold):
                        if item.get("overridden") and item.get("language") is not None and _confident_top(item, policy):
                            detections.forced = item["language"]
                            try:
                                redone = super().forward(np.stack([windows[tail_number]]), tokenizer, [tail_meta], options)
                            finally:
                                detections.forced = None
                            segments = redone[0]
                            _start_at_first_timestamp(segments, timestamp_begin, tail_meta["offset"], precision)
                            for segment in segments:
                                segment["end"] = min(segment["end"], meta["offset"] + meta["duration"])
                            item.update(
                                chosen=item["language"], chosen_probability=item["probability"], redecoded=True
                            )
                        if _loops(segments, compression_ratio_threshold) or not item.get("overridden"):
                            segments = [
                                {
                                    **segments[0],
                                    "text": "",
                                    "tokens": [],
                                    "start": tail_meta["offset"],
                                    "end": meta["offset"] + meta["duration"],
                                    "compression_ratio": 0.0,
                                }
                            ]
                            item["dropped"] = True
                    outputs[position].extend(segments)
                    ended = segments[-1]["end"] - meta["offset"] if segments else begin
                    if not item.get("dropped") and ended > begin and meta["duration"] - ended > tail_min:
                        start[position] = ended

        def forward(self, features, tokenizer, chunks_metadata, options):
            before, previous = len(detections.items), detections.phase
            detections.phase = "chunk"
            detections.window_seconds = features.shape[-1] * self.model.feature_extractor.time_per_frame
            if not detections.items and getattr(tokenizer, "language_code", None):
                # The first batch: compare with the language the library resolved for the recording,
                # which can be a vote over several file-level detections, not the last one seen.
                detections.previous = tokenizer.language_code
            if detections.switch:
                # This batch's last window looks ahead to the next batch's first; the previous
                # look-ahead becomes the first window's own detection, so it is scored once.
                detections.precomputed, detections.lookahead = (
                    detections.lookahead,
                    self._detect_next(features, len(chunks_metadata)),
                )
            rate = getattr(self.model.feature_extractor, "sampling_rate", 16000)
            if detections.policy.get("group_min_seconds"):
                detections.window_chunks = [
                    _window_speech_chunks(getattr(options, "clip_timestamps", None), meta, rate)
                    for meta in chunks_metadata
                ]
            clips = getattr(options, "clip_timestamps", None)
            if not detections.speech and isinstance(clips, list) and all(isinstance(c, dict) for c in clips):
                # The whole recording's VAD list, once: faster-whisper 1.2.1 leaves each later window's first chunk out of `meta["segments"]`.
                for clip in clips:
                    interval = (clip["start"] / rate, clip["end"] / rate)
                    detections.speech.append(interval)
                    detections.speech_ends.append(interval[1])
            try:
                outputs = super().forward(features, tokenizer, chunks_metadata, options)
                timestamp_begin = getattr(tokenizer, "timestamp_begin", None)
                precision = getattr(self.model, "time_precision", 0.02)
                for meta, segments in zip(chunks_metadata, outputs, strict=True):
                    _start_at_first_timestamp(segments, timestamp_begin, meta["offset"], precision)
                new = list(range(before, len(detections.items)))
                if new and len(new) != len(chunks_metadata):
                    raise ExtractionUnavailable(
                        f"{len(new)} language detections for a batch of {len(chunks_metadata)} windows"
                    )
                for position, index in enumerate(new):
                    meta = chunks_metadata[position]
                    detections.by_seek.setdefault(int(meta["offset"] * self.model.frames_per_second), index)
                if detections.switch and new and (repeats or compression_ratio_threshold is not None):
                    self._redecode(features, tokenizer, chunks_metadata, options, outputs, new)
                for position, index in enumerate(new):
                    # Read before tails extend the output: the flag follows the loop rule the re-decode used.
                    detections.items[index]["loops"] = _loops(outputs[position], compression_ratio_threshold)
                if new and tail_min > 0 and tail_rounds > 0 and not options.word_timestamps:
                    self.resume_tails(features, tokenizer, chunks_metadata, options, outputs, new)
                return outputs
            finally:
                detections.phase = previous

    return PerWindowPipeline


def vad_parameters(policy: dict, chunk_length: float) -> dict:
    """The speech cuts of the batched decode, as `VadOptions` keyword arguments.

    The decode passes them to the batched pipeline and the language check cuts its windows with them,
    so the two read the same speech. `batched.vad` in media_models.json holds the cuts, and the longest
    speech piece is the model's window length, as the library's own batched default has it.
    """
    return {**policy["batched"]["vad"], "max_speech_duration_s": chunk_length}


def _start_decoding(model, policy: dict, audio, *, language: str | None, multilingual: bool):
    """Begin one decode under the policy: `(segments, info, decoding path)`.

    The path is batched windows on every device, at the policy's batch size for the device
    (`batch_size` on CUDA, `cpu_batch_size` on CPU); a batch size of 0 decodes one window after
    another. A device too small for the batch size runs out of memory on the first batch (CUDA
    memory on a GPU, a `MemoryError` on the host); the file then decodes sequentially, so a smaller
    card or machine still transcribes. An error after the first segment is the job's to report.

    With `multilingual` and no forced language, a recording proxy on the CTranslate2
    model records each window's language detection (and applies the switch rule) and a
    `forward` subclass resumes early-stopped windows; each yielded segment is tagged
    with its window's language through `_tag_segments`. Forced decodes and the
    one-language mode run unhooked.

    The batched pipeline ignores `condition_on_previous_text` and `hallucination_silence_threshold`,
    so its options (`batched` in media_models.json) leave both out.
    """
    detections = None
    shared = model
    on_cuda = _runs_on_cuda(model)
    batched = policy["batched"]
    batch_size = int(batched["batch_size"] if on_cuda else batched["cpu_batch_size"])
    if multilingual and language is None:
        # Only the batched path detects a batch before decoding it, so only it can look ahead.
        detections = _WindowDetections(
            policy["detection"],
            model.feature_extractor.nb_max_frames * model.feature_extractor.time_per_frame,
            switch=batch_size > 0,
        )
        model = _hooked_model(model, detections)
    if batch_size > 0:
        from faster_whisper import BatchedInferencePipeline

        options = dict(batched["options"])
        # The decoder and the repetition flag read one declared threshold.
        options.setdefault("compression_ratio_threshold", policy["options"].get("compression_ratio_threshold"))
        # A fresh dict: the library pops `max_speech_duration_s` from the one it is given.
        options["vad_parameters"] = vad_parameters(policy, shared.feature_extractor.chunk_length)
        pipeline_cls = (
            _per_window_pipeline(
                BatchedInferencePipeline,
                detections,
                policy["detection"],
                compression_ratio_threshold=options["compression_ratio_threshold"],
            )
            if detections is not None
            else BatchedInferencePipeline
        )
        try:
            segments, info = pipeline_cls(model).transcribe(
                audio,
                language=language,
                multilingual=multilingual,
                batch_size=batch_size,
                **options,
            )
            if detections is not None:
                detections.phase = "chunk"
                segments = _tag_segments(segments, detections)
            return _primed(segments), info, DECODING_BATCHED
        except Exception as error:  # noqa: BLE001 - only running out of memory falls back; the rest re-raises
            out_of_memory = asr_runtime.is_cuda_out_of_memory(error) if on_cuda else isinstance(error, MemoryError)
            if not out_of_memory:
                raise
            log.warning(
                "batched decoding ran out of %s memory at batch size %s; decoding this file sequentially",
                "GPU" if on_cuda else "host",
                batch_size,
            )
            # The failed attempt's recorded windows do not belong to this decode; a fresh
            # hook on the shared model drives the sequential run below.
            detections = None
            model = shared
            if multilingual and language is None:
                detections = _WindowDetections(
                    policy["detection"],
                    model.feature_extractor.nb_max_frames * model.feature_extractor.time_per_frame,
                    switch=False,
                )
                model = _hooked_model(model, detections)
    options = dict(policy["options"])
    # The library needs word timestamps to apply the hallucination guard, so the two go together.
    if options.get("hallucination_silence_threshold") is not None:
        options["word_timestamps"] = True
    segments, info = model.transcribe(audio, language=language, multilingual=multilingual, **options)
    if detections is not None:
        detections.phase = "chunk"
        segments = _tag_segments(segments, detections)
    return segments, info, DECODING_SEQUENTIAL


class FasterWhisperBackend:
    """CTranslate2 faster-whisper — CUDA or CPU (never Metal). Device and compute_type
    live in `_get_whisper`; this wrapper keeps the loader seam that tests patch."""

    supports_per_window = True
    family = ENGINE_FASTER_WHISPER

    def transcribe(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        language: str | None = None,
        multilingual: bool = False,
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        # The policy is data (media_models.json): its VAD makes the language be detected
        # on speech rather than on a quiet opening, and it stops one wrong stretch from
        # steering the next. The audio is decoded here so that decode is shared.
        def guarded_segments():
            with runtime_resources.model_execution():
                try:
                    from . import media_models

                    policy = media_models.model_spec("speech")["faster_whisper"]
                    model = _get_whisper()
                    if language is not None and language not in (supported := model.supported_languages):
                        raise UnsupportedLanguage(language, supported)
                    segments, info, decoding = _start_decoding(
                        model,
                        policy,
                        _decode_audio_float32(path) if track is None else _decode_audio_float32(path, track),
                        language=language,
                        multilingual=multilingual,
                    )
                    if report is not None:
                        report.language = getattr(info, "language", None)
                        report.language_probability = _seconds(getattr(info, "language_probability", None))
                        report.speech_seconds = _seconds(getattr(info, "duration_after_vad", None))
                        report.duration_seconds = _seconds(getattr(info, "duration", None))
                        report.decoding = decoding
                        report.policy = policy["revision"]
                        report.language_mode = LANGUAGE_MODE_MULTILINGUAL if multilingual and language is None else LANGUAGE_MODE_SINGLE
                        report.thresholds = {
                            **policy["detection"],
                            "compression_ratio_threshold": policy["options"].get("compression_ratio_threshold"),
                        }
                    yield from segments
                except Exception as exc:
                    typed = asr_runtime.as_compute_runtime_error(exc)
                    if typed is not None:
                        raise typed from exc
                    raise

        return guarded_segments(), f"{ENGINE_FASTER_WHISPER}:{WHISPER_MODEL}"

    @staticmethod
    def check_basis() -> tuple[str, dict]:
        """The model and the settings a language check of this engine reads: a recorded check holds while both stay."""
        from . import media_models

        policy = media_models.model_spec("speech")["faster_whisper"]
        return WHISPER_MODEL, check_settings(policy["detection"], vad=policy["batched"]["vad"])

    def detect_windows(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        track: Track | None = None,
    ) -> tuple[list[dict], dict]:
        """Detect the language of each window without decoding text.

        The windows are the ones the default decode reads: the library's VAD chunks, cut with the
        batched decode's own options (`vad_parameters`) and collected at the feature extractor's window
        length. Each window gets one encoder pass and one detection call. The report names the engine,
        the model and the settings the check read, so a recorded check reopens when either changes.
        """
        from faster_whisper.audio import pad_or_trim
        from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

        from . import media_models

        with runtime_resources.model_execution():
            policy = media_models.model_spec("speech")["faster_whisper"]
            model = _get_whisper()
            chunk_length = model.feature_extractor.chunk_length
            audio = _decode_audio_float32(path) if track is None else _decode_audio_float32(path, track)
            speech_chunks = get_speech_timestamps(audio, VadOptions(**vad_parameters(policy, chunk_length)))
            audio_chunks, chunks_metadata = collect_chunks(audio, speech_chunks, max_duration=chunk_length)
            windows: list[dict] = []
            offset = 0.0
            for waveform, meta in zip(audio_chunks, chunks_metadata, strict=True):
                if not len(waveform):
                    continue
                features = model.feature_extractor(waveform)
                encoder_output = model.encode(pad_or_trim(features))
                result = model.model.detect_language(encoder_output)[0]
                token, probability = result[0]
                speech_seconds = float(meta.get("duration") or len(waveform) / 16000)
                windows.append({
                    "language": token[2:-2],
                    "probability": float(probability),
                    "probabilities": {entry_token[2:-2]: float(entry_probability) for entry_token, entry_probability in result},
                    "speech_seconds": speech_seconds,
                    "start": offset,
                    "end": offset + speech_seconds,
                })
                offset += speech_seconds
        model_name, settings = self.check_basis()
        return windows, {"engine": self.family, "model": model_name, "detection": settings}

    def prewarm(self) -> None:
        _get_whisper()


class _MlxSegment:
    """Adapts an mlx-whisper segment dict to the ``.text``/``.start``/``.end`` attribute
    shape the extractor consumes (faster-whisper yields objects; MLX yields dicts)."""

    __slots__ = ("text", "start", "end")

    def __init__(self, seg: dict):
        self.text = seg.get("text", "")
        self.start = float(seg.get("start", 0.0) or 0.0)
        self.end = float(seg.get("end", self.start) or self.start)


class MlxWhisperBackend:
    """mlx-whisper on Apple Silicon (Metal GPU) — what accelerates ASR on a Mac, since
    faster-whisper/CTranslate2 has no Metal path. Audio is decoded via PyAV (the shared
    16 kHz whisper timebase) when faster-whisper is present, else the file path is handed
    to mlx-whisper's own loader. MLX caches the model in memory after the first load."""

    supports_per_window = False
    family = ENGINE_MLX

    @staticmethod
    def _require_mlx():
        try:
            import mlx_whisper
        except ImportError as e:  # the optional [media-mlx] extra isn't installed
            raise ExtractionUnavailable(f"mlx-whisper not installed: {e}") from e
        return mlx_whisper

    @staticmethod
    def _load_audio(path: Path):
        """16 kHz mono float32 array via PyAV when available (no ffmpeg, shared timebase);
        else the path string, which mlx-whisper decodes itself (via ffmpeg)."""
        try:
            from faster_whisper.audio import decode_audio
        except ImportError:
            return str(path)
        return decode_audio(str(path), sampling_rate=16000)

    def transcribe(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        language: str | None = None,
        multilingual: bool = False,
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        if multilingual:
            raise MultilingualUnsupported(ENGINE_MLX)
        mlx_whisper = self._require_mlx()
        # mlx-whisper rejects a code it does not know; with none it detects the language.
        options = {"language": language} if language is not None else {}
        # A track needs its own stream or channel, which mlx-whisper's loader cannot select.
        audio = self._load_audio(path) if track is None else _decode_audio_float32(path, track)
        result = mlx_whisper.transcribe(audio, path_or_hf_repo=MLX_WHISPER_MODEL, **options)
        if report is not None:
            report.language = result.get("language")
            report.language_mode = LANGUAGE_MODE_SINGLE
        segments = [_MlxSegment(s) for s in result.get("segments", [])]
        return segments, f"{ENGINE_MLX}:{MLX_WHISPER_MODEL}"

    def prewarm(self) -> None:
        import numpy as np

        mlx_whisper = self._require_mlx()
        # A 1 s silent buffer forces the download + model load into MLX's in-memory cache
        # (public API only — no reliance on mlx-whisper internals), so the first real job
        # isn't a cold start.
        mlx_whisper.transcribe(
            np.zeros(16000, dtype=np.float32), path_or_hf_repo=MLX_WHISPER_MODEL
        )


def _mlx_available() -> bool:
    """True on Apple Silicon with mlx-whisper importable (the [media-mlx] extra)."""

    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    import importlib.util

    return importlib.util.find_spec("mlx_whisper") is not None


def get_transcriber() -> TranscriptionBackend:
    """The active ASR backend: mlx-whisper on Apple Silicon (Metal GPU) when available,
    else faster-whisper (CUDA/CPU). Force the choice with
    ``EVERMATTER_ASR_BACKEND=mlx|faster-whisper``."""
    pref = (os.environ.get("EVERMATTER_ASR_BACKEND") or "auto").strip().lower()
    if pref == "onnx":
        from .onnx_asr_runtime import get_backend

        return get_backend()
    if pref == "mlx":
        return MlxWhisperBackend()
    if pref in ("faster-whisper", "faster_whisper", "ctranslate2"):
        return FasterWhisperBackend()
    if _mlx_available():  # auto
        return MlxWhisperBackend()
    from importlib.util import find_spec

    if find_spec("faster_whisper") is None and find_spec("onnx_asr") is not None:
        from .onnx_asr_runtime import get_backend

        return get_backend()
    return FasterWhisperBackend()


def detect_language_windows(
    path: str | Path, *, media_type: str | None = None, vault_root: Path | None = None, tracks: object = None
) -> tuple[list[dict], dict]:
    """The configured engine's per-window language detections, without decoding text.

    The windows are the engine's own decoding windows over its voice-activity speech —
    the check a `check_languages` reprocess runs. A backend that reads one language per
    file has no windows to report and raises `MultilingualUnsupported`. Returns
    `(windows, report)`; `report` names the engine family, the model and the settings
    the check read, which a recorded check compares against.

    `tracks` is the declaration of tracks that the decode reads (`speech_tracks.resolve`). Each track
    that the file has is checked on its own and its windows carry the track's key; with none declared
    the check reads the first audio stream as one mix, as the decode does.
    """
    backend = get_transcriber()
    detector = getattr(backend, "detect_windows", None)
    if detector is None:
        raise MultilingualUnsupported(getattr(backend, "family", "configured"))
    path = Path(path)
    windows: list[dict] = []
    report: dict | None = None
    for track in speech_tracks.resolve(path, tracks).tracks:
        try:
            found, report = detector(path, vault_root=vault_root, track=track)
        except speech_tracks.TrackUnavailable as missing:
            log.warning("track %s of %s skipped in the language check: %s", track.key, path.name, missing)
            continue
        windows += [{**window, "track": track.key} for window in found]
    if report is None:  # no track is declared, or the file has none of them
        return detector(path, vault_root=vault_root)
    return windows, report


def log_diarization_readiness(vault_root: Path | None = None) -> None:
    """One boot-time log line saying whether diarization can actually run.

    Diarization soft-fails by design (a broken stack degrades to plain transcripts), so
    without this line a missing sidecar venv / HF token / profile store is invisible in
    the output. WARNING when the flag is on but a prerequisite is missing, else INFO.
    Token presence is reported as a boolean — the value never enters the log. Never
    raises (same contract as `prewarm`).
    """
    try:
        from . import voice_embed, voice_profiles

        enabled = _diarize_enabled()
        sidecar_venv = _diarizer_sidecar_python() is not None
        hf_token = bool(os.environ.get("HUGGINGFACE_TOKEN") or os.environ.get("HF_TOKEN"))
        names: list[str] = []
        if vault_root is not None:
            names = sorted(
                voice_profiles.load_profiles(
                    voice_profiles.voice_profiles_path(vault_root),
                    vault_root=vault_root,
                )
            )
        # The voice embedder is the `diarization` extra's `speechbrain`; without it every
        # cluster stays anonymous even with voiceprints enrolled, and `voice_embed` only
        # logs that once per call, so name the gap here at boot.
        voice_embedder = voice_embed.installed()
        line = (
            f"diarization readiness: enabled={enabled} sidecar_venv={sidecar_venv} "
            f"hf_token={hf_token} voice_embedder={voice_embedder} profiles={len(names)}"
        )
        if names:
            line += f" ({', '.join(names)})"
        if enabled and names and not voice_embedder:
            line += "; named attribution disabled: install the 'diarization' extra"
        level = (
            logging.WARNING
            if enabled and (not (sidecar_venv and hf_token) or (names and not voice_embedder))
            else logging.INFO
        )
        log.log(level, "%s", line)
    except Exception:  # noqa: BLE001 — a diagnostics line must never break startup
        log.debug("diarization readiness check failed", exc_info=True)


ASR_LANGUAGE_ENV = "EVERMATTER_ASR_LANGUAGE"


def language_code(value: str | None) -> str | None:
    """A language code as the speech models publish it: trimmed, lower case; blank means none."""
    return (value or "").strip().lower() or None


def _resolve_language(requested: str | None, multilingual: bool | None) -> tuple[str | None, str, str | None]:
    """The language to force, where it came from and the declared mode: `(code, source, mode)`.

    A caller's request (or the pin an earlier request left on the sidecar) beats the
    deployment's `EVERMATTER_ASR_LANGUAGE`; with neither, the engine detects on speech. A
    declared mode is a request too: it forces no language, so detection keeps `detected`
    as the source; a request that names a code wins over a declared mode, though the
    surfaces refuse `language` together with `multilingual: true` before this point.
    """
    if code := language_code(requested):
        return code, LANGUAGE_REQUESTED, None
    if multilingual is not None:
        return None, LANGUAGE_DETECTED, LANGUAGE_MODE_MULTILINGUAL if multilingual else LANGUAGE_MODE_SINGLE
    if configured := language_code(os.environ.get(ASR_LANGUAGE_ENV)):
        return configured, LANGUAGE_CONFIGURED, None
    return None, LANGUAGE_DETECTED, None


def _transcribe(
    path: Path,
    media_type: str,
    vault_root: Path | None = None,
    *,
    timestamps: bool = False,
    language: str | None = None,
    multilingual: bool | None = None,
    diarize: bool | None = None,
    tracks: object = None,
) -> ExtractResult:
    # A silent video (no audio stream) can't be transcribed — that's NOT a failure.
    # Return an empty transcript cleanly; its visual content is still searchable via
    # per-keyframe CLIP (embeddings.embed_video_frames). A video IS a sequence of images.
    if media_type == "video" and not _has_audio_stream(path):
        return ExtractResult(text="", media_type=media_type, engine="no-audio")
    forced, source, mode_requested = _resolve_language(language, multilingual)
    declared = speech_tracks.resolve(path, tracks).tracks
    backend = get_transcriber()
    # Per window when the caller asked for it, and by default where the engine supports it
    # and nothing names a language. `multilingual: false` means one language for the file.
    per_window = multilingual is True or (
        multilingual is None
        and forced is None
        and getattr(backend, "supports_per_window", False)
    )
    skipped: list[str] = []
    if declared:
        result = _transcribe_tracks(
            path, media_type, declared, vault_root=vault_root, timestamps=timestamps, forced=forced,
            source=source, mode_requested=mode_requested, multilingual=per_window,
            diarize=_diarize_enabled() if diarize is None else diarize, skipped=skipped,
        )
        if result is not None:
            return result
        log.warning("no declared track of %s is in the file; reading its first audio stream", path.name)
    report = AsrFacts(tracks_skipped="; ".join(skipped) or None)
    segments, engine = backend.transcribe(
        path, vault_root=vault_root, language=forced, multilingual=per_window, report=report
    )
    seg_list = list(segments)  # materialize once: diarization needs per-segment timing
    derive_language_facts(report, seg_list)
    asr = _asr_facts(report, forced, source, mode_requested)
    diarize = _diarize_enabled() if diarize is None else diarize

    # The deterministic clustering model adds labels such as `[Speaker A]: …`.
    # If it is unavailable or fails, publish the transcript without speaker labels.
    if diarize:
        # Boundary guard for the WHOLE optional layer: the spec's Soft-Fail Degradation
        # requirement says a diarization failure MUST NOT break extraction, and inner
        # guards can't cover everything (a mid-run source change once escaped via an
        # unguarded import). Any exception here degrades to the plain transcript.
        try:
            if timestamps:
                labeled = _diarize(
                    path, seg_list, vault_root=vault_root, timestamps=True
                )
            else:
                labeled = _diarize(path, seg_list, vault_root=vault_root)
        except Exception:  # noqa: BLE001 — diarization must never break extraction
            log.warning(
                "diarization failed for %s; using plain transcript", path.name, exc_info=True
            )
            labeled = None
        if labeled is not None:
            if len(labeled) == 3:
                text, speakers, speaker_verification = labeled
            else:
                # Compatibility for tests/extensions that still return the historical
                # `(text, speakers)` pair. Without explicit resolver provenance, the
                # conservative state is anonymous.
                text, speakers = labeled
                speaker_verification = "anonymous"
            # `+timed` is detected from the rendered text (not re-checked from the
            # gate) so a soft-failed timed render can never mislabel the engine —
            # the marker is backfill's idempotency key. Order matters:
            # `_needs_rediarize` matches endswith("+diarized").
            timed = "+timed" if _is_timed_text(text) else ""
            if timestamps and not timed:
                log.warning(
                    "timed diarized rendering unavailable for %s; using timed plain transcript",
                    path.name,
                )
            else:
                return ExtractResult(
                    text=text,
                    media_type=media_type,
                    engine=f"{engine}{timed}+diarized",
                    speakers=speakers,
                    speaker_verification=speaker_verification,
                    asr=asr,
                )

    # Timed rendering (EVERMATTER_SEMANTIC_SEGMENTS, default OFF): one line per ASR
    # segment with a `[m:ss]` prefix — the substrate for semantic segmentation
    # and `transcript_match_at`. Soft-fail: any renderer error falls back to the
    # flat join below; gate unset is byte-identical to it.
    if timestamps or _semantic_segments_enabled():
        if timestamps and not seg_list:
            return ExtractResult(
                text="[0:00] (no speech detected)",
                media_type=media_type,
                engine=f"{engine}+timed",
                speaker_verification="unavailable" if diarize else None,
                asr=asr,
            )
        try:
            semantic_segments = _semantic_segments_module()
            timed_text = semantic_segments.render_timed_lines(
                [
                    (
                        float(getattr(seg, "start", 0.0) or 0.0),
                        float(getattr(seg, "end", 0.0) or 0.0),
                        seg.text,
                        None,
                    )
                    for seg in seg_list
                ]
            ).strip()
            if timed_text:
                return ExtractResult(
                    text=timed_text,
                    media_type=media_type,
                    engine=f"{engine}+timed",
                    speaker_verification="unavailable" if diarize else None,
                    asr=asr,
                )
            if timestamps:
                raise TimestampRenderingUnavailable(
                    "timed transcript rendering produced no output"
                )
        except Exception as exc:  # noqa: BLE001 — legacy rendering remains soft-fail
            if timestamps:
                if isinstance(exc, TimestampRenderingUnavailable):
                    raise
                raise TimestampRenderingUnavailable(
                    "timed transcript rendering failed"
                ) from exc
            log.warning("timed transcript rendering failed for %s; using flat text", path.name)

    text = " ".join(text for seg in seg_list if (text := seg.text.strip())).strip()
    return ExtractResult(
        text=text,
        media_type=media_type,
        engine=engine,
        speaker_verification="unavailable" if diarize else None,
        asr=asr,
    )


@dataclass
class _Heard:
    """A transcribed segment with the track that heard it; `label_transcript` reads `track` to name the turn.
    The language fields carry the segment's decoding-window tags through the dominance filter into the merged facts."""

    text: str
    start: float
    end: float
    track: str
    language: str | None = None
    language_probability: float | None = None
    compression_ratio: float | None = None
    #: `(track key, the engine's window id)`: each track numbers its windows from its own start,
    #: so the track is part of a window's identity and windows of two tracks never group.
    window: tuple[str, object] | None = None
    window_slices: object = None
    text_dropped: bool = False
    detected_language: str | None = None
    window_redecoded: bool = False
    window_loops: bool = False


def _diarize_track(path: Path, track: Track, sample_rate: int) -> list[tuple[float, float, str]] | None:
    """Diarise one track's own audio, or None where diarisation cannot run.

    Writing a track out decodes all of it, so nothing is written where no diarizer is installed.
    """
    if _diarizer_sidecar_python() is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="exomem-track-") as scratch:
            audio = Path(scratch) / "track.wav"
            speech_tracks.export_wav(path, track, audio, sample_rate)
            return _run_diarization(audio)
    except Exception:  # noqa: BLE001 - diarisation must never break extraction (Soft-Fail Degradation)
        log.warning("diarization failed for track %s of %s; its turns keep the track name", track.key, path.name, exc_info=True)
        return None


def _transcribe_tracks(
    path: Path,
    media_type: str,
    tracks: tuple[Track, ...],
    *,
    vault_root: Path | None,
    timestamps: bool,
    forced: str | None,
    source: str,
    mode_requested: str | None,
    multilingual: bool,
    diarize: bool,
    skipped: list[str],
) -> ExtractResult | None:
    """Transcribe each declared track on its own and merge the segments by start, named by track.

    A track keeps a segment only where it is the dominant source (`track_dominance`). Labels, where
    requested, come from diarising each track that is not declared single-voice within itself; where
    diarisation cannot run the turns still read their track names, and the result says that labels are unavailable.

    A declared track that the file does not have is skipped, and `skipped` and the result's facts say
    why. None when the file has no declared track, so that the caller reads the recording as one mix.
    Each track's progress record stays until the worker publishes the transcript: a stop before then
    transcribes no finished track again.
    """
    from . import media_models, track_dominance
    from .speaker_assignment import Turn, label_transcript

    data = speech_tracks.policy()
    rate = media_models.model_spec("speech")["sample_rate"]
    backend = get_transcriber()
    # Keyed by the audio each track reads: two tracks never read the same audio, whatever their names.
    heard: dict[str, list[_Heard]] = {}
    reports: list[AsrFacts] = []
    engine = ""
    read: list[Track] = []
    for track in tracks:
        report = AsrFacts()
        try:
            segments, engine = backend.transcribe(
                path, vault_root=vault_root, language=forced, multilingual=multilingual, report=report, track=track
            )
            heard[track.key] = [
                _Heard(
                    seg.text,
                    float(seg.start),
                    float(seg.end),
                    track.name,
                    language=getattr(seg, "language", None),
                    language_probability=getattr(seg, "language_probability", None),
                    compression_ratio=getattr(seg, "compression_ratio", None),
                    window=None if getattr(seg, "window", None) is None else (track.key, seg.window),
                    window_slices=getattr(seg, "window_slices", None),
                    text_dropped=bool(getattr(seg, "text_dropped", False)),
                    detected_language=getattr(seg, "detected_language", None),
                    window_redecoded=bool(getattr(seg, "window_redecoded", False)),
                    window_loops=bool(getattr(seg, "window_loops", False)),
                )
                for seg in segments
            ]
        except speech_tracks.TrackUnavailable as missing:
            log.warning("track %s of %s skipped: %s", track.key, path.name, missing)
            skipped.append(f"{track.name}: {missing}")
            continue
        read.append(track)
        reports.append(report)
    if not read:
        return None
    tracks = tuple(read)
    kept = heard
    if len(tracks) > 1:
        try:
            envelopes = {
                track.key: track_dominance.envelope(
                    speech_tracks.audio(path, track, rate, rate * 30), rate, data["energy_hop_seconds"]
                )
                for track in tracks
            }
            kept = track_dominance.keep_dominant(
                heard, envelopes, hop_seconds=data["energy_hop_seconds"], margin_db=data["dominance_margin_db"]
            )
        except Exception:  # noqa: BLE001 - a measurement that fails must keep every segment, never drop a speaker's words
            log.warning("track energy unreadable for %s; keeping every track's segments", path.name, exc_info=True)
    # The sort is stable, so segments that start together keep the order in which the tracks were declared.
    merged = sorted((segment for track in tracks for segment in kept[track.key]), key=lambda s: (s.start, s.end))
    turns: list[Turn] = []
    diarised = unavailable = False
    for track in tracks if diarize else ():
        if track.single_voice:
            continue
        found = _diarize_track(path, track, rate)
        if found:
            diarised = True
            turns.extend(Turn(start, end, label, track.name) for start, end, label in found)
        else:
            unavailable = True
    facts = _merged_facts(reports)
    facts.tracks_policy = data["revision"]
    facts.tracks_skipped = "; ".join(skipped) or None
    # The kept segments carry their windows' languages; shares, spans and flags merge over all tracks in time order.
    derive_language_facts(facts, merged)
    asr = _asr_facts(facts, forced, source, mode_requested)
    engine_label = f"{engine}+tracks"
    labelled = label_transcript(
        merged, turns, timed=timestamps or _semantic_segments_enabled(), require_timed=timestamps, description=path.name
    )
    verification = "unavailable" if unavailable else ("anonymous" if diarised else None)
    if labelled is None:
        text = "[0:00] (no speech detected)" if timestamps else ""
        return ExtractResult(
            text=text, media_type=media_type, engine=f"{engine_label}+timed" if timestamps else engine_label,
            speaker_verification=verification, asr=asr,
        )
    text, speakers = labelled
    timed = _is_timed_text(text)
    if timestamps and not timed:
        raise TimestampRenderingUnavailable("timed transcript rendering produced no output")
    marker = f"{engine_label}{'+timed' if timed else ''}{'+diarized' if diarised and not unavailable else ''}"
    return ExtractResult(
        text=text, media_type=media_type, engine=marker, speakers=speakers, speaker_verification=verification, asr=asr,
    )


def _merged_facts(reports: list[AsrFacts]) -> AsrFacts:
    """One engine report for the recording: the first track's decisions, with its speech and length counted over all tracks."""
    facts = AsrFacts(**reports[0].as_payload())
    for other in reports[1:]:
        if facts.language is None and other.language is not None:
            facts.language, facts.language_probability = other.language, other.language_probability
        if other.speech_seconds is not None:
            facts.speech_seconds = (facts.speech_seconds or 0.0) + other.speech_seconds
        if other.duration_seconds is not None:
            facts.duration_seconds = max(facts.duration_seconds or 0.0, other.duration_seconds)
        if facts.thresholds is None:
            facts.thresholds = other.thresholds
    return facts


def _asr_facts(
    report: AsrFacts, forced: str | None, source: str, mode_requested: str | None
) -> AsrFacts | None:
    """The engine's report plus where the language and the mode came from; None when the engine reported nothing."""
    if not report.reported:
        return None
    report.language_source = source
    report.language_requested = forced if source == LANGUAGE_REQUESTED else None
    report.language_mode_requested = mode_requested
    if source != LANGUAGE_DETECTED:
        report.language_probability = None  # a language that was asked for was not measured
        report.language = report.language or forced
        report.language_mode = LANGUAGE_MODE_SINGLE  # a forced code decodes in one language
    else:
        report.language_mode = report.language_mode or LANGUAGE_MODE_SINGLE
    return report


def _is_timed_text(text: str) -> bool:
    """True when the transcript's first line carries a `[m:ss]` marker."""
    first = text.split("\n", 1)[0] if text else ""
    m = _TIMED_LINE_RE.match(first)
    return bool(m and m.group(2) is not None)


# ---------------- optional: ASR speaker diarization (EVERMATTER_DIARIZE, default OFF) ----
#
# pyannote's who-spoke-when pipeline runs in an ISOLATED sidecar venv (`diarizer_sidecar`)
# as a subprocess, NOT in this process: the main service runs a custom torch-2.12+cu132 (Blackwell)
# build for whisper/CLIP/bge, which is fundamentally incompatible with the pyannote/torchaudio
# ecosystem (torchcodec native-lib load failure, torchaudio AudioMetaData / list_audio_backends
# removed in 2.11, speechbrain 1.x LazyModule, hf_hub use_auth_token removal). Those are VERSION
# walls, not GPU walls, so CPU torch alone doesn't fix them — the sidecar pins the canonical
# pyannote-3.1 stack (torch 2.2.2 / torchaudio 2.2.2 / speechbrain 0.5.16 / huggingface_hub 0.25)
# where pyannote is rock-solid. The sidecar returns anonymous turns as JSON; the named-attribution
# layer below (ECAPA voice profiles → cosine) runs HERE on the main venv, unchanged.


_FALSY_ENV = {"", "0", "false", "no", "off"}


def _env_flag(name: str) -> bool:
    """Truthy opt-in parse: unset, '', '0', 'false', 'no', 'off' (any case) → False.

    Opt-in flags gate behavior that must stay OFF unless deliberately enabled; a bare
    presence check would read `EVERMATTER_DIARIZE=0` as opted IN.
    """
    return os.environ.get(name, "").strip().lower() not in _FALSY_ENV


def _diarize_enabled() -> bool:
    """True only when EVERMATTER_DIARIZE is set truthy. OFF by default — diarization never
    changes existing extraction unless explicitly opted in."""
    return _env_flag("EVERMATTER_DIARIZE")


def _diarizer_sidecar_python() -> Path | None:
    """The diarization sidecar's interpreter, or None when unprovisioned (→ plain transcript)."""
    return diarizer_sidecar.python()


def _diarizer_worker_script() -> Path:
    return diarizer_sidecar.worker_script()


def _diarizer_timeout(path: Path) -> float:
    """Subprocess wall-clock budget, scaled by audio duration.

    CPU pyannote runs slower than real time and the FIRST call also downloads weights; a hung
    child blocks the single-threaded media worker, so we over-budget rather than kill a valid long
    job. `EVERMATTER_DIARIZE_TIMEOUT` (seconds) overrides. Floor covers the weight download + short
    clips; the duration scale handles long recordings.
    """
    override = os.environ.get("EVERMATTER_DIARIZE_TIMEOUT")
    if override:
        try:
            return float(override)
        except ValueError:
            pass
    duration = 0.0
    try:
        import av

        with av.open(str(path)) as container:
            if container.duration:  # AV_TIME_BASE microseconds
                duration = float(container.duration) / 1_000_000.0
    except Exception:  # noqa: BLE001 — can't probe → use the floor
        duration = 0.0
    return max(900.0, duration * 6.0)


def _is_nvidia_wheel_bin(p: str) -> bool:
    """True for a `…/nvidia/<pkg>/bin` dir — the cu12 wheel bins `_ensure_cuda_dll_path` prepends."""
    q = p.replace("\\", "/").lower().rstrip("/")
    return "/nvidia/" in q and q.endswith("/bin")


def _diarizer_child_env() -> dict[str, str]:
    """Env for the sidecar subprocess.

    Merge the parent env (a Windows child needs SystemRoot/PATH) and quiet HF. Device policy from
    `EVERMATTER_DIARIZE_DEVICE` (cpu | cuda | auto, default auto): `cpu` forces CUDA off; otherwise the
    GPU stays visible but the main venv's cu12 nvidia wheel bin dirs are stripped from PATH so they
    can't shadow the sidecar's bundled cu130 CUDA/cuDNN (the CLIP/cuDNN shadow class of bug).
    """
    env = {**os.environ, "HF_HUB_DISABLE_PROGRESS_BARS": "1"}
    pref = os.environ.get("EVERMATTER_DIARIZE_DEVICE")
    if pref is None or not pref.strip():
        # No explicit override → follow the compute mode: CPU unless performance, so a
        # normal/quiet box doesn't spin the diarizer up on the GPU mid-game. (The sidecar
        # is transient, so this is about not interrupting, not idle VRAM.)
        from . import accel

        pref = accel.cuda_if_performance()  # "cuda" | "cpu"
    else:
        pref = pref.strip().lower()
    if pref == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
        return env
    cleaned = [p for p in env.get("PATH", "").split(os.pathsep) if not _is_nvidia_wheel_bin(p)]
    env["PATH"] = os.pathsep.join(cleaned)
    return env


def _run_diarization(path: Path) -> list[tuple[float, float, str]] | None:
    """Run diarization in the isolated CPU-torch sidecar subprocess → `[(start, end, raw_label), …]`.

    Soft-fail: returns None on ANY failure (sidecar venv absent, spawn error, nonzero exit, timeout,
    or unparseable output) so `_transcribe` falls back to the plain transcript. Never raises. The
    subprocess inherits this process's env — so `HUGGINGFACE_TOKEN` / `EVERMATTER_DIARIZE_MODEL` flow
    through — with CUDA forced off and HF progress bars silenced. The result crosses the boundary as
    a JSON out-file (not stdout, which pyannote/lightning/tqdm can pollute).
    """
    py = _diarizer_sidecar_python()
    if py is None:
        log.warning(
            "EVERMATTER_DIARIZE is set but the diarizer sidecar venv is not provisioned "
            "(scripts/setup-diarizer.ps1); using plain transcript"
        )
        return None
    out_fd, out_name = tempfile.mkstemp(prefix="kb_diar_", suffix=".json")
    os.close(out_fd)
    out_path = Path(out_name)
    try:
        try:
            proc = subprocess.run(
                [str(py), str(_diarizer_worker_script()), str(path), str(out_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_diarizer_timeout(path),
                env=_diarizer_child_env(),
            )
        except subprocess.TimeoutExpired:
            log.warning("diarizer sidecar timed out for %s; using plain transcript", path.name)
            return None
        except Exception:  # noqa: BLE001 — spawn failure must soft-fail, not crash extraction
            log.warning(
                "diarizer sidecar spawn failed for %s; using plain transcript",
                path.name,
                exc_info=True,
            )
            return None
        if proc.returncode != 0:
            tail = ((proc.stderr or "").strip().splitlines() or [""])[-1]
            log.warning("diarizer sidecar exited %s for %s: %s", proc.returncode, path.name, tail)
            return None
        try:
            turns = json.loads(out_path.read_text(encoding="utf-8"))["turns"]
            return [(float(t["start"]), float(t["end"]), str(t["label"])) for t in turns]
        except Exception:  # noqa: BLE001 — missing/garbled output must soft-fail to plain ASR
            log.warning(
                "diarizer sidecar produced no parseable turns for %s; using plain transcript",
                path.name,
            )
            return None
    finally:
        try:
            out_path.unlink()
        except OSError:
            pass


def _resolve_named_labels(
    path: Path, turns: list[tuple[float, float, str]], vault_root: Path | None = None
) -> _ResolvedSpeakerLabels | None:
    """Resolve raw diarization labels → enrolled speaker names, or None to stay anonymous.

    Optional named-attribution layer over the anonymous turns (default-OFF, soft-fail). When
    ≥1 voice profile is enrolled AND voice embedding is available, each raw cluster's spans are
    ECAPA-embedded into a centroid and matched against the profiles by cosine
    (`speaker_attribution.attribute_clusters`). Returns labels plus explicit match provenance:
    a matched cluster gets the profile name and the rest get stable `Speaker A/B…` (by first
    onset). Returns None — falling through to today's anonymous output — when there are no
    profiles, the embedder is unavailable, or anything fails. Never raises.
    """
    try:
        from . import vault, voice_embed, voice_profiles
        from .speaker_attribution import attribute_clusters

        # Prefer the caller's vault (worker/backfill know it); env resolution is the
        # fallback for callers that don't — a CLI run with only --vault would otherwise
        # silently degrade to anonymous when EVERMATTER_VAULT_PATH isn't exported.
        resolved_vault = vault_root if vault_root is not None else vault.resolve_vault()
        store_path = voice_profiles.voice_profiles_path(resolved_vault)
        profiles = voice_profiles.load_profiles(store_path, vault_root=resolved_vault)
        if not profiles:
            return None  # nobody enrolled → anonymous, no embedding model loaded

        spans_by_label: dict[str, list[tuple[float, float]]] = {}
        first_onset: dict[str, float] = {}
        for t_start, t_end, raw in turns:
            spans_by_label.setdefault(raw, []).append((t_start, t_end))
            first_onset[raw] = min(first_onset.get(raw, float("inf")), t_start)

        # NOTE: embeds per cluster (each call decodes the file once). A load-once
        # embed_clusters() is a tracked follow-up — acceptable here since diarization is
        # opt-in and runs off the request path in the async media worker.
        centroids: dict[str, object] = {}
        for raw, spans in spans_by_label.items():
            vec = voice_embed.embed_spans(path, spans)
            if vec is None:
                return None  # embed soft-fail → wholly anonymous (never partially name)
            centroids[raw] = vec

        attributions = attribute_clusters(centroids, first_onset, profiles)
        return _ResolvedSpeakerLabels(
            labels={raw: attr.label for raw, attr in attributions.items()},
            profile_matched=any(attr.matched_profile is not None for attr in attributions.values()),
        )
    except Exception:  # noqa: BLE001 — attribution must never break extraction
        log.warning("named speaker attribution failed; using anonymous diarization", exc_info=True)
        return None


def _diarize(
    path: Path,
    seg_list: list,
    vault_root: Path | None = None,
    *,
    timestamps: bool = False,
) -> tuple[str, list[dict], str] | None:
    """Label ASR segments with speakers and render `[Speaker A]: …` (or `[<name>]: …`) turns.

    Maps each whisper segment to the diarization speaker whose turn overlaps it most, relabels
    raw `SPEAKER_00/01/…` to first-appearance `Speaker A/B/…`, and merges consecutive
    same-speaker segments into one turn. When voice profiles are enrolled and embedding succeeds
    (`_resolve_named_labels`), matched clusters render with the enrolled name instead; everything
    else (no profiles / soft-fail) is byte-identical to the anonymous output. Returns
    `(labeled_text, speakers, speaker_verification)` where `speakers` is the structured turn
    list and verification comes from resolver provenance, or None on soft-fail (no diarization
    output / no segments) so the caller uses the plain transcript.
    """
    turns = _run_diarization(path)
    if not turns or not seg_list:
        return None

    # Optional named layer: raw cluster label → enrolled name (or None → stay anonymous).
    resolved = _resolve_named_labels(path, turns, vault_root=vault_root)
    if isinstance(resolved, _ResolvedSpeakerLabels):
        resolved_labels = resolved.labels
        verification = "profile-matched" if resolved.profile_matched else "anonymous"
    else:
        # Compatibility for monkeypatched/private callers that return the historical
        # mapping. A non-empty resolver result explicitly means the named layer ran.
        resolved_labels = resolved
        verification = "profile-matched" if resolved else "anonymous"

    # Assignment, label naming and rendering live in one function, shared with attached results.
    from .speaker_assignment import Turn, label_transcript

    labelled = label_transcript(
        seg_list,
        [Turn(t_start, t_end, raw) for t_start, t_end, raw in turns],
        resolved_labels=resolved_labels,
        timed=timestamps or _semantic_segments_enabled(),
        require_timed=timestamps,
        description=path.name,
    )
    if labelled is None:
        return None
    labeled_text, merged = labelled
    return labeled_text, merged, verification


def _has_audio_stream(path: Path) -> bool:
    """True if the container has an audio stream. On any probing error, assume yes
    (let Whisper try) rather than wrongly skipping a transcribable file."""
    try:
        import av

        with av.open(str(path)) as container:
            return any(s.type == "audio" for s in container.streams)
    except Exception:  # noqa: BLE001 — can't probe → don't pre-empt Whisper
        return True


#: Standard install locations for the UB-Mannheim Windows package, which does
#: not put the binary on PATH.
TESSERACT_INSTALL_CANDIDATES: tuple[str, ...] = (
    "C:" + r"\Program Files\Tesseract-OCR\tesseract.exe",
    "C:" + r"\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)


def resolve_tesseract_cmd() -> str | None:
    """The Tesseract binary this install will actually use, or None.

    THE single discovery answer, shared with `doctor`. Doctor previously kept
    its own narrower set — `EVERMATTER_TESSERACT_CMD` plus PATH — so on a host with
    the UB-Mannheim package at its documented location it reported
    `tool.tesseract` FAIL while extraction would have found and used the binary.
    That made `scripts/upgrade.ps1 -Profile media` refuse a safe restart with
    the release already staged. A dependency the runtime will use must pass
    doctor, so the two cannot hold separate candidate sets.
    """
    explicit = (os.environ.get("EVERMATTER_TESSERACT_CMD") or "").strip()
    if explicit:
        return explicit
    found = shutil.which("tesseract")
    if found:
        return found
    return next((cand for cand in TESSERACT_INSTALL_CANDIDATES if Path(cand).is_file()), None)


def _save_png_for_ocr(image, target: Path, dpi: int | None = None) -> None:
    """Write a decoded Pillow image as PNG, as pytesseract did, so every Pillow-readable
    format reaches Tesseract in a form Leptonica reads. `dpi` records the resolution of a
    rasterized document page, which Tesseract reads from the file.

    Transparency is flattened onto white first, as pytesseract did: dropping the alpha
    channel alone turns dark text on a transparent background into a solid dark page.
    """
    from PIL import Image

    if image.mode == "P" and "transparency" in image.info:
        image = image.convert("RGBA")
    if "A" in image.getbands():
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image.convert("RGBA"), (0, 0), image.getchannel("A"))
        image = background
    elif image.mode not in ("1", "L", "RGB"):
        image = image.convert("RGB")
    image.save(target, format="PNG", **({"dpi": (dpi, dpi)} if dpi else {}))


def _ocr_png(source: Path, *, combined: bool = True) -> OcrReading:
    """OCR a PNG through the script-first router (`ocr_models`); `combined` allows the always-read pass."""
    from . import ocr_models

    cmd = resolve_tesseract_cmd()
    if cmd is None:
        raise ExtractionUnavailable("Tesseract binary not found")
    try:
        return ocr_models.read_image(cmd, source, combined=combined)
    except ocr_models.OcrUnavailable as e:
        raise ExtractionUnavailable(str(e)) from e


def _ocr_image(path: Path, *, scene_frame: bool = False) -> ExtractResult:
    from . import image_codecs, ocr_models, ocr_second_reader

    with tempfile.TemporaryDirectory(prefix="exomem-ocr-") as tmp:
        source = Path(tmp) / "page.png"
        try:
            image = image_codecs.open_image(path)
            # After the decoder, so a file's own missing codec is named first; a missing Pillow still waits.
            from PIL import ImageOps
        except ImportError as error:
            raise ExtractionUnavailable(str(error)) from error
        # Pillow's `with image` closes the file, not the decoded pixels, so `closing` does.
        # A phone photo stores its pixels sideways with an EXIF orientation; neither reader applies it,
        # so the picture is turned upright here, as `read_media` shows it. In place: a copy would hold two
        # decoded images in a child whose memory limit is sized for one.
        with closing(image) as img:
            ImageOps.exif_transpose(img, in_place=True)
            _save_png_for_ocr(img, source)
        # The decoded image is closed before Tesseract starts: each process has its own
        # VmData limit, so holding both would let one job take two budgets of the cell.
        reading = _ocr_png(source)
        # The second reader reads the PNG that Tesseract read, so it runs before the file goes.
        second = ocr_second_reader.read_again(
            reading, source, tesseract_cmd=resolve_tesseract_cmd(), scene_frame=scene_frame
        )
    # Words under the confidence floor stay in the sidecar, outside the text every search reads.
    text, low_confidence_text = reading.split(ocr_models.word_floor())
    engine = "tesseract"
    if second is not None:
        engine = second.engine
        if second.text is not None:
            # The second reader's text replaces the kept words; all of Tesseract's text leaves search.
            text, low_confidence_text = second.text, reading.text
    ocr = OcrFacts(
        confidence=reading.confidence, low_confidence_text=low_confidence_text, text_available=bool(text.strip())
    )
    return ExtractResult(
        text=text,
        media_type="image",
        engine=engine,
        ocr=ocr,
    )


def page_marker(number: int) -> str:
    """The line that opens page `number` in a PDF extraction, so a reader can cite the page a passage sits on."""
    return f"[page {number}]"


# nosemgrep: ep-word-search -- reads back the marker line `page_marker` writes, a format this module owns.
_PAGE_MARKER_LINE = re.compile(r"^\[page (\d+)\]\n", re.MULTILINE)


def leading_pages(text: str, count: int) -> tuple[str, ...]:
    """The text of pages 1 to `count` of a PDF extraction, read back from its `page_marker` lines.

    A page that held no text has no marker and reads as "". Text with no marker at all reads as page 1.
    """
    pages = [""] * count
    marks: list[re.Match[str]] = []
    for mark in _PAGE_MARKER_LINE.finditer(text):
        marks.append(mark)
        if int(mark.group(1)) > count:
            break
    if not marks:
        pages[0] = text.strip()
    for mark, following in zip(marks, [*marks[1:], None], strict=True):
        if 1 <= (number := int(mark.group(1))) <= count:
            pages[number - 1] = text[mark.end():following.start() if following else None].strip()
    return tuple(pages)


def _extract_pdf(path: Path) -> ExtractResult:
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise ExtractionUnavailable(f"pypdfium2 not installed: {e}") from e
    from . import media_engines, ocr_models

    warnings: list[str] = []
    parts: list[str] = []
    ocr_pages = 0
    scanned_pages = 0
    refused_pages: list[int] = []
    unread_pages: list[int] = []
    no_engine: ExtractionUnavailable | None = None
    # PDFium answers a failed allocation of its own by aborting the process, which the media worker
    # reads from the child's exit (`MediaWorker._record_allocation_abort`). The allocation that fails
    # in Python's buffers, a page raster too large for the child's limit, raises `MemoryError`, which
    # propagates to the worker as a memory stop.
    try:
        doc = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as refusal:
        # A password or an unsupported security handler is encryption, which pypdf cannot lift; every other
        # refusal to open the file is damage, which pypdf may still repair.
        if refusal.err_code in (pdfium.raw.FPDF_ERR_PASSWORD, pdfium.raw.FPDF_ERR_SECURITY):
            raise
        return _extract_damaged_pdf(path, refusal)
    with doc:
        for number in range(1, len(doc) + 1):
            page = doc[number - 1]
            try:
                page_text = pdf_page_text(page)
                if not has_text_layer(page_text):
                    # Scanned/image-only page → rasterize and OCR it.
                    scanned_pages += 1
                    try:
                        ocr_text = _ocr_pdf_page(page)
                    except ocr_models.OcrFailed:
                        # Tesseract refused this page's image for a reason other than memory: the page
                        # is damaged, so it stays unread and the rest of the document completes.
                        refused_pages.append(number)
                        ocr_text = ""
                    except ExtractionUnavailable as missing:
                        # No OCR engine can read the page (no Tesseract binary, say): it stays unread, as it
                        # does when OCR is switched off, and the pages with a text layer are still stored.
                        unread_pages.append(number)
                        no_engine = no_engine or missing
                        ocr_text = ""
                    if ocr_text:
                        page_text = ocr_text
                        ocr_pages += 1
            finally:
                page.close()
            if page_text:
                parts.append(f"{page_marker(number)}\n{page_text}")
    if not parts and scanned_pages and not media_engines.stage_enabled("image"):
        # Completing now would store "no text" for good; waiting lets enabling OCR read it.
        raise EngineDisabled(media_engines.OCR, "the PDF has no text layer and OCR is switched off")
    if not parts and no_engine is not None:
        # The same wait as for a switched-off engine: no page was read, and installing OCR reads them.
        raise no_engine
    if ocr_pages:
        warnings.append(f"{ocr_pages} scanned page(s) recovered via OCR")
    if unread_pages:
        warnings.append(f"OCR is unavailable for scanned page(s) {', '.join(map(str, unread_pages))}; they are not in the text")
    if refused_pages:
        warnings.append(f"OCR refused scanned page(s) {', '.join(map(str, refused_pages))}; they are not in the text")
    engine = "pdfium+tesseract" if ocr_pages else "pdfium"
    return ExtractResult(text="\n\n".join(parts).strip(), media_type="pdf", engine=engine, warnings=warnings)


def _extract_damaged_pdf(path: Path, refusal: Exception) -> ExtractResult:
    """The text layer of a PDF that PDFium refused to open, as far as pypdf can repair the file.

    Pages lost to the damage and scanned pages are missing, and the warnings say so. A file pypdf cannot
    read either, or one that yields no text, fails with PDFium's refusal, as it did before this repair.
    """
    try:
        texts = list(damaged_pdf_page_texts(path))
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - pypdf fails on a file it cannot repair in many ways; PDFium's refusal is the one reported
        raise refusal from None
    parts = [f"{page_marker(number)}\n{text}" for number, text in enumerate(texts, 1) if text]
    if not parts:
        # Completing now would store "no text" for good, for a file whose pages were never read.
        raise refusal
    warnings = [
        f"damaged PDF repaired by pypdf: text read from {len(parts)} page(s); pages lost to the damage are "
        "missing, and page numbers count only the pages that could be read"
    ]
    if len(parts) < len(texts):
        warnings.append(f"{len(texts) - len(parts)} page(s) have no text layer and are not OCR'd in a damaged PDF")
    return ExtractResult(text="\n\n".join(parts).strip(), media_type="pdf", engine="pypdf", warnings=warnings)


def _extract_document(path: Path, media_type: str) -> ExtractResult:
    """docx/xlsx/pptx/html → markdown via MarkItDown (Microsoft, MIT; office libs bundled).

    Runs fully local — plugins disabled, no cloud/LLM. PDF deliberately does NOT route
    here: markitdown's PDF path is weaker than PDFium + our scanned-page OCR fallback.
    """
    try:
        from markitdown import FileConversionException, MarkItDown, MissingDependencyException
    except ImportError as e:
        raise ExtractionUnavailable(f"markitdown not installed: {e}") from e
    try:
        result = MarkItDown(enable_plugins=False).convert(str(path))
    except FileConversionException as e:
        # MarkItDown wraps every converter's exception, even a MemoryError under the
        # child's data limit, and records each one's type in `attempts`.
        attempts = _markitdown_attempts(e)
        if any(issubclass(kind, MemoryError) for kind, _error in attempts):
            raise MediaMemoryExhausted(f"markitdown: {e}") from e
        missing = [error for kind, error in attempts if issubclass(kind, MissingDependencyException)]
        if missing:
            raise ExtractionUnavailable(f"markitdown cannot read {media_type}: {e}") from (missing[0] or e)
        # Any other error is about this file: the worker records it as a failed
        # artifact, so a malformed document is not retried as if its engine were missing.
        raise
    text = (getattr(result, "text_content", "") or "").strip()
    return ExtractResult(text=text, media_type=media_type, engine="markitdown")


def _missing_module(error: BaseException) -> str | None:
    """The top-level package of the first named failed import down `error`'s cause chain.

    Follows `__cause__` where set, else `__context__` unless suppressed. A cut to
    the top-level name keeps `find_spec` from importing a parent package.
    """
    seen: set[int] = set()
    node: BaseException | None = error
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, ImportError) and node.name:
            return node.name.partition(".")[0]
        if node.__cause__ is not None:
            node = node.__cause__
        elif node.__suppress_context__:
            node = None
        else:
            node = node.__context__
    return None


def _markitdown_attempts(error: BaseException) -> list[tuple[type[BaseException], BaseException | None]]:
    """(type, exception) pairs inside a MarkItDown FileConversionException, nested ones included."""
    found: list[tuple[type[BaseException], BaseException | None]] = []
    for attempt in getattr(error, "attempts", None) or ():
        exc_info = getattr(attempt, "exc_info", None)
        if not exc_info or exc_info[0] is None:
            continue
        found.append((exc_info[0], exc_info[1]))
        if exc_info[1] is not None and getattr(exc_info[1], "attempts", None):
            found.extend(_markitdown_attempts(exc_info[1]))
    return found


def _extract_opendocument(path: Path, media_type: str) -> ExtractResult:
    """odt/ods/odp → text via odfdo (Apache-2.0), one line per paragraph or cell."""
    try:
        from odfdo import Document
    except ImportError as e:
        raise ExtractionUnavailable(f"odfdo not installed: {e}") from e
    text = (Document(path).body.text_recursive or "").strip()
    return ExtractResult(text=text, media_type=media_type, engine="odfdo")


def _extract_rtf(path: Path, media_type: str) -> ExtractResult:
    """RTF → plain text via striprtf (BSD-3-Clause)."""
    try:
        from striprtf.striprtf import rtf_to_text
    except ImportError as e:
        raise ExtractionUnavailable(f"striprtf not installed: {e}") from e
    raw = decode_plain_text(path.read_bytes()).text
    text = rtf_to_text(raw, errors="replace").strip()
    return ExtractResult(text=text, media_type=media_type, engine="striprtf")


# The byte-order marks the Unicode standard fixes, each with the codec that reads it. UTF-32 LE
# comes before UTF-16 LE because its mark begins with the UTF-16 LE mark.
_BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# charset-normalizer scores a guess as 1 minus the share of the text that reads as mess. A probe
# found 1.0 for most correct guesses and 0.82-0.90 for wrong ones on mixed Western text.
_DETECTION_CONFIDENCE = 0.9
# Under this many bytes a file gives the detector too little to tell encodings apart: a probe read a
# 10-byte Latin-1 phrase as UTF-16 and lost its ASCII words. Such a file reads as UTF-8 with replacements.
_DETECTION_MIN_BYTES = 32
# The detector reads a window this long only: its cost grows with the input, and a probe took ten
# seconds and a quarter of a gigabyte on a 30 MB log. The window already shows the file's encoding.
_DETECTION_WINDOW_BYTES = 64 * 1024
# Without a byte-order mark the detector can read any even-length bytes as UTF-16 or UTF-32, and
# those readings turn ASCII words into CJK characters. Only a mark names those codecs.
_UNMARKED_EXCLUDED = ["utf_16", "utf_16_be", "utf_16_le", "utf_32", "utf_32_be", "utf_32_le"]
# Windows-1252 is the Encoding Standard's default for legacy Western text, and it wins whenever it
# reaches the bound. The library's own ranking read Latin-1 French, Swedish and Portuguese as
# Windows-1250 or Mac Latin-2, which turns an acute "e" into a "c" with a caron or a "t" with one.
_LEGACY_WESTERN_ENCODING = "cp1252"
_ASCII_BYTES = bytes(range(0x80))
_TRAIL_BYTES = bytes(range(0x40, 0x100))


@dataclass(frozen=True)
class DecodedText:
    text: str
    encoding: str  # the Python codec name that read it


def decode_plain_text(data: bytes) -> DecodedText:
    """The text of a plain-text file's bytes, and the encoding that read it.

    A byte-order mark names the codec. Without one, UTF-8 reads it when its valid multi-byte
    sequences are at least as many as its invalid bytes, then a confident charset-normalizer
    guess, and last UTF-8 with replacement characters. Every line ending reads as one newline,
    as `Path.read_text` reads it.
    """
    text, encoding = _decode_by_evidence(data)
    return DecodedText(text.replace("\r\n", "\n").replace("\r", "\n"), encoding)


def _decode_by_evidence(data: bytes) -> tuple[str, str]:
    for mark, codec in _BYTE_ORDER_MARKS:
        if data.startswith(mark):
            # The mark names the codec; a cut-off last character becomes one replacement character.
            return data.decode(codec, errors="replace"), codec
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    replaced = data.decode("utf-8", errors="replace")
    if _mostly_utf8(data, replaced):
        return replaced, "utf-8"
    guess = _confident_guess(data) if len(data) >= _DETECTION_MIN_BYTES else None
    if guess is not None:
        return data.decode(guess, errors="replace"), guess
    return replaced, "utf-8"


def _mostly_utf8(data: bytes, replaced: str) -> bool:
    """Whether `replaced`, the UTF-8 reading of `data` with replacement characters, comes from UTF-8
    with a few stray bytes: it holds at least as many valid multi-byte characters as replacement
    characters. A stray byte inside a character makes two replacement characters of it, so a tie
    still means UTF-8. Pure ASCII counts, because it is valid UTF-8."""
    invalid = replaced.count("\ufffd")
    if not invalid:
        return True
    ascii_count = len(data) - len(data.translate(None, bytes(range(0x80))))
    multibyte = len(replaced) - ascii_count - invalid
    return multibyte >= invalid


def _confident_guess(data: bytes) -> str | None:
    from charset_normalizer import from_bytes

    matches = from_bytes(_detection_window(data), cp_exclusion=_UNMARKED_EXCLUDED)
    accepted = [
        m for m in matches
        if 1.0 - m.chaos >= _DETECTION_CONFIDENCE and _keeps_ascii(m.encoding)
    ]
    # The library groups codecs that read the sample to the same text and names only the first
    # of them, so Windows-1252 can stand behind Code Page 775 for German text.
    if any(_LEGACY_WESTERN_ENCODING in (m.encoding, *m.could_be_from_charset) for m in accepted):
        return _LEGACY_WESTERN_ENCODING
    return accepted[0].encoding if accepted else None


@functools.cache
def _keeps_ascii(codec: str) -> bool:
    """Whether `codec` reads printable ASCII as itself. A file that is not UTF-8 is still mostly
    ASCII words; a probe read a short Latin-1 note as EBCDIC and lost every one of them."""
    printable = bytes(range(0x20, 0x7F))
    try:
        return printable.decode(codec) == printable.decode("ascii")
    except (UnicodeDecodeError, LookupError):
        return False


def _detection_window(data: bytes) -> bytes:
    """The bytes the detector reads: whole characters only, from the line of the first non-ASCII byte.

    Leading ASCII lines say nothing about the encoding. A byte below 0x40 is never the second
    byte of a character in Shift-JIS, GBK, Big5 or EUC-KR, so a window that starts at the first
    non-ASCII byte or after a line feed, and ends after such a byte, never cuts a character.
    """
    first = len(data) - len(data.lstrip(_ASCII_BYTES))
    line_feed = data.rfind(b"\n", 0, first)
    start = line_feed + 1 if line_feed >= 0 else first
    window = data[start : start + _DETECTION_WINDOW_BYTES]
    if start + len(window) < len(data):
        whole = window.rstrip(_TRAIL_BYTES)
        if whole:
            window = whole
    return window


#: SubRip's own formatting tags, a closed set. Anything else in angle brackets is what a person wrote.
# nosemgrep: ep-regex-over-markup -- SubRip is plain text with five flat tags and no markup grammar; a parser would drop the rest.
_SUBRIP_STYLE = re.compile(r"</?(?:b|i|u|s|font)(?:\s[^<>]*)?>", re.IGNORECASE)


def _subtitle_lines(text: str, suffix: str) -> str | None:
    """The cues of a SubRip or WebVTT file as timed lines, or None when the reader skipped any of its text."""
    import webvtt

    subrip = suffix == ".srt"
    try:
        # The reader turns a SubRip colour into a WebVTT tag, so the formatting goes before it reads.
        track = webvtt.from_buffer(
            io.StringIO(_SUBRIP_STYLE.sub("", text) if subrip else text), format="srt" if subrip else "vtt"
        )
    except webvtt.errors.MalformedFileError:
        return None
    if track.parse_issues:
        return None
    segments: list[tuple[float, float, str, str | None]] = []
    for cue in track.captions:
        times = cue.start_in_milliseconds / 1000, cue.end_in_milliseconds / 1000
        if subrip:
            segments.append((*times, " ".join(cue.raw_text.split()), None))
            continue
        # One cue can hold several voices. WebVTT escapes `<` in text, so `<v` always starts one.
        for spoken in cue.raw_text.replace("<v", "\0<v").replace("</v>", "\0").split("\0"):
            span = webvtt.Caption(cue.start, cue.end, spoken)
            segments.append((
                *times, " ".join(html.unescape(span.text).split()), html.unescape(span.voice or "") or None,
            ))
    semantic_segments = _semantic_segments_module()
    return semantic_segments.render_timed_lines(semantic_segments.without_held_lines(segments)) or None


def _extract_textfile(path: Path) -> ExtractResult:
    """Plain-text files, in the encoding their bytes show. The engine names a non-UTF-8 one."""
    decoded = decode_plain_text(path.read_bytes())
    engine = "text" if decoded.encoding == "utf-8" else f"text:{decoded.encoding}"
    return ExtractResult(text=decoded.text.strip(), media_type="text", engine=engine)


def _extract_subtitles(path: Path) -> ExtractResult:
    """A subtitle file as the timed lines that transcribed speech has.

    One that its reader cannot read whole keeps its full text as written, so no words are lost,
    and its engine is the plain-text one.
    """
    as_text = _extract_textfile(path)
    timed = _subtitle_lines(as_text.text, path.suffix.lower())
    if timed is None:
        return replace(as_text, media_type="subtitles")
    return ExtractResult(text=timed, media_type="subtitles", engine="subtitles")


def _extract_eml(path: Path) -> ExtractResult:
    """.eml → key headers + the plain body, or the HTML body as text, through the renderer that mailbox import shares."""
    import email
    from email import policy

    from . import mail_text

    msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    return ExtractResult(text=mail_text.message_text(msg), media_type="email", engine="email")


_ICS_FIELDS = ("SUMMARY", "DESCRIPTION", "LOCATION", "DTSTART", "DTEND", "ORGANIZER", "ATTENDEE")


def _extract_ics(path: Path) -> ExtractResult:
    """.ics → human-meaningful VEVENT fields. Minimal native parse (RFC 5545 line
    unfolding); no `icalendar` dependency for what is a low-volume format."""
    raw = decode_plain_text(path.read_bytes()).text
    unfolded = re.sub(r"\r?\n[ \t]", "", raw)  # join folded continuation lines
    lines: list[str] = []
    for line in unfolded.splitlines():
        name = line.split(":", 1)[0].split(";", 1)[0].upper()
        if name in _ICS_FIELDS and ":" in line:
            lines.append(f"{name}: {line.split(':', 1)[1]}")
    return ExtractResult(text="\n".join(lines).strip(), media_type="calendar", engine="ics")


#: The resolution at which a scanned PDF page is rasterized for OCR.
_PDF_OCR_DPI = 200
_PDF_POINTS_PER_INCH = 72


@contextmanager
def _render_pdf_page(page):
    """The page as a grayscale Pillow image at `_PDF_OCR_DPI`, valid inside the block only.

    PDFium draws on an opaque white page, so no alpha flattening is needed. A gray bitmap is one byte a
    pixel and Pillow shares its buffer. An RGB bitmap is three bytes a pixel, and Pillow stores RGB at
    four, so its copy raised the peak to seven. Choosing the format, not PDFium's grayscale flag, also
    spares the converted copy of an embedded scan that the flag makes PDFium hold.

    The block releases the raster. pypdfium2 allocates the buffer in Python, so it lives until the
    image and the bitmap wrapper are both gone, and `bitmap.close()` frees only PDFium's handle. Pillow's
    `with image` does not release a raster, so `closing` does. The image closes before the bitmap, which
    is also the safe order for a bitmap whose buffer PDFium owns.
    """
    import pypdfium2 as pdfium

    bitmap = page.render(
        scale=_PDF_OCR_DPI / _PDF_POINTS_PER_INCH, force_bitmap_format=pdfium.raw.FPDFBitmap_Gray
    )
    try:
        with closing(bitmap.to_pil()) as image:
            yield image
    finally:
        bitmap.close()


def _ocr_pdf_page(page) -> str:
    """Rasterize a PDF page to an image and OCR it.

    A deployment whose OCR engine is switched off reads only the text layer, so it gets "". A render or
    OCR failure propagates, so that a page lost to a resource failure ends the extraction as a memory
    stop or a failure and never as a stored extraction that lacks the page. `_extract_pdf` alone
    skips a page that Tesseract refuses as damaged (`OcrFailed`).
    """
    from . import media_engines

    if not media_engines.stage_enabled("image"):
        return ""
    with tempfile.TemporaryDirectory(prefix="exomem-ocr-") as tmp:
        source = Path(tmp) / "page.png"
        with _render_pdf_page(page) as image:
            _save_png_for_ocr(image, source, dpi=_PDF_OCR_DPI)
        # Closing the page frees the decoded scan that PDFium caches on it; the caller's own
        # close is then a no-op. The raster and the scan are released before Tesseract starts:
        # each process has its own VmData limit, so holding them would let one job take two
        # budgets of the cell.
        page.close()
        # PDF page text keeps no confidence floor, so the always-read pass, measured with the floor
        # on pictures, stays off here: a scanned page keeps routing by its detected script.
        return _ocr_png(source, combined=False).text
