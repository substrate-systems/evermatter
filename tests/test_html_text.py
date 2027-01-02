"""html_text: the text that a mail or note body shows, read with the stdlib parser and no regex.

Each case is one behaviour that a harmless refactor must keep: what a person reads in a mail body.
"""

from __future__ import annotations

import time

from evermatter import html_text


def text(markup: str, **kwargs) -> str:
    return html_text.to_text(markup, **kwargs).text


def test_a_block_element_ends_a_line_and_a_paragraph_stands_apart() -> None:
    assert text("<div>one</div><div>two</div>") == "one\ntwo"
    assert text("<p>one</p><p>two</p>") == "one\n\ntwo"
    assert text("one<br>two") == "one\ntwo"


def test_a_list_marks_each_item_and_a_nested_list_is_indented() -> None:
    assert text("<ul><li>one</li><li>two<ul><li>inner</li></ul></li></ul>") == "- one\n- two\n  - inner"
    assert text("<ol><li>first</li><li>second</li></ol>") == "1. first\n2. second"


def test_a_link_keeps_its_text_and_gains_its_address_unless_the_text_is_the_address() -> None:
    assert text('<a href="https://example.invalid/tides">tide tables</a>') == "tide tables (https://example.invalid/tides)"
    assert text('<a href="https://example.invalid">https://example.invalid</a>') == "https://example.invalid"
    assert text('<a href="#top">back</a>') == "back"


def test_script_and_style_are_dropped_with_their_content() -> None:
    assert text("<style>p { color: red }</style><p>shown</p><script>alert('x')</script>") == "shown"


def test_entities_are_decoded_and_whitespace_collapses() -> None:
    assert text("<p>fish &amp; chips&nbsp;&#8211;   cod\n\n and\tplaice</p>") == "fish & chips \u2013 cod and plaice"  # a no-break space is whitespace too


def test_a_table_row_is_a_line_with_its_cells_tab_separated() -> None:
    assert text("<table><tr><td>low</td><td>06:10</td></tr><tr><td>high</td><td>12:30</td></tr></table>") == "low\t06:10\nhigh\t12:30"


def test_preformatted_text_keeps_its_line_breaks() -> None:
    assert text("<pre>row one\n  row two</pre>") == "row one\n  row two"


def test_malformed_markup_gives_the_text_that_can_be_read() -> None:
    assert text("<div><b>open <i>never closed</div><p>next") == "open never closed\nnext"
    assert text("a < b and c > d &unknown; <p") == "a < b and c > d &unknown;"


def test_an_inline_tag_of_another_dialect_is_replaced_by_the_text_the_caller_gives_it() -> None:
    assert text('<div><en-todo checked="true"/>pack</div>', inline={"en-todo": lambda attrs: "[x] " if attrs.get("checked") == "true" else "[ ] "}) == "[x] pack"


def test_markup_longer_than_one_parse_is_read_to_its_end() -> None:
    """Everything after the first 4 MiB of a mail body was lost."""
    row = "<p>tide row &amp; more</p>\n"
    count = 2 * html_text.MAX_INPUT_CHARS // len(row) + 50

    converted = html_text.to_text(row * count)

    assert not converted.cut and converted.text == "\n\n".join(["tide row & more"] * count)


def test_the_border_of_two_pieces_changes_no_text_wherever_it_falls(monkeypatch) -> None:
    """A tag, an entity, a list or a script that the border cuts in two would show as text or lose its state."""
    markup = (
        '<div>a &amp; b<ul><li>one<ul><li>two</li></ul></li></ul><script>x<b</script>'
        '<a href="https://example.invalid/a">link</a> tail &lt; 3 <!-- hidden --> end</div>') * 3
    whole = html_text.to_text(markup)

    for size in range(40, 90):
        monkeypatch.setattr(html_text, "MAX_INPUT_CHARS", size)
        assert html_text.to_text(markup) == whole, size


def test_a_picture_written_into_its_tag_is_left_out_and_the_text_after_it_is_read(monkeypatch) -> None:
    monkeypatch.setattr(html_text, "MAX_INPUT_CHARS", 1000)
    picture = f'<img src="data:image/png;base64,{"A" * 5000}">'

    assert html_text.to_text(f"<p>before</p>{picture}<p>after</p>") == ("before\n\nafter", False)


def test_a_construct_that_never_ends_stops_the_reading_and_is_reported_cut(monkeypatch) -> None:
    """The parser reads an open construct again with each piece, so a body of one open comment must not go on for ever."""
    monkeypatch.setattr(html_text, "MAX_INPUT_CHARS", 1000)

    assert html_text.to_text("<p>before</p><!--" + "x" * 5000 + "<p>after</p>") == ("before", True)


def test_a_long_body_that_the_parser_fails_on_is_reported_cut_and_a_short_one_keeps_its_text(monkeypatch) -> None:
    """The rest of a long body went missing without a word when the parser raised in a later piece."""
    whole = html_text._Text.handle_starttag

    def failing(self, tag, attrs):
        if tag == "broken":
            raise AssertionError("invented parser fault")
        whole(self, tag, attrs)

    monkeypatch.setattr(html_text._Text, "handle_starttag", failing)
    monkeypatch.setattr(html_text, "MAX_INPUT_CHARS", 1000)

    assert html_text.to_text("<p>before</p>" + " " * 2000 + "<broken><p>after</p>") == ("before", True)
    assert html_text.to_text("<p>before</p><broken><p>after</p>") == ("before", False)


def test_deeply_nested_lists_convert_in_linear_time_and_space() -> None:
    """An indent that grows with each level made the text of a few megabytes of markup fill the memory."""
    count = 80_000
    started = time.perf_counter()

    shown = text("<ul><li>x" * count)

    assert time.perf_counter() - started < 5
    assert shown.count("- x") == count and len(shown) < 200 * count


def test_deeply_nested_links_convert_in_linear_time() -> None:
    """Catches a link close that re-reads the output since its link opened: 80k nested links took seconds."""
    count = 80_000
    started = time.perf_counter()

    converted = html_text.to_text("<a>x" * count + "</a>" * count)

    assert time.perf_counter() - started < 2
    assert converted.text.startswith("xxxx")
