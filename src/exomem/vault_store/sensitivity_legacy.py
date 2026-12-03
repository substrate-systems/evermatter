"""Initialize class facts for pages that predate authorized citation bindings."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from sqlite3 import Connection

from .. import epistemic_graph, page_fields, semantic_index, sensitivity_classes, source_taxonomy
from ..vocabulary import instances
from . import (
    derivation,
    lineage_bindings,
    lineage_claims,
    lineage_pending,
    page_lifetimes,
    page_sensitivity,
)


def seed_or_carry(
    tx: Connection, root: Path, paths: Sequence[str], *,
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None] | None = None,
    selection: instances.DefinitionsSelection | None = None,
) -> None:
    """Keep proofs current for derived pages without a lineage intent.

    A page with no proof that no binding or pending work owns gets its local classes. A proven page that
    was rewritten or moved keeps its proof only while the write changed no class input: the claims in its
    bytes equal its live bindings, nothing is pending, and its own, floor and mask classes give the same
    effective classes with the inherited ones it holds. Any other page stays unresolved until an intent
    derives it.
    """
    if not paths:
        return
    selected = selection or instances.DefinitionsSelection(root, ("categories", "relations"), server_side=True)
    graph = [path for path in paths if epistemic_graph._is_graph_page(path)]
    for start in range(0, len(graph), derivation.BATCH_PAGES):
        batch = graph[start:start + derivation.BATCH_PAGES]
        _restamp_batch(tx, root, batch, parsed or {}, selected)
        _carry_batch(tx, root, batch, parsed or {}, selected)
        _seed_batch(tx, root, batch, parsed or {}, selected)


def _restamp_batch(
    tx: Connection, root: Path, paths: Sequence[str],
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None], selection: instances.DefinitionsSelection,
) -> None:
    """Move each proof derived under an older claim rule onto the current rule.

    A page whose claims under the current rule all have live bindings keeps its classes. A claim the rule
    added stays unbound, as a legacy claim does, so the page reads as unresolved until a re-save binds it.
    A claim the rule dropped keeps its binding until the page is next written; that can only add classes.
    """
    rows = tx.execute(
        "SELECT held.path, held.identity, page.sha256 FROM json_each(?) AS wanted "
        "CROSS JOIN page_sensitivity AS held ON held.path = wanted.value "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = held.path "
        "CROSS JOIN lineage_head AS head ON head.singleton = 1 "
        "WHERE held.claim_rule != head.claim_rule",
        (json.dumps(list(paths)),),
    ).fetchall()
    if not rows:
        return
    identities = [identity for _path, identity, _sha in rows]
    pending = lineage_pending.pending_members(tx, identities)
    bound: dict[str, set[str]] = {identity: set() for identity in identities}
    for binding in lineage_bindings.current(tx, identities):
        bound[binding.dependent].add(binding.claim)
    states = _states(tx, root, {path: sha for path, _identity, sha in rows}, parsed)
    kept, unresolved = [], []
    for path, identity, _sha in rows:
        state = states.get(path)
        if identity in pending:
            continue
        try:
            definitions = None if state is None else selection.page_definitions(state.path, dict(state.frontmatter))
        except (OSError, ValueError):
            definitions = None
        if definitions is None or not lineage_claims.claims(state, definitions) <= bound[identity]:
            unresolved.append(identity)
        else:
            kept.append(identity)
    rule = "(SELECT claim_rule FROM lineage_head WHERE singleton = 1)"
    tx.execute(f"UPDATE page_sensitivity SET claim_rule = {rule} WHERE identity IN (SELECT value FROM json_each(?))",
               (json.dumps(kept),))
    tx.execute(
        f"UPDATE page_sensitivity SET claim_rule = {rule}, effective = NULL, inherited = NULL "
        "WHERE identity IN (SELECT value FROM json_each(?))",
        (json.dumps(unresolved),),
    )


def _states(
    tx: Connection, root: Path, hashes: Mapping[str, str],
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None],
) -> dict[str, semantic_index.SemanticParentIndexState | None]:
    """Each page's parsed state for its committed bytes, reusing a parse that matches them."""
    states: dict[str, semantic_index.SemanticParentIndexState | None] = {}
    reload = set()
    for path, sha in hashes.items():
        state = parsed.get(path)
        if path not in parsed or (state is not None and (state.path != path or state.parent_source_hash != sha)):
            reload.add(path)
        else:
            states[path] = state
    raw = dict(tx.execute(
        "SELECT page.path, page.body FROM json_each(?) AS wanted "
        "CROSS JOIN store_pages AS page ON page.path = wanted.value",
        (json.dumps(sorted(reload)),),
    ))
    for path in reload:
        states[path] = None
        if path in raw:
            try:
                states[path] = semantic_index.current_parent_index_state(root, path, source=raw[path].decode("utf-8"))
            except UnicodeError:
                pass
    return states


def _carry_batch(
    tx: Connection, root: Path, paths: Sequence[str],
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None], selection: instances.DefinitionsSelection,
) -> None:
    rows = page_sensitivity.stale(tx, paths)
    if not rows:
        return
    identities = [row.identity for row in rows]
    pending = lineage_pending.pending_members(tx, identities)
    bound: dict[str, set[str]] = {identity: set() for identity in identities}
    for binding in lineage_bindings.current(tx, identities):
        bound[binding.dependent].add(binding.claim)
    hashes = dict(tx.execute(
        "SELECT page.path, page.sha256 FROM json_each(?) AS wanted "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = wanted.value",
        (json.dumps([row.live.path for row in rows]),),
    ))
    states = _states(tx, root, hashes, parsed)
    carried = []
    for row in rows:
        state = states.get(row.live.path)
        if row.identity in pending or state is None or state.candidates is None:
            continue
        try:
            definitions = selection.page_definitions(state.path, dict(state.frontmatter))
        except (OSError, ValueError):
            continue
        if lineage_claims.claims(state, definitions) != bound[row.identity]:
            continue
        local = local_fields(root, state.frontmatter)
        if local is None:
            continue
        own, floor, mask = local
        if sensitivity_classes.effective(own, floor, mask, row.classes.inherited) == row.classes.effective:
            carried.append(row)
    page_sensitivity.carry_forward(tx, carried)


def _seed_batch(
    tx: Connection, root: Path, paths: Sequence[str],
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None], selection: instances.DefinitionsSelection,
) -> None:
    missing = dict(tx.execute(
        "SELECT page.path, page.sha256 FROM json_each(?) AS wanted "
        "CROSS JOIN store_page_lifetimes AS held ON held.path = wanted.value "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = held.path "
        "WHERE NOT EXISTS (SELECT 1 FROM page_sensitivity AS prior WHERE prior.identity = held.identity)",
        (json.dumps(list(paths)),),
    ))
    if not missing:
        return
    pages = page_lifetimes.by_path(tx, list(missing))
    identities = [page.identity for page in pages.values()]
    owned = lineage_pending.pending_members(tx, identities) | {
        binding.dependent for binding in lineage_bindings.current(tx, identities)
    }
    needed = {path: page for path, page in pages.items() if page.identity not in owned}
    states = _states(tx, root, {path: missing[path] for path in needed}, parsed)
    results = []
    for path, page in needed.items():
        state = states.get(path)
        classes = classes_for_unbound_page(root, state, selection) if state is not None else None
        results.append(page_sensitivity.Result(page.stamp, classes))
    page_sensitivity.seed_missing(tx, results)


def classes_for_unbound_page(
    root: Path, state: semantic_index.SemanticParentIndexState, selection: instances.DefinitionsSelection,
) -> page_sensitivity.Classes | None:
    """Prove local classes only when the legacy page has no unverified derivation claim.

    The selected Markdown interpretation supplies authored relations. Graph resolution is
    never evidence of the authority that originally admitted a legacy citation.
    """
    if state.candidates is None:
        return None
    fields = state.frontmatter
    try:
        definitions = selection.page_definitions(state.path, dict(fields))
    except (OSError, ValueError):
        return None
    # A recap written before `recap_of` named its subjects in `about` on the page or only in the recorder's
    # ledger, neither of which the store can read as a claim. Its classes stay unproven, so a restricted reader
    # is refused it. A later revision names its episode's earlier subjects from that ledger.
    if fields.get("source_type") == source_taxonomy.EPISODE_KIND and "recap_of" not in fields:
        return None
    if lineage_claims.claims(state, definitions):
        return None

    local = local_fields(root, fields)
    if local is None:
        return None
    return page_sensitivity.Classes(sensitivity_classes.effective(*local), frozenset())


def authored_classes(root: Path, fields: Mapping[str, object]) -> frozenset[str]:
    """The effective classes a page's own fields state, before anything it inherits.

    Classes the active registry cannot validate still count: dropping them would release the page.
    """
    local = local_fields(root, fields)
    if local is None:
        local = tuple(_listed(fields, name) for name in (
            sensitivity_classes.FIELD, page_fields.INHERITED_SENSITIVITY_FIELD, sensitivity_classes.MASK_FIELD))
    return sensitivity_classes.effective(*local)


def _listed(fields: Mapping[str, object], name: str) -> frozenset[str]:
    value = fields.get(name)
    # A cached page state freezes its frontmatter, so a list arrives as a tuple.
    return frozenset(item for item in value if isinstance(item, str)) if isinstance(value, list | tuple) else frozenset()


def local_fields(
    root: Path, fields: Mapping[str, object],
) -> tuple[frozenset[str], frozenset[str], frozenset[str]] | None:
    """Read the three authored class sets through the active class registry."""
    try:
        own = frozenset(sensitivity_classes.validated(root, fields.get(sensitivity_classes.FIELD)))
        floor = frozenset(sensitivity_classes.validated(root, fields.get(page_fields.INHERITED_SENSITIVITY_FIELD)))
        mask = frozenset(sensitivity_classes.validated(root, fields.get(sensitivity_classes.MASK_FIELD)))
    except sensitivity_classes.SensitivityError:
        return None
    return own, floor, mask
