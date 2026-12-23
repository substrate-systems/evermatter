"""The product's public tool door, served in process on one vault, as the oracle for every case.

A call goes through the MCP middleware that translates a public tool call into its grouped command,
so what comes back is what a client of the served door gets. Nothing is mocked.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Outcome:
    """One served call: whether the door answered with an error, and the reply as the client reads it."""

    error: bool
    reply: Any

    def envelope(self) -> dict[str, Any]:
        return {"error": self.error, "reply": self.reply}


class Door:
    """An in-process MCP client on one vault. Use as ``async with Door(vault) as door``."""

    def __init__(self, vault: Path, *, initialise: bool = True) -> None:
        self._vault = vault
        self._initialise = initialise
        self._client: Any = None

    async def __aenter__(self) -> Door:
        import os

        from fastmcp import Client

        from evermatter import init as init_module
        from evermatter import server as server_module
        from evermatter.governance import principal as principal_module

        if self._initialise:  # a copy of a real vault is served as it is
            # Store-mode init migrates the new vault, which only the owner may do.
            with principal_module.library_scope():
                init_module.init_vault(self._vault)
        os.environ["EVERMATTER_VAULT_PATH"] = str(self._vault)
        # The service loads a dotenv file at build time; a scoreboard run must read none.
        server_module.load_dotenv = lambda *args, **kwargs: None
        # The scope is set before the client connects: the server's tasks copy the context that exists then.
        self._scope = principal_module.request_scope(principal_module.owner_principal(surface="mcp"))
        self._scope.__enter__()
        self._client = Client(server_module.build_server(require_auth=False))
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.__aexit__(*exc)
        self._scope.__exit__(*exc)

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> Outcome:
        result = await self._client.call_tool(tool, dict(arguments), raise_on_error=False)
        structured = result.structured_content
        if isinstance(structured, dict) and set(structured) == {"result"}:
            structured = structured["result"]
        if structured is None:
            structured = "\n".join(part.text for part in result.content if getattr(part, "text", None))
        return Outcome(bool(result.is_error), json.loads(json.dumps(structured, default=str)))

    async def warm(self, timeout: float = 180.0) -> dict[str, bool]:
        """Run the product's own warm-up and wait for it: an in-process door has no service start-up.

        Without it recall serves no lane (the catalogue, the graph and the private-identity inventory
        are cold), so the oracle would answer with its degraded reply. The steps follow the recall
        parity benchmark's capture, which builds the same caches for the same reason.
        """
        from evermatter import epistemic_graph, reserved_paths, warmup
        from evermatter.vault_store import mode

        stop = threading.Event()
        thread = warmup.start_background(self._vault, stop)
        await asyncio.to_thread(thread.join, timeout)
        stop.set()
        graph = False
        if not thread.is_alive():
            # A store vault has no graph sidecar and refuses a whole-vault rebuild: its graph rows are
            # derived into the store with every other row, so the wait is for that derivation.
            if mode.store_mode_active(self._vault):
                graph = await self._await_derivation(timeout) and epistemic_graph.graph_enabled()
            elif epistemic_graph.graph_enabled():
                graph = await self._rebuild_graph(timeout)
        reserved_paths.schedule_identity_catalogue_warm(self._vault)
        identity = await asyncio.to_thread(reserved_paths.await_identity_catalogue_warm, self._vault, timeout)
        return {"warm_finished": not thread.is_alive(), "graph": graph, "identity": bool(identity)}

    async def _await_derivation(self, timeout: float) -> bool:
        """Wait until the store thread has derived the rows of the fixture's writes."""
        from evermatter.collection_store import connection

        from . import engine

        deadline = asyncio.get_running_loop().time() + timeout
        while engine.derivation_pending(connection.store_path(self._vault)):
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    async def _rebuild_graph(self, timeout: float) -> bool:
        """Build the graph sidecar once the product's own background rebuild, queued by the fixture's writes, ends."""
        from evermatter import epistemic_graph, graph_sync

        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if graph_sync.live_graph_owner(self._vault) is None:
                try:
                    await asyncio.to_thread(epistemic_graph.EpistemicGraphIndex(self._vault).rebuild_all)
                    return epistemic_graph.sidecar_path(self._vault).exists()
                except graph_sync.GraphRebuildInProgress:
                    pass  # an owner claimed between the check and the build; wait for it too
            await asyncio.sleep(0.5)
        return False
