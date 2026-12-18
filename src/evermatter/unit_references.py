"""Reference checks for a governed edit of a unit's home."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from . import (
    context_refs,
    epistemic_graph,
    memory_refs,
    semantic_index,
    semantic_units,
    vault,
)
from .cli_ops import OpError
from .governance import egress, trusted_views
from .vault_store import batch, mode, read, relationships, unit_anchors


@dataclass(frozen=True, slots=True)
class LocatedUnit:
    raw: str
    guard: vault.PathGuard
    state: semantic_index.SemanticParentIndexState
    unit: semantic_units.SemanticUnit


def _missing(reference: str) -> OpError:
    status = unit_anchors.hidden(reference).status
    return OpError(
        "STALE_UNIT_REFERENCE" if status == "stale" else "UNIT_NOT_FOUND",
        "the unit is unavailable; read the page again for its current unit references",
    )


def locate(root: Path, reference: str, *, expected_fingerprint: str | None = None) -> LocatedUnit:
    """Open an exact, fully released unit, including its current guarded source."""
    alias = unit_anchors.lookup(root, reference)
    if alias is None:
        parent, separator, _fragment = reference.rpartition("#")
        if not parent or not separator:
            raise _missing(reference)
        try:
            home = memory_refs.resolve_identifier_read_only(root, parent)
        except memory_refs.ReferenceError as error:
            raise _missing(reference) from error
    else:
        home = alias.parent_path
    try:
        vault._safe_guard_target(home)
    except vault.PathGuardError as error:
        raise _missing(reference) from error
    if home not in egress.full_release_among(root, (home,)):
        raise _missing(reference)
    try:
        raw, guard = vault.read_guarded_text(root, root / home)
        state = semantic_index.selected_parent_index_state(root, home, source=raw)
    except (OSError, ValueError) as error:
        raise _missing(reference) from error
    resolved = (
        state.document.resolve_unit(reference, expected_fingerprint=expected_fingerprint)
        if alias is None else unit_anchors.resolve(
            state.document, reference, alias, expected_fingerprint=expected_fingerprint,
        )
    )
    if resolved.unit is None:
        if resolved.status in {"stale", "ambiguous"}:
            code = "STALE_UNIT_REFERENCE" if resolved.status == "stale" else "AMBIGUOUS_UNIT_REFERENCE"
            raise OpError(code, "the unit reference needs to be read again")
        raise _missing(reference)
    return LocatedUnit(raw, guard, state, resolved.unit)


def plan_reference_edit(
    root: Path, path: str, source: str, guard: vault.PathGuard,
) -> vault.PlannedWrite:
    """Check a stored page that needs a block ID or a rewritten link."""
    write = vault.PlannedWrite(root / path, source, guard=guard)
    batch.validate_write_access(root, [write])
    return write


@dataclass(frozen=True, slots=True)
class RemovedNames:
    unit: semantic_units.SemanticUnit
    fragments: frozenset[str] | None


def has_stored_references(tx: Connection, path: str) -> bool:
    """Whether a stored page currently has unit links or incoming typed relationships."""
    present = {name for (name,) in tx.execute(
        "SELECT name FROM sqlite_schema WHERE name IN ('graph_unit_links', 'store_relationships')",
    )}
    if "graph_unit_links" in present and tx.execute(
        f"SELECT 1 FROM {trusted_views.source(tx, 'graph_unit_links')} "
        "WHERE target_path = ? AND resolution = 'unit' LIMIT 1", (path,),
    ).fetchone() is not None:
        return True
    return "store_relationships" in present and tx.execute(
        f"SELECT 1 FROM {relationships.unit_source(tx)} AS unit "
        f"CROSS JOIN {relationships.edge_source(tx)} AS edge "
        "ON edge.target_unit_id = unit.id AND edge.retired_revision IS NULL "
        "WHERE unit.parent_path = ? LIMIT 1", (path,),
    ).fetchone() is not None


def removed_names(
    before: semantic_units.SemanticUnitDocument, after: semantic_units.SemanticUnitDocument,
    *, kept: Collection[str] = (),
) -> Iterable[RemovedNames]:
    """Find removed units and names by the anchor that keeps a unit's identity."""
    prior_counts = Counter(unit.anchor for unit in before.units if unit.anchor)
    after_by_anchor = {unit.anchor: unit for unit in after.units if unit.anchor}
    after_counts = Counter(unit.anchor for unit in after.units if unit.anchor)
    for unit in before.units:
        anchor = unit.anchor
        if not anchor or prior_counts[anchor] != 1 or not unit.unit_ref or unit.unit_ref in kept:
            continue
        replacement = after_by_anchor.get(anchor)
        if replacement is None or after_counts[anchor] != 1 or before.parent_ref != after.parent_ref:
            yield RemovedNames(unit, None)
        else:
            names = {anchor} if replacement.form == "compact" else set(replacement.block_names)
            if lost := set(unit.block_names).difference(names):
                yield RemovedNames(unit, frozenset("^" + name for name in lost))


def _stored_referrer(
    root: Path, path: str, parent: str | None, removed: Iterable[RemovedNames],
    *, relocated_ids: Collection[str],
) -> str | None:
    anchors = {item.unit.anchor: item.unit.unit_ref for item in removed if item.fragments is None and item.unit.anchor}
    if not anchors:
        return None
    # A page without a memory ID has a public path reference and a null stored parent.
    if context_refs.stored(parent) == context_refs.stored(context_refs.vault_ref(path)):
        parent = None
    with read.snapshot(root) as snapshot:
        tx = snapshot.connection
        if not tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_relationships'").fetchone():
            return None  # A store older than the relationship tables holds no canonical relationship.
        located = relationships.identities_at(tx, {(path, anchor, parent) for anchor in anchors})
        by_id = {unit.id: anchors[unit.anchor] for unit in located.values() if unit.id not in relocated_ids}
        if not by_id:
            return None
        units, edges = relationships.unit_source(tx), relationships.edge_source(tx)
        referrers = tx.execute(
            "WITH wanted(id) AS (SELECT value FROM json_each(?)) "
            "SELECT source.parent_path, edge.target_unit_id "
            f"FROM wanted CROSS JOIN {edges} AS edge "
            "ON edge.target_unit_id = wanted.id AND edge.retired_revision IS NULL "
            f"JOIN {units} AS source ON source.id = edge.source_unit_id "
            "UNION ALL SELECT COALESCE(target.parent_path, edge.target_page_path), edge.source_unit_id "
            f"FROM wanted CROSS JOIN {edges} AS edge "
            "ON edge.source_unit_id = wanted.id AND edge.retired_revision IS NULL "
            f"LEFT JOIN {units} AS target ON target.id = edge.target_unit_id "
            "WHERE COALESCE(target.parent_path, edge.target_page_path) IS NOT NULL",
            (json.dumps(list(by_id)),),
        )
        # One visible opposite endpoint is enough, in either relationship direction.
        while batch := referrers.fetchmany(read.KEYS_PER_QUERY):
            visible = egress.full_release_among(root, [path for path, _ in batch])
            if reference := next((by_id[key] for referrer, key in batch if referrer in visible), None):
                return reference
    return None


def visible_referrers(
    root: Path,
    path: str,
    home: semantic_units.SemanticUnitDocument,
    unit: semantic_units.SemanticUnit,
    *,
    home_text: str,
    limit: int,
) -> tuple[list[dict[str, str]], int] | None:
    """The readable pages linking to `unit` on `path`: up to `limit` of them, and their count.

    Other pages come from the vault's inbound-link index, which answers in file and store mode.
    That index skips a page's links to itself, so the home page's own links come from its text:
    a link with no page part, or one that spells a form of this page's name, as the index would
    match it. Links inside the unit itself leave with it. Each fragment resolves through the
    page's own `resolve_fragment`, so every form that addresses the unit counts. None when the
    read fails.
    """
    if not unit.unit_ref:
        return [], 0
    resolved: dict[str, bool] = {}

    def addresses(fragment: str) -> bool:
        if fragment not in resolved:
            found = home.resolve_fragment(fragment).unit if fragment else None
            resolved[fragment] = found is not None and found.unit_ref == unit.unit_ref
        return resolved[fragment]

    keep = egress.restricted_release_filter(root)
    try:
        inbound = vault.find_inbound_wikilinks_many(
            root, [path], visible=keep, governed=keep is not None,
        )
        sources = {
            hit.path for hits in inbound.values() for hit in hits
            if addresses(vault.split_wikilink_target(hit.raw_target)[1].removeprefix("#"))
        }
        own_names = set(vault._inbound_target_forms(path)[1:])
        normalized = home_text.replace("\r\n", "\n").replace("\r", "\n")
        body = vault.parse_frontmatter(normalized)[1]
        for start, stop in vault.rewritable_link_ranges(body):
            if unit.span.start_offset <= start < unit.span.end_offset:
                continue
            page, fragment = vault.split_wikilink_target(body[start + 2:stop - 2])
            names_home = not page or page.removesuffix(".md") in own_names
            if names_home and addresses(fragment.removeprefix("#")):
                sources.add(path)
                break
        ordered = sorted(sources)
        pages = [_titled(root, source) for source in ordered[:limit]]
    # The read only reports on a remove: a failure (a parser pass, a busy index) must not stop it.
    except Exception:  # noqa: BLE001
        return None
    return pages, len(ordered)


def _titled(root: Path, path: str) -> dict[str, str]:
    """A page as a reply names it: its title, or its file name when the page cannot be read."""
    try:
        text, _guard = vault.read_guarded_text(root, root / path)
    except (OSError, UnicodeError, ValueError):
        return {"title": Path(path).stem, "path": path}
    front, body, _block = vault.parse_frontmatter(text)
    return {"title": vault.resolve_display_title(front, body, path), "path": path}


def require_kept(
    root: Path, path: str, before: semantic_units.SemanticUnitDocument,
    after: semantic_units.SemanticUnitDocument, *, kept: Collection[str] = (), relocated_ids: Collection[str] = (),
) -> None:
    """Refuse only drops of currently visible hard references."""
    if not mode.store_mode_for_reads(root):
        return
    removed = tuple(removed_names(before, after, kept=kept))
    if not removed:
        return
    by_key = {
        epistemic_graph._unit_candidate_key(path, item.unit): item for item in removed
    }
    graph = epistemic_graph.EpistemicGraphIndex(root)
    with read.request_snapshot(root):
        current, link = graph.first_unit_referrer(
            path, keep=egress.restricted_release_filter(root),
            bindings={key: item.fragments for key, item in by_key.items()},
        )
        if not current:
            raise OpError(
                read.DERIVED_BEHIND, "the current unit references are still being derived",
                "Retry this page edit after derivation finishes.",
            )
        reference = (
            by_key[link.dst_key].unit.unit_ref if link is not None
            else _stored_referrer(root, path, before.parent_ref, removed, relocated_ids=relocated_ids)
        )
    if reference:
        raise OpError(
            "REFERENCED_UNIT_CHANGED", f"This edit would drop a reference to {reference}.",
            "Update it with observe_memory to keep the reference, or name it in retire_units.",
        )


def require_available_names(
    root: Path,
    changes: Iterable[tuple[str, semantic_units.SemanticUnitDocument | None, semantic_units.SemanticUnitDocument]],
) -> None:
    """Keep historical names on their earlier units, including after a move."""
    names = {}
    for path, before, after in changes:
        if after.parent_ref is None:
            continue
        previous = before.name_counts() if before is not None else {}
        for name in after.name_counts().keys() - previous.keys():
            names[semantic_units._anchored_unit_ref(after.parent_ref, name)] = (path, name, after)
    if not names or not mode.store_mode_for_reads(root):
        return
    with read.snapshot(root) as snapshot:
        aliases = unit_anchors.lookup_many(snapshot.connection, names)
    for reference, target in aliases.items():
        path, name, after = names[reference]
        if target.parent_path == path and context_refs.stored(
                unit_anchors.identity_parent(target)) == context_refs.stored(after.parent_ref):
            current = after.resolve_unit(semantic_units._anchored_unit_ref(after.parent_ref, target.anchor)).unit
            if current is not None and after.resolve_fragment("^" + name).unit == current:
                continue
        raise OpError(
            "DUPLICATE_SEMANTIC_ANCHOR", f"The name {name!r} already identifies an earlier unit of this page.",
            "Choose a new block name for this unit.",
        )
