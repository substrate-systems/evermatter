"""Store-owner index of neutral unit names from the lexical structure."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby
from sqlite3 import Connection

from .. import semantic_index
from ..governance import trusted_views

TABLE = "store_unit_block_names"
CONFLICTS = "store_unit_block_conflicts"
REVIEW_PAGE_SIZE = 50


@dataclass(frozen=True, slots=True)
class NameConflict:
    path: str
    name: str
    units: int
    links: tuple[tuple[str, int, int], ...]
    total: int

    @property
    def next_after(self) -> tuple[str, int] | None:
        return self.links[-1][:2] if self.links and len(self.links) < self.total else None

    def link_page(self) -> dict:
        return {
            "items": [
                {"path": path, "occurrence": occurrence, "line": line} for path, occurrence, line in self.links
            ],
            "total": self.total,
            "continuation": _cursor(self.path, self.name, self.next_after),
        }


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS store_unit_block_names (
        path TEXT NOT NULL,
        name TEXT NOT NULL,
        occurrence_key TEXT NOT NULL,
        form TEXT NOT NULL,
        PRIMARY KEY (path, name, occurrence_key)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE TABLE IF NOT EXISTS store_unit_block_conflicts (
        path TEXT NOT NULL,
        name TEXT NOT NULL,
        units INTEGER NOT NULL CHECK (units > 1),
        PRIMARY KEY (path, name)
    ) STRICT, WITHOUT ROWID""")


def rows(path: str, raw_summary: str) -> Iterable[tuple[str, str, str, str]]:
    summary = json.loads(raw_summary)
    if summary["parser_version"] != semantic_index.PARSER_VERSION or not summary["structural_complete"]:
        return
    for unit in semantic_index.interpret_neutral_summary(path, summary).units:
        names = set(unit.block_names)
        if unit.anchor:
            names.add(unit.anchor)
        for name in sorted(names):
            yield path, name, unit.occurrence_key, unit.form


def _insert(tx: Connection, names: Iterable[tuple[str, str, str, str]]) -> None:
    tx.executemany("INSERT INTO store_unit_block_names VALUES (?, ?, ?, ?)", names)


def replace_page(tx: Connection, path: str, raw_summary: str | None) -> None:
    tx.execute("DELETE FROM store_unit_block_conflicts WHERE path = ?", (path,))
    tx.execute("DELETE FROM store_unit_block_names WHERE path = ?", (path,))
    if raw_summary is not None:
        _insert(tx, rows(path, raw_summary))
        tx.execute(
            "INSERT INTO store_unit_block_conflicts "
            "SELECT path, name, count(*) FROM store_unit_block_names WHERE path = ? "
            "GROUP BY path, name HAVING count(*) > 1",
            (path,),
        )


def derive_catalogue(tx: Connection) -> None:
    """Fill the projection once, during migration, from the verified catalogue."""
    pages = tx.execute(
        f"SELECT path, structure_json FROM {trusted_views.source(tx, 'pages')} WHERE structure_json IS NOT NULL"
    )
    _insert(tx, (entry for path, summary in pages for entry in rows(path, summary)))
    tx.execute(
        "INSERT INTO store_unit_block_conflicts "
        "SELECT path, name, count(*) FROM store_unit_block_names GROUP BY path, name HAVING count(*) > 1",
    )


def lookup(
    tx: Connection, targets: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    wanted = list(targets)
    if not wanted:
        return {}
    result: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for path, name, key, form in tx.execute(
        "SELECT names.path, names.name, names.occurrence_key, names.form "
        "FROM json_each(?) AS wanted CROSS JOIN store_unit_block_names AS names "
        "ON names.path = json_extract(wanted.value, '$[0]') "
        "AND names.name = json_extract(wanted.value, '$[1]')",
        (json.dumps(wanted),),
    ):
        result.setdefault((path, name), []).append((key, form))
    return result


def review_current(tx: Connection) -> bool:
    from . import rederive

    return not rederive.owner_schema_behind(tx, required_version=rederive.BLOCK_CONFLICTS_OWNER_VERSION) and not tx.execute(
        "SELECT 1 FROM store_derivation_queue LIMIT 1",
    ).fetchone()


def review_conflicts(tx: Connection) -> Iterator[NameConflict]:
    """Page over the stored clashes and their matched authored links."""
    from .. import request_budget
    from .read import KEYS_PER_QUERY

    after = "", ""
    while True:
        request_budget.checkpoint()
        rows = tx.execute(
            "WITH conflicts AS ("
            f" SELECT path, name, units FROM {trusted_views.source(tx, CONFLICTS)}"
            " WHERE (path, name) > (?, ?) ORDER BY path, name LIMIT ?"
            "), linked AS ("
            " SELECT c.path, c.name, l.source_path, l.occurrence, l.line,"
            " row_number() OVER (PARTITION BY c.path, c.name ORDER BY l.source_path, l.occurrence) AS position,"
            " count(*) OVER (PARTITION BY c.path, c.name) AS total"
            # The target index holds an indexed probe here whatever the statistics of a hub page say.
            f" FROM conflicts AS c CROSS JOIN {trusted_views.source(tx, 'graph_unit_links_by_target')} AS l"
            " ON l.target_path = c.path AND l.fragment = '^' || c.name AND l.resolution = 'ambiguous'"
            ") SELECT c.path, c.name, c.units, l.source_path, l.occurrence, l.line, COALESCE(l.total, 0)"
            " FROM conflicts AS c LEFT JOIN linked AS l ON l.path = c.path AND l.name = c.name AND l.position <= ?"
            " ORDER BY c.path, c.name, l.position",
            (*after, KEYS_PER_QUERY, REVIEW_PAGE_SIZE),
        )
        count = 0
        for (path, name, units), group in groupby(rows, key=lambda row: row[:3]):
            records = tuple(group)
            links = tuple((source, occurrence, line) for _, _, _, source, occurrence, line, _ in records if source)
            yield NameConflict(path, name, units, links, records[0][-1])
            after = path, name
            count += 1
        if count < KEYS_PER_QUERY:
            return


def _cursor(path: str, name: str, after: tuple[str, int] | None) -> str | None:
    return json.dumps([path, name, *after], separators=(",", ":")) if after is not None else None


def review_link_page(tx: Connection, path: str, name: str, continuation: str) -> dict:
    """Continue an already admitted conflict, with its exact indexed link total."""
    from ..cli_ops import OpError

    if not tx.execute(
        f"SELECT 1 FROM {trusted_views.source(tx, CONFLICTS)} WHERE path = ? AND name = ?", (path, name),
    ).fetchone():
        raise OpError("REVIEW_ITEM_CHANGED", "the block name conflict has resolved")

    try:
        base, block, source, occurrence = json.loads(continuation)
        if (base, block) != (path, name) or not isinstance(source, str) or type(occurrence) is not int:
            raise ValueError
    except (TypeError, ValueError) as error:
        raise OpError("INVALID_CURSOR", "use the continuation from this review item") from error
    parameters = path, "^" + name
    where = (
        f" FROM {trusted_views.source(tx, 'graph_unit_links')}"
        " WHERE target_path = ? AND fragment = ? AND resolution = 'ambiguous'"
    )
    (count,) = tx.execute("SELECT count(*)" + where, parameters).fetchone()
    links = tx.execute(
        "SELECT source_path, occurrence, line" + where +
        " AND (source_path, occurrence) > (?, ?) ORDER BY source_path, occurrence LIMIT ?",
        (*parameters, source, occurrence, REVIEW_PAGE_SIZE + 1),
    ).fetchall()
    window = links[:REVIEW_PAGE_SIZE]
    return {
        "items": [{"path": path, "occurrence": occurrence, "line": line} for path, occurrence, line in window],
        "total": count,
        "continuation": _cursor(path, name, window[-1][:2] if len(links) > REVIEW_PAGE_SIZE else None),
    }
