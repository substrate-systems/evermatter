"""Pinned media artifacts use the existing served-model acquisition lifecycle."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import embedding_backend, text_scripts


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
    if "faster_whisper" in spec:
        _check_declared_set(kind, spec)
    if "speaker_policy" in spec:
        from . import speaker_policy

        speaker_policy.check(kind, spec["speaker_policy"])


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


_DECLARED_SET_KEYS = (
    "window_seconds", "detection_batch", "detection_batch_cpu", "min_vote_seconds", "switch_margin",
    "max_gap_seconds", "max_run_seconds",
)


def _check_declared_set(kind: str, spec: dict[str, Any]) -> None:
    """Refuse the thresholds of a declared language set that the engine cannot honour.

    The engine reads at most one window of `chunk_seconds` from each clip and silently drops the rest,
    so a run or a detection window longer than that would lose speech without any error.
    """
    values = spec["faster_whisper"].get("declared_set")
    where = f"{kind}: faster_whisper.declared_set"
    if not isinstance(values, dict):
        raise ValueError(f"{where} is missing")
    missing = [key for key in _DECLARED_SET_KEYS if key not in values]
    if missing:
        raise ValueError(f"{where} lacks {', '.join(missing)}")
    numbers = {key: values[key] for key in _DECLARED_SET_KEYS}
    if any(isinstance(value, bool) or not isinstance(value, int | float) for value in numbers.values()):
        raise ValueError(f"{where} holds a value that is not a number")
    engine_window = spec["chunk_seconds"]
    if not 0 < values["max_run_seconds"] <= engine_window:
        raise ValueError(
            f"{where}.max_run_seconds is {values['max_run_seconds']}; it must be above 0 and at most "
            f"{engine_window}, the engine's window in seconds"
        )
    if not 0 < values["window_seconds"] <= values["max_run_seconds"]:
        raise ValueError(f"{where}.window_seconds must be above 0 and at most max_run_seconds")
    if not 0 < values["switch_margin"] <= 1:
        raise ValueError(f"{where}.switch_margin must be above 0 and at most 1: it is a lead in probability")
    if values["min_vote_seconds"] < 0 or values["max_gap_seconds"] < 0:
        raise ValueError(f"{where}.min_vote_seconds and max_gap_seconds must not be negative")
    if values["min_vote_seconds"] > values["window_seconds"]:
        # No window could ever vote, and every recording would fall back to the likeliest rule.
        raise ValueError(f"{where}.min_vote_seconds must be at most window_seconds")
    for key in ("detection_batch", "detection_batch_cpu"):
        if not isinstance(values[key], int) or values[key] < 1:
            raise ValueError(f"{where}.{key} must be a whole number of windows, at least 1")


def model_spec(kind: str) -> dict[str, Any]:
    """Read deployment choices from data without importing a model runtime."""
    spec = json.loads(files("evermatter").joinpath("media_models.json").read_text(encoding="utf-8"))[kind]
    check_entry(kind, spec)
    artifact = spec.get("artifact")  # an entry that ships no served artifact has no revision to report
    return {**spec, "revision": artifact["revision"]} if artifact else dict(spec)


def artifact_spec(spec: dict[str, Any]) -> embedding_backend.ServedArtifact:
    artifact = dict(spec["artifact"])
    artifact["files"] = tuple(artifact["files"])
    return embedding_backend.ServedArtifact(**artifact)


def ensure_media_model(kind: str) -> MediaModel:
    """Fetch matching published bytes; new media artifacts never build on a host."""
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
    spec = model_spec(kind)
    return embedding_backend.artifact_cached(spec["model"], artifact_spec(spec))
