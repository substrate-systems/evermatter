"""An activation-index update re-derives only the pages that changed.

`update()` reuses each unchanged page's walk entry and writes only the rows
that differ. That is safe only while the rows it leaves are the rows a build
from nothing leaves for the same vault, whatever came before: these tests
hold it to that, through edits, adds, deletes and renames, and through the
three ways a reused entry could go stale without its file's own stat moving.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from evermatter import working_set_index

KB = "Knowledge Base"
CATALOGUE = (
    "anchors",
    "anchor_aliases",
    "anchor_categories",
    "anchor_entity_types",
    "anchor_relationships",
    "anchor_rows",
    "anchor_links",
    "anchor_term_rows",
    "page_names",
    "term_anchor_counts",
    "anchor_terms",
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _rows(vault: Path, sidecar: Path | None = None) -> dict[str, list[tuple]]:
    """Every catalogue row and the build's own meta, read with plain SQL."""
    conn = sqlite3.connect(sidecar or working_set_index.sidecar_path(vault))
    try:
        rows = {
            table: sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
            for table in CATALOGUE
        }
        rows["index_meta"] = sorted(
            conn.execute(
                "SELECT key, value FROM index_meta "
                "WHERE key IN ('learned_alias_rejected', 'project_registry_hash')"
            ).fetchall()
        )
        return rows
    finally:
        conn.close()


def _from_nothing(vault: Path, copy: Path) -> dict[str, list[tuple]]:
    """The rows a first build of the same vault leaves. `copytree` keeps
    modification times, so every page's source signature matches."""
    shutil.copytree(vault, copy, symlinks=True)
    working_set_index.WorkingSetIndex(copy).rebuild()
    return _rows(copy)


def _seed(vault: Path) -> None:
    kb = vault / KB
    _write(
        kb / "_Schema" / "project-keys.yaml",
        "projects:\n"
        "  harbor:\n    folder: Harbor Survey\n    category: logistics\n"
        "  orchard:\n    folder: Orchard Plan\n    category: home\n",
    )
    _write(
        kb / "Entities" / "People" / "Ada Lindqvist.md",
        "---\ntype: entity\nentity_type: person\naliases: [Ada]\n---\n\n"
        "# Ada Lindqvist\n\nAda runs the winter depot.\n",
    )
    _write(
        kb / "Entities" / "Organisations" / "Norrland Freight (Rail).md",
        "---\ntype: entity\nentity_type: organisation\ntitle: Norrland Freight (Rail)\n---\n\n"
        "# Norrland Freight\n\nThe rail carrier for the corridor.\n",
    )
    _write(
        kb / "Entities" / "Places" / "Kiruna Depot.md",
        "---\ntype: entity\nentity_type: place\n---\n\n# Kiruna Depot\n\nThe northern depot.\n",
    )
    _write(
        kb / "Notes" / "Insights" / "corridor-hub.md",
        "---\ntype: insight\ntags: [hub]\n---\n\n# Corridor hub\n\n"
        "Everything about the corridor. [[Ada Lindqvist]]\n\n## Open questions\n\nWho owns winter?\n",
    )
    _write(
        kb / "Products" / "Cargo Sled.md",
        "---\ntype: note\n---\n\n# Cargo Sled\n\nA towed sled. [[Kiruna Depot]]\n",
    )
    _write(
        kb / "Notes" / "Research" / "depth-notice.md",
        "---\ntype: research-note\nproject: harbor\nupdated: 2026-09-10\n---\n\n"
        "# Depth notice\n\nDraft limit, per [[Ada Lindqvist]].\n",
    )
    _write(
        kb / "Notes" / "Research" / "harbor-method.md",
        "---\ntype: research-note\nproject: harbor\nstanding: true\nupdated: 2026-09-01\n---\n\n"
        "# Harbor method\n\nHow the survey is run.\n",
    )
    _write(
        kb / "Notes" / "Journal" / "monday.md",
        "---\ntype: journal\nproject: orchard\ntags: [dispatch-review]\n---\n\n# Monday\n\nPruned the rows.\n",
    )
    _write(
        kb / "Sources" / "clipping.md",
        "---\ntype: source\nproject: harbor\n---\n\n# Clipping\n\nA captured article.\n",
    )


def test_an_update_after_any_change_leaves_the_rows_a_first_build_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reused entry that outlives its page's change leaves a stale anchor,
    link, name or count that only a rebuild would remove; so would a write
    that skips a row it should have changed."""
    # Every page here is seconds old, so with the shipped window none would
    # be reused at all; the racy-clean rule has its own test below.
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 0)
    vault = tmp_path / "vault"
    kb = vault / KB
    _seed(vault)
    index = working_set_index.WorkingSetIndex(vault)
    index.rebuild()
    assert _rows(vault) == _from_nothing(vault, tmp_path / "first")

    def edit(rel: str, old: str, new: str) -> None:
        path = kb / rel
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    def rewrite_with_preserved_mtime() -> None:
        path = kb / "Entities" / "Places" / "Kiruna Depot.md"
        before = path.stat()
        edit("Entities/Places/Kiruna Depot.md", "Kiruna Depot", "Abisko Depot")
        assert path.stat().st_size == before.st_size
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    steps = [
        ("a note gains a link", lambda: edit(
            "Products/Cargo Sled.md", "[[Kiruna Depot]]", "[[Kiruna Depot]] and [[Ada]]")),
        ("prose changes, nothing derived does", lambda: edit(
            "Notes/Journal/monday.md", "Pruned the rows.", "Pruned the last rows today.")),
        ("conventions make an unchanged tagged note a hub", lambda: _write(
            kb / "_Schema" / "activation-conventions.yaml",
            "schema_version: 1\nanchors:\n  hub:\n    add_tags: [dispatch-review]\n")),
        ("a second page derives the same short name", lambda: _write(
            kb / "Entities" / "Organisations" / "Norrland Freight (Road).md",
            "---\ntype: entity\nentity_type: organisation\ntitle: Norrland Freight (Road)\n---\n\n"
            "# Norrland Freight Road\n\nThe road carrier.\n")),
        ("a newer page declares itself standing", lambda: _write(
            kb / "Notes" / "Research" / "harbor-method-v2.md",
            "---\ntype: research-note\nproject: harbor\nstanding: true\nupdated: 2026-10-01\n---\n\n"
            "# Harbor method v2\n\nThe revised survey method. [[Kiruna Depot]]\n")),
        ("a note is renamed", lambda: os.rename(
            kb / "Notes" / "Research" / "depth-notice.md",
            kb / "Notes" / "Research" / "draft-limit.md")),
        ("a linked entity is deleted", lambda: (kb / "Entities" / "Places" / "Kiruna Depot.md").unlink()),
        ("a folder is renamed", lambda: os.rename(kb / "Notes" / "Journal", kb / "Notes" / "Diary")),
        ("an entity is retitled", lambda: edit(
            "Entities/People/Ada Lindqvist.md", "aliases: [Ada]", "title: Ada Berg\naliases: [Ada]")),
        ("a page leaves its project", lambda: edit(
            "Notes/Research/harbor-method-v2.md", "project: harbor\n", "")),
    ]
    # Windows ctime is creation time; this probe checks POSIX change-time invalidation.
    if os.name != "nt":
        steps.insert(2, ("a same-size rewrite preserves its mtime", rewrite_with_preserved_mtime))
    before = _rows(vault)
    for number, (label, change) in enumerate(steps):
        generation = index.generation()
        change()
        report = index.update()
        after = _rows(vault)
        assert after == _from_nothing(vault, tmp_path / f"step-{number}"), label
        # A conventions change can wipe and write; both advance the token.
        assert report.get("unchanged", False) is (after == before), label
        assert (index.generation() > generation) is (after != before), label
        before = after


def test_a_page_rewritten_inside_one_file_time_tick_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where file times move in coarse ticks, a same-size rewrite inside the
    tick keeps the page's whole stat, and only the racy-clean rule stops the
    update reusing the entry derived from the old bytes."""
    # Every page counts as just written, however slowly the runner gets from
    # the write to the walk.
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 10**15)
    vault = tmp_path / "vault"
    _seed(vault)
    page = vault / KB / "Entities" / "Places" / "Kiruna Depot.md"
    index = working_set_index.WorkingSetIndex(vault)
    index.rebuild()
    held = os.lstat(page)
    real_lstat = os.lstat

    def coarse_lstat(path, *args, **kwargs):
        # The file system reports the stat it had before the rewrite.
        return held if os.fspath(path) == os.fspath(page) else real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", coarse_lstat)
    page.write_text(
        page.read_text(encoding="utf-8").replace("Kiruna Depot", "Abisko Depot"), encoding="utf-8"
    )
    assert os.lstat(page).st_size == len(page.read_bytes())

    index.update()

    titles = {anchor.title for anchor in index.anchors()}
    assert "Abisko Depot" in titles
    assert "Kiruna Depot" not in titles


def test_pages_under_a_folder_swapped_for_a_link_leave_as_on_a_first_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The governed read refuses a page reached through a symlinked folder.
    Moving a folder out and linking it back leaves every page's own stat as
    it was, so only the folder identities in the key drop the reused entries."""
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 0)
    vault = tmp_path / "vault"
    _seed(vault)
    index = working_set_index.WorkingSetIndex(vault)
    index.rebuild()
    assert any(anchor.title == "Ada Lindqvist" for anchor in index.anchors())

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.rename(vault / KB / "Entities", elsewhere / "Entities")
    os.symlink(elsewhere / "Entities", vault / KB / "Entities", target_is_directory=True)
    index.update()

    assert not any(anchor.kind == "entity" for anchor in index.anchors())
    assert _rows(vault) == _from_nothing(vault, tmp_path / "reference")


def test_an_update_racing_another_writer_leaves_one_vault_states_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows are diffed against what was read before the write lock. A second
    process that commits a later vault state in between must not leave its
    rows mixed into this update's."""
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 0)
    vault = tmp_path / "vault"
    _seed(vault)
    index = working_set_index.WorkingSetIndex(vault)
    index.rebuild()
    real_plan = working_set_index.WorkingSetIndex._plan_vectors
    raced: list[bool] = []

    def plan_after_another_writer(self, *args, **kwargs):
        if self is index and not raced:
            raced.append(True)
            # The other process sees one more page than this update did.
            _write(vault / KB / "Notes" / "Journal" / "tuesday.md", "# Tuesday\n\nWatered.\n")
            working_set_index.WorkingSetIndex(vault).update()
            (vault / KB / "Notes" / "Journal" / "tuesday.md").unlink()
        return real_plan(self, *args, **kwargs)

    monkeypatch.setattr(working_set_index.WorkingSetIndex, "_plan_vectors", plan_after_another_writer)
    _write(vault / KB / "Notes" / "Journal" / "wednesday.md", "# Wednesday\n\nHarvest.\n")
    report = index.update()

    assert raced
    assert "unavailable" not in report
    names = {path for _name, path in _rows(vault)["page_names"]}
    assert f"{KB}/Notes/Journal/wednesday.md" in names
    assert f"{KB}/Notes/Journal/tuesday.md" not in names


@dataclass
class StoreIndex:
    """A seeded vault in store mode with its activation index built, and the means to change it."""

    vault: Path
    index: working_set_index.WorkingSetIndex
    save: Callable[..., None]
    put: Callable[[str, str], None]
    project: Callable[[], None]
    #: The rows a build from nothing leaves now, numbered because each one keeps its own sidecar.
    from_nothing: Callable[[int], dict[str, list[tuple]]]
    #: One entry for each corpus walk that an update has run.
    walks: list[str] = field(default_factory=list)


@pytest.fixture
def store(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StoreIndex:
    from test_vault_store_availability import LEASE_ENV, _enter_store_mode

    from evermatter import find_corpus
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import projector, write

    for name in LEASE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 0)
    _seed(vault)
    _enter_store_mode(vault)
    assert find_corpus.store_serves(vault)
    index = working_set_index.WorkingSetIndex(vault)
    index.rebuild()

    def save(*, puts=(), deletes=(), moves=()) -> None:
        with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            write.commit(
                CollectionWriter(vault, handle),
                write.StoreChange(write.Origin.GOVERNED, "test", puts=puts, deletes=deletes, moves=moves),
            )

    def put(rel: str, text: str) -> None:
        save(puts=(write.PagePut(f"{KB}/{rel}", text.encode()),))

    def project() -> None:
        # The projector writes each file and records its time on the page, with no change-log row.
        with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            assert projector.drain(vault, CollectionWriter(vault, handle)) == {}

    def from_nothing(number: int) -> dict[str, list[tuple]]:
        held = dict(working_set_index._PAGE_MEMO)
        reference = working_set_index.WorkingSetIndex(vault)
        reference._path = tmp_path / f"reference-{number}.sqlite"
        try:
            reference.rebuild()
            return _rows(vault, reference.path)
        finally:
            reference.close()
            # The reference walk must not hand the next update a listing it did not keep itself.
            working_set_index._PAGE_MEMO.clear()
            working_set_index._PAGE_MEMO.update(held)

    built = StoreIndex(vault, index, save, put, project, from_nothing)
    real_walk = working_set_index._walk_page_entries
    monkeypatch.setattr(
        working_set_index, "_walk_page_entries", lambda *a, **kw: built.walks.append("walk") or real_walk(*a, **kw)
    )
    return built


def test_a_store_mode_update_after_each_save_leaves_the_rows_a_first_build_leaves_without_a_whole_read(
    store: StoreIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In store mode an update lists again only the pages the store's change log names, and diffs
    against the rows it last wrote. A save the log misses, a move that keeps one path's rows, or a
    projection that moves a page's file time would each leave rows that a first build does not."""
    from evermatter import find_corpus
    from evermatter.vault_store import write

    vault, index = store.vault, store.index
    save, put, project, from_nothing = store.save, store.put, store.project, store.from_nothing

    whole_reads: list[str] = []
    derived: list[str] = []
    real_entry = working_set_index._page_entry
    monkeypatch.setattr(
        working_set_index, "_page_entry", lambda path, rel, *a, **kw: derived.append(rel) or real_entry(path, rel, *a, **kw)
    )
    real_listing = find_corpus.corpus_paths
    real_catalogue = working_set_index.WorkingSetIndex._stored_catalogue
    monkeypatch.setattr(
        find_corpus, "corpus_paths", lambda *a, **kw: whole_reads.append("listing") or real_listing(*a, **kw)
    )
    monkeypatch.setattr(
        working_set_index.WorkingSetIndex,
        "_stored_catalogue",
        lambda self, conn: whole_reads.append("catalogue") or real_catalogue(self, conn),
    )

    page = "---\ntype: insight\n---\n\n# Ferry slots\n\nBooked through [[Ada Lindqvist]].\n"
    steps = [
        ("a page is created", lambda: put("Notes/Insights/ferry-slots.md", page)),
        ("a note gains a link", lambda: put(
            "Products/Cargo Sled.md", "---\ntype: note\n---\n\n# Cargo Sled\n\nA towed sled. "
            "[[Kiruna Depot]] and [[Ada]]\n")),
        ("prose changes, nothing derived does", lambda: put(
            "Notes/Journal/monday.md", "---\ntype: journal\nproject: orchard\ntags: [dispatch-review]\n---\n\n"
            "# Monday\n\nPruned the last rows today.\n")),
        ("the projector writes the files", project),
        ("a note is renamed", lambda: save(moves=(write.PageMove(
            f"{KB}/Notes/Research/depth-notice.md", f"{KB}/Notes/Research/draft-limit.md"),))),
        ("a page moves to another folder", lambda: save(moves=(write.PageMove(
            f"{KB}/Notes/Insights/ferry-slots.md", f"{KB}/Entities/Places/Ferry Slots.md"),))),
        ("a linked entity is deleted", lambda: save(
            deletes=(write.PageDelete(f"{KB}/Entities/Places/Kiruna Depot.md"),))),
        ("an entity is retitled", lambda: put(
            "Entities/People/Ada Lindqvist.md", "---\ntype: entity\nentity_type: person\ntitle: Ada Berg\n"
            "aliases: [Ada]\n---\n\n# Ada Lindqvist\n\nAda runs the winter depot.\n")),
        ("the projector settles the later saves", project),
    ]
    before = _rows(vault)
    assert before == from_nothing(0)
    for number, (label, change) in enumerate(steps, start=1):
        generation = index.generation()
        change()
        whole_reads.clear()
        derived.clear()
        report = index.update()
        assert whole_reads == [], label
        # Each step saves at most one page, so the update reads at most that one again.
        assert len(derived) <= 1, (label, derived)
        after = _rows(vault)
        assert after == from_nothing(number), label
        assert report.get("unchanged", False) is (after == before), label
        assert (index.generation() > generation) is (after != before), label
        before = after


# What the stamp-only update (`WorkingSetIndex._carry_unchanged`) must never do: take the store's word for an
# input that the store's change log does not name.


def _commit_outside_the_walk(store: StoreIndex, name: str) -> None:
    """A commit that moves the store revision, which the freshness key is made of, and names no page the index lists:
    the store holds pages in the trash that the knowledge-base walk skips."""
    from evermatter.vault_store import write

    page = b"---\ntype: note\n---\n\n# Trashed\n\nA page the walk skips.\n"
    store.save(puts=(write.PagePut(f"{KB}/_trash/{name}.md", page),))


def test_a_commit_that_names_no_knowledge_base_page_only_stamps_the_index(
    store: StoreIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every store commit moves the freshness key, so a warm-up that walked the corpus for each one never
    left the slot idle, though the rows it found were the rows it held."""
    from evermatter import working_set_runtime
    from evermatter.vault_store import read

    def revision() -> int:
        with read.snapshot(store.vault) as view:
            return view.revision

    generation, rows, before = store.index.generation(), _rows(store.vault), revision()
    _commit_outside_the_walk(store, "Elsewhere")
    stamp = f"store-revision-{revision()}"
    assert revision() != before  # the commit moved what the freshness key is made of

    report = store.index.update(freshness_stamp=stamp)

    assert report["unchanged"] is True
    assert store.walks == []
    assert (store.index.generation(), store.index.freshness_stamp(), _rows(store.vault)) == (generation, stamp, rows)
    scheduled: list[str] = []
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *a, **kw: scheduled.append("build"))
    state, _index, stale = working_set_runtime.ensure_index(store.vault, freshness_stamp=stamp)
    assert (state, stale, scheduled) == (working_set_runtime.READY, False, [])


def test_a_page_saved_after_a_stamp_only_update_lands_as_a_first_build_leaves_it(store: StoreIndex) -> None:
    """The stamp-only update moves the point the change log is read from: a later page must still be named,
    and a page saved between two such commits must not be skipped with them."""
    _commit_outside_the_walk(store, "First")
    assert store.index.update(freshness_stamp="one")["unchanged"] is True
    store.put("Notes/Insights/ferry-slots.md", "---\ntype: insight\n---\n\n# Ferry slots\n\nBooked through [[Ada Lindqvist]].\n")
    _commit_outside_the_walk(store, "Second")
    generation = store.index.generation()

    report = store.index.update(freshness_stamp="two")

    assert "unchanged" not in report
    assert store.walks == ["walk"]
    assert store.index.generation() > generation
    assert _rows(store.vault) == store.from_nothing(1)
    # The update that followed the page's own update is stamp-only again.
    walked = len(store.walks)
    _commit_outside_the_walk(store, "Third")
    assert store.index.update(freshness_stamp="three")["unchanged"] is True
    assert len(store.walks) == walked


def test_the_memo_of_what_builds_read_holds_no_more_sidecars_than_the_page_memo_does(
    store: StoreIndex, tmp_path: Path
) -> None:
    """A process that builds the sidecar of every vault it has served would keep each one's page listing and
    collection anchors alive for good."""
    for number in range(working_set_index.MANIFEST_REGISTRY_VAULTS + 2):
        other = working_set_index.WorkingSetIndex(store.vault)
        other._path = tmp_path / f"other-{number}.sqlite"
        try:
            other.rebuild()
        finally:
            other.close()

    assert len(working_set_index._BUILT) <= working_set_index.MANIFEST_REGISTRY_VAULTS


def test_an_encoder_that_became_resident_still_gets_its_vectors_after_a_commit_the_log_does_not_name(
    store: StoreIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored vectors depend on the resident encoder, which no commit names: a stamp-only update that
    ignored it would leave the anchors without vectors until the catalogue next changed."""
    from test_working_set_index_vectors import _Encoder

    from evermatter import embeddings, readiness

    fake = _Encoder(resident=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "embed_activation_passages_if_loaded", lambda texts: fake.passages(texts) if fake.resident else None)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: fake.fingerprint if fake.resident else None)
    monkeypatch.setattr(readiness, "should_defer", lambda component: False)
    store.index.rebuild()  # no encoder is resident: the anchors have no vectors
    _commit_outside_the_walk(store, "First")
    assert store.index.update(freshness_stamp="cold")["unchanged"] is True  # nothing can be encoded either way
    fake.resident = True
    _commit_outside_the_walk(store, "Second")

    report = store.index.update(freshness_stamp="resident")

    assert report["vectors"] > 0
    conn = sqlite3.connect(store.index.path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM anchor_vectors").fetchone()[0] == report["vectors"]
    finally:
        conn.close()


def _edit_the_project_registry(store: StoreIndex) -> None:
    held = (store.vault / KB / "_Schema" / "project-keys.yaml").read_text(encoding="utf-8")
    store.put("_Schema/project-keys.yaml", held + "  tide-tables:\n    folder: Tide Tables\n    category: logistics\n")


def _edit_the_conventions(store: StoreIndex) -> None:
    store.put("_Schema/activation-conventions.yaml", "schema_version: 1\nanchors:\n  add_skip_folders: [Journal]\n")


def _edit_the_semantic_registry(store: StoreIndex) -> None:
    store.put(
        "_Schema/semantic-language-registry.yaml",
        "schema_version: 1\ncategories:\n  depot_rule:\n    description: Rules of the winter depot\n"
        "    aliases: [depot rules]\nkinds: {}\n",
    )


@pytest.mark.parametrize(
    "edit",
    [_edit_the_project_registry, _edit_the_conventions, _edit_the_semantic_registry],
    ids=["project registry", "activation conventions", "semantic registry"],
)
def test_an_input_that_the_change_log_does_not_name_still_gets_a_whole_update(store: StoreIndex, edit) -> None:
    """The change log names Markdown pages; the registries and the conventions are stored YAML that it leaves
    out. A stamp-only update that took the log's word for them would leave rows that a first build does not."""
    from evermatter import activation_conventions

    edit(store)
    activation_conventions.clear_cache()

    store.index.update(freshness_stamp="after-the-edit")

    assert store.walks == ["walk"]
    assert _rows(store.vault) == store.from_nothing(1)


def test_a_collection_the_change_log_does_not_name_still_gets_a_whole_update(
    store: StoreIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A collection commit leaves no row for a page, so only a fresh read of the collections can say that a list
    appeared. The fixture vault holds no collection store, so what discovery returns stands for that commit."""
    ledger = working_set_index._Candidate(
        anchor_id=f"{KB}/Records/Ledger/_collection.md",
        path=f"{KB}/Records/Ledger/_collection.md",
        ref=None,
        title="Ledger",
        kind="collection",
        lifecycle="active",
        signature="ledger",
        aliases=(),
        terms=("ledger",),
        categories=("fact",),
        source_signature="one",
    )
    discovered = working_set_index._collection_candidates
    monkeypatch.setattr(
        working_set_index,
        "_collection_candidates",
        lambda *a, **kw: (lambda records, plans: ([*records, ledger], plans))(*discovered(*a, **kw)),
    )
    _commit_outside_the_walk(store, "Elsewhere")

    store.index.update(freshness_stamp="after-the-collection")

    assert store.walks == ["walk"]
    assert "collection" in {row.kind for row in store.index.anchors()}
