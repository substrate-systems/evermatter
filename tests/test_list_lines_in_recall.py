"""A list's line in a recall carries one of its rows only for an ask that names the list or something in the row."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built
from test_working_set_state import _write_collection, _write_item

from evermatter import context_views, working_set, working_set_state

CID = "12345678-1234-4234-8234-123456789012"
MANIFEST = "  natural_key: [code]\n  fields:\n" + "".join(
    f"    {name}: {{type: {kind}}}\n"
    for name, kind in (("code", "string, required: true"), ("day", "date, required: true"), ("subject", "string"),
                       ("entry", "string"), ("status", "string"))
)
#: The newest row is the pine's.
ROWS = [
    ("a", "2026-05-01", "Juniper", "The exposed chain stitch lay flat."),
    ("b", "2026-05-03", "Juniper", "The second signature sat proud."),
    ("c", "2026-05-05", "Juniper", "The cover board warped."),
    ("d", "2026-05-07", "[[Library/Notes/Walnut|Walnut]]", "The spine was rounded."),
    *((f"l{n}", f"2026-04-0{n}", "Lemon", f"Glue trial number {n}.") for n in range(1, 7)),
    ("p", "2026-05-09", "Pine", "The thread was waxed twice."),
]


def _bindery(vault: Path) -> str:
    coll = _write_collection(vault, "Bindery log", CID, MANIFEST)
    for number, (code, day, subject, entry) in enumerate(ROWS, 1):
        _write_item(
            coll / "Items" / f"{code}.md", type="record", collection_id=CID,
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, code=code, day=day,
            subject=subject, entry=entry, status="open",
        )
    return (coll / "_collection.md").relative_to(vault).as_posix()


@pytest.fixture
def line(vault: Path) -> dict:
    """The list's line as the map holds it: its newest row."""
    path = _bindery(vault)
    return {"kind": context_views.KIND_COLLECTION, "title": "Bindery log", "ref": "x",
            "state": {"statement": "day: 2026-05-09 · subject: Pine", "source": "records", "path": path}}


def _state(vault: Path, turn: str, line: dict, *, uncut: bool = False) -> dict | None:
    """The line's state in a reply that the connector cuts afterwards, or in an `uncut` packet."""
    with nullcontext() if uncut else working_set.named_size(None):
        (state,) = context_views._list_states(vault, [line], turn)  # noqa: SLF001
    return state


def test_the_line_shows_every_row_that_the_turn_names_newest_first(vault: Path, line: dict) -> None:
    state = _state(vault, "I'm binding Juniper for the exhibition. Which finish do I go with?", line)
    statement = state["statement"]
    assert statement.startswith("3 rows of this list name it: (1) ")
    places = [statement.index(entry) for entry in ("cover board", "sat proud", "chain stitch")]
    assert places == sorted(places)
    assert "waxed" not in statement and state["as_of"] == "2026-05-05"


def test_one_named_row_stands_alone_and_whole(vault: Path, line: dict) -> None:
    statement = _state(vault, "how did walnut go?", line)["statement"]
    assert statement.startswith("code: d · ") and "entry: The spine was rounded." in statement
    # A link finds its row by the name it shows, and a state never serves the link itself.
    assert "status: open" in statement and "[[" not in statement


def test_more_rows_than_the_line_holds_are_counted(vault: Path, line: dict) -> None:
    statement = _state(vault, "Lemon again today", line)["statement"]
    assert statement.startswith("6 rows of this list name it, 5 of them shown: ")
    assert "number 6." in statement and "number 1." not in statement


def test_a_packet_that_nobody_cuts_holds_the_newest_named_rows_that_fit_and_counts_the_rest(vault: Path, line: dict) -> None:
    statement = _state(vault, "I'm binding Juniper for the exhibition.", line, uncut=True)["statement"]
    assert len(statement) <= working_set_state.STATEMENT_MAX_CHARS
    shown = statement.count("code: ")
    assert shown and statement.startswith(f"3 rows of this list name it, {shown} of them shown: (1) code: c ")


@pytest.mark.parametrize("turn", ["what's newest in my bindery log?", "BINDERY LOG please"])
def test_an_ask_that_names_only_the_list_keeps_its_newest_row(vault: Path, line: dict, turn: str) -> None:
    assert _state(vault, turn, line) == line["state"]


@pytest.mark.parametrize("turn", [
    "What makes bread rise? One short sentence.",
    # A state is no name, and neither is a date or a one-letter code.
    "How do I open a jar that is stuck?",
    "What happened on 2026-05-09 in history?",
    "What does p stand for in physics?",
    # A part of a longer word names nothing.
    "Where do junipers grow?",
    "",
])
def test_an_ask_about_something_else_gets_the_line_without_a_row(vault: Path, line: dict, turn: str) -> None:
    assert _state(vault, turn, line) is None


def test_a_name_that_is_also_an_ordinary_word_still_counts_as_named(vault: Path, line: dict) -> None:
    """Accepted cost: people type names in lower case, so the word alone cannot be told from the name."""
    assert "glue trial" in _state(vault, "What makes a lemon taste sour?", line)["statement"].lower()


@pytest.mark.parametrize("other", [
    {"kind": context_views.KIND_ANCHOR},
    {"state": {"statement": "latest active note: Glue tests", "source": "note"}},
    {"state": dict(context_views.STATE_UNREAD_FOR_BUDGET)},
])
def test_a_line_that_carries_no_row_of_a_list_keeps_its_state(vault: Path, line: dict, other: dict) -> None:
    item = {**line, **other}
    assert _state(vault, "Tell me about Juniper", item) == item["state"]


def test_a_recall_carries_the_named_rows_and_none_for_another_ask(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the whole recall: its guard serves the lines as they were recorded, not as a later step left them."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _bindery(vault)
    _built(vault).close()

    def rows(turn: str) -> list[str | None]:
        packet = _activate(vault, turn=turn, max_chars=8000)
        return [
            (item.get("state") or {}).get("statement")
            for block in ("map", "turn_slice")
            for item in (packet.get(block) or {}).get("items", [])
            if item.get("title") == "Bindery log"
        ]

    unrelated = rows("What makes bread rise?")
    assert unrelated and not any(unrelated)
    assert any(row and row.startswith("code: p ") for row in rows("What is newest in my bindery log?"))
    named = [row for row in rows("In my bindery log, how did Walnut go?") if row]
    assert named and all("spine was rounded" in row and "code: p " not in row for row in named)
