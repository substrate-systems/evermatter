"""The workspace authority of one request: the one input that every admission shortcut and caller-keyed state reads.

govern-workspaces-and-releases: a request that carries a signed member acts for that actor, in one work context, at
the cell's applied membership revision. The authority is computed once for each request from the principal and that
revision. A restricted authority is never unrestricted, whether or not a connector ceiling is armed, and every key
kept for a reader adds its actor, context and matter, so two members, or one member in two contexts, never share state.

A work context reads at most one walled scope: the matter it selected (`matter_bindings`). The authority carries the
walled scopes that its context may not read, and the connector boundary adds them to the scopes it denies, armed or not.

The owner of a single-member workspace whose policy walls no scope, and every principal without a member, get None:
their shortcuts and their keys keep the bytes they had before workspaces had members.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import state_paths
from ..cli_ops import OpError
from . import matter_bindings, policy, workspace_members
from .principal import RequestPrincipal


@dataclass(frozen=True, slots=True)
class WorkspaceAuthority:
    """Who acts in a shared workspace, in which context and matter, at the cell's applied revision; `revision` is None
    when the cell holds or can read none, `matter` is None while the context holds none, and `walled` names the walled
    scopes that this context may not read."""

    actor: str
    context_id: str
    revision: int | None
    restricted: bool
    matter: str | None = None
    walled: frozenset[str] = frozenset()

    @property
    def key(self) -> tuple[str, ...]:
        """The parts that every caller-keyed state adds."""
        return (self.actor, self.context_id, self.matter or "")


def of(who: RequestPrincipal) -> WorkspaceAuthority | None:
    """The authority of `who`, once for each request scope; None when `who` names no member, or owns a one-member
    workspace that walls no scope."""
    member = who.workspace_member
    if member is None:
        return None
    root = workspace_members.serving_root()
    return state_paths.request_memo(
        "workspace_authority", (str(root), member, who.audience_id, who.client_binding, who.origin_session),
        lambda: _computed(root, who),
    )


def _computed(root, who: RequestPrincipal) -> WorkspaceAuthority | None:
    member = who.workspace_member
    try:
        applied = workspace_members.applied(root) if root is not None else None
    except workspace_members.WorkspaceAccessUnavailable:
        applied = None
    try:
        matter, walled = _walls(root, who)
    except workspace_members.WorkspaceAccessUnavailable:
        # An unreadable binding holds no matter, so the context reads no walled scope.
        matter, walled = None, _walled_scopes(root)
    if applied is None:
        # No readable revision says this actor owns a workspace alone, so it keeps every restriction.
        return WorkspaceAuthority(member.actor, member.context_id, None, True, matter, walled)
    if len(applied.members) == 1 and applied.members.get(member.actor) == workspace_members.OWNER_ROLE:
        if matter is None and not walled:
            return None
        # A wall holds for the owner too: a context that read one matter must not read another.
        return WorkspaceAuthority(member.actor, member.context_id, applied.revision, False, matter, walled)
    # The owner is restricted too once the workspace has other members, whose private memory stays hidden from it.
    return WorkspaceAuthority(member.actor, member.context_id, applied.revision, True, matter, walled)


def _walled_scopes(root) -> frozenset[str]:
    """Every walled scope of the served vault's compiled policy; a blocked policy serves nothing, so it walls nothing more."""
    if root is None:
        return frozenset()
    compiled = policy.load(root)
    return frozenset(scope_id for scope_id, scope in compiled.scopes.items() if scope.walled)


def _walls(root, who: RequestPrincipal) -> tuple[str | None, frozenset[str]]:
    """The matter that `who`'s context holds and the walled scopes it may not read: every one but its matter."""
    walled = _walled_scopes(root)
    if not walled or root is None:
        return None, frozenset()
    matter = matter_bindings.bound_matter(root, who)
    # A binding to a scope that a later policy no longer walls holds nothing: the context reads no walled scope.
    return matter, walled - {matter} if matter in walled else walled


def restricted(who: RequestPrincipal) -> bool:
    authority = of(who)
    return authority is not None and authority.restricted


def walled(who: RequestPrincipal) -> frozenset[str]:
    """The walled scopes that `who`'s work context may not read; empty for a request without a member."""
    authority = of(who)
    return authority.walled if authority is not None else frozenset()


def key(who: RequestPrincipal) -> tuple[str, ...]:
    """The actor, context and matter that a caller-keyed state adds, or () so that a key without a member keeps its bytes."""
    authority = of(who)
    return authority.key if authority is not None else ()


def identity(who: RequestPrincipal, *, binding: bool = True) -> tuple:
    """`key`, the cell's applied revision and the denied walls, for an identity that a membership, binding or wall
    change must move; () without one. `binding=False` leaves the matter and the walls out, for the release check."""
    authority = of(who)
    if authority is None:
        return ()
    if not binding:
        # Only the context's own selection or close moves its binding, never a revocation; a selection widens the
        # context, and the release check that compared it would withhold the selection's own reply.
        return authority.actor, authority.context_id, authority.revision
    return *authority.key, authority.revision, tuple(sorted(authority.walled))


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
