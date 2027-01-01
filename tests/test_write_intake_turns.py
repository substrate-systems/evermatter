"""The write intake takes turns between logins (OpenSpec `take-turns-in-write-intake`).

These tests drive the drainer's claim against stored saves of two logins, so each order they assert is the
claim's own: no replay runs, and each claimed save is marked applied as a replay would leave it.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from test_write_intake import _command
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name

from evermatter import auth_sessions, write_intake, write_intake_access
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    local_owner_principal,
)

_NOTE = "Knowledge Base/Notes/Shared plan.md"
#: One call of each declared effect, as an agent sends it.
_APPEND = ("observe_memory", {"action": "add", "path": _NOTE, "content": "- [fact] A queued line #intake"})
_CREATE = ("remember", {"title": "Shared plan"})
_UPDATE = ("edit_memory", {"path": _NOTE, "why": "Corrected the plan."})


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """The stored principals of two signed logins of the owner, A and B."""
    monkeypatch.setattr(auth_sessions, "current_receipt_family", lambda _who: None)
    owner = local_owner_principal(surface="mcp")
    return {
        name: write_intake.principal_record(replace(
            owner, client_binding=ClientBinding("https://issuer.invalid", f"client-{name}"),
            origin_session=OriginSessionBinding(f"login-{name}", "1", "mcp"),
        ))
        for name in ("a", "b")
    }


def _queue(vault: Path, principal: dict, label: str, call: tuple[str, dict] = _APPEND, *, legacy: bool = False) -> str:
    """Store one open save as acceptance does, with the effect acceptance records; return its id.

    `legacy=True` stores it as an earlier release did, with no effect.
    """
    command, arguments = call
    effect = None if legacy else write_intake.turn_effect(_command(command), arguments)
    with write_intake._write(vault, create=True) as conn:
        write_intake._add_turn_effect(conn)
        now = time.time()
        conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at, "
            "turn_effect) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
            (label, command, json.dumps(arguments), json.dumps(principal), now, now, now, effect),
        )
    return label


def _index_scopes(vault: Path) -> None:
    with write_intake._write(vault) as conn:
        while not write_intake_access.ensure_index(conn):
            pass


def _claims(vault: Path, count: int) -> list[str]:
    """Claim `count` saves in turn, marking each applied as its replay would."""
    order = []
    for _ in range(count):
        claim = write_intake._claim_head(vault)
        assert isinstance(claim, write_intake._Claim), claim
        order.append(claim.id)
        with write_intake._write(vault) as conn:
            conn.execute("UPDATE intake SET state = 'applied', owner = NULL WHERE id = ?", (claim.id,))
    return order


@pytest.fixture(autouse=True)
def _fresh_turns(vault: Path):
    write_intake._TURN_AFTER.pop(vault, None)
    yield
    write_intake._TURN_AFTER.pop(vault, None)


def test_one_logins_backlog_holds_another_logins_save_for_one_turn(vault: Path, managers, logins) -> None:
    """Defect: the claim took the oldest save of the whole store, so one login's save waited behind every
    save that another login had queued before it."""
    for number in range(5):
        _queue(vault, logins["a"], f"a{number}")
    _queue(vault, logins["b"], "b0", _CREATE)
    _index_scopes(vault)

    order = _claims(vault, 6)

    assert order.index("b0") <= 1, order
    assert [label for label in order if label.startswith("a")] == [f"a{number}" for number in range(5)]


def test_no_save_runs_before_another_logins_earlier_create(vault: Path, managers, logins) -> None:
    """Defect it guards: with turns alone, login B's save of a page that login A's queued `remember` creates
    ran first and failed as a missing page, after its caller held a queued receipt."""
    _queue(vault, logins["a"], "a-append")
    _queue(vault, logins["a"], "a-create", _CREATE)
    _queue(vault, logins["b"], "b-append")
    _index_scopes(vault)

    assert _claims(vault, 3) == ["a-append", "a-create", "b-append"]


def test_an_append_that_makes_a_collection_is_not_overtaken(vault: Path, managers, logins) -> None:
    """Defect it guards: an `add_record` that makes a collection declares an append, so login B's later add to
    that collection ran first and refused late, as a missing collection."""
    row = {"name": "Desk lamp", "kind": "lamp"}
    _queue(vault, logins["a"], "a-append")
    _queue(vault, logins["a"], "a-new-collection", ("record_memory", {
        "action": "append", "collection": "Home gear", "item": row,
        "new_collection": {"title": "Home gear", "fields": ["name", "kind"]}}))
    _queue(vault, logins["b"], "b-append", ("record_memory", {"action": "append", "collection": "Home gear", "item": row}))
    _index_scopes(vault)

    assert _claims(vault, 3) == ["a-append", "a-new-collection", "b-append"]


def _row_append(**arguments) -> tuple[str, dict]:
    return "record_memory", {"action": "append", "collection": "Home gear", "item": {"name": "Desk lamp"}, **arguments}


#: As `add_record` sends a row with its `sensitivity` argument.
_LABELLED = _row_append(item={"name": "Desk lamp", "sensitivity": ["health"]}, new_fields=["sensitivity"])


def test_a_labelled_row_takes_turns_as_any_new_row(vault: Path, managers, logins) -> None:
    """Defect: the label's own field made the save count as an update, also where the collection has the field, so a
    labelled row waited behind every save of another login and held each one of them."""
    for number in range(3):
        _queue(vault, logins["a"], f"a{number}", _LABELLED)
    _queue(vault, logins["b"], "b0", _LABELLED)
    _index_scopes(vault)

    order = _claims(vault, 4)

    assert order.index("b0") <= 1, order


@pytest.mark.parametrize("ordered", [
    _row_append(item={"name": "Desk lamp", "colour": "red", "sensitivity": ["health"]},
                new_fields=["colour", "sensitivity"]),
    _row_append(item={"name": "Desk lamp", "sensitivity": 3}, new_fields=["sensitivity"]),
    _row_append(item={"name": "Desk lamp", "sensitivity": ["health"]}),
    _row_append(item=None, held="22222222-2222-4222-8222-222222222222"),
], ids=["another-field-too", "no-label", "label-that-needs-the-field", "held-row"])
def test_a_row_whose_save_depends_on_the_fields_keeps_strict_order(vault: Path, managers, logins, ordered) -> None:
    """Which of the two saves ran first would decide whether the collection has the field that the row needs."""
    _queue(vault, logins["a"], "a0", _LABELLED)
    _queue(vault, logins["a"], "a1", _LABELLED)
    _queue(vault, logins["b"], "b0", ordered)
    _queue(vault, logins["a"], "a2", _LABELLED)
    _index_scopes(vault)

    assert _claims(vault, 4) == ["a0", "a1", "b0", "a2"]


@pytest.mark.parametrize("labelled_first", [True, False])
def test_the_order_of_two_logins_rows_changes_nothing_but_their_order(tmp_path, labelled_first) -> None:
    """The proof behind the turn: a plain and a labelled row, and two labelled ones, end the same in either order."""
    from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text

    from evermatter import records
    from evermatter.record_memory import record_memory

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Log\n")
    records.create_collection(tmp_path, manifest_path(), manifest_text(), why="track gear")
    label = {"new_fields": ["sensitivity"]}
    saves = [(KEY, {"title": "One"}, {}), (OTHER, {"title": "Two", "sensitivity": ["health"]}, label),
             (OTHER.replace("2", "3"), {"title": "Three", "sensitivity": ["identity"]}, label)]
    for key, item, more in reversed(saves) if labelled_first else saves:
        assert record_memory(tmp_path, "append", collection=CID, item=item, item_key=key, why="add it", **more)[
            "outcome"] == "committed"
    rows = record_memory(tmp_path, "query", collection=CID)["rows"]
    assert {row["title"]: row.get("sensitivity") for row in rows} == {
        "One": None, "Two": ["health"], "Three": ["identity"]}
    declared = records.manifest_text(tmp_path, records.record_governance.resolve_collection(tmp_path, CID))
    assert "sensitivity" in declared


def test_an_append_that_pins_its_page_version_is_not_overtaken(vault: Path, managers, logins) -> None:
    """Defect it guards: an append that pins its page's hash refuses as stale, with no retry, when another
    login's later append to that page runs first."""
    pinned = ("observe_memory", {**_APPEND[1], "expected_hash": "sha256:invented"})
    _queue(vault, logins["a"], "a-append")
    _queue(vault, logins["a"], "a-pinned", pinned)
    _queue(vault, logins["b"], "b-append")
    _index_scopes(vault)

    assert _claims(vault, 3) == ["a-append", "a-pinned", "b-append"]


def test_an_update_never_runs_before_another_logins_earlier_save(vault: Path, managers, logins) -> None:
    """Defect it guards: an edit that runs before another login's earlier save can make that save's guard
    stale, or edit text that the earlier save was about to change."""
    _queue(vault, logins["a"], "a0")
    _queue(vault, logins["a"], "a1")
    _queue(vault, logins["b"], "b-edit", _UPDATE)
    _index_scopes(vault)

    assert _claims(vault, 3) == ["a0", "a1", "b-edit"]


def test_a_save_accepted_by_an_earlier_release_keeps_strict_order(vault: Path, managers, logins) -> None:
    """Defect it guards: a save with no recorded effect could depend on anything; a later save of another
    login must not overtake it."""
    _queue(vault, logins["a"], "a-append")
    _queue(vault, logins["a"], "a-legacy", legacy=True)
    _queue(vault, logins["b"], "b-create", _CREATE)
    _index_scopes(vault)

    assert _claims(vault, 3) == ["a-append", "a-legacy", "b-create"]


def test_a_store_without_the_scope_index_drains_in_acceptance_order(vault: Path, managers, logins) -> None:
    """Defect it guards: turns read the receipt-scope projection; a store whose projection is still being
    built must not claim from a partial view of who is waiting."""
    _queue(vault, logins["a"], "a0")
    _queue(vault, logins["a"], "a1")
    _queue(vault, logins["b"], "b0", _CREATE)

    assert _claims(vault, 3) == ["a0", "a1", "b0"]


def test_two_held_saves_each_give_up_on_their_own_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: the head wait kept one entry, so two logins' busy saves claimed in turn restarted each other's
    wait and neither ever gave up."""
    clock = [1000.0]
    monkeypatch.setattr(write_intake.time, "monotonic", lambda: clock[0])
    wait = write_intake._HeadWait()
    first, second = (replace(_claim_of("a"), id=name) for name in ("a", "b"))

    for _ in range(3):
        wait.held_for(first)
        clock[0] += 10
        wait.held_for(second)
        clock[0] += 10

    assert wait.held_for(first) == 60
    assert wait.held_for(second) == 50


def test_a_held_save_whose_attempts_are_far_apart_still_gives_up_after_the_head_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the head wait dropped a held save's own entry once two of its attempts were more than
    twice the head wait apart, so its wait restarted at every attempt and the save never gave up."""
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    clock = [1000.0]
    monkeypatch.setattr(write_intake.time, "monotonic", lambda: clock[0])
    wait, claim = write_intake._HeadWait(), _claim_of("a")

    assert wait.held_for(claim) == 0
    clock[0] += 3  # a slow replay: more than twice the head wait later
    assert wait.held_for(claim) >= write_intake.head_wait_seconds()


def test_a_failing_refusal_lookup_ends_only_its_own_save(vault: Path) -> None:
    """Defect: the lookup count kept one save per vault, so two saves whose lookups failed in turn reset each
    other's count and neither reached the limit."""
    limit = write_intake._REFUSAL_LOOKUP_ERROR_LIMIT
    try:
        verdicts = []
        for _ in range(limit):
            verdicts.append(write_intake._refusal_lookup_keeps_failing(vault, "a", 0))
            write_intake._refusal_lookup_keeps_failing(vault, "b", 0)
    finally:
        write_intake._REFUSAL_LOOKUP_ERRORS.pop(vault, None)

    assert verdicts == [False] * (limit - 1) + [True]


def test_a_claim_reads_the_same_number_of_steps_behind_a_longer_backlog(
    vault: Path, tmp_path: Path, managers, logins, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect it guards: a turn that found each login's head by scanning its saves would cost more with every
    queued save, exactly while the queue is long."""
    real_write = write_intake._write

    def steps_of_one_claim(backlog: int) -> int:
        root = tmp_path / f"vault-{backlog}"
        root.mkdir()
        for number in range(backlog - 1):
            _queue(root, logins["a"], f"a{number}")
        _queue(root, logins["b"], "b0", _CREATE)
        _index_scopes(root)
        steps = [0]

        @contextmanager
        def counted(vault_root, **options):  # noqa: ANN001, ANN003, ANN202
            with real_write(vault_root, **options) as conn:
                conn.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 1)
                try:
                    yield conn
                finally:
                    conn.set_progress_handler(None, 1)

        monkeypatch.setattr(write_intake, "_write", counted)
        try:
            assert isinstance(write_intake._claim_head(root), write_intake._Claim)
        finally:
            monkeypatch.setattr(write_intake, "_write", real_write)
        return steps[0]

    assert steps_of_one_claim(250) == steps_of_one_claim(300)


def _claim_of(label: str) -> write_intake._Claim:
    return write_intake._Claim(id=label, command="remember", arguments={}, principal={}, surface=None, attempts=1,
                               generation=0, origin=None, origin_ttl=None)
