"""How one stored value, one text file and one description lose a marked stretch."""

from __future__ import annotations

import json

import pytest
from test_collection_store_writer import manifest_text

from evermatter.statement_removal import store_text
from evermatter.statement_removal.marks import RemovalRefused
from evermatter.statement_removal.store_marks import RowValue, StoreMark, by_place
from evermatter.statement_removal.wordings import REMOVED

PLACE = RowValue("key", 1, 1)


def mark(stretch, before="", after=""):
    return StoreMark(PLACE, stretch, before, after)


@pytest.mark.parametrize("text,stretch,before,left", [
    ("---\ntitle: Mira swims\n---\n\nQuiet.\n", "Mira swims", "title: ", f"---\ntitle: {REMOVED}\n---\n\nQuiet.\n"),
    ('---\ntitle: "Mira swims"\n---\n\nQuiet.\n', "Mira swims", 'title: "', f'---\ntitle: "{REMOVED}"\n---\n\nQuiet.\n'),
    ("---\ntitle: Mira swims.\n---\n\nQuiet.\n", "Mira swims", "title: ", f"---\ntitle: {REMOVED}\n---\n\nQuiet.\n"),
    ("---\ntitle: Quiet. Mira swims\n---\n\nQuiet.\n", "Mira swims", "Quiet. ", "---\ntitle: Quiet.\n---\n\nQuiet.\n"),
    ("---\ntitle: One\ncount: 4711\n---\n\nQuiet.\n", "4711", "count: ", "---\ntitle: One\n---\n\nQuiet.\n"),
    ("---\ntitle: One\nseen: [4711, 4712]\n---\n\nQuiet.\n", "4711", "seen: [", "---\ntitle: One\nseen: [null, 4712]\n---\n\nQuiet.\n"),
    ("---\ntitle: One\n---\n\nMira swims.\n", "Mira swims", "\n\n", f"---\ntitle: One\n---\n\n{REMOVED}\n"),
    ("## Row\n\n- Title: Mira swims\n- Count: 1\n", "Mira swims", "Title: ", f"## Row\n\n- Title: {REMOVED}\n- Count: 1\n"),
    ('{"a": "Mira swims", "b": 1}', "Mira swims", '"a": "', f'{{"a": "{REMOVED}", "b": 1}}'),
    ('{"a": "Quiet. Mira swims", "b": 1}', "1", '"b": ', '{"a": "Quiet. Mira swims", "b": null}'),
])
def test_a_stored_file_stays_the_same_kind_of_file(text, stretch, before, left):
    assert store_text.cut_document(text, [mark(stretch, before)]) == left


def test_a_mark_that_would_break_the_stored_text_is_refused_without_it():
    with pytest.raises(RemovalRefused, match="REMOVAL_FRONTMATTER") as refused:
        store_text.cut_document('{"Mira swims": 1}', [mark('Mira swims": 1')])
    assert "Mira" not in str(refused.value)


def test_values_leave_a_row_from_the_end_of_a_list_and_texts_lose_the_stretch():
    values = {"counts": [1, 2, 3], "talk": [{"who": "Mira swims", "at": 5}], "title": "Quiet. Mira swims."}
    left, body = store_text.applied(values, "Mira swims.\n", [
        (("counts", 0), (mark("1"),)), (("counts", 2), (mark("3"),)), (("talk", 0, "at"), (mark("5"),)),
        (("talk", 0, "who"), (mark("Mira swims"),)), (("title",), (mark("Mira swims.", "Quiet. "),)), ((), (mark("Mira swims"),)),
    ], lambda path: path[-1] in ("who", "title"))
    assert left == {"counts": [2], "talk": [{"who": REMOVED}], "title": "Quiet."} and body == f"{REMOVED}\n"
    assert values["counts"] == [1, 2, 3]


def test_a_value_that_changed_since_is_refused():
    for path, stretch in ((("count",), "4"), (("other",), "5"), (("count", 0), "5")):
        with pytest.raises(RemovalRefused, match="REMOVAL_PAGE_CHANGED"):
            store_text.applied({"count": 5}, "", [(path, (mark(stretch),))], lambda _path: False)


def test_a_description_keeps_what_rows_are_read_by():
    text = manifest_text().replace("title: Work", "title: Mira swims").replace(
        "count: {type: integer}", "count: {type: integer, description: Mira swims}")
    left = store_text.cut_description(text, [mark("Mira swims", "\ntitle: "), mark("Mira swims", "description: ")])
    assert left == text.replace("Mira swims", REMOVED)
    assert store_text.cut_description(text, [mark("count", "    ", ": {type")]) is None


def test_marks_without_a_text_or_from_a_later_version_are_refused():
    with pytest.raises(RemovalRefused, match="REMOVAL_MARK_EMPTY"):
        by_place([mark("")])
    with pytest.raises(RemovalRefused, match="REMOVAL_PAGE_CHANGED"):
        by_place([StoreMark(RowValue("key", 3, 2), "Mira swims")])


def test_a_mark_shows_its_place_and_no_text():
    shown = repr(StoreMark(RowValue("key", 1, 1, ("Mira",)), "Mira swims", "Mira", "swims"))
    assert "key" in shown and "Mira" not in shown and json.dumps(shown)
