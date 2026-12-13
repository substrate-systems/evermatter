"""A read never waits behind the reserved-identity gate, and a refusal names the lock that refused.

The gate orders owners that change identity against the exclusive scanner. Before this
change a reader of a free store queued behind an owner that was itself waiting on a busy
domain, and every refusal said "vault mutation boundary is busy".
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import embeddings, foreground_priority, lexstore, reserved_paths, writer_lease
from evermatter.cli_ops import OpError
from evermatter.writer_lease import LeaseConfig, LeaseManager

TIMEOUT_SECONDS = 4.0
PROMPT_SECONDS = 1.0


def _manager(tmp_path: Path, timeout: float = TIMEOUT_SECONDS) -> LeaseManager:
    return LeaseManager(
        LeaseConfig(state_dir=tmp_path / "state"),
        mutation_timeout_seconds=timeout,
        mutation_poll_interval_seconds=0.01,
    )


@contextlib.contextmanager
def _owner_thread(manager: LeaseManager, vault: Path, domain: str, *, advance: bool = True):
    """Enter the guard on its own thread; yield events for 'inside' and 'release'."""
    inside, release = threading.Event(), threading.Event()
    outcome: list[BaseException] = []

    def run() -> None:
        try:
            with manager.reserved_identity_guard(
                vault, domains={domain}, exclusive=False, advance_generation=advance
            ):
                inside.set()
                release.wait(TIMEOUT_SECONDS * 2)
        except BaseException as error:  # noqa: BLE001 - handed to the test thread
            outcome.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield inside, release
    finally:
        release.set()
        thread.join(TIMEOUT_SECONDS * 2)
    if outcome:
        raise outcome[0]


def _seconds_to_enter(manager: LeaseManager, vault: Path, domain: str, *, advance: bool) -> float:
    started = time.monotonic()
    with manager.reserved_identity_guard(
        vault, domains={domain}, exclusive=False, advance_generation=advance
    ):
        return time.monotonic() - started


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


def test_a_read_of_a_free_store_does_not_queue_behind_an_owner_waiting_on_a_busy_domain(
    tmp_path: Path, vault: Path
) -> None:
    manager = _manager(tmp_path)
    with _owner_thread(manager, vault, "deferred-index-store") as (a_inside, a_release):
        assert a_inside.wait(PROMPT_SECONDS)
        with _owner_thread(manager, vault, "deferred-index-store") as (b_inside, _b_release):
            time.sleep(0.3)  # owner B is now blocked on A's domain
            assert not b_inside.is_set()

            waited = _seconds_to_enter(manager, vault, "embeddings-store", advance=False)

            assert waited < PROMPT_SECONDS
            a_release.set()
            assert b_inside.wait(PROMPT_SECONDS)


def test_a_writer_of_a_free_domain_does_not_queue_behind_an_owner_waiting_on_a_busy_one(
    tmp_path: Path, vault: Path
) -> None:
    manager = _manager(tmp_path)
    with _owner_thread(manager, vault, "deferred-index-store") as (a_inside, a_release):
        assert a_inside.wait(PROMPT_SECONDS)
        with _owner_thread(manager, vault, "deferred-index-store") as (b_inside, _b_release):
            time.sleep(0.3)
            assert not b_inside.is_set()

            waited = _seconds_to_enter(manager, vault, "claims-store", advance=True)

            assert waited < PROMPT_SECONDS
            a_release.set()
            assert b_inside.wait(PROMPT_SECONDS)


def test_the_exclusive_scanner_waits_for_a_domain_holder_and_then_runs(
    tmp_path: Path, vault: Path
) -> None:
    """The scanner drains open owners, and a separate owner can publish while it waits."""
    manager = _manager(tmp_path)
    scanned: list[str] = []
    with _owner_thread(manager, vault, "claims-store", advance=False) as (inside, release):
        assert inside.wait(PROMPT_SECONDS)

        def scan() -> None:
            with manager.reserved_identity_guard(
                vault, domains={"claims-store", "graph-store"}, exclusive=True
            ) as generation:
                scanned.append(generation)

        scanner = threading.Thread(target=scan, daemon=True)
        scanner.start()
        time.sleep(0.3)
        assert scanned == []  # the open reader holds a domain the scanner needs
        assert _seconds_to_enter(manager, vault, "graph-store", advance=True) < PROMPT_SECONDS
        release.set()
        scanner.join(PROMPT_SECONDS * 2)

    assert len(scanned) == 1


def test_a_catalogue_with_repeated_generation_changes_finishes_without_locking_out_readers(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _manager(tmp_path)
    contender = _manager(tmp_path, timeout=0.1)
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    scanning, release = threading.Event(), threading.Event()
    real_walk = reserved_paths.IdentityCatalogue.from_vault
    walks = 0

    def churn_then_hold(cls, root, **kwargs):
        nonlocal walks
        walks += 1
        if walks <= 2:
            with manager.reserved_identity_guard(
                root, domains={"governance-tree"}, exclusive=False,
            ):
                pass  # An owner crosses each optimistic sample.
        else:
            scanning.set()
            assert release.wait(TIMEOUT_SECONDS)
        return real_walk(root, **kwargs)

    def sliced_read_lost_its_generation(*args, **kwargs):
        raise reserved_paths._IdentityBuildDeferred()

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(churn_then_hold))
    monkeypatch.setattr(reserved_paths, "_walk_resumable_identity_fallback", sliced_read_lost_its_generation)
    reserved_paths.schedule_identity_catalogue_warm(vault, defer_projections=True)
    try:
        assert scanning.wait(TIMEOUT_SECONDS)
        assert _seconds_to_enter(contender, vault, "governance-tree", advance=False) < PROMPT_SECONDS
        with pytest.raises(OpError) as refused:
            _seconds_to_enter(contender, vault, "governance-tree", advance=True)
        assert refused.value.details["coordinator"] == "identity_gate"
    finally:
        release.set()
    assert reserved_paths.await_identity_catalogue_warm(vault, TIMEOUT_SECONDS)
    assert reserved_paths.identity_projection_wait(vault) == 0


def test_catalogue_samples_wait_for_an_owner_that_advanced_in_another_process(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = vault / "Knowledge Base" / "_Governance" / "policy.md"
    private.parent.mkdir(parents=True)
    entered = tmp_path / "owner-entered"
    manager = _manager(tmp_path, timeout=0.1)
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    retrying = threading.Event()
    retry = foreground_priority.wait_for_retry

    def note_retry(seconds):
        retrying.set()
        retry(seconds)

    monkeypatch.setattr(foreground_priority, "wait_for_retry", note_retry)
    hold_and_publish = """
import sys
from pathlib import Path
from evermatter.writer_lease import LeaseConfig, LeaseManager

state, vault, private, entered = map(Path, sys.argv[1:])
manager = LeaseManager(LeaseConfig(state_dir=state))
with manager.reserved_identity_guard(vault, domains={'governance-tree'}, exclusive=False):
    entered.touch()
    sys.stdin.read()
    private.write_bytes(b'policy')
"""
    with subprocess.Popen(
        [sys.executable, "-c", hold_and_publish, str(manager.config.state_dir), str(vault), str(private), str(entered)],
        stdin=subprocess.PIPE,
    ) as owner:
        try:
            deadline = time.monotonic() + 10
            while not entered.exists() and owner.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entered.exists() and not private.exists()
            with pytest.raises(OpError, match="MUTATION_BUSY"):
                with reserved_paths._identity_coordination_scope(vault, deadline=time.monotonic() + 0.1):
                    pytest.fail("the owner has advanced but has not finished its publication")
            reserved_paths.schedule_identity_catalogue_warm(vault, defer_projections=True)
            assert retrying.wait(TIMEOUT_SECONDS)
            assert reserved_paths.identity_projection_wait(vault) > 0
            assert not reserved_paths.identity_catalogue_ready(vault)
        finally:
            owner.stdin.close()
            try:
                owner.wait(timeout=10)
            except subprocess.TimeoutExpired:
                owner.kill()
    assert owner.returncode == 0

    assert reserved_paths.await_identity_catalogue_warm(vault, TIMEOUT_SECONDS)
    assert reserved_paths.identity_projection_wait(vault) == 0
    inventory = reserved_paths._baseline_identity_catalogue(vault)
    assert any(("governance-tree", "Knowledge Base/_Governance/policy.md") in names
               for names in inventory.published_paths.values())
    assert reserved_paths.identity_catalogue_refusal(vault) is None


def test_an_identity_changing_owner_is_admitted_while_readers_keep_taking_its_domain(
    tmp_path: Path, vault: Path
) -> None:
    """A stream of short readers of its domain must not starve an owner that changes identity."""
    manager = _manager(tmp_path, timeout=3.0)
    stop = threading.Event()

    def read_loop() -> None:
        while not stop.is_set():
            with manager.reserved_identity_guard(
                vault, domains={"claims-store"}, exclusive=False, advance_generation=False
            ):
                time.sleep(0.005)
            time.sleep(0.0005)

    readers = [threading.Thread(target=read_loop, daemon=True) for _ in range(4)]
    for reader in readers:
        reader.start()
    try:
        time.sleep(0.1)
        seconds = _seconds_to_enter(manager, vault, "claims-store", advance=True)
    finally:
        stop.set()
        for reader in readers:
            reader.join(TIMEOUT_SECONDS)

    assert seconds < 1.5



def test_the_exclusive_scanner_is_admitted_while_readers_keep_its_domains_busy(
    tmp_path: Path, vault: Path
) -> None:
    """A scanner that released every lock at each busy domain needed an instant with all of them
    free, so a stream of short readers made it miss its deadline and the inventory never warmed."""
    manager = _manager(tmp_path, timeout=3.0)
    domains = ["claims-store", "deferred-index-store", "embeddings-store", "governance-tree",
               "graph-store", "write-intake-store"]
    stop = threading.Event()

    def read_loop(offset: int) -> None:
        turn = offset
        while not stop.is_set():
            with manager.reserved_identity_guard(
                vault, domains={domains[turn % len(domains)]}, exclusive=False, advance_generation=False
            ):
                time.sleep(0.005)
            turn += 1
            time.sleep(0.0005)

    readers = [threading.Thread(target=read_loop, args=(offset,), daemon=True) for offset in range(8)]
    for reader in readers:
        reader.start()
    try:
        time.sleep(0.1)
        for _ in range(3):
            with manager.reserved_identity_guard(
                vault, domains=set(domains), exclusive=True, advance_generation=False,
                deadline=time.monotonic() + 2.0,
            ):
                pass
    finally:
        stop.set()
        for reader in readers:
            reader.join(TIMEOUT_SECONDS)


def test_a_scanner_waiting_for_a_later_domain_does_not_hold_the_earlier_ones(
    tmp_path: Path, vault: Path
) -> None:
    """A scanner that kept the domains it won while it waited for a busy later one made a reader of
    an early domain wait out the later domain's whole hold, where it had run at once before."""
    manager = _manager(tmp_path)
    scan = threading.Thread(
        target=lambda: _scan_domains(manager, vault, {"claims-store", "write-intake-store"}),
        daemon=True,
    )
    with _owner_thread(manager, vault, "write-intake-store") as (inside, release):
        assert inside.wait(PROMPT_SECONDS)
        scan.start()
        time.sleep(0.2)  # The scan has taken claims-store, if it ever would, and waits for the busy one.
        reader_wait = _seconds_to_enter(manager, vault, "claims-store", advance=False)
        assert reader_wait < PROMPT_SECONDS
        assert scan.is_alive(), "the scanner must still wait, or the reader proved nothing"
    scan.join(TIMEOUT_SECONDS)
    assert not scan.is_alive()


def test_a_scanner_waiting_for_the_gate_does_not_hold_its_domains(tmp_path: Path, vault: Path) -> None:
    """A scanner that kept its domains while it waited for the gate made a domain read wait out
    another scan's whole gate hold, where it had run at once before."""
    manager = _manager(tmp_path)
    gate_held, release_gate = threading.Event(), threading.Event()

    def reading_scan() -> None:
        # Like the identity fallback walk: it holds the gate and lets domain readers through.
        with manager.reserved_identity_guard(
            vault, domains={"claims-store"}, exclusive=True, allow_domain_reads=True,
            advance_generation=False,
        ):
            gate_held.set()
            release_gate.wait(TIMEOUT_SECONDS * 2)

    holder = threading.Thread(target=reading_scan, daemon=True)
    scan = threading.Thread(target=lambda: _scan_domains(manager, vault, {"claims-store"}), daemon=True)
    holder.start()
    try:
        assert gate_held.wait(PROMPT_SECONDS)
        scan.start()
        time.sleep(0.2)  # The scan has taken claims-store, if it ever would, and waits for the gate.
        reader_wait = _seconds_to_enter(manager, vault, "claims-store", advance=False)
        assert reader_wait < PROMPT_SECONDS
        assert scan.is_alive(), "the scanner must still wait, or the reader proved nothing"
    finally:
        release_gate.set()
        holder.join(TIMEOUT_SECONDS)
    scan.join(TIMEOUT_SECONDS)
    assert not scan.is_alive()


def _scan_domains(manager: LeaseManager, vault: Path, domains: set[str]) -> None:
    with manager.reserved_identity_guard(vault, domains=domains, exclusive=True, advance_generation=False):
        pass


def test_an_owner_that_waits_past_its_deadline_is_refused_naming_its_domain(
    tmp_path: Path, vault: Path
) -> None:
    manager = _manager(tmp_path, timeout=0.3)
    with _owner_thread(manager, vault, "deferred-index-store") as (inside, _release):
        assert inside.wait(PROMPT_SECONDS)
        with pytest.raises(OpError) as refused:
            with manager.reserved_identity_guard(
                vault, domains={"deferred-index-store"}, exclusive=False
            ):
                pass

    assert refused.value.code == "MUTATION_BUSY"
    assert refused.value.details["coordinator"] == "identity_domain"
    assert refused.value.details["coordinator_name"] == "deferred-index-store"
    assert "boundary" not in refused.value.message


@pytest.mark.parametrize("exclusive", [False, True])
def test_an_owner_does_not_retry_a_lock_after_its_deadline(tmp_path, vault, monkeypatch, exclusive):
    manager = _manager(tmp_path)
    try_hold = writer_lease.VaultMutationCoordinator.try_hold

    @contextlib.contextmanager
    def brief_contention(lock, **options):
        if lock.name == "claims-store":
            yield False  # It releases immediately after the initial probe sees it held.
        else:
            with try_hold(lock, **options) as held:
                yield held

    monkeypatch.setattr(writer_lease.VaultMutationCoordinator, "try_hold", brief_contention)
    with pytest.raises(OpError) as refused:
        with manager.reserved_identity_guard(
            vault, domains={"claims-store"}, exclusive=exclusive, deadline=time.monotonic(),
        ):
            pytest.fail("a previous miss cannot retry without budget")
    assert refused.value.details["coordinator_name"] == "claims-store"


def test_a_refusal_at_the_vault_boundary_still_says_so(tmp_path: Path, vault: Path) -> None:
    manager = _manager(tmp_path, timeout=0.2)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with manager.mutation_guard(vault):
            held.set()
            release.wait(TIMEOUT_SECONDS)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    try:
        assert held.wait(PROMPT_SECONDS)
        with pytest.raises(OpError) as refused:
            with manager.mutation_guard(vault):
                pass
    finally:
        release.set()
        thread.join(TIMEOUT_SECONDS)

    assert refused.value.details["coordinator"] == "vault_boundary"
    assert refused.value.message == "vault mutation boundary is busy"


def test_a_search_connect_to_an_existing_store_does_not_advance_the_identity_generation(
    tmp_path: Path,
) -> None:
    state_dir = writer_lease.active_manager().config.state_dir

    def generation(root: Path) -> str:
        return writer_lease._read_reserved_identity_generation(state_dir, root)

    lexical_root = tmp_path / "lexical"
    page = lexical_root / "Knowledge Base" / "alpha.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: insight\ntitle: alpha\nupdated: 2026-01-01\n---\n# alpha\n\nbody\n")
    lexstore.reset_memo()
    lexstore.clear_stores()
    assert lexstore.search_bm25(lexical_root, "body", k=3, scope="kb") is not None
    before = generation(lexical_root)
    lexstore.clear_stores()
    assert lexstore.search_bm25(lexical_root, "body", k=3, scope="kb") is not None
    assert generation(lexical_root) == before

    embedding_root = tmp_path / "embedding"
    (embedding_root / "Knowledge Base").mkdir(parents=True)
    embeddings.clear_embedding_indexes()
    seed = embeddings.EmbeddingIndex(embedding_root)
    vector = np.zeros((1, embeddings.VECTOR_DIM), dtype=np.float32)
    seed.upsert_file("a.md", ["a"], vector, 1.0)
    before = generation(embedding_root)
    embeddings.EmbeddingIndex(embedding_root)._connect().close()
    assert generation(embedding_root) == before


def test_a_narrow_command_journals_its_own_vault_boundary_hold(tmp_path: Path, monkeypatch) -> None:
    """A later short hold of another lock must not replace the boundary hold in the row."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    manager = LeaseManager(LeaseConfig(state_dir=tmp_path / "state"))
    vault = tmp_path / "vault"
    vault.mkdir()

    def leaf(_vault: Path) -> str:
        with manager.mutation_guard(vault):
            time.sleep(0.3)
        with manager.reserved_identity_guard(vault, domains={"review-state"}, exclusive=False):
            pass
        return "ok"

    command = SimpleNamespace(name="edit_memory", read_only=False, leaf=leaf)
    assert manager.invoke(command, (vault,), {}, mutation_request_id="req-narrow") == "ok"

    lines = (tmp_path / "logs" / "mutations.jsonl").read_text(encoding="utf-8").splitlines()
    (record,) = [json.loads(line) for line in lines]
    assert record["boundary_hold_ms"] >= 300
