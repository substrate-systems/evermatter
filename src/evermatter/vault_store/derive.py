"""The derived rows of store-mode pages (OpenSpec make-vault-store-canonical D2).

``derive_paths`` runs on the store thread, in a drain transaction of its own after the commit that
queued the paths (``derivation.drain``). It writes the lexical, graph and identity rows of every page
that the store holds at a path, drops the rows of every path that it no longer holds, and re-derives
the graph rows of the pages whose links those paths re-resolve. It reads the transaction's own tables
for pages (and the disk for a page that the store does not own), so the rows always follow the bytes
that the store holds when the drain runs, and a kill leaves the intent to derive them again.

The registries (traversal profiles, the type basis) and the access policy are the exception: the
owners' builders read them from disk, while the schema overlay under ``_Schema`` is store-owned. A
batch that writes the overlay therefore derives its pages with the previous registry, and the
background job in ``rederive.py`` settles the rows afterwards, one ``rederive_pages`` batch at a
time.

The owners' builders do the deriving (``lexstore.page_rows``, ``epistemic_graph.page_graph_rows``,
``memory_refs.identity_row``); this module only says which bytes, which resolver and which pages.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator, Mapping
from copy import copy
from dataclasses import dataclass, field, replace
from pathlib import Path
from sqlite3 import Connection
from typing import NamedTuple

import yaml

from .. import (
    context_refs,
    entity_recurrence,
    epistemic_graph,
    find_corpus,
    lexstore,
    memory_refs,
    name_mentions,
    note_types,
    originals,
    page_lineage,
    recall_policy,
    semantic_contract,
    semantic_index,
    semantic_units,
    sensitivity_classes,
    vault,
)
from ..find_types import ParsedPage
from ..governance import page_admission, scope_sets
from ..semantic_index import SemanticParentIndexState
from . import (
    block_names,
    dependency_pass,
    name_mention_pass,
    read,
    referrer_review,
    relationships,
    resident_catalogue,
    sensitivity_lineage,
    unit_anchors,
)

#: A page's parse and its parent state: what ``page_rows`` and ``page_graph_rows`` both take.
_Parsed = tuple[ParsedPage | None, SemanticParentIndexState | None]


class _LexicalPage(NamedTuple):
    page: ParsedPage | None
    state: SemanticParentIndexState | None
    rows: lexstore.PageRows | None


ReserveGraph = Callable[[str, tuple[epistemic_graph.PageGraphRecords, ...], bool], None]


def prepare_lexical_page(
    root: Path, rel: str, raw: bytes, mtime_ns: int, type_basis: note_types.Basis,
) -> _LexicalPage:
    """Prepare exactly the lexical rows the commit writes for an original."""
    in_kb, in_vault = lexstore.page_membership(rel)
    if not (in_kb or in_vault):
        return _LexicalPage(None, None, None)
    page, state = _parse(root, rel, raw, mtime_ns, type_basis)
    rows = lexstore.page_rows(
        root, rel, raw, page=page, state=state, mtime_ns=mtime_ns, in_kb=in_kb, in_vault=in_vault,
        owner_type_basis=type_basis,
    )
    return _LexicalPage(page, state, rows)


def _parse(
    root: Path, rel: str, raw: bytes, mtime_ns: int, type_basis: note_types.Basis,
) -> _Parsed:
    page = find_corpus.parse_page(
        root / rel, mtime_ns / 1e9, root, content=raw, resolved_relative=rel,
    )
    if page is None:
        return None, None
    try:
        state = semantic_index.current_parent_index_state(
            root, rel, source=raw.decode("utf-8"), owner_type_basis=type_basis,
        )
    except (OSError, UnicodeError, ValueError):
        # Lexical derivation keeps such a page without unit rows; the graph keeps none for it.
        state = None
    return page, state


@dataclass(frozen=True, slots=True)
class _GraphInputs:
    """What a commit's graph derivation holds fixed: the resolver after it, and the registries."""

    resolver: vault.WikilinkResolver
    stamps: tuple[tuple[str, str], ...]
    type_basis: note_types.Basis
    entity_names: name_mentions.NameIndex


@dataclass(frozen=True, slots=True)
class _GraphPage:
    raw: bytes
    page: ParsedPage
    state: SemanticParentIndexState
    lexical: lexstore.PageRows | None
    dependencies: tuple[tuple[str, str, bool], ...]


class _FragmentLanding:
    """One drain's proof of current target summaries and their neutral landings."""

    def __init__(
        self, tx: Connection, root: Path, page_bytes: Callable[[str], bytes], *, indexed_names: bool,
    ) -> None:
        self.tx = tx
        self.root = root
        self.page_bytes = page_bytes
        self.byte_landing = epistemic_graph.landing_from_bytes(root, page_bytes)
        self.indexed_names = indexed_names
        self.structures: dict[str, semantic_units.SelectedStructure | None] = {}
        self.landed: dict[tuple[str, str], tuple[str, str, dict[str, str]]] = {}

    def prime(self, paths: set[str]) -> None:
        paths = paths.difference(self.structures)
        if not paths:
            return
        self.structures.update(dict.fromkeys(paths))
        paths = recall_policy.admitted_among(self.root, paths)
        if not paths:
            return
        rows = self.tx.execute(
            "SELECT stored.path, stored.sha256, stored.revision, pages.structure_json FROM store_pages AS stored "
            f"JOIN {lexstore.lexical_source(self.tx, 'pages')} AS pages ON pages.path = stored.path "
            "WHERE pages.structure_json IS NOT NULL "
            "AND stored.path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(paths)),),
        )
        for path, digest, revision, raw_summary in rows:
            try:
                summary = json.loads(raw_summary)
                if (
                    summary["parent_source_hash"] == digest
                    and summary["parser_version"] == semantic_index.PARSER_VERSION
                    and summary["structural_complete"] is True
                ):
                    self.structures[path] = semantic_index.interpret_neutral_summary(path, summary, source_revision=revision)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError, yaml.YAMLError):
                continue  # An older or incomplete summary still has its committed source.

    def retain_batch(self, paths: set[str]) -> None:
        """Keep target summaries shared by consecutive batches, within this batch's size."""
        self.structures = {path: value for path, value in self.structures.items() if path in paths}
        self.landed.clear()
        self.prime(paths)

    def __call__(self, canonical: str, fragment: str) -> tuple[str, str, dict[str, str]]:
        key = canonical, fragment
        answer = self.landed.get(key)
        if answer is None:
            path = epistemic_graph._page_rel(canonical)
            structure = self.structures.get(path)
            if structure is not None and fragment:
                answer = epistemic_graph.neutral_summary_landing(path, fragment, structure)
            if answer is None:
                answer = self.byte_landing(canonical, fragment)
            self.landed[key] = answer
        return answer

    def parent_reference(self, path: str) -> str | None:
        structure = self.structures.get(path)
        if structure is not None:
            return structure.parent_ref
        try:
            raw = self.page_bytes(path).decode("utf-8")
            return memory_refs.ref_from_markdown(raw) or context_refs.vault_ref(path)
        except (OSError, ValueError):
            return None

    def with_aliases(
        self, targets: set[tuple[str, str]],
    ) -> Callable[[str, str], tuple[str, str, dict[str, str]]]:
        """Batch block names and historical bindings for the authored addresses."""
        named = self._named_landings(targets)
        wanted: dict[str, list[tuple[str, str]]] = {}
        for canonical, fragment in targets:
            if not semantic_units.is_unit_anchor_shaped(fragment):
                continue
            rel = epistemic_graph._page_rel(canonical)
            if parent := self.parent_reference(rel):
                reference = semantic_units._anchored_unit_ref(parent, fragment.removeprefix("^"))
                wanted.setdefault(reference, []).append((canonical, fragment))
        aliases = unit_anchors.lookup_many(self.tx, wanted)
        self.prime({identity.parent_path for identity in aliases.values()})
        landed = {}
        for reference, identity in aliases.items():
            path = identity.parent_path
            parent_ref = unit_anchors.identity_parent(identity)
            # An alias binds a logical anchor. A physical block can reuse its spelling.
            target = (self(path, identity.anchor) if context_refs.stored(self.parent_reference(path))
                      == context_refs.stored(parent_ref) else None)
            if target is not None and target[2].get("fragment_resolution") != "unit":
                target = None
            for canonical, fragment in wanted[reference]:
                direct = named.get((canonical, fragment)) or self(canonical, fragment)
                if target is not None and direct[:2] == target[:2]:
                    continue
                source = epistemic_graph._page_rel(canonical)
                destination, page, _ = target if target is not None else self(canonical, "")
                landed[canonical, fragment] = destination, page, {
                    "target_fragment": fragment, "fragment_resolution": "unit" if target is not None else "missing",
                    "alias_anchor": identity.anchor, "alias_source_path": source, "alias_parent_ref": parent_ref,
                    "alias_conflict": direct[2].get("fragment_resolution") in ("unit", "ambiguous"),
                }

        def land(canonical: str, fragment: str) -> tuple[str, str, dict[str, str]]:
            target = canonical, fragment
            return landed.get(target) or named.get(target) or self(canonical, fragment)

        return land if landed or named else self

    def _named_landings(
        self, targets: set[tuple[str, str]],
    ) -> dict[tuple[str, str], tuple[str, str, dict[str, str]]]:
        if not self.indexed_names:
            return {}
        wanted = {
            (epistemic_graph._page_rel(canonical), fragment[1:]): (canonical, fragment)
            for canonical, fragment in targets if fragment.startswith("^")
            and self.structures.get(epistemic_graph._page_rel(canonical)) is not None
        }
        return {
            wanted[path, name]: epistemic_graph.named_unit_landing(path, "^" + name, matches)
            for (path, name), matches in block_names.lookup(self.tx, wanted).items()
        }


@dataclass(frozen=True, slots=True)
class ResolverDelta:
    """How a commit changes the vault's resolver entries: each page that the resolver holds after it,
    with its title, and each page that it held or that the commit derived and that it does not hold."""

    entries: tuple[tuple[str, str | None], ...]
    deleted: tuple[str, ...]
    #: The catalogue's ``(path, title)`` rows and the resolver over them as the commit leaves them, for
    #: ``resident_catalogue.remember`` or the next batch. Set when the derivation was given the vault triple that it
    #: started from, or a catalogue.
    catalogue: tuple[dict[str, str | None], vault.WikilinkResolver] | None = field(
        default=None, compare=False, repr=False
    )
    pending_dependencies: frozenset[str] = frozenset()
    name_lookup_work: bool = False
    #: What the derivation spent on work that no page adds to: the registries, the resolver, the claim rules and the
    #: scope basis. A caller that sizes its next derivation takes it off the cost of a page.
    fixed_seconds: float = field(default=0.0, compare=False)


def derive_paths(
    tx: Connection,
    root: Path,
    *,
    written: list[str],
    removed: list[str],
    refreshed: list[str],
    before: tuple | None = None,
    prepared_lexical: Mapping[str, _LexicalPage] | None = None,
    reserve_graph: ReserveGraph | None = None,
    metered: frozenset[str] = frozenset(),
    relationship_moves: frozenset[str] = frozenset(),
    dependency_revisions: Mapping[str, int] | None = None,
    dependency_limit: int = 32,
    name_walk_step: bool = True,
    give_way: Callable[[], None] | None = None,
) -> ResolverDelta:
    """Derive the rows of the paths that a drain batch names into ``tx``, and return its resolver delta.

    ``written`` are the paths that the store holds a page at, ``removed`` the ones that it does not
    any more, ``refreshed`` the files that it does not own. ``before`` is the vault triple that the
    batch starts at; a caller that gives it derives from the catalogue resolver that the last batch
    left and carries the new one out (``resident_catalogue.remember``).

    ``reserve_graph`` charges the graph rows of the ``metered`` paths (an original, and the source a
    move of it vacates) and of the pages outside the batch that re-derive because they link to them,
    directly or through a prior path that the original's lineage claims. Other pages of the batch draw
    on no room.

    The derived catalogue tells a new page from an edited one: no path counts as held before, so a
    page that the catalogue does not hold re-resolves every link that may name it.

    ``name_walk_step`` runs the first step of the name walks that the batch's Entities started. A
    retried intent leaves it to the store thread, where a page that keeps failing holds back only
    its own walk and never the Entity's own rows.

    ``give_way``, when given, runs between two pages of the batch and waits for a request in flight
    (`foreground_priority.give_way`). Only a batch whose transaction holds no lock that another thread
    waits on may give one: the transaction stays open while it waits.
    """
    return _Derivation(
        tx,
        Path(root),
        written=written,
        removed=removed,
        refreshed=refreshed,
        existing=frozenset(),
        before=before,
        prepared_lexical=prepared_lexical,
        reserve_graph=reserve_graph,
        metered=metered,
        relationship_moves=relationship_moves,
        dependency_revisions=dependency_revisions,
        dependency_limit=dependency_limit,
        name_walk_step=name_walk_step,
        give_way=give_way,
    ).run()


def rederive_pages(
    tx: Connection, root: Path, rels: list[str], *, include_relationships: bool = True,
    include_lineage: bool = True, before: tuple | None = None,
    catalogue: tuple[dict[str, str | None], vault.WikilinkResolver] | None = None,
) -> ResolverDelta:
    """Derive the rows of the stored pages at ``rels`` again from their own bytes.

    The registry job calls it once the registries and the access policy that the builders read have
    changed. Every page counts as one that the store already held, so a page whose title is the same
    re-resolves only the links that name one of its units, as an edit of its bytes would.

    ``before`` is the vault triple that the batch starts at. A caller that gives it derives from the
    catalogue resolver that the last batch or commit left, instead of building one over every page,
    and carries the new one out in the returned delta (``resident_catalogue.remember``).

    ``catalogue`` is the delta's catalogue of an earlier derivation in the same transaction and at the
    same ``before``. A batch that derives its pages in pieces gives each piece the one the piece before
    it left, which the resident catalogue cannot hold before the batch commits.

    ``include_lineage=False`` leaves sensitivity lineage as it is, for a caller that derives it later
    over every page. The lineage step also queues a scope-set row for each page whose classes it moves.
    """
    return _Derivation(
        tx, Path(root), written=[], removed=[], refreshed=list(rels), existing=frozenset(rels),
        include_relationships=include_relationships, include_lineage=include_lineage, before=before,
        catalogue=catalogue,
    ).run()


def rederive_graph_rows(
    tx: Connection, root: Path, rels: list[str], *, before: tuple,
    catalogue: tuple[dict[str, str | None], vault.WikilinkResolver] | None = None,
) -> ResolverDelta:
    """Derive only the graph rows of the stored pages at ``rels`` again, as `rederive_pages` would leave them.

    ``before`` and ``catalogue`` are those of `rederive_pages`. No page's name changes, so the returned delta names
    no page and carries the catalogue as it was.
    """
    return _Derivation(
        tx, Path(root), written=[], removed=[], refreshed=[], existing=frozenset(), before=before, catalogue=catalogue,
    ).graph_rows(rels)


def resume_dependencies(
    tx: Connection, root: Path, before: tuple, cursor: dependency_pass.DependencyPass, *, limit: int,
    reserve_graph: ReserveGraph | None = None, give_way: Callable[[], None] | None = None,
) -> bool:
    return _Derivation(
        tx, root, written=[], removed=[], refreshed=[], existing=frozenset(),
        before=before, dependency_limit=limit, reserve_graph=reserve_graph, give_way=give_way,
    ).resume_dependencies(cursor)


def resume_name_mentions(
    tx: Connection, root: Path, before: tuple, keys: list[str], reached: dict[str, tuple[int, str]],
    give_way: Callable[[], None] | None = None,
) -> None:
    """Re-derive one bounded step of the pages that the Entity name walks of ``keys`` move.

    ``reached`` receives where the step takes each walk that continues before its pages derive, so a
    step that fails knows how far it went (``name_mention_pass.record_failure``).
    """
    _Derivation(
        tx, root, written=[], removed=[], refreshed=[], existing=frozenset(), before=before, give_way=give_way,
    ).resume_name_mentions(keys, reached)


class _Derivation:
    def __init__(
        self,
        tx: Connection,
        root: Path,
        *,
        written: list[str],
        removed: list[str],
        refreshed: list[str],
        existing: frozenset[str],
        before: tuple | None = None,
        catalogue: tuple[dict[str, str | None], vault.WikilinkResolver] | None = None,
        prepared_lexical: Mapping[str, _LexicalPage] | None = None,
        reserve_graph: ReserveGraph | None = None,
        metered: frozenset[str] = frozenset(),
        relationship_moves: frozenset[str] = frozenset(),
        dependency_revisions: Mapping[str, int] | None = None,
        dependency_limit: int = 32,
        include_relationships: bool = True,
        include_lineage: bool = True,
        name_walk_step: bool = True,
        give_way: Callable[[], None] | None = None,
    ) -> None:
        began = time.monotonic()
        self.tx, self.root, self.existing = tx, root, existing
        self.give_way = give_way or (lambda: None)
        self.before_triple = before
        self.carried_catalogue = catalogue
        self.prepared_lexical = dict(prepared_lexical or {})
        self.reserve_graph = reserve_graph
        self.metered = metered if reserve_graph is not None else frozenset()
        self.relationship_moves = relationship_moves
        self.written, self.removed, self.refreshed = written, removed, refreshed
        self.dependency_revisions = dependency_revisions or {}
        self.dependency_limit = dependency_limit
        self.name_walk_step = name_walk_step
        self.pending_dependencies: set[str] = set()
        self.name_lookup_work = False
        # A store that an older build set up has no link tables until the registry pass creates
        # them and derives every page's rows (``rederive``), so a commit before then writes none.
        # Released owner1 stores stay writable before the owner2 job creates its optional projections.
        self.projections = frozenset(name for (name,) in tx.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
        # The owner pass installs continuation receipts before it rebuilds relationships.
        self.stored_relationships = include_relationships and {
            "store_relationships", "graph_dependency_pass",
        } <= self.projections
        self.links = "inbound_links" in self.projections
        self.lineage = include_lineage
        self.unit_links = "graph_unit_links" in self.projections
        self.unit_categories = epistemic_graph.UNIT_CATEGORIES in self.projections
        self.unit_aliases = "store_unit_aliases" in self.projections
        self.unit_names = {block_names.TABLE, block_names.CONFLICTS} <= self.projections
        self.unit_referrer_review = referrer_review.TABLE in self.projections
        self.stamp_unit_links = self.unit_links and epistemic_graph.unit_links_generation_current(tx)
        # Both columns arrive together in the owner pass's DDL; a store lacking either writes neither.
        self.graph_derived_columns = all(
            any(row[1] == column for row in tx.execute(f"PRAGMA table_info({table})"))
            for table, column in (("graph_dependencies", "body_link"), ("graph_edges", "raw_target"))
        )

        self.admission = tx.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'page_admission'"
        ).fetchone() is not None
        # The scope-set tables arrive with the owner pass as well; a store without them writes no row.
        self.scope_sets = self.admission and set(scope_sets.TABLES) <= self.projections
        self._scope_basis: scope_sets.Basis | None = None
        self._scope_basis_read = False
        self._scope_rows: list[tuple[str, bytes | None, ParsedPage | None]] = []
        # Likewise the prior-path index: the registry pass creates it and derives every page's rows.
        self.priors = tx.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'prior_paths'"
        ).fetchone() is not None
        self._relayout: object | None = None
        #: The prior paths whose claimants this commit changes; links naming them re-resolve.
        self.prior_names: dict[str, set[str]] = {}
        self.prior_changed: set[str] = set()
        #: The earlier paths that each metered original's note claims for it (`_original_claims`).
        self.original_claims: dict[str, tuple[str, ...]] = {}
        # The prior paths that a metered page claims or gives up: links that name one re-resolve to it.
        # One basis for the commit, so that the registry loads once and not once per page parse.
        self.type_basis = epistemic_graph.producer_type_basis(root)
        self.fragment_landing = _FragmentLanding(tx, root, self.page_bytes, indexed_names=self.unit_names)
        self.fixed_seconds = time.monotonic() - began

    def _replace_scope_set(self, rel: str, raw: bytes | None, page: ParsedPage | None) -> None:
        """Hold the page's scope-set row until the lineage step has derived the classes the row reads."""
        self._scope_rows.append((rel, raw, page))

    def _write_scope_sets(self) -> None:
        """Replace each held page's stored scope set, reading the policy and the epoch once for this derivation."""
        rows, self._scope_rows = self._scope_rows, []
        if any(raw is not None for _, raw, _ in rows) and not self._scope_basis_read:
            began = time.monotonic()
            self._scope_basis, self._scope_basis_read = scope_sets.current_basis(self.root), True
            self.fixed_seconds += time.monotonic() - began
        # The row reads the page's effective classes as this transaction has just derived them.
        with sensitivity_lineage.reading(self.tx):
            for rel, raw, page in rows:
                self.give_way()
                scope_sets.replace_row(self.tx, self.root, rel, raw, page, self._scope_basis)

    def _write_lineage(self) -> None:
        """The page step: each page's lineage, after the graph rows whose relations it reads."""
        paths = [*self.written, *self.refreshed, *self.removed]
        if not paths or not self.lineage or not sensitivity_lineage.owner_tables_present(self.tx):
            return
        began = time.monotonic()
        rules = sensitivity_lineage.claim_rules(self.root)
        held = frozenset(sensitivity_classes.held_keys(self.root))
        self.fixed_seconds += time.monotonic() - began

        def source(rel: str) -> bytes | None:
            found = self.source(rel)
            return None if found is None else found[0]

        sensitivity_lineage.derive_pages(
            self.tx, self.root, paths, source, rules=rules, held=held, give_way=self.give_way,
        )

    def relayout(self) -> object:
        """The relayout record as this transaction sees it, read once per commit."""
        if self._relayout is None:
            from .. import relayout_record

            def record_bytes(rel: str) -> bytes | None:
                found = self.source(rel)
                return None if found is None else found[0]

            self._relayout = relayout_record.load(self.root, read_bytes=record_bytes)
        return self._relayout

    def _replace_priors(self, rel: str, raw: bytes | None) -> None:
        if self.priors:
            before = {
                row[0]
                for row in self.tx.execute(
                    "SELECT prior_path FROM prior_paths WHERE path = ?", (rel,)
                ).fetchall()
            }
            rows = () if raw is None else memory_refs.prior_path_rows(rel, raw, self.relayout())
            memory_refs.replace_prior_rows(self.tx, rel, rows)
            after = {row[0] for row in rows}
            if before or after:
                self.prior_names[rel] = before | after
            if before != after:
                self.prior_changed.add(rel)

    # ------------------------------------------------------------------ sources

    def source(self, rel: str) -> tuple[bytes, int] | None:
        """The exact bytes and modification time of the page at ``rel`` (``read.page_source``)."""
        return read.page_source(self.tx, self.root, rel)

    def page_bytes(self, rel: str) -> bytes:
        if not self.target_exists(rel):
            raise FileNotFoundError(rel)
        found = self.source(rel)
        if found is None:
            raise FileNotFoundError(rel)
        return found[0]

    def target_exists(self, rel: str) -> bool:
        return read.link_target_exists(self.tx, self.root, rel)

    def _entity_names(self) -> name_mentions.NameIndex:
        """The Entity registry at the exact canonical revision this drain reads.

        Built once per Entity name generation, which every commit that may change a name renews.
        """
        generation = name_mention_pass.entity_generation(self.tx)
        cached = name_mention_pass.cached_names(self.root, generation)
        if cached is not None:
            return cached
        revision = self.before_triple[1] if self.before_triple is not None else None
        resident = semantic_contract.borrow_published_corpus(self.root) if revision is not None else None
        prefix = entity_recurrence.entities_prefix()
        if resident is not None and resident.store_revision == revision:
            facts = ((path, page.frontmatter) for path, page in resident.pages(path_prefix=prefix))
        else:
            # Migration also runs this against a view over the staged canonical table.
            facts = (
                (path, json.loads(frontmatter or "{}"))
                for path, frontmatter in self.tx.execute(
                    "SELECT path, frontmatter_json FROM store_pages WHERE path >= ? AND path < ? ORDER BY path",
                    (prefix, prefix + read.AFTER),
                )
            )
        names = name_mentions.index_frontmatter(self.root, facts)
        name_mention_pass.remember_names(self.root, generation, names)
        return names

    # ------------------------------------------------------------------ run

    def run(self) -> ResolverDelta:
        began = time.monotonic()
        held = self.carried_catalogue
        if held is None:
            held = resident_catalogue.held(self.root, self.before_triple)
        # The rows and resolver that the catalogue held before this commit: kept ones are read here, never edited.
        before, before_resolver = held if held is not None else (self._resolver_entries(), None)
        self.fixed_seconds += time.monotonic() - began
        derived = self._write_lexical_and_identity()
        if self.links:
            self._write_inbound()
        after_entries = {
            rel: title for rel, (title, in_resolver) in derived.items() if in_resolver
        }
        delta = ResolverDelta(
            tuple(after_entries.items()),
            (*self.removed, *(rel for rel in derived if rel not in after_entries)),
        )
        began = time.monotonic()
        if before_resolver is None:
            before_resolver = vault.WikilinkResolver.from_entries(self.root, before.items())
        carries = self.before_triple is not None or self.carried_catalogue is not None
        if (
            carries and not self.written and not self.removed
            and all(rel in before and before[rel] == title for rel, title in delta.entries)
            and not any(rel in before for rel in delta.deleted)
        ):
            # A refresh with unchanged names can share the maps. Only the transaction's bound claims differ.
            delta = replace(delta, catalogue=(before, before_resolver))
            resolver = copy(before_resolver)
        else:
            resolver = before_resolver.fork()
            resolver.on_entries_changed(delta.entries, delta.deleted)
            if carries:
                after_rows = {**before, **dict(delta.entries)}
                for rel in delta.deleted:
                    after_rows.pop(rel, None)
                # The transaction's graph must not bind claims on the resident resolver.
                delta = replace(delta, catalogue=(after_rows, resolver))
                resolver = resolver.fork()
        if self.priors:
            from .. import prior_claims

            # The graph resolves prior paths by the claims this commit leaves, as a cold build does.
            resolver.bound_claims = prior_claims.from_connection(self.root, self.tx)
        graph = _GraphInputs(
            resolver=resolver,
            stamps=epistemic_graph.graph_registry_stamps(self.root),
            type_basis=self.type_basis,
            entity_names=self._entity_names(),
        )
        self.fixed_seconds += time.monotonic() - began
        if self.unit_referrer_review and self.removed:
            self.tx.execute(
                "DELETE FROM store_unit_referrer_reviews WHERE source_path IN (SELECT value FROM json_each(?))",
                (json.dumps(self.removed),),
            )
        for rel in self.removed:
            epistemic_graph.drop_page_graph_rows(
                self.tx, rel, unit_links=self.unit_links, unit_categories=self.unit_categories,
            )
        self._write_graph_batch(list(derived), graph, charge=self.metered)
        dependents, linking = self._dependents(before, after_entries, before_resolver, resolver)
        if named := self._name_mention_dependents(graph.entity_names, set(dependents)):
            dependents = sorted({*dependents, *named})
        self._write_graph_batch(dependents, graph, charge=linking, require_live=True)
        if self.stamp_unit_links:
            epistemic_graph.stamp_unit_links_generation(self.tx)
        self.give_way()
        self._write_lineage()
        self.give_way()
        self._write_scope_sets()
        return replace(delta, pending_dependencies=frozenset(self.pending_dependencies),
                       name_lookup_work=self.name_lookup_work, fixed_seconds=self.fixed_seconds)

    def graph_rows(self, rels: list[str]) -> ResolverDelta:
        """Derive the graph rows of ``rels`` alone (`rederive_graph_rows`)."""
        began = time.monotonic()
        held = self.carried_catalogue or resident_catalogue.held(self.root, self.before_triple)
        if held is None:
            # The caller keeps it for the next batch, which would otherwise build it over every page again.
            entries = self._resolver_entries()
            held = entries, vault.WikilinkResolver.from_entries(self.root, entries.items())
        inputs = self._continuation_inputs(held)
        self.fixed_seconds += time.monotonic() - began
        self._write_graph_batch(rels, inputs, require_live=True)
        if self.stamp_unit_links:
            epistemic_graph.stamp_unit_links_generation(self.tx)
        return ResolverDelta((), (), catalogue=held, fixed_seconds=self.fixed_seconds)

    def _continuation_inputs(
        self, held: tuple[dict[str, str | None], vault.WikilinkResolver] | None = None,
    ) -> _GraphInputs:
        held = held or resident_catalogue.held(self.root, self.before_triple)
        # The continuation only binds claims and never edits the shared name maps.
        resolver = (
            copy(held[1]) if held is not None else
            vault.WikilinkResolver.from_entries(self.root, self._resolver_entries().items())
        )
        if self.priors:
            from .. import prior_claims

            resolver.bound_claims = prior_claims.from_connection(self.root, self.tx)
        return _GraphInputs(
            resolver, epistemic_graph.graph_registry_stamps(self.root), self.type_basis, self._entity_names(),
        )

    def resume_dependencies(self, cursor: dependency_pass.DependencyPass) -> bool:
        """Re-derive one bounded batch of linkers and advance the cursor in this transaction."""
        inputs = self._continuation_inputs()
        paths, following = cursor.batch(
            self.tx, self.dependency_limit, include_relationships=self.stored_relationships,
        )
        live_paths = set(paths) - {cursor.path}
        self._write_graph_batch(
            sorted(live_paths), inputs, charge=live_paths if self.reserve_graph is not None else frozenset(),
            require_live=True,
        )
        if self.stamp_unit_links:
            epistemic_graph.stamp_unit_links_generation(self.tx)
        if following is not None:
            dependency_pass.save(self.tx, following)
            return False
        return True

    def resume_name_mentions(self, keys: list[str], reached: dict[str, tuple[int, str]]) -> None:
        """Re-derive one bounded step of the name walks of ``keys`` and record where each stands."""
        walks = name_mention_pass.for_keys(self.tx, keys)
        if not walks:
            return
        inputs = self._continuation_inputs()
        found, remaining, ended = name_mention_pass.advance(
            self.tx, walks, names=inputs.entity_names, covered=frozenset(),
            candidates=name_mention_pass.StoreCandidates(self.tx, self.root),
        )
        reached.update((walk.name_key, (walk.phase, walk.after)) for walk in remaining)
        self._write_graph_batch(sorted(found), inputs, require_live=True)
        if self.stamp_unit_links:
            epistemic_graph.stamp_unit_links_generation(self.tx)
        name_mention_pass.store(self.tx, remaining, ended)

    def _name_mention_dependents(self, names: name_mentions.NameIndex, scheduled: set[str]) -> set[str]:
        """The first step of the name walks that this batch's Entities started. The rest of each walk
        runs after every due intent. Its pages draw on no room (``name_mention_pass.advance``)."""
        entities = [rel for rel in (*self.written, *self.removed) if rel in self.dependency_revisions]
        walks = name_mention_pass.for_paths(self.tx, entities) if entities and self.name_walk_step else []
        if not walks:
            return set()
        self.name_lookup_work = True
        found, remaining, ended = name_mention_pass.advance(
            self.tx, walks, names=names,
            covered={*self.written, *self.refreshed, *self.removed, *scheduled},
            candidates=name_mention_pass.StoreCandidates(self.tx, self.root),
        )
        name_mention_pass.store(self.tx, remaining, ended)
        return set(found)

    def _resolver_entries(self) -> dict[str, str | None]:
        """The ``(path, title)`` of every page that the catalogue holds in the vault scope.

        These are the rows that file mode builds its graph resolver from, read before this commit
        changes any of them.
        """
        return dict(self.tx.execute(
            f"SELECT path, title FROM {lexstore.lexical_source(self.tx, 'pages')} WHERE in_vault = 1"
        ).fetchall())

    # ------------------------------------------------------------------ lexical and identity rows

    def _write_lexical_and_identity(self) -> dict[str, tuple[str | None, bool]]:
        """Replace the lexical and identity rows of each page that the commit gives bytes to.

        Returns each such page's title and whether the resolver holds it, which is the resolver's
        entry for the page after the commit. A page that has no bytes any more loses its rows.
        """
        if self.written or self.refreshed:
            lexstore.clear_incompatible_catalogue_stamp(self.tx)
        for rel in self.removed:
            lexstore.delete_page_rows(self.tx, rel, projections=self.projections)
            if self.unit_names:
                block_names.replace_page(self.tx, rel, None)
            memory_refs.replace_identity_row(self.tx, rel, None)
            self._replace_priors(rel, None)
            if self.admission:
                page_admission.replace_row(self.tx, rel, None)
            if self.scope_sets:
                self._replace_scope_set(rel, None, None)
        derived: dict[str, tuple[str | None, bool]] = {}
        for rel in (*self.written, *self.refreshed):
            self.give_way()
            found = self.source(rel)
            lexstore.delete_page_rows(self.tx, rel, projections=self.projections)
            if found is None:
                if self.unit_names:
                    block_names.replace_page(self.tx, rel, None)
                memory_refs.replace_identity_row(self.tx, rel, None)
                self._replace_priors(rel, None)
                if self.admission:
                    page_admission.replace_row(self.tx, rel, None)
                if self.scope_sets:
                    self._replace_scope_set(rel, None, None)
                derived[rel] = (None, False)
                continue
            raw, mtime_ns = found
            in_kb, in_vault = lexstore.page_membership(rel)
            prepared = self.prepared_lexical.get(rel)
            if prepared is None:
                prepared = prepare_lexical_page(
                    self.root, rel, raw, mtime_ns, self.type_basis,
                )
                self.prepared_lexical[rel] = prepared
            page, rows = prepared.page, prepared.rows
            if rows is not None:
                lexstore.write_page_rows(self.tx, rows, projections=self.projections)
            if self.unit_names:
                block_names.replace_page(self.tx, rel, rows.structure_json if rows is not None else None)
            if self.admission:
                if page is None and not (in_kb or in_vault) and rel.lower().endswith(".md"):
                    page = find_corpus.parse_page(
                        self.root / rel, mtime_ns / 1e9, self.root, content=raw, resolved_relative=rel,
                    )
                page_admission.replace_row(self.tx, rel, raw, page)
                if self.scope_sets:
                    self._replace_scope_set(rel, raw, page)
            identity = memory_refs.identity_row(self.root, rel, raw)
            memory_refs.replace_identity_row(self.tx, rel, identity)
            self._replace_priors(rel, raw if identity is not None else None)
            derived[rel] = (
                None if rows is None else rows.columns["title"],
                rows is not None and in_vault,
            )
        return derived

    def _write_inbound(self) -> None:
        """Replace the inbound-link rows of each page that the commit gives bytes to or removes.

        A page's link rows depend on its own bytes alone, so no dependent page is touched. The
        index holds every page that the vault walk reaches, inside the managed root or not.
        """
        for rel in self.removed:
            vault.replace_inbound_rows(self.tx, rel, None)
        for rel in (*self.written, *self.refreshed):
            found = self.source(rel) if read.walk_member(rel) else None
            vault.replace_inbound_rows(self.tx, rel, None if found is None else found[0])

    def parse(self, rel: str, raw: bytes, mtime_ns: int) -> _Parsed:
        """The parsed page and its parent state, as file mode derives them from the same bytes."""
        return _parse(self.root, rel, raw, mtime_ns, self.type_basis)

    # ------------------------------------------------------------------ graph rows

    def _graph_page(self, rel: str) -> _GraphPage | None:
        # File mode builds the graph from the managed root walk alone: a refreshed page outside it
        # has lexical rows and no graph rows, or it would get a node under a path that has no file.
        if not lexstore.page_membership(rel)[0] or (found := self.source(rel)) is None:
            return None
        raw, mtime_ns = found
        prepared = self.prepared_lexical.get(rel)
        if prepared is None:
            page, state = self.parse(rel, raw, mtime_ns)
            lexical = None
        else:
            page, state, lexical = prepared
        if page is None or state is None:
            return None
        return _GraphPage(raw, page, state, lexical, epistemic_graph.graph_dependencies(state))

    def _write_graph_batch(
        self, paths: list[str], graph: _GraphInputs, *,
        charge: set[str] | frozenset[str] = frozenset(),
        require_live: bool = False,
    ) -> None:
        for start in range(0, len(paths), self.dependency_limit):
            batch = paths[start:start + self.dependency_limit]
            if require_live:
                # A committed deletion can leave projected source bytes until its turn.
                owned = read.owned_as_pages(self.root, batch)
                held = {rel for (rel,) in self.tx.execute(
                    "SELECT path FROM store_pages WHERE path IN (SELECT value FROM json_each(?))",
                    (json.dumps([rel for rel in batch if owned[rel]]),),
                )}
                batch = [rel for rel in batch if not owned[rel] or rel in held]
            pages = []
            for rel in batch:
                self.give_way()
                page = self._graph_page(rel)
                targets = epistemic_graph.fragment_dependency_targets(
                    self.root, graph.resolver, page.dependencies, source_path=rel,
                ) if page is not None else set()
                pages.append((rel, page, targets))
            self.fragment_landing.prime({
                epistemic_graph._page_rel(canonical) for _, _, targets in pages for canonical, _ in targets
            })
            for rel, page, targets in pages:
                self.give_way()
                self._write_graph(rel, page, graph, targets=targets, charge=rel in charge)

    def _write_graph(
        self, rel: str, page: _GraphPage | None, graph: _GraphInputs, *,
        targets: set[tuple[str, str]], charge: bool,
    ) -> None:
        """Replace the graph rows of ``rel`` with the ones its bytes derive, or drop them."""
        rows = None
        if page is not None:
            lexical = page.lexical
            rows = epistemic_graph.page_graph_rows(
                self.root, rel, page.raw, page=page.page, state=page.state,
                resolver=graph.resolver, type_basis=graph.type_basis,
                target_exists=self.target_exists,
                landing=self.fragment_landing.with_aliases(targets) if self.unit_aliases else self.fragment_landing,
                prepared_structure=(
                    json.loads(lexical.structure_json) if lexical and lexical.structure_json else None
                ),
                prepared_unit_rows=lexical.unit_rows if lexical else None,
                prepared_dependencies=page.dependencies, unit_links=self.unit_links,
                entity_names=graph.entity_names,
                prepared_mention_regions=lexical.mention_regions if lexical else None,
            )
        if self.unit_referrer_review:
            referrer_review.replace_source(self.tx, rel, () if rows is None else rows.unit_links)
        if rows is None:
            if charge and self.reserve_graph is not None:
                self.reserve_graph(rel, (), True)  # leaves of the deleted rows draw on the reservation
            epistemic_graph.drop_page_graph_rows(
                self.tx, rel, unit_links=self.unit_links, unit_categories=self.unit_categories,
            )
        else:
            epistemic_graph.write_page_graph_rows(
                self.tx, rows, graph.stamps, derived_columns=self.graph_derived_columns,
                unit_links=self.unit_links, unit_categories=self.unit_categories,
                relationship_batches=(
                    self._relationship_edge_batches(rel, page)
                    if self.stored_relationships and page is not None else ()
                ),
                # Pages that link to an original re-derive in the same transaction, so their
                # graph rows draw on the same reservation as the original's own.
                before_write=self.reserve_graph if charge else None,
            )

    def _relationship_edge_batches(
        self, rel: str, page: _GraphPage,
    ) -> Iterator[tuple[epistemic_graph.GraphEdge, ...]]:
        """Stream only the active adjacency of current anchors during graph replacement."""
        # Keyed like the stored unit identities, which hold the stored reference.
        parent_ref = context_refs.stored(page.state.parent_ref)
        bound = {
            (rel, unit.anchor, parent_ref): unit for unit in page.state.document.units
            if unit.anchor is not None and unit.unit_ref is not None
        }
        if not bound:
            return
        sources = {unit.id: unit for unit in relationships.identities_at(self.tx, set(bound)).values()}
        landing = _FragmentLanding(self.tx, self.root, self.page_bytes, indexed_names=False)
        source_ids = sorted(sources)
        for start in range(0, len(source_ids), read.KEYS_PER_QUERY):
            source_batch = {key: sources[key] for key in source_ids[start:start + read.KEYS_PER_QUERY]}
            cursor = None
            while True:
                stored = tuple(relationships.outgoing_unit_batch(
                    self.tx, source_batch, after=cursor, limit=read.KEYS_PER_QUERY,
                ))
                if not stored:
                    break
                found = self._land_relationship_batch(rel, bound, stored, landing)
                if found:
                    yield tuple(found)
                if len(stored) < read.KEYS_PER_QUERY:
                    break
                last = stored[-1].relationship
                cursor = last.source_unit_id, last.relation_type, last.id

    def _land_relationship_batch(
        self, rel: str, bound: Mapping[relationships.UnitLocator, semantic_units.SemanticUnit],
        stored: tuple[relationships.BoundRelationship, ...],
        landing: _FragmentLanding,
    ) -> list[epistemic_graph.GraphEdge]:
        landing.retain_batch({item.target.parent_path for item in stored if item.target is not None})
        found = []
        for item in stored:
            anchor = item.target.anchor if item.target is not None else None
            parent_ref = item.target.parent_ref if item.target is not None else item.relationship.target_page_ref
            target_key = epistemic_graph._file_key(item.target_path)
            target_kind = None
            if anchor is not None:
                target_key, _, details = landing(item.target_path, anchor)
                if details["fragment_resolution"] != "unit":
                    continue
                target_kind = details.get("target_kind")
            found.append(epistemic_graph.stored_relationship_edge(
                item.relationship.id, item.relationship.relation_type, bound[item.source.locator], rel,
                item.target_path, target_key, parent_ref, anchor, target_kind,
            ))
        return found

    # ------------------------------------------------------------------ dependents

    def _paths_and_priors(self, paths: set[str]) -> set[str]:
        names = paths | {prior for path in paths for prior in self.prior_names.get(path, ())}
        # A Markdown original keeps its bytes when it moves, so its note claims the paths it left. The
        # pages that link to one re-derive on the original's account, as if the original claimed it.
        return names | {claim for path in paths & self.metered for claim in self._original_claims(path)}

    def _original_claims(self, rel: str) -> tuple[str, ...]:
        """The earlier paths of the original at ``rel`` that its capture note's lineage claims.

        The note is read from the store, not from this batch: an intent that failed runs alone.
        """
        if (known := self.original_claims.get(rel)) is not None:
            return known
        claims: tuple[str, ...] = ()
        for note in originals.companion_paths(rel):
            found = self.source(note)
            if found is None or not page_lineage.may_hold_lineage(found[0]):
                continue
            front, _ = page_lineage.read_front_of_bytes(found[0])
            if page_lineage.bound_original(front) == rel:
                claims = page_lineage.original_paths(front)
                break
        self.original_claims[rel] = claims
        return claims

    def _dependents(
        self,
        before: dict[str, str | None],
        after: dict[str, str | None],
        before_resolver: vault.WikilinkResolver,
        after_resolver: vault.WikilinkResolver,
    ) -> tuple[list[str], set[str]]:
        """The pages outside the commit whose links re-resolve, from the transaction's own tables.

        A page that appears, goes or changes its title can move any link, in either direction: the
        links that start resolving to it and the links that stop. Any other edit moves only the
        links that name a unit of the page with a ``#`` fragment, as file mode re-derives them.
        Also returns the ones among them that re-resolve because of a metered path.
        """
        # A prior path that gains or loses a claimant moves the links that name it.
        moved = set(self.removed) | self.prior_changed | self.relationship_moves
        edited: set[str] = set()
        for rel in (*self.written, *self.refreshed):
            if rel not in self.existing and rel not in before:
                moved.add(rel)
            elif before_resolver.title_key_for_path(rel) != after_resolver.title_key_for_path(
                rel
            ) or (rel in before) != (rel in after):
                moved.add(rel)
            else:
                edited.add(rel)
        edited -= moved
        resolvers = (before_resolver, after_resolver)
        receipted = (edited | moved) & self.dependency_revisions.keys()
        chunked = receipted - self.metered
        if "graph_dependency_pass" not in self.projections:
            chunked.clear()
        # Authored dependents of originals draw on the original batch's capacity floor.
        # Stored dependents use the same receipt across bounded, separately reserved batches.
        stored_only = receipted & self.metered if self.stored_relationships else set()
        found = epistemic_graph.dependent_paths(
            self.tx, self._paths_and_priors(moved - chunked), resolvers,
        )
        found |= epistemic_graph.dependent_paths(
            self.tx, self._paths_and_priors(edited - chunked), resolvers, fragments_only=True,
        )
        previous = dependency_pass.for_paths(self.tx, sorted(chunked | stored_only))
        covered = set(self.written) | set(self.refreshed) | set(self.removed)
        scheduled = covered | found
        assigned: set[tuple[str, bool]] = set()
        remaining = self.dependency_limit
        metered_dependents: set[str] = set()
        for target in sorted(chunked | stored_only, key=lambda path: (self.dependency_revisions[path], path)):
            self.give_way()  # the discovery reads linkers per target page
            keys = (
                epistemic_graph._dependency_changed_keys(self._paths_and_priors({target}), *resolvers)
                if target not in stored_only else set()
            )
            fragments_only = target not in moved
            if older := previous.get(target):
                # A newer edit keeps the dropped names the earlier receipt still has to re-land.
                keys.update(older.keys)
                fragments_only = fragments_only and older.fragments_only
            # One receipt owns each shared lookup key for the transaction. The oldest receipt
            # keeps reads of this revision waiting even when later pages share its unfinished key.
            unassigned = tuple(key for key in sorted(keys) if (key, fragments_only) not in assigned)
            assigned.update((key, fragments_only) for key in unassigned)
            cursor = dependency_pass.DependencyPass(
                target, self.dependency_revisions[target], unassigned, fragments_only,
            )
            # A folder restore already derived its own links against all restored pages.
            # Spend the continuation budget only on sources that still need to run.
            paths, following = cursor.batch(
                self.tx, remaining, covered=scheduled, include_relationships=self.stored_relationships,
            )
            remaining -= len(paths)
            found.update(paths)
            scheduled.update(paths)
            if target in stored_only:
                metered_dependents.update(paths)
            if following is not None:
                dependency_pass.save(self.tx, following)
                self.pending_dependencies.add(target)
        linking = metered_dependents
        if self.metered:
            # Only the pages that link to an original re-derive on its account; the dependents of the
            # batch's other pages draw on no room, as in a batch that carries no original.
            linking |= epistemic_graph.dependent_paths(
                self.tx, self._paths_and_priors(moved & self.metered), resolvers,
            )
            linking |= epistemic_graph.dependent_paths(
                self.tx, self._paths_and_priors(edited & self.metered), resolvers, fragments_only=True,
            )
        # A page of the commit is derived already; the rest follow in path order, so a kill-free
        # replay of the same commit writes the same rows.
        return sorted(found - covered), linking

