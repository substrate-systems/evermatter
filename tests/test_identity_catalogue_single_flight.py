"""Cold private-identity inventory construction is single-flighted and versioned.

Concurrent startup readers used to each build the same inventory; generation
churn then invalidated every optimistic scan and forced one caller into a
whole-vault locked scan while it held the all-domain reserved-identity gate.
These tests pin the repair: exactly one cold build, a catalogue that carries the
reserved-identity generation it was proved against, a non-blocking readiness
mode that neither scans nor takes the gate, and unchanged fail-closed alias
refusal on both the warm and the rebuilt-after-mismatch path.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from evermatter import (
    call_spans,
    commands,
    foreground_priority,
    held_fs,
    readiness,
    request_budget,
    reserved_paths,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance import policy

CALLERS = 8


def _vault(tmp_path: Path) -> Path:
    vault_root = tmp_path / "vault"
    (vault_root / "Knowledge Base" / "Notes").mkdir(parents=True)
    (vault_root / "Knowledge Base" / "Notes" / "note.md").write_text(
        "# Note\n", encoding="utf-8"
    )
    return vault_root


def _manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mutation_timeout_seconds: float = 5.0,
) -> writer_lease.LeaseManager:
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "state"),
        mutation_timeout_seconds=mutation_timeout_seconds,
    )
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    return manager


def _current_token(
    manager: writer_lease.LeaseManager, vault_root: Path
) -> str:
    """The shared token, read the way the coordination scope reads it."""

    return writer_lease._read_reserved_identity_generation(
        manager.config.state_dir, vault_root
    )


def _bump_generation(vault_root: Path) -> None:
    """Advance the shared token the way an exact owner of in-vault names does before publishing."""

    with reserved_paths._subsystem_authority_scope("original_pool"):
        with reserved_paths._identity_coordination_scope(
            vault_root,
            descriptor_ids=("original-pool",),
        ):
            pass


def _run_callers(target, count: int = CALLERS) -> list[threading.Thread]:
    threads = [
        threading.Thread(target=target, name=f"catalogue-caller-{index}", daemon=True)
        for index in range(count)
    ]
    for thread in threads:
        thread.start()
    return threads


def test_c1_concurrent_cold_callers_cause_exactly_one_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C1: N concurrent cold callers build the inventory once, never N times."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    builds = 0
    counter_lock = threading.Lock()
    build_entered = threading.Event()
    release_build = threading.Event()
    followers_parked = threading.Event()
    parked = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def counted_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        with counter_lock:
            builds += 1
            if builds == CALLERS:
                # Base-code signal: every caller reached its own cold build.
                followers_parked.set()
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(counted_from_vault),
    )

    # Park detection: on the repaired code a follower waits inside the flight
    # rather than starting a build, so the wait is where arrival is observable.
    flight_wait = getattr(reserved_paths, "_await_baseline_flight", None)
    if flight_wait is not None:

        def counted_wait(flight, timeout: float):
            nonlocal parked
            with counter_lock:
                parked += 1
                if parked == CALLERS - 1:
                    followers_parked.set()
            return flight_wait(flight, timeout)

        monkeypatch.setattr(reserved_paths, "_await_baseline_flight", counted_wait)

    results: list[reserved_paths.IdentityCatalogue] = []
    failures: list[BaseException] = []
    timings: list[list[dict]] = []

    def call() -> None:
        token = threading.current_thread().name
        handle = call_spans.MCP_CALL_TOKEN.set(token)
        try:
            results.append(reserved_paths._baseline_identity_catalogue(vault_root))
        except BaseException as error:  # noqa: BLE001 - preserve worker failure
            failures.append(error)
        finally:
            timings.append(call_spans.pop_call_spans(token))
            call_spans.MCP_CALL_TOKEN.reset(handle)

    threads = _run_callers(call)
    assert build_entered.wait(20)
    assert followers_parked.wait(20)
    release_build.set()
    for thread in threads:
        thread.join(20)

    assert [thread.name for thread in threads if thread.is_alive()] == []
    assert failures == []
    assert builds == 1
    assert len(results) == CALLERS
    first = results[0]
    assert all(result.identities == first.identities for result in results)
    build_spans = [
        row for call in timings for row in call
        if row["name"] == "reserved.identity.baseline_build"
    ]
    wait_spans = [
        row for call in timings for row in call
        if row["name"] == "reserved.identity.baseline_wait"
    ]
    assert len(build_spans) == 1
    assert len(wait_spans) == CALLERS - 1
    for row in build_spans + wait_spans:
        assert row["count"] == 1 and row["ms"] >= 0
        # thread_waits is counted only where the platform counts a thread's own waits.
        cpu = {call_spans.THREAD_CPU_US, call_spans.PROCESS_CPU_US}
        assert cpu <= set(row["fields"]) <= call_spans.CPU_FIELDS


def test_c2_generation_bump_rejects_the_stale_catalogue_and_rebuild_catches_the_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C2: a bumped generation rejects the catalogue; the rebuild still aliases."""

    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)

    stale = reserved_paths._baseline_identity_catalogue(vault_root)
    proved = stale.generation
    assert proved is not None
    assert proved == _current_token(manager, vault_root)

    # An alias the stale inventory cannot know about: the private family and an
    # ordinary spelling are one physical file, created after the snapshot.
    kb = vault_root / "Knowledge Base"
    private = kb / ".embeddings.sqlite"
    private.write_bytes(b"private index bytes")
    alias = kb / "Notes" / "ordinary.bin"
    os.link(private, alias)
    alias_identity = reserved_paths._lstat_identity(alias)
    assert stale.descriptor_for(alias_identity) is None

    # Another process's owner advances the token: this process sees only the token move.
    writer_lease._bump_reserved_identity_generation(manager.config.state_dir, vault_root)
    current = _current_token(manager, vault_root)
    assert current != proved

    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is False
    assert reserved_paths.identity_catalogue_ready(vault_root) is False

    rebuilt = reserved_paths._baseline_identity_catalogue(vault_root)
    assert rebuilt is not stale
    assert rebuilt.generation is not None
    assert rebuilt.generation != proved
    assert rebuilt.descriptor_for(alias_identity) == "embeddings-store"

    with pytest.raises(reserved_paths.ReservedPathLeafError) as error:
        reserved_paths.read_generic_bytes(
            vault_root,
            "Knowledge Base/Notes/ordinary.bin",
        )
    assert error.value.code == "RESERVED_PATH"


def test_c2_revalidation_keeps_a_catalogue_whose_generation_still_matches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C2: an unchanged generation is not an excuse to discard a proved inventory."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    built = reserved_paths._baseline_identity_catalogue(vault_root)
    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is True
    assert reserved_paths.identity_catalogue_ready(vault_root) is True
    assert reserved_paths._baseline_identity_catalogue(vault_root) is built


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory enumeration race")
@pytest.mark.parametrize("coordinated", [True, False])
def test_cold_read_handles_a_name_retired_during_identity_enumeration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coordinated: bool,
) -> None:
    """Owner churn recovers; unproved scan failures and private aliases refuse."""

    from evermatter import _held_fs_posix

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    kb = vault_root / "Knowledge Base"
    private = kb / ".embeddings.sqlite"
    private.write_bytes(b"private index bytes")
    alias = kb / "Notes" / "ordinary.bin"
    os.link(private, alias)
    transient = kb / "Notes" / "transient.md"
    transient.write_text("# Retiring note\n", encoding="utf-8")
    original_names = _held_fs_posix._names

    def retire_listed_name(descriptor):
        names = list(original_names(descriptor))
        parent = transient.parent.stat()
        held = os.fstat(descriptor)
        if transient.name in names and (held.st_dev, held.st_ino) == (
            parent.st_dev, parent.st_ino
        ):
            if coordinated:
                with reserved_paths._subsystem_authority_scope("original_pool"):
                    with reserved_paths._identity_coordination_scope(
                        vault_root, descriptor_ids=("original-pool",)
                    ):
                        transient.unlink()
            else:
                transient.unlink()
        return iter(names)

    monkeypatch.setattr(_held_fs_posix, "_names", retire_listed_name)
    if not coordinated:
        with pytest.raises(RuntimeError, match="could not enumerate"):
            reserved_paths.read_generic_bytes(vault_root, "Knowledge Base/Notes/note.md")
        assert reserved_paths.identity_catalogue_ready(vault_root) is False
        return

    assert reserved_paths.read_generic_bytes(
        vault_root, "Knowledge Base/Notes/note.md"
    ).data == b"# Note\n"
    with pytest.raises(reserved_paths.ReservedPathLeafError) as error:
        reserved_paths.read_generic_bytes(vault_root, "Knowledge Base/Notes/ordinary.bin")
    assert error.value.code == "RESERVED_PATH"


def test_c3_readiness_reports_cold_without_scanning_or_taking_the_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C3: an interactive caller learns 'not ready' with no scan and no gate."""

    vault_root = _vault(tmp_path)
    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(
            lambda cls, root: pytest.fail("non-blocking readiness scanned the vault")
        ),
    )
    monkeypatch.setattr(
        writer_lease,
        "active_manager",
        lambda: pytest.fail("non-blocking readiness took the all-domain identity gate"),
    )

    assert reserved_paths.identity_catalogue_ready(vault_root) is False


def test_c4_physical_alias_conflict_is_refused_on_the_warm_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C4 (negative guard): warm-path alias refusal is identical before and after."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    kb = vault_root / "Knowledge Base"
    private = kb / ".embeddings.sqlite"
    private.write_bytes(b"private index bytes")
    alias = kb / "Notes" / "ordinary.bin"
    os.link(private, alias)

    catalogue = reserved_paths._baseline_identity_catalogue(vault_root)
    assert (
        catalogue.descriptor_for(reserved_paths._lstat_identity(alias))
        == "embeddings-store"
    )

    for _repeat in range(2):
        with pytest.raises(reserved_paths.ReservedPathLeafError) as error:
            reserved_paths.read_generic_bytes(
                vault_root,
                "Knowledge Base/Notes/ordinary.bin",
            )
        assert error.value.code == "RESERVED_PATH"

    with pytest.raises(reserved_paths.ReservedPathLeafError) as reserved_error:
        reserved_paths.read_generic_bytes(
            vault_root,
            "Knowledge Base/.embeddings.sqlite",
        )
    assert reserved_error.value.code == "RESERVED_PATH"


def test_c5_a_failed_build_releases_the_flight_and_never_hangs_a_follower(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C5: one shared failure, no hung followers, and the next caller retries."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    attempts = 0
    counter_lock = threading.Lock()
    build_entered = threading.Event()
    release_build = threading.Event()
    followers_parked = threading.Event()
    parked = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def failing_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal attempts
        with counter_lock:
            attempts += 1
            first = attempts == 1
            if attempts == CALLERS:
                followers_parked.set()
        if not first:
            return original_from_vault(cls, root)
        build_entered.set()
        assert release_build.wait(20)
        raise RuntimeError("reserved identity catalogue could not acquire the vault")

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(failing_from_vault),
    )

    flight_wait = getattr(reserved_paths, "_await_baseline_flight", None)
    if flight_wait is not None:

        def counted_wait(flight, timeout: float):
            nonlocal parked
            with counter_lock:
                parked += 1
                if parked == CALLERS - 1:
                    followers_parked.set()
            return flight_wait(flight, timeout)

        monkeypatch.setattr(reserved_paths, "_await_baseline_flight", counted_wait)

    failures: list[BaseException] = []
    successes: list[reserved_paths.IdentityCatalogue] = []

    def call() -> None:
        try:
            successes.append(reserved_paths._baseline_identity_catalogue(vault_root))
        except BaseException as error:  # noqa: BLE001 - preserve worker failure
            failures.append(error)

    threads = _run_callers(call)
    assert build_entered.wait(20)
    assert followers_parked.wait(20)
    release_build.set()
    for thread in threads:
        thread.join(20)

    assert [thread.name for thread in threads if thread.is_alive()] == []
    assert successes == []
    assert len(failures) == CALLERS
    assert all(isinstance(error, RuntimeError) for error in failures)
    # The failed build was shared, not repeated once per caller.
    assert attempts == 1

    retried = reserved_paths._baseline_identity_catalogue(vault_root)
    assert retried.generation is not None
    assert attempts == 2
    assert reserved_paths.identity_catalogue_ready(vault_root) is True


@pytest.mark.parametrize("budgeted", [False, True], ids=["background-follower", "request-follower"])
def test_a_stopped_leader_is_not_a_failure_its_followers_inherit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    budgeted: bool,
) -> None:
    """A stoppable pass can lead the cold build, and its stop ends only that pass. A follower
    with no request budget, that is not stoppable or is another pass with its own stop, builds
    in the leader's place and gets the catalogue it got before the walk had cancellation points:
    neither the leader's cancellation nor a refusal. A follower on a request budget never walks
    past its deadline; it gets the typed unavailable outcome it gets when its wait runs out."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    stop = threading.Event()
    build_entered = threading.Event()
    follower_parked = threading.Event()
    release_build = threading.Event()
    walks = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def held_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal walks
        walks += 1
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue, "from_vault", classmethod(held_from_vault)
    )
    flight_wait = reserved_paths._await_baseline_flight

    def counted_wait(flight, timeout: float):
        follower_parked.set()
        return flight_wait(flight, timeout)

    monkeypatch.setattr(reserved_paths, "_await_baseline_flight", counted_wait)

    leader_outcome: list[BaseException] = []
    follower_outcome: list[BaseException] = []
    follower_built: list[reserved_paths.IdentityCatalogue] = []

    def lead() -> None:
        try:
            with foreground_priority.bulk(stop=stop):
                reserved_paths._baseline_identity_catalogue(vault_root)
        except BaseException as error:  # noqa: BLE001 - the leader's stop is the case under test
            leader_outcome.append(error)

    def follow() -> None:
        # Long enough that the follower is still inside its wait when the leader ends.
        seconds = request_budget.DELIVERY_RESERVE_SECONDS + reserved_paths._FOLLOWER_GUARD_RESERVE_SECONDS + 5.0
        token = request_budget.set_current(request_budget.RequestBudget(seconds=seconds) if budgeted else None)
        try:
            with foreground_priority.bulk():
                follower_built.append(reserved_paths._baseline_identity_catalogue(vault_root))
        except BaseException as error:  # noqa: BLE001 - what a follower is handed is the case under test
            follower_outcome.append(error)
        finally:
            request_budget.reset_current(token)

    leader = threading.Thread(target=lead, name="catalogue-leader", daemon=True)
    leader.start()
    assert build_entered.wait(20)
    follower = threading.Thread(target=follow, name="catalogue-follower", daemon=True)
    follower.start()
    assert follower_parked.wait(20)
    stop.set()
    release_build.set()
    leader.join(20)
    follower.join(20)

    assert not leader.is_alive() and not follower.is_alive()
    assert [type(error) for error in leader_outcome] == [foreground_priority.BulkCancelled]
    if budgeted:
        assert follower_built == []
        assert [type(error) for error in follower_outcome] == [reserved_paths.ReservedPathLeafError]
        assert str(follower_outcome[0]) == "CAPABILITY_UNAVAILABLE"
        assert walks == 1  # the leader's only: a request never walks past its own deadline
        return
    assert follower_outcome == []
    assert len(follower_built) == 1 and follower_built[0].generation is not None
    assert walks == 2
    assert reserved_paths._baseline_identity_catalogue(vault_root) is follower_built[0]


def test_every_non_nested_build_path_stamps_the_token_its_scan_validated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The locked fail-safe proves its inventory too, not only the seqlock path.

    Both optimistic attempts are made to lose their seqlock by bumping the
    shared token across each walk, as an owner that then ends without saying what
    it changed. So the build falls through to the fail-safe branch that holds the
    gate for the whole scan.  That branch reads a token as well, and the
    inventory it returns must carry it.
    """

    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)

    walks = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def churning_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal walks
        walks += 1
        # Only the two optimistic walks run outside the gate; bumping inside the
        # fail-safe's own scope would wait on the gate that scope is holding.
        if walks <= 2:
            writer_lease._bump_reserved_identity_generation(manager.config.state_dir, vault_root)
        return original_from_vault(cls, root)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(churning_from_vault),
    )

    catalogue = reserved_paths._baseline_identity_catalogue(vault_root)

    assert walks == 3
    assert catalogue.generation is not None
    assert catalogue.generation == _current_token(manager, vault_root)
    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is True


@pytest.mark.parametrize("background", [False, True], ids=["foreground", "background"])
@pytest.mark.parametrize("changed_first", [True, False], ids=["before the names are read", "after"])
def test_a_private_name_that_changes_during_the_walk_is_read_again_without_another_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed_first: bool, background: bool,
) -> None:
    """Catches a start that keeps every save waiting for a whole walk because one save crossed the free ones, and a list
    that then misses what the save changed."""
    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)
    owner = reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID
    rewritten, retired, new = names = [
        f"Knowledge Base/Notes/{note}.md{reserved_paths.RELATIONS_FILE_SUFFIX}" for note in ("one", "two", "three")]
    for name in (rewritten, retired):
        (vault_root / name).write_bytes(b"{}\n")

    def save() -> None:
        with reserved_paths._subsystem_authority_scope("vault_store.relationships"):
            with reserved_paths._identity_coordination_scope(vault_root, descriptor_ids=(owner,)):
                (vault_root / rewritten).rename(vault_root / new)
                (vault_root / rewritten).write_bytes(b"{}\n")
                (vault_root / retired).unlink()
                reserved_paths._note_identity_changes(vault_root, owner, names)

    walks = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def crossed_from_vault(cls, root, **how):
        nonlocal walks
        assert not reserved_paths._identity_coordination_active(vault_root), "no save waits for this walk"
        walks += 1
        if changed_first:
            save()
        found = original_from_vault(cls, root, **how)
        if not changed_first:
            save()
        return found

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(crossed_from_vault))

    catalogue = reserved_paths._baseline_identity_catalogue(vault_root, background=background)

    assert walks == 1
    assert catalogue.generation == _current_token(manager, vault_root)
    for name in (rewritten, new):
        assert catalogue.descriptor_for(reserved_paths._lstat_identity(vault_root / name)) == owner
    assert {name for entries in catalogue.published_paths.values() for _owner, name in entries} == {rewritten, new}


def _a_private_write(vault_root: Path, writer: str) -> tuple[object, str, str, str, Callable[[], object]]:
    """The native call that makes the name, as object and attribute, then the owner, the name and the write."""
    knowledge = vault_root / "Knowledge Base"
    relations = reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID
    first, second = (f"Knowledge Base/Notes/{note}.md{reserved_paths.RELATIONS_FILE_SUFFIX}" for note in ("one", "two"))

    def install() -> None:
        content = b"an original"
        with reserved_paths._subsystem_authority_scope("original_pool"), reserved_paths._stage_owner_chunks(
            vault_root, vault_root / original, "original-pool", held_fs.Chunks(lambda: [content]),
            expected_sha256=hashlib.sha256(content).hexdigest(), expected_size=len(content),
        ) as staged:
            reserved_paths._install_staged_owner(staged)

    def publish() -> None:
        with reserved_paths._subsystem_authority_scope("vault_store.relationships"):
            reserved_paths._publish_owner_bytes(vault_root, vault_root / first, relations, b"{}\n")

    def move() -> None:
        with reserved_paths._subsystem_authority_scope("vault_store.relationships"):
            reserved_paths._move_owner_file(
                vault_root, vault_root / first, relations, vault_root / second, relations, replace=False)

    def mirror() -> None:
        reviewed = policy.observe_authoring_snapshot(vault_root)
        with reserved_paths._owner_authority_scope("govern_memory"):
            assert policy.mirror_authoring_workspace(vault_root, reviewed=reviewed, target_documents=(
                ("scopes/a.yaml", b"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths:\n  - Notes/**\n"),
            )) == "pending"

    original = f"Knowledge Base/{reserved_paths.ORIGINAL_POOL_DIRNAME}/original.blob"
    if writer == "install":
        return held_fs, "install_temporary", "original-pool", original, install
    if writer == "publish":
        return held_fs, "publish_bytes", relations, first, publish
    if writer == "move":
        (vault_root / first).write_bytes(b"{}\n")
        with held_fs.acquire(vault_root).require() as filesystem:
            return type(filesystem), "rename", relations, second, move
    (knowledge / "_Governance" / "scopes").mkdir(parents=True)
    return held_fs, "publish_bytes", "governance-tree", "Knowledge Base/_Governance/scopes/a.yaml", mirror


@pytest.mark.parametrize("fails", ["during the walk", "after the walk", "before its effect"])
@pytest.mark.parametrize("writer", ["install", "publish", "move", "mirror"])
def test_a_private_file_whose_owner_fails_right_after_making_it_is_in_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str, fails: str,
) -> None:
    """Catches a list that counts as proved and lacks a private file, because the owner failed before it registered the
    name, and a whole walk for each try of a write that is refused."""
    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)
    place, native, owner, name, write = _a_private_write(vault_root, writer)
    call = getattr(place, native)

    def failing(*arguments, **named):
        if fails != "before its effect":
            call(*arguments, **named).require()
        return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "the disk went away"))

    def save() -> None:
        with monkeypatch.context() as broken, suppress(RuntimeError, OSError, held_fs.HeldFsError):
            broken.setattr(place, native, failing)
            write()

    walks = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def crossed_from_vault(cls, root, **how):
        nonlocal walks
        walks += 1
        found = original_from_vault(cls, root, **how)
        if walks == 1 and fails == "during the walk":
            save()
        return found

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(crossed_from_vault))
    catalogue = reserved_paths._baseline_identity_catalogue(vault_root)
    if fails != "during the walk":
        save()
        catalogue = reserved_paths._baseline_identity_catalogue(vault_root)

    made = fails != "before its effect"
    assert (vault_root / name).exists() == made
    assert walks == (2 if made else 1)
    assert ((owner, name) in {entry for entries in catalogue.published_paths.values() for entry in entries}) == made
    if made:
        assert catalogue.generation == _current_token(manager, vault_root)
        assert catalogue.descriptor_for(reserved_paths._lstat_identity(vault_root / name)) == owner


@pytest.mark.parametrize("writer", ["publish", "move", "mirror", "refused stage"])
def test_a_private_folder_that_a_write_makes_during_the_walk_is_in_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str,
) -> None:
    """Catches a list that counts as proved and lacks a private folder, because the owner registers only the file in it."""
    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)
    text = b"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths:\n  - Notes/**\n"
    governance = vault_root / "Knowledge Base" / "_Governance"
    owner, folder = "governance-tree", governance / "scopes"
    if writer == "move":
        (governance / "aside").mkdir(parents=True)
        (governance / "aside" / "a.yaml").write_bytes(text)
    elif writer == "refused stage":
        owner, folder = "original-pool", vault_root / "Knowledge Base" / reserved_paths.ORIGINAL_POOL_DIRNAME / "sha256"
    with held_fs.acquire(vault_root).require() as filesystem:
        native = type(filesystem)
    opened = native.file

    def refuses(self, parent, leaf, **how):
        if how.get("create"):
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "the disk is full"))
        return opened(self, parent, leaf, **how)

    def save() -> None:
        if writer == "refused stage":
            with monkeypatch.context() as broken, reserved_paths._subsystem_authority_scope("original_pool"):
                broken.setattr(native, "file", refuses)
                with pytest.raises(held_fs.HeldFsError, match="the disk is full"), reserved_paths._stage_owner_chunks(
                    vault_root, folder / "original.blob", owner, held_fs.Chunks(lambda: [b"x"]),
                    expected_sha256=hashlib.sha256(b"x").hexdigest(), expected_size=1,
                ):
                    pytest.fail("the stage was refused")
            return
        reviewed = policy.observe_authoring_snapshot(vault_root)
        with reserved_paths._owner_authority_scope("govern_memory"):
            if writer == "publish":
                reserved_paths._publish_owner_bytes(vault_root, folder / "a.yaml", owner, text)
            elif writer == "move":
                reserved_paths._move_owner_file(
                    vault_root, governance / "aside" / "a.yaml", owner, folder / "a.yaml", owner, replace=False)
            else:
                with monkeypatch.context() as broken:
                    broken.setattr(held_fs, "publish_bytes", lambda *_arguments, **_named: held_fs.HeldResult(
                        error=held_fs.HeldFsError("IO_REFUSED", "the disk is full")))
                    assert policy.mirror_authoring_workspace(
                        vault_root, reviewed=reviewed, target_documents=(("scopes/a.yaml", text),)) == "pending"

    walks = 0
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def crossed_from_vault(cls, root, **how):
        nonlocal walks
        walks += 1
        found = original_from_vault(cls, root, **how)
        if walks == 1:
            save()
        return found

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(crossed_from_vault))
    catalogue = reserved_paths._baseline_identity_catalogue(vault_root)

    assert folder.is_dir() and walks == 1
    assert catalogue.generation == _current_token(manager, vault_root)
    names = {entry for entries in catalogue.published_paths.values() for entry in entries}
    for made in (folder, folder.parent):
        assert (owner, made.relative_to(vault_root).as_posix()) in names


def test_c6_a_follower_that_outwaits_its_budget_gets_the_typed_unavailable_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C6: the bounded wait ends in the typed outcome, never in a second build."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(reserved_paths, "_FLIGHT_WAIT_SECONDS", 0.05)

    builds = 0
    build_entered = threading.Event()
    release_build = threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def parked_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        builds += 1
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(parked_from_vault),
    )

    leader_failures: list[BaseException] = []

    def lead() -> None:
        try:
            reserved_paths._baseline_identity_catalogue(vault_root)
        except BaseException as error:  # noqa: BLE001 - preserve worker failure
            leader_failures.append(error)

    leader = threading.Thread(target=lead, daemon=True)
    leader.start()
    assert build_entered.wait(20)

    with pytest.raises(reserved_paths.ReservedPathLeafError) as error:
        reserved_paths._baseline_identity_catalogue(vault_root)
    assert error.value.code == "CAPABILITY_UNAVAILABLE"
    assert builds == 1

    release_build.set()
    leader.join(20)
    assert not leader.is_alive()
    assert leader_failures == []
    assert builds == 1


def _warm_thread() -> threading.Thread | None:
    return next(
        (
            thread
            for thread in threading.enumerate()
            if thread.name == "exomem-identity-catalogue-warm"
        ),
        None,
    )


def test_warm_scheduler_builds_off_the_calling_thread_and_returns_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler hands the cold walk to a background thread and returns."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    builds = 0
    build_entered = threading.Event()
    release_build = threading.Event()
    build_threads: list[str] = []
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def parked_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path, **options
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        builds += 1
        build_threads.append(threading.current_thread().name)
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root, **options)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(parked_from_vault),
    )

    caller = threading.current_thread().name
    assert reserved_paths.schedule_identity_catalogue_warm(vault_root) is None
    thread = _warm_thread()
    assert thread is not None
    try:
        # The caller is back while the walk is still parked: it did not pay for it.
        assert build_entered.wait(20)
        assert reserved_paths.identity_catalogue_ready(vault_root) is False
    finally:
        release_build.set()
        thread.join(20)

    assert build_threads == ["exomem-identity-catalogue-warm"]
    assert caller not in build_threads
    assert builds == 1
    assert reserved_paths.identity_catalogue_ready(vault_root) is True


def test_promotion_waits_for_a_walk_whose_first_sample_follows_the_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    standby_sampled, finish_standby = threading.Event(), threading.Event()
    serving_sampled, finish_serving = threading.Event(), threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__
    walks: list[threading.Thread] = []

    def parked_from_vault(cls, root, **options):
        walks.append(threading.current_thread())
        if len(walks) == 1:
            standby_sampled.set()
            assert finish_standby.wait(20)
        else:
            serving_sampled.set()
            assert finish_serving.wait(20)
        return original_from_vault(cls, root, **options)

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(parked_from_vault))
    reserved_paths.schedule_identity_catalogue_warm(vault_root)
    warm = _warm_thread()
    assert warm is not None
    try:
        assert standby_sampled.wait(20)
        reserved_paths.schedule_identity_catalogue_warm(vault_root, defer_projections=True)
        assert reserved_paths.identity_projection_wait(vault_root) > 0
        finish_standby.set()
        assert serving_sampled.wait(20)
        assert not reserved_paths.identity_catalogue_ready(vault_root)
        assert reserved_paths.identity_projection_wait(vault_root) > 0
    finally:
        finish_standby.set()
        finish_serving.set()
        warm.join(20)

    assert walks == [warm, warm]
    assert reserved_paths.identity_catalogue_ready(vault_root)
    assert reserved_paths.identity_projection_wait(vault_root) == 0


def test_the_warm_waits_for_a_request_and_a_request_joining_it_does_not_wait_out_the_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The walk is the 12 s stall the warm exists to take off requests, but it shares the
    interpreter with them, so it pauses for one in flight. A request that needs its result
    joins the build and must not count as the request the build waits for."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    with foreground_priority.foreground():
        reserved_paths.schedule_identity_catalogue_warm(vault_root)
        warm = _warm_thread()
        assert warm is not None
        time.sleep(0.3)
        ready_beside_a_request = reserved_paths.identity_catalogue_ready(vault_root)
        started = time.monotonic()
        joined = reserved_paths._baseline_identity_catalogue(vault_root)
        waited = time.monotonic() - started
    warm.join(20)

    assert ready_beside_a_request is False
    assert waited < foreground_priority.MAX_YIELD_SECONDS / 2, waited
    assert joined.generation is not None
    assert reserved_paths.identity_catalogue_ready(vault_root) is True


def test_warm_scheduler_starts_nothing_when_warm_or_already_in_flight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An inventory that exists, or is already being built, needs no second walk."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    builds = 0
    build_entered = threading.Event()
    release_build = threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def parked_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path, **options
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        builds += 1
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root, **options)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(parked_from_vault),
    )

    leader = threading.Thread(
        target=lambda: reserved_paths._baseline_identity_catalogue(vault_root),
        daemon=True,
    )
    leader.start()
    assert build_entered.wait(20)

    # In flight: the scheduler defers to the build already running.
    reserved_paths.schedule_identity_catalogue_warm(vault_root)
    assert _warm_thread() is None

    release_build.set()
    leader.join(20)
    assert not leader.is_alive()
    assert builds == 1

    # Warm: nothing left to do.
    reserved_paths.schedule_identity_catalogue_warm(vault_root)
    assert _warm_thread() is None
    assert builds == 1


@pytest.mark.parametrize("lock_unavailable", [False, True], ids=["walk-failure", "lock-unavailable"])
def test_promotion_retries_a_failed_walk_without_releasing_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    lock_unavailable: bool,
) -> None:
    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)

    builds = 0
    retry_started, finish_retry = threading.Event(), threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def failing_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path, **options
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        builds += 1
        if builds == 1:
            if lock_unavailable:
                raise OpError("MUTATION_LOCK_UNAVAILABLE", "private-detail-that-must-not-be-logged")
            raise RuntimeError("private-detail-that-must-not-be-logged")
        retry_started.set()
        assert finish_retry.wait(20)
        return original_from_vault(cls, root, **options)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(failing_from_vault),
    )

    with caplog.at_level("WARNING", logger="evermatter.reserved_paths"):
        reserved_paths.schedule_identity_catalogue_warm(vault_root, defer_projections=True)
        thread = _warm_thread()
        assert thread is not None
        try:
            assert retry_started.wait(20)
            assert ("MUTATION_LOCK_UNAVAILABLE" if lock_unavailable else "RuntimeError") in caplog.text
            assert "private-detail-that-must-not-be-logged" not in caplog.text
            assert not reserved_paths.identity_catalogue_ready(vault_root)
            assert reserved_paths.identity_projection_wait(vault_root) == float("inf")
        finally:
            finish_retry.set()
            thread.join(20)

    assert reserved_paths.identity_catalogue_ready(vault_root)
    assert reserved_paths.identity_projection_wait(vault_root) == 0
    assert builds == 2


def test_directory_create_reports_cold_identity_as_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    path = "Reference/Reading room"
    scheduled = []
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    monkeypatch.setattr(reserved_paths, "schedule_identity_catalogue_warm", scheduled.append)

    with pytest.raises(OpError) as error:
        commands.op_create_file(vault_root, path, kind="dir")

    assert error.value.code == "MUTATION_WARMING"
    assert error.value.details["warming_component"] == "reserved_identity"
    assert scheduled == [vault_root]
    assert not (vault_root / path).exists()

    reserved_paths._baseline_identity_catalogue(vault_root, background=True)
    assert commands.op_create_file(vault_root, path, kind="dir")["created"]
    assert (vault_root / path).is_dir()


def test_a_managed_caller_without_a_request_budget_follows_the_warm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # A REST route or a reconcile has no request budget and holds no boundary: it waits as a follower did.
    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    walking, release = threading.Event(), threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def parked_from_vault(cls, root, **options):
        walking.set()
        assert release.wait(20)
        return original_from_vault(cls, root, **options)

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(parked_from_vault))
    served, refused = [], []

    def call() -> None:
        try:
            served.append(reserved_paths._baseline_identity_catalogue(vault_root))
        except OpError as error:
            refused.append(error.code)

    caller = threading.Thread(target=call)
    caller.start()
    try:
        assert walking.wait(20)
        caller.join(0.5)
        assert caller.is_alive() and refused == []
    finally:
        release.set()
        caller.join(20)
    assert refused == [] and served[0].generation is not None


def test_a_promotion_proof_keeps_retrying_after_a_programming_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(reserved_paths, "_WARM_FAILURE_RETRY_SECONDS", 0.01)
    walk = reserved_paths.IdentityCatalogue.from_vault
    first_walk = threading.Event()
    walks = []

    def broken_twice(cls, root, **options):
        walks.append(root)
        if len(walks) == 1:
            assert first_walk.wait(20)
        if len(walks) <= 2:
            raise TypeError("incompatible catalogue walk signature")
        return walk(root, **options)

    monkeypatch.setattr(reserved_paths.IdentityCatalogue, "from_vault", classmethod(broken_twice))
    reserved_paths.schedule_identity_catalogue_warm(vault_root, defer_projections=True)
    warm = _warm_thread()
    assert warm is not None
    # Promotion discarded the inventory, so saves answer warming until the proof installs.
    assert reserved_paths.identity_proof_state(vault_root)["state"] == reserved_paths.IDENTITY_PROOF_REBUILDING
    first_walk.set()

    # No reader reschedules the walk: the one owner retries until it installs.
    warm.join(20)
    assert not warm.is_alive()
    assert len(walks) == 3
    assert reserved_paths.identity_projection_wait(vault_root) == 0
    assert reserved_paths.identity_catalogue_ready(vault_root)
    assert reserved_paths.identity_proof_state(vault_root) is None


def test_f1_an_unreadable_generation_refuses_the_inventory_instead_of_raising(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: a token that cannot be read is a mismatch, not evidence of currency.

    Raising here would escape into ``promote()`` after it has already taken the
    writer lease, leaving a lease-holding process that never finished promoting.
    """

    vault_root = _vault(tmp_path)
    manager = _manager(tmp_path, monkeypatch)
    reserved_paths._baseline_identity_catalogue(vault_root)
    assert reserved_paths.identity_catalogue_ready(vault_root) is True

    token = writer_lease._reserved_identity_generation_path(
        manager.config.state_dir, vault_root
    )
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("not-a-generation", encoding="ascii")

    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is False
    assert reserved_paths.identity_catalogue_ready(vault_root) is False


class _ExplodingLock:
    """Raise once on release, after the flight has been registered."""

    def __init__(self, real) -> None:
        self._real = real
        self.armed = True

    def __enter__(self):
        return self._real.__enter__()

    def __exit__(self, *exc_info):
        result = self._real.__exit__(*exc_info)
        if self.armed and reserved_paths._BASELINE_IDENTITY_FLIGHTS:
            self.armed = False
            raise KeyboardInterrupt("interrupted once the flight was registered")
        return result


def test_f6_a_leader_interrupted_at_registration_leaves_no_orphan_flight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F6: every exit releases the flight, so no caller is permanently refused."""

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch, mutation_timeout_seconds=0.05)
    monkeypatch.setattr(reserved_paths, "_FLIGHT_WAIT_SECONDS", 0.05)

    lock = _ExplodingLock(reserved_paths._PUBLISHED_IDENTITY_LOCK)
    monkeypatch.setattr(reserved_paths, "_PUBLISHED_IDENTITY_LOCK", lock)

    with pytest.raises(KeyboardInterrupt):
        reserved_paths._baseline_identity_catalogue(vault_root)

    assert lock.armed is False
    assert reserved_paths._BASELINE_IDENTITY_FLIGHTS == {}

    # The next caller builds rather than waiting on a flight nobody will finish.
    catalogue = reserved_paths._baseline_identity_catalogue(vault_root)
    assert catalogue.generation is not None
    assert reserved_paths.identity_catalogue_ready(vault_root) is True


def test_f2_the_flight_wait_respects_a_request_deadline_but_not_the_gate_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2: a bound request deadline caps the wait; an unbound caller waits it out.

    The follower waits on an in-process Event, holding no gate and blocking no
    writer, so the gate budget is the wrong ceiling: a cold build outlives it and
    every concurrent reader but the leader would be refused while it runs.
    """

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch, mutation_timeout_seconds=0.05)

    builds = 0
    build_entered = threading.Event()
    release_build = threading.Event()
    original_from_vault = reserved_paths.IdentityCatalogue.from_vault.__func__

    def parked_from_vault(
        cls: type[reserved_paths.IdentityCatalogue], root: Path
    ) -> reserved_paths.IdentityCatalogue:
        nonlocal builds
        builds += 1
        build_entered.set()
        assert release_build.wait(20)
        return original_from_vault(cls, root)

    monkeypatch.setattr(
        reserved_paths.IdentityCatalogue,
        "from_vault",
        classmethod(parked_from_vault),
    )

    leader = threading.Thread(
        target=lambda: reserved_paths._baseline_identity_catalogue(vault_root),
        daemon=True,
    )
    leader.start()
    assert build_entered.wait(20)

    # A caller whose own deadline has run out is refused inside that deadline,
    # not at the flight ceiling.
    spent = request_budget.RequestBudget(seconds=0.0)
    assert spent.remaining() == 0.0
    token = request_budget.set_current(spent)
    try:
        with pytest.raises(reserved_paths.ReservedPathLeafError) as error:
            reserved_paths._baseline_identity_catalogue(vault_root)
        assert error.value.code == "CAPABILITY_UNAVAILABLE"
    finally:
        request_budget.reset_current(token)

    # A caller with no bound budget waits for the build instead of being refused
    # by the 5 s gate budget this deliberately does not use.
    assert reserved_paths._flight_wait_seconds() == reserved_paths._FLIGHT_WAIT_SECONDS
    assert reserved_paths._FLIGHT_WAIT_SECONDS > 12.0

    waited: list[reserved_paths.IdentityCatalogue] = []
    follower = threading.Thread(
        target=lambda: waited.append(
            reserved_paths._baseline_identity_catalogue(vault_root)
        ),
        daemon=True,
    )
    follower.start()
    release_build.set()
    follower.join(20)
    leader.join(20)

    assert not follower.is_alive()
    assert not leader.is_alive()
    assert len(waited) == 1
    assert waited[0].generation is not None
    assert builds == 1


def test_f1b_a_refused_coordination_scope_refuses_the_inventory_instead_of_raising(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gate we cannot enter is not evidence of currency either.

    Reading the token under the coordination scope made the scope's own refusal
    reachable from revalidation. Escaping here would strand promotion after it
    had already taken the writer lease, exactly as an unreadable token would.
    """

    from evermatter.cli_ops import OpError

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    reserved_paths._baseline_identity_catalogue(vault_root)
    assert reserved_paths.identity_catalogue_ready(vault_root) is True

    def refused_scope(*_args: object, **_kwargs: object):
        raise OpError(
            "MUTATION_BUSY",
            "vault mutation boundary is busy",
            "Retry after the current mutation completes.",
        )

    monkeypatch.setattr(
        reserved_paths, "_identity_coordination_scope", refused_scope
    )

    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is False
    assert reserved_paths.identity_catalogue_ready(vault_root) is False


def test_r1_revalidation_imports_nothing_at_call_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1: a missing dependency must fail at startup, not mid-promotion.

    An import inside the call sits outside the ``try`` it serves, so an
    ``ImportError`` would escape revalidation after the writer lease was taken
    -- the exact failure mode the catch one line below it exists to prevent.
    """

    vault_root = _vault(tmp_path)
    _manager(tmp_path, monkeypatch)
    reserved_paths._baseline_identity_catalogue(vault_root)

    # Anything this function still imports at call time now fails to resolve.
    monkeypatch.setitem(sys.modules, "evermatter.cli_ops", None)

    assert reserved_paths.revalidate_identity_catalogue_generation(vault_root) is True
    assert reserved_paths.identity_catalogue_ready(vault_root) is True
