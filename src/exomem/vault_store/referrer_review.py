"""Retain the resolved link that a later page edit left detached or on an alias."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..attention import AttentionItem
    from ..epistemic_graph import UnitLink

TABLE = "store_unit_referrer_reviews"
PAGE_SIZE = 50


@dataclass(frozen=True, slots=True)
class Subject:
    kind: str
    path: str
    fragment: str


def subject_of(item: AttentionItem) -> Subject | None:
    for reason in item.reasons:
        meta = reason.get("meta") or {}
        if "referrer_kind" in meta:
            return Subject(meta["referrer_kind"], item.path, meta["unit_fragment"])
        if meta.get("unit_id") and meta.get("anchor"):
            return Subject("detached", item.path, "^" + meta["anchor"])
    return None


@dataclass(frozen=True, slots=True)
class Page:
    subject: Subject
    referrers: tuple[str, ...]
    total: int

    def as_dict(self) -> dict:
        paths = self.referrers[:PAGE_SIZE]
        after = paths[-1] if len(self.referrers) > PAGE_SIZE else None
        continuation = None if after is None else json.dumps([
            self.subject.kind, self.subject.path, self.subject.fragment, after,
        ], separators=(",", ":"))
        return {"paths": list(paths), "total": self.total, "continuation": continuation}


def after_cursor(subject: Subject, value: str) -> str:
    from ..cli_ops import OpError

    try:
        kind, path, fragment, after = json.loads(value)
        if (kind, path, fragment) != (subject.kind, subject.path, subject.fragment) or not isinstance(after, str):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise OpError("INVALID_CURSOR", "use the continuation from this unit reference review item") from error
    return after


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS store_unit_referrer_reviews (
        source_path TEXT NOT NULL,
        raw_target TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('alias', 'alias-conflict', 'detached')),
        target_path TEXT NOT NULL,
        fragment TEXT NOT NULL,
        PRIMARY KEY (source_path, raw_target)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE INDEX IF NOT EXISTS store_unit_referrer_reviews_subject
        ON store_unit_referrer_reviews(kind, target_path, fragment, source_path)""")


def replace_source(tx: Connection, path: str, links: Iterable[UnitLink]) -> None:
    """Keep a prior binding only while the same authored link still needs repair."""
    aliases = {}
    unresolved = set()
    for link in links:
        if link.alias_source_path is not None:
            kind = "alias-conflict" if link.alias_conflict else "alias"
            aliases[link.raw_target] = Subject(kind, link.alias_source_path, link.fragment)
        elif link.resolution == "missing":
            unresolved.add(link.raw_target)
    previous = {
        raw: Subject(kind, target, fragment) for raw, kind, target, fragment in tx.execute(
            "SELECT raw_target, kind, target_path, fragment FROM store_unit_referrer_reviews WHERE source_path = ?",
            (path,),
        )
    }
    detached = {}
    if unresolved:
        keys = (path, json.dumps(sorted(unresolved)))
        for raw, target, fragment in tx.execute(
            "SELECT l.raw_target, l.target_path, l.fragment FROM json_each(?2) AS wanted "
            "CROSS JOIN graph_unit_links AS l INDEXED BY idx_graph_unit_links_authored "
            "ON l.source_path = ?1 AND l.raw_target = wanted.value "
            "WHERE l.resolution = 'unit' AND l.target_path IS NOT NULL",
            keys,
        ):
            detached[raw] = Subject("detached", target, fragment)
    for raw, prior in previous.items():
        if raw in unresolved and raw not in detached:
            detached[raw] = Subject("detached", prior.path, prior.fragment)
    proposed = {**detached, **aliases}
    if proposed == previous:
        return
    tx.execute("DELETE FROM store_unit_referrer_reviews WHERE source_path = ?", (path,))
    tx.executemany(
        "INSERT INTO store_unit_referrer_reviews VALUES (?, ?, ?, ?, ?)",
        ((path, raw, subject.kind, subject.path, subject.fragment) for raw, subject in proposed.items()),
    )


def ready(tx: Connection) -> bool:
    from . import rederive

    return rederive.read(tx, include_link_proof=True).state == rederive.CURRENT and not tx.execute(
        "SELECT 1 FROM store_derivation_queue LIMIT 1",
    ).fetchone()


def pages(root: Path, tx: Connection, *, owner: bool, subject: Subject | None = None, after: str = "") -> Iterator[Page]:
    """Count each currently visible referring page before taking its bounded window."""
    from .. import request_budget
    from ..governance import egress
    from .read import KEYS_PER_QUERY

    selected = "" if subject is None else "WHERE kind = ? AND target_path = ? AND fragment = ? "
    arguments = () if subject is None else (subject.kind, subject.path, subject.fragment)
    rows = tx.execute(
        "SELECT DISTINCT kind, target_path, fragment, source_path FROM store_unit_referrer_reviews "
        + selected + "ORDER BY kind, target_path, fragment, source_path", arguments,
    )
    current = None
    count = 0
    window: list[str] = []
    while batch := list(islice(rows, KEYS_PER_QUERY)):
        request_budget.checkpoint()
        if not owner:
            visible = egress.full_release_among(root, {path for _, target, _, source in batch for path in (target, source)})
            batch = [row for row in batch if row[0] == "detached" and row[1] in visible and row[3] in visible]
        for kind, path, fragment, source in batch:
            key = Subject(kind, path, fragment)
            if key != current:
                if current is not None:
                    yield Page(current, tuple(window), count)
                current, count, window = key, 0, []
            count += 1
            if source > after and len(window) <= PAGE_SIZE:
                window.append(source)
    if current is not None:
        yield Page(current, tuple(window), count)
