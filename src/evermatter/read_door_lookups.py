"""What a lookup asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

The lookups are the rare reads (``read_door.LOOKUPS``): a folder, a dataset, how a page is connected, which Sources hold a
web address, what a review finds, a note prepared from its Sources, the files of a folder and the trash, a vocabulary
registry, and the map. The engine answers them as the command's own function does, and takes that function's arguments.

Some of what a lookup says is of no single page: the name of a folder, a count over a tree, that nothing was found. No
record can stand for it. The engine serves a lookup only to an owner who reads the whole vault, so the vault's governance
decides the release of these parts, and the door compares it again before the reply leaves (``read_door_serve._recheck``).
A file that the reply names is decided by its record on top of that, and ``withheld`` passes a reply that names one without
a record (``read_door_names``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import held_operation, read_door_names, read_door_search, read_engine_client
from .read_door_serve import _OPERATIONS, Pass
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
#: The modes of ``review_memory`` that the engine answers beside the held files. The other lists
#: join them once the engine has them.
_REVIEWS = ("provenance", _HISTORY, _UPKEEP)  # nosemgrep: ep-word-set -- this tool's own mode names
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
        if given.get("mode") not in _REVIEWS:
            raise Pass("args_unported")
    elif command == "manage_memory_file":
        # The engine tells a list from the trash and from the held files by this word.
        given = {**given, "operation": given.get("operation", _LIST)}
        if given["operation"] not in _LISTS:
            raise Pass("args_unported")
    elif command == "schema_memory" and (
            given.get("operation") not in _REGISTRY or given.get("subject") not in registry_specs()):
        # Without a subject the tool answers about a contract, which is no registry.
        raise Pass("args_unported")
    return _OPERATIONS[command][0], given


def frame_state(operation: str, args: dict[str, Any], root: Path) -> tuple[dict[str, Any], list[str]]:
    """The parts of the frame's ``state`` for this ``question`` beside ``state.read``, and the names of the files beside
    the store that the engine then reads."""
    from . import (
        read_engine_address_state,
        read_engine_browse_state,
        read_engine_connect_state,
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
        "graph_context": lambda: read_engine_graph_context_state.graph_context_frame_state(root),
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
    searches = operation in _SEARCHING or args.get("mode") == _HISTORY
    try:
        search, files = read_door_search.frame_state(root) if searches else (None, [])
        return {**{part: parts[part]() for part in wanted}, **({"search": search} if searches else {})}, files
    except read_engine_search_state.OverlayMoved:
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
    return read_door_search.withheld(root, answer)
