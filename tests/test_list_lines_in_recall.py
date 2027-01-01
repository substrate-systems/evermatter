"""A list's line in a recall carries one of its rows only for an ask that names the list or something in the row."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built
from test_working_set_state import _write_collection, _write_item

from evermatter import context_views

ROW = "code: qk · day: 2026-12-29 · subject: Juniper · entry: The exposed chain stitch lay flat. · status: open"


def _line(statement: str = ROW, **item):
    return {"kind": context_views.KIND_COLLECTION, "title": "Bindery log", "ref": "x",
            "state": {"statement": statement, "source": "records"}, **item}


def _kept(turn: str, line=None) -> bool:
    (served,) = context_views._named_list_states([line or _line()], turn)  # noqa: SLF001
    return "state" in served


@pytest.mark.parametrize("turn", [
    "I'm binding Juniper for the exhibition. Which finish do I go with?",
    "what's newest in my bindery log?",
    "BINDERY LOG please",
])
def test_an_ask_that_names_the_list_or_its_row_keeps_the_row(turn: str) -> None:
    assert _kept(turn)


@pytest.mark.parametrize("turn", [
    "What makes bread rise? One short sentence.",
    # A state is no name, and neither is a date or a two-letter code.
    "How do I open a jar that is stuck?",
    "What happened on 2026-12-29 in history?",
    "What does qk stand for in physics?",
    # A part of a longer word names nothing.
    "Where do junipers grow?",
    "",
])
def test_an_ask_about_something_else_gets_the_line_without_a_row(turn: str) -> None:
    assert not _kept(turn)


@pytest.mark.parametrize(("turn", "subject"), [
    ("How can I tell a juniper from a pine by looking at the leaves?", "Juniper"),
    ("What makes a lemon taste sour?", "Lemon"),
])
def test_a_name_that_is_also_an_ordinary_word_still_counts_as_named(turn: str, subject: str) -> None:
    """Accepted cost: people type names in lower case, so the word alone cannot be told from the name."""
    assert _kept(turn, _line(f"code: qk · subject: {subject} · entry: Something else entirely."))


def test_a_line_that_is_not_a_list_keeps_its_state() -> None:
    line = _line(kind=context_views.KIND_ANCHOR)
    assert _kept("What makes bread rise?", line)


def test_a_state_that_is_no_row_of_the_list_stays() -> None:
    line = _line()
    line["state"] = {"statement": "latest active note: Glue tests", "source": "note"}
    assert _kept("What makes bread rise?", line)


def test_a_state_that_was_not_read_stays_marked_as_not_read() -> None:
    line = _line()
    line["state"] = dict(context_views.STATE_UNREAD_FOR_BUDGET)
    assert _kept("What makes bread rise?", line)


def test_a_recall_carries_the_row_only_for_an_ask_that_names_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the whole recall: its guard serves the lines as they were recorded, not as a later step left them."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    cid = "12345678-1234-4234-8234-123456789012"
    coll = _write_collection(
        vault, "Bindery log", cid,
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        "    day: {type: date, required: true}\n"
        "    subject: {type: string}\n",
    )
    _write_item(
        coll / "Items" / "2026-05-01.md", type="record", collection_id=cid,
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000001", schema_version=1, code="q", day="2026-05-01",
        subject="Juniper",
    )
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
    assert any(row and "Juniper" in row for row in rows("What is newest in my bindery log?"))
