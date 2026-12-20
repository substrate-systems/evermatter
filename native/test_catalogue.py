"""Exercise the installed wheel alongside the reference scorer, including changes to withheld pages."""

from __future__ import annotations

import random
import sys
import threading

import pytest

from evermatter import bm25, catalogue_native


def test_admitted_candidates_and_scores_survive_replacements_and_withdrawals():
    rng = random.Random(971)
    words = ["tree", "green", "oak", "fern", "海岸", "café", "north", "🌿"]

    def row(i):
        return (
            i, f"page-{i}", 90 - i, rng.choices(words, k=rng.randrange(12)), rng.sample(words, 3),
            i % 4 != 0, True, i % 7 == 0, i % 11 == 0,
        )

    rows = {i: row(i) for i in range(72)}
    index = catalogue_native.companion().Catalogue(list(rows.values()))
    kept = {i for i in rows if i % 5}
    selected = index.admit(list(kept), False)
    for _ in range(16):
        corpus = {r[1]: r[3] for i, r in rows.items() if i in kept and r[5]}
        reference = bm25.CorpusStatistics.of(corpus)
        assert selected.pages == reference.pages
        assert selected.average_length == reference.average_length
        native = catalogue_native.Counts(selected)
        for word in words:
            cursor = selected.carry(word)
            expected_ids = [
                i for i in sorted(kept, key=lambda i: rows[i][2])
                if rows[i][5] and not rows[i][7] and not rows[i][8] and word in rows[i][3]
            ]
            assert cursor.take(2) == expected_ids[:2]
            assert cursor.take(len(rows)) == expected_ids[2:]
            assert not cursor.take(1)
        for minimum in (1, 2):
            tokens = [*rng.choices(words, k=5), "unseen"]
            subset = rng.sample(list(rows), k=31)
            allowed = [rows[i][1] for i in subset if not rows[i][7] and not rows[i][8]]
            filters = dict(
                min_matched_terms=minimum,
                term_units=[[t, n // 2, 1] for n, t in enumerate(tokens)],
                corroboration_groups=[tokens[-2:], tokens[:2]],
            )
            expected = reference.score({p: corpus[p] for p in allowed if p in corpus}, tokens, 6, **filters)
            result = native.rank(
                {r[1]: i for i, r in rows.items()}, tokens, 6, [rows[i][1] for i in subset],
                exclude_navigation=True, exclude_raw=True, **filters,
            )
            assert [p for p, _ in result] == [p for p, _ in expected]
            assert [s for _, s in result] == pytest.approx([s for _, s in expected], rel=1e-9, abs=1e-15)

        changed = rng.sample(list(rows), 8)
        fresh = {i: row(i) for i in changed[1:]}
        del rows[changed[0]]
        rows.update(fresh)
        readmit = rng.sample(list(fresh), 4)
        kept = kept.difference(changed).union(readmit)
        index = index.patch(changed, list(fresh.values()))
        selected = index.advance(selected, changed, readmit)


def test_links_keep_the_pinned_cut_and_leave_unread_reporting_to_the_owner():
    native = catalogue_native.companion()
    links = native.Adjacency([(20, 1), (21, 70000), (22, 1), (23, None)])
    before = native.Admission().patch([], [1])
    after = before.patch([1], [70000])
    assert links.admitted(after, False) == [(21, 70000)]
    assert links.admitted(before, False) == [(20, 1), (22, 1)]
    assert links.admitted(before, True) is None
    assert native.Adjacency([(20, 1)]).admitted(before, True) == [(20, 1)]


def test_native_ranking_lets_another_python_request_run():
    native = catalogue_native.companion()
    rows = [(i, f"page-{i}", i, ["tree"], [], True, True, False, False) for i in range(8192)]
    selected = native.Catalogue(rows).admit(list(range(len(rows))), True)
    ready = threading.Event()
    start = threading.Event()
    progressed = threading.Event()

    def other_request():
        ready.set()
        start.wait()
        progressed.set()

    other = threading.Thread(target=other_request)
    other.start()
    ready.wait()
    previous = sys.getswitchinterval()
    try:
        # Keep the bytecode scheduler from giving the peer a turn between signalling and entering rank.
        sys.setswitchinterval(1.0)
        start.set()
        selected.rank(["tree"] * 32, 1, 0.1)
        assert progressed.is_set()
    finally:
        sys.setswitchinterval(previous)
        other.join()
