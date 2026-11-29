"""Keep a canonical page identity independent of its path and public reference."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from sqlite3 import Connection
from typing import NamedTuple

from . import derivation, ownership

TABLE = "store_page_lifetimes"


class Stamp(NamedTuple):
    """A canonical page version. A null path names the recorded retirement revision."""

    identity: str
    path: str | None
    revision: int


@dataclass(frozen=True, slots=True)
class Lifetime:
    identity: str
    path: str | None
    revision: int | None
    frontmatter_json: str | None
    retired_revision: int | None

    @property
    def stamp(self) -> Stamp:
        revision = self.revision if self.path is not None else self.retired_revision
        if revision is None:
            raise ValueError("The page lifetime has no canonical version.")
        return Stamp(self.identity, self.path, revision)


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS store_page_lifetimes (
        identity TEXT PRIMARY KEY,
        path TEXT UNIQUE,
        retired_revision INTEGER CHECK (retired_revision > 0),
        CHECK ((path IS NULL) = (retired_revision IS NOT NULL))
    ) STRICT, WITHOUT ROWID""")


def installed(conn: Connection) -> bool:
    """Older owner schemas may still be serving while the owner pass is pending."""
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (TABLE,),
    ).fetchone() is not None


def _ensure(tx: Connection, paths: Sequence[str]) -> None:
    if paths:
        tx.execute(
            "INSERT INTO store_page_lifetimes(identity, path) "
            "SELECT lower(hex(randomblob(16))), page.path FROM json_each(?) AS wanted "
            "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = wanted.value "
            "WHERE NOT EXISTS (SELECT 1 FROM store_page_lifetimes AS held WHERE held.path = page.path) "
            "ON CONFLICT(path) DO NOTHING",
            (json.dumps(paths),),
        )


def bootstrap(tx: Connection, after: str) -> str | None:
    """Give one batch of existing Markdown pages identities, without editing their bytes."""
    paths = [path for (path,) in tx.execute(
        "SELECT path FROM store_pages INDEXED BY store_pages_meta WHERE path > ? ORDER BY path LIMIT ?",
        (after, derivation.BATCH_PAGES),
    )]
    register_existing(tx, paths)
    return paths[-1] if len(paths) == derivation.BATCH_PAGES else None


def register_existing(tx: Connection, paths: Sequence[str]) -> None:
    """Register the canonical Markdown in an existing owner-pass batch."""
    _ensure(tx, [path for path in paths if ownership.is_markdown(path)])


def apply(
    tx: Connection, revision: int, *, puts: Sequence[str], deletes: Sequence[str], moves: Sequence[tuple[str, str]],
    births: Mapping[str, str] | None = None,
) -> list[str]:
    """Keep identity changes in the canonical transaction that applies these disjoint page changes.

    `births` gives new pages the identities their lineage preparation minted for them. Return each such path
    that already had an identity, which the caller refuses: its staged bindings name another page.
    """
    taken = []
    if births:
        taken = [path for (path,) in tx.execute(
            "SELECT path FROM store_page_lifetimes WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(births)),),
        )]
        if taken:
            return taken
        tx.execute(
            "INSERT INTO store_page_lifetimes(identity, path) SELECT value, key FROM json_each(?)",
            (json.dumps(dict(births)),),
        )
    if deletes:
        tx.execute(
            "UPDATE store_page_lifetimes SET path = NULL, retired_revision = ? "
            "WHERE path IN (SELECT value FROM json_each(?))",
            (revision, json.dumps(deletes)),
        )
    if moves:
        tx.execute(
            "UPDATE store_page_lifetimes AS held SET path = wanted.value->>1 FROM json_each(?) AS wanted "
            "WHERE held.path = wanted.value->>0",
            (json.dumps(moves),),
        )
    _ensure(tx, [
        *(path for path in puts if ownership.is_markdown(path)),
        *(dst for src, dst in moves if ownership.is_markdown(src) or ownership.is_markdown(dst)),
    ])
    return taken


def by_identity(conn: Connection, identities: Sequence[str]) -> dict[str, Lifetime]:
    """Load live pages and confirmed retirements. A missing identity supplies no proof."""
    return {page.identity: page for page in _load(conn, identities, "identity")}


def by_path(conn: Connection, paths: Sequence[str]) -> dict[str, Lifetime]:
    """Bind authorized paths to their current canonical identities in the same snapshot."""
    return {page.path: page for page in _load(conn, paths, "path") if page.path is not None}


def matches(conn: Connection, stamps: Sequence[Stamp]) -> bool:
    """Check exact versions and retirements in one batch without reading frontmatter."""
    return conn.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM json_each(?) AS wanted "
        "LEFT JOIN store_page_lifetimes AS held ON held.identity = wanted.value->>0 "
        "LEFT JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = held.path "
        "WHERE held.identity IS NULL OR held.path IS NOT (wanted.value->>1) "
        "OR coalesce(page.revision, held.retired_revision) IS NOT (wanted.value->>2))",
        (json.dumps(stamps),),
    ).fetchone()[0] == 1


def _load(conn: Connection, keys: Sequence[str], column: str) -> list[Lifetime]:
    if not conn.in_transaction:
        raise ValueError("Page lifetime reads require a pinned store snapshot.")
    return [Lifetime(*row) for row in conn.execute(
        "SELECT held.identity, held.path, page.revision, page.frontmatter_json, held.retired_revision "
        f"FROM json_each(?) AS wanted CROSS JOIN store_page_lifetimes AS held ON held.{column} = wanted.value "
        "LEFT JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = held.path "
        "WHERE page.revision IS NOT NULL OR held.retired_revision IS NOT NULL",
        (json.dumps(keys),),
    )]
