"""The history of a page, read from the live change log and from the archives that rotation moved older entries to."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import page_log
from evermatter import vault as vault_module
from evermatter.commands import op_read_memory

PAGE = "Knowledge Base/Notes/Insights/kiln-glaze.md"
TITLE = PAGE.removeprefix("Knowledge Base/").removesuffix(".md")


@pytest.fixture
def rotated(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Twelve changes of one page between those of others, in a log that rotation has split into several files."""
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "4096")
    page = vault / PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\ntitle: Kiln glaze\n---\n\n# Kiln glaze\n\nHold at cone 6.\n", encoding="utf-8")
    for day in range(1, 13):
        for other in range(6):
            vault_module.write_log_entry(
                vault, date_iso=f"2026-03-{day:02d}", op="edit",
                rel_path_no_ext=f"Knowledge Base/Notes/Insights/other-{other}", body="Another page changed. " * 8)
        vault_module.write_log_entry(
            vault, date_iso=f"2026-03-{day:02d}", op="edit", rel_path_no_ext=PAGE.removesuffix(".md"), body=f"Change {day}.")
    assert len(list((vault / "Knowledge Base/_archive/logs").glob("log-*.md"))) > 1
    return vault


def _summaries(entries: list[dict[str, str]]) -> list[str]:
    return [entry["summary"] for entry in entries]


WHOLE = [f"Change {day}." for day in range(12, 0, -1)]


def test_the_history_of_a_page_holds_what_rotation_moved_away(rotated: Path) -> None:
    """Defect: a read took the live log alone, so an older change was missing and the reply told of no gap."""
    read = op_read_memory(rotated, path=PAGE, include_history=True)

    assert _summaries(read["history"]) == WHOLE
    assert not {"history_note", "history_more"} & read.keys()


def test_a_long_history_comes_in_parts_that_join_without_a_gap(rotated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_log, "PAGE_CHARS", 45)
    read = op_read_memory(rotated, path=PAGE, include_history=True)
    found, parts = _summaries(read["history"]), 1

    while more := read.get("history_more"):
        assert more in read["history_note"]
        read = op_read_memory(rotated, path=PAGE, include_history=True, continuation=more)
        assert "body" not in read
        found += _summaries(read["history"])
        parts += 1

    assert found == WHOLE and parts > 2


def test_a_part_says_back_to_which_date_it_is_complete(rotated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_log, "MAX_SECONDS", 0.0)
    changes = page_log.read(rotated, PAGE, max_seconds=0.0)

    note = page_log.note(changes, "read_page(...)", since=changes.since)

    assert changes.more and changes.since and changes.since in note
    assert _summaries(changes.entries) == WHOLE[:len(changes.entries)] != WHOLE


def test_a_dropped_entry_is_told_neither_by_a_count_nor_by_a_part(rotated: Path) -> None:
    def keep(entries: list[dict[str, str]]) -> list[dict[str, str]]:
        return [entry for entry in entries if entry["summary"] != "Change 7."]

    first = page_log.read(rotated, PAGE, keep=keep, limit=5)
    second = page_log.read(rotated, PAGE, keep=keep, more=first.more)

    assert _summaries(first.entries + second.entries) == [said for said in WHOLE if said != "Change 7."]


@pytest.mark.parametrize("token", ["h1.", "h1.????", "h1.WyJsb2ctbm9uZS5tZCJd"])
def test_a_token_that_this_history_did_not_give_is_refused(rotated: Path, token: str) -> None:
    with pytest.raises(ValueError, match="continuation"):
        op_read_memory(rotated, path=PAGE, include_history=True, continuation=token)
