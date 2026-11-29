"""Durable cursors for graph dependencies that a page edit must re-land."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from sqlite3 import Connection, OperationalError

NAME_MENTION_BATCH = 20


@dataclass(slots=True)
class NameLookups:
    """Cap indexed name probes as well as the graph rows one batch re-derives."""

    remaining: int = NAME_MENTION_BATCH


def create_schema(conn: Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS graph_dependency_pass (
            path TEXT PRIMARY KEY, revision INTEGER NOT NULL,
            lookup_keys TEXT NOT NULL, fragments_only INTEGER NOT NULL,
            key_offset INTEGER NOT NULL, after_path TEXT NOT NULL,
            name_keys TEXT NOT NULL DEFAULT '[]'
        )
    """)
    if not has_name_keys(conn):
        conn.execute("ALTER TABLE graph_dependency_pass ADD COLUMN name_keys TEXT NOT NULL DEFAULT '[]'")


def has_name_keys(conn: Connection) -> bool:
    return any(row[1] == "name_keys" for row in conn.execute("PRAGMA table_info(graph_dependency_pass)"))


def canonical_name_spellings(
    conn: Connection, root: Path, paths: Sequence[str],
) -> dict[str, frozenset[str]]:
    """Read only the affected Entity records from this transaction's canonical image."""
    from .. import entity_recurrence, name_mentions

    candidates = [path for path in paths if path.startswith(entity_recurrence.entities_prefix())]
    if not candidates or not has_name_keys(conn):
        return {}
    rows = conn.execute(
        "SELECT path, frontmatter_json FROM store_pages WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps(candidates),),
    )
    index = name_mentions.index_frontmatter(
        root,
        ((path, json.loads(frontmatter or "{}")) for path, frontmatter in rows),
    )
    return dict(index.names_by_path)


def retain_name_changes(
    conn: Connection, before: dict[str, frozenset[str]], after: dict[str, frozenset[str]], revision: int,
) -> None:
    """Keep old and new name keys until this commit's intent and its dependants run."""
    from ..name_mentions import changed_keys

    paths = [path for path in before.keys() | after.keys() if before.get(path) != after.get(path)]
    pending = for_paths(conn, paths)
    for path in paths:
        older = pending.get(path) or DependencyPass(path, revision - 1, (), True)
        keys = changed_keys({path: before.get(path, frozenset())}, {path: after.get(path, frozenset())})
        keys.update(older.name_keys)
        if keys:
            # The older revision makes the drain apply the new page intent before resuming fan-out.
            save(conn, replace(older, revision=revision - 1, key_offset=0, after="", name_keys=tuple(sorted(keys))))


@dataclass(frozen=True, slots=True)
class DependencyPass:
    path: str
    revision: int
    keys: tuple[str, ...]
    fragments_only: bool
    key_offset: int = 0
    after: str = ""
    name_keys: tuple[str, ...] = ()

    def batch(
        self, conn: Connection, limit: int, *, covered: set[str] | frozenset[str] = frozenset(),
        include_relationships: bool = False,
        name_candidates: Callable[[Connection, str, str, int], Iterable[tuple[str, str]]] | None = None,
        name_lookups: NameLookups | None = None,
    ) -> tuple[list[str], DependencyPass | None]:
        """Seek at most `limit` source paths across the target's indexed dependency names."""
        found: list[str] = []
        found_paths: set[str] = set()
        after = self.after
        filter_fragment = " AND instr(raw_target, '#') > 0" if self.fragments_only else ""
        authored_end = len(self.keys) + int(include_relationships)
        name_dependencies_end = authored_end + len(self.name_keys)
        budget = name_lookups if name_lookups is not None else NameLookups()
        for index in range(self.key_offset, name_dependencies_end + len(self.name_keys)):
            if index >= authored_end:
                if budget.remaining == 0:
                    return found, replace(self, key_offset=index, after=after)
                budget.remaining -= 1
            size = limit + len(covered) + 1
            if index >= name_dependencies_end:
                key = self.name_keys[index - name_dependencies_end]
                rows = (name_candidates or self._name_candidates)(conn, key, after, size)
            elif index >= authored_end:
                from ..epistemic_graph import name_mention_dependency_key

                key = name_mention_dependency_key(self.name_keys[index - authored_end])
                rows = self._paths(conn, key, after, size)
            elif index == len(self.keys):
                from . import relationships

                rows = ((path, path) for (path,) in relationships.relanding_sources(
                    conn, self.path, after=after, limit=size, page_targets=not self.fragments_only,
                ))
            else:
                rows = self._paths(conn, self.keys[index], after, size, filter_fragment)
            for path, position in rows:
                if path in covered or path in found_paths:
                    after = position
                    continue
                if len(found) == limit:
                    return found, replace(self, key_offset=index, after=after)
                found.append(path)
                found_paths.add(path)
                after = position
            after = ""
        return found, None

    @staticmethod
    def _paths(conn: Connection, key: str, after: str, size: int, fragment: str = ""):
        return ((path, path) for (path,) in conn.execute(
            "SELECT DISTINCT source_path FROM graph_dependencies "
            f"WHERE lookup_key = ? AND source_path > ?{fragment} ORDER BY source_path LIMIT ?",
            (key, after, size),
        ))

    @staticmethod
    def _name_candidates(conn: Connection, key: str, after: str, size: int):
        from .. import lexstore

        # A rowid seek is indexed. A rewritten row can move only when its graph is also
        # re-derived against the current names. A change of scan mode restarts its own seek.
        indexed = lexstore.name_mention_index_ready(conn)
        mode = "index" if indexed else "scan"
        held_mode, _, held_after = after.partition(":")
        return ((path, f"{mode}:{rowid}") for rowid, path in lexstore.name_mention_candidates(
            conn, key, after=int(held_after) if mode == held_mode else 0, limit=size, indexed=indexed,
        ))


def for_intents(conn: Connection, intents: Sequence[tuple[str, int]]) -> dict[str, DependencyPass]:
    """Return cursors that belong to the current receipts. A newer edit supersedes its cursor."""
    cursors = for_paths(conn, [path for path, _ in intents])
    return {path: cursors[path] for path, revision in intents
            if path in cursors and cursors[path].revision == revision}


def for_paths(conn: Connection, paths: Sequence[str]) -> dict[str, DependencyPass]:
    if not paths:
        return {}
    name_keys = "name_keys" if has_name_keys(conn) else "'[]'"
    try:
        rows = conn.execute(
            f"SELECT path, revision, lookup_keys, fragments_only, key_offset, after_path, {name_keys} "
            "FROM graph_dependency_pass WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(paths),),
        ).fetchall()
    except OperationalError:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'graph_dependency_pass'"
        ).fetchone() is not None:
            raise
        return {}  # The owner upgrade has not created its derived objects yet.
    return {path: DependencyPass(path, revision, tuple(json.loads(keys)), bool(fragments), index,
                                 after, tuple(json.loads(names)))
            for path, revision, keys, fragments, index, after, names in rows}


def save(conn: Connection, cursor: DependencyPass) -> None:
    if cursor.name_keys or has_name_keys(conn):
        conn.execute(
            "INSERT OR REPLACE INTO graph_dependency_pass"
            "(path, revision, lookup_keys, fragments_only, key_offset, after_path, name_keys) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cursor.path, cursor.revision, json.dumps(cursor.keys), cursor.fragments_only,
             cursor.key_offset, cursor.after, json.dumps(cursor.name_keys)),
        )
        return
    conn.execute(
        "INSERT OR REPLACE INTO graph_dependency_pass"
        "(path, revision, lookup_keys, fragments_only, key_offset, after_path) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (cursor.path, cursor.revision, json.dumps(cursor.keys), cursor.fragments_only,
         cursor.key_offset, cursor.after),
    )


def discard(conn: Connection, paths: Sequence[str]) -> None:
    try:
        conn.executemany("DELETE FROM graph_dependency_pass WHERE path = ?", ((path,) for path in paths))
    except OperationalError:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'graph_dependency_pass'"
        ).fetchone() is not None:
            raise
