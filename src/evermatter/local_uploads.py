"""Uploads of a local install, whose callers have no sign-in (`let-a-local-install-take-a-file`).

An upload is bound to the login that asked for it. Two callers of a local install have none and may still upload: the
client that started this process and holds its pipe, and the holder of the service key on a loopback HTTP server
without a sign-in. This module says who they are, whether an upload of theirs still stands, and where its bytes go.

`caller` proves the caller when the upload is issued, from the request that asks. Nothing proves it again when the
bytes arrive: that request is the shell's own, so it is checked against the record alone (`kind`, `binding`, `stands`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from .governance import principal

#: The two callers of a local install. The value is this module's own and is never stored.
STDIO = "stdio"
SERVICE_KEY = "service-key"

_http_address: str | None = None


def kind(who: principal.RequestPrincipal) -> str | None:
    """Which caller of a local install `who` is, read from a live or a stored principal; None for anyone else."""
    if (not who.resolved or who.surface != "mcp"
            or who.client_binding is not None or who.origin_session is not None):
        return None
    if who.issuer_family == principal.STDIO_ISSUER_FAMILY and who.audience_id == principal.OWNER_AUDIENCE:
        return STDIO
    if who.issuer_family == principal.SERVICE_KEY_ISSUER_FAMILY:
        return SERVICE_KEY
    return None


def binding(who: principal.RequestPrincipal) -> str | None:
    """The binding of a local caller's uploads and held files, or None for anyone else.

    It survives a restart of the server, so a file that arrived can still be saved by its handle. It has no login
    family, so two bindings match only when they are equal.
    """
    if kind(who) is None:
        return None
    encoded = json.dumps([who.audience_id, who.surface, who.issuer_family], separators=(",", ":"))
    return "local:" + hashlib.sha256(encoded.encode()).hexdigest()


def caller(who: principal.RequestPrincipal) -> str | None:
    """Which local caller asks for an upload in this request, proven now; None for anyone else."""
    found = kind(who)
    if found == SERVICE_KEY:
        return SERVICE_KEY if _http_address is not None and stands(who) else None
    return STDIO if found == STDIO and _over_stdio() else None


def _over_stdio() -> bool:
    """Whether this call came over the pipe of a stdio server.

    The principal alone does not prove it: a call with no transport at all gets the same one.
    """
    from fastmcp.server.dependencies import get_http_request

    from .governance.authorization_transport import is_stdio_request

    try:
        return is_stdio_request(get_http_request())
    except (LookupError, RuntimeError):
        return False


def stands(who: principal.RequestPrincipal) -> bool:
    """Whether the local caller of an issued upload may still use it.

    A new service key ends the uploads of the key before it. The vault of an upload is checked with its record. An
    upload of a stdio server is claimed only at the port of the process that issued it (`upload_handoff.claim_upload`).
    """
    found = kind(who)
    if found == SERVICE_KEY:
        return who.audience_id == principal.service_key_audience()
    return found == STDIO


def this_server() -> dict[str, str] | None:
    """What names this process in an upload's status for `server_ended`, or None where its end could not be proven."""
    from .write_intake import _owner_identity

    try:
        owner, state_dir = _owner_identity()
    except Exception:  # noqa: BLE001 - an upload whose server cannot be named still works, and its status says less
        return None
    return None if owner is None else {"owner": owner, "state_dir": str(state_dir)}


def server_ended(server: object) -> bool:
    """Whether the process that `this_server` named has ended. What cannot be proven counts as running."""
    if not isinstance(server, Mapping) or not server.get("owner") or not server.get("state_dir"):
        return False
    from .write_intake import _owner_alive

    mine = this_server()
    return mine is not None and not _owner_alive(server["owner"], mine["owner"], Path(server["state_dir"]))


def serve_http(host: str, port: int) -> None:
    """Record the loopback address where this process serves HTTP without a sign-in."""
    global _http_address
    # `server.local_http_allowed` admits these hosts only. A system-picked port is not known here.
    name = "[::1]" if host.strip().strip("[]") == "::1" else "127.0.0.1"
    _http_address = f"http://{name}:{port}" if port else None


def http_address() -> str | None:
    """The address of a loopback HTTP server without a sign-in, or None where this process is no such server."""
    return _http_address


def stop_http() -> None:
    global _http_address
    _http_address = None
