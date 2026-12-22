"""Asks the read engine with the whole frame that the product sends, beside a worker that holds the vault.

The frame changes together with the engine, so the gate loads this module from the revision whose engine it counts.
It can go when `read_conformance.engine.Engine.ask` sends the whole frame itself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from read_conformance import engine, translate
from read_conformance.cases import Case

from evermatter import capabilities, deferred_index, read_engine_client, read_gate, runtime_state
from evermatter.governance import principal

_PUBLIC = capabilities.ActiveSurfaceDescriptor(
    surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")
PATIENCE_SECONDS = 60  # Callgrind and a busy machine must not make a slow engine look like an absent one
_LIST = {"action": "inspect"}  # the only records call whose reply counts the saves that it lacks


def arguments(case: Case) -> dict[str, Any]:
    """What the engine is sent for a case: a page read as the public tool spells it, any other call as its command does.

    Raises ``translate.Refused`` for a call that the door refuses."""
    tool, public = translate.public_call(case)
    leaf = translate.leaf_arguments(tool, public)
    return public if case.op == "read" else leaf


class Asker(engine.Engine):
    """The scoreboard's engine process, asked as the owner's public client."""

    def __init__(self, binary: Path, store: Path, vault: Path) -> None:
        super().__init__(binary, store)
        self._vault = vault

    def __enter__(self) -> Asker:
        super().__enter__()
        self._client.connect_timeout = PATIENCE_SECONDS
        return self

    def frame(self, args: dict[str, Any]) -> dict[str, Any]:
        store, vault, client = engine.pin(self._store), self._vault, read_engine_client
        del store["epoch"]  # the gate's state file names it
        store["gate"] = read_gate.frame_paths(vault, runtime_state.worker_directory())
        store["files"].update({path.name: client.file_identity(path) for path in (
            deferred_index.store_path(vault), self._store.with_name("collections-derived.sqlite")) if path.exists()})
        unreflected = client.unreflected_counts(vault) if args == _LIST else None
        return {
            "store": store, "principal": client.principal_frame(vault, principal.effective_principal()),
            "digests": {"connector_boundary": client.boundary_digest(vault), "governance": client.governance_digest(vault)},
            "state": {"read": client.read_frame_state(vault),
                      "records": client.records_frame_state(vault, args, flat=True, pending_saves=0, unreflected=unreflected)},
        }

    def ask(self, op: str, args: dict[str, Any]) -> engine.Answer:
        with principal.request_scope(principal.owner_principal(surface="mcp")), capabilities.active_surface(_PUBLIC):
            frame = self.frame(args)
        reply = self._client.request(op, args, budget_ms=PATIENCE_SECONDS * 1000, guard_reserve_ms=engine.GUARD_RESERVE_MS, **frame)
        return engine.Answer(reply.status, reply.reason, reply.reply, reply.records, reply.intents, reply.revision, reply.timings)
