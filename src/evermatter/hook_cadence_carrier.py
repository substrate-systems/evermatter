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

The same request says which fetch it is and how the hook's earlier ones ended (`FETCH_HEADER`). Only the hook
knows whether it gave up waiting, so its next request tells the service, and the call ledger keeps it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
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

#: The request header that names the hook's fetch and tells how earlier ones ended, separated by commas. The first item
#: is `KIND.ID`, and each other one `KIND.ID.END.MS.AGO`: how long the hook waited, and the seconds since then.
#: An older service ignores this header too.
FETCH_HEADER = "x-evermatter-hook-fetch"
#: The hook's fetches: at the start of a chat, before a prompt, after a tool call that entered another repository, and
#: for the saved level alone.
FETCHES = ("start", "prompt", "switch", "level")  # nosemgrep: ep-word-set -- the protocol's closed kinds
#: How a fetch ended for the hook: its context arrived in time, no answer came before the hook gave up, the service
#: refused or the connection failed, an answer in time brought no context, or the hook paused and asked nothing.
FETCH_ENDS = (  # nosemgrep: ep-word-set -- the protocol's closed ends
    "arrived", "gave_up", "failed", "no_context", "paused",
)
#: The ends of a request that was answered in time. The hook tells what such a request told no more.
ANSWERED = ("arrived", "no_context")  # nosemgrep: ep-word-set -- two of the closed ends
#: The earlier fetches that one request may tell of, and for how long the hook tells of one.
MAX_TOLD = 16
TOLD_SECONDS = 86_400
_FETCH = rf"(?P<for>{'|'.join(FETCHES)})\.(?P<id>[0-9a-f]{{16}})"
_NAMED = re.compile(_FETCH)  # nosemgrep: ep-word-regex -- this header's own form
_TOLD = re.compile(  # nosemgrep: ep-word-regex -- this header's own form
    rf"{_FETCH}\.(?P<outcome>{'|'.join(FETCH_ENDS)})\.(?P<ms>[0-9]{{1,6}})\.(?P<ago_s>[0-9]{{1,5}})"
)

#: The resolution sources that are a person's saved choice, which is all the hooks may be told.
SAVED_SOURCES = frozenset({"preference:context", "preference"})
#: Sources that mean the person has no saved level in force. `env` and `preference:unavailable` are left out:
#: an operator environment shadows a saved level without clearing it, and an unreadable record proves nothing.
UNSAVED_SOURCES = frozenset({"config", "default"})
#: The block's `source` when no saved level is in force; the hook then drops the level it stored.
NO_SAVED_LEVEL = "none"

# None for ordinary recall. Only a hook session fetch can opt into a smaller reply.
_CADENCE_ONLY: ContextVar[bool | None] = ContextVar("evermatter_hook_cadence_only", default=None)


def fetch_note(headers: Mapping[str, str]) -> dict | None:
    """What a request's headers say of the hook's fetches, for its ledger row; None for any other request.

    A hook of an older release does not name its fetch, so `for` is then `unknown`. An item in another form is
    left out: an end that nobody can read stays unknown."""
    if headers.get(HEADER) != "1":
        return None
    own, *earlier = (item.strip() for item in headers.get(FETCH_HEADER, "").split(","))
    named = _NAMED.fullmatch(own)
    note: dict = named.groupdict() if named else {"for": "unknown"}
    if headers.get(ONLY_HEADER) == "1":
        note["for"] = "level"  # the reply carries no context, whatever asked for it
    told = [
        {**end.groupdict(), "ms": int(end["ms"]), "ago_s": int(end["ago_s"])}
        for end in map(_TOLD.fullmatch, earlier[:MAX_TOLD]) if end and int(end["ago_s"]) <= TOLD_SECONDS
    ]
    return note | {"told": told} if told else note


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
