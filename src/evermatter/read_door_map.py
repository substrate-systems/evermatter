"""What a read of the vault map asks of the read door beyond what a page read does (design D10 of
``move-the-evermatter-core-to-rust``).

The map is no page. It names many, and the engine sends a record of each page that a row speaks of: the row's own, the one
that its state quotes, and the one that lent it a date. The door decides the release of all of them.

The terminal filter takes no item of a view from the reply. It serves those that this request compiled
(``egress.guard_view_response``), and here the engine compiled them, so ``compiled`` keeps them for it.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from . import read_door, read_engine_client
from .read_door_serve import Pass


def asked(command: str, arguments: dict[str, Any]) -> bool:
    """Whether this is a read of the map. The parts of the map by topic and the profiles are the worker's."""
    return read_door.name_of(command, rest=False, page=arguments.get("path")) == read_door.MAP


def frame_state(root: Path) -> tuple[dict[str, Any], list[str]]:
    """The frame's ``state.view``, and the names of the files beside the store that the engine then reads."""
    from . import context_catalogue, context_views, read_engine_recall_state

    caller = context_views.CallerView.current(root)
    if context_catalogue.disabled() or not (
            caller.domains_admitted and caller.projects_admitted and caller.carriers_admitted and caller.homes_admitted):
        # Python then says that it has no map, or makes it without a registry that nobody can read now.
        raise Pass("surface")
    # A door stands in front of a service, and this process is none itself.
    view = read_engine_recall_state.map_frame_state(root, managed=True)
    return view, [*view["files"].values()]


def signature(root: Path) -> Callable[[str], str] | None:
    """What signs a next-page token of this vault, with the key that the worker keeps for it, or None when it cannot be
    read. The key itself stays in here. The door makes none: a vault without one has no token yet."""
    from . import context_catalogue, context_views

    try:
        with closing(sqlite3.connect(f"{context_catalogue.sidecar_path(root).resolve().as_uri()}?mode=ro", uri=True)) as held:
            row = held.execute("SELECT value FROM catalogue_meta WHERE key = 'continuation_secret'").fetchone()
    except sqlite3.Error:
        return None
    if row is None or not row[0]:
        return None
    return functools.partial(context_views._sign, str(row[0]).encode("ascii"))  # noqa: SLF001 - as the worker signs


def compiled(root: Path, answer: read_engine_client.EngineReply) -> None:
    """Keep the items of this reply for the filter. Passes a reply that names a page without a record of it: nothing here
    could decide its release. The same holds for an item without a page of its own, unless it is of a kind that has none:
    a topic, or a project that only the registry knows."""
    from . import context_views
    from .working_set_index import PROJECT_ANCHOR_KIND

    if any(not item.get("path") and item.get("kind") != context_views.KIND_TOPIC
           and item.get("anchor_kind") != PROJECT_ANCHOR_KIND for item in answer.reply["items"]):
        raise Pass("unrecorded")
    named = {place["path"] for item in answer.reply["items"] for place in (item, item.get("state") or {}) if place.get("path")}
    if not named.issubset(record["path"] for record in answer.records):
        raise Pass("unrecorded")
    context_views.keep_compiled(root, answer.reply)
