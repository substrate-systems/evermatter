"""Which pictures a saved page names, and the lines that name them. Every page here is invented."""

from __future__ import annotations

import importlib.util
import re
import time
import tracemalloc

import pytest

from evermatter import link_acquisition, page_pictures
from evermatter.page_pictures import Found, Picture

PAGE = "https://shore.example/notes/tides"
TEXT = "<p>The moon pulls the sea twice a day, and the tables of this coast still agree with the almanac.</p>" * 3
#: The page-text extra brings the HTML parser, so a lean install skips the cases that read HTML.
needs_parser = pytest.mark.skipif(
    importlib.util.find_spec("trafilatura") is None, reason="the page-text extractor (trafilatura) is not installed")


def _read(body: str, *, head: str = "", served: str = PAGE) -> Found:
    html = f"<html><head>{head}</head><body>{body}</body></html>".encode()
    return page_pictures.read(html, pages=(served, PAGE), can_be_saved=link_acquisition._can_be_saved)


def _named(body: str, **page: str) -> list[tuple[str, str | None]]:
    return [(picture.words, picture.address) for picture in _read(body, **page).pictures]


def _in_article(content: str) -> str:
    return f"<article>{TEXT}{content}</article>"


CHART = ("Chart", "https://shore.example/chart.png")


@needs_parser
@pytest.mark.parametrize("body", [
    f'<div><img src="/teaser.png" alt="Teaser"></div><article>{TEXT}<img src="/chart.png" alt="Chart"></article>',
    f'<main><p>Short.</p></main><div>{TEXT}<img src="/chart.png" alt="Chart"></div>',
    f'<div>{TEXT}<img src="/chart.png" alt="Chart"></div>',
    f'<div role="main">{TEXT}<img src="/chart.png" alt="Chart"></div><div><img src="/teaser.png" alt="Teaser"></div>',
    f'<main><article>{TEXT}</article><img src="/chart.png" alt="Chart"></main>',
    '<article></article><div><img src="/chart.png" alt="Chart"></div>',
    f'<article><p>A teaser.</p><img src="/teaser.png" alt="Teaser"></article><article>{TEXT}<img src="/chart.png" alt="Chart"></article>',
], ids=["teaser-before-the-article", "main-below-half-of-the-text", "no-main-part", "role-main", "picture-beside-the-article",
        "no-text-at-all", "two-articles"])
def test_pictures_come_from_the_one_main_part_or_else_from_the_whole_page(body):
    assert _named(body) == [CHART]


@needs_parser
def test_text_of_scripts_and_styles_does_not_make_a_part_the_main_one():
    script = f"<article><script>{'x = 1; ' * 200}</script><style>{'p {} ' * 200}</style></article>"

    assert _named(f'{script}<div>{TEXT}<img src="/chart.png" alt="Chart"></div>') == [CHART]


@needs_parser
@pytest.mark.parametrize(("content", "named"), [
    ('<figure><img src="/bar.png" width="80" height="20"><figcaption>Scale bar</figcaption></figure>',
     [("Scale bar", "https://shore.example/bar.png")]),
    ('<img src="/logo.png" width="300" height="60px" alt="Logo">', []),
    ('<img src="/chart.png" width="100%" height="auto" alt="Chart">', [CHART]),
    ('<figure><img src="/chart.png" alt="A line"><figcaption>Chart</figcaption></figure>', [CHART]),
    ('<figure><img src="/chart.png" alt="Chart"><figcaption> </figcaption></figure>', [CHART]),
    ('<img src="/chart.png" alt="Chart">', [CHART]),
    ('<img src="/chart.png">', [("", "https://shore.example/chart.png")]),
    ('<img src="/tide.svg" alt="Diagram">', [("Diagram", "https://shore.example/tide.svg")]),
], ids=["small-with-caption", "small-without", "side-in-percent", "caption-before-alternative", "empty-caption",
        "only-alternative", "no-words", "svg-file"])
def test_what_counts_as_a_picture_and_which_words_it_gets(content, named):
    assert _named(_in_article(content)) == named


@needs_parser
def test_two_lines_of_a_caption_stay_apart():
    figure = '<figure><img src="/chart.png"><figcaption>High<br>water<p>in <b>ma</b>y</p></figcaption></figure>'

    assert _named(_in_article(figure)) == [("High water in may", "https://shore.example/chart.png")]


@needs_parser
@pytest.mark.parametrize(("image", "address"), [
    ('<img src="/s.png" srcset="/w_400,h_300/c.png 400w, /w_800,h_600/c.png 800w">', "/w_800,h_600/c.png"),
    ('<img src="/s.png" srcset="/a.png, /b.png 2x">', "/b.png"),
    ('<img src="/s.png" srcset="/a.png 1000w, /b.png 9 wide">', "/a.png"),
    ('<img src="/s.png" srcset="/huge.png 5000w, /wide.png 2000w, /small.png 400w">', "/wide.png"),
    ('<img src="/s.png" srcset="/a.png 9000w, /b.png 5000w">', "/b.png"),
    ('<picture><source srcset="/a.avif 1600w" type="image/avif"><source srcset="/a.webp 900w" type="image/webp">'
     '<img src="/s.png"></picture>', "/a.webp"),
    ('<picture><source srcset="/a.png 900w, /b.png 300w"></picture><img src="/s.png">', "/s.png"),
    ('<img src="data:image/gif;base64,AAAA" data-src="/real.png">', "/real.png"),
    ('<img src="/blank.gif" data-srcset="/real-s.png 300w, /real-l.png 900w">', "/real-l.png"),
    ('<img srcset="data:image/gif;base64,AAAA 1w" src="/real.png">', "/real.png"),
], ids=["commas-in-an-address", "densities", "unknown-descriptor", "above-the-width-bound", "all-above-the-bound", "picture",
        "another-picture", "lazy-src", "lazy-srcset", "placeholder-in-srcset"])
def test_the_named_address_is_the_widest_that_can_be_kept(image, address):
    assert _named(_in_article(image)) == [("", f"https://shore.example{address}")]


@needs_parser
@pytest.mark.parametrize(("source", "head", "served", "address"), [
    ("figures/chart.png", "", PAGE, "https://shore.example/notes/figures/chart.png"),
    ("figures/chart.png", "", "https://www.shore.example/2026/tides", "https://www.shore.example/2026/figures/chart.png"),
    ("chart.png", '<base href="/media/">', PAGE, "https://shore.example/media/chart.png"),
    ("//cdn.example/chart.png#top", "", PAGE, "https://cdn.example/chart.png"),
    ("/high tide|ü`1.png?size=[2]&amp;q=%20", "", PAGE, "https://shore.example/high%20tide%7C%C3%BC%601.png?size=%5B2%5D&q=%20"),
], ids=["relative", "relative-after-a-redirect", "base", "scheme-relative", "characters-a-request-cannot-carry"])
def test_an_address_is_absolute_and_can_be_sent_as_it_stands(source, head, served, address):
    assert _named(_in_article(f'<img src="{source}">'), head=head, served=served) == [("", address)]


@needs_parser
@pytest.mark.parametrize(("source", "alt", "named"), [
    ("", "Empty", []),
    ("#chart", "The page itself", []),
    ("https://shore.example/notes/tides#chart", "The page itself", []),
    ("data:image/png;base64,AAAA", "A drawing in the file", []),
    ("https://[broken/chart.png", "Broken", []),
    ("http://old.example/chart.png", "An old chart", [("An old chart", None)]),
    ("http://old.example/chart.png", "", []),
    (f"https://shore.example/{'c' * 2048}.png", "A long address", [("A long address", None)]),
    ("https://name:word@shore.example/chart.png", "Behind a login", [("Behind a login", None)]),
    (f"https://shore.example/chart.png?token={'a1' * 12}", "A signed address", [("A signed address", None)]),
], ids=["empty", "fragment", "own-address", "data", "broken", "http-with-words", "http-without", "too-long", "login", "credential"])
def test_an_address_that_no_save_takes_leaves_the_words_alone(source, alt, named):
    assert _named(_in_article(f'<img src="{source}" alt="{alt}">')) == named


@needs_parser
def test_a_long_number_in_a_picture_list_is_read_in_step_with_its_length():
    """Defect: a pattern that can match one number in many ways, so one page holds the service for minutes."""
    begun = time.process_time()

    assert _named(_in_article(f'<img src="/chart.png" srcset="/other.png {"9" * 100_000}y" alt="Chart">')) == [CHART]
    assert time.process_time() - begun < 2


@needs_parser
@pytest.mark.parametrize(("head", "content"), [
    (f'<base href="/{"media/" * 20_000}">', "".join(f'<img src="{index}.png">' for index in range(4_000))),
    (f'<base href="/{"ü" * 2_000}/">', "".join(f'<img src="{index}.png">' for index in range(4_000))),
    ("", f'<picture><source srcset="/{"c" * 100_000}.png">{"<img>" * 4_000}</picture>'),
], ids=["a-long-base", "a-base-that-grows-when-it-is-encoded", "a-long-address-that-many-images-share"])
def test_a_long_address_and_many_images_take_room_in_step_with_the_page(head, content):
    """Defect: every image is joined to the long address and kept, so a page of two megabytes ends the service."""
    tracemalloc.start()
    try:
        found = _read(_in_article(content), head=head)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 20_000_000 and found.more
    assert all(picture.address.startswith("https://shore.example/notes/") for picture in found.pictures)


@needs_parser
def test_a_page_with_more_images_than_are_read_says_that_it_holds_more():
    chart = Picture("", CHART[1])
    many = '<img src="/chart.png">' * 2_000

    assert _read(_in_article(many + '<img src="/late.png">')) == Found((chart,), more=True)
    assert _read(_in_article(many + '<img src="/chart.png">')) == Found((chart,), more=False)
    worded = _read(_in_article(many + '<img src="/late.png" alt="Late">'))
    assert worded.pictures == (Picture("Late", "https://shore.example/late.png"), chart)


@needs_parser
def test_an_address_counts_once_and_takes_the_words_of_either_element():
    content = ('<img src="/chart.png"><img src="/map.png"><noscript><img src="/chart.png" alt="Chart"></noscript>')

    assert _named(_in_article(content)) == [CHART, ("", "https://shore.example/map.png")]


@needs_parser
def test_pictures_with_words_come_first_and_no_more_than_the_bound_are_named():
    most = page_pictures.MAX_PICTURES
    bare = "".join(f'<img src="/bare-{index}.png">' for index in range(most - 2))
    worded = "".join(f'<img src="/said-{index}.png" alt="Said {index}">' for index in range(3))

    found = _read(_in_article(bare + worded))

    assert [picture.words for picture in found.pictures] == ["Said 0", "Said 1", "Said 2", *[""] * (most - 3)]
    assert found.pictures[3].address == "https://shore.example/bare-0.png" and found.more
    assert not _read(_in_article(bare)).more


@needs_parser
def test_a_page_with_more_pictures_with_words_than_the_bound_names_the_first():
    found = _read(_in_article("".join(f'<img src="/{index}.png" alt="Said {index}">' for index in range(page_pictures.MAX_PICTURES + 1))))

    assert [picture.words for picture in found.pictures] == [f"Said {index}" for index in range(page_pictures.MAX_PICTURES)] and found.more


@needs_parser
def test_a_picture_with_words_is_named_after_thousands_without():
    """Defect: only the first addresses of the page were read, and a chart after them was left out."""
    bare = "".join(f'<img src="/bare-{index}.png">' for index in range(2_100))

    found = _read(_in_article(bare + '<img src="/chart.png" alt="Chart">'))

    assert found.pictures[0] == Picture(*CHART) and found.more


@needs_parser
def test_a_caption_that_pictures_share_stands_whole_once():
    """Defect: one long caption at each of its pictures took the room of the other pictures' addresses."""
    caption = "Tides of the bay " * 60
    images = "".join(f'<img src="/{index}.png">' for index in range(3))

    first, *others = _read(_in_article(f"<figure>{images}<figcaption>{caption}</figcaption></figure>")).pictures

    assert first.words == caption.strip()
    assert [other.words for other in others] == [f"{caption[:99].strip()}…"] * 2
    assert [other.address for other in others] == ["https://shore.example/1.png", "https://shore.example/2.png"]


@needs_parser
def test_the_captions_of_one_figure_are_read_in_step_with_the_page(monkeypatch):
    """Defect: each further caption cleaned all earlier ones again."""
    read, plain = [], page_pictures._plain
    monkeypatch.setattr(page_pictures, "_plain", lambda text: read.append(len(text)) or plain(text))

    found = _read(_in_article(f'<figure><img src="/chart.png">{"<figcaption>a</figcaption>" * 1_000}</figure>'))

    assert found.pictures[0].words == " ".join("a" * 1_000) and sum(read) < 5_000


@needs_parser
def test_a_picture_that_was_found_and_not_named_counts_as_more():
    found = _read(_in_article('<img src="http://old.example/1.png"><img src="/chart.png" alt="Chart">'))

    assert found == Found((Picture(*CHART),), more=True)


@needs_parser
def test_a_caption_cannot_open_a_heading_a_link_or_a_section():
    caption = "# Results\n\n## Sources\u2028[read](https://other.example) [[Secret]] `code` &lt;b&gt; &lt;!-- x --&gt; \u202e" + "w" * 2_400
    found = _read(_in_article(f'<figure><img src="/chart.png"><figcaption>{caption}</figcaption></figure>'))

    whole, count = page_pictures.with_section("The text.", found, limit=10_000)

    last = whole.splitlines()[-1]
    words, _, address = last.removeprefix("- ").partition(" — ")
    assert count == 1 and last.startswith("- ") and address == "`https://shore.example/chart.png`"
    assert "Results" in words and "Secret" in words and "\u202e" not in words
    assert not set("#[]<>`\\") & set(re.sub(r"&#\d+;", "", words))
    assert len(found.pictures[0].words) == page_pictures.MAX_WORDS_CHARS


# --- the section and its first line -------------------------------------------------------------------------


def _pictures(count: int) -> tuple[Picture, ...]:
    return tuple(Picture(f"Chart {index}", f"https://shore.example/{index}.png") for index in range(count))


def test_the_text_begins_with_the_first_line_and_ends_with_the_section():
    whole, count = page_pictures.with_section("The text.", Found((Picture(*CHART), Picture("Old", None))), limit=10_000)

    assert count == 2 and whole == (
        "2 pictures of this page are named at the end of this text.\n\nThe text.\n\nPictures on this page\n\n"
        "- Chart — `https://shore.example/chart.png`\n- Old")


def test_the_first_line_says_that_more_were_found_and_gives_no_number_of_them():
    whole, _count = page_pictures.with_section("The text.", Found(_pictures(1), more=True), limit=10_000)

    assert whole.splitlines()[0] == "1 picture of this page is named at the end of this text, and more were found."


def test_the_section_is_cut_to_what_fits_and_the_text_stays_whole():
    text = "w" * 9_000

    whole, count = page_pictures.with_section(text, Found(_pictures(50)), limit=10_000)

    assert 0 < count < 50 and len(whole) <= 10_000 and text in whole
    assert whole.startswith(f"{count} pictures of this page are named at the end of this text, and more were found.\n")
    assert sum(line.startswith("- ") for line in whole.splitlines()) == count


@pytest.mark.parametrize(("text", "found"), [("w" * 10_000, Found(_pictures(50))), ("The text.", page_pictures.NOTHING)],
                         ids=["no-room", "no-pictures"])
def test_without_a_line_that_fits_the_text_stands_as_it_was(text, found):
    assert page_pictures.with_section(text, found, limit=10_000) == (text, 0)


def test_the_first_line_stands_after_what_goes_before_it():
    whole, count = page_pictures.with_section("", Found(_pictures(1)), limit=10_000, before="https://shore.example\n\nMy note")

    assert count == 1 and whole.startswith(
        "https://shore.example\n\nMy note\n\n1 picture of this page is named at the end of this text.\n\nPictures on this page\n\n- ")
