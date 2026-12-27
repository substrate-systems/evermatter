"""The ``state.review.relations`` part of the read engine's frame: what the queue of relations to accept reads of the worker.

The engine holds no relation, label, field or limit of its own. Each value comes from the function or constant that
``relation_queue.build_queue`` and ``epistemic_graph.EpistemicGraphIndex.relation_review_batch`` use;
``native/read-engine/src/review/relations.rs`` names what it does with each.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Any

#: The makers of a candidate in their order. `relation_review_batch` spells them in its body (`method_order`). Its last
#: one, `retype`, proposes only while a model reads relations, and then the engine does not serve.
MAKERS = (
    "unit_relation_lift", "shared_open_question", "shared_resolution_target", "wikilink", "frontmatter_sources", "shared_sources",
)


def _caps() -> dict[str, int]:
    """The bounds that `relation_review_batch` puts on pages, items and rows."""
    from . import relation_queue

    items = min(64, max(0, relation_queue._DEFAULT_LIMIT_PER_PAGE))  # noqa: SLF001
    rows = min(64, max(1, items * 4))
    return {
        # `op_review_memory`'s limit without one, and the most pages of a reply.
        "default": 25,
        "pages": 50,
        # How many sources are looked at for each page of the reply, and at most.
        "per_page": 4,
        "sources": 200,
        "items": items,
        "rows": rows,
        # The rows of one maker for the whole batch, for each source.
        "branch": max(200, rows),
    }


def relation_queue_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The part for a request on the vault at `vault_root`, whose overlays the caller reads for `state.search` too."""
    from . import (
        epistemic_graph,
        layout,
        lifecycle_statuses,
        read_engine_queue_state,
        read_engine_relation_suggest_state,
        read_engine_search_state,
        read_engine_suggest_state,
        relation_queue,
        relation_registry,
        sensing_llm,
    )
    from .vocabulary import instances, registry

    root = Path(vault_root)
    overlays, registries = read_engine_relation_suggest_state._registries(root)  # noqa: SLF001
    part = {
        "overlays": overlays,
        # A page in the folder that a move left behind stands under two paths for the access file.
        "served": not layout.former_folder(),
        "graph_on": epistemic_graph.graph_enabled(),
        # A model's readings add candidates and options that stay with Python.
        "sensing": bool(sensing_llm.active_instruments()),
        # `effective_state` counts days by the local clock where its caller names no day.
        "today": dt.date.today().isoformat(),
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "caps": _caps(),
        "makers": list(MAKERS),
        "review": relation_queue.RELATION_REVIEW_PREFIX,
        "unstated": relation_queue.UNSTATED_RELATION_ROUTE,
        # The plain link is a literal of the maker that reads the links of a text.
        "link": "links_to",
        "generic": relation_registry.generic_relation_key(),
        "public": instances.PUBLIC_INSTANCE,
        # `lifecycle_statuses.canonical_class`, which alone classifies a page whose own registries are not there.
        "canonical": {
            key: str(entry.attributes["class"]) for key, entry in registry.load(lifecycle_statuses.SPEC, None).entries.items()
        },
        "decisions": read_engine_queue_state._decisions(root),  # noqa: SLF001
        "pages": read_engine_queue_state._pages(root),  # noqa: SLF001
        "rules": read_engine_queue_state._activation(root),  # noqa: SLF001
        "graph": registries["graph"],
        "menu": registries["menu"],
    }
    if overlays != read_engine_search_state._overlays(root):  # noqa: SLF001
        raise read_engine_search_state.OverlayMoved("a vocabulary overlay changed during the read")
    return part


def review_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.review`` for the mode `relation-queue`."""
    from . import read_engine_review_state

    return {**read_engine_review_state.review_frame_state(), "relations": relation_queue_frame_state(vault_root)}
