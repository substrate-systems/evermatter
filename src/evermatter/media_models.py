"""Pinned media artifacts use the existing served-model acquisition lifecycle."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import text_scripts

if TYPE_CHECKING:
    # Lazy: speech_hints resolves media_models while `commands`/`server` import, which must stay off the numpy stack (test_lazy_imports).
    from . import embedding_backend


@dataclass(frozen=True)
class MediaModel:
    root: Path
    spec: dict[str, Any]
    digest: str


def check_entry(kind: str, spec: dict[str, Any]) -> None:
    """Refuse a manifest entry that names no licence source for its weights, or a recogniser group that breaks its rules.

    A model swap that drops its licence evidence then fails where the manifest is read and where the
    artifact is built, before any host acquires the bytes.
    """
    sources = spec.get("source", {}).get("license_sources")
    # A source is a URL a reviewer can open; the scheme prefix checks the field's format, not its meaning.
    if not sources or not all(isinstance(source, str) and source.startswith("https://") for source in sources):
        raise ValueError(f"{kind}: the media model manifest entry names no licence source")
    if "recognisers" in spec:
        _check_recognisers(kind, spec)
    if kind == "speech":
        _check_hints(spec)


def _check_hints(spec: dict[str, Any]) -> None:
    """Refuse an engine's hints budget that leaves the decoder fewer generation tokens than the policy's allowance.

    The prompt (the hint tokens and `hints.prompt_tokens` around them) and the generated tokens
    share one context (`hints.context_tokens`); a budget that crowds the generation allowance out
    (`decoding.max_new_tokens`) produces decodes nothing asked for, so the data refuses at load.
    Each engine's own block (`speech.<block>.hints.max_tokens`) is checked, whichever engines ship.
    """
    shared = spec.get("hints")
    if shared is None:
        return
    context, prompt = shared.get("context_tokens"), shared.get("prompt_tokens")
    generation = spec.get("decoding", {}).get("max_new_tokens")
    if not all(_count(value) for value in (context, prompt, generation)):
        raise ValueError("speech: hints needs integer context_tokens and prompt_tokens, and decoding.max_new_tokens")
    for name, block in spec.items():
        engine = block.get("hints") if name != "hints" and isinstance(block, dict) else None
        if engine is None:
            continue
        budget = engine.get("max_tokens")
        if not _count(budget):
            raise ValueError(f"speech: {name}.hints needs an integer max_tokens")
        if context - prompt - budget < generation:
            raise ValueError(
                f"speech: {name}.hints.max_tokens {budget} leaves {context - prompt - budget} tokens to generate, "
                f"fewer than the {generation} the decoding policy allows"
            )
    layers = shared.get("layers")
    if layers is not None:
        from . import speech_hints

        if not isinstance(layers, dict) or any(
            name not in speech_hints.HINT_LAYERS or type(on) is not bool for name, on in layers.items()
        ):
            raise ValueError(
                "speech: hints.layers maps each candidate layer "
                f"({', '.join(speech_hints.HINT_LAYERS)}) to a boolean"
            )


def _count(value: object) -> bool:
    """A non-negative integer; a bool is not one."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


#: The keys each node of a recogniser group must hold. The reader reads them on a picture's path, so a
#: missing one is refused where the manifest is read, not on the first picture.
_GROUP_KEYS = {
    "": ("rapidocr", "recognisers", "decision", "timeout_seconds", "start_timeout_seconds", "threads"),
    "rapidocr": ("version", "detector"),
    "rapidocr.detector": ("file", "sha256"),
    "decision": ("region_floor", "kana_share", "side_limit"),
}
_RECOGNISER_KEYS = {
    "": ("script", "model", "rapidocr", "threshold", "guard", "replaceable_scripts"),
    "model": ("origin", "file", "sha256"),
    "rapidocr": ("lang_type", "ocr_version", "model_type"),
    "guard": ("min_letters", "min_score"),
}


def _require(kind: str, root: Any, where: str, keys: dict[str, tuple[str, ...]]) -> None:
    """Refuse a node of `root` (each path of `keys`, relative to `root`) that lacks one of its keys."""
    for path, required in keys.items():
        node = root
        for part in filter(None, path.split(".")):
            node = node.get(part) if isinstance(node, dict) else None
        missing = [key for key in required if not isinstance(node, dict) or key not in node]
        if missing:
            raise ValueError(f"{kind}: {where}{'.' + path if path and where else path} lacks {', '.join(missing)}")


def _check_recognisers(kind: str, spec: dict[str, Any]) -> None:
    """The rules the design keeps in a recogniser group's data: the keys, the script codes and what may be replaced."""
    _require(kind, spec, "", _GROUP_KEYS)
    recognisers = spec["recognisers"]
    if not isinstance(recognisers, dict) or not recognisers:
        raise ValueError(f"{kind}: the entry ships no recogniser")
    for name, rec in recognisers.items():
        where = f"recogniser {name}"
        _require(kind, rec, where, _RECOGNISER_KEYS)
        if rec["model"]["origin"] == "artifact":
            _require(kind, rec, where, {"characters": ("file", "sha256")})
        replaceable = rec["replaceable_scripts"]
        if not isinstance(replaceable, list):
            raise ValueError(f"{kind}: {where} replaceable_scripts is not a list")
        for code in (rec["script"], *replaceable):
            if not text_scripts.is_script_code(code):
                raise ValueError(f"{kind}: {where} names {code!r}, which is not an ISO 15924 code of the script table")
        # Latin is the script Tesseract reads, and Han counts as Japanese only with enough kana, so no recogniser owns either.
        if rec["script"] in (text_scripts.LATIN_SCRIPT, text_scripts.HAN_SCRIPT):
            raise ValueError(f"{kind}: {where} reads {rec['script']}, which no recogniser may own: Latin is Tesseract's and Han is read only as Japanese")
        others = {other["script"] for other_name, other in recognisers.items() if other_name != name}
        for code in replaceable:
            if code == text_scripts.HAN_SCRIPT or code in others:
                raise ValueError(f"{kind}: {where} may not replace {code}: Han never replaces, and another recogniser reads it")


def model_spec(kind: str) -> dict[str, Any]:
    """Read deployment choices from data without importing a model runtime."""
    spec = json.loads(files("evermatter").joinpath("media_models.json").read_text(encoding="utf-8"))[kind]
    check_entry(kind, spec)
    artifact = spec.get("artifact")  # an entry that ships no served artifact has no revision to report
    return {**spec, "revision": artifact["revision"]} if artifact else dict(spec)


def artifact_spec(spec: dict[str, Any]) -> embedding_backend.ServedArtifact:
    from . import embedding_backend

    artifact = dict(spec["artifact"])
    artifact["files"] = tuple(artifact["files"])
    return embedding_backend.ServedArtifact(**artifact)


def ensure_media_model(kind: str) -> MediaModel:
    """Fetch matching published bytes; new media artifacts never build on a host."""
    from . import embedding_backend

    spec = model_spec(kind)
    artifact = artifact_spec(spec)
    _, digest = embedding_backend.ensure_artifact(spec["model"], artifact)
    root = embedding_backend.artifact_dir(spec["model"], artifact)
    return MediaModel(root=root, spec=spec, digest=digest)


def cached_media_model(kind: str) -> MediaModel | None:
    """The installed pinned bytes, or None; unlike `ensure_media_model` it never acquires anything."""
    return ensure_media_model(kind) if media_model_cached(kind) else None


def media_model_cached(kind: str) -> bool:
    """Report whether all pinned bytes are installed, without acquiring them."""
    from . import embedding_backend

    spec = model_spec(kind)
    return embedding_backend.artifact_cached(spec["model"], artifact_spec(spec))
