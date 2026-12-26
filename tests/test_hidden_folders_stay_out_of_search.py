"""A dot-named folder that Evermatter does not own gives the search indexes nothing.

A tool can leave a copy of a page in a folder such as ``.tool-backups``. Evermatter's own part folders,
``.<page>.parts``, are dot-named too and hold extracted text that must stay searchable. Each test puts
both beside the real page, here in a file-mode vault; ``test_hidden_folders_in_store_mode`` has the other.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import numpy as np
import pytest

from evermatter import (
    embeddings,
    epistemic_graph,
    file_watcher,
    find,
    find_corpus,
    freshness,
    index_paths,
    index_sync,
    lexstore,
    memory_refs,
    recall_policy,
    reconcile,
    semantic_contract,
    vault_skills,
)
from evermatter import vault as vault_module

KB = "Knowledge Base/"
PAGE = KB + "Skills/knot-tying/SKILL.md"
COPY = KB + "Skills/.tool-backups/old-skill/SKILL.md"
NOTE_COPY = KB + "Notes/.tool-backups/Rope.md"
SOURCE = KB + "Sources/Articles/Harbour Survey.md"
PART = KB + "Sources/Articles/.Harbour Survey.parts/part-2.md"
OUTSIDE_COPY = ".tool-backups/Rope.md"
FOREIGN = (COPY, NOTE_COPY)

TEXTS = {
    PAGE: "---\nname: knot-tying\ndescription: Ties a bowline.\n---\n# Knot tying\n\nTie the bowline.\n",
    COPY: (
        "---\nname: knot-tying\ndescription: Ties a bowline.\n---\n# Knot tying\n\n"
        "Tie the bowline with marlinspike.\n\n- [fact] The marlinspike copy is old. ^m1\n"
    ),
    NOTE_COPY: (
        "---\ntitle: Rope\ntype: note\nexomem_id: 7f3c1d52-6f0e-4b7a-9a55-0c3f5a1b2c3d\n---\n# Rope\n\n"
        "A marlinspike opens the strands.\n\n- [fact] The marlinspike is steel. ^m2\n"
    ),
    SOURCE: "---\ntitle: Harbour Survey\ntype: source\n---\n# Harbour Survey\n\nThe first part of the survey.\n",
    PART: "---\ntitle: Harbour Survey, part 2\ntype: source\n---\n\nThe quernstone lies past the breakwater.\n",
}


def write_pages(root: Path) -> None:
    for rel, text in TEXTS.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def forget(root: Path) -> None:
    """What a new process does not hold: the registries and caches of the one before it."""
    find.clear_cache()
    freshness.clear()
    embeddings.clear_embedding_indexes()
    semantic_contract._pruned_identity_folder.cache_clear()  # noqa: SLF001


@contextmanager
def before_the_rule(root: Path) -> Iterator[None]:
    """The release before the rule: it entered every dot-named folder that no list names."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(vault_module, "is_hidden_folder_name", lambda name: False, raising=False)
        forget(root)
        yield
    forget(root)


def paths_in(database: Path, table: str, column: str = "path") -> set[str]:
    with closing(sqlite3.connect(database)) as conn:
        return {path for (path,) in conn.execute(f"SELECT DISTINCT {column} FROM {table}")}


def add_vectors(root: Path, *rels: str) -> None:
    """Chunk rows as an embedding pass leaves them; the vectors' values do not matter here."""
    index = embeddings.get_embedding_index(root)
    for rel in rels:
        index.upsert_file(rel, ["a page"], np.zeros((1, index.dim), dtype=np.float32), 4_000_000_000.0)


def vector_paths(root: Path) -> set[str]:
    return paths_in(index_paths.sidecar_path(root), "chunks", "file_path")


def found(root: Path, query: str, scope: str = "kb") -> set[str]:
    return {hit.path for hit in find.find(root, query=query, mode="keyword", graph=False, scope=scope)}


@pytest.fixture
def filed(vault: Path) -> Path:
    """A file-mode vault that holds the page, its foreign copies, and a source with a part folder."""
    write_pages(vault)
    forget(vault)
    return vault


# --------------------------------------------------------------------- the rule


@pytest.mark.parametrize(
    ("name", "hidden"),
    [
        (".tool-backups", True),
        (".parts", True),
        (".Report.parts.old", True),
        (".Report.parts", False),
        ("Report.parts", False),
        ("Notes", False),
    ],
)
def test_only_a_part_folder_may_be_dot_named(name: str, hidden: bool) -> None:
    assert vault_module.is_hidden_folder_name(name) is hidden


def test_a_dot_named_file_in_an_ordinary_folder_is_no_hidden_folder() -> None:
    assert not vault_module.in_excluded_scan_dir(KB + "Notes/.draft.md")
    assert vault_module.in_excluded_scan_dir(KB + "Notes/.tool-backups/draft.md")
    assert vault_module.in_excluded_scan_dir(KB + "Notes/.tool-backups", folder=True)


# --------------------------------------------------------------------- file mode


@pytest.mark.parametrize("scope", ["kb", "vault"])
def test_file_mode_search_finds_the_part_page_and_not_the_foreign_copy(filed: Path, scope: str) -> None:
    outside = filed / OUTSIDE_COPY
    outside.parent.mkdir()
    outside.write_text(TEXTS[NOTE_COPY], encoding="utf-8")
    assert lexstore.get_store(filed).rebuild_atomic()

    assert found(filed, "quernstone", scope) == {PART}
    assert found(filed, "marlinspike", scope) == set()
    assert PAGE in found(filed, "bowline", scope)


def test_the_foreign_copy_is_no_skill(filed: Path) -> None:
    skills = {
        path.relative_to(filed).as_posix()
        for path in find_corpus.walk_md(filed / "Knowledge Base")
        if vault_skills.is_skill_file(path.relative_to(filed).as_posix())
    }

    assert PAGE in skills and COPY not in skills


def test_the_file_mode_backfill_plan_leaves_out_the_foreign_copy(filed: Path) -> None:
    planned = memory_refs.backfill_ids(filed, dry_run=True)

    assert PAGE in planned["would_update"]
    assert not {COPY, NOTE_COPY} & {*planned["would_update"], *(page["path"] for page in planned["skipped"])}


def test_a_file_mode_event_below_a_foreign_folder_indexes_nothing(filed: Path) -> None:
    assert lexstore.get_store(filed).rebuild_atomic()
    batches: list[tuple[str, ...]] = []
    watcher = file_watcher.FileWatcher(filed)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            index_sync, "upsert_after_write",
            lambda root, paths, **_: batches.append(tuple(Path(path).relative_to(root).as_posix() for path in paths)),
        )
        for rel in (COPY, NOTE_COPY, PART):
            watcher._record(filed / rel, deleted=False)
        watcher._flush()

    assert {rel for batch in batches for rel in batch} == {PART}


def test_a_write_fan_out_below_a_foreign_folder_indexes_nothing(filed: Path) -> None:
    assert lexstore.get_store(filed).rebuild_atomic()
    (filed / COPY).write_text(TEXTS[COPY] + "\nA new marlinspike line.\n", encoding="utf-8")

    index_sync.upsert_after_write(filed, [filed / COPY])

    assert COPY not in paths_in(lexstore.lexical_path(filed), "pages")


def test_a_file_mode_reconcile_drops_the_rows_of_the_release_before(filed: Path) -> None:
    """Words, page list, units, identities and vectors, each indexed while the folder was entered."""
    with before_the_rule(filed):
        assert lexstore.get_store(filed).rebuild_atomic()
        memory_refs.ReferenceIndex(filed).rebuild_all()
        add_vectors(filed, PAGE, PART, *FOREIGN)
        lexical, references = lexstore.lexical_path(filed), memory_refs.ReferenceIndex(filed).path
        assert set(FOREIGN) <= paths_in(lexical, "pages")
        assert set(FOREIGN) <= paths_in(lexical, "semantic_units", "parent_path")
        assert set(FOREIGN) <= paths_in(references, "identities")
        assert set(FOREIGN) <= vector_paths(filed)
        assert set(FOREIGN) <= found(filed, "marlinspike")

    reconcile.reconcile(filed)

    kept = {PAGE, PART}
    pages = paths_in(lexical, "pages")
    assert kept <= pages and not pages & set(FOREIGN)
    assert not paths_in(lexical, "semantic_units", "parent_path") & set(FOREIGN)
    identities = paths_in(references, "identities")
    assert kept <= identities and not identities & set(FOREIGN)
    vectors = vector_paths(filed)
    assert kept <= vectors and not vectors & set(FOREIGN)
    assert found(filed, "marlinspike") == set() and found(filed, "quernstone") == {PART}
    assert all((filed / rel).read_text(encoding="utf-8") == TEXTS[rel] for rel in FOREIGN), "the files stay"


def test_a_file_mode_reconcile_drops_the_graph_rows_of_the_release_before(filed: Path) -> None:
    with before_the_rule(filed):
        epistemic_graph.EpistemicGraphIndex(filed).rebuild_all()
        graph = epistemic_graph.sidecar_path(filed)
        assert set(FOREIGN) <= paths_in(graph, "graph_nodes")

    report = reconcile.reconcile(filed)

    assert report.graph_status == "refreshed"
    nodes = paths_in(graph, "graph_nodes")
    assert {PAGE, PART} <= nodes and not nodes & set(FOREIGN)


def test_a_row_of_a_foreign_copy_is_no_answer_before_a_reconcile_drops_it(filed: Path) -> None:
    """The rows of the release before wait for a reconcile; no read serves them in the meantime."""
    with before_the_rule(filed):
        assert lexstore.get_store(filed).rebuild_atomic()
    assert set(FOREIGN) <= paths_in(lexstore.lexical_path(filed), "pages")

    assert found(filed, "marlinspike") == set()
    for rel in FOREIGN:
        assert not recall_policy.is_recall_candidate(filed, filed / rel)
        assert not recall_policy.admits_markdown_content(filed, rel, b"# Copy\n")
    for rel in (PAGE, PART):
        assert recall_policy.is_recall_candidate(filed, filed / rel)
        assert recall_policy.admits_markdown_content(filed, rel, b"# Page\n")
