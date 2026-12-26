"""Carry unit aliases and their stable target IDs across an offline mode change."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from itertools import groupby, islice
from pathlib import Path
from sqlite3 import Connection, IntegrityError
from urllib.parse import unquote

from .. import context_refs, memory_refs, semantic_units, source_corrections, vault
from ..cli_ops import OpError
from ..governance import trusted_views
from . import derive, projection, read

EXPORT_NAME = "unit-aliases.jsonl"
UNREWRITTEN_NAME = "unit-alias-referrers.jsonl"


def export(tx: Connection, destination: Path) -> int:
    if not tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_aliases'").fetchone():
        return 0
    count = 0

    def records() -> Iterator[bytes]:
        nonlocal count
        for reference, unit_id, path, anchor, parent in tx.execute(
            "SELECT a.old_ref, u.id, u.parent_path, u.anchor, u.parent_ref FROM store_unit_aliases AS a "
            "JOIN store_unit_ids AS u ON u.id = a.unit_id ORDER BY a.old_ref",
        ):
            count += 1
            yield (json.dumps({
                "reference": reference, "id": unit_id, "path": path, "anchor": anchor, "parent_ref": parent,
            }, sort_keys=True) + "\n").encode("utf-8")

    projection.write_file(destination, EXPORT_NAME, records(), durable=True)
    return count


def _record(line: bytes) -> tuple[str, str, str, str, str | None]:
    # The rollback export format fixes these field names.
    row = json.loads(line)
    if not isinstance(row, dict) or row.keys() != {"reference", "id", "path", "anchor", "parent_ref"}:
        raise ValueError("invalid export record fields")
    reference, unit_id, path, anchor, parent = (row[name] for name in ("reference", "id", "path", "anchor", "parent_ref"))
    if not all(isinstance(value, str) and value and "\0" not in value for value in (reference, unit_id, path, anchor)):
        raise ValueError("invalid alias binding")
    if parent is not None and (not isinstance(parent, str) or not memory_refs.has_ref_prefix(parent)):
        raise ValueError("invalid parent identity")
    if context_refs.parse_ref(reference) is None or "#" not in reference or not semantic_units.is_unit_anchor_shaped(anchor):
        raise ValueError("invalid unit reference")
    vault._safe_guard_target(path)
    # An export written in either scheme restores the stored keys.
    return context_refs.stored(reference), unit_id, path, anchor, context_refs.stored(parent)


def restore(root: Path, tx: Connection, filename: Path) -> int:
    """Install the exported IDs before each alias in the disposable staging database."""
    number = 0
    tx.execute("CREATE TEMP TABLE restored_alias_sources(path TEXT PRIMARY KEY) WITHOUT ROWID")
    try:
        with Path(filename).open("rb") as source:
            while lines := list(islice(source, read.KEYS_PER_QUERY)):
                batch = []
                for line in lines:
                    number += 1
                    batch.append(_record(line))
                _restore_batch(tx, batch)
    except (IntegrityError, OSError, ValueError) as error:
        spot = f"line {number}" if number else "the selected file"
        raise OpError("INVALID_UNIT_ALIAS_EXPORT", f"could not restore aliases from {spot}: {error}") from error
    sources = tx.execute("SELECT path FROM restored_alias_sources ORDER BY path")
    while rows := sources.fetchmany(read.KEYS_PER_QUERY):
        derive.rederive_pages(tx, root, [path for (path,) in rows], include_relationships=False)
    tx.execute("DROP TABLE restored_alias_sources")
    return number


def _restore_batch(tx: Connection, records: list[tuple[str, str, str, str, str | None]]) -> None:
    batch = json.dumps(records)
    tx.execute(
        "INSERT INTO store_unit_ids(id,parent_path,anchor,parent_ref) "
        "SELECT value->>'$[1]',value->>'$[2]',value->>'$[3]',value->>'$[4]' FROM json_each(?) "
        "WHERE 1 ON CONFLICT(id) DO NOTHING", (batch,),
    )
    if tx.execute(
        "SELECT 1 FROM json_each(?) AS incoming CROSS JOIN store_unit_ids AS unit ON unit.id = incoming.value->>'$[1]' "
        "WHERE unit.parent_path != incoming.value->>'$[2]' OR unit.anchor != incoming.value->>'$[3]' "
        "OR unit.parent_ref IS NOT incoming.value->>'$[4]' LIMIT 1", (batch,),
    ).fetchone():
        raise ValueError("a stored unit id has a different binding")
    tx.execute(
        "INSERT INTO store_unit_aliases(old_ref,unit_id) SELECT value->>'$[0]',value->>'$[1]' FROM json_each(?)",
        (batch,),
    )
    targets = []
    for reference, *_ in records:
        parent, _, fragment = reference.rpartition("#")
        encoded = context_refs.parse_ref(parent, context_refs.VAULT)
        path = None if encoded is None else unquote(encoded)
        targets.append((parent, unquote(fragment), path))
    tx.execute(
        "WITH origins(path, fragment) AS ("
        " SELECT value->>'$[2]', value->>'$[1]' FROM json_each(?1) WHERE value->>'$[2]' IS NOT NULL"
        " UNION ALL"
        " SELECT p.path, binding.value->>'$[1]' FROM json_each(?1) AS binding"
        " CROSS JOIN graph_parent_refs AS p ON p.parent_ref = binding.value->>'$[0]'"
        ") INSERT OR IGNORE INTO restored_alias_sources "
        "SELECT l.source_path FROM origins "
        "CROSS JOIN graph_unit_links AS l INDEXED BY idx_graph_unit_links_target "
        "ON l.target_path=origins.path AND l.fragment IN (origins.fragment, '^' || origins.fragment) "
        "CROSS JOIN store_pages AS source ON source.path = l.source_path",
        (json.dumps(targets),),
    )


def _target(view, path: str, key: str, fragment: str, *, embed: bool) -> tuple[str, str] | None:
    from .. import epistemic_graph, markdown_regions

    parent = view.parent(path)
    if parent is None or not parent.structure.complete:
        return None
    for unit in parent.structure.units:
        if epistemic_graph._candidate_key(path, unit.occurrence_key, unit.form) != key:
            continue
        candidates = (unit.anchor,) if not embed or unit.form == "compact" else unit.block_names
        valid = []
        for name in candidates:
            if not name:
                continue
            match = parent.structure.resolve_fragment("^" + name)
            if match.index is not None and parent.structure.units[match.index] == unit:
                valid.append(name)
        name = markdown_regions.physical_block_name(fragment.removeprefix("^"), valid) if embed else next(iter(valid), None)
        return (path, "^" + name) if name is not None else None
    return None


def _rewrite_page(
    raw: str, replacements: dict[tuple[str, bool], tuple[str, str]],
) -> tuple[str, Counter[tuple[str, bool]]]:
    from ..unit_moves import rewrite_selected_links

    body = vault.parse_frontmatter(raw)[1]
    matched: Counter[tuple[str, bool]] = Counter()

    def select(target: str, embed: bool) -> tuple[str, str] | None:
        occurrence = target, embed
        if occurrence in replacements:
            matched[occurrence] += 1
        return replacements.get(occurrence)

    return raw[:len(raw) - len(body)] + rewrite_selected_links(body, select), matched


def rewrite_before_projection(root: Path, writer, *, why: str, export_aliased: bool) -> tuple[int, list[dict]]:
    """Plan the governed rewrites before handing pages back to the file owner."""
    from .. import epistemic_graph
    from . import derivation, referrer_review, write

    tx = writer.connection
    if not tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_aliases'").fetchone() or not tx.execute(
        "SELECT 1 FROM store_unit_aliases LIMIT 1",
    ).fetchone():
        return 0, []
    # The referrers need every due intent. The name walks do not, and file mode rebuilds their rows.
    derivation.drain(root, writer, walk_names=False)
    if not referrer_review.ready(tx):
        raise OpError(read.DERIVED_BEHIND, "unit alias referrers are still being derived", "Retry rollback when the store is current.")
    ready = []
    blocked = []
    with read.snapshot(root, join_request=False) as snapshot:
        # Every stored page goes back to the file owner, so a replaced one is rewritten like the others.
        view = epistemic_graph.GraphView(
            root, snapshot.connection, replaced=source_corrections.READS_REPLACED_PAGES,
        )
        # The offline owner's snapshot is a guarded reader: it reads both tables whole through their trusted sources.
        reviews = trusted_views.source(snapshot.connection, "store_unit_referrer_reviews")
        links = trusted_views.source(snapshot.connection, "graph_unit_links_by_authored")
        rows = snapshot.connection.execute(
            "SELECT w.source_path, w.raw_target, w.fragment, l.target_path, l.dst_key, l.embed, count(*) "
            f"FROM {reviews} AS w CROSS JOIN {links} AS l "
            "ON l.source_path=w.source_path AND l.raw_target=w.raw_target "
            "WHERE w.kind IN ('alias', 'alias-conflict') AND (l.resolution='unit' OR w.kind='alias-conflict') "
            "GROUP BY w.source_path,w.raw_target,w.fragment,l.target_path,l.dst_key,l.embed "
            "ORDER BY w.source_path,w.raw_target",
        )
        targets = {}
        for rel, links in groupby(rows, key=lambda row: row[0]):
            replacements = {}
            counts = {}
            remaining = []
            for _, raw_target, fragment, path, key, embed, count in links:
                is_embed = bool(embed)
                occurrence = raw_target, is_embed
                target = path, key, fragment, is_embed
                if target not in targets:
                    targets[target] = _target(view, path, key, fragment, embed=is_embed)
                if replacement := targets[target]:
                    replacements[occurrence] = replacement
                    counts[occurrence] = count
                else:
                    remaining.append({"path": rel, "target": raw_target, "reason": "no writable block name"})
            try:
                if replacements:
                    if vault.in_append_only_tree(rel) is not None:
                        # A unit alias can change both the page and fragment, outside the
                        # append-only pointer rule for another spelling of the same page.
                        raise ValueError("the referring page is append-only")
                    raw, guard = vault.read_guarded_text(root, root / rel)
                    rewritten, matched = _rewrite_page(raw, replacements)
                    remaining.extend(
                        {"path": rel, "target": occurrence[0], "reason": "some occurrences are protected"}
                        for occurrence, count in counts.items() if matched[occurrence] < count
                    )
                    if rewritten == raw:
                        blocked.extend(remaining)
                        continue
                    planned = vault.PlannedWrite(root / rel, rewritten, guard=guard)
                    vault._validate_batch_write_access(root, (planned,))
                    meta = snapshot.page_meta(rel)
                    if meta is None or meta.sha256 != guard.expected_content_hash:
                        raise ValueError("the referrer does not hold the selected link")
                    ready.append((write.PagePut(rel, rewritten.encode("utf-8")), write.Expect(
                        revision=meta.revision, sha256=meta.sha256,
                    )))
            except (OSError, ValueError, OpError) as error:
                remaining.extend({"path": rel, "target": raw, "reason": str(error)} for raw, _ in replacements)
            blocked.extend(remaining)
    if blocked and not export_aliased:
        names = sorted({row["path"] for row in blocked})
        raise OpError(
            "VAULT_STORE_ALIASED_REFERRERS", f"{len(names)} referring pages cannot be rewritten. First: {names[0]}.",
            "Give those links writable targets or use --export-aliased to keep the unresolved list.",
        )
    for offset in range(0, len(ready), read.KEYS_PER_QUERY):
        batch = ready[offset:offset + read.KEYS_PER_QUERY]
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, why, puts=tuple(put for put, _ in batch),
            expect={put.rel: expectation for put, expectation in batch},
        ))
    return len(ready), blocked
