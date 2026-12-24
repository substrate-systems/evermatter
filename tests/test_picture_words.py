"""Searches restricted to pictures, run from cases that any engine can read.

`fixtures/picture_words/cases.json` holds each library, query and expected order, with no engine terms; its
`about` field states the format. This module only writes the library, asks `find` and compares.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import (
    bm25,
    clip_index,
    commands,
    embeddings,
    extract,
    face_search,
    lexstore,
    media_readings,
    picture_words,
    preserve,
    readiness,
    request_budget,
)
from evermatter import find as find_module
from evermatter.governance import egress

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "picture_words" / "cases.json").read_text(encoding="utf-8")
)["cases"]
SHA256 = "a" * 64


@pytest.fixture(autouse=True)
def switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEARCH_PICTURE_WORDS", "on")


def _series(entry: dict) -> list[dict]:
    """One picture, or the numbered pictures of an entry with a count, evenly spaced between two similarities."""
    if "count" not in entry:
        return [entry]
    fields = dict(entry)
    name, steps = fields.pop("name"), np.linspace(fields.pop("from"), fields.pop("to"), fields.pop("count"))
    return [{"name": f"{name}-{n:02}", "similarity": float(step)} | fields for n, step in enumerate(steps, start=1)]


def _pictures(case: dict) -> list[dict]:
    return [picture for entry in [*case["pictures"], {"name": "other"} | case["others"]] for picture in _series(entry)]


def _page(media: str, picture: dict, **fields: object) -> str:
    """The page of one picture, laid out as `preserve._render_sidecar` writes it."""
    kind = picture.get("kind", "image")
    lines = ["---", "type: source", f"media_type: {kind}", f"evidence_file: {media}", "extracted_by: test"]
    lines += [f"{name}: {value}" for name, value in fields.items()]
    if "readings" in picture:
        lines.append(f"binary_sha256: {SHA256}")
    title = picture.get("title", f"Evidence: {Path(media).name}")
    lines += ["---", "", f"# {title}", "", f"Preserved under `{'/'.join(Path(media).parts[1:-1])}/`.", ""]
    if "caption" in picture:
        lines += [preserve.DESCRIPTION_HEADING, "", picture["caption"], ""]
    lines += ["## Extracted text", "", picture.get("text") or extract.NO_TEXT_DETECTED, ""]
    if "unsure_text" in picture:
        lines.append(preserve.low_confidence_block(picture["unsure_text"]))
    if "notes" in picture:
        lines += [preserve.SIDECAR_PRESERVED_NOTES_SENTINEL, "## Preserved notes", "", picture["notes"], ""]
    content = "\n".join(lines)
    if "readings" in picture:
        readings = [{"text": read} if isinstance(read, str) else read for read in picture["readings"]]
        units = tuple(
            media_readings.Unit(f"c{number}", (0.1, 0.1, 0.2, 0.2), read["text"], read.get("confidence"))
            for number, read in enumerate(readings, start=1)
        )
        content = media_readings.with_block(
            content, [media_readings.Batch(SHA256, 1, "test", media_readings.CLIENT, None, units, "b" * 64)]
        )
    return content


def _write_library(vault: Path, pictures: list[dict]) -> tuple[dict[str, str], np.ndarray]:
    """Each page's name by its path, and the query's picture vector.

    The query is the first axis. Every picture gets an axis of its own beside it, so its similarity is exact.
    """
    query, *axes = np.eye(clip_index.CLIP_DIM, dtype=np.float32)
    free = iter(axes)

    def vector(similarity: float) -> np.ndarray:
        return similarity * query + float(np.sqrt(1 - similarity**2)) * next(free)

    index, names = embeddings.ClipIndex(vault), {}
    for picture in pictures:
        kind = picture.get("kind", "image")
        folder = f"Knowledge Base/Evidence/{picture.get('folder', 'Rental')}/{kind}"
        media = f"{folder}/{picture['name']}.{'mp4' if kind == 'video' else 'jpg'}"
        (vault / folder).mkdir(parents=True, exist_ok=True)
        (vault / f"{media}.md").write_text(_page(media, picture), encoding="utf-8")
        names[f"{media}.md"] = picture["name"]
        if kind == "image":
            index.upsert(media, vector(picture["similarity"]), 1.0)
            continue
        frames = picture.get("frames", [])
        moments = [(frame["at"], vector(frame["similarity"])) for frame in frames]
        index.upsert_frames(media, moments or [(0.0, vector(picture["similarity"]))], 1.0)
        for number, frame in enumerate(frames):
            shot = f"{media}.frames/scene-{number:03}-{int(frame['at'] * 1000):09}.jpg"
            (vault / shot).parent.mkdir(exist_ok=True)
            (vault / f"{shot}.md").write_text(
                _page(shot, {"text": frame.get("text")}, parent_media=media, frame_ts=frame["at"]), encoding="utf-8"
            )
    lexstore.ensure_fresh(vault)
    return names, query


def _serve(vault: Path, monkeypatch: pytest.MonkeyPatch, case: dict) -> dict[str, str]:
    """Write the case's library and answer its query with exact similarities. Each page's name by its path."""
    pictures = _pictures(case)
    names, query = _write_library(vault, pictures)
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setattr(
        embeddings, "embed_texts", lambda texts, **_: np.zeros((len(texts), embeddings.VECTOR_DIM), dtype=np.float32)
    )
    monkeypatch.setattr(embeddings, "embed_clip_text", lambda _query: query)
    if people := case["search"].get("people"):
        shown = {path for path, name in names.items() for p in pictures if p["name"] == name and p.get("people") == people}
        monkeypatch.setattr(face_search, "admit", lambda _root, asked: face_search.Restriction(tuple(asked), 1))
        monkeypatch.setattr(face_search, "pages", lambda *_: shown)
    if "rerank" in case:
        _rerank_by(monkeypatch, lambda page: next((s for name, s in case["rerank"].items() if f"{name}." in page), 0))
    find_module.clear_cache()
    return names


def _rerank_by(monkeypatch: pytest.MonkeyPatch, score: Callable[[str], float]) -> list[list[str]]:
    """Let a reranker score each page by `score`. Returns the pages of every call to it, in the order it got them."""
    calls: list[list[str]] = []

    def rerank_pairs(_query: str, pages: list[str]) -> list[float]:
        calls.append(pages)
        return [float(score(page)) for page in pages]

    monkeypatch.setattr(embeddings, "rerank_pairs", rerank_pairs)
    monkeypatch.setattr(readiness, "should_defer", lambda _component: False)
    return calls


def _ask(vault: Path, monkeypatch: pytest.MonkeyPatch, case: dict, **options: object) -> list[str]:
    """The names of the pictures that the case's search returns, in order. A page of the vault keeps its path."""
    names = _serve(vault, monkeypatch, case)
    options = {"mode": "hybrid", "rerank": "rerank" in case or None} | case["search"] | options
    hits = find_module.find(vault, **options)
    return [names.get(hit.path, hit.path) for hit in hits]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_a_picture_search_returns_the_expected_order(vault: Path, monkeypatch: pytest.MonkeyPatch, case: dict) -> None:
    found = _ask(vault, monkeypatch, case)

    assert found[: len(case["expected"])] == case["expected"]
    if "listed" in case:
        assert len(found) == case["listed"]


def _case(name: str) -> dict:
    return next(case for case in CASES if case["name"] == name)


def test_the_word_still_leads_when_the_word_index_fails(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def failed(*_args: object, **_options: object) -> None:
        raise RuntimeError("word index damaged")

    monkeypatch.setattr(bm25, "search", failed)
    monkeypatch.setattr(lexstore, "search_bm25_result", failed)
    case = _case("one-word")

    assert _ask(vault, monkeypatch, case) == case["expected"]


@pytest.mark.parametrize(
    ("cap", "scored"),
    [
        (None, [*(f"photo-{n:02}" for n in range(1, 13)), "flyer-01", "flyer-02"]),
        (4, ["photo-01", "photo-02", "photo-03", "photo-04"]),
    ],
)
def test_a_rerank_scores_no_more_pictures_than_its_bound(
    vault: Path, monkeypatch: pytest.MonkeyPatch, cap: int | None, scored: list[str]
) -> None:
    case = _case("a-rerank-scores-the-photos-it-scored-before-and-the-next-pictures-with-the-word")
    names = _serve(vault, monkeypatch, case)
    calls = _rerank_by(monkeypatch, lambda _page: 0)

    found = find_module.find(vault, mode="hybrid", rerank=True, rerank_max_candidates=cap, **case["search"])

    assert [[name for name in names.values() if f"{name}." in page] for page in calls[0]] == [[name] for name in scored]
    assert [names[hit.path] for hit in found] == ["flyer-01", "photo-01", "flyer-02", "photo-02"]


def test_an_explained_search_says_which_pictures_hold_the_words(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _case("one-word")
    names = _serve(vault, monkeypatch, case)

    reply = commands.op_find(vault, mode="hybrid", explain=True, **case["search"])

    marked = [
        names[hit["path"]] for hit in reply["hits"]
        if {"stage": "words_on_picture"} in hit["ranking_explanation"]["ordering_path"]
    ]
    assert marked == ["greenhouse-sign"]


@pytest.mark.parametrize("value", [None, "off", "", "1"])
def test_the_setting_off_looks_for_no_words(vault: Path, monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("EVERMATTER_SEARCH_PICTURE_WORDS")
    else:
        monkeypatch.setenv("EVERMATTER_SEARCH_PICTURE_WORDS", value)
    for name in ("pages_to_check", "holders", "by_turns"):
        monkeypatch.setattr(picture_words, name, lambda *_args, _name=name, **_options: pytest.fail(f"{_name} was called"))
    monkeypatch.setattr(egress, "page_release_filter", lambda *_args: pytest.fail("release was decided before the ranking"))
    monkeypatch.setattr(egress, "gate_state", lambda root, _state=egress.gate_state, **options: (_state(root, **options)[0], True))
    case = _case("one-word")

    found = _ask(vault, monkeypatch, case)

    # The picture with the word keeps the place that the word lanes' votes alone give it.
    assert found == [*case["expected"][1:], "greenhouse-sign"]


def _row(text: str) -> SimpleNamespace:
    return SimpleNamespace(body_norm=text, stem_set=frozenset(bm25.tokenize(text)), media_type="image", part_of=None)


def _holders(query: str, rows: dict[str, str], opened: list[str]) -> set[str]:
    """The rule over pages given as their searched text, checked in order; `opened` records each file it opens."""

    def open_page(path: str) -> SimpleNamespace:
        opened.append(path)
        return SimpleNamespace(body="", frontmatter={})

    pages = picture_words.pages_to_check([list(rows)], {path: {path} for path in rows})
    stored = {path: _row(text) for path, text in rows.items()}
    return picture_words.holders(query, pages, stored.get, open_page)


def test_a_word_in_every_caption_opens_a_bounded_number_of_files() -> None:
    opened: list[str] = []

    assert _holders("dog", {f"dog-{n}": "# dog\n\n## extracted text\n\nopen daily" for n in range(200)}, opened) == set()
    assert len(opened) == picture_words.MAX_READINGS_OPENED


def test_a_word_that_a_whole_library_shares_is_looked_for_in_its_best_pages_only() -> None:
    rows = {f"dog-{n}": "# flyer\n\n## extracted text\n\ndog show" for n in range(5000)}

    assert _holders("dog", rows, []) == {f"dog-{n}" for n in range(picture_words.MAX_PAGES_CHECKED)}


def test_the_pages_to_check_come_by_their_better_place_and_then_by_path() -> None:
    members = {"a": {"a"}, "b": {"b"}, "c": {"c"}, "tour": {"tour", "tour.frames/2", "tour.frames/1"}}

    pages = picture_words.pages_to_check([["c", "b", "a"], ["b", "tour"]], members)

    assert [page for _result, page in pages] == ["b", "c", "tour", "tour.frames/1", "tour.frames/2", "a"]


def test_withheld_pages_take_no_place_among_the_pages_to_check() -> None:
    withheld = [f"withheld-{n:03}" for n in range(picture_words.MAX_PAGES_CHECKED)]
    members = {name: {name} for name in [*withheld, "sign"]} | {"tour": {"tour", "withheld-frame"}}

    pages = picture_words.pages_to_check(
        [[*withheld, "tour", "sign"]], members, lambda path: not path.startswith("withheld")
    )

    assert pages == [("tour", "tour"), ("sign", "sign")]


def test_the_look_for_the_words_stops_at_the_deadline_and_says_so() -> None:
    signs = [f"sign-{n}" for n in range(5)]
    budget = request_budget.RequestBudget(seconds=60)

    def row_of(path: str) -> SimpleNamespace:
        if path == "sign-2":
            budget.deadline = 0
        return _row("# sign\n\n## extracted text\n\nquillwort")

    token = request_budget.set_current(budget)
    try:
        found = picture_words.holders("quillwort", [(sign, sign) for sign in signs], row_of, lambda _path: None)
    finally:
        request_budget.reset_current(token)

    assert found == {"sign-0", "sign-1", "sign-2"}
    assert budget.truncated == ["words_on_picture"]


@pytest.mark.parametrize(("readings", "held"), [(["\u51fa", "\u53e3"], set()), (["\u51fa\n\u53e3"], {"door"})])
def test_a_run_wraps_inside_one_reading_and_not_across_two(
    monkeypatch: pytest.MonkeyPatch, readings: list[str], held: set[str]
) -> None:
    monkeypatch.setattr(media_readings, "sure_texts", lambda _body, _frontmatter: readings)

    # The searched body holds each reading on a line of its own, with a space where the reading breaks its line.
    searched = "\n".join(text.replace("\n", " ") for text in readings)
    assert _holders("\u51fa\u53e3", {"door": f"# door\n\n{searched}\n\n## extracted text\n\nopen"}, []) == held


def test_a_search_reads_no_further_than_the_last_picture_with_the_words() -> None:
    read: list[int] = []

    def ranked() -> Iterator[int]:
        for place in range(1000):
            read.append(place)
            yield place

    turns = picture_words.by_turns(ranked(), {3}.__contains__, 1)

    assert [next(turns) for _ in range(5)] == [3, 0, 1, 2, 4]
    assert read == [0, 1, 2, 3, 4]


@pytest.mark.parametrize(
    ("ranked", "expected"),
    [("abC", "Cab"), ("aBCD", "BaCD"), ("ABab", "ABab"), ("abc", "abc"), ("abcDEF", "DaEbFc"), ("", "")],
)
def test_the_next_picture_with_the_words_and_the_next_of_the_list_take_turns(ranked: str, expected: str) -> None:
    assert "".join(picture_words.by_turns(ranked, str.isupper, 6)) == expected


def _turns(kinds: str) -> list[int]:
    """The places of `kinds` in the order the turns give: W holds the words, o does not, x is withheld.

    A holds the words too, and the list holds it only for the turns.
    """
    released = (lambda place: kinds[place] != "x") if "x" in kinds else None
    with_words = sum(kind in "WA" for kind in kinds)
    return list(picture_words.by_turns(
        range(len(kinds)), lambda place: kinds[place] in "WA", with_words, released, lambda place: kinds[place] == "A"
    ))


def test_no_picture_with_the_words_falls_and_no_other_falls_below_double_its_place() -> None:
    for kinds in (kinds for size in range(1, 10) for kinds in product("Wo", repeat=size)):
        order = _turns("".join(kinds))
        assert sorted(order) == list(range(len(kinds)))
        for place, was in enumerate(order, start=1):
            assert place <= (was + 1 if kinds[was] == "W" else 2 * (was + 1)), kinds


def test_a_picture_that_only_the_turns_bring_pushes_none_below_double_its_place() -> None:
    # A rerank may put it anywhere in the list.
    for kinds in (kinds for size in range(1, 9) for kinds in product("WoA", repeat=size)):
        order = _turns("".join(kinds))
        assert sorted(order) == list(range(len(kinds)))
        for r, place in enumerate((place for place, kind in enumerate(kinds) if kind != "A"), start=1):
            assert order.index(place) + 1 <= 2 * r, kinds
        for kind in "WoA":
            alike = [place for place in order if kinds[place] == kind]
            assert alike == sorted(alike), kinds


def test_a_speakers_label_in_a_further_part_of_a_transcript_is_not_a_word_in_it() -> None:
    part = _row("# tour\n\n## extracted text\n\n[0:30] [speaker a]: hello")
    part.media_type, part.part_of = None, "../tour.mp4.md"

    assert picture_words.holders("speaker", [("tour", "tour.parts/2")], lambda _path: part, lambda _path: None) == set()
    assert picture_words.holders("hello", [("tour", "tour.parts/2")], lambda _path: part, lambda _path: None) == {"tour"}


def test_the_released_pictures_stand_as_if_the_withheld_ones_did_not_exist() -> None:
    for kinds in (kinds for size in range(1, 8) for kinds in product("Wox", repeat=size)):
        released = [place for place, kind in enumerate(kinds) if kind != "x"]
        alone = _turns("".join(kinds[place] for place in released))
        assert [place for place in _turns("".join(kinds)) if place in released] == [released[n] for n in alone], kinds


@pytest.mark.parametrize("line", ["[1:02:30] [Speaker A]: Hello", "[0:30] Hello", "[Speaker A]: Hello", "Hello"])
def test_the_times_and_labels_of_a_transcript_are_not_words_in_it(line: str) -> None:
    own = picture_words.own_text(f"# tour\n\n## extracted text\n\nwelcome\n{line.lower()}", transcript=True)

    assert [word.forms[0] for word in bm25.written_words(own)] == ["welcome", "hello"]


@pytest.mark.parametrize(
    ("query", "text", "held"),
    [
        ("open late", "late, but OPEN", True),
        ("open late", "open", False),
        ("don't", "don\u2019t walk", True),
        ("A4", "size A4 only", True),
        ("4", "size A4 only", False),
        ("café", "cafe", False),
        ("cafe", "CAFÉ", True),
        ("\uff2f\uff30\uff25\uff2e", "open", True),
        ("open", "\uff2f\uff30\uff25\uff2e", True),
        ("\u51fa\u53e3", "\u5317\u51fa\u53e3\u3078", True),
        ("\u51fa\u53e3", "\u51fa\u308b\u53e3", False),
        ("\u51fa\u53e3", "\u975e\u5e38\u51fa \n \u53e3\u3078", True),
        ("\u51fa\u53e3", "\u51fa\n\n\u53e3", False),
        ("\u51fa\u53e3", "\u51fa \u53e3", False),
        ("\u51fa\u53e3", "\u51fa\u3002\n\u53e3", False),
        ("\u0e17\u0e32\u0e07\u0e2d\u0e2d\u0e01", "\u0e17\u0e32\u0e07\n\u0e2d\u0e2d\u0e01", True),
        ("\u0e17\u0e35\u0e48\u0e19\u0e31\u0e48\u0e07", "\u0e17\u0e35\u0e48\n\u0e19\u0e31\u0e48\u0e07", True),
        ("handout", "hand\nout", False),
        ("\u0432\u044b\u0445\u043e\u0434", "\u0432\u044b\n\u0445\u043e\u0434", False),
        ("...", "...", False),
    ],
)
def test_a_text_holds_a_query_only_word_by_word(query: str, text: str, held: bool) -> None:
    assert picture_words.QueryWords.of(query).held_by(text) is held


@pytest.mark.parametrize(
    "after",
    [
        f"{preserve.SIDECAR_PRESERVED_NOTES_SENTINEL}\n## Preserved notes\n\nAsk the harbour office",
        "## Preserved notes\n\nAsk the harbour office",
        f"## Artifact\n\n- Original filename: `Harbour.jpg`\n- SHA-256: `{SHA256}`",
        preserve.SIDECAR_PRESERVED_NOTES_SENTINEL,
        "",
    ],
)
def test_a_stored_page_gives_the_same_own_text_as_its_file(after: str) -> None:
    page = f"# Pier\n\n## Extracted text\n\nBerth 4\n\n{after}\n"

    own = picture_words.own_text(page.strip().lower())

    assert own.strip() == preserve.extracted_text(page).strip().lower() == "berth 4"
