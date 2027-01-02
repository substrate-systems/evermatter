"""Per-engine media switches (`cloud-multimodal-processing`, "off by default on Cloud").

`EVERMATTER_MEDIA_ENGINES` holds the comma-separated engines this deployment runs. Unset,
a Cloud cell runs none and every other install runs the personal defaults.
Previews are among the personal defaults. cellctl renders the variable
into the cells an operator selects, or into every cell for a fleet-default engine.

A media kind whose extractor needs no engine (plain text, email, calendar) runs on
the standard library and is never switched off.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from . import cloud_cell, media_types

log = logging.getLogger(__name__)

ENGINES_ENV = "EVERMATTER_MEDIA_ENGINES"
WORKER_MODE_ENV = "EVERMATTER_MEDIA_WORKER_MODE"
RUNTIME_DISABLE_ENV = "EVERMATTER_DISABLE_MEDIA_EXTRACTION"

# A closed set: each name is media code this package implements, so a new
# engine is a code change. Which of them run is deployment configuration.
DOCUMENTS = "documents"
OCR = "ocr"
SPEECH = "speech"
FRAMES = "frames"
PREVIEWS = "previews"
# Not an extractor: `images` selects the bounded decode child an image read runs on Cloud
# (`show-preserved-images-to-agents`). It is never a personal default: a personal install
# decodes views in its own process, so this engine exists only for a Cloud cell to select.
IMAGES = "images"
_PERSONAL_DEFAULTS = (DOCUMENTS, OCR, SPEECH, FRAMES, PREVIEWS)
ENGINES = (*_PERSONAL_DEFAULTS, IMAGES)
#: The engines that run a model. Their text takes minutes to produce again, so a repair
#: never reruns them (`extraction_parts.sweep`).
MODEL_ENGINES = frozenset({OCR, SPEECH})
#: The engines one block of code may run (`only`); None runs every enabled engine.
_ONLY: ContextVar[frozenset[str] | None] = ContextVar("media_engines_only", default=None)

_DOCUMENT_KINDS = frozenset({"pdf", *media_types.DOC_EXTS.values()})
SPEECH_KINDS = frozenset({"audio", "video"})

ENABLED = "enabled"
DISABLED = "disabled"
UNAVAILABLE = "unavailable"


def engine_for(media_type: str | None) -> str | None:
    """The engine whose extractor reads `media_type`, as `extract.extract_text` dispatches."""
    if media_type in SPEECH_KINDS:
        return SPEECH
    if media_type == "image":
        return OCR
    if media_type in _DOCUMENT_KINDS:
        return DOCUMENTS
    return None


@contextmanager
def only(engines: Iterable[str]) -> Iterator[None]:
    """Run the block with no engine outside `engines`, whatever this deployment enables."""
    token = _ONLY.set(frozenset(engines))
    try:
        yield
    finally:
        _ONLY.reset(token)


def enabled_engines(env: Mapping[str, str] | None = None) -> frozenset[str]:
    narrowed = _ONLY.get()
    enabled = deployed_engines(env)
    return enabled if narrowed is None else enabled & narrowed


def deployed_engines(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """The engines this deployment runs, before any `only` narrowing of one block of work."""
    values = os.environ if env is None else env
    raw = values.get(ENGINES_ENV)
    if raw is None:
        if cloud_cell.cloud_mode_enabled(values):
            return frozenset()
        return frozenset(_PERSONAL_DEFAULTS) - (frozenset() if cloud_cell.personal_server(values) else {PREVIEWS})
    named = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = named.difference(ENGINES)
    if unknown:
        log.warning("%s names unknown engines, ignored: %s", ENGINES_ENV, ", ".join(sorted(unknown)))
    return frozenset(named.intersection(ENGINES))


def stage_enabled(media_type: str | None, env: Mapping[str, str] | None = None) -> bool:
    """Whether this deployment extracts `media_type` at all."""
    engine = engine_for(media_type)
    return engine is None or engine in enabled_engines(env)


def worker_mode(env: Mapping[str, str] | None = None) -> str:
    return (os.environ if env is None else env).get(WORKER_MODE_ENV, "process")


def preview_worker_available(env: Mapping[str, str] | None = None) -> bool:
    """Preview creation needs a consumer for the durable row and enforceable child limits."""
    values = os.environ if env is None else env
    if values.get(RUNTIME_DISABLE_ENV) or worker_mode(values) != "process" or os.name != "posix":
        return False
    try:
        import resource
    except ImportError:
        return False
    return all(hasattr(resource, name) for name in ("RLIMIT_DATA", "RLIMIT_AS", "RLIMIT_FSIZE"))


def preview_generation_enabled() -> bool:
    return PREVIEWS in enabled_engines() and preview_worker_available()


def image_view_worker_available(env: Mapping[str, str] | None = None) -> bool:
    """The view child sets its own RLIMITs; it needs no durable consumer or worker mode."""
    if os.name != "posix":
        return False
    try:
        import resource
    except ImportError:
        return False
    return all(hasattr(resource, name) for name in ("RLIMIT_DATA", "RLIMIT_AS", "RLIMIT_FSIZE"))


def stage_available(media_type: str | None) -> bool:
    """Enabled, and the extractor's dependencies are installed. Loads no model."""
    from . import extract

    return stage_enabled(media_type) and extract.dependencies_present(media_type)


def status(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each engine as enabled, disabled (switched off or not shipped) or unavailable.

    Unavailable means switched on with its software missing, which the operator repairs.
    """
    from . import extract

    enabled = enabled_engines(env)
    out: dict[str, str] = {}
    for engine in ENGINES:
        kinds = [kind for kind in sorted(media_types.KINDS) if engine_for(kind) == engine]
        if engine not in enabled:
            out[engine] = DISABLED
        elif engine in (FRAMES, PREVIEWS, IMAGES):
            from importlib.util import find_spec

            # These are the codec modules of the shipped frame/image readers, not model engines.
            available = find_spec("PIL") and (
                image_view_worker_available(env) if engine == IMAGES
                else preview_worker_available(env) if engine == PREVIEWS
                else find_spec("av")
            )
            out[engine] = ENABLED if available else UNAVAILABLE
        elif kinds and all(extract.dependencies_present(kind) for kind in kinds):
            out[engine] = ENABLED
        else:
            out[engine] = UNAVAILABLE
    return out


def unavailable_next_action(module: str | None = None) -> str:
    """The next action of a job whose engine cannot load.

    A Cloud tenant cannot install software, so a Cloud cell reports the engine as
    unavailable on this deployment, for the operator to repair.
    """
    if cloud_cell.cloud_mode_enabled():
        return "wait: this media engine is unavailable on this deployment until the operator restores it"
    if module is not None:
        return f"install the media dependency that provides the {module} module, then retry"
    return "install the required media dependency, then retry"


def model_name_next_action() -> str:
    """The next action of a job whose model name the working directory holds."""
    if cloud_cell.cloud_mode_enabled():
        return unavailable_next_action()
    # The end stays ", then retry": the action of a stopped reprocess replaces it (`media_jobs._status_job`).
    return (
        "start Evermatter from another folder, or give the model setting the full path of the "
        "folder with the model's name (only if that folder is your own, because its files can run code), then retry"
    )
