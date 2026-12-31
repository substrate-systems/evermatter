"""A list of numbers, truths or empty items in a page header reads back with the types that were given."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import pytest

from evermatter import create_file as create_module
from evermatter import set_frontmatter_field as set_module
from evermatter import vault as vault_module

TODAY = dt.date(2026, 8, 17)
PAGE = "Knowledge Base/Notes/Drafts/harbour.md"
#: What a header held before this rule and still holds, byte for byte.
UNCHANGED = {
    "size: 42": 42, "depth: 1.5": 1.5, "tiny: 1.5e-07": 1.5e-07, "open: true": True, "empty:": None, "none: []": [],
    "names: [ebb, flow]": ["ebb", "flow"], 'years: ["2024", "2025"]': ["2024", "2025"],
    'days: ["2026-08-17"]': [dt.date(2026, 8, 17)],
}
TYPED = {
    "[2024, 2025]": [2024, 2025], "[1.5, 2]": [1.5, 2], "[true, false]": [True, False], "[null, 1]": [None, 1],
    "[1.0e-05, 1.0e+16]": [1e-05, 1e16], '[3, ebb, "3"]': [3, "ebb", "3"],
}


def _page(vault: Path, header: str) -> Path:
    path = vault / PAGE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: Harbour\n{header}\n---\nTide table.\n", encoding="utf-8")
    return path


def _fields(path: Path) -> dict:
    return vault_module.parse_frontmatter(path.read_text(encoding="utf-8"), strict=True)[0]


def _types(value: object) -> object:
    return [type(item) for item in value] if isinstance(value, list) else type(value)


@pytest.mark.parametrize("line", UNCHANGED)
def test_every_other_value_is_written_as_before(line: str) -> None:
    assert vault_module.serialize_frontmatter({line.split(":")[0]: UNCHANGED[line]}) == line


@pytest.mark.parametrize("name", ["aliases", "projects", "tags", "topics"])
def test_the_word_lists_of_a_page_stay_words(name: str) -> None:
    assert vault_module.serialize_frontmatter({name: [2024, "ebb", True]}) == f'{name}: ["2024", ebb, "True"]'


@pytest.mark.parametrize("written", TYPED)
def test_a_field_edit_keeps_the_types_of_a_list(vault: Path, written: str) -> None:
    path = _page(vault, "years: [1]")
    set_module.set_frontmatter_field(vault, path=PAGE, field="years", value=TYPED[written], why="test", today=TODAY)
    assert f"\nyears: {written}\n" in path.read_text(encoding="utf-8")
    kept = _fields(path)["years"]
    assert (kept, _types(kept)) == (TYPED[written], _types(TYPED[written]))


def test_a_new_page_keeps_the_types_of_a_list(vault: Path) -> None:
    create_module.create_file(
        vault, path=PAGE, content="Tide table.\n", frontmatter={"title": "Harbour", "years": [2024, 2025], "step": 1e-05},
        today=TODAY,
    )
    fields = _fields(vault / PAGE)
    assert fields["years"] == [2024, 2025]
    assert fields["step"] == 1e-05


def test_an_edit_leaves_a_list_that_holds_numbers_as_text(vault: Path) -> None:
    path = _page(vault, 'years: ["2024", "2025"]')
    set_module.set_frontmatter_field(vault, path=PAGE, field="depth", value=3, why="test", today=TODAY)
    assert '\nyears: ["2024", "2025"]\n' in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("value", [math.inf, [1, math.nan], {"low": -math.inf}], ids=["value", "list", "mapping"])
def test_a_call_that_gives_an_endless_number_is_refused(vault: Path, value: object) -> None:
    path = _page(vault, "depth: 3")
    before = path.read_bytes()
    with pytest.raises(set_module.SetFrontmatterError) as edit:
        set_module.set_frontmatter_field(vault, path=PAGE, field="depth", value=value, why="test", today=TODAY)
    with pytest.raises(create_module.CreateFileError) as create:
        create_module.create_file(vault, path=PAGE.replace("harbour", "quay"), content="x\n", frontmatter={"depth": value})
    assert (edit.value.code, create.value.code) == ("INVALID_SET", "INVALID_FRONTMATTER")
    assert "`depth` holds" in edit.value.reason and "`depth` holds" in create.value.reason
    assert path.read_bytes() == before and not (vault / PAGE.replace("harbour", "quay")).exists()


def test_a_page_that_already_holds_an_endless_number_stays_editable(vault: Path) -> None:
    path = _page(vault, "depth: .inf")
    set_module.set_frontmatter_field(vault, path=PAGE, field="open", value=True, why="test", today=TODAY)
    assert _fields(path)["depth"] == math.inf
    assert vault_module.serialize_frontmatter(_fields(path)).count("depth: .inf") == 1
