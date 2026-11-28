"""Store-owner index of neutral unit names from the lexical structure."""

from __future__ import annotations

import json
from collections.abc import Iterable
from sqlite3 import Connection

from .. import semantic_index

TABLE = "store_unit_block_names"


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS store_unit_block_names (
        path TEXT NOT NULL,
        name TEXT NOT NULL,
        occurrence_key TEXT NOT NULL,
        form TEXT NOT NULL,
        PRIMARY KEY (path, name, occurrence_key)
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
    tx.execute("DELETE FROM store_unit_block_names WHERE path = ?", (path,))
    if raw_summary is not None:
        _insert(tx, rows(path, raw_summary))


def derive_catalogue(tx: Connection) -> None:
    """Fill the projection once, during migration, from the verified catalogue."""
    pages = tx.execute("SELECT path, structure_json FROM pages WHERE structure_json IS NOT NULL")
    _insert(tx, (entry for path, summary in pages for entry in rows(path, summary)))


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
