"""Normalising text: the same result as the standard library, in time that follows the length."""

from __future__ import annotations

import random
import re
import unicodedata
from pathlib import Path

import pytest

import evermatter
from evermatter import unicode_forms

FORMS = ("NFC", "NFD", "NFKC", "NFKD")
MARKS = [chr(code) for code in range(0x110000) if unicodedata.combining(chr(code))]
LETTERS = [
    chr(code)
    for code in range(0x110000)
    if not 0xD800 <= code <= 0xDFFF and unicodedata.decomposition(chr(code))
]


def test_every_mark_keeps_its_class_when_it_is_taken_apart() -> None:
    """Ordering marks by class before normalising is only right while this holds."""
    for form in ("NFD", "NFKD"):
        for mark in MARKS:
            parts = unicodedata.normalize(form, mark)
            assert {unicodedata.combining(part) for part in parts} == {unicodedata.combining(mark)}


@pytest.mark.parametrize("form", FORMS)
def test_the_result_is_that_of_the_standard_library(form: str) -> None:
    draw = random.Random(20261231)
    for _ in range(1500):
        text = "".join(draw.choice(MARKS) for _ in range(draw.choice((0, 40)))) + "".join(
            draw.choice(LETTERS) + "".join(draw.choice(MARKS) for _ in range(draw.choice((0, 3, 32, 33, 90))))
            for _ in range(draw.randint(1, 4))
        )
        assert unicode_forms.normalize(form, text) == unicodedata.normalize(form, text)


@pytest.mark.parametrize("text", ["", "plain", "é", "e\u0301", "ﬁ", "가", "a" + "\u0301" * 200])
@pytest.mark.parametrize("form", FORMS)
def test_ordinary_text_is_unchanged_by_the_detour(form: str, text: str) -> None:
    assert unicode_forms.normalize(form, text) == unicodedata.normalize(form, text)


def test_a_long_run_of_marks_reaches_the_library_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[str] = []
    library = unicodedata.normalize
    monkeypatch.setattr(
        unicode_forms.unicodedata, "normalize", lambda form, text: given.append(text) or library(form, text)
    )
    unicode_forms.normalize("NFKC", "a" + "\u0301\u0323\u0327" * 5000 + "b")
    classes = [unicodedata.combining(char) for char in given[0][1:-1]]
    assert len(classes) == 15000 and classes == sorted(classes)


def test_every_module_normalises_through_the_one_function() -> None:
    package = Path(evermatter.__file__).parent
    direct = re.compile(r"unicodedata\.normalize\(|from unicodedata import .*normalize")
    found = [
        path.relative_to(package).as_posix()
        for path in sorted(package.rglob("*.py"))
        if path.name != "unicode_forms.py" and direct.search(path.read_text(encoding="utf-8"))
    ]
    assert not found, f"call unicode_forms.normalize instead: {found}"
