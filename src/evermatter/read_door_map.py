"""What a read of the vault map asks of the read door beyond what a page read does (design D10 of
``move-the-evermatter-core-to-rust``).

The map is no page. It names many, and the engine sends a record of each page that a row speaks of: the row's own, the one
that its state quotes, and the one that lent it a date. The door decides the release of all of them.

The terminal filter takes no item of a view from the reply. It serves those that this request compiled
(``egress.guard_view_response``), and here the engine compiled them, so ``compiled`` keeps them for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import read_engine_client
from .read_door_serve import Pass


def asked(command: str, arguments: dict[str, Any]) -> bool:
    """Whether this is a read of the map. The parts of the map by topic and the profiles are the worker's."""
    from . import context_views

    target = context_views.parse_view_ref(str(arguments.get("path") or "")) if command == "read_memory" else None
    return target is not None and target.kind == context_views.VIEW_MAP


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


def compiled(root: Path, answer: read_engine_client.EngineReply) -> None:
    """Keep the items of this reply for the filter. Passes a reply that names a page without a record of it: nothing here
    could decide its release."""
    from . import context_views

    named = {place["path"] for item in answer.reply["items"] for place in (item, item.get("state") or {}) if place.get("path")}
    if not named.issubset(record["path"] for record in answer.records):
        raise Pass("unrecorded")
    context_views.keep_compiled(root, answer.reply)
