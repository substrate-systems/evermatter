"""A kept save's redeem in a served store-mode vault commits and answers as a fresh call of that save does.

The writer lease counts a redeem as a read, because the save that it dispatches takes the lease itself.
That save still reads the store as a write: never at a revision that the redeem's request pinned.
"""

from __future__ import annotations

import asyncio
import contextvars
import sqlite3

import pytest
from fastmcp import Client
from test_collection_store_s1_gate import ROW, _until
from test_collection_store_service import INCIDENT_LOG, INCIDENT_TEXT, service  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_records_receipt_names_the_row import _tool, served  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import QUOKKA, commit, store_thread, worker_writes
from test_write_no_loss import _mcp, _mcp_call

from evermatter import semantic_contract, server, write_intake, write_intake_redeem
from evermatter.collection_store import connection, runtime
from evermatter.vault import parse_frontmatter
from evermatter.vault_store import read, write

pytestmark = pytest.mark.timeout(300)


def stored_revision(root):
    with read.snapshot(root, join_request=False) as view:
        return view.revision


@pytest.mark.parametrize("beside", ["a quiet store", "another commit"])
def test_a_redeem_of_a_kept_save_commits_and_answers_with_the_saved_page(stored, monkeypatch, beside):  # noqa: F811
    """A redeem that pinned a store revision for its whole request: the save that it dispatched refused
    VAULT_STORE_SNAPSHOT_CHANGED once another commit landed, and its outcome stayed unknown; in a quiet store
    it read its own commit's revision, so the redeem answered that the save's reply was lost."""
    worker_writes(monkeypatch)
    # A store-mode save admits against the corpus census, which a service keeps from its start.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    landed = []
    if beside == "another commit":
        take = write_intake_redeem._take

        def take_then_commit_beside(*args, **kwargs):
            taken = take(*args, **kwargs)
            before = stored_revision(stored)
            # A fresh context: the commit comes from outside the redeem, as the rederive pass or another client sends one.
            contextvars.Context().run(commit, stored, puts=(
                write.PagePut("Knowledge Base/Notes/Mover.md", b"---\ntype: note\n---\nA mover.\n"),
            ))
            landed.append(stored_revision(stored) > before)
            return taken

        monkeypatch.setattr(write_intake_redeem, "_take", take_then_commit_beside)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=60)
        mcp = _mcp(monkeypatch)
        note = {"title": QUOKKA["title"], "content": QUOKKA["content"]}
        ref = _mcp_call(mcp, "create_note", {**note, "note_type": "no-such-type"})["error"]["kept"]["ref"]

        # The override both fixes the refusal and adds a field, which the saved page must carry.
        redeemed = _mcp_call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
            "ref": ref, "overrides": {"note_type": None, "project": "quokka-survey"}}})

    assert landed == ([True] if beside == "another commit" else [])
    with read.snapshot(stored, join_request=False) as view:
        saved = view.connection.execute(
            "SELECT path, body FROM store_pages WHERE path LIKE ?", (f"%/{QUOKKA['title']}.md",)).fetchall()
    # A note type that keeps a list stores one `project` as `projects: [key]`.
    projects = [page.get("projects") or [page.get("project")]
                for page in (parse_frontmatter(bytes(body).decode())[0] for _path, body in saved)]
    with sqlite3.connect(write_intake.store_path(stored)) as conn:
        intake = conn.execute("SELECT state, error_code FROM intake").fetchall()
    assert (projects, intake, redeemed.get("error")) == ([["quokka-survey"]], [("applied", None)], None)
    assert redeemed["redeemed"] == {"ref": ref, "state": "applied"}
    # A redeem whose save lost its reply answers `reply_recorded: False` and names no page.
    assert (redeemed.get("reply_recorded"), redeemed.get("path")) == (None, saved[0][0])


def test_a_write_sent_to_the_store_thread_never_joins_the_callers_pinned_snapshot(stored):  # noqa: F811
    """Any write that a request hands to the store thread reads the store as it is, even from a request that
    pinned a revision: the thread refused it with VAULT_STORE_SNAPSHOT_CHANGED once anything committed
    past the pin. A read that is handed over keeps the pin, which is what a reader's one revision means."""

    def revision():
        with read.snapshot(stored) as view:
            return view.revision

    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        with read.request_snapshot(stored):
            pinned = revision()
            contextvars.Context().run(commit, stored, puts=(
                write.PagePut("Knowledge Base/Notes/Mover.md", b"---\ntype: note\n---\nA mover.\n"),
            ))
            assert revision() == pinned
            assert server.call(revision, read_only=False) > pinned
            with pytest.raises(connection.CollectionStoreError) as refused:
                server.call(revision, read_only=True)
    assert refused.value.code == "VAULT_STORE_SNAPSHOT_CHANGED"


@pytest.mark.parametrize("service", [INCIDENT_TEXT], indirect=True)
def test_an_edit_that_named_its_row_by_key_in_a_store_collection_by_title_is_redeemed_with_the_row_id(served):  # noqa: F811
    """Defect: the refusal of a row's `record_id` said to redeem the save with the row's id. The store did not show the
    collection to the read of the save's target, so each such redeem was refused as unverified."""

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            listed = await _tool(client, "query_records", {"collection": INCIDENT_LOG})
            row = next(row for row in listed["rows"] if row["record_id"] == ROW)
            refused = await _tool(client, "edit_record", {
                "collection": INCIDENT_LOG, "record": ROW, "changes": {"count": 3}, "why": "Count it."})
            ref = refused["error"]["kept"]["ref"]
            redeemed = await _tool(client, "manage_memory", {"operation": "review.redeem_save", "arguments": {
                "ref": ref, "overrides": {"record": row["id"]}}})
            after = await _tool(client, "query_records", {"collection": INCIDENT_LOG})
            return ref, redeemed, next(row for row in after["rows"] if row["record_id"] == ROW)

    ref, redeemed, row = asyncio.run(run())
    assert redeemed.get("error") is None, redeemed["error"]
    assert (redeemed["redeemed"], row["count"]) == ({"ref": ref, "state": "applied"}, 3)
