"""Local voice-profile store — operational infra, NOT note content.

Persists enrolled speaker voiceprints in a single JSON file under the external
per-vault state root, beside the embedding sidecar.  It is NOT a queryable
markdown sidecar and is never indexed — it is server state, the same class as
the embedding sidecar.

Schema: `{ "<name>": {"centroids": [{"centroid": [floats], "samples": int}], "centroid": [floats],
"samples": int, "threshold": float, "is_self": bool, "entity": str, "updated": iso8601} }`.
`centroid` and `samples` repeat the centroid with the most samples, so an older release that reads only
those still matches the profile and folds a new sample with the right weight. `threshold` is present only
as the owner's override of the speaker policy's floor. Every centroid is stored at unit length.

A new sample joins the profile's nearest centroid when it clears the policy's `print_join` and beats the
next centroid by `print_margin`, and otherwise starts a centroid of its own: a voice through a room's
microphone and through a headset can sit apart. Without those calibrated values the sample folds into the
primary centroid, so each profile keeps one.

Pure (numpy + stdlib). Matching reads softly: a missing or corrupt store reads as empty. A write reads
strictly: it refuses after a failed read of an existing store file, so it never replaces every profile
with a partial copy. A missing file is an empty store.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from evermatter.speaker_attribution import Profile, join_target

from . import reserved_paths, speaker_policy, state_paths

FILENAME = ".voice_profiles.json"
# Every profile stored this value before the speaker policy held the floor. It is dropped on read and
# write, so the policy's floor applies; any other stored value stays as the owner's override.
FORMER_DEFAULT_THRESHOLD = 0.40
_STORE_READ_LIMIT = 16 * 1024 * 1024


def voice_profiles_path(vault_root: Path) -> Path:
    """Per-machine voice-profile store, beside the embedding sidecars (operational infra)."""
    return state_paths.vault_state_dir(vault_root) / FILENAME


class StoreUnreadable(RuntimeError):
    """An existing store file could not be read, so a write would replace profiles it could not see."""


def _read_store(path: Path, *, vault_root: Path | None = None) -> dict[str, dict[str, Any]]:
    """The store, {} when no file exists; raises `StoreUnreadable` when an existing file does not read."""
    try:
        if vault_root is not None and path == voice_profiles_path(vault_root):
            with reserved_paths._subsystem_authority_scope("voice_profiles"):
                raw = reserved_paths._read_owner_bytes(
                    vault_root,
                    path,
                    "voice-profile-store",
                    limit=_STORE_READ_LIMIT,
                )
            text = raw.decode("utf-8")
        else:
            text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RuntimeError) as exc:
        raise StoreUnreadable(f"the voice-profile store could not be read: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise StoreUnreadable(f"the voice-profile store is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise StoreUnreadable("the voice-profile store does not hold an object of profiles")
    return data


def load_store(
    path: Path,
    *,
    vault_root: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Raw store dict for reading. Missing or corrupt/unreadable file → empty dict (never raises)."""
    try:
        return _read_store(path, vault_root=vault_root)
    except StoreUnreadable:
        return {}


def _centroids(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """A record's centroids with their counts; a record with one `centroid` migrates to one entry."""
    listed = rec.get("centroids")
    if isinstance(listed, list) and listed:
        out = [
            {"centroid": list(item["centroid"]), "samples": max(1, int(item.get("samples", 1)))}
            for item in listed
            if isinstance(item, dict) and item.get("centroid")
        ]
        if out:
            return out
    if rec.get("centroid"):
        return [{"centroid": list(rec["centroid"]), "samples": max(1, int(rec.get("samples", 1)))}]
    return []


def _primary(centroids: list[dict[str, Any]]) -> dict[str, Any]:
    """The centroid with the most samples; the earliest wins a tie."""
    return max(centroids, key=lambda item: item["samples"])


def _owner_threshold(rec: dict[str, Any]) -> float | None:
    value = rec.get("threshold")
    if value is None:
        return None
    value = float(value)
    return None if value == FORMER_DEFAULT_THRESHOLD else value


def load_profiles(
    path: Path,
    *,
    vault_root: Path | None = None,
) -> dict[str, Profile]:
    """Store → `{name: Profile}` for `attribute_clusters`. Skips malformed entries."""
    profiles: dict[str, Profile] = {}
    for name, rec in load_store(path, vault_root=vault_root).items():
        if not isinstance(rec, dict):
            continue
        centroids = _centroids(rec)
        if not centroids:
            continue
        profiles[name] = Profile(
            name=name,
            centroid=np.asarray(_primary(centroids)["centroid"], dtype=float),
            threshold=_owner_threshold(rec),
            centroids=tuple(np.asarray(item["centroid"], dtype=float) for item in centroids),
        )
    return profiles


def encoded(store: dict[str, dict[str, Any]]) -> bytes:
    """The bytes of the store's file."""
    return json.dumps(store, indent=2, sort_keys=True).encode("utf-8")


def _write_store(
    path: Path,
    store: dict[str, dict[str, Any]],
    *,
    vault_root: Path | None = None,
) -> None:
    body = encoded(store)
    if vault_root is not None and path == voice_profiles_path(vault_root):
        state_paths.ensure_vault_state_dir(vault_root)
        with reserved_paths._subsystem_authority_scope("voice_profiles"):
            reserved_paths._publish_owner_bytes(
                vault_root,
                path,
                "voice-profile-store",
                body,
            )
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def save_profile(
    path: Path,
    name: str,
    centroid: np.ndarray,
    *,
    threshold: float | None = None,
    is_self: bool = False,
    entity: str | None = None,
    vault_root: Path | None = None,
    policy: speaker_policy.SpeakerPolicy | None = None,
) -> dict[str, Any]:
    """Enroll/extend a profile and return the stored record.

    A repeat name adds the sample to the profile's nearest centroid under the policy's join values, or as
    a new centroid; without those values it folds into the primary centroid. `threshold` is the owner's
    override of the policy's floor. `entity` is a checked person-page ref (`speaker_links.person_ref`);
    without one the profile keeps its link. Raises `StoreUnreadable`, writing nothing, when an existing
    store file does not read.
    """
    # Raw ECAPA vectors are far longer than one, and their length varies with the recording.
    # Folded unscaled, one new sample would outweigh a centroid of many samples.
    sample = _unit(np.asarray(centroid, dtype=float).ravel())
    store = _read_store(path, vault_root=vault_root)
    existing = store.get(name) if isinstance(store.get(name), dict) else {}
    centroids = _centroids(existing)
    if centroids:
        _add_sample(centroids, sample, policy or speaker_policy.current())
        is_self = bool(existing.get("is_self", False) or is_self)
        if threshold is None:
            threshold = _owner_threshold(existing)
    else:
        centroids = [{"centroid": [float(x) for x in sample], "samples": 1}]
    primary = _primary(centroids)
    rec: dict[str, Any] = {
        "centroids": centroids,
        "centroid": primary["centroid"],
        "samples": primary["samples"],
        "is_self": bool(is_self),
        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if threshold is not None and float(threshold) != FORMER_DEFAULT_THRESHOLD:
        rec["threshold"] = float(threshold)
    if entity or existing.get("entity"):
        rec["entity"] = entity or existing["entity"]
    store[name] = rec
    _write_store(path, store, vault_root=vault_root)
    return rec


def _add_sample(centroids: list[dict[str, Any]], sample: np.ndarray, policy: speaker_policy.SpeakerPolicy) -> None:
    """Fold `sample` into the centroid it joins, or append it as a new centroid."""
    if policy.join_on:
        vectors = [np.asarray(item["centroid"], dtype=float) for item in centroids]
        best = join_target(vectors, sample, join=policy.print_join, margin=policy.print_margin)
        if best is None:
            centroids.append({"centroid": [float(x) for x in sample], "samples": 1})
            return
        target = centroids[best]
    else:
        target = _primary(centroids)
    prev = _unit(np.asarray(target["centroid"], dtype=float).ravel())
    n = int(target["samples"])
    target["centroid"] = [float(x) for x in _unit((prev * n + sample) / (n + 1))]
    target["samples"] = n + 1


def _unit(vector: np.ndarray) -> np.ndarray:
    """`vector` scaled to length one; a zero vector has no direction and stays as it is."""
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0.0 else vector


def remove_profile(
    path: Path,
    name: str,
    *,
    vault_root: Path | None = None,
) -> bool:
    """Delete a profile. Returns True if it existed."""
    store = _read_store(path, vault_root=vault_root)
    if name in store:
        del store[name]
        _write_store(path, store, vault_root=vault_root)
        return True
    return False


def set_entity(
    path: Path,
    name: str,
    entity: str | None,
    *,
    only_from: str | None = None,
    vault_root: Path | None = None,
) -> bool:
    """Set the profile's `entity` ref, or remove it with None; False when no profile has the name, or when
    `only_from` is given and the profile links to another page by now.

    The caller checks the page (`speaker_links.link`); the store keeps only the ref.
    """
    store = _read_store(path, vault_root=vault_root)
    rec = store.get(name)
    if not isinstance(rec, dict) or (only_from is not None and rec.get("entity") != only_from):
        return False
    if entity is None:
        rec.pop("entity", None)
    else:
        rec["entity"] = entity
    _write_store(path, store, vault_root=vault_root)
    return True


def entities(path: Path, *, vault_root: Path | None = None) -> dict[str, str]:
    """Each linked profile's name and its `entity` ref."""
    return {
        name: rec["entity"]
        for name, rec in load_store(path, vault_root=vault_root).items()
        if isinstance(rec, dict) and isinstance(rec.get("entity"), str) and rec["entity"]
    }


def list_profiles(
    path: Path,
    *,
    vault_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Summaries (no centroid) for the CLI, sorted by name."""
    out = []
    for name, rec in load_store(path, vault_root=vault_root).items():
        if not isinstance(rec, dict):
            continue
        out.append({
            "name": name,
            "samples": sum(item["samples"] for item in _centroids(rec)),
            "centroids": len(_centroids(rec)),
            "is_self": bool(rec.get("is_self", False)),
            "threshold": _owner_threshold(rec),
            "entity": rec.get("entity") if isinstance(rec.get("entity"), str) else None,
            "updated": rec.get("updated"),
        })
    return sorted(out, key=lambda r: r["name"])
