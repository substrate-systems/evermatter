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

import contextlib
import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import read_door, read_door_search, read_engine_client

COMMAND = read_door.RECALL
#: The arguments that no recall of the engine's follows yet. A declared purpose, an empty one too, can decide a sharing
#: rule, and the engine holds no rule of purpose.
_WHOLE = ("pending_write_refs", "purpose")  # nosemgrep: ep-word-set -- this tool's own argument names


def _drops_timings(arguments: dict[str, Any]) -> bool:
    """Whether the reply leaves out the table of times that this caller asked for, and the size of the packet that counts
    it. Only the compact reply over MCP does (`recall_summary.project`): REST and the full detail show both."""
    from . import capabilities

    surface = capabilities.current_active_surface()
    return (surface is not None and surface.surface == "mcp"
            and arguments.get("response_detail") in (None, "compact"))


def known_refusal(arguments: dict[str, Any]) -> str | None:
    """Why the engine refuses this recall whatever the vault holds, or why this door cannot frame it. Otherwise None."""
    from . import hook_cadence_carrier, read_door_state, read_engine_settings
    from .read_door_process import DOOR

    turn = str(arguments.get("turn") or "").strip()
    # The arguments do not show it: a header of the request says it, over REST alone.
    if not turn and hook_cadence_carrier._CADENCE_ONLY.get():  # noqa: SLF001 - what `recovery_packet` asks
        return read_door.LEVEL_ALONE
    if read_engine_settings.leaves_recall() or read_in_pieces(turn):
        return "surface"
    # An empty one is one that Python reads too.
    if any(arguments.get(name) not in (None, False) for name in _WHOLE):
        return "args_unported"
    # The maps packet reads nothing of an `anchor`, so the engine follows any text. Python's surface refuses another value.
    if not isinstance(arguments.get("anchor"), str | None):
        return "args_unported"
    # The times are of Python's own stages, so no engine has them. Where the reply drops them, the recall is the same
    # without the argument (`for_engine`).
    timed = arguments.get("include_timings")
    if timed not in (None, False) and not (timed is True and _drops_timings(arguments)):
        return "args_unported"
    if not turn and (arguments.get("conversation") or arguments.get("trigger") == "task_refresh"):
        return "args_unported"
    return None if read_door_state.current(DOOR.link) else "recall_state_behind"


def read_in_pieces(turn: str) -> bool:
    """Whether ``turn`` is longer than one reading by meaning (``turn_pieces``). The engine reads one text, the start of a
    long message, so Python answers such a recall until the engine reads the pieces too."""
    from . import turn_pieces

    return len(turn_pieces.split(turn).texts) > 1


def for_engine(args: dict[str, Any]) -> dict[str, Any]:
    """``args`` as the engine takes them, once `known_refusal` let the recall through: a request for times then changes
    nothing that the caller gets. A null stays: Python takes none, and the engine refuses it."""
    return {name: value for name, value in args.items() if name != "include_timings" or value is not True}


def frame_state(root: Path, args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The frame's ``state.recall`` for these arguments, and the names of the files beside the store that the engine
    then reads. The frame carries ``state.search`` too."""
    from . import read_engine_recall_state

    recall = read_engine_recall_state.recall_frame_state(root, args)
    return recall, [*recall["files"].values()]


def rows(root: Path) -> tuple[tuple[str, int, int], ...]:
    """The index and the catalogue as files: the name, the time and the size of each, and of its log while that holds a
    write. A build brings them up after a save, and no commit comes then. A reader leaves an empty log at most."""
    from . import context_catalogue, working_set_index

    found = []
    for path in (working_set_index.sidecar_path(root), context_catalogue.sidecar_path(root)):
        for file in (path, path.with_name(f"{path.name}-wal")):
            with contextlib.suppress(OSError):
                if (seen := os.stat(file)).st_size:
                    found.append((file.name, seen.st_mtime_ns, seen.st_size))
    return tuple(found)


def withheld(root: Path, answer: read_engine_client.EngineReply, arguments: dict[str, Any]) -> list[str]:
    """The pages that the reply names and that may not leave now, each at its own level as in a search.

    A receipt lists a collection of the store where it is first decided. The worker decides its catalogue in the order
    of the paths before it ranks anything, so the collections of this reply are recorded in that order here. The filter
    that runs behind this step would list them in the order of the reply. Without a turn the worker ranks nothing, and
    decides only the pages that its map names, in the same order. Whatever else the reply names is left to that filter,
    in both processes."""
    from .collection_store import ownership
    from .governance import egress

    kept_back = read_door_search.withheld(root, answer, arguments)
    if not kept_back:
        named = {record["path"] for record in answer.records}
        if not str(arguments.get("turn") or "").strip():
            named = egress._working_set_paths({"map": (answer.reply or {}).get("map")})[0]  # noqa: SLF001 - as the worker
        for path in sorted(named):
            if ownership.owned(root, path) is not None:
                egress.release_level_for(root, path)
    return kept_back


def let_go(answer: read_engine_client.EngineReply) -> Callable[[str], bool]:
    """Whether ``withheld`` decided the release of a page that the reply names by this name, when it kept nothing back, or
    the name is of no page. False when nothing here can tell.

    The map and its parts by topic are lists, and each page on one is an entry of its own. A profile is about its anchor.
    The engine shows the path of an entry's page, and records that page, so an anchor's entry without a path has none: a
    project that only the registry knows. A reference or a path still needs a record there. A short id stands beside the
    reference of the page or the collection that it is of, which is decided by itself.

    The owner of a collection names its fields, so a value of a row can stand under a name such as ``to``. The engine serves
    only fields that the manifest types as plain values, and never a link. Such a value is the collection's own and leaves
    with it, also one with a slash in it. One that is spelled as a reference, a wikilink, a Markdown file or a path below
    the managed root can still name a page, and nothing here tells which."""
    from . import context_refs, context_views, kbdir, memory_refs, page_ids, structured_collections
    from .governance import egress

    def owner(name: str) -> str:
        """The page or collection that the name belongs to: its id for a reference to it, to a unit or to a row of it."""
        page = name.partition("#")[0]
        row = structured_collections.parse_row_ref(page)
        return memory_refs.parse_memory_ref(page) or (row[1] if row else name)

    def entries(block: str, member: str) -> list[dict[str, Any]]:
        return ((answer.reply or {}).get(block) or {}).get(member) or []

    def spells_a_page(value: str) -> bool:
        """Whether a value of a row is spelled as a page. The slash of a plain text is no sign of one.

        The path is one below the wrapper folder in both layouts. In a vault without that folder (``root``) every plain
        text would count as a path inside the managed root, so the bound layout is not asked."""
        text = value.strip()
        return (context_refs.parse_ref(text) is not None
                or kbdir.managed_split(text, layout=kbdir.Layout.NESTED) is not None
                or egress._is_page_shaped(value.replace("/", " ")))  # noqa: SLF001 - the filter's own word for a page's name

    released = frozenset(owner(str(record[key])) for record in answer.records for key in ("path", "unit") if record.get(key))
    without_a_page = {
        str(entry["ref"]) for block in ("map", "turn_slice") for entry in entries(block, "items")
        if entry.get("kind") == context_views.KIND_ANCHOR and entry.get("ref") and not entry.get("path")
        and not egress._is_page_shaped(str(entry["ref"]))}  # noqa: SLF001 - as above
    for block, rows in (("records", "rows"), ("subject_records", "newest")):
        for entry in entries(block, "entries"):
            if owner(str((entry.get("collection") or {}).get("ref"))) in released:
                # The units of the fields stand under the same names.
                for fields in (entry.get("units"), entry.get("unresolved_units"),
                               *(row.get("values") for row in entry.get(rows) or ())):
                    without_a_page |= {value for value in (fields or {}).values()
                                       if isinstance(value, str) and not spells_a_page(value)}

    def lets_go(name: str) -> bool:
        view = context_views.parse_view_ref(name)
        if view is not None:
            return (view.kind in (context_views.VIEW_MAP, context_views.VIEW_TOPIC, context_views.VIEW_UNFILED)
                    or view.kind == context_views.PROFILE_ANCHOR and lets_go(view.key))
        return owner(name) in released or page_ids.is_page_id(name) or name in without_a_page

    return lets_go


def told_once(attempt: read_door.Attempt, root: Path, answer: read_engine_client.EngineReply, session: Any) -> None:
    """Claim the vocabulary block of this reply for its conversation. A lost claim takes the block out: another reply
    of this moment tells it. A reply that does not leave after all gives the claim back (``Attempt.take_back``).

    The connector fits its short reply to the caller's size after the release, and may cut the block. Then the claim
    waits for that, as Python's own does (``recall_delivery``)."""
    from . import recall_delivery, vocabulary_delta

    if attempt.rehearsal:
        return
    for claim in (intent for intent in answer.intents if intent["kind"] == "claim"):
        won = functools.partial(
            _won, attempt, claim, {"previous": claim["previous"], "vault_root": root, "session": session})
        deliver = _silently(won) if claim["block"] is None else vocabulary_delta.delivery(won, claim["chars"])
        if (queue := recall_delivery.holding()) is None:
            deliver(answer.reply)
        else:
            queue.hold(claim["block"] or claim["scope"], deliver)


def _silently(won: Callable[[], bool]) -> Callable[[dict[str, Any]], None]:
    """The step of a claim without a block: it notes what the conversation knows, and the reply says nothing of it."""

    def claim(_reply: dict[str, Any]) -> None:
        won()

    return claim


def _won(attempt: read_door.Attempt, claim: dict[str, Any], ledger: dict[str, Any]) -> bool:
    """Whether this reply gets the claim. The attempt then knows how to give it back."""
    from . import due_state

    if attempt.shadow:
        return attempt.vocabulary[1]
    # The claim goes back after the request, when nothing says any more whose it was.
    ledger = {**ledger, "whose": due_state.emission_key(ledger["vault_root"], session=ledger["session"])}
    if not due_state.claim(claim["scope"], claim["value"], **ledger):
        return False
    attempt.vocabulary = claim["previous"], True
    attempt.taken.append(functools.partial(due_state.release, claim["scope"], claim["value"], **ledger))
    return True


def leave(attempt: read_door.Attempt, root: Path, arguments: dict[str, Any], packet: dict[str, Any]) -> None:
    """Count this recall here, and leave the worker what it counts and logs of one of its own.

    At the connector both wait until the reply is fixed, because the caller may have left, or the worker may answer."""
    from . import recall_delivery

    if attempt.shadow:
        return
    took = round(attempt.elapsed_ms(), 3)
    if (queue := recall_delivery.holding()) is None:
        _leave(attempt, root, arguments, packet, took)
    else:
        queue.hold("recalled", lambda _: _leave(attempt, root, arguments, packet, took))


def _leave(
    attempt: read_door.Attempt, root: Path, arguments: dict[str, Any], packet: dict[str, Any], took: float,
) -> None:
    from . import query_log, read_door_state, working_set_conversation

    client, session = arguments.get("client"), arguments.get("session")
    if (copy := read_door_state.COPY) is not None:
        attempt.leave(**copy.recalled(root, str(arguments.get("turn") or ""), session))
    attempt.leave(
        "query_log", tool=COMMAND,
        watch=query_log.activation_watch(packet, client=client, duration_ms=took),
        row=query_log.activation_row(
            root, packet=packet, client=client, session=session, duration_ms=took,
            conversation=working_set_conversation.bound(arguments.get("conversation")).counts,
            trigger=arguments.get("trigger") or "user_turn", task_context_guard=_guard(packet)))
    built_from = packet.get("generation") or {}
    if built_from.get("index_stale"):
        # The worker's own recall would ask for the builds that it finds missing. The door has none to ask for.
        attempt.leave("lagging", state=built_from["freshness_key"])


def _guard(packet: dict[str, Any]) -> dict[str, Any] | None:
    """What ``context_task.guarded`` counts for the log. The engine reads the block and its sources in one snapshot, so
    it serves all that it found."""
    block = packet.get("task_context")
    if not isinstance(block, dict):
        return None
    found = len(block["candidates"]) + len(block["methods"]["items"])
    return {"kept": found, "found": found, "ms": 0, "stop": None}
