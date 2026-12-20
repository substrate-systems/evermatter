"""Durable public supplier pages and content notice fences."""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS page (
    id INTEGER PRIMARY KEY,
    item TEXT NOT NULL,
    part TEXT NOT NULL,
    provider TEXT NOT NULL,
    thread TEXT NOT NULL,
    cursor TEXT NOT NULL,
    payload BLOB NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    next_cursor TEXT,
    size INTEGER NOT NULL,
    UNIQUE (item, part, provider, thread, cursor)
);
CREATE INDEX IF NOT EXISTS page_expiry ON page(expires_at, id);
CREATE INDEX IF NOT EXISTS page_acquisition ON page(acquired_at, id);
CREATE TABLE IF NOT EXISTS capacity (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    pages INTEGER NOT NULL,
    bytes INTEGER NOT NULL
);
INSERT OR IGNORE INTO capacity VALUES (1, 0, 0);
CREATE TRIGGER IF NOT EXISTS page_added AFTER INSERT ON page BEGIN
    UPDATE capacity SET pages = pages + 1, bytes = bytes + NEW.size WHERE singleton = 1;
END;
CREATE TRIGGER IF NOT EXISTS page_removed AFTER DELETE ON page BEGIN
    UPDATE capacity SET pages = pages - 1, bytes = bytes - OLD.size WHERE singleton = 1;
END;
CREATE TABLE IF NOT EXISTS notice (
    item TEXT PRIMARY KEY,
    generation INTEGER NOT NULL,
    blocked INTEGER NOT NULL CHECK (blocked IN (0, 1)),
    changed_at REAL NOT NULL
);
"""

_KEY = "item = ? AND part = ? AND provider = ? AND thread = ? AND cursor = ?"


class PublicCacheUnavailable(RuntimeError):
    """Public pages and their notice state cannot be safely used."""


@dataclass(frozen=True, slots=True)
class CacheKey:
    provider: str
    item: str
    part: str
    thread: str | None = None
    cursor: str | None = None

    def __post_init__(self) -> None:
        if not self.provider or not self.item or not self.part or self.thread == "" or self.cursor == "":
            raise ValueError("the cache key requires an item, part, provider, and nonempty pagination fields")

    def _values(self) -> tuple[str, str, str, str, str]:
        return self.item, self.part, self.provider, self.thread or "", self.cursor or ""


@dataclass(frozen=True, slots=True)
class CachePage:
    """Trimmed serialized part and original UTC acquisition time in epoch seconds."""

    payload: bytes
    acquired_at: float
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class PublicProof:
    """Positive evidence from trusted broker policy for this exact fetched page."""

    key: CacheKey
    page: CachePage
    observed_at: float
    expires_at: float


@dataclass(frozen=True, slots=True)
class NoticeFence:
    item: str
    generation: int


@dataclass(frozen=True, slots=True)
class CacheHit:
    page: CachePage
    expires_at: float
    fence: NoticeFence


def _notice(conn: sqlite3.Connection, item: str) -> tuple[int, bool, float | None]:
    row = conn.execute(
        "SELECT generation, blocked, changed_at FROM notice WHERE item = ?", (item,),
    ).fetchone()
    return (0, False, None) if row is None else row


def _expire(conn: sqlite3.Connection, now: float, retention: float, limit: int) -> int:
    expired = conn.execute(
        "DELETE FROM page WHERE id IN ("
        "SELECT id FROM page WHERE expires_at <= ? ORDER BY expires_at, id LIMIT ?)",
        (now, limit),
    ).rowcount
    if expired < limit:
        # A deployment may shorten retention for pages written under the earlier policy.
        expired += conn.execute(
            "DELETE FROM page WHERE id IN ("
            "SELECT id FROM page WHERE acquired_at <= ? ORDER BY acquired_at, id LIMIT ?)",
            (now - retention, limit - expired),
        ).rowcount
    return expired


class SupplierPublicCache:
    """Broker storage for public parts only. Authorize the grant before lookup.

    The page budget includes key, payload, and cursor bytes. The row limit
    bounds SQLite row overhead. Durable notice rows outlive page eviction.
    """

    def __init__(
        self, path: Path, *, max_bytes: int, max_rows: int, max_page_bytes: int,
        max_pages_per_part: int, retention_seconds: float, eviction_batch: int,
    ):
        for limit in (max_bytes, max_rows, max_page_bytes, max_pages_per_part, eviction_batch):
            if type(limit) is not int or not 0 < limit <= (1 << 63) - 1:
                raise ValueError("cache limits must be positive integers within SQLite's range")
        if not math.isfinite(retention_seconds) or retention_seconds <= 0:
            raise ValueError("cache retention must be positive and finite")
        self._max_bytes = max_bytes
        self._max_rows = max_rows
        self._max_page_bytes = max_page_bytes
        self._max_pages_per_part = max_pages_per_part
        self._retention = retention_seconds
        self._eviction_batch = eviction_batch
        self._uri = path.resolve().as_uri() + "?mode=rw"
        try:
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA synchronous=FULL")
                conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
        except sqlite3.Error as error:
            raise PublicCacheUnavailable("supplier public cache is unavailable") from error

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self._uri, uri=True)) as conn, conn:
                if write:
                    conn.execute("PRAGMA synchronous=FULL")
                    conn.execute("PRAGMA secure_delete=ON")
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        except sqlite3.Error as error:
            raise PublicCacheUnavailable("supplier public cache is unavailable") from error

    def snapshot(self, item: str) -> NoticeFence | None:
        with self._transaction() as conn:
            generation, blocked, _ = _notice(conn, item)
            return None if blocked else NoticeFence(item, generation)

    def is_current(self, fence: NoticeFence) -> bool:
        return self.snapshot(fence.item) == fence

    def get(self, key: CacheKey, *, now: float | None = None) -> CacheHit | None:
        """Return an immutable copy. Recheck its fence and expiry before use."""
        with self._transaction() as conn:
            generation, blocked, _ = _notice(conn, key.item)
            if blocked:
                return None
            now = time.time() if now is None else now
            row = conn.execute(
                f"SELECT payload, acquired_at, next_cursor, min(expires_at, acquired_at + ?) "
                f"FROM page WHERE {_KEY} AND expires_at > ? AND acquired_at BETWEEN ? AND ? "
                "AND size <= ?",
                (self._retention, *key._values(), now, now - self._retention, now,
                 min(self._max_page_bytes, self._max_bytes)),
            ).fetchone()
            if row is None or row[3] <= now:
                return None
            payload, acquired_at, next_cursor, expires_at = row
            return CacheHit(CachePage(payload, acquired_at, next_cursor), expires_at, NoticeFence(key.item, generation))

    def put(
        self, key: CacheKey, page: CachePage, *, proof: PublicProof | None,
        fence: NoticeFence | None, now: float | None = None,
    ) -> bool:
        """Publish a page only with matching proof and a current admission fence."""
        if (proof is None or proof.key != key or proof.page != page or fence is None or fence.item != key.item
                or type(page.payload) is not bytes or len(page.payload) > self._max_page_bytes
                or not all(math.isfinite(value) for value in (page.acquired_at, proof.observed_at, proof.expires_at))):
            return False
        strings = (*key._values(), page.next_cursor or "")
        limit = min(self._max_bytes, self._max_page_bytes)
        if len(page.payload) + sum(map(len, strings)) > limit:
            return False
        size = len(page.payload) + sum(len(value.encode("utf-8")) for value in strings)
        if size > limit:
            return False

        with self._transaction(write=True) as conn:
            generation, blocked, changed_at = _notice(conn, key.item)
            now = time.time() if now is None else now
            expires_at = min(proof.expires_at, page.acquired_at + self._retention)
            if (blocked or generation != fence.generation
                    or (changed_at is not None and proof.observed_at <= changed_at)
                    or not page.acquired_at <= proof.observed_at <= now < expires_at):
                return False

            evicted = _expire(conn, now, self._retention, self._eviction_batch)
            existing = conn.execute(f"SELECT id, size FROM page WHERE {_KEY}", key._values()).fetchone()
            if existing is None and conn.execute(
                "SELECT 1 FROM page WHERE item = ? AND part = ? LIMIT 1 OFFSET ?",
                (key.item, key.part, self._max_pages_per_part - 1),
            ).fetchone() is not None:
                return False

            rows, stored = conn.execute("SELECT pages, bytes FROM capacity WHERE singleton = 1").fetchone()
            if existing is None:
                rows += 1
            else:
                stored -= existing[1]
            remaining = self._eviction_batch - evicted
            exclude = None if existing is None else existing[0]
            if rows > self._max_rows or stored + size > self._max_bytes:
                candidates = conn.execute(
                    "SELECT size FROM page WHERE id IS NOT ? ORDER BY expires_at, id LIMIT ?",
                    (exclude, remaining),
                ).fetchall()
                for count, (reclaimed,) in enumerate(candidates, 1):
                    rows -= 1
                    stored -= reclaimed
                    if rows <= self._max_rows and stored + size <= self._max_bytes:
                        conn.execute(
                            "DELETE FROM page WHERE id IN ("
                            "SELECT id FROM page WHERE id IS NOT ? ORDER BY expires_at, id LIMIT ?)",
                            (exclude, count),
                        )
                        break
                else:
                    return False
            if existing is not None:
                conn.execute("DELETE FROM page WHERE id = ?", (existing[0],))
            conn.execute(
                "INSERT INTO page (item, part, provider, thread, cursor, payload, acquired_at, expires_at, next_cursor, size) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*key._values(), page.payload, page.acquired_at, expires_at, page.next_cursor, size),
            )
            return True

    def expire(self, *, now: float | None = None) -> int:
        """Remove one bounded batch of expired pages, including when traffic is idle."""
        with self._transaction(write=True) as conn:
            return _expire(conn, time.time() if now is None else now, self._retention, self._eviction_batch)

    def notice(self, item: str, *, now: float | None = None) -> None:
        """Block this canonical item across suppliers and remove all of its pages."""
        with self._transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notice VALUES (?, 1, 1, ?) ON CONFLICT (item) DO UPDATE SET "
                "generation = generation + 1, blocked = 1, changed_at = max(changed_at, excluded.changed_at)",
                (item, time.time() if now is None else now),
            )
            conn.execute("DELETE FROM page WHERE item = ?", (item,))

    def clear_notice(self, item: str, *, now: float | None = None) -> None:
        """Allow newly admitted jobs with proof observed after the clear."""
        with self._transaction(write=True) as conn:
            conn.execute(
                "UPDATE notice SET generation = generation + 1, blocked = 0, changed_at = max(changed_at, ?) "
                "WHERE item = ? AND blocked = 1",
                (time.time() if now is None else now, item),
            )
