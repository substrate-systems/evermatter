"""Cleans everything the memory builds from pages and rows: each search store and every other derived store.

The pages are cut before this runs. The order here is what keeps a builder that read a page before the cut from
publishing it afterwards: first the retirement generation moves, then each store drops its rows under its own write
lock, where a builder checks that generation, and then the pages that still exist are indexed from their new text.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .. import derived_cleaners, index_sync, lexstore, privacy_log, reserved_paths, source_custody
from ..cli_ops import OpError
from . import compaction
from .progress import Progress
from .report import Outcome
from .wordings import Wordings

_CLEANED, _INDEXED = "built_data_done", "built_data_indexed"


def clean(
    root: Path, paths: Iterable[str], wordings: Wordings, *, progress: Progress
) -> list[Outcome]:
    """Clean every derived store of these cut, renamed or deleted pages; call again until each outcome is `done`.

    ``paths`` names each changed page by its old path and by its new one. The caller holds the memory's write
    boundary.
    """
    with privacy_log.withholding(wordings.holds):
        return _clean(Path(root), paths, wordings, progress)


def _clean(root: Path, paths: Iterable[str], wordings: Wordings, progress: Progress) -> list[Outcome]:
    removal = derived_cleaners.Removal(root, tuple(sorted(set(paths))), wordings.holds)
    if not source_custody.advance_retirement_generation(root):
        return [Outcome("search data", "open", "the state folder must be writable")]
    done: list[str] = [*progress.get(_CLEANED, ())]
    outcomes = _index(removal, progress)
    stores = derived_cleaners.clean_stores(removal, done)
    progress.put(_CLEANED, [*done, *(name for name, clean_now in stores.items() if clean_now and name not in done)])
    outcomes += [_outcome(name, clean_now, "the store is busy; call again") for name, clean_now in stores.items()]
    outcomes.append(_heat(removal))
    outcomes.append(_outcome("change_logs", _change_logs(root), "a log of changed pages is in use; call again"))
    # Last: a file that is rewritten before its rows go would keep them.
    waiting = compaction.compact_all(derived_cleaners.files(root))
    outcomes += [Outcome(f"file {name}", "open", "a reader still uses the old file; call again") for name in waiting]
    return outcomes


def _outcome(name: str, clean_now: bool, need: str) -> Outcome:
    return Outcome(name, "done") if clean_now else Outcome(name, "open", need)


def _index(removal: derived_cleaners.Removal, progress: Progress) -> list[Outcome]:
    if not progress.get(_INDEXED):
        report = derived_cleaners.index_rows(removal)
        if report is not None and any(not _dropped(item) for item in report.components):
            return [Outcome("search_index", "open", "the index must run; call again")]
        progress.put(_INDEXED, True)
    graph = derived_cleaners.graph_rows_dropped(removal)
    return [Outcome("search_index", "done"), _outcome("links_map", graph, "the links map must take the change over")]


def _dropped(item: index_sync.IndexComponentOutcome) -> bool:
    """Whether one index dropped the rows. The links map proves it on its own; the vectors go before any model runs."""
    if item.component in ("epistemic_graph", "clip"):
        return True
    if item.component == "embeddings":
        return item.outcome != "failed"
    return item.outcome in ("completed", "not_required")


def _heat(removal: derived_cleaners.Removal) -> Outcome:
    """The usage counts name pages by path only, so only a page that is gone or renamed leaves them."""
    states = {derived_cleaners.heat_state(removal.root, path) for path in removal.gone()}
    if states <= {"acknowledged"}:
        return Outcome("usage_counts", "done")
    return Outcome("usage_counts", "open", "the usage counts must be readable and switched on")


def _change_logs(root: Path) -> bool:
    try:
        return reserved_paths.forget_identity_changes(root) and lexstore.restart_change_journal(root)
    except OpError as error:
        if error.code != "MUTATION_BUSY":
            raise
        return False
