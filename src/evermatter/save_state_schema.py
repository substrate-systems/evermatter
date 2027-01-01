"""What a door states of the vault with a save of a registry whose shipped entries are fixed, as `src/schema/mod.rs`
reads it.

It holds what Python has in memory: the closed values of the registry's spec, the shipped entries, and the texts of the
calls that a reply names. So the engine names no registry, no key and no attribute. The overlay's own text is a page of
the store, and the engine reads it there. ``digest`` says what Python read in it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import (
    access,
    capture_dates,
    document_forms,
    entity_recurrence,
    kbdir,
    measurement_units,
    registry_history,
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

#: The adapters whose grammar the engine has: an overlay only adds. The one of the units also keeps a vault's unit that
#: a shipped one overlaps, and reports it. A registry with a report is not clean, so its saves are Python's. In a clean
#: one the check above lets no unit gain a name or come back into use, so no save makes an overlap.
_ADAPTERS = (registry.FixedPackAdapter, measurement_units._Adapter)  # noqa: SLF001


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
        return {"is_open": True, "registry": _registry(root, spec, arguments)}
    except registry.RegistryError:  # Python gives the caller its own words for it
        return {"is_open": True, "registry": None}


def _is_served(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the engine has every rule of this registry, for the vault's one public instance."""
    if type(spec.adapter) not in _ADAPTERS or spec.adapter._check not in _CHECKS:  # noqa: SLF001
        return False
    if instances.configuration(root) is not None:
        return False
    # A rule that only another adapter's registry has today. One that gains it goes back to Python.
    needs_python = (
        spec.usage, spec.removal_usage, spec.root_revert, spec.revert_replacement, spec.commit_guard,
        spec.replacement_required, spec.owner_attributes, spec.cross_registry, "parent" in spec.fields,
    )
    probe = registry.Entry(key=_KEY, attributes=dict.fromkeys(spec.attributes, _VERSION))
    overlay = spec.overlay(root)
    return (
        not any(needs_python)
        and len(contract._tokens(probe)) == 1  # noqa: SLF001 - no attribute claims a name
        and [other.name for other in registry_specs().values() if other.overlay(root) == overlay] == [spec.name]
        and rederive.is_overlay_source(root, overlay.relative_to(root).as_posix())
    )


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


def _registry(root: Path, spec: registry.RegistrySpec, arguments: Mapping[str, Any]) -> dict[str, Any]:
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
        "attributes": sorted(spec.attributes),
        "immutable": sorted(spec.immutable),
        "cap": spec.cap,
        "max_bytes": registry.MAX_OVERLAY_BYTES,
        "holds_labels": spec.promotion == "auto-register",
        "check": {"values": None, "paths": [], "reads": [], **_CHECKS[spec.adapter._check]},  # noqa: SLF001
        "shipped": [entry.as_dict() for entry in registry.effective_entries(spec, None).values()],
        "contract": json.dumps(contract.save_contract(spec), ensure_ascii=False, separators=(",", ":")),
        "principal": registry_history._principal_fields(),  # noqa: SLF001
        "route": contract._restore_route(spec, _VERSION).split(_VERSION),  # noqa: SLF001
        "tie": None if tie is None else tie.split(_KEY),
        # What the store held when Python read it, and what it found there.
        "sha256": None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "digest": snapshot.effective_digest,
        "is_clean": not snapshot.findings,
        "attribute_order": _attribute_order(arguments.get("proposal")),
    }


def _attribute_order(proposal: Any) -> list[str]:
    """The attributes of the one new row in the order in which the caller gave them, which the frame does not keep."""
    rows = proposal.get("upsert") if isinstance(proposal, Mapping) else None
    row = next(iter(rows.values()), None) if isinstance(rows, Mapping) else None
    given = row.get("attributes") if isinstance(row, Mapping) else None
    return [name for name in given if isinstance(name, str)] if isinstance(given, Mapping) else []
