"""What the read engine needs beside the vault's files to answer what an episode holds.

The engine holds no route, step kind, disposition, limit or guidance text of its own. Each value here comes from the
constant or the function that `episode_model`, `episode_workflow` and `curation` use, so the two cannot drift. The
checks of a step's arguments (`_STEPS`) are the exception: `curation._validate_args` holds them as code, and this module
states them as rows. A step kind without a row goes back to Python.
"""

from __future__ import annotations

import os
import types
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

from . import curation, edit_operations, kbdir, memory_refs, note_types, query_data, trash_metadata
from . import episode_materials as materials
from . import episode_model as model
from . import episode_store as store
from . import episode_workflow as workflow
from .governance.principal import effective_principal
from .writer_lease import active_manager

_WHY = {"field": "why", "rule": "text", "most": curation.MAX_WHY_CHARS, "line": True}


def _text(field: str, most: int = curation.MAX_PLAN_BYTES) -> dict[str, Any]:
    return {"field": field, "rule": "text", "most": most, "line": field.endswith("why")}


def _rule(rule: str, *fields: str) -> list[dict[str, Any]]:
    return [{"field": field, "rule": rule} for field in fields]


_TITLE = _text("title", curation.MAX_TITLE_CHARS)
_COLLECTION = _text("collection", 2048)
#: What `curation._validate_args` asks of each argument, by the kind of the step. The kinds that keep an original, move,
#: delete, fold or rewrite pages have no row.
_STEPS: dict[str, list[dict[str, Any]]] = {
    "create-note": [_TITLE, _text("content")],
    "create-entity": [_text(field) for field in ("entity_type", "name", "summary", "registry_scope")],
    "accept-relation": [
        *(_text(field) for field in ("ref", "expected_hash", "why", "expected_fingerprint")),
        *_rule("hash64", "expected_hash"), *_rule("hash24", "expected_fingerprint"),
    ],
    "edit": [*_rule("path", "path"), _WHY, *_rule("operation", "operation")],
    curation.OBSERVE_UNIT_STEP_KIND: [*_rule("path", "path"), _WHY, *_rule("observation", "observation")],
    "supersede": [*_rule("path", "old_path"), _text("content"), _TITLE],
    "append-record": [
        _COLLECTION, *_rule("object", "item"), _text("item_key", 512), *_rule("string", "body"), _WHY,
        *_rule("hash64", "expected_container_hash"),
    ],
    "update-record": [
        _COLLECTION, *_rule("object", "changes"), _text("item_key", 512), _WHY,
        *_rule("hash64", "expected_container_hash", "expected_item_version"),
    ],
    "add-plan": [_COLLECTION, _WHY, *_rule("object", "item"), *_rule("hash64", "expected_container_hash")],
    "update-plan": [
        _COLLECTION, _WHY, *_rule("object", "changes"), _text("plan_id", 512),
        *_rule("hash64", "expected_container_hash", "expected_item_version"),
    ],
    "triage-plan": [
        _COLLECTION, _WHY, *_rule("object", "transition"), _text("plan_id", 512),
        *_rule("hash64", "expected_container_hash", "expected_item_version"),
    ],
}


def _leaf_identity(kind: str) -> str:
    """The name that a witness gives the writer of a step (`curation._witness_basis`)."""
    return curation._witness_basis(  # noqa: SLF001
        run_identity="", plan_identity="", ordinal=0, step={"kind": kind, "step_id": ""}, operation_identity="",
        binding={"path": ""},
    )["leaf_identity"]


def _steps() -> dict[str, Any]:
    return {
        kind: {
            "fields": sorted(curation._ARG_FIELDS[kind]),  # noqa: SLF001
            "required": sorted(curation._REQUIRED_FIELDS[kind]),  # noqa: SLF001
            "checks": checks,
            "collection": kind in curation.COLLECTION_STEP_KINDS,
            "planning": kind in curation.PLANNING_STEP_KINDS,
            "leaf_identity": _leaf_identity(kind),
        }
        for kind, checks in _STEPS.items()
    }


def _shape(annotation: Any) -> dict[str, Any] | None:
    """The rule by which pydantic takes a value of this annotation as it is, or None for one without a rule here."""
    arms = get_args(annotation) if get_origin(annotation) in (Union, types.UnionType) else (annotation,)
    plain = [arm for arm in arms if arm is not type(None)]
    if len(plain) != 1:
        return None
    (arm,) = plain
    shape: dict[str, Any] = {"nullable": len(arms) > 1}
    if get_origin(arm) is Literal:
        return shape | {"rule": "choice", "choices": list(get_args(arm))}
    if get_origin(arm) is list:
        (item,) = get_args(arm)
        item = get_args(item)[0] if get_args(item) else item
        if item is str:
            return shape | {"rule": "strings"}
        return shape | {"rule": "items", "items": _fields(item)} if hasattr(item, "model_fields") else None
    rule = {str: "string", bool: "flag", Any: "any"}.get(arm)
    return shape | {"rule": rule} if rule else None


def _fields(owner: Any) -> dict[str, Any] | None:
    fields: dict[str, Any] = {}
    for name, field in owner.model_fields.items():
        shape = _shape(field.annotation)
        if shape is None:
            return None
        fields[name] = shape | {
            "required": field.is_required(), "default": None if field.is_required() else field.default,
        }
    return fields


def _operations() -> dict[str, Any]:
    """The fields of each edit operation, out of the models that `curation` validates one with."""
    shapes = {
        str(kind): _fields(owner) for kind, owner in edit_operations._OPERATION_MODELS.items()  # noqa: SLF001
    }
    return {kind: fields for kind, fields in shapes.items() if fields is not None}


def _observation() -> list[str]:
    """The fields of an observed unit, as `curation._validate_args` takes them from the writer itself."""
    from inspect import signature

    from .observe_memory import observe_memory

    fixed = {"vault_root", "path", "operation", "reason", "today", "transition_token"}
    return sorted(set(signature(observe_memory).parameters) - fixed)


def _routes() -> dict[str, Any]:
    return {
        route: {
            "kinds": sorted(model._ROUTE_KINDS.get(route, ())),  # noqa: SLF001
            "no_effect": route in model._NO_EFFECT_ROUTES,  # noqa: SLF001
            "adapter_pending": route in model._ADAPTER_PENDING_ROUTES,  # noqa: SLF001
            "optional_leaf": route in model._OPTIONAL_LEAF_ROUTES,  # noqa: SLF001
            "captures": route != "no_capture",
        }
        for route in sorted(model._ROUTES)  # noqa: SLF001
    }


def _dispositions() -> dict[str, Any]:
    """What each disposition leaves to do, as `episode_model._pending` answers it for a candidate without a leaf."""

    def pending(value: str) -> bool:
        candidate = {"candidate_id": value, "disposition": {"value": value}, "proposal": {"route": None}, "leaves": []}
        return bool(model._pending({"candidates": [candidate]}))  # noqa: SLF001

    return {
        value: {"routed": value == "routed", "pending": pending(value)}
        for value in sorted(model._DISPOSITIONS)  # noqa: SLF001
    }


def _rules() -> dict[str, Any]:
    managed = kbdir.bound()
    return {
        "limits": {
            "state_bytes": model.MAX_STATE_BYTES,
            "plan_bytes": curation.MAX_PLAN_BYTES,
            "title_chars": curation.MAX_TITLE_CHARS,
            "input_revisions": model.MAX_INPUT_REVISIONS,
            "about": model.MAX_INPUT_ABOUT,
            "attestations": model.MAX_ATTESTATIONS,
            "effect_history": model.MAX_EFFECT_HISTORY,
            "attempts": model.MAX_ATTEMPTS,
            "material_bytes": materials.MAX_BYTES,
            "material_items": materials.MAX_ITEMS,
            "material_rows": materials.MAX_ROWS,
            "parsed_rows": query_data.MAX_PARSED_ROWS,
        },
        "evidence_scheme": model.MATERIAL_EVIDENCE_SCHEME,
        "locator_kind": materials._LOCATOR["properties"]["kind"]["const"],  # noqa: SLF001
        "ref_prefixes": list(memory_refs.REF_PREFIXES),
        # The two closed sets that `episode_model` spells inside `_proposal` and `_leaf`.
        "completeness": ["complete", "truncated", "missing"],  # nosemgrep: ep-word-list -- closed proposal tokens
        "representations": ["original", "reading"],  # nosemgrep: ep-word-list -- closed material tokens
        "routes": _routes(),
        "dispositions": _dispositions(),
        "steps": _steps(),
        "operations": _operations(),
        "observation": _observation(),
        "append_only_operation": "patch_frontmatter",
        "trees": {
            "prefix": kbdir.managed_join(""),
            "outside": sorted({kbdir.IMPORT_STAGE_DIRNAME, *managed.unmanaged}) if managed.layout is kbdir.Layout.ROOT else [],
            "root": managed.layout is kbdir.Layout.ROOT,
            "protected": sorted(curation.PROTECTED_TREES),
            "append_only": sorted(curation._FOLD_TREES),  # noqa: SLF001
            "typed": "workflow-contract/",
            "trash": trash_metadata.TRASH_SUBPATH,
        },
    }


def episode_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.episode``, built anew for each call: the workflow's switch is read from the environment."""
    root = Path(vault_root)
    folder = curation.CurationStore(root).root.parent
    lock = active_manager()._mutation_coordinator_for(root).lock_path  # noqa: SLF001
    return {
        "audience": effective_principal().audience_id,
        "enabled": workflow.enabled(),
        # The lock that `EpisodeStore._guard` takes.
        "lock": str(lock),
        "folder": folder.relative_to(root).as_posix(),
        "journal_bytes": store.MAX_JOURNAL_BYTES,
        "transitions": store.MAX_TRANSITIONS,
        "artifact_bytes": curation.MAX_SEALED_BYTES,
        "rules": _rules(),
        "committed": sorted(curation.COMMITTED_OUTCOMES),
        "sink": {
            "clusters": workflow.SINK_CLUSTERS,
            "guidance": workflow.SINK_GUIDANCE,
            "exempt_types": list(note_types.Basis(root).keys(note_types.sink_exempt)),
            "exempt_tags": sorted(workflow.SINK_EXEMPT_TAGS),
        },
    }


__all__ = ["episode_frame_state"]
