"""A restricted caller's admitted ranking, read from kept word postings, equals the full ranking.

The full ranking is Okapi BM25 over the admitted pages' own text, as `rank_bm25.BM25Okapi` scores
it: every admitted page that holds a query word is scored and sorted by score, then path. The
admitted ranking must return the same paths, scores, order and tie-breaks, whether the postings it
reads were counted for this query or kept from an earlier one, and a withheld page must change none
of it.
"""

from __future__ import annotations

import json
import random
import sqlite3
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from rank_bm25 import BM25Okapi

from evermatter import bm25, call_spans, lexstore
from evermatter import find as find_module

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")

KB = "Knowledge Base"
#: Words every page holds, words about half the pages hold, and words a page or two hold.
COMMON = ("harbor", "lantern", "river")
MIDDLE = ("copper", "meadow", "signal", "timber", "velvet")
RARE = ("obsidian", "quorum", "zephyr")


@pytest.fixture(autouse=True)
def _fresh_lexical_state():
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    yield
    lexstore.reset_memo()
    lexstore.clear_stores()


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntype: insight\ntitle: {path.stem}\n---\n# {path.stem}\n\n{body}\n", encoding="utf-8")


def _random_vault(root: Path, seed: int, pages: int) -> list[str]:
    """Pages of seeded random text. Every fifth page repeats the one before it, so ties are frequent."""
    draw = random.Random(seed)
    paths, body = [], ""
    for index in range(pages):
        rel = f"{KB}/Notes/page-{index:03d}.md"
        if index % 5 != 4:
            words = [draw.choice(COMMON) for _ in range(draw.randint(1, 4))]
            words += list(COMMON)  # every page holds every common word
            words += [word for word in MIDDLE if draw.random() < 0.5 for _ in range(draw.randint(1, 3))]
            words += [draw.choice(RARE)] if draw.random() < 0.08 else []
            words += ["filler"] * draw.randint(0, 30)
            draw.shuffle(words)
            body = " ".join(words)
        _write(root, rel, body)
        paths.append(rel)
    lexstore.ensure_fresh(root)
    return paths


def _full_ranking(root: Path, admitted: set[str], query: str, k: int, min_matched_terms: int) -> list[tuple[str, float]]:
    """Okapi over the admitted pages' stored text, scored by `rank_bm25`, independent of the code under test."""
    connection = sqlite3.connect(lexstore.lexical_path(root))
    try:
        text = dict(connection.execute(
            "SELECT p.path, fts.stemmed FROM fts JOIN pages p ON p.rowid = fts.rowid WHERE p.in_kb = 1"
        ))
    finally:
        connection.close()
    corpus = {path: text[path].split() for path in sorted(admitted) if path in text}
    tokens = [stem for unit in bm25.token_units(query, query=True) for stem in unit.stems]
    if not corpus:
        return []
    scores = BM25Okapi(list(corpus.values())).get_scores(tokens)
    ranked = [
        (path, float(score))
        for (path, document), score in zip(corpus.items(), scores, strict=True)
        if len(set(tokens).intersection(document)) >= min_matched_terms
    ]
    return sorted(ranked, key=lambda row: (-row[1], row[0]))[:k]


def _admitted_ranking(root: Path, admitted: set[str], query: str, k: int, min_matched_terms: int) -> list[tuple[str, float]]:
    result = lexstore.search_bm25_result(
        root, query, k, allow_delta=False, admitted_paths=admitted, min_matched_terms=min_matched_terms,
    )
    assert result.readiness.complete
    return result.value


@pytest.fixture
def array_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    score = bm25.CorpusPostings.score

    def observed(self, statistics, paths, postings, *args, **kwargs):
        calls.append(len(paths))
        return score(self, statistics, paths, postings, *args, **kwargs)

    monkeypatch.setattr(bm25.CorpusPostings, "score", observed)
    return calls


#: Query kinds: every word on every page, only rare words, a mix, two words required, and a word no page holds.
QUERIES = (
    ("all common", "harbor lantern river", 1),
    ("rare", "obsidian zephyr", 1),
    ("mixed", "harbor copper quorum", 1),
    ("two words required", "lantern meadow velvet", 2),
    ("no page holds it", "nonesuch harbor", 1),
)


def test_kept_postings_rank_exactly_as_the_full_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, array_calls: list[int],
) -> None:
    """Seeded random vaults and admissions: every pruned ranking, cold and from kept postings, equals the full one."""
    count_calls = []
    count = bm25.CorpusPostings.counted_from_page_terms

    def observed(self, words, frequency):
        count_calls.append(tuple(words))
        return count(self, words, frequency)

    monkeypatch.setattr(bm25.CorpusPostings, "counted_from_page_terms", observed)
    compared = 0
    for seed in range(4):
        root = tmp_path / f"vault-{seed}"
        paths = _random_vault(root, seed, pages=60)
        draw = random.Random(seed)
        admissions = {
            "everything": set(paths),
            "random half": set(draw.sample(paths, len(paths) // 2)),
            "withheld-heavy": set(draw.sample(paths, 6)),
            "empty": set(),
        }
        for admission, admitted in admissions.items():
            for kind, query, required in QUERIES:
                expected = _full_ranking(root, admitted, query, 10, required)
                for warmth in ("counted", "kept"):
                    array_calls.clear()
                    count_calls.clear()
                    assert _admitted_ranking(root, admitted, query, 10, required) == expected, (
                        seed, admission, kind, warmth,
                    )
                    if expected:
                        assert len(array_calls) == 1 and array_calls[0] >= len(expected), (seed, admission, kind, warmth)
                    if warmth == "kept":
                        assert not count_calls
                    elif admitted and kind == "all common":
                        assert len(count_calls) == 1
                    compared += 1
    assert compared == 4 * 4 * len(QUERIES) * 2


def test_an_unadmitted_edit_keeps_the_warm_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, array_calls: list[int],
) -> None:
    paths = _random_vault(tmp_path, 3, pages=30)
    admitted = set(paths[::2])
    query = "harbor lantern river"
    expected = _full_ranking(tmp_path, admitted, query, 10, 2)
    assert _admitted_ranking(tmp_path, admitted, query, 10, 2) == expected

    _write(tmp_path, paths[1], "harbor lantern river " * 40)
    lexstore.ensure_fresh(tmp_path)

    def unexpected_count(*args):
        pytest.fail("an unadmitted write discarded warm postings")

    monkeypatch.setattr(bm25.CorpusPostings, "counted_from_page_terms", unexpected_count)
    array_calls.clear()
    with call_spans.meter(call_spans.STATS_REBUILT) as work:
        assert _admitted_ranking(tmp_path, admitted, query, 10, 2) == expected
    assert work[call_spans.STATS_REBUILT] == 0
    assert array_calls == [len(admitted)]


@pytest.mark.parametrize(("extra_matches", "other_pages"), [(0, 0), (20, 0), (20, 200)])
def test_posting_arrays_keep_group_eligibility_and_repeated_term_scores(extra_matches: int, other_pages: int) -> None:
    documents = {
        "a": ["harbor", "lantern", "copper"],
        "b": ["harbor", "lantern", "copper"],  # equal score; path wins even when offered second
        "c": ["harbor", "quorum", "meadow"],  # the group counts on its own
        "d": ["harbor", "lantern", "quorum"],  # one unit and only half the group
        "e": ["quorum", "meadow"],  # the group counts only for a query match
    }
    tokens = ["harbor", "copper", "harbor", "unknown"]
    filters = dict(
        min_matched_terms=2,
        term_units=[["harbor", 1, 2], ["lantern", 1, 2], ["copper", 2, 1]],
        corroboration_groups=[["quorum", "meadow"], ["meadow", "unknown"]],
    )
    documents.update({f"match-{i}": ["harbor"] for i in range(extra_matches)})
    candidates = list(reversed(documents))
    documents.update({f"other-{i}": ["lantern", "quorum", "meadow"] for i in range(other_pages)})
    statistics = bm25.CorpusStatistics.of(documents)
    postings = bm25.CorpusPostings({path: len(words) for path, words in documents.items()})
    words = bm25.query_words(tokens, term_units=filters["term_units"], corroboration_groups=filters["corroboration_groups"])
    counts = postings.counted(documents.items(), words, statistics.document_frequency)
    assert counts is not None
    expected = statistics.score({path: documents[path] for path in candidates}, tokens, 5, **filters)
    assert [path for path, _ in expected] == ["a", "b", "c"]
    assert postings.score(statistics, candidates, counts, tokens, 5, **filters) == expected


@pytest.mark.parametrize(("pages", "units"), [(150_000, 40), (1_000_000, 96)])
def test_five_matches_do_not_allocate_corpus_sized_scoring_arrays(pages: int, units: int) -> None:
    paths = [f"page-{i:07d}" for i in range(pages)]
    candidates = paths[::pages // 5]
    words = [f"word-{i}" for i in range(units)]
    frequency = dict.fromkeys(words, len(candidates)) | {"common": pages}
    statistics = bm25.CorpusStatistics.from_counts(pages, pages * (units + 2), frequency)
    corpus = bm25.CorpusPostings(dict.fromkeys(paths, units + 2))
    postings = corpus.counted(((path, words) for path in candidates), words, frequency)
    assert postings is not None
    # The common corroborating term may cover the corpus even when the query matches five pages.
    common = np.ones((pages, 2), dtype=np.intp)
    common[:, 0] = np.arange(pages)
    common.flags.writeable = False
    postings["common"] = common
    filters = dict(min_matched_terms=2, term_units=[(word, i, 1) for i, word in enumerate(frequency)])
    expected = statistics.score_counts(
        ((path, units + 2, dict.fromkeys(frequency, 1)) for path in candidates), words, 5, **filters,
    )
    tracemalloc.start()
    try:
        ranked = corpus.score(statistics, candidates, postings, words, 5, **filters)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert ranked == expected and len(ranked) == 5
    assert peak < 128 * 1024  # even one bool per admitted page would exceed this


def test_a_withheld_page_moves_no_score_of_a_kept_postings_ranking(tmp_path: Path) -> None:
    """The twin vault adds pages that hold every query word but are not admitted: the ranking is unchanged."""
    vault, twin = tmp_path / "vault", tmp_path / "twin"
    paths = _random_vault(vault, 7, pages=40)
    _random_vault(twin, 7, pages=40)
    for index in range(20):
        _write(vault, f"{KB}/Private/withheld-{index:02d}.md", "harbor lantern river obsidian " * 5)
    lexstore.ensure_fresh(vault)
    admitted = set(paths[::2])
    for _kind, query, required in QUERIES:
        assert _admitted_ranking(vault, admitted, query, 10, required) == _admitted_ranking(twin, admitted, query, 10, required)


def test_an_edited_page_is_ranked_from_its_new_text_after_postings_were_kept(tmp_path: Path) -> None:
    """Postings kept before an edit never score the page after it: a word that no page held, once the edit
    gives a page that word, must rank that page."""
    paths = _random_vault(tmp_path, 3, pages=30)
    admitted = set(paths)
    query = "quillon harbor"
    assert _admitted_ranking(tmp_path, admitted, query, 5, 1) == _full_ranking(tmp_path, admitted, query, 5, 1)
    _write(tmp_path, paths[11], "quillon harbor lantern river")
    lexstore.ensure_fresh(tmp_path)
    after = _admitted_ranking(tmp_path, admitted, query, 5, 1)
    assert after == _full_ranking(tmp_path, admitted, query, 5, 1)
    assert after[0][0] == paths[11], json.dumps(after)


def test_a_pinned_ranking_survives_an_admitted_edit_and_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, array_calls: list[int],
) -> None:
    paths = _random_vault(tmp_path, 3, pages=30)
    admitted = set(paths)
    query = "quillon harbor"
    old = _full_ranking(tmp_path, admitted, query, 30, 1)
    assert _admitted_ranking(tmp_path, admitted, query, 30, 1) == old
    original = lexstore.LexicalStore._admitted_postings

    def publish() -> None:
        _write(tmp_path, paths[11], "quillon harbor lantern river")
        (tmp_path / paths[12]).unlink()
        lexstore.ensure_fresh(tmp_path)

    def publish_after_pin(conn, *args):
        assert conn.in_transaction
        with ThreadPoolExecutor(max_workers=1) as writer:
            writer.submit(publish).result(timeout=10)
        return original(conn, *args)

    array_calls.clear()
    with monkeypatch.context() as pinned:
        pinned.setattr(lexstore.LexicalStore, "_admitted_postings", staticmethod(publish_after_pin))
        assert _admitted_ranking(tmp_path, admitted, query, 30, 1) == old
    assert array_calls == [30]
    array_calls.clear()
    fresh = _admitted_ranking(tmp_path, admitted, query, 30, 1)
    assert fresh == _full_ranking(tmp_path, admitted, query, 30, 1)
    assert fresh[0][0] == paths[11] and paths[12] not in dict(fresh)
    assert array_calls == [29]


def test_words_no_admitted_page_holds_keep_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A restricted caller's searches choose the words, so a word that no admitted page holds must not be kept:
    kept, it would cost no slot, escape the postings bound and grow memory with every new word asked."""
    kept: list[bm25.CorpusPostings] = []
    init = bm25.CorpusPostings.__init__
    monkeypatch.setattr(bm25.CorpusPostings, "__init__", lambda self, *a: kept.append(self) or init(self, *a))
    paths = _random_vault(tmp_path, 5, pages=20)
    admitted = set(paths[::2])
    absent = [f"nonesuch{index}" for index in range(50)]
    for word in absent:
        query = f"{word} harbor"
        assert _admitted_ranking(tmp_path, admitted, query, 5, 1) == _full_ranking(tmp_path, admitted, query, 5, 1)
    assert kept  # the control: the rankings went through kept postings
    assert all(postings.missing(absent) == sorted(absent) for postings in kept)


def test_a_candidate_outside_the_corpus_is_refused_rather_than_credited_to_its_neighbour() -> None:
    """A candidate list from another snapshot must not score as the page that sorts next to it."""
    documents = {"alpha": ["harbor"], "gamma": ["harbor", "lantern"]}
    statistics = bm25.CorpusStatistics.of(documents)
    postings = bm25.CorpusPostings({path: len(words) for path, words in documents.items()})
    counts = postings.counted(documents.items(), ["harbor"], statistics.document_frequency)
    assert counts is not None
    with pytest.raises(LookupError, match="beta"):
        postings.score(statistics, ["alpha", "beta"], counts, ["harbor"], 5)
