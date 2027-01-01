"""The vault-resident record of bulk relayouts: the second durable source of prior paths.

A bulk relayout moves many pages without writing `moved_from` into each one, because that
would multiply its write cost. It records one row per moved page instead: the page's
`exomem_id` or none, its old path and its new path. The prior-path index folds these rows
into each page's claims. A row of a relayout that a later revert reversed claims nothing.

The record is `_Schema/relayout-record.yaml`:

    schema_version: 1
    relayouts:
      <relayout id>:
        reverted: false
        rows:
          - {exomem_id: <id or null>, old_path: <path>, new_path: <path>}
"""

from __future__ import annotations

import hashlib
import json
import stat
import threading
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection

from . import bounded_yaml, held_fs, kbdir, reserved_paths, vault
from .cli_ops import OpError

RECORD_NAME = reserved_paths.RELAYOUT_RECORD_NAME
COMMITTED_OPERATION = "relayout_operation"
_AUDIT_PREFIX = "relayout_audit:"
_MANIFEST_ORIGIN_PREFIX = "relayout_manifest_origin:"
_SCHEMA_VERSION = 1


def audit_key(operation: str) -> str:
    """The private store metadata key for one committed relayout's exact byte edits."""
    return _AUDIT_PREFIX + operation


def collection_manifest_origin(
    conn: Connection, collection_id: str, version: int,
) -> tuple[str, kbdir.Managed] | None:
    """The namespace of a historical declaration before its next recorded layout move."""
    row = conn.execute(
        "SELECT value FROM store_meta WHERE key >= ? AND key < ? ORDER BY key LIMIT 1",
        (_manifest_origin_key(collection_id, version), _manifest_origin_key(collection_id, 1 << 63)),
    ).fetchone()
    if row is None:
        return None
    path, source, unmanaged = json.loads(row[0])
    return path, kbdir.Managed(kbdir.Layout(source), tuple(unmanaged))


def manifest_origin_entry(collection_id: str, version: int, path: str, source: kbdir.Managed) -> tuple[str, str]:
    """Store the source namespace next to the last manifest version it interpreted."""
    return (
        _manifest_origin_key(collection_id, version),
        json.dumps((path, source.layout.value, source.unmanaged), ensure_ascii=False),
    )


def _manifest_origin_key(collection_id: str, version: int) -> str:
    # A SQLite version fits in 19 digits. Zero padding keeps version order in the metadata key index.
    return f"{_MANIFEST_ORIGIN_PREFIX}{collection_id}:{version:019d}"


def record_path(vault_root: Path) -> Path:
    return vault.kb_root(Path(vault_root)) / vault.SCHEMA_OVERLAY_DIRNAME / RECORD_NAME


def record_rel(vault_root: Path) -> str:
    return record_path(vault_root).relative_to(Path(vault_root)).as_posix()


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    clean = value.replace("\\", "/").strip().lstrip("/")
    return clean or None


@dataclass(frozen=True)
class Relayouts:
    """The rows that still claim, indexed by `exomem_id` and by new path for the refill."""

    by_id: dict[str, tuple[str, ...]] = field(default_factory=dict)
    by_new_path: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def claims(self, exomem_id: str | None, held: Iterable[str]) -> Iterator[str]:
        """The old paths that rows claim for one page: by its id, then by a path it holds."""
        if exomem_id is not None:
            yield from self.by_id.get(exomem_id, ())
        for path in held:
            yield from self.by_new_path.get(path, ())

    def __bool__(self) -> bool:
        return bool(self.by_id or self.by_new_path)


EMPTY = Relayouts()


def with_relayout(
    previous: bytes | None, operation: str, rows: Iterable[tuple[str | None, str, str]],
    *, reverts: str | None = None,
) -> bytes:
    """Append the path map and, for a revert, retire the earlier map's claims."""
    if previous is None:
        document = {"schema_version": _SCHEMA_VERSION, "relayouts": {}}
    else:
        document = _document(previous)
        if document is None:
            raise OpError("RELAYOUT_RECORD_INVALID", "Repair the relayout record before applying a move.")
    history = document["relayouts"]
    if operation in history:
        raise OpError("RELAYOUT_RECORD_EXISTS", "Resume the recorded relayout before starting another.")
    if reverts is not None:
        earlier = history.get(reverts)
        if not isinstance(earlier, dict) or earlier.get("reverted") is True:
            raise OpError("RELAYOUT_REVERT_MISSING", "Choose a relayout that still has an active record.")
        earlier["reverted"] = True
    history[operation] = {
        "reverted": False,
        "rows": [
            {"exomem_id": identity, "old_path": old, "new_path": new}
            for identity, old, new in rows
            if old != new
        ],
    }
    return vault.yaml.safe_dump(document, sort_keys=False).encode("utf-8")


def without_pages(previous: bytes, identities: Collection[str], paths: Collection[str]) -> bytes | None:
    """The record without the lines of these pages, or None when it has no line of them.

    A line without an id is theirs when both its paths are among `paths`. A record that cannot be read raises `OpError`.
    """
    from . import memory_refs

    document = _document(previous)
    if document is None:
        raise OpError("RELAYOUT_RECORD_INVALID", "Repair the relayout record before removing a page from it.")
    dropped = False
    for relayout in document["relayouts"].values():
        rows = relayout.get("rows") if isinstance(relayout, dict) else None
        if not isinstance(rows, list):
            continue
        kept = [row for row in rows if not isinstance(row, dict) or not (
            memory_refs.normalize_id(row["exomem_id"]) in identities if row.get("exomem_id") is not None
            else _clean(row.get("old_path")) in paths and _clean(row.get("new_path")) in paths
        )]
        dropped |= len(kept) != len(rows)
        relayout["rows"] = kept
    return vault.yaml.safe_dump(document, sort_keys=False).encode("utf-8") if dropped else None


def _document(text: str | bytes | None) -> dict | None:
    if not text:
        return None
    try:
        result = bounded_yaml.safe_load(text)
    except vault.yaml.YAMLError:
        return None
    if (isinstance(result, dict) and result.get("schema_version") == _SCHEMA_VERSION
            and isinstance(result.get("relayouts"), dict)):
        return result
    return None


@dataclass(frozen=True, slots=True)
class OperationRow:
    exomem_id: str | None
    old_path: str
    new_path: str


def operation_rows(text: bytes, operation: str) -> tuple[OperationRow, ...]:
    """The exact path pairs and identities that an active operation recorded."""
    from . import memory_refs

    document = _document(text)
    entry = None if document is None else document["relayouts"].get(operation)
    if not isinstance(entry, dict) or entry.get("reverted") is not False or not isinstance(entry.get("rows"), list):
        raise OpError("RELAYOUT_RECORD_INVALID", "The committed layout has no active record for this operation.")
    rows = []
    sources: set[str] = set()
    destinations: set[str] = set()
    for row in entry["rows"]:
        if not isinstance(row, dict):
            raise OpError("RELAYOUT_RECORD_INVALID", "The relayout record contains an invalid path pair.")
        old, new = row.get("old_path"), row.get("new_path")
        if not isinstance(old, str) or not old or not isinstance(new, str) or not new or old == new:
            raise OpError("RELAYOUT_RECORD_INVALID", "The relayout record contains an invalid path pair.")
        if old in sources or new in destinations:
            raise OpError("RELAYOUT_RECORD_INVALID", "The relayout record maps the same path more than once.")
        identity = row.get("exomem_id")
        if identity is not None and (not isinstance(identity, str) or memory_refs.normalize_id(identity) != identity):
            raise OpError("RELAYOUT_RECORD_INVALID", f"The relayout record contains an invalid identity at {old}.")
        rows.append(OperationRow(identity, old, new))
        sources.add(old)
        destinations.add(new)
    return tuple(rows)


def new_places(text: bytes | None) -> dict[str, str]:
    """The new path of each old path in the relayouts that stand. A malformed record names none."""
    document = _document(text)
    return {
        old: new
        for relayout in (() if document is None else document["relayouts"].values())
        if isinstance(relayout, dict) and relayout.get("reverted") is not True and isinstance(relayout.get("rows"), list)
        for row in relayout["rows"]
        if isinstance(row, dict)
        and (old := _clean(row.get("old_path"))) is not None and (new := _clean(row.get("new_path"))) is not None
    }


def parse(text: str | None) -> Relayouts:
    """The claiming rows of a record's text. A malformed record claims nothing.

    No check reports a malformed record yet; resolution keeps working on the pages' own
    lineage.
    """
    from . import memory_refs

    document = _document(text)
    if document is None:
        return EMPTY
    by_id: dict[str, list[str]] = {}
    by_new_path: dict[str, list[str]] = {}
    for relayout in document["relayouts"].values():
        if not isinstance(relayout, dict) or relayout.get("reverted") is True:
            continue
        rows = relayout.get("rows")
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict):
                continue
            old, new = _clean(row.get("old_path")), _clean(row.get("new_path"))
            if old is None or new is None or old == new:
                continue
            identity = memory_refs.normalize_id(row.get("exomem_id"))
            if identity is not None:
                by_id.setdefault(identity, []).append(old)
            elif row.get("exomem_id") is None:
                by_new_path.setdefault(new, []).append(old)
    return Relayouts(
        {key: tuple(dict.fromkeys(value)) for key, value in by_id.items()},
        {key: tuple(dict.fromkeys(value)) for key, value in by_new_path.items()},
    )


_CACHE: dict[str, tuple[object, Relayouts]] = {}
_CACHE_LOCK = threading.Lock()


def _parsed(key: str, raw: bytes | None) -> Relayouts:
    """`parse` of record bytes, cached by their digest: a large record parses once per content."""
    if raw is None:
        return EMPTY
    digest = hashlib.blake2b(raw, digest_size=16).digest()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None and cached[0] == digest:
        return cached[1]
    parsed = parse(raw.decode("utf-8", errors="replace"))
    with _CACHE_LOCK:
        _CACHE[key] = (digest, parsed)
    return parsed


def load(vault_root: Path, read_bytes: Callable[[str], bytes | None] | None = None) -> Relayouts:
    """The record's claiming rows.

    `read_bytes(rel)` reads the record where the caller's transaction sees it (a store
    commit), and the store serves it otherwise; both are cached by the record's digest. A
    record on disk is cached by its file signature, so a refill of many pages parses it once.
    """
    root = Path(vault_root)
    rel = record_rel(root)
    if read_bytes is not None:
        return _parsed(f"bytes:{root}", read_bytes(rel))
    from .vault_store import read

    def served() -> tuple[bytes | None]:
        try:
            return (read.owned_bytes(root, rel),)
        except FileNotFoundError:
            return (None,)

    # A one-tuple tells a served record the store lacks (no relayout) from a path it does not serve.
    stored = read.from_store(root, rel, served)
    if stored is not None:
        return _parsed(f"bytes:{root}", stored[0])
    path = root / rel
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return EMPTY
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return EMPTY
    signature = held_fs.stat_witness(info)
    key = str(path)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        with reserved_paths._subsystem_authority_scope("layout"):
            data = reserved_paths._read_owner_bytes(root, path, reserved_paths.LAYOUT_RECORD_DESCRIPTOR_ID, limit=info.st_size)
        if held_fs.stat_witness(path.lstat()) != signature:
            return EMPTY
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError, RuntimeError, held_fs.HeldFsError):
        return EMPTY
    parsed = parse(text)
    with _CACHE_LOCK:
        _CACHE[key] = (signature, parsed)
    return parsed
