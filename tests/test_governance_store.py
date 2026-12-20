"""Governance sidecar lifecycle + compiled-policy snapshot roundtrip.

`.governance.sqlite` is a derived, per-machine convenience (design D1/D6) —
never the enforcement authority, never consulted by the live `policy.load`/
`membership.evaluate`/`decisions.decide` path. Only an explicit
`compile.write_snapshot` call touches it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from evermatter import reserved_paths, writer_lease
from evermatter.governance import compile as governance_compile
from evermatter.governance import policy, schema_v4, store, tokens

MIGRATION_NOW = 1_800_000_000


def _legacy_expiry_migration_seed() -> schema_v4.MigrationSeed:
    documents = (
        (
            "scopes/migration.yaml",
            b"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths:\n  - Notes/**\n",
        ),
    )
    compiled = policy.compile_documents(dict(documents))
    assert not compiled.empty and not compiled.blocked
    return schema_v4.MigrationSeed(
        activation_store_id="activation-store-legacy-expiry",
        logical_vault_id="logical-vault-legacy-expiry",
        activation_epoch=1,
        policy=schema_v4.PolicyGenerationSeed(
            generation_id="01ARZ3NDEKTSV4RRFFQ69G5FAX",
            source_documents=documents,
            source_fingerprint=compiled.fingerprint,
            conflict_digest="0" * 64,
            compiled_policy=policy.canonical_compiled_bytes(compiled),
            policy_fingerprint=compiled.fingerprint,
            compiler_schema_version=1,
            projector_schema_version=1,
            predecessor_generation_id=None,
            authoring_event_id="authoring-legacy-expiry",
            receipt_event_id="receipt-legacy-expiry",
            created_at=MIGRATION_NOW,
        ),
        catalog=schema_v4.CatalogGenerationSeed(
            catalog_generation=1,
            descriptor=b'{"artifacts":[]}',
            artifact_count=0,
            created_at=MIGRATION_NOW,
        ),
        namespace=schema_v4.ProjectionNamespaceSeed(
            namespace_id="namespace-legacy-expiry",
            evidence=b'{"ready":true}',
            ready_at=MIGRATION_NOW,
        ),
        migrated_at=MIGRATION_NOW,
    )


def test_open_connection_creates_sidecar_with_pragmas_and_meta(vault: Path) -> None:
    sidecar = store.sidecar_path(vault)
    assert not sidecar.exists()

    conn = store.open_connection(vault)
    try:
        assert sidecar.exists()
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(journal_mode).lower() == "wal"
        meta_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        assert meta_exists is not None
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert user_version == store.SCHEMA_USER_VERSION
        data_table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (store.DATA_TABLE,),
        ).fetchone()
        assert data_table_exists is not None
    finally:
        conn.close()


def test_open_connection_is_idempotent(vault: Path) -> None:
    first = store.open_connection(vault)
    first.close()
    second = store.open_connection(vault)
    try:
        # No error re-creating tables/pragmas against an existing sidecar.
        assert second.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_USER_VERSION
    finally:
        second.close()


@pytest.mark.parametrize("version", [3, 4])
def test_schema_inspection_keeps_the_carried_private_inventory_valid(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "lease-state")
    )
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    connection = store.open_connection(vault)
    try:
        if version == 4:
            schema_v4.migrate_v3_connection(connection, _legacy_expiry_migration_seed())
        before = tuple(connection.iterdump())
        reserved_paths._baseline_identity_catalogue(vault)
        assert reserved_paths.identity_catalogue_refusal(vault) is None

        assert store.authorization_session_schema_version(vault) == version

        assert reserved_paths.identity_catalogue_refusal(vault) is None
        assert tuple(connection.iterdump()) == before
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("reader", "version", "error"),
    [
        (store.open_active_governance_read_connection, 4, RuntimeError),
        (store.open_readonly_connection, 3, None),
        (store.authorization_session_schema_version, 4, store.GovernanceStoreUnreadable),
    ],
)
def test_reader_closes_connection_when_owner_scope_exit_refuses(
    vault: Path, monkeypatch: pytest.MonkeyPatch, reader, version: int, error
) -> None:
    connection = store.open_connection(vault)
    connection.execute(f"PRAGMA user_version={version}")
    connection.close()
    connections: list[sqlite3.Connection] = []
    connect = sqlite3.connect
    target_scope = reserved_paths._sqlite_owner_target_scope

    def observe_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    @contextmanager
    def refuse_on_exit(*args, **kwargs):
        with target_scope(*args, **kwargs) as retained_path:
            yield retained_path
        raise RuntimeError("retained target changed during open")

    monkeypatch.setattr(sqlite3, "connect", observe_connect)
    monkeypatch.setattr(reserved_paths, "_sqlite_owner_target_scope", refuse_on_exit)

    if error is None:
        assert reader(vault) is None
    else:
        with pytest.raises(error):
            reader(vault)

    assert connections
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            connection.execute("SELECT 1")
    assert not reserved_paths.owner_authorized("governance-store")
    assert not reserved_paths._identity_coordination_active(vault)


def _hold_governance_domain(vault: Path) -> tuple[threading.Thread, threading.Event]:
    """Hold the governance-store identity domain on a thread, as every write to the store does while it opens."""
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with writer_lease.active_manager().reserved_identity_guard(
            vault, domains=("governance-store",), exclusive=False, advance_generation=False,
        ):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(5)
    return holder, release


def test_search_memory_answers_while_another_task_holds_the_governance_domain(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client

    from evermatter import call_ledger
    from evermatter import server as server_module

    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    call_ledger.reset_chain_cache()
    store.open_connection(vault).close()  # the store exists, as on a vault that has kept a receipt
    mcp = server_module.build_server(require_auth=False)

    holder: list[tuple[threading.Thread, threading.Event]] = []

    async def search():
        query = {"query": "retry fixed interval"}
        async with Client(mcp) as client:
            # The first read of a process walks every reserved domain once, to build the identity catalogue.
            await client.call_tool("search_memory", query, raise_on_error=False)
            holder.append(_hold_governance_domain(vault))
            return await client.call_tool("search_memory", query, raise_on_error=False)

    try:
        result = asyncio.run(search())
        held_throughout = holder[0][0].is_alive() and not holder[0][1].is_set()
    finally:
        for thread, release in holder:
            release.set()
            thread.join(5)
        writer_lease.reset_managers_for_tests()

    text = " ".join(getattr(block, "text", "") for block in result.content)
    assert held_throughout
    assert not result.is_error and "MUTATION_BUSY" not in text, text


def test_a_sidecar_replaced_during_a_read_open_is_read_again_never_read_from(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidecar = store.sidecar_path(vault)
    with closing(store.open_connection(vault)) as connection:
        connection.execute("PRAGMA journal_mode=DELETE")  # no -wal or -shm beside the file that is replaced
        connection.execute("INSERT INTO compiled_policy VALUES ('marker', 'original file', 0)")
        connection.commit()
    replacement = sidecar.with_name("replacement.sqlite")
    shutil.copyfile(sidecar, replacement)
    with closing(sqlite3.connect(replacement)) as connection:
        connection.execute("UPDATE compiled_policy SET snapshot='replacement file' WHERE fingerprint='marker'")
        connection.commit()
    connected: list[sqlite3.Connection] = []
    connect_read = store._connect_read

    def replace_the_file_once_connected(uri: str) -> sqlite3.Connection:
        connection = connect_read(uri)
        connected.append(connection)
        if len(connected) == 1:
            os.replace(replacement, sidecar)
        return connection

    monkeypatch.setattr(store, "_connect_read", replace_the_file_once_connected)

    reader = store.open_readonly_connection(vault)

    assert reader is not None and len(connected) == 2
    with closing(reader):
        assert reader.execute("SELECT snapshot FROM compiled_policy WHERE fingerprint='marker'").fetchone() == (
            "replacement file",
        )
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        connected[0].execute("SELECT 1")


def test_a_write_open_that_waits_for_sqlite_does_not_hold_the_governance_domain(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.open_connection(vault).close()
    sidecar = store.sidecar_path(vault)
    locker = sqlite3.connect(sidecar, check_same_thread=False, isolation_level=None)
    locker.execute("PRAGMA locking_mode=EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")
    attempting = threading.Event()
    open_retained = store._open_connection_retained

    def announce_attempt(*args, **kwargs):
        attempting.set()
        return open_retained(*args, **kwargs)

    monkeypatch.setattr(store, "_open_connection_retained", announce_attempt)
    opened: list[sqlite3.Connection] = []
    writer = threading.Thread(
        target=lambda: opened.append(store.open_connection(vault, check_same_thread=False)), daemon=True,
    )
    writer.start()
    try:
        assert attempting.wait(5)
        time.sleep(0.3)  # the write's open is now blocked behind the other connection's lock
        with writer_lease.active_manager().reserved_identity_guard(
            vault, domains=("governance-store",), exclusive=False, advance_generation=False,
            deadline=time.monotonic() + 1,
        ):
            assert writer.is_alive()
    finally:
        locker.close()
        writer.join(10)
    assert len(opened) == 1
    opened[0].close()


def test_a_write_open_after_a_cache_miss_does_not_wait_for_a_writer_it_does_not_need(vault: Path) -> None:
    store.open_connection(vault).close()
    locker = sqlite3.connect(store.sidecar_path(vault), isolation_level=None)
    locker.execute("BEGIN IMMEDIATE")
    store._INITIALIZED_SIDECARS.clear()  # a new process, which migrates the store before it trusts it
    try:
        started = time.monotonic()
        store.open_connection(vault).close()
        assert time.monotonic() - started < 2  # it used to wait out SQLite's 5 s for a version it did not change
    finally:
        locker.close()


def test_a_store_left_in_rollback_mode_returns_to_wal_once_its_reader_leaves(vault: Path) -> None:
    # A forward-migration restore leaves DELETE mode. A reopen that a reader's shared lock keeps from switching to WAL
    # must not make DELETE stick for the process, where reads and writes block each other again.
    store.open_connection(vault).close()
    with closing(sqlite3.connect(store.sidecar_path(vault), isolation_level=None)) as restore:
        assert restore.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    store._INITIALIZED_SIDECARS.clear()
    reader = sqlite3.connect(store.sidecar_path(vault), isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM sqlite_master").fetchone()  # holds a shared lock
        store.open_connection(vault).close()
    finally:
        reader.close()
    with closing(store.open_connection(vault)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_a_store_its_creator_has_not_migrated_yet_reads_as_absent(vault: Path) -> None:
    # `open_connection` creates the file before it migrates it, and a read holds no lock against it: in that window
    # the store must read as not there yet, never as unreadable, which the store-mode start would refuse.
    path = store.sidecar_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(path).close()
    assert store.authorization_session_schema_version(vault) is None


def test_a_read_only_open_that_may_create_the_store_still_needs_coordination(vault: Path) -> None:
    # The coordination relaxation is for reads that never create the file; a creating open keeps the domain.
    with reserved_paths._subsystem_authority_scope("governance.store"):
        with pytest.raises(RuntimeError, match="lacks coordination"):
            with reserved_paths._sqlite_owner_target_scope(
                vault, store.sidecar_path(vault), "governance-store", create=True, read_only=True,
            ):
                pytest.fail("a creating open reached the leaf without coordination")


def test_v3_session_grant_rows_are_non_authoritative(vault: Path) -> None:
    conn = store.open_connection(vault)
    try:
        conn.execute(
            "INSERT INTO governance_session_grants "
            "(grant_id, authorization_session, audience, purpose, ceiling, paths, "
            "fingerprints, token_jti, status, created_at, expires_at, "
            "membership_manifest, policy_fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "grant-1", "session-1", "external", None, 6, '["Notes/a.md"]',
                '["hash"]', "token-1", "active", 0.0, 4_000_000_000.0,
                '[{"path":"Notes/a.md","scope_ids":["scope-a"]}]', "policy",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    active, identity = store.active_session_grants(
        vault,
        audience="external",
        authorization_session="session-1",
        rel_path="Notes/a.md",
        purpose=None,
    )

    assert active == []
    assert identity == "v3-session-grants-unscoped"


def test_v3_to_v4_migration_monotonically_expires_manifest_only_session_grants(
    vault: Path,
) -> None:
    connection = store.open_connection(vault)
    connection.execute(
        "INSERT INTO governance_session_grants "
        "(grant_id, authorization_session, audience, purpose, ceiling, paths, "
        "fingerprints, token_jti, status, created_at, expires_at, "
        "membership_manifest, policy_fingerprint) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "legacy-grant",
            "caller-chosen-session",
            "external",
            None,
            6,
            '["Notes/a.md"]',
            '["hash"]',
            "legacy-token",
            "active",
            0.0,
            4_000_000_000.0,
            '[{"path":"Notes/a.md","scope_ids":["scope-a"]}]',
            "legacy-policy",
        ),
    )
    connection.commit()

    schema_v4.migrate_v3_connection(connection, _legacy_expiry_migration_seed())

    assert connection.execute("PRAGMA user_version").fetchone() == (4,)
    assert connection.execute(
        "SELECT COUNT(*) FROM governance_session_grants"
    ).fetchone() == (0,)
    archived = connection.execute(
        "SELECT row_json, reason, expired_at FROM governance_legacy_authority "
        "WHERE source_table='governance_session_grants' AND source_key='legacy-grant'"
    ).fetchone()
    connection.close()
    assert archived is not None
    row = json.loads(archived[0])
    assert "scope_ids" not in row
    assert row["membership_manifest"] == (
        '[{"path":"Notes/a.md","scope_ids":["scope-a"]}]'
    )
    assert archived[1:] == ("v3-unbound-authorization", MIGRATION_NOW)


def test_existing_v3_sidecar_gets_purpose_staging_table_idempotently(vault: Path) -> None:
    conn = store.open_connection(vault)
    conn.execute("DROP TABLE governance_session_purpose_staging")
    conn.commit()
    conn.close()

    repaired = store.open_connection(vault)
    try:
        tables = {
            row[0]
            for row in repaired.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        repaired.close()
    assert "governance_session_purpose_staging" in tables


def test_open_connection_preserves_a_newer_sidecar_version(vault: Path) -> None:
    first = store.open_connection(vault)
    first.execute("PRAGMA user_version = 4")
    first.commit()
    first.close()

    second = store.open_connection(vault)
    try:
        assert second.execute("PRAGMA user_version").fetchone()[0] == 4
    finally:
        second.close()


def test_open_connection_migrates_v1_through_governance_schema_v3(vault: Path) -> None:
    path = store.sidecar_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE compiled_policy "
            "(fingerprint TEXT PRIMARY KEY, snapshot TEXT NOT NULL, compiled_at REAL NOT NULL)"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()

    migrated = store.open_connection(vault)
    try:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == 3
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipts_head'"
        ).fetchone()
        columns = {row[1] for row in migrated.execute("PRAGMA table_info(receipts_head)")}
        assert {"path", "byte_offset"} <= columns
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_anchor'"
        ).fetchone() is None
    finally:
        migrated.close()


def test_open_connection_migrates_v2_without_rewriting_receipt_state(
    vault: Path,
) -> None:
    path = store.sidecar_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    durable_hash = "a" * 64
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE compiled_policy "
            "(fingerprint TEXT PRIMARY KEY, snapshot TEXT NOT NULL, compiled_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE receipt_instance "
            "(singleton INTEGER PRIMARY KEY CHECK (singleton = 1), instance_id TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE receipts_head ("
            "instance_id TEXT PRIMARY KEY, durable_seq INTEGER NOT NULL, "
            "durable_hash TEXT NOT NULL, observed_seq INTEGER NOT NULL, "
            "observed_hash TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE receipt_secrets "
            "(name TEXT PRIMARY KEY, value BLOB NOT NULL)"
        )
        conn.execute(
            "INSERT INTO compiled_policy VALUES (?, ?, ?)",
            ("policy-v2", '{"enabled":true}', 17.0),
        )
        conn.execute("INSERT INTO receipt_instance VALUES (1, 'instance-v2')")
        conn.execute(
            "INSERT INTO receipts_head VALUES (?, ?, ?, ?, ?)",
            ("instance-v2", 7, durable_hash, 7, durable_hash),
        )
        conn.execute(
            "INSERT INTO receipt_secrets VALUES (?, ?)",
            ("label", b"v2-receipt-secret"),
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()

    migrated = store.open_connection(vault)
    try:
        assert migrated.execute("PRAGMA user_version").fetchone() == (3,)
        assert migrated.execute(
            "SELECT fingerprint, snapshot, compiled_at FROM compiled_policy"
        ).fetchone() == ("policy-v2", '{"enabled":true}', 17.0)
        assert migrated.execute(
            "SELECT singleton, instance_id FROM receipt_instance"
        ).fetchone() == (1, "instance-v2")
        assert migrated.execute(
            "SELECT instance_id, durable_seq, durable_hash, observed_seq, "
            "observed_hash, path, byte_offset FROM receipts_head"
        ).fetchone() == ("instance-v2", 7, durable_hash, 7, durable_hash, "", 0)
        assert migrated.execute(
            "SELECT name, value FROM receipt_secrets"
        ).fetchone() == ("label", b"v2-receipt-secret")
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='governance_authorization_sessions'"
        ).fetchone() is None
    finally:
        migrated.close()


def _prepare_future_sidecar(vault: Path, version: int) -> Path:
    token_conn = tokens._open(vault)
    token_conn.close()
    path = store.sidecar_path(vault)
    conn = sqlite3.connect(path)
    try:
        conn.execute("DROP TABLE receipts_head")
        conn.execute(
            "CREATE TABLE receipts_head ("
            "instance_id TEXT PRIMARY KEY, durable_seq INTEGER NOT NULL, durable_hash TEXT NOT NULL, "
            "observed_seq INTEGER NOT NULL, observed_hash TEXT NOT NULL)"
        )
        conn.execute("DROP TABLE IF EXISTS receipt_anchor")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return path


def _sidecar_snapshot(path: Path) -> tuple[bytes, tuple[tuple[object, ...], ...], int]:
    conn = sqlite3.connect(path)
    try:
        schema = tuple(
            conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            )
        )
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    return path.read_bytes(), schema, version


@pytest.mark.parametrize("version", [4, 5])
@pytest.mark.parametrize("opener", ["receipt", "token", "policy"])
def test_older_openers_leave_future_schema_without_v2_locator_state_byte_identical(
    vault: Path, version: int, opener: str
) -> None:
    path = _prepare_future_sidecar(vault, version)
    before = _sidecar_snapshot(path)

    if opener == "receipt":
        conn = store.open_connection(vault)
        conn.close()
    elif opener == "token":
        conn = tokens._open(vault)
        conn.close()
    else:
        assert governance_compile.read_snapshot(vault, "missing") is None

    assert _sidecar_snapshot(path) == before


def _write_scope(vault: Path) -> None:
    p = vault / "Knowledge Base" / "_Governance" / "scopes" / "acmeco.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "governance_version: 1\n"
        "id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n"
        "paths: [\"Projects/AcmeCo/**\"]\n",
        encoding="utf-8",
    )


def test_snapshot_roundtrip_keyed_by_fingerprint(vault: Path) -> None:
    _write_scope(vault)
    pol = policy.load(vault)
    assert not pol.empty

    governance_compile.write_snapshot(vault, pol)
    snapshot = governance_compile.read_snapshot(vault, pol.fingerprint)
    assert snapshot is not None
    assert snapshot["fingerprint"] == pol.fingerprint
    assert "01ARZ3NDEKTSV4RRFFQ69G5FAV" in snapshot["scopes"]
    assert snapshot["scopes"]["01ARZ3NDEKTSV4RRFFQ69G5FAV"]["paths"] == ["Projects/AcmeCo/**"]

    # A different fingerprint was never written under this key.
    assert governance_compile.read_snapshot(vault, "not-a-real-fingerprint") is None


def test_snapshot_write_replaces_prior_row_for_same_fingerprint(vault: Path) -> None:
    _write_scope(vault)
    pol = policy.load(vault)
    governance_compile.write_snapshot(vault, pol)
    governance_compile.write_snapshot(vault, pol)  # idempotent re-write, no duplicate row

    conn = sqlite3.connect(store.sidecar_path(vault))
    try:
        count = conn.execute(
            f"SELECT COUNT(*) FROM {store.DATA_TABLE} WHERE fingerprint = ?",
            (pol.fingerprint,),
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()


def test_load_and_evaluate_never_touch_the_sidecar(vault: Path) -> None:
    """The live read path (load/membership/decide) is pure in-process YAML
    parsing — the sidecar only exists behind an explicit compile call."""
    _write_scope(vault)
    policy.load(vault)
    assert not store.sidecar_path(vault).exists()


def test_write_snapshot_refuses_empty_policy(vault: Path) -> None:
    """`EMPTY_POLICY` has nothing to inspect — persisting it under the
    sentinel "missing" fingerprint would be misleading, not a real compile."""
    with pytest.raises(ValueError):
        governance_compile.write_snapshot(vault, policy.EMPTY_POLICY)
    assert not store.sidecar_path(vault).exists()


def test_write_snapshot_refuses_blocked_policy(vault: Path) -> None:
    """A cold-start `.blocked` refusal is a floor, not a real compile — it
    must never be persisted as though it were a genuine snapshot."""
    conflict = vault / "Knowledge Base" / "_Governance" / "scopes" / "acmeco.yaml"
    conflict.parent.mkdir(parents=True, exist_ok=True)
    conflict.write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nceiling: 9\n",
        encoding="utf-8",
    )
    (
        vault
        / "Knowledge Base"
        / "_Governance"
        / "scopes"
        / "acmeco (conflicted copy).yaml"
    ).write_text("governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n", encoding="utf-8")

    pol = policy.load(vault)
    assert pol.blocked is True

    with pytest.raises(ValueError):
        governance_compile.write_snapshot(vault, pol)
    assert not store.sidecar_path(vault).exists()


def _legacy_guard_store(*tables: str) -> sqlite3.Connection:
    """A v3 store's tables, as the guard reads them: the journal with its phase index, and each table in `tables`."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE governance_operation_journals(event_id TEXT, operation TEXT, prior_digest TEXT, "
        "prepared_digest TEXT, final_digest TEXT, affected_ids TEXT, required_child_intents TEXT, "
        "required_child_terminals TEXT, marker_required INTEGER, updated_at TEXT, phase TEXT)"
    )
    conn.execute("CREATE INDEX governance_journals_phase ON governance_operation_journals(phase)")
    for table in tables:
        quoted = table.replace('"', '""')
        conn.execute(f'CREATE TABLE "{quoted}"(x)')
    return conn


def test_the_guard_reads_each_table_name_whole_and_bounds_a_clear_read_to_64_tables() -> None:
    """Defect: a one-step read of the store's tables that splits a name at a separator, or that drops the bound of
    64 tables on a read that requires clear."""
    missing, *present = sorted(store._V3_GUARD_TABLES - {"governance_operation_journals"})
    # Each name holds a separator, a quote or a backslash; the first one ends in the missing table's name.
    odd = [f"x,{missing}", 'café "quoted" \\ name']

    def observe(conn: sqlite3.Connection, require_clear: bool) -> dict[str, object]:
        return store._guard_generation_observation(conn, store.SCHEMA_USER_VERSION, require_clear=require_clear)

    with closing(_legacy_guard_store(*present, *odd)) as conn:
        for require_clear in (False, True):
            assert observe(conn, require_clear)["generation"] == "structurally-unknown"
        conn.execute(f'CREATE TABLE "{missing}"(x)')
        for require_clear in (False, True):
            assert observe(conn, require_clear)["state"] == "clear"
        (count,) = conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()
        for index in range(64 - count):
            conn.execute(f'CREATE TABLE "filler {index}"(x)')
        assert observe(conn, True)["state"] == "clear"
        conn.execute('CREATE TABLE "the sixty-fifth"(x)')
        assert observe(conn, True)["generation"] == "structurally-unknown"
        assert observe(conn, False)["state"] == "clear"
