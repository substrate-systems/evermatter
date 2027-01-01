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
CHARACTERS = [chr(code) for code in range(0x110000)]
#: Every character that is a mark, or that a form takes apart into marks.
MARKS = [char for char in CHARACTERS if unicodedata.combining(unicodedata.normalize("NFKD", char)[0])]
LETTERS = [char for char in CHARACTERS if not "\ud800" <= char <= "\udfff" and unicodedata.decomposition(char)]


@pytest.mark.parametrize("form", ("NFD", "NFKD"))
def test_what_is_taken_apart_into_a_mark_holds_marks_only_and_lies_in_the_known_ranges(form: str) -> None:
    """Ordering a run by class before normalising is only right, and only complete, while this holds."""
    for char in CHARACTERS:
        parts = unicodedata.normalize(form, char)
        if unicodedata.combining(parts[0]) or unicodedata.combining(char):
            assert all(unicodedata.combining(part) for part in parts)
            assert any(first <= ord(char) <= last for first, last in unicode_forms._MARK_RANGES)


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


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("marks", [
    "\u0301\u0323\u0327", "\u0f73", "\u0f75\u0f81", "\u0344\u0323", "\uff9e\u0301", "\uff9f\u0f73\u0323", "\u3099\u0301",
])
def test_no_long_run_reaches_the_library_out_of_order(
    monkeypatch: pytest.MonkeyPatch, form: str, marks: str,
) -> None:
    """The library takes far longer for a run whose marks, once taken apart, are not in the order of their classes."""
    library, given = unicodedata.normalize, []
    monkeypatch.setattr(
        unicode_forms.unicodedata, "normalize", lambda form, text: given.append(text) or library(form, text)
    )
    text = "a" + marks * 1000 + "b"
    assert unicode_forms.normalize(form, text) == library(form, text)
    apart = "NFKD" if "K" in form else "NFD"
    classes = [unicodedata.combining(part) for char in given[-1] for part in library(apart, char)]
    assert sum(0 < after < before for before, after in zip(classes, classes[1:], strict=False)) == 0


def test_every_module_normalises_through_the_one_function() -> None:
    package = Path(evermatter.__file__).parent
    direct = re.compile(r"unicodedata\.normalize\(|from unicodedata import .*normalize")
    found = [
        path.relative_to(package).as_posix()
        for path in sorted(package.rglob("*.py"))
        if path.name != "unicode_forms.py" and direct.search(path.read_text(encoding="utf-8"))
    ]
    assert not found, f"call unicode_forms.normalize instead: {found}"
