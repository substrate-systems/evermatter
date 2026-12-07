from __future__ import annotations

import pytest


def test_nested_image_labels_map_code_to_original_unicode_crlf_offsets() -> None:
    """Nested image-label parsing cannot reset offsets onto an earlier equal code span."""
    from evermatter.markdown_regions import scan_markdown

    text = "# Ω ![`same` ![`same`](inner)](outer)\r\n> text `same` <!-- actual -->\r\n"
    regions = scan_markdown(text)
    positions = [index for index in range(len(text)) if text.startswith("`same`", index)]
    assert regions.code_spans == tuple((index, index + len("`same`")) for index in positions)
    start = text.index("<!-- actual -->")
    assert regions.comment_spans == ((start, start + len("<!-- actual -->")),)


def test_multiline_inline_code_spans_both_original_line_ending_characters() -> None:
    """Inline code normalized across CRLF must still map to its exact original span."""
    from evermatter.markdown_regions import code_spans

    text = "> ``Ω\r\n> same`` [[Actual]]\r\n"
    assert code_spans(text) == ((text.index("``"), text.index("`` [[") + 2),)


def test_an_opener_inside_raw_html_is_still_a_removable_carrier() -> None:
    """HTML context never hides a reserved opener: it must stay removable before disclosure."""
    from evermatter import provenance

    before = "prose <script>"
    text = before + "<!-- exomem-origin:v1 unfinished"
    parsed = provenance.parse_origin(text, managed=True)
    assert parsed.status == "unassessed"
    assert parsed.spans == ((len(before), len(text)),)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Status #meeting, then #area/home.", ("meeting", "area/home")),
        ("```\n#include <stdio.h>\n```\nAnd `#define` inline.", ()),
        ("Note <!-- #draft --> here.", ()),
        (r"An escaped \#literal.", ()),
        ("# Heading\nSee [[Page#Part]] and https://example.test/#top and #1984.", ()),
        ("日記 #日本語タグ と #y1984", ("日本語タグ", "y1984")),
    ],
    ids=["prose", "code", "comment", "escape", "not-a-token", "unicode"],
)
def test_inline_tags_are_read_from_prose_only(text: str, expected: tuple[str, ...]) -> None:
    """An imported note keeps its body #tags, never a hash from code, comments or links."""
    from evermatter.markdown_regions import inline_tags

    assert inline_tags(text) == expected


@pytest.mark.parametrize("prefix", ["1. 1\n\nA ", "1. 1\n   "])
def test_plain_list_item_equal_to_its_marker_keeps_the_next_link(prefix: str) -> None:
    from evermatter.markdown_regions import markup_regions

    text = prefix + "[linked passage](https://example.test/path).\n"
    regions = markup_regions(text)

    assert [text[start:end] for start, end in regions.prose_exclusions] == [
        "[linked passage](https://example.test/path)",
    ]


def test_local_links_reads_a_reference_link_whose_text_holds_no_inline_link() -> None:
    from evermatter.markdown_regions import local_links

    text = "See [the guide] and ![the chart][fig].\n\n[the guide]: docs/guide.md#top\n[fig]: img/chart.png\n"
    assert [(link.target, link.fragment, link.image) for link in local_links(text)] == [
        ("docs/guide.md", "top", False), ("img/chart.png", None, True),
    ]
    assert local_links("Plain prose with <https://example.org/a> and a [[wikilink]].") == ()


def test_prose_masks_reference_links_and_images_without_inline_destinations() -> None:
    from evermatter.markdown_regions import markup_regions

    text = "[guide] and ![chart][fig] beside [[A page]].\n\n[guide]: guide.md\n[fig]: chart.png\n"
    regions = markup_regions(text)
    excluded = {text[start:end] for start, end in regions.wikilink_exclusions}
    assert {"[guide]", "![chart][fig]"} <= excluded
    assert "[[A page]]" not in excluded
