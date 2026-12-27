"""What a worker that is still warming up leaves open of the leads of a recall, and what follows from them.

Such a worker cannot quote the line that holds a link (``read_door.COLD_TITLES``), or cannot choose and complete its leads
(``read_door.COLD_LEADS``). The leads share the room of the reply, so another quote leaves another room for the links and the
leads behind it, and for the parts that take what is left. None of that excuses the engine. It only says that this worker
cannot judge the pair, so the read door asks again until a worker with its titles answers.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import reply_judge

_TRUNCATED = "task_candidates_truncated"
#: What follows from the leads: the text that counts and names them, and the step that opens one.
_FOLLOW = ("user_summary", "next_action")  # nosemgrep: ep-word-set -- the reply's own field names
#: What follows as well when the leads are other pages: the goals of those pages, and the token that names their methods.
_FOLLOW_CHOICE = ("positions", "continuity")  # nosemgrep: ep-word-set -- the reply's own field names
#: What takes the room that the leads leave, and what a block of rows says when that was too little. The last one never says it.
_ROWS = ("records", "subject_records", "recurrence")  # nosemgrep: ep-word-set -- the reply's own field names
_SHORT = ("no_room", "omitted")  # nosemgrep: ep-word-set -- closed states of a records entry


def beside(packet: Mapping[str, Any], *, chosen: bool = True, rows: bool = False) -> dict[str, Any]:
    """``packet`` without its leads and without what follows from them, also from which pages they are (``chosen``). It keeps
    its ``rows`` only when told to."""
    from . import read_door, recall_fit, recall_summary

    gone = (*_FOLLOW, *(_FOLLOW_CHOICE if chosen else ()), *(() if rows else _ROWS))
    bare = {name: value for name, value in packet.items() if name not in gone}
    block = bare.pop("task_context", None)
    if not chosen and isinstance(block, Mapping):
        kept = {name: value for name, value in block.items() if name not in ("candidates", "generation")}
        if isinstance(kept.get("missing"), list):
            kept["missing"] = [entry for entry in kept["missing"] if not _truncated(entry)]
        bare["task_context"] = kept
    if isinstance(budget := bare.get("budget"), Mapping):
        bare["budget"] = {name: value for name, value in budget.items() if name not in read_door.SIZES}
    if isinstance(limits := bare.pop("limits", None), list):
        # A worker that could not choose its leads says so, too.
        said = (recall_summary._LIMIT_DID_NOT_FIT, *(() if rows else recall_fit._INCOMPLETE_ROWS), *(  # noqa: SLF001 - exact renderings
            (recall_summary._LIMIT_OUT_OF_TIME, recall_summary._LIMIT_UNAVAILABLE.partition("<")[0]) if chosen else ()))  # noqa: SLF001
        if limits := [line for line in limits if not (isinstance(line, str) and line.startswith(said))]:
            bare["limits"] = limits
    return bare


def left_open(mine: Mapping[str, Any], its: Mapping[str, Any], *, titles: bool, chosen: bool) -> tuple[dict, dict] | None:
    """The worker's recall and the engine's beside their leads, when the leads differ only in what the worker leaves open: the
    quotes and the room that they take (``titles``), or which leads there are (``chosen``). None for any other two."""
    leads = [_leads(reply) for reply in (mine, its)]
    if None in leads or leads[0] == leads[1]:
        return None
    named = [{reply_judge.entry_identity(lead): lead for lead in side} for side in leads]
    if any(None in names or len(names) != len(side) for names, side in zip(named, leads, strict=True)):
        return None
    if not chosen and list(named[0]) != list(named[1]):
        (fewer, reply), (more, _) = sorted(zip(named, (mine, its), strict=True), key=lambda side: len(side[0]))
        if [name for name in more if name in fewer] != list(fewer) or len(more) == len(fewer) or not _says_truncated(reply):
            return None
    if not all(_alike(lead, named[1][name], titles=titles, chosen=chosen) for name, lead in named[0].items() if name in named[1]):
        return None
    short = any(mine.get(name) != its.get(name) and (name == _ROWS[-1] or any(
        name not in reply or _short_of_room(reply[name]) for reply in (mine, its))) for name in _ROWS)
    if not short and [[_places(lead) for lead in side] for side in leads][0] == [_places(lead) for lead in leads[1]]:
        return None  # Only quotes differ, and they took nothing from another part. The judge counts their sizes itself.
    return beside(mine, chosen=chosen, rows=not short), beside(its, chosen=chosen, rows=not short)


def _leads(reply: Mapping[str, Any]) -> list[Any] | None:
    block = reply.get("task_context") or {}
    leads = block.get("candidates") or [] if isinstance(block, Mapping) else None
    return leads if isinstance(leads, list) else None


def _places(lead: Mapping[str, Any]) -> list[Any]:
    return [reply_judge.entry_identity(lead), lead.get("successor_ref"), *(link.get("target_ref") for link in lead.get("links") or [])]


def _truncated(entry: Any) -> bool:
    return isinstance(entry, Mapping) and entry.get("reason") == _TRUNCATED


def _says_truncated(reply: Mapping[str, Any]) -> bool:
    from . import recall_summary

    return (recall_summary._LIMIT_DID_NOT_FIT in (reply.get("limits") or ())  # noqa: SLF001 - exact rendering
            or any(map(_truncated, (reply.get("task_context") or {}).get("missing") or ())))


def _short_of_room(block: Any) -> bool:
    if isinstance(block, Mapping):
        return block.get("state") in _SHORT or any(block.get(name) for name in ("truncated", "omitted")) or any(
            map(_short_of_room, block.values()))
    return isinstance(block, list) and any(map(_short_of_room, block))


def _alike(mine: Mapping[str, Any], its: Mapping[str, Any], *, titles: bool, chosen: bool) -> bool:
    """Whether two forms of one lead say the same, but for the quotes, the links without room and, where the worker could not
    follow a replaced page, its successor."""
    apart = ("links", "links_omitted", *(("successor_ref",) if chosen else ()))
    if ({name: value for name, value in mine.items() if name not in apart}
            != {name: value for name, value in its.items() if name not in apart}):
        return False
    links = [lead.get("links") or [] for lead in (mine, its)]
    if len({len(side) + (lead.get("links_omitted") or 0) for side, lead in zip(links, (mine, its), strict=True)}) != 1:
        return False
    named = [{link.get("target_ref"): link for link in side} for side in links]
    if any(None in names or len(names) != len(side) for names, side in zip(named, links, strict=True)):
        return links[0] == links[1]
    fewer, more = sorted(named, key=len)
    return ([name for name in more if name in fewer] == list(fewer)
            and all(_quotes(link, named[1][name], titles) for name, link in named[0].items() if name in named[1]))


def _quotes(mine: Mapping[str, Any], its: Mapping[str, Any], titles: bool) -> bool:
    """Whether two links are the same, or differ in the line that only the engine could quote behind the same words."""
    from .working_set import _CONNECTION_WHY_SEPARATOR, CONNECTION_WHY_MAX_CHARS

    if mine == its:
        return True
    words, shown = mine.get("why"), its.get("why")
    return (titles and {**mine, "why": shown} == its and isinstance(words, str) and isinstance(shown, str)
            and shown.startswith(words.partition(_CONNECTION_WHY_SEPARATOR)[0] + _CONNECTION_WHY_SEPARATOR)
            and len(shown) <= CONNECTION_WHY_MAX_CHARS)
