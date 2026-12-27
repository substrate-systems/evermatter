"""List rows and folds keep the old grammar, even on long runs of spaces or marks."""

from __future__ import annotations

import random
import re
import sys
import time
from collections.abc import Callable, Iterator
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    markdown_relations,
    note,
    observe_memory,
    one_line,
    semantic_blocks,
    semantic_units,
    set_take,
)

# These are the old patterns that define the result.
_METADATA = re.compile(r"^\s*[-*+]\s+([A-Za-z0-9 _-]+):\s*(.*)$")
_RICH_METADATA = re.compile(r"^\s*[-*+]\s+(?P<key>[A-Za-z0-9 _-]+)\s*:", re.IGNORECASE)
_FOLDED_BREAKS = re.compile("[ ]*[\r\n\t\u2028\u2029]+[ ]*")
_RELATION = re.compile(
    r"^\s*[-*+]\s+(?P<rel>[a-z][a-z0-9_.-]{1,80})\s*(?P<colon>:?)[ \t]+"
    r"(?P<link>\[\[[^\]\n]+\]\])",
    re.IGNORECASE,
)
_FIELD = re.compile(r"\[take:\s*([^\]]*?)\s*\]")
_FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")

_WHITESPACE = tuple(chr(code) for code in range(sys.maxunicode + 1) if chr(code).isspace())
_ROW_PARTS = ("-", "*", "+", ":", "Ax", "0", "_", "\r\n", "  ", "é", "İ", "ı", "ſ", "K")
_METADATA_SHAPES = ("{}", "{}- Ax: Qel", "- {}:", "* Ax{}: Qel", "+ Ax:{}")
_RELATION_SHAPES = ("{}", "{}- Ax [[Qel]]", "- Ax{}[[Qel]]", "* Ax:{}[[Qel]]", "+ Ax [[{}]] tail")
_FENCE_SHAPES = ("{}", "{}~~~", "~~~{}", "```{}", "   ````{}")


def _texts(alphabet: str, parts: tuple[str, ...], shapes: tuple[str, ...]) -> Iterator[str]:
    for length in range(5):
        for chars in product(alphabet, repeat=length):
            for shape in shapes:
                yield shape.format("".join(chars))
    rng = random.Random(1)
    for _ in range(40_000):
        text = "".join(rng.choices(_WHITESPACE + parts, k=rng.randrange(16)))
        yield rng.choice(shapes).format(text)


@pytest.mark.parametrize(
    ("before", "after", "alphabet", "parts", "shapes"),
    [
        (_METADATA, semantic_blocks._METADATA_RE, "- :a\t\n", _ROW_PARTS, _METADATA_SHAPES),
        (_RICH_METADATA, semantic_units._RICH_METADATA_RE, "- :a\t\n", _ROW_PARTS, _METADATA_SHAPES),
        (_RELATION, markdown_relations._LEGACY_RE, "- :\t[]a\n", (*_ROW_PARTS, "[[", "]]", "|"), _RELATION_SHAPES),
        (_FENCE, observe_memory._FENCE_RE, " `~a\n", ("`", "~", "``", "~~", "Ax", "  ", "\r\n"), _FENCE_SHAPES),
    ],
    ids=["block", "rich", "relation", "fence"],
)
def test_row_matches_agree(
    before: re.Pattern[str],
    after: re.Pattern[str],
    alphabet: str,
    parts: tuple[str, ...],
    shapes: tuple[str, ...],
) -> None:
    found = missed = 0
    for text in _texts(alphabet, parts, shapes):
        old, new = before.match(text), after.match(text)
        assert (new is None) == (old is None), repr(text)
        if old is None:
            missed += 1
            continue
        found += 1
        assert new is not None
        assert (new.groups(), new.regs) == (old.groups(), old.regs), repr(text)
        if before is _RELATION:
            start, end = old.span("rel")
            assert markdown_relations.retype_relation(text, "zef") == text[:start] + "zef" + text[end:]
    assert found > 1_000 and missed > 1_000


def test_folds_agree() -> None:
    for text in _texts(" \t\r\nax", ("Ax", "  ", "\r\n"), ("{}", "Ax{}Qel")):
        old = [match.span() for match in _FOLDED_BREAKS.finditer(text)]
        assert [match.span() for match in one_line._FOLDED_BREAKS.finditer(text)] == old, repr(text)
        assert note.folded_summary(text) == _FOLDED_BREAKS.sub(" ", text).strip(), repr(text)


def test_take_fields_agree() -> None:
    shapes = ("{}", "{}[take: Qel]", "[take:{}]", "[take:{}][take: Ax]", "[take:{}", "[take:{}[take: Ax]")
    for text in _texts(" []:\t\nx", ("[take:", ":", "[", "]", "Ax", "  ", "\r\n"), shapes):
        old = _FIELD.search(text)
        new = set_take._find_field(text)
        assert new == (None if old is None else (*old.span(), old[1])), repr(text)
        rewritten = text
        if new is not None:
            start, end, _ = new
            rewritten = text[:start] + "[take: Qel]" + text[end:]
        assert rewritten == _FIELD.sub("[take: Qel]", text, count=1), repr(text)


@pytest.mark.parametrize(
    ("read", "text"),
    [
        (
            semantic_blocks.scan_semantic_blocks,
            "## Ax\n- " + " " * 50_000 + "Qel\n## Zef\n- Ax" + " " * 50_000 + "Qel\n",
        ),
        (semantic_units.rich_metadata_key, "- Ax" + " " * 65_000 + "Qel"),
        (note.folded_summary, "Ax" + " " * 50_000 + "Qel"),
        (
            lambda text: markdown_relations.scan_markdown_relations(text, include_legacy=True),
            "- Ax" + " " * 50_000 + "Qel",
        ),
    ],
    ids=["block", "rich", "fold", "relation"],
)
def test_long_text_is_read_at_once(read: Callable[[str], object], text: str) -> None:
    started = time.perf_counter()
    read(text)
    assert time.perf_counter() - started < 5


def test_long_take_is_read_and_replaced_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = "- Zef " + "[take:" * 2_000 + "\n- Ax [take: a" + " " * 65_000 + "b] [take: ]\n"
    monkeypatch.setattr(set_take, "load_editable", lambda *_args, **_kwargs: SimpleNamespace(body=body))
    monkeypatch.setattr(
        set_take.edit_module,
        "edit",
        lambda *_args, **kwargs: SimpleNamespace(path=kwargs["path"], warnings=[], semantic=None),
    )

    started = time.perf_counter()
    result = set_take.set_take(tmp_path, path="Qel.md", row_key="Ax", take="miv", why="fill", overwrite=True)
    assert time.perf_counter() - started < 5
    assert result.row == "- Ax [take: miv] [take: ]"


def test_long_observation_fence_is_read_at_once() -> None:
    fence = "~" * 50_000
    heading = "## Observations\n"
    body = fence + "\r\n" + heading + fence + "\r\n" + heading
    started = time.perf_counter()
    sections = observe_memory._observation_sections(body)
    assert time.perf_counter() - started < 5
    assert [(section.start, section.compact_at, section.end) for section in sections] == [
        (len(body) - len(heading), len(body), len(body)),
    ]

    # The scanner splits off line endings. Check the pattern itself when it
    # receives embedded LF, where the old marker run could backtrack.
    started = time.perf_counter()
    assert observe_memory._FENCE_RE.match(fence + "\nAx") is None
    assert time.perf_counter() - started < 5
