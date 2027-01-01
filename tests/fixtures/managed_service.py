"""Isolated managed transport fixture with durable OAuth and counted operations."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from evermatter.install_info import installed_version

ISSUER = "https://memory.example"
SIGNING_ROOT = "managed-upgrade-test-signing-root"


def event(root, kind, **fields):
    with (root / "events.jsonl").open("a") as handle:
        handle.write(json.dumps({"kind": kind, "pid": os.getpid(), **fields}) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def authority(root):
    from evermatter.auth_sessions import SessionAuthority

    return SessionAuthority.local(
        directory=root / "oauth", signing_root=SIGNING_ROOT, issuer=ISSUER, audience=ISSUER + "/mcp"
    )


async def token(root):
    from evermatter.auth_sessions import SessionIdentity

    bearer, _ = await authority(root).issue(
        client_id="managed-fixture",
        scopes=["exomem:read", "exomem:write"],
        identity=SessionIdentity(github_user_id=42, github_login="fixture-owner"),
    )
    path = root / "token"
    path.write_text(bearer)
    path.chmod(0o600)


def worker(root, socket_path, standby=False):
    from key_value.aio.stores.memory import MemoryStore
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse

    from evermatter import readiness, service_standby
    from evermatter.server import EvermatterFastMCP
    from evermatter.server_transport import PrimeMcpSSEMiddleware
    from evermatter.service_ingress import WORKER_KEEP_ALIVE_SECONDS
    from evermatter.session_oauth import EvermatterSessionOAuthProxy

    vault_root = Path(os.environ["EVERMATTER_VAULT_PATH"])
    if (root / "fail-start").exists():
        raise SystemExit(2)
    # The shipped worker's startup step: prove the placement the supervisor pinned and offer the
    # stop reservation that a supervisor needs before it stops a worker whose release supports one.
    from evermatter import managed_stop, server_runtime

    paths = server_runtime.resolve_managed_placement()
    expected = os.environ.pop(managed_stop.EXPECTED_PLACEMENT_ENV, None)
    placement = server_runtime.checked_managed_placement(paths, expected, before="startup")
    managed_stop.configure_worker(socket_path, paths[0], placement=placement)
    if standby:
        # Snapshot adoption is measured against a real vault in
        # tests/test_standby_handoff_writes.py; this fixture owns the supervisor
        # lifecycle, so it supplies the adoption result and exercises the real
        # readiness, budget and promotion paths.
        from evermatter import epistemic_graph

        class _AdoptedIndex:
            def __init__(self, _vault_root):
                pass

            def adopt_published_snapshot(self, **_kwargs):
                return epistemic_graph.SnapshotAdoption(
                    True, reason="adopted", proved_token="fixture-checkpoint"
                )

        epistemic_graph.EpistemicGraphIndex = _AdoptedIndex
        service_standby.snapshot_token = lambda _root: "fixture-checkpoint"
        service_standby.enter_standby()
        (root / "standby.pid").write_text(str(os.getpid()))
        event(
            root, "standby-start", mark=os.environ.get("EVERMATTER_FIXTURE_MARK", ""),
            store_migration_owner=os.environ.get("EVERMATTER_STORE_MIGRATION_OWNER"),
        )
        readiness.mark_ready("lexical")
        if not (root / "standby-stalls").exists():
            service_standby.prove_graph_snapshot(vault_root)
            # The real corpus build settles the governed write gate.
            service_standby.build_semantic_corpus(vault_root)
            # Run the final warm step that the released migration readiness requires.
            service_standby.prepare_collections_migration(vault_root)
    else:
        (root / "worker.pid").write_text(str(os.getpid()))
        event(
            root, "worker-start",
            store_migration_owner=os.environ.get("EVERMATTER_STORE_MIGRATION_OWNER"),
        )

    class NoExternalTokens:
        required_scopes = []

        async def verify_token(self, token):
            return None

    oauth = EvermatterSessionOAuthProxy(
        session_authority=authority(root),
        upstream_authorization_endpoint="https://github.com/login/oauth/authorize",
        upstream_token_endpoint="https://github.com/login/oauth/access_token",
        upstream_client_id="fixture",
        upstream_client_secret="fixture-secret",
        upstream_revocation_endpoint=None,
        token_verifier=NoExternalTokens(),
        base_url=ISSUER,
        client_storage=MemoryStore(),
        jwt_signing_key=SIGNING_ROOT,
        require_authorization_consent=False,
    )
    app = EvermatterFastMCP("managed-fixture", auth=oauth)

    @app.tool
    async def counted(marker: str, delay: float = 0) -> dict:
        event(root, "start", marker=marker)
        await asyncio.sleep(delay)
        event(root, "done", marker=marker)
        return {"marker": marker, "pid": os.getpid()}

    @app.tool
    async def ignore_sigterm() -> dict:
        # A worker too busy to shut down cleanly: only SIGKILL ends it.
        import signal

        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        return {"pid": os.getpid()}

    @app.tool
    async def escaped_child(orphan_after_standby: bool = False) -> dict:
        if orphan_after_standby:
            code = """import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
os.setsid()
if os.fork() == 0:
    os.setsid()
    pid_path = root / 'orphan.pid.tmp'
    pid_path.write_text(str(os.getpid()))
    pid_path.replace(root / 'orphan.pid')
    time.sleep(120)
else:
    deadline = time.monotonic() + 20
    while not (root / 'standby.pid').exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""
            child = subprocess.Popen([sys.executable, "-c", code, str(root)])
            return {"pid": child.pid}
        child = subprocess.Popen(
            [sys.executable, "-c", "import os,time; os.setsid(); time.sleep(120)"]
        )
        (root / "escaped.pid").write_text(str(child.pid))
        return {"pid": child.pid}

    @app.custom_route("/health", methods=["GET"])
    async def health(request):
        return JSONResponse({"version": installed_version()})

    @app.custom_route("/health/ready", methods=["GET"])
    async def ready(request):
        if (root / "hold-ready").exists():
            # A cold warm that has not finished, such as a catalogue rebuild.
            return JSONResponse({"status": "warming"}, status_code=503)
        return JSONResponse(
            {"status": "ready", "cutover": service_standby.readiness_payload()}
        )

    @app.custom_route("/control/promote", methods=["POST"])
    async def promote(request):
        payload = json.loads(await request.body() or b"{}")
        record = service_standby.promote(vault_root, migrated=bool(payload.get("migrated")))
        (root / "worker.pid").write_text(str(os.getpid()))
        event(root, "promoted", migrated=bool(payload.get("migrated")))
        return JSONResponse(record)

    app.run(
        transport="http",
        stateless_http=True,
        middleware=[Middleware(PrimeMcpSSEMiddleware)],
        uvicorn_config={"uds": str(socket_path), "timeout_keep_alive": WORKER_KEEP_ALIVE_SECONDS},
        show_banner=False,
    )


async def daemon(root, port, unit, env_file=None):
    from evermatter.service_ingress import IngressLimits, ServiceIngress
    from evermatter.service_manager import (
        Supervisor,
        WorkerRuntime,
        enable_subreaper,
        private_directory,
        serve,
        verify_systemd_identity,
    )

    # The schema contract makes the directory a vault, which the placement proof resolves.
    schema = Path(os.environ["EVERMATTER_VAULT_PATH"]) / "Knowledge Base/_Schema"
    schema.mkdir(parents=True, exist_ok=True)
    (schema / "SKILL.md").write_text("# Schema\n")
    directory = private_directory(root / "managed")
    identity = verify_systemd_identity(unit) if unit else {"unit": "isolated-fixture"}
    enable_subreaper()
    await token(root)

    class FixtureRuntime(WorkerRuntime):
        async def inspect(self, target):
            result = await super().inspect(target)
            if (root / "declare-store-default").exists():
                verified = self._verified_state_compatibility
                if verified is not None:
                    from evermatter.collection_store import capability

                    declared = frozenset(verified[3] or ()) | {capability.VAULT_STORE_DEFAULT_V1}
                    self._verified_state_compatibility = (
                        verified[0], verified[1], verified[2], declared, verified[4],
                    )
            return result

        async def _spawn(self, command, *, standby=False, **options):
            # Forward the real _spawn's other options (a child's environment, its stdout).
            if "worker" in command:
                socket_path = self.standby_socket if standby else self.socket_path
                command = [
                    sys.executable,
                    __file__,
                    "worker",
                    str(root),
                    "--socket",
                    str(socket_path),
                ]
                if standby:
                    command.append("--standby")
            elif "--migrate-state" in command:
                # Every migrator form passes this option: `maintain` and the placement-pinned entry point.
                store_default = "--migrate-store-default" in command
                command = [sys.executable, __file__, "migrate", str(root)]
                if store_default:
                    command.append("--migrate-store-default")
            await super()._spawn(command, standby=standby, **options)

        async def store_default_plan(self, target):
            # The fixture's vault meets no precondition of the move, and its migrator below moves nothing either.
            return {"downtime": {"expected_seconds": 1.0}}

        def migration_required(self, target):
            if (root / "declare-migration").exists():
                return True, "descriptors_changed"
            return False, "declared_none"

    runtime = FixtureRuntime(
        directory / "worker.sock", host="127.0.0.1", port=port, environment_file=env_file
    )
    event(root, "supervisor-start", mark=os.environ.get("EVERMATTER_FIXTURE_MARK", ""))
    # A drain held by a real request in seconds, not the production 30 s, and a
    # cutover short enough that the stop's grace is its floor, not the 40 s remainder.
    drain = {
        name: float(os.environ[variable])
        for name, variable in (
            ("drain_timeout", "EVERMATTER_FIXTURE_DRAIN_SECONDS"),
            ("drain_start_age", "EVERMATTER_FIXTURE_DRAIN_START_AGE"),
            ("transition_timeout", "EVERMATTER_FIXTURE_CUTOVER_SECONDS"),
        )
        if variable in os.environ
    }
    manager = Supervisor(
        directory,
        initial_target={"python": sys.executable, "version": installed_version()},
        ingress=ServiceIngress(IngressLimits(heartbeat_interval=0.1)),
        runtime=runtime,
        identity=identity,
        **drain,
    )
    await serve(manager, host="127.0.0.1", port=port)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["daemon", "worker", "migrate"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--socket", type=Path)
    parser.add_argument("--unit")
    parser.add_argument("--standby", action="store_true")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--migrate-store-default", action="store_true")
    args = parser.parse_args()
    if args.mode == "daemon":
        asyncio.run(daemon(args.root, args.port, args.unit, args.env_file))
    elif args.mode == "worker":
        worker(args.root, args.socket, standby=args.standby)
    else:
        for name in ("worker.pid", "escaped.pid"):
            path = args.root / name
            if path.exists():
                try:
                    os.kill(int(path.read_text()), 0)
                except ProcessLookupError:
                    pass
                else:
                    raise RuntimeError("migration overlapped an old process")
        if args.migrate_store_default:
            event(
                args.root, "store-migrate",
                store_migration_owner=os.environ.get("EVERMATTER_STORE_MIGRATION_OWNER"),
            )
            print(json.dumps({
                "success": True,
                "data": {"vault_store": {"status": "migrated", "downtime": {"expected_seconds": 1.0}}},
            }))
        else:
            event(args.root, "migrate")
            time.sleep(0.25)


if __name__ == "__main__":
    main()
