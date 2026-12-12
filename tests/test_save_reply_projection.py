"""A save reply says where its page files stand against the store (OpenSpec land-every-valid-save, group 3).

In a store-mode vault the store holds the save and the projector writes the Markdown file after the reply. The
reply reads `projection` when it renders, so an agent never takes a lagging file for a lost save. The vault is the
migration suite's generated vault in store mode, served by the service's own store thread with no projector
running, so each test decides when a pass runs.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import call, store_thread

from evermatter import (
    capabilities,
    cloud_cell,
    held_operation,
    mutation_terminal,
    public_tools,
    write_intake,
)
from evermatter.collection_store import connection
from evermatter.governance.principal import owner_principal
from evermatter.vault_store import projector

PARAGRAPH = "The keeper also notes the swell, which the harbour log needs."
EDIT = {"kind": "replace_string", "old_string": "logs the tide in [[Beta]].",
        "new_string": f"logs the tide in [[Beta]].\n\n{PARAGRAPH}"}
RESOLVE = capabilities.active_call_text("maintain_memory", {"mode": held_operation.RESOLVE_MODE})
# Keep-store on a changed file takes the person's edit out of the file; on a deleted file there is nothing to take.
KEEP_STORE = ("keep-store, which keeps this save, writes it to the file and moves the person's edit to the "
              "held-exports folder")
KEEP_STORE_DELETED = "keep-store, which keeps this save and writes it to the file"


def _save(root, *, key: str, edit=EDIT, detail: str = "full") -> dict:
    return call(root, "edit_memory", path=ALPHA, why="add the swell", operation=edit,
                idempotency_key=key, response_detail=detail)


def _projection(reply: dict) -> dict:
    return reply["diagnostics"]["operational"]["projection"]


def _store_sql(root, sql: str, *arguments) -> None:
    """One statement on the store, from outside Evermatter, as a damaged or aged store would read."""
    with closing(sqlite3.connect(connection.store_path(root), timeout=30)) as raw:
        raw.execute(sql, arguments)
        raw.commit()


def test_a_save_while_the_projector_waits_keeps_its_outcome_and_one_pass_brings_the_file_up(stored):  # noqa: F811
    """Defect: a store-mode save replied before its file caught up, so an agent that checked the file reported the
    save as lost. The reply now says the file is pending in its diagnostics and leaves the outcome sentence alone."""
    with store_thread(stored):
        reply = _save(stored, key="swell-paragraph")

        assert _projection(reply)["state"] == "pending"
        assert _projection(reply)["age_seconds"] < projector.PROJECTION_GRACE_SECONDS
        assert _projection(reply)["note"] == "The page file catches up shortly."
        # The canonical sentence ends with the store's name: nothing about the file follows it.
        assert reply["user_summary"].endswith(f"({cloud_cell.store_identity()['name']})")
        assert PARAGRAPH not in (stored / ALPHA).read_text(encoding="utf-8")
        assert PARAGRAPH in json.dumps(call(stored, "read_memory", path=ALPHA), default=str)
        assert public_tools.CONFIRM_PAGE_SAVE not in json.dumps(reply)

        projector.Projector(stored).run_pass()
        looked_up = _save(stored, key="swell-paragraph")

    assert PARAGRAPH in (stored / ALPHA).read_text(encoding="utf-8")
    assert looked_up["replayed"] is True
    assert _projection(looked_up) == {"state": "projected"}


def test_a_file_that_waits_past_the_grace_says_how_long_it_has_waited(stored):  # noqa: F811
    """Defect: a file held back by something other than an ordinary pass would read "catches up shortly" for ever."""
    with store_thread(stored):
        _save(stored, key="swell-late")
        _store_sql(stored, "UPDATE store_projection_queue SET queued_at = '2000-01-01T00:00:00Z' WHERE path = ?", ALPHA)
        looked_up = _save(stored, key="swell-late")

    note = _projection(looked_up)["note"]
    assert note.startswith("The page file has waited ") and note.endswith(" seconds to catch up.")
    assert "shortly" not in note


def test_a_page_file_changed_outside_evermatter_is_a_blocker_in_the_outcome_sentence(stored):  # noqa: F811
    """Defect: a held file never catches up until a person resolves it, yet the reply read like any other save, and
    it named keep-mine, which drops the save, after a later save had already closed that choice. Keep-store did not
    say that it takes the person's edit out of the file."""
    (stored / ALPHA).write_text("A person rewrote this page in another editor.\n", encoding="utf-8")
    with store_thread(stored):
        _save(stored, key="swell-first")
        projector.Projector(stored).run_pass()
        second = {"kind": "replace_string", "old_string": PARAGRAPH, "new_string": f"{PARAGRAPH} It rose at dusk."}
        reply = _save(stored, key="swell-second", edit=second, detail="compact")
        full = _save(stored, key="swell-second", edit=second)

    # The second save moved the page past the revision the edit was held on, so keep-mine can no longer commit.
    assert reply["user_summary"].endswith(
        "). The page file was changed outside Evermatter, so the file and the save differ until a person picks "
        f"{KEEP_STORE}, through {RESOLVE}")
    assert "keep-mine" not in json.dumps(reply)
    assert "catches up" not in json.dumps(reply)
    assert _projection(full)["state"] == "held" and _projection(full)["held"] == [ALPHA]


def test_a_queue_that_cannot_be_read_is_unknown_and_never_projected(stored):  # noqa: F811
    """Defect: a failed read of the queue reported as `projected` would tell the agent the file had caught up."""
    _store_sql(stored, "ALTER TABLE store_held RENAME TO store_held_away")
    terminal = mutation_terminal.committed_terminal(
        {"path": ALPHA}, request_id="request-unknown", receipt_id=None, idempotency_key=None)

    reply = mutation_terminal.project_terminal(terminal, "full", outcome_verb="updated", vault_root=stored)

    assert _projection(reply)["state"] == "unknown"
    assert reply["user_summary"].endswith(f"({cloud_cell.store_identity()['name']})")


def _applied_queued_save(root, intake_id: str) -> str:
    """The row the intake writes when a queued edit of ALPHA applies; its replay stored the reply without a state."""
    with write_intake._write(root, create=True) as database:  # noqa: SLF001 - the stored row the intake writes when it applies
        database.execute(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at, "
            "finished_at, outcome) VALUES (?, 'edit_memory', ?, 'applied', 1, 1, 1, 1, ?)",
            (intake_id, json.dumps(write_intake.principal_record(owner_principal(surface="mcp"))),
             json.dumps({"user_summary": f"Updated {ALPHA}", "path": ALPHA})),
        )
    return write_intake.ref_for(intake_id)


def test_a_lookup_of_a_queued_save_reads_the_file_state_when_it_renders(stored):  # noqa: F811
    """Defect: the intake stores a queued save's reply, so a state frozen into it would read pending after the file
    caught up. The lookup reads the state itself, from the paths its stored outcome names."""
    with store_thread(stored):
        _save(stored, key="swell-queued")
        ref = _applied_queued_save(stored, "5" * 32)
        pending = write_intake.read(stored, ref)
        projector.Projector(stored).run_pass()
        projected = write_intake.read(stored, ref)

    assert pending["diagnostics"]["projection"]["state"] == "pending"
    assert projected["diagnostics"]["projection"] == {"state": "projected"}


def test_a_queued_save_on_a_held_page_tells_of_the_hold_on_its_receipt_lookup(stored):  # noqa: F811
    """The replay of a queued save renders no state, so its receipt lookup is where the person learns of the hold."""
    (stored / ALPHA).write_text("A person rewrote this page in another editor.\n", encoding="utf-8")
    with store_thread(stored):
        _save(stored, key="swell-held-queued")
        projector.Projector(stored).run_pass()
        looked_up = write_intake.read(stored, _applied_queued_save(stored, "6" * 32))

    # Nothing saved after the hold, so keep-mine still commits, and it would drop this save.
    assert looked_up["user_summary"].endswith(
        " The page file was changed outside Evermatter, so the file and the save differ until a person picks "
        f"{KEEP_STORE}, or keep-mine, which replaces this save with the file, through {RESOLVE}.")
    assert looked_up["diagnostics"]["projection"]["state"] == "held"


def test_a_save_on_a_page_whose_file_was_deleted_says_keep_mine_deletes_the_page(stored):  # noqa: F811
    """Defect: the held sentence said keep-mine replaces the save with the file, but for a deleted file it deletes
    the page, and this save with it."""
    (stored / ALPHA).unlink()
    with store_thread(stored):
        _save(stored, key="swell-deleted")
        projector.Projector(stored).run_pass()
        looked_up = write_intake.read(stored, _applied_queued_save(stored, "7" * 32))

    assert looked_up["user_summary"].endswith(
        " The page file was deleted outside Evermatter, so the file and the save differ until a person picks "
        f"{KEEP_STORE_DELETED}, or keep-mine, which deletes the page, and this save with it, through {RESOLVE}.")


def test_a_projection_read_past_its_budget_is_unknown_and_never_projected(stored, monkeypatch):  # noqa: F811
    """Defect: the reply's projection read had no time bound on the path that stays sub-second; a slow read now
    ends as `unknown`, which says so, never as `projected`."""
    monkeypatch.setattr(projector, "PROJECTION_READ_SECONDS", 0.0)
    terminal = mutation_terminal.committed_terminal(
        {"path": ALPHA}, request_id="request-slow", receipt_id=None, idempotency_key=None)

    reply = mutation_terminal.project_terminal(terminal, "full", outcome_verb="updated", vault_root=stored)

    assert _projection(reply)["state"] == "unknown"


def test_a_file_mode_vault_reply_carries_no_projection_state(vault):  # noqa: F811
    """A file-mode vault's files are the store: there is nothing for them to catch up with."""
    reply = _save(vault, key="swell-file-mode")

    assert "projection" not in reply["diagnostics"]["operational"]
    assert PARAGRAPH in (vault / ALPHA).read_text(encoding="utf-8")
