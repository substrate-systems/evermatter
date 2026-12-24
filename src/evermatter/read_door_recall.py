"""What a recall asks of the read door beyond what every read does (design D10 of
``move-the-evermatter-core-to-rust``, "Recall state").

The engine serves a recall only to an owner who reads the whole vault, and to nobody else. So what decides its release
is the vault's governance, which is compared again before the reply leaves, and the pages that the engine names are
decided on top of that.

A recall also tells its caller some things once, and Python counts it. The upkeep item and the advice to save an episode
are the worker's alone: the engine refuses a recall that may carry one. The vocabulary block is claimed here
(``told_once``). What the worker then counts and records, ``leave`` gives it after the reply.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import read_door, read_door_search, read_engine_client

COMMAND = read_door.RECALL
#: The pass of a hook's fetch that asks for its person's saved level alone. Python answers it before it reads anything.
LEVEL_ALONE = "level_alone"
#: The arguments that no recall of the engine's follows yet.
_WHOLE = ("anchor", "pending_write_refs", "include_timings")  # nosemgrep: ep-word-set -- this tool's own argument names


def known_refusal(arguments: dict[str, Any]) -> str | None:
    """Why the engine refuses this recall whatever the vault holds, or why this door cannot frame it. Otherwise None."""
    from . import hook_cadence_carrier, read_door_state, read_engine_settings
    from .read_door_process import DOOR

    turn = str(arguments.get("turn") or "").strip()
    # The arguments do not show it: a header of the request says it, over REST alone.
    if not turn and hook_cadence_carrier._CADENCE_ONLY.get():  # noqa: SLF001 - what `recovery_packet` asks
        return LEVEL_ALONE
    if read_engine_settings.leaves_recall():
        return "surface"
    # An empty anchor is one that Python reads too.
    if any(arguments.get(name) not in (None, False) for name in _WHOLE):
        return "args_unported"
    if not turn and (arguments.get("conversation") or arguments.get("trigger") == "task_refresh"):
        return "args_unported"
    return None if read_door_state.current(DOOR.link) else "recall_state_behind"


def frame_state(root: Path, args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The frame's ``state.recall`` for these arguments, and the names of the files beside the store that the engine
    then reads. The frame carries ``state.search`` too."""
    from . import read_engine_recall_state

    recall = read_engine_recall_state.recall_frame_state(root, args)
    return recall, [*recall["files"].values()]


def withheld(root: Path, answer: read_engine_client.EngineReply, arguments: dict[str, Any]) -> list[str]:
    """The pages that the reply names and that may not leave now, each at its own level as in a search.

    A receipt lists a collection of the store where it is first decided. The worker decides its catalogue in the order
    of the paths before it ranks anything, so the collections of this reply are recorded in that order here. The filter
    that runs behind this step would list them in the order of the reply. Without a turn the worker ranks nothing, and so
    decides and records none."""
    from .collection_store import ownership
    from .governance import egress

    kept_back = read_door_search.withheld(root, answer, arguments)
    if not kept_back and str(arguments.get("turn") or "").strip():
        for path in sorted({record["path"] for record in answer.records}):
            if ownership.owned(root, path) is not None:
                egress.release_level_for(root, path)
    return kept_back


def let_go(answer: read_engine_client.EngineReply) -> Callable[[str], bool]:
    """Whether ``withheld`` decided the release of a page that the reply names by this name, when it kept nothing back.
    False when nothing here can tell.

    A topic of the map is a word of the vault's vocabulary and no page. A short id stands beside the reference of the page
    or the collection that it is of, which is decided by itself."""
    from . import context_views, memory_refs, page_ids, structured_collections

    def owner(name: str) -> str:
        """The page or collection that the name belongs to: its id for a reference to it, to a unit or to a row of it."""
        page = name.partition("#")[0]
        row = structured_collections.parse_row_ref(page)
        return memory_refs.parse_memory_ref(page) or (row[1] if row else name)

    released = frozenset(owner(str(record[key])) for record in answer.records for key in ("path", "unit") if record.get(key))

    def lets_go(name: str) -> bool:
        view = context_views.parse_view_ref(name)
        return (owner(name) in released or page_ids.is_page_id(name)
                or view is not None and view.kind == context_views.VIEW_TOPIC)

    return lets_go


def told_once(attempt: read_door.Attempt, root: Path, answer: read_engine_client.EngineReply, session: Any) -> None:
    """Claim the vocabulary block of this reply for its conversation. A lost claim takes the block out: another reply
    of this moment tells it. A reply that does not leave after all gives the claim back (``Attempt.take_back``).

    The connector fits its short reply to the caller's size after the release, and may cut the block. Then the claim
    waits for that, as Python's own does (``vocabulary_delta.held``)."""
    from . import vocabulary_delta

    if attempt.shadow or attempt.rehearsal:
        # The worker of a shadow told its caller itself.
        return
    for claim in (intent for intent in answer.intents if intent["kind"] == "claim"):
        won = functools.partial(
            _won, attempt, claim, {"previous": claim["previous"], "vault_root": root, "session": session})
        if claim["block"] is None:
            won()
            continue
        deliver, seam = vocabulary_delta.delivery(won, claim["chars"]), vocabulary_delta.holding()
        if seam is None:
            deliver(answer.reply)
        else:
            seam.append(deliver)


def _won(attempt: read_door.Attempt, claim: dict[str, Any], ledger: dict[str, Any]) -> bool:
    """Whether this reply gets the claim. The attempt then knows how to give it back."""
    from . import due_state

    if not due_state.claim(claim["scope"], claim["value"], **ledger):
        return False
    attempt.taken.append(functools.partial(due_state.release, claim["scope"], claim["value"], **ledger))
    return True


def leave(attempt: read_door.Attempt, root: Path, arguments: dict[str, Any], packet: dict[str, Any]) -> None:
    """Count this recall here, and leave the worker what it counts and logs of one of its own."""
    from . import query_log, read_door_state, working_set_conversation

    if attempt.shadow:
        return
    client, session = arguments.get("client"), arguments.get("session")
    if (copy := read_door_state.COPY) is not None:
        attempt.leave(**copy.recalled(root, str(arguments.get("turn") or ""), session))
    took = round(attempt.elapsed_ms(), 3)
    attempt.leave(
        "query_log", tool=COMMAND,
        watch=query_log.activation_watch(packet, client=client, duration_ms=took),
        row=query_log.activation_row(
            root, packet=packet, client=client, session=session, duration_ms=took,
            conversation=working_set_conversation.bound(arguments.get("conversation")).counts,
            trigger=arguments.get("trigger") or "user_turn", task_context_guard=_guard(packet)))


def _guard(packet: dict[str, Any]) -> dict[str, Any] | None:
    """What ``context_task.guarded`` counts for the log. The engine reads the block and its sources in one snapshot, so
    it serves all that it found."""
    block = packet.get("task_context")
    if not isinstance(block, dict):
        return None
    found = len(block["candidates"]) + len(block["methods"]["items"])
    return {"kept": found, "found": found, "ms": 0, "stop": None}
