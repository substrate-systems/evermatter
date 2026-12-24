"""The one list of derived stores that a removal cleans, for a whole Source and for a statement.

``index_rows`` runs the index fan-out, which every write already uses. ``STORES`` holds each derived store that the
fan-out does not reach, because it follows the vault on a later read or tick. A cleaner deletes at once, so no caller
waits for that tick. A cleaner may run again and then finds nothing to do.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from . import (
    artifact_role_state,
    brief_watermarks,
    claims,
    context_catalogue,
    dataset_values,
    deferred_index,
    dreamer_store,
    due_state,
    entity_evidence,
    epistemic_graph,
    graph_sync,
    index_paths,
    index_sync,
    lexstore,
    memory_refs,
    read_door_shadow,
    sensed_model,
    served_context,
    sidecar_store,
    state_paths,
    vault,
    working_set_heat,
    working_set_index,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Removal:
    """What a removal changed: pages by path, and a test for text that must not stay (held in memory only)."""

    root: Path
    paths: tuple[str, ...]
    holds: Callable[[str], bool] = field(default=lambda _text: False, repr=False)

    def present(self) -> list[str]:
        return [path for path in self.paths if (self.root / path).is_file()]

    def gone(self) -> list[str]:
        return [path for path in self.paths if not (self.root / path).is_file()]

    def mentions(self, text: str) -> bool:
        return any(path in text for path in self.paths) or self.holds(text)


def index_rows(removal: Removal) -> index_sync.IndexSyncReport | None:
    """Drop every index row of the pages, then index those that still exist from their current bytes."""
    if not removal.paths:
        return None
    report = index_sync.delete_after_remove(removal.root, list(removal.paths))
    _drop_other_vector_spaces(removal)
    present = removal.present()
    if present:
        index_sync.upsert_after_write(removal.root, [removal.root / path for path in present])
    return report


def _drop_other_vector_spaces(removal: Removal) -> None:
    """The fan-out reaches the serving embedding file only; a file of another vector space holds the same text."""
    from . import embeddings

    for path in index_paths.every_sidecar_path(removal.root):
        index = embeddings.get_embedding_index(removal.root)
        index.purge_paths_if_present(list(removal.paths), connection_path=path)
        index.restart_path_logs(connection_path=path)


def graph_rows_dropped(removal: Removal) -> bool:
    """Whether the stored graph keeps only current versions of the pages and names none that is gone."""
    root = removal.root
    for path in removal.paths:
        versions = epistemic_graph.page_versions(root, path)
        if versions is None:
            return False
        current = set()
        if (root / path).is_file():
            current = {vault.content_hash(vault.read_guarded_text(root, root / path)[0])}
        if versions - current:
            return False
    return all(graph_names_dropped(root, path) for path in removal.gone())


def graph_names_dropped(root: Path, path: str) -> bool:
    """Whether no queued repair and no handoff record of the graph names a page that is gone.

    The handoff record names the last write's pages. Once the graph acknowledges it, this call replaces it with a
    record of no page, and the drain's acknowledgement of that one carries the name out of the graph.
    """
    if deferred_index.snapshot_graph(root, paths={path}):
        return False
    registered = graph_sync.read_checkpoint(root)
    built = graph_sync.acknowledged_checkpoint(root)
    if registered is None:
        return built is None
    if path in registered.created_paths or any(name == path for name, _hash in registered.paths):
        try:
            graph_sync.forget_settled_path(root, path)
        except (OSError, graph_sync.GraphRebuildRegistrationError):
            pass  # The record stays as it was; a later call tries again.
        return False
    # The graph stores the registered record only once a build covers it; an absent graph stores none.
    if built is None:
        return not epistemic_graph.sidecar_path(root).exists()
    return built.covers(registered)


def heat_state(root: Path, path: str) -> str:
    """Purge one page's working-set heat: ``acknowledged``, ``pending``, ``heat_disabled`` or ``heat_unreadable``."""
    if working_set_heat.holds(root, path):
        working_set_heat.purge(root, [path])
    held = working_set_heat.holds(root, path)
    if held is None:
        return "heat_disabled" if working_set_heat.disabled() else "heat_unreadable"
    return "pending" if held else "acknowledged"


def _sensed_model(removal: Removal) -> bool:
    sensed_model.forget_pages(removal.root, removal.paths, removal.mentions)
    return True


def _dataset_values(removal: Removal) -> bool:
    dataset_values.forget_paths(removal.root, removal.paths)
    return True


def _entity_evidence(removal: Removal) -> bool:
    entity_evidence.forget_paths(removal.root, removal.paths)
    return True


def _context_lists(removal: Removal) -> bool:
    return context_catalogue.settle_removal(removal.root)


def _due_list(removal: Removal) -> bool:
    artifact_role_state.forget_paths(removal.root, removal.paths, removal.mentions)
    if not due_state.forget_mentions(removal.root, removal.mentions):
        return False
    due_state.refresh_after_writes(removal.root, [due_state.PageWrite(path) for path in removal.present()])
    return True


def _dreamer(removal: Removal) -> bool:
    dreamer_store.forget_pages(removal.root, removal.paths, removal.present(), removal.mentions)
    return True


def _served_reads(removal: Removal) -> bool:
    """Rows about single reads: what was asked, what was served and how far a view was read. Each is disposable."""
    for path, tables in (
        (state_paths.vault_state_dir(removal.root) / read_door_shadow.SIDECAR_NAME, ("reads",)),
        (served_context.sidecar_path(removal.root), ("served_context", "catalogue_offers", "skill_invocations")),
        (brief_watermarks.sidecar_path(removal.root), ("brief_watermarks",)),
    ):
        if path.exists():
            with closing(sqlite3.connect(path, timeout=5.0)) as conn, conn:
                sidecar_store.delete_rows_that(conn, tables, removal.mentions)
    return True


def _rebuild_leftovers(removal: Removal) -> bool:
    found = [lexstore.discard_leftovers(removal.root), epistemic_graph.discard_leftovers(removal.root)]
    return all(found)


REBUILDS = "rebuild_leftovers"
#: Each derived store outside the index fan-out, by the name that a report gives it.
STORES: tuple[tuple[str, Callable[[Removal], bool]], ...] = (
    ("sensed_model", _sensed_model),
    ("dataset_values", _dataset_values),
    ("entity_evidence", _entity_evidence),
    ("context_lists", _context_lists),
    ("dreamer", _dreamer),
    ("due_list", _due_list),
    ("served_reads", _served_reads),
    (REBUILDS, _rebuild_leftovers),
)


def files(root: Path) -> list[Path]:
    """The database file of every derived store that holds text or paths of the vault."""
    return [
        lexstore.lexical_path(root), *index_paths.every_sidecar_path(root), index_paths.clip_sidecar_path(root),
        claims.sidecar_path(root), epistemic_graph.sidecar_path(root), memory_refs.sidecar_path(root),
        deferred_index.store_path(root), working_set_heat.sidecar_path(root), sensed_model.projection_path(root),
        dataset_values.store_path(root), entity_evidence.store_path(root), working_set_index.sidecar_path(root),
        context_catalogue.sidecar_path(root), dreamer_store.sidecar_path(root), artifact_role_state.store_path(root),
        state_paths.vault_state_dir(root) / read_door_shadow.SIDECAR_NAME, served_context.sidecar_path(root),
        brief_watermarks.sidecar_path(root),
    ]


def clean_stores(removal: Removal, done: Iterable[str] = ()) -> dict[str, bool]:
    """Run each cleaner that is not in ``done``: True when the store holds nothing of the removal any more.

    A store that is busy or unreadable is False and not an error: the caller names it as open and calls again.
    """
    finished = set(done)
    result: dict[str, bool] = {}
    for name, clean in STORES:
        if name in finished:
            result[name] = True
            continue
        try:
            result[name] = clean(removal)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            # The type only: a store's message can quote the row that it failed on.
            log.warning("derived store %s could not be cleaned (%s)", name, type(error).__name__)
            result[name] = False
    return result
