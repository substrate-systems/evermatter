"""A Records disclosure receipt and its authenticated reply share one outcome."""

import asyncio
import json
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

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

from evermatter import access, auth_sessions, local_ingress, server, server_auth
from evermatter.collection_store import governance, runtime
from evermatter.governance import connector_boundary, lifecycle, receipts
from evermatter.governance.authorization_request import RecordsRelease
from evermatter.query_engine.runtime import current_deadline


@pytest.mark.anyio
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n    remark: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("surface", ["mcp", "rest"])
@pytest.mark.parametrize("cut", [
    "before-admission", "during-writer-check", "after-commit", "queued-access-change", "queued-oversized-access",
    "revoked-during-proof", "receipt-storage-unavailable", "compatible-appends", "connector-restricted",
    "new-hold", "access-after-store-read", "access-comment-at-cutoff", "access-comment-after-cutoff",
    "contributor-before-cutoff", "contributor-after-cutoff", "credential-reread", "deadline-in-final-marker-check",
    "brief-writer-lock", "revoked-at-connector-check", "access-during-origin", "queued-access-during-origin",
    "connector-revised-during-origin",
])
async def test_records_wire_disclosure_matches_the_sidecar_commit(
    managed, service, monkeypatch, tmp_path, surface, cut,  # noqa: F811 - shared pytest fixtures
):
    root = service.root
    schema_refs = "Knowledge Base/_Schema/references"
    shutil.copytree(FIXTURE_VAULT / schema_refs, root / schema_refs)
    monkeypatch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("EVERMATTER_OAUTH_STORAGE_URL", raising=False)
    # This fixture uses a fake multi-host writer coordinator and local OAuth storage.
    monkeypatch.setattr(server_auth, "_shared_storage_settings", lambda: None)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "fixture-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "fixture-secret")
    monkeypatch.setenv("EVERMATTER_GITHUB_USERNAME", "example-owner")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", f"github:{OWNER_ID}")
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", REST_KEY)
    app = _real_app(tmp_path)
    identity = auth_sessions.SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")
    local_authority = server_auth.build_local_session_authority()
    public_authority = server_auth.build_session_authority(base_url=ISSUER)
    local, _ = await local_authority.issue(
        client_id="local-fixture", scopes=list(local_ingress.LOCAL_SCOPES), identity=identity,
    )
    public, _ = await public_authority.issue(
        client_id="public-fixture", scopes=["exomem:read"], identity=identity,
    )

    store_server = runtime._server(root)
    note_path = call(root, "remember", title="Transport witness", slug="transport-witness", suggestions=False,
                     content="# Transport witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    item = {"title": "Witnessed row", "target_path": note_path}
    fixture_credential = "Authorization: Bearer sk-proj-" + "example" * 8
    fields = ["title", "target_path"]
    if cut == "credential-reread":
        item["remark"] = fixture_credential
        fields.append("remark")
    assert call(root, "record_memory", action="append", collection=CID, item=item,
                why="record the witness")["outcome"] == "committed"
    query = {"action": "query", "collection": CID, "columns": fields}
    first = store_server.call(lambda: call(root, "record_memory", **query), read_only=True, wake_maintenance=False)
    witness, = (row for row in first["rows"] if row["title"] == "Witnessed row")
    entered, finish, retired = (threading.Event() for _ in range(3))
    prepared, source_fixed = threading.Event(), threading.Event()
    real_origin_check = auth_sessions.origin_session_active
    committed_disclosures, credential_audits = [], []
    source_proof_attempts = 0
    proving_source = False
    lock_holder = None

    def hold_writer():
        entered.set()
        assert finish.wait(10)

    def change_witness():
        assert call(root, "record_memory", action="update", collection=CID, item_id=witness["id"],
                    changes={"target_path": ""}, why="remove the contributor's target")["outcome"] == "committed"

    async def live_origin(who):
        if cut == "contributor-after-cutoff" and source_fixed.is_set() and not retired.is_set():
            finish.set()
            await asyncio.get_running_loop().run_in_executor(None, change_witness)
            retired.set()
        if not retired.is_set() and (source_fixed.is_set() or cut.startswith("queued-") and prepared.is_set()):
            if cut in {"access-during-origin", "queued-access-during-origin"}:
                access.access_config_path(root).write_text("excluded: ['Records/**']\n", encoding="utf-8")
                retired.set()
            elif cut == "connector-revised-during-origin":
                retired.set()
        still_live = (cut.startswith("queued-") or cut in {"receipt-storage-unavailable", "compatible-appends",
                      "connector-restricted", "new-hold", "access-after-store-read", "contributor-before-cutoff",
                      "contributor-after-cutoff", "credential-reread", "access-comment-at-cutoff",
                      "access-comment-after-cutoff", "deadline-in-final-marker-check", "brief-writer-lock",
                      "revoked-at-connector-check", "access-during-origin", "connector-revised-during-origin"}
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
        if event["event_type"] == "credential_block":
            audit = real_append(root, **event)
            credential_audits.append(audit["event_id"])
            return audit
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

    read_inside_reasons = []
    note_read_inside = runtime.connection.note_read_inside

    def record_read_inside(reason):
        read_inside_reasons.append(reason)
        note_read_inside(reason)

    monkeypatch.setattr(runtime.connection, "note_read_inside", record_read_inside)
    monkeypatch.setattr(auth_sessions, "origin_session_active", live_origin)
    monkeypatch.setattr(receipts, "append_event", append)
    monkeypatch.setattr(receipts, "_receipt_append_target", prepare)
    monkeypatch.setattr(service.manager, "validate_fencing_token", verify_writer)
    release_proof = governance.recheck_records_query_release
    require_sources = governance.OperationAuthorization._require_query_sources

    def edit_access_comment(root):
        access.access_config_path(root).write_text("excluded: []\n# A comment change only\n", encoding="utf-8")
        retired.set()

    def change_after_proving_sources(operation, *args, **kwargs):
        require_sources(operation, *args, **kwargs)
        if proving_source and not retired.is_set():
            edit_access_comment(root)

    if cut == "access-comment-at-cutoff":
        monkeypatch.setattr(governance.OperationAuthorization, "_require_query_sources", change_after_proving_sources)

    def check_source(root, handle, proof):
        nonlocal source_proof_attempts, proving_source
        source_proof_attempts += 1
        if cut == "credential-reread" and not retired.is_set():
            retired.set()
            governance.OperationAuthorization.refuse(governance._StaleQueryHistoryProjection)
        if cut in {"compatible-appends", "contributor-before-cutoff"} and not retired.is_set():
            finish.set()
            with ThreadPoolExecutor(max_workers=1) as writer:
                if cut == "contributor-before-cutoff":
                    writer.submit(change_witness).result(timeout=5)
                else:
                    for index in range(3):
                        append = writer.submit(call, root, "record_memory", action="append", collection=CID,
                                               item={"title": f"Later row {index}"}, why="record the later row")
                        assert append.result(timeout=5)["outcome"] == "committed"
            retired.set()
        if cut == "new-hold" and not retired.is_set():
            # The owner's append that the schema refuses keeps its item as a hold, which changes
            # what the release decides without moving the audit head. A boolean has no exact
            # conversion to text, so the append stays refused.
            finish.set()
            with ThreadPoolExecutor(max_workers=1) as writer:
                held = writer.submit(call, root, "record_memory", action="append", collection=CID,
                                     item={"title": "Held row", "remark": True},
                                     why="retain the candidate").exception(timeout=5)
            assert held.code == "SCHEMA_FIELD_TYPE" and held.details["held"]["held_id"], held
            retired.set()
        proving_source = True
        try:
            stamp = release_proof(root, handle, proof)
        finally:
            proving_source = False
        source_fixed.set()
        if cut == "access-after-store-read":
            access.access_config_path(root).write_text("excluded: ['Records/**']\n", encoding="utf-8")
            retired.set()
        if cut == "access-comment-after-cutoff" and not retired.is_set():
            edit_access_comment(root)
        if cut in {"revoked-during-proof", "connector-restricted"}:
            retired.set()
        return stamp

    monkeypatch.setattr(governance, "recheck_records_query_release", check_source)
    if cut == "revoked-at-connector-check":
        loop = asyncio.get_running_loop()
        require_boundary = RecordsRelease.require_boundary
        authority, bearer = (public_authority, public) if surface == "mcp" else (local_authority, local)

        async def revoke():
            assert await authority.revoke_bearer(bearer, reason="fixture logout")
            assert await authority.validate(bearer) is None

        def check_boundary_then_revoke(release, **kwargs):
            revision = require_boundary(release, **kwargs)
            if not retired.is_set():
                assert source_fixed.is_set()
                asyncio.run_coroutine_threadsafe(revoke(), loop).result(timeout=3)
                retired.set()
            return revision

        monkeypatch.setattr(RecordsRelease, "require_boundary", check_boundary_then_revoke)
    if cut == "brief-writer-lock":
        require_boundary = RecordsRelease.require_boundary

        def hold_local_writer():
            with service.manager._lock:
                retired.set()
                time.sleep(0.1)

        def check_boundary_then_hold(release, **kwargs):
            nonlocal lock_holder
            revision = require_boundary(release, **kwargs)
            if lock_holder is None:
                lock_holder = threading.Thread(target=hold_local_writer)
                lock_holder.start()
                assert retired.wait(1)
            return revision

        monkeypatch.setattr(RecordsRelease, "require_boundary", check_boundary_then_hold)
    if cut == "deadline-in-final-marker-check":
        marker_ancestry = lifecycle._receipt_marker_ancestry

        def expire_during_scan(root):
            if source_fixed.is_set() and not retired.is_set():
                deadline = current_deadline()
                assert deadline is not None
                deadline.cpu_ms = 0
                retired.set()
            return marker_ancestry(root)

        monkeypatch.setattr(lifecycle, "_receipt_marker_ancestry", expire_during_scan)
    if cut in {"connector-restricted", "connector-revised-during-origin"}:
        release_view = connector_boundary.release_view

        def check_boundary(root, who):
            revision, unrestricted = release_view(root, who)
            if not retired.is_set():
                return revision, unrestricted
            if cut == "connector-revised-during-origin":
                return (*revision, "fixture-change"), unrestricted
            return revision, False

        monkeypatch.setattr(connector_boundary, "release_view", check_boundary)
    if cut.startswith("queued-"):
        def queue_instead(*_args):
            finish.set()
            return False

        monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", queue_instead)
    if cut == "queued-oversized-access":
        from pathlib import Path

        from evermatter.collection_store.governance import OperationAuthorization
        from evermatter.query_engine.runtime import current_queued_checkpoint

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
            if cut in {"after-commit", "compatible-appends", "contributor-after-cutoff",
                       "credential-reread", "brief-writer-lock", "access-comment-at-cutoff",
                       "access-comment-after-cutoff", "new-hold"}:
                if cut == "new-hold":
                    # The hold lands before the release cutoff, whose proof reads the store live
                    # and decides the hold with the page. The hold changes nothing this page
                    # releases, so the page goes out once at its pinned commit, without a fresh
                    # snapshot.
                    assert source_proof_attempts == 1
                if cut.startswith("access-comment-"):
                    # A comment edit changes the Access bytes that the release proved, so the page
                    # is withheld and one fresh snapshot, proved under the edited bytes, answers
                    # (design D4).
                    assert source_proof_attempts == 2
                assert response.status_code == 200
                assert "Witnessed row" in response.text and "Later row" not in response.text
                if "text/event-stream" in response.headers.get("content-type", ""):
                    events = (
                        json.loads(line.removeprefix("data:"))
                        for line in response.text.splitlines()
                        if line.startswith("data:") and line.removeprefix("data:").strip()
                    )
                    envelope = next(event for event in events if "result" in event)
                else:
                    envelope = response.json()
                if surface == "mcp":
                    result = envelope["result"]
                    envelope = result["structuredContent"]
                    if "data" not in envelope and "rows" not in envelope:
                        envelope = json.loads(result["content"][0]["text"])
                page = envelope.get("data", envelope)
                assert "snapshot" in page, page
                assert page["snapshot"] == first["snapshot"]
                shown, = (row for row in page["rows"] if row["title"] == "Witnessed row")
                assert shown["target_path"] == note_path
                assert len(committed_disclosures) == 1
                if cut == "credential-reread":
                    assert fixture_credential not in response.text
                    disclosure, = committed_disclosures
                    assert credential_audits == [
                        uuid.uuid5(uuid.NAMESPACE_URL, f"credential:{disclosure}").hex,
                    ]
            elif cut == "contributor-before-cutoff":
                assert first["snapshot"] not in response.text and note_path not in response.text
                if "COLLECTION_STORE_BUSY" in response.text:
                    assert not committed_disclosures
                else:
                    assert "Witnessed row" in response.text and len(committed_disclosures) <= 1
            elif cut in {"access-after-store-read", "access-during-origin"}:
                # The exclusion lands after the page's proof, so the page is withheld. Under the exclusion the
                # read's one fresh snapshot reads by the ordinary release path, beside the held store thread and
                # never waiting for the lease (task 4.2, design D8). The exclusion names none of the page's rows, so
                # only the read's path shows that the fresh try read as the restricted caller.
                assert read_inside_reasons == ["restricted_release"]
                assert source_proof_attempts == 1 and not holding.done()
                assert response.status_code == 200
                assert "Witnessed row" in response.text and "QUERY_RELEASE_CHANGED" not in response.text
                assert len(committed_disclosures) == 1
            elif cut == "deadline-in-final-marker-check":
                assert source_proof_attempts == 1
                assert "Witnessed row" not in response.text
                assert "QUERY_TIMEOUT" in response.text
                assert not committed_disclosures
            elif cut.startswith("queued-"):
                # A change of the release rules is no move of the lease (design D8).
                assert "Witnessed row" not in response.text
                assert "QUERY_RELEASE_CHANGED" in response.text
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
            if lock_holder is not None:
                await asyncio.to_thread(lock_holder.join, 2)
