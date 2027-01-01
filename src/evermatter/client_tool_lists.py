"""Which tool list each verified client last received, so discovery can say when a client's list is stale.

A client keeps the tool list it received. After a release it may go on calling with the old list
and never list again, and an operation the release added then looks missing. So each `tools/list`
is recorded against the verified OAuth client binding of its connection, with the fingerprint of
the list served, and `read_instructions` compares that with the list this release serves. The
fingerprint covers the whole list, so a mismatch says the list is older than this release, never
which operation is missing. A connection without a verified binding is not tracked: nothing ties
its calls to a list it received earlier.
"""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from . import private_state

_STORE = "client-tool-lists"
_TEMP_SUFFIX = ".tmp"
# One serving process serves one surface: the fingerprint of each list it serves, set at each listing. Evermatter
# Cloud serves OpenAI's apps a list of their own, so a client is compared with the list that it gets.
_served: dict[str, str] = {}
_app = None
# Set while this module lists the tools itself: that listing reaches no client, so it records nothing.
_probing: ContextVar[bool] = ContextVar("client_tool_lists_probing", default=False)


def serve(app) -> None:
    """Remember the app whose list this process serves, so the fingerprint can be read before any listing."""
    global _app
    _app = app
    _served.clear()


def listed(vault_root: Path, wire_tools: list[dict]) -> None:
    """Note the list just served, and record it against the caller's verified client binding."""
    from . import capabilities, tool_surface
    from .command_surface import mcp_caller_identity
    from .governance import principal

    fingerprint = _served[capabilities.current_tool_list()] = tool_surface.discovery_contract(wire_tools)["sha256"]
    if _probing.get():
        return
    try:
        binding = principal.resolve_mcp_principal().client_binding
    except Exception:  # noqa: BLE001 -- an unresolvable caller is simply not tracked; the list is still served.
        return
    if binding is None:
        return
    record = {
        "issuer": binding.issuer,
        "client_id": binding.client_id,
        # The client names itself; keep a name, never a payload.
        "client_name": (mcp_caller_identity()["client_name"] or "")[:80] or None,
        "fingerprint": fingerprint,
        "listed_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    try:
        private_state.write_record(_store(vault_root), _stem(binding), record, temp_suffix=_TEMP_SUFFIX)
    except OSError:
        pass  # A record that cannot be kept leaves this client untracked; listing must not fail for it.


def served() -> str | None:
    """The fingerprint of the list this release serves to this caller, or None when it cannot be read here."""
    from . import capabilities

    if capabilities.current_tool_list() not in _served and _app is not None:
        from anyio import from_thread

        token = _probing.set(True)
        try:
            # Commands run in the server's worker threads, which may run a coroutine on its loop. Listing
            # through the app fingerprints the list where every listing does, in the discovery transform.
            from_thread.run(_app.list_tools)
        except Exception:  # noqa: BLE001 -- outside a worker thread the fingerprint stays unknown, and says so.
            return None
        finally:
            _probing.reset(token)
    return _served.get(capabilities.current_tool_list())


def status(vault_root: Path) -> dict:
    """Whether this connection's client received the tool list this release serves, with what to do."""
    from .governance import principal

    binding = principal.effective_principal().client_binding
    if binding is None:
        return {
            "state": "not_tracked",
            "say": "This connection's tool list is not tracked, because it has no verified client binding.",
        }
    named = {"issuer": binding.issuer, "client_id": binding.client_id}
    try:
        last = json.loads((_store(vault_root) / f"{_stem(binding)}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = None
    # A record that is not the object `listed` writes says nothing about the client; every topic call reads it.
    if not isinstance(last, dict):
        return {
            "state": "unknown", "binding": named,
            "say": "No tool list is on record for this connection's client, so whether it is this release's is "
            "unknown. Refreshing the connector records it.",
        }
    named["client_name"] = last.get("client_name")
    current = served()
    if current is None:
        return {"state": "unknown", "binding": named, "listed_at": last.get("listed_at"),
                "say": "This server cannot read the fingerprint of the tool list it serves here, so the client's "
                "list cannot be compared with it."}
    if last.get("fingerprint") == current:
        return {"state": "current", "binding": named, "listed_at": last.get("listed_at"),
                "say": "This client's tool list is this release's."}
    client = last.get("client_name") or binding.client_id
    return {
        "state": "older_than_release", "binding": named, "listed_at": last.get("listed_at"),
        "say": f"The tool list that {client} last received ({last.get('listed_at')}) is older than this release. "
        "Refresh that connector to receive this release's tools.",
    }


def _store(vault_root: Path) -> Path:
    return private_state.store(vault_root, _STORE)


def _stem(binding) -> str:
    # One record per binding; the name is a digest so an issuer URL never becomes a path.
    return hashlib.sha256(f"{binding.issuer}\0{binding.client_id}".encode()).hexdigest()[:32]
