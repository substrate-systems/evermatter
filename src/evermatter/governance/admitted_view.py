"""The admitted view: what one request may release, decided once and handed to the governed page views as data.

OpenSpec join-page-visibility-in-the-store, D5. A request owns one view. It is built on the first governed
statement, from the snapshot that statement reads, and it holds no caller verdict beyond the request: the
request's end closes it, and the next request decides again.

The view hands SQL three things, and SQL decides every common row from them with index probes:

- `fill`, the level of every page when the caller needs no per-page decision: full for an unfiltered caller,
  none for a withheld one or while the tombstone state cannot be read; None otherwise;
- `sets`, the level of each stored scope set, decided once for each distinct set (`egress.scope_set_level`);
- `over`, the level of each page that the caller's standing decides outright, and that replaces whatever its row
  says: a tombstone (none, for every caller, the unfiltered owner included) and a named exception, which the
  per-path chain decides before the first governed statement (D4): a page with no simple facts, a failed
  intent, a page that an active session grant of the caller names, or, for a caller that something can be
  withheld from, a captured Markdown file that the page beside it withholds.

A page with a current row takes its set's level. A simple page whose row fails only the epoch check takes the
stale route (D4): Python evaluates its stored subject under the current policy, once for each distinct
subject, and `stale_level` decides the resulting scope set once for each distinct set. Any other page has no
answering row and no named exception: it is absent, at level 0.

For a caller that something can be withheld from (`egress.caller_restricted`), a page that
`_access.yaml` excludes is at level 0 whatever its row or an override says (`excludes`,
`recall_excluded`). So every governed view and page cut reads it as absent, like a page that a rule
withholds.

A page cut (D9) outlives its request only in `_KEPT_CUTS`, whose key holds every input that the cut's statement
reads: the store file and its rows at one stamp, the levels that the view decided from them, what
the stale route decides a stored subject from, and the access file that the exclusion comes from.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .. import access, state_paths
from ..preserve import MARKDOWN_NOTES_SUFFIX, markdown_originals
from . import egress, lifecycle, membership, page_admission, scope_sets, trusted_views
from .principal import RequestPrincipal, effective_principal

if TYPE_CHECKING:
    import sqlite3

    from .policy import Policy


@dataclass(frozen=True, slots=True)
class PageCut:
    """The stored pages that one floor of a request's view admits, and a digest of their paths (D9).

    A sidecar reader, which no governed view reaches, takes the cut in place of a decision for each page that the
    store owns. The digest names the set's content and never the caller, so two callers with one cut share what a
    reader keeps for it.
    """

    paths: frozenset[str]
    # The digest sorts the whole set, so it stays lazy; only that private cache may change after construction.
    _digest: str | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def digest(self) -> str:
        """The digest of the paths, computed on first use: it sorts the whole set, and only a sidecar reader keys on
        it (`vault_store.read.SidecarCut`). Two threads that race compute the same text."""
        digest = self._digest
        if digest is None:
            text = "\0".join(sorted(self.paths)).encode("utf-8", "surrogatepass")
            digest = hashlib.blake2b(text, digest_size=16).hexdigest()
            object.__setattr__(self, "_digest", digest)
        return digest


#: Page cuts kept across requests: (vault, store file, store stamp, epoch, fill, set levels, overrides, stale route's caller) ->
#: the cut of each floor. The cuts' statement reads the store's rows, the view's four values and, on the stale route,
#: the policy that the epoch digests and the caller's terms of `egress.scope_set_level`. Where it
#: leaves out what the access file excludes, the key ends with that file's fingerprint. So a caller
#: whose levels change, a commit, a scope-set pass batch and an edited exclusion each read cuts of
#: their own. Each entry holds path sets the size of the
#: vault (the floors share their path strings), so the memo keeps the few that the callers of one process take.
_KEPT_CUTS: OrderedDict[tuple, dict[str, PageCut]] = OrderedDict()
_KEPT_CUTS_MAX = 8
_KEPT_CUTS_LOCK = threading.Lock()


def forget_cuts(vault_root: Path | None = None) -> None:
    """Release the kept cuts of the vault at `vault_root`, or of every vault; the next request reads its cut again."""
    with _KEPT_CUTS_LOCK:
        if vault_root is None:
            _KEPT_CUTS.clear()
            return
        # A key holds the root as its request named it, and a caller may name another spelling of the same vault.
        root = Path(vault_root).resolve()
        for key in [key for key in _KEPT_CUTS if Path(key[0]).resolve() == root]:
            del _KEPT_CUTS[key]


def described_captures(conn: sqlite3.Connection) -> frozenset[str]:
    """The stored captured Markdown files that have a page beside them, at `conn`'s snapshot."""
    pages = trusted_views.source(conn, "store_pages")
    beside = conn.execute(
        f"SELECT path FROM {pages} WHERE path LIKE '%.md.md' OR path LIKE ?1", ("%" + MARKDOWN_NOTES_SUFFIX,),  # noqa: S608
    )
    files = {path for (page,) in beside for path in markdown_originals(page) if membership.is_captured_text(path)}
    if not files:
        return frozenset()
    return frozenset(path for (path,) in conn.execute(
        f"SELECT path FROM {pages} WHERE path IN (SELECT value FROM json_each(?1))", (json.dumps(sorted(files)),)  # noqa: S608
    ))


class AdmittedViewUnbuilt(RuntimeError):
    """A governed statement ran before its view was built, or after its request ended."""


class AdmittedViewCallerChanged(AdmittedViewUnbuilt):
    """A governed statement ran for another caller than the one the request's view was built for."""


class AdmittedView:
    """One request's admitted view, built lazily on the connection that reads the request's snapshot."""

    def __init__(self, root: Path, *, caller: RequestPrincipal | None = None) -> None:
        self._root = Path(root)
        self._expected_caller = caller
        self._lock = threading.RLock()
        self._built = False
        self._epoch = ""
        self._fill: int | None = None
        self._sets = "{}"
        self._over = "{}"
        #: The paths that `_over` names.
        self._overridden: Collection[str] = frozenset()
        self._basis: egress.ReleaseBasis | None = None
        self._header: tuple | None = None
        self._assigner = None
        self._stale_levels: dict[frozenset[str], int] = {}
        #: The level of each stale page that a statement asked for, by the three inputs it depends on (`stale_level`).
        self._judged: dict[tuple[str, str, str | None], int] = {}
        self._indexable = None
        #: The fingerprint of the access file when it excludes something from this caller, or None.
        self._access: str | None = None
        self._excluded: dict[str, bool] = {}
        self._lookups: dict = {}
        #: The page cut of each floor read so far, kept until the request ends (`cut`).
        self._cuts: dict[str, PageCut] = {}
        #: The caller the view was built for; None for the system view, which answers alike for every caller.
        self._who: RequestPrincipal | None = None
        #: False when the caller is withheld nothing, so classes that the store cannot prove decide no page.
        self._classes_decide = True

    @classmethod
    def system(cls, root: Path) -> AdmittedView:
        """The view of a background builder: every page at full level, no tombstone and no recall exclusion.

        What a builder builds is caller-independent, so the path that serves it must still filter.
        """
        view = cls(root)
        view._fill = egress.LEVEL_FULL
        view._built = True
        return view

    def ensure_built(self, conn: sqlite3.Connection) -> None:
        """Decide the caller's standing and its overrides from `conn`'s snapshot, once for the request.

        Built outside any statement: the per-path chain it runs for the exceptions opens its own reads, and
        a failure leaves the view unbuilt, so a governed statement fails and never answers from half a view.
        """
        with self._lock:
            if self._built:
                return
            if self._expected_caller is not None and effective_principal() != self._expected_caller:
                raise AdmittedViewCallerChanged("the request has no bound admitted view for this caller")
            basis = egress.release_basis(self._root)
            # One policy compile for the levels and the epoch, so a policy edit between two loads cannot mix them.
            current = scope_sets.current_basis(self._root, basis.policy)
            tombstones = basis.tombstones
            if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones or (
                basis.filtering and (basis.withheld or current is None)
            ):
                fill: int | None = egress.DISCLOSURE_MIN
            else:
                fill = None if basis.filtering else egress.LEVEL_FULL
            levels: dict[str, int] = {}
            over: dict[str, int] = {}
            unproven: frozenset[str] = frozenset()
            classes_decide = True
            if fill is None and not egress.caller_restricted(self._root, principal=basis.who):
                # A bound store filters the owner too, but withholds nothing from it: a page that no row places takes
                # the per-path chain's level, which a read of that page reports to this caller.
                unproven = scope_sets.unresolved_paths(conn)
            if fill is None and basis.policy.class_scope_ids:
                from ..vault_store import sensitivity_lineage

                # The stored scope sets read stored lineage; what a pending change may grow is withheld past them.
                lineage = sensitivity_lineage.request_gate(self._root)
                if not lineage.filtering:
                    # The chain reads a page whose classes are unproven as unclassified for this caller.
                    classes_decide = False
                elif lineage.overlay.unsettled is not None:
                    lineage.refuse()
                    fill = egress.DISCLOSURE_MIN
                else:
                    over = dict.fromkeys(
                        (key for key in lineage.overlay.withheld if not key.startswith("/")), egress.DISCLOSURE_MIN,
                    )
            if fill is None:
                over = {**self._exceptions(conn, basis, unproven), **over}
                # Each set's text is its identity's preimage (`scope_sets._set_id`); sets are deduplicated across pages.
                levels = {
                    set_id: egress.scope_set_level(basis, frozenset(json.loads(text)))
                    for set_id, text in conn.execute(
                        f"SELECT scope_set_id, scope_ids FROM {trusted_views.source(conn, 'scope_set')}"  # noqa: S608
                    )
                }
            if tombstones and fill != egress.DISCLOSURE_MIN:
                over.update(dict.fromkeys(tombstones, egress.DISCLOSURE_MIN))
                for path in lifecycle.unnormalized_paths(conn, trusted_views.source(conn, "store_pages")):
                    if lifecycle.is_tombstoned_in(tombstones, path):
                        over[path] = egress.DISCLOSURE_MIN
            self._basis = basis
            self._who = basis.who
            self._classes_decide = classes_decide
            self._epoch = "" if current is None else current.epoch
            self._fill = fill
            # Sorted, so one content gives one text, and a kept cut's key (`cut`) matches it.
            self._sets = json.dumps(levels, sort_keys=True)
            self._over = json.dumps(over, sort_keys=True)
            self._overridden = over.keys()
            # The access file read once for the request; a fail-closed file excludes every path (`access`).
            fingerprint, self._indexable = access.request_indexable_filter(self._root)
            withholds = (self._indexable is not None and basis.filtering
                         and egress.caller_restricted(self._root, principal=basis.who))
            self._access = fingerprint if withholds else None
            self._built = True

    def _exceptions(
        self, conn: sqlite3.Connection, basis: egress.ReleaseBasis, unproven: frozenset[str],
    ) -> dict[str, int]:
        """The named exceptions of a filtering caller, each with the level that the per-path chain gives it (D4).

        `unproven` adds the pages whose rows are unresolved, for a caller from whom nothing is withheld.
        """
        wanted = scope_sets.named_exception_paths(conn) | unproven
        # Grants that cannot be read count as none, as the per-path chain counts an unavailable grant store
        # (`_active_grants_for_snapshot`): each page keeps its scope set's level and no grant raises it.
        granted = egress.session_grant_paths(self._root, basis) or frozenset()
        restricted = egress.caller_restricted(self._root, principal=basis.who)
        held = scope_sets.owner_only_paths(conn) if restricted else frozenset()
        levels = egress.path_levels(self._root, basis, (wanted | granted) - held)
        levels.update(dict.fromkeys(held, egress.DISCLOSURE_MIN))
        if restricted:
            files = described_captures(conn) - levels.keys()
            with egress.release_decision_context(self._root):
                shown = egress.release_among(self._root, files, level=egress.DISCLOSURE_MIN + 1)
            levels.update(dict.fromkeys(files - shown, egress.DISCLOSURE_MIN))
        return levels

    def close(self) -> None:
        """End the request's view and drop what it holds. A later `ensure_built` (a worker that kept the request's
        context) builds it again for the same caller, so no other caller can read through it."""
        with self._lock:
            self._built = False
            self._basis = None
            self._header = self._assigner = None
            self._fill = None
            self._sets = self._over = "{}"
            self._overridden = frozenset()
            self._stale_levels = {}
            self._judged = {}
            self._classes_decide = True
            self._excluded = {}
            self._lookups = {}
            self._cuts = {}
            self._indexable = None
            self._access = None

    def require_built(self) -> None:
        if not self._built:
            raise AdmittedViewUnbuilt("the admitted view is not built for this request")
        if self._who is not None and effective_principal() != self._who:
            # A request that changes its caller (a loop over actors, a narrowed purpose) must not read the first
            # caller's levels. A reader that decides for an explicit caller needs a view of its own (batch 4).
            raise AdmittedViewCallerChanged("the governed views were built for another caller in this request")

    def epoch(self) -> str:
        """The epoch that the stored rows must carry to answer (D3, check 2); empty when none can."""
        self.require_built()
        return self._epoch

    def fill(self) -> int | None:
        """The level of every page that no override names, or None when each page's row decides it."""
        self.require_built()
        return self._fill

    def set_levels(self) -> str:
        """The JSON object of each stored scope set's level, which the views join."""
        self.require_built()
        return self._sets

    def overrides(self) -> str:
        """The JSON object of each overridden page's level, which the views join."""
        self.require_built()
        return self._over

    def excludes(self) -> bool:
        """Whether the pages that the access file excludes are at level 0 for this caller."""
        self.require_built()
        return self._access is not None

    def row_basis(self, compiled: Policy) -> tuple[str, Collection[str]] | None:
        """The epoch whose stored rows place a page under `compiled` for this request, and the pages that they do not.

        None when no row may place a page: the view is not built, or was built for another caller or another policy, or
        it gives every page one level. The named pages are the view's overrides, whose level does not come from a row.
        """
        with self._lock:
            basis = self._basis
            if (
                not self._built or basis is None or self._fill is not None or not self._epoch
                or effective_principal() != self._who or basis.policy.fingerprint != compiled.fingerprint
            ):
                return None
            return self._epoch, self._overridden

    def include_sensitivity(self) -> bool:
        """Whether the bound request's compiled policy uses effective sensitivity."""
        self.require_built()
        return self._basis is not None and bool(self._basis.policy.class_scope_ids)

    def stale_level(self, path: str, subject: str, classes: str | None) -> int:
        """The release level of a simple page whose row is stale, from the stored `subject` under the current policy (D4).

        `classes` is the JSON array of the page's proven effective classes, or None when the store cannot prove them.

        The policy and the header come from this view and never from a request memo, so a worker thread of the
        request takes the route as the request's own thread does. A subject that does not decode, or whose
        membership is unresolved, gives level 0: the page stays absent until the pass reaches it.
        """
        self.require_built()
        # A request's statements call this again for the same page, and the level depends on these three alone while
        # the view stands: its policy, header and caller are fixed.
        judged, page = self._judged, (path, subject, classes)  # held here: `close` gives a rebuilt view a map of its own
        level = judged.get(page)
        if level is None:
            level = judged[page] = self._judge_stale(path, subject, classes)
        return level

    def _judge_stale(self, path: str, subject: str, classes: str | None) -> int:
        basis = self._basis
        if basis is None:
            raise AdmittedViewUnbuilt("the admitted view is not built for this request")
        # The host configuration and the registry storage lookups that the evaluation reads are kept for this view's
        # request: a worker thread holds no request scope of its own, and would read them again for every page.
        # A statement calls this once for each stale page, so a subject that the process map holds answers before
        # that scope is entered: the scope costs more than the hit, and a hit reads no lookup.
        header = self._header
        if header is None:
            with state_paths.pinned_lookups(self._lookups):
                # The header is read first, so no membership from older storage areas is kept under a newer header.
                # It is set last, which tells another thread of the request that both are there.
                header = page_admission.scope_header(self._root, basis.policy)
                self._assigner = membership.registry_assigner(self._root, basis.policy)
                self._header = header
        # Only a class policy reads the classes, so any other policy keys every page as unclassified. A caller from
        # whom nothing is withheld reads a page whose classes are unproven as unclassified (`_classes_decide`).
        if not basis.policy.class_scope_ids or (classes is None and not self._classes_decide):
            held: tuple[str, ...] | None = ()
        else:
            held = None if classes is None else tuple(sorted(json.loads(classes)))
        scopes = page_admission.kept_scopes(self._root, header, path, subject, classes=held)
        if scopes is page_admission.UNKNOWN:
            with state_paths.pinned_lookups(self._lookups):
                scopes = page_admission.subject_scopes(
                    self._root, basis.policy, header, path, subject, classes=held, assigner=self._assigner,
                )
        if scopes is None:
            return egress.DISCLOSURE_MIN
        level = self._stale_levels.get(scopes)
        if level is None:
            level = self._stale_levels[scopes] = egress.scope_set_level(basis, scopes)
        return level

    def recall_excluded(self, path: str) -> bool:
        """Whether the access file excludes `path` from recall, answered from the file as read for this request."""
        self.require_built()
        if self._indexable is None:
            return False
        excluded = self._excluded.get(path)
        if excluded is None:
            excluded = self._excluded[path] = not self._indexable(path)
        return excluded

    def parent_excluded(self, parent: str | None) -> bool:
        """Whether a page takes its scopes from `parent`, a page that the access file excludes.

        An excluded parent counts as a missing one, whose child has no level (`membership.parents_withheld_by`).
        The stored scope set holds the parent's scopes, so the view asks at read time. A policy without scopes
        reads no parent, and there the child stands on its own.
        """
        return (parent is not None and self._basis is not None and bool(self._basis.policy.scopes)
                and self.recall_excluded(parent))

    def cut(self, floor: str, read: Callable[[], dict[str, frozenset[str]]], store: tuple | None = None) -> PageCut:
        """The page cut at `floor` for this request, kept with the other floors' cuts until the view closes.

        `read` reads the cut of every floor in one statement (`governed_views.page_cut`): each statement decides the
        level of every stored page, so a request that takes a second floor reads nothing more. A worker of the request
        reads at the request's revision, so the first reader's cuts answer for every thread. `store` names the stamp
        of the rows that `read` reads. With it, cuts kept for the same stamp, levels, stale route
        and exclusion answer without the read, and the cuts read are kept for the next request.
        A cut's digest names its content, so
        a kept cut also keeps what its readers keyed on the digest.
        """
        self.require_built()
        with self._lock:
            cut = self._cuts.get(floor)
            if cut is not None:
                return cut
            basis = self._basis
            # The stale route decides a stored subject under the epoch's policy for these terms of the caller alone.
            route = None if basis is None else (
                basis.who.audience_id, basis.purpose, basis.ceiling.key(), basis.grants_hash,
            )
            key = None if store is None else (
                str(self._root), store, self._epoch, self._fill, self._sets, self._over, route,
                *(() if self._access is None else (self._access,)),
            )
            cuts = None
            if key is not None:
                with _KEPT_CUTS_LOCK:
                    cuts = _KEPT_CUTS.get(key)
                    if cuts is not None:
                        _KEPT_CUTS.move_to_end(key)
            if cuts is None:
                cuts = {name: PageCut(paths) for name, paths in read().items()}
                if key is not None:
                    with _KEPT_CUTS_LOCK:
                        _KEPT_CUTS[key] = cuts
                        _KEPT_CUTS.move_to_end(key)
                        while len(_KEPT_CUTS) > _KEPT_CUTS_MAX:
                            _KEPT_CUTS.popitem(last=False)
            self._cuts.update(cuts)
            return cuts[floor]
