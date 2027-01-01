"""A try that did not land is listed only as long as no later save of the same call has landed.

Each case cuts a real process before its commit. The sweep then writes the row that says that nothing was saved, and the
call comes again and lands, before or after the sweep (`write_intake_kept.answer_not_landed`).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from textwrap import dedent

import pytest
from record_fixtures import ledger_item
from test_write_intake import (
    _command,
    _ledger_declaring_a_status,
    _remember_kwargs,
    _send_after_deadline,
    _wait_for_state,
)
from test_write_intake_notice import _login
from test_write_intake_notice import (
    signed_logins as signed_logins,  # noqa: F401 - the fixture, by name
)

from evermatter import (
    save_protocol,
    save_settle,
    write_intake,
    write_intake_access,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

_DIE_BEFORE_THE_COMMIT = dedent(
    """
    import json, os, sys
    from pathlib import Path

    from test_write_intake_notice import _login

    from evermatter import commands, graph_sync, writer_lease
    from evermatter.governance.principal import local_owner_principal, request_scope

    root, tool, sent, login, keyed = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], json.loads(sys.argv[5])
    keep_receipt, log_phase = graph_sync.write_graph_commit_receipt, writer_lease.log_active_mutation_phase
    def die_after_the_receipt(*given, **named):
        keep_receipt(*given, **named)
        os._exit(70)
    def die_at_the_commit(phase, **fields):
        log_phase(phase, **fields)
        if phase == "canonical_commit_started":
            os._exit(70)
    if sys.argv[6] == "receipt":
        graph_sync.write_graph_commit_receipt = die_after_the_receipt
    else:
        writer_lease.log_active_mutation_phase = die_at_the_commit
    command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
    with request_scope(_login(login) if login else local_owner_principal(surface="mcp")):
        writer_lease.invoke_command(command, root, **keyed, **sent)
    """
)
_NOTE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
REMARK = ("observe_memory", {"path": _NOTE, "operation": "add", "category": "operating_constraint",
                             "content": "A lantern needs a second wick"})
KEY, NO_KEY = {"idempotency_key": "the-first-try"}, {"implicit_idempotency_scope": "principal:first"}


def _row(vault: Path) -> tuple[str, dict]:
    return "record_memory", {"action": "append", "collection": _ledger_declaring_a_status(vault), "why": "record an entry",
                             "item": ledger_item(slug="second-wick", status="draft")}


def _die(vault: Path, call: tuple[str, dict], point: str, *, login: str = "", keyed: dict = KEY) -> None:
    """Run the call in its own process, which stops before the ``commit`` or after the ``receipt`` that proves it."""
    tests = Path(__file__).parent
    stopped = subprocess.run(
        [sys.executable, "-c", _DIE_BEFORE_THE_COMMIT, str(vault), call[0], json.dumps(call[1]), login, json.dumps(keyed), point],
        capture_output=True, text=True, check=False, timeout=120,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(Path(write_intake.__file__).parents[1]), str(tests)))})
    assert stopped.returncode == 70, stopped.stdout + stopped.stderr


def _try_and_die(vault: Path, call: tuple[str, dict], *, login: str = "", keyed: dict = KEY) -> None:
    """A try that the save core's token then shows as one that wrote nothing."""
    _die(vault, call, "commit", login=login, keyed=keyed)
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET core_token = ? WHERE arguments IS NOT NULL", (save_protocol.new_token(),))


def _again(vault: Path, call: tuple[str, dict], *, login: str = "", keyed: dict) -> None:
    with request_scope(_login(login) if login else local_owner_principal(surface="mcp")):
        reply = writer_lease.invoke_command(_command(call[0]), vault, **keyed, **call[1])
    assert reply["user_summary"].startswith(("Saved", "Updated", "Added")), reply


def _listed(vault: Path) -> list[tuple[str, str]]:
    """The rows that the person is still told of."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute("SELECT state, error_code FROM intake WHERE state != 'applied' AND superseded_at IS NULL").fetchall()


@pytest.fixture(autouse=True)
def nothing_landed(monkeypatch):
    monkeypatch.setattr(save_settle, "settle", lambda _root, token: save_settle.Settled(token, saved=False))


@pytest.fixture
def no_target(monkeypatch):
    """The sweep runs as the process starts. Its read of a collection then outlasts the bound, and the row names no target."""
    monkeypatch.setattr(write_intake_kept, "_KEY_SHARE", 0.0)


STAYS = [("failed", "SAVE_NOT_LANDED")]
#: A resend under the same key needs no case where it lands first: it takes the dead claim, so the sweep finds none.
SAME = [pytest.param({"keyed": KEY}, {"keyed": KEY}, id="same-key"),
        pytest.param({"keyed": NO_KEY}, {"keyed": NO_KEY}, id="no-key")]
OTHER = [pytest.param({"keyed": KEY}, {"keyed": {"idempotency_key": "the-second-try"}}, id="another-key"),
         pytest.param({"keyed": NO_KEY, "login": "login-a"},
                      {"keyed": {"implicit_idempotency_scope": "principal:second"}, "login": "login-b"}, id="another-login")]


@pytest.mark.parametrize(("first", "second"), [*SAME, *OTHER])
def test_a_save_that_lands_after_the_sweep_closes_the_row(vault: Path, no_target, signed_logins, first, second) -> None:  # noqa: F811
    """Defect: the row had no target, and the landing looked for its own call only among refused and unknown saves. The
    person was told to send again what the vault held. A remark never showed it, because its page is its target."""
    row = _row(vault)
    _try_and_die(vault, row, **first)
    assert write_intake_sweep.sweep(vault) == 1
    assert _listed(vault) == STAYS, "control: the try is told"

    _again(vault, row, **second)

    assert _listed(vault) == []


@pytest.mark.parametrize(("first", "second"), OTHER)
def test_a_save_that_lands_before_the_sweep_leaves_no_row(vault: Path, signed_logins, first, second) -> None:  # noqa: F811
    """Defect: the sweep wrote the row of a dead try after the same save had landed, and nothing looked back."""
    _try_and_die(vault, REMARK, **first)
    _again(vault, REMARK, **second)

    write_intake_sweep.sweep(vault)

    assert not write_intake.store_path(vault).exists() or _listed(vault) == []


@pytest.mark.parametrize("before_the_row", [True, False])
def test_a_save_that_lands_while_the_sweep_files_the_try_leaves_no_row(
        vault: Path, monkeypatch, before_the_row: bool) -> None:
    """Defect: the landing found no row yet, and the sweep had already read that nothing was saved."""
    _try_and_die(vault, REMARK)
    keep = write_intake_kept.keep_with_files

    def beside(*given, **named):
        monkeypatch.setattr(write_intake_kept, "keep_with_files", keep)
        if before_the_row:
            _again(vault, REMARK, keyed={"idempotency_key": "the-second-try"})
        kept = keep(*given, **named)
        if not before_the_row:
            _again(vault, REMARK, keyed={"idempotency_key": "the-second-try"})
        return kept

    monkeypatch.setattr(write_intake_kept, "keep_with_files", beside)
    assert write_intake_sweep.sweep(vault) == 1

    assert _listed(vault) == []


@pytest.mark.parametrize("swept_first", [True, False])
def test_a_row_that_the_queue_saves_closes_the_dead_try(
        vault: Path, no_target, swept_first: bool) -> None:
    """The queue sends the call in its own spelling, under a key of its own."""
    tool, sent = _row(vault)
    _try_and_die(vault, (tool, sent))
    if swept_first:
        assert write_intake_sweep.sweep(vault) == 1
        assert _listed(vault) == STAYS
    write_intake.start(vault)
    try:
        _again(vault, REMARK, keyed={"idempotency_key": "time-to-spare"})  # a save without time cannot prepare the intake
        for _attempt in range(50):
            try:
                receipt = _send_after_deadline(_command(tool), vault, sent)
                break
            except OpError as error:  # the queue has the intake open
                assert error.code == "MUTATION_BUSY", error
                time.sleep(0.05)
        else:
            raise AssertionError("the intake never took the save")
        assert receipt["state"] == "queued", receipt
        _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    finally:
        write_intake.stop(vault)

    write_intake_sweep.sweep(vault)

    assert _listed(vault) == []


def test_a_landing_whose_process_died_too_closes_the_earlier_try(vault: Path, monkeypatch, no_target) -> None:
    """Defect: nobody closes the first try where the process of the second one died between its commit and its answer."""
    _try_and_die(vault, REMARK)
    assert write_intake_sweep.sweep(vault) == 1
    assert _listed(vault) == STAYS
    _try_and_die(vault, REMARK, keyed={"idempotency_key": "the-second-try"})
    monkeypatch.setattr(save_settle, "settle", lambda _root, token: save_settle.Settled(token, saved=True))

    assert write_intake_sweep.sweep(vault) == 1

    assert _listed(vault) == []


def test_a_landing_that_could_not_close_the_row_leaves_it_to_the_sweep(vault: Path, monkeypatch, no_target) -> None:
    _try_and_die(vault, REMARK)
    write_intake_sweep.sweep(vault)
    with monkeypatch.context() as busy:
        busy.setattr(write_intake_kept, "settle_resend", lambda *_given, **_named: None)
        _again(vault, REMARK, keyed=KEY)
    assert _listed(vault) == STAYS

    write_intake_sweep.sweep(vault)

    assert _listed(vault) == []


@pytest.mark.parametrize("case", ["a second one", "other words", "another client"])
def test_a_try_that_no_later_save_answers_stays_listed(vault: Path, signed_logins, monkeypatch, case: str) -> None:  # noqa: F811
    """Defect: the person never hears of a save that is lost, because an equal one from before it, another one or
    another client's counts as its repetition."""
    other = {"idempotency_key": "the-other-save"}
    if case == "a second one":
        _again(vault, REMARK, keyed=other)
        _try_and_die(vault, REMARK)
    elif case == "other words":
        _try_and_die(vault, REMARK)
        _again(vault, (REMARK[0], {**REMARK[1], "content": "A lantern needs a third wick"}), keyed=other)
    else:
        _try_and_die(vault, REMARK, login="login-a")
        with request_scope(_login("login-b", client="client-two")):
            writer_lease.invoke_command(_command(REMARK[0]), vault, **other, **REMARK[1])

    assert write_intake_sweep.sweep(vault) == 1

    assert _listed(vault) == STAYS


@pytest.mark.parametrize(("swept", "keyed"), [(True, NO_KEY), (False, KEY)], ids=["swept-without-key", "with-key"])
@pytest.mark.parametrize("kind", ["remark", "note", "row"])
def test_a_save_that_stopped_after_its_receipt_is_answered_with_what_it_saved(
        vault: Path, kind: str, swept: bool, keyed: dict) -> None:
    """Defect: the receipt that proves a save names no page, and the process stopped before it had stored the answer
    that does. The caller heard "Saved" and could not tell which page."""
    call = {"remark": lambda: REMARK, "row": lambda: _row(vault),
            "note": lambda: ("remember", _remember_kwargs(vault, 7, "Lantern round"))}[kind]()
    _die(vault, call, "receipt", keyed=keyed)
    if swept:
        write_intake_sweep.sweep(vault)

    with request_scope(local_owner_principal(surface="mcp")):
        reply = writer_lease.invoke_command(_command(call[0]), vault, **keyed, **call[1])

    assert "reply_recorded" not in reply, reply
    saved = [reply["path"]] if "path" in reply else reply["paths"]
    wanted = {"remark": "A lantern needs a second wick", "note": "A busy vault must not lose a save", "row": "second-wick"}[kind]
    assert sum((vault / path).read_text("utf-8").count(wanted) for path in saved if path.endswith(".md")) >= 1, reply
    assert sum(page.read_text("utf-8").count("A lantern needs a second wick") for page in (vault / "Knowledge Base/Notes").rglob("*.md")
               ) == (kind == "remark")


def test_a_save_of_which_only_the_receipt_is_left_is_told_by_its_name(vault: Path) -> None:
    """Defect: a claim that an earlier release left behind its receipt has no answer, and the caller heard only "Saved"."""
    _die(vault, ("remember", sent := _remember_kwargs(vault, 7, "Lantern round")), "receipt")
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        assert conn.execute("UPDATE mutations SET result = NULL WHERE state = 'executing'").rowcount == 1

    with request_scope(local_owner_principal(surface="mcp")):
        reply = writer_lease.invoke_command(_command("remember"), vault, **KEY, **sent)

    assert reply["reply_recorded"] is False and reply["user_summary"].startswith("Saved: Lantern round."), reply
    assert reply["user_summary"].endswith("(personal Evermatter)"), reply


def test_an_older_try_that_is_filed_late_does_not_answer_a_later_one(vault: Path, no_target) -> None:
    """Defect: a person who meant to save the same words twice loses the second save and nobody says so."""
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))

    def filed(began: float, attempt: str) -> None:
        write_intake_kept.keep(vault, write_intake_kept.Attempt(
            command=REMARK[0], arguments=REMARK[1], form="leaf", principal=principal, surface=None,
            scope=write_intake_access.recorded_scope(principal), error_code=STAYS[0][1],
            error={"code": STAYS[0][1], "message": "nothing was saved", "remediation": "Save it again."},
            state=write_intake.FAILED, ending=True, target=(None, None), write_attempt=attempt, began=began))

    filed(300.0, "the later try")
    filed(100.0, "the earlier try")

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT attempt_count, accepted_at FROM intake").fetchall() == [(2, 300.0)]
