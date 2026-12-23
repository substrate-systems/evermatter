"""The address and wikilink scans report what the patterns do, in time that grows with the page."""

from __future__ import annotations

import itertools
import random
import time
from collections.abc import Callable

import pytest
from linkify_it import LinkifyIt

from evermatter import activation, epistemic_graph, semantic_contract, vault, working_set_index
from evermatter.address_spans import address_spans

_ADDRESS_CASES = (
    "See http://a.example/path, then https://b.example.com/q?x=1&y=2#top.",
    "(http://c.example/wiki/Name_(disambiguation)) [d](http://d.example) <http://e.example>",
    '"http://f.example/quoted" \'g.example.com\' `http://h.example` {ftp://i.example:21/x}',
    "http://пример.рф/путь и хост.рф, naïve.example.com, 漢字 http://j.example/漢字。",
    "line one http://k.example/end\r\nwww.l.example.org\r\n\r\n//m.example.net/x\r\n",
    "mail n@example.com, o.p+q@mail.example.co.uk; mailto:r@example.com (s@example.com)",
    '{"a":"t@example.com","b":"u.example.com","c":"http://v.example.com/1"}',
    "a@b@example.com @w.example.com x@ 192.168.1.1 v1.2.3 localhost:8080",
    "http:// //// ://y.example.com ///z.example.com HTTP://UPPER.EXAMPLE.COM",
    "https://a.example/a.b, https://a.example/[c](d) http://a.example/x)y] e.example.com.",
    "[[Note.example.com|alias]] [f](g.example.com) <a href=\"http://h.example\">h.example.com</a>",
    # linkify-it reads a host before `<` only when something domain-like follows somewhere.
    "a example.com<br>\nplain words\n",
    "a example.com<br>\nplain words www.\n",
    "a example.com<br> http://b.example.org then www.\n",
    "a example.com\uff5c b.example.com:80 end",
    # A refused `//` holds its characters: the `http:` behind it is never offered, a later one is.
    "a@example.com//http://x",
    "a@example.com///mailto:b@example.com",
    "http://a.example/x\udc00.example.com \udc00b@example.com",
)
_ADDRESS_PARTS = (
    "http://", "https://", "//", "mailto:", "example", ".com", ".org", "www.", "localhost", "a", "é", "п", ".рф",
    " ", " ", "\n", "\r\n", "\u00a0", ".", ",", ":", ";", "/", "-", "_", "@", '"', "'", "(", ")", "[", "]",
    "<", ">", "|", "\uff5c", "=", "$", "1", ".1.", ":80", "http://b.example/p", "c@example.com", "d.example.io",
)
_WIKILINK_CASES = (
    "[[A]] [[A|b]] [[A#c|d]] ![[e.png]]",
    "[[[A]]] [[a[b]] [[a|[[b]] [[|[[a]] [[]][[b]] [[a|]] [[a||b]]",
    "[[unclosed\n[[B]]\r\n[[c\r\nd]] ]] [[",
    "[[a]b]] [[a|b]c]] [[x[[y|z]]w]] `[[code]]`",
    "see [[Übung|a | b]] and [[a|\n]] [[a|[[b]",
)
_WIKILINK_PATTERNS = (
    vault._WIKILINK_PATTERN,
    working_set_index._WIKILINK,
    activation._WIKILINK_RE,
    epistemic_graph._FRONTMATTER_WIKILINK,
    semantic_contract._WIKILINK_RE,
)


def test_address_spans_are_linkify_its_own() -> None:
    linkify = LinkifyIt()
    rng = random.Random(7)
    composed = ("".join(rng.choice(_ADDRESS_PARTS) for _ in range(rng.randrange(1, 30))) for _ in range(1500))
    found = 0
    for text in (*_ADDRESS_CASES, *composed):
        expected = [(match.index, match.last_index) for match in linkify.match(text) or ()]
        assert list(address_spans(text)) == expected, repr(text)
        found += len(expected)
    assert found > 500  # the composed texts do hold addresses


def test_address_spans_walk_adjacent_scheme_names_as_linkify_it_does() -> None:
    linkify = LinkifyIt()
    atoms = ("http:", "mailto:", "//", "/", " ", "a@example.com", "x")
    for length in range(1, 6):
        for parts in itertools.product(atoms, repeat=length):
            text = "".join(parts)
            expected = [(match.index, match.last_index) for match in linkify.match(text) or ()]
            assert list(address_spans(text)) == expected, repr(text)


def test_wikilink_iteration_is_finditer() -> None:
    every_short_string = (
        "".join(chars) for length in range(7) for chars in itertools.product("[]|\na", repeat=length)
    )
    for text in itertools.chain(_WIKILINK_CASES, every_short_string):
        for pattern in _WIKILINK_PATTERNS:
            expected = [(match.span(), match.groups()) for match in pattern.finditer(text)]
            found = [(match.span(), match.groups()) for match in vault.iter_wikilinks(pattern, text)]
            assert found == expected, (pattern.pattern, text)


def _cost(scan: Callable[[str], object], text: str) -> float:
    """The least CPU time of one scan, measured over batches long enough to time."""

    def batch() -> float:
        count, started = 0, time.process_time()
        while True:
            scan(text)
            count += 1
            if (spent := time.process_time() - started) >= 0.1:  # Windows ticks in 16 ms.
                return spent / count

    return min(batch() for _ in range(3))


def _repeated(unit: str, size: int, end: str = "") -> str:
    parts, length = [], 0
    while length < size:
        parts.append(unit.replace("%d", str(len(parts))))
        length += len(parts[-1])
    return "".join(parts) + end


def _addresses(text: str) -> int:
    return sum(1 for _ in address_spans(text))


@pytest.mark.parametrize(
    ("scan", "unit", "end"),
    [
        (_addresses, "see http://a.example/%d now\n", ""),
        (_addresses, "http://a.example/%d ", ""),
        (_addresses, "[a](http://a.example/%d)", ""),
        (_addresses, "a%d.example.com ", ""),
        (_addresses, "a%d@example.com ", ""),
        (_addresses, '"a%d",', " b@example.com"),
        (_addresses, "a%d@example.com // ", ""),
        (vault.find_body_wikilinks, "[", ""),
        (vault.find_body_wikilinks, "[[a ", ""),
        (vault.find_body_wikilinks, "[[a|[[ ", ""),
        (vault.find_body_wikilinks, "[[|", "a]]"),
    ],
)
def test_scan_cost_grows_with_the_page_not_its_square(
    scan: Callable[[str], object], unit: str, end: str,
) -> None:
    small = _cost(scan, _repeated(unit, 4_000, end))
    large = _cost(scan, _repeated(unit, 16_000, end))
    # Four times the text: a linear scan costs about 4 times as much, a quadratic one about 16.
    assert large < 8 * small, f"{small:.6f}s at 4 KB, {large:.6f}s at 16 KB"
