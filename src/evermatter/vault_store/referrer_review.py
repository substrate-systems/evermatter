"""Retain the resolved link that a later page edit left detached or on an alias."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING

from ..governance import trusted_views

if TYPE_CHECKING:
    from ..attention import AttentionItem
    from ..epistemic_graph import UnitLink

TABLE = "store_unit_referrer_reviews"
PAGE_SIZE = 50
_SUBJECT_WHERE = "WHERE kind = ? AND target_path = ? AND fragment = ?"


@dataclass(frozen=True, slots=True)
class Subject:
    kind: str
    path: str
    fragment: str

    @property
    def partition(self) -> str:
        return f"unit-referrers:{self.kind}:{self.fragment}"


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


def cursor_subject(value: str) -> tuple[Subject, str] | None:
    """Read a referrer cursor. The review lookup still verifies its subject and authority."""
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list) or len(parsed) != 4 or not all(isinstance(item, str) for item in parsed):
        return None
    kind, path, fragment, after = parsed
    return Subject(kind, path, fragment), after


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


def _source_page(tx: Connection, subject: Subject, after: str, limit: int, *, through: str | None = None) -> list[str]:
    upper_bound = " AND source_path <= ?" if through is not None else ""
    arguments: tuple[str, ...] = (subject.kind, subject.path, subject.fragment, after)
    if through is not None:
        arguments = (*arguments, through)
    return [source for (source,) in tx.execute(
        f"SELECT DISTINCT source_path FROM {trusted_views.source(tx, TABLE)} {_SUBJECT_WHERE} AND source_path > ?"
        + upper_bound + " ORDER BY source_path LIMIT ?", (*arguments, limit),
    )]


def _subject_paths(tx: Connection, subjects: set[Subject]) -> dict[Subject, set[str]]:
    """Resolve the destination shared by the witnesses for each former address."""
    from .. import context_refs, semantic_units
    from . import unit_anchors

    paths = {subject: {subject.path} for subject in subjects if subject.kind == "detached"}
    alias_subjects = subjects.difference(paths)
    if not alias_subjects:
        return paths
    parents = dict(tx.execute(
        "SELECT p.path, p.parent_ref FROM json_each(?) AS wanted "
        f"CROSS JOIN {trusted_views.source(tx, 'graph_parent_refs')} AS p ON p.path = wanted.value",
        (json.dumps(sorted({subject.path for subject in alias_subjects})),),
    ))
    references = {
        subject: semantic_units._anchored_unit_ref(
            parents.get(subject.path) or context_refs.vault_ref(subject.path), subject.fragment.removeprefix("^"),
        ) for subject in alias_subjects
    }
    aliases = unit_anchors.lookup_many(tx, references.values())
    for subject, reference in references.items():
        if identity := aliases.get(reference):
            paths[subject] = {subject.path, identity.parent_path}
    return paths


def _one_page(root: Path, tx: Connection, subject: Subject, *, filter_sources: bool, after: str) -> Page | None:
    from .. import request_budget
    from ..governance import egress
    from .read import KEYS_PER_QUERY

    targets = _subject_paths(tx, {subject}).get(subject)
    if not targets or not targets <= egress.full_release_among(root, targets):
        return None
    if not filter_sources:
        (count,) = tx.execute(
            f"SELECT count(*) FROM (SELECT DISTINCT source_path FROM {trusted_views.source(tx, TABLE)} {_SUBJECT_WHERE})",
            (subject.kind, subject.path, subject.fragment),
        ).fetchone()
        return Page(subject, tuple(_source_page(tx, subject, after, PAGE_SIZE + 1)), count) if count else None

    # Current authority can change between pages. Recount the indexed ranges under this request's release decision.
    count = 0
    window: list[str] = []
    for cursor, through in ((after, None), ("", after)):
        if through == "":
            continue
        while True:
            request_budget.checkpoint()
            sources = _source_page(tx, subject, cursor, KEYS_PER_QUERY, through=through)
            if not sources:
                break
            visible = egress.full_release_among(root, sources)
            count += len(visible)
            if through is None and len(window) <= PAGE_SIZE:
                window.extend(source for source in sources if source in visible)
                del window[PAGE_SIZE + 1:]
            if len(sources) < KEYS_PER_QUERY:
                break
            cursor = sources[-1]
    return Page(subject, tuple(window), count) if count else None


def _inventory_batches(tx: Connection, *, owner: bool, batch_size: int) -> Iterator[list[tuple[str, str, str, str]]]:
    cursor = "", "", "", ""
    selected = "" if owner else " AND kind = 'detached'"
    while batch := tx.execute(
        f"SELECT DISTINCT kind, target_path, fragment, source_path FROM {trusted_views.source(tx, TABLE)} "
        "WHERE (kind, target_path, fragment, source_path) > (?, ?, ?, ?)" + selected +
        " ORDER BY kind, target_path, fragment, source_path LIMIT ?", (*cursor, batch_size),
    ).fetchall():
        yield batch
        if len(batch) < batch_size:
            return
        cursor = batch[-1]


def pages(root: Path, tx: Connection, *, owner: bool, subject: Subject | None = None, after: str = "") -> Iterator[Page]:
    """Yield a bounded path window and exact visible total per current review subject."""
    from .. import request_budget
    from ..governance import egress, lifecycle
    from .read import KEYS_PER_QUERY

    filter_sources = not owner or egress.restricted_release_filter(root) is not None or bool(lifecycle.tombstoned_paths(root))
    if subject is not None:
        if owner or subject.kind == "detached":
            page = _one_page(root, tx, subject, filter_sources=filter_sources, after=after)
            if page is not None:
                yield page
        return
    current = None
    count = 0
    window: list[str] = []
    for batch in _inventory_batches(tx, owner=owner, batch_size=KEYS_PER_QUERY):
        request_budget.checkpoint()
        targets = _subject_paths(tx, {Subject(kind, path, fragment) for kind, path, fragment, _ in batch})
        candidates = {path for paths in targets.values() for path in paths}
        if filter_sources:
            candidates.update(row[3] for row in batch)
        visible = egress.full_release_among(root, candidates)
        for kind, path, fragment, source in batch:
            key = Subject(kind, path, fragment)
            if key not in targets or not targets[key] <= visible or (filter_sources and source not in visible):
                continue
            if key != current:
                if current is not None:
                    yield Page(current, tuple(window), count)
                current, count, window = key, 0, []
            count += 1
            if len(window) <= PAGE_SIZE:
                window.append(source)
    if current is not None:
        yield Page(current, tuple(window), count)
