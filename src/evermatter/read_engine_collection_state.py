"""The ``collection`` part of a read engine frame: an inspection of one collection, or the reply to ``describe``.

``native/read-engine/src/collection/mod.rs`` names what it does with each value. The engine reads the collection from
the store itself, so this part holds only what the store does not: limits, fixed texts, closed sets, the release, and
the pages that wait for a row, which Python counts from the due state.
"""

from __future__ import annotations

import itertools
import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import (
    collection_profiles,
    memory_refs,
    mutation_terminal,
    planning_values,
    query_compat,
    record_governance,
    vault,
)
from . import structured_collections as collections
from .collection_store import ownership, preview, reference_index, runtime, summary
from .governance import artifact_census, connector_boundary, lifecycle, policy, principal
from .query_engine import sql_policy, sql_views

#: The longest inspection of a plan that its closed contract lets pass (`planning._valid_inspection`).
_PLAN_BYTES = 64 * 1024


def _compact(value: Any) -> str:
    """A value whose keys keep their order: the engine's own maps sort theirs."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _ignored_recipes() -> dict[str, dict[str, str]]:
    """What an inspection says of each set of recipes that the summary view mode ignores."""
    texts = {}
    names = collections.PER_ITEM_RECIPES
    for size in range(1, len(names) + 1):
        for ignored in itertools.combinations(names, size):
            # Only a presentation of a record declares child tables, and it declares at least one.
            found = collections.ignored_recipes_diagnostic(SimpleNamespace(
                ignored_recipes=ignored, child_tables=("record_presentation",) if "record_presentation" in ignored else ()))
            texts[",".join(ignored)] = {"code": found.code, "reason": found.reason}
    return texts


def _observations(root: Path, collection: str, profile: str) -> dict[str, Any] | None:
    """What waits for a row of the collection, and the commit it was counted at. None when no stored one has the name."""
    from . import collection_refs, due_state

    def counted() -> dict[str, Any] | None:
        with record_governance.authorization_pass(root):
            writer = preview.bound_writer(root)
            try:
                selected = collection_refs.resolve_collection(root, collection, profile=profile)
                _row, manifest, _type = writer._collection(selected)  # noqa: SLF001
            except ValueError:  # a collection error is one: the call itself says what is wrong
                return None
            found = due_state.collection_observation_coverage(
                root, manifest.path, authorize_path=lambda path: record_governance._authorize(root, path))  # noqa: SLF001
            revision = writer.connection.execute(
                "SELECT value FROM store_meta WHERE key='commit_seq'").fetchone()
        return {
            "collection_id": manifest.collection_id,
            "revision": None if revision is None else int(revision[0]),
            "complete": found["complete"] is True,
            "measured": found.get("measured") is not False,
            "unreflected": list(found["unreflected"]),
            "pending": list(found["pending"]),
        }

    try:
        return runtime.read_slice(root, counted)
    except collections.CollectionError:
        return None


def _describe(root: Path, args: Mapping[str, Any], profile: str) -> str | None:
    """The reply to ``describe``, which reads no store: rendered here, for this call alone."""
    if args.get("action") != "describe" or profile != collection_profiles.RECORDS_PROFILE.name:
        return None
    from .collection_store.importer import contract
    from .query_engine import route
    from .record_memory import parse_manifest_contract

    if ownership.file_only(root):
        return None
    return _compact({**parse_manifest_contract(store_mode=True), "import": contract(), "query": route.contract()})


def collection_frame_state(
    vault_root: str | os.PathLike[str], args: Mapping[str, Any], *, profile: str, pending_saves: int,
) -> dict[str, Any]:
    """The frame's ``state.collection`` for a call of `record_memory` (``profile`` "records") or `plan_memory`
    ("planning") with these leaf arguments. ``pending_saves`` is that of `read_engine_client.records_frame_state`.
    """
    from . import read_engine_client

    root = Path(vault_root)
    tombstones = lifecycle.tombstoned_paths(root)
    owned = ownership.current(root)
    named = args.get("collection") if args.get("action") == "inspect" else None
    with record_governance.authorization_pass(root):
        files = collections.discover_file_manifests(
            root, owned, lambda path: record_governance._authorize(root, path),  # noqa: SLF001
            [], listing=artifact_census.vault_listing(root)) if named else ()
    release = {
        "tool": "govern_memory", "operations": ["propose", "commit"], "kind": "collection-fields",
        "governance_version": policy.GOVERNANCE_VERSION,
        "revoke": {"operation": "revoke", "scope": "standing", "grant_id": "the committed grant id"},
    }
    return {
        "profile": profile,
        "compared": collection_profiles.RECORDS_PROFILE.name,
        "admitted": sorted(owned.admitted),
        # A host's boundary limits what a connection reads, which changes the snapshot and the guards.
        "released": read_engine_client._released_whole(root)  # noqa: SLF001
        and connector_boundary.unrestricted(root, principal.effective_principal()),
        "tombstones": None if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones
        else sorted(value.casefold() for value in tombstones),
        "file_titles": sorted(vault.title_key(manifest.title) for manifest in files
                              if manifest.semantic_profile == profile),
        "pending_saves": pending_saves,
        "controls": sorted(mutation_terminal.CONTROL_OPERATIONS),
        # A set of texts has another order in each process, and the reply shows this one's.
        "claim_lists": list(collections._CLAIM_LISTS),  # noqa: SLF001
        "recipes": list(collections.PER_ITEM_RECIPES),
        "ignored": _ignored_recipes(),
        "limits": {
            "diagnostics": 64,
            "held": record_governance._HELD_REFERENCE_LIMIT,  # noqa: SLF001
            "observations": record_governance._OBSERVATION_REFERENCE_LIMIT,  # noqa: SLF001
            "inbound": reference_index.INBOUND_LIMIT,
            "plan_bytes": _PLAN_BYTES,
        },
        "forms": {
            "unindexed": reference_index.UNINDEXED,
            "ops": sorted(query_compat.OPS),
            "default_op": query_compat.DEFAULT_OP,
            "aggregates": sorted(collections._SAVED_VIEW_AGGREGATES),  # noqa: SLF001
            "planned": "horizon",
            "planned_values": list(planning_values.PlanningValues(root, server_side=True).values("horizon")),
            "relation": sql_views.relation("", ""),
            "name_characters": sql_views.NAME_CHARACTERS,
            "statement_bytes": sql_policy.STATEMENT_BYTES,
        },
        "capacity": _compact(summary.capacity()),
        "unknown": {reason: _compact(text) for reason, text in record_governance._UNKNOWN_COVERAGE.items()},  # noqa: SLF001
        "release": _compact(release),
        "observations": None if not isinstance(named, str) else _observations(root, named, profile),
        "describe": _describe(root, args, profile),
    }
