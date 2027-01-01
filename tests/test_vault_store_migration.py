"""Store mode's migration and rollback, driven through the owner's CLI against a real loopback coordinator.

OpenSpec make-vault-store-canonical tasks 1.3 to 1.5. The vault is generated: the collection-store
fixtures' legacy vault, moved into the collection store by ``collections migrate``, plus two linked notes.
Every case runs the offline-owner route on the real lease, as an operator at a terminal would. The
interpreter that dies in the crash case is a real child process, killed by the operating system.
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
import test_governance_active_tuple as active
from hard_kill import KILLED, kill_self
from test_collection_store_migration import (
    MIGRATE,
    OPERATOR,
    legacy_vault,
    printed,
    stop_writer,
    vault_bytes,
)
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401

from evermatter import __main__ as cli
from evermatter import (
    deferred_index,
    epistemic_graph,
    find,
    freshness,
    graph_sync,
    index_sync,
    lexstore,
    memory_refs,
    records,
    state_migration,
    state_paths,
    writer_lease,
)
from evermatter import vault as pages
from evermatter.collection_store import capability, connection, custody, replica, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import page_admission
from evermatter.governance.principal import library_scope
from evermatter.vault_store import (
    derivation,
    migrate,
    mode,
    ownership,
    projector,
    relationship_files,
    relationships,
    verify,
    write,
)

ALPHA = "Knowledge Base/Notes/Alpha.md"
BETA = "Knowledge Base/Notes/Beta.md"
DIAGRAM = "Knowledge Base/Notes/diagram.bin"
DIAGRAM_BYTES = bytes(range(256))
RELEASED = MIGRATE | {capability.VAULT_STORE_V1}
#: The lease handback republishes the collection replica here, so its bytes move even when nothing of the vault does.
REPLICA_DIRECTORY = "Knowledge Base/_Collections"


def _lease_environment(tmp_path, url):
    return {
        "EVERMATTER_VAULT_PATH": str(tmp_path / "vault"),
        "EVERMATTER_WRITER_LEASE_URL": url,
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "store-mode",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease-service"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
        # Long enough that a loaded runner's late renewal does not let a live owner's lease
        # expire, which fences the owner's own step with WRITER_FENCED. An owner that a test
        # kills, whose hand-back it breaks or whose lease it lets lapse takes SHORT_LEASE_TTL.
        "EVERMATTER_WRITER_LEASE_TTL": "10",
    }


#: The lease of an owner that a test kills, whose hand-back it breaks or whose lease it lets lapse
#: on purpose, so the test waits out that lease in seconds.
SHORT_LEASE_TTL = "3"


def patch_store_mode(tmp_path, monkeypatch, url):
    """A store-mode owner's process: its state root, its single-host lease and a build that ships store mode."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(OPERATOR, raising=False)
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    for name, value in _lease_environment(tmp_path, url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(capability, "RELEASED", RELEASED)
    if capability.vault_store_migration_platform_refusal():
        # Qualify the real NTFS migration path beyond the shipped platform refusal.
        monkeypatch.setattr(capability, "sys", SimpleNamespace(platform="linux"))


def file_mode_vault(tmp_path, **shape):
    """A file-mode vault with three linked files, its collections migrated and its indexes built."""
    root = legacy_vault(tmp_path / "vault", **shape)
    (root / ALPHA).write_text(
        "---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nThe lighthouse keeper logs the tide in [[Beta]].\n"
    )
    (root / DIAGRAM).write_bytes(DIAGRAM_BYTES)
    (root / BETA).write_text(
        "---\ntitle: Beta\ntype: note\n---\n# Beta\n\nThe tide table that the lighthouse keeper reads.\n"
    )
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, OPERATOR_SECRET)
        assert cli._collections_main(["migrate", "--vault", str(root), "--apply"]) == 0
    build_indexes(root)
    return root


@pytest.fixture
def vault(tmp_path, monkeypatch, coordinator_url, capsys, request):  # noqa: F811
    """A file-mode vault with built indexes, a collection store, and a single-host lease the owner can take."""
    patch_store_mode(tmp_path, monkeypatch, coordinator_url)
    with library_scope():
        root = file_mode_vault(tmp_path, **getattr(request, "param", {}))
        capsys.readouterr()
        yield root
    stop_writer()


def build_indexes(root, *, join_active=True):
    """The owners' cold lexical, graph and reference sidecars, as a service's first start leaves them.

    `join_active=False` is for a caller whose earlier rebuild has already ended, maybe pending.
    """
    if join_active:
        graph_sync.await_active_rebuild(root)  # a write above starts one on its own thread
    lexstore.search_bm25(root, "lighthouse", 3, scope="kb", repair=True)
    epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
    memory_refs.ReferenceIndex(root).rebuild_all()


def store_mode(root, *arguments, operator=True):
    """`evermatter store-mode ...`, the operator credential set only for the command that applies."""
    with pytest.MonkeyPatch.context() as shell:
        if operator:
            shell.setenv(OPERATOR, OPERATOR_SECRET)
        return cli._store_mode_main([*arguments, "--vault", str(root)])


def migrate_apply(root):
    return store_mode(root, "migrate", "--apply", "--why", "drill")


def rollback_apply(root, export, *extra):
    return store_mode(
        root, "rollback", "--apply", "--export-to", str(export), "--why", "drill", *extra
    )


def table_rows(database, table):
    return sorted(database.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)


def sidecar(path):
    return closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True))


def store_objects(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return {name for (name,) in reader.execute("SELECT name FROM sqlite_master")}


@pytest.mark.parametrize(("platform", "arguments"), [
    ("win32", ("--dry-run",)),
    ("win32", ("--apply", "--why", "drill")),
    ("cygwin", ("--dry-run",)),
    ("msys", ("--dry-run",)),
])
def test_windows_migration_refuses_and_leaves_the_vault_in_file_mode(
    vault, capsys, monkeypatch, platform, arguments,
):
    """A Windows owner receives a named refusal before the unqualified migration touches the vault."""
    monkeypatch.setattr(capability, "sys", SimpleNamespace(platform=platform))
    before = vault_bytes(vault)

    assert store_mode(vault, "migrate", *arguments) == 1

    refusal = capsys.readouterr().err
    assert "VAULT_STORE_WINDOWS_UNSUPPORTED" in refusal
    assert "Keep using this vault in file mode" in refusal
    assert store_mode(vault, "status") == 0
    status = printed(capsys)
    assert (status["mode"], status["gate"]) == (mode.FILE_MODE, "off")
    assert status["migration_refusal"] == "VAULT_STORE_WINDOWS_UNSUPPORTED"
    assert mode.state(vault) == mode.FILE_MODE
    assert vault_bytes(vault) == before


def test_a_migration_stores_every_file_and_the_rows_equal_the_sidecars_and_no_vault_byte_changes(
    vault, capsys
):
    """A migration that rewrites a vault file, stores bytes that differ from the file, or installs rows that differ
    from the sidecars the readers use today."""
    before = vault_bytes(vault, outside=REPLICA_DIRECTORY)
    expected = {
        owned.rel: (vault / owned.rel).read_bytes()
        for owned in ownership.iter_owned(vault)
        if owned.ownership is ownership.Ownership.PAGE
    }
    assert store_mode(vault, "migrate", "--dry-run", operator=False) == 0
    assert printed(capsys)["pages"] == len(expected)
    assert migrate_apply(vault) == 0
    applied = printed(capsys)
    assert applied["status"] == "migrated" and applied["pages"] == len(expected)
    assert applied["reference_sidecar"] == {"checked": True, "differing_rows": 0, "tables": {}}
    assert mode.store_mode_active(vault)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert dict(store.execute("SELECT path, body FROM store_pages")) == expected
        assert store.execute("SELECT path, sha256, size FROM store_binaries").fetchall() == [
            (DIAGRAM, hashlib.sha256(DIAGRAM_BYTES).hexdigest(), len(DIAGRAM_BYTES))
        ]
        assert store.execute("SELECT operation, reason FROM store_audit").fetchall() == [
            ("migrate", "drill")
        ]
        with sidecar(lexstore.lexical_path(vault)) as lexical:
            for table in ("pages", "fts", "title_fts", "wikilink_keys", "semantic_units", "unit_row_keys", "unit_fts"):
                assert table_rows(store, table) == table_rows(lexical, table)
            assert table_rows(lexical, "pages"), (
                "the lexical catalogue must hold pages for this check to mean anything"
            )
        with sidecar(epistemic_graph.sidecar_path(vault)) as graph:
            for table in ("graph_nodes", "graph_edges", "graph_dependencies"):
                assert table_rows(store, table) == table_rows(graph, table)
            assert table_rows(graph, "graph_edges"), (
                "the graph must hold the link for this check to mean anything"
            )
        with sidecar(memory_refs.sidecar_path(vault)) as references:
            assert table_rows(store, "identities") == table_rows(references, "identities")
            assert table_rows(references, "identities"), (
                "the reference index must hold pages for this check to mean anything"
            )
    assert vault_bytes(vault, outside=REPLICA_DIRECTORY) == before
    # The replica moves, so check what it carries: none of the pages, and none of the index objects that migration added.
    with closing(connection.open_reader(connection.store_path(vault))) as store:
        added = {name for (name,) in store.execute("SELECT name FROM store_mode_objects")}
    assert added, "migration must have recorded the objects it added for this check to mean anything"
    with closing(connection.open_reader(replica.replica_path(vault), governed=False)) as copy:
        names = {name for (name,) in copy.execute("SELECT name FROM sqlite_master")}
        assert not names & added
        assert all(
            copy.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            for table in schema.VAULT_STORE_TABLES
            if table in names
        )


def test_a_migration_without_prior_indexes_builds_its_rows_cold(vault, capsys):
    """An export moved to a fresh machine has no lexical or graph sidecar; migration derives both."""
    lexstore.lexical_path(vault).unlink()
    epistemic_graph.sidecar_path(vault).unlink()

    assert store_mode(vault, "migrate", "--dry-run", operator=False) == 0
    report = printed(capsys)
    assert report["cold_build"]["sidecars"] == ["graph", "lexical"]

    assert migrate_apply(vault) == 0
    applied = printed(capsys)
    assert applied["status"] == "migrated"
    assert mode.store_mode_active(vault)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0] > 0
        assert store.execute("SELECT COUNT(*) FROM pages").fetchone()[0] > 0
        assert store.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0] > 0
        assert store.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == (
            str(lexstore.SCHEMA_VERSION),
        )
        assert store.execute("SELECT value FROM graph_meta WHERE key='schema_version'").fetchone() == (
            str(epistemic_graph.SCHEMA_VERSION),
        )


def test_a_migration_reads_the_files_once_for_link_and_admission_rows_and_stores_that_derivation(
    vault, capsys, monkeypatch, tmp_path
):
    """A migration that derives the inbound-link and admission rows from the files a second time, which costs a second
    walk of the vault and can store rows from files that moved between the two reads."""
    reads = []
    for owner, name in ((pages, "derive_inbound_rows"), (page_admission, "derive_files")):
        original = getattr(owner, name)

        def counted(*args, _original=original, _name=name, **kwargs):
            reads.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    assert migrate_apply(vault) == 0, capsys.readouterr().err

    assert sorted(reads) == ["derive_files", "derive_inbound_rows"]
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(vault, expected)
    with closing(sqlite3.connect(expected)) as derived, closing(
        connection.open_reader(connection.store_path(vault), governed=False)
    ) as store:
        for table in ("inbound_links", "inbound_sources", "page_admission"):
            assert table_rows(store, table) == table_rows(derived, table)
            assert table_rows(store, table), f"{table} must hold rows for this check to mean anything"


def test_an_edit_that_the_word_index_never_saw_moves_with_the_vault(vault, capsys):
    """Defect: a save or a changed file right before the stop left the index late, and the whole vault stayed on files."""
    (vault / ALPHA).write_text((vault / ALPHA).read_text() + "\nA later edit about a wombat.\n")
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT p.path FROM fts JOIN pages p ON p.rowid = fts.rowid WHERE fts MATCH 'wombat'").fetchall() == [(ALPHA,)]


def test_a_word_index_row_that_its_unchanged_file_does_not_give_refuses_the_migration_and_names_the_page(
    vault, capsys
):
    """A migration that copies a wrong index into the store and calls it proven."""
    with closing(sqlite3.connect(lexstore.lexical_path(vault))) as index, index:
        assert index.execute("UPDATE pages SET title = 'Another title' WHERE path = ?", (ALPHA,)).rowcount == 1
    objects = store_objects(vault)
    assert migrate_apply(vault) == 1
    error = capsys.readouterr().err
    assert "VAULT_STORE_VERIFICATION_FAILED" in error and ALPHA in error
    assert store_objects(vault) == objects
    assert not mode.store_mode_active(vault)
    assert (
        state_migration.VAULT_STORE_COMPATIBILITY_ID
        not in state_migration.recorded_descriptor_ids(vault)
    )


def test_graph_parity_uses_the_derived_schema_when_a_sidecar_has_extra_columns(tmp_path):
    expected = tmp_path / "expected.sqlite"
    with closing(sqlite3.connect(expected)) as derived, derived:
        derived.execute("CREATE TABLE graph_edges (edge_key TEXT PRIMARY KEY, target TEXT)")
        derived.execute("INSERT INTO graph_edges VALUES ('edge-a','unit-a')")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as sidecar:
        sidecar.execute(
            "CREATE TABLE graph_edges (edge_key TEXT PRIMARY KEY, target TEXT, future_column TEXT)"
        )
        sidecar.execute("INSERT INTO graph_edges VALUES ('edge-a','unit-a','future value')")
        assert not verify.compare_tables(sidecar, expected).differences
        sidecar.execute("UPDATE graph_edges SET target = 'unit-b'")
        assert verify.compare_tables(sidecar, expected).differences == (
            verify.Difference("graph_edges", 2, ("edge-a",)),
        )


def test_a_graph_sidecar_edge_to_a_page_that_left_the_catalogue_is_replaced_by_the_files_rows_and_reported(
    vault, capsys, tmp_path
):
    """A migration that refuses, or copies a stale edge, because the graph sidecar kept what a vanished page's linker authored."""
    (vault / BETA).unlink()
    # The catalogue and the references follow the files. The graph sidecar drops the vanished page's own
    # rows and keeps Alpha's edge toward it, as when the path that removed a target missed its linkers.
    lexstore.search_bm25(vault, "lighthouse", 3, scope="kb", repair=True)
    memory_refs.ReferenceIndex(vault).rebuild_all()
    with closing(epistemic_graph.EpistemicGraphIndex(vault)._connect()) as graph, graph:
        epistemic_graph.drop_page_graph_rows(graph, BETA)
    with sidecar(epistemic_graph.sidecar_path(vault)) as graph:
        kept = graph.execute(
            "SELECT edge_key FROM graph_edges WHERE source_path = ? AND dst_page_key = ?",
            (ALPHA, f"file:{BETA}"),
        ).fetchall()
    assert kept, "the sidecar must hold the stale edge for this check to mean anything"

    assert migrate_apply(vault) == 0, capsys.readouterr().err

    applied = printed(capsys)
    assert applied["status"] == "migrated"
    stale = applied["graph_sidecar"]
    assert stale["differing_rows"] >= len(kept)
    assert stale["tables"]["graph_edges"]["keys"]
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(vault, expected)
    with closing(sqlite3.connect(expected)) as derived, closing(
        connection.open_reader(connection.store_path(vault), governed=False)
    ) as store:
        for table in ("graph_nodes", "graph_edges", "graph_parent_refs", "graph_dependencies"):
            assert table_rows(store, table) == table_rows(derived, table)
        assert not store.execute(
            "SELECT 1 FROM graph_edges WHERE dst_page_key = ?", (f"file:{BETA}",)
        ).fetchall()


def test_a_stale_reference_sidecar_is_replaced_by_the_files_rows_and_reported(
    vault, capsys, tmp_path
):
    """A migration that refuses, or copies a stale row, because the reference sidecar kept what its page no longer gives."""
    with closing(sqlite3.connect(memory_refs.sidecar_path(vault))) as references:
        with references:
            references.execute(
                "UPDATE identities SET raw_id = 'planted' WHERE path = ?", (ALPHA,)
            )
            references.execute(
                "INSERT INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
                ("Knowledge Base/Notes/Old Alpha.md", ALPHA, "old alpha"),
            )

    assert migrate_apply(vault) == 0, capsys.readouterr().err

    applied = printed(capsys)
    assert applied["status"] == "migrated"
    stale = applied["reference_sidecar"]
    assert stale["checked"] is True
    # The planted identity row and the derived one each stand on one side only; the planted prior path stands on one.
    assert stale["differing_rows"] == 3
    assert stale["tables"]["identities"] == {"rows": 2, "keys": [ALPHA]}
    assert stale["tables"]["prior_paths"]["rows"] == 1
    _assert_reference_rows_equal_a_fresh_derivation(vault, tmp_path)
    with closing(connection.open_reader(connection.store_path(vault))) as store:
        assert not store.execute("SELECT 1 FROM identities WHERE raw_id = 'planted'").fetchall()


@pytest.mark.parametrize(("index", "owner", "stamps"), [
    ("reference_sidecar", memory_refs, "ref_meta"), ("graph_sidecar", epistemic_graph, "graph_meta"),
])
@pytest.mark.parametrize(
    ("state", "reason"),
    [("absent", "is missing"), ("older-version", "is at version"), ("corrupt", "is unreadable"),
     ("without-a-table", "could not be read"), ("corrupt-rows", "could not be read")],
)
def test_an_absent_or_outdated_reference_or_graph_sidecar_neither_refuses_nor_fails_the_migration_and_is_reported(
    vault, capsys, tmp_path, index, owner, stamps, state, reason
):
    """Defect: a vault that moved inside an update still had the last release's graph index, and the move refused it."""
    path = owner.sidecar_path(vault)
    if state in ("absent", "corrupt"):
        for leftover in path.parent.glob(f"{path.name}*"):
            leftover.unlink()
        if state == "corrupt":
            path.write_bytes(b"not a database")
    elif state in ("without-a-table", "corrupt-rows"):
        # Defect: the version stamp reads, so the move trusted the index and failed on its rows.
        rows = {"graph_meta": "graph_edges", "ref_meta": "identities"}[stamps]
        with closing(sqlite3.connect(path, isolation_level=None)) as sidecar:
            sidecar.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            (page,) = sidecar.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (rows,)).fetchone()
            (size,) = sidecar.execute("PRAGMA page_size").fetchone()
            if state == "without-a-table":
                sidecar.execute(f"DROP TABLE {rows}")
        if state == "corrupt-rows":
            with path.open("r+b") as damaged:
                damaged.seek((page - 1) * size)
                damaged.write(b"\xff" * size)
    else:
        with closing(sqlite3.connect(path)) as sidecar, sidecar:
            sidecar.execute(
                f"UPDATE {stamps} SET value = ? WHERE key = 'schema_version'", (str(owner.SCHEMA_VERSION - 1),),
            )

    assert store_mode(vault, "migrate", "--dry-run", operator=False) == 0, capsys.readouterr().err
    dry_run = printed(capsys)[index]
    assert dry_run["checked"] is False and "apply" in dry_run
    assert migrate_apply(vault) == 0, capsys.readouterr().err

    applied = printed(capsys)
    assert applied["status"] == "migrated"
    assert applied[index]["checked"] is False
    assert reason in applied[index]["reason"]
    assert "differing_rows" not in applied[index]
    _assert_reference_rows_equal_a_fresh_derivation(vault, tmp_path)
    with closing(sqlite3.connect(tmp_path / "expected.sqlite")) as derived, closing(
        connection.open_reader(connection.store_path(vault), governed=False)
    ) as store:
        assert table_rows(store, "graph_edges") == table_rows(derived, "graph_edges") != []
        assert store.execute("SELECT value FROM graph_meta WHERE key = 'schema_version'").fetchone() == (
            str(epistemic_graph.SCHEMA_VERSION),
        )


def _assert_reference_rows_equal_a_fresh_derivation(root, tmp_path):
    """The store's reference rows equal what the owners derive from the files now, and are not empty."""
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(root, expected)
    with closing(sqlite3.connect(expected)) as derived, closing(
        connection.open_reader(connection.store_path(root))
    ) as store:
        for table in ("identities", "prior_paths"):
            assert table_rows(store, table) == table_rows(derived, table)
        assert table_rows(store, "identities"), "the store must hold identities for this check to mean anything"


def test_a_file_edited_between_staging_and_install_refuses_the_migration(
    vault, capsys, monkeypatch
):
    """A migration that installs the bytes it staged over a file a person changed while it proved."""
    prove = migrate.verify_staged

    def proved_then_edited(*arguments, **keywords):
        outcome = prove(*arguments, **keywords)
        (vault / BETA).write_text(
            "---\ntitle: Beta\ntype: note\n---\n# Beta\n\nEdited while the proof ran.\n"
        )
        return outcome

    monkeypatch.setattr(migrate, "verify_staged", proved_then_edited)
    objects = store_objects(vault)
    assert migrate_apply(vault) == 1
    error = capsys.readouterr().err
    assert "VAULT_STORE_FILES_CHANGED" in error and BETA in error
    assert store_objects(vault) == objects
    assert not mode.store_mode_active(vault)


def _migrate_and_die(environment, released, migration_platform):
    """`migrate --apply` in a fresh interpreter that the operating system kills inside the install transaction."""
    os.environ.clear()
    os.environ.update(environment)
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    capability.RELEASED = released
    capability.sys = SimpleNamespace(platform=migration_platform)

    def die(*arguments, **keywords):
        kill_self()

    migrate._recheck_files = die  # runs after the rows are copied and before the commit
    with library_scope():
        cli._store_mode_main(
            ["migrate", "--vault", environment["EVERMATTER_VAULT_PATH"], "--apply", "--why", "kill"]
        )
    os._exit(0)


@pytest.mark.parametrize("rerun", ["migrate", "rollback"])
def test_a_kill_during_the_install_leaves_file_mode_and_either_command_reruns_cleanly(
    vault, capsys, tmp_path, rerun
):
    """A killed install that leaves a vault half in store mode, or an id that no command clears afterwards."""
    objects = store_objects(vault)
    child = multiprocessing.get_context("spawn").Process(
        target=_migrate_and_die,
        args=(
            {**os.environ, OPERATOR: OPERATOR_SECRET, "EVERMATTER_WRITER_LEASE_TTL": SHORT_LEASE_TTL},
            RELEASED,
            capability.sys.platform,
        ),
    )
    child.start()
    child.join(180)
    assert child.exitcode == KILLED
    assert not mode.store_mode_active(vault)
    assert store_objects(vault) == objects
    assert state_migration.VAULT_STORE_COMPATIBILITY_ID in state_migration.recorded_descriptor_ids(
        vault
    )
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)
    capsys.readouterr()
    if rerun == "migrate":
        assert migrate_apply(vault) == 0
        assert printed(capsys)["resumed_interrupted_activation"] is True
        assert mode.store_mode_active(vault)
    else:
        assert rollback_apply(vault, tmp_path / "export") == 0
        assert printed(capsys)["status"] == "interrupted-activation-cleared"
        assert (
            state_migration.VAULT_STORE_COMPATIBILITY_ID
            not in state_migration.recorded_descriptor_ids(vault)
        )
        assert not mode.store_mode_active(vault)


def test_a_rollback_returns_every_find_and_graph_answer_that_the_vault_gave_before_the_migration(
    vault, tmp_path, monkeypatch
):
    """A rollback that loses a page or leaves an index that answers differently than before store mode, or a vault
    that cannot enter store mode again afterwards."""
    target = vault / BETA
    target.write_bytes(target.read_bytes() + b"\n- [rule] Check the tide. ^tide\n")
    source = vault / ALPHA
    source.write_bytes(source.read_bytes() + b"\n![[Beta#^tide]]\n")
    build_indexes(vault)
    with sidecar(epistemic_graph.sidecar_path(vault)) as graph:
        file_links = table_rows(graph, "graph_unit_links")
    assert len(file_links) == 1

    def check_stored_links():
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
            assert table_rows(store, "graph_unit_links") == file_links

    def answers():
        with library_scope():
            return (
                find.find(vault, query="lighthouse tide", mode="keyword", graph=False),
                epistemic_graph.graph_context(vault, path=ALPHA, depth=2),
            )

    before_files = vault_bytes(vault, outside=REPLICA_DIRECTORY)
    before = answers()
    assert ALPHA in json.dumps(before[0], default=str), (
        "the find answer must hit a page for this drill to mean anything"
    )
    assert before[1]["edges"], (
        "the graph answer must carry the link for this drill to mean anything"
    )
    assert migrate_apply(vault) == 0
    check_stored_links()
    with monkeypatch.context() as windows:
        windows.setattr(capability, "sys", SimpleNamespace(platform="win32"))
        assert answers() == before
        assert rollback_apply(vault, tmp_path / "export") == 0
    assert not mode.store_mode_active(vault)
    assert (
        state_migration.VAULT_STORE_COMPATIBILITY_ID
        not in state_migration.recorded_descriptor_ids(vault)
    )
    assert vault_bytes(vault, outside=REPLICA_DIRECTORY) == before_files
    assert answers() == before
    exported = json.loads((tmp_path / "export/export.json").read_text())
    assert exported["audit_rows"] == 1
    audit = [
        json.loads(line) for line in (tmp_path / "export/audit.jsonl").read_text().splitlines()
    ]
    assert [entry["operation"] for entry in audit] == ["migrate"]
    assert not store_objects(vault) & {"pages", "fts", "graph_nodes", "graph_edges", "graph_unit_links"}
    with closing(connection.open_reader(connection.store_path(vault))) as store:
        assert store.execute("SELECT mode FROM store_mode").fetchone() == ("file",)
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone() == (0,)
        assert [
            row[0] for row in store.execute("SELECT operation FROM store_audit ORDER BY seq")
        ] == [
            "migrate",
            "rollback",
        ]
    # A vault that returned to file mode migrates again, and the store keeps its history across both.
    assert migrate_apply(vault) == 0
    assert mode.store_mode_active(vault)
    check_stored_links()


#: The source of the relationships that `portable_relations` writes: its page is not in the vault, its relations file is.
KEEPER = "Knowledge Base/Notes/Keeper.md"


def portable_relations(root, *targets, anchor="watch"):
    """Write the relations file of a page that supports each of ``targets``; return the lines of the block on each."""
    source = relationships.UnitIdentity("keeper-unit", KEEPER, anchor)
    edges = [relationships.Relationship(f"keeper-{number}", source.id, "supports", target_page_path=target)
             for number, target in enumerate(targets)]
    (root / relationship_files.path_for(KEEPER)).write_bytes(b"".join(relationship_files.lines(
        KEEPER, 1, (source,), (relationships.BoundRelationship(edge, source, None) for edge in edges),
    )))
    return [
        "### Stored relationships", "- Incoming supports for page: 1", f"- page \u00b7 supports from {KEEPER}#{anchor}",
    ]


def test_a_migration_strips_projected_relationship_text_before_indexing(vault):
    source = (vault / ALPHA).read_bytes()
    (vault / ALPHA).write_bytes(relationship_files.splice_block(
        source, portable_relations(vault, ALPHA, anchor="luminous-decorative-trident"),
    ))
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT body FROM store_pages WHERE path=?", (ALPHA,)).fetchone() == (source,)
        assert b"luminous-decorative-trident" not in str(store.execute(
            "SELECT * FROM pages WHERE path=?", (ALPHA,),
        ).fetchone()).encode()


VIDEO_PAGE = "Knowledge Base/Evidence/Video/clip.mp4.md"
FRAME = "Knowledge Base/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"


def test_a_move_refuses_a_relationships_block_that_no_relations_file_accounts_for(vault, capsys):
    """The page came from a store-mode vault without the relations file that holds what its block counts."""
    source = (vault / ALPHA).read_bytes()
    lines = portable_relations(vault, ALPHA)
    kept = vault / relationship_files.path_for(KEEPER)
    portable = kept.read_bytes()
    kept.unlink()
    projected = relationship_files.splice_block(source, lines)
    (vault / ALPHA).write_bytes(projected)
    build_indexes(vault)
    capsys.readouterr()

    assert store_mode(vault, "migrate", "--dry-run") == 1  # the dry run meets the same refusal
    assert "VAULT_STORE_RELATIONS_MISSING" in capsys.readouterr().err
    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_MISSING" in refusal and ALPHA in refusal
    assert "relations files" in refusal and "evermatter:relations-end" in refusal
    assert not mode.store_mode_active(vault)
    assert (vault / ALPHA).read_bytes() == projected

    kept.write_bytes(portable)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT body FROM store_pages WHERE path = ?", (ALPHA,)).fetchone() == (source,)


def test_a_move_reports_a_block_that_is_out_of_date_and_a_copied_one_and_goes_on(vault, capsys):
    """The other end got another anchor after the block was written, and a sync tool left a copy of the page."""
    source = (vault / ALPHA).read_bytes()
    projected = relationship_files.splice_block(source, portable_relations(vault, ALPHA))
    current = portable_relations(vault, ALPHA, anchor="another-watch")
    copy = ALPHA.replace(".md", " (held).md")
    (vault / ALPHA).write_bytes(projected)
    (vault / copy).write_bytes(relationship_files.splice_block(source, current))
    build_indexes(vault)
    capsys.readouterr()

    expected = {"count": 2, "pages": sorted([copy, ALPHA]), "matched_paths": {copy: ALPHA, ALPHA: ALPHA}}
    assert store_mode(vault, "migrate", "--dry-run") == 0
    assert printed(capsys)["relations_blocks_out_of_date"] == expected
    assert migrate_apply(vault) == 0
    assert printed(capsys)["relations_blocks_out_of_date"] == expected
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        for page in (ALPHA, copy):
            assert store.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone() == (source,)


def test_a_block_that_arrives_after_the_checks_is_refused_while_the_move_loads_the_files(vault, capsys, monkeypatch):
    projected = relationship_files.splice_block((vault / ALPHA).read_bytes(), portable_relations(vault, ALPHA))
    (vault / relationship_files.path_for(KEEPER)).unlink()
    checks = migrate.preflight

    def synced_after(*args, **options):
        report = checks(*args, **options)
        (vault / ALPHA).write_bytes(projected)
        return report

    monkeypatch.setattr(migrate, "preflight", synced_after)
    capsys.readouterr()
    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_MISSING" in refusal and ALPHA in refusal
    assert not mode.store_mode_active(vault)
    assert (vault / ALPHA).read_bytes() == projected


def test_a_move_refuses_a_block_whose_removal_would_join_two_authored_lines(vault, capsys):
    head = (vault / ALPHA).read_bytes().rstrip(b"\n")
    projected = relationship_files.splice_block(head, portable_relations(vault, ALPHA))
    (vault / ALPHA).write_bytes(projected + b"A line below the block.\n")
    build_indexes(vault)
    capsys.readouterr()
    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_BLOCK_JOINS" in refusal and ALPHA in refusal
    assert not mode.store_mode_active(vault)
    assert (vault / ALPHA).read_bytes() == projected + b"A line below the block.\n"

    # The remedy: an empty line after the block keeps the two lines apart.
    (vault / ALPHA).write_bytes(projected + b"\nA line below the block.\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT body FROM store_pages WHERE path = ?", (ALPHA,)).fetchone() == (
            head + b"\nA line below the block.\n",)


def _with_block(root, page, body):
    """A page that still carries the managed relationships block in file mode, as a copied store-mode file does."""
    return relationship_files.splice_block(body.encode(), portable_relations(root, page))


def _classed_video_with_a_frame(root):
    """A video page that has a relationships block and a sensitivity class, and one frame that inherits from it."""
    (root / FRAME).parent.mkdir(parents=True)
    (root / VIDEO_PAGE.removesuffix(".md")).write_bytes(b"\0video")
    (root / VIDEO_PAGE).write_bytes(_with_block(root, VIDEO_PAGE, "---\ntitle: Clip\ntype: source\nsensitivity: [health]\n---\n\nA clip.\n"))
    (root / FRAME).write_text(
        "---\ntitle: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n---\n\nA frame.\n"
    )


def _queued_scope_rows(root):
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as store:
        return {path for (path,) in store.execute("SELECT path FROM scope_set_queue")}


@pytest.mark.parametrize("selector", [None, "tags: [secret]", 'sensitivity: ["health"]'],
                         ids=["no-policy", "tag-scope", "class-scope"])
def test_a_page_with_a_relationships_block_and_a_class_migrates_queued_and_migrates_again(
    vault, tmp_path, capsys, selector,
):
    from test_vault_store_readers import restrict_external

    source = "---\ntitle: Alpha\ntype: note\nsensitivity: [health]\n---\n# Alpha\n\nA tide log.\n"
    if selector:
        restrict_external(vault, selector)

    # Twice: the block can reach a vault again after a rollback.
    for attempt in ("first", "after-rollback"):
        (vault / ALPHA).write_bytes(_with_block(vault, ALPHA, source))
        build_indexes(vault)
        assert migrate_apply(vault) == 0, capsys.readouterr().err
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
            assert store.execute("SELECT body FROM store_pages WHERE path = ?", (ALPHA,)).fetchone() == (source.encode(),)
            assert store.execute(
                "SELECT s.class FROM sensitivity_items i JOIN sensitivity_support s USING (item_id) WHERE i.key = ?",
                (ALPHA,),
            ).fetchall() == [("health",)]
        # The install derives every page's lineage and queues each page that holds a class.
        assert ALPHA in _queued_scope_rows(vault)
        if attempt == "first":
            assert rollback_apply(vault, tmp_path / "export") == 0, capsys.readouterr().err


@pytest.mark.parametrize("selector", [None, "tags: [secret]"], ids=["no-policy", "tag-scope"])
def test_a_frame_under_a_classed_block_page_migrates_queued_and_the_store_passes_make_its_row_current(
    vault, capsys, selector,
):
    from test_vault_store_readers import restrict_external

    from evermatter.governance import scope_sets
    from evermatter.vault_store import rederive, scope_pass, sensitivity_lineage

    _classed_video_with_a_frame(vault)
    if selector:
        restrict_external(vault, selector)
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    # The migration stripped the parent's block, so the frame's row is owed again.
    assert {VIDEO_PAGE, FRAME} <= _queued_scope_rows(vault)

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        held, retry = CollectionWriter(vault, handle), scope_pass.Retry()
        for _ in range(100):
            outcomes = (sensitivity_lineage.settle(vault, held), scope_pass.settle(vault, held, retry))
            if rederive.ADVANCED not in outcomes:
                break
    assert _queued_scope_rows(vault) == set()
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        epoch = scope_sets.current_basis(vault).epoch
        assert set(scope_sets.current_rows(store, epoch, [VIDEO_PAGE, FRAME])) == {VIDEO_PAGE, FRAME}


@pytest.mark.parametrize(("tamper", "page", "difference"), [
    ("INSERT INTO scope_set_queue(path) VALUES (?)", BETA, "scope_set_queue: 1 row(s)"),
    ("DELETE FROM scope_set_queue WHERE path = ?", FRAME, "scope_set_queue: 1 row(s)"),
    # A changed row differs from both sides of the comparison.
    ("UPDATE page_scope_set SET sha256 = '0' WHERE path = ?", BETA, "page_scope_set: 2 row(s)"),
], ids=["wrong-queue-entry", "missing-queue-entry", "wrong-scope-row"])
def test_the_migration_proof_still_refuses_a_staged_queue_or_scope_row_that_the_files_do_not_derive(
    vault, capsys, monkeypatch, tamper, page, difference,
):
    _classed_video_with_a_frame(vault)
    build_indexes(vault)
    proof = migrate.verify_staged

    def tampered(conn, expected, work):
        assert conn.execute(tamper, (page,)).rowcount == 1
        return proof(conn, expected, work)

    monkeypatch.setattr(migrate, "verify_staged", tampered)
    capsys.readouterr()
    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_VERIFICATION_FAILED" in refusal
    assert f"nothing was installed. {difference} differ, e.g. {page}" in refusal
    assert not mode.store_mode_active(vault)


def test_fresh_migration_refuses_a_marker_free_projection_with_a_portable_relationship(vault, capsys):
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import commands
    from evermatter.governance.principal import request_scope

    source = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    target = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    locator = f"{BETA}#lamp"
    damaged = source + (
        "\n### Stored relationships\n- Outgoing supports for tide: 1\n"
        f"- tide · supports to {locator}\n"
    ).encode()
    path = vault / ALPHA
    path.write_bytes(damaged)
    (vault / BETA).write_bytes(target)
    page_target = "Knowledge Base/Notes/Desk.md"
    desk = vault / page_target
    desk_body = b"# Desk\n\nA page-only target.\n"
    desk.write_bytes(desk_body)
    alpha = relationships.UnitIdentity("tide-id", ALPHA, "tide")
    beta = relationships.UnitIdentity("lamp-id", BETA, "lamp")
    edge = relationships.Relationship("edge-id", alpha.id, "supports", beta.id)
    page_edge = relationships.Relationship("page-edge", alpha.id, "supports", target_page_path=page_target)
    artifact = vault / relationship_files.path_for(ALPHA)
    portable = b"".join(relationship_files.lines(
        ALPHA, 1, (alpha,), (
            relationships.BoundRelationship(edge, alpha, beta),
            relationships.BoundRelationship(page_edge, alpha, None),
        ),
        canonical_sha256=hashlib.sha256(source).hexdigest(),
    ))
    artifact.write_bytes(portable)
    build_indexes(vault)

    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert "RELATIONS_BLOCK_DAMAGED" in refusal
    assert ALPHA in refusal and "restore the exact page" in refusal
    assert not mode.store_mode_active(vault)
    assert path.read_bytes() == damaged
    assert artifact.read_bytes() == portable

    authored = source + b"\n- Notes \xc2\xb7 refer to section two\n"
    path.write_bytes(authored)
    bare_incoming = desk_body + f"\n{ALPHA}#tide\n".encode()
    desk.write_bytes(bare_incoming)
    build_indexes(vault)
    assert migrate_apply(vault) == 1
    refusal = capsys.readouterr().err
    assert page_target in refusal and "Use inline code" in refusal
    assert not mode.store_mode_active(vault)
    assert desk.read_bytes() == bare_incoming
    assert not (vault / relationship_files.path_for(page_target)).exists()

    desk.write_bytes(desk_body)
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    restrict_external(vault, 'paths: ["Notes/Beta.md"]')
    with request_scope(EXTERNAL):
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands.op_read_memory(vault, path=BETA)
        released = commands.op_read_memory(vault, path=ALPHA)
    assert released["body"].encode() == authored
    assert locator not in released["body"]


def test_a_rollback_and_remigration_preserve_relationship_ids_and_an_unresolved_target(
    vault, tmp_path, capsys, monkeypatch, coordinator_url,  # noqa: F811
):
    source = (vault / ALPHA).read_bytes() + f"\n- [rule] Check the tide. ^tide\n\n{BETA}#lamp\n".encode()
    target = (vault / BETA).read_bytes() + b"\n- [rule] Light the lamp. ^lamp\n"
    page_target = "Knowledge Base/Notes/Desk.md"
    page_body = f"# Desk\n\nThe daily log goes here.\n\n{ALPHA}#tide\n".encode()
    replaced_target = "Knowledge Base/Notes/Spare Desk.md"
    old_id = "04e56772-21a9-44ff-b0df-0a51ed0e166b"
    new_id = "e8f840b6-3cf8-44cf-ab95-12d05683a194"
    replaced_body = f"---\nexomem_id: {new_id}\n---\n# Spare Desk\n\n{ALPHA}#tide\n".encode()
    reference = "Reference/Manual.md"
    reference_body = b"# Manual\n\n- [rule] Verify the reading. ^reading\n"
    (vault / ALPHA).write_bytes(source)
    (vault / BETA).write_bytes(target)
    (vault / page_target).write_bytes(page_body)
    (vault / replaced_target).write_bytes(replaced_body.replace(new_id.encode(), old_id.encode()))
    (vault / reference).parent.mkdir()
    (vault / reference).write_bytes(reference_body)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Connect two observations.",
            relationship_change=relationships.Change(
                actor="owner",
                identities=(
                    relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                    relationships.UnitIdentity("lamp-id", BETA, "lamp"),
                    relationships.UnitIdentity("reference-id", reference, "reading"),
                ),
                added=(
                    relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),
                    relationships.Relationship(
                        "orphan-page-link", "tide-id", "supports",
                        target_page_path=replaced_target, target_page_ref=f"exomem://memory/{old_id}",
                    ),
                    relationships.Relationship("page-link", "tide-id", "supports", target_page_path=page_target),
                    relationships.Relationship("reference-link", "tide-id", "supports", "reference-id"),
                ),
            ),
        ))
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Replace the desk page with a different identity.",
            puts=(write.PagePut(replaced_target, replaced_body),),
        ))
    if previous := os.environ.get("EVERMATTER_TEST_PREVIOUS_SCHEMA_PYTHON"):
        _previous_release_refuses_relationships(previous, vault, tmp_path)
    export = tmp_path / "export-relations"
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    assert (vault / ALPHA).read_bytes() == source
    assert (vault / BETA).read_bytes() == target
    assert (vault / page_target).read_bytes() == page_body
    assert (vault / replaced_target).read_bytes() == replaced_body
    assert (vault / reference).read_bytes() == reference_body
    assert not (vault / relationship_files.path_for(reference)).exists()
    assert json.loads((export / "reference-unit-ids.jsonl").read_text()) == {
        "id": "reference-id", "parent_path": reference, "anchor": "reading", "parent_ref": None,
    }
    artifact = relationship_files.path_for(ALPHA)
    with (vault / artifact).open("rb") as encoded:
        recovered = relationship_files.parse(encoded)
    assert {edge.id for edge in recovered.relationships} == {
        "link-id", "orphan-page-link", "page-link", "reference-link",
    }
    assert recovered.canonical_sha256 == hashlib.sha256(source).hexdigest()
    assert (export / "relationships" / artifact).read_bytes() == (vault / artifact).read_bytes()
    page_artifact = relationship_files.path_for(page_target)
    with (vault / page_artifact).open("rb") as encoded:
        received_page = relationship_files.parse(encoded)
    assert received_page.source == page_target
    assert received_page.canonical_sha256 == hashlib.sha256(page_body).hexdigest()
    assert received_page.units == () and received_page.relationships == ()
    assert (export / "relationships" / page_artifact).read_bytes() == (vault / page_artifact).read_bytes()
    with (vault / relationship_files.path_for(replaced_target)).open("rb") as encoded:
        assert relationship_files.parse(encoded).canonical_sha256 == hashlib.sha256(replaced_body).hexdigest()
    history = [json.loads(line) for line in (export / "relationship-history.jsonl").read_bytes().splitlines()]
    assert [(row["relationship_id"], row["action"]) for row in history] == [
        ("link-id", "add"), ("orphan-page-link", "add"), ("page-link", "add"), ("reference-link", "add"),
    ]
    fresh = tmp_path / "restored" / "vault"
    shutil.copytree(vault, fresh, ignore=shutil.ignore_patterns("_Collections"))
    (fresh / BETA).write_bytes(target.replace(b" ^lamp", b""))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(fresh.parent / "state"))
    for name, value in _lease_environment(fresh.parent, coordinator_url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", "restored-store-mode")
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, OPERATOR_SECRET)
        assert cli._collections_main(["migrate", "--vault", str(fresh), "--apply"]) == 0, capsys.readouterr().err
    build_indexes(fresh)
    restored_relations = fresh / artifact
    valid = restored_relations.read_bytes()
    unregistered = valid.replace(b'"supports"', b'"unregistered-example-relation"')
    assert valid != unregistered
    restored_relations.write_bytes(unregistered)
    assert migrate_apply(fresh) == 1
    refusal = capsys.readouterr().err
    assert "INVALID_RELATIONS_FILE" in refusal
    assert artifact in refusal and "unregistered-example-relation" in refusal
    assert not mode.store_mode_active(fresh)
    assert restored_relations.read_bytes() == unregistered
    restored_relations.write_bytes(valid)
    edited = page_body + b"\nCheck the notebook tomorrow.\n"
    edited_page = fresh / page_target
    edited_page.write_bytes(edited)
    build_indexes(fresh)
    assert migrate_apply(fresh) == 1
    refusal = capsys.readouterr().err
    assert "RELATIONS_BLOCK_DAMAGED" in refusal and page_target in refusal
    assert "restore the exact page" in refusal and "reapply the edit" in refusal
    assert "If no verified copy exists, use inline code" in refusal
    assert not mode.store_mode_active(fresh)
    assert edited_page.read_bytes() == edited
    assert (fresh / ALPHA).read_bytes() == source
    assert restored_relations.read_bytes() == valid
    edited_page.write_bytes(page_body)
    build_indexes(fresh)
    orphan_path = "Knowledge Base/Notes/Absent Source.md"
    orphan = relationships.UnitIdentity("orphan-id", orphan_path, "lost")
    orphan_edge = relationships.Relationship("lost-link", orphan.id, "unknown-private-type", "lamp-id")
    lamp = next(unit for unit in recovered.target_units if unit.id == "lamp-id")
    orphan_file = fresh / relationship_files.path_for(orphan_path)
    orphan_file.write_bytes(b"".join(relationship_files.lines(
        orphan_path, recovered.revision, (orphan,),
        (relationships.BoundRelationship(orphan_edge, orphan, lamp),),
    )))
    assert migrate_apply(fresh) == 0, capsys.readouterr().err
    with connection.open_writer(connection.store_path(fresh), lease_check=lambda: True) as handle:
        writer = CollectionWriter(fresh, handle)
        derivation.drain(fresh, writer)
        assert not projector.Projector(fresh, run=lambda work: work(writer)).run_pass().deferred
    projected = (fresh / page_target).read_bytes()
    assert b"Incoming supports for page: 1" in projected
    assert relationship_files.strip_block(projected) == page_body
    assert (fresh / replaced_target).read_bytes() == replaced_body
    with closing(connection.open_reader(connection.store_path(fresh), governed=False)) as store:
        assert store.execute(
            "SELECT id,source_unit_id,target_unit_id FROM store_relationships ORDER BY id",
        ).fetchall() == [
            ("link-id", "tide-id", "lamp-id"),
            ("lost-link", "orphan-id", "lamp-id"),
            ("orphan-page-link", "tide-id", None),
            ("page-link", "tide-id", None),
            ("reference-link", "tide-id", "reference-id"),
        ]
        assert store.execute(
            "SELECT parent_path,anchor FROM store_unit_ids WHERE id='lamp-id'",
        ).fetchone() == (BETA, "lamp")
    from evermatter import audit

    with library_scope():
        report = audit.audit(fresh, categories=[audit.RELATIONSHIP_ORPHAN])
    assert {(entry.path, entry.meta.get("anchor")) for entry in report.findings} == {
        (BETA, "lamp"), (orphan_path, "lost"), (replaced_target, None),
    }


def _previous_release_refuses_relationships(previous, vault, tmp_path):
    env = os.environ | {OPERATOR: OPERATOR_SECRET}
    launch = subprocess.run(
        [previous, "-I", "-c", "from pathlib import Path\nimport sys\n"
         # Release boundary: the published release it runs has no evermatter package; the D5 removal review flips it.
         "from exomem import state_migration\n"
         "root = Path(sys.argv[1])\n"
         "assert sys.argv[2] in state_migration.unrecognized_compatibility_ids(root)\n"
         "state_migration.require_vault_state_ready(root)", str(vault), schema.compatibility_ids()[-1]],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    # This predecessor refuses an unknown optional format while validating the manifest.
    assert launch.returncode and "StateMigrationManifestError" in launch.stderr, launch.stderr
    refused = tmp_path / "older-rollback"
    rollback = subprocess.run(
        # Release boundary: the published release it runs has no evermatter package; the D5 removal review flips it.
        [previous, "-I", "-m", "exomem", "store-mode", "rollback", "--apply", "--export-to", str(refused),
         "--why", "compatibility drill", "--vault", str(vault)],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert rollback.returncode and "STATE_MIGRATION_MANIFEST_INVALID" in rollback.stderr, rollback.stderr
    assert not refused.exists() and mode.store_mode_active(vault)


def test_rollback_rewrites_writable_alias_links_and_remigration_restores_identity(vault, tmp_path, capsys):
    from evermatter import audit, context_refs
    from evermatter.vault_store import alias_portability, unit_anchors

    destination = "Knowledge Base/Notes/Compass.md"
    protected = "Knowledge Base/Notes/Guide.md"
    captured = "Knowledge Base/Sources/Log.md"
    authored = b"# Receipt\n\n![[Beta#^old|route rule]]\n"
    writable = authored + b"\n[[Compass#^previous|older name]]\n"
    (vault / ALPHA).write_bytes(writable)
    (vault / captured).parent.mkdir(parents=True, exist_ok=True)
    (vault / captured).write_bytes(authored)
    (vault / protected).write_bytes(authored)
    (vault / BETA).write_bytes(b"# Beta\n\n- [rule] Keep the compass dry. ^old\n")
    (vault / destination).write_bytes(b"# Compass\n\nTools and supplies.\n")
    (vault / "Knowledge Base/_access.yaml").write_text("readonly:\n  - Notes/Guide.md\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    old = relationships.UnitIdentity("portable-compass", BETA, "old")
    current = relationships.UnitIdentity(old.id, destination, "current")
    reference = context_refs.vault_ref(BETA) + "#old"
    previous_name = context_refs.vault_ref(destination) + "#previous"
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Give the compass rule an identity.",
            relationship_change=relationships.Change(actor="owner", identities=(old,)),
        ))
        revisions = dict(writer.connection.execute("SELECT path, revision FROM store_pages"))
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Move the compass rule.", puts=(
                write.PagePut(BETA, b"# Beta\n\nNavigation.\n"),
                write.PagePut(destination, b"# Compass\n\n- [rule] Keep the compass dry. ^current\n"),
            ), expect={path: write.Expect(revision=revisions[path]) for path in (BETA, destination)},
            anchor_landings=(
                unit_anchors.AnchorLanding(reference, current, require_projected=False, previous=old),
                unit_anchors.AnchorLanding(previous_name, current, require_projected=False),
            ),
        ))
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "Import the reused block name.",
            puts=(write.PagePut(BETA, b"# Beta\n\n- [rule] Check before loading. ^old\n"),),
        ))
    assert rollback_apply(vault, tmp_path / "refused-aliases") == 1
    assert "VAULT_STORE_ALIASED_REFERRERS" in capsys.readouterr().err
    assert mode.store_mode_active(vault) and (vault / ALPHA).read_bytes() == writable

    exported = tmp_path / "alias-export"
    assert rollback_apply(vault, exported, "--export-aliased") == 0, capsys.readouterr().err
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["aliased_pages_rewritten"] == 1
    assert receipt["export"]["unrewritten_unit_aliases"] == 2
    assert b"Compass#^current|route rule" in (vault / ALPHA).read_bytes()
    assert b"Compass#^current|older name" in (vault / ALPHA).read_bytes()
    assert (vault / protected).read_bytes() == authored
    assert (vault / captured).read_bytes() == authored
    records = (exported / alias_portability.UNREWRITTEN_NAME).read_text().splitlines()
    assert {json.loads(line)["path"] for line in records} == {protected, captured}
    aliases = exported / alias_portability.EXPORT_NAME
    assert store_mode(vault, "migrate", "--apply", "--why", "Restore the exported aliases.",
                      "--aliases-from", str(aliases)) == 0, capsys.readouterr().err
    assert unit_anchors.lookup(vault, reference) == current
    assert epistemic_graph.EpistemicGraphIndex(vault).unit_links(protected).links[0][1].target_path == destination
    [review] = audit._unit_referrer_findings(vault, owner=True)
    assert set(review.paths) == {protected, captured}
    assert review.meta["referrer_kind"] == "alias-conflict"


def test_rollback_rewrites_a_plain_alias_link_when_the_matching_embed_needs_repair(vault, tmp_path, capsys):
    from evermatter import context_refs
    from evermatter.vault_store import alias_portability, unit_anchors

    destination = "Knowledge Base/Notes/Compass.md"
    authored = b"# Alpha\n\nSee [[Beta#^old]].\n\n![[Beta#^old]]\n"
    (vault / ALPHA).write_bytes(authored)
    (vault / BETA).write_bytes(b"# Beta\n\n- [rule] Keep the compass dry. ^old\n")
    (vault / destination).write_bytes(b"# Compass\n\nTools and supplies.\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    capsys.readouterr()
    identity = relationships.UnitIdentity("portable-compass", destination, "compass-rule")
    reference = context_refs.vault_ref(BETA) + "#old"
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        revisions = dict(writer.connection.execute("SELECT path, revision FROM store_pages"))
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Move the compass rule to its own page.", puts=(
                write.PagePut(BETA, b"# Beta\n\nNavigation.\n"),
                write.PagePut(destination, b"# Compass\n\n## Claim\n- id: compass-rule\n- category: rule\n\n"
                              b"Keep the compass dry. ^dry\n\nStore it with navigation tools. ^tools\n"),
            ), expect={path: write.Expect(revision=revisions[path]) for path in (BETA, destination)},
            anchor_landings=(unit_anchors.AnchorLanding(reference, identity, require_projected=False),),
        ))

    exported = tmp_path / "alias-export"
    assert rollback_apply(vault, exported, "--export-aliased") == 0, capsys.readouterr().err
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["aliased_pages_rewritten"] == 1
    assert (vault / ALPHA).read_bytes() == authored.replace(
        b"See [[Beta#^old]]", b"See [[Knowledge Base/Notes/Compass#^compass-rule]]",
    )
    [remaining] = (exported / alias_portability.UNREWRITTEN_NAME).read_text().splitlines()
    assert json.loads(remaining) == {"path": ALPHA, "target": "Beta#^old", "reason": "no writable block name"}


def test_a_rollback_export_names_the_page_that_a_moved_page_came_from(vault, tmp_path, capsys):
    """An export that drops the source of a move cannot say where a page came from."""
    assert migrate_apply(vault) == 0
    moved = "Knowledge Base/Notes/Moved.md"
    (vault / ALPHA).rename(vault / moved)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        write.commit(
            CollectionWriter(vault, handle),
            write.StoreChange(
                write.Origin.GOVERNED, "test", moves=(write.PageMove(ALPHA, moved, on_disk=True),)
            ),
        )
    assert rollback_apply(vault, tmp_path / "export") == 0
    receipt = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert receipt["migration_loss"] == (
        "A fresh migration of this export starts a new audit trail and carries no held corrections."
    )
    audit = [
        json.loads(line) for line in (tmp_path / "export/audit.jsonl").read_text().splitlines()
    ]
    trail = {(entry["path"], entry["from_path"]) for entry in audit if entry["operation"] == "move"}
    assert trail == {(ALPHA, None), (moved, ALPHA)}


def test_a_person_edit_made_after_the_migration_blocks_the_rollback_until_it_is_exported(
    vault, capsys, tmp_path
):
    """A rollback that overwrites a person's edit that no importer took in, or one that exports nothing."""
    assert migrate_apply(vault) == 0
    stored = (vault / ALPHA).read_bytes()
    edited = stored + b"\nWritten in an editor after the migration.\n"
    (vault / ALPHA).write_bytes(edited)
    capsys.readouterr()
    assert rollback_apply(vault, tmp_path / "refused") == 1
    error = capsys.readouterr().err
    assert "VAULT_STORE_HELD_ITEMS" in error and ALPHA in error
    assert not (tmp_path / "refused").exists()
    assert mode.store_mode_active(vault)
    assert (vault / ALPHA).read_bytes() == edited
    assert rollback_apply(vault, tmp_path / "export", "--export-held") == 0
    assert (tmp_path / "export/held" / ALPHA).read_bytes() == edited
    assert (vault / ALPHA).read_bytes() == stored
    assert not mode.store_mode_active(vault)


def test_rollback_exports_an_unrecorded_relations_file_and_refuses_a_later_save(
    vault, capsys, tmp_path, monkeypatch,
):
    from evermatter.vault_store import projection

    assert migrate_apply(vault) == 0
    queue_change(vault, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("canonical-id", ALPHA, "tide"),),
        added=(relationships.Relationship("canonical-edge", "canonical-id", "supports", target_page_path=BETA),),
    ))
    queue_change(vault, deletes=(write.PageDelete(ALPHA),))
    artifact = relationship_files.path_for(ALPHA)
    file = vault / artifact
    outside = b"".join(relationship_files.lines(
        ALPHA, 1, (relationships.UnitIdentity("outside-id", ALPHA, "tide"),), (),
    ))
    file.write_bytes(outside)
    with closing(connection.open_reader(connection.store_path(vault))) as reader:
        assert reader.execute("SELECT 1 FROM store_manifest WHERE path = ?", (artifact,)).fetchone() is None
    capsys.readouterr()
    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["needs_export_held"]
    assert file.read_bytes() == outside

    refused = tmp_path / "refused"
    assert rollback_apply(vault, refused) == 1
    assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
    assert mode.store_mode_active(vault) and not refused.exists()
    assert file.read_bytes() == outside

    racing = tmp_path / "racing"
    later = outside.replace(b"outside-id", b"later-id")
    original_write = projection.write_file

    def save_after_the_export(target_root, rel, body, *, durable):
        result = original_write(target_root, rel, body, durable=durable)
        if target_root == racing / "relationships" and rel == artifact:
            summary = json.loads((racing / "export.json").read_bytes())
            assert artifact in summary["held_edits"]
            file.write_bytes(later)
        return result

    with monkeypatch.context() as editor:
        editor.setattr(projection, "write_file", save_after_the_export)
        assert rollback_apply(vault, racing, "--export-held") == 1
    assert "VAULT_STORE_RELATIONS_CHANGED" in capsys.readouterr().err
    assert mode.store_mode_active(vault)
    assert file.read_bytes() == later
    assert (racing / "held" / artifact).read_bytes() == outside

    accepted = tmp_path / "accepted"
    assert rollback_apply(vault, accepted, "--export-held") == 0, capsys.readouterr().err
    assert (accepted / "held" / artifact).read_bytes() == later
    custody_path = json.loads((accepted / "export.json").read_bytes())["relations_custody"][artifact]
    assert (vault / custody_path).read_bytes() == later
    with file.open("rb") as encoded:
        restored = relationship_files.parse(encoded)
    assert [unit.id for unit in restored.units] == ["canonical-id"]
    assert [edge.id for edge in restored.relationships] == ["canonical-edge"]
    assert not mode.store_mode_active(vault)


@pytest.mark.parametrize("observe", [False, True], ids=["disk-only", "importer-held"])
def test_rollback_exports_unadmitted_relations_without_restoring_them(
    vault, capsys, tmp_path, monkeypatch, coordinator_url, observe,  # noqa: F811
):
    from evermatter.vault_store import importer

    source_path = ALPHA
    if not observe:
        folders = [f"depth-{level}-{'x' * 38}" for level in range(6)]
        source_path = "/".join(("Knowledge Base", *folders, "Deep.md"))
        page = vault / source_path
        page.parent.mkdir(parents=True)
        page.write_bytes(b"# Deep\n\n- [rule] Check the tide. ^tide\n")
        build_indexes(vault)
    assert migrate_apply(vault) == 0
    artifact = relationship_files.path_for(source_path)
    source = relationships.UnitIdentity("outside-id", source_path, "tide")
    edge = relationships.Relationship("outside-edge", source.id, "supports", target_page_path=BETA)
    outside = b"".join(relationship_files.lines(
        source_path, 1, (source,), (relationships.BoundRelationship(edge, source, None),),
    ))
    file = vault / artifact
    file.write_bytes(outside)
    if observe:
        with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            writer = CollectionWriter(vault, handle)
            report = importer.Importer(vault, run=lambda work: work(writer)).import_paths([artifact])
        assert report.held == [artifact]
    on_disk = outside.replace(b"outside-edge", b"later-edge") if observe else outside
    file.write_bytes(on_disk)
    capsys.readouterr()
    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    dry_run = printed(capsys)
    assert dry_run["needs_export_held"] and artifact in dry_run["edited_on_disk"]["first"]

    refused = tmp_path / "refused"
    assert rollback_apply(vault, refused) == 1
    assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
    assert mode.store_mode_active(vault) and not refused.exists()
    assert file.read_bytes() == on_disk

    if observe and os.name == "posix":
        from evermatter import _held_fs_posix

        racing = tmp_path / "racing"
        latest = outside.replace(b"outside-edge", b"racing-edge")
        rename = _held_fs_posix._rename_noreplace

        def save_during_custody(old, new, *, src_dir_fd, dst_dir_fd):
            if old == file.name and new.endswith(".held"):
                edited = file.with_name("editor-save")
                edited.write_bytes(latest)
                os.replace(edited, file)
            return rename(old, new, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        with monkeypatch.context() as editor:
            editor.setattr(_held_fs_posix, "_rename_noreplace", save_during_custody)
            assert rollback_apply(vault, racing, "--export-held") == 1
        (journal,) = (racing / "relation-projections").glob("*.json")
        custody_path = json.loads(journal.read_bytes())["custody"]
        error = capsys.readouterr().err
        assert "VAULT_STORE_RELATIONS_CHANGED" in error and custody_path in error
        assert mode.store_mode_active(vault)
        assert (racing / "held" / artifact).read_bytes() == outside
        assert (racing / "on-disk" / artifact).read_bytes() == on_disk
        assert (vault / custody_path).read_bytes() == latest
        file.write_bytes(on_disk)

    exported = tmp_path / "export"
    assert rollback_apply(vault, exported, "--export-held") == 0, capsys.readouterr().err
    assert (exported / "held" / artifact).read_bytes() == outside
    if observe:
        assert (exported / "on-disk" / artifact).read_bytes() == on_disk
    custody_path = json.loads((exported / "export.json").read_bytes())["relations_custody"][artifact]
    assert (vault / custody_path).read_bytes() == on_disk
    assert (vault / custody_path).parent == file.parent
    assert not file.exists()

    fresh = tmp_path / "restored" / "vault"
    shutil.copytree(vault, fresh, ignore=shutil.ignore_patterns("_Collections"))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(fresh.parent / "state"))
    for name, value in _lease_environment(fresh.parent, coordinator_url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", "restored-store-mode")
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, OPERATOR_SECRET)
        assert cli._collections_main(["migrate", "--vault", str(fresh), "--apply"]) == 0, capsys.readouterr().err
    build_indexes(fresh)
    assert migrate_apply(fresh) == 0, capsys.readouterr().err
    with closing(connection.open_reader(connection.store_path(fresh), governed=False)) as reader:
        assert table_rows(reader, "store_unit_ids") == []
        assert table_rows(reader, "store_relationships") == []
        assert reader.execute("SELECT 1 FROM store_manifest WHERE path = ?", (custody_path,)).fetchone() is None


@pytest.mark.parametrize("fault", ["interrupted-install", pytest.param(
    "late-save", marks=pytest.mark.skipif(os.name != "posix", reason="POSIX rename syscall race"),
)])
def test_rollback_drains_queued_relationships_with_recoverable_custody(vault, capsys, tmp_path, monkeypatch, fault):
    source = (vault / ALPHA).read_bytes() + b"\n- [rule] Check the tide. ^tide\n"
    (vault / ALPHA).write_bytes(source)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    queue_change(vault, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("canonical-id", ALPHA, "tide"),),
        added=(relationships.Relationship("canonical-edge", "canonical-id", "supports", target_page_path=BETA),),
    ))
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        assert not projector.Projector(vault, run=lambda work: work(writer)).run_pass().deferred
    artifact = relationship_files.path_for(ALPHA)
    file = vault / artifact
    old = file.read_bytes()
    new_body = source + b"\nCollect another reading.\n"
    queue_writes(vault, (ALPHA, new_body))
    capsys.readouterr()

    interrupted = tmp_path / "interrupted"
    late = old.replace(b"canonical-edge", b"late-edge")
    with monkeypatch.context() as injection:
        if fault == "interrupted-install":
            rename = projector._rename

            def block_install(filesystem, old_path, new_path, expected, check):
                if old_path.endswith(".stage.held") and new_path == artifact:
                    raise projector.Deferred("the staged rename was interrupted")
                return rename(filesystem, old_path, new_path, expected, check)

            injection.setattr(projector, "_rename", block_install)
        else:
            from evermatter import _held_fs_posix

            rename_noreplace = _held_fs_posix._rename_noreplace

            def save_at_capture(old_name, new_name, *, src_dir_fd, dst_dir_fd):
                if old_name == file.name and new_name.endswith(".prior.held"):
                    edited = file.with_name("editor-save")
                    edited.write_bytes(late)
                    os.replace(edited, file)
                return rename_noreplace(old_name, new_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

            injection.setattr(_held_fs_posix, "_rename_noreplace", save_at_capture)
        assert rollback_apply(vault, interrupted) == 1

    (journal,) = (interrupted / "relation-projections").glob("*.json")
    receipt = json.loads(journal.read_bytes())
    assert receipt["path"] == artifact
    prior = vault / receipt["custody"]
    staged = vault / receipt["stage"]
    error = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_CHANGED" in error and receipt["custody"] in error
    assert mode.store_mode_active(vault) and not file.exists()
    staged_bytes = staged.read_bytes()
    assert hashlib.sha256(staged_bytes).hexdigest() == receipt["intended_sha256"]
    assert prior.read_bytes() == (old if fault == "interrupted-install" else late)

    complete = tmp_path / "complete"
    if fault == "late-save":
        assert rollback_apply(vault, complete) == 1
        assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
        assert mode.store_mode_active(vault) and prior.read_bytes() == late and not file.exists()
    else:
        assert rollback_apply(vault, complete) == 0, capsys.readouterr().err
        assert not mode.store_mode_active(vault)
        assert prior.read_bytes() == old and not staged.exists()
        assert (complete / "relation-projections" / journal.name).read_bytes() == journal.read_bytes()
        assert (vault / ALPHA).read_bytes() == new_body
        final_export = json.loads((complete / "export.json").read_bytes())
        assert (vault / final_export["relations_custody"][artifact]).read_bytes() == staged_bytes
        with file.open("rb") as encoded:
            recovered = relationship_files.parse(encoded)
        assert recovered.canonical_sha256 == hashlib.sha256(new_body).hexdigest()
        assert [edge.id for edge in recovered.relationships] == ["canonical-edge"]


@pytest.mark.parametrize("recreated", [False, True], ids=["clean-resume", "editor-recreated"])
def test_rollback_retries_an_interrupted_final_export(vault, capsys, tmp_path, monkeypatch, recreated):
    assert migrate_apply(vault) == 0
    queue_change(vault, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("canonical-id", ALPHA, "tide"),),
        added=(relationships.Relationship("canonical-edge", "canonical-id", "supports", target_page_path=BETA),),
    ))
    queue_writes(vault, (GAMMA, b"# Gamma\n\nAn unrelated note.\n"))
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        assert not projector.Projector(vault, run=lambda work: work(writer)).run_pass().deferred
        assert table_rows(handle.connection, "store_projection_queue") == []
        assert table_rows(handle.connection, "store_held") == []

    alpha = relationship_files.path_for(ALPHA)
    beta = relationship_files.path_for(BETA)
    first = (vault / alpha).read_bytes()
    previous = (vault / beta).read_bytes()
    outside = previous.replace(b'"revision":', b'"revision": ')
    assert outside != previous
    capsys.readouterr()
    interrupted = tmp_path / "interrupted-final"
    rename = projector._rename

    def interrupt_second_install(filesystem, old, new, expected, check):
        if old.endswith(".stage.held") and new == beta:
            if recreated:
                (vault / beta).write_bytes(outside)
            else:
                raise projector.Deferred("the final replacement was interrupted")
        return rename(filesystem, old, new, expected, check)

    with monkeypatch.context() as injection:
        injection.setattr(projector, "_rename", interrupt_second_install)
        assert rollback_apply(vault, interrupted) == 1
    entries = [json.loads(entry.read_bytes()) for entry in (interrupted / "relation-projections").glob("*.json")]
    receipts = {receipt["path"]: receipt for receipt in entries}
    assert set(receipts) == {alpha, beta} and all(receipt["phase"] == "export" for receipt in entries)
    prior = vault / receipts[beta]["custody"]
    staged = vault / receipts[beta]["stage"]
    intended_beta = staged.read_bytes()
    error = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_CHANGED" in error and receipts[beta]["custody"] in error
    assert mode.store_mode_active(vault)
    assert prior.read_bytes() == previous
    assert (vault / receipts[alpha]["custody"]).read_bytes() == first

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["needs_export_held"] is recreated
    complete = tmp_path / "complete-final"
    first_installed = (vault / alpha).read_bytes()
    assert first_installed != first
    if recreated:
        assert rollback_apply(vault, tmp_path / "needs-consent") == 1
        assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
        assert mode.store_mode_active(vault) and (vault / beta).read_bytes() == outside
        assert rollback_apply(vault, complete, "--export-held") == 0, capsys.readouterr().err
        newer = json.loads((complete / "export.json").read_bytes())["relations_custody"][beta]
        assert (vault / newer).read_bytes() == outside
        assert (complete / "held" / beta).read_bytes() == outside
    else:
        assert not (vault / beta).exists()
        assert rollback_apply(vault, complete) == 0, capsys.readouterr().err
    assert not mode.store_mode_active(vault)
    assert (vault / alpha).read_bytes() == first_installed
    assert (vault / beta).read_bytes() == intended_beta
    assert prior.read_bytes() == previous and not staged.exists()


def test_rollback_retries_after_installing_a_canonical_orphan_sidecar(vault, capsys, tmp_path, monkeypatch):
    from evermatter.vault_store import projection

    assert migrate_apply(vault) == 0
    queue_change(vault, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("canonical-id", ALPHA, "tide"),),
        added=(relationships.Relationship("canonical-edge", "canonical-id", "supports", target_page_path=BETA),),
    ))
    queue_change(vault, deletes=(write.PageDelete(ALPHA),))
    alpha = relationship_files.path_for(ALPHA)
    beta = relationship_files.path_for(BETA)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        assert not projector.Projector(vault, run=lambda work: work(writer)).run_pass().deferred
        assert table_rows(handle.connection, "store_projection_queue") == []
        assert table_rows(handle.connection, "store_held") == []
        assert not (vault / ALPHA).exists() and not (vault / alpha).exists()
        assert handle.connection.execute("SELECT 1 FROM store_manifest WHERE path = ?", (alpha,)).fetchone() is None

    interrupted = tmp_path / "interrupted-orphan"
    write_file = projection.write_file

    def interrupt_later_sidecar(root, rel, body, *, durable):
        if root == interrupted / "relationships" and rel == beta:
            assert (vault / alpha).read_bytes() == (interrupted / "relationships" / alpha).read_bytes()
            raise OSError("the next sidecar was interrupted")
        return write_file(root, rel, body, durable=durable)

    with monkeypatch.context() as injection:
        injection.setattr(projection, "write_file", interrupt_later_sidecar)
        assert rollback_apply(vault, interrupted) == 1
    assert mode.store_mode_active(vault)
    installed = (vault / alpha).read_bytes()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["needs_export_held"] is False
    complete = tmp_path / "complete-orphan"
    assert rollback_apply(vault, complete) == 0, capsys.readouterr().err
    assert not mode.store_mode_active(vault)
    assert (vault / alpha).read_bytes() == installed == (complete / "relationships" / alpha).read_bytes()


def test_rollback_refuses_a_sidecar_recreated_while_finishing_export(vault, capsys, tmp_path, monkeypatch):
    assert migrate_apply(vault) == 0
    queue_change(vault, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("canonical-id", ALPHA, "tide"),),
        added=(relationships.Relationship("canonical-edge", "canonical-id", "supports", target_page_path=BETA),),
    ))
    queue_writes(vault, (GAMMA, b"# Gamma\n\n- [rule] Make a record. ^reading\n"))
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        assert not projector.Projector(vault, run=lambda work: work(writer)).run_pass().deferred

    unexpected = relationship_files.path_for(GAMMA)
    file = vault / unexpected
    source = relationships.UnitIdentity("outside-id", GAMMA, "reading")
    edge = relationships.Relationship("outside-edge", source.id, "supports", target_page_path=BETA)
    outside = b"".join(relationship_files.lines(
        GAMMA, 1, (source,), (relationships.BoundRelationship(edge, source, None),),
    ))
    file.write_bytes(outside)
    late = outside.replace(b"outside-edge", b"later-edge")
    capsys.readouterr()

    export = tmp_path / "race-final-census"
    summary = export / "export.json"
    stream_sha256 = projector._stream_sha256
    recreated = False

    def recreate_during_final_hash(handle):
        nonlocal recreated
        if not recreated and summary.exists() and unexpected in json.loads(summary.read_bytes())["relations_custody"]:
            assert not file.exists()
            file.write_bytes(late)
            recreated = True
        return stream_sha256(handle)

    with monkeypatch.context() as editor:
        editor.setattr(projector, "_stream_sha256", recreate_during_final_hash)
        assert rollback_apply(vault, export, "--export-held") == 1
    assert recreated
    error = capsys.readouterr().err
    assert "VAULT_STORE_RELATIONS_CHANGED" in error and unexpected in error
    assert mode.store_mode_active(vault) and file.read_bytes() == late
    assert (export / "held" / unexpected).read_bytes() == outside
    caught = json.loads((export / "export.json").read_bytes())["relations_custody"][unexpected]
    assert (vault / caught).read_bytes() == outside


GAMMA = "Knowledge Base/Notes/Gamma.md"


def queue_change(root, **change):
    """Commit a change that no projector projects, as a service that stopped before its drain
    leaves it."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(
            CollectionWriter(root, handle),
            write.StoreChange(write.Origin.GOVERNED, "queued at a stop", **change),
        )


def queue_writes(root, *puts):
    queue_change(root, puts=tuple(write.PagePut(rel, body) for rel, body in puts))


def vacate_a_persons_edit(root):
    """A page that a person edits on disk and the store then deletes: the rollback's projection
    holds the file as the person's, at a path whose page the store no longer holds."""
    person = b"# Beta\n\nThe person's own words.\n"
    (root / BETA).write_bytes(person)
    queue_change(root, deletes=(write.PageDelete(BETA),))
    return person


def test_a_rollback_projects_what_is_queued_and_its_dry_run_changes_nothing(
    vault, capsys, tmp_path
):
    """A rollback that refuses while projections are queued, which no offline step drains, or a
    dry run that calls Evermatter's own earlier bytes a person's edit, or that writes a file."""
    assert migrate_apply(vault) == 0
    alpha, gamma = b"# Alpha\n\nThe store's newer Alpha.\n", b"# Gamma\n\nA new page.\n"
    queue_writes(vault, (ALPHA, alpha), (GAMMA, gamma))
    before = vault_bytes(vault)
    capsys.readouterr()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    preview = printed(capsys)
    assert preview["edited_on_disk"]["count"] == preview["deleted_on_disk"]["count"] == 0
    assert (preview["refusal"], preview["needs_export_held"]) == (None, False)
    assert preview["would_project"] == {"count": 2, "first": [ALPHA, GAMMA]}
    assert vault_bytes(vault) == before

    assert rollback_apply(vault, tmp_path / "export") == 0
    assert (vault / ALPHA).read_bytes() == alpha and (vault / GAMMA).read_bytes() == gamma
    assert not mode.store_mode_active(vault)


def test_a_persons_edit_at_a_queued_path_is_held_by_the_rollback_and_kept_in_its_export(
    vault, capsys, tmp_path
):
    """A rollback whose projection writes the store's bytes over a file a person edited after
    the last projection, before anyone exported it."""
    assert migrate_apply(vault) == 0
    store_beta, person_beta = b"# Beta\n\nThe store's Beta.\n", b"# Beta\n\nThe person's Beta.\n"
    queue_writes(vault, (BETA, store_beta))
    (vault / BETA).write_bytes(person_beta)
    capsys.readouterr()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["edited_on_disk"] == {"count": 1, "first": [BETA]}
    assert rollback_apply(vault, tmp_path / "refused") == 1
    assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
    assert (vault / BETA).read_bytes() == person_beta and mode.store_mode_active(vault)

    assert rollback_apply(vault, tmp_path / "export", "--export-held") == 0
    assert (tmp_path / "export/held" / BETA).read_bytes() == person_beta
    assert (vault / BETA).read_bytes() == store_beta


def test_a_rollback_moves_a_vacated_file_into_the_trash_with_every_write_to_it(
    vault, capsys, tmp_path
):
    """A rollback that removes a file whose page the store no longer holds, so a write that lands
    after its export's copy has no copy anywhere, or that leaves the file where file mode finds
    it."""
    assert migrate_apply(vault) == 0
    person = vacate_a_persons_edit(vault)

    with (vault / BETA).open("ab") as editor:  # an editor that holds the file open throughout
        outcome = rollback_apply(vault, tmp_path / "export", "--export-held")
        if os.name == "nt":
            # Python opens a file without FILE_SHARE_DELETE, so Windows refuses the rename while
            # the editor holds it: the rollback stops with VAULT_STORE_TRASH_REFUSED, in store mode.
            assert outcome == 1 and "VAULT_STORE_TRASH_REFUSED" in capsys.readouterr().err
            assert mode.store_mode_active(vault)
            return
        assert outcome == 0, capsys.readouterr().err
        editor.write(b"Saved after the export.\n")

    latest = person + b"Saved after the export.\n"
    kept = [path for path in vault.rglob("*.md") if path.read_bytes() == latest]
    assert kept, "the write after the export's copy is in no file"
    export = json.loads((tmp_path / "export/export.json").read_text(encoding="utf-8"))
    assert kept == [vault / export["absent_from_store"][BETA]]
    assert (tmp_path / "export/held" / BETA).read_bytes() == person
    assert not (vault / BETA).exists() and not mode.store_mode_active(vault)


def test_a_rollback_that_cannot_move_a_vacated_file_into_the_trash_stays_in_store_mode(
    vault, capsys, tmp_path
):
    """A rollback that leaves store mode while a file whose page the store no longer holds is
    still where file mode finds it, or that removes the file when it cannot move it."""
    assert migrate_apply(vault) == 0
    person = vacate_a_persons_edit(vault)
    trash = vault / "Knowledge Base/_trash"
    if trash.is_dir():
        trash.rmdir()
    trash.write_text("A file where the trash folder goes.\n", encoding="utf-8")
    capsys.readouterr()

    assert rollback_apply(vault, tmp_path / "export", "--export-held") == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_TRASH_REFUSED" in refusal and BETA in refusal
    assert mode.store_mode_active(vault) and (vault / BETA).read_bytes() == person


def test_a_rollback_and_its_dry_run_settle_a_vacated_folder_that_became_a_link(
    vault, capsys, tmp_path
):
    """A dry run that reads a queued folder intent as a file and fails, or a rollback whose
    clean-up refuses the link and stops before the projection that drops the folder's intent; or
    one that removes or empties the link's target."""
    assert migrate_apply(vault) == 0
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "kept.txt").write_text("outside the vault\n", encoding="utf-8")
    try:
        (vault / "Knowledge Base/Linked").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this process cannot create symlinks (Windows privilege)")
    gamma = b"# Gamma\n\nA new page.\n"
    queue_change(
        vault, puts=(write.PagePut(GAMMA, gamma),), vacated_folders=("Knowledge Base/Linked",)
    )
    capsys.readouterr()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["would_project"]["count"] == 2
    assert rollback_apply(vault, tmp_path / "export") == 0, capsys.readouterr().err

    assert (vault / GAMMA).read_bytes() == gamma and not mode.store_mode_active(vault)
    assert (vault / "Knowledge Base/Linked").is_symlink()
    assert (target / "kept.txt").read_text(encoding="utf-8") == "outside the vault\n"


def _rollback_and_die(environment, released, export):
    """`rollback --apply` in a fresh interpreter that the operating system kills between two of
    its projections: after a file is written and before its manifest row."""
    os.environ.clear()
    os.environ.update(environment)
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    capability.RELEASED = released
    from evermatter.vault_store import projector

    record = projector.Projector._record_projected
    recorded = []

    def die_on_the_second(self, *arguments):
        if recorded:
            kill_self()
        recorded.append(arguments)
        return record(self, *arguments)

    projector.Projector._record_projected = die_on_the_second
    with library_scope():
        cli._store_mode_main([
            "rollback", "--vault", environment["EVERMATTER_VAULT_PATH"], "--apply",
            "--export-to", export, "--why", "kill",
        ])
    os._exit(0)


def test_a_rollback_killed_while_it_projects_is_finished_by_the_next_run(vault, capsys, tmp_path):
    """A kill inside the rollback's projection that leaves a state the next run refuses or
    projects wrongly, so the vault stays in store mode with files behind the store."""
    assert migrate_apply(vault) == 0
    bodies = {rel: f"# {rel}\n\nQueued before the kill.\n".encode() for rel in (ALPHA, BETA, GAMMA)}
    queue_writes(vault, *bodies.items())
    child = multiprocessing.get_context("spawn").Process(
        target=_rollback_and_die,
        args=(
            {**os.environ, OPERATOR: OPERATOR_SECRET, "EVERMATTER_WRITER_LEASE_TTL": SHORT_LEASE_TTL},
            RELEASED,
            str(tmp_path / "killed"),
        ),
    )
    child.start()
    child.join(180)
    assert child.exitcode == KILLED
    assert mode.store_mode_active(vault)
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)
    capsys.readouterr()

    assert rollback_apply(vault, tmp_path / "export") == 0, capsys.readouterr().err
    assert {rel: (vault / rel).read_bytes() for rel in bodies} == bodies
    assert not mode.store_mode_active(vault)


def test_a_damaged_manifest_refuses_every_command_and_names_it_instead_of_reading_as_file_mode(
    vault, capsys
):
    """A command that treats a manifest it cannot read as "not in store mode" and goes on to migrate over it."""
    manifest = state_paths.vault_state_dir(vault) / state_migration.MANIFEST_NAME
    manifest.write_text("{not json")
    for command in (("status",), ("migrate", "--dry-run"), ("rollback", "--dry-run")):
        capsys.readouterr()
        assert store_mode(vault, *command, operator=False) == 1
        assert "STATE_MIGRATION_MANIFEST_INVALID" in capsys.readouterr().err


def test_an_offline_step_right_after_a_cli_write_command_starts_at_once(vault, capsys):
    """A one-shot CLI command that took the writer lease and exits without handing it back: the
    owner's next offline step refuses with a service that is not running, until the lease's TTL
    runs out."""
    import subprocess

    reconciled = subprocess.run(
        [sys.executable, "-m", "evermatter", "maintain", "--reconcile", "--json"],
        env=os.environ.copy(), capture_output=True, text=True, timeout=300,
    )
    assert reconciled.returncode == 0, reconciled.stdout[-2000:] + reconciled.stderr[-2000:]
    capsys.readouterr()
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    assert mode.store_mode_active(vault)


def test_a_migration_without_a_single_host_lease_refuses_before_it_takes_any_lease(
    vault, capsys, monkeypatch
):
    """A migration under lease settings for several machines refuses with the retired-topology code."""
    # Scoped: the fixture's teardown reads the lease settings, which refuse without the topology.
    with pytest.MonkeyPatch.context() as shell:
        shell.delenv("EVERMATTER_WRITER_LEASE_TOPOLOGY")
        assert migrate_apply(vault) == 1
    assert "WRITER_LEASE_MULTI_HOST_UNSUPPORTED" in capsys.readouterr().err
    assert not mode.store_mode_active(vault)


def test_a_vault_with_an_enrolled_governance_catalog_refuses_the_migration_and_stays_in_file_mode(
    vault, capsys, monkeypatch, tmp_path
):
    """A migration that moves an enrolled governance catalog into store mode, where nothing repairs a
    catalog publication that fails after a commit, or that changes a vault byte before it refuses."""
    now = int(time.time())
    active._write_workspace(vault, active._documents(ceiling=2))
    enrolled = active._migrate_with_projection_items(
        vault, items=((BETA, (vault / BETA).read_text(encoding="utf-8")),), now=now
    )
    active._configure_custody(
        monkeypatch,
        tmp_path / "custody",
        activation_epoch=1,
        activation_state_digest=enrolled.activation_state_digest,
        now=now,
    )
    before = vault_bytes(vault)

    assert migrate_apply(vault) == 1

    assert "VAULT_STORE_GOVERNANCE_CATALOG" in capsys.readouterr().err
    assert mode.state(vault) == mode.FILE_MODE
    assert vault_bytes(vault) == before


def _stored_page(root, rel, body, *, held=None):
    """Make the store hold ``body`` for ``rel`` and, when given, a held edit, as a projector and importer would leave them."""
    with closing(sqlite3.connect(connection.store_path(root))) as store, store:
        store.execute(
            "UPDATE store_pages SET body = ?, sha256 = ?, size = ? WHERE path = ?",
            (body, hashlib.sha256(body).hexdigest(), len(body), rel),
        )
        if held is not None:
            store.execute(
                "INSERT INTO store_held(path, kind, body, detected_at) "
                "VALUES (?, 'edit', ?, '2026-01-01T00:00:00Z')",
                (rel, held),
            )


def test_a_rollback_exports_each_version_it_overwrites_when_the_importer_already_held_the_edit(
    vault, capsys, tmp_path
):
    """A rollback that leaves a held page's file as the person wrote it, or loses the held body when the file
    has since changed again."""
    assert migrate_apply(vault) == 0
    held_where_written, held_then_changed = b"Held, and still on disk.\n", b"Held body.\n"
    store_alpha, store_beta = b"The store's Alpha.\n", b"The store's Beta.\n"
    _stored_page(vault, ALPHA, store_alpha, held=held_where_written)
    _stored_page(vault, BETA, store_beta, held=held_then_changed)
    (vault / ALPHA).write_bytes(held_where_written)
    (vault / BETA).write_bytes(b"A third version, written after the importer held the second.\n")
    on_disk_beta = (vault / BETA).read_bytes()
    capsys.readouterr()
    assert rollback_apply(vault, tmp_path / "refused") == 1
    assert "VAULT_STORE_HELD_ITEMS" in capsys.readouterr().err
    assert rollback_apply(vault, tmp_path / "export", "--export-held") == 0
    result = printed(capsys)
    assert (vault / ALPHA).read_bytes() == store_alpha
    assert (vault / BETA).read_bytes() == store_beta
    assert (tmp_path / "export/held" / ALPHA).read_bytes() == held_where_written
    assert (tmp_path / "export/held" / BETA).read_bytes() == held_then_changed
    assert (tmp_path / "export/on-disk" / BETA).read_bytes() == on_disk_beta
    assert not (tmp_path / "export/on-disk" / ALPHA).exists()
    assert result["sidecars"] == {"lexical": "current", "graph": "rebuilt", "references": "rebuilt"}


def test_a_page_with_a_non_text_frontmatter_key_migrates(vault, capsys):
    """A YAML key that is a number, which JSON cannot hold, must not stop the migration of a vault that holds it."""
    page = "Knowledge Base/Notes/Year.md"
    (vault / page).write_text("---\ntitle: Year\n2024: the year of the flood\n---\n# Year\n\nA year page.\n")
    build_indexes(vault)
    capsys.readouterr()
    assert migrate_apply(vault) == 0
    with closing(connection.open_reader(connection.store_path(vault))) as store:
        (frontmatter,) = store.execute(
            "SELECT frontmatter_json FROM store_pages WHERE path = ?", (page,)
        ).fetchone()
    assert json.loads(frontmatter) == {"2024": "the year of the flood", "title": "Year"}


def test_a_page_named_with_a_fullwidth_colon_migrates_reads_and_takes_a_safe_name_in_store_mode(vault, capsys):
    """An older release saved `Plan：notes.md`; the migration left the page out, so the store never served it.

    The migration counts each refused entry once, including a folder with multiple pages.
    """
    from evermatter import append_to_file, commands, move_file
    from evermatter.collection_store import preview

    page, safe = "Knowledge Base/Notes/Plan：notes.md", "Knowledge Base/Notes/Plan notes.md"
    body = (
        "---\ntitle: Plan：notes\ntype: note\nevermatter_id: 5f0c2a7e-3b1d-4c8e-9a6f-1d2e3c4b5a69\n---\n"
        "# Plan：notes\n\nThe quokka rollout waits for review.\n"
    )
    (vault / page).write_text(body, encoding="utf-8")
    (vault / "Knowledge Base/Notes/Ratio:draft.md").write_text("# Ratio\n\nA draft.\n", encoding="utf-8")
    refused = vault / "Knowledge Base/Notes/Drafts:old"
    refused.mkdir()
    for name in ("First", "Second"):
        (refused / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    build_indexes(vault)
    capsys.readouterr()

    assert migrate_apply(vault) == 0, capsys.readouterr().err
    assert printed(capsys)["skipped"].get("unsafe-name") == 2
    assert mode.store_mode_active(vault)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone() == (body.encode(),)
    read = commands.op_read_memory(vault, path=page)
    assert read["body"].startswith("# Plan：notes")
    listed = commands.op_list_directory(vault, path="Knowledge Base/Notes")
    assert "Plan：notes.md" in [entry["name"] for entry in listed["entries"]], listed
    # The store holds the page under its name as written, so a file move that no store commit routes is refused,
    # even to another name of the same kind, which the store does not hold.
    from evermatter import reserved_paths
    from evermatter.cli_ops import OpError
    from evermatter.vault_store import availability

    with pytest.raises(OpError) as unrouted:
        reserved_paths.move_generic_path(vault, page, "Knowledge Base/Notes/Plan：other.md", source_kind="file", physical=True)
    assert unrouted.value.code == availability.WRITER_UNROUTED
    assert not (vault / "Knowledge Base/Notes/Plan：other.md").exists()

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        token = preview._BOUND.set((vault.resolve(), CollectionWriter(vault, handle), False))
        try:
            # The store keeps the name as written, so an append lands where a file vault refuses it.
            append_to_file.append_to_file(vault, path=page, content="The review is booked for May.\n")
            with pytest.raises(move_file.MoveFileError, match=r"use Plan notes\.md"):
                move_file.move_file(vault, old_path=page, new_path="Knowledge Base/Plan：notes.md", update_wikilinks=False)
            moved = move_file.move_file(vault, old_path=page, new_path=page, update_wikilinks=False)
        finally:
            preview._BOUND.reset(token)
    assert (moved.old_path, moved.new_path) == (page, safe)
    after = commands.op_read_memory(vault, path=safe)
    assert after["body"].startswith(read["body"].rstrip("\n")) and after["ref"] == read["ref"]
    assert after["body"].rstrip("\n").endswith("The review is booked for May.")


def test_an_interrupted_rollback_shows_as_its_own_state_and_the_command_finishes_it(
    vault, capsys, tmp_path
):
    """A status or a dry run that calls a vault with a retained id plain file mode or an interrupted activation."""
    assert migrate_apply(vault) == 0
    with closing(sqlite3.connect(connection.store_path(vault))) as store, store:
        store.execute("UPDATE store_mode SET mode = 'file'")
    capsys.readouterr()
    assert store_mode(vault, "status", operator=False) == 0
    assert printed(capsys)["mode"] == "interrupted-rollback"
    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0
    assert printed(capsys)["interrupted_rollback"] is True
    assert rollback_apply(vault, tmp_path / "export") == 0
    capsys.readouterr()
    assert store_mode(vault, "status", operator=False) == 0
    assert printed(capsys)["mode"] == "file"


def test_a_blank_reason_and_a_vault_that_is_not_in_store_mode_refuse_before_any_credential_is_read(
    vault, capsys, tmp_path
):
    """A command that takes the lease, or reaches the store, before it checks what it was asked to do."""
    assert store_mode(vault, "migrate", "--apply", "--why", "  ") == 2
    assert "non-blank --why" in capsys.readouterr().err
    assert (
        store_mode(
            vault, "rollback", "--apply", "--export-to", str(tmp_path / "x"), "--why", "r", operator=False
        )
        == 1
    )
    assert "VAULT_STORE_NOT_ACTIVE" in capsys.readouterr().err


def test_a_migration_and_a_rollback_each_remove_the_staging_directory_that_a_killed_run_left(
    vault, tmp_path
):
    """A killed run's private copy of the vault, which stays in the state directory until something removes it."""
    state_dir = state_paths.vault_state_dir(vault)
    leftover = state_dir / f"{migrate.STAGING_PREFIX}killed"
    for command in (lambda: migrate_apply(vault), lambda: rollback_apply(vault, tmp_path / "export")):
        leftover.mkdir()
        (leftover / "staged.sqlite").write_bytes(b"half a database")
        assert command() == 0
        assert not leftover.exists()


def _leave_graph_repair_queued(root):
    """A cold-started service that saved a page and stopped before its startup proof cleared.

    The service queues the page's graph repair instead of publishing it, so the sidecar stays behind
    the files with the work owed. The service's gate dies with its process; the offline owner holds none.
    """
    epistemic_graph.require_startup_source_proof(root)
    page = (
        "---\ntitle: Gamma\ntype: note\nexomem_id: 01JGAMMA00000000000000000A\n---\n# Gamma\n\n"
        "A new page that links [[Alpha]].\n"
    )
    pages.batch_atomic_write([pages.PlannedWrite(root / GAMMA, page)], vault_root=root)
    epistemic_graph._admit_startup_source(root)  # the registry has no public release
    assert deferred_index.graph_queue_pending(root), "the save must leave graph repair queued"
    # `migrate` runs in a fresh process: no live recall projection and no resolver cache from the
    # rebuild that built this fixture. Drop them, or the catch-up borrows this process's warm state.
    freshness.invalidate(root)
    find.evict_resolver_caches(root)


def test_a_migration_catches_up_graph_work_that_a_stopped_service_left_queued(vault, capsys):
    """A migration that refuses on parity because the service stopped before it published a saved page's graph rows."""
    _leave_graph_repair_queued(vault)
    queued = deferred_index.graph_queue_age(vault)[0]
    capsys.readouterr()

    assert migrate_apply(vault) == 0, capsys.readouterr().err

    applied = printed(capsys)
    assert applied["status"] == "migrated"
    assert applied["graph_catch_up"]["receipts"] == queued
    assert applied["graph_catch_up"]["left"] == 0
    assert not deferred_index.graph_queue_pending(vault)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
        assert store.execute(
            "SELECT count(*) FROM graph_nodes WHERE node_key = ?", (f"file:{GAMMA}",)
        ).fetchone() == (1,)


def test_a_migration_dry_run_reports_queued_graph_work_and_leaves_it_queued(vault, capsys):
    """A dry run that stays silent about work that the apply will catch up, or that drains it itself."""
    _leave_graph_repair_queued(vault)
    queued = deferred_index.graph_queue_age(vault)[0]
    capsys.readouterr()

    assert store_mode(vault, "migrate", "--dry-run", operator=False) == 0

    report = printed(capsys)
    assert report["status"] == "dry-run"
    assert report["queued_graph_work"]["receipts"] == queued
    assert report["queued_graph_work"]["oldest_age_seconds"] >= 0
    assert "drains this queue" in report["queued_graph_work"]["apply"]
    assert deferred_index.graph_queue_age(vault)[0] == queued


@pytest.mark.parametrize(
    "drain", ["clears nothing", "raises", "outlasts the ceiling", "cannot start"]
)
def test_queued_graph_work_that_cannot_drain_still_migrates_and_says_where_it_stopped(
    vault, capsys, monkeypatch, drain
):
    """A migration that refuses, or reports a traceback, when its graph catch-up cannot converge."""
    _leave_graph_repair_queued(vault)
    if drain == "clears nothing":
        monkeypatch.setattr(index_sync, "drain_graph_work", lambda *args, **keywords: 0)
    elif drain == "raises":

        def failing(*args, **keywords):
            raise RuntimeError("the graph sidecar is busy")

        monkeypatch.setattr(index_sync, "drain_graph_work", failing)
    elif drain == "cannot start":

        def no_projection(*args, **keywords):
            raise RuntimeError("the recall projection cannot be published")

        monkeypatch.setattr(
            epistemic_graph.EpistemicGraphIndex, "publish_recall_projection", no_projection
        )
    else:
        monkeypatch.setattr(migrate, "CATCH_UP_SECONDS", 0)
    capsys.readouterr()

    assert migrate_apply(vault) == 0, capsys.readouterr().err

    applied = printed(capsys)
    assert applied["status"] == "migrated"
    assert applied["graph_catch_up"]["left"] > 0
    assert applied["graph_catch_up"]["stopped"] != "the queue drained"
    assert mode.store_mode_active(vault)


def test_a_store_migrated_before_the_change_journal_gets_it_at_its_next_derivation(vault, tmp_path):
    """A store that an older build migrated has no change journal, and until it has one every recall after
    a write reads the whole catalogue again. Its next derivation must create the journal with no owner pass,
    journal that derivation's own page, and record the journal so that a rollback leaves none of it behind.
    """
    journal = "SELECT name FROM sqlite_master WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'"
    assert migrate_apply(vault) == 0
    path = connection.store_path(vault)
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            # What an older build left: no journal objects, and none in the rollback record.
            names = {name: kind for name, kind in tx.execute(
                "SELECT name, type FROM sqlite_master WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'"
            )}
            for name in [name for name, kind in names.items() if kind == "trigger"] + [
                name for name, kind in names.items() if kind == "table"
            ]:
                tx.execute(f"DROP {names[name].upper()} {name}")
            tx.execute("DELETE FROM store_mode_objects WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'")
        assert len(names) > 2, "the migrated store must have held the journal for this check to mean anything"
        assert mode.status(vault)["owner_schema"] == "current"

        writer = CollectionWriter(vault, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(ALPHA, b"# Alpha\n\nThe tide gauge reads high.\n"),),
        ))
        derivation.drain(vault.resolve(), writer)

    assert mode.status(vault)["owner_schema"] == "current"
    with closing(connection.open_reader(path)) as reader:
        assert {name for (name,) in reader.execute(journal)} == set(names)
        assert lexstore.change_journal_complete(reader)
        assert (ALPHA,) in reader.execute("SELECT DISTINCT path FROM catalogue_changes").fetchall()
        recorded = {name for (name,) in reader.execute(
            "SELECT name FROM store_mode_objects WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'"
        )}
    assert recorded == set(names)

    assert rollback_apply(vault, tmp_path / "export") == 0
    with closing(connection.open_reader(path)) as reader:
        assert reader.execute(journal).fetchall() == []


def test_a_change_journal_that_cannot_be_created_leaves_the_derivation_going(vault, monkeypatch):
    """A missing journal only makes recall read every row, but a drain that failed with it would leave every
    later write underived. A creation that fails partway leaves no journal object and the page derived.
    """
    journal = "SELECT name FROM sqlite_master WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'"
    assert migrate_apply(vault) == 0
    path = connection.store_path(vault)
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            names = dict(tx.execute(journal.replace("SELECT name", "SELECT name, type")))
            for name in [name for name, kind in names.items() if kind == "trigger"] + [
                name for name, kind in names.items() if kind == "table"
            ]:
                tx.execute(f"DROP {names[name].upper()} {name}")
            tx.execute("DELETE FROM store_mode_objects WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\'")

        def fails_partway(conn):
            conn.execute(f"CREATE TABLE {lexstore.CHANGE_JOURNAL}(seq INTEGER PRIMARY KEY, path TEXT, stamp BLOB)")
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(lexstore, "create_change_journal", fails_partway)
        writer = CollectionWriter(vault, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(ALPHA, b"# Alpha\n\nThe tide gauge reads high.\n"),),
        ))
        derivation.drain(vault.resolve(), writer)

    assert mode.status(vault)["owner_schema"] == "current"
    with closing(connection.open_reader(path)) as reader:
        assert reader.execute(journal).fetchall() == []
        # The drain derived the page: a failed batch would leave its intent queued for a retry.
        assert reader.execute("SELECT count(*) FROM store_derivation_queue WHERE path = ?", (ALPHA,)).fetchone() == (0,)


def lexical_structure(root, rel):
    with sidecar(lexstore.lexical_path(root)) as lexical:
        (structure,) = lexical.execute("SELECT structure_json FROM pages WHERE path = ?", (rel,)).fetchone()
    return json.loads(structure)


def test_a_page_that_a_tool_wrote_in_file_mode_migrates_without_a_rebuild(vault, capsys):
    """The tool's incremental lexical row omits a field that the files' derivation records, so verification refuses
    a vault that nothing has changed since its own writes."""
    from evermatter import commands

    created = commands.op_remember(
        vault, title="Quokka census", status="draft",
        content="## Observations\n\n- [finding] The quokka population grew near [[Alpha]].\n",
        summary="A census finding for the test rig.",
    )["path"]
    stop_writer()  # the write took the lease as a service would; the owner's step needs it back
    assert type(lexical_structure(vault, created)["source_body_start"]) is int
    capsys.readouterr()
    assert migrate_apply(vault) == 0, capsys.readouterr().err




@pytest.mark.parametrize("rebuilt", [False, True], ids=["as-it-is", "after-a-rebuild"])
def test_a_row_that_an_earlier_release_wrote_without_its_body_offset_moves_with_the_vault(
    vault, capsys, monkeypatch, rebuilt
):
    """Defect: a move refused such a row until someone ran a repair, which nobody can do in a hosted cell."""
    from dataclasses import replace

    from evermatter import commands, semantic_index

    reused = semantic_index.from_semantic_page_state
    with monkeypatch.context() as earlier_release:
        # The earlier release's reused parse carried no body offset.
        earlier_release.setattr(
            semantic_index, "from_semantic_page_state",
            lambda *a, **kw: replace(reused(*a, **kw), source_body_start=None),
        )
        created = commands.op_remember(
            vault, title="Quokka census", status="draft",
            content="## Observations\n\n- [finding] The quokka population grew near [[Alpha]].\n",
            summary="A census finding for the test rig.",
        )["path"]
        stop_writer()
    assert lexical_structure(vault, created)["source_body_start"] is None
    capsys.readouterr()
    if not rebuilt:
        assert migrate_apply(vault) == 0, capsys.readouterr().err
        return

    store = lexstore.get_store(vault)
    copy_of_live = type(store)._reuse_live_catalog
    reuses: list[str] = []

    def recording_reuse(self, *args, **kwargs):
        counts, basis = copy_of_live(self, *args, **kwargs)
        reuses.append(basis)
        return counts, basis

    monkeypatch.setattr(type(store), "_reuse_live_catalog", recording_reuse)
    assert store.rebuild_atomic()
    assert reuses == ["current"], "the repair must start from a copy of the live search index"
    assert type(lexical_structure(vault, created)["source_body_start"]) is int
    assert migrate_apply(vault) == 0, capsys.readouterr().err


def test_maintain_reconcile_repairs_an_earlier_body_offset_even_with_a_current_checkpoint(vault, capsys, monkeypatch):
    """A warm reconcile repairs legacy offsets without scanning all page JSON on every later run."""
    assert lexstore.refresh(vault) == lexstore.REFRESH_CURRENT
    structure = lexical_structure(vault, ALPHA)
    assert type(structure["source_body_start"]) is int
    structure["source_body_start"] = None
    with closing(sqlite3.connect(lexstore.lexical_path(vault))) as reader, reader:
        reader.execute("UPDATE pages SET structure_json = ? WHERE path = ?", (json.dumps(structure), ALPHA))

    assert cli._simple_maintain_main(["--reconcile", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["lexical_status"] == "current"
    assert type(lexical_structure(vault, ALPHA)["source_body_start"]) is int

    store = lexstore.get_store(vault)
    connect = type(store)._connect_setup
    queries = []

    def trace(self):
        conn = connect(self)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(type(store), "_connect_setup", trace)
    assert cli._simple_maintain_main(["--reconcile", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["lexical_status"] == "current"
    assert not [query for query in queries if query.startswith("SELECT path") and "structure_json" in query]

    stop_writer()
    assert migrate_apply(vault) == 0, capsys.readouterr().err
