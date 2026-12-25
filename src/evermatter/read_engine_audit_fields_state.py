"""The ``state.audit.fields`` part of the read engine's frame, for the checks that read a page's fields and tags.

Each value comes from the registry, the constant or the function that ``audit`` itself uses.
``native/read-engine/src/audit/fields.rs`` names what it does with each. None is the result of a read of the pages.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import yaml

from . import capabilities, vault
from .vault import read_bytes_without_pinning

#: The part that each check reads. ``owner_relation_missing``, ``relation_registry``, ``relation_generic_share`` and
#: ``relation_debt`` also read ``state.search``.
_PARTS: dict[str, tuple[str, ...]] = {
    "tag_inconsistency": (),
    "frontmatter_compliance": ("compliance", "projects"),
    "entity_type_unregistered": ("entities",),
    "relationship_role_unmapped": ("roles",),
    "unregistered_project_key": ("projects",),
    "project_binding": ("projects",),
    "owner_relation_missing": ("owner",),
    "relation_registry": ("relations",),
    "relation_generic_share": ("share",),
    "relation_debt": ("debt",),
    "path_variants": (),
    "outside_name_advice": (),
}

#: The categories that these checks answer.
CATEGORIES = frozenset(_PARTS)


class RegistryMoved(ValueError):
    """A registry changed during each read of it."""


def _source(root: Path, path: str) -> dict[str, str | None]:
    """A registry's file with the digest of the bytes that a reader of it gets now, or None when there is no file."""
    try:
        body = read_bytes_without_pinning(root / path, root)
    except FileNotFoundError:
        return {"path": path, "sha256": None}
    return {"path": path, "sha256": hashlib.sha256(body).hexdigest()}


def _steady(root: Path, paths: list[str], build: Callable[[], dict[str, Any] | None]) -> dict[str, Any] | None:
    """``build()`` beside the digests of the registries' files, all of one moment. None where Python cannot read one."""
    for _attempt in range(3):
        try:
            sources = [_source(root, path) for path in paths]
            built = build()
            if sources != [_source(root, path) for path in paths]:
                continue
        except (OSError, ValueError):
            return None
        return None if built is None else {"sources": sources, **built}
    raise RegistryMoved(f"{', '.join(paths)} changed during each read")


def _overlays(root: Path, *specs: Any) -> list[str] | None:
    """The files of the registries that every page of this vault reads, or None when a page can select its own."""
    from .vocabulary import instances

    try:
        if instances.configuration(root) is not None:
            return None
        return [instances.selected_overlay(root, spec) for spec in specs]
    except (OSError, ValueError):
        return None


def _projects(root: Path) -> dict[str, Any] | None:
    from . import project_keys

    relpath = project_keys.registry_relpath(root)
    target = "<remote URL or folder path>"
    unbind = capabilities.active_call_text("schema_memory", {"operation": "unbind-project", "target": target})
    bind = capabilities.active_call_text(
        "schema_memory", {"operation": "bind-project", "project": "<project key>", "target": target}
    )
    # The words of `audit._check_project_bindings`.
    fix = (
        f"Keep it on one project. Remove it from every project with {unbind}, then list it on the one that should "
        f"serve it with {bind}; or edit the registry by hand."
    )

    def build() -> dict[str, Any] | None:
        registry = project_keys.load_project_registry(root)
        try:
            data = yaml.safe_load(read_bytes_without_pinning(root / relpath, root).decode("utf-8")) or {}
        except FileNotFoundError:
            data = None
        except yaml.YAMLError:
            return None
        # A damaged registry gives Python a shipped set, which is no reading of this file.
        if data is not None and project_keys._registry_from_data(data) is None:  # noqa: SLF001
            return None
        return {
            "keys": sorted(registry.project_to_folder), "tenant_scoped": sorted(registry.tenant_scoped),
            "bindings": list(registry.binding_findings()), "binding_fix": fix,
        }

    return _steady(root, [relpath], build)


#: Texts that stand for a page's path and a field's name in a call. The engine writes the real ones there.
_PATH, _FIELD = "page-0c1d", "field-0c1d"


def _patch_call() -> list[str] | None:
    """The call that adds a field to a page, cut where its path and the field's name stand."""
    call = capabilities.active_call_text("edit_memory", {
        "path": _PATH, "why": "<why>",
        "operation": {"kind": "patch_frontmatter", "field": _FIELD, "value": "<value>"},
    })
    before, path, rest = call.partition(repr(_PATH))
    between, field, after = rest.partition(repr(_FIELD))
    whole = path and field and not any(text in piece for text in (_PATH, _FIELD) for piece in (before, between, after))
    return [before, between, after] if whole else None


def _compliance(root: Path) -> dict[str, Any] | None:
    """What the entries of the note types and the statuses ask of a page."""
    from . import lifecycle_statuses, note_types
    from .vocabulary import registry

    paths = _overlays(root, note_types.SPEC, lifecycle_statuses.SPEC)
    call = _patch_call()
    if paths is None or call is None:
        return None

    def build() -> dict[str, Any] | None:
        types, statuses = registry.load(note_types.SPEC, root), registry.load(lifecycle_statuses.SPEC, root)
        if types.findings or statuses.findings:
            return None
        return {
            "type_field": vault.TYPE_FIELD,
            "status_field": "status",
            "excluded": sorted(vault.EXCLUDED_FRONTMATTER_FIELDS),
            "types": {
                key: {
                    "manifest": note_types.collection_manifest(entry), "connectable": note_types.connectable(entry),
                    "required": list(entry.required_frontmatter), "projects_only": entry.projects_only,
                }
                for key, entry in types.typed.types.items()
            },
            "statuses": sorted({
                registry.token(spelling)
                for entry in statuses.entries.values() for spelling in (entry.key, entry.label, *entry.aliases)
            }),
            "call": call,
        }

    return _steady(root, paths, build)


def _compact(value: Any) -> str:
    """A part of a reply with its own order of keys, which the frame's JSON would lose."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _entities(root: Path) -> dict[str, Any] | None:
    """What decides whether an entity type is registered, and what a proposal of a new one repeats."""
    from . import entity_types

    paths = _overlays(root, entity_types.SPEC)
    if paths is None:
        return None
    save = capabilities.active_call_text("schema_memory", {
        "operation": "save-entity-types", "proposal": "<meta.proposal>",
        "why": "<reason>", "expected_hash": "<meta.expected_hash>",
    })

    def payload(definition: entity_types.EntityTypeDefinition) -> dict[str, Any]:
        # The fields that `audit._check_unregistered_entity_types` repeats, in its order.
        fields = {
            "folder": definition.folder, "label": definition.label, "aliases": list(definition.aliases),
            "cue_nouns": list(definition.cue_nouns), "capture_guidance": definition.capture_guidance,
        }
        if definition.optional_frontmatter:
            fields["optional_frontmatter"] = list(definition.optional_frontmatter)
        if definition.parent is not None:
            fields["parent"] = definition.parent
        if definition.status != "active":
            fields["status"] = definition.status
        if definition.replaced_by is not None:
            fields["replaced_by"] = definition.replaced_by
        return fields

    def build() -> dict[str, Any] | None:
        registry = entity_types.load_entity_types(root)
        current = {key: payload(definition) for key, definition in registry.extensions.items()}
        facets = {
            key: {facet.name: facet.as_dict() for facet in declared} for key, declared in registry.facets.items()
        }
        whole = {"schema_version": entity_types.EXTENSION_SCHEMA_VERSION, "entity_types": current}
        if facets:
            whole["facets"] = facets
        # Each finding on what the vault has would join the ones on a new entry.
        if registry.findings or entity_types.validate_proposal(whole):
            return None
        every = (*registry.core.values(), *registry.extensions.values())
        token = entity_types.normalize_entity_token
        return {
            "folder": entity_types.ENTITIES_FOLDER,
            "known": sorted({*registry.by_id, *registry.by_alias, *map(token, registry.by_folder)}),
            "folders": sorted(registry.by_folder),
            "core": {
                folder: owner.id for folder, owner in registry.by_folder.items() if owner.id in registry.core
            },
            "occupied": sorted({definition.folder.casefold() for definition in every}),
            "owners": {
                token(value): definition.id
                for definition in every
                for value in (definition.id, definition.label, definition.folder, *definition.aliases)
                if token(value) or definition.id in registry.core
            },
            "extensions": sorted(registry.extensions),
            "current": _compact(current),
            "facets": _compact(facets) if facets else None,
            "schema_version": entity_types.EXTENSION_SCHEMA_VERSION,
            "unsafe_chars": "".join(sorted(entity_types._RESERVED_PATH_CHARS)),  # noqa: SLF001
            "devices": sorted(entity_types._RESERVED_WINDOWS_NAMES),  # noqa: SLF001
            "hash": registry.extension_hash,
            "save": save,
        }

    return _steady(root, paths, build)


def _roles(root: Path) -> dict[str, Any] | None:
    """What decides whether a `relationship` names a role, and what a proposal of a new role must keep."""
    # The length of a key is the literal of `relationship_roles.role_proposal`.
    from . import audit, entity_types, note_types, relationship_roles
    from .vocabulary import registry

    paths = _overlays(root, relationship_roles.SPEC)
    if paths is None:
        return None
    save = capabilities.active_call_text("schema_memory", {
        "operation": "save", "subject": relationship_roles.SPEC.name, "proposal": "<meta.proposal>",
        "why": "<reason>", "expected_hash": "<meta.expected_hash>",
    })

    def build() -> dict[str, Any] | None:
        snapshot = registry.load(relationship_roles.SPEC, root)
        if snapshot.findings:
            return None
        return {
            "folder": entity_types.ENTITIES_FOLDER,
            "hubs": sorted(note_types.entity_hub_keys()),
            "forms": sorted(relationship_roles.load(root).by_value),
            "keys": sorted(snapshot.entries),
            "most_words": relationship_roles.MAX_FORM_TOKENS,
            "most_chars": relationship_roles.MAX_FORM_CHARS,
            "most_key": 64,
            "examples": audit._UNMAPPED_ROLE_EXAMPLES,  # noqa: SLF001
            "hash": snapshot.content_hash,
            "save": save,
        }

    return _steady(root, paths, build)


#: The names that an export leaves out, as the rules of `vault_portability` spell them. A test compares each one with
#: `classify_artifact` and fails for a name of a rule that is not here.
_LEFT_OUT = {
    "tops": ["logs", "runtime-logs", "hosted-init-operations", "tmp"],
    "parts": ["credentials", "secrets", "models"],
    "part_ends": [".frames"],
    "names": [
        "lock", "mutation.guard", "thumbs.db", "hosted-lifecycle-state.json",
        *(f"{name}{end}" for name in ("hosted-security.sqlite", "writer-leases.sqlite") for end in ("", "-wal", "-shm")),
        *(
            f"{stem}{end}"
            for stem in ("service-credential", "oauth-token", "session-token", "encryption-key", "master-key")
            for end in ("", ".json", ".yaml", ".yml", ".txt")
        ),
    ],
    "starts": [],
    "ends": [
        ".pem", ".key", ".p12", ".pfx", ".jwk", ".tmp", ".partial", ".lock", ".lck", ".swp", ".bak", "~",
    ],
    "framed": [("idempotency-", end) for end in (".sqlite", ".sqlite-wal", ".sqlite-shm")],
}


def _variants() -> dict[str, Any]:
    """What tells like names apart, and which of them an export carries."""
    from . import extraction_parts, restore_journal, source_taxonomy
    from .kbdir import managed_join

    return {
        "sources": managed_join(source_taxonomy.SOURCES_ROOT),
        "preview": capabilities.active_call_text("maintain_memory", {"mode": "path-variants"}),
        "export": {
            **_LEFT_OUT,
            "tops": [*_LEFT_OUT["tops"], restore_journal.DIRECTORY],
            "hidden_tops": [".exomem"],
            "hidden_ends": [extraction_parts.FOLDER_SUFFIX],
        },
    }


def _advice() -> dict[str, Any]:
    from .vault_store import name_advice

    return {"key_prefix": name_advice.KEY_PREFIX, "folder": "folder", "vocabulary": "vocabulary"}


def _owner(root: Path) -> dict[str, Any] | None:
    """Which page is the owner's, which pages are asked for a relation to it, and which relations are one."""
    from . import (
        access,
        context_catalogue,
        entity_types,
        lifecycle_statuses,
        note_types,
        owner_relation_review,
        page_fields,
        relation_registry,
        traversal_profiles,
    )
    from .read_engine_search_state import _statuses

    paths = _overlays(root, relation_registry.SPEC, entity_types.SPEC, note_types.SPEC, lifecycle_statuses.SPEC)
    if paths is None or context_catalogue.disabled() or len(page_fields.identity_fields(root)) != 1:
        return None
    _fingerprint, tiers, closed = access._policy_state(root)  # noqa: SLF001
    # A folder that takes no edit leaves its pages out, by a rule that only Python has.
    if closed or tiers["readonly"]:
        return None

    def build() -> dict[str, Any] | None:
        types, relations = entity_types.load_entity_types(root), relation_registry.load_registry(root)
        if types.findings or relations.findings:
            return None
        every = (*relations.core, *relations.extensions)
        plan = traversal_profiles.relation_query_plan(
            relations, [key for key in every if relations.is_specific(key) and key != relations.link_key],
        )
        spelled = sorted({*types.by_id, *types.by_alias, *types.by_folder})
        token = entity_types.normalize_entity_token
        [live] = (name for name in lifecycle_statuses.CLASSES if lifecycle_statuses.Classification(name).live)
        return {
            "catalogue": context_catalogue.SIDECAR_NAME,
            "schema": context_catalogue.SCHEMA_VERSION,
            "built": context_catalogue._built_basis(),  # noqa: SLF001
            "marked": sorted({token(name) for name in spelled if types.carries_self_mark(name)}),
            "asked": sorted({
                token(name) for name in spelled
                if owner_relation_review.FIELD in types.resolve(name).optional_frontmatter
            }),
            "field": owner_relation_review.FIELD,
            "folder": entity_types.ENTITIES_FOLDER,
            "kinds": sorted(note_types.Basis(root).keys(note_types.entity_role)),
            "statuses": {name: status.require() for name, status in _statuses(root).items()},
            "live": live,
            "specific": sorted(
                key for key in every
                if key in plan.exact_keys | plan.replacement_keys
                or relations.definition(key).parent in plan.parent_keys
            ),
            "shown_chars": owner_relation_review._SHOWN_CHARS,  # noqa: SLF001
            "due": dt.date.min.isoformat(),
        }

    return _steady(root, paths, build)


def _relations(root: Path) -> dict[str, Any] | None:
    """What the registry of the relations says of itself and of each relation that a page can write."""
    from . import relation_registry
    from .kbdir import managed_join

    paths = _overlays(root, relation_registry.SPEC)
    if paths is None:
        return None
    infer = capabilities.active_call_text("schema_memory", {"subject": "relations", "operation": "infer"})

    def build() -> dict[str, Any]:
        registry = relation_registry.load_registry(root)
        return {
            # The fields of `audit._check_relation_registry`.
            "findings": [
                {
                    "severity": str(item.get("severity") or "warning"),
                    "path": str(item.get("path") or managed_join("")),
                    "detail": str(item.get("detail") or item.get("code") or "relation registry finding"),
                    "meta": _compact(item),
                }
                for item in registry.findings
            ],
            "fix": f"Review corpus evidence with {infer} and save a complete, hash-guarded proposal.",
            "labels": sorted({*registry.keys, *registry.aliases}),
            "relations": {
                key: {
                    "deprecated": definition.status == "deprecated",
                    "written": not definition.origins or "semantic_relation" in definition.origins,
                    "source_kinds": sorted(definition.source_kinds or ()),
                    "scoped": bool(definition.projects or definition.page_types),
                }
                for key, definition in (*registry.core.items(), *registry.extensions.items())
            },
            "page": "file",
        }

    return _steady(root, paths, build)


def _share(_root: Path) -> dict[str, Any] | None:
    """How the census counts the edges of the activity log. The time of the call is in it."""
    from . import access, mode, relation_census
    from .kbdir import managed_join

    # `relation_census._new_edge_cohort` reads the window and the share this way.
    days, target = 30, 0.15
    configured = mode.read_config().get("relation_census", {})
    configured = configured if isinstance(configured, dict) else {}
    asked_days = configured.get("window_days", days)
    if type(asked_days) is int and asked_days > 0:
        days = asked_days
    asked_target = configured.get("entity_generic_review_share", target)
    if type(asked_target) in (int, float) and math.isfinite(asked_target) and 0 <= asked_target <= 1:
        target = asked_target
    now = relation_census._cohort_now()  # noqa: SLF001
    try:
        start = now - dt.timedelta(days=days)
    except OverflowError:
        return None
    census = capabilities.active_call_text("schema_memory", {"subject": "relations", "operation": "census"})
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    return {
        "log": managed_join("log.md"), "archives": managed_join("_archive/logs"), "archive": ["log-", ".md"],
        # Keeps its bytes: stored data derives from it.
        "record": "exomem-operation-v1", "version": 1,
        "window": _compact({"days": days, "from": start.isoformat(), "to": now.isoformat(), "clock": "server_utc"}),
        "days": days,
        "from": (start - epoch) // dt.timedelta(microseconds=1), "to": (now - epoch) // dt.timedelta(microseconds=1),
        "target": json.dumps(target), "percent": f"{target * 100:g}",
        "source": "atomic_operation_log_v1:live_and_rotation_archives",
        "unit": "observed_log_entries",
        "limitation": "Unlogged writes and writes without a durable server-time binding have incomplete coverage.",
        "identity_limitation": "Anonymous unit identity deltas are unavailable; counts cover stable endpoints only.",
        "classes": ["entity_to_entity", "note_to_entity", "entity_to_note"],
        "excluded": access.TIER_EXCLUDED, "governance": relation_census._GOVERNANCE_SEGMENT,  # noqa: SLF001
        "path": managed_join("index.md"),
        "fix": (
            f"Review the recorded choices through {census}. Use a specific relation when the evidence supports it; "
            "otherwise propose a relation, or keep the link in the body as a prose link. This signal never blocks a write."
        ),
    }


def _debt(root: Path) -> dict[str, Any] | None:
    """Which pages owe a link or a relation, or None while a registry has a fault."""
    from . import (
        lifecycle_statuses,
        note_types,
        read_engine_audit_dates_state,
        relation_registry,
        structure_promotion,
    )

    paths = _overlays(root, note_types.SPEC, lifecycle_statuses.SPEC, relation_registry.SPEC)
    if paths is None:
        return None

    def build() -> dict[str, Any] | None:
        standing = read_engine_audit_dates_state.dates_state(root, ())
        if standing["statuses"] is None:
            return None
        basis = note_types.Basis(root)
        return {
            "standing": standing,
            "endpoints": sorted(
                key for key in basis.keys(note_types.governed_endpoint)
                if basis.selects(key, note_types.governed_endpoint)
            ),
            "suffixes": sorted(structure_promotion.BREADTH_SLUG_SUFFIXES),
            "tags": sorted(structure_promotion.BREADTH_TAGS),
        }

    return _steady(root, paths, build)


def fields_state(root: Path, categories: Collection[str] | None = None) -> dict[str, Any]:
    """The frame's ``state.audit.fields`` for the categories of a call, or for every check without them. A part that no
    named check reads is None."""
    named = CATEGORIES if categories is None else CATEGORIES & set(categories)
    read = {part for category in named for part in _PARTS[category]}
    builders = {
        "projects": _projects, "compliance": _compliance, "entities": _entities, "roles": _roles, "owner": _owner,
        "relations": _relations, "share": _share, "debt": _debt,
    }
    parts = {name: build(root) if name in read else None for name, build in builders.items()}
    return {**parts, "variants": _variants(), "advice": _advice()}
