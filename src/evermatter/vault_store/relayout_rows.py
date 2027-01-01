"""Move the rows of a relayout that a derivation reads or keeps, and empty the graph that it writes again.

The commit that moves the pages also owes the whole-vault pass (`rederive.record_overlay_change`), which derives
every page again from its stored bytes before a reader returns. So no derived row is translated from one layout to
the other here. A row moves because the pass reads it before it reaches its page, such as a title or an identity,
or because no derivation can make it again, such as the record of a link that an earlier edit detached.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import PurePosixPath
from sqlite3 import Connection

from .. import context_refs, epistemic_graph, memory_refs, vault
from ..kbdir import Managed
from . import name_mention_pass, referrer_review, sensitivity_lineage


def rekey(
    conn: Connection, paths: Mapping[str, str], links: Iterable[tuple[str, str, str]],
    source: Managed, destination: Managed,
) -> None:
    """Move every row that the coming whole-vault pass reads or keeps, inside the canonical relayout commit.

    `links` holds each link whose text the move changes: its page's old path, the old text and the new text.
    """
    links = tuple(links)
    with path_map(conn, paths):
        rekey_catalogue(conn)
        rekey_admission(conn)
        rekey_reviews(conn, links)
        rekey_unit_aliases(conn)
        _update_path(conn, "store_derivation_queue", "path")
        epistemic_graph.clear_derived_rows(conn)
        sensitivity_lineage.move_items(
            conn, paths, ((old, new) for _page, old, new in links), source=source, destination=destination,
        )


def record_projection_mtimes(conn: Connection, revision: int) -> None:
    """Settle the catalogue timestamps for pages projected at the relayout revision."""
    # A byte-identical rename can retain a catalogue row derived before the source file finished projecting.
    conn.execute(
        "UPDATE pages SET mtime_ns = stored.mtime_ns FROM store_pages stored "
        "WHERE stored.revision = ? AND pages.path = stored.path AND pages.mtime_ns <> stored.mtime_ns",
        (revision,),
    )


@contextmanager
def path_map(conn: Connection, paths: Mapping[str, str]) -> Iterator[None]:
    """Share one indexed map among the row owners in the writer's transaction."""
    conn.execute("CREATE TEMP TABLE relayout_paths(old_path TEXT PRIMARY KEY, new_path TEXT NOT NULL UNIQUE)")
    try:
        conn.executemany(
            "INSERT INTO relayout_paths VALUES (?, ?)",
            ((old, new) for old, new in paths.items() if old != new),
        )
        yield
    finally:
        conn.execute("DROP TABLE temp.relayout_paths")


def _update_path(conn: Connection, table: str, column: str) -> None:
    # Each caller supplies identifiers from the packaged store schema. Vault paths enter the temporary table as data.
    conn.execute(
        f"UPDATE {table} AS target SET {column} = moves.new_path FROM relayout_paths AS moves "
        f"WHERE target.{column} = moves.old_path"
    )


def rekey_catalogue(conn: Connection) -> None:
    """Relocate catalogue and inbound rows, retaining their full-text row IDs."""
    titles = conn.execute(
        "SELECT move.old_path, move.new_path, page.title FROM relayout_paths move "
        "JOIN pages page ON page.path = move.old_path"
    ).fetchall()
    conn.executemany(
        "UPDATE wikilink_keys SET path = ?, path_key = ?, stem_key = ?, title_key = ? WHERE path = ?",
        ((new, *vault.wikilink_keys(new, title), old) for old, new, title in titles),
    )
    # The generation of a page without a portable reference includes its path, so that page's summary goes, and a
    # link into it lands from the stored bytes until the pass writes the summary again.
    conn.execute("""
        UPDATE pages SET path = move.new_path, structure_json =
            CASE WHEN coalesce(structure_json ->> '$.parent_ref', '') = '' THEN NULL ELSE structure_json END
        FROM relayout_paths move WHERE pages.path = move.old_path
    """)
    _update_path(conn, "pages", "emitted_parent_path")
    _update_path(conn, "semantic_units", "parent_path")
    _update_path(conn, "unit_row_keys", "parent_path")
    _update_path(conn, "unit_categories", "parent_path")
    conn.execute(
        "INSERT OR IGNORE INTO unit_revisions(parent_path, revision) "
        "SELECT move.new_path, revisions.revision FROM relayout_paths move "
        "JOIN unit_revisions revisions ON revisions.parent_path = move.old_path"
    )
    conn.execute("DELETE FROM unit_revisions WHERE parent_path IN (SELECT old_path FROM relayout_paths)")
    _update_path(conn, "inbound_links", "source_path")
    conn.executemany(
        "UPDATE inbound_sources SET path = ?, stem = ? WHERE path = ?",
        ((new, PurePosixPath(new).stem, old) for old, new in conn.execute("SELECT old_path, new_path FROM relayout_paths")),
    )


def rekey_reviews(conn: Connection, links: Iterable[tuple[str, str, str]]) -> None:
    """Keep each record of a link that an earlier edit detached: it names both pages and the link as written."""
    conn.executemany(
        f"UPDATE {referrer_review.TABLE} SET raw_target = ? WHERE source_path = ? AND raw_target = ?",
        ((new.strip(), page, old.strip()) for page, old, new in links),
    )
    _update_path(conn, referrer_review.TABLE, "source_path")
    _update_path(conn, referrer_review.TABLE, "target_path")


def rekey_unit_aliases(conn: Connection) -> None:
    """Let each earlier reference to a unit answer under its page's new path too.

    A page without an identity is referenced by its path, so a rewritten link asks for the new path. The old
    reference stays for a link that still names it.
    """
    moved = moved_aliases(
        conn.execute("SELECT old_ref, unit_id FROM store_unit_aliases"),
        conn.execute("SELECT old_path, new_path FROM relayout_paths"),
    )
    conn.executemany(
        # A reference that an earlier relayout left at the new path names what this page holds now.
        "INSERT INTO store_unit_aliases(old_ref, unit_id) VALUES (?, ?) "
        "ON CONFLICT(old_ref) DO UPDATE SET unit_id = excluded.unit_id",
        moved.items(),
    )


def moved_aliases(aliases: Iterable[tuple[str, str]], moves: Iterable[tuple[str, str]]) -> dict[str, str]:
    """The reference under the new path of its page, with the unit, for each of `aliases` that names a page by path."""
    pages = {
        context_refs.stored(context_refs.vault_ref(old)): context_refs.stored(context_refs.vault_ref(new))
        for old, new in moves
    }
    held = ((*reference.partition("#"), unit) for reference, unit in aliases)
    return {pages[page] + mark + anchor: unit for page, mark, anchor, unit in held if page in pages}


def rekey_admission(conn: Connection) -> None:
    """Keep the moved pages' identity claims and their proved governance facts."""
    rows = conn.execute("""
        SELECT move.old_path, move.new_path, admission.subject
        FROM relayout_paths move JOIN page_admission admission ON admission.path = move.old_path
    """)

    def updates():
        for old, new, text in rows:
            subject = json.loads(text)
            if subject is not None:
                subject["path"] = new
            yield old, new, json.dumps(subject, sort_keys=True, separators=(",", ":"))

    conn.execute("CREATE TEMP TABLE relayout_subjects(old_path TEXT PRIMARY KEY, new_path TEXT NOT NULL, subject TEXT NOT NULL)")
    try:
        conn.executemany("INSERT INTO relayout_subjects VALUES (?, ?, ?)", updates())
        conn.execute("""
            UPDATE page_admission SET path = moved.new_path, subject = moved.subject
            FROM relayout_subjects moved WHERE page_admission.path = moved.old_path
        """)
    finally:
        conn.execute("DROP TABLE temp.relayout_subjects")
    _update_path(conn, "page_scope_set", "path")
    _update_path(conn, "page_scope_set", "inherit_path")
    _update_path(conn, "scope_set_queue", "path")
    conn.execute("""
        UPDATE page_scope_set AS member SET inherit_sha256 = parent.sha256
        FROM store_pages parent JOIN relayout_paths move ON parent.path = move.new_path
        WHERE member.inherit_path = parent.path
    """)
    _update_path(conn, "identities", "path")
    conn.execute("UPDATE identities SET path_head = NULL WHERE path IN (SELECT new_path FROM relayout_paths)")
    memory_refs.fill_path_heads(conn)
    _update_path(conn, "prior_paths", "path")
    conn.executemany(
        "INSERT OR IGNORE INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
        (
            (old, new, memory_refs.prior_stem(old))
            for old, new in conn.execute("""
                SELECT move.old_path, move.new_path FROM relayout_paths move
                JOIN identities identity ON identity.path = move.new_path
            """)
        ),
    )
    _update_path(conn, "store_unit_block_names", "path")
    _update_path(conn, "store_unit_block_conflicts", "path")
    _update_path(conn, name_mention_pass.ENTITIES, "path")
