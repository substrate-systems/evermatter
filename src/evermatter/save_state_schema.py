"""What a door states of the vault with a save of a vocabulary registry, as `src/schema/mod.rs` reads it.

It holds what Python has in memory: the closed values of the registry's spec, the shipped entries, and the texts of the
calls that a reply names. So the engine names no registry, no key and no attribute. The overlay's own text is a page of
the store, and the engine reads it there. ``digest`` says what Python read in it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    access,
    capture_dates,
    document_forms,
    entity_recurrence,
    entity_types,
    envelope,
    kbdir,
    measurement_units,
    page_fields,
    registry_history,
    source_taxonomy,
    sync_providers,
    vocabulary_topics,
)
from .governance import lifecycle, policy
from .vault_store import rederive
from .vocabulary import contract, instances, registry, registry_specs

#: Plain words that stand in the texts where the engine puts a version and a key.
_VERSION, _KEY = "VersionOfTheRegistry", "KeyOfTheEntry"

#: What the engine knows of each adapter's own check: the check whole, as the values that its attributes may have, or
#: the fields that it reads beside the attributes. By a check of the second kind an entry may only stay as it was, and
#: the entries that are left may only be fewer: neither check finds fault with an entry that is missing.
_CHECKS: dict[Callable[..., None], dict[str, Any]] = {
    document_forms._check: {"values": {}, "paths": []},  # noqa: SLF001 - an entry of a vault has no attribute
    sync_providers._check: {  # noqa: SLF001
        "values": {"evidence": sorted(sync_providers.EVIDENCE_KINDS)}, "paths": ["value"]},
    measurement_units._check: {"reads": ["label", "aliases"]},  # noqa: SLF001
    capture_dates._check: {"reads": ["description"]},  # noqa: SLF001
}


#: What an adapter without a check of its own asks of an entry.
_NO_CHECK: dict[str, Any] = {"values": {}}


class _Grammar(NamedTuple):
    """How the engine reads and writes the overlay of an adapter's registries (`src/schema/grammar/`)."""

    #: The engine's word for it.
    name: str
    #: Whether the engine has every rule of this registry that hangs on the adapter.
    serves: Callable[[Path, registry.RegistrySpec], bool]
    #: The closed values of the grammar, for one call.
    state: Callable[[Path, registry.RegistrySpec, Mapping[str, Any]], dict[str, Any]]
    #: The adapter's own check of an entry, as `_CHECKS` says it.
    check: Callable[[registry.RegistrySpec], dict[str, Any]]


def _claims(spec: registry.RegistrySpec) -> list[str]:
    """The attributes that claim a name for their entry, as its key and its label do."""
    probe = registry.Entry(key=_KEY, attributes={name: f"{_VERSION} {name}" for name in spec.attributes})
    fields = contract._tokens(probe).values()  # noqa: SLF001
    return [field.removeprefix("attributes.") for field in fields if field != "key"]


def _sharing(root: Path, spec: registry.RegistrySpec) -> list[registry.RegistrySpec]:
    """Each registry that the overlay of ``spec`` holds, in the order in which a restore names them."""
    overlay = spec.overlay(root)
    return [other for other in registry_specs().values() if other.overlay(root) == overlay]


def _is_alone(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the overlay holds this registry only, and nothing of it has rules of another adapter's registry."""
    return not (spec.removal_usage or spec.owner_attributes) and [other.name for other in _sharing(root, spec)] == [spec.name]


def _serves_fixed(root: Path, spec: registry.RegistrySpec) -> bool:
    is_plain = not any((spec.usage, "parent" in spec.fields, _claims(spec)))
    return is_plain and spec.adapter._check in _CHECKS and _is_alone(root, spec)  # noqa: SLF001


def _counts(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, int] | None:
    """How many pages use each key. Only the answer to a proposal shows it."""
    if call.get("operation") != "schema.preview":
        return None
    usage = contract._usage(root, spec, registry.load(spec, root))  # noqa: SLF001
    return dict(usage.counts) if usage.available else None


def _entity_types(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `entity_types` reads an overlay by."""
    return {
        "optional_fields": sorted(entity_types.SUPPORTED_OPTIONAL_FRONTMATTER),
        "unsafe_characters": "".join(sorted(entity_types._RESERVED_PATH_CHARS)),  # noqa: SLF001
        "unsafe_names": sorted(entity_types._RESERVED_WINDOWS_NAMES),  # noqa: SLF001
        "facets": {
            "most": entity_types.MAX_ENTITY_FACETS,
            "reserved": sorted(entity_types.RESERVED_ENTITY_FRONTMATTER | set(page_fields.identity_fields(None))),
            "reserved_prefix": _FACET_PREFIX,
            "cardinalities": list(entity_types.FACET_CARDINALITIES),
            "kinds": list(entity_types.FACET_VALUE_KINDS),
        },
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


#: What only one axis of the source taxonomy reads in a row, beside its owner's value
#: (`source_taxonomy._definition_from_entry`).
_READS = {"source_kind": ["sensitivity"], "domain": ["parent"]}


def _serves_taxonomy(root: Path, spec: registry.RegistrySpec) -> bool:
    # The engine reads every section of the overlay, so it has to know each registry that has one there.
    return all(
        type(other.adapter) is source_taxonomy._Adapter  # noqa: SLF001
        and len(other.owner_attributes) <= 1 and other.owner_attributes <= set(envelope.RANGES)
        for other in _sharing(root, spec)
    )


def _taxonomy(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `source_taxonomy` reads an overlay by, for every registry with a section there."""
    def section(shared: registry.RegistrySpec) -> dict[str, Any]:
        owned = sorted(shared.owner_attributes)
        return {
            "name": shared.name,
            "section": shared.adapter.section,
            "reads": _READS[shared.adapter.axis],
            "owner_value": {"field": owned[0], "values": list(envelope.RANGES[owned[0]])} if owned else None,
            "shipped": _shipped(shared),
            "digest": registry.load(shared, root).effective_digest,
        }

    header = source_taxonomy._BOOTSTRAP_HEADER.splitlines(keepends=True)  # noqa: SLF001
    return {
        "own": spec.name,
        "header": "".join(line for line in header if line.startswith("#")),
        "schema_version": source_taxonomy.SCHEMA_VERSION,
        "sections": [section(shared) for shared in _sharing(root, spec)],
        "max_key": source_taxonomy.MAX_KEY_LENGTH,
        "reserved_names": sorted(source_taxonomy._RESERVED_DEVICE_NAMES),  # noqa: SLF001
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


#: How a name begins that no facet has (`entity_types._reserved_facet_name`).
_FACET_PREFIX = "exomem"

_GRAMMARS: dict[type, _Grammar] = {
    registry.FixedPackAdapter: _Grammar(
        "fixed", _serves_fixed, lambda _root, _spec, _call: {}, lambda spec: _CHECKS[spec.adapter._check]),  # noqa: SLF001
    # Its reader finds every fault of an entry, and the engine reads as it does.
    entity_types._Adapter: _Grammar(  # noqa: SLF001
        "entity_types", _is_alone, _entity_types, lambda _spec: _NO_CHECK),
    source_taxonomy._Adapter: _Grammar(  # noqa: SLF001
        "source_taxonomy", _serves_taxonomy, _taxonomy, lambda _spec: _NO_CHECK),
}


def state(vault_root: Path, call: Mapping[str, Any]) -> dict[str, Any]:
    """The registry that ``call`` names, and whether any rule of access has to judge its pages."""
    root = Path(vault_root).resolve()
    arguments = call.get("arguments")
    subject = arguments.get("subject") if isinstance(arguments, Mapping) else None
    spec = registry_specs().get(subject) if isinstance(subject, str) else None
    try:
        if spec is None or not _is_served(root, spec):
            return {"is_open": True, "registry": None}
        if not _is_open(root, spec):
            return {"is_open": False, "registry": None}
        return {"is_open": True, "registry": _registry(root, spec, call)}
    except registry.RegistryError:  # Python gives the caller its own words for it
        return {"is_open": True, "registry": None}


def _is_served(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the engine has every rule of this registry, for the vault's one public instance."""
    grammar = _GRAMMARS.get(type(spec.adapter))
    if grammar is None or instances.configuration(root) is not None:
        return False
    # A rule that only another registry has today. One that gains it goes back to Python.
    needs_python = (
        spec.root_revert, spec.revert_replacement, spec.commit_guard, spec.replacement_required, spec.cross_registry,
    )
    return (
        not any(needs_python)
        and grammar.serves(root, spec)
        and rederive.is_overlay_source(root, spec.overlay(root).relative_to(root).as_posix())
    )


def _shipped(spec: registry.RegistrySpec) -> list[dict[str, Any]]:
    return [entry.as_dict() for entry in registry.effective_entries(spec, None).values()]


def _is_open(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the owner sees every page and no rule could say otherwise."""
    _fingerprint, tiers, is_blocked = access._policy_state(root)  # noqa: SLF001
    return (
        policy.load(root).empty
        and not lifecycle.tombstoned_paths(root)
        and not is_blocked
        and not any(tiers.values())
        and contract.queues_for_owner(root) is None
        and contract.admission_refusal(root, spec) is None
        and contract.history_refusal(root, spec) is None
    )


def _registry(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    grammar = _GRAMMARS[type(spec.adapter)]
    snapshot = registry.load(spec, root)
    overlay = spec.overlay(root).relative_to(root).as_posix()
    text = snapshot.overlay_text
    tie = vocabulary_topics.tie_offer(spec, [_KEY])
    return {
        "name": spec.name,
        "overlay": overlay,
        "kept": registry_history.history_dir(root, spec.stem).relative_to(root).as_posix(),
        "log": kbdir.managed_join("log.md"),
        "title": kbdir.managed_relative(overlay),
        "entities": entity_recurrence.entities_prefix(),
        "fields": sorted(spec.fields),
        # One that only the owner may set is no attribute of a proposal, and its save goes back.
        "attributes": sorted(spec.attributes - spec.owner_attributes),
        "immutable": sorted(spec.immutable),
        "cap": spec.cap,
        "max_bytes": registry.MAX_OVERLAY_BYTES,
        "holds_labels": spec.promotion == "auto-register",
        "check": {"values": None, "paths": [], "reads": [], **grammar.check(spec)},
        "grammar": grammar.name,
        "grammar_state": grammar.state(root, spec, call),
        "shipped": _shipped(spec),
        "contract": json.dumps(contract.save_contract(spec), ensure_ascii=False, separators=(",", ":")),
        "principal": registry_history._principal_fields(),  # noqa: SLF001
        "route": contract._restore_route(spec, _VERSION).split(_VERSION),  # noqa: SLF001
        "tie": None if tie is None else tie.split(_KEY),
        # What the store held when Python read it, and what it found there.
        "sha256": None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "digest": snapshot.effective_digest,
        "is_clean": not snapshot.findings,
        "attribute_order": _attribute_order(call["arguments"].get("proposal")),
    }


def _attribute_order(proposal: Any) -> list[str]:
    """The attributes of the one new row in the order in which the caller gave them, which the frame does not keep."""
    rows = proposal.get("upsert") if isinstance(proposal, Mapping) else None
    row = next(iter(rows.values()), None) if isinstance(rows, Mapping) else None
    given = row.get("attributes") if isinstance(row, Mapping) else None
    return [name for name in given if isinstance(name, str)] if isinstance(given, Mapping) else []
