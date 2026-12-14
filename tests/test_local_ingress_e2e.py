"""Authenticated local ingress through a real managed worker process.

The shipped worker (`python -m evermatter.service_manager worker`) runs as a
subprocess on a private Unix socket with the environment a manager with a
local listener gives it. The manager's `ServiceIngress` and `LocalListener`
sit in front of that socket exactly as `service_manager.serve` wires them.
All tokens and ids are synthetic.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import signal
import subprocess
import sys

import httpx
import pytest

from evermatter import local_ingress
from evermatter.auth_sessions import SessionAuthority, SessionIdentity
from evermatter.governance import raw_protection
from evermatter.service_ingress import (
    INGRESS_KEY_ENV,
    INGRESS_PROOF_HEADER,
    INGRESS_STAMP_HEADER,
    LocalListener,
    ServiceIngress,
)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Managed service runtime is Linux-only")

KEY = "e2e-manager-proof"
ROOT = "local-ingress-e2e-signing-root"
ISSUER = "https://memory.example"
OWNER_ID = 42
MCP_HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "local-e2e", "version": "1"},
    },
}


def _worker_environment(tmp_path, home) -> dict[str, str]:
    """The environment a manager with a local listener gives its worker, with synthetic credentials."""
    env = dict(os.environ)
    env.update(
        {
            "FASTMCP_HOME": str(home),
            "EVERMATTER_BASE_URL": ISSUER,
            "GITHUB_CLIENT_ID": "fixture-client",
            "GITHUB_CLIENT_SECRET": "fixture-secret",
            "EVERMATTER_GITHUB_USERNAME": "fixture-owner",
            "EVERMATTER_GITHUB_USER_ID": str(OWNER_ID),
            "EVERMATTER_JWT_SIGNING_KEY": ROOT,
            "EVERMATTER_REST_API_KEY": "e2e-owner-rest-key",
            "EVERMATTER_UPLOAD_TOKEN": "e2e-static-upload-token",
            # The public cap stands for the proxy edge's; loopback never crosses it.
            "EVERMATTER_UPLOAD_MAX_BYTES": "64",
            "EVERMATTER_LOCAL_UPLOAD_MAX_BYTES": "4096",
            "EVERMATTER_UPLOAD_SESSION_MAX_BYTES": "65536",
            "EVERMATTER_LOG_DIR": str(tmp_path / "logs"),
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "leases"),
            INGRESS_KEY_ENV: KEY,
        }
    )
    for name in ("EVERMATTER_OAUTH_STORAGE_URL", "EVERMATTER_WRITER_LEASE_URL"):
        env.pop(name, None)
    return env


def _start_worker(socket_path, env: dict[str, str], log) -> subprocess.Popen:
    """The shipped worker on its private socket, as the manager starts it."""
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "evermatter.service_manager",
            "worker",
            "--socket",
            str(socket_path),
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
        ],
        env=env,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )


def _stop(worker: subprocess.Popen) -> None:
    if worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(worker.pid, signal.SIGKILL)
            worker.wait()


async def _healthy(upstream: httpx.AsyncClient, worker: subprocess.Popen, log_path) -> None:
    async with asyncio.timeout(60):
        while True:
            if worker.poll() is not None:
                pytest.fail(log_path.read_text()[-5000:])
            try:
                if (await upstream.get("/health", timeout=0.5)).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)


def _local_authority(home) -> SessionAuthority:
    return SessionAuthority.local(
        directory=home / "oauth-sessions",
        signing_root=ROOT,
        issuer=local_ingress.LOCAL_ISSUER,
        audience=local_ingress.LOCAL_AUDIENCE,
    )


def test_threat_scenarios_hold_through_a_real_worker_behind_the_real_ingress(
    vault, tmp_path
) -> None:
    from evermatter.service_manager import private_directory

    directory = private_directory(tmp_path / "private")
    socket_path = directory / "worker.sock"
    home = tmp_path / "auth-home"
    env = _worker_environment(tmp_path, home)
    log = (tmp_path / "worker.log").open("w")

    def start_worker() -> subprocess.Popen:
        return _start_worker(socket_path, env, log)

    workers = [start_worker()]
    identity = SessionIdentity(github_user_id=OWNER_ID, github_login="fixture-owner")
    session_secrets: list[str] = []

    async def scenario() -> None:
        local_authority = _local_authority(home)
        public_authority = SessionAuthority.local(
            directory=home / "oauth-sessions",
            signing_root=ROOT,
            issuer=ISSUER,
            audience=f"{ISSUER}/mcp",
        )
        local_token, local_record = await local_authority.issue(
            client_id="home", scopes=list(local_ingress.LOCAL_SCOPES), identity=identity
        )
        public_token, _ = await public_authority.issue(
            client_id="remote", scopes=["exomem:read", "exomem:write"], identity=identity
        )
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket_path), retries=0),
            base_url="http://localhost",
            trust_env=False,
            timeout=None,
        ) as upstream:

            async def healthy() -> None:
                await _healthy(upstream, workers[-1], tmp_path / "worker.log")

            await healthy()
            ingress = ServiceIngress(ingress_key=KEY)
            ingress.resume(upstream)
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=LocalListener(ingress)),
                    base_url="http://127.0.0.1:8764",
                ) as local,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=ingress), base_url=ISSUER
                ) as public,
            ):

                def bearer(token: str) -> dict[str, str]:
                    return {**MCP_HEADERS, "authorization": f"Bearer {token}"}

                # R4: the audience is the ingress, both ways.
                accepted = await local.post("/mcp", headers=bearer(local_token), json=INITIALIZE)
                assert accepted.status_code == 200, accepted.text
                oauth_on_local = await local.post(
                    "/mcp", headers=bearer(public_token), json=INITIALIZE
                )
                assert oauth_on_local.status_code == 401
                assert "resource_metadata" not in oauth_on_local.headers.get(
                    "www-authenticate", ""
                )
                key_on_local = await local.post(
                    "/mcp", headers=bearer("e2e-owner-rest-key"), json=INITIALIZE
                )
                assert key_on_local.status_code == 401
                local_on_public = await public.post(
                    "/mcp", headers=bearer(local_token), json=INITIALIZE
                )
                assert local_on_public.status_code == 401
                assert "resource_metadata" in local_on_public.headers["www-authenticate"]
                oauth_on_public = await public.post(
                    "/mcp", headers=bearer(public_token), json=INITIALIZE
                )
                assert oauth_on_public.status_code == 200, oauth_on_public.text

                # R2: a forged stamp through the public listener is stripped,
                # even carrying the real proof.
                forged = await public.post(
                    "/mcp",
                    headers={
                        **bearer(local_token),
                        INGRESS_STAMP_HEADER.decode(): "local",
                        INGRESS_PROOF_HEADER.decode(): KEY,
                    },
                    json=INITIALIZE,
                )
                assert forged.status_code == 401
                assert "resource_metadata" in forged.headers["www-authenticate"]

                # R2: what an older, non-stripping manager would forward.
                unproven = await upstream.post(
                    "/mcp",
                    headers={**bearer(local_token), INGRESS_STAMP_HEADER.decode(): "local"},
                    json=INITIALIZE,
                )
                assert unproven.status_code == 403

                # R3: the door refuses before the worker, whatever the token.
                for headers, path, status in (
                    ({"cf-ray": "8f00000000000000-AMS"}, "/mcp", 403),
                    ({"origin": "https://evil.example"}, "/mcp", 403),
                    ({"host": "localhost:8764"}, "/mcp", 403),
                    ({}, "/control/promote", 404),
                    ({}, "/download", 404),
                    ({}, "/metrics.json", 404),
                ):
                    refused = await local.post(
                        path, headers={**bearer(local_token), **headers}, json=INITIALIZE
                    )
                    assert refused.status_code == status, (path, headers, refused.text)

                # R7: /upload with the local token, bytes only.
                upload = await local.post(
                    "/upload",
                    headers={"authorization": f"Bearer {local_token}"},
                    files={"file": ("note.txt", b"local e2e bytes", "text/plain")},
                    data={"scope": "Local", "category": "E2E"},
                )
                assert upload.status_code == 201, upload.text
                assert (vault / upload.json()["path"]).read_bytes() == b"local e2e bytes"

                # A private export over the public cap lands whole and owner-only
                # over loopback; the public listener still refuses its size.
                export = bytes(range(256)) * 4
                protected = await local.post(
                    "/upload",
                    headers={"authorization": f"Bearer {local_token}"},
                    files={"file": ("export.zip", export, "application/zip")},
                    data={"scope": "Local", "category": "Exports", "raw_protection": "1"},
                )
                assert protected.status_code == 201, protected.text
                stored = protected.json()["path"]
                assert raw_protection.marked(stored), stored
                assert (vault / stored).read_bytes() == export
                held = await local.post(
                    "/upload",
                    headers={"authorization": f"Bearer {local_token}"},
                    files={"file": ("export.zip", export, "application/zip")},
                    data={"hold": "1", "raw_protection": "1"},
                )
                assert held.status_code == 400, held.text
                public_upload = await public.post(
                    "/upload",
                    headers={"authorization": "Bearer e2e-static-upload-token"},
                    files={"file": ("export.zip", export, "application/zip")},
                    data={"scope": "Public", "category": "Exports"},
                )
                assert public_upload.status_code == 413, public_upload.text

                # R8: a file over both single-request caps goes in parts, and a
                # dropped part resumes at the offset the server reports.
                async def open_session(
                    client, credential: str, filename: str, data: bytes
                ) -> tuple[str, dict]:
                    metadata = {
                        "filename": filename,
                        "scope": "Local",
                        "category": "Sessions",
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                    created = await client.post(
                        "/upload/sessions",
                        headers={
                            "authorization": f"Bearer {credential}",
                            "tus-resumable": "1.0.0",
                            "upload-length": str(len(data)),
                            "upload-metadata": ",".join(
                                f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in metadata.items()
                            ),
                        },
                    )
                    assert created.status_code == 201, created.text
                    session_secrets.append(created.headers["exomem-upload-secret"])
                    return created.headers["location"], {
                        "authorization": f"Bearer {credential}",
                        "tus-resumable": "1.0.0",
                        "exomem-upload-secret": created.headers["exomem-upload-secret"],
                    }

                async def send(client, location: str, headers: dict, offset: int, body) -> httpx.Response:
                    return await client.patch(
                        location,
                        headers={
                            **headers,
                            "upload-offset": str(offset),
                            "content-type": "application/offset+octet-stream",
                        },
                        content=body,
                    )

                async def committed(client, location: str, headers: dict) -> dict:
                    async with asyncio.timeout(30):
                        while True:
                            state = (await client.get(location, headers=headers)).json()
                            if state["state"] in ("committed", "failed"):
                                assert state["state"] == "committed", state
                                return state["receipt"]
                            await asyncio.sleep(0.05)

                export = bytes((n * 7) % 251 for n in range(12_000))
                location, headers = await open_session(local, local_token, "samples.bin", export)
                first = await send(local, location, headers, 0, export[:4000])
                assert first.status_code == 204, first.text
                assert first.headers["upload-offset"] == "4000"

                async def dropped():
                    yield export[4000:7000]
                    raise ConnectionResetError("the client's connection dropped")

                with contextlib.suppress(httpx.HTTPError, ConnectionError):
                    await send(local, location, headers, 4000, dropped())
                # The service restarts before the client returns: the new worker
                # re-reads the session and re-hashes the bytes it holds.
                ingress.pause()
                _stop(workers[-1])
                workers.append(start_worker())
                await healthy()
                ingress.resume()
                held = await local.head(location, headers=headers)
                assert held.status_code == 200, held.text
                offset = int(held.headers["upload-offset"])
                assert 4000 <= offset <= 7000
                rest = await send(local, location, headers, offset, export[offset:])
                assert rest.status_code == 204, rest.text
                receipt = await committed(local, location, headers)
                assert receipt["hash"] == hashlib.sha256(export).hexdigest()
                assert (vault / receipt["path"]).read_bytes() == export

                # The public listener takes the same session with its upload token.
                small = b"public session bytes " * 10
                location, headers = await open_session(
                    public, "e2e-static-upload-token", "public-samples.bin", small
                )
                for start in range(0, len(small), 60):
                    part = await send(public, location, headers, start, small[start : start + 60])
                    assert part.status_code == 204, part.text
                receipt = await committed(public, location, headers)
                assert (vault / receipt["path"]).read_bytes() == small

                # R5: revocation closes the local door on the next request.
                await public_authority.tombstone(
                    local_record.session_id, reason="operator-revocation"
                )
                revoked = await local.post("/mcp", headers=bearer(local_token), json=INITIALIZE)
                assert revoked.status_code == 401
            await ingress.aclose()

    try:
        asyncio.run(scenario())
    finally:
        for worker in workers:
            _stop(worker)
        log.close()
    logs = [(tmp_path / "worker.log").read_text()] + [
        path.read_text(errors="replace")
        for path in (tmp_path / "logs").rglob("*")
        if path.is_file()
    ]
    assert len(session_secrets) == 2
    for secret in (KEY, "e2e-owner-rest-key", "exo_s1.", *session_secrets):
        assert all(secret not in text for text in logs)
    assert any(re.search(r'ingress"?\s*[:=]\s*"?local', text) for text in logs)


def _agenda(env: dict[str, str]) -> tuple[int, dict]:
    """Run the shipped `evermatter agenda` as a scheduled script would, and read its one JSON line."""
    done = subprocess.run(
        [sys.executable, "-I", "-m", "evermatter", "agenda"],
        env=env, capture_output=True, text=True, timeout=60,
    )
    lines = done.stdout.splitlines()
    assert len(lines) == 1, (done.returncode, done.stdout, done.stderr[-3000:])
    return done.returncode, json.loads(lines[0])


def test_a_script_reads_the_whole_agenda_from_the_running_service(vault, tmp_path) -> None:
    """A script on the owner's computer gets the whole agenda from the running service and nowhere else.

    Failures caught: a census that opens the vault named in the script's environment, a route the local token
    cannot reach, a row id that changes with each edit, a warming collection read as empty, and a stopped
    service reported as an empty agenda.
    """
    import sqlite3

    from test_agenda import VISITS, visits
    from test_agenda_census import CHORES, CHORES_PATH, chores, followed_plan
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import CID as WORK
    from test_collection_store_writer import manifest_path
    from test_local_ingress_listener import _Supervisor

    from evermatter import agenda, agenda_census
    from evermatter import service_manager as manager
    from evermatter.collection_store import connection
    from evermatter.lease_coordinator import start_embedded

    directory = manager.private_directory(tmp_path / "private")
    socket_path = directory / "worker.sock"
    home = tmp_path / "auth-home"
    # A store needs the single-host writer-lease coordinator; this one listens on a loopback port of its own.
    coordinator = start_embedded(tmp_path / "leases.sqlite", bearer_token="lease", operator_token="operator")
    env = _worker_environment(tmp_path, home)
    env.update({
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host", "EVERMATTER_WRITER_LEASE_URL": coordinator.url,
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "main", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "local",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
    })
    # The owner enrols the store offline with the first plan, as the product requires; the rest goes through REST.
    work = tmp_path / "work.md"
    work.write_text(sqlite_text(followed_plan()), encoding="utf-8")
    enrolled = subprocess.run(
        [sys.executable, "-I", "-m", "evermatter", "collections", "create", "--vault", str(vault),
         "--manifest-path", manifest_path("planning"), "--manifest-file", str(work), "--why", "plan the week"],
        env={**env, "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN": "operator"},
        capture_output=True, text=True, timeout=120,
    )
    assert enrolled.returncode == 0, (enrolled.stdout[-2000:], enrolled.stderr[-3000:])
    log = (tmp_path / "worker.log").open("w")
    worker = _start_worker(socket_path, env, log)
    identity = SessionIdentity(github_user_id=OWNER_ID, github_login="fixture-owner")
    sentinel = tmp_path / "no-vault-here"
    today = agenda.local_day(vault, dt.datetime.now(dt.UTC)).today

    async def scenario() -> None:
        token, _ = await _local_authority(home).issue(
            client_id="home", scopes=list(local_ingress.LOCAL_SCOPES), identity=identity
        )
        token_file = tmp_path / "local-token"
        token_file.write_text(token + "\n", encoding="ascii")
        token_file.chmod(0o600)
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket_path), retries=0),
            base_url="http://localhost", trust_env=False, timeout=None,
        ) as upstream:
            await _healthy(upstream, worker, tmp_path / "worker.log")
            ingress = ServiceIngress(ingress_key=KEY)
            ingress.resume(upstream)
            supervisor = _Supervisor(manager.private_directory(tmp_path / "manager"), ingress)
            public = manager.bind_local_listener(0)
            public_port = public.getsockname()[1]
            public.close()
            local = manager.bind_local_listener(0)
            local_port = local.getsockname()[1]
            serving = asyncio.create_task(
                manager.serve(supervisor, host="127.0.0.1", port=public_port, local_socket=local)
            )
            # The script's environment names only the token and the port, and a vault path that does not exist.
            script = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(tmp_path / "script-home"),
                "XDG_CONFIG_HOME": str(tmp_path / "script-config"),
                "EVERMATTER_LOCAL_TOKEN_FILE": str(token_file),
                "EVERMATTER_LOCAL_PORT": str(local_port),
                "EVERMATTER_VAULT_PATH": str(sentinel),
            }
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{local_port}", trust_env=False, timeout=120,
                headers={"authorization": f"Bearer {token}"},
            ) as client:
                async with asyncio.timeout(10):
                    while supervisor.local_port != local_port:
                        await asyncio.sleep(0.02)

                async def rest(command: str, **arguments) -> dict:
                    reply = await client.post(f"/api/{command}", json=arguments)
                    assert reply.headers.get("content-type", "").startswith("application/json"), (
                        reply.status_code, reply.text[:2000])
                    body = reply.json()
                    assert reply.status_code == 200 and body["success"] is True, body
                    return body["data"]

                async def census() -> tuple[int, dict]:
                    return await asyncio.to_thread(_agenda, script)

                # 1. Two plans, one with a follow-up declaration and one area, and one dated Records collection.
                await rest("plan_memory", action="create", manifest_path=CHORES_PATH,
                           manifest_text=sqlite_text(chores()), why="plan the chores")
                await rest("record_memory", action="create",
                           manifest_path="Knowledge Base/Records/Visits/_collection.md",
                           manifest_text=visits(), why="book visits")
                await rest("plan_memory", action="add", collection="Work", why="plan it", item={
                    "title": "Await the quote", "kind": "outcome", "status": "waiting",
                    "commitment": "committed", "horizon": "week", "window_start": today.isoformat(),
                    "assignee": "builder"})
                await rest("plan_memory", action="add", collection="Work", why="plan it",
                           item={"title": "Garden", "kind": "area"})
                await rest("plan_memory", action="add", collection="Chores", why="plan it",
                           item={"title": "Sweep the yard", "status": "candidate"})
                await rest("record_memory", action="append", collection="Visits", why="book it", item={
                    "title": "Dentist", "phase": "booked",
                    "begins": f"{today + dt.timedelta(days=1)}T08:00:00Z"})

                # 2-4. The census, through the lean CLI, with every part and the declared values.
                code, answer = await census()
                assert code == 0 and answer["success"] is True, answer
                first = answer["data"]
                assert first["complete"] is True, first["unchecked"]
                print("census:", json.dumps({key: first[key] for key in ("complete", "counts", "unchecked")}))
                assert list(first["counts"]) == list(agenda_census.PARTS)
                assert first["counts"] == {"today": 1, "waiting": 0, "overdue": 0, "next_days": 1,
                                           "ended_open": 0, "open": 1}
                rows = {row["title"]: row for row in first["rows"]}
                assert set(rows) == {"Await the quote", "Dentist", "Sweep the yard"}
                quote = rows["Await the quote"]
                assert quote["owner_key"] == "builder"
                assert quote["commitment"] == {"value": "committed", "attributes": {"agreed": True}}
                coverage = {(entry["entry"], entry["collection_id"]): entry for entry in first["coverage"]}
                assert coverage[("no_delivery_state", WORK)]["rows"] == 1
                assert ("no_owner_role", CHORES) in coverage and ("no_owner_role", WORK) not in coverage
                assert not sentinel.exists()

                # 5. An edit keeps the row's id and gives it a new part id.
                view = await rest("plan_memory", action="query", collection="Work")
                (planned,) = [row for row in view["rows"] if row["title"] == "Await the quote"]
                await rest("plan_memory", action="update", collection="Work", item_id=planned["id"],
                           changes={"title": "Await the signed quote"}, why="rename it")
                code, answer = await census()
                assert code == 0, answer
                (edited,) = [row for row in answer["data"]["rows"] if row["id"] == quote["id"]]
                assert edited["title"] == "Await the signed quote" and edited["part_id"] != quote["part_id"]

                # 6. A collection whose date index is warming is named, and the census says it is incomplete.
                # Delete the state row, not clear its ready flag: the serving backfill rebuilds a row that is not
                # ready at once, but seeds a collection with no row only when its writer handle changes.
                with contextlib.closing(sqlite3.connect(connection.store_path(vault))) as store, store:
                    store.execute("DELETE FROM item_date_state WHERE collection_id=?", (VISITS,))
                code, answer = await census()
                assert code == 0 and answer["data"]["complete"] is False, answer
                warming = [entry for entry in answer["data"]["unchecked"] if entry["reason"] == "warming"]
                assert [entry["collection_id"] for entry in warming] == [VISITS]
                assert not sentinel.exists()

                # 7. A stopped service is an error, never an empty agenda.
                supervisor.runtime.pid = 0
                with pytest.raises(RuntimeError):
                    await asyncio.wait_for(serving, 30)
                code, answer = await census()
                assert code == 1 and answer["error"]["code"] == "LOCAL_SERVICE_UNREACHABLE", answer
            await ingress.aclose()

    try:
        asyncio.run(scenario())
    finally:
        _stop(worker)
        log.close()
        coordinator.close()
    assert not sentinel.exists()
