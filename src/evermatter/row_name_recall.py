"""Look up ordered stretches of a turn before the optional parts of recall."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field, replace
from itertools import chain

from . import bm25, record_word_recall, record_words, records_rows, row_name_index, row_names
from .query_engine.errors import QueryError

log = logging.getLogger(__name__)
#: The shares of the block's time by which the walk over the message, and then the choice among its hits, must end. The
#: choice has time of its own, so a walk that was cut still gives what it found.
WALK_SHARE, SHARE = 0.15, 0.3
_NEAREST = ("SELECT coalesce((SELECT key FROM counts WHERE key>=q.value ORDER BY key LIMIT 1),'') FROM json_each(?) q"
            " ORDER BY q.id")


def applies(root):
    return row_names.enabled() and records_rows.edits_whole(root)


@dataclass(frozen=True)
class Names:
    found: record_word_recall.Found = field(default_factory=record_word_recall.Found)
    groups: dict[str, list[row_names.Group]] = field(default_factory=dict)
    collections: dict[str, tuple[str, str]] = field(default_factory=dict)
    stops: frozenset[str] = frozenset()
    weak: str = ""
    #: Seconds that the lookup took. The word lookup after it gets them back.
    seconds: float = 0.0


INCOMPLETE = Names(record_word_recall.Found(state=record_word_recall.INCOMPLETE))


def find(root, texts, reads, seconds) -> Names:
    started = time.monotonic()
    return replace(_find(root, texts, reads, started, seconds), seconds=time.monotonic() - started)


def _find(root, texts, reads, started, seconds) -> Names:
    if seconds <= 0:
        return INCOMPLETE
    if reads is None:
        from .collection_store import connection

        return INCOMPLETE if connection.store_path(root).exists() else Names()
    try:
        with reads.session(root) as session, row_name_index.snapshot(root, session.connection) as index:
            state = (record_word_recall.INCOMPLETE if index.behind else
                     record_word_recall.UNCOVERED if index.uncovered else record_word_recall.COMPLETE)
            if not index.current:
                return Names(record_word_recall.Found(state=state))
            stretches, cut = row_names.held_stretches(texts, index.stops, _asks(index.db, started + seconds * WALK_SHARE))
            if cut:
                state = record_word_recall.INCOMPLETE
            until = started + seconds * SHARE
            index.db.set_progress_handler(lambda: time.monotonic() >= until, 200)
            return _choose(root, session, index, stretches, until, state)
    except Exception:  # noqa: BLE001 - a missing lookup must not take the reply with it
        log.debug("could not finish looking up row names", exc_info=True)
        return INCOMPLETE


def _asks(db, until):
    """The question of `row_names.held_stretches`, put to the index until the time ends."""
    db.set_progress_handler(lambda: time.monotonic() >= until, 200)

    def ask(asked, nearest):
        if time.monotonic() >= until:
            return False
        try:
            found = db.execute(_NEAREST, (json.dumps(asked, ensure_ascii=False),)).fetchall()
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise
            return False
        nearest.update(zip(asked, chain.from_iterable(found), strict=True))
        return True

    return ask


def _choose(root, session, index, stretches, until, state):
    hits, stems, admitted = [], {}, {}
    for key, cid, name, flags, n in index.db.execute(
            "SELECT c.* FROM json_each(?) q CROSS JOIN counts c ON c.key=q.value WHERE c.n<=? OR c.flags<>0",
            (json.dumps(list(stretches)), row_names.MAX_ROWS)):
        if cid not in index.current:
            continue
        if time.monotonic() >= until:
            return INCOMPLETE
        try:
            if cid not in admitted:
                admitted[cid] = session.admit_lookup(cid, visit_rows=False)
            lookup = admitted[cid]
        except QueryError as error:
            if error.code == "COLLECTION_NOT_FOUND":
                continue
            raise
        if not lookup.uniform or name not in lookup.plan.whole_fields:
            continue
        hits.append((key, cid, name, flags, n))
        if any(span.real == 2 for span in stretches[key]):
            stems[key] = {stem for word in key.split() if word not in index.stops
                          for unit in bm25.token_units(word, query=True) for stem in unit.stems}
    rare = (record_word_recall._uncommon(root, sorted(set().union(*stems.values())), (until - time.monotonic()) / 2)
            if stems else frozenset())
    if rare is None:
        state = record_word_recall.INCOMPLETE
    accepted, unproven = [], []
    for key, cid, name, flags, n in hits:
        for span in stretches[key]:
            if time.monotonic() >= until:
                return INCOMPLETE
            strong = span.real >= 3 or span.real == 2 and bool(stems[key].intersection(rare or ()))
            if not strong and (not span.weak or not index.db.execute(
                    "SELECT 1 FROM names WHERE key=? AND collection=? AND field=? AND spelling=? LIMIT 1",
                    (key, cid, name, span.text)).fetchone()):
                if span.likely:
                    unproven.append(span)
                continue
            counted = n > row_names.MAX_ROWS and flags == row_name_index.KEY_PART
            accepted.append((not strong, span, cid, name, key, n, counted))
    accepted.sort(key=lambda hit: (hit[0], hit[1].source, hit[1].start, -hit[1].end, hit[2], hit[3]))
    weak = min(unproven, key=lambda span: (span.source, span.start, span.end)).text if unproven else ""
    # For stretches with the same start, the longest must be seen first.
    longest = set()
    ends = {}
    for span in sorted({hit[1] for hit in accepted}, key=lambda s: (s.source, s.start, -s.end)):
        if span.end > ends.get(span.source, -1):
            longest.add(span)
            ends[span.source] = span.end
    groups, matches, collections = {}, {}, {}
    seen = set()
    for is_weak, span, cid, name, key, n, counted in accepted:
        if time.monotonic() >= until:
            state = record_word_recall.INCOMPLETE
            break
        if (cid, name, key) in seen or span not in longest:
            continue
        seen.add((cid, name, key))
        group = row_names.Group(name, key, span.text, n, is_weak, counted)
        manifest = admitted[cid].manifest
        collections[cid] = manifest.title, manifest.path
        groups.setdefault(cid, []).append(group)
        by_id = matches.setdefault(cid, {})
        if counted:
            continue
        spelling = " AND spelling=?" if is_weak else ""
        ids = index.db.execute(
            "SELECT row_id FROM names WHERE key=? AND collection=? AND field=?" + spelling + " ORDER BY row_id LIMIT ?",  # noqa: S608
            (key, cid, name, *((span.text,) if is_weak else ()), row_names.MAX_ROWS))
        for row_id, in ids:
            row = record_words.Row(cid, row_id, 0, ())
            previous = by_id.get(row_id)
            keys = (*previous.words, key) if previous else (key,)
            by_id[row_id] = record_words.Match(row, keys)
    return Names(record_word_recall.Found({cid: tuple(rows.values()) for cid, rows in matches.items()}, state=state),
                 groups, collections, index.stops, weak)
