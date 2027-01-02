"""No save is lost: a refused covered save keeps its input as a `kept` row in the intake.

The custody of each save (its effect kind, target and guard) is data on its operation entry, so the covered
set, the target check and the redeem guard read one registry.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import test_write_intake
from fastmcp.exceptions import ToolError
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_write_intake import (
    _Hold,
    _ledger_declaring_a_status,
    _planning_collection,
    _queue_one_save_and_hold_the_replay,
    _remember_kwargs,
    _send,
    _status_call,
    _wait_for_state,
)

from evermatter import (
    cli_ops,
    commands,
    metrics,
    operation_entries,
    request_budget,
    serving_vault,
    write_intake,
    write_intake_access,
    write_intake_capacity,
    write_intake_guard,
    write_intake_target,
)
from evermatter import server as server_module
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance.authorization_session_lifecycle import AuthorizationSessionContext
from evermatter.governance.principal import local_owner_principal, request_scope

drainer = test_write_intake.drainer
managers = test_write_intake.managers
_short_intake_wait = test_write_intake._short_intake_wait  # noqa: SLF001


def _command(name: str):
    return next(c for c in commands.product_commands_for("mcp") if c.name == name)


# --------------------------------------------------------------------------- 1.1 custody on operation entries


def test_the_registry_check_refuses_a_covered_update_with_no_guard_and_passes_on_todays_entries() -> None:
    """A covered update without a guard could be redeemed over a change made after it was kept."""
    unguarded = operation_entries.Custody("update", (("collection",), ("item_id",)))
    assert operation_entries.custody_problems("records update", unguarded) == [
        "records update is a covered update with no guard"
    ]
    assert operation_entries.custody_registry_problems() == []


def test_every_save_the_intake_can_queue_keeps_its_input_when_refused() -> None:
    """The covered set is read from custody; a queueable save outside it would lose its input on a refusal."""
    assert commands._BUSY_INTAKE_COMMANDS <= operation_entries.covered_commands()  # noqa: SLF001


def test_a_source_correction_is_an_update_guarded_by_the_hash_its_caller_read() -> None:
    capture = _command("capture_source")
    plain = commands.save_custody(capture, {"title": "Field notes", "url": "https://example.org/notes"})
    assert (plain.effect, plain.guard) == ("create", ())
    correction = commands.save_custody(capture, {
        "title": "Field notes",
        "correction": {"supersedes": "Sources/field-notes.md", "expected_hash": "a1b2"},
    })
    assert correction.effect == "update"
    assert correction.target_values({"correction": {"supersedes": "Sources/field-notes.md"}}) == (
        "Sources/field-notes.md",
    )
    assert [(g.path, g.reading, g.required) for g in correction.guard] == [
        (("correction", "expected_hash"), "as_sent", True)
    ]


def test_discarding_a_held_record_keeps_nothing() -> None:
    """A discard only drops a held candidate; keeping its call would hold nothing worth redeeming."""
    custody = commands.save_custody(
        _command("record_memory"), {"action": "discard", "collection": "Tasks", "held": "h-1", "why": "dropped"}
    )
    assert custody is None


def test_a_page_edit_is_guarded_by_the_hash_inside_its_operation() -> None:
    """Rows store `edit_memory` in its operation form, so the guard is read from inside `operation`."""
    custody = commands.save_custody(_command("edit_memory"), {
        "path": "Notes/plan.md",
        "operation": {"kind": "replace_string", "old": "a", "new": "b", "expected_hash": "c3d4"},
    })
    assert custody.effect == "update"
    assert [(g.path, g.reading) for g in custody.guard] == [(("operation", "expected_hash"), "content_hash")]


def test_a_record_update_names_the_arguments_its_guard_replaces() -> None:
    """A redeem writes the recorded versioned id and drops every other way the call named the row."""
    custody = commands.save_custody(
        _command("record_memory"),
        {"action": "update", "collection": "Tasks", "item_key": "write-report", "changes": {"done": True},
         "why": "finished"},
    )
    item = next(g for g in custody.guard if g.path == ("item_id",))
    assert item.reading == "item_ref"
    assert set(item.replaces) == {"item_key", "expected_item_version", "expected_container_hash"}


# --------------------------------------------------------------------------- 1.2 storage


def _owner_attempt(command: str = "remember", **arguments) -> kept.Attempt:
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    return kept.Attempt(
        command=command, arguments=arguments or {"title": "Field notes", "content": "# Field notes"}, form="wire",
        principal=principal, surface=None, scope=write_intake_access.recorded_scope(principal),
        error_code="INVALID_ARGUMENT", error={"code": "INVALID_ARGUMENT", "message": "title is required"},
    )


def _admission(conn: sqlite3.Connection) -> tuple[int, int]:
    usage = write_intake_capacity.usage(conn)
    return usage.open_saves, usage.envelope_bytes


def _admission_store(vault: Path) -> None:
    """A store in early receipts mode, its admission totals installed and enrolled."""
    with write_intake._attachment_intake_schema(vault) as conn:  # noqa: SLF001
        while not write_intake_capacity.advance(conn, write_intake._OPEN_STATES):  # noqa: SLF001
            pass


def test_a_mark_set_in_place_moves_the_charge_between_the_admission_and_kept_totals(vault: Path) -> None:
    """SQLite runs an update trigger only for a listed column; a mark left off the list would charge a row twice."""
    _admission_store(vault)
    arguments = '{"title":"Field notes"}'
    with write_intake._write(vault) as conn:  # noqa: SLF001
        conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at, "
            "scope) VALUES ('row-1', 'remember', ?, '{}', 'queued', 0, 0, 0, 'scope-a')", (arguments,),
        )
        assert _admission(conn) == (1, len(arguments) + len("{}"))
        assert kept._totals(conn, "scope-a") == ((0, 0), (0, 0))  # noqa: SLF001

        conn.execute("UPDATE intake SET kept_custody = 1 WHERE id = 'row-1'")
        assert _admission(conn) == (0, 0)
        assert kept._totals(conn, "scope-a") == ((1, len(arguments)),) * 2  # noqa: SLF001

        conn.execute("UPDATE intake SET pinned_bytes = 100 WHERE id = 'row-1'")
        conn.execute("UPDATE intake SET superseded_at = 1 WHERE id = 'row-1'")
        assert kept._totals(conn, "scope-a") == ((0, len(arguments) + 100),) * 2  # noqa: SLF001

        conn.execute("UPDATE intake SET kept_custody = 0 WHERE id = 'row-1'")
        assert _admission(conn) == (1, len(arguments) + len("{}"))
        assert kept._totals(conn, "scope-a") == ((0, 0), (0, 0))  # noqa: SLF001


def test_the_kept_caps_hold_outside_early_receipts_mode(vault: Path, monkeypatch) -> None:
    """The admission totals are enrolled only in early receipts mode, so the kept caps keep their own totals."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    first = kept.keep(vault, _owner_attempt(title="First"))
    second = kept.keep(vault, _owner_attempt(title="Second"))
    assert (first.not_kept, first.attempts) == (None, 1)
    assert (second.intake_id, second.not_kept) == (None, "scope_rows")
    with write_intake._write(vault) as conn:  # noqa: SLF001
        assert not write_intake_capacity._installed(conn)  # noqa: SLF001


def _misses(cause: str) -> int:
    """The inputs not kept for `cause`, as `/metrics.json` reports them."""
    return sum(counter["value"] for counter in metrics.snapshot()["counters"]
               if counter["name"] == kept.MISSES_METRIC and counter["labels"] == {"cause": cause})


def test_a_slow_target_read_leaves_the_kept_row_without_its_key_within_the_bound(
        vault: Path, monkeypatch) -> None:
    """Defect: the kept row's target read ran outside the kept write's bound, so a slow collection
    read held the busy answer past its time limit."""
    stopped = []

    def slow_collection_read(*_args, **_kwargs):
        # A store read checks its allowance between steps (`request_budget.checkpoint`).
        for _ in range(500):
            try:
                request_budget.checkpoint()
            except request_budget.ReadBudgetExhausted:
                stopped.append("stopped at its share of the bound")
                raise
            time.sleep(0.01)
        return "collection-a", "row-a"

    monkeypatch.setattr(write_intake_target, "key", slow_collection_read)
    attempt = replace(_owner_attempt("record_memory", action="append", collection="Ledger",
                                     item={"title": "Field notes"}, why="first entry"), form="leaf")

    keeping = kept.keep(vault, attempt)

    assert stopped == ["stopped at its share of the bound"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT state, target_collection FROM intake WHERE id = ?",
                            (keeping.intake_id,)).fetchall() == [("kept", None)]


@contextlib.contextmanager
def _store_held_for(vault: Path, seconds: float):
    """A peer that holds the intake store's write lock for `seconds`, or until the body ends."""
    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with contextlib.closing(sqlite3.connect(write_intake.store_path(vault), timeout=0)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            held.set()
            done.wait(seconds)
            conn.rollback()

    peer = threading.Thread(target=hold, daemon=True)
    peer.start()
    try:
        assert held.wait(10)
        yield
    finally:
        done.set()
        peer.join(10)


@pytest.mark.parametrize("code", [None, "COLLECTION_STORE_BUSY"], ids=["a refusal", "a busy answer after the whole wait"])
def test_a_refused_save_is_kept_although_the_store_was_held_past_the_first_bound(vault: Path, monkeypatch, code) -> None:
    """Defect (25 and 27 Dec 2026): on a busy machine the 0.2 s bound ran out, and a refused save's whole text was lost."""
    assert kept.keep(vault, _owner_attempt(title="First")).intake_id is not None
    monkeypatch.setattr(kept, "WRITE_BOUND_SECONDS", 0.2)
    sent = {"title": "Trial", "content": "# Trial\n\nEvery line of it."}

    with _store_held_for(vault, 0.8):
        attempt = _owner_attempt(**sent)
        keeping = kept.keep(vault, replace(attempt, error_code=code or attempt.error_code))

    assert (keeping.not_kept, keeping.attempts) == (None, 1)
    view = write_intake.read(vault, ref=write_intake.ref_for(keeping.intake_id))["queued_write"]
    assert view["arguments"] == sent


@pytest.mark.parametrize(
    "changes", [{"error_code": "MUTATION_BUSY", "answer_by": 0.0}, {"told": False}],
    ids=["a busy answer within its budget", "an abandoned request"],
)
def test_a_save_that_no_caller_waits_for_or_sends_again_keeps_the_short_bound(vault: Path, monkeypatch, changes) -> None:
    """A busy answer that a budget ended stays quick, and the store's own request thread never waits for the intake."""
    assert kept.keep(vault, _owner_attempt(title="First")).intake_id is not None
    monkeypatch.setattr(kept, "WRITE_BOUND_SECONDS", 0.2)

    with _store_held_for(vault, 30):
        started = time.monotonic()
        keeping = kept.keep(vault, replace(_owner_attempt(title="Second"), **changes))
        took = time.monotonic() - started

    assert keeping.not_kept == "unavailable"
    assert took < kept.REFUSED_BOUND_SECONDS / 2, took


def test_a_kept_write_waits_for_a_held_store_no_longer_than_its_bound(vault: Path, monkeypatch) -> None:
    """Defect: the wait for the write lock began anew after a slow opening, so a kept write took up to twice its bound."""
    assert kept.keep(vault, _owner_attempt(title="First")).intake_id is not None
    bound, spent = 2.0, 1.5
    opened = write_intake._open  # noqa: SLF001

    def slow_open(*args, **kwargs):
        conn = opened(*args, **kwargs)
        time.sleep(spent)
        return conn

    monkeypatch.setattr(write_intake, "_open", slow_open)
    with contextlib.closing(sqlite3.connect(write_intake.store_path(vault))) as holder:
        holder.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        keeping = kept.keep(vault, _owner_attempt(title="Second"), bound=bound)
        took = time.monotonic() - started

    assert keeping.not_kept == "unavailable"
    assert took < bound + spent / 2, took


def test_a_save_too_large_to_keep_says_so_and_counts_the_miss(vault: Path, monkeypatch) -> None:
    """Defect: an input over the argument limit was dropped with no count, and the reply did not
    say that its size was the reason."""
    monkeypatch.setattr(write_intake, "MAX_ARGUMENT_BYTES", 64)
    sent = {"collection": "Planning/Roadmap", "item": "Ship the beta " * 8,
            "why": "agreed at review"}
    before = _misses("too_large")

    error = _mcp_call(_mcp(monkeypatch), "add_plan_item", sent)["error"]

    assert "Your input was not kept, because it is too large to keep" in error["message"]
    assert "intake list" not in error["message"]
    assert _misses("too_large") == before + 1
    assert _kept_rows(vault) == []


def test_a_save_refused_at_a_full_kept_cap_names_the_owner_review_and_counts_the_miss(
        vault: Path, monkeypatch) -> None:
    """Defect: a personal install's full cap dropped inputs with no count for the alert, and the
    owner had no command to find the kept saves that fill it."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    mcp = _mcp(monkeypatch)
    first = {"collection": "Planning/Roadmap", "item": "Ship the beta", "why": "agreed at review"}
    second = {**first, "item": "Ship the release"}
    assert _mcp_call(mcp, "add_plan_item", first)["error"]["kept"]["ref"]
    before = _misses("scope_rows")

    error = _mcp_call(mcp, "add_plan_item", second)["error"]

    assert error["message"].endswith(
        "Kept saves are full: the owner can review them, or run `evermatter intake list` on the "
        "vault's host. " + serving_vault.FAILED_WRITE_RULE)
    assert _misses("scope_rows") == before + 1
    assert [row["arguments"] for row in _kept_rows(vault)] == [first]


def test_a_store_from_the_previous_release_upgrades_in_place(vault: Path) -> None:
    """An upgrade adds the kept schema and recounts the admission totals by the new formula, keeping every row."""
    legacy = write_intake.store_path(vault)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(legacy) as conn:
        conn.execute(
            "CREATE TABLE intake (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, origin TEXT, "
            "origin_ttl REAL, command TEXT NOT NULL, arguments TEXT, principal TEXT NOT NULL, surface TEXT, "
            "state TEXT NOT NULL, owner TEXT, attempts INTEGER NOT NULL DEFAULT 0, accepted_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, next_attempt_at REAL NOT NULL, error_code TEXT, error TEXT, outcome TEXT, "
            "finished_at REAL, generation INTEGER NOT NULL DEFAULT 0, commit_reached INTEGER NOT NULL DEFAULT 0, "
            "named_at REAL, input_manifest TEXT)"
        )
        conn.execute("INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, "
                     "next_attempt_at) VALUES ('old-1', 'remember', '{}', '{}', 'queued', 0, 0, 0)")
        # The previous release's admission totals: no formula version, already enrolled.
        conn.execute("CREATE TABLE intake_admission_totals (id INTEGER PRIMARY KEY CHECK(id = 1), "
                     "cursor INTEGER NOT NULL, ceiling INTEGER NOT NULL, open_states TEXT NOT NULL, "
                     "open_saves INTEGER NOT NULL CHECK(open_saves >= 0), "
                     "envelope_bytes INTEGER NOT NULL CHECK(envelope_bytes >= 0))")
        conn.execute("INSERT INTO intake_admission_totals VALUES (1, 1, 1, ?, 1, 4)",
                     (json.dumps(sorted(write_intake._OPEN_STATES)),))  # noqa: SLF001

    # The drainer's capacity step: the kept schema first, then the admission enrolment.
    assert write_intake._install_kept_schema(vault)  # noqa: SLF001
    _admission_store(vault)

    with write_intake._write(vault) as conn:  # noqa: SLF001
        assert kept.ready(conn) and write_intake_capacity.formula_current(conn)
        assert _admission(conn) == (1, 4)
        assert tuple(conn.execute("SELECT state, kept_custody FROM intake WHERE id = 'old-1'").fetchone()) == (
            "queued", 0,
        )


def test_the_readers_of_the_previous_release_ignore_a_kept_row(vault: Path) -> None:
    """Every earlier reader names the states it reads, so a kept row is neither counted nor replayed by it."""
    assert kept.keep(vault, _owner_attempt()).intake_id is not None
    status = write_intake.status(vault)
    assert (status["state"], status["queued"], status["applying"], status["failed"]) == ("ready", 0, 0, 0)


# --------------------------------------------------------------------------- 2.1 the seam keeps every refused save


def _kept_rows(vault: Path) -> list[dict]:
    """Each kept row: its command, stored form and arguments, attempts, and the tool its caller used."""
    if not write_intake.store_path(vault).exists():
        return []
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        rows = conn.execute(
            "SELECT command, argument_form, arguments, attempt_count, surface FROM intake WHERE state = 'kept' "
            "ORDER BY seq"
        ).fetchall()
    return [{"command": command, "form": form, "arguments": json.loads(arguments), "attempts": attempts,
             "tool": json.loads(surface or "{}").get("tool")} for command, form, arguments, attempts, surface in rows]


def _mcp(monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    return server_module.build_server(require_auth=False)


def _mcp_call(mcp, tool: str, arguments: dict) -> dict:
    with request_scope(local_owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True))
    return result.structured_content or json.loads(result.content[0].text)


def _refused_note() -> dict:
    """A page save that its leaf refuses before any write: the type names no note type."""
    return {"title": "Field notes", "content": "# Field notes\n\nThe north meadow floods in spring.",
            "note_type": "no-such-type"}


def test_a_plan_item_its_tool_refuses_replies_not_saved_and_keeps_the_call_as_sent(vault: Path, monkeypatch) -> None:
    """Defect: a typed save refused for a wrong type kept nothing, so its content lived only in the agent's context."""
    sent = {"collection": "Planning/Roadmap", "item": "Ship the beta", "why": "agreed at the planning review"}

    error = _mcp_call(_mcp(monkeypatch), "add_plan_item", sent)["error"]

    ref = error["kept"]["ref"]
    assert error["message"].startswith("Not saved: add_plan_item: `item`: ")
    assert error["message"].endswith(f"{kept.INPUT_KEPT} {serving_vault.FAILED_WRITE_RULE}")
    assert ref not in error["message"]
    assert error["kept"]["redeem"] == {
        "tool": "manage_memory", "arguments": {"operation": "review.redeem_save", "arguments": {"ref": ref}},
    }
    assert error["diagnostics"] == {"kept_state": "kept", "attempts": 1}
    assert _kept_rows(vault) == [
        {"command": "plan_memory", "form": "wire", "arguments": sent, "attempts": 1, "tool": "add_plan_item"}
    ]


def test_an_owner_translate_refusal_is_kept_and_the_call_with_a_rejected_credential_keeps_nothing(
    vault: Path, monkeypatch,
) -> None:
    """Custody starts after authorization: a call whose credential fails is refused on authority and keeps nothing."""
    mcp = _mcp(monkeypatch)
    sent = {"collection": "Records/Repairs", "item": {"bike": "Green tourer"}, "why": "reported by the rider",
            "options": {"colour": "green"}}

    error = _mcp_call(mcp, "add_record", sent)["error"]
    with pytest.raises(ToolError):
        _mcp_call(mcp, "add_record", {**sent, "authorization_session_credential": "not-a-credential"})

    assert error["message"].startswith("Not saved: add_record: add_record `options` has no field colour.")
    assert [(row["arguments"], row["attempts"]) for row in _kept_rows(vault)] == [(sent, 1)]


def test_a_delegated_session_keeps_nothing_where_the_owner_keeps_the_save(vault: Path) -> None:
    """A delegated session has no stored principal, so the intake could never redeem its row as its caller."""
    owner = local_owner_principal(surface="mcp")
    context = AuthorizationSessionContext(
        session_id="authorization-session:0123456789abcdef0123456789abcdef",
        principal_id=owner.audience_id, issuer_family=owner.issuer_family,
        cell_id="fixture-cell", logical_vault_id="fixture-vault", keyring_id="fixture-keyring",
        credential_generation=1, expires_at=int(time.time()) + 600,
    )
    delegated = owner.with_verified_authorization_session(context, issuer_family=context.issuer_family)
    refusals = {}
    for caller, principal in (("delegated", delegated), ("owner", owner)):
        refusals[caller] = OpError("INVALID_ARGUMENT", "title names no note type")
        with request_scope(principal):
            kept.keep_exit(vault, _command("remember"), _refused_note(), refusals[caller])
    assert not hasattr(refusals["delegated"], "kept")
    assert [row["command"] for row in _kept_rows(vault)] == ["remember"]


def test_a_kept_row_never_stores_the_session_credential(vault: Path) -> None:
    error = OpError("INVALID_ARGUMENT", "title names no note type")
    leaf = {"title": "Field notes", "content": "# Field notes", "authorization_session_credential": "credential-value"}
    with request_scope(local_owner_principal(surface="mcp")):
        kept.keep_exit(vault, _command("remember"), leaf, error)
    assert error.kept["ref"].startswith(write_intake.REF_PREFIX)
    assert _kept_rows(vault)[0]["arguments"] == {"title": "Field notes", "content": "# Field notes"}


def test_a_record_refusal_that_holds_its_candidate_keeps_no_row(vault: Path) -> None:
    """The held candidate already keeps the refused content; a second copy would be redeemed twice."""
    setup_ledger_collection(vault)
    call = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(unlisted_channel="digest"),
            "why": "record a published entry"}
    with pytest.raises(Exception) as refused:  # noqa: PT011 - the Records error class is the leaf's own
        _send(_command("record_memory"), vault, call, scope=None)
    assert cli_ops.public_refusal(refused.value)["held"]["held_id"]
    assert _kept_rows(vault) == []


def test_a_refused_save_with_upload_keeps_no_row(vault: Path, monkeypatch) -> None:
    """A save with `upload` only issues a send ticket, so a refused one has nothing to redeem and names no redeem."""
    error = _mcp_call(_mcp(monkeypatch), "save_source", {
        "title": "Board talk", "source_kind": "video", "upload": {"path": "/data/board.mp4"}})

    assert "url" in error["error"]["message"], error
    assert "kept" not in error["error"] and "redeem" not in json.dumps(error), error
    assert _kept_rows(vault) == []


@pytest.mark.parametrize(("tool", "sent"), [
    ("save_source", {"title": "Board pack", "source_kind": "app-note", "content": "The board meets in the hall."}),
    ("save_evidence", {"scope": "Hall", "category": "minutes", "name": "board.md", "text": "The board meets in the hall."}),
    ("save_evidence", {"scope": "Hall", "category": "minutes", "options": {
        "transcriptions": [{"file_id": "board", "text": "The board meets in the hall."}]}}),
], ids=["source-text", "evidence-text", "transcription"])
def test_a_refused_save_with_a_text_beside_its_upload_is_kept_whole(
    vault: Path, monkeypatch, tool: str, sent: dict,
) -> None:
    """Defect: a call that sent a text and an upload was refused for both, and no row kept the text."""
    call = {**sent, "upload": {"path": "/data/board.pdf"}}

    error = _mcp_call(_mcp(monkeypatch), tool, call)["error"]

    assert error["code"] == "INVALID_ARGUMENT" and error["kept"]["ref"], error
    (row,) = _kept_rows(vault)
    assert (row["tool"], row["arguments"]) == (tool, call)


def test_an_absorbed_retry_a_queued_save_and_a_refused_replay_keep_no_row(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Each of these exits already has its outcome or its own intake row; a kept row would be a second entry."""
    _writer, holder = managers
    remember = _command("remember")
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "30")
    hold = _Hold(holder, vault).__enter__()
    threading.Timer(0.3, hold.__exit__).start()
    absorbed = _send(remember, vault, _remember_kwargs(vault, 41), scope="principal:session-a")
    assert "queued_write" not in absorbed

    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    with _Hold(holder, vault):
        queued = _send(remember, vault, _remember_kwargs(vault, 42), scope="principal:session-b")
    _wait_for_state(vault, queued["queued_write"]["ref"], "applied")

    collection = _planning_collection(vault)
    undeclared = {"action": "add", "collection": collection, "why": "plan the release",
                  "item": {"title": "Ship the release", "kind": "outcome", "status": "active",
                           "commitment": "committed", "horizon": "week", "effort": "medium"}}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    replayed = _send(_command("plan_memory"), vault, undeclared, scope="principal:session-c")
    paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, replayed["queued_write"]["ref"], "failed")

    assert _kept_rows(vault) == []


def test_the_same_refused_save_sent_twice_keeps_one_row_that_both_replies_name(vault: Path) -> None:
    remember = _command("remember")
    refs = []
    for _ in range(2):
        with pytest.raises(ValueError) as refused:
            _send(remember, vault, _refused_note())
        refs.append(refused.value.kept["ref"])
    assert refs[0] == refs[1]
    assert [row["attempts"] for row in _kept_rows(vault)] == [2]


# --------------------------------------------------------------------------- 2.2 busy exits


def test_a_busy_save_the_intake_cannot_take_is_kept_and_never_queued(vault: Path, managers, monkeypatch) -> None:
    """Defect: with the intake switched off, a busy save was refused and its content kept nowhere."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command("remember"), vault, _remember_kwargs(vault, 43))
    assert refused.value.code == "MUTATION_BUSY"
    assert refused.value.kept["ref"].startswith(write_intake.REF_PREFIX)
    assert [row["command"] for row in _kept_rows(vault)] == ["remember"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT count(*) FROM intake WHERE state != 'kept'").fetchone() == (0,)


def test_a_busy_undeclared_record_value_is_kept_without_a_candidate_and_never_queued(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _status_call(collection, "append", "resolved")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, call, scope="principal:session-b")
        listed = write_intake.read(vault)["items"]
        open_refs = [item["ref"] for item in listed if item["state"] in ("queued", "applying")]
        assert open_refs == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    assert (refused.value.code, "held" in refused.value.details) == ("SCHEMA_ENUM", False)
    # The direct call's remediation, which this refusal carries, may be none: the message names the declared values.
    assert "nothing is held" not in (refused.value.remediation or "")
    assert [(row["command"], row["arguments"]) for row in _kept_rows(vault)] == [("record_memory", call)]


# --------------------------------------------------------------------------- 2.7 an edit kept by a key alone


def _kept_edit(vault: Path, leaf: dict, *, wire: dict | None = None) -> OpError:
    """Keep a refused `record_memory` edit as the seam does, sent as the tool `wire` spells it or as a leaf call."""
    error = OpError("INVALID_ARGUMENT", "changes name no column of this collection")
    with request_scope(local_owner_principal(surface="mcp")):
        if wire is None:
            kept.keep_exit(vault, _command("record_memory"), leaf, error)
        else:
            with kept.wire_call("edit_record", "record_memory", wire):
                kept.keep_exit(vault, _command("record_memory"), leaf, error)
    return error


def _a_row_key(vault: Path) -> str:
    """The record key of a real row, whose target and version the keep reads: its redeem lands once its id is filled."""
    guards, _row_id = test_write_intake._record_a_draft_entry(vault, _ledger_declaring_a_status(vault))
    return guards["item_key"]


def test_an_edit_kept_by_a_key_alone_leaves_the_row_override_to_fill_and_says_where_its_id_is(vault: Path) -> None:
    """Defect: a redeem call that carried no row id could only meet the key refusal again."""
    key = _a_row_key(vault)
    wire = {"collection": LEDGER_COLLECTION_PATH, "record": key, "changes": {"status": "published"},
            "why": "correct an entry"}
    leaf = {"action": "update", "collection": LEDGER_COLLECTION_PATH, "item_id": key,
            "changes": {"status": "published"}, "why": "correct an entry"}

    error = _kept_edit(vault, leaf, wire=wire)

    redeem = error.kept["redeem"]["arguments"]["arguments"]
    assert redeem == {"ref": error.kept["ref"], "overrides": {"record": kept.ROW_ID_SLOT}}
    assert "set `record` to the row's current id" in error.kept_fate


def _no_read_left(*_args, **_kwargs):
    raise request_budget.ReadBudgetExhausted


@pytest.mark.parametrize("stale", [False, True], ids=["unchanged", "changed"])
@pytest.mark.parametrize(("named_by", "unread"), [("key", "version"), ("key", "target"), ("id", "target")])
def test_a_kept_edit_whose_row_the_keep_could_not_read_offers_only_a_route_that_lands(
    vault: Path, monkeypatch, named_by: str, unread: str, stale: bool,
) -> None:
    """Defect (21 Dec 2026): an edit sent with its row's record key was kept with a redeem that asked for the row's id.
    The keep had read the row but not its version, so that redeem, sent as offered, was refused as unverified. An edit
    that named its row by its id met the same refusal where the keep could not read its target.

    The redeem holds the edit to the version that its call states, so a row that changed after the keep refuses it."""
    mcp = _mcp(monkeypatch)  # before the first save: its graph workers would still own the lifetime a later server binds
    collection = _ledger_declaring_a_status(vault)
    guards, row_id = test_write_intake._record_a_draft_entry(vault, collection)
    wanted = {"changes": {"status": "published", "word_count": 7}}
    if named_by == "key":
        # The refusal names the key, so the row's id is the whole correction.
        named, correction = {"record": guards["item_key"], **wanted}, {}
    else:
        # The refusal names the empty changes.
        named, correction = {"record": row_id, "changes": {}}, wanted
    sent = {"collection": collection, **named, "why": "correct an entry"}

    with monkeypatch.context() as loaded:
        # The keep's share of the bound runs out, as on a loaded vault: after it reads the row's target, or before.
        if unread == "version":
            loaded.setattr(write_intake_guard, "current_row", _no_read_left)
        else:
            loaded.setattr(kept, "_KEY_SHARE", 0.0)
        refused = _mcp_call(mcp, "edit_record", sent)["error"]

    ref = refused["kept"]["ref"]
    offered = refused["kept"]["redeem"]
    assert write_intake.read(vault, ref=ref)["queued_write"]["redeem"] == offered
    record = _command("record_memory")
    if stale:
        # Another save sets the same fields after the keep, so the id that the kept edit or its fill names is stale.
        _send(record, vault, {"action": "update", "collection": collection, **guards,
                              "changes": {"status": "draft", "word_count": 99}, "why": "count the words again"})
    call = offered["arguments"]["arguments"]
    overrides = {field: row_id if value == kept.ROW_ID_SLOT else value
                 for field, value in call.get("overrides", {}).items()}
    reply = _mcp_call(mcp, offered["tool"], {**offered["arguments"],
                                             "arguments": {**call, "overrides": {**overrides, **correction}}})

    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    view = write_intake.read(vault, ref=ref)["queued_write"]
    listed = [(item["ref"], item["state"]) for item in write_intake.read(vault)["items"]]
    if stale:
        # The other save set other values, so it does not replace the kept edit. Only a keep that read the row's target
        # recorded it, so only that row knows of the other save. With no recorded version, nothing tells the newer
        # values from the kept ones, so its redeem is unverified; elsewhere the leaf refuses the stale id.
        found = unread == "version"
        assert view["superseded"] is False
        assert reply["error"]["code"] == ("KEPT_SAVE_TARGET_UNVERIFIED" if found else "KEPT_SAVE_TARGET_CHANGED"), reply
        # No new edit replaces a row whose keep recorded no target to match.
        assert ("replaces it" in reply["error"]["message"]) is found
        assert (row["status"], row["word_count"]) == ("draft", 99)
        assert view["state"] == "kept"
    else:
        assert "error" not in reply, reply
        assert (row["status"], row["word_count"]) == ("published", 7)
        assert view["state"] == "applied", view
        assert (ref, "kept") not in listed


def test_a_leaf_edit_named_by_its_item_key_alone_still_leaves_the_row_id_to_fill(vault: Path) -> None:
    """An edit that names its row by `item_key` alone states no version, so its redeem needs the row's id."""
    leaf = {"action": "update", "collection": LEDGER_COLLECTION_PATH, "item_key": _a_row_key(vault),
            "changes": {"status": "published"}, "why": "correct an entry"}

    error = _kept_edit(vault, leaf)

    assert error.kept["redeem"]["arguments"]["arguments"] == {
        "ref": error.kept["ref"], "overrides": {"item_id": kept.ROW_ID_SLOT},
    }


def test_an_edit_that_named_no_row_is_kept_without_a_row_id_to_fill(vault: Path, monkeypatch) -> None:
    """Defect: a kept edit missing its row and changes told the agent to set only `record` before redeeming."""
    error = _mcp_call(_mcp(monkeypatch), "edit_record",
                      {"held": "02affaa8-c9b1-5b15-a079-f62859e1645b", "options": {"new_fields": ["note"]}})["error"]

    assert error["code"] == "MISSING_ARGUMENT"
    assert error["kept"]["redeem"]["arguments"]["arguments"] == {"ref": error["kept"]["ref"]}
    assert "row's current id" not in error["message"]


def test_an_edit_that_stated_a_version_is_kept_with_a_redeem_that_needs_no_slot(vault: Path) -> None:
    guards, row_id = test_write_intake._record_a_draft_entry(vault, _ledger_declaring_a_status(vault))
    edit = {"action": "update", "collection": LEDGER_COLLECTION_PATH, "changes": {"status": "published"},
            "why": "correct an entry"}
    for leaf in ({**edit, "item_id": row_id}, {**edit, **guards}):
        error = _kept_edit(vault, leaf)
        assert error.kept["redeem"]["arguments"]["arguments"] == {"ref": error.kept["ref"]}


def _key_alone_edit(vault: Path) -> tuple[dict, str]:
    """A refused `edit_record` that named a real row by its record key alone, kept as the seam does."""
    key = _a_row_key(vault)
    wire = {"collection": LEDGER_COLLECTION_PATH, "record": key, "changes": {"status": "published"},
            "why": "correct an entry"}
    leaf = {"action": "update", "collection": LEDGER_COLLECTION_PATH, "item_id": key,
            "changes": {"status": "published"}, "why": "correct an entry"}
    return wire, _kept_edit(vault, leaf, wire=wire).kept["ref"]


def test_a_kept_edit_reads_as_kept_with_its_arguments_and_the_row_id_left_to_fill(
    vault: Path,
) -> None:
    """Defect: reading a kept save's reference failed, so a later session found neither its
    input nor its redeem."""
    wire, ref = _key_alone_edit(vault)

    read = write_intake.read(vault, ref=ref)

    view = read["queued_write"]
    assert (view["state"], view["superseded"], view["attempts"]) == ("kept", False, 1)
    assert view["arguments"] == wire
    assert view["error"]["code"] == "INVALID_ARGUMENT"
    assert view["redeem"]["arguments"]["arguments"] == {
        "ref": ref, "overrides": {"record": kept.ROW_ID_SLOT},
    }
    assert read["user_summary"].startswith("Not saved:")
    assert "set `record` to the row's current id" in read["user_summary"]


def test_a_vaults_first_refused_save_is_kept_when_creating_the_store_is_slow(vault: Path, monkeypatch) -> None:
    """Defect (21 Dec 2026): creating the intake store flushes to disk twice, which on a slow disk took the whole
    kept-write bound, so a vault's first refused save answered "could not keep your input"."""
    real_open = write_intake._open

    def slow_disk(root, path, retained, mode, **kwargs):
        if mode == "create":
            time.sleep(kept.WRITE_BOUND_SECONDS * 1.5)
        return real_open(root, path, retained, mode, **kwargs)

    monkeypatch.setattr(write_intake, "_open", slow_disk)
    assert not write_intake.store_path(vault).exists()

    keeping = kept.keep(vault, _owner_attempt())

    assert (keeping.intake_id is not None, keeping.not_kept) == (True, None)


def test_the_list_of_saves_names_and_counts_a_kept_save(vault: Path) -> None:
    """Defect: the queued-write list left kept saves out, so only the one reply that named a
    reference could find them."""
    ref = write_intake.ref_for(kept.keep(vault, _owner_attempt()).intake_id)

    page = write_intake.read(vault)

    assert [(item["ref"], item["state"]) for item in page["items"]] == [(ref, "kept")]
    assert page["items"][0]["redeem"]["arguments"]["arguments"] == {"ref": ref}
    assert page["counts"]["kept"] == 1


def test_a_kept_save_is_named_on_the_owners_replies_once_its_grace_ends(vault: Path) -> None:
    """Defect: a kept save was named by one reply only, so an input the agent forgot waited
    unseen."""
    _wire, ref = _key_alone_edit(vault)
    owner = local_owner_principal(surface="mcp")
    with request_scope(owner):
        inside_grace = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET told_at = told_at - ?", (kept.GRACE_SECONDS + 1,))

    with request_scope(owner):
        after_grace = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})

    assert "unsettled_writes" not in inside_grace
    block = after_grace["unsettled_writes"]
    (save,) = block["saves"]
    assert (save["ref"], save["state"], block["kept"]) == (ref, "kept", 1)
    assert save["redeem"]["arguments"]["arguments"]["overrides"] == {
        "record": kept.ROW_ID_SLOT,
    }
    assert "set `record` to the row's current id" in save["fill"]
    assert after_grace["user_summary"].startswith("Recalled. Not saved earlier: ")
    assert "If you sent it, tell the person. Otherwise leave it out of an answer about something else." in block["summary"]


def test_a_recall_puts_no_refused_save_in_the_sentence_that_the_agent_repeats(vault: Path) -> None:
    """Defect: every conversation of a registration recalls, and each one told the person "Not saved earlier" about a
    save that another conversation had sent."""
    _wire, ref = _key_alone_edit(vault)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET told_at = told_at - ?", (kept.GRACE_SECONDS + 1,))

    with request_scope(local_owner_principal(surface="mcp")):
        reply = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."}, recall=True)

    assert reply["user_summary"] == "Recalled."
    block = reply["unsettled_writes"]
    assert [save["ref"] for save in block["saves"]] == [ref] and block["kept"] == 1
    assert "Otherwise leave it out of an answer about something else." in block["summary"]


def test_an_edit_kept_with_its_row_as_key_alone_json_text_leaves_the_row_id_to_fill(
    vault: Path,
) -> None:
    """Defect: JSON text with the row's key alone states no version, yet its redeem asked for
    none."""
    leaf = {"action": "update", "collection": LEDGER_COLLECTION_PATH,
            "item_id": json.dumps({"record_id": _a_row_key(vault)}), "changes": {"status": "published"},
            "why": "correct an entry"}

    error = _kept_edit(vault, leaf)

    overrides = error.kept["redeem"]["arguments"]["arguments"]["overrides"]
    assert overrides == {"item_id": kept.ROW_ID_SLOT}


def test_a_row_sent_as_an_object_is_refused_with_the_form_that_names_it_and_kept(
    vault: Path, monkeypatch,
) -> None:
    """Defect: an agent that copied the query row's key and version as an object met a bare type
    error that named no accepted form."""
    sent = {"collection": "Records/Repairs",
            "record": {"record_id": "r-1", "item_version": "v1"},
            "changes": {"colour": "green"}, "why": "repainted"}

    error = _mcp_call(_mcp(monkeypatch), "edit_record", sent)["error"]

    assert error["code"] == "INVALID_ARGUMENT"
    assert "name the row by its id as text" in error["message"]
    assert error["kept"]["ref"].startswith(write_intake.REF_PREFIX)


def test_a_creation_cut_short_before_its_table_does_not_stop_later_keeps(vault: Path, monkeypatch) -> None:
    """The file exists after such a creation, so only its table tells that the store is still to be made."""
    ensure_schema = kept.ensure_schema

    def cut_short(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(kept, "ensure_schema", cut_short)
    assert kept.keep(vault, _owner_attempt(title="First")).not_kept == "unavailable"
    assert write_intake.store_path(vault).exists()
    monkeypatch.setattr(kept, "ensure_schema", ensure_schema)

    keeping = kept.keep(vault, _owner_attempt(title="Second"))

    assert keeping.not_kept is None and keeping.intake_id is not None


def test_two_keeps_that_meet_a_store_without_its_table_both_keep_their_input(vault: Path, monkeypatch) -> None:
    """The slower keep fails on the missing table, and the other has made it before the slower one tries again."""
    path = write_intake.store_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    write, other = kept._keep, []  # noqa: SLF001

    def slower(*args, **kwargs):
        monkeypatch.setattr(kept, "_keep", write)
        try:
            return write(*args, **kwargs)
        except sqlite3.OperationalError:
            other.append(kept.keep(vault, _owner_attempt(title="Other")))
            raise

    monkeypatch.setattr(kept, "_keep", slower)

    keeping = kept.keep(vault, _owner_attempt(title="Slower"))

    assert [found.not_kept for found in (keeping, *other)] == [None, None]
    assert keeping.intake_id != other[0].intake_id
