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
#: The lookup has a time of its own, apart from the block's. Its own work is a few seeks, so only a slow service or
#: a slow count of the pages meets the end of it, and there a name that the turn writes must still be found.
SECONDS = 1.0
#: The share of that time by which the walk over the message must end. The choice among its hits has the rest, so a walk
#: that was cut still gives what it found.
WALK_SHARE = 0.5
#: What the lookup may take of a recall that has no time for both itself and the blocks after it.
SHORT_SHARE = 0.3
#: The time that the count of a name's words on pages is asked to keep. It can run past that.
COUNT_SECONDS = 0.1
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


INCOMPLETE = Names(record_word_recall.Found(state=record_word_recall.INCOMPLETE))


def find(root, texts, reads, seconds) -> Names:
    started, names = time.monotonic(), None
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
            until = started + seconds
            index.db.set_progress_handler(lambda: time.monotonic() >= until, 200)
            names = _choose(root, session, index, texts, stretches, until, state)
            if names.found.state == record_word_recall.COMPLETE and _leaves_rows_out(session, index, until):
                names = replace(names, found=replace(names.found, state=record_word_recall.UNCOVERED))
            return names
    except Exception as error:  # noqa: BLE001 - a missing lookup must not take the reply with it
        log.debug("could not finish looking up row names", exc_info=True)
        # The time can end after the choice, and then the session ends with this error. The choice is finished, and the
        # caller reads each row again under admission, so its names stand.
        ended_late = isinstance(error, QueryError) and error.code == "QUERY_TIMEOUT"
        return names if names is not None and ended_late else INCOMPLETE


def _leaves_rows_out(session, index, until):
    """Whether the caller sees a collection that decides its rows one by one. The lookup serves no row of it.

    Each collection is asked, not only those with a hit, so the answer does not tell that a withheld row matched. The
    read engine needs no such question: it serves no vault with a policy, an excluded folder or a tombstone.
    """
    if session.authorization.access_blocked:
        return True  # The access rules cannot be read, so the lookup served no row at all.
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

    The longest stretch goes first, so a cut never serves a name inside a longer one that it did not reach. What the turn
    writes comes before the other spellings of a strong name.
    """
    spans = sorted(((span, key) for key, held in stretches.items() for span in held),
                   key=lambda each: (each[0].start - each[0].end, each[0].source, each[0].start))
    asked = json.dumps(list(dict.fromkeys(key for _, key in spans)))
    hits, stems, admitted, stored = {}, {}, {}, {}

    def choose(rare):
        """The names, with these words as the uncommon ones, the likely names that failed their test, and whether the time
        was enough. A cut keeps each name that was finished."""
        taken, later, fallbacks, done, unproven = [], [], [], [], []
        # By collection, the spellings served so far, each by its field, with the key that found it.
        placed = {}
        # By collection and name, the rows shown so far.
        visible = {}

        def serve(place, key, core, text, spellings, *, fresh):
            """Keep the rows that hold one of these spellings, without those of a name before it. Only a `fresh` name has
            `MAX_ROWS` rows of its own. Any other shares them with the names before it that differ only in signs."""
            for cid, held in hits[key].items():
                before = placed.setdefault(cid, {})
                found = {name: [one for one in stored[key][cid, name] if one in spellings and (name, one) not in before]
                         for name, *_ in held}
                found = {name: new for name, new in found.items() if new}
                if not found:
                    continue
                new = {(name, one): key for name, each in found.items() for one in each}
                counts = {name: n for name, _, n in held}
                whole = len(found) == 1 and all(len(each) == len(stored[key][cid, name]) for name, each in found.items())
                count = counts[next(iter(found))] if whole else _count(index.db, cid, new)
                shown = tuple(name for name, flags, n in held
                              if name in found and (n <= row_names.MAX_ROWS or flags != row_name_index.KEY_PART))
                ids = sorted({row_id for name in shown for one in found[name]
                              for row_id in _first_rows(index.db, cid, (key, name, one), until)})
                seen = visible.get((cid, core), frozenset())
                room = row_names.MAX_ROWS if fresh else max(0, row_names.MAX_ROWS - len(seen))
                ids = [*seen.intersection(ids), *[row_id for row_id in ids if row_id not in seen][:room]]
                total = _count(index.db, cid, before | new) if before else count
                visible[cid, core] = seen | set(ids)
                before.update(new)
                group = row_names.Group(key, text, tuple(found), shown if ids else (), frozenset(one for _, one in new), count)
                done.append(((*place, cid), total, cid, group, ids))

        try:
            for span, key in spans:
                around = [core for other, core in taken
                          if other.source == span.source and other.start <= span.start and span.end <= other.end]
                if key not in hits or any(core != key for core in around):
                    continue
                _in_time(until)
                strong = span.real >= 3 or span.real == 2 and bool(stems[key].intersection(rare or ()))
                told, written = [], False
                if strong or span.weak:
                    if key not in stored:
                        stored[key] = {(cid, name): _spellings(index.db, key, cid, name, until)
                                       for cid, held in hits[key].items() for name, *_ in held}
                    told, written = row_names.meant(texts[span.source], span, key, set().union(*stored[key].values()), strong=strong)
                if not told:
                    if span.likely:
                        unproven.append(span)
                    continue
                # A strong name is the same without its leading stopwords, so the rows stored without them count too.
                core = row_names.keys(span.text, index.stops)[-1] if strong else key
                if not around:
                    taken.append((span, core if core != key else None))
                if core != key and not written:
                    # The stretch without the leading stopwords can still have a written spelling.
                    fallbacks.append(((2, span.source, span.start), key, core, *told[0]))
                else:
                    serve((not strong, span.source, span.start), key, core, *told[0], fresh=not around)
                    later += [((2, span.source, span.start), key, core, *name) for name in told[1:]]
            # No spelling that the turn does not write takes the time or the place of one that it does.
            for name in chain(later, fallbacks):
                serve(*name, fresh=False)
        except _Late:
            return done, unproven, False
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise
            return done, unproven, False
        return done, unproven, True

    done, unproven = [], []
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
        # A strong name of three words and a weak one need no count of the pages. That count can take all of the time, so
        # it comes after them. With it the names are chosen anew, because a name of two words can become strong and take
        # the place of one inside it. A new choice that did not finish is dropped, and the first one stands.
        done, unproven, whole = choose(frozenset())
        rare = frozenset()
        if whole and stems:
            rare = _counted(root, sorted(set().union(*stems.values())), min(COUNT_SECONDS, (until - time.monotonic()) / 2))
        if rare:
            more, left, whole = choose(rare)
            if whole:
                done, unproven = more, left
        if rare is None or not whole:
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


def _counted(root, stems, seconds):
    """The uncommon ones of these words, or None when the pages could not be counted. A failed count takes no name away."""
    try:
        return record_word_recall._uncommon(root, stems, seconds)
    except Exception:  # noqa: BLE001 - the names found without the count stand
        log.debug("could not count the pages of a name's words", exc_info=True)
        return None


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


def _count(db, cid, spellings):
    """The distinct rows of one collection that hold one of these spellings, each given by its field and with its key."""
    return db.execute(
        "SELECT count(DISTINCT n.row_id) FROM json_each(?) q CROSS JOIN names n ON n.key=json_extract(q.value,'$[0]') "
        "AND n.collection=? AND n.field=json_extract(q.value,'$[1]') AND n.spelling=json_extract(q.value,'$[2]')",
        (json.dumps([(key, *place) for place, key in spellings.items()], ensure_ascii=False), cid)).fetchone()[0]
