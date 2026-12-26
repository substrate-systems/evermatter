"""Coverage flags relative to the caller's view.

A flag that reports a derived structure as stale, lagging or incomplete flips on
any write, including a write to a page a restricted caller may not see. That
makes the flag a one-bit write signal. For such a caller, the lag counts only
when a path that changed since the structure's published generation is one the
caller may see (OpenSpec: bound-request-latency-across-surfaces, task 3.17).
The owner takes no part in this: its callers pass no `visible` and keep the
vault-wide flag.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import freshness

if TYPE_CHECKING:
    from .context_catalogue import ContextCatalogue
    from .working_set_index import WorkingSetIndex

log = logging.getLogger(__name__)

_Lag = Callable[..., frozenset[str] | None]

#: The most changed paths one request decides. Above it the lag is reported, so
#: a request's work follows the lag and never the vault. PROVISIONAL: a lag this
#: long is a burst that the publisher is already folding, and its reading is
#: stale for a caller who may see any of it; re-measure, don't hand-tune.
MAX_DECIDED_PATHS = 16

#: The same for the changed pages of a store, where one read says which of them stand and one read gives their scopes.
#: The read engine follows as many entries of the change log (`CHANGES` in `native/read-engine/src/recall/trail.rs`).
MAX_DECIDED_STORE_PAGES = 256

#: The faults already reported, by decision and exception class. A persistent fault
#: fails every request, so only the first of each class is logged. A duplicate from
#: two racing threads is harmless, so there is no lock.
_REPORTED_FAULTS: set[tuple[str, type[BaseException]]] = set()


def _report_fault(decision: str, error: Exception) -> None:
    """Warn once per process for each fault class that makes a decision report the lag.

    Reporting the lag is the safe answer, but it returns every restricted flag to
    the vault-wide one, which the operator would otherwise never see happen.
    """
    key = (decision, type(error))
    if key in _REPORTED_FAULTS:
        return
    _REPORTED_FAULTS.add(key)
    log.warning(
        "lag undecidable; reporting it: decision=%s exception=%s",
        decision,
        type(error).__name__,
        exc_info=error,
    )


def _fault_reports_the_lag(decide: _Lag) -> _Lag:
    """A fault in a lag decision is a lag the caller cannot rule out, so it reports it.

    The decision exists to quiet a flag, never to gate the response: raising out
    of it would turn a registry fault into a failed tool call, and the
    conservative answer (`None`) is the one an undecidable path already gets.
    """

    @functools.wraps(decide)
    def guarded(*args: Any, **kwargs: Any) -> frozenset[str] | None:
        try:
            return decide(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - a lag that cannot be decided is reported, as in `withheld_lag`
            _report_fault(decide.__name__, error)
            return None

    return guarded


def only_withheld(
    vault_root: Path,
    delta: Any,
    visible: Callable[[str], bool],
    *,
    pending: bool = False,
    withheld_before: Callable[[frozenset[str]], frozenset[str]] | None = None,
) -> bool:
    """Whether the lag `delta` names changes nothing this caller may see.

    `delta` is a registry delta (`freshness.delta_since` or `recall_delta_since`)
    from the structure's published generation. `visible` is the release decision
    the caller's request already uses (`egress.visible_page_filter`). With
    `pending`, the external events the registry has observed but not yet
    published count as lag too.

    `visible` keeps a path that is no longer a page, so a deleted page reads as
    one the caller may see. `withheld_before`, when given, names which of the
    deleted paths this caller's earlier verdict already held as withheld before
    the page left; the published structure never served such a page to this
    caller, so its leaving changes nothing the caller was shown.

    True only when the delta is bridged, small and made wholly of paths that
    `visible` rejects or `withheld_before` names. Every other case reports the
    lag: an unbridgeable delta says nothing about what changed, so the structure
    cannot be called complete.
    """
    return (
        withheld_lag(
            vault_root, delta, visible, pending=pending, withheld_before=withheld_before
        )
        is not None
    )


def consumer_lag_only_withheld(
    vault_root: Path,
    checkpoint: freshness.FreshnessCheckpoint,
    visible: Callable[[str], bool],
    *,
    pending: bool = False,
) -> bool:
    """`only_withheld` for a structure that trails the vault consumer registry's `checkpoint`.

    The delta is read here, so that a fault reading it reports the lag as well.
    """
    return consumer_withheld_lag(vault_root, checkpoint, visible, pending=pending) is not None


@_fault_reports_the_lag
def consumer_withheld_lag(
    vault_root: Path,
    checkpoint: freshness.FreshnessCheckpoint,
    visible: Callable[[str], bool],
    *,
    pending: bool = False,
    withheld_before: Callable[[frozenset[str]], frozenset[str]] | None = None,
) -> frozenset[str] | None:
    """The consumer lag's deleted paths that the supplied source proof already withheld."""
    return withheld_lag(
        vault_root, freshness.delta_since(vault_root, "vault", checkpoint), visible,
        pending=pending, withheld_before=withheld_before,
    )


def source_withheld_paths(
    vault_root: Path,
    visible: Callable[[str], bool],
    source_hashes: Mapping[str, str],
    *,
    recall_checkpoint: freshness.RecallFreshnessCheckpoint | None = None,
) -> frozenset[str]:
    """Read existing catalogue verdicts over these exact retained consumer bytes.

    Each scope uses its own checkpoint. A graph additionally supplies its
    vault recall checkpoint; checkpoint equality alone never proves its bytes.
    """
    from . import lexstore
    from .published_admission import admission_of

    admission = admission_of(visible)
    if admission is None or not source_hashes or len(source_hashes) > MAX_DECIDED_PATHS:
        return frozenset()
    view = lexstore._admitted_catalog_view(vault_root)
    owned = view is None
    if owned:
        view = lexstore.get_store(vault_root)._capture_read_view()
    if view is None:
        return frozenset()
    try:
        if recall_checkpoint is not None and view.checkpoints.get("vault") != recall_checkpoint:
            return frozenset()
        view.retain_withheld_verdicts(admission)
        return frozenset(
            path for scope, checkpoint in view.checkpoints.items()
            for path in view.published_withheld_paths(
                scope, checkpoint, admission, source_hashes.keys(), source_hashes=source_hashes,
            )
        )
    finally:
        if owned:
            view.close()


@_fault_reports_the_lag
def withheld_lag(
    vault_root: Path,
    delta: Any,
    visible: Callable[[str], bool],
    *,
    pending: bool = False,
    withheld_before: Callable[[frozenset[str]], frozenset[str]] | None = None,
) -> frozenset[str] | None:
    """`only_withheld`, naming what `visible` alone would have kept.

    `None` when the lag shows anything this caller may see. Otherwise the
    deleted paths that `visible` keeps and `withheld_before` proved withheld:
    a request that serves the structure as published must treat them as
    withheld, because `visible` cannot reject a path that is no longer a page.
    """
    if not delta.complete or getattr(delta, "requires_source_proof", False):
        return None
    paths = {*delta.changed, *delta.deleted}
    if pending:
        if freshness.external_pending_unscoped(vault_root):
            return None
        paths |= freshness.external_pending_paths(vault_root)
    if len(paths) > MAX_DECIDED_PATHS:
        return None
    deleted = set(delta.deleted) - set(delta.changed) if withheld_before is not None else set()
    proven: frozenset[str] | None = None
    held: set[str] = set()
    for path in paths:
        rel = freshness.registry_rel(vault_root, path)
        # A path that cannot be decided counts as visible: the truthful answer
        # when what the caller could have seen is unknown.
        if rel is None:
            return None
        if visible(rel):
            if path not in deleted:
                return None
            if proven is None:
                proven = withheld_before(_rels(vault_root, deleted))
            if rel not in proven:
                return None
            held.add(rel)
    return frozenset(held)


def _rels(vault_root: Path, paths: set[Any]) -> frozenset[str]:
    return frozenset(
        rel for path in paths if (rel := freshness.registry_rel(vault_root, path)) is not None
    )


def pending_only_withheld(
    vault_root: Path,
    visible: Callable[[str], bool],
) -> bool:
    """Whether every unrepaired external mark names only paths this caller may not see.

    Decided the way `withheld_lag` decides paths: an unscoped mark is a statement
    that the affected set is unknown, a mark that cannot be mapped to a decided
    path counts as visible, and a mark on a page the caller may see could move its
    read, so each reports the lag. A fault in the decision reports the lag too —
    the marks then count as naming something the caller may see.
    """
    try:
        if freshness.external_pending_unscoped(vault_root):
            return False
        paths = freshness.external_pending_paths(vault_root)
        if len(paths) > MAX_DECIDED_PATHS:
            return False
        for path in paths:
            rel = freshness.registry_rel(vault_root, path)
            if rel is None or visible(rel):
                return False
        return True
    except Exception as error:  # noqa: BLE001 - a lag that cannot be decided is reported, as in `withheld_lag`
        _report_fault("pending_only_withheld", error)
        return False


def plans_only_withheld(
    vault_root: Path, index: WorkingSetIndex, behind: Iterable[str], visible: Callable[[str], bool]
) -> bool:
    """Whether `index` has all that this caller may read of the Planning collections `behind` as the store has it now.

    So the answer is the same without the items that the caller may not read, whatever they are and however many.

    An item with a page of its own counts when `visible` admits that page, as the index has it or as it is now. A page
    that the vault does not hold does not count: `visible` keeps a path that is no page, and the commit that writes or
    takes a page moves the freshness key, so the pages' own lag tells of it. An item without a page counts when the
    store releases it to the caller. Of the plan itself the index has nothing: its page tells of a change there.
    """
    from . import plan_row_release, record_governance, working_set_index
    from .vault_store import read as store_read

    try:
        rows = getattr(visible, "plan_rows", None) or plan_row_release.PlanRowRelease(vault_root)
        # Without a record nothing says what the index has read, so each item that a plan holds is compared.
        read = index.plan_heads() or {}
        anchors = {row.anchor_id: row for row in index.anchors() if row.kind == working_set_index.PLAN_ANCHOR_KIND}
        for path in sorted(behind):
            changes = record_governance.stored_plan_changes(vault_root, path, read.get(path)) if visible(path) else None
            if changes is None:
                continue  # hidden from the caller, or gone from the store with all its items
            collection_id, items = changes
            had = {key: anchors.get(working_set_index.plan_anchor_id(path, key)) for key in items}
            readable: set[str] = set()
            unpaged: set[str] = set()
            for key, page in items.items():
                row = had[key]
                own = {one for one in (page, row.ref if row is not None and not row.row_ref else None) if one}
                if not own:
                    unpaged.add(key)
                elif any(store_read.holds_file(vault_root, one) and visible(one) for one in own):
                    readable.add(key)
            if unpaged:
                readable |= rows.readable(collection_id, frozenset(unpaged))
            versions = {key: row.source_signature.rpartition(":")[2] if row is not None else ""
                        for key, row in had.items() if key in readable}
            now = record_governance.stored_plan_items(vault_root, path, versions) if versions else {}
            for key, (_version, values) in now.items():
                # An item without values stands as the index has it, and an index holds no archived one.
                # nosemgrep: ep-word-literal -- lifecycle is Planning's fixed set, not a vocabulary
                if values is not None and (had[key] is not None or values.get("lifecycle") == "active"):
                    return False
        return True
    except Exception as error:  # noqa: BLE001 - a lag that cannot be decided is reported, as in `withheld_lag`
        _report_fault("plans_only_withheld", error)
        return False


def recall_lag_only_withheld(
    vault_root: Path,
    scope: str,
    built: freshness.RecallFreshnessCheckpoint | None,
    visible: Callable[[str], bool],
) -> bool:
    """Whether the index or the map published at recall checkpoint `built` trails only by what this caller may not see.

    Only a page that has a row there counts (`_shows_a_row`).

    The lag is read from the live registry and never walks. It counts as visible
    when `built` is unknown, the scope is not live, the access policy moved, or
    the delta is not bridged, because each leaves what changed unknown.
    """

    def withheld_before(paths: frozenset[str]) -> frozenset[str]:
        proven = None if built is None else _held_withheld(vault_root, scope, built, visible)
        return frozenset() if proven is None else proven(paths)

    return recall_withheld_lag(
        vault_root, scope, built, _shows_a_row(visible), withheld_before=withheld_before) is not None


def _shows_a_row(visible: Callable[[str], bool]) -> Callable[[str], bool]:
    """`visible` for the pages that the activation index and the context catalogue have a row of.

    Neither has one of a navigation page. Each command writes a line to the log page, which most readers may see. So
    a lag by that page would tell them of each change of a page that they may not see.
    """
    from . import working_set_index

    return lambda path: not working_set_index.is_navigation_page(path) and visible(path)


def _shows_any(visible: Callable[[str], bool], paths: list[str]) -> bool:
    """Whether the caller may see one of these pages. A filter that can decide a set decides them all at once."""
    from .published_admission import admission_of

    admission = admission_of(visible)
    if admission is None:
        return any(map(visible, paths))
    return any(allowed for allowed, _page_local in admission.decide_many(paths).values())


def store_lag_only_withheld(vault_root: Path, key: str, entry: str | None, visible: Callable[[str], bool]) -> bool:
    """`recall_lag_only_withheld` in a store, whose change log names the pages that changed since a recorded state.

    `key` is the freshness key that the structure recorded, with the log's `entry` beside it
    (`read.pages_changed_after`). The lag counts as visible when the parser or the access policy moved, or when the log
    names no pages, because each leaves what changed unknown.

    It also counts as visible when more than `MAX_DECIDED_STORE_PAGES` pages changed, navigation pages aside. So a burst
    of that many hidden changes is still told, until the background pass has folded it. Below that a decision costs at
    most the read of the log, one keyed read of the pages that still stand, one of their scopes, and one read of each
    page that has no stored facts to decide it by. A recall takes it for the index, for the map, and once more when the
    index moved while it read.

    A place that holds no page any more does not count by itself, since `visible` keeps such a path and so cannot tell
    whether this caller ever saw the page. A page that is moved counts by its new place, and a deleted one by its copy
    in the trash: a reader who could see it is told. Where neither shows, the reader is served no row of the page
    either: the anchors are compared with the store (`follow_the_vault`), and a caller's own release refuses a path that
    is no page.
    """
    from . import working_set_index, working_set_runtime
    from .vault_store import read as store_read

    try:
        live = working_set_runtime.name_lookup_stamp(store_read.recall_checkpoint(vault_root, "kb"))
        if key.partition(":parser:")[2] != live.partition(":parser:")[2]:
            return False
        changed = store_read.pages_changed_after(vault_root, key, entry)
        if changed is None:
            return False
        pages = sorted(path for path in changed if not working_set_index.is_navigation_page(path))
        if len(pages) > MAX_DECIDED_STORE_PAGES:
            return False
        stands = store_read.held_lookup(vault_root, pages)
        # None is for a path that the store does not serve, so only the disk knows it.
        return not _shows_any(visible, [
            path for path in pages
            if (store_read.holds_file(vault_root, path) if (held := stands(path)) is None else held)])
    except Exception as error:  # noqa: BLE001 - a lag that cannot be decided is reported, as in `withheld_lag`
        _report_fault("store_lag_only_withheld", error)
        return False


def catalogue_only_withheld(
    vault_root: Path, catalogue: ContextCatalogue, index: WorkingSetIndex, visible: Callable[[str], bool],
    *, registry_visible: bool,
) -> bool:
    """Whether the context catalogue is behind only by what this caller may not see.

    It can be behind by pages, by the collections of a store, whose commits move no freshness key, and by the project
    and plan anchors that it mirrors from `index`. Those are compared one by one, for a token moves with any of them.
    `registry_visible` says whether the caller is served the project anchors.

    The release check gives nobody a manifest whose file is not written yet, so there its refusal says nothing about the
    caller. There the store's own decision over the manifest counts (`preview.waiting_manifest_is_released`).
    """
    from . import (
        context_catalogue,
        find_corpus,
        record_governance,
        working_set_index,
        working_set_resolve,
        working_set_runtime,
    )
    from .collection_store import preview

    try:
        key, entry = catalogue.built_at()
        if not working_set_runtime.lag_is_withheld(vault_root, key, visible, entry=entry):
            return False
        if find_corpus.store_serves(vault_root):
            if not context_catalogue.fold_basis_holds(vault_root):
                return False
            behind = context_catalogue.pages_behind(vault_root, catalogue.collection_signatures())
            changed = [path for path, there in behind.items() if there]
            if any(map(visible, changed)) or any(
                preview.waiting_manifest_is_released(vault_root, path) is not False
                for path in sorted(record_governance.manifests_that_wait(vault_root, changed))
            ):
                return False
        if registry_visible and catalogue.project_registry_hash() != index.project_registry_hash():
            return False
        return not any(
            registry_visible if row.kind == working_set_index.PROJECT_ANCHOR_KIND
            else working_set_resolve.anchor_visible(row, visible)
            for row in catalogue.anchors_behind(index)
        )
    except Exception as error:  # noqa: BLE001 - a lag that cannot be decided is reported, as in `withheld_lag`
        _report_fault("catalogue_only_withheld", error)
        return False


@_fault_reports_the_lag
def recall_withheld_lag(
    vault_root: Path,
    scope: str,
    built: freshness.RecallFreshnessCheckpoint | None,
    visible: Callable[[str], bool],
    *,
    withheld_before: Callable[[frozenset[str]], frozenset[str]] | None = None,
) -> frozenset[str] | None:
    """`recall_lag_only_withheld`, with the deleted paths a verdict proved withheld (`withheld_lag`)."""
    current = freshness.live_recall_checkpoint(vault_root, scope)
    if built is None or current is None:
        return None
    # A policy change moves what every page releases, whichever pages were written.
    if (built.policy_version, built.access_policy_fingerprint) != (
        current.policy_version,
        current.access_policy_fingerprint,
    ):
        return None
    return withheld_lag(
        vault_root,
        freshness.recall_delta_since(vault_root, scope, built),
        visible,
        withheld_before=(withheld_before if withheld_before is not None
                         else _held_withheld(vault_root, scope, built, visible)),
    )


def _held_withheld(
    vault_root: Path,
    scope: str,
    built: freshness.RecallFreshnessCheckpoint,
    visible: Callable[[str], bool],
) -> Callable[[frozenset[str]], frozenset[str]] | None:
    """What the lexical catalogue's published verdicts already hold as withheld for this caller.

    Valid only while the catalogue is at `built`, which the proof itself
    re-checks. A caller that offers no admission identity has no published
    verdicts, so none of its deleted paths is proven.
    """
    from . import lexstore
    from .published_admission import admission_of

    admission = admission_of(visible)
    if admission is None:
        return None
    store = lexstore.get_store(vault_root)
    return lambda paths: store.published_withheld_paths(scope, built, admission, paths)
