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


def waiting(root, page):
    """The item that says that a Source waits for a note, as the projection holds it."""
    rows = due_state.load(root)["categories"].get("unprocessed_source", {})
    return due_state._unbucket(rows[page]) if page in rows else []


def counted(root):
    """The Sources that the due count still shows."""
    return {row["path"] for row in due_state.served_entries(root) if row["category"] == "unprocessed_source"}


def test_a_kept_text_files_item_and_role_row_follow_the_media_step_and_the_extraction(
    stored, upload_env, monkeypatch  # noqa: F811
):
    """Defect: both kept the text of the save's first commit, so a dismissed file stayed in the count and its role
    state read "unknown" until a whole count."""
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
        page = sent.json()["diagnostics"]["page"]

        worker = media_worker.MediaWorker(stored, execution_mode="process")
        worker._process(media_jobs.MediaJobStore(stored).claim_next())
        worker._drain_parent_results()
        assert WORDS.encode() in read.owned_bytes(stored, page)
        held = waiting(stored, page), role_row(stored, page)
        [entry] = held[0]
        assert page in counted(stored)
        item = attention.item_by_ref(stored, review_state.review_ref(entry["item_id"]))
        review_state.apply_for_item(stored, item, action="dismiss", why="It needs no note.")
        assert page not in counted(stored)
        assert due_state.emission_ledger(stored)["writes"] == saves + 1

        due_state.reconcile(stored)
        assert held == (waiting(stored, page), role_row(stored, page))
