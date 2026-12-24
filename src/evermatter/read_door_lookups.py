"""What a lookup asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

The lookups are the rare reads (``read_door.LOOKUPS``): a folder, a dataset, how a page is connected, which Sources hold a
web address, what a review finds, and a note prepared from its Sources. The engine answers them as the command's own
function does, and takes that function's arguments.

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

from . import read_door_search, read_engine_client
from .read_door_serve import _OPERATIONS, Pass

#: The operations of ``connect_memory`` that the engine answers as connections.
_CONNECTIONS = ("inbound-links", "resolve-entity", "resolve-relation")  # nosemgrep: ep-word-set -- this tool's own operation names
#: What ``connect_memory`` does when no operation is named. The engine answers it as it prepares a note.
_LINKS = "suggest-links"
#: How a page or a subject changed, as ``review_memory`` tells it.
_HISTORY = "evolution"
#: What the background worker proposes, as ``review_memory`` lists it.
_UPKEEP = "upkeep"
#: The modes of ``review_memory`` that the engine answers. The other lists join them once the engine has them.
_REVIEWS = ("provenance", _HISTORY, _UPKEEP)  # nosemgrep: ep-word-set -- this tool's own mode names
#: The operations that read the rows which a search reads. The review of a history does so too.
_SEARCHING = ("connect", "suggest")  # nosemgrep: ep-word-set -- the engine's own operation names
#: The parts of a reply in which a path is the caller's own word, or a name that Evermatter reads no file by.
_NO_FILE = ("context", "diagnostics")  # nosemgrep: ep-word-set -- the replies' own closed field names


def question(command: str, given: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The engine's operation for this lookup, and its arguments: those that the caller ``given`` beside the tool's own
    defaults. Passes a lookup that the engine refuses whatever the vault holds."""
    if command == "connect_memory":
        asked = given.get("operation", _LINKS)
        if asked == _LINKS:
            # The engine tells the links of a page from a note to prepare by this word.
            return "suggest", {**given, "operation": _LINKS}
        if asked not in _CONNECTIONS:
            raise Pass("args_unported")
    elif command == "review_memory" and given.get("mode") not in _REVIEWS:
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
    }
    searches = operation in _SEARCHING or args.get("mode") == _HISTORY
    try:
        search, files = read_door_search.frame_state(root) if searches else (None, [])
        return {operation: parts[operation](), **({"search": search} if searches else {})}, files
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


def _linked(path: str) -> str:
    """The path as a link spells it."""
    return path.removesuffix(".md")


def _files(part: Any) -> Iterator[str]:
    """The path of each entry in this part of a reply that is of a file. A folder's entry says that it is one."""
    if isinstance(part, Mapping):
        if isinstance(path := part.get("path"), str) and part.get("type") != "directory":
            yield path
        for value in part.values():
            yield from _files(value)
    elif isinstance(part, list):
        for value in part:
            yield from _files(value)
