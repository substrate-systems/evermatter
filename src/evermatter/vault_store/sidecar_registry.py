"""The registry of each sidecar file's tables: a table that joins a sidecar needs a decision about the page cut.

OpenSpec join-page-visibility-in-the-store, D9. A sidecar is a separate SQLite file with no authorizer, because its
readers rank in numpy and in process caches. A reader of a table that the registry cuts applies the request's page cut
itself (`read.sidecar_cut`), before any top-k, count or statistic; the canary run, not this registry, catches a reader
that skips it. The schema walk (`store_guard.unclassified` with the file's registry) fails on a table with no entry, so a new table cannot join a sidecar
without that decision.

Each entry also says how the removal of a Source clears its table (`places`), dependent tables first. The embedding
sidecar is cleared through its own writer, whose connection holds the triggers that also clear the terms.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import places
from .store_guard import Excluded


@dataclass(frozen=True)
class Cut:
    """A table whose readers take the request's page cut at one of `floors` (`governed_views.CUT_FLOORS`)."""

    floors: tuple[str, ...]
    readers: str
    removal: places.Table


def _cut(floors: tuple[str, ...], readers: str, *tables: str, removal: places.Table) -> dict[str, Cut]:
    return dict.fromkeys(tables, Cut(floors, readers, removal))


def _excluded(reason: str, *tables: str, removal: places.Table) -> dict[str, Excluded]:
    return dict.fromkeys(tables, Excluded(reason, removal))


def _vec0(table: str) -> tuple[str, ...]:
    """A vec0 table of one vector column, with the storage tables that sqlite-vec keeps for it."""
    # nosemgrep: ep-word-set -- sqlite-vec fixes these storage-table suffixes; a version that adds one fails the walk.
    return (table, *(f"{table}_{suffix}" for suffix in ("rowids", "chunks", "info", "vector_chunks00")))


_RELEASED = ("released_pages",)
_EMBEDDINGS = places.Step("embeddings")
_ANCHORS_OF_PAGE = "anchor_id IN (SELECT anchor_id FROM anchors WHERE path IN (SELECT value FROM json_each(:touched)))"
_ANCHOR = places.Rows(_ANCHORS_OF_PAGE)
_ENTRY = places.Rows("entry_id IN (SELECT entry_id FROM entries WHERE path IN (SELECT value FROM json_each(:free)))")

#: `.embeddings.sqlite`, the embedding sidecar.
EMBEDDINGS: dict[str, Cut | Excluded] = {
    **_cut(("released_pages", "named_pages"),
           "the index's chunk readers (EmbeddingIndex._search, search_many, page_scorer) at released_pages; find's "
           "semantic ranking lane at named_pages (D8)", "chunks", removal=places.by_page("file_path")),
    **_cut(_RELEASED, "search_semantic_units and the unit mask that it builds", "semantic_unit_vectors",
           removal=places.by_page("parent_path")),
    **_excluded("the vec0 mirror of chunks: a caller with a page cut never takes the vec0 shortcut, and ranks the cut "
                "chunk matrix instead", *_vec0("vec_chunks"), *_vec0("vec_chunks_bin"), removal=_EMBEDDINGS),
    **_excluded("the vector stamps: a path, a hash and a revision and no text; every caller's withheld check reads them",
                "store_page_vectors", removal=places.by_path("file_path")),
    **_excluded("a build's staging rows, which no reader serves before the build publishes them as chunk and unit rows",
                # A killed build leaves them. A build that is under way refuses to publish once the generation moved.
                "embedding_build_chunks", "embedding_build_units", "embedding_build_coverage",
                removal=places.EVERY_ROW),
    **_excluded("a build's staging rows, which no reader serves before the build publishes them as chunk and unit rows",
                "embedding_build_runs", removal=places.NO_PAGE),
    **_excluded("the passage lane's term index: only a caller with the whole namespace reaches that lane (D8)",
                "chunk_lexical_terms", "chunk_lexical_vocab", removal=_EMBEDDINGS),
    **_excluded("the passage lane's term index: only a caller with the whole namespace reaches that lane (D8)",
                "chunk_lexical_names", removal=places.by_page("file_path")),
    **_excluded("the term table of an earlier release, which this release empties and never reads", "chunk_terms",
                removal=_EMBEDDINGS),
    **_excluded("a writer's changed paths, which catch-up reads to reload rows; no reader ranks or serves them",
                "chunk_path_log", "unit_path_log",
                removal=places.Empty("the paths that a writer changed, and no text", keeps_name=True)),
    # The index's own token rows, and a page's coverage under its path.
    **_excluded("names no page", "meta", removal=places.Step("embeddings")),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence", removal=places.SQLITE),
}

#: `.working-set.sqlite`, the working-set index that activation reads.
WORKING_SET: dict[str, Cut | Excluded] = {
    **_cut(_RELEASED, "each anchor's neighbourhood, which loses the cut's withheld pages before any cap or count "
           "(working_set_resolve.without_pages)", "anchor_links",
           removal=places.Rows(f"{_ANCHORS_OF_PAGE} OR other_path IN (SELECT value FROM json_each(:free))")),
    **_cut(_RELEASED, "read into its anchor's row, which the cut decides",
           "anchor_aliases", "anchor_categories", "anchor_entity_types", "anchor_relationships", "anchor_terms",
           "anchor_term_rows", removal=_ANCHOR),
    **_cut(_RELEASED, "a plan anchor's canonical row ref, read into its anchor's row, which the cut decides; recall "
           "then releases the row through the collection store's row decision", "anchor_rows", removal=_ANCHOR),
    **_excluded("activation's signature band, which a restricted caller never receives (band_audience_allowed)",
                "anchor_vectors", removal=_ANCHOR),
    **_cut(_RELEASED, "activation's anchor rows: the cut decides an anchor on a page that the store holds "
           "(working_set._compile_packet)", "anchors", removal=places.by_page("path")),
    **_cut(_RELEASED, "name-term counts: activation takes each withheld owner of a turn term off its count "
           "(working_set_resolve.audience_view)", "term_anchor_counts",
           removal=places.Empty("single words of names, each with a count and no page", keeps_name=True)),
    **_excluded("keeps vault-wide name ambiguity on purpose (Deliberate differences); the guard decides each path that "
                "it returns", "page_names", removal=places.by_path("path")),
    **_excluded("names no page", "index_meta", removal=places.behind("key = 'freshness_key'")),
    **_excluded("names no page", "meta", removal=places.NO_PAGE),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence", removal=places.SQLITE),
}

#: `.context-catalogue.sqlite`, the context catalogue that activation's map reads.
CONTEXT_CATALOGUE: dict[str, Cut | Excluded] = {
    **_cut(_RELEASED, "a turn's reach (reached_ids) names entry ids, which the map world then decides by the cut",
           "entry_projects", "entry_tags", removal=_ENTRY),
    **_cut(_RELEASED, "read only for the entries that the map world admits (ContextCatalogue.memberships)",
           "declared_topics_raw", "membership_edges", "source_refs", removal=_ENTRY),
    **_cut(_RELEASED, "activation's map world (context_views._world): the cut decides an entry path or plan ref on a "
           "page that the store holds. Task discovery (working_set._task_entries) takes the same cut; it reaches a "
           "filtering caller only with released-corpus tasks on", "entries", removal=places.by_path("path")),
    **_excluded("a writer's queue of paths to fold; no reader serves or counts them for a caller", "pending",
                removal=places.by_path("path")),
    **_excluded("names no page", "catalogue_meta", "meta", removal=places.NO_PAGE),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence", removal=places.SQLITE),
}

#: `.record-words.sqlite`, the word index over Records rows that recall reads.
RECORD_WORDS: dict[str, Cut | Excluded] = {
    **_excluded("holds words of Records rows and names no page: only the recall of the unrestricted owner reads it, and "
                "that recall reads each row again through the governed reader before it serves it", "entries",
                removal=places.Empty("words of the owner's own Records", keeps_name=True)),
    **_excluded("names no page", "collections", removal=places.NO_PAGE),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence", removal=places.SQLITE),
}

ROW_NAMES: dict[str, Cut | Excluded] = {
    **_excluded("only the unrestricted owner looks up names, after collection and field admission for counts "
                "and with a fresh governed read for each row", "names", "counts",
                removal=places.Empty("names of the owner's own Records", keeps_name=True)),
    **_excluded("names no page", "collections", removal=places.NO_PAGE),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence", removal=places.SQLITE),
}
