"""Both engines exercise the same written link forms at the cuts of a preview."""

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import find_results as excerpts
from evermatter.find_types import Hit
from evermatter.governance import egress

LINKS = json.loads((Path(__file__).parent / "fixtures" / "preview_links.json").read_text())


def page(body, title="Workshop"):
    return SimpleNamespace(
        body=body, search_body=body, body_stripped=body.strip(), body_norm=body.strip().lower(),
        title=title, title_norm=title.lower(),
    )


def bounded(shown, original, match):
    assert match in shown
    assert len(shown) <= len(original)
    remaining = iter(original)
    assert all(char == "…" or char in remaining for char in shown)


@pytest.mark.parametrize("link", LINKS)
@pytest.mark.parametrize("lane", ["literal", "stem", "semantic"])
@pytest.mark.parametrize("edge", ["left", "right"])
def test_each_cut_omits_the_partial_link(link, lane, edge):
    radius = excerpts.EXCERPT_RADIUS
    limit = excerpts.EXCERPT_MAX_LEN
    for at in range(1, len(link)):
        if edge == "right":
            size = limit - len("stoneware ") if lane == "semantic" else radius - 1
            keep = "stoneware " + "x" * (size - at - 1)
            body = keep + " " + link + " after"
            chunk = body
            original = excerpts.collapse(keep + " " + link[:at]).rstrip() + "…"
            expected = keep + "…"
        else:
            keep = "y" * (radius - len(link[at:]) - 2) + " stoneware after"
            body = "opening " + link + " " + keep
            chunk = link[at:] + " " + keep
            original = excerpts.collapse(("…" if lane != "semantic" else "") + chunk.lstrip())
            expected = "…" + keep
        if lane == "semantic":
            shown = excerpts.semantic_excerpt(page(body), "stoneware", chunk, None)
        elif lane == "stem":
            shown = excerpts.stem_anchored_excerpt(page(body), "stonewares")
        else:
            shown = excerpts.make_excerpt(page(body), "stoneware")
        bounded(shown, original, "stoneware")
        assert shown == expected, (at, link)


@pytest.mark.parametrize(("link", "end_token", "expected"), [
    ("[[Notes/Workshop|stoneware bowl]]", "bowl", "stoneware bowl"),
    ("[stoneware bowl](Notes/Workshop.md)", "Workshop", "stoneware bowl"),
    ("![stoneware bowl](Images/Cover.png)", "Cover", "stoneware bowl"),
    ("[![stoneware bowl](Images/Cover.png)](Notes/Gallery.md)", "Gallery", "stoneware bowl"),
    ("[workshop](Notes/stoneware.md)", "stoneware", "workshop…stoneware"),
    ("https://example.com/stoneware/guide", "stoneware", "stoneware"),
])
def test_the_visible_label_and_matching_words_survive(link, end_token, expected):
    end = link.index(end_token) + len(end_token)
    prefix = "x" * (excerpts.EXCERPT_MAX_LEN - end - 1) + " "
    body = prefix + link + " after"
    shown = excerpts.semantic_excerpt(page(body), "stoneware", body, None)
    bounded(shown, excerpts.collapse(body[:excerpts.EXCERPT_MAX_LEN]) + "…", "stoneware")
    assert shown == prefix + expected + "…"


def test_compact_whole_word_cut_also_omits_a_partial_link():
    limit = egress.COMPACT_HIT_EXCERPT_MAX
    keep = "stoneware " + "x" * (limit - len("stoneware [the first ") - 2)
    text = keep + " [the first clay bowl](Notes/Bowl.md)"
    hit = Hit(path="Notes/guide.md", type="insight", scope=None, title="Workshop", updated="2026-01-01", excerpt=text)
    shown = egress.project(hit, egress.LEVEL_FULL, compact=True)["excerpt"]
    original = text[:limit].rsplit(" ", 1)[0] + " …"
    bounded(shown, original, "stoneware")
    assert shown == keep + " …"


@pytest.mark.parametrize("prose", ["[Contributor]: Good work", "a lone [ bracket", "[otherwise ordinary]"])
def test_prose_stays_at_the_cut(prose):
    prefix = "stoneware " + "x" * (excerpts.EXCERPT_RADIUS - len(prose) + 1)
    body = prefix + " " + prose + " later"
    assert excerpts.make_excerpt(page(body), "stoneware") == body[:len("stoneware") + excerpts.EXCERPT_RADIUS] + "…"


def test_a_long_match_keeps_its_context():
    match = "stoneware" * excerpts.EXCERPT_MAX_LEN
    body = "before " + match + " after"
    assert excerpts.make_excerpt(page(body), match) == body


def test_a_very_long_link_uses_only_the_preview_edge_window(monkeypatch):
    links = pytest.importorskip("evermatter.preview_links")
    scans = []
    original = links._links

    def counted(text, start, end):
        scans.append(end - start)
        yield from original(text, start, end)

    monkeypatch.setattr(links, "_links", counted)
    prefix = "stoneware "
    body = prefix + "[[" + "x" * (400 * 1024) + "]]"
    assert excerpts.make_excerpt(page(body), "stoneware") == prefix.rstrip() + "…"
    body = prefix + "[[" * (400 * 1024 // 2)
    expected = body[:len("stoneware") + excerpts.EXCERPT_RADIUS] + "…"
    assert excerpts.make_excerpt(page(body), "stoneware") == expected
    assert len(scans) == 2 and max(scans) <= 2 * links.LOOKAROUND


def test_a_chunk_starting_inside_a_link_on_a_part_page():
    title = "Part 2 of 3: Workshop handbook"
    source = "opening [[Reference page|working notes]] Stoneware is fired in the workshop after drying."
    chunk = title + "\n\nworking notes]] Stoneware is fired in the workshop after drying."
    shown = excerpts.semantic_excerpt(page(source, title), "stoneware", chunk, None)
    original = excerpts.collapse(chunk.removeprefix(title + "\n\n"))
    bounded(shown, original, "Stoneware")
    assert shown == "…Stoneware is fired in the workshop after drying."


def test_a_part_chunk_can_fold_whitespace_after_starting_inside_a_link():
    title = "Part 2 of 3: Workshop handbook"
    source = "opening [[Reference page|working   notes]] Stoneware is fired in the workshop after drying."
    chunk = title + "\n\nworking notes]] Stoneware is fired in the workshop after drying."
    kwargs = {"chunk_page": page(source, title)} if "chunk_page" in inspect.signature(excerpts.semantic_excerpt).parameters else {}
    shown = excerpts.semantic_excerpt(page("handbook", "Handbook"), "stoneware", chunk, None, **kwargs)
    bounded(shown, excerpts.collapse(chunk), "Stoneware")
    assert shown == f"{title} …Stoneware is fired in the workshop after drying."
