"""The installed service serving the S1 collection store.

OpenSpec add-collection-query-engine S1.8 and the structured-collections scenarios for
coexisting A/B/C, restart and slice rollback. Each case drives what production runs:
the owner enrols C offline with ``evermatter collections create`` and the operator
credential, ``start_server_lifecycle`` starts the service without that credential, and
``invoke_command`` is the dispatcher MCP, REST and the CLI share. No case binds a writer
or sets the preview flag, and records-summary-v1 is turned on only in this temporary
state, as the release would.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import datetime as dt
import functools
import gc
import hashlib
import io
import json
import multiprocessing
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FIXTURE_VAULT, _drain_background_threads, held_link_index_warm
from test_collection_row_references import DIARY, SITE_FIELD, SITES, diary_text, sites_text
from test_collection_store_importer import ndjson, write_source
from test_collection_store_s1_gate import (
    A_PATH,
    B_PATH,
    KEY,
    LATER,
    OTHER,
    ROW,
    _preserved,
    _published,
    _until,
    ab_bytes,
    coordinator,
    run_host,
)
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_media_store import selected_store as selected_store
from test_record_memory_query_route import _stored
from test_typed_history_generations import previous_release
from test_write_intake import _queue_listing

from evermatter import __main__ as cli
from evermatter import (
    capabilities,
    commands,
    find,
    memory_refs,
    mutation_lock,
    published_admission,
    record_governance,
    records,
    request_side,
    reserved_paths,
    save_answer,
    semantic_contract,
    serving_vault,
    state_migration,
    vault,
    write_intake,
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
    custody,
    importer,
    index_migrations,
    preview,
    replica,
    runtime,
    schema,
    snapshot,
)
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.query_indexes import folded_index
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import artifact_census, connector_boundary, egress
from evermatter.governance.principal import (
    RequestPrincipal,
    local_owner_principal,
    owner_principal,
    request_scope,
)
from evermatter.lease_coordinator import SQLiteLeaseStore

OWNER = owner_principal(surface="mcp")
DAILY = "66666666-6666-4666-8666-666666666666"
DAILY_PATH = manifest_path().replace("Work", "Daily")
SOURCE = "Knowledge Base/Evidence/service/export/rows.ndjson"
MAPPING = {"fields": {"title": "title", "count": "count"}}
ON = frozenset({capability.RECORDS_SUMMARY_V1})
OPERATOR = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
DAILY_TEXT = sqlite_text(manifest_text().replace(CID, DAILY).replace("title: Work", "title: Daily"))


def call(root, tool, **arguments):
    command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
    with request_scope(OWNER):
        return writer_lease.invoke_command(command, root, **arguments)


def append_once_served(root, collection, **arguments):
    """The first append into a collection that a served create just made.

    A loaded host can leave the create `pending`. Until its publication finishes, its collection refuses as busy
    before any write, so the append retries.
    """
    replies = []

    def appended():
        try:
            replies.append(call(root, "record_memory", action="append", collection=collection, **arguments))
        except OpError as error:
            if error.code != "COLLECTION_STORE_BUSY":
                raise
            return False
        return True

    _until(appended, seconds=60)
    return replies[0]


def operational(reply):
    """The operational receipt of a write reply, which only ``response_detail="full"`` carries."""
    return reply["diagnostics"]["operational"]


def imported(root, collection=CID, **request):
    return call(root, "record_memory", action="import", collection=collection, import_request=request)


def titles(root, collection):
    return sorted(row["title"] for row in call(root, "record_memory", action="query", collection=collection)["rows"])


def journal_rows(tmp_path):
    path = tmp_path / "logs" / "mutations.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _retitle(root, path, title):
    """Give a file Records collection another title, through its owner's revise."""
    import yaml

    front, body, _ = vault.parse_frontmatter((root / path).read_text(), strict=True)
    guards = call(root, "record_memory", action="inspect", collection=path)["lifecycle_guards"]
    call(root, "record_memory", action="revise", collection=path, why="retitle", **guards,
         manifest_text="---\n" + yaml.safe_dump({**front, "title": title}, sort_keys=False) + "---\n" + body)


def busy_total():
    from evermatter import metrics

    return sum(counter["value"] for counter in metrics.snapshot()["counters"]
               if counter["name"] == "evermatter_mutation_busy_total")


def store_meta(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return dict(reader.execute("SELECT key,value FROM store_meta"))


def refused(work, code=capability.UNAVAILABLE):
    with pytest.raises((OpError, collections.CollectionError, CollectionStoreError)) as error:
        work()
    assert error.value.code == code, error.value


def _coordinator_unreachable(client):
    """A lease coordinator that refuses every connection, so the store cannot open."""
    raise writer_lease._coordinator_unavailable_error(ConnectionRefusedError("connection refused"))


def test_a_withheld_selection_without_a_service_is_indistinguishable_from_missing(service):
    """Routing must not disclose marker ownership before collection visibility is checked."""
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_rule, write_scope

    root = service.root
    service.stop()
    write_scope(root, paths="Records/**")
    write_rule(root, ceiling=0)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    before = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*.md")}
    errors = []
    with request_scope(GUEST):
        for selector in (CID, "99999999-9999-4999-8999-999999999999"):
            with pytest.raises((OpError, collections.CollectionError, CollectionStoreError)) as error:
                writer_lease.invoke_command(command, root, action="append", collection=selector,
                                            item={"title": "Proposal"}, why="capture")
            errors.append((error.value.code, error.value.message if isinstance(error.value, OpError) else error.value.reason))
    assert errors[0] == errors[1] and errors[0][0] == "COLLECTION_NOT_FOUND"
    refused(lambda: call(root, "record_memory", action="append", collection=CID,
                         item={"title": "Proposal"}, why="capture"), "COLLECTION_STORE_UNAVAILABLE")
    assert {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*.md")} == before


def test_the_owners_inventory_names_a_store_collection_that_no_service_serves(tmp_path, monkeypatch):
    """Defect: the release pass withheld every path that the store owns while no service served it, the store
    collection's manifest included, so the owner's inventory through a tool named neither the collection nor an
    error."""
    from test_governance_egress import SCOPE_ID, write_scope

    root = _served_vault(tmp_path, monkeypatch)
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", manifest_path(), why="new store collection") == 0
        inventory = call(root, "record_memory", action="inspect")
        with request_scope(OWNER):
            leaf = record_governance.inventory_collections(root)
            again = egress.postfilter("record_memory", inventory, root)  # the MCP layer's second pass
        with request_scope(RequestPrincipal(audience_id="external-agent", surface="mcp")):
            other = egress.postfilter("record_memory", leaf, root)
        # The owner reaches the vault through a connector whose boundary denies one scope: first a scope that holds
        # the collection, then one that does not.
        limited = {}
        for denied in (manifest_path().rsplit("/", 1)[0] + "/**", "Elsewhere/**"):
            write_scope(root, paths=denied)
            with request_scope(local_owner_principal(surface="mcp")), monkeypatch.context() as boundary:
                boundary.setattr(connector_boundary, "snapshot", lambda *_args, **_kwargs: connector_boundary.Snapshot(
                    revision="fixture", default_denied_scope_ids=frozenset({SCOPE_ID}), clients=(), capture_paths=(),
                ))
                found = record_governance.inventory_collections(root)
                limited[denied] = egress.postfilter("record_memory", found, root)["unreadable_manifests"]

    assert [(row["path"], row["error_code"]) for row in inventory["unreadable_manifests"]] == [
        (manifest_path(), "COLLECTION_STORE_UNAVAILABLE")]
    assert again == inventory
    # Anyone else hears that the collection is absent, and so does the owner whose boundary leaves it out; the owner
    # whose boundary holds it still hears that no service serves it.
    assert other["unreadable_manifests"] == []
    assert list(limited.values()) == [[], inventory["unreadable_manifests"]]


@pytest.mark.parametrize("ceiling", [0, 99])
def test_an_unserved_notice_cannot_restore_a_tombstone_or_escape_an_owner_rule(tmp_path, monkeypatch, ceiling):
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance import lifecycle, policy

    root = _served_vault(tmp_path, monkeypatch)
    with coordinator(tmp_path / "coordinator.sqlite"), request_scope(OWNER):
        assert offline_create(root, tmp_path / "c.md", manifest_path(), why="new store collection") == 0
        sent = record_governance.inventory_collections(root)
        assert egress.postfilter("record_memory", sent, root)["unreadable_manifests"]
        with monkeypatch.context() as deleted:
            deleted.setattr(lifecycle, "tombstoned_paths", lambda _: frozenset({manifest_path()}))
            assert not egress.postfilter("record_memory", sent, root)["unreadable_manifests"]

        access_file = root / "Knowledge Base" / "_access.yaml"
        access_file.write_text("excluded:\n  - Records\n", encoding="utf-8")
        try:
            assert not egress.postfilter("record_memory", sent, root)["unreadable_manifests"]
            assert not record_governance.inventory_collections(root)["unreadable_manifests"]
        finally:
            access_file.unlink()
        write_scope(root, paths="**")
        # Each case starts cold. A previous valid rule would stay active after a failed compile.
        write_rule(root, audience="owner", ceiling=ceiling)
        assert policy.load(root).blocked is (ceiling == 99)
        assert not egress.postfilter("record_memory", sent, root)["unreadable_manifests"]


def test_an_unserved_collection_notice_scrubs_its_manifest_path(tmp_path, monkeypatch):
    from test_governance_postfilter import AWS_KEY

    from evermatter.governance import scrubber

    root = _served_vault(tmp_path, monkeypatch)
    path = manifest_path().replace("/Work/", f"/{AWS_KEY}/")
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", path, why="new store collection") == 0
        inventory = call(root, "record_memory", action="inspect")

    assert AWS_KEY not in str(inventory)
    assert scrubber.NOTICE in inventory["unreadable_manifests"][0]["path"]


@pytest.mark.parametrize(("boundary_holds_the_page", "told"), [(False, False), (True, True)])
def test_the_owner_hears_that_the_store_withheld_a_page_inside_its_connector_boundary(
    tmp_path, monkeypatch, boundary_holds_the_page, told,
):
    """Defect: an owner whose connector boundary denied any scope never heard that the store refused a command and
    withheld its pages, also when the command named a page inside the boundary, so the page read as missing."""
    from test_governance_egress import SCOPE_ID, write_scope

    root = _served_vault(tmp_path, monkeypatch)
    page = manifest_path().rsplit("/", 1)[0] + "/Entries/entry.md"
    write_scope(root, paths="Elsewhere/**" if boundary_holds_the_page else manifest_path().rsplit("/", 1)[0] + "/**")
    with (request_scope(local_owner_principal(surface="mcp")), published_admission.deciding([page, "Notes/Visible.md"]),
          monkeypatch.context() as boundary):
        boundary.setattr(connector_boundary, "snapshot", lambda *_args, **_kwargs: connector_boundary.Snapshot(
            revision="fixture", default_denied_scope_ids=frozenset({SCOPE_ID}), clients=(), capture_paths=(),
        ))
        class Offline:
            @staticmethod
            def read_beside(*_args, **_kwargs):
                raise CollectionStoreError("COLLECTION_STORE_UNAVAILABLE", "the store refused")

        boundary.setattr(runtime, "projection_route", lambda _root, path: Offline if path == page else None)
        assert preview.presentation_label(root, page) == (True, None)

        assert preview.pages_unavailable(root) is told


def test_public_progress_review_compares_file_intent_with_canonical_outcomes(service):
    """A review must reach canonical rows even when its Planning selector lives in files."""
    import yaml
    from test_plan_progress_review import _committed

    root = service.root
    front, body, _ = vault.parse_frontmatter(sqlite_text(), strict=True)
    front["views"] = {"observed": {"query": {"filters": []}}}
    guards = call(root, "record_memory", action="inspect", collection=CID)["lifecycle_guards"]
    call(root, "record_memory", action="revise", collection=CID,
         manifest_text="---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n" + body,
         why="declare the observed outcome view", **guards)

    file_front, file_body, _ = vault.parse_frontmatter((root / B_PATH).read_text(), strict=True)
    file_front["item_schema"]["fields"]["progress_evidence"] = {"type": "array", "items": {"type": "object"}}
    guards = call(root, "plan_memory", action="inspect", collection=B_PATH)["lifecycle_guards"]
    call(root, "plan_memory", action="revise", collection=B_PATH,
         manifest_text="---\n" + yaml.safe_dump(file_front, sort_keys=False) + "---\n" + file_body,
         why="declare the progress binding", **guards)
    call(root, "plan_memory", action="add", collection=B_PATH,
         item=_committed("File intent with canonical outcome", [
             {"collection": f"exomem://memory/{CID}", "role": "progress", "view": "observed"},
         ]), why="link observed work without completing the intention")
    before = store_meta(root)[schema.META_COMMIT_SEQ]
    intent_before = call(root, "plan_memory", action="query", collection=B_PATH)["snapshot"]

    for selector in (B_PATH, None):
        result = call(root, "review_memory", mode="plan-progress", **({"path": selector} if selector else {}))
        assert result["collections_scanned"] == 1
        assert result["collections_unavailable"] == 0
        assert result["items_reviewed"] == 1
        assert result["bindings_executed"] == 1
        assert result["items"][0]["evidence"][0]["observed"]["matched"] == 1
        assert result["items"][0]["intent"]["status"] == "active"

    assert store_meta(root)[schema.META_COMMIT_SEQ] == before
    assert call(root, "plan_memory", action="query", collection=B_PATH)["snapshot"] == intent_before


@dataclass
class Service:
    root: Path
    manager: writer_lease.LeaseManager

    def stop(self, *, deadline=None):
        server = runtime._SERVERS.get(self.root)
        try:
            if deadline is None:
                self.manager.close()
            else:
                self.manager.close(deadline=deadline)
        finally:
            # Even a failed flush stops this manager. Never retry its close after fixture teardown.
            if self.manager._stop.is_set():
                atexit.unregister(self.manager.close)
            if server is not None:
                server.thread.join(10)
            writer_lease._MANAGERS.pop(self.manager.config, None)


def offline_create(root, manifest_file, path, *, why):
    """The owner's `evermatter collections create`, with the operator credential in its own shell."""
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, "operator")
        shell.setenv("EVERMATTER_VAULT_PATH", str(root))
        return cli._collections_main(["create", "--vault", str(root), "--manifest-path", path,
                                      "--manifest-file", str(manifest_file), "--why", why])


def _served_vault(tmp_path, monkeypatch, c_text=None):
    """A/B in files and the service's environment, before the owner enrols summary C (`c_text` replaces its manifest)."""
    root = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(OPERATOR, raising=False)
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")  # what makes it a vault to the service
    (root / "Knowledge Base/log.md").write_text("# Activity\n")
    state_migration.require_vault_state_ready(root)  # a vault the service has already served: its state is ready
    for path, profile, cid in ((A_PATH, "records", KEY), (B_PATH, "planning", OTHER)):
        records.create_collection(root, path, manifest_text(profile).replace(CID, cid),
                                  why="file fixture", scaffold=True)
    for name, value in {
        "EVERMATTER_VAULT_PATH": str(root), "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "gate", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease", "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease-service"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
    }.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "c.md").write_text(c_text or sqlite_text())
    # Only a release that enables the slice enrols a vault and serves its summary collection C.
    monkeypatch.setattr(capability, "RELEASED", ON)
    return root


def _acknowledged_before_head_checks(monkeypatch):
    """Hold each head check of a routine create (D11) while it would answer that the head is still owed, until the
    renewer has had a head acknowledged that covers the commit or its last store renewal failed.

    A create asks the renewer for that renewal and never waits for it, so without this hold a reply that a test reads
    as confirmed, or as uncertain in an outage, would depend on which thread runs first.
    """
    confirm = admission.confirm_pending_create

    def acknowledged(runtime, binding, **options):
        if runtime is not None:
            manager = runtime.manager

            def settled():
                return manager._store_renewal_failed or admission._head_standing(
                    runtime, binding, manager.acknowledged_store_head()) != "owed"

            # Under the per-test timeout: the renewer's own schedule renews within one interval.
            _until(settled, seconds=30)
        return confirm(runtime, binding, **options)

    monkeypatch.setattr(admission, "confirm_pending_create", acknowledged)


@pytest.fixture
def service(tmp_path, monkeypatch, request):
    """A/B in files, summary C enrolled offline by the owner, then the service started without the operator
    credential, all under a release that enables records-summary-v1. A test replaces C's manifest by
    parametrizing `service` indirectly with the text."""
    _acknowledged_before_head_checks(monkeypatch)
    root = _served_vault(tmp_path, monkeypatch, getattr(request, "param", None))
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", manifest_path(), why="new store collection") == 0
        started = Service(root, writer_lease.start_server_lifecycle())
        try:
            _until(lambda: started.manager.status().get("collection_store", {}).get("status") == "admitted")
            assert call(root, "record_memory", action="append", collection=CID, item={"title": "Canonical"},
                        item_key=ROW, why="first row")["outcome"] == "committed"
            yield started
        finally:
            if not started.manager._stop.is_set():
                started.stop()


@pytest.fixture
def original_service(vault, source_schema, selected_store, tmp_path, monkeypatch):  # noqa: F811
    """Serve a selected collection beside an enrolled Source with an evicted encrypted original."""
    import shutil

    from test_media_store import _offload

    from evermatter import add, indexes, media_replicas, media_store

    root = _served_vault(tmp_path / "served", monkeypatch)
    shutil.copytree(vault / "Knowledge Base/_Schema", root / "Knowledge Base/_Schema", dirs_exist_ok=True)
    (root / "Knowledge Base/Sources").mkdir()
    (root / "Knowledge Base/Sources/index.md").write_text(
        f"# Sources\n\n{indexes.SOURCES_BY_TYPE_HEADER}\n\n{indexes.SOURCES_RECENT_HEADER}\n")
    (root / "Knowledge Base/index.md").write_text("# Knowledge Base\n")
    selected_store[1].write_text(json.dumps({"vaults": {str(root): selected_store[0]}}))
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":["archive"]}')
    with coordinator(tmp_path / "original-coordinator.sqlite"):
        assert offline_create(root, tmp_path / "served/c.md", manifest_path(), why="new store collection") == 0
        started = Service(root, writer_lease.start_server_lifecycle())
        try:
            _until(lambda: runtime.served(root))
            expected = b"An encrypted original retained for a selected collection.\n"
            with request_scope(OWNER), started.manager.mutation_guard(root):
                saved = add.add(root, source_schema, title="Original observation", content="", source_type="session",
                    artifact=add.SourceArtifact(io.BytesIO(expected), "transcript.txt", "text/plain"),
                    source_identity={"system": "archive", "record_id": "observation", "revision": "one"})
            path = root / saved.artifact_path
            _offload(root, path)
            media_replicas.confirm_key_export(root)
            assert media_store.evict(root, path)
            yield started, saved.ref, path, expected, saved.path
        finally:
            try:
                if not started.manager._stop.is_set():
                    started.stop()
            finally:
                atexit.unregister(started.manager.close)


def test_an_upgraded_service_migrates_its_fenced_store_from_the_previous_schema_and_stays_writable(
        tmp_path, monkeypatch):
    """A release that bumps the store schema must let its writer migrate a store the previous release fenced.

    Readers refuse a store below the current schema until its writer migrates it, so a writer that
    needs a reader to attach the store never acquires the fenced lease, and every write refuses.
    """
    root = _served_vault(tmp_path, monkeypatch)
    with coordinator(tmp_path / "coordinator.sqlite"):
        with monkeypatch.context() as previous:
            previous_release(previous)
            assert offline_create(root, tmp_path / "c.md", manifest_path(), why="new store collection") == 0
        with closing(sqlite3.connect(connection.store_path(root))) as raw:
            assert schema.schema_version(raw) == 10
        # The previous release's worker still holds the lease while the upgraded one starts, as in a handoff.
        previous_worker = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env(
            {**os.environ, "EVERMATTER_WRITER_LEASE_REPLICA_ID": "previous-worker"}))
        held = previous_worker.acquire(collection_store_capability=writer_lease.COLLECTION_STORE_CAPABILITY)
        assert held.granted
        started = Service(root, writer_lease.start_server_lifecycle())
        try:
            _until(lambda: runtime.served(root))
            refused(lambda: call(root, "record_memory", action="append", collection=CID,
                                 item={"title": "During handoff"}, why="the previous worker still writes"),
                    "WRITER_LEASE_REQUIRED")
            with closing(sqlite3.connect(connection.store_path(root))) as raw:
                assert schema.schema_version(raw) == 10  # only the lease holder migrates
            previous_worker.release(held.fencing_token)
            assert call(root, "record_memory", action="append", collection=CID, item={"title": "After upgrade"},
                        item_key=ROW, why="first row after the upgrade")["outcome"] == "committed"
            assert titles(root, CID) == ["After upgrade"]
            assert call(root, "record_memory", action="append", collection=KEY, item={"title": "File row"},
                        why="file collection after the upgrade")["outcome"] == "committed"
        finally:
            started.stop()
    with closing(sqlite3.connect(connection.store_path(root))) as raw:
        assert schema.schema_version(raw) == schema.SCHEMA_VERSION


def test_first_offline_collection_creation_preserves_trashed_declarations(tmp_path, monkeypatch):
    """A recoverable declaration in trash cannot block enrollment of a new store."""
    root = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")
    state_migration.require_vault_state_ready(root)
    trashed = root / "Knowledge Base/_trash/2026-01-01/removed/_collection.md"
    trashed.parent.mkdir(parents=True)
    original = sqlite_text().encode()
    trashed.write_bytes(original)
    source = tmp_path / "manifest.md"
    source.write_bytes(original)
    for name, value in {
        "EVERMATTER_VAULT_PATH": str(root), "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "gate", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease", "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(capability, "RELEASED", ON)
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, source, manifest_path(), why="first store collection") == 0
    marker = authority.parse_marker(root, authority.read_marker(root))
    assert [entry["collection_id"] for entry in marker["collections"]] == [CID]
    assert trashed.read_bytes() == original


def test_an_offline_create_after_a_retire_enrols_the_next_fence_generation(tmp_path, monkeypatch):
    """Defect: a vault whose earlier store fence was retired can never move to the store again,
    because its first create cuts from generation 0 and refuses the retired generation."""
    root = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")
    state_migration.require_vault_state_ready(root)
    source = tmp_path / "manifest.md"
    source.write_text(sqlite_text())
    for name, value in {
        "EVERMATTER_VAULT_PATH": str(root), "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "gate", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease", "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(capability, "RELEASED", ON)
    # The vault's earlier store was enrolled at generation 1, then retired when it went back to files.
    leases = SQLiteLeaseStore(tmp_path / "coordinator.sqlite")
    earlier = {"capability": "collections-store-v1", "store_id": "77777777-7777-4777-8777-777777777777"}
    leases.transition_collection_store_fence("gate", expected_generation=0, **earlier)
    leases.retire_collection_store_fence("gate", expected_generation=1, **earlier)
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, source, manifest_path(), why="back to the store") == 0
    marker = authority.parse_marker(root, authority.read_marker(root))
    assert marker["collection_store_fence"]["generation"] == 2
    assert leases.collection_store_fence("gate") == {
        "capability": "collections-store-v1", "enrolled": True, "store_id": marker["store_id"], "generation": 2}


def test_nested_archive_declarations_retain_file_source_ownership(tmp_path):
    """A live declaration in a nested archive still owns its source outside that directory."""
    root = tmp_path / "vault"
    path = "Knowledge Base/Records/_archive/Declared/_collection.md"
    source = "Knowledge Base/Records/Work/Items"
    manifest = root / path
    manifest.parent.mkdir(parents=True)
    manifest.write_text(manifest_text().replace("source: Items", "source: " + source))
    assert collections.load_manifest(root, path).storage.source == source
    proposed = {"manifest_path": DAILY_PATH, "source_path": source, "layout": "markdown-items"}
    refused(lambda: authority.require_new_file_ownership(root, None, proposed),
            "COLLECTION_STORE_MARKER_CONFLICT")


def test_the_service_startup_gate_admits_the_mixed_vault(service):
    """Defect: the installed service refuses to start on a vault whose marker routes C to the store."""
    state_migration.require_vault_state_ready(service.root)


def test_a_busy_consistency_read_does_not_cost_a_publication_interval(tmp_path, monkeypatch, caplog):
    """A brief read must not delay an unstarted replica publication for a full minute."""
    root = _served_vault(tmp_path, monkeypatch)
    caplog.set_level("DEBUG", logger="evermatter.mutation_lock")
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", manifest_path(), why="store fixture") == 0
        with monkeypatch.context() as timing:
            # Keep scheduling out of setup; restore the normal timers while the read holds the boundary.
            timing.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 3600)
            timing.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 3600)
            started = Service(root, writer_lease.start_server_lifecycle())
            try:
                _until(lambda: started.manager.status().get("collection_store", {}).get("status") == "admitted")
                assert call(root, "record_memory", action="append", collection=CID,
                            item={"title": "Published after the read"}, item_key=LATER,
                            why="publication fixture")["outcome"] == "committed"

                def views_ready():
                    with closing(connection.open_reader(connection.store_path(root))) as reader:
                        return reader.execute(
                            "SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1"
                        ).fetchone() is None

                _until(views_ready)
                with started.manager.consistency_guard(root, operation="publication-test-read"):
                    timing.undo()
                    # Synchronize on a real publisher refusal; durable replica data is the outcome below.
                    _until(lambda: any(
                        getattr(record, "event", None) == "mutation_lock_refused"
                        and record.threadName == "exomem-collection-replica"
                        and getattr(record, "fields", {}).get("operation") == "publication-test-read"
                        for record in caplog.records
                    ))
                _published(SimpleNamespace(meta=lambda: store_meta(root)))
                with closing(connection.open_reader(replica.replica_path(root))) as reader:
                    assert reader.execute(
                        "SELECT COUNT(*) FROM items WHERE item_key=?", (LATER,)
                    ).fetchone() == (1,)
            finally:
                timing.undo()
                started.stop()


def test_the_service_serves_c_from_its_own_session_and_keeps_a_and_b_in_files(service, monkeypatch):
    """Defect: the installed service never opens its store, so C refuses or reads its views as
    files; A/B rows reach the store or C traffic changes A/B bytes; or the in-service owner
    route refuses SERVICE_ACTIVE or drops the owner's acknowledgement of skipped changes; or an
    inventory lists C's generated view as a file collection."""
    root = service.root
    # A slow runner can publish the fixture's row before the next write; the next write then waits out
    # the 60 s window and the publisher never settles inside the test's wait.
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "File row"},
                item_key=ROW, why="file write")["outcome"] == "committed"
    before = ab_bytes(root)
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "Through the service"},
                item_key=LATER, why="service write")["outcome"] == "committed"
    assert titles(root, CID) == ["Canonical", "Through the service"]
    assert titles(root, KEY) == ["File row"]
    assert ab_bytes(root) == before
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert reader.execute("SELECT collection_id,COUNT(*) FROM items GROUP BY 1").fetchall() == [(CID, 2)]
    inspected = call(root, "record_memory", action="inspect", collection=CID)
    # The MCP layer's second egress pass runs on its own thread, as this test does,
    # and serves the inspection only to the principal the store admitted it for.
    with request_scope(OWNER):
        assert egress.postfilter("record_memory", inspected, root) == inspected
    with request_scope(RequestPrincipal(audience_id="external-agent", surface="mcp")):
        refused(lambda: egress.postfilter("record_memory", inspected, root), "COLLECTION_NOT_FOUND")
    inventory = call(root, "record_memory", action="inspect")
    assert {row["collection_id"]: row["committed"] for row in inventory["collections"]} == {KEY: 1, CID: 2}
    assert inventory["unreadable_manifests"] == []
    with request_scope(OWNER):  # no store bound, as in a process that does not serve the vault
        unserved = record_governance.inventory_collections(root)
        discovered, _ = collections.discover_collections_with_errors(root)
    assert CID not in {manifest.collection_id for manifest in discovered}
    assert [row["collection_id"] for row in unserved["collections"]] == [KEY]
    assert [(row["path"], row["error_code"]) for row in unserved["unreadable_manifests"]] == [
        (manifest_path(), "COLLECTION_STORE_UNAVAILABLE")]
    _published(SimpleNamespace(meta=lambda: store_meta(root)))  # the off-ack publisher settles first
    preview = call(root, "maintain_memory", mode="collections-store-adopt-local")
    # The acknowledgement reaches the route, which keeps it for the reconcile step.
    refused(lambda: call(root, "maintain_memory", mode="collections-store-adopt-local", apply=True,
                         plan_id=preview["plan_id"], why="acknowledge", acknowledge_skipped=True),
            "COLLECTION_STORE_ACKNOWLEDGE_UNAVAILABLE")
    assert call(root, "maintain_memory", mode="collections-store-adopt-local", apply=True,
                plan_id=preview["plan_id"], why="nothing to adopt")["status"] == "in_sync"


def test_structured_files_maintenance_reaches_a_store_collection_through_the_service(service):
    """Defect: maintain_memory structured-files on a store collection runs unbound in the service,
    falls back to file collections and answers COLLECTION_NOT_FOUND."""
    # The store writer answers for its collection: summary C keeps one aggregate view, not one per item.
    with pytest.raises(collections.CollectionError, match="UNSUPPORTED_STORAGE"):
        call(service.root, "maintain_memory", mode="structured-files", collection=CID)
    with pytest.raises(collections.CollectionError, match="UNSUPPORTED_STORAGE"):
        call(service.root, "maintain_memory", mode="structured-files", collection=CID, apply=True,
             plan_id="0" * 64, source_snapshot="0" * 64, why="apply reaches the store writer")


def test_a_remote_adopt_local_apply_succeeds_while_the_service_runs_and_a_remote_export_apply_does_not(service):
    """Defect: a remote client cannot apply the reviewed adopt-local plan to the service it talks to
    and is sent to the host, where the CLI refuses while the service runs; or a remote export apply
    stops short of the host and reaches the offline-only route."""
    root = service.root
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=("maintain_memory",)
    )

    def remote(**arguments):
        with capabilities.active_surface(descriptor):
            return call(root, "maintain_memory", **arguments)

    found = SimpleNamespace(root=root, meta=lambda: store_meta(root))
    _published(found)
    path = replica.replica_path(root)
    path.write_bytes(path.read_bytes() + b"\0")  # another copy published over this host's replica
    _preserved(found)
    preview = remote(mode="collections-store-adopt-local")
    applied = remote(mode="collections-store-adopt-local", apply=True, plan_id=preview["plan_id"],
                     why="adopt over the remote surface")

    assert (preview["step"], applied["status"]) == ("adopt-local", "adopted"), applied.get("reason")
    refused(lambda: remote(mode="collections-store-export", apply=True, plan_id="reviewed", why="export"),
            "MAINTENANCE_REQUIRES_CLI")


def test_an_adoption_leaves_every_view_readable_by_its_owner(service):
    """Defect: an adoption starts a new store instance and rewrites no view. The release proof
    wanted the render under the new instance, so every view was withheld from every caller, the
    owner included, until a row change rendered it again."""
    root = service.root
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=("maintain_memory",)
    )

    def views():
        # History pages carry no instance stamp, so an adoption cannot strand them.
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return dict(reader.execute("SELECT path,state FROM projection_state WHERE kind!='history'"))

    found = SimpleNamespace(root=root, meta=lambda: store_meta(root))
    _published(found)
    _until(lambda: views() and set(views().values()) == {"current"})
    before = store_meta(root)[schema.META_INSTANCE_ID]
    path = replica.replica_path(root)
    path.write_bytes(path.read_bytes() + b"\0")  # another copy published over this host's replica
    _preserved(found)
    with capabilities.active_surface(descriptor):
        preview = call(root, "maintain_memory", mode="collections-store-adopt-local")
        applied = call(root, "maintain_memory", mode="collections-store-adopt-local", apply=True,
                       plan_id=preview["plan_id"], why="adopt the copy this host holds")
    assert applied["status"] == "adopted", applied.get("reason")
    assert store_meta(root)[schema.META_INSTANCE_ID] != before

    for view in views():
        assert call(root, "read_memory", path=view)["path"] == view


def test_records_summary_v1_gates_summary_create_import_and_query_until_released(
        service, tmp_path, monkeypatch, capsys):
    """Defect: the service creates, imports into or answers a summary collection before the release
    enables records-summary-v1, a disabled summary route answers as empty, the gate also stops the
    file collections, an unenrolled vault's summary create needs no operator step, the offline
    create runs beside the service or enrols an items-mode collection in the store, or the offline
    create enrols a vault the release keeps dark."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", frozenset())
    write_source(root, ndjson({"title": f"Row {i}", "count": i} for i in range(3)), SOURCE)
    marker = authority.read_marker(root)
    unreleased = tmp_path / "unreleased"
    (unreleased / "Knowledge Base/_Schema").mkdir(parents=True)
    (tmp_path / "items.md").write_text(manifest_text().replace(CID, DAILY))
    assert offline_create(unreleased, tmp_path / "items.md", DAILY_PATH, why="before the release") == 1
    assert capability.UNAVAILABLE in capsys.readouterr().err
    assert authority.read_marker(unreleased) is None and not connection.store_path(unreleased).exists()

    def create_daily(vault=root):
        return call(vault, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                    why="summary")

    refused(create_daily)
    refused(lambda: imported(root, mode="preview", source_ref=SOURCE, format="ndjson", mapping=MAPPING))
    refused(lambda: titles(root, CID))
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "File row"},
                item_key=ROW, why="file write")["outcome"] == "committed"
    assert authority.read_marker(root) == marker and titles(root, KEY) == ["File row"]
    monkeypatch.setattr(capability, "RELEASED", ON)
    plain = tmp_path / "plain"
    (plain / "Knowledge Base/_Schema").mkdir(parents=True)
    refused(lambda: create_daily(plain), "COLLECTION_STORE_ENROLLMENT_REQUIRED")
    assert offline_create(root, tmp_path / "items.md", DAILY_PATH, why="items mode") == 1
    assert "SQLITE_STORAGE_REQUIRED" in capsys.readouterr().err
    (tmp_path / "daily.md").write_text(DAILY_TEXT)
    assert offline_create(root, tmp_path / "daily.md", DAILY_PATH, why="beside the service") == 1
    assert "COLLECTION_STORE_SERVICE_ACTIVE" in capsys.readouterr().err
    created = create_daily()
    assert authority.selected_entry(root, authority.parse_marker(root, authority.read_marker(root)), DAILY), created
    assert call(root, "record_memory", action="append", collection=DAILY, item={"title": "Daily row"},
                why="summary write")["outcome"] == "committed"
    assert titles(root, DAILY) == ["Daily row"]
    typed = call(root, "record_memory", action="query", collection=DAILY, query={"version": 1, "select": ["title"]})
    assert _stored(typed["rows"]) == [{"title": "Daily row"}]
    preview = imported(root, DAILY, mode="preview", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
    assert preview["rows"]["valid"] == 3
    monkeypatch.setattr(capability, "RELEASED", frozenset())
    refused(lambda: titles(root, DAILY))
    refused(lambda: call(root, "record_memory", action="inspect", collection=DAILY))
    inventory = call(root, "record_memory", action="inspect")
    assert DAILY not in {row["collection_id"] for row in inventory["collections"]}
    assert (DAILY_PATH, capability.UNAVAILABLE) in {
        (row["path"], row["error_code"]) for row in inventory["unreadable_manifests"]}
    assert titles(root, KEY) == ["File row"]


def test_global_inspection_rechecks_rows_and_permissions_without_a_projection_refresh(service):
    """Shared inspection work must not retain a prior request's row or audience decisions."""
    from test_collection_claims import _write_observation
    from test_governance_egress import _external, write_rule, write_scope

    from evermatter import due_state

    root = service.root
    observed = "77777777-7777-4777-8777-777777777777"
    observed_path = manifest_path().replace("Work", "Observed")
    observed_text = sqlite_text(manifest_text().replace(CID, observed).replace("title: Work", "title: Observed")
                                 .replace("lifecycle: active\n",
                                          "lifecycle: active\nclaims:\n  match: {tags: [subscriptions]}\n"))
    call(root, "record_memory", action="create", manifest_path=observed_path,
         manifest_text=observed_text, why="observed routing")
    for key, title in ((ROW, "First"), (OTHER, "Second")):
        call(root, "record_memory", action="append", collection=observed, item_key=key,
             item={"title": title}, why="first rows")
    daily_text = DAILY_TEXT.replace("lifecycle: active\n",
                                    "lifecycle: active\nclaims:\n  match: {tags: [inventories]}\n")
    call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
         manifest_text=daily_text, why="declared routing")
    call(root, "record_memory", action="append", collection=KEY,
         item={"title": "File row"}, item_key=ROW, why="coexisting file collection")
    observation, observation_ref = _write_observation(root)
    other_observation = observation.replace("account-observation", "device-observation")
    (root / other_observation).write_text((root / observation).read_text()
        .replace("44444444-4444-4444-8444-444444444444", "55555555-5555-4555-8555-555555555555")
        .replace("account", "device").replace("Account", "Device")
        .replace("subscriptions", "inventories").replace("ubscription", "nventory"))
    server = runtime._SERVERS[root]
    with request_scope(OWNER):
        server.call(lambda: due_state.reconcile(root, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)))
    projection = due_state.state_path(root)
    original_projection = projection.read_bytes()

    inventory = call(root, "record_memory", action="inspect")
    rows = {row["collection_id"]: row for row in inventory["collections"]}
    assert set(rows) == {KEY, CID, DAILY, observed}
    assert {key: (row["committed"], row["unreflected"]) for key, row in rows.items()} == {
        KEY: (1, None), CID: (1, None), DAILY: (0, 1), observed: (2, 1),
    }
    coverage = call(root, "record_memory", action="inspect", collection=observed)["coverage"]
    assert coverage["unreflected_refs"] == [observation_ref]

    # One row and the observation itself are withheld.
    write_scope(root, paths=observation.removeprefix("Knowledge Base/"))
    scope = root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [exomem://record/{observed}/{OTHER}]\n")
    write_rule(root, ceiling=0)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    with request_scope(_external()):
        hidden = writer_lease.invoke_command(command, root, action="inspect")
    hidden_row = next(row for row in hidden["collections"] if row["collection_id"] == observed)
    assert (hidden_row["committed"], hidden_row["unreflected"]) == (1, 0)
    write_rule(root, ceiling=6)
    with request_scope(_external()):
        released = writer_lease.invoke_command(command, root, action="inspect")
    released_row = next(row for row in released["collections"] if row["collection_id"] == observed)
    assert (released_row["committed"], released_row["unreflected"]) == (2, 1)
    assert projection.read_bytes() == original_projection

    (root / other_observation).unlink()
    with request_scope(OWNER):
        server.call(lambda: due_state.reconcile(root))
    assert projection.read_bytes() != original_projection
    replaced = call(root, "record_memory", action="inspect")
    assert next(row for row in replaced["collections"] if row["collection_id"] == DAILY)["unreflected"] == 0


def test_expired_due_refresh_keeps_the_request_principal_and_canonical_ownership(service, monkeypatch):
    """File-backed routing under the service coordinator keeps the original audience and canonical read scope."""
    from test_collection_claims import _write_observation
    from test_governance_egress import _external

    from evermatter import due_state
    from evermatter.collection_store import ownership
    from evermatter.governance.principal import current_principal

    root = service.root
    # The routing collection is one that stays in files: a create now makes a store collection.
    claimed = manifest_text().replace(CID, KEY).replace("lifecycle: active\n",
        "lifecycle: active\nclaims:\n  match: {tags: [subscriptions]}\n")
    guards = call(root, "record_memory", action="inspect", collection=KEY)["lifecycle_guards"]
    call(root, "record_memory", action="revise", collection=KEY, manifest_text=claimed, why="declared routing",
         **guards)
    observation, _ref = _write_observation(root)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    with request_scope(OWNER):
        runtime._SERVERS[root].call(lambda: due_state.reconcile(root, now=now))
    due_state.reset_serve_cache()
    guest = _external()
    with request_scope(guest):
        before = due_state.served_entries(root, now=now, principal=guest)
    assert any(row["path"] == observation for row in before)
    real = due_state._served_entries_uncached
    observed = []
    workers = []

    def rebuilding(*args, **kwargs):
        rows = real(*args, **kwargs)
        if threading.current_thread().name == "exomem-due-state-serve-refresh":
            observed.append((current_principal(), ownership._READ.get() is not None, rows[0]))
            workers.append(threading.current_thread())
        return rows

    monkeypatch.setattr(due_state, "_served_entries_uncached", rebuilding)
    monkeypatch.setattr(due_state, "_SERVE_CACHE_TTL_SECONDS", 0)
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    try:
        with request_scope(guest):
            assert due_state.served_entries(root, now=now, principal=guest) == before
        _until(lambda: bool(observed))
        for worker in workers:
            worker.join(5)
            assert not worker.is_alive()
        assert observed == [(guest, True, before)]
    finally:
        for worker in workers:
            worker.join(5)
        due_state.reset_serve_cache()


def test_the_service_builds_a_revised_rollup_and_publishes_the_summary_page(service, monkeypatch):
    """Defect: nothing in the service drives derived backfill, so a rollup that a governed revise
    adds to a populated collection stays building and every daily sum reads base rows, or the
    built rollup answers differently from them; or the summary page and the manifest view never
    publish after create, write and revise."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    activity = "77777777-7777-4777-8777-777777777777"
    path = manifest_path().replace("Work", "Activity")
    text = sqlite_text(manifest_text().replace(CID, activity).replace("title: Work", "title: Activity")
                        .replace("    count: {type: integer}\n", "    count: {type: integer}\n    day: {type: date}\n"))
    call(root, "record_memory", action="create", manifest_path=path, manifest_text=text, why="activity")
    for title, day, count in (("a", "2026-10-01", 3), ("b", "2026-10-01", 4), ("c", "2026-10-02", 5)):
        call(root, "record_memory", action="append", collection=activity, item={"title": title, "day": day,
                                                                                "count": count}, why="row")
    daily = {"version": 1, "group_by": [{"field": "day", "bucket": "day"}],
             "aggregates": {"total": {"op": "sum", "field": "count"}}}
    base = call(root, "record_memory", action="query", collection=activity, query=daily)
    assert base["plan"]["strategy"] == "base"
    guards = call(root, "record_memory", action="inspect", collection=activity)["lifecycle_guards"]
    rollup = "rollups:\n  daily:\n    bucket: day\n    timestamp: day\n    values:\n      count: [sum]\n"
    call(root, "record_memory", action="revise", collection=activity, manifest_text=text.removesuffix("---\n")
         + rollup + "---\n", why="daily rollup", **guards)
    _until(lambda: call(root, "record_memory", action="query", collection=activity,
                        query={**daily, "mode": "explain"})["plan"]["strategy"] == "rollup")
    rolled = call(root, "record_memory", action="query", collection=activity, query=daily)
    assert rolled["plan"]["strategy"] == "rollup" and rolled["groups"] == base["groups"]

    def published(target, marker):
        try:
            return marker in target.read_text()
        except FileNotFoundError:
            return False

    page = root / path.replace("_collection.md", "Items/_summary.md")
    _until(lambda: published(page, "3 committed rows"))
    _until(lambda: published(root / path, "rollups:"))


TITLED = sqlite_text(manifest_text().replace("lifecycle: active\n", "lifecycle: active\ntitle_lookup:\n  field: title\n"))


@pytest.fixture
def derived_title_fold(monkeypatch):
    """Stand in for the release that derives a folded title key from a manifest; this release derives none."""
    monkeypatch.setattr(index_migrations, "derived_folds",
                        lambda data: (folded_index("title"),) if "title_lookup" in data else ())


@pytest.mark.parametrize("service", [TITLED], indirect=True)
def test_the_serving_tick_gives_a_store_the_folded_key_its_manifest_derives(derived_title_fold, service):
    """Defect: the targeted build never runs on the serving store thread, so a store whose manifest derives a
    folded key keeps its old plan and the lookup that needs the key stays unavailable."""
    def folded():
        with closing(connection.open_reader(connection.store_path(service.root))) as reader:
            plan = index_migrations.ready_plan(reader, CID)
        return plan is not None and any(key.fold for index in plan.indexes for key in index.keys)

    _until(folded, seconds=30)


@pytest.fixture
def quick_retry(monkeypatch):
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.2)


@pytest.fixture
def refused_folded_build(monkeypatch):
    """Make the collection C refuse its folded build, as one whose own data cannot be read does."""
    refused = []
    begin = CollectionWriter.begin_folded_build

    def begin_or_refuse(self, collection):
        if collection == CID:
            refused.append(collection)
            raise collections.CollectionError("INVALID_MANIFEST", "this collection cannot start the build")
        return begin(self, collection)

    monkeypatch.setattr(CollectionWriter, "begin_folded_build", begin_or_refuse)
    return refused


@pytest.mark.parametrize("service", [TITLED], indirect=True)
def test_a_refused_folded_build_leaves_the_other_backfills_running_and_is_not_retried_every_tick(
        derived_title_fold, refused_folded_build, service, monkeypatch):
    """Defect: one collection that refuses its folded build ends every tick early, so no other collection's
    derived state ever advances, or it is checked again on every tick, each time with a writer checkout."""
    root = service.root
    monkeypatch.setattr(runtime, "BACKFILL_BATCH_ROWS", 1)
    ticks, checks = [], []
    backfill_tick, folded_due = runtime.StoreServer._backfill_tick, index_migrations.folded_due

    def counted(self):
        ticks.append(True)
        return backfill_tick(self)

    def checked(reader):
        checks.append(True)
        return folded_due(reader)

    _until(lambda: refused_folded_build)
    monkeypatch.setattr(runtime.StoreServer, "_backfill_tick", counted)
    monkeypatch.setattr(index_migrations, "folded_due", checked)
    activity = "77777777-7777-4777-8777-777777777777"
    path = manifest_path().replace("Work", "Activity")
    text = sqlite_text(manifest_text().replace(CID, activity).replace("title: Work", "title: Activity")
                        .replace("    count: {type: integer}\n", "    count: {type: integer}\n    day: {type: date}\n"))
    call(root, "record_memory", action="create", manifest_path=path, manifest_text=text, why="activity")
    for n in range(12):
        call(root, "record_memory", action="append", collection=activity, item={"title": f"r{n}", "day": "2026-10-01",
                                                                                "count": n}, why="row")
    guards = call(root, "record_memory", action="inspect", collection=activity)["lifecycle_guards"]
    rollup = "rollups:\n  daily:\n    bucket: day\n    timestamp: day\n    values:\n      count: [sum]\n"
    call(root, "record_memory", action="revise", collection=activity, manifest_text=text.removesuffix("---\n")
         + rollup + "---\n", why="daily rollup", **guards)
    daily = {"version": 1, "group_by": [{"field": "day", "bucket": "day"}],
             "aggregates": {"total": {"op": "sum", "field": "count"}}, "mode": "explain"}
    _until(lambda: call(root, "record_memory", action="query", collection=activity,
                        query=daily)["plan"]["strategy"] == "rollup", seconds=30)
    assert len(ticks) >= 5 and len(checks) <= 1 and len(refused_folded_build) == 1, (
        len(ticks), len(checks), len(refused_folded_build))


@pytest.mark.parametrize("service", [TITLED], indirect=True)
def test_a_refused_folded_build_is_retried_after_the_delay(
        derived_title_fold, refused_folded_build, quick_retry, service):
    """Defect: a collection that once refused its folded build is never tried again until the writer changes."""
    _until(lambda: len(refused_folded_build) >= 3, seconds=20)


def test_the_release_lever_stops_the_service_building_derived_state(service, monkeypatch):
    """Defect: with records-summary-v1 switched off, the service keeps writing a summary collection's
    derived state, so the slice's rollback lever cannot stop the store's background writes."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    monkeypatch.setattr(runtime, "BACKFILL_BATCH_ROWS", 1)
    activity = "99999999-9999-4999-8999-999999999999"
    text = sqlite_text(manifest_text().replace(CID, activity).replace("title: Work", "title: Lever")
                        .replace("    count: {type: integer}\n", "    count: {type: integer}\n    day: {type: date}\n"))
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Lever"),
         manifest_text=text, why="lever")
    for n in range(30):
        call(root, "record_memory", action="append", collection=activity,
             item={"title": f"r{n}", "day": "2026-10-01", "count": n}, why="row")
    guards = call(root, "record_memory", action="inspect", collection=activity)["lifecycle_guards"]
    rollup = "rollups:\n  daily:\n    bucket: day\n    timestamp: day\n    values:\n      count: [sum]\n"
    call(root, "record_memory", action="revise", collection=activity, manifest_text=text.removesuffix("---\n")
         + rollup + "---\n", why="daily rollup", **guards)
    # The revise wakes the backfill tick, which may have begun a batch before the lever clears. The store
    # thread runs its ticks one at a time, so a tick that begins after the clear shows that batch has ended.
    cleared, settled = [], threading.Event()
    backfill_tick = runtime.StoreServer._backfill_tick

    def observed(self):
        after_clear = bool(cleared)
        try:
            return backfill_tick(self)
        finally:
            if after_clear:
                settled.set()

    monkeypatch.setattr(runtime.StoreServer, "_backfill_tick", observed)
    monkeypatch.setattr(capability, "RELEASED", frozenset())
    cleared.append(True)
    assert settled.wait(10), "the store thread never ran a tick after the lever cleared"

    def progress():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT state,last_row_id FROM rollup_definitions WHERE collection_id=?",
                                  (activity,)).fetchone()

    stopped = progress()
    time.sleep(1.0)
    assert stopped[0] == "building" and progress() == stopped


def test_vault_rollback_survives_restart_and_keeps_file_collections_usable(service, monkeypatch, capsys):
    """Rollback must stop a pending import after restart without deleting rows or disabling A/B."""
    root = service.root
    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 1)
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(60)), SOURCE)
    with monkeypatch.context() as pending:
        # One import tick may finish a small import; this service must leave it pending.
        pending.setattr(runtime.StoreServer, "_import_tick", lambda self: runtime.IMPORT_IDLE_SECONDS)
        imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
        monkeypatch.setattr(capability, "RELEASED", frozenset())
        service.stop()
    marker = authority.read_marker(root)
    monkeypatch.setenv(OPERATOR, "operator")
    assert cli._collections_main(["rollback", "--vault", str(root)]) == 0, capsys.readouterr().err
    monkeypatch.delenv(OPERATOR)
    monkeypatch.setattr(capability, "RELEASED", ON)

    def stored():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return {table: reader.execute(f"SELECT * FROM {table}").fetchall()
                    # Closed schema tables: canonical rows, audit and each kind of background work.
                    for table in ("items", "txns", "import_jobs", "projection_state", "rollup_definitions")}

    before = stored()
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: restarted.manager.status().get("collection_store", {}).get("status") == "admitted")
        refused(lambda: titles(root, CID), capability.DISABLED)
        time.sleep(1.2)
        assert stored() == before and authority.read_marker(root) == marker
        assert call(root, "record_memory", action="append", collection=KEY, item={"title": "After rollback"},
                    item_key=LATER, why="file write")["outcome"] == "committed"
        assert titles(root, KEY) == ["After rollback"]
    finally:
        restarted.stop()


def test_rollback_preserves_a_pending_later_create_without_recovering_it(service, monkeypatch):
    """A stopped producer must not require create recovery before the owner can disable it."""
    root = service.root
    # The store thread would otherwise finish the create once the publisher's copy carries it.
    monkeypatch.setattr(admission, "cut_over_local", lambda *args, **kwargs: None, raising=False)
    with monkeypatch.context() as deadline:
        deadline.setattr(admission, "time", SimpleNamespace(
            monotonic=lambda: time.monotonic() - 31, time=time.time, sleep=time.sleep))
        created = call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                       manifest_text=DAILY_TEXT, why="summary", idempotency_key="pending-create",
                       response_detail="full")
        assert operational(created)["status"] == "committed"
    service.stop()  # a routine create keeps the tenure, so the stop's flush hands off with the create pending
    marker = authority.read_marker(root)
    before = store_meta(root)[authority.PENDING_CREATE]
    monkeypatch.setenv(OPERATOR, "operator")
    with request_scope(OWNER):
        result = admission.rollback_route(root)
    assert result["status"] == "disabled" and result["publication"] == "published"
    assert authority.read_marker(root) == marker
    assert store_meta(root)[authority.PENDING_CREATE] == before
    assert capability.records_summary_disabled(root)
    monkeypatch.delenv(OPERATOR)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: restarted.manager._collection_store is not None)
        assert call(root, "record_memory", action="append", collection=KEY, item={"title": "Still writable"},
                    item_key=LATER, why="file write")["outcome"] == "committed"
        assert titles(root, KEY) == ["Still writable"]
        time.sleep(1.2)
        assert authority.read_marker(root) == marker
        assert store_meta(root)[authority.PENDING_CREATE] == before
    finally:
        try:
            restarted.stop()
        except OpError as error:
            assert error.code == "COLLECTION_STORE_FLUSH_PENDING"


def test_a_served_create_that_misses_its_publication_deadline_recovers_without_an_owner_step(
        service, monkeypatch, quick_retry):
    """Defect: a served create whose replica publication misses its deadline answers with an
    uncertain acknowledgement, and the store refuses that create's retry, every later write and
    the service stop until an owner resumes the create, which nothing lets the owner do."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    # A failed cutover retries after this interval; it keeps the test's waits short.
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.1)
    late = [True]  # every publication deadline has already passed when it starts, until reset
    monkeypatch.setattr(admission, "time", SimpleNamespace(
        monotonic=lambda: time.monotonic() - (31 if late[0] else 0), time=time.time, sleep=time.sleep))
    waiting = [True]  # the store thread does not cut over until the test lets it
    cut_over = getattr(admission, "cut_over_local", None)
    monkeypatch.setattr(admission, "cut_over_local",
                        lambda *args, **kwargs: None if waiting[0] else cut_over(*args, **kwargs), raising=False)

    def create():
        return call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                    why="summary", idempotency_key="daily-create", response_detail="full")

    def append(collection, title):
        return call(root, "record_memory", action="append", collection=collection, item={"title": title},
                    why="summary write")

    created = create()
    assert operational(created)["status"] == "committed"
    assert created["warnings"][0].startswith("collection_publication_pending")
    assert append(CID, "Other row")["outcome"] == "committed"  # only the new collection waits
    refused(lambda: append(DAILY, "Daily row"), "COLLECTION_STORE_BUSY")
    late[0] = False
    # A restart while the create is still pending: the stop's flush publishes a replica that
    # carries the create, so it hands off, and the next service finishes the create.
    service.stop()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    service = Service(root, writer_lease.start_server_lifecycle())
    _until(lambda: service.manager.status().get("collection_store", {}).get("status") == "admitted")
    marker = authority.marker_path(root)
    agreed = marker.read_bytes()
    marker.write_bytes(agreed + b"\n")  # a marker changed under the create never resolves by retrying
    waiting[0] = False

    def conflict():
        try:
            append(DAILY, "Daily row")
        except (OpError, CollectionStoreError) as error:
            assert error.code in {"COLLECTION_STORE_BUSY", "COLLECTION_STORE_MARKER_CONFLICT"}, error
            return error.code == "COLLECTION_STORE_MARKER_CONFLICT"
        raise AssertionError("the new collection took a write while its marker conflicts")

    _until(conflict)
    assert append(CID, "Another row")["outcome"] == "committed"
    marker.write_bytes(agreed)

    def written():
        try:
            return append(DAILY, "Daily row")["outcome"] == "committed"
        except (OpError, CollectionStoreError) as error:
            assert error.code in {"COLLECTION_STORE_BUSY", "COLLECTION_STORE_MARKER_CONFLICT"}, error
            return False

    _until(written, seconds=30)  # the store thread's next cutover tick, after any copy in flight
    assert operational(create())["status"] == "committed" and titles(root, DAILY) == ["Daily row"]
    service.stop()  # the handoff publishes; a pending create would refuse it as FLUSH_PENDING


@pytest.mark.parametrize("head", ["readable", "unreadable"])
def test_a_create_that_is_not_routine_answers_committed_when_its_publication_must_retry(
        service, monkeypatch, quick_retry, head):
    """Defect: a create that is not routine and whose publication must retry raised after its commit, so its
    caller heard an uncertain outcome for a saved collection and the store thread never set the back-off.
    A failed read of the pending intent after that commit must not make the answer uncertain either."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    with monkeypatch.context() as fault:
        fault.setattr(authority, "routine_create", lambda intent: False)
        fault.setattr(admission, "_publish_current_epoch", lambda *args, **kwargs: replica.PublicationResult(
            "retry_pending", reason="publication interrupted", stopped=True))
        if head == "unreadable":
            create_new, pending_create, returned = admission.create_new, authority.pending_create, threading.Event()

            def flagged_create(*args, **kwargs):
                try:
                    return create_new(*args, **kwargs)
                finally:
                    returned.set()

            def unreadable(reader):
                # The store thread runs the request, so its next read after the create returns is the request's own.
                if returned.is_set():
                    returned.clear()
                    raise sqlite3.OperationalError("disk I/O error")
                return pending_create(reader)

            fault.setattr(admission, "create_new", flagged_create)
            fault.setattr(authority, "pending_create", unreadable)
        created = call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                       why="summary", idempotency_key="daily-create", response_detail="full")
        assert operational(created)["status"] == "committed"
        assert created["warnings"][0].startswith("collection_publication_pending")
        refused(lambda: call(root, "record_memory", action="append", collection=DAILY,
                             item={"title": "Daily row"}, why="summary write"), "COLLECTION_STORE_BUSY")

    def written():
        try:
            return call(root, "record_memory", action="append", collection=DAILY, item={"title": "Daily row"},
                        why="summary write")["outcome"] == "committed"
        except (OpError, CollectionStoreError) as error:
            assert error.code == "COLLECTION_STORE_BUSY", error
            return False

    _until(written, seconds=30)  # once the fault is gone, the store thread finishes the create
    assert titles(root, DAILY) == ["Daily row"]


def test_a_served_create_refuses_before_it_writes_while_kept_entries_hold_publication(service, monkeypatch):
    """Defect: a create commits its intent although the held publication can never carry it, and that intent
    then turns every read and save of the vault into a busy refusal until the owner deletes the entries."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)  # the next write publishes promptly
    kept = [replica.replica_path(root).parent / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in kept:
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "Before the hold"},
                why="row")["outcome"] == "committed"
    _until(lambda: schema.META_REPLICA_PUBLICATION_HELD in store_meta(root))
    head = store_meta(root)[schema.META_COMMIT_SEQ]

    with pytest.raises((OpError, CollectionStoreError)) as held:
        call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
             why="summary", idempotency_key="held-create")

    assert held.value.code == replica.HELD_CODE
    assert all(workspace.name in str(held.value) for workspace in kept)
    assert authority.PENDING_CREATE not in store_meta(root)
    assert store_meta(root)[schema.META_COMMIT_SEQ] == head
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "After the refusal"},
                why="row")["outcome"] == "committed"
    for workspace in kept:
        shutil.rmtree(workspace)


def test_a_hold_that_begins_during_a_served_create_keeps_reads_going_and_names_the_owner_step(service, monkeypatch):
    """Defect: when kept entries hold the publication of a create whose intent already committed, every read
    and save of the vault refuses as busy, "retry shortly", for as long as the owner leaves the entries."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.5)  # a held publication retries after this interval
    # No publication runs between these folders and the create, so the create's own publication holds first.
    kept = [replica.replica_path(root).parent / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in kept:
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")

    # A resend that reaches the store carries the request identity under another key (see the resend test).
    request = {"mutation_request_id": str(uuid.uuid4())}
    created = create_daily(root, **request)

    assert operational(created)["status"] == "committed"
    assert created["warnings"][-1].startswith("collection_publication_held")
    assert "retry" not in created["warnings"][-1]
    assert authority.PENDING_CREATE in store_meta(root)
    assert titles(root, CID) == ["Canonical"]
    # Only the new collection waits for the owner: other writes go on.
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "During the hold"},
                why="row")["outcome"] == "committed"
    with pytest.raises((OpError, CollectionStoreError)) as created_write:
        call(root, "record_memory", action="append", collection=DAILY, item={"title": "During the hold"},
             why="summary write")
    assert created_write.value.code == replica.HELD_CODE
    assert "delete them" in str(created_write.value) and "retry" not in str(created_write.value).lower()
    # A resend names the hold that its collection refuses with, not a wait that a retry ends.
    resent = create_daily(root, "daily-create-resent", **request)
    assert resent["warnings"][-1].startswith("collection_publication_held")
    assert names_its_refusal(resent["warnings"][-1], created_write.value)
    for workspace in kept:
        shutil.rmtree(workspace)

    def written():
        try:
            return call(root, "record_memory", action="append", collection=DAILY, item={"title": "Daily row"},
                        why="summary write")["outcome"] == "committed"
        except (OpError, CollectionStoreError) as error:
            # The create finishes within a tick of the deletion; until then its collection is not routed yet.
            assert error.code in {"COLLECTION_STORE_BUSY", "COLLECTION_STORE_UNAVAILABLE", replica.HELD_CODE}, error
            return False

    _until(written, seconds=30)
    assert authority.PENDING_CREATE not in store_meta(root)
    assert titles(root, DAILY) == ["Daily row"]


WEEKLY = "77777777-7777-4777-8777-777777777777"


def create_weekly(root, key="weekly-create"):
    weekly = sqlite_text(manifest_text().replace(CID, WEEKLY).replace("title: Work", "title: Weekly"))
    return call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Weekly"),
                manifest_text=weekly, why="summary", idempotency_key=key, response_detail="full")


def late_clock(late):
    """The clock that ``admission`` reads, 31 s behind while ``late[0]``: each publication deadline it sets has passed."""
    return SimpleNamespace(monotonic=lambda: time.monotonic() - (31 if late[0] else 0), time=time.time, sleep=time.sleep)


class HeldCopies:
    """Holds each replica copy part way through its fill, with its snapshot pinned, until the test lets it go.

    A held copy keeps calling its own check, so its deadline, a stop or an orderly waiter still ends it.
    """

    def __init__(self, monkeypatch):
        self.started = self.stopped = 0
        self._holding = []
        self._passing = threading.Event()
        self._lock = threading.Lock()
        fill_for = snapshot._collection_fill

        def held_fill_for(source_path):
            fill = fill_for(source_path)

            def held(destination, check, paced_check):
                first = [True]

                def checked():
                    check()
                    if first[0]:
                        first[0] = False
                        self._hold(check)

                return fill(destination, checked, paced_check)
            return held

        monkeypatch.setattr(snapshot, "_collection_fill", held_fill_for)

    def _hold(self, check):
        gate = threading.Event()
        with self._lock:
            self._holding.append(gate)
            self.started += 1
        try:
            while not (gate.is_set() or self._passing.is_set()):
                try:
                    check()
                except BaseException:
                    self.stopped += 1  # a deadline, a stop or an orderly waiter ended this copy
                    raise
                gate.wait(0.05)
        finally:
            with self._lock:
                self._holding.remove(gate)

    def held(self):
        with self._lock:
            return len(self._holding)

    def release_first(self):
        with self._lock:
            self._holding[0].set()

    def release(self):
        self._passing.set()


def routed(root):
    """The collections that the vault's marker routes to the store."""
    return {entry["collection_id"] for entry in json.loads(authority.read_marker(root))["collections"]}


def _until_routed(root, collection=DAILY, seconds=10):
    """Wait until the cutover of the pending create is over, then check that the marker names its collection.

    The cutover replaces the marker before it clears the intent, both under the vault boundary. A test thread does
    not hold it, and a read during the replacement is refused with IDENTITY_CHANGED, so it waits on the intent.
    """
    _until(lambda: authority.PENDING_CREATE not in store_meta(root), seconds=seconds)
    assert collection in routed(root)


def installed(root, sql):
    """Rows of the installed vault replica, read without writing beside it."""
    with closing(sqlite3.connect(f"{replica.replica_path(root).as_uri()}?mode=ro&immutable=1", uri=True)) as copy:
        return copy.execute(sql).fetchall()


def published(root):
    """Whether the installed replica carries the live head, with no publication under way."""
    meta = store_meta(root)
    head = json.loads(meta.get(schema.META_PUBLISHED_REPLICA_HEAD) or "null")
    return (schema.META_PENDING_REPLICA_PUBLICATION not in meta and head is not None
            and str(head["commit_seq"]) == meta[schema.META_COMMIT_SEQ])


def create_daily(root, key="daily-create", **request):
    return call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                why="summary", idempotency_key=key, response_detail="full", **request)


def append(root, collection, title):
    return call(root, "record_memory", action="append", collection=collection, item={"title": title}, why="row")


def cutovers_wait(monkeypatch):
    """Make the store thread's cutover wait while ``[0]`` is true; the request's own cutover is unaffected."""
    waiting = [True]
    cut_over = getattr(admission, "cut_over_local", None)
    monkeypatch.setattr(admission, "cut_over_local",
                        lambda *args, **kwargs: None if waiting[0] else cut_over(*args, **kwargs), raising=False)
    return waiting


def test_a_routine_create_holds_only_its_own_collection(service, monkeypatch):
    """Defect: a served create whose replica copy outlasts its request holds the whole vault, so every save
    waits behind the copy, and its collection refuses as unavailable until the copy finishes."""
    from test_records_reads_last_commit import a_collection_with_title_lookup

    root = service.root
    a_collection_with_title_lookup(root)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(admission, "ATTEMPT_MARGIN_SECONDS", 4.5, raising=False)  # the request's attempt ends at once
    copies = HeldCopies(monkeypatch)
    waiting = cutovers_wait(monkeypatch)
    at_marker = []
    replace_marker = admission._replace_marker

    def replacing(session, token, expected, raw):
        at_marker.append({txn_id for (txn_id,) in installed(root, "SELECT txn_id FROM txns")})
        return replace_marker(session, token, expected, raw)

    monkeypatch.setattr(admission, "_replace_marker", replacing)

    created = create_daily(root)

    assert operational(created)["status"] == "committed"
    assert created["warnings"][0].startswith("collection_publication_pending")
    assert "need not be sent again" in created["warnings"][0]
    create_txn = json.loads(store_meta(root)[authority.PENDING_CREATE])["txn_id"]
    _until(lambda: copies.held() == 1)  # the outside copy holds its snapshot
    assert append(root, CID, "During the copy")["outcome"] == "committed"
    page = call(root, "remember", title="During the copy", slug="during-the-copy", suggestions=False,
                content="# During the copy\n\n- [operating constraint] Pages save while a copy runs.\n")
    assert "Pages save while a copy runs." in call(root, "read_memory", path=page["path"], include_raw=True)["content"]
    assert [match["title"] for match in call(root, "record_memory", action="find_title", title="Lead")["matches"]] == ["Lead"]
    refused(lambda: append(root, DAILY, "Too early"), "COLLECTION_STORE_BUSY")
    views = (root / DAILY_PATH, root / DAILY_PATH.replace("_collection.md", "Items/_summary.md"))
    assert not any(view.exists() for view in views)

    before = copies.started
    copies.release_first()
    # The write during the copy moved the head, so the next copy starts and holds while the store thread cuts over.
    _until(lambda: copies.started > before and copies.held() == 1)
    waiting[0] = False
    _until(lambda: authority.PENDING_CREATE not in store_meta(root))

    assert DAILY in routed(root)
    assert copies.held() == 1
    assert schema.META_REPLICA_DIVERGENCE not in store_meta(root)
    assert len(at_marker) == 1 and create_txn in at_marker[0]
    copies.release()
    assert append(root, DAILY, "Daily row")["outcome"] == "committed"
    _until(lambda: all(view.exists() for view in views))


def test_a_routine_create_cuts_over_while_requests_never_stop(service, monkeypatch):
    """Defect: the store thread ran a pending create's tick only when no request was queued. While a job held
    the thread back to back and saves kept arriving, the create's covering copy published, but the cutover
    never ran, so its collection stayed pending."""
    root = service.root
    server = runtime._server(root)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(admission, "ATTEMPT_MARGIN_SECONDS", 4.5, raising=False)  # the request's attempt ends at once
    copies = HeldCopies(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    create_txn = json.loads(store_meta(root)[authority.PENDING_CREATE])["txn_id"]
    _until(lambda: copies.held() == 1)
    stop, turns, saves = threading.Event(), [], []

    def hold():
        """One job turn on the store thread. It ends only once the other job's next turn is queued, so the
        thread never finds its queue empty while the job runs."""
        with server._condition:
            server._condition.wait_for(lambda: stop.is_set() or any(queued.work is hold for queued in server._requests))
        turns.append(None)

    def job():
        while not stop.is_set():
            with suppress(OpError, CollectionStoreError):  # a turn that the queue refuses as busy is sent again
                server.call(hold, wake_maintenance=False)

    def saver():
        while not stop.is_set():
            try:
                saves.append(append(root, CID, f"Save {len(saves)}")["outcome"])
            except (OpError, CollectionStoreError) as error:
                saves.append(error.code)

    def covered():
        with suppress(sqlite3.Error):  # the publisher may be swapping the installed replica
            return create_txn in {txn_id for (txn_id,) in installed(root, "SELECT txn_id FROM txns")}
        return False

    load = [threading.Thread(target=work, daemon=True) for work in (job, job, saver)]
    for thread in load:
        thread.start()
    try:
        _until(lambda: len(turns) > 1 and "committed" in saves)
        copies.release()
        # Each bound stays well below the per-test timeout, so a regression fails here and names its wait.
        _until(covered, seconds=15)
        # A starved tick waits out another thread's hold of the vault boundary for one mutation timeout at most;
        # the bound leaves a loaded host room past that.
        _until_routed(root, seconds=15)
        assert append(root, DAILY, "Daily row")["outcome"] == "committed"
    finally:
        stop.set()
        with server._condition:
            server._condition.notify_all()
        for thread in load:
            thread.join(60)
    assert not any(thread.is_alive() for thread in load)


def test_a_routine_create_whose_cutover_fails_retries_at_its_fixed_interval_even_under_requests(
        service, monkeypatch):
    """Defect: a routine create's failed cutover backs off as a non-routine resume does (``create_failed``), its
    wait doubling, or a request's wake retries it at every gap, each retry taking the vault boundary again. And a
    cutover refused as busy, because a read held the store just then, must not wait that retry interval."""
    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))  # the request's own attempt misses its deadline
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.25)
    attempts = []
    cut_over = admission.cut_over_local

    def failing(*args, **kwargs):
        attempts.append(time.monotonic())
        raise CollectionStoreError("COLLECTION_STORE_MARKER_CONFLICT", "an injected cutover failure")

    monkeypatch.setattr(admission, "cut_over_local", failing)
    assert operational(create_daily(root))["status"] == "committed"
    late[0] = False
    _until(lambda: len(attempts) >= 7, seconds=30)
    # A back-off doubling from this interval would space the seventh attempt 32 intervals after the sixth.
    spacing = [later - earlier for earlier, later in zip(attempts, attempts[1:], strict=False)]
    assert max(spacing) < 16 * runtime.IMPORT_RETRY_SECONDS, spacing

    retry = 5.0
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", retry)
    seen = len(attempts)
    _until(lambda: len(attempts) > seen)  # this failure's retry waits the longer interval
    first = len(attempts) - 1
    for number in range(8):  # each request moves every tick's due time to now, and a quiet gap follows it
        assert append(root, CID, f"Wake {number}")["outcome"] == "committed"
        time.sleep(0.2)
    busy = []

    def borrowed(*args, **kwargs):
        busy.append(time.monotonic())
        raise CollectionStoreError("COLLECTION_STORE_BUSY", "an injected borrower")

    monkeypatch.setattr(admission, "cut_over_local", borrowed)
    _until(lambda: len(busy) >= 3, seconds=20)
    monkeypatch.setattr(admission, "cut_over_local", cut_over)
    _until_routed(root, seconds=20)
    failed = attempts[first:]
    assert all(later - earlier >= retry for earlier, later in zip(failed, failed[1:], strict=False)), failed
    assert all(later - earlier < retry for earlier, later in zip(busy, busy[1:], strict=False)), busy


def test_a_pending_collection_does_not_disclose_its_publication_to_a_denied_reader(service, monkeypatch):
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_rule, write_scope

    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    write_scope(root, paths="Records/**", default_deny=True)
    write_rule(root, ceiling=0, audience=GUEST.audience_id)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    replies = []
    with request_scope(GUEST):
        for selector in (DAILY, "99999999-9999-4999-8999-999999999999"):
            with pytest.raises(OpError) as error:
                writer_lease.invoke_command(command, root, action="query", collection=selector, columns=["title"])
            replies.append(error.value.as_public_dict())
    late[0] = waiting[0] = False
    assert replies[0] == replies[1] and replies[0]["code"] == "COLLECTION_NOT_FOUND"


def test_a_visible_marker_still_needs_a_durable_directory_before_cleanup(service, monkeypatch):
    """A crash after rename can lose the marker if the retry deletes the intent without flushing the directory."""
    root = service.root
    replace_marker = admission._replace_marker
    durable = threading.Event()
    interrupted = threading.Event()
    allow_flush = threading.Event()

    def interrupt(session, token, expected, raw):
        if not interrupted.is_set():
            flush = session.fs.flush_directory

            def unavailable(directory):
                if directory is session.namespace and authority.read_marker(root) == raw:
                    interrupted.set()
                    if not allow_flush.is_set():
                        raise OSError("the marker directory could not be flushed")
                    result = flush(directory)
                    result.require()
                    durable.set()
                    return result
                return flush(directory)

            monkeypatch.setattr(session.fs, "flush_directory", unavailable)
        replace_marker(session, token, expected, raw)

    monkeypatch.setattr(admission, "_replace_marker", interrupt)
    assert operational(create_daily(root))["status"] == "committed"
    assert interrupted.wait(60)
    assert DAILY in routed(root) and authority.PENDING_CREATE in store_meta(root)
    # A later publication can displace the old replica between rename and retry.
    installed = runtime.installed_replica_sha256
    displaced = threading.Event()

    def absent(path):
        displaced.set()
        raise FileNotFoundError(path)

    monkeypatch.setattr(runtime, "installed_replica_sha256", absent)
    allow_flush.set()
    _until(lambda: displaced.is_set() or authority.PENDING_CREATE not in store_meta(root), seconds=60)
    assert authority.PENDING_CREATE in store_meta(root)
    monkeypatch.setattr(runtime, "installed_replica_sha256", installed)
    _until(lambda: authority.PENDING_CREATE not in store_meta(root), seconds=60)
    assert durable.is_set()


def test_a_create_on_a_small_store_finishes_in_its_request(service):
    """Defect: a create whose copy fits in its request still answers pending, so its collection refuses
    requests that it could already serve."""
    root = service.root

    created = create_daily(root)

    assert operational(created)["status"] == "committed" and not created.get("warnings")
    assert DAILY in routed(root) and authority.PENDING_CREATE not in store_meta(root)
    assert append(root, DAILY, "Daily row")["outcome"] == "committed"


@contextmanager
def a_read_out_for_a_moment(manager):
    """A read that borrows the store before the block starts and returns 0.2 s later, while the block may wait."""
    borrowed, leave = threading.Event(), threading.Event()

    def read():
        with manager._collection_store_checkout():
            borrowed.set()
            leave.wait(10)

    reader = threading.Thread(target=read)
    reader.start()
    assert borrowed.wait(5)
    threading.Timer(0.2, leave.set).start()
    try:
        yield
    finally:
        leave.set()
        reader.join(10)


@pytest.mark.parametrize(("routine", "turn"), [(True, 1), (True, 2), (False, 2)],
                         ids=["before its commit", "after its commit", "not routine, after its commit"])
def test_a_create_waits_for_a_read_that_borrows_the_store(service, monkeypatch, routine, turn):
    """Defect: a create retired the store's writer without waiting, so a read that borrowed the store at that
    instant refused it as busy, and steady reads kept it from ever committing. A create that is not routine
    retires again after its commit, where its resume finishes it."""
    manager, original, retires = service.manager, admission._ProducerSession.runtime, []
    if not routine:
        monkeypatch.setattr(authority, "routine_create", lambda intent: False)

    def runtime_beside_a_read(self, *, retire=True, **kwargs):
        retires.extend([None] if retire else [])
        if not retire or len(retires) != turn:
            return original(self, retire=retire, **kwargs)
        # The read is out when the create retires the writer, and returns while the create may still wait.
        with a_read_out_for_a_moment(manager):
            return original(self, retire=retire, **kwargs)

    monkeypatch.setattr(admission._ProducerSession, "runtime", runtime_beside_a_read)

    created = create_daily(service.root)

    assert len(retires) >= turn
    assert operational(created)["status"] == "committed"


def test_a_routine_create_stays_committed_and_cuts_over_beside_a_read(service, monkeypatch):
    """Defect: a routine create whose request ended before its publication read its collection's refusal after
    its commit without a guard, so a failed read turned a saved create's answer into an error. And the store
    thread's cutover retired the writer at once, so a read that borrowed the store just then refused it as busy."""
    root, manager = service.root, service.manager
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))  # the request's own attempt misses its deadline
    create_refusal, failed_reads = admission.create_refusal, []

    def unreadable_once(*args, **kwargs):
        if not failed_reads:
            failed_reads.append(None)
            raise sqlite3.OperationalError("disk I/O error")
        return create_refusal(*args, **kwargs)

    cut_over, cutovers = admission.cut_over_local, []

    def cutover_beside_a_read(*args, **kwargs):
        if late[0]:
            return None  # the store thread waits until the create's answer is checked
        try:
            with a_read_out_for_a_moment(manager) if not cutovers else nullcontext():
                result = cut_over(*args, **kwargs)
        except CollectionStoreError as error:
            cutovers.append(error.code)
            raise
        cutovers.append("finished" if result is not None else "not covered")
        return result

    monkeypatch.setattr(admission, "create_refusal", unreadable_once)
    monkeypatch.setattr(admission, "cut_over_local", cutover_beside_a_read)

    created = create_daily(root)

    assert failed_reads, "the read after the commit never ran"
    assert operational(created)["status"] == "committed"
    assert "need not be sent again" in created["warnings"][0], created["warnings"]
    late[0] = False
    _until_routed(root, seconds=30)
    assert "COLLECTION_STORE_BUSY" not in cutovers, cutovers
    assert append(root, DAILY, "Daily row")["outcome"] == "committed"


def test_a_late_attempt_is_skipped(service, monkeypatch):
    """Defect: a create request that had already held the vault boundary for the whole mutation timeout began
    a publication attempt anyway, so every write of the vault waited longer still."""
    root = service.root
    monkeypatch.setattr(mutation_lock.VaultMutationCoordinator, "held_seconds", lambda self: 6.0, raising=False)
    attempts = []
    publish = admission._publish_current_epoch
    monkeypatch.setattr(admission, "_publish_current_epoch",
                        lambda *args, **kwargs: attempts.append(kwargs) or publish(*args, **kwargs))

    created = create_daily(root)

    assert operational(created)["status"] == "committed"
    assert created["warnings"][0].startswith("collection_publication_pending")
    assert attempts == []
    _until_routed(root)  # the publisher and the store thread finish it


def test_a_second_create_waits_for_the_first(service, monkeypatch):
    """Defect: a second create while a routine create is pending fails as a create conflict that no resend
    clears, although the store takes it once the first create finishes. It then told the agent that its own
    collection, which was never created, was finishing its publication."""
    root = service.root
    monkeypatch.setattr(admission, "ATTEMPT_MARGIN_SECONDS", 4.5, raising=False)
    copies = HeldCopies(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    intent, head = store_meta(root)[authority.PENDING_CREATE], store_meta(root)[schema.META_COMMIT_SEQ]

    with pytest.raises(OpError) as other:
        create_weekly(root)

    assert other.value.code == "COLLECTION_STORE_BUSY"
    assert "another collection" in str(other.value).lower() and "this collection" not in str(other.value).lower()
    assert store_meta(root)[authority.PENDING_CREATE] == intent
    assert store_meta(root)[schema.META_COMMIT_SEQ] == head
    copies.release()
    _until_routed(root)


def wait_warning(answer):
    """The warning in which a pending create's answer says what its new collection waits for."""
    return next(warning for warning in answer["warnings"] if warning.startswith("collection_publication_"))


def names_its_refusal(warning, refusal):
    """Whether ``warning`` names the code of ``refusal`` and ends with its cause, which a replayed answer may cut."""
    cause = getattr(refusal, "reason", None) or refusal.message
    told = warning.partition("requests refuse: ")[2]
    return refusal.code in warning and "retry" not in warning and told != "" and cause.startswith(told)


def test_a_pending_create_names_the_wait_that_its_collection_refuses_with(service, monkeypatch):
    """Defect: a create whose marker check failed answered that its collection refuses as busy, and so did its
    resend, while that collection refused every request with the marker conflict that only the owner repairs."""
    root = service.root
    waiting = cutovers_wait(monkeypatch)
    check = admission._require_create_file_ownership

    def conflicting(writer, intent):
        raise CollectionStoreError("COLLECTION_STORE_MARKER_CONFLICT", "create marker preimage changed")

    monkeypatch.setattr(admission, "_require_create_file_ownership", conflicting)
    request = {"mutation_request_id": str(uuid.uuid4())}

    created = create_daily(root, **request)
    resent = create_daily(root, "daily-create-resent", **request)
    with pytest.raises((OpError, CollectionStoreError)) as refusal:
        append(root, DAILY, "Daily row")

    assert operational(created)["status"] == "committed"
    assert refusal.value.code == "COLLECTION_STORE_MARKER_CONFLICT"
    for answer in (created, resent):
        assert names_its_refusal(wait_warning(answer), refusal.value)
    monkeypatch.setattr(admission, "_require_create_file_ownership", check)
    waiting[0] = False
    _until_routed(root, seconds=60)


def test_a_cutover_failure_after_its_create_finished_does_not_reach_the_next_create(service, monkeypatch):
    """Defect: a check that failed after the store thread's cutover had ended the create stayed recorded, so the
    next create's collection refused with that earlier create's reason while its own copy could still finish."""
    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))  # each request's own attempt misses its deadline
    waiting = cutovers_wait(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    upgrade, failed = admission._upgrade_marker, []

    def failing_once(session, writer, token):
        if not failed:
            failed.append(True)
            raise CollectionStoreError("COLLECTION_STORE_MARKER_CONFLICT", "the first create's marker check")
        return upgrade(session, writer, token)

    monkeypatch.setattr(admission, "_upgrade_marker", failing_once)
    waiting[0] = False
    _until(lambda: failed and authority.PENDING_CREATE not in store_meta(root), seconds=60)
    waiting[0] = True

    created = create_weekly(root)

    assert operational(created)["status"] == "committed"
    assert "COLLECTION_STORE_BUSY" in wait_warning(created)
    refused(lambda: append(root, WEEKLY, "Weekly row"), "COLLECTION_STORE_BUSY")
    late[0] = waiting[0] = False
    _until_routed(root, WEEKLY, seconds=60)


def test_a_large_store_publishes_past_the_request_deadline(service, monkeypatch):
    """Defect: the outside copy kept the 30 s deadline of a request, so on a store whose copy takes longer
    the create never finished and its collection refused every request."""
    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    skew = [0.0]

    class Skewed:
        """The copy's clock: ``skew[0]`` seconds ahead, as if the copy had already run that long."""

        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return time.monotonic() + skew[0]

    for module in (snapshot, replica):
        monkeypatch.setattr(module, "time", Skewed())
    created = create_daily(root)
    assert operational(created)["status"] == "committed" and authority.PENDING_CREATE in store_meta(root)
    late[0] = False
    skew[0] = 31.0

    _until_routed(root)

    skew[0] = 0.0
    assert append(root, DAILY, "Daily row")["outcome"] == "committed"


def test_a_replica_that_does_not_cover_the_create_leaves_the_marker(service, monkeypatch, quick_retry):
    """Defect: a cutover that trusted the recorded publication named the new collection in the marker while
    the installed replica lacked it, so a restore from that replica lost a collection that the marker routes."""
    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)
    marker = authority.read_marker(root)
    assert operational(create_daily(root))["status"] == "committed"
    late[0] = False
    _until(lambda: published(root))
    # The cutover reads the installed replica's digest. A real file swap would also start a takeover, whose own
    # divergence handling this test does not cover, so only the digest that the cutover reads changes.
    installed = [runtime.installed_replica_sha256(root)]
    monkeypatch.setattr(runtime, "installed_replica_sha256", lambda _root: installed[0])
    covering, installed[0] = installed[0], "0" * 64
    waiting[0] = False
    refused_codes = []

    def refusing():
        with pytest.raises((OpError, CollectionStoreError)) as error:
            append(root, DAILY, "Too early")
        refused_codes.append(error.value.code)
        return error.value.code == "COLLECTION_STORE_SYNC_PENDING"

    _until(refusing)

    assert authority.read_marker(root) == marker
    assert authority.PENDING_CREATE in store_meta(root)
    assert schema.META_REPLICA_DIVERGENCE not in store_meta(root)
    installed[0] = covering
    _until_routed(root)


def test_a_restart_with_a_pending_create_readmits_and_finishes(service, monkeypatch):
    """Defect: a restart while a create's copy still ran refused every collection write of the vault until a
    copy finished inside the restarted service's admission, which a large store's copy never did."""
    root = service.root
    late = [True]  # the request's attempt, the stop's flush and the re-admission's copy each reach their limit
    monkeypatch.setattr(admission, "time", late_clock(late))
    copies = HeldCopies(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    _until(lambda: copies.held() == 1)
    refused(lambda: service.stop(deadline=time.monotonic() + 1), "COLLECTION_STORE_FLUSH_PENDING")
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)

    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: restarted.manager.status().get("collection_store", {}).get("status") == "admitted")
        _until(lambda: copies.held() == 1)
        assert append(root, CID, "During the copy")["outcome"] == "committed"
        assert DAILY not in routed(root)
        late[0] = False
        copies.release()
        _until_routed(root)
        assert append(root, DAILY, "Daily row")["outcome"] == "committed"
    finally:
        copies.release()
        restarted.stop()


def test_repeated_stopped_copies_leave_no_kept_workspace(service, monkeypatch):
    """Defect: a copy stopped part way through its fill left a stage that no proof covered, and those kept
    entries held every later publication, and so the create, until the owner deleted them."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    # The attempt must run, so it keeps 3 s after the create's commit: a request with no time left skips it.
    monkeypatch.setattr(admission, "ATTEMPT_MARGIN_SECONDS", 2.0, raising=False)
    copies = HeldCopies(monkeypatch)
    assert append(root, CID, "Before the create")["outcome"] == "committed"
    _until(lambda: copies.held() == 1)
    # The create's own attempt is an orderly publication: it stops the outside copy, then stops at its own limit.
    created = create_daily(root)
    assert operational(created)["status"] == "committed"
    _until(lambda: copies.stopped >= 1 and copies.held() == 1)
    refused(lambda: service.stop(deadline=time.monotonic() + 1), "COLLECTION_STORE_FLUSH_PENDING")
    assert copies.stopped >= 2
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    stopped = []
    private_copy = replica._private_copy_metadata

    def stopping(*args, **kwargs):
        stopped.append(1)
        return private_copy(*args, **{**kwargs, "cancelled": lambda: True})

    with ExitStack() as cleanup:
        # Restore verification before shutdown even when the wait for admission fails.
        with monkeypatch.context() as interrupted:
            interrupted.setattr(replica, "_private_copy_metadata", stopping)
            copies.release()
            restarted = Service(root, writer_lease.start_server_lifecycle())
            cleanup.callback(restarted.stop)
            _until(lambda: stopped, seconds=60)
        _until_routed(root, seconds=30)
        workspace = replica.replica_path(root).parent
        assert not [entry.name for entry in workspace.iterdir() if entry.name.startswith(replica.WORKSPACE_PREFIX)]
        assert schema.META_REPLICA_PUBLICATION_HELD not in store_meta(root)
        assert append(root, DAILY, "Daily row")["outcome"] == "committed"


def use_adopter_state(monkeypatch, tmp_path):
    # The first host's graph rebuild could otherwise create a deferred index in the adopter's empty state.
    _drain_background_threads()
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "adopter-state"))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_REPLICA_ID", "adopter")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "lease-adopter"))


def test_a_copy_failure_other_than_time_still_waits(service, monkeypatch, tmp_path):
    """Defect: a re-admission or an adoption admitted after any failed copy, so acknowledged writes piled up
    behind a replica that a full disk or an I/O error kept from ever being written."""
    import errno

    root = service.root
    copies = HeldCopies(monkeypatch)
    assert append(root, CID, "Not yet published")["outcome"] == "committed"
    _until(lambda: copies.held() == 1)
    refused(lambda: service.stop(deadline=time.monotonic() + 1), "COLLECTION_STORE_FLUSH_PENDING")
    copies.release()

    def failing_fill_for(source_path):
        def failing(destination, check, paced_check):
            raise OSError(errno.EIO, "injected input/output error")
        return failing

    def restart():
        runtime._SERVERS.pop(root, None)
        runtime._SERVED.pop(root, None)
        return Service(root, writer_lease.start_server_lifecycle())

    def settled(found):
        return found.manager.status().get("collection_store", {}).get("status") not in {None, "unadmitted"}

    with monkeypatch.context() as failing:
        failing.setattr(snapshot, "_collection_fill", failing_fill_for)
        readmitted = restart()
        try:
            _until(lambda: settled(readmitted))
            assert readmitted.manager.status()["collection_store"]["code"] == "COLLECTION_STORE_FLUSH_PENDING"
        finally:
            with suppress(OpError):
                readmitted.stop()
    healthy = restart()
    _until(lambda: healthy.manager.status().get("collection_store", {}).get("status") == "admitted")
    healthy.stop()  # hands off at a replica that carries the head

    monkeypatch.setattr(admission, "time", late_clock([True]))
    use_adopter_state(monkeypatch, tmp_path)
    adopter = restart()
    try:
        _until(lambda: settled(adopter))
        assert adopter.manager.status()["collection_store"]["code"] == "COLLECTION_STORE_FLUSH_PENDING"
    finally:
        with suppress(OpError):
            adopter.stop()


def test_a_routine_create_never_waits_under_the_vault_for_the_renewal_it_requests(service, monkeypatch):
    """Defect: a create asked the renewer for an early renewal when its intent committed, then waited under the vault
    boundary for that renewal's coordinator call, because its later steps took the report lock that the renewal holds
    across the call."""
    root, manager = service.root, service.manager
    renew, request, confirm = manager.client.renew, manager.request_store_renewal, admission.confirm_pending_create
    in_call, left = threading.Event(), threading.Event()
    began, held = [], []

    def slow_coordinator(token, **claims):
        if authority.PENDING_CREATE in store_meta(root) and not left.is_set():
            in_call.set()
            # The renewal holds the report lock until the create has left the vault boundary. The bound breaks a hang
            # and stays under the lease's time to live, which the held renewal cannot extend.
            held.append(left.wait(15))
        return renew(token, **claims)

    def requesting():
        request()
        if not in_call.is_set():
            # The create goes on under the vault boundary only once its renewal is in the coordinator call.
            began.append(in_call.wait(30))

    def leaving(runtime, binding, **options):
        # The create's head check runs after the vault boundary ends.
        left.set()
        return confirm(runtime, binding, **options)

    monkeypatch.setattr(manager.client, "renew", slow_coordinator)
    monkeypatch.setattr(manager, "request_store_renewal", requesting)
    monkeypatch.setattr(admission, "confirm_pending_create", leaving)

    try:
        created = create_daily(root)
    except OpError as error:
        created = error

    assert began == [True] and held == [True]
    assert not isinstance(created, OpError) and operational(created)["status"] == "committed"


def test_a_resent_create_does_not_hold_the_vault(service, monkeypatch):
    """Defect: each resend of a pending create walked the store's chain and made a whole publication attempt
    under the vault boundary, so a resend held every write of the vault for as long as the copy."""
    root = service.root
    monkeypatch.setattr(admission, "ATTEMPT_MARGIN_SECONDS", 4.5, raising=False)
    copies = HeldCopies(monkeypatch)
    cutovers_wait(monkeypatch)  # only the resend finishes this create
    # The writer lease answers a resend under the same idempotency key from its stored terminal; a resend that
    # reaches the store carries the request identity, under another key.
    request = {"mutation_request_id": str(uuid.uuid4())}
    assert operational(create_daily(root, **request))["status"] == "committed"
    _until(lambda: copies.held() == 1)
    attempts, walks = [], []
    publish, walk = admission._publish_current_epoch, chain.verify_store_chain_range
    monkeypatch.setattr(admission, "_publish_current_epoch",
                        lambda *args, **kwargs: attempts.append(1) or publish(*args, **kwargs))
    monkeypatch.setattr(chain, "verify_store_chain_range",
                        lambda *args, **kwargs: walks.append(1) or walk(*args, **kwargs))

    resent = create_daily(root, "daily-create-resent", **request)

    # It commits nothing: the answer replays the create's commit and says the collection still waits.
    assert operational(resent)["status"] == "replayed"
    assert resent["warnings"][0].startswith("collection_publication_pending")
    assert attempts == [] and walks == []
    assert append(root, CID, "During the copy")["outcome"] == "committed"
    copies.release()
    _until(lambda: published(root), seconds=60)
    assert DAILY not in routed(root)

    finished = create_daily(root, "daily-create-finished", **request)

    assert operational(finished)["status"] == "replayed" and not finished.get("warnings")
    assert DAILY in routed(root) and authority.PENDING_CREATE not in store_meta(root)
    assert attempts == []


@pytest.mark.parametrize("lost_after", ["install", "displace", "publish"])
def test_an_adopter_finishes_a_routine_create(service, monkeypatch, tmp_path, lost_after):
    """Defect: a replica published while a create was pending carries its intent, so an adopter or a restore
    refused it, or cleared the intent and admitted the collection without ever routing it."""
    root = service.root
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)  # the first host stops before it cuts over
    assert operational(create_daily(root))["status"] == "committed"
    late[0] = False
    _until(lambda: published(root), seconds=60)
    # The flush hands off at a replica that carries the create and its intent. A loaded host can need more than the
    # default stop budget for it, which this test does not cover.
    service.stop(deadline=time.monotonic() + 60)
    assert installed(root, f"SELECT 1 FROM store_meta WHERE key = '{authority.PENDING_CREATE}'")
    assert DAILY not in routed(root)
    waiting[0] = False
    marker = authority.marker_path(root)
    agreed = marker.read_bytes()
    use_adopter_state(monkeypatch, tmp_path)

    def adopt():
        runtime._SERVERS.pop(root, None)
        runtime._SERVED.pop(root, None)
        return Service(root, writer_lease.start_server_lifecycle())

    marker.write_bytes(agreed + b"\n")  # neither the create's expected marker nor its target
    unrelated = adopt()
    try:
        _until(lambda: unrelated.manager.status().get("collection_store", {}).get("code")
               == "COLLECTION_STORE_SYNC_PENDING", seconds=60)  # a loaded host takes long to start the adopter
    finally:
        with suppress(OpError):
            unrelated.stop()
    marker.write_bytes(agreed)

    # Lose the first adopter after installation, while the coordinator still names the previous instance.
    with monkeypatch.context() as interrupted:
        installed_copy = threading.Event()

        publish = replica.publish_replica

        if lost_after == "displace":
            rename = replica._Publisher.rename

            def lose_target(publisher, file, leaf, **kwargs):
                if leaf == connection.STORE_FILENAME:
                    raise OSError("the interrupted process cannot finish the swap")
                result = rename(publisher, file, leaf, **kwargs)
                if "replica-aside" in leaf:
                    raise OSError("the previous replica has moved aside")
                return result

            interrupted.setattr(replica._Publisher, "rename", lose_target)

        def no_report(*args, **kwargs):
            if not installed_copy.is_set() and lost_after != "install":
                result = publish(*args, **kwargs)
                if lost_after == "displace":
                    assert result.status == "retry_pending" and not replica.replica_path(root).exists()
                else:
                    assert result.status == "published"
            installed_copy.set()
            return replica.PublicationResult("retry_pending", reason="publication interrupted", stopped=True)

        interrupted.setattr(replica, "publish_replica", no_report)
        first = adopt()
        try:
            assert installed_copy.wait(60)
            assert authority.PENDING_CREATE in store_meta(root) and DAILY not in routed(root)
        finally:
            with suppress(OpError):
                first.stop()
    if lost_after == "displace":
        assert not replica.replica_path(root).exists()

    adopter = adopt()
    try:
        _until(lambda: adopter.manager.status().get("collection_store", {}).get("status") == "admitted", seconds=60)
        _until_routed(root, seconds=60)
        assert append(root, DAILY, "Daily row")["outcome"] == "committed"
    finally:
        adopter.stop(deadline=time.monotonic() + 60)


def test_unresolved_ownership_withholds_ambiguous_records_but_keeps_disjoint_notes_usable(service, tmp_path):
    """An unreadable intent cannot supply a complete negative for a collection-layer path."""
    root = service.root
    service.stop()
    with closing(sqlite3.connect(connection.store_path(root))) as conn:
        conn.execute("INSERT INTO store_meta(key,value) VALUES (?, '{\"version\": 1}')", (authority.PENDING_CREATE,))
        conn.commit()
    with coordinator(tmp_path / "replaced.sqlite"):  # a replaced coordinator keeps the store unopened
        runtime._SERVERS.pop(root, None)
        runtime._SERVED.pop(root, None)
        replaced = Service(root, writer_lease.start_server_lifecycle())
        try:
            _until(lambda: getattr(runtime._SERVERS.get(root), "refusal", None) is not None)

            before = ab_bytes(root)
            with pytest.raises(OpError, match="COLLECTION_STORE_UNAVAILABLE"):
                call(root, "record_memory", action="append", collection=KEY, item={"title": "File row"},
                     item_key=ROW, why="file write")
            assert ab_bytes(root) == before
            note = "Knowledge Base/Notes/Independent.md"
            (root / note).parent.mkdir(parents=True, exist_ok=True)
            (root / note).write_text("Ordinary note.\n")
            assert "Ordinary note" in call(root, "read_memory", path=note)["body"]
        finally:
            replaced.stop()


def test_lost_store_custody_keeps_file_writes_and_renewal_available(service, monkeypatch):
    """A store custody refusal must not disable knowledge and file collections behind its enrolled fence."""
    root = service.root
    service.stop()
    marker = authority.marker_path(root)
    before_marker = marker.read_bytes()
    protected = {path: path.read_bytes() for path in (root / manifest_path()).parent.rglob("*") if path.is_file()}
    before_head = service.manager.client.status().collection_store_head
    (root / "Knowledge Base/.stfolder").mkdir()
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_IDLE_SECONDS", "0")
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        assert call(root, "record_memory", action="append", collection=KEY,
                    item={"title": "File row after custody loss"}, item_key=LATER,
                    why="file authority remains available")["outcome"] == "committed"
        assert titles(root, KEY) == ["File row after custody loss"]

        note = {
            "content": "# Restart observation\n\n- [review state] File knowledge remains available.\n",
            "title": "Restart observation", "slug": "restart-observation", "suggestions": False,
        }
        draft = call(root, "remember", validate_only=True, **note)
        saved = call(root, "remember", draft_id=draft["draft_id"], draft_hash=draft["draft_hash"],
                     draft_token=draft["draft_token"], **note)
        assert "File knowledge remains available." in call(root, "read_memory", path=saved["path"], include_raw=True)["content"]

        acquired = restarted.manager.client.status()
        _until(lambda: restarted.manager.status()["last_renew_age_seconds"] is not None)
        renewed = restarted.manager.client.status()
        assert renewed.holder == acquired.holder == restarted.manager.config.replica_id
        assert renewed.fencing_token == acquired.fencing_token
        assert renewed.collection_store_head == before_head
        assert replica.file_writer_marker(root, renewed) is None  # GET is not an acquisition receipt.
        refused(lambda: call(root, "record_memory", action="append", collection=CID,
                             item={"title": "Must remain uncommitted"}, why="store custody is unavailable"),
                "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        summary = manifest_path().replace("_collection.md", "Items/_summary.md")
        with pytest.raises((OpError, ValueError), match="COLLECTION_VIEW_PATH"):
            call(root, "manage_memory_file", operation="create", path=summary, overwrite=True,
                 content="# Generic overwrite\n\nDirect changes stay refused.\n")
        with request_scope(OWNER), restarted.manager.writer_authority_guard(vault_root=root):
            refused(lambda: vault.batch_atomic_write([
                vault.PlannedWrite(root / "Knowledge Base/unowned.md", "Unowned.\n",
                                   ensure_directories=((root / summary).parent / "nested",)),
            ], vault_root=root, post_commit_fanout=False), "COLLECTION_VIEW_PATH")
            refused(lambda: reserved_paths.move_generic_path(
                root, "Knowledge Base/Records", "Knowledge Base/Archived", source_kind="directory",
            ), "COLLECTION_VIEW_PATH")
        assert not ((root / summary).parent / "nested").exists()
        assert not (root / "Knowledge Base/Archived").exists()
        assert {path: path.read_bytes() for path in protected} == protected
        assert marker.read_bytes() == before_marker
        with request_scope(OWNER), restarted.manager.writer_authority_guard(vault_root=root):
            refuse_paths = authority.refuse_view_paths

            def removed_before_validation(*args, **kwargs):
                # Withdraw after the file proof without changing the renewal thread's marker reader.
                marker.unlink()
                return refuse_paths(*args, **kwargs)

            with monkeypatch.context() as gap:
                gap.setattr(authority, "refuse_view_paths", removed_before_validation)
                refused(lambda: vault.batch_atomic_write([
                    vault.PlannedWrite(root / "Knowledge Base/unowned.md", "Unpublished.\n"),
                ], vault_root=root, post_commit_fanout=False), "COLLECTION_STORE_MARKER_CONFLICT")
        marker.write_bytes(before_marker)
        assert not (root / "Knowledge Base/unowned.md").exists()
        (root / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Records/Work/Items\n")
        with request_scope(OWNER), restarted.manager.writer_authority_guard(vault_root=root):
            with pytest.raises(ValueError, match="WRITE_REFUSED.*excluded"):
                vault.batch_atomic_write([vault.PlannedWrite(root / summary, "Unpublished.\n")],
                                         vault_root=root, post_commit_fanout=False)
    finally:
        marker.write_bytes(before_marker)
        restarted.stop()
    assert restarted.manager.client.status().collection_store_head == before_head


@pytest.mark.parametrize("withdrawal", ["removed", "malformed", "legacy", "changed"])
def test_a_file_publication_rechecks_its_acquired_marker_after_staging(service, monkeypatch, withdrawal):
    """A fallback granted before staging cannot survive a withdrawn or changed routing basis."""
    root = service.root
    service.stop()
    marker = authority.marker_path(root)
    before = marker.read_bytes()
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    validate = vault._validate_batch_write_access
    staged = []

    def withdraw(*args, **kwargs):
        validate(*args, **kwargs)
        if not staged:
            staged.append(True)
            if withdrawal == "removed":
                marker.unlink()
            elif withdrawal == "malformed":
                marker.write_bytes(b"{")
            elif withdrawal == "legacy":
                marker.write_text(json.dumps({**json.loads(before), "version": 1}))
            else:
                marker.write_bytes(before + b"\n")

    target = root / "Knowledge Base/unpublished.md"
    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        with request_scope(OWNER), restarted.manager.writer_authority_guard(vault_root=root):
            monkeypatch.setattr(vault, "_validate_batch_write_access", withdraw)
            with pytest.raises(OpError, match="WRITER_LEASE_REQUIRED"):
                vault.batch_atomic_write([vault.PlannedWrite(target, "Unpublished.\n")],
                                         vault_root=root, post_commit_fanout=False)
        assert staged and not target.exists()
    finally:
        marker.write_bytes(before)
        restarted.stop()


def test_no_runtime_file_authority_requires_current_replica_bytes_and_intent_at_the_same_head(service, monkeypatch):
    """Unpublished export metadata and replaced replicas do not change the business head but withdraw file authority."""
    root = service.root
    service.stop()
    marker = authority.read_marker(root)
    original = store_meta(root)
    installed = replica.replica_path(root)
    before_replica = installed.read_bytes()
    before_head = service.manager.client.status().collection_store_head
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())

    def append():
        return call(root, "record_memory", action="append", collection=KEY,
                    item={"title": "Unrelated file row"}, item_key=LATER, why="file authority")

    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        assert restarted.manager.ensure_writer().granted
        intent = {"version": 2, "kind": authority.EXPORT, "request_id": "export:interrupted",
                  "plan_id": "unpublished-export", "expected_marker": marker.decode(), "why": "return to files",
                  "exported_at": "20261018T000000Z",
                  "collections": [{name: entry[name] for name in ("collection_id", "manifest_path", "source_path")}
                                  for entry in json.loads(marker)["collections"]]}
        with closing(sqlite3.connect(connection.store_path(root))) as store:
            store.execute("INSERT INTO store_meta(key,value) VALUES (?,?)", (authority.PENDING_CREATE, json.dumps(intent)))
            store.commit()
        assert store_meta(root)[schema.META_COMMIT_SEQ] == original[schema.META_COMMIT_SEQ]
        assert replica._intent_digest(store_meta(root)) != original.get(schema.META_PUBLISHED_INTENT_SHA256)
        refused(append, "WRITER_LEASE_REQUIRED")
        with closing(sqlite3.connect(connection.store_path(root))) as store:
            store.execute("DELETE FROM store_meta WHERE key=?", (authority.PENDING_CREATE,))
            store.commit()
        installed.write_bytes(before_replica + b"unpublished")
        refused(append, "WRITER_LEASE_REQUIRED")
        installed.write_bytes(before_replica)
        assert append()["outcome"] == "committed"
        assert restarted.manager.client.status().collection_store_head == before_head
    finally:
        installed.write_bytes(before_replica)
        restarted.stop()


def test_no_runtime_file_authority_requires_every_canonical_collection_and_its_actual_source(service):
    """A syntactically valid marker cannot omit canonical ownership or move it away from the actual source."""
    root = service.root
    call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
         why="a second canonical collection")
    service.stop()
    marker = authority.marker_path(root)
    before = marker.read_bytes()
    complete = json.loads(before)
    before_files = {path: path.read_bytes() for path in (root / A_PATH).parent.rglob("*") if path.is_file()}
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        omitted = {**complete, "collections": [entry for entry in complete["collections"] if entry["collection_id"] != CID]}
        changed = json.loads(before)
        changed["collections"][0]["source_path"] = "Knowledge Base/Records/OtherSource"
        for invalid in (omitted, changed):
            raw = json.dumps(invalid).encode()
            assert authority.parse_marker(root, raw)["version"] == 2
            marker.write_bytes(raw)
            refused(lambda: call(root, "record_memory", action="append", collection=KEY,
                                 item={"title": "Must stay uncommitted"}, item_key=LATER,
                                 why="ownership is unverified"), "WRITER_LEASE_REQUIRED")
        assert {path: path.read_bytes() for path in (root / A_PATH).parent.rglob("*") if path.is_file()} == before_files
    finally:
        marker.write_bytes(before)
        restarted.stop()


def test_the_file_ownership_reader_exposes_declarations_and_head_without_item_payloads(service):
    """The fallback metadata reader must not turn custody refusal into general canonical row access."""
    root = service.root
    marker = authority.parse_marker(root, authority.read_marker(root))
    with closing(connection.open_ownership_reader(connection.store_path(root))) as reader:
        reader.execute("BEGIN")
        assert {row[0] for row in reader.execute("SELECT collection_id FROM collections")} == {CID}
        for entry in marker["collections"]:
            authority.require_selected(reader, marker, entry, root=root)
        with pytest.raises(sqlite3.DatabaseError):
            reader.execute("SELECT body FROM items").fetchall()
        with pytest.raises(sqlite3.DatabaseError):
            reader.execute("SELECT created_txn FROM collections").fetchall()
        with pytest.raises(sqlite3.DatabaseError):
            reader.execute("UPDATE store_meta SET value='changed' WHERE key='store_id'")
    with closing(connection.open_head_reader(connection.store_path(root))) as reader:
        with pytest.raises(sqlite3.DatabaseError):
            reader.execute("SELECT collection_id FROM collections").fetchall()


def test_a_direct_file_move_rechecks_fallback_authority_after_its_plan(service, monkeypatch):
    """A binary move has no later Markdown batch to notice a marker withdrawn after its plan."""
    from evermatter import move_file

    root = service.root
    service.stop()
    marker = authority.marker_path(root)
    before = marker.read_bytes()
    source, destination = "Knowledge Base/ordinary.bin", "Knowledge Base/moved.bin"
    (root / source).write_bytes(b"ordinary bytes")
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    rename = move_file._held_rename

    def withdraw(*args, **kwargs):
        marker.unlink()
        return rename(*args, **kwargs)

    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        monkeypatch.setattr(move_file, "_held_rename", withdraw)
        with pytest.raises((OpError, ValueError), match="WRITER_LEASE_REQUIRED"):
            call(root, "manage_memory_file", operation="move", old_path=source,
                 new_path=destination, update_wikilinks=False)
        assert (root / source).read_bytes() == b"ordinary bytes" and not (root / destination).exists()
    finally:
        marker.write_bytes(before)
        restarted.stop()


def test_a_failed_delete_restores_its_bytes_after_the_fallback_marker_is_withdrawn(service, monkeypatch):
    """A checkpoint failure after the trash rename must not strand bytes when the forward grant disappears."""
    from evermatter import graph_sync

    root = service.root
    service.stop()
    marker = authority.marker_path(root)
    before = marker.read_bytes()
    source = "Knowledge Base/ordinary.bin"
    (root / source).write_bytes(b"original bytes")
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())

    def fail_after_rename(transition):
        assert transition.renamed and not (root / source).exists()
        marker.unlink()
        raise PermissionError("checkpoint unavailable")

    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        monkeypatch.setattr(graph_sync.GraphLifecycleTransition, "publish_checkpoint", fail_after_rename)
        with pytest.raises(ValueError, match="GRAPH_SYNC_CHECKPOINT_FAILED"):
            call(root, "manage_memory_file", operation="delete", path=source, confirm=True)
        assert (root / source).read_bytes() == b"original bytes"
        assert not list((root / "Knowledge Base/_trash").rglob("ordinary.bin"))
    finally:
        marker.write_bytes(before)
        restarted.stop()


def test_a_failed_move_restores_its_bytes_after_the_fallback_marker_is_withdrawn(service, monkeypatch):
    """A failed link publication must still undo its completed rename after fallback authority disappears."""
    from evermatter import move_file

    root = service.root
    service.stop()
    marker = authority.marker_path(root)
    before = marker.read_bytes()
    source, destination = "Knowledge Base/ordinary.md", "Knowledge Base/moved.md"
    original = "# Original\n\nOrdinary content.\n"
    (root / source).write_text(original)
    (root / "Knowledge Base/referrer.md").write_text("# Referrer\n\n[[ordinary]]\n")
    (root / "Knowledge Base/.stfolder").mkdir()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    restarted = Service(root, writer_lease.start_server_lifecycle())

    def fail_after_rename(*args, **kwargs):
        assert not (root / source).exists() and (root / destination).read_text() == original
        marker.unlink()
        raise PermissionError("link publication unavailable")

    try:
        _until(lambda: runtime._SERVERS[root].refusal[0] == "COLLECTION_STORE_CUSTODY_UNVERIFIED")
        monkeypatch.setattr(move_file, "batch_atomic_write", fail_after_rename)
        with pytest.raises(PermissionError, match="link publication unavailable"):
            call(root, "manage_memory_file", operation="move", old_path=source, new_path=destination)
        assert (root / source).read_text() == original and not (root / destination).exists()
        assert (root / "Knowledge Base/referrer.md").read_text() == "# Referrer\n\n[[ordinary]]\n"
    finally:
        marker.write_bytes(before)
        restarted.stop()


def test_a_revise_cannot_turn_an_empty_summary_collection_into_an_items_mode_one(service):
    """Defect: once its summary page publishes, an empty summary collection revised back to
    Markdown items without view_mode becomes an items-mode store collection outside the release gate."""
    root = service.root
    empty = "88888888-8888-4888-8888-888888888888"
    path = manifest_path().replace("Work", "Empty")
    text = sqlite_text(manifest_text().replace(CID, empty).replace("title: Work", "title: Empty"))
    call(root, "record_memory", action="create", manifest_path=path, manifest_text=text, why="empty")

    def published():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT state FROM projection_state WHERE collection_id=? AND kind='summary'",
                                  (empty,)).fetchone() == ("current",)

    _until(published)  # no pending publication masks a mode change any more
    guards = call(root, "record_memory", action="inspect", collection=empty)["lifecycle_guards"]
    # A sqlite collection's view mode is summary by default, so only the strategy edit can reach items mode.
    refused(lambda: call(root, "record_memory", action="revise", collection=empty, why="items mode",
                         manifest_text=text.replace("view_mode: summary\n", "")
                         .replace("strategy: sqlite\n", "strategy: markdown-items\n"), **guards),
            "COLLECTION_STORE_SUMMARY_REQUIRED")


def test_a_collection_whose_publication_is_refused_does_not_stall_the_views_of_others(service, caplog):
    """Defect: a withheld row refuses its collection's whole publishing write, and that refusal stops a
    collection sorting after it from publishing its new views."""
    root = service.root

    def pending(cid):
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT COUNT(*) FROM projection_state WHERE collection_id=? AND state='pending'",
                                  (cid,)).fetchone()[0]

    call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
         why="a collection that sorts before Work")
    call(root, "record_memory", action="append", collection=DAILY, item={"title": "Daily row"}, why="first row")
    _until(lambda: pending(DAILY) == 0 and pending(CID) == 0)
    # A summary row's path is its manifest, so withholding it refuses every write to Daily.
    (root / "Knowledge Base/_access.yaml").write_text("excluded: [Records/Daily/_collection.md]\n")
    call(root, "record_memory", action="append", collection=CID, item={"title": "Later row"}, item_key=LATER,
         why="a write beside the refused collection")
    _until(lambda: pending(CID) == 0)
    assert titles(root, CID) == ["Canonical", "Later row"]
    assert pending(DAILY) > 0  # visibly pending, not published
    assert "could not publish" not in caplog.text


def test_a_coordinator_that_never_enrolled_the_store_names_adopt_local_which_serves_it(
        service, tmp_path, capsys):
    """Defect: a vault whose coordinator never enrolled its store (a copy, or a replaced coordinator)
    tells the owner to run `collections create`, which refuses CREATE_CONFLICT; the refusal repeats
    its code; or adopt-local, run in the same process after the service stops, refuses as opening."""
    root = service.root
    service.stop()
    with coordinator(tmp_path / "replaced-coordinator.sqlite"):
        replaced = Service(root, writer_lease.start_server_lifecycle())
        try:
            with pytest.raises(OpError) as refusal:
                titles(root, CID)
        finally:
            replaced.stop()
        assert refusal.value.code == "COLLECTION_STORE_ADOPTION_REQUIRED"
        assert "evermatter collections adopt-local" in refusal.value.message
        assert refusal.value.code not in refusal.value.message
        with pytest.MonkeyPatch.context() as shell:  # the owner's offline step, in this same process
            shell.setenv(OPERATOR, "operator")
            adopt = ["adopt-local", "--vault", str(root), "--why", "the coordinator was replaced"]
            assert cli._collections_main([*adopt, "--dry-run"]) == 0, capsys.readouterr().err
            preview = json.loads(capsys.readouterr().out)
            assert cli._collections_main([*adopt, "--preview-id", preview["preview_id"]]) == 0, capsys.readouterr().err
        adopted = Service(root, writer_lease.start_server_lifecycle())
        try:
            assert titles(root, CID) == ["Canonical"]
        finally:
            adopted.stop()


def test_a_host_whose_marker_predates_a_retire_refuses_as_retired_not_adopt_local(service, tmp_path):
    """Defect: a host still holding the store marker after the coordinator retired the fence says
    the coordinator never enrolled the store and names adopt-local, which refuses that marker."""
    root = service.root
    service.stop()
    marker = authority.parse_marker(root, authority.read_marker(root))
    SQLiteLeaseStore(tmp_path / "coordinator.sqlite").retire_collection_store_fence(
        "gate", expected_generation=marker["collection_store_fence"]["generation"],
        capability="collections-store-v1", store_id=marker["store_id"])
    stale = Service(root, writer_lease.start_server_lifecycle())
    try:
        with pytest.raises(OpError) as refusal:
            titles(root, CID)
    finally:
        stale.stop()
    assert refusal.value.code == "COLLECTION_STORE_RETIRED"
    assert "adopt-local" not in refusal.value.message


def _finish_after_restart(found, continuation):
    """The restarted service, in a fresh interpreter: nothing here calls run_jobs."""
    capability.RELEASED = ON
    manager = writer_lease.start_server_lifecycle()
    try:
        deadline = time.monotonic() + 60
        while (status := imported(found.root, mode="status", continuation=continuation))["state"] == "running":
            assert time.monotonic() < deadline, status
            time.sleep(0.1)
    finally:
        manager.close()
    return status["state"], status["rows"]["imported"]


def test_an_import_started_before_a_restart_completes_on_the_restarted_service(service, tmp_path, monkeypatch):
    """Defect: import jobs advance only when something outside the service calls run_jobs, so a
    restart strands a running import."""
    root = service.root
    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 5)
    monkeypatch.setattr(capability, "RELEASED", ON)
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(60)), SOURCE)
    with monkeypatch.context() as pending:
        # One import tick may finish a small import; this service must leave it running.
        pending.setattr(runtime.StoreServer, "_import_tick", lambda self: runtime.IMPORT_IDLE_SECONDS)
        job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
        monkeypatch.setattr(capability, "RELEASED", frozenset())  # this service stops advancing it
        service.stop()
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        state, progress = reader.execute("SELECT state,progress_json FROM import_jobs").fetchone()
    assert state == "running" and json.loads(progress)["imported"] < 60
    restarted = functools.partial(_finish_after_restart, continuation=job["continuation"])
    assert run_host(tmp_path, tmp_path / "state", "restart", restarted, root=root,
                    database=tmp_path / "coordinator.sqlite") == ("complete", 60)


def test_a_running_import_writes_nothing_while_the_vault_serves_read_only(service, monkeypatch):
    """Defect: the mode refuses new calls only, so a job that began before it kept adding rows to the vault."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(60)), SOURCE)
    advance, ticked = runtime.StoreServer._import_tick, threading.Event()
    monkeypatch.setattr(runtime.StoreServer, "_import_tick", lambda self: runtime.IMPORT_IDLE_SECONDS)
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)

    def observed(self):
        due = advance(self)
        ticked.set()
        return due

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setattr(runtime.StoreServer, "_import_tick", observed)
    assert ticked.wait(30)
    held = imported(root, mode="status", continuation=job["continuation"])
    counted = serving_vault.refresh_drain_counts(root)[1]["running_imports"]
    monkeypatch.delenv("EVERMATTER_VAULT_READ_ONLY")
    _until(lambda: imported(root, mode="status", continuation=job["continuation"])["state"] == "complete")
    assert (held["state"], held["rows"]["imported"]) == ("running", 0)
    # Zero would tell the operator that the vault is drained and the copy holds every row.
    assert (counted, serving_vault.refresh_drain_counts(root)[1]["running_imports"]) == (1, 0)


def test_import_status_polling_does_not_restart_blocked_summary_publication(service, monkeypatch):
    """Progress checks must not make the store actor repeatedly wait on a busy vault."""
    import threading

    root = service.root
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(1001)), SOURCE)
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)

    def complete():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT state FROM import_jobs").fetchone()[0] == "complete"

    _until(complete)
    initial = imported(root, mode="status", continuation=job["continuation"])
    assert initial["rows"]["imported"] == 1001
    appended, resume = threading.Event(), threading.Event()
    serve = runtime.StoreServer._serve

    def pending_before_maintenance(server, request):
        serve(server, request)
        if isinstance(request.result, dict) and request.result.get("item_key") == LATER:
            appended.set()
            assert resume.wait(5), "the test did not release the store actor"

    monkeypatch.setattr(runtime.StoreServer, "_serve", pending_before_maintenance)
    boundary = service.manager._mutation_coordinator_for(root)
    ordinary_timeout = service.manager._mutation_timeout_seconds
    guard = service.manager.consistency_guard
    rejected_operations = []

    @contextmanager
    def observed_guard(*args, **kwargs):
        entered = False
        try:
            with guard(*args, **kwargs) as held:
                entered = True
                yield held
        except OpError as error:
            if not entered and error.code == "MUTATION_BUSY":
                rejected_operations.append(kwargs.get("operation"))
            raise

    monkeypatch.setattr(service.manager, "consistency_guard", observed_guard)

    def refusals():
        # These two operation labels belong to the complete ownership proof protocol.
        return [operation for operation in rejected_operations
                if operation not in ("collection_ownership_read", "collection_ownership_release")]

    try:
        assert call(root, "record_memory", action="append", collection=CID, item_key=LATER,
                    item={"title": "Pending summary"}, why="pending summary")["outcome"] == "committed"
        assert appended.wait(2)
        # The independent replica publisher can still own the boundary during setup.
        with boundary.hold(timeout_seconds=ordinary_timeout, operation="test-summary-holder", holder_kind="foreground"):
            with monkeypatch.context() as held_timeout:
                # Keep only the deliberate refusal inside the normal maintenance backoff window.
                held_timeout.setattr(service.manager, "_mutation_timeout_seconds", 0.1)
                resume.set()
                _until(lambda: bool(refusals()))
                # A status poll is a read: its ownership proof is a reader snapshot that `finish` compares,
                # so it answers past an unrelated boundary holder instead of waiting on the busy vault.
                held = imported(root, mode="status", continuation=job["continuation"])
                assert held["state"] == "complete" and held["rows"] == initial["rows"]
                assert len(refusals()) == 1
        for _ in range(3):
            status = imported(root, mode="status", continuation=job["continuation"])
            assert status["state"] == "complete" and status["rows"] == initial["rows"]
            time.sleep(0.15)
        assert len(refusals()) == 1
    finally:
        resume.set()
    page = root / manifest_path().replace("_collection.md", "Items/_summary.md")
    # An ordinary mutation still wakes publication after the held boundary clears.
    call(root, "record_memory", action="append", collection=CID,
         item={"title": "Publication resumed"}, why="resume publication")
    _until(lambda: page.exists() and "1004 committed rows" in page.read_text())


@pytest.mark.parametrize("selector", [CID, "Work"], ids=["by id", "by title"])
def test_import_status_answers_from_a_snapshot_while_a_batch_keeps_the_store_thread(service, monkeypatch, selector):
    """Defect: status queued behind a running batch on the one store thread, so a long batch made every
    poll wait out its queue budget and refuse COLLECTION_STORE_BUSY. A title queued there too, only to
    learn which collection it names."""
    from evermatter.collection_store.writer import CollectionWriter

    root = service.root
    _retitle(root, A_PATH, "Legacy")  # so that only C holds the title "Work"
    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 5)
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(40)), SOURCE)
    in_batch, release = threading.Event(), threading.Event()
    upsert, batches = CollectionWriter.bulk_upsert_records, []

    def third_batch_waits(self, *args, **kwargs):
        batches.append(kwargs.get("request_id"))
        if len(batches) == 3:
            in_batch.set()
            assert release.wait(30), "the test did not release the batch"
        return upsert(self, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "bulk_upsert_records", third_batch_waits)
    queued = []
    serve_call = runtime.StoreServer._call
    monkeypatch.setattr(runtime.StoreServer, "_call", lambda server, work, **kw: (
        queued.append(threading.get_ident()), serve_call(server, work, **kw))[1])
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
    try:
        assert in_batch.wait(30)
        queued.clear()
        status = imported(root, collection=selector, mode="status", continuation=job["continuation"])
        assert queued == []  # it never entered the store thread's queue, which the held batch keeps
        assert (status["state"], status["rows"]["imported"], status["resumable"], status["cancellable"]) == (
            "running", 10, False, True)
        assert status["authority"] == "current"  # the snapshot runs the same fresh authority check
        activity = status["activity"]
        assert (activity["phase"], activity["batch"], activity["timed_batches"]) == ("writing", 2, 2)
        assert activity["phase_ms"] >= 0 and activity["since"] is not None
        last = activity["last_batch"]
        assert (last["batch"], last["rows"]) == (1, 5) and last["wait_ms"] >= 0 and last["hold_ms"] >= 0
        assert activity["longest_hold"]["hold_ms"] >= last["hold_ms"]
        assert set(activity["timings_ms"]) == {"read", "wait", "hold"}
        assert activity["rows_per_second"] > 0 and activity["eta_seconds"] > 0
    finally:
        release.set()
    _until(lambda: imported(root, mode="status", continuation=job["continuation"])["state"] == "complete")
    done = imported(root, mode="status", continuation=job["continuation"])
    # The job no longer runs here, so nothing this host timed describes it.
    assert set(done["activity"].values()) == {None} and (done["resumable"], done["cancellable"]) == (False, False)


@pytest.mark.query_deadline
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
def test_a_records_query_reads_the_last_commit_while_the_store_thread_is_busy(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget
    from evermatter.governance import egress, receipts
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    page = call(root, "remember", title="Receipt target", slug="receipt-target", suggestions=False,
                content="# Receipt target\n\n- [operating constraint] Check the receipt.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID,
                item={"title": "With a path", "target_path": page}, why="release receipt fixture")["outcome"] == "committed"
    query = dict(action="query", collection=CID, limit=10, columns=["title", "target_path"])
    expected = call(root, "record_memory", **query)
    with pytest.raises(OpError) as idle_refusal:
        call(root, "record_memory", **{**query, "columns": ["fixture_unlisted"]})
    entered, release = threading.Event(), threading.Event()
    server = runtime._server(root)
    lease_status = service.manager.client.status
    remaining = []
    timed_out = False
    late_calls = []
    receipt_after_reader = []
    spend_on_receipt = None
    cap_receipt_evidence = False
    receipt_overran = False
    handoff_during_authority = False
    recorded_releases = []
    caller = threading.get_ident()

    def status():
        if timed_out and threading.get_ident() == caller:
            late_calls.append(True)
        check = request_budget.store_read_checkpoint()
        # The lease-move step runs on relaxed limits, so its budget says nothing about the shipped one.
        if check is not None and check.wait_for_store_read_slot and not handoff_during_authority:
            remaining.append(check.remaining())
        return lease_status()

    admit = server.runtime._admit

    def admit_then_handoff(token, *, reads=False):
        admit(token, reads=reads)
        check = request_budget.store_read_checkpoint()
        if handoff_during_authority and check is not None and check.wait_for_store_read_slot:
            with service.manager._lock:
                # A move of the lease, not a flush that keeps it: only a move ends a read's authority.
                service.manager._store_handoff = service.manager._store_lease_moving = True

    monkeypatch.setattr(service.manager.client, "status", status)
    monkeypatch.setattr(server.runtime, "_admit", admit_then_handoff)
    emit_receipt = egress.emit_boundary_receipt
    append_target = receipts._receipt_append_target
    append_event = receipts.append_event
    elapsed_ms = query_runtime.Deadline.elapsed_ms

    def cpu_elapsed(deadline):
        return deadline.cpu_ms + 1 if receipt_overran else elapsed_ms(deadline)

    def emit(collector, **kwargs):
        nonlocal receipt_overran
        check = request_budget.current_checkpoint()
        if check is not None and check.bound_disclosure:
            path = connection.store_path(root)
            limits = query_runtime.QueryLimits(profile="records")
            with query_runtime.query_snapshot(path, limits=limits), query_runtime.query_snapshot(path, limits=limits):
                receipt_after_reader.append(check.remaining())
        with monkeypatch.context() as bounded:
            if cap_receipt_evidence:
                bounded.setattr(receipts, "_DETACHED_EVIDENCE_ENTRY_LIMIT", 1)
            appended = emit_receipt(collector, **kwargs)
        if not appended and spend_on_receipt == "empty":
            receipt_overran = True
        return appended

    def after_preparing_receipt(*args, **kwargs):
        nonlocal receipt_overran
        path = append_target(*args, **kwargs)
        receipt_overran = spend_on_receipt == "before"
        return path

    def record_release(*args, **kwargs):
        nonlocal receipt_overran
        result = append_event(*args, **kwargs)
        if kwargs["event_type"] == "disclosure" and any(
            outcome.get("decision") == "released" for outcome in kwargs["payload"]["outcomes"]
        ):
            recorded_releases.append(result["event_id"])
            receipt_overran = spend_on_receipt == "after"
        return result

    monkeypatch.setattr(egress, "emit_boundary_receipt", emit)
    monkeypatch.setattr(receipts, "_receipt_append_target", after_preparing_receipt)
    monkeypatch.setattr(receipts, "append_event", record_release)

    def occupy():
        entered.set()
        assert release.wait(10)

    with ThreadPoolExecutor(max_workers=1) as worker:
        busy = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(5)
            with monkeypatch.context() as short:
                short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
                result = call(root, "record_memory", **query)
                with pytest.raises(OpError) as contended_refusal:
                    call(root, "record_memory", **{**query, "columns": ["fixture_unlisted"]})
                short.setattr(query_runtime.Deadline, "elapsed_ms", cpu_elapsed)
                assert len(recorded_releases) == 1
                spend_on_receipt = "before"
                with pytest.raises(OpError) as late_reply:
                    call(root, "record_memory", **query)
                assert len(recorded_releases) == 1
                spend_on_receipt, receipt_overran = "after", False
                marked = call(root, "record_memory", **query)
                assert len(recorded_releases) == 2
                assert marked["rows"] == result["rows"]
                spend_on_receipt, receipt_overran, cap_receipt_evidence = None, False, True
                with pytest.raises(egress.ReceiptUnavailableError, match="retry the request"):
                    call(root, "record_memory", **query)
                assert len(recorded_releases) == 2
                cap_receipt_evidence = False
                spend_on_receipt, receipt_overran = "empty", False
                with pytest.raises(OpError) as late_receipt_free:
                    call(root, "record_memory", **{**query, "columns": ["title"]})
                assert late_receipt_free.value.code == "QUERY_TIMEOUT"
                assert len(recorded_releases) == 2
                spend_on_receipt, receipt_overran = None, False
                handoff_during_authority = True
                # This step checks the answer to a lease move at release, not the shipped budget: on the
                # shipped limits a loaded runner can spend the first attempt's budget before the move.
                shipped_records = query_runtime.PROFILES["records"]
                short.setitem(query_runtime.PROFILES, "records", {**shipped_records, "timeout_ms": 10_000})
                try:
                    with pytest.raises(OpError) as stale_authority:
                        call(root, "record_memory", **query)
                finally:
                    handoff_during_authority = False
                    with service.manager._lock:
                        service.manager._store_handoff = service.manager._store_lease_moving = False
                    short.setitem(query_runtime.PROFILES, "records", shipped_records)
                assert stale_authority.value.code == "COLLECTION_STORE_BUSY", stale_authority.value
                assert len(recorded_releases) == 2
                expired = query_runtime.Deadline.expired

                def record_expiry(deadline):
                    nonlocal timed_out
                    error = expired(deadline)
                    if error is not None:
                        timed_out = True
                    return error

                short.setattr(query_runtime.Deadline, "expired", record_expiry)
                short.setitem(query_runtime.PROFILES, "records", {**query_runtime.PROFILES["records"], "timeout_ms": 0})
                with pytest.raises(OpError) as stopped:
                    call(root, "record_memory", **query)
            assert result["rows"] == expected["rows"]
            assert result["snapshot"] == expected["snapshot"]
            assert contended_refusal.value.code == idle_refusal.value.code == "INVALID_RECORD_QUERY_FIELD"
            assert late_reply.value.code == "QUERY_TIMEOUT"
            assert stopped.value.code == "QUERY_TIMEOUT" and timed_out and not late_calls
            assert len(remaining) >= 2 and all(0 < seconds < query_runtime.WALL_BACKSTOP_MS / 1000 for seconds in remaining)
            assert receipt_after_reader and receipt_after_reader[0] > 0
            assert not busy.done()
        finally:
            release.set()
            busy.result(timeout=5)


# An owner read with no free reader slot answers QUERY_BUSY and never queues (see test_records_reads_last_commit).
@pytest.mark.parametrize("selection", [{"item_key": ROW}, {"aggregate": "distinct:title"}, {"include_agent_history": True}])
def test_contended_records_queries_without_a_qualified_reader_keep_the_store_refusal(
    service, monkeypatch, selection,
):
    from concurrent.futures import ThreadPoolExecutor

    root = service.root
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(10)

    with ThreadPoolExecutor(max_workers=1) as worker:
        busy = worker.submit(runtime._server(root).call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(5)
            with monkeypatch.context() as short:
                short.setattr(service.manager, "_mutation_timeout_seconds", 0.2)
                with pytest.raises(OpError) as refusal:
                    call(root, "record_memory", action="query", collection=CID, **selection)
            assert refusal.value.code == "COLLECTION_STORE_BUSY"
        finally:
            release.set()
            busy.result(timeout=5)


def test_optional_delegated_authority_never_takes_the_owners_records_snapshot_proof(service, monkeypatch):
    """A delegated session reads by the ordinary release path (task 4.3), which decides its session first."""
    from dataclasses import replace

    from evermatter.governance.authorization_session_lifecycle import AuthorizationSessionContext
    from evermatter.governance.egress import AuthorizationSessionDecisionUnavailable

    server = runtime._server(service.root)
    session = AuthorizationSessionContext("session", "owner", "issuer", "cell", "vault", "keyring", 1, 2**31)
    # An unrestricted owner policy alone would qualify. The delegated basis can expire later.
    monkeypatch.setattr(egress, "unrestricted_source_access", lambda *_args, **_kwargs: True)
    with request_scope(OWNER):
        assert server.permits_records_snapshot()
    with request_scope(replace(OWNER, verified_authorization_session=session)):
        assert not server.permits_records_snapshot()
        command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")

        def query():
            return writer_lease.invoke_command(command, service.root, action="query", collection=CID, columns=["title"])

        with pytest.raises(AuthorizationSessionDecisionUnavailable):
            query()


def test_a_filtered_timeline_waits_for_a_busy_store_rather_than_being_refused(service):
    """A timeline result carries no row-list release proof, so a detached read of one could only be refused busy."""
    from concurrent.futures import ThreadPoolExecutor

    root, server = service.root, runtime._server(service.root)
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "Lamp"},
                why="timeline fixture")["outcome"] == "committed"
    occupied, release = threading.Event(), threading.Event()

    def occupy():
        occupied.set()
        assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        assert occupied.wait(5)
        threading.Timer(0.5, release.set).start()
        reply = call(root, "record_memory", action="query", collection=CID, timeline={"field": "title"},
                     filters=[{"column": "title", "op": "eq", "value": "Lamp"}])
        holder.result(5)

    assert [span["value"] for span in reply["spans"]] == ["Lamp"]


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    date: {type: date}\n",
))], indirect=True)
def test_contended_records_infer_default_date_within_one_scan_allowance(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)
    occupied, release = threading.Event(), threading.Event()

    def occupy():
        occupied.set()
        assert release.wait(5)

    query = dict(action="query", collection=CID, columns=["title"], date_from="2026-01-01")
    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(5)
            monkeypatch.setitem(query_runtime.PROFILES["records"], "max_row_visits", 1)
            inferred = call(root, "record_memory", **query)
            explicit = call(root, "record_memory", date_column="date", **query)
            assert inferred["snapshot"] == explicit["snapshot"]
            assert not holder.done()
        finally:
            release.set()
            holder.result(timeout=5)


@pytest.mark.parametrize("persistent", [False, True])
def test_contended_records_keep_packing_within_one_query_allowance(service, monkeypatch, persistent):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter.query_engine import packed

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, columns=["title"])
    expected = call(root, "record_memory", **query)
    occupied, release = threading.Event(), threading.Event()
    packed_rows = packed.rows
    refused = False

    def occupy():
        occupied.set()
        assert release.wait(5)

    def one_overwide_packet(database, *args, **kwargs):
        nonlocal refused
        if persistent or not refused:
            refused = True
            # SQLite can reject the packed result even though the unpacked row fits.
            database.execute("SELECT hex(zeroblob(524289))").fetchone()
        return packed_rows(database, *args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(5)
            with monkeypatch.context() as bounded:
                bounded.setattr(packed, "rows", one_overwide_packet)
                # A packed read that keeps failing falls back to the whole-collection read, which the ordinary
                # release path runs on this thread over the same commit; it does not wait for the held thread.
                actual = call(root, "record_memory", **query)
                assert actual["rows"] == expected["rows"] and actual["snapshot"] == expected["snapshot"]
                assert refused and not holder.done()
        finally:
            release.set()
            holder.result(timeout=5)
    actual = call(root, "record_memory", **query)
    assert actual["rows"] == expected["rows"] and actual["snapshot"] == expected["snapshot"]


def test_detached_records_rechecks_empty_policy_inside_the_body_snapshot(service, monkeypatch):
    """A release rule that lands after routing withholds the detached page. One fresh snapshot then reads by the
    ordinary release path, beside the held store thread (design D4)."""
    from concurrent.futures import ThreadPoolExecutor

    from test_governance_egress import write_rule, write_scope
    from test_records_reads_last_commit import with_spans

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, columns=["title"])
    permits = server.permits_records_snapshot
    installed, occupied, release = (threading.Event() for _ in range(3))

    def occupy():
        occupied.set()
        assert release.wait(5)

    def change_after_routing(**checked):
        admitted = permits(**checked)
        if admitted and not installed.is_set():
            write_scope(root, paths="Unrelated/**")
            write_rule(root, ceiling=0, audience=OWNER.audience_id)
            installed.set()
        return admitted

    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(5)
            with monkeypatch.context() as held:
                held.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
                held.setattr(server, "permits_records_snapshot", change_after_routing)
                reply, spans = with_spans(lambda: call(root, "record_memory", **query))
            names = {span["name"].split("@", 1)[0] for span in spans}
            assert installed.is_set() and not holder.done()
            assert "store.read_inside.restricted_release" in names and "store.call" not in names
        finally:
            release.set()
            holder.result(timeout=5)
    assert reply["rows"] == call(root, "record_memory", **query)["rows"]


def test_a_records_query_returns_during_an_active_derivation_slice(service, monkeypatch):
    from evermatter.collection_store import preview
    from evermatter.query_engine import runtime as query_runtime
    from evermatter.vault_store import derivation, migrate, mode

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, limit=10, columns=["title"])
    expected = call(root, "record_memory", **query)
    entered, release = threading.Event(), threading.Event()
    started = derivation.started
    open_snapshot = query_runtime.query_snapshot
    statements = []

    @contextmanager
    def observe_snapshot(*args, **kwargs):
        with open_snapshot(*args, **kwargs) as snapshot:
            snapshot.connection.set_trace_callback(statements.append)
            yield snapshot

    def defer_derivation(*args, **kwargs):
        if threading.current_thread() is server.thread and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return started(*args, **kwargs)

    monkeypatch.setattr(derivation, "started", defer_derivation)
    monkeypatch.setattr(query_runtime, "query_snapshot", observe_snapshot)

    def stage_pending_derivation():
        with service.manager.mutation_guard(root):
            writer = preview.bound_writer(root)
            with writer.handle.transaction() as tx:
                objects = migrate.create_owner_schema(tx)
                tx.executemany("INSERT INTO store_mode_objects(name, type) VALUES (?, ?)",
                               (entry for owner in objects for entry in owner.items()))
                tx.execute("INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                           "VALUES (1, 'store', 1, '2026-01-01T00:00:00Z', 'fixture')")
                derivation.enqueue(tx, ["Knowledge Base/Notes/Fixture.md"], [], 1, "2026-01-01T00:00:00Z")
            state_migration.record_vault_store_compatibility(root, authority_check=lambda: True, active=True)

    server.call(stage_pending_derivation, wake_maintenance=False)
    assert mode.store_mode_for_reads(root)

    def wait_for_held_store(*_args, **_kwargs):
        raise AssertionError("the query waited on the store thread it reads beside")

    monkeypatch.setattr(derivation, "caught_up", wait_for_held_store)
    derivation.owe(root)
    with server._condition:
        server._condition.notify_all()
    try:
        assert entered.wait(5)
        with monkeypatch.context() as short:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
            result = call(root, "record_memory", **query)
        assert result["rows"] == expected["rows"]
        assert result["snapshot"] == expected["snapshot"]
        assert statements and all("FROM IMPORT_JOBS" not in statement.upper() for statement in statements)
        assert any("SELECT MODE, REVISION FROM STORE_MODE" in statement.upper() for statement in statements)
    finally:
        release.set()


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("cut", [
    "before-append", "cpu-before-append", "after-receipt", "receipt-free-access-change",
])
def test_a_queued_records_fallback_returns_the_page_when_its_receipt_commits(service, monkeypatch, cut):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import access
    from evermatter.governance import egress
    from evermatter.query_engine.runtime import PROFILES, current_queued_checkpoint

    root, server = service.root, runtime._server(service.root)
    thread_time = time.thread_time
    worker_cpu = 0.0

    def worker_clock():
        # The store thread's CPU clock reads far from the caller's; the queued read times itself on its own.
        return thread_time() + (60 + worker_cpu if threading.current_thread() is server.thread else 0)
    page = call(root, "remember", title="Receipt witness", slug="receipt-witness", suggestions=False,
                content="# Receipt witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID,
                item={"title": "Witnessed row", "target_path": page}, why="record the witness")["outcome"] == "committed"
    query = dict(action="query", collection=CID, columns=["title", "target_path"])
    expected = call(root, "record_memory", **query)
    entered, release = threading.Event(), threading.Event()
    emit = egress.emit_boundary_receipt
    receipts = []

    def occupy():
        entered.set()
        assert release.wait(5)

    def ordinary_route(*_args):
        release.set()
        return False

    def emit_at_deadline(collector, **kwargs):
        nonlocal worker_cpu
        checkpoint = current_queued_checkpoint()
        assert checkpoint is not None
        if cut == "receipt-free-access-change":
            access.access_config_path(root).write_text("excluded: ['Records/**']\n", encoding="utf-8")
            return False
        if cut == "before-append":
            checkpoint.budget.deadline = 0
        if cut == "cpu-before-append":
            # The budget the store thread's take started, spent on that thread before the append.
            worker_cpu = PROFILES["records"]["timeout_ms"] / 1000
        if emit(collector, **kwargs):
            receipts.append(True)
            checkpoint.budget.deadline = 0
            return True
        return False

    with monkeypatch.context() as guarded, ThreadPoolExecutor(max_workers=1) as worker:
        guarded.setattr(connection, "records_snapshot_eligible", ordinary_route)
        guarded.setattr(egress, "emit_boundary_receipt", emit_at_deadline)
        guarded.setattr(time, "thread_time", worker_clock)
        occupied = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(2)
            if cut in {"before-append", "cpu-before-append"}:
                with pytest.raises(OpError) as timeout:
                    call(root, "record_memory", **query)
                assert timeout.value.code == "QUERY_TIMEOUT"
                assert not receipts
            elif cut == "receipt-free-access-change":
                with pytest.raises(OpError) as busy:
                    call(root, "record_memory", **query)
                assert busy.value.code == "QUERY_RELEASE_CHANGED"
                assert not receipts
            else:
                result = call(root, "record_memory", **query)
                assert result["rows"] == expected["rows"] and result["snapshot"] == expected["snapshot"]
                assert receipts == [True]
        finally:
            release.set()
            occupied.result(timeout=5)


def test_a_queued_records_read_that_stops_waiting_closes_disclosure_admission():
    from evermatter import request_budget
    from evermatter.query_engine import runtime as query_runtime

    checkpoint = query_runtime.Deadline(1000).queued_checkpoint()
    assert checkpoint.remaining() > 0
    assert not checkpoint.completion_requires_wait()
    with pytest.raises(request_budget.ReadBudgetExhausted):
        checkpoint.begin_receipt_append(releases_result=True)


def test_a_queued_credential_block_cannot_append_after_the_caller_leaves(tmp_path, monkeypatch):
    from evermatter import request_budget
    from evermatter.governance import receipts
    from evermatter.query_engine import runtime as query_runtime

    root = tmp_path / "vault"
    root.mkdir()
    check = query_runtime.Deadline(1000).queued_checkpoint()
    target = receipts._receipt_append_target

    def cancel_after_preparation(*args, **kwargs):
        destination = target(*args, **kwargs)
        assert not check.completion_requires_wait()
        return destination

    monkeypatch.setattr(receipts, "_receipt_append_target", cancel_after_preparation)
    with request_budget.checking(check), pytest.raises(request_budget.ReadBudgetExhausted):
        receipts.append_event(
            root, event_type="credential_block",
            payload={"count": 1, "redaction_count": 1, "command": "record_memory"},
        )
    assert not receipts.event_records(root)


def test_a_queued_records_read_does_not_wait_for_a_credential_audit(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget
    from evermatter.governance import receipts
    from evermatter.query_engine import runtime as query_runtime

    check = query_runtime.Deadline(1000).queued_checkpoint()
    committing, finish = threading.Event(), threading.Event()

    def pause_commit(point):
        if point == "before_sidecar_commit":
            committing.set()
            assert finish.wait(5)

    def audit():
        with request_budget.checking(check):
            return receipts.append_event(
                tmp_path, event_type="credential_block",
                payload={"count": 1, "redaction_count": 1, "command": "record_memory"},
            )

    monkeypatch.setattr(receipts, "_crash_point", pause_commit)
    with ThreadPoolExecutor(max_workers=1) as worker:
        recording = worker.submit(audit)
        try:
            assert committing.wait(5)
            check.budget.deadline = time.monotonic()
            assert not check.completion_requires_wait()
        finally:
            finish.set()
        assert recording.result(timeout=5)["event_type"] == "credential_block"
    assert not check.disclosure_committed
    assert [record["event_type"] for record in receipts.event_records(tmp_path)] == ["credential_block"]


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n",
    "".join(f"    payload_{index}: {{type: string}}\n" for index in range(9)),
))], indirect=True)
def test_a_records_snapshot_refuses_a_wide_scan_before_point_reads(service):
    from concurrent.futures import ThreadPoolExecutor

    root = service.root
    item = {"title": "Wide row", **{f"payload_{index}": "x" * 30_000 for index in range(9)}}
    assert call(root, "record_memory", action="append", collection=CID, item=item,
                why="append a wide fixture row")["outcome"] == "committed"
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(5)

    query = dict(action="query", collection=CID, columns=["title"], sort_by="title")
    server = runtime._server(root)
    with ThreadPoolExecutor(max_workers=1) as worker:
        active = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(2)
            with pytest.raises(OpError) as refused:
                call(root, "record_memory", **query)
            assert refused.value.code == "QUERY_COST_LIMIT"
        finally:
            release.set()
            active.result(timeout=5)
    ordinary = server.call(lambda: call(root, "record_memory", **query), read_only=True, wake_maintenance=False)
    assert "Wide row" in [row["title"] for row in ordinary["rows"]]


@pytest.mark.parametrize("unknown", ["scan-limit", "non-policy-symlink", "scan-limit-with-exclusion"])
def test_a_held_records_query_queues_when_policy_emptiness_cannot_be_proved(
    service, unknown, monkeypatch
):
    """A bounded check that cannot prove the policy fails alike on every try, so the read queues
    behind the held store thread and answers as the queue does, instead of refusing (design D5)."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import access
    from evermatter.governance import policy

    root, server = service.root, runtime._server(service.root)
    governance = policy.governance_root(root)
    governance.mkdir(parents=True, exist_ok=True)
    if unknown.startswith("scan-limit"):
        for index in range(257):
            (governance / f"fixture-{index}.txt").touch()
    else:
        target = governance / "unrelated.txt"
        target.touch()
        try:
            (governance / "shortcut.txt").symlink_to(target)
        except OSError:
            pytest.skip("symlinks are unavailable on the test filesystem")
    assert policy.load(root) is policy.EMPTY_POLICY
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(5)

    query = dict(action="query", collection=CID, columns=["title"])
    if unknown == "scan-limit-with-exclusion":
        access.access_config_path(root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
    run = server.call
    expected = run(lambda: call(root, "record_memory", **query), read_only=True,
                   wake_maintenance=False)

    def run_ordinary_after_contention(*args, **kwargs):
        if kwargs.get("read_only"):
            release.set()
        return run(*args, **kwargs)

    monkeypatch.setattr(server, "call", run_ordinary_after_contention)
    with ThreadPoolExecutor(max_workers=1) as writer:
        active = writer.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(2)
            actual = call(root, "record_memory", **query)
            assert actual["rows"] == expected["rows"] and actual["snapshot"] == expected["snapshot"]
        finally:
            release.set()
            active.result(timeout=5)


def test_a_queued_records_read_times_out_while_checkout_is_still_held(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter.collection_store import preview
    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, columns=["title"])
    occupied, queue, entered_checkout, release_checkout = (threading.Event() for _ in range(4))
    checkout = preview.preview_store

    def occupy():
        occupied.set()
        assert queue.wait(5)

    def ordinary_route(*_args):
        queue.set()
        return False

    @contextmanager
    def pause_checkout(*args, **kwargs):
        # A tick of the store thread checks out too, and runs no request.
        if threading.current_thread() is server.thread and server._running is not None and not entered_checkout.is_set():
            entered_checkout.set()
            assert release_checkout.wait(5)
        with checkout(*args, **kwargs) as store:
            yield store

    with ThreadPoolExecutor(max_workers=2) as workers:
        holder = workers.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(2)
            monkeypatch.setattr(preview, "preview_store", pause_checkout)
            monkeypatch.setattr(connection, "records_snapshot_eligible", ordinary_route)
            monkeypatch.setattr(query_runtime, "WALL_BACKSTOP_MS", 300)
            monkeypatch.setitem(query_runtime.PROFILES["records"], "timeout_ms", 300)
            reading = workers.submit(call, root, "record_memory", **query)
            assert entered_checkout.wait(2)
            with pytest.raises(OpError) as timeout:
                reading.result(timeout=1)
            assert timeout.value.code == "QUERY_TIMEOUT"
        finally:
            queue.set()
            release_checkout.set()
            holder.result(timeout=5)


def test_a_records_query_returns_during_a_wal_checkpoint(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, columns=["title"])
    expected = call(root, "record_memory", **query)
    entered, release = threading.Event(), threading.Event()
    handle = server.runtime._handle
    checkpoint = handle.checkpoint_frames

    def hold_checkpoint(*, passive=False):
        if passive and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return checkpoint(passive=passive)

    monkeypatch.setattr(handle, "checkpoint_frames", hold_checkpoint)
    monkeypatch.setattr(server, "_checkpointed", None)
    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 0)
    with ThreadPoolExecutor(max_workers=1) as worker:
        wake = worker.submit(server.call, lambda: None, wake_maintenance=False)
        try:
            assert entered.wait(2)
            result = call(root, "record_memory", **query)
            assert result["rows"] == expected["rows"] and result["snapshot"] == expected["snapshot"]
        finally:
            release.set()
            wake.result(timeout=5)


def test_the_store_thread_copies_the_wal_frames_of_another_process(service, monkeypatch):
    """The save core never checkpoints. Keyed on this writer's own changes alone, the copy would never run for the
    core's commits, and the WAL would grow until this service itself saves."""
    server = runtime._server(service.root)
    path = connection.store_path(service.root)
    copies = []
    checkpoint = server.runtime._handle.checkpoint_frames
    monkeypatch.setattr(server.runtime._handle, "checkpoint_frames",
                        lambda **options: copies.append(options) or checkpoint(**options))
    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 0)

    def turns():
        for _turn in range(3):
            server.call(lambda: None)
        return len(copies)

    turns()
    settled = turns()
    assert turns() == settled, "nothing changed, so nothing is copied"
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as other:
        other.execute("INSERT INTO store_meta(key, value) VALUES ('invented.row', '1')")
    assert turns() > settled


def test_records_reader_capacity_keeps_withheld_and_missing_collections_indistinguishable(service):
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_rule, write_scope

    from evermatter.query_engine.runtime import QueryLimits, query_snapshot

    root = service.root
    write_scope(root, paths="Records/**", default_deny=True)
    write_rule(root, ceiling=0, audience=GUEST.audience_id)
    path = connection.store_path(root)
    limits = QueryLimits(profile="records")
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    replies = []
    with query_snapshot(path, limits=limits), query_snapshot(path, limits=limits), request_scope(GUEST):
        for selector in (CID, "99999999-9999-4999-8999-999999999999"):
            with pytest.raises(OpError) as error:
                writer_lease.invoke_command(command, root, action="query", collection=selector, columns=["title"])
            replies.append(error.value.as_public_dict())
    assert replies[0] == replies[1] and replies[0]["code"] == "COLLECTION_NOT_FOUND"


@pytest.fixture
def keep_legacy_summary_encoding(monkeypatch, condition):
    if condition != "old-encoding":
        return
    from evermatter.collection_store import typed_storage

    migrate = typed_storage.migrate_batch

    def legacy(writer, collection_id, fields, **options):
        options["encoding"] = typed_storage.TYPED_V1
        return migrate(writer, collection_id, fields, **options)

    monkeypatch.setattr(typed_storage, "migrate_batch", legacy)


@pytest.mark.parametrize("condition", ["old-encoding", "nonuniform-release", "nonuniform-filter"])
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    source_link: {type: link}\n",
))], indirect=True)
@pytest.mark.usefixtures("keep_legacy_summary_encoding")
def test_a_summary_that_cannot_use_bounded_selection_uses_ordinary_dispatch(service, monkeypatch, condition):
    """An old encoding queues for the store thread. A release that differs by row reads by the ordinary release path
    on its own snapshot, beside the held store thread (task 4.2)."""
    from concurrent.futures import ThreadPoolExecutor

    from test_records_reads_last_commit import with_spans

    from evermatter.collection_store import typed_storage
    from evermatter.governance import lifecycle

    root, server = service.root, runtime._server(service.root)
    if condition == "old-encoding":
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            assert reader.execute("SELECT encoding FROM collections WHERE collection_id = ?", (CID,)).fetchone()[0] == (
                typed_storage.TYPED_V1
            )
    else:
        # Vary row release while leaving the host's unrestricted owner policy in place.
        monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({collections.record_ref(CID, ROW)}))
    query = dict(action="query", collection=CID, columns=["title"], limit=1)
    if condition == "nonuniform-filter":
        query["filters"] = [{"column": "source_link", "op": "exists"}]
    expected = call(root, "record_memory", **query)
    occupied, release = threading.Event(), threading.Event()

    def occupy():
        occupied.set()
        assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as worker:
        held = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(5)
            with monkeypatch.context() as short:
                short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
                if condition == "old-encoding":
                    with pytest.raises(OpError) as busy:
                        call(root, "record_memory", **query)
                    assert busy.value.code == "COLLECTION_STORE_BUSY"
                else:
                    reply, spans = with_spans(lambda: call(root, "record_memory", **query))
                    assert reply["rows"] == expected["rows"] and not held.done()
                    assert "store.read_inside.restricted_release" in {span["name"].split("@", 1)[0] for span in spans}
        finally:
            release.set()
            held.result(timeout=5)
    assert call(root, "record_memory", **query)["rows"] == expected["rows"]


@pytest.mark.parametrize("refresh", ["current", "authority_changed", "visit_budget_spent"])
def test_records_release_rechecks_a_contributor_rewritten_during_final_authority(service, monkeypatch, refresh):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget
    from evermatter.query_engine import runtime as query_runtime

    if refresh == "visit_budget_spent":
        monkeypatch.setitem(query_runtime.PROFILES["records"], "max_row_visits", 1)

    root, server = service.root, runtime._server(service.root)
    query = dict(action="query", collection=CID, columns=["title"])
    original = call(root, "record_memory", **query)
    (before,) = original["rows"]
    container = call(root, "record_memory", action="inspect", collection=CID)["snapshot"]
    occupied, free_store, checking_authority, release = (threading.Event() for _ in range(4))
    status = service.manager.client.status
    permits_records_snapshot = server.permits_records_snapshot
    open_query_reader = connection.open_query_reader
    refresh_timeouts = []
    initial_timeouts = []
    reading_thread = None

    def can_refresh(**checked):
        return (refresh != "authority_changed" or not release.is_set()) and permits_records_snapshot(**checked)

    def open_reader(path, *, busy_timeout_ms):
        if threading.get_ident() == reading_thread:
            (refresh_timeouts if release.is_set() else initial_timeouts).append(busy_timeout_ms)
        return open_query_reader(path, busy_timeout_ms=busy_timeout_ms)

    def read():
        nonlocal reading_thread
        reading_thread = threading.get_ident()
        return call(root, "record_memory", **query)

    def occupy():
        occupied.set()
        assert free_store.wait(10)

    def pause_final_authority():
        check = request_budget.store_read_checkpoint()
        if check is not None and check.wait_for_store_read_slot and not checking_authority.is_set():
            checking_authority.set()
            assert release.wait(10)
        return status()

    monkeypatch.setattr(service.manager.client, "status", pause_final_authority)
    monkeypatch.setattr(server, "permits_records_snapshot", can_refresh)
    monkeypatch.setattr(connection, "open_query_reader", open_reader)
    with ThreadPoolExecutor(max_workers=2) as worker:
        active = worker.submit(server.call, occupy, wake_maintenance=False)
        assert occupied.wait(5)
        reading = worker.submit(read)
        try:
            assert checking_authority.wait(5)
            free_store.set()
            active.result(timeout=5)
            update = call(root, "record_memory", action="update", collection=CID, item_key=ROW,
                          changes={"title": "Replacement"}, why="correct the row", expected_container_hash=container,
                          expected_item_version=before["item_version"])
            assert update["outcome"] == "committed"
        finally:
            free_store.set()
            release.set()
        if refresh == "current":
            fresh = reading.result(timeout=5)
            assert [row["title"] for row in fresh["rows"]] == ["Replacement"]
            assert fresh["snapshot"] != original["snapshot"]
            assert refresh_timeouts == [0]
        elif refresh == "authority_changed":
            # A caller that the Records snapshot proof no longer covers rereads by the ordinary release path, on the
            # read's one fresh snapshot (task 4.2), on its own thread. The fresh try opens two query readers: the
            # snapshot of its admission and collection check, then the ordinary read's query session (design D5).
            fresh = reading.result(timeout=5)
            assert [row["title"] for row in fresh["rows"]] == ["Replacement"] and len(refresh_timeouts) == 2
        else:
            with pytest.raises(OpError) as stopped:
                reading.result(timeout=5)
            assert stopped.value.code == "QUERY_COST_LIMIT" and refresh_timeouts == [0]
        assert initial_timeouts == [0]
    assert call(root, "record_memory", **query)["rows"][0]["title"] == "Replacement"


def test_a_records_query_passes_taken_work_before_the_store_checkout(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    root, server = service.root, runtime._server(service.root)
    taken, release = threading.Event(), threading.Event()
    serve = server._serve

    def pause_checkout(request):
        if not taken.is_set():
            taken.set()
            assert release.wait(5)
        return serve(request)

    monkeypatch.setattr(server, "_serve", pause_checkout)
    with ThreadPoolExecutor(max_workers=1) as worker:
        active = worker.submit(server.call, lambda: None, wake_maintenance=False)
        try:
            assert taken.wait(2)
            result = call(root, "record_memory", action="query", collection=CID, columns=["title"])
            assert [row["title"] for row in result["rows"]] == ["Canonical"]
            assert not active.done()
        finally:
            release.set()
        active.result(timeout=5)


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize(("moves_lease", "phase", "rollback_journal"), [
    (False, "prepare", False), (False, "commit", False), (False, "commit", True),
    (True, "prepare", False), (True, "commit", False),
])
def test_only_a_move_of_the_lease_holds_or_ends_a_records_release(
        service, monkeypatch, moves_lease, phase, rollback_journal):
    """An export flush keeps the lease: it neither waits for a read's release nor withholds its page. An idle
    release waits for a receipt commit in flight, and a read that releases after the move withholds its page."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import sidecar_store
    from evermatter.governance import receipts, store

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    page = call(root, "remember", title="Release witness", slug="release-witness", suggestions=False,
                content="# Release witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID,
                item={"title": "Witnessed row", "target_path": page}, why="record the witness")["outcome"] == "committed"
    if rollback_journal:
        receipts._close_receipt_connections()
        sidecar = store.sidecar_path(root)
        with closing(sqlite3.connect(sidecar)) as connection:
            assert connection.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        monkeypatch.setattr(sidecar_store, "apply_sidecar_pragmas", lambda _connection: None)
    occupied, free_store, prepared, deliver = (threading.Event() for _ in range(4))
    # One generous bound: ordering, not elapsed time, proves what the release waits for. A loaded runner
    # takes seconds to publish a replica, which a short wall-clock bound read as a held release.
    bound = 30
    append_target = receipts._receipt_append_target
    token = manager._fencing_token

    def occupy():
        occupied.set()
        assert free_store.wait(bound)

    def prepare_append(*args, **kwargs):
        path = append_target(*args, **kwargs)
        prepared.set()
        assert deliver.wait(bound)
        return path

    def commit_append(point):
        if point == "after_jsonl_write":
            prepared.set()
            assert deliver.wait(bound)

    if phase == "prepare":
        monkeypatch.setattr(receipts, "_receipt_append_target", prepare_append)
    else:
        monkeypatch.setattr(receipts, "_crash_point", commit_append)
    with ThreadPoolExecutor(max_workers=3) as worker:
        active = worker.submit(server.call, occupy, wake_maintenance=False)
        assert occupied.wait(bound)
        reading = worker.submit(call, root, "record_memory", action="query", collection=CID,
                                columns=["title", "target_path"])
        try:
            assert prepared.wait(bound)
            free_store.set()
            active.result(timeout=bound)
            handoff = worker.submit(manager._release_collection_store, token, deadline=time.monotonic() + bound,
                                    release=moves_lease is True)
            if phase == "prepare" or (not moves_lease and not rollback_journal):
                # Returned while the read still waits for `deliver`: the release did not wait for it.
                assert handoff.result(timeout=bound)
            else:
                # A receipt commit in flight holds the move, and a rollback-journal sidecar holds the flush.
                _until(lambda: manager._store_handoff)
                assert not handoff.done()
        finally:
            free_store.set()
            deliver.set()
        # The read that the move overtook reads one fresh snapshot, which takes the lease again.
        assert any(row["target_path"] == page for row in reading.result(timeout=bound)["rows"])
        assert handoff.result(timeout=bound)


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("change", ["retired-lease", "large-policy-tree"])
def test_detached_records_withholds_the_page_when_final_receipt_proof_cannot_release(service, monkeypatch, change):
    """A change inside the receipt's preparation fails the final proof, so the page decided before it is never
    released. A retired lease refuses the read. A policy that grows past the bounded check's cap is read on the
    read's one fresh snapshot (task 4.6), whose page is the only one with a receipt."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter.governance import policy, receipts

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    page = call(root, "remember", title="Receipt witness", slug="receipt-witness", suggestions=False,
                content="# Receipt witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID,
                item={"title": "Witnessed row", "target_path": page}, why="record the witness")["outcome"] == "committed"
    entered, release = threading.Event(), threading.Event()
    prepare = receipts._receipt_append_target
    appended = []
    changed = []
    coordinator_status = manager.client.status
    original_token, original_expiry = manager._fencing_token, manager._expires_at
    caller = threading.get_ident()
    retired = False

    def occupy():
        entered.set()
        assert release.wait(5)

    def change_after_preparation(*args, **kwargs):
        nonlocal retired
        target = prepare(*args, **kwargs)
        if threading.get_ident() != caller:
            return target
        changed.append(True)
        if len(changed) > 1:
            return target
        if change == "retired-lease":
            retired = True
        else:
            policy_root = policy.governance_root(root)
            policy_root.mkdir(exist_ok=True)
            for entry in range(257):
                (policy_root / f"nonpolicy-{entry}").touch()
        return target

    def observe_append(point):
        if point == "after_jsonl_write":
            appended.append(True)

    def current_lease():
        grant = coordinator_status()
        if retired and threading.get_ident() == caller:
            return replace(grant, holder=None)
        return grant

    with ThreadPoolExecutor(max_workers=1) as workers, monkeypatch.context() as trial:
        # A retired lease cannot be taken again while the held store thread keeps its unit, so the read's
        # fresh snapshot waits for admission up to the mutation timeout.
        trial.setattr(manager, "_mutation_timeout_seconds", 2)
        trial.setattr(receipts, "_receipt_append_target", change_after_preparation)
        trial.setattr(receipts, "_crash_point", observe_append)
        trial.setattr(manager.client, "status", current_lease)
        holder = workers.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(2)
            query = dict(action="query", collection=CID, columns=["title", "target_path"])
            if change == "retired-lease":
                with pytest.raises(OpError) as refused:
                    call(root, "record_memory", **query)
                assert refused.value.code in {
                    "WRITER_FENCED", "COLLECTION_STORE_BUSY", "COLLECTION_STORE_UNAVAILABLE", "QUERY_TIMEOUT",
                    "QUERY_RELEASE_CHANGED",
                }
                assert changed
                assert not appended
            else:
                fresh = call(root, "record_memory", **query)
                assert [row["title"] for row in fresh["rows"] if row.get("target_path") == page] == ["Witnessed row"]
                assert len(changed) == 2 and len(appended) == 1, "the page decided before the change was released"
        finally:
            retired = False
            if change == "retired-lease":
                # The fixture changed the sampled reply, not the coordinator's lease.
                with manager._lock:
                    manager._fencing_token, manager._expires_at = original_token, original_expiry
            release.set()
            holder.result(timeout=5)


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    target_path: {type: string}\n",
))], indirect=True)
@pytest.mark.parametrize("change", [
    "update", "withhold-off-page", "host-ceiling", "lifecycle-marker", "access-unreadable", "access-after-proof",
    "lifecycle-after-proof",
])
def test_records_receipt_admission_rechecks_the_page_after_filtering(service, monkeypatch, change):
    from concurrent.futures import ThreadPoolExecutor

    from test_governance_egress import write_rule, write_scope

    from evermatter import access
    from evermatter import vault as vault_files
    from evermatter.collection_store.governance import OperationAuthorization
    from evermatter.governance import connector_boundary, egress, lifecycle, receipts

    root, server = service.root, runtime._server(service.root)
    page = call(root, "remember", title="Release witness", slug="release-witness", suggestions=False,
                content="# Release witness\n\n- [operating constraint] Keep the witness.\n")["path"]
    assert call(root, "record_memory", action="append", collection=CID, item_key=LATER,
                item={"title": "Before", "target_path": page}, why="record the witness")["outcome"] == "committed"
    query = dict(action="query", collection=CID, columns=["title", "target_path"])
    hide = change != "update"
    if hide:
        query.update(limit=1, sort_by="title")
    requirement = root / connector_boundary.requirement_relative_path()
    marker = lifecycle._tombstone_root(root) / "fixture-marker.json"
    access_file = access.access_config_path(root)
    if change == "access-unreadable":
        access_file.write_text("excluded: []\n", encoding="utf-8")
    original = call(root, "record_memory", **query)
    row = next(row for row in original["rows"] if row["title"] == "Before")
    if hide:
        assert original["total_matched"] == 2 and original["returned"] == 1
    container = call(root, "record_memory", action="inspect", collection=CID)["snapshot"]
    occupied, free_store, prepared, deliver = (threading.Event() for _ in range(4))
    emit = egress.emit_boundary_receipt
    append_event = receipts.append_event
    reader_thread = None
    appended, admitted = [], []

    def read():
        nonlocal reader_thread
        reader_thread = threading.get_ident()
        return call(root, "record_memory", **query)

    def occupy():
        occupied.set()
        assert free_store.wait(10)

    def pause_emission(collector, **kwargs):
        if kwargs.get("admit") is not None and threading.get_ident() == reader_thread:
            admitted.append(True)
            if not prepared.is_set():
                prepared.set()
                assert deliver.wait(5)
        return emit(collector, **kwargs)

    def record_release(*args, **kwargs):
        result = append_event(*args, **kwargs)
        # A receipt that names no outcome claims no release.
        if threading.get_ident() == reader_thread and kwargs["event_type"] == "disclosure" \
                and kwargs["payload"].get("outcomes"):
            appended.append(result["event_id"])
        return result

    if change in {"access-after-proof", "lifecycle-after-proof"}:
        prove = OperationAuthorization._require_query_sources

        def replace_after_proof(operation, evidence, *, owner_only=False):
            prove(operation, evidence, owner_only=owner_only)
            if owner_only and threading.get_ident() == reader_thread:
                if change == "access-after-proof":
                    access_file.write_text("excluded: ['Records/**']\n", encoding="utf-8")
                else:
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text("{}", encoding="utf-8")

        monkeypatch.setattr(OperationAuthorization, "_require_query_sources", replace_after_proof)

    monkeypatch.setattr(egress, "emit_boundary_receipt", pause_emission)
    monkeypatch.setattr(receipts, "append_event", record_release)
    with ThreadPoolExecutor(max_workers=2) as worker:
        active = worker.submit(server.call, occupy, wake_maintenance=False)
        assert occupied.wait(5)
        reading = worker.submit(read)
        try:
            assert prepared.wait(5)
            free_store.set()
            active.result(timeout=5)
            if change == "withhold-off-page":
                write_scope(root, paths="Unrelated/**")
                scope = root / "Knowledge Base/_Governance/scopes/patterns.yaml"
                scope.write_text(scope.read_text() + f"refs: [exomem://record/{CID}/{ROW}]\n")
                write_rule(root, ceiling=0, audience=OWNER.audience_id)
            elif change == "host-ceiling":
                # The reader sees the requirement appear, but cannot read its bytes.
                stamp = root.parent / "host-requirement-stamp"
                stamp.touch()
                lstat = Path.lstat

                def requirement_appears(path):
                    if path == requirement and threading.get_ident() == reader_thread:
                        return lstat(stamp)
                    return lstat(path)

                monkeypatch.setattr(Path, "lstat", requirement_appears)
            elif change == "lifecycle-marker":
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("{}", encoding="utf-8")
            elif change == "access-unreadable":
                access_file.write_text("excluded: ['Knowledge Base/Records/**']\n", encoding="utf-8")
                path_read, guarded_read = Path.read_bytes, vault_files.read_bounded_guarded_bytes

                def ordinary_access_read(path):
                    if path == access_file:
                        raise PermissionError("fixture access replacement is temporarily unavailable")
                    return path_read(path)

                def current_access_read(vault_path, relative, **kwargs):
                    if vault_path / relative == access_file:
                        raise PermissionError("fixture access replacement is temporarily unavailable")
                    return guarded_read(vault_path, relative, **kwargs)

                monkeypatch.setattr(Path, "read_bytes", ordinary_access_read)
                monkeypatch.setattr(vault_files, "read_bounded_guarded_bytes", current_access_read)
            elif change == "update":
                changed = call(root, "record_memory", action="update", collection=CID, item_key=LATER,
                               changes={"title": "After"}, why="correct the row", expected_container_hash=container,
                               expected_item_version=row["item_version"])
                assert changed["outcome"] == "committed"
        finally:
            free_store.set()
            deliver.set()
        if change in {"withhold-off-page", "access-after-proof", "access-unreadable"}:
            # The ordinary release path decides the changed rules on the read's one fresh snapshot (task 4.2), and
            # Access rules that cannot be read decide there under the state the queue reads (task 4.6).
            fresh = reading.result(timeout=5)
        elif hide:
            try:
                with pytest.raises((CollectionStoreError, OpError)) as held:
                    reading.result(timeout=5)
            finally:
                if change in {"lifecycle-marker", "lifecycle-after-proof"}:
                    marker.unlink(missing_ok=True)
            # A host requirement that the reader sees but cannot read withholds the collection on that snapshot. A
            # marker that appears sends the read to the ordinary release path on its one fresh snapshot (task 4.4),
            # where the fixture's unverifiable marker fails the vault closed, as on the queue.
            assert held.value.code == "COLLECTION_NOT_FOUND"
        else:
            # A publication step keeps the lease, so it never refuses the fresh snapshot.
            fresh = reading.result(timeout=5)
            assert len(appended) == 1
    if change in {"withhold-off-page", "access-after-proof", "access-unreadable"}:
        # Only the fresh snapshot's page has a receipt: the page decided under the earlier rules reached its
        # release and was withheld, so a second release was prepared.
        assert len(admitted) == 2 and len(appended) == 1, "the page decided before the change was released"
        after = call(root, "record_memory", **query)
        assert (fresh["total_matched"], fresh["rows"]) == (after["total_matched"], after["rows"])
        if change == "withhold-off-page":
            assert fresh["total_matched"] == 1 and [row["title"] for row in fresh["rows"]] == ["Before"]
        return
    if hide:
        assert appended == []
        return
    assert fresh["snapshot"] != original["snapshot"]
    assert [row["title"] for row in fresh["rows"] if row.get("target_path") == page] == ["After"]


def test_a_sourced_append_commits_while_a_records_query_keeps_its_snapshot(original_service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import provenance
    from evermatter.query_engine.runtime import ReadSession

    service, reference, _, payload, _ = original_service
    root = service.root
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(payload).hexdigest(), "size": len(payload)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    query = dict(action="query", collection=CID, limit=10, columns=["title"])
    expected = call(root, "record_memory", **query)
    selected, release = threading.Event(), threading.Event()
    occupied, free_store = threading.Event(), threading.Event()
    admit = ReadSession.admit

    def occupy():
        occupied.set()
        assert free_store.wait(10)

    def pause_selection(session, collection_id, *args, **kwargs):
        if not selected.is_set():
            selected.set()
            assert release.wait(10)
        return admit(session, collection_id, *args, **kwargs)

    monkeypatch.setattr(ReadSession, "admit", pause_selection)
    with ThreadPoolExecutor(max_workers=2) as worker:
        active = worker.submit(runtime._server(root).call, occupy, wake_maintenance=False)
        assert occupied.wait(5)
        reading = worker.submit(call, root, "record_memory", **query)
        try:
            assert selected.wait(5)
            free_store.set()
            active.result(timeout=5)
            append = call(root, "record_memory", action="append", collection=CID, item={"title": "Later row"},
                          item_key=LATER, body=body, why="record the later row")
            assert append["outcome"] == "committed"
            assert not reading.done()
        finally:
            free_store.set()
            release.set()
        before = reading.result(timeout=8)
    after = call(root, "record_memory", **query)
    assert before["rows"] == expected["rows"]
    assert before["snapshot"] == expected["snapshot"]
    assert [row["title"] for row in after["rows"]] == ["Later row"]
    assert after["snapshot"] != expected["snapshot"]


def test_a_sourced_append_commits_while_reads_of_two_clients_hold_their_snapshots(
        original_service, monkeypatch):
    """A sourced append refuses while any checkout borrows the store (design D12). A store read on
    the snapshot route borrows none, so the append commits while a Records query and an inventory
    each hold their snapshot. What each read answers afterwards is the route tests' concern: a
    read that the append moved reads again or refuses, by its own deadline."""
    from concurrent.futures import ThreadPoolExecutor

    from test_records_reads_last_commit import a_client, read_as

    from evermatter import provenance

    service, reference, _, payload, _ = original_service
    root, server = service.root, runtime._server(service.root)
    original = {"representation": "original", "reference": reference,
                "version": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
    body = provenance.encode_origin({"inputs": {"original": original}, "assessments": [],
                                     "bindings": []}) + "\nRetain the observation.\n"
    query = dict(action="query", collection=CID, limit=10, columns=["title"])
    reads = [(a_client("mcp")[0], query), (a_client("rest")[0], dict(action="inspect"))]
    reader_thread, holding, release = threading.local(), [], threading.Event()
    pin, store_ids = connection.pin_commit, server._store_ids

    def hold():
        # Once per read, before it could give back a checkout that it borrowed: the Records query
        # once it has opened its query snapshot, the inventory once it has pinned its reader.
        if getattr(reader_thread, "holds", False):
            reader_thread.holds = False
            holding.append(threading.get_ident())
            assert release.wait(10)

    def held_at_its_pin(reader):
        commit = pin(reader)
        hold()
        return commit

    def held_at_its_snapshot(reader):
        ids = store_ids(reader)
        hold()
        return ids

    def read(who, arguments):
        reader_thread.holds = True
        return read_as(root, who, arguments)

    monkeypatch.setattr(connection, "pin_commit", held_at_its_pin)
    monkeypatch.setattr(server, "_store_ids", held_at_its_snapshot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [pool.submit(read, who, arguments) for who, arguments in reads]
        try:
            _until(lambda: len(holding) == 2 or any(reply.done() for reply in replies))
            assert len(holding) == 2, "a read answered before it held its snapshot"
            append = call(root, "record_memory", action="append", collection=CID,
                          item={"title": "Later row"}, item_key=LATER, body=body,
                          why="record the later row")
            assert not any(reply.done() for reply in replies), "a read ended before the append"
        finally:
            release.set()
        for reply in replies:
            reply.exception(timeout=10)  # each read ends before the service stops
    assert append["outcome"] == "committed"


def test_a_file_collection_title_answers_while_the_store_thread_is_held(service, monkeypatch):
    """Defect: a title queued on the store thread to learn which collection it names, so a file
    collection's title waited out whatever held that thread, which the same collection's path never does."""
    root = service.root
    _retitle(root, A_PATH, "Legacy")
    call(root, "record_memory", action="append", collection=A_PATH, item={"title": "Filed"}, why="file row")
    held, release = threading.Event(), threading.Event()
    serve = runtime.StoreServer._serve

    def held_after_the_append(server, request):
        serve(server, request)
        if isinstance(request.result, dict) and request.result.get("item_key") == LATER:
            held.set()
            assert release.wait(30), "the test did not release the store thread"

    monkeypatch.setattr(runtime.StoreServer, "_serve", held_after_the_append)
    queued = []
    serve_call = runtime.StoreServer._call
    monkeypatch.setattr(runtime.StoreServer, "_call", lambda server, work, **kw: (
        queued.append(threading.get_ident()), serve_call(server, work, **kw))[1])
    try:
        call(root, "record_memory", action="append", collection=CID, item_key=LATER, item={"title": "Holder"},
             why="keep the store thread")
        assert held.wait(5)
        queued.clear()
        by_title = call(root, "record_memory", action="query", collection="legacy")
        assert queued == []  # the title resolved on this thread, beside the held store thread
    finally:
        release.set()
    by_path = call(root, "record_memory", action="query", collection=A_PATH)
    assert [row["title"] for row in by_title["rows"]] == ["Filed"]
    assert (by_title["collection_id"], by_title["rows"]) == (KEY, by_path["rows"])


def test_a_write_refused_while_its_title_resolves_is_journaled_once(service, tmp_path, monkeypatch):
    """Defect: a refusal raised while a title resolved left before `invoke`, so a refused write was
    never journaled. A and C both hold the title "Work"."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    root = service.root
    with pytest.raises(OpError) as append:
        call(root, "record_memory", action="append", collection="Work", item={"title": "Unplaced"}, why="capture")
    assert append.value.code == "AMBIGUOUS_COLLECTION"
    with pytest.raises(OpError) as query:
        call(root, "record_memory", action="query", collection="Work")
    assert query.value.code == "AMBIGUOUS_COLLECTION"

    (refusal,) = [row for row in journal_rows(tmp_path) if row["outcome"] == "failed"]
    assert (refusal["command"], refusal["error_code"]) == ("record_memory", "AMBIGUOUS_COLLECTION")


def _rolled_back(service, monkeypatch):
    """Stop the service, and roll its store back as the owner, which disables every store collection."""
    service.stop()
    monkeypatch.setenv(OPERATOR, "operator")
    with request_scope(OWNER):
        assert admission.rollback_route(service.root)["status"] == "disabled"
    monkeypatch.delenv(OPERATOR)


def test_after_the_owner_rolls_the_store_back_a_title_answers_as_its_path_does(service, monkeypatch):
    """Defect: after the owner's rollback every request by title was refused COLLECTION_STORE_DISABLED,
    a file collection's included, though the rollback keeps file collections writable by path."""
    root = service.root
    _retitle(root, A_PATH, "Legacy")
    _rolled_back(service, monkeypatch)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: restarted.manager.status().get("collection_store", {}).get("status") == "admitted")
        assert call(root, "record_memory", action="append", collection="Legacy", item={"title": "By title"},
                    why="file write")["outcome"] == "committed"
        assert titles(root, "Legacy") == titles(root, A_PATH) == ["By title"]

        def refusal(collection):
            with pytest.raises((OpError, CollectionStoreError)) as error:
                titles(root, collection)
            return error.value.code, str(error.value)

        by_path = refusal(manifest_path())
        assert by_path[0] == capability.DISABLED
        assert refusal("Work") == by_path  # C alone holds the title now
    finally:
        restarted.stop()


def test_after_the_owner_rolls_the_store_back_a_file_title_takes_a_write_while_the_store_opens(
        service, monkeypatch):
    """A write by a file collection's title must not wait for the rolled-back store to open, only to
    be refused there as disabled, while the same collection's path commits."""
    root = service.root
    _retitle(root, A_PATH, "Legacy")
    _rolled_back(service, monkeypatch)
    opened = threading.Event()
    open_store = runtime.StoreServer._open
    monkeypatch.setattr(runtime.StoreServer, "_open", lambda server: (opened.wait(10), open_store(server))[1])
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime.served(root))
        assert call(root, "record_memory", action="append", collection="Legacy", item={"title": "While opening"},
                    why="file write")["outcome"] == "committed"
        assert runtime._server(root.resolve()).runtime is None  # the store was still opening
    finally:
        opened.set()
        restarted.stop()
    assert titles(root, A_PATH) == ["While opening"]


def test_a_write_by_a_title_c_may_hold_gets_the_refusal_its_path_gets_while_the_store_cannot_open(
        service, monkeypatch):
    """Defect: while the store could not open, the title that A and C both hold named A alone, so a
    write by it committed into A, where the same write is refused as ambiguous once the store opens."""
    root = service.root
    service.stop()
    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence", _coordinator_unreachable)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._server(root.resolve()).refusal[0] == "WRITER_COORDINATOR_UNAVAILABLE")
        assert call(root, "record_memory", action="append", collection=A_PATH, item={"title": "Filed"},
                    why="file row")["outcome"] == "committed"

        def appended(collection):
            with pytest.raises(OpError) as error:
                call(root, "record_memory", action="append", collection=collection, item={"title": "Unplaced"},
                     why="capture")
            return error.value.as_public_dict()

        by_path = appended(manifest_path())
        assert by_path["code"] == "WRITER_COORDINATOR_UNAVAILABLE"
        assert appended("Work") == by_path
        assert titles(root, A_PATH) == ["Filed"]
    finally:
        restarted.stop()


def test_an_inventory_right_after_a_start_waits_for_the_store_and_lists_its_collection(service, monkeypatch):
    """Defect: right after a start the service serves the vault while its store is still opening, so the inventory
    answered in process, found no store collection and dropped its notice. The owner read an empty list and could
    create a duplicate. An inventory now waits for the open, and one whose wait runs out says to ask again."""
    root = service.root
    service.stop()
    opened = threading.Event()
    open_store = runtime.StoreServer._open
    monkeypatch.setattr(runtime.StoreServer, "_open", lambda server: (opened.wait(10), open_store(server))[1])
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime.served(root))
        with monkeypatch.context() as patched:
            patched.setattr(runtime.StoreServer, "await_open", lambda _server, **_: False)  # the read's deadline passed
            opening = call(root, "record_memory", action="inspect")
            with request_scope(OWNER):
                opening_again = egress.postfilter("record_memory", opening, root)  # the MCP layer's second pass
        threading.Timer(0.5, opened.set).start()
        inventory = call(root, "record_memory", action="inspect")
        with request_scope(OWNER):
            again = egress.postfilter("record_memory", inventory, root)
    finally:
        opened.set()
        restarted.stop()
    notice = next(row for row in opening["unreadable_manifests"] if row["path"] == manifest_path())
    assert notice["error_code"] == "COLLECTION_STORE_UNAVAILABLE"
    assert "send the same call again" in notice["message"]
    assert opening_again == opening
    assert CID in {row["collection_id"] for row in inventory["collections"]}
    assert again == inventory


def test_an_inventory_while_the_store_cannot_open_names_its_collection_as_unavailable(service, monkeypatch):
    """Defect: a served store that could not open answered the inventory in process and dropped the store
    collection's notice, so the collection vanished instead of reading as unavailable and saying why."""
    root = service.root
    service.stop()
    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence", _coordinator_unreachable)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._server(root.resolve()).refusal[0] == "WRITER_COORDINATOR_UNAVAILABLE")
        inventory = call(root, "record_memory", action="inspect")
        with request_scope(OWNER):
            again = egress.postfilter("record_memory", inventory, root)
    finally:
        restarted.stop()
    assert KEY in {row["collection_id"] for row in inventory["collections"]}  # file collections still answer
    notice = next(row for row in inventory["unreadable_manifests"] if row["path"] == manifest_path())
    assert notice["error_code"] == "COLLECTION_STORE_UNAVAILABLE"
    assert "WRITER_COORDINATOR_UNAVAILABLE" in notice["message"]
    assert again == inventory


def _coordinator_never_enrolled(client):
    """A replaced coordinator that never enrolled this vault's store: only the owner's offline step clears it."""
    raise admission.adoption_required()


def test_an_inventory_while_only_the_owner_can_clear_the_refusal_names_it_and_says_not_to_retry(service, monkeypatch):
    """Defect: a store that could not open until the owner took a step told every caller to send the same call
    again later, which no retry clears."""
    root = service.root
    service.stop()
    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence", _coordinator_never_enrolled)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime.opening_refusal(root) == (True, admission.ADOPTION_REQUIRED))
        inventory = call(root, "record_memory", action="inspect")
        with request_scope(OWNER):
            again = egress.postfilter("record_memory", inventory, root)  # the MCP layer's second pass
    finally:
        restarted.stop()
    notice = next(row for row in inventory["unreadable_manifests"] if row["path"] == manifest_path())
    assert notice["error_code"] == "COLLECTION_STORE_UNAVAILABLE"
    assert admission.ADOPTION_REQUIRED in notice["message"] and "only the owner" in notice["message"]
    assert "same call again" not in notice["message"] and "retrying" not in notice["message"]
    assert again == inventory


def test_a_store_retired_on_this_host_does_not_tell_the_caller_that_only_the_owner_can_clear_it(tmp_path, monkeypatch):
    """Defect: a retired store's notice said only the owner could clear it and not to retry, but it clears by
    itself once the vault's export reaches this host."""
    from evermatter.collection_store import preview

    monkeypatch.setattr(runtime, "opening_refusal", lambda _root: (True, admission.RETIRED))
    notice = preview.unserved_notice(tmp_path)
    assert admission.RETIRED in notice and "same call again later" in notice
    assert "only the owner" not in notice and preview.is_unserved_notice(notice)


def test_served_field_release_and_summary_use_canonical_authority_without_preview_binding(service):
    """Public reads or governance that fall through to physical C bytes outside an explicit preview binding."""
    import yaml
    from test_collection_field_admission import GRANT, GUEST, release_document

    from evermatter import vault

    root = service.root
    front, body, _ = vault.parse_frontmatter(sqlite_text(), strict=True)
    front["item_schema"]["fields"].update({
        "place": {"type": "object", "classification": "location", "properties": {"label": {"type": "string"}}},
        "label": {"type": "string", "depends_on": ["place"]},
    })
    text = "---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n" + body
    guards = call(root, "record_memory", action="inspect", collection=CID)["lifecycle_guards"]
    call(root, "record_memory", action="revise", collection=CID, manifest_text=text,
         why="declare reviewed location", **guards)
    call(root, "record_memory", action="append", collection=CID, item_key=LATER,
         item={"title": "Located", "place": {"label": "invented-place"}, "label": "invented-place"},
         why="record location")
    path = manifest_path().replace("_collection.md", "Items/_summary.md")
    _until(lambda: (root / path).exists())

    def recipient(tool, **arguments):
        command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
        with request_scope(GUEST):
            return writer_lease.invoke_command(command, root, **arguments)

    page = recipient("read_memory", path=path.removeprefix("Knowledge Base/").removesuffix(".md"))
    assert page["frontmatter"]["metric"] == "released rows"
    assert page["frontmatter"]["value"] == 2
    assert "exomem_view" not in page["frontmatter"]
    with pytest.raises(ValueError, match="NOT_FOUND"):
        recipient("read_memory", path=manifest_path())

    def summary_published():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT state FROM projection_state WHERE path=?", (path,)).fetchone() == ("current",)

    # The owner reads physical bytes, which must match the latest canonical render.
    _until(summary_published)
    assert "exomem_view" in call(root, "read_memory", path=path)["frontmatter"]
    assert recipient("read_memory", path=A_PATH)["path"] == A_PATH
    basis = call(root, "record_memory", action="inspect", collection=CID)["field_release_basis"]
    proposed = call(root, "govern_memory", operation="propose", intent="Release invented location",
                    documents={"grants/collection-location.yaml": release_document(basis)},
                    selector_paths=[basis["path"]], target_ceiling=6, duration="standing",
                    response_detail="full")
    assert operational(proposed)["ok"], proposed
    committed = call(root, "govern_memory", operation="commit", proposal_id=proposed["diagnostics"]["proposal_id"],
                     response_detail="full")
    assert operational(committed)["ok"], committed
    rows = recipient("record_memory", action="query", collection=CID,
                     query={"version": 1, "select": ["place", "label"]})["rows"]
    assert any(row.get("place") == {"label": "invented-place"} for row in rows)
    revoked = call(root, "govern_memory", operation="revoke", scope="standing", grant_id=GRANT,
                   response_detail="full")
    assert operational(revoked)["ok"]
    refused(lambda: recipient("record_memory", action="query", collection=CID,
                              query={"version": 1, "select": ["place"]}), "QUERY_FIELD_UNAVAILABLE")
    service.stop()
    assert recipient("read_memory", path=A_PATH)["path"] == A_PATH
    refused(lambda: recipient("read_memory", path=path), "COLLECTION_STORE_UNAVAILABLE")


def test_unavailable_canonical_ownership_keeps_disjoint_notes_available(service, tmp_path):
    """Corrupt canonical state cannot turn ambiguous collection-layer paths into ordinary files."""
    from test_collection_field_admission import GUEST

    root = service.root
    external = "Knowledge Base/Records/DetachedRows"
    text = DAILY_TEXT.replace("source: Items", "source: " + external)
    call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=text, why="external source")
    marker = authority.parse_marker(root, authority.read_marker(root))
    assert marker["version"] == 2
    assert authority.owned_entry(root, marker, external + "/unknown.md")["collection_id"] == DAILY
    service.stop()
    protected = [manifest_path(), "Knowledge Base/Records/Work/Items/_summary.md",
                 external + "/unknown.md", "Knowledge Base/Records/Daily/Held/unknown.md",
                 "Knowledge Base/Records/Daily/_history/unknown.md", "Knowledge Base/Records/Daily/_history.md"]
    for path in protected:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("# Edited view\n\nprivate-projection-content\n")
    ordinary = "Knowledge Base/Records/Daily/Notes.md"
    (root / ordinary).write_text("# Independent knowledge\n\nordinary-content\n")
    note = root / "Knowledge Base/Notes/Independent.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("# Independent knowledge\n\nordinary-content\n")
    connection.store_path(root).write_bytes(b"unreadable sqlite fixture")
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._SERVERS.get(root) is not None and runtime._SERVERS[root].runtime is None)
        assert "ordinary-content" in call(root, "read_memory", path=note.relative_to(root).as_posix())["body"]
        command = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
        for who in (OWNER, GUEST):
            with request_scope(who):
                for path in [*protected, A_PATH, B_PATH, ordinary]:
                    try:
                        result = writer_lease.invoke_command(command, root, path=path)
                    except (OpError, CollectionStoreError, ValueError) as error:
                        assert "private-projection-content" not in str(error)
                    else:
                        pytest.fail(f"unavailable owned path returned content: {path}: {result}")
    finally:
        restarted.stop()


@pytest.mark.parametrize("phase", ["before", "after"])
def test_legacy_marker_upgrade_recovers_after_atomic_publication_interruption(service, monkeypatch, phase):
    """A restart that derives ownership from edited views or leaves an interrupted v1 upgrade ambiguous."""
    root = service.root
    service.stop()
    marker = authority.parse_marker(root, authority.read_marker(root))
    marker["version"] = 1
    for entry in marker["collections"]:
        entry.pop("source_path")
        entry.pop("layout")
    authority.marker_path(root).write_text(json.dumps(marker))
    (root / manifest_path()).write_text("# Edited view without declaration\n")
    publish = admission._replace_marker
    interrupted = []

    def interrupt(session, token, expected, raw):
        if not interrupted and phase == "before":
            interrupted.append(True)
            raise OSError("injected marker publication interruption")
        publish(session, token, expected, raw)
        if not interrupted:
            interrupted.append(True)
            raise OSError("injected marker publication interruption")

    monkeypatch.setattr(admission, "_replace_marker", interrupt)
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime._SERVERS.get(root) is not None and runtime._SERVERS[root].runtime is not None)
        assert titles(root, CID) == ["Canonical"]
        _until(lambda: restarted.manager.status().get("collection_store", {}).get("status") == "admitted")
        upgraded = authority.parse_marker(root, authority.read_marker(root))
        assert interrupted and upgraded["version"] == 2
        assert upgraded["authority_epoch"] == marker["authority_epoch"] + 1
        assert upgraded["collections"][0]["source_path"] == "Knowledge Base/Records/Work/Items"
        assert titles(root, CID) == ["Canonical"]
        assert state_migration.COLLECTION_MARKER_COMPATIBILITY_ID in state_migration.recorded_descriptor_ids(root)
    finally:
        restarted.stop()


def test_new_marker_entry_cannot_overlap_existing_owned_source(service):
    """A new collection that changes which canonical collection authorizes an already owned source subtree."""
    root = service.root
    marker = authority.read_marker(root)
    text = DAILY_TEXT.replace("source: Items", "source: Knowledge Base/Records/Work/Items/Nested")
    refused(lambda: call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                         manifest_text=text, why="overlapping source"), "COLLECTION_STORE_MARKER_CONFLICT")
    assert authority.read_marker(root) == marker and titles(root, CID) == ["Canonical"]


def test_new_c_cannot_take_a_file_collection_source_or_mutation_authority(service):
    """An absent C source below A's items that steals A's public writes and contaminates its history."""
    root = service.root
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "Before"},
                item_key=ROW, why="file baseline")["outcome"] == "committed"
    before = call(root, "record_memory", action="inspect", collection=KEY)
    marker = authority.read_marker(root)
    source = "Knowledge Base/Records/Legacy/Items/Nested"
    assert not (root / source).exists()
    text = DAILY_TEXT.replace("source: Items", "source: " + source)
    refused(lambda: call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                         manifest_text=text, why="overlapping file source"), "COLLECTION_STORE_MARKER_CONFLICT")
    assert authority.read_marker(root) == marker
    assert not (root / DAILY_PATH).exists() and not (root / source).exists()
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert reader.execute("SELECT collection_id FROM collections ORDER BY collection_id").fetchall() == [(CID,)]
        assert authority.pending_create(reader) is None
    after = call(root, "record_memory", action="inspect", collection=KEY)
    assert after["source_versions"] == before["source_versions"] and after["audit"] == before["audit"]
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "After"},
                item_key=LATER, why="file still writable")["outcome"] == "committed"
    assert titles(root, KEY) == ["After", "Before"] and titles(root, CID) == ["Canonical"]


def test_new_c_requires_readable_file_ownership_and_succeeds_after_declaration_repair(service):
    """Skipping an unreadable file declaration that could own the proposed source namespace."""
    root = service.root
    original = (root / A_PATH).read_bytes()
    marker = authority.read_marker(root)
    (root / A_PATH).write_text("not a collection declaration")
    refused(lambda: call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                         manifest_text=DAILY_TEXT, why="new separate collection"), "COLLECTION_STORE_MARKER_CONFLICT")
    assert authority.read_marker(root) == marker and not (root / DAILY_PATH).exists()
    (root / A_PATH).write_bytes(original)
    repaired = call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                    manifest_text=DAILY_TEXT, why="file declaration repaired", response_detail="full")
    assert operational(repaired)["status"] == "committed"
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "Still writable"},
                item_key=ROW, why="file authority retained")["outcome"] == "committed"


def test_mixed_vault_owner_reads_original_bytes_and_recipient_still_cannot_read_protected_raw(service):
    """A vault-wide C gate that sends unrelated original bytes through the Markdown-only bridge gate."""
    import hashlib

    from test_collection_field_admission import GUEST

    root = service.root
    body = '{"measurement":7}\n'
    receipt = call(root, "preserve_evidence", scope="Test", category="export", filename="original.ndjson",
                   content=body, raw_protection=True, response_detail="full")["diagnostics"]
    original = receipt["path"]
    ordinary = "Knowledge Base/Records/Work/ordinary.ndjson"
    (root / ordinary).write_text(body)
    for path in (original, ordinary):
        page = call(root, "read_memory", path=path, include_raw=True)
        assert page["content"] == body
        assert page["content_hash"] == hashlib.sha256(body.encode()).hexdigest()
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    denials = []
    with request_scope(GUEST):
        for path in (original, original + ".missing"):
            with pytest.raises(ValueError) as error:
                writer_lease.invoke_command(command, root, path=path, include_raw=True)
            denials.append(str(error.value).replace(path, "<requested>"))
        assert writer_lease.invoke_command(command, root, path=ordinary, include_raw=True)["content"] == body
    assert denials[0] == denials[1]


@pytest.mark.parametrize("arrival", ["after_discovery", "before_commit"])
def test_new_file_declaration_arrival_cannot_lose_its_authority_to_c(service, monkeypatch, arrival):
    """A file declaration arriving after discovery must survive the C transaction's ownership recheck."""
    root = service.root
    late_id = "77777777-7777-4777-8777-777777777777"
    late_path = root / "Knowledge Base/Records/LateA/_collection.md"
    source = "Knowledge Base/Records/Shared"
    marker = authority.read_marker(root)
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "Before"},
                item_key=ROW, why="existing file baseline")["outcome"] == "committed"
    baseline = call(root, "record_memory", action="inspect", collection=KEY)

    def arrive():
        late_path.parent.mkdir(parents=True)
        late_path.write_text(manifest_text().replace(CID, late_id).replace("source: Items", "source: " + source))
        (root / source).mkdir()

    with monkeypatch.context() as fault:
        if arrival == "after_discovery":
            original = admission._prepare_create

            def prepare(*args, **kwargs):
                arrive()
                return original(*args, **kwargs)

            fault.setattr(admission, "_prepare_create", prepare)
        else:
            original = admission._CreateAdmission.record

            def record(self, *args, **kwargs):
                result = original(self, *args, **kwargs)
                arrive()
                return result

            fault.setattr(admission._CreateAdmission, "record", record)
        refused(lambda: call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                             manifest_text=DAILY_TEXT.replace("source: Items", "source: " + source + "/Nested"),
                             why="concurrent file arrival"), "COLLECTION_STORE_MARKER_CONFLICT")
    assert authority.read_marker(root) == marker
    assert not (root / DAILY_PATH).exists() and not (root / source / "Nested").exists()
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert authority.pending_create(reader) is None
        assert reader.execute("SELECT collection_id FROM collections ORDER BY collection_id").fetchall() == [(CID,)]
        assert reader.execute("SELECT COUNT(*) FROM txns WHERE collection_id=?", (DAILY,)).fetchone() == (0,)
    after = call(root, "record_memory", action="inspect", collection=KEY)
    assert after["audit"] == baseline["audit"] and after["source_versions"] == baseline["source_versions"]
    assert call(root, "record_memory", action="append", collection=late_id, item={"title": "Arrived file row"},
                item_key=ROW, why="retained file authority")["outcome"] == "committed"
    assert call(root, "record_memory", action="append", collection=KEY, item={"title": "Existing file row"},
                item_key=LATER, why="existing authority")["outcome"] == "committed"
    retried = call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                   why="retry with separate source", response_detail="full")
    assert operational(retried)["status"] == "committed"
    assert titles(root, late_id) == ["Arrived file row"] and titles(root, KEY) == ["Before", "Existing file row"]


@pytest.mark.parametrize("arrival", ["interrupted", "after_publication"])
def test_pending_create_cannot_publish_over_an_arriving_file_declaration(service, monkeypatch, arrival):
    """Recovery must retain a committed intent instead of seizing a file source that arrived during interruption."""
    root = service.root
    late_id = "77777777-7777-4777-8777-777777777777"
    late_path = root / "Knowledge Base/Records/LateA/_collection.md"
    source = "Knowledge Base/Records/Shared"
    marker = authority.read_marker(root)

    def arrive():
        late_path.parent.mkdir(parents=True)
        late_path.write_text(manifest_text().replace(CID, late_id).replace("source: Items", "source: " + source))
        (root / source).mkdir()

    with monkeypatch.context() as deadline:
        if arrival == "interrupted":
            deadline.setattr(admission, "time", SimpleNamespace(
                monotonic=lambda: time.monotonic() - 31, time=time.time, sleep=time.sleep))
            # The cutover that the conflict fails retries after this interval, so the refusals after it stay brief.
            deadline.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.1)
        else:
            # The create's own attempt must publish before the file arrives; a loaded host can take past the usual timeout.
            deadline.setattr(service.manager, "_mutation_timeout_seconds", 60.0)
            monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.2)  # the failed cutover checks again soon
            original = admission._publish_current_epoch

            def publish(*args, **kwargs):
                result = original(*args, **kwargs)
                if result.status == "published" and not late_path.exists():
                    arrive()
                return result

            deadline.setattr(admission, "_publish_current_epoch", publish)
        created = call(root, "record_memory", action="create", manifest_path=DAILY_PATH,
                       manifest_text=DAILY_TEXT.replace("source: Items", "source: " + source + "/Nested"),
                       why="interrupted create", idempotency_key="arrival-pending", response_detail="full")
        assert operational(created)["status"] == "committed" and created["warnings"]
        if arrival == "interrupted":
            arrive()
        else:
            assert "COLLECTION_STORE_MARKER_CONFLICT" in created["warnings"][0]
            # A routine create keeps the tenure admitted: only its own collection refuses, with the cutover's cause.
            assert service.manager._collection_store.reporting_ready(service.manager._fencing_token)
            refused(lambda: call(root, "record_memory", action="append", collection=DAILY, item={"title": "Early"},
                                 why="before the cutover"), "COLLECTION_STORE_MARKER_CONFLICT")
        intent = store_meta(root)[authority.PENDING_CREATE]
    assert call(root, "record_memory", action="append", collection=late_id, item={"title": "File during interruption"},
                item_key=ROW, why="file still authoritative")["outcome"] == "committed"
    assert authority.read_marker(root) == marker and store_meta(root)[authority.PENDING_CREATE] == intent
    assert not (root / DAILY_PATH).exists() and not (root / source / "Nested").exists()
    assert titles(root, late_id) == ["File during interruption"]
    # Repair the overlapping declaration. The pending C intent then uses its original canonical target.
    (root / source).rename(late_path.parent / "Items")
    late_path.write_text(late_path.read_text().replace("source: " + source, "source: Items"))
    _until(lambda: authority.read_marker(root) != marker)
    _until(lambda: authority.PENDING_CREATE not in store_meta(root))
    assert call(root, "record_memory", action="append", collection=DAILY, item={"title": "Recovered C row"},
                item_key=LATER, why="recovered publication")["outcome"] == "committed"
    assert titles(root, late_id) == ["File during interruption"]


@pytest.mark.parametrize("action", ["append", "bulk_upsert"])
def test_original_download_allows_a_plain_write_and_asks_for_a_retry_when_its_basis_moved(
        original_service, monkeypatch, action):
    """A real paused download leaves SQL available; the final unit cannot silently recompute its stale batch.

    Defect: the refusal was `COLLECTION_STORE_INPUT_CHANGED`, which the busy intake treats as final, so a queued save
    that met another write's commit failed. The other write moved what this call prepared, so the call may run again.
    A batch pins the collection's container guard, which the other write moved, so it keeps that guard's refusal.
    """
    from evermatter import media_jobs, media_store, provenance, runtime_resources, source_custody
    from evermatter.collection_store import preview

    service, reference, original, expected, source_path = original_service
    root, server = service.root, runtime._server(service.root)
    monkeypatch.setenv(runtime_resources.SYNC_WORKERS_ENV, "2")
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    arguments = dict(action=action, collection=CID, why="retain the acquired observation", response_detail="full")
    if action == "bulk_upsert":
        arguments.update(rows=[{"item": {"title": "Acquired"}, "body": body}], source=source_path, on_reject="skip",
            expected_container_hash=call(root, "record_memory", action="inspect", collection=CID)["snapshot"])
    else:
        arguments.update(item={"title": "Acquired"}, body=body)
    entered, release = threading.Event(), threading.Event()
    failures, results = [], []
    decrypt = media_store._decrypt_into

    def paused_download(*args):
        assert threading.current_thread() is not server.thread
        assert preview.bound_writer(root) is None
        assert not service.manager._mutation_coordinator_for(root).current_thread_holds_boundary()
        entered.set()
        assert release.wait(20), "test did not release the real original download"
        return decrypt(*args)

    def invoke():
        try:
            results.append(call(root, "record_memory", **arguments))
        except BaseException as error:  # noqa: BLE001 - report the caller's original failure on the test thread
            failures.append(error)

    monkeypatch.setattr(media_store, "_decrypt_into", paused_download)
    caller = threading.Thread(target=invoke)
    caller.start()
    try:
        if not entered.wait(10):
            pytest.fail(f"original download never started: replies={json.dumps(results) if results else None}; "
                        f"failures={failures}")
        assert call(root, "record_memory", action="append", collection=CID, item={"title": "While downloading"},
                    item_key=LATER, why="independent write")["outcome"] == "committed"
        assert titles(root, CID) == ["While downloading"]
    finally:
        release.set()
        caller.join(20)
    assert not caller.is_alive() and not results
    assert len(failures) == 1
    moved = failures[0]
    if action == "bulk_upsert":
        assert moved.code == "STALE_RECORD", moved
    else:
        assert moved.code == "COLLECTION_STORE_BASIS_MOVED"
        assert (moved.details["status"], moved.details["committed"]) == ("retryable", False)
        assert moved.remediation
    assert original.read_bytes() == expected
    with service.manager.mutation_guard(root):
        manifest, _ = source_custody.read_manifest(root, reference)
        assert "collection_records" not in manifest.dependency_epochs
    with closing(media_jobs.MediaJobStore(root)._connect()) as conn:
        assert conn.execute("SELECT count(*) FROM media_access").fetchone()[0] == 0
    arguments["expected_container_hash"] = call(root, "record_memory", action="inspect", collection=CID)["snapshot"]
    def views_ready():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone() is None

    _until(views_ready)
    retried = call(root, "record_memory", **arguments)
    assert operational(retried)["status"] == "committed"
    if action == "bulk_upsert":
        assert retried["diagnostics"]["counts"]["inserted"] == 1
    assert titles(root, CID) == ["Acquired", "While downloading"]


def test_one_acquisition_worker_leaves_plain_writes_available_for_the_same_client(service, monkeypatch):
    """A paused acquisition must not occupy the store thread or admit a second envelope for its client."""
    from evermatter import runtime_resources
    from evermatter.collection_store import preview

    monkeypatch.setenv(runtime_resources.SYNC_WORKERS_ENV, "2")
    server = runtime._server(service.root)
    entered, release = threading.Event(), threading.Event()
    results, failures = [], []

    def work():
        assert threading.current_thread() is not server.thread
        assert preview.bound_writer(service.root) is None
        entered.set()
        assert release.wait(10), "test did not release accepted acquisition"
        return server.call(lambda: preview.bound_writer(service.root).connection.execute(
            "SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0], wake_maintenance=False)

    def invoke():
        with request_scope(OWNER):
            try:
                results.append(server.call_record_request(work, wake_maintenance=False))
            except BaseException as error:  # noqa: BLE001 - report the worker failure on the test thread
                failures.append(error)

    caller = threading.Thread(target=invoke)
    caller.start()
    try:
        assert entered.wait(5), "the acquisition envelope was not accepted"
        with request_scope(OWNER), pytest.raises(OpError, match="acquisition is busy"):
            server.call_record_request(lambda: pytest.fail("a second acquisition bypassed its client's limit"))
        assert call(service.root, "record_memory", action="append", collection=CID,
            item={"title": "While acquiring"}, item_key=LATER, why="independent write")["outcome"] == "committed"
        assert "While acquiring" in titles(service.root, CID)
    finally:
        release.set()
        caller.join(10)
    assert not caller.is_alive() and failures == []
    assert results == [2]


def test_a_held_original_acquires_only_after_correction_and_uses_the_request_worker(original_service, monkeypatch):
    """An invalid candidate stays held without a download; its corrected resume owns acquisition outside SQL."""
    from evermatter import media_store, provenance
    from evermatter.collection_store import preview

    service, reference, original, expected, _source_path = original_service
    root, server = service.root, runtime._server(service.root)
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    decrypt, downloads = media_store._decrypt_into, []

    def download(*args):
        assert threading.current_thread() is not server.thread
        assert preview.bound_writer(root) is None
        assert not service.manager._mutation_coordinator_for(root).current_thread_holds_boundary()
        downloads.append(True)
        return decrypt(*args)

    monkeypatch.setattr(media_store, "_decrypt_into", download)
    with pytest.raises(OpError) as refused:
        call(root, "record_memory", action="append", collection=CID,
            item={"title": "Held original", "count": "invalid"}, body=body, why="retain the candidate")
    assert refused.value.code == "SCHEMA_FIELD_TYPE"
    held = refused.value.details["held"]["held_id"]
    assert downloads == [] and not original.exists()
    result = call(root, "record_memory", action="append", collection=CID,
        held=held, item={"count": 1}, why="correct the candidate", response_detail="full")
    assert operational(result)["status"] == "committed"
    assert downloads == [True] and original.read_bytes() == expected
    assert titles(root, CID) == ["Held original"]
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert reader.execute("SELECT COUNT(*) FROM held_candidates WHERE held_id=?", (held,)).fetchone()[0] == 0


def test_acquired_bulk_commit_error_keeps_its_terminal_uncertain_and_retry_replays(original_service, monkeypatch):
    """A final unit's error cannot lose the canonical commit flag when it returns to the request worker."""
    from evermatter import provenance
    from evermatter.collection_store.writer import CollectionWriter

    service, reference, _original, expected, source_path = original_service
    root = service.root
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    arguments = dict(action="bulk_upsert", collection=CID,
        rows=[{"item": {"title": "Committed before the reply failed"}, "body": body}],
        source=source_path, why="retain the acquired observation", response_detail="full",
        mutation_request_id="bulk-original-post-commit",
        expected_container_hash=call(root, "record_memory", action="inspect", collection=CID)["snapshot"])
    checks = []

    def fail_after_commit(_writer, _result, _manifest, _rows):
        checks.append(True)
        raise RuntimeError("the reply failed after the canonical commit")

    monkeypatch.setattr(CollectionWriter, "_reference_check", fail_after_commit)
    with pytest.raises(OpError) as uncertain:
        call(root, "record_memory", **arguments)
    assert uncertain.value.code == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
    assert uncertain.value.committed is True
    assert titles(root, CID) == ["Committed before the reply failed"]
    replay = call(root, "record_memory", **arguments)
    assert operational(replay)["status"] == "replayed" and operational(replay)["mutated"] is False
    assert checks == [True]
    assert titles(root, CID) == ["Committed before the reply failed"]


def test_changed_arguments_during_original_acquisition_cannot_change_the_committed_request_identity(
        original_service, monkeypatch):
    """An accepted candidate owns its values; an exact original retry must never identify another payload."""
    from evermatter import media_store, provenance

    service, reference, _original, expected, _source_path = original_service
    root = service.root
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    item = {"title": "Accepted observation"}
    arguments = dict(action="append", collection=CID, item=item, body=body, why="retain the acquired observation",
        mutation_request_id="original-argument-identity", response_detail="full")
    entered, release = threading.Event(), threading.Event()
    failures, replies = [], []
    decrypt = media_store._decrypt_into

    def paused_download(*args):
        entered.set()
        assert release.wait(15), "test did not release the original acquisition"
        return decrypt(*args)

    def invoke():
        try:
            replies.append(call(root, "record_memory", **arguments))
        except BaseException as error:  # noqa: BLE001 - preserve the asynchronous caller's original outcome
            failures.append(error)

    monkeypatch.setattr(media_store, "_decrypt_into", paused_download)
    caller = threading.Thread(target=invoke)
    caller.start()
    try:
        assert entered.wait(10), "the accepted request never acquired its original"
        item["title"] = "Changed during acquisition"
    finally:
        release.set()
        caller.join(15)
    assert not caller.is_alive()
    if failures:
        assert not replies and len(failures) == 1 and failures[0].code == "COLLECTION_STORE_INPUT_CHANGED"
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            assert reader.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0] == 0
    else:
        assert len(replies) == 1 and operational(replies[0])["status"] == "committed"
        assert titles(root, CID) == ["Accepted observation"]
    arguments["item"] = {"title": "Accepted observation"}

    def views_ready():
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone() is None

    _until(views_ready)
    retry = call(root, "record_memory", **arguments)
    assert operational(retry)["status"] == ("committed" if failures else "replayed")
    assert titles(root, CID) == ["Accepted observation"]


def test_shutdown_during_an_original_download_prevents_a_late_collection_commit(original_service, monkeypatch):
    """A request that outlives the service cannot commit through a retired store after its download finishes."""
    from evermatter import media_store, provenance

    service, reference, _original, expected, source_path = original_service
    root = service.root
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    before = call(root, "record_memory", action="inspect", collection=CID)["snapshot"]
    entered, release = threading.Event(), threading.Event()
    failures, replies = [], []
    decrypt = media_store._decrypt_into

    def paused_download(*args):
        entered.set()
        assert release.wait(15), "test did not finish the download after shutdown"
        return decrypt(*args)

    def invoke():
        try:
            replies.append(call(root, "record_memory", action="bulk_upsert", collection=CID,
                rows=[{"item": {"title": "Must not commit after shutdown"}, "body": body}],
                source=source_path, why="retain the acquired observation", expected_container_hash=before))
        except BaseException as error:  # noqa: BLE001 - preserve the request failure for the test thread
            failures.append(error)

    monkeypatch.setattr(media_store, "_decrypt_into", paused_download)
    caller = threading.Thread(target=invoke)
    caller.start()
    try:
        assert entered.wait(10), "the request never reached its original download"
        with pytest.raises(OpError) as pending:
            service.stop(deadline=time.monotonic() + 0.25)
        assert pending.value.code == "COLLECTION_STORE_FLUSH_PENDING"
    finally:
        release.set()
        caller.join(15)
    assert not caller.is_alive() and not replies
    assert len(failures) == 1 and isinstance(failures[0], (OpError, CollectionStoreError))
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert reader.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0] == 0


def test_acquisition_acknowledgement_timeout_keeps_accepted_capacity_until_execution_finishes(service, monkeypatch):
    """A caller timeout cannot release a live envelope's slot or its owned inputs."""
    from evermatter import request_budget, runtime_resources

    monkeypatch.setenv(runtime_resources.SYNC_WORKERS_ENV, "2")
    server = runtime._server(service.root)
    release, completed = threading.Event(), threading.Event()

    def work():
        assert release.wait(10), "test did not release late acquisition"
        completed.set()
        return "finished"

    with request_scope(OWNER):
        token = request_budget.set_current(request_budget.RequestBudget(
            seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.3))
        try:
            with pytest.raises(OpError) as pending:
                server.call_record_request(work, wake_maintenance=False)
            assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
            assert pending.value.as_public_dict()["committed"] is None
        finally:
            request_budget.reset_current(token)
        try:
            with pytest.raises(OpError, match="acquisition is busy"):
                server.call_record_request(lambda: pytest.fail("timed-out accepted work lost its slot"))
        finally:
            release.set()
        assert completed.wait(5), "accepted execution stopped with the caller"
        replies = []

        def next_acquisition():
            try:
                replies.append(server.call_record_request(lambda: "next", wake_maintenance=False))
                return True
            except OpError as error:
                assert error.code == "COLLECTION_STORE_BUSY"
                return False

        _until(next_acquisition)
        assert replies == ["next"]


def test_accepted_store_unit_keeps_its_envelopes_inputs_past_the_unit_wait_deadline(service, monkeypatch):
    """A delayed accepted SQL unit cannot outlive the input lifetime held by its request worker."""
    from evermatter.collection_store import preview

    server = runtime._server(service.root)
    entered, release, inputs_released = threading.Event(), threading.Event(), threading.Event()
    replies, failures = [], []

    def unit():
        entered.set()
        assert release.wait(10), "test did not finish the accepted unit"
        return preview.bound_writer(service.root).connection.execute(
            "SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0]

    def work():
        try:
            return server.call(unit, wake_maintenance=False)
        finally:
            inputs_released.set()

    def invoke():
        with request_scope(OWNER):
            try:
                replies.append(server.call_record_request(work, wake_maintenance=False))
            except BaseException as error:  # noqa: BLE001 - surface the accepted caller's failure on the test thread
                failures.append(error)

    # The short wait is scoped to the request: the fixture's teardown flushes the replica under the same
    # timeout, and a 1 s deadline is shorter than one publication on a loaded host.
    with monkeypatch.context() as short:
        short.setattr(service.manager, "_mutation_timeout_seconds", 1.0)
        caller = threading.Thread(target=invoke)
        caller.start()
        try:
            assert entered.wait(5), "the store did not accept its unit"
            assert not inputs_released.wait(1.2), "an accepted unit lost its inputs at the acknowledgement deadline"
        finally:
            release.set()
            caller.join(10)
    assert not caller.is_alive() and failures == []
    assert inputs_released.is_set() and replies == [1]


def test_accepted_mutation_timeout_retains_late_commit_and_keyed_replay(service, monkeypatch, tmp_path):
    """A lost acknowledgement must neither abandon the live mutation nor replay its leaf."""
    import threading

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))

    from evermatter import request_budget
    from evermatter.collection_store.writer import CollectionWriter

    release, completed = threading.Event(), threading.Event()
    leaf_calls = 0
    append = CollectionWriter.append_record

    def delayed(writer, *args, **kwargs):
        nonlocal leaf_calls
        leaf_calls += 1
        assert release.wait(5), "test did not release the accepted mutation"
        result = append(writer, *args, **kwargs)
        completed.set()
        return result

    monkeypatch.setattr(CollectionWriter, "append_record", delayed)
    arguments = dict(action="append", collection=CID, item={"title": "Late committed"},
                     item_key=LATER, why="late acknowledgement", idempotency_key="late-commit")
    # The leaf waits for `release`, so the budget ends while the mutation is accepted, unfinished.
    # It also covers the queue's acceptance, which a loaded host can delay past 0.3 s: a request
    # that the queue has not accepted is refused as busy instead.
    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 2.0))
    busy_before = busy_total()
    try:
        with pytest.raises(OpError) as pending:
            call(service.root, "record_memory", **arguments)
        assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
        assert pending.value.as_public_dict()["status"] == "uncertain"
        assert pending.value.as_public_dict()["committed"] is None
        assert "Late committed" not in str(pending.value.as_public_dict())
        # The queue refuses before `invoke` can journal, so the refusal the caller saw is journaled here.
        (refusal,) = [row for row in journal_rows(tmp_path) if row["outcome"] == "failed"]
        assert (refusal["command"], refusal["error_code"]) == ("record_memory", "MUTATION_ACKNOWLEDGEMENT_PENDING")
        assert busy_total() == busy_before  # an uncertain commit is not a MUTATION_BUSY
    finally:
        request_budget.reset_current(token)
        release.set()
    assert completed.wait(5), "the accepted mutation did not complete without a retry"
    summary = service.root / manifest_path().replace("_collection.md", "Items/_summary.md")

    def summary_is_current():
        try:
            return "2 committed rows" in summary.read_text()
        except FileNotFoundError:
            return False

    _until(summary_is_current)
    first = call(service.root, "record_memory", **arguments)
    assert first["outcome"] == "committed"
    assert call(service.root, "record_memory", **arguments) == first
    assert leaf_calls == 1
    assert titles(service.root, CID) == ["Canonical", "Late committed"]


def test_accepted_store_work_can_finish_its_bulk_dependency(service, monkeypatch):
    """A caller waiting for accepted work must not keep that work's bulk dependency parked."""
    from contextlib import contextmanager

    from evermatter import foreground_priority

    caller = threading.current_thread()
    queue_wait_finished = threading.Event()
    awaiting_bulk = foreground_priority.awaiting_bulk

    @contextmanager
    def observe_queue_wait(**keywords):
        with awaiting_bulk(**keywords):
            yield
        if threading.current_thread() is caller:
            queue_wait_finished.set()

    monkeypatch.setattr(foreground_priority, "awaiting_bulk", observe_queue_wait)

    def finish_bulk_dependency():
        assert queue_wait_finished.wait(5), "the caller did not finish its queue wait"
        with foreground_priority.foreground():
            with foreground_priority.outside_foreground(), foreground_priority.bulk():
                foreground_priority.yield_to_foreground()
                return foreground_priority.foreground_elsewhere()

    server = runtime._server(service.root)
    with foreground_priority.foreground():
        assert server.call(finish_bulk_dependency, wake_maintenance=False) is False


def test_queued_mutation_timeout_never_executes(service, monkeypatch, tmp_path):
    """A request refused before acceptance must leave no later row behind."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))

    server = runtime._SERVERS[service.root]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        occupied = executor.submit(server.call, occupy)
        try:
            assert entered.wait(2)
            # The short budgets belong to the queued request, after setup owns the thread. A write
            # keeps its place past the mutation timeout only while its request budget allows.
            from evermatter import request_budget

            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.5))
            busy_before = busy_total()
            try:
                with monkeypatch.context() as queue_timeout, pytest.raises(OpError) as busy:
                    queue_timeout.setattr(service.manager, "_mutation_timeout_seconds", 0.1)
                    call(service.root, "record_memory", action="append", collection=CID,
                         item={"title": "Never accepted"}, item_key=LATER, why="queue timeout")
            finally:
                request_budget.reset_current(token)
            assert busy.value.code == "COLLECTION_STORE_BUSY"
            assert busy.value.details["status"] == "retryable"
            assert busy.value.details["committed"] is False
            diagnostic = busy.value.details["store_thread"]
            assert diagnostic["alive"] is True and diagnostic["queued_requests"] == 0
            assert diagnostic["stack_status"] == "captured" and diagnostic["frames"]
            assert all(set(frame) == {"module", "function", "line"}
                       and frame["module"].startswith("evermatter.") for frame in diagnostic["frames"])
            assert str(service.root) not in str(busy.value)
            assert "Never accepted" not in str(busy.value)
            # The queue refuses before `invoke` can journal, so the refusal the caller saw is journaled here.
            (refusal,) = journal_rows(tmp_path)
            assert (refusal["command"], refusal["outcome"], refusal["error_code"]) == (
                "record_memory", "failed", "COLLECTION_STORE_BUSY")
            assert busy_total() == busy_before  # the counter is MUTATION_BUSY's, and this is the store's own code
            # The row is written after the queue releases its lock, which the store thread takes work under.
            holds_queue_lock = []
            with monkeypatch.context() as queue_timeout, pytest.raises(OpError):
                queue_timeout.setattr(service.manager, "_mutation_timeout_seconds", 0.1)
                server.call(lambda: None, on_refusal=lambda *_: holds_queue_lock.append(server._condition._is_owned()))
            assert holds_queue_lock == [False]
        finally:
            release.set()
            occupied.result(timeout=5)
    assert titles(service.root, CID) == ["Canonical"]


def test_a_busy_refusal_names_what_held_the_store_thread(service, monkeypatch, tmp_path):
    """A refused write says which turn held the store thread and for how long, by labels and numbers only."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget
    from evermatter.collection_store.source_dependencies import store_unit

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    server = runtime._SERVERS[service.root]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(10)

    def sent_by_a_save():
        # The save's command rides the context that the store thread runs the turn in.
        trace = writer_lease._ACTIVE_MUTATION_TRACE.set(("request-under-test", "edit_memory", "none"))
        try:
            return store_unit(server, occupy)
        finally:
            writer_lease._ACTIVE_MUTATION_TRACE.reset(trace)

    with ThreadPoolExecutor(max_workers=1) as executor:
        # A unit sent from an evermatter module, so that its call site is a real label, not "unknown".
        occupied = executor.submit(sent_by_a_save)
        try:
            assert entered.wait(5)
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.5))
            try:
                with monkeypatch.context() as queue_timeout, pytest.raises(OpError) as busy:
                    queue_timeout.setattr(service.manager, "_mutation_timeout_seconds", 0.1)
                    call(service.root, "record_memory", action="append", collection=CID,
                         item={"title": "Never accepted"}, item_key=LATER, why="queue timeout")
            finally:
                request_budget.reset_current(token)
        finally:
            release.set()
            occupied.result(timeout=5)
    assert busy.value.code == "COLLECTION_STORE_BUSY"
    occupant = busy.value.details["store_thread"]["occupant"]
    assert (occupant["execution"], occupant["command"], occupant["held_ms"] > 0) == ("unit", "edit_memory", True)
    assert occupant["site"].startswith("collection_store.source_dependencies:store_unit:")
    (refusal,) = journal_rows(tmp_path)
    holder = refusal["refusal_holder"]
    assert holder == {"source": "store_thread", "holder_kind": "unit", "operation": occupant["site"],
                      "command": "edit_memory", "held_ms": holder["held_ms"], "queued_requests": 0,
                      "wait": "queue"}
    assert holder["held_ms"] >= occupant["held_ms"]
    # The journal row keeps the labels, never the stack frames, a path or the refused item's text.
    assert "Never accepted" not in str(holder) and str(service.root) not in str(holder)

    # A read that ran past its own deadline names no occupant: the turn it would name is the read itself.
    with ThreadPoolExecutor(max_workers=1) as executor:
        entered.clear()
        release.clear()
        occupied = executor.submit(sent_by_a_save)
        try:
            assert entered.wait(5)
            missed = server.missed_read().details["store_thread"]
        finally:
            release.set()
            occupied.result(timeout=5)
    assert missed["wait"] == "own_deadline" and "occupant" not in missed


def test_a_busy_refusal_tells_an_idle_store_thread_from_one_busy_outside_a_tracked_turn(service):
    """No occupant must not read as idle when the thread is busy with work that no turn tracks."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    server = runtime._SERVERS[service.root]
    entered, release = threading.Event(), threading.Event()
    real_derive = server._derive_owed

    def untracked_work():
        # Between turns the thread derives owed rows: work that sets no occupant.
        entered.set()
        assert release.wait(10)
        return real_derive()

    server._derive_owed = untracked_work
    with ThreadPoolExecutor(max_workers=1) as executor:
        # A request wakes the idle thread, and its loop then reaches the work above; the request waits behind it.
        waiting = executor.submit(server.call, lambda: None)
        try:
            assert entered.wait(10)
            assert server._queue_refusal_state("queue")["occupant"] == {"execution": "untracked"}
        finally:
            release.set()
            server._derive_owed = real_derive
        waiting.result(timeout=30)
    deadline = time.monotonic() + 10
    while server._queue_refusal_state("queue")["occupant"] is not None:
        assert time.monotonic() < deadline, "the thread never reached its idle wait"
        time.sleep(0.05)


INCIDENT_LOG = "Incident Log"
INCIDENT_TEXT = sqlite_text(manifest_text().replace("title: Work", f"title: {INCIDENT_LOG}").replace(
    "    count: {type: integer}\n", "    count: {type: integer}\n    status: {type: enum, enum: [open, closed]}\n"))


@contextmanager
def _store_thread_held_with_intake_on(service, monkeypatch, *, intake_wait=0.3, store_wait=0.1):
    """Keep the store thread busy while the public dispatcher runs with the intake on."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget, write_intake

    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", str(intake_wait))
    server = runtime._SERVERS[service.root]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(10)

    write_intake.start(service.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        occupied = pool.submit(server.call, occupy)
        try:
            assert entered.wait(5)
            # The short budgets belong to the save, after the setup owns the thread.
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 5))
            with monkeypatch.context() as short:
                short.setattr(service.manager, "_mutation_timeout_seconds", store_wait)
                try:
                    yield
                finally:
                    request_budget.reset_current(token)
        finally:
            release.set()
            occupied.result(timeout=10)


def test_a_save_waiting_for_the_store_queues_within_the_intake_budget(service, monkeypatch):
    """A busy store thread must not spend the full store timeout before returning a durable receipt."""
    from evermatter import write_intake

    root = service.root
    arguments = dict(action="append", collection=CID, item={"title": "Queued row"},
                     item_key=LATER, why="record the row", idempotency_key="queued-row")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch, intake_wait=2, store_wait=5):
            started = time.monotonic()
            receipt = call(root, "record_memory", **arguments)
            elapsed = time.monotonic() - started
            assert receipt["state"] == "queued"
            assert elapsed < 3.5, elapsed
            ref = receipt["queued_write"]["ref"]
            assert call(root, "record_memory", **arguments)["queued_write"]["ref"] == ref
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "applied")
        assert titles(root, CID) == ["Canonical", "Queued row"]
    finally:
        write_intake.stop(root)


def test_a_row_whose_claim_stays_unread_passes_no_queued_row(service, monkeypatch):
    """Defect: behind a queue, a row whose claim could not be read in time was saved ahead of the rows that waited. It
    waits its turn, and a saved row sent again on an unread claim stays one row."""
    from evermatter import write_intake

    root, resume, claim_head = service.root, threading.Event(), write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda vault: claim_head(vault) if resume.is_set() else 0.05)

    def append(title):
        return call(root, "record_memory", action="append", collection=CID, item={"title": title},
                    why="record the row", idempotency_key=title)

    try:
        assert append("Saved before")["outcome"] == "committed"
        with _store_thread_held_with_intake_on(service, monkeypatch):
            assert append("Waits first")["state"] == "queued"
            assert "an identical save already landed" in append("Saved before")["user_summary"]
        with monkeypatch.context() as unread:
            unread.setattr(writer_lease, "_FOREGROUND_CLAIM_READ_SECONDS", 0.0)
            queued = [append(title) for title in ("Sent second", "Saved before")]
        assert [(answer["state"], answer["committed"]) for answer in queued] == [("queued", None)] * 2
        assert titles(root, CID) == ["Canonical", "Saved before"]
        resume.set()
        _until(lambda: not write_intake.drainer_for(root).has_backlog())
        states = [write_intake.read(root, ref=answer["queued_write"]["ref"])["queued_write"]["state"] for answer in queued]
        assert states == ["applied", "applied"]
        assert titles(root, CID) == ["Canonical", "Saved before", "Sent second", "Waits first"]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("unread", ["completed_claim", "earlier_attempt_committed"])
def test_a_create_is_saved_once_when_its_earlier_claim_cannot_be_read(service, monkeypatch, unread):
    """Defect: a create reads its earlier claim before it is sent. A store that could not show the claim in time ended
    the save in a bare error, and nothing was saved. The save goes on, and the same call again saves nothing more."""
    root, failed = service.root, []
    store = writer_lease.get_manager().idempotency
    read = getattr(store, unread)

    def too_late(*args, **kwargs):
        if not failed:
            failed.append(unread)
            raise TimeoutError("the original mutation claim could not be checked in time")
        return read(*args, **kwargs)

    def create():
        return call(root, "record_memory", action="create", manifest_path="Knowledge Base/Records/Health/Daily/_collection.md",
                    manifest_text=DAILY_TEXT, why="summary", response_detail="full", idempotency_key="unread-claim")

    monkeypatch.setattr(store, unread, too_late)
    assert operational(create())["status"] == "committed"
    assert failed == [unread]
    listed = _collections(root)
    create()
    assert _collections(root) == listed and DAILY in listed


def test_a_row_sent_again_is_answered_when_the_time_of_its_landing_cannot_be_read(service, monkeypatch):
    """Defect: a row that had landed was answered with a bare error when a busy store could not show when it landed."""
    root = service.root
    monkeypatch.setattr(writer_lease, "_FOREGROUND_CLAIM_READ_SECONDS", 0.0)

    def append():
        return call(root, "record_memory", action="append", collection=CID, item={"title": "Unread claim"},
                    why="record the row", idempotency_key="unread-claim")

    assert append()["outcome"] == "committed"
    append()
    assert titles(root, CID) == ["Canonical", "Unread claim"]


def test_a_save_the_intake_cannot_queue_waits_out_long_store_work_and_commits(service, monkeypatch):
    """Only the caller can retry a save that the intake never queues, here one with no idempotency identity. A busy
    answer at the intake wait, while the store thread runs other work, would lose a save that lands a moment later."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import write_intake

    intake_wait = 0.3
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", str(intake_wait))
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(20)

    write_intake.start(service.root)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            occupied = pool.submit(runtime._SERVERS[service.root].call, occupy)
            try:
                assert entered.wait(5)
                write = pool.submit(call, service.root, "record_memory", action="append", collection=CID,
                                    item={"title": "Behind the work"}, item_key=LATER, why="record the row")
                time.sleep(5 * intake_wait)
                assert not write.done(), write.exception()
            finally:
                release.set()
            occupied.result(timeout=10)
            assert write.result(timeout=20)["outcome"] == "committed"
    finally:
        write_intake.stop(service.root)
    assert sorted(titles(service.root, CID)) == ["Behind the work", "Canonical"]


@pytest.mark.parametrize("intake_unreadable", [False, True], ids=["available", "unreadable"])
def test_zero_intake_wait_allows_an_idle_store_to_commit(service, monkeypatch, intake_unreadable):
    """Zero intake wait removes retries, not the first attempt at an idle store."""
    from evermatter import write_intake

    root = service.root
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0")
    write_intake.start(root)

    def unreadable(*_args, **_kwargs):
        raise OSError("intake unavailable")

    try:
        if intake_unreadable:
            monkeypatch.setattr(write_intake, "_store", unreadable)
        result = call(root, "record_memory", action="append", collection=CID, item={"title": "New row"},
                      item_key=LATER, why="record the row", idempotency_key="zero-intake-wait")
        assert result["outcome"] == "committed"
        assert titles(root, CID) == ["Canonical", "New row"]
    finally:
        write_intake.stop(root)


def _save_by_title(service, changes, **guards):
    """The save an agent sends with the collection's title, under the busy intake's own scope."""
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "record_memory")
    with request_scope(OWNER):
        return writer_lease.invoke_command(
            command, service.root, implicit_idempotency_scope="principal:session-b", action="update",
            collection=INCIDENT_LOG, item_key=ROW, changes=changes, why="resolve the entry", **guards)


def _incident_guards(root):
    view = call(root, "record_memory", action="query", collection=INCIDENT_LOG)
    (record,) = view["rows"]
    return {"expected_container_hash": view["snapshot"], "expected_item_version": record["item_version"]}


@pytest.mark.parametrize("queued", [True, False], ids=["queued", "sent again"])
def test_a_refused_row_whose_held_copy_is_not_published_is_never_called_saved(service, monkeypatch, queued):
    """The commit of a refused row stores its held copy alone, so a failure after it proves no save."""
    from evermatter import write_intake
    from evermatter.collection_store import authority

    root, eligible, refused = service.root, authority.projection_eligible, []

    def refuse_once(writer, projection):
        batch = writer._publication
        if batch is not None and batch.committed and batch.business_started and not refused:
            refused.append(projection["kind"])
            raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "the coordinator did not answer")
        return eligible(writer, projection)

    monkeypatch.setattr(commands, "declared_refusal_before_queueing", lambda *_args, **_kwargs: None)
    row = {"action": "append", "collection": CID, "item": {"title": "Held", "count": "invalid"}, "why": "keep it",
           "idempotency_key": "held-row"}
    try:
        if queued:
            with _store_thread_held_with_intake_on(service, monkeypatch):
                receipt = call(root, "record_memory", **row)
                assert receipt["state"] == "queued"
                monkeypatch.setattr(authority, "projection_eligible", refuse_once)
            found = lambda: write_intake.read(root, ref=receipt["queued_write"]["ref"])["queued_write"]  # noqa: E731
            _until(lambda: found()["state"] in ("applied", "failed"))
            assert found()["state"] == "failed"
            error = found()["error"]
        else:
            monkeypatch.setattr(authority, "projection_eligible", refuse_once)
            with pytest.raises(OpError) as first:
                call(root, "record_memory", **row)
            assert first.value.as_public_dict().get("committed") is not True
            with pytest.raises((OpError, collections.CollectionError)) as again:
                call(root, "record_memory", **row)
            error = again.value.as_public_dict()
    finally:
        write_intake.stop(root)
    assert refused == ["held"]
    assert error["code"] == "SCHEMA_FIELD_TYPE" and error["held"]["held_id"]
    assert titles(root, CID) == ["Canonical"]


@pytest.mark.parametrize("code", ["MUTATION_BUSY", "WRITER_COORDINATOR_UNAVAILABLE"])
def test_a_queued_row_whose_files_are_refused_after_its_commit_is_saved_once(service, monkeypatch, code):
    """The collection's natural key is not filled in, so only the save's own identity can show that the row is there."""
    from evermatter import write_intake
    from evermatter.collection_store import views

    root, loose = service.root, "7c0e5d3a-1f0b-4c57-9f7e-2b9a7f0c4d11"
    text = manifest_text().replace("title: Work", "title: Loose").replace("natural_key: [title]", "natural_key: [count]")
    call(root, "record_memory", action="create", manifest_path="Knowledge Base/Records/Loose/_collection.md",
         manifest_text=sqlite_text(text.replace(CID, loose)), why="test")
    before, publish, refused = titles(root, loose), views.PublicationBatch.publish, []

    def refuse_once(batch):
        if batch.business_started and not refused:
            refused.append(code)
            raise OpError(code, "the files could not be published")
        return publish(batch)

    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            receipt = call(root, "record_memory", action="append", collection=loose, item={"title": "Queued row"},
                           why="record the row", idempotency_key="queued-row")
            assert receipt["state"] == "queued"
            monkeypatch.setattr(views.PublicationBatch, "publish", refuse_once)
        state = lambda: write_intake.read(root, ref=receipt["queued_write"]["ref"])["queued_write"]["state"]  # noqa: E731
        _until(lambda: state() in ("applied", "failed"))
        assert refused == [code]
        assert sorted(titles(root, loose)) == sorted([*before, "Queued row"]), state()
        assert state() == "applied"
    finally:
        write_intake.stop(root)



@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
def test_an_undeclared_value_for_a_store_collection_named_by_title_is_refused_while_the_store_is_busy(
        service, monkeypatch):
    """Defect: an agent set `status` to a value the collection never declares, by the collection's title, while the
    store was busy. The call came back "Queued, not saved yet" and failed only at its replay."""
    from evermatter import write_intake

    guards = _incident_guards(service.root)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            with pytest.raises(OpError) as refused:
                _save_by_title(service, {"status": "resolved"}, **guards)
            assert refused.value.code == "SCHEMA_ENUM"
            assert refused.value.message.endswith('allowed: "open", "closed"')
            assert refused.value.details["field"] == "status"
            assert _queue_listing(service.root) == []
    finally:
        write_intake.stop(service.root)
    assert titles(service.root, CID) == ["Canonical"]


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
def test_a_declared_value_for_a_store_collection_named_by_title_still_queues_while_the_store_is_busy(
        service, monkeypatch):
    from evermatter import write_intake

    guards = _incident_guards(service.root)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            queued = _save_by_title(service, {"status": "closed"}, **guards)
            assert queued["state"] == "queued"
    finally:
        write_intake.stop(service.root)


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
def test_a_busy_record_with_a_stale_guard_queues_for_the_same_first_refusal(service, monkeypatch):
    """Resending a declared value cannot repair a stale record guard."""
    from evermatter import write_intake

    root = service.root
    guards = {**_incident_guards(root), "expected_container_hash": "0" * 64}
    with pytest.raises(OpError) as direct:
        call(root, "record_memory", action="update", collection=INCIDENT_LOG, item_key=ROW,
             changes={"status": "resolved"}, why="resolve the entry", **guards)
    assert direct.value.code == "STALE_RECORD"
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            receipt = _save_by_title(service, {"status": "resolved"}, **guards)
        ref = receipt["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "failed")
        error = write_intake.read(root, ref=ref)["queued_write"]["error"]
        assert (error["code"], error["message"]) == (direct.value.code, direct.value.message)
    finally:
        write_intake.stop(root)


def _busy_call(root, tool, scope, **arguments):
    """One save under the busy intake's own scope, so that a held store thread queues it."""
    command = next(c for c in commands.product_commands_for("mcp") if c.name == tool)
    with request_scope(OWNER):
        return writer_lease.invoke_command(command, root, implicit_idempotency_scope=scope, **arguments)


def _queue_an_unrelated_append(root):
    """An append into the collection, queued while the store thread is held: an open save that edits no declaration."""
    queued = _busy_call(root, "record_memory", "principal:session-a", action="append", collection=INCIDENT_LOG,
                        item={"title": "Another entry"}, item_key=LATER, why="record another entry")
    assert queued["state"] == "queued"
    return queued["queued_write"]["ref"]


def _assert_the_busy_refusal_gives_the_direct_calls_next_step(busy, direct, new_fields):
    """The busy refusal names the direct call's `retry_with new_fields`, or none where the direct call has none. Only the
    held candidate is the direct call's alone: writing one takes the write boundary, which the check before queueing
    never takes."""
    assert (busy.details.get("retry_with") or {}).get("new_fields") == new_fields
    assert (direct.details.get("retry_with") or {}).get("new_fields") == new_fields
    assert "held" not in (busy.details.get("retry_with") or {})


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
@pytest.mark.parametrize(("changes", "code"), [({"status": "resolved"}, "SCHEMA_ENUM"),
                                               ({"colour": "red"}, "SCHEMA_UNKNOWN_FIELD")])
@pytest.mark.parametrize("by_id", [False, True], ids=["by-key", "by-id"])
def test_a_store_row_edit_with_a_value_its_declaration_refuses_is_refused_behind_an_open_save(
        service, monkeypatch, changes, code, by_id):
    """Defect: any open save hid the declared-value check of a store row edit, because the row's own guards can change
    while a save is open. The declaration alone refuses these values whatever row is edited, so the edit came back
    queued and failed only at its replay with the commit's refusal."""
    from evermatter import write_intake

    root = service.root
    view = call(root, "record_memory", action="query", collection=INCIDENT_LOG)
    (record,) = view["rows"]
    target = ({"item_id": record["id"]} if by_id else
              {"item_key": ROW, "expected_container_hash": view["snapshot"],
               "expected_item_version": record["item_version"]})
    update = dict(action="update", collection=INCIDENT_LOG, changes=changes, why="correct the entry", **target)
    with pytest.raises(OpError) as direct:
        call(root, "record_memory", **update)
    assert direct.value.code == code
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _queue_an_unrelated_append(root)
            with pytest.raises(OpError) as refused:
                _busy_call(root, "record_memory", "principal:session-b", **update)
            assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
            _assert_the_busy_refusal_gives_the_direct_calls_next_step(
                refused.value, direct.value, ["colour"] if code == "SCHEMA_UNKNOWN_FIELD" else None)
            assert [item["ref"] for item in _queue_listing(root)] == [first]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
@pytest.mark.parametrize(("item", "code", "names"), [
    ({"title": "An incident", "colour": "red"}, "SCHEMA_UNKNOWN_FIELD", "colour"),
    ({"count": 3}, "SCHEMA_REQUIRED_FIELD", "title"),
], ids=["unknown-field", "missing-required-field"])
def test_a_busy_save_the_declaration_refuses_is_refused_at_the_call_when_opening_the_store_is_costly(
        service, monkeypatch, item, code, names):
    """Defect: a store of about a hundred collections cost more steps to open a reader than the check's whole step
    allowance, so the check never refused and the save queued, to fail at its replay. The fixture's few
    collections open cheaply, so each open here also runs a query that costs what that store's open costs."""
    from evermatter import request_budget, write_intake

    real_version = schema.schema_version

    def costly_open(conn, **options):
        if request_budget.store_read_checkpoint() is None:  # the service's own opens stay as they are
            return real_version(conn, **options)
        conn.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 8000) "
                     "SELECT count(*) FROM n").fetchone()
        return real_version(conn, **options)

    root = service.root
    save = dict(action="append", collection=INCIDENT_LOG, item=item, why="record an incident")
    with pytest.raises(OpError) as direct:
        call(root, "record_memory", **save)
    assert direct.value.code == code
    monkeypatch.setattr(schema, "schema_version", costly_open)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _queue_an_unrelated_append(root)
            with pytest.raises(OpError) as refused:
                _busy_call(root, "record_memory", "principal:session-b", **save)
            assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
            _assert_the_busy_refusal_gives_the_direct_calls_next_step(
                refused.value, direct.value, ["colour"] if code == "SCHEMA_UNKNOWN_FIELD" else None)
            assert [item["ref"] for item in _queue_listing(root)] == [first]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
def test_a_store_row_edit_the_row_itself_refuses_still_queues_behind_an_open_save(service, monkeypatch):
    """A stale guard is the row's to judge, and an earlier queued save can change it, so an edit whose value is also
    refused still waits for its replay, where the stale guard is the first refusal."""
    from evermatter import write_intake

    root = service.root
    guards = {**_incident_guards(root), "expected_container_hash": "0" * 64}
    update = dict(action="update", collection=INCIDENT_LOG, item_key=ROW, changes={"status": "resolved"},
                  why="resolve the entry", **guards)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _queue_an_unrelated_append(root)
            queued = _busy_call(root, "record_memory", "principal:session-b", **update)
            assert queued["state"] == "queued"
        ref = queued["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "failed")
        assert write_intake.read(root, ref=ref)["queued_write"]["error"]["code"] == "STALE_RECORD"
        assert write_intake.read(root, ref=first)["queued_write"]["state"] == "applied"
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("changes", [{"horizon": "day"}, {"priority": "urgent-ish"}], ids=["horizon", "priority"])
def test_a_plan_item_edit_with_a_value_its_declaration_refuses_is_refused_behind_an_open_save(
        service, monkeypatch, changes):
    """Defect: the same hiding for Planning, where a horizon or a priority the declaration does not allow queued behind
    any open save and failed at its replay."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="plan the release",
         item={"title": "Ship it", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"})
    (row,) = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]
    update = dict(action="update", collection=RELEASE_PLAN, item_id=row["id"], changes=changes, why="change the item")
    with pytest.raises(OpError) as direct:
        call(root, "plan_memory", **update)
    assert direct.value.code == "INVALID_PLAN"
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            queued = _busy_call(root, "plan_memory", "principal:session-a", action="add", collection=RELEASE_PLAN,
                                why="plan another", item={"title": "Another", "kind": "area"})
            assert queued["state"] == "queued"
            with pytest.raises(OpError) as refused:
                _busy_call(root, "plan_memory", "principal:session-b", **update)
            assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
            assert [item["ref"] for item in _queue_listing(root)] == [queued["queued_write"]["ref"]]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
@pytest.mark.parametrize(("tool", "more"), [
    ("record_memory", {}), ("record_memory", {"new_fields": ["sensitivity"]}), ("plan_memory", {}),
], ids=["record", "labelled record", "plan"])
def test_a_store_save_to_a_collection_title_the_catalogue_does_not_hold_is_refused_behind_an_open_save(
        service, monkeypatch, tool, more):
    """Defect: any open save kept a save to a mistyped collection title queued, so INVALID_COLLECTION_PATH came only at its
    replay. The title names no collection of the store, and an open append cannot add one, so it is refused at once."""
    from evermatter import write_intake

    root = service.root
    missing = "Incident Logs"
    arguments = ({"action": "append", "item": {"title": "An incident"}, "item_key": LATER, "why": "record an incident"}
                 if tool == "record_memory" else {"action": "add", "item": {"title": "Ship it"}, "why": "plan it"})
    if more:
        arguments = {**arguments, **more, "item": {**arguments["item"], "sensitivity": ["health"]}}
    with pytest.raises(OpError) as direct:
        call(root, tool, collection=missing, **arguments)
    assert direct.value.code == "INVALID_COLLECTION_PATH"
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _queue_an_unrelated_append(root)
            with pytest.raises(OpError) as refused:
                _busy_call(root, tool, "principal:session-b", collection=missing, **arguments)
            assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
            assert refused.value.remediation == direct.value.remediation
            assert [item["ref"] for item in _queue_listing(root)] == [first]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
@pytest.mark.parametrize("spelled", [INCIDENT_LOG, INCIDENT_LOG.upper()], ids=["title", "title-in-capitals"])
def test_a_store_save_to_a_collection_the_catalogue_holds_still_queues_behind_an_open_save(
        service, monkeypatch, spelled):
    """The title check refuses only a title that no collection carries, in whatever case the title is typed."""
    from evermatter import write_intake

    root = service.root
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _queue_an_unrelated_append(root)
            queued = _busy_call(root, "record_memory", "principal:session-b", action="append", collection=spelled,
                                item={"title": "One more entry"}, item_key="more", why="record another entry")
            assert queued["state"] == "queued"
            assert [item["ref"] for item in _queue_listing(root)] == [first, queued["queued_write"]["ref"]]
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize(
    ("service", "item", "code"),
    [(None, {"title": "Held queued", "count": "invalid"}, "SCHEMA_FIELD_TYPE"),
     (None, {"title": "Held queued", "count": "x" * (records._MAX_HELD_BYTES + 1)}, "SCHEMA_FIELD_TYPE"),
     (None, {"count": 3}, "SCHEMA_REQUIRED_FIELD"),
     (INCIDENT_TEXT, {"title": "Held queued", "status": "resolved"}, "SCHEMA_ENUM")],
    ids=["held", "too-large-to-hold", "never-held", "undeclared-value"],
    indirect=["service"],
)
def test_a_queued_add_the_schema_refuses_ends_as_that_refusal_not_an_unknown_outcome(service, monkeypatch, item, code):
    """Defect: a queued add that the schema refuses ended its replay as MUTATION_OUTCOME_UNKNOWN, although
    the refusal, and what became of its held copy, were known when the store committed. The store marks its
    commit gate before it validates, so only the definite refusal tells the replay that nothing was written."""
    from evermatter import write_intake

    root = service.root
    # Stands in for the declared check answering "unknown": production does so when an earlier queued save
    # changes the declaration, or when the check runs out of its time budget. The add then queues.
    monkeypatch.setattr(commands, "declared_refusal_before_queueing", lambda *_args, **_kwargs: None)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "record_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            receipt = writer_lease.invoke_command(
                command, root, implicit_idempotency_scope="principal:session-b", action="append", collection=CID,
                item=item, why="keep it")
        assert receipt["state"] == "queued"
        ref = receipt["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "failed")
        error = write_intake.read(root, ref=ref)["queued_write"]["error"]
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            held = [row[0] for row in reader.execute("SELECT held_id FROM held_candidates")]
    finally:
        write_intake.stop(root)
    assert error["code"] == code
    if item.get("count") == "invalid" or code == "SCHEMA_ENUM":
        # A small value of the wrong type or outside its enum is held for the retry.
        assert [error["held"]["held_id"]] == held == [error["retry_with"]["held"]]
    elif code == "SCHEMA_FIELD_TYPE":
        assert held == [] and error["warnings"] == [records._HOLD_FAILED_WARNING]
    else:
        assert held == [] and "held" not in error
    assert titles(root, CID) == ["Canonical"]


RELEASE_PLAN = "Release Plan"
RELEASE_PLAN_ID = "77777777-7777-4777-8777-777777777777"


def _create_release_plan_with_effort(root):
    text = sqlite_text(manifest_text("planning").replace(CID, RELEASE_PLAN_ID).replace("title: Work", f"title: {RELEASE_PLAN}"))
    text = text.replace("    area: {type: string}\n", "    area: {type: string}\n    effort: {type: enum, enum: [small, large]}\n")
    call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
         manifest_text=text, why="plan the releases")
    return text


@pytest.mark.parametrize("service", [pytest.param(INCIDENT_TEXT, id="incident-log")], indirect=True)
def test_busy_public_adds_refuse_undeclared_values_without_queueing(service, monkeypatch, tmp_path):
    """MCP can supply reply settings that the store writer does not accept as arguments."""
    from fastmcp import Client
    from test_write_intake import _mcp_server

    from evermatter import write_intake, write_intake_kept

    schema_path = Path("Knowledge Base/_Schema")
    shutil.copytree(FIXTURE_VAULT / schema_path, service.root / schema_path, dirs_exist_ok=True)
    _create_release_plan_with_effort(service.root)
    server = _mcp_server(monkeypatch, tmp_path)

    async def check():
        async with Client(server) as client:
            with _store_thread_held_with_intake_on(service, monkeypatch):
                record = await client.call_tool("add_record", {
                    "collection": INCIDENT_LOG, "why": "record an incident",
                    "item": {"title": "An incident", "status": "resolved"},
                }, raise_on_error=False)
                manifest = await client.call_tool("manage_memory", {
                    "operation": "records.create",
                    "arguments": {
                        "manifest_path": DAILY_PATH, "why": "create a daily ledger",
                        "manifest_text": DAILY_TEXT.replace("  fields:\n", "  fields:\n    confidence: {type: number}\n", 1),
                    },
                }, raise_on_error=False)
                mixed = await client.call_tool("add_record", {
                    "collection": INCIDENT_LOG, "why": "record an incident",
                    "item": {"title": "Another incident", "status": "resolved",
                             "actual": "Observed result", "expected": "Expected result"},
                }, raise_on_error=False)
                plan = await client.call_tool("add_plan_item", {
                    "collection": RELEASE_PLAN, "why": "plan the release",
                    "item": {"title": "A new release", "kind": "outcome", "status": "resolved",
                             "commitment": "committed", "horizon": "week"},
                }, raise_on_error=False)
                assert _queue_listing(service.root) == []
                for reply, code in (
                    (record, "SCHEMA_ENUM"), (mixed, "SCHEMA_UNKNOWN_FIELD"),
                    (plan, "INVALID_PLAN"), (manifest, "EXCLUDED_FIELD"),
                ):
                    error = reply.structured_content["error"]
                    assert error["code"] == code
                    assert write_intake_kept.INPUT_KEPT in error["message"]
                    assert error["kept"]["ref"].startswith(write_intake.REF_PREFIX)

                control = await client.call_tool("add_record", {
                    "collection": INCIDENT_LOG, "why": "record an incident",
                    "item": {"title": "An open incident", "status": "open"},
                }, raise_on_error=False)
                (queued,) = _queue_listing(service.root)
                assert queued["ref"] == control.structured_content["queued_write"]["ref"]

    try:
        asyncio.run(check())
    finally:
        write_intake.stop(service.root)


@pytest.mark.parametrize(
    ("named_by", "status", "refused"),
    [
        ("plan_id", "resolved", "INVALID_PLAN"),
        ("plan_id", "on-hold", None),
        ("another item's plan_id", "on-hold", "INVALID_PLAN"),
        ("stale item_id", "resolved", "STALE_ITEM"),
    ],
    ids=["undefined", "removed-but-stored", "removed-and-stored-by-another-item", "undefined-by-stale-item-id"],
)
def test_a_planning_status_for_a_store_collection_is_refused_while_the_store_is_busy_unless_its_item_stores_it(
        service, monkeypatch, named_by, status, refused):
    """Defect: a Planning status outside the Planning values came back "Queued, not saved yet" and failed only at its
    replay. The check reads the item the update names by its key, at the caller's version, beside the busy store
    thread. An item keeps a status that the owner has since removed, so an update that sends it again queues; another
    item cannot take that status. A stale item id gets STALE_ITEM and the current id from the
    served snapshot, not a refusal of its status."""
    from evermatter import write_intake

    root = service.root
    text = sqlite_text(manifest_text("planning").replace(CID, RELEASE_PLAN_ID).replace("title: Work", f"title: {RELEASE_PLAN}"))
    call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
         manifest_text=text, why="plan the releases")
    values = call(root, "schema_memory", subject="planning-values", operation="inspect")
    call(root, "schema_memory", subject="planning-values", operation="save", expected_hash=values["content_hash"],
         proposal={"upsert": {"status.on-hold": {"attributes": {"class": "open"}}}}, why="items that wait")
    for title, stored in (("Wait on the vendor", "on-hold"), ("Ship the release", "active")):
        call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="plan it", item={
            "title": title, "kind": "outcome", "status": stored, "commitment": "committed", "horizon": "week"})
    history = call(root, "schema_memory", subject="planning-values", operation="history")
    call(root, "schema_memory", subject="planning-values", operation="restore", version=history["versions"][0]["version"],
         expected_hash=history["content_hash"], why="keep the shipped statuses")
    title = "Ship the release" if named_by == "another item's plan_id" else "Wait on the vendor"
    view = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)
    (row,) = [row for row in view["rows"] if row["title"] == title]
    target = {"plan_id": row["plan_id"], "expected_container_hash": view["snapshot"],
              "expected_item_version": row["item_version"]}
    if named_by == "stale item_id":
        target = {"item_id": row["id"]}
        call(root, "plan_memory", action="update", collection=RELEASE_PLAN, item_id=row["id"],
             changes={"priority": "low"}, why="it can wait")
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            def save():
                return writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", action="update",
                    collection=RELEASE_PLAN, changes={"status": status, "priority": "high"}, why="settle the release",
                    **target)
            if refused:
                with pytest.raises(OpError) as refusal:
                    save()
                assert refusal.value.code == refused
                message = refusal.value.message
                status_refused = message.startswith("status must be one of: candidate, planned")
                assert status_refused == (refused == "INVALID_PLAN")
                assert _queue_listing(root) == []
            else:
                assert save()["state"] == "queued"
    finally:
        write_intake.stop(root)


def test_an_add_with_two_bad_values_and_no_parent_is_refused_at_once_while_the_store_is_busy(service, monkeypatch):
    """Defect: once a refusal named every bad value and the new item's parent chain, the call-time check, which named
    only the first bad value, no longer matched the commit's refusal, so the add came back "Queued, not saved yet"
    and failed at its replay."""
    from evermatter import write_intake

    root = service.root
    text = sqlite_text(manifest_text("planning").replace(CID, RELEASE_PLAN_ID).replace("title: Work", f"title: {RELEASE_PLAN}"))
    call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
         manifest_text=text, why="plan the releases")
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            with pytest.raises(OpError) as refusal:
                writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", action="add",
                    collection=RELEASE_PLAN, item={"title": "Ship it", "status": "bogus", "priority": "bogus"},
                    why="plan it")
        message = refusal.value.message
        assert refusal.value.code == "INVALID_PLAN"
        assert "status must be one of" in message and "priority must be one of" in message
        assert "once committed, kind work-item takes an active parent" in message
        assert _queue_listing(root) == []
    finally:
        write_intake.stop(root)


def test_a_committed_active_add_without_the_parent_its_kind_requires_is_refused_at_once_while_the_store_is_busy(
        service, monkeypatch):
    """Defect (2026-12-18): a committed, active item of a kind that takes a parent, sent with no parent while another
    save was open, came back "Queued, not saved yet" and failed at its replay with INVALID_PLAN_RELATION. The kind's
    parent rule and the add's own values decide that, so it is refused at once, and so is a parent that is
    not spelled as a reference; the same add that refers to a parent still queues, because a save already open may
    create that parent."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    add = dict(action="add", collection=RELEASE_PLAN, why="plan it",
               item={"title": "Ship it", "kind": "work-item", "status": "active", "commitment": "committed",
                     "horizon": "week"})
    with pytest.raises(OpError) as direct:
        call(root, "plan_memory", **add)
    assert direct.value.code == "INVALID_PLAN_RELATION"
    with pytest.raises(OpError, match="parent must be a Planning reference") as by_name:
        call(root, "plan_memory", **{**add, "item": {**add["item"], "parent": "platform"}})
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            first = _busy_call(root, "plan_memory", "principal:session-a", action="add", collection=RELEASE_PLAN,
                               why="plan another", item={"title": "Platform", "kind": "area"})
            assert first["state"] == "queued"
            with pytest.raises(OpError) as refused:
                _busy_call(root, "plan_memory", "principal:session-b", **add)
            assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
            assert "takes an active parent of kind" in refused.value.message
            assert [item["ref"] for item in _queue_listing(root)] == [first["queued_write"]["ref"]]

            with pytest.raises(OpError) as misspelled:
                _busy_call(root, "plan_memory", "principal:session-b", **{**add, "item": {**add["item"], "parent": "platform"}})
            assert (misspelled.value.code, misspelled.value.message) == (by_name.value.code, by_name.value.message)
            named = _busy_call(root, "plan_memory", "principal:session-b",
                               **{**add, "item": {**add["item"], "parent": f"evermatter://plan/{RELEASE_PLAN_ID}/{uuid.uuid4()}"}})
            assert named["state"] == "queued"
    finally:
        write_intake.stop(root)


def test_a_refused_move_of_an_inbox_item_says_all_it_needs_while_the_store_is_busy(service, monkeypatch):
    """The check at call time names what the whole item lacks, as the commit does, so the two texts are equal and
    the move is refused at once instead of being queued to fail."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="keep it", item={"title": "Return the ladder"})
    (row,) = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]
    move = dict(action="triage", collection=RELEASE_PLAN, item_id=row["id"], transition={"status": "done"},
                why="it is back")
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    with pytest.raises(OpError) as direct:
        call(root, "plan_memory", **move)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            with pytest.raises(OpError) as busy:
                writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", **move)
        assert (busy.value.code, busy.value.message) == (direct.value.code, direct.value.message)
        assert "planned, active and blocked need horizon week" in busy.value.message
        assert _queue_listing(root) == []
    finally:
        write_intake.stop(root)


def test_an_area_update_that_deletes_a_field_it_lacks_is_refused_for_its_value_while_the_store_is_busy(
        service, monkeypatch):
    """Defect: an update of an area that deleted a parent it never had and set an undeclared effort queued, and its
    replay refused the effort. A null deletes its field and supplies nothing that an area may not carry, so the
    effort is refused at once, as a direct update refuses it."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="plan the platform",
         item={"title": "Platform", "kind": "area"})
    view = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)
    (row,) = view["rows"]
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            with pytest.raises(OpError) as refused:
                writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", action="update",
                    collection=RELEASE_PLAN, plan_id=row["plan_id"], expected_container_hash=view["snapshot"],
                    expected_item_version=row["item_version"], changes={"parent": None, "effort": "medium"},
                    why="size the platform")
            assert refused.value.code == "SCHEMA_ENUM"
            assert _queue_listing(root) == []
    finally:
        write_intake.stop(root)


def test_a_busy_plan_add_queues_if_a_revision_declares_its_value_during_the_check(service, monkeypatch):
    """A queued Planning revision that commits after the declaration read can make the add valid."""
    from types import MappingProxyType

    from evermatter import write_intake

    root = service.root
    text = _create_release_plan_with_effort(root)
    guards = call(root, "plan_memory", action="inspect", collection=RELEASE_PLAN)["lifecycle_guards"]
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    resume = threading.Event()
    claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: claim(root) if resume.is_set() else 0.05)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            revision = writer_lease.invoke_command(
                command, root, implicit_idempotency_scope="principal:session-b", action="revise",
                collection=RELEASE_PLAN, manifest_text=text.replace("[small, large]", "[small, medium, large]"),
                why="declare medium effort", **guards)
        assert revision["state"] == "queued"
        revision_ref = revision["queued_write"]["ref"]
        check = commands._DECLARED_VALUE_REFUSALS["plan_memory"]

        def check_then_apply(*args):
            refusal = check(*args)
            assert refusal is not None and refusal.code == "SCHEMA_ENUM"
            resume.set()
            _until(lambda: write_intake.read(root, ref=revision_ref)["queued_write"]["state"] == "applied")
            return refusal

        monkeypatch.setattr(commands, "_DECLARED_VALUE_REFUSALS",
                            MappingProxyType({**commands._DECLARED_VALUE_REFUSALS, "plan_memory": check_then_apply}))
        monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 10.0)
        with request_scope(OWNER):
            add = writer_lease.invoke_command(
                command, root, implicit_idempotency_scope="principal:session-c", action="add", collection=RELEASE_PLAN,
                item={"title": "Ship it", "kind": "area", "effort": "medium"}, why="size the release")
        assert add["state"] == "queued"
        add_ref = add["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=add_ref)["queued_write"]["state"] == "applied")
        (row,) = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]
        assert row["effort"] == "medium"
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize(
    ("action", "stored_kind", "sent", "at_once"),
    [
        ("triage", "outcome", {"transition": {"kind": "unregistered-kind", "status": None}}, False),
        ("triage", "outcome", {"transition": {"kind": "unregistered-kind", "effort": "large"}}, False),
        ("triage", "area", {"transition": {"parent": None, "kind": "unregistered-kind"}}, False),
        ("update", "outcome", {"changes": {"kind": "unregistered-kind", "size": "large"}}, False),
        ("update", "outcome", {"changes": {"kind": "unregistered-kind"}, "why": "size it\nthen ship it"}, False),
        ("add", None, {"item": {"title": "x" * 513, "kind": "unregistered-kind"}}, False),
        ("add", None, {"item": {"title": "Ship it", "lifecycle": "paused", "effort": "medium"}}, False),
        ("add", None, {"item": {"title": "Ship it", "kind": "area", "effort": "medium"}}, True),
        ("add", None, {"item": {"title": "Ship it", "kind": "area", "status": "bogus", "effort": "medium"}}, False),
        ("add", None, {"item": {"title": "Ship it", "kind": "outcome", "status": "resolved",
                                "commitment": "committed", "horizon": "week"}}, True),
        ("add", None, {"item": {"title": "Ship it", "kind": "outcome", "status": None,
                                "commitment": "committed", "horizon": "week"}}, True),
        ("triage", "outcome", {"transition": {"parent": None, "kind": "unregistered-kind"}}, True),
    ],
    ids=["triage-with-a-null-status", "triage-with-an-unsupported-field", "triage-of-an-area",
         "update-with-an-undeclared-field", "update-with-a-two-line-why", "add-with-a-long-title",
         "add-with-an-unknown-lifecycle", "add-with-an-undeclared-effort", "area-with-a-status",
         "add-with-an-undeclared-status", "add-with-a-null-status", "triage-that-deletes-a-parent"],
)
def test_a_busy_planning_save_gets_the_refusal_that_the_same_save_gets_directly(
        service, monkeypatch, action, stored_kind, sent, at_once):
    """Defect: a busy triage that the commit refuses as malformed, such as one with a null status or an unsupported
    field, was refused for its undeclared kind and told to resend another kind, which cannot fix it. A busy save gets
    a value's refusal at once only where the commit refuses that value first; otherwise it queues, and its replay
    refuses it as the same save sent directly is refused."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    target = {}
    if stored_kind is not None:
        item = {"title": "Platform", "kind": "area"} if stored_kind == "area" else {
            "title": "Ship the release", "kind": stored_kind, "status": "active", "commitment": "committed",
            "horizon": "week"}
        call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="plan it", item=item)
        view = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)
        (row,) = view["rows"]
        target = {"plan_id": row["plan_id"], "expected_container_hash": view["snapshot"],
                  "expected_item_version": row["item_version"]}
    save = {"action": action, "collection": RELEASE_PLAN, "why": "sort the release", **target, **sent}
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            try:
                queued = writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", **save)
            except OpError as refused:
                busy = (refused.code, refused.message)
                assert _queue_listing(root) == []
            else:
                busy = None
        assert (busy is not None) == at_once
        if busy is None:
            ref = queued["queued_write"]["ref"]
            _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "failed")
            error = write_intake.read(root, ref=ref)["queued_write"]["error"]
            busy = (error["code"], error["message"])
    finally:
        write_intake.stop(root)
    with pytest.raises(OpError) as direct:
        call(root, "plan_memory", **save)
    assert busy == (direct.value.code, direct.value.message)


def test_a_busy_plan_add_does_not_disclose_values_on_a_disabled_summary_route(service, monkeypatch):
    """A disabled summary route must not disclose its enum when a Planning add would queue."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED - {capability.RECORDS_SUMMARY_V1})
    save = {"action": "add", "collection": RELEASE_PLAN, "why": "size the release",
            "item": {"title": "Ship it", "kind": "area", "effort": "medium"}}
    with pytest.raises(OpError) as direct:
        call(root, "plan_memory", **save)
    assert direct.value.code == capability.UNAVAILABLE

    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    queued_ref = None
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            try:
                receipt = writer_lease.invoke_command(command, root, implicit_idempotency_scope="principal:session-b", **save)
            except OpError as refused:
                assert (refused.code, refused.message) == (direct.value.code, direct.value.message)
                assert _queue_listing(root) == []
            else:
                assert receipt["state"] == "queued"
                queued_ref = receipt["queued_write"]["ref"]
        if queued_ref is not None:
            _until(lambda: write_intake.read(root, ref=queued_ref)["queued_write"]["state"] == "failed")
            error = write_intake.read(root, ref=queued_ref)["queued_write"]["error"]
            assert (error["code"], error["message"]) == (direct.value.code, direct.value.message)
    finally:
        write_intake.stop(root)


def test_a_cloud_read_only_cell_refuses_a_busy_planning_write_before_intake(service, monkeypatch):
    """An existing queue must not bypass read-only mode or expose the collection's enum choices."""
    from evermatter import cloud_cell, write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            first = writer_lease.invoke_command(
                command, root, implicit_idempotency_scope="principal:session-a", action="add",
                collection=RELEASE_PLAN_ID, why="size the earlier release",
                item={"title": "Earlier release", "kind": "area", "effort": "small"})
            assert first["state"] == "queued"
            monkeypatch.setenv(cloud_cell.CLOUD_READ_ONLY_ENV, "1")
            with pytest.raises(OpError) as refused:
                writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", action="add",
                    collection=RELEASE_PLAN_ID, why="size the release",
                    item={"title": "Ship it", "kind": "area", "effort": "medium"})
            assert refused.value.code == "VAULT_READ_ONLY"
            assert [item["ref"] for item in write_intake.read(root)["items"]] == [first["queued_write"]["ref"]]
    finally:
        write_intake.stop(root)


def test_a_busy_plan_add_reads_its_refusal_without_scanning_another_collections_held_candidates(service, monkeypatch):
    """The busy check reads one collection's held rows through the collection index, so another collection's
    10,000 held candidates cost it nothing: the save's certain refusal answers instead of the save queueing."""
    from evermatter import write_intake

    root = service.root
    _create_release_plan_with_effort(root)
    # These rows belong to the other collection. The write's release proof must look past them.
    with closing(sqlite3.connect(connection.store_path(root))) as database, database:
        database.executemany(
            "INSERT INTO held_candidates (held_id, collection_id, kind, candidate_json) "
            "VALUES (?, ?, 'write-refusal', '{}')",
            ((f"held-{number}", CID) for number in range(10_000)))
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), request_scope(OWNER):
            started = time.monotonic()
            with pytest.raises(OpError) as refused:
                writer_lease.invoke_command(
                    command, root, implicit_idempotency_scope="principal:session-b", action="add",
                    collection=RELEASE_PLAN_ID, why="size the release",
                    item={"title": "Ship it", "kind": "area", "effort": "medium"})
            assert time.monotonic() - started < 3
    finally:
        write_intake.stop(root)
    assert refused.value.code == "SCHEMA_ENUM"


@pytest.mark.parametrize("steps", [None, 16_000], ids=["records", "planning"])
def test_a_bounded_ownership_read_does_not_wait_for_a_locked_store(tmp_path, steps):
    """A busy write's passive check must stop at the first locked schema read."""
    from evermatter import request_budget

    path = tmp_path / "locked.sqlite"
    with closing(sqlite3.connect(path)) as locker:
        locker.execute("CREATE TABLE store_meta (key TEXT PRIMARY KEY, value TEXT)")
        locker.execute("BEGIN EXCLUSIVE")
        checkpoint = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=0.5),
                                                   bound_store_reads=True, store_sql_steps=steps)
        started = time.monotonic()
        with request_budget.checking(checkpoint), pytest.raises(sqlite3.OperationalError, match="locked"):
            with connection.ownership_reader(path):
                pytest.fail("the locked store admitted a reader")
        assert time.monotonic() - started < 1


def test_a_passive_read_declines_an_active_store_publication(service, monkeypatch):
    """An ongoing view publication must not make the busy check wait for the writer's timeout."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget

    manager = service.manager
    monkeypatch.setattr(manager, "_mutation_timeout_seconds", 3.0)

    def read_beside_publication():
        check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=0.5), bound_store_reads=True)
        with request_budget.checking(check), pytest.raises(OpError) as refused:
            runtime.read_served(service.root, lambda: pytest.fail("publication admitted a passive reader"))
        return refused.value.code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with manager._store_publication_window(manager._fencing_token, patience=5):
            assert pool.submit(read_beside_publication).result(timeout=1) == "COLLECTION_STORE_BUSY"


def _replica_reaches(root, commit_seq):
    head = json.loads(store_meta(root).get(schema.META_PUBLISHED_REPLICA_HEAD) or "null")
    return head is not None and int(head["commit_seq"]) >= commit_seq


def test_the_replica_publishes_while_the_store_thread_is_never_idle(service, monkeypatch):
    """Defect: under back-to-back store requests and reads beside the store thread, an acknowledged row
    never reaches the vault replica. Each publication step waited for an instant with no store borrower,
    and the store thread borrows the store for each whole request, so that instant never came."""
    root, manager = service.root, service.manager
    server = runtime._SERVERS[root]
    _published(SimpleNamespace(meta=lambda: store_meta(root)))
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 1.0)  # due a moment after the row, not a minute
    stop, turns, refusals = threading.Event(), [], []

    def requests():
        while not stop.is_set():
            try:
                server.call(lambda: time.sleep(0.02), wake_maintenance=False)
                turns.append(1)
            except (OpError, CollectionStoreError) as error:
                refusals.append(error.code)

    def reads_beside():
        while not stop.is_set():
            try:
                with manager._collection_store_checkout():
                    time.sleep(0.04)
            except (OpError, CollectionStoreError) as error:
                refusals.append(error.code)

    # Three callers keep the queue full, and three overlapping reads keep a borrower beside the thread.
    load = [threading.Thread(target=work, daemon=True) for work in (requests,) * 3 + (reads_beside,) * 3]
    for thread in load:
        thread.start()
    try:
        _until(lambda: len(turns) > 20)
        assert call(root, "record_memory", action="append", collection=CID, item={"title": "Under load"},
                    item_key=LATER, why="a save under load")["outcome"] == "committed"
        committed = int(store_meta(root)[schema.META_COMMIT_SEQ])
        _until(lambda: _replica_reaches(root, committed), seconds=20)
    finally:
        stop.set()
        for thread in load:
            thread.join(10)
    # Each publication step held the store thread and gated its borrowers; every one of them still got through.
    assert refusals == []


@pytest.mark.parametrize("held", ["at the swap", "during the hash"])
def test_a_refused_swap_keeps_its_copy_and_publishes_it_once_the_store_drains(service, monkeypatch, held):
    """Defect: a swap step that a read beside the store thread kept from draining threw the finished
    copy away, and the next attempt copied the whole store again. The swap leaves the boundary to hash
    the copy, and the step that resumes it after the hash was refused the same way."""
    root, manager = service.root, service.manager
    _published(SimpleNamespace(meta=lambda: store_meta(root)))
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 1.0)
    publish = replica.publish_replica_concurrently
    # A short drain, so a read held past it refuses the step at once.
    monkeypatch.setattr(replica, "publish_replica_concurrently", lambda *a, **k: publish(*a, **{**k, "patience": 0.5}))
    copies, refusals = [], []
    reading, done = threading.Event(), threading.Event()

    def read_beside():
        with manager._collection_store_checkout():
            reading.set()
            done.wait(30)

    reader = threading.Thread(target=read_beside, daemon=True)

    def hold_a_read(now):
        # On the publisher's thread: the read starts while no step holds the gate, and lasts past the next step.
        if now == held and not reading.is_set():
            reader.start()
            assert reading.wait(5)

    stage, file_sha256 = snapshot.staged_collection_snapshot, snapshot._file_sha256

    @contextmanager
    def counted_copy(*args, **kwargs):
        with stage(*args, **kwargs) as artifact:
            copies.append(artifact.path.name)
            hold_a_read("at the swap")
            yield artifact

    def hashing(*args):
        if copies:  # the first hash after the copy is the swap's check of the copied bytes
            hold_a_read("during the hash")
        return file_sha256(*args)

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", counted_copy)
    monkeypatch.setattr(snapshot, "_file_sha256", hashing)
    window = manager._store_publication_window

    @contextmanager
    def observed(*args, **kwargs):
        with ExitStack() as step:
            try:
                step.enter_context(window(*args, **kwargs))
            except CollectionStoreError as error:
                if reading.is_set():
                    refusals.append(error.code)
                raise
            yield

    monkeypatch.setattr(manager, "_store_publication_window", observed)
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "After the copy"},
                item_key=LATER, why="a save the next copy carries")["outcome"] == "committed"
    committed = int(store_meta(root)[schema.META_COMMIT_SEQ])
    try:
        _until(lambda: "COLLECTION_STORE_BUSY" in refusals, seconds=20)
        assert not _replica_reaches(root, committed)
    finally:
        done.set()
        if reader.is_alive():
            reader.join(10)
    _until(lambda: _replica_reaches(root, committed), seconds=20)
    assert len(copies) == 1, copies


def test_a_publication_step_waiting_for_the_boundary_lets_its_holder_retire_the_store(service):
    """Defect: a publication step that waited for the vault boundary marked the store as handed off, so the
    boundary's holder, an adoption retiring the live store, was refused as still borrowed."""
    manager = service.manager
    outcome = []

    def step():
        try:
            with manager._store_publication_window(manager._fencing_token, patience=10):
                outcome.append("held")
        except CollectionStoreError as error:
            outcome.append(error.code)

    stepper = threading.Thread(target=step, daemon=True)
    with manager._mutation_coordinator_for(service.root).hold(timeout_seconds=5, operation="adopt_local"):
        stepper.start()
        _until(lambda: manager._store_publishing)
        # Polled: a background tick can borrow the store for a moment. The defect refused for the step's
        # whole patience (10 s), so a retire within 5 s still tells them apart.
        _until(manager._collection_store.retire_idle_handle, seconds=5)
    stepper.join(10)
    assert outcome == ["held"]


def _publication_step(manager, outcome, *, patience):
    """A publication step on its own thread that records "held" or the cause of its refusal."""
    def step():
        try:
            with manager._store_publication_window(manager._fencing_token, patience=patience):
                outcome.append("held")
        except CollectionStoreError as error:
            outcome.append(error.reason)

    stepper = threading.Thread(target=step, daemon=True)
    stepper.start()
    return stepper


def test_a_read_within_its_allowance_passes_a_publication_step_that_still_drains(service):
    """Defect: a read that cannot wait, such as a save's busy check, was refused as busy for as long as a
    publication step waited for the reads already in flight, though the step held nothing yet."""
    from evermatter import request_budget

    manager = service.manager
    _published(SimpleNamespace(meta=lambda: store_meta(service.root)))
    reading, done, outcome = threading.Event(), threading.Event(), []

    def read_in_flight():
        with manager._collection_store_checkout():
            reading.set()
            done.wait(10)

    reader = threading.Thread(target=read_in_flight, daemon=True)
    reader.start()
    assert reading.wait(5)
    stepper = _publication_step(manager, outcome, patience=20)
    try:
        _until(lambda: manager._store_publishing)
        # The allowance only makes the read one that cannot wait; it is long enough for a slow machine.
        check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=5), bound_store_reads=True)
        with request_budget.checking(check):
            assert runtime.read_served(service.root, lambda: "answered") == "answered"
    finally:
        done.set()
        reader.join(10)
    stepper.join(15)
    assert outcome == ["held"]


def test_a_save_in_flight_reads_the_store_through_a_publication_step(service):
    """Defect: a save whose guard was in flight when a publication step began waited at the step's gate to
    read the store, while the step waited for the save, until the step's drain gave up."""
    root, manager = service.root, service.manager
    _published(SimpleNamespace(meta=lambda: store_meta(root)))
    guarded, gated, outcome, read = threading.Event(), threading.Event(), [], []

    def save():
        with request_scope(OWNER), manager.writer_authority_guard(vault_root=root):
            guarded.set()
            assert gated.wait(10)
            with manager._collection_store_checkout():
                read.append(True)

    saver = threading.Thread(target=save, daemon=True)
    saver.start()
    assert guarded.wait(10)
    # The drain gives up after half its patience, before a checkout waiting at the gate would.
    stepper = _publication_step(manager, outcome, patience=4)
    _until(lambda: manager._store_publishing)
    gated.set()
    saver.join(10)
    stepper.join(10)
    assert read and outcome == ["held"]


def test_a_publication_step_ends_when_a_save_in_flight_waits_for_the_store_thread(service):
    """Defect: a save whose guard was in flight when a publication step began, and whose next request then
    waited for the store thread, kept the step and every arrival at its gate waiting for the whole drain.
    The step holds that thread, so the save could not finish before its own request was refused."""
    root, manager = service.root, service.manager
    server = runtime._SERVERS[root]
    _published(SimpleNamespace(meta=lambda: store_meta(root)))
    guarded, turn_held, saved = threading.Event(), threading.Event(), []

    def save():
        with request_scope(OWNER), manager.writer_authority_guard(vault_root=root):
            guarded.set()
            assert turn_held.wait(10)
            server.call(lambda: None, wake_maintenance=False)
            saved.append(True)

    saver = threading.Thread(target=save, daemon=True)
    saver.start()
    assert guarded.wait(10)
    # A drain bound (half the patience) past the save request's acceptance deadline: only the early end
    # refuses the step before that request is refused.
    with server.publication_turn(until=time.monotonic() + 10, cancelled=lambda: False):
        turn_held.set()
        with pytest.raises(CollectionStoreError) as refused:
            with manager._store_publication_window(manager._fencing_token, patience=20,
                                                   waits_on_store=server.waits_for_thread):
                pytest.fail("the step drained a save that waits for the store thread it holds")
    saver.join(10)
    assert refused.value.reason.endswith("it waits for the store thread")
    assert saved


def counted_appends(monkeypatch):
    from evermatter.collection_store.writer import CollectionWriter

    calls = []
    append = CollectionWriter.append_record

    def counted(writer, *args, **kwargs):
        calls.append(kwargs.get("item_key"))
        return append(writer, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "append_record", counted)
    return calls


def test_a_keyed_write_waiting_its_turn_leaves_the_store_thread_free(service, monkeypatch):
    """Defect: a store-routed write that had to wait for its turn behind another write waited on the
    store thread, so a read queued behind it was refused as COLLECTION_STORE_BUSY."""
    from concurrent.futures import ThreadPoolExecutor

    appends = counted_appends(monkeypatch)
    line = service.manager._capture_queue
    ahead = line.enter_line()  # another write already waiting for its turn
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            write = pool.submit(call, service.root, "record_memory", action="append", collection=CID,
                                item={"title": "Waited"}, item_key=LATER, why="waited its turn",
                                idempotency_key="waited-turn")
            _until(lambda: len(line._line) == 2)
            assert titles(service.root, CID) == ["Canonical"]
            line.leave(ahead)
            assert write.result(timeout=20)["outcome"] == "committed"
    finally:
        line.leave(ahead)
    assert appends == [LATER]
    assert titles(service.root, CID) == ["Canonical", "Waited"]


def test_a_keyed_write_waits_out_a_held_boundary_on_the_store_thread_and_commits_once(service, monkeypatch):
    """Routing reads ownership without the boundary, so an unrelated hold does not refuse it. The write
    first meets the hold on the store thread, waits it out there, and commits once after it is released."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import mutation_lock

    appends = counted_appends(monkeypatch)
    holding, release, refusals = threading.Event(), threading.Event(), []
    refused = mutation_lock.VaultMutationCoordinator._refused

    def noted(coordinator, wait_start):
        refusals.append(wait_start)
        return refused(coordinator, wait_start)

    monkeypatch.setattr(mutation_lock.VaultMutationCoordinator, "_refused", noted)

    def hold():
        with service.manager.consistency_guard(service.root, operation="test hold"):
            holding.set()
            assert release.wait(20)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    try:
        assert runtime.route("record_memory", service.root, {"collection": CID, "action": "append"}) is not None
        assert not refusals, "routing met the held boundary"
        # A short guard bound, so the write refuses at the hold and waits; the service stops with the default.
        with monkeypatch.context() as short, ThreadPoolExecutor(1) as pool:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.2)
            write = pool.submit(call, service.root, "record_memory", action="append", collection=CID,
                                item={"title": "Waited"}, item_key=LATER, why="held boundary",
                                idempotency_key="held-boundary")
            _until(lambda: refusals)
            assert not write.done()
            release.set()
            result = write.result(timeout=20)
    finally:
        release.set()
        holder.join(10)
    assert result["outcome"] == "committed"
    assert appends == [LATER]
    assert titles(service.root, CID) == ["Canonical", "Waited"]


def test_a_store_routed_write_refused_at_a_held_boundary_is_journaled_and_counted_once(
        service, monkeypatch, tmp_path):
    """The request thread waits out the boundary's busy and finally refuses; the caller sees one
    MUTATION_BUSY, so the journal gets one row and the counter one count."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    holding, release = threading.Event(), threading.Event()

    def hold():
        with service.manager.consistency_guard(service.root, operation="test hold"):
            holding.set()
            assert release.wait(10)

    holder = threading.Thread(target=hold)
    route = runtime.route_with_proof

    # Both arms of the S1 switch route a write here (``runtime.route`` calls it too).
    def route_then_hold(*args, **keywords):
        routing = route(*args, **keywords)
        if routing.server is not None and not holding.is_set():
            holder.start()
            assert holding.wait(5)
        return routing

    monkeypatch.setattr(runtime, "route_with_proof", route_then_hold)
    busy_before = busy_total()
    try:
        with monkeypatch.context() as short, pytest.raises(OpError) as refused:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.1)
            call(service.root, "record_memory", action="append", collection=CID, item={"title": "Held out"},
                 item_key=LATER, why="held boundary", idempotency_key="held-out")
    finally:
        release.set()
        holder.join(10)

    assert refused.value.code == "MUTATION_BUSY"
    (row,) = journal_rows(tmp_path)
    assert (row["command"], row["outcome"], row["error_code"]) == ("record_memory", "failed", "MUTATION_BUSY")
    assert busy_total() == busy_before + 1


def test_a_store_busy_raised_by_the_work_is_journaled_once(service, monkeypatch, tmp_path):
    """The store thread converts the work's busy for the caller; `invoke` already journaled it, so the queue adds no row."""
    from evermatter.collection_store.writer import CollectionWriter

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))

    def busy(*_args, **_kwargs):
        raise CollectionStoreError("COLLECTION_STORE_BUSY", "the store is busy")

    monkeypatch.setattr(CollectionWriter, "append_record", busy)
    with pytest.raises(OpError) as refused:
        call(service.root, "record_memory", action="append", collection=CID,
             item={"title": "Busy inside"}, item_key=LATER, why="store busy")

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    (row,) = journal_rows(tmp_path)
    assert (row["command"], row["outcome"], row["error_code"]) == ("record_memory", "failed", "COLLECTION_STORE_BUSY")


def test_queue_time_consumes_the_fixed_read_completion_budget(service, monkeypatch):
    """Waiting for acceptance must not reset the caller's completion deadline.

    A read that misses it changed nothing, so it refuses as retryable; the mutation twin above
    keeps the uncertain code."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from evermatter import request_budget

    server = runtime._SERVERS[service.root]
    entered, release, reading, finish = (threading.Event() for _ in range(4))

    def occupy():
        entered.set()
        assert release.wait(5)

    def read():
        reading.set()
        assert finish.wait(5)
        return titles(service.root, CID)

    # The read waits 0.8 s in the queue and then has until 1.6 s, its budget counted from entry; a
    # deadline reset at acceptance would end at 2.4 s or later. The queue timeout, 1.5 s, leaves the
    # store thread 0.7 s to take the read after the release, which a busy runner needs.
    with monkeypatch.context() as queue_timeout, ThreadPoolExecutor(max_workers=1) as executor:
        queue_timeout.setattr(service.manager, "_mutation_timeout_seconds", 1.5)
        occupied = executor.submit(server.call, occupy)
        assert entered.wait(2)
        timer = threading.Timer(0.8, release.set)
        timer.start()
        entry = time.monotonic()
        token = request_budget.set_current(request_budget.RequestBudget(
            seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.6, entry=entry))
        try:
            with pytest.raises(OpError) as refused:
                server.call(read, read_only=True)
            assert reading.is_set()
            assert refused.value.code == "COLLECTION_STORE_BUSY"
            assert refused.value.as_public_dict()["status"] == "retryable"
            assert refused.value.as_public_dict()["committed"] is False
            assert refused.value.details["store_thread"]["alive"] is True
            assert 1.55 <= time.monotonic() - entry < 2.2
        finally:
            request_budget.reset_current(token)
            release.set()
            finish.set()
            timer.join(2)
        occupied.result(timeout=5)
    assert titles(service.root, CID) == ["Canonical"]



def test_a_request_behind_a_starved_tick_at_a_held_boundary_waits_one_slice_not_the_whole_hold(service, monkeypatch):
    """Defect: a starved tick that met a boundary another writer held kept the store thread until the boundary
    timeout, so every save queued behind it waited seconds for work that could not run. The tick runs after the hold."""
    server = runtime._SERVERS[service.root]
    waiting, release, ran = threading.Event(), threading.Event(), threading.Event()
    holding = threading.Event()

    def hold():
        with service.manager.consistency_guard(service.root, operation="test other holder"):
            holding.set()
            release.wait(20)

    def tick(self):
        if self is not server or not holding.is_set() or ran.is_set():
            return runtime.IMPORT_IDLE_SECONDS
        waiting.set()
        with service.manager.mutation_guard(service.root, operation="test tick"):
            ran.set()
        return runtime.IMPORT_IDLE_SECONDS

    monkeypatch.setattr(runtime.StoreServer, "_registry_tick", tick)
    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(5)
        with server._condition:
            # Starved and the most overdue, so it runs at the next turn. Ticks that never ran stay at 0.0,
            # so `monotonic() - 600` loses to them on a host up longer than ten minutes.
            server._ticks["registry"] = min(min(server._ticks.values()), time.monotonic()) - 600
            server._condition.notify_all()
        assert waiting.wait(10), "the tick never reached the boundary"
        started = time.monotonic()
        assert server.call(lambda: "served") == "served"
        assert time.monotonic() - started < 3, "the request waited out the hold"
        assert not ran.is_set()
        release.set()
        _until(ran.is_set)
    finally:
        release.set()
        holder.join(10)


@pytest.mark.parametrize("name", ["import", "derived"])
def test_a_starved_background_tick_takes_its_turn_under_a_steady_request_stream(service, monkeypatch, name):
    """Defect: a tick runs only when the queue is empty, and a stream that never empties it left the import
    and derived-rows ticks waiting for as long as the stream lasted. Each takes one bounded turn once it has
    waited out the starvation bound, as the views tick does."""
    server = runtime._SERVERS[service.root]
    bound = 0.4
    monkeypatch.setattr(runtime, "MAINTENANCE_DEFER_SECONDS", bound)
    _until(lambda: not service.manager._store_handoff)
    turns = []

    def tick():
        turns.append(time.monotonic())
        return 3600.0  # one turn is all this test asks of it

    monkeypatch.setattr(server, f"_{name}_tick", tick)
    stop = threading.Event()

    def stream():
        # Several callers resubmit at once, so the thread finds another request queued after each one.
        while not stop.is_set():
            server.call(lambda: None, read_only=True)

    streams = [threading.Thread(target=stream) for _ in range(3)]
    server._ticks[name] = started = time.monotonic()
    for thread in streams:
        thread.start()
    try:
        deadline = started + 10 * bound
        while not turns and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        stop.set()
        for thread in streams:
            thread.join(10)
    assert turns, f"the {name} tick did not run in {10 * bound:.1f} s of a steady request stream"
    assert turns[0] - started < 6 * bound


@pytest.mark.parametrize("starved", [True, False], ids=["starved-tick-beside-the-holder", "tick-beside-any-reader"])
def test_a_boundary_holder_s_store_reads_are_not_queued_behind_maintenance_waiting_on_its_boundary(
        service, monkeypatch, starved):
    """Maintenance on the store thread stops waiting for the vault boundary once a store read waits on it.

    A views tick takes the boundary for each write. A tick already running when a command took the
    boundary waited there, while the command's own store reads queued behind the tick: each waited
    on the other until the boundary timeout refused the read. A two-second hold became a 45-second
    one on the live service, and the tick a write wakes ran into it on loaded CI runners. A starved
    tick stops waiting only beside the holder's own read; a tick that has not starved, beside any
    read. Either way the tick publishes once the hold ends.
    """
    from evermatter import request_budget

    server = runtime._SERVERS[service.root]
    boundary_wait = service.manager._mutation_timeout_seconds
    if not starved:
        # Neither starvation bound is reached during the test.
        monkeypatch.setattr(runtime, "MAINTENANCE_DEFER_SECONDS", 60.0)
        monkeypatch.setattr(runtime, "VIEWS_POLL_DEFER_SECONDS", 60.0)
    _until(lambda: not service.manager._store_handoff)
    before = int(store_meta(service.root)[schema.META_COMMIT_SEQ])
    at_write, holding, release = threading.Event(), threading.Event(), threading.Event()
    real_write = server._write

    def write(method, *args, **kwargs):
        # The first views write after the append below stops here, just before its boundary wait,
        # until the boundary is held: the tick is in flight when the hold begins.
        if not at_write.is_set() and int(store_meta(service.root)[schema.META_COMMIT_SEQ]) > before:
            at_write.set()
            holding.wait(10)
        return real_write(method, *args, **kwargs)

    def reads():
        refusals = []
        for _ in range(4):
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 2.0, entry=time.monotonic()))
            try:
                server.call(lambda: None, read_only=True)
            except OpError as error:
                refusals.append(error.code)
            finally:
                request_budget.reset_current(token)
        return refusals

    def other_holder():
        with service.manager.consistency_guard(service.root, operation="test other holder"):
            holding.set()
            release.wait(10)

    monkeypatch.setattr(server, "_write", write)
    if starved:
        server._ticks["views"] = time.monotonic() - 60
    call(service.root, "record_memory", action="append", collection=CID, item={"title": "During hold"},
         item_key=LATER, why="wakes the views tick")
    try:
        assert at_write.wait(10), "the views tick never reached its write"
        if starved:
            with service.manager.consistency_guard(service.root, operation="test command hold"):
                holding.set()
                started = time.monotonic()
                refusals = reads()
                elapsed = time.monotonic() - started
        else:
            holder = threading.Thread(target=other_holder)
            holder.start()
            assert holding.wait(5)
            started = time.monotonic()
            refusals = reads()
            elapsed = time.monotonic() - started
            release.set()
            holder.join(10)
    finally:
        holding.set()
        release.set()
    assert refusals == []
    assert elapsed < boundary_wait  # unfixed, the first read waited out its whole budget behind the tick
    page = service.root / manifest_path().replace("_collection.md", "Items/_summary.md")

    def published():
        # A republish moves the old page aside before it links the new one, so a read can find no page.
        try:
            return "2 committed rows" in page.read_text()
        except FileNotFoundError:
            return False

    _until(published)


@contextmanager
def held_handoff(service):
    """The lease manager's store handoff, held open while a store borrower has not yet left: what an idle release does."""
    manager, borrowed, leave = service.manager, threading.Event(), threading.Event()

    def borrow():
        with manager._collection_store_checkout():
            borrowed.set()
            assert leave.wait(10), "the test did not end the handoff"

    borrower = threading.Thread(target=borrow)
    borrower.start()
    assert borrowed.wait(5)
    handoff = threading.Thread(target=manager._release_collection_store, kwargs=dict(
        token=manager._fencing_token, deadline=time.monotonic() + 10, release=False))
    handoff.start()
    try:
        _until(lambda: manager._store_handoff)
        yield leave
    finally:
        leave.set()
        handoff.join(10)
        borrower.join(10)


def test_a_read_arriving_during_a_store_handoff_waits_for_it(service):
    """Defect: every request that arrived while the lease manager drained the store for a handoff,
    which an idle service does about once a minute, was refused as busy."""
    with held_handoff(service) as leave:
        threading.Timer(0.3, leave.set).start()
        assert titles(service.root, CID) == ["Canonical"]


def test_a_read_during_a_store_handoff_that_keeps_the_lease_is_not_held_by_it(service, monkeypatch):
    """An export flush keeps the lease and waits for the store thread, so a read neither waits for it nor is refused."""
    # Short for the read only: the fixture's stop budgets its whole release with this timeout.
    with held_handoff(service), monkeypatch.context() as short:
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
        entry = time.monotonic()
        assert titles(service.root, CID) == ["Canonical"]
        assert time.monotonic() - entry < 1.5


def test_a_write_during_a_store_handoff_that_outlasts_the_mutation_timeout_commits_once(service, monkeypatch):
    """Defect: a write still waiting when the handoff outlasted the mutation timeout reached the
    store, which refused it as COLLECTION_STORE_BUSY before it ran; an idle release does this about
    once a minute."""
    appends = counted_appends(monkeypatch)
    with held_handoff(service) as leave, monkeypatch.context() as short:
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
        threading.Timer(1.5, leave.set).start()
        result = call(service.root, "record_memory", action="append", collection=CID,
                      item={"title": "After handoff"}, item_key=LATER, why="handoff")
    assert result["outcome"] == "committed"
    assert appends == [LATER]
    assert titles(service.root, CID) == ["After handoff", "Canonical"]


def test_a_keyed_store_write_during_warm_up_does_not_park_the_store_thread(service, monkeypatch):
    """Defect: a keyed write routed to a collection store waited out warm-up on the store thread,
    which never parks, so every other write and read of that store stalled behind it."""
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "3")
    monkeypatch.setattr("evermatter.readiness.should_defer", lambda component: component == "semantic_corpus")
    started = time.monotonic()
    with pytest.raises(OpError) as warming:
        call(service.root, "record_memory", action="append", collection=CID, item={"title": "Warm"},
             item_key=LATER, why="during warm-up", idempotency_key="during-warm")
    assert time.monotonic() - started < 1.5
    assert warming.value.code == "MUTATION_WARMING"
    assert warming.value.details["cause"] == "store_thread"
    assert titles(service.root, CID) == ["Canonical"]


def test_a_store_busy_raised_after_the_write_started_reaches_the_caller_once(service, monkeypatch):
    """Only a refusal raised before the write's leaf ran is safe to submit again: an unkeyed write
    submitted again after its leaf ran could write twice."""
    from evermatter.collection_store.writer import CollectionWriter

    leaf_calls = []

    def refused_inside(writer, *args, **kwargs):
        leaf_calls.append(kwargs.get("item_key"))
        raise OpError("COLLECTION_STORE_BUSY", "collection store handoff is in progress")

    monkeypatch.setattr(CollectionWriter, "append_record", refused_inside)
    with pytest.raises(OpError) as busy:
        call(service.root, "record_memory", action="append", collection=CID, item={"title": "Once"},
             item_key=LATER, why="inside the leaf")
    assert busy.value.code == "COLLECTION_STORE_BUSY"
    assert leaf_calls == [LATER]


def test_a_clean_service_stop_hands_the_writer_lease_back_with_the_unmoved_head(service, monkeypatch):
    """Defect: uvicorn re-raises the stop signal after a graceful shutdown, so the exit hook never ran
    and the next process waited out the lease TTL. The lifespan end is the only stop this process sees."""
    from evermatter import server_runtime

    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    root, client = service.root, service.manager.client
    committed = store_meta(root)[schema.META_COMMIT_SEQ]
    activation = server_runtime.LocalRuntimeActivation(root, fallback_seconds=60.0)

    async def serve_then_stop():
        async with activation.lifespan()(SimpleNamespace()):
            assert client.status().holder == service.manager.config.replica_id

    asyncio.run(serve_then_stop())

    meta = store_meta(root)
    published = json.loads(meta[schema.META_PUBLISHED_REPLICA_HEAD])
    handed_back = client.status()
    assert handed_back.holder is None
    assert meta[schema.META_COMMIT_SEQ] == committed
    assert str(published["commit_seq"]) == committed and schema.META_PENDING_REPLICA_PUBLICATION not in meta
    assert handed_back.collection_store_head.commit_seq == int(committed)


def test_a_beginning_service_stop_ends_the_running_copy_and_starts_no_other(service, monkeypatch):
    """Defect: the copy heard only the end of the stop. While another worker held the stop open, the copy went on,
    a new one could start, and the supervisor's kill left it half written in the vault."""
    from evermatter import server_runtime

    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "WATCH_SECONDS", 0.1)
    root, copies = service.root, HeldCopies(monkeypatch)
    collections = replica.replica_path(root).parent
    activation = server_runtime.LocalRuntimeActivation(root, fallback_seconds=60.0)
    stop_workers, seen = activation._stop_background_workers, []

    def a_worker_holds_the_stop_open():
        if not seen:
            _until(lambda: copies.stopped == 1 and copies.held() == 0, seconds=5)
            _until(lambda: not list(collections.glob(f"{replica.WORKSPACE_PREFIX}*/*")), seconds=5)
            assert append(root, CID, "Saved while the service stops")["outcome"] == "committed"
            time.sleep(1.0)
            seen.append((copies.started, copies.held()))
            copies.release()
        return stop_workers()

    monkeypatch.setattr(activation, "_stop_background_workers", a_worker_holds_the_stop_open)

    async def serve_then_stop():
        async with activation.lifespan()(SimpleNamespace()):
            assert append(root, CID, "Saved before the stop")["outcome"] == "committed"
            await asyncio.to_thread(_until, lambda: copies.held() == 1)

    asyncio.run(serve_then_stop())

    assert seen == [(1, 0)]
    meta = store_meta(root)
    published = json.loads(meta[schema.META_PUBLISHED_REPLICA_HEAD])
    assert str(published["commit_seq"]) == meta[schema.META_COMMIT_SEQ], "the orderly end still publishes the last save"
    assert not list(collections.glob(f"{replica.WORKSPACE_PREFIX}*"))


@pytest.mark.parametrize("attempt", ["goes on", "ends inside the swap"])
def test_a_stop_that_begins_inside_a_swap_lets_it_put_the_replica_at_its_name(service, monkeypatch, attempt):
    """Prevents: a stop between the two renames that leaves the vault without its replica until the next start."""
    from evermatter import server_runtime

    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "WATCH_SECONDS", 0.1)
    root, target = service.root, replica.replica_path(service.root)
    _until(lambda: published(root) and target.exists())
    between, stopping = threading.Event(), threading.Event()
    rename = replica._Publisher.rename

    def held_after_the_first_rename(self, file, leaf, **options):
        renamed = rename(self, file, leaf, **options)
        if options.get("capture") and not between.is_set():
            between.set()
            stopping.wait(20)
            if attempt != "goes on":
                raise replica._Retry("another owner holds the identity gate")
        return renamed

    monkeypatch.setattr(replica._Publisher, "rename", held_after_the_first_rename)
    activation = server_runtime.LocalRuntimeActivation(root, fallback_seconds=60.0)
    stop_workers, seen = activation._stop_background_workers, []

    def a_worker_holds_the_stop_open():
        if not seen:
            assert not target.exists()
            stopping.set()
            _until(target.exists, seconds=10)
            seen.append(True)
        return stop_workers()

    monkeypatch.setattr(activation, "_stop_background_workers", a_worker_holds_the_stop_open)

    async def serve_then_stop():
        async with activation.lifespan()(SimpleNamespace()):
            assert append(root, CID, "Saved before the stop")["outcome"] == "committed"
            assert await asyncio.to_thread(between.wait, 20)

    asyncio.run(serve_then_stop())

    assert seen == [True]
    assert published(root)
    assert not list(target.parent.glob(f"{replica.WORKSPACE_PREFIX}*"))


@pytest.mark.parametrize("alias_kind", [
    "symlink", pytest.param("junction", marks=pytest.mark.skipif(
        os.name != "nt", reason="requires native Windows junctions")),
])
def test_projection_admission_accepts_the_served_vault_through_a_root_alias(service, tmp_path, alias_kind):
    """A final-root alias must retain the real store's projection authority."""
    alias = tmp_path / "vault-alias"
    if alias_kind == "junction":
        import subprocess

        subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(service.root)], check=True)
        assert not alias.is_symlink()
    else:
        alias.symlink_to(service.root, target_is_directory=True)
    path = "Knowledge Base/Records/Work/Items/_summary.md"
    with request_scope(OWNER):
        assert egress.release_level_for_path_only(service.root, path) == 6
        assert egress.release_level_for_path_only(alias, path) == 6


@pytest.mark.parametrize("boundary", ["marker", "collections", "knowledge", "unreadable"])
def test_an_unreadable_hint_never_admits_a_canonical_projection_as_an_ordinary_file(service, tmp_path, boundary):
    """The canonical subject stays withheld without its serving writer, regardless of hint accessibility."""
    service.stop()
    root = service.root
    marker = authority.marker_path(root)
    target = marker if boundary in ("marker", "unreadable") else (
        marker.parent if boundary == "collections" else root / "Knowledge Base")
    if boundary == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root can read mode-zero files")
        target.chmod(0)
    else:
        outside = tmp_path / "detached-ownership"
        target.rename(outside)
        target.symlink_to(outside, target_is_directory=outside.is_dir())
    try:
        with request_scope(OWNER):
            assert egress.release_level_for_path_only(root, "Knowledge Base/Records/Work/Items/_summary.md") == egress.DISCLOSURE_MIN
    finally:
        if boundary == "unreadable":
            target.chmod(0o600)
        else:
            target.unlink()
            outside.rename(target)


def test_a_store_whose_reference_state_was_lost_rebuilds_it_on_the_next_tick(service, monkeypatch):
    """Defect: a store whose declarations lost their build state never rebuilds its reference index."""
    root = service.root
    monkeypatch.setattr(capability, "RELEASED", ON)
    call(root, "record_memory", action="create",
         manifest_path=manifest_path().replace("Work", "Sites"), manifest_text=sites_text(), why="create")
    call(root, "record_memory", action="create",
         manifest_path=manifest_path().replace("Work", "Diary"), manifest_text=diary_text(SITE_FIELD),
         why="create")
    call(root, "record_memory", action="append", collection=SITES,
         item={"code": "North-Field", "name": "North field"}, why="row")
    call(root, "record_memory", action="append", collection=DIARY,
         item={"title": "day one", "site": "North-Field"}, why="row")
    service.stop()
    with sqlite3.connect(connection.store_path(root)) as raw:
        raw.execute("DELETE FROM item_reference_state")
        raw.commit()
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        def rebuilt():
            with closing(sqlite3.connect(connection.store_path(root))) as raw:
                count, ready = raw.execute(
                    "SELECT count(*), min(ready) FROM item_reference_state WHERE collection_id=?",
                    (DIARY,)).fetchone()
            return count >= 1 and ready == 1
        _until(rebuilt)
    finally:
        restarted.stop()


def test_the_services_background_activation_build_offers_a_store_collection(service):
    """Recall's map lists the collections its activation index anchors, and the service builds that index on a
    thread of its own, where no request binds the store. A store collection the build cannot see never reaches an
    agent, which then saves a prose note beside the list the user already keeps."""
    assert manifest_path() in _built_on_a_thread_of_its_own(service.root, "")


def _built_on_a_thread_of_its_own(root, stamp):
    """Build the activation index on a thread no request binds, as the service does; the collection anchors after it."""
    from evermatter import working_set_index, working_set_runtime

    def build():
        with suppress(OpError):  # a store that refuses the read fails the build, as the service logs it
            working_set_runtime._warm_index(root, stamp, None)

    thread = threading.Thread(target=build)
    thread.start()
    thread.join(120)
    assert not thread.is_alive()
    return {row.path for row in working_set_index.WorkingSetIndex(root).anchors() if row.kind == "collection"}


def test_a_background_build_whose_store_read_is_refused_keeps_the_store_anchors_and_goes_on(service, monkeypatch):
    """A store with no writer to read beside (opening, released when idle, held by a peer) must neither drop its
    lists from recall nor stop the build: a build that failed instead would leave every new page out as well."""
    from evermatter import working_set_index

    assert manifest_path() in _built_on_a_thread_of_its_own(service.root, "first")

    def refused(*_args, **_kwargs):
        raise connection.busy("the store is held")

    monkeypatch.setattr(runtime.StoreServer, "read_beside", refused)
    assert {manifest_path(), A_PATH} <= _built_on_a_thread_of_its_own(service.root, "second")
    index = working_set_index.WorkingSetIndex(service.root)
    assert index.freshness_stamp() == "second" and index.store_unread()
    # The map keeps the store's list too, so a request thread does not sweep the vault for it while the store refuses.
    published = working_set_index.published_collection_manifests(service.root, index.token()[1], token=index.token())
    assert published is not None and CID in {manifest.collection_id for manifest in published}


def test_a_build_that_could_not_read_the_store_builds_again_once_a_writer_is_admitted(service, monkeypatch):
    """A first build with no writer to read beside has no anchors to keep for the store's lists. Recorded as fresh,
    it would leave them out of recall until the vault next changed."""
    from evermatter import working_set_index, working_set_runtime

    def refused(*_args, **_kwargs):
        raise connection.busy("the store is opening")

    with monkeypatch.context() as opening:
        opening.setattr(runtime.StoreServer, "read_beside", refused)
        assert manifest_path() not in _built_on_a_thread_of_its_own(service.root, "opening")
    index = working_set_index.WorkingSetIndex(service.root)
    assert index.freshness_stamp() == "opening" and index.store_unread()

    working_set_runtime.ensure_index(service.root, freshness_stamp="opening")

    _until(lambda: manifest_path() in {row.path for row in index.anchors() if row.kind == "collection"})
    _until(lambda: not index.store_unread())


def test_a_rolled_back_store_takes_its_lists_out_of_recall(service):
    """A rollback stops the store serving its collections. A build that kept their anchors would offer lists that
    every read then refuses, for as long as the rollback lasts."""
    from evermatter import working_set_index
    from evermatter.collection_store import capability

    assert manifest_path() in _built_on_a_thread_of_its_own(service.root, "served")
    with closing(sqlite3.connect(connection.store_path(service.root))) as raw:
        raw.execute("INSERT OR IGNORE INTO store_meta(key, value) VALUES(?, '1')", (capability.DISABLED_KEY,))
        raw.commit()

    assert manifest_path() not in _built_on_a_thread_of_its_own(service.root, "rolled-back")
    index = working_set_index.WorkingSetIndex(service.root)
    assert not index.store_unread()
    published = working_set_index.published_collection_manifests(service.root, index.token()[1], token=index.token())
    assert published is not None and CID not in {manifest.collection_id for manifest in published}


def test_a_cold_manifest_registry_offers_and_publishes_the_store_collections(service):
    """Recall's map reads its collections from the manifest registry. After a restart the registry is cold, and a
    first read that swept without the store would publish a set without the store's collections for the generation."""
    from evermatter import working_set_index

    working_set_index.reset_collection_manifests_for_tests()
    found = []
    thread = threading.Thread(target=lambda: found.extend(working_set_index.collection_manifests(service.root, 1)))
    thread.start()
    thread.join(60)

    published = working_set_index.published_collection_manifests(service.root, 1)
    assert CID in {manifest.collection_id for manifest in found}
    assert published is not None and CID in {manifest.collection_id for manifest in published}


def _walks_inside_queries(monkeypatch) -> list[Path]:
    """Record each vault walk made inside a Records query from now on.

    The service runs a query on its store thread, beside a graph rebuild and warms that walk on their own.
    """
    querying, walks = threading.local(), []
    real_query, real_walk = record_governance.query_collection, vault.walk_vault_md

    def query(*args, **kwargs):
        querying.active = True
        try:
            return real_query(*args, **kwargs)
        finally:
            querying.active = False

    def walk(root):
        if getattr(querying, "active", False):
            walks.append(root)
        return real_walk(root)

    monkeypatch.setattr(record_governance, "query_collection", query)
    monkeypatch.setattr(vault, "walk_vault_md", walk)
    return walks


def test_a_records_query_answers_from_its_rows_without_walking_the_vault_for_links(service, monkeypatch):
    """While a published link index is coming, a query goes without it; it never walks the vault for one.

    No link index is published here, as on a service whose corpus warm is still running. A walk
    on the query's thread took most of the Records budget on a large vault, for every page and
    aggregate, even one that returns no link field. A link field the query returns is named in
    `unresolved_links`, so a reference left out is never mistaken for an empty field. A filter on
    that field would match no row, so it is refused with a wait instead.
    """
    linked = "77777777-7777-4777-8777-777777777777"
    text = sqlite_text(manifest_text().replace(CID, linked).replace("title: Work", "title: Linked").replace(
        "    count: {type: integer}\n", "    status: {type: string}\n    related: {type: array, items: {type: link}}\n"))
    assert call(service.root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Linked"),
                manifest_text=text, why="rows with links")
    reference = memory_refs.memory_ref(memory_refs.new_id())
    assert call(service.root, "record_memory", action="append", collection=linked,
                item={"title": "Lead", "status": "open", "related": [reference]}, why="row with a link")["outcome"] == "committed"
    # The cache is on and holds no corpus yet; the warm that publishes one runs, held, through every query.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    semantic_contract.reset_corpus_context_cache()
    walks_inside_a_query = _walks_inside_queries(monkeypatch)

    with held_link_index_warm(monkeypatch):
        status = call(service.root, "record_memory", action="query", collection=linked, columns=["status"])
        default = call(service.root, "record_memory", action="query", collection=linked)
        distinct = call(service.root, "record_memory", action="query", collection=linked, aggregate="distinct:status")
        with pytest.raises(OpError) as refused:
            call(service.root, "record_memory", action="query", collection=linked,
                 filters=[{"column": "related", "op": "contains", "value": reference}])

    assert walks_inside_a_query == []
    assert refused.value.code == "LINK_INDEX_WARMING"
    assert refused.value.details["retry_after_ms"] > 0
    assert [row["status"] for row in status["rows"]] == ["open"]
    assert "unresolved_links" not in status
    assert distinct["aggregate"]["distinct"] == ["open"]
    assert "unresolved_links" not in distinct
    assert [row["title"] for row in default["rows"]] == ["Lead"]
    assert "related" not in default["rows"][0]
    assert default["unresolved_links"] == ["related"]


@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n",
))], indirect=True)
def test_a_query_that_projects_links_answers_beside_a_held_store_thread(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    root, server = service.root, runtime._server(service.root)
    reference = memory_refs.memory_ref(memory_refs.new_id())
    assert call(root, "record_memory", action="append", collection=CID, item_key=LATER,
                item={"title": "Linked", "related": [reference]}, why="add a linked row")["outcome"] == "committed"
    occupied, release = threading.Event(), threading.Event()

    def occupy():
        occupied.set()
        assert release.wait(5)

    def live_publication(*_args, **_kwargs):
        raise AssertionError("a query that projects no link cannot borrow a global corpus generation")

    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert occupied.wait(5)
            with monkeypatch.context() as held:
                held.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
                query = dict(action="query", collection=CID)
                with monkeypatch.context() as unlinked:
                    unlinked.setattr(semantic_contract, "borrow_link_snapshot", live_publication)
                    titles = call(root, "record_memory", columns=["title"], **query)
                assert {row["title"] for row in titles["rows"]} == {"Canonical", "Linked"}
                # A link needs live corpus evidence: the read takes the ordinary path on its own snapshot, not the queue.
                linked = call(root, "record_memory", columns=["title", "related"], **query)
                assert {row["title"] for row in linked["rows"]} == {"Canonical", "Linked"}
        finally:
            release.set()
            holder.result(timeout=5)


def test_one_linked_row_among_many_is_served_from_the_snapshot_with_its_links(service):
    """The ordinary snapshot can select one linked row without counting every row twice."""
    from test_query_engine_analytics import seed
    from test_records_reads_last_commit import with_spans

    from evermatter.collection_store import preview

    root = service.root
    linked = memory_refs.new_id()
    text = sqlite_text(manifest_text().replace(CID, linked).replace("title: Work", "title: Linked").replace(
        "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n"))
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Linked"),
         manifest_text=text, why="rows with links")
    page = call(root, "remember", title="Lead source", slug="lead-source", suggestions=False,
                content="# Lead source\n\n- [operating constraint] Leads arrive weekly.\n")["path"]
    reference = call(root, "read_memory", path=page)["ref"]
    assert call(root, "record_memory", action="append", collection=linked, item_key=LATER,
                item={"title": "Lead", "related": [reference]}, why="row with a link")["outcome"] == "committed"

    def seed_empty_links():
        phase = preview.source_metadata_phase(root)
        # The fixture encoder seeds canonical typed rows against the serving writer's actual SQLite transaction.
        with service.manager.mutation_guard(root), phase.source_metadata():
            writer = preview.bound_writer(root)
            seed(writer, ({"title": f"Row {number}", "related": []} for number in range(99_999)), cid=linked)
            return writer.connection.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (linked,)).fetchone()[0]

    server = runtime._server(root)
    with request_scope(OWNER):
        assert server.call(seed_empty_links, wake_maintenance=False) == 100_000

    result, spans = with_spans(lambda: call(root, "record_memory", action="query", collection=linked,
        columns=["title", "related"], filters=[{"column": "title", "op": "eq", "value": "Lead"}], limit=1))
    assert result["total_matched"] == result["returned"] == 1
    assert [(row["title"], row["related"]) for row in result["rows"]] == [("Lead", [reference])]
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 1
    assert "store.read_inside.projected_links" in names
    # The stop copies these rows to the replica, which can outlast the default mutation timeout.
    service.stop(deadline=time.monotonic() + 60)


def test_a_link_filter_after_a_page_write_answers_once_the_warm_its_refusal_started_is_done(service, monkeypatch):
    """A page write leaves the published link index behind the vault, and nothing else may catch it up.

    A link filter refused then starts the warm that does, so the same query answers on its retry,
    without walking the vault. A refusal that started no warm was repeated for good.
    """
    linked = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    text = sqlite_text(manifest_text().replace(CID, linked).replace("title: Work", "title: Current").replace(
        "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n"))
    assert call(service.root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Current"),
                manifest_text=text, why="rows with links")
    page = call(service.root, "remember", title="Lead source", slug="lead-source", suggestions=False,
                content="# Lead source\n\n- [operating constraint] Leads arrive weekly.\n")["path"]
    reference = call(service.root, "read_memory", path=page)["ref"]
    assert call(service.root, "record_memory", action="append", collection=linked,
                item={"title": "Lead", "related": [reference]}, why="row with a link")["outcome"] == "committed"
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_RESOLVER_WARM", raising=False)
    semantic_contract.reset_corpus_context_cache()
    walks_inside_a_query = _walks_inside_queries(monkeypatch)
    by_link = {"action": "query", "collection": linked,
               "filters": [{"column": "related", "op": "contains", "value": reference}]}
    before = None

    def initial_query_answers():
        nonlocal before
        # A reconcile can advance the checkpoint after a completed warm.
        try:
            before = call(service.root, "record_memory", **by_link)
        except OpError as refused:
            assert refused.code == "LINK_INDEX_WARMING"
            assert find.await_recall_resolver_warm()
        return before is not None

    _until(initial_query_answers, seconds=30)

    call(service.root, "remember", title="Later note", slug="later-note", suggestions=False,
         content="# Later note\n\n- [operating constraint] Notes arrive monthly.\n",
         relation_disposition="reviewed_none", relation_review_reason="an unrelated fixture page")

    # The watcher may deliver the write's event late, or miss it until the next reconcile, so the
    # test drives the decline itself: one that finds the corpus behind must start the warm that ends it.
    scheduled = []
    schedule = find.schedule_link_index_warm
    monkeypatch.setattr(find, "schedule_link_index_warm", lambda root: scheduled.append(root) or schedule(root))
    assert semantic_contract.link_corpus_coming(service.root, semantic_contract.CHECKPOINT_DIFFERS)
    assert scheduled == [service.root]
    assert find.await_recall_resolver_warm()
    try:
        answered = call(service.root, "record_memory", **by_link)
    except OpError as refused:
        assert refused.code == "LINK_INDEX_WARMING"
        assert find.await_recall_resolver_warm()
        answered = call(service.root, "record_memory", **by_link)

    assert [row["title"] for row in before["rows"]] == ["Lead"]
    assert [row["title"] for row in answered["rows"]] == ["Lead"]
    assert walks_inside_a_query == []


def test_a_records_query_that_finds_no_link_index_starts_a_warm_that_resolves_the_link(
        service, monkeypatch):
    """A query that finds no published link index answers without it and starts the background
    warm that publishes one, so a query after that warm resolves the link; with no warm, the link
    stays unresolved."""
    linked = "88888888-8888-4888-8888-888888888888"
    text = sqlite_text(manifest_text().replace(CID, linked).replace("title: Work", "title: Warmed").replace(
        "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n"))
    assert call(service.root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Warmed"),
                manifest_text=text, why="rows with links")
    page = call(service.root, "remember", title="Lead source", slug="lead-source", suggestions=False,
                content="# Lead source\n\n- [operating constraint] Leads arrive weekly.\n")["path"]
    reference = call(service.root, "read_memory", path=page)["ref"]
    assert call(service.root, "record_memory", action="append", collection=linked,
                item={"title": "Lead", "related": [reference]}, why="row with a link")["outcome"] == "committed"
    # As on a service whose corpus was never built or was dropped: the cache is on, empty, and may warm.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_RESOLVER_WARM", raising=False)
    semantic_contract.reset_corpus_context_cache()

    cold = call(service.root, "record_memory", action="query", collection=linked)
    assert "related" not in cold["rows"][0]
    assert cold["unresolved_links"] == ["related"]

    replies = []

    def warmed():
        # A background reconcile can move the vault's event checkpoint past the warm's
        # publication. The query that then finds the index behind starts the next warm.
        assert find.await_recall_resolver_warm()
        replies.append(call(service.root, "record_memory", action="query", collection=linked))
        return "unresolved_links" not in replies[-1]

    _until(warmed, 30)
    assert replies[-1]["rows"][0]["related"] == [reference]


def test_a_row_edit_commits_when_the_collection_views_are_written_again_while_it_reads_its_sources(
        original_service, monkeypatch):
    """Defect: a queued Records edit failed COLLECTION_STORE_INPUT_CHANGED, "record dependency basis changed", only
    because earlier queued edits of other rows had committed. Their publication wrote the collection's own pages again
    while this edit read the Source its row cites, and the edit compared those pages as if they were its own."""
    from evermatter import provenance
    from evermatter.collection_store import record_inputs

    service, reference, _original, expected, _source_path = original_service
    root = service.root
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    for title in ("First observation", "Second observation"):
        call(root, "record_memory", action="append", collection=CID, item={"title": title}, body=body,
             why="retain the observation")
    row = next(row for row in call(root, "record_memory", action="query", collection=CID)["rows"]
               if row["title"] == "Second observation")
    acquire, published = record_inputs.acquire, []

    def publish_the_collection_pages_while_acquiring(*args, **kwargs):
        acquire(*args, **kwargs)
        # The collection page and its summary view: pages of the whole collection, never this row's own.
        for page in sorted((root / "Knowledge Base/Records/Work").rglob("_*.md")):
            # Another row's publication installs the same page anew: equal bytes in a new file.
            staged = page.with_name(f".{page.name}.publishing")
            staged.write_bytes(page.read_bytes())
            os.replace(staged, page)
            published.append(page.name)

    monkeypatch.setattr(record_inputs, "acquire", publish_the_collection_pages_while_acquiring)
    receipt = call(root, "record_memory", action="update", collection=CID, item_id=row["id"], changes={"count": 2},
                   why="count the observation")
    assert published
    assert receipt["outcome"] == "committed", receipt
    rows = call(root, "record_memory", action="query", collection=CID)["rows"]
    assert {row["title"]: row.get("count") for row in rows}["Second observation"] == 2


@pytest.mark.parametrize("selector", ["guards", "item_id"])
def test_a_row_edit_whose_collection_another_write_moves_while_it_reads_its_sources(original_service, monkeypatch, selector):
    """Defect: an edit whose caller pinned the row's guards was refused `COLLECTION_STORE_BASIS_MOVED`, a retryable
    refusal, when another write moved the collection while the edit read the Source its row cites. Its replay could
    only fail `STALE_RECORD`, and inline the busy intake queued it instead of refusing it at once. An edit by `item_id`
    binds its guards again on each attempt, so it stays retryable."""
    from evermatter import provenance, runtime_resources
    from evermatter.collection_store import record_inputs

    service, reference, _original, expected, _source_path = original_service
    root = service.root
    monkeypatch.setenv(runtime_resources.SYNC_WORKERS_ENV, "2")
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    call(root, "record_memory", action="append", collection=CID, item={"title": "Observation"}, item_key=ROW, body=body,
         why="retain the observation")
    view = call(root, "record_memory", action="query", collection=CID)
    (row,) = view["rows"]
    if selector == "guards":
        selected = {"item_key": ROW, "expected_container_hash": view["snapshot"],
                    "expected_item_version": row["item_version"]}
    else:
        selected = {"item_id": row["id"]}
    # A held candidate sends the edit through the path that reads its sources off the store thread.
    with pytest.raises(OpError) as invalid:
        call(root, "record_memory", action="update", collection=CID, changes={"count": "invalid"},
             why="count the observation", **selected)
    held = invalid.value.details["held"]["held_id"]
    acquire, entered, release, failures, results = record_inputs.acquire, threading.Event(), threading.Event(), [], []

    def paused_acquire(*args, **kwargs):
        entered.set()
        assert release.wait(20), "test did not release the edit"
        acquire(*args, **kwargs)

    def edit():
        try:
            results.append(call(root, "record_memory", action="update", collection=CID, changes={"count": 2},
                                held=held, why="count the observation", **selected))
        except BaseException as error:  # noqa: BLE001 - report the caller's failure on the test thread
            failures.append(error)

    monkeypatch.setattr(record_inputs, "acquire", paused_acquire)
    caller = threading.Thread(target=edit)
    caller.start()
    try:
        assert entered.wait(10), f"the edit never read its sources: replies={results}; failures={failures}"
        assert call(root, "record_memory", action="append", collection=CID, item={"title": "Independent"},
                    item_key=LATER, why="independent write")["outcome"] == "committed"
    finally:
        release.set()
        caller.join(20)
    assert not caller.is_alive() and not results, results
    (refused,) = failures
    assert isinstance(refused, OpError), repr(refused)
    assert refused.code == ("STALE_RECORD" if selector == "guards" else "COLLECTION_STORE_BASIS_MOVED"), refused
    assert sorted(titles(root, CID)) == ["Independent", "Observation"]


def test_a_write_that_records_source_dependencies_waits_for_a_read_beside_the_store_thread(original_service, monkeypatch):
    """A read beside the store thread borrows the store while it reads; a Source write waits for it to return.

    Release decisions read beside the thread on most turns that touch store pages. A write that records
    Source dependencies refused as busy whenever one was still reading.
    """
    from evermatter import provenance
    from evermatter.collection_store import preview

    service, reference, _original, expected, _source_path = original_service
    root, server = service.root, runtime._server(service.root)
    at_metadata, reading = threading.Event(), threading.Event()
    real_metadata = preview._PreviewPhase.source_metadata

    asked = []

    def observed(self):
        asked.append(threading.current_thread() is not reader)
        at_metadata.set()
        return real_metadata(self)

    def read():
        reading.set()
        assert at_metadata.wait(60), "the write never reached its Source metadata"
        time.sleep(0.3)  # still reading when the write asks for the store

    monkeypatch.setattr(preview._PreviewPhase, "source_metadata", observed)
    reader = threading.Thread(target=lambda: server.read_beside(read, initial=None, progress=False))
    reader.start()
    assert reading.wait(20)
    body = provenance.encode_origin({"inputs": {"original": {"representation": "original",
        "reference": reference, "version": hashlib.sha256(expected).hexdigest(), "size": len(expected)}},
        "assessments": [], "bindings": []}) + "\nRetain the observation.\n"
    try:
        result = call(root, "record_memory", action="append", collection=CID, item={"title": "Acquired"}, body=body,
                      why="retain the acquired observation", response_detail="full")
    finally:
        at_metadata.set()
        reader.join(60)

    assert asked and all(asked), "the write never asked for its Source metadata"
    assert result["outcome"] == "committed"


# --- the walk for file declarations and the chain proofs of a routine create ---------------------------------------

STARTS_FROM_A_ROW = {"action": "append", "collection": "Walks", "item": {"title": "Ridge path"}, "why": "row",
                     "new_collection": {"natural_key": ["title"]}, "response_detail": "full"}


def _create_from_a_row(root):
    return call(root, "record_memory", **STARTS_FROM_A_ROW)


def _create_a_plan(root):
    text = sqlite_text(manifest_text("planning").replace(CID, WEEKLY).replace("title: Work", "title: Release"))
    return call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
                manifest_text=text, why="summary", response_detail="full")


ROUTINE_CREATES = {"records": create_daily, "plans": _create_a_plan, "first row": _create_from_a_row}


def file_walks(monkeypatch, root):
    """Each walk of the managed folder: whether the store thread ran it, and whether it ran under the boundary."""
    walks, walk = [], artifact_census.vault_listing

    def counted(*args, **kwargs):
        walks.append((runtime.on_store_thread(root), mutation_lock.current_thread_holds_boundary()))
        return walk(*args, **kwargs)

    monkeypatch.setattr(artifact_census, "vault_listing", counted)
    return walks


def chain_proofs(monkeypatch):
    """The head that each proof under the vault boundary starts from; 0 is a walk of the whole chain."""
    bases, prove = [], chain.verify_store_chain_range

    def counted(conn, base_seq, base_head, **options):
        if mutation_lock.current_thread_holds_boundary():
            bases.append(base_seq)
        return prove(conn, base_seq, base_head, **options)

    monkeypatch.setattr(chain, "verify_store_chain_range", counted)
    return bases


@pytest.mark.parametrize("kind", ROUTINE_CREATES)
def test_a_routine_create_walks_the_vault_once_and_before_its_turn(service, monkeypatch, kind):
    """Defect: a create walked the managed folder five times and proved the whole chain six times on the store
    thread, so every other save waited for as long as those walks took."""
    walks, bases = file_walks(monkeypatch, service.root), chain_proofs(monkeypatch)

    created = ROUTINE_CREATES[kind](service.root)

    assert operational(created)["status"] == "committed"
    assert authority.PENDING_CREATE not in store_meta(service.root)
    assert walks == [(False, False)]
    assert bases.count(0) == 1 and len(bases) > 1


def test_a_row_save_into_an_existing_collection_does_not_walk(service, monkeypatch):
    walks = file_walks(monkeypatch, service.root)
    assert append(service.root, CID, "Second")["outcome"] == "committed"
    assert walks == []


def test_a_create_without_a_handed_listing_walks_as_before(service, monkeypatch):
    """The store thread must not take a missing listing for an empty vault."""
    monkeypatch.setattr(runtime, "create_look_up", lambda *args: None)
    walks = file_walks(monkeypatch, service.root)
    assert operational(create_daily(service.root))["status"] == "committed"
    assert (True, True) in walks and (False, False) not in walks


def test_another_save_commits_while_a_create_walks(service, monkeypatch):
    """Defect: the walk held the store thread and the vault boundary, so this save waited for it."""
    root, walk = service.root, artifact_census.vault_listing
    walking, go_on = threading.Event(), threading.Event()

    def stopped(*args, **kwargs):
        walking.set()
        assert go_on.wait(60)
        return walk(*args, **kwargs)

    monkeypatch.setattr(artifact_census, "vault_listing", stopped)
    with ThreadPoolExecutor(2) as pool:
        creating = pool.submit(create_daily, root)
        try:
            assert walking.wait(30)
            saved = pool.submit(append, root, CID, "During the walk").result(20)
            assert saved["outcome"] == "committed" and not creating.done()
            assert DAILY not in _collections(root)
        finally:
            go_on.set()
        assert operational(creating.result(60))["status"] == "committed"
    assert DAILY in routed(root)


def _collections(root):
    with closing(sqlite3.connect(f"{connection.store_path(root).as_uri()}?mode=ro", uri=True)) as reader:
        return {row[0] for row in reader.execute("SELECT collection_id FROM collections")}


OVERLAP_PATH = manifest_path().replace("Work", "Overlap")
DAILY_SOURCE = f"{DAILY_PATH.rpartition('/')[0]}/Items"
#: A file collection whose items lie where the new store collection would keep its own.
OVERLAP_TEXT = (manifest_text().replace(CID, "88888888-8888-4888-8888-888888888888")
                .replace("title: Work", "title: Overlap").replace("source: Items", f"source: {DAILY_SOURCE}"))


def _another_program_writes(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def after_the_listing(monkeypatch, root, step):
    """Run `step` once the sending thread has its listing, before the create gets its turn."""
    follow, done = artifact_census.follow_files, []

    def followed(*args, **kwargs):
        files = follow(*args, **kwargs)
        if not done:
            done.append(True)
            assert not runtime.on_store_thread(root) and not mutation_lock.current_thread_holds_boundary()
            # A fresh context: the step is another client's, not a part of this request.
            contextvars.Context().run(step)
        return files

    monkeypatch.setattr(artifact_census, "follow_files", followed)
    return done


@pytest.mark.parametrize("text", [OVERLAP_TEXT, "---\ntitle: [\n---\n"], ids=["overlapping", "unreadable"])
def test_a_declaration_that_the_create_must_not_pass_refuses_it(service, text):
    _another_program_writes(service.root, OVERLAP_PATH, text)
    refused(lambda: create_daily(service.root), "COLLECTION_STORE_MARKER_CONFLICT")
    assert DAILY not in _collections(service.root)


def test_a_file_collection_that_a_save_adds_after_the_listing_refuses_the_create(service, monkeypatch):
    """The listing is older than that save, and the save names its declaration to it."""
    root = service.root

    def add():
        call(root, "manage_memory_file", operation="create", path=OVERLAP_PATH, content=OVERLAP_TEXT)
        assert (root / OVERLAP_PATH).is_file()

    done = after_the_listing(monkeypatch, root, add)
    refused(lambda: create_daily(root), "COLLECTION_STORE_MARKER_CONFLICT")
    assert done and DAILY not in _collections(root)


@pytest.mark.parametrize("change", ["a listed manifest is rewritten", "its own manifest", "in its own source",
                                    "another letter case of its folder"])
def test_what_another_program_declares_after_the_listing_refuses_the_create(service, monkeypatch, change):
    """A listed manifest is read again at the turn, and the create's own paths are looked at on the disk."""
    root = service.root
    path = {"a listed manifest is rewritten": OVERLAP_PATH, "its own manifest": DAILY_PATH,
            "in its own source": f"{DAILY_SOURCE}/_collection.md",
            "another letter case of its folder": DAILY_PATH.replace("Daily", "daily")}[change]
    if path == OVERLAP_PATH:
        _another_program_writes(root, path, OVERLAP_TEXT.replace(DAILY_SOURCE, "Items"))
    text = OVERLAP_TEXT if path == OVERLAP_PATH else OVERLAP_TEXT.replace(DAILY_SOURCE, "Items")
    after_the_listing(monkeypatch, root, lambda: _another_program_writes(root, path, text))
    refused(lambda: create_daily(root), "COLLECTION_STORE_MARKER_CONFLICT")
    assert DAILY not in _collections(root)


def _save_in_another_process(channel, database, root):
    """What a command-line save does: a process of its own, with its own manager, under the same vault boundary."""
    try:
        with coordinator(database):
            call(root, "manage_memory_file", operation="create", path=OVERLAP_PATH, content=OVERLAP_TEXT)
        channel.send(os.getpid())
    except BaseException as error:  # noqa: BLE001 - reported to the parent assertion
        channel.send(f"{type(error).__name__}: {error}")
    finally:
        channel.close()
        os._exit(0)  # the service keeps the lease that both use


def test_a_file_collection_that_another_process_adds_after_the_listing_refuses_the_create(
        service, monkeypatch, tmp_path):
    """Defect: only the saves of this process name their files to the listing, so the create took the place of a
    file collection that a command-line save had just made."""
    root, spawn = service.root, multiprocessing.get_context("spawn")

    def add():
        receiver, sender = spawn.Pipe(duplex=False)
        process = spawn.Process(target=_save_in_another_process, args=(sender, tmp_path / "coordinator.sqlite", root))
        process.start()
        sender.close()
        assert receiver.poll(90), "the other process did not finish"
        assert receiver.recv() == process.pid != os.getpid()
        process.join(30)
        assert (root / OVERLAP_PATH).is_file()

    done = after_the_listing(monkeypatch, root, add)
    refused(lambda: create_daily(root), "COLLECTION_STORE_MARKER_CONFLICT")
    assert done and DAILY not in _collections(root)


@pytest.mark.parametrize("change", ["advanced elsewhere", "unreadable"])
def test_a_listing_counts_only_while_this_process_moved_the_generation_alone(service, change):
    root, manager = service.root, service.manager
    counter = writer_lease._commit_generation_path(manager.config.state_dir, root)
    with request_side.before_sending():
        files = artifact_census.follow_files(root, collections.MANIFEST_FILENAME)
        request_side.keep_sent(collections._declarations_key(root), files)
        with manager.mutation_guard(root):
            assert collections.handed_declarations(root) is files
        assert collections.handed_declarations(root) is files  # this process ended that write, and counted it
        counter.write_text(str(int(counter.read_text()) + 1) if change == "advanced elsewhere" else "torn")
        assert collections.handed_declarations(root) is None
        with manager.mutation_guard(root):
            pass
        assert collections.handed_declarations(root) is None


@pytest.mark.parametrize("claimed", [False, True], ids=["empty", "source of a file collection"])
def test_a_folder_that_another_program_makes_on_the_new_paths_makes_the_check_walk(service, monkeypatch, claimed):
    """A file collection elsewhere may own that folder. The walk decides: the folder alone refuses nothing."""
    root = service.root

    def make():
        (root / DAILY_SOURCE).mkdir(parents=True)
        if claimed:
            _another_program_writes(root, OVERLAP_PATH, OVERLAP_TEXT)

    after_the_listing(monkeypatch, root, make)
    walks = file_walks(monkeypatch, root)
    if claimed:
        refused(lambda: create_daily(root), "COLLECTION_STORE_MARKER_CONFLICT")
        assert DAILY not in _collections(root)
    else:
        assert operational(create_daily(root))["status"] == "committed"
        assert DAILY in routed(root)
    assert walks[0] == (False, False) and (True, True) in walks


@pytest.mark.parametrize("folder", ["linked", "in another letter case"])
def test_an_odd_folder_on_the_new_paths_gets_the_answer_of_a_walk(service, monkeypatch, folder):
    """Such a folder is not in the listing under the name that the create gives it. That alone refuses nothing."""
    root, health = service.root, "Knowledge Base/Records/Health"
    if folder == "linked":
        (root / "Knowledge Base/Elsewhere").mkdir()
        (root / health).symlink_to(root / "Knowledge Base/Elsewhere", target_is_directory=True)
    else:
        (root / health.replace("Health", "health")).mkdir()
    answers = []
    for look_up in (runtime.create_look_up, lambda *args: None):  # without a listing each check walks
        monkeypatch.setattr(runtime, "create_look_up", look_up)
        with pytest.raises((OpError, CollectionStoreError, collections.CollectionError)) as error:
            call(root, "record_memory", action="create", manifest_path=f"{health}/Daily/_collection.md",
                 manifest_text=DAILY_TEXT, why="summary", response_detail="full")
        answers.append(re.sub(r"[0-9a-f-]{36}", "", str(error.value)))
    assert answers[0] == answers[1]


@pytest.mark.parametrize("made_by", ["the view of a collection", "a page save"])
def test_a_folder_that_a_save_makes_on_the_new_paths_does_not_refuse_the_create(service, monkeypatch, made_by):
    root, folder = service.root, "Knowledge Base/Records/Health"

    def save():
        if made_by == "a page save":
            call(root, "manage_memory_file", operation="create", path=f"{folder}/plain.md", content="# Plain\n")
        else:
            weekly = sqlite_text(manifest_text().replace(CID, WEEKLY).replace("title: Work", "title: Weekly"))
            call(root, "record_memory", action="create", manifest_path=f"{folder}/Weekly/_collection.md",
                 manifest_text=weekly, why="summary")
        _until(lambda: (root / folder).is_dir(), seconds=30)

    done = after_the_listing(monkeypatch, root, save)
    walks = file_walks(monkeypatch, root)
    created = call(root, "record_memory", action="create", manifest_path=f"{folder}/Daily/_collection.md",
                   manifest_text=DAILY_TEXT, why="summary", response_detail="full")
    assert done and operational(created)["status"] == "committed" and DAILY in routed(root)
    # The marker names the stored collection whose view made the folder, so that folder needs no walk.
    assert ((True, True) in walks) is (made_by == "a page save")


@pytest.fixture
def walking_create(service, monkeypatch):
    """A create of Daily that stays in its walk until `go_on()`, which returns its answer."""
    root, walk = service.root, artifact_census.vault_listing
    walking, released = threading.Event(), threading.Event()

    def stopped(*args, **kwargs):
        if not walking.is_set():  # the create's own walk; the look-up of a row's title may walk too
            walking.set()
            assert released.wait(60)
        return walk(*args, **kwargs)

    def go_on():
        assert not creating.done()
        released.set()
        return creating.result(60)

    monkeypatch.setattr(artifact_census, "vault_listing", stopped)
    write_intake.start(root)
    with ThreadPoolExecutor(1) as pool:
        creating = pool.submit(create_daily, root)
        try:
            assert walking.wait(30)
            yield SimpleNamespace(root=root, go_on=go_on)
        finally:
            released.set()
            write_intake.stop(root)


@pytest.mark.parametrize("selector", ["Daily", DAILY_PATH, f"./{DAILY_PATH}"], ids=["title", "path", "dotted path"])
@pytest.mark.parametrize("answers", ["within a budget", "with an intake", "neither"])
def test_rows_that_arrive_during_the_walk_of_their_create_answer_busy(walking_create, monkeypatch, answers, selector):
    """Defect: nothing listed the create as in flight while it walked, so an agent that sent a create and its first
    rows together heard for the rows that no such collection exists. A row that queued instead ran before the
    create, which then queued behind it, and failed."""
    root = walking_create.root
    if answers == "within a budget":
        monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    row = {"action": "append", "collection": selector, "item": {"title": "First row"}, "why": "row",
           **({"idempotency_key": "first-row"} if answers == "with an intake" else {})}

    with pytest.raises(OpError) as busy:
        call(root, "record_memory", **row)
    assert busy.value.code == "COLLECTION_STORE_BUSY"
    if answers == "with an intake":
        kept = write_intake.read(root, ref=busy.value.kept["ref"])["queued_write"]
        assert kept["state"] not in {"applied", "queued"}, "the input is kept, and nothing runs it"
    assert operational(walking_create.go_on())["status"] == "committed"

    assert call(root, "record_memory", **row)["outcome"] == "committed"
    rows = call(root, "record_memory", action="query", collection="Daily", columns=["title"])["rows"]
    assert [found["title"] for found in rows] == ["First row"]


@pytest.mark.parametrize("collection,code", [("Nothing", "INVALID_COLLECTION_PATH"), (manifest_path(), None)],
                         ids=["unknown", "stored"])
def test_a_create_that_walks_changes_no_answer_about_another_collection(walking_create, collection, code):
    row = {"action": "append", "collection": collection, "item": {"title": "Elsewhere"}, "why": "row"}
    if code is None:
        assert call(walking_create.root, "record_memory", **row)["outcome"] == "committed"
    else:
        refused(lambda: call(walking_create.root, "record_memory", **row), code)
    walking_create.go_on()


@pytest.mark.parametrize("selector", ["title", "path"])
def test_a_row_for_a_stored_collection_ignores_a_save_that_would_create_its_name(service, monkeypatch, selector):
    """A row save that may start a collection walks too, also where the collection is there already."""
    root = service.root
    create_daily(root)
    _until_routed(root, seconds=30)
    monkeypatch.setattr(save_answer, "awaits_create", lambda name, *, queued=True: True)
    names = "Daily" if selector == "title" else DAILY_PATH
    judge = commands._unknown_collection_title_refusal("records")
    row = {"action": "append", "collection": names, "item": {"title": "Not held up"}, "why": "row"}
    assert judge(root, row, SimpleNamespace(remaining=lambda: 5.0)) is None
    assert call(root, "record_memory", **row)["outcome"] == "committed"


def test_a_row_queues_behind_the_queued_create_of_its_collection(service, monkeypatch):
    """Defect: while the queue applied a create, its walk made each row for that collection a busy refusal, though
    the row can wait in the queue behind it."""
    root, walk = service.root, artifact_census.vault_listing
    create = admission.create_new
    walking, released = threading.Event(), threading.Event()

    def busy_for_the_caller(*args, **kwargs):
        if write_intake._REPLAY.get() is None:
            raise OpError("COLLECTION_STORE_BUSY", "the store is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        return create(*args, **kwargs)

    def stopped(*args, **kwargs):
        if write_intake._REPLAY.get() is not None and not walking.is_set():
            walking.set()
            assert released.wait(60)
        return walk(*args, **kwargs)

    def state(ref):
        return write_intake.read(root, ref=ref)["queued_write"]["state"]

    monkeypatch.setattr(admission, "create_new", busy_for_the_caller)
    monkeypatch.setattr(artifact_census, "vault_listing", stopped)
    write_intake.start(root)
    try:
        made = create_daily(root)["queued_write"]["ref"]
        assert walking.wait(30)
        row = call(root, "record_memory", action="append", collection="Daily", item={"title": "First row"}, why="row",
                   idempotency_key="first-row")["queued_write"]["ref"]
        released.set()
        _until(lambda: state(row) in {"applied", "failed"}, seconds=60)
        assert (state(made), state(row)) == ("applied", "applied")
    finally:
        released.set()
        write_intake.stop(root)


def test_the_store_thread_checks_the_files_when_it_finishes_a_create(service, monkeypatch, quick_retry):
    """It has no request that could hand it a listing, so it walks, and finds what came after the create."""
    root, late = service.root, [True]
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)
    assert operational(create_daily(root))["status"] == "committed"
    assert DAILY not in routed(root)
    _another_program_writes(root, OVERLAP_PATH, OVERLAP_TEXT)
    walks = file_walks(monkeypatch, root)
    late[0] = waiting[0] = False

    _until(lambda: (True, True) in walks, seconds=30)
    _until(lambda: runtime._SERVERS[root].runtime.create_failure is not None, seconds=30)
    assert runtime._SERVERS[root].runtime.create_failure[0] == "COLLECTION_STORE_MARKER_CONFLICT"
    assert DAILY not in routed(root) and authority.PENDING_CREATE in store_meta(root)

    (root / OVERLAP_PATH).unlink()
    _until_routed(root, seconds=30)


def test_a_queued_create_reads_the_files_again_when_it_is_applied(service, monkeypatch):
    """The caller's listing ends with the caller's request. The worker that applies the save makes its own, so a
    file collection that came in between refuses the create."""
    root, create = service.root, admission.create_new

    def by_the_worker():
        return write_intake._REPLAY.get() is not None

    def busy_for_the_caller(*args, **kwargs):
        if not by_the_worker():
            raise OpError("COLLECTION_STORE_BUSY", "the store is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        return create(*args, **kwargs)

    monkeypatch.setattr(admission, "create_new", busy_for_the_caller)
    followers, follow = [], artifact_census.follow_files
    monkeypatch.setattr(artifact_census, "follow_files",
                        lambda *args: followers.append(by_the_worker()) or follow(*args))
    walks = file_walks(monkeypatch, root)
    write_intake.start(root)
    try:
        ref = create_daily(root)["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] in {"applied", "failed"}, seconds=30)
        assert write_intake.read(root, ref=ref)["queued_write"]["state"] == "applied"
    finally:
        write_intake.stop(root)
    assert followers[0] is False and followers[-1] is True
    assert [walk for walk in walks if any(walk)] == []
    _until_routed(root, seconds=30)


def test_a_listing_ends_with_its_request_and_a_lost_note_withdraws_it(service, monkeypatch):
    root = service.root
    files = artifact_census.follow_files(root, collections.MANIFEST_FILENAME)
    assert A_PATH in files.files_named(collections.MANIFEST_FILENAME)
    artifact_census.note_created(root, [root / OVERLAP_PATH, root / "Knowledge Base/Notes/page.md"])
    assert OVERLAP_PATH in files.files_named(collections.MANIFEST_FILENAME)
    assert not any(path.endswith("page.md") for path in files.files_named(collections.MANIFEST_FILENAME))

    key = collections._declarations_key(root)
    with request_side.before_sending():
        request_side.keep_sent(key, files)
        assert collections.handed_declarations(root) is files
        with monkeypatch.context() as broken:
            broken.setattr(artifact_census, "_relatives", lambda *args: 1 / 0)
            artifact_census.note_created(root, [root / DAILY_PATH])
        assert collections.handed_declarations(root) is None
    assert collections.handed_declarations(root) is None

    held = weakref.ref(files)
    del files
    gc.collect()
    assert held() is None


def test_a_hold_proves_the_chain_once_and_trusts_only_its_own_head(service, monkeypatch):
    with closing(connection._open_read_only(connection.store_path(service.root), 1000)[0]) as reader, \
            service.manager.consistency_guard(service.root, operation="test"):
        head, bases = chain.recorded_head(reader), chain_proofs(monkeypatch)
        assert chain.verify_held_chain(reader) == chain.verify_held_chain(reader) == head
        assert bases == [0, 0]  # outside a hold each proof is whole
        with chain.proved_once():
            assert chain.verify_held_chain(reader) == chain.verify_held_chain(reader) == head
            with chain.proved_once():
                chain.verify_held_chain(reader)
            chain.verify_held_chain(reader)
        with chain.proved_once():
            chain.verify_held_chain(reader)
        assert bases == [0, 0, 0, head[0], 0, head[0], 0]
