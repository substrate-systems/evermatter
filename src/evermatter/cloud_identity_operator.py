"""Start a reviewed identity rewrite in the serving cell through break-glass exec."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import struct
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import cloud_cell, identity_rewrite, maintenance_jobs
from .cli_ops import OpError
from .governance import principal

# Linux abstract sockets belong to the pod's network namespace and leave no file after a restart.
_LIMIT = 4096
_TIMEOUT = 5
_SURFACE = identity_rewrite.CLOUD_OPERATOR_SURFACE
_PEER_CREDENTIALS = struct.Struct("3i")
_MODES = (identity_rewrite.REWRITE_MODE, identity_rewrite.ROLLBACK_MODE)


def _address(cell_id: str) -> str:
    return f"\0evermatter-identity-rewrite-v1-{cell_id}"


class IdentityRewriteControl:
    def __init__(self, vault_root: Path, cell_id: str) -> None:
        self._vault_root = vault_root
        self._cell_id = cell_id

    async def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            peer = writer.get_extra_info("socket")
            _, uid, _ = _PEER_CREDENTIALS.unpack(
                peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_CREDENTIALS.size)
            )
            if uid != os.geteuid():
                return
            try:
                data = await asyncio.wait_for(reader.readline(), timeout=_TIMEOUT)
                result = await asyncio.to_thread(self._dispatch, json.loads(data))
            except OpError as error:
                # Job errors can name private paths. Return only the stable code.
                result = {"error": error.code}
            except (ValueError, TimeoutError):
                result = {"error": "INVALID_REQUEST"}
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        except ConnectionError:
            return
        finally:
            writer.close()

    def _dispatch(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict) or request.get("cell_id") != self._cell_id:
            raise OpError("WRONG_CELL", "The request must name the serving cell.")
        operation = request.get("operation")
        run_id = request.get("run_id")
        who = principal.cloud_owner_principal(self._cell_id, surface=_SURFACE)
        with principal.request_scope(who):
            maintenance_jobs.require_owner(self._vault_root)
            if operation == "preview":
                mode = request.get("mode")
                if mode not in _MODES:
                    raise ValueError("a preview needs a rewrite or rollback mode")
                return self._start(mode, dry_run=True)
            if operation not in ("start", "status") or not isinstance(run_id, str) or not run_id:
                raise ValueError("a start or status request needs a run ID")
            view = maintenance_jobs.job_status(self._vault_root, run_id)
            if view["mode"] not in _MODES or view["surface"] != _SURFACE:
                raise OpError("NOT_FOUND", "No operator identity rewrite has this run ID.")
            if operation == "status":
                result = {key: view[key] for key in (
                    "run_id", "mode", "preview", "state", "progress", "error_code", "planned", "committed", "skipped_changed",
                    "outcome_unknown",
                )}
                report = view.get("receipt", {}).get("result") or {}
                for key in ("skipped", "body_names_key"):
                    paths = report.get(key)
                    result[key] = None
                    if isinstance(paths, list):
                        result[key] = len(paths)
                    elif isinstance(paths, dict):
                        result[key] = paths.get("omitted")
                return result
            if cloud_cell.cloud_read_only_enabled():
                raise OpError("CLOUD_CELL_READ_ONLY", "Wait until the cell serves writes.")
            if not view["preview"] or view["state"] != maintenance_jobs.COMPLETED:
                raise OpError("MAINTENANCE_PLAN_REQUIRED", "Use the run ID of a completed preview.")
            if request.get("mode") != view["mode"]:
                raise OpError("MAINTENANCE_MODE_MISMATCH", "Name the mode shown in the reviewed preview.")
            why = request.get("why")
            if not isinstance(why, str) or not why.strip():
                raise ValueError("a start needs a reason")
            return self._start(
                view["mode"], dry_run=False, preview_run_id=run_id,
                plan_id=view["receipt"]["result"]["plan_id"], why=why.strip(),
            )

    def _start(self, mode: str, *, dry_run: bool, preview_run_id: str | None = None, **arguments: Any) -> dict[str, Any]:
        from . import capabilities, commands

        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "maintain_memory")

        def leaf(*args: Any, **kwargs: Any) -> Any:
            with identity_rewrite.cloud_operator_write():
                return command.leaf(*args, **kwargs)

        descriptor = capabilities.ActiveSurfaceDescriptor(_SURFACE, "full", True, (command.name,))
        with capabilities.active_surface(descriptor), identity_rewrite.cloud_operator_write():
            start = maintenance_jobs.start_leaf(
                replace(command, leaf=leaf) if mode == identity_rewrite.REWRITE_MODE and not dry_run else command,
                (self._vault_root,),
                {"mode": mode, "dry_run": dry_run, **arguments},
                preview_run_id=preview_run_id,
            )
            handle = start()
        return {key: handle[key] for key in ("run_id", "state", "started")}


def identity_rewrite_listener(inner, vault_root: Path, cell_id: str):
    @asynccontextmanager
    async def lifespan(server):
        async with inner(server) as state:
            if not hasattr(socket, "SO_PEERCRED"):
                yield state
                return
            control = IdentityRewriteControl(vault_root, cell_id)
            listener = await asyncio.start_unix_server(control.accept, path=_address(cell_id), limit=_LIMIT)
            async with listener:
                yield state

    return lifespan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cell_id")
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("preview").add_argument("mode", choices=_MODES)
    operations.add_parser("status").add_argument("run_id")
    start = operations.add_parser("start")
    start.add_argument("mode", choices=_MODES)
    start.add_argument("run_id", help="the completed preview's run ID")
    start.add_argument("--why", required=True)
    arguments = vars(parser.parse_args())
    request = json.dumps(arguments).encode() + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(_TIMEOUT)
        try:
            peer.connect(_address(arguments["cell_id"]))
        except OSError:
            raise SystemExit("The control is unavailable. Check that you are in the serving cell container.") from None
        try:
            peer.sendall(request)
            with peer.makefile("rb") as reply:
                result = json.loads(reply.readline(_LIMIT))
        except (OSError, ValueError):
            raise SystemExit("No control reply arrived. Repeat the same command to recover the outcome.") from None
    print(json.dumps(result))
    if "error" in result:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
