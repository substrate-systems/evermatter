"""Canonicity rows for the files a store-mode vault holds.

OpenSpec make-vault-store-canonical D11 and task 5.3. The table is an owner
object, not a collection-schema revision: a build that predates it opens the
same store and simply never reads the table, while this build's owner pass
creates and fills it. The row's hash, size, format and derivation are read
from the existing Source/Evidence custody fields when a companion page binds
the file (`originals.binary_binding`); no second metadata channel is invented.
An origin a migration or upgrade cannot prove stays the visible value
"unknown" rather than a guessed channel.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from sqlite3 import Connection

from .. import originals
from ..governance import trusted_views
from . import ownership

TABLE = "store_canonicity"
BY_HASH = "store_canonicity_by_hash"
BY_PARENT = "store_canonicity_by_parent"
FILL_KEY = "vault_store_canonicity_fill"

# Derivation is a closed attribute of this store schema. Original rows have no
# parent; derived rows name their parent hash and the transform that made them.
DDL = (
    f"""CREATE TABLE IF NOT EXISTS {TABLE}(
      path TEXT PRIMARY KEY,
      origin TEXT NOT NULL,
      sha256 TEXT NOT NULL,
      size INTEGER NOT NULL,
      format TEXT NOT NULL,
      derivation TEXT NOT NULL CHECK(derivation IN ('original', 'derived')),
      derived_from_sha256 TEXT,
      derived_from_path TEXT,
      transform TEXT,
      revision INTEGER NOT NULL,
      superseded_revision INTEGER,
      CHECK((derivation = 'original') = (derived_from_sha256 IS NULL)),
      CHECK((derivation = 'derived') = (transform IS NOT NULL)),
      CHECK(superseded_revision IS NULL OR derivation = 'derived')
    ) STRICT""",
    f"CREATE INDEX IF NOT EXISTS {BY_HASH} ON {TABLE}(sha256, derivation, path)",
    f"CREATE INDEX IF NOT EXISTS {BY_PARENT} ON {TABLE}(derived_from_sha256, path)",
)


@dataclass(frozen=True, slots=True)
class Custody:
    """The canonicity facts one stored file carries."""

    origin: str
    format: str
    derivation: str = "original"
    derived_from_sha256: str | None = None
    transform: str | None = None


@dataclass(frozen=True, slots=True)
class Supersession:
    """Name a false original and the true original that supersedes it."""

    copy_path: str
    original_path: str
    transform: str


@dataclass(frozen=True, slots=True)
class Resolution:
    """The true original behind a citation of a superseded copy."""

    cited_path: str
    original_path: str
    transform: str

    def as_dict(self) -> dict[str, str]:
        return {
            "cited_path": self.cited_path,
            "original_path": self.original_path,
            "transform": self.transform,
        }


class SupersessionConflict(ValueError):
    """A supersession cannot bind the rows it names."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(reason)
        self.path, self.reason = path, reason


def _has_original_path_column(conn: Connection) -> bool:
    return any(row[1] == "derived_from_path" for row in conn.execute(f"PRAGMA table_info({TABLE})"))


def _ensure_original_path_column(conn: Connection) -> None:
    """Add the nullable path column a store written before it lacks; no owner-schema revision turns,
    because there is nothing to derive for old rows and a revision would force a full rederive pass."""
    if present(conn) and not _has_original_path_column(conn):
        conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN derived_from_path TEXT")


def create_schema(conn: Connection) -> None:
    """Create the owner object; safe to repeat in every owner pass."""
    for statement in DDL:
        conn.execute(statement)
    _ensure_original_path_column(conn)


def ensure_adopted(conn: Connection) -> None:
    """Create the object inside a write that reached a store an owner pass has not upgraded."""
    create_schema(conn)
    conn.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (FILL_KEY, "pending"),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO store_mode_objects(name, type) VALUES (?, ?)",
        (
            (TABLE, "table"),
            (BY_HASH, "index"),
            (BY_PARENT, "index"),
        ),
    )


def present(conn: Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
    ).fetchone() is not None


def _frontmatter(value: str | None) -> dict[str, object]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _companion_fields(conn: Connection, rel: str, sha256: str, size: int) -> dict[str, object]:
    """The custody fields of the binary's companion page when they bind these exact bytes."""
    row = conn.execute(
        "SELECT frontmatter_json FROM store_pages WHERE path = ?", (originals.sidecar_key(rel),)
    ).fetchone()
    fields = _frontmatter(None if row is None else row[0])
    binding = originals.binary_binding(fields)
    exact = binding is not None and (binding.path, binding.sha256, binding.size) == (rel, sha256, size)
    return fields if exact else {}


def _format(fields: Mapping[str, object], rel: str) -> str:
    """The format the existing custody fields state, else the file suffix's plain fact."""
    for key in ("media_type", "format"):  # nosemgrep: ep-word-set -- closed custody field names, not vocabulary.
        value = fields.get(key)
        if isinstance(value, str) and value:
            return value
    suffix = rel.rpartition(".")[2] if "." in rel.rpartition("/")[2] else ""
    return suffix or "unknown"


def custody_for_page(conn: Connection, rel: str, *, default_origin: str) -> Custody:
    """Read a stored page's own custody fields into the canonicity shape."""
    row = conn.execute(
        "SELECT frontmatter_json FROM store_pages WHERE path = ?", (rel,)
    ).fetchone()
    fields = _frontmatter(None if row is None else row[0])
    transcription = fields.get("transcription")
    if isinstance(transcription, dict) and originals.is_sha256(transcription.get("sha256")):
        # The existing transcription custody block: the text derives from those bytes.
        return Custody(
            str(transcription.get("origin") or default_origin),
            "markdown",
            derivation="derived",
            derived_from_sha256=str(transcription["sha256"]),
            transform="transcription",
        )
    if ownership.is_markdown(rel):
        return Custody(default_origin, "markdown")
    suffix = rel.rpartition(".")[2] if "." in rel.rpartition("/")[2] else ""
    return Custody(default_origin, suffix or "unknown")


def custody_for_binary(
    conn: Connection, rel: str, sha256: str, size: int, *, default_origin: str
) -> Custody:
    """Read the existing companion custody fields of a stored binary."""
    fields = _companion_fields(conn, rel, sha256, size)
    descriptor = fields.get(originals.GOVERNANCE_COMPANION)
    if isinstance(descriptor, dict) and originals.is_sha256(descriptor.get("parent_sha256")):
        # A scene frame's existing companion custody binds its exact parent bytes.
        return Custody(
            default_origin,
            _format(fields, rel),
            derivation="derived",
            derived_from_sha256=str(descriptor["parent_sha256"]),
            transform=str(descriptor.get("artifact_class") or "scene-frame"),
        )
    return Custody(default_origin, _format(fields, rel))


def upsert(
    conn: Connection,
    rel: str,
    sha256: str,
    size: int,
    revision: int,
    custody: Custody,
) -> None:
    existing = conn.execute(
        f"SELECT derivation, derived_from_sha256, transform, superseded_revision FROM {TABLE} WHERE path = ?", (rel,)
    ).fetchone()
    if existing is not None and existing[0] == "derived" and custody.derivation == "original":
        custody = Custody(
            custody.origin, custody.format, derivation="derived",
            derived_from_sha256=str(existing[1]), transform=str(existing[2]),
        )
    conn.execute(
        f"INSERT INTO {TABLE}(path, origin, sha256, size, format, derivation, "
        "derived_from_sha256, transform, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET origin=excluded.origin, sha256=excluded.sha256, "
        "size=excluded.size, format=excluded.format, derivation=excluded.derivation, "
        "derived_from_sha256=excluded.derived_from_sha256, transform=excluded.transform, "
        "revision=excluded.revision",
        (
            rel,
            custody.origin,
            sha256,
            size,
            custody.format,
            custody.derivation,
            custody.derived_from_sha256,
            custody.transform,
            revision,
        ),
    )


def remove(conn: Connection, rel: str) -> None:
    if present(conn):
        conn.execute(f"DELETE FROM {TABLE} WHERE path = ?", (rel,))


def move(conn: Connection, src: str, dst: str, revision: int) -> bool:
    """Move the row, reporting whether the source carried one to move."""
    if not present(conn):
        return False
    conn.execute(f"DELETE FROM {TABLE} WHERE path = ?", (dst,))
    moved = bool(conn.execute(
        f"UPDATE {TABLE} SET path = ?, revision = ? WHERE path = ?", (dst, revision, src)
    ).rowcount)
    if _has_original_path_column(conn):
        conn.execute(
            f"UPDATE {TABLE} SET derived_from_path = ? WHERE derived_from_path = ?", (dst, src)
        )
    return moved


def derivations(conn: Connection) -> Iterator[tuple]:
    """Each row as its path, the path it derives from, and the facts of its derivation, which no page states.

    A page commit stamps its own origin, revision and size on the row, so those are left out.
    """
    if not present(conn):
        return iter(())
    parent = "derived_from_path" if _has_original_path_column(conn) else "NULL"
    return conn.execute(
        f"SELECT path, {parent}, derivation, derived_from_sha256, transform, superseded_revision FROM {TABLE}"
    )


def record_page(conn: Connection, rel: str, sha256: str, size: int, revision: int, *, origin: str) -> None:
    if present(conn):
        upsert(conn, rel, sha256, size, revision, custody_for_page(conn, rel, default_origin=origin))


def record_binary(conn: Connection, rel: str, sha256: str, size: int, revision: int, *, origin: str) -> None:
    if present(conn):
        upsert(conn, rel, sha256, size, revision, custody_for_binary(conn, rel, sha256, size, default_origin=origin))


def refresh_bound_binary(conn: Connection, companion_rel: str, revision: int, *, origin: str) -> None:
    """Re-read the binary row whose companion page changed in the same commit."""
    if not present(conn):
        return
    row = conn.execute(
        "SELECT frontmatter_json FROM store_pages WHERE path = ?", (companion_rel,)
    ).fetchone()
    binding = originals.binary_binding(_frontmatter(None if row is None else row[0]))
    if binding is None:
        return
    binary = conn.execute(
        "SELECT sha256, size, revision FROM store_binaries WHERE path = ?", (binding.path,)
    ).fetchone()
    if binary is not None:
        record_binary(conn, binding.path, binary[0], binary[1], revision, origin=origin)


def supersede(conn: Connection, change: Supersession, revision: int) -> str:
    """Flip a false original to derived in the same transaction as its true original."""
    if not present(conn):
        raise SupersessionConflict(change.copy_path, "the canonicity table is not present")
    original = conn.execute(
        f"SELECT sha256, derivation FROM {TABLE} WHERE path = ?", (change.original_path,)
    ).fetchone()
    copy = conn.execute(
        f"SELECT sha256, derivation FROM {TABLE} WHERE path = ?", (change.copy_path,)
    ).fetchone()
    if change.copy_path == change.original_path or not change.transform:
        raise SupersessionConflict(
            change.copy_path, "a supersession names a distinct original and its transform"
        )
    if original is None:
        raise SupersessionConflict(change.original_path, "the store records no original there")
    if copy is None:
        raise SupersessionConflict(change.copy_path, "the store records no copy there")
    if original[1] != "original":
        raise SupersessionConflict(change.original_path, "the superseding file is not recorded as original")
    if copy[1] != "original":
        raise SupersessionConflict(change.copy_path, "the copy is not recorded as original")
    _ensure_original_path_column(conn)
    conn.execute(
        f"UPDATE {TABLE} SET derivation = 'derived', derived_from_sha256 = ?, derived_from_path = ?, "
        "transform = ?, revision = ?, superseded_revision = ? WHERE path = ?",
        (original[0], change.original_path, change.transform, revision, revision, change.copy_path),
    )
    return str(copy[0])


def true_original(conn: Connection, rel: str) -> Resolution | None:
    """Resolve a citation of a superseded copy to the true original it derives from.

    Only a row marked by the supersession itself redirects. Other derived rows, such
    as transcriptions and scene frames, are readings of their source rather than copies
    that stand in for an original.
    """
    if not present(conn):
        return None
    # A request reads this on its snapshot, so page reads go through the trusted view the store guard allows.
    pages = trusted_views.source(conn, "store_pages")
    page = conn.execute(
        f"SELECT frontmatter_json FROM {pages} WHERE path = ?", (rel,)  # noqa: S608
    ).fetchone()
    binding = originals.binary_binding(_frontmatter(None if page is None else page[0]))
    cited_binary = binding.path if binding is not None else rel
    has_path = _has_original_path_column(conn)
    row = conn.execute(
        f"SELECT derived_from_sha256, transform, superseded_revision FROM {TABLE} WHERE path = ?",
        (cited_binary,),
    ).fetchone()
    if row is None or row[2] is None:
        return None
    transform = str(row[1])
    parent_path = None
    if has_path:
        recorded = conn.execute(
            f"SELECT derived_from_path FROM {TABLE} WHERE path = ?", (cited_binary,)
        ).fetchone()
        parent_path = None if recorded is None else recorded[0]
    seen = {cited_binary}
    current = cited_binary
    parent_hash = row[0]
    for _ in range(8):
        if parent_path:
            target = conn.execute(
                f"SELECT path, derivation, derived_from_sha256, superseded_revision, derived_from_path "
                f"FROM {TABLE} WHERE path = ?",
                (parent_path,),
            ).fetchone()
            if target is None:
                # The recorded original is gone: follow its hash only to a sole original, never a twin.
                twins = conn.execute(
                    f"SELECT path, derivation, derived_from_sha256, superseded_revision, derived_from_path "
                    f"FROM {TABLE} WHERE sha256 = ? AND derivation = 'original' LIMIT 2",
                    (parent_hash,),
                ).fetchall()
                if len(twins) != 1:
                    return None
                target = twins[0]
        else:
            if not isinstance(parent_hash, str) or not parent_hash:
                return None
            target = conn.execute(
                f"SELECT path, derivation, derived_from_sha256, superseded_revision"
                f"{', derived_from_path' if has_path else ''} FROM {TABLE} "
                "WHERE sha256 = ? ORDER BY derivation = 'original' DESC, path LIMIT 1",
                (parent_hash,),
            ).fetchone()
            if target is None:
                return None
        current = str(target[0])
        if current in seen:
            return None
        seen.add(current)
        if target[3] is None:
            if target[1] != "original":
                return None
            break
        parent_hash = target[2]
        parent_path = target[4] if has_path else None
    else:
        return None
    original_path = current
    if binding is not None:
        companion_path = originals.sidecar_key(current)
        exists = conn.execute(
            f"SELECT 1 FROM {pages} WHERE path = ?", (companion_path,)  # noqa: S608
        ).fetchone()
        if exists is not None:
            original_path = companion_path
    return Resolution(rel, original_path, transform)


_CONVERGE_BATCH = 500


def converge(conn: Connection, *, origin: str = "unknown") -> None:
    """Bring the rows in step with the stored files in bounded primary-key batches.

    A row whose hash or size no longer matches its stored file is the edit of an
    older build that did not know this table; recording it again keeps a governed
    supersession's derivation through ``upsert``.
    """
    if not present(conn):
        return
    for table, recorder in (
        ("store_pages", record_page),
        ("store_binaries", record_binary),
    ):
        after = ""
        while True:
            batch = conn.execute(
                f"SELECT p.path, p.sha256, p.size, p.revision FROM {table} p "  # noqa: S608
                f"LEFT JOIN {TABLE} c ON c.path = p.path WHERE p.path > ? "
                "AND (c.path IS NULL OR c.sha256 != p.sha256 OR c.size != p.size) "
                "ORDER BY p.path LIMIT ?",
                (after, _CONVERGE_BATCH),
            ).fetchall()
            if not batch:
                break
            for rel, sha256, size, revision in batch:
                recorder(conn, rel, sha256, size, revision, origin=origin)
            after = str(batch[-1][0])
    conn.execute(
        f"DELETE FROM {TABLE} WHERE NOT EXISTS (SELECT 1 FROM store_pages WHERE store_pages.path = {TABLE}.path) "
        f"AND NOT EXISTS (SELECT 1 FROM store_binaries WHERE store_binaries.path = {TABLE}.path)"
    )
    conn.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (FILL_KEY, "done"),
    )


def fill_pending(conn: Connection) -> bool:
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (FILL_KEY,)).fetchone()
    return row is not None and row[0] == "pending"


def rows(conn: Connection) -> list[dict[str, object]]:
    """The exportable rows, in path order."""
    if not present(conn):
        return []
    columns = (
        "path", "origin", "sha256", "size", "format", "derivation",
        "derived_from_sha256", "transform", "revision", "superseded_revision",
    )
    has_path = _has_original_path_column(conn)
    selected = (*columns, "derived_from_path") if has_path else columns
    exported = []
    for row in conn.execute(f"SELECT {', '.join(selected)} FROM {TABLE} ORDER BY path"):
        entry = dict(zip(columns, row[: len(columns)], strict=True))
        entry["derived_from_path"] = row[len(columns)] if has_path else None
        exported.append(entry)
    return exported
