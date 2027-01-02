"""The registry of each sidecar file's tables: a table that joins a sidecar needs a decision about the page cut.

OpenSpec join-page-visibility-in-the-store, D9. A sidecar is a separate SQLite file with no authorizer, because its
readers rank in numpy and in process caches. A reader of a table that the registry cuts applies the request's page cut
itself (`read.sidecar_cut`), before any top-k, count or statistic; the canary run, not this registry, catches a reader
that skips it. The schema walk (`store_guard.unclassified` with the file's registry) fails on a table with no entry, so a new table cannot join a sidecar
without that decision.
"""

from __future__ import annotations

from dataclasses import dataclass

from .store_guard import Excluded


@dataclass(frozen=True)
class Cut:
    """A table whose readers take the request's page cut at one of `floors` (`governed_views.CUT_FLOORS`)."""

    floors: tuple[str, ...]
    readers: str


def _cut(floors: tuple[str, ...], readers: str, *tables: str) -> dict[str, Cut]:
    return dict.fromkeys(tables, Cut(floors, readers))


def _excluded(reason: str, *tables: str) -> dict[str, Excluded]:
    return dict.fromkeys(tables, Excluded(reason))


def _vec0(table: str) -> tuple[str, ...]:
    """A vec0 table of one vector column, with the storage tables that sqlite-vec keeps for it."""
    # nosemgrep: ep-word-set -- sqlite-vec fixes these storage-table suffixes; a version that adds one fails the walk.
    return (table, *(f"{table}_{suffix}" for suffix in ("rowids", "chunks", "info", "vector_chunks00")))


_RELEASED = ("released_pages",)

#: `.embeddings.sqlite`, the embedding sidecar.
EMBEDDINGS: dict[str, Cut | Excluded] = {
    **_cut(("released_pages", "named_pages"),
           "the index's chunk readers (EmbeddingIndex._search, search_many, page_scorer) at released_pages; find's "
           "semantic ranking lane at named_pages (D8)", "chunks"),
    **_cut(_RELEASED, "search_semantic_units and the unit mask that it builds", "semantic_unit_vectors"),
    **_excluded("the vec0 mirror of chunks: a caller with a page cut never takes the vec0 shortcut, and ranks the cut "
                "chunk matrix instead", *_vec0("vec_chunks"), *_vec0("vec_chunks_bin")),
    **_excluded("the vector stamps: a path, a hash and a revision and no text; every caller's withheld check reads them",
                "store_page_vectors"),
    **_excluded("the record of each page's opening: a path and a hash and no text; every caller's withheld check reads "
                "them, and the passage itself is a chunk row", "store_page_openings"),
    **_excluded("a build's staging rows, which no reader serves before the build publishes them as chunk and unit rows",
                "embedding_build_runs", "embedding_build_chunks", "embedding_build_units", "embedding_build_coverage"),
    **_excluded("the passage lane's term index: only a caller with the whole namespace reaches that lane (D8)",
                "chunk_lexical_terms", "chunk_lexical_names", "chunk_lexical_vocab"),
    **_excluded("the term table of an earlier release, which this release empties and never reads", "chunk_terms"),
    **_excluded("a writer's changed paths, which catch-up reads to reload rows; no reader ranks or serves them",
                "chunk_path_log", "unit_path_log"),
    **_excluded("names no page", "meta"),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence"),
}

#: `.working-set.sqlite`, the working-set index that activation reads.
WORKING_SET: dict[str, Cut | Excluded] = {
    **_cut(_RELEASED, "activation's anchor rows: the cut decides an anchor on a page that the store holds "
           "(working_set._compile_packet)", "anchors"),
    **_cut(_RELEASED, "each anchor's neighbourhood, which loses the cut's withheld pages before any cap or count "
           "(working_set_resolve.without_pages)", "anchor_links"),
    **_cut(_RELEASED, "read into its anchor's row, which the cut decides",
           "anchor_aliases", "anchor_categories", "anchor_entity_types", "anchor_relationships", "anchor_terms",
           "anchor_term_rows"),
    **_cut(_RELEASED, "a plan anchor's canonical row ref, read into its anchor's row, which the cut decides; recall "
           "then releases the row through the collection store's row decision", "anchor_rows"),
    **_cut(_RELEASED, "name-term counts: activation takes each withheld owner of a turn term off its count "
           "(working_set_resolve.audience_view)", "term_anchor_counts"),
    **_excluded("activation's signature band, which a restricted caller never receives (band_audience_allowed)",
                "anchor_vectors"),
    **_excluded("keeps vault-wide name ambiguity on purpose (Deliberate differences); the guard decides each path that "
                "it returns", "page_names"),
    **_excluded("names no page", "index_meta", "meta"),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence"),
}

#: `.context-catalogue.sqlite`, the context catalogue that activation's map reads.
CONTEXT_CATALOGUE: dict[str, Cut | Excluded] = {
    **_cut(_RELEASED, "activation's map world (context_views._world): the cut decides an entry path or plan ref on a "
           "page that the store holds. Task discovery (working_set._task_entries) takes the same cut; it reaches a "
           "filtering caller only with released-corpus tasks on", "entries"),
    **_cut(_RELEASED, "a turn's reach (reached_ids) names entry ids, which the map world then decides by the cut",
           "entry_projects", "entry_tags"),
    **_cut(_RELEASED, "read only for the entries that the map world admits (ContextCatalogue.memberships)",
           "declared_topics_raw", "membership_edges", "source_refs"),
    **_excluded("a writer's queue of paths to fold; no reader serves or counts them for a caller", "pending"),
    **_excluded("names no page", "catalogue_meta", "meta"),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence"),
}

#: `.record-words.sqlite`, the word index over Records rows that recall reads.
RECORD_WORDS: dict[str, Cut | Excluded] = {
    **_excluded("holds words of Records rows and names no page: only the recall of the unrestricted owner reads it, and "
                "that recall reads each row again through the governed reader before it serves it", "entries"),
    **_excluded("names no page", "collections"),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence"),
}

ROW_NAMES: dict[str, Cut | Excluded] = {
    **_excluded("only the unrestricted owner looks up names, after collection and field admission for counts "
                "and with a fresh governed read for each row", "names", "counts"),
    **_excluded("names no page", "collections"),
    **_excluded("belongs to SQLite", "sqlite_schema", "sqlite_sequence"),
}
