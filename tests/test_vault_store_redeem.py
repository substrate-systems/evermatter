"""A kept save's redeem in a served store-mode vault commits and answers as a fresh call of that save does.

The writer lease counts a redeem as a read, because the save that it dispatches takes the lease itself.
That save still reads the store as a write: never at a revision that the redeem's request pinned.
"""

from __future__ import annotations

import contextvars
import sqlite3

import pytest
from lifecycle_fixtures import PLANNING_PATH, planning_manifest
from test_collection_store_s1_gate import _until
from test_collection_store_service import DAILY_PATH, DAILY_TEXT
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import QUOKKA, commit, store_thread, worker_writes
from test_write_no_loss import _mcp, _mcp_call

from evermatter import semantic_contract, write_intake, write_intake_redeem
from evermatter.collection_store import connection, ownership, runtime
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


TRIPS_PATH = PLANNING_PATH.replace("Delivery", "Trips")
TRIPS_TEXT = planning_manifest(collection_id="7c1f0a52-3f0e-4b7a-9d53-2a6f1f0c8e11").replace(
    "title: Delivery plan", "title: Trip plan").replace("strategy: markdown-items", "strategy: sqlite")
NEW_LISTS = {"records.create": (DAILY_PATH, DAILY_TEXT), "plans.create": (TRIPS_PATH, TRIPS_TEXT)}


def kept_create(mcp, operation):
    """The arguments of a create that fits, and the ref of the same create kept after a refused field."""
    path, text = NEW_LISTS[operation]
    arguments = {"manifest_path": path, "manifest_text": text, "why": "start the list"}
    refused = _mcp_call(mcp, "manage_memory", {"operation": operation, "arguments": {
        **arguments, "manifest_text": text.replace("  fields:\n", "  fields:\n    confidence: {type: number}\n", 1)}})
    return arguments, refused["error"]["kept"]["ref"]


def redeem(mcp, ref, **overrides):
    return _mcp_call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
        "ref": ref, **({"overrides": overrides} if overrides else {})}})


def lists_at(root, path):
    with read.snapshot(root, join_request=False) as view:
        return view.connection.execute("SELECT COUNT(*) FROM collections WHERE manifest_path = ?", (path,)).fetchone()[0]


@pytest.mark.parametrize("operation", sorted(NEW_LISTS))
def test_a_redeem_that_creates_a_list_answers_that_it_was_saved(stored, monkeypatch, operation):  # noqa: F811
    """The redeem compared who owns each path before its save with after it, so the list that it created itself
    refused the answer with "Nothing was saved"."""
    worker_writes(monkeypatch)
    with store_thread(stored):
        mcp = _mcp(monkeypatch)
        arguments, ref = kept_create(mcp, operation)
        redeemed = redeem(mcp, ref, manifest_text=arguments["manifest_text"])
        landed = lists_at(stored, arguments["manifest_path"])
        redeemed_again = redeem(mcp, ref, manifest_text=arguments["manifest_text"])
        created_again = _mcp_call(mcp, "manage_memory", {"operation": operation, "arguments": arguments})
        print("AGAIN", operation, redeemed, redeemed_again, created_again, sep="\n  ")
        lists = lists_at(stored, arguments["manifest_path"])

    assert (redeemed.get("error"), landed, lists) == (None, 1, 1)
    assert redeemed["redeemed"] == redeemed_again["redeemed"] == {"ref": ref, "state": "applied"}


def test_a_redeem_refused_after_its_save_landed_never_says_that_nothing_was_saved(stored, monkeypatch):  # noqa: F811
    """A check of the finished answer can still fail, as when another client creates a list at that moment."""
    worker_writes(monkeypatch)
    with store_thread(stored):
        mcp = _mcp(monkeypatch)
        arguments, ref = kept_create(mcp, "records.create")

        def moved(_scope):
            if lists_at(stored, arguments["manifest_path"]):
                raise ownership.unavailable()

        with monkeypatch.context() as patch:
            patch.setattr(ownership.ReadScope, "finish", moved)
            refused = redeem(mcp, ref, manifest_text=arguments["manifest_text"])
        landed = lists_at(stored, arguments["manifest_path"])

    assert landed == 1
    assert refused["error"]["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert "Nothing was saved" not in refused["error"]["message"]


def test_a_redeemed_record_is_one_row_however_often_the_agent_sends_it_again(stored, monkeypatch):  # noqa: F811
    """A row changes no path's owner, so its redeem answers as saved, and a resend adds no second row."""
    worker_writes(monkeypatch)
    with store_thread(stored):
        mcp = _mcp(monkeypatch)
        path, text = NEW_LISTS["records.create"]
        made = _mcp_call(mcp, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": path, "manifest_text": text, "why": "start the list"}})
        row = {"collection": path, "item": {"title": "First day", "status": "active"}, "why": "log the day"}
        refused = _mcp_call(mcp, "add_record", {**row, "item": {**row["item"], "status": "no-such-status"}})
        print("ROW", made, refused, sep="\n  ")
        ref = refused["error"]["kept"]["ref"]
        answers = [redeem(mcp, ref, item=row["item"]), redeem(mcp, ref, item=row["item"]), _mcp_call(mcp, "add_record", row)]
        print("ROW AGAIN", *answers, sep="\n  ")
        with read.snapshot(stored, join_request=False) as view:
            rows = view.connection.execute(
                "SELECT COUNT(*) FROM items i JOIN collections c USING(collection_id) WHERE c.manifest_path = ?",
                (path,)).fetchone()[0]

    assert (answers[0].get("error"), answers[0]["redeemed"]["state"], rows) == (None, "applied", 1)
