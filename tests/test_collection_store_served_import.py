"""The service imports file collections that reach a store-mode vault: ``maintenance.collections``.

The vault is the migration suite's: the collection-store fixtures' legacy vault, moved into store mode by
the real routes. Three of its file collections are set aside while it migrates and come back afterwards,
as a copy, a sync or a restore brings them: Records items with a held file, Records items with a real
writer history, and a Records log. The service runs as a service starts it (``store_thread``), and the
owner previews and applies the import on the MCP surface, where it runs as a maintenance job.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
import test_vault_store_migration as migration_suite
from record_fixtures import LEDGER_COLLECTION_PATH, _copy_fixture_at
from test_collection_store_legacy import _event, _rewrite
from test_collection_store_legacy_import import _held
from test_collection_store_migration import ORIGINAL, PLANNING, WORK, X3, printed
from test_collection_store_service import _coordinator_unreachable
from test_collection_store_writer import CID, KEY, create
from test_collection_store_writer import store as store  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    OPERATOR,
    OPERATOR_SECRET,
    build_indexes,
    migrate_apply,
    store_mode,
    vault,
)
from test_vault_store_read_write import NEW, put, rows
from test_vault_store_served import store_thread

from evermatter import __main__ as cli
from evermatter import (
    attention,
    capabilities,
    cli_ops,
    command_surface,
    commands,
    doctor,
    maintenance_jobs,
    record_formats,
    schema,
    writer_lease,
)
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    admission,
    authority,
    capability,
    chain,
    connection,
    edit_back,
    legacy,
    legacy_import,
    migration,
    runtime,
    served_import,
)
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(600)

MODE = served_import.MODE
#: The file collections that arrive after the vault entered store mode.
ARRIVALS = (WORK, LEDGER_COLLECTION_PATH, X3)
#: One wait: a job's end, a finish, or edit-back's holds. Under pytest's per-test timeout, so a hang fails here by name.
_JOB_SECONDS = 45.0


def _folder(path):
    return Path(path).parent


@pytest.fixture
def aside(monkeypatch, tmp_path):
    """Where the arriving collections wait while the legacy vault migrates without them. Request it before ``vault``."""
    kept = tmp_path / "aside"
    build = migration_suite.legacy_vault

    def without_arrivals(root, **keywords):
        built = build(root, **keywords)
        for path in ARRIVALS:
            (kept / _folder(path)).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(built / _folder(path), kept / _folder(path))
        return built

    monkeypatch.setattr(migration_suite, "legacy_vault", without_arrivals)
    return kept


def arrive(root, kept):
    """The set-aside collections come back into the vault, as a copy or a restore brings them."""
    for path in ARRIVALS:
        shutil.move(kept / _folder(path), root / _folder(path))


@pytest.fixture
def arrived(aside, vault):  # noqa: F811
    """The vault in store mode, with the three file collections back on disk and not in its store."""
    assert migrate_apply(vault) == 0
    arrive(vault, aside)
    return vault


def owner(root, tool, **arguments):
    """One command as the owner on the MCP surface, through the dispatcher that admits a job. A command outside
    the product list, such as the deep-research `fetch`, comes from the full command list."""
    command = next(item for item in (*commands.product_commands_for("mcp"), *commands.COMMANDS)
                   if item.name == tool and "mcp" in item.surfaces)
    injected = (root, schema.load_source_schema(root)) if command.needs_schema else (root,)
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=(tool,)
    )
    from evermatter.governance.principal import owner_principal, request_scope

    with capabilities.active_surface(descriptor), request_scope(owner_principal(surface="mcp")):
        return writer_lease.invoke_command(command, *injected, **arguments)


def ended(root, run_id):
    """The job's record once it is no longer running."""
    deadline = time.monotonic() + _JOB_SECONDS
    while (job := owner(root, "maintain_memory", mode=maintenance_jobs.MODE_STATUS, run_id=run_id))[
        "state"
    ] == maintenance_jobs.RUNNING:
        assert time.monotonic() < deadline, f"the job did not end: {job}"
        time.sleep(0.1)
    return job


def store_collections(root):
    """``{manifest_path: item count}`` of the collections the store holds."""
    return dict(rows(root, "SELECT c.manifest_path, COUNT(i.row_id) FROM collections c "
                           "LEFT JOIN items i ON i.collection_id = c.collection_id GROUP BY c.manifest_path"))


def stored_pages(root):
    return rows(root, "SELECT path, body FROM store_pages ORDER BY path")


def started(root, why="import the restored collections"):
    """The owner previews the import and applies its plan; the job's run id."""
    preview = owner(root, "maintain_memory", mode=MODE, dry_run=True)
    return owner(root, "maintain_memory", mode=MODE, dry_run=False, plan_id=preview["plan_id"], why=why)["run_id"]


def plan(title):
    return {"title": title, "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter"}


def failing_install(monkeypatch, path):
    """The finish of ``path``'s import fails after its publication, before the marker routes it (K2b), until reset."""
    install = admission._install_marker
    failing = threading.Event()
    failing.set()

    def install_or_fail(session, token, fence_client, target, intent, current, writer):
        if failing.is_set() and intent["collections"][0]["manifest_path"] == path:
            raise OSError("the marker could not be written")
        return install(session, token, fence_client, target, intent, current, writer)

    monkeypatch.setattr(admission, "_install_marker", install_or_fail)
    return failing


@contextmanager
def serving(root):
    """The service's store thread on ``root``. A stop with a served import pending leaves its finish to the next
    start, as a stopped service does: the close refuses as flush pending, and the lease expires."""
    manager = writer_lease.start_server_lifecycle()
    server = None
    try:
        deadline = time.monotonic() + 60
        while (server := runtime._SERVERS.get(root.resolve())) is None or server.runtime is None:
            assert time.monotonic() < deadline, "the store thread did not open the store"
            time.sleep(0.05)
        yield server
    finally:
        try:
            manager.close()
        except OpError as error:
            if error.code != "COLLECTION_STORE_FLUSH_PENDING" or not served_import.is_served(
                    served_import.pending_intent(root)):
                raise
            runtime._SERVERS.pop(root.resolve(), None)
            runtime._SERVED.pop(root.resolve(), None)
        if server is not None:
            server.thread.join(10)
        writer_lease._MANAGERS.pop(manager.config, None)


def finished(root):
    """Wait until no served import is pending."""
    deadline = time.monotonic() + _JOB_SECONDS
    while served_import.pending_intent(root) is not None:
        assert time.monotonic() < deadline, served_import.stuck(root)
        time.sleep(0.1)


def store_files(root):
    """Each collection store file's digest, and the marker's. An empty WAL holds no frame, and any reader's open
    creates one."""
    path = connection.store_path(root)
    files = [path, path.with_name(path.name + "-wal"), authority.marker_path(root)]
    return {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in files
            if file.exists() and file.stat().st_size}


def gap_keys(root):
    return [key for (key,) in rows(root, "SELECT key FROM store_meta WHERE key LIKE 'collection-import-gap%' "
                                         "ORDER BY key")]


# ----------------------------------------------------------------------------- the ranged chain verify


def test_a_ranged_chain_verify_refuses_a_tampered_row_after_its_base(store):  # noqa: F811
    """Defect: hold A's verify from the base head passes a store whose rows after that head were altered,
    which the full verify from genesis refuses."""
    create(store)
    store.append_record(CID, item={"title": "One"}, why="observe")
    base = chain.recorded_head(store.connection)
    store.append_record(CID, item={"title": "Two"}, why="observe")
    store.append_record(CID, item={"title": "Three"}, why="observe")
    assert chain.verify_store_chain_range(store.connection, *base) == chain.verify_store_chain(store.connection)
    for (trigger,) in store.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='txns' "
            "AND sql LIKE '%BEFORE UPDATE%'").fetchall():
        store.connection.execute(f'DROP TRIGGER "{trigger}"')

    store.connection.execute("UPDATE txns SET event_hash = ? WHERE commit_seq = ?", ("0" * 64, base[0] + 1))

    with pytest.raises(chain.StoreChainError) as ranged:
        chain.verify_store_chain_range(store.connection, *base)
    with pytest.raises(chain.StoreChainError) as whole:
        chain.verify_store_chain(store.connection)
    assert ranged.value.commit_seq == whole.value.commit_seq == base[0] + 1


def test_a_ranged_chain_verify_refuses_a_base_that_the_store_does_not_hold(store):  # noqa: F811
    """Defect: a base head from another store, or a rewritten one, starts the ranged verify anyway."""
    create(store)
    store.append_record(CID, item={"title": "One"}, why="observe")
    commit_seq, _ = chain.recorded_head(store.connection)

    with pytest.raises(chain.StoreChainError, match="the base head is not this store's"):
        chain.verify_store_chain_range(store.connection, commit_seq, "1" * 64)


# ----------------------------------------------------------------------------- T1, the import


def test_the_service_imports_each_arrived_file_collection_and_reports_its_state(arrived):
    """Defect: a file collection that reaches a store-mode vault has no route into its store, or the import
    loses rows or history that its proof counted, or changes a page."""
    pages = stored_pages(arrived)
    before = store_collections(arrived)
    assert not set(ARRIVALS) & set(before)
    with store_thread(arrived):
        preview = owner(arrived, "maintain_memory", mode=MODE, dry_run=True)
        proved = {row["path"]: row for row in preview["collections"]}
        started = owner(arrived, "maintain_memory", mode=MODE, dry_run=False, plan_id=preview["plan_id"],
                        why="import the restored collections")
        job = ended(arrived, started["run_id"])

    assert (job["state"], job["error_code"]) == (maintenance_jobs.COMPLETED, None), job
    result = job["receipt"]["result"]
    imported = {row["path"]: row for row in result["collections"]}
    assert {path: imported[path]["status"] for path in ARRIVALS} == dict.fromkeys(ARRIVALS, "admitted"), result
    assert {path: (imported[path]["rows"], imported[path]["legacy_events"]) for path in ARRIVALS} == {
        path: (proved[path]["rows"], proved[path]["legacy_events"]) for path in ARRIVALS}
    assert result["outcome"].startswith("Imported 3 file collection(s)")
    after = store_collections(arrived)
    assert {path: after[path] for path in ARRIVALS} == {path: proved[path]["rows"] for path in ARRIVALS}
    marker = authority.parse_marker(arrived, authority.read_marker(arrived))
    assert set(ARRIVALS) <= {entry["manifest_path"] for entry in marker["collections"]}
    assert served_import.pending_intent(arrived) is None
    assert stored_pages(arrived) == pages

    # Outside the service the preview withholds the store rows. It names the service's operation for every row,
    # never the host command that a store-mode vault refuses.
    withheld = owner(arrived, "maintain_memory", mode=MODE, dry_run=True)["outcome"]
    assert f"operation `{served_import.OPERATION}` on the running service" in withheld, withheld
    assert "collections migrate" not in withheld, withheld


# ----------------------------------------------------------------------------- T2, the CLI


def test_collections_migrate_on_a_store_mode_vault_refuses_in_one_line_naming_the_service_operation(
        arrived, monkeypatch, capsys):
    """Defect: the host command names a route out of store mode, when the service imports the collection
    in place."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    capsys.readouterr()

    status = cli._dispatch_main(["collections", "migrate", "--apply", "--vault", str(arrived)])

    err = capsys.readouterr().err
    assert status != 0
    assert len(err.strip().splitlines()) == 1, err
    assert "`maintenance.collections`" in err
    assert "rollback" not in err


#: A Records log with a writer history, which the migration stores, and a copy of its folder that arrives later.
HISTORY = "Knowledge Base/Records/Logbook/_collection.md"
COPY = "Knowledge Base/Records/Logbook copy/_collection.md"
#: Transition ids are global across a store, so these start past every fixture's own.
_HISTORY_FROM = 0x600000


def logbook(root, path, events=3):
    """A Records log at ``path`` whose audit history holds ``events`` transitions, the same ids at every path."""
    target = _copy_fixture_at("x3", root, _folder(path).name)
    for name in ("X3 Push.md", "X3 Pull.md"):
        (target / name).unlink()
    manifest_file = target / "_collection.md"
    manifest_file.write_text(record_formats.render_manifest_audit_head(
        manifest_file.read_text().replace("9ba8d1cf-d1e7-4309-95ae-cb28d7a6eea8", str(uuid.uuid5(uuid.NAMESPACE_URL, path))),
        f"{_HISTORY_FROM + events:024x}", semantic_profile="records", reader_version=1))
    manifest = collections.load_manifest(root, manifest_file)
    lines = [_event(manifest, _HISTORY_FROM + number) for number in range(events, 0, -1)]
    lines[-1] = _rewrite(lines[-1], parent_id="baseline")
    archive = root / "Knowledge Base/_archive/logs"
    archive.mkdir(parents=True, exist_ok=True)
    (archive / f"log-{uuid.uuid5(uuid.NAMESPACE_URL, path).hex[:20]}.md").write_text("\n".join(lines) + "\n")


@pytest.fixture
def stored_logbook(aside, monkeypatch):
    """The legacy vault also holds ``HISTORY``, so the migration stores its history. Request it before ``vault``."""
    build = migration_suite.legacy_vault

    def with_logbook(root, **keywords):
        built = build(root, **keywords)
        logbook(built, HISTORY)
        return built

    monkeypatch.setattr(migration_suite, "legacy_vault", with_logbook)


def test_the_preview_blocks_a_collection_whose_history_repeats_a_transition_that_the_store_holds(
        stored_logbook, vault):  # noqa: F811
    """Defect: the preview proves each collection into an empty staging store, which holds none of the store's
    transitions, so it reports ready a copied collection whose import the commit refuses for a repeated one."""
    assert migrate_apply(vault) == 0
    assert HISTORY in store_collections(vault)
    logbook(vault, COPY)

    with serving(vault):
        preview = owner(vault, "maintain_memory", mode=MODE, dry_run=True)

    row = next(row for row in preview["collections"] if row["path"] == COPY)
    assert row["status"] == "blocked", row
    assert row["blocker"]["code"] == "COLLECTION_LEGACY_IMPORT_TRANSITION_CONFLICT"
    assert "remove this copy" in row["blocker"]["reason"]


def test_the_preview_blocks_a_collection_whose_staged_import_the_served_import_cannot_carry(arrived, monkeypatch):
    """Defect: the job carries a collection into the store only as the material that its staged import reads back,
    and blocks one whose import does not read back. The preview never checks, so it reports that collection ready."""
    retained = legacy_import.retained_material

    def not_for_work(conn, entry, *, check):
        return None if entry["manifest_path"] == WORK else retained(conn, entry, check=check)

    monkeypatch.setattr(legacy_import, "retained_material", not_for_work)
    with serving(arrived):
        preview = owner(arrived, "maintain_memory", mode=MODE, dry_run=True)
        job = ended(arrived, owner(arrived, "maintain_memory", mode=MODE, dry_run=False, plan_id=preview["plan_id"],
                                   why="import the restored collections")["run_id"])

    previewed = next(row for row in preview["collections"] if row["path"] == WORK)
    assert previewed["status"] == "blocked", previewed
    assert previewed["blocker"]["code"] == "COLLECTION_IMPORT_NOT_RETAINABLE"
    assert "rollback" not in previewed["blocker"]["reason"]
    # The receipt bounds its collection rows, so the outcome and the store show that the job blocked it too.
    assert job["state"] == maintenance_jobs.COMPLETED, job
    assert job["receipt"]["result"]["outcome"].endswith("1 blocked."), job
    assert WORK not in store_collections(arrived)


def test_a_collection_whose_last_change_the_log_does_not_hold_yet_is_refused_only_for_now(arrived):
    """Defect: the store writes its files a moment after a save, and the import reads the log from its file. Right
    after a save it refused a collection in words that say its history can never be imported."""
    def blocker():
        preview = owner(arrived, "maintain_memory", mode=MODE, dry_run=True)
        return next(row for row in preview["collections"] if row["path"] == WORK).get("blocker")

    log = arrived / "Knowledge Base/log.md"
    whole, last = log.read_bytes(), f"{3:024x}".encode()
    log.write_bytes(b"".join(line for line in whole.splitlines(keepends=True) if last not in line))
    assert blocker()["code"] == "COLLECTION_LEGACY_AUDIT_UNREPRESENTABLE", "control: nothing waits to be written"

    with connection.open_writer(connection.store_path(arrived), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(arrived, handle), put(NEW, b"# Gamma\n"))  # No projector runs here.
    refused = blocker()
    assert (refused["code"], refused["retryable"]) == (legacy.LOG_UNWRITTEN, True)
    assert "try again" in refused["reason"]
    log.write_bytes(whole)
    assert blocker() is None


# ----------------------------------------------------------------------------- T3, the gap


def test_while_an_import_finishes_reads_go_on_writes_wait_and_its_collection_serves_nothing_partial(
        arrived, monkeypatch):
    """Defect: between the import's commit and its finish, reads stop, a write lands while the collection is
    half routed, or a read serves the pending collection from either side; the owner hears that an existing item
    is missing or that ownership is unavailable instead of that its collection is being imported; a write's
    refusal does not name what ends the wait, or an agent reads only that records are busy; or the first write after
    the finish still waits."""
    gate, reached = threading.Event(), threading.Event()
    finish_in_hold = served_import._finish_in_hold

    def gated(root, server):
        if served_import.pending_intent(root)["collections"][0]["manifest_path"] == WORK and not gate.is_set():
            reached.set()
            assert gate.wait(_JOB_SECONDS)
        return finish_in_hold(root, server)

    monkeypatch.setattr(served_import, "_finish_in_hold", gated)
    with store_thread(arrived):
        owner(arrived, "plan_memory", action="add", collection=PLANNING, item=plan("Before the import"), why="plan")
        assert owner(arrived, "read_memory", path="One")["path"] == ORIGINAL
        assert owner(arrived, "read_memory", path=ORIGINAL)["frontmatter"]["record_id"] == KEY
        assert [row["title"] for row in owner(arrived, "record_memory", action="query", collection=WORK)["rows"]] == [
            "One"]
        run_id = started(arrived)
        assert reached.wait(_JOB_SECONDS)

        assert "lighthouse keeper" in owner(arrived, "read_memory", path=ALPHA)["body"]
        planned = owner(arrived, "plan_memory", action="query", collection=PLANNING)["rows"]
        assert [row["title"] for row in planned] == ["Before the import"]
        with pytest.raises(OpError) as busy:
            owner(arrived, "plan_memory", action="add", collection=PLANNING, item=plan("During the import"),
                  why="plan")
        assert busy.value.code == "COLLECTION_STORE_BUSY" and busy.value.remediation == "Retry shortly.", busy.value
        assert "import is finishing" in str(busy.value) and f"`{served_import.OPERATION}`" in str(busy.value)
        replied = command_surface.agent_refusal_result(
            cli_ops.public_refusal(busy.value), busy.value, "plan_memory", {"action": "add"}, (), write=True)["error"]
        # The first sentence, after the lead that says what became of a kept save, is why and that it ends on its own.
        assert replied["message"].split(". ")[0].casefold().endswith(served_import.FINISHING_LEAD.casefold()), replied
        assert replied["retry"]["after_s"], replied
        with pytest.raises(OpError) as unrouted:
            owner(arrived, "record_memory", action="query", collection=WORK)
        # A unit read refuses at its page, before the unit resolves, so any unit of the item reaches that refusal.
        for reference in ({"path": ORIGINAL}, {"path": "One"}, {"path": ORIGINAL, "unit_ref": "unit:any"}):
            with pytest.raises(OpError) as being_imported:
                owner(arrived, "read_memory", **reference)
            assert being_imported.value.code == unrouted.value.code, being_imported.value
        assert unrouted.value.code == served_import.PENDING_IMPORT and unrouted.value.remediation == "Retry shortly."
        assert f"`{served_import.OPERATION}`" in str(unrouted.value), unrouted.value
        # A title names that collection as its path does, so it hears the same notice.
        with pytest.raises(OpError) as titled:
            owner(arrived, "record_memory", action="query", collection="Work")
        assert (titled.value.code, str(titled.value)) == (unrouted.value.code, str(unrouted.value))
        # The deep-research fetch reads the same page, so its owner hears the same notice, not that the item is missing.
        with pytest.raises(OpError) as fetched:
            owner(arrived, "fetch", id=ORIGINAL)
        assert fetched.value.code == served_import.PENDING_IMPORT, fetched.value

        gate.set()
        assert ended(arrived, run_id)["state"] == maintenance_jobs.COMPLETED
        added = owner(arrived, "plan_memory", action="add", collection=PLANNING, item=plan("After the import"),
                      why="plan")

    assert added["outcome"] == "committed", added
    assert served_import.pending_intent(arrived) is None


def test_a_reader_that_never_pauses_does_not_fail_the_import(arrived, monkeypatch):
    """Defect: a read that borrows the runtime when a hold starts fails the whole import job, though that hold
    wrote nothing and the next instant would have been free."""
    retire = runtime.CollectionStoreRuntime.retire_idle_handle
    taken = served_import._taken_runtime
    holding, borrowed = [], []
    entered, release = threading.Event(), threading.Event()

    def a_read_in_flight(manager):
        with manager._collection_store_checkout():
            entered.set()
            release.wait(_JOB_SECONDS)

    def watched(self, **keywords):
        # The first hold meets a read that is still borrowing the writer: arranged, because a reader thread
        # alone meets a hold only by chance and a loaded runner can miss it.
        if holding and not borrowed:
            threading.Thread(target=a_read_in_flight, args=(self.manager,), daemon=True).start()
            assert entered.wait(_JOB_SECONDS), "the read never borrowed the writer"
            borrowed.append(not retire(self))
            # Well inside the hold's drain bound, so the hold waits for this read rather than failing on it.
            threading.Timer(0.05, release.set).start()
        return retire(self, **keywords)

    def hold_takes(session):
        holding.append(True)
        try:
            return taken(session)
        finally:
            holding.pop()

    monkeypatch.setattr(runtime.CollectionStoreRuntime, "retire_idle_handle", watched)
    monkeypatch.setattr(served_import, "_taken_runtime", hold_takes)
    stop, reads = threading.Event(), []

    def reader():
        while not stop.is_set():
            try:
                owner(arrived, "plan_memory", action="query", collection=PLANNING)
                owner(arrived, "read_memory", path=ALPHA)
                reads.append(None)
            except OpError as refused:
                reads.append(refused.code)

    with store_thread(arrived):
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            job = ended(arrived, started(arrived))
        finally:
            stop.set()
            thread.join(_JOB_SECONDS)

    release.set()
    assert borrowed == [True], "the first hold did not meet the read's borrow"
    assert job["state"] == maintenance_jobs.COMPLETED, job
    assert set(ARRIVALS) <= set(store_collections(arrived)), job
    assert len(reads) > 1


# ----------------------------------------------------------------------------- T4, stuck state


def test_an_import_whose_coordinator_is_lost_after_its_commit_names_why_until_the_operation_finishes_it(
        arrived, monkeypatch, capsys):
    """Defect: a finish that cannot reach the coordinator leaves writes busy with no surface naming the pending
    import and its cause, or with no step that ends it once the cause is fixed."""
    # Reserve the finish for the maintenance operation when the coordinator returns.
    monkeypatch.setattr(served_import, "owns_finish", lambda _server: True)
    hold_a = served_import._hold_a
    fence = writer_lease.LeaseCoordinatorClient.collection_store_fence

    lost = []

    def then_unreachable(*arguments):
        committed = hold_a(*arguments)
        if not lost:
            lost.append(True)
            monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence",
                                _coordinator_unreachable)
        return committed

    monkeypatch.setattr(served_import, "_hold_a", then_unreachable)
    with serving(arrived):
        job = ended(arrived, started(arrived))
        assert job["state"] == maintenance_jobs.COMPLETED, job
        intent = served_import.pending_intent(arrived)
        assert served_import.is_served(intent)
        request_id = intent["request_id"]
        capsys.readouterr()
        assert store_mode(arrived, "status", operator=False) == 0
        shown = {"status": printed(capsys)["collection_import"]["pending"],
                 "inspect": owner(arrived, "maintain_memory", mode=MODE, dry_run=True)["pending_import"]}
        check = next(item for item in doctor.doctor(vault=str(arrived)).checks if item.id == "collection_import")
        for surface, pending in shown.items():
            assert (pending["request_id"], pending["code"]) == (request_id, "WRITER_COORDINATOR_UNAVAILABLE"), (
                surface, pending)
            assert "writer coordinator" in pending["reason"], (surface, pending)
        assert request_id in check.message and "WRITER_COORDINATOR_UNAVAILABLE" in check.message, check
        assert "`maintenance.collections`" in check.remediation

        monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence", fence)
        job = ended(arrived, started(arrived, why="the coordinator is back"))
        added = owner(arrived, "plan_memory", action="add", collection=PLANNING, item=plan("After the import"),
                      why="plan")

    assert job["state"] == maintenance_jobs.COMPLETED, job
    assert job["receipt"]["result"]["collections"][0] == {
        "request_id": request_id, "status": "admitted",
        "collections": [entry["manifest_path"] for entry in intent["collections"]]}
    assert added["outcome"] == "committed", added
    assert served_import.pending_intent(arrived) is None and served_import.stuck(arrived) is None
    assert set(ARRIVALS) <= set(store_collections(arrived))


def test_an_import_whose_finish_is_refused_before_it_starts_reports_it_pending_and_the_store_thread_finishes_it(
        arrived, monkeypatch):
    """Defect: a finish that the store refuses before it runs, as a writer lease fenced during a long first hold
    is, fails the whole job, though the collection committed and the store thread goes on to finish it. Or the
    store thread starts that finish while the job's result is still read, and the job ends without its receipt. Or the
    result leaves out the collections that the run never tried, so a partial run reads as the whole plan."""
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.5)
    finish_in_hold = served_import._finish_in_hold
    refused = []

    def refused_once(root, server):
        if not refused:
            refused.append(served_import.pending_intent(root))
            raise OpError("WRITER_FENCED", "writer lease fencing token 1 is no longer current")
        return finish_in_hold(root, server)

    monkeypatch.setattr(served_import, "_finish_in_hold", refused_once)
    with serving(arrived):
        job = ended(arrived, started(arrived))
        finished(arrived)

    assert (job["state"], job["error_code"]) == (maintenance_jobs.COMPLETED, None), job
    # The pending collection's path stays withheld from the receipt until its finish, as its reads are.
    result = job["receipt"]["result"]
    assert "1 pending finish" in result["outcome"], result
    # The run stopped at that finish: the collections after it are listed as not tried, not left out.
    untried = [row for row in result["collections"] if row["status"] == served_import.NOT_TRIED]
    assert len(untried) == len(ARRIVALS) - 1 and f"{len(untried)} not tried in this run" in result["outcome"], result
    assert (result["pending"]["request_id"], result["pending"]["code"]) == (
        refused[0]["request_id"], "WRITER_FENCED"), result
    assert served_import.pending_intent(arrived) is None and served_import.stuck(arrived) is None
    assert {entry["manifest_path"] for entry in refused[0]["collections"]} <= set(store_collections(arrived))


# ----------------------------------------------------------------------------- T5, roll-forward


def holds(root, collection_id):
    """``{code: held bytes}`` of a collection's held view corrections."""
    return dict(rows(root, "SELECT code, held_bytes FROM held_candidates WHERE collection_id=? "
                           "AND kind='view-correction'", collection_id))


def rolled_forward(root, monkeypatch, path, edit, codes):
    """Import until ``path``'s finish fails after its publication, let ``edit`` change its files in that gap, let
    the store thread roll the finish forward, and wait until edit-back holds ``codes``; what ``edit`` returned."""
    failing = failing_install(monkeypatch, path)
    assert ended(root, started(root))["state"] == maintenance_jobs.COMPLETED
    assert served_import.pending_intent(root)["collections"][0]["manifest_path"] == path
    edited = edit()
    failing.clear()
    finished(root)
    marker = authority.parse_marker(root, authority.read_marker(root))
    collection_id = next(entry["collection_id"] for entry in marker["collections"] if entry["manifest_path"] == path)
    deadline = time.monotonic() + _JOB_SECONDS
    while set(holds(root, collection_id)) != codes:
        assert time.monotonic() < deadline, holds(root, collection_id)
        time.sleep(0.2)
    return collection_id, edited


def test_edits_made_while_an_import_waits_on_its_finish_are_held_after_the_finish_rolls_forward(
        arrived, monkeypatch):
    """Defect: the roll-forward of a pending import overwrites what the person changed in its files meanwhile,
    or applies it unreviewed, so an edit, a deletion, a new file or a log edit is lost or silently taken."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.COLLECTION_VIEWS_V1})
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.5)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    # Short settle windows, so edit-back acts within the test. A full pass every 2 s, not faster: a pass that
    # starts before the last one's deletion has settled forgets that deletion's settle record, so a runner
    # slower than one pass plus SETTLE_SECONDS never holds the deletion.
    monkeypatch.setattr(edit_back, "FULL_PASS_SECONDS", 2.0)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0.2)
    monkeypatch.setattr(edit_back, "INVALID_SECONDS", 0.5)
    log = arrived / Path(X3).parent / "Training Log.md"
    entries = arrived / Path(LEDGER_COLLECTION_PATH).parent / "Entries"
    added = entries / "added-by-hand.md"

    def edit_the_log():
        edited = log.read_bytes().replace(b"- Overhead Press | blue short | 12", b"- Overhead Press | blue short | 13", 1)
        log.write_bytes(edited)
        return edited

    def edit_delete_and_add_items():
        edited = (entries / "entry-0-0.md").read_bytes().replace(b"word_count: 42", b"word_count: 43")
        (entries / "entry-0-0.md").write_bytes(edited)
        (entries / "entry-0-1.md").unlink()
        new = b"---\nslug: added-by-hand\npublished_on: 2026-09-09\n---\n\nAdded by hand.\n"
        added.write_bytes(new)
        return edited, new

    with serving(arrived):
        x3, logged = rolled_forward(arrived, monkeypatch, X3, edit_the_log, {edit_back.INVALID})
        ledger, (edited, new) = rolled_forward(arrived, monkeypatch, LEDGER_COLLECTION_PATH,
                                               edit_delete_and_add_items,
                                               {edit_back.INVALID, edit_back.DELETED, edit_back.UNBOUND})

    assert holds(arrived, x3)[edit_back.INVALID] == logged
    assert log.read_bytes() != logged and b"- Overhead Press | blue short | 12" in log.read_bytes()
    held = holds(arrived, ledger)
    assert held[edit_back.INVALID] == edited and (entries / "entry-0-0.md").read_bytes() == edited
    assert (entries / "entry-0-1.md").exists()
    assert held[edit_back.UNBOUND] == new and added.read_bytes() == new


# ----------------------------------------------------------------------------- T6, the handoff


def test_a_handoff_leaves_a_pending_import_untouched_and_the_replacement_finishes_it(arrived, monkeypatch):
    """Defect: the service handoff settles the offline migration over a served import's pending intent, which
    changes the store under the finish it owes, or the replacement service never finishes it."""
    failing = failing_install(monkeypatch, WORK)
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 3600.0)
    with serving(arrived):
        assert ended(arrived, started(arrived))["state"] == maintenance_jobs.COMPLETED
        assert served_import.pending_intent(arrived)["collections"][0]["manifest_path"] == WORK
    before = store_files(arrived)

    with library_scope():
        settled = migration.settle_handoff(arrived, deadline=time.monotonic() + 30)

    assert settled["outcome"] != migration.UNSAFE, settled
    assert store_files(arrived) == before
    failing.clear()
    with serving(arrived):
        finished(arrived)
        added = owner(arrived, "plan_memory", action="add", collection=PLANNING, item=plan("After the handoff"),
                      why="plan")
    assert added["outcome"] == "committed", added
    marker = authority.parse_marker(arrived, authority.read_marker(arrived))
    assert WORK in {entry["manifest_path"] for entry in marker["collections"]}


# ----------------------------------------------------------------------------- T8, the gap record


def test_a_held_file_written_before_a_pending_finish_is_recorded_once_and_stays_until_acknowledged(
        arrived, monkeypatch, capsys, caplog):
    """Defect: a held file written while an import waits on its finish is lost without a trace, a file whose
    inode alone changed is reported as lost, or the record vanishes on restart or on acknowledgement."""
    from evermatter.public_surface import public_surface

    caplog.set_level(logging.INFO, logger=served_import.__name__)
    failing = failing_install(monkeypatch, WORK)
    with serving(arrived):
        assert ended(arrived, started(arrived))["state"] == maintenance_jobs.COMPLETED
    work = arrived / WORK
    (kept,) = sorted((work.parent / "Held").iterdir())
    added_id, added_bytes = _held(work, 2, {"action": "append", "item": {"title": "Held later"}})
    added = f"{Path(WORK).parent.as_posix()}/Held/{added_id}.md"
    same, inode = kept.read_bytes(), kept.stat().st_ino
    copy = kept.with_name("copy.tmp")
    copy.write_bytes(same)
    os.replace(copy, kept)  # the same bytes under a new inode, made while the old one still exists
    assert kept.stat().st_ino != inode
    moved = f"{Path(WORK).parent.as_posix()}/Held/{kept.name}"
    failing.clear()

    with serving(arrived):
        finished(arrived)
        preview = owner(arrived, "maintain_memory", mode=MODE, dry_run=True)
    capsys.readouterr()
    assert store_mode(arrived, "status", operator=False) == 0
    status_gaps = printed(capsys)["collection_import"]["gaps"]
    check = next(item for item in doctor.doctor(vault=str(arrived)).checks if item.id == "collection_import")
    items = attention.attention(arrived, categories=["collection_import_gaps"]).items

    wording = f"these held files were not imported; they stay on disk at {added}"
    assert [(gap["collection_id"], gap["paths"], gap["message"]) for gap in status_gaps] == [(CID, [added], wording)]
    assert wording in check.message and moved not in check.message, check
    # The connector surfaces leave each path to their egress, so no sentence names one.
    (shown,) = preview["import_gaps"]
    assert shown["collection_id"] == CID and added not in shown["message"], shown
    assert shown["message"].startswith("these held files were not imported; they stay on disk (1 file(s)")
    (item,) = items
    assert item.path == added and added not in item.reasons[0]["detail"], item
    assert (arrived / added).read_bytes() == added_bytes and (arrived / moved).read_bytes() == same
    assert [record.getMessage() for record in caplog.records if moved in record.getMessage()] == [
        f"held files whose inode alone changed, with the same bytes: {moved}"]
    assert gap_keys(arrived) == [f"{served_import.GAP}:{CID}:1"]

    with serving(arrived):
        surface = public_surface()
        listed = commands.product_commands_for("mcp")
        inspect, preview_arguments = surface.resolve(
            "inspect_memory", {"operation": served_import.OPERATION}, listed, strict=True, passthrough=frozenset(),
        )
        preview = owner(arrived, inspect.name, **preview_arguments)
        assert [gap["collection_id"] for gap in preview["import_gaps"]] == [CID]
        assert [gap["paths"] for gap in served_import.status(arrived)["gaps"]] == [[added]]
        (hint,) = [step["args"] for step in preview["next"] if step["args"].get("acknowledge_skipped")]
        manage, acknowledgement_arguments = surface.resolve(
            "manage_memory", {"operation": served_import.OPERATION, "arguments": {
                "dry_run": False, "acknowledge_skipped": True, "collection": hint["collection"],
                "plan_id": hint["plan_id"], "why": "kept on disk on purpose",
            }}, listed, strict=True, passthrough=frozenset(),
        )
        acknowledged = owner(arrived, manage.name, **acknowledgement_arguments)
        job = ended(arrived, acknowledged["run_id"])

    assert job["state"] == maintenance_jobs.COMPLETED, job
    assert gap_keys(arrived) == [f"{served_import.GAP_ACK}:{CID}:1", f"{served_import.GAP}:{CID}:1"]
    assert attention.attention(arrived, categories=["collection_import_gaps"]).items == []
    assert served_import.status(arrived)["gaps"] == []
    assert (arrived / added).read_bytes() == added_bytes and (arrived / moved).read_bytes() == same


def test_a_held_file_written_while_hold_a_checks_its_sources_is_imported_or_recorded(arrived, monkeypatch):
    """Defect: a held file written after hold A rechecks its sources is neither imported nor reported, because
    hold A notes the held folder after the recheck and the finish then finds the file unchanged."""
    recheck = served_import._recheck_live
    written = []

    def recheck_then_write(root, captured, conn, check):
        recheck(root, captured, conn, check)
        if captured.manifest.path == WORK and not written:
            written.append(_held(root / WORK, 2, {"action": "append", "item": {"title": "Held during hold A"}})[0])

    monkeypatch.setattr(served_import, "_recheck_live", recheck_then_write)
    with serving(arrived):
        assert ended(arrived, started(arrived))["state"] == maintenance_jobs.COMPLETED
        finished(arrived)

    (held_id,) = written
    added = f"{Path(WORK).parent.as_posix()}/Held/{held_id}.md"
    assert (arrived / added).is_file()
    imported = [path for (path,) in rows(arrived, "SELECT view_path FROM held_candidates WHERE collection_id=?", CID)]
    reported = [path for gap in served_import.status(arrived)["gaps"] for path in gap["paths"]]
    assert added in imported or reported == [added], (imported, reported)


def test_a_held_file_written_while_the_finish_installs_the_marker_is_imported_or_recorded(arrived, monkeypatch):
    """Defect: a held file written after the finish commits its gap records, before the marker routes the
    collection, is neither imported nor reported."""
    install = admission._install_marker
    written = []

    def write_then_install(session, token, fence_client, target, intent, current, writer):
        if intent["collections"][0]["manifest_path"] == WORK and not written:
            written.append(_held(arrived / WORK, 2, {"action": "append", "item": {"title": "Held at the finish"}})[0])
        return install(session, token, fence_client, target, intent, current, writer)

    monkeypatch.setattr(admission, "_install_marker", write_then_install)
    with serving(arrived):
        assert ended(arrived, started(arrived))["state"] == maintenance_jobs.COMPLETED
        finished(arrived)

    (held_id,) = written
    added = f"{Path(WORK).parent.as_posix()}/Held/{held_id}.md"
    assert (arrived / added).is_file()
    imported = [path for (path,) in rows(arrived, "SELECT view_path FROM held_candidates WHERE collection_id=?", CID)]
    reported = [path for gap in served_import.status(arrived)["gaps"] for path in gap["paths"]]
    assert added in imported or reported == [added], (imported, reported)


# ----------------------------------------------------------------------------- T7, the switch with collections waiting


def test_the_store_mode_migration_names_waiting_file_collections_and_the_service_then_imports_them(
        aside, vault, capsys):  # noqa: F811
    """Defect: the store-mode migration switches a vault whose file collections still wait in files, but names
    neither those collections nor the operation that moves them, so the owner cannot tell that they stay in files.
    The switch itself is not new: the migration already moved such a vault; the notice is."""
    arrive(vault, aside)
    # The file-mode service indexes what arrives; the migration verifies its staged rows against that index.
    build_indexes(vault)
    capsys.readouterr()

    assert store_mode(vault, "migrate", "--dry-run", operator=False) == 0
    previewed = printed(capsys)["file_collections"]
    assert migrate_apply(vault) == 0
    notice = printed(capsys)["file_collections"]

    assert notice == previewed
    assert sorted(notice["waiting"]) == sorted(ARRIVALS), notice
    assert "`maintenance.collections`" in notice["next"], notice
    with serving(vault):
        job = ended(vault, started(vault))
    assert job["state"] == maintenance_jobs.COMPLETED, job
    assert set(ARRIVALS) <= set(store_collections(vault))
