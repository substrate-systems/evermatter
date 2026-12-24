"""What a door states of the vault with the save of a record or a plan item, as `src/record/mod.rs` reads it.

Each rule of Planning comes from the function that applies it to Python's own saves, so the engine names no value of the
registry. A release is decided for the caller of one save, so nothing here is kept for the next (`save_state`).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import (
    automatic_collection,
    collection_profiles,
    context_refs,
    envelope,
    kbdir,
    planning,
    read_engine_client,
    record_governance,
    records,
    save_state_create,
    save_state_fields,
    save_state_links,
    save_state_rows,
    source_custody,
    vault,
)
from . import structured_collections as collections
from .collection_store import ownership, writer
from .governance import artifact_census
from .planning_values import PlanningValues
from .vault_store import read

# nosemgrep: ep-word-set -- the three standing fields of the planning schema, no words of a person
STANDING = ("lifecycle", "commitment", "horizon")


def state(vault_root: Path, *, plans: bool, call: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The parts of the frame's ``state``, for the caller of this request: ``plans`` only for a plan item.

    ``call`` is the save's own arguments as its public tool has them."""
    with read.snapshot(vault_root) as view:
        after = view.audit_point()  # first, so that everything below is at least as new
    excluded = vault.EXCLUDED_FRONTMATTER_FIELDS | (planning._SYSTEM_FIELDS if plans else frozenset())  # noqa: SLF001
    return {
        "records": read_engine_client.records_frame_state(vault_root, {}, flat=True, pending_saves=0),
        "record": {"vault": str(vault_root), "excluded": sorted(excluded),
                   "unicode": unicodedata.unidata_version, "trail": save_state_rows.trail(vault_root, after),
                   "bulk": _bulk(vault_root)},
        "fields": save_state_fields.state(),
        "links": save_state_links.state(vault_root),
        **({"plans": _plans(vault_root)} if plans else {}),
        **_declaring(vault_root, call or {}),
    }


def _bulk(vault_root: Path) -> dict[str, object]:
    """What a call with many rows is held to: its size, the folders that it may cite, and the folder of what Python keeps
    beside a source. A source that has a file there is cited in commits of its own, which the core does not make."""
    return {"most_rows": writer.BULK_UPSERT_MAX_ROWS,
            "lanes": [kbdir.managed_join(f"{lane}/") for lane in records._BULK_SOURCE_LANES],  # noqa: SLF001
            "custody": source_custody.manifest_root(vault_root).relative_to(vault_root).as_posix()}


def watch(vault_root: Path) -> Callable[[], bool]:
    """A check that what `state` reads beside the store is as it is now: what this caller lets start unasked, the
    collections that are kept in files, and the registries of the vault. No commit moves with any of them.

    The check takes no boundary, because the core holds the vault's while it asks. What the store holds is told by the
    state's ``trail`` and by the core's own reads, so the manifests of its collections, which it writes again after a
    save, are left out. A collection that the store got since then counts as a change, and that save is Python's.
    """
    ours = {collections._portable_path_key(entry["manifest_path"])  # noqa: SLF001
            for entry in ownership.current(vault_root).entries}

    def seen() -> tuple[object, ...]:
        listing = artifact_census.vault_listing(vault_root)
        files = [name for name in listing.files_named(collections.MANIFEST_FILENAME)
                 if collections._portable_path_key(name) not in ours]  # noqa: SLF001
        files += [name for name in listing.files_under(kbdir.managed_join("_Schema")) if name.endswith(".yaml")]
        stamps = {name: (vault_root / name).lstat() for name in files}
        return (automatic_collection.allows_automatic(envelope.active()["proactive_capture"]),
                {name: (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size) for name, stamp in stamps.items()})

    before = seen()
    return lambda: seen() == before


def _declaring(vault_root: Path, call: Mapping[str, Any]) -> dict[str, object]:
    """For a row that declares fields: the fields as its caller wrote them, whose order the engine's JSON does not keep,
    and what a collection of its own is made from. For a whole manifest: what Python says of it."""
    if call.get("operation") in ("records.create", "plans.create"):
        return save_state_create.declared(vault_root, call)
    item, options, creates = call.get("item"), call.get("options"), call.get("new_collection") is not None
    if not isinstance(item, Mapping) or not (creates or isinstance(options, Mapping) and options.get("new_fields")):
        return {}
    return {"fields_in_order": list(item), **({"create": save_state_create.state(vault_root)} if creates else {})}


def _registered(values: PlanningValues, name: str) -> list[str]:
    """Every value of a field, one that the registry has given up too."""
    return [key.removeprefix(f"{name}.") for key in values._registered(name) if key.startswith(f"{name}.")]  # noqa: SLF001


def _plans(vault_root: Path) -> dict[str, object]:
    values, shipped = PlanningValues(vault_root), PlanningValues(None)
    defaults = planning.normalize_item({"title": "."}, vault_root=vault_root, validate_motivation=False)
    kinds, statuses = _registered(values, "kind"), _registered(values, "status")
    done = [status for status in statuses if values.planning_class(status) == "done"]
    asks_for_a_result = SimpleNamespace(schema=SimpleNamespace(fields={"results": None}))

    def parents(known: PlanningValues) -> dict[str, list[str]]:
        found = {kind: known.find("kind", kind) for kind in _registered(known, "kind")}
        return {kind: list(entry.attributes["parents"]) for kind, entry in found.items()}

    return {
        "file_titles": _file_titles(vault_root),
        "prefixes": [context_refs.stored(collections.PLAN_REF_PREFIX), collections.PLAN_REF_PREFIX],
        "defaults": {name: value for name, value in defaults.items() if name != "title"},
        "governed": {name: list(values.values(name)) for name in values.fields()},
        "required": sorted(planning._AREA_FORBIDDEN & set(values.fields())),  # noqa: SLF001
        "standings": {status: _standing(values, status) for status in statuses},
        "areas": [kind for kind in kinds if planning._is_area({"kind": kind})],  # noqa: SLF001
        "parents": parents(values),
        "shipped_parents": parents(shipped),
        "committed": [value for value in _registered(values, "commitment")
                      if planning._committed({"commitment": value})],  # noqa: SLF001
        "done": done,
        "no_result": planning.completion_advisory(vault_root, asks_for_a_result, {}, {"status": done[0]}),
    }


def _standing(values: PlanningValues, status: str) -> dict[str, list[str]]:
    """What an item of a status may be, asked of the rule for each combination of values."""
    named = (sorted(planning._LIFECYCLES), _registered(values, "commitment"), _registered(values, "horizon"))  # noqa: SLF001
    allowed = set()
    for standing in product(*named):
        item = {"status": status, **dict(zip(STANDING, standing, strict=True))}
        if not planning._status_needs(values, item, {}, None):  # noqa: SLF001
            allowed.add(standing)
    parts = [sorted({standing[at] for standing in allowed}) for at in range(len(STANDING))]
    if allowed != set(product(*parts)):
        raise ValueError(f"no list for each field says what an item of status {status} may be")
    return dict(zip(STANDING, parts, strict=True))


def _file_titles(vault_root: Path) -> list[str]:
    """The folded title of each plan that is kept in files, as `records_frame_state` gives them for records."""
    with record_governance.authorization_pass(vault_root):
        files = collections.discover_file_manifests(
            vault_root, ownership.current(vault_root), lambda path: record_governance._authorize(vault_root, path),  # noqa: SLF001
            [], listing=artifact_census.vault_listing(vault_root))
    return sorted(vault.title_key(manifest.title) for manifest in files
                  if manifest.semantic_profile == collection_profiles.PLANNING_PROFILE.name)
