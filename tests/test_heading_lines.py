"""A heading line is read as the pattern read it, in time that grows with the line."""

from __future__ import annotations

import random
import re
import signal
import time
from collections.abc import Callable

import pytest

from evermatter import (
    claims,
    epistemic_graph,
    find_results,
    markdown_regions,
    markdown_relations,
    observe_memory,
    record_formats,
    semantic_blocks,
    working_set_index,
)

# The patterns that read headings before. They define the results, and take cubic or square time on a run of spaces.
_ANY_SPACE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BLANKS = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_RECORD = re.compile(rb"^(#{1,6})\s+(.+?)\s*(?:\r?\n|$)")
_SECTION = re.compile(r"^#{2,3}\s+(.+?)\s*$", re.MULTILINE)

_PARTS = ("#", "##", "######", " ", "  ", "\t", "\r", "\x0b", "\x0c", "\x1f", "\x85", "\u00a0", "\u2028", "\u3000", "a", "word", "é", "\\#")


def _lines(count: int, parts: tuple[str, ...], most: int = 9) -> list[str]:
    rng = random.Random(1)
    return ["#" * rng.randrange(8) + "".join(rng.choices(parts, k=rng.randrange(most))) for _ in range(count)]


@pytest.mark.parametrize(("pattern", "spaces"), [(_ANY_SPACE, None), (_BLANKS, " \t")])
def test_a_heading_line_is_what_the_pattern_found(pattern: re.Pattern[str], spaces: str | None) -> None:
    found = 0
    for line in _lines(40_000, _PARTS):
        match = pattern.match(line)
        expected = None if match is None else (len(match.group(1)), match.group(2))
        assert markdown_regions.heading_line(line, spaces) == expected, repr(line)
        found += match is not None
    assert found > 4_000


def test_record_headings_are_what_the_pattern_found() -> None:
    for text in _lines(40_000, _PARTS):
        for line in (text.encode() + b"\n").splitlines(keepends=True):
            before, now = _RECORD.match(line), record_formats._HEADING.match(line)
            assert (now is None) == (before is None), line
            if before is not None:
                assert (now[1], now[2].decode().strip()) == (before[1], before[2].decode().strip()), line


def test_section_headings_are_what_the_pattern_found() -> None:
    for body in _lines(40_000, (*_PARTS, "\n", "\n\n", "\n## ", "\n### "), 14):
        before = [match.group(1).strip() for match in _SECTION.finditer(body)]
        assert [match.group(1).strip() for match in working_set_index._HEADING.finditer(body)] == before, repr(body)


@pytest.mark.parametrize(
    "read",
    [
        semantic_blocks.scan_semantic_blocks,
        markdown_relations.scan_markdown_relations,
        observe_memory._observation_sections,
        claims._split_sections,
        lambda text: epistemic_graph._names_a_heading(text, "other"),
        lambda text: record_formats._headings_outside_fences(text.encode()),
        working_set_index._sections,
        find_results._chunk_carries_prose,
    ],
    ids=["blocks", "relations", "observations", "claims", "graph", "records", "signature", "excerpt"],
)
@pytest.mark.timeout(5, method="signal" if hasattr(signal, "SIGALRM") else "thread", func_only=True)
@pytest.mark.parametrize("unit", [" ", "\t", " #", "a ", "#"])
def test_a_long_heading_is_read_at_once(read: Callable[[str], object], unit: str) -> None:
    page = "## a" + unit * 50_000 + "b\n\ntext\n"
    started = time.perf_counter()
    read(page)
    # The old patterns grow faster than the line on a run of spaces.
    assert time.perf_counter() - started < 5
