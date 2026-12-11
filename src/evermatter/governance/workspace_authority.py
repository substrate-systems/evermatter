"""The workspace authority of one request: the one input that every admission shortcut and caller-keyed state reads.

govern-workspaces-and-releases: a request that carries a signed member acts for that actor, in one work context, at
the cell's applied membership revision. The authority is computed once for each request from the principal and that
revision. A restricted authority is never unrestricted, whether or not a connector ceiling is armed, and every key
kept for a reader adds its actor and context, so two members, or one member in two contexts, never share state.

The owner of a single-member workspace and every principal without a member get None: their shortcuts and their keys
keep the bytes they had before workspaces had members.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import state_paths
from ..cli_ops import OpError
from . import workspace_members
from .principal import RequestPrincipal


@dataclass(frozen=True, slots=True)
class WorkspaceAuthority:
    """Who acts in a shared workspace, in which context, at the cell's applied revision; `revision` is None when the
    cell holds or can read none."""

    actor: str
    context_id: str
    revision: int | None
    restricted: bool

    @property
    def key(self) -> tuple[str, ...]:
        """The parts that every caller-keyed state adds. A matter binding, when walls land, joins this one tuple."""
        return (self.actor, self.context_id)


def of(who: RequestPrincipal) -> WorkspaceAuthority | None:
    """The authority of `who`, once for each request scope; None when `who` names no member or owns a one-member workspace."""
    member = who.workspace_member
    if member is None:
        return None
    root = workspace_members.serving_root()
    return state_paths.request_memo(
        "workspace_authority", (str(root), member, who.audience_id), lambda: _computed(root, who),
    )


def _computed(root, who: RequestPrincipal) -> WorkspaceAuthority | None:
    member = who.workspace_member
    try:
        applied = workspace_members.applied(root) if root is not None else None
    except workspace_members.WorkspaceAccessUnavailable:
        applied = None
    if applied is None:
        # No readable revision says this actor owns a workspace alone, so it keeps every restriction.
        return WorkspaceAuthority(member.actor, member.context_id, None, True)
    if len(applied.members) == 1 and applied.members.get(member.actor) == workspace_members.OWNER_ROLE:
        return None
    # The owner is restricted too once the workspace has other members, whose private memory stays hidden from it.
    return WorkspaceAuthority(member.actor, member.context_id, applied.revision, True)


def restricted(who: RequestPrincipal) -> bool:
    authority = of(who)
    return authority is not None and authority.restricted


def key(who: RequestPrincipal) -> tuple[str, ...]:
    """The actor and context that a caller-keyed state adds, or () so that a key without a member keeps its bytes."""
    authority = of(who)
    return authority.key if authority is not None else ()


def identity(who: RequestPrincipal) -> tuple:
    """`key` and the cell's applied revision, for an identity that a membership change must move; () without one."""
    authority = of(who)
    return (*authority.key, authority.revision) if authority is not None else ()


def require_member(who: RequestPrincipal) -> None:
    """Refuse work whose actor the cell's current revision no longer lists; nothing has been written yet.

    The commit fence under the writer lease, and the check before a queued or resumed effect runs. It reads the
    applied revision again, never the request's memo, because a revision applied while the request waited decides.
    A change to another member never refuses this one's work; the request's own revision may be older.
    """
    member = who.workspace_member
    if member is None:
        return
    root = workspace_members.serving_root()
    try:
        if root is None:
            raise workspace_members.unreadable()
        applied = workspace_members.applied(root)
        if applied is None or member.membership_revision > applied.revision:
            raise workspace_members.pending()
        if member.actor not in applied.members:
            raise workspace_members.removed()
    except workspace_members.WorkspaceAccessUnavailable as outcome:
        # The outcome's own sentence says what to do; a write refusal adds that nothing was saved.
        raise OpError(outcome.code, str(outcome)) from None
