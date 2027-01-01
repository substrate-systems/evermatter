"""A save whose outcome nobody can tell keeps its input as a row that no redeem runs, and its reply says so.

The target check reads the row once through the command's own query: matching values settle the row as applied
(inferred), and anything else leaves a `failed` row marked outcome unknown.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from test_write_intake import _ledger_declaring_a_status, _record_a_draft_entry, _status_call
from test_write_no_loss import _command, _misses

from evermatter import agent_refusal, cli_ops, write_intake
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope


def _outcome_unknown() -> OpError:
    return OpError(
        "MUTATION_OUTCOME_UNKNOWN", "the executing process terminated before recording this mutation's outcome",
        "Verify whether the mutation landed.", details={"status": "uncertain", "committed": None, "abandoned": True},
    )


def _rows(vault: Path) -> list[dict]:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT state, outcome, arguments, error_code FROM intake ORDER BY seq")]


def _keep(vault: Path, leaf: dict) -> OpError:
    error = _outcome_unknown()
    with request_scope(local_owner_principal(surface="mcp")):
        kept.keep_exit(vault, _command("record_memory"), leaf, error)
    return error


def test_an_update_whose_fields_match_ends_applied_inferred_and_an_append_without_its_entry_ends_outcome_unknown(
    vault: Path,
) -> None:
    """Defect: an unknown outcome kept nothing, so a save that may have been lost lived only in the agent's context."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)

    matching = _keep(vault, _status_call(collection, "update", "draft", **guards))
    differing = _keep(vault, _status_call(collection, "update", "published", **guards))
    missing = _keep(vault, _status_call(collection, "append", "published", slug="never-saved"))

    applied, unknown_update, unknown_append = _rows(vault)
    assert (applied["state"], applied["outcome"]) == ("applied", '{"inferred":true}')
    assert (unknown_update["state"], unknown_update["outcome"]) == ("failed", '{"outcome_unknown":true}')
    assert (unknown_append["state"], unknown_append["outcome"]) == ("failed", '{"outcome_unknown":true}')
    assert '"status":"published"' in unknown_append["arguments"]
    # Every one of them kept its arguments and offers no redeem: a redeem could write a second copy.
    for error in (matching, differing, missing):
        assert error.kept["ref"].startswith(write_intake.REF_PREFIX) and "redeem" not in error.kept


def test_an_unknown_update_that_says_more_than_its_fields_is_never_taken_as_applied(vault: Path) -> None:
    """Defect: only the fields were compared, so a queued edit ended applied and its other words went with its input."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)

    _keep(vault, {**_status_call(collection, "update", "draft", **guards), "effective_at": "2026-03-02"})

    [row] = _rows(vault)
    assert row["state"] == "failed" and json.loads(row["outcome"])["outcome_unknown"] is True
    assert "2026-03-02" in row["arguments"]


def test_the_reply_leads_not_confirmed_and_names_the_change_it_cannot_confirm(vault: Path) -> None:
    collection = _ledger_declaring_a_status(vault)
    leaf = _status_call(collection, "append", "published", slug="never-saved")
    error = _keep(vault, leaf)

    reply = agent_refusal.reply(
        cli_ops.public_refusal(error), error, command="record_memory", called=leaf, parameters=(), write=True,
        full=False, envelope={},
    )["error"]

    assert reply["message"].startswith("Not confirmed: Evermatter cannot tell whether this change was saved.")
    # An append states no row to overwrite, so the step is one read, then landed or the same call (OpenSpec
    # settle-unknown-save-outcomes, decision 7).
    assert "once. If it holds this save, settle it as landed" in reply["message"]
    assert kept.INPUT_HELD_UNKNOWN in reply["message"] and error.kept["ref"] not in reply["message"]
    assert reply["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert reply["diagnostics"]["kept_state"] == "outcome_unknown"


def test_an_unconfirmed_save_reply_keeps_its_queued_write_ref_out_of_its_text_and_says_unknown_not_failed(
    vault: Path,
) -> None:
    """Defect: an agent repeated the queued-write ref to the person and told them the change was not saved after one
    read that lacked it, though a just-saved page can lag its read: the reply's text carried the internal ref and
    said that a read without the change settles the save."""
    collection = _ledger_declaring_a_status(vault)
    leaf = _status_call(collection, "append", "published", slug="lagging-read")
    error = _keep(vault, leaf)

    reply = agent_refusal.reply(
        cli_ops.public_refusal(error), error, command="record_memory", called=leaf, parameters=(), write=True,
        full=False, envelope={},
    )["error"]

    # The ref is in the structured part, where an agent reads it, and nowhere in what it repeats.
    assert reply["kept"]["ref"].startswith(write_intake.REF_PREFIX)
    assert write_intake.REF_PREFIX not in reply["message"] and "queued-write" not in reply["message"]
    # One read that lacks the change leaves the save not confirmed, and "kept" says what the held copy is for.
    assert "tell the person it is not confirmed yet, not that it failed" in reply["message"]
    assert "does not retry it on its own" in reply["message"]


def test_an_input_that_cannot_be_kept_still_says_not_confirmed_and_never_invites_a_resend(
    vault: Path, monkeypatch,
) -> None:
    """Fail-open: with the intake store held past its bound the reply says `kept: unavailable` and the miss is counted."""
    collection = _ledger_declaring_a_status(vault)
    leaf = _status_call(collection, "append", "published", slug="held-store")
    with write_intake._write(vault, create=True):  # noqa: SLF001 - give the peer below an existing store to lock
        pass
    keep = kept.keep
    monkeypatch.setattr(kept, "keep", lambda root, attempt: keep(root, attempt, bound=0.3))
    before = _misses("unavailable")
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with sqlite3.connect(write_intake.store_path(vault), timeout=0) as conn:
            conn.execute("BEGIN IMMEDIATE")
            locked.set()
            release.wait(10)
            conn.rollback()

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert locked.wait(10)
        error = _keep(vault, leaf)
    finally:
        release.set()
        holder.join(10)

    assert error.kept == "unavailable" and _misses("unavailable") == before + 1
    reply = agent_refusal.reply(
        cli_ops.public_refusal(error), error, command="record_memory", called=leaf, parameters=(), write=True,
        full=False, envelope={},
    )["error"]
    assert reply["message"].startswith("Not confirmed:") and "Send the save again" not in reply["message"]
    assert reply["kept"] == "unavailable"


def test_past_a_full_cap_an_unconfirmed_save_is_listed_without_its_input(
        vault: Path, monkeypatch) -> None:
    """Defect: at a full cap a save whose outcome nobody knows left no row, so no review showed
    it."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_BYTES", "1")
    collection = _ledger_declaring_a_status(vault)
    error = _keep(vault, _status_call(collection, "append", "published", slug="past-the-cap"))

    (row,) = _rows(vault)
    assert (row["state"], row["arguments"]) == ("failed", None)
    assert "Your input was not kept" in error.kept_fate and error.kept["ref"] not in error.kept_fate
