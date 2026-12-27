"""What is due stays right when a kept file's page is written again by the media step or an extraction.

The save that made the page sent the delta of its first text. The due item holds a fingerprint of the
page's text, which a dismissal must match, and the artifact-role row holds the page's version, so both
follow each later write. No person makes such a write, so the count of saves stays as it is.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3

import pytest
from test_collection_store_s1_gate import _until
from test_evidence_custody_default import _send, upload_env  # noqa: F401 - a fixture
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_vault_store_migration import vault  # noqa: F401 - a fixture
from test_vault_store_read_write import stored  # noqa: F401 - a fixture
from test_vault_store_served import store_thread, worker_writes

from evermatter import (
    artifact_role_state,
    attention,
    commands,
    due_state,
    due_state_queue,
    extract,
    media_jobs,
    media_worker,
    review_state,
    schema,
)
from evermatter.governance import principal
from evermatter.vault_store import read

pytestmark = pytest.mark.timeout(140)

TEXT = b"The fog came early and the lamp was lit at four.\n"
WORDS = "Words read from the kept file."


def role_row(root, page):
    """The stored role row of one page, as the delta or the reconcile wrote it."""
    with contextlib.closing(sqlite3.connect(artifact_role_state.store_path(root))) as connection:
        found = connection.execute(
            "SELECT payload FROM rows WHERE section = 'pages' AND key = ?", (page,)
        ).fetchone()
    return json.loads(found[0]) if found else None


def settled(root):
    """Wait until the projection queue has applied every item, so the rows below are the current ones."""
    queue = due_state_queue._held(root)
    _until(lambda: queue.done == queue.next_seq)


def waiting(root, page):
    """The item that says that a Source waits for a note, as the projection holds it."""
    settled(root)
    rows = due_state.load(root)["categories"].get("unprocessed_source", {})
    return due_state._unbucket(rows[page]) if page in rows else []


def counted(root, page):
    """Whether the due count still shows the Source."""
    settled(root)
    return any(
        row["path"] == page for row in due_state.served_entries(root) if row["category"] == "unprocessed_source"
    )


def dismiss(root, page):
    """Set the Source aside, as the review tool does with the item that it shows now."""
    [entry] = waiting(root, page)
    item = attention.item_by_ref(root, review_state.review_ref(entry["item_id"]))
    review_state.apply_for_item(root, item, action="dismiss", why="It needs no note.")


def read_text(root, page):
    """Run the media step and the extraction of the kept file. Both write its page again."""
    worker = media_worker.MediaWorker(root, execution_mode="process")
    worker._process(media_jobs.MediaJobStore(root).claim_next())
    worker._drain_parent_results()
    assert WORDS.encode() in read.owned_bytes(root, page)


@pytest.fixture
def kept(stored, upload_env, monkeypatch):  # noqa: F811
    """A served store with one kept text file whose text is not read yet: its root, page and saves before it."""
    root, who, app = upload_env
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setattr(
        extract, "extract_text",
        lambda *_args, **_kwargs: extract.ExtractResult(text=WORDS, media_type="text", engine="test"),
    )
    with store_thread(stored), principal.request_scope(who):
        due_state.reconcile(stored)
        _until(lambda: due_state.load(stored) is not None)
        saves = due_state.emission_ledger(stored)["writes"]
        reply = commands.op_capture_source(
            root, source_schema=schema.load_source_schema(root), title="Fog log", source_kind="session",
            upload={"path": "/data/fog.txt"},
        )
        sent = _send(app, reply["send"]["ticket"], TEXT, name="fog.txt", lane="source")
        assert sent.status_code == 201, sent.text
        yield stored, sent.json()["diagnostics"]["page"], saves


def test_a_file_set_aside_after_its_text_was_read_leaves_the_count(kept):
    """Defect: the item and the role row kept the text of the save's first commit, so the dismissed file stayed in the
    count and its role state read "unknown" until a whole count."""
    root, page, saves = kept
    read_text(root, page)
    held = waiting(root, page), role_row(root, page)
    assert counted(root, page)

    dismiss(root, page)
    assert not counted(root, page)
    assert due_state.emission_ledger(root)["writes"] == saves + 1

    due_state.reconcile(root)
    assert held == (waiting(root, page), role_row(root, page))
    assert not counted(root, page)


def test_a_file_set_aside_before_its_text_was_read_comes_back_once(kept):
    """The rule as it is: a dismissal binds to the exact text that the person saw. The reading changes that text, so
    the file waits again, as a whole count says too, and a second dismissal holds."""
    root, page, _saves = kept
    dismiss(root, page)
    assert not counted(root, page)

    read_text(root, page)
    assert counted(root, page)
    due_state.reconcile(root)
    assert counted(root, page)

    dismiss(root, page)
    assert not counted(root, page)
    due_state.reconcile(root)
    assert not counted(root, page)
