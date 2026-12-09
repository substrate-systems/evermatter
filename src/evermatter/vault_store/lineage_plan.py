"""Plan the lineage effect of one write over one pinned snapshot (propagate-sensitivity-through-derivation, D5).

The plan is read-only. For each written page it gives the claims the new bytes hold, whether the write is
mechanical, the floor classes the page requires and the binding changes. For the write as a whole it gives
the roots to recompute, the new pages that need an identity before commit, and every input it read, so the
commit can refuse when any of them moved. A write whose plan changes nothing needs no preparation.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection

from .. import (
    epistemic_graph,
    page_fields,
    pointer_write,
    semantic_index,
    sensitivity_classes,
    vault,
)
from ..vocabulary import instances
from . import lineage_bindings, lineage_claims, lineage_pending, page_lifetimes, page_sensitivity

#: The page's own class fields: a change to any of them is never a mechanical rewrite.
CLASS_FIELDS = frozenset({
    sensitivity_classes.FIELD, page_fields.INHERITED_SENSITIVITY_FIELD, sensitivity_classes.MASK_FIELD,
})


@dataclass(frozen=True, slots=True)
class PageWrite:
    """One Markdown page the write puts: its committed bytes, if any, and its planned bytes."""

    path: str
    before: str | None
    after: str
    moved_from: str | None = None


@dataclass(frozen=True, slots=True)
class Input:
    """A page the plan read. The commit refuses when its revision or class generation moved."""

    identity: str
    path: str | None
    revision: int
    generation: int | None


@dataclass(frozen=True, slots=True)
class PagePlan:
    path: str
    identity: str | None
    claims: frozenset[str]
    mechanical: bool
    required: frozenset[str]
    floor_before: frozenset[str]
    floor_after: frozenset[str]
    class_change: bool

    @property
    def missing(self) -> frozenset[str]:
        """Floor classes the planned bytes lack; a mechanical write must keep its floor as it was."""
        if self.mechanical:
            return self.floor_before - self.floor_after
        return (self.floor_before | self.required) - self.floor_after


@dataclass(frozen=True, slots=True)
class Root:
    identity: str
    walk: bool


@dataclass(frozen=True)
class LineagePlan:
    pages: Mapping[str, PagePlan] = field(default_factory=dict)
    changes: tuple[lineage_bindings.Change, ...] = ()
    rekeys: tuple[lineage_bindings.Change, ...] = ()
    roots: tuple[Root, ...] = ()
    births: Mapping[str, tuple[tuple[str, str | None], ...]] = field(default_factory=dict)  # path: (claim, target)
    inputs: tuple[Input, ...] = ()
    pending: tuple[str, ...] = ()  # pages whose input has pending work: the write returns the retry outcome
    guard: tuple[str, str] | None = None  # (claim-rule digest, policy fingerprint) the plan was made under

    @property
    def needs_preparation(self) -> bool:
        return bool(self.changes or self.rekeys or self.roots or self.births)

    def refusals(self) -> dict[str, frozenset[str]]:
        return {path: page.missing for path, page in self.pages.items() if page.missing}


@dataclass(frozen=True, slots=True)
class Visibility:
    """How the writer resolves a reference: to a path it may read, or to nothing."""

    locate: Callable[[str], str | None]  # raises `vault.AmbiguousWikilinkError` when two readable pages answer
    readable: Callable[[str], bool]


def plan(
    tx: Connection,
    root: Path,
    writes: Sequence[PageWrite],
    *,
    removed: Sequence[str] = (),
    moves: Mapping[str, str] | None = None,
    visibility: Visibility,
    selection: instances.DefinitionsSelection | None = None,
) -> LineagePlan:
    """Plan a write's lineage effect in the caller's pinned snapshot.

    `removed` names pages the write deletes or moves out of the graph. `moves` maps each moved page's old
    path to its new one, so a link that follows a move names the same page.
    """
    if not tx.in_transaction:
        raise ValueError("A lineage plan reads one pinned store snapshot.")
    moves = dict(moves or {})
    selected = selection or instances.DefinitionsSelection(root, ("categories", "relations"), server_side=True)
    graph = [write for write in writes if epistemic_graph._is_graph_page(write.path)]
    held = page_lifetimes.by_path(tx, [*(write.moved_from or write.path for write in graph), *removed])
    reads: dict[str, page_lifetimes.Lifetime] = {
        page.identity: page for page in held.values()
    }
    identity_of = {write.path: (held.get(write.moved_from or write.path) or _NONE).identity for write in graph}
    live = _bindings(tx, [identity for identity in identity_of.values() if identity])

    # Every path the plan resolves reads its lifetime from one batched lookup, so a rename across many citers
    # costs one query, not one per link.
    lifetimes: dict[str, page_lifetimes.Lifetime | None] = {path: page for path, page in held.items()}
    held_paths: dict[str, str | None | vault.AmbiguousWikilinkError] = {}

    def held_path(reference: str) -> str | None:
        if reference not in held_paths:
            try:
                held_paths[reference] = _held_path(visibility, moves, reference)
            except vault.AmbiguousWikilinkError as error:
                held_paths[reference] = error
        found = held_paths[reference]
        if isinstance(found, vault.AmbiguousWikilinkError):
            raise found
        return found

    def lifetime(path: str) -> page_lifetimes.Lifetime | None:
        if path not in lifetimes:
            lifetimes[path] = page_lifetimes.by_path(tx, [path]).get(path)
        return lifetimes[path]

    def identity_for(reference: str) -> str | None:
        """The store identity a reference names at this snapshot, following the batch's moves."""
        try:
            path = held_path(reference)
        except vault.AmbiguousWikilinkError:
            return None
        page = lifetime(path) if path is not None else None
        return page.identity if page is not None else None

    def same_page(old_target: str, new_target: str) -> bool:
        old, new = identity_for(old_target), identity_for(new_target)
        return old is not None and old == new

    resolved: dict[str, str | None] = {}
    spelled: dict[str, str] = {}  # claim key: the reference as a page writes it

    def target_of(claim: str) -> str | None:
        if claim not in resolved:
            # The snapshot predates the batch's moves: a page is still held at the path it moves from.
            try:
                path = held_path(spelled.get(claim, claim))
            except vault.AmbiguousWikilinkError:
                # The writer could mean either page; the binding says so, beside any claim that did resolve.
                resolved[claim] = lineage_bindings.AMBIGUOUS
                return lineage_bindings.AMBIGUOUS
            resolved[claim] = None
            if path is not None and visibility.readable(path):
                page = lifetime(path)
                if page is not None:
                    resolved[claim] = page.identity
                    reads.setdefault(page.identity, page)
        return resolved[claim]

    parsed = []
    for write in graph:
        after_state = semantic_index.current_parent_index_state(root, write.path, source=write.after)
        after_claims = _claims(after_state, selected, spelled)
        before_claims = frozenset()
        before_front: Mapping[str, object] = {}
        if write.before is not None:
            before_state = semantic_index.current_parent_index_state(root, write.path, source=write.before)
            before_claims = _claims(before_state, selected, spelled)
            before_front = before_state.frontmatter
        parsed.append((write, after_state, after_claims, before_claims, before_front))
    wanted_paths = []
    for spelling in spelled.values():
        try:
            path = held_path(spelling)
        except vault.AmbiguousWikilinkError:
            continue
        if path is not None and path not in lifetimes:
            wanted_paths.append(path)
    found = page_lifetimes.by_path(tx, wanted_paths) if wanted_paths else {}
    lifetimes.update({path: found.get(path) for path in wanted_paths})

    drafts = []
    for write, after_state, after_claims, before_claims, before_front in parsed:
        identity = identity_of[write.path]
        bound = live.get(identity, {}) if identity else {}
        floor_before, floor_after = _floor(before_front), _floor(after_state.frontmatter)
        own_before = _listed(before_front, sensitivity_classes.FIELD)
        class_change = _class_sets(before_front) != _class_sets(after_state.frontmatter)
        mechanical = (
            write.before is not None and not class_change and after_claims != before_claims
            and _mechanical(root, write, before_front, after_state.frontmatter, moves, same_page, selected)
        )
        changes, rekeys, targets = [], [], set()
        if identity is not None:
            if mechanical:
                for claim in after_claims - before_claims:
                    target = identity_for(spelled.get(claim, claim))
                    old = next((key for key in before_claims - after_claims if bound.get(key) == target), None)
                    if old is not None and target is not None:
                        rekeys.append(lineage_bindings.Change(lineage_bindings.Binding(identity, old, target), True))
                        rekeys.append(lineage_bindings.Change(lineage_bindings.Binding(identity, claim, target)))
                targets = {target for target in bound.values() if target and target != lineage_bindings.AMBIGUOUS}
            else:
                for claim in after_claims:
                    # A claim with no target yet, or one that was ambiguous, resolves again on each authored write.
                    kept = bound.get(claim)
                    target = kept if kept not in (None, lineage_bindings.AMBIGUOUS) else target_of(claim)
                    if claim not in bound or bound[claim] != target:
                        changes.append(lineage_bindings.Change(lineage_bindings.Binding(identity, claim, target)))
                    if target is not None and target != lineage_bindings.AMBIGUOUS:
                        targets.add(target)
                for claim in set(bound) - after_claims:
                    changes.append(lineage_bindings.Change(lineage_bindings.Binding(identity, claim, bound[claim]), True))
        else:
            bindings = tuple((claim, target_of(claim)) for claim in sorted(after_claims))
            targets = {target for _claim, target in bindings
                       if target is not None and target != lineage_bindings.AMBIGUOUS}
            changes = list(bindings)
        drafts.append((write, identity, after_claims, mechanical, floor_before, floor_after, class_change,
                       changes, rekeys, targets, own_before))

    removed_identities = [page.identity for path, page in held.items() if path in removed]
    wanted = {target for *_rest, targets, _own in drafts for target in targets}
    wanted.update(identity for _write, identity, *_rest in drafts if identity)
    wanted.update(removed_identities)
    effective, pending, proven = _effective(tx, root, sorted(wanted), reads)

    # A page derive still owes keeps its proof coming without a walk; only an unowed, unproven page needs one.
    queued = {path for path, in tx.execute(
        "SELECT path FROM store_derivation_queue WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({write.moved_from or write.path for write, *_rest in drafts})),),
    )} if tx.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'store_derivation_queue'").fetchone() else set()
    pages, all_changes, all_rekeys, roots, births = {}, [], [], [], {}
    removed_classes = frozenset().union(*(effective.get(identity, frozenset()) for identity in removed_identities))
    for (write, identity, claims, mechanical, floor_before, floor_after, class_change,
         changes, rekeys, targets, own_before) in drafts:
        required = frozenset().union(*(effective.get(target, frozenset()) for target in targets))
        if identity is not None:
            # The page's own classes stay its own; removing one is the owner rule's job, not the floor's.
            required |= effective.get(identity, frozenset()) - own_before
        required |= removed_classes
        pages[write.path] = PagePlan(write.path, identity, claims, mechanical, required, floor_before, floor_after,
                                     class_change)
        all_rekeys.extend(rekeys)
        if identity is None:
            if claims:
                births[write.path] = tuple(changes)
            continue
        all_changes.extend(changes)
        if changes or class_change:
            quiet = not class_change and required <= effective.get(identity, frozenset())
            roots.append(Root(identity, walk=not quiet))
        elif identity not in proven and identity not in pending and (write.moved_from or write.path) not in queued:
            # A page with no current proof derives again when it is written, so a re-save repairs it.
            roots.append(Root(identity, walk=True))
    # A page recovered into the graph, from the trash for instance, derives again with every page bound to it:
    # its dependents drew on its tombstone, which the commit drops.
    rooted = {root.identity for root in roots}
    recovered = [src for src, dst in moves.items()
                 if not epistemic_graph._is_graph_page(src) and epistemic_graph._is_graph_page(dst)]
    for page in page_lifetimes.by_path(tx, recovered).values():
        if page.identity not in rooted:
            roots.append(Root(page.identity, walk=True))
    # The raw proof generation of every input, current or not: the commit compares the row as it stands.
    held_generations = dict(tx.execute(
        "SELECT identity, generation FROM page_sensitivity WHERE identity IN (SELECT value FROM json_each(?))",
        (json.dumps(list(reads)),),
    ).fetchall())
    inputs = tuple(
        Input(page.identity, page.path, page.revision if page.path is not None else page.retired_revision or 0,
              held_generations.get(page.identity))
        for page in reads.values()
    )
    from ..governance import policy

    held_rule = tx.execute("SELECT claim_rule FROM lineage_head WHERE singleton = 1").fetchone()
    return LineagePlan(pages, tuple(all_changes), tuple(all_rekeys), tuple(roots), births, inputs,
                       tuple(sorted(pending)), (held_rule[0] if held_rule else "", policy.load(root).fingerprint))


@dataclass(frozen=True, slots=True)
class _Absent:
    identity: None = None


_NONE = _Absent()


def _claims(state: semantic_index.SemanticParentIndexState, selection: instances.DefinitionsSelection,
            spelled: dict[str, str]) -> frozenset[str]:
    """The page image's claim keys; each key's written reference goes into `spelled`, which resolves it."""
    try:
        definitions = selection.page_definitions(state.path, dict(state.frontmatter))
    except (OSError, ValueError):
        # No claim is bound, so derivation, which reads the same definitions, finds the page claimed and unbound
        # or unreadable and leaves it unresolved: a class policy withholds it until a write binds its claims.
        return frozenset()
    found = lineage_claims.spellings(state, definitions)
    for claim, written in found.items():
        spelled.setdefault(claim, written)
    return frozenset(found)


def _listed(front: Mapping[str, object], name: str) -> frozenset[str]:
    value = front.get(name)
    # A cached page state freezes its frontmatter, so a list arrives as a tuple.
    return frozenset(item for item in value if isinstance(item, str)) if isinstance(value, list | tuple) else frozenset()


def _floor(front: Mapping[str, object]) -> frozenset[str]:
    return _listed(front, page_fields.INHERITED_SENSITIVITY_FIELD)


def _class_sets(front: Mapping[str, object]) -> tuple[frozenset[str], ...]:
    return tuple(_listed(front, name) for name in sorted(CLASS_FIELDS))


def _mechanical(
    root: Path, write: PageWrite, before: Mapping[str, object], after: Mapping[str, object],
    moves: Mapping[str, str], same_page: Callable[[str, str], bool], selection: instances.DefinitionsSelection,
) -> bool:
    """Whether the diff holds only pointer spans and link substitutions that name the same page."""
    assert write.before is not None
    try:
        registry = selection.page_definitions(write.path, dict(after)).snapshots["relations"].typed
    except (OSError, ValueError):
        return False
    claim_fields = set(registry.frontmatter_fields())
    declared = pointer_write.Declared(
        fields=frozenset(page_fields.pointer_fields(root)) - CLASS_FIELDS - claim_fields,
        moves=moves, lineage=True,
    )
    try:
        pointer_write.prove(root, write.path, write.before, write.after, declared, same_page=same_page)
    except pointer_write.PointerWriteError:
        return False
    return True


def _held_path(visibility: Visibility, moves: Mapping[str, str], reference: str) -> str | None:
    """The path at this snapshot of the page a reference names once the batch's moves land.

    A name the batch gives a page resolves to the page's current path, so a link a move repairs names the
    page that moved.
    """
    arriving = {new: old for old, new in moves.items()}
    path = visibility.locate(reference)
    if path is None and arriving:
        wanted = lineage_claims.key(reference)
        path = next((new for new in arriving if wanted in {
            lineage_claims.key(new.removesuffix(".md")), lineage_claims.key(new.removesuffix(".md").rsplit("/", 1)[-1]),
        }), None)
    return None if path is None else arriving.get(path, path)


def _bindings(tx: Connection, identities: Sequence[str]) -> dict[str, dict[str, str | None]]:
    bound: dict[str, dict[str, str | None]] = {identity: {} for identity in identities}
    if identities:
        for binding in lineage_bindings.current(tx, list(identities)):
            bound[binding.dependent][binding.claim] = binding.target
    return bound


def _effective(
    tx: Connection, root: Path, identities: Sequence[str], reads: dict[str, page_lifetimes.Lifetime],
) -> tuple[dict[str, frozenset[str]], set[str], dict[str, int]]:
    """Each input's effective classes, the inputs with pending work, and each proof's generation.

    An input without a current proof contributes what its own bytes prove: own and floor classes, less the
    mask. An input with pending work contributes nothing here; the write returns the retry outcome.
    """
    from .sensitivity_legacy import authored_classes

    if not identities:
        return {}, set(), {}
    pending = set(lineage_pending.pending_members(tx, list(identities)))
    proofs = page_sensitivity.source_proofs(tx, list(identities))
    lives = page_lifetimes.by_identity(tx, [identity for identity in identities if identity not in reads])
    reads.update(lives)
    effective, generations = {}, {}
    for identity in identities:
        if identity in pending:
            continue
        proof = proofs.get(identity)
        if proof is not None and proof.effective is not None:
            effective[identity] = proof.effective
            if proof.generation is not None:
                generations[identity] = proof.generation
            continue
        page = reads.get(identity)
        front = json.loads(page.frontmatter_json) if page is not None and page.frontmatter_json else {}
        effective[identity] = authored_classes(root, front)
    return effective, pending, generations


