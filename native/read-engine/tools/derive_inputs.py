"""State what `evermatter-read derive` takes from outside a page, as one JSON file.

`derive_inputs.py --vault ROOT --store FILE --out FILE`: FILE is the vault's store, or a copy of it. The store is
opened read-only and nothing under ROOT is written. The output names every path of the store, so keep it where the
store is and delete it after the comparison.

`--from-files` makes the store first: a new FILE with the rows that Python derives from the Markdown files under
ROOT, and from the schema files the vault owns, for a vault that has no store. Under a policy that selects pages by
class, such a store has unresolved scopes, because Python derives them before the classes.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from evermatter import layout, memory_refs, save_state_rows, semantic_units
from evermatter.vault_store import ownership, rederive, sensitivity_lineage, verify


def _store_from_files(vault_root: Path, store: Path) -> None:
    # A link through a former path resolves by the identity index; without one, Python leaves out the edge that a
    # store's own writer derives.
    memory_refs.ReferenceIndex(vault_root).rebuild_all()
    verify.derive_expected(vault_root, store)
    markdown = {path.relative_to(vault_root).as_posix() for path in vault_root.rglob("*.md") if path.is_file()}
    schema = {file.rel for file in ownership.iter_owned(vault_root) if file.ownership is ownership.Ownership.PAGE}
    files = ((path, vault_root / path) for path in sorted(markdown | schema))
    pages = ((path, file.read_bytes(), file.stat().st_mtime_ns) for path, file in files)
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("CREATE TABLE store_pages (path TEXT PRIMARY KEY, body BLOB NOT NULL, mtime_ns INTEGER NOT NULL)")
        conn.executemany("INSERT INTO store_pages VALUES (?, ?, ?)", pages)
        conn.execute("CREATE TABLE store_binaries (path TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        conn.execute("CREATE TABLE store_meta (key TEXT PRIMARY KEY, value TEXT)")
        # As the migration does, which derives its rows from the files too (`rederive.record_derived_from_files`).
        conn.execute("INSERT INTO store_meta VALUES (?, ?)", (rederive.CATEGORY_LIMIT, str(semantic_units.MAX_CATEGORIES)))
        # Python asks it whose rows a page shows. A vault without a store has its rows in files, so none is there.
        conn.execute("CREATE TABLE collections (collection_id, manifest_path, source_path, layout, view_mode)")
        sensitivity_lineage.create_outside_tables(conn)
        sensitivity_lineage.create_schema(conn)
        owned = sorted(path for path in markdown | schema if ownership.classify(path) is ownership.Ownership.PAGE)
        sensitivity_lineage.derive_pages(conn, vault_root, owned, sensitivity_lineage.stored_page_source(conn))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--vault", "--store", "--out"):
        parser.add_argument(name, type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--from-files", action="store_true")
    options = parser.parse_args()
    layout.bind(options.vault)
    if options.from_files:
        if options.store.exists():
            parser.error("--from-files makes a new store")
        _store_from_files(options.vault, options.store)
    store = sqlite3.connect(f"{options.store.as_uri()}?mode=ro", uri=True)
    inputs = save_state_rows.state(options.vault, store)
    options.out.write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
