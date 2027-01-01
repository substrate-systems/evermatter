"""One source for moves over closed read-response states and hook compatibility."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from . import (
    activation_result,
    capabilities,
    mode,
    ranked_paging,
    unit_listing,
    working_set_resolve,
)
from .operation_entries import format_call

# Protocol prose bound, reserved before activation packet caching.
MAX_CHARS = 240
POINTER = "Follow `next_action` when present."
#: How the move to the catalogue begins. A reply that holds only a part of the catalogue says that instead (`recall_fit`).
SKILLS_LISTED = "The owner's own skills and collections are listed in this recall."
#: The same where the reply holds those that were found for the message (`recall_choice`).
SKILLS_CHOSEN = "The owner's own skills and collections that may fit this message are listed in this recall."
#: What the move to a lead calls its reference. `recall_fit` puts one of the others there in a reply whose leads, all or
#: some, carry `ref` alone.
TASK_REF = "a read ref from the task context"
TASK_REF_ALONE = "a ref from the task context"
TASK_REF_MIXED = "the read ref of a lead that has one, or the ref of any other, from the task context"
# Setting, read like the other media settings (`EVERMATTER_<NAME>`, else the machine's config key, else the default):
# the seconds each side of a hit's matched moment that its media move reads.
WINDOW_HALF_SETTING = "media_moment_window_half_seconds"
DEFAULT_WINDOW_HALF_SECONDS = 15


def templates(activate: str, read: str, search: str) -> dict[str, str]:
    """State names and transitions are fixed by the read-next-action contract."""
    return {
        activation_result.INDEX_WARMING: f"Recall is still warming; this is not an empty search. Use {search} for relevant stored material.",
        "ambiguous": f"These candidates need a choice. Call {activate} again with the original turn and `anchor` set to the ref you mean.",
        "method_reset": "Discard the skills, collections and approaches you hold before reuse. Read the current page for its scope and exclusions before applying it within existing authority.",
        "method_selected": f"A saved skill or collection fits this turn: follow its contract in the returned methods where it fits, within existing authority; a skill's result says how to follow it. Use {read} on its read ref first when the contract is cut.",
        "skill_check": f"{SKILLS_LISTED} If one covers this turn, use {read} on it and follow it within existing authority before answering; a skill's result says how to follow it.",
        "task_read": f"Use {read} to open {TASK_REF} before relying on it. Read its scope and exclusions before applying it within existing authority.",
        "review_due": "Apply the served stance with its review caveat; its check date has passed, so verify it before relying on it.",
        "slice_empty": f"Map and slice cover compiled material only. Use {search} for captured Sources; an empty slice is not proof of absence.",
        # The text a REST or hook caller sees and the hook's fallback: it holds the hook's continuity itself, and the
        # packet already says which blocks the budget cut. The MCP door's `say` names both (`_follow_up`).
        "task_refresh": f"Recall ran out of time before it finished its context. Call {activate} again with the same turn and `trigger` set to `task_refresh`.",
        "refresh_cut": f"Recall ran out of time again. Use {search} for what you need instead of recalling again.",
        "unfinished": f"Recall did not finish searching. Use {search} with the names or key words in the message as the query before you say what memory holds.",
        "related": f"Related pages (not loaded). Use {read} to read a relevant ref before relying on it.",
        "search_miss": "Empty recall means not found in that query/scope. Try related terms or scope='vault'. Raw Records/Planning remain excluded; inspect/query collections.",
    }


def _offered(command: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The call that carries `arguments` on the serving surface, or None when that surface does not offer it.

    A move never names a call that would fail: the surface must list the spelled tool, and the
    command's own renderings must still carry the selected kind (a Cloud cell withholds some).
    """
    try:
        tool, spelled = capabilities.active_spell_call(command, arguments)
    except ValueError:
        return None
    active = capabilities.current_active_surface()
    if active is not None and not active.callable_commands.intersection((command, tool)):
        return None
    if active is not None and active.contributing_commands:
        served = active.contributing_commands
    else:
        from .commands import PRODUCT_COMMANDS

        served = PRODUCT_COMMANDS
    entries = [entry for entry in served if getattr(entry, "name", None) == command]
    if not entries:
        # A default Cloud cell serves no `read_media`, though its door tool is listed for other operations.
        return None
    selecting = [rendering for entry in entries for rendering in entry.renderings if rendering.selector]
    # A command whose reads and writes are separate renderings carries the kind in one of them.
    if selecting and not any(
        arguments.get(rendering.selector) in {variant.action for variant in rendering.variants}
        for rendering in selecting
    ):
        return None
    return tool, spelled


def moment_window(hit: Mapping[str, Any]) -> dict[str, int] | None:
    """The window a hit's media move reads around its matched moment, or None when the hit names no moment.

    The one window rule (keep-every-slide-change D1, serve-media-moments D8): the setting's seconds each side of
    `transcript_match_at`, starting no earlier than 0. The read cuts the end at the recording's end.
    """
    from .find_types import parse_timestamp

    at = parse_timestamp(hit.get("transcript_match_at"))
    if at is None:
        return None
    half = mode.int_setting(WINDOW_HALF_SETTING, DEFAULT_WINDOW_HALF_SECONDS)
    return {"start_sec": max(0, at - half), "end_sec": at + half}


def _viewable(hit: object) -> tuple[str, dict[str, Any], str] | None:
    """The spelled call that reads this hit and its media kind, or None when this surface cannot read it.

    `media_type` is the hit's media kind; `read_media` selects on the same closed kind names, so a kind
    it does not carry gets no move. An audio hit's call reads the window around its matched moment.
    """
    if not isinstance(hit, Mapping):
        return None
    kind, path = hit.get("media_type"), hit.get("media_file")
    if not (isinstance(kind, str) and isinstance(path, str) and path):
        return None
    arguments: dict[str, Any] = {"media": kind, "path": path}
    if kind == "audio":
        arguments.update(moment_window(hit) or {})
    call = _offered("read_media", arguments)
    return None if call is None else (*call, kind)


def _shown(hits: object) -> list[object]:
    """What a search result can show, in order: its hits, then the pictures its note hits point at."""
    listed = list(hits) if isinstance(hits, (list, tuple)) else []
    pointers = [
        pointer
        for hit in listed if isinstance(hit, Mapping) and isinstance(hit.get("pictures"), list)
        for pointer in hit["pictures"]
    ]
    return [*listed, *pointers]


def _callable(command: str) -> bool:
    """Whether this surface lets the caller call `command`: a move never names a tool that would fail."""
    tools = capabilities.active_tools(command)
    active = capabilities.current_active_surface()
    # All names here are command-registry aliases, not interpretations of a user message.
    names = (command, *tools, capabilities.active_spell_call(command, {})[0])
    return bool(tools) and (active is None or bool(active.callable_commands.intersection(names)))


def _later_turns(continuity: str | None) -> str | None:
    """The later-turns move for this call, or None when the call gets none.

    One recall at the start of a conversation left later questions answered from general
    knowledge, although the user's recorded view existed (incidents of 2026-11-24 and 2026-11-25). Only a
    hookless conversation client lacks per-turn guidance, and only a level that recalls
    proactively asks for it; a conversation's first recall carries the move once.
    """
    from . import prominence
    from .governance import principal

    who = principal.current_principal()
    if continuity or who is None or who.surface != "mcp":
        return None
    if prominence.context_for_surface(prominence.detect_surface()) != prominence.CONVERSATION_CONTEXT:
        return None
    if not prominence.engages_any_subject(prominence.resolve()):
        return None
    if not (_callable("search_memory") and _callable("activate_context")):
        return None
    text = (
        "Before you answer a later turn with a new question or claim on the user's life, work or a topic their "
        f"memory lists, {capabilities.active_call_text('search_memory', {})} it or call "
        f"{capabilities.active_call_text('activate_context', {})} again: they may keep a view on it. "
        "One about nothing of theirs needs none."
    )
    if len(text) > MAX_CHARS:
        raise ValueError("later-turns prose exceeds its protocol bound")
    return text


#: The largest share of a caller's requested characters that the later-turns move may hold back.
#: A caller that asks for a small packet keeps its map; the move then rides only on room left over.
LATER_TURNS_MAX_SHARE = 0.1


def later_turns_reserve(continuity: str | None, requested_chars: int) -> int:
    """Characters the packet holds back so a full map cannot crowd out the later-turns move."""
    try:
        size = len(_later_turns(continuity) or "")
    except Exception:  # noqa: BLE001 - an optional move never fails the read
        return 0
    return size if size <= requested_chars * LATER_TURNS_MAX_SHARE else 0


def attach_later_turns(packet: dict[str, Any], continuity: str | None) -> None:
    """Add the later-turns move to an MCP agent's first recall of a conversation, within its budget."""
    try:
        text = _later_turns(continuity)
        if text is None:
            return
        budget = packet.get("budget")
        if budget is not None:
            used = budget.get("used_chars", 0)
            if used + len(text) > budget["limit_chars"]:
                raise ValueError("no room for the later-turns move")
            budget["used_chars"] = used + len(text)
        packet["later_turns"] = text
    except Exception:  # noqa: BLE001 - an optional move never fails the read
        packet.setdefault("diagnostics", []).append("later_turns_unavailable")


#: How many resolved subjects a follow-up names, how much of a title it quotes, and the longest turn it repeats in `args`.
_SUBJECTS_MAX = 3
_SUBJECT_MAX_CHARS = 60
_ARGS_TURN_MAX_CHARS = 1000


def _cut_blocks(packet: Mapping[str, Any]) -> list[str]:
    """The blocks a refresh can still fill, named as the agent reads them, that the request budget cut.

    A block is cut when its stage, or one inside it, was skipped or stopped. A cut of the task context's links alone
    leaves its leads served, and a character-allowance cut records no stage, since a refresh at the same size would
    repeat it.
    """
    from .context_task import DISCOVERY_STAGE_PREFIX

    budget = packet.get("request_budget")
    if not isinstance(budget, Mapping):
        return []
    stages = [*(budget.get("skipped") or ()), *(budget.get("truncated") or ())]
    cut = {
        "task context": any(
            stage.startswith(DISCOVERY_STAGE_PREFIX) and stage != f"{DISCOVERY_STAGE_PREFIX}_links" for stage in stages
        ),
        "positions": "working_set.positions" in stages,
        "rules in force": "working_set.standing_rules" in stages,
        "topic profiles": "working_set.profiles" in stages,
    }
    return [block for block, was_cut in cut.items() if was_cut]


def _subjects(packet: Mapping[str, Any]) -> list[str]:
    """Whole titles, each on one line, of up to three subjects the turn resolved."""
    titles = []
    for item in (packet.get("turn_slice") or {}).get("items") or ():
        # `resolved` is the packet specification's own match value for a subject the turn named unambiguously.
        if isinstance(item, Mapping) and item.get("match") == "resolved" and str(item.get("title") or "").strip():
            title = " ".join(str(item["title"]).split())
            if title not in titles:
                titles.append(title)
    return titles[:_SUBJECTS_MAX]


def _shortened(title: str, limit: int) -> str:
    return title if len(title) <= limit else title[:limit].rsplit(" ", 1)[0] + "..."


def _focus(subjects: Sequence[str]) -> list[str]:
    """The whole titles that fit, joined, within the focus bound of `conversation.focus` or a search query.

    A title is never cut here: a cut title would resolve nothing. A title that does not fit is left out.
    """
    from .working_set_conversation import FOCUS_MAX_CHARS

    kept: list[str] = []
    for title in subjects:
        if len(", ".join([*kept, title])) <= FOCUS_MAX_CHARS:
            kept.append(title)
    return kept


#: The state that names the Records query of a strongly reached collection whose rows the packet cut.
RECORDS_QUERY = "records_query"


def _records_call(cuts: Sequence[Any]) -> tuple[str, dict[str, Any]] | None:
    """The first cut collection's Records query, spelled for this surface, or None when the surface cannot call it."""
    return _offered("record_memory", cuts[0].arguments) if cuts else None


def _records_say(title: str, tool: str) -> str:
    """Run the call before saying what the collection records; a long title is shortened to keep the bound."""
    for limit in (_SUBJECT_MAX_CHARS, 40, 24):
        text = (f"This recall shows only part of {json.dumps(_shortened(title, limit), ensure_ascii=False)}. "
                f"Run {tool} with these args, page by page, before you say what it records, and answer from its rows.")
        if len(text) <= MAX_CHARS:
            return text
    return f"This recall shows only part of a collection. Run {tool} with these args before you say what it records."


def state(packet: Mapping[str, Any], *, search: bool = False, trigger: str | None = None,
          records: Sequence[Any] = ()) -> str | None:
    if (packet.get("abstention") or {}).get("reason") == activation_result.INDEX_WARMING:
        return activation_result.INDEX_WARMING
    if search:
        hits = packet.get("hits", packet.get("results", packet.get("items")))
        # A shown picture or recording leads: showing it is this page's move. A cut page keeps its
        # next page one call away through `continuation`, which its first line says exists.
        if hits and any(_viewable(hit) for hit in _shown(hits)):
            return "media_view"
        # Otherwise a cut page leads with its paging move: the rest of the answer is one call away.
        paging = ranked_paging.next_state(packet) or unit_listing.next_state(packet)
        if paging is not None:
            return paging
        offset = packet.get("offset")
        continued = isinstance(offset, int) and not isinstance(offset, bool) and offset > 0
        if not hits and continued and (
            isinstance(packet.get("more_may_match"), bool) or isinstance(packet.get("total"), int)
        ):
            return None  # a continued page past the last match: nothing was missed
        return "search_miss" if not hits else None
    # Anchor selection has no effect in maps mode; slice leads must not acquire that promise.
    if "map" not in packet:
        reason = (packet.get("abstention") or {}).get("reason")
        worded = any(
            item.get("status") == working_set_resolve.RETRIEVAL_NAMED_STATUS
            or working_set_resolve.WORDED_CONTACT_KINDS.intersection(item.get("evidence") or ())
            for item in packet.get("anchors") or () if isinstance(item, Mapping)
        )
        if reason == "ambiguous" or (reason == "unresolved" and worded):
            return "ambiguous"
    task = packet.get("task_context") or {}
    if (task.get("methods") or {}).get("reset"):
        return "method_reset"
    if _cut_blocks(packet):
        # A refresh that was cut again is not repeated: the agent searches for what it needs.
        return "refresh_cut" if trigger == "task_refresh" else "task_refresh"
    if any(item.get("review_due") for item in (packet.get("stance") or {}).get("items", ())):
        return "review_due"
    # A cut Records read outranks every state below: the rows answer the turn, and the call returns them.
    if _records_call(records) is not None:
        return RECORDS_QUERY
    from .context_task import METHOD_FIT

    if any(item.get("selection") == METHOD_FIT for item in (task.get("methods") or {}).get("items", ())):
        return "method_selected"
    catalogue = packet.get("skills") or {}
    if catalogue.get("state") in ("ready", "behind") and catalogue.get("items"):
        # The catalogue is served once per conversation; on that turn the agent checks it before reading leads.
        return "skill_check"
    if task.get("candidates") or (task.get("methods") or {}).get("items"):
        return "task_read"
    if (packet.get("turn_slice") or {}).get("state") == "empty":
        return "slice_empty"
    if "map" not in packet and (packet.get("abstention") or {}).get("reason") == "unresolved" and packet.get("related"):
        return "related"
    return None


def move(
    packet: Mapping[str, Any], *, search: bool = False, trigger: str | None = None, turn: str = "",
    records: Sequence[Any] = (),
) -> dict[str, Any] | None:
    """The move for this packet; ``records`` holds the strong Records reaches whose rows it cut (`records_digest.Cut`)."""
    selected = state(packet, search=search, trigger=trigger, records=records)
    if selected is None:
        return None
    if selected == RECORDS_QUERY:
        tool, spelled = _records_call(records)
        return {"state": selected, "say": _records_say(records[0].title, tool), "tool": tool, "args": spelled}
    return _move_for(selected, packet, turn)


def _move_for(selected: str, packet: Mapping[str, Any], turn: str) -> dict[str, Any] | None:
    command = {ranked_paging.MORE_STATE: "search_memory", ranked_paging.NARROW_STATE: "search_memory", unit_listing.CHANGED_STATE: "search_memory", activation_result.INDEX_WARMING: "search_memory", "ambiguous": "activate_context", "slice_empty": "search_memory", "related": "read_memory", "task_read": "read_memory", "skill_check": "read_memory", "task_refresh": "activate_context", "refresh_cut": "search_memory", "unfinished": "search_memory"}.get(selected)
    if command is not None and not _callable(command):
        return None
    if selected == "media_view":
        return _media_view_move(packet)
    if selected in (ranked_paging.MORE_STATE, ranked_paging.NARROW_STATE, unit_listing.CHANGED_STATE):
        return _paging_move(selected, packet)
    text = templates(
        capabilities.active_call_text("activate_context", {}),
        capabilities.active_call_text("read_memory", {}),
        capabilities.active_call_text("search_memory", {}),
    )[selected]
    if len(text) > MAX_CHARS:
        raise ValueError("next-action prose exceeds its protocol bound")
    result = {"state": selected, "say": text}
    if command is not None:
        result["tool"] = capabilities.active_spell_call(command, {})[0]
    if selected in ("task_refresh", "refresh_cut") and _on_mcp_door():
        result.update(_follow_up(packet, selected, turn))
    # The other moves require an agent choice; none has complete arguments yet.
    return result


def _on_mcp_door() -> bool:
    """Whether the caller is an MCP agent, who holds the reply's continuity itself; a hook holds its own."""
    from .governance import principal

    who = principal.current_principal()
    return who is not None and who.surface == "mcp"


def _follow_up(packet: Mapping[str, Any], selected: str, turn: str) -> dict[str, Any]:
    """The MCP door's `say` and `args` for a cut recall: what was cut, the subjects it concerned and the call that follows.

    `args` carries the subjects' whole titles. `say` quotes them, shortened until the text fits its bound, and refers
    to `args` when even short titles do not fit; the blocks named always stay.
    """
    subjects = _focus(_subjects(packet))
    focus = ", ".join(subjects)
    blocks = _cut_blocks(packet)
    activate = capabilities.active_call_text("activate_context", {})
    search = capabilities.active_call_text("search_memory", {})
    # A long turn is repeated by the agent from its own copy, never sent twice, so a refresh then carries no `args`.
    # A search needs no turn when it has subjects.
    short_turn = bool(turn.strip()) and len(turn) <= _ARGS_TURN_MAX_CHARS
    has_args = short_turn or (selected != "task_refresh" and bool(focus))
    # Quoted titles, shorter and shorter; then a pointer to `args`, only when the reply carries them; then no subject
    # text at all.
    namings = [
        ", ".join(json.dumps(_shortened(subject, limit), ensure_ascii=False) for subject in subjects)
        for limit in (_SUBJECT_MAX_CHARS, 40, 24)
    ] + (["the subjects in its args"] if has_args else []) + [""] if focus else [""]
    for named in namings:
        if selected == "task_refresh":
            text = (
                f"Recall ran out of time before it finished {' and '.join(blocks)}. Call {activate} again with the same "
                f"turn, `trigger` set to `task_refresh`{f' and `conversation.focus` naming {named}' if named else ''}; "
                "pass this reply's continuity unchanged."
            )
        else:
            text = (
                f"Recall ran out of time again. Use {search}{f' with {named} as the query' if named else ' with the turn as the query'} "
                "for what you need, and do not recall again."
            )
        if len(text) <= MAX_CHARS:
            break
    if len(text) > MAX_CHARS:
        raise ValueError("next-action prose exceeds its protocol bound")
    follow_up: dict[str, Any] = {"say": text}
    if has_args:
        if selected == "task_refresh":
            arguments: dict[str, Any] = {"turn": turn, "trigger": "task_refresh"}
            if focus:
                arguments["conversation"] = {"focus": focus}
            follow_up["args"] = capabilities.active_spell_call("activate_context", arguments)[1]
        else:
            follow_up["args"] = capabilities.active_spell_call("search_memory", {"query": focus or turn})[1]
    return follow_up


def _paging_move(selected: str, packet: Mapping[str, Any]) -> dict[str, Any]:
    """The next page of a cut ranked search, or the advice to narrow it once its deepest pool is used up.

    It names the tool but carries no `args`: the next page takes the search's own arguments, which
    the reply does not repeat, plus `more`.
    """
    call = capabilities.active_call_text("search_memory", {})
    listed = unit_listing.next_state(packet) is not None
    text = (unit_listing if listed else ranked_paging).next_say(selected, packet, call)
    if len(text) > MAX_CHARS:
        raise ValueError("next-action prose exceeds its protocol bound")
    return {"state": selected, "say": text, "tool": capabilities.active_spell_call("search_memory", {})[0]}


def _media_view_move(packet: Mapping[str, Any]) -> dict[str, Any]:
    """Show the first viewable hit, else the first picture a note hit points at: a complete one-tool call.

    `say` adds the download where it is offered.
    """
    hits = packet.get("hits", packet.get("results", packet.get("items"))) or ()
    tool, args, kind = next(found for found in map(_viewable, _shown(hits)) if found)
    if kind == "audio":
        # An agent cannot hear: the read measures the passage and returns a link a person can play.
        text = f"Call {tool} with these args to read this audio; the reply has a measurement and a link the person can play."
    else:
        more = ("to show several, pass their media_file values as paths in one call" if kind == "image"
                else "for another hit of that kind, use its media_file as the path")
        text = f"Call {tool} with these args to show this {kind}; {more}."
    download = _offered("transfer_artifact", {"operation": "download", "artifacts": ["<media_file>"]})
    if download is not None:
        text += f" To give the user the file, call {format_call(*download)}."
    if len(text) > MAX_CHARS:
        raise ValueError("next-action prose exceeds its protocol bound")
    return {"state": "media_view", "say": text, "tool": tool, "args": args}


def attach(packet: dict[str, Any], *, search: bool = False, trigger: str | None = None, turn: str = "",
           hold: bool = False) -> int:
    """Attach the move and return the characters charged for it.

    With ``hold`` (the packet strongly reaches a Records collection) the full `MAX_CHARS` is charged whatever the
    move, so the records move still fits once the block shows whether its rows were cut; `settle_records` then
    charges the final move's real length and releases the rest.
    """
    try:
        action = move(packet, search=search, trigger=trigger, turn=turn)
        charged = MAX_CHARS if hold else len(action["say"]) if action is not None else 0
        if charged:
            budget = packet.get("budget")
            if budget is not None:
                used = budget.get("used_chars", 0)
                if used + charged > budget["limit_chars"]:
                    raise ValueError("no room for the reserved next action")
                budget["used_chars"] = used + charged
        if action is not None:
            packet["next_action"] = action
        return charged if packet.get("budget") is not None else 0
    except Exception:  # noqa: BLE001 - an optional move never fails the read
        packet.setdefault("diagnostics", []).append("next_action_unavailable")
        return 0


def hold(packet: dict[str, Any], held: int) -> int:
    """Charge the full room for the move after `attach`, as ``hold`` does there, and return what is charged now.

    For a collection that a later step of the recall reached. Without room for it the attached move stays as it is.
    """
    budget = packet.get("budget")
    more = MAX_CHARS - held
    if budget is None or budget.get("used_chars", 0) + more > budget["limit_chars"]:
        return held
    budget["used_chars"] = budget.get("used_chars", 0) + more
    return MAX_CHARS


def settle_records(packet: dict[str, Any], cuts: Sequence[Any], held: int, *, trigger: str | None = None,
                   turn: str = "") -> None:
    """After the records block: swap in `records_query` when it ranks highest, and charge the final move's real length.

    ``held`` is what `attach` charged with ``hold``. Only that hold is released, so a move attached without one is
    left as it is. Never raises.
    """
    try:
        if held != MAX_CHARS:
            return
        if cuts:
            found = move(packet, trigger=trigger, turn=turn, records=cuts)
            if found is not None and found["state"] == RECORDS_QUERY:
                packet["next_action"] = found
        budget = packet.get("budget")
        if budget is not None:
            chosen = packet.get("next_action")
            budget["used_chars"] = budget.get("used_chars", 0) - held + (len(chosen["say"]) if chosen else 0)
    except Exception:  # noqa: BLE001 - an optional move never fails the read
        packet.setdefault("diagnostics", []).append("next_action_unavailable")


#: The moves that an unfinished recall does not replace.
_KEPT_WHEN_UNFINISHED = frozenset({"method_reset", "review_due", RECORDS_QUERY, "method_selected", "skill_check"})


def search_instead() -> dict[str, Any] | None:
    """The move of a recall that checked nothing before its time ran out, or None where no search is offered."""
    if not _callable("search_memory"):
        return None
    search = capabilities.active_call_text("search_memory", {})
    return {
        "state": "unfinished",
        "say": f"Use {search} with the names or key words in the message as the query before you say what memory holds.",
        "tool": capabilities.active_spell_call("search_memory", {})[0],
    }


def attach_unfinished(packet: dict[str, Any]) -> None:
    """Point a recall that did not finish and found no lead at search, in place of the move its blocks chose.

    The recall reply calls this on its final packet: a block can be cut or refused after `attach` ran. A move that
    asks for something other than leads stays, because it may not come again and `user_summary` asks for the search.
    It does not say that recall found nothing: the map or a row in the same reply can hold what the message is about.
    """
    earlier = packet.get("next_action") or {}
    if earlier.get("state") in _KEPT_WHEN_UNFINISHED:
        return
    try:
        action = _move_for("unfinished", packet, "")
        if action is None:
            return
        budget = packet.get("budget")
        if budget is not None:
            used = budget.get("used_chars", 0) + len(action["say"]) - len(earlier.get("say", ""))
            if used > budget["limit_chars"]:
                raise ValueError("no room for the move of an unfinished recall")
            packet["budget"] = {**budget, "used_chars": used}
        packet["next_action"] = action
    except Exception:  # noqa: BLE001 - an optional move never fails the read
        packet.setdefault("diagnostics", []).append("next_action_unavailable")
