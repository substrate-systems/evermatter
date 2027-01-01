"""State which relation line an accepted suggestion writes, as `src/note/accepted.rs` reads it.

A suggestion stands in an index beside the store, and what a person said of it in a file of its own. So this process finds
the suggestion, checks the request and chooses the line (`relation_queue.choose`), and the engine makes the edit, at the
revision of the store that the choice was made at. A request that Python refuses goes back to it, which words the refusal.
"""

from __future__ import annotations

import inspect
import os
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from . import page_ids, page_names, vault
from .cli_ops import OpError
from .collection_store import connection
from .save_state_rows import Unstated

#: How a save of the core names the call. The write door has no such operation: a typed tool makes the call, and names the
#: suggestion by an id that stands for the fields below.
OPERATION = "connections.accept_relation"
#: The arguments that the core takes. One more, such as a recorded decision on the vocabulary, keeps the save here.
FIELDS: tuple[str, ...] = ("ref", "path", "expected_hash", "expected_fingerprint", "why", "requested_relation")


def spelled(command: Any, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    """The call as an operation of the write door, or None for another one."""
    if command.name != "connect_memory" or arguments.get("operation") != "accept-relation":
        return None
    defaults = {name: field.default for name, field in inspect.signature(command.leaf).parameters.items()}
    given = {name: value for name, value in arguments.items()
             if name != "operation" and value is not None and value != defaults.get(name)}
    return {"operation": OPERATION, "arguments": given}


def at(vault_root: Path, call: Mapping[str, Any]) -> dict[str, dict[str, object]]:
    """The part for this call, by its name in the state, and nothing for another call."""
    if call.get("operation") != OPERATION:
        return {}
    from . import relation_queue, relation_registry

    asked = call["arguments"]
    if not {*asked} <= {*FIELDS}:
        raise Unstated
    judged = _judged(vault_root)
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        (revision,) = store.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        try:
            path = asked.get("path")
            choice = relation_queue.choose(
                vault_root, ref=asked["ref"], expected_hash=asked["expected_hash"], why=asked["why"],
                expected_fingerprint=asked["expected_fingerprint"],
                source_path=page_names.resolve_page(vault_root, path, field="path") if path else path,
                requested_relation=asked.get("requested_relation"))
        except (KeyError, ValueError, vault.VaultPathError, OpError) as error:
            raise Unstated from error
        row = store.execute("SELECT sha256 FROM store_pages WHERE path = ?", (choice.path,)).fetchone()
    if row is None or not page_ids.guard_matches(choice.expected_hash or "", row[0]):
        raise Unstated
    relation, to = choice.edge
    registry = relation_registry.load_registry(vault_root)
    return {"accept": {
        "revision": revision, "judged": judged, "path": choice.path, "sha256": row[0], "why": choice.why,
        "bullet": choice.bullet, "line": choice.line, "to": to, "relation": relation,
        "is_weak": registry.has(relation, "fallback") and not registry.is_bare(relation), "sensed": choice.sensed,
        **{name: choice.told[name] for name in ("ref", "fingerprint", "relation_label", "authored_label", "method")},
    }}


def stands(vault_root: Path, state: Mapping[str, Any]) -> bool:
    """Whether no person has said anything of a suggestion since the part of ``state`` was read, if it has one."""
    return "accept" not in state or state["accept"]["judged"] == _judged(vault_root)


def _judged(vault_root: Path) -> list[int] | None:
    """Which version of the file holds what people said of the suggestions. Each writer puts a new file in its place."""
    from . import review_state

    try:
        file = os.stat(review_state.state_path(vault_root))
    except FileNotFoundError:
        return None
    return [file.st_ino, file.st_mtime_ns, file.st_size]
