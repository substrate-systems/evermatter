"""Verify the committed content and graph of an offline relayout."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection, DatabaseError
from tempfile import TemporaryDirectory

from .. import epistemic_graph, held_fs, kbdir, layout, lexstore, memory_refs, relayout_record, vault
from ..cli_ops import OpError
from ..collection_store import chain, connection
from ..vault_store import canonicity, ownership, projector, read, referrer_review, relationship_files, relayout_rows, sensitivity_lineage
from ..vault_store import verify as store_verify
from . import collection_move, disclosure, disk_entries, journal, part_move, preflight, repoint, reverse_links, store_change
from .inventory import BATCH_BYTES, BATCH_PAGES, unheld_files
from .links import LinkEdit
from .pointers import PointerEdit


def _edits(
    document: dict,
) -> tuple[dict[str, list[LinkEdit]], dict[str, list[PointerEdit]], dict[str, tuple[repoint.TextEdit, ...]]]:
    links: dict[str, list[LinkEdit]] = defaultdict(list)
    pointers: dict[str, list[PointerEdit]] = defaultdict(list)
    try:
        for value in document["links"]:
            edit = LinkEdit(**value)
            links[edit.page].append(edit)
        for value in document["pointers"]:
            edit = PointerEdit(**value)
            pointers[edit.page].append(edit)
        inverse = {
            page: tuple(repoint.TextEdit(**edit) for edit in edits) for page, edits in document["inverse_edits"].items()
        }
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise OpError("RELAYOUT_AUDIT_INVALID", "Recover the audit for this relayout before verifying it.") from error
    return links, pointers, inverse


def _records(vault_layout: layout.Layout) -> set[str]:
    folder = layout.schema_folder(vault_layout)
    return {f"{folder}/{name}" for name in (layout.RECORD_NAME, relayout_record.RECORD_NAME)}


def _wrong_bytes(path: str) -> OpError:
    return OpError("RELAYOUT_BYTES_CHANGED", f"{path} differs from the bytes that the relayout planned.")


def _require_same_paths(actual: Iterable[str], expected: set[str]) -> None:
    found = set(actual)
    if extra := found - expected:
        raise OpError("RELAYOUT_UNEXPECTED_PATH", f"The store holds an unexpected path after the relayout: {min(extra)}.")
    if missing := expected - found:
        raise OpError("RELAYOUT_PATH_MISSING", f"The store lacks a planned relayout destination: {min(missing)}.")


def _graph_edges(
    conn: Connection, paths: Mapping[str, tuple[str, str]], attachments: Mapping[str, str], gone: Collection[str] = (),
) -> tuple[Counter, dict[tuple, str]]:
    """The edges with each endpoint as its page's or unit's identity, and the path that each of those has here.

    `attachments` maps the path of each file that is no page to its path after the move. A link to such a file has a page
    path as its endpoint, or the file's bare name. Any other endpoint names a page that does not exist. The move leaves
    the text of that link alone, and a text that omits the managed root gets it in a nested vault only, so the two sides
    are compared without it.

    `gone` holds the pages that exist on one side of the move only: the removed hub before it, the restored hub
    after a revert. An edge that starts or ends in one, or in a unit of one, belongs to that side alone.
    """
    places = {identity: path for path, identity in paths.items()}
    names = Counter(path.rsplit("/", 1)[-1] for path in attachments)
    by_name = {name: new for path, new in attachments.items() if names[name := path.rsplit("/", 1)[-1]] == 1}
    nodes: dict[str, tuple] = {epistemic_graph.file_node_key(path): identity for path, identity in paths.items()}
    skipped = {epistemic_graph.file_node_key(path) for path in gone}
    node_rows = epistemic_graph.trusted_source(conn, "graph_node_rows")
    occurrences: Counter = Counter()
    for key, path, reference, anchor, kind, raw in conn.execute(
        f"SELECT node_key, path, unit_ref, anchor, unit_kind, metadata FROM {node_rows} "
        "WHERE kind = ? ORDER BY path, line_start, line_end, node_key",
        (epistemic_graph.CANDIDATE_KIND,),
    ):
        if path in gone:
            skipped.add(key)
        if reference:
            places[("unit", reference)] = path
            nodes[key] = ("unit", reference)
        else:
            # Legacy occurrence keys include the path. Relayout preserves order within the same anchor and form.
            identity = (*paths.get(path, ("path", path)), anchor, kind, json.loads(raw)["form"])
            occurrences[identity] += 1
            nodes[key] = (*identity, occurrences[identity])
            places[nodes[key]] = path

    def endpoint(key: str) -> tuple:
        if (found := nodes.get(key)) is not None:
            return found
        path = key.removeprefix(epistemic_graph.file_node_key(""))
        if path == key:
            return "node", key
        named = path.removesuffix(".md")
        if (new := attachments.get(named) or by_name.get(named)) is not None:
            return "attachment", new
        missing = "missing", kbdir.managed_relative(path, layout=kbdir.Layout.NESTED)
        places[missing] = path
        return missing

    edge_rows = epistemic_graph.trusted_source(conn, "graph_edges")
    return Counter(
        (endpoint(source), endpoint(target), endpoint(page), relation, kind, origin, anchor)
        for source, target, page, relation, kind, origin, anchor in conn.execute(
            "SELECT src_key, dst_key, dst_page_key, raw_relation, relation_type, origin, source_anchor "
            f"FROM {edge_rows}"
        )
        if not {source, target, page} & skipped
    ), places


def _changed_edge(before: tuple[Counter, dict[tuple, str]], after: tuple[Counter, dict[tuple, str]]) -> str:
    """The first relation that only one side holds, by the pages it joins there."""
    (old, old_places), (new, new_places) = before, after
    lost, places = (old - new, old_places) if old - new else (new - old, new_places)
    source, target, _page, relation, *_rest = min(lost, key=repr)
    return (
        f"The relation {relation} from {places.get(source, source[-1])} to {places.get(target, target[-1])} "
        f"{'was lost or changed' if places is old_places else 'is new'}. {disk_entries.RESTORE_IT}"
    )


def _has_table(conn: Connection, table: str) -> bool:
    """Whether the store holds the table, which one from an earlier release may lack."""
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,),
    ).fetchone() is not None


def _reviews(conn: Connection) -> list[tuple]:
    if not _has_table(conn, referrer_review.TABLE):
        return []
    return conn.execute(
        "SELECT source_path, raw_target, kind, target_path, fragment "
        f"FROM {epistemic_graph.trusted_source(conn, referrer_review.TABLE)}"
    ).fetchall()


def _unit_aliases(conn: Connection) -> dict[str, str]:
    if not _has_table(conn, "store_unit_aliases"):
        return {}
    return dict(conn.execute("SELECT old_ref, unit_id FROM store_unit_aliases"))


def _require_kept_rows(
    saved: Connection, current: Connection, moved: Mapping[str, str], gone: set[str],
    links: Mapping[str, list[LinkEdit]],
) -> int:
    """Compare the rows that no derivation can make again with the backup, each under its new path: what a file derives
    from, the links that an earlier edit detached, and the earlier references to units.

    `gone` holds the pages that this move removed and the records that it writes itself. A row that only the store
    holds is allowed, because the commit adds rows for the pages that it writes.
    """
    checked = 0

    def require(held: bool, what: str) -> None:
        nonlocal checked
        checked += 1
        if not held:
            raise OpError(
                "RELAYOUT_ROW_CHANGED", f"The relayout lost or changed {what}. {disk_entries.RESTORE_IT}",
            )

    derivations = {path: facts for path, *facts in canonicity.derivations(current)}
    for path, parent, *facts in canonicity.derivations(saved):
        if path not in gone:
            require(
                derivations.get(moved.get(path, path)) == [moved.get(parent, parent), *facts],
                f"the record of what {path} derives from",
            )

    reviews = set(_reviews(current))
    for page, raw, kind, target, fragment in _reviews(saved):
        edits = [edit for edit in links.get(page, ()) if edit.old.strip() == raw]
        # A link that became plain text needs no review, and neither does a link into a removed page.
        if gone.isdisjoint((page, target)) and not any(edit.unlinks for edit in edits):
            texts = {edit.new.strip() for edit in edits} or {raw}
            place = (moved.get(page, page), kind, moved.get(target, target), fragment)
            require(
                any((place[0], text, *place[1:]) in reviews for text in texts), f"the review of the link {raw} in {page}",
            )

    aliases, before = _unit_aliases(current), _unit_aliases(saved)
    before |= relayout_rows.moved_aliases(before.items(), ((old, new) for old, new in moved.items() if old != new))
    for reference, unit in before.items():
        require(aliases.get(reference) == unit, f"the earlier reference {reference} to a unit")
    return checked


def verify_bytes(root: Path, backup: Path, pending: journal.Pending) -> dict:
    """Compare stored pages, projected binaries and graph relationships with the source backup."""
    try:
        saved, _ = connection._open_read_only(backup, connection.BUSY_TIMEOUT_MS)
    except (DatabaseError, OSError) as error:
        raise OpError("RELAYOUT_BACKUP_INVALID", "Supply a readable backup from before this relayout.") from error
    with closing(saved), layout.relayout_recovery(root), read.snapshot(root) as view:
        if not pending.is_committed(view):
            raise OpError("RELAYOUT_NOT_COMMITTED", "Commit the store change before verifying its bytes.")
        preflight.require_projection_empty(view.connection)
        before, after = preflight._store_stamp(saved), preflight._store_stamp(view.connection)
        if before is None or after is None or before[1] != pending.basis or before[3:] != after[3:]:
            raise OpError("RELAYOUT_BACKUP_STALE", "Supply the backup taken at this relayout's source revision.")
        rows = journal.placed_rows(view, pending)
        moved = {row.old_path: row.new_path for row in rows}
        recorded_ids = {row.old_path: row.exomem_id or "" for row in rows}
        audit = journal.read_audit(view, pending)
        disclosure.require_basis(root, audit["disclosure_basis"], audit.get(disclosure.POLICY_FILES))
        links, pointers, inverse = _edits(audit)
        history = {} if audit.get("reverts") is None else journal.committed_audit(view, audit["reverts"])
        # A page that this move removed is kept in its audit; a page that it restored is kept in the audit it reverts.
        retired = journal.kept_pages(audit, audit.get("retired", {}))
        restored = journal.kept_pages(history, history.get("retired", {}))
        file_manifests = collection_move.verify_files(root, pending.source, pending.target, audit["file_manifests"])
        collection_revisions = 0
        if (collection := audit.get("collection_authority")) is not None:
            preflight.require_collection_projection_empty(view.connection)
            collection_revisions = collection_move.verify_revisions(
                root, saved, view.connection, layout.managed_of(root), collection,
            )
        parts = part_move.verify(root, audit["part_moves"])

        previous_records = _records(pending.source)
        destination_records = _records(pending.target)
        batch: list[tuple[str, str, bytes]] = []
        size = 0
        pages = destination_records.copy()

        def verify_batch() -> None:
            bodies = view.bodies(new for _old, new, _body in batch)
            for old, new, original in batch:
                if new in pages:
                    raise OpError("RELAYOUT_PATH_COLLISION", f"More than one page maps to {new}.")
                restore = repoint.recorded_scalars(history, audit.get("restored_from", {}).get(old))
                expected, undo = repoint.prepare(old, original, links=links.get(old, ()), pointers=pointers.get(old, ()), restore=restore)
                if bodies.get(new) != expected:
                    raise _wrong_bytes(new)
                if inverse.get(old, ()) != undo:
                    raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the inverse edits recorded for {new}.")
                if links.get(old) and audit["link_images"].get(old) != reverse_links.capture_links(expected, links[old], undo):
                    raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the link evidence recorded for {new}.")
                if pointers.get(old) and audit["scalar_positions"].get(old) != repoint.scalar_positions(expected, undo):
                    raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the pointer evidence recorded for {new}.")
                if old in recorded_ids or expected != original:
                    identity = memory_refs.claimed_id(old, original)
                    if recorded_ids.get(old, identity) != identity or (
                        expected != original and memory_refs.claimed_id(new, expected) != identity
                    ):
                        raise OpError("RELAYOUT_ID_CHANGED", f"Restore the original Evermatter identity of {new}.")
                pages.add(new)
            batch.clear()

        for old, body in saved.execute("SELECT path, body FROM store_pages ORDER BY path"):
            if old in previous_records:
                continue
            if old in retired:
                # The page leaves the store. Its recorded bytes must be the backup's, so that the revert restores them.
                if body != retired[old]:
                    raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the bytes that the audit kept for {old}.")
                continue
            if batch and (len(batch) >= BATCH_PAGES or size + len(body) > BATCH_BYTES):
                verify_batch()
                size = 0
            batch.append((old, moved.get(old, old), body))
            size += len(body)
        if batch:
            verify_batch()
        stored = view.bodies(restored)
        for path, body in restored.items():
            if stored.get(path) != body:
                raise _wrong_bytes(path)
        pages.update(restored)
        _require_same_paths((page.path for page in view.pages()), pages)

        binaries: set[str] = set()
        old_binaries: dict[str, str] = {}
        stored_binaries = {binary.path: binary for binary in view.binaries("")}
        with held_fs.acquire(projector.anchor(root)).require() as fs:
            for path, digest, projected, size, canonical in view.connection.execute(
                "SELECT page.path, page.sha256, manifest.sha256, manifest.size, manifest.canonical_sha256 "
                "FROM store_pages page LEFT JOIN store_manifest manifest ON page.path = manifest.path ORDER BY page.path"
            ):
                # The projector can render relationships alongside the canonical page bytes.
                disk = projector.observe(fs, path)
                if (canonical or projected) != digest or disk is None or (disk.sha256, disk.size) != (projected, size):
                    raise _wrong_bytes(path)
            for old, sha, length in saved.execute("SELECT path, sha256, size FROM store_binaries ORDER BY path"):
                new = moved.get(old, old)
                if new in binaries or new in pages:
                    raise OpError("RELAYOUT_PATH_COLLISION", f"More than one file maps to {new}.")
                if recorded_ids.get(old):
                    raise OpError("RELAYOUT_RECORD_INVALID", f"Remove the page identity assigned to binary {new}.")
                row = stored_binaries.get(new)
                disk = projector.observe(fs, new)
                if row is None or disk is None or (row.sha256, row.size) != (sha, length) or disk.sha256 != sha:
                    raise _wrong_bytes(new)
                binaries.add(new)
                old_binaries[old] = new
        _require_same_paths(stored_binaries, binaries)

        claims = Counter(row.exomem_id for row in rows)
        old_ids = {
            row.old_path: ("id", row.exomem_id) if row.exomem_id and claims[row.exomem_id] == 1 else ("path", row.old_path)
            for row in rows
        }
        new_ids = {row.new_path: old_ids[row.old_path] for row in rows}
        graph = {"graph_edges_checked": None, "graph_edges_unchecked": (
            "The move that this one took back held pages that did not derive, so the backup has no complete graph to "
            "compare with. The fresh derivation proves the graph."
        )}
        if not audit.get(store_change.UNDERIVED):
            before_edges = _graph_edges(saved, old_ids, old_binaries, retired)
            after_edges = _graph_edges(view.connection, new_ids, {path: path for path in binaries}, restored)
            if before_edges[0] != after_edges[0]:
                raise OpError("RELAYOUT_GRAPH_CHANGED", _changed_edge(before_edges, after_edges))
            graph = {"graph_edges_checked": before_edges[0].total()}
        kept_rows = _require_kept_rows(saved, view.connection, moved, retired.keys() | previous_records, links)
        # The fresh derivation reads the links as the move wrote them, so only the audit can show a class that a
        # rewritten link lost.
        store_change.require_classes(view.connection, audit, go_on=disk_entries.RESTORE_IT)
        left = store_change.require_membership(root, audit, moved, restored)
    return {
        "store_revision": after[1],
        "pages_checked": len(pages - destination_records),
        "binaries_checked": len(binaries),
        "file_manifests_checked": file_manifests,
        "collection_revisions_checked": collection_revisions,
        "part_pages_checked": parts,
        **graph,
        **left,
        "kept_rows_checked": kept_rows,
    }


DERIVATION_PREFIX = ".evermatter-relayout-verify-"


def _pages_under_a_block(root: Path) -> list[str]:
    """Each page whose projected file is its stored bytes with the managed relationships block after them.

    A file that differs from its page in anything but that block is not listed, so its rows are compared as the file
    derives them.
    """
    with read.snapshot(root) as view:
        shown = [path for (path,) in view.connection.execute(
            "SELECT path FROM store_manifest WHERE canonical_sha256 <> sha256 ORDER BY path"
        )]
        # The bodies stream, so only the paths are held.
        return [
            path for path, body in view.iter_bodies(shown)
            if relationship_files.strip_block((root / path).read_bytes()) == body
        ]


def _pages_that_an_alias_can_answer(root: Path) -> list[str]:
    """In a store with unit aliases, every page with a link to a part of a page.

    Only the store holds the aliases, so a derivation from the files alone lands such a link elsewhere. The link can
    name the page that holds the unit now or one that held it before, so every link with a fragment counts.
    """
    conn, _ = connection._open_read_only(connection.store_path(root), connection.BUSY_TIMEOUT_MS)
    with closing(conn):
        if not _has_table(conn, "store_unit_aliases"):
            return []
        return [path for (path,) in conn.execute(
            "SELECT DISTINCT source_path FROM graph_dependencies WHERE instr(raw_target, '#') > 0 "
            "AND EXISTS (SELECT 1 FROM store_unit_aliases)"
        )]


def compare_derivation(
    root: Path, pending: journal.Pending, work: Path, *, expected_revision: int | None = None,
    expected_collection_head: tuple[int, str | None] | None = None,
) -> store_verify.Comparison:
    """Derive independently from the projected files and compare the store's owned rows."""
    with layout.relayout_recovery(root):
        with read.snapshot(root) as view:
            if not pending.is_committed(view):
                raise OpError("RELAYOUT_NOT_COMMITTED", "Commit the store change before verifying its derived rows.")
            preflight.require_projection_empty(view.connection)
            revision = view.revision
            known = {path for (path,) in view.connection.execute(
                f"SELECT path FROM store_pages UNION SELECT path FROM {lexstore.lexical_source(view.connection, 'pages')}"
            )}
            is_page = ownership.page_classifier(layout.managed_of(root))
            came = {path for path in unheld_files(root, view.connection) if is_page(path)}
            if ((expected_revision is not None and revision != expected_revision)
                    or (expected_collection_head is not None and chain.recorded_head(view.connection) != expected_collection_head)):
                raise OpError("RELAYOUT_STORE_CHANGED", "Rerun verification against the current store revision.")
        if layout.bind(root).layout is not pending.target:
            raise OpError("RELAYOUT_LAYOUT_CHANGED", "Restore the projected layout record before verifying it.")
        # Another verification may have a derivation open, so this run owns only its own directory.
        with TemporaryDirectory(dir=work, prefix=DERIVATION_PREFIX) as temporary:
            expected = Path(temporary) / "expected.sqlite3"
            # One request snapshot holds every derivation: a class scope's lineage is read in it, in batches.
            with read.request_snapshot(root):
                # The derivation reads every page on the disk. One that came since the move would look like a wrong row.
                preflight.require_none(
                    sorted(came | ({vault.relative_posix(path, root) for path in lexstore.corpus_paths(root)} - known)),
                    "These pages came after the relayout, and the service did not read them yet",
                    "Move them out of the vault and run --verify again. Bring them back when the service runs.",
                )
                _, policy, _ = disclosure.read_policy(root)
                again = sorted({*_pages_under_a_block(root), *_pages_that_an_alias_can_answer(root)})
                store_verify.derive_expected(root, expected, scopes=not again)
                if again:
                    store_verify.rederive_expected(root, expected, connection.store_path(root), again)
            conn, _ = connection._open_read_only(connection.store_path(root), connection.BUSY_TIMEOUT_MS)
            with closing(conn):
                conn.execute("ATTACH DATABASE ? AS expected", (f"{expected.as_uri()}?mode=ro",))
                conn.execute("BEGIN")
                stamp = preflight._store_stamp(conn)
                if (stamp is None or stamp[1] != revision
                        or (expected_collection_head is not None and chain.recorded_head(conn) != expected_collection_head)):
                    raise OpError("RELAYOUT_STORE_CHANGED", "Rerun verification against the current store revision.")
                derived = store_verify.compare_attached(conn, scope_lineage=bool(policy and policy.class_scope_ids))
            return _with_lineage(root, derived)


def _with_lineage(root: Path, derived: store_verify.Comparison) -> store_verify.Comparison:
    """Compare the store's sensitivity lineage with a fresh derivation too.

    A missing class refuses, and so does an item whose lineage is not proven for what the store holds: a class scope
    added later would read it as it stands. A class that only the store holds is allowed, as a pending recheck is.
    """
    lineage = sensitivity_lineage.compare_with_fresh(root)
    if lineage["state"] == "absent":
        return derived
    found = [
        store_verify.Difference("sensitivity_support", lineage["missing_count"], tuple(
            f"{item['item']} lacks {', '.join(item['classes'])}" for item in lineage["missing"][:5]
        )),
        store_verify.Difference("sensitivity_items", lineage["behind"], tuple(lineage["unproven"][:5])),
    ]
    return store_verify.Comparison(
        (*derived.tables, *(difference.table for difference in found)),
        (*derived.differences, *(difference for difference in found if difference.rows)),
    )
