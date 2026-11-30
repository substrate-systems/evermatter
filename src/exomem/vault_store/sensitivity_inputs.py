"""Load the canonical inputs to one slice of sensitivity recomputation."""

from __future__ import annotations

import json
from collections.abc import Sequence, Set
from pathlib import Path
from sqlite3 import Connection

from .. import epistemic_graph, note_types, semantic_index
from ..vocabulary import instances
from . import derivation, page_lifetimes, sensitivity_flow, sensitivity_legacy


def load_pages(
    conn: Connection, root: Path, identities: Sequence[str], selection: instances.DefinitionsSelection, *,
    bound: Set[str], type_basis: note_types.Basis | None = None,
) -> dict[str, sensitivity_flow.Page]:
    """Load input pages using completed binding slices from the same canonical snapshot."""
    if len(identities) > derivation.BATCH_PAGES:
        raise ValueError("A sensitivity input batch exceeds the store's page limit.")
    lifetimes = page_lifetimes.by_identity(conn, identities)
    raw = dict(conn.execute(
        "SELECT held.path, held.body FROM json_each(?) AS wanted "
        "CROSS JOIN store_pages AS held ON held.path = wanted.value",
        (json.dumps([page.path for page in lifetimes.values()
                     if page.path is not None and page.identity not in bound
                     and epistemic_graph._is_graph_page(page.path)]),),
    ))
    # A page's classes are server state, so they read the owner's note types. Share one basis across a run: a
    # basis per page would reload the stored type registry once for every page.
    type_basis = type_basis or epistemic_graph.producer_type_basis(root)
    return {identity: _class_input(root, page, identity in bound, raw, selection, type_basis)
            for identity, page in lifetimes.items()}


def _class_input(
    root: Path, page: page_lifetimes.Lifetime, bound: bool, raw: dict[str, bytes],
    selection: instances.DefinitionsSelection, type_basis: note_types.Basis,
) -> sensitivity_flow.Page:
    stamp = page.stamp
    if page.path is None:
        return sensitivity_flow.Page(stamp)
    if not epistemic_graph._is_graph_page(page.path):
        return sensitivity_flow.Page(stamp, unresolved=True)
    if bound:
        try:
            fields = json.loads(page.frontmatter_json) if page.frontmatter_json is not None else {}
        except ValueError:
            return sensitivity_flow.Page(stamp, unresolved=True)
        local = sensitivity_legacy.local_fields(root, fields) if isinstance(fields, dict) else None
        return sensitivity_flow.Page(stamp, *local) if local is not None else sensitivity_flow.Page(stamp, unresolved=True)
    if page.path not in raw:
        return sensitivity_flow.Page(stamp, unresolved=True)
    try:
        state = semantic_index.current_parent_index_state(
            root, page.path, source=raw[page.path].decode("utf-8"), owner_type_basis=type_basis,
        )
    except UnicodeError:
        return sensitivity_flow.Page(stamp, unresolved=True)
    classes = sensitivity_legacy.classes_for_unbound_page(root, state, selection)
    return (sensitivity_flow.Page(stamp, own=classes.effective) if classes is not None
            else sensitivity_flow.Page(stamp, unresolved=True))
