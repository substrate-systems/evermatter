"""The names a Records or Planning write reply says: the user's collection by its title, and the row by its label.

The stored terminal keeps ids, hashes and paths, never titles or values, so a reply reads its names where it
is composed, and a replay reads them again. The collection resolves through the same released-manifest check
that a read uses.

A row that the store holds is read at the version the write committed and named only to a caller who reads it
whole, so an edit is named too, and a replay after a later change says "a row". A row in a file is named from
the values the request carries, or for an edit from the committed file's title, and only when the caller may
read every file the write touched. Any other row is "a row". A create, revise or rebaseline carries no row and
names the collection alone.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import memory_refs, mutation_terminal, page_ids, record_governance, records
from . import structured_collections as collections
from .collection_store import receipt_names
from .collection_store.preview import bound_writer
from .governance import egress
from .governance.principal import effective_principal
from .mutation_terminal import UserNames

log = logging.getLogger(__name__)

# A label is the user's own data and can be long. The sentence keeps the head of it.
_LABEL_CHARS = 80


def resolve(vault_root: Path | None, result: Any, arguments: Mapping[str, Any]) -> UserNames | None:
    """The names for a committed or replayed Records or Planning write, else None.

    None leaves a write of another kind to its ordinary projection. An empty set of names lets a collection
    write acknowledge its outcome without naming anything the caller cannot read, and never by its path.
    """
    if not (isinstance(result, Mapping) and result.get("ok") is True and result.get("status") in ("committed", "replayed")):
        return None
    leaf = result.get("leaf_result")
    if not (mutation_terminal.valid_record_receipt(leaf) or mutation_terminal.valid_planning_receipt(leaf)):
        return None
    # A discarded candidate was never a row of the collection, so neither is named.
    if vault_root is None or leaf["operation"] == "discard":
        return UserNames(None)
    collection, key = leaf["collection_id"], leaf.get("item_key") or leaf.get("plan_id")
    try:
        writer = bound_writer(vault_root)
        if isinstance(key, str) and writer is not None and receipt_names.owns(writer, collection):
            manifest, title, values = receipt_names.committed_row(writer, collection, key, leaf.get("after_item_hash"))
            return UserNames(title, None if values is None else _label(manifest, values))
        manifest = record_governance.resolve_collection(vault_root, collection)
        if isinstance(leaf.get("shape"), Mapping):
            return UserNames(manifest.title, titles=_titles(vault_root, leaf["shape"]["steps"]))
        if not isinstance(key, str):
            return UserNames(manifest.title)
        label = _label(manifest, arguments.get("item")) or _file_title(vault_root, leaf)
        if label:
            release = record_governance.full_release_filter(vault_root)
            if not all(release(path) for path in leaf["affected_paths"]):
                label = None
        return UserNames(manifest.title, label)
    except Exception:  # noqa: BLE001 - names are optional prose and cannot refuse a committed write
        log.debug("reply names did not resolve", exc_info=True)
        return UserNames(None)


def _file_title(vault_root: Path, leaf: Mapping[str, Any]) -> str | None:
    """The title of the one file this write committed, for an edit, whose request carries no whole row.

    It takes the proof that names a page in a reply: an empty policy, and the file's bytes at the committed version.
    """
    paths, version = leaf["affected_paths"], leaf.get("after_item_hash")
    if (len(paths) != 1 or not isinstance(version, str) or bound_writer(vault_root) is not None
            or not effective_principal().resolved or not egress.policy_module.load(vault_root).empty):
        return None
    title = egress.committed_item_title(vault_root, paths[0], version)
    return _shortened(title) if title else None


def retired_reason(vault_root: Path, error: collections.CollectionError) -> str:
    """The reason of a refused row write, with a merged collection's successor named by title where the caller may read it.

    An error of another kind, or one whose successor does not resolve or is not released, keeps its own reason.
    """
    successor = error.details.get("successor")
    if error.code != "COLLECTION_RETIRED" or not isinstance(successor, str):
        return error.reason
    try:
        title = record_governance.resolve_collection(vault_root, successor).title
    except Exception:  # noqa: BLE001 - names are optional prose: an unresolved successor keeps the plain phrase
        log.debug("a retired collection's successor did not resolve", exc_info=True)
        return error.reason
    return records.retired_message(str(error.details.get("title", "")), title)


def _titles(vault_root: Path, steps: Any) -> dict[str, str]:
    """The title of each collection a restructure's steps name as their `target`, for each one the caller may read.

    A target that does not resolve is left out, and the sentence for its step with it.
    """
    titles = {}
    for target in {step.get("target") for step in steps if isinstance(step, Mapping)}:
        if not isinstance(target, str):
            continue
        try:
            titles[target] = record_governance.resolve_collection(vault_root, target).title
        except Exception:  # noqa: BLE001, S112 - names are optional prose: an unresolved target goes unsaid
            log.debug("a restructure target did not resolve", exc_info=True)
    return titles


def _label(manifest: collections.CollectionManifest, item: Any) -> str | None:
    """The row's title field when the manifest declares one, else its natural-key values, from its values `item`.

    A key part that holds a reference or an id says nothing to a person, so the label leaves it out.
    """
    if not isinstance(item, Mapping):
        return None
    recipe = manifest.item_presentation
    for fields in ((recipe.title.field,) if recipe is not None else (), manifest.schema.natural_key):
        values = [
            _scalar(item.get(name)) if manifest.schema.fields[name].references is None else ""
            for name in fields
        ]
        if words := [value for value in values if value]:
            return _shortened(", ".join(words))
    return None


def _shortened(label: str) -> str:
    text = " ".join(label.split())
    return text if len(text) <= _LABEL_CHARS else text[: _LABEL_CHARS - 1].rstrip() + "…"


def _scalar(value: Any) -> str:
    """A value that reads as words, or an empty string for one that does not."""
    if isinstance(value, str) and (
        memory_refs.parse_memory_ref(value) or memory_refs.normalize_id(value) or page_ids.is_page_id(value)
    ):
        return ""
    return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""
