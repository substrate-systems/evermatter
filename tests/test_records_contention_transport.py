"""A Records disclosure receipt and its authenticated reply share one outcome."""

import asyncio
import shutil
import sqlite3
import threading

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
from exomem.governance import receipts


@pytest.mark.anyio
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("surface", ["mcp", "rest"])
@pytest.mark.parametrize("cut", ["before-admission", "during-writer-check", "after-commit", "queued-access-change"])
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
    entered, finish, retired = (threading.Event() for _ in range(3))
    prepared = threading.Event()
    real_origin_check = auth_sessions.origin_session_active
    committed_disclosures = []

    def hold_writer():
        entered.set()
        assert finish.wait(10)

    async def live_origin(who):
        return (cut == "queued-access-change" or not retired.is_set()) and await real_origin_check(who)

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
    if cut == "queued-access-change":
        def queue_instead(*_args):
            finish.set()
            return False

        monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", queue_instead)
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
            if cut == "after-commit":
                assert response.status_code == 200
                assert "Witnessed row" in response.text
                assert len(committed_disclosures) == 1
            else:
                assert "Witnessed row" not in response.text
                assert "authorization session is unavailable" in response.text.lower()
                assert not committed_disclosures
        finally:
            finish.set()
            await holding
