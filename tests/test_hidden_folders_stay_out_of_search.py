"""A dot-named folder that Evermatter does not own gives the search indexes nothing.

A tool can leave a copy of a page in a folder such as ``.tool-backups``. Evermatter's own part folders,
``.<page>.parts``, are dot-named too and hold extracted text that must stay searchable. Each test puts
both beside the real page, here in a file-mode vault; ``test_hidden_folders_in_store_mode`` has the other.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import numpy as np
import pytest

from evermatter import (
    create_file,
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
    move_file,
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
PART = KB + "Sources/Articles/.Harbour Survey.parts/part-02.md"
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
    SOURCE: (
        "---\ntitle: Harbour Survey\ntype: source\nextraction_parts: 2\n"
        "next_part: .Harbour Survey.parts/part-02.md\n---\n# Harbour Survey\n\n"
        "## Extracted text\n\nThe first part of the survey.\n"
    ),
    PART: (
        "---\ntitle: \"Part 2 of 2: Harbour Survey\"\ntype: source\npart_of: ../Harbour Survey.md\npart: 2\nparts: 2\n"
        "---\n\n# Part 2 of 2: Harbour Survey\n\n## Extracted text\n\nThe quernstone lies past the breakwater.\n"
    ),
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


def search(root: Path, query: str, scope: str = "kb") -> list:
    return find.find(root, query=query, mode="keyword", graph=False, scope=scope)


def found(root: Path, query: str, scope: str = "kb") -> set[str]:
    return {hit.path for hit in search(root, query, scope)}


def assert_the_part_is_found(root: Path, scope: str = "kb") -> None:
    """The words of a part page lead to its Source, with the part as the matched passage."""
    (hit,) = search(root, "quernstone", scope)
    assert (hit.path, hit.matched_part) == (SOURCE, 2) and "quernstone" in hit.passage["text"]


def save_page(root: Path, path: str):
    return create_file.create_file(
        root, path=path, content="# Splice\n\n## Observations\n\n- [constraint] Tuck each strand twice.\n",
        frontmatter={"type": "insight", "title": "Splice", "status": "active"}, today=dt.date(2026, 5, 24),
        relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
    )


def assert_a_save_says_that_search_leaves_the_page_out(root: Path, notice: str) -> None:
    hidden, plain = KB + "Notes/.tool-backups/Splice.md", KB + "Notes/Insights/Splice.md"

    result = save_page(root, hidden)

    assert (root / hidden).is_file(), "the save succeeds"
    assert result.warnings.count(notice) == 1
    assert found(root, "strand") == set()
    assert not any("hidden folder" in warning for warning in save_page(root, plain).warnings)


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
        (".frames", True),
        (".clip.mp4.frames", False),
        ("Notes", False),
    ],
)
def test_only_a_part_or_a_frame_folder_may_be_dot_named(name: str, hidden: bool) -> None:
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

    assert_the_part_is_found(filed, scope)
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


def indexed(root: Path) -> dict[str, set[str]]:
    """The pages that each file-mode index names."""
    lexical = lexstore.lexical_path(root)
    return {
        "pages": paths_in(lexical, "pages"),
        "semantic_units": paths_in(lexical, "semantic_units", "parent_path"),
        "identities": paths_in(memory_refs.ReferenceIndex(root).path, "identities"),
        "chunks": vector_paths(root),
    }


def index_as_the_release_before(root: Path) -> None:
    """Words, page list, units, identities and vectors, each indexed while the folder was entered."""
    with before_the_rule(root):
        assert lexstore.get_store(root).rebuild_atomic()
        memory_refs.ReferenceIndex(root).rebuild_all()
        add_vectors(root, PAGE, PART, *FOREIGN)
        assert all(set(FOREIGN) <= rows for rows in indexed(root).values())
        assert set(FOREIGN) <= found(root, "marlinspike")


def assert_only_the_real_pages_are_indexed(root: Path) -> None:
    rows = indexed(root)
    assert not {table for table, paths in rows.items() if paths & set(FOREIGN)}
    assert all({PAGE, PART} <= rows[table] for table in ("pages", "identities", "chunks"))
    assert found(root, "marlinspike") == set()
    assert_the_part_is_found(root)
    assert all((root / rel).read_text(encoding="utf-8") == TEXTS[rel] for rel in FOREIGN), "the files stay"


def test_a_file_mode_reconcile_drops_the_rows_of_the_release_before(filed: Path) -> None:
    index_as_the_release_before(filed)

    reconcile.reconcile(filed)

    assert_only_the_real_pages_are_indexed(filed)


def test_the_file_mode_watcher_drops_the_rows_of_the_release_before(filed: Path) -> None:
    """Nobody runs an operation: the running service asks its indexes, and stops asking when they hold none."""
    index_as_the_release_before(filed)
    graph = epistemic_graph.sidecar_path(filed)
    with before_the_rule(filed):
        epistemic_graph.EpistemicGraphIndex(filed).rebuild_all()
        assert set(FOREIGN) <= paths_in(graph, "graph_nodes")
    watcher = file_watcher.FileWatcher(filed)
    asked: list[bool] = []
    drop = index_sync.drop_hidden_folder_rows

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(index_sync, "drop_hidden_folder_rows", lambda root: asked.append(drop(root)) or asked[-1])
        assert watcher._reconcile_once(seed=True)
        for _ in range(3):
            watcher._reconcile_once(seed=False)

    assert asked == [False, True]
    assert not paths_in(graph, "graph_nodes") & set(FOREIGN)
    assert_only_the_real_pages_are_indexed(filed)


def test_a_save_below_a_hidden_folder_says_that_search_leaves_it_out(filed: Path) -> None:
    """In file mode the reply names `move_file`, which moves the page out (`test_move_out_of_hidden_folder`)."""
    assert "`move_file`" in vault_module.HIDDEN_FOLDER_NOTICE
    assert_a_save_says_that_search_leaves_the_page_out(filed, vault_module.HIDDEN_FOLDER_NOTICE)


def test_a_move_below_a_hidden_folder_says_that_search_leaves_it_out(filed: Path) -> None:
    old_path, new_path = KB + "Notes/Insights/Splice.md", KB + "Notes/.tool-backups/Splice.md"
    save_page(filed, old_path)

    moved = move_file.move_file(filed, old_path=old_path, new_path=new_path)

    assert vault_module.HIDDEN_FOLDER_NOTICE in moved.warnings


def test_a_media_event_below_a_hidden_folder_starts_no_media_work(filed: Path) -> None:
    watcher = file_watcher.FileWatcher(filed)
    for folder in ("Notes/.tool-backups", "Notes"):
        recording = filed / KB / folder / "memo.m4a"
        recording.parent.mkdir(parents=True, exist_ok=True)
        recording.write_bytes(b"sound")
        watcher._record(recording, deleted=False)

    assert [Path(path).relative_to(filed).as_posix() for path in watcher._pending_media] == [KB + "Notes/memo.m4a"]


def test_a_file_mode_reconcile_drops_the_graph_rows_of_the_release_before(filed: Path) -> None:
    with before_the_rule(filed):
        epistemic_graph.EpistemicGraphIndex(filed).rebuild_all()
        graph = epistemic_graph.sidecar_path(filed)
        assert set(FOREIGN) <= paths_in(graph, "graph_nodes")

    report = reconcile.reconcile(filed)

    assert report.graph_status == "refreshed"
    nodes = paths_in(graph, "graph_nodes")
    assert {PAGE, PART} <= nodes and not nodes & set(FOREIGN)


def test_a_row_of_a_foreign_copy_is_no_answer_before_the_watcher_drops_it(filed: Path) -> None:
    """The rows of the release before wait for the watcher's pass; no read serves them in the meantime."""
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
