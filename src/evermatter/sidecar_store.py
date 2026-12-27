"""SQLite sidecar lifecycle helpers shared by derived indexes."""

from __future__ import annotations

import bisect
import logging
import random
import sqlite3
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

log = logging.getLogger(__name__)

INSTANCE_MIN = 1
INSTANCE_MAX = 2**31 - 1
BUSY_TIMEOUT_MS = 5_000
_POLICY_META_KEYS = (
    "recall_policy_version",
    "recall_access_fingerprint",
)


def overwrite_deleted(conn: sqlite3.Connection) -> None:
    """Make SQLite overwrite what this connection deletes.

    The setting holds for one connection and some SQLite builds start without it, so each connection that writes
    the store, a sidecar or a state database calls this.
    """
    conn.execute("PRAGMA secure_delete=ON").fetchall()


class ReadBeforeRemoval(Exception):
    """A Source was removed after an index writer read its pages, so what it would write can hold that Source."""


_Result = TypeVar("_Result")
#: The vault whose pages this thread is indexing, and the latest removal when it began to read them.
_INDEXING: ContextVar[tuple[Path, int] | None] = ContextVar("evermatter_indexing", default=None)


def indexing(vault_root: Path, work: Callable[[], _Result]) -> _Result:
    """Run ``work``, which reads pages and then writes an index of them. A removal in between starts it again.

    The removal clears each index once. A writer that read the Source before the commit, with a model pass between its
    read and its write, would put the text back after that (OpenSpec remove-saved-source, D3).
    """
    noted = _latest_removal(vault_root)
    while True:
        token = _INDEXING.set((vault_root, noted))
        try:
            return work()
        except ReadBeforeRemoval as refused:
            before, noted = noted, _latest_removal(vault_root)
            if noted == before:
                # A request keeps the revision that it began with, so it would read the same pages again.
                from .collection_store.connection import CollectionStoreError

                raise CollectionStoreError(
                    "VAULT_STORE_SNAPSHOT_CHANGED", "a Source was removed during this request; retry the request",
                ) from refused
            log.info("a Source was removed while an index was being written; reading the pages again")
        finally:
            _INDEXING.reset(token)


def require_unchanged() -> None:
    """Refuse the write when a removal came since ``indexing`` began. Call it under the index's write lock, so that a
    removal that comes later has to wait for the rows before it clears them."""
    if (noted := _INDEXING.get()) is not None and _latest_removal(noted[0], now=True) != noted[1]:
        raise ReadBeforeRemoval


def _latest_removal(vault_root: Path, *, now: bool = False) -> int:
    """The latest removal that the pages read here can know of, or with ``now`` the latest that the store holds.

    Inside a request the first one comes from the request's own view, which is also what its pages are read from.
    """
    from .vault_store import mode, read, removal

    if not mode.store_mode_for_reads(vault_root):
        return 0
    with read.snapshot(vault_root, join_request=not now) as view:
        return removal.latest(view.connection)


def apply_sidecar_pragmas(conn: sqlite3.Connection, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> None:
    """Apply WAL-oriented pragmas for local per-machine sidecars."""
    overwrite_deleted(conn)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
    except sqlite3.Error as e:  # pragma: no cover - WAL unavailable on unusual FSes
        log.warning("sidecar WAL pragmas failed (%s); continuing on default journal", e)


#: The WAL size past which the next connection to open the file copies the WAL back and truncates it. Each
#: connection that opens a file no other connection holds re-reads the whole WAL first, so this keeps that read short.
WAL_TRUNCATE_BYTES = 1 << 20


def skip_checkpoint_on_close(conn: sqlite3.Connection, path: Path) -> sqlite3.Connection:
    """Leave the WAL of the database at `path` in place when `conn` closes, and bound it when `conn` opens.

    SQLite copies the whole WAL back into the database, with its fsyncs, each time the last connection on a file
    closes. A connection opened for one transaction is usually that last one, and its commit is durable without the
    copy, so `conn` skips it where the running Python and SQLite support that.

    SQLite's automatic checkpoint cannot bound the WAL on its own here: a connection that opens a file no other
    connection holds rebuilds the WAL index and forgets what was already copied back, so the WAL never restarts.
    The opener is therefore the one checkpoint owner: past `WAL_TRUNCATE_BYTES` it copies the WAL back and
    truncates it, without waiting for other connections.
    """
    option = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
    if option is None:  # Python 3.12 added the option; an earlier one keeps checkpointing on close.
        return conn
    try:
        conn.setconfig(option, True)
    except sqlite3.Error:  # a linked SQLite without the option keeps the checkpoint, which costs only time
        return conn
    try:
        wal_bytes = Path(f"{path}-wal").stat().st_size
    except OSError:
        return conn
    if wal_bytes > WAL_TRUNCATE_BYTES:
        try:
            (wait_ms,) = conn.execute("PRAGMA busy_timeout").fetchone()
            conn.execute("PRAGMA busy_timeout=0")
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                conn.execute(f"PRAGMA busy_timeout={int(wait_ms)}")
        except sqlite3.Error:  # a busy or failed checkpoint leaves the WAL to the next opener
            pass
    return conn


def ensure_sidecar_parent(target: Path) -> None:
    """Create the sidecar's directory, tolerating a parent that cannot be created.

    An exact-row repair binds to the sidecar's *inode* and hands the connection a
    descriptor-derived path so a sidecar swapped behind it is still reached. On
    macOS that path is `/.vol/<dev>/<ino>`, whose parent is a synthetic
    read-only directory: `mkdir(exist_ok=True)` there raises `EROFS` rather than
    the `EEXIST` it swallows, which failed every bound repair on the platform.
    Creating only what is genuinely missing is also just the honest operation.
    """
    if target.parent.is_dir():
        return
    target.parent.mkdir(parents=True, exist_ok=True)


def file_block(
    keys: Sequence[Any], rel_path: str, *, key: Callable[[Any], str] | None = None
) -> tuple[int, int]:
    """Locate `rel_path`'s contiguous row block in a list sorted by path.

    Returns `(lo, hi)`, or for a path with no rows the empty block at its insertion point. `key` reads the
    path from a row, so a caller whose rows are `(path, chunk)` pairs searches them without building a
    path list. Bisection touches O(log rows) rows. A walk over every row held the interpreter lock for each
    path it located, which a request on another thread waited out.
    """
    lo = bisect.bisect_left(keys, rel_path, key=key)
    return lo, bisect.bisect_right(keys, rel_path, lo=lo, key=key)


def ensure_meta_table(
    conn: sqlite3.Connection, data_table: str, sidecar_name: str
) -> None:
    """Create the generation-token table if absent."""
    existed = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        is not None
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)")
    if not existed:
        instance = random.SystemRandom().randint(INSTANCE_MIN, INSTANCE_MAX)
        conn.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('instance', ?)",
            (instance,),
        )
        conn.commit()
        has_rows = (
            conn.execute(f"SELECT 1 FROM {data_table} LIMIT 1").fetchone() is not None
        )
        if has_rows:
            log.info(
                "%s: created generation-meta over an existing non-empty sidecar "
                "(legacy migration; mtime-keyed cache until the first gen-bumping write)",
                sidecar_name,
            )


def read_meta_token(
    conn: sqlite3.Connection, *, generation_key: str = "generation"
) -> tuple[int, int, int]:
    """Return `(epoch, generation, instance)` from a sidecar meta table.

    `generation_key` names the write counter: a sidecar holding a second table
    with its own counter keys a cache of that table on it instead.
    """
    rows = conn.execute(
        "SELECT key, value FROM meta WHERE key IN ('epoch', ?, 'instance')",
        (generation_key,),
    ).fetchall()
    d = {k: v for k, v in rows}
    return (
        int(d.get("epoch") or 0),
        int(d.get(generation_key) or 0),
        int(d.get("instance") or 0),
    )


def bump_meta(conn: sqlite3.Connection, key: str) -> int:
    """Increment `meta[key]` inside the caller's open write transaction."""
    cur = conn.execute("UPDATE meta SET value = value + 1 WHERE key = ?", (key,))
    if cur.rowcount == 0:
        conn.execute("INSERT INTO meta (key, value) VALUES (?, 1)", (key,))
    return int(
        conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0]
    )


def read_recall_policy_identity(
    conn: sqlite3.Connection, *, table: str = "meta"
) -> tuple[str, str] | None:
    """Read the policy projection identity stamped on an existing sidecar.

    This deliberately stores only policy inputs, not a synthetic corpus
    checkpoint.  Callers still own the correct freshness/reconciliation model
    for their particular sidecar.
    """
    if table not in {"meta", "graph_meta"}:
        raise ValueError("unsupported sidecar metadata table")
    rows = dict(
        conn.execute(
            f"SELECT key, value FROM {table} WHERE key IN (?, ?)",
            _POLICY_META_KEYS,
        ).fetchall()
    )
    version = rows.get(_POLICY_META_KEYS[0])
    fingerprint = rows.get(_POLICY_META_KEYS[1])
    if not isinstance(version, str) or not isinstance(fingerprint, str):
        return None
    return version, fingerprint


def write_recall_policy_identity(
    conn: sqlite3.Connection,
    policy_version: str,
    access_policy_fingerprint: str,
    *,
    table: str = "meta",
) -> None:
    """Stamp semantic-sidecar policy inputs inside the caller's transaction."""
    if table not in {"meta", "graph_meta"}:
        raise ValueError("unsupported sidecar metadata table")
    if not policy_version or not access_policy_fingerprint:
        raise ValueError("recall policy identity must be nonempty")
    conn.executemany(
        f"INSERT INTO {table}(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (
            (_POLICY_META_KEYS[0], policy_version),
            (_POLICY_META_KEYS[1], access_policy_fingerprint),
        ),
    )


def reload_reason(old_cache, new_epoch: int, new_gen: int) -> str:
    """Observability tag for a full matrix load: cold|legacy|epoch|genuine."""
    if old_cache is None:
        return "cold"
    if new_gen == 0:
        return "legacy"
    if new_epoch != old_cache.epoch:
        return "epoch"
    return "genuine"


# ------------------------------------------------------------ bounded catch-up
#
# A generation delta says HOW MANY writes happened, never WHICH rows they
# touched: one bump can retire a whole batch of paths (a purge) and many bumps
# can rewrite one path (repeated upserts). So the delta alone cannot drive an
# incremental read — the sidecar has to record what each generation changed.
#
# `<table>(file_path, generation)` is that record: one row per path, holding the
# generation at which it was LAST mutated (inserted, updated, or deleted — a
# delete leaves its log row behind precisely so the reader can see it). It is
# written inside the same transaction as the generation bump, so a path appears
# in the delta iff its rows changed in that window.
#
# THE DANGEROUS CASE is a generation bump that wrote NO log row: the reader would
# read it as "this write changed nothing" and let a stale cache advance its label
# without the rows. That is not hypothetical — a generation-AWARE binary that
# predates this log (0.52.2) bumps the generation and writes no log row, and
# `scripts/upgrade.ps1` can leave exactly that CLI pointed at a vault a newer
# service also writes. On the pre-catch-up code such a writer was safe, because
# ANY bump invalidated the matrix; the catch-up must not regress that.
#
# A row count cannot detect it (an in-place re-embed of one chunk preserves the
# count) and neither can "the newest generation was logged" (a gap earlier in the
# window still passes). So the two markers in `meta` bound a CONTIGUOUS RUN of
# logged generations: `<upto_key>` is the newest logged generation and
# `<from_key>` sits one BELOW the run's oldest logged generation — i.e. it is the
# oldest *cache* generation the run can carry forward, which is what the
# `cache.generation >= from` check below compares against. Each
# logged bump extends the run, or — finding itself not adjacent to the previous
# logged generation — restarts it, permanently excluding the window containing
# the gap. Catch-up then requires `upto == gen` (the newest generation is logged)
# AND `cache.generation >= from` (every generation since is too). Anything else,
# plus gen 0, an epoch change, or an instance change, takes the full reload.

CATCHUP_REASON = "catchup"


class PathChangeLog(NamedTuple):
    """Names of one sidecar's change-log table, its two `meta` run markers and the
    `meta` counter it logs: a sidecar holding a second table with its own counter
    keeps a second log on that counter."""

    table: str
    from_key: str
    upto_key: str
    generation_key: str = "generation"

    def validate(self) -> None:
        """Reject a non-identifier table name (it is interpolated into SQL)."""
        if not self.table.isidentifier():
            raise ValueError(f"unsupported change-log table name: {self.table!r}")


def ensure_path_change_log(conn: sqlite3.Connection, log: PathChangeLog) -> None:
    """Create the per-path change log if absent, in the sidecar's connect path.

    Call this BEFORE any write on the connection, so every writer that goes
    through it records what it changed.

    Creating the table also CLEARS the run markers: a table that had to be
    created while markers survived means the log was dropped out from under them
    (a repair, a partial restore), and an empty log must never read as "nothing
    changed". Catch-up then stays refused until a fresh run is established.
    """
    log.validate()
    existed = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (log.table,)
        ).fetchone()
        is not None
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {log.table} ("
        "file_path TEXT PRIMARY KEY, generation INTEGER NOT NULL)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS {log.table}_generation ON {log.table}(generation)"
    )
    if not existed:
        conn.execute(
            "DELETE FROM meta WHERE key IN (?, ?)", (log.from_key, log.upto_key)
        )
        conn.commit()


def _extend_logged_run(conn: sqlite3.Connection, log: PathChangeLog, generation: int) -> None:
    """Advance the contiguous logged run to `generation`, in the caller's txn.

    When the previous logged generation is not `generation - 1`, some bump in
    between bypassed these helpers and its rows are unrecorded, so the run
    RESTARTS here instead of extending — that is what keeps a gap from being
    waved through once a later write is logged normally.
    """
    previous = _read_meta_int(conn, log.upto_key)
    if previous != generation - 1:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (log.from_key, generation - 1),
        )
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (log.upto_key, generation),
    )


def bump_generation_for_paths(conn: sqlite3.Connection, log: PathChangeLog, paths) -> int:
    """Bump the log's generation AND record the paths it changed, in the caller's txn.

    Bumping and recording are ONE call by design. The reader treats an unlogged
    generation as "this write changed no rows", so a bump that forgot to declare
    its paths would let a stale cache advance its label without ever receiving
    the rows — the same corruption the write-side contiguity gate exists to
    prevent, arriving through the read side instead.

    Safe against concurrent writers: SQLite serializes write transactions, so the
    read-modify-write of the run markers happens under the write lock this
    transaction already holds.
    """
    log.validate()
    generation = bump_meta(conn, log.generation_key)
    rows = [(path, generation) for path in dict.fromkeys(paths)]
    if rows:
        conn.executemany(
            f"INSERT INTO {log.table} (file_path, generation) VALUES (?, ?) "
            "ON CONFLICT(file_path) DO UPDATE SET generation = excluded.generation",
            rows,
        )
    _extend_logged_run(conn, log, generation)
    return generation


def bump_generation_for_reset(conn: sqlite3.Connection, log: PathChangeLog) -> int:
    """Bump the log's generation for a whole-table rewrite, in the caller's txn.

    A wipe-and-rebuild changes every path at once; enumerating them would make
    the log as big as the corpus and buy nothing, since such a write also bumps
    the epoch and no cache may be caught up across that. So the log is emptied
    and a fresh run starts at the new generation — catch-up resumes from the next
    ordinary write.
    """
    log.validate()
    generation = bump_meta(conn, log.generation_key)
    conn.execute(f"DELETE FROM {log.table}")
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ((log.from_key, generation), (log.upto_key, generation)),
    )
    return generation


def _read_meta_int(conn: sqlite3.Connection, key: str) -> int | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def read_logged_run(conn: sqlite3.Connection, log: PathChangeLog) -> tuple[int | None, int | None]:
    """`(from, upto)` — the contiguous run of generations the log fully covers."""
    return _read_meta_int(conn, log.from_key), _read_meta_int(conn, log.upto_key)


def changed_paths_since(
    conn: sqlite3.Connection, log: PathChangeLog, generation: int, *, limit: int
) -> list[str]:
    """Paths mutated strictly after `generation`, per the change log.

    Reads `limit + 1` rows so the caller can detect "too many to be worth
    patching" without materializing a delta it is going to throw away.

    Read this in the SAME explicit transaction as the meta token and the rows it
    selects — python sqlite3 in autocommit gives every bare SELECT its own
    snapshot, so a split read could pair a generation with another write's log.
    """
    log.validate()
    return [
        str(row[0])
        for row in conn.execute(
            f"SELECT file_path FROM {log.table} WHERE generation > ? LIMIT ?",
            (generation, max(limit, 0) + 1),
        )
    ]


def catchup_is_eligible(
    c,
    epoch: int,
    gen: int,
    instance: int,
    *,
    run: tuple[int | None, int | None],
    max_generations: int,
) -> bool:
    """Whether a warm cache may be patched forward instead of fully reloaded.

    ONLY a forward generation delta on the same physical sidecar, entirely
    covered by the log's contiguous run, qualifies:

    * `upto == gen` — the sidecar's CURRENT generation was logged. Any bump that
      bypassed the logging helpers (an older generation-aware binary, a future
      in-tree writer, a manual repair) leaves `upto < gen` and is refused here.
    * `c.generation >= run_from` — and so was every generation since the cache
      was labelled, because the run is unbroken by construction.

    An epoch change (a re-embed replaced vectors the log never names), an
    instance change (the ABA case: the sidecar was deleted and recreated, so its
    counters restarted and its rows are unrelated), and a generation-0 legacy
    sidecar (mtime-keyed, no log history) all still force the full reload.
    """
    run_from, run_upto = run
    if c is None or gen < 1 or c.generation < 1:
        return False
    if c.epoch != epoch or c.instance != instance:
        return False
    if gen <= c.generation:  # already fresh, or a sidecar that moved backwards
        return False
    if run_upto != gen:
        return False  # the newest generation was not recorded by the log
    if run_from is None or c.generation < run_from:
        return False  # the window reaches back past a gap in the log
    return (gen - c.generation) <= max_generations


def catchup_paths(
    conn: sqlite3.Connection, log: PathChangeLog, cached, epoch: int, generation: int,
    instance: int, *, max_generations: int, max_paths: int,
) -> list[str] | None:
    """Return a complete bounded delta from this snapshot, or None when a full load is necessary."""
    if not catchup_is_eligible(
        cached, epoch, generation, instance,
        run=read_logged_run(conn, log), max_generations=max_generations,
    ):
        return None
    changed = changed_paths_since(conn, log, cached.generation, limit=max_paths)
    return changed if len(changed) <= max_paths else None


def peek_sidecar_token(
    path: Path, *, generation_key: str = "generation", nonblocking: bool = False
) -> tuple[int, int, int] | None:
    """Read `(epoch, generation, instance)` without creating or migrating a sidecar."""
    if not path.exists():
        return (0, 0, 0)
    try:
        # Optional readers neither wait for a writer nor recreate a sidecar removed during the read.
        conn = (
            sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.0)
            if nonblocking
            else sqlite3.connect(path)
        )
        try:
            has_meta = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
                ).fetchone()
                is not None
            )
            return (
                read_meta_token(conn, generation_key=generation_key)
                if has_meta
                else (0, 0, 0)
            )
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def sidecar_cache_token(path: Path) -> tuple[int, int, int]:
    """Read-only cache token for hot-cache freshness keys."""
    return peek_sidecar_token(path) or (0, 0, 0)


def cache_is_fresh(c, path: Path, epoch: int, gen: int, instance: int) -> bool:
    """Return whether a warm matrix cache can serve the current sidecar token."""
    if gen >= 1:
        return c.generation == gen and c.epoch == epoch and c.instance == instance
    try:
        return c.mtime == path.stat().st_mtime
    except OSError:
        return False


def try_serve_cached(
    c, path: Path, *, generation_key: str = "generation", nonblocking: bool = False
):
    """Return `c` if it can serve the current sidecar token, else None."""
    token = peek_sidecar_token(path, generation_key=generation_key, nonblocking=nonblocking)
    if token is None:
        # An optional listing loses a reference on contention; ordinary recall keeps its fallback.
        if nonblocking:
            return None
        if c is not None:
            log.warning(
                "sidecar token read failed for %s; serving the warm cache", path
            )
        return c
    if c is not None and cache_is_fresh(c, path, *token):
        return c
    return None
