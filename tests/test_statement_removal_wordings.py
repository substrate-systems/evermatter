"""What counts as holding the words, and what a text looks like without them (OpenSpec forget-a-statement-everywhere)."""

from __future__ import annotations

import base64
import gzip
import json
import pickle

import pytest

from evermatter.statement_removal import report
from evermatter.statement_removal.marks import RemovalRefused
from evermatter.statement_removal.wordings import REMOVED, Wordings

WORDS = Wordings(["Mira swims", "naïve \"plan\""])


@pytest.mark.parametrize("text", [
    "MIRA  swims\ttoday", "Mira\nswims", "notes/mira-swims.md", json.dumps("nai\u0308ve \"plan\""),
    base64.b64encode(b"Yes, Mira swims.").decode(),
], ids=["case and spaces", "line break", "file name", "escaped", "base64"])
def test_a_wording_is_found_in_each_form_it_is_stored_in(text) -> None:
    assert WORDS.holds(text)


def test_letters_in_a_longer_word_are_found_and_never_cut() -> None:
    smith = Wordings(["John Smith"])
    text = "John Smithson and Big John Smith left."

    assert smith.holds("John Smithson left.") and not smith.stand_in("John Smithson left.")
    assert smith.replaced(text) == f"John Smithson and Big {REMOVED} left."
    assert smith.redacted({"by": "John Smithson"}) == {"by": "John Smithson"}
    assert smith.without("John Smithson plan") == "John Smithson plan"


@pytest.mark.parametrize(("line", "left"), [
    ("田中さんは糖尿病です", f"{REMOVED}さんは糖尿病です"), ("Miraは泳ぐ", f"{REMOVED}は泳ぐ"),
    ("昨日Miraは泳ぐ", f"昨日{REMOVED}は泳ぐ"), ("ไปหาMiraแล้ว", f"ไปหา{REMOVED}แล้ว"),
    ("Miral swims", "Miral swims"), ("Mira2 swims", "Mira2 swims"), ("Admira は", "Admira は"),
], ids=["Han", "kana after", "both sides", "Thai", "an ending", "a digit", "a beginning"])
def test_beside_a_script_without_spaces_every_match_is_whole(line, left) -> None:
    words = Wordings(["田中", "Mira"])

    assert words.holds(line)
    assert words.replaced(line) == left
    assert words.stand_in(line) == (line != left)


def test_a_sign_on_the_last_letter_still_makes_it_another_letter() -> None:
    assert Wordings(["ก"]).replaced("กิน ก") == f"กิน {REMOVED}"


def test_a_name_loses_letters_inside_a_longer_word_only_where_that_is_asked() -> None:
    mira = Wordings(["Mira"])

    assert not mira.stand_in_name("miral-diabeet") and mira.stand_in_name("miral-diabeet", inside=True)
    assert mira.without("miral-diabeet") == "miral-diabeet"
    assert mira.without("miral-diabeet", inside=True) == "l-diabeet"
    assert mira.without("admimirara plan", inside=True) == "ad plan"
    assert Wordings(["x"]).without("ax\u030cb", inside=True) == "ab"  # Not a sign without its letter.


@pytest.mark.parametrize(("content", "found"), [
    (b"John Smith left.", (True, True)), (b"John Smithson left.", (True, False)), (b"Ada left.", (False, False)),
    (gzip.compress(b"John Smith left."), (True, True)), (gzip.compress(b"John Smith left.")[:-9], (None, None)),
], ids=["words", "letters", "neither", "packed", "torn"])
def test_a_file_holds_the_words_or_the_letters_or_cannot_be_read(tmp_path, content, found) -> None:
    path, smith = tmp_path / "some.log", Wordings(["John Smith"])
    path.write_bytes(content)

    assert (smith.in_file(path), smith.in_file(path, whole=True)) == found


@pytest.mark.parametrize(("text", "expected"), [
    ("Ada walks. Mira swims. Bob runs.", f"Ada walks. {REMOVED}. Bob runs."),
    ("  MIRA \n swims  ", f"  {REMOVED}  "),
    ("STRASSE straße Mira swims", f"STRASSE straße {REMOVED}"),
    ("A nai\u0308ve \"plan\"!", f"A {REMOVED}!"),
    ("mira-swims and Mira swims", f"{REMOVED} and {REMOVED}"),
    ("nothing here", "nothing here"),
])
def test_a_cut_replaces_the_words_and_leaves_every_other_letter(text, expected) -> None:
    assert WORDS.replaced(text) == expected
    assert not WORDS.holds(WORDS.replaced(text))


def test_a_redacted_value_keeps_its_shape_and_every_other_text() -> None:
    value = {"path": "a.md", "mira-swims": 1, "MIRA SWIMS": 2, "list": ["Mira swims", 3, None], "raw": b"Mira swims"}

    assert WORDS.redacted(value) == {
        "path": "a.md", REMOVED: 1, f"{REMOVED}'": 2, "list": [REMOVED, 3, None], "raw": REMOVED.encode()}


def test_a_wording_across_two_parts_of_a_large_file_is_found(tmp_path) -> None:
    from evermatter.statement_removal import wordings

    path = tmp_path / "large.log"
    path.write_bytes(b"." * (wordings._PART_BYTES - 5) + b"Mira swims")
    assert WORDS.in_file(path)


def test_wordings_are_needed_and_go_into_no_record() -> None:
    for texts in ([], [" "]):
        with pytest.raises(RemovalRefused):
            Wordings(texts)
    with pytest.raises(TypeError):
        pickle.dumps(WORDS)
    assert not WORDS.holds(repr(WORDS))
    outcome = report.Outcome("bin", "open", "needs a mark", "Mira swims")
    assert not WORDS.holds(repr(outcome))
    assert not WORDS.holds(report.named("notes/mira-swims.md", WORDS))


def test_a_removal_is_done_only_when_every_part_has_reported_that_it_is() -> None:
    found = report.Report(WORDS, {})
    found.expect(["pages", "replies"])
    found.take("pages", [report.Outcome("pages", "done")])
    assert not found.done and found.as_dict()["waiting"] == [{"place": "replies", "what": report.WAITS_REPORT}]

    found.take("replies", [report.Outcome("replies", "open", "call again")])
    assert not found.done and found.as_dict()["waiting"] == [{"place": "replies", "what": "call again", "count": 1}]


def test_a_place_that_stays_is_named_without_the_words_and_leaves_the_removal_done() -> None:
    found = report.Report(WORDS, {})
    found.expect(["bin"])
    found.take("bin", [
        report.stays("bin:mira-swims.md", True, "nobody marked it", "Mira swims"),
        report.stays("bin:tide.md", False, report.KEPT_LETTERS),
    ])

    assert found.done
    words, letters = found.as_dict()["kept"]
    assert words["place"].startswith("path:") and "holds" not in words
    assert letters["place"] == "bin:tide.md" and letters["holds"] == "the letters only"
    assert not WORDS.holds(found.as_dict())
