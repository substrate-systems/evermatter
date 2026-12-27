"""Name advice for bytes an outside editor wrote.

The importer adopts the person's path and terms byte for byte. This module asks the same
folder and vocabulary resolvers the governed write path uses what registered spelling they
would have chosen, and records only the difference as review bookkeeping in ``store_meta``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger(__name__)

#: One deterministic ``store_meta`` key per path, advice kind and suggested spelling. Repeating
#: an import replaces the same row, so a sweep cannot multiply one review item.
KEY_PREFIX = "outside-name-advice/v1/"


def _key(path: str, kind: str, suggested: str) -> str:
    identity = json.dumps((path, kind, suggested), separators=(",", ":"), ensure_ascii=False)
    return KEY_PREFIX + hashlib.sha256(identity.encode()).hexdigest()


def _entry(path: str, kind: str, suggested: str, *, term: str) -> tuple[str, str]:
    payload = {
        "path": path,
        "kind": kind,
        "suggested": suggested,
        "term": term,
    }
    return _key(path, kind, suggested), json.dumps(payload, sort_keys=True, separators=(",", ":"))


def folder_advice(vault_root: Path, rel: str, *, replacing: str | None = None) -> tuple[tuple[str, str], ...]:
    """Advice for the folder of ``rel``, using the one folder steering rule as its source."""
    from .. import vault
    from ..governance.principal import library_scope

    parent = PurePosixPath(rel).parent.as_posix()
    if parent == ".":
        return ()
    try:
        with library_scope():  # The advice is stored for the owner, whichever thread imports the file.
            steered = vault.respell_new_path(
                vault_root, parent, replacing=replacing, leaf_is_folder=True, holds_outside_files=True
            )
    except Exception as error:  # noqa: BLE001 - advice never refuses the person's import
        log.debug("folder name advice unavailable for %s (%s)", rel, type(error).__name__)
        return ()
    if steered == parent:
        return ()
    return (_entry(rel, "folder", steered, term=parent),)


def _decision_entries(
    rel: str, error: Exception, entries: list[tuple[str, str]], seen: set[tuple[str, str]]
) -> None:
    """Record each registered spelling of one write-time vocabulary decision."""
    details = getattr(error, "details", {})
    preparation = details.get("vocabulary_preparation") if isinstance(details, dict) else None
    if not isinstance(preparation, dict):
        return
    requested = preparation.get("requested")
    candidates = preparation.get("candidates")
    if not isinstance(requested, str) or not isinstance(candidates, list):
        return
    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("canonical"), str):
            continue
        suggested = candidate["canonical"]
        identity = (rel, suggested)
        if identity not in seen:
            seen.add(identity)
            entries.append(_entry(rel, "vocabulary", suggested, term=requested))


def vocabulary_advice(vault_root: Path, rel: str, body: bytes) -> tuple[tuple[str, str], ...]:
    """Advice for frontmatter domain terms, using the write-time vocabulary decisions as their source."""
    from .. import homes, note_types, vault, vocabulary_resolution

    try:
        frontmatter, _, _ = vault.parse_frontmatter(body.decode("utf-8"))
    except (UnicodeDecodeError, vault.FrontmatterError):
        return ()
    if not isinstance(frontmatter, dict):
        return ()
    entries: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    root = Path(vault_root)
    domain = frontmatter.get("domain")
    note_type = frontmatter.get("type")
    try:
        type_definition = note_types.Basis(root).resolve(note_type).require()
    except Exception as error:  # noqa: BLE001 - advice never refuses the person's import
        log.debug("vocabulary name advice unavailable for %s (%s)", rel, type(error).__name__)
        type_definition = None
    if isinstance(domain, str) and type_definition is not None and type_definition.partition == "domain":
        try:
            vocabulary_resolution.resolve_notes_domain(root, domain)
        except vocabulary_resolution.VocabularyResolutionError as error:
            if error.code == "VOCABULARY_DECISION_REQUIRED":
                _decision_entries(rel, error, entries, seen)
        except Exception as error:  # noqa: BLE001 - advice never refuses the person's import
            log.debug("vocabulary name advice unavailable for %s (%s)", rel, type(error).__name__)
    topics = frontmatter.get("topics")
    if isinstance(topics, (str, list)):
        try:
            home_set = homes.load(root)
            vocabulary_resolution.plan_topic_registrations(
                root, topics, home_topics=frozenset(home_set.by_topic)
            )
        except vocabulary_resolution.VocabularyResolutionError as error:
            if error.code == "VOCABULARY_DECISION_REQUIRED":
                _decision_entries(rel, error, entries, seen)
        except Exception as error:  # noqa: BLE001 - advice never refuses the person's import
            log.debug("vocabulary name advice unavailable for %s (%s)", rel, type(error).__name__)
    return tuple(entries)


def still_needed(vault_root: Path, view, advice: dict[str, Any]) -> bool:
    """Whether the imported state still holds one advice row's decision."""
    from .. import vault as vault_module

    path = advice["path"]
    kind = advice["kind"]
    suggested = advice["suggested"]
    # The snapshot's page read goes through the trusted view; a raw store_pages read is refused by the store guard.
    stored = view.page(path)
    if stored is None:
        return False
    if kind == "folder":
        parent = PurePosixPath(path).parent.as_posix()
        return not (
            parent == "." or parent == suggested
            or vault_module.folder_entries(vault_root, view, suggested) is None
        )
    if kind == "vocabulary":
        current = {
            key: decode(payload)
            for key, payload in vocabulary_advice(vault_root, path, stored.body)
        }
        return any(
            item is not None and item["kind"] == kind and item["suggested"] == suggested
            for item in current.values()
        )
    return False


def entries_for_import(
    vault_root: Path, rel: str, body: bytes, *, replacing: str | None = None
) -> tuple[tuple[str, str], ...]:
    """All name advice one imported page earns, deduplicated by its deterministic metadata key."""
    return tuple(dict.fromkeys(
        (*folder_advice(vault_root, rel, replacing=replacing), *vocabulary_advice(vault_root, rel, body))
    ))


def decode(value: str) -> dict[str, Any] | None:
    """One persisted advice row, or None when its payload is not one this version wrote."""
    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    path = payload.get("path")
    kind = payload.get("kind")
    suggested = payload.get("suggested")
    term = payload.get("term")
    if (
        not isinstance(path, str) or not isinstance(kind, str)
        or not isinstance(suggested, str) or not isinstance(term, str)
    ):
        return None
    return {"path": path, "kind": kind, "suggested": suggested, "term": term}
