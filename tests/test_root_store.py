"""A bound `root` vault in store mode is written and counted from the store, with no second tree.

The writer journey of `test_root_writers` runs here against a vault whose pages live in the store.
Every write lands at its root area, the store rows carry root paths, and the index counts come
from the store rather than from the folders on disk.
"""

from __future__ import annotations

import shutil
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from evermatter import audit, commands, layout, state_migration
from evermatter import schema as schema_module
from evermatter import vault as vault_module
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
from evermatter.vault_store import migrate, ownership, rederive, write
from evermatter.vault_store import read as store_read
from tests.conftest import FIXTURE_VAULT, bind_root_vault, initialize_vault_state_offline

KB = "Knowledge Base"
NOTES = "Notes"
AT = "2026-11-08T00:00:00Z"
UNIT = "## Observations\n\n- [finding] The runbook lists the restart order.\n"
LEASE_ENV = ("EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY", "EVERMATTER_CLOUD_CELL")


@pytest.fixture
def stored_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The root-vault fixture of `test_root_writers` with its pages in the store, served in store mode.

    The store is activated directly, without a coordinator, and the writer is bound as the service binds it.
    """
    for name in LEASE_ENV:
        monkeypatch.delenv(name, raising=False)
    dest = tmp_path / "rootvault"
    shutil.copytree(FIXTURE_VAULT / KB, dest, ignore=shutil.ignore_patterns(NOTES))
    shutil.move(dest / "_Schema", dest / ".exomem" / "schema")
    bind_root_vault(dest, monkeypatch)
    initialize_vault_state_offline(dest, source="root store fixture")
    with connection.open_writer(connection.store_path(dest), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            migrate.create_owner_schema(tx)
            tx.execute("INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                       "VALUES (1, 'store', 1, ?, 'test')", (AT,))
            rederive.record_derived_from_files(tx, 1)
        pages = tuple(
            write.PagePut(owned.rel, (dest / owned.rel).read_bytes(), owned.stat.st_mtime_ns)
            for owned in ownership.iter_owned(dest)
            if owned.ownership is ownership.Ownership.PAGE
        )
        write.commit(
            CollectionWriter(dest, handle),
            write.StoreChange(write.Origin.MIGRATION, "test fixture", puts=pages),
        )
        state_migration.record_vault_store_compatibility(dest, authority_check=lambda: True, active=True)
        token = preview._BOUND.set((dest.resolve(), CollectionWriter(dest, handle), False))
        try:
            yield dest
        finally:
            preview._BOUND.reset(token)


def _store_paths(root: Path) -> list[str]:
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return [row[0] for row in reader.execute("SELECT path FROM store_pages ORDER BY path")]


def test_writer_journey_in_store_mode_lands_at_the_root_areas(stored_root: Path) -> None:
    root = stored_root
    schema = schema_module.load_source_schema(root)
    with library_scope():
        created = commands.op_remember(
            root, content=UNIT, status="draft", title="Why churn rose", note_type="insight"
        )
        assert created["path"] == "Insights/Why churn rose.md"
        saved = commands.op_capture_source(
            root, schema, title="Pump maintenance handbook", content="Replace the seal every year.",
            source_kind="article", url="https://example.com/pump-handbook",
        )["source"]
        assert saved["path"].startswith("Sources/Articles/")
        evidence = commands.op_preserve_evidence(
            root, scope="Pump case", category="Readings", filename="pressure.csv",
            content="minute,kpa\n0,310\n",
        )
        assert evidence["path"] == "Evidence/Pump case/Readings/pressure.csv"
        entity = commands.op_connect_memory(
            root, operation="create-entity", entity_type="person", name="Mira Okafor",
            summary="Maintains the pump fleet.", why_in_kb="She owns the maintenance runbook.",
        )
        assert entity["path"].startswith("Entities/People/")
        commands.op_edit(
            root, path=created["path"], why="Add the cause.",
            old_string="restart order", new_string="restart order and cause",
        )
        replaced = commands.op_replace(
            root, created["path"], content=UNIT, note_type="insight", title="Why churn rose again",
            reason="The cause changed.", relation_disposition="reviewed_none",
            relation_review_reason="Nothing in this vault relates to the churn cause.",
        )
        commands.op_move_file(root, replaced["new_path"], "Insights/churn-causes.md")
        trashed = commands.op_delete(
            root, path="Insights/churn-causes.md", confirm=True, force_orphan=True
        )
        assert trashed["trash_path"].startswith("_trash/")
        recovered = commands.op_recover_from_trash(root, trash_path=trashed["trash_path"])
        assert recovered["restored_path"] == "Insights/churn-causes.md"

    stored = _store_paths(root)
    for expected in (
        "Insights/churn-causes.md",
        "Insights/Why churn rose.md",
        f"{saved['path']}",
        entity["path"],
        "Sources/index.md",
    ):
        assert expected in stored
    assert [path for path in stored if path.split("/")[0] in {KB, NOTES}] == []
    assert not (root / KB).exists()
    assert not (root / NOTES).exists()


def test_index_counts_come_from_the_store_in_a_root_vault(stored_root: Path) -> None:
    """Pages written in store mode are not on disk, so a count that walks the folders misses the first article.

    The second capture is the proof: only the store holds the first.
    """
    schema = schema_module.load_source_schema(stored_root)
    with library_scope():
        for title, url in (
            ("Pump maintenance handbook", "https://example.com/pump-handbook"),
            ("Valve inspection guide", "https://example.com/valve-guide"),
        ):
            commands.op_capture_source(
                stored_root, schema, title=title, content="Replace the seal every year.",
                source_kind="article", url=url,
            )
    with store_read.snapshot(stored_root) as view:
        sources_index = view.page("Sources/index.md").body.decode()
        top_index = view.page("index.md").body.decode()
    assert "\n- Articles — captured web/PDF content (4)" in sources_index
    assert "- Sources: 6 (articles: 4, books: 1, sessions: 1)" in top_index


def test_the_index_drift_check_counts_from_the_store_in_a_root_vault(stored_root: Path) -> None:
    """The audit compared the index rows with a count of the folders, so a stored note read as drift."""
    with library_scope():
        commands.op_remember(
            stored_root, content=UNIT, status="draft", title="Why churn rose", note_type="insight"
        )
    mismatches = [f.detail for f in audit._check_index_drift(stored_root) if "actual is" in f.detail]
    assert mismatches == []


def test_a_derived_name_is_held_once_across_the_vault_in_store_mode(stored_root: Path) -> None:
    """The name lookup reads the store: a stored page that has no file on disk still holds its name."""
    with library_scope():
        first = commands.op_remember(stored_root, content=UNIT, status="draft", title="Churn cause", note_type="procedure")["path"]
        assert not (stored_root / first).exists()
        pages = [
            commands.op_remember(stored_root, content=UNIT, status="draft", title=title, note_type="insight")["path"]
            for title in ("churn cause", "Churn cause")
        ]

    assert [first, *pages] == ["Procedures/Churn cause.md", "Insights/churn cause (2).md", "Insights/Churn cause (3).md"]
    assert {first, *pages} <= set(_store_paths(stored_root))


def test_a_store_mode_vault_keeps_its_layout_record_as_a_stored_page_that_no_generic_write_replaces(
    stored_root: Path,
) -> None:
    """The record is reserved, which must not take it out of the store: it stays a stored page and still reads as `root`."""
    record = "_Schema/vault-layout.yaml"
    assert record in _store_paths(stored_root)
    assert ownership.classify(record) is ownership.Ownership.PAGE

    with library_scope(), pytest.raises(ValueError, match="RESERVED_PATH"):
        commands.op_create_file(stored_root, path=record, content="layout: nested\n", overwrite=True)

    assert layout.inspect(stored_root).layout is layout.Layout.ROOT


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The statements that pooled store readers run: a spy on the reader that each snapshot lends."""
    statements: list[str] = []
    real = connection.store_reader

    def spy(path, pool=None, *, oldest=None):
        lent = real(path, pool, oldest=oldest)

        @contextmanager
        def traced():
            with lent as reader:
                reader.set_trace_callback(statements.append)
                try:
                    yield reader
                finally:
                    reader.set_trace_callback(None)

        return traced()

    monkeypatch.setattr(connection, "store_reader", spy)
    return statements


def _page_list_reads(statements: list[str]) -> int:
    return sum(statement.strip() == "SELECT path FROM store_pages" for statement in statements)


def _create(root: Path, title: str) -> str:
    with library_scope():
        return commands.op_remember(root, content=UNIT, status="draft", title=title, note_type="insight")["path"]


def test_root_creates_use_the_name_index_with_no_page_list_read(stored_root: Path, listings: list[str]) -> None:
    """Even the first create can check a name without loading every page path."""
    first = _create(stored_root, "Churn cause")
    reads_for_first = _page_list_reads(listings)
    listings.clear()
    second = _create(stored_root, "churn cause")

    assert (first, second) == ("Insights/Churn cause.md", "Insights/churn cause (2).md")
    assert reads_for_first == 0
    assert _page_list_reads(listings) == 0


def test_a_page_committed_outside_the_create_path_holds_its_name_with_no_page_list_read(
    stored_root: Path, listings: list[str]
) -> None:
    """A page added outside create holds its name as soon as the store commits it."""
    writer = preview._BOUND.get()[1]
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "another writer",
            puts=(write.PagePut("Insights/Churn cause.md", b"---\ntitle: Churn cause\n---\nbody\n"),),
        ),
    )
    listings.clear()

    again = _create(stored_root, "churn cause")

    assert again == "Insights/churn cause (2).md"
    assert _page_list_reads(listings) == 0


def _folder_listings(statements: list[str]) -> int:
    return sum("path >=" in statement for statement in statements)


def test_the_machinery_folders_pages_are_listed_once_and_then_follow_the_store_s_audit_log(
    stored_root: Path, listings: list[str]
) -> None:
    """A trash folder grows with use, so a short-link render that listed it from the store each time cost more as the vault grew."""
    page = _create(stored_root, "Churn cause")
    assert vault_module._machinery_stored(stored_root) == []
    assert _folder_listings(listings) > 0

    with library_scope():
        trashed = commands.op_delete(stored_root, path=page, confirm=True, force_orphan=True)["trash_path"]
    listings.clear()

    assert vault_module._machinery_stored(stored_root) == [trashed]
    with library_scope():
        restored = commands.op_recover_from_trash(stored_root, trash_path=trashed)["restored_path"]
    listings.clear()
    assert restored == page
    assert vault_module._machinery_stored(stored_root) == []
    assert _folder_listings(listings) == 0


def test_restricted_generated_listings_omit_withheld_pages_and_count_only_visible_pages(
    stored_root: Path,
) -> None:
    """A root-layout store-mode index is content too: its rows and folder counts cannot name a withheld page."""
    schema = schema_module.load_source_schema(stored_root)
    with library_scope():
        visible = commands.op_capture_source(
            stored_root, schema, title="Visible capture", content="Visible capture body.",
            source_kind="article", url="https://example.com/visible-capture",
        )["source"]["path"]
        hidden = commands.op_capture_source(
            stored_root, schema, title="Hidden capture", content="Hidden capture body.",
            source_kind="article", url="https://example.com/hidden-capture",
        )["source"]["path"]
        unrestricted = commands.op_get(stored_root, "Sources/index.md")["body"]

    governance = stored_root / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(exist_ok=True)
    (governance / "scopes" / "hidden.yaml").write_text(
        f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Hidden\npaths: ["{hidden}"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "hidden-external.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 0\n',
        encoding="utf-8",
    )
    external = RequestPrincipal(audience_id="external", surface="mcp")

    with request_scope(external):
        restricted = commands.op_get(stored_root, "Sources/index.md")["body"]

    visible_stem = Path(visible).stem
    hidden_stem = Path(hidden).stem
    assert visible_stem in unrestricted and hidden_stem in unrestricted
    assert visible_stem in restricted
    assert hidden_stem not in restricted and hidden not in restricted
    assert "(4)" in unrestricted
    assert "(3)" in restricted and "(4)" not in restricted


def test_a_page_of_a_root_vault_reads_from_the_store_while_its_projection_lags(stored_root: Path) -> None:
    """A byte reader that finds the vault by a wrapper folder in the path serves the lagging projection
    of a vault whose pages sit at the vault root."""
    writer = preview._BOUND.get()[1]
    page = "Insights/Flat.md"
    lagging = b"the projection, which lags\n"
    committed = b"---\ntitle: Flat\n---\nAn edit that only the store holds.\n"
    (stored_root / "Insights").mkdir(exist_ok=True)
    (stored_root / page).write_bytes(lagging)
    write.commit(
        writer,
        write.StoreChange(write.Origin.OUTSIDE_EDITOR, "another writer", puts=(write.PagePut(page, committed),)),
    )

    assert (stored_root / page).read_bytes() == lagging
    assert vault_module.read_bytes_without_pinning(stored_root / page, stored_root) == committed
