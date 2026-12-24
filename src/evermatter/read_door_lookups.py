"""What a lookup asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

The lookups are the rare reads (``read_door.LOOKUPS``): a folder, a dataset, how a page is connected, which Sources hold a
web address, what a review finds, a note prepared from its Sources, the files of a folder and the trash, a vocabulary
registry, and the map. The engine answers them as the command's own function does, and takes that function's arguments.

Some of what a lookup says is of no single page: the name of a folder, a count over a tree, that nothing was found. No
record can stand for it. The engine serves a lookup only to an owner who reads the whole vault, so the vault's governance
decides the release of these parts, and the door compares it again before the reply leaves (``read_door_serve._recheck``).
A file that the reply names is decided by its record on top of that, and ``withheld`` passes a reply without one.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import held_operation, plan_progress, read_door_search, read_engine_client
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
#: The modes of ``review_memory`` that the engine answers beside the held files. The review of a list joins them once the
#: engine has it.
_REVIEWS = ("provenance", _HISTORY)  # nosemgrep: ep-word-set -- this tool's own mode names
#: What ``manage_memory_file`` does when no operation is named, and what else of it reads.
_LIST = "list"
_LISTS = (_LIST, "trash-list")  # nosemgrep: ep-word-set -- this tool's own operation names
#: What the engine answers of a vocabulary registry.
_REGISTRY = ("inspect", "history")  # nosemgrep: ep-word-set -- this tool's own operation names
#: The review of what the plans hold, as the engine names it.
PLANS = "progress"
#: The operations that read the rows which a search reads. The review of a history does so too.
_SEARCHING = ("connect", "suggest", "map", "drift")  # nosemgrep: ep-word-set -- the engine's own operation names
#: The parts of a reply in which a path is the caller's own word, or a name that Evermatter reads no file by.
_NO_FILE = ("context", "diagnostics")  # nosemgrep: ep-word-set -- the replies' own closed field names
#: The fields that name a file: of an entry, of what states an edge, and of what two pages both cite.
_NAMED = ("path", "source_path", "shared_source")  # nosemgrep: ep-word-set -- the replies' own closed field names
#: How a candidate names a page that is not saved yet.
_DRAFT = "draft:"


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
        if given.get("mode") == plan_progress.MODE:
            return PLANS, given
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


def frame_state(operation: str, args: dict[str, Any], root: Path, saves: Callable[[], int]) -> tuple[
        dict[str, Any], list[str]]:
    """The parts of the frame's ``state`` for this ``question`` beside ``state.read``, and the names of the files beside
    the store that the engine then reads. ``saves`` waits for the caller's own saves, and counts what is left of them."""
    from . import (
        read_engine_address_state,
        read_engine_browse_state,
        read_engine_connect_state,
        read_engine_dataset_state,
        read_engine_drift_state,
        read_engine_episode_state,
        read_engine_graph_context_state,
        read_engine_lists_state,
        read_engine_map_state,
        read_engine_progress_state,
        read_engine_registry_reads_state,
        read_engine_relation_suggest_state,
        read_engine_review_state,
        read_engine_search_state,
        read_engine_suggest_state,
    )
    from .collection_store import connection

    parts: dict[str, Callable[[], dict[str, Any]]] = {
        "browse": lambda: read_engine_browse_state.browse_frame_state(root),
        "dataset": lambda: read_engine_dataset_state.dataset_frame_state(root),
        "address": lambda: read_engine_address_state.address_frame_state(root),
        "connect": lambda: read_engine_connect_state.connect_frame_state(root),
        "suggest": lambda: read_engine_suggest_state.suggest_frame_state(root),
        "review": read_engine_review_state.review_frame_state,
        "lists": read_engine_lists_state.lists_frame_state,
        "registry_reads": lambda: read_engine_registry_reads_state.registry_reads_frame_state(root, args["subject"]),
        "drift": lambda: read_engine_drift_state.drift_frame_state(root),
        "episode": lambda: read_engine_episode_state.episode_frame_state(root),
        "map": lambda: read_engine_map_state.map_frame_state(root),
        "graph_context": lambda: read_engine_graph_context_state.graph_context_frame_state(root),
        "relation_suggest": lambda: read_engine_relation_suggest_state.relation_suggest_frame_state(root),
    }
    if operation == PLANS:
        # It reads the plans as records are read, so its state is of three parts.
        return read_engine_progress_state.frame_state(root, pending_saves=saves()), []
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
        search, files = read_door_search.frame_state(root) if searches else (None, [])  # first: the rest is proven by it
        return {**{part: parts[part]() for part in wanted}, **({"search": search} if searches else {})}, files
    except read_engine_search_state.OverlayMoved:
        raise Pass("vocabulary_moved") from None
    except connection.CollectionStoreError:
        raise Pass("store_closed") from None


def withheld(root: Path, answer: read_engine_client.EngineReply) -> list[str]:
    """The files that the reply came from and that may not leave now, each at the level that a search decides it at.
    Passes a reply that names a file without a record: nothing here could decide its release."""
    if _unrecorded(answer.reply, answer.records):
        raise Pass("unrecorded")
    return read_door_search.withheld(root, answer)


def _unrecorded(reply: Any, records: list[dict[str, Any]]) -> bool:
    held = {record["path"] for record in records}
    if isinstance(reply, list):
        # Links to suggest: each entry is a page.
        return not held.issuperset(_files(reply))
    if "rows" in reply:
        # A dataset. Its rows are the owner's own words, and all of them leave with their one file.
        return reply["path"] not in held
    if "tree" in reply:
        # An overview names a file by its place below the folder. The fragment of its record says that place.
        return not {json.loads(record["fragment"]) for record in records}.issuperset(_below(reply))
    if "source_excerpts" in reply:
        # A note to prepare names its Sources as a link does, and the pages that it could cite by their paths.
        return not {_linked(path) for path in held}.issuperset(map(_linked, _of_note(reply)))
    if "total_drifted" in reply:
        # It names a page by its reference alone, and counts those that it does not show.
        return len(held) < sum(reply[counted] or 0 for counted in ("total_drifted", "no_usable_title", "refused"))
    if "orphan_files" in reply:
        return not held.issuperset(_of_trash(reply))
    if "model_suggestions_available" in reply:
        return not held.issuperset(_of_relations(reply))
    return not held.issuperset(
        named for name, part in reply.items() if name not in _NO_FILE for named in _files(part))


def _below(overview: Mapping[str, Any]) -> Iterator[str]:
    """Each file that an overview names, by its place below the folder."""
    for folder in overview["tree"]:
        yield from (f"{folder['path']}/{name}" if folder["path"] else name for name in folder["sample_names"])
    for listed in ("largest", "oldest_unmodified"):
        yield from (entry["path"] for entry in overview[listed])
    for listed in ("zero_byte", "sync_conflicts"):
        yield from overview["junk"][listed]


def _of_note(prepared: Mapping[str, Any]) -> Iterator[str]:
    """Each page that a note to prepare names."""
    yield from prepared["suggested_sources"]
    yield from prepared["suggested_connections"]
    yield from (excerpt["path"] for excerpt in prepared["source_excerpts"])


def _of_trash(trash: Mapping[str, Any]) -> Iterator[str]:
    """Each file that the trash names. A folder in it is of no single page, as in a listing."""
    yield from trash["orphan_sidecars"]
    yield from trash["orphan_files"]
    for entry in trash["entries"]:
        yield entry["meta_path"]
        if entry["kind"] == "file":
            yield entry["trash_path"]
            yield from filter(None, (entry["original_path"],))


def _of_relations(suggested: Mapping[str, Any]) -> Iterator[str]:
    """Each page that a relation to suggest names."""
    for candidate in suggested["candidates"]:
        yield candidate["to"]
        if not candidate["from"].startswith(_DRAFT):
            yield candidate["from"]
        yield from _files(candidate["evidence"])


def _linked(path: str) -> str:
    """The path as a link spells it."""
    return path.removesuffix(".md")


def _files(part: Any) -> Iterator[str]:
    """Each file that this part of a reply names. A folder's entry says that it is one, and the place of a graph that no
    page has says so too."""
    if isinstance(part, Mapping):
        if part.get("type") != "directory" and not _missing(part):
            yield from (path for name in _NAMED if isinstance(path := part.get(name), str))
        for value in part.values():
            yield from _files(value)
    elif isinstance(part, list):
        for value in part:
            yield from _files(value)


def _missing(node: Mapping[str, Any]) -> bool:
    """Whether this is the place in a graph of a page that a link names and the vault lacks."""
    told = node.get("metadata")
    return isinstance(told, Mapping) and told.get("placeholder") is True
