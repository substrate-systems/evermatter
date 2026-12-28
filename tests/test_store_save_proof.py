"""The store says that a save is saved exactly when it holds the save, wherever the save ends.

Each command whose whole effect is one transaction is stopped at the real COMMIT of its own transaction: the process
ends directly before it or after it, or an error ends the transaction. The store is then read alone, and the same call
is sent again. The stop looks at what the transaction holds, and at nothing that the product says about the save.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hard_kill import KILLED
from test_collection_store_writer import CID, create, store  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_store_second_writer import Process, arranged, refusal, serve, template  # noqa: F401

from evermatter import state_paths, writer_lease
from evermatter import structured_collections as collections
from evermatter.collection_store import connection

TEXT = "Kelp was counted along the breakwater."
WHY = "An invented count of the kelp."
ALONE = "An invented remark stands alone."
DELIVERIES = "Records/Harbor deliveries/_collection.md"
PAGE = "SELECT CAST(body AS TEXT) FROM store_pages WHERE instr(CAST(body AS TEXT), ?)"
EVENT = "SELECT why FROM txns WHERE why = ?"
#: The answer for a save that is stored and whose reply was lost: it says so, and not to send the save again.
LOST_REPLY = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"


@dataclass(frozen=True)
class Save:
    """The call of one command, and what finds its text in the store, once for each time that it was made."""

    arguments: dict[str, Any]
    found_by: str = PAGE
    text: str = TEXT


SAVES = {
    "create_note": Save({
        "title": "Kelp survey", "type": "insight", "project": "harbor", "unlinked_reason": ALONE,
        "content": f"An invented survey.\n\n## Observations\n- [finding] {TEXT} #harbor"}),
    "edit_note": Save({
        "note": "Harbor tide log", "action": "replace_text", "old_text": "Tides were logged",
        "new_text": f"{TEXT} Tides were logged", "why": WHY, "unlinked_reason": ALONE}),
    "add_observation": Save({
        "note": "Harbor tide log", "category": "finding", "text": TEXT,
        "links": [{"relation": "supports", "page": "Lighthouse keeper roster"}]}),
    "add_record": Save({
        "collection": DELIVERIES, "why": WHY,
        "item": {"item": "kelp", "date": "2026-02-10", "quantity": 2}}, EVENT, WHY),
    "edit_record": Save({"collection": DELIVERIES, "changes": {"quantity": 7}, "why": WHY}, EVENT, WHY),
}


def in_store(root: Path, sql: str, *arguments: Any) -> list[tuple]:
    """Rows of the store's own file, past every process that serves it."""
    file = root / "state" / state_paths.vault_state_key(root / "vault") / connection.STORE_FILENAME
    with closing(sqlite3.connect(file)) as held:
        return held.execute(sql, arguments).fetchall()


def copies(root: Path, save: Save) -> int:
    return sum(held.count(save.text) for (held,) in in_store(root, save.found_by, save.text))


def proven(root: Path) -> set[str]:
    return {key for (key,) in in_store(
        root, "SELECT key FROM store_meta WHERE key GLOB 'core.outcome.*' AND value = 'saved'")}


def is_refused(reply: dict[str, Any]) -> bool:
    """Whether ``reply`` says that nothing was saved: with a code, or with the error of the store as it stands."""
    if isinstance(reply["reply"], str):
        return reply["error"]
    return refusal(reply) not in (None, LOST_REPLY)


def sent(service: Process, call: tuple) -> Any:
    """The answer to ``call``. A client sends a save again that a process refuses until it is warm."""
    for _again in range(300):
        reply = service.ask("call", *call)
        if refusal(reply) != "MUTATION_WARMING":
            break
        assert service.ask("settle")
    return reply


@pytest.mark.timeout(600)
@pytest.mark.parametrize("ends", ["before", "after", "error"])
@pytest.mark.parametrize("tool", SAVES)
def test_a_save_that_stops_at_its_commit_is_proven_by_the_store_and_made_once(template, tool, ends):  # noqa: F811
    """The next call hears what the store holds: a save that stands is answered as saved, and any other is made then."""
    save = SAVES[tool]
    with arranged(template) as (root, url):
        service = serve(root, url)
        try:
            arguments = dict(save.arguments)
            if tool == "edit_record":
                held = service.ask("call", "query_records", {"collection": "Harbor deliveries"})["reply"]
                arguments["record"] = held["rows"][0]["id"]
            call = (tool, arguments, f"kelp-{tool}")
            assert service.ask("settle")
            before = proven(root)
            assert service.ask("cut", ends, save.found_by, save.text)
            if ends == "error":
                assert is_refused(service.ask("call", *call))
            else:
                with pytest.raises(AssertionError):
                    service.ask("call", *call)
                assert service.child.wait(60) == KILLED
            stands, said = copies(root, save), len(proven(root) - before)
            if ends != "error":
                service = serve(root, url)
            answers = [refusal(sent(service, call)) for _ in range(2)]
            assert copies(root, save) == 1, "the save is there once"
            assert set(answers) <= ({None, LOST_REPLY} if ends == "after" else {None}), answers
        finally:
            service.child.kill()
            service.child.wait(60)
        assert stands == (ends == "after")
        assert said == stands, "the store calls a save saved that it does not hold, or holds one that it does not name"
        assert len(proven(root) - before) == 1, "one save has one token that says so"


# --- the row of a record beside its event ---------------------------------------------------------


@pytest.fixture
def claims(tmp_path):
    return writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")


def outcomes(held: Any) -> list[str]:
    return sorted(value for (value,) in held.connection.execute(
        "SELECT value FROM store_meta WHERE key GLOB 'core.outcome.*'"))


def events(held: Any) -> int:
    """How many changes of its records the store holds. The new collection is one."""
    return held.connection.execute("SELECT count(*) FROM txns").fetchone()[0]


def held_back(held: Any) -> int:
    return held.connection.execute("SELECT count(*) FROM held_candidates").fetchone()[0]


def add(claims: writer_lease.IdempotencyStore, held: Any, item: dict[str, Any], key: str = "delivery") -> Any:
    """Add ``item`` as `add_record` does: one attempt of one claim, whose whole effect is one transaction."""
    from evermatter import save_settle, save_token

    def leaf() -> Any:
        save_token.whole()
        return held.append_record(CID, item=item, why=WHY)

    def settle(token: str) -> save_settle.Settled:
        with held.handle.transaction(collection_free=True) as tx:
            tx.execute("INSERT INTO store_meta(key, value) VALUES (?, 'cancelled') ON CONFLICT(key) DO NOTHING",
                       (save_settle.OUTCOME + token,))
            (said,) = tx.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.OUTCOME + token,)).fetchone()
        return save_settle.Settled(token, said == save_settle.SAVED)

    return claims.run(key, "digest", leaf, settle=settle)


def test_a_refused_record_that_keeps_only_its_candidate_is_not_saved(store, claims):  # noqa: F811
    """The outcome speaks for the record, not for its candidate, so the next call makes the record."""
    create(store)
    with pytest.raises(collections.CollectionError, match="SCHEMA_FIELD_TYPE"):
        add(claims, store, {"title": "One", "count": "invalid"})
    assert (held_back(store), events(store), outcomes(store)) == (1, 1, [])
    add(claims, store, {"title": "One", "count": 1}, key="another delivery")
    assert (events(store), outcomes(store)) == (2, ["saved"])


def test_an_error_that_ends_the_transaction_leaves_neither_record_nor_outcome(store, claims, monkeypatch):  # noqa: F811
    """The outcome is written inside the record's transaction or not at all."""
    from evermatter.collection_store import chain

    create(store)
    usual = chain.recorded_head

    def ends(held: Any) -> Any:
        monkeypatch.setattr(chain, "recorded_head", usual)
        assert held.in_transaction
        held.execute("ROLLBACK")
        return usual(held)

    monkeypatch.setattr(chain, "recorded_head", ends)
    with pytest.raises(Exception) as stopped:
        add(claims, store, {"title": "One", "count": 1})
    assert getattr(stopped.value, "code", None) == "MUTATION_OUTCOME_UNKNOWN"
    assert (events(store), outcomes(store)) == (1, [])
    add(claims, store, {"title": "One", "count": 1})
    assert (events(store), outcomes(store)) == (2, ["cancelled", "saved"])


def test_a_save_whose_token_is_cancelled_before_its_transaction_writes_nothing(store, claims, monkeypatch):  # noqa: F811
    """A save may stand still between its claim and its transaction while another process settles it. When it goes on,
    it writes nothing, and the next call has a token of its own."""
    from evermatter import save_settle, save_token

    create(store)
    usual, spent = save_token.reserve, []

    def settled_meanwhile() -> None:
        usual()
        spent.append(claims.open_token("delivery"))
        with store.handle.transaction(collection_free=True) as tx:
            tx.execute("INSERT INTO store_meta(key, value) VALUES (?, 'cancelled')", (save_settle.OUTCOME + spent[-1],))

    with monkeypatch.context() as slow:
        slow.setattr(save_token, "reserve", settled_meanwhile)
        for _attempt in range(2):
            with pytest.raises(Exception) as stopped:
                add(claims, store, {"title": "One", "count": 1})
            assert getattr(stopped.value, "code", None) == "MUTATION_ACKNOWLEDGEMENT_PENDING"
            assert events(store) == 1
    assert None not in spent and len(set(spent)) == 2, spent
    add(claims, store, {"title": "One", "count": 1})
    assert (events(store), outcomes(store)) == (2, ["cancelled", "cancelled", "saved"])


def test_each_new_record_has_a_row_of_its_own_and_an_equal_one_has_none(store, claims):  # noqa: F811
    """A row says that its transaction saved a record. An equal record under another key is the one that stands, so
    that call writes nothing and its token has no row."""
    create(store)
    for title, key in (("One", "one delivery"), ("Two", "another delivery"), ("One", "one delivery")):
        add(claims, store, {"title": title, "count": 1}, key=key)
    assert (events(store), outcomes(store)) == (3, ["saved", "saved"])
    assert add(claims, store, {"title": "One", "count": 1}, key="a third delivery")["outcome"] == "replayed"
    assert (events(store), outcomes(store)) == (3, ["saved", "saved"])


def test_no_second_transaction_begins_inside_a_save(store, claims, monkeypatch):  # noqa: F811
    """Everything inside a save is committed with it."""
    from evermatter.collection_store import chain

    create(store)
    usual, refused = chain.recorded_head, []

    def begins(held: Any) -> Any:
        try:
            with store.handle.transaction(collection_free=True):
                refused.append(None)
        except Exception as error:  # noqa: BLE001 - the test names it below
            refused.append(type(error).__name__)
        assert held.in_transaction, "the attempt ended the save's own transaction"
        return usual(held)

    monkeypatch.setattr(chain, "recorded_head", begins)
    add(claims, store, {"title": "One", "count": 1})
    assert refused and None not in refused
    assert (events(store), outcomes(store)) == (2, ["saved"])


@pytest.mark.parametrize(("tool", "wire", "whole"), [
    ("create_note", {"title": "Kelp survey"}, True),
    ("create_note", {"title": "Kelp survey", "files": ["survey.bin"]}, False),
    ("add_observation", {"note": "Harbor tide log"}, True),
    ("edit_note", {"note": "Harbor tide log", "action": "replace_text"}, True),
    ("edit_note", {"note": "Harbor tide log", "action": "move"}, False),
    ("add_record", {"item": {}}, True),
    ("add_record", {"item": {}, "new_collection": {"title": "Harbor deliveries"}}, False),
    ("edit_record", {"changes": {}}, True),
    ("save_episode", {"subject": "Kelp survey"}, False),
    (None, {}, False),
])
def test_only_a_command_that_is_one_transaction_gets_a_token_here(tool, wire, whole):
    """A token speaks for one transaction, so a command that has more of them gets none here."""
    from evermatter import save_route

    assert save_route._is_whole(tool, wire) is whole
