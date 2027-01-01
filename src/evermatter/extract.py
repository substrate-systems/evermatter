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

import codecs
import contextvars
import functools
import html
import io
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
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from . import (
    asr_runtime,
    capture_metadata,
    diarizer_sidecar,
    language_runs,
    media_open,
    mode,
    page_text,
    runtime_resources,
    speech_tracks,
)
from .asr_facts import (
    DECODING_BATCHED,
    DECODING_OUT_OF_MEMORY,
    DECODING_SEQUENTIAL,
    DECODING_TOKEN_CHECK,
    LANGUAGE_CONFIGURED,
    LANGUAGE_DETECTED,
    LANGUAGE_MODE_MULTILINGUAL,
    LANGUAGE_MODE_SINGLE,
    LANGUAGE_REQUESTED,
    AsrFacts,
)
from .capture_metadata import CaptureFacts
from .env_compat import no_dotenv_autoload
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
from .ocr_facts import (
    LARGER_LIMIT,
    LIMIT,
    PAGE_NOTICE,
    OcrFacts,
    OcrWords,
    incomplete_engine,
    with_incomplete_notice,
    without_notices,
)
from .speech_tracks import Track

if TYPE_CHECKING:
    from .ocr_models import OcrReading, ReadingStart

log = logging.getLogger(__name__)

_TIMED_LINE_RE = re.compile(
    r"^\[(?:(\d+):)?(\d{1,2}):(\d{2})\](?:\s\[([^\]\n]+)\]:)?\s?(.*)$"
)


def _semantic_segments_enabled() -> bool:
    return _semantic_segments_module().semantic_segments_enabled()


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
#: What the one timed line of a recording says in which nobody speaks.
NO_SPEECH_DETECTED = "(no speech detected)"

#: What a transcript holds, at its time, for detected speech that the speech engine gave no sure text for.
#: It is one segment like any other, so every reader of timed lines takes it.
UNREAD_SPEECH = "(part not transcribed)"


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
    # True when the speech engine heard no speech at all: there was nothing to label, so the missing
    # `+diarized` marker does not say that diarization is unavailable.
    no_speech: bool = False
    # Why speaker labels that were asked for are missing from `text`, such as the diarizer's own error.
    # None when the text carries them, when none were asked for and when no speech was heard.
    diarization_error: str | None = None
    # The voice prints this recording stores, as `voice_prints.Candidate` payloads: a list, maybe empty, when
    # prints are on and the recording was diarized; None when no print was considered, which keeps its old prints.
    voice_prints: list[dict] | None = None

    @property
    def sidecar_text(self) -> str:
        """What the sidecar's `## Extracted text` holds for this result.

        An empty extraction takes a placeholder, so that it is not read as unfinished. When OCR read
        words and every one fell under the floor, the section that holds them is the record, and the
        text stays empty. An incomplete reading of a picture opens with the sentence that says so.
        """
        text = self.text.strip()
        if self.ocr is not None and self.ocr.incomplete:
            from . import ocr_models

            return with_incomplete_notice(text, self.ocr.incomplete, listed=ocr_models.reads_with_a_list())
        if text or (self.ocr is not None and self.ocr.low_confidence_text):
            return text
        return NO_TEXT_DETECTED


class ExtractionUnavailable(Exception):
    """No engine is installed/importable for this media type (soft-fail signal)."""

    @property
    def missing_module(self) -> str | None:
        """The top-level module whose import failed anywhere in the cause chain, else None."""
        return _missing_module(self)


class ModelNameRefused(ExtractionUnavailable):
    """The working directory holds an entry with the speech model's name, so no engine got it."""


def _require_hub_name(model_name: str) -> str:
    """`model_cache.require_hub_name`, with a refusal that a media job reports as unavailable."""
    from . import model_cache

    try:
        return model_cache.require_hub_name(model_name)
    except model_cache.ModelNameShadowed as refusal:
        raise ModelNameRefused(str(refusal)) from refusal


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


class DiarizationUnavailable(Exception):
    """The diarizer gave no speaker turns; the message says why, for the job that asked for labels."""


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
    #: Why no cluster could be compared with the enrolled profiles; None when the comparison ran.
    unavailable: str | None = None
    #: Names of single turns of clusters that stayed anonymous, by index into the diarization turns.
    turn_labels: dict[int, str] = field(default_factory=dict)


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
    multilingual: bool = False,
    diarize: bool | None = None,
    tracks: object = None,
    scene_frame: bool = False,
    reading_start: ReadingStart | None = None,
) -> ExtractResult:
    """Extract text from a media file. Raises ExtractionUnavailable if no engine fits/installed.

    `vault_root` (optional) tells named-speaker attribution which vault's voice-profile
    store to match against; without it attribution falls back to env resolution
    (`EVERMATTER_VAULT_PATH`), which the CLI does not populate from `--vault`.

    `language` is a code the caller asks the speech engine to use, or a declared set's codes separated by
    commas as a job stores them (each long stretch is then read in its own language), and `multilingual`
    asks it to detect the language per decoding window instead; only audio and video read either, and a
    caller gives at most one.

    `diarize` requests or skips speaker labeling for this audio or video item. An omitted
    choice uses the deployment default.

    `tracks` declares the recording's separate microphones, a list of `{name, stream, channel,
    single_voice}` (`speech_tracks.declaration`). Without it, published fields that the speech
    data maps to a microphone decide; the shipped data maps none, so the file is read as one mix
    from its first audio stream.

    `reading_start` says how the OCR of a picture or a PDF starts and how much time it has
    (`ocr_models.ReadingStart`). A file that no pass could read within its limits raises `ocr_models.OcrStopped`.
    """
    p = Path(path)
    mt = media_type or media_type_for(p)
    if mt in ("audio", "video"):
        options: dict[str, object] = {"timestamps": True} if timestamps else {}
        if language is not None:
            options["language"] = language
        if multilingual:
            options["multilingual"] = True
        if diarize is not None:
            options["diarize"] = diarize
        if tracks is not None:
            options["tracks"] = tracks
        result = _transcribe(p, mt, vault_root=vault_root, **options)
        if mt == "video":
            result.capture = capture_metadata.read(p, mt)
        return result
    reading = {} if reading_start is None else {"start": reading_start}
    if mt == "image":
        result = _ocr_image(p, scene_frame=scene_frame, **reading)
        result.capture = capture_metadata.read(p, mt)
        return result
    if mt == "pdf":
        return _extract_pdf(p, **reading)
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
#: The free GPU memory, in MiB, that the probe read before `_WHISPER` was loaded; None on the CPU or unread.
_WHISPER_FREE_MIB: int | None = None
#: How the media child runs the current job's speech stages after it ran out of GPU memory
#: (`asr_runtime.after_out_of_memory`); None runs them as the policy says.
_SPEECH_POSTURE: contextvars.ContextVar[str | None] = contextvars.ContextVar("speech_posture", default=None)


@contextmanager
def speech_posture(posture: str | None):
    """Run the speech stages inside the block under `posture` (`asr_runtime.UNBATCHED` or `ON_CPU`)."""
    token = _SPEECH_POSTURE.set(posture)
    try:
        yield
    finally:
        _SPEECH_POSTURE.reset(token)


def retried_unbatched(run: Callable[[], Any]) -> Any:
    """`run`, and once more without batches when it ran out of GPU memory.

    For a run in this process, which has no fresh media child that could take the recording over.
    """
    try:
        return run()
    except asr_runtime.ASROutOfMemory as exc:
        log.warning("speech ran out of GPU memory in this process; reading it again without batches: %s", exc)
    with speech_posture(asr_runtime.UNBATCHED):
        return run()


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


def held_free_mib() -> int | None:
    """What the probe read before this process loaded the GPU speech model it holds; None without one."""
    return _WHISPER_FREE_MIB if _WHISPER is not None else None


def _get_whisper():
    global _WHISPER, _WHISPER_FREE_MIB
    on_cpu = _SPEECH_POSTURE.get() == asr_runtime.ON_CPU
    with runtime_resources.model_execution():
        if _WHISPER is not None and not (on_cpu and _runs_on_cuda(_WHISPER)):
            return _WHISPER
        # Serialize the load so a prewarm thread and a real job can't double-load the model
        # (two ~3 GB WhisperModels briefly in VRAM). Double-checked: skip the lock once warm.
        with _WHISPER_LOCK:
            if _WHISPER is not None and not (on_cpu and _runs_on_cuda(_WHISPER)):
                return _WHISPER
            _require_hub_name(WHISPER_MODEL)
            # A job moved to the CPU replaces a GPU model; the media child ends after that job.
            _WHISPER = _WHISPER_FREE_MIB = None
            selection = asr_runtime.select_asr_runtime()
            if on_cpu:
                selection = asr_runtime.on_cpu(selection)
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
                    _require_hub_name(WHISPER_MODEL),
                    device=chosen.device,
                    compute_type=chosen.compute_type,
                    cpu_threads=runtime_resources.resolve_policy().cpu_threads,
                    num_workers=1,
                )

            try:
                try:
                    _WHISPER = load(selection)
                    _WHISPER_FREE_MIB = selection.probe.free_mib if selection.device == "cuda" else None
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
        languages: tuple[str, ...] = (),
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        """Transcribe `path` → ``(segments, engine_label)``.

        ``vault_root`` lets a backend that resumes keep this input's progress in
        the vault's state directory; other backends ignore it. ``language`` is a code
        to force instead of detecting one. ``multilingual`` detects the language per
        decoding window, and a backend that cannot raises `MultilingualUnsupported`.
        ``languages`` is a declared set of two or more codes that limits that detection to
        its own languages; it always comes with ``multilingual``, and the same refusal applies.
        ``report`` receives what the engine decided once the segments have been read.
        ``track`` reads that audio stream or channel alone; only a recording with declared tracks
        passes it, and without it the backend reads the first audio stream as one mix.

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


class _TokenCheckFailed(RuntimeError):
    """The batched pipeline's tokens do not show where the model left a window open, so it cannot read on."""


def _resuming_pipeline(model, max_passes: int):
    """faster-whisper's batched pipeline, which also reads on where the model asks for it.

    The model ends a window in two ways. It closes the window, which says that no speech follows, or it
    leaves the window open, which asks for another read from its last finished line. The library's
    sequential decoder does that read; its batched pipeline drops the request, and the words are lost.
    A closed window is never read again: asked about silence, the model writes stock phrases.
    Speech that gives no sure text carries `UNREAD_SPEECH` at its time.
    """
    import numpy as np
    from faster_whisper import BatchedInferencePipeline
    from faster_whisper.vad import VadOptions

    class Resuming(BatchedInferencePipeline):
        def generate_segment_batched(self, features, tokenizer, options):
            encoded, self._answers = super().generate_segment_batched(features, tokenizer, options)
            return encoded, self._answers

        def forward(self, features, tokenizer, windows, options):
            # The voice-activity detection keeps this much audio after speech, so a shorter open end holds no word.
            padding = VadOptions().speech_pad_ms / 1000
            transcript: list[list[dict]] = [[] for _ in windows]
            reads = list(zip(transcript, windows, features, strict=True))
            for reread in range(max_passes):
                windows = [window for _lines, window, _mel in reads]
                heard = super().forward(np.stack([mel for *_, mel in reads]), tokenizer, windows, options)
                again = []
                for (lines, window, mel), found, answer in zip(reads, heard, self._answers, strict=True):
                    start, end = window["offset"], window["offset"] + window["duration"]
                    unread = {**found[-1], "text": UNREAD_SPEECH, "start": start, "end": end, "tokens": []}
                    # A wrong doubt about a second read costs a mark and a wrong trust costs an invented line, so the
                    # engine's silence threshold decides alone here, without the confidence that it also asks for.
                    doubted = reread and answer["no_speech_prob"] > options.no_speech_threshold
                    if doubted or not any(line["text"].strip() for line in found):
                        lines.append(unread)
                        continue
                    lines.extend(found)
                    stop = found[-1]["end"]
                    # The library leaves out what the model wrote after its last finished line, so a token left out
                    # is the only sign of an open window that its public methods give.
                    kept = [token for line in found for token in line["tokens"]]
                    if kept != answer["tokens"][: len(kept)]:
                        raise _TokenCheckFailed("faster-whisper changed its tokens, so an open window cannot be told from a closed one")
                    if len(kept) == len(answer["tokens"]) or end - stop <= padding:
                        continue
                    if reread == max_passes - 1 or stop <= start:
                        lines.append({**unread, "start": stop})
                        continue
                    frames = round((stop - start) * self.model.frames_per_second)
                    rest = np.pad(mel[..., frames:], [(0, 0)] * (mel.ndim - 1) + [(0, frames)])
                    again.append((lines, {"offset": stop, "duration": end - stop}, rest))
                reads = again
                if not reads:
                    break
            return transcript

    return Resuming(model)


def _start_decoding(
    model,
    policy: dict,
    audio,
    *,
    language: str | None,
    multilingual: bool,
    clips: list[tuple[float, float]] | None = None,
    unbatched: bool = False,
):
    """Run one decode under the policy: `(segments, info, decoding path, decoding reason)`.

    The path is batched windows on CUDA and one window after another on CPU. A job that ran a media
    child out of GPU memory decodes `unbatched` (reason `out-of-memory`); this decode never falls back by
    itself after a failed allocation, since its device context is suspect: a fresh child takes the job over, or
    `retried_unbatched` where the caller has none. When the batched tokens fail the
    check that reading on needs, the decode runs again sequentially (reason `token-check`), because the
    plain batched pipeline would drop the rest of each open window.

    The batched pipeline ignores `condition_on_previous_text` and `hallucination_silence_threshold`,
    so its options (`batched` in media_models.json) leave both out.

    `clips` are stretches of speech, in seconds, that are decoded alone with voice-activity detection off,
    because they are speech already; the segments keep their place in the whole recording.
    """
    reason = DECODING_OUT_OF_MEMORY if unbatched else None
    if _runs_on_cuda(model) and not unbatched:
        batched = policy["batched"]
        options = dict(batched["options"])
        if clips is not None:
            options.update(vad_filter=False, clip_timestamps=[{"start": start, "end": end} for start, end in clips])
        try:
            segments, info = _resuming_pipeline(model, batched["max_passes"]).transcribe(
                audio,
                language=language,
                multilingual=multilingual,
                batch_size=batched["batch_size"],
                **options,
            )
            # Read whole here: the check can fail in any batch, and a fallback after lines were handed on would
            # write them twice. Every caller holds the whole transcript anyway.
            return list(segments), info, DECODING_BATCHED, None
        except _TokenCheckFailed as error:
            log.warning("%s; decoding this file sequentially", error)
            reason = DECODING_TOKEN_CHECK
    options = dict(policy["options"])
    # The library needs word timestamps to apply the hallucination guard, so the two go together.
    if options.get("hallucination_silence_threshold") is not None:
        options["word_timestamps"] = True
    if clips is not None:  # the sequential decoder takes the clips as one flat list of starts and ends
        options.update(vad_filter=False, clip_timestamps=[second for clip in clips for second in clip])
    segments, info = model.transcribe(audio, language=language, multilingual=multilingual, **options)
    return segments, info, DECODING_SEQUENTIAL, reason


def _speech_windows(audio, rate: int, window_seconds: float) -> list[tuple[int, int]]:
    """The speech of `audio` as sample ranges of at most `window_seconds`, in time order.

    The library's voice-activity detection finds the speech and splits a stretch longer than a window at
    its last pause of over 100 ms, so a run that ends on a window's edge ends between words, as the batched
    decode's own chunks do. A window holds one voice's turn more often than the engine's 30 seconds do.
    """
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    size = int(window_seconds * rate)
    windows: list[tuple[int, int]] = []
    for speech in get_speech_timestamps(audio, VadOptions(max_speech_duration_s=window_seconds)):
        # The library cuts at a fixed point only when a stretch has no pause; this loop is the bound for that case.
        start = speech["start"]
        while start < speech["end"]:
            end = min(speech["end"], start + size)
            windows.append((start, end))
            start = end
    return windows


def _window_probabilities(
    model, audio, windows: list[tuple[int, int]], languages: tuple[str, ...], batch_size: int
) -> list[dict[str, float]]:
    """The model's own probability of each language of the set for each window.

    Each window is padded to the engine's window, encoded in a batch and scored in one call per batch.
    The model scores every language it knows and the probabilities are not rescaled: the window keeps what
    the model gave the set's languages, so a window of noise gives them all a low share.
    """
    import numpy as np

    extractor = model.feature_extractor

    def read(part: list[tuple[int, int]]) -> list[dict[str, float]]:
        features = np.stack(
            [extractor(np.pad(audio[a:b], (0, extractor.n_samples - (b - a))))[..., : extractor.nb_max_frames] for a, b in part]
        )
        scored = model.model.detect_language(model.encode(features))
        # The library names a language token `<|et|>`; the codes are what is between the markers.
        return [
            {token[2:-2]: probability for token, probability in scores if token[2:-2] in languages} for scores in scored
        ]

    probabilities: list[dict[str, float]] = []
    for first in range(0, len(windows), batch_size):
        probabilities += read(windows[first : first + batch_size])
    return probabilities


@dataclass(frozen=True)
class _SetDecoding:
    """What reading a recording under a declared set decided; `segments` are in time order."""

    segments: Iterable
    language: str | None
    #: Seconds of speech decoded in each language; None where the engine did not say how much it decoded.
    languages: dict[str, float] | None
    speech_seconds: float | None
    duration_seconds: float | None
    decoding: str
    #: Why a GPU decode ran sequentially (`DECODING_REASONS`); None where it did not or a CPU decoded.
    decoding_reason: str | None
    #: The rule that chose the opening language (`language_runs.RULES`) and how many windows voted.
    rule: str = language_runs.RULE_NONE
    voting_windows: int = 0


@dataclass
class _ReadLine:
    """A line of a recording that declares a set of languages, with the language it was read in."""

    text: str
    start: float
    end: float
    language: str
    #: The word timings where the decode gave them: a split at a speaker change then needs no second decode.
    words: list | None = None


def _read_in(language: str, segments: Iterable[TranscriptionSegment]) -> Iterator[_ReadLine]:
    return (
        _ReadLine(segment.text, segment.start, segment.end, language, getattr(segment, "words", None))
        for segment in segments
    )


def _decode_in_set(
    model, policy: dict, audio, languages: tuple[str, ...], *, unbatched: bool = False
) -> _SetDecoding:
    """Read a recording that declares two or more languages, decoding each long stretch in its own.

    Detection runs on short windows, limited to the set (`language_runs.assign` decides). Only windows
    long enough to vote are detected; when none is, every window is, and the recording takes the set's
    most likely language. A recording that never switches decodes whole on today's path, forced to its
    language. A recording that switches decodes per run: each language's runs go in as clips with that
    language forced. The seconds per language come from the windows on both paths. A job that ran a media
    child out of GPU memory detects `unbatched`, with the CPU's detection batch, and decodes unbatched.
    """
    from . import media_models

    rule = policy["declared_set"]
    rate = media_models.model_spec("speech")["sample_rate"]
    duration = len(audio) / rate
    spans = _speech_windows(audio, rate, rule["window_seconds"])
    batch = rule["detection_batch"] if _runs_on_cuda(model) and not unbatched else rule["detection_batch_cpu"]
    voting = [span for span in spans if (span[1] - span[0]) / rate >= rule["min_vote_seconds"]]
    # A window too short to vote is never read, so it costs no detection; with no voting window, all are read.
    detected = voting or spans
    found = dict(zip(detected, _window_probabilities(model, audio, detected, languages, batch), strict=True))
    windows = [language_runs.Window(start / rate, end / rate, found.get((start, end), {})) for start, end in spans]
    assignment = language_runs.assign(windows, languages, language_runs.Thresholds.from_policy(rule))
    seconds = dict(assignment.speech_seconds)  # every language of the set is a key, 0 where none spoke
    speech = sum(seconds.values())
    decided = {"rule": assignment.rule, "voting_windows": assignment.voting_windows}
    if assignment.switched:
        lines: list = []
        paths: set[str] = set()
        reasons: set[str] = set()
        for language in assignment.languages:
            clips = [(run.start, run.end) for run in assignment.runs if run.language == language]
            segments, _info, path, reason = _start_decoding(
                model, policy, audio, language=language, multilingual=False, clips=clips, unbatched=unbatched,
            )
            lines.extend(_read_in(language, segments))
            paths.add(path)
            reasons.update(() if reason is None else (reason,))
        lines.sort(key=lambda segment: (segment.start, segment.end))
        return _SetDecoding(
            lines, max(seconds, key=lambda code: seconds[code]), seconds, speech, duration,
            DECODING_BATCHED if paths == {DECODING_BATCHED} else DECODING_SEQUENTIAL,
            # At most one reason: an unbatched job gives every language `out-of-memory`, and only a batched
            # decode can fail the token check.
            next(iter(reasons), None), **decided,
        )
    # One language: today's decode, forced to it. With no speech window at all, the set's first language is
    # forced, so the engine never reads the file as a language outside the set.
    language = assignment.language or languages[0]
    segments, _info, path, reason = _start_decoding(
        model, policy, audio, language=language, multilingual=False, unbatched=unbatched
    )
    return _SetDecoding(_read_in(language, segments), language, seconds, speech, duration, path, reason, **decided)


class FasterWhisperBackend:
    """CTranslate2 faster-whisper — CUDA or CPU (never Metal). Device and compute_type
    live in `_get_whisper`; this wrapper keeps the loader seam that tests patch."""

    def transcribe(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        language: str | None = None,
        multilingual: bool = False,
        languages: tuple[str, ...] = (),
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        # The policy is data (media_models.json): its VAD makes the language be detected
        # on speech rather than on a quiet opening, and it stops one wrong stretch from
        # steering the next. The audio is decoded here so that decode is shared.
        def guarded_segments():
            with runtime_resources.model_execution():
                model = None
                unbatched = _SPEECH_POSTURE.get() is not None
                try:
                    from . import media_models

                    policy = media_models.model_spec("speech")["faster_whisper"]
                    model = _get_whisper()
                    for code in (language, *languages):
                        if code is not None and code not in (supported := model.supported_languages):
                            raise UnsupportedLanguage(code, supported)
                    audio = _decode_audio_float32(path) if track is None else _decode_audio_float32(path, track)
                    if languages:
                        decoded = _decode_in_set(model, policy, audio, languages, unbatched=unbatched)
                        segments = decoded.segments
                        if report is not None:
                            report.language, report.languages = decoded.language, decoded.languages
                            report.speech_seconds, report.duration_seconds = decoded.speech_seconds, decoded.duration_seconds
                            report.decoding, report.decoding_reason = decoded.decoding, decoded.decoding_reason
                            report.language_rule, report.voting_windows = decoded.rule, decoded.voting_windows
                    else:
                        segments, info, decoding, reason = _start_decoding(
                            model, policy, audio, language=language, multilingual=multilingual, unbatched=unbatched,
                        )
                        if report is not None:
                            report.language = getattr(info, "language", None)
                            report.language_probability = _seconds(getattr(info, "language_probability", None))
                            report.speech_seconds = _seconds(getattr(info, "duration_after_vad", None))
                            report.duration_seconds = _seconds(getattr(info, "duration", None))
                            report.decoding, report.decoding_reason = decoding, reason
                    if report is not None:
                        report.policy = policy["revision"]
                    yield from segments
                except Exception as exc:
                    # Before the runtime check: cuBLAS reports a failed allocation as a CUDA runtime failure, which
                    # would block the job. A failed load never gets here with a model; `_get_whisper` handles it.
                    if model is not None and _runs_on_cuda(model) and asr_runtime.is_cuda_out_of_memory(exc):
                        raise asr_runtime.ASROutOfMemory(
                            f"the speech stage ran out of GPU memory: {exc}", free_mib=_WHISPER_FREE_MIB
                        ) from exc
                    typed = asr_runtime.as_compute_runtime_error(exc)
                    if typed is not None:
                        raise typed from exc
                    raise

        return guarded_segments(), f"faster-whisper:{WHISPER_MODEL}"

    def decode_parts(self, path: Path, parts: list[tuple[float, float, str | None, str | None]]) -> list[str]:
        """Decode each `(start, end, track, language)` part of `path` alone as a clip: one text per part.

        The parts are lines split at a speaker change; each decodes sequentially in its line's language, so a
        short clip never needs a batch. A part of a named track gives no text, so its line stays whole: only
        the first audio stream's lines are split.

        The engine reads a part window by window and starts the next window where its last line ended. What it says
        of a rest shorter than `min_split_seconds` is left out, for the reason that no shorter part is asked for. A word
        of the line that goes with it keeps the line whole (`speaker_assignment.split_lines`).
        """
        from . import media_models, speaker_policy

        policy = media_models.model_spec("speech")["faster_whisper"]
        rate = media_models.model_spec("speech")["sample_rate"]
        shortest = speaker_policy.current().min_split_seconds
        texts: list[str] = []
        with runtime_resources.model_execution():
            model = _get_whisper()
            audio = _decode_audio_float32(path)
            for start, end, track, language in parts:
                # Decode the part's own samples: a clip of the whole audio makes the engine compute the whole
                # recording's features again for every part, which grows with parts times recording length.
                piece = audio[int(start * rate) : int(end * rate)]
                if track is not None or not len(piece):
                    texts.append("")
                    continue
                segments, _info, _path, _reason = _start_decoding(
                    model, policy, piece, language=language, multilingual=False, clips=[(0.0, len(piece) / rate)],
                    unbatched=True,
                )
                rest = (len(piece) / rate - shortest) * model.frames_per_second  # a window from here on is too short
                texts.append(" ".join(
                    text for seg in segments if (text := seg.text.strip()) and (seg.seek == 0 or seg.seek <= rest)))
        return texts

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
    16 kHz whisper timebase). MLX caches the model in memory after the first load."""

    @staticmethod
    def _require_mlx():
        try:
            import mlx_whisper
        except ImportError as e:  # the optional [media-mlx] extra isn't installed
            raise ExtractionUnavailable(f"mlx-whisper not installed: {e}") from e
        return mlx_whisper

    @staticmethod
    def _load_audio(path: Path):
        """The speech model's samples through the shared decoder; mlx-whisper's own loader is never given a path."""
        try:
            return _decode_audio_float32(path)
        except ImportError as e:
            raise ExtractionUnavailable(f"PyAV not installed: {e}") from e

    def transcribe(
        self,
        path: Path,
        *,
        vault_root: Path | None = None,
        language: str | None = None,
        multilingual: bool = False,
        languages: tuple[str, ...] = (),
        report: AsrFacts | None = None,
        track: Track | None = None,
    ) -> tuple[Iterable[TranscriptionSegment], str]:
        if multilingual or languages:
            raise MultilingualUnsupported(ENGINE_MLX)
        mlx_whisper = self._require_mlx()
        _require_hub_name(MLX_WHISPER_MODEL)
        # mlx-whisper rejects a code it does not know; with none it detects the language.
        options = {"language": language} if language is not None else {}
        # A track needs its own stream or channel, which mlx-whisper's loader cannot select.
        audio = self._load_audio(path) if track is None else _decode_audio_float32(path, track)
        model = _require_hub_name(MLX_WHISPER_MODEL)
        result = mlx_whisper.transcribe(audio, path_or_hf_repo=model, **options)
        if report is not None:
            report.language = result.get("language")
        segments = [_MlxSegment(s) for s in result.get("segments", [])]
        return segments, f"mlx-whisper:{MLX_WHISPER_MODEL}"

    def prewarm(self) -> None:
        import numpy as np

        mlx_whisper = self._require_mlx()
        _require_hub_name(MLX_WHISPER_MODEL)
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


# The engines this module can run, by the name their refusals give.
ENGINE_ONNX = "onnx-asr"
ENGINE_MLX = "mlx-whisper"
ENGINE_FASTER_WHISPER = "faster-whisper"


def configured_engine() -> str:
    """The speech engine this host runs, chosen without loading a model: ``EVERMATTER_ASR_BACKEND`` when set,
    else mlx-whisper on Apple Silicon, else faster-whisper, else onnx-asr when only it is installed."""
    pref = (os.environ.get("EVERMATTER_ASR_BACKEND") or "auto").strip().lower()
    if pref == "onnx":
        return ENGINE_ONNX
    if pref == "mlx":
        return ENGINE_MLX
    if pref in ("faster-whisper", "faster_whisper", "ctranslate2"):
        return ENGINE_FASTER_WHISPER
    if _mlx_available():  # auto
        return ENGINE_MLX
    from importlib.util import find_spec

    if find_spec("faster_whisper") is None and find_spec("onnx_asr") is not None:
        return ENGINE_ONNX
    return ENGINE_FASTER_WHISPER


def reads_language_sets() -> bool:
    """True when the configured engine can read a declared set of languages; only faster-whisper detects per window."""
    return configured_engine() == ENGINE_FASTER_WHISPER


def get_transcriber() -> TranscriptionBackend:
    """The active ASR backend, as `configured_engine` chooses it."""
    engine = configured_engine()
    if engine == ENGINE_ONNX:
        from .onnx_asr_runtime import get_backend

        return get_backend()
    if engine == ENGINE_MLX:
        return MlxWhisperBackend()
    return FasterWhisperBackend()


def log_diarization_readiness(vault_root: Path | None = None, *, check_embedder: bool = False) -> None:
    """One boot-time log line saying whether diarization can actually run.

    Diarization soft-fails by design (a broken stack degrades to plain transcripts), so
    without this line a missing sidecar venv / HF token / profile store is invisible in
    the output. WARNING when the flag is on but a prerequisite is missing, else INFO.
    Token presence is reported as a boolean — the value never enters the log. With
    `check_embedder` and profiles enrolled, it imports the voice embedder in a throwaway
    interpreter (`voice_embed.import_failure`), which takes seconds. Never raises (same
    contract as `prewarm`).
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
        # recording records attribution as unavailable even with voiceprints enrolled, so name
        # the gap here at boot. Only an actual import proves it: an installed speechbrain whose
        # torchaudio was built for another CUDA version than torch fails at import. The import
        # check costs a throwaway interpreter, so it runs only when the embedder is needed.
        embedder_failure: str | None = None
        voice_embedder: bool | str
        if enabled and names and (check_embedder or not voice_embed.installed()):
            # Starts no interpreter when speechbrain is absent.
            embedder_failure = voice_embed.import_failure()
            voice_embedder = embedder_failure is None
        else:
            voice_embedder = "unchecked" if voice_embed.installed() else False
        line = (
            f"diarization readiness: enabled={enabled} sidecar_venv={sidecar_venv} "
            f"hf_token={hf_token} voice_embedder={voice_embedder} profiles={len(names)}"
        )
        if names:
            line += f" ({', '.join(names)})"
        if embedder_failure is not None:
            line += f"; named attribution disabled: the voice embedder does not import: {embedder_failure}"
        level = (
            logging.WARNING
            if enabled and (not (sidecar_venv and hf_token) or embedder_failure is not None)
            else logging.INFO
        )
        log.log(level, "%s", line)
    except Exception:  # noqa: BLE001 — a diagnostics line must never break startup
        log.debug("diarization readiness check failed", exc_info=True)


ASR_LANGUAGE_ENV = "EVERMATTER_ASR_LANGUAGE"

#: Separates the codes of a declared set in a job's stored language and a sidecar's pin; callers declare a set with `languages`.
LANGUAGE_SET_SEPARATOR = ","


def language_code(value: str | None) -> str | None:
    """A language code as the speech models publish it: trimmed, lower case; blank means none."""
    return (value or "").strip().lower() or None


def language_codes(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """The codes of a declaration, in order and without repeats: one code, several separated by commas, or a list of codes."""
    parts = [value] if isinstance(value, str) else list(value or ())
    codes = (language_code(code) for part in parts for code in part.split(LANGUAGE_SET_SEPARATOR))
    return tuple(dict.fromkeys(code for code in codes if code))


@dataclass(frozen=True)
class LanguageChoice:
    """What decides the speech language of one recording, and where that came from."""

    #: The one code the engine decodes with; None where it detects, or reads a set.
    forced: str | None
    #: A declared set of two or more codes, which limits the engine's detection to its own languages.
    languages: tuple[str, ...]
    #: The engine detects per window, bare or within a set; the sidecar's `asr_language_mode` is `multilingual`.
    multilingual: bool
    source: str
    #: The request's own declaration, which the sidecar pins so a later run asks for the same; None for any other source.
    pin: str | None

    def engine_arguments(self) -> dict[str, object]:
        """What the backend's `transcribe` is told; a backend that reads one language per file never sees `languages`."""
        arguments: dict[str, object] = {"language": self.forced, "multilingual": self.multilingual}
        if self.languages:
            arguments["languages"] = self.languages
        return arguments


def _declared(codes: tuple[str, ...], source: str) -> LanguageChoice:
    """A declaration of one code is a language; of two or more, a set."""
    pin = LANGUAGE_SET_SEPARATOR.join(codes) if source == LANGUAGE_REQUESTED else None
    if len(codes) == 1:
        return LanguageChoice(codes[0], (), False, source, pin)
    return LanguageChoice(None, codes, True, source, pin)


def _resolve_language(requested: str | None, multilingual: bool) -> LanguageChoice:
    """The language or set to decode with and where it came from; no code and no set leaves detection to the engine.

    Only a caller's request (or the pin an earlier request left on the sidecar) declares a set. It beats
    the deployment's `EVERMATTER_ASR_LANGUAGE`, which holds one code; with neither, the engine detects on
    speech. The bare multilingual mode is a request too: it forces no language, and the engine detects per window.
    """
    if codes := language_codes(requested):
        return _declared(codes, LANGUAGE_REQUESTED)
    if multilingual:
        return LanguageChoice(None, (), True, LANGUAGE_REQUESTED, None)
    # The deployment's value is one code; a value holding a separator reaches the engine as written, which refuses it.
    if configured := language_code(os.environ.get(ASR_LANGUAGE_ENV)):
        return LanguageChoice(configured, (), False, LANGUAGE_CONFIGURED, None)
    return LanguageChoice(None, (), False, LANGUAGE_DETECTED, None)


def _transcribe(
    path: Path,
    media_type: str,
    vault_root: Path | None = None,
    *,
    timestamps: bool = False,
    language: str | None = None,
    multilingual: bool = False,
    diarize: bool | None = None,
    tracks: object = None,
) -> ExtractResult:
    # A silent video (no audio stream) can't be transcribed — that's NOT a failure.
    # Return an empty transcript cleanly; its visual content is still searchable via
    # per-keyframe CLIP (embeddings.embed_video_frames). A video IS a sequence of images.
    if media_type == "video" and not _has_audio_stream(path):
        return ExtractResult(text="", media_type=media_type, engine="no-audio")
    choice = _resolve_language(language, multilingual)
    declared = speech_tracks.resolve(path, tracks).tracks
    skipped: list[str] = []
    if declared:
        result = _transcribe_tracks(
            path, media_type, declared, vault_root=vault_root, timestamps=timestamps, choice=choice,
            diarize=_diarize_enabled() if diarize is None else diarize, skipped=skipped,
        )
        if result is not None:
            return result
        log.warning("no declared track of %s is in the file; reading its first audio stream", path.name)
    report = AsrFacts(tracks_skipped="; ".join(skipped) or None)
    segments, engine = get_transcriber().transcribe(
        path, vault_root=vault_root, report=report, **choice.engine_arguments()
    )
    seg_list = list(segments)  # materialize once: diarization needs per-segment timing
    asr = _asr_facts(report, choice, seg_list)
    diarize = _diarize_enabled() if diarize is None else diarize
    unlabelled: str | None = None  # why the labels asked for are missing

    # The deterministic clustering model adds labels such as `[Speaker A]: …`.
    # If it is unavailable or fails, publish the transcript without speaker labels.
    if diarize:
        # Boundary guard for the WHOLE optional layer: the spec's Soft-Fail Degradation
        # requirement says a diarization failure MUST NOT break extraction, and inner
        # guards can't cover everything (a mid-run source change once escaped via an
        # unguarded import). Any exception here degrades to the plain transcript.
        # `found` is set only when the diarizer compared voices: a recording whose voices were not compared keeps
        # its old prints.
        prints: dict | None = {} if _prints_wanted(vault_root) else None
        try:
            if timestamps:
                labeled = _diarize(
                    path, seg_list, vault_root=vault_root, timestamps=True, asr=asr, prints=prints
                )
            else:
                labeled = _diarize(path, seg_list, vault_root=vault_root, asr=asr, prints=prints)
        except DiarizationUnavailable as exc:  # `_run_diarization` logged it
            labeled, unlabelled = None, str(exc)
        except Exception as exc:  # noqa: BLE001 — diarization must never break extraction
            log.warning(
                "diarization failed for %s; using plain transcript", path.name, exc_info=True
            )
            labeled, unlabelled = None, f"{type(exc).__name__}: {exc}"
        else:
            if labeled is None:
                unlabelled = "the diarizer found no speaker turns"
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
                unlabelled = "the labelled transcript could not be rendered with times"
            else:
                return ExtractResult(
                    text=text,
                    media_type=media_type,
                    engine=f"{engine}{timed}+diarized",
                    speakers=speakers,
                    speaker_verification=speaker_verification,
                    asr=asr,
                    voice_prints=(prints or {}).get("found"),
                )

    # Timed rendering (EVERMATTER_SEMANTIC_SEGMENTS, default OFF): one line per ASR
    # segment with a `[m:ss]` prefix — the substrate for semantic segmentation
    # and `transcript_match_at`. Soft-fail: any renderer error falls back to the
    # flat join below; gate unset is byte-identical to it.
    if timestamps or _semantic_segments_enabled():
        if timestamps and not seg_list:
            return ExtractResult(
                text=f"[0:00] {NO_SPEECH_DETECTED}",
                media_type=media_type,
                engine=f"{engine}+timed",
                speaker_verification="unavailable" if diarize else None,
                asr=asr,
                no_speech=True,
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
                    diarization_error=unlabelled,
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

    text = " ".join(seg.text.strip() for seg in seg_list).strip()
    return ExtractResult(
        text=text,
        media_type=media_type,
        engine=engine,
        speaker_verification="unavailable" if diarize else None,
        asr=asr,
        no_speech=not seg_list,
        diarization_error=unlabelled if seg_list else None,
    )


@dataclass
class _Heard:
    """A transcribed segment with the track that heard it; `label_transcript` reads `track` to name the turn."""

    text: str
    start: float
    end: float
    track: str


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
    except DiarizationUnavailable:
        return None  # `_run_diarization` logged why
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
    choice: LanguageChoice,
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
                path, vault_root=vault_root, report=report, track=track, **choice.engine_arguments()
            )
            heard[track.key] = [_Heard(seg.text, float(seg.start), float(seg.end), track.name) for seg in segments]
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
    asr = _asr_facts(facts, choice, merged)
    engine_label = f"{engine}+tracks"
    labelled = label_transcript(
        merged, turns, timed=timestamps or _semantic_segments_enabled(), require_timed=timestamps, description=path.name
    )
    verification = "unavailable" if unavailable else ("anonymous" if diarised else None)
    if labelled is None:
        text = f"[0:00] {NO_SPEECH_DETECTED}" if timestamps else ""
        return ExtractResult(
            text=text, media_type=media_type, engine=f"{engine_label}+timed" if timestamps else engine_label,
            speaker_verification=verification, asr=asr, no_speech=True,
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
    """One engine report for the recording: the first track's decisions, with its speech and length counted over all tracks.

    Under a declared set the seconds per language add up across tracks, and the recording's language is the one with the most.
    """
    facts = AsrFacts(**reports[0].as_payload())
    for other in reports[1:]:
        if facts.language is None and other.language is not None:
            facts.language, facts.language_probability = other.language, other.language_probability
        if other.speech_seconds is not None:
            facts.speech_seconds = (facts.speech_seconds or 0.0) + other.speech_seconds
        if other.duration_seconds is not None:
            facts.duration_seconds = max(facts.duration_seconds or 0.0, other.duration_seconds)
        if other.languages is not None:
            held = dict(facts.languages or {})
            for code, seconds in other.languages.items():
                held[code] = held.get(code, 0.0) + seconds
            facts.languages = held
        if other.voting_windows is not None:
            facts.voting_windows = (facts.voting_windows or 0) + other.voting_windows
        # Each track decides its own opening, so the recording keeps every rule that decided, in track order.
        if other.language_rule is not None and other.language_rule not in (facts.language_rule or "").split(","):
            facts.language_rule = f"{facts.language_rule},{other.language_rule}" if facts.language_rule else other.language_rule
    if facts.languages:
        facts.language = max(facts.languages, key=lambda code: facts.languages[code])
    return facts


def _asr_facts(report: AsrFacts, choice: LanguageChoice, lines: Iterable[TranscriptionSegment]) -> AsrFacts | None:
    """The engine's report plus where the language came from and how many of the transcript's `lines` are marks.

    None when the engine reported nothing.
    """
    if not report.reported:
        return None
    marks = sum(line.text == UNREAD_SPEECH for line in lines)
    # Only the batched decode marks, so no mark after another decode is an unknown count, not zero.
    report.unread_stretches = marks if marks or report.decoding == DECODING_BATCHED else None
    report.language_source = choice.source
    report.language_requested = choice.pin
    report.language_mode = LANGUAGE_MODE_MULTILINGUAL if choice.multilingual else LANGUAGE_MODE_SINGLE
    if choice.source != LANGUAGE_DETECTED:
        report.language_probability = None  # a language that was asked for was not measured
        report.language = report.language or choice.forced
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
    """Whether recordings get speaker turns: `EVERMATTER_DIARIZE`, else whether its owner installed the speaker part.

    The part is a separate install with a model whose terms each person accepts, so to install it is to ask for it."""
    return mode.flag_setting("diarize", default=diarizer_sidecar.installed())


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
        with media_open.open_media(path) as container:
            if container.duration:  # AV_TIME_BASE microseconds
                duration = float(container.duration) / 1_000_000.0
    except Exception:  # noqa: BLE001 — can't probe → use the floor
        duration = 0.0
    return max(900.0, duration * 6.0)


def _diarizer_child_env() -> dict[str, str]:
    """Env for the sidecar subprocess.

    Merge the parent env (a Windows child needs SystemRoot/PATH) and quiet HF. The sidecar runs its own
    torch with its own CUDA and cuDNN, so no `PATH` or `LD_LIBRARY_PATH` entry of this environment's
    packages reaches it (`asr_runtime.other_environment_child_env`). Device policy from
    `EVERMATTER_DIARIZE_DEVICE` (cpu | cuda | auto, default auto): `cpu` forces CUDA off.
    """
    env = {**asr_runtime.other_environment_child_env(), "HF_HUB_DISABLE_PROGRESS_BARS": "1"}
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


def _run_diarization(path: Path) -> list[tuple[float, float, str]]:
    """Run diarization in the isolated sidecar subprocess → `[(start, end, raw_label), …]`.

    Soft-fail: on ANY failure (sidecar venv absent, spawn error, nonzero exit, timeout, or
    unparseable output) it logs and raises `DiarizationUnavailable` with the reason, so
    `_transcribe` falls back to the plain transcript and a job that asked for labels can say why.
    The subprocess inherits this process's env — so `HUGGINGFACE_TOKEN` / `EVERMATTER_DIARIZE_MODEL`
    flow through — less this environment's own library paths, with HF progress bars silenced. The
    result crosses the boundary as a JSON out-file (not stdout, which pyannote/lightning/tqdm can pollute).
    """
    py = _diarizer_sidecar_python()
    if py is None:
        log.warning(
            "EVERMATTER_DIARIZE is set but the diarizer sidecar venv is not provisioned "
            "(scripts/setup-diarizer.ps1); using plain transcript"
        )
        raise DiarizationUnavailable("the diarizer sidecar is not installed")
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
        except subprocess.TimeoutExpired as exc:
            log.warning("diarizer sidecar timed out for %s; using plain transcript", path.name)
            raise DiarizationUnavailable(f"the diarizer sidecar timed out after {exc.timeout:.0f} s") from exc
        except Exception as exc:  # noqa: BLE001 — spawn failure must soft-fail, not crash extraction
            log.warning(
                "diarizer sidecar spawn failed for %s; using plain transcript",
                path.name,
                exc_info=True,
            )
            raise DiarizationUnavailable(f"the diarizer sidecar did not start: {type(exc).__name__}: {exc}") from exc
        if proc.returncode != 0:
            tail = ((proc.stderr or "").strip().splitlines() or [""])[-1]
            log.warning("diarizer sidecar exited %s for %s: %s", proc.returncode, path.name, tail)
            raise DiarizationUnavailable(f"the diarizer sidecar exited {proc.returncode}: {tail}")
        try:
            turns = json.loads(out_path.read_text(encoding="utf-8"))["turns"]
            return [(float(t["start"]), float(t["end"]), str(t["label"])) for t in turns]
        except Exception as exc:  # noqa: BLE001 — missing/garbled output must soft-fail to plain ASR
            log.warning(
                "diarizer sidecar produced no parseable turns for %s; using plain transcript",
                path.name,
            )
            raise DiarizationUnavailable("the diarizer sidecar wrote no readable speaker turns") from exc
    finally:
        try:
            out_path.unlink()
        except OSError:
            pass


def _resolve_named_labels(
    path: Path, turns: list[tuple[float, float, str]], vault_root: Path | None = None, prints: dict | None = None
) -> _ResolvedSpeakerLabels | None:
    """Resolve raw diarization labels → enrolled speaker names, or None to stay anonymous.

    Optional named-attribution layer over the anonymous turns (default-OFF, soft-fail). When
    ≥1 voice profile is enrolled, each raw cluster's spans are ECAPA-embedded into a centroid and
    matched against the profiles by cosine (`speaker_attribution.attribute_clusters`). Returns
    labels plus explicit match provenance: a matched cluster gets the profile name and the rest
    get stable `Speaker A/B…` (by first onset). Returns None — today's anonymous output — when
    there are no profiles or a cluster has no span long enough to embed. When the embedder
    cannot load, read the audio or embed, or anything else fails, returns no labels with the
    reason in `unavailable`: nothing was compared, so the result must not read as anonymous.
    Never raises. `prints`, when given, receives under "found" the `voice_prints.Candidate` payloads of
    the speakers that no profile claims, also when nobody is enrolled; it stays empty when no voice was compared.
    """
    try:
        from . import speaker_policy, vault, voice_embed, voice_prints, voice_profiles
        from .speaker_attribution import attribute_clusters, match_turns

        # Prefer the caller's vault (worker/backfill know it); env resolution is the
        # fallback for callers that don't — a CLI run with only --vault would otherwise
        # silently degrade to anonymous when EVERMATTER_VAULT_PATH isn't exported.
        resolved_vault = vault_root if vault_root is not None else vault.resolve_vault()
        store_path = voice_profiles.voice_profiles_path(resolved_vault)
        profiles = voice_profiles.load_profiles(store_path, vault_root=resolved_vault)
        if not profiles and prints is None:
            return None  # nobody enrolled and no print wanted → anonymous, no embedding model loaded

        spans_by_label: dict[str, list[tuple[float, float]]] = {}
        first_onset: dict[str, float] = {}
        for t_start, t_end, raw in turns:
            spans_by_label.setdefault(raw, []).append((t_start, t_end))
            first_onset[raw] = min(first_onset.get(raw, float("inf")), t_start)

        try:
            # One model load and one decode for every cluster and turn: a turn's vector is its span's.
            span_vectors = voice_embed.embed_turns(path, spans_by_label)
        except voice_embed.EmbedderUnavailable as exc:
            log.warning("speaker attribution unavailable for %s: %s", path.name, exc, exc_info=True)
            return _ResolvedSpeakerLabels(labels={}, profile_matched=False, unavailable=str(exc))
        centroids = {raw: voice_embed.cluster_mean(vectors) for raw, vectors in span_vectors.items()}
        policy = speaker_policy.current()
        position = {raw: 0 for raw in span_vectors}
        timed_vectors = []
        for t_start, t_end, raw in turns:
            timed_vectors.append((t_start, t_end, raw, span_vectors[raw][position[raw]]))
            position[raw] += 1
        vectors = [vector for *_span, vector in timed_vectors]

        def keep_prints(speaker_of, claimed, named) -> None:
            if prints is not None:
                found = voice_prints.candidates(
                    turns, vectors, speaker_of=speaker_of, claimed=claimed, named_turns=named, policy=policy,
                )
                prints["found"] = [candidate.payload() for candidate in found]

        if any(vec is None for vec in centroids.values()):
            # A cluster too short to embed → wholly anonymous (never partially name). No cluster was compared with
            # the profiles either, so with one enrolled no voice here is known to be a stranger's.
            if not profiles:
                keep_prints({}, (), ())
            return None

        attributions = attribute_clusters(centroids, first_onset, profiles, policy=policy)
        named_turns = match_turns(timed_vectors, attributions, profiles, policy=policy) if profiles else {}
        keep_prints(
            {raw: attr.label for raw, attr in attributions.items()},
            {attr.label for attr in attributions.values() if attr.matched_profile is not None},
            named_turns,
        )
        if not profiles:
            return None  # nobody enrolled: the transcript stays anonymous, byte for byte
        return _ResolvedSpeakerLabels(
            labels={raw: attr.label for raw, attr in attributions.items()},
            profile_matched=bool(named_turns)
            or any(attr.matched_profile is not None for attr in attributions.values()),
            turn_labels={index: attr.label for index, attr in named_turns.items()},
        )
    except Exception as exc:  # noqa: BLE001 — attribution must never break extraction
        # Nothing was compared, so anonymous would claim that no profile matched.
        log.warning("speaker attribution unavailable for %s", path.name, exc_info=True)
        return _ResolvedSpeakerLabels(labels={}, profile_matched=False, unavailable=type(exc).__name__)


def _prints_wanted(vault_root: Path | None) -> bool:
    """Whether this recording's unnamed voices are stored as prints; any failure to tell means no."""
    try:
        from . import vault, voice_prints

        return voice_prints.wanted(vault_root if vault_root is not None else vault.resolve_vault())
    except Exception:  # noqa: BLE001 - a store that cannot be read stores nothing
        log.warning("voice prints: could not read whether prints are on; storing none", exc_info=True)
        return False


def _part_decoder(path: Path):
    """Decode parts of `path` alone with the speech engine, or None when the engine cannot decode a part."""
    backend = get_transcriber()
    decode = getattr(backend, "decode_parts", None)
    if decode is None:
        return None

    def parts(wanted: list[tuple[float, float, str | None, str | None]]) -> list[str] | None:
        try:
            return decode(path, wanted)
        except Exception:  # noqa: BLE001 - a failed part decode leaves its lines whole
            log.warning("decoding line parts failed for %s; the lines stay whole", path.name, exc_info=True)
            return None

    return parts


def _diarize(
    path: Path,
    seg_list: list,
    vault_root: Path | None = None,
    *,
    timestamps: bool = False,
    asr: AsrFacts | None = None,
    prints: dict | None = None,
) -> tuple[str, list[dict], str] | None:
    """Label ASR segments with speakers and render `[Speaker A]: …` (or `[<name>]: …`) turns.

    `prints`, when given, receives under "found" the voice prints of the speakers that no profile names.

    Maps each whisper segment to the diarization speaker whose turn overlaps it most, relabels
    raw `SPEAKER_00/01/…` to first-appearance `Speaker A/B/…`, and merges consecutive
    same-speaker segments into one turn. When voice profiles are enrolled and embedding succeeds
    (`_resolve_named_labels`), matched clusters render with the enrolled name instead; everything
    else (no profiles / soft-fail) is byte-identical to the anonymous output. Returns
    `(labeled_text, speakers, speaker_verification)` where `speakers` is the structured turn
    list and verification comes from resolver provenance, or None when the diarizer found no turns
    or there are no segments, so the caller uses the plain transcript. Raises
    `DiarizationUnavailable` when the diarizer cannot run.
    """
    turns = _run_diarization(path)
    if not turns or not seg_list:
        return None

    # Optional named layer: raw cluster label → enrolled name (or None → stay anonymous).
    resolved = _resolve_named_labels(path, turns, vault_root=vault_root, prints=prints)
    turn_labels: dict[int, str] = {}
    if isinstance(resolved, _ResolvedSpeakerLabels):
        # Unavailable keeps the anonymous labels in the text: the turns are still real.
        resolved_labels = dict(resolved.labels) or None
        turn_labels = resolved.turn_labels
        verification = (
            "unavailable"
            if resolved.unavailable is not None
            else "profile-matched" if resolved.profile_matched else "anonymous"
        )
    else:
        # Compatibility for monkeypatched/private callers that return the historical
        # mapping. A non-empty resolver result explicitly means the named layer ran.
        resolved_labels = resolved
        verification = "profile-matched" if resolved else "anonymous"

    # Assignment, label naming and rendering live in one function, shared with attached results.
    from . import speaker_policy
    from .speaker_assignment import Turn, label_transcript, split_lines

    names = dict(resolved_labels or {})
    labelled_turns = []
    for index, (t_start, t_end, raw) in enumerate(turns):
        # A named turn of an anonymous cluster keeps its own key, so only that turn takes the name.
        key = f"{raw}#turn{index}" if index in turn_labels else raw
        if index in turn_labels:
            names[key] = turn_labels[index]
        labelled_turns.append(Turn(t_start, t_end, key))
    # In the bare multilingual mode no line says which language it was read in, and the recording's main one would
    # replace a line of another language with a wrong text. So such a line stays whole.
    mixed = asr is not None and asr.language_mode == LANGUAGE_MODE_MULTILINGUAL and asr.languages is None
    splits = split_lines(
        seg_list,
        labelled_turns,
        speaker_of=lambda turn: names.get(turn.label, turn.label),
        min_split_seconds=speaker_policy.current().min_split_seconds,
        decode_parts=None if mixed else _part_decoder(path),
        language=asr.language if asr is not None else None,
        unread=UNREAD_SPEECH,
    )
    if asr is not None:
        asr.lines_split, asr.lines_left_whole = splits.split, splits.left_whole
    labelled = label_transcript(
        splits.segments,
        labelled_turns,
        resolved_labels=names or None,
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
        with media_open.open_media(path) as container:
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


def _ocr_png(source: Path, *, combined: bool = True, **options: ReadingStart) -> OcrReading:
    """OCR a PNG through the script-first router (`ocr_models`); `combined` allows the always-read pass.

    `options` may hold the `start` of a picture.
    """
    from . import ocr_models

    cmd = resolve_tesseract_cmd()
    if cmd is None:
        raise ExtractionUnavailable("Tesseract binary not found")
    try:
        return ocr_models.read_image(cmd, source, combined=combined, **options)
    except ocr_models.OcrUnavailable as e:
        raise ExtractionUnavailable(str(e)) from e


def _ocr_image(path: Path, *, scene_frame: bool = False, start: ReadingStart | None = None) -> ExtractResult:
    from . import image_codecs, ocr_models, ocr_second_reader

    with ocr_models.working_folder() as tmp:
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
            upright = img.size
        # The decoded image is closed before Tesseract starts: each process has its own
        # VmData limit, so holding both would let one job take two budgets of the cell.
        reading = _ocr_png(source) if start is None else _ocr_png(source, start=start)
        # The second reader reads the PNG that Tesseract read, so it runs before the file goes. Its thresholds were
        # set on the whole always-read pass, so an incomplete reading gets none.
        second = None if reading.incomplete else ocr_second_reader.read_again(
            reading, source, tesseract_cmd=resolve_tesseract_cmd(), scene_frame=scene_frame
        )
    # Words under the confidence floor stay in the sidecar, outside the text every search reads.
    text, low_confidence_text = reading.split(ocr_models.word_floor())
    engine = "tesseract"
    replaced = False
    if second is not None:
        engine = second.engine
        if second.text is not None:
            # The second reader's text replaces the kept words; all of Tesseract's text leaves search.
            text, low_confidence_text = second.text, reading.text
            replaced = True
    ocr = OcrFacts(
        confidence=reading.confidence, low_confidence_text=low_confidence_text, text_available=bool(text.strip()),
        # A second reader's text has no boxes, so Tesseract's words do not describe the searched text.
        words=None if replaced or scene_frame else _boxed_words(reading, text, upright),
        incomplete=reading.incomplete,
    )
    return ExtractResult(
        text=text,
        media_type="image",
        engine=engine,
        ocr=ocr,
    )


def _boxed_words(reading: OcrReading, text: str, pixels: tuple[int, int]) -> OcrWords | None:
    """Each word of `reading` with its box and where it stands in `text`, the pass's text as search keeps it.

    None when a word has no box, or the words are outside what a job result may carry (`OcrWords.from_payload`):
    the text then has no boxes, and the result still carries it. A word under the confidence floor has no place
    in `text`. When the kept words cannot all be placed, no word has one, so no reading can narrow the text it
    would misplace.
    """
    from . import ocr_models
    from .ocr_facts import BoxedWord

    words = reading.words
    if not words or any(w.box is None for w in words):
        return None
    # `split` keeps the whole text unless it withheld words; then it kept exactly those at or over the floor.
    floor = ocr_models.word_floor()
    kept = [i for i, w in enumerate(words) if text == reading.text or w.confidence >= floor]
    spans = ocr_models.word_spans(text, [words[i].text for i in kept]) or ()
    placed = dict(zip(kept, spans, strict=True)) if spans else {}
    cmd = resolve_tesseract_cmd()
    found = OcrWords(
        "tesseract", ocr_models.version(cmd) if cmd else None, pixels,
        tuple(BoxedWord(w.text, w.confidence, w.box, placed.get(i)) for i, w in enumerate(words)),  # type: ignore[arg-type]
    )
    try:
        # The consumer's own check, so that words it would refuse never cost the result its text.
        return OcrWords.from_payload(found.as_payload())
    except ValueError:
        return None


def page_marker(number: int) -> str:
    """The line that opens page `number` in a PDF extraction, so a reader can cite the page a passage sits on."""
    return f"[page {number}]"


# nosemgrep: ep-word-search -- reads back the marker line `page_marker` writes, a format this module owns.
_PAGE_MARKER_LINE = re.compile(r"^\[page (\d+)\]\n", re.MULTILINE)


def leading_pages(text: str, count: int) -> tuple[str, ...]:
    """The text of pages 1 to `count` of a PDF extraction, read back from its `page_marker` lines.

    A page that held no text has no marker and reads as "". Text with no marker at all reads as page 1.
    The lines that say a reading was stopped are no page's text.
    """
    text = without_notices(text)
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


def _extract_pdf(path: Path, *, start: ReadingStart | None = None) -> ExtractResult:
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
    stopped_pages: list[int] = []
    unreadable: ocr_models.OcrFailed | None = None
    pages_lost = 0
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
        page_count = len(doc)
        for number in range(1, page_count + 1):
            page = doc[number - 1]
            try:
                page_text = pdf_page_text(page)
                if not has_text_layer(page_text):
                    # Scanned/image-only page → rasterize and OCR it.
                    scanned_pages += 1
                    try:
                        ocr_text, stopped = _ocr_pdf_page(page) if start is None else _ocr_pdf_page(page, start)
                    except ocr_models.OcrFailed as failure:
                        # Tesseract refused this page's image for a reason other than memory, or no pass over it
                        # ended within its limit: the page stays unread and the rest of the document completes.
                        ocr_text, stopped = "", isinstance(failure, ocr_models.OcrStopped)
                        if not stopped:
                            refused_pages.append(number)
                        unreadable = failure if stopped else unreadable or failure
                        pages_lost += 1
                    except ExtractionUnavailable as missing:
                        # No OCR engine can read the page (no Tesseract binary, say): it stays unread, as it
                        # does when OCR is switched off, and the pages with a text layer are still stored.
                        unread_pages.append(number)
                        no_engine = no_engine or missing
                        ocr_text, stopped = "", False
                    if ocr_text:
                        page_text = ocr_text
                        ocr_pages += 1
                    if stopped:
                        stopped_pages.append(number)
                        page_text = f"{PAGE_NOTICE}\n{ocr_text}".rstrip()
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
    if unreadable is not None and pages_lost == page_count:
        # Completing now would store "no text" for a document of which no page could be read.
        raise unreadable
    if ocr_pages:
        warnings.append(f"{ocr_pages} scanned page(s) recovered via OCR")
    if unread_pages:
        warnings.append(f"OCR is unavailable for scanned page(s) {', '.join(map(str, unread_pages))}; they are not in the text")
    if refused_pages:
        warnings.append(f"OCR refused scanned page(s) {', '.join(map(str, refused_pages))}; they are not in the text")
    if stopped_pages:
        warnings.append(f"the reading of page {', '.join(map(str, stopped_pages))} was stopped before its end")
    engine = "pdfium+tesseract" if ocr_pages or stopped_pages else "pdfium"
    text = "\n\n".join(parts).strip()
    if stopped_pages:
        # Nothing stores the warnings, so the text and the label say it as well.
        cause = LIMIT if start is None or start.factor == 1 else LARGER_LIMIT
        text, engine = with_incomplete_notice(text, cause, stopped_pages), incomplete_engine(engine)
    return ExtractResult(text=text, media_type="pdf", engine=engine, warnings=warnings)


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
    A web page whose body is not text, such as one kept in a compressed format, has no text.
    """
    if media_type == "html":
        with path.open("rb") as stream:
            if not page_text.is_text(stream.read(page_text.HEAD_BYTES)):
                return ExtractResult(text="", media_type=media_type, engine="markitdown")
    try:
        with no_dotenv_autoload():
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


def _ocr_pdf_page(page, start: ReadingStart | None = None) -> tuple[str, bool]:
    """Rasterize a PDF page to an image and OCR it: its text, and whether a pass over it was stopped.

    A deployment whose OCR engine is switched off reads only the text layer, so it gets "". A render or
    OCR failure propagates, so that a page lost to a resource failure ends the extraction as a memory
    stop or a failure and never as a stored extraction that lacks the page. `_extract_pdf` alone
    skips a page that Tesseract refuses as damaged or that no pass could read within its limit (`OcrFailed`).
    """
    from . import media_engines, ocr_models

    if not media_engines.stage_enabled("image"):
        return "", False
    with ocr_models.working_folder() as tmp:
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
        reading = _ocr_png(source, combined=False) if start is None else _ocr_png(source, combined=False, start=start)
        return reading.text, reading.incomplete is not None
