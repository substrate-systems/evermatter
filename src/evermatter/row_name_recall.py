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
    #: The distinct rows of all names of a collection.
    totals: dict[str, int] = field(default_factory=dict)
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
            names = _choose(root, session, index, texts, stretches, until, state)
            if names.found.state == record_word_recall.COMPLETE and _leaves_rows_out(session, index, until):
                names = replace(names, found=replace(names.found, state=record_word_recall.UNCOVERED))
            return names
    except Exception:  # noqa: BLE001 - a missing lookup must not take the reply with it
        log.debug("could not finish looking up row names", exc_info=True)
        return INCOMPLETE


def _leaves_rows_out(session, index, until):
    """Whether the caller sees a collection that decides its rows one by one. The lookup serves no row of it.

    Each collection is asked, not only those with a hit, so the answer does not tell that a withheld row matched. The
    read engine needs no such question: it serves no vault with a policy, an excluded folder or a tombstone.
    """
    if session.authorization.uniform_release():
        return False
    for cid in sorted(index.current):
        if time.monotonic() >= until:
            return True
        try:
            if not session.admit_lookup(cid, visit_rows=False).uniform:
                return True
        except QueryError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                return True
    return False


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


class _Late(Exception):
    """The time of the choice ended."""


def _in_time(until):
    if time.monotonic() >= until:
        raise _Late


def _choose(root, session, index, texts, stretches, until, state):
    """The names that the turn means, with their rows. A cut keeps each name that was finished.

    The longest stretch goes first, so a cut never serves a name inside a longer one that it did not reach.
    """
    spans = sorted(((span, key) for key, held in stretches.items() for span in held),
                   key=lambda each: (each[0].start - each[0].end, each[0].source, each[0].start))
    asked = json.dumps(list(dict.fromkeys(key for _, key in spans)))
    hits, stems, admitted, done = {}, {}, {}, []
    unproven = []
    # Half of the time is left for the spellings and the rows, so what this step found is not lost when it is cut.
    halfway = (time.monotonic() + until) / 2
    try:
        for key, cid, name, flags, n in index.db.execute(
                "SELECT c.* FROM json_each(?) q CROSS JOIN counts c ON c.key=q.value WHERE c.n<=? OR c.flags<>0",
                (asked, row_names.MAX_ROWS)):
            if time.monotonic() >= halfway:
                state = record_word_recall.INCOMPLETE
                break
            if cid not in index.current:
                continue
            if cid not in admitted:
                admitted[cid] = None
                try:
                    lookup = session.admit_lookup(cid, visit_rows=False)
                    admitted[cid] = lookup if lookup.uniform else None
                except QueryError as error:
                    if error.code != "COLLECTION_NOT_FOUND":
                        state = record_word_recall.INCOMPLETE
            if admitted[cid] is None or name not in admitted[cid].plan.whole_fields:
                continue
            hits.setdefault(key, {}).setdefault(cid, []).append((name, flags, n))
            if any(span.real == 2 for span in stretches[key]):
                stems[key] = {stem for word in key.split() if word not in index.stops
                              for unit in bm25.token_units(word, query=True) for stem in unit.stems}
        rare = (record_word_recall._uncommon(root, sorted(set().union(*stems.values())), (until - time.monotonic()) / 2)
                if stems else frozenset())
        if rare is None:
            state = record_word_recall.INCOMPLETE
        stored, taken, triples = {}, [], {}
        for span, key in spans:
            if key not in hits or any(other.source == span.source and other.start <= span.start and span.end <= other.end
                                      for other in taken):
                continue
            _in_time(until)
            strong = span.real >= 3 or span.real == 2 and bool(stems[key].intersection(rare or ()))
            text, spellings = span.text, frozenset()
            if strong or span.weak:
                if key not in stored:
                    stored[key] = {(cid, name): _spellings(index.db, key, cid, name, until)
                                   for cid, held in hits[key].items() for name, *_ in held}
                text, spellings = row_names.meant(texts[span.source], span, key, set().union(*stored[key].values()),
                                                  strong=strong)
            if not spellings:
                if span.likely:
                    unproven.append(span)
                continue
            taken.append(span)
            for cid, held in hits[key].items():
                # One name is served once, however often the turn says it.
                new = spellings.difference(*(group.spellings for _, _, other, group, _ in done if (other, group.key) == (cid, key)))
                places = {name: [(key, name, one) for one in stored[key][cid, name] if one in new] for name, *_ in held}
                places = {name: found for name, found in places.items() if found}
                if not places:
                    continue
                shown = tuple(name for name, flags, n in held
                              if name in places and (n <= row_names.MAX_ROWS or flags != row_name_index.KEY_PART))
                every = [one for found in places.values() for one in found]
                counts = {name: n for name, _, n in held}
                whole = len(places) == 1 and all(len(found) == len(stored[key][cid, name]) for name, found in places.items())
                count = counts[next(iter(places))] if whole else _count(index.db, cid, every)
                group = row_names.Group(key, text, tuple(places), shown, frozenset(one for *_, one in every), count)
                ids = sorted({row_id for name in shown for one in places[name]
                              for row_id in _first_rows(index.db, cid, one, until)})[:row_names.MAX_ROWS]
                before = triples.get(cid, [])
                total = _count(index.db, cid, before + every) if before else count
                triples[cid] = before + every
                done.append(((not strong, span.source, span.start, cid), total, cid, group, ids))
    except _Late:
        state = record_word_recall.INCOMPLETE
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
            raise
        state = record_word_recall.INCOMPLETE
    weak = min(unproven, key=lambda span: (span.source, span.start, span.end)).text if unproven else ""
    groups, matches, collections, totals = {}, {}, {}, {}
    for _, total, cid, group, ids in sorted(done, key=lambda each: each[0]):
        manifest = admitted[cid].manifest
        collections[cid] = manifest.title, manifest.path
        groups.setdefault(cid, []).append(group)
        totals[cid] = max(total, totals.get(cid, 0))
        by_id = matches.setdefault(cid, {})
        for row_id in ids:
            previous = by_id.get(row_id)
            by_id[row_id] = record_words.Match(record_words.Row(cid, row_id, 0, ()),
                                               (*previous.words, group.key) if previous else (group.key,))
    return Names(record_word_recall.Found({cid: tuple(rows.values()) for cid, rows in matches.items()}, state=state),
                 groups, collections, totals, weak)


def _spellings(db, key, cid, name, until):
    """Every stored spelling of one key in one field. Each costs one seek, however many rows share it."""
    found = [""]
    while True:
        _in_time(until)
        row = db.execute("SELECT spelling FROM names WHERE key=? AND collection=? AND field=? AND spelling>? "
                         "ORDER BY spelling LIMIT 1", (key, cid, name, found[-1])).fetchone()
        if row is None:
            return found[1:]
        found += row


def _first_rows(db, cid, place, until):
    _in_time(until)
    key, name, spelling = place
    return [row_id for row_id, in db.execute(
        "SELECT row_id FROM names WHERE key=? AND collection=? AND field=? AND spelling=? ORDER BY row_id LIMIT ?",
        (key, cid, name, spelling, row_names.MAX_ROWS))]


def _count(db, cid, places):
    """The distinct rows of one collection at these keys, fields and spellings."""
    return db.execute(
        "SELECT count(DISTINCT n.row_id) FROM json_each(?) q CROSS JOIN names n ON n.key=json_extract(q.value,'$[0]') "
        "AND n.collection=? AND n.field=json_extract(q.value,'$[1]') AND n.spelling=json_extract(q.value,'$[2]')",
        (json.dumps(places, ensure_ascii=False), cid)).fetchone()[0]
