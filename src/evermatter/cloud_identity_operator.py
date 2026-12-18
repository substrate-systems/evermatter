"""Start a reviewed identity rewrite in the serving cell through break-glass exec."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import struct
import uuid
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import identity_rewrite, maintenance_jobs, serving_vault
from .cli_ops import OpError
from .governance import principal

# Linux abstract sockets belong to the pod's network namespace and leave no file after a restart.
_LIMIT = 4096
_TIMEOUT = 5
_SURFACE = identity_rewrite.CLOUD_OPERATOR_SURFACE
_PEER_CREDENTIALS = struct.Struct("3i")
_MODES = (identity_rewrite.REWRITE_MODE, identity_rewrite.ROLLBACK_MODE)
_COUNTS = (
    "planned", "committed", "skipped_changed", "outcome_unknown", "body_scan_unreadable", "skipped", "body_names_key",
    "not_recorded",
)


def _address(cell_id: str) -> str:
    return f"\0evermatter-identity-rewrite-v1-{cell_id}"


def _write_run_id(cell_id: str, preview_run_id: str) -> str:
    # Use the job store's primary key so receipt recovery never scans retained history.
    return uuid.uuid5(uuid.NAMESPACE_OID, f"{_SURFACE}:{cell_id}:{preview_run_id}").hex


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
            if operation == "status":
                view = self._job_status(run_id, receipt=request.get("receipt") is True)
                result = {key: view[key] for key in (
                    "run_id", "mode", "preview", "state", "progress", "error_code",
                )}
                if "receipt" not in view:
                    return result
                counts = view["receipt"]
                return {**result, **{key: counts.get(key) for key in _COUNTS}}
            mode = request.get("mode")
            why = request.get("why")
            if mode not in _MODES or not isinstance(why, str) or not why.strip():
                raise ValueError("a start needs a rewrite or rollback mode and a reason")
            write_run_id = _write_run_id(self._cell_id, run_id)
            try:
                previous = self._job_status(write_run_id)
            except OpError as error:
                if error.code != "NOT_FOUND":
                    raise
            else:
                if previous["mode"] != mode or previous["preview"]:
                    raise OpError("MAINTENANCE_MODE_MISMATCH", "Name the mode shown in the reviewed preview.")
                return {"run_id": write_run_id, "state": previous["state"], "started": False}
            if serving_vault.frozen(self._vault_root):
                # Not serving_vault.refusal(): a reviewed plan belongs to this cell, so no primary may take the start.
                raise OpError(serving_vault.VAULT_READ_ONLY, "Wait until the cell serves writes.")
            view = self._job_status(run_id, reviewed_plan=True)
            if not view["preview"] or view["state"] != maintenance_jobs.COMPLETED:
                raise OpError("MAINTENANCE_PLAN_REQUIRED", "Use the run ID of a completed preview.")
            if mode != view["mode"]:
                raise OpError("MAINTENANCE_MODE_MISMATCH", "Name the mode shown in the reviewed preview.")
            return self._start(
                mode, dry_run=False, run_id=write_run_id,
                plan_id=view["plan_id"], why=why.strip(),
            )

    def _job_status(self, run_id: str, **options: bool) -> dict[str, Any]:
        view = maintenance_jobs.operator_job_status(self._vault_root, run_id, self._cell_id, **options)
        if view["mode"] not in _MODES:
            raise OpError("NOT_FOUND", "No operator identity rewrite has this run ID.")
        return view

    def _start(self, mode: str, *, dry_run: bool, run_id: str | None = None, **arguments: Any) -> dict[str, Any]:
        from . import capabilities, commands

        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "maintain_memory")

        def leaf(*args: Any, **kwargs: Any) -> Any:
            admit = mode == identity_rewrite.REWRITE_MODE and not dry_run
            with identity_rewrite.cloud_operator_write() if admit else nullcontext():
                report = command.leaf(*args, **kwargs)
            # The dispatcher may compact path lists after the leaf returns. Keep these counts before that happens.
            maintenance_jobs.note_operator_summary(
                planned=len(report["would_update"]),
                body_scan_unreadable=report["body_scan_unreadable"],
                skipped=len(report["skipped"]),
                body_names_key=len(report["body_names_key"]),
                not_recorded=report.get("not_recorded"),
            )
            return report

        descriptor = capabilities.ActiveSurfaceDescriptor(_SURFACE, "full", True, (command.name,))
        with capabilities.active_surface(descriptor), identity_rewrite.cloud_operator_write():
            start = maintenance_jobs.start_leaf(
                replace(command, leaf=leaf),
                (self._vault_root,),
                {"mode": mode, "dry_run": dry_run, **arguments},
                run_id=run_id,
                operator_cell=self._cell_id,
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
    status = operations.add_parser("status")
    status.add_argument("run_id")
    status.add_argument("--receipt", action="store_true", help="include counts for a finished run")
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
