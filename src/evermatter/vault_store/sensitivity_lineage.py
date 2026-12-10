"""Sensitivity lineage: each stored item's effective sensitivity classes, kept by the store thread.

OpenSpec derive-sensitivity-lineage, D1 to D7. An item is a stored page, a Records row, a row's
history companion, or a binary. Its effective classes are its own classes plus the effective classes
of every item that its claims name. A claim is a citation through a relation that carries the closed
behaviour ``inherits_sensitivity``; the registry decides which relations do, so no relation, class
or vocabulary appears in this module.

The derivation keeps the tables: the page step runs in the derivation transaction after the graph
rows (``derive_pages``), and the store thread follows every Records row write (``tick``). Growth is
synchronous: a new class reaches every transitive citer in the transaction that adds it. A lost class
is proven lazily: a recheck work row lets the next tick keep only the support that an ``own`` holder
or a retired name still proves. So at every committed snapshot, every citer holds every class that
its target holds, and an item may only over-hold a class until its recheck.

The kernel reads the classes through ``page_classes`` and ``prefetch``, at the request's snapshot. An
item whose lineage the store cannot prove at that snapshot answers None, and a class scope withholds it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import relation_registry, sensitivity_classes
from ..collection_store import schema

if TYPE_CHECKING:
    from ..structured_collections import LinkDeclaration

log = logging.getLogger(__name__)

#: The closed relation behaviour that makes a citation a claim (`relation_registry.RELATION_BEHAVIOURS`).
BEHAVIOUR = "inherits_sensitivity"
#: The closed `basis` values of a support row: the item's own label, or a class that a claim brought.
OWN, CITED = "own", "cited"
#: The closed kind of a work row.
RECHECK = "recheck"
#: The tables of the owner object, which a rollback drops with the other derived tables.
TABLES = (
    "sensitivity_items", "sensitivity_support", "sensitivity_names", "sensitivity_claims", "sensitivity_edges",
    "sensitivity_work",
)
#: Durable store data outside the owner object: no pass rebuilds it, and a rollback keeps it.
RETIRED = "sensitivity_retired"
#: Database triggers mark the pages, Records rows and binaries that need a new lineage proof.
OWED = "sensitivity_owed"
#: The `store_meta` keys of this module.
READY = "sensitivity_lineage_ready"
DIGEST = "sensitivity_claim_rules"
PAGES_STAMP = "sensitivity_pages_stamp"
#: A rows stamp is kept for each collection, under this prefix and the collection id.
ROWS_STAMP = "sensitivity_rows_stamp:"
#: A vault-relative page path never starts with "/", so these item keys cannot share a page's key.
ROW_KEY = "/row/"
HISTORY_KEY = "/history/"
BINARY_KEY = "/binary/"
#: The prefix of the lookup key that a canonical ref answers to (`reference_index.link_match`), so a ref never
#: shares a key with a path or a title that happens to spell it.
REF_KEY = "\x00ref:"
#: Binary ownership uses exact page paths. An unrelated page with the same title or stem cannot own a binary.
PATH_KEY = "\x00path:"

_OWNED_PAGE_DEBT = f"EXISTS(SELECT 1 FROM {OWED} WHERE key < '/' OR key >= '0')"


def _row_has_citers(row_id: str) -> str:
    return (
        "EXISTS(SELECT 1 FROM sensitivity_items i JOIN sensitivity_edges e ON e.target = i.item_id "
        f"WHERE i.key = '{ROW_KEY}' || {row_id})"
    )


def create_outside_tables(conn: sqlite3.Connection, *, temp: bool = False) -> None:
    """Create the two tables outside the owner object, which survive a rollback and a new migration.

    `temp` creates private copies that shadow the store's own tables, for a fresh derivation (`compare_with_fresh`).
    """
    table = "TEMP TABLE" if temp else "TABLE"
    conn.execute(f"""CREATE {table} IF NOT EXISTS {RETIRED}(
        lookup_key TEXT NOT NULL,
        class TEXT NOT NULL,
        PRIMARY KEY(lookup_key, class)
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"""CREATE {table} IF NOT EXISTS {OWED}(
        key TEXT PRIMARY KEY,
        cited INTEGER NOT NULL DEFAULT 0 CHECK(cited IN (0, 1))
    ) STRICT, WITHOUT ROWID""")


def create_schema(conn: sqlite3.Connection, *, temp: bool = False) -> None:
    """Create the owner object's tables, indexes and debt triggers, inside the caller's transaction.

    Runs after `page_admission.create_schema`, whose table the page triggers watch. `temp` creates private
    copies of the tables and indexes, with no trigger, as `create_outside_tables` does.
    """
    table, index = ("TEMP TABLE", "temp.") if temp else ("TABLE", "")
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_items(
        item_id INTEGER PRIMARY KEY,
        key TEXT NOT NULL UNIQUE,
        content TEXT,
        generation INTEGER NOT NULL DEFAULT 0
    ) STRICT""")
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_support(
        item_id INTEGER NOT NULL,
        class TEXT NOT NULL,
        basis TEXT NOT NULL CHECK(basis IN ('{OWN}', '{CITED}')),
        PRIMARY KEY(item_id, class, basis)
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_support_class ON sensitivity_support(class, item_id)")
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_names(
        lookup_key TEXT NOT NULL,
        item_id INTEGER NOT NULL,
        prior INTEGER NOT NULL DEFAULT 0 CHECK(prior IN (0, 1)),
        PRIMARY KEY(lookup_key, item_id)
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_names_item ON sensitivity_names(item_id)")
    # `target` is the claim as its author wrote it: one target gives several lookup keys, and the owner's
    # listing of claims that name nothing groups them by it (`figures`).
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_claims(
        stater INTEGER NOT NULL,
        lookup_key TEXT NOT NULL,
        reverse INTEGER NOT NULL CHECK(reverse IN (0, 1)),
        target TEXT NOT NULL,
        PRIMARY KEY(stater, lookup_key, reverse)
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_claims_key ON sensitivity_claims(lookup_key)")
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_edges(
        citer INTEGER NOT NULL,
        target INTEGER NOT NULL,
        stater INTEGER NOT NULL,
        lookup_key TEXT NOT NULL,
        PRIMARY KEY(citer, target, stater, lookup_key)
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_edges_target ON sensitivity_edges(target, citer)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_edges_stater ON sensitivity_edges(stater, lookup_key)")
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_work(
        kind TEXT NOT NULL CHECK(kind IN ('{RECHECK}')),
        item_id INTEGER NOT NULL,
        class TEXT NOT NULL,
        PRIMARY KEY(kind, item_id, class)
    ) STRICT, WITHOUT ROWID""")
    if temp:
        return
    # Every page derivation writes `page_admission` and no commit does, so these rows are the page's debt.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_page_{event.lower()} AFTER {event} ON page_admission "
            f"BEGIN INSERT OR IGNORE INTO {OWED}(key, cited) VALUES ({row}.path, 0); END"
        )
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_{event.lower()} AFTER {event} ON store_binaries "
            f"BEGIN INSERT OR IGNORE INTO {OWED}(key) VALUES ('{BINARY_KEY}' || {row}.path); END"
        )
    # A new or removed body link changes which pages a binary claims. Look up only existing binary names.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "NEW")):
        body_link = "OLD.body_link OR NEW.body_link" if event == "UPDATE" else f"{row}.body_link"
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_link_{event.lower()} "
            f"AFTER {event} ON graph_dependencies WHEN {body_link} BEGIN INSERT OR IGNORE INTO {OWED}(key) "
            "SELECT i.key FROM sensitivity_names n JOIN sensitivity_items i ON i.item_id = n.item_id "
            f"WHERE n.lookup_key = {row}.lookup_key AND i.key >= '{BINARY_KEY}' AND i.key < '{BINARY_KEY[:-1]}0'; END"
        )
    # Replacing bytes at the same path changes the content proof even when none of the claims moves.
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_update AFTER UPDATE OF sha256 ON store_binaries "
        f"WHEN OLD.sha256 != NEW.sha256 BEGIN INSERT OR IGNORE INTO {OWED}(key) VALUES ('{BINARY_KEY}' || NEW.path); END"
    )
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'item_rows'").fetchone():
        # Every row write, retraction and floor reprojection inserts or updates its `item_rows` row. The debt is
        # marked `cited` when a stored edge already names the row, so the request overlay withholds its citers.
        has_citers = _row_has_citers("NEW.row_id")
        merge_debt = "ON CONFLICT(key) DO UPDATE SET cited = MAX(cited, excluded.cited); END"
        for event in ("INSERT", "UPDATE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_row_{event.lower()} AFTER {event} ON item_rows "
                f"BEGIN INSERT INTO {OWED}(key, cited) VALUES ('{ROW_KEY}' || NEW.row_id, {has_citers}) {merge_debt}"
            )
        # A writer can make a first release check before its transaction binds the current version's Sources.
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS sensitivity_owed_row_source AFTER INSERT ON version_source_bindings "
            f"BEGIN INSERT INTO {OWED}(key, cited) SELECT '{ROW_KEY}' || r.row_id, {has_citers} FROM item_rows r "
            f"WHERE r.row_id = NEW.row_id AND r.row_version = NEW.row_version {merge_debt}"
        )


def owner_tables_present(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN "
        f"({', '.join('?' for _ in (*TABLES, OWED, RETIRED))})",
        (*TABLES, OWED, RETIRED),
    ).fetchone()[0] == len(TABLES) + 2


# ---------------------------------------------------------------------------------------------- claims and names


def ref_key(value: object) -> str | None:
    """The lookup key of a canonical page or row ref, else None."""
    from ..collection_store import reference_index

    match = reference_index.link_match(str(value or "").strip())
    return None if match is None else REF_KEY + match


def claim_keys(value: object) -> frozenset[str]:
    """The lookup keys of one claimed target, as an author wrote it: a ref, a path or a title."""
    from .. import epistemic_graph

    text = str(value or "").strip()
    if not text:
        return frozenset()
    key = ref_key(text)
    if key is not None:
        return frozenset((key,))
    return frozenset(epistemic_graph.dependency_lookup_keys(text))


#: An item's claims: each `(lookup key, reverse)` with the target, as its author wrote it, that gave the key.
Claims = dict[tuple[str, int], str]


def _claim(claims: Claims, target: str, *, reverse: bool = False, both: bool = False) -> None:
    """Add the claims on `target`: reverse ones put the claim on the other item, and `both` claims both ways."""
    for key in claim_keys(target):
        claims.setdefault((key, int(reverse)), str(target))
        if both:
            claims.setdefault((key, int(not reverse)), str(target))


def page_names(path: str, title: str | None, identity: str | None, priors: Iterable[str]) -> set[str]:
    """Every lookup key the page answers to: its path, stem and title keys, its identity and prior paths."""
    from .. import epistemic_graph, memory_refs

    names = set(epistemic_graph.dependency_keys_for_page(path, title))
    if identity:
        key = ref_key(memory_refs.memory_ref(identity))
        if key is not None:
            names.add(key)
    for prior in priors:
        names |= epistemic_graph.dependency_lookup_keys(prior)
    return names


@dataclass(frozen=True, slots=True)
class ClaimRules:
    """What decides a claim: the registry's inheriting relations and the frontmatter fields bound to them."""

    registry: relation_registry.RelationRegistry

    def inherits(self, relation: str | None) -> bool:
        if not relation:
            return False
        try:
            return self.registry.has_label(relation, BEHAVIOUR)
        except Exception:  # noqa: BLE001 - a relation the registry cannot resolve carries no behaviour
            return False

    def symmetric(self, relation: str | None) -> bool:
        definition = self.registry.definition(self.registry.resolve(relation or "").canonical or "")
        return definition is not None and definition.direction == "symmetric"

    def digest(self) -> str:
        """The claim-rules digest (design D7): the inheriting relations with their direction, and the bound fields."""
        definitions = (*self.registry.core.values(), *self.registry.extensions.values())
        relations = sorted(
            (item.key, item.direction) for item in definitions if self.inherits(item.key)
        )
        fields = sorted(
            (name, binding.relation, binding.direction)
            for name, binding in self.registry.frontmatter_fields().items() if self.inherits(binding.relation)
        )
        return hashlib.sha256(json.dumps([relations, fields]).encode()).hexdigest()


def claim_rules(root: Path) -> ClaimRules:
    return ClaimRules(relation_registry.load_registry(root))


def frontmatter_claims(rules: ClaimRules, frontmatter: Mapping[str, Any]) -> Claims:
    """The claims that a page's frontmatter states through inheriting bound fields."""
    from .. import epistemic_graph

    claims: Claims = {}
    for name, binding in rules.registry.frontmatter_fields().items():
        if name not in frontmatter or not rules.inherits(binding.relation):
            continue
        reverse = binding.direction == "reverse"
        both = rules.symmetric(binding.relation)
        for target in epistemic_graph.frontmatter_links(frontmatter.get(name)):
            _claim(claims, target, reverse=reverse, both=both)
    return claims


def stored_relation_claims(conn: sqlite3.Connection, rules: ClaimRules, path: str) -> Claims:
    """The claims of the page's authored body relations, read from the graph rows that its derivation wrote,
    and of the typed relationships that the store holds for its units."""
    from .. import epistemic_graph
    from ..governance import trusted_views

    claims: Claims = {}
    own_key = epistemic_graph.page_file_key(path)
    # The request overlay reads these on a guarded snapshot, which only its trusted views may read.
    edges = trusted_views.source(conn, "graph_edges")
    # The metadata, not the `raw_target` column: a store before the owner pass lacks the column, which copies it.
    for src_key, dst_key, relation, raw_relation, raw_target, dst_page_key in conn.execute(
        "SELECT src_key, dst_key, relation_type, raw_relation, json_extract(metadata, '$.raw_target'), dst_page_key "
        f"FROM {edges} WHERE source_path = ? AND origin != 'frontmatter'",
        (path,),
    ):
        named = relation or raw_relation
        if not rules.inherits(named):
            continue
        if not raw_target and dst_page_key == own_key:
            # An edge into the page with no authored target is its own structure, such as a semantic block
            # derived from it: no claim on another item.
            continue
        reverse = dst_key == own_key and src_key != own_key
        _claim(claims, raw_target or dst_page_key, reverse=reverse, both=rules.symmetric(named))
    has_units = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_relationships'"
    ).fetchone()
    if has_units:
        units = trusted_views.source(conn, "store_unit_ids")
        for relation, target in conn.execute(
            f"SELECT r.relation_type, COALESCE(dst.parent_path, r.target_page_path) FROM {units} src "
            f"JOIN {trusted_views.source(conn, 'store_relationships')} r "
            "ON r.source_unit_id = src.id AND r.retired_revision IS NULL "
            f"LEFT JOIN {units} dst ON dst.id = r.target_unit_id WHERE src.parent_path = ?",
            (path,),
        ):
            if target and rules.inherits(relation):
                _claim(claims, target, both=rules.symmetric(relation))
    return claims


def parent_claims(path: str, frontmatter: Mapping[str, Any]) -> Claims:
    """A part's or a frame's claim on its scope parent (`membership.inheritance_edge`)."""
    from ..governance import membership

    part_of = "part_of" in frontmatter
    media = frontmatter.get("parent_media")
    if not part_of and not media:
        return {}
    edge = membership.inheritance_edge(path, part_of=part_of, parent_media=str(media) if media else None)
    claims: Claims = {}
    if edge is not None:
        _claim(claims, edge.parent)
    return claims


def own_classes(frontmatter: Mapping[str, Any] | None, held: frozenset[str]) -> tuple[str, ...]:
    """An item's own classes in registry token form; the unknown marker when they cannot be read.

    None stands for frontmatter that does not parse. A `sensitivity` value that is no list of strings, or that
    names a key the registry does not hold, makes the classes unreadable as well: they are never read as none.
    """
    from ..vocabulary import registry

    if frontmatter is None:
        return (sensitivity_classes.UNKNOWN,)
    if sensitivity_classes.FIELD not in frontmatter:
        return ()
    value = frontmatter[sensitivity_classes.FIELD]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return (sensitivity_classes.UNKNOWN,)
    keys = {registry.token(item) for item in value}
    return tuple(sorted({key if key and key in held else sensitivity_classes.UNKNOWN for key in keys}))


# ---------------------------------------------------------------------------------------------- the item engine


@dataclass(slots=True)
class _Batch:
    """What one transaction changed: the items whose classes moved, and whether a stamp must move."""

    tx: sqlite3.Connection
    #: Items whose effective classes changed in this transaction.
    changed: set[int] = field(default_factory=set)
    #: Items that this transaction derived from their own content; a class change of another item moves a stamp.
    derived: set[int] = field(default_factory=set)


def _item(tx: sqlite3.Connection, key: str) -> int:
    row = tx.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return row[0]
    return tx.execute("INSERT INTO sensitivity_items(key) VALUES (?) RETURNING item_id", (key,)).fetchone()[0]


def _classes(tx: sqlite3.Connection, item: int) -> set[str]:
    return {row[0] for row in tx.execute("SELECT DISTINCT class FROM sensitivity_support WHERE item_id = ?", (item,))}


def _grow(batch: _Batch, item: int, classes: Iterable[str]) -> None:
    """Give each of `classes`, which `item` now holds, to every transitive citer that lacks it (one statement each).

    The walk stops at an item that holds the class already: by the invariant its citers hold it too.
    """
    tx = batch.tx
    for cls in classes:
        gained = tx.execute(
            "WITH RECURSIVE up(id) AS (SELECT ?1 UNION SELECT e.citer FROM sensitivity_edges e "
            "JOIN up ON e.target = up.id WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support s "
            "WHERE s.item_id = e.citer AND s.class = ?2)) "
            "INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) "
            f"SELECT id, ?2, '{CITED}' FROM up WHERE id != ?1 RETURNING item_id",
            (item, cls),
        )
        batch.changed.update(citer for (citer,) in gained)


def _cite(batch: _Batch, citer: int, target: int, stater: int, key: str) -> None:
    """Add the edge `citer` -> `target` and give the citer, and its citers, the target's classes."""
    tx = batch.tx
    if citer == target:
        return
    tx.execute(
        "INSERT OR IGNORE INTO sensitivity_edges(citer, target, stater, lookup_key) VALUES (?, ?, ?, ?)",
        (citer, target, stater, key),
    )
    missing = _classes(tx, target) - _classes(tx, citer)
    if missing:
        tx.executemany(
            f"INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) VALUES (?, ?, '{CITED}')",
            [(citer, cls) for cls in missing],
        )
        batch.changed.add(citer)
        _grow(batch, citer, missing)


def _retired_classes(tx: sqlite3.Connection, keys: Iterable[str]) -> set[str]:
    return {
        row[0] for row in tx.execute(
            f"SELECT DISTINCT class FROM {RETIRED} WHERE lookup_key IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(keys)),),
        )
    }


def _recheck_later(tx: sqlite3.Connection, pairs: Iterable[tuple[int, str]]) -> None:
    tx.executemany(
        f"INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) VALUES ('{RECHECK}', ?, ?)", pairs,
    )


def _drop_edges(batch: _Batch, where: str, parameters: tuple) -> None:
    """Delete the matching edges and queue a recheck of each citer for the classes its target held."""
    tx = batch.tx
    tx.execute(
        "INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) "
        f"SELECT '{RECHECK}', e.citer, s.class FROM (SELECT citer, target FROM sensitivity_edges WHERE {where}) e "
        "JOIN sensitivity_support s ON s.item_id = e.target",
        parameters,
    )
    tx.execute(f"DELETE FROM sensitivity_edges WHERE {where}", parameters)


def _set_own(batch: _Batch, item: int, own: Iterable[str]) -> None:
    tx = batch.tx
    wanted = set(own)
    held = {row[0] for row in tx.execute(
        f"SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = '{OWN}'", (item,),
    )}
    before = _classes(tx, item)
    lost = held - wanted
    if lost:
        # A live citation can still support the class after the last own label is removed.
        tx.executemany(
            f"INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) VALUES (?, ?, '{CITED}')",
            [(item, cls) for cls in lost],
        )
        tx.executemany(
            f"DELETE FROM sensitivity_support WHERE item_id = ? AND class = ? AND basis = '{OWN}'",
            [(item, cls) for cls in lost],
        )
        _recheck_later(tx, [(item, cls) for cls in lost])
    added = wanted - held
    if added:
        tx.executemany(
            f"INSERT INTO sensitivity_support(item_id, class, basis) VALUES (?, ?, '{OWN}')",
            [(item, cls) for cls in added],
        )
        new = added - before
        if new:
            batch.changed.add(item)
            _grow(batch, item, new)


def _set_names(batch: _Batch, item: int, names: set[str]) -> None:
    """Record the item's current names, and keep each name it held before as a prior name.

    A name is never lost while the item lives, so a rename or a move only adds names: a claim written
    with the old name keeps naming the item, and a move writes rows for the new names alone.
    """
    tx = batch.tx
    held = {row[0]: row[1] for row in tx.execute(
        "SELECT lookup_key, prior FROM sensitivity_names WHERE item_id = ?", (item,),
    )}
    tx.executemany(
        "UPDATE sensitivity_names SET prior = 1 WHERE item_id = ? AND lookup_key = ?",
        [(item, key) for key, prior in held.items() if key not in names and not prior],
    )
    tx.executemany(
        "UPDATE sensitivity_names SET prior = 0 WHERE item_id = ? AND lookup_key = ?",
        [(item, key) for key, prior in held.items() if key in names and prior],
    )
    new = sorted(names - held.keys())
    if not new:
        return
    tx.executemany("INSERT INTO sensitivity_names(lookup_key, item_id) VALUES (?, ?)", [(key, item) for key in new])
    # Claims that other items stated before this item took the name now resolve to it as well.
    for stater, key, reverse in tx.execute(
        "SELECT stater, lookup_key, reverse FROM sensitivity_claims WHERE lookup_key IN "
        "(SELECT value FROM json_each(?))",
        (json.dumps(new),),
    ).fetchall():
        if reverse:
            _cite(batch, item, stater, stater, key)
        else:
            _cite(batch, stater, item, stater, key)


def _set_claims(batch: _Batch, item: int, claims: Claims) -> None:
    tx = batch.tx
    held = {(row[0], row[1]) for row in tx.execute(
        "SELECT lookup_key, reverse FROM sensitivity_claims WHERE stater = ?", (item,),
    )}
    for key, reverse in held - claims.keys():
        tx.execute("DELETE FROM sensitivity_claims WHERE stater = ? AND lookup_key = ? AND reverse = ?",
                   (item, key, reverse))
        if reverse:
            _drop_edges(batch, "stater = ?1 AND lookup_key = ?2 AND target = ?1", (item, key))
        else:
            _drop_edges(batch, "stater = ?1 AND lookup_key = ?2 AND citer = ?1", (item, key))
    lost_retired = {key for key, reverse in held - claims.keys() if not reverse}
    if lost_retired:
        _recheck_later(tx, [(item, cls) for cls in _retired_classes(tx, lost_retired)])
    added = claims.keys() - held
    if not added:
        return
    tx.executemany(
        "INSERT INTO sensitivity_claims(stater, lookup_key, reverse, target) VALUES (?, ?, ?, ?)",
        [(item, key, reverse, claims[key, reverse]) for key, reverse in added],
    )
    for key, reverse in sorted(added):
        for (other,) in tx.execute(
            "SELECT item_id FROM sensitivity_names WHERE lookup_key = ?", (key,),
        ).fetchall():
            if reverse:
                _cite(batch, other, item, item, key)
            else:
                _cite(batch, item, other, item, key)
    retired = _retired_classes(tx, [key for key, reverse in added if not reverse]) - _classes(tx, item)
    if retired:
        tx.executemany(
            f"INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) VALUES (?, ?, '{CITED}')",
            [(item, cls) for cls in retired],
        )
        batch.changed.add(item)
        _grow(batch, item, retired)


def _remove(batch: _Batch, key: str) -> None:
    """Forget the item at `key`: its names keep its classes as retired names, and its citers are rechecked."""
    tx = batch.tx
    row = tx.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (key,)).fetchone()
    if row is None:
        return
    item = row[0]
    # The unknown marker is no class an item held: a later namesake's citers must not be withheld for it.
    classes = _classes(tx, item) - {sensitivity_classes.UNKNOWN}
    if classes:
        tx.execute(
            f"INSERT OR IGNORE INTO {RETIRED}(lookup_key, class) SELECT n.lookup_key, c.value "
            "FROM sensitivity_names n, json_each(?2) c WHERE n.item_id = ?1",
            (item, json.dumps(sorted(classes))),
        )
    _drop_edges(batch, "target = ?1 OR citer = ?1 OR stater = ?1", (item,))
    for table, column in (("sensitivity_claims", "stater"), ("sensitivity_names", "item_id"),
                          ("sensitivity_support", "item_id"), ("sensitivity_work", "item_id")):
        tx.execute(f"DELETE FROM {table} WHERE {column} = ?", (item,))  # noqa: S608 - closed table names
    tx.execute("DELETE FROM sensitivity_items WHERE item_id = ?", (item,))
    batch.changed.discard(item)
    batch.derived.discard(item)


def _rekey(tx: sqlite3.Connection, old: str, new: str) -> bool:
    """Give the item at `old` the key `new`, so a move keeps its rows; False when no item can take it."""
    if tx.execute("SELECT 1 FROM sensitivity_items WHERE key = ?", (new,)).fetchone() is not None:
        return False
    return tx.execute("UPDATE sensitivity_items SET key = ? WHERE key = ?", (new, old)).rowcount == 1


def _finish(batch: _Batch, *, row_collections: Iterable[str] = ()) -> None:
    """Raise the generation of each changed item, queue its scope-set row, and move a stamp where no byte moved."""
    tx = batch.tx
    if batch.changed:
        changed = json.dumps(sorted(batch.changed))
        tx.execute(
            "UPDATE sensitivity_items SET generation = generation + 1 "
            "WHERE item_id IN (SELECT value FROM json_each(?))",
            (changed,),
        )
        if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scope_set_queue'").fetchone():
            # A page whose classes moved needs a new scope-set row before a kept set can answer it.
            tx.execute(
                "INSERT OR IGNORE INTO scope_set_queue(path) SELECT i.key FROM sensitivity_items i "
                "JOIN store_pages p ON p.path = i.key WHERE i.item_id IN (SELECT value FROM json_each(?))",
                (changed,),
            )
    others = batch.changed - batch.derived
    keys = [key for (key,) in tx.execute(
        "SELECT key FROM sensitivity_items WHERE item_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(others)),),
    )] if others else []
    # History readers can keep a withheld version while its lineage is owed, even when no class will change.
    stamps = {ROWS_STAMP + cid for cid in row_collections}
    row_keys = [key.removeprefix(ROW_KEY).removeprefix(HISTORY_KEY) for key in keys
                if key.startswith((ROW_KEY, HISTORY_KEY))]
    if len(row_keys) < len(keys):
        stamps.add(PAGES_STAMP)
    if row_keys:
        stamps.update(ROWS_STAMP + cid for (cid,) in tx.execute(
            "SELECT DISTINCT r.collection_id FROM json_each(?) j CROSS JOIN item_rows r ON r.row_id = j.value",
            (json.dumps(row_keys),),
        ))
    for stamp in sorted(stamps):
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
            (stamp,),
        )


# ---------------------------------------------------------------------------------------------- pages


def _page_frontmatter(path: str, body: bytes) -> Mapping[str, Any] | None:
    """The page's frontmatter, `{}` for a file that holds none, None when it does not parse."""
    from .. import vault

    if not path.lower().endswith(".md"):
        return {}
    try:
        # Strict: the lenient parse reads YAML that does not parse as no frontmatter, so as no class.
        frontmatter, _, _ = vault.parse_frontmatter(body.decode("utf-8"), strict=True)
    except (UnicodeDecodeError, vault.FrontmatterError):
        return None
    return frontmatter if isinstance(frontmatter, Mapping) else None


def derive_pages(
    tx: sqlite3.Connection, root: Path, paths: Iterable[str], source: Callable[[str], bytes | None], *,
    rules: ClaimRules | None = None, held: frozenset[str] | None = None,
) -> None:
    """The page step: derive the lineage of each page at `paths` from `source`, after the graph rows.

    A page that `source` no longer holds is removed. A new page that the audit trail says was moved from a
    removed page in the same batch takes over that page's item, so a move keeps its rows. The step clears
    each page's debt row, which the `page_admission` triggers wrote in this transaction.
    """
    from .. import epistemic_graph  # noqa: F401 - loaded once for the claim readers below

    if not owner_tables_present(tx):
        return
    rules = rules if rules is not None else claim_rules(root)
    held = held if held is not None else frozenset(sensitivity_classes.held_keys(root))
    batch = _Batch(tx)
    wanted = list(dict.fromkeys(paths))
    bodies = {path: source(path) for path in wanted}
    gone = [path for path, body in bodies.items() if body is None]
    for path, body in bodies.items():
        if body is None:
            continue
        if tx.execute("SELECT 1 FROM sensitivity_items WHERE key = ?", (path,)).fetchone() is None:
            moved = _moved_from(tx, path, gone)
            if moved is not None and _rekey(tx, moved, path):
                gone.remove(moved)
    for path in gone:
        _remove(batch, path)
    for path, body in bodies.items():
        if body is None:
            continue
        _derive_page(batch, rules, held, path, body)
    tx.execute(
        f"DELETE FROM {OWED} WHERE key IN (SELECT value FROM json_each(?))", (json.dumps(wanted),),
    )
    _finish(batch)


def _moved_from(tx: sqlite3.Connection, path: str, gone: list[str]) -> str | None:
    if not gone:
        return None
    row = tx.execute(
        "SELECT from_path FROM store_audit WHERE path = ? AND operation = 'move' ORDER BY seq DESC LIMIT 1", (path,),
    ).fetchone()
    return row[0] if row is not None and row[0] in gone else None


def _derive_page(batch: _Batch, rules: ClaimRules, held: frozenset[str], path: str, body: bytes) -> None:
    tx = batch.tx
    item = _item(tx, path)
    batch.derived.add(item)
    frontmatter = _page_frontmatter(path, body)
    title_row = tx.execute("SELECT title FROM pages WHERE path = ?", (path,)).fetchone()
    identity = tx.execute("SELECT exomem_id FROM identities WHERE path = ?", (path,)).fetchone()
    priors = [row[0] for row in tx.execute("SELECT prior_path FROM prior_paths WHERE path = ?", (path,))]
    _set_names(batch, item, {PATH_KEY + path} | page_names(
        path, title_row[0] if title_row else None, identity[0] if identity else None, priors,
    ))
    claims = stored_relation_claims(tx, rules, path)
    if frontmatter is not None:
        claims = {**frontmatter_claims(rules, frontmatter), **parent_claims(path, frontmatter), **claims}
    _set_claims(batch, item, claims)
    _set_own(batch, item, own_classes(frontmatter, held))
    tx.execute(
        "UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (hashlib.sha256(body).hexdigest(), item),
    )


def stored_page_source(tx: sqlite3.Connection) -> Callable[[str], bytes | None]:
    """The stored bytes of a page, for a tick, the owner pass and a fresh derivation."""
    def source(path: str) -> bytes | None:
        row = tx.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return None if row is None else bytes(row[0])
    return source


def _binary_debt(conn: sqlite3.Connection, limit: int) -> list[str]:
    return [key.removeprefix(BINARY_KEY) for (key,) in conn.execute(
        f"SELECT key FROM {OWED} WHERE key >= '{BINARY_KEY}' AND key < '{BINARY_KEY[:-1]}0' ORDER BY key LIMIT ?",
        (limit,),
    )]


def _derive_binaries(tx: sqlite3.Connection, paths: Iterable[str]) -> None:
    """Derive binary owners from companion paths and the graph's body-link index."""
    from .. import originals

    batch = _Batch(tx)
    for path in paths:
        key = BINARY_KEY + path
        record = tx.execute("SELECT sha256 FROM store_binaries WHERE path = ?", (path,)).fetchone()
        if record is None:
            _remove(batch, key)
        else:
            item = _item(tx, key)
            names = page_names(path, None, None, ())
            owners = set(originals.companion_paths(path))
            owners.update(source for (source,) in tx.execute(
                "SELECT DISTINCT source_path FROM graph_dependencies WHERE body_link = 1 "
                "AND lookup_key IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted(names)),),
            ))
            _set_names(batch, item, names)
            # The index includes plain body links alongside embeds. Conservatively inherit from both.
            _set_claims(batch, item, {(PATH_KEY + owner, 0): owner for owner in owners})
            tx.execute("UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (record[0], item))
        tx.execute(f"DELETE FROM {OWED} WHERE key = ?", (key,))
    _finish(batch)


def owe_every_binary(tx: sqlite3.Connection) -> None:
    """A store that acquired lineage must derive the binaries it already holds."""
    tx.execute(f"INSERT OR IGNORE INTO {OWED}(key) SELECT '{BINARY_KEY}' || path FROM store_binaries")


# ---------------------------------------------------------------------------------------------- Records rows


def row_key(row_id: object) -> str:
    return f"{ROW_KEY}{row_id}"


def history_key(row_id: object) -> str:
    return f"{HISTORY_KEY}{row_id}"


def _row_own(governance_json: str | None, held: frozenset[str]) -> tuple[str, ...]:
    """A row's own classes: its stored metadata classes, which hold the collection floor; unknown when unreadable."""
    try:
        data = json.loads(governance_json or "")
    except (TypeError, ValueError):
        return (sensitivity_classes.UNKNOWN,)
    if not isinstance(data, dict):
        return (sensitivity_classes.UNKNOWN,)
    return own_classes({sensitivity_classes.FIELD: data[sensitivity_classes.FIELD]}
                       if sensitivity_classes.FIELD in data else {}, held)


def _shared_row_view(manifest: str, source: str, layout: str, view_mode: str) -> str | None:
    # A summary or log can show all rows. Its path alone names the collection.
    return manifest if view_mode == "summary" else source if layout == "markdown-log" else None


class _Collections:
    """Each collection's link fields that carry an inheriting relation, and the page that shows every row, read once."""

    def __init__(self, tx: sqlite3.Connection, rules: ClaimRules) -> None:
        self.tx, self.rules = tx, rules
        self._held: dict[str, tuple[tuple[LinkDeclaration, ...], str | None]] = {}
        self._editions: dict[tuple[str, int], tuple[LinkDeclaration, ...] | None] = {}

    def of(self, cid: str) -> tuple[tuple[LinkDeclaration, ...], str | None]:
        """The inheriting link fields of collection `cid`, and the page that shows all its rows, if one does."""
        found = self._held.get(cid)
        if found is None:
            found = self._held[cid] = self._read(cid)
        return found

    def _read(self, cid: str) -> tuple[tuple[LinkDeclaration, ...], str | None]:
        row = self.tx.execute(
            "SELECT manifest_version, manifest_path, source_path, layout, view_mode "
            "FROM collections WHERE collection_id = ?", (cid,),
        ).fetchone()
        if row is None:
            return (), None
        edition, manifest_path, source_path, layout, view_mode = row
        # The page that shows every row is the one `collection_store.governance._row_policy_path` places them at.
        shared = _shared_row_view(manifest_path, source_path, layout, view_mode)
        return self.at(cid, edition) or (), shared

    def at(self, cid: str, edition: int) -> tuple[LinkDeclaration, ...] | None:
        """The old declarations remain authoritative for row versions written under this manifest."""
        key = (cid, edition)
        if key not in self._editions:
            row = self.tx.execute(
                "SELECT manifest_text, schema_json FROM collection_manifests WHERE collection_id = ? "
                "AND manifest_version = ?", key,
            ).fetchone()
            self._editions[key] = None if row is None else self._fields(*row)
        return self._editions[key]

    def _fields(self, text: str, schema_json: str) -> tuple[LinkDeclaration, ...]:
        from .. import structured_collections as collections
        from .. import vault

        data, _, _ = vault.parse_frontmatter(text, strict=True)
        if "schema_version" not in data:
            return ()
        schema = collections._parse_schema(data["schema_version"], json.loads(schema_json))
        return tuple(link for link in collections.declared_links(schema) if self.rules.inherits(link.relation))

    def digest(self, cid: str) -> str:
        fields, shared = self.of(cid)
        return hashlib.sha256(json.dumps(([(link.path, link.relation) for link in fields], shared)).encode()).hexdigest()


def _version_payload(
    conn: sqlite3.Connection, row_id: int, version: int, encoding: str, values_json: str | None, body: str | None,
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Read the actual logical payload. Typed versions have no JSON copy."""
    from ..collection_store import typed_storage

    if encoding != typed_storage.JSON_V1:
        try:
            return typed_storage.version_values(conn, row_id, version)
        except typed_storage.TypedStorageError:
            return None, None
    try:
        values = json.loads(values_json or "")
    except (TypeError, ValueError):
        return None, body
    return (values if isinstance(values, dict) else None), body


def _source_facts(recorded: int | None, body: str | None) -> tuple[bool, tuple[str, ...]]:
    if recorded is not None:
        return recorded == 1, ()
    from .. import record_source_custody

    # Older events can use the same local proof as the writer, without resolving today's Source paths.
    facts = record_source_custody.facts(body)
    return facts.complete, facts.references


def _version_claims(
    tx: sqlite3.Connection, fields: tuple[LinkDeclaration, ...], row_id: int, version: int, values: Mapping[str, Any],
    *, rules: ClaimRules | None = None, legacy_refs: Iterable[str] = (),
) -> Claims:
    """The claims of one row version: its source bindings and the values of its inheriting link fields."""
    claims: Claims = {}
    for link in fields:
        for target in link.values(values):
            # A history companion holds old claims without turning their old targets into today's citers.
            _claim(claims, target, both=rules is not None and rules.symmetric(link.relation))
    # Both tables hold a version's sources: the bindings since schema 18, the plain refs before it.
    for (ref,) in tx.execute(
        "SELECT canonical_ref FROM version_source_bindings WHERE row_id = ?1 AND row_version = ?2 "
        "UNION SELECT source_ref FROM item_sources WHERE row_id = ?1 AND row_version = ?2",
        (row_id, version),
    ):
        _claim(claims, ref)
    for ref in legacy_refs:
        _claim(claims, ref)
    return claims


def _row_names(cid: str, item_key: str, view_path: str | None, title: str | None, shared: str | None) -> set[str]:
    """A row answers to its canonical refs and to the names of its own view page."""
    names = set()
    # Both native row profiles spell a row by collection and key; a collection is of one profile, so one name is dead.
    for profile in ("record", "plan"):
        names.add(f"{REF_KEY}{profile}:{cid}/{item_key}")
    if view_path and view_path != shared:
        names |= page_names(view_path, title, None, ())
    return names


# The writer checks release before it records the transaction event. Its first row version is born under
# the current manifest. Older rows prove their origin through the committed event.
_ROW_ORIGIN = (
    "COALESCE(birth.manifest_version_after, CASE WHEN r.row_version = 1 AND r.created_txn = r.updated_txn "
    f"AND r.created_txn = ({schema.NEXT_TXN_ID_SQL}) THEN c.manifest_version END)"
)
_ROW_ORIGIN_JOIN = "LEFT JOIN txns birth ON birth.txn_id = r.created_txn AND birth.collection_id = r.collection_id "


def derive_rows(tx: sqlite3.Connection, root: Path, row_ids: Iterable[int], *,
                rules: ClaimRules | None = None, held: frozenset[str] | None = None,
                known: _Collections | None = None) -> None:
    """The row tick: derive the lineage of each Records row from its stored version, and clear its debt row.

    Claims and own classes that an earlier version held and the current one lacks go to the row's history
    companion, which keeps them: a read that shows an earlier version decides on both items.
    """
    if not owner_tables_present(tx):
        return
    rules = rules if rules is not None else claim_rules(root)
    held = held if held is not None else frozenset(sensitivity_classes.held_keys(root))
    known = known if known is not None else _Collections(tx, rules)
    batch = _Batch(tx)
    proven_collections: set[str] = set()
    row_ids = tuple(dict.fromkeys(row_ids))
    for row_id in row_ids:
        found = tx.execute(
            "SELECT r.collection_id, r.item_key, r.row_version, r.values_json, r.body, r.encoding, "
            "r.view_path, r.governance_json, e.dependency_current_complete, "
            f"{_ROW_ORIGIN}, c.manifest_version FROM item_rows r "
            f"JOIN collections c ON c.collection_id = r.collection_id {_ROW_ORIGIN_JOIN}"
            " LEFT JOIN version_identity v ON v.row_id = r.row_id AND v.row_version = r.row_version "
            "LEFT JOIN audit_effects e ON e.txn_id = v.txn_id AND e.row_id = r.row_id AND e.version_after = r.row_version "
            "WHERE r.row_id = ?", (row_id,),
        ).fetchone()
        if found is None:
            _remove(batch, row_key(row_id))
            _remove(batch, history_key(row_id))
        else:
            _derive_row(batch, known, held, row_id, *found)
            proven_collections.add(found[0])
    keys = [row_key(row_id) for row_id in row_ids]
    tx.execute(f"DELETE FROM {OWED} WHERE key IN (SELECT value FROM json_each(?))", (json.dumps(keys),))
    _finish(batch, row_collections=proven_collections)


def _derive_row(batch: _Batch, known: _Collections, held: frozenset[str], row_id: int, cid: str, item_key: str,
                version: int, values_json: str | None, body: str | None, encoding: str,
                view_path: str | None, governance_json: str | None, sources_complete: int | None,
                created_manifest: int | None, manifest: int) -> None:
    tx = batch.tx
    fields, shared = known.of(cid)
    item = _item(tx, row_key(row_id))
    batch.derived.add(item)
    stamp = tx.execute("SELECT content FROM sensitivity_items WHERE item_id = ?", (item,)).fetchone()[0]
    previous, _, previous_manifest = (stamp or "").partition(":")
    # What the stored lineage held before this version, and what each version between held, may leave the row.
    earlier_own = {row[0] for row in tx.execute(
        f"SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = '{OWN}'", (item,))}
    earlier_claims: Claims = {(row[0], row[1]): row[2] for row in tx.execute(
        "SELECT lookup_key, reverse, target FROM sensitivity_claims WHERE stater = ? AND reverse = 0", (item,))}
    first = int(previous or 0) + 1
    for past, encoding_then, raw_then, body_then, complete_then, edition in tx.execute(
        "SELECT v.row_version, v.encoding, j.values_json, j.body, e.dependency_current_complete, "
        "t.manifest_version_after FROM version_identity v "
        "LEFT JOIN item_versions j ON j.row_id = v.row_id AND j.row_version = v.row_version "
        "LEFT JOIN audit_effects e ON e.txn_id = v.txn_id AND e.row_id = v.row_id AND e.version_after = v.row_version "
        "LEFT JOIN txns t ON t.txn_id = v.txn_id AND t.collection_id = ? "
        "WHERE v.row_id = ? AND v.row_version >= ? AND v.row_version < ? ORDER BY v.row_version",
        (cid, row_id, first, version),
    ).fetchall():
        values_then, body_then = _version_payload(tx, row_id, past, encoding_then, raw_then, body_then)
        earlier_own.update(own_classes(values_then, held))
        earlier_fields = known.at(cid, edition) if edition is not None else None
        complete, refs = _source_facts(complete_then, body_then)
        if earlier_fields is None or not complete:
            earlier_own.add(sensitivity_classes.UNKNOWN)
        earlier_claims.update(_version_claims(tx, earlier_fields or (), row_id, past, values_then or {}, legacy_refs=refs))
    # A revision can change a floor without changing the row version. Replay the floors since its last proof.
    historical_floors = set()
    if created_manifest is None:
        historical_floors.add(sensitivity_classes.UNKNOWN)
    else:
        start = max(created_manifest, int(previous_manifest or 0) + 1)
        for (metadata,) in tx.execute(
            "SELECT governance_json FROM collection_manifests WHERE collection_id = ? "
            "AND manifest_version >= ? AND manifest_version < ?", (cid, start, manifest),
        ):
            historical_floors.update(_row_own(metadata, held))
    values, body = _version_payload(tx, row_id, version, encoding, values_json, body) if fields else ({}, body)
    own = set(_row_own(governance_json, held))
    complete, refs = _source_facts(sources_complete, body)
    if values is None or not complete:
        own.add(sensitivity_classes.UNKNOWN)
    claims = _version_claims(tx, fields, row_id, version, values or {}, rules=known.rules, legacy_refs=refs)
    title = tx.execute("SELECT title FROM pages WHERE path = ?", (view_path,)).fetchone() if view_path != shared else None
    names = _row_names(cid, item_key, view_path, title[0] if title else None, shared)
    if shared:
        # The page that shows every row discloses each row, so it holds each row's classes.
        claims.update({(key, 1): shared for key in page_names(shared, None, None, ())})
    _set_names(batch, item, names)
    _set_claims(batch, item, claims)
    _set_own(batch, item, own)
    tx.execute("UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (f"{version}:{manifest}", item))
    lost_own = (earlier_own | historical_floors) - set(own)
    lost_claims = {claim: target for claim, target in earlier_claims.items() if claim not in claims}
    if lost_own or lost_claims:
        companion = _item(tx, history_key(row_id))
        batch.derived.add(companion)
        kept_own = {row[0] for row in tx.execute(
            f"SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = '{OWN}'", (companion,))}
        kept_claims: Claims = {(row[0], row[1]): row[2] for row in tx.execute(
            "SELECT lookup_key, reverse, target FROM sensitivity_claims WHERE stater = ?", (companion,))}
        # A companion only gains: an earlier version stays restricted by every class it held.
        _set_claims(batch, companion, {**lost_claims, **kept_claims})
        _set_own(batch, companion, kept_own | lost_own)
        tx.execute("UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (str(version), companion))


def row_debt(conn: sqlite3.Connection, limit: int) -> list[int]:
    """The rows whose writes left a debt row, oldest key first, at most `limit`."""
    return [
        int(row[0].removeprefix(ROW_KEY)) for row in conn.execute(
            f"SELECT key FROM {OWED} WHERE key >= '{ROW_KEY}' AND key < '{ROW_KEY[:-1]}0' ORDER BY key LIMIT ?",
            (limit,),
        )
    ]


def prove_owed_rows(tx: sqlite3.Connection, root: Path, collection_id: str, limit: int) -> None:
    """Settle a restricted write's row proofs in its transaction before checking the result."""
    if not owner_tables_present(tx):
        return
    owed = row_debt(tx, limit + 1)
    if not owed or len(owed) > limit:
        return  # The store thread handles a backlog outside the write's budget.
    rows = [row[0] for row in tx.execute(
        "SELECT r.row_id FROM json_each(?) o CROSS JOIN item_rows r ON r.row_id = o.value "
        "JOIN collections c ON c.collection_id = r.collection_id "
        f"{_ROW_ORIGIN_JOIN}"
        f"LEFT JOIN sensitivity_items prior ON prior.key = '{ROW_KEY}' || r.row_id "
        "WHERE r.collection_id = ? AND r.row_version - COALESCE(CAST(prior.content AS INTEGER), 0) <= 1 "
        "AND c.manifest_version - COALESCE(CAST(substr(prior.content, NULLIF(instr(prior.content, ':'), 0) + 1) "
        f"AS INTEGER), {_ROW_ORIGIN}) <= 1",
        (json.dumps(owed), collection_id),
    )]
    if not rows:
        return
    with _owner_lineage_inputs(root):
        rules = claim_rules(root)
        if unsettled(tx, rules.digest()) is not None:
            return
        held = frozenset(sensitivity_classes.held_keys(root))
    derive_rows(tx, root, rows, rules=rules, held=held)


_LINKS_STAMP = "sensitivity_links:"
_LINKS_PENDING = (
    "SELECT c.collection_id, c.manifest_version, m.value FROM collections c "
    "LEFT JOIN store_meta m ON m.key = ? || c.collection_id "
    "WHERE (m.value IS NULL OR substr(m.value, 1, instr(m.value, ':') - 1) != CAST(c.manifest_version AS TEXT))"
)


def owe_changed_collections(
    tx: sqlite3.Connection, known: _Collections, collection_id: str | None = None,
) -> None:
    """Owe every row of a collection whose inheriting link fields or showing page changed since its rows derived."""
    if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collections'").fetchone() is None:
        return
    sql, args = _LINKS_PENDING, (_LINKS_STAMP,)
    if collection_id is not None:
        sql, args = sql + " AND c.collection_id = ?", (*args, collection_id)
    for cid, version, stamp in tx.execute(sql, args).fetchall():
        # The durable version finds changed headers. Only a different claim digest owes their rows.
        links = known.digest(cid)
        if stamp is None or stamp.partition(":")[2] != links:
            _owe_rows(tx, cid)
        tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (_LINKS_STAMP + cid, f"{version}:{links}"))


def owe_changed_manifest(tx: sqlite3.Connection, root: Path, collection_id: str) -> None:
    """Make a revised declaration current before the canonical mutation publishes it."""
    if owner_tables_present(tx):
        with _owner_lineage_inputs(root):
            owe_changed_collections(tx, _Collections(tx, claim_rules(root)), collection_id)


def _owe_rows(tx: sqlite3.Connection, collection_id: str | None = None) -> None:
    where, args = ("1", ()) if collection_id is None else ("r.collection_id = ?", (collection_id,))
    tx.execute(
        f"INSERT INTO {OWED}(key, cited) SELECT '{ROW_KEY}' || r.row_id, {_row_has_citers('r.row_id')} "
        f"FROM item_rows r WHERE {where} ON CONFLICT(key) DO UPDATE SET cited = excluded.cited "
        "WHERE excluded.cited > cited",
        args,
    )


# ---------------------------------------------------------------------------------------------- the store thread


def recheck(tx: sqlite3.Connection, limit: int) -> int:
    """Run up to `limit` rechecks, each over the cone of the class that reaches its item; how many ran.

    The cone is the item and its transitive citers that hold the class. Inside it, a holder keeps the class
    when it is reachable along edges from an `own` holder, from a retired name it claims, or from a holder
    outside the cone. The rest lose it, so a cycle with no such support loses the class whole.
    """
    if not owner_tables_present(tx):
        return 0
    batch = _Batch(tx)
    done = 0
    for item, cls in tx.execute(
        f"SELECT item_id, class FROM sensitivity_work WHERE kind = '{RECHECK}' LIMIT ?", (limit,),
    ).fetchall():
        tx.execute(f"DELETE FROM sensitivity_work WHERE kind = '{RECHECK}' AND item_id = ? AND class = ?",
                   (item, cls))
        _recheck_one(batch, item, cls)
        done += 1
    _finish(batch)
    return done


def _recheck_one(batch: _Batch, item: int, cls: str) -> None:
    tx = batch.tx
    tx.execute("CREATE TEMP TABLE IF NOT EXISTS sensitivity_cone(id INTEGER PRIMARY KEY, kept INTEGER NOT NULL)")
    tx.execute("DELETE FROM temp.sensitivity_cone")
    tx.execute(
        "INSERT INTO temp.sensitivity_cone(id, kept) "
        "WITH RECURSIVE cone(id) AS (SELECT ?1 UNION SELECT e.citer FROM sensitivity_edges e JOIN cone "
        "ON e.target = cone.id JOIN sensitivity_support s ON s.item_id = e.citer AND s.class = ?2) "
        "SELECT id, 0 FROM cone",
        (item, cls),
    )
    # Seeds: an own holder, a holder that claims a retired name of the class, a citer of a holder outside the cone.
    tx.execute(
        "UPDATE temp.sensitivity_cone SET kept = 1 WHERE "
        f"EXISTS (SELECT 1 FROM sensitivity_support s WHERE s.item_id = id AND s.class = ?1 AND s.basis = '{OWN}') "
        f"OR EXISTS (SELECT 1 FROM sensitivity_claims c JOIN {RETIRED} r ON r.lookup_key = c.lookup_key "
        "WHERE c.stater = id AND c.reverse = 0 AND r.class = ?1) "
        "OR EXISTS (SELECT 1 FROM sensitivity_edges e JOIN sensitivity_support s ON s.item_id = e.target "
        "AND s.class = ?1 WHERE e.citer = id AND e.target NOT IN (SELECT id FROM temp.sensitivity_cone))",
        (cls,),
    )
    tx.execute(
        "UPDATE temp.sensitivity_cone SET kept = 1 WHERE id IN ("
        "WITH RECURSIVE up(id) AS (SELECT id FROM temp.sensitivity_cone WHERE kept = 1 "
        "UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.id "
        "JOIN temp.sensitivity_cone c ON c.id = e.citer) SELECT id FROM up)"
    )
    lost = [row[0] for row in tx.execute(
        f"DELETE FROM sensitivity_support WHERE class = ? AND basis = '{CITED}' "
        "AND item_id IN (SELECT id FROM temp.sensitivity_cone WHERE kept = 0) RETURNING item_id",
        (cls,),
    )]
    batch.changed.update(lost)


def page_debt(conn: sqlite3.Connection) -> list[str]:
    """The pages that a derivation without the page step left behind, oldest key first."""
    return [row[0] for row in conn.execute(f"SELECT key FROM {OWED} WHERE key < '/' OR key >= '0' ORDER BY key")]


def repay_pages(tx: sqlite3.Connection, root: Path, limit: int) -> int:
    """Derive the lineage of up to `limit` pages that carry a debt row, from their stored bytes."""
    if not owner_tables_present(tx):
        return 0
    paths = page_debt(tx)[:limit]
    if paths:
        derive_pages(tx, root, paths, stored_page_source(tx))
    return len(paths)


def rebuild(tx: sqlite3.Connection, root: Path) -> None:
    """Derive the lineage of stored pages and binaries, queue Records rows, and set the readiness mark.

    Migration and a claim-rules change run it. Retired names stay: they are durable store data.
    """
    for table in TABLES:
        tx.execute(f"DELETE FROM {table}")  # noqa: S608 - closed table names
    tx.execute(f"DELETE FROM {OWED} WHERE key < '/' OR key >= '0'")
    rules = claim_rules(root)
    held = frozenset(sensitivity_classes.held_keys(root))
    paths = [row[0] for row in tx.execute("SELECT path FROM store_pages ORDER BY path")]
    source = stored_page_source(tx)
    # Chunks bound the bytes held at once; a claim between chunks resolves when its target takes its names.
    for start in range(0, len(paths), _REBUILD_PAGES):
        derive_pages(tx, root, paths[start:start + _REBUILD_PAGES], source, rules=rules, held=held)
    owe_every_binary(tx)
    while binaries := _binary_debt(tx, _REBUILD_PAGES):
        _derive_binaries(tx, binaries)
    owe_every_row(tx)
    mark_ready(tx, rules.digest())


_REBUILD_PAGES = 256


def owe_every_row(tx: sqlite3.Connection) -> None:
    """Give every Records row a debt row, so the store thread derives its lineage."""
    if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'item_rows'").fetchone():
        _owe_rows(tx)


def generation(conn: sqlite3.Connection, key: str) -> int | None:
    """The item's lineage generation, which a stored scope set records; None for a store without lineage tables."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sensitivity_items'").fetchone() is None:
        return None
    row = conn.execute("SELECT generation FROM sensitivity_items WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def stamp(conn: sqlite3.Connection, key: str) -> str:
    """A cache-key part that moves when classes spread to items whose bytes did not change: `PAGES_STAMP`, or
    `ROWS_STAMP` followed by a collection id. A store without lineage tables answers `-`."""
    if not owner_tables_present(conn):
        return "-"
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
    return "0" if row is None else row[0]


def retired_rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Every retired name and class, for the export that a rollback writes beside the audit trail."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (RETIRED,)).fetchone() is None:
        return []
    return [
        {"lookup_key": key, "class": cls}
        for key, cls in conn.execute(f"SELECT lookup_key, class FROM {RETIRED} ORDER BY lookup_key, class")
    ]


def mark_ready(tx: sqlite3.Connection, digest: str) -> None:
    """Record that every page derived under the claim rules of `digest`; rows derived under others owe a new one."""
    if not owner_tables_present(tx):
        return
    before = tx.execute("SELECT value FROM store_meta WHERE key = ?", (DIGEST,)).fetchone()
    if before is not None and before[0] != digest:
        owe_every_row(tx)
    tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (DIGEST, digest))
    tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, '1')", (READY,))


def due(conn: sqlite3.Connection) -> bool:
    """Whether a tick has lineage debt or a recheck to settle."""
    if not owner_tables_present(conn):
        return False
    return bool(conn.execute(
        f"SELECT EXISTS(SELECT 1 FROM {OWED}) OR EXISTS(SELECT 1 FROM sensitivity_work)"
    ).fetchone()[0])


#: The items one tick derives or rechecks: a tick holds the store thread, so it stays within a derivation slice.
TICK_ITEMS = 64


def pending(conn: sqlite3.Connection, root: Path) -> str:
    """Whether the lineage tick has work: `ready` for debt, a recheck or stale claim rules; `idle` otherwise.

    It reads only, so a tick with nothing to do opens no writer. A store whose owner pass has not created the
    lineage tables, or whose pass still runs, waits for it: the pass derives every page and sets the mark.
    """
    from . import rederive

    if not owner_tables_present(conn):
        return rederive.IDLE
    if due(conn) or _collections_moved(conn):
        return rederive.READY
    return rederive.READY if _rules_moved(conn, root) else rederive.IDLE


def _collections_moved(conn: sqlite3.Connection) -> bool:
    """Whether a collection's manifest changed since its rows' link fields were last read."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collections'").fetchone() is None:
        return False
    return bool(conn.execute(
        f"SELECT EXISTS({_LINKS_PENDING})", (_LINKS_STAMP,),
    ).fetchone()[0])


def _rules_moved(conn: sqlite3.Connection, root: Path) -> bool:
    """Whether a settled store's claim rules differ from the registry's while no registry pass will derive them."""
    from . import rederive

    meta = dict(conn.execute(
        "SELECT key, value FROM store_meta WHERE key IN (?, ?)", (READY, DIGEST),
    ).fetchall())
    if meta.get(READY) != "1":
        return False
    with _owner_lineage_inputs(root):
        changed = meta.get(DIGEST) != claim_rules(root).digest()
    return changed and rederive.read(conn).state == rederive.CURRENT


def settle(root: Path, writer) -> str:
    """Run one bounded lineage batch on the store thread, then use any remaining budget for rechecks.

    A claim-rules change that no registry pass will reach, such as a release that changes the pack's
    inheriting relations, asks the registry pass for one; it derives every page again and sets the mark.
    """
    from . import rederive

    conn = writer.connection
    if pending(conn, root) != rederive.READY:
        return rederive.IDLE
    with writer.handle.transaction() as tx:
        if not due(tx) and not _collections_moved(tx):
            head = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
            if head is not None:
                rederive.record_overlay_change(tx, head[0])
            return rederive.DONE
        rules = claim_rules(root)
        held = frozenset(sensitivity_classes.held_keys(root))
        budget = TICK_ITEMS
        pages = page_debt(tx)[:budget]
        if pages:
            derive_pages(tx, root, pages, stored_page_source(tx), rules=rules, held=held)
            budget -= len(pages)
        if budget > 0 and (binaries := _binary_debt(tx, budget)):
            _derive_binaries(tx, binaries)
            budget -= len(binaries)
        if budget > 0:
            known = _Collections(tx, rules)
            owe_changed_collections(tx, known)
            rows = row_debt(tx, budget)
            if rows:
                derive_rows(tx, root, rows, rules=rules, held=held, known=known)
                budget -= len(rows)
        if budget > 0:
            recheck(tx, budget)
        return rederive.ADVANCED if due(tx) else rederive.DONE


# ---------------------------------------------------------------------------------------------- the reader

#: The connection that a derivation reads lineage through, inside its own transaction (`reading`).
_CONN: ContextVar[sqlite3.Connection | None] = ContextVar("sensitivity_lineage_connection", default=None)
_MEMO_KEY = (__name__, "classes")


@contextmanager
def reading(conn: sqlite3.Connection) -> Iterator[None]:
    """Read lineage through `conn` for the length of the block: a derivation sees its own transaction."""
    token = _CONN.set(conn)
    try:
        yield
    finally:
        _CONN.reset(token)


@dataclass(frozen=True, slots=True)
class _Held:
    """One key's stored lineage at a snapshot: the content it was derived from and its classes, or None."""

    content: str | None
    page_sha256: str | None
    classes: tuple[str, ...] | None


def _read(conn: sqlite3.Connection, keys: list[str]) -> dict[str, _Held]:
    from ..governance import trusted_views

    found = dict.fromkeys(keys, _Held(None, None, None))
    if not owner_tables_present(conn):
        return found
    pages = trusted_views.source(conn, "store_pages_meta")
    for start in range(0, len(keys), _KEYS_PER_QUERY):
        chunk = keys[start:start + _KEYS_PER_QUERY]
        for key, content, sha256, owed, classes in conn.execute(
            "SELECT k.value, i.content, p.sha256, "
            f"EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = k.value), "
            "(SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE s.item_id = i.item_id) "
            "FROM json_each(?) k JOIN sensitivity_items i ON i.key = k.value "
            f"LEFT JOIN {pages} p ON p.path = k.value",
            (json.dumps(chunk),),
        ):
            found[key] = _Held(content, sha256, None if owed else tuple(sorted(json.loads(classes or "[]"))))
    return found


_KEYS_PER_QUERY = 500


def classes_sql(path: str, sha256: str) -> str:
    """A scalar expression of a statement: the JSON array of the page's proven classes, or NULL when unproven.

    `path` and `sha256` name the page's columns in the statement. It holds the same proof as `page_classes`.
    """
    return (
        "(SELECT (SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE s.item_id = i.item_id) "
        f"FROM sensitivity_items i WHERE i.key = {path} AND i.content = {sha256} "
        f"AND NOT EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = {path}))"
    )


def row_classes_sql(row_id: str, version: str, *, history: bool = False) -> str:
    """A scalar expression of a statement: the JSON array of a Records row's proven classes, or NULL when unproven.

    `row_id` and `version` name the statement's current row. A read that shows an earlier version also reads
    its history companion's classes.
    """
    held = "s.item_id = lineage.item_id"
    if history:
        held = ("s.item_id IN (lineage.item_id, (SELECT h.item_id FROM sensitivity_items h "
                f"WHERE h.key = '{HISTORY_KEY}' || {row_id}))")
    return (
        f"(SELECT (SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE {held}) "
        f"FROM sensitivity_items lineage WHERE lineage.key = '{ROW_KEY}' || {row_id} "
        f"AND CAST(lineage.content AS INTEGER) = {version} "
        f"AND NOT EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = '{ROW_KEY}' || {row_id}))"
    )


def decoded(classes: str | None) -> tuple[str, ...] | None:
    """The classes that a statement's expression gave, sorted; None when the store could not prove them."""
    return None if classes is None else tuple(sorted(json.loads(classes)))


def prefetch(root: Path, keys: Iterable[str]) -> None:
    """Read the stored lineage of `keys` into the request's memo, one statement per key chunk."""
    from . import read

    memo = read.request_memo(root)
    if memo is None or _CONN.get() is not None:
        return
    held = memo.setdefault(_MEMO_KEY, {})
    wanted = [key for key in dict.fromkeys(keys) if key not in held]
    if wanted:
        with read.snapshot(root) as view:
            held.update(_read(view.connection, wanted))


def page_classes(root: Path, path: str, content: str | None = None) -> tuple[str, ...] | None:
    """The stored effective classes of the page at `path`, or None when the store cannot prove them.

    `content` is the hash of the bytes that the caller decides; without it, the page's stored bytes at the
    snapshot. The lineage proves them only when it was derived from those exact bytes and owes no debt.
    """
    from . import mode, read

    conn = _CONN.get()
    if conn is not None:
        held = _read(conn, [path])[path]
    else:
        memo = read.request_memo(root)
        if memo is not None:
            if not request_gate(root).serves(path):
                return None
            prefetch(root, [path])
            held = memo[_MEMO_KEY][path]
        else:
            try:
                if not mode.store_mode_for_reads(root):
                    return None
                with read.snapshot(root) as view:
                    # Outside a request nothing waits for a retry, so the gate withholds instead of refusing.
                    if gate(view.connection, root).withholds(path):
                        return None
                    held = _read(view.connection, [path])[path]
            except Exception:  # noqa: BLE001 - a store that cannot be read proves nothing, so the page is withheld
                log.debug("the lineage of %s could not be read", path, exc_info=True)
                return None
    proof = content if content is not None else held.page_sha256
    if held.classes is None or held.content is None or held.content != proof:
        return None
    return held.classes


def pages_stamp(root: Path) -> str | None:
    """The pages stamp at the request's snapshot (`stamp`), or None when the store cannot be read.

    A cache whose verdict read a page's inherited classes keys on it, so a spread to unchanged pages drops it.
    """
    from . import mode, read

    memo = read.request_memo(root)
    if memo is not None and (_MEMO_KEY, PAGES_STAMP) in memo:
        return memo[_MEMO_KEY, PAGES_STAMP]
    try:
        if not mode.store_mode_for_reads(root):
            return None
        with read.snapshot(root) as view:
            found = stamp(view.connection, PAGES_STAMP)
    except Exception:  # noqa: BLE001 - an unread stamp keeps nothing, so the caller decides afresh
        log.debug("the lineage stamp of %s could not be read", root, exc_info=True)
        return None
    if memo is not None:
        memo[_MEMO_KEY, PAGES_STAMP] = found
    return found


def unsettled(conn: sqlite3.Connection, digest: str | None) -> str | None:
    """Why the store cannot prove lineage for the vault at `conn`'s snapshot, or None when it can.

    `digest` is the claim-rules digest of the request's registry, None to skip that check.
    """
    if not owner_tables_present(conn):
        return "the store has no lineage tables yet"
    meta = dict(conn.execute(
        "SELECT key, value FROM store_meta WHERE key IN (?, ?)", (READY, DIGEST),
    ).fetchall())
    if meta.get(READY) != "1":
        return "the store has not derived lineage for every item yet"
    if digest is not None and meta.get(DIGEST) != digest:
        return "the relations that carry a class changed, and the store is deriving lineage again"
    if conn.execute(f"SELECT {_OWNED_PAGE_DEBT}").fetchone()[0]:
        return "a page was indexed without its lineage, and the store is deriving it"
    return None


# ---------------------------------------------------------------------------------------------- the owner's view

#: A claim that names nothing: no key of its authored target answers to a stored item or a retired name.
#: Binaries' companion candidates are structural, so a missing optional companion gives the owner no repair.
_NAMES_NOTHING = (
    "SELECT c.stater, c.target FROM sensitivity_claims c JOIN sensitivity_items i ON i.item_id = c.stater "
    f"WHERE i.key < '{BINARY_KEY}' OR i.key >= '{BINARY_KEY[:-1]}0' GROUP BY c.stater, c.reverse, c.target "
    "HAVING NOT MAX(EXISTS(SELECT 1 FROM sensitivity_names n WHERE n.lookup_key = c.lookup_key) "
    f"OR EXISTS(SELECT 1 FROM {RETIRED} r WHERE r.lookup_key = c.lookup_key))"
)


def figures(conn: sqlite3.Connection) -> dict[str, Any]:
    """Lineage for status and the owner's settings, counted at the call: counts by cause, never a path.

    `state` is `settled`, `unsettled` with its `reason`, or `absent` on a store that no build with lineage
    opened. `unreadable_labels` counts items whose own `sensitivity` value cannot be read (it does not parse,
    or it names an unregistered class); `inheriting_unreadable` counts the items that cite one. Both are
    withheld under a class policy, as are `rows_waiting` until the store thread derives them.
    """
    if not owner_tables_present(conn):
        return {"state": "absent"}
    reason = unsettled(conn, None)
    own_unknown, cited_unknown, rows, binaries, pages, rechecks, retired, nothing = conn.execute(
        f"SELECT (SELECT COUNT(*) FROM sensitivity_support WHERE class = ?1 AND basis = '{OWN}'), "
        f"(SELECT COUNT(*) FROM sensitivity_support s WHERE class = ?1 AND basis = '{CITED}' AND NOT EXISTS("
        f"SELECT 1 FROM sensitivity_support o WHERE o.item_id = s.item_id AND o.class = ?1 AND o.basis = '{OWN}')), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key >= '{ROW_KEY}' AND key < '{ROW_KEY[:-1]}0'), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key >= '{BINARY_KEY}' AND key < '{BINARY_KEY[:-1]}0'), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key < '/' OR key >= '0'), "
        "(SELECT COUNT(*) FROM sensitivity_work), "
        f"(SELECT COUNT(DISTINCT lookup_key) FROM {RETIRED}), "
        f"(SELECT COUNT(*) FROM ({_NAMES_NOTHING}))",
        (sensitivity_classes.UNKNOWN,),
    ).fetchone()
    return {
        "state": "settled" if reason is None else "unsettled",
        "reason": reason,
        "unreadable_labels": own_unknown,
        "inheriting_unreadable": cited_unknown,
        "rows_waiting": rows,
        "binaries_waiting": binaries,
        # Pages that a build without the page step derived; the store thread derives them again.
        "pages_from_older_build": pages,
        "rechecks_pending": rechecks,
        "retired_names": retired,
        "claims_naming_nothing": nothing,
    }


def claims_naming_nothing(conn: sqlite3.Connection, limit: int) -> list[dict[str, str]]:
    """The first `limit` claims that name nothing the store has held, each with the item that states it.

    Such a claim gives its item no class (question 3), so the owner sees it to fix a mistyped name.
    """
    if not owner_tables_present(conn):
        return []
    rows = conn.execute(
        f"SELECT i.key, n.target FROM ({_NAMES_NOTHING}) n JOIN sensitivity_items i ON i.item_id = n.stater "
        "ORDER BY i.key, n.target LIMIT ?",
        (limit,),
    ).fetchall()
    return [{"item": _item_label(conn, key), "names": target} for key, target in rows]


def compare_with_fresh(root: Path, limit: int = 20) -> dict[str, Any]:
    """Derive lineage afresh from the store's bytes, rows and retired names, and compare stored lineage with it.

    The derivation runs on a read-only connection to the store, in private temp copies of the tables it writes,
    so it never writes the store. Items whose stored lineage was derived from other bytes or another row version
    than the store holds now wait for the store thread and are counted, not compared. `missing` lists items that
    lack a fresh class, which no state allows; `extra` lists items with a class the fresh derivation lacks, which
    a pending recheck allows. Its cost grows with the vault, so only the doctor runs it.
    """
    from contextlib import closing

    from ..collection_store import connection

    path = connection.store_path(root)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)) as conn:
        conn.execute("BEGIN")  # one snapshot of the store for the derivation and the comparison
        if not owner_tables_present(conn):
            return {"state": "absent"}
        found = figures(conn)
        waiting = conn.execute(
            "SELECT (SELECT COUNT(*) FROM store_derivation_queue) + "
            f"(SELECT COUNT(*) FROM {OWED}) + (SELECT COUNT(*) FROM sensitivity_work)"
        ).fetchone()[0]
        create_outside_tables(conn, temp=True)
        create_schema(conn, temp=True)
        # The two store tables outside lineage that a derivation writes; it reads no value back from either.
        conn.execute("CREATE TEMP TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TEMP TABLE scope_set_queue(path TEXT PRIMARY KEY)")
        conn.execute(f"INSERT INTO temp.{RETIRED}(lookup_key, class) SELECT lookup_key, class FROM main.{RETIRED}")
        rebuild(conn, root)
        while rows := row_debt(conn, TICK_ITEMS):
            derive_rows(conn, root, rows)
        held = {}
        for side in ("main", "temp"):
            held[side] = {}
            for key, content, cls in conn.execute(
                f"SELECT i.key, i.content, s.class FROM {side}.sensitivity_items i "  # noqa: S608 - closed names
                f"LEFT JOIN {side}.sensitivity_support s ON s.item_id = i.item_id",
            ):
                entry = held[side].setdefault(key, (content, set()))
                if cls is not None:
                    entry[1].add(cls)
        owed = {row[0] for row in conn.execute(f"SELECT key FROM main.{OWED}")}
        missing, extra, behind = [], [], 0
        for key, (content, fresh) in sorted(held["temp"].items()):
            stored = held["main"].get(key)
            if stored is None or stored[0] != content or key in owed:
                behind += 1
                continue
            if fresh - stored[1]:
                missing.append({"item": _item_label(conn, key), "classes": sorted(fresh - stored[1])})
            if stored[1] - fresh:
                extra.append({"item": _item_label(conn, key), "classes": sorted(stored[1] - fresh)})
        conn.execute("ROLLBACK")
    return {
        "state": found["state"],
        "reason": found["reason"],
        "compared": len(held["temp"]) - behind,
        "behind": behind,
        "changes_waiting": waiting,
        "missing_count": len(missing),
        "missing": missing[:limit],
        "extra_count": len(extra),
        "extra": extra[:limit],
    }


def explain(root: Path, path: str) -> dict[str, Any]:
    """Why the page at `path` holds each sensitivity class, for the owner's `explain`.

    Each class names one witness: the page's own label, an item it cites that holds the class, or a removed item
    that a name it cites belonged to. `classes` is None when the store cannot prove the page's classes now.
    """
    from . import read

    proven = page_classes(root, path)
    if proven is None:
        return {"classes": None, "why": "the store has not derived this page's sensitivity from its current bytes"}
    reasons = []
    with read.snapshot(root) as view:
        conn = view.connection
        item = conn.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (path,)).fetchone()
        for cls in proven:
            reasons.append({"class": cls, **_witness(conn, item[0], cls)})
    return {"classes": list(proven), "reasons": reasons}


def _witness(conn: sqlite3.Connection, item: int, cls: str) -> dict[str, str]:
    if conn.execute(
        f"SELECT 1 FROM sensitivity_support WHERE item_id = ? AND class = ? AND basis = '{OWN}'", (item, cls),
    ).fetchone():
        return {"because": "label", "detail": "the page names this class in its own sensitivity field"}
    cited = conn.execute(
        "SELECT t.key FROM sensitivity_edges e JOIN sensitivity_items t ON t.item_id = e.target "
        "JOIN sensitivity_support s ON s.item_id = e.target AND s.class = ? WHERE e.citer = ? ORDER BY t.key LIMIT 1",
        (cls, item),
    ).fetchone()
    if cited is not None:
        return {"because": "cites", "detail": _item_label(conn, cited[0])}
    retired = conn.execute(
        f"SELECT c.target FROM sensitivity_claims c JOIN {RETIRED} r ON r.lookup_key = c.lookup_key AND r.class = ? "
        "WHERE c.stater = ? AND c.reverse = 0 ORDER BY c.target LIMIT 1",
        (cls, item),
    ).fetchone()
    if retired is not None:
        return {"because": "retired_name", "detail": f"it cites {retired[0]}, the name of a removed item that held it"}
    # A class whose last witness was removed stays until its recheck runs (question 2).
    return {"because": "recheck_pending", "detail": "its source was removed; the next recheck lifts it"}


def removal_note(root: Path, path: str, removed: Iterable[str], limit: int = 20) -> dict[str, Any] | None:
    """Which items a removal of `removed` from the page at `path` may release, and when; None with no class policy.

    An item listed keeps a class that another source still gives it. The list holds at most `limit` items.
    """
    from ..governance import policy
    from ..vocabulary import registry
    from . import read

    removed = sorted({registry.token(cls) for cls in removed} - {""})
    if not removed or not policy.load(root).class_scope_ids:
        return None
    with read.snapshot(root) as view:
        conn = view.connection
        if not owner_tables_present(conn):
            return None
        keys = [row[0] for row in conn.execute(
            "WITH RECURSIVE up(id) AS (SELECT item_id FROM sensitivity_items WHERE key = ?1 "
            "UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.id "
            f"JOIN sensitivity_support s ON s.item_id = e.citer AND s.basis = '{CITED}' "
            "AND s.class IN (SELECT value FROM json_each(?2))) "
            "SELECT i.key FROM up JOIN sensitivity_items i ON i.item_id = up.id WHERE i.key != ?1 "
            "ORDER BY i.key LIMIT ?3",
            (path, json.dumps(removed), limit + 1),
        )]
        items = [_item_label(conn, key) for key in keys[:limit]]
    return {
        "classes": removed,
        "when": "at the store's next recheck, which runs in the background shortly after this write",
        "citing_items": items,
        "more": len(keys) > limit,
    }


def owner_view(root: Path, limit: int = 20) -> dict[str, Any] | None:
    """What lineage cannot prove now, for the unrestricted owner's settings; None where no rule reads it.

    None under a policy with no class scope, and for a filtered caller: the counts and items it names are
    themselves what a filter withholds. Counts are taken at one snapshot; each list holds at most `limit` items.
    """
    from ..governance import egress, policy
    from . import read

    if not policy.load(root).class_scope_ids or egress.caller_restricted(root):
        return None
    with read.snapshot(root) as view:
        conn = view.connection
        found = figures(conn)
        if found["state"] == "absent":
            return found
        pending = overlay(conn, root)
        unreadable = [_item_label(conn, row[0]) for row in conn.execute(
            f"SELECT i.key FROM sensitivity_support s JOIN sensitivity_items i ON i.item_id = s.item_id "
            f"WHERE s.class = ? AND s.basis = '{OWN}' ORDER BY i.key LIMIT ?",
            (sensitivity_classes.UNKNOWN, limit),
        )]
        return {
            **found,
            # The overlay checks the claim rules against the registry as well, which `figures` cannot.
            "state": "settled" if pending.unsettled is None else "unsettled",
            "reason": pending.unsettled,
            "revision": stamp(conn, PAGES_STAMP),
            "waiting_for_indexing": None if pending.unsettled is not None else len(pending.withheld),
            "unreadable_label_items": unreadable,
            "claims_naming_nothing_items": claims_naming_nothing(conn, limit),
        }


def owner_sentence(view: Mapping[str, Any]) -> str | None:
    """One sentence an agent can repeat about what lineage withholds now, or None when it withholds nothing."""
    if view.get("state") == "absent":
        return ("Pages with an inherited sensitivity class are withheld from connectors until the store derives "
                "which items inherit one; a store-mode migration or restart starts it.")
    if view["state"] == "unsettled":
        return f"Connectors cannot read pages yet because {view['reason']}; they can again once it finishes."
    waiting = view["waiting_for_indexing"] + view["rows_waiting"]
    unreadable = view["unreadable_labels"] + view["inheriting_unreadable"]
    if not waiting and not unreadable:
        return None
    causes = []
    if waiting:
        causes.append(f"{waiting} {'is' if waiting == 1 else 'are'} being indexed")
    if unreadable:
        causes.append(f"{unreadable} {'names or cites' if unreadable == 1 else 'name or cite'} a sensitivity "
                      "label that cannot be read")
    return ("Some items are withheld from connectors because their sensitivity cannot be decided yet: "
            f"{' and '.join(causes)}; memory_settings lists the labels under sensitivity_lineage.")


def _item_label(conn: sqlite3.Connection, key: str) -> str:
    """An item key as the owner reads it: a page path, or a Records row by its collection and key."""
    for prefix, label in ((ROW_KEY, "record"), (HISTORY_KEY, "earlier versions of record")):
        if key.startswith(prefix):
            found = conn.execute(
                "SELECT collection_id, item_key FROM item_rows WHERE row_id = ?", (int(key.removeprefix(prefix)),),
            ).fetchone()
            return f"{label} {found[0]}/{found[1]}" if found else f"{label} that was removed"
    return key.removeprefix(BINARY_KEY)


# ---------------------------------------------------------------------------------------------- the request overlay

#: The most items that one request's overlay withholds; past it, the request refuses with the retry outcome.
OVERLAY_ITEMS = 2048
#: The `derivation.underived_parsed` kind of the overlay's parse.
_PARSE_KIND = "sensitivity_lineage"


@dataclass(frozen=True, slots=True)
class Overlay:
    """What one snapshot cannot prove: why the whole vault is unsettled, or the items a pending change may grow."""

    unsettled: str | None
    withheld: frozenset[str]
    #: The lookup keys that a pending page holding a class links; a file named by one is withheld (`file_classes`).
    linked: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _Pending:
    """What a pending page's bytes state: its frontmatter (None when it does not parse), its body relations and
    the targets of its body links."""

    frontmatter: Mapping[str, Any] | None
    relations: tuple[tuple[str, str], ...]
    links: tuple[str, ...]


def _overlay_parse(path: str, body: bytes) -> _Pending:
    """`_Pending` from a page's bytes. A pure function of the bytes, so `derivation.underived_parsed` may keep it
    while a failed page stays queued; the claim rules and the class registry are applied by the caller."""
    from .. import markdown_relations, vault

    frontmatter = _page_frontmatter(path, body)
    if not path.lower().endswith(".md"):
        return _Pending(frontmatter, (), ())
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return _Pending(None, (), ())
    # Legacy bullets count too: an overlay that over-reads a claim withholds more, never less.
    found = markdown_relations.scan_markdown_relations(text, include_legacy=True).candidates
    relations = tuple((candidate.raw_kind or "", candidate.target) for candidate in found if candidate.target)
    links = tuple(dict.fromkeys(match.group(0)[2:-2].strip() for match in vault.find_body_wikilinks(text)))
    return _Pending(frontmatter, relations, links)


def _resolve(conn: sqlite3.Connection, keys: Iterable[str], *, limit: int = -1) -> set[int]:
    wanted = json.dumps(sorted(set(keys)))
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT item_id FROM sensitivity_names WHERE lookup_key IN (SELECT value FROM json_each(?)) LIMIT ?",
        (wanted, limit),
    )}


def _held_classes(conn: sqlite3.Connection, items: Iterable[int]) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT class FROM sensitivity_support WHERE item_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(set(items))),),
    )}


def _growth_seeds(
    conn: sqlite3.Connection, rules: ClaimRules, held: frozenset[str], path: str, parsed: _Pending,
    linked: set[str], *, other_pages_pending: bool, rows_pending: bool,
) -> set[int]:
    """The items that a pending page's bytes could give a class to, beyond what its stored lineage holds.

    A page can grow when its bytes add an own class, a claim on a classified item or a name that a stored claim
    uses. Its own item is already unproven (its content differs), so the seeds are the items that would inherit.
    The lookup keys of its body links go to `linked` when it holds a class, for the files that it embeds.
    """
    from .. import epistemic_graph, memory_refs

    frontmatter, relations = parsed.frontmatter, parsed.relations
    row = conn.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (path,)).fetchone()
    item = None if row is None else row[0]
    stored = _held_classes(conn, () if item is None else (item,))
    claims = stored_relation_claims(conn, rules, path)
    if frontmatter is not None:
        claims.update(frontmatter_claims(rules, frontmatter))
        claims.update(parent_claims(path, frontmatter))
    for relation, target in relations:
        if rules.inherits(relation):
            _claim(claims, target, both=rules.symmetric(relation))
    title = frontmatter.get("title") if frontmatter is not None else None
    identity = memory_refs.read_identity(frontmatter).id if frontmatter is not None else None
    names = {PATH_KEY + path} | page_names(path, str(title) if isinstance(title, str) else None, identity, ())
    if item is not None:
        names -= {row[0] for row in conn.execute("SELECT lookup_key FROM sensitivity_names WHERE item_id = ?", (item,))}
    named = json.dumps(sorted(names))
    forward_keys = {key for key, reverse in claims if not reverse}
    may_inherit_pending = False
    if other_pages_pending or rows_pending:
        existing = set(conn.execute("SELECT lookup_key, reverse FROM sensitivity_claims WHERE stater = ?", (item,)))
        # A body edit keeps its existing edges. The overlay reaches it if one of those edges can grow.
        may_inherit_pending = bool(names or claims.keys() - existing)
    would = set(own_classes(frontmatter, held)) | _retired_classes(conn, forward_keys)
    would |= _held_classes(conn, _resolve(conn, forward_keys))
    if names:
        # A new name can make the pending page cite an existing stater through that stater's reverse claim.
        would.update(row[0] for row in conn.execute(
            "SELECT DISTINCT s.class FROM sensitivity_claims c JOIN sensitivity_support s ON s.item_id = c.stater "
            "WHERE c.reverse = 1 AND c.lookup_key IN (SELECT value FROM json_each(?))", (named,),
        ))
    holds = would | stored
    link_names = {key for target in parsed.links for key in epistemic_graph.dependency_lookup_keys(target)}
    seeds = _new_binary_owners(conn, item, link_names)
    if item is not None and (may_inherit_pending or not would <= stored):
        seeds.add(item)  # its transitive citers inherit the added classes
    if not holds and not may_inherit_pending:
        return seeds
    linked |= link_names
    # A reverse claim makes its target a citer of this page, and a name this page newly answers to makes each
    # stored claim on that name a citation of it.
    targets = _resolve(conn, (key for key, reverse in claims if reverse))
    if item is not None:
        targets -= {row[0] for row in conn.execute("SELECT citer FROM sensitivity_edges WHERE target = ?", (item,))}
    seeds |= targets
    if names:
        seeds |= {row[0] for row in conn.execute(
            "SELECT DISTINCT stater FROM sensitivity_claims WHERE reverse = 0 AND lookup_key IN "
            "(SELECT value FROM json_each(?))", (named,),
        )}
    return seeds


def _new_binary_owners(conn: sqlite3.Connection, page_item: int | None, names: set[str]) -> set[int]:
    if not names:
        return set()
    # A new owner may itself inherit from other pending writes. Keep an existing edge in the normal closure.
    return {item for (item,) in conn.execute(
        "SELECT DISTINCT i.item_id FROM json_each(?1) k CROSS JOIN sensitivity_names n ON n.lookup_key = k.value "
        "JOIN sensitivity_items i ON i.item_id = n.item_id "
        f"WHERE i.key >= '{BINARY_KEY}' AND i.key < '{BINARY_KEY[:-1]}0' "
        "AND NOT EXISTS(SELECT 1 FROM sensitivity_edges e WHERE e.citer = i.item_id AND e.target = ?2) LIMIT ?3",
        (json.dumps(sorted(names)), page_item, OVERLAY_ITEMS + 1),
    )}


def _citers(conn: sqlite3.Connection, seeds: set[int], limit: int) -> list[str]:
    """The keys of `seeds` and of their transitive citers, at most `limit` of them, in one bounded statement."""
    if not seeds:
        return []
    return [row[0] for row in conn.execute(
        "WITH RECURSIVE up(item_id) AS (SELECT value FROM json_each(?) "
        "UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.item_id LIMIT ?) "
        "SELECT i.key FROM up JOIN sensitivity_items i ON i.item_id = up.item_id",
        (json.dumps(sorted(seeds)), limit),
    )]


def _row_seeds(conn: sqlite3.Connection, owed_rows: list[int], rules: ClaimRules) -> set[int] | None:
    from ..collection_store import typed_storage
    from ..governance import trusted_views

    seeds: set[int] = set()
    names: set[str] = set()
    collections = _Collections(conn, rules)
    symmetric: dict[str, tuple[LinkDeclaration, ...]] = {}
    reverse_rows: dict[tuple[int, int], tuple[LinkDeclaration, ...]] = {}
    pages = trusted_views.source(conn, "pages")
    for row_id, version, cid, item_key, path, title, known in conn.execute(
        "SELECT r.row_id, r.row_version, r.collection_id, "
        "r.item_key, r.view_path, p.title, i.item_id "
        "FROM json_each(?) j CROSS JOIN item_rows r ON r.row_id = j.value "
        f"JOIN {OWED} o ON o.key = '{ROW_KEY}' || r.row_id "
        "LEFT JOIN sensitivity_items i ON i.key = o.key AND o.cited = 1 "
        f"LEFT JOIN {pages} p ON p.path = r.view_path",
        (json.dumps(owed_rows),),
    ):
        if known is not None:
            seeds.add(known)
        fields, shared = collections.of(cid)
        if cid not in symmetric:
            symmetric[cid] = tuple(link for link in fields if rules.symmetric(link.relation))
        if symmetric[cid]:
            reverse_rows[row_id, version] = symmetric[cid]
        # A first write or a changed view name can resolve a claim before the store records its edge.
        names.update(_row_names(cid, item_key, path, title, shared))
    if names:
        seeds.update(row[0] for row in conn.execute(
            "SELECT DISTINCT stater FROM sensitivity_claims WHERE reverse = 0 AND lookup_key IN "
            "(SELECT value FROM json_each(?)) LIMIT ?", (json.dumps(sorted(names)), OVERLAY_ITEMS + 1),
        ))
    if reverse_rows:
        # A new symmetric claim can give its target a class before the reverse edge reaches the graph.
        try:
            values_by_version = typed_storage.version_values_batch(conn, reverse_rows)
        except (typed_storage.TypedStorageError, ValueError):
            return None
        reverse: set[str] = set()
        for key, fields in reverse_rows.items():
            for link in fields:
                for target in link.values(values_by_version[key]):
                    reverse.update(claim_keys(target))
            if len(reverse) > OVERLAY_ITEMS:
                return None
        seeds.update(_resolve(conn, reverse, limit=OVERLAY_ITEMS + 1))
    return seeds


def _binary_seeds(conn: sqlite3.Connection, paths: list[str]) -> set[int]:
    seeds: set[int] = set()
    names: set[str] = set()
    for path, item in conn.execute(
        "SELECT p.value, i.item_id FROM json_each(?) p LEFT JOIN sensitivity_items i ON i.key = ? || p.value",
        (json.dumps(paths), BINARY_KEY),
    ):
        if item is None:
            names.update(page_names(path, None, None, ()))
        else:
            seeds.add(item)
    if names:
        seeds.update(item for (item,) in conn.execute(
            "SELECT DISTINCT c.stater FROM json_each(?) k CROSS JOIN sensitivity_claims c ON c.lookup_key = k.value "
            "WHERE c.reverse = 0 LIMIT ?",
            (json.dumps(sorted(names)), OVERLAY_ITEMS + 1),
        ))
    return seeds


@contextmanager
def _owner_lineage_inputs(root: Path):
    from ..collection_store import preview
    from ..governance.principal import owner_local_producer

    # Admitting either registry as the caller would ask lineage to prove its own inputs.
    # Registry storage is outside collection paths and needs no caller-bound collection operation.
    with preview.unbound(), owner_local_producer(root, "sensitivity_lineage_inputs"):
        yield


def overlay(conn: sqlite3.Connection, root: Path) -> Overlay:
    """What `conn`'s snapshot cannot prove for a filtering read under a class policy (design D5).

    It reads pending page derivations within `UNDERIVED_CAP` and row debt within `OVERLAY_ITEMS`. It withholds
    items that could inherit a class from those writes.
    """
    from . import derivation

    with _owner_lineage_inputs(root):
        rules = claim_rules(root)
        reason = unsettled(conn, rules.digest())
        if reason is not None:
            return Overlay(reason, frozenset())
        if derivation.over_cap(conn):
            return Overlay("more saved pages wait for indexing than one read can check", frozenset())
        held = frozenset(sensitivity_classes.held_keys(root))
    owed_rows = row_debt(conn, OVERLAY_ITEMS + 1)
    if len(owed_rows) > OVERLAY_ITEMS:
        return Overlay("more saved rows wait for lineage than one read can check", frozenset())
    seeds = _row_seeds(conn, owed_rows, rules) if owed_rows else set()
    if seeds is None:
        return Overlay("pending Records links could not be checked within this read", frozenset())
    binaries = _binary_debt(conn, OVERLAY_ITEMS + 1)
    if len(binaries) > OVERLAY_ITEMS:
        return Overlay("more saved binaries wait for lineage than one read can check", frozenset())
    if binaries:
        seeds.update(_binary_seeds(conn, binaries))
    linked: set[str] = set()
    pending = {path: parsed for path, parsed in derivation.underived_parsed(conn, None, _PARSE_KIND, _overlay_parse).items()
               if parsed is not None}
    # Pending inputs can give each other classes through edges the store has yet to derive.
    other_pages_pending = len(pending) > 1
    for path, parsed in pending.items():
        seeds |= _growth_seeds(conn, rules, held, path, parsed, linked,
                              other_pages_pending=other_pages_pending, rows_pending=bool(owed_rows))
    keys = _citers(conn, seeds, OVERLAY_ITEMS + 1)
    if len(keys) > OVERLAY_ITEMS:
        return Overlay("a recent change reaches more items than one read can check", frozenset())
    return Overlay(None, frozenset(keys), frozenset(linked))


@dataclass(frozen=True, slots=True)
class Gate:
    """How one request reads lineage: as stored, or minus the overlay, or not at all."""

    #: The request's caller is filtered, so the overlay applies.
    filtering: bool
    overlay: Overlay

    def serves(self, key: str) -> bool:
        """Whether stored lineage may decide `key` for this request; raises `LineageUnsettled` for a filtering read."""
        if not self.filtering:
            return True  # the unfenced owner reads as before
        if self.overlay.unsettled is not None:
            self.refuse()
            return False
        return key not in self.overlay.withheld

    def serves_row(self, row_id: object, *, history: bool = False) -> bool:
        """A retained version needs both the current row proof and the history companion proof."""
        return self.serves(row_key(row_id)) and (not history or self.serves(history_key(row_id)))

    def withholds(self, key: str) -> bool:
        """Whether stored lineage cannot decide `key` for this caller, without refusing: for a read with no retry."""
        return self.filtering and (self.overlay.unsettled is not None or key in self.overlay.withheld)

    def refuse(self) -> None:
        """Refuse a filtering read with the retry outcome; a write's reply filter withholds every item instead."""
        from .. import mutation_lock
        from ..governance.store import LineageUnsettled

        if self.overlay.unsettled is not None and not mutation_lock.current_thread_holds_boundary():
            raise LineageUnsettled(self.overlay.unsettled)


def gate(conn: sqlite3.Connection, root: Path) -> Gate:
    """The gate of a read of `conn`'s snapshot by the current caller."""
    from ..governance import egress

    # Not `restricted_release_filter`: a bound store filters the owner's walk too, and the owner may read every
    # item and write while lineage settles.
    filtering = egress.caller_restricted(root)
    return Gate(filtering, overlay(conn, root) if filtering else Overlay(None, frozenset()))


def request_gate(root: Path) -> Gate:
    """The gate of the current request, read once at its snapshot."""
    from . import read

    memo = read.request_memo(root)
    if memo is not None and (_MEMO_KEY, "gate") in memo:
        return memo[_MEMO_KEY, "gate"]
    with read.snapshot(root) as view:
        found = gate(view.connection, root)
    if memo is not None:
        memo[_MEMO_KEY, "gate"] = found
    return found


def _pages_classes(conn: sqlite3.Connection, paths: list[str]) -> tuple[str, ...] | None:
    """The union of the proven classes of every stored page at `paths`; None when one of them is unproven.

    A path that holds no stored page adds nothing.
    """
    from ..governance import trusted_views

    pages = trusted_views.source(conn, "store_pages_meta")
    union: set[str] = set()
    for start in range(0, len(paths), _KEYS_PER_QUERY):
        chunk = json.dumps(paths[start:start + _KEYS_PER_QUERY])
        for sha256, content, owed, classes in conn.execute(
            f"SELECT p.sha256, i.content, EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = p.path), "
            "(SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE s.item_id = i.item_id) "
            f"FROM json_each(?) k JOIN {pages} p ON p.path = k.value "
            "LEFT JOIN sensitivity_items i ON i.key = k.value",
            (chunk,),
        ):
            if owed or content is None or content != sha256:
                return None
            union.update(json.loads(classes or "[]"))
    return tuple(sorted(union))


def file_classes(root: Path, path: str) -> tuple[str, ...] | None:
    """The effective classes of a file, or None when the store cannot prove them."""
    from . import read

    if path.lower().endswith(".md"):
        return page_classes(root, path)
    memo = read.request_memo(root)
    if memo is not None and (_MEMO_KEY, "file", path) in memo:
        return memo[_MEMO_KEY, "file", path]
    found = _file_classes(root, path, memo)
    if memo is not None:
        memo[_MEMO_KEY, "file", path] = found
    return found


def _file_classes(root: Path, path: str, memo: dict | None) -> tuple[str, ...] | None:
    from .. import epistemic_graph, originals
    from ..governance import trusted_views
    from . import mode, read

    names = sorted(epistemic_graph.dependency_keys_for_page(path, None))
    try:
        if not mode.store_mode_for_reads(root):
            return None
        companions = list(originals.companion_paths(path))
        found = request_gate(root) if memo is not None else None
        with read.snapshot(root) as view:
            conn = view.connection
            if found is None:
                found = gate(conn, root)
            binary = view.binary(path)
            if binary is not None:
                # Direct reads and citers decide from the same materialized proof.
                key = BINARY_KEY + path
                if found.withholds(key):
                    if memo is not None:
                        found.refuse()
                    return None
                held = _read(conn, [key])[key]
                return held.classes if held.content == binary.sha256 else None
            # Some originals are only in the held pool. Their readers still require the existing path proof.
            if found.filtering and (found.overlay.unsettled is not None or not found.overlay.linked.isdisjoint(names)):
                if memo is not None:
                    found.refuse()
                return None
            linking = [row[0] for row in conn.execute(
                f"SELECT DISTINCT source_path FROM {trusted_views.source(conn, 'graph_dependencies')} "
                "WHERE lookup_key IN (SELECT value FROM json_each(?))",
                (json.dumps(names),),
            )]
            owners = list(dict.fromkeys((*companions, *linking)))
            if any(found.withholds(owner) for owner in owners):
                return None
            return _pages_classes(conn, owners)
    except (OSError, ValueError, sqlite3.Error):
        log.debug("the lineage of %s could not be read", path, exc_info=True)
        return None
