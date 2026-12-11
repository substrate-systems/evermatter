"""Bearer-free principal records for authorized work that outlives a request."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from . import principal
from .authorization_session_lifecycle import AuthorizationSessionContext


def record(who: principal.RequestPrincipal) -> dict[str, Any]:
    """Keep the verified bindings and purpose that a background operation must recheck."""
    context = who.verified_authorization_session
    session = asdict(context) if isinstance(context, AuthorizationSessionContext) else None
    return {
        "audience_id": who.audience_id,
        "surface": who.surface,
        "issuer_family": who.issuer_family,
        "purpose": who.purpose,
        "remote_owner": who.remote_owner,
        "local_owner": who.local_owner,
        "session": session,
        "client_binding": asdict(who.client_binding) if who.client_binding is not None else None,
        "origin_session": asdict(who.origin_session) if who.origin_session is not None else None,
        # A member's work resumes as that member, so the membership fence and its keys see the actor.
        **({"workspace_member": asdict(who.workspace_member)} if who.workspace_member is not None else {}),
    }


def restore(bound: Mapping[str, Any]) -> principal.RequestPrincipal:
    """Restore a stored binding without conferring authority to use it."""
    context = AuthorizationSessionContext(**bound["session"]) if bound["session"] else None
    client, origin = bound.get("client_binding"), bound.get("origin_session")
    return principal.RequestPrincipal(
        audience_id=bound["audience_id"],
        surface=bound["surface"],
        purpose=bound["purpose"],
        issuer_family=bound["issuer_family"],
        remote_owner=bound["remote_owner"],
        local_owner=bound["local_owner"],
        authorization_session_id=context.session_id if context else None,
        verified_authorization_session=context,
        client_binding=principal.ClientBinding(**client) if client is not None else None,
        origin_session=principal.OriginSessionBinding(**origin) if origin is not None else None,
        administrative_ingress=False,
        workspace_member=principal.WorkspaceMember(**member) if (member := bound.get("workspace_member")) else None,
    )
