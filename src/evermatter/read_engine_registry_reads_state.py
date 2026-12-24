"""The ``state.registry_reads`` part of the read engine's frame: one vocabulary registry as this process holds it.

The engine holds no key, subject or folder of its own. Each value here comes from the function or constant that
``commands.op_schema_memory`` uses; ``native/read-engine/src/registry_reads/mod.rs`` names what it does with each. The
engine refuses when the store holds another overlay than the one that the registry was read from.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .vocabulary.registry import RegistrySpec, Snapshot


def _written(value: Any) -> str | None:
    """A part of the reply as a text, because a frame's maps do not keep the order of their keys. None for a value that
    no JSON text holds: an entry has any kind of value that YAML has."""
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        text.encode("utf-8")
    except (TypeError, ValueError):
        return None
    return text


def _overlay(root: Path, spec: RegistrySpec) -> dict[str, str | None]:
    """The overlay of the registry with the digest of its stored bytes, or None when the vault has none."""
    from .read_engine_search_state import OverlayMoved
    from .vault_store import read as store_read
    from .vocabulary import instances

    path = instances.selected_overlay(root, spec)
    if not store_read.serves(root, path):
        raise OverlayMoved("a vocabulary overlay is held outside the store")
    with store_read.snapshot(root) as view:
        metas = view.page_metas([path])
    return {"path": path, "sha256": metas[path].sha256 if path in metas else None}


def _loaded(root: Path, spec: RegistrySpec) -> tuple[dict[str, str | None], Snapshot]:
    """The registry with the overlay that it was read from."""
    from . import read_engine_search_state as search_state
    from .vocabulary import registry

    for _attempt in range(search_state._ATTEMPTS):  # noqa: SLF001
        overlay = _overlay(root, spec)
        snapshot = registry.load(spec, root)
        if overlay == _overlay(root, spec):
            return overlay, snapshot
    raise search_state.OverlayMoved("a vocabulary overlay changed during each read")


def _rows(spec: RegistrySpec, snapshot: Snapshot) -> list[dict[str, Any]]:
    """The entries in the order of the registry, each as `inspect` shows it before its count."""
    # An adapter with this function changes a row that names a skill, for the caller that reads it.
    changes = hasattr(spec.adapter, "served_rows")
    return [
        {"key": entry.key, "active": entry.status == "active",
         "row": None if changes and entry.attributes.get("skill") else _written(entry.as_dict())}
        for entry in snapshot.entries.values()
    ]


#: The rows of each registry with the snapshot that they were written from. The loader keeps a snapshot as long as its
#: overlay holds, and writing the rows costs more than the rest of this part.
_KEPT: dict[tuple[Path, str], tuple[Snapshot, list[dict[str, Any]]]] = {}


def _kept_rows(root: Path, spec: RegistrySpec, snapshot: Snapshot) -> list[dict[str, Any]]:
    kept = _KEPT.get((root, spec.name))
    if kept is None or kept[0] is not snapshot:
        kept = _KEPT[root, spec.name] = snapshot, _rows(spec, snapshot)
    return kept[1]


def _names(
    spellings: Iterable[str], normal: Callable[[str], str], resolve: Callable[[str], str | None],
) -> dict[str, str] | None:
    """The key that each known spelling stands for, by its normal form, which the engine looks up. None when a spelling
    is not in that form, because the lookup would then miss it."""
    known = set(spellings)
    if any(normal(spelling) != spelling for spelling in known):
        return None
    return {spelling: key for spelling in known if (key := resolve(spelling)) is not None}


def _entities(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
    from . import entity_types, note_types

    typed = snapshot.typed
    folder_tokens: dict[str, str] = {}
    for folder, definition in typed.by_folder.items():
        folder_tokens.setdefault(entity_types.normalize_entity_token(folder), definition.id)
    return "graph entity pages", {"entities": {
        "hubs": list(note_types.entity_hub_keys()),
        # An id wins over an alias of the same token.
        "names": {token: held.id for names in (typed.by_alias, typed.by_id) for token, held in names.items()},
        "folders": {folder: held.id for folder, held in typed.by_folder.items()},
        "folder_tokens": folder_tokens,
    }}


def _types(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
    return "graph file pages", {"types": {}}


def _relations(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
    from . import epistemic_graph, relation_registry
    from .vocabulary import usage

    typed = snapshot.typed
    spellings = (
        *typed.aliases, *typed.core, *typed.extensions, *(relation_registry.CORE_PREFIX + key for key in typed.core),
    )
    return "graph authored edges", {"relations": {
        "origins": list(usage._AUTHORED_EDGE_ORIGINS),  # noqa: SLF001
        "candidate": epistemic_graph.CANDIDATE_STATUS,
        "names": _names(spellings, relation_registry.normalize_relation, lambda label: typed.resolve(label).canonical),
    }}


def _folders(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
    from .kbdir import managed_join
    from .note_types import nested_folder

    return "graph file pages in home folders", {"folders": {"folders": [
        (key, f"{managed_join('')}{nested_folder(entry.attributes['folder'])}/".casefold())
        for key, entry in snapshot.entries.items()
    ]}}


def _units(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
    from . import semantic_language_registry

    typed = snapshot.typed
    spellings = (
        *typed.core_category_aliases, *typed.core_categories, *typed.category_aliases, *typed.categories, *snapshot.entries,
    )
    return "graph semantic units", {"units": {"names": _names(
        spellings, semantic_language_registry.normalize_label, lambda label: typed.resolve_category(label).resolved,
    )}}


def _axis(column: str, aliases: str) -> Callable[[Snapshot], tuple[str, dict[str, Any]]]:
    def counted(snapshot: Snapshot) -> tuple[str, dict[str, Any]]:
        return f"catalogue managed pages by {column}", {
            "axis": {"column": column, "names": dict(getattr(snapshot.typed, aliases))}
        }
    return counted


def _counted(spec: RegistrySpec, snapshot: Snapshot) -> dict[str, Any] | None:
    """How the engine counts the entries as the function of the registry does (`vocabulary.usage`), with the source that
    it names. None when nothing is counted, or not in a way that the engine has."""
    from . import (
        entity_types,
        epistemic_graph,
        homes,
        note_types,
        relation_registry,
        semantic_language_registry,
        source_taxonomy,
    )

    ways: dict[Any, Callable[[Snapshot], tuple[str, dict[str, Any]]]] = {
        entity_types.SPEC.usage: _entities,
        note_types.SPEC.usage: _types,
        relation_registry.SPEC.usage: _relations,
        homes.SPEC.usage: _folders,
        semantic_language_registry.CATEGORY_SPEC.usage: _units,
        source_taxonomy.KIND_SPEC.usage: _axis("source_kind", "kind_aliases"),
        source_taxonomy.DOMAIN_SPEC.usage: _axis("domain", "domain_aliases"),
    }
    way = None if spec.usage is None else ways.get(spec.usage)
    if way is None:
        return None
    source, counted = way(snapshot)
    if any(names is None for part in counted.values() for names in part.values()):
        return None
    return {"source": source, "graph": epistemic_graph.graph_enabled(), "counted": counted}


def _derived() -> dict[str, Any]:
    """What tells the engine whether the rows that it counts are current."""
    from . import lexstore
    from .governance import page_admission
    from .vault_store import rederive

    return {
        "overlay_revision_key": rederive.OVERLAY_REVISION,
        "registry_revision_key": rederive.REGISTRY_REVISION,
        "owner_schema_key": rederive.OWNER_SCHEMA,
        "owner_schema": rederive.OWNER_SCHEMA_VERSION,
        "admission_key": rederive.ADMISSION_VERSION,
        "admission": page_admission.FACTS_VERSION,
        "catalogue_schema": str(lexstore.SCHEMA_VERSION),
    }


def _listed(root: Path, spec: RegistrySpec, snapshot: Snapshot) -> dict[str, Any] | None:
    """What `inspect` shows. None for an adapter that decides by itself what is shown, or adds to it."""
    from .vocabulary import contract

    if hasattr(spec.adapter, "inspect_view") or hasattr(spec.adapter, "inspect_extra"):
        return None
    return {
        "effective_digest": snapshot.effective_digest,
        "entries": _kept_rows(root, spec, snapshot),
        "findings": _written([dict(item) for item in snapshot.findings]),
        "save": _written(contract.save_contract(spec)),
        "usage": {
            # Without a function that counts, this reads nothing.
            "uncounted": contract._usage(root, spec, snapshot).reason if spec.usage is None else None,  # noqa: SLF001
            "counted": _counted(spec, snapshot),
        },
    }


def _bound(root: Path) -> bool:
    """Whether the registries belong to instances, or whether they do is not known."""
    from .governance.connector_boundary import BoundaryUnavailable
    from .vocabulary import instances

    try:
        return instances.configuration(root) is not None
    except (instances.AssignmentRequired, BoundaryUnavailable):
        return True


def _registry(root: Path, spec: RegistrySpec) -> dict[str, Any]:
    from . import registry_history
    from .vocabulary import contract

    overlay, snapshot = _loaded(root, spec)
    return {
        "subject": spec.name,
        "instance": _bound(root),
        "admitted": contract.selected_admission_refusal(root, spec) is None
        and contract.raw_registry_refusal(root, spec) is None,
        "overlay": overlay,
        "content_hash": snapshot.content_hash,
        "listed": _listed(root, spec, snapshot),
        "history": {
            "folder": registry_history.history_dir(root, spec.stem).relative_to(root).as_posix(),
            "keep": registry_history.HISTORY_KEEP,
            "header": registry_history._HEADER_PREFIX,  # noqa: SLF001
        },
    }


def _defaults() -> Mapping[str, Any]:
    """`op_schema_memory`'s own parameters, so an argument that the engine does not read is known by its default."""
    from . import commands

    parameters = inspect.signature(commands.op_schema_memory).parameters
    return {
        name: held.default for name, held in parameters.items() if held.default is not inspect.Parameter.empty
    }


def registry_reads_frame_state(root: Path, subject: str) -> dict[str, Any]:
    """The part for a request about `subject` on the vault at `root`. The engine answers for a registry alone."""
    from .governance import connector_boundary
    from .vocabulary import contract, registry_specs

    spec = registry_specs().get(subject)
    return {
        "defaults": _defaults(),
        "limits": [1, contract.INSPECT_MAX_LIMIT],
        "requirement": connector_boundary.requirement_relative_path(),
        "derived": _derived(),
        "registry": None if spec is None else _registry(Path(root), spec),
    }
