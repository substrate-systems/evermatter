"""The product's public tool door, served in process on one vault, as the oracle for every case.

A call goes through the MCP middleware that translates a public tool call into its grouped command,
so what comes back is what a client of the served door gets. Only the
sign-in is left out: a call is the owner's, or that of the audience that it names.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch


@dataclass(frozen=True)
class Outcome:
    """One served call: whether the door answered with an error, and the reply as the client reads it."""

    error: bool
    reply: Any

    def envelope(self) -> dict[str, Any]:
        return {"error": self.error, "reply": self.reply}


class Door:
    """An in-process MCP client on one vault. Use as ``async with Door(vault) as door``."""

    def __init__(self, vault: Path, *, initialise: bool = True, layout: str | None = None) -> None:
        self._vault = vault
        self._initialise = initialise
        self._layout = layout
        self._server: Any = None
        self._clients: dict[str | None, Any] = {}

    async def __aenter__(self) -> Door:
        import os

        from fastmcp import Client

        from evermatter import init as init_module
        from evermatter import server as server_module
        from evermatter.governance import principal as principal_module

        if self._initialise:  # a copy of a real vault is served as it is
            # Store-mode init migrates the new vault, which only the owner may do.
            # Without the plan list of a new vault: with any collection in the store the release gate acts on each item, and
            # then the engine hands some reads back. A case that is about a collection makes one of its own.
            no_list = patch("evermatter.planning.write_first_collection", lambda _root: None)
            with principal_module.library_scope(), no_list:
                init_module.init_vault(self._vault, vault_layout=self._layout)
        os.environ["EVERMATTER_VAULT_PATH"] = str(self._vault)
        # The service loads a dotenv file at build time; a scoreboard run must read none.
        server_module.load_dotenv = lambda *args, **kwargs: None
        # The scope is set before the client connects: the server's tasks copy the context that exists then.
        self._scope = principal_module.request_scope(principal_module.owner_principal(surface="mcp"))
        self._scope.__enter__()
        self._server = server_module.build_server(require_auth=False)
        self._clients[None] = await Client(self._server).__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        for client in reversed(self._clients.values()):
            await client.__aexit__(*exc)
        self._scope.__exit__(*exc)

    @asynccontextmanager
    async def _signed_in(self, audience: str | None) -> AsyncIterator[Any]:
        """The owner's client, or while the block runs a second client that signed in as ``audience``.

        The server asks who calls on every request and takes a call without a token for the owner's, so the answer to
        that question is what changes here.
        """
        from fastmcp import Client

        from evermatter.governance import principal as principal_module

        if audience is None:
            yield self._clients[None]
            return
        who = principal_module.RequestPrincipal(audience_id=audience, surface="mcp", issuer_family="mcp-oauth:conformance")
        with patch.object(principal_module, "resolve_mcp_principal", lambda: who):
            if audience not in self._clients:
                self._clients[audience] = await Client(self._server).__aenter__()
            yield self._clients[audience]

    async def call(self, tool: str, arguments: Mapping[str, Any], audience: str | None = None,
                   meta: dict[str, Any] | None = None) -> Outcome:
        """Call a public tool as the owner, or as ``audience`` when one is named."""
        async with self._signed_in(audience) as client:
            result = await client.call_tool(tool, dict(arguments), raise_on_error=False, meta=meta)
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
            # derived into the store with every other row, so the wait is for the store's own work.
            if mode.store_mode_active(self._vault):
                graph = await self._await_quiet(timeout) and epistemic_graph.graph_enabled()
            elif epistemic_graph.graph_enabled():
                graph = await self._rebuild_graph(timeout)
        reserved_paths.schedule_identity_catalogue_warm(self._vault)
        identity = await asyncio.to_thread(reserved_paths.await_identity_catalogue_warm, self._vault, timeout)
        return {"warm_finished": not thread.is_alive(), "graph": graph, "identity": bool(identity)}

    async def settle_recall(self, timeout: float = 60.0) -> None:
        """Bring what a recall reads beside the store up to it, as a service that has run for a while has it.

        The first recall of a vault makes the index that every later one reads, and maintenance makes the list of what
        is due. An engine reads both and refuses to answer from one that is behind.
        """
        from evermatter import due_state, recall_summary

        await asyncio.to_thread(due_state.reconcile, self._vault)
        until = time.monotonic() + timeout
        while True:
            reply = (await self.call("recall_context", {"turn": "warm up", "response_detail": "full"})).reply
            if recall_summary.expand(reply).get("map", {}).get("stale") is False:
                return
            if time.monotonic() > until:
                raise SystemExit(f"recall's index did not come to rest: {reply.get('user_summary')}")
            await asyncio.sleep(0.2)

    async def settle_names(self, timeout: float = 60.0) -> None:
        """Bring the index of row names up to the store, as the pass after a service's start and after each save does.

        Without the index neither side can say which rows have a title, so a title lookup would compare nothing.
        """
        from evermatter import row_name_index, row_names

        until = time.monotonic() + timeout
        while row_names.enabled() and not await asyncio.to_thread(row_name_index.run_pass, self._vault):
            if time.monotonic() > until:
                raise SystemExit("the index of row names did not come to rest")
            await asyncio.sleep(0.2)

    async def rest(self, timeout: float = 180.0) -> None:
        """Wait until the store owes nothing to the writes so far. A vault that keeps its pages in files has no such work."""
        from evermatter.collection_store import connection
        from evermatter.vault_store import mode

        from . import coordinator

        deadline = time.monotonic() + timeout
        while mode.store_mode_active(self._vault) and (owed := coordinator.owed(connection.store_path(self._vault), self._vault)):
            if time.monotonic() > deadline:
                raise RuntimeError(f"after {timeout:.0f} s the store still owes {owed}")
            await asyncio.sleep(0.1)

    async def _await_quiet(self, timeout: float) -> bool:
        """Wait until the store thread has done all that the fixture's writes left it.

        That is the derived rows, the page files, the views of the records and the passes over the whole vault. A case
        that is asked sooner reads an unfinished store, and the rest of the work looks like something that it wrote.
        """
        from evermatter.collection_store import connection, edit_back

        from . import coordinator

        store, clock = connection.store_path(self._vault), asyncio.get_running_loop().time
        # A file that the thread has just published waits this long until the thread looks at it again.
        quiet = 2 * edit_back.SETTLE_SECONDS
        deadline = clock() + timeout
        while coordinator.publishing(store) and clock() < deadline:
            await asyncio.sleep(0.1)
        coordinator.stop_publishing()
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as link:
            seen, since = None, clock()
            while clock() < deadline:
                version = link.execute("PRAGMA data_version").fetchone()[0]  # moves with each commit of another connection
                if version != seen or coordinator.owed(store, self._vault):
                    seen, since = version, clock()
                elif clock() - since >= quiet:
                    return True
                await asyncio.sleep(0.1)
        return False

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
