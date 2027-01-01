"""The plain recall reply: `user_summary`, `limits` and the MCP compact projection.

`attach` composes `user_summary` and `limits` from the packet's closed states at
the point where the packet is final, on every door. The copy below is product
copy: it never reads turn text, and each sentence fills only counts, titles and
names the packet itself lists.

`project` is the MCP seam's split of that same packet into `compact` (the
default) and `full`. Compact keeps one closed list of keys; everything else a
full reply carries under `diagnostics`. A block that is empty, unavailable or
unchanged leaves the compact reply, except the rules in force, which stay in
every state; `limits` or `user_summary` say what that means for the agent.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import capabilities, domain_profiles
from .vocabulary_delta import STAGE as VOCABULARY_NOTICE_STAGE

# --------------------------------------------------------------------------- #
# Product copy (design decision 3). Never add sentences; never read turn text.
# It names the tools that an agent holds; `spelled` gives a REST or CLI caller the calls of its own door.
# --------------------------------------------------------------------------- #

_SUMMARY_LEADS = "Memory found <n> leads for this message, including <titles>."
_SUMMARY_LEAD_ONE = "Memory found one lead for this message: <titles>."
_SUMMARY_OPEN_IT = " Open it with read_page before relying on it."
_SUMMARY_OPEN_ONE = " Open one with read_page before relying on it."
_SUMMARY_WEAK_NAME = "A title may match in Records. Check it with query_records."
_SUMMARY_ROWS = "Memory found rows in <titles> that hold words of this message. They were not checked for relevance."
_SUMMARY_RECORDS_WITHOUT_ROOM = "Memory reached Records for this message, but this reply has no room for them. Use query_records."
_SUMMARY_ROWS_UNREAD = "Memory found rows in <titles> that hold words of this message, but this reply does not show them. Run the call in their entry."
_SUMMARY_WORDS_UNSHOWN = "Records hold <words> in rows that this reply does not show. Use query_records on every list that may hold them; limits says how."
_SUMMARY_NONE = "Nothing in the part of memory that was searched matches this message."
_SUMMARY_UNFINISHED = "Memory did not finish searching, so it cannot say whether it holds this; see limits. Call search_memory with the names or key words in the message before you answer."
_SUMMARY_INCOMPLETE = "Memory could not search everything; see limits."
_SUMMARY_HELD = "What you hold from your earlier recall in this conversation still applies."

_ABSTAINED = {
    "empty_turn": "Memory did not search: the message was empty.",
    "ambiguous": "Memory did not search yet: the message could mean more than one subject, and next_action lists the choices.",
    "unresolved": "Memory did not search: it could not tell which stored subject this message is about.",
    "out_of_time": "Memory did not search: it ran out of time.",
    "index_warming": "Memory did not search: it is still starting up; try again shortly.",
    "unavailable": "Memory did not search: it could not be read right now.",
    "disabled": "Memory did not search: recall is turned off for this memory.",
    "withheld": "Memory did not search: this connection is not allowed to see that material.",
    "other": "Memory did not search this time.",
}

_LIMIT_OUT_OF_TIME = "Memory ran out of time, so part of it was not searched."
#: The links of a lead that this process has not loaded yet. Nothing of the search is short, and no read failed.
_LIMIT_LINKS_LOADING = "Links between notes are still loading."
#: A message longer than one recall can read by meaning (`turn_pieces`).
_LIMIT_TURN_PARTLY_READ = "Of this long message, only the <part> were read by meaning. The rest was matched by its words only: for something there, recall again with that part as the turn."
_LIMIT_DID_NOT_FIT = "More leads matched than this reply could hold; ask again with a larger max_chars, or use search_memory."
_LIMIT_UNAVAILABLE = "Part of memory could not be read this time (<blocks>)."
_LIMIT_PROFILES_UNREAD = "This message's own topics were not checked for goals; only the goals of the project you are working in were looked up."
_LIMIT_STALE = "Recent changes may be missing, or shown as they were before."
_LIMIT_COLLECTIONS_REACHED = "Records were not searched. <names> may hold rows for this; read them with query_records before relying on this answer."
_LIMIT_PLANNING_REACHED = "Planning items were not read for <names>."
_LIMIT_PLANNING_ROUTE = " Use <tool> if the answer depends on current plans."
_LIMIT_PLANNING_AGENDA = (
    "The agenda shows only the dated and waiting items of <names>, and up to three agreed follow-ups with no date."
)
_LIMIT_INCOMPLETE_RECORDS = "Recall serves only the newest rows of the Records collections it reaches, and this recall was incomplete: check query_records before saying what the person has, bought or planned."
#: For a caller whose words recall also looks up inside rows, so that not only the newest are served.
_LIMIT_INCOMPLETE_RECORDS_WORDS = _LIMIT_INCOMPLETE_RECORDS.replace("only the newest rows", "only some rows")
_LIMIT_NAMES_UNCHECKED = "Names in Records were not checked in full. Use query_records with the title to check."
_LIMIT_WORDS_UNCHECKED = "Words inside some Records were not checked: use query_records before saying that something is not recorded."
#: What the last limit adds when the lookup of words ran and the cap leaves out a limit on what was not looked up.
_ALSO_WORDS_UNCHECKED = " Words inside some Records were not checked."
_ALSO_UNCHECKED = " `limits` has no room for everything that was not checked."
_LIMIT_WORDS_UNSHOWN = "Records hold <words> in rows that this reply does not show: before saying that something is not recorded, use query_records on every list that may hold it, with filters on a text field (op icontains, value the word or its start)."
_LIMIT_INCOMPLETE_BEYOND_RECORDS = "This reply holds every row of <names>. The rest of this recall was incomplete: check query_records before saying what the person has, bought or planned beyond those rows."
_LIMIT_COLLECTIONS_UNAVAILABLE = "The list of Records collections could not be loaded; query_records lists them."
_LIMIT_RULES_OFF = "Rules in force were not checked: that check is turned off on this server."

_LIMIT_CAP = 4


def spelled(sentence: str) -> str:
    """A sentence of the copy above, with each call as the surface that serves this recall spells it.

    Spell the sentence before a title or a name goes into it: those are the owner's words, and stay as they are.
    """
    if capabilities.current_tool_shape() == "public":
        return sentence
    listing = capabilities.active_named_call("record_memory", {"action": "inspect"})
    return (
        sentence.replace("query_records lists them", f"{listing} lists them")
        .replace("query_records", capabilities.active_named_call("record_memory", {"action": "query"}))
        .replace("read_page", capabilities.active_named_call("read_memory", {}))
    )

#: The blocks `limits` names in words, never by key.
_BLOCK_NAMES = {
    "skills": "the Records list",
    "positions": "recorded positions",
    "standing_rules": "rules in force",
    "domain_profiles": "topic profiles",
    "domain_registers": "topic vocabulary",
    "task_context": "the leads for this message",
    "turn_slice": "the leads for this message",
    "stance": "standing preferences",
    "map": "the map of topics",
}

#: The words for the store-owned pages `generation.collection_store` reports withheld.
_COLLECTION_STORE_PAGES = "pages kept in Records"
_UNCLEARED_FILES = "some files, until a check that runs after each restart has cleared them"

#: Missing-entry reasons that say more material matched than the reply could hold. On a served
#: packet `budget` is the character or pointer ceiling; on an abstained packet it is the request
#: clock refusing the retrieval carry, and `lane_truncated` capped the listed choices, so neither
#: fires `did_not_fit`.
_FIT_REASONS = frozenset({"budget", "lane_truncated"})
_LANE_TRUNCATED = "lane_truncated"
_LANE_FAILED = "lane_failed"
_UNAVAILABLE = "unavailable"
#: The standing-rules reasons that mean an operator turned the check off: the slice, or the block's own budget at 0.
_RULES_OFF = frozenset({"slice_off", "disabled"})  # nosemgrep: ep-word-set -- closed reasons the block declares.
#: The gaps of one call. A later call may not have them, so the runtime keeps no packet with one either.
_GAPS_OF_ONE_CALL = frozenset({  # nosemgrep: ep-word-set -- closed reasons the packet declares.
    _LANE_FAILED, "task_lookup_unavailable", "task_lookup_budget", "links_loading"})
#: The states of the text encoder that end by themselves.
_ENCODER_LATE = frozenset({"warming", "busy"})  # nosemgrep: ep-word-set -- closed states the packet declares.
#: The entry states of the `records` block (`records_rows`) that carry rows.
_SERVED_STATES = frozenset({"ready", "partial"})  # nosemgrep: ep-word-set -- closed states the records block declares.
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
        # The rules in force on the turn's leads, in every state: "no rule" and "could not check" differ.
        "standing_rules",
        # A resolved task can still leave the person's request ambiguous.
        "intent_resolution",
        # The owner's dated agenda, which follows `positions`: its counts, rows and what it could not check.
        "agenda",
        "stance",
        "task_context",
        "turn_slice",
        "map",
        "skills",
        "domain_profiles",
        "domain_registers",
        "relevant_due_refs",
        "owner_page",
        "continuity",
        "served_context_id",
        "capture_policy",
        # The subjects the owner has quieted: it outranks `capture_policy`, so it must reach the agent beside it.
        "capture_scopes",
        "episode_due",
        "abstained",
        "abstention",
        "later_turns",
        "notice",
        "learning",
        "ambiguity",
        "anchors",
        "related",
        "vocabulary_delta",
        # The caller's own saves: what the agent must check before it tells the user a save landed.
        "pending_write_refs",
        "unsettled_writes",
        # The records blocks: a collection's sums and its newest rows, which the agent states as they stand.
        "subject_records",
        "records",
    }
)

#: Block-level keys kept per block; every other field a full reply carries
#: under `diagnostics.blocks.<name>.fields`.
BLOCK_KEEP: Mapping[str, frozenset[str]] = {
    "positions": frozenset({"about", "items"}),
    "standing_rules": frozenset({"about", "state", "reason", "supersession", "items", "overflow_refs", "omitted"}),
    "stance": frozenset({"items", "unchecked"}),
    "task_context": frozenset({"candidates", "methods"}),
    "turn_slice": frozenset({"description", "items"}),
    "map": frozenset({"description", "items"}),
    "skills": frozenset({"advice", "names_advice", "names", "items", "turn_items", "note"}),
    # A served line's `categories` stay on it, inside the kept `lines`; their meanings and the count left out stay too.
    # `omitted` names each profile a cap or the budget cut, so a cut is never silent in the compact reply.
    "domain_profiles": frozenset({
        "about", "profiles", "items", "category_definitions", "definitions_omitted", "omitted", "note", "unchecked",
        "others",
    }),
    "domain_registers": frozenset({"registers", "omitted"}),
}

#: Item-list keys inside a kept block whose items the projection reduces.
_BLOCK_ITEM_LISTS: Mapping[str, tuple[str, ...]] = {
    "positions": ("items",),
    "standing_rules": ("items",),
    "stance": ("items",),
    "task_context": ("candidates",),
    "turn_slice": ("items",),
    "map": ("items",),
    "skills": ("items", "turn_items"),
    "domain_profiles": ("profiles", "items"),
    "domain_registers": ("registers",),
}

#: Item keys kept everywhere (the content: title, ref or read ref, description
#: or text, and date). `task_context.methods` items also keep `approval`,
#: their prose `contract` line and a skill's `skill` block; `relevant_due_refs` items keep `id` and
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
        "collection_profile",
        "collection_read_tool",
        "label",
        "lines",
        "state",
        "domain",
        # The projects a profile came from: `domain_profiles.profiles[].subjects`.
        "subjects",
        # A domain register's tied keys and the count it left out.
        "keys",
        "keys_omitted",
        # A cited recording's timed lines, which the lead's own text leaves out.
        "recording_passage",
    }
)

METHOD_ITEM_KEEP = ITEM_KEEP | frozenset({"approval", "contract", "skill"})
#: Item keys a block keeps beyond ITEM_KEEP: a rule's page, whether it shares the turn's words, and the rule it replaced.
_BLOCK_ITEM_KEEP: Mapping[str, frozenset[str]] = {
    # The next step can say that the check date of a served line has passed.
    "stance": ITEM_KEEP | frozenset({"review_due"}),
    "standing_rules": ITEM_KEEP | frozenset({"page_ref", "shares_turn_terms", "replaced"}),
    # The route that put a profile in the block, with its floor and, for a caller who sees every line, its score.
    "domain_profiles": ITEM_KEEP | frozenset({"basis"}),
}
#: The blocks whose every state the compact reply keeps, so a client tells "none" from "could not check".
_EVERY_STATE = frozenset({"standing_rules"})
#: A task lead also keeps the connections the allowance already charged it with (`context_task.item_line`), so an
#: agent reading the compact reply sees a fact another page records about the lead, and the count it left out. A lead
#: whose page is no longer current keeps that mark and the page that replaced it (`context_task.replacement_marks`).
CANDIDATE_ITEM_KEEP = ITEM_KEEP | frozenset({"links", "links_omitted", "links_truncated", "current", "successor_ref"})
#: The fields of a kept link: what the hook's own line shows (title, read handle, reason) and the ended-relation mark.
LINK_KEEP = frozenset({"title", "target_ref", "why", "history"})
DUE_ITEM_KEEP = frozenset({"id", "category", "ref", "fingerprint", "due_since", "anchor"})

#: Kept top-level keys that carry a flat list of items, reduced to ITEM_KEEP in
#: compact (`relevant_due_refs` keeps its own DUE_ITEM_KEEP instead). These are
#: the refs `next_action` points at: the ambiguous anchor choices, the anchor
#: candidates and the related pages.
_TOP_LEVEL_ITEM_LISTS = frozenset({"ambiguity", "anchors", "related"})  # nosemgrep: ep-word-set -- closed packet keys of the recall protocol.

#: The diagnostics key a dropped non-Mapping block is stored under, where a real
#: block's field dict can never reach.
_SCALAR_BLOCK = "scalar"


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


def found_leads(packet: Mapping[str, Any]) -> bool:
    """Whether the packet holds a lead for this message, or a block that the reply says is unchanged."""
    return bool(_leads(packet)) or _any_unchanged(packet)


def _found_rows(packet: Mapping[str, Any], *, served: bool = True) -> list[str]:
    """Titles of the collections beside the leads whose served rows hold words of the message.

    Without ``served``, of those where the words found rows that this reply does not hold: there was no time to read them, or no room.
    """
    from . import records_digest

    # An entry whose rows were found by a word or by their name, and not read, has no `matched` part.
    by_rows = (records_digest.WORDS, records_digest.ROW_NAME)
    leads = {place for item in _leads(packet) for place in (item.get("ref"), item.get("path")) if place}
    names = [_title(entry["collection"]) for entry in _items(packet.get("records"), "entries")
             if (entry.get("matched") or entry.get("reached_by") in by_rows)
             and bool(entry.get("rows")) is served and isinstance(entry.get("collection"), Mapping)
             and entry["collection"].get("ref") not in leads]
    return [name for name in names if name]


def _about_unshown(packet: Mapping[str, Any], sentence: str) -> str:
    """``sentence`` about the words of the message that rows hold and no entry names (`records_digest`), or nothing.

    The lists that it names are examples, so it always says that further lists may hold the words. A word without a
    known list stands apart, so that it does not seem to stand in the list of another.
    """
    generation = packet.get("generation")
    if not isinstance(generation, Mapping) or "record_words_unshown" not in generation:
        return ""
    words, where = generation["record_words_unshown"], generation.get("record_words_unshown_in") or {}
    apart = [f'"{word}"' for word in words if word not in where]
    if generation.get("record_words_unshown_more") or not words:
        apart.append("more words of this message" if words else "words of this message")
    said = _join_names(apart) if apart else ""
    if where:
        lists = ", and ".join(f'"{word}" in {_join_names(where[word])}' for word in words if word in where)
        also = f" and also {said} (lists not named)," if apart else ""
        said = f"{lists}, and perhaps in further lists,{also}"
    return spelled(sentence).replace("<words>", said)


def without_lists(packet: dict[str, Any]) -> dict[str, Any]:
    """The finished ``packet`` without the names of the lists that hold such words, for a reply that lacks room."""
    if not (generation := packet.get("generation")) or not generation.get("record_words_unshown_in"):
        return packet
    bare = packet | {"generation": {**generation, "record_words_unshown_in": {}}}
    for sentence in (_LIMIT_WORDS_UNSHOWN, _SUMMARY_WORDS_UNSHOWN):
        bare = reworded(bare, sentence, packet, bare)
    return bare


def reworded(reply: dict[str, Any], sentence: str, said: Mapping[str, Any], wanted: Mapping[str, Any]) -> dict[str, Any]:
    """``reply`` with the ``sentence`` about such words as the packet ``wanted`` says it, where it stands as ``said`` does."""
    old, new = _about_unshown(said, sentence), _about_unshown(wanted, sentence)
    return reply | {"user_summary": str(reply.get("user_summary") or "").replace(old, new),
                    "limits": [limit.replace(old, new) for limit in reply.get("limits") or ()]}


def _records_without_room(packet: Mapping[str, Any]) -> bool:
    """Whether recall looked for words in Records, reached collections, and this reply has no room to name any of them."""
    generation = packet.get("generation") or {}
    if not (generation.get("record_words") or generation.get("row_names")):
        return False
    block = packet.get("records")
    if not isinstance(block, Mapping):
        return {"role": "records", "reason": "budget"} in (packet.get("missing") or [])
    return bool(block.get("omitted")) and not block.get("entries") and block.get("state") != "skipped"


def _missing_entries(packet: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    entries = [e for e in packet.get("missing") or [] if isinstance(e, Mapping)]
    for block in packet.values():
        if isinstance(block, Mapping):
            entries.extend(e for e in block.get("missing") or [] if isinstance(e, Mapping))
    return entries


def _served_collections(packet: Mapping[str, Any]) -> set[str]:
    """The refs of the collections whose rows the `records` block served."""
    served = set()
    for entry in _items(packet.get("records"), "entries"):
        collection = entry.get("collection")
        if entry.get("state") in _SERVED_STATES and isinstance(collection, Mapping) and collection.get("ref"):
            served.add(collection["ref"])
    return served


def _served_whole(packet: Mapping[str, Any]) -> list[str]:
    """Titles of the reached collections, when the `records` block served every row and value of each; else none."""
    entries = _items(packet.get("records"), "entries")
    if any(e.get("state") != "ready" or e.get("truncated") is not False or e.get("left_out") for e in entries):
        return []
    return [name for name in (_title(entry.get("collection")) for entry in entries) if name]


def _collection_names(items: list[Mapping[str, Any]], served: set[str]) -> list[str]:
    """Titles of up to three collection leads whose rows the reply does not serve."""
    names = []
    for item in items:
        if item.get("kind") == _COLLECTION_KIND and not {item.get("ref"), item.get("path")} & served:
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


def _agenda_plans(packet: Mapping[str, Any]) -> set[str] | None:
    """The plans the agenda names. None means a compact block cannot prove which plans it read."""
    block = packet.get("agenda")
    if not isinstance(block, Mapping) or block.get("available", True) is False or "counts" not in block:
        return set()
    plans = block.get("plans")
    if isinstance(plans, list):
        return {str(name) for name in plans}
    # A missing or compressed list carries no plan identities.
    return None


def _limits(packet: Mapping[str, Any], *, empty_turn: bool = False) -> tuple[frozenset[str], list[str]]:
    """Every cause that fired, and the sentences of those that fit the cap."""
    from . import record_word_recall
    from .vault_store.read import PARSER_PASS_LANE

    entries = _missing_entries(packet)
    reasons = {str(e.get("reason") or "") for e in entries}

    fired = dict.fromkeys(
        ("out_of_time", "did_not_fit", "unavailable", "rules_off", "profiles_unread", "collections_unavailable", "stale",
         "collections_reached", "planning_reached", "words_unshown", "words_unchecked", "incomplete_records",
         "links_loading"),
        False,
    )
    abstained = bool(packet.get("abstained"))
    budget = packet.get("request_budget")
    search_cut = False
    if isinstance(budget, Mapping):
        stages = (*(budget.get("skipped") or ()), *(budget.get("truncated") or ()))
        # Older blocks may report a cut without naming the affected stages.
        search_cut = not stages or any(stage != VOCABULARY_NOTICE_STAGE for stage in stages)
    # `task_lookup_budget`'s producer is the request clock (a deadline refusal or an
    # unaffordable task-units reserve), never the reply's own ceiling.
    fired["out_of_time"] = (
        search_cut
        or (abstained and "budget" in reasons)
        or "task_lookup_budget" in reasons
    )
    fired["did_not_fit"] = not fired["out_of_time"] and not abstained and bool(
        "task_candidates_truncated" in reasons or reasons & _FIT_REASONS
    )

    unavailable_words = []
    for name in _BLOCK_NAMES:
        block = packet.get(name)
        if not isinstance(block, Mapping):
            continue
        state = block.get("state") or block.get("reason")
        if state == _UNAVAILABLE and name == "standing_rules" and block.get("reason") in _RULES_OFF:
            # Turned off by the operator, not unreadable: said in its own words.
            fired["rules_off"] = True
        elif state == _UNAVAILABLE:
            unavailable_words.append(_BLOCK_NAMES[name])
    if "task_lookup_unavailable" in reasons:
        unavailable_words.append(_BLOCK_NAMES["task_context"])
    # task_context and turn_slice share the same words; say them once.
    unavailable_words = list(dict.fromkeys(unavailable_words))
    # The skills block is reported by collections_unavailable instead.
    fired["collections_unavailable"] = "the Records list" in unavailable_words
    unavailable_words = [words for words in unavailable_words if words != "the Records list"]
    generation = packet.get("generation")
    if isinstance(generation, Mapping) and generation.get("collection_store") == _UNAVAILABLE:
        unavailable_words.append(_COLLECTION_STORE_PAGES)
    if isinstance(generation, Mapping) and generation.get("path_check"):
        unavailable_words.append(_UNCLEARED_FILES)
    fired["unavailable"] = bool(unavailable_words) or _LANE_FAILED in reasons
    # A known project's goals served while neither selection reading ran: the turn's own topics were never read. An
    # empty turn selects nothing by design, so it is not a gap. Read from the full block, which compaction may drop.
    profiles = packet.get("domain_profiles")
    fired["profiles_unread"] = (
        not empty_turn and isinstance(profiles, Mapping) and profiles.get("state") == "ready"
        and profiles.get("selection") == "none"
    )

    map_block = packet.get("map")
    lag = packet.get("lag")
    parser_pass = PARSER_PASS_LANE in (packet.get("degraded") or ())
    # The parser warning already describes incomplete coverage of stored pages. Only other lag describes recent saves.
    recent_writes_pending = lag and (
        not parser_pass or isinstance(lag, Mapping) and (lag.get("derived_pending") or lag.get("derived_failed"))
    )
    fired["stale"] = bool(
        (isinstance(generation, Mapping) and generation.get("index_stale"))
        or (isinstance(map_block, Mapping) and map_block.get("stale"))
        or recent_writes_pending
    )

    slice_items = _items(packet.get("turn_slice"))
    reached = _collection_names(
        _items(packet.get("skills"), "turn_items")
        + [item for item in slice_items if item.get("collection_profile") == "records"],
        _served_collections(packet),
    )
    planning_items = [item for item in slice_items if item.get("collection_profile") == "planning"]
    # The agenda serves only a plan's dated, waiting and ended items and three agreed follow-ups, so a plan it
    # covered keeps a route to the rest, in words that do not call the items it listed unread.
    read_by_agenda = _agenda_plans(packet)

    planning_tool = next((item["collection_read_tool"] for item in planning_items if item.get("collection_read_tool")), "")
    if read_by_agenda is None:
        names = _collection_names(planning_items, set())
        planning_sentence = f"Agenda coverage for {_join_names(names)} is unclear." if names else ""
    else:
        planning = _collection_names([item for item in planning_items if _title(item) not in read_by_agenda], set())
        covered = _collection_names([item for item in planning_items if _title(item) in read_by_agenda], set())
        planning_sentence = " ".join(
            sentence.replace("<names>", _join_names(names))
            for sentence, names in ((_LIMIT_PLANNING_REACHED, planning), (_LIMIT_PLANNING_AGENDA, covered)) if names
        )
    if planning_sentence and planning_tool:
        planning_sentence += _LIMIT_PLANNING_ROUTE.replace("<tool>", planning_tool)
    fired["collections_reached"] = bool(reached)
    fired["planning_reached"] = bool(planning_sentence)
    # `record_word_recall` says how far the lookup of the message's words inside rows came.
    looked_up = generation.get("record_words") if isinstance(generation, Mapping) else None
    unshown = _about_unshown(packet, _LIMIT_WORDS_UNSHOWN)
    fired["words_unshown"] = bool(unshown)
    fired["words_unchecked"] = looked_up == record_word_recall.INCOMPLETE or (
        looked_up == record_word_recall.UNCOVERED and not (found_leads(packet) or _found_rows(packet)))
    names = generation.get("row_names") if isinstance(generation, Mapping) else None
    fired["names_unchecked"] = names == record_word_recall.INCOMPLETE or (
        names == record_word_recall.UNCOVERED and not (found_leads(packet) or _found_rows(packet) or _found_rows(packet, served=False)))
    fired["incomplete_records"] = (
        any(fired[cause] for cause in ("out_of_time", "did_not_fit", "unavailable", "collections_unavailable", "stale"))
        # A records gap means the reply reached collections whose rows it left out.
        and (_collections_listed(packet) or any(e.get("role") == "records" for e in entries))
        and not fired["collections_reached"]
    )

    whole = [] if any(e.get("role") == "records" for e in entries) else _served_whole(packet)
    fired["links_loading"] = "links_loading" in reasons
    sentences = {
        "links_loading": _LIMIT_LINKS_LOADING,
        "out_of_time": _LIMIT_OUT_OF_TIME,
        "did_not_fit": _LIMIT_DID_NOT_FIT,
        "unavailable": (
            _LIMIT_UNAVAILABLE.replace("<blocks>", _join_names(unavailable_words))
            if unavailable_words
            else _LIMIT_UNAVAILABLE.replace(" (<blocks>)", "")
        ),
        "rules_off": _LIMIT_RULES_OFF,
        "profiles_unread": _LIMIT_PROFILES_UNREAD,
        "collections_unavailable": spelled(_LIMIT_COLLECTIONS_UNAVAILABLE),
        "stale": _LIMIT_STALE,
        "collections_reached": (
            spelled(_LIMIT_COLLECTIONS_REACHED).replace("<names>", _join_names(reached)) if reached else ""
        ),
        "planning_reached": planning_sentence,
        "incomplete_records": (
            spelled(_LIMIT_INCOMPLETE_BEYOND_RECORDS).replace("<names>", _join_names(whole))
            if whole else spelled(_LIMIT_INCOMPLETE_RECORDS_WORDS if looked_up or names else _LIMIT_INCOMPLETE_RECORDS)
        ),
        "words_unshown": unshown,
        "words_unchecked": spelled(_LIMIT_WORDS_UNCHECKED),
        "names_unchecked": spelled(_LIMIT_NAMES_UNCHECKED),
    }
    # Order and cap: keep at most four, dropping from the end, except that these are always kept when they fired: a
    # way to a collection's rows, and that rows can be older than the vault, which a compact reply says nowhere else.
    held = ("collections_unavailable", "stale", "collections_reached", "planning_reached", "words_unshown", "words_unchecked",
            "incomplete_records", "names_unchecked")
    kept = [cause for cause in fired if fired[cause]][:_LIMIT_CAP]
    for cause in (c for c in fired if fired[c] and c in held and c not in kept):
        for index in range(len(kept) - 1, -1, -1):
            if kept[index] not in held:
                kept.pop(index)
                break
        else:
            if cause != "words_unshown":
                break
            # Four that stay came before it. `collections_reached` is one of them and names `query_records` as well.
            kept.remove("collections_unavailable")
        kept.append(cause)
    causes = frozenset(cause for cause in fired if fired[cause])
    # `incomplete_records` only repeats that one of the others fired.
    if "names_unchecked" in causes and "names_unchecked" not in kept:
        sentences[kept[-1]] += " " + spelled(_LIMIT_NAMES_UNCHECKED)
    if looked_up and (dropped := causes.difference(kept, ("incomplete_records", "names_unchecked"))):
        # A reply that is cut to its size drops the sentences of these two causes, so the addition stands with another.
        last = next(cause for cause in reversed(kept) if cause not in ("did_not_fit", "incomplete_records"))
        sentences[last] += _ALSO_WORDS_UNCHECKED * ("words_unchecked" in dropped) + _ALSO_UNCHECKED * bool(dropped - {"words_unchecked"})
    said = [sentences[cause] for cause in kept]
    # Outside the cap: it is about the message and takes no place from what the vault left out.
    # The task context made the fuller reading, so what it says stands before what the slice says.
    blocks = (packet.get("generation"), packet.get("turn_slice"))
    if part := next((block["turn_read"] for block in blocks if isinstance(block, Mapping) and block.get("turn_read")), ""):
        return causes | {"turn_partly_read"}, [*said, _LIMIT_TURN_PARTLY_READ.replace("<part>", str(part))]
    return causes, said


def _abstained(packet: Mapping[str, Any]) -> bool:
    return bool(packet.get("abstained")) or isinstance(packet.get("abstention"), Mapping)


def _found_nothing_unfinished(packet: Mapping[str, Any], fired: frozenset[str], *, empty_turn: bool) -> bool:
    """Whether recall served and left nothing for this message because it did not search all it should have."""
    return (
        ("out_of_time" in fired or "unavailable" in fired)
        and not (empty_turn or _abstained(packet) or found_leads(packet))
    )


def weak_title(packet: Mapping[str, Any]) -> str | None:
    """The words of the message that look like a name in Records, when recall found nothing at all."""
    title = (packet.get("generation") or {}).get("weak_row_name")
    if title and not (found_leads(packet) or _found_rows(packet) or _found_rows(packet, served=False)
                      or _about_unshown(packet, _LIMIT_WORDS_UNSHOWN) or _records_without_room(packet)):
        return title
    return None


def _user_summary(
    packet: Mapping[str, Any], fired: frozenset[str], limits: list[str], *, empty_turn: bool, unfinished: bool,
) -> str:
    if _abstained(packet):
        # The agenda does not depend on the search, so a recall that abstained still says what the day holds.
        return _abstained_summary(packet.get("abstention"), fired, empty_turn=empty_turn) + _agenda_line(packet)
    rows = " ".join(sentence.replace("<titles>", _join_names(titles)) for sentence, titles in (
        (_SUMMARY_ROWS, _found_rows(packet)), (_SUMMARY_ROWS_UNREAD, _found_rows(packet, served=False))) if titles)
    if unfinished and not rows:
        # Agents repeat the first sentence, so a search that was cut must not open with "nothing matches". It stands
        # before a sentence on names in Records, which is about one part of what was not searched.
        return _SUMMARY_UNFINISHED + _agenda_line(packet)
    if weak_title(packet):
        return spelled(_SUMMARY_WEAK_NAME) + _agenda_line(packet)
    if not rows and not found_leads(packet) and "names_unchecked" in fired and "words_unshown" not in fired:
        return spelled(_LIMIT_NAMES_UNCHECKED) + _agenda_line(packet)

    leads = _leads(packet)
    if leads:
        titles = [_title(item) for item in leads if _title(item)][:3]
        if len(leads) == 1:
            summary = _SUMMARY_LEAD_ONE.replace("<titles>", _join_names(titles or [""]))
        else:
            summary = _SUMMARY_LEADS.replace("<n>", str(len(leads))).replace(
                "<titles>", _join_names(titles or [""])
            )
        if any(item.get("collection_profile") != "planning" for item in leads):
            summary += spelled(_SUMMARY_OPEN_IT if len(leads) == 1 else _SUMMARY_OPEN_ONE)
        summary += f" {rows}" if rows else ""
    elif rows:
        summary = rows
    elif _any_unchanged(packet):
        summary = _SUMMARY_HELD
    elif unshown := _about_unshown(packet, _SUMMARY_WORDS_UNSHOWN):
        summary = unshown
    elif _records_without_room(packet):
        summary = spelled(_SUMMARY_RECORDS_WITHOUT_ROOM)
    else:
        summary = _SUMMARY_NONE
    if fired == {"words_unshown"}:
        # Everything was searched. Only rows with these words are not shown.
        unshown = _about_unshown(packet, _SUMMARY_WORDS_UNSHOWN)
        summary += f" {unshown}" if summary != unshown else ""
    elif rows and "out_of_time" in fired:
        # A row in the first sentence would hide that the pages were not searched.
        summary = f"{_LIMIT_OUT_OF_TIME} {summary}"
    elif limits and fired != {"links_loading"}:
        summary += " " + _SUMMARY_INCOMPLETE
    return summary + _agenda_line(packet)


def _abstained_summary(abstention: Any, fired: frozenset[str], *, empty_turn: bool) -> str:
    if "out_of_time" in fired:
        return _ABSTAINED["out_of_time"]
    reason = str((abstention or {}).get("reason") or "")
    if reason == "unresolved" and empty_turn:
        return _ABSTAINED["empty_turn"]
    return _ABSTAINED.get(reason, _ABSTAINED["other"])


def _agenda_line(packet: Mapping[str, Any]) -> str:
    """The agenda's one line of counts, which the owner's reply carries beside the leads."""
    from . import agenda

    block = packet.get("agenda")
    line = agenda.counts_line(block) if isinstance(block, Mapping) else ""
    return " " + line if line else ""


def _block_unchanged(block: Any) -> bool:
    return isinstance(block, Mapping) and (
        block.get("unchanged") is True or block.get("state") == _UNCHANGED
    )


def _any_unchanged(packet: Mapping[str, Any]) -> bool:
    return any(_block_unchanged(packet.get(name)) for name in _BLOCK_NAMES)


def _cut_short(packet: Mapping[str, Any], fired: frozenset[str]) -> bool:
    """Whether this one call left the packet with less than the vault gives: it ran out of time, a lane failed, the text
    encoder was not ready, a lookup in Records did not finish, or memory could not be read. A cut that only the vocabulary
    notice paid for took nothing that a shadow compares."""
    from . import record_word_recall

    generation = packet.get("generation") if isinstance(packet.get("generation"), Mapping) else {}
    # A packet with maps says the encoder's state beside its leads.
    encoder = [block.get("semantic_evidence") for block in (generation, packet.get("turn_slice"))
               if isinstance(block, Mapping)]
    return (
        "out_of_time" in fired
        or record_word_recall.INCOMPLETE in (generation.get("record_words"), generation.get("row_names"))
        or (packet.get("abstention") or {}).get("reason") == _UNAVAILABLE
        or not _ENCODER_LATE.isdisjoint(encoder)
        or any(entry.get("reason") in _GAPS_OF_ONE_CALL for entry in _missing_entries(packet))
    )


def cut_short(packet: Mapping[str, Any]) -> bool:
    """The same of a packet that is whole already, such as the read engine's."""
    return _cut_short(packet, _limits(packet)[0])


def attach(packet: dict[str, Any], *, empty_turn: bool = False) -> None:
    """Set `user_summary` and `limits` on the final packet, on every door.

    Here the packet shows every cause, so here its `next_action` is brought in line with a search that did not finish.
    """
    from . import read_door, read_next_action, serving_vault
    from .vault_store.read import PARSER_PASS_LANE, PARSER_PASS_SUMMARY

    fired, limits = _limits(packet, empty_turn=empty_turn)
    if read_door.marking() and _cut_short(packet, fired):
        read_door.left_to_record(read_door.CUT_SEARCH)
    unfinished = _found_nothing_unfinished(packet, fired, empty_turn=empty_turn)
    summary = _user_summary(packet, fired, limits, empty_turn=empty_turn, unfinished=unfinished)
    if unfinished:
        read_next_action.attach_unfinished(packet)
    if PARSER_PASS_LANE in (packet.get("degraded") or ()):
        summary = f"{PARSER_PASS_SUMMARY} {summary}"
    # Which vault answered, read at render time; a read-only vault says so, so the person knows where a save would go.
    packet["user_summary"] = f"{summary} {serving_vault.summary_suffix(mark_read_only=True)}" if summary else summary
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


def _reduce_candidate(item: Any) -> Any:
    reduced = _reduce_item(item, CANDIDATE_ITEM_KEEP)
    if isinstance(reduced, dict) and isinstance(reduced.get("links"), list):
        reduced["links"] = [_reduce_item(link, LINK_KEEP) for link in reduced["links"]]
    return reduced


def _dropped_candidate_fields(item: Any) -> dict[str, Any]:
    dropped = _dropped_item_fields(item, CANDIDATE_ITEM_KEEP)
    links = item.get("links") if isinstance(item, Mapping) else None
    # The compact reply serves each link's kept fields, so only the trimmed ones go here, link by link:
    # repeating the whole list would carry every `why` twice. `_restore_item` puts them back.
    trimmed = [_dropped_item_fields(link, LINK_KEEP) for link in links] if isinstance(links, list) else []
    if any(trimmed):
        dropped["links"] = trimmed
    return dropped


def _restore_item(item: Any, extra: Any) -> Any:
    """An item with its dropped fields merged back; a candidate's per-link dropped fields merge link by link."""
    if not isinstance(item, Mapping) or not isinstance(extra, Mapping):
        return item
    restored = {**item, **extra}
    if isinstance(item.get("links"), list) and isinstance(extra.get("links"), list):
        restored["links"] = [
            {**link, **more} if isinstance(link, Mapping) and isinstance(more, Mapping) else link
            for link, more in zip(item["links"], extra["links"], strict=False)
        ]
    return restored


def _compact_block(name: str, block: Any) -> dict[str, Any] | None:
    """The kept face of a served block, or None for an empty, unavailable or unchanged one."""
    if not isinstance(block, Mapping):
        return block if block else None
    state = block.get("state") or block.get("reason")
    idle = state in {"empty", _UNAVAILABLE, _UNCHANGED} or block.get("unchanged") is True
    # An idle profile block may still name the profiles that did not come.
    if idle and name not in _EVERY_STATE and not block.get("others"):
        return None
    kept = BLOCK_KEEP[name]
    out = {key: value for key, value in block.items() if key in kept}
    for key in _BLOCK_ITEM_LISTS.get(name, ()):
        if key in out:
            out[key] = _reduce_list(block, key, _BLOCK_ITEM_KEEP.get(name, ITEM_KEEP))
    if name == "task_context":
        if isinstance(out.get("candidates"), list):
            out["candidates"] = [_reduce_candidate(item) for item in block["candidates"]]
        methods = block.get("methods")
        if isinstance(methods, Mapping):
            out["methods"] = {
                "items": [_reduce_item(item, METHOD_ITEM_KEEP) for item in methods.get("items") or []]
            }
    if name == "stance" and block.get("omitted"):
        # How many lines the reply lacks: those that it holds do not show that there are more.
        out["omitted"] = block["omitted"]
    return out


def _paged(entry: Any) -> Any:
    """A profile with each line as a text that opens with its kind, under the page it stands on, named once."""
    lines = entry.get("lines") if isinstance(entry, Mapping) else None
    # A reply that had no room for the long form holds its lines by page already.
    if not isinstance(lines, list) or any(not isinstance(line, Mapping) or "lines" in line for line in lines):
        return entry
    return {**entry, "lines": domain_profiles.by_page(lines)}


def _block_diagnostics(name: str, block: Any) -> dict[str, Any] | None:
    """The fields and per-item fields a full reply holds for one block."""
    if not isinstance(block, Mapping):
        return {_SCALAR_BLOCK: block} if block is not None else None
    kept = BLOCK_KEEP[name]
    fields = {key: value for key, value in block.items() if key not in kept}
    items: dict[str, Any] = {}
    for key in _BLOCK_ITEM_LISTS.get(name, ()):
        value = block.get(key)
        if not isinstance(value, list):
            continue
        if (name, key) == ("task_context", "candidates"):
            dropped = [_dropped_candidate_fields(item) for item in value]
        else:
            dropped = [_dropped_item_fields(item, _BLOCK_ITEM_KEEP.get(name, ITEM_KEEP)) for item in value]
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
            if key == "domain_profiles" and detail != "full" and isinstance(reduced, dict):
                # A `full` reply keeps each line's own fields, which `expand` puts back beside what was dropped.
                reduced["profiles"] = [_paged(entry) for entry in reduced.get("profiles") or ()]
            if reduced is not None:
                compact[key] = reduced
            elif detail == "full":
                # A dropped block's whole body is its diagnostics entry: `expand` restores it whole.
                # A Mapping carries its fields; a scalar or None round-trips under the marker.
                dropped_blocks[key] = (
                    {"fields": dict(value)}
                    if isinstance(value, Mapping)
                    else {_SCALAR_BLOCK: value}
                )
            continue
        if key in TOP_LEVEL_KEEP:
            # The agent-facing part of an abstention is its reason; a `full`
            # reply keeps the producer's build diagnostics with it.
            if key == "abstention" and isinstance(value, Mapping) and detail != "full":
                reason = value.get("reason")
                if reason is not None:
                    compact[key] = {"reason": reason}
            else:
                compact[key] = value

    # `methods.reset` becomes the first next_action sentence.
    task_block = packet.get("task_context")
    methods = task_block.get("methods") if isinstance(task_block, Mapping) else None
    next_action_say = None
    if isinstance(methods, Mapping) and methods.get("reset"):
        advice = str(methods.get("advice") or "Discard the skills, collections and approaches you hold.")
        action = dict(compact.get("next_action") or {})
        say = str(action.get("say") or "")
        # The prepended sentence rewrites `say`; the producer's own sentence
        # stays recoverable under `diagnostics.blocks.next_action` in `full`.
        next_action_say = say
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
    if next_action_say is not None:
        dropped_blocks["next_action"] = {"fields": {"say": next_action_say}}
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
            # A dropped scalar or None block is stored whole under the marker;
            # anything else is its field dict.
            packet[name] = (
                block_diag[_SCALAR_BLOCK] if _SCALAR_BLOCK in block_diag else dict(fields)
            )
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
                merged[list_name] = [_restore_item(item, extra) for item, extra in zip(items, dropped, strict=False)]
        packet[name] = merged
    return packet
