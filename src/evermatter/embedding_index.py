"""Text embedding vector sidecar store.

This module owns the `.embeddings.sqlite` lifecycle: chunk vectors, matrix
caching, and sqlite-vec fallback behavior. Model loading and encoding stay in
`embeddings.py`; this file is storage only.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import sqlite3
import sys
import threading
import time
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from concurrent.futures import Future
from concurrent.futures import wait as wait_for_futures
from itertools import chain
from operator import itemgetter
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn, cast

import numpy as np

from . import (
    call_spans,
    cloud_cell,
    foreground_activity,
    foreground_priority,
    index_paths,
    passage_matrix,
    passage_terms,
    recall_space,
    request_budget,
    reserved_paths,
    semantic_index,
    sidecar_store,
    vecstore,
)
from .cli_ops import OpError
from .vector_index_common import vec_gate

if TYPE_CHECKING:
    from .vault_store.read import SidecarCut
    from .vault_store.vectors import Withheld

log = logging.getLogger(__name__)

_TRANSCRIPT_LAYOUT_PREFIX = "transcript-layout:"
_TRANSCRIPT_LAYOUT_VERSION = 1
_FILE_MTIMES = "SELECT file_path, MAX(file_mtime) AS file_mtime FROM chunks GROUP BY file_path"
#: Per picture page, the picture-terms version its chunks were cut with. No trigger deletes it: the
#: upsert that replaces a page's chunks rewrites or drops it in the same transaction.
_PICTURE_TERMS_PREFIX = "picture-terms:"
#: The stored-state token of a path with no rows, coverage record or change-log entry.
EMPTY_STORED_STATE = (None, None, (), (), None)


def _stored_states_on(
    conn: sqlite3.Connection, rel_paths: Iterable[str]
) -> dict[str, Hashable]:
    """Each path's stored-state token, read from this connection's current transaction."""
    states: dict[str, Hashable] = {}
    for rel_path in sorted({path for path in rel_paths if path}):
        chunk_generation = conn.execute(
            f"SELECT generation FROM {CHUNK_PATH_LOG.table} WHERE file_path = ?",
            (rel_path,),
        ).fetchone()
        unit_generation = conn.execute(
            f"SELECT generation FROM {UNIT_PATH_LOG.table} WHERE file_path = ?",
            (rel_path,),
        ).fetchone()
        chunk_mtimes = tuple(
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT file_mtime FROM chunks WHERE file_path = ? ORDER BY file_mtime",
                (rel_path,),
            )
        )
        unit_states = tuple(
            (row[0], row[1])
            for row in conn.execute(
                "SELECT DISTINCT file_mtime, parent_source_hash FROM semantic_unit_vectors "
                "WHERE parent_path = ? ORDER BY file_mtime, parent_source_hash",
                (rel_path,),
            )
        )
        coverage = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (COVERAGE_PREFIX + rel_path,),
        ).fetchone()
        token = (
            None if chunk_generation is None else chunk_generation[0],
            None if unit_generation is None else unit_generation[0],
            chunk_mtimes,
            unit_states,
            None if coverage is None else coverage[0],
        )
        if token != EMPTY_STORED_STATE:
            states[rel_path] = token
    return states



def _remember_transcript_layout(conn: sqlite3.Connection, paths: AbstractSet[str]) -> None:
    if not paths:
        return
    # A full replacement writes chunk zero, including in versions that share the five-column table.
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS transcript_layout_{event.lower()} AFTER {event} ON chunks "
            f"WHEN {row}.chunk_idx = 0 BEGIN "
            f"DELETE FROM meta WHERE key = '{_TRANSCRIPT_LAYOUT_PREFIX}' || {row}.file_path; END"
        )
    conn.executemany(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        ((_TRANSCRIPT_LAYOUT_PREFIX + path, _TRANSCRIPT_LAYOUT_VERSION) for path in paths),
    )


def _record_picture_terms(
    conn: sqlite3.Connection, replaced: Iterable[tuple[str, bool]], versions: Mapping[str, int]
) -> None:
    """Record the picture-terms version of each replaced page that `versions` names and has chunks; drop the rest."""
    kept, dropped = [], []
    for path, has_chunks in replaced:
        if has_chunks and path in versions:
            kept.append((_PICTURE_TERMS_PREFIX + path, int(versions[path])))
        else:
            dropped.append((_PICTURE_TERMS_PREFIX + path,))
    conn.executemany("DELETE FROM meta WHERE key = ?", dropped)
    conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", kept)


def ordered_chunk_digest(chunks: Iterable[str]) -> str:
    """Hash ordered, length-framed UTF-8 text without retaining another text copy."""
    digest = hashlib.sha256()
    for text in chunks:
        data = text.encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


class ChunkReceipt(NamedTuple):
    digest: str
    count: int
    identity: recall_space.SpaceIdentity
    token: tuple[int, int, int, int]



def _sqlite_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
    with reserved_paths._subsystem_authority_scope("embedding_index"):
        return _sqlite_connect_owned(database, *args, **kwargs)


def _sqlite_connect_owned(
    database: Any, *args: Any, **kwargs: Any
) -> sqlite3.Connection:
    return sqlite3.connect(database, *args, **kwargs)

#: The width of the legacy English space, kept for callers that name it. A
#: sidecar's own width is `EmbeddingIndex.dim`, read from its vector-space record.
VECTOR_DIM = recall_space.LEGACY_DIM
#: 4: rows are selection-free structural occurrences, and each parent's
#: coverage record lives in `meta`. An older table is dropped, not migrated.
SEMANTIC_UNIT_SCHEMA_VERSION = 4
#: `meta` key prefix of one parent's neutral structural coverage record. A storage
#: key format this sidecar alone writes and reads; it decides no meaning.
COVERAGE_PREFIX = "occurrence_coverage:"
#: The first key past the prefix's range, so a range scan uses the key index.
_COVERAGE_END = COVERAGE_PREFIX[:-1] + chr(ord(COVERAGE_PREFIX[-1]) + 1)
#: The generation `semantic_unit_parent_states` reports for an absent record. A
#: sentinel, not a vocabulary value: no parse produces it.
MISSING_COVERAGE = "missing-coverage"
#: The occurrence columns, in table order, before `vector` and `file_mtime`. The
#: table's own schema, named once for every reader and writer of its rows.
OCCURRENCE_COLUMNS = (  # nosemgrep: ep-word-set -- The table's own column names.
    "unit_key", "record_type", "parent_path", "parent_ref", "parent_generation",
    "parent_source_hash", "parser_version", "form", "content", "unit_source_hash",
    "source_order",
)
_CONTENT_COLUMN = OCCURRENCE_COLUMNS.index("content")
#: The counter every unit write bumps inside its own transaction.
SEMANTIC_UNIT_GENERATION = "semantic_unit_generation"
#: The tables holding this sidecar's vectors; the first row read for a legacy width.
_VECTOR_TABLES = ("chunks", "semantic_unit_vectors")
#: The `meta` keys of a store-mode vault's change cursor: the store revision and the audit `seq` of
#: the last audit row whose pages this sidecar has caught up with (see `vault_store.vectors`).
STORE_CURSOR_REVISION = "store_revision_seen"
STORE_CURSOR_SEQ = "store_audit_seq_seen"
#: Beside the cursor: the picture-terms version that the cursor's picture stamps were cut with.
STORE_PICTURE_TERMS = "store_picture_terms_seen"
#: The attempts count of a parked stamp. The stamp table is never migrated (an older binary shares
#: it), so a parked page is an owed page with this count rather than a new column. Raise it by one when
#: the preparation bound admits more pages: a page parked under any lower count then takes its turn
#: like a page that never failed, without a change to it, and counts from one when it fails again.
#: File mode does the same through `semantic_drain.preparation_policy`, which contains this count.
#: A build with a lower count skips every count from its own up, so nothing is tried twice after a
#: rollback, and a page that it parks is tried once more when the update returns.
PARKED_ATTEMPTS = (1 << 30) + 2
#: The lowest count that a build parked with. No page fails that often.
_FIRST_PARKED_ATTEMPTS = 1 << 30
#: Joins a page's byte hash to the picture-terms version in a picture page's stamp (`stamp_basis`).
_BASIS_SEPARATOR = "+picture-terms-"
#: Paths per `IN (...)` read of the stamp table, under SQLite's bound-parameter limit.
_STAMP_QUERY_PATHS = 500


class StoreStamp(NamedTuple):
    """Which store bytes one page's rows were computed from, written in the rows' own transaction.

    ``owed`` marks a page whose attempt failed on exactly those bytes: its rows, kept only so a
    retry can reuse their vectors, do not match the store, and no reader may serve them.
    ``parked`` marks an owed page whose bytes can never be indexed: it stays owed, so readers and
    the inventory see the failure, but the retry turn skips it until its bytes or `PARKED_ATTEMPTS` change.
    """

    sha256: str
    revision: int
    owed: bool = False
    parked: bool = False

    @property
    def bytes_hash(self) -> str:
        """The hash of the store bytes alone, without a picture page's picture-terms version."""
        return self.sha256.partition(_BASIS_SEPARATOR)[0]


def stamp_basis(sha256: str, picture_terms: int | None) -> str:
    """What a stamp records for rows computed from bytes hashing to `sha256`.

    A picture page's chunks also carry its picture terms, so its stamp adds the version they were
    cut with: rows cut with other terms then no longer prove the page.
    """
    return sha256 if picture_terms is None else f"{sha256}{_BASIS_SEPARATOR}{picture_terms}"


class StoreOpening(NamedTuple):
    """The passage that stands for a page until its full pass: the page's title and its first words."""

    path: str
    #: What a stamp of the page would record (`stamp_basis`) for the bytes that the passage was cut from.
    basis: str
    text: str
    vector: np.ndarray


#: The file time in an opening's row. No page has it, so each reader that compares file times goes on seeing a page
#: that is not indexed, also in an earlier release.
_OPENING_MTIME = 0.0


class StoreRecord:
    """The store-mode record of one sidecar, read in one open transaction (see `store_record`)."""

    def __init__(self, conn: sqlite3.Connection | None) -> None:
        self._conn = conn
        # A sidecar gets its stamp table with its first stamp: before that it holds none.
        self._stamped = conn is not None and _has_table(conn, "store_page_vectors")
        # The same for the first opening.
        self._opened = conn is not None and _has_table(conn, "store_page_openings")

    def instance(self) -> int:
        """Which sidecar this is: one that another build or a restore put in its place has another number."""
        return 0 if self._conn is None else sidecar_store.read_meta_token(self._conn)[2]

    def openings(self, paths: Iterable[str] | None = None) -> dict[str, str]:
        """The basis of each page, or of each of `paths`, whose only row is its opening (`EmbeddingIndex.write_openings`)."""
        if self._conn is None or not self._opened:
            return {}
        if paths is None:
            return dict(self._conn.execute("SELECT path, basis FROM store_page_openings"))
        return dict(self._conn.execute(
            "SELECT path, basis FROM store_page_openings WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(set(paths))),)))

    def untouched(self, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that this sidecar knows nothing of: no stamp, no row and no opening."""
        wanted = set(paths)
        if self._conn is None:
            return wanted
        # The tables and the column that names each row's page are fixed by this schema.
        tables = [("chunks", "file_path"), ("semantic_unit_vectors", "parent_path")]
        tables += [("store_page_vectors", "file_path")] if self._stamped else []
        tables += [("store_page_openings", "path")] if self._opened else []
        listed = json.dumps(sorted(wanted))
        for table, column in tables:
            wanted.difference_update(
                path for (path,) in self._conn.execute(
                    f"SELECT {column} FROM {table} WHERE {column} IN (SELECT value FROM json_each(?))", (listed,)
                )
            )
        return wanted

    def cursor(self) -> tuple[int, int] | None:
        if self._conn is None:
            return None
        found = dict(
            self._conn.execute(
                "SELECT key, value FROM meta WHERE key IN (?, ?)",
                (STORE_CURSOR_REVISION, STORE_CURSOR_SEQ),
            ).fetchall()
        )
        if STORE_CURSOR_REVISION in found and STORE_CURSOR_SEQ in found:
            return int(found[STORE_CURSOR_REVISION]), int(found[STORE_CURSOR_SEQ])
        return None

    def picture_terms(self) -> int | None:
        """The picture-terms version recorded beside the cursor; None when none is."""
        if self._conn is None:
            return None
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (STORE_PICTURE_TERMS,)).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def stamps(
        self, paths: Iterable[str] | None = None, *, with_owed: bool = False
    ) -> dict[str, StoreStamp]:
        if self._conn is None or not self._stamped:
            return {}
        columns = "SELECT file_path, sha256, revision, owed FROM store_page_vectors"
        if paths is None:
            rows = self._conn.execute(columns).fetchall()
        else:
            rows = self._conn.execute(f"{columns} WHERE owed = 1").fetchall() if with_owed else []
            wanted = sorted(set(paths))
            for start in range(0, len(wanted), _STAMP_QUERY_PATHS):
                batch = wanted[start : start + _STAMP_QUERY_PATHS]
                marks = ", ".join("?" for _ in batch)
                rows += self._conn.execute(
                    f"{columns} WHERE file_path IN ({marks})", batch
                ).fetchall()
        return {path: StoreStamp(sha, revision, bool(owed)) for path, sha, revision, owed in rows}

    def owed_paths(self, limit: int) -> list[str]:
        """The owed pages to try next, least tried first, and first those that an earlier build parked."""
        if self._conn is None or not self._stamped:
            return []
        return [
            path
            for (path,) in self._conn.execute(
                "SELECT file_path FROM store_page_vectors WHERE owed = 1 AND attempts < ? "
                "ORDER BY CASE WHEN attempts >= ? THEN 0 ELSE attempts END, file_path LIMIT ?",
                (PARKED_ATTEMPTS, _FIRST_PARKED_ATTEMPTS, limit),
            )
        ]

    def failed_bytes(self, attempts: int) -> dict[str, str]:
        """The owed pages that failed at least `attempts` times on the same bytes, each with the basis that failed."""
        if self._conn is None or not self._stamped:
            return {}
        return dict(self._conn.execute(
            "SELECT file_path, sha256 FROM store_page_vectors WHERE owed = 1 AND attempts >= ?", (attempts,),
        ))

    def outdated_pages(
        self, parser_version: int, after: str, records: int
    ) -> tuple[list[tuple[str, str]], str | None]:
        """The proven pages whose rows another parser version cut, among the next coverage records.

        Reads `records` records past `after`, in path order. Returns `(path, stamped basis)` for each
        such page, and the last path read, or None at the end of the records. An unreadable record
        counts as another version; a page that is owed or not stamped is the drain's other work.
        """
        if self._conn is None or not self._stamped:
            return [], None
        skip = len(COVERAGE_PREFIX) + 1
        rows = self._conn.execute(
            "SELECT substr(span.key, ?), s.sha256, span.version IS NOT ? FROM ("
            "SELECT key, CASE WHEN json_valid(value) THEN json_extract(value, '$.parser_version') END "
            "AS version FROM meta WHERE key > ? AND key < ? ORDER BY key LIMIT ?) span "
            "LEFT JOIN store_page_vectors s ON s.file_path = substr(span.key, ?) AND s.owed = 0 "
            "ORDER BY span.key",
            (skip, parser_version, COVERAGE_PREFIX + after, _COVERAGE_END, records, skip),
        ).fetchall()
        found = [(path, basis) for path, basis, outdated in rows if outdated and basis is not None]
        return found, rows[-1][0] if len(rows) == records else None

    def row_paths(self) -> set[str]:
        if self._conn is None:
            return set()
        found = set(indexed_parent_paths(self._conn))
        found.update(
            path for (path,) in self._conn.execute("SELECT parent_path FROM semantic_unit_vectors")
        )
        if self._stamped:
            found.update(
                path for (path,) in self._conn.execute("SELECT file_path FROM store_page_vectors")
            )
        return found


# Per-path change log for the read-side bounded catch-up (see sidecar_store's
# "bounded catch-up" note). The table records the generation at which each
# `chunks.file_path` was last mutated; the two meta keys bound the contiguous run
# of generations that log fully covers, so a bump from any writer that does not
# maintain it — an older generation-AWARE binary sharing this vault, a manual
# repair, a future in-tree writer — forces the full reload instead of reading as
# "this write changed nothing".
CHUNK_PATH_LOG = sidecar_store.PathChangeLog(
    "chunk_path_log", "chunk_path_log_from", "chunk_path_log_upto"
)
# The same log for the semantic-unit matrix, keyed on the unit generation: it
# names the parents whose unit rows each unit write changed. Every bump of
# SEMANTIC_UNIT_GENERATION goes through its helpers, so a bump that logs no
# parent (an older binary, a manual repair) forces the full reload.
UNIT_PATH_LOG = sidecar_store.PathChangeLog(
    "unit_path_log", "unit_path_log_from", "unit_path_log_upto", SEMANTIC_UNIT_GENERATION
)

# Catch-up bounds. PATHS is the real cost knob, not generations: one bump can
# retire a whole batch of paths (a purge) and many bumps can rewrite one path
# (repeated upserts), so the changed-path count — not the generation delta — is
# what the splice actually pays for. Per path it costs one `file_block` bisection
# plus that path's rows; the whole delta then costs ONE concatenate.
# A full reload instead fetches and re-materializes every vector blob (a ~3 KB
# BLOB per row against a bare string compare per key), so the per-path unit is
# more than an order of magnitude cheaper than the per-row unit it replaces. 32
# is set an order of magnitude below where those two could plausibly meet, and
# comfortably above the 1-11 path deltas seen in production; it is a safety bound
# on a fallback, not a tuned break-even, and the fallback is always correct.
# GENERATIONS is only a cheap pre-filter: a cache that far behind belongs to an
# idle process rejoining a busy vault, where one clean reload is the simpler
# answer.
CATCHUP_MAX_PATHS = 32
# Unit vectors move in bounded blocks of their own, so their parent bound is its own to tune.
UNIT_CATCHUP_MAX_PATHS = 32
# No bound, for the catch-up that ends a full load: its only alternative is to read every row a second time.
CATCHUP_UNBOUNDED = 1 << 62
CATCHUP_MAX_GENERATIONS = 64
# Rounds in which the background catch-up carries the matrix over the writes
# that committed during the previous round. A round reads only the changed
# paths, so a few rounds outpace a steady write stream.
CATCHUP_MAX_ROUNDS = 8
# After a background corpus-matrix load fails, a managed recall reports the
# dense lane failed, not warming, and starts no load for this long. A load that
# fails late has read the whole corpus, so retrying on every recall would repeat
# that read; the wait starts short, so a transient failure (a busy lock) costs
# seconds of dense recall, and doubles with each consecutive failure up to 64x.
MATRIX_LOAD_RETRY_SECONDS = 5.0
# Rows the background load copies between two yields to a request in flight. Measured
# at 3.5 ms (dim 384) to 8.6 ms (dim 768), well inside a progress turn
# (`foreground_priority.MAX_BULK_WORK_SECONDS`), so a request waits one short copy.
MATRIX_LOAD_YIELD_ROWS = 512

# --------------------------------------------------------------- generation meta
#
# The matrix caches key on an in-band WRITE GENERATION, not the sidecar file's
# mtime. The sidecars are WAL sqlite: a commit does NOT move the main file's
# mtime — a CHECKPOINT does, and under concurrent connections the checkpoint
# fires whenever the last connection (often a pure reader) closes, at a moment no
# writer runs. So mtime-keyed invalidation BOTH spuriously misses (a checkpoint
# with no content change) AND goes stale (an uncheckpointed commit leaves the
# mtime unmoved). A `meta(key, value)` row bumped inside each write's own
# transaction changes iff the content did. Third occurrence of this class in the
# repo; precedent + rationale: lexstore.cache_token.
#
# One-way legacy fallback: once a sidecar's generation reaches >= 1, the cache
# trusts (epoch, generation, instance) EXCLUSIVELY and stops checking mtime. A
# write from a PRE-generation binary (one that predates this whole mechanism)
# past that point is invisible to invalidation — old and new binaries writing
# the SAME sidecar concurrently is unsupported. Fine for this single-user,
# single-machine-per-sidecar deployment; would need re-litigating for multi-writer.


class _EmbCache(NamedTuple):
    """EmbeddingIndex's in-memory matrix cache. `(epoch, generation, instance)` is
    the write token (F1-F3); `mtime` is retained only for the gen==0 legacy
    fallback. `metadata[i] = (file_path, chunk_idx)`; `matrix[i]` = its vector."""

    epoch: int
    generation: int
    instance: int
    mtime: float
    recall_policy_identity: tuple[str, str]
    metadata: list[tuple[str, int]]
    matrix: np.ndarray
    space: recall_space.SpaceIdentity | None = None
    #: Set only on the request-local view of a matrix that lags the sidecar,
    #: never on the stored cache: the paths whose rows changed after this
    #: matrix's generation. None means the matrix is the current publication.
    stale_paths: frozenset[str] | None = None
    passage_admitted: bool = False
    #: UTF-8 bytes of every row's path. Kept only for a passage-admitted matrix, whose catch-up charges the
    #: admission budget for it and carries the figure forward, so the budget needs no pass over the table.
    path_bytes: int = 0


class PageScorer:
    """Pages scored against one resident matrix: the rows it vouches for a page, and each page's best chunk score.

    A page withheld by the store or changed since the matrix (a lagging view's `stale_paths`) has no rows here,
    and nor has a page that a filtering caller's page cut leaves out (D9).
    `token` names everything a score read from this scorer depends on, so a result kept under it stays correct.
    It names the withheld pages by a digest: a cache keyed on it keeps no copy of a set that a store census can
    make large. `metadata` is sorted by file_path, so each page's rows are one block that bisection finds.
    """

    def __init__(self, resident: _EmbCache, withheld: frozenset[str], cut: SidecarCut | None = None) -> None:
        self._resident = resident
        self._skip = withheld | (resident.stale_paths or frozenset())
        self._withheld = withheld
        self._cut = cut

    @functools.cached_property
    def token(self) -> tuple:
        # Computed on first use: profile selection builds a scorer and never reads its token.
        digest = hashlib.blake2b(digest_size=16)
        for path in sorted(self._withheld):
            digest.update(path.encode() + b"\0")  # NUL frames each path; a vault path cannot contain NUL
        resident = self._resident
        cut = None if self._cut is None else self._cut.key
        return (resident.epoch, resident.generation, resident.instance, resident.stale_paths, digest.digest(), cut)

    @property
    def resident(self) -> _EmbCache:
        return self._resident

    def _span(self, path: str) -> tuple[int, int] | None:
        """The page's rows in the path-sorted matrix, found by bisection; None when it has none it may score."""
        if path in self._skip or (self._cut is not None and not self._cut.keeps(path)):
            return None
        metadata = self._resident.metadata
        low = bisect_left(metadata, path, key=itemgetter(0))
        high = bisect_right(metadata, path, key=itemgetter(0))
        return (low, high) if low < high else None

    def rows(self, path: str) -> np.ndarray | None:
        span = self._span(path)
        return None if span is None else self._resident.matrix[span[0]:span[1]]

    def best_rows(self, query_vec: np.ndarray, paths: Iterable[str]) -> dict[str, tuple[float, int, int]]:
        """Each scored page's best row: `(score, chunk_idx, rows)`, where `rows` counts the page's scored rows."""
        query = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        best: dict[str, tuple[float, int, int]] = {}
        for path in set(paths):
            if (span := self._span(path)) is not None:
                scores = self._resident.matrix[span[0]:span[1]] @ query
                at = int(scores.argmax())
                best[path] = (float(scores[at]), int(self._resident.metadata[span[0] + at][1]), span[1] - span[0])
        return best

    def best_refs(
        self, query_vec: np.ndarray, paths: Iterable[str], proof: ChunkProof,
    ) -> dict[str, tuple[float, ChunkRef, int]]:
        """`best_rows` with each best row as a `ChunkRef` under `proof`, the matrix snapshot that scored it."""
        return {
            path: (score, ChunkRef(proof, path, chunk), rows)
            for path, (score, chunk, rows) in self.best_rows(query_vec, paths).items()
        }

    def best_scores(self, query_vec: np.ndarray, paths: Iterable[str]) -> dict[str, float]:
        query = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        best: dict[str, float] = {}
        for path in set(paths):
            block = self.rows(path)
            if block is not None:
                best[path] = float((block @ query).max())
        return best


class ChunkProof(NamedTuple):
    """The actual vector snapshot that supplied a selected chunk's score."""

    index: EmbeddingIndex
    token: tuple[int, int, int]
    space: recall_space.SpaceIdentity | None


class ChunkRef(NamedTuple):
    """A request-local passage reference; it owns no connection or matrix."""

    proof: ChunkProof
    path: str
    chunk: int


class ChunkSelection(NamedTuple):
    """Passage hits and the scoring backend that actually supplied them.

    `lexical` holds the lexical hits of a fused selection, read in the same snapshot as the
    dense hits, or None when the selection asked for none or the terms do not cover it.
    """

    hits: list[tuple[str, int, str | ChunkRef, float]]
    scoring_mode: str
    lexical: list[tuple[str, int, ChunkRef, float]] | None = None


def _cache_covers_publication(
    cached: _EmbCache | None, token: tuple[int, ...] | None,
    identity: recall_space.SpaceIdentity | None,
) -> bool:
    """A failed token probe must not serve rows from an obsolete publication."""
    # The first producer or a refined fingerprint can change space without a
    # chunk generation bump. Retire that cache through the existing reload path.
    if cached is None or cached.space != identity:
        return False
    if token is None:
        return True
    # Semantic-unit generation does not change the chunk matrix.
    epoch, generation, instance = token[:3]
    return cached.instance == instance and (
        cached.epoch, cached.generation
    ) >= (epoch, generation)


class _MaskCache(NamedTuple):
    """One memoized eligibility row mask for `search`'s allowed-paths filter.

    `metadata` is held by STRONG reference and matched with `is`, NOT by the
    write token `all_vectors()` keys on — deliberately the stronger of the two
    invariants. Every producer of the matrix cache is copy-on-write
    (`_load_all_rows`, `_splice_path_blocks` under `_patch_cache` /
    `_catch_up_cache`, and `_purge_cache_paths` all build fresh containers), so
    a different row set is ALWAYS a different list object; the converse does not
    hold, because an equal `(epoch, generation, instance)` triple still falls
    back to mtime on gen==0 legacy sidecars, where mtime both spuriously misses
    and goes stale (see the generation-meta note). Reading the token separately
    would also race: another thread may swap `self._cache` between
    `all_vectors()` returning and the token being read, keying a mask against a
    generation its rows never came from. Holding the reference additionally
    stops the list being freed and its `id()` reused by an unrelated one, so a
    mask can never outlive the matrix it was computed against.

    `allowed_paths` is matched by CONTENT (a frozenset), never by identity: the
    set belongs to the caller, which may mutate it in place between two queries
    at the same scope, and a stale mask would return rows the caller excluded —
    far worse than the slowness this cache exists to remove. `frozenset(x)`
    returns `x` itself when it is already a frozenset, so an immutable caller
    pays nothing for that safety.
    """

    metadata: list[tuple[str, int]]
    allowed_paths: frozenset[str]
    mask: np.ndarray
    eligible: int


class _CutMaskCache(NamedTuple):
    """One memoized row mask of a filtering caller's page cut (`EmbeddingIndex._cut_mask`).

    Matched like `_MaskCache`: the metadata list by identity, and the cut by `SidecarCut.key`, which names the cut's
    content and the revision whose pages it withholds, never the caller.
    """

    metadata: list[tuple[str, int]]
    key: tuple[str, int]
    mask: np.ndarray


def _splice_path_blocks(
    metadata: list[tuple[str, int]],
    matrix: np.ndarray,
    replacements: dict[str, tuple[list[tuple[str, int]], np.ndarray | None]],
) -> tuple[list[tuple[str, int]], np.ndarray]:
    """Replace whole per-path row blocks in a `(metadata, matrix)` pair.

    THE splice: the write-side single-path patch and the read-side bounded
    catch-up both go through here, so there is exactly one implementation of
    "swap a file's contiguous block for its current rows, keeping the pair sorted
    by file_path and the two halves the same length".

    `metadata` is sorted by file_path (both producers keep it that way), so
    `sidecar_store.file_block` locates each path's block — or, for a path with no
    rows yet, its insertion point — by bisection, in O(log rows) per path. The
    replacements are processed in sorted order and `cursor` only ever moves
    forward, so blocks that go backwards mean the caller handed in unsorted
    metadata and raise rather than silently scrambling the matrix. An empty
    replacement (`new_vecs` None or zero rows) deletes the block.

    What stays O(rows) is the copy: the metadata slices and the concatenated
    matrix are fresh because a reader may hold the old pair. Both copy in C, and
    NumPy's copy does not hold the interpreter lock; no Python loop runs over
    the rows.

    Copy-on-write: builds fresh containers and never mutates the arrays a
    concurrent reader may be holding. Raises ValueError on any inconsistency;
    both callers treat that as "drop the cache and take the full reload".
    """
    out_meta: list[tuple[str, int]] = []
    parts: list[np.ndarray] = []
    cursor = 0
    for path in sorted(replacements):
        lo, hi = sidecar_store.file_block(metadata, path, key=itemgetter(0))
        if lo < cursor:
            raise ValueError(
                f"unsorted matrix metadata at {path}: block starts at {lo}, "
                f"behind cursor {cursor}"
            )
        out_meta.extend(metadata[cursor:lo])
        parts.append(matrix[cursor:lo])
        new_meta, new_vecs = replacements[path]
        out_meta.extend(new_meta)
        if new_vecs is not None and new_vecs.shape[0]:
            parts.append(new_vecs)
        cursor = hi
    out_meta.extend(metadata[cursor:])
    parts.append(matrix[cursor:])
    parts = [p for p in parts if p.shape[0]]
    new_matrix = (
        np.concatenate(parts, axis=0)
        if parts
        else np.zeros((0, matrix.shape[1]), dtype=np.float32)
    )
    if len(out_meta) != new_matrix.shape[0]:
        raise ValueError(
            f"splice invariant broken for {sorted(replacements)}: "
            f"{len(out_meta)} meta rows vs {new_matrix.shape[0]} vectors"
        )
    return out_meta, new_matrix


class SemanticUnitVectorHit(NamedTuple):
    """One current semantic-unit vector candidate with its raw cosine."""

    unit_ref: str
    parent_path: str
    parent_generation: str
    parent_source_hash: str
    parser_version: int
    cosine: float
    #: The authored state that the vector stands for, by `semantic_units.fingerprint_semantic_unit`.
    fingerprint: str | None = None


class SemanticUnitVectorRow(NamedTuple):
    """One stored occurrence vector as the corpus-level read returns it.

    `parent_generation` travels with the geometry on purpose: a consumer that
    reads these vectors against a NEWER parse of the same page would be reading
    deleted text, and an occurrence key alone cannot detect that.
    """

    unit_key: str
    source_order: int
    vector: np.ndarray
    parent_generation: str


class _UnitBlock(NamedTuple):
    """Unit vectors with the stamps a hit carries and validation reads.

    `rows[i] = (unit_key, parent_path, parent_generation, parent_source_hash,
    parser_version)` and `matrix[i]` is its vector. `parent_of[i]` indexes
    `parents`, the block's distinct parent paths, so an allowed-parents filter
    costs one membership test per parent rather than one per unit. Unit content,
    form, category and kind are never held.
    """

    rows: list[tuple[str, str, str, str, int]]
    parents: list[str]
    parent_of: np.ndarray
    matrix: np.ndarray


class _UnitCache(NamedTuple):
    """Neutral resident vectors and compact proof at an exact snapshot token.

    Every unit write moves `generation`; a chunk-only write leaves it alone.
    `width` binds the matrix to its loaded vector space. No selected meaning
    or continuing admission authority lives here.
    """

    epoch: int
    generation: int
    instance: int
    width: int
    blocks: tuple[_UnitBlock, ...]
    coverage: dict[str, tuple[str, int]]
    unproved: frozenset[str]

    @property
    def row_count(self) -> int:
        return sum(len(block.rows) for block in self.blocks)


#: The stage that a request's budget names when its deadline stops the statement vector lane.
UNIT_LANE = "vector"


def _seconds_left() -> float | None:
    """How long this search may still wait, or None without a request budget."""
    budget = request_budget.current()
    return None if budget is None else budget.remaining()


def _unit_cache_at(cached: _UnitCache, token: tuple[int, int, int, int], width: int) -> bool:
    """Whether `cached` is the matrix of the snapshot that holds `token`."""
    epoch, _chunk_generation, instance, generation = token
    return (cached.epoch, cached.generation, cached.instance, cached.width) == (epoch, generation, instance, width)


_UNIT_COLUMNS = (
    "unit_key, parent_path, parent_generation, parent_source_hash, parser_version, vector"
)


def _catchup_delta(
    conn: sqlite3.Connection, log: sidecar_store.PathChangeLog, cached, epoch: int, generation: int,
    instance: int, *, max_paths: int, max_generations: int | None = None,
) -> list[str] | None:
    """`sidecar_store.catchup_paths` under the one generation bound, which chunk and unit deltas share."""
    return sidecar_store.catchup_paths(
        conn, log, cached, epoch, generation, instance,
        max_generations=CATCHUP_MAX_GENERATIONS if max_generations is None else max_generations, max_paths=max_paths,
    )


def _unit_block(rows: Iterable[tuple], count: int, width: int) -> _UnitBlock:
    """Read at most `count` unit rows of `width`-wide vectors; skip other widths."""
    matrix = np.empty((count, width), dtype=np.float32)
    parent_of = np.empty(count, dtype=np.int32)
    kept: list[tuple[str, str, str, str, int]] = []
    parents: list[str] = []
    slots: dict[str, int] = {}
    # Share repeated strings within this load only: sys.intern never frees on 3.12.
    shared: dict[str, str] = {}
    for unit_key, parent_path, generation, source_hash, parser_version, blob in rows:
        if not isinstance(blob, bytes) or len(blob) != width * 4:
            continue
        try:
            version = int(parser_version)
        except (TypeError, ValueError):
            continue
        if len(kept) == count:
            raise ValueError("semantic-unit row count differs from snapshot")
        path = str(parent_path)
        slot = slots.get(path)
        if slot is None:
            slot = slots[path] = len(parents)
            parents.append(path)
        matrix[len(kept)] = np.frombuffer(blob, dtype=np.float32)
        parent_of[len(kept)] = slot
        generation, source_hash = str(generation), str(source_hash)
        kept.append(
            (
                str(unit_key),
                parents[slot],
                shared.setdefault(generation, generation),
                shared.setdefault(source_hash, source_hash),
                version,
            )
        )
    size = len(kept)
    if size < count:
        matrix, parent_of = matrix[:size].copy(), parent_of[:size].copy()
    return _UnitBlock(kept, parents, parent_of, matrix)


def _splice_unit_block(block: _UnitBlock, replaced: frozenset[str], fresh: _UnitBlock) -> _UnitBlock:
    """`block` without the `replaced` parents' rows, then `fresh`'s rows: a full load's block.

    A full load reads by rowid, and an insert takes a rowid above every row present,
    so a rewritten parent's rows come after every untouched parent's, in the order
    `fresh` holds them (rowid order). Untouched rows keep their order, hence their
    parents keep theirs. Copy-on-write: a reader may still hold `block`.
    """
    dropped = np.fromiter(
        (path in replaced for path in block.parents), dtype=bool, count=len(block.parents)
    )
    kept = np.flatnonzero(~dropped[block.parent_of])
    kept_parents = [path for path, drop in zip(block.parents, dropped, strict=True) if not drop]
    new_slot = np.cumsum(~dropped, dtype=np.int32) - 1
    matrix = np.empty((len(kept) + len(fresh.rows), block.matrix.shape[1]), dtype=np.float32)
    np.take(block.matrix, kept, axis=0, out=matrix[: len(kept)], mode="clip")
    matrix[len(kept):] = fresh.matrix
    return _UnitBlock(
        [block.rows[row] for row in kept.tolist()] + fresh.rows,
        kept_parents + fresh.parents,
        np.concatenate((new_slot[block.parent_of[kept]], fresh.parent_of + len(kept_parents)), dtype=np.int32),
        matrix,
    )


def _unit_mask(block: _UnitBlock, admitted: Callable[[str], bool]) -> np.ndarray:
    """Admit each parent before any score can spend a transport slot."""
    mask = np.fromiter(
        (admitted(path) for path in block.parents), dtype=bool, count=len(block.parents)
    )
    return mask[block.parent_of]


def _best_with_ties(scores: np.ndarray, window: int) -> np.ndarray:
    """Positions of the `window` highest scores and of every score tied with the
    lowest of them, so ranking this subset by the full key gives exactly the first
    `window` rows that ranking every row would. NaN ranks below every number."""
    if len(scores) <= window:
        return np.arange(len(scores))
    negated = -scores
    cut = negated[np.argpartition(negated, window - 1)[window - 1]]
    if np.isnan(cut):
        # Fewer than `window` scores are numbers: every row is needed.
        return np.arange(len(scores))
    return np.flatnonzero(negated <= cut)


_UnitRow = tuple[str, str, str, str, int, str | None]


def _unit_rank(candidate: tuple[float, int, _UnitRow]) -> tuple:
    """Best score first, then `unit_ref`: the order the unit lane publishes.

    NaN ranks last. The row's position in the scan breaks a tie on both, which
    makes the order total, so a wider window always starts with a narrower one.
    """
    score, position, row = candidate
    return (score != score, -score, row[0], position)


_MaskedUnits = tuple[_UnitBlock, np.ndarray]


def _score_unit_group(group: tuple[_MaskedUnits, ...], query: np.ndarray):
    """Apply one cutoff across resident blocks so each block cannot fetch its own set of parents."""
    parts = []
    ends = []
    scores = []
    total = 0
    for block, mask in group:
        positions = np.flatnonzero(mask)
        if not len(positions):
            continue
        if len(positions) == len(block.rows):
            values = block.matrix @ query
        else:
            # Admission precedes scoring, without a second admitted corpus matrix.
            values = np.empty(len(positions), dtype=np.float32)
            for first in range(0, len(positions), SEMANTIC_UNIT_READ_BATCH):
                batch = positions[first : first + SEMANTIC_UNIT_READ_BATCH]
                values[first : first + len(batch)] = block.matrix[batch] @ query
        parts.append((block.rows, positions, total))
        scores.append(values)
        total += len(values)
        ends.append(total)

    def row_at(position: int):
        rows, positions, start = parts[bisect_right(ends, position)]
        return rows[int(positions[position - start])]

    if not scores:
        return np.empty(0, dtype=np.float32), row_at
    return (scores[0] if len(scores) == 1 else np.concatenate(scores)), row_at


def _unit_top(
    blocks: Callable[[], Iterable[tuple[_MaskedUnits, ...]]],
    query: np.ndarray,
    window: int,
    raw_window: int,
    parents: semantic_index.AdmittedParents,
    refs: frozenset[str] | None,
) -> tuple[list[tuple[float, _UnitRow]], float, bool]:
    """Bounded selected winners and a score bound on omitted transport rows.

    Every cutoff tie is proposed before selected mapping. Mapping can suppress
    or merge occurrences, so the caller widens until this bound proves its prefix.
    """
    best: dict[str, tuple[float, int, _UnitRow]] = {}
    omitted_bound = -np.inf
    complete = True
    offset = 0
    for group in blocks():
        scores, row_at = _score_unit_group(group, query)
        start, offset = offset, offset + len(scores)
        proposed = _best_with_ties(scores, raw_window)
        if len(proposed) < len(scores):
            complete = False
            omitted_bound = max(omitted_bound, float(scores[proposed].min()))
        for first in range(0, len(proposed), SEMANTIC_UNIT_READ_BATCH):
            batch = proposed[first : first + SEMANTIC_UNIT_READ_BATCH]
            rows = [row_at(int(n)) for n in batch]
            parents.prefetch(row[1] for row in rows)
            for n, (key, path, generation, source_hash, version) in zip(batch, rows, strict=True):
                parent = parents.parent(path)
                if parent is None or (
                    parent.metadata.get("parent_generation"),
                    parent.metadata.get("parent_source_hash"),
                    parent.metadata.get("parser_version"),
                ) != (generation, source_hash, version):
                    continue
                unit = parent.structure.unit(key)
                if (
                    unit is None
                    or not unit.unit_ref
                    or (refs is not None and unit.unit_ref not in refs)
                ):
                    continue
                row = (unit.unit_ref, path, generation, source_hash, version, unit.fingerprint)
                candidate = (float(scores[n]), start + int(n), row)
                previous = best.get(unit.unit_ref)
                if previous is None or _unit_rank(candidate) < _unit_rank(previous):
                    best[unit.unit_ref] = candidate
            # Ties can span the corpus. Keep only a window plus one transport batch.
            best = {item[2][0]: item for item in sorted(best.values(), key=_unit_rank)[:window]}
    ordered = sorted(best.values(), key=_unit_rank)
    return [(score, row) for score, _position, row in ordered], float(omitted_bound), complete


#: Paths per `file_mtimes` read: under SQLite's oldest default bound of 999
#: parameters per statement.
_PATHS_PER_READ = 900


#: Rows per batch in the corpus-level unit-vector read. Bounds the result set a
#: single SELECT materialises; it is not a limit on what the read returns.
SEMANTIC_UNIT_READ_BATCH = 2_000


#: Query rows `EmbeddingIndex.search_many` scores per matrix product. Scoring a
#: whole draft at once holds `queries x rows` float32 scores: 293 MiB for a
#: 1,000-chunk note against 76,000 rows, where one `search` per chunk peaked at
#: a single row. A block of 64 bounds that at one block (~19 MiB at 76,000 rows)
#: and keeps most of the batched speed: for 1,000 chunks against 58,000 rows under
#: a 2-CPU quota, 5.5 s at 17 MiB peak, against 4.5 s at 225 MiB for one product
#: and 100 s for one `search` per chunk.
SEARCH_MANY_BLOCK = 64
_UNSPECIFIED_SPACE = object()


def occurrence_rows(state: semantic_index.SemanticParentIndexState) -> list[tuple]:
    """One parent's occurrence rows, in `OCCURRENCE_COLUMNS` order, without vectors.

    Every occurrence some selected interpretation could emit is encoded once:
    the rich heading body or the compact content, never a selected meaning.
    """
    return [
        (
            occurrence.key, "structural_occurrence", state.path, state.parent_ref,
            state.parent_generation, state.parent_source_hash, state.parser_version,
            occurrence.form, occurrence.content, occurrence.source_hash, source_order,
        )
        for source_order, occurrence in enumerate(state.occurrences)
    ]


def coverage_record(state: semantic_index.SemanticParentIndexState) -> str:
    """The parent's neutral summary plus the occurrence keys its rows must hold.

    It binds parser generation, source hash and format, and lists every
    expected key, so an empty set still proves a parent with no occurrences.
    """
    return json.dumps(
        {
            **semantic_index.structural_metadata(state),
            "occurrences": sorted(occurrence.key for occurrence in state.occurrences),
        },
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def expected_parent_state(
    state: semantic_index.SemanticParentIndexState,
) -> tuple[frozenset[str], frozenset[str]]:
    """What `semantic_unit_parent_states` reports for a current publication of `state`."""
    return (
        frozenset({state.parent_generation}),
        frozenset(occurrence.key for occurrence in state.occurrences),
    )


def stored_picture_terms(conn: sqlite3.Connection, paths: list[str]) -> dict[str, int]:
    """The picture-terms version recorded for each of `paths` that has one."""
    rows = conn.execute(
        "SELECT substr(key, ?), value FROM meta WHERE key IN "
        "(SELECT ? || value FROM json_each(?))",
        (len(_PICTURE_TERMS_PREFIX) + 1, _PICTURE_TERMS_PREFIX, json.dumps(paths, ensure_ascii=False)),
    ).fetchall()
    return {str(path): int(value) for path, value in rows if value is not None}


def stored_parent_states(
    conn: sqlite3.Connection, paths: list[str] | None = None
) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """Stored generations and occurrence keys per parent, from rows and records.

    A parent appears when it has rows or a coverage record. Its generations
    hold every row's and the record's; `MISSING_COVERAGE` stands for an absent
    record. `expected_parent_state` is the value of a current publication.
    """
    rows = conn.execute(
        "SELECT parent_path, parent_generation, unit_key FROM semantic_unit_vectors"
        + ("" if paths is None else " WHERE parent_path IN (SELECT value FROM json_each(?))"),
        () if paths is None else (json.dumps(paths, ensure_ascii=False),),
    ).fetchall()
    grouped: dict[str, tuple[set[str], set[str]]] = {
        path: ({generation}, set()) for path, (generation, _count) in _coverage_index(conn, paths).items()
    }
    for parent_path, generation, unit_key in rows:
        generations, keys = grouped.setdefault(str(parent_path), ({MISSING_COVERAGE}, set()))
        generations.add(str(generation))
        keys.add(str(unit_key))
    return {
        parent_path: (frozenset(generations), frozenset(keys))
        for parent_path, (generations, keys) in grouped.items()
    }


def _write_coverage(conn: sqlite3.Connection, state: semantic_index.SemanticParentIndexState) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        (COVERAGE_PREFIX + state.path, coverage_record(state)),
    )


def _delete_coverage(conn: sqlite3.Connection, paths: list[str] | None = None) -> None:
    if paths is None:
        conn.execute(
            "DELETE FROM meta WHERE key >= ? AND key < ?",
            (COVERAGE_PREFIX, _COVERAGE_END),
        )
        return
    conn.executemany("DELETE FROM meta WHERE key = ?", ((COVERAGE_PREFIX + path,) for path in paths))


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _write_opening_records(conn: sqlite3.Connection, openings: Iterable[StoreOpening]) -> None:
    """Record the openings whose rows this transaction has just written, creating the table on the first.

    Any later insert or delete of a passage row of the page ends its record, so no record describes a row that
    another writer put there. The trigger is in the file, so it also works while an earlier release writes.
    """
    conn.execute("CREATE TABLE IF NOT EXISTS store_page_openings (path TEXT PRIMARY KEY, basis TEXT NOT NULL)")
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS store_page_openings_{event.lower()} AFTER {event} ON chunks BEGIN "
            f"DELETE FROM store_page_openings WHERE path = {row}.file_path; END"
        )
    conn.executemany(
        "INSERT INTO store_page_openings(path, basis) VALUES (?, ?)", ((opening.path, opening.basis) for opening in openings),
    )


def _ensure_store_stamps(conn: sqlite3.Connection) -> None:
    """The stamp table of a store-mode vault's rows, and the triggers that keep each stamp honest.

    A stamp says which store bytes a page's chunk and unit rows were computed from. Any other write
    of those rows (a file-mode upsert, a rebuild, a purge) leaves rows that the stamp no longer
    describes, so each insert or delete on either table turns that page's existing stamp into an
    owed one, which no reader serves; the stamping transaction writes its stamp last. A page that
    has no stamp is not touched. A sidecar gets all of this inside its first stamping transaction,
    so a file-mode vault never has the table, and never pays a lookup per row. The table is created,
    never migrated: an older binary that shares this sidecar keeps working.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS store_page_vectors ("
        "file_path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, revision INTEGER NOT NULL, "
        "owed INTEGER NOT NULL DEFAULT 0 CHECK(owed IN (0, 1)), "
        "attempts INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS store_page_vectors_owed ON store_page_vectors(file_path) "
        "WHERE owed = 1"
    )
    # Both pairs are closed sets that this schema fixes: the two row tables with the column that
    # names each row's page, and the two row events that leave a stamp describing other rows.
    for table, column in (("chunks", "file_path"), ("semantic_unit_vectors", "parent_path")):
        for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS store_page_vectors_{table}_{event.lower()} "
                f"AFTER {event} ON {table} BEGIN "
                f"UPDATE store_page_vectors SET sha256 = '', owed = 1 "
                f"WHERE file_path = {row}.{column}; END"
            )


def _write_store_stamps(conn: sqlite3.Connection, stamps: dict[str, StoreStamp]) -> None:
    """Write the stamps, creating the table on the first.

    An owed stamp counts one more attempt on the same bytes. It starts again at one on new bytes, and
    on bytes that were parked under a lower count. A parked stamp records
    `PARKED_ATTEMPTS`, which the retry turn skips.
    """
    if not stamps:
        return
    _ensure_store_stamps(conn)
    conn.executemany(
        "INSERT INTO store_page_vectors(file_path, sha256, revision, owed, attempts) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(file_path) DO UPDATE SET "
        "sha256 = excluded.sha256, revision = excluded.revision, owed = excluded.owed, "
        "attempts = CASE WHEN excluded.owed = 0 THEN 0 "
        "WHEN excluded.attempts >= ? THEN excluded.attempts "
        "WHEN store_page_vectors.sha256 = excluded.sha256 AND store_page_vectors.attempts < ? "
        "THEN store_page_vectors.attempts + 1 ELSE 1 END",
        (
            (
                path, stamp.sha256, stamp.revision, int(stamp.owed),
                PARKED_ATTEMPTS if stamp.parked else int(stamp.owed),
                PARKED_ATTEMPTS, _FIRST_PARKED_ATTEMPTS,
            )
            for path, stamp in stamps.items()
        ),
    )


def _clear_store_stamps(conn: sqlite3.Connection) -> None:
    """Forget every stamp and the cursor: the drain then compares every stored page again."""
    if _has_table(conn, "store_page_vectors"):
        conn.execute("DELETE FROM store_page_vectors")
    conn.execute(
        "DELETE FROM meta WHERE key IN (?, ?, ?)", (STORE_CURSOR_REVISION, STORE_CURSOR_SEQ, STORE_PICTURE_TERMS)
    )


def indexed_parent_paths(conn: sqlite3.Connection) -> list[str]:
    """Parents this sidecar holds chunks or an occurrence coverage record for."""
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT file_path FROM chunks UNION "
            "SELECT substr(key, ?) FROM meta WHERE key >= ? AND key < ?",
            (len(COVERAGE_PREFIX) + 1, COVERAGE_PREFIX, _COVERAGE_END),
        )
    ]


def _coverage_index(
    conn: sqlite3.Connection, paths: list[str] | None = None
) -> dict[str, tuple[str, int]]:
    """`{path: (record generation, expected occurrence count)}`, parsed by SQLite."""
    select = (
        "SELECT substr(key, ?), json_extract(value, '$.parent_generation'), "
        "json_array_length(value, '$.occurrences') FROM meta "
    )
    if paths is None:
        rows = conn.execute(
            select + "WHERE key >= ? AND key < ? AND json_valid(value)",
            (len(COVERAGE_PREFIX) + 1, COVERAGE_PREFIX, _COVERAGE_END),
        )
    else:
        rows = conn.execute(
            select + "WHERE key IN (SELECT ? || value FROM json_each(?)) AND json_valid(value)",
            (len(COVERAGE_PREFIX) + 1, COVERAGE_PREFIX, json.dumps(paths, ensure_ascii=False)),
        )
    return {
        str(path): (str(generation), int(count))
        for path, generation, count in rows
        if generation is not None and count is not None
    }


def _coverage_records(conn: sqlite3.Connection, paths: list[str]) -> dict[str, dict[str, Any]]:
    """Stored coverage records by parent path; an unreadable record is absent."""
    rows = conn.execute(
        "SELECT key, value FROM meta WHERE key IN (SELECT ? || value FROM json_each(?))",
        (COVERAGE_PREFIX, json.dumps(sorted(paths), ensure_ascii=False)),
    )
    records: dict[str, dict[str, Any]] = {}
    for key, value in rows:
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        if isinstance(record, dict) and isinstance(record.get("occurrences"), list):
            records[str(key)[len(COVERAGE_PREFIX):]] = record
    return records


def _unit_coverage(
    conn: sqlite3.Connection, width: int, paths: list[str] | None = None,
) -> tuple[dict[str, tuple[str, int]], frozenset[str]]:
    """Compact neutral proof of exact occurrence keys, row stamps and usable vectors.

    SQLite checks JSON through its parser and compares both key directions. Counts
    alone cannot detect a substituted occurrence. Full summaries stay on disk.
    `paths` limits the proof to those parents: each parent's verdict reads only its
    own record and rows, so it equals that parent's verdict in the whole read.
    """
    from .semantic_units import STRUCTURAL_FORMAT

    coverage: dict[str, tuple[str, int]] = {}
    unproved: set[str] = set()
    wanted = None if paths is None else json.dumps(paths, ensure_ascii=False)
    records, scope = (
        ("key >= ? AND key < ?", (COVERAGE_PREFIX, _COVERAGE_END))
        if wanted is None
        else ("key IN (SELECT ? || value FROM json_each(?))", (COVERAGE_PREFIX, wanted))
    )
    rows = conn.execute(
        "WITH records AS ("
        "SELECT substr(key, ?) AS path, "
        "CASE WHEN json_valid(value) THEN value ELSE '{}' END AS doc FROM meta "
        f"WHERE {records}) "
        "SELECT path, json_extract(doc, '$.parent_generation'), "
        "json_array_length(doc, '$.occurrences'), "
        "json_extract(doc, '$.structural_complete') = 1 "
        "AND json_extract(doc, '$.parser_version') = ? "
        "AND json_extract(doc, '$.structure.format') = ? "
        "AND json_type(doc, '$.parent_generation') = 'text' "
        "AND json_type(doc, '$.parent_source_hash') = 'text' "
        "AND json_type(doc, '$.occurrences') = 'array' "
        "AND (SELECT COUNT(*) FROM semantic_unit_vectors v WHERE v.parent_path = records.path) "
        "= json_array_length(doc, '$.occurrences') "
        "AND NOT EXISTS (SELECT 1 FROM json_each(doc, '$.occurrences') expected "
        "WHERE expected.type != 'text' OR NOT EXISTS ("
        "SELECT 1 FROM semantic_unit_vectors v WHERE v.parent_path = records.path "
        "AND v.unit_key = expected.value "
        "AND v.parent_generation = json_extract(doc, '$.parent_generation') "
        "AND v.parent_source_hash = json_extract(doc, '$.parent_source_hash') "
        "AND v.parser_version = json_extract(doc, '$.parser_version') "
        "AND typeof(v.vector) = 'blob' AND length(v.vector) = ?)) "
        "AND NOT EXISTS (SELECT 1 FROM semantic_unit_vectors v WHERE v.parent_path = records.path "
        "AND v.unit_key NOT IN (SELECT value FROM json_each(doc, '$.occurrences'))) "
        "FROM records",
        (len(COVERAGE_PREFIX) + 1, *scope,
         semantic_index.PARSER_VERSION, STRUCTURAL_FORMAT, width * 4),
    )
    for path, generation, count, proved in rows:
        if generation is not None and count is not None:
            coverage[str(path)] = (str(generation), int(count))
        if not proved:
            unproved.add(str(path))
    held = (
        "SELECT DISTINCT parent_path FROM semantic_unit_vectors"
        if wanted is None
        else "SELECT DISTINCT parent_path FROM semantic_unit_vectors "
        "WHERE parent_path IN (SELECT value FROM json_each(?))"
    )
    unproved.update(
        str(path)
        for (path,) in conn.execute(held, () if wanted is None else (wanted,))
        if str(path) not in coverage
    )
    return coverage, frozenset(unproved)


def _top_admitted(
    scores: np.ndarray,
    k: int,
    total: int,
    admitted: Callable[[int], bool],
    metadata: list[tuple[str, int]],
) -> list[tuple[str, int, float]]:
    """One query's `k` best admitted rows from its full score row, best first.

    The candidate window holds the query's highest-scoring rows, so the first
    `k` admitted rows in window order are its top `k` admitted rows overall; the
    window widens until `k` are found or every row has been considered.
    """
    order = -scores
    window = min(total, max(4 * k, 64))
    while True:
        if window >= total:
            ranked = np.argsort(order, kind="stable")
        else:
            candidates = np.argpartition(order, window - 1)[:window]
            ranked = candidates[np.argsort(order[candidates], kind="stable")]
        picked: list[int] = []
        for row in ranked.tolist():
            if admitted(row):
                picked.append(row)
                if len(picked) == k:
                    break
        if len(picked) == k or window >= total:
            break
        window = min(total, window * 4)
    return [(metadata[row][0], metadata[row][1], float(scores[row])) for row in picked]


class RecallSpaceUnread(Exception):
    """This read could not decide which recall space is published; one may be."""


def read_published_identity(vault_root: Path, *, wait_seconds: float = 0.0) -> recall_space.SpaceIdentity | None:
    """Read only the serving space record; never initialize or migrate a sidecar.

    None means no space is published. Raises RecallSpaceUnread when the store stays busy
    for `wait_seconds` or the read fails, so a caller never reports a busy store as empty.
    """
    try:
        path = index_paths.sidecar_path(vault_root, nonblocking=True)
        with reserved_paths._subsystem_authority_scope("embedding_index"), reserved_paths._identity_coordination_scope(
            vault_root, descriptor_ids=("embeddings-store",),
            deadline=time.monotonic() + wait_seconds,
        ), reserved_paths._sqlite_owner_target_scope(vault_root, path, "embeddings-store", create=False) as retained:
            with contextlib.closing(_sqlite_connect_owned(
                f"{retained.as_uri()}?mode=ro", uri=True, timeout=0.0
            )) as conn:
                conn.execute("BEGIN")
                identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            moved = index_paths.sidecar_path(vault_root, nonblocking=True) != path
    except FileNotFoundError:
        return None
    except (OSError, sqlite3.DatabaseError, ValueError, RuntimeError, OpError) as error:
        raise RecallSpaceUnread(type(error).__name__) from error
    if moved:
        raise RecallSpaceUnread("the serving sidecar changed during the read")
    return identity if identity is not None and identity.dim > 0 else None


class EmbeddingIndex:
    """Per-vault sqlite sidecar holding chunk-level vectors.

    The matrix returned by `all_vectors()` is cached per-process and
    invalidated by an in-band WRITE GENERATION (a `meta` row bumped inside every
    write's own transaction), NOT the sidecar mtime — see the generation-meta
    note above for why WAL-checkpoint timing makes mtime keying both spuriously
    miss and go stale. When the vec0 backend is active (`vecstore`), `search()` is served by a
    SQL-native KNN over shadow tables in the same sidecar instead, and this
    matrix stays cold — `all_vectors()` remains for audit's all-pairs sweep
    and the numpy fallback.

    numpy-lite (2026-07-04): the cache holds ONLY `(file_path, chunk_idx)`
    metadata + the float32 matrix — chunk TEXT is never resident. Text was
    most of the numpy backend's memory bill at scale (~2GB of a ~3.5GB RSS at
    200k chunks); the top-k winners' texts are point-lookups on the
    `(file_path, chunk_idx)` PRIMARY KEY at search time, exactly how the vec0
    path already hydrates metadata by rowid.
    """

    DISK_BLOCK_ROWS = 2048
    PAIRWISE_BLOCK_ROWS = 256

    def __init__(self, vault_root: Path, *, path: Path | None = None):
        self.vault_root = vault_root
        #: The sidecar this instance reads and writes: the serving one unless
        #: `path` names another (a new vector space being built beside it).
        self.path = path if path is not None else index_paths.sidecar_path(vault_root)
        #: The vector space the sidecar holds, as last read from it; None while
        #: it holds no vectors and no record. Refreshed on every connection.
        self._identity: recall_space.SpaceIdentity | None = None
        self._identity_read = False
        self._identity_token: tuple[int, int, int, int] | None = None
        self._cache: _EmbCache | None = None
        self._matrix_invalidation = object()
        self._passage_matrix_requested = False
        # One-slot memo for search()'s allowed-paths row mask (see _MaskCache).
        self._mask_cache: _MaskCache | None = None
        # One-slot memo for a filtering caller's page-cut row mask (see _CutMaskCache).
        self._cut_mask_cache: _CutMaskCache | None = None
        # The resident semantic-unit matrix (see `_unit_vectors`).
        self._unit_cache: _UnitCache | None = None
        # Lock order, outermost first: `_catch_up_lock`, `_lock`, the
        # embeddings-store coordination scope that `_connect` holds while it
        # opens a connection, then `_identity_lock`. A thread that holds one
        # may take a later one, never an earlier one: `_connect` may run under
        # `_lock`, and nothing inside `_connect` waits for `_lock`.
        # `_unit_lock` and `_matrix_load_lock` are leaves. The background
        # loaders take the ordered locks, so no thread waits for one while it
        # holds one of them.
        #
        # Guards in-memory cache mutation only (never held across a sqlite write).
        # Reentrant so rebuild_all()-style nesting can't self-deadlock.
        self._lock = threading.RLock()
        # Guards `_identity` and `_identity_token`, so observations stay ordered.
        self._identity_lock = threading.Lock()
        self._chunk_receipts: dict[str, ChunkReceipt] = {}
        self._chunk_receipts_lock = threading.Lock()
        # Serializes unit-matrix loads apart from `_lock`, so a unit reload never
        # stalls a chunk write's `_patch_cache`.
        self._unit_lock = threading.Lock()
        # Guards `_matrix_load` and `_unit_load`, the one background load of each matrix.
        self._matrix_load_lock = threading.Lock()
        self._unit_load: Future[None] | None = None
        self._matrix_load: threading.Thread | None = None
        # Serializes the off-lock catch-ups the background load thread runs, so
        # two never build a replacement matrix at once. Its holder takes `_lock`
        # only for the final swap.
        self._catch_up_lock = threading.Lock()
        self._matrix_load_failed_at: float | None = None
        self._matrix_load_failures = 0
        # Whether a managed stop refused the last background load, or ended it early.
        self._matrix_load_held = False
        self._terms_held = False
        # Guards `_terms_backfill`, the one background lexical backfill (a leaf lock).
        self._terms_lock = threading.Lock()
        self._terms_backfill: threading.Thread | None = None
        self._terms_failed_at: float | None = None
        # The row counts at the token a search last read; replaced at the next token. It is
        # cheap to build, so concurrent searches may each build one and keep the last.
        self._terms_counts: passage_terms.Counts | None = None
        #: Matrix served or loaded: the use signal the idle reaper watches.
        self._hits = 0
        # vec0 backend state (see vec_gate): sync memo + per-instance retirement.
        # The vec0 column is declared at the sidecar's own width; see `_vec_prepare`.
        self._vec = vecstore.SqliteVecStore("chunks", "vector", VECTOR_DIM, "vec_chunks")
        self._vec_ready: bool | None = None
        self._vec_quant_synced = False
        self._vec_failed = False

    def _connect(self, path: Path | None = None) -> sqlite3.Connection:
        with reserved_paths._subsystem_authority_scope("embedding_index"):
            # An open of the live store that is already there changes no identity, so it skips
            # the identity gate and the generation bump: a read must not queue behind a writer.
            # A missing store is created under the full guard.
            if path is None or path == self.path:
                try:
                    with reserved_paths._identity_coordination_scope(
                        self.vault_root,
                        descriptor_ids=("embeddings-store",),
                    ):
                        return self._connect_owned(path, create=False)
                except FileNotFoundError:
                    pass
            with reserved_paths._identity_coordination_scope(
                self.vault_root,
                descriptor_ids=("embeddings-store",),
            ):
                return self._connect_owned(path)

    def _connect_owned(
        self, path: Path | None = None, *, create: bool = True
    ) -> sqlite3.Connection:
        target = path if path is not None else self.path
        if target == self.path:
            with reserved_paths._sqlite_owner_target_scope(
                self.vault_root,
                target,
                "embeddings-store",
                create=create,
            ) as retained_target:
                return self._connect_retained(retained_target)
        return self._connect_retained(target)

    def _connect_retained(self, target: Path) -> sqlite3.Connection:
        sidecar_store.ensure_sidecar_parent(target)
        conn = _sqlite_connect_owned(target)
        sidecar_store.apply_sidecar_pragmas(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                file_path TEXT NOT NULL,
                chunk_idx INTEGER NOT NULL,
                chunk_text TEXT NOT NULL,
                vector BLOB NOT NULL,
                file_mtime REAL NOT NULL,
                PRIMARY KEY (file_path, chunk_idx)
            )
            """
        )
        sidecar_store.ensure_meta_table(conn, "chunks", self.path.name)
        # Before any write on this connection: every writer must have the log, so
        # that a writer which bumps the generation without logging its paths is
        # DETECTED rather than silently caught up (see sidecar_store).
        sidecar_store.ensure_path_change_log(conn, CHUNK_PATH_LOG)
        sidecar_store.ensure_path_change_log(conn, UNIT_PATH_LOG)
        passage_terms.attach(conn)
        stored_unit_schema = conn.execute(
            "SELECT value FROM meta WHERE key = 'semantic_unit_schema_version'"
        ).fetchone()
        current_unit_schema = stored_unit_schema == (SEMANTIC_UNIT_SCHEMA_VERSION,)
        with conn:
            if not current_unit_schema:
                # The row shape changed, so an older table and its staging copy
                # are replaced rather than emptied under their old constraints.
                conn.execute("DROP TABLE IF EXISTS semantic_unit_vectors")
                conn.execute("DROP TABLE IF EXISTS embedding_build_units")
                conn.execute("DROP TABLE IF EXISTS embedding_build_coverage")
                _delete_coverage(conn)
            # The record_type CHECK fixes this table's one row format token.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS semantic_unit_vectors (
                    unit_key TEXT NOT NULL,
                    record_type TEXT NOT NULL CHECK(record_type = 'structural_occurrence'),
                    parent_path TEXT NOT NULL,
                    parent_ref TEXT,
                    parent_generation TEXT NOT NULL,
                    parent_source_hash TEXT NOT NULL,
                    parser_version INTEGER NOT NULL,
                    form TEXT NOT NULL,
                    content TEXT NOT NULL,
                    unit_source_hash TEXT NOT NULL,
                    source_order INTEGER NOT NULL,
                    vector BLOB NOT NULL,
                    file_mtime REAL NOT NULL,
                    PRIMARY KEY (parent_path, unit_key)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS semantic_unit_vectors_parent "
                "ON semantic_unit_vectors(parent_path, parent_generation)"
            )
            if not current_unit_schema:
                # Dropping the table dropped its stamp trigger, so the stamps of rows it held go
                # too: a stamp may only outlive its rows as the stamping write left them.
                _clear_store_stamps(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    ("semantic_unit_schema_version", SEMANTIC_UNIT_SCHEMA_VERSION),
                )
                sidecar_store.bump_generation_for_reset(conn, UNIT_PATH_LOG)
        if target == self.path:
            conn.execute("BEGIN")
            try:
                identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
                token = self._build_token(conn)
            finally:
                conn.rollback()
            self._observe_identity(identity, token)
            self._identity_read = True
        if target == self.path:
            try:
                reserved_paths._publish_sqlite_owner_family(
                    self.vault_root,
                    target,
                    "embeddings-store",
                    conn,
                )
            except BaseException:
                conn.close()
                raise
        return conn

    # ------------------------------------------------------------ vector space

    @property
    def identity(self) -> recall_space.SpaceIdentity | None:
        """The vector space this sidecar holds; None when it holds none.

        Read from the sidecar by this instance's first connection and again by
        every later one, so it is as current as the last operation. Never
        creates the sidecar.
        """
        if not self._identity_read and self.path.exists():
            conn = self._connect()
            conn.close()
        return self._identity

    @property
    def dim(self) -> int:
        """The width of this sidecar's vectors: its record's, or the encoder's in use."""
        identity = self.identity
        return identity.dim if identity is not None else recall_space.current_dim()

    def _set_identity(self, identity: recall_space.SpaceIdentity | None) -> None:
        previous, self._identity = self._identity, identity
        if previous != identity:
            # Identity observation holds only the leaf lock; revoke without taking `_lock`.
            self._matrix_invalidation = object()
            with self._chunk_receipts_lock:
                self._chunk_receipts.clear()
        if identity is None:
            return
        if self._vec.dim != identity.dim:
            self._vec = vecstore.SqliteVecStore("chunks", "vector", identity.dim, "vec_chunks")
        if previous != identity:
            # A new record re-runs the vec0 sync check, which redeclares a
            # column of another width.
            self._vec_ready = None
            self._vec_quant_synced = False

    def _observe_identity(
        self,
        identity: recall_space.SpaceIdentity | None,
        token: tuple[int, int, int, int],
        *,
        same_instance: bool = False,
    ) -> bool:
        """Remember a serving snapshot unless a newer observation already won.

        `same_instance` also refuses a snapshot of another sidecar instance
        than the one observed. Takes only `_identity_lock`, because `_connect`
        calls this inside the coordination scope (see the lock order).
        """
        with self._identity_lock:
            observed = self._identity_token
            if observed is not None:
                if observed[2] != token[2]:
                    if same_instance:
                        return False
                elif (observed[0], observed[1], observed[3]) > (token[0], token[1], token[3]):
                    return False
            self._set_identity(identity)
            self._identity_token = token
            return True

    def _complete_publication(
        self, identity: recall_space.SpaceIdentity | None, token: tuple[int, int, int, int]
    ) -> None:
        """Fence identity and retained caches together after the SQL commit."""
        with self._lock:
            self._observe_identity(identity, token, same_instance=True)
            self._invalidate_before((self._identity_token or token)[:3])

    def _vec_prepare(self, conn: sqlite3.Connection) -> bool:
        """Whether vec0 may be synced now: only once the sidecar has a width.

        A vec0 column is declared at a fixed width, so a sidecar holding no
        vectors yet must not declare one; its first write records the width
        and then syncs.
        """
        del conn
        return self._identity is not None

    def _admit(self, conn: sqlite3.Connection, dim: int) -> None:
        """Record or check the vector space before rows of width `dim` are written."""
        with conn:
            identity = recall_space.admit(conn, self._identity, dim)
            token = self._build_token(conn)
        self._observe_identity(identity, token)

    @contextlib.contextmanager
    def encoding(self, *, load: bool = False) -> Iterator[None]:
        """Encode for this sidecar inside the block, or refuse before encoding.

        Selects the encoder that serves this sidecar's vector space and checks
        it against the sidecar's record before anything is encoded, so a query
        vector or a row made inside the block belongs to this sidecar. A
        sidecar written by another model than the recall encoder's (one a
        re-embed has not replaced yet) is served by that model, which warm-up
        keeps resident and a request never loads: `recall_space.ServingEncoderCold`
        when it is not resident. `recall_space.VectorSpaceMismatch` when the
        encoder here is another build than the one the sidecar records. A
        sidecar holding no vectors takes whatever the recall encoder produces.
        """
        identity = self.identity
        if identity is None:
            yield
            return
        model = recall_space.recall_model()
        if identity.model != model:
            if recall_space.cell_mode():
                # A cell runs no second encoder and never re-embeds in place.
                raise recall_space.VectorSpaceMismatch(
                    f"the sidecar holds {identity.model} vectors; this cell encodes with {model}"
                )
            if load:
                recall_space.previous_encoder(identity.model)
            if recall_space.previous_resident(identity.model) is None:
                raise recall_space.ServingEncoderCold(
                    f"{identity.model}, which serves this sidecar, is not resident"
                )
            fingerprint = recall_space.resident_fingerprint(identity.model)
            if not identity.accepts(identity.model, fingerprint):
                raise recall_space.VectorSpaceMismatch(
                    f"the sidecar was written by another build of {identity.model}"
                )
            with recall_space.selecting(identity.model):
                yield
            return
        if identity.fingerprint is not None and recall_space.resident_fingerprint(model) is None:
            from . import embeddings

            embeddings.get_model()
        if not identity.accepts(model, recall_space.resident_fingerprint(model)):
            raise recall_space.VectorSpaceMismatch(
                f"the sidecar was written by another build of {model}"
            )
        with recall_space.selecting(None):
            yield

    def upsert_file(
        self,
        rel_path: str,
        chunks: list[str],
        vectors: np.ndarray,
        mtime: float,
    ) -> None:
        """Replace all rows for `rel_path` in a single transaction."""
        if len(chunks) != len(vectors):
            raise ValueError(
                f"chunks/vectors length mismatch for {rel_path}: {len(chunks)} vs {len(vectors)}"
            )
        conn = self._connect()
        try:
            if chunks:
                self._admit(conn, np.asarray(vectors).shape[1])
            vec_on = vec_gate(self, conn)
            with conn:
                if vec_on:
                    # BEFORE the blob delete — the subquery needs the old rowids.
                    self._vec.dual_delete(conn, "file_path = ?", (rel_path,))
                conn.execute("DELETE FROM chunks WHERE file_path = ?", (rel_path,))
                if chunks:
                    rows = [
                        (rel_path, i, chunks[i], vectors[i].astype(np.float32).tobytes(), mtime)
                        for i in range(len(chunks))
                    ]
                    conn.executemany(
                        "INSERT INTO chunks "
                        "(file_path, chunk_idx, chunk_text, vector, file_mtime) "
                        "VALUES (?, ?, ?, ?, ?)",
                        rows,
                    )
                    if vec_on:
                        self._vec.dual_insert(conn, "file_path = ?", (rel_path,))
                # Bump the write generation INSIDE this txn — declaring the path
                # it changed, so a reader one generation behind can catch up from
                # the log instead of full-loading — then read back the FULL
                # (epoch, generation, instance) token, stable under the write
                # lock. The cache keys on it, not the mtime.
                sidecar_store.bump_generation_for_paths(
                    conn, CHUNK_PATH_LOG, [rel_path]
                )
                own_epoch, own_gen, own_instance = sidecar_store.read_meta_token(conn)
        finally:
            conn.close()
        # Patch the shared in-memory matrix in place instead of nulling it, so a
        # concurrent find() doesn't pay a full O(vault) reload for this one write.
        # numpy-lite: metadata rows carry no chunk text (see class docstring).
        new_meta = [(rel_path, i) for i in range(len(chunks))]
        new_vecs = np.asarray(vectors, dtype=np.float32) if chunks else None
        self._patch_cache(rel_path, new_meta, new_vecs, own_epoch, own_gen, own_instance)

    def _admit_producer(
        self, conn: sqlite3.Connection, producer: recall_space.SpaceIdentity
    ) -> recall_space.SpaceIdentity:
        """Compare the actual producer with the serving space under the write lock."""
        stored = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
        if stored is not None and (
            stored.dim != producer.dim or not stored.accepts(producer.model, producer.fingerprint)
        ):
            raise recall_space.VectorSpaceMismatch(
                f"vectors from {producer} cannot join the serving space {stored}"
            )
        identity = stored or producer
        if stored is not None and stored.fingerprint is None and producer.fingerprint:
            identity = producer
        recall_space.write_identity(conn, identity)
        return identity

    def _publication_vec(
        self, conn: sqlite3.Connection, identity: recall_space.SpaceIdentity | None
    ) -> vecstore.SqliteVecStore | None:
        """Prepare a local mirror without committing or publishing process state."""
        if identity is None or self._vec_failed or vecstore.backend() == "numpy":
            return None
        mirror = vecstore.SqliteVecStore("chunks", "vector", identity.dim, "vec_chunks")
        if not mirror.try_load(conn):
            return None
        mirror.ensure_synced_in_transaction(conn, quant=vecstore.quant_mode() == "binary")
        return mirror

    def _invalidate_before(self, token: tuple[int, int, int]) -> None:
        """Retain compatible immutable rows for verified catch-up after publication."""
        epoch, _generation, instance = token
        with self._lock:
            cached = self._cache
            current = _cache_covers_publication(cached, token, self._identity)
            # Same-epoch rows can catch up; a changed space or instance must reload.
            if not current and (
                cached is not None and (
                    cached.instance != instance or cached.epoch != epoch or cached.space != self._identity
                )
            ):
                self._matrix_invalidation = object()
                self._cache = cached = None
            mask = self._mask_cache
            # The memo names the metadata list it was computed over, so a
            # retained lagging matrix keeps its mask: requests served from it
            # and the catch-up that replaces it both reuse it.
            if mask is not None and (cached is None or mask.metadata is not cached.metadata):
                self._mask_cache = None
            cut_mask = self._cut_mask_cache
            if cut_mask is not None and (cached is None or cut_mask.metadata is not cached.metadata):
                self._cut_mask_cache = None

    def upsert_batch(
        self,
        replacements: list[tuple[str, list[str], np.ndarray, float]],
        unit_replacements: list[tuple[semantic_index.SemanticParentIndexState, np.ndarray, float]]
        | None = None,
        *,
        identity: recall_space.SpaceIdentity,
        validate: Callable[[], bool] | None = None,
        store_stamps: dict[str, StoreStamp] | None = None,
        transcript_layout: AbstractSet[str] = frozenset(),
        picture_terms: Mapping[str, int] | None = None,
    ) -> tuple[int, int, int, int] | None:
        """Publish one bounded group of prepared parents, then release old caches.

        ``store_stamps`` names, per replaced parent, the store bytes its rows were computed from.
        They commit with the rows, after them, so a reader never meets rows and a stamp that
        disagree. A stamped parent with unit rows only keeps its chunk rows, so the stamp that it holds
        must still prove them for the same bytes, or nothing is published. The chunk generation then
        does not move. ``picture_terms`` names, per replaced picture page, the picture-terms version
        its chunks were cut with; every other replaced page's record is dropped.
        """
        unit_replacements = unit_replacements or []
        if not replacements and not unit_replacements:
            return
        for path, chunks, vectors, _mtime in replacements:
            if len(chunks) != len(vectors) or (
                len(vectors) and np.asarray(vectors).shape != (len(chunks), identity.dim)
            ):
                raise ValueError(f"chunk/vector shape mismatch for {path}")
        unit_rows = []
        for state, vectors, mtime in unit_replacements:
            if len(vectors) and np.asarray(vectors).shape[1] != identity.dim:
                raise ValueError(f"semantic-unit vector width mismatch for {state.path}")
            unit_rows.append((state, self._semantic_unit_rows(state, vectors, mtime)))
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if validate is not None and not validate():
                    raise ValueError("embedding input drifted before publication")
                kept = (store_stamps or {}).keys() - {path for path, *_rest in replacements}
                held = StoreRecord(conn).stamps(kept) if kept else {}
                for path in kept:
                    if path not in held or held[path].owed or held[path].sha256 != store_stamps[path].sha256:
                        raise ValueError(f"the stored chunk rows of {path} are not proven for these bytes")
                stored = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
                if any(chunks for _path, chunks, _vectors, _mtime in replacements) or any(
                    rows for _state, rows in unit_rows
                ):
                    stored = self._admit_producer(conn, identity)
                mirror = self._publication_vec(conn, stored)
                for path, chunks, vectors, mtime in replacements:
                    if mirror is not None:
                        mirror.dual_delete(conn, "file_path = ?", (path,))
                    conn.execute("DELETE FROM chunks WHERE file_path = ?", (path,))
                    conn.executemany(
                        "INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
                        (
                            (
                                path,
                                i,
                                chunk,
                                np.asarray(vectors[i], dtype=np.float32).tobytes(),
                                mtime,
                            )
                            for i, chunk in enumerate(chunks)
                        ),
                    )
                    if mirror is not None:
                        mirror.dual_insert(conn, "file_path = ?", (path,))
                for state, rows in unit_rows:
                    self._replace_occurrences(conn, state, rows)
                if replacements:
                    sidecar_store.bump_generation_for_paths(
                        conn, CHUNK_PATH_LOG, [path for path, *_rest in replacements]
                    )
                if unit_replacements:
                    sidecar_store.bump_generation_for_paths(
                        conn, UNIT_PATH_LOG, [state.path for state, _vectors, _mtime in unit_replacements]
                    )
                _write_store_stamps(conn, store_stamps or {})
                _remember_transcript_layout(
                    conn, {path for path, chunks, *_ in replacements if chunks and path in transcript_layout},
                )
                _record_picture_terms(
                    conn, ((path, bool(chunks)) for path, chunks, *_ in replacements), picture_terms or {},
                )
                if validate is not None and not validate():
                    raise ValueError("embedding input drifted during publication")
                own_token = self._build_token(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()
        self._complete_publication(stored, own_token)
        with self._chunk_receipts_lock:
            for path, chunks, _vectors, _mtime in replacements:
                self._chunk_receipts[path] = ChunkReceipt(ordered_chunk_digest(chunks), len(chunks), identity, own_token)
        # Write-request threads reach here too (`index_sync.upsert_after_write`),
        # so the splice never runs on this thread: it is handed to the
        # background loader, and the next read finds the matrix current.
        if replacements:
            self._hand_off_matrix_advance()
        if unit_replacements and store_stamps is not None:  # the store drain only
            self._hand_off_unit_advance()
        return own_token

    def write_openings(
        self,
        openings: Sequence[StoreOpening],
        *,
        identity: recall_space.SpaceIdentity,
        still_due: Callable[[Sequence[StoreOpening]], Iterable[StoreOpening]],
    ) -> int:
        """Give each page its opening as its only row, and return how many pages got one.

        A page that this sidecar already knows is left as it is (`StoreRecord.untouched`): `upsert_batch` numbers
        rows from zero and deletes a page's rows first, so an opening written over a page would take its vectors
        away. Only an opening of earlier bytes gives way, as after an edit. `still_due` says for which pages the
        store still wants the opening. Both are asked inside the writing transaction, so a drain that comes late
        writes nothing. The page gets no stamp and no chunk receipt, because every reader of those asks whether the
        page is encoded in full.
        """
        for opening in openings:
            if np.asarray(opening.vector).shape != (identity.dim,):
                raise ValueError(f"opening vector width mismatch for {opening.path}")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                record = StoreRecord(conn)
                earlier = record.openings(opening.path for opening in openings)
                free = record.untouched(opening.path for opening in openings) | {
                    opening.path for opening in openings if earlier.get(opening.path, opening.basis) != opening.basis}
                due = list(still_due([opening for opening in openings if opening.path in free]))
                if not due:
                    conn.rollback()
                    return 0
                stored = self._admit_producer(conn, identity)
                mirror = self._publication_vec(conn, stored)
                for opening in due:
                    if opening.path in earlier:
                        if mirror is not None:
                            mirror.dual_delete(conn, "file_path = ?", (opening.path,))
                        conn.execute("DELETE FROM chunks WHERE file_path = ?", (opening.path,))
                    vector = np.asarray(opening.vector, dtype=np.float32).tobytes()
                    conn.execute(
                        "INSERT INTO chunks VALUES (?, 0, ?, ?, ?)", (opening.path, opening.text, vector, _OPENING_MTIME)
                    )
                    if mirror is not None:
                        mirror.dual_insert(conn, "file_path = ?", (opening.path,))
                sidecar_store.bump_generation_for_paths(conn, CHUNK_PATH_LOG, [opening.path for opening in due])
                _write_opening_records(conn, due)  # last: the rows above end any record of their pages
                own_token = self._build_token(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()
        self._complete_publication(stored, own_token)
        self._hand_off_matrix_advance()
        return len(due)

    def parent_publication_current(
        self,
        rel_path: str,
        *,
        token: tuple[int, int, int, int],
        identity: recall_space.SpaceIdentity,
        chunk_count: int,
        unit_count: int,
        parent_generation: str,
        parent_source_hash: str,
    ) -> bool:
        """Check a known exact publication without reading text or vector blobs.

        The chunk owner's existing contiguous change log proves that this
        parent's chunks have not moved since its transaction. Unit rows carry
        their deterministic generation/source hash. An absent/gapped proof is
        refused and replayed; unrelated publications do not invalidate it.
        """
        if not self.path.exists() or self.path != index_paths.sidecar_path(self.vault_root):
            return False
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            stored = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            if stored != identity and (chunk_count or unit_count or stored is not None):
                return False
            if rel_path not in self._unchanged_chunk_paths(conn, token[:3], {rel_path}):
                return False
            width = identity.dim * 4
            chunks = conn.execute(
                "SELECT COUNT(*), MIN(chunk_idx), MAX(chunk_idx), "
                "SUM(length(vector) != ?) FROM chunks WHERE file_path = ?",
                (width, rel_path),
            ).fetchone()
            if chunks[0] != chunk_count or (chunks[3] or 0) != 0:
                return False
            if chunk_count and (chunks[1], chunks[2]) != (0, chunk_count - 1):
                return False
            units = conn.execute(
                "SELECT COUNT(*), SUM(parent_generation != ? OR parent_source_hash != ? "
                "OR length(vector) != ?) FROM semantic_unit_vectors WHERE parent_path = ?",
                (parent_generation, parent_source_hash, width, rel_path),
            ).fetchone()
            record = _coverage_records(conn, [rel_path]).get(rel_path)
            return (
                units[0] == unit_count and (units[1] or 0) == 0
                and record is not None
                and record.get("parent_generation") == parent_generation
                and len(record["occurrences"]) == unit_count
            )
        finally:
            conn.close()

    def _unchanged_chunk_paths(
        self, conn: sqlite3.Connection, token: tuple[int, int, int], paths: set[str],
    ) -> set[str]:
        """Reuse the owner's contiguous path log inside the caller's snapshot."""
        current = self._build_token(conn)
        if current[0] != token[0] or current[2] != token[2] or current[1] < token[1]:
            return set()
        if current[1] == token[1]:
            return paths
        start, upto = sidecar_store.read_logged_run(conn, CHUNK_PATH_LOG)
        if start is None or start > token[1] or upto != current[1]:
            return set()
        changed = {
            row[0] for row in conn.execute(
                "SELECT file_path FROM chunk_path_log WHERE file_path IN "
                "(SELECT value FROM json_each(?)) AND generation > ?",
                (json.dumps(sorted(paths)), token[1]),
            )
        }
        return paths - changed

    def chunk_inventory(self, expected: dict[str, tuple[str, int]], *, source_hashes: dict[str, str] | None = None) -> dict[str, tuple[str, int | None, str | None]]:
        """Join compact receipts for one bounded page in one SQLite read snapshot."""
        if not expected:
            return {}
        with self._chunk_receipts_lock:
            receipts = {path: self._chunk_receipts.get(path) for path in expected}
        # These states are the inventory protocol enum; no content meaning is inferred.
        result = {path: ("unknown", None, None) for path in expected}
        if not self.path.exists() or self.path != index_paths.sidecar_path(self.vault_root):
            return result
        try:
            conn = _sqlite_connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.0)
        except (OSError, sqlite3.Error, ValueError):
            return result
        try:
            conn.execute("BEGIN")
            identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            if identity is None:
                return result
            space = identity.identity_digest
            result = {path: ("unknown", None, space) for path in expected}
            failures = StoreRecord(conn).stamps(expected) if source_hashes is not None else {}
            for path, stamp in failures.items():
                if stamp.owed and stamp.bytes_hash == source_hashes.get(path):
                    result[path] = ("failed", None, space)
            current = self._build_token(conn)
            start, upto = sidecar_store.read_logged_run(conn, CHUNK_PATH_LOG)
            candidates = []
            for path, receipt in receipts.items():
                if receipt is None or receipt.identity != identity:
                    continue
                token = receipt.token
                if current[0] != token[0] or current[2] != token[2] or current[1] < token[1]:
                    continue
                if current[1] != token[1] and (start is None or start > token[1] or upto != current[1]):
                    continue
                candidates.append((path, token[1]))
            unchanged = {row[0] for row in conn.execute(
                "SELECT json_extract(j.value, '$[0]') FROM json_each(?) j "
                "LEFT JOIN chunk_path_log l ON l.file_path = json_extract(j.value, '$[0]') "
                "WHERE l.generation IS NULL OR l.generation <= json_extract(j.value, '$[1]')",
                (json.dumps(candidates),),
            )}
            rows = {row[0]: row[1:] for row in conn.execute(
                "SELECT file_path, COUNT(*), MIN(chunk_idx), MAX(chunk_idx), "
                "SUM(typeof(chunk_idx) != 'integer' OR length(vector) != ?) "
                "FROM chunks WHERE file_path IN (SELECT value FROM json_each(?)) GROUP BY file_path",
                (identity.dim * 4, json.dumps(sorted(expected))),
            )}
            for path in unchanged:
                if result[path][0] == "failed":
                    continue
                receipt = receipts[path]
                count, low, high, invalid = rows.get(path, (0, None, None, 0))
                if count != receipt.count or invalid or count and (low, high) != (0, count - 1):
                    continue
                state = "indexed" if (receipt.digest, receipt.count) == expected[path] else "not_yet_indexed"
                result[path] = (state, count, space)
            return result
        except (sqlite3.Error, ValueError):
            return result
        finally:
            conn.close()

    def reconstruct_chunk_receipt(self, path: str, chunks: list[str], *, space: str) -> bool:
        """Check one canonical parent's exact rows off the request path, without encoding."""
        if not self.path.exists() or self.path != index_paths.sidecar_path(self.vault_root):
            return False
        try:
            conn = _sqlite_connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.0)
        except (OSError, sqlite3.Error, ValueError):
            return False
        try:
            conn.execute("BEGIN")
            identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            if identity is None or identity.identity_digest != space:
                return False
            observed = self._exact_chunk_rows(conn, path, chunks, identity)
            if observed is None:
                return False
            digest, count = observed
            receipt = ChunkReceipt(digest, count, identity, self._build_token(conn))
            with self._chunk_receipts_lock:
                self._chunk_receipts[path] = receipt
            return True
        except (sqlite3.Error, ValueError):
            return False
        finally:
            conn.close()


    @staticmethod
    def _exact_chunk_rows(conn, path: str, chunks: list[str], identity) -> tuple[str, int] | None:
        """Bound text hydration by the canonical input, then verify ordered row structure."""
        size = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(length(CAST(chunk_text AS BLOB))), 0) FROM chunks WHERE file_path = ?", (path,),
        ).fetchone()
        if size[0] > len(chunks) or size[1] > sum(len(text.encode("utf-8")) for text in chunks):
            return None
        rows = list(conn.execute(
            "SELECT chunk_idx, chunk_text, length(vector) FROM chunks WHERE file_path = ? ORDER BY chunk_idx", (path,),
        ))
        if any(type(number) is not int or number != ordinal or not isinstance(text, str) or width != identity.dim * 4
               for ordinal, (number, text, width) in enumerate(rows)):
            return None
        return ordered_chunk_digest(row[1] for row in rows), len(rows)

    def parent_publication_from_source(
        self, chunks: list[str], state: semantic_index.SemanticParentIndexState,
        *, identity: recall_space.SpaceIdentity,
    ) -> tuple[int, int, int, int] | None:
        """Recover publication authority from exact rows in one read snapshot.

        Read only this bounded parent's text and metadata, never vector blobs.
        Counts and text sizes are checked before hydrating stored text, so a
        corrupt/older large projection cannot defeat the preparation allowance.
        """
        if not self.path.exists() or self.path != index_paths.sidecar_path(self.vault_root):
            return None
        units = {row[0]: row for row in occurrence_rows(state)}
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            stored = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            if stored != identity and (chunks or units or stored is not None):
                return None
            if self._exact_chunk_rows(conn, state.path, chunks, identity) != (ordered_chunk_digest(chunks), len(chunks)):
                return None
            width = identity.dim * 4
            columns = OCCURRENCE_COLUMNS
            text_size = " + ".join(
                f"COALESCE(length(CAST({column} AS BLOB)), 0)"
                for column in columns if column not in {"parser_version", "source_order"}
            )
            unit_size = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM({text_size}), 0), "
                "COALESCE(SUM(typeof(parser_version) != 'integer' OR "
                "typeof(source_order) != 'integer'), 0) "
                "FROM semantic_unit_vectors WHERE parent_path = ?", (state.path,),
            ).fetchone()
            expected_size = sum(
                len(value.encode("utf-8")) for row in units.values()
                for value in row if isinstance(value, str)
            )
            if unit_size != (len(units), expected_size, 0):
                return None
            for row in conn.execute(
                f"SELECT {', '.join(columns)}, length(vector) "
                "FROM semantic_unit_vectors WHERE parent_path = ?", (state.path,),
            ):
                if units.get(row[0]) != row[:-1] or row[-1] != width:
                    return None
            stored = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (COVERAGE_PREFIX + state.path,),
            ).fetchone()
            if stored is None:
                return None
            try:
                actual_coverage = json.loads(stored[0])
                expected_coverage = json.loads(coverage_record(state))
                # Additive carrier positions do not affect encoded occurrences.
                # Ignoring this namespace grants no carrier coverage authority.
                actual_coverage.pop("prose_carriers", None)
                expected_coverage.pop("prose_carriers", None)
            except (ValueError, TypeError, AttributeError):
                return None
            if json.dumps(actual_coverage, sort_keys=True, separators=(",", ":")) != json.dumps(
                expected_coverage, sort_keys=True, separators=(",", ":"),
            ):
                return None
            return self._build_token(conn)
        finally:
            conn.close()

    def stored_states(self, rel_paths: list[str]) -> dict[str, Hashable]:
        """One opaque token per path for what this sidecar stores for it.

        The token joins the path's two change-log generations, its distinct chunk mtimes,
        its distinct semantic-unit mtime/source-hash pairs and its coverage record. Every read
        runs in one explicit transaction, so the parts cannot come from different writes. An
        absent sidecar stores nothing and answers an empty dict; a path missing from the dict
        has the empty token.
        """
        paths = sorted({path for path in rel_paths if path})
        if not paths or not self.path.exists():
            return {}
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            try:
                states = _stored_states_on(conn, paths)
                conn.commit()
                return states
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()

    def delete_file(self, rel_path: str) -> None:
        """Remove one parent's page and semantic-unit rows if the sidecar exists."""
        self.purge_paths_if_present([rel_path])

    def purge_paths_if_present(
        self,
        rel_paths: list[str],
        *,
        connection_path: Path | None = None,
        unless_changed_from: Mapping[str, Hashable] | None = None,
    ) -> int:
        """Model-free, idempotent removal for paths no longer admitted to recall.

        This intentionally never calls :meth:`_connect` for an absent sidecar:
        policy changes and disabled-model writes must be able to clean stale rows
        without creating derived state.  The chunk and semantic-unit tables (and
        vec0's chunk mirror) move together under one transaction. With
        ``unless_changed_from``, a path whose stored state no longer matches the
        token captured before the work that chose this purge is left untouched.
        """
        paths = sorted({path for path in rel_paths if path})
        target = connection_path if connection_path is not None else self.path
        conditional = unless_changed_from is not None
        if target == self.path and not conditional:
            with self._chunk_receipts_lock:
                for path in paths:
                    self._chunk_receipts.pop(path, None)
        if not paths or not target.exists():
            return 0
        conn = self._connect(target)
        removed = 0
        purged_paths: list[str] = []
        try:
            vec_on = vec_gate(self, conn)

            def purge_selected(selected: list[str]) -> tuple[int, list[str]]:
                count = 0
                removed_paths: list[str] = []
                for rel_path in selected:
                    chunk_count = conn.execute(
                        "SELECT COUNT(*) FROM chunks WHERE file_path = ?", (rel_path,)
                    ).fetchone()[0]
                    unit_count = conn.execute(
                        "SELECT COUNT(*) FROM semantic_unit_vectors WHERE parent_path = ?",
                        (rel_path,),
                    ).fetchone()[0]
                    covered = conn.execute(
                        "SELECT 1 FROM meta WHERE key = ?", (COVERAGE_PREFIX + rel_path,),
                    ).fetchone()
                    if not chunk_count and not unit_count and covered is None:
                        continue
                    if vec_on and chunk_count:
                        self._vec.dual_delete(conn, "file_path = ?", (rel_path,))
                    conn.execute("DELETE FROM chunks WHERE file_path = ?", (rel_path,))
                    conn.execute(
                        "DELETE FROM semantic_unit_vectors WHERE parent_path = ?",
                        (rel_path,),
                    )
                    _delete_coverage(conn, [rel_path])
                    count += 1
                    removed_paths.append(rel_path)
                conn.executemany(
                    "DELETE FROM meta WHERE key = ?", ((_PICTURE_TERMS_PREFIX + path,) for path in selected)
                )
                # After the row deletes, whose triggers owe the stamp: a purged page has no stamp.
                if _has_table(conn, "store_page_vectors"):
                    conn.executemany(
                        "DELETE FROM store_page_vectors WHERE file_path = ?",
                        ((path,) for path in selected),
                    )
                if count:
                    # ONE bump for the whole batch — hence the explicit path list:
                    # the generation delta alone could never say how many, or
                    # which, paths this retired.
                    sidecar_store.bump_generation_for_paths(
                        conn, CHUNK_PATH_LOG, removed_paths
                    )
                    sidecar_store.bump_generation_for_paths(conn, UNIT_PATH_LOG, removed_paths)
                return count, removed_paths

            if conditional:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    current = _stored_states_on(conn, paths)
                    selected = [
                        path for path in paths
                        if current.get(path, EMPTY_STORED_STATE)
                        == unless_changed_from.get(path, EMPTY_STORED_STATE)
                    ]
                    removed, purged_paths = purge_selected(selected)
                    own_epoch, own_gen, own_instance = sidecar_store.read_meta_token(conn)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                if target == self.path:
                    with self._chunk_receipts_lock:
                        for path in selected:
                            self._chunk_receipts.pop(path, None)
            else:
                with conn:
                    removed, purged_paths = purge_selected(paths)
                    own_epoch, own_gen, own_instance = sidecar_store.read_meta_token(conn)
        finally:
            conn.close()
        if removed:
            cache_paths = set(paths) if not conditional else set(selected)
            self._purge_cache_paths(cache_paths, own_epoch, own_gen, own_instance)
        return removed

    def purge_exact_persisted_rows(
        self, values: list[str], *, connection_path: Path | None = None
    ) -> int:
        """Remove quarantined stored identities without filesystem routing."""
        return self.purge_paths_if_present(values, connection_path=connection_path)

    def _purge_cache_paths(
        self,
        paths: set[str],
        own_epoch: int,
        own_gen: int,
        own_instance: int,
    ) -> None:
        """Drop a multi-path block from a warm matrix only when contiguous."""
        if cloud_cell.resource_policy() == "service-v1":
            self._hand_off_matrix_advance()
            return
        with self._lock:
            cached = self._cache
            if cached is None:
                return
            if cached.passage_admitted:
                self._hand_off_matrix_advance()
                return
            if (
                own_epoch != cached.epoch
                or own_instance != cached.instance
                or own_gen != cached.generation + 1
            ):
                log.info(
                    "embedding matrix purge refused: paths=%s "
                    "own=(epoch=%d, gen=%d, instance=%d) "
                    "cached=(epoch=%d, gen=%d, instance=%d) delta=%d",
                    sorted(paths),
                    own_epoch,
                    own_gen,
                    own_instance,
                    cached.epoch,
                    cached.generation,
                    cached.instance,
                    own_gen - cached.generation,
                )
                self._cache = None
                return
            keep = [i for i, (path, _chunk) in enumerate(cached.metadata) if path not in paths]
            self._cache = _EmbCache(
                cached.epoch,
                own_gen,
                cached.instance,
                cached.mtime,
                cached.recall_policy_identity,
                [cached.metadata[i] for i in keep],
                cached.matrix[keep]
                if keep
                else np.zeros((0, cached.matrix.shape[1]), dtype=np.float32),
                cached.space,
            )

    # ------------------------------------------------ store-mode change record
    #
    # What a store-mode vault's drain and readers share: the cursor, and the stamp of each page's
    # rows (`vault_store.vectors` owns the meaning; this file only stores it).

    @contextlib.contextmanager
    def store_record(self) -> Iterator[StoreRecord]:
        """The cursor and the stamps in one read transaction, so that they agree with each other.

        A sidecar that is not there yet has no record, and this never creates it.
        """
        if not self.path.exists():
            yield StoreRecord(None)
            return
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            yield StoreRecord(conn)
        finally:
            conn.rollback()
            conn.close()

    def store_cursor(self) -> tuple[int, int] | None:
        """`(store revision, audit seq)` this sidecar has caught up with; None before a pass."""
        with self.store_record() as record:
            return record.cursor()

    def store_stamps(
        self, paths: Iterable[str] | None = None, *, with_owed: bool = False
    ) -> dict[str, StoreStamp]:
        """The stamps of `paths`, or every stamp when None; `with_owed` adds every owed one."""
        with self.store_record() as record:
            return record.stamps(paths, with_owed=with_owed)

    def store_owed_paths(self, limit: int) -> list[str]:
        """Up to `limit` owed pages, the least tried first: a failed retry moves behind the rest."""
        with self.store_record() as record:
            return record.owed_paths(limit)

    def row_paths(self) -> set[str]:
        """Every path that this sidecar holds chunk rows, unit rows, coverage or a stamp for."""
        with self.store_record() as record:
            return record.row_paths()

    def set_store_cursor(self, revision: int, seq: int, *, picture_terms: int | None = None) -> None:
        """Move the cursor; `picture_terms`, when given, records the version its picture stamps were cut with."""
        conn = self._connect()
        try:
            with conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (
                        (STORE_CURSOR_REVISION, revision), (STORE_CURSOR_SEQ, seq),
                        *(((STORE_PICTURE_TERMS, picture_terms),) if picture_terms is not None else ()),
                    ),
                )
        finally:
            conn.close()

    def record_store_stamps(self, stamps: dict[str, StoreStamp]) -> None:
        """Stamp pages whose rows are not rewritten: an examined page with none, or an owed one."""
        conn = self._connect()
        try:
            with conn:
                _write_store_stamps(conn, stamps)
        finally:
            conn.close()

    def upsert_semantic_units(
        self,
        state: semantic_index.SemanticParentIndexState,
        vectors: np.ndarray,
        mtime: float,
    ) -> None:
        """Replace one parent's occurrence vectors and coverage in one transaction.

        An empty `vectors` publishes a parent with no occurrences: its coverage
        record still proves the empty set.
        """
        rows = self._semantic_unit_rows(state, vectors, mtime)
        conn = self._connect()
        try:
            if rows:
                self._admit(conn, np.asarray(vectors).shape[1])
            with conn:
                self._replace_occurrences(conn, state, rows)
                sidecar_store.bump_generation_for_paths(conn, UNIT_PATH_LOG, [state.path])
        finally:
            conn.close()

    def delete_semantic_units(self, parent_path: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "DELETE FROM semantic_unit_vectors WHERE parent_path = ?", (parent_path,)
                )
                _delete_coverage(conn, [parent_path])
                sidecar_store.bump_generation_for_paths(conn, UNIT_PATH_LOG, [parent_path])
        finally:
            conn.close()

    @staticmethod
    def _replace_occurrences(
        conn: sqlite3.Connection, state: semantic_index.SemanticParentIndexState, rows: list[tuple],
    ) -> None:
        conn.execute("DELETE FROM semantic_unit_vectors WHERE parent_path = ?", (state.path,))
        conn.executemany(
            f"INSERT INTO semantic_unit_vectors({', '.join(OCCURRENCE_COLUMNS)}, vector, file_mtime) "
            f"VALUES ({', '.join('?' for _ in range(len(OCCURRENCE_COLUMNS) + 2))})",
            rows,
        )
        _write_coverage(conn, state)

    @classmethod
    def _semantic_unit_rows(
        cls,
        state: semantic_index.SemanticParentIndexState,
        vectors: np.ndarray,
        mtime: float,
    ) -> list[tuple]:
        metadata = occurrence_rows(state)
        if len(metadata) != len(vectors):
            raise ValueError(
                f"semantic-unit/vector length mismatch for {state.path}: "
                f"{len(metadata)} vs {len(vectors)}"
            )
        return [
            (*row, vectors[number].astype(np.float32).tobytes(), mtime)
            for number, row in enumerate(metadata)
        ]

    def _patch_cache(
        self,
        rel_path: str,
        new_meta: list[tuple[str, int]],
        new_vecs: np.ndarray | None,
        own_epoch: int,
        own_gen: int,
        own_instance: int,
    ) -> None:
        """Splice one file's rows into the cached matrix (copy-on-write) — ONLY
        when this write is contiguous with the CURRENT cache: `own_epoch ==
        cached.epoch AND own_instance == cached.instance AND own_gen ==
        cached.generation + 1`. On ANY mismatch, the splice is skipped ENTIRELY —
        content is NOT spliced and the label does NOT advance — leaving the cache
        exactly as it was; the resulting token mismatch heals via a full reload on
        the next `all_vectors()` (cheap enough — Phase 1 semantics).

        This gates content and label TOGETHER because splicing content whose
        label can't (yet) advance is unsafe on its own (a corrected design point:
        an earlier version of this cache spliced content unconditionally and only
        gated the label, which does not prevent corruption). Proven trace: writer
        A upserts file F (capturing generation 5) then stalls before calling this;
        writer B upserts the SAME file F (generation 6) and patches immediately —
        contiguous, so B's rows land and the label advances to 6; A then resumes
        and calls this with its OWN (now stale) generation 5 and its OLDER rows —
        if content were spliced unconditionally (as before), A's stale rows would
        overwrite B's current ones while the label still reads a plausible value,
        risking B's genuinely-current rows being replaced by A's stale ones. Never
        use `max()` on the generation either, for the same reason: it would let
        the cache claim a generation whose rows it never received.

        Builds fresh `metadata`/`matrix` and atomically swaps `self._cache`; never
        mutates the arrays a concurrent reader may be holding. Best-effort: any
        inconsistency (post-gate) drops the cache to None so the next
        `all_vectors()` does a safe full reload. Leaves a cold (`None`) cache
        cold — the next read loads.
        """
        if cloud_cell.resource_policy() == "service-v1":
            self._hand_off_matrix_advance()
            return
        with self._lock:
            c = self._cache
            if c is None:
                return
            if c.passage_admitted:
                self._hand_off_matrix_advance()
                return
            if own_epoch != c.epoch or own_instance != c.instance or own_gen != c.generation + 1:
                log.info(
                    "embedding matrix patch refused: rel_path=%s "
                    "own=(epoch=%d, gen=%d, instance=%d) "
                    "cached=(epoch=%d, gen=%d, instance=%d) delta=%d",
                    rel_path,
                    own_epoch,
                    own_gen,
                    own_instance,
                    c.epoch,
                    c.generation,
                    c.instance,
                    own_gen - c.generation,
                )
                return  # not contiguous with what THIS cache holds -> never splice
            try:
                new_metadata, new_matrix = _splice_path_blocks(
                    c.metadata, c.matrix, {rel_path: (list(new_meta), new_vecs)}
                )
                self._cache = _EmbCache(
                    c.epoch,
                    own_gen,
                    c.instance,
                    c.mtime,
                    c.recall_policy_identity,
                    new_metadata,
                    new_matrix,
                    c.space,
                )
            except Exception as e:  # noqa: BLE001 — self-heal, never break a write
                log.warning("embedding matrix splice failed (%s); dropping cache", e)
                self._cache = None

    def all_vectors(self) -> tuple[list[tuple[str, int]], np.ndarray]:
        """Return `(metadata, matrix)` cached until the sidecar's write generation
        (or epoch) advances — NOT its mtime (see the class + generation-meta notes).

        metadata[i] = (file_path, chunk_idx); matrix[i] = vector. Chunk text
        is deliberately NOT here (numpy-lite — see class docstring); fetch the
        winners' texts via `_texts_for` when needed.
        """
        served = self._all_vector_snapshot()
        if served is None:
            return [], np.zeros((0, self.dim), dtype=np.float32)
        return served.metadata, served.matrix

    def _loader_owner(self) -> tuple[str, str]:
        """The owner key of this index's matrix load pass, which `_all_vector_snapshot` joins."""
        return ("embedding-matrix", str(self.path))

    def _all_vector_snapshot(self) -> _EmbCache | None:
        """Keep the scored cache's proof attached to its copy-on-write arrays."""
        if not self.path.exists():
            return None
        if cloud_cell.resource_policy() == "service-v1":
            # Explicit audit consumers may read all rows transiently, but they
            # cannot turn subsequent ordinary writes into matrix replacements.
            loaded = self._load_all_rows()
            return loaded
        from . import recall_policy

        policy_identity = recall_policy.recall_policy_identity(self.vault_root)
        served = self._serve_resident(policy_identity)
        if served is not None:
            return served
        # The loader takes `_lock` to swap its matrix in, so a caller whose
        # thread already holds `_lock` never waits for the loader: it runs the
        # bounded catch-up or the load itself. `_is_owned` is the RLock's owner
        # test, which `threading.Condition` also uses.
        may_wait = not self._lock._is_owned()
        while True:
            loading = self._matrix_loading()
            if loading is not None and may_wait:
                # Wait off the lock for the load already running, never a second one.
                # The load yields to requests, and this one must not count as one.
                with foreground_priority.awaiting_bulk(owner=self._loader_owner()):
                    loading.join()
            with self._lock:
                served = self._serve_or_catch_up_locked(policy_identity)
                if served is not None:
                    return served
                if may_wait and self._matrix_loading() is not None:
                    continue
                loaded = self._full_load_locked()
                return loaded

    def _resident_current(
        self, policy_identity: tuple[str, str], *, nonblocking: bool = False,
        token: tuple[int, ...] | None = None,
    ) -> _EmbCache | None:
        """The cache when it is the current publication, read without the lock.

        `token` is the sidecar token the caller already read; without it, the token is
        peeked. Counts no use: the idle reaper must not read a publisher's check as a
        reader.
        """
        # Snapshot the cache tuple ONCE: another thread may swap or null it between
        # reads. This fast path takes no lock — the common case.
        c = self._cache
        if c is None or c.recall_policy_identity != policy_identity:
            served = None
        elif token is None:
            served = sidecar_store.try_serve_cached(c, self.path, nonblocking=nonblocking)
        else:
            # The caller read the token in its own snapshot, so no second connection peeks it.
            served = c if sidecar_store.cache_is_fresh(c, self.path, *token[:3]) else None
        if served is not None and _cache_covers_publication(served, self._identity_token, self._identity):
            return served
        return None

    def _serve_resident(
        self, policy_identity: tuple[str, str], *, nonblocking: bool = False,
        token: tuple[int, ...] | None = None,
    ) -> _EmbCache | None:
        """The cache when it serves the current publication, read without the lock."""
        served = self._resident_current(policy_identity, nonblocking=nonblocking, token=token)
        if served is not None:
            self._hits += 1
        return served

    def resident_matrix(self) -> _EmbCache | None:
        """The matrix cache when it already serves the current publication, else None.

        For a reader that must not wait and must not start work, such as
        activation: no lock, no load, no background load and no catch-up. A
        cold, stale or disk-scored matrix is None, and the caller reports
        that rather than asking for more.
        """
        if not self.path.exists() or cloud_cell.resource_policy() == "service-v1":
            return None
        from . import recall_policy

        return self._serve_resident(
            recall_policy.recall_policy_identity(self.vault_root), nonblocking=True
        )

    def require_resident_matrix(self) -> _EmbCache | None:
        """The matrix that serves now, or a background load and a raise.

        A current matrix is returned as it is. A matrix that lags the sidecar
        within the catch-up bound is returned too, as a view that names the
        paths changed since it (`stale_paths`); its rows and text for those
        paths must not be served. The catch-up it needs runs on the publisher's
        thread or on the one background thread, never on this request's.
        Otherwise this starts the one background load and raises
        `recall_space.CorpusMatrixCold`, or a plain error while a failed load
        backs off. None means no resident matrix applies (no sidecar, or the
        disk-scoring profile). A long-running service's recall serves through
        this: a whole-corpus load took minutes on a request thread.
        """
        if not self.path.exists() or cloud_cell.resource_policy() == "service-v1":
            return None
        from . import recall_policy

        policy_identity = recall_policy.recall_policy_identity(self.vault_root)
        served = self._serve_resident(policy_identity)
        if served is not None:
            return served
        lagging = self._serve_lagging(policy_identity)
        if lagging is not None:
            return lagging
        if self._matrix_loading() is not None:
            raise recall_space.CorpusMatrixCold("corpus matrix is loading")
        with self._lock:
            served = self._serve_or_catch_up_locked(policy_identity, catch_up=False)
            if served is not None:
                return served
            self._defer_matrix_load()

    def _serve_lagging(self, policy_identity: tuple[str, str]) -> _EmbCache | None:
        """A view of the resident matrix while it lags the sidecar, else None.

        Served only when the matrix has this policy and the sidecar's space,
        epoch and instance, and the change log names every path changed since
        it within the catch-up bound: the same test the catch-up applies. The
        view's `stale_paths` are those paths. A lagging matrix is never
        reported as current, and a changed path is never read from it: the
        scan masks those rows and the chunk proof (token = this matrix's
        generation) refuses their text. Starts, or joins, the single-flight
        catch-up in the background.
        """
        c = self._cache
        if c is None or c.recall_policy_identity != policy_identity:
            return None
        try:
            changed = self._paths_changed_since(c)
        except Exception as e:  # noqa: BLE001 — an unreadable log means the cold path
            log.warning("embedding matrix lag check failed (%s); taking the load path", e)
            return None
        if changed is None:
            return None
        self._start_matrix_catch_up()
        self._hits += 1
        return c._replace(stale_paths=changed)

    def _paths_changed_since(self, c: _EmbCache) -> frozenset[str] | None:
        """The paths changed after `c`'s generation, or None if `c` cannot be carried forward."""
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            try:
                delta = self._sidecar_delta(conn, c)
            finally:
                conn.rollback()
        finally:
            conn.close()
        return None if delta is None else frozenset(delta[1])

    def _hand_off_matrix_advance(self) -> None:
        """After a batch commits, start the background catch-up for a resident matrix it left behind.

        Starts nothing for a cold matrix or one beyond the catch-up bound: a
        write must not begin a vault-sized read, and the next read request
        starts that load. Reads two small tables and returns; never raises.
        """
        c = self._cache
        if c is None:
            return
        try:
            if self._paths_changed_since(c) is None:
                return
        except Exception as e:  # noqa: BLE001 — the rows are committed; a read starts the load
            log.warning("embedding matrix lag check failed (%s); a read will start the load", e)
            return
        self._start_matrix_catch_up()

    def _start_matrix_catch_up(self) -> None:
        """Start the one background thread that catches the matrix up, unless a load just failed."""
        if not self._load_backing_off():
            self.start_corpus_matrix_load()

    def _load_backing_off(self) -> bool:
        failed_at = self._matrix_load_failed_at
        if failed_at is None:
            return False
        backoff = MATRIX_LOAD_RETRY_SECONDS * 2 ** min(self._matrix_load_failures - 1, 6)
        return time.monotonic() - failed_at < backoff

    def _advance_matrix(self) -> bool:
        """Carry the resident matrix to the sidecar's publication, off `self._lock`.

        The publisher's catch-up: the background load thread runs it before any
        full load, started by `upsert_batch` after a batch commits or by the
        first request that finds the matrix lagging. It builds the replacement from the immutable matrix the cache holds
        and takes `_lock` only to swap it in, and only when no writer patch,
        purge, reload or unload replaced that matrix meanwhile. Requests and
        writers therefore never wait on the splice, which grows with the vault.
        Returns whether it swapped a replacement in. Does nothing for a cold
        matrix or one outside the catch-up bound. Never raises: the rows are
        already committed, and a lagging matrix is served as lagging.
        """
        from . import recall_policy

        swapped: tuple[_EmbCache, _EmbCache] | None = None
        try:
            with self._catch_up_lock:
                policy_identity = recall_policy.recall_policy_identity(self.vault_root)
                for _attempt in range(3):
                    c = self._cache
                    if c is None or c.recall_policy_identity != policy_identity or (
                        self._passage_matrix_requested and not c.passage_admitted
                    ):
                        return False
                    witness = self._matrix_invalidation
                    fields: dict[str, int] = {}
                    with call_spans.span("embeddings.matrix_catch_up", fields):
                        patched = self._catch_up_cache(c, fields)
                    if patched is None:
                        return False
                    with self._lock:
                        if self._cache is c and self._matrix_invalidation is witness:
                            self._cache = patched
                            swapped = (c, patched)
                            break
                        if self._matrix_invalidation is not witness:
                            return False
        except passage_matrix.AdmissionDenied:
            return False  # The streaming loader may fit with less replacement scratch.
        except Exception as e:  # noqa: BLE001 — see the docstring
            log.warning("embedding matrix catch-up failed (%s); requests take the load path", str(e))
            return False
        if swapped is None:
            return False
        # The patched metadata is a new list, so the mask memo would miss on
        # the first request. Rebuild it for the same allowed set here.
        before, after = swapped
        memo = self._mask_cache
        if memo is not None and memo.metadata is before.metadata:
            self._eligibility_mask(after.metadata, memo.allowed_paths)
        return True

    def _serve_or_catch_up_locked(
        self, policy_identity: tuple[str, str], *, catch_up: bool = True
    ) -> _EmbCache | None:
        """The cache that serves the current publication, else None. Hold `self._lock`.

        `catch_up=False` is for a request thread: it only re-checks currency,
        and never runs the bounded catch-up.
        """
        # Re-check under the lock: another thread may have loaded while we
        # waited, or the fast-path token read may have failed transiently.
        c = self._cache
        served = (
            sidecar_store.try_serve_cached(c, self.path)
            if c is not None and c.recall_policy_identity == policy_identity
            else None
        )
        if served is not None and _cache_covers_publication(served, self._identity_token, self._identity):
            self._hits += 1
            return served
        # Bounded catch-up BEFORE the full reload: a cache a couple of
        # generations behind (the common case — another instance wrote, or a
        # patch was refused as non-contiguous) is patched from the changed
        # paths' rows alone, instead of paying the O(vault) SELECT + stack.
        if catch_up and c is not None and c.recall_policy_identity == policy_identity:
            try:
                # These four measurements are the span's closed numeric protocol.
                fields: dict[str, int] = {}
                with call_spans.span("embeddings.matrix_catch_up", fields):
                    patched = self._catch_up_cache(c, fields)
            except Exception as e:  # noqa: BLE001 — always fall back, never raise
                log.warning(
                    "embedding matrix catch-up failed (%s); taking the full load", e
                )
                patched = None
            if patched is not None:
                self._cache = patched
                self._hits += 1
                return patched
        return None

    def _full_load_locked(self) -> _EmbCache:
        """Replace the cache with every stored row. Hold `self._lock`."""
        c = self._cache
        # Keep this call zero-argument: cache tests and production probes
        # deliberately wrap the named full-reload seam.
        with call_spans.span("embeddings.matrix_load"):
            loaded = self._load_all_rows()
        log.info(
            "embedding matrix full load: reason=%s rows=%d gen=%d epoch=%d cached_gen=%d",
            sidecar_store.reload_reason(c, loaded.epoch, loaded.generation),
            len(loaded.metadata),
            loaded.generation,
            loaded.epoch,
            c.generation if c is not None else -1,
        )
        self._cache = loaded
        self._hits += 1
        self._matrix_load_failed_at = None
        self._matrix_load_failures = 0
        return loaded

    def matrix_load_failed(self) -> bool:
        """Whether the last background corpus-matrix load failed and no later load has succeeded."""
        return self._matrix_load_failed_at is not None

    def matrix_load_held(self) -> bool:
        """Whether a managed stop refused or ended the last background corpus-matrix load."""
        return self._matrix_load_held

    def passage_terms_held(self) -> bool:
        """Whether a managed stop refused or paused the last background terms backfill."""
        return self._terms_held

    def start_corpus_matrix_load(self) -> threading.Thread | None:
        """Start or return the background matrix load when its worker can admit it."""
        from . import managed_stop

        with self._matrix_load_lock:
            loading = self._matrix_load
            if loading is None or not loading.is_alive():
                self._matrix_load_held = False
                loading = managed_stop.start_work_thread(
                    self._load_corpus_matrix, name="exomem-matrix-load",
                )
                if loading is None:
                    self._matrix_load_held = True
                self._matrix_load = loading
            return loading

    def prepare_passage_matrix(self) -> threading.Thread | None:
        """Request optional background residency; callers continue scoring on disk."""
        if not passage_matrix.ceiling() or not self.path.exists():
            return None
        self._passage_matrix_requested = True
        if self._load_backing_off():
            return self._matrix_loading()
        return self.start_corpus_matrix_load()

    def _matrix_loading(self) -> threading.Thread | None:
        with self._matrix_load_lock:
            loading = self._matrix_load
            return loading if loading is not None and loading.is_alive() else None

    def _defer_matrix_load(self) -> NoReturn:
        """Start the background load, or report that the last one failed recently."""
        failed_at = self._matrix_load_failed_at
        backoff = MATRIX_LOAD_RETRY_SECONDS * 2 ** min(self._matrix_load_failures - 1, 6)
        if failed_at is not None and time.monotonic() - failed_at < backoff:
            raise RuntimeError("the background corpus matrix load failed; retrying after a backoff")
        if self.start_corpus_matrix_load() is None:
            raise recall_space.CorpusMatrixCold("corpus matrix load is held for a managed stop")
        raise recall_space.CorpusMatrixCold("corpus matrix is loading")

    def _load_corpus_matrix(self) -> None:
        """Prepare once, with one retry after releasing a stale cache owner's reference.

        It gives up once a managed stop waits: it fills only the memory of the process that the stop ends. The
        resident matrix is replaced whole or not at all, and the give-up counts as no failure, so the next
        search after a withdrawn stop starts the load again.
        """
        from . import managed_stop

        failures = self._matrix_load_failures, self._matrix_load_failed_at
        try:
            with foreground_priority.cancellable(managed_stop.work_stop()):
                if self._prepare_corpus_matrix():
                    self._prepare_corpus_matrix()
        except foreground_priority.BulkCancelled:
            if self._matrix_load_failed_at is not None:
                # A first attempt that was refused room counted that ahead of the retry that gave up here.
                self._matrix_load_failures, self._matrix_load_failed_at = failures
            self._matrix_load_held = True
            log.info("embedding matrix background load gave up: a managed stop waits")

    def _prepare_corpus_matrix(self) -> bool | None:
        """Read every row off `self._lock`, so writers and recall never wait on the read."""
        from . import recall_policy

        # Like every reader here, never create the sidecar it would read.
        passage = self._passage_matrix_requested
        if not self.path.exists() or (
            cloud_cell.resource_policy() == "service-v1" and not passage
        ) or (passage and not passage_matrix.ceiling()):
            return
        _ = self.identity  # Observe the initial space before capturing the invalidation witness.
        witness = self._matrix_invalidation
        started = time.perf_counter()
        waited = 0.0  # seconds the load paused for requests; what the log reports beside its duration
        try:
            policy_identity = recall_policy.recall_policy_identity(self.vault_root)
            # A resident matrix within the catch-up bound needs only its changed
            # paths. A write that commits during a round leaves the swapped
            # matrix behind again, and the next round carries that write too.
            # Every row is read again only when a round cannot advance it.
            advanced, caught_up = False, None
            for _round in range(CATCHUP_MAX_ROUNDS):
                foreground_priority.check_stopped()
                advanced = self._advance_matrix()
                caught_up = self._resident_current(policy_identity)
                if passage and caught_up is not None and not caught_up.passage_admitted:
                    caught_up = None
                if caught_up is not None or not advanced:
                    break
            if caught_up is not None or advanced:
                self._matrix_load_failed_at = None
                self._matrix_load_failures = 0
                if caught_up is None:
                    # Writes outpaced every round, and each round stayed within
                    # the bound. The matrix stays served as lagging, and the next
                    # batch or lagging read starts this catch-up again. A full
                    # read here could end under `_lock` and stall every writer.
                    log.info(
                        "embedding matrix background catch-up still lags after %d rounds",
                        CATCHUP_MAX_ROUNDS,
                    )
                    return
                log.info(
                    "embedding matrix background catch-up: rows=%d gen=%d in %.0f ms",
                    len(caught_up.metadata),
                    caught_up.generation,
                    (time.perf_counter() - started) * 1000.0,
                )
                return
            if self._matrix_invalidation is not witness:
                return
            before = self._cache
            # Off `self._lock`: the read yields to a request in flight, which waits on no lock this holds.
            with foreground_priority.bulk(owner=self._loader_owner()):
                waited_before = foreground_priority.pass_waited()
                loaded = self._load_all_rows(admit_passage=True) if passage else self._load_all_rows()
                waited = foreground_priority.pass_waited() - waited_before
            with self._lock:
                if self._matrix_invalidation is not witness:
                    return
                reason = sidecar_store.reload_reason(self._cache, loaded.epoch, loaded.generation)
                served = self._resident_current(policy_identity) if passage else self._serve_or_catch_up_locked(policy_identity)
                if passage and served is not None and not served.passage_admitted:
                    served = None
                if served is None:
                    if passage:
                        if self._cache is not before or not _cache_covers_publication(
                            loaded, self._identity_token, self._identity
                        ):
                            raise passage_matrix.AdmissionDenied("publication changed during passage matrix preparation")
                        self._cache = served = loaded
                    else:
                        self._cache = loaded
                        served = self._serve_or_catch_up_locked(policy_identity)
                if served is None and not passage:
                    # Writes outran the read and the catch-up bound: read once
                    # more under the lock, which holds the writers' cache patches.
                    served = self._full_load_locked()
        except passage_matrix.AdmissionDenied:
            foreground_priority.check_stopped()  # before the stale matrix goes, for a retry that a stop would end
            # A stale owner can prevent its own replacement from fitting. Readers
            # retain their charge; the one bounded retry uses the streaming load.
            with self._lock:
                cached = self._cache
                retire = self._matrix_invalidation is witness and cached is not None and cached.passage_admitted and (
                    self._resident_current(policy_identity) is None
                )
                if retire:
                    self._cache = None
                    self._mask_cache = None
                    self._cut_mask_cache = None
                    self._matrix_invalidation = object()
            del cached
            self._matrix_load_failures += 1
            self._matrix_load_failed_at = time.monotonic()
            return retire
        except Exception:  # noqa: BLE001 — recall reports the failure until the backoff ends
            self._matrix_load_failures += 1
            self._matrix_load_failed_at = time.monotonic()
            # Optional-load tracebacks can retain a failed preparation's large arrays.
            if passage:
                log.warning("background passage matrix load failed; disk scoring remains available")
            else:
                log.warning("background embedding matrix load failed", exc_info=True)
            return
        self._matrix_load_failed_at = None
        self._matrix_load_failures = 0
        log.info(
            "embedding matrix background load: reason=%s rows=%d gen=%d in %.0f ms, of which %.0f ms waiting for requests",
            reason,
            len(served.metadata),
            served.generation,
            (time.perf_counter() - started) * 1000.0,
            waited * 1000.0,
        )

    def unload_cache(self) -> bool:
        """Drop the resident chunk and unit matrices without deleting sidecar rows."""
        with self._lock:
            loaded = self._cache is not None or self._unit_cache is not None
            self._matrix_invalidation = object()
            self._cache = None
            self._unit_cache = None
            # The mask memo pins the metadata list by strong reference, so an
            # unload that left it behind would keep those rows resident after
            # the caller asked for the memory back. Correctness never depended
            # on this — a reload builds a new list and simply misses.
            self._mask_cache = None
            self._cut_mask_cache = None
            return loaded

    def cache_status(self) -> dict:
        """Best-effort residency status for this index's in-memory matrices.

        `rows` counts chunk rows and `unit_rows` unit rows; `bytes` sums both matrices.
        """
        c, units = self._cache, self._unit_cache
        if c is None and units is None:
            return {"loaded": False, "rows": 0, "bytes": 0, "hits": self._hits}
        status = {
            "loaded": True,
            "hits": self._hits,
            "rows": len(c.metadata) if c is not None else 0,
            "unit_rows": units.row_count if units is not None else 0,
            "bytes": (int(c.matrix.nbytes) if c is not None else 0)
            + (sum(block.matrix.nbytes for block in units.blocks) if units is not None else 0),
        }
        if c is not None:
            status["epoch"] = c.epoch
            status["generation"] = c.generation
        return status

    def _sidecar_delta(
        self, conn: sqlite3.Connection, c: _EmbCache
    ) -> tuple[tuple[int, int, int], list[str]] | None:
        """`(sidecar token, paths changed since c)`, or None if `c` cannot be carried forward.

        Reads inside the caller's open read transaction. The one rule for "this
        matrix may catch up": the catch-up, and a request that serves the
        matrix while it lags, both apply it.
        """
        token = sidecar_store.read_meta_token(conn)
        if recall_space.read_identity(conn, tables=_VECTOR_TABLES) != c.space:
            return None
        changed = _catchup_delta(conn, CHUNK_PATH_LOG, c, *token, max_paths=CATCHUP_MAX_PATHS)
        return None if changed is None else (token, changed)

    def _catch_up_cache(self, c: _EmbCache, fields: dict[str, int]) -> _EmbCache | None:
        """Patch a slightly-stale warm cache forward from the changed paths only.

        Returns the patched cache, or None when this delta is not eligible (the
        caller then takes the full reload). `c` is the cache that was just found
        stale and already known to match the current recall-policy identity.
        This reads only `c`, which is immutable, so a publisher builds the
        result off `self._lock` and swaps it in only if `self._cache` is still
        `c`. An offline caller may still hold the lock around it.

        Everything the decision rests on — the meta token, the change log, the
        replacement rows, and the row count that cross-checks them — is read
        inside ONE explicit `BEGIN`, for exactly the reason `_load_all_rows`
        does it: python sqlite3 in autocommit gives every bare SELECT its own
        snapshot, so a split read could pair one write's generation with another
        write's rows and then label the result as current.

        What keeps an unlogged generation bump from being read as "this write
        changed nothing" is `catchup_is_eligible`'s run check. A count of the
        table could not stand in for it: it cannot see an in-place re-embed of an
        existing chunk, which preserves the row count exactly.

        The work is proportional to the changed paths: it reads those paths' rows
        and finds their blocks by bisection. It never counts or sums the whole
        table, which at a few hundred thousand rows costs a read of every page on
        each write the drain commits. The row count and the admission figures come
        from the cache's own rows less the old blocks plus the new ones. Only the
        full load (`_load_all_rows`) reads the whole table.
        """
        with contextlib.ExitStack() as allocations:
            prepare_started = time.perf_counter_ns()
            try:
                conn = self._connect()
                try:
                    conn.execute("BEGIN")
                    try:
                        delta = self._sidecar_delta(conn, c)
                        if delta is None:
                            return None
                        (epoch, gen, instance), changed = delta
                        # The rows these paths hold in the cached matrix, found without reading the table.
                        old_blocks = {
                            path: sidecar_store.file_block(c.metadata, path, key=itemgetter(0))
                            for path in set(changed)
                        }
                        old_rows = sum(hi - lo for lo, hi in old_blocks.values())
                        path_bytes = 0
                        reservation = None
                        if c.passage_admitted:
                            changed_rows, changed_bytes, changed_path_bytes = conn.execute(
                                "SELECT COUNT(*), COALESCE(SUM(length(vector)), 0), "
                                "COALESCE(SUM(length(CAST(file_path AS BLOB))), 0) FROM chunks "
                                "WHERE file_path IN (SELECT value FROM json_each(?))",
                                (json.dumps(changed),),
                            ).fetchone()
                            rows_after = len(c.metadata) - old_rows + changed_rows
                            path_bytes = c.path_bytes + changed_path_bytes - sum(
                                (hi - lo) * len(path.encode()) for path, (lo, hi) in old_blocks.items()
                            )
                            # Fetched blobs and replacement stacks overlap the final concatenation.
                            numerical = rows_after * c.matrix.shape[1] * 4 + 2 * changed_bytes
                            reservation = allocations.enter_context(passage_matrix._BUDGET.reserve(
                                numerical,
                                numerical + passage_matrix.metadata_bytes(rows_after, path_bytes)
                                + changed_rows * 320 + len(c.metadata) * 16,
                            ))
                        replacements: dict[
                            str, tuple[list[tuple[str, int]], np.ndarray | None]
                        ] = {}
                        for path in changed:
                            rows = conn.execute(
                                "SELECT chunk_idx, vector FROM chunks "
                                "WHERE file_path = ? ORDER BY chunk_idx",
                                (path,),
                            ).fetchall()
                            key = sys.intern(path)
                            replacements[key] = (
                                [(key, idx) for idx, _blob in rows],
                                np.stack(
                                    [np.frombuffer(blob, dtype=np.float32) for _idx, blob in rows],
                                    axis=0,
                                )
                                if rows
                                else None,
                            )
                            if reservation is not None and replacements[key][1] is not None:
                                reservation.retain(replacements[key][1])
                            del rows
                    finally:
                        conn.rollback()  # read-only txn — release the snapshot
                finally:
                    conn.close()
            finally:
                fields["prepare_us"] = (time.perf_counter_ns() - prepare_started) // 1000
            fields["paths"] = len(replacements)
            fields["rows"] = len(c.metadata) - old_rows + sum(len(meta) for meta, _vecs in replacements.values())
            splice_started = time.perf_counter_ns()
            try:
                metadata, matrix = _splice_path_blocks(c.metadata, c.matrix, replacements)
                if reservation is not None:
                    reservation.retain(matrix)
            finally:
                fields["splice_us"] = (time.perf_counter_ns() - splice_started) // 1000
            log.info(
                "embedding matrix catch-up: reason=%s paths=%d rows=%d gen=%d epoch=%d "
                "cached_gen=%d delta=%d",
                sidecar_store.CATCHUP_REASON,
                len(replacements),
                len(metadata),
                gen,
                epoch,
                c.generation,
                gen - c.generation,
            )
            if reservation is not None:
                del replacements
            return _EmbCache(
                epoch, gen, instance, c.mtime, c.recall_policy_identity, metadata, matrix, c.space,
                passage_admitted=c.passage_admitted, path_bytes=path_bytes,
            )

    def _load_all_rows(
        self, policy_identity: tuple[str, str] | None = None, *, admit_passage: bool = False
    ) -> _EmbCache:
        """Load one serving snapshot directly into its final float32 matrix."""
        with contextlib.ExitStack() as allocations:
            with call_spans.span("embeddings.matrix_load.policy"):
                if policy_identity is None:
                    from . import recall_policy

                    policy_identity = recall_policy.recall_policy_identity(self.vault_root)
            with call_spans.span("embeddings.matrix_load.connect"):
                conn = self._connect()
            try:
                with call_spans.span("embeddings.matrix_load.snapshot"):
                    conn.execute("BEGIN")
                try:
                    with call_spans.span("embeddings.matrix_load.snapshot"):
                        snapshot_token = self._build_token(conn)
                        epoch, gen, instance = snapshot_token[:3]
                        identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
                        width = identity.dim if identity is not None else recall_space.current_dim()
                        count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                        reservation = None
                        path_bytes = 0
                        if admit_passage:
                            path_bytes = conn.execute(
                                "SELECT COALESCE(SUM(length(CAST(file_path AS BLOB))), 0) FROM chunks"
                            ).fetchone()[0]
                            # Streaming holds one fetched vector blob beside the final matrix.
                            numerical = (count + 1) * width * 4
                            reservation = allocations.enter_context(passage_matrix._BUDGET.reserve(
                                numerical, numerical + passage_matrix.metadata_bytes(count, path_bytes)
                            ))
                    with call_spans.span("embeddings.matrix_load.allocate"):
                        matrix = np.empty((count, width), dtype=np.float32)
                        if reservation is not None:
                            reservation.retain(matrix)
                        metadata: list[tuple[str, int]] = []
                    fields = {"expected_rows": count, "width_sum": width}
                    # Never while this thread holds `_lock`: a reader waits on it. The read snapshot is not
                    # a lock, so a bulk pass may pause on it.
                    may_yield = not self._lock._is_owned()
                    # The span counts the pauses for a request as work; `waited_ms` takes them apart.
                    with call_spans.span("embeddings.matrix_load.rows", fields), foreground_priority.recording_waits(fields):
                        try:
                            cursor = conn.execute(
                                "SELECT file_path, chunk_idx, vector FROM chunks ORDER BY file_path, chunk_idx"
                            )
                            for fp, idx, blob in cursor:
                                if len(blob) != width * np.dtype(np.float32).itemsize:
                                    raise ValueError("embedding row width differs from stored space")
                                if len(metadata) >= count:
                                    raise ValueError("embedding row count differs from snapshot")
                                matrix[len(metadata)] = np.frombuffer(blob, dtype=np.float32)
                                del blob  # Release this vector before the next cursor fetch.
                                metadata.append((sys.intern(fp), idx))
                                if not len(metadata) % MATRIX_LOAD_YIELD_ROWS:
                                    foreground_priority.check_stopped()
                                    if may_yield:
                                        foreground_priority.yield_in_bulk()
                            if len(metadata) != count:
                                raise ValueError("embedding row count differs from snapshot")
                        finally:
                            fields["rows"] = len(metadata)
                            fields["vector_bytes"] = len(metadata) * width * np.dtype(np.float32).itemsize
                finally:
                    with call_spans.span("embeddings.matrix_load.release"):
                        conn.rollback()
            finally:
                with call_spans.span("embeddings.matrix_load.release"):
                    conn.close()
            with call_spans.span("embeddings.matrix_load.finalize"):
                self._observe_identity(identity, snapshot_token)
                try:
                    mtime = self.path.stat().st_mtime
                except OSError:
                    mtime = 0.0
                return _EmbCache(
                    epoch, gen, instance, mtime, policy_identity, metadata, matrix, identity,
                    passage_admitted=admit_passage, path_bytes=path_bytes,
                )

    def search(
        self,
        query_vec: np.ndarray,
        k: int,
        *,
        allowed_paths: set[str] | None = None,
        encoded_for: Any = _UNSPECIFIED_SPACE,
        defer_cold_load: bool = False,
        incomplete_out: list[str] | None = None,
        floor: str = "released_pages",
        population_out: list[np.ndarray] | None = None,
    ) -> list[tuple[str, int, str, float]]:
        """Top-k chunks with eager text, preserving the ordinary search API; its options match `select_chunks`."""
        return cast(list[tuple[str, int, str, float]], self._search(
            query_vec, k, allowed_paths=allowed_paths, encoded_for=encoded_for,
            defer_cold_load=defer_cold_load, incomplete_out=incomplete_out, floor=floor,
            population_out=population_out,
        ))

    @property
    def chunk_scoring_mode(self) -> str:
        """Name the existing backend that selects chunks for this resource profile."""
        # These are the two scoring backend names, not classifications of content.
        return "disk" if cloud_cell.resource_policy() == "service-v1" else "resident"

    def select_chunks(
        self, query_vec: np.ndarray, k: int, *, allowed_paths: set[str] | None = None,
        encoded_for: Any = _UNSPECIFIED_SPACE, defer_cold_load: bool = False,
        incomplete_out: list[str] | None = None, floor: str = "released_pages",
        population_out: list[np.ndarray] | None = None,
    ) -> list[tuple[str, int, str | ChunkRef, float]]:
        """Keep modern passages as references until final evidence selection.

        Generation-zero snapshots retain eager text: a cached legacy matrix
        has no durable token, and a different scorer can change tied winners.
        `population_out`, when given, receives the scores of every admitted row when a matrix scan scored them.
        """
        return self._search(
            query_vec, k, allowed_paths=allowed_paths, encoded_for=encoded_for,
            defer_cold_load=defer_cold_load, defer_text=True, incomplete_out=incomplete_out,
            floor=floor, population_out=population_out,
        )

    def page_scorer(self, floor: str = "released_pages", *, openings: bool = False) -> PageScorer | None:
        """A scorer bound to the matrix that serves now, or None when no resident matrix serves this profile.

        Scoring through it costs O(scored pages' chunks), not O(vault): it scores only those pages' rows, where
        `_search` scores the whole matrix and masks afterwards. A page `_search` would mask scores nothing: one a
        lagging matrix holds stale rows for, or the store does not vouch for. It never loads the matrix on the
        calling thread: a cold one starts the one background load and raises `recall_space.CorpusMatrixCold`.
        The disk-scoring profile keeps no matrix, so it answers None before reading what the store withholds.
        `floor` is the page cut a filtering caller reads at, as in `_search`. `openings` also scores the pages of
        which only the opening is encoded, as `_search` does; without it they score nothing.
        """
        resident = self.require_resident_matrix()
        if resident is None:
            return None
        withheld = self._withheld()
        if withheld.everything:
            return None
        withheld = withheld.without_openings() if openings else withheld
        return PageScorer(resident, frozenset(withheld.paths), self._cut(floor))

    def best_chunks(
        self, query_vec: np.ndarray, paths: Iterable[str], *, floor: str = "released_pages",
    ) -> dict[str, tuple[float, ChunkRef, int]] | None:
        """Each given page's best row as `(score, ChunkRef, rows)`, scored by bisection (`page_scorer`).

        None when no resident matrix with durable chunk proofs serves: the disk profile, or a generation-zero cache.
        """
        scorer = self.page_scorer(floor, openings=True)
        if scorer is None or scorer.resident.generation <= 0:
            return None
        resident = scorer.resident
        return scorer.best_refs(
            query_vec, paths, ChunkProof(self, (resident.epoch, resident.generation, resident.instance), resident.space),
        )


    def select_passage_chunks(
        self, query_vec: np.ndarray, k: int, *, allowed_paths: set[str] | None = None,
        encoded_for: Any = _UNSPECIFIED_SPACE, lexical_query: str | None = None,
    ) -> ChunkSelection:
        """Prefer a current admitted matrix; otherwise use disk without waiting.

        With `lexical_query`, the top `k` lexical hits of `allowed_paths` are read on the
        connection and in the snapshot whose token the dense hits carry, and are returned
        as `lexical`. When the terms do not cover that snapshot, `select_passage_terms`
        decides whether this request can make them whole.
        """
        from . import recall_policy

        fusing = lexical_query is not None and self.path.exists()
        if fusing and allowed_paths is None:
            raise ValueError("a lexical passage selection needs its allowed paths")
        policy = (
            recall_policy.recall_policy_identity(self.vault_root) if passage_matrix.ceiling() else None
        )
        withheld = self._withheld()
        eligible = set(allowed_paths) - withheld.paths if fusing else set()
        lexical: list[tuple[str, int, ChunkRef, float]] | None = None
        resident = None
        if fusing and policy is not None and not withheld.everything:
            # Read-only, as `chunk_inventory` reads: this ranks and serves no text. The one
            # token it reads proves the matrix current and the lexical hits.
            conn = _sqlite_connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
            try:
                conn.execute("BEGIN")
                token = self._build_token(conn)
                resident = self._admitted_resident(policy, token)
                if resident is not None:
                    lexical = self._passage_terms_at(
                        conn, token, resident.space, lexical_query, k, eligible
                    )
            finally:
                conn.rollback()
                conn.close()
        else:
            resident = self._admitted_resident(policy)
        # These are the scoring backend's fixed protocol names, not content categories.
        mode = "resident" if resident is not None else "disk"
        if withheld.everything:
            return ChunkSelection([], mode, [] if fusing else None)
        if resident is not None:
            hits = self._score_chunks(
                query_vec, k, resident.metadata, resident.matrix, resident=resident,
                allowed_paths=allowed_paths, withheld=withheld, encoded_for=encoded_for,
                defer_text=True,
            )
        else:
            def lexical_stage(conn: sqlite3.Connection, token: tuple[int, ...], space: Any) -> None:
                nonlocal lexical
                lexical = self._passage_terms_at(conn, token, space, lexical_query, k, eligible)

            self.prepare_passage_matrix()
            with foreground_priority.foreground():
                hits = self._disk_score(
                    [query_vec], k,
                    admits=lambda path: path not in withheld and (
                        allowed_paths is None or path in allowed_paths
                    ),
                    encoded_for=encoded_for, hydrate=True, defer_text=True,
                    in_snapshot=lexical_stage if fusing else None,
                )[0]
        if fusing and lexical is None:
            lexical = self.select_passage_terms(lexical_query, k, allowed_paths=allowed_paths)
        return ChunkSelection(hits, mode, lexical)

    def _admitted_resident(
        self, policy: tuple[str, str] | None, token: tuple[int, ...] | None = None,
    ) -> _EmbCache | None:
        """The current matrix when passage search may score it, else None."""
        if policy is None:
            return None
        resident = self._serve_resident(policy, nonblocking=True, token=token)
        return resident if resident is not None and resident.passage_admitted else None

    def _passage_terms_at(
        self, conn: sqlite3.Connection, token: tuple[int, ...], space: Any,
        query: str, k: int, eligible: AbstractSet[str],
    ) -> list[tuple[str, int, ChunkRef, float]] | None:
        """Lexical hits under a proof of the caller's snapshot at `token`, or None when the
        terms do not cover that snapshot."""
        if token[1] <= 0 or not passage_terms.covered(conn, token[1]):
            return None
        proof = ChunkProof(self, token[:3], space)
        counts = self._terms_counts
        if counts is None or counts.token != proof.token:
            counts = passage_terms.Counts(conn, proof.token)
            self._terms_counts = counts
        with foreground_priority.foreground():
            rows = passage_terms.select(conn, query, k, eligible, counts)
        return [(path, chunk, ChunkRef(proof, path, chunk), score) for path, chunk, score in rows]

    def select_passage_terms(
        self, query: str, k: int, *, allowed_paths: AbstractSet[str],
    ) -> list[tuple[str, int, ChunkRef, float]] | None:
        """Lexical passage hits under a chunk proof, or None while the terms table is not whole.

        A sidecar of at most one backfill batch is made whole inline; a larger one starts
        the background backfill, and the caller ranks without lexical matching meanwhile.
        After a failed backfill, neither runs again until the retry delay has passed.
        """
        if not self.path.exists():
            return None
        withheld = self._withheld()
        if withheld.everything:
            return []
        eligible = set(allowed_paths) - withheld.paths
        for attempt in range(2):
            # Read-only, as `chunk_inventory` reads: this ranks and serves no text. Each
            # passage's text is read again, under the proof, by `matching_chunks`.
            conn = _sqlite_connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
            try:
                conn.execute("BEGIN")
                token = self._build_token(conn)
                hits = self._passage_terms_at(
                    conn, token, recall_space.read_identity(conn, tables=_VECTOR_TABLES),
                    query, k, eligible,
                )
                if hits is not None:
                    return hits
                rows_held = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
            finally:
                conn.rollback()
                conn.close()
            if attempt or rows_held > passage_terms.BACKFILL_ROWS or self._terms_backing_off():
                break
            self._backfill_passage_terms()
        self.prepare_passage_terms()
        return None

    def prepare_passage_terms(self) -> threading.Thread | None:
        """Start the one background lexical backfill, or return the one running."""
        from . import managed_stop

        if not self.path.exists():
            return None
        with self._terms_lock:
            running = self._terms_backfill
            if running is not None and running.is_alive():
                return running
            self._terms_held = False
            if self._terms_backing_off():
                return None
            running = managed_stop.start_work_thread(
                self._run_terms_backfill, name="exomem-passage-terms",
            )
            if running is None:
                self._terms_held = True
            self._terms_backfill = running
            return running

    def passage_terms_failed(self) -> bool:
        """Whether the last lexical backfill failed; the next waits out the retry delay."""
        return self._terms_failed_at is not None

    def _terms_backing_off(self) -> bool:
        # A failing backfill rescans every row, so a request does not restart it at once.
        failed_at = self._terms_failed_at
        return failed_at is not None and time.monotonic() - failed_at < MATRIX_LOAD_RETRY_SECONDS

    def _run_terms_backfill(self) -> None:
        """The background backfill. It ends after the batch it is writing once a managed stop waits, and the
        next one goes on from there; that end counts as no failure."""
        from . import managed_stop

        try:
            with foreground_priority.cancellable(managed_stop.work_stop()):
                self._backfill_passage_terms()
        except foreground_priority.BulkCancelled:
            self._terms_held = True
            log.info("passage terms backfill paused after its last batch: a managed stop waits")

    def _backfill_passage_terms(self) -> None:
        try:
            conn = self._connect()
            try:
                passage_terms.backfill(conn, CHUNK_PATH_LOG)
            finally:
                conn.close()
        except (sqlite3.Error, OSError, OpError) as error:
            self._terms_failed_at = time.monotonic()
            log.warning("passage terms backfill failed: %s", error)
            return
        self._terms_failed_at = None

    def _search(
        self, query_vec: np.ndarray, k: int, *, allowed_paths: set[str] | None = None,
        encoded_for: Any = _UNSPECIFIED_SPACE, defer_cold_load: bool = False,
        defer_text: bool = False, incomplete_out: list[str] | None = None,
        floor: str = "released_pages", population_out: list[np.ndarray] | None = None,
    ) -> list[tuple[str, int, str | ChunkRef, float]]:
        """Top-k chunk hits: list of `(file_path, chunk_idx, chunk_text, score)`.

        Backend ladder: vec0 KNN in the sidecar when available (full-precision by
        default — exact, rank-identical to the scan below; binary+rescore when
        `EVERMATTER_VEC_QUANT=binary`), otherwise the in-memory numpy scan. Every vec
        failure mode falls through to the scan — search never breaks on vec0.

        Under an allowed-paths filter the scan SCORES FIRST AND MASKS SECOND:
        one BLAS pass over the whole cached matrix, then `-inf` onto the
        ineligible rows' scores. Slicing the matrix instead (`matrix[keep]`)
        fancy-indexed a fresh copy of most of a ~200 MB matrix on every single
        recall, which the matmul then had to read back — the memcpy issue #951
        measured, and the reason a semantic recall cost ~10x a keyword one with
        the GPU idle. Masking is behaviour-identical rather than approximate: an
        ineligible row scores `-inf` and `k_eff` is clamped to the eligible
        count, so `argpartition` provably cannot reach a masked row.

        A filtering caller's page cut at `floor` (D9) masks the rows of every page that it leaves out the same way,
        before the top-k: `find`'s ranking lane reads at `named_pages`, every other reader at `released_pages`.
        """
        withheld = self._withheld()
        if withheld.everything:
            if incomplete_out is not None:
                # The unit lane's witness: an empty answer here proves nothing, so it is no miss.
                incomplete_out.append(".")
            return []
        cut = self._cut(floor)

        def admitted(path: str) -> bool:
            return (allowed_paths is None or path in allowed_paths) and (cut is None or cut.keeps(path))

        if incomplete_out is not None and (gap := next(filter(admitted, withheld.paths), None)) is not None:
            # A page whose rows the store does not vouch for is a gap in this lane, not a miss.
            incomplete_out.append(gap)
        # The one row of a page that has only its opening is a hit like any other.
        withheld = withheld.without_openings()
        if self.chunk_scoring_mode == "disk":
            # SQLite row fetches release the GIL; cooperative bulk graph work
            # must yield during this read-only scan, which never waits on it.
            # Batched advisory scoring marks only its actual foreground caller.
            with foreground_priority.foreground():
                return self._disk_score(
                    [query_vec],
                    k,
                    admits=lambda path: path not in withheld and admitted(path),
                    encoded_for=encoded_for,
                    hydrate=True,
                    defer_text=defer_text,
                )[0]
        if allowed_paths is None and not withheld and cut is None and population_out is None:
            vec_hits = (
                self._vec_search(query_vec, k, defer_text=True, encoded_for=encoded_for)
                if defer_text else self._vec_search(query_vec, k)
            )
            if vec_hits is not None:
                return vec_hits
        resident = self.require_resident_matrix() if defer_cold_load else None
        if defer_text:
            resident = resident if resident is not None else self._all_vector_snapshot()
            if resident is None:
                return []
            metadata, matrix = resident.metadata, resident.matrix
        else:
            # Ordinary search retains the public matrix-provider seam. Only
            # deferred passages need the immutable cache object as their proof.
            metadata, matrix = (
                (resident.metadata, resident.matrix) if resident is not None else self.all_vectors()
            )
        return self._score_chunks(
            query_vec, k, metadata, matrix, resident=resident, allowed_paths=allowed_paths,
            withheld=withheld, encoded_for=encoded_for, defer_text=defer_text, cut=cut,
            population_out=population_out,
        )

    def _score_chunks(
        self, query_vec: np.ndarray, k: int, metadata: list[tuple[str, int]],
        matrix: np.ndarray, *, resident: _EmbCache | None,
        allowed_paths: set[str] | None, withheld: Withheld,
        encoded_for: Any, defer_text: bool, cut: SidecarCut | None = None,
        population_out: list[np.ndarray] | None = None,
    ) -> list[tuple[str, int, str | ChunkRef, float]]:
        """Score one immutable matrix through the ordinary masks and chunk proofs.

        `population_out` receives the scores of the rows the masks admit, before the top-k: the population a caller
        calibrates chance against (`chance_band.chance_floor`). It costs one masked copy, made only when asked.
        """
        if not metadata:
            return []
        if defer_text and encoded_for is not _UNSPECIFIED_SPACE:
            recall_space.require_same_space(SimpleNamespace(identity=resident.space), encoded_for, query_vec)
        mask: np.ndarray | None = None
        # The ceiling on how many rows may be returned. Under a filter it is the
        # ELIGIBLE count, never the row count: `argpartition` over the full score
        # array will return `k` rows whatever the mask says, so an unclamped
        # `k_eff` pads the answer with masked `-inf` rows as soon as fewer than
        # `k` survive the filter — and returns a whole top-k when none do.
        k_ceiling = len(metadata)
        if allowed_paths is not None:
            mask, k_ceiling = self._eligibility_mask(metadata, allowed_paths)
        if cut is not None:
            # `&` makes a new array; neither memoized mask is changed in place, as requests share them.
            kept = self._cut_mask(metadata, cut)
            mask = kept if mask is None else mask & kept
            k_ceiling = int(np.count_nonzero(mask))
        lagging = resident is not None and resident.stale_paths is not None
        if lagging and resident.stale_paths:
            # A lagging matrix still holds the old rows of a path the sidecar has
            # since rewritten. Eligibility is a governance boundary, so those
            # rows score -inf exactly like an inadmissible path's.
            mask, k_ceiling = self._without_paths(metadata, mask, resident.stale_paths)
        if withheld:
            # A store-mode vault's store does not vouch for these pages' rows, so they score -inf
            # exactly like the stale rows above (the vec0 scan cannot mask, so it was skipped).
            mask, k_ceiling = self._without_paths(metadata, mask, withheld.paths)
        k_eff = min(k, k_ceiling)
        if k_eff <= 0:
            return []
        # query_vec is (768,) normalized; matrix is (N, 768) normalized.
        scores = matrix @ query_vec.astype(np.float32, copy=False)
        if population_out is not None:
            population_out.append(scores if mask is None else scores[mask])
        if mask is not None:
            scores = np.where(mask, scores, -np.inf)
        # argpartition is O(N), then sort the top-k slice.
        top_idx = np.argpartition(-scores, k_eff - 1)[:k_eff]
        if mask is not None and not bool(mask[top_idx].all()):
            # An ineligible row won a slot, which masking alone cannot prevent:
            # `-(-inf)` is `+inf`, and numpy orders NaN ABOVE `+inf`, so when the
            # query embeds to NaN (a zero-norm or broken vector) every eligible
            # score is NaN and the masked rows partition first. Reachable only
            # with non-finite scores, but eligibility is a governance boundary
            # rather than a ranking preference, so it must not depend on
            # arithmetic holding. Fall back to selecting among the eligible rows
            # only — the pre-#951 computation exactly, on the rows it would have
            # had — which restores both the row and its true score.
            eligible_idx = np.flatnonzero(mask)
            sub = scores[eligible_idx]
            top_idx = eligible_idx[np.argpartition(-sub, k_eff - 1)[:k_eff]]
        top_idx = top_idx[np.argsort(-scores[top_idx])]
        top = [(metadata[i][0], metadata[i][1], float(scores[i])) for i in top_idx]
        if defer_text and resident.generation > 0:
            proof = ChunkProof(self, (resident.epoch, resident.generation, resident.instance), resident.space)
            return [(fp, ci, ChunkRef(proof, fp, ci), score) for fp, ci, score in top]
        # numpy-lite: hydrate only the winners' texts (PK point-lookups).
        if lagging and resident.generation > 0:
            # The proof refuses text for a path rewritten after this matrix, and a
            # hit without proven text is dropped: its row is not this path's now.
            proof = ChunkProof(self, (resident.epoch, resident.generation, resident.instance), resident.space)
            try:
                texts = self._texts_for([(fp, ci) for fp, ci, _ in top], proof=proof)
            except Exception as e:  # noqa: BLE001 — unproven rows are not served
                log.warning("chunk-text fetch failed (%s); dropping unproven hits", e)
                texts = {}
            return [(fp, ci, texts[(fp, ci)], score) for fp, ci, score in top if (fp, ci) in texts]
        try:
            texts = self._texts_for([(fp, ci) for fp, ci, _ in top])
        except Exception as e:  # noqa: BLE001 — text hydration must never break search
            log.warning("chunk-text fetch failed (%s); returning hits without text", e)
            texts = {}
        return [(fp, ci, texts.get((fp, ci), ""), score) for fp, ci, score in top]

    def search_many(
        self,
        query_vecs: np.ndarray,
        k: int,
        *,
        admits: Callable[[str], bool],
        encoded_for: Any = _UNSPECIFIED_SPACE,
        defer_cold_load: bool = False,
    ) -> list[list[tuple[str, int, float]]]:
        """Top-k eligible chunk rows for each query row: `(file_path, chunk_idx, score)`.

        Each list is what `search(query, k, allowed_paths=A)` returns for that
        row, up to the choice and order among exactly tied scores, where
        `admits(file_path)` is membership in `A`: the `k` best rows whose file
        is admitted, best first, fewer only when fewer are admitted. Two things
        make it cheaper for a caller holding many queries, which is the write
        advisory scoring every chunk of a draft. The matrix is read once per
        block of `SEARCH_MANY_BLOCK` queries, in one product for the block,
        rather than once per query, and no chunk text is hydrated. And
        eligibility is asked only of files whose rows reach a query's candidate
        window, each file once, so the caller need not enumerate its whole
        eligible set to probe a few dozen of them.

        Exact, not approximate: a query's window holds its highest-scoring rows,
        so the first `k` admitted rows in window order are its top `k` admitted
        rows overall; the window widens until `k` are found or every row has
        been considered. Scores agree with `search` to the BLAS kernel wobble
        the #951 note measured, and a non-finite score sorts last exactly as
        `search`'s guarded selection leaves it.

        `defer_cold_load` behaves as in `search`: a cold matrix starts the one
        background load and raises `recall_space.CorpusMatrixCold`.
        """
        withheld = self._withheld()
        if withheld.everything:
            return [[] for _ in range(len(np.atleast_2d(query_vecs)))]
        # A filtering writer's advisory names pages in its reply, so its page cut leaves out each page that the
        # caller may not see before any row takes a place in the top-k (D9). A drain with no request has no cut.
        cut = self._cut("released_pages")

        def without_withheld(path: str) -> bool:
            return path not in withheld and (cut is None or cut.keeps(path)) and admits(path)

        visible = without_withheld if withheld or cut is not None else admits
        if cloud_cell.resource_policy() == "service-v1":
            # An advisory may be inline in a save or receipt-owned background
            # work. Prioritize only this vault's foreground caller, and only
            # the read-only scan: never a model wait or a component drain.
            with (
                foreground_priority.foreground()
                if foreground_activity.foreground_active_on_this_thread(self.vault_root)
                else contextlib.nullcontext()
            ):
                return [
                    [(path, chunk, score) for path, chunk, _text, score in hits]
                    for hits in self._disk_score(
                        query_vecs, k, admits=visible, encoded_for=encoded_for
                    )
                ]
        resident = self.require_resident_matrix() if defer_cold_load else None
        metadata, matrix = (
            (resident.metadata, resident.matrix) if resident is not None else self.all_vectors()
        )
        queries = np.asarray(query_vecs, dtype=np.float32).reshape(-1, matrix.shape[1])
        if not len(queries):
            return []
        if not metadata or k <= 0:
            return [[] for _ in range(len(queries))]
        verdicts: dict[str, bool] = {}
        # A lagging matrix still holds the old rows of a path the sidecar has
        # since rewritten; no such row is a candidate.
        stale = resident.stale_paths if resident is not None and resident.stale_paths else ()

        def admitted(row: int) -> bool:
            file_path = metadata[row][0]
            verdict = verdicts.get(file_path)
            if verdict is None:
                verdict = verdicts[file_path] = file_path not in stale and bool(visible(file_path))
            return verdict

        answers: list[list[tuple[str, int, float]]] = []
        total = len(metadata)
        for start in range(0, len(queries), SEARCH_MANY_BLOCK):
            # `matrix @ q.T`, not `q @ matrix.T`: the same scores, but with the
            # tall matrix leading OpenBLAS ran a 64-query block ~1.8x faster
            # (measured at 58k rows under a 2-CPU quota). Rows of the transposed
            # view are strided; `_top_admitted` reads each one once.
            block = (matrix @ queries[start : start + SEARCH_MANY_BLOCK].T).T
            answers.extend(_top_admitted(row, k, total, admitted, metadata) for row in block)
            # Released before the next product, so two blocks are never alive at once.
            del block
        return answers

    def chunk_count(self) -> int:
        """Count stored chunk rows without warming their vectors."""
        if not self.path.exists():
            return 0
        conn = self._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        finally:
            conn.close()

    def _disk_score(
        self, query_vecs, k: int, *, admits: Callable[[str], bool],
        encoded_for: Any = _UNSPECIFIED_SPACE, hydrate: bool = False,
        defer_text: bool = False,
        in_snapshot: Callable[[sqlite3.Connection, tuple[int, ...], Any], None] | None = None,
    ) -> list[list[tuple[str, int, str | ChunkRef, float]]]:
        """Exact eligible top-k with bounded vectors and one scoring snapshot.

        `in_snapshot` runs once in that snapshot, with its connection, token and space.
        """
        if not self.path.exists():
            return [[] for _ in query_vecs]
        # Fixed phase names form the disk-scoring instrumentation protocol.
        with call_spans.span("embeddings.disk_score.connect"):
            conn = self._connect()
        try:
            with call_spans.span("embeddings.disk_score.snapshot"):
                conn.execute("BEGIN")
                token = self._build_token(conn)
                identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
                width = identity.dim if identity is not None else recall_space.current_dim()
                queries = np.asarray(query_vecs, dtype=np.float32).reshape(-1, width)
                if encoded_for is not _UNSPECIFIED_SPACE and len(queries):
                    recall_space.require_same_space(SimpleNamespace(identity=identity), encoded_for, queries[0])
                self._observe_identity(identity, token)
                proof = ChunkProof(self, token[:3], identity) if defer_text and token[1] > 0 else None
            if in_snapshot is not None:
                in_snapshot(conn, token, identity)
            answers: list[list[tuple[str, int, float]]] = [[] for _ in queries]
            if k <= 0:
                return [[] for _ in queries]
            for start in range(0, len(queries), SEARCH_MANY_BLOCK):
                with call_spans.span("embeddings.disk_score.fetch"):
                    # Physical order avoids a table lookup per secondary-index row.
                    cursor = conn.execute(
                        "SELECT file_path, chunk_idx, vector FROM chunks ORDER BY rowid"
                    )
                while True:
                    with call_spans.span("embeddings.disk_score.fetch"):
                        rows = cursor.fetchmany(self.DISK_BLOCK_ROWS)
                    if not rows:
                        break
                    fields = {"rows": 0, "vector_bytes": 0}
                    with call_spans.span("embeddings.disk_score.decode", fields):
                        matrix = np.empty((len(rows), width), dtype=np.float32)
                        metadata = []
                        for n, (path, chunk, blob) in enumerate(rows):
                            if not isinstance(blob, bytes) or len(blob) != width * 4:
                                raise ValueError("embedding row width differs from stored space")
                            matrix[n] = np.frombuffer(blob, dtype=np.float32)
                            metadata.append((path, chunk))
                            fields["rows"] += 1
                            fields["vector_bytes"] += len(blob)
                    with call_spans.span("embeddings.disk_score.score"):
                        block = (matrix @ queries[start:start + SEARCH_MANY_BLOCK].T).T
                    with call_spans.span("embeddings.disk_score.select"):
                        # Only this block's candidate verdicts live across queries.
                        verdicts: dict[str, bool] = {}
                        def admitted(row: int, metadata=metadata, verdicts=verdicts) -> bool:
                            path = metadata[row][0]
                            if path not in verdicts:
                                verdicts[path] = bool(admits(path))
                            return verdicts[path]
                        for n, scores in enumerate(block, start):
                            winners = _top_admitted(scores, min(k, len(rows)), len(rows), admitted, metadata)
                            merged = answers[n] + winners
                            # Stable sort preserves the existing score/tie contract.
                            merged.sort(key=lambda hit: (np.isnan(hit[2]), -hit[2]))
                            answers[n] = merged[:k]
                    del matrix, block, rows
            with call_spans.span("embeddings.disk_score.hydrate"):
                result = []
                for hits in answers:
                    hydrated = []
                    for path, chunk, score in hits:
                        text: str | ChunkRef = ""
                        if proof is not None:
                            text = ChunkRef(proof, path, chunk)
                        elif hydrate:
                            text = conn.execute(
                                "SELECT chunk_text FROM chunks WHERE file_path=? AND chunk_idx=?",
                                (path, chunk),
                            ).fetchone()[0]
                        hydrated.append((path, chunk, text, score))
                    result.append(hydrated)
            return result
        finally:
            with call_spans.span("embeddings.disk_score.release"):
                conn.rollback()
                conn.close()

    def pairwise_current_chunks(
        self, wanted: dict[str, list[str]],
    ) -> tuple[dict[frozenset[str], float], set[str]]:
        """Exact selected-parent coverage and blocked cosine maxima, no corpus cache."""
        if not self.path.exists():
            return {}, set()
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            width = identity.dim if identity is not None else recall_space.current_dim()
            covered: set[str] = set()
            for path, chunks in wanted.items():
                count = 0
                exact = True
                for chunk, text, size in conn.execute(
                    "SELECT chunk_idx, chunk_text, length(vector) FROM chunks "
                    "WHERE file_path=? ORDER BY chunk_idx", (path,),
                ):
                    if count >= len(chunks) or chunk != count or text != chunks[count] or size != width * 4:
                        exact = False
                        break
                    count += 1
                if exact and count == len(chunks) and count:
                    covered.add(path)

            def blocks(path: str):
                cursor = conn.execute(
                    "SELECT vector FROM chunks WHERE file_path=? ORDER BY chunk_idx", (path,),
                )
                while rows := cursor.fetchmany(self.PAIRWISE_BLOCK_ROWS):
                    matrix = np.empty((len(rows), width), dtype=np.float32)
                    for n, (blob,) in enumerate(rows):
                        matrix[n] = np.frombuffer(blob, dtype=np.float32)
                    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                    matrix /= np.maximum(norms, 1e-12)
                    yield matrix

            best: dict[frozenset[str], float] = {}
            names = sorted(covered)
            for n, a in enumerate(names):
                for b in names[n + 1:]:
                    maximum = -np.inf
                    for first in blocks(a):
                        for second in blocks(b):
                            maximum = np.maximum(maximum, (first @ second.T).max())
                    best[frozenset((a, b))] = float(maximum)
            return best, covered
        finally:
            conn.rollback()
            conn.close()

    @staticmethod
    def _without_paths(
        metadata: list[tuple[str, int]], mask: np.ndarray | None, paths: AbstractSet[str]
    ) -> tuple[np.ndarray, int]:
        """`(row_mask, eligible_count)` with every row of `paths` removed from `mask`.

        `mask` None admits every row. Returns a new array: a memoized mask is
        shared between requests and must not change. Each block is located by
        bisection because `metadata` is sorted by file_path (see
        `_splice_path_blocks`), so the Python work is per changed path; the
        only per-row cost is one array copy.
        """
        kept = np.ones(len(metadata), dtype=bool) if mask is None else mask.copy()
        for path in paths:
            kept[bisect_left(metadata, path, key=itemgetter(0)) : bisect_right(
                metadata, path, key=itemgetter(0)
            )] = False
        return kept, int(np.count_nonzero(kept))

    def _eligibility_mask(
        self, metadata: list[tuple[str, int]], allowed_paths: AbstractSet[str]
    ) -> tuple[np.ndarray, int]:
        """`(row_mask, eligible_count)` for `allowed_paths` over `metadata`'s rows.

        Memoized in a single slot (see `_MaskCache` for why the key is the
        metadata list's identity plus the allowed set's CONTENT). `allowed_paths`
        is stable across a session at a given scope, so only the first query
        after a matrix rebuild or a scope change pays the membership pass; the
        rest pay one frozenset compare instead of a `len(metadata)`-iteration
        Python loop that ran on every recall.

        Lock-free on purpose, like `all_vectors()`'s fast path. The slot holds
        one immutable NamedTuple, so a concurrent reader sees either the old
        entry or the new one and never a torn pair, and it re-validates whatever
        it read before trusting it. Two threads racing at different scopes both
        compute a correct mask and one simply wins the slot; the only loss is a
        recomputation. An `unload_cache()` that interleaves with the assignment
        below can leave one memo pinned — the next unload or rebuild clears it,
        and no answer is affected, which is not worth putting a lock on the hot
        path for.
        """
        key = frozenset(allowed_paths)
        cached = self._mask_cache
        if (
            cached is not None
            and cached.metadata is metadata
            and cached.allowed_paths == key
        ):
            return cached.mask, cached.eligible
        # Build from `key`, NOT from `allowed_paths`. The caller's set is mutable
        # and callers do mutate it, so reading it a second time here can cache a
        # mask under a key that does not describe it: snapshot {a}, another thread
        # adds b, the mask admits b, and the entry is filed under {a}. Restoring
        # the set to {a} then serves that stale mask for the rest of the session.
        # Membership on the frozenset costs the same and closes the window.
        mask = np.fromiter(
            (path in key for path, _chunk in metadata),
            dtype=bool,
            count=len(metadata),
        )
        eligible = int(np.count_nonzero(mask))
        self._mask_cache = _MaskCache(metadata, key, mask, eligible)
        return mask, eligible

    def _cut_mask(self, metadata: list[tuple[str, int]], cut: SidecarCut) -> np.ndarray:
        """The row mask of `metadata` that a filtering caller's page cut leaves to serve.

        Memoized in one slot, lock-free like `_eligibility_mask`, under the metadata list's identity and the cut's
        key (`_CutMaskCache`): requests at one revision with one cut pay the membership pass once. The caller must
        not change the array it gets.
        """
        cached = self._cut_mask_cache
        if cached is not None and cached.metadata is metadata and cached.key == cut.key:
            return cached.mask
        mask = np.fromiter((cut.keeps(path) for path, _chunk in metadata), dtype=bool, count=len(metadata))
        self._cut_mask_cache = _CutMaskCache(metadata, cut.key, mask)
        return mask

    def _cut(self, floor: str) -> SidecarCut | None:
        """The request's page cut at `floor` for a filtering caller, or None when the reader keeps its own filter."""
        from .vault_store import read as store_read

        return store_read.sidecar_cut(self.vault_root, floor)

    def search_semantic_units(
        self,
        query_vec: np.ndarray,
        k: int,
        *,
        allowed_unit_refs: set[str] | None = None,
        allowed_parent_paths: set[str] | None = None,
        released_parent_paths: set[str] | None = None,
        validate: bool = True,
        incomplete_out: list[str] | None = None,
        encoded_for: recall_space.SpaceIdentity | None | object = _UNSPECIFIED_SPACE,
    ) -> list[SemanticUnitVectorHit]:
        """Rank selected units from neutral rows and one coverage snapshot.

        Admission precedes scoring; selected suppression, reference filtering and
        deduplication precede result and validation limits. Raw windows widen until
        their omitted-score bound proves the selected prefix, including cutoff ties.

        At the request's deadline it raises `request_budget.StageCut`, which its caller, the
        statement vector lane, catches; without a budget it always finishes.
        """
        if k <= 0 or not self.path.exists():
            return []
        if allowed_unit_refs is not None and not allowed_unit_refs:
            return []
        if allowed_parent_paths is not None and not allowed_parent_paths:
            return []
        withheld = self._withheld()
        if withheld.everything:
            if incomplete_out is not None:
                # The store could not say which pages' rows to trust, so nothing was proved, and an
                # empty answer must not read as a miss. "." is the vault itself, as a witness.
                incomplete_out.append(".")
            return []
        from .governance import egress

        refs = None if allowed_unit_refs is None else frozenset(allowed_unit_refs)
        paths = None if allowed_parent_paths is None else frozenset(allowed_parent_paths)
        released = None if released_parent_paths is None else frozenset(released_parent_paths)
        # A unit serves text, so a filtering caller's `released_pages` cut decides each parent that the store holds
        # (D9). Only a parent outside the store's pages takes the release check, built when the first one asks.
        cut = self._cut("released_pages")
        visible: Callable[[str], bool]
        if cut is None:
            keep = egress.page_release_filter(self.vault_root, pages=paths) if released is None else None
            visible = (lambda _path: True) if keep is None else keep
        elif released is None:
            built: list[Callable[[str], bool] | None] = []

            def release(path: str) -> bool:
                if not built:
                    built.append(egress.page_release_filter(self.vault_root, pages=paths))
                return built[0] is None or bool(built[0](path))

            visible = functools.partial(cut.admits, check=release)
        else:
            visible = cut.keeps

        def admitted(path: str) -> bool:
            # Between decisions: a page whose decision did not start gets none, so nothing is read as an answer.
            request_budget.stop_at_deadline(UNIT_LANE)
            return (
                (paths is None or path in paths)
                and (released is None or path in released)
                and bool(visible(path))
            )

        def allowed(path: str) -> bool:
            return path not in withheld and admitted(path)

        filtered = refs is not None or paths is not None
        query = query_vec.astype(np.float32, copy=False)
        window = max(k * 4, k + 32) if validate else k
        raw_window = window
        freshness_by_stamp: dict[tuple[str, str, str, int], bool] = {}
        ranked: list[SemanticUnitVectorHit] = []
        walked = 0
        with self._unit_blocks(allowed) as (blocks, conn, coverage, unproved, identity):
            if encoded_for is not _UNSPECIFIED_SPACE:
                recall_space.require_same_space(
                    SimpleNamespace(identity=identity), encoded_for, query
                )
            parents = semantic_index.AdmittedParents(
                lambda wanted: _coverage_records(conn, wanted),
                allowed=allowed,
                interpretations=semantic_index.Interpretations(self.vault_root),
            )
            while True:
                ordered, bound, complete = _unit_top(
                    blocks, query, window, raw_window, parents, refs
                )
                request_budget.stop_at_deadline(UNIT_LANE)
                if not complete and (len(ordered) < window or not ordered[-1][0] >= bound):
                    raw_window *= 4
                    continue
                for score, row in ordered[walked:]:
                    unit_ref, parent_path, generation, source_hash, parser_version, fingerprint = row
                    if validate:
                        stamp = (parent_path, generation, source_hash, parser_version)
                        accepted = freshness_by_stamp.get(stamp)
                        if accepted is None:
                            accepted = semantic_index.validate_parent_record(
                                self.vault_root,
                                parent_path=parent_path,
                                parent_generation_value=generation,
                                parent_source_hash=source_hash,
                                parser_version=parser_version,
                            ).current
                            freshness_by_stamp[stamp] = accepted
                        if not accepted:
                            continue
                    ranked.append(
                        SemanticUnitVectorHit(
                            unit_ref, parent_path, generation, source_hash, parser_version, score,
                            fingerprint,
                        )
                    )
                    if len(ranked) == k:
                        break
                if (
                    len(ranked) == k
                    or not (validate and filtered)
                    or (complete and len(ordered) < window)
                ):
                    break
                walked = len(ordered)
                window *= 4
                raw_window = max(raw_window, window)
            if incomplete_out is not None:
                owed = self._coverage_owed()
                unpublished = (path for path in paths or () if path not in coverage and owed(path))
                witness = next(
                    chain(
                        sorted(parents.unavailable),
                        (
                            path
                            for path in chain(sorted(unproved), unpublished)
                            if parents.allowed(path)
                        ),
                        # A page the store does not vouch for is a gap in this lane, not a miss.
                        (path for path in sorted(withheld.paths) if admitted(path)),
                    ),
                    None,
                )
                if witness is not None:
                    incomplete_out.append(witness)
        return ranked

    def _withheld(self) -> Withheld:
        """The pages whose rows the store does not vouch for: none unless in store mode."""
        from .vault_store import vectors

        return vectors.withheld(self.vault_root, self)

    def _coverage_owed(self) -> Callable[[str], bool]:
        """Whether a publication writes a page a record: the rebuild walk's own rules."""
        from . import access

        walked = index_paths.index_markdown_admitter(self.vault_root)
        return lambda rel_path: (
            index_paths.is_embeddable_path(Path(rel_path))
            and (walked is None or walked(rel_path))
            and access.is_indexable(self.vault_root, rel_path)
        )

    @contextlib.contextmanager
    def _unit_blocks(self, allowed: Callable[[str], bool]) -> Iterator[tuple]:
        """Rows, compact coverage and lazy summaries share one SQLite read snapshot.

        Local queries reuse a neutral resident matrix only under the exact snapshot
        token. `service-v1` rescans ordered blocks and retains no corpus matrix.
        """
        conn = self._connect()
        try:
            token, identity, width = self._unit_snapshot(conn)
            if cloud_cell.resource_policy() != "service-v1":
                waits = 0
                while (cached := self._unit_vectors(conn, token, width)) is None:
                    # The load reads a snapshot of its own, so read the token again after it. Saves that
                    # outrun every wait leave a small change, which this search then reads itself.
                    conn.rollback()
                    waited = waits < CATCHUP_MAX_ROUNDS and self._await_unit_load()
                    waits += 1
                    token, identity, width = self._unit_snapshot(conn)
                    if not waited:
                        self._refresh_unit_matrix(conn, token, width)
                source = tuple((block, _unit_mask(block, allowed)) for block in cached.blocks)
                yield lambda: (source,), conn, cached.coverage, cached.unproved, identity
                return
            coverage, unproved = _unit_coverage(conn, width)

            def blocks() -> Iterator[tuple[_MaskedUnits, ...]]:
                cursor = conn.execute(
                    f"SELECT {_UNIT_COLUMNS} FROM semantic_unit_vectors ORDER BY rowid"
                )
                for block in self._read_unit_blocks(cursor, width):
                    yield ((block, _unit_mask(block, allowed)),)

            yield blocks, conn, coverage, unproved, identity
        finally:
            conn.rollback()
            conn.close()

    def _unit_snapshot(
        self, conn: sqlite3.Connection
    ) -> tuple[tuple[int, int, int, int], recall_space.SpaceIdentity | None, int]:
        """Begin a read transaction; its token, vector space and vector width."""
        conn.execute("BEGIN")
        token = self._build_token(conn)
        identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
        self._observe_identity(identity, token)
        return token, identity, identity.dim if identity is not None else recall_space.current_dim()

    def _unit_vectors(
        self, conn: sqlite3.Connection, token: tuple[int, int, int, int], width: int
    ) -> _UnitCache | None:
        """The neutral matrix and proof at this read transaction's token, or None when it must be loaded."""
        served = self._unit_cache
        if served is None or not _unit_cache_at(served, token, width):
            return None
        self._hits += 1
        return served

    def _await_unit_load(self) -> bool:
        """Wait until the deadline for the one background load, starting it when none runs.

        False when none may run or be waited for: the caller then loads on its own thread.
        Raises what the load raised.
        """
        if self._lock._is_owned():
            return False  # see the lock order
        load = self._start_unit_load()
        if load is None:
            return False
        while not wait_for_futures([load], timeout=_seconds_left()).done:
            request_budget.stop_at_deadline(UNIT_LANE)
        load.result()
        return True

    def _start_unit_load(self, *, full: bool = True) -> Future[None] | None:
        """The background work on the unit matrix, started when none runs; None when none may start."""
        from . import managed_stop

        with self._matrix_load_lock:
            load = self._unit_load
            if load is None or load.done():
                load = Future()
                if managed_stop.start_work_thread(
                    functools.partial(self._load_unit_matrix, load, call_spans.MCP_CALL_TOKEN.get(), full),
                    name="exomem-unit-matrix-load",
                ) is None:
                    return None
                self._unit_load = load
            return load

    def _hand_off_unit_advance(self) -> None:
        """After a batch commits, catch a resident unit matrix up in the background.

        The counterpart of `_hand_off_matrix_advance`: without it, a drain that publishes more
        parents than a search may catch up costs each search a full load. It never starts a full
        load, so a cold matrix stays cold. A search that comes meanwhile waits for this work only.
        """
        if self._unit_cache is not None:
            self._start_unit_load(full=False)

    def _load_unit_matrix(self, load: Future[None], call: str | None, full: bool) -> None:
        """Bring the unit matrix to the sidecar's state for every search that waits on `load`.

        A save that commits meanwhile is caught up before the load ends, but never by a second
        full read; without `full`, by no full read at all. `call` is the call that asked first: its
        phase timings hold the load. A catch-up without `full` gives up once a managed stop waits, because
        no search asked for it. A full load goes on: the search that asked would read every row again on its
        own thread, and the stop would wait longer for that search than for the load.
        """
        from . import managed_stop

        call_spans.MCP_CALL_TOKEN.set(call)
        try:
            with foreground_priority.cancellable(None if full else managed_stop.work_stop()):
                if self.path.exists():  # like every reader here, never create the sidecar it would read
                    conn = self._connect()
                    try:
                        for attempt in range(CATCHUP_MAX_ROUNDS):
                            token, _identity, width = self._unit_snapshot(conn)
                            try:
                                if not self._refresh_unit_matrix(conn, token, width, full=full and attempt == 0):
                                    break
                            finally:
                                conn.rollback()
                    finally:
                        conn.close()
        except foreground_priority.BulkCancelled:
            log.info("semantic-unit matrix catch-up gave up: a managed stop waits")
            load.set_result(None)
        except BaseException as error:  # noqa: BLE001 - deliver the failure to the waiting searches
            # Every search that waited may have ended at its deadline, so the failure is said here too.
            log.warning("semantic-unit matrix load failed", exc_info=True)
            if full:
                # Its frames can hold the whole matrix for as long as the index keeps this load.
                load.set_exception(error.with_traceback(None))
            else:
                load.set_result(None)  # no search asked for this one: a search that waits starts its own load
        else:
            load.set_result(None)

    def _refresh_unit_matrix(
        self, conn: sqlite3.Connection, token: tuple[int, int, int, int], width: int, *, full: bool = True
    ) -> bool:
        """Make the unit matrix this read transaction's; whether that changed it. Without `full`, only by a catch-up, of any size."""
        if not self._unit_lock.acquire(timeout=-1 if (left := _seconds_left()) is None else left):
            request_budget.stop_at_deadline(UNIT_LANE)
            return False
        try:
            epoch, _chunk_generation, _instance, generation = token
            cached = self._unit_cache
            if cached is not None and _unit_cache_at(cached, token, width):
                return False
            changed = self._unit_delta(conn, cached, token, width, bounded=full)
            patched = None
            if cached is not None and changed is not None:
                try:
                    with call_spans.span("embeddings.unit_matrix_catch_up"):
                        patched = self._catch_up_unit_rows(conn, cached, changed, token, width)
                except ValueError as error:
                    # Not provably the full load's matrix: take the full load.
                    log.warning("semantic-unit matrix catch-up refused: %s", error)
            if not full and self._unit_cache is not cached:
                return False  # unloaded meanwhile: a catch-up must not bring it back
            if patched is not None:
                log.info(
                    "semantic-unit matrix catch-up: paths=%d rows=%d gen=%d epoch=%d "
                    "cached_gen=%d",
                    len(changed or ()),
                    patched.row_count,
                    generation,
                    epoch,
                    cached.generation if cached is not None else -1,
                )
                self._unit_cache = patched
                return True
            if not full:
                return False
            # Release this lane's stale matrix before allocating its replacement.
            cached = self._unit_cache = None
            with call_spans.span("embeddings.unit_matrix_load"):
                loaded = self._unit_cache = self._load_unit_rows(conn, token, width)
            self._hits += 1  # a use, so that the idle reaper keeps a matrix that no search has read yet
            log.info(
                "semantic-unit matrix full load: rows=%d gen=%d epoch=%d",
                loaded.row_count,
                generation,
                epoch,
            )
            return True
        finally:
            self._unit_lock.release()

    def _unit_delta(
        self,
        conn: sqlite3.Connection,
        cached: _UnitCache | None,
        token: tuple[int, int, int, int],
        width: int,
        *,
        bounded: bool = True,
    ) -> list[str] | None:
        """The parents changed since `cached`, or None if it cannot be carried forward.

        Reads inside the caller's open read transaction, like `_sidecar_delta`, with
        the same rule: only a delta that the unit log covers without a gap qualifies,
        so a unit bump that logged no parent is never read as "nothing changed".
        """
        epoch, _chunk_generation, instance, generation = token
        if cached is None or cached.width != width:
            return None
        return _catchup_delta(
            conn, UNIT_PATH_LOG, cached, epoch, generation, instance,
            max_paths=UNIT_CATCHUP_MAX_PATHS if bounded else CATCHUP_UNBOUNDED,
            max_generations=CATCHUP_MAX_GENERATIONS if bounded else CATCHUP_UNBOUNDED,
        )

    def _read_unit_blocks(self, cursor: sqlite3.Cursor, width: int) -> Iterator[_UnitBlock]:
        while True:
            # The background load has no budget, so only a search that reads the blocks itself stops at the first
            # check, and only a background catch-up, which a managed stop ends, at the second.
            request_budget.stop_at_deadline(UNIT_LANE)
            foreground_priority.check_stopped()
            rows = cursor.fetchmany(self.DISK_BLOCK_ROWS)
            if not rows:
                return
            block = _unit_block(rows, len(rows), width)
            if block.rows:
                yield block

    def _catch_up_unit_rows(
        self,
        conn: sqlite3.Connection,
        cached: _UnitCache,
        changed: list[str],
        token: tuple[int, int, int, int],
        width: int,
    ) -> _UnitCache:
        """The matrix and proof at `token`, patched from the changed parents' rows only.

        Equals `_load_unit_rows` at the same token: the matrix by `_splice_unit_block`,
        the proof because each parent's verdict depends on its own record and rows.
        Raises ValueError when the rows do not fit the snapshot.
        """
        parents = json.dumps(sorted(changed), ensure_ascii=False)
        scope = "FROM semantic_unit_vectors WHERE parent_path IN (SELECT value FROM json_each(?))"
        replaced = frozenset(changed)
        blocks = []
        empty = _unit_block((), 0, width)
        for block in cached.blocks:
            if not replaced.isdisjoint(block.parents):
                block = _splice_unit_block(block, replaced, empty)
            if block.rows:
                blocks.append(block)
        # Keep rowid order and share unchanged blocks. Merge small appends so repeated saves
        # cannot turn a query into one matrix multiplication per page.
        cursor = conn.execute(f"SELECT {_UNIT_COLUMNS} {scope} ORDER BY rowid", (parents,))
        for fresh in self._read_unit_blocks(cursor, width):
            if blocks and len(blocks[-1].rows) + len(fresh.rows) <= self.DISK_BLOCK_ROWS:
                fresh = _splice_unit_block(blocks.pop(), frozenset(), fresh)
            blocks.append(fresh)
        fresh_coverage, fresh_unproved = _unit_coverage(conn, width, sorted(changed))
        coverage = {path: held for path, held in cached.coverage.items() if path not in replaced}
        coverage.update(fresh_coverage)
        epoch, _chunk_generation, instance, generation = token
        return _UnitCache(
            epoch,
            generation,
            instance,
            width,
            tuple(blocks),
            coverage,
            (cached.unproved - replaced) | fresh_unproved,
        )

    def _load_unit_rows(
        self, conn: sqlite3.Connection, token: tuple[int, int, int, int], width: int
    ) -> _UnitCache:
        """Load neutral vectors and their compact structural proof from one snapshot."""
        cursor = conn.execute(f"SELECT {_UNIT_COLUMNS} FROM semantic_unit_vectors ORDER BY rowid")
        blocks = tuple(self._read_unit_blocks(cursor, width))
        coverage, unproved = _unit_coverage(conn, width)
        epoch, _chunk_generation, instance, generation = token
        return _UnitCache(epoch, generation, instance, width, blocks, coverage, unproved)

    def _texts_for(
        self, pairs: list[tuple[str, int]], *, proof: ChunkProof | None = None,
    ) -> dict[tuple[str, int], str]:
        """chunk_text for `(file_path, chunk_idx)` pairs — search's top-k only.

        The in-memory cache holds no chunk text (numpy-lite), so the numpy
        rung hydrates its winners here: point-lookups on the table's
        `(file_path, chunk_idx)` PRIMARY KEY, batched to stay far under
        SQLite's bound-variable cap.
        """
        out: dict[tuple[str, int], str] = {}
        if not pairs:
            return out
        conn = self._connect()
        try:
            if proof is not None:
                conn.execute("BEGIN")
                if (
                    proof.index is not self or proof.token[1] <= 0
                    or recall_space.read_identity(conn, tables=_VECTOR_TABLES) != proof.space
                ):
                    return {}
                unchanged = self._unchanged_chunk_paths(conn, proof.token, {fp for fp, _ci in pairs})
                pairs = [(fp, ci) for fp, ci in pairs if fp in unchanged]
            batch_size = 150  # 2 bound params per pair
            for s in range(0, len(pairs), batch_size):
                batch = pairs[s : s + batch_size]
                where = " OR ".join("(file_path = ? AND chunk_idx = ?)" for _ in batch)
                params: list = []
                for fp, ci in batch:
                    params.extend((fp, ci))
                rows = conn.execute(
                    f"SELECT file_path, chunk_idx, chunk_text FROM chunks WHERE {where}",
                    params,
                ).fetchall()
                for fp, ci, txt in rows:
                    out[(fp, ci)] = txt
        finally:
            conn.close()
        return out

    def matching_chunks(
        self, selected: Iterable[tuple[str, int, str | ChunkRef, str | None]],
    ) -> set[tuple[str, int]]:
        """Verify selected passage cuts against their published text and generation."""
        matches: set[tuple[str, int]] = set()
        by_proof: dict[ChunkProof, list[tuple[str, int, str]]] = {}
        for path, number, stored, expected in selected:
            if expected is None:
                continue
            if isinstance(stored, str):
                if stored == expected:
                    matches.add((path, number))
            else:
                by_proof.setdefault(stored.proof, []).append((path, number, expected))
        for proof, rows in by_proof.items():
            texts = self._texts_for([(path, number) for path, number, _text in rows], proof=proof)
            matches.update((path, number) for path, number, expected in rows if texts.get((path, number)) == expected)
        return matches

    def stored_chunks_for(self, rel_path: str) -> tuple[list[str], float | None]:
        """One page's published chunk texts in index order, and the file mtime
        the embedding pass stamped on them.

        `([], None)` when the sidecar or the page's rows are absent, or the rows
        are not a contiguous `0..n-1` run (a partially replaced generation is not
        a chunking anyone cut). A reader that must not re-derive a page's
        chunking -- the context pack, for a media transcript whose chunking is
        an encode -- compares the mtime with the file it holds and takes these
        texts as the page's chunking when they match. One primary-key range
        read; never creates the sidecar.
        """
        if not self.path.exists():
            return [], None
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT chunk_idx, chunk_text, file_mtime FROM chunks "
                "WHERE file_path = ? ORDER BY chunk_idx",
                (rel_path,),
            ).fetchall()
        finally:
            conn.close()
        if not rows or [int(idx) for idx, _text, _mtime in rows] != list(range(len(rows))):
            return [], None
        mtimes = [float(mtime) for _idx, _text, mtime in rows if mtime is not None]
        if len(mtimes) != len(rows):
            return [], None
        return [str(text) for _idx, text, _mtime in rows], max(mtimes)

    def stored_text_vectors(
        self, rel_path: str, *, chunks: Iterable[str] | None = None, units: Iterable[str] | None = None
    ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
        """One page's published chunk and unit vectors keyed by exact text."""
        found_chunks, found_units, _space = self.stored_text_vectors_with_space(rel_path, chunks=chunks, units=units)
        return found_chunks, found_units

    def stored_text_vectors_with_space(
        self, rel_path: str, *, chunks: Iterable[str] | None = None, units: Iterable[str] | None = None
    ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], recall_space.SpaceIdentity | None]:
        """One page's published vectors keyed by the exact text each was encoded
        from, and their space identity, all from one read transaction.

        A write that changes one chunk of a long page takes the rest from here
        instead of encoding them again. A row is offered only when its blob is
        one full float32 vector at the sidecar's width; anything else is left
        out, so the caller encodes that text. Reuse assumes what every search
        over this sidecar already assumes -- one encoder wrote all of it, which
        the sidecar's vector-space record enforces. Two primary-key range reads
        on one connection; never creates the sidecar.

        `chunks` and `units` name the texts that the caller needs, and None means every text. The rows are
        read one at a time and only a named text keeps its vector, so the result is never larger than what the
        caller would encode, however large the page's earlier rows are. An empty collection reads no row.
        """
        if not self.path.exists():
            return {}, {}, None
        conn = self._connect()
        try:
            conn.execute("BEGIN", ())
            space = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
            dim = space.dim if space is not None else recall_space.current_dim()
            width = dim * np.dtype(np.float32).itemsize

            def keyed(select: str, texts: Iterable[str] | None) -> dict[str, np.ndarray]:
                # The caller's own strings are the keys, so a text is not held twice.
                named = None if texts is None else {text: text for text in texts}
                if named is not None and not named:
                    return {}
                found = {}
                for text, blob in conn.execute(select, (rel_path,)):
                    key = str(text) if named is None else named.get(str(text))
                    if key is not None and isinstance(blob, (bytes, memoryview)) and len(blob) == width:
                        found[key] = np.frombuffer(blob, dtype=np.float32).copy()
                return found

            return (
                keyed("SELECT chunk_text, vector FROM chunks WHERE file_path = ?", chunks),
                keyed("SELECT content, vector FROM semantic_unit_vectors WHERE parent_path = ?", units),
                space,
            )
        finally:
            conn.close()

    def _vec_search(
        self, query_vec: np.ndarray, k: int, *, defer_text: bool = False,
        encoded_for: Any = _UNSPECIFIED_SPACE,
    ) -> list[tuple[str, int, str | ChunkRef, float]] | None:
        """vec0 KNN, or None when the backend can't serve (the scan takes over).

        Never creates the sidecar file on a read path (a missing sidecar keeps the
        historical `[]`-via-scan semantics), and never raises: a runtime vec
        failure logs, retires vec for this instance, and returns None.
        """
        if self._vec_failed or vecstore.backend() == "numpy" or vecstore.load_failed():
            return None
        if not self.path.exists():
            return None
        try:
            conn = self._connect()
            try:
                if not vec_gate(self, conn):
                    return None
                # The gate may commit while synchronizing the mirror. Score,
                # rescore and map rowids only after it, in one read snapshot.
                conn.execute("BEGIN")
                proof = None
                if defer_text:
                    token = self._build_token(conn)
                    identity = recall_space.read_identity(conn, tables=_VECTOR_TABLES)
                    if encoded_for is not _UNSPECIFIED_SPACE:
                        recall_space.require_same_space(SimpleNamespace(identity=identity), encoded_for, query_vec)
                    if token[1] > 0:
                        proof = ChunkProof(self, token[:3], identity)
                quant = vecstore.quant_mode() == "binary"
                pairs = self._vec.knn(conn, query_vec, k, quant=quant)
                if not pairs:
                    return []
                ids = [rid for rid, _ in pairs]
                placeholders = ",".join("?" * len(ids))
                text_column = "NULL" if proof is not None else "chunk_text"
                rows = conn.execute(
                    f"SELECT rowid, file_path, chunk_idx, {text_column} FROM chunks "
                    f"WHERE rowid IN ({placeholders})",
                    ids,
                ).fetchall()
                by_id = {r[0]: r for r in rows}
                return [
                    (by_id[rid][1], by_id[rid][2],
                     ChunkRef(proof, by_id[rid][1], by_id[rid][2]) if proof is not None else by_id[rid][3], score)
                    for rid, score in pairs
                    if rid in by_id
                ]
            finally:
                conn.close()
        except recall_space.VectorSpaceMismatch:
            raise
        except Exception as e:  # noqa: BLE001 — vec failure must never break search
            log.warning(
                "vec search failed for %s (%s); falling back to the in-memory scan",
                self.path,
                e,
            )
            self._vec_failed = True
            return None

    def file_mtimes(self, paths: AbstractSet[str] | None = None) -> dict[str, float]:
        """Map each indexed `file_path` → its max stored `file_mtime` (one query).

        The idempotency oracle for `index_incremental`: a file whose on-disk mtime
        does not exceed this value is already current in the sidecar and is skipped.
        `paths` limits the read to those files, for a caller that checks a few.
        Empty dict when the sidecar has not been created yet.
        """
        if not self.path.exists():
            return {}
        conn = self._connect()
        try:
            if paths is None:
                rows = conn.execute(_FILE_MTIMES).fetchall()
            else:
                wanted = sorted(paths)
                rows = []
                for start in range(0, len(wanted), _PATHS_PER_READ):
                    batch = wanted[start : start + _PATHS_PER_READ]
                    rows += conn.execute(
                        "SELECT file_path, MAX(file_mtime) FROM chunks "
                        f"WHERE file_path IN ({','.join('?' * len(batch))}) GROUP BY file_path",
                        batch,
                    ).fetchall()
        finally:
            conn.close()
        return {r[0]: r[1] for r in rows if isinstance(r[0], str) and r[1] is not None}

    def incremental_file_states(self) -> dict[str, tuple[float, bool, int | None]]:
        """Join layout and picture-terms receipts into the existing scan of indexed file clocks."""
        if not self.path.exists():
            return {}
        conn = self._connect()
        try:
            return {
                path: (mtime, value == _TRANSCRIPT_LAYOUT_VERSION, terms)
                for path, mtime, value, terms in conn.execute(
                    "SELECT files.file_path, files.file_mtime, layout.value, terms.value "
                    f"FROM ({_FILE_MTIMES}) AS files "
                    "LEFT JOIN meta AS layout ON layout.key = ? || files.file_path "
                    "LEFT JOIN meta AS terms ON terms.key = ? || files.file_path",
                    (_TRANSCRIPT_LAYOUT_PREFIX, _PICTURE_TERMS_PREFIX),
                )
                if isinstance(path, str) and mtime is not None
            }
        finally:
            conn.close()

    def stale_picture_terms(self, paths: Iterable[str], version: int) -> list[str]:
        """Of `paths`, the pages that have chunks not recorded as cut with picture-terms `version`."""
        wanted = list(dict.fromkeys(paths))
        if not wanted or not self.path.exists():
            return []
        conn = self._connect()
        try:
            return [
                str(path)
                for (path,) in conn.execute(
                    "SELECT wanted.value FROM json_each(?) AS wanted "
                    "WHERE EXISTS (SELECT 1 FROM chunks WHERE file_path = wanted.value) "
                    "AND NOT EXISTS (SELECT 1 FROM meta WHERE key = ? || wanted.value AND value = ?)",
                    (json.dumps(wanted), _PICTURE_TERMS_PREFIX, int(version)),
                )
            ]
        finally:
            conn.close()

    def verify_transcript_layout(self, expected: dict[str, list[str]], *, remember: bool) -> set[str]:
        """Prove one bounded legacy batch and commit any receipts in the same snapshot."""
        if not expected or not self.path.exists():
            return set()
        conn = self._connect()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE" if remember else "BEGIN")
                actual: dict[str, list[tuple[int, str]]] = {path: [] for path in expected}
                for path, index, text in conn.execute(
                    "SELECT file_path, chunk_idx, chunk_text FROM chunks "
                    "WHERE file_path IN (SELECT value FROM json_each(?)) ORDER BY file_path, chunk_idx",
                    (json.dumps(list(expected)),),
                ):
                    actual[path].append((index, text))
                matching = {path for path, chunks in expected.items() if actual[path] == list(enumerate(chunks))}
                if remember:
                    _remember_transcript_layout(conn, matching)
                return matching
        finally:
            conn.close()

    def semantic_unit_parent_states(
        self,
    ) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
        """Stored generations and occurrence keys per parent, for incremental parity."""
        if not self.path.exists():
            return {}
        conn = self._connect()
        try:
            return stored_parent_states(conn)
        finally:
            conn.close()

    def all_semantic_unit_vectors(
        self,
        *,
        batch_size: int = SEMANTIC_UNIT_READ_BATCH,
        paths: Iterable[str] | None = None,
    ) -> dict[str, list[SemanticUnitVectorRow]]:
        """Every stored occurrence vector, grouped by parent path, in ONE corpus read.

        `paths` limits the read to those parent pages: the caller wants one project's
        geometry and not the corpus's. The read stays paginated by the same key, in
        batches of `_PATHS_PER_READ` pages, so a project of any size is read in bounded
        pieces and never page by page.

        The audit's semantic scope-divergence sensor needs a page's unit geometry,
        and nothing here could supply it: `all_vectors()` is the CHUNK matrix
        (`metadata[i] = (file_path, chunk_idx)`), and `search_semantic_units` is a
        kNN query whose hit type carries a cosine but no vector. This is the
        missing bulk read, and it is deliberately the ONLY one — a per-page
        `WHERE parent_path = ?` across a sweep is the shape this exists to prevent.
        Rows carry occurrence keys; the caller maps them to the units of the
        parse it holds.

        Read-only, and NOT wired into `_cache`: that cache is keyed by
        `(file_path, chunk_idx)` and patched by chunk-path deltas, so admitting
        unit rows would either corrupt its splice arithmetic or silently serve a
        stale generation. A sweep pays one honest load instead.

        Paginated by the table's own primary key `(parent_path, unit_key)` so a
        large corpus never materialises one unbounded result set.

        A row whose blob is not a readable full-width vector is DROPPED, and that
        includes a blob whose length is not a whole number of float32s —
        `np.frombuffer` raises on those before any shape check could run, and an
        escaping raise would cost every OTHER page in the corpus its judgment
        rather than just the corrupt row. Rebuildable derived data never fails a
        sweep closed.
        """
        if not self.path.exists():
            return {}
        limit = max(1, int(batch_size))
        grouped: dict[str, list[SemanticUnitVectorRow]] = {}
        if paths is None:
            scopes: list[tuple[str, list[str]]] = [("", [])]
        else:
            wanted = sorted(set(paths))
            scopes = [
                (
                    f"parent_path IN ({','.join('?' * len(batch))}) AND ",
                    batch,
                )
                for batch in (
                    wanted[start : start + _PATHS_PER_READ]
                    for start in range(0, len(wanted), _PATHS_PER_READ)
                )
            ]
        conn = self._connect()
        try:
            for scope, scope_args in scopes:
                cursor = ("", "")
                while True:
                    rows = conn.execute(
                        "SELECT parent_path, unit_key, source_order, vector, parent_generation "
                        f"FROM semantic_unit_vectors WHERE {scope}(parent_path, unit_key) > (?, ?) "
                        "ORDER BY parent_path, unit_key LIMIT ?",
                        (*scope_args, *cursor, limit),
                    ).fetchall()
                    if not rows:
                        break
                    for parent_path, unit_key, source_order, blob, generation in rows:
                        try:
                            vector = np.frombuffer(blob, dtype=np.float32)
                        except (ValueError, TypeError):
                            # Truncated or non-buffer blob: this row is unreadable, the
                            # rest of the corpus is not.
                            continue
                        if vector.shape != (self.dim,):
                            continue
                        grouped.setdefault(str(parent_path), []).append(
                            SemanticUnitVectorRow(
                                str(unit_key), int(source_order), vector, str(generation)
                            )
                        )
                    cursor = (str(rows[-1][0]), str(rows[-1][1]))
                    if len(rows) < limit:
                        break
        finally:
            conn.close()
        for unit_rows in grouped.values():
            unit_rows.sort(key=lambda row: (row.source_order, row.unit_key))
        return grouped

    def _projected_source_snapshot(
        self,
    ) -> tuple[tuple[str, str], tuple[tuple[str, tuple[int, int, int]], ...]]:
        """Current ordinary-recall source identity for a rebuild publication.

        Rebuilds are staged from human-owned files.  This compact snapshot binds
        the staged vectors to exactly the projected corpus and local policy that
        was scanned, so a direct edit, create/delete, or access transition can
        refuse publication instead of replacing a still-valid sidecar with a
        mixed-generation corpus.
        """
        from . import freshness, recall_policy

        rows: list[tuple[str, tuple[int, int, int]]] = []
        for path in index_paths.iter_index_markdown(self.vault_root):
            rel = index_paths.rel_to_vault(self.vault_root, path)
            if rel is None:
                continue
            try:
                rows.append((rel, freshness.stat_signature(path)))
            except (OSError, ValueError):
                continue
        return recall_policy.recall_policy_identity(self.vault_root), tuple(sorted(rows))

    @staticmethod
    def _build_token(conn: sqlite3.Connection) -> tuple[int, int, int, int]:
        unit_generation = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (SEMANTIC_UNIT_GENERATION,)
        ).fetchone()
        return (*sidecar_store.read_meta_token(conn), int(unit_generation[0]) if unit_generation else 0)

    def rebuild_all(self, *, batch_size: int = 256) -> int:
        """Stage bounded batches in this sidecar and atomically replace serving rows.

        A serving publication or source/policy change during encoding refuses this
        candidate. Staging is invisible to readers and cleanup touches this run only.
        """
        from . import access
        from . import embeddings as embeddings_module
        from . import find as find_module

        scope = index_paths.index_scope()
        if scope == "kb" and not index_paths.kb_index_root(self.vault_root).is_dir():
            return 0
        source_snapshot = self._projected_source_snapshot()
        limit = max(1, int(batch_size))

        def pages() -> Iterator[
            tuple[Any, list[str], semantic_index.SemanticParentIndexState | None]
        ]:
            for md in index_paths.iter_index_markdown(self.vault_root):
                if not index_paths.is_embeddable_path(md):
                    continue
                page = find_module._CACHE.get(md, self.vault_root)
                if page is None or not access.is_indexable(self.vault_root, page.rel_path):
                    continue
                chunks = embeddings_module._chunks_for_page(self.vault_root, page) or []
                try:
                    state = semantic_index.build_parent_index_state(self.vault_root, md)
                except (OSError, UnicodeError, ValueError):
                    state = None
                # Every parsed parent publishes coverage, even with no occurrence.
                if chunks or state is not None:
                    yield page, chunks, state

        inputs = pages()
        first = next(inputs, None)
        if first is None:
            return 0
        run_key = uuid.uuid4().hex
        conn = self._connect()
        total = 0
        producer: recall_space.SpaceIdentity | None = None
        producer_model = recall_space.encoding_model()
        try:
            conn.execute("BEGIN")
            captured_token = self._build_token(conn)
            conn.rollback()
            with conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS embedding_build_runs "
                    "(run_key TEXT PRIMARY KEY, serving_token TEXT NOT NULL, space_identity TEXT)"
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS embedding_build_chunks AS "
                    "SELECT CAST(NULL AS TEXT) AS run_key, chunks.* FROM chunks WHERE 0"
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS embedding_build_units AS "
                    "SELECT CAST(NULL AS TEXT) AS run_key, semantic_unit_vectors.* "
                    "FROM semantic_unit_vectors WHERE 0"
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS embedding_build_coverage "
                    "(run_key TEXT NOT NULL, parent_path TEXT NOT NULL, record TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO embedding_build_runs(run_key, serving_token) VALUES (?, ?)",
                    (run_key, json.dumps(captured_token)),
                )
            pending_chunks: list[tuple[str, int, str, float]] = []
            pending_units: list[tuple] = []

            def flush(rows: list, *, units: bool = False) -> None:
                nonlocal producer, total
                if not rows:
                    return
                if recall_space.encoding_model() != producer_model:
                    raise recall_space.VectorSpaceMismatch(
                        "rebuild producer changed during staging"
                    )
                texts = [row[_CONTENT_COLUMN] if units else row[2] for row in rows]
                vectors, encoded = embeddings_module._encode_prepared(
                    lambda: embeddings_module.embed_texts(texts, is_query=False)
                )
                if len(vectors) != len(rows):
                    raise ValueError("rebuild encoder returned an invalid vector shape")
                if recall_space.encoding_model() != producer_model or (
                    producer is not None and encoded != producer
                ):
                    raise recall_space.VectorSpaceMismatch(
                        "rebuild producer changed during staging"
                    )
                producer = encoded
                with conn:
                    conn.execute(
                        "UPDATE embedding_build_runs SET space_identity = ? WHERE run_key = ?",
                        (json.dumps([producer.model, producer.fingerprint, producer.dim]), run_key),
                    )
                    if units:
                        conn.executemany(
                            "INSERT INTO embedding_build_units VALUES "
                            f"({', '.join('?' for _ in range(len(OCCURRENCE_COLUMNS) + 3))})",
                            (
                                (run_key, *row[:-2], vector.tobytes(), row[-1])
                                for row, vector in zip(rows, vectors, strict=True)
                            ),
                        )
                    else:
                        conn.executemany(
                            "INSERT INTO embedding_build_chunks VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                (run_key, path, idx, text, vector.tobytes(), mtime)
                                for (path, idx, text, mtime), vector in zip(
                                    rows, vectors, strict=True
                                )
                            ),
                        )
                        total += len(rows)
                rows.clear()

            from . import picture_terms as picture_terms_module

            # The rebuild cuts every picture with the current terms; publication records that as the
            # incremental upsert does, or the next pass would embed every picture again.
            picture_paths: list[str] = []
            for page, chunks, state in chain((first,), inputs):
                if chunks and picture_terms_module.is_picture(page.frontmatter):
                    picture_paths.append(page.rel_path)
                for idx, text in enumerate(chunks):
                    pending_chunks.append((page.rel_path, idx, text, page.mtime))
                    if len(pending_chunks) >= limit:
                        flush(pending_chunks)
                if state is None:
                    continue
                with conn:
                    conn.execute(
                        "INSERT INTO embedding_build_coverage VALUES (?, ?, ?)",
                        (run_key, state.path, coverage_record(state)),
                    )
                # Build row metadata without allocating placeholder vectors for a page.
                for row in occurrence_rows(state):
                    pending_units.append((*row, None, page.mtime))
                    if len(pending_units) >= limit:
                        flush(pending_units, units=True)
            flush(pending_chunks)
            flush(pending_units, units=True)
            if producer is None:
                return 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                if (
                    self._build_token(conn) != captured_token
                    or self._projected_source_snapshot() != source_snapshot
                ):
                    conn.rollback()
                    log.info(
                        "rebuild_embeddings: serving or source snapshot changed; publication refused"
                    )
                    return 0
                passage_terms.suspend(conn)
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM semantic_unit_vectors")
                recall_space.write_identity(conn, producer)
                conn.execute(
                    "INSERT INTO chunks SELECT file_path, chunk_idx, chunk_text, vector, file_mtime "
                    "FROM embedding_build_chunks WHERE run_key = ?",
                    (run_key,),
                )
                conn.execute(
                    f"INSERT INTO semantic_unit_vectors SELECT {', '.join(OCCURRENCE_COLUMNS)}, "
                    "vector, file_mtime FROM embedding_build_units WHERE run_key = ?",
                    (run_key,),
                )
                _delete_coverage(conn)
                conn.execute(
                    "INSERT INTO meta(key, value) SELECT ? || parent_path, record "
                    "FROM embedding_build_coverage WHERE run_key = ?",
                    (COVERAGE_PREFIX, run_key),
                )
                conn.execute("DELETE FROM meta WHERE substr(key, 1, ?) = ?", (len(_PICTURE_TERMS_PREFIX), _PICTURE_TERMS_PREFIX))
                _record_picture_terms(
                    conn, ((path, True) for path in picture_paths),
                    dict.fromkeys(picture_paths, picture_terms_module.PICTURE_TERMS_VERSION),
                )
                mirror = self._publication_vec(conn, producer)
                if mirror is not None:
                    mirror.wipe(conn)
                    mirror.repopulate_all(conn)
                sidecar_store.bump_generation_for_reset(conn, CHUNK_PATH_LOG)
                sidecar_store.bump_meta(conn, "epoch")
                sidecar_store.bump_generation_for_reset(conn, UNIT_PATH_LOG)
                if self._projected_source_snapshot() != source_snapshot:
                    conn.rollback()
                    return 0
                own_token = self._build_token(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            self._complete_publication(producer, own_token)
            return total
        finally:
            conn.rollback()
            try:
                with conn:
                    for table in (
                        "embedding_build_chunks",
                        "embedding_build_units",
                        "embedding_build_coverage",
                        "embedding_build_runs",
                    ):
                        if (
                            conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE name = ?", (table,)
                            ).fetchone()
                            is not None
                        ):
                            conn.execute(f"DELETE FROM {table} WHERE run_key = ?", (run_key,))
            finally:
                conn.close()

    @staticmethod
    def cache_token(vault_root: Path) -> tuple[int, int, int]:
        """`(epoch, generation, instance)` for this vault's embedding sidecar —
        the freshness signal find keys its hot cache on. `(0, 0, 0)` when the
        sidecar is absent or pre-meta (legacy); find's walk triples cover
        invalidation meanwhile.

        Deliberately NOT the sidecar file's mtime: WAL-checkpoint timing moves the
        mtime independent of content (spurious misses) and an uncheckpointed commit
        leaves it unmoved (stale hits). The in-band generation is bumped inside
        every write's transaction, so it changes iff the content did; `instance`
        additionally guards the ABA case where the sidecar was deleted and
        recreated from scratch (see `sidecar_store.ensure_meta_table`). Precedent and
        rationale: lexstore.cache_token. Read-only: never creates the sidecar.
        """
        path = index_paths.sidecar_path(vault_root)
        return sidecar_store.sidecar_cache_token(path)

    @staticmethod
    def unit_cache_token(vault_root: Path) -> tuple[int, int, int]:
        """`cache_token` with the statement rows' own generation, which moves without the chunks'."""
        path = index_paths.sidecar_path(vault_root)
        return sidecar_store.peek_sidecar_token(
            path, generation_key=SEMANTIC_UNIT_GENERATION
        ) or (0, 0, 0)
