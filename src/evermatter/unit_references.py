"""Reference checks for a governed edit of a unit's home."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from . import (
    access,
    context_refs,
    epistemic_graph,
    memory_refs,
    semantic_index,
    semantic_units,
    source_corrections,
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
    units: Collection[semantic_units.SemanticUnit],
    *,
    after_text: str,
    limit: int,
) -> tuple[list[dict[str, str]], int] | None:
    """The readable pages linking to any of `units` on `path`: up to `limit`, and their count.

    Other pages come from the vault's inbound-link index, which answers in file and store mode.
    That index skips a page's links to itself, so the home page's own links come from
    `after_text`, the page as the write leaves it: a link with no page part, or one that spells a
    form of this page's name, as the index would match it. Each fragment resolves through the
    page's own `resolve_fragment`, so every form that addresses the unit counts. None when the
    read fails.
    """
    refs = {unit.unit_ref for unit in units if unit.unit_ref}
    if not refs:
        return [], 0
    resolved: dict[str, bool] = {}

    def addresses(fragment: str) -> bool:
        if fragment not in resolved:
            found = home.resolve_fragment(fragment).unit if fragment else None
            resolved[fragment] = found is not None and found.unit_ref in refs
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
        own_names = set(vault.page_link_names(path))
        # The page's own links count as the write leaves them: a link the same write deletes
        # breaks nothing. They resolve against `home`, the page before the write.
        normalized = after_text.replace("\r\n", "\n").replace("\r", "\n")
        body = vault.parse_frontmatter(normalized)[1]
        own_names |= vault.case_spellings(root, [path], [body], visible=keep).get(path, frozenset())
        for start, stop in vault.rewritable_link_ranges(body):
            page, fragment = vault.split_wikilink_target(body[start + 2:stop - 2])
            names_home = not page or page.removesuffix(".md") in own_names
            if names_home and addresses(fragment.removeprefix("#")):
                sources.add(path)
                break
        replaced = source_corrections.silence(root)
        ordered = sorted(source for source in sources if not replaced.covers(source))
        pages = [_titled(root, source) for source in ordered[:limit]]
    # The read only reports on a remove: a failure (a parser pass, a busy index) must not stop it.
    except Exception:  # noqa: BLE001
        return None
    return pages, len(ordered)


#: How many linking pages a reply names by title; its count covers the rest.
MAX_BROKEN_LINK_PAGES = 8


def _move_keeps_links(line: str, instead: str = "") -> str:
    """How to keep a line's links: a move, not a remove and an add. A tool list without the move says so."""
    from . import capabilities

    if not capabilities.has_doors():
        return (f"This app cannot move {line} to another page and keep its links; another app that is connected to this "
                "memory can.")
    return (f"To move {line} to another page and keep its links, use manage_memory with operation "
            f"observations.move{instead}.")


def broken_links_report(
    broken: tuple[list[dict[str, str]], int] | None, *, lines: int = 1, planned: bool = False,
) -> dict[str, Any] | None:
    """What a reply says about links to the lines a write removed; None when none linked.

    `planned` words it for a preview, whose write has not happened yet.
    """
    subject = "this line" if lines == 1 else "these lines"
    if broken is None:
        return {
            "links_unchecked": True,
            "outcome": f"Evermatter could not check which pages link to {subject}.",
        }
    pages, total = broken
    if not total:
        return None
    titles = [page["title"] for page in pages]
    named = named_pages(pages, total)
    if planned:
        outcome = (
            f"{named} links to {subject}, so that link will point nowhere." if total == 1
            else f"{total} pages link to {subject}, so their links will point nowhere: {named}."
        )
    else:
        outcome = (
            f"{named} linked to {subject}, so that link now points nowhere." if total == 1
            else f"{total} pages linked to {subject}, so their links now point nowhere: {named}."
        )
    report: dict[str, Any] = {
        "links_broken": titles,
        "links_broken_paths": [page["path"] for page in pages],
        "links_broken_count": total,
        "outcome": outcome,
    }
    # A preview keeps its own next step, how to save; its outcome already tells the owner.
    if not planned:
        report["next_action"] = (
            "Tell the owner which pages now link to nothing. "
            + _move_keeps_links("a line", " instead of removing and re-adding it")
        )
    return report


def retired_links_report(
    root: Path, path: str, before: semantic_units.SemanticUnitDocument,
    after: semantic_units.SemanticUnitDocument, *, retired: Collection[str], after_source: str,
    planned: bool = False,
) -> dict[str, Any] | None:
    """What a body edit's reply says about links to the lines it retired; None when none linked.

    Read before the commit, while those links still resolve. A retirement is the owner's
    deliberate delete, so it is reported, not refused, as a remove is.
    """
    gone = [
        item.unit for item in removed_names(before, after)
        if item.fragments is None and item.unit.unit_ref in retired
    ]
    if not gone:
        return None
    found = visible_referrers(
        root, path, before, gone, after_text=after_source, limit=MAX_BROKEN_LINK_PAGES,
    )
    return broken_links_report(found, lines=len(gone), planned=planned)


def named_pages(pages: list[dict[str, str]], total: int) -> str:
    """Page titles as a reply lists them, with the number it leaves out."""
    more = total - len(pages)
    return ", ".join(page["title"] for page in pages) + (f" and {more} more" if more else "")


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
    after_source: str | None = None,
) -> None:
    """Refuse only drops of currently visible hard references.

    With the page's text after the edit, the refusal names the pages that link to the dropped
    lines, so the agent can tell the owner what a retirement would break, and steers a move to
    `observations.move`.
    """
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
            path, keep=access.outside_excluded(root, egress.restricted_release_filter(root)),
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
    if not reference:
        return
    # Only whole lines leave; a lost block name keeps its line, so its linkers are not named here.
    dropped = [item.unit for item in removed if item.fragments is None]
    found = None if after_source is None or not dropped else visible_referrers(
        root, path, before, dropped, after_text=after_source, limit=MAX_BROKEN_LINK_PAGES,
    )
    move = _move_keeps_links("it")
    if found is None or not found[1]:
        from . import capabilities

        raise OpError(
            "REFERENCED_UNIT_CHANGED", f"This edit would drop a reference to {reference}.",
            f"Update it with {capabilities.active_named_call('observe_memory', {'operation': 'update'})} to keep the reference. {move} "
            "To delete it anyway, name it in retire_units.",
        )
    pages, total = found
    linkers = named_pages(pages, total)
    raise OpError(
        "REFERENCED_UNIT_CHANGED",
        f"This edit would drop a line that {linkers} {'links' if total == 1 else 'link'} to "
        f"({reference}).",
        f"{move} To delete it anyway, name it in retire_units and tell the owner that {linkers} "
        "will link to nothing.",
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
