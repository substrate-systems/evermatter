"""Derived occurrence counts for the store-mode media allowance."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

# Source and attribute IDs are fields in the occurrence table, not media vocabulary.
BINDING, SIDE = range(2)
SIZE, DIGEST, REFERENCE = range(3)
Key = tuple[str, str]
Value = int | str
Fact = tuple[int, str, int, str, str]
Changes = Counter[tuple[int, int, Value]]


@dataclass(frozen=True, slots=True)
class Figure:
    """The charged size and identity of a stored version, with any disagreement."""

    size: int
    sha256: str
    reference: str
    conflict: bool


COUNTS = "media_version_occurrences"
FIGURES = "media_version_figures"
_COUNT_COLUMNS = ("object TEXT NOT NULL, version TEXT NOT NULL, source INTEGER NOT NULL, "
                  "attribute INTEGER NOT NULL, value NOT NULL, n INTEGER NOT NULL CHECK(n >= 0), "
                  "PRIMARY KEY (object, version, source, attribute, value)")
_FIGURE_COLUMNS = ("object TEXT NOT NULL, version TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, "
                   "reference TEXT NOT NULL, conflict_path TEXT, PRIMARY KEY (object, version)")


def create(conn: sqlite3.Connection, *, suffix: str = "", generation: int | None = None,
           temporary: bool = False) -> None:
    """Create a live, staged, or temporary pair with the same columns."""
    kind = "TEMP " if temporary else ""
    conn.execute(f"CREATE {kind}TABLE IF NOT EXISTS {COUNTS}{suffix} ({_COUNT_COLUMNS})")
    conn.execute(f"CREATE {kind}TABLE IF NOT EXISTS {FIGURES}{suffix} ({_FIGURE_COLUMNS})")
    if not temporary:
        index = f"{FIGURES}_conflicts" if generation is None else f"{FIGURES}_conflicts_{generation}"
        conn.execute(f"CREATE INDEX IF NOT EXISTS {index} "
                     f"ON {FIGURES}{suffix}(object, version, conflict_path) WHERE conflict_path IS NOT NULL")


def build(conn: sqlite3.Connection, bindings: str, sides: str, *, suffix: str) -> tuple[int, int]:
    """Build the entire version projection in temp storage.

    Bindings take precedence when choosing the charged size. Disagreement uses both sources.
    """
    create(conn, suffix=suffix, temporary=True)
    conn.execute(
        "CREATE TEMP TABLE version_census AS "
        f"SELECT json_extract(reference, '$.object') AS object, json_extract(reference, '$.version') AS version, "
        f"{BINDING} AS source, companion_rel, size, sha256, reference FROM {bindings} WHERE reference IS NOT NULL "
        f"UNION ALL SELECT object, version, {SIDE}, companion_rel, size, sha256, reference "
        f"FROM {sides} WHERE counted = 1",
    )
    conn.execute(
        f"INSERT INTO {COUNTS}{suffix} "
        f"SELECT object, version, source, attribute, CASE attribute WHEN {SIZE} THEN size "
        f"WHEN {DIGEST} THEN sha256 ELSE reference END AS value, COUNT(*) FROM version_census "
        f"CROSS JOIN (SELECT {SIZE} AS attribute UNION ALL SELECT {DIGEST} UNION ALL SELECT {REFERENCE}) "
        "GROUP BY object, version, source, attribute, value",
    )
    conn.execute(
        f"INSERT INTO {FIGURES}{suffix} SELECT object, version, "
        f"COALESCE(MIN(size) FILTER(WHERE source = {BINDING}), MIN(size)), MIN(sha256), MIN(reference), "
        "CASE WHEN MIN(size) <> MAX(size) OR MIN(sha256) <> MAX(sha256) OR MIN(reference) <> MAX(reference) "
        "THEN MIN(companion_rel) END FROM version_census GROUP BY object, version",
    )
    conn.execute("DROP TABLE version_census")
    used, conflicts = conn.execute(
        f"SELECT COALESCE(SUM(size), 0), COUNT(conflict_path) FROM {FIGURES}{suffix}",
    ).fetchone()
    return used, conflicts


def figure(conn: sqlite3.Connection, key: Key) -> Figure | None:
    row = conn.execute(
        f"SELECT size, sha256, reference, conflict_path IS NOT NULL FROM {FIGURES} WHERE object = ? AND version = ?",
        key,
    ).fetchone()
    return None if row is None else Figure(row[0], row[1], row[2], bool(row[3]))


def changes(removed: Iterable[Fact], added: Iterable[Fact]) -> Changes:
    delta: Changes = Counter()
    for rows, sign in ((removed, -1), (added, 1)):
        for source, _path, *values in rows:
            for attribute, value in enumerate(values):
                delta[source, attribute, value] += sign
    return delta


def _extrema(conn: sqlite3.Connection, key: Key, source: int, attribute: int,
             changed: dict[Value, int], *, existing: bool) -> tuple[Value, Value] | None:
    introduced = [value for value, n in changed.items() if n > 0]
    if not existing:
        return (min(introduced), max(introduced)) if introduced else None
    ends = []
    for order, choose in (("ASC", min), ("DESC", max)):
        rows = conn.execute(
            f"SELECT value, n FROM {COUNTS} WHERE object = ? AND version = ? AND source = ? AND attribute = ? "
            f"ORDER BY value {order}", (*key, source, attribute),
        )
        surviving = next((value for value, n in rows if n + changed.get(value, 0) > 0), None)
        candidates = introduced if surviving is None else [surviving, *introduced]
        if not candidates:
            return None
        ends.append(choose(candidates))
    return ends[0], ends[1]


def revised(conn: sqlite3.Connection, key: Key, delta: Changes, before: Figure | None) -> Figure | None:
    """Correct indexed extrema. Each seek skips only values removed by this edit."""
    by_field: dict[tuple[int, int], dict[Value, int]] = {}
    for (source, attribute, value), count in delta.items():
        if count:
            by_field.setdefault((source, attribute), {})[value] = count
    if not by_field:
        return before
    unchanged = (before.size, before.sha256, before.reference) if before is not None and not before.conflict else None
    chosen: list[Value] = []
    conflict = False
    for attribute in (SIZE, DIGEST, REFERENCE):
        from_bindings = by_field.get((BINDING, attribute), {})
        from_sides = by_field.get((SIDE, attribute), {})
        if unchanged is not None and not from_bindings and not from_sides:
            # A clean figure proves the union has exactly one value for each unchanged attribute.
            chosen.append(unchanged[attribute])
            continue
        bound = _extrema(
            conn, key, BINDING, attribute, from_bindings, existing=before is not None,
        )
        side = _extrema(
            conn, key, SIDE, attribute, from_sides, existing=before is not None,
        )
        ends = (*(() if bound is None else bound), *(() if side is None else side))
        if not ends:
            return None
        minimum, maximum = min(ends), max(ends)
        chosen.append(bound[0] if attribute == SIZE and bound is not None else minimum)
        conflict |= minimum != maximum
    return Figure(int(chosen[SIZE]), str(chosen[DIGEST]), str(chosen[REFERENCE]), conflict)


def publish(conn: sqlite3.Connection, key: Key, delta: Changes, current: Figure | None,
            conflict_path: str | None) -> None:
    """Update only the occurrences and figure named by the edit."""
    for (source, attribute, value), count in delta.items():
        args = (*key, source, attribute, value)
        if count > 0:
            conn.execute(
                f"INSERT INTO {COUNTS} VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(object, version, source, attribute, value) DO UPDATE SET n = n + excluded.n",
                (*args, count),
            )
        elif count < 0:
            row = conn.execute(
                f"UPDATE {COUNTS} SET n = n + ? WHERE object = ? AND version = ? AND source = ? "
                "AND attribute = ? AND value = ? RETURNING n", (count, *args),
            ).fetchone()
            if row is None:
                raise sqlite3.IntegrityError("a media version occurrence was missing")
            if row[0] == 0:
                conn.execute(
                    f"DELETE FROM {COUNTS} WHERE object = ? AND version = ? AND source = ? "
                    "AND attribute = ? AND value = ?", args,
                )
    if current is None:
        conn.execute(f"DELETE FROM {FIGURES} WHERE object = ? AND version = ?", key)
    else:
        conn.execute(
            f"INSERT OR REPLACE INTO {FIGURES} VALUES (?, ?, ?, ?, ?, ?)",
            (*key, current.size, current.sha256, current.reference, conflict_path),
        )


def conflict_paths(conn: sqlite3.Connection, *, skip: set[Key] | None = None, limit: int) -> list[str]:
    """Return a bounded set of witnesses, plus one candidate for each excluded version."""
    excluded = set() if skip is None else skip
    rows = conn.execute(
        f"SELECT object, version, conflict_path FROM {FIGURES} WHERE conflict_path IS NOT NULL "
        "ORDER BY object, version LIMIT ?", (limit + len(excluded),),
    )
    return [path for obj, version, path in rows if (obj, version) not in excluded][:limit]
