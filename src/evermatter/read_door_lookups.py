"""What a lookup asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

The lookups are the rare reads (``read_door.LOOKUPS``): a folder, a dataset, how a page is connected, which Sources hold a
web address, what a review finds, what one of its items rests on, a note prepared from its Sources, the files of a folder
and the trash, a vocabulary registry, what an audit finds, what a plan of a curation holds, and the map. The engine answers
them as the command's own function does, and takes that function's arguments.

Some of what a lookup says is of no single page: the name of a folder, a count over a tree, that nothing was found. No
record can stand for it. The engine serves a lookup only to an owner who reads the whole vault, so the vault's governance
decides the release of these parts, and the door compares it again before the reply leaves (``read_door_serve._recheck``).
A file that the reply names is decided by its record on top of that, and ``withheld`` passes a reply that names one without
a record (``read_door_names``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import (
    audit,
    held_operation,
    read_door,
    read_door_names,
    read_door_search,
    read_engine_audit_state,
    read_engine_client,
    read_engine_queue_state,
    read_engine_review_item_state,
    review_state,
    upkeep,
)
from .read_door_serve import _OPERATIONS, Pass, _defaults
from .vocabulary import registry_specs

#: The operations of ``connect_memory`` that the engine answers as connections.
_CONNECTIONS = ("inbound-links", "resolve-entity", "resolve-relation")  # nosemgrep: ep-word-set -- this tool's own operation names
#: Those that read the graph around a page, and the one that reads which relations it could have.
_AROUND = ("context", "graph-context")  # nosemgrep: ep-word-set -- this tool's own operation names
_RELATIONS = "suggest-relations"
#: What ``connect_memory`` does when no operation is named. The engine answers it as it prepares a note.
_LINKS = "suggest-links"
#: How a page or a subject changed, as ``review_memory`` tells it.
_HISTORY = "evolution"
#: What the background worker proposes, as ``review_memory`` lists it.
_UPKEEP = "upkeep"
#: A note to prepare from its Sources, which ``compile_source`` answers too.
_COMPILATION = "compilation"
#: The findings of the audit.
_AUDIT = "audit"
#: The lists of findings that wait for a review.
_RANKED = ("unprocessed-sources", "stale", "activation", *read_engine_queue_state.AUDITED)  # nosemgrep: ep-word-set -- this tool's own mode names
#: The settings of the review, and one item of it.
_SETTINGS, _ITEM = read_engine_review_item_state.DISPOSITIONS, read_engine_review_item_state.ITEM
#: What such an item rests on, which ``review_item_context`` answers. That command has no mode, and the engine tells it by
#: this word.
_CONTEXT = read_engine_review_item_state.CONTEXT
#: How much of a context the caller wants. The context of what the background worker proposes takes the first two alone.
_PROPOSAL_LIMITS = ("max_body_chars", "max_related_pages")  # nosemgrep: ep-word-set -- this tool's own argument names
_LIMITS = (*_PROPOSAL_LIMITS, "max_graph_nodes", "max_graph_edges", "max_history", "max_evolution_versions")  # nosemgrep: ep-word-set -- this tool's own argument names
#: What each of the modes takes that pass a call with any other argument. ``review_memory`` turns some arguments away and
#: resolves others before it comes to the mode, so an argument that a mode does not take can still decide the reply.
_TAKES: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- this tool's own mode and argument names
    _COMPILATION: ("sources", "suggested_title"),
    _AUDIT: ("categories", "detail", "legacy_sample_limit"),
    **dict.fromkeys(_RANKED, ("limit", "state")), "activation": ("limit", "state", "categories"),
    _SETTINGS: ("window_days",),
    _ITEM: ("ref",),
}
#: The modes of ``review_memory`` that the engine answers as a review. The held files, a note to prepare and an audit
#: have an operation of their own.
_REVIEWS = ("provenance", _HISTORY, _UPKEEP, *_RANKED, _SETTINGS, _ITEM)  # nosemgrep: ep-word-set -- this tool's own mode names
#: The mode of ``maintain_memory`` that carries out a plan over pages, and what each of its actions takes that only reads.
_CURATION = "curation"
_CURATED = {"work-item": ("refs", "paths"), "status": ("run_id",), "preview": ("run_id",)}  # nosemgrep: ep-word-dict -- this tool's own action and argument names
#: The name of a run (``curation.CurationStore.run_dir``).
_RUN = re.compile(r"cur-[0-9]{8}-[0-9a-f]{12}")
#: What ``manage_memory_file`` does when no operation is named, and what else of it reads.
_LIST = "list"
_LISTS = (_LIST, "trash-list")  # nosemgrep: ep-word-set -- this tool's own operation names
#: What the engine answers of a vocabulary registry.
_REGISTRY = ("inspect", "history")  # nosemgrep: ep-word-set -- this tool's own operation names
#: The operations that read the rows which a search reads. The review of a history does so too.
_SEARCHING = ("connect", "suggest", "map")  # nosemgrep: ep-word-set -- the engine's own operation names


def question(command: str, given: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The engine's operation for this lookup, and its arguments: those that the caller ``given`` beside the tool's own
    defaults. Passes a lookup that the engine refuses whatever the vault holds."""
    if command == "connect_memory":
        asked = given.get("operation", _LINKS)
        if asked == _LINKS:
            # The engine tells the links of a page from a note to prepare by this word.
            return "suggest", {**given, "operation": _LINKS}
        if asked not in (*_CONNECTIONS, *_AROUND, _RELATIONS):
            raise Pass("args_unported")
    elif command == "review_memory":
        if given.get("mode") == held_operation.LIST_MODE:
            return "lists", given
        if given.get("mode") in _TAKES:
            return _review(given)
        if given.get("mode") not in _REVIEWS:
            raise Pass("args_unported")
    elif command == "review_item_context":
        return _OPERATIONS[command][0], {"mode": _CONTEXT, **_opened(given)}
    elif command == "manage_memory_file":
        # The engine tells a list from the trash and from the held files by this word.
        given = {**given, "operation": given.get("operation", _LIST)}
        if given["operation"] not in _LISTS:
            raise Pass("args_unported")
    elif command == "schema_memory" and (
            given.get("operation") not in _REGISTRY or given.get("subject") not in registry_specs()):
        # Without a subject the tool answers about a contract, which is no registry.
        raise Pass("args_unported")
    elif command == "maintain_memory":
        return _maintained(given)
    return _OPERATIONS[command][0], given


def _chosen(command: str, given: dict[str, Any]) -> dict[str, Any]:
    """What the caller ``given`` beside the tool's own defaults."""
    defaults = _defaults(command)
    return {name: value for name, value in given.items() if name not in defaults or value != defaults[name]}


def _opened(given: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a context that the engine gives: of a finding, or of what the background worker proposes. Python
    answers for the items of the vocabulary, of an adoption, of a promotion and of a pack, and words each refusal."""
    given = _chosen("review_item_context", given)
    if not given.keys() <= {"ref", "expected_fingerprint", *_LIMITS}:
        raise Pass("args_unported")
    ref, limits = given.get("ref"), {name: given[name] for name in _LIMITS if name in given}
    if not isinstance(ref, str) or not isinstance(given.get("expected_fingerprint", ""), str) or not all(
            type(limit) is int and limit >= 0 for limit in limits.values()):
        raise Pass("args_unported")
    try:
        if upkeep.is_upkeep_ref(ref):
            upkeep.parse_upkeep_ref(ref)
            if not limits.keys() <= set(_PROPOSAL_LIMITS):
                raise Pass("args_unported")
        else:
            # Each other kind of item has a name of its own in front of its id.
            review_state.parse_review_ref(ref)
    except ValueError:
        raise Pass("args_unported") from None
    return given


def _review(given: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The question of a review whose mode says which arguments it takes. The door asks it twice, once with the tool's
    defaults among the arguments, and these change nothing."""
    given = _chosen("review_memory", given)
    mode = given.pop("mode")
    if not given.keys() <= set(_TAKES[mode]):
        raise Pass("args_unported")
    if mode == _AUDIT:
        return "audit", _audited(given)
    # Without a Source or a reference, or with a window that there is not, Python words the error.
    if (mode == _COMPILATION and not given.get("sources") or mode == _ITEM and not given.get("ref")
            or mode == _SETTINGS and "window_days" in given and not _window(given["window_days"])):
        raise Pass("args_unported")
    # ``compile_source`` asks the same, and the engine tells it from the links of a page by the missing operation.
    return ("suggest", given) if mode == _COMPILATION else ("review", {"mode": mode, **given})


def review_pass_kind(command: str, arguments: Mapping[str, Any]) -> str | None:
    """The worker pass that could answer one of the ranked lookups."""
    from . import review_pass

    mode = arguments.get("mode")
    if command != "review_memory" or mode not in _RANKED:
        return None
    return review_pass.ACTIVATION if mode == "activation" else review_pass.AUDIT


def _maintained(given: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The question of ``maintain_memory``, which audits where nobody names a mode. Most of its modes write, or plan a write,
    and it turns some arguments away before it comes to the mode, so any other call passes."""
    given = _chosen("maintain_memory", given)
    mode = given.pop("mode", _defaults("maintain_memory")["mode"])
    if mode == _CURATION:
        return _CURATION, {"mode": mode, **_curated(given)}
    if mode != _AUDIT or not given.keys() <= set(_TAKES[_AUDIT]):
        raise Pass("args_unported")
    return "audit", _audited(given)


def _curated(given: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a read of a curation: the pages for a plan, or a run. Python opens the pages of a review item, and
    words each refusal."""
    from . import curation

    action = given.get("curation_action")
    if action not in _CURATED or not given.keys() <= {"curation_action", *_CURATED[action]}:
        raise Pass("args_unported")
    if "run_id" in _CURATED[action]:
        known = isinstance(given.get("run_id"), str) and _RUN.fullmatch(given["run_id"])
    else:
        named = [given[name] for name in _CURATED[action] if name in given]
        known = (all(isinstance(names, list) and all(isinstance(name, str) for name in names) for names in named)
                 and 1 <= sum(map(len, named)) <= curation.MAX_WORK_ITEM_PAGES)
    if not known:
        raise Pass("args_unported")
    return given


def _window(days: Any) -> bool:
    """Whether the settings can count over so many days."""
    return type(days) is int and review_state.EFFECT_WINDOW_MIN_DAYS <= days <= review_state.EFFECT_WINDOW_MAX_DAYS


def _audited(given: dict[str, Any]) -> dict[str, Any]:
    """The arguments of an audit that the engine makes. Python runs every check where none is named, and words the error
    for a category or a presentation that there is not."""
    categories = given.get("categories")
    if not isinstance(categories, list) or not categories or not all(isinstance(name, str) for name in categories):
        raise Pass("args_unported")
    named = set(categories)
    if not named <= read_engine_audit_state.served_categories():
        raise Pass("args_unported")
    if named.issuperset(audit.DUPLICATE_CATEGORIES):
        attempt = read_door.ATTEMPT.get()
        if attempt is None or not attempt.shadow:
            raise Pass("args_unported")
    try:
        audit.validate_presentation_controls(
            given.get("detail", "actionable"), given.get("legacy_sample_limit", audit.DEFAULT_LEGACY_SAMPLE_LIMIT))
    except ValueError:
        raise Pass("args_unported") from None
    return given


def frame_state(operation: str, args: dict[str, Any], root: Path) -> tuple[dict[str, Any], list[str]]:
    """The parts of the frame's ``state`` for this ``question`` beside ``state.read``, and the names of the files beside
    the store that the engine then reads."""
    from . import (
        read_engine_address_state,
        read_engine_audit_fields_state,
        read_engine_browse_state,
        read_engine_connect_state,
        read_engine_curation_state,
        read_engine_dataset_state,
        read_engine_graph_context_state,
        read_engine_lists_state,
        read_engine_map_state,
        read_engine_registry_reads_state,
        read_engine_relation_suggest_state,
        read_engine_review_state,
        read_engine_search_state,
        read_engine_suggest_state,
        read_engine_upkeep_state,
    )
    from .collection_store import connection

    if operation == "review" and args.get("mode") == _UPKEEP:
        # The list reads the worker's own file, and nothing that the other reviews are told.
        upkeep = read_engine_upkeep_state.upkeep_frame_state(root)
        return {_UPKEEP: upkeep}, [upkeep["sidecar"]["file"]]
    audited = read_engine_queue_state.AUDITED.get(args.get("mode", ""))
    parts: dict[str, Callable[[], dict[str, Any]]] = {
        "browse": lambda: read_engine_browse_state.browse_frame_state(root),
        "dataset": lambda: read_engine_dataset_state.dataset_frame_state(root),
        "address": lambda: read_engine_address_state.address_frame_state(root),
        "connect": lambda: read_engine_connect_state.connect_frame_state(root),
        "suggest": lambda: read_engine_suggest_state.suggest_frame_state(root),
        "review": read_engine_review_state.review_frame_state,
        "lists": read_engine_lists_state.lists_frame_state,
        "registry_reads": lambda: read_engine_registry_reads_state.registry_reads_frame_state(root, args["subject"]),
        "map": lambda: read_engine_map_state.map_frame_state(root),
        # A list of the audit's own findings counts by the day of its queue.
        "audit": lambda: read_engine_audit_state.audit_frame_state(
            root, *((args["categories"],) if audited is None else (audited, read_engine_queue_state.queue_day()))),
        "queue": lambda: read_engine_queue_state.queue_frame_state(root, args["mode"]),
        "graph_context": lambda: read_engine_graph_context_state.graph_context_frame_state(root),
        _CURATION: lambda: read_engine_curation_state.curation_frame_state(root),
        "relation_suggest": lambda: read_engine_relation_suggest_state.relation_suggest_frame_state(root),
    }
    wanted = [operation]
    if operation == "lists":
        # The rules of a folder's listing hold for the trash and the held files too.
        wanted.append("browse")
    elif operation == "connect" and args["operation"] in _AROUND:
        wanted.append("graph_context")
    elif operation == "connect" and args["operation"] == _RELATIONS:
        wanted.append("relation_suggest")
    elif args.get("mode") in _RANKED:
        wanted += ["queue"] if audited is None else ["queue", "audit"]
    searches = operation in _SEARCHING or args.get("mode") in (_HISTORY, *_RANKED)
    try:
        if args.get("mode") in (_SETTINGS, _ITEM, _CONTEXT):
            return read_engine_review_item_state.frame_state(root, args["mode"], args.get("ref"))
        search, files = read_door_search.frame_state(root) if searches else (None, [])
        state = {part: parts[part]() for part in wanted}
        if operation == "audit":
            files = read_engine_audit_state.granted_files(state["audit"])
            if searches := read_engine_audit_state.searches(args["categories"], state["audit"]):
                search, more = read_door_search.frame_state(root)
                files = [*files, *more]
        return {**state, **({"search": search} if searches else {})}, files
    except (read_engine_search_state.OverlayMoved, read_engine_audit_fields_state.RegistryMoved):
        raise Pass("vocabulary_moved") from None
    except connection.CollectionStoreError:
        raise Pass("store_closed") from None


def withheld(root: Path, answer: read_engine_client.EngineReply, command: str, arguments: Mapping[str, Any]) -> list[str]:
    """The files that the reply came from and that may not leave now, each at the level that a search decides it at.
    Passes a reply that names a file without a record: nothing here could decide its release."""
    if isinstance(answer.reply, Mapping) and "error" in answer.reply:  # nosemgrep: ep-lexical-intent -- a key of the engine's JSON reply, no text that a person wrote
        # Asked first, since no form declares the fields of a refusal, and the worker words it.
        raise Pass("refused")
    if read_door_names.unrecorded(command, arguments, answer.reply, answer.records):
        raise Pass("unrecorded")
    return read_door_search.withheld(root, answer, arguments)
