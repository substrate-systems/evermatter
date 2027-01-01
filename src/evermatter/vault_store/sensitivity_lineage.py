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
import time
import uuid
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from .. import relation_registry, sensitivity_classes
from ..collection_store import schema

if TYPE_CHECKING:
    from ..kbdir import Managed
    from ..record_formats import RecordText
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
#: Durable store data outside the owner object: no pass rebuilds it, and a rollback keeps it. A row keeps a removed
#: item's class under a name it answered to (`reverse` 0, a retired name) or a name its reverse claim named (`reverse` 1,
#: a retired claim). A blank name_id means the removal established the class and no assessment can erase it.
RETIRED = "sensitivity_retired"
#: Durable, beside `RETIRED`: for each name that a removed item left with the unknown marker, that item and its own
#: unreadable `sensitivity` value, so the owner sees what an assessment decides (`retired_unreadable_items`). A row whose
#: `inputs` is set is a pending removal instead, which the store thread resolves (`keep_deleted_inputs`).
REMOVALS = "sensitivity_removals"
RETIRED_UNKNOWN = "sensitivity_retired_unknown"
#: Durable and append-only, beside `RETIRED`: every owner assessment of a retired name (`assess_retired`).
ASSESSMENTS = "sensitivity_assessments"
#: Database triggers mark the pages, Records rows and binaries that need a new lineage proof.
OWED = "sensitivity_owed"
#: The `store_meta` keys of this module.
READY = "sensitivity_lineage_ready"
DIGEST = "sensitivity_claim_rules"
#: Its value is how far the store follows `NAME_RULE`, as JSON: the rule, the step of the naming pass and the last key
#: that the step read (`_name_again`). A trigger deletes it with each lineage write, and only a release that knows it
#: writes it back.
NAME_PROOF = "sensitivity_name_rule"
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
#: The prefix of the claim keys that a page keeps when its text alone states its relations and links (`_text_claims`):
#: the prefix itself, and one key for each file that its body names. Nothing answers to such a key, so it cites nothing.
TEXT_KEY = "\x00text:"
#: The one claim key like those of `TEXT_KEY` that a page of any kind keeps: it copies record text (`_row_copies`).
COPY_KEY = "\x00copy:"
_COPY_KEY_SQL = f"(char(0) || '{COPY_KEY[1:]}')"  # a statement holds no null character

_OWNED_PAGE_DEBT = f"EXISTS(SELECT 1 FROM {OWED} WHERE key < '/' OR key >= '0')"
#: The `item_rows` columns that a row's lineage reads (`derive_rows`, `_ROW_ORIGIN`) and that an update may change.
_ROW_INPUTS = ("collection_id", "item_key", "row_version", "body", "view_path", "governance_json", "created_txn",
               "updated_txn")


def _row_has_citers(row_id: str) -> str:
    return (
        "EXISTS(SELECT 1 FROM sensitivity_items i JOIN sensitivity_edges e ON e.target = i.item_id "
        f"WHERE i.key = '{ROW_KEY}' || {row_id})"
    )


def create_outside_tables(conn: sqlite3.Connection, *, temp: bool = False) -> None:
    """Create the tables outside the owner object, which survive a rollback and a new migration.

    `temp` creates private copies that shadow the store's own tables, for a fresh derivation (`compare_with_fresh`).
    """
    table = "TEMP TABLE" if temp else "TABLE"
    conn.execute(f"""CREATE {table} IF NOT EXISTS {RETIRED}(
        lookup_key TEXT NOT NULL,
        class TEXT NOT NULL,
        reverse INTEGER NOT NULL DEFAULT 0 CHECK(reverse IN (0, 1)),
        name_id TEXT NOT NULL DEFAULT '',
        pending INTEGER NOT NULL DEFAULT 0 CHECK(pending IN (0, 1)),
        PRIMARY KEY(lookup_key, reverse, name_id, class)
    ) STRICT, WITHOUT ROWID""")
    # `label` is the JSON of the item's own unreadable value, or NULL; `inherited` says it held the marker only through
    # an item it cited. `inputs` is the JSON of a pending removal's names, claim keys and known classes, else NULL.
    conn.execute(f"""CREATE {table} IF NOT EXISTS {REMOVALS}(
        removal_id TEXT PRIMARY KEY,
        item TEXT NOT NULL,
        label TEXT,
        inherited INTEGER NOT NULL CHECK(inherited IN (0, 1)),
        unresolved INTEGER NOT NULL CHECK(unresolved >= 0),
        settled INTEGER GENERATED ALWAYS AS (unresolved = 0) VIRTUAL,
        inputs TEXT
    ) STRICT, WITHOUT ROWID""")
    index = "temp." if temp else ""
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_retired_pending ON {RETIRED}(pending) WHERE pending = 1")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_review_order ON {REMOVALS}(settled, removal_id)")
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS {index}sensitivity_removals_waiting ON {REMOVALS}(removal_id) WHERE inputs IS NOT NULL"
    )
    conn.execute(f"""CREATE {table} IF NOT EXISTS {RETIRED_UNKNOWN}(
        lookup_key TEXT NOT NULL,
        reverse INTEGER NOT NULL CHECK(reverse IN (0, 1)),
        removal_id TEXT NOT NULL REFERENCES {REMOVALS}(removal_id) DEFERRABLE INITIALLY DEFERRED,
        name_id TEXT PRIMARY KEY
    ) STRICT, WITHOUT ROWID""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_by_removal ON {RETIRED_UNKNOWN}(removal_id)")
    conn.execute(f"""CREATE {table} IF NOT EXISTS {OWED}(
        key TEXT PRIMARY KEY,
        cited INTEGER NOT NULL DEFAULT 0 CHECK(cited IN (0, 1))
    ) STRICT, WITHOUT ROWID""")
    if temp:
        # A fresh derivation never assesses, so the log has no private copy.
        return
    # `prior` and `assessed` are JSON class lists: what the name held in place of the marker before, and after.
    conn.execute(f"""CREATE TABLE IF NOT EXISTS {ASSESSMENTS}(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        name_id TEXT NOT NULL REFERENCES {RETIRED_UNKNOWN}(name_id),
        prior TEXT NOT NULL,
        assessed TEXT NOT NULL,
        actor TEXT NOT NULL,
        at TEXT NOT NULL
    ) STRICT""")
    conn.execute(f"CREATE INDEX IF NOT EXISTS sensitivity_by_name ON {ASSESSMENTS}(name_id, seq)")
    for statement in schema._append_only_triggers(ASSESSMENTS):  # The store's one append-only guard.
        conn.execute(statement)


def create_schema(conn: sqlite3.Connection, *, temp: bool = False) -> None:
    """Create the owner object's tables, indexes and debt triggers, inside the caller's transaction.

    Runs after `page_admission.create_schema`, whose table the page triggers watch. `temp` creates private
    copies of the tables and indexes, with no trigger, as `create_outside_tables` does.
    """
    table, index = ("TEMP TABLE", "temp.") if temp else ("TABLE", "")
    # `label` keeps an own `sensitivity` value that cannot be read, so a removal can show it to the owner.
    conn.execute(f"""CREATE {table} IF NOT EXISTS sensitivity_items(
        item_id INTEGER PRIMARY KEY,
        key TEXT NOT NULL UNIQUE,
        content TEXT,
        generation INTEGER NOT NULL DEFAULT 0,
        retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0, 1)),
        label TEXT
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
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}sensitivity_claims_key ON sensitivity_claims(lookup_key, reverse)")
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
    # Each trigger keeps an existing debt row with an upsert, never `OR IGNORE`: SQLite runs a trigger under the
    # firing statement's conflict policy, and an outer upsert's DO UPDATE turns `OR IGNORE` into an abort.
    skip = "ON CONFLICT(key) DO NOTHING; END"
    # Every page derivation writes `page_admission` and no commit does, so these rows are the page's debt.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_page_{event.lower()} AFTER {event} ON page_admission "
            f"BEGIN INSERT INTO {OWED}(key, cited) VALUES ({row}.path, 0) {skip}"
        )
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_{event.lower()} AFTER {event} ON store_binaries "
            f"BEGIN INSERT INTO {OWED}(key) VALUES ('{BINARY_KEY}' || {row}.path) {skip}"
        )
    # A new or removed body link changes which pages a binary claims. Look up only existing binary names.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "NEW")):
        body_link = "OLD.body_link OR NEW.body_link" if event == "UPDATE" else f"{row}.body_link"
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_link_{event.lower()} "
            f"AFTER {event} ON graph_dependencies WHEN {body_link} BEGIN INSERT INTO {OWED}(key) "
            "SELECT i.key FROM sensitivity_names n JOIN sensitivity_items i ON i.item_id = n.item_id "
            f"WHERE n.lookup_key = {row}.lookup_key AND i.key >= '{BINARY_KEY}' AND i.key < '{BINARY_KEY[:-1]}0' {skip}"
        )
    # Replacing bytes at the same path changes the content proof even when none of the claims moves.
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS sensitivity_owed_binary_update AFTER UPDATE OF sha256 ON store_binaries "
        f"WHEN OLD.sha256 != NEW.sha256 BEGIN INSERT INTO {OWED}(key) VALUES ('{BINARY_KEY}' || NEW.path) {skip}"
    )
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'item_rows'").fetchone():
        # A new row, a row version, a floor reprojection or a moved view owes the row. The debt is marked `cited`
        # when a stored edge already names the row, so the request overlay withholds its citers.
        has_citers = _row_has_citers("NEW.row_id")
        merge_debt = "ON CONFLICT(key) DO UPDATE SET cited = MAX(cited, excluded.cited); END"
        owe_row = f"BEGIN INSERT INTO {OWED}(key, cited) VALUES ('{ROW_KEY}' || NEW.row_id, {has_citers}) {merge_debt}"
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_row_insert AFTER INSERT ON item_rows {owe_row}")
        # Only a column that `derive_rows` reads owes an update, and only when its value changes: a revision rewrites
        # every row's metadata, and owing a row for an equal value would make a large collection wait on each one.
        # `values_json` and `encoding` are left out: a row version fixes its payload, every payload edit writes a new
        # version, and a storage migration that rewrites them refuses when the payload it reads back differs.
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS sensitivity_owed_row_update AFTER UPDATE OF {', '.join(_ROW_INPUTS)} "
            f"ON item_rows WHEN {' OR '.join(f'NEW.{column} IS NOT OLD.{column}' for column in _ROW_INPUTS)} {owe_row}"
        )
        # A binding made after a row's proof owes the row again, so no check reads its lineage without its Sources.
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS sensitivity_owed_row_source AFTER INSERT ON version_source_bindings "
            f"BEGIN INSERT INTO {OWED}(key, cited) SELECT '{ROW_KEY}' || r.row_id, {has_citers} FROM item_rows r "
            f"WHERE r.row_id = NEW.row_id AND r.row_version = NEW.row_version {merge_debt}"
        )


_ALL_TABLES = (*TABLES, OWED, RETIRED, REMOVALS, RETIRED_UNKNOWN, ASSESSMENTS)


def owner_tables_present(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN "
        f"({', '.join('?' for _ in _ALL_TABLES)})",
        _ALL_TABLES,
    ).fetchone()[0] == len(_ALL_TABLES)


# ---------------------------------------------------------------------------------------------- claims and names


def ref_key(value: object) -> str | None:
    """The lookup key of a canonical page or row ref, else None."""
    from ..collection_store import reference_index

    match = reference_index.link_match(str(value or "").strip())
    return None if match is None else REF_KEY + match


def claim_keys(value: object) -> frozenset[str]:
    """The lookup keys of one claimed target, as an author wrote it: a ref, a path or a title.

    A ref names its page before any fragment, by the rule that admits a `sources` value
    (`vault.split_wikilink_target`), so a citation of a unit or an anchor names the page that holds it.
    A path or a title gives the dependency index's keys and those that Obsidian's rule compares (`_link_keys`).
    A full path gives no key of its part below the managed root, which other items answer to by a trailing path.
    Without that key no citation is lost: an item answers to its own full path, also after it moves or goes.
    """
    from .. import epistemic_graph, vault

    text = str(value or "").strip()
    if not text:
        return frozenset()
    page, _anchor = vault.split_wikilink_target(text)
    # The whole text counts as well: a row key may hold a `#`, and a ref that spells such a key names that row.
    keys = {key for key in (ref_key(page), ref_key(text)) if key is not None}
    if keys:
        return frozenset(keys)
    keys = epistemic_graph.dependency_lookup_keys(text) | _link_keys(page)
    return frozenset({key for key in keys if _full_path(key)} if _full_path(_link_key(page)) else keys)


def _full_path(text: str) -> bool:
    """Whether a path or a lookup key starts with the folder that is the managed root. In a vault whose managed root is
    the vault root, no text shows whether it is a full path, so the answer is no."""
    from .. import held_fs, kbdir

    if kbdir.bound().layout is kbdir.Layout.ROOT:
        return False
    return kbdir.managed_split(text, key=held_fs.vault_name_key) is not None


def _link_key(text: str) -> str:
    """The key of a link's page part or of a stored path, as `obsidian_links.IndexResolver` compares the two."""
    from .. import held_fs, obsidian_links

    return held_fs.vault_name_key(obsidian_links.without_suffix(text.strip().strip("/")))


def _link_keys(page: str) -> set[str]:
    """`_link_key` of a link's page part, also without a second `.md`, which the reader takes off as well
    (`vault.normalize_wikilink`)."""
    from .. import obsidian_links

    return {_link_key(page), _link_key(obsidian_links.without_suffix(page))} - {""}


def _trailing(key: str) -> set[str]:
    """`key` and every shorter trailing path of it, cut at a folder boundary."""
    parts = key.split("/")
    return {"/".join(parts[start:]) for start in range(len(parts))}


#: An item's claims: each `(lookup key, reverse)` with the target, as its author wrote it, that gave the key.
Claims = dict[tuple[str, int], str]


def _claim(claims: Claims, target: str, *, reverse: bool = False, both: bool = False) -> None:
    """Add the claims on `target`: reverse ones put the claim on the other item, and `both` claims both ways."""
    for key in claim_keys(target):
        claims.setdefault((key, int(reverse)), str(target))
        if both:
            claims.setdefault((key, int(not reverse)), str(target))


#: The version of the rule that matches a claim to an item: the item's names (`page_names`) and the claim's keys
#: (`claim_keys`). The store records it in `NAME_PROOF`, so a release that changes the rule gives every item its names.
#: 2: an item answers to every trailing path of its path, and a claim by a full path names that path alone.
#: 3: a page without graph rows states the relations and the links of its text and answers to the identity in it
#: (`_derive_page`), and a row of a summary names the pages that show its own collection alone (`_shown_claims`).
NAME_RULE = 3


def _path_names(path: str) -> set[str]:
    """Every lookup key that names the file at `path`: the dependency index's keys, and each trailing path of it.

    A reader resolves a link that gives a trailing path (`vault.normalize_wikilink`, its last step). A trailing path
    that several items share names each of them here, where a reader resolves it to none: a citation in doubt takes the
    classes of all. The names carry the rule, not the claims, so an item that comes, moves or goes derives no citer
    again.
    """
    from .. import epistemic_graph, obsidian_links, vault

    # The dependency index also keys a decomposed link by its title key, which folds fewer letters than a path key.
    spelled = {_link_key(path), vault.title_key(obsidian_links.without_suffix(path))}
    return set(epistemic_graph.dependency_keys_for_page(path, None)).union(*map(_trailing, spelled))


def page_names(path: str, title: str | None, identity: str | None, priors: Iterable[str]) -> set[str]:
    """Every lookup key the page answers to: its path keys (`_path_names`), its title key and identity, and the path
    keys of each path it had before."""
    from .. import memory_refs, vault

    names = _path_names(path)
    if title:
        names.add(vault.title_key(title))
    if identity:
        key = ref_key(memory_refs.memory_ref(identity))
        if key is not None:
            names.add(key)
    for prior in priors:
        names |= _path_names(prior)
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
        """The claim-rules digest (design D7): the inheriting relations, their aliases and the bound fields."""
        definitions = (*self.registry.core.values(), *self.registry.extensions.values())
        relations = sorted(
            (item.key, item.direction) for item in definitions if self.inherits(item.key)
        )
        fields = sorted(
            (name, binding.relation, binding.direction)
            for name, binding in self.registry.frontmatter_fields().items() if self.inherits(binding.relation)
        )
        aliases = sorted((alias, key) for alias, key in self.registry.aliases.items() if self.inherits(key))
        return hashlib.sha256(json.dumps([relations, aliases, fields]).encode()).hexdigest()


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
    return _stored_relation_claims(conn, rules, (path,))[path]


def _stored_relation_claims(conn: sqlite3.Connection, rules: ClaimRules, paths: Iterable[str]) -> dict[str, Claims]:
    """`stored_relation_claims` of each page in `paths`, in statements whose number does not grow with them."""
    from .. import epistemic_graph
    from ..governance import trusted_views

    found: dict[str, Claims] = {path: {} for path in paths}
    wanted = json.dumps(sorted(found))
    own_keys = {path: epistemic_graph.page_file_key(path) for path in found}
    # The request overlay reads these on a guarded snapshot, which only its trusted views may read.
    edges = trusted_views.source(conn, "graph_edges")
    # The metadata, not the `raw_target` column: a store before the owner pass lacks the column, which copies it.
    for path, src_key, dst_key, relation, raw_relation, raw_target, dst_page_key in conn.execute(
        "SELECT source_path, src_key, dst_key, relation_type, raw_relation, json_extract(metadata, '$.raw_target'), "
        f"dst_page_key FROM {edges} WHERE source_path IN (SELECT value FROM json_each(?)) AND origin != 'frontmatter'",
        (wanted,),
    ):
        named = relation or raw_relation
        if not rules.inherits(named):
            continue
        own_key = own_keys[path]
        if not raw_target and dst_page_key == own_key:
            # An edge into the page with no authored target is its own structure, such as a semantic block
            # derived from it: no claim on another item.
            continue
        reverse = dst_key == own_key and src_key != own_key
        _claim(found[path], raw_target or dst_page_key, reverse=reverse, both=rules.symmetric(named))
    has_units = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_relationships'"
    ).fetchone()
    if has_units:
        units = trusted_views.source(conn, "store_unit_ids")
        for path, relation, target in conn.execute(
            f"SELECT src.parent_path, r.relation_type, COALESCE(dst.parent_path, r.target_page_path) FROM {units} src "
            f"JOIN {trusted_views.source(conn, 'store_relationships')} r "
            "ON r.source_unit_id = src.id AND r.retired_revision IS NULL "
            f"LEFT JOIN {units} dst ON dst.id = r.target_unit_id "
            "WHERE src.parent_path IN (SELECT value FROM json_each(?))",
            (wanted,),
        ):
            if target and rules.inherits(relation):
                _claim(found[path], target, both=rules.symmetric(relation))
    return found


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
    """What one transaction changed: the items whose classes moved, each of which moves a stamp."""

    tx: sqlite3.Connection
    #: Items whose effective classes changed in this transaction.
    changed: set[int] = field(default_factory=set)
    #: The pages in the trash whose placement could not be read just now (`UNTOLD`).
    untold: set[str] = field(default_factory=set)
    #: How far the store followed today's naming rule before this batch wrote (`NAME_PROOF`). `_finish` writes it back.
    named: str | None = field(init=False)

    def __post_init__(self) -> None:
        self.named = _name_progress(self.tx)


def _name_rule_triggers() -> list[tuple[str, str]]:
    """The name and event of each trigger that deletes `NAME_PROOF`.

    An item takes its names and claims together with its `content`. A release that deletes an item before it derived
    it writes only a retired name or a pending removal, from its own rule. One that removes an item without a class
    writes neither, and the item's file can still be there: an earlier release reads only what the store owns.
    """
    return [
        ("sensitivity_name_rule_item", "UPDATE OF content ON sensitivity_items"),
        ("sensitivity_name_rule_retired", f"INSERT ON {RETIRED}"),
        ("sensitivity_name_rule_removal", f"INSERT ON {REMOVALS}"),
        ("sensitivity_name_rule_gone", "DELETE ON sensitivity_items"),
    ]


def _name_progress(conn: sqlite3.Connection) -> str | None:
    """The value of `NAME_PROOF`, or None when the store says nothing about today's rule.

    The key alone proves nothing: a store that lost a trigger with its table, or a copy without it, may keep the key
    while an earlier release writes.
    """
    triggers = [name for name, _event in _name_rule_triggers()]
    row = conn.execute(
        "SELECT value FROM store_meta WHERE key = ? AND json_extract(value, '$[0]') = ? AND (SELECT COUNT(*) "
        f"FROM sqlite_master WHERE type = 'trigger' AND name IN ({', '.join('?' for _ in triggers)})) = ?",
        (NAME_PROOF, NAME_RULE, *triggers, len(triggers)),
    ).fetchone()
    return None if row is None else row[0]


def _name_position(conn: sqlite3.Connection) -> tuple[int, Any] | None:
    """The next step of the naming pass and the last key that this step read, or None when the pass has ended."""
    progress = _name_progress(conn)
    step, after = json.loads(progress)[1:] if progress is not None else (0, None)
    return None if step == len(_NAME_STEPS) else (step, after)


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
    for cls in classes:
        _spread(batch, cls, {item})


def _spread(batch: _Batch, cls: str, seeds: set[int]) -> None:
    """Start at a newly classified item or at all the direct citers of a removed name."""
    if not seeds:
        return
    # One row of JSON, and not one row for each citer: each step of a statement gives the interpreter away, and a busy
    # reader would keep it from a save that holds the vault boundary.
    lacking = batch.tx.execute(
        "WITH RECURSIVE up(id) AS (SELECT value FROM json_each(?1) UNION SELECT e.citer FROM sensitivity_edges e "
        "JOIN up ON e.target = up.id WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support s "
        "WHERE s.item_id = e.citer AND s.class = ?2)) "
        "SELECT json_group_array(id) FROM up WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support s "
        "WHERE s.item_id = up.id AND s.class = ?2)",
        (json.dumps(sorted(seeds)), cls),
    ).fetchone()[0]
    gained = json.loads(lacking)
    if gained:
        batch.tx.execute(
            f"INSERT INTO sensitivity_support(item_id, class, basis) SELECT value, ?2, '{CITED}' FROM json_each(?1)",
            (lacking, cls),
        )
        batch.changed.update(gained)


def _take(batch: _Batch, items: Iterable[int], classes: Iterable[str]) -> None:
    """Give each of `items` each of `classes` that it lacks, as a cited class, and pass those on to its citers.

    One statement finds what the items lack and one walk per class passes it on, so the statements grow with the
    classes and never with the items.
    """
    wanted = sorted(set(classes))
    if not wanted:
        return
    _give(batch, batch.tx.execute(
        "SELECT i.value, c.value FROM json_each(?1) i, json_each(?2) c WHERE NOT EXISTS "
        "(SELECT 1 FROM sensitivity_support s WHERE s.item_id = i.value AND s.class = c.value)",
        (json.dumps(sorted(set(items))), json.dumps(wanted)),
    ))


#: Edges as `(citer, target, stater, lookup_key)` rows, from a JSON array of such arrays.
_EDGES = ("SELECT j.value->>0 AS citer, j.value->>1 AS target, j.value->>2 AS stater, j.value->>3 AS lookup_key "
          "FROM json_each(?) j")


def _cite(batch: _Batch, edges: Iterable[tuple[int, int, int, str]]) -> None:
    """Add each edge `(citer, target, stater, lookup_key)` and give each citer, and its citers, its target's classes.

    One insert adds the edges and one walk per class passes the classes on, so the statements grow with the classes
    of the targets and never with the edges. An item never cites itself, so its edge to itself is dropped.
    """
    tx = batch.tx
    found = sorted({edge for edge in edges if edge[0] != edge[1]})
    if not found:
        return
    wanted = json.dumps(found)
    tx.execute(f"INSERT OR IGNORE INTO sensitivity_edges(citer, target, stater, lookup_key) {_EDGES}", (wanted,))
    _give(batch, tx.execute(
        f"SELECT DISTINCT e.citer, s.class FROM ({_EDGES}) e JOIN sensitivity_support s ON s.item_id = e.target "
        "WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support h WHERE h.item_id = e.citer AND h.class = s.class)",
        (wanted,),
    ))


def _give(batch: _Batch, lacking: Iterable[tuple[int, str]]) -> None:
    """Give each item the class it lacks, as a cited class, in one walk per class (`_spread`)."""
    by_class: dict[str, set[int]] = {}
    for item, cls in lacking:
        by_class.setdefault(cls, set()).add(item)
    for cls in sorted(by_class):
        _spread(batch, cls, by_class[cls])


def _retired_seeds(conn: sqlite3.Connection, *, removals: bool = True) -> set[int] | None:
    """A retired class that waits to spread, or with `removals` a pending removal, withholds the existing citers of
    its names, which its settled names will protect."""
    waiting = (
        f" UNION SELECT j.value->>0, j.value->>1 FROM {REMOVALS} m, json_each(m.inputs, '$.names') j "
        "WHERE m.inputs IS NOT NULL"
    ) if removals else ""
    pending = conn.execute(
        f"SELECT lookup_key, reverse FROM {RETIRED} WHERE pending = 1{waiting} LIMIT ?", (OVERLAY_ITEMS + 1,),
    ).fetchall()
    if len(pending) > OVERLAY_ITEMS:
        return None
    if not pending:
        return set()
    # Limit matches before deduplication. Many names can point to the same set of citers.
    matches = _retired_targets(conn, pending).fetchmany(OVERLAY_ITEMS + 1)
    return None if len(matches) > OVERLAY_ITEMS else {item for (item,) in matches}


def _retired_targets(conn: sqlite3.Connection, names: list[tuple[str, int]]) -> sqlite3.Cursor:
    return conn.execute(
        "SELECT c.stater FROM json_each(?1) j CROSS JOIN sensitivity_claims c "
        "ON c.lookup_key = j.value->>0 AND c.reverse = 0 WHERE j.value->>1 = 0 "
        "UNION ALL SELECT n.item_id FROM json_each(?1) j CROSS JOIN sensitivity_names n "
        "ON n.lookup_key = j.value->>0 WHERE j.value->>1 = 1",
        (json.dumps(sorted(set(names))),),
    )


def _spread_removals(tx: sqlite3.Connection, budget: int) -> int:
    """Propagate each class in one walk, outside the deletion's vault boundary."""
    rows = tx.execute(
        f"SELECT lookup_key, reverse, name_id, class FROM {RETIRED} WHERE pending = 1 LIMIT ?", (budget,),
    ).fetchall()
    if not rows:
        return 0
    batch = _Batch(tx)
    for cls in {row[3] for row in rows}:
        names = [(key, reverse) for key, reverse, _, held in rows if held == cls]
        _spread(batch, cls, {item for (item,) in _retired_targets(tx, names)})
    tx.executemany(
        f"UPDATE {RETIRED} SET pending = 0 WHERE lookup_key = ? AND reverse = ? AND name_id = ? AND class = ?", rows,
    )
    _finish(batch)
    return len(rows)


def _retired_classes(tx: sqlite3.Connection, keys: Iterable[str], *, claims: bool = False) -> set[str]:
    """The classes retired under `keys`: as names that a claim on them takes, or with `claims`, as retired claims that
    an item answering to them takes."""
    return {
        row[0] for row in tx.execute(
            f"SELECT DISTINCT class FROM {RETIRED} WHERE lookup_key IN (SELECT value FROM json_each(?)) AND reverse = ?",
            (json.dumps(sorted(keys)), int(claims)),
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
    _add_names(batch, item, names - held.keys())


def _add_names(batch: _Batch, item: int, names: set[str]) -> None:
    """Give the item names that it lacks, and give each claim that waited for one of them its edge and its classes."""
    tx = batch.tx
    new = sorted(names)
    if not new:
        return
    tx.executemany("INSERT INTO sensitivity_names(lookup_key, item_id) VALUES (?, ?)", [(key, item) for key in new])
    _answer(batch, [(key, item) for key in new])


def _answer(batch: _Batch, names: list[tuple[str, int]]) -> None:
    """Resolve what already waits for each name that an item just took, as `(lookup key, item)` pairs."""
    tx, wanted = batch.tx, json.dumps(names)
    # A removed item's reverse claim on the name names this item too, so it takes the classes retired with that claim.
    _give(batch, tx.execute(
        f"SELECT DISTINCT j.value->>1, r.class FROM json_each(?) j CROSS JOIN {RETIRED} r "
        "ON r.lookup_key = j.value->>0 AND r.reverse = 1 WHERE NOT EXISTS "
        "(SELECT 1 FROM sensitivity_support h WHERE h.item_id = j.value->>1 AND h.class = r.class)",
        (wanted,),
    ))
    # Claims that other items stated before this item took the name now resolve to it as well.
    _cite_waiting(batch, names)


def _cite_waiting(batch: _Batch, names: Iterable[tuple[str, int]], limit: int = -1) -> bool:
    """Give at most `limit` of the claims on `names`, each a `(lookup key, item)` pair, that have no edge with the item
    yet that edge and its classes; whether there was one."""
    waiting = batch.tx.execute(
        "WITH named(key, item) AS MATERIALIZED (SELECT value->>0, value->>1 FROM json_each(?1)) "
        "SELECT c.stater, c.lookup_key, c.reverse, n.item FROM named n CROSS JOIN sensitivity_claims c "
        "ON c.lookup_key = n.key WHERE c.stater <> n.item AND NOT EXISTS (SELECT 1 FROM sensitivity_edges e "
        "WHERE e.citer = iif(c.reverse, n.item, c.stater) AND e.target = iif(c.reverse, c.stater, n.item) "
        "AND e.stater = c.stater AND e.lookup_key = c.lookup_key) LIMIT ?2",
        (json.dumps(sorted(names)), limit),
    ).fetchall()
    _cite(batch, [
        (item, stater, stater, key) if reverse else (stater, item, stater, key) for stater, key, reverse, item in waiting
    ])
    return bool(waiting)


def _set_claims(batch: _Batch, item: int, claims: Claims) -> None:
    tx = batch.tx
    held = {(row[0], row[1]) for row in tx.execute(
        "SELECT lookup_key, reverse FROM sensitivity_claims WHERE stater = ?", (item,),
    )}
    _owe_linked_files(tx, (key for key, _ in held ^ claims.keys()))
    _drop_claims(batch, item, held - claims.keys())
    _add_claims(batch, item, {claim: target for claim, target in claims.items() if claim not in held})


def _drop_claims(batch: _Batch, item: int, dropped: Collection[tuple[str, int]]) -> None:
    """Take claims off the item, each with its edges, and check later the classes that they brought."""
    tx = batch.tx
    for key, reverse in dropped:
        tx.execute("DELETE FROM sensitivity_claims WHERE stater = ? AND lookup_key = ? AND reverse = ?",
                   (item, key, reverse))
        if reverse:
            _drop_edges(batch, "stater = ?1 AND lookup_key = ?2 AND target = ?1", (item, key))
        else:
            _drop_edges(batch, "stater = ?1 AND lookup_key = ?2 AND citer = ?1", (item, key))
    lost_retired = {key for key, reverse in dropped if not reverse}
    if lost_retired:
        _recheck_later(tx, [(item, cls) for cls in _retired_classes(tx, lost_retired)])


def _owe_linked_files(tx: sqlite3.Connection, keys: Iterable[str]) -> None:
    """Owe each binary that the text of a page without graph rows began or ceased to name, of the claim keys `keys`.
    The triggers on `graph_dependencies` do it for every other page (`create_schema`)."""
    named = [key.removeprefix(TEXT_KEY) for key in keys if key.startswith(TEXT_KEY) and key != TEXT_KEY]
    if named:
        tx.execute(
            f"INSERT INTO {OWED}(key) SELECT i.key FROM json_each(?) j CROSS JOIN sensitivity_names n "
            "ON n.lookup_key = j.value JOIN sensitivity_items i ON i.item_id = n.item_id "
            f"WHERE i.key >= '{BINARY_KEY}' AND i.key < '{BINARY_KEY[:-1]}0' ON CONFLICT(key) DO NOTHING",
            (json.dumps(named),),
        )


def _add_claims(batch: _Batch, item: int, added: Claims) -> None:
    """Give the item claims that it lacks, each with its edges and the classes that it brings."""
    tx = batch.tx
    if not added:
        return
    tx.executemany(
        "INSERT INTO sensitivity_claims(stater, lookup_key, reverse, target) VALUES (?, ?, ?, ?)",
        [(item, key, reverse, target) for (key, reverse), target in added.items()],
    )
    _cite(batch, [
        (other, item, item, key) if reverse else (item, other, item, key)
        for key, reverse, other in tx.execute(
            "SELECT n.lookup_key, json_extract(j.value, '$[1]'), n.item_id FROM json_each(?) j "
            "CROSS JOIN sensitivity_names n ON n.lookup_key = json_extract(j.value, '$[0]')",
            (json.dumps(sorted(added)),),
        ).fetchall()
    ])
    _take(batch, (item,), _retired_classes(tx, [key for key, reverse in added if not reverse]))


def _retire(
    tx: sqlite3.Connection, key: str, classes: set[str], names: str, source: int | str,
    *, pending: bool = False, label: str | None = None, inherited: bool = False,
) -> None:
    """Keep classes by exact name and direction. An early deletion also owes propagation to existing citers."""
    known = classes - {sensitivity_classes.UNKNOWN}
    if known:
        tx.execute(
            f"INSERT OR IGNORE INTO {RETIRED}(lookup_key, reverse, class, pending) "
            f"SELECT n.lookup_key, n.reverse, c.value, ?3 FROM ({names}) n, json_each(?2) c",
            (source, json.dumps(sorted(known)), int(pending)),
        )
    if sensitivity_classes.UNKNOWN in classes:
        # Even the same path can be removed twice. Each exact spelling and direction needs its own assessment.
        removal = uuid.uuid4().hex
        tx.execute(
            f"INSERT INTO {RETIRED_UNKNOWN}(lookup_key, reverse, removal_id, name_id) "
            f"SELECT lookup_key, reverse, ?2, lower(hex(randomblob(16))) FROM ({names})",
            (source, removal),
        )
        # Derive the group from the names actually retained. An item without names needs no review.
        tx.execute(
            f"INSERT INTO {REMOVALS}(removal_id, item, label, inherited, unresolved) "
            f"SELECT ?1, ?2, ?3, ?4, COUNT(*) FROM {RETIRED_UNKNOWN} WHERE removal_id=?1 HAVING COUNT(*) > 0",
            (removal, item_label(tx, key), label, inherited),
        )
        tx.execute(
            f"INSERT INTO {RETIRED}(lookup_key, reverse, class, name_id, pending) "
            f"SELECT lookup_key, reverse, ?, name_id, ? FROM {RETIRED_UNKNOWN} WHERE removal_id = ?",
            (sensitivity_classes.UNKNOWN, int(pending), removal),
        )


def keep_deleted_inputs(tx: sqlite3.Connection, root: Path, paths: Iterable[str], *, saving: bool = False) -> None:
    """Keep each deleted page's protection before the delete loses the only copy of its inputs (design D3).

    The classes that the page holds now retire at once. So do the classes that its claims bring, when stored lineage
    is final (`_resolvable`) and no other save waits in the derivation queue. `saving` says that the same change also
    saves a page; its save joins the queue only after this call, so it counts as waiting. Otherwise a pending removal keeps the
    page's names, claim keys and known classes, no body, and the store thread resolves it once what it claims is
    final (`_plan_removals`). The delete builds no request overlay.
    """
    from . import derivation

    deleting = list(paths)
    wanted = json.dumps(deleting)
    ready = owner_tables_present(tx)
    if not ready:
        # The first owner pass may yield to a deletion. Its derived tables still belong to that pass.
        create_outside_tables(tx)
    with _owner_lineage_inputs(root):
        rules = claim_rules(root)
        held = frozenset(sensitivity_classes.held_keys(root))
    # One deletion reads its own pending save from its bytes. Several may claim each other, so a pending save of any
    # of them leaves the claims to the store thread.
    exact = ready and not saving and _resolvable(tx, rules.digest()) and not derivation.queued(
        tx, deleting if len(deleting) == 1 else (),
    )
    # A body is read only where the stored proof cannot answer, so a settled batch delete loads no page bytes.
    rows = tx.execute(
        "SELECT p.path, i.item_id, i.retired, CASE WHEN ?2 AND i.retired = 0 AND i.content IS p.sha256 THEN NULL "
        "ELSE p.body END FROM json_each(?1) j CROSS JOIN store_pages p ON p.path = j.value "
        "LEFT JOIN sensitivity_items i ON i.key = p.path",
        (wanted, exact),
    ) if ready else tx.execute(
        "SELECT p.path, NULL, 0, p.body FROM json_each(?) j CROSS JOIN store_pages p ON p.path = j.value", (wanted,),
    )
    stored: dict[str, Claims] | None = None
    batch = _Batch(tx)
    for path, item, retired, body in rows:
        live = item is not None and not retired
        if body is None:
            _retire_stored(tx, path, item)  # every input is derived, so the stored classes are the page's classes
            continue
        if stored is None:
            stored = _stored_relation_claims(tx, rules, deleting)
        parsed = _overlay_parse(path, bytes(body))
        names, own, _ = _stated(tx, root, held, {path: parsed})[path]
        claims = {**_authored_claims(path, parsed, rules), **stored[path]}
        keys = {(name, 0) for name in names} | {(key, 1) for key, reverse in claims if reverse}
        forward = {key for key, reverse in claims if not reverse}
        label = own_classes(parsed.frontmatter, held)
        known = own | _retired_classes(tx, names, claims=True)
        if live:
            known |= _classes(tx, item)
            keys.update(tx.execute(_REMOVED_NAMES, (item,)))
            forward.update(row[0] for row in tx.execute(
                "SELECT lookup_key FROM sensitivity_claims WHERE stater = ? AND reverse = 0", (item,),
            ))
        names_json = json.dumps(sorted(keys))
        if known:
            _retire(tx, path, known, _NAMED, names_json, pending=True,
                    label=_unreadable_label(parsed.frontmatter, label),
                    inherited=sensitivity_classes.UNKNOWN not in own)
        if exact:
            gained = _claimed_classes(tx, forward, {name for name, reverse in keys if not reverse}) - known
            if gained:
                _retire(tx, path, gained, _NAMED, names_json, pending=True, inherited=True)
        else:
            tx.execute(
                f"INSERT INTO {REMOVALS}(removal_id, item, inherited, unresolved, inputs) VALUES (?, ?, 0, 0, ?)",
                (uuid.uuid4().hex, path, json.dumps(
                    {"names": sorted(keys), "claims": sorted(forward), "classes": sorted(known)},
                )),
            )
    if ready:
        tx.execute("UPDATE sensitivity_items SET retired = 1 WHERE key IN (SELECT value FROM json_each(?))", (wanted,))
    _finish(batch)


#: The names of a removal, from its JSON list of [lookup key, reverse] pairs.
_NAMED = "SELECT value->>0 AS lookup_key, value->>1 AS reverse FROM json_each(?1)"


class CarryUnsettled(RuntimeError):
    """Stored lineage is not final, so nobody can say which classes a removed item gives to what stays."""


def _claimants_stay(
    source: sqlite3.Connection, key: str, removed: Collection[str], rewritten: Mapping[str, str],
) -> bool:
    """Whether an item that stays still refers to a removed one by `key`. A page that the carry rewrites counts only
    when its new text still holds what its author wrote, so an edit that frees the item also ends its name here. An
    original never counts: its claim is derived from the page that links to it, so it ends with the removed page."""
    for stater, target in source.execute(
        "SELECT i.key, c.target FROM sensitivity_claims c JOIN sensitivity_items i ON i.item_id = c.stater "
        "WHERE c.lookup_key = ? AND c.reverse = 0", (key,),
    ):
        if stater in removed or stater.startswith(BINARY_KEY):
            continue
        text = rewritten.get(stater)
        if text is None or (target or key.rpartition(":")[2]).casefold() in text:
            return True
    return False


class CarriedClasses(NamedTuple):
    """The classes that one removed page or file gives to what still refers to it, and the names it is referred to by."""

    path: str
    classes: frozenset[str]
    #: Each `(lookup key, reverse)`.
    names: tuple[tuple[str, int], ...]
    #: Whether the item held the unknown marker only through an item that it cited.
    inherited: bool


def classes_to_carry(
    source: sqlite3.Connection, root: Path, paths: Iterable[str], rewritten: Mapping[str, bytes],
) -> list[CarriedClasses]:
    """What the store at `source` must keep of the pages and files at `paths`, which a carry leaves out.

    As `_retire_stored` does, it keeps an item's classes under its names, but only under those by which something that
    stays refers to it, because those are readable there anyway (OpenSpec remove-item-from-cloud-cell). `rewritten`
    holds the new bytes of pages that stay. Stored lineage must be final (`CarryUnsettled`).
    """
    from . import derivation

    if not owner_tables_present(source):
        raise CarryUnsettled("the store has not derived which sensitivity class each page carries")
    with _owner_lineage_inputs(root):
        digest = claim_rules(root).digest()
    if (not _resolvable(source, digest) or derivation.queued(source)
            or source.execute("SELECT EXISTS(SELECT 1 FROM sensitivity_work)").fetchone()[0]):
        raise CarryUnsettled("the store still derives which sensitivity class each page carries")
    going = list(paths)
    removed = {key for path in going for key in (path, BINARY_KEY + path)}
    texts = {path: body.decode("utf-8", "replace").casefold() for path, body in rewritten.items()}
    kept = []
    for path, key in ((path, key) for path in going for key in (path, BINARY_KEY + path)):
        row = source.execute("SELECT item_id FROM sensitivity_items WHERE key = ? AND retired = 0", (key,)).fetchone()
        classes = _classes(source, row[0]) if row is not None else set()
        if not classes:
            continue
        names = []
        for name, reverse in source.execute(_REMOVED_NAMES, (row[0],)).fetchall():
            # A reverse claim of the removed item names the item that takes its classes, so that name is not its own.
            named = reverse and any(other not in removed for (other,) in source.execute(
                "SELECT i.key FROM sensitivity_names n JOIN sensitivity_items i ON i.item_id = n.item_id "
                "WHERE n.lookup_key = ?", (name,),
            ))
            if named or not reverse and _claimants_stay(source, name, removed, texts):
                names.append((name, reverse))
        if names:
            inherited = not source.execute(
                f"SELECT EXISTS(SELECT 1 FROM sensitivity_support WHERE item_id = ? AND class = ? AND basis = '{OWN}')",
                (row[0], sensitivity_classes.UNKNOWN),
            ).fetchone()[0]
            kept.append(CarriedClasses(path, frozenset(classes), tuple(sorted(names)), inherited))
    return kept


def keep_carried_classes(
    tx: sqlite3.Connection, kept: Iterable[CarriedClasses], stand_in: Callable[[str], str],
) -> None:
    """Write what `classes_to_carry` found into the new store, whose items all derive afresh, so nothing stays pending.

    An item whose class could not be read stands as `stand_in(path)`, without its path and its label.
    """
    for each in kept:
        _retire(tx, stand_in(each.path), set(each.classes), _NAMED, json.dumps(each.names), inherited=each.inherited)


def _final(conn: sqlite3.Connection, digest: str) -> bool:
    """Whether stored lineage is final apart from pending removals: no debt row, no retired class that waits to reach
    the citers of its name, and every page derived under the claim rules of `digest`. The caller checks the
    derivation queue."""
    return unsettled(conn, digest) is None and not conn.execute(
        f"SELECT EXISTS(SELECT 1 FROM {OWED}) OR EXISTS(SELECT 1 FROM {RETIRED} WHERE pending = 1)",
    ).fetchone()[0]


def _resolvable(conn: sqlite3.Connection, digest: str) -> bool:
    """Whether stored lineage is final, so a delete can resolve its claims at once: `_final`, and no pending removal,
    whose classes have yet to reach what claims its names. The caller checks the derivation queue."""
    return _final(conn, digest) and not _removals_waiting(conn)


def _claimed_classes(tx: sqlite3.Connection, claims: Iterable[str], names: Iterable[str]) -> set[str]:
    """The classes that a removed page's claims bring: of the items and retired names that its forward claims name,
    and of the items whose reverse claims, live or retired, name the page."""
    return {row[0] for row in tx.execute(
        "SELECT s.class FROM json_each(?1) j CROSS JOIN sensitivity_names n ON n.lookup_key = j.value "
        "JOIN sensitivity_support s ON s.item_id = n.item_id "
        f"UNION SELECT r.class FROM json_each(?1) j CROSS JOIN {RETIRED} r ON r.lookup_key = j.value AND r.reverse = 0 "
        "UNION SELECT s.class FROM json_each(?2) j CROSS JOIN sensitivity_claims c "
        "ON c.lookup_key = j.value AND c.reverse = 1 JOIN sensitivity_support s ON s.item_id = c.stater "
        f"UNION SELECT r.class FROM json_each(?2) j CROSS JOIN {RETIRED} r ON r.lookup_key = j.value AND r.reverse = 1",
        (json.dumps(sorted(claims)), json.dumps(sorted(names))),
    )}


@dataclass(frozen=True, slots=True)
class _Removal:
    """A pending removal: the removed item as the owner reads it, its names as `(lookup key, reverse)` pairs (a
    reverse pair is a name that its reverse claim named), its forward claim keys and the classes it retired at once.
    A binary's owners are read afresh when it resolves, so `binary` keeps its path."""

    removal_id: str
    item: str
    names: tuple[tuple[str, int], ...]
    claims: frozenset[str]
    classes: frozenset[str]
    binary: str | None

    @property
    def named(self) -> frozenset[str]:
        return frozenset(key for key, reverse in self.names if not reverse)


def _pending_removals(conn: sqlite3.Connection) -> list[_Removal]:
    found = []
    for removal, item, inputs in conn.execute(
        f"SELECT removal_id, item, inputs FROM {REMOVALS} WHERE inputs IS NOT NULL ORDER BY removal_id",
    ):
        value = json.loads(inputs)
        found.append(_Removal(
            removal, item, tuple(sorted((key, int(reverse)) for key, reverse in value["names"])),
            frozenset(value["claims"]), frozenset(value["classes"]), value.get("binary"),
        ))
    return found


def _removal_claims(conn: sqlite3.Connection, removal: _Removal) -> frozenset[str]:
    """A removal's forward claim keys; a binary's also name the pages that own it now."""
    if removal.binary is None:
        return removal.claims
    return removal.claims | {PATH_KEY + owner for owner in _binary_owners(conn, removal.binary, removal.named)}


@dataclass(slots=True)
class _Plan:
    """The pending removals that one tick resolves, dependencies first, and what each other one waits for."""

    batch: list[_Removal] = field(default_factory=list)
    #: Each removal that cannot resolve yet, by its removed item: the pages and items that it waits for.
    waiting: dict[str, set[str]] = field(default_factory=dict)
    #: Why no removal can be checked on its own: the overlay is over its bound and saves still wait.
    reason: str | None = None


def _whole_queue(conn: sqlite3.Connection, removals: list[_Removal], reason: str, limit: int) -> _Plan:
    """Every removal waits for the whole derivation queue, so each names the queued pages that hold it, at most
    `limit`, for the owner to fix or wait for."""
    from . import derivation

    queued = set(derivation.queued_paths(conn, limit))
    return _Plan(waiting={removal.item: set(queued) for removal in removals}, reason=reason)


def _plan_removals(conn: sqlite3.Connection, root: Path, limit: int) -> _Plan:
    """Which pending removals resolve now, at most `limit` unless a group that depends on itself is larger (design D3).

    A removal resolves once stored lineage is final for what its claims bring. The overlay without the removals
    withholds none of the items that its claims name, and no pending page answers to one of its claim keys or names
    or states a reverse claim on one of its names. Every removal that it depends on resolves in the same pass or
    earlier. A removal depends on another one when it claims that one's names, or when an item that it claims cites
    one of that one's names, transitively. Removals that depend on each other resolve in one pass. While the overlay
    is over its bound, they wait until the derivation queue is empty and stored lineage is final.
    """
    from .. import epistemic_graph
    from . import derivation

    removals = _pending_removals(conn)
    if not removals:
        return _Plan()
    found = _overlay_seeds(conn, root, removals=False)
    reason = found if isinstance(found, str) else None
    if reason is None:
        seeds, _, pending, stated, rules = found
        external = set(_up(conn, seeds, OVERLAY_ITEMS + 1))
        if len(external) > OVERLAY_ITEMS:
            reason = "a recent change reaches more items than one read can check"
    if reason is not None:
        return _whole_queue(conn, removals, reason, limit)
    by_id = {removal.removal_id: removal for removal in removals}
    claims = {removal.removal_id: _removal_claims(conn, removal) for removal in removals}
    waits: dict[str, set[str]] = {removal.removal_id: set() for removal in removals}
    answers: dict[str, set[str]] = {}
    reversed_on: dict[str, set[str]] = {}
    linking: dict[str, set[str]] = {}
    for path, page in pending.items():
        for key in stated[path].names:
            answers.setdefault(key, set()).add(path)
        for key, reverse in _authored_claims(path, page, rules):
            if reverse:
                reversed_on.setdefault(key, set()).add(path)
        for target in page.links:
            for key in epistemic_graph.dependency_lookup_keys(target):
                linking.setdefault(key, set()).add(path)
    for removal in removals:
        waiting = waits[removal.removal_id]
        for key in claims[removal.removal_id] | removal.named:
            waiting |= answers.get(key, set())
        for key in removal.named:
            waiting |= reversed_on.get(key, set())
            if removal.binary is not None:
                waiting |= linking.get(key, set())  # a pending page that embeds the file may be a new owner
    claimed: dict[str, set[int]] = {rid: set() for rid in by_id}
    for rid, item in conn.execute(
        "SELECT p.value->>0, n.item_id FROM json_each(?1) p CROSS JOIN sensitivity_names n ON n.lookup_key = p.value->>1 "
        "UNION SELECT p.value->>0, c.stater FROM json_each(?2) p CROSS JOIN sensitivity_claims c "
        "ON c.lookup_key = p.value->>1 AND c.reverse = 1",
        (json.dumps([[rid, key] for rid, keys in claims.items() for key in sorted(keys)]),
         json.dumps([[removal.removal_id, key] for removal in removals for key in sorted(removal.named)])),
    ):
        claimed[rid].add(item)
    unproven = {item for items in claimed.values() for item in items & external}
    if unproven:
        keys = dict(conn.execute(
            "SELECT item_id, key FROM sensitivity_items WHERE item_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(unproven)),),
        ))
        for rid, items in claimed.items():
            waits[rid].update(item_label(conn, keys[item]) for item in items & unproven)
    named = json.dumps([[removal.removal_id, key, reverse] for removal in removals for key, reverse in removal.names])
    # What cites the removed names, transitively: the items that resolving the removals may give a class. The bound
    # counts distinct items, so many removals that share one small cone still resolve one by one.
    cone = conn.execute(
        "WITH RECURSIVE up(item_id) AS (SELECT c.stater FROM json_each(?1) p "
        "CROSS JOIN sensitivity_claims c ON c.lookup_key = p.value->>1 AND c.reverse = 0 WHERE p.value->>2 = 0 "
        "UNION SELECT n.item_id FROM json_each(?1) p CROSS JOIN sensitivity_names n "
        "ON n.lookup_key = p.value->>1 WHERE p.value->>2 = 1 "
        "UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.item_id LIMIT ?2) "
        "SELECT COUNT(*) FROM up",
        (named, OVERLAY_ITEMS + 1),
    ).fetchone()[0]
    if cone > OVERLAY_ITEMS:
        # Too many citers to order the removals: the whole-queue wait, then every removal in one pass.
        with _owner_lineage_inputs(root):
            digest = claim_rules(root).digest()
        if not derivation.queued(conn) and _final(conn, digest):
            return _Plan(batch=removals)
        return _whole_queue(conn, removals, "more removed names wait for lineage than one read can check", limit)
    # The same cone, tagged with each removal that reaches an item. Only the items that a removal claims are kept.
    # The walk holds at most one row per removal and cone item, and the bound above caps the cone.
    reaching: dict[int, set[str]] = {}
    for rid, item in conn.execute(
        "WITH RECURSIVE up(removal, item_id) AS (SELECT p.value->>0, c.stater FROM json_each(?1) p "
        "CROSS JOIN sensitivity_claims c ON c.lookup_key = p.value->>1 AND c.reverse = 0 WHERE p.value->>2 = 0 "
        "UNION SELECT p.value->>0, n.item_id FROM json_each(?1) p CROSS JOIN sensitivity_names n "
        "ON n.lookup_key = p.value->>1 WHERE p.value->>2 = 1 "
        "UNION SELECT up.removal, e.citer FROM sensitivity_edges e JOIN up ON e.target = up.item_id) "
        "SELECT removal, item_id FROM up WHERE item_id IN (SELECT value FROM json_each(?2))",
        (named, json.dumps(sorted({item for items in claimed.values() for item in items}))),
    ):
        reaching.setdefault(item, set()).add(rid)
    named_by: dict[str, set[str]] = {}
    reversed_by: dict[str, set[str]] = {}
    for removal in removals:
        for key, reverse in removal.names:
            (reversed_by if reverse else named_by).setdefault(key, set()).add(removal.removal_id)
    depends: dict[str, set[str]] = {}
    for rid, removal in by_id.items():
        on = set().union(*(named_by.get(key, ()) for key in claims[rid]),
                         *(reversed_by.get(key, ()) for key in removal.named),
                         *(reaching.get(item, ()) for item in claimed[rid]))
        on.discard(rid)
        depends[rid] = on
    blocked = {rid for rid, waiting in waits.items() if waiting}
    spreading = True
    while spreading:
        spreading = False
        for rid in by_id.keys() - blocked:
            if depends[rid] & blocked:
                waits[rid].update(by_id[other].item for other in depends[rid] & blocked)
                blocked.add(rid)
                spreading = True
    batch: list[_Removal] = []
    for group in _dependencies_first({rid: depends[rid] for rid in by_id.keys() - blocked}):
        if batch and len(batch) + len(group) > limit:
            break
        batch.extend(by_id[rid] for rid in group)
    return _Plan(batch, {by_id[rid].item: waits[rid] for rid in blocked})


def _dependencies_first(graph: Mapping[str, set[str]]) -> list[list[str]]:
    """The groups of nodes that depend on each other (strongly connected components, Tarjan's algorithm), each group
    after every group that it depends on. `graph` maps a node to the nodes it depends on; others are ignored."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    stacked: set[str] = set()
    groups: list[list[str]] = []

    def visit(node: str) -> Iterator[str]:
        index[node] = low[node] = len(index)
        stack.append(node)
        stacked.add(node)
        return iter(sorted(graph[node] & graph.keys()))

    for start in sorted(graph):
        if start in index:
            continue
        work = [(start, visit(start))]
        while work:
            node, edges = work[-1]
            for other in edges:
                if other not in index:
                    work.append((other, visit(other)))
                    break
                if other in stacked:
                    low[node] = min(low[node], index[other])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = stack[stack.index(node):]
                    del stack[len(stack) - len(group):]
                    stacked.difference_update(group)
                    groups.append(sorted(group))
    return groups


def _resolve_removals(tx: sqlite3.Connection, removals: list[_Removal]) -> int:
    """Retire what each removal's claims bring under its names, and spread it to the live citers of those names.

    The pass repeats while one gains a class. Each gain spreads in its round, so a removal that claims a live item
    citing another removal's name reads that item's new class in the next round.
    """
    if not removals:
        return 0
    batch = _Batch(tx)
    claims = {removal.removal_id: _removal_claims(tx, removal) for removal in removals}
    held = {removal.removal_id: set(removal.classes) for removal in removals}
    gaining = True
    while gaining:
        gaining = False
        for removal in removals:
            gained = _claimed_classes(tx, claims[removal.removal_id], removal.named) - held[removal.removal_id]
            if not gained:
                continue
            held[removal.removal_id] |= gained
            # Settled at once (`pending = 0`): this pass spreads the class itself, before the next round reads it.
            _retire(tx, removal.item, gained, _NAMED, json.dumps(removal.names), inherited=True)
            citers = {item for (item,) in _retired_targets(tx, list(removal.names))}
            for cls in gained:
                _spread(batch, cls, citers)
            gaining = True
    tx.executemany(f"DELETE FROM {REMOVALS} WHERE removal_id = ?", [(removal.removal_id,) for removal in removals])
    _finish(batch)
    return len(removals)


def keep_removed_binaries(tx: sqlite3.Connection, root: Path, paths: Iterable[str]) -> None:
    """Keep each removed binary's protection in its delete transaction, as `keep_deleted_inputs` keeps a page's.

    Its stored classes retire at once. So do the classes that its owners give it when stored lineage is final and no
    save waits in the derivation queue. Otherwise a pending removal keeps its names, its owners and its path, and the
    store thread reads its owners afresh once their saves are derived (`_plan_removals`). A rollback keeps both.
    """
    from . import derivation

    removed = list(dict.fromkeys(paths))
    if not removed:
        return
    ready = owner_tables_present(tx)
    if not ready:
        create_outside_tables(tx)  # the first owner pass reads the owners; the removal waits for it
        exact = False
    else:
        with _owner_lineage_inputs(root):
            digest = claim_rules(root).digest()
        exact = _resolvable(tx, digest) and not derivation.queued(tx)
    batch = _Batch(tx)
    for path in removed:
        key = BINARY_KEY + path
        row = tx.execute("SELECT item_id, retired FROM sensitivity_items WHERE key = ?", (key,)).fetchone() if ready else None
        if row is not None and row[1]:
            continue
        names: list[tuple[str, int]] = [(name, 0) for name in sorted(page_names(path, None, None, ()))]
        claims: set[str] = set()
        known: set[str] = set()
        if row is not None:
            names = sorted(tx.execute(_REMOVED_NAMES, (row[0],)).fetchall())
            claims = {key for (key,) in tx.execute(
                "SELECT lookup_key FROM sensitivity_claims WHERE stater = ? AND reverse = 0", (row[0],),
            )}
            known = _classes(tx, row[0])
            _retire_stored(tx, key, row[0])
        named = {name for name, reverse in names if not reverse}
        if exact:
            owners = claims | {PATH_KEY + owner for owner in _binary_owners(tx, path, named)}
            gained = _claimed_classes(tx, owners, named) - known
            if gained:
                _retire(tx, key, gained, _NAMED, json.dumps(names), pending=True, inherited=True)
            continue
        tx.execute(
            f"INSERT INTO {REMOVALS}(removal_id, item, inherited, unresolved, inputs) VALUES (?, ?, 0, 0, ?)",
            (uuid.uuid4().hex, path, json.dumps(
                {"names": names, "claims": sorted(claims), "classes": sorted(known), "binary": path},
            )),
        )
    if ready:
        tx.execute(
            "UPDATE sensitivity_items SET retired = 1 WHERE key IN (SELECT ? || value FROM json_each(?))",
            (BINARY_KEY, json.dumps(removed)),
        )
    _finish(batch)


_REMOVED_NAMES = (
    "SELECT lookup_key, 0 AS reverse FROM sensitivity_names WHERE item_id = ?1 "
    "UNION SELECT lookup_key, 1 FROM sensitivity_claims WHERE stater = ?1 AND reverse = 1"
)


def _retire_stored(tx: sqlite3.Connection, key: str, item: int) -> None:
    # The unknown marker retires like a class: an item whose classes were unknown may have held any class, so its
    # citers stay withheld, and so do a later namesake's, as for any retired class.
    classes = _classes(tx, item)
    label, inherited = None, False
    if sensitivity_classes.UNKNOWN in classes:
        label, inherited = tx.execute(
            "SELECT label, NOT EXISTS(SELECT 1 FROM sensitivity_support WHERE item_id = ?1 AND class = ?2 "
            f"AND basis = '{OWN}') FROM sensitivity_items WHERE item_id = ?1",
            (item, sensitivity_classes.UNKNOWN),
        ).fetchone()
    _retire(tx, key, classes, _REMOVED_NAMES, item, label=label, inherited=inherited)


def _remove(batch: _Batch, key: str) -> None:
    """Forget the item at `key`: its names and its reverse claims keep its classes as retired names and retired claims,
    and its citers are rechecked."""
    tx = batch.tx
    row = tx.execute("SELECT item_id, retired FROM sensitivity_items WHERE key = ?", (key,)).fetchone()
    if row is None:
        return
    item = row[0]
    if not row[1]:
        _retire_stored(tx, key, item)
    _forget(batch, item)


def _forget(batch: _Batch, item: int) -> None:
    tx = batch.tx
    _owe_linked_files(tx, [key for (key,) in tx.execute(
        "SELECT lookup_key FROM sensitivity_claims WHERE stater = ? AND reverse = 0", (item,),
    )])
    _drop_edges(batch, "target = ?1 OR citer = ?1 OR stater = ?1", (item,))
    for table, column in (("sensitivity_claims", "stater"), ("sensitivity_names", "item_id"),
                          ("sensitivity_support", "item_id"), ("sensitivity_work", "item_id")):
        tx.execute(f"DELETE FROM {table} WHERE {column} = ?", (item,))  # noqa: S608 - closed table names
    tx.execute("DELETE FROM sensitivity_items WHERE item_id = ?", (item,))
    batch.changed.discard(item)


def _hand_over(batch: _Batch, old: str, new: str) -> bool:
    """Give the item at `old`, whose page moved, the key `new`, so a move keeps its rows; False when `old` has none.

    When `new` has an item already, that item takes the names, and the item at `old` goes. It retires no class: the
    page lives, and its item holds the classes that the page has now."""
    tx = batch.tx
    row = tx.execute("SELECT item_id FROM sensitivity_items WHERE key = ? AND retired = 0", (old,)).fetchone()
    if row is None:
        return False
    there = tx.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (new,)).fetchone()
    if there is None:
        tx.execute("UPDATE sensitivity_items SET key = ? WHERE item_id = ?", (new, row[0]))
        return True
    _add_names(batch, there[0], {key for (key,) in tx.execute(
        "SELECT lookup_key FROM sensitivity_names WHERE item_id = ? "
        "EXCEPT SELECT lookup_key FROM sensitivity_names WHERE item_id = ?", (row[0], there[0]),
    )})
    _forget(batch, row[0])
    return True


def move_items(
    tx: sqlite3.Connection, moves: Mapping[str, str], links: Iterable[tuple[str, str]], *,
    source: Managed, destination: Managed,
) -> None:
    """Keep the lineage of the pages and binaries that a relayout moves, inside its commit, and owe every moved page.

    `links` holds each link text that the move writes over another one. Whatever answered to an old spelling, a path
    or such a text, answers to the new one too and keeps the old one: an item, a retired name and a pending removal.
    So a citer loses no class when its link changes, also one that it holds from an item other than the page that the
    link opens, such as a removed page of that name or a page that left the path.
    """
    if not owner_tables_present(tx):
        return
    batch = _Batch(tx)
    moved = {old: new for old, new in moves.items() if old != new}
    # The key of a page is its path, and the key of a binary is its path behind a prefix.
    keys = [(prefix + new, prefix + old) for old, new in moved.items() for prefix in ("", BINARY_KEY)]
    for (key,) in tx.execute(
        "SELECT i.key FROM json_each(?1) j CROSS JOIN sensitivity_items i ON i.key = j.value->>0 "
        "WHERE EXISTS (SELECT 1 FROM sensitivity_items o WHERE o.key = j.value->>1)",
        (json.dumps(keys),),
    ).fetchall():
        # An item that already holds the new path is left from an earlier move; its classes stay retired.
        _remove(batch, key)
    tx.executemany("UPDATE sensitivity_items SET key = ? WHERE key = ? AND retired = 0", keys)
    # A move back can start with debt left, and nothing else owes a file that the store does not own.
    tx.executemany(f"UPDATE OR IGNORE {OWED} SET key = ? WHERE key = ?", keys)
    # A file that could not be read is tried again where it is now.
    tx.executemany("UPDATE OR REPLACE store_meta SET key = ? WHERE key = ?", [
        (mark + new, mark + old) for old, new in moved.items() for mark in (UNREAD, UNTOLD)
    ])
    spellings: dict[str, set[str]] = {}

    def respell(old: Iterable[str], new: set[str]) -> None:
        for key in old:
            spellings.setdefault(key, set()).update(new)

    for old, new in moved.items():
        respell(_exact_keys(old, source), _exact_keys(new, destination))
        # A file keeps the class of a companion that was deleted before the move, through that companion's path.
        respell(_companion_keys(old), _companion_keys(new))
    for old, new in links:
        respell(_text_keys(old, source), _text_keys(new, destination))
    pairs = json.dumps([[key, sorted(names)] for key, names in spellings.items()])
    _answer(batch, tx.execute(
        "INSERT OR IGNORE INTO sensitivity_names(lookup_key, item_id, prior) SELECT DISTINCT n.value, s.item_id, 1 "
        "FROM json_each(?) j CROSS JOIN sensitivity_names s ON s.lookup_key = j.value->>0 "
        "CROSS JOIN json_each(j.value, '$[1]') n RETURNING lookup_key, item_id",
        (pairs,),
    ).fetchall())
    tx.execute(
        f"INSERT OR IGNORE INTO {RETIRED}(lookup_key, reverse, class, pending) "
        f"SELECT DISTINCT n.value, r.reverse, r.class, 1 FROM json_each(?) j CROSS JOIN {RETIRED} r "
        "ON r.lookup_key = j.value->>0 AND r.name_id = '' CROSS JOIN json_each(j.value, '$[1]') n",
        (pairs,),
    )
    _respell_unreadable(tx, spellings)
    _respell_removals(tx, spellings, moved)
    tx.execute(
        f"INSERT INTO {OWED}(key) SELECT p.path FROM json_each(?) j CROSS JOIN store_pages p ON p.path = j.value "
        "WHERE 1 ON CONFLICT(key) DO NOTHING",
        (json.dumps(list(moved.values())),),
    )
    _finish(batch)


def _exact_keys(path: str, managed: Managed) -> set[str]:
    """The lookup keys that name exactly this path under one layout."""
    return _text_keys(path, managed) | {PATH_KEY + path}


def _text_keys(text: str, managed: Managed) -> set[str]:
    from .. import epistemic_graph

    return epistemic_graph._dependency_lookup_keys(text, managed=managed)


def _companion_paths(path: str) -> tuple[str, ...]:
    """Every path that a companion of this file may have under any layout, the legacy forms included."""
    from ..governance.raw_protection import marked
    from ..preserve import _sidecar_paths

    return tuple(found.as_posix() for found in _sidecar_paths(Path(path), protected=marked(path), source=True))


def _companion_keys(path: str) -> set[str]:
    return {PATH_KEY + companion for companion in _companion_paths(path)}


def _respell_unreadable(tx: sqlite3.Connection, spellings: Mapping[str, set[str]]) -> None:
    """Give an unreadable removal a retired name of its own for each new spelling, so the owner can assess it like the
    others."""
    for key, reverse, removal, name_id in tx.execute(
        f"SELECT lookup_key, reverse, removal_id, name_id FROM {RETIRED_UNKNOWN}",
    ).fetchall():
        for new in sorted(spellings.get(key, ())):
            if tx.execute(
                f"SELECT 1 FROM {RETIRED_UNKNOWN} WHERE lookup_key = ? AND reverse = ? AND removal_id = ?",
                (new, reverse, removal),
            ).fetchone():
                continue  # A move back finds the spelling that it retired before.
            copy = uuid.uuid4().hex
            tx.execute(
                f"INSERT INTO {RETIRED_UNKNOWN}(lookup_key, reverse, removal_id, name_id) VALUES (?, ?, ?, ?)",
                (new, reverse, removal, copy),
            )
            classes = {cls for (cls,) in tx.execute(
                f"INSERT INTO {RETIRED}(lookup_key, reverse, name_id, class, pending) SELECT ?1, reverse, ?2, class, 1 "
                f"FROM {RETIRED} WHERE lookup_key = ?3 AND reverse = ?4 AND name_id = ?5 RETURNING class",
                (new, copy, key, reverse, name_id),
            )}
            if sensitivity_classes.UNKNOWN in classes:
                tx.execute(f"UPDATE {REMOVALS} SET unresolved = unresolved + 1 WHERE removal_id = ?", (removal,))


def _respell_removals(tx: sqlite3.Connection, spellings: Mapping[str, set[str]], moved: Mapping[str, str]) -> None:
    """Give each pending removal the new spellings of its names, so the classes that it finds reach what cites them now.

    A removed file is not in `moved`; its owners are read beside it, so it follows a companion that moved.
    """
    changes = []
    for removal, inputs in tx.execute(f"SELECT removal_id, inputs FROM {REMOVALS} WHERE inputs IS NOT NULL"):
        value = json.loads(inputs)
        names = {(key, int(reverse)) for key, reverse in value["names"]}
        value["names"] = sorted(names | {(new, reverse) for key, reverse in names for new in spellings.get(key, ())})
        if binary := value.get("binary"):
            value["binary"] = next(
                (Path(moved[page]).with_name(Path(binary).name).as_posix()
                 for page in _companion_paths(binary) if page in moved), binary,
            )
        changes.append((json.dumps(value), removal))
    tx.executemany(f"UPDATE {REMOVALS} SET inputs = ? WHERE removal_id = ?", changes)


def held_classes(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """The items that hold each class, by class, the unknown marker included."""
    if not owner_tables_present(conn):
        return {}
    return {cls: json.loads(keys) for cls, keys in conn.execute(
        "SELECT s.class, json_group_array(DISTINCT i.key) FROM sensitivity_support s "
        "JOIN sensitivity_items i ON i.item_id = s.item_id AND i.retired = 0 GROUP BY s.class ORDER BY s.class",
    )}


def moved_classes(
    held: Mapping[str, list[str]], moves: Mapping[str, str], *, gone: Collection[str] = (),
) -> dict[str, list[str]]:
    """`held_classes` with each item under the key that `moves` gives it, without the pages in `gone`."""
    def key_after(key: str) -> str:
        path = key.removeprefix(BINARY_KEY)
        return key.removesuffix(path) + moves.get(path, path)

    return {cls: sorted(key_after(key) for key in keys if key not in gone) for cls, keys in held.items()}


def lost_classes(conn: sqlite3.Connection, before: Mapping[str, list[str]]) -> list[tuple[str, str]]:
    """Each `(item key, class)` of `before` that the store no longer holds."""
    if not before:
        return []
    return conn.execute(
        "SELECT k.value, c.key FROM json_each(?) c CROSS JOIN json_each(c.value) k WHERE NOT EXISTS "
        "(SELECT 1 FROM sensitivity_items i JOIN sensitivity_support s ON s.item_id = i.item_id "
        "WHERE i.key = k.value AND s.class = c.key) ORDER BY k.value, c.key",
        (json.dumps(before),),
    ).fetchall()


def added_classes(conn: sqlite3.Connection, before: Mapping[str, list[str]]) -> list[tuple[str, str]]:
    """Each `(item key, class)` that the store holds and `before` lacks."""
    return sorted(
        (key, cls) for cls, keys in held_classes(conn).items() for key in set(keys).difference(before.get(cls, ()))
    )


def keep_classes(tx: sqlite3.Connection, lost: Iterable[tuple[str, str]]) -> None:
    """Give each item key a class that a move lost, for good: nothing that the store derives brings it back.

    The item takes it as it would from the claim of a removed item, through the names that only this item has, so a
    later derivation and a later move keep it. A title or a file name can also name another page. An item without such
    a name takes the class as its own. An item that the store does not hold takes nothing, and the caller's check
    refuses.
    """
    from .. import epistemic_graph

    classes: dict[str, set[str]] = {}
    for key, cls in lost:
        classes.setdefault(key, set()).add(cls)
    if not classes:
        return
    batch = _Batch(tx)
    for key, held in sorted(classes.items()):
        row = tx.execute("SELECT item_id FROM sensitivity_items WHERE key = ? AND retired = 0", (key,)).fetchone()
        if row is None:
            continue
        item = row[0]
        names = {name for (name,) in tx.execute(
            "SELECT lookup_key FROM sensitivity_names WHERE item_id = ? AND prior = 0", (item,),
        )}
        # A file has only spellings of its path, and none of the exact keys that a page or a record has.
        exact = {name for name in names if name.startswith((PATH_KEY, REF_KEY))} or (
            names & epistemic_graph.dependency_lookup_keys(key.removeprefix(BINARY_KEY))
        )
        if not exact:
            own = {cls for (cls,) in tx.execute(
                f"SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = '{OWN}'", (item,),
            )}
            _set_own(batch, item, own | held)
            continue
        claims = [(name, 1) for name in sorted(exact)]
        _retire(tx, key, held, _NAMED, json.dumps(claims), inherited=True)
        takers = {taker for (taker,) in _retired_targets(tx, claims)}
        for cls in sorted(held):
            _spread(batch, cls, takers)
    _finish(batch)


def last_assessment(conn: sqlite3.Connection) -> int:
    """The number of the owner's last assessment of a removed item, 0 when there is none."""
    if not _has_assessments(conn):
        return 0
    return conn.execute(f"SELECT COALESCE(MAX(seq), 0) FROM {ASSESSMENTS}").fetchone()[0]


def released_since(conn: sqlite3.Connection, assessment: int) -> set[str]:
    """The classes, the unknown marker included, that an owner's assessment after `assessment` took from a name."""
    if not _has_assessments(conn):
        return set()
    return {cls for (cls,) in conn.execute(
        f"SELECT DISTINCT p.value FROM {ASSESSMENTS} a, json_each(a.prior) p "
        "WHERE a.seq > ? AND p.value NOT IN (SELECT value FROM json_each(a.assessed))",
        (assessment,),
    )}


def _has_assessments(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (ASSESSMENTS,),
    ).fetchone() is not None


#: The items of Records rows and of their history companions; every other changed item moves the pages stamp.
_ROW_ITEM = " OR ".join(f"i.key >= '{kind}' AND i.key < '{kind[:-1]}0'" for kind in (ROW_KEY, HISTORY_KEY))


def _finish(batch: _Batch, *, row_collections: Iterable[str] = ()) -> None:
    """Raise the generation of each changed item, queue its scope-set row, and move the stamp that names it.

    It also writes back the naming proof that the batch's own writes deleted. A batch that ends early leaves the store
    without the proof, so the naming pass starts again."""
    tx = batch.tx
    if batch.named is not None:
        tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (NAME_PROOF, batch.named))
    if batch.changed:
        # The changed ids drive each statement here, one lookup for each: a class of a hub changes thousands at once.
        changed = json.dumps(sorted(batch.changed))
        tx.execute(
            "UPDATE sensitivity_items SET generation = generation + 1 FROM json_each(?) j WHERE item_id = j.value",
            (changed,),
        )
        if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scope_set_queue'").fetchone():
            # A page whose classes moved needs a new scope-set row before a kept set can answer it.
            tx.execute(
                "INSERT OR IGNORE INTO scope_set_queue(path) SELECT i.key FROM json_each(?) j "
                "CROSS JOIN sensitivity_items i ON i.item_id = j.value "
                "WHERE EXISTS (SELECT 1 FROM store_pages p WHERE p.path = i.key)",
                (changed,),
            )
    # Every item whose classes moved moves its stamp, one that this batch derived too: a registry pass or a dependent
    # refresh derives a page again with the same bytes and other classes, and only the stamp tells a kept verdict.
    stamps = set()
    if batch.changed:
        others, found = tx.execute(
            f"SELECT MAX(NOT ({_ROW_ITEM})), json_group_array(i.key) FILTER (WHERE {_ROW_ITEM}) FROM json_each(?) j "
            "CROSS JOIN sensitivity_items i ON i.item_id = j.value", (changed,),
        ).fetchone()
        if others:
            stamps.add(PAGES_STAMP)
        if row_keys := [key.removeprefix(ROW_KEY).removeprefix(HISTORY_KEY) for key in json.loads(found)]:
            stamps.update(ROWS_STAMP + cid for (cid,) in tx.execute(
                "SELECT DISTINCT r.collection_id FROM json_each(?) j CROSS JOIN item_rows r ON r.row_id = j.value",
                (json.dumps(row_keys),),
            ))
    # History readers can keep a withheld version while its lineage is owed, even when no class will change.
    stamps.update(ROWS_STAMP + cid for cid in row_collections)
    for stamp in sorted(stamps):
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
            (stamp,),
        )


# ---------------------------------------------------------------------------------------------- pages


def _page_input(path: str, body: bytes) -> tuple[Mapping[str, Any] | None, str | None]:
    """Use the same title before and after indexing, including pages that recall never indexes."""
    from .. import vault

    if not path.lower().endswith(".md"):
        return {}, None
    try:
        text = vault.markdown_lf(body.decode("utf-8"))
        # Strict: the lenient parse reads YAML that does not parse as no frontmatter, so as no class.
        frontmatter, prose, _ = vault.parse_frontmatter(text, strict=True)
    except UnicodeDecodeError:
        return None, None
    except vault.FrontmatterError:
        return None, vault.display_title_from_bytes(body, path)
    return (frontmatter if isinstance(frontmatter, Mapping) else None,
            vault.resolve_display_title(frontmatter, prose, path))


def derive_pages(
    tx: sqlite3.Connection, root: Path, paths: Iterable[str], source: Callable[[str], bytes | None], *,
    rules: ClaimRules | None = None, held: frozenset[str] | None = None,
    give_way: Callable[[], None] | None = None,
) -> None:
    """The page step: derive the lineage of each page at `paths` from `source`, after the graph rows.

    `give_way`, when given, runs before each page's source read and each page's derivation. The caller
    holds no lock a request waits on besides the open transaction its own yields already accept.

    A page that `source` no longer holds is removed. When the audit trail says that it moved, the page at its new
    path takes over its item, so a move keeps its rows. The step clears each page's debt row, which the
    `page_admission` triggers wrote in this transaction.

    A file that is there and cannot be read is no removed page: `source` raises its `OSError`. It counts as unknown
    until a later tick reads it (`_count_as_unknown`, `_retry_due`), so it owes nothing and no other page waits for it.
    """
    from .. import epistemic_graph  # noqa: F401 - loaded once for the claim readers below

    if not owner_tables_present(tx):
        return
    rules = rules if rules is not None else claim_rules(root)
    held = held if held is not None else frozenset(sensitivity_classes.held_keys(root))
    batch = _Batch(tx)
    wanted = list(dict.fromkeys(paths))
    bodies: dict[str, bytes | None] = {}
    unread: list[str] = []
    for path in wanted:
        if give_way is not None:
            give_way()
        try:
            bodies[path] = source(path)
        except OSError:
            unread.append(path)
    gone = [path for path, body in bodies.items() if body is None]
    # The path that a page moved to can derive in a later batch, and it can hold the item of a page that was deleted.
    moves = _moved_to(tx, gone)
    for (path,) in tx.execute(
        "SELECT key FROM sensitivity_items WHERE retired = 1 AND key IN (SELECT value FROM json_each(?))",
        (json.dumps([*moves.values(), *(path for path, body in bodies.items() if body is not None)]),),
    ).fetchall():
        _remove(batch, path)
    for path in gone:
        if path not in moves or not _hand_over(batch, path, moves[path]):
            _remove(batch, path)
    for path, body in bodies.items():
        if body is None:
            continue
        if give_way is not None:
            give_way()
        _derive_page(batch, root, rules, held, path, body)
    for path in unread:
        _count_as_unknown(batch, root, path, None)
    _pay(batch, wanted, unread)
    _finish(batch)


#: Before a page's path in `store_meta`: when a derivation last tried the page and could not read it. The next tries
#: follow these times (`_owed_pages`), and the owner reads from them which files to repair (`owner_view`).
UNREAD = "sensitivity_unread:"
#: The marks of `UNREAD` in `store_meta`.
_UNREAD_MARKS = f"store_meta WHERE key >= '{UNREAD}' AND key < '{UNREAD[:-1]};'"
#: The same for a page in the trash that is derived without the path it was deleted from, because its placement cannot be
#: read (`trash_metadata.trashed_from`). It is tried again like such a file, and it does not count as unknown.
UNTOLD = "sensitivity_untold:"
_UNTOLD_MARKS = f"store_meta WHERE key >= '{UNTOLD}' AND key < '{UNTOLD[:-1]};'"
#: The marks of `UNREAD` and `UNTOLD`, between which no other key lies: what the next tries follow.
_RETRY_MARKS = f"store_meta WHERE key >= '{UNREAD}' AND key < '{UNTOLD[:-1]};'"
#: How long files that could not be read rest before a batch tries them again. A file that stays broken then costs one
#: batch in this time, whatever the number of such files.
UNREAD_WAIT_SECONDS = 60


def _pay(batch: _Batch, paths: Iterable[str], unread: Iterable[str] = ()) -> None:
    """Clear the debt and the marks of each page at `paths`, which this transaction derives, removes or counts as
    unknown, and mark what a later try can read: the files at `unread`, and the placements that told nothing."""
    tx, done, now = batch.tx, json.dumps(list(paths)), str(time.time_ns())
    tx.execute(f"DELETE FROM {OWED} WHERE key IN (SELECT value FROM json_each(?))", (done,))
    tx.execute("DELETE FROM store_meta WHERE key IN (SELECT m.value || p.value FROM json_each(?) m, json_each(?) p)",
               (json.dumps([UNREAD, UNTOLD]), done))
    tx.executemany("INSERT INTO store_meta(key, value) VALUES (?, ?)", [
        *((UNREAD + path, now) for path in unread), *((UNTOLD + path, now) for path in batch.untold),
    ])


#: What storage raised, and not the page: the page keeps its debt, so nothing that cites it is served.
_STORAGE_ERRORS = (sqlite3.Error, OSError, MemoryError)


def _derive_alone(
    tx: sqlite3.Connection, root: Path, path: str, source: Callable[[str], bytes | None], *,
    rules: ClaimRules, held: frozenset[str],
) -> None:
    """`derive_pages` for one page that fails alone: a page whose derivation raises counts as unknown
    (`_count_as_unknown`) until its next change derives it again. A storage error is raised."""
    raised: list[Exception] = []
    read: dict[str, bytes | None] = {}

    def once(rel: str) -> bytes | None:
        read[rel] = source(rel)
        return read[rel]

    with _on_its_own(tx, raised):
        derive_pages(tx, root, [path], once, rules=rules, held=held)
    if not raised:
        return
    body = read.get(path)
    if body is None or isinstance(raised[0], _STORAGE_ERRORS):
        raise raised[0]
    log.warning("the sensitivity of one page could not be derived (%s); it counts as unknown until the page changes",
                type(raised[0]).__name__)
    batch = _Batch(tx)
    _count_as_unknown(batch, root, path, body)
    _pay(batch, [path])
    _finish(batch)


def _count_as_unknown(batch: _Batch, root: Path, path: str, body: bytes | None) -> None:
    """Store the page at `path`, whose `body` does not derive or, when None, cannot be read, as unknown.

    It and what cites it stay withheld, as with a page that does not parse, and no other page waits for it. It answers
    to its path and to every other name that the store or its text tells (`_told_names`), and it keeps the names, the
    claims and the own classes that it has. What cites it only by a name that nothing tells is served."""
    tx = batch.tx
    if tx.execute("SELECT 1 FROM sensitivity_items WHERE key = ? AND retired = 1", (path,)).fetchone():
        _remove(batch, path)
    item = _item(tx, path)
    _add_names(batch, item, _told_names(batch, root, path, body).difference(
        name for (name,) in tx.execute("SELECT lookup_key FROM sensitivity_names WHERE item_id = ?", (item,))
    ))
    _set_own(batch, item, {sensitivity_classes.UNKNOWN}.union(cls for (cls,) in tx.execute(
        f"SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = '{OWN}'", (item,),
    )))
    if body is not None:
        tx.execute(
            "UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (hashlib.sha256(body).hexdigest(), item),
        )


class _Stored(NamedTuple):
    """What the store tells of a page besides its text (`_stored_names`)."""

    identities: set[str]
    #: The paths that the page had before.
    priors: set[str]
    #: Whether its placement in the trash could not be read just now, so a later try can tell one path more.
    untold: bool


def _stored_names(conn: sqlite3.Connection, root: Path, paths: Iterable[str]) -> dict[str, _Stored]:
    """What the store tells of each page at `paths` besides its text. For a page that the reference scan does not read,
    such as one in the trash, only its placement tells the path that it was deleted from."""
    from .. import trash_metadata
    from ..governance import trusted_views

    census = trash_metadata.PlacementCensus(root)
    found: dict[str, _Stored] = {}
    for path in paths:
        deleted_from, untold = trash_metadata.trashed_from(census, path)
        found[path] = _Stored(set(), set() if deleted_from is None else {deleted_from}, untold)
    wanted = json.dumps(list(found))
    for path, identity in conn.execute(
        f"SELECT path, exomem_id FROM {trusted_views.source(conn, 'identities')} "
        "WHERE path IN (SELECT value FROM json_each(?)) AND exomem_id IS NOT NULL", (wanted,),
    ):
        found[path].identities.add(identity)
    # A deletion can come before the first owner pass has created this table.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'prior_paths'").fetchone():
        for path, prior in conn.execute(
            f"SELECT path, prior_path FROM {trusted_views.source(conn, 'prior_paths')} "
            "WHERE path IN (SELECT value FROM json_each(?))", (wanted,),
        ):
            found[path].priors.add(prior)
    return found


class _Stated(NamedTuple):
    """The names that a page answers to and the classes that it holds by itself (`_stated`)."""

    names: set[str]
    own: set[str]
    #: Whether it holds the unknown marker as a copy of record text.
    copied: bool


def _stated(
    conn: sqlite3.Connection, root: Path, held: frozenset[str], pages: Mapping[str, _Pending],
    untold: set[str] | None = None,
) -> dict[str, _Stated]:
    """What each of `pages` answers to and what it holds by itself.

    The derivation of a page stores exactly this, and until then the overlay and a deletion ask for it. So a page
    protects the same citers whatever it waits for. The statements do not grow in number with the pages. `untold` takes
    the pages that a later try can give one name more."""
    from .. import memory_refs, page_lineage

    stored, copies = _stored_names(conn, root, pages), _row_copies(conn, pages)
    found: dict[str, _Stated] = {}
    for path, page in pages.items():
        front, (identities, priors, missed) = page.frontmatter, stored[path]
        if missed and untold is not None:
            untold.add(path)
        # The reference tables hold no row for a page that their scan does not read, and an older one for a page that
        # waits.
        own_identity = memory_refs.read_identity(front).id
        if own_identity is not None:
            identities.add(own_identity)
        if front is not None:
            priors.update(page_lineage.prior_paths(front, path))
        names = {PATH_KEY + path} | page_names(path, page.title, None, priors)
        for identity in identities:
            names |= page_names(path, None, identity, ())
        copied = path in copies
        found[path] = _Stated(names, {*page.own(held), *((sensitivity_classes.UNKNOWN,) if copied else ())}, copied)
    return found


def _told_names(batch: _Batch, root: Path, path: str, body: bytes | None) -> set[str]:
    """The names of the page at `path` that its text `body` and the store's tables tell, for a page that does not
    derive. `body` is None for a file that cannot be read.

    Each reader of the text fails alone, so the names that the others tell do not wait for it.
    """
    from .. import memory_refs, page_lineage, vault

    tx = batch.tx

    def told(read: Callable[..., Any], *given: Any) -> list[Any]:
        try:
            return [read(*given)]
        except _STORAGE_ERRORS:
            raise
        except Exception:  # noqa: BLE001 - the page raises somewhere, and another reader can tell the same
            return []

    page = [] if body is None else told(_page_input, path, body)
    titles = [title for _, title in page]
    if not titles and body is not None:
        titles = told(vault.display_title_from_bytes, body, path)
    if not titles:
        titles = [title for (title,) in tx.execute("SELECT title FROM pages WHERE path = ?", (path,))]
    fronts = [front or {} for front, _ in page]
    identities, priors, untold = _stored_names(tx, root, (path,))[path]
    if untold:
        batch.untold.add(path)
    identities.update(note.id for front in fronts for note in told(memory_refs.read_identity, front) if note.id)
    priors.update(prior for front in fronts for paths in told(page_lineage.prior_paths, front, path) for prior in paths)
    names = {PATH_KEY + path} | page_names(path, None, None, priors)
    for title in titles:
        names.update(*told(page_names, path, title, None, ()))
    for identity in identities:
        names.update(*told(page_names, path, None, identity, ()))
    return names


def _moved_to(conn: sqlite3.Connection, paths: Iterable[str]) -> dict[str, str]:
    """Where the store holds each page that last left one of `paths`, by the audit trail. It names no page that was
    deleted, and none of which the trail does not say that it left.

    A move writes a row for its old path, and as the next row the one for its new path (`write._Trail.moved`)."""
    from ..governance import trusted_views
    from .write import ENDS_A_LIFE

    wanted = list(paths)
    # `ended` is the row that says what became of the page at `path`. The page can have moved on since.
    return {} if not wanted else dict(conn.execute(
        "WITH RECURSIVE trail(origin, path, ended) AS ("
        "SELECT j.value, j.value, (SELECT seq FROM store_audit WHERE path = j.value ORDER BY revision DESC, seq DESC "
        "LIMIT 1) FROM json_each(?) j "
        "UNION ALL SELECT t.origin, m.path, (SELECT seq FROM store_audit WHERE path = m.path AND seq > m.seq "
        f"AND {ENDS_A_LIFE} ORDER BY seq LIMIT 1) FROM trail t "
        "CROSS JOIN store_audit o ON o.seq = t.ended AND o.operation = 'move' "
        "CROSS JOIN store_audit m ON m.seq = t.ended + 1 AND m.from_path = t.path) "
        "SELECT t.origin, t.path FROM trail t WHERE t.ended IS NULL AND t.path != t.origin AND EXISTS("
        f"SELECT 1 FROM {trusted_views.source(conn, 'store_pages_meta')} p WHERE p.path = t.path)",
        (json.dumps(wanted),),
    ))


def _derive_page(
    batch: _Batch, root: Path, rules: ClaimRules, held: frozenset[str], path: str, body: bytes,
) -> None:
    tx = batch.tx
    item = _item(tx, path)
    # The graph keeps no rows for a page in the trash, a file that the store does not own or a page that it cannot
    # parse. The relations and the links of such a page are in its text alone.
    text = _text_alone(tx, path)
    page = _overlay_parse(path, body) if text else _header_parse(path, body)
    names, own, copied = _stated(tx, root, held, {path: page}, batch.untold)[path]
    _set_names(batch, item, names)
    _set_claims(batch, item, {
        **_authored_claims(path, page, rules), **stored_relation_claims(tx, rules, path),
        **(_text_claims(page) if text else {}), **({(COPY_KEY, 0): ""} if copied else {}),
    })
    _set_own(batch, item, own)
    tx.execute(
        "UPDATE sensitivity_items SET content = ?, label = ? WHERE item_id = ?",
        (hashlib.sha256(body).hexdigest(),
         _unreadable_label(page.frontmatter, own_classes(page.frontmatter, held)), item),
    )


def _row_copies(conn: sqlite3.Connection, pages: Mapping[str, _Pending]) -> set[str]:
    """Those of `pages` whose text a writer of record pages made, and that are copies which no row gives its classes.

    Each row that the store holds gives its classes to the pages that its collection keeps, and to each page with the
    identity of a summary (`_shown_claims`). Any other page with rows of the store is a copy, and its text does not
    say what the store knows of the rows, so it counts as unknown. A collection whose rows are in files has no floor,
    and its text states the classes of each row. So a page of it, which can only be in a collection layer, says all
    there is. No reader proves the classes of another page there (`_vouched`).
    """
    from .. import memory_refs
    from ..collection_store import governance
    from ..collection_store import ownership as collection_ownership

    marked = {path: page.records for path, page in pages.items() if page.records is not None}
    if not marked:
        return set()
    identities = {path: memory_refs.read_identity(pages[path].frontmatter).id for path in marked}
    shown = {identity for identity, *summary in conn.execute(
        "SELECT collection_id, manifest_path, source_path, layout, view_mode FROM collections "
        "WHERE collection_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(filter(None, identities.values()))),),
    ) if governance.shared_row_path(tuple(summary)) == summary[0]}
    found = {path for path in marked if identities[path] not in shown}
    inside = {path for path in found if collection_ownership.relevant(path)}
    if inside:
        kept = _kept_by_collections(conn, inside)
        rows = [[path, marked[path].collection, marked[path].rows] for path in sorted(inside - kept) if not marked[path].stamped]
        known = {path for (path,) in conn.execute(
            "SELECT j.value->>0 FROM json_each(?) j WHERE EXISTS("
            "SELECT 1 FROM collections WHERE collection_id = j.value->>1) OR EXISTS("
            "SELECT 1 FROM collections c CROSS JOIN items i ON i.collection_id = c.collection_id "
            "AND i.item_key IN (SELECT value FROM json_each(j.value, '$[2]')))", (json.dumps(rows),),
        )} if rows else set()
        found -= kept | {path for path, *_ in rows if path not in known}
    return found


def _kept_by_collections(conn: sqlite3.Connection, paths: Iterable[str]) -> set[str]:
    """Those of `paths` that a collection of the store keeps: its manifest, its log and its views. The page of a row that
    it refused is not among them, because no row gives that page its classes."""
    from ..collection_store import views

    paths = tuple(paths)
    return {*views.owned_view_paths(conn, paths), *(path for (path,) in conn.execute(
        "SELECT value FROM json_each(?) j WHERE EXISTS("
        "SELECT 1 FROM collections WHERE j.value IN (manifest_path, source_path))", (json.dumps(paths),),
    ))} - {path for (path,) in conn.execute(
        "SELECT path FROM projection_state WHERE kind = 'held' AND path IN (SELECT value FROM json_each(?))",
        (json.dumps(paths),),
    )}


def _vouched(conn: sqlite3.Connection, root: Path, files: Mapping[str, str | None]) -> set[str]:
    """Those of `files`, each with the hash of its text, that lie outside the collection layers or that a collection
    there names as its own.

    Only a collection says what a file in its layer holds, so the store proves no classes for any other file there,
    whatever its text says: a renamed copy of a log, a note, a row that was refused. What cites such a file takes the
    classes that its text gives. A collection of the store names what it keeps. A collection whose rows are in files
    names what its reader takes for its own (`record_formats.lists_file`). It names nothing when its manifest carries the
    identity of a collection of the store, which makes it a copy, or a class, which its files do not state.
    """
    from .. import record_formats, record_item_cache
    from .. import structured_collections as collections
    from ..collection_store import ownership as collection_ownership

    layered = {path for path in files if collection_ownership.relevant(path)}
    rest = layered - _kept_by_collections(conn, layered) if layered else layered
    if not rest:
        return set(files)
    above: dict[str, list[str]] = {}
    for path in sorted(rest):
        for folder in PurePosixPath(path).parents:
            above.setdefault(f"{folder}/{collections.MANIFEST_FILENAME}", []).append(path)
    manifests = {}
    for path, content in conn.execute(
        "SELECT i.key, i.content FROM sensitivity_items i WHERE i.key IN (SELECT value FROM json_each(?)) "
        "AND i.retired = 0 AND NOT EXISTS("
        f"SELECT 1 FROM sensitivity_support s WHERE s.item_id = i.item_id AND s.basis = '{OWN}')",
        (json.dumps(list(above)),),
    ):
        with suppress(Exception):  # A manifest that cannot be read names nothing.
            data, digest, _guard = record_item_cache.read_item(root, path, limit=collections._MAX_MANIFEST_BYTES)
            if digest == content:
                manifests[path] = collections.parse_manifest_bytes(root, path, data)
    of_store = {cid for (cid,) in conn.execute(
        "SELECT collection_id FROM collections WHERE collection_id IN (SELECT value FROM json_each(?))",
        (json.dumps([manifest.collection_id for manifest in manifests.values()]),),
    )} if manifests else set()
    for path, manifest in manifests.items():
        for file in above[path] if manifest.collection_id not in of_store else ():
            with suppress(Exception):  # Nor does one whose file cannot be read, or holds a row of another collection.
                if file in rest and record_formats.lists_file(root, manifest, file, files[file] or ""):
                    rest.discard(file)
    return set(files) - rest


def _text_alone(tx: sqlite3.Connection, path: str) -> bool:
    """Whether the text of the page at `path` is all that states its relations and links: a Markdown page without graph
    rows. The graph keeps a coverage row for every page that it reads, and a page of another kind states none."""
    from . import ownership

    return ownership.is_markdown(path) and tx.execute(
        "SELECT 1 FROM graph_dependency_coverage WHERE source_path = ?", (path,),
    ).fetchone() is None


def _text_claims(page: _Pending) -> Claims:
    """The claims under `TEXT_KEY`, which bring no class. The first one says that this rule derived the item, so the
    naming pass does not owe the page again. The others say what the body names, for `_binary_owners`.

    They have no target, so no list of claims shows them and no naming pass gives them other keys. An older release that
    derives the item takes them off, as every claim that it does not state."""
    from .. import epistemic_graph

    names = {key for target in page.links for key in epistemic_graph.dependency_lookup_keys(target)}
    return {(TEXT_KEY + name, 0): "" for name in {"", *names}}


def _unreadable_label(frontmatter: Mapping[str, Any] | None, own: tuple[str, ...]) -> str | None:
    """The JSON of the own `sensitivity` value when that value is what cannot be read, else None."""
    if sensitivity_classes.UNKNOWN not in own or not frontmatter or sensitivity_classes.FIELD not in frontmatter:
        return None
    value = frontmatter[sensitivity_classes.FIELD]
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):  # YAML allows a date as a key and a value that holds itself; JSON allows neither
        return json.dumps(str(value))


def stored_page_source(tx: sqlite3.Connection) -> Callable[[str], bytes | None]:
    """The bytes of each page that the store holds."""
    def source(path: str) -> bytes | None:
        row = tx.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return None if row is None else bytes(row[0])
    return source


def _owed_page_source(tx: sqlite3.Connection, root: Path) -> Callable[[str], bytes | None]:
    """`stored_page_source`, and the file of a page that the store does not own. A page that the store owns has no other
    source: its file can still be on disk after the store removed it."""
    from . import ownership, read

    stored = stored_page_source(tx)

    def source(path: str) -> bytes | None:
        if ownership.classify(path) is ownership.Ownership.PAGE:
            return stored(path)
        found = read.file_source(root, path)
        return None if found is None else found[0]
    return source


def _binary_debt(conn: sqlite3.Connection, limit: int) -> list[str]:
    """The owed binaries, oldest key first."""
    return [key.removeprefix(BINARY_KEY) for (key,) in conn.execute(
        f"SELECT key FROM {OWED} WHERE key >= '{BINARY_KEY}' AND key < '{BINARY_KEY[:-1]}0' ORDER BY key LIMIT ?",
        (limit,),
    )]


def _embedding_pages(conn: sqlite3.Connection, names: Iterable[str], condition: str) -> set[str]:
    """The pages whose text names a file by one of `names`, for every reader that takes a file's classes from them.

    `condition` says which rows `d` of the graph's index count. The graph holds no row for a page in the trash or for a
    file that the store does not own, so what such a page names comes from its lineage (`_text_claims`)."""
    from ..governance import trusted_views

    wanted = sorted(names)
    # A guarded reader may read the graph only through its trusted views.
    links = trusted_views.source(conn, "graph_dependencies")
    return {page for (page,) in conn.execute(
        f"SELECT source_path FROM {links} d WHERE {condition} AND lookup_key IN (SELECT value FROM json_each(?1)) "
        "UNION SELECT i.key FROM json_each(?2) j "
        "CROSS JOIN sensitivity_claims c ON c.lookup_key = j.value AND c.reverse = 0 "
        "JOIN sensitivity_items i ON i.item_id = c.stater WHERE i.retired = 0",
        (json.dumps(wanted), json.dumps([TEXT_KEY + name for name in wanted])),
    )}


def _binary_owners(conn: sqlite3.Connection, path: str, names: Iterable[str]) -> set[str]:
    """The pages that own a binary: its companions, and the pages whose body links name it.

    The index includes plain body links alongside embeds. Conservatively inherit from both."""
    from .. import originals

    return {*originals.companion_paths(path), *_embedding_pages(conn, names, "d.body_link = 1")}


def _derive_binaries(tx: sqlite3.Connection, paths: Iterable[str]) -> None:
    """Derive binary owners from companion paths and the graph's body-link index.

    A removed binary's delete retired its classes and kept what its owners give it (`keep_removed_binaries`), so its
    item goes at once."""
    batch = _Batch(tx)
    for path in paths:
        key = BINARY_KEY + path
        record = tx.execute("SELECT sha256 FROM store_binaries WHERE path = ?", (path,)).fetchone()
        if record is None:
            _remove(batch, key)
        else:
            item = _item(tx, key)
            names = page_names(path, None, None, ())
            _set_names(batch, item, names)
            _set_claims(batch, item, {(PATH_KEY + owner, 0): owner for owner in _binary_owners(tx, path, names)})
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


def manifest_links(text: str, schema_json: str) -> tuple[LinkDeclaration, ...] | None:
    """All link declarations before the claim rules select them, or None for an unversioned manifest."""
    from .. import structured_collections as collections
    from .. import vault

    data, _, _ = vault.parse_frontmatter(text, strict=True)
    if "schema_version" not in data:
        return None
    schema = collections._parse_schema(data["schema_version"], json.loads(schema_json))
    return collections.declared_links(schema)


class _Collections:
    """Each collection's link fields that carry an inheriting relation, and the page that shows every row, read once."""

    def __init__(self, tx: sqlite3.Connection, rules: ClaimRules) -> None:
        self.tx, self.rules = tx, rules
        self._held: dict[str, tuple[tuple[LinkDeclaration, ...], str | None]] = {}
        self._shown: dict[str, Claims] = {}
        self._editions: dict[tuple[str, int], tuple[LinkDeclaration, ...] | None] = {}
        self._floors: dict[str, dict[str, list[int]]] = {}

    def floors(self, cid: str, start: int, end: int, held: frozenset[str]) -> set[str]:
        """The classes that the floors of manifest versions `start` up to `end` of `cid` held, read once per collection.

        Every call on one instance passes the same `held`: a derivation reads one registry.
        """
        found = self._floors.get(cid)
        if found is None:
            # A row spans a version range. Index versions by class once instead of rescanning every edition per row.
            found = self._floors[cid] = {}
            for version, metadata in self.tx.execute(
                "SELECT manifest_version, governance_json FROM collection_manifests "
                "WHERE collection_id = ? ORDER BY manifest_version", (cid,),
            ):
                for name in _row_own(metadata, held):
                    found.setdefault(name, []).append(version)
        return {name for name, versions in found.items() if bisect_left(versions, start) < bisect_left(versions, end)}

    def prefetch(self, ids: Iterable[str]) -> None:
        """Read each distinct current manifest once, even when every pending row belongs to a different collection."""
        from ..collection_store import governance

        wanted = sorted(set(ids) - self._held.keys())
        if not wanted:
            return
        for cid, edition, manifest, source, layout, view, text, schema_json in self.tx.execute(
            "SELECT j.value, c.manifest_version, c.manifest_path, c.source_path, c.layout, c.view_mode, "
            "m.manifest_text, m.schema_json FROM json_each(?) j "
            "LEFT JOIN collections c ON c.collection_id = j.value "
            "LEFT JOIN collection_manifests m ON m.collection_id = c.collection_id "
            "AND m.manifest_version = c.manifest_version", (json.dumps(wanted),),
        ):
            fields = None if text is None else self._fields(text, schema_json)
            if edition is not None:
                self._editions[cid, edition] = fields
            # A summary or a log shows every row of its collection on one page.
            shared = governance.shared_row_path((manifest, source, layout, view)) if edition is not None else None
            self._held[cid] = fields or (), shared
            self._shown[cid] = _shown_claims(cid, shared, manifest)

    def shown(self, cid: str) -> Claims:
        """The claims of each row of collection `cid` on the page that shows all its rows (`_shown_claims`)."""
        self.of(cid)
        return self._shown[cid]

    def of(self, cid: str) -> tuple[tuple[LinkDeclaration, ...], str | None]:
        """The inheriting link fields of collection `cid`, and the page that shows all its rows, if one does."""
        if cid not in self._held:
            self.prefetch((cid,))
        return self._held[cid]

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
        links = manifest_links(text, schema_json)
        return tuple(link for link in links or () if self.rules.inherits(link.relation))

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


def _shown_claims(cid: str, shared: str | None, manifest: str | None) -> Claims:
    """The claims of a row of collection `cid` on `shared`, the page that shows every row of it. That page discloses
    each row, so it holds each row's classes, and the claims put them there.

    A summary's page is the manifest, which carries the identity of its collection. So the claims name it by its exact
    path and by that identity: a copy of it and a page whose folder the owner renamed outside the store show the rows
    too, and they hold the classes. The page of another collection does not, though it has the same file name.

    A log carries no identity of its collection. Its rows keep the claim by the file name, which withholds a copy of
    the log and also each other page of that name.
    """
    from .. import epistemic_graph, memory_refs

    if shared is None:
        return {}
    claims: Claims = {(PATH_KEY + shared, 1): shared}
    identity = ref_key(memory_refs.memory_ref(cid)) if shared == manifest else None
    if identity is not None:
        claims[identity, 1] = shared
    else:
        claims.update({(key, 1): shared for key in epistemic_graph.dependency_keys_for_page(shared, None)})
    return claims


def _row_names(cid: str, item_key: str, view_path: str | None, title: str | None, shared: str | None) -> set[str]:
    """A row answers to its canonical refs and to the names of its own view page."""
    from .. import structured_collections as collections

    # Both native row refs spell a row by collection and key; a collection is of one profile, so one name is dead.
    refs = (collections.record_ref(cid, item_key), collections.plan_ref(cid, item_key))
    names = {key for key in map(ref_key, refs) if key is not None}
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
    for start in range(0, len(row_ids), TICK_ITEMS):
        chunk = row_ids[start:start + TICK_ITEMS]
        rows = {rid: fields for rid, *fields in tx.execute(
            "SELECT r.row_id, r.collection_id, r.item_key, r.row_version, r.values_json, r.body, r.encoding, "
            "r.view_path, r.governance_json, e.dependency_current_complete, "
            f"{_ROW_ORIGIN}, c.manifest_version FROM json_each(?) j CROSS JOIN item_rows r ON r.row_id = j.value "
            f"JOIN collections c ON c.collection_id = r.collection_id {_ROW_ORIGIN_JOIN}"
            " LEFT JOIN version_identity v ON v.row_id = r.row_id AND v.row_version = r.row_version "
            "LEFT JOIN audit_effects e ON e.txn_id = v.txn_id AND e.row_id = r.row_id AND e.version_after = r.row_version",
            (json.dumps(chunk),),
        )}
        known.prefetch(row[0] for row in rows.values())
        for row_id in chunk:
            if (found := rows.get(row_id)) is None:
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
        historical_floors |= known.floors(cid, max(created_manifest, int(previous_manifest or 0) + 1), manifest, held)
    values, body = _version_payload(tx, row_id, version, encoding, values_json, body) if fields else ({}, body)
    own = set(_row_own(governance_json, held))
    complete, refs = _source_facts(sources_complete, body)
    if values is None or not complete:
        own.add(sensitivity_classes.UNKNOWN)
    claims = _version_claims(tx, fields, row_id, version, values or {}, rules=known.rules, legacy_refs=refs)
    title = tx.execute("SELECT title FROM pages WHERE path = ?", (view_path,)).fetchone() if view_path != shared else None
    names = _row_names(cid, item_key, view_path, title[0] if title else None, shared)
    claims.update(known.shown(cid))
    _set_names(batch, item, names)
    _set_claims(batch, item, claims)
    _set_own(batch, item, own)
    tx.execute("UPDATE sensitivity_items SET content = ? WHERE item_id = ?", (f"{version}:{manifest}", item))
    lost_own = (earlier_own | historical_floors) - set(own)
    lost_claims = {claim: target for claim, target in earlier_claims.items() if claim not in claims}
    if lost_own or lost_claims:
        companion = _item(tx, history_key(row_id))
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


def collection_debt(conn: sqlite3.Connection, collection_id: str, limit: int) -> list[int]:
    """The rows of `collection_id` that owe their lineage proof, at most `limit`; none in a store without lineage."""
    if not owner_tables_present(conn):
        return []
    # CROSS JOIN keeps the owed keys as the outer loop: debt is drained, while a collection only grows.
    return [row[0] for row in conn.execute(
        f"SELECT r.row_id FROM {OWED} o CROSS JOIN item_rows r "
        f"ON r.row_id = CAST(substr(o.key, {len(ROW_KEY) + 1}) AS INTEGER) "
        f"WHERE o.key >= '{ROW_KEY}' AND o.key < '{ROW_KEY[:-1]}0' AND r.collection_id = ? LIMIT ?",
        (collection_id, limit),
    )]


def prove_owed_rows(tx: sqlite3.Connection, root: Path, collection_id: str, limit: int) -> None:
    """Settle a restricted write's row proofs in its transaction before checking the result.

    Only this collection's owed rows count against `limit`, so a backlog elsewhere does not hold its writes back
    (design D4).
    """
    owed = collection_debt(tx, collection_id, limit + 1)
    if not owed or len(owed) > limit:
        return  # The store thread handles a backlog outside the write's budget.
    # A row more than one version past its proof is the tick's. Revisions are not bounded: one that changes no row
    # input owes no row, so a row's proof may trail the manifest by many, and `_Collections.floors` reads them once.
    rows = [row[0] for row in tx.execute(
        "SELECT r.row_id FROM json_each(?) o CROSS JOIN item_rows r ON r.row_id = o.value "
        f"LEFT JOIN sensitivity_items prior ON prior.key = '{ROW_KEY}' || r.row_id "
        "WHERE r.collection_id = ? AND r.row_version - COALESCE(CAST(prior.content AS INTEGER), 0) <= 1",
        (json.dumps(owed), collection_id),
    )]
    if not rows:
        return
    with _owner_lineage_inputs(root):
        rules = _owner_rules(root)
        if unsettled(tx, rules.digest()) is not None:
            return
        held = _owner_held(root)
    derive_rows(tx, root, rows, rules=rules, held=held)


_LINKS_STAMP = "sensitivity_links:"
_LINKS_PENDING = (
    "SELECT c.collection_id, c.manifest_version, m.value, c.manifest_path FROM collections c "
    "LEFT JOIN store_meta m ON m.key = ? || c.collection_id "
    "WHERE (m.value IS NULL OR substr(m.value, 1, instr(m.value, ':') - 1) != CAST(c.manifest_version AS TEXT))"
)


def owe_changed_collections(
    tx: sqlite3.Connection, known: _Collections, collection_id: str | None = None,
) -> None:
    """Owe every row of a collection whose inheriting link fields or showing page changed since its rows derived, and
    each page of a changed collection that can count as a copy no longer, or from now on (`_row_copies`)."""
    from .. import memory_refs

    if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collections'").fetchone() is None:
        return
    sql, args = _LINKS_PENDING, (_LINKS_STAMP,)
    if collection_id is not None:
        sql, args = sql + " AND c.collection_id = ?", (*args, collection_id)
    for cid, version, stamp, manifest in tx.execute(sql, args).fetchall():
        # The durable version finds changed headers. Only a different claim digest owes their rows.
        links = known.digest(cid)
        if stamp is None or stamp.partition(":")[2] != links:
            _owe_rows(tx, cid)
            # What shows the rows of the collection now decides whether a page with its identity is a copy.
            pages = [key for (key,) in tx.execute(
                "SELECT i.key FROM sensitivity_names n JOIN sensitivity_items i ON i.item_id = n.item_id "
                "WHERE n.lookup_key = ? AND i.retired = 0 AND (i.key < '/' OR i.key >= '0')",
                (ref_key(memory_refs.memory_ref(cid)),),
            )]
            # So does a page in its folder that names one of its rows and not the collection.
            folder = manifest.rpartition("/")[0]
            pages += [key for (key,) in tx.execute(
                "SELECT key FROM sensitivity_items i WHERE key >= ? AND key < ? AND retired = 0 AND NOT EXISTS("
                f"SELECT 1 FROM sensitivity_support s WHERE s.item_id = i.item_id AND s.basis = '{OWN}' AND s.class = ?)",
                (f"{folder}/", f"{folder}0", sensitivity_classes.UNKNOWN),
            )]
            # A file that a collection keeps is no copy. If it counted as one before, the statement below owes it.
            tx.executemany(f"INSERT OR IGNORE INTO {OWED}(key) VALUES (?)", [
                (key,) for key in sorted(set(pages) - _kept_by_collections(tx, pages))
            ])
        # A page counted as a copy until its collection came, or moved with its folder, to the page's path. The page of a
        # refused row stays one (`_kept_by_collections`).
        tx.execute(
            f"INSERT OR IGNORE INTO {OWED}(key) SELECT i.key FROM sensitivity_items i JOIN sensitivity_support s "
            f"ON s.item_id = i.item_id AND s.basis = '{OWN}' AND s.class = ?1 WHERE i.key IN ("
            "SELECT path FROM projection_state WHERE collection_id = ?2 AND kind != 'held' "
            "UNION SELECT view_path FROM items WHERE collection_id = ?2 AND view_path IS NOT NULL "
            "UNION SELECT manifest_path FROM collections WHERE collection_id = ?2 "
            "UNION SELECT source_path FROM collections WHERE collection_id = ?2)", (sensitivity_classes.UNKNOWN, cid),
        )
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
    when it is reachable along edges from an `own` holder, from a retired name it claims, from a retired claim
    on a name it answers to, or from a holder outside the cone. The rest lose it, so a cycle with no such
    support loses the class whole.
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
    # CROSS JOIN reads the citers of each item of the cone. A plain join reads every holder of the class for each one.
    tx.execute(
        "INSERT INTO temp.sensitivity_cone(id, kept) "
        "WITH RECURSIVE cone(id) AS (SELECT ?1 UNION SELECT e.citer FROM cone CROSS JOIN sensitivity_edges e "
        "ON e.target = cone.id CROSS JOIN sensitivity_support s ON s.item_id = e.citer AND s.class = ?2) "
        "SELECT id, 0 FROM cone",
        (item, cls),
    )
    # Seeds: an own holder, a holder that claims a retired name of the class, a holder that a retired claim of the
    # class names, a citer of a holder outside the cone.
    tx.execute(
        "UPDATE temp.sensitivity_cone SET kept = 1 WHERE "
        f"EXISTS (SELECT 1 FROM sensitivity_support s WHERE s.item_id = id AND s.class = ?1 AND s.basis = '{OWN}') "
        f"OR EXISTS (SELECT 1 FROM sensitivity_claims c JOIN {RETIRED} r ON r.lookup_key = c.lookup_key "
        "WHERE c.stater = id AND c.reverse = 0 AND r.reverse = 0 AND r.class = ?1) "
        f"OR EXISTS (SELECT 1 FROM sensitivity_names n JOIN {RETIRED} r ON r.lookup_key = n.lookup_key "
        "WHERE n.item_id = id AND r.reverse = 1 AND r.class = ?1) "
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


def page_debt(conn: sqlite3.Connection, limit: int) -> list[str]:
    """The pages that owe their lineage, by path: filtering reads refuse until each has it."""
    return [row[0] for row in conn.execute(
        f"SELECT key FROM {OWED} WHERE key < '/' OR key >= '0' ORDER BY key LIMIT ?", (limit,),
    )]


def unread_pages(conn: sqlite3.Connection, limit: int, marks: str = _UNREAD_MARKS) -> list[str]:
    """The first `limit` files, by path, that the last try could not read, or that have others of these `marks`."""
    return [row[0].partition(":")[2] for row in conn.execute(f"SELECT key FROM {marks} ORDER BY key LIMIT ?", (limit,))]


def _retry_due(conn: sqlite3.Connection) -> bool:
    """Whether the next batch tries again what could not be read, files and placements: none was tried just now.

    A batch that reads every file it tries leaves no new time, so the next one goes on at once. A clock that was set back
    leaves times in the future, which say nothing."""
    now = time.time_ns()
    marks, last = conn.execute(
        f"SELECT COUNT(*), MAX(CAST(value AS INTEGER)) FILTER (WHERE CAST(value AS INTEGER) <= ?) FROM {_RETRY_MARKS}",
        (now,),
    ).fetchone()
    return marks > 0 and (last is None or now - last >= UNREAD_WAIT_SECONDS * 10**9)


def _owed_pages(conn: sqlite3.Connection, limit: int) -> list[str]:
    """The next pages to derive: those that owe it, then those with a mark to try again: first the ones whose time is in
    the future, then the one that waited longest. So such a page holds no other one back."""
    owed = page_debt(conn, limit)
    if len(owed) == limit or not _retry_due(conn):
        return owed
    return list(dict.fromkeys((*owed, *(row[0].partition(":")[2] for row in conn.execute(
        f"SELECT key FROM {_RETRY_MARKS} ORDER BY CAST(value AS INTEGER) <= ?, CAST(value AS INTEGER), key LIMIT ?",
        (time.time_ns(), limit - len(owed)),
    )))))


def _derive_owed(
    tx: sqlite3.Connection, root: Path, limit: int, over: Callable[[], bool], failed: list[Exception], *,
    rules: ClaimRules, held: frozenset[str],
) -> int:
    """Try at most `limit` of the `_owed_pages`, each alone (`_derive_alone`), and at least one: it ends when it is
    `over`. Returns how many it tried.

    A page keeps its debt when storage fails, which waits in `failed` and ends the part.
    """
    source = _owed_page_source(tx, root)
    before, tried = len(failed), 0
    for path in _owed_pages(tx, limit):
        if len(failed) > before or tried and over():
            break
        with _on_its_own(tx, failed):
            _derive_alone(tx, root, path, source, rules=rules, held=held)
        tried += 1
    return tried


def rebuild(tx: sqlite3.Connection, root: Path, *, temp: bool = False) -> None:
    """Derive the lineage of every page and binary, queue Records rows, and set the readiness mark.

    Its pages are those of the registry pass (`rederive.page_domain`), so also the files that an index holds and the
    store does not own, and each page that has an item. Migration and a claim-rules change run it. Retired names stay:
    they are durable store data.
    `temp` says that the tables are private copies (`create_schema`), which carry no naming proof.
    """
    from . import rederive

    # An index can miss a file: it drops the rows of one that it could not read.
    known = [row[0] for row in tx.execute(
        "SELECT key FROM main.sensitivity_items WHERE retired = 0 AND (key < '/' OR key >= '0')",
    )]
    for table in TABLES:
        tx.execute(f"DELETE FROM {table}")  # noqa: S608 - closed table names
    tx.execute(f"DELETE FROM {OWED} WHERE key < '/' OR key >= '0'")
    if not temp:
        prove_name_rule(tx)
    rules = claim_rules(root)
    held = frozenset(sensitivity_classes.held_keys(root))
    paths = sorted({row[0] for row in tx.execute(rederive.page_domain(tx))}.union(known, unread_pages(tx, -1)))
    source = _owed_page_source(tx, root)
    # Chunks bound the bytes held at once; a claim between chunks resolves when its target takes its names.
    for start in range(0, len(paths), _REBUILD_PAGES):
        chunk = paths[start:start + _REBUILD_PAGES]
        raised: list[Exception] = []
        with _on_its_own(tx, raised):
            derive_pages(tx, root, chunk, source, rules=rules, held=held)
        if raised:
            for path in chunk:  # The page that raised fails alone.
                _derive_alone(tx, root, path, source, rules=rules, held=held)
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


def start_again(tx: sqlite3.Connection) -> None:
    """Leave a carried store, whose lineage tables are new and empty, as the first owner pass leaves one.

    The page pass derives the pages, and the store thread the binaries and the Records rows that owe a debt here.
    """
    tx.execute("DELETE FROM store_meta WHERE key IN (?, ?, ?, ?)", (READY, DIGEST, NAME_PROOF, PAGES_STAMP))
    tx.execute(f"DELETE FROM store_meta WHERE key >= '{ROWS_STAMP}' AND key < '{ROWS_STAMP[:-1]};'")
    tx.execute(f"DELETE FROM {_RETRY_MARKS}")
    owe_every_binary(tx)
    owe_every_row(tx)
    prove_name_rule(tx)


def generation(conn: sqlite3.Connection, key: str) -> int | None:
    """The item's lineage generation, which a stored scope set records; None for a store without lineage tables."""
    batch = _CONN.get()
    if batch is not None and batch[0] is conn and key in batch[1]:
        return batch[1][key].generation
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


def retired_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every retired name and retired claim with its class, for the export that a rollback writes beside the audit
    trail."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (RETIRED,)).fetchone() is None:
        return []
    return [
        {"lookup_key": key, "class": cls, "reverse": reverse, "name_id": name_id or None}
        for key, cls, reverse, name_id in conn.execute(
            f"SELECT lookup_key, class, reverse, name_id FROM {RETIRED} ORDER BY lookup_key, reverse, name_id, class",
        )
    ]


def _names_of_path(key: str) -> set[str]:
    """The names that `NAME_RULE` gives an item for one name that it has or left; none for a name that is no path.

    The exact path of a page (`PATH_KEY`) says which of its names are paths, so a title is never cut: a page titled
    `TCP/IP` gets no name `ip`. An older path of a page, a file and a row's view page have no exact path, but each has
    its full path, which starts with the managed root's folder (`_full_path`). In a vault whose managed root is the
    vault root, nothing tells such a path from a title that holds a slash, so every name with a slash is cut there: that
    can only withhold a citer too many.
    """
    from .. import kbdir

    if key.startswith(PATH_KEY):
        return _path_names(key.removeprefix(PATH_KEY))
    if key.startswith("\x00") or not (_full_path(key) or kbdir.bound().layout is kbdir.Layout.ROOT):
        return set()
    return _trailing(key) - {""}


def _keys_again(key: str, reverse: int) -> set[str]:
    """The keys that `NAME_RULE` gives for one key that a removed item left: a name, or with `reverse` a claim's key.

    An older release took `.md` off a link once and in lower case alone, so a claim's key can still end in it.
    """
    if not reverse:
        return _names_of_path(key)
    return set() if key.startswith(_UNTYPED) else _link_keys(key)


#: The rows that one transaction of the naming pass reads. It parses no page, so it takes more than a tick derives.
NAME_ITEMS = 256
#: The claims on one item that the pass gives their edges before it looks at the time again.
NAME_CLAIMS = 256


def _never() -> bool:
    return False


def _name_items(batch: _Batch, after: int | None, over: Callable[[], bool]) -> int | None:
    """Give each stored item the names of every path that it has or had, and the claim keys of its stored targets.

    A name brings its waiting citers the item's classes. A binary's owners are read again, because an owner that embeds
    it by a trailing path states no claim on it. A claim key that `NAME_RULE` no longer gives stays until its item is
    derived, which can only withhold too much: two targets of an item can share a key, and only its source tells
    whether one of them still gives it. A row's claim on the page that shows its collection is the exception, because
    it is the one claim that a row states in reverse alone, and the store says which claims replace it
    (`_shown_claims`). Once those stand, its other keys go: by the file name among them each page of that name would
    take the classes of every row of every collection. They stay for a row whose collection moved since it was derived;
    the row ticks derive that row again.

    The relations of a page without graph rows are in its text, which this pass does not read. Such a page gets a debt
    row, so the ticks after the pass derive it, and filtering reads refuse until they have. So does the item that an
    earlier release left at the old path of a page that moved, and a page of the registry pass without an item, such as
    a file that a migration of an earlier release left out. No other page owes anything, and no page that this rule
    derived already (`_text_claims`), so a pass that starts again adds no debt. One kind more owes a derivation: a copy
    of record text among the store's own pages, which an earlier release took for an ordinary page
    (`_record_copies`).

    An item takes its names after the claims that wait for them have their edges. When the part is `over` between those,
    the item stays the next one, and the claims without an edge show what is left.
    """
    from . import ownership, rederive

    tx = batch.tx
    items = tx.execute(
        "SELECT item_id, key, retired FROM sensitivity_items WHERE item_id > ? ORDER BY item_id LIMIT ?",
        (after or 0, NAME_ITEMS),
    ).fetchall()
    if items and after is None:
        tx.execute(f"INSERT OR IGNORE INTO {OWED}(key) SELECT path FROM ({rederive.page_domain(tx)}) p "
                   "WHERE NOT EXISTS (SELECT 1 FROM sensitivity_items i WHERE i.key = p.path)")
    after = after or 0
    tx.executemany(f"INSERT OR IGNORE INTO {OWED}(key) VALUES (?)", [
        (path,) for path in _record_copies(tx, [key for _, key, retired in items if not retired])
    ])
    shown = _shown_by_row(tx, [key for _, key, _ in items if key.startswith(ROW_KEY)])
    for item, key, retired in items:
        held = {row[0] for row in tx.execute("SELECT lookup_key FROM sensitivity_names WHERE item_id = ?", (item,))}
        stated: Claims = {(row[0], row[1]): row[2] for row in tx.execute(
            "SELECT lookup_key, reverse, target FROM sensitivity_claims WHERE stater = ?", (item,))}
        claims: Claims = {}
        replaced: list[tuple[str, int]] = []
        if key.startswith(BINARY_KEY):
            path = key.removeprefix(BINARY_KEY)
            names = _path_names(path)
            claims = {(PATH_KEY + owner, 0): owner for owner in _binary_owners(tx, path, names)}
        else:
            names = set().union(*map(_names_of_path, held))
            if of_page := shown.get(key):
                claims.update(of_page)
                targets = set(of_page.values())
                replaced = [claim for claim, target in stated.items()
                            if claim[1] and (claim[0], 0) not in stated and target in targets]
            for target, reverse in dict.fromkeys(
                (target, claim[1]) for claim, target in stated.items() if claim not in replaced
            ):
                _claim(claims, target, reverse=bool(reverse))
            if not retired and not key.startswith("/") and (TEXT_KEY, 0) not in stated:
                tx.execute(
                    f"INSERT OR IGNORE INTO {OWED}(key) SELECT ?1 WHERE NOT EXISTS("
                    "SELECT 1 FROM graph_dependency_coverage WHERE source_path = ?1) AND "
                    "(?2 OR NOT EXISTS(SELECT 1 FROM store_pages WHERE path = ?1))", (key, ownership.is_markdown(key)),
                )
        while _cite_waiting(batch, [(name, item) for name in names - held], NAME_CLAIMS):
            if over():
                return after
        _add_names(batch, item, names - held)
        _add_claims(batch, item, {claim: target for claim, target in claims.items() if claim not in stated})
        _drop_claims(batch, item, [claim for claim in replaced if claim not in claims])
        after = item
        if over():
            return after
    return after if len(items) == NAME_ITEMS else None


def _record_copies(tx: sqlite3.Connection, keys: list[str]) -> list[str]:
    """Those of the store's own pages at `keys` that copy record text and do not count as unknown."""
    from ..record_formats import RECORD_TEXT_SIGNS as signs

    found = tx.execute(
        "SELECT p.path, p.body FROM json_each(?) j JOIN store_pages p ON p.path = j.value "
        f"WHERE ({' OR '.join('instr(p.body, ?)' for _ in signs)}) AND NOT EXISTS("
        "SELECT 1 FROM sensitivity_items i JOIN sensitivity_support s ON s.item_id = i.item_id "
        f"WHERE i.key = p.path AND s.basis = '{OWN}' AND s.class = ?)",
        (json.dumps(keys), *signs, sensitivity_classes.UNKNOWN),
    ).fetchall()
    copies = _row_copies(tx, {path: _header_parse(path, bytes(body)) for path, body in found})
    return [path for path, _ in found if path in copies]


def _shown_by_row(tx: sqlite3.Connection, keys: list[str]) -> dict[str, Claims]:
    """The claims of each Records row at `keys` on the page that shows its collection now (`_shown_claims`)."""
    from ..collection_store import governance

    if not keys:
        return {}
    known: dict[str, Claims] = {}
    found: dict[str, Claims] = {}
    for key, cid, manifest, source, layout, view in tx.execute(
        "SELECT j.value, c.collection_id, c.manifest_path, c.source_path, c.layout, c.view_mode FROM json_each(?) j "
        f"CROSS JOIN item_rows r ON r.row_id = CAST(substr(j.value, {len(ROW_KEY) + 1}) AS INTEGER) "
        "JOIN collections c ON c.collection_id = r.collection_id", (json.dumps(keys),),
    ):
        if cid not in known:
            known[cid] = _shown_claims(cid, governance.shared_row_path((manifest, source, layout, view)), manifest)
        found[key] = known[cid]
    return found


def _name_retired(batch: _Batch, after: str | None, over: Callable[[], bool]) -> str | None:
    """Keep the classes of removed items under the names and claims that the rule gives for those that they left.

    A new one waits to spread (`pending`), so the overlay withholds the items that it reaches until a tick has given
    them the class.
    """
    keys = [row[0] for row in batch.tx.execute(
        f"SELECT DISTINCT lookup_key FROM {RETIRED} WHERE lookup_key > ? AND name_id = '' ORDER BY lookup_key LIMIT ?",
        (after or "", NAME_ITEMS),
    )]
    for key in keys:
        batch.tx.executemany(
            f"INSERT OR IGNORE INTO {RETIRED}(lookup_key, reverse, class, pending) SELECT ?, reverse, class, 1 "
            f"FROM {RETIRED} WHERE lookup_key = ? AND reverse = ? AND name_id = ''",
            [(new, key, reverse) for reverse in (0, 1) for new in sorted(_keys_again(key, reverse))],
        )
        if over():
            return key
    return keys[-1] if len(keys) == NAME_ITEMS else None


def _name_removals(batch: _Batch, after: str | None, over: Callable[[], bool]) -> str | None:
    """Give each removal the names and claims that the rule gives for those that its item left.

    A pending removal gets them in its inputs. One that holds the unknown marker gives each new one a name of its own
    for the owner to assess, with the classes that it holds now.
    """
    tx = batch.tx
    removals = tx.execute(
        f"SELECT removal_id, inputs FROM {REMOVALS} WHERE removal_id > ? ORDER BY removal_id LIMIT ?",
        (after or "", NAME_ITEMS),
    ).fetchall()
    for removal, inputs in removals:
        if inputs is not None:
            kept = json.loads(inputs)
            left = {(key, int(reverse)) for key, reverse in kept["names"]}
            left |= {(new, reverse) for key, reverse in left for new in _keys_again(key, reverse)}
            claims = set(kept["claims"]).union(*(_keys_again(key, 1) for key in kept["claims"]))
            tx.execute(
                f"UPDATE {REMOVALS} SET inputs = json_set(inputs, '$.names', json(?), '$.claims', json(?)) "
                "WHERE removal_id = ?",
                (json.dumps(sorted(left)), json.dumps(sorted(claims)), removal),
            )
        else:
            _name_unknown(tx, removal)
        if over():
            return removal
    return removals[-1][0] if len(removals) == NAME_ITEMS else None


def _name_unknown(tx: sqlite3.Connection, removal: str) -> None:
    """`_name_removals` for the names and claims that one settled removal lists for the owner."""
    held: dict[tuple[str, int], set[str]] = {}
    for key, reverse, cls in tx.execute(
        f"SELECT u.lookup_key, u.reverse, r.class FROM {RETIRED_UNKNOWN} u LEFT JOIN {RETIRED} r "
        "ON r.lookup_key = u.lookup_key AND r.reverse = u.reverse AND r.name_id = u.name_id WHERE u.removal_id = ?",
        (removal,),
    ):
        held.setdefault((key, reverse), set()).update(() if cls is None else (cls,))
    added: dict[tuple[str, int], set[str]] = {}
    for (key, reverse), classes in held.items():
        # A name that the owner assessed as holding no class leaves nothing to keep.
        for new in _keys_again(key, reverse) if classes else ():
            if (new, reverse) not in held:
                added.setdefault((new, reverse), set()).update(classes)
    for (key, reverse), classes in sorted(added.items()):
        name_id = uuid.uuid4().hex
        tx.execute(
            f"INSERT INTO {RETIRED_UNKNOWN}(lookup_key, reverse, removal_id, name_id) VALUES (?, ?, ?, ?)",
            (key, reverse, removal, name_id),
        )
        tx.executemany(
            f"INSERT INTO {RETIRED}(lookup_key, reverse, class, name_id, pending) VALUES (?, ?, ?, ?, 1)",
            [(key, reverse, cls, name_id) for cls in sorted(classes)],
        )
    tx.execute(
        f"UPDATE {REMOVALS} SET unresolved = unresolved + ? WHERE removal_id = ?",
        (sum(sensitivity_classes.UNKNOWN in classes for classes in added.values()), removal),
    )


#: Items come first, so an item that goes during the pass leaves its names to a later step.
_NAME_STEPS = (_name_items, _name_retired, _name_removals)


def _name_again(tx: sqlite3.Connection, over: Callable[[], bool] = _never) -> None:
    """Run the next part of the pass that gives stored lineage the names of `NAME_RULE`. It ends when it is `over`,
    asked after each item and after each group of the claims on one item (`NAME_CLAIMS`).

    The pass only adds, but for the claims that `_name_items` names. It derives no item: it reads no page and leaves
    each item's `content`, so an item that was not proven stays so. The triggers make every later lineage write delete
    the position, also a write of a release that knows neither the position nor the rule. The pass then starts again
    and adds only what is missing.
    """
    position = _name_position(tx)
    if position is None:
        return
    step, after = position
    for name, event in _name_rule_triggers():
        tx.execute(
            f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} "
            f"BEGIN DELETE FROM store_meta WHERE key = '{NAME_PROOF}'; END"
        )
    batch = _Batch(tx)
    after = _NAME_STEPS[step](batch, after, over)
    batch.named = json.dumps([NAME_RULE, step + (after is None), after])
    _finish(batch)


def prove_name_rule(tx: sqlite3.Connection) -> None:
    """Run the whole naming pass at once, for a store whose lineage tables are empty: only removed items left names."""
    while _name_position(tx) is not None:
        _name_again(tx)


def _name_rule_due(conn: sqlite3.Connection) -> bool:
    """Whether the naming pass has work in a store whose first lineage pass has ended."""
    ready = conn.execute("SELECT 1 FROM store_meta WHERE key = ? AND value = '1'", (READY,)).fetchone()
    return ready is not None and _name_position(conn) is not None


def mark_ready(tx: sqlite3.Connection, digest: str) -> None:
    """Record that every page derived under the claim rules of `digest`; rows derived under others owe a new one."""
    if not owner_tables_present(tx):
        return
    before = tx.execute("SELECT value FROM store_meta WHERE key = ?", (DIGEST,)).fetchone()
    if before is not None and before[0] != digest:
        owe_every_row(tx)
    tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (DIGEST, digest))
    tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, '1')", (READY,))


def _due(conn: sqlite3.Connection) -> bool:
    """Whether a tick has work besides pending removals: debt to derive, a recheck, or a retired class to spread."""
    return bool(conn.execute(
        f"SELECT EXISTS(SELECT 1 FROM sensitivity_work) OR EXISTS(SELECT 1 FROM {RETIRED} WHERE pending = 1) "
        f"OR EXISTS(SELECT 1 FROM {OWED})",
    ).fetchone()[0])


def _removals_waiting(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute(f"SELECT EXISTS(SELECT 1 FROM {REMOVALS} WHERE inputs IS NOT NULL)").fetchone()[0])


#: The items one tick derives or rechecks: a tick holds the store thread, so it stays within a derivation slice.
TICK_ITEMS = 64


def pending(conn: sqlite3.Connection, root: Path, *, retries: bool = True) -> str:
    """Whether the lineage tick has work: `ready` for work it can do now or stale claim rules, `waiting` while its only
    work is pending removals that wait for other saves (`_plan_removals`), `idle` otherwise. `retries` counts the files
    that it only tries again (`_retry_due`): they owe nothing.

    It reads only, so a tick with nothing to do opens no writer. A store whose owner pass has not created the
    lineage tables, or whose pass still runs, waits for it: the pass derives every page and sets the mark.
    """
    from . import rederive

    if not owner_tables_present(conn):
        return rederive.IDLE
    if (_due(conn) or retries and _retry_due(conn) or _name_rule_due(conn) or _collections_moved(conn)
            or _rules_moved(conn, root)):
        return rederive.READY
    if not _removals_waiting(conn):
        return rederive.IDLE
    return rederive.READY if _plan_removals(conn, root, TICK_ITEMS).batch else rederive.WAITING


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


@contextmanager
def _on_its_own(tx: sqlite3.Connection, failed: list[Exception]) -> Iterator[None]:
    """One part of a lineage batch: when it fails, its writes go and its error waits in `failed`, and the batch goes on.
    """
    tx.execute("SAVEPOINT sensitivity_part")
    try:
        yield
    except Exception as error:  # noqa: BLE001 - `settle` raises it once the other parts are stored
        tx.execute("ROLLBACK TO sensitivity_part")
        failed.append(error)
    tx.execute("RELEASE sensitivity_part")


def settle(
    root: Path, writer, *, deadline: float | None = None, stop: Callable[[], bool] | None = None,
) -> str:
    """Run one bounded lineage batch on the store thread, then use any remaining budget for rechecks.

    A part of the naming pass and the owed pages also end at `deadline`, or once `stop` is true, such as when a request
    waits; a batch tries at least one page. In any batch but one of the naming pass each part fails alone
    (`_on_its_own`), and the batch raises once it has stored the others. Removals and rechecks read what the parts
    before them derive, so they wait until none of those fails.

    A claim-rules change that no registry pass will reach, such as a release that changes the pack's
    inheriting relations, asks the registry pass for one; it derives every page again and sets the mark.
    A store whose items may lack names of today's rule needs no such pass: the first ticks add them (`_name_again`).
    Pending removals that wait for other saves answer `waiting`, so the store thread does not spin on them.
    """
    from ..governance import policy
    from . import rederive

    conn = writer.connection
    state = pending(conn, root)
    if state != rederive.READY:
        return rederive.WAITING if state == rederive.WAITING else rederive.IDLE
    # Without a class scope no release decision reads lineage, so the batch keeps every kept decision; with one,
    # classes may spread to rows of any collection. Only the history windows check the new stamps themselves.
    current = policy.load(root)

    def over() -> bool:
        return (deadline is not None and time.monotonic() >= deadline) or (stop is not None and stop())

    with writer.handle.transaction(collection_free=not current.class_scope_ids and not current.blocked,
                                   lineage_only=True) as tx:
        if _name_rule_due(tx):
            _name_again(tx, over)
            return rederive.ADVANCED
        rules = claim_rules(root)
        removals = _removals_waiting(tx)
        # Removals cannot resolve under stale claim rules, so moved rules ask for the registry pass first.
        due = _due(tx) or _retry_due(tx) or _collections_moved(tx)
        if not due and (not removals or _rules_moved(tx, root)):
            head = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
            if head is not None:
                rederive.record_overlay_change(tx, head[0])
            return rederive.WAITING if removals else rederive.DONE
        held = frozenset(sensitivity_classes.held_keys(root))
        failed: list[Exception] = []
        budget = TICK_ITEMS
        with _on_its_own(tx, failed):
            budget -= _spread_removals(tx, budget)
        tried = _derive_owed(tx, root, budget, over, failed, rules=rules, held=held)
        budget = 0 if tried and over() else budget - tried
        if budget > 0 and (binaries := _binary_debt(tx, budget)):
            with _on_its_own(tx, failed):
                _derive_binaries(tx, binaries)
                budget -= len(binaries)
        if budget > 0:
            with _on_its_own(tx, failed):
                known = _Collections(tx, rules)
                owe_changed_collections(tx, known)
                if rows := row_debt(tx, budget):
                    derive_rows(tx, root, rows, rules=rules, held=held, known=known)
                    budget -= len(rows)
        resolved = 0
        if budget > 0 and not failed:
            with _on_its_own(tx, failed):
                if _removals_waiting(tx):
                    resolved = _resolve_removals(tx, _plan_removals(tx, root, budget).batch)
                    budget -= resolved
            if budget > 0:
                with _on_its_own(tx, failed):
                    recheck(tx, budget)
        waiting = _removals_waiting(tx)
        advanced = _due(tx) or _retry_due(tx) or bool(resolved and waiting)
    if failed:
        raise ExceptionGroup("parts of a sensitivity lineage batch failed; the others are stored", failed)
    return rederive.ADVANCED if advanced else rederive.WAITING if waiting else rederive.DONE


# ---------------------------------------------------------------------------------------------- the reader

#: The connection that a derivation reads lineage through, inside its own transaction (`reading`).
_CONN: ContextVar[tuple[sqlite3.Connection, dict[str, _Held]] | None] = ContextVar(
    "sensitivity_lineage_connection", default=None,
)
_MEMO_KEY = (__name__, "classes")


@contextmanager
def reading(conn: sqlite3.Connection, root: Path, keys: list[str] | None = None) -> Iterator[None]:
    """Read lineage through `conn` for the length of the block: a derivation sees its own transaction."""
    # Only a scope pass pins classes across its batch. Derivation can change them inside a transaction.
    token = _CONN.set((conn, _read(conn, root, keys) if keys else {}))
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
    generation: int | None = None


def _read(conn: sqlite3.Connection, root: Path, keys: list[str]) -> dict[str, _Held]:
    from ..governance import trusted_views

    found = dict.fromkeys(keys, _Held(None, None, None))
    if not owner_tables_present(conn):
        return found
    pages = trusted_views.source(conn, "store_pages_meta")
    for start in range(0, len(keys), _KEYS_PER_QUERY):
        chunk = keys[start:start + _KEYS_PER_QUERY]
        for key, content, sha256, revision, owed, classes in conn.execute(
            "SELECT k.value, i.content, p.sha256, i.generation, "
            f"EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = k.value), "
            "(SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE s.item_id = i.item_id) "
            "FROM json_each(?) k JOIN sensitivity_items i ON i.key = k.value "
            f"LEFT JOIN {pages} p ON p.path = k.value",
            (json.dumps(chunk),),
        ):
            found[key] = _Held(content, sha256, None if owed else tuple(sorted(json.loads(classes or "[]"))), revision)
    files = {key: held.content for key, held in found.items() if held.classes is not None and held.page_sha256 is None
             and not key.startswith("/")}
    for path in files.keys() - _vouched(conn, root, files):
        found[path] = replace(found[path], classes=None)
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


def settled_sql(path: str, sha256: str, generation: str) -> str:
    """A condition of a statement: the page's classes are proven, and are the ones that it had at `generation`.

    The proof is `classes_sql`'s. Each change of an item's classes raises its generation (`_finish`), so what was
    derived from the classes at `generation` still holds.
    """
    return (
        f"(EXISTS(SELECT 1 FROM sensitivity_items i WHERE i.key = {path} AND i.content = {sha256} "
        f"AND i.generation = {generation}) AND NOT EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = {path}))"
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
            held.update(_read(view.connection, root, wanted))


def page_classes(root: Path, path: str, content: str | None = None) -> tuple[str, ...] | None:
    """The stored effective classes of the page at `path`, or None when the store cannot prove them.

    `content` is the hash of the bytes that the caller decides; without it, the page's stored bytes at the
    snapshot. The lineage proves them only when it was derived from those exact bytes and owes no debt.
    """
    from . import mode, read

    batch = _CONN.get()
    if batch is not None:
        conn, rows = batch
        held = rows.get(path) or _read(conn, root, [path])[path]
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
                    held = _read(view.connection, root, [path])[path]
            except Exception:  # noqa: BLE001 - a store that cannot be read proves nothing, so the page is withheld
                log.debug("the lineage of %s could not be read", path, exc_info=True)
                return None
    return _proven(held, content)


def _proven(held: _Held, content: str | None) -> tuple[str, ...] | None:
    proof = content if content is not None else held.page_sha256
    if held.classes is None or held.content is None or held.content != proof:
        return None
    return held.classes


def classes_of_pages(root: Path, contents: Mapping[str, str]) -> dict[str, tuple[str, ...] | None]:
    """`page_classes` of many pages, each with the hash of the bytes that the caller decides."""
    from . import read

    memo = read.request_memo(root)
    if memo is None or _CONN.get() is not None:
        return {path: page_classes(root, path, content) for path, content in contents.items()}
    prefetch(root, contents)
    held, serves = memo[_MEMO_KEY], request_gate(root).serves
    return {path: _proven(held[path], content) if serves(path) else None for path, content in contents.items()}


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


_NO_TABLES = "the store has no lineage tables yet"


def unsettled(conn: sqlite3.Connection, digest: str | None) -> str | None:
    """Why the store cannot prove lineage for the vault at `conn`'s snapshot, or None when it can.

    `digest` is the claim-rules digest of the request's registry, None to skip that check.
    """
    if not owner_tables_present(conn):
        return _NO_TABLES
    meta = dict(conn.execute(
        "SELECT key, value FROM store_meta WHERE key IN (?, ?)", (READY, DIGEST),
    ).fetchall())
    if meta.get(READY) != "1":
        return "the store has not derived lineage for every item yet"
    if _name_position(conn) is not None:
        return "an update is still checking which pages and files a shortened link names"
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
    f"WHERE (i.key < '{BINARY_KEY}' OR i.key >= '{BINARY_KEY[:-1]}0') AND c.target != '' "
    "GROUP BY c.stater, c.reverse, c.target "
    "HAVING NOT MAX(EXISTS(SELECT 1 FROM sensitivity_names n WHERE n.lookup_key = c.lookup_key) "
    f"OR EXISTS(SELECT 1 FROM {RETIRED} r WHERE r.lookup_key = c.lookup_key AND r.reverse = 0))"
)


#: The items `i` whose own `sensitivity` value cannot be read, with the class `?1`. A file that cannot be read at all
#: (`UNREAD`) and a copy of record text (`COPY_KEY`) are not among them.
_UNREADABLE_LABELS = (
    "sensitivity_support s JOIN sensitivity_items i ON i.item_id = s.item_id "
    f"WHERE s.class = ?1 AND s.basis = '{OWN}' AND NOT EXISTS("
    f"SELECT 1 FROM store_meta m WHERE m.key = '{UNREAD}' || i.key) AND NOT EXISTS("
    f"SELECT 1 FROM sensitivity_claims c WHERE c.stater = i.item_id AND c.lookup_key = {_COPY_KEY_SQL})"
)


def figures(conn: sqlite3.Connection) -> dict[str, Any]:
    """Lineage for status and the owner's settings, counted at the call: counts by cause, never a path.

    `state` is `settled`, `unsettled` with its `reason`, or `absent` on a store that no build with lineage
    opened. `unreadable_labels` counts items whose own `sensitivity` value cannot be read (it does not parse,
    or it names an unregistered class); `inheriting_unreadable` counts the items that cite one, or a retired name
    that keeps one. All are withheld under a class policy, as are `rows_waiting` until the store thread derives them.
    """
    if not owner_tables_present(conn):
        return {"state": "absent"}
    reason = unsettled(conn, None)
    (own_unknown, cited_unknown, rows, binaries, pages, unread, untold, rechecks, retired, retired_claims,
     retired_unknown, nothing, removals) = conn.execute(
        f"SELECT (SELECT COUNT(*) FROM {_UNREADABLE_LABELS}), "
        f"(SELECT COUNT(*) FROM sensitivity_support s WHERE class = ?1 AND basis = '{CITED}' AND NOT EXISTS("
        f"SELECT 1 FROM sensitivity_support o WHERE o.item_id = s.item_id AND o.class = ?1 AND o.basis = '{OWN}')), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key >= '{ROW_KEY}' AND key < '{ROW_KEY[:-1]}0'), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key >= '{BINARY_KEY}' AND key < '{BINARY_KEY[:-1]}0'), "
        f"(SELECT COUNT(*) FROM {OWED} WHERE key < '/' OR key >= '0'), "
        f"(SELECT COUNT(*) FROM {_UNREAD_MARKS}), (SELECT COUNT(*) FROM {_UNTOLD_MARKS}), "
        "(SELECT COUNT(*) FROM sensitivity_work), "
        f"(SELECT COUNT(DISTINCT lookup_key) FROM {RETIRED} WHERE reverse = 0), "
        f"(SELECT COUNT(DISTINCT lookup_key) FROM {RETIRED} WHERE reverse = 1), "
        f"(SELECT COUNT(DISTINCT lookup_key) FROM {RETIRED} WHERE class = ?1), "
        f"(SELECT COUNT(*) FROM ({_NAMES_NOTHING})), "
        f"(SELECT COUNT(*) FROM {REMOVALS} WHERE inputs IS NOT NULL)",
        (sensitivity_classes.UNKNOWN,),
    ).fetchone()
    return {
        "state": "settled" if reason is None else "unsettled",
        "reason": reason,
        "unreadable_labels": own_unknown,
        "inheriting_unreadable": cited_unknown,
        "rows_waiting": rows,
        "binaries_waiting": binaries,
        # Pages that no derivation of this build has reached. Filtering reads refuse until each has been derived.
        "pages_waiting": pages,
        # Files that the last try could not read. Each counts as unknown, and the store thread tries it again.
        "pages_unreadable": unread,
        # Deleted pages whose trash metadata cannot be read. What cites one by its earlier path takes no class from it.
        "deleted_pages_without_origin": untold,
        "rechecks_pending": rechecks,
        "retired_names": retired,
        # Names that a removed item's reverse claims named; whatever answers to one keeps the item's classes.
        "retired_claims": retired_claims,
        # Retired names and claims that hold the unknown marker: what takes classes from one stays withheld until
        # the owner assesses it (`assess_retired`).
        "retired_unreadable_names": retired_unknown,
        # Removed pages and files whose claims the store resolves once what they claim is indexed; their citers wait.
        "removals_pending": removals,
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
    return [{"item": item_label(conn, key), "names": target} for key, target in rows]


#: The lead of the lookup keys that a ref or an exact path answers to (`REF_KEY`, `PATH_KEY`). Nobody can type it,
#: so a listed name drops it and an assessment matches the name with and without it.
_UNTYPED = "\x00"
#: The refusal of an assessment of a name that no removed item with an unreadable label left.
NOT_LISTED_CODE = "RETIRED_NAME_NOT_LISTED"


def _takers(conn: sqlite3.Connection, key: str, reverse: int) -> list[int]:
    """The items that take classes from a retired name directly: the staters of a claim on a retired name
    (`reverse` 0), or the items that answer to a retired claim (`reverse` 1)."""
    return [row[0] for row in conn.execute(
        "SELECT item_id FROM sensitivity_names WHERE lookup_key = ?" if reverse else
        "SELECT DISTINCT stater FROM sensitivity_claims WHERE lookup_key = ? AND reverse = 0",
        (key,),
    )]


def retired_unreadable_items(
    conn: sqlite3.Connection, limit: int, more: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Page over removals, unresolved first. A name ID selects one removal, spelling and direction."""
    # The index skips settled history even when the last unreadable name has just been assessed.
    page = conn.execute(
        f"SELECT settled, removal_id FROM {REMOVALS} WHERE (settled, removal_id) > (?, ?) AND inputs IS NULL "
        "ORDER BY settled, removal_id LIMIT ?",
        (int(more[0]) if more else 0, more[1:] if more else "", limit + 1),
    ).fetchall()
    following = None
    if len(page) > limit:
        page.pop()
        if page:
            following = f"{page[-1][0]}{page[-1][1]}"
    rows = conn.execute(
        "SELECT u.removal_id, m.item, m.label, m.inherited, u.name_id, u.lookup_key, u.reverse, "
        "CASE u.reverse WHEN 1 THEN (SELECT COUNT(*) FROM sensitivity_names n WHERE n.lookup_key=u.lookup_key) "
        "ELSE (SELECT COUNT(DISTINCT stater) FROM sensitivity_claims c WHERE c.lookup_key=u.lookup_key "
        "AND c.reverse=0) END, a.assessed, a.actor, a.at "
        f"FROM json_each(?) p JOIN {REMOVALS} m ON m.removal_id=p.value "
        f"JOIN {RETIRED_UNKNOWN} u ON u.removal_id=m.removal_id "
        f"LEFT JOIN {ASSESSMENTS} a ON a.seq=(SELECT MAX(seq) FROM {ASSESSMENTS} WHERE name_id=u.name_id) "
        "ORDER BY p.key, u.lookup_key, u.reverse",
        (json.dumps([removal for _, removal in page]),),
    )
    entries: dict[str, dict[str, Any]] = {}
    for removal, item, label, inherited, name_id, key, reverse, count, given, actor, at in rows:
        if removal not in entries:
            entries[removal] = {
                "removal_id": removal, "item": item, "label": None if label is None else json.loads(label),
                "inherited": bool(inherited), "names": [],
            }
        decision = None
        if given is not None:
            classes = json.loads(given)
            value = {"unknown": True} if sensitivity_classes.UNKNOWN in classes else {"classes": classes}
            decision = {**value, "by": actor, "at": at}
        entries[removal]["names"].append({
            "name_id": name_id, "name": key.removeprefix(_UNTYPED), "untyped": key.startswith(_UNTYPED),
            "reverse": bool(reverse), "citers": count,
            "assessed": decision,
        })
    return list(entries.values()), following


def _assessment_classes(root: Path, value: object) -> tuple[str, ...]:
    # The normal field validator accepts null as no label. Here only an explicit empty list can release a citer.
    if isinstance(value, dict) and len(value) == 1 and value.get("unknown") is True:
        return (sensitivity_classes.UNKNOWN,)
    if not isinstance(value, list):
        raise sensitivity_classes.SensitivityError(
            "INVALID_SENSITIVITY", 'Send a list of classes, [] for none, or {"unknown": true} to restore uncertainty.',
        )
    return sensitivity_classes.validated(root, value)


def assess_retired(root: Path, assessed: Mapping[str, object]) -> None:
    """Replace only the selected source's contribution. Add new protections before scheduling any release."""
    from ..governance import egress, principal
    from . import availability, write

    if egress.caller_restricted(root):
        raise sensitivity_classes.SensitivityError(
            sensitivity_classes.REMOVAL_CODE,
            "Only the vault owner can assess a removed item because this can release the items that cite it.",
        )
    classes = {name: _assessment_classes(root, value) for name, value in assessed.items()}
    writer = availability.page_writer(root)
    if writer is None:
        raise _not_listed(next(iter(classes), ""))
    actor, at = principal.effective_principal().audience_id, write.timestamp()
    with writer.handle.transaction() as tx:
        if not owner_tables_present(tx):
            raise _not_listed(next(iter(classes), ""))
        batch = _Batch(tx)
        for name_id, assigned in classes.items():
            origin = tx.execute(
                f"SELECT lookup_key, reverse, removal_id FROM {RETIRED_UNKNOWN} WHERE name_id = ?", (name_id,),
            ).fetchone()
            if origin is None:
                raise _not_listed(name_id)
            key, reverse, removal = origin
            prior = {row[0] for row in tx.execute(
                f"DELETE FROM {RETIRED} WHERE lookup_key = ? AND reverse = ? AND name_id = ? RETURNING class",
                (key, reverse, name_id),
            )}
            tx.executemany(
                f"INSERT INTO {RETIRED}(lookup_key, reverse, name_id, class) VALUES (?, ?, ?, ?)",
                [(key, reverse, name_id, cls) for cls in assigned],
            )
            tx.execute(
                f"INSERT INTO {ASSESSMENTS}(name_id, prior, assessed, actor, at) VALUES (?, ?, ?, ?, ?)",
                (name_id, json.dumps(sorted(prior)), json.dumps(sorted(assigned)), actor, at),
            )
            # Update the review order with the same transaction that changes the contribution.
            unknown = sensitivity_classes.UNKNOWN
            if (unknown in assigned) != (unknown in prior):
                tx.execute(
                    f"UPDATE {REMOVALS} SET unresolved = unresolved + ? WHERE removal_id = ?",
                    (1 if unknown in assigned else -1, removal),
                )
            takers = _takers(tx, key, reverse)
            _take(batch, takers, assigned)
            # Each taker that still holds a class the assessment dropped is checked again for it.
            tx.execute(
                f"INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) SELECT DISTINCT '{RECHECK}', s.item_id, "
                "s.class FROM sensitivity_support s WHERE s.item_id IN (SELECT value FROM json_each(?1)) "
                "AND s.class IN (SELECT value FROM json_each(?2))",
                (json.dumps(takers), json.dumps(sorted(prior - set(assigned)))),
            )
        _finish(batch)


def _not_listed(name: str) -> sensitivity_classes.SensitivityError:
    return sensitivity_classes.SensitivityError(
        NOT_LISTED_CODE,
        f"No removed item has name_id {name!r}. Use a name_id from sensitivity_lineage.retired_unreadable_items.",
    )


def removal_evidence(conn: sqlite3.Connection) -> Iterator[dict[str, Any]]:
    """Export the source of each decision, including names with no remaining classes or no assessment, and each
    pending removal with its `pending` inputs: its names, claim keys, the classes it retired, and a binary's path."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (RETIRED_UNKNOWN,)).fetchone():
        for removal, name_id, key, reverse, item, label, inherited in conn.execute(
            f"SELECT removal_id, name_id, lookup_key, reverse, item, label, inherited FROM {RETIRED_UNKNOWN} "
            f"JOIN {REMOVALS} USING(removal_id) ORDER BY removal_id, name_id",
        ):
            yield {"removal_id": removal, "name_id": name_id, "lookup_key": key, "reverse": reverse, "item": item,
                   "label": json.loads(label) if label is not None else None, "inherited": bool(inherited)}
        for removal, item, inputs in conn.execute(
            f"SELECT removal_id, item, inputs FROM {REMOVALS} WHERE inputs IS NOT NULL ORDER BY removal_id",
        ):
            yield {"removal_id": removal, "item": item, "pending": json.loads(inputs)}


def assessments(conn: sqlite3.Connection) -> Iterator[dict[str, Any]]:
    """The append-only decisions in order, linked to the removal evidence by name ID."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (ASSESSMENTS,)).fetchone():
        for name_id, prior, given, actor, at in conn.execute(
            f"SELECT name_id, prior, assessed, actor, at FROM {ASSESSMENTS} ORDER BY seq",
        ):
            yield {"name_id": name_id, "prior": json.loads(prior), "assessed": json.loads(given),
                   "actor": actor, "at": at}


def compare_with_fresh(root: Path, limit: int = 20) -> dict[str, Any]:
    """Derive lineage afresh from the store's bytes, rows and retired names, and compare stored lineage with it.

    The derivation runs on a read-only connection to the store, in private temp copies of the tables it writes,
    so it never writes the store. Items whose stored lineage was derived from other bytes or another row version
    than the store holds now wait for the store thread: `behind` counts them, `unproven` names them, and they are
    not compared. `missing` lists items that lack a fresh class, which no state but `names_waiting` allows: the
    naming pass still runs, and filtering reads refuse until it ends. `extra` lists items with a class the fresh
    derivation lacks, which a pending recheck allows. Its cost grows with the vault, so only the doctor and the
    relayout's proof run it.
    """
    from contextlib import closing

    from ..collection_store import connection

    path = connection.store_path(root)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)) as conn:
        conn.execute("BEGIN")  # one snapshot of the store for the derivation and the comparison
        if not owner_tables_present(conn):
            return {"state": "absent"}
        found = figures(conn)
        names_waiting = _name_rule_due(conn)
        waiting = conn.execute(
            "SELECT (SELECT COUNT(*) FROM store_derivation_queue) + "
            f"(SELECT COUNT(*) FROM {OWED}) + (SELECT COUNT(*) FROM {_UNREAD_MARKS}) + "
            "(SELECT COUNT(*) FROM sensitivity_work) + "
            f"(SELECT COUNT(*) FROM {RETIRED} WHERE pending = 1) + "
            f"(SELECT COUNT(*) FROM {REMOVALS} WHERE inputs IS NOT NULL)"
        ).fetchone()[0]
        create_outside_tables(conn, temp=True)
        create_schema(conn, temp=True)
        # The two store tables outside lineage that a derivation writes; it reads no value back from either.
        conn.execute("CREATE TEMP TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TEMP TABLE scope_set_queue(path TEXT PRIMARY KEY)")
        conn.execute(
            f"INSERT INTO temp.{RETIRED}(lookup_key, class, reverse, name_id) "
            f"SELECT lookup_key, class, reverse, name_id FROM main.{RETIRED}",
        )
        rebuild(conn, root, temp=True)
        while rows := row_debt(conn, TICK_ITEMS):
            derive_rows(conn, root, rows)
        # An item keeps the names that it left, such as those of a page in the trash, and its bytes do not tell them.
        batch = _Batch(conn)
        for item, names in conn.execute(
            "SELECT i.item_id, json_group_array(n.lookup_key) FROM temp.sensitivity_items i "
            "JOIN main.sensitivity_items s ON s.key = i.key JOIN main.sensitivity_names n ON n.item_id = s.item_id "
            "WHERE NOT EXISTS (SELECT 1 FROM temp.sensitivity_names h WHERE h.item_id = i.item_id "
            "AND h.lookup_key = n.lookup_key) GROUP BY i.item_id",
        ).fetchall():
            _add_names(batch, item, set(json.loads(names)))
        _finish(batch)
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
        missing, extra, unproven = [], [], []
        for key, (content, fresh) in sorted(held["temp"].items()):
            stored = held["main"].get(key)
            if stored is None or stored[0] != content or key in owed:
                unproven.append(key)
                continue
            if fresh - stored[1]:
                missing.append({"item": item_label(conn, key), "classes": sorted(fresh - stored[1])})
            if stored[1] - fresh:
                extra.append({"item": item_label(conn, key), "classes": sorted(stored[1] - fresh)})
        named = [item_label(conn, key) for key in unproven[:limit]]
        conn.execute("ROLLBACK")
    return {
        "state": found["state"],
        "reason": found["reason"],
        "compared": len(held["temp"]) - len(unproven),
        "behind": len(unproven),
        "unproven": named,
        "changes_waiting": waiting,
        "names_waiting": names_waiting,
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


#: Why an item can hold the unknown marker of its own, apart from its label: the cause, where it stands and what it says.
_UNKNOWN_CAUSES = (
    ("unreadable", f"FROM store_meta m JOIN sensitivity_items i ON m.key = '{UNREAD}' || i.key WHERE i.item_id = ?",
     "the store could not read the file"),
    ("record_copy", f"FROM sensitivity_claims WHERE stater = ? AND lookup_key = {_COPY_KEY_SQL}",
     "the page copies the text of records, and nothing tells their classes"),
)


def _witness(conn: sqlite3.Connection, item: int, cls: str) -> dict[str, str]:
    if conn.execute(
        f"SELECT 1 FROM sensitivity_support WHERE item_id = ? AND class = ? AND basis = '{OWN}'", (item, cls),
    ).fetchone():
        if cls == sensitivity_classes.UNKNOWN:
            for because, sql, detail in _UNKNOWN_CAUSES:
                if conn.execute(f"SELECT 1 {sql}", (item,)).fetchone():
                    return {"because": because, "detail": detail}
        return {"because": "label", "detail": "the page names this class in its own sensitivity field"}
    cited = conn.execute(
        "SELECT t.key FROM sensitivity_edges e JOIN sensitivity_items t ON t.item_id = e.target "
        "JOIN sensitivity_support s ON s.item_id = e.target AND s.class = ? WHERE e.citer = ? ORDER BY t.key LIMIT 1",
        (cls, item),
    ).fetchone()
    if cited is not None:
        return {"because": "cites", "detail": item_label(conn, cited[0])}
    retired = conn.execute(
        f"SELECT c.target FROM sensitivity_claims c JOIN {RETIRED} r ON r.lookup_key = c.lookup_key AND r.class = ? "
        "WHERE c.stater = ? AND c.reverse = 0 AND r.reverse = 0 ORDER BY c.target LIMIT 1",
        (cls, item),
    ).fetchone()
    if retired is not None:
        return {"because": "retired_name", "detail": f"it cites {retired[0]}, the name of a removed item that held it"}
    if conn.execute(
        f"SELECT 1 FROM sensitivity_names n JOIN {RETIRED} r ON r.lookup_key = n.lookup_key AND r.class = ? "
        "WHERE n.item_id = ? AND r.reverse = 1 LIMIT 1",
        (cls, item),
    ).fetchone():
        return {"because": "retired_claim", "detail": "a removed item that held it named this page in a claim"}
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
        items = [item_label(conn, key) for key in keys[:limit]]
    return {
        "classes": removed,
        "when": "at the store's next recheck, which runs in the background shortly after this write",
        "citing_items": items,
        "more": len(keys) > limit,
    }


#: How many of the files that cannot be read the owner's view names, and of the deleted pages without an origin.
UNREAD_NAMED = 5


def owner_view(root: Path, limit: int = 20, *, more: str | None = None) -> dict[str, Any] | None:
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
        unreadable = [item_label(conn, row[0]) for row in conn.execute(
            f"SELECT i.key FROM {_UNREADABLE_LABELS} ORDER BY i.key LIMIT ?2",
            (sensitivity_classes.UNKNOWN, limit),
        )]
        retired, following = retired_unreadable_items(conn, limit, more)
        plan = _plan_removals(conn, root, TICK_ITEMS) if found["removals_pending"] else _Plan()
        return {
            **found,
            # Each removal that waits, with the pages and items it waits for; `removals_reason` when none can be checked.
            "removals_waiting": [
                {"removed": removed, "waits_for": sorted(blockers)[:limit]}
                for removed, blockers in sorted(plan.waiting.items())[:limit]
            ],
            "removals_reason": plan.reason,
            # The overlay checks the claim rules against the registry as well, which `figures` cannot.
            "state": "settled" if pending.unsettled is None else "unsettled",
            "reason": pending.unsettled,
            "revision": stamp(conn, PAGES_STAMP),
            "waiting_for_indexing": None if pending.unsettled is not None else len(pending.withheld),
            "unreadable_pages": unread_pages(conn, UNREAD_NAMED),
            "deleted_without_origin": unread_pages(conn, UNREAD_NAMED, _UNTOLD_MARKS),
            "unreadable_label_items": unreadable,
            "retired_unreadable_items": retired,
            "more": following,
            "claims_naming_nothing_items": claims_naming_nothing(conn, limit),
        }


def owner_sentence(view: Mapping[str, Any]) -> str | None:
    """One sentence an agent can repeat about what lineage withholds now, or None when it withholds nothing."""
    if view.get("state") == "absent":
        return ("Pages with an inherited sensitivity class are withheld from connectors until the store derives "
                "which items inherit one; a store-mode migration or restart starts it.")
    removals = view.get("removals_waiting") or []
    blockers = sorted({path for entry in removals for path in entry["waits_for"]})
    settle = f"for {', '.join(blockers[:3])}{' and more' if len(blockers) > 3 else ''} to settle" if blockers else None
    if view["state"] == "unsettled":
        # A removal past the read bound unsettles the whole vault; the pages that hold it are what the owner can fix.
        held = f" Removed items wait {settle}." if settle else ""
        return f"Connectors cannot read pages yet because {view['reason']}; they can again once it finishes.{held}"
    waiting, rows, unread = view["waiting_for_indexing"], view["rows_waiting"], view["pages_unreadable"]
    unreadable = view["unreadable_labels"] + view["inheriting_unreadable"]
    if not waiting and not rows and not unread and not unreadable and not removals:
        return None
    causes = []
    if unread:
        named = ", ".join(view["unreadable_pages"])
        more = unread - len(view["unreadable_pages"])
        causes.append(f"{unread} {'file' if unread == 1 else 'files'} cannot be read ({named}"
                      f"{f' and {more} more' if more > 0 else ''})")
    if waiting:
        causes.append(f"{waiting} {'item depends' if waiting == 1 else 'items depend'} on pending indexing")
    if removals:
        named = settle or f"because {view['removals_reason']}"
        causes.append(f"{len(removals)} removed {'item waits' if len(removals) == 1 else 'items wait'} {named}")
    if rows:
        causes.append(f"{rows} {'row awaits' if rows == 1 else 'rows await'} a class check")
    if unreadable:
        causes.append(f"{unreadable} {'names or cites' if unreadable == 1 else 'name or cite'} a sensitivity "
                      "label that cannot be read")
    listed, repair = "the labels", ""
    if unread:
        repair = " Repair each file or its access rights, or move it out of the vault."
    if view["retired_unreadable_names"]:
        listed = "the labels, and the names that removed items with such a label left,"
        repair += (' Use the name_id of the exact removal in a separate memory_settings change, '
                   '{"sensitivity_lineage": {"<name_id>": ["<class>"]}}. '
                   'Use [] for no classes or {"unknown": true} to restore uncertainty.')
    return ("Some items are withheld from connectors because their sensitivity cannot be decided yet: "
            f"{' and '.join(causes)}; memory_settings lists {listed} under sensitivity_lineage.{repair}")


def item_label(conn: sqlite3.Connection, key: str) -> str:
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
    the targets that its body names. `unread` says that the body could not be parsed, and `records` what a writer of
    record pages left in it."""

    frontmatter: Mapping[str, Any] | None
    title: str | None
    relations: tuple[tuple[str, str], ...]
    links: tuple[str, ...]
    unread: bool = False
    records: RecordText | None = None

    def own(self, held: frozenset[str]) -> tuple[str, ...]:
        """The page's own classes, with the unknown marker for a body that nobody could read."""
        own = own_classes(self.frontmatter, held)
        return tuple(sorted({*own, sensitivity_classes.UNKNOWN})) if self.unread else own


def _header_parse(path: str, body: bytes) -> _Pending:
    """`_Pending` without the relations and the targets of the body."""
    from .. import record_formats

    frontmatter, title = _page_input(path, body)
    return _Pending(frontmatter, title, (), (), records=record_formats.record_text(frontmatter, body))


def _overlay_parse(path: str, body: bytes) -> _Pending:
    """`_Pending` from a page's bytes. A pure function of the bytes, so `derivation.underived_parsed` may keep it
    while the page stays queued; the claim rules and the class registry are applied by the caller.

    The body goes through the graph derivation's own reading, so a page names the same before and after indexing."""
    from .. import epistemic_graph

    page = _header_parse(path, body)
    if not path.lower().endswith(".md"):
        return page
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return _Pending(None, None, (), ())
    try:
        found = epistemic_graph.authored_references(path, text)
    except Exception:  # noqa: BLE001 - one page that its derivation cannot parse must not fail every restricted read
        log.debug("the body of %s could not be read for lineage", path, exc_info=True)
        return replace(page, unread=True)
    return replace(page, relations=found.relations, links=found.links)


def _resolve(conn: sqlite3.Connection, keys: Iterable[str], *, limit: int = -1) -> set[int]:
    wanted = json.dumps(sorted(set(keys)))
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT item_id FROM sensitivity_names WHERE lookup_key IN (SELECT value FROM json_each(?)) LIMIT ?",
        (wanted, limit),
    )}


def _authored_claims(path: str, page: _Pending, rules: ClaimRules) -> Claims:
    """The claims of the page's frontmatter, and of the relations that `page` read from its text."""
    claims: Claims = {}
    if page.frontmatter is not None:
        claims.update(frontmatter_claims(rules, page.frontmatter))
        claims.update(parent_claims(path, page.frontmatter))
    for relation, target in page.relations:
        if rules.inherits(relation):
            _claim(claims, target, both=rules.symmetric(relation))
    return claims


def _pending_seeds(
    conn: sqlite3.Connection, rules: ClaimRules, pending: Mapping[str, _Pending], pages: Mapping[str, _Stated],
    gone: Iterable[str], linked: set[str], *, rows_pending: bool,
) -> set[int]:
    """The items that pending pages' bytes could give a class to, beyond what their stored lineage holds.

    `pages` is what each of them answers to and holds (`_stated`), and `gone` are the paths that a page left. The page
    takes the item at the path that it left along, with every name of it, as its derivation does (`_hand_over`).

    A page can grow when its bytes add an own class, a claim on a classified item or a name that a stored claim
    or a retired claim uses. Its own item is already unproven (its content differs), so the seeds are the items
    that would inherit. The lookup keys of its body links go to `linked` when it holds a class, for the files
    that it embeds. Each step reads every pending page in one statement: a burst of saves must not multiply the
    statements of every filtering read.
    """
    from .. import epistemic_graph

    paths = sorted(pending)
    if not paths:
        return set()
    moves = _moved_to(conn, gone)
    items: dict[str, int] = dict(conn.execute(
        "SELECT p.value, i.item_id FROM json_each(?) p JOIN sensitivity_items i ON i.key = p.value",
        (json.dumps([*paths, *moves, *moves.values()]),),
    ))
    known = json.dumps(sorted(items.values()))
    stored: dict[int, set[str]] = {item: set() for item in items.values()}
    names_held: dict[int, set[str]] = {item: set() for item in items.values()}
    existing: dict[int, set[tuple[str, int]]] = {item: set() for item in items.values()}
    # Pending inputs can give each other classes through edges the store has yet to derive.
    others = len(paths) > 1 or rows_pending
    if items:
        for item, cls in conn.execute(
            "SELECT DISTINCT item_id, class FROM sensitivity_support WHERE item_id IN (SELECT value FROM json_each(?))",
            (known,),
        ):
            stored[item].add(cls)
        for item, key in conn.execute(
            "SELECT item_id, lookup_key FROM sensitivity_names WHERE item_id IN (SELECT value FROM json_each(?))",
            (known,),
        ):
            names_held[item].add(key)
        if others:
            for item, key, reverse in conn.execute(
                "SELECT stater, lookup_key, reverse FROM sensitivity_claims "
                "WHERE stater IN (SELECT value FROM json_each(?))",
                (known,),
            ):
                existing[item].add((key, reverse))
    names_of = {path: set(pages[path].names) for path in paths}
    seeds: set[int] = set()
    for old, path in moves.items():
        left = items.get(old)
        if left is None:
            continue
        if path in names_of:
            names_of[path] |= names_held[left]
            items.setdefault(path, left)
        elif path in items and not stored[items[path]] <= stored[left]:
            seeds.add(left)  # the page is derived at its new path, and what cites it by an older name waits
    stated = _stored_relation_claims(conn, rules, paths)
    for path in paths:
        stated[path].update(_authored_claims(path, pending[path], rules))
        names_of[path] -= names_held.get(items.get(path), set())
    forward = {path: {key for key, reverse in stated[path] if not reverse} for path in paths}
    every_forward: set[str] = set().union(*forward.values())
    every_name: set[str] = set().union(*names_of.values())
    retired: dict[tuple[str, int], set[str]] = {}
    for key, cls, reverse in conn.execute(
        f"SELECT lookup_key, class, reverse FROM {RETIRED} WHERE lookup_key IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(every_forward | every_name)),),
    ):
        retired.setdefault((key, reverse), set()).add(cls)
    by_name: dict[str, set[str]] = {}
    if every_forward:
        for key, cls in conn.execute(
            "SELECT DISTINCT n.lookup_key, s.class FROM sensitivity_names n "
            "JOIN sensitivity_support s ON s.item_id = n.item_id WHERE n.lookup_key IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(every_forward)),),
        ):
            by_name.setdefault(key, set()).add(cls)
    by_reverse: dict[str, set[str]] = {}
    if every_name:
        # A new name can make the pending page cite an existing stater through that stater's reverse claim.
        for key, cls in conn.execute(
            "SELECT DISTINCT c.lookup_key, s.class FROM sensitivity_claims c "
            "JOIN sensitivity_support s ON s.item_id = c.stater "
            "WHERE c.reverse = 1 AND c.lookup_key IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(every_name)),),
        ):
            by_reverse.setdefault(key, set()).add(cls)
    owners: list[tuple[int | None, str]] = []
    targets: list[tuple[int | None, str]] = []
    stating: set[str] = set()
    for path in paths:
        item, claims, names = items.get(path), stated[path], names_of[path]
        # A body edit keeps its existing edges. The overlay reaches it if one of those edges can grow.
        may_inherit_pending = others and bool(names or claims.keys() - existing.get(item, set()))
        would = set(pages[path].own)
        for key in forward[path]:
            would |= retired.get((key, 0), set()) | by_name.get(key, set())
        for key in names:
            would |= retired.get((key, 1), set()) | by_reverse.get(key, set())
        before = stored.get(item, set())
        link_names = {key for target in pending[path].links for key in epistemic_graph.dependency_lookup_keys(target)}
        owners.extend((item, key) for key in link_names)
        if item is not None and (may_inherit_pending or not would <= before):
            seeds.add(item)  # its transitive citers inherit the added classes
        if not (would | before) and not may_inherit_pending:
            continue
        linked |= link_names
        targets.extend((item, key) for key, reverse in claims if reverse)
        stating |= names
    if owners:
        # A new owner may itself inherit from other pending writes. Keep an existing edge in the normal closure.
        seeds.update(item for (item,) in conn.execute(
            "SELECT DISTINCT i.item_id FROM json_each(?1) p "
            "CROSS JOIN sensitivity_names n ON n.lookup_key = json_extract(p.value, '$[1]') "
            "JOIN sensitivity_items i ON i.item_id = n.item_id "
            f"WHERE i.key >= '{BINARY_KEY}' AND i.key < '{BINARY_KEY[:-1]}0' AND NOT EXISTS("
            "SELECT 1 FROM sensitivity_edges e WHERE e.citer = i.item_id AND e.target = json_extract(p.value, '$[0]')) "
            "LIMIT ?2",
            (json.dumps(owners), OVERLAY_ITEMS + 1),
        ))
    if targets:
        # A reverse claim makes its target a citer of this page.
        seeds.update(item for (item,) in conn.execute(
            "SELECT DISTINCT n.item_id FROM json_each(?1) p "
            "CROSS JOIN sensitivity_names n ON n.lookup_key = json_extract(p.value, '$[1]') WHERE NOT EXISTS("
            "SELECT 1 FROM sensitivity_edges e WHERE e.citer = n.item_id AND e.target = json_extract(p.value, '$[0]')) "
            "LIMIT ?2",
            (json.dumps(targets), OVERLAY_ITEMS + 1),
        ))
    if stating:
        # A name this page newly answers to makes each stored claim on that name a citation of it.
        seeds.update(item for (item,) in conn.execute(
            "SELECT DISTINCT stater FROM sensitivity_claims WHERE reverse = 0 AND lookup_key IN "
            "(SELECT value FROM json_each(?)) LIMIT ?",
            (json.dumps(sorted(stating)), OVERLAY_ITEMS + 1),
        ))
    return seeds


#: `seeds` (a JSON list of item ids) and their transitive citers, at most `limit` of them.
_UP = (
    "WITH RECURSIVE up(item_id) AS (SELECT value FROM json_each(:seeds) "
    "UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.item_id LIMIT :limit) "
)


def _citers(conn: sqlite3.Connection, seeds: set[int], limit: int) -> list[str]:
    """The keys of `seeds` and of their transitive citers, at most `limit` of them, in one bounded statement."""
    if not seeds:
        return []
    return [row[0] for row in conn.execute(
        _UP + "SELECT i.key FROM up JOIN sensitivity_items i ON i.item_id = up.item_id",
        {"seeds": json.dumps(sorted(seeds)), "limit": limit},
    )]


def _up(conn: sqlite3.Connection, seeds: set[int], limit: int) -> list[int]:
    """`_citers` as item ids."""
    if not seeds:
        return []
    return [row[0] for row in conn.execute(
        _UP + "SELECT item_id FROM up", {"seeds": json.dumps(sorted(seeds)), "limit": limit},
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
    rows = conn.execute(
        "SELECT r.row_id, r.row_version, r.collection_id, "
        "r.item_key, r.view_path, p.title, i.item_id "
        "FROM json_each(?) j CROSS JOIN item_rows r ON r.row_id = j.value "
        f"JOIN {OWED} o ON o.key = '{ROW_KEY}' || r.row_id "
        "LEFT JOIN sensitivity_items i ON i.key = o.key AND o.cited = 1 "
        f"LEFT JOIN {pages} p ON p.path = r.view_path",
        (json.dumps(owed_rows),),
    ).fetchall()
    collections.prefetch(row[2] for row in rows)
    for row_id, version, cid, item_key, path, title, known in rows:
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
        reverse: set[str] = set()
        try:
            with closing(typed_storage.iter_version_values(conn, reverse_rows)) as versions:
                for key, values in versions:
                    for link in reverse_rows[key]:
                        for target in link.values(values):
                            reverse.update(claim_keys(target))
                    if len(reverse) > OVERLAY_ITEMS:
                        return None
        except (typed_storage.TypedStorageError, ValueError):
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


_RECORD_REGISTRIES = ContextVar("lineage_record_registries", default=None)


@contextmanager
def record_registries(root: Path) -> Iterator[Callable[[], bool]]:
    """Share only the owner's registry inputs across the row proofs of one record mutation.

    The caller checks the binding document separately. Re-reading each used registry here repeats
    selection and admission under the same owner, including the canonical overlay in a served vault.
    """
    from ..vocabulary import registry
    from . import read

    used = {}

    def select(spec):
        if spec.name not in used:
            # Only registry admission reads this page snapshot. A row proof reads the writer's
            # transaction, including links just changed by this mutation.
            with read.request_snapshot(root):
                used[spec.name] = spec, registry.load(spec, root)
        return used[spec.name][1]

    def current():
        if not used:
            return True
        with _owner_lineage_inputs(root), read.request_snapshot(root):
            for spec, before in used.values():
                after = registry.load(spec, root)
                if (before.instance_id != after.instance_id or before.content_hash != after.content_hash
                        or before.effective_digest != after.effective_digest):
                    return False
        return True

    token = _RECORD_REGISTRIES.set((root, select))
    try:
        yield current
    finally:
        _RECORD_REGISTRIES.reset(token)


def _owner_rules(root: Path) -> ClaimRules:
    pinned = _RECORD_REGISTRIES.get()
    if pinned is None or pinned[0] != root:
        return claim_rules(root)
    return ClaimRules(pinned[1](relation_registry.SPEC).typed)


def _owner_held(root: Path) -> frozenset[str]:
    pinned = _RECORD_REGISTRIES.get()
    if pinned is None or pinned[0] != root:
        return frozenset(sensitivity_classes.held_keys(root))
    return frozenset(pinned[1](sensitivity_classes.SPEC).entries)


def _overlay_seeds(
    conn: sqlite3.Connection, root: Path, *, removals: bool,
) -> str | tuple[set[int], set[str], dict[str, _Pending], dict[str, _Stated], ClaimRules]:
    """The items from which a pending change may spread a class, why the snapshot cannot say instead, or with them
    the lookup keys that a pending page holding a class links, the parsed pending pages, what they state and the
    claim rules.

    `removals` counts pending removals among the changes; the lineage tick leaves them out to see what they wait for.
    """
    from . import derivation

    if not owner_tables_present(conn):
        # Before the registry: under a class policy, a store without lineage tables cannot admit it.
        return _NO_TABLES
    with _owner_lineage_inputs(root):
        rules = _owner_rules(root)
        reason = unsettled(conn, rules.digest())
        if reason is not None:
            return reason
        if derivation.over_cap(conn, include_failed=True):
            return "more saved pages wait for indexing than one read can check"
        held = _owner_held(root)
    owed_rows = row_debt(conn, OVERLAY_ITEMS + 1)
    if len(owed_rows) > OVERLAY_ITEMS:
        return "more saved rows wait for lineage than one read can check"
    seeds = _row_seeds(conn, owed_rows, rules) if owed_rows else set()
    if seeds is None:
        return "pending Records links could not be checked within this read"
    binaries = _binary_debt(conn, OVERLAY_ITEMS + 1)
    if len(binaries) > OVERLAY_ITEMS:
        return "more saved binaries wait for lineage than one read can check"
    if binaries:
        seeds.update(_binary_seeds(conn, binaries))
    removed = _retired_seeds(conn, removals=removals)
    if removed is None:
        return "more removed names wait for lineage than one read can check"
    seeds |= removed
    linked: set[str] = set()
    # Every restricted read asks this, so a page is parsed once while it waits.
    waiting = derivation.underived_parsed(conn, None, _PARSE_KIND, _overlay_parse, keep=True)
    pending = {path: parsed for path, parsed in waiting.items() if parsed is not None}
    pages = _stated(conn, root, held, pending)
    gone = [path for path, parsed in waiting.items() if parsed is None]
    seeds |= _pending_seeds(conn, rules, pending, pages, gone, linked, rows_pending=bool(owed_rows))
    return seeds, linked, pending, pages, rules


def overlay(conn: sqlite3.Connection, root: Path) -> Overlay:
    """What `conn`'s snapshot cannot prove for a filtering read under a class policy (design D5).

    It reads pending page derivations within `UNDERIVED_CAP` and row debt within `OVERLAY_ITEMS`. It withholds
    items that could inherit a class from those writes, and the citers of the names of pending removals.
    """
    found = _overlay_seeds(conn, root, removals=True)
    if isinstance(found, str):
        return Overlay(found, frozenset())
    seeds, linked, *_ = found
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
    """The union of the proven classes of every page at `paths`; None when one of them is unproven.

    A file that the store does not own has no stored bytes to compare, so its last derivation counts. A path that
    holds neither adds nothing.
    """
    from ..governance import trusted_views

    pages = trusted_views.source(conn, "store_pages_meta")
    union: set[str] = set()
    for start in range(0, len(paths), _KEYS_PER_QUERY):
        chunk = json.dumps(paths[start:start + _KEYS_PER_QUERY])
        for sha256, content, owed, classes in conn.execute(
            f"SELECT p.sha256, i.content, EXISTS(SELECT 1 FROM {OWED} o WHERE o.key = k.value), "
            "(SELECT json_group_array(DISTINCT s.class) FROM sensitivity_support s WHERE s.item_id = i.item_id) "
            f"FROM json_each(?) k LEFT JOIN {pages} p ON p.path = k.value "
            "LEFT JOIN sensitivity_items i ON i.key = k.value AND i.retired = 0",
            (chunk,),
        ):
            if owed or sha256 is not None and content != sha256:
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
    from . import mode, read

    names = _path_names(path)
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
                held = _read(conn, root, [key])[key]
                return held.classes if held.content == binary.sha256 else None
            # Some originals are only in the held pool. Their readers still require the existing path proof.
            if found.filtering and (found.overlay.unsettled is not None or not found.overlay.linked.isdisjoint(names)):
                if memo is not None:
                    found.refuse()
                return None
            linking = _embedding_pages(conn, names, epistemic_graph.outside_frontmatter_sql(conn, "d"))
            owners = sorted({*companions, *linking})
            if any(found.withholds(owner) for owner in owners):
                return None
            return _pages_classes(conn, owners)
    except (OSError, ValueError, sqlite3.Error):
        log.debug("the lineage of %s could not be read", path, exc_info=True)
        return None
