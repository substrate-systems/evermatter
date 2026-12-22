"""Searches restricted to pictures, run from cases that any engine can read.

`fixtures/picture_words/cases.json` holds each library, query and expected order, with no engine terms; its
`about` field states the format. This module only writes the library, asks `find` and compares.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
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
)
from evermatter import find as find_module

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "picture_words" / "cases.json").read_text(encoding="utf-8")
)["cases"]
SHA256 = "a" * 64


def _pictures(case: dict) -> list[dict]:
    """The named pictures, then the case's textless `others`, evenly spaced between two similarities."""
    others = dict(case["others"])
    steps = np.linspace(others.pop("from"), others.pop("to"), others.pop("count"))
    return [
        *case["pictures"],
        *({"name": f"other-{number:02}", "similarity": float(s)} | others for number, s in enumerate(steps, start=1)),
    ]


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
        units = tuple(
            media_readings.Unit(f"c{number}", (0.1, 0.1, 0.2, 0.2), text, None)
            for number, text in enumerate(picture["readings"], start=1)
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
    find_module.clear_cache()
    return names


def _ask(vault: Path, monkeypatch: pytest.MonkeyPatch, case: dict, **options: object) -> list[str]:
    """The names of the pictures that the case's search returns, in order. A page of the vault keeps its path."""
    names = _serve(vault, monkeypatch, case)
    hits = find_module.find(vault, mode="hybrid", **case["search"], **options)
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


def test_a_rerank_does_not_take_the_lead_from_the_word(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A reranker that prefers the pages it was given last, so the picture with the word comes out last.
    monkeypatch.setattr(embeddings, "rerank_pairs", lambda _query, passages: [float(n) for n in range(len(passages))])
    monkeypatch.setattr(readiness, "should_defer", lambda _component: False)

    found = _ask(vault, monkeypatch, _case("one-word"), rerank=True)

    assert found[0] == "greenhouse-sign"
    assert found[1:] == sorted(found[1:], reverse=True), "the other pictures keep the reranker's order"


def test_an_explained_search_says_which_pictures_hold_the_words(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _case("one-word")
    names = _serve(vault, monkeypatch, case)

    reply = commands.op_find(vault, mode="hybrid", explain=True, **case["search"])

    marked = [
        names[hit["path"]] for hit in reply["hits"]
        if {"stage": "words_on_picture"} in hit["ranking_explanation"]["ordering_path"]
    ]
    assert marked == ["greenhouse-sign"]


def _on_pictures(query: str, rows: dict[str, str], opened: list[str]) -> picture_words.WordsOnPictures:
    """The rule over pages given as their searched text; `opened` records each file the rule opens."""

    def open_page(path: str) -> SimpleNamespace:
        opened.append(path)
        return SimpleNamespace(body="", frontmatter={})

    return picture_words.WordsOnPictures(
        picture_words.QueryWords.of(query),
        {path: {path} for path in rows},
        lambda path: SimpleNamespace(body_norm=rows[path]),
        open_page,
    )


def test_a_word_in_every_caption_opens_a_bounded_number_of_files() -> None:
    rows = {f"dog-{n}": "# dog\n\n## extracted text\n\nopen daily" for n in range(200)}
    opened: list[str] = []
    rule = _on_pictures("dog", rows, opened)

    assert not any(rule.held(path) for path in rows)
    assert len(opened) == picture_words.MAX_READINGS_OPENED


def test_a_search_reads_no_further_once_no_picture_can_hold_the_words() -> None:
    read: list[int] = []

    def ranked() -> Iterator[int]:
        for place in range(1000):
            read.append(place)
            yield place

    left = {3}
    turns = picture_words.alternate(ranked(), lambda place: left.discard(place) or False, lambda: left)

    assert [next(turns) for _ in range(5)] == [0, 1, 2, 3, 4]
    assert read == [0, 1, 2, 3, 4]


@pytest.mark.parametrize(
    ("ranked", "expected"),
    [("abC", "Cab"), ("aBCD", "BaCD"), ("AB", "AB"), ("abc", "abc"), ("abcDEF", "DaEbFc"), ("", "")],
)
def test_the_two_kinds_take_turns_and_the_longer_one_ends_the_list(ranked: str, expected: str) -> None:
    assert "".join(picture_words.alternate(ranked, str.isupper, lambda: True)) == expected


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
