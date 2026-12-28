"""Repeat an agent's save when the service dies or its answer never arrives.

The in-memory MCP client sends explicit keys in request metadata. Implicit cases
use the stable retry scope of a signed-in client across processes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import multiprocessing
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client
from hard_kill import KILLED, kill_self
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from sqlalchemy.engine import Connection
from test_collection_store_migration import OPERATOR, stop_writer
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_single_purpose_tools_mcp import _call
from test_vault_store_default_migration import vault_root  # noqa: F401
from test_vault_store_migration import SHORT_LEASE_TTL

from evermatter import (
    command_surface,
    commands,
    graph_sync,
    server,
    server_runtime,
    write_intake,
    write_intake_sweep,
    writer_lease,
)
from evermatter.collection_store import connection, runtime, typed_storage
from evermatter.governance.principal import effective_principal, library_scope
from evermatter.init import init_vault
from evermatter.vault_store import default_migration, mode

TEXT = "The outer buoy flashed twice"
CHANGED = "The inner buoy flashed once"
SLUG = "buoy-report"
TITLE = "Harbour signals"
NOTE = "Knowledge Base/Notes/Insights/Alpha.md"
REPLY_CUTS = ("retry", "lost", "retry-then-sweep", "sweep-only")


@pytest.fixture
def stored(vault_root, monkeypatch):  # noqa: F811
    init_vault(vault_root)
    note = vault_root / NOTE
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(
        "---\ntitle: Alpha\ntype: insight\nstatus: active\n"
        "evermatter_id: 725c36af-0686-462e-873e-076ccb56666f\n---\n# Alpha\n\n"
        "The keeper logs the tide.\n\n## Observations\n\n- [finding] The tide is high #harbour\n"
    )
    setup_ledger_collection(vault_root)
    default_migration.migrate_new_vault(vault_root, why="Test save recovery")
    stop_writer()
    monkeypatch.delenv(OPERATOR)
    assert mode.store_mode_active(vault_root)
    return vault_root


def test_a_queued_store_save_uses_the_original_claim(stored):
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "remember")
    origin = writer_lease.ReplayOrigin("origin", "original-key", "input", 600)
    arguments = {"title": TITLE}
    with library_scope():
        admission = write_intake.Admission(
            write_intake.Drainer(stored), command, json.dumps(arguments), {},
            write_intake.principal_record(effective_principal()), None, origin.intake_key, origin.expires_after,
            arguments=arguments, identity=origin, early_origin=origin,
        )
        admission._insert_held("receipt", "queue_not_empty", True, None, False, True)
        with write_intake._store(stored, mode="read") as conn:
            row = conn.execute("SELECT replay_key, replay_digest, replay_runs, commit_reached FROM intake").fetchone()
    assert tuple(row) == (origin.key, origin.digest, 1, 0)


def _arguments(tool, text):
    if tool == "create_note":
        return {
            "title": TITLE, "type": "insight", "unlinked_reason": "An independent sighting.",
            "content": f"# {TITLE}\n\n## Observations\n\n- [finding] {text} #harbour\n",
        }
    if tool == "edit_note":
        # Leave the match in place so a second application would repeat the text.
        return {
            "note": "Alpha", "action": "replace_text", "why": "Add the sighting",
            "old_text": "logs the tide", "new_text": f"logs the tide ({text})",
            "unlinked_reason": "An independent sighting.",
        }
    if tool == "add_observation":
        return {
            "note": "Alpha", "category": "finding", "text": text, "tags": ["harbour"],
            "unlinked_reason": "An independent sighting.",
        }
    assert tool == "add_record"
    return {
        "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(slug=SLUG, exact_text=text),
        "why": "Log the sighting",
    }


def _effects(db, tool):
    if tool == "add_record":
        return db.execute("SELECT item_key, view_path, row_id, row_version FROM items").fetchall()
    return db.execute(
        "SELECT path, body FROM store_pages WHERE path LIKE 'Knowledge Base/Notes/%.md' "
        "AND instr(body, ?) > 0", (TEXT.encode(),)
    ).fetchall()


def _arm(root: Path, tool: str, cut: str) -> None:
    """Intercept the store connection's actual COMMIT, only for the transaction carrying this save."""
    commit = Connection.commit

    def at_commit(core):
        if not runtime.on_store_thread(root) or not _effects(core.connection.driver_connection, tool):
            return commit(core)
        if cut == "before":
            kill_self()
        commit(core)
        kill_self()

    if cut == "receipt":
        receipt = graph_sync.write_graph_commit_receipt

        def after_receipt(*args, **kwargs):
            receipt(*args, **kwargs)
            kill_self()

        graph_sync.write_graph_commit_receipt = after_receipt
    else:
        Connection.commit = at_commit


def _projected(root: Path) -> bool:
    # Publishing a page updates its mtime in store_pages. Let the service finish before comparing rows.
    with closing(sqlite3.connect(connection.store_path(root))) as db:
        return not db.execute("SELECT 1 FROM store_projection_queue LIMIT 1").fetchone()


def _snapshot(root: Path):
    """Canonical pages, rows and both write histories."""
    with closing(sqlite3.connect(connection.store_path(root))) as db:
        return (
            db.execute("SELECT * FROM store_pages ORDER BY path").fetchall(),
            db.execute("SELECT * FROM store_audit ORDER BY seq").fetchall(),
            db.execute("SELECT * FROM items ORDER BY row_id").fetchall(),
            db.execute("SELECT * FROM txns ORDER BY txn_id").fetchall(),
        )


async def _serve(root, tool, cut, key):
    server.load_dotenv = lambda *a, **k: None
    if key is None:
        # An in-memory client's session id is not a stable retry identity.
        command_surface.mcp_retry_scope = lambda: "principal:save-proof-client"
    sweeping = cut in ("retry-then-sweep", "sweep-only")
    if sweeping:
        server_runtime.ServerRuntime._start_claim_sweep = lambda *_: None  # The test orders the sweep.
    app = server.build_server(require_auth=False)
    async with Client(app) as client:
        _until(lambda: runtime.store_open(root), seconds=20)

        async def send(text=TEXT):
            return await _call(client, tool, _arguments(tool, text), key=key)

        if cut not in REPLY_CUTS:
            _arm(root, tool, cut)
            raise AssertionError(f"Missed {cut}: {await send()}")
        # Withhold the first result from the caller. Only the test gets it for comparison.
        first = await send() if cut == "lost" else None
        answer = None if cut == "sweep-only" else await send()
        _until(lambda: _projected(root), seconds=20)
        with library_scope():
            swept = write_intake_sweep.sweep(root) if sweeping else None
            # The deliberately changed call can legitimately earn its own failure.
            failed = write_intake.read(root)["items"]
        report = {"first": first, "answer": answer, "failed": failed}
        if sweeping:
            report["swept"] = swept
            with library_scope():
                report["reviews"] = [write_intake.read(root, ref=item["ref"]) for item in failed]
        elif key:
            before = _snapshot(root)
            report["changed"] = await send(CHANGED)
            report["unchanged"] = before == _snapshot(root)
        return report


def _process(environment, root, tool, cut, key):
    os.environ.clear()
    os.environ.update(environment)
    os.chdir(root.parent)
    if cut not in REPLY_CUTS:
        os.environ["EVERMATTER_WRITER_LEASE_TTL"] = SHORT_LEASE_TTL
    os.environ["EVERMATTER_CALL_LEDGER_DIR"] = str(root.parent / "ledger")
    # Leaving the client drains the real service projector, including work owed at startup.
    report = asyncio.run(_serve(root, tool, cut, key))
    writer_lease.stop_server_lifecycle()
    (root.parent / "reply.json").write_text(json.dumps(report))


def _child(root, tool, cut, key):
    method = "forkserver" if "forkserver" in multiprocessing.get_all_start_methods() else "spawn"
    child = multiprocessing.get_context(method).Process(
        target=_process, args=(dict(os.environ), root, tool, cut, key),
    )
    child.start()
    child.join(55)
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail(f"{cut} did not finish")
    expected = 0 if cut in REPLY_CUTS else KILLED
    assert child.exitcode == expected


def _check_effect(db, root, tool, report):
    rows = _effects(db, tool)
    answer = report["answer"]
    if tool != "add_record":
        for path, body in rows:
            assert (root / path).read_bytes() == body
    assert len(rows) == 1, ([row[0] for row in rows], report)
    if tool == "add_record":
        key, path, row_id, version = rows[0]
        assert typed_storage.item_values(db, row_id) == _arguments(tool, TEXT)["item"]
        body = (root / path).read_bytes()
        projection = db.execute(
            "SELECT state, published_row_version, published_sha256 FROM projection_state "
            "WHERE path=? AND row_id=?", (path, row_id),
        ).fetchone()
        assert projection == ("current", version, hashlib.sha256(body).hexdigest())
        # A matching natural key and payload can recover the row from the collection itself.
        assert answer.get("outcome") in ("committed", "replayed"), answer
        assert answer.get("item_key") == key and path in answer.get("paths", []), answer
    else:
        path, body = rows[0]
        if tool != "create_note":
            assert path == NOTE
        else:
            assert f"# {TITLE}\n".encode() in body
    assert body.count(TEXT.encode()) == 1, (body, report)
    assert CHANGED.encode() not in body


@pytest.mark.timeout(110)
@pytest.mark.parametrize("tool", ["create_note", "edit_note", "add_observation", "add_record"])
@pytest.mark.parametrize("cut,key", [
    ("before", "save"), ("after", "save"), ("receipt", "save"), ("lost", "save"),
    pytest.param("before", None, id="before-implicit"),
    pytest.param("after", None, id="after-implicit"),
    pytest.param("lost", None, id="lost-implicit"),
])
def test_repeat_save(stored, tmp_path, tool, cut, key):
    if cut != "lost":
        _child(stored, tool, cut, key)
        with closing(sqlite3.connect(connection.store_path(stored))) as db:
            assert len(_effects(db, tool)) == int(cut != "before")
        coordinator = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
        _until(lambda: (coordinator.status().expires_at or 0) < time.time(), seconds=15)
    _child(stored, tool, "lost" if cut == "lost" else "retry", key)
    report = json.loads((tmp_path / "reply.json").read_text())
    answer = report["answer"]
    if key:
        assert report["unchanged"], report["changed"]
        assert report["changed"].get("error", {}).get("code") == "IDEMPOTENCY_KEY_REUSED", report
    with closing(sqlite3.connect(connection.store_path(stored))) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        _check_effect(db, stored, tool, report)
    assert not report["failed"], (report["failed"], answer)
    assert "error" not in answer, answer
    summary = answer.get("user_summary", "")
    name = SLUG if tool == "add_record" else TITLE if tool == "create_note" else "Alpha"
    assert summary.startswith(("Saved ", "Already saved ", "Updated ", "Added ")) and name in summary, answer
    if cut == "lost":
        # The replay flag describes delivery. Everything in the save reply must agree.
        assert {k: v for k, v in answer.items() if k != "replayed"} == report["first"]


@pytest.mark.timeout(110)
@pytest.mark.parametrize("tool", ["create_note", "edit_note", "add_observation"])
@pytest.mark.parametrize("key", ["save", None], ids=["keyed", "implicit"])
def test_sweep_after_resending_a_rolled_back_save(stored, tmp_path, tool, key):
    _child(stored, tool, "before", key)
    with closing(sqlite3.connect(connection.store_path(stored))) as db:
        assert not _effects(db, tool)
    coordinator = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (coordinator.status().expires_at or 0) < time.time(), seconds=15)
    _child(stored, tool, "retry-then-sweep", key)
    report = json.loads((tmp_path / "reply.json").read_text())
    assert "error" not in report["answer"], report["answer"]
    with closing(sqlite3.connect(connection.store_path(stored))) as db:
        _check_effect(db, stored, tool, report)
    assert not report["failed"], report["reviews"]


@pytest.mark.timeout(110)
def test_sweep_of_a_rolled_back_save_without_a_resend(stored, tmp_path):
    _child(stored, "create_note", "before", "save")
    _child(stored, "create_note", "sweep-only", "save")
    report = json.loads((tmp_path / "reply.json").read_text())
    assert report["swept"] == 1
    (review,) = report["reviews"]
    row = review["queued_write"]
    assert row["state"] == "failed" and row["input_kept"]
    assert "The save did not commit." in json.dumps(review)
    assert "Send the save again." in json.dumps(review)
