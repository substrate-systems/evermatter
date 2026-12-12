"""A kept save's redeem in a served store-mode vault commits and answers as a fresh call of that save does.

The writer lease counts a redeem as a read, because the save that it dispatches takes the lease itself.
That save still reads the store as a write: never at a revision that the redeem's request pinned.
"""

from __future__ import annotations

import contextvars
import sqlite3

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import QUOKKA, commit, store_thread, worker_writes
from test_write_no_loss import _mcp, _mcp_call

from evermatter import commands, semantic_contract, write_intake, write_intake_redeem, writer_lease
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


def test_a_write_counted_read_only_that_dispatches_no_save_reads_at_its_requests_revision(stored, monkeypatch):  # noqa: F811
    """A lift of the pinned revision that reached every write the lease counts as a read: a cancelled upload, a
    link fetch or a staged filing then read the store unpinned, although no save of theirs commits during the request."""
    pinned = []
    request_snapshot = read.request_snapshot

    def recording(*args, **kwargs):
        pinned.append(kwargs.get("holder"))
        return request_snapshot(*args, **kwargs)

    monkeypatch.setattr(read, "request_snapshot", recording)
    cancel = next(command for command in commands.PRODUCT_COMMANDS if command.name == "transfer_artifact")
    # The command refuses the empty batch inside its body, after the dispatcher chose how the request reads.
    with store_thread(stored), pytest.raises(ValueError, match="INVALID_MODE"):
        writer_lease.invoke_command(cancel, stored, operation="cancel", uploads=[])

    assert "transfer_artifact" in pinned
