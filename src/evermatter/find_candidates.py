"""Candidate lane acquisition and fusion for semantic find()."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .embedding_index import ChunkRef

from . import find_policy, find_results, find_types, request_budget
from .find_types import FindTimings, GraphProvenance, ParsedPage, RankingInputs
from .graph_released import governed_reads
from .ranking_config import LANE_ORDER, RankingConfig

log = logging.getLogger(__name__)
_span = find_types.timing_span
_mark_source = find_types.timing_mark_source

PageOf = Callable[[str], ParsedPage | RankingInputs | None]


@dataclass(frozen=True)
class PreparedQuery:
    """An encoder result or failure retained only for its current request."""

    index: Any = None
    identity: Any = None
    vector: Any = None
    error: Exception | None = None
    deferred: bool = False
    non_applicable_reason: str | None = None

    def encoded(self) -> tuple[Any, Any]:
        if self.error is not None:
            raise self.error
        if self.vector is None:
            from . import recall_space

            raise recall_space.ServingEncoderCold("query input was deferred before selection")
        return self.identity, self.vector


@dataclass
class PreparedQueryInputs:
    """The serving, building, and image inputs needed before SQL selection."""

    unit: PreparedQuery | None = None
    page: PreparedQuery | None = None
    clip: PreparedQuery | None = None
    serving: Any = None
    building: Any = None
    embeddings_deferred: bool = False

    def require_current_serving(self, vault_root: Path) -> None:
        """Keep prepared rankings out of a cache for another serving sidecar."""
        from . import index_paths, recall_space

        path = getattr(self.serving, "path", None)
        if path is not None and path != index_paths.sidecar_path(vault_root):
            raise recall_space.VectorSpaceMismatch("serving sidecar changed after preparation")


def _prepare_clip_query(vault_root: Path, query: str) -> PreparedQuery:
    """Decide applicability before readiness or encoding, once per request."""
    from . import embeddings, readiness

    if not embeddings.clip_enabled() or not query.strip():
        return PreparedQuery(non_applicable_reason="clip_disabled")
    try:
        index = embeddings.get_clip_index(vault_root)
        if not index.has_vectors():
            return PreparedQuery(index, non_applicable_reason="no_image_vectors")
        if readiness.should_defer("clip"):
            return PreparedQuery(index, deferred=True)
        with embeddings.query_turn():
            return PreparedQuery(index, vector=embeddings.embed_clip_text(query))
    except Exception as error:  # noqa: BLE001 - the image lane reports the retained failure.
        return PreparedQuery(error=error)


def prepare_query_inputs(
    vault_root: Path, query: str, *, unit: bool, page: bool, timings: Any = None,
) -> PreparedQueryInputs:
    """Run encoders before retaining catalogue rows; replay failures in their lanes."""
    from . import embeddings, readiness, recall_migration, runtime_resources

    prepared = PreparedQueryInputs()

    def encode(index: Any) -> PreparedQuery:
        identity = getattr(index, "identity", None)
        try:
            # The query's own turn: it never queues behind a bulk batch or a model load on the shared slot.
            with _span(timings, "vector.embed"):
                vector = embeddings.encode_query(index, query)
            return PreparedQuery(index, identity, vector)
        except Exception as error:  # noqa: BLE001 - the existing lane classifies this failure.
            return PreparedQuery(index, identity, error=error)

    with _span(timings, "query_prepare"):
        prepared.embeddings_deferred = readiness.should_defer("embeddings")
        if (
            (unit or page) and query.strip()
            and not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
            and not prepared.embeddings_deferred
        ):
            try:
                prepared.serving = embeddings.get_embedding_index(vault_root)
            except Exception as error:  # noqa: BLE001 - each existing lane replays its own failure.
                if unit:
                    prepared.unit = PreparedQuery(error=error)
                if page:
                    prepared.page = PreparedQuery(error=error)
            else:
                if unit:
                    prepared.unit = encode(prepared.serving)
                    if isinstance(prepared.unit.error, runtime_resources.ModelBusyError):
                        return prepared
                if page:
                    try:
                        prepared.building = recall_migration.building_sidecar(vault_root)
                        selected = (
                            embeddings.get_building_index(vault_root, prepared.building)
                            if prepared.building is not None else prepared.serving
                        )
                        shared = prepared.unit
                        if (
                            shared is not None and shared.error is None
                            and (
                                prepared.building is None
                                or prepared.serving.identity in (None, selected.identity)
                            )
                        ):
                            prepared.page = PreparedQuery(selected, shared.identity, shared.vector)
                        else:
                            prepared.page = encode(selected)
                    except Exception as error:  # noqa: BLE001 - replay inside the page lane.
                        prepared.page = PreparedQuery(error=error)
            dense = prepared.page if page else prepared.unit
            if dense is not None and isinstance(dense.error, runtime_resources.ModelBusyError):
                return prepared
        if page:
            prepared.clip = _prepare_clip_query(vault_root, query)
    return prepared


class RankingRows(Mapping[str, "RankingInputs | None"]):
    """A store-mode request's ranking rows, read in batches as ranking reaches them.

    `ensure` reads the paths that no batch has read yet in one query. A row read for
    a page brings its emitted parent's row along, as `ranking_metadata` returns it.
    A lookup of a path no batch has read reads it first, so an answer never comes
    from a partial read; the ranking steps call `ensure` before they look up.
    """

    def __init__(self, fetch: Callable[[set[str]], Mapping[str, RankingInputs | None]]) -> None:
        self._fetch = fetch
        self._rows: dict[str, RankingInputs | None] = {}
        self._read: set[str] = set()

    def ensure(self, paths: Iterable[str]) -> None:
        wanted = {path for path in paths if path not in self._read}
        if not wanted:
            return
        rows = self._fetch(wanted)
        self._rows.update(rows)
        self._read |= wanted
        self._read.update(rows)

    def __getitem__(self, path: str) -> RankingInputs | None:
        if path not in self._read:
            self.ensure((path,))
        return self._rows[path]

    def __contains__(self, path: object) -> bool:
        if not isinstance(path, str):
            return False
        if path not in self._read:
            self.ensure((path,))
        return path in self._rows

    def __iter__(self) -> Iterator[str]:
        return iter(self._rows)

    def __len__(self) -> int:
        return len(self._rows)


class RankedCandidates:
    """Fused candidates in their final order, ranked only as deep as a reader iterates.

    `rank(n)` returns the multiplier pass bounded at `n`: its first `n` entries are
    the exact final order, and the rest keep raw order
    (`find_policy.apply_post_rrf_multipliers`). A reader that walks past the depth
    ranked so far doubles it and ranks again, up to `ceiling`, the depth an unbounded
    request ranks at. So a reader sees the order of `rank(ceiling)`, however many
    candidates it skips. Each candidate's ranking row is read before it is yielded.
    """

    def __init__(
        self,
        rank: Callable[[int], list[tuple[str, float]]],
        depth: int,
        ceiling: int,
        rows: RankingRows,
    ) -> None:
        self._rank = rank
        self._ceiling = ceiling
        # At least one, so the doubling grows: an adopted config may set the depth to zero.
        self._depth = min(max(depth, 1), ceiling)
        self._rows = rows
        self.fused = rank(self._depth)

    def _settled(self) -> bool:
        return self._depth >= self._ceiling or self._depth >= len(self.fused)

    def __iter__(self) -> Iterator[tuple[str, float]]:
        index = 0
        while index < len(self.fused):
            if not self._settled() and index >= self._depth:
                self._depth = min(2 * self._depth, self._ceiling)
                self.fused = self._rank(self._depth)
                continue
            # Rows are read one ranked depth at a time, so a reader that stops early reads no more.
            end = min(len(self.fused), index + max(self._depth, 1)) if self._settled() else self._depth
            self._rows.ensure(path for path, _score in self.fused[index:end])
            while index < end:
                yield self.fused[index]
                index += 1


@dataclass(frozen=True)
class ListedScores:
    """What `CandidateBundle.score_listed` read: the lane's chance floor and each admitted page's best row.

    `floor(choices)` is the level that the best of that many rows reaches by chance on the lane's own scan
    (`chance_band.chance_level`). `best` holds `(score, ChunkRef, rows)` by path.
    """

    floor: Callable[[int], float | None]
    best: Mapping[str, tuple[float, ChunkRef, int]]


@dataclass
class CandidateBundle:
    """All candidate-lane state needed to build semantic find hits."""

    fused: list[tuple[str, float]]
    had_rankings: bool
    vector_ranking: list[str]
    bm25_ranking: list[str]
    keyword_ranking: list[str]
    clip_ranking: list[str]
    graph_ranking: list[str]
    temporal_ranking: list[str]
    chunk_text_by_path: dict[str, str | ChunkRef]
    bm25_score_by_path: dict[str, float]
    vector_score_by_path: dict[str, float]
    clip_score_by_path: dict[str, float]
    clip_frame_ts_by_path: dict[str, float | None]
    frame_attribution: dict[str, tuple[str, float | None]]
    graph_in_degree_by_path: dict[str, int]
    graph_provenance_by_path: dict[str, GraphProvenance]
    usage_map: dict[str, float]
    lane_rankings: dict[str, list[str]]
    lane_weights: dict[str, float]
    lane_statuses: dict[str, dict[str, Any]]
    rrf_k: int
    raw_fused_score_by_path: dict[str, float]
    adjusted_score_by_path: dict[str, float]
    multiplier_chain_by_path: dict[str, list[dict[str, float | str]]] | None
    #: Why the request crosses scripts, or None (see `_lexical_visibility`).
    lexical_crossing: str | None = None
    #: Pages whose lexical votes fusion withheld, with the rank each lexical
    #: lane gave them before it did (`WITHHELD_REASON`). The lane rankings above
    #: are the ones fusion used, so they no longer hold these pages.
    lexical_votes_withheld: dict[str, dict[str, int]] = field(default_factory=dict)
    #: The word rank that fusion gave a page in the vector lane while the page waits for its vector. The page is
    #: not in `vector_ranking`, or it has a lower rank there: only its opening is encoded.
    vector_stand_ins: dict[str, int] = field(default_factory=dict)
    frame_sources: dict[str, str] = field(default_factory=dict)
    #: The pages in which a search restricted to pictures looks for the query's words (`picture_words.pages_to_check`).
    word_pages: list[tuple[str, str]] = field(default_factory=list)
    ranking_pages: Mapping[str, RankingInputs | None] = field(default_factory=dict)
    neutral_prefix: tuple[str, ...] = ()
    #: The fused candidates in final order for a reader that walks them; `fused`
    #: when the whole list is already in final order.
    ranked: Iterable[tuple[str, float]] | None = None
    #: The best row of each given page that the vector lane may rank, by path, with the lane's chance
    #: level (`score_listed` in `collect_candidates`); None when the lane scanned no resident matrix for
    #: the cited-recording step, so chance is unknown.
    score_listed: Callable[[Collection[str]], ListedScores | None] | None = None

    def in_order(self) -> Iterable[tuple[str, float]]:
        return self.fused if self.ranked is None else self.ranked

    def every_fused_page_has_row(self) -> bool:
        paths = [path for path, _score in self.fused]
        if isinstance(self.ranking_pages, RankingRows):
            self.ranking_pages.ensure(paths)
        return all(self.ranking_pages.get(path) is not None for path in paths)


def empty_bundle(
    *,
    usage_map: dict[str, float] | None = None,
    lane_statuses: dict[str, dict[str, Any]] | None = None,
    rrf_k: int = 60,
) -> CandidateBundle:
    return CandidateBundle(
        fused=[],
        had_rankings=False,
        vector_ranking=[],
        bm25_ranking=[],
        keyword_ranking=[],
        clip_ranking=[],
        graph_ranking=[],
        temporal_ranking=[],
        chunk_text_by_path={},
        bm25_score_by_path={},
        vector_score_by_path={},
        clip_score_by_path={},
        clip_frame_ts_by_path={},
        frame_attribution={},
        graph_in_degree_by_path={},
        graph_provenance_by_path={},
        usage_map=usage_map or {},
        lane_rankings={name: [] for name in LANE_ORDER},
        lane_weights={name: 1.0 for name in LANE_ORDER},
        lane_statuses=lane_statuses or {},
        rrf_k=rrf_k,
        raw_fused_score_by_path={},
        adjusted_score_by_path={},
        multiplier_chain_by_path=None,
    )


def collapse_frame_children(
    ranking: list[str],
    vault_root: Path,
    page_of: PageOf,
    attribution: dict[str, tuple[str, float | None]],
    *aux_maps: dict,
    parent_hints: Mapping[str, str | None] | None = None,
    recall_paths: AbstractSet[str] | None = None,
    metadata_paths: AbstractSet[str] | None = None,
    frame_sources: dict[str, str] | None = None,
    hides_parent: Callable[[str], bool] | None = None,
    members: dict[str, set[str]] | None = None,
) -> list[str]:
    """Remap scene-frame candidates onto their parent video sidecar, and part pages onto their Source.

    A parent that `hides_parent` names counts as absent. `members`, when given, collects every candidate that each
    returned path stands for.
    """
    if not ranking:
        return ranking
    out: list[str] = []
    seen: set[str] = set()
    from . import extraction_parts, recall_policy

    def admitted(rel: str) -> bool:
        return (
            rel in recall_paths
            if recall_paths is not None
            else recall_policy.is_recall_candidate(vault_root, vault_root / rel)
        )

    for rel in ranking:
        if not admitted(rel):
            continue
        # Offline hints select hydration. Managed ranking retains the admitted
        # generation; only selected output and frame evidence reopen Markdown.
        page = (
            None
            if metadata_paths is None and parent_hints is not None and parent_hints.get(rel) is None and rel in parent_hints
            else page_of(rel)
        )
        parent_sidecar = page.emitted_parent if page is not None else None
        member = rel
        if page is not None and page.part_of is not None and not extraction_parts.listed(vault_root / rel):
            continue  # a part left over from a longer extraction is no text of its Source
        if parent_sidecar:
            if (
                admitted(parent_sidecar)
                and not (hides_parent is not None and hides_parent(parent_sidecar))
                and (
                    parent_sidecar in metadata_paths
                    if metadata_paths is not None
                    else recall_policy.is_recall_candidate(vault_root, vault_root / parent_sidecar)
                    and (vault_root / parent_sidecar).exists()
                )
            ):
                attribution.setdefault(parent_sidecar, (page.media_file or rel, page.frame_ts))
                if frame_sources is not None:
                    frame_sources.setdefault(parent_sidecar, rel)
                for m in aux_maps:
                    if rel in m:
                        v = m.pop(rel)
                        m.setdefault(parent_sidecar, v)
                rel = parent_sidecar
            elif page.part_of is not None:
                # A part is its Source's text, never a memory of its own: with no
                # admitted Source, no part is reported.
                continue
        if members is not None:
            members.setdefault(rel, set()).add(member)
        if rel in seen:
            continue
        seen.add(rel)
        out.append(rel)
    return out


LexicalVisibility = find_policy.LexicalVisibility
_LEXICALLY_VISIBLE = find_policy.LEXICALLY_VISIBLE
CROSSING_VOTES_WITHHELD = find_policy.CROSSING_VOTES_WITHHELD
CROSSING_UNMATCHED = find_policy.CROSSING_UNMATCHED
WITHHELD_REASON = find_policy.WITHHELD_REASON


def _lexical_visibility(
    *,
    query: str,
    vector_ranking: list[str],
    lexical_rankings: tuple[list[str], ...],
    lane_weights: tuple[float, ...],
    rrf_k: int,
    window: int,
    page_of: PageOf,
    stand_ins: Mapping[str, int] | None = None,
) -> LexicalVisibility:
    """The dense-lead guard over admitted ranking fields or offline pages."""
    return find_policy.lexical_visibility(
        query=query,
        vector_ranking=vector_ranking,
        lexical_rankings=lexical_rankings,
        lane_weights=lane_weights,
        rrf_k=rrf_k,
        window=window,
        view_of=page_of,
        stand_ins=stand_ins,
    )


#: Pages wait, and none of them may be named to the caller, not even by a sentence without a number.
WAITING_UNTOLD = 0


def _waiting_pages(
    vault_root: Path, rankable: AbstractSet[str], word_pages: AbstractSet[str], *, unchecked: bool,
    pages_waiting_out: list[int | None] | None,
) -> frozenset[str]:
    """The pages that wait for their vector and that the caller's vector lane may rank; their number goes out.

    `unchecked` says that the sidecar cannot name every such page. Only the pages that the word lanes found are then
    compared, and no number goes out: the reply already says that search is starting up. A caller from whom something
    may be withheld learns that a page that it may read waits, and never how many do. When only other pages wait,
    `WAITING_UNTOLD` goes out: the result must not be cached, and the caller must hear nothing.
    """
    from .governance import egress
    from .vault_store import read as store_read
    from .vault_store import vector_coverage

    found = vector_coverage.unready(vault_root, word_pages & rankable if unchecked else rankable)
    if found is None or not found.waiting:
        return frozenset()
    # The lane read its rows at this floor too: a page whose vector the caller may not use takes no rank for it.
    cut = store_read.sidecar_cut(vault_root, "named_pages")
    restricted = egress.caller_restricted(vault_root)
    if cut is None and restricted:
        return frozenset()  # nothing here says which of the pages this caller may know of
    waiting = found.waiting if cut is None else frozenset(filter(cut.keeps, found.waiting))
    if waiting and not unchecked and pages_waiting_out is not None:
        if not restricted:
            told: int | None = len(waiting)
        else:
            told = None if store_read.any_released(vault_root, sorted(waiting)) else WAITING_UNTOLD
        pages_waiting_out.append(told)
    return waiting


def _word_ranks(paths: AbstractSet[str], lexical_rankings: tuple[list[str], ...]) -> dict[str, int]:
    """The rank that each of `paths` takes from the word lanes: the first lane's that holds it, so BM25's first."""
    ranks: dict[str, int] = {}
    if paths:
        for lane in lexical_rankings:
            for rank, path in enumerate(lane, start=1):
                if path in paths:
                    ranks.setdefault(path, rank)
    return ranks


def bm25_lane(
    vault_root: Path,
    query: str,
    *,
    k: int,
    scope: str,
    freshness: tuple | None,
    allowed_paths: set[str] | None,
    admitted_paths: set[str] | None,
    repair: bool,
    timings: FindTimings | None = None,
    stage: str = "bm25",
) -> list[tuple[str, float]]:
    """Rank pages by BM25: the maintained catalogue, or the in-process corpus where none is kept.

    Raises `lexstore.CatalogUnavailable` when the catalogue has no complete answer, so an index that is
    not ready never reads as no match. `stage` is the timing span that the caller opened around the read.
    """
    from . import bm25, lexstore

    if not repair and lexstore.maintained_content_index_enabled():
        result = lexstore.search_bm25_result(
            vault_root,
            query,
            k=k,
            scope=scope,
            freshness=freshness,
            allowed_paths=allowed_paths,
            admitted_paths=admitted_paths,
        )
        if not result.readiness.complete:
            _mark_source(timings, stage, find_types.SOURCE_DECLINED)
            raise lexstore.CatalogUnavailable(result.readiness)
        _mark_source(timings, stage, find_types.SOURCE_INDEX)
        return list(result.value or [])
    # The in-process corpus path: it builds from the scope when
    # cold, so it is `computed`, never `index`.
    _mark_source(timings, stage, find_types.SOURCE_COMPUTED)
    return bm25.search(
        vault_root,
        query,
        k=k,
        scope=scope,
        freshness=freshness,
        allowed_paths=allowed_paths,
        admitted_paths=admitted_paths,
        repair=repair,
    )


def collect_candidates(
    vault_root: Path,
    *,
    query: str,
    query_norm: str,
    limit: int,
    scope: str,
    mode: str,
    graph: bool,
    temporal: bool,
    intent: str | None,
    prefer_compiled: bool,
    prefer_source_passages: bool = False,
    prefer_active: bool,
    prefer_used: bool,
    config: RankingConfig,
    timings: FindTimings | None,
    snapshot: Any,
    page_of: PageOf,
    keyword_match_paths: Callable[..., list[str]],
    outbound_wikilink_paths: Callable[..., list[str]],
    get_query_resolver: Callable[..., object],
    record_degradation: Callable[[str], None],
    degraded_out: list[str] | None,
    failed_out: list[str] | None,
    recall_paths: AbstractSet[str],
    lexical_repair: bool = True,
    eligible_paths: set[str] | None = None,
    filtered: bool = False,
    media_restricted: bool = False,
    picture_release: Callable[[str], bool] | None = None,
    admitted_paths: set[str] | None = None,
    capture_trace: bool = False,
    query_vector_provider: Callable[[], Any] | None = None,
    prepared_queries: PreparedQueryInputs | None = None,
    shadow: Callable[[list[str]], list[str]] | None = None,
    waiting: AbstractSet[str] = frozenset(),
    status_basis: Any = None,
    type_basis: Any = None,
    ranking_metadata: Callable[[set[str]], Mapping[str, RankingInputs | None]] | None = None,
    bounded_ranking: bool = False,
    pages_waiting_out: list[int | None] | None = None,
) -> CandidateBundle:
    """Collect vector/BM25/keyword/CLIP/graph/temporal lanes and fuse them.

    `shadow` optionally removes identities no lane may attest -- the caller's
    exact pending-visibility overlay owns those generations -- and is applied to
    every lane this collector builds itself, at its source, before rank lookups,
    frame collapsing, eligibility, graph seeding, fusion and every lane cap
    consume it. The keyword lane is excluded because it arrives from the
    caller's own provider already shadowed. Default None is a strict no-op.

    `waiting` holds every page under pending custody, also one that `shadow` keeps
    because the word index holds its current text. Its vectors, image rows and graph
    edges can still hold an older text, so those lanes leave it out before they take
    their best rows, and it neither seeds the graph nor receives an edge.

    `filtered` says `eligible_paths` holds the caller's own filters, so the pool
    reaches their whole eligible set. Admission alone never deepens it: every
    lane already ranks only `eligible_paths`, so each hands fusion its top
    `candidate_k` admitted pages, as it would over a corpus without the rest.

    `bounded_ranking` (store mode, with `ranking_metadata`) reads ranking rows
    only for the candidates a step reads: the pages whose stored row names an
    emitted parent, the graph seeds, and the prefix of the fused list that the
    multiplier pass and its reader visit (`RankedCandidates`). The lanes, and the
    order a reader sees, stay those of the full pass over the filtered pool.

    A page that the store marks as waiting for its vector takes its word rank in the vector lane too, as a
    statement does (`find` ranks units so): a page that nothing has compared with the query must not rank below
    every page that was. A page without a vector for another reason, and one that no word lane found, gain nothing.
    `pages_waiting_out` receives one entry when such pages exist among those this search ranks: their number, None
    for a caller who may not learn it, or `WAITING_UNTOLD` when the caller must hear nothing. While the vector index
    is being built, no page takes a rank this way.
    """
    from . import (
        embeddings,
        epistemic_graph,
        fusion,
        lexstore,
        readiness,
        recall_migration,
        recall_space,
        runtime_resources,
        source_corrections,
    )

    usage_map: dict[str, float] = {}
    if prefer_used:
        from . import usage as usage_module
        usage_map = usage_module.activation_map(config)

    # The depth a reader of the fused list needs (`_find_semantic` builds at most `limit * 3`
    # hits); a filter's pool deepens the lanes, and the bounded pass reads past it on demand.
    window_k = max(limit * config.candidate_multiplier, config.candidate_floor)
    candidate_k = max(
        window_k,
        len(eligible_paths) if filtered and eligible_paths is not None else 0,
    )
    semantic_paths = (
        recall_paths if eligible_paths is None else (recall_paths & eligible_paths)
    )
    if waiting:
        semantic_paths = semantic_paths - waiting

    def _eligible(ranking: list[str]) -> list[str]:
        return [
            path
            for path in ranking
            if path in recall_paths and (eligible_paths is None or path in eligible_paths)
        ]
    frame_attribution: dict[str, tuple[str, float | None]] = {}
    frame_sources: dict[str, str] = {}
    lane_statuses: dict[str, dict[str, Any]] = {}

    vector_ranking: list[str] = []
    #: Whether the vector lane left out pages that may wait for their vector, and whether it can name them all.
    vector_gap = vector_unchecked = False
    #: Scores pages the vector lane may rank, for the cited-recording step; None when the lane did not run.
    listed_scorer: Callable[[Collection[str]], ListedScores | None] | None = None
    chunk_text_by_path: dict[str, str | ChunkRef] = {}
    vector_score_by_path: dict[str, float] = {}
    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        if capture_trace:
            lane_statuses["vector"] = {
                "status": "disabled",
                "reason": "embeddings_disabled",
                "model": embeddings.MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("vector")
    elif readiness.should_defer("embeddings") or (
        prepared_queries is not None and prepared_queries.embeddings_deferred
    ):
        if capture_trace:
            lane_statuses["vector"] = {
                "status": "warming",
                "reason": "model_warming",
                "model": embeddings.MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("vector")
        if degraded_out is not None:
            degraded_out.append("embeddings")
    elif request_budget.skipped_at_deadline("vector"):
        if capture_trace:
            lane_statuses["vector"] = {
                "status": "unavailable",
                "reason": "request_budget",
                "model": embeddings.MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("vector")
    else:
        try:
            with _span(timings, "vector"):
                if prepared_queries is not None:
                    prepared = prepared_queries.page
                    if prepared is None:
                        raise recall_space.ServingEncoderCold("page query was not prepared")
                    encoded_for, query_vec = prepared.encoded()
                    prepared_queries.require_current_serving(vault_root)
                    idx, serving, building = (
                        prepared.index, prepared_queries.serving, prepared_queries.building
                    )
                    if recall_migration.building_sidecar(vault_root) != building:
                        raise recall_space.VectorSpaceMismatch(
                            "building sidecar changed after preparation"
                        )
                    if timings is not None:
                        timings.skipped("vector.index")
                        timings.skipped("vector.embed")
                else:
                    with _span(timings, "vector.index", source=find_types.SOURCE_INDEX):
                        idx = serving = embeddings.get_embedding_index(vault_root)
                        building = recall_migration.building_sidecar(vault_root)
                        if building is not None:
                            # A building sidecar may use another encoder space.
                            idx = embeddings.get_building_index(vault_root, building)
                    with _span(timings, "vector.embed"):
                        if query_vector_provider is not None and (
                            building is None or serving.identity in (None, idx.identity)
                        ):
                            encoded_for, query_vec = query_vector_provider()
                        else:
                            encoded_for = getattr(idx, "identity", None)
                            query_vec = embeddings.encode_query(idx, query)
                recall_space.require_same_space(idx, encoded_for, query_vec)
                sources = [idx]
                if building is not None:
                    # Live writes since the build began are only in the serving
                    # sidecar. It joins only when it records exactly the space
                    # the query was encoded in, so two spaces never mix.
                    if serving.identity is not None and serving.identity == (
                        encoded_for or recall_space.current_identity(len(query_vec))
                    ):
                        sources.append(serving)
                    if degraded_out is not None:
                        degraded_out.append("embeddings")
                elif degraded_out is not None and recall_migration.coverage_unchecked(vault_root):
                    degraded_out.append("embeddings")
                    vector_unchecked = True
                def search_rows(
                    incomplete: list[str], population: list[Any] | None = None,
                ) -> list[tuple[str, int, Any, float]]:
                    """The lane's best rows among its admitted pages, under its own masks, floor and sources.

                    `population` receives each source's scores of the rows it admitted, when its scan has them.
                    """
                    rows = []
                    for source in sources:
                        search = source.select_chunks if isinstance(source, embeddings.EmbeddingIndex) else source.search
                        hits = search(
                            query_vec,
                            k=candidate_k * 3,
                            allowed_paths=semantic_paths,
                            # A managed service never loads a cold corpus matrix on
                            # a request thread; a one-shot caller has no later
                            # request to serve and keeps the inline load.
                            **(
                                {
                                    "encoded_for": encoded_for,
                                    "defer_cold_load": readiness.runtime_managed(),
                                    "incomplete_out": incomplete,
                                    # A ranking lane of `find` reads at its admission floor (D8, D9).
                                    "floor": "named_pages",
                                    **({"population_out": population} if population is not None else {}),
                                }
                                if isinstance(source, embeddings.EmbeddingIndex)
                                else {}
                            ),
                        )
                        if building is not None and source is idx:
                            # The build holds a changed page's old rows until its
                            # catch-up pass: they answer for text it no longer has.
                            current = recall_migration.current_in_build(vault_root, idx, {hit[0] for hit in hits})
                            hits = [hit for hit in hits if hit[0] in current]
                        rows.extend(hits)
                    return rows

                levels: list[Callable[[int], float | None] | None] = []

                def score_listed(paths: Collection[str]) -> ListedScores | None:
                    """Each of `paths` that the lane may rank, with its best row, and the lane's chance level.

                    The cited-recording step reads a note's listed pages here, so it sees exactly what
                    this lane would admit for the caller (D5): the same allowed set, page cut and matrix.
                    Rows are scored by bisection, never by a second scan. The bundle offers this only
                    after a resident matrix scan scored the lane's population, so chance can be measured; None when
                    that matrix holds no durable row proofs or its scores cannot calibrate chance; the step then
                    keeps the lane's own ranking (D2). The level is computed on the first call only.
                    """
                    if not levels:
                        from . import chance_band

                        levels.append(chance_band.chance_level(
                            population[0], alpha=float(config.working_set_semantic_alpha),
                            min_population=int(config.working_set_semantic_min_population),
                        ))
                    level = levels[0]
                    if level is None:
                        return None
                    allowed = set(paths) & semantic_paths
                    best = idx.best_chunks(query_vec, allowed, floor="named_pages") if allowed else {}
                    return None if best is None else ListedScores(level, best)

                with _span(timings, "vector.search"):
                    incomplete: list[str] = []
                    # The population of one matrix scan, kept only for the cited-recording step; a building
                    # sidecar's second source has its own space, and the disk profile scans no matrix.
                    population: list[Any] = []
                    chunk_hits = search_rows(
                        incomplete, population if prefer_source_passages and building is None else None,
                    )
                    if len(population) == 1 and isinstance(idx, embeddings.EmbeddingIndex):
                        listed_scorer = score_listed
                # Rows that the store does not vouch for answer nothing: that is no proved miss.
                unproved = bool(incomplete) and not chunk_hits
                vector_gap = building is None and (bool(incomplete) or vector_unchecked)
                if unproved and degraded_out is not None and "embeddings" not in degraded_out:
                    degraded_out.append("embeddings")
                best_per_file: dict[str, tuple[float, str | ChunkRef]] = {}
                for fp, _idx, ctext, score in chunk_hits:
                    existing = best_per_file.get(fp)
                    if existing is None or score > existing[0]:
                        best_per_file[fp] = (score, ctext)
                vector_ranking = sorted(
                    best_per_file.keys(), key=lambda p: -best_per_file[p][0]
                )[:candidate_k]
                chunk_text_by_path = {p: best_per_file[p][1] for p in vector_ranking}
                vector_score_by_path = {p: best_per_file[p][0] for p in vector_ranking}
                if capture_trace:
                    lane_statuses["vector"] = {
                        "status": (
                            "unavailable" if unproved
                            else "participated" if vector_ranking else "available_nonmatching"
                        ),
                        **({"reason": "coverage_incomplete"} if unproved else {}),
                        "backend": type(idx).__name__,
                        "model": encoded_for.model if isinstance(encoded_for, recall_space.SpaceIdentity) else recall_space.serving_model(idx),
                        "metric": {
                            "name": "cosine_similarity",
                            "direction": "higher",
                            "range": [-1.0, 1.0],
                            "rounding": 6,
                        },
                    }
        except ImportError as e:
            if capture_trace:
                lane_statuses["vector"] = {
                    "status": "unavailable",
                    "reason": "dependency_unavailable",
                    "model": embeddings.MODEL_NAME,
                }
            log.info("vector search unavailable (%s); keyword/BM25-only ranking", e)
            if timings is not None:
                timings.error("vector", e)
        except runtime_resources.ModelBusyError:
            raise
        except recall_space.ServingEncoderCold as e:
            if capture_trace:
                lane_statuses["vector"] = {
                    "status": "warming",
                    "reason": e.reason,
                    "model": embeddings.MODEL_NAME,
                }
            log.info("vector search deferred (%s); ranking without the dense lane", e)
            if timings is not None:
                timings.skipped("vector")
            if degraded_out is not None:
                degraded_out.append("embeddings")
        except recall_space.VectorSpaceMismatch as e:
            # The sidecar holds another encoder's vectors: the dense lane is
            # absent until it is rebuilt in this space, and the others serve.
            if capture_trace:
                lane_statuses["vector"] = {
                    "status": "unavailable",
                    "reason": recall_space.VectorSpaceMismatch.reason,
                    "model": embeddings.MODEL_NAME,
                }
            log.info("vector search unavailable (%s); ranking without the dense lane", e)
            if timings is not None:
                timings.skipped("vector")
            if degraded_out is not None:
                degraded_out.append("embeddings")
        except Exception as e:  # noqa: BLE001 - vector search is best-effort
            if capture_trace:
                lane_statuses["vector"] = {
                    "status": "failed",
                    "reason": "search_failed",
                    "model": embeddings.MODEL_NAME,
                }
            log.warning("vector search failed: %s; falling back to BM25-only", e)
            record_degradation("vector")
            if failed_out is not None:
                failed_out.append("vector")
            if timings is not None:
                timings.error("vector", e)
    clip_ranking: list[str] = []
    clip_score_by_path: dict[str, float] = {}
    clip_frame_ts_by_path: dict[str, float | None] = {}
    clip_input = (
        prepared_queries.clip if prepared_queries is not None
        else _prepare_clip_query(vault_root, query)
    )
    if clip_input is not None and clip_input.non_applicable_reason is not None:
        if capture_trace:
            lane_statuses["clip"] = {
                "status": "non_applicable" if clip_input.non_applicable_reason == "no_image_vectors" else "disabled",
                "reason": clip_input.non_applicable_reason,
                "model": embeddings.CLIP_MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("clip")
    elif clip_input is not None and clip_input.deferred:
        if capture_trace:
            lane_statuses["clip"] = {
                "status": "warming",
                "reason": "model_warming",
                "model": embeddings.CLIP_MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("clip")
        if degraded_out is not None:
            degraded_out.append("clip")
    elif request_budget.skipped_at_deadline("clip"):
        if capture_trace:
            lane_statuses["clip"] = {
                "status": "unavailable",
                "reason": "request_budget",
                "model": embeddings.CLIP_MODEL_NAME,
            }
        if timings is not None:
            timings.skipped("clip")
    else:
        try:
            with _span(timings, "clip"):
                if clip_input is None:
                    raise embeddings.ClipUnavailable("image query was not prepared")
                _identity, clip_qvec = clip_input.encoded()
                clip_idx = clip_input.index
                allowed_images = {
                    path.removesuffix(".md")
                    for path in semantic_paths
                    if path.endswith(".md")
                }
                clip_search = clip_idx.search_above_chance(
                    clip_qvec,
                    k=candidate_k * 8,
                    allowed_paths=allowed_images,
                    # The caller restricted this search to pictures. The band guards mixed results
                    # against a picture that matches only by chance; among pictures alone it only
                    # withholds. An alpha of 0 has no chance level, so the index applies no band.
                    alpha=0.0 if media_restricted else config.clip_semantic_alpha,
                    min_population=config.clip_semantic_min_population,
                )
                for img_rel, frame_ts, score in clip_search.hits:
                    if len(clip_ranking) >= candidate_k:
                        break
                    sidecar_rel = img_rel + ".md"
                    # Inside a restriction every row comes from the indexed eligible pages, so their
                    # sidecars exist; a stat per row would cost tens of ms at 20,000 pictures.
                    if sidecar_rel not in clip_score_by_path and (
                        (media_restricted and sidecar_rel in semantic_paths)
                        or (vault_root / sidecar_rel).exists()
                    ):
                        clip_ranking.append(sidecar_rel)
                        clip_score_by_path[sidecar_rel] = score
                        clip_frame_ts_by_path[sidecar_rel] = frame_ts
                if capture_trace:
                    lane_statuses["clip"] = {
                        "status": "participated" if clip_ranking else "available_nonmatching",
                        "backend": type(clip_idx).__name__,
                        "model": embeddings.CLIP_MODEL_NAME,
                        "band": clip_search.band,
                        "media_restricted": media_restricted,
                        "withheld_pages": clip_search.withheld_pages,
                        "metric": {
                            "name": "cosine_similarity",
                            "direction": "higher",
                            "range": [-1.0, 1.0],
                            "rounding": 6,
                        },
                    }
        except (embeddings.ClipUnavailable, MemoryError) as e:
            if capture_trace:
                lane_statuses["clip"] = {
                    "status": "unavailable",
                    "reason": "insufficient_memory" if isinstance(e, MemoryError) else "dependency_unavailable",
                    "model": embeddings.CLIP_MODEL_NAME,
                }
            log.warning("CLIP search unavailable (%s); skipping image search", e)
            record_degradation("clip")
            if failed_out is not None:
                failed_out.append("clip")
            if timings is not None:
                timings.error("clip", e)
        except runtime_resources.ModelBusyError:
            raise
        except Exception as e:  # noqa: BLE001 - image search is best-effort
            if capture_trace:
                lane_statuses["clip"] = {
                    "status": "failed",
                    "reason": "search_failed",
                    "model": embeddings.CLIP_MODEL_NAME,
                }
            log.warning("CLIP search failed: %s; skipping image search", e)
            record_degradation("clip")
            if failed_out is not None:
                failed_out.append("clip")
            if timings is not None:
                timings.error("clip", e)
    bm25_ranking: list[str] = []
    bm25_score_by_path: dict[str, float] = {}
    keyword_ranking: list[str] = []
    if mode == "vector":
        if capture_trace:
            lane_statuses["bm25"] = {
                "status": "non_applicable",
                "reason": "requested_mode_vector",
            }
            lane_statuses["keyword"] = {
                "status": "non_applicable",
                "reason": "requested_mode_vector",
            }
        if timings is not None:
            timings.skipped("bm25")
            timings.skipped("keyword")
        rankings = [r for r in (vector_ranking, clip_ranking) if r]
    else:
        try:
            with _span(timings, "bm25"):
                # The lane counts and ranks what the index holds; a replaced Source gives its place away.
                bm25_hits = source_corrections.silence(vault_root).refill(
                    lambda depth: bm25_lane(
                        vault_root,
                        query,
                        k=depth,
                        scope=scope,
                        freshness=snapshot.for_scope(scope),
                        allowed_paths=eligible_paths,
                        admitted_paths=admitted_paths,
                        repair=lexical_repair,
                        timings=timings,
                    ),
                    candidate_k,
                    lambda hit: (hit[0],),
                )
                bm25_ranking = [p for p, _ in bm25_hits]
                bm25_score_by_path = {p: float(score) for p, score in bm25_hits}
                if capture_trace:
                    lane_statuses["bm25"] = {
                        "status": "participated" if bm25_ranking else "available_nonmatching",
                        "backend": lexstore.cache_token(vault_root),
                        "metric": {
                            "name": "raw_bm25_score",
                            "direction": "higher",
                            "range": "backend_dependent",
                            "rounding": 6,
                            "caveat": "diagnostic; not comparable across backends or corpora",
                        },
                    }
        except lexstore.CatalogUnavailable:
            # The ranking query ends the search, not the lane: the caller names the stage on its refusal.
            raise
        except ImportError as e:
            if capture_trace:
                lane_statuses["bm25"] = {
                    "status": "unavailable",
                    "reason": "dependency_unavailable",
                }
            log.warning("BM25 unavailable (%s); using vector-only", e)
            if timings is not None:
                timings.error("bm25", e)
        except Exception as e:  # noqa: BLE001 - BM25 search is best-effort
            if capture_trace:
                lane_statuses["bm25"] = {
                    "status": "failed",
                    "reason": "search_failed",
                }
            log.warning("BM25 search failed: %s; using vector-only", e)
            if timings is not None:
                timings.error("bm25", e)
        with _span(timings, "keyword"):
            # Hydration is one of the four stages the contract names, so this
            # lane reports its source instead of carrying the static `computed`
            # default. `index` is the basis, not a courtesy: this lane's only
            # source of paths is the injected `keyword_match_paths` provider,
            # which resolves from the maintained lexical index and never
            # enumerates the scope. The branch that CAN enumerate is the
            # empty-query one in `find._find_keyword`, which marks itself
            # `computed` when it takes the walk.
            _mark_source(timings, "keyword", find_types.SOURCE_INDEX)
            # Over-fetch by the same factor the BM25 lane uses, and for the same
            # reason: `collapse_frame_children` and `_eligible` below can drop
            # members, so a lane that supplied exactly the fused depth could
            # arrive under it. Before this the lane supplied *everything* --
            # every matching page in the vault, on every call (#516).
            keyword_ranking = keyword_match_paths(
                vault_root,
                query_norm,
                scope,
                freshness=snapshot.for_scope(scope),
                repair=lexical_repair,
                k=candidate_k * 3,
            )
    if shadow is not None:
        # Before anything downstream reads a lane: a shadowed identity must not
        # seed the graph lane, reach the parent-hint seam, occupy a bounded lane
        # window, or take a fused position derived from its stale rank.
        #
        # Deliberately not `keyword_ranking`: that lane comes from the caller's
        # own `keyword_match_paths` provider, which has already suppressed the
        # identities the caller shadows AND merged back the generations only it
        # can attest. Shadowing it again here would delete that attestation.
        bm25_ranking = shadow(bm25_ranking)
    raw_rankings = (vector_ranking, clip_ranking, bm25_ranking, keyword_ranking)
    admitted_raw_paths = set().union(*raw_rankings) & recall_paths
    parent_hints: Mapping[str, str | None] | None = None
    if admitted_raw_paths:
        recall_checkpoint = snapshot.recall_checkpoint(scope)
        with _span(timings, "parent_hints"):
            hint_result = lexstore.emitted_parent_hints_result(
                vault_root,
                admitted_raw_paths,
                scope=scope,
                freshness=snapshot.for_scope(scope),
                recall_checkpoint=recall_checkpoint,
            )
            _mark_source(
                timings, "parent_hints",
                find_types.SOURCE_INDEX if hint_result.readiness.complete else find_types.SOURCE_DECLINED,
            )
        if hint_result.readiness.complete:
            parent_hints = hint_result.value
        elif lexstore.stopped_in_search(hint_result.readiness):
            request_budget.note_truncated("parent_hints")

    ranking_pages: dict[str, RankingInputs | None] = {}
    # An explain request reports every candidate's multipliers, so it reads every row up front.
    rows = (
        RankingRows(ranking_metadata)
        if bounded_ranking and ranking_metadata is not None and not capture_trace
        else None
    )
    ranking_of = page_of
    collapse_of = page_of
    if rows is not None:
        ranking_of = collapse_of = rows.get
        if admitted_raw_paths:
            # A page whose stored row names no emitted parent collapses as itself, so its row
            # is not read here. The hint comes from that same row; a page under pending
            # custody has a newer generation than the row, so its own row is read instead.
            ordinary: set[str] = set()
            if parent_hints is not None:
                ordinary = {
                    path for path in admitted_raw_paths if parent_hints.get(path, "") is None
                }
                if shadow is not None:
                    ordinary = set(shadow(list(ordinary)))
            parented = admitted_raw_paths - ordinary
            with _span(timings, "fusion"):
                rows.ensure(parented | {
                    parent for path in parented
                    if parent_hints is not None and (parent := parent_hints.get(path)) is not None
                })

            def collapse_view(rel: str) -> RankingInputs | None:
                return None if rel in ordinary else rows.get(rel)
            collapse_of = collapse_view
    elif ranking_metadata is not None:
        if admitted_raw_paths:
            with _span(timings, "fusion"):
                ranking_pages.update(ranking_metadata(admitted_raw_paths))
        ranking_of = collapse_of = ranking_pages.get
    metadata_paths = None
    if ranking_metadata is not None:
        metadata_paths = (rows if rows is not None else ranking_pages).keys()

    # A parent that the caller may not see counts as absent, so its child keeps its own place.
    from .governance import egress

    hides_parent = egress.hidden_parents(vault_root)
    vector_places = {path: place for place, path in enumerate(vector_ranking)}
    vector_ranking = collapse_frame_children(
        vector_ranking,
        vault_root,
        collapse_of,
        frame_attribution,
        chunk_text_by_path,
        vector_score_by_path,
        parent_hints=parent_hints,
        recall_paths=recall_paths,
        hides_parent=hides_parent,
        metadata_paths=metadata_paths,
        frame_sources=frame_sources,
    )
    # The page at whose place a Source stands in this lane, where that is not the Source itself.
    vector_sources = {
        path: source for path, source in frame_sources.items()
        if vector_places[source] < vector_places.get(path, len(vector_places))
    }
    vector_ranking = _eligible(vector_ranking)
    clip_ranking = collapse_frame_children(
        clip_ranking,
        vault_root,
        collapse_of,
        frame_attribution,
        clip_score_by_path,
        clip_frame_ts_by_path,
        parent_hints=parent_hints,
        recall_paths=recall_paths,
        hides_parent=hides_parent,
        metadata_paths=metadata_paths,
        frame_sources=frame_sources,
    )
    clip_ranking = _eligible(clip_ranking)
    from . import picture_words

    lexical_members: dict[str, set[str]] | None = {} if media_restricted and picture_words.enabled() else None
    bm25_ranking = collapse_frame_children(
        bm25_ranking,
        vault_root,
        collapse_of,
        frame_attribution,
        bm25_score_by_path,
        parent_hints=parent_hints,
        recall_paths=recall_paths,
        hides_parent=hides_parent,
        metadata_paths=metadata_paths,
        frame_sources=frame_sources,
        members=lexical_members,
    )
    bm25_ranking = _eligible(bm25_ranking)
    keyword_ranking = collapse_frame_children(
        keyword_ranking,
        vault_root,
        collapse_of,
        frame_attribution,
        parent_hints=parent_hints,
        recall_paths=recall_paths,
        hides_parent=hides_parent,
        metadata_paths=metadata_paths,
        frame_sources=frame_sources,
        members=lexical_members,
    )
    keyword_ranking = _eligible(keyword_ranking)
    # Taken before the visibility guard below withholds votes: what a picture says does not depend on its votes.
    word_pages = []
    if lexical_members:
        word_pages = picture_words.pages_to_check((bm25_ranking, keyword_ranking), lexical_members, picture_release)
        if rows is not None:
            rows.ensure(page for _result, page in word_pages)
    waiting_results: set[str] = set()
    if vector_gap and vector_ranking:
        with _span(timings, "fusion"):
            word_results = {*bm25_ranking, *keyword_ranking}
            # A frame or a part stands for its parent, so the page that brought the parent in is the one that waits.
            brought_by = {path: frame_sources.get(path, path) for path in word_results.difference(vector_ranking)}
            # A page that waits is in the vector lane by its opening, and takes the better of the two ranks.
            opened_by = {path: vector_sources.get(path, path) for path in word_results.intersection(vector_ranking)}
            waiting_now = _waiting_pages(
                vault_root, semantic_paths, {*brought_by, *brought_by.values(), *opened_by.values()},
                unchecked=vector_unchecked, pages_waiting_out=pages_waiting_out,
            )
            waiting_results = {
                path for path, member in brought_by.items() if path in waiting_now or member in waiting_now
            }
            waiting_results.update(path for path, member in opened_by.items() if member in waiting_now)
    visibility = _LEXICALLY_VISIBLE
    if mode != "vector" and vector_ranking:
        guard_weights = config.intent_weights(intent or find_policy.classify_intent(query))
        guard_view = ranking_of
        if rows is not None:
            lead = vector_ranking[0]
            rows.ensure((lead,))

            lanes_read = False

            def lane_view(path: str) -> RankingInputs | None:
                nonlocal lanes_read
                if path != lead and not lanes_read:
                    # Past the dense lead the guard walks the fused lanes: one read for all of
                    # them, once, so each later page is a lookup and the walk stays linear.
                    rows.ensure(
                        candidate for lane in (vector_ranking, bm25_ranking, keyword_ranking)
                        for candidate in lane
                    )
                    lanes_read = True
                return rows.get(path)
            guard_view = lane_view
        with _span(timings, "lexical_guard"):
            visibility = _lexical_visibility(
                query=query_norm,
                vector_ranking=vector_ranking,
                lexical_rankings=(bm25_ranking, keyword_ranking),
                lane_weights=tuple(guard_weights[:3]),
                rrf_k=config.rrf_k,
                window=candidate_k,
                page_of=guard_view,
                stand_ins=_word_ranks(waiting_results, (bm25_ranking, keyword_ranking)),
            )
    if capture_trace and mode != "vector":
        lane_statuses["keyword"] = {
            "status": "participated" if keyword_ranking else "available_nonmatching",
            "backend": "case_insensitive_substring",
            "metric": {"name": "rank", "direction": "lower", "rounding": "none"},
        }
    lexical_votes_withheld: dict[str, dict[str, int]] = {}
    if visibility.withheld:
        for lane_name, ranking in (("bm25", bm25_ranking), ("keyword", keyword_ranking)):
            for rank, path in enumerate(ranking, start=1):
                if path in visibility.withheld:
                    lexical_votes_withheld.setdefault(path, {})[lane_name] = rank
        bm25_ranking = [path for path in bm25_ranking if path not in visibility.withheld]
        keyword_ranking = [path for path in keyword_ranking if path not in visibility.withheld]
        if capture_trace:
            for lane_name in ("bm25", "keyword"):
                count = sum(1 for lanes in lexical_votes_withheld.values() if lane_name in lanes)
                if count and lane_name in lane_statuses:
                    # Additive and undeclared in `retrieval_models.LaneProfile`
                    # so the published outputSchema does not move.
                    lane_statuses[lane_name]["votes_withheld"] = {
                        "count": count,
                        "reason": WITHHELD_REASON,
                    }
    rankings = [
        r
        for r in (vector_ranking, bm25_ranking, keyword_ranking, clip_ranking)
        if r
    ]

    graph_ranking: list[str] = []
    graph_resolver_deferred = False
    graph_in_degree_by_path: dict[str, int] = {}
    graph_provenance_by_path: dict[str, GraphProvenance] = {}
    if not graph and timings is not None:
        timings.skipped("graph")
    if not graph:
        if capture_trace:
            lane_statuses["graph"] = {
                "status": "non_applicable",
                "reason": "request_disabled",
            }
    elif request_budget.skipped_at_deadline("graph"):
        graph = False
        if capture_trace:
            lane_statuses["graph"] = {
                "status": "unavailable",
                "reason": "request_budget",
            }
        if timings is not None:
            timings.skipped("graph")
    if graph:
        # A restricted caller resolves links over the pages it may see, as in a
        # vault without the others; `recall_paths` is already that view. The
        # owner keeps the whole-vault resolution and its cost.
        link_view = recall_paths.__contains__ if admitted_paths is not None else None
        graph_paths = recall_paths - waiting if waiting else recall_paths
        # After its filter, a lane gets a waiting page back when a frame or a part of that page matches.
        seed_lanes = tuple(
            [path for path in lane if path not in waiting] for lane in (vector_ranking, bm25_ranking)
        )
        with _span(timings, "graph"):
            primary_set: set[str] = set(vector_ranking) | set(bm25_ranking)
            vector_set: set[str] = set(vector_ranking)
            graph_seeds: list[str] = []
            seen_seed: set[str] = set()
            with _span(timings, "graph.seeds"):
                if rows is not None:
                    rows.ensure(
                        p for r in seed_lanes for p in r[:config.graph_seed_cap]
                    )
                for r in seed_lanes:
                    for p in r[:config.graph_seed_cap]:
                        if p in seen_seed:
                            continue
                        seen_seed.add(p)
                        if p in vector_set:
                            graph_seeds.append(p)
                            continue
                        page = ranking_of(p)
                        if page is None:
                            continue
                        if (
                            find_results.literal_tokens_present(page, query_norm)
                            or find_results.stem_tokens_present(page, query_norm)
                        ):
                            graph_seeds.append(p)
            # A request never stacks the O(corpus) cold proof of an inherited
            # sidecar (#1454): a one-shot caller proves inline when no proof is
            # running; a managed service proves in the background. Until a
            # verdict exists, the request serves without the lane.
            graph_index = epistemic_graph.EpistemicGraphIndex(
                vault_root, prove_cold_snapshots=epistemic_graph.SINGLE_FLIGHT
            )
            graph_state = graph_index.availability_state(prove=epistemic_graph.SINGLE_FLIGHT)
            if graph_state == "unproven":
                if degraded_out is not None:
                    degraded_out.append("graph")
                if capture_trace:
                    lane_statuses["graph"] = {
                        "status": "warming",
                        "reason": "graph_unproven",
                        "backend": "epistemic_graph",
                    }
            elif graph_state == "available":
                # Hybrid: seeds with a sidecar file node get typed expansion; seeds
                # outside the indexed scope (e.g. an out-of-KB page under
                # scope="vault" — rebuild_all only walks the KB tree) have no node
                # at all, so typed expansion alone would silently drop them. Those
                # seeds fall back to the legacy 1-hop wikilink expansion instead,
                # preserving pre-change recall for out-of-KB seeds.
                with _span(timings, "graph.sidecar", source=find_types.SOURCE_INDEX):
                    indexed = graph_index.indexed_paths(graph_seeds)
                    typed_seeds = [s for s in graph_seeds if s in indexed]
                    legacy_seeds = [s for s in graph_seeds if s not in indexed]
                    # The view re-resolves typed links with the request's resolver.
                    # Without one it cannot, so those seeds wait like legacy ones.
                    view_resolver = None
                    if link_view is not None and typed_seeds:
                        view_resolver = get_query_resolver(
                            vault_root, freshness=snapshot.projection_key("vault")
                        )
                        graph_resolver_deferred = view_resolver is None
                    neighbors = []
                    if typed_seeds and not graph_resolver_deferred:
                        # A restricted store caller's typed edges are the ones it is released, so a withheld
                        # page's edges spend none of the read's bounds.
                        with governed_reads(vault_root) as governed:
                            neighbors = graph_index.neighbors_for(
                                typed_seeds, keep=link_view, resolver=view_resolver, governed=governed,
                            )

                # Family precedence MUST be decided BEFORE target dedup: when a
                # target is reached by both a typed relation and a plain
                # links_to/unregistered edge, first-seen-wins would let arbitrary
                # edge order misclassify the target's tier and provenance. Group
                # every edge touching a target, then keep the highest-precedence
                # (lowest tier) edge as the surfacing/provenance edge. in-degree is
                # still tallied for EVERY edge, matching the existing invariant.
                with _span(timings, "graph.expand"):
                    best_tier_for_target: dict[str, int] = {}
                    best_rank_for_target: dict[str, tuple[int, int]] = {}
                    best_neighbor_for_target: dict[str, epistemic_graph.GraphNeighbor] = {}
                    first_pos_for_target: dict[str, int] = {}
                    for pos, neighbor in enumerate(neighbors):
                        target_rel = neighbor.other_rel
                        if target_rel not in graph_paths:
                            continue
                        # An ended relation is no current connection: it adds no in-degree.
                        if not neighbor.history:
                            graph_in_degree_by_path[target_rel] = (
                                graph_in_degree_by_path.get(target_rel, 0) + 1
                            )
                        if target_rel in primary_set:
                            continue
                        if eligible_paths is not None and target_rel not in eligible_paths:
                            continue
                        # An ended typed relation ranks with the plain links, not before them. Among equals the
                        # typed edge is the provenance, so the hit says which relation ended.
                        tier = 0 if neighbor.typed and not neighbor.history else 1
                        rank = (tier, 0 if neighbor.typed else 1)
                        current_best = best_rank_for_target.get(target_rel)
                        if current_best is None or rank < current_best:
                            best_tier_for_target[target_rel] = tier
                            best_rank_for_target[target_rel] = rank
                            best_neighbor_for_target[target_rel] = neighbor
                            first_pos_for_target[target_rel] = pos
                    typed_targets = sorted(
                        best_tier_for_target,
                        key=lambda t: (best_tier_for_target[t], first_pos_for_target[t]),
                    )
                    for target_rel in typed_targets:
                        neighbor = best_neighbor_for_target[target_rel]
                        graph_provenance_by_path[target_rel] = GraphProvenance(
                            relation_type=neighbor.relation_type,
                            direction=neighbor.direction,
                            seed=neighbor.seed_rel,
                            relation_label=neighbor.relation_label,
                            history=neighbor.history,
                        )
                    seen_target = set(typed_targets)

                    legacy_targets: list[str] = []
                    if legacy_seeds:
                        resolver = (
                            view_resolver
                            if link_view is not None and typed_seeds
                            else get_query_resolver(
                                vault_root, freshness=snapshot.projection_key("vault")
                            )
                        )
                        graph_resolver_deferred = resolver is None
                        # Passing None to the legacy helper would construct a
                        # resolver on the reader, undoing the admission decision.
                        for seed_rel in legacy_seeds if resolver is not None else ():
                            page = ranking_of(seed_rel)
                            if page is None:
                                continue
                            for target_rel in outbound_wikilink_paths(
                                page,
                                vault_root,
                                resolver=resolver,
                                allowed_paths=graph_paths,
                                visible=link_view,
                            ):
                                if target_rel not in graph_paths:
                                    continue
                                graph_in_degree_by_path[target_rel] = (
                                    graph_in_degree_by_path.get(target_rel, 0) + 1
                                )
                                if target_rel in primary_set or target_rel in seen_target:
                                    continue
                                if eligible_paths is not None and target_rel not in eligible_paths:
                                    continue
                                seen_target.add(target_rel)
                                legacy_targets.append(target_rel)

                    graph_ranking = typed_targets + legacy_targets
                if capture_trace:
                    lane_statuses["graph"] = {
                        "status": "participated" if graph_ranking else "available_nonmatching",
                        "backend": "epistemic_graph",
                        "metric": {"name": "rank", "direction": "lower", "rounding": "none"},
                    }
                if graph_ranking:
                    rankings.append(graph_ranking)
            else:
                # Fallback: the pre-existing 1-hop outbound-wikilink expansion,
                # byte-identical to the pre-change ordering. Do not refactor.
                # `graph.expand` is reported by BOTH branches, and the manual
                # timers this replaced split the fallback at exactly this point:
                # `graph.resolver` was resolver construction only, and everything
                # after it was `graph.expand`. Wrapping the whole branch in one
                # `graph.resolver` span both drops a stage other code reads and
                # bills the expansion loop as resolver time.
                with _span(timings, "graph.resolver"):
                    resolver = (
                        get_query_resolver(
                            vault_root, freshness=snapshot.projection_key("vault")
                        )
                        if graph_seeds else None
                    )
                    graph_resolver_deferred = bool(graph_seeds) and resolver is None
                with _span(timings, "graph.expand"):
                    seen_target = set()
                    for seed_rel in graph_seeds if resolver is not None else ():
                        page = ranking_of(seed_rel)
                        if page is None:
                            continue
                        for target_rel in outbound_wikilink_paths(
                            page,
                            vault_root,
                            resolver=resolver,
                            allowed_paths=graph_paths,
                            visible=link_view,
                        ):
                            if target_rel not in graph_paths:
                                continue
                            graph_in_degree_by_path[target_rel] = (
                                graph_in_degree_by_path.get(target_rel, 0) + 1
                            )
                            if target_rel in primary_set or target_rel in seen_target:
                                continue
                            if eligible_paths is not None and target_rel not in eligible_paths:
                                continue
                            seen_target.add(target_rel)
                            graph_ranking.append(target_rel)
                if graph_ranking:
                    rankings.append(graph_ranking)
                if capture_trace:
                    lane_statuses["graph"] = {
                        "status": "participated" if graph_ranking else "available_nonmatching",
                        "backend": "wikilink_fallback",
                        "metric": {"name": "rank", "direction": "lower", "rounding": "none"},
                    }

            if capture_trace and graph_resolver_deferred:
                lane_statuses["graph"] = {
                    "status": "warming",
                    "reason": "resolver_warming",
                    "backend": lane_statuses["graph"]["backend"],
                }

    if not rankings:
        return empty_bundle(
            usage_map=usage_map,
            lane_statuses=lane_statuses,
            rrf_k=config.rrf_k,
        )

    temporal_ranking: list[str] = []
    if temporal and find_policy.is_temporal_query(query):
        with _span(timings, "temporal"):
            pool: list[str] = []
            for lane in (vector_ranking, bm25_ranking, keyword_ranking, clip_ranking):
                pool.extend(lane)
            if rows is not None:
                rows.ensure(pool)
            temporal_ranking = find_policy.recency_ranking(pool, ranking_of, candidate_k)
        if capture_trace:
            lane_statuses["temporal"] = {
                "status": "participated" if temporal_ranking else "available_nonmatching",
                "backend": "updated_frontmatter",
                "metric": {"name": "rank", "direction": "lower", "rounding": "none"},
            }
    elif timings is not None:
        timings.skipped("temporal")
    if capture_trace and "temporal" not in lane_statuses:
        lane_statuses["temporal"] = {
            "status": "non_applicable",
            "reason": "query_not_temporal" if temporal else "request_disabled",
        }

    with _span(timings, "fusion"):
        intent_label = intent or find_policy.classify_intent(query)
        weights = config.intent_weights(intent_label)
        if media_restricted:
            weights = tuple(
                config.clip_media_restricted_weight if lane == "clip" else weight
                for lane, weight in zip(LANE_ORDER, weights, strict=True)
            )
        if shadow is not None:
            temporal_ranking = shadow(temporal_ranking)
        lane_rankings = [
            vector_ranking,
            bm25_ranking,
            keyword_ranking,
            clip_ranking,
            graph_ranking,
            temporal_ranking,
        ]
        active_lists: list[list[str]] = []
        active_weights: list[float] = []
        for lane, w in zip(lane_rankings, weights, strict=True):
            if lane:
                active_lists.append(lane)
                active_weights.append(w)
        vector_stand_ins = _word_ranks(waiting_results, (bm25_ranking, keyword_ranking))
        fused = fusion.reciprocal_rank_fusion_weighted(
            active_lists, active_weights, k=config.rrf_k, stand_ins=vector_stand_ins
        )
        if vector_stand_ins:  # the trace names a rank that stood in, and not one that was no better
            vector_ranks = {path: rank for rank, path in enumerate(vector_ranking, start=1)}
            vector_stand_ins = {
                path: rank for path, rank in vector_stand_ins.items() if rank < vector_ranks.get(path, rank + 1)
            }
        if ranking_metadata is not None and rows is None:
            missing = {path for path, _score in fused if path not in ranking_pages}
            if missing:
                ranking_pages.update(ranking_metadata(missing))
        prefetch = rows.ensure if rows is not None else None
        neutral_prefix = ()
        if prefer_source_passages:
            neutral = find_policy.apply_post_rrf_multipliers(
                fused, query, config, prefer_compiled=False, prefer_active=prefer_active,
                status_basis=status_basis, type_basis=type_basis, temporal=temporal,
                page_of=ranking_of, usage_map=usage_map, top_n=3, prefetch=prefetch,
            )
            neutral_prefix = tuple(path for path, _score in neutral[:3])
        raw_fused_score_by_path = dict(fused) if capture_trace else {}
        multiplier_chain_by_path: (
            dict[str, list[dict[str, float | str]]] | None
        ) = ({} if capture_trace else None)
        rrf_fused = fused

        def rank_to(depth: int) -> list[tuple[str, float]]:
            return find_policy.apply_post_rrf_multipliers(
                rrf_fused,
                query,
                config,
                prefer_compiled=prefer_compiled,
                prefer_active=prefer_active,
                status_basis=status_basis,
                type_basis=type_basis,
                temporal=temporal,
                page_of=ranking_of,
                usage_map=usage_map,
                evidence_out=multiplier_chain_by_path,
                top_n=depth,
                prefetch=prefetch,
            )

        ranked = None
        if rows is not None:
            # Rank the depth a reader needs; `RankedCandidates` ranks deeper when it reads on.
            ranked = RankedCandidates(rank_to, window_k, candidate_k, rows)
            fused = ranked.fused
        else:
            # Bound the pass at the depth this system already says it needs.
            # `candidate_k` is at least `limit * 5` and at least the 50-entry
            # floor, while the consumer in `_find_semantic` stops building hits
            # at `limit * 3` — so the exact prefix always covers what is read,
            # with headroom for the candidates that loop skips. Without this the
            # pass loads every fused page from disk purely to rank them (#283).
            fused = rank_to(candidate_k)
        adjusted_score_by_path = dict(fused) if capture_trace else {}

    trace_lane_rankings = (
        dict(zip(LANE_ORDER, lane_rankings, strict=True)) if capture_trace else {}
    )
    lane_weights = (
        dict(zip(LANE_ORDER, weights, strict=True)) if capture_trace else {}
    )

    return CandidateBundle(
        fused=fused,
        had_rankings=True,
        vector_ranking=vector_ranking,
        bm25_ranking=bm25_ranking,
        keyword_ranking=keyword_ranking,
        clip_ranking=clip_ranking,
        graph_ranking=graph_ranking,
        temporal_ranking=temporal_ranking,
        chunk_text_by_path=chunk_text_by_path,
        bm25_score_by_path=bm25_score_by_path if capture_trace else {},
        vector_score_by_path=vector_score_by_path,
        clip_score_by_path=clip_score_by_path,
        clip_frame_ts_by_path=clip_frame_ts_by_path,
        frame_attribution=frame_attribution,
        graph_in_degree_by_path=graph_in_degree_by_path,
        graph_provenance_by_path=graph_provenance_by_path,
        usage_map=usage_map,
        lane_rankings=trace_lane_rankings,
        lane_weights=lane_weights,
        lane_statuses=lane_statuses,
        score_listed=listed_scorer,
        rrf_k=config.rrf_k,
        raw_fused_score_by_path=raw_fused_score_by_path,
        adjusted_score_by_path=adjusted_score_by_path,
        multiplier_chain_by_path=multiplier_chain_by_path,
        lexical_crossing=visibility.crossing,
        lexical_votes_withheld=lexical_votes_withheld,
        vector_stand_ins=vector_stand_ins,
        frame_sources=frame_sources,
        word_pages=word_pages,
        ranking_pages=rows if rows is not None else ranking_pages,
        neutral_prefix=neutral_prefix,
        ranked=ranked,
    )
