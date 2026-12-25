"""A refused save whose content stands in the vault is closed without a later save (decision 21).

Each case refuses a save, lets a correction land while the write that settles the refused row fails, as before that
rule existed, and then runs the pass. The refused save stays listed unless the vault holds exactly what it would save.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_late_settle import _settles_too_slowly
from test_write_intake_notice import _counts, _end_every_grace, _notice_for
from test_write_intake_supersede import (
    _LATHE,
    _TOOLS,
    _as_previous_release,
    _kept_rows,
    _open_kept,
    _page,
    _tool_row,
    _unsettled,
)
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    observe_memory,
    readiness,
    semantic_index,
    warmup,
    write_intake,
    write_intake_standing,
    write_intake_sweep,
    write_intake_target,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.governance.principal import local_owner_principal, request_scope

_CLOSED, _STILL_OPEN = ("kept", 1, 1), ("kept", 0, 1)



class _Memory:
    """The public tools of a vault, and the files that a pass must leave as they are."""

    def __init__(self, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.vault, self.monkeypatch, self.mcp = vault, monkeypatch, _mcp(monkeypatch)

    def saved(self, tool: str, call: dict) -> dict:
        reply = _mcp_call(self.mcp, tool, call)
        assert "error" not in reply, reply
        return reply

    def refused(self, tool: str, call: dict) -> str:
        error = _mcp_call(self.mcp, tool, call)["error"]
        assert "kept" in error, error
        return error["kept"]["ref"]

    def corrected(self, tool: str, call: dict) -> dict:
        """The save lands, and the write that would close the refused row runs out of its bound."""
        with _settles_too_slowly(self.monkeypatch):
            return self.saved(tool, call)

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.vault.rglob("*") if path.is_file()}

    def run_pass(self) -> int:
        before = self.files()
        closed = write_intake_standing.settle_standing(self.vault)
        assert self.files() == before  # the pass writes nothing to the vault
        return closed

    def stands(self) -> bool:
        """Whether the pass closes the one refused save, which keeps its input either way."""
        assert _kept_rows(self.vault) == [_STILL_OPEN]
        closed = self.run_pass()
        assert _kept_rows(self.vault) == [_CLOSED if closed else _STILL_OPEN]
        return bool(closed)

    def statement(self, text: str) -> str:
        """The id under which a page read lists the statement."""
        path = next(self.vault.rglob("Ladder.md")).relative_to(self.vault).as_posix()
        units = semantic_index.selected_parent_index_state(self.vault, path).document.units
        return next(observe_memory.unit_id(unit) for unit in units if unit.content == text)


@pytest.fixture
def memory(vault: Path, monkeypatch: pytest.MonkeyPatch) -> _Memory:
    return _Memory(vault, monkeypatch)


# ---- a row of a collection

_NEW = {**_TOOLS, "new_collection": {"natural_key": ["tool", "bought"]}}
_PRICE = {"price": {"value": 900, "unit": "GBP"}}


@pytest.mark.parametrize(("landed", "stands"), [
    ({"price_gbp": 900}, True),
    ({"price_paid": {"value": 900, "unit": "kg"}}, False),
    ({"price_limit": 900}, False),
    ({"price_gbp": 950}, False),
    ({"price_gbp": 900, "seller": "Oda"}, False),
    ({}, False),
], ids=["unit-in-the-name", "another-unit", "no-unit", "another-number", "another-seller", "left-out"])
def test_a_first_row_refused_for_its_unit_closes_when_the_row_holds_the_number_and_the_unit(
    memory: _Memory, landed: dict, stands: bool,
) -> None:
    """Defect: a row that landed with its unit in the field's name before the settling rule existed left its refused
    save listed for good."""
    ref = memory.refused("add_record", {**_NEW, "item": {**_LATHE, **_PRICE}})
    memory.corrected("add_record", {**_NEW, "item": {**_LATHE, **landed}})

    assert memory.stands() is stands
    assert "redeem" in write_intake.read(memory.vault, ref)["queued_write"]


@pytest.mark.parametrize(("sent", "stands"), [
    ({"item": {**_LATHE, "note": "second hand"}}, True),
    ({"item": {**_LATHE, "note": "second hand"}, "new_collection": {"natural_key": ["tool", "bought"]}}, True),
    ({"item": {**_LATHE, "note": "second hand", "colour": None}}, False),
    ({"item": {**_LATHE, "note": "as new"}}, False),
    ({"item": {**_LATHE, "tool": "Saw"}}, False),
    ({"item": {"tool": "Lathe", "seller": "Tamlin"}}, False),
    ({"item": {**_LATHE}, "body": "Bought at a fair."}, False),
    ({"item": {**_LATHE}, "effective_at": "2026-03-02"}, False),
    ({"item": {**_LATHE}, "options": {"references": {"seller": "People"}}}, False),
], ids=["same-values", "collection-exists-by-now", "a-field-that-no-row-has", "another-value", "another-row",
        "no-natural-key", "a-text", "a-date", "a-reference"])
def test_an_add_closes_only_when_its_row_holds_every_value(memory: _Memory, sent: dict, stands: bool) -> None:
    _tool_row(memory.mcp)
    _refused_by_the_leaf(memory, "add_record", {**_TOOLS, **sent})

    assert memory.stands() is stands


def _refused_by_the_leaf(memory: _Memory, tool: str, call: dict) -> str:
    """Refuse a call that the tool itself would take, as a full disk or a busy vault does."""
    from evermatter import writer_lease
    from evermatter.cli_ops import OpError

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise OpError("SAVE_REFUSED_HERE", "The save is refused.", details={"committed": False})

    with memory.monkeypatch.context() as patch:
        patch.setattr(writer_lease.LeaseManager, "commit_lease", refuse, raising=False)
        patch.setattr(writer_lease.LeaseManager, "invoke", refuse)
        return memory.refused(tool, call)


@pytest.mark.parametrize(("sent", "landed", "stands"), [
    ({"changes": {"seller": "Oda"}}, {"changes": {"seller": "Oda"}}, True),
    ({"changes": '{"seller": "Oda"}'}, {"changes": {"seller": "Oda"}}, True),
    ({"changes": {"seller": "Oda"}}, {"changes": {"seller": "Ada"}}, False),
    ({"changes": {"seller": "Oda", "note": None}}, {"changes": {"seller": "Oda", "note": None}}, True),
    ({"changes": {"seller": "Oda", "note": None}}, {"changes": {"seller": "Oda"}}, False),
    ({"changes": {}, "options": {"delete_fields": ["note"]}}, {"changes": {"note": None}}, True),
    ({"changes": {}, "options": {"delete_fields": ["note"]}}, {"changes": {"seller": "Oda"}}, False),
    ({"changes": {"seller": "Oda"}, "body": "Bought at a fair."}, {"changes": {"seller": "Oda"}}, False),
    ({"changes": {"seller": "Oda"}, "effective_at": "2026-03-02"}, {"changes": {"seller": "Oda"}}, False),
    ({"changes": {"seller": "Oda"}, "options": {"corrects": "t-1"}}, {"changes": {"seller": "Oda"}}, False),
], ids=["same-value", "changes-as-text", "another-value", "removed", "still-there", "deleted", "not-deleted",
        "a-text", "a-date", "a-correction"])
def test_a_row_edit_closes_only_when_the_row_holds_each_value_and_lacks_each_removed_field(
    memory: _Memory, sent: dict, landed: dict, stands: bool,
) -> None:
    row = _tool_row(memory.mcp)
    edit = {"collection": _TOOLS["collection"], "record": row["id"], "why": "it changed"}
    _refused_by_the_leaf(memory, "edit_record", {**edit, **sent})
    memory.corrected("edit_record", {**edit, **landed})

    assert memory.stands() is stands


def _as_login(vault: Path, audience: str) -> None:
    """Let the refused save come from another login."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        [(stored,)] = conn.execute("SELECT principal FROM intake WHERE state = 'kept'")
        login = {**json.loads(stored), "audience_id": audience, "administrative_ingress": False}
        conn.execute("UPDATE intake SET principal = ? WHERE state = 'kept'", (json.dumps(login),))


@pytest.mark.parametrize("readable", [True, False])
def test_a_removed_field_that_its_login_may_not_read_stays_open(memory: _Memory, readable: bool) -> None:
    """A row shows a field that it lacks and one that is withheld alike, so only a login that may read it can tell."""
    row = _tool_row(memory.mcp)
    edit = {"collection": _TOOLS["collection"], "record": row["id"], "why": "it changed", "changes": {"note": None}}
    _refused_by_the_leaf(memory, "edit_record", edit)
    memory.corrected("edit_record", edit)
    if not readable:
        real = write_intake_target.find_row

        def withheld(root: Any, custody: Any, leaf: Any, columns: list[str] | None) -> Any:
            if columns is not None:  # as a query that names a withheld field answers
                raise ValueError("field is not available")
            return real(root, custody, leaf, columns)

        memory.monkeypatch.setattr(write_intake_target, "find_row", withheld)

    assert memory.stands() is readable


# ---- a new statement of a page

_BLUE = {"note": "Ladder", "category": "fact", "text": "The ladder is blue.", "unlinked_reason": "a page of its own"}


@pytest.mark.parametrize(("sent", "landed", "stands"), [
    ({"kind": "no such kind"}, {}, True),
    ({"kind": "no such kind"}, {"kind": "hypothesis"}, True),
    ({"kind": "no such kind"}, {"category": "finding"}, False),
    ({"kind": "no such kind", "tags": ["tool"]}, {"tags": ["tool"]}, True),
    ({"kind": "no such kind", "tags": ["tool"]}, {"tags": ["paint"]}, False),
    ({"kind": "no such kind", "tags": ["tool"]}, {}, False),
    ({"kind": "no such kind", "context": "Seen today."}, {"context": "Seen today."}, True),
    ({"kind": "no such kind", "context": "Seen today."}, {}, False),
    ({"kind": "no such kind", "as_of": "2026-03-01"}, {"as_of": "2026-03-01"}, True),
    ({"kind": "no such kind", "as_of": "2026-03-01"}, {"as_of": "2026-09-01"}, False),
    ({"kind": "no such kind"}, {"text": "The ladder is green."}, False),
    ({"kind": "no such kind"}, {"note": "Lamp"}, False),
    ({"as_of": "March"}, {"as_of": "2026-03-01"}, False),
    ({"as_of": "March", "kind": "hypothesis"}, {}, False),
], ids=["refused-label", "corrected-label", "another-category", "same-tag", "another-tag", "missing-tag", "same-context",
        "missing-context", "same-date", "another-date", "another-text", "another-page", "corrected-date",
        "another-label"])
def test_a_fact_closes_only_when_a_statement_of_its_page_has_its_text_and_every_part(
    memory: _Memory, sent: dict, landed: dict, stands: bool,
) -> None:
    """Defect: a fact that landed without the label it was refused for stayed listed as failed for good."""
    _page(memory.mcp)
    memory.saved("create_note", {"title": "Lamp", "content": "# Lamp\n\n## Observations\n\n- [fact] A lamp.\n",
                                 "unlinked_reason": "a page of its own"})
    memory.refused("add_observation", {**_BLUE, **sent})
    memory.corrected("add_observation", {**_BLUE, **landed})

    assert memory.stands() is stands


_LINK = {"page": "Lamp", "relation": "depends_on"}


@pytest.mark.parametrize(("sent", "landed", "stands"), [
    ([_LINK], [_LINK], True),
    ([_LINK], None, False),
    ([_LINK], [{**_LINK, "relation": "supports"}], False),
    ([{**_LINK, "page": "No such page"}], None, False),
], ids=["same-link", "missing-link", "another-relation", "refused-for-the-link"])
def test_a_fact_with_a_link_closes_only_when_the_link_stands(
    memory: _Memory, sent: list, landed: list | None, stands: bool,
) -> None:
    _page(memory.mcp)
    memory.saved("create_note", {"title": "Lamp", "content": "# Lamp\n\n## Observations\n\n- [fact] A lamp.\n",
                                 "unlinked_reason": "a page of its own"})
    fact = {**_BLUE, "kind": "hypothesis"}
    _refused_by_the_leaf(memory, "add_observation", {**fact, "links": sent})
    memory.corrected("add_observation", {**fact, **({"links": landed} if landed else {})})

    assert memory.stands() is stands


def test_a_fact_that_was_replaced_since_stays_open(memory: _Memory) -> None:
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)
    memory.corrected("edit_note", {"action": "supersede_observation", "note": "Ladder", "why": "it was painted",
                                   "span": _BLUE["text"], "text": "The ladder is green."})

    assert not memory.stands()


def test_a_fact_of_a_page_that_its_login_may_not_read_stays_open(memory: _Memory) -> None:
    from test_record_governance import EXTERNAL, _write_scope_and_ceiling_rule

    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)
    _write_scope_and_ceiling_rule(memory.vault, 'paths: ["**/Ladder.md"]')
    _as_login(memory.vault, EXTERNAL)

    assert not memory.stands()


# ---- a changed statement of a page


@pytest.mark.parametrize(("landed", "stands"), [
    ({"text": "The ladder is green."}, True),
    ({"text": "The ladder is green.", "tags": ["paint"]}, True),
    ({"text": "The ladder is red."}, False),
    (None, False),
], ids=["landed", "with-more", "another-text", "not-landed"])
@pytest.mark.parametrize("beside", [{}, {"tags": ["paint"]}], ids=["text", "text-and-tag"])
def test_a_rewrite_in_place_closes_only_when_the_named_statement_holds_it(
    memory: _Memory, landed: dict | None, stands: bool, beside: dict,
) -> None:
    _page(memory.mcp)
    memory.saved("add_observation", _BLUE)
    edit = {"action": "edit_observation", "note": "Ladder", "why": "it was painted",
            "observation": memory.statement(_BLUE["text"])}
    memory.refused("edit_note", {**edit, "text": "The ladder is green.", **beside, "kind": "no such kind"})
    if landed is None:  # the same words in another statement are no change of the named one
        memory.corrected("add_observation", {**_BLUE, "text": "The ladder is green.", **beside})
    else:
        memory.corrected("edit_note", {**edit, **landed})

    assert memory.stands() is (stands and (not beside or landed is not None and "tags" in landed))


@pytest.mark.parametrize("named", ["span", "unit"])
@pytest.mark.parametrize(("lands", "stands"), [("replacement", True), ("new-statement", False), ("another", False)])
@pytest.mark.parametrize("origin", ["tool", "page"])
def test_a_replacement_closes_only_when_it_stands_and_the_replaced_statement_is_current_no_more(
    memory: _Memory, origin: str, lands: str, stands: bool, named: str,
) -> None:
    text = _BLUE["text"]
    if origin == "tool":
        _page(memory.mcp)
        memory.saved("add_observation", _BLUE)
    else:  # a statement that a page was written with has no name of its own until it is replaced
        memory.saved("create_note", {"title": "Ladder", "content": f"# Ladder\n\n## Observations\n\n- [fact] {text}\n",
                                     "unlinked_reason": "a page of its own"})
    edit = {"action": "supersede_observation", "note": "Ladder", "why": "it was painted", "text": "The ladder is green.",
            named: text if named == "span" else memory.statement(text)}
    memory.refused("edit_note", {**edit, "kind": "no such kind"})
    if lands == "new-statement":
        memory.corrected("add_observation", {**_BLUE, "text": edit["text"]})
    else:
        memory.corrected("edit_note", {**edit, **({"text": "The ladder is red."} if lands == "another" else {})})

    assert memory.stands() is stands


# ---- every other save stays open


def test_an_edit_of_a_page_text_stays_open(memory: _Memory) -> None:
    _page(memory.mcp)
    edit = {"action": "replace_text", "note": "Ladder", "old_text": "Who drives?", "new_text": "Tamlin drives.",
            "why": "it is known"}
    _refused_by_the_leaf(memory, "edit_note", edit)
    memory.corrected("edit_note", edit)

    assert not memory.stands()


@pytest.mark.parametrize("changed", [
    "error_code = 'MUTATION_OUTCOME_UNKNOWN'", "file_states = '{}'", "arguments = NULL", "commit_reached = 1",
], ids=["unknown-outcome", "with-files", "without-its-input", "after-its-commit"])
def test_a_row_that_may_have_landed_or_holds_more_than_its_values_stays_open(memory: _Memory, changed: str) -> None:
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)
    with sqlite3.connect(write_intake.store_path(memory.vault)) as conn:
        conn.execute(f"UPDATE intake SET {changed} WHERE state = 'kept'")

    assert memory.run_pass() == 0
    assert _open_kept(memory.vault) == 1


@pytest.mark.parametrize("meanwhile", ["redeeming", "refused again", "dismissed"])
def test_a_row_that_changes_while_the_pass_reads_its_target_is_left_alone(memory: _Memory, meanwhile: str) -> None:
    """The pass reads the vault outside the intake's lock, so a redeem can take the row in between."""
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)
    real = write_intake_standing.stands
    change = {"redeeming": "state = 'redeeming'", "refused again": "updated_at = updated_at + 1",
              "dismissed": "arguments = NULL"}[meanwhile]

    def changed_meanwhile(*args: Any) -> bool:
        found = real(*args)
        with sqlite3.connect(write_intake.store_path(memory.vault)) as conn:
            conn.execute(f"UPDATE intake SET {change} WHERE state = 'kept'")
        return found

    memory.monkeypatch.setattr(write_intake_standing, "stands", changed_meanwhile)

    assert memory.run_pass() == 0
    with sqlite3.connect(write_intake.store_path(memory.vault)) as conn:
        assert conn.execute("SELECT superseded_at FROM intake").fetchall() == [(None,)]


def test_a_target_that_cannot_be_read_in_time_is_asked_again_by_the_next_pass(memory: _Memory) -> None:
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)
    with memory.monkeypatch.context() as slow:
        slow.setattr(write_intake_standing, "ROW_SECONDS", 0.0)
        assert not memory.stands()

    assert memory.stands()


# ---- stores of earlier releases, and when the pass runs


def test_a_store_without_the_kept_columns_is_left_as_it_is(memory: _Memory) -> None:
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    _as_previous_release(memory.vault)

    assert memory.run_pass() == 0
    with sqlite3.connect(write_intake.store_path(memory.vault)) as conn:
        assert "kept_custody" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}


def test_a_vault_without_an_intake_store_gets_none(vault: Path) -> None:
    assert write_intake_standing.settle_standing(vault) == 0
    assert not write_intake.store_path(vault).exists()


def _without_late_columns(vault: Path) -> None:
    """The store as the first release that kept refused saves left it."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        for column in kept._LATE_COLUMNS:  # noqa: SLF001
            for kind, name in conn.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('index', 'trigger') AND sql LIKE ?",
                (f"%{column}%",),
            ).fetchall():
                conn.execute(f"DROP {kind.upper()} {name}")
            conn.execute(f"ALTER TABLE intake DROP COLUMN {column}")


@pytest.mark.parametrize("upgraded", [True, False])
def test_the_saves_that_an_earlier_release_left_open_close_together(
    memory: _Memory, managers, drainer, upgraded: bool,
) -> None:
    """A memory with refused and then corrected saves: two rows, a statement changed in place, a replaced statement and
    an edit of a page's text. All but the last close, and a second pass changes nothing."""
    _page(memory.mcp)
    row = _tool_row(memory.mcp)
    saw = {**_NEW, "collection": "Lent tools", "item": {**_LATHE, "tool": "Saw"}}
    closing = [memory.refused("add_record", {**saw, "item": {**saw["item"], **_PRICE}})]
    memory.corrected("add_record", {**saw, "item": {**saw["item"], "price_gbp": 900}})
    edit = {"collection": _TOOLS["collection"], "record": row["id"], "why": "it changed", "changes": {"seller": "Oda"}}
    closing.append(_refused_by_the_leaf(memory, "edit_record", edit))
    memory.corrected("edit_record", edit)
    for text in ("The lamp is old.", "The lamp is loud."):
        memory.saved("add_observation", {**_BLUE, "text": text})
    changes = [
        {"action": "edit_observation", "observation": memory.statement("The lamp is old."), "text": "The lamp is new."},
        {"action": "supersede_observation", "span": "The lamp is loud.", "text": "The lamp is quiet."},
    ]
    for change in changes:
        call = {**change, "note": "Ladder", "why": "it was mended"}
        closing.append(memory.refused("edit_note", {**call, "kind": "no such kind"}))
        memory.corrected("edit_note", call)
    text_edit = {"action": "replace_text", "note": "Ladder", "old_text": "Who drives?", "new_text": "Tamlin drives.",
                 "why": "it is known"}
    stays = _refused_by_the_leaf(memory, "edit_note", text_edit)
    memory.corrected("edit_note", text_edit)
    _without_late_columns(memory.vault)
    if upgraded:
        kept.upgrade_at_start(memory.vault)
    _end_every_grace(memory.vault)
    owner = local_owner_principal(surface="mcp")
    assert {save["ref"] for save in _unsettled(memory.vault)["saves"]} == {*closing, stays}
    assert _counts(_notice_for(memory.vault, owner)) == "5 saves failed; see review."

    assert memory.run_pass() == len(closing)
    assert _kept_rows(memory.vault) == [_CLOSED] * len(closing) + [_STILL_OPEN]
    assert memory.run_pass() == 0

    assert [save["ref"] for save in _unsettled(memory.vault)["saves"]] == [stays]
    assert _counts(_notice_for(memory.vault, owner)) == "1 save failed; see review."


@pytest.mark.parametrize("warm", [True, False])
def test_the_sweep_runs_the_pass_once_the_service_is_warm_and_then_once_a_day(
    memory: _Memory, warm: bool,
) -> None:
    """The first round of the sweep closes the row in a warm service. In a cold one, the round after the warm-up does."""
    ready = [warm]
    memory.monkeypatch.setattr(warmup, "warmup_enabled", lambda: True)
    memory.monkeypatch.setattr(readiness, "required_warm_finished", lambda: ready[0])
    passes: list[int] = []
    real = write_intake_standing._open_rows  # noqa: SLF001
    memory.monkeypatch.setattr(write_intake_standing, "_open_rows", lambda root: passes.append(1) or real(root))
    _page(memory.mcp)
    memory.refused("add_observation", {**_BLUE, "kind": "no such kind"})
    memory.corrected("add_observation", _BLUE)

    class Rounds(threading.Event):
        """The sweep's stop event: it ends the loop after three rounds, and the service is warm from the second on."""

        left = 3
        open_after: list[int] = []

        def wait(self, timeout: float | None = None) -> bool:
            self.open_after.append(_open_kept(memory.vault))
            ready[0] = True
            self.left -= 1
            return self.left == 0

    stop = Rounds()
    stop.open_after = []
    write_intake_sweep.run(memory.vault, stop)

    assert stop.open_after == ([0, 0, 0] if warm else [1, 0, 0])
    assert len(passes) == 1
    now = write_intake_standing.time.monotonic()
    memory.monkeypatch.setattr(write_intake_standing.time, "monotonic",
                               lambda: now + write_intake_standing.PASS_INTERVAL_SECONDS + 1)
    write_intake_standing.settle_when_due(memory.vault, stop)
    assert len(passes) == 2


def test_a_round_that_ran_long_leaves_the_other_rows_to_the_next_round(memory: _Memory) -> None:
    memory.monkeypatch.setattr(write_intake_standing, "_warm", lambda: True)
    memory.monkeypatch.setattr(write_intake_standing, "_open_rows", lambda _root: ["first", "second"])
    asked: list[str] = []
    clock = [0.0]

    def slow(_root: Path, intake_id: str) -> bool:
        asked.append(intake_id)
        clock[0] += write_intake_standing.ROUND_SECONDS
        return False

    memory.monkeypatch.setattr(write_intake_standing, "_settle", slow)
    memory.monkeypatch.setattr(write_intake_standing.time, "monotonic", lambda: clock[0])
    stop = threading.Event()

    write_intake_standing.settle_when_due(memory.vault, stop)
    assert asked == ["first"]
    write_intake_standing.settle_when_due(memory.vault, stop)
    assert asked == ["first", "second"]


# ---- a collection whose rows live in the store


def _sent_as(command: str, code: str | None = "SAVE_REFUSED_HERE", **leaf: Any) -> dict[str, Any]:
    """A refused save as its row holds it."""
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    return {"command": command, "arguments": json.dumps(leaf), "argument_form": "leaf", "surface": None,
            "principal": json.dumps(principal), "error_code": code}


def test_a_row_of_a_store_collection_is_read_from_the_store(store) -> None:  # noqa: F811
    from test_collection_store_writer import create, manifest_path

    from evermatter.collection_store.preview import preview_store

    create(store)
    save = {"action": "append", "collection": manifest_path(), "why": "observe"}

    def stands(**item: Any) -> bool:
        with preview_store(store.root, store.handle):
            return write_intake_standing.stands(store.root, _sent_as("record_memory", **save, item=item))

    assert not stands(title="Quarterly", count=3)
    with request_scope(local_owner_principal(surface="mcp")), preview_store(store.root, store.handle):
        writer_lease.invoke_command(_command("record_memory"), store.root, **save, item={"title": "Quarterly", "count": 3})
    assert stands(title="Quarterly", count=3)
    assert not stands(title="Quarterly", count=4)
    assert not stands(title="Quarterly", count=None)
