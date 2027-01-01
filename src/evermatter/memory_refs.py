"""Persistent identity and canonical references for governed Markdown pages."""

from __future__ import annotations

import contextlib
import contextvars
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeVar, overload
from urllib.parse import unquote

from . import (
    access,
    call_spans,
    context_refs,
    foreground_priority,
    page_ids,
    request_budget,
    reserved_paths,
    state_paths,
)
from . import vault as vault_module
from .kbdir import managed_join, managed_root, managed_split

if TYPE_CHECKING:
    from . import page_lineage
    from .pending_recall import ReferenceProjection
    from .semantic_contract import ReferenceIdentitySnapshot

log = logging.getLogger(__name__)

# Cached negative rows must rebuild when frontmatter recognition changes.
SCHEMA_VERSION = 6
# The two keys a note's identity may sit under. A closed pair that the rename of stored
# identifiers fixes, not vocabulary.
# nosemgrep: ep-word-set -- closed pair fixed by the rename-stored-identifiers-to-evermatter spec
IDENTITY_KEYS = ("exomem_id", "evermatter_id")
# The key the one writer emits. A note written before it took over keeps `exomem_id`, which every
# reader still reads.
ID_FIELD = IDENTITY_KEYS[1]
# The key the writer emitted before `ID_FIELD`: the governed rewrite renames it away, its
# rollback restores it.
LEGACY_ID_FIELD = IDENTITY_KEYS[0]
# The namespace that names a page in a reference: `<scheme>://memory/<id>`.
NAMESPACE = "memory/"
# The prefix every emitted memory reference carries. It follows `context_refs.SCHEME`.
REF_PREFIX = f"{context_refs.SCHEME}://{NAMESPACE}"
# The canonical prefix of a memory reference in each scheme a reference may carry.
REF_PREFIXES = context_refs.spellings(REF_PREFIX)
_REFERENCE_REBUILD_LOCK = threading.Lock()


def _sqlite_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
    with reserved_paths._subsystem_authority_scope("memory_refs"):
        return _sqlite_connect_owned(database, *args, **kwargs)


def _sqlite_connect_owned(
    database: Any, *args: Any, **kwargs: Any
) -> sqlite3.Connection:
    return sqlite3.connect(database, *args, **kwargs)


# Not frozen: contextlib assigns __traceback__ when an exception leaves a generator context manager.
@dataclass(eq=False)
class ReferenceError(Exception):
    code: str
    reason: str
    #: The page into which the named one was merged, for the caller that can answer with it (`MERGED_CODE`).
    kept: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


_ID_ALLOCATION: contextvars.ContextVar[
    tuple[list[str], tuple[str, ...] | None] | None
] = contextvars.ContextVar("memory_id_allocation", default=None)


@contextlib.contextmanager
def _allocated_ids(expected: Iterable[str] | None = None) -> Iterator[list[str]]:
    """Retain a native writer's exact page identities across preparation and execution."""
    identities: list[str] = []
    sealed = tuple(expected) if expected is not None else None
    if sealed is not None and any(normalize_id(value) != value for value in sealed):
        raise ValueError("native page allocation is invalid")
    token = _ID_ALLOCATION.set((identities, sealed))
    try:
        yield identities
        if sealed is not None and len(identities) != len(sealed):
            raise ValueError("native page allocation count changed")
    finally:
        _ID_ALLOCATION.reset(token)


def new_id() -> str:
    # Activated exact-approval retries need the same staged bytes.  The gate
    # only supplies this deterministic value inside one canonical writer
    # operation; ordinary and v1 callers retain UUID4 identities.
    from . import vocabulary_gate

    generated = vocabulary_gate.deterministic_memory_id()
    allocation = _ID_ALLOCATION.get()
    if allocation is None:
        return generated if generated is not None else str(uuid.uuid4())
    identities, sealed = allocation
    ordinal = len(identities)
    if sealed is not None:
        if ordinal >= len(sealed) or generated is not None and generated != sealed[ordinal]:
            raise ValueError("native page allocation changed")
        generated = sealed[ordinal]
    value = generated if generated is not None else str(uuid.uuid4())
    identities.append(value)
    return value


_NORMALIZED_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def normalize_id(value: object) -> str | None:
    if type(value) is str and _NORMALIZED_ID.fullmatch(value) is not None:
        return value  # The text that the parse below gives back.
    try:
        parsed = uuid.UUID(str(value or "").strip())
    except (ValueError, AttributeError, TypeError):
        return None
    return str(parsed)


def memory_ref(identity: str) -> str:
    """The one emitter of a memory reference: the scheme this release writes, then the id."""
    normalized = normalize_id(identity)
    if normalized is None:
        raise ValueError(f"invalid memory id: {identity!r}")
    return f"{REF_PREFIX}{normalized}"


def has_ref_prefix(value: object) -> bool:
    """Whether `value` starts like a memory reference, in either scheme, whatever follows."""
    return context_refs.parse_ref(str(value or "").strip(), NAMESPACE) is not None


def parse_memory_ref(value: object) -> str | None:
    """The normalized id a memory reference in either scheme names, else None."""
    rest = context_refs.parse_ref(str(value or "").strip(), NAMESPACE)
    return None if rest is None else normalize_id(rest)


def canonical_id(value: object) -> str | None:
    """The id of `value` when it is a canonical memory ref in either scheme, else None.

    Canonical is a lower-case scheme and namespace, then the normalized id, with nothing around
    it. Compare and key references by this id, never by their text: the two schemes spell one
    page two ways.
    """
    if not isinstance(value, str):
        return None
    identity = parse_memory_ref(value)
    if identity is None or value not in {prefix + identity for prefix in REF_PREFIXES}:
        return None
    return identity


def is_canonical_ref(value: object) -> bool:
    """Whether `value` is a memory ref in either scheme, id normalized, nothing around it."""
    return canonical_id(value) is not None


def canonical_memory_ref(value: str) -> str:
    """`value` in the stored spelling when it is a canonical memory ref in either scheme; else a
    ValueError. A store keys a page by this, so a ref in either scheme finds one entry."""
    if not is_canonical_ref(value):
        raise ValueError("memory_ref_not_canonical")
    return context_refs.stored(value)


def names_reference(value: object) -> bool:
    """Whether `value` is a product reference URL, not a title or a path, in either scheme."""
    return context_refs.parse_ref(str(value or "").strip()) is not None


@dataclass(frozen=True)
class NoteIdentity:
    """What one note's frontmatter says about its identity, read by `read_identity`.

    ``id`` is the normalized UUID and is set only when ``status`` is ``valid``: a ``malformed`` or
    ``conflict`` note has no identity. ``raw`` is the text as stored, or both values for a conflict.
    ``present`` is whether the frontmatter names an identity key at all, even with no value.
    """

    status: Literal["missing", "valid", "malformed", "conflict"]
    id: str | None = None
    raw: str = ""
    present: bool = False

    @property
    def invalid(self) -> bool:
        """Whether the note names an unusable identity: a malformed value or a conflict."""
        return self.status in ("malformed", "conflict")

    @property
    def error(self) -> ReferenceError | None:
        """The integrity error of a conflicting note, else None."""
        if self.status != "conflict":
            return None
        return ReferenceError(
            "IDENTITY_CONFLICT",
            f"the note holds {self.raw}; keep one value of {' or '.join(IDENTITY_KEYS)}",
        )


def read_identity(frontmatter: Mapping[str, Any] | None) -> NoteIdentity:
    """The one reader of a note's identity: either key; two different values are an integrity error.

    Both keys with the same value are one identity. Both keys with different values give status
    ``conflict`` and no id, so no caller resolves or indexes either value.
    """
    fields = frontmatter if isinstance(frontmatter, Mapping) else {}
    named = [(key, fields[key]) for key in IDENTITY_KEYS if key in fields]
    held = [(key, value) for key, value in named if value is not None]
    if not held:
        return NoteIdentity("missing", present=bool(named))
    normalized = [normalize_id(value) for _, value in held]
    texts = [str(value) for _, value in held]
    if len(held) > 1:
        same = (
            normalized[0] == normalized[1]
            if normalized[0] is not None and normalized[1] is not None
            else normalized[0] is None
            and normalized[1] is None
            and texts[0].strip() == texts[1].strip()
        )
        if not same:
            both = ", ".join(f"{key}: {text}" for (key, _), text in zip(held, texts, strict=True))
            return NoteIdentity("conflict", raw=both, present=True)
    if normalized[0] is None:
        return NoteIdentity("malformed", raw=texts[0], present=True)
    return NoteIdentity("valid", id=normalized[0], raw=texts[0], present=True)


def identity_entry(identity: str) -> tuple[str, str]:
    """The one writer of a note's identity: the frontmatter key and value, never both keys."""
    return ID_FIELD, identity


def identity_from_markdown(markdown: str) -> str | None:
    """The normalized identity a page's text holds, or None when it has none or a conflict."""
    fm, _, _ = vault_module.parse_frontmatter(markdown)
    return read_identity(fm).id


def ref_from_markdown(markdown: str) -> str | None:
    normalized = identity_from_markdown(markdown)
    return memory_ref(normalized) if normalized else None


def sidecar_path(vault_root: Path) -> Path:
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / ".refs.sqlite"


def _pending_reference_projection(vault_root: Path):
    """Pending ref/path state to consult before the persistent sidecar.

    None when no committed mutation is still awaiting derived convergence, so
    the settled path stays exactly as it was.
    """
    from . import pending_recall

    return pending_recall.reference_projection(Path(vault_root))


def _note_pending_reference_publication(vault_root: Path, rel_paths: list[str]) -> None:
    """Report an exact identity publication to the pending-recall overlay."""
    try:
        from . import pending_recall

        pending_recall.note_persistent_publication(
            Path(vault_root), "memory_refs", rel_paths
        )
    except Exception as exc:  # noqa: BLE001 - custody bookkeeping is best-effort
        del exc


def _vault_rel_paths(vault_root: Path, paths: Iterable[Path]) -> list[str]:
    """Normalize through the one shared helper every pending consumer uses."""
    from . import pending_recall

    rels: list[str] = []
    for path in paths:
        rel = pending_recall.vault_rel_path(vault_root, path)
        if rel is not None:
            rels.append(rel)
    return rels


def holds_content_identities(
    vault_root: Path, expected: dict[str, str | None]
) -> dict[str, bool]:
    """Whether the active identity index holds each path at exactly that identity.

    ``expected`` maps a vault-relative Markdown identity to the sha256 of the
    canonical bytes it must be indexed at, or ``None`` for proven absence.
    Both the store and the file-mode sidecar keep that digest in `source_hash`.
    """
    if not expected:
        return {}

    def compare(conn: sqlite3.Connection) -> dict[str, bool]:
        answers = {rel: digest is None for rel, digest in expected.items()}
        identities = _identities(conn)
        paths = list(expected)
        for start in range(0, len(paths), REFS_QUERY_CHUNK):
            batch = paths[start : start + REFS_QUERY_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT path, source_hash FROM {identities} WHERE path IN ({placeholders})",  # noqa: S608
                batch,
            )
            for rel, digest in rows:
                answers[rel] = expected[rel] == str(digest)
        return answers

    try:
        held = _from_store_identities(vault_root, compare)
        if held is not None:
            return held
        conn = ReferenceIndex(Path(vault_root))._current_readonly_connection()
        if conn is None:
            return dict.fromkeys(expected, False)
        with contextlib.closing(conn):
            return compare(conn)
    except sqlite3.Error:
        return dict.fromkeys(expected, False)


#: How many paths one identity lookup binds at a time. SQLite's compiled-in
#: `SQLITE_MAX_VARIABLE_NUMBER` is the hard ceiling — measured on this build at
#: 32,766 fine and 32,767 raising `OperationalError: too many SQL variables` —
#: and a caller that derives its path list from the vault can cross it. 500 is
#: far below the ceiling and far above any realistic single batch, so the loop
#: costs one extra query only on inputs that would otherwise have failed.
REFS_QUERY_CHUNK = 500

_CUSTODY_SEAM = "reference_sidecar"
#: Vaults whose single background sidecar rebuild is already in flight.
_REBUILDS_IN_FLIGHT: set[str] = set()
_REBUILDS_LOCK = threading.Lock()


def request_rebuild(vault_root: Path) -> bool:
    """Start at most one background sidecar rebuild per vault.

    The non-walking retry seam for a managed reader that declined. Exactly the
    shape the lexical repair worker already has: the reader gets a retryable
    answer now, one thread pays the scan once, and every later reader is served
    from the sidecar.
    """
    key = str(Path(vault_root).resolve())
    with _REBUILDS_LOCK:
        if key in _REBUILDS_IN_FLIGHT:
            return False
        _REBUILDS_IN_FLIGHT.add(key)

    def _run() -> None:
        try:
            ReferenceIndex(Path(vault_root))._rebuild_scheduled()
        except Exception:  # noqa: BLE001 - best effort; the next reader retries
            log.warning("background reference sidecar rebuild failed", exc_info=True)
        finally:
            with _REBUILDS_LOCK:
                _REBUILDS_IN_FLIGHT.discard(key)

    threading.Thread(
        target=_run, name="exomem-refs-rebuild", daemon=True
    ).start()
    return True


def rebuild_in_flight(vault_root: Path) -> bool:
    """Whether a background sidecar rebuild is running for this vault."""
    with _REBUILDS_LOCK:
        return str(Path(vault_root).resolve()) in _REBUILDS_IN_FLIGHT


#: Set by the recall serializer for the duration of its own ref lookup.
#: The keyword below is the explicit API; this is how the recall path supplies
#: it WITHOUT the call site having to pass a keyword through a method other
#: code doubles. `tests/test_memory_refs.py` replaces `refs_for_paths` with a
#: two-positional-argument stub to count calls, and a keyword at the call site
#: would break that double rather than the code under test -- an intercepted
#: method cannot be relied on to forward an argument it does not know about.
_RECALL_READER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "exomem_refs_recall_reader", default=False
)


@contextlib.contextmanager
def recall_serializer() -> Iterator[None]:
    """Mark this scope as the recall serializer's own ref resolution."""
    token = _RECALL_READER.set(True)
    try:
        yield
    finally:
        _RECALL_READER.reset(token)


def _managed_runtime() -> bool:
    from . import readiness

    return bool(readiness.runtime_managed())


def _sidecar_prefix() -> str:
    """The one prefix `rebuild_all` can reach, resolved at call time.

    The managed root's name is configurable per vault, so this cannot be a module
    constant without freezing the first vault a process sees.
    """
    return managed_join("")


def _decline_if_managed(vault_root: Path) -> None:
    """A managed RECALL reader never rebuilds this sidecar on the request thread.

    The reference sidecar is a maintained index like the lexical catalogue, and
    the read-path contract is about the reader thread rather than about one
    stage: a managed recall that needs an index no generation has built owes
    the typed warming outcome and one background repair, not a corpus scan
    charged to whoever asked first.

    Reached only from a `recall_reader=True` call. The contract governs the
    recall serializer, not this module: review, attention and due-state callers
    have no warming outcome to hand back and no latency budget waiting on them,
    so they keep the inline build. An offline/CLI caller keeps it too -- it has
    no background worker to wait for.
    """
    if not _managed_runtime():
        return
    from . import find as find_module

    request_rebuild(vault_root)
    raise find_module.RetrievalIndexWarming(site="reference_sidecar")


def register_path_custody() -> None:
    """Register the reference sidecar's per-path invalidation seam."""
    from . import freshness

    freshness.register_custody_seam(
        freshness.CustodySeam(
            name=_CUSTODY_SEAM,
            apply=_custody_apply,
            verify=_custody_verify,
        )
    )


def _custody_expected(vault_root: Path, rel: str) -> tuple[str | None, bool]:
    """`(expected source hash, whether a row is owed)` for one path."""
    row = _read_identity(Path(vault_root), Path(vault_root).joinpath(*rel.split("/")))
    if row is None:
        return None, False
    return row[3], True


def owes_custody_row(vault_root: Path, rel: str) -> bool:
    """Whether the sidecar is supposed to hold an identity row for this path (see
    `_custody_expected`); the pending-recall overlay asks it before proving a lane."""
    return _custody_expected(Path(vault_root), rel)[1]


def _custody_verify(
    vault_root: Path,
    rel_paths: tuple[str, ...],
    _digests: Mapping[str, str | None] | None = None,
) -> tuple[str, ...]:
    index = ReferenceIndex(Path(vault_root))
    conn = index._current_readonly_connection()
    if conn is None:
        # No current sidecar is not drift in these paths: it is the cold case,
        # which the decline above already answers. Reporting every path as a
        # mismatch here would fail the scope closed on a warming cell.
        return ()
    try:
        stale: list[str] = []
        for rel in rel_paths:
            expected, owed = _custody_expected(vault_root, rel)
            row = conn.execute(
                "SELECT source_hash FROM identities WHERE path = ?", (rel,)
            ).fetchone()
            held = None if row is None else str(row[0])
            if owed and held != expected:
                stale.append(rel)
            elif not owed and held is not None:
                stale.append(rel)
        return tuple(stale)
    except sqlite3.Error:
        return tuple(rel_paths)
    finally:
        conn.close()


def _custody_apply(
    vault_root: Path,
    changed: tuple[str, ...],
    deleted: tuple[str, ...],
    _digests: Mapping[str, str | None] | None = None,
) -> None:
    """Bring exactly these paths' identity rows current; touch nothing else."""
    root = Path(vault_root)
    index = ReferenceIndex(root)
    if not index.available():
        # Cold sidecar: the decline seam owns this case. Rebuilding here would
        # put the corpus scan back on whichever thread committed the write.
        return
    stale = _custody_verify(root, (*changed, *deleted))
    if not stale:
        return
    refresh = [root.joinpath(*rel.split("/")) for rel in stale if _custody_expected(root, rel)[1]]
    retire = [rel for rel in stale if not _custody_expected(root, rel)[1]]
    if refresh:
        index.refresh_paths(refresh)
    if retire:
        index.delete_paths(retire)


class ReferenceIndex:
    """Rebuildable path/identity index.

    Every page identity is stored, including duplicate and malformed values.
    Uniqueness is checked when resolving, so incremental edits and deletes heal
    ambiguity without requiring a corpus rebuild. A caller-facing index can
    admit settled duplicate owners before it attaches a reference to a reply.
    """

    def __init__(
        self,
        vault_root: Path,
        *,
        admit_settled_owners: Callable[[Iterable[str]], Iterable[str]] | None = None,
    ):
        self.vault_root = Path(vault_root)
        self.path = sidecar_path(self.vault_root)
        self._admit_settled_owners = admit_settled_owners

    def _connect(self) -> sqlite3.Connection:
        with reserved_paths._subsystem_authority_scope("memory_refs"):
            with reserved_paths._identity_coordination_scope(
                self.vault_root,
                descriptor_ids=("refs-store",),
            ):
                return self._connect_owned()

    def _connect_owned(self) -> sqlite3.Connection:
        with reserved_paths._sqlite_owner_target_scope(
            self.vault_root,
            self.path,
            "refs-store",
            create=True,
        ) as retained_path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = _sqlite_connect_owned(retained_path)
            try:
                create_identity_schema(conn)
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS ref_meta "
                    "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                try:
                    with conn:
                        fill_path_heads(conn)
                except sqlite3.OperationalError:
                    # Another writer holds the sidecar. A reader hashes the rows without a head itself.
                    log.debug("the reference sidecar's path heads wait for the next writer", exc_info=True)
                reserved_paths._publish_sqlite_owner_family(
                    self.vault_root,
                    self.path,
                    "refs-store",
                    conn,
                )
                return conn
            except BaseException:
                conn.close()
                raise

    def available(self) -> bool:
        conn = self._current_readonly_connection()
        if conn is None:
            return False
        conn.close()
        return True

    def _current_readonly_connection(self) -> sqlite3.Connection | None:
        """Open one verified current sidecar snapshot, or report it unavailable."""

        if not self.path.exists():
            return None
        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect_readonly()
            row = conn.execute(
                "SELECT value FROM ref_meta WHERE key = 'schema_version'"
            ).fetchone()
            if not row or row[0] != str(SCHEMA_VERSION):
                conn.close()
                return None
            return conn
        except (OSError, RuntimeError, sqlite3.Error):
            if conn is not None:
                conn.close()
            return None

    def _connect_readonly(self) -> sqlite3.Connection:
        with reserved_paths._subsystem_authority_scope("memory_refs"):
            with reserved_paths._identity_coordination_scope(
                self.vault_root,
                descriptor_ids=("refs-store",),
            ):
                with reserved_paths._sqlite_owner_target_scope(
                    self.vault_root,
                    self.path,
                    "refs-store",
                    create=False,
                ) as retained_path:
                    conn = _sqlite_connect_owned(
                        f"{retained_path.as_uri()}?mode=ro",
                        uri=True,
                    )
                    try:
                        reserved_paths._publish_sqlite_owner_family(
                            self.vault_root,
                            self.path,
                            "refs-store",
                            conn,
                        )
                        return conn
                    except BaseException:
                        conn.close()
                        raise

    def rebuild_all(self) -> dict[str, int]:
        from . import freshness

        # A full corpus scan. Exact receipts exist so an ordinary governed
        # write never moves this counter.
        freshness.note_custody_rebuild(_CUSTODY_SEAM)
        return self._replace_rows(*_scan_rows(self.vault_root))

    def _rebuild_scheduled(self) -> None:
        from . import freshness

        with contextlib.closing(self._connect()) as conn:
            version = conn.execute("PRAGMA data_version").fetchone()
            freshness.note_custody_rebuild(_CUSTODY_SEAM)
            # The scan shares CPU with requests and holds no database transaction while it yields.
            with foreground_priority.bulk():
                rows = _scan_rows(self.vault_root, between=foreground_priority.yield_in_bulk)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                # A receipt may change owners during the scan. Keep its rows and retry on a miss.
                if conn.execute("PRAGMA data_version").fetchone() == version:
                    self._write_rows(conn, *rows)

    def _replace_rows(
        self,
        entries: list[tuple[str, str | None, str, str, str]],
        priors: list[PriorRow],
    ) -> dict[str, int]:
        with contextlib.closing(self._connect()) as conn, conn:
            return self._write_rows(conn, entries, priors)

    @staticmethod
    def _write_rows(
        conn: sqlite3.Connection,
        entries: list[tuple[str, str | None, str, str, str]],
        priors: list[PriorRow],
    ) -> dict[str, int]:
        conn.execute("DELETE FROM identities")
        conn.execute("DELETE FROM prior_paths")
        conn.executemany(
            "INSERT INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
            priors,
        )
        conn.execute(
            "INSERT OR REPLACE INTO ref_meta(key, value) VALUES (?, ?)",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        _insert_identities(conn, entries)
        duplicate_ids = _duplicate_ids(conn)
        indexed = conn.execute(
            "SELECT COUNT(*) FROM identities WHERE status = 'valid'"
        ).fetchone()[0]
        malformed = conn.execute(
            "SELECT COUNT(*) FROM identities WHERE status = 'malformed'"
        ).fetchone()[0]
        return {
            "indexed": int(indexed),
            "duplicates": len(duplicate_ids),
            "malformed": int(malformed),
        }

    def scan_if_unavailable(
        self, *, between: Callable[[], None] | None = None
    ) -> ReferenceRows | None:
        """Every page's identity and prior-path rows when the sidecar is unavailable, else None.

        The whole-corpus read of `rebuild_all`, for a caller that must not hold the vault boundary
        while it runs: it takes no boundary, and `publish_if_unavailable` writes its rows in a hold.
        `between` runs before each read of a page, in both passes.
        """
        if self.available():
            return None
        return _scan_rows(self.vault_root, between=between)

    def publish_if_unavailable(self, rows: ReferenceRows) -> bool:
        """Write the rows of `scan_if_unavailable` unless the sidecar became available since.

        Returns whether it wrote. A writer whose `refresh_paths` finds the sidecar unavailable
        rebuilds it, so an available sidecar may hold a rebuild newer than the scan, which must
        not replace it. A delete (`delete_paths`) rebuilds nothing, so a page deleted during the
        scan can leave its row here; the reconcile's reference drift check repairs that row in
        the same run.
        """
        if self.available():
            return False
        from . import freshness

        freshness.note_custody_rebuild(_CUSTODY_SEAM)
        self._replace_rows(*rows)
        return True

    def refresh_paths(self, paths: list[Path]) -> None:
        if not self.available():
            self.rebuild_all()
            return
        from . import relayout_record

        relayout = relayout_record.load(self.vault_root)
        conn = self._connect()
        try:
            with conn:
                for path in paths:
                    rel = _relative_markdown(self.vault_root, path)
                    if rel is None:
                        continue
                    conn.execute("DELETE FROM identities WHERE path = ?", (rel,))
                    # An unreadable or missing page keeps no row, as `_read_identity` decides.
                    row, raw = _identity_and_bytes(self.vault_root, path)
                    if row is not None:
                        _insert_identities(conn, [row])
                    replace_prior_rows(
                        conn,
                        rel,
                        prior_path_rows(rel, raw, relayout) if raw is not None else (),
                    )
        finally:
            conn.close()

    def delete_paths(self, paths: list[str]) -> None:
        if not self.available():
            return
        clean = [str(path).replace("\\", "/").lstrip("/") for path in paths]
        # Rows are keyed by the on-disk spelling (`refresh_paths` resolves), but
        # on a case-insensitive filesystem the caller may address the page with
        # different casing. Delete both spellings, or the real row survives the
        # delete and reads back as a second owner of the identity. On a
        # case-sensitive filesystem the two spellings are the same string.
        targets = list(
            dict.fromkeys(
                spelling
                for path in clean
                for spelling in (
                    path,
                    vault_module.canonical_vault_rel(self.vault_root, path),
                )
            )
        )
        conn = self._connect()
        try:
            with conn:
                conn.executemany(
                    "DELETE FROM identities WHERE path = ?", [(p,) for p in targets]
                )
                conn.executemany(
                    "DELETE FROM prior_paths WHERE path = ?", [(p,) for p in targets]
                )
        finally:
            conn.close()

    def resolve(self, exomem_id: str) -> str:
        normalized = normalize_id(exomem_id)
        if normalized is None:
            raise ReferenceError("INVALID_REFERENCE", f"invalid memory id: {exomem_id!r}")
        stored = _store_identity_owners(self.vault_root, [normalized])
        if stored is not None:
            # A store commit is visible at its acknowledgement: no pending custody, no scan.
            return _one_owner(self.vault_root, normalized, list(stored[normalized]))
        if not self.available():
            try:
                self.rebuild_all()
            except (OSError, sqlite3.Error):
                # Read-only vaults can still resolve from canonical Markdown.
                rows = self._scan_paths_for_id(normalized)
            else:
                rows = self._paths_for_id(normalized)
        else:
            rows = self._paths_for_id(normalized)
        if not rows:
            rows = self._scan_paths_for_id(normalized)
        rows = _apply_pending_identity(self.vault_root, normalized, rows)
        return _one_owner(self.vault_root, normalized, rows)

    def _paths_for_id(self, exomem_id: str) -> list[str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT path FROM identities "
                "WHERE exomem_id = ? AND status = 'valid' ORDER BY path",
                (exomem_id,),
            ).fetchall()
        finally:
            conn.close()
        return [str(row[0]) for row in rows]

    def _scan_paths_for_id(self, exomem_id: str) -> list[str]:
        return sorted(
            row[0]
            for row in _scan_pages(self.vault_root)
            if row[1] == exomem_id and row[4] == "valid"
        )

    def ref_for_path(self, path: str, *, recall_reader: bool = False) -> str | None:
        clean = str(path or "").replace("\\", "/").lstrip("/")
        return self.refs_for_paths([clean], recall_reader=recall_reader).get(clean)

    def refs_for_paths(
        self, paths: list[str], *, recall_reader: bool = False
    ) -> dict[str, str | None]:
        """Resolve many paths with one sidecar query per chunk, or one scan.

        The returned dict is keyed by the caller's own cleaned spelling; callers
        index it by the string they passed in.

        `recall_reader` says this call is the recall serializer, which is the
        ONLY caller the no-walk contract governs. It is opt-in because the
        contract is not "nobody may ever build this sidecar": a review, an
        attention pass or a due-state recompute has no retryable warming
        outcome to offer a caller and no reader waiting on a latency budget, so
        those keep today's behaviour — build once, answer. Declining for all of
        them made the first `review_memory` after a restart an error, which is
        a worse answer than a slow one.

        Chunked because the lookup below binds one SQL variable per path, and
        SQLite refuses past `SQLITE_MAX_VARIABLE_NUMBER` — measured on this
        build as fine at 32,766 paths and `OperationalError: too many SQL
        variables` at 32,767. Chunking HERE rather than at a caller is the
        point: every caller of this method inherits the bound, including the
        ones that hand it a list whose length is a function of the vault.
        """
        recall_reader = recall_reader or _RECALL_READER.get()
        clean = [str(path or "").replace("\\", "/").lstrip("/") for path in paths]
        wanted = list(dict.fromkeys(path for path in clean if path))
        if not wanted:
            return {}
        if len(wanted) > REFS_QUERY_CHUNK:
            out: dict[str, str | None] = {}
            for start in range(0, len(wanted), REFS_QUERY_CHUNK):
                out.update(
                    self._refs_for_paths_batch(
                        wanted[start : start + REFS_QUERY_CHUNK],
                        recall_reader=recall_reader,
                    )
                )
        else:
            out = self._refs_for_paths_batch(wanted, recall_reader=recall_reader)
        # Pending custody owns the current mapping for the identities it covers,
        # so it answers ahead of the sidecar's previous generation.
        projection = _pending_reference_projection(self.vault_root)
        if projection is not None and not projection.empty:
            for path in wanted:
                if path in projection.refs_by_path:
                    out[path] = projection.refs_by_path[path]
        return out

    def _refs_for_paths_batch(
        self, wanted: list[str], *, recall_reader: bool = False
    ) -> dict[str, str | None]:
        """One bounded batch: at most `REFS_QUERY_CHUNK` paths, already cleaned.

        In store mode the store's identity rows answer for every path: a commit writes an owned
        page's row with the page, and the importer writes the row of a file that the store does not
        own. No sidecar is read or rebuilt and no file is read to fill a miss.
        """
        found = _from_store_identities(self.vault_root, lambda conn: self._store_refs(conn, wanted))
        if found is not None:
            return found
        return self._refs_for_paths_from_sidecar(wanted, recall_reader=recall_reader)

    def _store_refs(self, conn: sqlite3.Connection, wanted: list[str]) -> dict[str, str | None]:
        """The refs of ``wanted`` from the store's identity rows at ``conn``'s snapshot.

        A page whose derivation trails its stored bytes takes its ref from those bytes, by the rule
        of ``_store_identity_owners``, so a read of a page saved a moment ago carries the page's own
        ref and id, not one that names nothing once its rows arrive.

        The check reads the pending state of ``wanted`` alone (``derivation.underived_parsed`` with
        its paths), whatever the backlog, and a write that asks for the ref of its own page after
        it commits is never refused for it: a refusal there would answer an error for a write that
        stands. A batch of more than ``derivation.UNDERIVED_CAP`` paths takes the capped form
        instead (``derivation.underived_parsed`` says why), so beside a backlog past the cap it
        refuses with ``VAULT_STORE_DERIVED_BEHIND``, and so does the read of the owners of its ids
        when more than that many pages hold them.

        The ref of a derived page already comes from the rows as they stand, and a lagging page's
        ref differs only in taking the bytes of ``wanted`` (a pending page outside ``wanted`` that
        claims the same id shows once its rows arrive, as for a derived page).
        """
        underived = _underived_identities(conn, self.vault_root, wanted)
        lagging = [path for path in wanted if path in underived]
        derived = [path for path in wanted if path not in underived]
        refs = (
            self._refs_from_connection(conn, derived, admit_owners=self._admit_settled_owners)[0]
            if derived else {}
        )
        if not lagging:
            return refs
        ids: dict[str, str] = {}
        for path in lagging:
            row = underived[path]
            identifier = None if row is None or row[4] != "valid" else row[1]
            if identifier is not None:
                ids[path] = identifier
        owners = (
            _owners_at(conn, self.vault_root, sorted(set(ids.values())), underived) if ids else {}
        )
        admit_owners = self._admit_open_owners() or list
        for path in lagging:
            held = ids.get(path)
            refs[path] = memory_ref(held) if held is not None and len(list(admit_owners(owners[held]))) == 1 else None
        return refs

    def _admit_open_owners(self) -> Callable[[Iterable[str]], Iterable[str]] | None:
        """What leaves the pages in `excluded` folders out of the owners of an id. None when no folder is excluded."""
        indexable = access.indexable_filter(self.vault_root)[1]
        return None if indexable is None else lambda paths: filter(indexable, paths)

    def _refs_for_paths_from_sidecar(
        self, wanted: list[str], *, recall_reader: bool = False
    ) -> dict[str, str | None]:
        conn = self._current_readonly_connection()
        if conn is None:
            if recall_reader:
                _decline_if_managed(self.vault_root)
            # Schema upgrades and first use rebuild once. The lock prevents a
            # burst of concurrent reads from all scanning the corpus together.
            with _REFERENCE_REBUILD_LOCK:
                conn = self._current_readonly_connection()
                if conn is None:
                    if recall_reader:
                        _decline_if_managed(self.vault_root)
                    try:
                        self.rebuild_all()
                    except (OSError, sqlite3.Error):
                        # A read-only vault still works, with one scan per batch.
                        return _refs_for_paths_from_scan(self.vault_root, wanted)
                    resolved, indexed_paths = self._refs_from_index(wanted)
                else:
                    try:
                        resolved, indexed_paths = self._refs_from_connection(conn, wanted)
                    finally:
                        conn.close()
        else:
            try:
                resolved, indexed_paths = self._refs_from_connection(conn, wanted)
            finally:
                conn.close()
        # Try the caller's own spelling first and canonicalize only on a miss:
        # `canonical_vault_rel` costs a `resolve()` syscall per path, and the
        # hit path is the common one. A miss may be a new external file whose
        # watcher event has not landed, or a caller whose casing differs from
        # the row's. The invariant is only that a row is keyed by the spelling
        # `_relative_markdown` resolved to *when the row was written* — not
        # that every live row is canonical now. Renaming a directory's casing
        # leaves the old-cased row behind (`refresh_paths` deletes just the
        # newly-resolved key), and `reconcile` / `rebuild_all` is what heals
        # that. Retry those exact paths only; never turn a negative lookup
        # into a corpus scan.
        missing = [path for path in wanted if path not in indexed_paths]
        if missing and recall_reader and _managed_runtime():
            # The sidecar indexes the knowledge base only, so an out-of-KB hit
            # from a widened recall is ALWAYS missing here — and the retry
            # below costs `canonical_vault_rel`, whose casefold probe
            # enumerates the containing directory. One walk per widened
            # request, on a warm cell, for a page the sidecar is never going to
            # hold. A recall hit does not need a stable ref to be a correct
            # hit, so the managed serializer takes the sidecar's answer as
            # final and leaves the ref absent.
            #
            # The repair is scheduled only for a path the sidecar is SUPPOSED
            # to hold. `rebuild_all` scans the knowledge base, so scheduling it
            # for an out-of-KB path asks a worker to fix something it cannot
            # reach: the path is still missing when the rebuild lands, the next
            # widened request schedules another, and a warm cell walks its
            # whole knowledge base once per recall for ever.
            if any(path.startswith(_sidecar_prefix()) for path in missing):
                request_rebuild(self.vault_root)
            return resolved
        if missing:
            canonical = {
                path: vault_module.canonical_vault_rel(self.vault_root, path)
                for path in missing
            }
            retry = list(dict.fromkeys(canonical.values()))
            self.refresh_paths([self.vault_root / path for path in retry])
            refreshed, _ = self._refs_from_index(retry)
            resolved.update({path: refreshed.get(canonical[path]) for path in missing})
        return resolved

    def _refs_from_index(
        self, wanted: list[str]
    ) -> tuple[dict[str, str | None], set[str]]:
        conn = self._connect()
        try:
            return self._refs_from_connection(conn, wanted)
        finally:
            conn.close()

    def _refs_from_connection(
        self,
        conn: sqlite3.Connection,
        wanted: list[str],
        *,
        admit_owners: Callable[[Iterable[str]], Iterable[str]] | None = None,
    ) -> tuple[dict[str, str | None], set[str]]:
        placeholders = ",".join("?" for _ in wanted)
        db_rows = conn.execute(
            f"SELECT path, exomem_id, status FROM {_identities(conn)} "  # noqa: S608
            f"WHERE path IN ({placeholders})",
            wanted,
        ).fetchall()
        ids = {
            str(row[1])
            for row in db_rows
            if str(row[2]) == "valid" and row[1] is not None
        }
        duplicate_ids: set[str] = set()
        if ids:
            id_values = ",".join("(?)" for _ in ids)
            source = _identities(conn)
            duplicate_ids = {
                str(row[0])
                for row in conn.execute(
                    f"WITH wanted(id) AS (VALUES {id_values}) "  # noqa: S608 - placeholders only
                    "SELECT id FROM wanted WHERE EXISTS ("
                    f"SELECT 1 FROM {source} WHERE status = 'valid' AND exomem_id = wanted.id "
                    "LIMIT 1 OFFSET 1)",
                    sorted(ids),
                ).fetchall()
            }
        if duplicate_ids and admit_owners is None:
            admit_owners = self._admit_open_owners()
        admitted_owners = (
            _unique_admitted_owners(conn, sorted(duplicate_ids), admit_owners)
            if duplicate_ids and admit_owners is not None else {}
        )
        indexed_paths = {str(row[0]) for row in db_rows}
        unique_ids = {
            str(path): str(identifier)
            for path, identifier, status in db_rows
            if status == "valid" and identifier is not None
            and (identifier not in duplicate_ids or admitted_owners.get(identifier) == path)
        }
        return (
            {path: memory_ref(unique_ids[path]) if path in unique_ids else None for path in wanted},
            indexed_paths,
        )

    def issues(self) -> list[dict[str, str]]:
        stored = _from_store_identities(self.vault_root, _identity_issues)
        if stored is not None:
            return stored
        if not self.available():
            return scan_issues(self.vault_root)
        conn = self._connect()
        try:
            return _identity_issues(conn)
        finally:
            conn.close()


def _apply_pending_identity(
    vault_root: Path, exomem_id: str, rows: list[str], *, projection=None,
) -> list[str]:
    """Resolve one identity against pending custody before the persistent rows.

    A committed page that has not reached the sidecar yet resolves here, and a
    committed tombstone withdraws the sidecar's now-dead row rather than handing
    back a path the canonical tree no longer has. Both are exact: the projection
    only holds generations whose after state was proven.
    """
    if projection is None:
        projection = _settled_projection(
            Path(vault_root), _pending_reference_projection(vault_root)
        )
    if projection is None or projection.empty:
        return rows
    if projection.blocked_paths:
        # A pending path whose bytes cannot be read stays unknown, and it can
        # conceal a duplicate of any identifier. Refusing exact resolution costs
        # a retry; claiming uniqueness can send a governed mutation to the wrong
        # page. Path-based recall stays usable.
        from .find import RetrievalIndexWarming

        call_spans.measure("pending_identity_unknown")
        raise RetrievalIndexWarming(
            site="pending_visibility_incomplete", status="temporarily_unavailable"
        )
    surviving = [path for path in rows if path not in projection.refs_by_path]
    pending_paths = projection.paths_by_id.get(context_refs.stored(memory_ref(exomem_id)), ())
    for path in pending_paths:
        if path not in surviving:
            surviving.append(path)
    return sorted(surviving)


@overload
def paths_for_ids_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]] | None = None,
    _optional: Literal[False] = False,
    serve_stale: bool = False,
) -> dict[str, tuple[str, ...]]: ...


@overload
def paths_for_ids_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]] | None = None,
    _optional: bool,
    serve_stale: bool = False,
) -> dict[str, tuple[str, ...]] | None: ...


def paths_for_ids_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]] | None = None,
    _optional: bool = False,
    serve_stale: bool = False,
) -> dict[str, tuple[str, ...]] | None:
    """Resolve many memory ids to every page holding each, writing nothing.

    The reverse direction of `refs_for_paths`, and read-only in the strict
    sense that separates it from every other resolver here: it never creates,
    fills, rebuilds, or refreshes the sidecar or any cache, so a caller that
    must leave the vault byte-identical can use it. `.refs.sqlite` is
    registered internal state and a canonical byte census skips it, which is
    exactly why an accidental rebuild inside a read has to be impossible
    rather than merely unlikely.

    Every path holding an id is returned, so a duplicated identity reads as a
    tuple of length two. This function never raises `AMBIGUOUS_REFERENCE`: that
    message states in how many pages the id appears, and a caller may hold no
    release decision over those pages, so a caller forbidden to disclose the
    count cannot afford to catch the exception and must see the shape instead.

    Governed callers may exclude pending paths their release policy proves
    hidden through `admit_pending_paths`. They must retain unresolved pages;
    those pages can still hold an unknown visible duplicate.

    The internal optional mode reports incomplete current coverage as None,
    including empty batches, so optional origins cannot cancel admitted material.
    Exact callers retain the strict default and its empty-batch fast path.

    The answer comes from one of two sources, and the choice is made from
    vault-wide state alone, before any id is looked up: the server's current
    in-process identity projection when one exists and is still current
    afterwards, otherwise one whole-corpus scan for the entire batch. Which
    ids were asked for, which of them exist, and who may see the pages holding
    them never choose the source, because work that varies with those lets a
    caller infer, from the work performed, that some page carries an id it is
    not allowed to see. Both sources apply one membership rule, so the answer
    does not depend on which of them ran: the projection keeps the owners under
    a directory that its identity census prunes but the scan reads (`trash/`)
    in a table that only reference resolution reads.

    A read request passes `serve_stale` to answer from the projection while the
    watcher publishes an edit made outside the server. A caller that writes
    from the answer keeps the default, which scans until the projection is
    current.
    """
    view = _reference_owner_view_read_only(
        vault_root,
        ids,
        admit_pending_paths=admit_pending_paths,
        _optional=_optional,
        serve_stale=serve_stale,
    )
    return (
        view.optional_current_paths(Path(vault_root)) if _optional
        else view.current_paths(Path(vault_root))
    )


def paths_for_optional_references_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]],
    serve_stale: bool = False,
) -> dict[str, tuple[str, ...] | None]:
    """Return redaction evidence, never current identifier resolution.

    None requires uniform omission when servable custody leaves potentially
    visible identity unknown. Raw owners on unprovable paths preserve existing
    redaction only; they cannot restore a current mapping or prove uniqueness.
    Unknown authoritative custody still raises from the maintained projection.
    """
    view = _reference_owner_view_read_only(
        vault_root, ids, admit_pending_paths=admit_pending_paths, serve_stale=serve_stale,
    )
    current = view.optional_current_paths(Path(vault_root))
    if current is None:
        # Optional citation loss costs less than cancelling admitted material.
        # Apply the same omission to every id, independent of membership.
        return dict.fromkeys(view.owners)
    return {
        identifier: tuple(sorted({
            *paths,
            *(path for path in view.owners[identifier] if path in view.unprovable_paths),
        }))
        for identifier, paths in current.items()
    }


def reference_owner_lookup(
    vault_root: Path,
    owners: Mapping[str, tuple[str, ...]],
    *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]],
) -> Callable[[str], tuple[str, ...] | None]:
    """Resolve identities against `owners` with pending custody applied, writing nothing.

    `owners` is identity -> every page holding it, from an identity projection the
    caller borrowed. The returned function answers one identity: every page holding
    it once committed-but-unpublished custody is applied, or None when pending
    identity is unknown and the answer cannot be trusted. It never raises
    `RetrievalIndexWarming`, and it never looks at the sidecar or scans the vault;
    it reads only the pending pages whose bodies custody could not prove.

    The pending projection is read once, on the first identity asked, so a caller
    that asks none never opens the deferred store. When that projection is not
    servable, every identity answers None: an optional reference is withheld, never
    turned into a warming error. `admit_pending_paths` keeps the pending paths the
    caller cannot prove hidden, as in `paths_for_ids_read_only`; an unreadable
    pending page the caller may see leaves every identity unanswered.
    """
    from .find import RetrievalIndexWarming

    root = Path(vault_root)
    # Read once: (servable, projection), where projection None means nothing pending.
    read: list[tuple[bool, ReferenceProjection | None]] = []

    def owners_of(identity: str) -> tuple[str, ...] | None:
        if not read:
            try:
                read.append((True, _settled_projection(root, _admitted_projection(
                    _pending_reference_projection(root), admit_pending_paths
                ))))
            except RetrievalIndexWarming:
                read.append((False, None))
        servable, projection = read[0]
        if not servable:
            return None
        held = owners.get(identity, ())
        if projection is None:
            return held
        try:
            return tuple(_apply_pending_identity(root, identity, list(held), projection=projection))
        except RetrievalIndexWarming:
            return None

    return owners_of


def _admitted_projection(
    projection: ReferenceProjection | None,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]] | None,
) -> ReferenceProjection | None:
    """Narrow `projection`'s blocked paths to those the caller cannot prove hidden.

    Hidden pages cannot affect governed uniqueness. Every footprint withdrawal is
    kept; only proven hidden uncertainty is excluded.
    """
    if projection is None or admit_pending_paths is None or not projection.blocked_paths:
        return projection
    return replace(
        projection,
        blocked_paths=frozenset(admit_pending_paths(projection.blocked_paths)),
    )


def _settled_projection(
    root: Path, projection: ReferenceProjection | None
) -> ReferenceProjection | None:
    """Resolve the blocked paths from their canonical bytes, once per projection.

    Pending custody could not prove these pages' bodies, but a page's identity
    is whatever its bytes hold now, read with the scan's own rule. A page with no
    well-formed id owns none. A page whose bytes cannot be read stays blocked, as
    does everything when more are blocked than one hydration holds. Every blocked
    page is read whichever ids were asked, so the work depends on vault state only.
    """
    from .pending_recall import PENDING_HYDRATION_LIMIT

    if projection is None or not projection.blocked_paths:
        return projection
    if len(projection.blocked_paths) > PENDING_HYDRATION_LIMIT:
        return projection
    paths_by_id = {ref: list(paths) for ref, paths in projection.paths_by_id.items()}
    refs_by_path = dict(projection.refs_by_path)
    unreadable: set[str] = set()
    for rel in sorted(projection.blocked_paths):
        row = _identity_or_unreadable(root, root.joinpath(*rel.split("/")))
        if row is not None and row[4] == _UNREADABLE:
            unreadable.add(rel)
            continue
        ref = memory_ref(row[1]) if row is not None and row[4] == "valid" and row[1] else None
        refs_by_path[rel] = ref
        if ref is not None:
            paths_by_id.setdefault(context_refs.stored(ref), []).append(rel)
    return replace(
        projection,
        paths_by_id={ref: tuple(sorted(paths)) for ref, paths in paths_by_id.items()},
        refs_by_path=refs_by_path,
        blocked_paths=frozenset(unreadable),
    )


@dataclass(frozen=True)
class _ReferenceOwnerView:
    owners: Mapping[str, tuple[str, ...]]
    projection: ReferenceProjection | None
    unprovable_paths: frozenset[str]

    def optional_current_paths(self, root: Path) -> dict[str, tuple[str, ...]] | None:
        if self.projection is not None and self.projection.blocked_paths:
            return None
        return self.current_paths(root)

    def current_paths(self, root: Path) -> dict[str, tuple[str, ...]]:
        if self.projection is None:
            return dict(self.owners)
        return {
            identifier: tuple(
                _apply_pending_identity(root, identifier, list(paths), projection=self.projection)
            )
            for identifier, paths in self.owners.items()
        }


@dataclass(frozen=True)
class _ReferenceOwners:
    root: Path
    owners: Mapping[str, tuple[str, ...]]
    snapshot: ReferenceIdentitySnapshot | None

    def snapshot_is_current(self) -> bool:
        from . import semantic_contract

        return self.snapshot is None or semantic_contract.reference_identity_snapshot_is_current(
            self.root, self.snapshot
        )


def _normalized_reference_ids(ids: Iterable[Any]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        identifier for value in ids if (identifier := normalize_id(value)) is not None
    ))


def _reference_owners_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    _optional: bool = False,
    serve_stale: bool = False,
) -> _ReferenceOwners:
    """Acquire raw owners for the entire batch without pending or policy decisions.

    `serve_stale` is for a read request. It answers from the projection's last
    published state while the watcher publishes an edit made outside the server,
    where a caller that goes on to write needs the current state or the scan.
    """
    wanted = _normalized_reference_ids(ids)
    root = Path(vault_root)
    if not wanted and not _optional:
        return _ReferenceOwners(root.resolve(), {}, None)

    # A store-mode vault's identity rows answer every id with one indexed lookup per chunk: the work
    # depends on the batch's size, and the rows are current at the store's snapshot.
    stored = _store_identity_owners(root, wanted) if wanted else None
    if stored is not None:
        return _ReferenceOwners(root.resolve(), stored, None)

    # The source is chosen before any lookup, from vault-wide state alone.
    #
    # A sidecar fast path was tried and removed. Consulting it and scanning
    # only for the ids it could not answer made the corpus walk conditional on
    # whether ANY page — released or not — carried the cited identity: the
    # response stayed byte-identical while a caller who timed the call learned
    # whether a hidden page held the id, needing no authoring prerequisite at
    # all. The sidecar also reads a page written outside a governed write as
    # absent, which is most of an ordinary vault.
    #
    # The identity projection has neither defect. Governed writes patch it as
    # they publish their changes, and the watcher patches it for an edit made
    # behind the server. Whether it is current is one fact about the vault, the
    # same for every id in every batch. It answers every id; if it stopped
    # being current during the lookup, the whole batch falls back to the scan.
    # A read request (`serve_stale`) also answers while the watcher holds an
    # edit it has seen and not yet published: the answer is the last published
    # owner, and each read decides release and path live. That one pending mark
    # is a fact about the vault too, so it never depends on the ids asked for.
    # Either way the work is a function of vault state and of the batch's size,
    # never of which ids exist or who may see them. The read only borrows a
    # projection the server already holds: it never builds, fills, or
    # refreshes one.
    #
    # The census does not walk the managed root `trash/` directory, while the
    # scan reads it and the sidecar hands out its refs. The projection keeps the
    # owners there in a table that only this lookup reads, so a vault that holds
    # that directory resolves those refs from the projection as the scan does.
    with call_spans.span("memory_refs.identity_census", {}) as measured:
        started = time.thread_time_ns()
        resolved: dict[str, tuple[str, ...]] | None = None if wanted else {}
        snapshot = None
        if wanted:
            resolved, snapshot = _owners_from_projection(
                root, wanted, declined=measured, serve_stale=serve_stale
            )
        if measured is not None:
            measured["snapshot"] = int(bool(wanted) and resolved is not None)
        if resolved is None:
            pages = _scan_pages(root)
            scanned: dict[str, set[str]] = {}
            for path, exomem_id, _raw, _hash, status in pages:
                if status == "valid" and exomem_id is not None:
                    scanned.setdefault(exomem_id, set()).add(path)
            resolved = {
                identifier: tuple(sorted(scanned.get(identifier, ())))
                for identifier in wanted
            }
            if measured is not None:
                measured["pages"] = len(pages)
        if measured is not None:
            measured["cpu_ms"] = (time.thread_time_ns() - started) // 1_000_000
    return _ReferenceOwners(root.resolve(), resolved, snapshot)


def _owners_from_projection(
    root: Path,
    wanted: tuple[str, ...],
    *,
    declined: dict[str, int] | None = None,
    serve_stale: bool = False,
) -> tuple[dict[str, tuple[str, ...]] | None, ReferenceIdentitySnapshot | None]:
    """Every wanted id's owners from the server's identity projection, or None if it is not current.

    The projection answers only if it is current both before and after the lookup. The read
    borrows a projection the server already holds: it never builds, fills, or refreshes one.
    """
    # Lazy: `semantic_contract` imports this module.
    from . import semantic_contract

    snapshot = semantic_contract.current_reference_identity_snapshot(
        root, declined=declined, tolerate_external_pending=serve_stale
    )
    if snapshot is None:
        return None, None
    owners = snapshot.reference_owners
    answered = {identifier: owners.get(identifier, ()) for identifier in wanted}
    if not semantic_contract.reference_identity_snapshot_is_current(
        root, snapshot, tolerate_external_pending=serve_stale
    ):
        if declined is not None:
            declined["declined_snapshot_changed"] = 1
        return None, None
    return answered, snapshot


def owner_without_walk(vault_root: Path, value: str) -> str | None:
    """The one page that a memory ref names, when that is known without walking the vault.

    The store's identity rows or the server's current identity projection answer, as they answer
    `resolve_identifier_read_only`. None means only that this lookup did not answer: no projection
    is current, pending custody is unsettled, too many pages wait to derive, or the ref names no
    page or several. A caller uses it to word a reply cheaply, never to decide one;
    `resolve_identifier_read_only` decides.
    """
    owners = owners_without_walk(vault_root, value)
    return owners[0] if owners is not None and len(owners) == 1 else None


def owners_without_walk(vault_root: Path, value: str) -> tuple[str, ...] | None:
    """Return the published owners, or None when a bounded lookup cannot establish them."""
    memory_id = parse_memory_ref(str(value or "").strip())
    if memory_id is None:
        return None
    owners = owners_by_id_without_walk(vault_root, (memory_id,))
    return owners[memory_id] if owners is not None else None


def owners_by_id_without_walk(
    vault_root: Path, ids: Iterable[str]
) -> dict[str, tuple[str, ...]] | None:
    """Resolve a batch of memory IDs using published ownership and bounded pending custody."""
    wanted = _normalized_reference_ids(ids)
    if not wanted:
        return {}
    from .cli_ops import OpError
    from .vault_store import read

    root = Path(vault_root)
    try:
        stored = _store_identity_owners(root, wanted)
    except OpError as error:
        if error.code != read.DERIVED_BEHIND:
            raise
        return None  # the pending pages outnumber what a check reads: the lookup did not answer
    if stored is not None:
        return stored
    answered, _snapshot = _owners_from_projection(root, wanted)
    if answered is None:
        return None
    from .find import RetrievalIndexWarming

    try:
        projection = _settled_projection(root, _pending_reference_projection(root))
    except RetrievalIndexWarming:
        return None  # pending custody is not readable yet: the lookup did not answer
    if projection is None:
        return answered
    if projection.blocked_paths:
        return None
    return {
        identifier: tuple(
            _apply_pending_identity(root, identifier, list(rows), projection=projection)
        )
        for identifier, rows in answered.items()
    }


def recorded_owner_paths(vault_root: Path, ids: Iterable[str]) -> frozenset[str]:
    """The pages the reference sidecar last recorded for `ids`, without building or refreshing it.

    A hint, never a decision: the sidecar can be missing or behind, so a caller checks each
    page's own id.
    """
    wanted = _normalized_reference_ids(ids)
    conn = ReferenceIndex(vault_root)._current_readonly_connection() if wanted else None
    if conn is None:
        return frozenset()
    with contextlib.closing(conn):
        return frozenset(
            str(path)
            for start in range(0, len(wanted), REFS_QUERY_CHUNK)
            for _identity, path in _query_indexed_owners(
                conn, list(wanted[start : start + REFS_QUERY_CHUNK])
            )
        )


def _reference_owner_view_read_only(
    vault_root: Path, ids: Iterable[Any], *,
    admit_pending_paths: Callable[[Iterable[str]], Iterable[str]] | None,
    _optional: bool = False,
    _prepared_owners: _ReferenceOwners | None = None,
    serve_stale: bool = False,
) -> _ReferenceOwnerView:
    """Apply fresh pending custody to exactly this root and normalized batch."""
    root = Path(vault_root)
    wanted = _normalized_reference_ids(ids)
    if _prepared_owners is None:
        _prepared_owners = _reference_owners_read_only(
            root, wanted, _optional=_optional, serve_stale=serve_stale
        )
    elif _prepared_owners.root != root.resolve() or set(_prepared_owners.owners) != set(wanted):
        raise ValueError("prepared reference owners do not cover this root and batch")
    if not wanted and not _optional:
        return _ReferenceOwnerView({}, None, frozenset())
    projection = _pending_reference_projection(root)
    unprovable = frozenset() if projection is None else projection.blocked_paths
    projection = _settled_projection(root, _admitted_projection(projection, admit_pending_paths))
    return _ReferenceOwnerView(_prepared_owners.owners, projection, unprovable)


def _path_of_reference(raw: str) -> str:
    """The vault path a `vault/` or `source/` reference in either scheme names, else `raw`."""
    if (rest := context_refs.parse_ref(raw, context_refs.VAULT)) is not None:
        return unquote(rest)
    if (rest := context_refs.parse_ref(raw, context_refs.SOURCE)) is not None:
        decoded = unquote(rest)
        return decoded if decoded.lower().endswith(".md") else decoded + ".md"
    return raw


def resolve_identifier(vault_root: Path, value: str) -> str:
    raw = str(value or "").strip()
    memory_id = parse_memory_ref(raw)
    if has_ref_prefix(raw):
        if memory_id is None:
            raise ReferenceError("INVALID_REFERENCE", f"invalid memory reference: {raw!r}")
        return ReferenceIndex(vault_root).resolve(memory_id)
    return _path_of_reference(raw)


def resolve_identifier_read_only(vault_root: Path, value: str, *, stored: bool = False) -> str:
    """Resolve a path/reference without creating or refreshing the ref sidecar.

    `stored` says that a stored text holds the reference, so a merged page's id leads to the kept page in a
    write too (`merged_owner`).
    """
    raw = str(value or "").strip()
    memory_id = parse_memory_ref(raw)
    if has_ref_prefix(raw):
        if memory_id is None:
            raise ReferenceError("INVALID_REFERENCE", f"invalid memory reference: {raw!r}")
        return _one_owner(Path(vault_root), memory_id, owners_read_only(Path(vault_root), memory_id), stored=stored)
    return _path_of_reference(raw)


def owners_read_only(vault_root: Path, memory_id: str) -> list[str]:
    """Every page that holds `memory_id`, for a caller that decides itself which of them count."""
    held = _store_identity_owners(vault_root, [memory_id])
    if held is None:
        # The identity projection answers when it is current, and the scan only when it is not. Both
        # apply one membership rule, and pending custody applies to either answer.
        held = paths_for_ids_read_only(vault_root, [memory_id])
    return [rel for rel in held.get(memory_id, ()) if not access.refuse_if_excluded(vault_root, rel)]


def identifier_resolver_read_only(
    vault_root: Path, values: Iterable[Any], *, stored: bool = False, keep: Callable[[str], bool] | None = None
) -> Callable[[str], str]:
    """`resolve_identifier_read_only` for each of `values`, over one identity census.

    The memory refs among `values` resolve together (`paths_for_ids_read_only`), so naming many
    pages by ref costs one census instead of one per ref. Any other value resolves as before.
    `keep` is a caller's view: a page that it leaves out neither answers for an ID nor counts.
    """
    root = Path(vault_root)
    ids = {
        memory_id
        for value in values
        if (memory_id := parse_memory_ref(str(value or "").strip())) is not None
    }
    owners = paths_for_ids_read_only(root, sorted(ids)) if ids else {}

    def resolve(value: str) -> str:
        memory_id = parse_memory_ref(str(value or "").strip())
        if memory_id is not None and memory_id in owners:
            return _one_owner(root, memory_id, [rel for rel in owners[memory_id] if keep is None or keep(rel)], stored=stored)
        return resolve_identifier_read_only(root, value, stored=stored)

    return resolve


def current_pages_read_only(
    vault_root: Path, references: Iterable[str]
) -> dict[str, tuple[str, str | None]]:
    """Where each reference (a `#fragment` ignored) points now, over one identity census.

    Each reference is `resolved` with its page path, else `absent` or `unavailable`. A ref or
    path that names no page now is `absent`. An ambiguous or malformed one is `unavailable`,
    and so is every reference when the census itself fails, as while pending custody warms
    or the store refuses a backlog.
    """
    root = Path(vault_root)
    wanted = {
        reference: reference.split("#", 1)[0]
        for reference in dict.fromkeys(references)
        if reference
    }
    try:
        resolve = identifier_resolver_read_only(root, wanted.values(), stored=True)
    except Exception:  # noqa: BLE001 - where a ref points now is advisory; a failed census is unknown
        log.warning("current pages unresolved", exc_info=True)
        return dict.fromkeys(wanted, ("unavailable", None))
    pages: dict[str, tuple[str, str | None]] = {}
    for reference, spelled in wanted.items():
        try:
            path = resolve(spelled)
        except ReferenceError as error:
            missing = error.code == "REFERENCE_NOT_FOUND"
            pages[reference] = ("absent" if missing else "unavailable", None)
            continue
        except (OSError, ValueError):
            pages[reference] = ("unavailable", None)
            continue
        found = bool(path) and (root / path).is_file()
        pages[reference] = ("resolved", path) if found else ("absent", None)
    return pages


def add_id_to_markdown(markdown: str, exomem_id: str | None = None) -> tuple[str, str]:
    """Add an identity without reserializing or reordering existing frontmatter."""
    fm, _body, fm_text = vault_module.parse_frontmatter(markdown)
    if fm_text is None:
        raise ReferenceError("MISSING_FRONTMATTER", "cannot add an identity without frontmatter")
    held = read_identity(fm)
    if held.error is not None:
        raise held.error
    if held.present:
        if held.id is None:
            raise ReferenceError("MALFORMED_ID", f"invalid identity: {held.raw!r}")
        return markdown, held.id
    identity = normalize_id(exomem_id) if exomem_id else new_id()
    if identity is None:
        raise ReferenceError("INVALID_REFERENCE", f"invalid memory id: {exomem_id!r}")
    match = vault_module._FM_PATTERN.match(markdown)
    assert match is not None
    line_break = vault_module.frontmatter_line_break(markdown, match)
    if line_break:
        insertion = match.end(1)
        line = f"{line_break}{': '.join(identity_entry(identity))}"
        rendered = markdown[:insertion] + line + markdown[insertion:]
    else:
        # An empty block has no line break before its closing fence,
        # so the opening fence's line break ends the new line.
        insertion = match.start(1)
        opening_break = "\r\n" if markdown[:insertion].endswith("\r\n") else "\n"
        line = f"{': '.join(identity_entry(identity))}{opening_break}"
        rendered = markdown[:insertion] + line + markdown[insertion:]
    return rendered, identity


class GovernedPage(NamedTuple):
    """One governed Markdown page as a maintenance walk reads it: text, guard and frontmatter.

    ``frontmatter`` is None when the page has none; ``body`` is the text after the block.
    """

    rel: str
    path: Path
    raw: str
    guard: Any
    frontmatter: dict[str, Any] | None
    body: str


def governed_pages(
    vault_root: Path,
    skipped: list[dict[str, str]],
    *,
    on_unreadable: Callable[[str], None] | None = None,
) -> Iterator[GovernedPage]:
    """Yield each governed Markdown page in path order; an unreadable page goes to `skipped`.

    A maintenance job plans over every page before it holds the boundary, so the walk yields
    to a foreground read.
    """
    from .collection_store import ownership

    with ownership.read_scope(vault_root, finalize=True):
        indexable = access.indexable_filter(vault_root)[1]
        for rel, path in foreground_priority.yielding_in_bulk(_backfill_candidates(vault_root)):
            if indexable is not None and not indexable(rel):
                continue  # A page in an `excluded` folder is no page: not even `skipped` names it.
            try:
                raw, guard = vault_module.read_guarded_text(vault_root, path)
            except (OSError, UnicodeDecodeError, vault_module.PathGuardError) as exc:
                skipped.append({"path": rel, "reason": str(exc)})
                if on_unreadable is not None:
                    on_unreadable(rel)
                continue
            fm, body, fm_text = vault_module.parse_frontmatter(raw)
            yield GovernedPage(rel, path, raw, guard, fm if fm_text is not None else None, body)


def write_refusal(vault_root: Path, rel: str) -> str | None:
    """Why a maintenance job may not rewrite the page at `rel`, or None when it may.

    Call it while `governed_pages` is suspended: the ownership read scope it opened is still active.
    """
    from . import recall_policy
    from .collection_store import ownership

    reason = access.writable_reason(vault_root, rel)
    if reason is None and ownership.owned(vault_root, rel) is not None:
        reason = "canonical collection view has store authority"
    # The records writer owns Records-layer bytes under its audit chain; a stamp there
    # would change audited items behind that writer.
    if reason is None and recall_policy.is_structured_only_path(vault_root, rel):
        reason = "records writer owns this file under its audit chain"
    return reason


def _pages_without_id(
    vault_root: Path, skipped: list[dict[str, str]]
) -> Iterator[tuple[str, Path, str, Any]]:
    """Yield `(rel, path, text, guard)` for each governed page that has frontmatter but no ID.

    Unreadable, malformed, protected and store-owned candidates go to `skipped`.
    """
    for page in governed_pages(vault_root, skipped):
        rel, fm = page.rel, page.frontmatter
        if fm is None:
            skipped.append({"path": rel, "reason": "missing frontmatter"})
            continue
        held = read_identity(fm)
        if held.present:
            if held.status == "conflict":
                skipped.append({"path": rel, "reason": "conflicting identity keys"})
            elif held.status == "malformed":
                skipped.append({"path": rel, "reason": "malformed identity"})
            elif held.id is None:
                # A key with no value: add_id_to_markdown refuses the page, so the plan
                # skips it.
                empty = " and ".join(key for key in IDENTITY_KEYS if key in fm)
                skipped.append({"path": rel, "reason": f"empty {empty}"})
            continue
        reason = write_refusal(vault_root, rel)
        if reason is not None:
            skipped.append({"path": rel, "reason": reason})
            continue
        yield page.rel, page.path, page.raw, page.guard


def _backfill_candidates(vault_root: Path) -> Iterator[tuple[str, Path]]:
    """The `(rel, path)` of each Markdown page that a backfill reads, in the walk's path order.

    A store-mode vault lists its stored pages from the store, where a page may have no file yet,
    and walks the disk only for the files that the store does not own.
    """
    from .collection_store import connection
    from .vault_store import mode, read
    from .vault_store import ownership as page_ownership

    root = Path(vault_root)
    kb = managed_root(root)
    if mode.store_mode_for_reads(root):
        try:
            with read.snapshot(root) as view:
                # `rglob("*.md")` below matches the suffix case-sensitively; stored pages do too.
                stored = {
                    root / meta.path: meta.path for meta in view.pages(managed_join(""))
                    if meta.path.endswith(".md") and is_scanned_page(meta.path)
                }
        except connection.CollectionStoreError as error:
            if error.code != read.NOT_ACTIVE:
                raise
        else:
            unowned = (
                path for path in kb.rglob("*.md")
                if page_ownership.classify(path.relative_to(root).as_posix())
                is not page_ownership.Ownership.PAGE
            )
            for path in unowned:
                rel = _relative_markdown(root, path)
                if rel is not None:
                    stored[path] = rel
            yield from ((stored[path], path) for path in sorted(stored))
            return
    if not kb.is_dir():
        return
    for path in sorted(kb.rglob("*.md")):
        rel = _relative_markdown(root, path)
        if rel is not None:
            yield rel, path


def _backfill_plan_id(pages: Iterable[tuple[str, str]]) -> str:
    """The identity of one backfill: the pages that lack an ID, each with the hash of its text.

    Counts and minted IDs stay out of it, so the same pages give the same plan on every preview.
    """
    from . import maintenance_jobs

    return maintenance_jobs.plan_identity("backfill-ids", {}, pages)


def _refuse_duplicates(identity_issues: list[dict[str, str]]) -> None:
    duplicates = [item for item in identity_issues if item["kind"] == "duplicate"]
    if duplicates:
        duplicate_ids = sorted({item["value"] for item in duplicates})
        # A count, not the identities: a page identity is a reference to a
        # stored page, and the caller did not supply these. The per-identity
        # detail is in this same function's `dry_run` result, which leaves
        # through the dispatcher where a disclosure decision applies.
        raise ReferenceError(
            "AMBIGUOUS_REFERENCE",
            f"cannot backfill while {len(duplicate_ids)} duplicate identity "
            "values exist",
        )


def backfill_ids(vault_root: Path, *, dry_run: bool = True, plan_id: str | None = None) -> dict:
    """Plan or atomically add IDs to frontmatter-bearing governed pages.

    Every result carries the `plan_id` of the pages it covers. A write that names
    a `plan_id` is a reviewed one: it re-plans, refuses a changed plan, and commits
    in chunks (`_backfill_planned`).
    """
    if plan_id is not None:
        return _backfill_planned(vault_root, plan_id)
    writes: list[vault_module.PlannedWrite] = []
    missing: list[str] = []
    skipped: list[dict[str, str]] = []
    assigned: dict[str, str] = {}
    hashes: list[tuple[str, str]] = []
    identity_issues = scan_issues(vault_root)
    for rel, path, raw, guard in _pages_without_id(vault_root, skipped):
        updated, identity = add_id_to_markdown(raw)
        digest = vault_module.content_hash(raw)
        missing.append(rel)
        assigned[rel] = memory_ref(identity)
        hashes.append((rel, digest))
        writes.append(
            vault_module.PlannedWrite(path=path, content=updated, guard=guard, expected_hash=digest)
        )
    if dry_run:
        from . import maintenance_jobs

        maintenance_jobs.record_planned((rel, None) for rel in missing)
        maintenance_jobs.record_planned(
            ((issue["path"], f"{issue['kind']}: {issue['value']}") for issue in identity_issues),
            kind=maintenance_jobs.IDENTITY_ISSUE,
        )
        maintenance_jobs.record_planned(
            ((page["path"], page["reason"]) for page in skipped), kind=maintenance_jobs.SKIPPED_PAGE
        )
    else:
        _refuse_duplicates(identity_issues)
    if writes and not dry_run:
        vault_module.batch_atomic_write(writes, vault_root=vault_root)
        ReferenceIndex(vault_root).rebuild_all()
    return {
        "dry_run": dry_run,
        "plan_id": _backfill_plan_id(hashes),
        "would_update": missing,
        "updated": [] if dry_run else missing,
        "assigned_refs": assigned if not dry_run else {},
        "identity_issues": identity_issues,
        "skipped": skipped,
    }


def _backfill_planned(vault_root: Path, plan_id: str) -> dict:
    """Add IDs to the pages of one reviewed plan, in chunks that each verify and commit alone.

    Planning reads every page before any hold. `maintenance_jobs.commit_pages` then
    takes the mutation boundary in short holds, re-reads its pages under each and skips
    any that changed since the plan, so a concurrent edit is never overwritten. A stop
    between chunks keeps the chunks that committed.
    """
    from . import maintenance_jobs

    root = Path(vault_root)
    maintenance_jobs.checkpoint("planning")
    skipped: list[dict[str, str]] = []
    pending = [
        (rel, path, vault_module.content_hash(raw))
        for rel, path, raw, _ in _pages_without_id(root, skipped)
    ]
    fresh = _backfill_plan_id((rel, digest) for rel, _, digest in pending)
    maintenance_jobs.require_current_plan(
        "backfill-ids", plan_id, fresh, "the pages that lack an identity"
    )
    identity_issues = scan_issues(root)
    _refuse_duplicates(identity_issues)
    assigned: dict[str, str] = {}

    def add_id(rel: str, raw: str) -> str:
        updated, identity = add_id_to_markdown(raw)
        assigned[rel] = memory_ref(identity)
        return updated

    # Each batch's write fan-out refreshes the reference index for the pages it wrote, so the job
    # needs no full rebuild, which holds the boundary for seconds on a large vault.
    _, changed = maintenance_jobs.commit_pages(
        root, "backfill_ids_chunk", pending, add_id, receipt_value=assigned.__getitem__
    )
    return {
        "dry_run": False,
        "plan_id": plan_id,
        "would_update": [rel for rel, _, _ in pending],
        "updated": list(assigned),
        "assigned_refs": assigned,
        "identity_issues": identity_issues,
        "skipped": skipped,
        "skipped_changed": changed,
    }


def upsert_after_write(vault_root: Path, paths: list[Path]) -> bool:
    markdown = [path for path in paths if path.suffix.lower() == ".md"]
    if not markdown:
        return True
    try:
        ReferenceIndex(vault_root).refresh_paths(markdown)
    except Exception:  # noqa: BLE001 - derived sidecar failure must not break a write
        return False
    _note_pending_reference_publication(
        vault_root, _vault_rel_paths(vault_root, markdown)
    )
    return True


def delete_after_remove(vault_root: Path, paths: list[str]) -> bool:
    try:
        ReferenceIndex(vault_root).delete_paths(paths)
    except Exception:  # noqa: BLE001 - derived sidecar failure must not break a delete
        return False
    _note_pending_reference_publication(
        vault_root, [str(path).replace("\\", "/").lstrip("/") for path in paths]
    )
    return True


def scan_issues(vault_root: Path) -> list[dict[str, str]]:
    """Read identity problems from Markdown without creating the sidecar.

    A store-mode vault reads them from the store's identity rows, which each commit derives from
    the page's bytes: the same rows a scan would build, with no walk.
    """
    stored = _from_store_identities(vault_root, _identity_issues)
    if stored is not None:
        return _open_issues(vault_root, stored)
    entries = _scan_pages(vault_root)
    by_id: dict[str, list[str]] = {}
    issues: list[dict[str, str]] = []
    for path, exomem_id, raw_id, _, status in entries:
        if status in ("malformed", "conflict"):
            issues.append({"kind": status, "value": raw_id, "path": path})
        elif exomem_id:
            by_id.setdefault(exomem_id, []).append(path)
    for exomem_id, paths in by_id.items():
        if len(paths) > 1:
            issues.extend(
                {"kind": "duplicate", "value": exomem_id, "path": path}
                for path in sorted(paths)
            )
    return _open_issues(vault_root, sorted(issues, key=lambda item: (item["kind"], item["value"], item["path"])))


def _open_issues(vault_root: Path, issues: list[dict[str, str]]) -> list[dict[str, str]]:
    """The issues without those of a page in an `excluded` folder. An ID that only such a page repeats is no duplicate."""
    indexable = access.indexable_filter(vault_root)[1]
    if indexable is None:
        return issues
    issues = [issue for issue in issues if indexable(issue["path"])]
    holders = Counter(issue["value"] for issue in issues if issue["kind"] == "duplicate")
    return [issue for issue in issues if issue["kind"] != "duplicate" or holders[issue["value"]] > 1]


#: What `drift` says of a page whose rows leave out a name or an id that its frontmatter claims.
UNCLAIMED = "the index does not hold an earlier name or id that this page answers for"


def drift(vault_root: Path) -> list[dict[str, str]]:
    """Compare the derived sidecar to Markdown without mutating either.

    A store-mode vault has none: no reader consults the sidecar, and each commit derives a page's
    identity row with its bytes. Only the claims for merged pages can be missing there, when a build
    that did not know them derived the page.
    """
    from .vault_store import mode

    if mode.store_mode_for_reads(Path(vault_root)):
        return [{"path": path, "reason": UNCLAIMED} for path in _stored_without_claims(Path(vault_root))]
    index = ReferenceIndex(vault_root)
    identities, claims = _scan_rows(vault_root)
    current = {row[0]: (row[1], row[2], row[3], row[4]) for row in identities}
    if not index.path.exists():
        return ([{"path": managed_join(""), "reason": "reference sidecar missing"}]
                if current else [])
    if not index.available():
        return [{"path": managed_join(""), "reason": "reference sidecar incompatible"}]
    try:
        conn = index._connect_readonly()
        try:
            rows = conn.execute(
                "SELECT path, exomem_id, raw_id, source_hash, status FROM identities"
            ).fetchall()
            claimed = set(conn.execute("SELECT prior_path, path, prior_stem FROM prior_paths"))
        finally:
            conn.close()
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        return [{"path": managed_join(""), "reason": f"reference sidecar unreadable: {exc}"}]
    indexed = {
        str(path): (
            str(exomem_id) if exomem_id is not None else None,
            str(raw_id),
            str(source_hash),
            str(status),
        )
        for path, exomem_id, raw_id, source_hash, status in rows
    }
    findings: list[dict[str, str]] = []
    for path in sorted(current.keys() - indexed.keys()):
        findings.append({"path": path, "reason": "identity missing from reference sidecar"})
    for path in sorted(indexed.keys() - current.keys()):
        findings.append({"path": path, "reason": "orphan identity in reference sidecar"})
    for path in sorted(current.keys() & indexed.keys()):
        if current[path] != indexed[path]:
            findings.append({"path": path, "reason": "stale identity in reference sidecar"})
    findings.extend({"path": path, "reason": UNCLAIMED} for path in sorted({row[1] for row in set(claims) - claimed}))
    indexable = access.indexable_filter(vault_root)[1]
    return findings if indexable is None else [finding for finding in findings if indexable(finding["path"])]


def _stored_without_claims(root: Path) -> list[str]:
    """The stored pages that lack a claim row for a page that was merged into them (`merge_claim_rows`)."""
    from . import page_lineage
    from .governance import trusted_views
    from .vault_store import read

    with read.snapshot(root) as view:
        if not (kept := [item for item in view.pages_with_field(page_lineage.MERGED_FIELD) if is_scanned_page(item[0])]):
            return []
        prior_paths = trusted_views.source(view.connection, "prior_paths")
        held = set(view.connection.execute(
            f"SELECT prior_path, path, prior_stem FROM {prior_paths} WHERE NOT ({PATH_ROWS})"  # noqa: S608
        ))
    return [path for path, front in kept if not held.issuperset(merge_claim_rows(path, front))]


def settle_drift(vault_root: Path, paths: Iterable[str]) -> bool:
    """Derive the reference rows of `paths`, which `drift` found, again; False where no writer serves the vault.

    Without a store the whole sidecar is rebuilt, because it is one file that the next read replaces.
    """
    from .collection_store import preview
    from .vault_store import mode, rederive

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        ReferenceIndex(root).rebuild_all()
        return True
    if (writer := preview.bound_writer(root)) is None:
        return False
    rederive.derive_again(root, writer, paths)
    return True


_T = TypeVar("_T")


#: The refusal of a write that names a page by the id it had before it was merged into another one.
MERGED_CODE = "MERGED_PAGE"


def merged_owners(vault_root: Path, ids: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """For each id, the pages into which the page that held it was merged (`merge_claim_rows`).

    Ask it for every id that no page holds, whatever else is known of that id: then the work does not show
    whether a claim exists. The answer is not filtered by what the caller may see.
    """
    from . import prior_claims

    claims = prior_claims.current(Path(vault_root))
    return {exomem_id: claims.merged_named("memory", exomem_id) for exomem_id in ids}


def merged_owner(vault_root: Path, exomem_id: str, kept: Sequence[str], *, stored: bool = False) -> str:
    """The page that answers for an id that no page holds, or the error that says why there is none.

    ``kept`` is the `merged_owners` that the caller may see. A read follows the claim, and so does a reference in
    a ``stored`` text, which stays as it was written. A command that can write refuses the id that it was given
    and names the kept page: an undo must not find edits there that somebody meant for the merged page.
    """
    from . import page_names, writer_lease

    if not kept:
        raise ReferenceError("REFERENCE_NOT_FOUND", f"memory id not found: {exomem_id}")
    if len(kept) > 1:
        raise ReferenceError("AMBIGUOUS_REFERENCE", f"memory id {exomem_id} appears in {len(kept)} pages")
    if stored or writer_lease.invocation_reads():
        return kept[0]
    raise ReferenceError(MERGED_CODE, page_names.merged_refusal(Path(vault_root), exomem_id, kept[0]), kept[0])


def _one_owner(vault_root: Path, exomem_id: str, rows: list[str], *, stored: bool = False) -> str:
    """The one page that holds ``exomem_id``, or the error that says why there is not one.

    A page in an `excluded` folder of `_access.yaml` is absent, so it neither answers nor counts. When no page
    holds the id, the page into which its page was merged answers (`merged_owner`).
    """
    rows = [rel for rel in rows if not access.refuse_if_excluded(vault_root, rel)]
    if len(rows) > 1:
        # A COUNT, never the paths. Merging or duplicating identities is
        # what manufactures a collision, so a caller can manufacture one
        # and read the colliding vault paths straight out of this message
        # — for pages it may hold no release decision over. The count is
        # what an owner needs to know a repair is due; the paths are
        # reachable through the governed surfaces that resolve an audience
        # (`backfill_ids(dry_run=True)`, `issues()`).
        raise ReferenceError(
            "AMBIGUOUS_REFERENCE",
            f"memory id {exomem_id} appears in {len(rows)} pages",
        )
    if not rows:
        from . import page_names

        kept = page_names.nameable_among(vault_root, merged_owners(vault_root, [exomem_id])[exomem_id])
        return merged_owner(vault_root, exomem_id, kept, stored=stored)
    return rows[0]


def _from_store_identities(
    vault_root: Path, query: Callable[[sqlite3.Connection], _T]
) -> _T | None:
    """``query`` on the store's identity rows at this request's snapshot; None outside store mode.

    The store holds one identity row per managed page, owned or not, with the sidecar's
    columns (``create_identity_schema``), so the sidecar's statements read it unchanged.
    """
    from .collection_store import connection
    from .vault_store import mode, read

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    try:
        with read.snapshot(root) as view:
            return query(view.connection)
    except connection.CollectionStoreError as error:
        if error.code != read.NOT_ACTIVE:
            raise
        return None  # the records stopped saying store mode: the files answer


def _store_identity_owners(
    vault_root: Path, ids: Iterable[str]
) -> dict[str, tuple[str, ...]] | None:
    """Every page that holds each normalized id, from the store; None outside store mode.

    A page whose derivation trails its stored bytes (``derivation.underived_parsed``) answers
    from those bytes, by the rule that its drain applies (``identity_row``): a page that a failed
    delete left with its row is not an owner, and one that a failed write gave an id is. The
    pending pages that could claim a wanted id come from the claims their commits recorded
    (``_pending_claimants``).
    """
    wanted = list(dict.fromkeys(ids))
    root = Path(vault_root)
    return _from_store_identities(
        vault_root,
        lambda conn: _owners_at(conn, root, wanted, _pending_claimants(conn, root, wanted)),
    )


def _pending_claimants(
    conn: sqlite3.Connection,
    root: Path,
    ids: Iterable[str] = (),
    *,
    id_range: tuple[str, str] | None = None,
) -> dict[str, IdentityRow | None]:
    """The identity rows, from their stored bytes, of the pending pages that could hold one of
    ``ids`` or an id in ``id_range`` (from, before).

    Each commit records the id that its page's bytes claim on the page's derivation intent
    (``derivation.claimants``), so an indexed read finds these pages whatever the backlog. A store
    whose writer has not recorded claims yet reads every pending page, and a backlog past
    ``UNDERIVED_CAP`` refuses that read (``read.backlog_too_large()``).
    """
    from .vault_store import derivation

    return _underived_identities(conn, root, derivation.claimants(conn, ids, id_range=id_range))


def _underived_identities(
    conn: sqlite3.Connection, root: Path, paths: Iterable[str] | None = None
) -> dict[str, IdentityRow | None]:
    """The identity row of each page whose derivation trails its stored bytes (``identity_row`` of
    them), or None for a page that gives none; ``derivation.underived_parsed`` says which pages
    count.

    A page whose derivation failed stays here for as long as it fails, so each page is parsed once
    while its bytes stay the same, not on every check (``derivation.underived_parsed``).
    """
    from .vault_store import derivation

    return derivation.underived_parsed(
        conn, paths, "identity", lambda rel, raw: identity_row(root, rel, raw)
    )


def _owners_at(
    conn: sqlite3.Connection,
    root: Path,
    wanted: list[str],
    claimants: dict[str, IdentityRow | None],
) -> dict[str, tuple[str, ...]]:
    """Every page at ``conn``'s snapshot that holds each id in ``wanted``, with the rows of the
    pending ``claimants`` taken from their stored bytes (``_store_identity_owners``).

    A row of a page that is pending, in ``claimants`` or not, is stale and never counts: the
    page's bytes decide. The bytes of a pending page that holds a row for a wanted id count as a
    claim too, so two pages that share an id stay ambiguous while both of them wait, as they are
    once their rows arrive. A moved or deleted page has no bytes and claims nothing.
    """
    found: dict[str, list[str]] = {identifier: [] for identifier in wanted}
    rows: list[tuple[str, str]] = []
    for start in range(0, len(wanted), REFS_QUERY_CHUNK):
        chunk = wanted[start : start + REFS_QUERY_CHUNK]
        rows.extend(
            (str(identifier), str(path)) for identifier, path in _query_indexed_owners(conn, chunk)
        )
    # The rows name few pages (one per owner of a wanted id): a keyed read finds the pending ones.
    pending = _underived_identities(conn, root, {path for _id, path in rows})
    for exomem_id, path in rows:
        if path not in pending:
            found[exomem_id].append(path)
    for path, row in {**pending, **claimants}.items():
        if row is not None and row[4] == "valid" and row[1] in found:
            found[row[1]].append(path)
    return {identifier: tuple(sorted(paths)) for identifier, paths in found.items()}


def _query_indexed_owners(conn: sqlite3.Connection, ids: list[str]) -> sqlite3.Cursor:
    placeholders = ",".join("?" for _ in ids)
    return conn.execute(
        f"SELECT exomem_id, path FROM {_identities(conn)} "  # noqa: S608 - placeholders only
        f"WHERE status = 'valid' AND exomem_id IN ({placeholders})",
        ids,
    )


def _unique_admitted_owners(
    conn: sqlite3.Connection,
    ids: list[str],
    admit_owners: Callable[[Iterable[str]], Iterable[str]],
) -> dict[str, str | None]:
    """Find each duplicated id's sole visible owner. None marks several visible owners."""
    owners: dict[str, str | None] = {}
    undetermined = set(ids)
    source = _identities(conn)
    row_key = "rowid" if source == "identities" else "identity_rowid"
    select = f"SELECT exomem_id, path, {row_key} FROM {source} WHERE status = 'valid'"  # noqa: S608
    after_id, after_row = "", 0
    while undetermined:
        request_budget.checkpoint()
        rows = []
        # A separate equality seek lets SQLite use rowid in the id index instead of rescanning
        # earlier owners of this id for every page, as the compound inequality would.
        if after_id in undetermined:
            rows = conn.execute(
                f"{select} AND exomem_id = ? AND {row_key} > ? ORDER BY {row_key} LIMIT ?",
                (after_id, after_row, REFS_QUERY_CHUNK),
            ).fetchall()
        remaining = REFS_QUERY_CHUNK - len(rows)
        later = sorted(identifier for identifier in undetermined if identifier > after_id)
        if remaining and later:
            placeholders = ",".join("?" for _ in later)
            rows.extend(conn.execute(
                f"{select} AND exomem_id IN ({placeholders}) ORDER BY exomem_id, {row_key} LIMIT ?",
                (*later, remaining),
            ).fetchall())
        if not rows:
            break
        admitted = set(admit_owners(path for _, path, _ in rows))
        for identifier, path, _ in rows:
            if path in admitted:
                if identifier in owners:
                    owners[identifier] = None
                    undetermined.discard(identifier)
                else:
                    owners[identifier] = path
        if len(rows) < REFS_QUERY_CHUNK:
            break
        after_id, _, after_row = rows[-1]
    return owners


def store_owners_by_prefix(vault_root: Path, prefix: str) -> tuple[str, ...] | None:
    """Every well-formed id in the store that starts with ``prefix``; None outside store mode.

    One read through the id index, with the rule of ``_store_identity_owners`` for a page whose
    derivation trails its stored bytes, so a page saved a moment ago is found by its id at once.
    """
    root = Path(vault_root)
    end = _prefix_end(prefix)

    def owners(conn: sqlite3.Connection) -> tuple[str, ...]:
        rows = _rows_by_prefix(conn, prefix)
        # A row of a pending page is stale: the page's bytes decide, as in ``_owners_at``.
        pending = _underived_identities(conn, root, {path for _id, path in rows})
        found = {exomem_id for exomem_id, path in rows if path not in pending}
        claimants = _pending_claimants(conn, root, id_range=(prefix, end))
        for row in {**pending, **claimants}.values():
            identifier = None if row is None or row[4] != "valid" else row[1]
            if identifier is not None and identifier.startswith(prefix):
                found.add(identifier)
        return tuple(sorted(found))

    return _from_store_identities(vault_root, owners)


def _prefix_end(prefix: str) -> str:
    """The first string after every one that starts with ``prefix``, for an index range."""
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _rows_by_prefix(conn: sqlite3.Connection, prefix: str) -> list[tuple[str, str]]:
    """The id and path of each identity row whose well-formed id starts with ``prefix``, by the id index."""
    return [
        (str(exomem_id), str(path))
        for exomem_id, path in conn.execute(
            f"SELECT exomem_id, path FROM {_identities(conn)} "  # noqa: S608
            "WHERE status = 'valid' AND exomem_id >= ? AND exomem_id < ?",
            (prefix, _prefix_end(prefix)),
        )
    ]


def sidecar_owners_by_prefix(vault_root: Path, prefix: str) -> tuple[str, ...]:
    """The well-formed ids in a file-mode vault's reference sidecar that start with ``prefix``."""
    conn = ReferenceIndex(Path(vault_root))._current_readonly_connection()
    if conn is None:
        return ()
    with contextlib.closing(conn):
        return tuple(sorted({exomem_id for exomem_id, _path in _rows_by_prefix(conn, prefix)}))


def paths_by_path_head(vault_root: Path, head: str) -> tuple[str, ...] | None:
    """The pages that hold no well-formed id and whose path hashes to ``head`` (``page_ids.id_head``),
    from the store's identity rows or the reference sidecar; None when a file-mode vault has no sidecar.

    One seek of the path-head index, whatever the number of pages. In store mode a page whose
    derivation trails its stored bytes answers from those bytes, as in ``store_owners_by_prefix``;
    past ``derivation.UNDERIVED_CAP`` waiting pages, one that has no row yet is not looked for.
    No answer does not prove that no page has the head: a page outside the managed folder has no row.
    The sidecar can trail a file, so its answer is a candidate that the caller checks.
    """
    root = Path(vault_root)

    def stored(conn: sqlite3.Connection) -> tuple[str, ...]:
        from .vault_store import derivation

        rows = set(_paths_headed(conn, head))
        queued = conn.execute(
            "SELECT path FROM store_derivation_queue WHERE operation = ? LIMIT ?",
            (derivation.DERIVE, derivation.UNDERIVED_CAP + 1),
        ).fetchall()
        waiting = {
            str(path)
            for (path,) in (queued if len(queued) <= derivation.UNDERIVED_CAP else ())
            if page_ids.id_head(None, path) == head
        }
        pending = _underived_identities(conn, root, rows | waiting)
        unowned = {path for path, row in pending.items() if row is not None and row[4] != "valid"}
        return tuple(sorted((rows - pending.keys()) | unowned))

    found = _from_store_identities(root, stored)
    if found is not None:
        return found
    conn = ReferenceIndex(root)._current_readonly_connection()
    if conn is None:
        return None
    with contextlib.closing(conn):
        return tuple(sorted(_paths_headed(conn, head)))


def _paths_headed(conn: sqlite3.Connection, head: str) -> list[str]:
    """The paths of the identity rows without a well-formed id whose path hashes to ``head``.

    Each path is hashed again: a release without the column moves a row and leaves the head of its old path.
    """
    select = f"SELECT path FROM {_identities(conn)} WHERE status <> 'valid' AND"  # noqa: S608
    try:
        rows = conn.execute(f"{select} path_head = ?", (head,)).fetchall()
        # Rows that a release without the column wrote since the last writer opened: usually none.
        rows += conn.execute(f"{select} path_head IS NULL")
    except sqlite3.OperationalError as error:
        if "path_head" not in str(error):
            raise
        # No writer of this release has opened the file yet: the id index still narrows the rows.
        rows = conn.execute(f"{select} exomem_id IS NULL").fetchall()
    return [str(path) for (path,) in rows if page_ids.id_head(None, path) == head]


def _identities(conn: sqlite3.Connection) -> str:
    """Read id rows from a trusted view on a store reader, or the table on a sidecar or writer."""
    from .governance import trusted_views

    return trusted_views.source(conn, "identities")


def _identity_issues(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """The duplicate and malformed identities that the rows of ``conn`` hold, in one read each."""
    identities = _identities(conn)
    malformed = conn.execute(
        f"SELECT raw_id, path, status FROM {identities} WHERE status IN ('malformed', 'conflict') "  # noqa: S608
        "ORDER BY raw_id, path"
    ).fetchall()
    duplicates = conn.execute(
        f"SELECT exomem_id, path FROM {identities} WHERE exomem_id IN ("  # noqa: S608
        f"SELECT exomem_id FROM {identities} WHERE status = 'valid' "
        "GROUP BY exomem_id HAVING COUNT(*) > 1) ORDER BY exomem_id, path"
    ).fetchall()
    issues = [
        {"kind": "duplicate", "value": str(value), "path": str(path)}
        for value, path in duplicates
    ]
    issues.extend(
        {"kind": str(kind), "value": str(value), "path": str(path)}
        for value, path, kind in malformed
    )
    return sorted(issues, key=lambda item: (item["kind"], item["value"], item["path"]))


def _duplicate_ids(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        f"SELECT exomem_id FROM {_identities(conn)} "  # noqa: S608
        "WHERE status = 'valid' GROUP BY exomem_id HAVING COUNT(*) > 1 "
        "ORDER BY exomem_id"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _ref_for_path_from_scan(vault_root: Path, clean_path: str) -> str | None:
    return _refs_for_paths_from_scan(vault_root, [clean_path]).get(clean_path)


def _refs_for_paths_from_scan(
    vault_root: Path, wanted: list[str]
) -> dict[str, str | None]:
    entries = _scan_pages(vault_root)
    by_id: dict[str, list[str]] = {}
    id_by_path: dict[str, str] = {}
    for path, exomem_id, _raw, _hash, status in entries:
        if status != "valid" or exomem_id is None:
            continue
        by_id.setdefault(exomem_id, []).append(path)
        id_by_path[path] = exomem_id
    return {
        path: (
            memory_ref(id_by_path[path])
            if path in id_by_path and len(by_id[id_by_path[path]]) == 1
            else None
        )
        for path in wanted
    }


def _relative_markdown(vault_root: Path, path: Path) -> str | None:
    try:
        # The vault root is configuration, so a scope may reuse it; the path resolves live.
        rel = path.resolve().relative_to(
            state_paths.resolved_vault_path(vault_root, expanduser=False)
        ).as_posix()
    except (OSError, ValueError):
        return None
    return rel if is_scanned_page(rel) else None


def is_scanned_page(rel: str) -> bool:
    """Whether the reference scan reads this path: a Markdown page in the managed root."""
    if managed_split(rel) is None or not may_claim_id(rel):
        return False
    return not vault_module.in_excluded_scan_dir(rel)


def create_identity_schema(conn: sqlite3.Connection) -> None:
    """Create the identity table and its id index; the sidecar and store mode share this one DDL."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS identities ("
        "path TEXT PRIMARY KEY, exomem_id TEXT, raw_id TEXT NOT NULL, "
        "source_hash TEXT NOT NULL, status TEXT NOT NULL, path_head TEXT)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_identities_exomem_id ON identities(exomem_id)"
    )
    if "path_head" not in {row[1] for row in conn.execute("PRAGMA table_info(identities)")}:
        # Nullable, so a release without the column keeps writing its rows; `fill_path_heads` heads them.
        conn.execute("ALTER TABLE identities ADD COLUMN path_head TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_identities_path_head ON identities(path_head)")
    # Each prior path a live page claims, from its lineage and the relayout record. The stem
    # column serves the resolver's prior-stem step; both lookups are indexed point reads.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS prior_paths ("
        "prior_path TEXT NOT NULL, path TEXT NOT NULL, prior_stem TEXT NOT NULL, "
        "PRIMARY KEY (prior_path, path))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_prior_paths_path ON prior_paths(path)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_prior_paths_stem ON prior_paths(prior_stem)")


def fill_path_heads(conn: sqlite3.Connection) -> None:
    """Head each identity row that has none, as a release without the column writes them.

    One index seek when every row has its head. The caller owns the transaction.
    """
    paths = conn.execute("SELECT path FROM identities WHERE path_head IS NULL").fetchall()
    if paths:
        conn.executemany(
            "UPDATE identities SET path_head = ? WHERE path = ?",
            ((page_ids.id_head(None, path), path) for (path,) in paths),
        )


def _insert_identities(conn: sqlite3.Connection, rows: Iterable[IdentityRow]) -> None:
    conn.executemany(
        "INSERT INTO identities(path, exomem_id, raw_id, source_hash, status, path_head) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ((*row, page_ids.id_head(None, row[0])) for row in rows),
    )


#: A derived prior-path row: the prior path, the page that claims it, and the prior path's stem.
#:
#: A page that another was merged into also claims that page's file name, title, base name and id
#: (`merge_claim_rows`). Each such claim is a row under a key with one of the prefixes below. No portable
#: path holds a colon, so no key is a path. A link text may hold one, so a reader tells the rows apart by
#: `prior_stem`: a claim's starts with `CLAIM_MARK`, which no file stem holds, and lists the paths that
#: gave the claim, one on each line behind its own mark.
PriorRow = tuple[str, str, str]
STEM_CLAIM, TITLE_CLAIM, BASE_CLAIM, MEMORY_CLAIM = "stem:", "title:", "base:", "memory:"
CLAIM_MARK = "/"
#: The SQL condition that keeps path rows and leaves out claim rows, for a table with these columns.
PATH_ROWS = f"substr(prior_stem, 1, 1) <> '{CLAIM_MARK}'"
ReferenceRows = tuple[list[tuple[str, str | None, str, str, str]], list[PriorRow]]


def derive_identities(vault_root: Path, conn: sqlite3.Connection) -> None:
    """Fill the empty ``identities`` and ``prior_paths`` tables from the files, as rebuilds do."""
    identities, priors = _scan_rows(vault_root)
    _insert_identities(conn, identities)
    conn.executemany(
        "INSERT INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)", priors
    )


def prior_stem(prior_path: str) -> str:
    """The stem a bare link names a prior path by: its file name without `.md`."""
    return vault_module.wikilink_page_key(prior_path.rsplit("/", 1)[-1])


def prior_path_rows(rel: str, raw: bytes, relayout: Any | None) -> list[PriorRow]:
    """The prior-path rows one page's bytes claim, with the relayout rows that claim for it.

    A page the reference scan does not read, or whose bytes are not text, claims nothing.
    """
    from . import page_lineage

    if not is_scanned_page(rel):
        return []
    # Without a relayout row, only the page's own lineage claims, so most pages skip the parse.
    if not relayout and not page_lineage.may_hold_lineage(raw):
        return []
    fm, has_block = page_lineage.read_front_of_bytes(raw)
    if not has_block and not relayout:
        return []
    claimed = page_lineage.iter_claims(rel, fm, read_identity(fm).id, relayout)
    return [*((prior, rel, prior_stem(prior)) for prior in claimed), *merge_claim_rows(rel, fm)]


def merge_claim_rows(rel: str, front: Mapping[str, Any]) -> list[PriorRow]:
    """The rows by which the page at `rel` claims the name and the id of each page merged into it.

    A page claims a key once, so the row of a key that two merged pages gave lists both their paths.
    """
    from . import obsidian_links, page_lineage

    given: dict[str, dict[str, None]] = {}
    for merged in page_lineage.merged_pages(front):
        keys = [
            STEM_CLAIM + prior_stem(merged.path), TITLE_CLAIM + vault_module.title_key(merged.title),
            MEMORY_CLAIM + merged.id,
        ]
        if obsidian_links.visible(merged.path):
            keys.append(BASE_CLAIM + obsidian_links.basename_key(merged.path))
        for key in keys:
            given.setdefault(key, {})[merged.path] = None
    return [(key, rel, "\n".join(CLAIM_MARK + path for path in paths)) for key, paths in given.items()]


def merged_through(rel: str, front: Mapping[str, Any], address: str) -> list[page_lineage.MergedPage]:
    """The pages merged into the one at `rel` that `address` names; none when it names the page at `rel` itself.

    `address` is a memory or vault reference, an id, a path, or a link's name that leads to that page.
    """
    from . import page_lineage

    if not (merged := page_lineage.merged_pages(front)):
        return []
    owner = parse_memory_ref(address) or normalize_id(address)
    if owner is not None:
        return [] if owner == read_identity(front).id else [entry for entry in merged if entry.id == owner]
    page_key = vault_module.wikilink_page_key
    key = page_key(vault_module.split_wikilink_target(_path_of_reference(address))[0])
    if not key:
        return []
    places, title, end = (key, managed_join(key)), vault_module.title_key(key), f"/{key}".casefold()
    own_title = front.get("title")
    own = ((rel,), own_title if isinstance(own_title, str) else "")
    # A link's own order: the path, the file name, the title, then the end of the path.
    for fits in (
        lambda paths, _title: any(page_key(path) in places for path in paths),
        lambda paths, _title: prior_stem(paths[0]) == key,
        lambda _paths, held: vault_module.title_key(held) == title,
        lambda paths, _title: any(f"/{page_key(path)}".casefold().endswith(end) for path in paths),
    ):
        if fits(*own):
            return []
        if found := [entry for entry in merged if fits((entry.path, *entry.paths), entry.title)]:
            return found
    return []


def fact_through_merge(rel: str, front: Mapping[str, Any], address: str, fragment: str) -> str | None:
    """The fragment that names on the page at `rel` the fact that `address#fragment` names, for an address that leads there.

    It is `fragment` itself, unless `address` names a page that was merged into this one and the fact has another name
    here. None when this page does not hold the fact: its own fact of that name is another one.
    """
    name = unquote(fragment).removeprefix("^")
    # Two merged pages of one name can each have given the fact.
    new = {entry.anchors.get(name, name) for entry in merged_through(rel, front, address)} or {name}
    if new == {name}:
        return fragment
    found = new.pop()
    return None if new or found is None else f"^{found}" if fragment.startswith("^") else found


def claimed_names(prior: str, mark: str) -> tuple[str, ...]:
    """What a link can name a row's page by: the path of a path's row, or the name, paths or reference of a claim."""
    if not mark.startswith(CLAIM_MARK):
        return (prior,)
    if prior.startswith(BASE_CLAIM):
        return claim_paths(mark)
    value = prior.partition(":")[2]
    return (memory_ref(value) if prior.startswith(MEMORY_CLAIM) else value,)


def claim_paths(mark: str) -> tuple[str, ...]:
    """The merged pages' paths that a claim row lists in its `prior_stem`; none for a path's row."""
    return tuple(line.removeprefix(CLAIM_MARK) for line in mark.split("\n")) if mark.startswith(CLAIM_MARK) else ()


def replace_prior_rows(conn: sqlite3.Connection, rel: str, rows: Iterable[PriorRow]) -> None:
    """Replace the prior-path rows that ``rel`` claims; the caller owns the transaction."""
    conn.execute("DELETE FROM prior_paths WHERE path = ?", (rel,))
    conn.executemany(
        "INSERT OR IGNORE INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
        list(rows),
    )


#: Row status for a page the scan would read whose bytes could not be observed.
_UNREADABLE = "unreadable"
#: One identity row: path, normalized id, raw id, source hash, status.
IdentityRow = tuple[str, str | None, str, str, str]


def _read_identity(vault_root: Path, path: Path) -> tuple[str, str | None, str, str, str] | None:
    return _identity_and_bytes(vault_root, path)[0]


def _identity_or_unreadable(
    vault_root: Path, path: Path
) -> tuple[str, str | None, str, str, str] | None:
    """`_read_identity`, except an unobservable page is a row with status
    `_UNREADABLE` instead of None. None still means the scan reads no identity
    here: the page is not a member, or it is gone.
    """
    return _observed_page(vault_root, path)[0]


def _observed_page(
    vault_root: Path, path: Path
) -> tuple[tuple[str, str | None, str, str, str] | None, bytes | None]:
    """The identity row of one page (`_identity_or_unreadable`) and the bytes it was read from."""
    rel = _relative_markdown(vault_root, path)
    if rel is None:
        return None, None
    # Read first instead of checking `exists()`: from Python 3.14 `exists()`
    # returns False on PermissionError, which would turn an unreadable page
    # into a gone one.
    try:
        raw = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except OSError:
        return (rel, None, "", "", _UNREADABLE), None
    return _identity_from_bytes(rel, raw), raw


def _identity_from_bytes(rel: str, raw: bytes) -> tuple[str, str | None, str, str, str]:
    """The identity row of one page's bytes; bytes that are not UTF-8 give an `_UNREADABLE` row."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return rel, None, "", "", _UNREADABLE
    # Hash the bytes as stored: recall custody proves a page by the digest of its bytes, so a CRLF
    # page hashed after newline translation could never be proven.
    held = _identity_of_text(text)
    return rel, held.id, held.raw, vault_module.content_hash(text), held.status


def _identity_of_text(text: str) -> NoteIdentity:
    # Parse what text mode reads (universal newlines).
    fm, _, _ = vault_module.parse_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))
    return read_identity(fm)


def may_claim_id(rel: str) -> bool:
    """Whether a page at ``rel`` can hold an id.

    Any Markdown page can, whatever the scan rule of the moment.
    """
    return rel.lower().endswith(".md")


def claimed_id(rel: str, raw: bytes) -> str:
    """The normalized id that one page's bytes claim, or '' when they claim none.

    A derivation intent records it (``derivation.enqueue``), so a read by id finds a waiting page
    through an index. It skips the scan rule, which configuration may change while the page waits:
    every page that ``identity_row`` could give an id then holds its claim.
    """
    if not may_claim_id(rel):
        return ""
    try:
        held = _identity_of_text(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return ""
    return held.id if held.status == "valid" and held.id else ""


def identity_row(vault_root: Path, rel: str, raw: bytes) -> IdentityRow | None:
    """The row that the reference sidecar holds for one page, read from bytes instead of a file.

    It returns what ``_read_identity`` returns for the same file: None when the scan does not
    read ``rel`` (outside the managed root, an excluded directory, not Markdown) or when the
    bytes are not text. ``vault_root`` names the vault whose scan rule applies; today that rule
    depends on configuration only.
    """
    row = _identity_from_bytes(rel, raw) if is_scanned_page(rel) else None
    return None if row is None or row[4] == _UNREADABLE else row


def replace_identity_row(
    conn: sqlite3.Connection, rel: str, row: tuple[str, str | None, str, str, str] | None
) -> None:
    """Replace the identity row of ``rel`` with ``row`` (``identity_row`` of its bytes).

    A ``row`` of None drops the row.

    The caller owns the transaction.
    """
    conn.execute("DELETE FROM identities WHERE path = ?", (rel,))
    if row is not None:
        _insert_identities(conn, [row])


def _scan_pages(
    vault_root: Path, *, between: Callable[[], None] | None = None
) -> list[tuple[str, str | None, str, str, str]]:
    return _scan_directory(vault_root, managed_root(Path(vault_root)), between=between)


def _scan_rows(
    vault_root: Path,
    *,
    between: Callable[[], None] | None = None,
) -> ReferenceRows:
    """The identity and prior-path rows of every scanned page.

    The identity rows come from `_scan_pages`, the one corpus census. The prior rows read each
    page again; `prior_path_rows` parses only a page that may hold a lineage key
    (`page_lineage.may_hold_lineage`), unless the vault holds a relayout record.
    """
    from . import relayout_record

    root = Path(vault_root)
    identities = _scan_pages(root, between=between)
    relayout = relayout_record.load(root)
    priors: list[PriorRow] = []
    for row in identities:
        if between is not None:
            between()
        try:
            raw = (root / row[0]).read_bytes()
        except OSError:
            continue
        priors.extend(prior_path_rows(row[0], raw, relayout))
    return identities, priors


def _identity_and_bytes(
    vault_root: Path, path: Path
) -> tuple[tuple[str, str | None, str, str, str] | None, bytes | None]:
    """`_read_identity` and the bytes it read, so the prior-path rows need no second read."""
    row, raw = _observed_page(vault_root, path)
    return (None, None) if row is None or row[4] == _UNREADABLE else (row, raw)


def _scan_directory(
    vault_root: Path, directory: Path, *, between: Callable[[], None] | None = None
) -> list[tuple[str, str | None, str, str, str]]:
    # By path: a symbolic link to a page reads as that page, which the scan also meets by itself.
    entries: dict[str, tuple[str, str | None, str, str, str]] = {}
    if not directory.is_dir():
        return []
    # Any-case suffix, as `_relative_markdown` and the identity census accept:
    # `rglob("*.md")` matches case-sensitively on POSIX and skipped `.MD` pages.
    markdown = (path for path in directory.rglob("*") if path.suffix.lower() == ".md")
    for path in sorted(markdown):
        if between is not None:
            between()
        row = _read_identity(vault_root, path)
        if row is not None:
            entries[row[0]] = row
    return list(entries.values())


def scan_page_ids(vault_root: Path) -> tuple[tuple[str, str | None], ...]:
    """The path of every page the reference scan reads, with its well-formed id or None."""
    return tuple(
        (path, exomem_id if status == "valid" else None)
        for path, exomem_id, _raw, _hash, status in _scan_pages(vault_root)
    )


def scan_reference_owners(vault_root: Path, directory: Path) -> tuple[tuple[str, str], ...]:
    """The `(path, id)` of every page under `directory` that holds a well-formed id.

    Reads a directory with the reference scan's own membership rule, so a table
    built from it resolves a reference as the scan does. The identity projection
    uses it for the managed root directories its census prunes and the scan reads.
    """
    return tuple(
        (path, exomem_id)
        for path, exomem_id, _raw, _hash, status in _scan_directory(vault_root, directory)
        if status == "valid" and exomem_id is not None
    )


def read_reference_owner(vault_root: Path, path: Path) -> str | None:
    """The well-formed id the reference scan reads from one page, else None.

    None covers a page the scan does not read, an unreadable page, a missing
    page and a missing or malformed id, because the scan maps each to no owner.
    """
    row = _read_identity(vault_root, path)
    return row[1] if row is not None and row[4] == "valid" else None


def reference_owner_from_bytes(vault_root: Path, rel: str, raw: bytes | None) -> str | None:
    """``read_reference_owner`` for a page's bytes, such as a stored page's, instead of its file.

    ``raw`` is None for a page that does not exist.
    """
    row = None if raw is None else identity_row(vault_root, rel, raw)
    return row[1] if row is not None and row[4] == "valid" else None
