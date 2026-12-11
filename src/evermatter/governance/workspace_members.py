"""The membership revision a Cloud cell has applied: who may act in this workspace, and in which role.

govern-workspaces-and-releases: the account service signs each revision as a full document, with a key of
its own, and the gateway delivers it to the cell. The cell keeps the latest verified revision in its machine-local
state beside the vault. A request that carries a member (version 2 claims) resolves against that revision and
never against the claim alone.

One cell serves one tenant. The first revision binds the tenant; a later one for another tenant, another cell, or a
number that is not newer is refused. A cell holds a second member only when it reads member claims and the vault's
compiled policy is default-closed, because an unswitched cell acts as the owner for every request and an open policy
shows a new member every object that carries no private owner.
"""

from __future__ import annotations

import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt

from .. import cloud_cell, cloud_origin, reserved_paths, state_paths
from ..state_record_file import RecordUnreadable, read_line, write_atomic
from . import policy
from .authorization_request import AuthorizationContextUnavailable

AUDIENCE = "evermatter-membership-revision"
RECORD_NAME = reserved_paths.MEMBERSHIP_REVISION_NAME
OWNER_ROLE = "owner"
# The revision protocol fixes these roles and code implements each one (the owner role keeps the owner audience,
# every other role is its own audience), so they are not a vocabulary a deployment edits.
ROLES = ("owner", "administrator", "member")  # nosemgrep: ep-word-set -- the closed roles the revision protocol fixes.
# The launch-scale bound on one workspace's members; it also sizes the byte cap below.
MAX_MEMBERS = 1000
# A member is about 70 bytes in the stored record and about 100 in the signed token, so 1,000 members fit well inside this.
MAX_REVISION_BYTES = 128 * 1024
# The claim names that the revision contract fixes (infra/contracts/cloud-workspace-claims-v1.json), not a vocabulary.
_SIGNED_FIELDS = frozenset({"v", "aud", "tenant", "cell", "revision", "revision_id", "members"})  # nosemgrep: ep-word-set -- the contract's claim names.
_STORED_FIELDS = _SIGNED_FIELDS - {"aud"}
_MEMBER_FIELDS = frozenset({"actor", "role"})  # nosemgrep: ep-word-set -- the contract's member claim names.
_CACHE_ENTRIES = 8


class RevisionRefused(Exception):  # noqa: N818 - a refusal the delivering route answers with its HTTP status
    """A delivered revision the cell does not apply; `code` and `status` are the route's answer."""

    def __init__(self, code: str, status: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.status, self.reason = code, status, reason


class WorkspaceAccessUnavailable(AuthorizationContextUnavailable):
    """This request's member cannot act in the workspace now; the message tells the caller what to do, content-free."""

    def __init__(self, code: str, message: str) -> None:
        RuntimeError.__init__(self, message)  # not the parent's fixed sentence: each outcome says what to do next
        self.code = code


PENDING = "WORKSPACE_MEMBERSHIP_PENDING"
UNREADABLE = "WORKSPACE_MEMBERSHIP_UNREADABLE"
#: The outcomes that a later attempt can pass, once the cell applies the revision or reads its record again.
TRANSIENT = frozenset({PENDING, UNREADABLE})


def pending() -> WorkspaceAccessUnavailable:
    return WorkspaceAccessUnavailable(PENDING, "This workspace's membership is still updating. Retry in a few seconds.")


def removed() -> WorkspaceAccessUnavailable:
    return WorkspaceAccessUnavailable(
        "WORKSPACE_MEMBER_REMOVED", "This account is no longer a member of this workspace.")


def needs_claims() -> WorkspaceAccessUnavailable:
    return WorkspaceAccessUnavailable(
        "WORKSPACE_CLAIMS_REQUIRED",
        f"This workspace has several members, but this request names none. Set {cloud_origin.WORKSPACE_CLAIMS_ENV} "
        "to 1 on its cell to serve them.")


def policy_open() -> WorkspaceAccessUnavailable:
    return WorkspaceAccessUnavailable(
        "WORKSPACE_POLICY_NOT_CLOSED",
        "This workspace has several members, but its policy is no longer default-closed, so it serves no content. "
        "Restore its residual scope and default_deny on every scope.")


def unreadable() -> WorkspaceAccessUnavailable:
    return WorkspaceAccessUnavailable(UNREADABLE, "This workspace's membership cannot be read, so it serves no content.")


@dataclass(frozen=True, slots=True)
class Revision:
    """One applied membership revision. `members` maps each actor to its role and is never mutated."""

    tenant: str
    cell: str
    revision: int
    revision_id: str
    members: dict[str, str]

    def receipt(self) -> dict[str, Any]:
        return {"revision": self.revision, "revision_id": self.revision_id, "applied": True}

    def stored(self) -> str:
        return json.dumps({
            "v": 1, "tenant": self.tenant, "cell": self.cell, "revision": self.revision,
            "revision_id": self.revision_id,
            "members": [{"actor": actor, "role": role} for actor, role in self.members.items()],
        }, separators=(",", ":"), sort_keys=True)


def _invalid(reason: str) -> RevisionRefused:
    return RevisionRefused("MEMBERSHIP_REVISION_INVALID", 422, reason)


def _revision(claims: Any) -> Revision:
    """The revision that exactly these claims name, or a refusal; stored and delivered revisions pass the same checks."""
    if type(claims) is not dict or set(claims) - {"aud"} != _STORED_FIELDS:
        raise _invalid("the revision names the wrong claims")
    if type(claims["v"]) is not int or claims["v"] != 1:
        raise _invalid("the revision version is not supported")
    # bool is an int subclass; a revision number is a positive integer only.
    if type(claims["revision"]) is not int or claims["revision"] < 1:
        raise _invalid("the revision number is not a positive integer")
    tenant, revision_id = claims["tenant"], claims["revision_id"]
    if not all(cloud_cell.canonical_app_id(value) for value in (tenant, revision_id)):
        raise _invalid("the tenant or the revision id is not a canonical id")
    cell = claims["cell"]
    if not isinstance(cell, str) or not cell:
        raise _invalid("the revision names no cell")
    listed = claims["members"]
    if type(listed) is not list or not 1 <= len(listed) <= MAX_MEMBERS:
        raise _invalid(f"a revision lists between 1 and {MAX_MEMBERS} members")
    members: dict[str, str] = {}
    for entry in listed:
        if type(entry) is not dict or set(entry) != _MEMBER_FIELDS:
            raise _invalid("a member names an actor and a role only")
        actor, role = entry["actor"], entry["role"]
        if not cloud_cell.canonical_app_id(actor) or role not in ROLES or actor in members:
            raise _invalid("a member needs one canonical actor and a known role")
        members[actor] = role
    if sum(role == OWNER_ROLE for role in members.values()) != 1:
        raise _invalid("a revision names exactly one owner")
    return Revision(tenant, cell, claims["revision"], revision_id, members)


def _verified(body: bytes) -> Revision:
    """The revision that the account service signed in `body`, or a refusal."""
    try:
        key = cloud_origin.membership_key()
    except cloud_cell.CloudConfigError:
        key = None
    if key is None:
        raise RevisionRefused("MEMBERSHIP_KEY_NOT_CONFIGURED", 503, "this cell holds no membership revision key")
    if len(body) > MAX_REVISION_BYTES:
        raise RevisionRefused("MEMBERSHIP_REVISION_TOO_LARGE", 413, "the revision is larger than any workspace needs")
    try:
        token = body.decode("ascii")
        claims = jwt.decode(token, key, algorithms=["EdDSA"], audience=AUDIENCE,
                            options={"require": sorted(_SIGNED_FIELDS)})
        signed_as_jwt = jwt.get_unverified_header(token).get("typ") == "JWT"
    except (jwt.PyJWTError, ValueError, TypeError, RecursionError):
        signed_as_jwt = False
    if not signed_as_jwt:
        raise RevisionRefused("MEMBERSHIP_REVISION_REJECTED", 403, "the revision is not signed for this audience")
    return _revision(claims)


# The server registers the vault it serves, so the membership record is read from the same root that holds the
# content. A second source (the environment, a flag) could name another vault and serve it as the owner's.
_SERVING_ROOT: Path | None = None


def register_serving_root(vault_root: Path) -> None:
    global _SERVING_ROOT
    _SERVING_ROOT = Path(vault_root)


def serving_root() -> Path | None:
    """The one vault this cell serves, or None before the server has registered it."""
    return _SERVING_ROOT


def record_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(Path(vault_root)) / RECORD_NAME


# Each request asks for the revision, so a parsed one is kept until its file is replaced (the writer swaps the inode).
_PARSED: OrderedDict[Path, tuple[tuple[int, int, int], Revision]] = OrderedDict()
_PARSED_LOCK = threading.Lock()


def applied(vault_root: Path) -> Revision | None:
    """The applied revision, or None when the cell has none; an unreadable record is unavailable, never None."""
    path = record_path(vault_root)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise unreadable() from None
    signature = (info.st_ino, info.st_size, info.st_mtime_ns)
    with _PARSED_LOCK:
        cached = _PARSED.get(path)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        revision = _revision(json.loads(read_line(path, max_bytes=MAX_REVISION_BYTES, name="membership revision")))
    except (RecordUnreadable, RevisionRefused, ValueError, RecursionError):
        raise unreadable() from None
    with _PARSED_LOCK:
        _PARSED[path] = (signature, revision)
        _PARSED.move_to_end(path)
        while len(_PARSED) > _CACHE_ENTRIES:
            _PARSED.popitem(last=False)
    return revision


def apply(vault_root: Path, body: bytes) -> dict[str, Any]:
    """Verify and apply a delivered revision under the writer lease; the receipt names what the cell now holds.

    Delivering the stored revision again returns its receipt and changes nothing, so a control plane that lost the
    receipt reconciles by revision id.
    """
    incoming = _verified(body)
    try:
        serving = cloud_cell.configured_cell_id()
    except cloud_cell.CloudConfigError:
        serving = None
    if incoming.cell != serving:
        raise RevisionRefused("MEMBERSHIP_REVISION_OTHER_CELL", 409, "the revision is for another cell")
    from ..writer_lease import get_manager

    with get_manager().absorbing_mutation_guard(vault_root, operation="membership_revision"):
        return _install(Path(vault_root), incoming)


def _install(vault_root: Path, incoming: Revision) -> dict[str, Any]:
    try:
        stored = applied(vault_root)
    except WorkspaceAccessUnavailable:
        raise RevisionRefused(
            "MEMBERSHIP_STATE_UNREADABLE", 503, "the cell cannot read its stored revision") from None
    if stored is not None:
        if incoming.tenant != stored.tenant:
            raise RevisionRefused("MEMBERSHIP_REVISION_OTHER_TENANT", 409, "the revision is for another tenant")
        if incoming.revision_id == stored.revision_id:
            if incoming != stored:
                raise RevisionRefused("MEMBERSHIP_REVISION_CONFLICT", 409, "the revision id is already applied")
            return stored.receipt()
        if incoming.revision <= stored.revision:
            raise RevisionRefused("MEMBERSHIP_REVISION_STALE", 409, "the revision is not newer than the applied one")
    if len(incoming.members) > 1:
        if not cloud_origin.workspace_claims_enabled() or not policy.load(vault_root).default_closed:
            raise RevisionRefused(
                "MEMBERSHIP_SECOND_MEMBER_REFUSED", 409,
                f"a second member needs {cloud_origin.WORKSPACE_CLAIMS_ENV} on and a default-closed policy")
    state_paths.ensure_vault_state_dir(vault_root)
    write_atomic(record_path(vault_root), incoming.stored())
    return incoming.receipt()


def current(vault_root: Path) -> dict[str, Any] | None:
    """What the cell holds, for the control plane to reconcile against after a restore, or None before a first revision."""
    revision = applied(vault_root)
    return None if revision is None else {"revision": revision.revision, "revision_id": revision.revision_id}
