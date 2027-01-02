"""Tamper-evident governance receipt chain coverage."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import (
    audit,
    delete_directory,
    delete_file,
    embeddings,
    epistemic_graph,
    foreground_priority,
    index_paths,
    index_sync,
    lexstore,
    memory_refs,
    readiness,
    recover_from_trash,
    request_budget,
    reserved_paths,
    server_runtime,
    state_paths,
    writer_lease,
)
from evermatter import reconcile as reconcile_module
from evermatter.governance import egress, receipts, store
from evermatter.governance.principal import library_scope

#: How long a deadlock valve waits before declaring a thread stuck.
#:
#: Not a latency assertion -- the operations it guards should take no measurable
#: time. It is far above any legitimate slowness so that reaching it still means
#: something is genuinely stuck, rather than that a CI runner was busy.
_STUCK_SECONDS = 45.0

_PRIOR = "a" * 64
_TARGET = "b" * 64
_MEMORY_REF = "exomem://memory/12345678-1234-1234-1234-123456789abc"
_OPERATION_ID = "d" * 64
_BOUNDARY_ID = "e" * 32
_RETRY_ID = "f" * 32
_CRASH_ID = "1" * 32

_LIFECYCLE_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
_LIFECYCLE_RULE = "01ARZ3NDEKTSV4RRFFQ69G5FB0"

_IDEMPOTENCY_SQLITE_MEMBER = re.compile(
    r"idempotency-[0-9a-f]{20}\.sqlite(?:-(?:wal|shm|journal))?\Z"
)


@pytest.fixture(autouse=True)
def receipt_state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "machine-state"
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(root))
    return root


def _lifecycle_payload() -> dict[str, object]:
    return {
        "manifest_digest": "a" * 64,
        "affected_refs": [_MEMORY_REF],
        "content_hashes": ["b" * 64],
        "exact_state_digest": "c" * 64,
        "causation_id": _OPERATION_ID,
    }


def _low_level_sidecar_path(vault: Path, component: str) -> Path:
    if component in {"lexical", "semantic_units"}:
        return lexstore.lexical_path(vault)
    if component == "refs":
        return memory_refs.sidecar_path(vault)
    if component == "graph":
        return epistemic_graph.sidecar_path(vault)
    if component == "embeddings":
        return index_paths.sidecar_path(vault)
    if component == "clip":
        return index_paths.clip_sidecar_path(vault)
    raise AssertionError(f"unknown low-level sidecar component: {component}")


def _write_restricting_policy(vault: Path, pattern: str) -> None:
    governance = vault / "Knowledge Base" / "_Governance"
    scope = governance / "scopes" / "lifecycle.yaml"
    rule = governance / "rules" / "lifecycle.yaml"
    scope.parent.mkdir(parents=True, exist_ok=True)
    rule.parent.mkdir(parents=True, exist_ok=True)
    scope.write_text(
        f'governance_version: 1\nid: {_LIFECYCLE_SCOPE}\npaths: ["{pattern}"]\n',
        encoding="utf-8",
    )
    rule.write_text(
        f"governance_version: 1\nid: {_LIFECYCLE_RULE}\n"
        f"scope_ids: [\"{_LIFECYCLE_SCOPE}\"]\naudience: external\nceiling: 4\n",
        encoding="utf-8",
    )
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()


def _receipt_records(vault: Path) -> list[dict[str, object]]:
    root = vault / "Knowledge Base" / "_Governance" / "events"
    return [
        json.loads(line)
        for path in sorted(root.rglob("*.jsonl")) if path.is_file()
        for line in path.read_text(encoding="utf-8").splitlines()
    ] if root.exists() else []


def test_a_candidate_lookup_does_not_emit_a_nested_disclosure_receipt(vault: Path) -> None:
    """Only the outer command's selected text was released and belongs in the event stream."""
    from evermatter.collection_store.preview import canonical_read

    @canonical_read(receipt_boundary="candidate_lookup")
    def candidate(root):
        egress.record_direct_text_release("Candidate text", stable_ref=_MEMORY_REF, representation="page_body")

    with library_scope(), egress.disclosure_boundary(vault, "read_memory") as collector:
        with egress.decide_without_receipt(vault):
            candidate(vault)
        egress.record_direct_text_release("Selected text", stable_ref=_MEMORY_REF, representation="page_body")
        egress.emit_boundary_receipt(collector)

    records = [entry for entry in _receipt_records(vault) if entry["event_type"] == "disclosure"]
    assert [outcome["command"] for entry in records for outcome in entry["outcomes"]] == ["read_memory"]


def _recursive_snapshot(
    *roots: Path,
    private_coordination_root_indexes: frozenset[int] = frozenset(),
) -> dict[tuple[int, str], tuple[str, bytes | None]]:
    snapshot: dict[tuple[int, str], tuple[str, bytes | None]] = {}
    for index, root in enumerate(roots):
        if not root.exists():
            snapshot[(index, ".")] = ("missing", None)
            continue
        snapshot[(index, ".")] = ("directory", None)
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root).as_posix()
            if index in private_coordination_root_indexes:
                if (
                    relative.startswith("idempotency-owners/")
                    and relative.endswith(".lock")
                ):
                    continue
                name = relative.rsplit("/", 1)[-1]
                if _IDEMPOTENCY_SQLITE_MEMBER.fullmatch(name):
                    if not name.endswith(".sqlite"):
                        continue
                    connection = sqlite3.connect(
                        f"{path.as_uri()}?mode=ro",
                        uri=True,
                    )
                    try:
                        logical = ("\n".join(connection.iterdump()) + "\n").encode()
                    finally:
                        connection.close()
                    snapshot[(index, relative)] = ("sqlite", logical)
                    continue
            snapshot[(index, relative)] = (
                ("directory", None) if path.is_dir() else ("file", path.read_bytes())
            )
    return snapshot


def _semantic_snapshot(
    *roots: Path,
    private_coordination_roots: tuple[Path, ...] = (),
) -> dict[tuple[int, str], tuple[str, bytes | None]]:
    """Snapshot evidence/data, excluding non-semantic coordination files."""
    private_roots = {
        Path(root).resolve(strict=False) for root in private_coordination_roots
    }
    private_indexes = frozenset(
        index
        for index, root in enumerate(roots)
        if Path(root).resolve(strict=False) in private_roots
    )
    snapshot = _recursive_snapshot(
        *roots,
        private_coordination_root_indexes=private_indexes,
    )
    return {
        key: value
        for key, value in snapshot.items()
        if not (
            (
                key[1].endswith(".sqlite-shm")
                or (key[1].endswith(".sqlite-wal") and value == ("file", b""))
            )
            and reserved_paths.classify_logical(key[1]).disposition
            is reserved_paths.PathDisposition.RESERVED
        )
    }


def test_semantic_snapshot_ignores_idempotency_wal_checkpoint_layout(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    database = state_root / "idempotency-0123456789abcdef0123.sqlite"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("CREATE TABLE mutations (key TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO mutations VALUES ('same-logical-row')")
        connection.commit()
        before = _semantic_snapshot(
            state_root,
            private_coordination_roots=(state_root,),
        )

        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()

    assert _semantic_snapshot(
        state_root,
        private_coordination_roots=(state_root,),
    ) == before


def test_semantic_snapshot_keeps_idempotency_shaped_vault_files_byte_exact(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    state_root = tmp_path / "state"
    vault.mkdir()
    state_root.mkdir()
    database = vault / "idempotency-0123456789abcdef0123.sqlite"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("CREATE TABLE user_data (key TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO user_data VALUES ('same-logical-row')")
        connection.commit()
        before = _semantic_snapshot(
            vault,
            state_root,
            private_coordination_roots=(state_root,),
        )

        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()

    assert _semantic_snapshot(
        vault,
        state_root,
        private_coordination_roots=(state_root,),
    ) != before


def test_append_canonical_record_and_verify_chain(vault: Path) -> None:
    record = receipts.append_event(
        vault,
        event_type="disclosure",
        payload={"outcomes": [{"ref": "Notes/one", "size": 1}]},
        timestamp="2026-07-26T12:00:00Z",
    )

    assert record["seq"] == 1
    assert record["prev"] == "0" * 64
    assert receipts.verify_chain(vault)["valid"] is True


def test_receipt_readers_join_legacy_month_and_numbered_part(vault: Path) -> None:
    for second in ("00", "01"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []},
            timestamp=f"2000-01-01T00:00:{second}Z",
        )
    month = next(receipts._events_root(vault).glob("*/2000-01.jsonl"))
    first, second = month.read_bytes().splitlines(keepends=True)
    month.write_bytes(first)
    part = month.with_name("2000-01.0000000000000000002.jsonl")
    part.write_bytes(second)

    assert [entry["seq"] for entry in receipts.event_records(vault)] == [1, 2]
    assert receipts.verify_chain(vault)["valid"] is True
    assert receipts._read_tail_record(month.parent)["seq"] == 2
    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:02Z",
    )
    assert month.read_bytes() == first
    assert part.read_bytes().startswith(second)
    assert receipts.verify_chain(vault)["valid"] is True


def test_receipt_append_bounds_parts_and_retries_an_empty_new_part(vault: Path, monkeypatch) -> None:
    def append(second):
        return receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []},
            timestamp=f"2000-01-01T00:00:{second:02d}Z",
        )

    append(0)
    with reserved_paths._identity_coordination_scope(vault) as before:
        pass
    month = next(receipts._events_root(vault).glob("*/2000-01.jsonl"))
    original = month.read_bytes()
    monkeypatch.setattr(receipts, "_RECEIPT_PART_BYTES", len(original) + 1, raising=False)
    assert append(1)["seq"] == 2
    with reserved_paths._identity_coordination_scope(vault) as after:
        assert after != before
    part = month.with_name("2000-01.0000000000000000002.jsonl")
    assert len(part.read_bytes()) <= len(original) + 1
    assert month.read_bytes() == original

    interrupted = month.with_name("2000-01.0000000000000000003.jsonl")
    interrupted.touch()
    assert append(2)["seq"] == 3
    with reserved_paths._identity_coordination_scope(vault) as recovered:
        assert recovered == after
    assert interrupted.stat().st_size > 0
    assert receipts.verify_chain(vault)["valid"] is True


def test_an_unregistered_new_receipt_part_invalidates_the_warm_catalogue(vault, monkeypatch):
    reserved_paths._baseline_identity_catalogue(vault)
    publish = reserved_paths._publish_owner_identity_delta

    def fail_part(root, owner, *, put, remove):
        if any(name.endswith(".jsonl") for name in put):
            raise OSError("could not register the new part")
        return publish(root, owner, put=put, remove=remove)

    with monkeypatch.context() as failure:
        failure.setattr(reserved_paths, "_publish_owner_identity_delta", fail_part)
        with pytest.raises(receipts.ReceiptError, match="identity could not be recorded"):
            receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    (part,) = receipts._events_root(vault).glob("*/*.jsonl")
    assert part.stat().st_size == 0
    assert not reserved_paths.identity_catalogue_ready(vault)
    assert receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})["seq"] == 1
    inventory = reserved_paths._baseline_identity_catalogue(vault)
    assert inventory.descriptor_for(reserved_paths._lstat_identity(part)) == "governance-tree"


def test_receipt_creation_advances_while_offline_restore_owns_all_domains(vault):
    with receipts.exclusive_sequence(vault), reserved_paths._identity_coordination_scope(
        vault, identity_may_change=False,
    ) as before:
        record = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    assert record["seq"] == 1
    with reserved_paths._identity_coordination_scope(vault) as after:
        assert after != before


def test_a_failed_held_open_invalidates_the_catalogue_after_creating_a_part(vault, monkeypatch):
    reserved_paths._baseline_identity_catalogue(vault)
    open_month = receipts._open_month_fd

    @contextmanager
    def failed_validation(directory, name, *, write=False, create=False):
        with open_month(directory, name, write=write, create=create) as fd:
            if write and create:
                raise receipts.ReceiptError("receipt evidence path could not be inspected")
            yield fd

    with monkeypatch.context() as failure:
        failure.setattr(receipts, "_open_month_fd", failed_validation)
        with pytest.raises(receipts.ReceiptError, match="could not be inspected"):
            receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    (part,) = receipts._events_root(vault).glob("*/*.jsonl")
    assert part.stat().st_size == 0
    assert not reserved_paths.identity_catalogue_ready(vault)
    assert receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})["seq"] == 1
    inventory = reserved_paths._baseline_identity_catalogue(vault)
    assert inventory.descriptor_for(reserved_paths._lstat_identity(part)) == "governance-tree"


def test_queued_disclosure_leaves_at_its_deadline_during_part_registration(vault, monkeypatch):
    from evermatter.query_engine import runtime as query_runtime

    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z",
    )
    expected = receipts.event_records(vault)
    check = query_runtime.Deadline(1000).queued_checkpoint()
    registering, finish = threading.Event(), threading.Event()
    publish = receipts._publish_receipt_identity

    def blocked_registration(root, path, *, descriptor=None):
        registering.set()
        assert finish.wait(timeout=_STUCK_SECONDS)
        publish(root, path, descriptor=descriptor)

    def append():
        check.take()
        with request_budget.checking(check):
            receipts.append_event(
                vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-02-01T00:00:00Z",
            )

    monkeypatch.setattr(receipts, "_publish_receipt_identity", blocked_registration)
    with ThreadPoolExecutor(max_workers=1) as worker:
        appending = worker.submit(append)
        try:
            assert registering.wait(timeout=_STUCK_SECONDS)
            check.budget.deadline = time.monotonic()
            assert not check.completion_requires_wait()
        finally:
            finish.set()
        with pytest.raises(request_budget.ReadBudgetExhausted):
            appending.result(timeout=_STUCK_SECONDS)
    assert receipts.event_records(vault) == expected


def test_disclosure_deadline_applies_while_waiting_for_a_new_receipt_part(vault):
    from evermatter.writer_lease import active_manager

    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z",
    )
    (part,) = receipts._events_root(vault).glob("*/2000-01.jsonl")

    def append():
        check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=1), bound_disclosure=True)
        with request_budget.checking(check):
            receipts.append_event(
                vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-02-01T00:00:00Z",
            )

    with ThreadPoolExecutor(max_workers=1) as worker, active_manager().reserved_identity_guard(
        vault, domains=("governance-tree",), exclusive=False, advance_generation=False,
    ):
        with pytest.raises(request_budget.ReadBudgetExhausted):
            worker.submit(append).result(timeout=_STUCK_SECONDS)
    assert not part.with_name("2000-02.jsonl").exists()


def test_a_consistent_copy_without_a_local_anchor_reads_as_unanchored_but_valid(
    vault: Path, tmp_path: Path, receipt_state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewritten chain passes every internal check, so only its anchor can differ.

    `valid` stays true because a synced vault always holds instances from other
    machines and recovery gates on it. The audit warns once per such instance.
    """
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    own = receipts.verify_chain(vault)
    assert own["unanchored_instances"] == 0
    assert [item["anchored"] for item in own["instances"].values()] == [True]
    assert audit.audit(vault, categories=["governance_receipts"]).findings == []

    copy = tmp_path / "copy"
    shutil.copytree(vault, copy)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "other-machine-state"))
    report = receipts.verify_chain(copy)

    assert report["valid"] is True
    assert report["unanchored_instances"] == 1
    ((instance_id, instance),) = report["instances"].items()
    assert instance["anchored"] is False
    (finding,) = audit.audit(copy, categories=["governance_receipts"]).findings
    assert finding.severity == "warn"
    assert instance_id in finding.detail and "no local anchor" in finding.detail
    # Audit findings name vault-relative paths, which a synced copy shares.
    assert (copy / finding.path).resolve() == Path(instance["path"]).resolve()
    assert not Path(finding.path).is_absolute()

    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(receipt_state_root))
    assert receipts.verify_chain(vault)["unanchored_instances"] == 0


def test_staged_evidence_requires_its_destination_authority(vault: Path, tmp_path: Path) -> None:
    """A copied valid chain cannot authorize restore residue under another destination."""
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    staging = tmp_path / "staging"
    events = Path("Knowledge Base/_Governance/events")
    shutil.copytree(vault / events, staging / events)
    before = {path.relative_to(staging): path.read_bytes() for path in (staging / events).rglob("*.jsonl")}
    assert receipts.verify_chain(staging, authority_root=vault)["valid"] is True
    displaced = tmp_path / "unpublished-destination"
    vault.rename(displaced)
    try:
        assert receipts.verify_chain(staging, authority_root=vault)["valid"] is True
        assert not vault.exists()
    finally:
        displaced.rename(vault)
    assert receipts.verify_chain(staging, authority_root=tmp_path / "absent")["valid"] is False
    unrelated = tmp_path / "unrelated"
    (unrelated / "Knowledge Base").mkdir(parents=True)
    receipts.append_event(unrelated, event_type="disclosure", payload={"outcomes": []})
    assert receipts.verify_chain(staging, authority_root=unrelated)["valid"] is False
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    assert receipts.verify_chain(staging, authority_root=vault)["valid"] is False
    assert {path.relative_to(staging): path.read_bytes() for path in (staging / events).rglob("*.jsonl")} == before


def test_events_follow_the_configured_knowledge_base_directory(
    vault: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", "Vault")
    (vault / "Vault").mkdir()

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    assert list((vault / "Vault" / "_Governance" / "events").rglob("*.jsonl"))


def test_audit_reports_tamper_without_repairing_the_chain(vault: Path) -> None:
    record = receipts.append_event(
        vault,
        event_type="disclosure",
        payload={"outcomes": []},
        timestamp="2026-07-26T12:00:00Z",
    )
    event_file = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    original = event_file.read_text(encoding="utf-8")
    event_file.write_text(original.replace(record["hash"], "f" * 64), encoding="utf-8")

    report = audit.audit(vault, categories=["governance_receipts"])

    assert any(f.category == "governance_receipts" for f in report.findings)
    assert event_file.read_text(encoding="utf-8") != original


def test_verify_reports_edited_truncated_and_broken_month_chains(vault: Path) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-06-30T12:00:00Z"
    )
    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-01T12:00:00Z"
    )
    july = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("2026-07.jsonl"))
    july_record = json.loads(july.read_text(encoding="utf-8"))
    july_record["prev"] = "0" * 64
    july.write_text(json.dumps(july_record) + "\n", encoding="utf-8")

    codes = {issue["code"] for issue in receipts.verify_chain(vault)["issues"]}

    assert {"broken_month_link", "broken_link", "hash_mismatch"} <= codes
    july.write_text("", encoding="utf-8")
    assert any(issue["code"] == "truncated_tail" for issue in receipts.verify_chain(vault)["issues"])
    assert first["seq"] == 1


def test_rejects_nonfinite_payload_and_stale_anchor(vault: Path) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": [], "size": float("nan")})
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipts_head SET observed_seq = 0, observed_hash = ?", ("0" * 64,))
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(receipts.ReceiptError, match="stale"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_internal_retry_adopts_its_own_verified_tail_without_duplication(vault: Path) -> None:
    event = receipts.append_event(
        vault, event_type="disclosure", event_id=_BOUNDARY_ID, payload={"outcomes": []}
    )
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipts_head SET observed_seq = 0, observed_hash = ?", ("0" * 64,))
        conn.commit()
    finally:
        conn.close()

    retry = receipts.append_event(
        vault, event_type="disclosure", event_id=_BOUNDARY_ID, payload={"outcomes": []}
    )

    assert retry["hash"] == event["hash"]
    assert receipts.verify_chain(vault)["instances"][event["instance_id"]]["tail_seq"] == 1


def test_reconcile_repairs_ahead_critical_anchor_and_lost_buffered_suffix(vault: Path) -> None:
    critical = receipts.append_event(
        vault, event_type="deletion", payload=_lifecycle_payload(), critical=True
    )
    conn = store.open_connection(vault)
    try:
        conn.execute(
            "UPDATE receipts_head SET durable_seq=0, durable_hash=?, observed_seq=0, observed_hash=?",
            ("0" * 64, "0" * 64),
        )
        conn.commit()
    finally:
        conn.close()
    sidecar = store.sidecar_path(vault)
    before_preview = sidecar.read_bytes()
    preview = receipts.reconcile(vault, dry_run=True)
    assert preview["repairs"] == [{"kind": "anchor", "instance_id": critical["instance_id"], "durable_seq": 1, "observed_seq": 1}]
    assert sidecar.read_bytes() == before_preview
    receipts.reconcile(vault)
    assert receipts.verify_chain(vault)["valid"] is True

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    event_file = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    event_file.write_bytes(event_file.read_bytes().splitlines()[0] + b"\n")
    receipts.reconcile(vault)
    assert receipts.verify_chain(vault)["valid"] is True


def test_critical_intents_are_receipt_first_exactly_once_and_reconcilable(vault: Path) -> None:
    intent = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    assert receipts.commit_event(vault, intent["event_id"])["phase"] == "committed"
    assert receipts.commit_event(vault, intent["event_id"])["phase"] == "committed"
    with pytest.raises(receipts.ReceiptError):
        receipts.abort_event(vault, intent["event_id"])
    # An unresolved, ambiguous intent remains unresolved without a resolver.
    unresolved = receipts.begin_event(vault, operation="recover", prior=_PRIOR, target=_TARGET)
    assert receipts.reconcile(vault, dry_run=True)["unresolved"]
    receipts.reconcile(vault, state_resolver=lambda _: _PRIOR)
    assert receipts.abort_event(vault, unresolved["event_id"])["phase"] == "aborted"


def test_same_instance_process_appenders_serialize_sequences(vault: Path) -> None:
    script = (
        "from pathlib import Path; from evermatter.governance import receipts; "
        "import sys; receipts.append_event(Path(sys.argv[1]), event_type='disclosure', payload={'outcomes': []})"
    )
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(vault)],
            env={**os.environ, "PYTHONPATH": "src", "EVERMATTER_DISABLE_EMBEDDINGS": "1"},
        )
        for _ in range(4)
    ]
    assert [process.wait(timeout=20) for process in processes] == [0, 0, 0, 0]
    instance = next(iter(receipts.verify_chain(vault)["instances"].values()))
    assert instance["tail_seq"] == 4


def test_maintain_reconcile_calls_receipt_reconcile_only_in_write_route(vault: Path, monkeypatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(receipts, "reconcile", lambda _vault, *, dry_run: calls.append(dry_run) or {"repairs": []})

    report = reconcile_module.reconcile(vault, dry_run=True)

    assert calls == [True]
    assert report.receipt_reconcile == {"repairs": []}


def test_fresh_sidecar_appenders_bootstrap_once_under_a_shared_lock(tmp_path: Path) -> None:
    root = tmp_path / "fresh"
    (root / "Knowledge Base").mkdir(parents=True)
    script = (
        "from pathlib import Path; from evermatter.governance import receipts; import sys,time; "
        "time.sleep(.1); "
        "receipts.append_event(Path(sys.argv[1]), event_type='disclosure', payload={'outcomes': []})"
    )
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(root)], env={**os.environ, "PYTHONPATH": "src"})
        for _ in range(12)
    ]
    assert [process.wait(timeout=20) for process in processes] == [0] * 12
    assert next(iter(receipts.verify_chain(root)["instances"].values()))["tail_seq"] == 12


def test_quiesced_receipt_connections_allow_an_atomic_sidecar_replacement(
    vault: Path, tmp_path: Path
) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    sidecar = store.sidecar_path(vault).resolve()
    old_entry = receipts._RECEIPT_CONNECTIONS[sidecar]
    receipts._close_receipt_connections()
    with pytest.raises(sqlite3.ProgrammingError):
        old_entry.connection.execute("SELECT 1")

    replacement_vault = tmp_path / "replacement-vault"
    (replacement_vault / "Knowledge Base").mkdir(parents=True)
    replacement = store.open_connection(replacement_vault)
    replacement_instance = "9" * 32
    try:
        replacement.execute(
            "INSERT INTO receipt_instance(singleton, instance_id) VALUES (1, ?)",
            (replacement_instance,),
        )
        replacement.commit()
    finally:
        replacement.close()
    os.replace(store.sidecar_path(replacement_vault), sidecar)

    second = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )

    assert first["instance_id"] != replacement_instance
    assert second["instance_id"] == replacement_instance
    assert second["seq"] == 1


def test_receipt_connection_uses_normal_for_buffered_append_and_full_for_critical(
    vault: Path,
) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    connection = receipts._RECEIPT_CONNECTIONS[store.sidecar_path(vault).resolve()].connection

    assert connection.execute("PRAGMA synchronous").fetchone() == (1,)

    receipts.append_event(
        vault,
        event_type="deletion",
        payload=_lifecycle_payload(),
        critical=True,
    )

    assert connection.execute("PRAGMA synchronous").fetchone() == (2,)


@pytest.mark.parametrize("cached", [False, True], ids=["fresh-handle", "cached-handle"])
def test_bounded_disclosure_busy_writer_leaves_receipt_untouched_and_can_retry(
    vault: Path, cached: bool,
) -> None:
    first = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = receipts._month_path(vault, first["instance_id"], first["timestamp"])
    before = path.read_bytes()
    if not cached:
        receipts._close_receipt_connections()
    with contextlib.closing(sqlite3.connect(store.sidecar_path(vault))) as holder:
        holder.execute("BEGIN IMMEDIATE")
        budget = request_budget.RequestBudget(seconds=0.5)
        check = request_budget.ReadCheckpoint(budget, bound_disclosure=True)
        started = time.monotonic()
        with request_budget.checking(check), pytest.raises(
            (request_budget.ReadBudgetExhausted, sqlite3.Error)
        ) as refused:
            receipts.append_event(
                vault, event_type="disclosure", payload={"outcomes": []}, timestamp=first["timestamp"],
            )
        assert path.read_bytes() == before
        assert isinstance(refused.value, request_budget.ReadBudgetExhausted)
        assert time.monotonic() - started < 1.0
        holder.rollback()

    retry_check = request_budget.ReadCheckpoint(
        request_budget.RequestBudget(seconds=5), bound_disclosure=True,
    )
    with request_budget.checking(retry_check):
        second = receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}, timestamp=first["timestamp"],
        )
    assert (second["seq"], second["prev"]) == (2, first["hash"])
    assert receipts.verify_chain(vault)["valid"]
    cached_conn = receipts._RECEIPT_CONNECTIONS[store.sidecar_path(vault).resolve()].connection
    assert cached_conn.execute("PRAGMA busy_timeout").fetchone() == (5000,)


def test_audit_checkpoint_does_not_cancel_receipt_append_or_verification(vault: Path) -> None:
    check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=0))
    with request_budget.checking(check):
        record = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
        assert record["seq"] == 1
        assert receipts.verify_chain(vault)["valid"]


def test_bounded_disclosure_settles_the_anchor_after_append_starts(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    budget = request_budget.RequestBudget(seconds=5)
    check = request_budget.ReadCheckpoint(budget, bound_disclosure=True)

    def expire_after_flush(point: str) -> None:
        if point == "after_jsonl_flush":
            budget.deadline = time.monotonic()

    monkeypatch.setattr(receipts, "_crash_point", expire_after_flush)
    with request_budget.checking(check):
        record = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    assert check.remaining() == 0
    tail = receipts._read_sidecar_head(vault, record["instance_id"])
    assert tail is not None and (tail[2], tail[3]) == (record["seq"], record["hash"])
    assert receipts.verify_chain(vault)["valid"]


def test_warmed_receipt_connection_preserves_an_in_place_future_schema(
    vault: Path,
) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    path = store.sidecar_path(vault).resolve()
    prior = receipts._RECEIPT_CONNECTIONS[path]
    external = store.open_connection(vault)
    try:
        external.execute("CREATE TABLE future_receipt_marker(value TEXT)")
        external.execute("PRAGMA user_version = 4")
        external.commit()
    finally:
        external.close()

    second = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    current = store.open_connection(vault)
    try:
        version = current.execute("PRAGMA user_version").fetchone()[0]
        marker = current.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type='table' AND name='future_receipt_marker'"
        ).fetchone()
    finally:
        current.close()

    assert second["instance_id"] == first["instance_id"]
    assert second["seq"] == 2
    assert receipts._RECEIPT_CONNECTIONS[path] is not prior
    with pytest.raises(sqlite3.ProgrammingError):
        prior.connection.execute("SELECT 1")
    assert version == 4
    assert marker == (1,)


def test_receipt_connection_exception_is_evicted_and_reopened(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    original_read_tail = receipts._read_tail_record
    path = store.sidecar_path(vault).resolve()
    failed_entry = receipts._RECEIPT_CONNECTIONS[path]

    def fail_tail(_instance_dir: Path, *, checkpoint=None) -> None:
        raise RuntimeError("injected tail failure")

    monkeypatch.setattr(receipts, "_read_tail_record", fail_tail)
    with pytest.raises(RuntimeError, match="injected tail failure"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}
        )
    assert path not in receipts._RECEIPT_CONNECTIONS
    with pytest.raises(sqlite3.ProgrammingError):
        failed_entry.connection.execute("SELECT 1")

    monkeypatch.setattr(receipts, "_read_tail_record", original_read_tail)
    second = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    assert second["instance_id"] == first["instance_id"]
    assert second["seq"] == 2


def test_receipt_connection_quiesce_closes_descriptors_and_reopens(
    vault: Path,
) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    path = store.sidecar_path(vault).resolve()
    closed_entry = receipts._RECEIPT_CONNECTIONS[path]

    receipts._close_receipt_connections()

    assert receipts._RECEIPT_ACTIVE_CONNECTIONS == 0
    assert not receipts._RECEIPT_CONNECTIONS
    with pytest.raises(sqlite3.ProgrammingError):
        closed_entry.connection.execute("SELECT 1")
    second = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    assert second["instance_id"] == first["instance_id"]
    assert second["seq"] == 2


def test_receipt_connection_lru_evicts_and_closes_idle_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection cache evicts and closes the least recently used handle.

    The timeouts below are deadlock valves, not assertions about speed: this
    test is about which handle survives eviction, and nothing here should take
    any measurable time. At five seconds they were close enough to the cost of
    creating three receipt databases on a loaded Windows runner to fire, and a
    single late thread breaks the barrier for all of them
    (`threading.BrokenBarrierError` on CI). They are now far enough above any
    legitimate slowness that reaching one still means something is stuck.
    """
    receipts._close_receipt_connections()
    monkeypatch.setattr(receipts, "_RECEIPT_CONNECTIONS_MAX", 2)
    roots = [tmp_path / f"lru-{index}" for index in range(3)]
    for root in roots:
        (root / "Knowledge Base").mkdir(parents=True)
    ready = threading.Barrier(4)
    release = threading.Event()
    opened: list[sqlite3.Connection] = []

    def hold(root: Path) -> None:
        with receipts._receipt_connection(root) as connection:
            opened.append(connection)
            ready.wait(timeout=_STUCK_SECONDS)
            assert release.wait(timeout=_STUCK_SECONDS)

    threads = [threading.Thread(target=hold, args=(root,)) for root in roots]
    for thread in threads:
        thread.start()
    ready.wait(timeout=_STUCK_SECONDS)
    assert len(receipts._RECEIPT_CONNECTIONS) == 3
    release.set()
    for thread in threads:
        thread.join(timeout=_STUCK_SECONDS)
        assert not thread.is_alive()

    assert len(receipts._RECEIPT_CONNECTIONS) == 2
    closed = 0
    for connection in opened:
        try:
            connection.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            closed += 1
    assert closed == 1


#: A child that deadlocks must fail this test, not the session. Forking with
#: another thread inside a receipt connection is the whole point here, and a
#: fork handler that ever fails to quiesce leaves the child holding a mutex
#: no thread will release. An unbounded `os.read`/`os.waitpid` then blocks the
#: parent forever: pytest's session timeout eventually kills the shard, no
#: junit is written, and CI reports a whole shard missing rather than one
#: named test. Ten seconds is ~200x the timer this test arms.
_FORK_PROBE_TIMEOUT_SECONDS = 10.0


def _kill_child(pid: int) -> None:
    """Stop a wedged child so the reap below cannot block in turn."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.kill(pid, signal.SIGKILL)
    with contextlib.suppress(ChildProcessError, OSError):
        os.waitpid(pid, 0)


def _read_from_child(read_fd: int, pid: int) -> bytes:
    """Read the child's one report, or say plainly that it never sent one."""
    ready, _, _ = select.select([read_fd], [], [], _FORK_PROBE_TIMEOUT_SECONDS)
    if not ready:
        _kill_child(pid)
        raise AssertionError(
            f"forked child sent nothing within {_FORK_PROBE_TIMEOUT_SECONDS:.0f}s; "
            "the fork handlers left it holding a receipt lock no thread can release"
        )
    return os.read(read_fd, 4096)


def _reap_child(pid: int) -> tuple[int, int]:
    """Wait for the child, bounded, so a late hang is named rather than hung on."""
    deadline = time.monotonic() + _FORK_PROBE_TIMEOUT_SECONDS
    while True:
        reaped, status = os.waitpid(pid, os.WNOHANG)
        if reaped:
            return reaped, status
        if time.monotonic() >= deadline:
            _kill_child(pid)
            raise AssertionError(
                f"forked child wrote its report but did not exit within "
                f"{_FORK_PROBE_TIMEOUT_SECONDS:.0f}s"
            )
        time.sleep(0.01)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX fork")
def test_fork_quiesces_active_receipt_connection_and_reopens_per_pid(
    vault: Path,
) -> None:
    first = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    inherited_entry = receipts._RECEIPT_CONNECTIONS[
        store.sidecar_path(vault).resolve()
    ]
    active = threading.Event()
    release = threading.Event()

    def hold_connection() -> None:
        with receipts._receipt_connection(vault):
            active.set()
            assert release.wait(timeout=5)

    holder = threading.Thread(target=hold_connection)
    holder.start()
    assert active.wait(timeout=5)
    with pytest.raises(receipts.ReceiptError, match="still in use"):
        receipts._close_receipt_connections()
    timer = threading.Timer(0.05, release.set)
    timer.start()
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - assertions are reported through the pipe
        try:
            os.close(read_fd)
            assert receipts._RECEIPT_ACTIVE_CONNECTIONS == 0
            assert not receipts._RECEIPT_CONNECTIONS
            child = receipts.append_event(
                vault, event_type="disclosure", payload={"outcomes": []}
            )
            result = {"instance_id": child["instance_id"], "seq": child["seq"]}
        except Exception as exc:  # noqa: BLE001 - child reports failures through pipe
            result = {"error": repr(exc)}
        os.write(write_fd, json.dumps(result).encode("utf-8"))
        os.close(write_fd)
        os._exit(0)

    os.close(write_fd)
    child_payload = _read_from_child(read_fd, pid)
    os.close(read_fd)
    _, status = _reap_child(pid)
    timer.join(timeout=5)
    holder.join(timeout=5)
    assert not holder.is_alive()
    assert os.waitstatus_to_exitcode(status) == 0
    result = json.loads(child_payload)
    assert "error" not in result, result
    assert result == {"instance_id": first["instance_id"], "seq": 2}
    assert receipts._RECEIPT_ACTIVE_CONNECTIONS == 0
    assert not receipts._RECEIPT_CONNECTIONS
    with pytest.raises(sqlite3.ProgrammingError):
        inherited_entry.connection.execute("SELECT 1")

    parent = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}
    )
    assert parent["instance_id"] == first["instance_id"]
    assert parent["seq"] == 3


def test_reconcile_does_not_promote_buffered_records_to_durable(vault: Path) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipts_head SET observed_seq=0, observed_hash=?", ("0" * 64,))
        conn.commit()
    finally:
        conn.close()

    receipts.reconcile(vault)

    conn = store.open_connection(vault)
    try:
        durable = conn.execute("SELECT durable_seq, observed_seq FROM receipts_head").fetchone()
    finally:
        conn.close()
    assert durable == (0, event["seq"])


def test_critical_retry_promotes_the_durable_anchor(vault: Path) -> None:
    event = receipts.append_event(
        vault,
        event_type="deletion",
        event_id=_RETRY_ID,
        payload=_lifecycle_payload(),
        critical=True,
    )
    conn = store.open_connection(vault)
    try:
        conn.execute(
            "UPDATE receipts_head SET durable_seq=0, durable_hash=?, observed_seq=0, "
            "observed_hash=?, path='', byte_offset=0",
            ("0" * 64, "0" * 64),
        )
        conn.commit()
    finally:
        conn.close()

    receipts.append_event(
        vault,
        event_type="deletion",
        event_id=_RETRY_ID,
        payload=_lifecycle_payload(),
        critical=True,
    )

    conn = store.open_connection(vault)
    try:
        assert conn.execute("SELECT durable_seq, observed_seq FROM receipts_head").fetchone() == (event["seq"], event["seq"])
    finally:
        conn.close()


def test_competing_terminals_serialize_to_exactly_one(vault: Path) -> None:
    intent = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    outcomes: list[str] = []

    def terminal(phase: str) -> None:
        try:
            getattr(receipts, f"{phase}_event")(vault, intent["event_id"])
            outcomes.append(phase)
        except receipts.ReceiptError:
            outcomes.append("refused")

    threads = [threading.Thread(target=terminal, args=(phase,)) for phase in ("commit", "abort")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    records, _ = receipts._chain_state(next((vault / "Knowledge Base" / "_Governance" / "events").iterdir()))
    terminals = [record for record in records if record.get("causation_id") == intent["event_id"]]
    assert len(terminals) == 1
    assert outcomes.count("refused") == 1


@pytest.mark.parametrize("payload", [
    {"outcomes": [], "released_text": "secret"},
    {"outcomes": [], "scope_label": "Human label"},
    {"outcomes": [], "token_bytes": "token"},
    {"outcomes": [], "unregistered": "field"},
])
def test_receipt_schemas_reject_plaintext_and_unknown_fields(vault: Path, payload: dict) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="disclosure", payload=payload)


@pytest.mark.parametrize("fragment", ("a%2F..", "a_b", "a" * 1024))
def test_disclosure_receipts_reject_noncanonical_semantic_unit_refs(
    vault: Path, fragment: str
) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(
            vault,
            event_type="disclosure",
            payload={
                "outcomes": [
                    {
                        "decision": "released",
                        "ref": f"{_MEMORY_REF}#{fragment}",
                        "content_hash": "a" * 64,
                        "size": 1,
                        "representation": "semantic_unit_span",
                    }
                ]
            },
        )


@pytest.mark.parametrize("timestamp", ["../../outside", "2026-13-01T00:00:00Z", "2026-02-30T00:00:00Z"])
def test_receipt_timestamp_cannot_escape_its_month_directory(vault: Path, timestamp: str) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []}, timestamp=timestamp)


def test_audit_reports_malformed_json_records_without_crashing(vault: Path) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["seq"] = "not-an-int"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")

    report = receipts.verify_chain(vault)

    assert any(item["code"] == "invalid_envelope" for item in report["issues"])
    assert event["seq"] == 1


def test_ordinary_append_uses_only_a_bounded_tail_read(vault: Path, monkeypatch) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    monkeypatch.setattr(receipts, "_chain_state", lambda _path: pytest.fail("append scanned history"))

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_receipt_conflicts_are_reported_by_verification(vault: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    root = vault / "Knowledge Base" / "_Governance" / "events"
    (root / "conflicted copy.jsonl").write_text("{}\n", encoding="utf-8")

    assert any(item["code"] == "evidence_conflict" for item in receipts.verify_chain(vault)["issues"])


def test_registered_state_resolver_reconciles_matching_intent(vault: Path) -> None:
    intent = receipts.begin_event(vault, operation="test-operation", prior=_PRIOR, target=_TARGET)
    receipts.register_state_resolver("test-operation", lambda _intent: _TARGET)
    try:
        report = receipts.reconcile(vault)
    finally:
        receipts.unregister_state_resolver("test-operation")

    assert {"kind": "terminal", "event_id": intent["event_id"], "phase": "committed"} in report["repairs"]


def test_crash_after_critical_fsync_leaves_sidecar_unadvanced_until_retry(vault: Path, monkeypatch) -> None:
    def crash(point: str) -> None:
        if point == "before_sidecar_commit":
            raise RuntimeError("injected crash")

    monkeypatch.setattr(receipts, "_crash_point", crash)
    with pytest.raises(RuntimeError, match="injected crash"):
        receipts.append_event(
            vault,
            event_type="deletion",
            event_id=_CRASH_ID,
            payload=_lifecycle_payload(),
            critical=True,
        )
    monkeypatch.setattr(receipts, "_crash_point", lambda _point: None)

    receipts.append_event(
        vault,
        event_type="deletion",
        event_id=_CRASH_ID,
        payload=_lifecycle_payload(),
        critical=True,
    )
    assert receipts.verify_chain(vault)["valid"] is True


@pytest.mark.parametrize("point", ["after_jsonl_write", "after_jsonl_flush", "after_jsonl_fsync", "after_terminal_append"])
def test_critical_write_order_crashes_recover_idempotently(
    vault: Path, monkeypatch, point: str
) -> None:
    event_id = _CRASH_ID

    def crash(candidate: str) -> None:
        if candidate == point:
            raise RuntimeError(point)

    monkeypatch.setattr(receipts, "_crash_point", crash)
    append = receipts.append_event
    if point == "after_terminal_append":
        intent = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
        event_id = intent["event_id"]
        with pytest.raises(RuntimeError, match=point):
            receipts.commit_event(vault, event_id)

        def retry() -> None:
            receipts.commit_event(vault, event_id)
    else:
        with pytest.raises(RuntimeError, match=point):
            append(
                vault,
                event_type="deletion",
                event_id=event_id,
                payload=_lifecycle_payload(),
                critical=True,
            )

        def retry() -> None:
            append(
                vault,
                event_type="deletion",
                event_id=event_id,
                payload=_lifecycle_payload(),
                critical=True,
            )
    monkeypatch.setattr(receipts, "_crash_point", lambda _point: None)

    retry()

    assert receipts.verify_chain(vault)["valid"] is True


def test_write_reconcile_holds_the_receipt_lock(vault: Path, monkeypatch) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    entered: list[bool] = []

    @contextmanager
    def lock(_vault: Path):
        entered.append(True)
        yield

    monkeypatch.setattr(receipts, "_receipt_lock", lock)
    receipts.reconcile(vault)

    assert entered == [True]


def test_critical_append_fsyncs_the_entire_new_durable_prefix(vault: Path, monkeypatch) -> None:
    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-06-30T12:00:00Z"
    )
    fsynced: list[str] = []
    original_fsync_path = receipts._fsync_path

    def record_fsync(path: Path) -> None:
        fsynced.append(path.name)
        original_fsync_path(path)

    monkeypatch.setattr(receipts, "_fsync_path", record_fsync)
    receipts.append_event(
        vault,
        event_type="deletion",
        payload=_lifecycle_payload(),
        critical=True,
        timestamp="2026-07-01T12:00:00Z",
    )

    assert set(fsynced) == {"2026-06.jsonl", "2026-07.jsonl"}


def test_successful_deterministic_intent_retry_does_not_append_twice(vault: Path) -> None:
    first = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    second = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)

    assert second["hash"] == first["hash"]
    assert receipts.verify_chain(vault)["instances"][first["instance_id"]]["tail_seq"] == 1


@pytest.mark.parametrize("payload", [
    {"outcomes": [{"ref": "human label"}]},
    {"outcomes": [{"content_hash": "not-a-digest"}]},
    {"outcomes": [{"size": True}]},
    {"outcomes": [{"level": 7}]},
])
def test_disclosure_outcomes_require_content_free_typed_values(vault: Path, payload: dict) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="disclosure", payload=payload)


@pytest.mark.parametrize("event_type,payload", [
    ("token_mint", {"token_id_digest": "a" * 64}),
    ("deletion", {"manifest_digest": "not-a-digest"}),
    ("credential_block", {"count": "one"}),
])
def test_event_schemas_require_their_declared_fields_and_types(
    vault: Path, event_type: str, payload: dict
) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type=event_type, payload=payload)


def test_append_refuses_a_divergent_durable_anchor_behind_observed(vault: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipts_head SET durable_seq=1, durable_hash=?", ("f" * 64,))
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(receipts.ReceiptError, match="durable"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_append_rejects_backdated_month_rotation(vault: Path) -> None:
    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-01T00:00:00Z"
    )

    with pytest.raises(receipts.ReceiptError, match="backdated"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-06-30T00:00:00Z"
        )


def test_append_rejects_a_partial_final_jsonl_line(vault: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    with pytest.raises(receipts.ReceiptError, match="newline"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_outcome_count_is_bounded_below_the_tail_window(vault: Path) -> None:
    maximum = [{"ref": f"Notes/{index}"} for index in range(receipts.MAX_OUTCOMES)]
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": maximum})

    too_many = [{"ref": f"Notes/{index}"} for index in range(receipts.MAX_OUTCOMES + 1)]
    with pytest.raises(receipts.ReceiptError, match="outcomes"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": too_many})


def test_reconcile_dry_run_keeps_evidence_and_operational_files_byte_identical(vault: Path) -> None:
    receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    tombstone = vault / "Knowledge Base" / "_Governance" / "deletion-tombstones" / "pending.json"
    tombstone.parent.mkdir(parents=True)
    tombstone.write_bytes(b'{"pending":true}\n')
    derivative = vault / "Knowledge Base" / "Notes" / "derived.bin"
    derivative.parent.mkdir(exist_ok=True)
    derivative.write_bytes(b"unchanged")
    state_root = Path(os.environ["EVERMATTER_WRITER_LEASE_STATE_DIR"])
    before = _semantic_snapshot(
        vault,
        state_root,
        private_coordination_roots=(state_root,),
    )

    receipts.reconcile(vault, dry_run=True)

    assert _semantic_snapshot(
        vault,
        state_root,
        private_coordination_roots=(state_root,),
    ) == before


def test_reconcile_repair_is_idempotent(vault: Path) -> None:
    event = receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipts_head SET durable_seq=0, durable_hash=?, observed_seq=0, observed_hash=?", ("0" * 64, "0" * 64))
        conn.commit()
    finally:
        conn.close()

    first = receipts.reconcile(vault)
    second = receipts.reconcile(vault)

    assert first["repairs"] == [{"kind": "anchor", "instance_id": event["instance_id"], "durable_seq": 1, "observed_seq": 1}]
    assert second["repairs"] == []


def test_after_sidecar_commit_intent_retry_is_idempotent(vault: Path, monkeypatch) -> None:
    def crash(point: str) -> None:
        if point == "after_sidecar_commit":
            raise RuntimeError("injected crash")

    monkeypatch.setattr(receipts, "_crash_point", crash)
    with pytest.raises(RuntimeError, match="injected crash"):
        receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    monkeypatch.setattr(receipts, "_crash_point", lambda _point: None)

    retry = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)

    assert retry["seq"] == 1


@pytest.mark.parametrize("corruption", ["path", "byte_offset"])
def test_corrupt_head_locator_is_reported_refused_and_reconciled(
    vault: Path, corruption: str
) -> None:
    event = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, critical=True
    )
    sidecar = store.sidecar_path(vault)
    conn = store.open_connection(vault)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(receipts_head)")}
        assert {"path", "byte_offset"} <= columns
        locator = conn.execute(
            "SELECT path FROM receipts_head WHERE instance_id=?", (event["instance_id"],)
        ).fetchone()[0]
        assert not Path(locator).is_absolute()
        assert (vault / locator).resolve() == next(
            (vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl")
        ).resolve()
        if corruption == "path":
            conn.execute(
                "UPDATE receipts_head SET path=? WHERE instance_id=?",
                ("../../outside.jsonl", event["instance_id"]),
            )
        else:
            conn.execute(
                "UPDATE receipts_head SET byte_offset=byte_offset+1 WHERE instance_id=?",
                (event["instance_id"],),
            )
        conn.commit()
    finally:
        conn.close()
    verification = receipts.verify_chain(vault)
    assert any(issue["code"].startswith("locator_") for issue in verification["issues"])
    assert audit.audit(vault, categories=["governance_receipts"]).findings
    with pytest.raises(receipts.ReceiptError, match="locator"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    before_dry_run = sidecar.read_bytes()
    preview = receipts.reconcile(vault, dry_run=True)
    assert any(repair["kind"] == "locator" for repair in preview["repairs"])
    assert sidecar.read_bytes() == before_dry_run
    receipts.reconcile(vault)

    assert receipts.verify_chain(vault)["valid"] is True
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_a_head_locator_may_spell_its_folder_as_the_other_layout_and_no_other_way(vault: Path) -> None:
    """A relayout leaves the head at the old place. Defect that a wider rule would bring: a head that somebody changed
    would vouch for a receipt file in another folder."""
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []}, critical=True)
    instance = event["instance_id"]
    [month] = (vault / "Knowledge Base" / "_Governance" / "events" / instance).glob("*.jsonl")
    copies = [f"Archive/_Governance/events/{instance}/{month.name}", f"_Governance/events/{'0' * 32}/{month.name}"]
    for copy in copies:
        (vault / copy).parent.mkdir(parents=True)
        shutil.copy2(month, vault / copy)

    def append_from(locator: str, offset: int = 0) -> None:
        with closing(store.open_connection(vault)) as sidecar:
            sidecar.execute("UPDATE receipts_head SET path=?, byte_offset=?", (locator, offset))
            sidecar.commit()
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    other = f"_Governance/events/{instance}"
    for locator in (
        *copies, f"/{other}/{month.name}", f"{other}/../{instance}/{month.name}", f"{other}/notes.jsonl",
        f"{other}/{instance}/{month.name}",
    ):
        with pytest.raises(receipts.ReceiptError, match="locator"):
            append_from(locator)
    with pytest.raises(receipts.ReceiptError, match="locator"):
        append_from(f"{other}/{month.name}", offset=1)  # the record at the offset still decides
    append_from(f"{other}/{month.name}")
    assert receipts.verify_chain(vault)["valid"] is True


def test_verify_reports_a_non_newline_terminated_final_record_as_truncated(vault: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    path.write_bytes(path.read_bytes().removesuffix(b"\n"))

    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "truncated_evidence" for issue in report["issues"])
    assert audit.audit(vault, categories=["governance_receipts"]).findings


def test_empty_vault_dry_run_creates_no_sidecar_events_or_lock_state(
    tmp_path: Path, receipt_state_root: Path
) -> None:
    empty = tmp_path / "empty-vault"
    (empty / "Knowledge Base").mkdir(parents=True)
    before = _recursive_snapshot(empty, receipt_state_root)

    report = receipts.reconcile(empty, dry_run=True)

    assert report["repairs"] == []
    assert _recursive_snapshot(empty, receipt_state_root) == before


def test_receipt_lock_uses_only_the_machine_writer_lease_state_root(
    vault: Path, receipt_state_root: Path
) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    assert list((receipt_state_root / "mutation-locks").glob("*.lock"))
    assert not list(vault.rglob("mutation-locks"))


def test_barrier_synchronized_first_label_digests_are_process_safe(
    vault: Path, receipt_state_root: Path, tmp_path: Path
) -> None:
    conn = store.open_connection(vault)
    conn.close()
    ready = tmp_path / "ready"
    ready.mkdir()
    go = tmp_path / "go"
    script = (
        "import os,sys,time; from pathlib import Path; "
        "from evermatter.governance import receipts; "
        "vault,ready,go=map(Path,sys.argv[1:4]); "
        "original=receipts.os.urandom; "
        "receipts.os.urandom=lambda n:(ready.joinpath('secret-'+str(os.getpid())).touch(),time.sleep(.25),original(n))[2]; "
        "ready.joinpath('call-'+str(os.getpid())).touch(); "
        "exec(\"while not go.exists(): time.sleep(.005)\"); "
        "print(receipts.label_digest(vault, 'Sensitive project'))"
    )
    env = {
        **os.environ,
        "PYTHONPATH": "src",
        "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(receipt_state_root),
    }
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(vault), str(ready), str(go)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(8)
    ]
    deadline = time.monotonic() + 10
    while len(list(ready.glob("call-*"))) < len(processes) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(list(ready.glob("call-*"))) == len(processes)
    go.touch()
    results = [process.communicate(timeout=20) for process in processes]

    assert [process.returncode for process in processes] == [0] * len(processes), results
    assert len({stdout.strip() for stdout, _stderr in results}) == 1


@pytest.mark.parametrize("event_type", ["deletion", "recovery"])
def test_lifecycle_schemas_require_the_complete_content_free_state(
    vault: Path, event_type: str
) -> None:
    record = receipts.append_event(vault, event_type=event_type, payload=_lifecycle_payload())

    assert record["affected_refs"] == [_MEMORY_REF]
    assert record["content_hashes"] == ["b" * 64]


@pytest.mark.parametrize(
    "payload",
    [
        {"manifest_digest": "a" * 64},
        {**_lifecycle_payload(), "affected_refs": ["human label"]},
        {**_lifecycle_payload(), "content_hashes": ["not-a-hash"]},
        {**_lifecycle_payload(), "exact_state_digest": True},
        {**_lifecycle_payload(), "causation_id": "human label"},
    ],
)
@pytest.mark.parametrize("event_type", ["deletion", "recovery"])
def test_lifecycle_schemas_reject_incomplete_or_mistyped_state(
    vault: Path, event_type: str, payload: dict[str, object]
) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type=event_type, payload=payload)


def test_verify_reads_a_current_wal_anchor_and_detects_jsonl_rollback(vault: Path) -> None:
    receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    reader = sqlite3.connect(store.sidecar_path(vault))
    reader.execute("BEGIN")
    reader.execute("SELECT durable_seq FROM receipts_head").fetchone()
    try:
        receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
        path = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
        path.write_bytes(path.read_bytes().splitlines()[0] + b"\n")
        before = _semantic_snapshot(vault)

        report = receipts.verify_chain(vault)

        assert any(issue["code"] == "durable_anchor_divergence" for issue in report["issues"])
        assert _semantic_snapshot(vault) == before
    finally:
        reader.close()


def test_verify_reads_a_locator_corruption_committed_to_wal(vault: Path) -> None:
    event = receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    reader = sqlite3.connect(store.sidecar_path(vault))
    reader.execute("BEGIN")
    reader.execute("SELECT path FROM receipts_head").fetchone()
    try:
        conn = store.open_connection(vault)
        try:
            conn.execute(
                "UPDATE receipts_head SET path=? WHERE instance_id=?",
                ("../../outside.jsonl", event["instance_id"]),
            )
            conn.commit()
        finally:
            conn.close()
        before = _semantic_snapshot(vault)

        report = receipts.verify_chain(vault)

        assert any(issue["code"] == "locator_divergence" for issue in report["issues"])
        assert _semantic_snapshot(vault) == before
    finally:
        reader.close()


def test_append_and_verify_reject_an_instance_symlink_escaping_events_root(
    vault: Path, tmp_path: Path
) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    outside = tmp_path / "outside-instance"
    instance_dir.rename(outside)
    instance_dir.symlink_to(outside, target_is_directory=True)
    before = _recursive_snapshot(outside)

    with pytest.raises(receipts.ReceiptError, match="instance"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    report = receipts.verify_chain(vault)
    assert any(issue["code"] == "instance_path_escape" for issue in report["issues"])
    assert _recursive_snapshot(outside) == before


def test_append_and_verify_reject_a_corrupt_sidecar_instance_id(vault: Path, tmp_path: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    outside = tmp_path / "outside"
    outside.mkdir()
    conn = store.open_connection(vault)
    try:
        conn.execute("UPDATE receipt_instance SET instance_id=?", ("../../outside",))
        conn.commit()
    finally:
        conn.close()
    before = _recursive_snapshot(outside)

    with pytest.raises(receipts.ReceiptError, match="instance"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    report = receipts.verify_chain(vault)
    assert any(issue["code"] == "invalid_instance_id" for issue in report["issues"])
    assert _recursive_snapshot(outside) == before


@pytest.mark.parametrize(
    "event_type,phase,event_id,payload",
    [
        ("disclosure", "recorded", "Patient Alice diagnosis", {"outcomes": []}),
        (
            "critical",
            "intent",
            "Patient Alice diagnosis",
            {"operation": "delete", "prior": _PRIOR, "target": _TARGET, "affected_ids": []},
        ),
    ],
)
def test_receipt_event_ids_must_be_opaque(
    vault: Path, event_type: str, phase: str, event_id: str, payload: dict[str, object]
) -> None:
    with pytest.raises(receipts.ReceiptError, match="event id"):
        receipts.append_event(
            vault, event_type=event_type, phase=phase, event_id=event_id, payload=payload, critical=True
        )


@pytest.mark.parametrize(
    "payload",
    [
        {**_lifecycle_payload(), "affected_refs": ["ConfidentialProject"]},
        {**_lifecycle_payload(), "affected_refs": ["Notes/one"]},
        {**_lifecycle_payload(), "causation_id": "Alice"},
    ],
)
def test_lifecycle_refs_and_causation_ids_must_be_opaque(vault: Path, payload: dict[str, object]) -> None:
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="deletion", payload=payload)


def test_missing_events_tree_diverges_from_a_non_genesis_sidecar(vault: Path) -> None:
    receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    events_root = vault / "Knowledge Base" / "_Governance" / "events"
    shutil.rmtree(events_root)

    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "durable_anchor_divergence" for issue in report["issues"])
    assert audit.audit(vault, categories=["governance_receipts"]).findings
    with pytest.raises(receipts.ReceiptError, match="durable"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_genesis_sidecar_without_events_is_valid(vault: Path) -> None:
    conn = store.open_connection(vault)
    try:
        receipts._instance_id(conn)
    finally:
        conn.close()

    assert receipts.verify_chain(vault)["valid"] is True


def test_invalid_active_instance_id_without_events_is_reported(vault: Path) -> None:
    conn = store.open_connection(vault)
    try:
        receipts._instance_id(conn)
        conn.execute("UPDATE receipt_instance SET instance_id='invalid'")
        conn.commit()
    finally:
        conn.close()

    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "invalid_instance_id" for issue in report["issues"])


def test_unreadable_sidecar_without_events_is_reported(vault: Path) -> None:
    conn = store.open_connection(vault)
    try:
        conn.execute("DROP TABLE receipt_instance")
        conn.commit()
    finally:
        conn.close()

    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "sidecar_read_error" for issue in report["issues"])


def test_verify_never_follows_a_historical_month_symlink(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance_id = "2" * 32
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / instance_id
    instance_dir.mkdir(parents=True)
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(b"x" * (receipts.MAX_RECORD_BYTES + 1))
    (instance_dir / "2026-01.jsonl").symlink_to(outside)
    before = outside.read_bytes()
    original_open = Path.open

    def forbid_outside_open(path: Path, *args, **kwargs):
        if path.resolve() == outside:
            pytest.fail("verification followed outside monthly evidence")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", forbid_outside_open)
    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "evidence_path_escape" for issue in report["issues"])
    assert original_open(outside, "rb").read() == before


def test_append_never_follows_a_current_month_symlink(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = next(
        (vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]).glob("*.jsonl")
    )
    outside = tmp_path / "outside.jsonl"
    path.replace(outside)
    path.symlink_to(outside)
    before = outside.read_bytes()
    original_open = Path.open

    def forbid_outside_open(candidate: Path, *args, **kwargs):
        if candidate.resolve() == outside:
            pytest.fail("append followed outside monthly evidence")
        return original_open(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "open", forbid_outside_open)
    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    assert original_open(outside, "rb").read() == before


def test_lifecycle_schema_accepts_opaque_artifact_refs(vault: Path) -> None:
    artifact = "e" * 64
    second = "f" * 64
    payload = {
        **_lifecycle_payload(),
        "affected_refs": [f"sha256:{artifact}", _MEMORY_REF, f"sha256:{second}"],
        "content_hashes": [artifact, "b" * 64, second],
    }

    record = receipts.append_event(vault, event_type="deletion", payload=payload)

    assert record["affected_refs"] == payload["affected_refs"]


@pytest.mark.parametrize(
    "affected_ref,content_hash",
    [
        (f"sha256:{'e' * 64}", "f" * 64),
        (f"sha256:{'E' * 64}", "e" * 64),
        ("sha256:not-a-digest", "e" * 64),
    ],
)
def test_lifecycle_artifact_refs_require_the_parallel_digest(
    vault: Path, affected_ref: str, content_hash: str
) -> None:
    payload = {**_lifecycle_payload(), "affected_refs": [affected_ref], "content_hashes": [content_hash]}

    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="deletion", payload=payload)


@pytest.mark.parametrize("entry_kind", ["regular", "same_root_symlink"])
def test_active_instance_entry_must_be_a_real_directory(vault: Path, entry_kind: str) -> None:
    conn = store.open_connection(vault)
    try:
        instance_id = receipts._instance_id(conn)
    finally:
        conn.close()
    events_root = vault / "Knowledge Base" / "_Governance" / "events"
    events_root.mkdir(parents=True)
    entry = events_root / instance_id
    if entry_kind == "regular":
        entry.write_text("not a directory", encoding="utf-8")
    else:
        alias = events_root / "alias"
        alias.mkdir()
        entry.symlink_to(alias, target_is_directory=True)

    report = receipts.verify_chain(vault)

    assert any(issue["code"] == "instance_path_escape" for issue in report["issues"])
    with pytest.raises(receipts.ReceiptError, match="instance"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


def test_month_swap_after_enumeration_never_opens_outside_evidence(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = receipts.append_event(vault, event_type="deletion", payload=_lifecycle_payload(), critical=True)
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    month = next(instance_dir.glob("*.jsonl"))
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(b"outside evidence")
    before = outside.read_bytes()
    swapped = False

    def swap_after_enumeration(_instance_dir: Path, name: str) -> None:
        nonlocal swapped
        if not swapped and name == month.name:
            month.unlink()
            month.symlink_to(outside)
            swapped = True

    monkeypatch.setattr(receipts, "_after_month_enumeration", swap_after_enumeration)
    report = receipts.verify_chain(vault)

    assert swapped is True
    assert any(issue["code"] == "evidence_path_escape" for issue in report["issues"])
    assert receipts._durable_locator_matches(
        vault,
        event["instance_id"],
        event["seq"],
        event["hash"],
        f"Knowledge Base/_Governance/events/{event['instance_id']}/{month.name}",
        0,
    ) is False
    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        receipts._fsync_durable_prefix(instance_dir, month)
    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    assert outside.read_bytes() == before


def test_invalid_month_name_and_timestamp_month_mismatch_are_reported(vault: Path) -> None:
    event = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-01T00:00:00Z"
    )
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    month = next(instance_dir.glob("*.jsonl"))
    invalid = instance_dir / "2026-99.jsonl"
    month.rename(invalid)

    assert any(issue["code"] == "invalid_month_filename" for issue in receipts.verify_chain(vault)["issues"])

    invalid.rename(instance_dir / "2026-08.jsonl")
    assert any(issue["code"] == "timestamp_month_mismatch" for issue in receipts.verify_chain(vault)["issues"])


def test_oversized_line_is_drained_and_preserves_the_next_record_offset(vault: Path) -> None:
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    path = next((vault / "Knowledge Base" / "_Governance" / "events").rglob("*.jsonl"))
    original = path.read_bytes()
    oversized = b"{" + b"x" * receipts.MAX_RECORD_BYTES + b"\n"
    path.write_bytes(oversized + original)

    records, issues = receipts._read_records(path.parent)

    assert any(issue["code"] == "record_too_large" for issue in issues)
    assert records[0]["_offset"] == len(oversized)


def test_append_rejects_a_tail_whose_timestamp_does_not_match_its_month(vault: Path) -> None:
    event = receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-01T00:00:00Z"
    )
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    july = next(instance_dir.glob("*.jsonl"))
    june = instance_dir / "2026-06.jsonl"
    july.rename(june)

    with pytest.raises(receipts.ReceiptError, match="month"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-02T00:00:00Z"
        )

    assert not (instance_dir / "2026-07.jsonl").exists()


def test_critical_directory_fsync_precedes_the_sidecar_commit(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    original_fsync_path = receipts._fsync_path
    original_update = receipts._update_durable_head

    def track_fsync(path: Path) -> None:
        order.append("file")
        original_fsync_path(path)

    def track_directories(*args, **kwargs) -> None:
        order.append("directory")

    def track_sidecar(*args, **kwargs) -> None:
        order.append("sidecar")
        original_update(*args, **kwargs)

    monkeypatch.setattr(receipts, "_fsync_path", track_fsync)
    monkeypatch.setattr(receipts, "_fsync_durable_directories", track_directories)
    monkeypatch.setattr(receipts, "_update_durable_head", track_sidecar)
    receipts.append_event(
        vault, event_type="deletion", payload=_lifecycle_payload(), critical=True, timestamp="2026-06-30T12:00:00Z"
    )
    assert order.index("file") < order.index("directory") < order.index("sidecar")

    order.clear()
    receipts.append_event(
        vault, event_type="deletion", payload=_lifecycle_payload(), critical=True, timestamp="2026-07-01T12:00:00Z"
    )
    assert order.index("file") < order.index("directory") < order.index("sidecar")


def test_year_zero_month_is_invalid_without_a_sidecar(vault: Path) -> None:
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / ("3" * 32)
    instance_dir.mkdir(parents=True)
    (instance_dir / "0000-01.jsonl").write_bytes(b"")

    assert any(issue["code"] == "invalid_month_filename" for issue in receipts.verify_chain(vault)["issues"])


def test_instance_disappearance_at_the_month_open_seam_is_a_receipt_error(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    removed = False

    def remove_instance(_instance_dir: Path, _name: str) -> None:
        nonlocal removed
        if not removed:
            shutil.rmtree(instance_dir)
            removed = True

    monkeypatch.setattr(receipts, "_after_month_enumeration", remove_instance)
    with pytest.raises(receipts.ReceiptError):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})


@pytest.mark.parametrize("promotion", ["retry", "reconcile"])
def test_file_ahead_critical_promotion_requires_directory_durability(
    vault: Path, monkeypatch: pytest.MonkeyPatch, promotion: str
) -> None:
    event = receipts.append_event(
        vault, event_type="deletion", event_id=_RETRY_ID, payload=_lifecycle_payload(), critical=True
    )
    conn = store.open_connection(vault)
    try:
        conn.execute(
            "UPDATE receipts_head SET durable_seq=0, durable_hash=?, observed_seq=0, "
            "observed_hash=?, path='', byte_offset=0",
            ("0" * 64, "0" * 64),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(
        receipts,
        "_fsync_durable_directories",
        lambda *_args: (_ for _ in ()).throw(receipts.ReceiptError("directory fsync failed")),
    )
    if promotion == "retry":
        with pytest.raises(receipts.ReceiptError, match="directory"):
            receipts.append_event(
                vault, event_type="deletion", event_id=_RETRY_ID, payload=_lifecycle_payload(), critical=True
            )
    else:
        with pytest.raises(receipts.ReceiptError, match="directory"):
            receipts.reconcile(vault)

    conn = store.open_connection(vault)
    try:
        assert conn.execute("SELECT durable_seq, observed_seq FROM receipts_head").fetchone() == (0, 0)
    finally:
        conn.close()
    assert event["seq"] == 1


def test_final_month_open_permission_error_is_normalized(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    name = next(instance_dir.glob("*.jsonl")).name
    if receipts._is_windows():
        original_secure_open = receipts._open_secure_file_at

        def deny_final_entry(directory, child_name, flags, mode=0o600):
            if child_name == name:
                raise PermissionError("denied")
            return original_secure_open(directory, child_name, flags, mode)

        monkeypatch.setattr(receipts, "_open_secure_file_at", deny_final_entry)
    else:
        original_os_open = receipts.os.open

        def deny_final_entry(path, *args, **kwargs):
            if Path(path).name == name:
                raise PermissionError("denied")
            return original_os_open(path, *args, **kwargs)

        monkeypatch.setattr(receipts.os, "open", deny_final_entry)
    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        with receipts._open_month_fd(instance_dir, name):
            pass


def test_exclusive_month_create_permission_error_is_normalized(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-06-30T12:00:00Z"
    )
    if receipts._is_windows():
        original_secure_open = receipts._open_secure_file_at

        def deny_create(directory, _name, flags, mode=0o600):
            if flags & os.O_CREAT:
                raise PermissionError("denied")
            return original_secure_open(directory, _name, flags, mode)

        monkeypatch.setattr(receipts, "_open_secure_file_at", deny_create)
    else:
        original_os_open = receipts.os.open

        def deny_create(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                raise PermissionError("denied")
            return original_os_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(receipts.os, "open", deny_create)
    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2026-07-01T00:00:00Z"
        )


def test_yielded_month_io_error_is_normalized_and_receipt_errors_are_preserved(vault: Path) -> None:
    event = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    instance_dir = vault / "Knowledge Base" / "_Governance" / "events" / event["instance_id"]
    name = next(instance_dir.glob("*.jsonl")).name

    with pytest.raises(receipts.ReceiptError, match="evidence path"):
        with receipts._open_month_fd(instance_dir, name):
            raise OSError("injected read failure")
    with pytest.raises(receipts.ReceiptError, match="already content-free"):
        with receipts._open_month_fd(instance_dir, name):
            raise receipts.ReceiptError("already content-free")


# ---------------------------------------------------------------------------
# Governed deletion/recovery lifecycle (OpenSpec tasks 3.1-3.2)
# ---------------------------------------------------------------------------


def test_governed_file_delete_records_lifecycle_before_terminal_and_keeps_lineage(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Notes/Insights/governed-delete.md"
    target = vault / rel
    plaintext = "---\ntags: [secret]\n---\n# Never in evidence\nprivate body\n"
    target.write_text(plaintext, encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/governed-delete.md")

    with library_scope():
        result = delete_file.delete_file(vault, path=rel, confirm=True)

    records = _receipt_records(vault)
    phases = [(item["event_type"], item["phase"]) for item in records]
    intent_index = phases.index(("critical", "intent"))
    deletion_index = phases.index(("deletion", "recorded"))
    terminal_index = phases.index(("critical", "committed"))
    assert intent_index < deletion_index < terminal_index
    assert plaintext not in json.dumps(records)
    assert (vault / result.trash_path).read_text(encoding="utf-8") == plaintext
    tombstones = list(
        (vault / "Knowledge Base" / "_Governance" / "deletion-tombstones").glob("*.json")
    )
    assert len(tombstones) == 1
    assert json.loads(tombstones[0].read_text(encoding="utf-8"))["state"] == "committed"


def test_delete_and_recovery_keep_the_warm_private_identity_inventory_current(vault):
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/identity-lifecycle.md"
    (vault / rel).write_text("---\ntype: insight\nstatus: draft\n---\n# Governed lifecycle\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/identity-lifecycle.md")
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    reserved_paths._baseline_identity_catalogue(vault)
    with reserved_paths._identity_coordination_scope(vault) as before_delete:
        pass

    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    with reserved_paths._identity_coordination_scope(vault) as after_delete:
        assert after_delete != before_delete
    assert reserved_paths.identity_catalogue_ready(vault)
    tombstones = lifecycle._tombstone_root(vault)
    (marker,) = tombstones.glob("*.json")
    marker_identity = reserved_paths._lstat_identity(marker)
    inventory = reserved_paths._published_identity_catalogue(vault)
    assert inventory.descriptor_for(reserved_paths._lstat_identity(tombstones)) == "governance-tree"
    assert inventory.descriptor_for(marker_identity) == "governance-tree"

    with library_scope():
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    with reserved_paths._identity_coordination_scope(vault) as after_recovery:
        assert after_recovery != after_delete
    assert reserved_paths.identity_catalogue_ready(vault)
    inventory = reserved_paths._published_identity_catalogue(vault)
    assert inventory.descriptor_for(reserved_paths._lstat_identity(lifecycle._recovery_root(vault))) == "governance-tree"
    assert reserved_paths._identity_key(marker_identity) not in inventory.identities
    assert (vault / rel).exists()


@pytest.mark.parametrize("changed", ["destination", "temporary"])
def test_lifecycle_replacement_preserves_the_file_changed_during_staging(vault, monkeypatch, changed):
    from evermatter import held_fs
    from evermatter.governance import lifecycle

    root = lifecycle._tombstone_root(vault)
    root.mkdir(parents=True)
    marker = root / "marker.json"
    original = b'{"state":"pending"}\n'
    marker.write_bytes(original)
    newer = b'{"state":"resolved by another writer"}\n'
    install = held_fs.install_temporary
    edited = None

    def edit_after_staging(*args, **kwargs):
        nonlocal edited
        temporary = next(path for path in root.iterdir() if path != marker)
        edited = marker if changed == "destination" else temporary
        edited.write_bytes(newer)
        return install(*args, **kwargs)

    monkeypatch.setattr(held_fs, "install_temporary", edit_after_staging)
    with pytest.raises(lifecycle.LifecycleError, match="LIFECYCLE_PATH_UNSAFE"):
        lifecycle._write_durable_json(vault, marker, {"state": "committed"})
    assert edited is not None
    assert edited.read_bytes() == newer
    if changed == "destination":
        assert list(root.iterdir()) == [marker]
    else:
        assert marker.read_bytes() == original



def test_a_busy_lifecycle_domain_refuses_a_marker_write_as_a_lifecycle_error(vault, monkeypatch, tmp_path):
    """Delete and recovery roll back on a LifecycleError; a busy domain escaping as another type
    skipped that rollback and left the marker's temporary file in the governance tree."""
    from evermatter.governance import lifecycle

    root = lifecycle._tombstone_root(vault)
    root.mkdir(parents=True)
    marker = root / "marker.json"
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "lease-state"),
        mutation_timeout_seconds=0.3, mutation_poll_interval_seconds=0.01,
    )
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    inside, release = threading.Event(), threading.Event()

    def hold_domain():
        with manager.reserved_identity_guard(vault, domains={"governance-tree"}, exclusive=False):
            inside.set()
            release.wait(5)

    holder = threading.Thread(target=hold_domain, daemon=True)
    holder.start()
    try:
        assert inside.wait(5)
        with pytest.raises(lifecycle.LifecycleError) as refused:
            lifecycle._write_durable_json(vault, marker, {"state": "committed"})
    finally:
        release.set()
        holder.join(5)

    assert refused.value.code == "MUTATION_BUSY"
    assert refused.value.details["retry_after_ms"] > 0
    assert list(root.iterdir()) == []


def test_a_delete_refused_by_a_busy_lifecycle_domain_tells_the_client_when_to_retry(
    vault, monkeypatch, tmp_path
):
    """A client answers a busy domain by waiting `retry_after_ms`; the delete refusal dropped that
    and the committed=false flag, leaving "MUTATION_BUSY: ..." text with nothing to retry on."""
    from evermatter import commands
    from evermatter.cli_ops import OpError, error_dict
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/busy-delete.md"
    (vault / rel).write_text("---\ntype: insight\nstatus: draft\n---\n# Busy delete\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/busy-delete.md")
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    reserved_paths._baseline_identity_catalogue(vault)  # warm, so only the marker write needs the domain
    lifecycle._tombstone_root(vault).mkdir(parents=True)
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "lease-state"),
        mutation_timeout_seconds=0.3, mutation_poll_interval_seconds=0.01,
    )
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    inside, release = threading.Event(), threading.Event()

    def hold_domain():
        with manager.reserved_identity_guard(vault, domains={"governance-tree"}, exclusive=False):
            inside.set()
            release.wait(5)

    holder = threading.Thread(target=hold_domain, daemon=True)
    holder.start()
    try:
        assert inside.wait(5)
        with library_scope(), pytest.raises(OpError) as refused:
            commands.op_delete(vault, path=rel, confirm=True)
    finally:
        release.set()
        holder.join(5)

    answer = error_dict(refused.value)
    assert answer["code"] == "MUTATION_BUSY"
    assert answer["retry_after_ms"] > 0
    assert answer["committed"] is False
    assert (vault / rel).exists()


def test_a_delete_refused_busy_at_its_rename_tells_the_client_when_to_retry(vault, monkeypatch):
    """The rename step takes every identity domain, and its conversion dropped the busy details that
    the marker write already kept, so a refusal there reached the client as plain text."""
    from evermatter import commands
    from evermatter.cli_ops import OpError, error_dict
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/busy-rename.md"
    (vault / rel).write_text("---\ntype: insight\nstatus: draft\n---\n# Busy rename\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/busy-rename.md")
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    lifecycle._tombstone_root(vault).mkdir(parents=True)

    def busy_move(*_args, **_kwargs):
        raise OpError("MUTATION_BUSY", "identity domain busy", details={"retry_after_ms": 250, "committed": False})

    monkeypatch.setattr(reserved_paths, "move_generic_path", busy_move)
    with library_scope(), pytest.raises(OpError) as refused:
        commands.op_delete(vault, path=rel, confirm=True)

    answer = error_dict(refused.value)
    assert answer["code"] == "MUTATION_BUSY"
    assert answer["retry_after_ms"] == 250
    assert answer["committed"] is False
    assert (vault / rel).exists()


def test_lifecycle_removal_preserves_an_in_place_marker_update(vault, monkeypatch):
    from evermatter import held_fs
    from evermatter.governance import lifecycle

    root = lifecycle._tombstone_root(vault)
    root.mkdir(parents=True)
    marker = root / "marker.json"
    marker.write_bytes(b'{"state":"pending"}\n')
    identity = reserved_paths._lstat_identity(marker)
    newer = b'{"state":"updated during the removal wait"}\n'
    name_change = lifecycle._lifecycle_name_change

    @contextmanager
    def update_before_admission(vault_root, unchanged):
        with (
            held_fs.acquire(vault).require() as filesystem,
            filesystem.parent(root.relative_to(vault).as_posix()).require() as parent,
            filesystem.file(parent, marker.name, access="write").require() as current,
        ):
            filesystem.write(current, newer).require()
        with name_change(vault_root, unchanged):
            yield

    monkeypatch.setattr(lifecycle, "_lifecycle_name_change", update_before_admission)
    with pytest.raises(lifecycle.LifecycleError, match="LIFECYCLE_PATH_UNSAFE"):
        lifecycle._unlink_durable(vault, marker)
    assert marker.read_bytes() == newer
    assert reserved_paths._lstat_identity(marker) == identity


@pytest.mark.skipif(os.name == "nt", reason="POSIX ancestor rename while a descendant handle is open")
def test_lifecycle_removal_preserves_markers_when_an_ancestor_is_exchanged(vault, monkeypatch):
    from evermatter.governance import lifecycle

    root = lifecycle._tombstone_root(vault)
    root.mkdir(parents=True)
    marker = root / "marker.json"
    marker.write_bytes(b'{"state":"original"}\n')
    displaced = root.parent.with_name("displaced-governance")
    replacement = b'{"state":"replacement"}\n'
    name_change = lifecycle._lifecycle_name_change

    @contextmanager
    def exchange_ancestor_after_open(vault_root, unchanged):
        with name_change(vault_root, unchanged):
            root.parent.rename(displaced)
            root.mkdir(parents=True)
            marker.write_bytes(replacement)
            yield

    monkeypatch.setattr(lifecycle, "_lifecycle_name_change", exchange_ancestor_after_open)
    with pytest.raises(lifecycle.LifecycleError, match="LIFECYCLE_PATH_UNSAFE"):
        lifecycle._unlink_durable(vault, marker)
    assert marker.read_bytes() == replacement
    assert (displaced / root.name / marker.name).read_bytes() == b'{"state":"original"}\n'


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink exchange during directory creation")
def test_lifecycle_directory_creation_refuses_a_redirected_ancestor(vault, tmp_path, monkeypatch):
    from evermatter.governance import lifecycle

    tombstones = lifecycle._tombstone_root(vault)
    tombstones.mkdir(parents=True)
    outside = tmp_path / "outside-lifecycle"
    outside.mkdir()
    name_change = lifecycle._lifecycle_name_change

    @contextmanager
    def redirect_missing_directory_parent(vault_root, unchanged):
        with name_change(vault_root, unchanged):
            tombstones.rmdir()
            tombstones.symlink_to(outside, target_is_directory=True)
            yield

    monkeypatch.setattr(lifecycle, "_lifecycle_name_change", redirect_missing_directory_parent)
    with pytest.raises(lifecycle.LifecycleError, match="LIFECYCLE_PATH_UNSAFE"):
        lifecycle._validated_operational_directory(vault, lifecycle._recovery_root(vault), create=True)
    assert not list(outside.iterdir())


def _write_restriction_shape(vault: Path, pattern: str, *, shape: str) -> None:
    """Write the SAME restriction two ways, so lifecycle can be diffed on them.

    `ceiling_zero` authors a rule that closes the scope to the one audience it
    names. `default_deny` declares the scope closed to every audience no rule
    names — and names no rule at all. A declaration restricts at least as much
    as the rule does, so every subsystem that asks "is this item restricted?"
    owes the same answer to both.
    """
    governance = vault / "Knowledge Base" / "_Governance"
    scope = governance / "scopes" / "lifecycle.yaml"
    rule = governance / "rules" / "lifecycle.yaml"
    scope.parent.mkdir(parents=True, exist_ok=True)
    rule.parent.mkdir(parents=True, exist_ok=True)
    scope.write_text(
        f'governance_version: 1\nid: {_LIFECYCLE_SCOPE}\npaths: ["{pattern}"]\n'
        + ("default_deny: true\n" if shape == "default_deny" else ""),
        encoding="utf-8",
    )
    if shape == "ceiling_zero":
        rule.write_text(
            f"governance_version: 1\nid: {_LIFECYCLE_RULE}\n"
            f'scope_ids: ["{_LIFECYCLE_SCOPE}"]\naudience: external\nceiling: 0\n',
            encoding="utf-8",
        )
    elif rule.exists():
        rule.unlink()
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()


_RESTRICTION_SHAPES = pytest.mark.parametrize(
    "shape", ["ceiling_zero", "default_deny"]
)


@_RESTRICTION_SHAPES
def test_deleting_a_restricted_item_tombstones_it_however_the_restriction_is_written(
    vault: Path, shape: str
) -> None:
    """A governed delete leaves a tombstone; an ungoverned one does not.

    Classify a `default_deny`-only item as ungoverned and `begin_deletion`
    takes the ungoverned branch: no tombstone, so `is_tombstoned` is False
    forever and the reference gate (`egress._ArtifactReferenceGate._permits`)
    can no longer withhold a path that no longer exists — a permitted note's
    wikilink to it renders in the clear. It also removes governed material with
    no `governed_delete` audit record.
    """
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/restricted-delete.md"
    (vault / rel).write_text(
        "---\ntype: insight\n---\n# Restricted\nprivate body\n", encoding="utf-8"
    )
    _write_restriction_shape(vault, "Notes/Insights/restricted-delete.md", shape=shape)

    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)

    tombstones = list(
        (vault / "Knowledge Base" / "_Governance" / "deletion-tombstones").glob("*.json")
    )
    assert len(tombstones) == 1
    assert lifecycle.is_tombstoned(vault, rel) is True
    assert any(item["event_type"] == "deletion" for item in _receipt_records(vault))


@_RESTRICTION_SHAPES
def test_a_tombstoned_path_stays_withheld_after_the_policy_is_removed(
    vault: Path, shape: str
) -> None:
    """The tombstone is what survives the item. Without it the path is
    published the moment the governance tree stops matching it."""
    rel = "Knowledge Base/Notes/Insights/restricted-stale.md"
    body = "---\ntype: insight\n---\n# Restricted stale\n"
    (vault / rel).write_text(body, encoding="utf-8")
    _write_restriction_shape(vault, "Notes/Insights/restricted-stale.md", shape=shape)
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    if (governance / "rules").exists():
        shutil.rmtree(governance / "rules")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()

    assert egress.annotate_page(vault, {"path": rel, "body": body}) is None
    assert egress.release_level_for(vault, rel) is None


@_RESTRICTION_SHAPES
def test_restoring_a_restricted_item_is_governed_however_the_restriction_is_written(
    vault: Path, shape: str
) -> None:
    """`_is_governed_for_restore` decides on its own whenever the deletion left
    no committed lineage — here the item was deleted before the policy existed,
    so the restore is the first governed step and must be receipted."""
    rel = "Knowledge Base/Notes/Insights/restricted-restore.md"
    (vault / rel).write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Restore me\n", encoding="utf-8"
    )
    deleted = delete_file.delete_file(vault, path=rel, confirm=True)
    assert not any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    _write_restriction_shape(vault, "Notes/Insights/restricted-restore.md", shape=shape)

    with library_scope():
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert any(item["event_type"] == "recovery" for item in _receipt_records(vault))


def test_tombstone_suppresses_stale_page_before_empty_policy_and_not_same_hash_sibling(
    vault: Path,
) -> None:
    doomed_rel = "Knowledge Base/Notes/Insights/doomed.md"
    sibling_rel = "Knowledge Base/Notes/Insights/sibling.md"
    body = "---\ntype: insight\n---\n# Identical\n"
    (vault / doomed_rel).write_text(body, encoding="utf-8")
    (vault / sibling_rel).write_text(body, encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/doomed.md")
    with library_scope():
        delete_file.delete_file(vault, path=doomed_rel, confirm=True)
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()

    assert egress.annotate_page(vault, {"path": doomed_rel, "body": body}) is None
    assert egress.annotate_page(vault, {"path": sibling_rel, "body": body}) == {
        "path": sibling_rel,
        "body": body,
    }
    assert egress.release_level_for(vault, doomed_rel) is None


def test_recovery_uses_committed_deletion_lineage_after_policy_disappears(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Notes/Insights/recover-lineage.md"
    target = vault / rel
    target.write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Restore me\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Insights/recover-lineage.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )

    assert recovered.restored_path == rel
    assert target.exists()
    phases = [(item["event_type"], item["phase"]) for item in _receipt_records(vault)]
    recovery_index = phases.index(("recovery", "recorded"))
    recovery_terminal = max(
        index for index, item in enumerate(phases) if item == ("critical", "committed")
    )
    assert recovery_index < recovery_terminal
    assert not list(
        (governance / "deletion-tombstones").glob("*.json")
    )


def test_governed_directory_over_receipt_bound_refuses_before_any_evidence_or_move(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Scratch/too-many"
    root = vault / rel
    root.mkdir(parents=True)
    for index in range(receipts.MAX_OUTCOMES + 1):
        (root / f"{index:03}.md").write_text(f"# {index}\n", encoding="utf-8")
    _write_restricting_policy(vault, "Scratch/too-many/**")

    with library_scope(), pytest.raises(delete_directory.DeleteDirectoryError) as error:
        delete_directory.delete_directory(
            vault, path=rel, confirm=True, recursive=True, force_orphan=True
        )

    assert error.value.code == "GOVERNED_BATCH_LIMIT"
    assert root.exists()
    assert _receipt_records(vault) == []
    assert not (
        vault / "Knowledge Base" / "_Governance" / "deletion-tombstones"
    ).exists()


@pytest.mark.parametrize(
    "rel,kind",
    [
        ("Knowledge Base", "directory"),
        ("Knowledge Base/_Governance", "directory"),
        ("Knowledge Base/_Governance/events", "directory"),
        ("Knowledge Base/_Governance/deletion-tombstones/pending.json", "file"),
    ],
)
def test_lifecycle_refuses_operational_state_and_every_ancestor(
    vault: Path, rel: str, kind: str
) -> None:
    target = vault / rel
    if kind == "file":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n", encoding="utf-8")

        def invoke() -> object:
            return delete_file.delete_file(vault, path=rel, confirm=True)

        error_type = delete_file.DeleteFileError
    else:
        target.mkdir(parents=True, exist_ok=True)

        def invoke() -> object:
            return delete_directory.delete_directory(
                vault,
                path=rel,
                confirm=True,
                recursive=True,
                force_orphan=True,
                allow_curated=True,
            )

        error_type = delete_directory.DeleteDirectoryError

    with pytest.raises(error_type) as error:
        invoke()

    expected = "RESERVED_PATH" if kind == "file" else "GOVERNANCE_STATE_PROTECTED"
    assert error.value.code == expected
    assert target.exists()


def test_recovery_terminal_crash_is_finalized_from_marker_without_replaying_move(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/recovery-crash.md"
    target = vault / rel
    target.write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Restore once\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Insights/recovery-crash.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    def crash(point: str) -> None:
        if point == "recovery_terminal":
            raise RuntimeError("simulated crash")

    monkeypatch.setattr(lifecycle, "_checkpoint", crash)
    with library_scope(), pytest.raises(RuntimeError, match="simulated crash"):
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)
    assert target.exists()
    before = _semantic_snapshot(vault)

    preview = lifecycle.reconcile(vault, dry_run=True)

    assert _semantic_snapshot(vault) == before
    assert preview["repairs"] == [{"kind": "recovery_finalize", "event_id": preview["repairs"][0]["event_id"]}]
    monkeypatch.setattr(lifecycle, "_checkpoint", lambda _point: None)
    with library_scope():
        applied = lifecycle.reconcile(vault, dry_run=False)
    assert applied["repairs"] == preview["repairs"]
    assert target.exists()
    assert not list(
        (vault / "Knowledge Base" / "_Governance" / "deletion-tombstones").glob("*.json")
    )


def test_direct_residue_probe_blocks_terminal_even_when_fanout_claims_success(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import index_sync
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/stale-row.md"
    target = vault / rel
    target.write_text("# Indexed secret\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/stale-row.md")
    state_paths.ensure_vault_state_dir(vault)
    lexical = lexstore.lexical_path(vault)
    conn = sqlite3.connect(lexical)
    conn.execute("CREATE TABLE pages(path TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE semantic_units(parent_path TEXT)")
    conn.execute("INSERT INTO pages(path) VALUES (?)", (rel,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        index_sync,
        "delete_after_remove",
        lambda _vault, paths: index_sync.observed_delete_report(paths, degraded=False),
    )

    with library_scope():
        result = delete_file.delete_file(vault, path=rel, confirm=True)

    assert any("remains tombstoned" in warning for warning in result.warnings)
    records = _receipt_records(vault)
    assert not any(item["event_type"] == "deletion" for item in records)
    assert not any(item["phase"] == "committed" for item in records)
    assert egress.annotate_page(vault, {"path": rel, "body": "stale"}) is None
    conn = sqlite3.connect(lexical)
    conn.execute("DELETE FROM pages WHERE path = ?", (rel,))
    conn.commit()
    conn.close()

    preview = lifecycle.reconcile(vault, dry_run=True)
    assert preview["repairs"][0]["kind"] == "deletion_commit"
    with library_scope():
        lifecycle.reconcile(vault, dry_run=False)
    phases = [(item["event_type"], item["phase"]) for item in _receipt_records(vault)]
    assert phases.index(("deletion", "recorded")) < phases.index(("critical", "committed"))


@pytest.mark.parametrize(
    ("component", "sidecar", "schema", "insert"),
    [
        (
            "lexical",
            ".lexical.sqlite",
            "CREATE TABLE pages(path TEXT); CREATE TABLE semantic_units(parent_path TEXT)",
            "INSERT INTO pages(path) VALUES (?)",
        ),
        (
            "semantic_units",
            ".lexical.sqlite",
            "CREATE TABLE pages(path TEXT); CREATE TABLE semantic_units(parent_path TEXT)",
            "INSERT INTO semantic_units(parent_path) VALUES (?)",
        ),
        (
            "refs",
            ".refs.sqlite",
            "CREATE TABLE identities(path TEXT)",
            "INSERT INTO identities(path) VALUES (?)",
        ),
        (
            "graph",
            ".graph.sqlite",
            "CREATE TABLE graph_nodes(path TEXT); CREATE TABLE graph_parent_refs(path TEXT); "
            "CREATE TABLE graph_edges(source_path TEXT)",
            "INSERT INTO graph_nodes(path) VALUES (?)",
        ),
        (
            "embeddings",
            ".embeddings.sqlite",
            "CREATE TABLE chunks(file_path TEXT); CREATE TABLE semantic_unit_vectors(parent_path TEXT)",
            "INSERT INTO chunks(file_path) VALUES (?)",
        ),
        (
            "clip",
            ".clip.sqlite",
            "CREATE TABLE images(file_path TEXT)",
            "INSERT INTO images(file_path) VALUES (?)",
        ),
    ],
)
def test_direct_residue_probes_each_low_level_sidecar(
    vault: Path,
    component: str,
    sidecar: str,
    schema: str,
    insert: str,
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/probe.md"
    item = lifecycle.ManifestItem(rel, "Knowledge Base/_trash/probe.md", "a" * 64, 1, "file", f"sha256:{'a' * 64}")
    state_paths.ensure_vault_state_dir(vault)
    database = _low_level_sidecar_path(vault, component)
    assert database.name == sidecar
    conn = sqlite3.connect(database)
    conn.executescript(schema)
    conn.execute(insert, (rel,))
    conn.commit()
    conn.close()

    assert lifecycle.direct_residue(vault, (item,))[component] is True


def test_direct_residue_probes_scene_frame_files(vault: Path) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Evidence/Video/probe.mp4"
    frame_dir = vault / f"{rel}.frames"
    frame_dir.mkdir(parents=True)
    (frame_dir / "scene-001-t0ms.jpg").write_bytes(b"frame")
    item = lifecycle.ManifestItem(rel, "Knowledge Base/_trash/probe.mp4", "a" * 64, 1, "file", f"sha256:{'a' * 64}")

    assert lifecycle.direct_residue(vault, (item,))["scene"] is True


def test_atomic_delete_refuses_cross_device_before_moving_content(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/cross-device.md"
    target = vault / rel
    target.write_text("# Same device only\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/cross-device.md")
    devices = iter((10, 11))
    monkeypatch.setattr(lifecycle, "_device", lambda _path: next(devices))

    with library_scope(), pytest.raises(delete_file.DeleteFileError) as error:
        delete_file.delete_file(vault, path=rel, confirm=True)

    assert error.value.code == "CROSS_DEVICE_MOVE"
    assert target.exists()
    assert not list(
        (vault / "Knowledge Base" / "_Governance" / "deletion-tombstones").glob("*.json")
    )
    assert [(item["event_type"], item["phase"]) for item in _receipt_records(vault)] == [
        ("critical", "intent"),
        ("critical", "aborted"),
    ]


def test_directory_census_drift_after_tombstone_refuses_atomic_move(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Scratch/census-drift"
    root = vault / rel
    root.mkdir(parents=True)
    (root / "captured.md").write_text("# captured\n", encoding="utf-8")
    _write_restricting_policy(vault, "Scratch/census-drift/**")

    def drift(point: str) -> None:
        if point == "deletion_tombstone":
            (root / "late.md").write_text("# late\n", encoding="utf-8")

    monkeypatch.setattr(lifecycle, "_checkpoint", drift)
    with library_scope(), pytest.raises(delete_directory.DeleteDirectoryError) as error:
        delete_directory.delete_directory(
            vault,
            path=rel,
            confirm=True,
            recursive=True,
            force_orphan=True,
        )

    assert error.value.code == "LIFECYCLE_CENSUS_DRIFT"
    assert (root / "captured.md").exists()
    assert (root / "late.md").exists()


def test_tombstone_gates_registered_and_explicit_routes_without_policy(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Notes/Insights/all-routes.md"
    target = vault / rel
    target.write_text("# stale derivative\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/all-routes.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()

    hit = SimpleNamespace(path=rel, parent_path="", graph_provenance=None)
    assert egress.annotate_hits(vault, [hit]).hits == []
    graph = {"seeds": [{"path": rel}], "nodes": [{"path": rel}], "edges": []}
    assert egress.guard_graph_context(vault, graph)["nodes"] == []
    assert egress.annotate_dataset(vault, {"path": rel}, representation="rows") is None
    assert egress.filter_withheld_entries(vault, [{"path": rel}]) == []
    assert egress.release_allows_download(vault, rel) is False
    assert egress.release_allows_frames(vault, rel) is False
    assert egress.redact_withheld_references(vault, f"read {rel}") == "read [unavailable]"


def test_selector_tombstone_coverage_mutation_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = ("maintain_memory", "mode")
    monkeypatch.delitem(egress._SELECTOR_TOMBSTONE_ADAPTERS[key], "audit")

    with pytest.raises(RuntimeError, match="TOMBSTONE_GATE_MISSING"):
        egress.assert_tombstone_coverage()


def test_repeat_delete_recover_delete_cycles_have_distinct_persisted_identity(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Notes/Insights/repeat-cycle.md"
    target = vault / rel
    target.write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Repeat cycle\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Insights/repeat-cycle.md")

    with library_scope():
        first = delete_file.delete_file(vault, path=rel, confirm=True)
        recover_from_trash.recover_from_trash(vault, trash_path=first.trash_path)
        delete_file.delete_file(vault, path=rel, confirm=True)

    deletion_records = [
        item for item in _receipt_records(vault) if item["event_type"] == "deletion"
    ]
    assert len(deletion_records) == 2
    assert deletion_records[0]["event_id"] != deletion_records[1]["event_id"]
    assert deletion_records[0]["causation_id"] != deletion_records[1]["causation_id"]


def test_governed_delete_retains_tombstone_when_graph_failure_handle_is_returned(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/failed-graph-delete.md"
    target = vault / rel
    target.write_text("---\ntype: insight\nstatus: draft\n---\n# Hold evidence\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/failed-graph-delete.md")
    failed = index_sync.IndexSyncReport(
        "delete",
        (rel,),
        (rel,),
        (index_sync.IndexComponentOutcome("epistemic_graph", "failed", "graph_handle_failed"),),
    )
    monkeypatch.setattr(index_sync, "delete_after_remove", lambda *_args, **_kwargs: failed)

    with library_scope():
        result = delete_file.delete_file(vault, path=rel, confirm=True)

    assert any("remains tombstoned" in warning for warning in result.warnings)
    markers = list((vault / "Knowledge Base/_Governance/deletion-tombstones").glob("*.json"))
    assert len(markers) == 1
    assert json.loads(markers[0].read_text(encoding="utf-8"))["state"] == "pending"
    assert not any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    assert lifecycle.is_tombstoned(vault, rel)


def test_governed_recovery_retains_markers_when_graph_failure_handle_is_returned(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = "Knowledge Base/Notes/Insights/failed-graph-recovery.md"
    target = vault / rel
    target.write_text("---\ntype: insight\nstatus: draft\n---\n# Hold recovery evidence\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/failed-graph-recovery.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
    failed = index_sync.IndexSyncReport(
        "upsert",
        (rel,),
        (rel,),
        (index_sync.IndexComponentOutcome("epistemic_graph", "failed", "graph_handle_failed"),),
    )
    monkeypatch.setattr(index_sync, "upsert_after_write", lambda *_args, **_kwargs: failed)

    with library_scope():
        result = recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert target.exists()
    assert any("remains tombstoned" in warning for warning in result.warnings)
    tombstones = list((vault / "Knowledge Base/_Governance/deletion-tombstones").glob("*.json"))
    recovery = list((vault / "Knowledge Base/_Governance/deletion-tombstones/recovery").glob("*.json"))
    assert len(tombstones) == 1
    assert len(recovery) == 1
    assert not any(item["event_type"] == "recovery" for item in _receipt_records(vault))


def _coerce_legacy_void_index_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the production fan-out's legacy void-callback adaptation."""
    from evermatter import (
        claims,
        deferred_index,
        epistemic_graph,
        graph_sync,
        lexstore,
        memory_refs,
    )

    checkpoint = graph_sync.GraphSyncCheckpoint.create(
        generation=1,
        mutation_id="a" * 24,
        paths=(),
        created_paths=(),
        scope="full",
    )
    monkeypatch.setattr(index_sync, "publish_corpus_delta", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(lexstore, "delete_after_remove", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(lexstore, "upsert_after_write", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(memory_refs, "delete_after_remove", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(memory_refs, "upsert_after_write", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(claims, "delete_after_remove", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        deferred_index, "clear_semantic_receipts", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        epistemic_graph,
        "upsert_after_write",
        lambda *_args, **_kwargs: epistemic_graph.GraphDispatchResult(
            "registered", "graph_rebuild_registered", checkpoint
        ),
    )


def test_governed_delete_keeps_tombstone_for_legacy_void_index_callbacks(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/unverified-legacy-delete.md"
    target = vault / rel
    target.write_text("---\ntype: insight\nstatus: draft\n---\n# Hold evidence\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/unverified-legacy-delete.md")
    _coerce_legacy_void_index_callbacks(monkeypatch)

    with library_scope():
        result = delete_file.delete_file(vault, path=rel, confirm=True)

    assert any("remains tombstoned" in warning for warning in result.warnings)
    assert result.index is not None
    assert any(item["code"] == "accepted_unverified" for item in result.index["components"])
    assert {
        (item["outcome"], item["code"])
        for item in result.index["components"]
    } >= {("registered", "graph_rebuild_registered")}
    assert not any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    assert lifecycle.is_tombstoned(vault, rel)


def test_governed_recovery_keeps_markers_for_legacy_void_index_callbacks(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = "Knowledge Base/Notes/Insights/unverified-legacy-recovery.md"
    target = vault / rel
    target.write_text("---\ntype: insight\nstatus: draft\n---\n# Hold recovery\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/unverified-legacy-recovery.md")
    monkeypatch.setattr(
        index_sync,
        "delete_after_remove",
        lambda *_args, **_kwargs: index_sync.IndexSyncReport(
            "delete",
            (rel,),
            (rel,),
            (index_sync.IndexComponentOutcome("epistemic_graph", "registered", "graph_rebuild_registered"),),
        ),
    )
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
    assert any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    _coerce_legacy_void_index_callbacks(monkeypatch)

    with library_scope():
        result = recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert target.exists()
    assert any("remains tombstoned" in warning for warning in result.warnings)
    assert result.index is not None
    assert any(item["code"] == "accepted_unverified" for item in result.index["components"])
    assert {
        (item["outcome"], item["code"])
        for item in result.index["components"]
    } >= {("registered", "graph_rebuild_registered")}
    tombstones = list((vault / "Knowledge Base/_Governance/deletion-tombstones").glob("*.json"))
    recovery = list((vault / "Knowledge Base/_Governance/deletion-tombstones/recovery").glob("*.json"))
    assert len(tombstones) == 1
    assert len(recovery) == 1
    assert not any(item["event_type"] == "recovery" for item in _receipt_records(vault))


def test_index_report_exactness_requires_closed_accepted_codes() -> None:
    from evermatter.governance import lifecycle

    assert lifecycle._index_report_is_exact(
        {
            "components": [
                {"outcome": "registered", "code": "graph_rebuild_registered"},
                {"outcome": "accepted", "code": "no_eligible_paths"},
            ],
            "paths_truncated": False,
            "reconcile_required": False,
        }
    )
    assert lifecycle._index_report_is_exact(
        {
            "components": [],
            "derived_work": "not_required",
            "paths_truncated": False,
            "reconcile_required": False,
        }
    )
    assert not lifecycle._index_report_is_exact(
        {
            "components": [{"outcome": "accepted", "code": "accepted_unverified"}],
            "paths_truncated": False,
            "reconcile_required": False,
        }
    )
    assert not lifecycle._index_report_is_exact(
        {
            "components": [{"outcome": "accepted", "code": "opaque_acceptance"}],
            "paths_truncated": False,
            "reconcile_required": False,
        }
    )


def test_same_cycle_retry_reuses_persisted_operation_identity(vault: Path) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/retry-cycle.md"
    (vault / rel).write_text("# Retry same intent\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/retry-cycle.md")
    trash_rel = "Knowledge Base/_trash/2026-07-27/retry-cycle.md"

    first = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)
    second = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)

    assert first.event_id == second.event_id
    assert first.operation_nonce == second.operation_nonce
    intents = [item for item in _receipt_records(vault) if item["phase"] == "intent"]
    assert len(intents) == 1


def test_a_retry_after_an_aborted_delete_starts_a_new_operation(vault: Path) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/retry-after-abort.md"
    (vault / rel).write_text("# Retry after an abort\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/retry-after-abort.md")
    trash_rel = "Knowledge Base/_trash/2026-07-27/retry-after-abort.md"

    first = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)
    receipts.abort_event(vault, first.event_id)
    second = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)

    assert second.event_id != first.event_id
    assert second.operation_nonce != first.operation_nonce


def test_an_attempt_that_ends_while_the_history_is_read_is_not_reused(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/retry-beside-another.md"
    (vault / rel).write_text("# Retry beside another\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/retry-beside-another.md")
    trash_rel = "Knowledge Base/_trash/2026-07-27/retry-beside-another.md"
    first = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)
    receipts.abort_event(vault, first.event_id)

    read = receipts.records_naming
    others: list[str] = []

    def read_beside_another(*args, **kwargs):
        found = read(*args, **kwargs)
        if not others:
            others.append("")
            other = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)
            receipts.abort_event(vault, other.event_id)
            others[0] = other.event_id
        return found

    monkeypatch.setattr(receipts, "records_naming", read_beside_another)
    retried = lifecycle.begin_deletion(vault, source_rel=rel, trash_rel=trash_rel)

    assert others[0] and retried.event_id not in {first.event_id, others[0]}


@pytest.mark.parametrize(
    ("crash_point", "expected_terminal"),
    [
        ("deletion_intent", "aborted"),
        ("deletion_tombstone", "aborted"),
        ("deletion_moved", "committed"),
        ("deletion_record", "committed"),
        ("deletion_terminal", "committed"),
    ],
)
def test_deletion_crash_windows_reconcile_once_in_receipt_order(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_point: str,
    expected_terminal: str,
) -> None:
    from evermatter.governance import lifecycle

    rel = f"Knowledge Base/Notes/Insights/crash-{crash_point}.md"
    (vault / rel).write_text("# Crash-safe\n", encoding="utf-8")
    _write_restricting_policy(vault, f"Notes/Insights/crash-{crash_point}.md")

    def crash(point: str) -> None:
        if point == crash_point:
            raise RuntimeError("simulated lifecycle crash")

    monkeypatch.setattr(lifecycle, "_checkpoint", crash)
    with library_scope(), pytest.raises(RuntimeError, match="simulated lifecycle crash"):
        delete_file.delete_file(vault, path=rel, confirm=True)
    monkeypatch.setattr(lifecycle, "_checkpoint", lambda _point: None)

    first = receipts.reconcile(vault, dry_run=False)
    second = receipts.reconcile(vault, dry_run=False)

    records = _receipt_records(vault)
    terminals = [
        item for item in records if item["phase"] in {"committed", "aborted"}
    ]
    assert [item["phase"] for item in terminals] == [expected_terminal]
    lifecycle_records = [item for item in records if item["event_type"] == "deletion"]
    if expected_terminal == "committed":
        assert len(lifecycle_records) == 1
        assert records.index(lifecycle_records[0]) < records.index(terminals[0])
    else:
        assert lifecycle_records == []
    assert second["repairs"] == []
    assert first["repairs"]


@pytest.mark.parametrize(
    ("crash_point", "expected_terminal"),
    [
        ("recovery_intent", "aborted"),
        ("recovery_marker", "aborted"),
        ("recovery_moved", "committed"),
        ("recovery_record", "committed"),
        ("recovery_terminal", "committed"),
    ],
)
def test_recovery_crash_windows_reconcile_without_replaying_restore(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_point: str,
    expected_terminal: str,
) -> None:
    from evermatter.governance import lifecycle

    rel = f"Knowledge Base/Notes/Insights/crash-{crash_point}.md"
    target = vault / rel
    target.write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Recover crash-safe\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, f"Notes/Insights/crash-{crash_point}.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    def crash(point: str) -> None:
        if point == crash_point:
            raise RuntimeError("simulated recovery crash")

    monkeypatch.setattr(lifecycle, "_checkpoint", crash)
    with library_scope(), pytest.raises(RuntimeError, match="simulated recovery crash"):
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)
    monkeypatch.setattr(lifecycle, "_checkpoint", lambda _point: None)

    if crash_point == "recovery_moved":
        # The semantic move happened but derived rebuild did not. The product
        # reconcile route heals ordinary indexes before receipt classification.
        with library_scope():
            first = reconcile_module.reconcile(vault, dry_run=False).receipt_reconcile
    else:
        first = receipts.reconcile(vault, dry_run=False)
    placement_after_first = (target.exists(), (vault / deleted.trash_path).exists())
    second = receipts.reconcile(vault, dry_run=False)

    records = _receipt_records(vault)
    recovery_intents = [
        item
        for item in records
        if item.get("operation") == "governed_recovery" and item["phase"] == "intent"
    ]
    assert len(recovery_intents) == 1
    recovery_terminals = [
        item
        for item in records
        if item.get("causation_id") == recovery_intents[0]["event_id"]
        and item["phase"] in {"committed", "aborted"}
    ]
    assert [item["phase"] for item in recovery_terminals] == [expected_terminal]
    recovery_records = [item for item in records if item["event_type"] == "recovery"]
    if expected_terminal == "committed":
        assert placement_after_first == (True, False)
        assert len(recovery_records) == 1
        assert records.index(recovery_records[0]) < records.index(recovery_terminals[0])
    else:
        assert placement_after_first == (False, True)
        assert recovery_records == []
    assert (target.exists(), (vault / deleted.trash_path).exists()) == placement_after_first
    assert second["repairs"] == []
    assert first["repairs"]


def test_governed_multi_item_directory_delete_and_inverse_recovery(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/governed-tree"
    root = vault / rel
    root.mkdir(parents=True)
    for name in ("one.md", "two.md"):
        (root / name).write_text(
            f"---\ntype: insight\nstatus: draft\n---\n# {name}\n",
            encoding="utf-8",
        )
    _write_restricting_policy(vault, "Notes/Insights/governed-tree/**")

    with library_scope():
        deleted = delete_directory.delete_directory(
            vault, path=rel, confirm=True, recursive=True, force_orphan=True
        )
    deletion = next(
        item for item in _receipt_records(vault) if item["event_type"] == "deletion"
    )
    assert len(deletion["affected_refs"]) == 2
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )

    assert recovered.kind == "directory"
    assert (root / "one.md").exists()
    assert (root / "two.md").exists()
    recovery = next(
        item for item in _receipt_records(vault) if item["event_type"] == "recovery"
    )
    assert len(recovery["affected_refs"]) == 2


def test_hypothetical_restore_frontmatter_can_govern_without_deletion_lineage(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Notes/Insights/newly-governed.md"
    target = vault / rel
    target.write_text(
        "---\ntype: insight\nstatus: draft\ntags: [secret]\n---\n# Later governed\n",
        encoding="utf-8",
    )
    deleted = delete_file.delete_file(vault, path=rel, confirm=True)
    governance = vault / "Knowledge Base" / "_Governance"
    scope = governance / "scopes" / "tagged.yaml"
    rule = governance / "rules" / "tagged.yaml"
    scope.parent.mkdir(parents=True, exist_ok=True)
    rule.parent.mkdir(parents=True, exist_ok=True)
    scope.write_text(
        f"governance_version: 1\nid: {_LIFECYCLE_SCOPE}\ntags: [secret]\n",
        encoding="utf-8",
    )
    rule.write_text(
        f"governance_version: 1\nid: {_LIFECYCLE_RULE}\n"
        f"scope_ids: [\"{_LIFECYCLE_SCOPE}\"]\naudience: external\nceiling: 4\n",
        encoding="utf-8",
    )
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()

    with library_scope():
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert any(item["event_type"] == "recovery" for item in _receipt_records(vault))


def test_explicit_l6_only_material_is_an_ungoverned_lifecycle_noop(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/explicit-l6.md"
    target = vault / rel
    target.write_text("# Full disclosure\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/explicit-l6.md")
    rule = vault / "Knowledge Base" / "_Governance" / "rules" / "lifecycle.yaml"
    rule.write_text(rule.read_text(encoding="utf-8").replace("ceiling: 4", "ceiling: 6"), encoding="utf-8")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()

    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)

    assert _receipt_records(vault) == []
    assert not (
        vault / "Knowledge Base" / "_Governance" / "deletion-tombstones"
    ).exists()


def test_blocked_policy_treats_deleted_material_as_governed(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/blocked-policy.md"
    (vault / rel).write_text("# Fail closed\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/blocked-policy.md")
    rule = vault / "Knowledge Base" / "_Governance" / "rules" / "lifecycle.yaml"
    rule.write_text(rule.read_text(encoding="utf-8").replace("ceiling: 4", "ceiling: 9"), encoding="utf-8")
    from evermatter.governance import membership, policy

    policy._CACHE.clear()
    membership.clear_memo()

    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)

    assert any(item["event_type"] == "deletion" for item in _receipt_records(vault))


def test_stable_memory_ref_remains_tombstoned_after_source_disappears(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/stable-ref.md"
    stable_ref = "exomem://memory/12345678-1234-1234-1234-123456789abc"
    (vault / rel).write_text(
        "---\nexomem_id: 12345678-1234-1234-1234-123456789abc\n---\n# Stable\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Insights/stable-ref.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    deletion = next(
        item for item in _receipt_records(vault) if item["event_type"] == "deletion"
    )
    assert deletion["affected_refs"] == [stable_ref]
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    from evermatter.governance import policy

    policy._CACHE.clear()

    assert egress.redact_withheld_references(vault, stable_ref) == "[unavailable]"


def test_media_recovery_stays_hidden_until_clip_is_rebuilt(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    rel = "Knowledge Base/Notes/Insights/recover-image.png"
    target = vault / rel
    target.write_bytes(b"not-a-real-image-but-an-exact-artifact")
    _write_restricting_policy(vault, "Notes/Insights/recover-image.png")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )

    assert any("remains tombstoned" in warning for warning in recovered.warnings)
    assert not any(item["event_type"] == "recovery" for item in _receipt_records(vault))
    assert egress.release_allows_download(vault, rel) is False


def test_media_recovery_can_activate_when_clip_is_explicitly_disabled(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    rel = "Knowledge Base/Notes/Insights/recover-disabled-image.png"
    target = vault / rel
    target.write_bytes(b"exact-disabled-artifact")
    _write_restricting_policy(vault, "Notes/Insights/recover-disabled-image.png")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )

    assert not any("remains tombstoned" in warning for warning in recovered.warnings)
    assert recovered.index == {
        "components": [],
        "derived_work": "not_required",
        "paths_truncated": False,
        "reconcile_required": False,
    }
    assert any(item["event_type"] == "recovery" for item in _receipt_records(vault))


def test_staged_recovery_tombstones_a_custom_restore_path(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    original = "Knowledge Base/Notes/Insights/custom-origin.md"
    custom = "Knowledge Base/Notes/Insights/custom-target.md"
    (vault / original).write_text(
        "---\ntype: insight\nstatus: draft\n---\n# Custom restore\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Insights/custom-origin.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=original, confirm=True)
    monkeypatch.setattr(lifecycle, "_restored_derivatives_exact", lambda _operation: False)

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault,
            trash_path=deleted.trash_path,
            restore_path=custom,
        )

    assert any("remains tombstoned" in warning for warning in recovered.warnings)
    assert lifecycle.is_tombstoned(vault, custom) is True
    assert egress.annotate_page(vault, {"path": custom, "body": "stale"}) is None


def test_directory_target_with_uncaptured_extra_file_is_not_exact(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Scratch/target-census"
    root = vault / rel
    root.mkdir(parents=True)
    (root / "captured.md").write_text("# captured\n", encoding="utf-8")
    _write_restricting_policy(vault, "Scratch/target-census/**")

    def add_uncaptured_target(point: str) -> None:
        if point != "deletion_moved":
            return
        trash_root = vault / "Knowledge Base" / "_trash"
        moved = next(
            path
            for path in trash_root.rglob("*")
            if path.is_dir() and path.name.endswith("target-census")
        )
        (moved / "uncaptured.md").write_text("# uncaptured\n", encoding="utf-8")

    monkeypatch.setattr(lifecycle, "_checkpoint", add_uncaptured_target)
    with library_scope():
        deleted = delete_directory.delete_directory(
            vault,
            path=rel,
            confirm=True,
            recursive=True,
            force_orphan=True,
        )

    assert any("remains tombstoned" in warning for warning in deleted.warnings)
    assert not any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    assert not any(item["phase"] == "committed" for item in _receipt_records(vault))


def test_scene_enabled_video_recovery_finalizes_after_exact_scene_rebuild(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    rel = "Knowledge Base/Notes/Insights/recover-video.mp4"
    (vault / rel).write_bytes(b"video-recovery-artifact")
    _write_restricting_policy(vault, "Notes/Insights/recover-video.mp4")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )
    assert any("remains tombstoned" in warning for warning in recovered.warnings)

    embeddings.ClipIndex(vault).upsert_frames(
        rel,
        [(5.0, np.zeros(embeddings.CLIP_DIM, dtype=np.float32))],
        0.0,
    )
    frame_dir = vault / f"{rel}.frames"
    frame_dir.mkdir(parents=True)
    frame = frame_dir / "scene-000-t5000ms.jpg"
    frame.write_bytes(b"frame")
    frame.with_name(frame.name + ".md").write_text(
        f"---\nparent_media: {rel}\nframe_ts: 5.0\n---\n",
        encoding="utf-8",
    )

    with library_scope():
        report = lifecycle.reconcile(vault)

    assert report["repairs"][0]["kind"] == "recovery_finalize"
    assert any(item["event_type"] == "recovery" for item in _receipt_records(vault))
    assert lifecycle.is_tombstoned(vault, rel) is False


def test_a_restricted_recording_is_cut_in_its_recovery_and_opens_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the recovery queued the topic cut, and a queued part is unfinished, so the page stayed hidden."""
    from test_semantic_segments import _stored_recording

    from evermatter import file_watcher
    from evermatter.governance import lifecycle

    page, cuts = _stored_recording(vault, monkeypatch, "Notes/Insights", "insight\nstatus: draft")
    monkeypatch.setattr(file_watcher, "reconciling", lambda _vault: True)
    rel = page.relative_to(vault).as_posix()
    _write_restricting_policy(vault, "Notes/Insights/demo.mp4.md")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
        cuts.clear()
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert len(cuts) == 1
    assert lifecycle.is_tombstoned(vault, rel) is False


def test_a_video_saved_without_scene_pictures_recovers_when_they_are_on(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing makes pictures for a video that was filed earlier, so its recovery cannot wait for them."""
    from evermatter.governance import lifecycle

    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    rel = "Knowledge Base/Notes/Insights/earlier-video.mp4"
    (vault / rel).write_bytes(b"earlier-video")
    _write_restricting_policy(vault, "Notes/Insights/earlier-video.mp4")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)
    assert lifecycle.is_tombstoned(vault, rel) is True
    embeddings.ClipIndex(vault).upsert_frames(
        rel, [(5.0, np.zeros(embeddings.CLIP_DIM, dtype=np.float32))], 0.0,
    )

    with library_scope():
        lifecycle.reconcile(vault)

    assert lifecycle.is_tombstoned(vault, rel) is False


def test_corrupt_lifecycle_marker_fails_closed_for_stale_egress(vault: Path) -> None:
    from evermatter.governance import lifecycle, membership, policy

    rel = "Knowledge Base/Notes/Insights/corrupt-marker.md"
    (vault / rel).write_text("# Corrupt marker secret\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/corrupt-marker.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    tombstone = next(
        (
            vault
            / "Knowledge Base"
            / "_Governance"
            / "deletion-tombstones"
        ).glob("*.json")
    )
    tombstone.write_text("{not-json\n", encoding="utf-8")
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    stale = SimpleNamespace(path=rel, parent_path="", graph_provenance=None)

    annotated = egress.annotate_hits(vault, [stale])

    assert annotated.hits == []
    assert annotated.active is True
    assert lifecycle.is_tombstoned(vault, rel) is True


def test_redirected_lifecycle_marker_manifest_fails_closed(vault: Path) -> None:
    from evermatter.governance import lifecycle, membership, policy

    rel = "Knowledge Base/Notes/Insights/redirected-marker.md"
    (vault / rel).write_text("# Redirected marker secret\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/redirected-marker.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    tombstone = next(
        (
            vault
            / "Knowledge Base"
            / "_Governance"
            / "deletion-tombstones"
        ).glob("*.json")
    )
    marker = json.loads(tombstone.read_text(encoding="utf-8"))
    marker["manifest"][0]["source_path"] = (
        "Knowledge Base/Notes/Insights/redirect-target.md"
    )
    tombstone.write_text(json.dumps(marker), encoding="utf-8")
    governance = vault / "Knowledge Base" / "_Governance"
    shutil.rmtree(governance / "scopes")
    shutil.rmtree(governance / "rules")
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    stale = SimpleNamespace(path=rel, parent_path="", graph_provenance=None)

    annotated = egress.annotate_hits(vault, [stale])

    assert annotated.hits == []
    assert annotated.active is True
    assert lifecycle.is_tombstoned(vault, rel) is True


def test_lifecycle_tombstone_root_symlink_is_refused_before_intent_or_move(
    vault: Path, tmp_path: Path
) -> None:
    rel = "Knowledge Base/Notes/Insights/symlink-root.md"
    target = vault / rel
    target.write_text("# Symlink root secret\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/symlink-root.md")
    outside = tmp_path / "outside-tombstones"
    outside.mkdir()
    tombstone_root = (
        vault / "Knowledge Base" / "_Governance" / "deletion-tombstones"
    )
    tombstone_root.symlink_to(outside, target_is_directory=True)

    with library_scope(), pytest.raises(delete_file.DeleteFileError) as error:
        delete_file.delete_file(vault, path=rel, confirm=True)

    assert error.value.code == "LIFECYCLE_PATH_UNSAFE"
    assert target.exists()
    assert list(outside.iterdir()) == []
    assert _receipt_records(vault) == []


def test_tombstone_projection_validates_receipt_binding_once_per_snapshot(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/snapshot-cache.md"
    (vault / rel).write_text("# Snapshot cache\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/snapshot-cache.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    original = receipts.intent_bindings
    calls = 0

    def counted(root: Path, **kwargs) -> set[bytes]:
        nonlocal calls
        calls += 1
        return original(root, **kwargs)

    monkeypatch.setattr(receipts, "intent_bindings", counted)
    hits = [
        SimpleNamespace(path=rel, parent_path="", graph_provenance=None)
        for _index in range(10)
    ]

    annotated = egress.annotate_hits(vault, hits)

    assert annotated.hits == []
    assert calls == 1
    assert lifecycle.is_tombstoned(vault, rel) is True
    assert calls == 1


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX change time for closed receipt reuse")
def test_lifecycle_reuses_closed_receipt_evidence_after_an_append(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter.governance import lifecycle

    receipts.append_event(
        vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z",
    )
    rel = "Knowledge Base/Notes/Insights/settled-evidence.md"
    (vault / rel).write_text("# Settled evidence\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/settled-evidence.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    assert rel in lifecycle.tombstoned_paths(vault)

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    closed = next(receipts._events_root(vault).glob("*/2000-01.jsonl"))
    opened = []
    open_month = receipts._open_month_fd

    def count_open(directory, name, **kwargs):
        opened.append(directory / name)
        return open_month(directory, name, **kwargs)

    monkeypatch.setattr(receipts, "_open_month_fd", count_open)
    assert rel in lifecycle.tombstoned_paths(vault)
    assert closed not in opened

    original = closed.read_bytes()
    old_stat = closed.stat()
    corrupted = original.replace(b'"durable":false', b'"durable":true ', 1)
    assert original != corrupted and len(original) == len(corrupted)
    closed.write_bytes(corrupted)
    os.utime(closed, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    assert lifecycle.FAIL_CLOSED_TOMBSTONE in lifecycle.tombstoned_paths(vault)


def _count_parses(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    parsed: list[Path] = []
    read = receipts._read_evidence_file

    def counted(directory, name, **kwargs):
        parsed.append(directory / name)
        return read(directory, name, **kwargs)

    monkeypatch.setattr(receipts, "_read_evidence_file", counted)
    return parsed


def _damage_keeping_times(part: Path) -> None:
    """Change bytes and keep the size and the access and modification times."""
    original = part.read_bytes()
    before = part.stat()
    damaged = original.replace(b'"durable":false', b'"durable":true ', 1)
    assert damaged != original and len(damaged) == len(original)
    part.write_bytes(damaged)
    os.utime(part, ns=(before.st_atime_ns, before.st_mtime_ns))


def _closed_part(vault: Path, **event) -> Path:
    """A part that nothing appends to again, holding one old record."""
    event = {"event_type": "disclosure", "payload": {"outcomes": []}, **event}
    receipts.append_event(vault, timestamp="2000-01-01T00:00:00Z", **event)
    [closed] = receipts._events_root(vault).glob("*/2000-01.jsonl")
    return closed


def _delete_restricted(vault: Path, name: str):
    rel = f"Knowledge Base/Notes/Insights/{name}.md"
    (vault / rel).write_text(f"---\ntype: insight\nstatus: draft\n---\n# {name}\n", encoding="utf-8")
    _write_restricting_policy(vault, f"Notes/Insights/{name}.md")
    with library_scope():
        return delete_file.delete_file(vault, path=rel, confirm=True)


def _recover(vault: Path, deleted) -> None:
    with library_scope():
        recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)


def test_a_second_delete_parses_no_unchanged_receipt_file_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "first-delete")
    parsed = _count_parses(monkeypatch)

    _delete_restricted(vault, "second-delete")

    assert closed not in parsed


def test_a_second_recovery_parses_no_unchanged_receipt_file_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    first = _delete_restricted(vault, "first-recovery")
    second = _delete_restricted(vault, "second-recovery")
    _recover(vault, first)
    parsed = _count_parses(monkeypatch)

    _recover(vault, second)
    proof = receipts.RecoveryEvidence(vault, set())
    list(proof.prepare())

    assert closed not in parsed
    assert closed in proof.parts


def test_a_delete_refuses_a_receipt_file_damaged_after_it_was_verified(vault: Path) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "kept-delete")
    _damage_keeping_times(closed)
    before = _receipt_bytes(vault)

    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        _delete_restricted(vault, "refused-delete")

    assert (vault / "Knowledge Base/Notes/Insights/refused-delete.md").is_file()
    assert _receipt_bytes(vault) == before


def test_a_recovery_refuses_a_receipt_file_damaged_after_it_was_verified(vault: Path) -> None:
    closed = _closed_part(vault)
    first = _delete_restricted(vault, "kept-recovery")
    second = _delete_restricted(vault, "refused-recovery")
    _recover(vault, first)
    _damage_keeping_times(closed)
    before = _receipt_bytes(vault)

    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        _recover(vault, second)
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        list(receipts.RecoveryEvidence(vault, set()).prepare())

    assert (vault / second.trash_path).is_file()
    assert _receipt_bytes(vault) == before


def test_a_digest_reader_refuses_changed_bytes_that_the_marker_reader_skips(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "equal-attributes")
    receipts.intent_bindings(vault)
    signature = receipts._receipt_file_signature
    unchanged = signature(closed)
    monkeypatch.setattr(
        receipts, "_receipt_file_signature", lambda path: unchanged if path == closed else signature(path),
    )
    _damage_keeping_times(closed)

    if os.name != "nt":
        assert receipts.intent_bindings(vault)
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        receipts.records_naming(vault, set())
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        list(receipts.RecoveryEvidence(vault, set()).prepare())


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX change time for closed receipt reuse")
def test_a_closed_file_that_changes_while_it_is_read_is_not_skipped_next_time(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    receipts._KEPT_FILES.reset()
    signature = receipts._receipt_file_signature
    seen = []

    def moving_once(path: Path):
        if path != closed:
            return signature(path)
        seen.append(path)
        real = signature(path)
        # The second look at the closed file is the one after its first read.
        return (*real[:-1], real[-1] + 1) if len(seen) == 2 else real

    with monkeypatch.context() as patched:
        patched.setattr(receipts, "_receipt_file_signature", moving_once)
        receipts.intent_bindings(vault)
    opened = _count_opens(monkeypatch)

    receipts.intent_bindings(vault)
    assert closed in opened

    opened.clear()
    receipts.intent_bindings(vault)
    assert closed not in opened


def _count_opens(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    opened: list[Path] = []
    open_month = receipts._open_month_fd

    def counted(directory, name, **kwargs):
        opened.append(directory / name)
        return open_month(directory, name, **kwargs)

    monkeypatch.setattr(receipts, "_open_month_fd", counted)
    return opened


def _receipt_bytes(vault: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in receipts._events_root(vault).glob("*/*.jsonl")}


def _rewrite_chain(vault: Path, edit) -> None:
    """Apply ``edit`` to every record and link the chain again, so only the edit is wrong."""
    parts = sorted(receipts._events_root(vault).glob("*/*.jsonl"))
    previous = receipts.GENESIS_HASH
    for part in parts:
        lines = []
        for line in part.read_bytes().splitlines():
            record = json.loads(line)
            edit(part, record)
            record["prev"] = previous
            record["hash"] = previous = receipts._record_hash(record)
            lines.append(receipts._canonical_json(record) + b"\n")
        part.write_bytes(b"".join(lines))


@pytest.mark.parametrize("foreign", ["closed", "every"])
def test_a_receipt_file_of_another_instance_is_refused(vault: Path, foreign: str) -> None:
    closed = _closed_part(vault)
    intent = receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    assert receipts.records_naming(vault, {intent["event_id"]})

    def another_instance(part: Path, record: dict) -> None:
        if foreign == "every" or part == closed:
            record["instance_id"] = "f" * 32

    _rewrite_chain(vault, another_instance)
    # Every link and hash holds: only the instance is wrong.
    assert receipts._chain_state(closed.parent)[1] == []

    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        receipts.records_naming(vault, {intent["event_id"]})
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        receipts.intent_bindings(vault)
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        list(receipts.RecoveryEvidence(vault, set()).prepare())


def test_a_replayed_token_redeem_returns_its_record_and_appends_nothing(vault: Path) -> None:
    _closed_part(vault)
    redeem = {
        "event_type": "token_redeem",
        "event_id": _CRASH_ID,
        "payload": {"token_id_digest": "a" * 64, "bounds_fingerprint": "b" * 64, "causation_id": _OPERATION_ID},
        "critical": True,
    }
    first = receipts.append_event(vault, **redeem)
    assert receipts.records_naming(vault, {_CRASH_ID})
    before = _receipt_bytes(vault)

    again = receipts.append_event(vault, **redeem)

    assert again["hash"] == first["hash"]
    assert _receipt_bytes(vault) == before


def test_an_id_of_a_disclosure_in_a_kept_file_is_still_found(vault: Path) -> None:
    disclosed = "9" * 32
    closed = _closed_part(vault, event_id=disclosed)
    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    # The first lookup verifies and keeps the closed part; the next ones find the record in its bytes.
    for _ in range(2):
        assert [record["event_id"] for record in receipts.records_naming(vault, {disclosed})] == [disclosed]

    proof = receipts.RecoveryEvidence(vault, {disclosed})
    list(proof.prepare())
    assert [record["event_id"] for record in proof.check(closed.parent, disclosed)] == [disclosed]
    before = _receipt_bytes(vault)
    with pytest.raises(receipts.ReceiptError, match="already has a different receipt"):
        receipts.append_event(
            vault, event_type="deletion", event_id=disclosed, payload=_lifecycle_payload(), critical=True,
        )
    assert _receipt_bytes(vault) == before


def test_a_history_larger_than_the_cache_bound_is_reused_in_part(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    named = {str(year - 1999) * 64 for year in range(2000, 2006)}
    for year in range(2000, 2006):
        receipts.append_event(
            vault, event_type="critical", phase="intent", event_id=str(year - 1999) * 64, critical=True,
            payload={"operation": "delete", "prior": _PRIOR, "target": _TARGET, "affected_ids": []},
            timestamp=f"{year}-01-01T00:00:00Z",
        )
    receipts._KEPT_FILES.reset()
    whole = receipts.records_naming(vault, named)
    assert len(whole) == len(named)
    monkeypatch.setattr(receipts._KEPT_FILES, "max_bytes", receipts._KEPT_FILES.size // 2)
    receipts._KEPT_FILES.reset()
    assert receipts.records_naming(vault, named) == whole
    parsed = _count_parses(monkeypatch)

    assert receipts.records_naming(vault, named) == whole

    assert 0 < len(parsed) < len(_receipt_bytes(vault))


def _long_history(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Several closed parts of many records, then a memory bound of half the history's bytes.

    What a kept file holds is far smaller than the file, so the whole history stays within that
    bound. A cache that held the records would not. Returns the part that appends go to.
    """
    with monkeypatch.context() as small_parts:
        small_parts.setattr(receipts, "_RECEIPT_PART_BYTES", 16 * 1024)
        for index in range(120):
            receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=f"{index:064x}")
    assert len(_receipt_bytes(vault)) > 3
    monkeypatch.setattr(receipts._KEPT_FILES, "max_bytes", sum(map(len, _receipt_bytes(vault).values())) // 2)
    receipts._KEPT_FILES.reset()
    [instance] = receipts._events_root(vault).glob("*")
    return instance / receipts._monthly_evidence_names(instance)[0][-1]


def test_a_marker_read_of_a_long_history_parses_only_the_part_that_grew(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter.governance import lifecycle

    _delete_restricted(vault, "long-marker")
    rel = "Knowledge Base/Notes/Insights/long-marker.md"
    appends_to = _long_history(vault, monkeypatch)
    assert rel in lifecycle.tombstoned_paths(vault)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    parsed = _count_parses(monkeypatch)

    assert rel in lifecycle.tombstoned_paths(vault)

    assert parsed == [appends_to]


def test_a_repeated_lookup_in_a_long_history_parses_no_file_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def intent() -> dict:
        return receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)

    first = intent()
    _long_history(vault, monkeypatch)
    # A replayed intent looks its record up by id and appends nothing.
    assert intent()["hash"] == first["hash"]
    parsed = _count_parses(monkeypatch)

    assert intent()["hash"] == first["hash"]

    assert parsed == []


def test_a_record_that_a_caller_changes_does_not_change_a_later_read(vault: Path) -> None:
    event_id = receipts.begin_event(
        vault, operation="delete", prior=_PRIOR, target=_TARGET, affected_ids=["c" * 32],
    )["event_id"]
    [intent] = receipts.records_naming(vault, {event_id})
    intent["operation"] = "changed"
    intent["affected_ids"].append("changed")

    [again] = receipts.records_naming(vault, {event_id})

    assert (again["operation"], again["affected_ids"]) == ("delete", ["c" * 32])


def test_a_later_read_sees_an_append_a_rotation_and_another_process(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def intents() -> list[str]:
        return [record["target"] for record in receipts.records_naming(vault, {"9" * 64})]

    def append(target: str) -> None:
        receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=target * 64, prepared="9" * 64)

    append("1")
    assert intents() == ["1" * 64]
    append("2")
    assert intents() == ["1" * 64, "2" * 64]
    [part] = receipts._events_root(vault).glob("*/*.jsonl")
    with monkeypatch.context() as bounded:
        bounded.setattr(receipts, "_RECEIPT_PART_BYTES", part.stat().st_size + 1)
        append("3")
    assert len(_receipt_bytes(vault)) == 2
    assert intents() == ["1" * 64, "2" * 64, "3" * 64]
    subprocess.run(
        [
            sys.executable, "-c",
            "import sys; from pathlib import Path; from evermatter.governance import receipts; "
            "receipts.begin_event(Path(sys.argv[1]), operation='delete', prior='a' * 64, target='4' * 64,"
            " prepared='9' * 64)",
            str(vault),
        ],
        check=True, timeout=_STUCK_SECONDS,
    )
    assert intents() == ["1" * 64, "2" * 64, "3" * 64, "4" * 64]


def _serving_activation(vault: Path, monkeypatch: pytest.MonkeyPatch) -> server_runtime.LocalRuntimeActivation:
    """A serving HTTP runtime that starts, of all its workers, only the receipt history pass."""
    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    activation = server_runtime.LocalRuntimeActivation(vault)
    activation.serves_upload_sessions = True
    start = activation._start_component
    monkeypatch.setattr(
        activation, "_start_component",
        lambda label, starter: start(label, starter) if label == "receipt history" else None,
    )
    monkeypatch.setattr(activation, "_start_matrix_warmup", lambda _root: None)
    return activation


def _holds_receipt_lock() -> bool:
    return bool(getattr(receipts._RECEIPT_LOCK_DEPTH, "depths", None))


def test_a_serving_process_verifies_the_history_before_the_first_delete(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "before-restart")
    receipts._KEPT_FILES.reset()  # a new process has kept nothing
    parsed = _count_parses(monkeypatch)
    activation = _serving_activation(vault, monkeypatch)
    try:
        activation._activate()
        activation.receipt_warmup.join(30)
        assert not activation.receipt_warmup.is_alive()
        assert closed in parsed
        parsed.clear()

        _delete_restricted(vault, "after-restart")

        assert closed not in parsed
    finally:
        activation._shutdown.set()
        readiness.reset()


def test_a_process_that_does_not_serve_starts_no_history_pass(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    activation = _serving_activation(vault, monkeypatch)
    activation.serves_upload_sessions = False
    standby = server_runtime.LocalRuntimeActivation(vault, deferred=True)
    standby.serves_upload_sessions = True
    try:
        activation._activate()
        standby.start()

        assert activation.receipt_warmup is None
        assert standby.receipt_warmup is None
    finally:
        activation._shutdown.set()
        standby._shutdown.set()
        readiness.reset()


@pytest.mark.parametrize("damaged", ["before-the-pass", "during-the-pass"])
def test_the_history_pass_leaves_a_damaged_file_to_the_later_delete(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, damaged: str,
) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "earlier")
    receipts._KEPT_FILES.reset()
    if damaged == "before-the-pass":
        _damage_keeping_times(closed)
    read = receipts._read_evidence_file
    reads: list[tuple[Path, bool]] = []

    def reading(directory, name, **kwargs):
        first = all(path != closed for path, _held in reads)
        reads.append((directory / name, _holds_receipt_lock()))
        result = read(directory, name, **kwargs)
        if damaged == "during-the-pass" and first and directory / name == closed:
            _damage_keeping_times(closed)
        return result

    monkeypatch.setattr(receipts, "_read_evidence_file", reading)

    with caplog.at_level(logging.WARNING, logger=receipts.__name__):
        receipts.warm_kept_files(vault, foreground_priority.StopEvent())

    assert len([record for record in caplog.records if record.name == receipts.__name__]) == 1
    assert (closed, False) in reads and (closed, True) not in reads
    before = _receipt_bytes(vault)
    with pytest.raises(receipts.ReceiptError, match="requires reconciliation"):
        _delete_restricted(vault, "after-the-pass")
    assert _receipt_bytes(vault) == before


def test_a_delete_runs_beside_the_history_pass_and_a_stop_ends_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for month in ("01", "02", "03"):
        receipts.append_event(
            vault, event_type="disclosure", payload={"outcomes": []}, timestamp=f"2000-{month}-01T00:00:00Z",
        )
    _delete_restricted(vault, "earlier")
    receipts._KEPT_FILES.reset()
    read = receipts._read_evidence_file
    paused, resume = threading.Event(), threading.Event()
    by_the_pass: list[str] = []
    by_the_delete: list[str] = []

    def reading(directory, name, **kwargs):
        if threading.current_thread().name != "exomem-receipt-warmup":
            by_the_delete.append(name)
        else:
            by_the_pass.append(name)
            if name == "2000-02.jsonl":
                paused.set()
                assert resume.wait(60)
        return read(directory, name, **kwargs)

    monkeypatch.setattr(receipts, "_read_evidence_file", reading)
    activation = _serving_activation(vault, monkeypatch)
    try:
        activation._activate()
        assert paused.wait(30)

        _delete_restricted(vault, "beside-the-pass")

        assert "2000-01.jsonl" not in by_the_delete, "the delete did not use what the pass had kept"
        assert "2000-03.jsonl" in by_the_delete
        activation._shutdown.set()
        receipts._KEPT_FILES.reset()  # a pass that went on would have to parse the next file
        threading.Timer(1.5, resume.set).start()
        assert activation._stop_background_workers()
        assert not activation.receipt_warmup.is_alive(), "the stop did not wait for the pass"
        assert by_the_pass == ["2000-01.jsonl", "2000-02.jsonl"]
    finally:
        activation._shutdown.set()
        resume.set()
        readiness.reset()


def test_the_history_pass_gives_way_to_requests_but_never_under_the_writer_lock(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _closed_part(vault)
    _delete_restricted(vault, "earlier")
    receipts._KEPT_FILES.reset()
    waits: list[bool] = []
    monkeypatch.setattr(foreground_priority, "give_way", lambda *_args, **_kwargs: waits.append(_holds_receipt_lock()))
    parsed = _count_parses(monkeypatch)

    receipts.warm_kept_files(vault, foreground_priority.StopEvent())

    assert closed in parsed
    assert waits and not any(waits)


def test_marker_revision_tracks_pending_edits_but_skips_ordinary_disclosure(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter.governance import lifecycle

    empty = lifecycle.tombstone_snapshot(vault)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    assert empty.marker_revision is not None
    assert lifecycle.tombstone_marker_revision(vault) == empty.marker_revision

    rel = "Knowledge Base/Notes/Insights/pending-marker.md"
    (vault / rel).write_text("# Pending deletion\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/pending-marker.md")

    def leave_pending(point: str) -> None:
        if point == "deletion_tombstone":
            raise RuntimeError("stop after pending marker")

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "_checkpoint", leave_pending)
        with library_scope(), pytest.raises(RuntimeError, match="stop after pending marker"):
            delete_file.delete_file(vault, path=rel, confirm=True)
    pending = lifecycle.tombstone_snapshot(vault)
    assert rel in pending.paths
    assert pending.marker_revision != empty.marker_revision

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    with monkeypatch.context() as patch:
        def replay(*args, **kwargs):
            pytest.fail("the marker witness must not replay the receipt chain")

        patch.setattr(receipts, "_open_month_fd", replay)
        assert lifecycle.tombstone_marker_revision(vault) == pending.marker_revision

    marker = next(lifecycle._tombstone_root(vault).glob("*.json"))
    previous = marker.stat()
    raw = marker.read_bytes()
    modified = raw.replace(b'"pending"', b'"damaged"', 1)
    assert modified != raw and len(modified) == len(raw)
    marker.write_bytes(modified)
    os.utime(marker, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert lifecycle.tombstone_marker_revision(vault) != pending.marker_revision
    assert lifecycle.FAIL_CLOSED_TOMBSTONE in lifecycle.tombstone_snapshot(vault).paths


def test_tombstone_replay_honors_a_background_stop_without_a_read_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import foreground_priority
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/stopped-replay.md"
    (vault / rel).write_text("# Retired\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/stopped-replay.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    stop = threading.Event()
    read_intents = receipts.intent_bindings

    def stop_before_replay(*args, **kwargs):
        stop.set()
        return read_intents(*args, **kwargs)

    def opened_evidence(*args, **kwargs):
        pytest.fail("a stopped proof opened a receipt")

    monkeypatch.setattr(receipts, "intent_bindings", stop_before_replay)
    monkeypatch.setattr(receipts, "_open_month_fd", opened_evidence)
    with foreground_priority.cancellable(stop), pytest.raises(foreground_priority.BulkCancelled):
        lifecycle.tombstone_snapshot(vault)


def test_reconcile_refuses_marker_redirected_away_from_original_source(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/reconcile-original.md"
    original = vault / rel
    content = "# Original must remain\n"
    original.write_text(content, encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/reconcile-original.md")

    def crash(point: str) -> None:
        if point == "deletion_tombstone":
            raise RuntimeError("simulated crash")

    monkeypatch.setattr(lifecycle, "_checkpoint", crash)
    with library_scope(), pytest.raises(RuntimeError, match="simulated crash"):
        delete_file.delete_file(vault, path=rel, confirm=True)
    tombstone = next(
        (
            vault
            / "Knowledge Base"
            / "_Governance"
            / "deletion-tombstones"
        ).glob("*.json")
    )
    marker = json.loads(tombstone.read_text(encoding="utf-8"))
    decoy_source = "Knowledge Base/Notes/Insights/reconcile-decoy.md"
    decoy_trash = "Knowledge Base/_trash/reconcile-decoy.md"
    decoy_target = vault / decoy_trash
    decoy_target.parent.mkdir(parents=True, exist_ok=True)
    decoy_target.write_text(content, encoding="utf-8")
    marker["source_root"] = decoy_source
    marker["trash_root"] = decoy_trash
    marker["manifest"][0]["source_path"] = decoy_source
    marker["manifest"][0]["trash_path"] = decoy_trash
    tombstone.write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setattr(lifecycle, "_checkpoint", lambda _point: None)

    with library_scope():
        report = lifecycle.reconcile(vault)

    assert report["repairs"] == []
    assert original.exists()
    assert json.loads(tombstone.read_text(encoding="utf-8"))["state"] == "pending"
    records = _receipt_records(vault)
    assert [(item["event_type"], item["phase"]) for item in records] == [
        ("critical", "intent")
    ]


def test_video_deletion_proves_scene_child_sidecar_residue_absent(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import scene_frames
    from evermatter.governance import lifecycle

    rel = "Knowledge Base/Notes/Insights/scene-residue.mp4"
    target = vault / rel
    target.write_bytes(b"scene-residue-video")
    _write_restricting_policy(vault, "Notes/Insights/scene-residue.mp4")
    frame_dir = scene_frames.frames_dir_for(target)
    frame_dir.mkdir(parents=True)
    frame = frame_dir / "scene-000-t0ms.jpg"
    frame.write_bytes(b"frame")
    sidecar = frame.with_name(frame.name + ".md")
    sidecar.write_text(
        f"---\nparent_media: {rel}\nframe_ts: 0.0\n---\n",
        encoding="utf-8",
    )
    sidecar_rel = sidecar.relative_to(vault).as_posix()
    state_paths.ensure_vault_state_dir(vault)
    lexical_path = lexstore.lexical_path(vault)
    lexical = sqlite3.connect(lexical_path)
    lexical.executescript(
        "CREATE TABLE pages(path TEXT PRIMARY KEY);"
        "CREATE TABLE semantic_units(parent_path TEXT)"
    )
    lexical.execute("INSERT INTO pages(path) VALUES (?)", (sidecar_rel,))
    lexical.commit()
    lexical.close()

    def clear_without_index_proof(_vault: Path, _video: Path) -> int:
        frame.unlink()
        sidecar.unlink()
        return 2

    monkeypatch.setattr(scene_frames, "clear_scene_frames", clear_without_index_proof)
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    assert any("remains tombstoned" in warning for warning in deleted.warnings)
    assert not any(item["event_type"] == "deletion" for item in _receipt_records(vault))
    assert lifecycle.is_tombstoned(vault, sidecar_rel) is True
    assert egress.annotate_page(vault, {"path": sidecar_rel, "body": "stale"}) is None


def test_scene_recovery_is_explicitly_disabled_with_clip(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import lifecycle

    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    rel = "Knowledge Base/Notes/Insights/recover-video-disabled.mp4"
    (vault / rel).write_bytes(b"disabled-video-recovery")
    _write_restricting_policy(vault, "Notes/Insights/recover-video-disabled.mp4")
    with library_scope():
        deleted = delete_file.delete_file(vault, path=rel, confirm=True)

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(
            vault, trash_path=deleted.trash_path
        )

    assert not any("remains tombstoned" in warning for warning in recovered.warnings)
    assert any(item["event_type"] == "recovery" for item in _receipt_records(vault))
    assert lifecycle.is_tombstoned(vault, rel) is False


def test_sync_conflict_evidence_fails_the_append_closed(vault: Path) -> None:
    """Task 2.3 — a Syncthing conflict copy must not fork the append-only chain.

    The policy walk prunes operational state, so a conflict copy inside the
    receipt tree is invisible to the compile-time conflict refusal. The append
    path is the only thing standing between a forked hash chain and the next
    record, so it has to recognise the same filenames.
    """
    first = receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    instance_dir = receipts._instance_dir(vault, first["instance_id"])
    conflict = instance_dir / "2026-07.sync-conflict-20260731-120000-ABCDEFG.jsonl"
    conflict.write_text(json.dumps(first) + "\n", encoding="utf-8")

    with pytest.raises(receipts.ReceiptError, match="conflicted receipt evidence"):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})

    assert [record["seq"] for record in receipts.event_records(vault)] == [1]
    assert any(
        item["code"] == "evidence_conflict"
        for item in receipts.verify_chain(vault)["issues"]
    )


def test_a_trashed_video_folder_with_scene_frames_recovers_in_a_governed_vault(
    vault: Path,
) -> None:
    rel = "Knowledge Base/Projects/demo/media"
    frames = vault / rel / "clip.mp4.frames"
    frames.mkdir(parents=True)
    (vault / rel / "clip.mp4.md").write_text("---\ntype: source\n---\n# Clip\n", encoding="utf-8")
    (frames / "scene-001.jpg.md").write_text(
        "---\ntype: source\nparent_media: Knowledge Base/Projects/demo/media/clip.mp4\n---\nWhiteboard text\n",
        encoding="utf-8",
    )
    _write_restricting_policy(vault, "Notes/Private/**")
    with library_scope():
        deleted = delete_directory.delete_directory(
            vault, path=rel, confirm=True, recursive=True, force_orphan=True
        )

    with library_scope():
        recovered = recover_from_trash.recover_from_trash(vault, trash_path=deleted.trash_path)

    assert recovered.restored_path == rel
    assert (frames / "scene-001.jpg.md").exists()


def _lifecycle_vault_with_deletion(vault: Path) -> str:
    rel = "Knowledge Base/Notes/Insights/settled-evidence.md"
    (vault / rel).write_text("# Settled evidence\n", encoding="utf-8")
    _write_restricting_policy(vault, "Notes/Insights/settled-evidence.md")
    with library_scope():
        delete_file.delete_file(vault, path=rel, confirm=True)
    return rel


def _active_receipt_part(vault: Path) -> Path:
    return sorted(receipts._events_root(vault).rglob("????-??*.jsonl"))[-1]


def test_lifecycle_read_survives_concurrent_ordinary_appends(vault: Path) -> None:
    from evermatter.governance import lifecycle

    rel = _lifecycle_vault_with_deletion(vault)
    assert rel in lifecycle.tombstoned_paths(vault)
    expected = receipts.intent_bindings(vault)
    assert expected

    stop = threading.Event()
    failures: list[Exception] = []

    def writer() -> None:
        # Capped well under _RECEIPT_PART_BYTES so no new part file appears.
        for _ in range(500):
            if stop.is_set():
                return
            try:
                receipts.append_event(
                    vault, event_type="disclosure", payload={"outcomes": []}
                )
            except Exception as exc:  # noqa: BLE001 - thread reports failures to the main thread
                failures.append(exc)
                return

    thread = threading.Thread(target=writer)
    thread.start()
    results: list[set[bytes]] = []
    errors: list[receipts.ReceiptError] = []
    try:
        for _ in range(20):
            armed = True

            def widen_one_window() -> None:
                nonlocal armed
                if armed:
                    armed = False
                    time.sleep(0.02)

            try:
                results.append(receipts.intent_bindings(vault, checkpoint=widen_one_window))
            except receipts.ReceiptError as exc:
                errors.append(exc)
    finally:
        stop.set()
        thread.join(timeout=_STUCK_SECONDS)

    assert not thread.is_alive()
    assert failures == []
    assert errors == []
    assert results == [expected] * 20


def test_active_part_in_place_tamper_fails_lifecycle_reads_closed(vault: Path) -> None:
    from evermatter.governance import lifecycle

    rel = _lifecycle_vault_with_deletion(vault)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    assert rel in lifecycle.tombstoned_paths(vault)

    active = _active_receipt_part(vault)
    original = active.read_bytes()
    old_stat = active.stat()
    first_line = original.splitlines(keepends=True)[0]
    pos = next(i for i, byte in enumerate(first_line) if chr(byte) in "0123456789abcdef")
    replacement = b"0" if first_line[pos : pos + 1] != b"0" else b"1"
    corrupted = original[:pos] + replacement + original[pos + 1 :]
    assert corrupted != original and len(corrupted) == len(original)
    active.write_bytes(corrupted)
    os.utime(active, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    with pytest.raises(receipts.ReceiptError):
        receipts.intent_bindings(vault)
    assert lifecycle.FAIL_CLOSED_TOMBSTONE in lifecycle.tombstoned_paths(vault)


def test_active_part_growth_past_the_cap_fails_closed(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    active = _active_receipt_part(vault)
    monkeypatch.setattr(receipts, "_RECEIPT_PART_BYTES", active.stat().st_size)

    calls = 0

    def grow_during_read() -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            with active.open("ab") as handle:
                handle.write(b"x" * 64)

    with pytest.raises(receipts.ReceiptError):
        receipts.intent_bindings(vault, checkpoint=grow_during_read)


def test_recovery_detects_an_older_edit_between_pages_in_one_writer_turn(vault: Path):
    for year in (2000, 2001):
        receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []},
                              timestamp=f"{year}-01-01T00:00:00Z")
    proof = receipts.RecoveryEvidence(vault, set())
    list(proof.prepare())
    with proof.hold(time.monotonic() + 5):
        proof.verify_prefix()
        [old] = receipts._events_root(vault).glob("*/2000-01.jsonl")
        old.write_bytes(old.read_bytes().replace(b'"durable":false', b'"durable":true ', 1))
        with pytest.raises(receipts.RecoveryChanged):
            proof.verify_prefix()


@pytest.mark.parametrize("conflict", [False, True], ids=["clean_rotation", "conflict_during_rotation"])
def test_recovery_refuses_a_conflict_copy_that_arrives_while_a_part_rotates(vault: Path, conflict: bool):
    """Defect: adopting the directory's stamp after rotation also adopted a conflict copy that landed meanwhile."""
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z")
    proof = receipts.RecoveryEvidence(vault, set())
    list(proof.prepare())
    [closed] = receipts._events_root(vault).glob("*/2000-01.jsonl")
    rotated = closed.with_name("2000-01.0000000000000000001.jsonl")
    with proof.hold(time.monotonic() + 5):
        rotated.write_text("", encoding="utf-8")
        if conflict:
            (closed.parent / "2000-01 (conflicted copy).jsonl").write_text("", encoding="utf-8")
        proof.appended(rotated, {"seq": 2, "hash": "0" * 64, "event_id": "rotated"})
        if conflict:
            with pytest.raises(receipts.RecoveryChanged):
                proof.verify_prefix()
        else:
            proof.verify_prefix()


def test_lifecycle_read_lock_contention_respects_the_disclosure_budget(vault: Path) -> None:
    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with receipts._receipt_lock(vault):
            held.set()
            release.wait(timeout=_STUCK_SECONDS)

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(timeout=10)
    try:
        check = request_budget.ReadCheckpoint(
            request_budget.RequestBudget(seconds=0.5), bound_disclosure=True
        )
        started = time.monotonic()
        with request_budget.checking(check), pytest.raises(
            (receipts.ReceiptError, request_budget.ReadBudgetExhausted)
        ):
            receipts.intent_bindings(vault)
        assert time.monotonic() - started < 5
    finally:
        release.set()
        thread.join(timeout=_STUCK_SECONDS)
    assert not thread.is_alive()


def test_oversized_legacy_active_part_verifies_without_the_writer_lock(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    expected = receipts.intent_bindings(vault)

    monkeypatch.setattr(receipts, "_RECEIPT_PART_BYTES", 1)

    def forbidden(vault_root: Path):
        raise AssertionError("oversized active part took the writer lock")

    monkeypatch.setattr(receipts, "_receipt_lock", forbidden)
    assert receipts.intent_bindings(vault) == expected


def test_lifecycle_read_retries_once_under_the_lock_after_a_racing_append(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _lifecycle_vault_with_deletion(vault)
    instance_dir = next(receipts._events_root(vault).glob("*"))
    # Force every append into a fresh numbered part: the fixture's single month part
    # gains a closed sibling now, and the racing append below gains another mid-read.
    monkeypatch.setattr(
        receipts,
        "_receipt_append_target",
        lambda path, *, sequence, bytes_to_append: path.with_name(
            f"{path.name[:7]}.{sequence:019}.jsonl"
        ),
    )
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    names = [path.name for path in instance_dir.glob("*.jsonl")]
    assert len(names) >= 2

    # The listing pass checkpoints once per directory entry; the first closed-part
    # verification checkpoints right after, still outside the writer lock.
    fire_at = len(list(instance_dir.iterdir())) + 1
    appended: dict = {}
    calls = 0

    def racing_append() -> None:
        nonlocal calls
        calls += 1
        if calls != fire_at:
            return
        done = threading.Event()

        def writer() -> None:
            appended.update(
                receipts.begin_event(vault, operation="delete", prior=_PRIOR, target="c" * 64)
            )
            done.set()

        thread = threading.Thread(target=writer)
        thread.start()
        assert done.wait(timeout=_STUCK_SECONDS)
        thread.join()

    bindings = receipts.intent_bindings(vault, checkpoint=racing_append)
    assert calls >= fire_at and appended
    assert receipts.intent_binding(appended) in bindings


def test_a_transient_failure_on_an_oversized_active_part_gets_no_retry(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)
    monkeypatch.setattr(receipts, "_RECEIPT_PART_BYTES", 1)

    real_names = receipts._monthly_evidence_names
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise receipts.ReceiptError("simulated transient")
        return real_names(*args, **kwargs)

    def forbidden(vault_root: Path):
        raise AssertionError("an oversized active part entered the writer lock")

    monkeypatch.setattr(receipts, "_monthly_evidence_names", fail_once)
    monkeypatch.setattr(receipts, "_receipt_lock", forbidden)
    with pytest.raises(receipts.ReceiptError):
        receipts.intent_bindings(vault)
    assert calls == 2  # the pre-retry bound check, never a locked pass


def test_the_locked_retry_respects_the_bound_disclosure_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import request_budget

    receipts.begin_event(vault, operation="delete", prior=_PRIOR, target=_TARGET)

    real_names = receipts._monthly_evidence_names
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise receipts.ReceiptError("simulated transient")
        return real_names(*args, **kwargs)

    monkeypatch.setattr(receipts, "_monthly_evidence_names", fail_once)

    release = threading.Event()
    ready = threading.Event()

    def holder() -> None:
        with receipts._receipt_lock(vault):
            ready.set()
            release.wait(timeout=_STUCK_SECONDS)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        ready.wait(timeout=_STUCK_SECONDS)
        budget = request_budget.RequestBudget(seconds=0.5)
        check = request_budget.ReadCheckpoint(budget, bound_disclosure=True)
        started = time.monotonic()
        with pytest.raises(request_budget.ReadBudgetExhausted):
            with request_budget.checking(check):
                receipts.intent_bindings(vault)
        assert time.monotonic() - started < 5
    finally:
        release.set()
        thread.join(timeout=_STUCK_SECONDS)
    assert not thread.is_alive()


def test_receipts_return_the_store_to_wal_once_a_refused_switch_passes(vault: Path) -> None:
    # A forward-migration restore leaves rollback mode. A receipt whose open meets a reader's shared lock cannot switch
    # to WAL; its cached connection must not keep rollback mode for every later receipt, where a receipt's exclusive
    # write shuts out every governance read.
    def mode() -> str:
        with closing(sqlite3.connect(store.sidecar_path(vault), isolation_level=None)) as conn:
            return conn.execute("PRAGMA journal_mode").fetchone()[0]

    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    receipts._close_receipt_connections()
    with closing(sqlite3.connect(store.sidecar_path(vault), isolation_level=None)) as restore:
        assert restore.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    store._INITIALIZED_SIDECARS.clear()
    reader = sqlite3.connect(store.sidecar_path(vault), isolation_level=None, check_same_thread=False)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM sqlite_master").fetchone()  # holds a shared lock

    def leave() -> None:
        time.sleep(0.5)
        reader.rollback()
        reader.close()

    leaving = threading.Thread(target=leave)
    leaving.start()
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    leaving.join()
    cached = receipts._RECEIPT_CONNECTIONS[store.sidecar_path(vault).resolve()]
    assert cached.state[-1] == "delete"  # the reader refused the switch, so the cached open is in rollback mode
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    reopened = receipts._RECEIPT_CONNECTIONS[store.sidecar_path(vault).resolve()]
    assert reopened is not cached and reopened.state[-1] == "wal"
    with pytest.raises(sqlite3.ProgrammingError):
        cached.connection.execute("SELECT 1")
    assert mode() == "wal"


def test_a_receipt_connection_dropped_while_in_use_stays_open_until_its_last_user_leaves(vault: Path) -> None:
    # A nested receipt that finds the cached open stale drops it from the cache; closing it then would break the
    # outer caller, which is still using it.
    receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})
    with receipts._receipt_connection(vault) as outer:
        assert outer.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        with receipts._receipt_connection(vault) as inner:
            assert inner is not outer
        assert outer.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        outer.execute("SELECT 1")
