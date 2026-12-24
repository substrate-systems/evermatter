"""What a lookup asks of the read door beyond what every read does (design D10 of ``move-the-evermatter-core-to-rust``).

The lookups are the rare reads (``read_door.LOOKUPS``): a folder, a dataset, how a page is connected, and which Sources
hold a web address. The engine answers them as the command's own function does, and takes that function's arguments.

Some of what a lookup says is of no single page: the name of a folder, a count over a tree, that nothing was found. No
record can stand for it. The engine serves a lookup only to an owner who reads the whole vault, so the vault's governance
decides the release of these parts, and the door compares it again before the reply leaves (``read_door_serve._recheck``).
A file that the reply names is decided by its record on top of that, and ``withheld`` passes a reply without one.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from . import read_door_search, read_engine_client
from .read_door_serve import Pass

#: The operations of ``connect_memory`` that the engine answers.
_CONNECTIONS = ("inbound-links", "resolve-entity", "resolve-relation")  # nosemgrep: ep-word-set -- this tool's own operation names
#: The parts of a reply in which a path is the caller's own word, or a name that Evermatter reads no file by.
_NO_FILE = ("context", "diagnostics")  # nosemgrep: ep-word-set -- the replies' own closed field names


def known_refusal(arguments: dict[str, Any]) -> str | None:
    """Why the engine refuses this lookup whatever the vault holds, or None. Only the connections have operations."""
    return None if arguments.get("operation", _CONNECTIONS[0]) in _CONNECTIONS else "args_unported"


def frame_state(command: str, root: Path) -> tuple[dict[str, Any], list[str]]:
    """The parts of the frame's ``state`` for this lookup beside ``state.read``, and the names of the files beside the
    store that the engine then reads."""
    from . import (
        read_engine_address_state,
        read_engine_browse_state,
        read_engine_connect_state,
        read_engine_dataset_state,
        read_engine_search_state,
    )
    from .collection_store import connection

    try:
        if command == "browse_memory":
            return {"browse": read_engine_browse_state.browse_frame_state(root)}, []
        if command == "query_dataset":
            return {"dataset": read_engine_dataset_state.dataset_frame_state(root)}, []
        if command == "inspect_source_url":
            return {"address": read_engine_address_state.address_frame_state(root)}, []
        # The connections read the rows that a search reads.
        search, files = read_door_search.frame_state(root)
        return {"search": search, "connect": read_engine_connect_state.connect_frame_state(root)}, files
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


def _unrecorded(reply: Mapping[str, Any], records: list[dict[str, Any]]) -> bool:
    held = {record["path"] for record in records}
    if "rows" in reply:
        # A dataset. Its rows are the owner's own words, and all of them leave with their one file.
        return reply["path"] not in held
    if "tree" in reply:
        # An overview names a file by its place below the folder. The fragment of its record says that place.
        return not {json.loads(record["fragment"]) for record in records}.issuperset(_below(reply))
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
