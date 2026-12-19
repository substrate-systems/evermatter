"""The saved involvement level, carried to the client hooks in their own session fetch.

A person's saved involvement level lives on the server, per identity. The nudge hooks run on the
client machine and resolve their cadence from their environment and that machine's config file, so
a level saved through `memory_settings` never reached them. The hooks already make one bounded
session-context fetch per prompt; this carrier answers that fetch, and only that fetch, with the
level the request resolved and where it came from. The hook stores the answer and resolves from
it, after its own environment and before its config file.

The request names itself with a header the hook sends (`HEADER`), never a body field: an older
service refuses an unknown body field with a 400, which would break the fetch while a plugin runs
ahead of its service, and an agent's own `recall_context` cannot send a header at all. The block
is owed only to a coding-context caller whose level comes from a saved preference. An operator
environment, a config file, the default and an unreadable record are not a person's saved choice,
so they are never carried and a hook keeps resolving them itself.

The block rides every hook session fetch and is never left out because a token says it was sent. The
hook stores the level once per hook home, which every session on the machine shares, while a token
belongs to one session: a session that held an older level would otherwise never be sent the new one,
and the hook home would keep the level another session stored. The block is a few dozen characters.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from . import capture_carrier, prominence

log = logging.getLogger(__name__)

#: The key a packet carries the block under.
PACKET_KEY = "hook_cadence"

#: The request header the retrieve hook's session fetch sends. Not stripped by the ingress, which
#: removes only the `x-*-internal-` family.
HEADER = "x-evermatter-hook-session"
#: An older service ignores this header and still honors the ordinary session header.
ONLY_HEADER = "x-evermatter-hook-cadence-only"
ONLY_KEY = "hook_cadence_only"

#: The resolution sources that are a person's saved choice, which is all the hooks may be told.
SAVED_SOURCES = frozenset({"preference:context", "preference"})
#: Sources that mean the person has no saved level in force. `env` and `preference:unavailable` are left out:
#: an operator environment shadows a saved level without clearing it, and an unreadable record proves nothing.
UNSAVED_SOURCES = frozenset({"config", "default"})
#: The block's `source` when no saved level is in force; the hook then drops the level it stored.
NO_SAVED_LEVEL = "none"

# None for ordinary recall. Only a hook session fetch can opt into a smaller reply.
_CADENCE_ONLY: ContextVar[bool | None] = ContextVar("evermatter_hook_cadence_only", default=None)


@contextmanager
def session_fetch(active: bool, *, cadence_only: bool = False) -> Iterator[None]:
    """Mark the request in scope as the hook's own session fetch, when `active`."""
    token = _CADENCE_ONLY.set(cadence_only if active else None)
    try:
        yield
    finally:
        _CADENCE_ONLY.reset(token)


def block() -> dict[str, str] | None:
    """The saved level this request's caller resolves, or None when the hooks are not to be told one."""
    context = prominence._applied_context(None)
    if context != prominence.CODING_CONTEXT:
        return None
    served = prominence.resolve_context(context)
    if served["source"] in SAVED_SOURCES:
        return {"level": served["level"], "source": served["source"]}
    if served["source"] in UNSAVED_SOURCES:
        # A machine level can win even when the preference read failed. Only a successful read proves clearance.
        if not prominence.preference_read_succeeded():
            return None
        # No saved level is in force, so a hook home still holding one would keep a level the person cleared.
        return {"source": NO_SAVED_LEVEL}
    return None


def current(continuity: str | None, *, room: int) -> capture_carrier.Policy | None:
    """What this request is owed of the block, or None. Never raises: it is advice to a read."""
    try:
        if _CADENCE_ONLY.get() is None:
            return None
        served = block()
        # No continuity: whether this session holds the block says nothing about the shared hook home.
        return None if served is None else capture_carrier.owed(served, None, PACKET_KEY, room=room)
    except Exception:  # noqa: BLE001 - optional guidance never breaks an activation
        log.debug("hook cadence unavailable (non-fatal)", exc_info=True)
        return None


def recovery_packet() -> dict | None:
    """Resolve the same saved choice without assembling or acknowledging any session context."""
    if not _CADENCE_ONLY.get():
        return None
    try:
        served = block()
        return None if served is None else {ONLY_KEY: True, PACKET_KEY: served}
    except Exception:  # noqa: BLE001 - optional recovery cannot prevent ordinary recall
        log.debug("hook cadence recovery unavailable", exc_info=True)
        return None
