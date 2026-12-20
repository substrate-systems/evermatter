"""Inputs and lifetime of a compiled skills listing, shared by adjacent catalogue generations."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Entry:
    key: tuple
    listing: Any
    paths: frozenset[str]
    names: frozenset[str]
    resolved: Mapping[str, tuple[str, ...]]
    collections: frozenset[str]
    size: int


class Cache:
    """One bounded slot per generation. An old reader only ever fills the slot on its own pin."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entry: Entry | None = None
        self.counts = Counter()

    def size(self) -> int:
        with self.lock:
            return self.entry.size if self.entry is not None else 0

    def forget(self) -> None:
        with self.lock:
            if self.entry is not None:
                self.counts["evicted"] += 1
                self.entry = None

    def status(self) -> dict[str, int]:
        with self.lock:
            return dict(self.counts)

    def carried(self, changed: frozenset[str], moved: frozenset[str]) -> Cache:
        from . import structured_collections, vault_skills

        following = Cache()
        with self.lock:
            entry = self.entry
            following.counts = self.counts.copy()
        if entry is None:
            return following
        # The catalogue may gain a skill or a manifest that was not in the previous listing.
        if any(vault_skills.names_skill_file(path) or path.rpartition("/")[2] == structured_collections.MANIFEST_FILENAME
               for path in changed):
            following.counts["listing_changed"] += 1
        elif not entry.paths.isdisjoint(changed):
            following.counts["page_changed"] += 1
        elif not entry.collections.isdisjoint(moved):
            following.counts["collection_changed"] += 1
        else:
            following.entry = entry
        return following

    def lookup(self, root, model, key) -> Entry | None:
        from .governance import egress

        with self.lock:
            entry = self.entry
            if entry is None:
                self.counts["misses"] += 1
                return None
        if key != entry.key:
            reason = "inputs_changed"
        elif entry.names and egress._resolved_prose_names(root, set(entry.names)) != entry.resolved:
            reason = "links_changed"
        elif egress._readable_pages(root, entry.paths) != entry.paths:
            reason = "unreadable"
        else:
            with self.lock:
                self.counts["hits"] += 1
            return entry
        with self.lock:
            self.counts[reason] += 1
            if self.entry is not entry:
                return None
            self.entry = None
        _recharge(root, model)
        return None


def key_for(root, caller, registry, native, pending, entries):
    from . import catalogue_read_model as crm
    from .governance import egress, membership, principal

    if not hasattr(caller, "visible") or crm.pin(root) is None:
        return None
    who = principal.effective_principal()
    if who.authorization_session_id is not None or who.verified_authorization_session is not None:
        return None
    policy, gate = egress.gate_state(root, principal=who)
    if policy.blocked or policy.conflicted or not who.resolved or egress.bound_writer(root) is not None:
        return None
    release = egress.release_walk_filter(root, principal=who, purpose=caller.purpose)
    pinned = crm.keyed(root, (caller.visible, release, egress.content_admission(root, who)))
    if pinned is None:
        return None
    model, legs = pinned
    # Signature checks also cover a fold of pending rows before the follower consumes a later journal.
    sources = tuple((entry.path, entry.source_signature) for entry in entries)
    # A file collection can change without a store transaction. Its units keep their live release.
    unstored = {path for path, _ in sources if not ((page := model.page(path)) and page.store_held)}
    if unstored:
        unstored.difference_update(row[1] for row in model.declarations.values())
        if unstored:
            return None
    if any(not signature for _, signature in sources):
        return None
    key = (
        legs, caller.binding, caller.purpose, caller.restricted, frozenset(native), registry.content_hash,
        gate, membership.subject_inputs(root, policy), egress.lifecycle.tombstoned_paths(root),
        frozenset(pending), sources,
    )
    return model, key


def dependencies(root, model, units, ctx, records, manifests):
    """Keep only whole, witnessed store decisions. Partial or unreceipted proofs stay live."""
    from . import catalogue_read_model as crm
    from .governance import egress

    paths, names, _, invalid = egress._working_set_paths({"units": units})
    if invalid or (ctx is not None and (ctx.withheld or ctx.invalid_refs)):
        return None
    resolved = {} if ctx is None else ctx.prose_resolved
    if ctx is None and names:
        # Empty-policy egress skips name resolution. The cache must not introduce it on that path.
        return None
    paths.update(path for matches in resolved.values() for path in matches)
    collections = {cid for cid, row in model.declarations.items() if row[1] in manifests}
    if len(collections) != len(manifests):
        return None
    for path in paths:
        page = model.page(path)
        answers = records.since(path, 0)
        if not answers and (page is None or not page.store_held):
            return None
        if ctx is not None and ctx.policy_decides:
            decision = ctx.decisions.get(path)
            if decision is None:
                return None
            local = egress._page_local_path(root, path, withheld=False) and egress._decision_is_page_local(decision)
            record = crm._classified(root, path, local, page, answers)
            if record is None or record.whole_vault:
                return None
            collections.update(record.collections)
        elif answers or not egress._page_local_path(root, path, withheld=False):
            return None
    return frozenset(paths), frozenset(names), resolved, frozenset(collections)


def remember(model, key, listing, proof) -> None:
    import copy
    import json
    from dataclasses import astuple

    # A caller holds live predicates. Store only the input key and an unbound copy of the listing.
    saved = copy.deepcopy(listing._replace(caller=None))
    # Count the listing payload and its dependency sets, including unlisted authored descriptions.
    paths, names, resolved, collections = proof
    payload = (saved[2:], tuple(paths), tuple(names), resolved, tuple(collections))
    size = len(json.dumps(payload, ensure_ascii=False, default=astuple).encode())
    with model.listing.lock:
        model.listing.entry = Entry(key, saved, *proof, size)
    _recharge(listing.root, model)


def _recharge(root, model) -> None:
    from . import catalogue_read_model as crm

    vault = crm._vault(root, create=False)
    if vault is not None:
        crm._recharge(vault, model)
