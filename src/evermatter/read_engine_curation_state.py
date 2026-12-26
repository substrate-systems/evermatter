"""The ``state.curation`` part of the read engine's frame: what the reads of a curation need to know.

The engine holds no step kind, field name of a step, protected folder or registry of its own. Each value here comes from
the function or constant that ``commands.op_maintain_memory`` uses in the mode ``curation``;
``native/read-engine/src/curation.rs`` names what it does with each. A curation read also reads ``state.read``.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any


def _written(value: Any) -> str:
    """A part of the reply as a text, because a frame's maps do not keep the order of their keys."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _targets(root: Path) -> dict[str, Any]:
    """The paths that a curation may name (``curation.normalize_target_path``)."""
    from . import curation, kbdir, trash_metadata

    bound = kbdir.bound()
    outside = [kbdir.IMPORT_STAGE_DIRNAME, *bound.unmanaged] if bound.layout is kbdir.Layout.ROOT else []
    return {
        "protected": sorted(curation.PROTECTED_TREES),
        "append_only": sorted(curation._FOLD_TREES),  # noqa: SLF001
        "trash": trash_metadata.TRASH_SUBPATH,
        "outside": sorted(outside),
    }


def _work_item() -> dict[str, Any]:
    from . import curation, memory_refs

    return {
        "most_pages": curation.MAX_WORK_ITEM_PAGES,
        "most_chars": inspect.signature(curation.work_item).parameters["max_chars_per_page"].default,
        "refs": list(memory_refs.REF_PREFIXES),
        "step_schemas": _written(curation.step_schemas()),
    }


#: The identities of each vault's registries and the note types whose pages are compiled, with the overlays that they were read from.
_KEPT: dict[Path, tuple[list[dict[str, str | None]], list[list[str | None]] | None]] = {}

#: The one registry identity that the engine makes itself, from the files that its own window holds.
_SCHEMAS = "schemas"


def _registries(root: Path) -> dict[str, Any]:
    """The identity of each registry in Python's order, and the files whose hashes make the one that the engine makes.

    ``ids`` is null when a registry does not load. Python then words the error.
    """
    from . import curation, kbdir, note_types, semantic_language_registry
    from . import read_engine_search_state as search_state

    for _attempt in range(search_state._ATTEMPTS):  # noqa: SLF001
        overlays = search_state._overlays(root)  # noqa: SLF001
        kept = _KEPT.get(root)
        if kept is None or kept[0] != overlays:
            try:
                read = curation.registry_identities(root)
            except ValueError:
                ids = None
            else:
                ids = [[name, None if name == _SCHEMAS else identity] for name, identity in read.items()]
            kept = overlays, ids, sorted(note_types.Basis(root).keys(note_types.compiled))
            if overlays != search_state._overlays(root):  # noqa: SLF001
                continue
            _KEPT[root] = kept
        return {
            "overlays": overlays,
            "ids": kept[1],
            "compiled": kept[2],
            "registry": semantic_language_registry.registry_path(root).relative_to(root).as_posix(),
            "contracts": kbdir.managed_join("_Schema/contracts/"),
        }
    raise search_state.OverlayMoved("a vocabulary overlay changed during each read")


def _shape(schema: dict[str, Any]) -> Any:
    """What one field of an edit holds, in the words of ``plan.rs``. A null is never stored, so only the other kind is."""
    others = [branch for branch in schema.get("anyOf", ()) if branch.get("type") != "null"]
    if len(others) == 1:
        return _shape(others[0])
    kind = schema.get("type")
    if "enum" in schema:
        return {"one_of": schema["enum"]}
    if kind == "array":
        items = _shape(schema["items"])
        return "texts" if items == "text" else {"items": items}
    if kind == "object":
        return _operation(schema)
    plain = {"string": "text", "boolean": "flag", None: "any"}
    if others or kind not in plain:
        raise ValueError(f"the frame has no word for the shape {schema!r}")
    return plain[kind]


def _operation(schema: dict[str, Any]) -> dict[str, Any]:
    """The fields of one edit, and those that its stored form always has: a default that is not null is written out."""
    fields = schema["properties"]
    written = {name for name, field in fields.items() if field.get("default") is not None}
    return {
        "fields": {name: _shape(field) for name, field in fields.items()},
        "written": sorted(written | set(schema.get("required", ()))),
    }


def _edits() -> dict[str, Any]:
    """Each kind of edit as ``edit_operations.EDIT_OPERATION_ADAPTER`` stores it."""
    from . import edit_operations

    return {
        "kinds": {
            kind: _operation(edit_operations.inline_schema(model.model_json_schema()))
            for kind, model in edit_operations.OPERATION_MODELS.items()
        },
        # `BatchReplaceItem.reject_no_op`: an item that changes nothing is refused.
        "differ": ["old_string", "new_string"],
        # `curation._validate_args`: this kind may name an append-only page, and each edit names the hash that it read.
        "append_only": "patch_frontmatter",
        "hash": "expected_hash",
    }


def _steps() -> dict[str, dict[str, Any]]:
    """Each step kind that the engine reads, with what ``curation._validate_args`` asks of its arguments.

    A kind that is not here goes back: a fold, a kind of a collection, an original, a private inverse, and the two that no
    plan can hold yet (``curation._require_plan_relocation_history``).
    """
    from . import curation

    text, line = {"text": curation.MAX_PLAN_BYTES}, {"line": curation.MAX_WHY_CHARS}
    title = {"text": curation.MAX_TITLE_CHARS}
    # nosemgrep: ep-word-set -- the closed step kinds of `curation`, each with the check that its validator makes.
    checks: dict[str, dict[str, Any]] = {
        "create-note": {"title": title, "content": text},
        "create-entity": dict.fromkeys(("entity_type", "name", "summary", "registry_scope"), text),
        "accept-relation": {
            "ref": text, "expected_hash": {"hash": 64}, "why": {"line": curation.MAX_PLAN_BYTES},
            "expected_fingerprint": {"hash": 24},
        },
        "edit": {"path": "page", "why": line, "operation": "edit"},
        "supersede": {"old_path": "page", "content": text, "title": title},
        "move": {"old_path": "page", "new_path": "page", "fields": "fields", "project_folders": "unread"},
        curation.REPOINT_STEP_KIND: {"referrers": "pages"},
    }
    placed = {"create-note": "new", "move": "moved"}
    pointer = {"prepared": {"pointer": True}}

    def leaf(kind: str) -> str:
        return curation._witness_basis(  # noqa: SLF001
            run_identity="", plan_identity="", ordinal=0, step={"kind": kind, "step_id": ""}, operation_identity="",
            binding={"path": ""},
        )["leaf_identity"]

    return {
        kind: {
            "required": sorted(curation._REQUIRED_FIELDS[kind]),  # noqa: SLF001
            "allowed": sorted(curation._ARG_FIELDS[kind]),  # noqa: SLF001
            "checks": asked,
            "leaf": leaf(kind),
            "undone_by": curation.compensation_kind(kind),
            "pointer_undone_by": curation.compensation_kind(kind, pointer),
            "renames": kind in curation._RENAME_STEP_KINDS,  # noqa: SLF001
            "rewrites": kind in curation._REWRITE_STEP_KINDS,  # noqa: SLF001
            "repoints": kind == curation.REPOINT_STEP_KIND,
            # `_step_instances` asks each of these for the private instance that it selects.
            "selects_instance": kind == "create-entity",
            "places": placed.get(kind),
        }
        for kind, asked in checks.items()
    }


def _runs(root: Path) -> dict[str, Any]:
    """Where the runs are, and what a sealed plan may hold (``curation.validate_forward_plan``)."""
    from . import curation

    return {
        "folder": curation.CurationStore(root).root.relative_to(root).as_posix(),
        "most_bytes": curation.MAX_SEALED_BYTES,
        "plan_bytes": curation.MAX_PLAN_BYTES,
        "most_steps": curation.MAX_STEPS,
        "derived_steps": curation.MAX_DERIVED_STEPS,
        "derived_by": sorted(curation.DERIVED_BY),
        "title_chars": curation.MAX_TITLE_CHARS,
        "why_chars": curation.MAX_WHY_CHARS,
        "committed": sorted(curation.COMMITTED_OUTCOMES),
        "steps": _steps(),
        "edits": _edits(),
    }


def _preview(root: Path) -> dict[str, Any]:
    """What a preview says beside the plan: its samples, its warning, and what the ownership question asks."""
    from . import (
        curation,
        envelope,
        find_corpus,
        ownership_review,
        path_mentions,
        read_engine_queue_state,
        semantic_authoring,
        structure_promotion,
    )
    from .vocabulary import instances, registry

    try:
        private = instances.configuration(root) is not None
    except registry.RegistryError:
        # Each step's selection is refused then, so no plan is bound to an instance.
        private = False
    try:
        asks = envelope.active().get("structural_suggestions") != "off"
    except Exception:  # noqa: BLE001 -- as `ownership_review.preview_question`: a preview never fails for its question
        asks = False
    routes = semantic_authoring.AUTHORING_CONTRACT.routes
    before, after = ownership_review.PLAN_ANSWERS.split("{named}")
    lead = [routes[name] for name in ("ownership_question", "ownership_test", "ownership_deferral")]
    return {
        "sample": curation.SUMMARY_SAMPLE,
        "unchecked": path_mentions.NOT_CHECKED,
        "private_instances": private,
        "question": {
            "category": ownership_review.CATEGORY,
            "kind": ownership_review.KIND,
            "named_steps": ownership_review.PLAN_NAMED_STEPS,
            "before": " ".join([*lead, before]),
            "after": after,
            "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
            "breadth": sorted(structure_promotion.BREADTH_TAGS),
            "decisions": read_engine_queue_state._decisions(root),  # noqa: SLF001
        } if asks else None,
    }


def _defaults() -> dict[str, Any]:
    """``op_maintain_memory``'s own parameters, so an argument that the engine does not read is known by its default."""
    from . import commands

    parameters = inspect.signature(commands.op_maintain_memory).parameters
    return {name: held.default for name, held in parameters.items() if name != "vault_root" and held.default is not None}


def curation_frame_state(vault_root: Path | str) -> dict[str, Any]:
    """The frame's ``state.curation`` for the vault at ``vault_root``."""
    root = Path(vault_root)
    return {
        "defaults": _defaults(),
        "preview": _preview(root),
        "registries": _registries(root),
        "runs": _runs(root),
        "targets": _targets(root),
        "work_item": _work_item(),
    }
