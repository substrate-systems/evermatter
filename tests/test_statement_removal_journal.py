"""The page journal of a single store loses the words and keeps its rule against changes."""
# ruff: noqa: F811 - a test names the imported fixture that it asks for

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from statement_removal_memory import (  # noqa: F401 - pytest finds fixtures by name
    INSIGHTS,
    SENTENCE,
    WORDS,
    coordinator_url,
    memory,
    served,
    stored,
    vault,
    writer,
)

from evermatter.collection_store import connection
from evermatter.statement_removal import journal, pages
from evermatter.statement_removal.report import KEPT_LETTERS, Outcome
from evermatter.vault_store import derivation

in_a_store = pytest.mark.parametrize("memory", ["store"], indirect=True)
DONE = Outcome(journal.PLACE, "done")
COLUMNS = "seq, revision, path, from_path, operation, origin, reason, sha256, at"


def _rows(memory) -> list[tuple]:
    with closing(connection.open_reader(connection.store_path(memory.root))) as reader:
        return list(reader.execute(f"SELECT {COLUMNS} FROM store_audit ORDER BY seq"))


def _rules(memory) -> list[tuple]:
    with closing(connection.open_reader(connection.store_path(memory.root))) as reader:
        return list(reader.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' ORDER BY name"))


@in_a_store
def test_the_journal_follows_a_renamed_page_and_names_no_deleted_one(memory):
    stays = memory.note(f"{WORDS} plan", f"The keel holds. {SENTENCE}")
    goes = memory.note(f"{WORDS} race", SENTENCE)
    memory.edit(stays, "keel holds", "keel is firm", why=f"{WORDS}, so the keel matters",
                relation_disposition="reviewed_none", relation_review_reason="Nothing fits yet")
    progress = pages.Progress()
    memory.remove(*memory.cuts(stays), memory.whole(goes), progress=progress)
    before, rules = _rows(memory), _rules(memory)
    assert [found for found in memory.holding(WORDS) if found.startswith("journal:")]

    cleaned = journal.clean(memory.root, pages.Wordings([WORDS]), progress)

    after = _rows(memory)
    assert cleaned == [DONE]
    assert memory.holding(WORDS) == []
    new = f"{INSIGHTS}/plan.md"
    for old, now in zip(before, after, strict=True):
        assert (old[0], old[1], old[4], old[5], old[7:]) == (now[0], now[1], now[4], now[5], now[7:])
        for was, path in ((old[2], now[2]), (old[3], now[3])):
            if was == stays:
                assert path == new
            elif was is not None and WORDS in was:
                assert path == "removed on request"
            else:
                assert path == was
    assert _rules(memory) == rules
    assert journal.clean(memory.root, pages.Wordings([WORDS]), progress) == [DONE]


@in_a_store
def test_a_longer_name_in_a_reason_stays_and_is_named(memory):
    memory.note("Keel plan", "The keel holds.")
    memory.settle()
    with memory.writer.handle.transaction(collection_free=True) as tx:
        tx.execute("INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) SELECT revision, "
                   "path, operation, origin, sha256, 'John Smithson asked, not John Smith', at FROM store_audit "
                   "ORDER BY seq DESC LIMIT 1")

    [left] = journal.clean(memory.root, pages.Wordings(["John Smith"]), pages.Progress())

    assert (left.state, left.need, left.letters_only) == ("stays", f"in 1 entries {KEPT_LETTERS}", True)
    assert [row[6] for row in _rows(memory) if "Smith" in str(row)] == [
        "John Smithson asked, not removed on request"]


@in_a_store
def test_the_journal_still_refuses_a_change_after_it_was_cleaned(memory):
    rel = memory.note(f"{WORDS} plan", f"The keel holds. {SENTENCE}")
    progress = pages.Progress()
    memory.remove(*memory.cuts(rel), progress=progress)
    journal.clean(memory.root, pages.Wordings([WORDS]), progress)

    with pytest.raises(sqlite3.DatabaseError), memory.writer.handle.transaction(collection_free=True) as tx:
        tx.execute("UPDATE store_audit SET reason = 'other'")


@in_a_store
def test_an_entry_waits_until_every_follower_has_read_it(memory, monkeypatch):
    rel = memory.note(f"{WORDS} plan", f"The keel holds. {SENTENCE}")
    progress = pages.Progress()
    with monkeypatch.context() as behind:
        behind.setattr(type(memory), "settle", lambda _self: None)
        memory.remove(*memory.cuts(rel), progress=progress)
    owed = _rows(memory)

    first = journal.clean(memory.root, pages.Wordings([WORDS]), progress)

    [held] = first
    waiting = [row for row in _rows(memory) if WORDS in str(row)]
    assert (held.state, held.need) == (
        "open", f"{len(waiting)} entries wait until every follower has read them")
    assert waiting and set(waiting) <= set(owed)
    memory.settle()
    assert derivation.drain(memory.root, memory.writer) is not False
    second = journal.clean(memory.root, pages.Wordings([WORDS]), progress)
    assert second == [DONE] and memory.holding(WORDS) == []


@pytest.mark.parametrize("memory", ["files"], indirect=True)
def test_a_memory_of_files_has_no_page_journal(memory):
    assert journal.clean(memory.root, pages.Wordings([WORDS]), pages.Progress()) == [DONE]


@in_a_store
def test_an_outside_edit_with_the_words_that_waits_for_a_choice_is_named(memory):
    rel = memory.note("Keel plan", f"The keel holds. {SENTENCE}")
    quiet = memory.note("Quay", "The quay is stone.")
    marks = memory.cuts(rel)
    for page in (rel, quiet):
        path = memory.root / page
        path.write_text(path.read_text(encoding="utf-8") + "\nTide.\n", encoding="utf-8")
        with memory.writer.handle.transaction(collection_free=True) as tx:
            tx.execute("INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', '2026-07-15')", (page,))

    report = memory.remove(*marks)

    assert SENTENCE not in memory.text(rel)
    assert [found["place"] for found in report.waiting] == [rel]
    assert report.outcome == "The removal is not finished: run it again."
