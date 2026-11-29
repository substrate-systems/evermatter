"""A Records disclosure receipt and its authenticated reply share one outcome."""

import asyncio
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from conftest import FIXTURE_VAULT
from test_collection_store_service import CID, call, service  # noqa: F401 - shared service fixture
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_text
from test_local_ingress_worker import (
    ISSUER,
    OWNER_ID,
    REST_KEY,
    _mcp_body,
    _real_app,
    _real_doors,
    _RealWorker,
    managed,  # noqa: F401 - shared ingress fixture
)

from exomem import access, auth_sessions, local_ingress, server, server_auth
from exomem.collection_store import runtime
from exomem.governance import connector_boundary, receipts


@pytest.mark.anyio
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("surface", ["mcp", "rest"])
@pytest.mark.parametrize("cut", [
    "before-admission", "during-writer-check", "after-commit", "queued-access-change", "queued-oversized-access",
    "after-contributors", "receipt-storage-unavailable", "compatible-append", "connector-restricted",
    "revoked-during-refresh", "new-hold", "compatible-two-appends", "revoked-during-second-refresh",
    "access-after-store-read", "compatible-three-appends", "third-write-changes-contributor",
    "contributor-after-cutoff",
])
async def test_records_wire_disclosure_matches_the_sidecar_commit(
    managed, service, monkeypatch, tmp_path, surface, cut,  # noqa: F811 - shared pytest fixtures
):
    root = service.root
    schema_refs = "Knowledge Base/_Schema/references"
    shutil.copytree(FIXTURE_VAULT / schema_refs, root / schema_refs)
    monkeypatch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("EXOMEM_OAUTH_STORAGE_URL", raising=False)
    # This fixture uses a fake multi-host writer coordinator and local OAuth storage.
    monkeypatch.setattr(server_auth, "_shared_storage_settings", lambda: None)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "fixture-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "fixture-secret")
    monkeypatch.setenv("EXOMEM_GITHUB_USERNAME", "example-owner")
    monkeypatch.setenv("EXOMEM_OWNER_OAUTH_SUBJECT", f"github:{OWNER_ID}")
    monkeypatch.setenv("EXOMEM_REST_API_KEY", REST_KEY)
    app = _real_app(tmp_path)
    identity = auth_sessions.SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")
    local, _ = await server_auth.build_local_session_authority().issue(
        client_id="local-fixture", scopes=list(local_ingress.LOCAL_SCOPES), identity=identity,
    )
    public, _ = await server_auth.build_session_authority(base_url=ISSUER).issue(
        client_id="public-fixture", scopes=["exomem:read"], identity=identity,
    )

    store_server = runtime._server(root)
    note_path = call(root, "remember", title="Transport witness", slug="transport-witness", suggestions=False,
                     content="# Transport witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID,
                item={"title": "Witnessed row", "target_path": note_path},
                why="record the witness")["outcome"] == "committed"
    query = {"action": "query", "collection": CID, "columns": ["title", "target_path"]}
    first = store_server.call(lambda: call(root, "record_memory", **query), read_only=True, wake_maintenance=False)
    witness, = (row for row in first["rows"] if row["title"] == "Witnessed row")
    entered, finish, retired = (threading.Event() for _ in range(3))
    prepared = threading.Event()
    real_origin_check = auth_sessions.origin_session_active
    committed_disclosures = []

    def hold_writer():
        entered.set()
        assert finish.wait(10)

    async def live_origin(who):
        still_live = (cut.startswith("queued-") or cut in {"receipt-storage-unavailable", "compatible-append", "connector-restricted", "new-hold",
                                 "compatible-two-appends", "access-after-store-read", "compatible-three-appends",
                                 "third-write-changes-contributor", "contributor-after-cutoff"}
                      or not retired.is_set())
        return still_live and await real_origin_check(who)

    real_append = receipts.append_event
    target = receipts._receipt_append_target
    check_writer = service.manager.validate_fencing_token

    def prepare(*args, **kwargs):
        path = target(*args, **kwargs)
        prepared.set()
        return path

    def verify_writer(token):
        result = check_writer(token)
        if cut == "during-writer-check" and prepared.is_set():
            retired.set()
        return result

    def append(root, **event):
        if event["event_type"] != "disclosure":
            return real_append(root, **event)
        if cut == "receipt-storage-unavailable":
            retired.set()
            raise receipts.ReceiptError("fixture receipt evidence unavailable")
        if cut != "after-commit":
            original = event.get("admit")

            def deny_release():
                if cut == "before-admission":
                    retired.set()
                elif cut == "queued-access-change":
                    access.access_config_path(root).write_text("excluded: ['Records/**']\n", encoding="utf-8")
                    retired.set()
                if original is not None:
                    original()

            result = real_append(root, **{**event, "admit": deny_release})
            committed_disclosures.append(event["event_id"])
            return result
        mark_committed = event.get("on_commit")

        def close_after_commit():
            if mark_committed is not None:
                mark_committed()
            committed_disclosures.append(event["event_id"])
            retired.set()
            raise sqlite3.OperationalError("fixture receipt cleanup failed")

        return real_append(root, **{**event, "on_commit": close_after_commit})

    monkeypatch.setattr(auth_sessions, "origin_session_active", live_origin)
    monkeypatch.setattr(receipts, "append_event", append)
    monkeypatch.setattr(receipts, "_receipt_append_target", prepare)
    monkeypatch.setattr(service.manager, "validate_fencing_token", verify_writer)
    if cut in {"after-contributors", "compatible-append", "connector-restricted", "revoked-during-refresh",
               "new-hold", "compatible-two-appends", "revoked-during-second-refresh", "compatible-three-appends",
               "third-write-changes-contributor"}:
        from exomem.collection_store.governance import OperationAuthorization

        prove = OperationAuthorization._require_query_sources

        moves = 0

        def change_after_proof(operation, evidence, *, owner_only=False):
            nonlocal moves
            prove(operation, evidence, owner_only=owner_only)
            if not owner_only or not prepared.is_set() or retired.is_set():
                return
            if cut in {"compatible-append", "revoked-during-refresh", "compatible-two-appends",
                       "revoked-during-second-refresh", "compatible-three-appends", "third-write-changes-contributor"}:
                required = 1
                if cut in {"compatible-two-appends", "revoked-during-second-refresh"}:
                    required = 2
                elif cut in {"compatible-three-appends", "third-write-changes-contributor"}:
                    required = 3
                if moves < required:
                    moves += 1
                    finish.set()
                    with ThreadPoolExecutor(max_workers=1) as writer:
                        if cut == "third-write-changes-contributor" and moves == required:
                            mutation = writer.submit(call, root, "record_memory", action="update", collection=CID,
                                                     item_id=witness["id"], changes={"target_path": ""},
                                                     why="remove the contributor's target")
                        else:
                            mutation = writer.submit(call, root, "record_memory", action="append", collection=CID,
                                                     item={"title": f"Later row {moves}"}, why="record the later row")
                        assert mutation.result(timeout=5)["outcome"] == "committed"
                    if cut in {"revoked-during-refresh", "revoked-during-second-refresh"} or moves < required:
                        return
            if cut == "new-hold":
                # A held write changes release eligibility without moving the store's commit head.
                with closing(sqlite3.connect(runtime.connection.store_path(root))) as database, database:
                    database.execute(
                        "INSERT INTO held_candidates (held_id, collection_id, kind, candidate_json) "
                        "VALUES ('held-during-wire-read', ?, 'write-refusal', '{}')", (CID,),
                    )
            retired.set()

        monkeypatch.setattr(OperationAuthorization, "_require_query_sources", change_after_proof)
    if cut in {"access-after-store-read", "contributor-after-cutoff"}:
        from exomem.collection_store import governance

        unchanged = governance.records_release_unchanged

        def change_after_source_cutoff(handle, proof, head):
            result = unchanged(handle, proof, head)
            if not retired.is_set():
                assert result
                if cut == "access-after-store-read":
                    access.access_config_path(root).write_text("excluded: ['Records/**']\n", encoding="utf-8")
                else:
                    finish.set()
                    with ThreadPoolExecutor(max_workers=1) as writer:
                        result_future = writer.submit(call, root, "record_memory", action="update", collection=CID,
                                                      item_id=witness["id"], changes={"target_path": ""},
                                                      why="remove the contributor's target")
                        assert result_future.result(timeout=5)["outcome"] == "committed"
                retired.set()
            return result

        monkeypatch.setattr(governance, "records_release_unchanged", change_after_source_cutoff)
    if cut == "connector-restricted":
        release_view = connector_boundary.release_view

        def check_boundary(root, who):
            revision, unrestricted = release_view(root, who)
            return revision, unrestricted and not retired.is_set()

        monkeypatch.setattr(connector_boundary, "release_view", check_boundary)
    if cut.startswith("queued-"):
        def queue_instead(*_args):
            finish.set()
            return False

        monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", queue_instead)
    if cut == "queued-oversized-access":
        from pathlib import Path

        from exomem.collection_store.governance import OperationAuthorization
        from exomem.query_engine.runtime import current_queued_checkpoint

        policy_path = access.access_config_path(root)
        initialize = OperationAuthorization.__init__
        read_bytes = Path.read_bytes

        def change_after_pinning(operation, *args, **kwargs):
            if current_queued_checkpoint() is not None and not retired.is_set():
                policy_path.write_bytes(b"excluded: []\n" + b"#" * access.PUBLICATION_POLICY_MAX_BYTES)
                retired.set()
            return initialize(operation, *args, **kwargs)

        def reject_unbounded_read(path):
            assert path != policy_path or not retired.is_set()
            return read_bytes(path)

        monkeypatch.setattr(OperationAuthorization, "__init__", change_after_pinning)
        monkeypatch.setattr(Path, "read_bytes", reject_unbounded_read)
    async with app.router.lifespan_context(app), _real_doors(_RealWorker(app, local, public)) as doors:
        holding = asyncio.create_task(asyncio.to_thread(store_server.call, hold_writer, wake_maintenance=False))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            if surface == "mcp":
                body = _mcp_body(1)
                args = {key: value for key, value in query.items() if key != "action"}
                body["params"].update({"name": "query_records", "arguments": args})
                response = await doors.public.post(
                    "/mcp", headers={"Authorization": f"Bearer {public}", "Accept": "application/json, text/event-stream"},
                    json=body,
                )
            else:
                response = await doors.local.post("/api/record_memory", headers={"Authorization": f"Bearer {local}"},
                                                  json=query)
            assert retired.is_set(), response.text
            if cut in {"after-commit", "compatible-append", "compatible-two-appends", "compatible-three-appends",
                       "contributor-after-cutoff"}:
                assert response.status_code == 200
                assert "Witnessed row" in response.text and "Later row" not in response.text
                assert first["snapshot"] in response.text
                assert len(committed_disclosures) == 1
            elif cut == "third-write-changes-contributor":
                assert first["snapshot"] not in response.text and note_path not in response.text
                if "COLLECTION_STORE_BUSY" in response.text:
                    assert not committed_disclosures
                else:
                    assert "Witnessed row" in response.text and len(committed_disclosures) <= 1
            elif cut in {"new-hold", "access-after-store-read"}:
                assert "Witnessed row" not in response.text
                assert "COLLECTION_STORE_BUSY" in response.text
                assert not committed_disclosures
            elif cut == "receipt-storage-unavailable":
                if surface == "rest":
                    assert response.status_code == 503
                assert "GOVERNANCE_RECEIPT_UNAVAILABLE" in response.text
                assert "Witnessed row" not in response.text
            else:
                assert "Witnessed row" not in response.text
                assert "authorization session is unavailable" in response.text.lower()
                assert not committed_disclosures
        finally:
            finish.set()
            await holding
