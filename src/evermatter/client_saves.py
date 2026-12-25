"""The client saves that the worker's store thread owes, told to a read door (design D10 of ``move-the-evermatter-core-to-rust``).

A read waits for the saves of its own login, so that a caller never reads rows without what it just sent. The worker
keeps those saves in its store thread's queue (``StoreServer._own_writes``), which another process cannot see. So
while a door is supervised, the worker writes the owed saves to one file of the vault's runtime folder each time they
change, and the door looks there before the engine reads.

The file names nobody: a login and a client are digests, and a collection is its id, or null for a save that named
it otherwise and so may change any. An absent file is unknown, never none.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

from . import read_door, runtime_state


class Save(NamedTuple):
    """One owed save as `runtime._same_writer` and `runtime._may_share_collection` compare it."""

    connection: str | None
    client: str
    collection: str | None


def _digest(value: Any) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def save(connection: Any, client: Any, collection: Any) -> Save:
    """A save, or a read, of the login ``connection`` through ``client`` that names ``collection``."""
    from .memory_refs import normalize_id

    return Save(None if connection is None else _digest(connection), _digest(client), normalize_id(collection))


def told() -> bool:
    """Whether this process is a worker whose service manager supervises a door."""
    return bool(os.environ.get(read_door.CONTROL_ENV)) and not read_door.in_door()


def publish(vault_root: os.PathLike[str] | str, owed: Iterable[Save]) -> None:
    """Write what the store thread owes now. Does nothing in a worker without a runtime directory."""
    target = runtime_state.vault_file(runtime_state.SAVES_FILE, vault_root, create=True)
    if target is not None:
        runtime_state.replace(target, list(owed))


def owed(vault_root: os.PathLike[str] | str) -> list[Save] | None:
    """What the worker owes now, or None when it is unknown."""
    target = runtime_state.vault_file(runtime_state.SAVES_FILE, vault_root)
    try:
        return None if target is None else [Save(*entry) for entry in json.loads(Path(target).read_bytes())]
    except (OSError, TypeError, ValueError):
        return None
