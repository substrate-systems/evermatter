"""Which walled matter each work context of a workspace member holds: cell state that only the cell writes.

govern-workspaces-and-releases, "The cell owns walls": the gateway binds a request to a workspace and a work context,
and the member selects a matter in the cell. A binding is keyed by the actor, the client (issuer and id), the grant and
the context id, so two members, or two products, with one context id never share a binding. A binding lasts as long
as its grant: the cell never moves a context to another matter, never evicts a live binding, and refuses a closed
context id for the rest of the grant.

Each (actor, client, grant) keeps one small record beside the vault, so a request reads one file whatever the size
of the workspace. Every change is written atomically under the writer lease.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .. import reserved_paths, state_paths
from ..cli_ops import OpError
from ..state_record_file import RecordUnreadable, read_line, write_atomic
from . import workspace_members
from .principal import RequestPrincipal

# Resource bounds on one grant's record, not vocabulary: a product opens a context for each conversation, and the
# bounds keep the record that each request reads to a few kilobytes. At either bound the member reconnects the
# product, which starts a new grant with an empty record.
MAX_LIVE = 64
MAX_CLOSED = 256
# Longer than any grant lives. A grant in use moves its record's last_seen (`admit`), so a record unseen this long
# belongs to an ended grant and dropping it evicts nothing live.
RETENTION_SECONDS = 400 * 24 * 3600
# A request moves its record's last_seen at most this often, so reads write about once a day, not on every request.
SEEN_REFRESH_SECONDS = 24 * 3600
# 64 live bindings of about 150 bytes and 256 closed ids of about 40 bytes, with room to spare.
_MAX_RECORD_BYTES = 64 * 1024

CONTEXT_CLOSED = "WORKSPACE_CONTEXT_CLOSED"

# The clock that every binding time reads; a test sets it to move time without sleeping.
clock = time.time


def _now() -> int:
    return int(clock())


@dataclass(frozen=True, slots=True)
class Holder:
    """The actor, the client and the grant that one record belongs to."""

    actor: str
    issuer: str
    client_id: str
    grant_id: str

    @property
    def file_name(self) -> str:
        parts = json.dumps([self.actor, self.issuer, self.client_id, self.grant_id], separators=(",", ":"))
        return hashlib.sha256(parts.encode()).hexdigest() + ".json"


@dataclass(frozen=True, slots=True)
class Binding:
    matter: str
    created: int
    last_seen: int


@dataclass(frozen=True, slots=True)
class Record:
    """One grant's bindings: each live context id to its binding, the closed context ids, and when the cell last wrote it."""

    holder: Holder
    live: dict[str, Binding]
    closed: frozenset[str]
    last_seen: int

    def stored(self) -> str:
        return json.dumps({
            "v": 1,
            "holder": [self.holder.actor, self.holder.issuer, self.holder.client_id, self.holder.grant_id],
            "live": {context: [b.matter, b.created, b.last_seen] for context, b in sorted(self.live.items())},
            "closed": sorted(self.closed),
            "last_seen": self.last_seen,
        }, separators=(",", ":"), sort_keys=True, ensure_ascii=True)


def bindings_dir(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(Path(vault_root)) / reserved_paths.MATTER_BINDINGS_DIRNAME


def record_path(vault_root: Path, holder: Holder) -> Path:
    return bindings_dir(vault_root) / holder.file_name


def holder_of(who: RequestPrincipal) -> tuple[Holder, str] | None:
    """The record and the context id that `who` acts in, or None for a request that names no member, client or grant."""
    member = who.workspace_member
    if member is None or who.client_binding is None or who.origin_session is None:
        return None
    client = who.client_binding
    return Holder(member.actor, client.issuer, client.client_id, who.origin_session.session_id), member.context_id


def product_declared(who: RequestPrincipal) -> bool:
    """Whether a trusted product declared this context: only such a product sends a context id other than the grant id.

    The gateway gives a direct connector its grant id as the context id, and lets only a trusted context supplier
    declare one of its own (infra/contracts/cloud-workspace-claims-v1.json, the member rules).
    """
    found = holder_of(who)
    return found is not None and found[1] != found[0].grant_id


def _record(raw: Any, holder: Holder) -> Record:
    if type(raw) is not dict or set(raw) != {"v", "holder", "live", "closed", "last_seen"} or raw["v"] != 1:
        raise ValueError("not a binding record")
    if raw["holder"] != [holder.actor, holder.issuer, holder.client_id, holder.grant_id]:
        raise ValueError("the record belongs to another holder")
    live = {}
    for context, entry in raw["live"].items():
        matter, created, last_seen = entry
        if not all(isinstance(value, str) and value for value in (context, matter)) \
                or not all(type(value) is int for value in (created, last_seen)):
            raise ValueError("a malformed binding")
        live[context] = Binding(matter, created, last_seen)
    closed = raw["closed"]
    if type(closed) is not list or not all(isinstance(context, str) and context for context in closed):
        raise ValueError("malformed closed contexts")
    if type(raw["last_seen"]) is not int:
        raise ValueError("a malformed time")
    return Record(holder, live, frozenset(closed), raw["last_seen"])


def read(vault_root: Path, holder: Holder) -> Record:
    """The holder's record, empty before its first binding; an unreadable record is unavailable, never empty."""
    path = record_path(vault_root, holder)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return Record(holder, {}, frozenset(), 0)
    except OSError:
        raise workspace_members.unreadable() from None
    try:
        return _record(json.loads(read_line(path, max_bytes=_MAX_RECORD_BYTES, name="matter binding")), holder)
    except (RecordUnreadable, ValueError, TypeError, AttributeError, RecursionError):
        raise workspace_members.unreadable() from None


def bound_matter(vault_root: Path, who: RequestPrincipal) -> str | None:
    """The matter that `who`'s work context holds, or None while it holds none or names no member."""
    found = holder_of(who)
    if found is None:
        return None
    binding = read(vault_root, found[0]).live.get(found[1])
    return binding.matter if binding is not None else None


def closed() -> workspace_members.WorkspaceAccessUnavailable:
    return workspace_members.WorkspaceAccessUnavailable(
        CONTEXT_CLOSED, "This conversation was closed, so it serves no content. Start a new conversation.")


def admit(vault_root: Path, who: RequestPrincipal) -> None:
    """Refuse a request in a context that its product closed, and note that the request used its grant's record.

    The grant never uses a closed context id again. A request on a grant whose record holds a binding or a closed id
    moves the record's last_seen once a day, so retention never drops a grant in use, nor reopens its closed ids.
    Principal resolution calls this at request entry, before the request holds any boundary.
    """
    found = holder_of(who)
    if found is None:
        return
    holder, context = found
    record = read(vault_root, holder)
    if context in record.closed:
        raise closed()
    if (record.live or record.closed) and _now() - record.last_seen >= SEEN_REFRESH_SECONDS:
        _note_use(vault_root, holder)


def _note_use(vault_root: Path, holder: Holder) -> None:
    from ..writer_lease import get_manager

    try:
        # A projection hold: the refresh moves no binding, so no cached read goes stale and the commit generation
        # stays. It never waits: a busy boundary skips the refresh, and a later request makes it.
        with get_manager().projection_guard(vault_root, operation="matter_binding_seen", holder_kind="command",
                                            acquire_seconds=0):
            current = read(vault_root, holder)
            now = _now()
            if (current.live or current.closed) and now - current.last_seen >= SEEN_REFRESH_SECONDS:
                _write(vault_root, replace(current, last_seen=now))
    except OpError as error:
        if error.code != "MUTATION_BUSY":
            raise


def _full() -> OpError:
    return OpError(
        "MATTER_CONTEXTS_FULL",
        "This connection holds as many conversations as it can. Reconnect the product to start new ones; "
        "the conversations it already has keep working.")


def _held(vault_root: Path, who: RequestPrincipal) -> tuple[Holder, str]:
    found = holder_of(who)
    if found is None:
        raise OpError("MATTER_UNAVAILABLE", "Only a workspace member's connection can work in a matter.")
    return found


def select(vault_root: Path, who: RequestPrincipal, matter: str) -> Binding:
    """Bind `who`'s context to `matter`, or answer the binding it already holds; the caller decided `matter` is selectable."""
    holder, context = _held(vault_root, who)
    from ..writer_lease import get_manager

    with get_manager().absorbing_mutation_guard(vault_root, operation="matter_binding"):
        current = read(vault_root, holder)
        if context in current.closed:
            raise closed()
        held = current.live.get(context)
        if held is not None:
            if held.matter == matter:
                return held
            raise OpError(
                "MATTER_ALREADY_SELECTED",
                "This conversation already works in another matter, and a conversation never changes matter. "
                + ("Start a new conversation in the product to work in this one." if product_declared(who)
                   else "Add a new connection to work in this one."))
        if len(current.live) >= MAX_LIVE or len(current.closed) >= MAX_CLOSED:
            raise _full()
        now = _now()
        binding = Binding(matter, now, now)
        _write(vault_root, replace(current, live={**current.live, context: binding}, last_seen=now))
        return binding


def close(vault_root: Path, who: RequestPrincipal) -> None:
    """Close a product-declared context: its binding ends and the grant never uses its id again."""
    holder, context = _held(vault_root, who)
    if not product_declared(who):
        raise OpError(
            "MATTER_CONTEXT_NOT_CLOSABLE",
            "A direct connection is one conversation and cannot close it. Remove the connection to end it.")
    from ..writer_lease import get_manager

    with get_manager().absorbing_mutation_guard(vault_root, operation="matter_binding"):
        current = read(vault_root, holder)
        if context in current.closed:
            return
        if len(current.closed) >= MAX_CLOSED:
            raise _full()
        live = {key: value for key, value in current.live.items() if key != context}
        _write(vault_root, replace(current, live=live, closed=current.closed | {context}, last_seen=_now()))


def _write(vault_root: Path, record: Record) -> None:
    directory = bindings_dir(vault_root)
    state_paths.ensure_vault_state_dir(vault_root)
    directory.mkdir(mode=0o700, exist_ok=True)
    write_atomic(record_path(vault_root, record.holder), record.stored())
    _drop_ended_grants(directory, keep=record.holder.file_name, now=record.last_seen)


def _drop_ended_grants(directory: Path, *, keep: str, now: int) -> None:
    """Remove each record that its grant has not written for `RETENTION_SECONDS`; a stat skips every recent one."""
    horizon = now - RETENTION_SECONDS
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name == keep or not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                continue
            try:
                if entry.stat(follow_symlinks=False).st_mtime >= horizon:
                    continue
                stored = json.loads(read_line(Path(entry.path), max_bytes=_MAX_RECORD_BYTES, name="matter binding"))
                if type(stored) is dict and type(stored.get("last_seen")) is int and stored["last_seen"] < horizon:
                    os.unlink(entry.path)
            except (OSError, RecordUnreadable, ValueError, RecursionError):
                continue  # an unreadable record stays: dropping it could reopen a closed context


# ---------------------------------------------------------------- the operations the settings tool offers

# The most matters one settings reply lists: a bound on the reply, not vocabulary. Every other one stays selectable by id.
MAX_LISTED = 50


def _not_selectable() -> OpError:
    # One answer for a scope that is unknown, not walled or unreadable, so the refusal reveals no scope.
    return OpError(
        "MATTER_NOT_SELECTABLE",
        "That is not a matter this person can work in. Call memory_settings with no arguments to see the ones they can.")


def _served(who: RequestPrincipal) -> Path:
    root = workspace_members.serving_root()
    if root is None or holder_of(who) is None:
        raise OpError("MATTER_UNAVAILABLE", "Only a workspace member's connection can work in a matter.")
    return root


def _readable(root: Path, who: RequestPrincipal, compiled, scope_id: str) -> bool:
    """Whether `who` may read `scope_id` apart from its walls: its connector entry admits it and a rule releases it."""
    from . import connector_boundary, egress, policy
    from .decisions import decide

    current = connector_boundary.snapshot(root, compiled)
    if current is not None and scope_id in current.configured_denied(who):
        return False
    purpose = egress._declared_purpose(root, who, who.purpose)
    return decide(frozenset({scope_id}), audience=who.audience_id, purpose=purpose, policy=compiled).level \
        > policy.DISCLOSURE_MIN


def _named(compiled, scope_id: str) -> dict[str, str]:
    scope = compiled.scopes[scope_id]
    return {"id": scope_id, "name": scope.name or scope_id}


def view(who: RequestPrincipal) -> dict[str, Any] | None:
    """The matter this conversation works in and the ones it may select; None when no wall applies to `who`."""
    from . import policy

    root = workspace_members.serving_root()
    if root is None or holder_of(who) is None:
        return None
    compiled = policy.load(root)
    walled = [scope_id for scope_id, scope in compiled.scopes.items() if scope.walled]
    if not walled:
        return None
    selected = bound_matter(root, who)
    choices = sorted((_named(compiled, scope_id) for scope_id in walled if _readable(root, who, compiled, scope_id)),
                     key=lambda named: (named["name"], named["id"]))
    shown: dict[str, Any] = {
        "selected": _named(compiled, selected) if selected in compiled.scopes else None,
        "choices": choices[:MAX_LISTED],
    }
    if len(choices) > MAX_LISTED:
        shown["more_choices"] = len(choices) - MAX_LISTED
    return shown


def choose(who: RequestPrincipal, matter: str) -> dict[str, Any]:
    """Bind this conversation to `matter`, a walled scope that `who` may read; selecting it again answers the same binding."""
    from . import policy

    root = _served(who)
    compiled = policy.load(root)
    scope = compiled.scopes.get(matter)
    if scope is None or not scope.walled or not _readable(root, who, compiled, matter):
        raise _not_selectable()
    select(root, who, matter)
    named = _named(compiled, matter)
    return {"user_summary": f"This conversation works in {named['name']}.", "matter": named}


def end(who: RequestPrincipal) -> dict[str, Any]:
    """Close this product-declared conversation; its id serves nothing for the rest of the grant."""
    close(_served(who), who)
    return {"user_summary": "This conversation is closed. Start a new one to keep working."}
