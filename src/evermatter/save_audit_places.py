"""Where a page's stored relations led when its claims were made, for the save audit.

The store keeps a relation of a unit beside its page, with the page or the unit that it leads to. When that target gets
another place, Python writes the graph rows of the citing page anew and leaves its claims as they are: a moved page
answers to its old names as well (`sensitivity_lineage._set_names`), so no claim is lost. The claims of a sound page can
thus name the place where the target was, beside graph rows that name the one where it is. An audit that worked out both
from today's place would accuse the save of each page whose source was moved later.

An older place counts only if the store's own trail says that the target left it after the page was written, and only if
the claims name it. Everything else about the claims is compared as before.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import unquote

from . import page_lineage, trash_metadata
from .context_refs import encoded_path
from .epistemic_graph import page_file_key
from .vault_store import sensitivity_lineage


def _with_older(conn: sqlite3.Connection, path: str, since: int) -> Iterator[str]:
    """``path``, and the paths that its page had after the commit ``since``, the newest first."""
    yield path
    until = None
    while True:
        # The row of the new path names the old one, and a commit moves a page once.
        moved = conn.execute(
            "SELECT from_path, revision FROM store_audit WHERE path = ?1 AND operation = 'move' AND from_path IS NOT NULL "
            "AND revision > ?2 AND (?3 IS NULL OR revision < ?3) ORDER BY seq DESC LIMIT 1", (path, since, until)).fetchone()
        if moved is None:
            return
        path, until = moved
        yield path


def _homes(conn: sqlite3.Connection, unit: str) -> set[str]:
    """The pages that the older references of a unit name. A unit that moves to another page keeps each reference."""
    homes = set()
    for (reference,) in conn.execute("SELECT old_ref FROM store_unit_aliases WHERE unit_id = ?", (unit,)).fetchall():
        page = reference.partition("#")[0]
        homes.update(key for (key,) in conn.execute(
            "SELECT i.key FROM sensitivity_names AS n JOIN sensitivity_items AS i USING (item_id) WHERE n.lookup_key = ?",
            (sensitivity_lineage.ref_key(page),)))
        if (named := encoded_path(page)) is not None:
            homes.add(unquote(named))
    return homes


def older(conn: sqlite3.Connection, page: str) -> dict[str, str]:
    """The place by which the claims of ``page`` name the target of a stored relation, for each target that left it since."""
    if not sensitivity_lineage.owner_tables_present(conn):
        return {}
    (since,) = conn.execute("SELECT revision FROM store_pages WHERE path = ?", (page,)).fetchone()
    named = {target for (target,) in conn.execute(
        "SELECT c.target FROM sensitivity_items AS i JOIN sensitivity_claims AS c ON c.stater = i.item_id "
        "WHERE i.key = ?", (page,))}
    found = {}
    for relation, unit, now in conn.execute(
        "SELECT r.id, r.target_unit_id, coalesce(t.parent_path, r.target_page_path) FROM store_unit_ids AS s "
        "JOIN store_relationships AS r ON r.source_unit_id = s.id AND r.retired_revision IS NULL "
        "LEFT JOIN store_unit_ids AS t ON t.id = r.target_unit_id WHERE s.parent_path = ?", (page,)).fetchall():
        places = [*_with_older(conn, now, since)]
        for home in _homes(conn, unit) - {*places} if unit is not None else ():
            left = [*_with_older(conn, home, since)]
            # The commit that moves a unit writes both pages.
            if conn.execute(
                "SELECT 1 FROM store_audit AS a JOIN store_audit AS b USING (revision) WHERE a.revision > ? "
                "AND a.path IN (SELECT value FROM json_each(?)) AND b.path IN (SELECT value FROM json_each(?))",
                (since, json.dumps(left), json.dumps(places))).fetchone():
                places += left
        # A claim of a relation holds the graph's key of the place. Without such a claim it is today's, the first one.
        place = max(places, key=lambda place: page_file_key(place) in named)
        if place != now:
            found[relation] = place
    return found


def derive_claims(conn: sqlite3.Connection, root: Path, page: str, places: Mapping[str, str]) -> None:
    """Derive the lineage of ``page`` with the target of each relation in ``places`` at that place.

    While this derives, two views stand before the tables that the claims are read from. An error leaves them to the
    caller's rollback.
    """
    keys = {relation: page_file_key(place) for relation, place in places.items()}
    conn.create_function("audit_place", 1, places.get)
    conn.create_function("audit_place_key", 1, keys.get)
    conn.execute(
        "CREATE TEMP VIEW store_relationships AS SELECT id, source_unit_id, relation_type, retired_revision, "
        "iif(audit_place(id) IS NULL, target_unit_id, NULL) AS target_unit_id, "
        "coalesce(audit_place(id), target_page_path) AS target_page_path FROM main.store_relationships")
    conn.execute(
        "CREATE TEMP VIEW graph_edges AS SELECT source_path, src_key, dst_key, relation_type, raw_relation, metadata, origin, "
        "coalesce(audit_place_key(metadata ->> '$.stored_relationship'), dst_page_key) AS dst_page_key FROM main.graph_edges")
    sensitivity_lineage.derive_pages(conn, root, [page], sensitivity_lineage.stored_page_source(conn))
    conn.execute("DROP VIEW temp.graph_edges")
    conn.execute("DROP VIEW temp.store_relationships")


def deletion_names(conn: sqlite3.Connection, root: Path, page: str) -> set[str]:
    """The names of ``page`` that only the file beside it in the bin tells.

    That file gets its name after the commit of the delete (`vault_store.binaries.relocated`). So the delete stores these
    names as ones that the page left, and every later derivation stores them as ones that it has. Both are sound.
    """
    left, _is_untold = trash_metadata.trashed_from(trash_metadata.PlacementCensus(root), page)
    if left is None:
        return set()
    (body,) = conn.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone()
    stated = sensitivity_lineage._header_parse(page, body)
    priors = page_lineage.prior_paths(stated.frontmatter, page) if stated.frontmatter is not None else ()
    return sensitivity_lineage.page_names(left, None, None, ()) - sensitivity_lineage.page_names(page, stated.title, None, priors)
