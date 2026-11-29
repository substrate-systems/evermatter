"""The plain recall reply: `user_summary`, `limits` and the MCP compact projection.

`attach` composes `user_summary` and `limits` from the packet's closed states at
the point where the packet is final, on every door. The copy below is product
copy: it never reads turn text, and each sentence fills only counts, titles and
names the packet itself lists.

`project` is the MCP seam's split of that same packet into `compact` (the
default) and `full`. Compact keeps one closed list of keys; everything else a
full reply carries under `diagnostics`. A block that is empty, unavailable or
unchanged leaves the compact reply; `limits` or `user_summary` say what that
means for the agent.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# --------------------------------------------------------------------------- #
# Product copy (design decision 3). Never add sentences; never read turn text.
# --------------------------------------------------------------------------- #

_SUMMARY_LEADS = (
    "Memory found <n> leads for this message, including <titles>. "
    "Open one with read_page before relying on it."
)
_SUMMARY_LEAD_ONE = (
    "Memory found one lead for this message: <titles>. "
    "Open it with read_page before relying on it."
)
_SUMMARY_NONE = "Nothing in the part of memory that was searched matches this message."
_SUMMARY_NONE_INCOMPLETE = "Memory could not search everything; see limits."
_SUMMARY_HELD = "What you hold from your earlier recall in this conversation still applies."

_ABSTAINED = {
    "empty_turn": "Memory did not search: the message was empty.",
    "ambiguous": "Memory did not search yet: the message could mean more than one subject, and next_action lists the choices.",
    "unresolved": "Memory did not search: it could not tell which stored subject this message is about.",
    "index_warming": "Memory did not search: it is still starting up; try again in about <seconds> seconds.",
    "index_warming_no_eta": "Memory did not search: it is still starting up; try again shortly.",
    "unavailable": "Memory did not search: it could not be read right now.",
    "disabled": "Memory did not search: recall is turned off for this memory.",
    "withheld": "Memory did not search: this connection is not allowed to see that material.",
    "other": "Memory did not search this time.",
}

_LIMIT_OUT_OF_TIME = "Memory ran out of time, so part of it was not searched."
_LIMIT_DID_NOT_FIT = "More leads matched than this reply could hold; ask again with a larger max_chars, or use search_memory."
_LIMIT_UNAVAILABLE = "Part of memory could not be read this time (<blocks>)."
_LIMIT_STALE = "Recent changes may not be searchable yet."
_LIMIT_COLLECTIONS_REACHED = "Records were not searched. <names> may hold rows for this; read them with query_records before relying on this answer."
_LIMIT_INCOMPLETE_RECORDS = "Recall never reads Records rows, and this recall was incomplete: check query_records before saying what the person has, bought or planned."
_LIMIT_COLLECTIONS_UNAVAILABLE = "The list of Records collections could not be loaded; query_records lists them."

_LIMIT_CAP = 4

#: The blocks `limits` names in words, never by key.
_BLOCK_NAMES = {
    "skills": "the Records list",
    "positions": "recorded positions",
    "domain_profiles": "topic profiles",
    "task_context": "the leads for this message",
    "turn_slice": "the leads for this message",
    "stance": "standing preferences",
    "map": "the map of topics",
}

#: The words for the store-owned pages `generation.collection_store` reports withheld.
_COLLECTION_STORE_PAGES = "pages kept in Records"

#: Missing-entry reasons that say more material matched than the reply could hold
#: (`budget` is the character or pointer ceiling, not the clock).
_FIT_REASONS = frozenset({"budget", "lane_truncated"})
_LANE_TRUNCATED = "lane_truncated"
_LANE_FAILED = "lane_failed"
_UNAVAILABLE = "unavailable"
_UNCHANGED = "unchanged"
_COLLECTION_KIND = "collection"


# --------------------------------------------------------------------------- #
# The compact projection's closed classification (design decision 3).
# --------------------------------------------------------------------------- #

#: Top-level keys a compact reply keeps. Every other top-level key a full
#: reply carries under `diagnostics`; the classification test fails on a
#: packet key that names neither list.
TOP_LEVEL_KEEP = frozenset(
    {
        "user_summary",
        "limits",
        "next_action",
        "positions",
        "stance",
        "task_context",
        "turn_slice",
        "map",
        "skills",
        "domain_profiles",
        "relevant_due_refs",
        "continuity",
        "served_context_id",
        "capture_policy",
        "episode_due",
        "abstained",
        "later_turns",
        "ambiguity",
        "anchors",
        "related",
    }
)

#: Known top-level keys a full reply carries under `diagnostics`.
TOP_LEVEL_DIAGNOSTICS = frozenset(
    {
        "abstention",
        "budget",
        "current_state",
        "diagnostics",
        "generation",
        "initiator",
        "intent_resolution",
        "missing",
        "pointers",
        "recent_context",
        "request_budget",
        "roles",
        "served_context_evidence",
        "timings",
        "trigger",
        "units",
        "upkeep",
        "vocabulary_delta",
    }
)

#: Block-level keys kept per block; every other field a full reply carries
#: under `diagnostics.blocks.<name>.fields`.
BLOCK_KEEP: Mapping[str, frozenset[str]] = {
    "positions": frozenset({"about", "items"}),
    "stance": frozenset({"items"}),
    "task_context": frozenset({"candidates", "methods"}),
    "turn_slice": frozenset({"description", "items"}),
    "map": frozenset({"description", "items"}),
    "skills": frozenset({"advice", "names_advice", "names", "items", "turn_items"}),
    "domain_profiles": frozenset({"profiles", "items"}),
}

#: Item-list keys inside a kept block whose items the projection reduces.
_BLOCK_ITEM_LISTS: Mapping[str, tuple[str, ...]] = {
    "positions": ("items",),
    "stance": ("items",),
    "task_context": ("candidates",),
    "turn_slice": ("items",),
    "map": ("items",),
    "skills": ("items", "turn_items"),
    "domain_profiles": ("profiles", "items"),
}

#: Item keys kept everywhere (the content: title, ref or read ref, description
#: or text, and date). `task_context.methods` items also keep `approval` and
#: their prose `contract` line; `relevant_due_refs` items keep `id` and
#: `category`.
ITEM_KEEP = frozenset(
    {
        "title",
        "name",
        "ref",
        "read_ref",
        "description",
        "summary",
        "text",
        "date",
        "updated",
        "as_of",
        "kind",
        "label",
        "lines",
        "state",
        "domain",
    }
)

METHOD_ITEM_KEEP = ITEM_KEEP | frozenset({"approval", "contract"})
DUE_ITEM_KEEP = frozenset({"id", "category"})

#: Kept top-level keys that carry a flat list of items, reduced to ITEM_KEEP in
#: compact (`relevant_due_refs` keeps its own DUE_ITEM_KEEP instead). These are
#: the refs `next_action` points at: the ambiguous anchor choices, the anchor
#: candidates and the related pages.
_TOP_LEVEL_ITEM_LISTS = frozenset({"ambiguity", "anchors", "related"})

#: Known item keys a full reply carries under `diagnostics.blocks.<name>.items`.
ITEM_DIAGNOSTICS = frozenset(
    {
        "anchor",
        "anchor_kind",
        "applicability",
        "carrier",
        "cited_by_state",
        "description_origin",
        "due_since",
        "evidence",
        "fingerprint",
        "generation",
        "lifecycle",
        "lifecycle_class",
        "links",
        "match",
        "origins",
        "path",
        "provenance",
        "reason",
        "role",
        "selection",
        "source_ref",
        "source_version",
        "status",
        "why",
    }
)


def _join_names(titles: list[str]) -> str:
    if len(titles) == 1:
        return titles[0]
    return ", ".join(titles[:-1]) + " and " + titles[-1]


def _title(item: Any) -> str:
    if isinstance(item, Mapping):
        return str(item.get("title") or item.get("name") or item.get("ref") or "")
    return str(item or "")


def _items(block: Any, *keys: str) -> list[Mapping[str, Any]]:
    if not isinstance(block, Mapping):
        return []
    out = []
    for key in keys or ("items",):
        value = block.get(key)
        if isinstance(value, list):
            out.extend(item for item in value if isinstance(item, Mapping))
    return out


def _leads(packet: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The leads a summary counts: task-context candidates, turn-slice items and position items."""
    leads = _items(packet.get("task_context"), "candidates")
    leads += _items(packet.get("turn_slice"))
    leads += _items(packet.get("positions"))
    return leads


def _missing_entries(packet: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    entries = [e for e in packet.get("missing") or [] if isinstance(e, Mapping)]
    for block in packet.values():
        if isinstance(block, Mapping):
            entries.extend(e for e in block.get("missing") or [] if isinstance(e, Mapping))
    return entries


def _collection_names(packet: Mapping[str, Any]) -> list[str]:
    """Titles of the collections among this turn's items, at most three."""
    names = []
    for item in _items(packet.get("skills"), "turn_items") + _items(packet.get("turn_slice")):
        if item.get("kind") == _COLLECTION_KIND:
            name = _title(item)
            if name and name not in names:
                names.append(name)
    return names[:3]


def _collections_listed(packet: Mapping[str, Any]) -> bool:
    """The packet lists collections among its skills items or names."""
    skills = packet.get("skills")
    if not isinstance(skills, Mapping):
        return False
    if any(item.get("kind") == _COLLECTION_KIND for item in _items(skills, "items", "turn_items")):
        return True
    names = skills.get("names")
    return isinstance(names, Mapping) and bool(names.get(_COLLECTION_KIND))


def _limits(packet: Mapping[str, Any]) -> list[str]:
    entries = _missing_entries(packet)
    reasons = {str(e.get("reason") or "") for e in entries}

    fired = dict.fromkeys(
        ("out_of_time", "did_not_fit", "unavailable", "collections_unavailable", "stale", "collections_reached", "incomplete_records"),
        False,
    )
    fired["out_of_time"] = isinstance(packet.get("request_budget"), Mapping)
    fired["did_not_fit"] = not fired["out_of_time"] and bool(reasons & _FIT_REASONS)

    unavailable_words = []
    for name in _BLOCK_NAMES:
        block = packet.get(name)
        if not isinstance(block, Mapping):
            continue
        state = block.get("state") or block.get("reason")
        if state == _UNAVAILABLE:
            unavailable_words.append(_BLOCK_NAMES[name])
    # task_context and turn_slice share the same words; say them once.
    unavailable_words = list(dict.fromkeys(unavailable_words))
    # The skills block is reported by collections_unavailable instead.
    fired["collections_unavailable"] = "the Records list" in unavailable_words
    unavailable_words = [words for words in unavailable_words if words != "the Records list"]
    generation = packet.get("generation")
    if isinstance(generation, Mapping) and generation.get("collection_store") == _UNAVAILABLE:
        unavailable_words.append(_COLLECTION_STORE_PAGES)
    fired["unavailable"] = bool(unavailable_words) or _LANE_FAILED in reasons

    map_block = packet.get("map")
    fired["stale"] = bool(
        (isinstance(generation, Mapping) and generation.get("index_stale"))
        or (isinstance(map_block, Mapping) and map_block.get("stale"))
    )

    reached = _collection_names(packet)
    fired["collections_reached"] = bool(reached)
    fired["incomplete_records"] = (
        any(fired[cause] for cause in ("out_of_time", "did_not_fit", "unavailable", "collections_unavailable", "stale"))
        and _collections_listed(packet)
        and not fired["collections_reached"]
    )

    sentences = {
        "out_of_time": _LIMIT_OUT_OF_TIME,
        "did_not_fit": _LIMIT_DID_NOT_FIT,
        "unavailable": (
            _LIMIT_UNAVAILABLE.replace("<blocks>", _join_names(unavailable_words))
            if unavailable_words
            else _LIMIT_UNAVAILABLE.replace(" (<blocks>)", "")
        ),
        "collections_unavailable": _LIMIT_COLLECTIONS_UNAVAILABLE,
        "stale": _LIMIT_STALE,
        "collections_reached": (
            _LIMIT_COLLECTIONS_REACHED.replace("<names>", _join_names(reached)) if reached else ""
        ),
        "incomplete_records": _LIMIT_INCOMPLETE_RECORDS,
    }
    # Order and cap: keep at most four, dropping from the end except that a
    # records sentence is always kept when it fired.
    record_causes = ("collections_unavailable", "collections_reached", "incomplete_records")
    kept = [cause for cause in fired if fired[cause]][:_LIMIT_CAP]
    for cause in (c for c in fired if fired[c] and c in record_causes and c not in kept):
        for index in range(len(kept) - 1, -1, -1):
            if kept[index] not in record_causes:
                kept.pop(index)
                break
        else:
            break
        kept.append(cause)
    return [sentences[cause] for cause in kept]


def _user_summary(packet: Mapping[str, Any], limits: list[str], *, empty_turn: bool) -> str:
    abstention = packet.get("abstention")
    if packet.get("abstained") or isinstance(abstention, Mapping):
        reason = str((abstention or {}).get("reason") or "")
        if reason == "index_warming":
            diagnostics = abstention.get("diagnostics") if isinstance(abstention, Mapping) else None
            seconds = diagnostics.get("seconds") if isinstance(diagnostics, Mapping) else None
            if isinstance(seconds, int | float):
                return _ABSTAINED["index_warming"].replace("<seconds>", str(round(seconds)))
            return _ABSTAINED["index_warming_no_eta"]
        if reason == "unresolved" and empty_turn:
            return _ABSTAINED["empty_turn"]
        return _ABSTAINED.get(reason, _ABSTAINED["other"])

    leads = _leads(packet)
    if leads:
        titles = [_title(item) for item in leads if _title(item)][:3]
        if len(leads) == 1:
            return _SUMMARY_LEAD_ONE.replace("<titles>", _join_names(titles or [""]))
        return _SUMMARY_LEADS.replace("<n>", str(len(leads))).replace("<titles>", _join_names(titles))

    if _any_unchanged(packet):
        return _SUMMARY_HELD

    summary = _SUMMARY_NONE
    if limits:
        summary += " " + _SUMMARY_NONE_INCOMPLETE
    return summary


def _block_unchanged(block: Any) -> bool:
    return isinstance(block, Mapping) and (
        block.get("unchanged") is True or block.get("state") == _UNCHANGED
    )


def _any_unchanged(packet: Mapping[str, Any]) -> bool:
    return any(_block_unchanged(packet.get(name)) for name in _BLOCK_NAMES)


def attach(packet: dict[str, Any], *, empty_turn: bool = False) -> None:
    """Set `user_summary` and `limits` on the final packet, on every door."""
    limits = _limits(packet)
    packet["user_summary"] = _user_summary(packet, limits, empty_turn=empty_turn)
    if limits:
        packet["limits"] = limits


# --------------------------------------------------------------------------- #
# The MCP compact projection
# --------------------------------------------------------------------------- #


def _reduce_item(item: Any, keep: frozenset[str]) -> Any:
    if not isinstance(item, Mapping):
        return item
    return {key: value for key, value in item.items() if key in keep}


def _dropped_item_fields(item: Any, keep: frozenset[str]) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        return {}
    return {key: value for key, value in item.items() if key not in keep}


def _reduce_list(block: Mapping[str, Any], key: str, keep: frozenset[str]) -> Any:
    value = block.get(key)
    if not isinstance(value, list):
        return value
    return [_reduce_item(item, keep) for item in value]


def _compact_block(name: str, block: Any) -> dict[str, Any] | None:
    """The kept face of a served block, or None for an empty, unavailable or unchanged one."""
    if not isinstance(block, Mapping):
        return block if block else None
    state = block.get("state") or block.get("reason")
    if state in {"empty", _UNAVAILABLE, _UNCHANGED} or block.get("unchanged") is True:
        return None
    kept = BLOCK_KEEP[name]
    out = {key: value for key, value in block.items() if key in kept}
    for key in _BLOCK_ITEM_LISTS.get(name, ()):
        if key in out:
            out[key] = _reduce_list(block, key, ITEM_KEEP)
    if name == "task_context":
        methods = block.get("methods")
        if isinstance(methods, Mapping):
            out["methods"] = {
                "items": [_reduce_item(item, METHOD_ITEM_KEEP) for item in methods.get("items") or []]
            }
    return out


def _block_diagnostics(name: str, block: Any) -> dict[str, Any] | None:
    """The fields and per-item fields a full reply holds for one block."""
    if not isinstance(block, Mapping):
        return {"fields": {"value": block}} if block is not None else None
    kept = BLOCK_KEEP[name]
    fields = {key: value for key, value in block.items() if key not in kept}
    items: dict[str, Any] = {}
    for key in _BLOCK_ITEM_LISTS.get(name, ()):
        value = block.get(key)
        if not isinstance(value, list):
            continue
        dropped = [_dropped_item_fields(item, ITEM_KEEP) for item in value]
        if any(dropped):
            items[key] = dropped
    if name == "task_context":
        methods = block.get("methods") or {}
        if isinstance(methods, Mapping):
            method_fields = {k: v for k, v in methods.items() if k != "items"}
            dropped = [_dropped_item_fields(item, METHOD_ITEM_KEEP) for item in methods.get("items") or []]
            if method_fields or any(dropped):
                items["methods"] = {"fields": method_fields, "items": dropped}
    if not fields and not items:
        return None
    return {**({"fields": fields} if fields else {}), **({"items": items} if items else {})}


def project(packet: dict[str, Any], detail: str = "compact") -> dict[str, Any]:
    """The MCP reply: `compact` (default) or `full` for `response_detail="full"`."""
    compact: dict[str, Any] = {}
    dropped_blocks: dict[str, Any] = {}
    for key, value in packet.items():
        if key == "diagnostics":
            continue
        if key == "relevant_due_refs" and isinstance(value, list):
            compact[key] = [_reduce_item(item, DUE_ITEM_KEEP) for item in value]
            continue
        if key in _TOP_LEVEL_ITEM_LISTS and isinstance(value, list):
            compact[key] = [_reduce_item(item, ITEM_KEEP) for item in value]
            continue
        if key in BLOCK_KEEP:
            reduced = _compact_block(key, value)
            if reduced is not None:
                compact[key] = reduced
            elif detail == "full":
                # A dropped block's whole body is its diagnostics entry: `expand` restores it whole.
                # A Mapping carries its fields; a scalar or None round-trips under "value".
                dropped_blocks[key] = (
                    {"fields": dict(value)} if isinstance(value, Mapping) else {"fields": {"value": value}}
                )
            continue
        if key in TOP_LEVEL_KEEP:
            compact[key] = value

    # `methods.reset` becomes the first next_action sentence.
    task_block = packet.get("task_context")
    methods = task_block.get("methods") if isinstance(task_block, Mapping) else None
    if isinstance(methods, Mapping) and methods.get("reset"):
        advice = str(methods.get("advice") or "Discard the skills, collections and approaches you hold.")
        action = dict(compact.get("next_action") or {})
        say = str(action.get("say") or "")
        action["say"] = advice + (" " + say if say else "")
        compact["next_action"] = action

    if detail != "full":
        return compact

    diagnostics: dict[str, Any] = {}
    for key, value in packet.items():
        if key == "diagnostics":
            continue
        if key in BLOCK_KEEP:
            if key in dropped_blocks:
                continue
            block_diag = _block_diagnostics(key, value)
            if block_diag is not None:
                dropped_blocks[key] = block_diag
            continue
        if key not in TOP_LEVEL_KEEP:
            diagnostics[key] = value
        elif key == "relevant_due_refs" and isinstance(value, list):
            dropped = [_dropped_item_fields(item, DUE_ITEM_KEEP) for item in value]
            if any(dropped):
                dropped_blocks[key] = {"items": {"items": dropped}}
        elif key in _TOP_LEVEL_ITEM_LISTS and isinstance(value, list):
            dropped = [_dropped_item_fields(item, ITEM_KEEP) for item in value]
            if any(dropped):
                dropped_blocks[key] = {"items": {"items": dropped}}
    if dropped_blocks:
        diagnostics["blocks"] = dropped_blocks
    notes = packet.get("diagnostics")
    if notes:
        diagnostics["notes"] = notes
    compact["diagnostics"] = diagnostics
    return compact


def expand(reply: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a `full` reply's `diagnostics` back into the packet it projected.

    Tooling that asked for `response_detail="full"` and needs the packet the
    leaf assembled — a dropped block, an item's `source_version` — calls this
    instead of reading diagnostics paths by hand.
    """
    packet = {key: value for key, value in reply.items() if key != "diagnostics"}
    diagnostics = reply.get("diagnostics")
    if not isinstance(diagnostics, Mapping):
        return packet
    for key, value in diagnostics.items():
        if key not in ("blocks", "notes"):
            packet[key] = value
    if diagnostics.get("notes") is not None:
        packet["diagnostics"] = diagnostics["notes"]
    for name, block_diag in (diagnostics.get("blocks") or {}).items():
        if not isinstance(block_diag, Mapping):
            continue
        fields = block_diag.get("fields") or {}
        if name not in packet:
            # A dropped scalar or None block is stored whole under "value"; anything else is its field dict.
            packet[name] = fields["value"] if set(fields) == {"value"} else dict(fields)
            continue
        if not isinstance(packet[name], Mapping):
            # A kept list block (relevant_due_refs): merge per-item fields back.
            dropped = (block_diag.get("items") or {}).get("items")
            if isinstance(packet[name], list) and isinstance(dropped, list):
                packet[name] = [
                    {**item, **extra} for item, extra in zip(packet[name], dropped, strict=False)
                ]
            continue
        merged = {**packet[name], **fields}
        for list_name, dropped in (block_diag.get("items") or {}).items():
            if list_name == "methods" and isinstance(dropped, Mapping):
                methods = {**(merged.get("methods") or {}), **(dropped.get("fields") or {})}
                items = methods.get("items")
                per_item = dropped.get("items") or []
                if isinstance(items, list):
                    methods["items"] = [
                        {**item, **extra} for item, extra in zip(items, per_item, strict=False)
                    ]
                merged["methods"] = methods
                continue
            items = merged.get(list_name)
            if isinstance(items, list) and isinstance(dropped, list):
                merged[list_name] = [
                    {**item, **extra} for item, extra in zip(items, dropped, strict=False)
                ]
        packet[name] = merged
    return packet
