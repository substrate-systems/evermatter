from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import ab as ab
from test_collection_store_s1_gate import abc as abc

from evermatter.install_info import distribution_probe

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Managed lifecycle is Linux-only")


def _manager():
    try:
        return importlib.import_module("evermatter.service_manager")
    except ModuleNotFoundError:
        pytest.fail("Managed service lifecycle is not implemented")


def test_private_directory_rejects_shared_or_symlinked_paths(tmp_path: Path) -> None:
    module = _manager()
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    with pytest.raises(ValueError, match="private|owner|permission"):
        module.private_directory(shared)
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        module.private_directory(alias)
    new = module.private_directory(tmp_path / "new")
    assert new.stat().st_mode & 0o777 == 0o700


def test_transition_record_is_private_and_survives_reload(tmp_path: Path) -> None:
    module = _manager()
    directory = module.private_directory(tmp_path / "managed")
    record = module.ReleaseRecords(directory)
    target = {"python": sys.executable, "version": "1.2.3"}
    record.begin(target, worker_pid=123)
    record.phase("stopped")
    reloaded = module.ReleaseRecords(directory)
    assert reloaded.pending()["phase"] == "stopped"
    assert reloaded.pending()["target"] == target
    assert reloaded.active() is None
    for path in directory.glob("*.json"):
        assert path.stat().st_mode & 0o777 == 0o600
    reloaded.accept(target)
    assert module.ReleaseRecords(directory).active() == target
    assert module.ReleaseRecords(directory).pending() is None


def test_deployment_lock_excludes_a_second_manager(tmp_path: Path) -> None:
    module = _manager()
    directory = module.private_directory(tmp_path / "managed")
    with module.deployment_lock(directory):
        with pytest.raises(RuntimeError, match="already|lock"):
            with module.deployment_lock(directory):
                pytest.fail("A second manager acquired the lifetime lock")


def test_deadline_bounds_each_phase_without_resetting_the_budget() -> None:
    module = _manager()
    now = [10.0]
    deadline = module.Deadline(40, clock=lambda: now[0])
    assert deadline.remaining(30) == 30
    now[0] = 47
    assert deadline.remaining(30) == 3
    now[0] = 51
    with pytest.raises(TimeoutError):
        deadline.remaining(30)


@pytest.mark.skipif(
    sys.platform != "linux", reason="Managed worker process ownership is Linux-only"
)
def test_stop_proves_a_worker_process_group_has_exited(tmp_path: Path) -> None:
    module = _manager()

    async def scenario():
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            start_new_session=True,
        )
        try:
            await module.stop_owned_process(child, timeout=3)
            assert child.returncode is not None
            with pytest.raises(ProcessLookupError):
                os.killpg(child.pid, 0)
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()

    asyncio.run(scenario())


def _stop_escalation(kill_after: str, timeout: str) -> dict:
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "fixtures/stop_escalation.py"), kill_after, timeout],
        capture_output=True, text=True, timeout=60, check=True,
    )
    return json.loads(completed.stdout.splitlines()[-1])


def test_the_opt_in_stop_kills_a_tree_that_ignores_sigterm_and_forks_during_the_sweep():
    """Fails when the escalation misses a descendant outside the group or one forked after the kill."""
    assert _stop_escalation("0.3", "10") == {"outcome": "stopped", "left": 0, "returncode": -9}


def test_a_stop_without_the_opt_in_never_sends_sigkill():
    """Fails when an ordinary stop escalates, which only the upgrade's stopping step may do."""
    held = _stop_escalation("none", "1")
    assert held["outcome"] == "timed out"
    assert held["left"] > 0


class _Ingress:
    def __init__(self):
        self.events = []
        # One answer for every attempt, or a list answered in turn.
        self.drained = True
        self.stats = {"active": 0, "queued": 0}
        # The oldest active request's age, and what `holders` reports.
        self.oldest = None
        self.holding = []

    def oldest_age(self):
        return self.oldest

    def holders(self, limit=5):
        return self.holding[:limit]

    def pause(self):
        self.events.append("pause")

    def resume(self, client=None):
        self.events.append(("resume", client))

    def unavailable(self):
        self.events.append("unavailable")

    async def drain(self, timeout):
        self.events.append("drain")
        if isinstance(self.drained, list):
            return self.drained.pop(0)
        return self.drained

    async def detach_streams(self):
        self.events.append("detach")


class _Runtime:
    def __init__(self):
        self.events = []
        # Each stop's budget and whether it may escalate to SIGKILL.
        self.stops = []
        self.pid = 100
        self.failure = None

    async def inspect(self, target):
        self.events.append("inspect")
        if self.failure == "inspect":
            raise ValueError("target is not compatible")
        return target

    async def stop(self, timeout, kill_after=None):
        self.events.append("stop")
        self.stops.append({"timeout": timeout, "kill_after": kill_after})
        self.pid = 0

    async def migrate(self, target, timeout):
        self.events.append("migrate")
        assert self.pid == 0, "migration overlapped the worker"
        if self.failure == "migrate":
            raise RuntimeError("migration failed")

    def vault_store_default_declared(self, target):
        return False

    def vault_store_first_start_declared(self, target):
        return False

    async def start(self, target, timeout):
        self.events.append("start")
        assert self.pid == 0, "replacement overlapped the worker"
        self.pid = 200
        if self.failure == "start":
            raise RuntimeError("candidate failed readiness")
        return "new-upstream"


def _supervisor(tmp_path):
    module = _manager()
    ingress, runtime = _Ingress(), _Runtime()
    target = {"python": sys.executable, "version": "1.2.3"}
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target=target,
        ingress=ingress,
        runtime=runtime,
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
    )
    return manager, ingress, runtime, target


def test_failed_drain_resumes_old_worker_without_signalling_it(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        ingress.drained = False
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.events == ["inspect"]
        assert ingress.events == ["pause", "drain", ("resume", None)] * 3
        assert result["handoff"]["drain"]["attempts"] == 3
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_replacement_is_sequential_and_publishes_only_after_readiness(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == ["inspect", "stop", "migrate", "start"]
        assert ingress.events == ["pause", "drain", "detach", ("resume", "new-upstream")]
        assert manager.records.active() == target
        assert manager.records.pending() is None

    asyncio.run(scenario())


class _StoreDefaultRuntime(_Runtime):
    """A verified target that declares the default store migration."""

    #: What the records say after a move that failed; a test sets another answer or an error.
    in_store = {"pages": False, "collections": 0}

    def __init__(self, *, migration_error=None, plan_error=None, plan=None):
        super().__init__()
        self.migration_error = migration_error
        self.plan_error = plan_error
        self.plan = plan or {"pages": 10, "downtime": {"expected_seconds": 2.5}, "store_mode": False}

    def vault_store_default_declared(self, target):
        self.events.append("store-declared")
        return True

    async def store_default_plan(self, target):
        self.events.append("store-plan")
        if self.plan_error is not None:
            raise _manager().StoreMoveRefused(str(self.plan_error))
        return self.plan

    async def migrate_store_default(self, target, timeout):
        self.events.append("store-migrate")
        assert self.pid == 0, "the store migration overlapped the verified worker"
        if self.migration_error is not None:
            raise self.migration_error
        return {"status": "migrated", "downtime": {"expected_seconds": 2.5}}

    async def store_default_outcome(self, target):
        if "store-migrate" in self.events:
            assert self.pid == 0, "the records were read while a worker could change them"
        if isinstance(self.in_store, Exception):
            raise self.in_store
        return self.in_store


def _store_default_supervisor(tmp_path, *, migration_error=None, plan_error=None, plan=None):
    manager, ingress, _runtime, target = _supervisor(tmp_path)
    runtime = _StoreDefaultRuntime(migration_error=migration_error, plan_error=plan_error, plan=plan)
    manager.runtime = runtime
    return manager, ingress, runtime, target


def test_a_declared_store_migration_is_a_separate_stop_after_verified_readiness(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == [
            "inspect", "store-declared", "stop", "migrate", "start",
            "store-plan", "stop", "store-migrate", "start",
        ]
        assert ingress.events == ["pause", "drain", "detach", ("resume", "new-upstream")]
        assert result["handoff"]["vault_store"]["state"] == "migrated"
        assert result["handoff"]["vault_store"]["expected_downtime_seconds"] == 2.5
        assert module.MIGRATION_SECONDS == 15.0

    module = _manager()
    asyncio.run(scenario())


class _FirstStartStoreRuntime(_StoreDefaultRuntime):
    """A target that declares both store-migration ownership capabilities."""

    def __init__(self):
        super().__init__()
        self.start_environments = []

    def vault_store_first_start_declared(self, target):
        self.events.append("first-start-declared")
        return True

    async def start(self, target, timeout):
        self.start_environments.append(getattr(self, "store_migration_owner", False))
        return await super().start(target, timeout)


_LEFT_UNFINISHED = {"pages": False, "collections": 0, "collections_unfinished": True}
_LEFT_SET_ASIDE = {"pages": False, "collections": 2, "collections_unfinished": False, "collections_set_aside": True}


@pytest.mark.parametrize("left", [_LEFT_UNFINISHED, _LEFT_SET_ASIDE], ids=["unfinished", "set_aside"])
@pytest.mark.parametrize("ended", ["failed", "plan_refused", "too_long", "declined"])
def test_every_outcome_records_that_the_collections_are_not_usable(tmp_path, ended, left):
    """Defect: the record of a move that did not happen left out that an earlier one had stopped half-way."""
    async def scenario():
        module = _manager()
        slow = {"pages": 10, "store_mode": False, "in_store": left,
                "downtime": {"expected_seconds": module.STORE_DEFAULT_MIGRATION_SECONDS + 1}}
        manager, _ingress, runtime, target = _store_default_supervisor(
            tmp_path, migration_error=RuntimeError("no space") if ended == "failed" else None,
            plan=slow if ended == "too_long" else None,
        )
        runtime.in_store = left
        if ended == "plan_refused":
            async def refused(_target):
                raise module.StoreMoveRefused("no backup", left)
            runtime.store_default_plan = refused

        result = await manager.upgrade(target, decline_store_migration=ended == "declined")

        assert result["ok"] is True
        record = result["handoff"]["vault_store"]
        assert record["state"] == ("declined" if ended == "declined" else "refused")
        assert record["in_store"] == left

    asyncio.run(scenario())


def test_the_supervisor_owns_first_start_migration_until_the_store_step_finishes(tmp_path):
    async def scenario():
        manager, ingress, _runtime, target = _supervisor(tmp_path)
        runtime = _FirstStartStoreRuntime()
        manager.runtime = runtime

        result = await manager.upgrade(target)

        assert result["ok"] is True
        assert runtime.start_environments == [True, False]
        assert result["handoff"]["vault_store"]["state"] == "migrated"

    asyncio.run(scenario())


def test_the_owner_marker_reaches_the_real_child_environment(tmp_path):
    module = _manager()
    runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)

    runtime.store_migration_owner = True
    owned = runtime._owned_child_environment(None)
    assert owned["EVERMATTER_STORE_MIGRATION_OWNER"] == "supervisor"

    runtime.store_migration_owner = False
    assert "EVERMATTER_STORE_MIGRATION_OWNER" not in runtime._owned_child_environment(None)


def test_an_owned_child_caps_heap_arenas_unless_the_deployment_sets_its_own(tmp_path, monkeypatch):
    module = _manager()
    runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)

    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    assert runtime._owned_child_environment(None)["MALLOC_ARENA_MAX"] == "2"

    monkeypatch.setenv("MALLOC_ARENA_MAX", "4")
    assert runtime._owned_child_environment(None)["MALLOC_ARENA_MAX"] == "4"


def test_declining_the_migration_is_refused_before_a_drain_when_file_mode_is_retired(tmp_path):
    async def scenario():
        manager, ingress, _runtime, target = _supervisor(tmp_path)
        runtime = _FirstStartStoreRuntime()
        manager.runtime = runtime

        result = await manager.upgrade(target, decline_store_migration=True)

        assert result["ok"] is False
        assert "no longer serves file mode" in result["error"]
        assert "cannot be declined" in result["error"]
        assert runtime.events == ["inspect", "first-start-declared"]
        assert ingress.events == []
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_the_pending_record_states_the_store_migration_figures(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(tmp_path)
        seen = []
        migrate = runtime.migrate_store_default

        async def observed(target_arg, timeout):
            seen.append(manager.records.pending())
            return await migrate(target_arg, timeout)

        runtime.migrate_store_default = observed
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert len(seen) == 1
        figures = seen[0]["store_migration"]
        assert figures["expected_seconds"] == 2.5
        assert figures["bound_seconds"] == _manager().STORE_DEFAULT_MIGRATION_SECONDS
        assert isinstance(figures["started_at"], float)

    asyncio.run(scenario())


def test_the_store_migration_probe_gets_a_vault_scale_budget(tmp_path):
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        seen = {}

        async def probe(interpreter, code, *, env=None, timeout=None, stop_tree=False):
            seen["timeout"] = timeout
            seen["token"] = env[module.OPERATOR_TOKEN_ENV]
            seen["stop_tree"] = stop_tree
            return b'{"pages": 10, "store_mode": false, "downtime": {"expected_seconds": 2.5}}'

        runtime._interpreter_probe = probe
        runtime._operator_credential = lambda: ("token", None)
        plan = await runtime.store_default_plan({"python": sys.executable, "version": "1.2.3"})
        assert plan["downtime"]["expected_seconds"] == 2.5
        assert seen == {"timeout": 60, "token": "token", "stop_tree": True}

    asyncio.run(scenario())


def test_a_slow_release_probe_reports_a_timeout_not_a_refusal(tmp_path):
    # A slow probe on a busy machine must read as a timeout, not as a placement the replacement refused.
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        with pytest.raises(module.TargetProbeTimeout, match="did not answer a check within 0 s"):
            await runtime._interpreter_probe(sys.executable, "import time; time.sleep(30)", timeout=0.2)

        async def probe(interpreter, code, *, env=None, timeout=module.COLD_RELEASE_PROBE_SECONDS):
            raise module.TargetProbeTimeout(timeout)

        runtime._interpreter_probe = probe
        target = {"python": sys.executable, "version": "1.2.3", "stop_reservation_protocol": 1}
        with pytest.raises(module.StopRepairTargetError, match="did not answer a check within 60 s"):
            await runtime.prove_transition_environment(target, None)

    asyncio.run(scenario())


def test_a_failed_store_migrator_still_proves_its_process_tree_stopped(tmp_path):
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: ("token", None)
        runtime._migration_command = lambda target, *options: ["child"]
        stopped = []

        class Child:
            returncode = 1

            async def wait(self):
                return 1

        async def spawn(command, *, environment=None, stdout=None, stderr=None):
            stdout.write(b'{"success": false, "error": {"message": "not_configured", "journal_safe": true}}')
            stdout.flush()
            runtime.child = Child()

        async def stop(timeout):
            stopped.append(timeout)
            runtime.child = None

        runtime._spawn = spawn
        runtime.stop = stop
        with pytest.raises(RuntimeError, match="not_configured"):
            await runtime.migrate_store_default({"python": sys.executable, "version": "1.2.3"}, timeout=10)
        assert stopped

    asyncio.run(scenario())


def test_a_store_migrator_without_its_result_cannot_be_reported_as_migrated(tmp_path):
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: ("token", None)
        runtime._migration_command = lambda target, *options: ["child"]
        stopped = []

        class Child:
            returncode = 0

            async def wait(self):
                return 0

        async def spawn(command, *, environment=None, stdout=None, stderr=None):
            stdout.write(b"not json")
            stdout.flush()
            runtime.child = Child()

        async def stop(timeout):
            stopped.append(timeout)
            runtime.child = None

        runtime._spawn = spawn
        runtime.stop = stop
        with pytest.raises(RuntimeError, match="reported no result"):
            await runtime.migrate_store_default({"python": sys.executable, "version": "1.2.3"}, timeout=10)
        assert stopped

    asyncio.run(scenario())


def test_a_timed_out_store_migrator_is_stopped_and_named(tmp_path):
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: ("token", None)
        runtime._migration_command = lambda target, *options: ["child"]
        stopped = []

        class Child:
            returncode = None

            async def wait(self):
                await asyncio.sleep(60)

        async def spawn(command, *, environment=None, stdout=None, stderr=None):
            runtime.child = Child()

        async def stop(timeout):
            stopped.append(timeout)
            runtime.child = None

        runtime._spawn = spawn
        runtime.stop = stop
        with pytest.raises(RuntimeError, match="timed out"):
            await runtime.migrate_store_default({"python": sys.executable, "version": "1.2.3"}, timeout=0.01)
        assert stopped

    asyncio.run(scenario())


def test_a_vault_already_in_store_mode_does_not_pay_a_second_stop(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(
            tmp_path, plan={"pages": 10, "downtime": {"expected_seconds": 2.5}, "store_mode": True}
        )
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == [
            "inspect", "store-declared", "stop", "migrate", "start", "store-plan",
        ]
        assert result["handoff"]["vault_store"] == {"state": "already-store"}

    asyncio.run(scenario())


def test_the_owner_can_decline_the_managed_store_migration(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(tmp_path)
        result = await manager.upgrade(target, decline_store_migration=True)
        assert result["ok"] is True
        assert runtime.events == ["inspect", "store-declared", "stop", "migrate", "start"]
        assert "store-plan" not in runtime.events
        assert result["handoff"]["vault_store"] == {"state": "declined"}

    asyncio.run(scenario())


def test_a_declined_upgrade_of_a_vault_in_the_store_says_so(tmp_path):
    """Defect: the owner read that the vault stays in files, although its pages were in the store."""
    async def scenario():
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path)
        runtime.in_store = {"pages": True, "collections": 2}
        result = await manager.upgrade(target, decline_store_migration=True)
        assert result["handoff"]["vault_store"] == {"state": "already-store"}

    asyncio.run(scenario())


def test_a_move_longer_than_its_limit_is_refused_while_the_worker_runs(tmp_path):
    """Defect: a vault that no upgrade can move in time was down for the whole limit at every upgrade."""
    async def scenario():
        module = _manager()
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path, plan={
            "pages": 10**6, "store_mode": False,
            "downtime": {"expected_seconds": module.STORE_DEFAULT_MIGRATION_SECONDS + 1},
        })
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert "store-migrate" not in runtime.events and runtime.events.count("stop") == 1
        assert result["handoff"]["vault_store"]["state"] == "refused"
        assert "store-mode migrate --apply" in result["handoff"]["vault_store"]["reason"]

    asyncio.run(scenario())


@pytest.mark.parametrize("moved", [False, True])
def test_a_resume_restores_service_and_does_not_repeat_a_move_that_began(tmp_path, moved):
    """Defect: a move that kills the supervisor every time ran again at each resume, so nothing ever served."""
    async def scenario():
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path)

        async def dies(target, timeout):
            raise asyncio.CancelledError

        runtime.migrate_store_default = dies
        with pytest.raises(asyncio.CancelledError):
            await manager.upgrade(target)

        plan = {"pages": 10, "downtime": {"expected_seconds": 2.5}, "store_mode": moved}
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path, plan=plan)
        runtime.failure = "start"  # the first resume fails too, and the next one must still not move the vault
        await manager.start()
        assert (await manager.upgrade(None, resume=True))["ok"] is False
        runtime.failure = None
        result = await manager.upgrade(None, resume=True)

        assert result["ok"] is True, result
        assert "store-migrate" not in runtime.events
        assert result["handoff"]["vault_store"]["state"] == ("already-store" if moved else "refused")

    asyncio.run(scenario())


def test_moves_that_never_finish_stop_costing_every_upgrade_the_same_outage(tmp_path):
    async def scenario():
        for _ in range(3):
            manager, _, worker, target = _store_default_supervisor(
                tmp_path, migration_error=_manager().StoreMoveFailed("default vault-store migration timed out"),
            )
            result = await manager.upgrade(target)
            assert result["ok"] and "store-migrate" in worker.events

        manager, _, worker, target = _store_default_supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] and worker.events.count("stop") == 1 and "store-migrate" not in worker.events
        assert result["handoff"]["vault_store"]["reason"].startswith("VAULT_STORE_AUTOMATIC_MOVE_SUSPENDED")

    asyncio.run(scenario())


def test_repeated_supervisor_deaths_suspend_automatic_moves_across_upgrades(tmp_path):
    async def dies(target, timeout):
        raise asyncio.CancelledError

    async def scenario():
        for attempt in range(3):
            manager, _, worker, target = _store_default_supervisor(tmp_path)
            worker.migrate_store_default = dies
            with pytest.raises(asyncio.CancelledError):
                await manager.upgrade(target)

            manager, _, worker, _ = _store_default_supervisor(tmp_path)
            await manager.start()
            resumed = await manager.upgrade(None, resume=True)
            assert resumed["ok"] and "store-migrate" not in worker.events
            assert manager.records.pending() is None
            if attempt == 0:
                # A refusal that the migrator reported neither uses up an attempt nor forgets the earlier one.
                manager, _, worker, target = _store_default_supervisor(
                    tmp_path, migration_error=_manager().StoreMoveFailed("the backup target refused the move", refused=True),
                )
                refused = await manager.upgrade(target)
                assert refused["ok"] and "store-migrate" in worker.events

        manager, _, worker, target = _store_default_supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] and worker.events.count("stop") == 1
        record = result["handoff"]["vault_store"]
        assert record["state"] == "refused"
        assert "stop the service" in record["reason"] and "store-mode migrate --apply" in record["reason"]

    asyncio.run(scenario())


def test_a_downtime_estimate_refusal_does_not_stop_or_replace_the_verified_worker(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(
            tmp_path, plan_error=RuntimeError("estimate unavailable")
        )
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == [
            "inspect", "store-declared", "stop", "migrate", "start", "store-plan",
        ]
        assert result["handoff"]["vault_store"]["state"] == "refused"
        assert "estimate unavailable" in result["handoff"]["vault_store"]["reason"]
        assert manager.records.active() == target
        assert ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


def test_the_owner_decline_survives_a_failed_transition_resume(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(tmp_path)
        runtime.failure = "migrate"
        result = await manager.upgrade(target, decline_store_migration=True)
        assert result["ok"] is False
        assert manager.records.pending()["decline_store_migration"] is True
        runtime.failure = None
        runtime.events.clear()

        result = await manager.upgrade(None, resume=True)

        assert result["ok"] is True
        assert "store-plan" not in runtime.events
        assert result["handoff"]["vault_store"] == {"state": "declined"}

    asyncio.run(scenario())


def test_a_store_migration_refusal_leaves_the_verified_release_serving_file_mode(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(
            tmp_path, migration_error=_manager().StoreMoveFailed("not_configured")
        )
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events[-1] == "start"
        assert result["handoff"]["vault_store"]["state"] == "refused"
        assert "not_configured" in result["handoff"]["vault_store"]["reason"]
        assert manager.records.active() == target
        assert ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


@pytest.mark.parametrize(("in_store", "state"), [
    ({"pages": False, "collections": 0}, "refused"),
    ({"pages": False, "collections": 3}, "refused"),
    ({"pages": True, "collections": 3}, "migrated"),
    (RuntimeError("the records did not open"), "unknown"),
])
def test_a_failed_or_timed_out_store_migration_reports_what_really_moved(tmp_path, in_store, state):
    """Defect: a migrator that committed and then failed or ran out of time was recorded as a refusal."""
    async def scenario():
        manager, _ingress, runtime, target = _store_default_supervisor(
            tmp_path, migration_error=_manager().StoreMoveFailed("default vault-store migration timed out")
        )
        runtime.in_store = in_store
        result = await manager.upgrade(target)
        assert result["ok"] is True
        recorded = result["handoff"]["vault_store"]
        assert recorded["state"] == state
        assert recorded["in_store"] == (None if state == "unknown" else in_store)
        assert "timed out" in recorded["reason"]
        assert ("The store records could not be read" in recorded["reason"]) is (state == "unknown")
        assert runtime.events[-1] == "start"

    asyncio.run(scenario())


@pytest.mark.parametrize("target_python", ["hangs", "is missing", "fails", "cannot read the mode", "answers nonsense"])
def test_a_plan_that_did_not_read_the_mode_never_says_that_the_vault_stays_in_files(tmp_path, monkeypatch, target_python):
    """Defect: a check that ran out of time was a refusal, and the owner of a stored vault read that it stays in files.

    The interpreters are real processes, so the probe itself times out, does not start, or fails."""
    module = _manager()
    script = {
        "hangs": "exec sleep 30",
        "fails": "exit 3",
        "cannot read the mode": """echo '{"unread": "the marker did not open"}'""",
        "answers nonsense": "echo no",
    }.get(target_python)
    interpreter = tmp_path / "python"
    if script is not None:
        interpreter.write_text(f"#!/bin/sh\n{script}\n")
        interpreter.chmod(0o755)
    monkeypatch.setattr(module, "STORE_PLAN_SECONDS", 1)

    async def scenario():
        real = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        real._operator_credential = lambda: ("token", None)
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path)
        runtime.store_default_plan = lambda _target: real.store_default_plan({**target, "python": str(interpreter)})
        result = await manager.upgrade(target)
        assert result["ok"] is True and "store-migrate" not in runtime.events
        assert result["handoff"]["vault_store"]["state"] == "unknown"

    asyncio.run(scenario())


def test_a_timed_out_store_plan_stops_and_reaps_its_backup_tool(tmp_path, monkeypatch):
    import ctypes
    import signal
    from contextlib import suppress

    module = _manager()
    pid_file = tmp_path / "backup.pid"
    backup = (
        "import os, signal, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(20)"
    )
    interpreter = tmp_path / "target-python"
    interpreter.write_text(
        f"#!{sys.executable}\nimport subprocess, sys\n"
        f"subprocess.run([sys.executable, '-c', {backup!r}], stdout=subprocess.DEVNULL)\n"
    )
    interpreter.chmod(0o700)
    monkeypatch.setattr(module, "STORE_PLAN_SECONDS", 3)
    runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
    runtime._operator_credential = lambda: ("operator", None)

    # Match the managed supervisor's ownership so the test can prove reaping and clean up on failure.
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    module.enable_subreaper()
    try:
        with pytest.raises(module.TargetProbeTimeout):
            asyncio.run(runtime.store_default_plan({"python": str(interpreter)}))
        pid = int(pid_file.read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if pid_file.exists():
            pid = int(pid_file.read_text())
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            with suppress(ChildProcessError):
                os.waitpid(pid, 0)
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize(("token", "keep", "reason"), [
    ("operator", "", "not_configured"),
    ("lease", "", "SCHEMA_FENCE_OPERATOR_UNAVAILABLE"),
    (None, "", "operator credential file missing"),
    (None, "1", "VAULT_STORE_KEPT_IN_FILES"),
])
def test_the_store_plan_brings_back_the_targets_own_refusal(tmp_path, monkeypatch, token, keep, reason):
    """The real probe in the target's interpreter: its refusal keeps its code, and no pipe or exit status hides it."""
    from evermatter.init import init_vault

    module = _manager()
    vault = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    init_vault(vault)
    for name, value in {
        "EVERMATTER_VAULT_PATH": str(vault),
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1:1",
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "plan",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("EVERMATTER_VAULT_BACKUP_CONFIG", raising=False)
    monkeypatch.setenv("EVERMATTER_KEEP_VAULT_IN_FILES", keep)

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: (token, None if token else "operator credential file missing")
        probe = runtime._interpreter_probe

        async def probe_this_checkout(interpreter, code, **options):
            # The probe isolates the interpreter from PYTHONPATH, so it would load whatever the venv installed.
            source = str(Path(module.__file__).parents[1])
            return await probe(interpreter, f"import sys; sys.path.insert(0, {source!r})\n{code}", **options)

        runtime._interpreter_probe = probe_this_checkout
        with pytest.raises(RuntimeError, match=reason):
            await runtime.store_default_plan({"python": sys.executable, "version": "1.2.3"})

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["migrate", "start"])
def test_failed_candidate_retains_receipt_and_stops_owned_processes(tmp_path, phase):
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        runtime.failure = phase
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.pid == 0
        assert runtime.events[-1] == "stop"
        assert manager.records.pending()["target"] == target
        assert manager.records.pending()["phase"] == "failed"
        assert manager.records.active() is None
        assert ingress.events[-1] == "unavailable"
        runtime.failure = None
        result = await manager.upgrade(None, resume=True)
        assert result["ok"] is True
        assert manager.records.pending() is None
        assert manager.records.active() == target

    asyncio.run(scenario())


def test_supervisor_start_with_receipt_does_not_launch_a_worker(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        manager.records.begin(target, worker_pid=123)
        await manager.start()
        assert runtime.events == []
        assert ingress.events == ["unavailable"]

    asyncio.run(scenario())


class _ExitedRuntime(_Runtime):
    """A serving worker that exited on its own."""

    def __init__(self, replacement_fails=False):
        super().__init__()
        self.pid = 0
        self.returncode = -11
        self.replacement_fails = replacement_fails

    async def stop(self, timeout, kill_after=None):
        self.events.append("stop")
        self.stops.append({"timeout": timeout, "kill_after": kill_after})
        self.returncode = None

    async def start(self, target, timeout):
        self.events.append("start")
        if self.replacement_fails:
            self.returncode = 2
            raise RuntimeError("candidate worker exited before readiness")
        self.pid = 200
        return "new-upstream"


def _restarting_supervisor(tmp_path, runtime, clock):
    module = _manager()
    ingress = _Ingress()
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target={"python": sys.executable, "version": "1.2.3"},
        ingress=ingress,
        runtime=runtime,
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        clock=clock,
    )
    manager.phase = "ready"
    return manager, ingress


def test_crashes_minutes_apart_are_each_restarted_in_place(tmp_path):
    # The 2026-10-30 incident: five native crashes about six minutes apart.
    async def scenario():
        now = [0.0]
        runtime = _ExitedRuntime()
        manager, ingress = _restarting_supervisor(tmp_path, runtime, lambda: now[0])
        for _ in range(5):
            runtime.pid, runtime.returncode = 0, -11
            assert await manager.restart_worker() is None
            assert manager.phase == "ready"
            now[0] += 360.0
        assert runtime.events == ["stop", "start"] * 5
        assert ingress.events == ["pause", ("resume", "new-upstream")] * 5

    asyncio.run(scenario())


def test_a_fourth_crash_inside_the_window_stops_the_supervisor(tmp_path):
    async def scenario():
        now = [0.0]
        runtime = _ExitedRuntime()
        manager, ingress = _restarting_supervisor(tmp_path, runtime, lambda: now[0])
        for _ in range(3):
            runtime.pid, runtime.returncode = 0, -11
            assert await manager.restart_worker() is None
            now[0] += 60.0
        runtime.pid, runtime.returncode = 0, -11
        assert await manager.restart_worker() is not None
        assert runtime.events == ["stop", "start"] * 3
        assert ingress.events == ["pause", ("resume", "new-upstream")] * 3
        status = manager.status()
        assert status["phase"] == "unavailable"
        assert status["worker_restarts"] == {
            "in_window": 3,
            "limit": 3,
            "window_seconds": 600.0,
            "last_exit_code": -11,
        }

    asyncio.run(scenario())


def test_a_replacement_that_never_reports_ready_stops_the_supervisor(tmp_path):
    # A worker that cannot start, or hangs past the cold-start window, gets a
    # full unit restart rather than a loop that never spends the budget.
    async def scenario():
        runtime = _ExitedRuntime(replacement_fails=True)
        manager, ingress = _restarting_supervisor(tmp_path, runtime, lambda: 0.0)
        assert await manager.restart_worker() is not None
        assert runtime.events == ["stop", "start"]
        assert ingress.events == ["pause"]
        assert manager.phase == "unavailable"

    asyncio.run(scenario())


def test_a_descendant_that_outlives_the_stop_allowance_blocks_the_restart(tmp_path):
    async def scenario():
        runtime = _ExitedRuntime()

        async def stop(timeout):
            runtime.events.append("stop")
            raise TimeoutError("managed upgrade deadline expired")

        runtime.stop = stop
        manager, ingress = _restarting_supervisor(tmp_path, runtime, lambda: 0.0)
        assert await manager.restart_worker() is not None
        # No second worker beside a surviving descendant; the unit cleans it.
        assert runtime.events == ["stop"]
        assert ingress.events == ["pause"]
        assert manager.phase == "unavailable"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("phase", "worker_pid"),
    [("ready", 200), ("recovery-required", 0)],
    ids=["transition-replaced-the-worker", "transition-failed-into-recovery"],
)
def test_a_restart_queued_behind_a_transition_keeps_its_outcome(tmp_path, phase, worker_pid):
    # The monitor saw the exit while an upgrade held the lock; the upgrade
    # then either served a new worker or recorded a failed transition.
    async def scenario():
        runtime = _ExitedRuntime()
        manager, ingress = _restarting_supervisor(tmp_path, runtime, lambda: 0.0)
        async with manager.lock:
            restart = asyncio.create_task(manager.restart_worker())
            await asyncio.sleep(0)
            manager.phase, runtime.pid = phase, worker_pid
        assert await restart is None
        assert runtime.events == []
        assert ingress.events == []
        assert manager.phase == phase

    asyncio.run(scenario())


class _ColdRuntime(_Runtime):
    def __init__(self):
        super().__init__()
        self.pid = 0
        self.start_timeouts = []

    async def start(self, target, timeout):
        self.start_timeouts.append(timeout)
        return await super().start(target, timeout)


def _cold_supervisor(tmp_path, **kwargs):
    module = _manager()
    ingress, runtime = _Ingress(), _ColdRuntime()
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target={"python": sys.executable, "version": "1.2.3"},
        ingress=ingress,
        runtime=runtime,
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        **kwargs,
    )
    return manager, runtime


@pytest.mark.parametrize("entry", ["cold-armed", "cold-race", "restart-race"])
def test_exact_cleanup_holds_ingress_until_released(tmp_path, entry):
    stop = _manager().managed_stop

    async def scenario():
        manager, runtime = _cold_supervisor(tmp_path)
        directory = manager.records.directory
        outgoing = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        intent = stop.StopIntent(
            "exact", stop.StopPhase.DISPATCH_POSSIBLE, stop.boot_identity(), stop.control_group(outgoing.pid),
            outgoing, "sample.service", "binding", 30, exact_worker=True,
        )
        original_start = runtime.start

        async def arm_before_admission(target, timeout):
            client = await original_start(target, timeout)
            if len(runtime.start_timeouts) == 1:
                stop.write_intent(directory, intent)
            return client

        if entry == "cold-armed":
            stop.write_intent(directory, intent)
        else:
            runtime.start = arm_before_admission
        if entry == "restart-race":
            manager.phase = "ready"
            assert await manager.restart_worker() is None
        else:
            await manager.start()

        status = manager.status()
        assert status["phase"] == "cleanup-held" and status["worker_pid"] == 0
        assert manager.ingress.events[-1] == "unavailable"
        assert not any(isinstance(event, tuple) and event[0] == "resume" for event in manager.ingress.events)
        starts_before_clear = 0 if entry == "cold-armed" else 1
        await manager.resume_cleanup_held_start()
        assert len(runtime.start_timeouts) == starts_before_clear

        stop.clear_intent(directory, intent.attempt)
        await manager.resume_cleanup_held_start()

        assert manager.phase == "ready" and runtime.pid == 200
        assert len(runtime.start_timeouts) == starts_before_clear + 1
        assert manager.ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


def test_managed_worker_cannot_initialize_under_an_armed_exact_cleanup(tmp_path):
    from evermatter import managed_stop as stop
    from evermatter import server_runtime

    directory = _manager().private_directory(tmp_path / "managed")
    socket = directory / stop.WORKER_SOCKET_NAME
    outgoing = stop.register_worker(socket, repair_key="")
    stop.write_intent(directory, stop.StopIntent(
        "exact", stop.StopPhase.DISPATCH_POSSIBLE, stop.boot_identity(), stop.control_group(outgoing.pid),
        outgoing, "sample.service", "binding", 30, exact_worker=True,
    ))

    with pytest.raises(RuntimeError, match="exact cleanup is armed"):
        server_runtime.initialize_runtime(load_dotenv_func=lambda **_: None, managed_socket=socket)


def test_a_cold_start_waits_its_own_budget_because_no_worker_is_serving(tmp_path):
    # A cold worker warms the same catalogs a standby does, and there is no
    # serving worker to protect. A shorter fixed readiness window stops it
    # mid-warm and the unit restarts into the same cold catalog.
    async def scenario():
        manager, runtime = _cold_supervisor(tmp_path, cold_start_timeout=900.0)
        await manager.start()
        assert runtime.start_timeouts == [900.0]
        assert manager.phase == "ready"

    asyncio.run(scenario())


def test_a_short_cold_start_budget_never_drops_below_the_floor(tmp_path):
    async def scenario():
        manager, runtime = _cold_supervisor(tmp_path, cold_start_timeout=7.0)
        await manager.start()
        assert runtime.start_timeouts == [120.0]

    asyncio.run(scenario())


def test_the_standby_warm_budget_does_not_size_the_cold_start_window(tmp_path):
    # How long a hung cold worker stays invisible is a different question from
    # how long a standby may warm beside a serving one, so lengthening the
    # standby budget must not lengthen hang detection on a cold start.
    module = _manager()

    async def scenario():
        manager, runtime = _cold_supervisor(tmp_path, standby_warm_timeout=5000.0)
        await manager.start()
        assert runtime.start_timeouts == [module.DEFAULT_COLD_START_SECONDS]

    asyncio.run(scenario())


def test_the_cold_start_budget_is_a_parameter_with_an_environment_override(monkeypatch):
    module = _manager()
    monkeypatch.delenv(module.COLD_START_ENV, raising=False)
    assert module.cold_start_budget() == module.DEFAULT_COLD_START_SECONDS
    monkeypatch.setenv(module.COLD_START_ENV, "450")
    assert module.cold_start_budget() == 450.0
    monkeypatch.setenv(module.COLD_START_ENV, "not-a-number")
    assert module.cold_start_budget() == module.DEFAULT_COLD_START_SECONDS


def test_systemd_identity_rejects_a_different_main_pid(tmp_path):
    module = _manager()
    properties = {
        "MainPID": "999999",
        "ControlGroup": "/user.slice/sample.service",
        "InvocationID": "a" * 32,
        "KillMode": "control-group",
        "SendSIGKILL": "yes",
        "TimeoutStopUSec": "30s",
    }
    with pytest.raises(RuntimeError, match="MainPID"):
        module.verify_systemd_identity("sample.service", properties=properties)


def test_systemd_identity_rejects_surviving_cgroup_process(tmp_path, monkeypatch):
    module = _manager()
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/user.slice/sample.service\n")
    (proc / "sys/kernel/random").mkdir(parents=True)
    (proc / "sys/kernel/random/boot_id").write_text("test-boot")
    cgroup = tmp_path / "cgroup/user.slice/sample.service"
    cgroup.mkdir(parents=True)
    (cgroup / "cgroup.procs").write_text(f"{os.getpid()}\n999999\n")
    properties = {
        "MainPID": str(os.getpid()),
        "ControlGroup": "/user.slice/sample.service",
        "InvocationID": "a" * 32,
        "KillMode": "control-group",
        "SendSIGKILL": "yes",
        "TimeoutStopUSec": "30s",
    }
    monkeypatch.setenv("INVOCATION_ID", "a" * 32)
    with pytest.raises(RuntimeError, match="remaining|residual|process"):
        module.verify_systemd_identity(
            "sample.service", properties=properties, proc_root=proc, cgroup_root=tmp_path / "cgroup"
        )
    (cgroup / "cgroup.procs").write_text(f"{os.getpid()}\n")
    identity = module.verify_systemd_identity(
        "sample.service", properties=properties, proc_root=proc, cgroup_root=tmp_path / "cgroup"
    )
    assert identity["unit"] == "sample.service"
    assert identity["boot"] == "test-boot"
    assert identity["invocation"] == "a" * 32


def test_target_inspection_is_read_only_and_checks_worker_protocol(tmp_path, monkeypatch):
    module = _manager()
    state = tmp_path / "untouched-state"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))

    async def scenario():
        from evermatter.install_info import installed_version

        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=8765)
        target = {"python": sys.executable, "version": installed_version()}
        inspected = await runtime.inspect(target)
        assert {key: inspected[key] for key in target} == target
        # The probe reports the target's own standby capability and the state
        # descriptors it requires; the declaration is verified, never trusted.
        assert runtime.standby_capable is True
        assert inspected["state_descriptors"]
        assert set(inspected) == {"python", "version", "state_descriptors", "stop_reservation_protocol"}
        assert inspected["stop_reservation_protocol"] == module.managed_stop.PROTOCOL
        assert await runtime.inspect(inspected) == inspected
        assert await runtime.inspect({**inspected, "stop_reservation_protocol": 100}) == inspected
        with pytest.raises(ValueError, match="declaration"):
            await runtime.inspect({**target, "state_descriptors": ["invented-descriptor"]})
        with pytest.raises(ValueError, match="does not define"):
            await runtime.inspect({**target, "supported_state_compatibility": ["collections-store-v1"]})
        with pytest.raises(ValueError):
            await runtime.inspect({**target, "version": "not-the-installed-version"})
        with pytest.raises(ValueError, match="does not define"):
            await runtime.inspect({**target, "unexpected": "field"})
        manager, ingress, serving, _ = _supervisor(tmp_path)
        serving.inspect = runtime.inspect
        result = await manager.upgrade({
            **target, "supported_state_compatibility": ["collections-store-v1"],
        })
        assert not result["ok"]
        assert serving.pid == 100
        assert serving.events == ingress.events == []
        assert not state.exists()

    asyncio.run(scenario())


@pytest.mark.parametrize("entrypoint", ["upgrade", "cold-configured", "cold-recorded", "cold-compatible"])
def test_real_older_reader_refused_for_copied_raw_orphan_before_worker_stop(tmp_path, monkeypatch, entrypoint):
    """A fresh external state cannot make a copied protected vault safe for an older reader."""
    interpreter = os.environ.get("EVERMATTER_TEST_OLDER_READER_PYTHON")
    if not interpreter:
        pytest.skip("requires an installed pre-RAW reader")
    module = _manager()
    root = tmp_path / "copied-vault"
    source = tmp_path / "original-vault"
    raw = source / "Knowledge Base/Sources/Other/__exomem_raw_v1__sample.txt"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"synthetic sensitive original")
    import shutil

    shutil.copytree(source, root)
    state = tmp_path / "fresh-state"
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "candidate.sock", host="127.0.0.1", port=8765)
        manager, ingress, serving, _ = _supervisor(tmp_path)
        serving.inspect = runtime.inspect
        serving.migration_required = runtime.migration_required
        compatible = entrypoint == "cold-compatible"
        python = sys.executable if compatible else interpreter
        # The probe compares against the staged interpreter's own release, so ask it.
        version = subprocess.run(
            [python, "-I", "-c", distribution_probe("release") + "print(release)"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        target = await runtime.inspect({"python": python, "version": version})
        assert ("raw-protection-v1" in runtime._verified_state_compatibility[1]) == compatible
        if entrypoint == "upgrade":
            result = await manager.upgrade(target)
            assert not result["ok"], result
            assert "current admission unchanged" in result["error"], result
            assert serving.pid == 100
        else:
            serving.pid = 0
            if entrypoint == "cold-recorded":
                manager.records.accept(target)
            else:
                manager.initial_target = target
            if compatible:
                await manager.start()
                assert serving.pid == 200
                assert manager.phase == "ready"
            else:
                with pytest.raises(ValueError, match="required state compatibility"):
                    await manager.start()
                assert serving.pid == 0
                assert manager.phase == "unavailable"
        if not compatible:
            assert serving.events == []
            # A refused upgrade leaves admission alone; a cold start refuses
            # calls from its first step, because no worker is serving yet.
            assert ingress.events == ([] if entrypoint == "upgrade" else ["unavailable"])
        assert not state.exists()

    asyncio.run(scenario())


def _store_reader(tmp_path, ceiling):
    """This interpreter, posing as a release whose newest collection store schema is ``ceiling``.

    The supervisor runs its probe with ``-I``, so the override rides in a wrapper, not on PYTHONPATH.
    """
    prelude = f"import sys, evermatter.collection_store.schema as s; s.SCHEMA_VERSION = {ceiling}; exec(sys.argv[1])"
    wrapper = tmp_path / f"python-store-schema-{ceiling}"
    wrapper.write_text(f'#!/bin/sh\nshift 2\nexec {shlex.quote(sys.executable)} -I -c {shlex.quote(prelude)} "$1"\n')
    wrapper.chmod(0o755)
    return str(wrapper)


def _release_of(python):
    return subprocess.run(
        [python, "-I", "-c", distribution_probe("release") + "print(release)"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.mark.parametrize("candidate", ["earlier-release", "older-store-schema", "first-enrolment"])
def test_a_candidate_older_than_the_live_store_schema_is_refused_before_worker_stop(tmp_path, monkeypatch, candidate):
    """Defect: the supervisor hands a store at schema 11 to a release that reads only schema 10. Its reader
    refuses the store, so on a fenced vault its writer gets no lease and every write on the host refuses."""
    import sqlite3
    from contextlib import closing

    interpreter = os.environ.get("EVERMATTER_TEST_OLDER_READER_PYTHON")
    if candidate == "earlier-release" and not interpreter:
        pytest.skip("requires an installed earlier reader")
    from evermatter import state_migration
    from evermatter.collection_store import authority, connection, schema

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    state_migration.record_collection_store_schema(vault, authority_check=lambda: True)
    state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)
    if candidate != "first-enrolment":
        _mixed_marker(vault)
    # The live store, as this release migrated it: at the current schema.
    connection.open_writer(connection.store_path(vault), lease_check=lambda: True).close()
    if candidate == "first-enrolment":
        # A first enrolment cut the fence and stopped before it installed the marker.
        with closing(sqlite3.connect(connection.store_path(vault))) as conn, conn:
            conn.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (authority.PENDING_CREATE, "{}"))
    python = interpreter if candidate == "earlier-release" else _store_reader(tmp_path, schema.SCHEMA_VERSION - 1)

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "candidate.sock", host="127.0.0.1", port=8765)
        manager, ingress, serving, _ = _supervisor(tmp_path)
        serving.inspect = runtime.inspect
        serving.migration_required = runtime.migration_required
        result = await manager.upgrade(await runtime.inspect({"python": python, "version": _release_of(python)}))
        assert not result["ok"], result
        assert "current admission unchanged" in result["error"], result
        assert serving.pid == 100
        assert serving.events == ingress.events == []

    asyncio.run(scenario())


@pytest.mark.parametrize(("routed", "recorded", "ceiling"), [
    pytest.param(True, None, 0, id="same-schema"),
    # After an export to files the host keeps its store until --retire-local, and an earlier release is the way back.
    pytest.param(False, None, -1, id="exported-vault"),
    # A schema the supervisor cannot read refuses nothing, or it would also refuse the release that repairs it.
    pytest.param(True, "eleven", 0, id="unreadable-schema-compatible-reader"),
])
def test_the_live_store_schema_leaves_a_candidate_a_target_when_the_store_does_not_need_it(
    tmp_path, monkeypatch, routed, recorded, ceiling,
):
    import sqlite3
    from contextlib import closing

    from evermatter import state_migration
    from evermatter.collection_store import connection, schema

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    if routed:
        state_migration.record_collection_store_schema(vault, authority_check=lambda: True)
        state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)
        _mixed_marker(vault)
    store = connection.store_path(vault)
    connection.open_writer(store, lease_check=lambda: True).close()
    if recorded is not None:
        with closing(sqlite3.connect(store)) as conn, conn:
            conn.execute("UPDATE store_meta SET value=? WHERE key=?", (recorded, schema.META_SCHEMA_VERSION))
    python = _store_reader(tmp_path, schema.SCHEMA_VERSION + ceiling)
    runtime = module.WorkerRuntime(tmp_path / "candidate.sock", host="127.0.0.1", port=8765)
    target = asyncio.run(runtime.inspect({"python": python, "version": _release_of(python)}))
    runtime.migration_required(target)  # The supervisor refuses a candidate with ValueError.


def _mixed_marker(vault):
    from evermatter.collection_store import authority

    sid = "123e4567-e89b-42d3-a456-426614174000"
    marker = authority.marker_path(vault)
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({
        "version": 1, "mode": "store", "default_authority": "file", "store_id": sid,
        "authority_epoch": 1,
        "collections": [{"collection_id": "123e4567-e89b-42d3-a456-426614174001",
                         "manifest_path": "Knowledge Base/Records/Work/_collection.md",
                         "authority": "store", "store_id": sid}],
        "collection_store_fence": {"capability": "collections-store-v1", "generation": 1},
    }))


def test_unsupported_candidate_on_copied_vault_keeps_serving_worker_admitted(
    tmp_path, monkeypatch, candidate_runtime,
):
    from evermatter import state_migration, state_paths

    vault = tmp_path / "copied-vault"
    _mixed_marker(vault)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))

    async def scenario():
        manager, ingress, runtime, _ = _supervisor(tmp_path)
        candidate, actual = candidate_runtime
        actual["supported_state_compatibility"] = []
        runtime.inspect = candidate.inspect
        runtime.migration_required = candidate.migration_required
        result = await manager.upgrade({"python": sys.executable, "version": "1.2.3"})
        assert not result["ok"]
        assert runtime.pid == 100
        assert runtime.events == ingress.events == []
        assert manager.records.pending() is None
        assert not state_paths.vault_state_dir(vault).exists()
        assert state_migration.recorded_descriptor_ids(vault) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("enroll_at_cutover", [False, True])
def test_unsupported_optional_state_never_stops_the_serving_worker(
    tmp_path, monkeypatch, enroll_at_cutover,
):
    from evermatter import state_migration

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)

    def enroll():
        state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        target["state_descriptors"] = list(state_migration.declared_descriptor_ids())
        inspected = _manager().WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.migration_required = inspected.migration_required
        if enroll_at_cutover:
            async def detach():
                enroll()
            ingress.detach_streams = detach
        else:
            enroll()
        result = await manager.upgrade(target)
        assert not result["ok"]
        assert runtime.pid == 100
        assert "stop" not in runtime.events
        assert "migrate" not in runtime.events
        assert "unavailable" not in ingress.events
        assert manager.records.pending() is None
        if enroll_at_cutover:
            assert ingress.events[-1] == ("resume", None)
        else:
            assert ingress.events == []

    asyncio.run(scenario())


def test_a_supervisor_older_than_the_vault_state_names_the_launcher_fix_before_touching_the_worker(
    tmp_path, monkeypatch,
):
    from evermatter import state_migration, state_paths

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)
    # A newer worker recorded an optional format that this supervisor's release predates.
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["descriptors"] = sorted([*payload["descriptors"], "sample-format-v9"])
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        assert "sample-format-v9" in manager.status()["upgrade_blocker"]
        result = await manager.upgrade(target)
        assert not result["ok"]
        assert "sample-format-v9" in result["error"]
        assert "docs/managed-service-upgrades.md" in result["error"]
        assert runtime.events == []
        assert ingress.events == []
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_a_supervisor_that_predates_the_recorded_format_still_starts_the_worker(
    tmp_path, monkeypatch,
):
    """A manifest that records an optional format the launcher's catalogs predate
    still starts the worker that wrote it: the verdict is the target's own,
    computed under its interpreter. The launcher's own read only gates
    orchestrating upgrades, which still names the launcher fix."""
    from evermatter import state_migration

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)
    monkeypatch.setattr(
        state_migration,
        "_OPTIONAL_COMPATIBILITY_IDS",
        state_migration._OPTIONAL_COMPATIBILITY_IDS - {"collections-store-v1"},
    )
    # The launcher's own read now fails the way an older release's did, so
    # orchestration still refuses with the documented offline fix.
    assert "collections-store-v1" in module.upgrade_blocker()

    async def scenario():
        manager, ingress, serving, _ = _supervisor(tmp_path)
        real = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        serving.inspect = real.inspect
        serving.migration_required = real.migration_required
        serving.pid = 0
        manager.initial_target = {
            "python": sys.executable, "version": _release_of(sys.executable),
        }
        await manager.start()
        assert serving.pid == 200
        assert serving.events == ["start"]
        assert manager.phase == "ready"
        assert ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


def test_a_candidate_refuses_state_its_own_release_cannot_read(
    tmp_path, monkeypatch, caplog,
):
    """The verdict is the candidate's own: a rollback candidate that predates a
    recorded optional format refuses itself before the serving worker is
    touched, even when the launcher's catalogs do know the format. The
    refusal carries the target's own reason to the journal."""
    from evermatter import state_migration, state_paths

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    # The vault records a format id this launcher's catalogs know as optional,
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["descriptors"] = sorted([*payload["descriptors"], "sample-format-v9"])
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(
        state_migration,
        "_OPTIONAL_COMPATIBILITY_IDS",
        state_migration._OPTIONAL_COMPATIBILITY_IDS | {"sample-format-v9"},
    )
    # so orchestration is not blocked; the candidate's own release predates it.
    assert module.upgrade_blocker() is None

    async def scenario():
        manager, ingress, serving, _ = _supervisor(tmp_path)
        real = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        serving.inspect = real.inspect
        serving.migration_required = real.migration_required
        target = {"python": sys.executable, "version": _release_of(sys.executable)}
        with caplog.at_level(logging.WARNING, logger="evermatter.service_manager"):
            result = await manager.upgrade(target)
        assert not result["ok"], result
        assert "current admission unchanged" in result["error"], result
        # The target's own reason reached the journal: the verdict path, not
        # the launcher's own read, refused this candidate.
        assert "does not recognize: sample-format-v9" in caplog.text
        assert serving.pid == 100
        assert serving.events == ingress.events == []
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_a_recorded_worker_that_reports_it_cannot_serve_stops_the_first_start(
    tmp_path, monkeypatch,
):
    """The active target's own verdict refuses too: a recorded worker whose
    release cannot serve the vault's state is not spawned, and the first
    start stops with a failed status."""
    from evermatter import state_migration, state_paths

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    # The vault records a format id no release here knows: the recorded
    # worker's own verdict is refuse, and the supervisor does not spawn it.
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["descriptors"] = sorted([*payload["descriptors"], "sample-format-v9"])
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    async def scenario():
        manager, ingress, serving, _ = _supervisor(tmp_path)
        real = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        serving.inspect = real.inspect
        serving.migration_required = real.migration_required
        serving.pid = 0
        manager.initial_target = {
            "python": sys.executable, "version": _release_of(sys.executable),
        }
        with pytest.raises(ValueError, match="does not recognize"):
            await manager.start()
        assert serving.pid == 0
        assert serving.events == []
        assert manager.phase == "unavailable"

    asyncio.run(scenario())


@pytest.mark.parametrize("report", [None, "not-a-verdict"])
def test_a_target_without_a_verdict_leaves_the_supervisors_own_read(
    tmp_path, monkeypatch, candidate_runtime, report,
):
    """A candidate whose probe reports no verdict -- a release that predates the
    field, or a report that is not a verdict -- leaves the supervisor's own read
    as the fallback, and state that read cannot parse declares the migrator
    instead of failing the declaration."""
    from evermatter import state_migration, state_paths

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))

    async def scenario():
        runtime, actual = candidate_runtime
        if report is not None:
            actual["state_verdict"] = report
        target = await runtime.inspect({"python": sys.executable, "version": "1.2.3"})
        assert runtime._verified_state_compatibility[4] is None
        assert runtime.migration_required(target) == (False, "declared_none")
        # Neither side can read this manifest: the declaration is the migrator's.
        payload["families"] = "invalid"
        manifest.write_text(json.dumps(payload), encoding="utf-8")
        assert runtime.migration_required(target) == (
            True, "state manifest unreadable by supervisor"
        )

    asyncio.run(scenario())


def test_a_target_that_reports_no_verdict_proceeds_past_an_unreadable_manifest(
    tmp_path, monkeypatch,
):
    """When the target reports no verdict and the launcher's own read fails, a
    first start declares the migration and lets the worker's own gate decide;
    the launcher never interprets the format itself."""
    from evermatter import state_migration

    module = _manager()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)
    monkeypatch.setattr(
        state_migration,
        "_OPTIONAL_COMPATIBILITY_IDS",
        state_migration._OPTIONAL_COMPATIBILITY_IDS - {"collections-store-v1"},
    )

    async def scenario():
        manager, ingress, serving, _ = _supervisor(tmp_path)
        real = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        serving.migration_required = real.migration_required
        serving.pid = 0
        await manager.start()
        assert serving.pid == 200
        assert serving.events == ["inspect", "start"]
        assert manager.phase == "ready"

    asyncio.run(scenario())


def test_a_handoff_declares_the_migration_when_neither_side_reads_the_state(
    tmp_path, monkeypatch, candidate_runtime,
):
    """A target that cannot report a verdict over a manifest the launcher cannot
    read still runs the handoff's migrator step: the migrator decides under the
    target's interpreter."""
    from evermatter import state_migration, state_paths

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["families"] = "invalid"
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        candidate, _ = candidate_runtime
        runtime.inspect = candidate.inspect
        runtime.migration_required = candidate.migration_required
        result = await manager.upgrade(target)
        assert result["ok"], result
        assert runtime.events == ["stop", "migrate", "start"]
        assert ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


@pytest.fixture
def candidate_runtime(tmp_path, monkeypatch):
    from evermatter import state_migration

    module = _manager()
    actual = {
        "version": "1.2.3",
        "protocol": module.WORKER_PROTOCOL,
        "state_descriptors": list(state_migration.declared_descriptor_ids()),
        "supported_state_compatibility": list(state_migration.supported_state_compatibility_ids()),
    }

    async def communicate():
        return json.dumps(actual).encode(), None

    async def probe(*args, **kwargs):
        return SimpleNamespace(returncode=0, communicate=communicate)

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", probe)
    return module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1), actual


def test_conditionally_supporting_candidate_skips_unchanged_physical_families(
    tmp_path, monkeypatch, candidate_runtime,
):
    from evermatter import state_migration

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)
    state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        inspected, _ = candidate_runtime
        runtime.inspect = inspected.inspect
        runtime.migration_required = inspected.migration_required
        result = await manager.upgrade(target)
        assert result["ok"]
        assert "migrate" not in runtime.events
        assert result["handoff"]["migration"]["state"] == "skipped"
        assert ingress.events[-1] == ("resume", "new-upstream")

    asyncio.run(scenario())


def test_served_context_keeps_earlier_application_state_compatible(
    tmp_path, monkeypatch, candidate_runtime,
):
    """A new external sidecar must not require migration during a compatible rollback.

    The brief watermark sidecar is the same kind of state: it is rebuilt from nothing (a missing
    watermark reads as a first read), so an earlier application that lacks it needs no migration.
    So is the word index over Records rows, which a pass builds again.
    """
    from evermatter import state_migration

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)

    async def scenario():
        runtime, actual = candidate_runtime
        actual["state_descriptors"] = [
            name for name in actual["state_descriptors"]
            if name not in {"served-context", "brief-watermarks", "record-words"}
        ]
        target = await runtime.inspect({"python": sys.executable, "version": "1.2.3"})
        assert runtime.migration_required(target) == (False, "declared_none")

    asyncio.run(scenario())


@pytest.mark.parametrize("invalidate", ["changed-target", "failed-target", "failed-probe"])
def test_optional_support_cannot_outlive_its_verified_candidate(
    tmp_path, monkeypatch, candidate_runtime, invalidate, abc,
):
    from evermatter import state_migration

    abc.release()
    vault = tmp_path / "copied-vault"
    shutil.copytree(abc.root, vault)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    assert state_migration.recorded_descriptor_ids(vault) is None

    async def scenario():
        runtime, actual = candidate_runtime
        target = await runtime.inspect({"python": sys.executable, "version": "1.2.3"})
        assert runtime.migration_required(target) == (True, "state manifest records no descriptor set")
        if invalidate == "changed-target":
            target["state_descriptors"].append("another-family")
        else:
            if invalidate == "failed-probe":
                actual["supported_state_compatibility"] = [None]
                invalid = target
            else:
                invalid = {**target, "unexpected": "field"}
            with pytest.raises(ValueError):
                await runtime.inspect(invalid)
        with pytest.raises(ValueError, match="does not support"):
            runtime.migration_required(target)

    asyncio.run(scenario())


@pytest.mark.parametrize("compatibility", [[], ["collections-store-v1"]])
def test_legacy_operator_target_survives_new_supervisor_resume(
    tmp_path, monkeypatch, candidate_runtime, compatibility,
):
    from evermatter import service_upgrade, state_migration

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)

    async def scenario():
        manager, _, runtime, target = _supervisor(tmp_path)
        inspected, actual = candidate_runtime
        actual["supported_state_compatibility"] = compatibility
        target["state_descriptors"] = list(actual["state_descriptors"])
        runtime.inspect = inspected.inspect
        runtime.migration_required = inspected.migration_required
        runtime.failure = "start"
        assert not (await manager.upgrade(target))["ok"]
        assert manager.records.pending()["target"] == target
        runtime.failure = None
        result = await manager.upgrade(None, resume=True)
        assert result["ok"]
        assert manager.status()["active"] == target
        assert service_upgrade._wait_for_target(manager.records.directory, target, result) == result

    asyncio.run(scenario())


def test_control_requests_are_bounded_and_have_no_public_route(tmp_path):
    module = _manager()

    async def scenario():
        manager, _, _, _ = _supervisor(tmp_path)
        path = tmp_path / "managed/control.sock"
        async with await module.control_server(path, manager):
            reader, writer = await asyncio.open_unix_connection(str(path))
            writer.write(b'{"command":"status"}\n')
            await writer.drain()
            import json

            status = json.loads(await reader.readline())
            assert status["ok"] is True
            assert status["unit"] == "sample.service"
            writer.close()
            await writer.wait_closed()
            assert path.stat().st_mode & 0o777 == 0o600
            reader, writer = await asyncio.open_unix_connection(str(path))
            writer.write(b"x" * 65537 + b"\n")
            await writer.drain()
            response = await reader.readline()
            assert json.loads(response)["ok"] is False
            writer.close()
            await writer.wait_closed()

    asyncio.run(scenario())


def test_record_failure_before_stop_reopens_old_admission(tmp_path, monkeypatch):
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)

        def fail(*args, **kwargs):
            raise OSError("record could not be persisted")

        monkeypatch.setattr(manager.records, "begin", fail)
        result = await manager.upgrade(target)
        assert not result["ok"]
        assert runtime.events == ["inspect"]
        assert ingress.events[-1] == ("resume", None)
        assert manager.phase == "ready"

    asyncio.run(scenario())


def test_managed_background_work_keeps_the_serving_worker_attached(tmp_path):
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME)
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)
        manager.stop_drain_timeout = 0.3
        work = stop.try_lock(directory, worker.lock, exclusive=False)
        assert work is not None
        try:
            result = await manager.upgrade(target)
        finally:
            os.close(work)

        assert not result["ok"] and "background work" in result["error"]
        assert 0.3 <= result["handoff"]["background_work"]["waited_s"] < 5
        assert runtime.events == ["inspect"] and "pause" not in ingress.events
        assert manager.phase == "ready"
        assert manager.records.pending() is None and stop.read_intent(directory) is None
        assert not (directory / stop.STOP_WANTED_NAME).exists()

    asyncio.run(scenario())


def test_a_handoff_wins_the_stop_while_background_work_claims_without_a_break(tmp_path):
    """Units that overlap keep a shared claim on the stop lock at every instant. Fails when the handoff needs
    one moment with no claim at all, which a busy vault never gives, and so refuses every install."""
    stop = _manager().managed_stop
    finished = threading.Event()
    units = []

    def background_work(reservation):
        # Each unit claims the next before it releases its own, as concurrent jobs do.
        held = None
        while not finished.is_set():
            permit = reservation.claim()
            if held is not None:
                held.close()
                units.append(1)
            held = permit
            time.sleep(0.02)
        if held is not None:
            held.close()

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)
        manager.stop_drain_timeout = 10
        reservation = stop.WorkerReservation(directory, worker, stop.boot_identity(), stop.control_group(worker.pid))
        jobs = [threading.Thread(target=background_work, args=(reservation,)) for _ in range(2)]
        for job in jobs:
            job.start()
        try:
            while len(units) < 4:
                await asyncio.sleep(0.01)
            started = time.monotonic()
            result = await manager.upgrade(target)
            waited = time.monotonic() - started
        finally:
            finished.set()
            for job in jobs:
                job.join()

        assert result["ok"], result
        assert runtime.events.count("stop") == 1
        assert waited < manager.stop_drain_timeout
        assert not (directory / stop.STOP_WANTED_NAME).exists()

    asyncio.run(scenario())


class _BusyThenQuietIngress(_Ingress):
    """One old request until `quiet_at`, then none; `on_wait` runs on each check while it is old."""

    def __init__(self, quiet_at, on_wait=lambda: None):
        super().__init__()
        self.quiet_at, self.on_wait = quiet_at, on_wait

    def oldest_age(self):
        if time.monotonic() < self.quiet_at:
            self.on_wait()
            return 3600.0
        return None


def _serving_stop_supervisor(tmp_path, stop):
    manager, ingress, runtime, target = _supervisor(tmp_path)
    directory = manager.records.directory
    worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
    runtime.pid = worker.pid
    target["stop_reservation_protocol"] = stop.PROTOCOL
    manager.records.accept(target)
    return manager, runtime, target, worker


def test_a_long_ingress_wait_leaves_background_work_its_whole_budget(tmp_path):
    """Fails when time spent waiting for quiet ingress counts against the background-work budget: the stop then
    gives a running unit one poll, refuses, and blames background work for a wait that ingress caused."""
    stop = _manager().managed_stop

    async def scenario():
        manager, runtime, target, worker = _serving_stop_supervisor(tmp_path, stop)
        manager.stop_drain_timeout = 1.0
        started = time.monotonic()
        manager.ingress = _BusyThenQuietIngress(started + 1.5)
        unit = stop.try_lock(manager.records.directory, worker.lock, exclusive=False)
        assert unit is not None
        # The unit ends after ingress goes quiet, well inside its own budget.
        threading.Timer(1.8, os.close, [unit]).start()
        result = await manager.upgrade(target)

        assert result["ok"], result
        assert runtime.events.count("stop") == 1

    asyncio.run(scenario())


def test_a_repeated_wait_leaves_the_worker_time_to_end_or_name_its_work(tmp_path):
    """Fails when the attempts before it used up the bound and a repeated wait gets one poll: work that would end
    early then puts the update off, and the refusal names nothing."""
    stop = _manager().managed_stop
    waits = []

    async def scenario():
        manager, _runtime, target, _worker = _serving_stop_supervisor(tmp_path, stop)
        manager.stop_drain_timeout = 1.0

        async def waited_whole(_expected, seconds):
            waits.append(seconds)
            await asyncio.sleep(1.1)

        async def still_busy(_timeout):
            return False

        manager._drain_background_work = waited_whole
        manager.ingress.drain = still_busy
        result = await manager.upgrade(target)
        assert not result["ok"], result

    asyncio.run(scenario())
    assert len(waits) > 1
    assert waits == [1.0] * len(waits)


def test_background_work_claims_while_the_handoff_waits_for_quiet_ingress(tmp_path):
    """Fails when the stop holds background work out for the whole wait for quiet ingress, which can last the
    patience window, rather than only from the pause to the stop."""
    stop = _manager().managed_stop
    claims = {"waiting": [], "paused": []}

    async def scenario():
        manager, runtime, target, worker = _serving_stop_supervisor(tmp_path, stop)
        reservation = stop.WorkerReservation(
            manager.records.directory, worker, stop.boot_identity(), stop.control_group(worker.pid),
        )

        def claim(phase):
            permit = reservation.claim()
            claims[phase].append(permit is not None)
            if permit is not None:
                permit.close()

        ingress = _BusyThenQuietIngress(time.monotonic() + 0.3, on_wait=lambda: claim("waiting"))
        pause = ingress.pause

        def pause_and_claim():
            pause()
            claim("paused")

        ingress.pause = pause_and_claim
        manager.ingress = ingress
        result = await manager.upgrade(target)

        assert result["ok"], result
        assert claims["waiting"] and all(claims["waiting"]), "background work runs while ingress is busy"
        assert claims["paused"] == [False], "the stop holds background work out from the pause"

    asyncio.run(scenario())


def test_a_reservation_that_fails_after_taking_the_drained_lock_closes_it_once(tmp_path, monkeypatch):
    """The reservation owns the lock that the drain hands it and closes it when it fails. Fails when the supervisor
    closes the same descriptor again, which raises EBADF over the real error or closes another thread's file."""
    stop = _manager().managed_stop
    drained, closes = [], []
    poll, real_close = stop.StopDrain.poll, os.close

    def recording_poll(self):
        descriptor = poll(self)
        if descriptor is not None:
            drained.append(descriptor)
        return descriptor

    def recording_close(descriptor):
        closes.append(descriptor)
        real_close(descriptor)

    def worker_changed(*_args, **_kwargs):
        raise ValueError("the serving worker changed before stop reservation")

    monkeypatch.setattr(stop.StopDrain, "poll", recording_poll)
    monkeypatch.setattr(stop, "_prepare_stop", worker_changed)

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)
        reserve = manager._reserve_serving_stop

        def recording_reserve(*args, **kwargs):
            monkeypatch.setattr(os, "close", recording_close)
            try:
                return reserve(*args, **kwargs)
            finally:
                monkeypatch.setattr(os, "close", real_close)

        monkeypatch.setattr(manager, "_reserve_serving_stop", recording_reserve)
        result = await manager.upgrade(target)

        assert not result["ok"] and manager.phase == "ready"
        assert ingress.events[-1] == ("resume", None)
        assert drained and closes.count(drained[-1]) == 1
        assert stop.read_intent(directory) is None

    asyncio.run(scenario())


def test_fresh_upgrade_can_withdraw_its_orphaned_prepared_intent(tmp_path, monkeypatch):
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)

        with monkeypatch.context() as failed_sync:
            def refuse_sync(_directory):
                raise OSError("the reservation directory did not sync")

            failed_sync.setattr(stop, "sync_directory", refuse_sync)
            refused = await manager.upgrade(target)

        assert not refused["ok"] and "stop" not in runtime.events
        assert manager.records.pending() is None
        assert stop.read_intent(directory).phase is stop.StopPhase.PREPARED
        assert ingress.events[-1] == ("resume", None)

        result = await manager.upgrade(target)
        assert result["ok"] and runtime.events.count("stop") == 1
        assert stop.read_intent(directory) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("declined", [False, True])
def test_resume_retries_an_interrupted_pre_dispatch_withdrawal(tmp_path, monkeypatch, declined):
    """Defect of the declined case: the resume forgot the owner's no and moved the vault."""
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _store_default_supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)
        begin = manager.records.begin

        def uncertain_begin(*args, **kwargs):
            begin(*args, **kwargs)
            raise OSError("the transition directory did not sync")

        def refuse_unlink():
            raise OSError("the transition could not be removed")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(manager.records, "begin", uncertain_begin)
            interrupted.setattr(manager.records, "clear_pending", refuse_unlink)
            refused = await manager.upgrade(target, decline_store_migration=declined)

        assert not refused["ok"] and "stop" not in runtime.events
        intent = stop.read_intent(directory)
        assert intent.phase is stop.StopPhase.PREPARED
        assert manager.records.pending()["stop_attempt"] == intent.attempt
        assert ingress.events[-1] == ("resume", None)

        resumed = await manager.upgrade(None, resume=True)

        assert resumed["ok"] and runtime.events.count("stop") == (1 if declined else 2)
        assert resumed["handoff"]["vault_store"]["state"] == ("declined" if declined else "migrated")
        assert stop.read_intent(directory) is None and manager.records.pending() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("uses_store", [False, True])
def test_legacy_target_can_only_leave_the_file_catalogue_retired(tmp_path, uses_store):
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        repair_key = "" if uses_store else stop._lexical_repair_key(tmp_path)
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key=repair_key)
        runtime.pid = worker.pid
        runtime.uses_store_catalogue = lambda: uses_store
        manager.records.accept({**target, "stop_reservation_protocol": stop.PROTOCOL})

        result = await manager.upgrade(target)

        if uses_store:
            assert result["ok"] and "stop" in runtime.events
        else:
            assert not result["ok"] and "recover deferred search repair" in result["error"]
            assert ingress.events == [] and runtime.events == ["inspect"]
        assert manager.records.pending() is None and stop.read_intent(directory) is None

    asyncio.run(scenario())


def test_managed_stop_blocks_late_work_before_detaching_streams(tmp_path, monkeypatch):
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="")
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)
        work = stop.WorkerReservation(directory, worker, stop.boot_identity(), stop.control_group(worker.pid))

        async def detach():
            assert work.claim() is None
            prepared = stop.read_intent(directory)
            assert prepared is not None and prepared.phase is stop.StopPhase.PREPARED

        monkeypatch.setattr(ingress, "detach_streams", detach)

        result = await manager.upgrade(target)

        assert result["ok"] and runtime.events == ["inspect", "stop", "migrate", "start"]
        assert manager.records.pending() is None and stop.read_intent(directory) is None

    asyncio.run(scenario())


def test_predispatch_failure_withdraws_a_managed_stop_without_signalling(tmp_path, monkeypatch):
    stop = _manager().managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME)
        runtime.pid = worker.pid
        target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(target)

        async def detach():
            raise RuntimeError("could not detach a stream")

        monkeypatch.setattr(ingress, "detach_streams", detach)

        result = await manager.upgrade(target)

        assert not result["ok"] and runtime.events == ["inspect"]
        assert manager.phase == "ready" and ingress.events[-1] == ("resume", None)
        assert manager.records.pending() is None and stop.read_intent(directory) is None

    asyncio.run(scenario())


def test_global_deadline_bounds_standalone_stream_detach(tmp_path, monkeypatch):
    module = _manager()
    deadline = module.Deadline
    # Record persistence must not exhaust the budget before detachment starts.
    monkeypatch.setattr(module, "Deadline", lambda seconds: deadline(seconds, clock=lambda: 0.0))

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        manager.transition_timeout = 0.05
        detachment = []

        async def stuck():
            detachment.append("entered")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                detachment.append("cancelled")
                raise

        monkeypatch.setattr(ingress, "detach_streams", stuck)
        result = await asyncio.wait_for(manager.upgrade(target), 0.5)
        assert detachment == ["entered", "cancelled"], result
        assert not result["ok"], result
        assert manager.phase == "recovery-required", result
        assert ingress.events[-1] == "unavailable"
        assert runtime.events == ["inspect", "stop"]
        assert manager.records.pending()["phase"] == "failed"
        assert manager.records.pending()["worker_pid"] == 0

    asyncio.run(scenario())


class _StandbyRuntime(_Runtime):
    """A runtime whose candidate can warm beside the worker still serving."""

    def __init__(self):
        super().__init__()
        self.standby_capable = True
        self.standby_waiting = "graph_snapshot"
        self.standby_failure = None
        self.migration = (False, "declared_none")
        self.promoted = None
        # None, "warm" while the candidate runs, or "exited" once it died on its own.
        self.standby_state = None

    @property
    def standby_alive(self):
        return self.standby_state == "warm"

    async def start_standby(self, target, timeout):
        self.events.append("start-standby")
        assert self.pid, "the standby must warm while the old worker still serves"
        if self.standby_failure in {"budget", "cleanup"}:
            raise TimeoutError("standby warm budget expired")
        if self.standby_failure == "spawn":
            raise RuntimeError("standby could not be spawned")
        self.standby_state = "warm"
        return "standby-upstream"

    async def retained_standby(self, target):
        if self.standby_state == "exited":
            return None, "exited"
        return ("standby-upstream", None) if self.standby_alive else (None, None)

    async def discard_standby(self, timeout=10):
        self.events.append("discard-standby")
        if self.standby_failure == "cleanup":
            raise TimeoutError("candidate exit was not proven")
        self.standby_state = None

    def migration_required(self, target):
        return self.migration

    async def promote_standby(self, *, migrated, timeout):
        self.events.append("promote")
        assert self.pid == 0, "promotion overlapped the previous worker"
        self.standby_state = None
        self.promoted = migrated
        self.pid = 200
        # As the real runtime does: the record is retained as soon as the
        # promotion is accepted, before readiness is awaited.
        self.promotion_record = {"ok": True, "snapshot": "current", "migrated": migrated}
        if self.standby_failure == "promote":
            raise RuntimeError("standby refused promotion")
        return "new-upstream", self.promotion_record


def _standby_supervisor(tmp_path, **kwargs):
    module = _manager()
    ingress, runtime = _Ingress(), _StandbyRuntime()
    target = {"python": sys.executable, "version": "1.2.3"}
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target=target,
        ingress=ingress,
        runtime=runtime,
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        **kwargs,
    )
    return manager, ingress, runtime, target


@pytest.mark.parametrize("refusal", ["compatibility", "budget-before-detach"])
def test_rejected_candidate_cleanup_keeps_old_worker_admitted_past_cutover(
    tmp_path, monkeypatch, refusal
):
    import httpx

    from evermatter import state_migration
    from evermatter.service_ingress import IngressLimits, ServiceIngress

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)

    async def scenario():
        manager, _, runtime, target = _standby_supervisor(tmp_path, transition_timeout=0.03)
        if refusal == "budget-before-detach":
            import time

            begin = manager.records.begin

            def persist_past_budget(*args, **kwargs):
                begin(*args, **kwargs)
                time.sleep(0.06)

            monkeypatch.setattr(manager.records, "begin", persist_past_budget)
        inspected = _manager().WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.migration_required = inspected.migration_required
        target["state_descriptors"] = list(state_migration.declared_descriptor_ids())
        ingress = ServiceIngress(IngressLimits(queue_timeout=0.01))
        manager.ingress = ingress
        cleanup_started, cleanup_finished = asyncio.Event(), asyncio.Event()

        async def detach():
            state_migration.record_collection_store_compatibility(vault, authority_check=lambda: True)

        async def discard(timeout):
            cleanup_started.set()
            await asyncio.sleep(0.1)
            cleanup_finished.set()

        ingress.detach_streams = detach
        runtime.discard_standby = discard
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"worker": "old"})),
            base_url="http://worker",
        ) as upstream, httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ingress), base_url="http://service",
        ) as client:
            ingress.resume(upstream)
            upgrade = asyncio.create_task(manager.upgrade(target))
            await asyncio.wait_for(cleanup_started.wait(), 1)
            response = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            served_during_cleanup = not cleanup_finished.is_set()
            result = await asyncio.wait_for(upgrade, 1)
            assert not result["ok"]
            assert runtime.pid == 100, (result, runtime.events)
            assert "stop" not in runtime.events
            assert served_during_cleanup
            assert response.status_code == 200
            assert response.json() == {"worker": "old"}
            assert manager.phase == "ready"
            assert manager.records.pending() is None
            await ingress.aclose()

    asyncio.run(scenario())


def test_standby_warms_before_ingress_pauses_and_is_promoted_after_the_stop(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] is True
        # The standby warms first, and nothing is paused or stopped until it is
        # cutover-ready. Migration is skipped because the target declares none.
        assert runtime.events == ["inspect", "start-standby", "stop", "promote"]
        assert ingress.events == ["pause", "drain", "detach", ("resume", "new-upstream")]
        assert result["handoff"]["standby"] == "ready"
        assert result["handoff"]["migration"] == {"state": "skipped", "reason": "declared_none"}
        assert result["handoff"]["promotion"]["snapshot"] == "current"
        assert runtime.promoted is False

    asyncio.run(scenario())


@pytest.mark.parametrize("proved", [True, False])
def test_store_mode_rollback_requires_a_guarded_legacy_standby(tmp_path, monkeypatch, proved):
    from evermatter import server_runtime

    module = _manager()
    stop = module.managed_stop

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        directory = manager.records.directory
        vault, state = tmp_path / "vault", tmp_path / "state"
        placement = stop.worker_placement(vault, state)
        monkeypatch.setattr(server_runtime, "resolve_managed_placement", lambda: (vault, state))
        placed = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="", placement=placement)
        runtime.pid = placed.pid
        runtime.uses_store_catalogue = lambda: True
        manager.records.accept({**target, "stop_reservation_protocol": stop.PROTOCOL})
        launch = module.WorkerRuntime(directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1)

        async def prove_environment(_target, expected):
            assert expected == placement
            return {"EVERMATTER_VAULT_PATH": str(vault), "EVERMATTER_STATE_ROOT": str(state),
                    stop.EXPECTED_PLACEMENT_ENV: expected}

        start = runtime.start_standby

        async def start_standby(candidate, timeout):
            command = launch._worker_command(candidate, launch.standby_socket, standby=True)
            assert command[:4] == [target["python"], "-I", str(module._LEGACY_WORKER_BOOTSTRAP), "worker"]
            assert launch._owned_child_environment(None)[stop.EXPECTED_PLACEMENT_ENV] == placement
            return await start(candidate, timeout)

        runtime.prove_transition_environment = prove_environment
        runtime.pin_transition_environment = launch.pin_transition_environment
        runtime.start_standby = start_standby
        runtime.legacy_standby_matches = lambda candidate, expected: proved and candidate == target and expected == placement

        outcome = await manager.upgrade(target)

        if proved:
            assert outcome["ok"], outcome
            assert runtime.events == ["inspect", "start-standby", "stop", "promote"]
            assert manager.records.active() == {**target, "worker_placement": placement}
        else:
            assert "legacy standby did not prove" in outcome["error"]
            assert "stop" not in runtime.events and "detach" not in ingress.events
        assert manager.records.pending() is None
        assert stop.read_intent(directory) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("restart", [False, True], ids=["cold-start", "worker-restart"])
@pytest.mark.parametrize("drift", [False, True], ids=["placement-matches", "dotenv-rebound"])
def test_accepted_legacy_placement_is_required_before_starting_again(tmp_path, monkeypatch, restart, drift):
    from evermatter.vault import shipped_schema_target

    module = _manager()
    stop = module.managed_stop
    vault, other, state = (tmp_path / name for name in ("vault", "other", "state"))
    for root in (vault, other):
        schema = shipped_schema_target(root)
        schema.mkdir(parents=True)
        (schema / "SKILL.md").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        placement = stop.worker_placement(vault, state)
        dotenv = tmp_path / ".env"
        dotenv.write_text(f"EVERMATTER_VAULT_PATH={vault}\n")
        manager.records.accept(target, worker_placement=placement)
        if drift:
            dotenv.write_text(f"EVERMATTER_VAULT_PATH={other}\n")

        launch = module.WorkerRuntime(manager.records.directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1)
        runtime.prove_transition_environment = launch.prove_transition_environment
        runtime.pin_transition_environment = launch.pin_transition_environment
        runtime.pid = 0
        inspect, start = runtime.inspect, runtime.start

        async def inspect_bound(candidate):
            assert "worker_placement" not in candidate
            assert launch._vault_setting() == str(vault)
            assert launch._owned_child_environment(None)[stop.EXPECTED_PLACEMENT_ENV] == placement
            return await inspect(candidate)

        async def start_bound(candidate, timeout):
            command = launch._worker_command(candidate, launch.socket_path, standby=False)
            assert command[:4] == [target["python"], "-I", str(module._LEGACY_WORKER_BOOTSTRAP), "worker"]
            return await start(candidate, timeout)

        runtime.inspect = inspect_bound
        runtime.start = start_bound
        if restart:
            manager.phase = "ready"
            error = await manager.restart_worker()
            if drift:
                assert "could not prove the legacy replacement's vault and state directory" in error
            else:
                assert error is None
        elif drift:
            with pytest.raises(module.StopRepairTargetError, match="could not prove the legacy replacement"):
                await manager.start()
        else:
            await manager.start()

        expected_events = ["stop"] if restart else []
        if drift:
            assert manager.phase == "unavailable"
            assert ("resume", "new-upstream") not in ingress.events
        else:
            expected_events += ["inspect", "start"]
            assert manager.phase == "ready"
            assert ingress.events[-1] == ("resume", "new-upstream")
        assert runtime.events == expected_events
        assert manager.records.active() == {**target, "worker_placement": placement}

    asyncio.run(scenario())


@pytest.mark.parametrize("start", ["worker-restart", "refresh-open", "cold-start"])
def test_accepted_placement_holds_until_a_cold_start_outside_a_refresh(tmp_path, monkeypatch, start):
    """A worker restart and a start under a launcher refresh keep the accepted vault and state directory. A cold
    start with no refresh open records the operator's new placement. Fails when a moved state directory makes every
    start refuse, or when a start during a refresh moves the worker away from the placement its stop protected."""
    from evermatter.vault import shipped_schema_target

    module = _manager()
    stop = module.managed_stop
    vault, state, foreign = (tmp_path / name for name in ("vault", "state", "foreign-state"))
    schema = shipped_schema_target(vault)
    schema.mkdir(parents=True)
    (schema / "SKILL.md").touch()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    service_env = tmp_path / "service.env"
    service_env.write_text(f"EVERMATTER_STATE_ROOT={state}\n")

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        directory = manager.records.directory
        target["stop_reservation_protocol"] = stop.PROTOCOL
        placement = stop.worker_placement(vault, state)
        worker = stop.register_worker(directory / stop.WORKER_SOCKET_NAME, repair_key="", placement=placement)
        runtime.pid = worker.pid
        manager.records.accept({**target, "version": "1.0.0"})
        launch = module.WorkerRuntime(
            directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1, environment_file=service_env,
        )
        runtime.prove_transition_environment = launch.prove_transition_environment
        runtime.pin_transition_environment = launch.pin_transition_environment

        result = await manager.upgrade(target)
        assert result["ok"], result
        assert manager.records.active() == {**target, "worker_placement": placement}
        assert manager.records.pending() is None

        service_env.write_text(f"EVERMATTER_STATE_ROOT={foreign}\n")
        runtime.pid = 0
        runtime.events.clear()
        ingress.events.clear()
        if start == "cold-start":
            await manager.start()
            assert manager.phase == "ready"
            assert manager.records.active() == {**target, "worker_placement": stop.worker_placement(vault, foreign)}
            return
        if start == "worker-restart":
            assert "different vault or state directory" in await manager.restart_worker()
        else:
            receipt = directory / module.managed_runtime.LAUNCHER_REFRESH_RECEIPT
            receipt.write_text(json.dumps({"schema_version": 1, "vault_root": str(vault), "state_root": str(state)}))
            receipt.chmod(0o600)
            with pytest.raises(module.StopRepairTargetError, match="different vault or state directory"):
                await manager.start()
        assert manager.phase == "unavailable"
        assert runtime.events == (["stop"] if start == "worker-restart" else [])
        assert ("resume", "new-upstream") not in ingress.events
        assert not foreign.exists()
        assert manager.records.active() == {**target, "worker_placement": placement}

    asyncio.run(scenario())


def test_retained_legacy_standby_proof_belongs_to_the_ready_process(tmp_path, monkeypatch):
    module = _manager()

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.standby_capable = True
        runtime.child = SimpleNamespace(pid=100, returncode=None)
        target = {"python": sys.executable, "version": "0.223.0"}
        expected = "1" * 64
        server = None

        async def close_connection(_reader, writer):
            writer.close()
            await writer.wait_closed()

        async def spawn(*_args, **_kwargs):
            nonlocal server
            runtime.standby = SimpleNamespace(pid=os.getpid(), returncode=None)
            server = await asyncio.start_unix_server(close_connection, path=runtime.standby_socket)

        async def ready(_client, _target):
            return {"cutover": {"cutover_ready": True}}

        monkeypatch.setattr(runtime, "_spawn", spawn)
        monkeypatch.setattr(runtime, "_probe", ready)
        with runtime.pin_transition_environment({module.managed_stop.EXPECTED_PLACEMENT_ENV: expected}):
            try:
                client = await runtime.start_standby(target, timeout=1)
                assert await runtime.retained_standby(target) == (client, None)
                runtime.standby = SimpleNamespace(pid=os.getpid(), returncode=None)
                assert await runtime.retained_standby(target) == (None, "placement unproven")
            finally:
                if runtime.standby_client is not None:
                    await runtime.standby_client.aclose()
                if server is not None:
                    server.close()
                    await server.wait_closed()

    asyncio.run(scenario())


@pytest.mark.skipif(
    not os.environ.get("EVERMATTER_TEST_LEGACY_WORKER_PYTHON"),
    reason="Explicit isolated released-worker integration run",
)
def test_released_legacy_worker_checks_its_own_working_directory_dotenv(tmp_path):
    from evermatter.vault import shipped_schema_target

    python = os.environ["EVERMATTER_TEST_LEGACY_WORKER_PYTHON"]
    vault, other, state = (tmp_path / name for name in ("vault", "other", "state"))
    for root in (vault, other):
        schema = shipped_schema_target(root)
        schema.mkdir(parents=True)
        (schema / "SKILL.md").touch()
    env = {
        "HOME": str(tmp_path), "PATH": os.environ["PATH"],
        "EVERMATTER_VAULT_PATH": str(vault), "EVERMATTER_STATE_ROOT": str(state),
        "EVERMATTER_LOG_DIR": str(tmp_path / "logs"), "EVERMATTER_REST_API_KEY": "synthetic-test-key",
    }
    command = [python, "-I", str(_manager()._LEGACY_WORKER_BOOTSTRAP)]
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, timeout=15, check=True)
    assert json.loads(result.stdout) == [str(vault), str(state)]

    # Release boundary: the released worker reads its own working directory's .env, in its own EXOMEM_ names; the D5 removal review flips it.
    (tmp_path / ".env").write_text(f"EXOMEM_VAULT_PATH={other}\n")
    result = subprocess.run(
        [*command, "worker", "--socket", str(tmp_path / "legacy.sock"), "--host", "127.0.0.1", "--port", "1"],
        cwd=tmp_path, env=env, capture_output=True, timeout=15,
    )
    assert result.returncode != 0
    assert b"legacy worker uses a different vault or state directory" in result.stderr
    assert not state.exists()
    assert not (tmp_path / "legacy.sock").exists()


@pytest.mark.parametrize("placement", ["matching", "foreign", "missing", "legacy-outgoing"])
def test_a_managed_standby_proves_its_placement_before_the_stop(tmp_path, monkeypatch, placement):
    from evermatter import server_runtime

    module = _manager()
    stop = module.managed_stop

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        directory = manager.records.directory
        vault, state = tmp_path / "vault", tmp_path / "state"
        monkeypatch.setattr(server_runtime, "resolve_managed_placement", lambda: (vault, state))
        launch = module.WorkerRuntime(directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1)

        async def prove_environment(_target, _expected):
            return {}

        runtime.prove_transition_environment = prove_environment
        runtime.pin_transition_environment = launch.pin_transition_environment
        if placement != "legacy-outgoing":
            worker = stop.register_worker(
                directory / stop.WORKER_SOCKET_NAME,
                repair_key=stop._lexical_repair_key(vault),
                placement=stop.worker_placement(vault, state),
            )
            runtime.pid = worker.pid
            manager.records.accept({**target, "stop_reservation_protocol": stop.PROTOCOL})
        target["stop_reservation_protocol"] = stop.PROTOCOL
        runtime.standby_pid = os.getpid() + 1
        process_start = stop.process_start
        monkeypatch.setattr(stop, "process_start", lambda pid: (
            1 if pid == runtime.standby_pid else process_start(pid)
        ))
        if placement in {"matching", "foreign", "legacy-outgoing"}:
            with monkeypatch.context() as candidate:
                candidate.setattr(stop.os, "getpid", lambda: runtime.standby_pid)
                standby_vault = tmp_path / "other-vault" if placement == "foreign" else vault
                stop.register_worker(
                    directory / stop.STANDBY_SOCKET_NAME,
                    placement=stop.worker_placement(standby_vault, state),
                )

        result = await manager.upgrade(target)

        if placement in {"matching", "legacy-outgoing"}:
            assert result["ok"] and "promote" in runtime.events
        else:
            assert not result["ok"]
            reason = "different vault or state directory" if placement == "foreign" else "offline upgrade procedure"
            assert reason in result["error"]
            assert runtime.events == ["inspect", "start-standby", "discard-standby"]
            assert "detach" not in ingress.events
            assert ingress.events[-1] == ("resume", None) and manager.phase == "ready"
        assert manager.records.pending() is None and stop.read_intent(directory) is None

    asyncio.run(scenario())


def test_a_declared_migration_runs_with_no_worker_owning_state(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.migration = (True, "descriptors_changed")
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == ["inspect", "start-standby", "stop", "migrate", "promote"]
        assert result["handoff"]["migration"] == {"state": "ran", "reason": "descriptors_changed"}
        assert runtime.promoted is True

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["migration", "upload-cleanup"])
def test_protected_offline_preparation_refuses_state_root_rebound_before_spawn(tmp_path, monkeypatch, capfd, mode):
    from evermatter.vault import shipped_schema_target

    module = _manager()
    stop = module.managed_stop
    vault, state, foreign, logs = (tmp_path / name for name in ("vault", "state", "foreign-state", "logs"))
    schema = shipped_schema_target(vault)
    schema.mkdir(parents=True)
    (schema / "SKILL.md").touch()
    state.mkdir()
    foreign.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(logs))

    class OwnChildrenOnly(module.WorkerRuntime):
        """Prove exit only for children this runtime starts.

        A test worker keeps children that earlier tests started, such as the multiprocessing
        resource tracker, for as long as it lives. They are not this runtime's, and it would
        otherwise refuse to spawn because it cannot prove their exit.
        """

        unrelated = frozenset(module._descendants())

        def _standby_session(self):
            return super()._standby_session() | self.unrelated

    async def scenario():
        directory = module.private_directory(tmp_path / "managed")
        runtime = OwnChildrenOnly(directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1)
        target = {"python": sys.executable, "stop_reservation_protocol": stop.PROTOCOL}
        environment = await runtime.prove_transition_environment(target, stop.worker_placement(vault, state))
        state.rmdir()
        state.symlink_to(foreign, target_is_directory=True)

        operation = runtime.migrate if mode == "migration" else runtime.cleanup_cancellations
        failure = "offline target preparation failed" if mode == "migration" else "cleanup remains incomplete"
        try:
            with runtime.pin_transition_environment(environment), pytest.raises(RuntimeError, match=failure):
                await operation(target, timeout=15)
        finally:
            await runtime.stop(timeout=5)

    asyncio.run(scenario())
    assert "could not prove the managed vault and state directory before offline migration" in capfd.readouterr().err
    assert not logs.exists()
    assert list(foreign.iterdir()) == []


@pytest.mark.parametrize(
    ("failure", "reason", "standby"),
    [
        ("budget", "warm budget expired", "discarded"),
        ("spawn", "candidate could not warm", "discarded"),
        ("cleanup", "warm budget expired", "discard_failed"),
    ],
)
def test_a_rejected_standby_leaves_the_old_worker_serving(tmp_path, failure, reason, standby):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        serving = runtime.pid
        active = manager.status()["active"]
        runtime.standby_failure = failure
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.pid == serving
        assert runtime.events == ["inspect", "start-standby", "discard-standby"]
        assert ingress.events == []
        assert manager.phase == "ready"
        assert manager.status()["active"] == active
        assert manager.records.pending() is None
        assert result["handoff"]["standby"] == standby
        assert result["handoff"]["waiting"] == "graph_snapshot"
        assert result["handoff"]["reason"] == reason

    asyncio.run(scenario())


def test_a_target_that_cannot_stand_by_reports_the_one_worker_sequence(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.standby_capable = False
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert runtime.events == ["inspect", "stop", "start"]
        assert result["handoff"]["standby"] == "unsupported"

    asyncio.run(scenario())


_HOLDER = {"call": "POST /mcp search", "age_s": 30.0}


def test_a_held_drain_keeps_the_standby_and_a_later_attempt_promotes_it(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        ingress.drained = [False, True]
        ingress.holding = [_HOLDER]
        result = await manager.upgrade(target)
        assert result["ok"] is True
        # One warm serves both attempts: no second spawn and no discard.
        assert runtime.events == ["inspect", "start-standby", "stop", "promote"]
        assert ingress.events == [
            "pause", "drain", ("resume", None),
            "pause", "drain", "detach", ("resume", "new-upstream"),
        ]
        assert result["handoff"]["drain"] == {"attempts": 2, "holders": [_HOLDER]}

    asyncio.run(scenario())


def test_a_drain_held_through_every_attempt_discards_the_standby_and_keeps_serving(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        ingress.drained = False
        ingress.holding = [_HOLDER]
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.events == ["inspect", "start-standby", "discard-standby"]
        assert ingress.events == ["pause", "drain", ("resume", None)] * 3
        assert result["handoff"]["drain"] == {"attempts": 3, "holders": [_HOLDER]}
        assert result["handoff"]["standby"] == "discarded"
        assert manager.phase == "ready"
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_a_long_request_holds_off_the_pause_until_the_patience_window_ends(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(
            tmp_path, standby_warm_timeout=0.3
        )
        ingress.oldest = 60.0
        ingress.holding = [_HOLDER]
        result = await manager.upgrade(target)
        assert result["ok"] is False
        # Never paused: the queued calls would only have waited behind it.
        assert ingress.events == []
        assert runtime.events == ["inspect", "start-standby", "discard-standby"]
        assert result["handoff"]["drain"] == {"attempts": 0, "holders": [_HOLDER]}
        assert manager.phase == "ready"

    asyncio.run(scenario())


def test_a_standby_that_exits_between_drain_attempts_leaves_the_old_worker_serving(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        ingress.drained = [False, True]
        resume = ingress.resume

        def exits_while_resumed(client=None):
            runtime.standby_state = "exited"
            resume(client)

        ingress.resume = exits_while_resumed
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert "stop" not in runtime.events
        assert ingress.events == ["pause", "drain", ("resume", None)]
        assert result["handoff"]["standby"] == "discarded"
        assert result["handoff"]["reason"] == "exited before the drain finished"
        assert manager.phase == "ready"

    asyncio.run(scenario())


def test_a_standby_that_exits_while_a_long_request_holds_off_the_first_pause_leaves_the_old_worker_serving(
    tmp_path,
):
    """The wait for a long request comes after the warm proved the standby ready, so the standby can exit in
    it. Fails when the supervisor then drains and stops the serving worker for a promotion that cannot happen,
    which leaves the service down until an operator resumes."""

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        ingress.oldest = 60.0

        async def the_standby_exits_then_the_request_ends():
            while runtime.standby_state != "warm":
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.15)  # the supervisor is in its wait for the long request
            runtime.standby_state = "exited"
            ingress.oldest = None

        exits = asyncio.create_task(the_standby_exits_then_the_request_ends())
        result = await manager.upgrade(target)
        await exits
        assert result["ok"] is False and "the standby exited" in result["error"]
        assert "stop" not in runtime.events and "promote" not in runtime.events
        assert ingress.events[-1:] in ([], [("resume", None)]), "admission is open again"
        assert result["handoff"]["reason"] == "exited before the drain finished"
        assert manager.phase == "ready" and manager.records.pending() is None

    asyncio.run(scenario())


def test_a_standby_that_exits_during_the_drain_leaves_the_old_worker_serving(tmp_path):
    """The drain can take its whole budget, and its end is the last point before the stop. Fails when a standby
    that exits in that time is only noticed at promotion, after the serving worker stopped."""

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        drain = ingress.drain

        async def exits_while_draining(timeout):
            runtime.standby_state = "exited"
            return await drain(timeout)

        ingress.drain = exits_while_draining
        result = await manager.upgrade(target)
        assert result["ok"] is False and "the standby exited" in result["error"]
        assert "stop" not in runtime.events and "promote" not in runtime.events
        assert ingress.events == ["pause", "drain", ("resume", None)]
        assert manager.phase == "ready" and manager.records.pending() is None

    asyncio.run(scenario())


def test_calls_queued_behind_a_failed_drain_reach_the_serving_worker_once(tmp_path):
    import httpx

    from evermatter.service_ingress import ServiceIngress

    async def scenario():
        manager, _, runtime, target = _standby_supervisor(
            tmp_path, drain_timeout=0.3, drain_start_age=0.2
        )
        ingress = ServiceIngress()
        manager.ingress = ingress
        paused = asyncio.Event()
        pause = ingress.pause

        def observed_pause():
            pause()
            paused.set()

        ingress.pause = observed_pause
        slow_entered, release = asyncio.Event(), asyncio.Event()
        quick_calls = 0

        async def worker(request):
            nonlocal quick_calls
            if request.url.path == "/slow":
                slow_entered.set()
                await release.wait()
                return httpx.Response(200, json={"worker": "old", "call": "slow"})
            quick_calls += 1
            return httpx.Response(200, json={"worker": "old", "call": "quick"})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(worker), base_url="http://worker"
        ) as upstream, httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ingress), base_url="http://service"
        ) as client:
            ingress.resume(upstream)
            slow = asyncio.create_task(client.get("/slow"))
            await asyncio.wait_for(slow_entered.wait(), 1)
            upgrade = asyncio.create_task(manager.upgrade(target))
            await asyncio.wait_for(paused.wait(), 1)
            queued = asyncio.create_task(client.get("/quick"))
            async with asyncio.timeout(1):
                while ingress.stats["queued"] != 1:
                    await asyncio.sleep(0.01)
            assert quick_calls == 0
            quick = await asyncio.wait_for(queued, 2)
            # Answered by the serving worker once the attempt failed, not refused.
            assert quick.json() == {"worker": "old", "call": "quick"}
            assert not upgrade.done()
            release.set()
            assert (await asyncio.wait_for(slow, 1)).json()["call"] == "slow"
            result = await asyncio.wait_for(upgrade, 2)
        assert result["ok"] is True
        assert quick_calls == 1
        assert runtime.events == ["inspect", "start-standby", "stop", "promote"]
        drain = result["handoff"]["drain"]
        assert drain["attempts"] == 2
        assert [holder["call"] for holder in drain["holders"]] == ["GET /slow"]
        await ingress.aclose()

    asyncio.run(scenario())


def test_upgrade_keeps_a_ready_standby_while_a_slow_worker_stops(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)

        async def stop(timeout, kill_after=None):
            runtime.events.append("stop")
            # Model the old worker finishing a native load after the restart allowance.
            if runtime.pid and timeout < 18:
                raise TimeoutError("old worker still owns its state")
            runtime.pid = 0

        runtime.stop = stop
        result = await manager.upgrade(target)

        assert result["ok"], result
        assert manager.phase == "ready" and runtime.pid == 200
        assert ingress.events[-1] == ("resume", "new-upstream")
        assert "discard-standby" not in runtime.events

    asyncio.run(scenario())


def test_an_owned_forward_over_the_stop_allowance_blocks_migration_and_promotion(tmp_path):
    """A live callback must retain recovery state instead of allowing a replacement to own its state."""
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.migration = (True, "descriptors_changed")
        release = threading.Event()
        worker = threading.Thread(target=lambda: release.wait(5), daemon=True)
        worker.start()

        async def stop(timeout, kill_after=None):
            runtime.events.append("stop")
            await asyncio.wait_for(asyncio.to_thread(worker.join), min(timeout, 0.02))
            runtime.pid = 0

        runtime.stop = stop
        try:
            result = await manager.upgrade(target)
            assert not result["ok"]
            assert worker.is_alive()
            assert "migrate" not in runtime.events
            assert "promote" not in runtime.events
            assert manager.phase == "recovery-required"
            assert manager.records.pending()["worker_pid"] == runtime.pid == 100
            assert manager.records.active() is None
            assert ingress.events[-1] == "unavailable"
            # The standby never owned state, so it waits for the resume, and
            # the status names the step to fix before resuming.
            assert result["handoff"]["standby"] == "retained"
            assert "discard-standby" not in runtime.events
            for record in (result["handoff"], manager.status()["pending"]):
                assert record["failed_step"] == "stopping"
                assert record["error_kind"] == "TimeoutError"
            release.set()
            await asyncio.to_thread(worker.join)
            resumed = await manager.upgrade(None, resume=True)
            assert resumed["ok"]
            assert runtime.pid == 200
            # The resume repeats the stop proof and the migrator, then promotes
            # the same standby: no second warm and no cold start.
            assert runtime.events.count("start-standby") == 1
            assert "start" not in runtime.events
            assert runtime.events[-3:] == ["stop", "migrate", "promote"]
            assert runtime.promoted is True
            assert resumed["handoff"]["standby"] == "promoted_retained"
            assert manager.records.pending() is None
        finally:
            release.set()
            await asyncio.to_thread(worker.join)

    asyncio.run(scenario())


@pytest.mark.parametrize("descendant_exit_proven", [True, False])
def test_a_failed_promotion_records_whether_all_owned_processes_stopped(tmp_path, descendant_exit_proven):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.standby_failure = "promote"
        real_stop = runtime.stop

        async def stop(**kwargs):
            await real_stop(**kwargs)
            if runtime.events.count("stop") > 1 and not descendant_exit_proven:
                raise RuntimeError("the worker exited but its descendant remains")

        runtime.stop = stop
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert "discard-standby" in runtime.events
        assert runtime.events[-1] == "stop"
        pending = manager.records.pending()
        assert pending["phase"] == "failed"
        assert pending["owned_exit_proven"] is descendant_exit_proven
        assert ingress.events[-1] == "unavailable"

    asyncio.run(scenario())


@pytest.mark.parametrize("resume", [False, True])
def test_worker_upgrade_waits_for_bound_launcher_recovery(tmp_path, resume):
    from evermatter import managed_runtime, managed_stop

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        recovery = manager.records.directory / managed_runtime.LAUNCHER_REFRESH_RECEIPT
        managed_stop.write_record(recovery, {"phase": "installed"})

        result = await manager.upgrade(target, resume=resume)

        assert not result["ok"] and "finish the launcher refresh" in result["error"]
        assert ingress.events == [] and runtime.events == []
        assert recovery.is_file()

    asyncio.run(scenario())


def test_a_resume_without_a_durable_receipt_does_not_start_a_worker(tmp_path, monkeypatch):
    async def scenario():
        manager, _, runtime, target = _standby_supervisor(tmp_path)
        runtime.standby_failure = "promote"
        assert not (await manager.upgrade(target))["ok"]
        receipt = manager.records.pending()
        assert receipt["owned_exit_proven"]
        runtime.standby_failure = None
        runtime.events.clear()

        def no_space(*args, **fields):
            raise OSError("the transition directory cannot accept a record")

        monkeypatch.setattr(manager.records, "phase", no_space)
        resumed = await manager.upgrade(None, resume=True)

        assert not resumed["ok"]
        assert manager.phase == "recovery-required"
        assert manager.records.pending() == receipt
        assert all(event == "inspect" for event in runtime.events)

    asyncio.run(scenario())


@pytest.mark.parametrize("failed_step", ["migrating", "collections-rerun"])
def test_a_resume_after_a_state_migration_re_proves_the_retained_standby(tmp_path, failed_step):
    """The retained standby warmed against the state before the migration.

    Promoting it with the cheap checkpoint comparison would serve a snapshot
    that the migration changed, even when the resume itself has no state
    migration left to run because the first attempt finished it.
    """
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.migration = (True, "descriptors_changed")

        def declared(requested):
            runtime.collections_migration = {"state": "requested"}
            return runtime.migration

        async def rerun(requested):
            runtime.events.append("rerun")
            if runtime.failure == "rerun":
                raise RuntimeError("the collections store is still held")

        runtime.migration_required = declared
        runtime.rerun_pending_collections = rerun
        runtime.failure = "migrate" if failed_step == "migrating" else "rerun"
        result = await manager.upgrade(target)
        assert not result["ok"]
        assert result["handoff"]["standby"] == "retained"
        assert manager.status()["pending"]["failed_step"] == failed_step

        runtime.failure = None
        if failed_step == "collections-rerun":
            # The first attempt's migrator finished the state migration.
            runtime.migration = (False, "declared_none")
        resumed = await manager.upgrade(None, resume=True)
        assert resumed["ok"], resumed
        assert runtime.events.count("start-standby") == 1
        assert "start" not in runtime.events
        assert runtime.promoted is True
        assert resumed["handoff"]["standby"] == "promoted_retained"

    asyncio.run(scenario())


def test_a_resume_whose_retained_standby_died_starts_the_target_cold_and_says_why(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.migration = (True, "descriptors_changed")
        runtime.failure = "migrate"
        result = await manager.upgrade(target)
        assert result["handoff"]["standby"] == "retained"
        # The candidate exits on its own while the transition waits for the operator.
        runtime.standby_state = "exited"
        runtime.failure = None
        resumed = await manager.upgrade(None, resume=True)
        assert resumed["ok"], resumed
        assert "promote" not in runtime.events
        assert runtime.events[-1] == "start" and runtime.pid == 200
        assert resumed["handoff"]["standby"] == "cold:exited"

    asyncio.run(scenario())


def test_a_supervisor_shutdown_stops_a_retained_standby(tmp_path):
    """The retained standby is the supervisor's child; nothing else would stop it."""
    module = _manager()

    class _ClosingIngress(_Ingress):
        async def aclose(self):
            self.events.append("aclose")

    async def scenario():
        ingress, runtime = _ClosingIngress(), _StandbyRuntime()
        target = {"python": sys.executable, "version": "1.2.3"}
        manager = module.Supervisor(
            module.private_directory(tmp_path / "managed"),
            initial_target=target,
            ingress=ingress,
            runtime=runtime,
            identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        )
        runtime.migration = (True, "descriptors_changed")
        runtime.failure = "migrate"
        result = await manager.upgrade(target)
        assert result["handoff"]["standby"] == "retained" and runtime.standby_alive
        serving = asyncio.create_task(module.serve(manager, host="127.0.0.1", port=0))
        async with asyncio.timeout(10):
            while not ingress.events.count("unavailable") >= 2:
                await asyncio.sleep(0.02)
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        assert not runtime.standby_alive
        assert "discard-standby" in runtime.events

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("returncode", "ready", "promotable", "reason"),
    [
        (None, {"cutover": {"cutover_ready": True}}, True, None),
        (-9, {"cutover": {"cutover_ready": True}}, False, "exited"),
        (None, {"cutover": {"cutover_ready": False}}, False, "not cutover-ready"),
    ],
)
def test_a_retained_standby_is_offered_only_while_it_runs_and_stays_cutover_ready(
    tmp_path, returncode, ready, promotable, reason
):
    module = _manager()

    class _RetainedClient(_PromotingClient):
        async def get(self, path):
            if path == "/health":
                return _FakeResponse(200, {"version": "1.2.3"})
            return _FakeResponse(200, ready)

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        assert await runtime.retained_standby({"version": "1.2.3"}) == (None, None)
        runtime.standby = _FakeChild()
        runtime.standby.returncode = returncode
        runtime.standby_client = _RetainedClient()
        client, why = await runtime.retained_standby({"version": "1.2.3"})
        assert (client is runtime.standby_client) is promotable
        assert why == reason

    asyncio.run(scenario())


def test_the_standby_warm_budget_is_a_parameter_with_an_environment_override(monkeypatch):
    module = _manager()
    monkeypatch.delenv(module.STANDBY_WARM_ENV, raising=False)
    assert module.standby_warm_budget() == module.DEFAULT_STANDBY_WARM_SECONDS
    assert module.DEFAULT_STANDBY_WARM_SECONDS >= 120
    monkeypatch.setenv(module.STANDBY_WARM_ENV, "12.5")
    assert module.standby_warm_budget() == 12.5
    monkeypatch.setenv(module.STANDBY_WARM_ENV, "not-a-number")
    assert module.standby_warm_budget() == module.DEFAULT_STANDBY_WARM_SECONDS


def test_the_supervisor_takes_the_warm_budget_as_a_parameter(tmp_path):
    manager, _, _, _ = _standby_supervisor(tmp_path, standby_warm_timeout=7.0)
    assert manager.standby_warm_timeout == 7.0


def test_a_child_reads_the_current_service_environment_file(tmp_path, monkeypatch):
    module = _manager()
    env_file = tmp_path / "service.env"
    env_file.write_text(
        '# managed service environment\n'
        'EVERMATTER_PRELOAD_MODELS=1\n'
        'EVERMATTER_VAULT_PATH="/srv/vault"\n'
        'malformed line without equals\n'
        '9INVALID=x\n'
    )
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_file=env_file
    )
    monkeypatch.setenv("EVERMATTER_PRELOAD_MODELS", "0")
    monkeypatch.setenv("EVERMATTER_UNTOUCHED", "keep")
    environment = runtime._child_environment()
    assert environment["EVERMATTER_PRELOAD_MODELS"] == "1"
    assert environment["EVERMATTER_VAULT_PATH"] == "/srv/vault"
    assert environment["EVERMATTER_UNTOUCHED"] == "keep"
    assert "9INVALID" not in environment
    # The supervisor's own environment is never mutated by reading the file.
    assert os.environ["EVERMATTER_PRELOAD_MODELS"] == "0"


def test_an_owned_worker_sees_no_cuda_device_and_the_media_child_gets_the_deployments_list(tmp_path, monkeypatch):
    from evermatter import asr_runtime

    module = _manager()
    env_file = tmp_path / "service.env"
    env_file.write_text("CUDA_VISIBLE_DEVICES=1\n")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_file=env_file
    )

    worker_environment = runtime._owned_child_environment({"EVERMATTER_TEST_OVERLAY": "1"})

    assert worker_environment["CUDA_VISIBLE_DEVICES"] == ""
    assert worker_environment["EVERMATTER_TEST_OVERLAY"] == "1"
    assert asr_runtime.cuda_runtime_child_env(worker_environment)["CUDA_VISIBLE_DEVICES"] == "1"


def test_a_missing_service_environment_file_leaves_the_child_inheriting(tmp_path):
    module = _manager()
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock",
        host="127.0.0.1",
        port=1,
        environment_file=tmp_path / "absent.env",
    )
    assert runtime._child_environment() is None


def test_systemd_identity_reports_the_units_environment_file(tmp_path, monkeypatch):
    module = _manager()
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/user.slice/sample.service\n")
    (proc / "sys/kernel/random").mkdir(parents=True)
    (proc / "sys/kernel/random/boot_id").write_text("test-boot")
    cgroup = tmp_path / "cgroup/user.slice/sample.service"
    cgroup.mkdir(parents=True)
    (cgroup / "cgroup.procs").write_text(f"{os.getpid()}\n")
    monkeypatch.setenv("INVOCATION_ID", "a" * 32)
    properties = {
        "MainPID": str(os.getpid()),
        "ControlGroup": "/user.slice/sample.service",
        "InvocationID": "a" * 32,
        "KillMode": "control-group",
        "SendSIGKILL": "yes",
        "TimeoutStopUSec": "30s",
    }
    identity = module.verify_systemd_identity(
        "sample.service",
        properties=properties,
        environment_files=[(tmp_path / "service.env", False)],
        proc_root=proc,
        cgroup_root=tmp_path / "cgroup",
    )
    assert identity["environment_files"] == [str(tmp_path / "service.env")]
    assert identity["environment_file"] == str(tmp_path / "service.env")


def test_an_upgrade_is_acknowledged_immediately_and_polled_to_its_outcome(tmp_path):
    """A minutes-long standby warm must not be held on the control connection.

    The operator client read-timeout is seconds; the supervisor's warm budget is
    minutes. Awaiting the transition on that connection turned any slow warm into
    a false failure while promotion proceeded regardless.
    """
    import threading

    from evermatter import service_upgrade

    module = _manager()

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        warming = asyncio.Event()

        async def slow_standby(candidate, timeout):
            runtime.events.append("start-standby")
            warming.set()
            await asyncio.sleep(0.6)
            runtime.standby_state = "warm"  # the standby runs, as the runtime's own start records
            return "standby-upstream"

        runtime.start_standby = slow_standby
        directory = tmp_path / "managed"
        async with await module.control_server(directory / "control.sock", manager):
            request = {"command": "upgrade", "target": target}
            accepted = await asyncio.to_thread(service_upgrade.control, directory, request)
            # Acknowledged, not awaited: the warm has not even finished.
            assert accepted["accepted"] is True
            assert isinstance(accepted["transition"], str)
            assert manager.records.active() is None
            await asyncio.wait_for(warming.wait(), 2)

            done = threading.Event()
            outcome: dict = {}

            def poll():
                try:
                    outcome["result"] = service_upgrade._wait_for_target(
                        directory, target, accepted, budget=20, interval=0.05
                    )
                except Exception as error:  # noqa: BLE001 - surfaced by the assertion
                    outcome["error"] = error
                finally:
                    done.set()

            worker = threading.Thread(target=poll, daemon=True)
            worker.start()
            await asyncio.wait_for(asyncio.to_thread(done.wait), 20)
            assert "error" not in outcome, outcome["error"]
            result = outcome["result"]
            assert result["phase"] == "ready"
            assert result["active"] == target
            assert result["last_transition"]["transition"] == accepted["transition"]
            assert result["last_transition"]["handoff"]["standby"] == "ready"

    asyncio.run(scenario())


def test_a_failed_transition_is_reported_to_the_polling_client(tmp_path):
    import threading

    from evermatter import service_upgrade

    module = _manager()

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.failure = "start"
        runtime.standby_capable = False
        directory = tmp_path / "managed"
        async with await module.control_server(directory / "control.sock", manager):
            accepted = await asyncio.to_thread(
                service_upgrade.control, directory, {"command": "upgrade", "target": target}
            )
            assert accepted["accepted"] is True
            done = threading.Event()
            outcome: dict = {}

            def poll():
                try:
                    service_upgrade._wait_for_target(
                        directory, target, accepted, budget=20, interval=0.05
                    )
                except Exception as error:  # noqa: BLE001 - the assertion is the error
                    outcome["error"] = error
                finally:
                    done.set()

            worker = threading.Thread(target=poll, daemon=True)
            worker.start()
            await asyncio.wait_for(asyncio.to_thread(done.wait), 20)
            assert "error" in outcome
            assert "resume" in str(outcome["error"])

    asyncio.run(scenario())


def test_a_unit_with_two_environment_files_overlays_both_in_order(tmp_path, monkeypatch):
    module = _manager()
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text("EVERMATTER_FIRST=1\nEVERMATTER_SHARED=from-first\n")
    second.write_text("EVERMATTER_SHARED=from-second\n")
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock",
        host="127.0.0.1",
        port=1,
        environment_files=[first, second],
    )
    environment = runtime._child_environment()
    assert environment["EVERMATTER_FIRST"] == "1"
    # Later files win, as systemd applies them.
    assert environment["EVERMATTER_SHARED"] == "from-second"
    assert runtime.environment_warnings == []


def test_a_service_environment_files_evermatter_name_beats_an_inherited_exomem_value(
    tmp_path, monkeypatch
):
    """The file overrides the supervisor's inherited environment; that holds under
    either prefix, and a later file's alias beats an earlier file's explicit name."""
    module = _manager()
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text("EXOMEM_SHARED=from-first\n")
    second.write_text("EVERMATTER_SHARED=from-second\nEVERMATTER_INHERITED=from-file\n")
    monkeypatch.setenv("EXOMEM_INHERITED", "from-supervisor")
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock",
        host="127.0.0.1",
        port=1,
        environment_files=[first, second],
    )

    environment = runtime._child_environment()

    assert environment["EVERMATTER_INHERITED"] == "from-file"
    assert environment["EVERMATTER_SHARED"] == "from-second"


def test_a_service_environment_file_that_places_the_vault_elsewhere_than_its_supervisor_is_refused(
    tmp_path, monkeypatch
):
    """The failure: the supervisor serves one vault while its worker, reading the file's alias name,
    serves another, and nothing refuses."""
    from evermatter import env_compat

    module = _manager()
    service_env = tmp_path / "service.env"
    service_env.write_text("EXOMEM_VAULT_PATH=/vault-in-the-file\n")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", "/vault-of-the-supervisor")
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_files=[service_env]
    )

    with pytest.raises(env_compat.SettingsConflict) as refused:
        runtime._child_environment()

    assert "EVERMATTER_VAULT_PATH" in str(refused.value)
    assert "EXOMEM_VAULT_PATH" in str(refused.value)
    assert "vault-in-the-file" not in str(refused.value)
    assert "vault-of-the-supervisor" not in str(refused.value)


@pytest.mark.parametrize("spelling", ["EVERMATTER_STATE_ROOT", "EXOMEM_STATE_ROOT"])
def test_an_edit_of_the_state_root_in_a_service_file_takes_effect_under_either_spelling(
    tmp_path, monkeypatch, spelling
):
    """The failure: the supervisor's own environment, renamed at start, holds only the `EVERMATTER_` name, so a
    file edit under the product-prefix spelling is refused as a conflict while the same edit under the
    other spelling takes effect."""
    from evermatter import env_compat

    module = _manager()
    service_env = tmp_path / "service.env"
    service_env.write_text(f"{spelling}=/root-edited\n")
    # What the process inherited, and what it holds after the rename at import.
    monkeypatch.setattr(env_compat, "_inherited", {spelling: "/root-at-start"})
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", "/root-at-start")
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_files=[service_env]
    )

    environment = runtime._child_environment()

    assert environment is not None
    assert environment["EVERMATTER_STATE_ROOT"] == "/root-edited"
    assert "EXOMEM_STATE_ROOT" not in environment


def test_two_service_environment_files_that_place_the_state_root_under_two_names_are_refused(
    tmp_path, monkeypatch
):
    from evermatter import env_compat

    module = _manager()
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text("EXOMEM_STATE_ROOT=/root-a\n")
    second.write_text("EVERMATTER_STATE_ROOT=/root-b\n")
    monkeypatch.delenv("EVERMATTER_STATE_ROOT", raising=False)
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_files=[first, second]
    )

    with pytest.raises(env_compat.SettingsConflict, match="EVERMATTER_STATE_ROOT"):
        runtime._child_environment()


def _operator_runtime(module, tmp_path: Path, operator_env: str):
    service_env = tmp_path / "service.env"
    service_env.write_text("EVERMATTER_PRELOAD_MODELS=0\n")
    operator = tmp_path / module.OPERATOR_ENV_FILE
    operator.write_text(operator_env)
    operator.chmod(0o600)
    return module.WorkerRuntime(
        tmp_path / "worker.sock", host="127.0.0.1", port=1, environment_files=[service_env]
    )


def test_the_operator_credential_file_may_name_the_credential_with_the_evermatter_prefix(tmp_path):
    module = _manager()
    name = module.OPERATOR_TOKEN_ENV.replace("EVERMATTER_", "EXOMEM_", 1)
    runtime = _operator_runtime(module, tmp_path, f"{name}=synthetic-operator\n")

    assert runtime._operator_credential() == ("synthetic-operator", None)


def test_the_operator_credential_file_naming_two_different_credentials_gives_none(tmp_path):
    module = _manager()
    name = module.OPERATOR_TOKEN_ENV.replace("EVERMATTER_", "EXOMEM_", 1)
    runtime = _operator_runtime(
        module, tmp_path, f"{module.OPERATOR_TOKEN_ENV}=first-secret\n{name}=second-secret\n"
    )

    token, problem = runtime._operator_credential()

    assert token is None
    assert problem is not None and "first-secret" not in problem and "second-secret" not in problem


def test_an_unreadable_environment_file_is_surfaced_not_only_logged(tmp_path):
    module = _manager()
    present = tmp_path / "a.env"
    present.write_text("EVERMATTER_FIRST=1\n")
    runtime = module.WorkerRuntime(
        tmp_path / "worker.sock",
        host="127.0.0.1",
        port=1,
        environment_files=[present, tmp_path / "absent.env"],
    )
    environment = runtime._child_environment()
    assert environment["EVERMATTER_FIRST"] == "1"
    assert runtime.environment_warnings == ["unreadable: absent.env"]


def test_child_environment_reports_a_fifo_without_waiting_for_a_writer(tmp_path):
    fifo = tmp_path / "service.env"
    os.mkfifo(fifo)
    code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from evermatter.service_manager import WorkerRuntime\n"
        "path = Path(sys.argv[1])\n"
        "runtime = WorkerRuntime(path.with_name('worker.sock'), host='127.0.0.1', port=1, environment_file=path)\n"
        "print(json.dumps([runtime._child_environment(), runtime.environment_warnings]))\n"
    )
    outcome = subprocess.run([sys.executable, "-I", "-c", code, str(fifo)], capture_output=True, timeout=10, check=True)
    assert json.loads(outcome.stdout) == [None, ["unreadable: service.env"]]


def test_systemd_identity_reports_every_environment_file(tmp_path):
    module = _manager()
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/user.slice/sample.service\n")
    (proc / "sys/kernel/random").mkdir(parents=True)
    (proc / "sys/kernel/random/boot_id").write_text("test-boot")
    cgroup = tmp_path / "cgroup/user.slice/sample.service"
    cgroup.mkdir(parents=True)
    (cgroup / "cgroup.procs").write_text(f"{os.getpid()}\n")
    os.environ["INVOCATION_ID"] = "a" * 32
    properties = module.show_properties(
        f"MainPID={os.getpid()}\n"
        "ControlGroup=/user.slice/sample.service\n"
        f"InvocationID={'a' * 32}\n"
        "KillMode=control-group\n"
        "SendSIGKILL=yes\n"
        "TimeoutStopUSec=30s\n"
    )
    identity = module.verify_systemd_identity(
        "sample.service",
        properties=properties,
        environment_files=[(tmp_path / "one.env", False), (tmp_path / "site config.env", True)],
        proc_root=proc,
        cgroup_root=tmp_path / "cgroup",
    )
    assert identity["environment_files"] == [
        str(tmp_path / "one.env"),
        str(tmp_path / "site config.env"),
    ]
    assert identity["environment_file"] == str(tmp_path / "one.env")


def test_a_client_that_disconnects_after_the_acknowledgement_does_not_stop_the_transition(
    tmp_path,
):
    """The transition outlives its control connection.

    Acknowledging rather than awaiting only helps if the work survives the
    client going away, and the recorded outcome has to be there for whoever
    polls next.
    """
    from evermatter import service_upgrade

    module = _manager()

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        released = asyncio.Event()

        async def slow_standby(candidate, timeout):
            runtime.events.append("start-standby")
            await released.wait()
            runtime.standby_state = "warm"  # the standby runs, as the runtime's own start records
            return "standby-upstream"

        runtime.start_standby = slow_standby
        directory = tmp_path / "managed"
        async with await module.control_server(directory / "control.sock", manager):
            reader, writer = await asyncio.open_unix_connection(
                str(directory / "control.sock")
            )
            request = {"command": "upgrade", "target": target}
            writer.write(json.dumps(request).encode() + b"\n")
            await writer.drain()
            accepted = json.loads(await asyncio.wait_for(reader.readline(), 5))
            assert accepted["accepted"] is True
            # The operator's terminal goes away mid-transition.
            writer.close()
            await writer.wait_closed()

            released.set()
            async with asyncio.timeout(10):
                while True:
                    status = await asyncio.to_thread(
                        service_upgrade.control, directory, {"command": "status"}
                    )
                    recorded = status.get("last_transition")
                    if isinstance(recorded, dict):
                        break
                    await asyncio.sleep(0.02)
            assert recorded["transition"] == accepted["transition"]
            assert recorded["ok"] is True
            assert recorded["handoff"]["standby"] == "ready"
            assert manager.records.active() == target

    asyncio.run(scenario())


def test_environment_warnings_reach_a_discarded_handoff_record(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.standby_failure = "budget"
        runtime.environment_warnings = ["unreadable: service.env"]
        result = await manager.upgrade(target)
        assert result["ok"] is False
        # A rejected candidate must report its environment warning as well.
        assert result["handoff"]["standby"] == "discarded"
        assert result["handoff"]["environment"] == ["unreadable: service.env"]

    asyncio.run(scenario())


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _PromotingClient:
    """A standby whose promotion call takes as long as a real source proof."""

    def __init__(self, delay=0.0):
        self.delay = delay
        self.posted = []

    async def post(self, path, json=None):
        self.posted.append((path, json))
        await asyncio.sleep(self.delay)
        return _FakeResponse(
            200, {"ok": True, "snapshot": "current", "revalidated": True, "reproved": False}
        )

    async def get(self, path):
        if path == "/health":
            return _FakeResponse(200, {"version": "1.2.3"})
        return _FakeResponse(200, {"status": "ready"})

    async def aclose(self):
        pass


class _FakeChild:
    pid = 4242
    returncode = None


def test_a_migrated_promotion_gets_the_cutover_budget_not_a_ten_second_cap(
    tmp_path, monkeypatch
):
    """The migrated promotion POST runs a whole-vault source proof server-side.

    That proof costs about 3 s at 2,000 notes and grows with the corpus, so a
    fixed ten-second cap times out the request while the promotion it asked for
    is still running, and discards a standby that was about to succeed.
    """
    module = _manager()
    granted: list[float] = []
    real_timeout = asyncio.timeout

    def recording_timeout(delay):
        granted.append(delay)
        return real_timeout(delay)

    monkeypatch.setattr(module.asyncio, "timeout", recording_timeout)
    monkeypatch.setattr(module, "_descendants", lambda **kwargs: {})

    async def scenario(migrated):
        granted.clear()
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.standby = _FakeChild()
        standby_client = _PromotingClient(delay=0.05)
        runtime.standby_client = standby_client
        client, record = await runtime.promote_standby(migrated=migrated, timeout=120)
        assert record["snapshot"] == "current"
        # The promoted tree becomes the serving one.
        assert runtime.child is not None and runtime.standby is None
        assert client is not None
        # The standby bounds its re-proof by a share of the budget it is sent,
        # so that budget must be the one the request actually gets.
        assert standby_client.posted[0][1]["request_seconds"] == granted[0]
        return granted[0]

    migrated_budget = asyncio.run(scenario(True))
    assert migrated_budget > module.PROMOTE_REQUEST_SECONDS, (
        f"a migrated promotion was capped at {migrated_budget}s; the re-proof needs "
        "the whole budget the call is handed, which in production is the cold-start "
        "budget"
    )

    plain_budget = asyncio.run(scenario(False))
    # Without a migration the call acquires ownership and re-proves at most a
    # bounded share, so it keeps the cap that surfaces a stuck candidate.
    assert plain_budget <= module.PROMOTE_REQUEST_SECONDS


class _NeverReadyClient(_PromotingClient):
    """Promotion is accepted; readiness never arrives inside the budget."""

    async def get(self, path):
        if path == "/health":
            return _FakeResponse(200, {"version": "1.2.3"})
        return _FakeResponse(503, {"status": "not_ready"})


@pytest.mark.parametrize(
    "failure", ["timeout", "exit", "cancel", "post_timeout", "post_cancel", "invalid_response"]
)
def test_a_replacement_remains_owned_when_promotion_or_readiness_fails(
    tmp_path, monkeypatch, failure
):
    """An interrupted promotion can leave the replacement owning state and children.

    Recovery must track that tree even when no promotion receipt arrives.
    Otherwise cleanup treats the new owner as a childless spare candidate.
    """
    module = _manager()
    monkeypatch.setattr(module, "_descendants", lambda **kwargs: {})

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.standby = _FakeChild()
        runtime.standby_client = _NeverReadyClient()
        if failure == "exit":
            runtime.standby.returncode = 1
        elif failure == "cancel":
            async def cancelled_readiness(path):
                raise asyncio.CancelledError

            runtime.standby_client.get = cancelled_readiness
        elif failure.startswith("post_"):
            async def interrupted_post(path, json=None):
                if failure == "post_cancel":
                    raise asyncio.CancelledError
                raise TimeoutError

            runtime.standby_client.post = interrupted_post
        elif failure == "invalid_response":
            async def invalid_response(path, json=None):
                response = _FakeResponse(200, None)

                def invalid_json():
                    raise ValueError("invalid promotion response")

                response.json = invalid_json
                return response

            runtime.standby_client.post = invalid_response
        original_socket = runtime.socket_path
        expected_error = (
            asyncio.CancelledError if failure in {"cancel", "post_cancel"}
            else TimeoutError if failure == "post_timeout"
            else ValueError if failure == "invalid_response"
            else RuntimeError
        )
        with pytest.raises(expected_error):
            await runtime.promote_standby(migrated=True, timeout=0.3)
        if failure in {"post_timeout", "post_cancel", "invalid_response"}:
            assert runtime.promotion_record is None
        else:
            assert runtime.promotion_record["snapshot"] == "current"
        # Process cleanup owns the replacement even when state ownership is unknown.
        assert runtime.standby is None
        assert runtime.child is not None
        assert runtime.socket_path != original_socket

    asyncio.run(scenario())


def test_a_failed_transition_reports_a_promotion_that_had_already_been_accepted(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        runtime.standby_failure = "promote"
        result = await manager.upgrade(target)
        assert result["ok"] is False
        # Accepted during this transition, so the record belongs to it.
        assert result["handoff"]["promotion"] == {
            "ok": True,
            "snapshot": "current",
            "migrated": False,
        }

    asyncio.run(scenario())


def test_a_later_failure_does_not_inherit_an_earlier_promotion_record(tmp_path):
    """A promotion record belongs to the transition that produced it.

    Carried forward, it tells whoever resumes that state was handed over when
    this attempt never reached promotion at all -- which is the difference
    between a restart and a rollback.
    """

    async def scenario():
        manager, ingress, runtime, target = _standby_supervisor(tmp_path)
        # A previous upgrade promoted successfully and left its record behind.
        runtime.promotion_record = {"ok": True, "snapshot": "current"}
        # This one never gets as far as the promote call.
        runtime.standby_capable = False
        runtime.failure = "migrate"
        runtime.migration = (True, "descriptors_changed")

        result = await manager.upgrade(target)

        assert result["ok"] is False
        assert "promote" not in runtime.events
        assert "promotion" not in result["handoff"], result["handoff"]

    asyncio.run(scenario())


class _SlowReplacementRuntime(_StandbyRuntime):
    """A replacement that is alive, on the right release, and not ready yet.

    This is the production case the 2026-09-20 outage was: the promoted worker
    delegated its retrieval catalog to a background repair, so `/health/ready`
    stayed `not_ready` for minutes while the process itself was healthy. Like
    the real runtime, the readiness wait here is bounded by the budget the
    supervisor hands it and by nothing else.
    """

    def __init__(self, ready_after: float = 0.6):
        super().__init__()
        self.ready_after = ready_after
        self.replacement_timeouts: list[float] = []
        # As the real runtime does: the last thing the unready replacement said
        # about itself, recorded while waiting and never gating the wait.
        self.replacement_waiting: str | None = None

    async def _await_readiness(self, timeout: float) -> None:
        self.replacement_timeouts.append(timeout)
        self.replacement_waiting = "retrieval_unavailable (repair: rebuilding)"
        async with asyncio.timeout(timeout):
            await asyncio.sleep(self.ready_after)
        self.replacement_waiting = None

    async def start(self, target, timeout):
        self.events.append("start")
        assert self.pid == 0, "replacement overlapped the worker"
        await self._await_readiness(timeout)
        self.pid = 200
        return "new-upstream"

    async def promote_standby(self, *, migrated, timeout):
        self.events.append("promote")
        assert self.pid == 0, "promotion overlapped the previous worker"
        self.standby_state = None
        self.promoted = migrated
        self.pid = 200
        # Ownership changes hands when the POST is accepted, before readiness.
        self.promotion_record = {"ok": True, "snapshot": "advanced", "migrated": migrated}
        await self._await_readiness(timeout)
        return "new-upstream", self.promotion_record


def _slow_supervisor(tmp_path, *, ready_after=0.6, transition_timeout=0.3, cold=3.0):
    module = _manager()
    ingress, runtime = _Ingress(), _SlowReplacementRuntime(ready_after)
    target = {"python": sys.executable, "version": "1.2.3"}
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target=target,
        ingress=ingress,
        runtime=runtime,
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        transition_timeout=transition_timeout,
        cold_start_timeout=cold,
        cold_start_floor=0.0,
    )
    return manager, ingress, runtime, target


@pytest.fixture
def replacement_timeout_clock(monkeypatch):
    """Reach replacement failure without racing durable records against wall time."""
    module = _manager()
    now = [0.0]

    def clock():
        return now[0]

    deadline = module.Deadline
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(module, "Deadline", lambda seconds: deadline(seconds, clock=clock))

    async def never_ready(runtime, timeout):
        runtime.replacement_timeouts.append(timeout)
        runtime.replacement_waiting = "retrieval_unavailable (repair: rebuilding)"
        now[0] += timeout
        raise TimeoutError("replacement readiness budget expired")

    monkeypatch.setattr(_SlowReplacementRuntime, "_await_readiness", never_ready)
    return clock


def test_a_cold_replacement_is_awaited_under_the_cold_start_budget(tmp_path):
    """Once the old worker is stopped there is no rollback left to protect.

    Failing at the cutover budget turns "unavailable for another minute" into
    "unavailable until a person resumes", and the resume runs into the same
    wall: it kills the repair and restarts it from zero.
    """

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path)
        runtime.standby_capable = False
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert manager.records.active() == target
        assert manager.records.pending() is None
        assert ingress.events[-1] == ("resume", "new-upstream")
        # The replacement wait is sized by the cold-start budget, not by
        # whatever is left of the 40 s cutover budget.
        assert runtime.replacement_timeouts == [3.0]

    asyncio.run(scenario())


def test_status_shows_the_transition_in_flight_while_the_replacement_warms(tmp_path):
    """An operator polling through the longer wait must not read a finished state."""

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path)
        runtime.standby_capable = False
        seen: list[dict] = []
        original = runtime._await_readiness

        async def observed(timeout):
            seen.append(manager.status())
            await original(timeout)

        runtime._await_readiness = observed
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert seen and seen[0]["phase"] == "upgrading"
        assert seen[0]["pending"]["phase"] == "starting"

    asyncio.run(scenario())


def test_a_promoted_standby_is_awaited_rather_than_stopped_mid_repair(tmp_path):
    """The promoted worker holds the writer lease; it is not a spare candidate.

    A client write during the standby warm makes promotion report `advanced`,
    which is exactly the case the short promote wait applied to.
    """

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert result["ok"] is True
        assert result["handoff"]["promotion"]["snapshot"] == "advanced"
        assert runtime.promoted is False, "this promotion ran no migration"
        # The worker that already owns state is never stopped for being slow.
        assert runtime.events == ["inspect", "start-standby", "stop", "promote"]
        assert "discard-standby" not in runtime.events
        assert runtime.replacement_timeouts == [3.0]

    asyncio.run(scenario())


def test_resume_awaits_the_same_slow_replacement_under_the_cold_start_budget(tmp_path):
    """`--resume` is the recovery path; it must not re-kill the repair it resumes."""

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path)
        runtime.pid = 0
        manager.records.begin(target, worker_pid=0)
        manager.records.phase("failed", worker_pid=0)
        result = await manager.upgrade(None, resume=True)
        assert result["ok"] is True, result
        assert result["handoff"]["standby"] == "unsupported"
        assert manager.records.pending() is None
        assert manager.records.active() == target
        assert runtime.replacement_timeouts == [3.0]

    asyncio.run(scenario())


def test_a_replacement_that_never_reports_ready_still_fails_terminally(
    tmp_path, replacement_timeout_clock
):
    """Later, not never: the terminal behaviour is unchanged, only its timing."""

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(
            tmp_path, ready_after=30.0, transition_timeout=0.25, cold=0.6
        )
        started = replacement_timeout_clock()
        result = await manager.upgrade(target)
        elapsed = replacement_timeout_clock() - started
        assert result["ok"] is False
        assert elapsed >= 0.45, (
            f"the replacement wait ended after {elapsed:.3f}s; it was cut short by "
            "the cutover budget instead of the cold-start budget"
        )
        assert manager.phase == "recovery-required"
        assert ingress.events[-1] == "unavailable"
        assert manager.records.pending()["phase"] == "failed"
        assert manager.records.active() is None
        assert result["handoff"]["promotion"]["snapshot"] == "advanced"
        assert runtime.replacement_timeouts == [0.6]

    asyncio.run(scenario())


def test_a_failed_handoff_records_the_window_it_burned_and_what_it_waited_on(
    tmp_path, replacement_timeout_clock
):
    """A failure at two seconds and one at the whole window need different answers.

    Neither field gates anything; they exist so the record says which of the
    two happened instead of only that the budget ran out.
    """

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(
            tmp_path, ready_after=30.0, transition_timeout=0.25, cold=0.6
        )
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.replacement_timeouts == [0.6]
        assert result["handoff"]["ready_after_ms"] >= 450, result["handoff"]
        assert (
            result["handoff"]["replacement_waiting"] == "retrieval_unavailable (repair: rebuilding)"
        )

    asyncio.run(scenario())


def test_a_discarded_standby_never_enters_the_replacement_window(
    tmp_path, replacement_timeout_clock
):
    """A slow cold replacement cannot take down a worker after candidate rejection."""

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(
            tmp_path, ready_after=30.0, transition_timeout=0.25, cold=0.6
        )
        runtime.standby_failure = "budget"
        result = await manager.upgrade(target)
        assert result["ok"] is False
        assert runtime.replacement_timeouts == []
        handoff = result["handoff"]
        assert handoff["standby"] == "discarded"
        assert handoff["reason"] == "warm budget expired"
        assert handoff["waiting"] == "graph_snapshot"
        assert "replacement_waiting" not in handoff
        assert "ready_after_ms" not in handoff
        assert "unavailable_ms" not in handoff
        assert runtime.events == ["inspect", "start-standby", "discard-standby"]
        assert manager.phase == "ready"
        assert manager.records.pending() is None

    asyncio.run(scenario())


def test_a_failure_before_the_stop_claims_no_replacement_measurement(tmp_path):
    """`ready_after_ms` is measured from the stop, so there is none before it."""

    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path)
        runtime.standby_capable = False

        async def stuck():
            await asyncio.Event().wait()

        ingress.detach_streams = stuck
        result = await asyncio.wait_for(manager.upgrade(target), 5)
        assert result["ok"] is False
        assert "ready_after_ms" not in result["handoff"], result["handoff"]
        assert "replacement_waiting" not in result["handoff"], result["handoff"]

    asyncio.run(scenario())


def test_the_unready_reason_reads_only_the_readiness_contracts_vocabulary(tmp_path):
    module = _manager()
    assert module.unready_reason(None) is None
    assert module.unready_reason({"status": "ready", "reasons": []}) is None
    # A serving worker's own account, with the repair phase when it has one.
    assert (
        module.unready_reason(
            {
                "reasons": ["retrieval_unavailable"],
                "retrieval": {"state": "unavailable", "repair": {"phase": "rebuilding"}},
            }
        )
        == "retrieval_unavailable (repair: rebuilding)"
    )
    assert (
        module.unready_reason(
            {"reasons": ["retrieval_warming"], "retrieval": {"repair": {"phase": "idle"}}}
        )
        == "retrieval_warming"
    )
    # A standby answers with cutover components instead.
    assert (
        module.unready_reason(
            {"cutover": {"components": {"lexical": "ready", "graph_snapshot": "waiting"}}}
        )
        == "graph_snapshot"
    )
    # The worker answering is a different release from this supervisor, so its
    # vocabulary is re-clamped here rather than trusted. Anything outside the
    # shape a record may carry is named as unreadable, never repeated.
    assert (
        module.unready_reason({"reasons": ["/srv/vault/notes/quarterly.md missing"]})
        == module.UNRECOGNIZED_REASON
    )
    assert (
        module.unready_reason({"reasons": ["retrieval_unavailable\nTraceback"]})
        == module.UNRECOGNIZED_REASON
    )
    assert (
        module.unready_reason({"reasons": ["x" * 81]}) == module.UNRECOGNIZED_REASON
    )
    assert module.unready_reason({"reasons": ["x" * 80]}) == "x" * 80
    # The composed string is clamped too, not just its parts.
    assert (
        module.unready_reason(
            {
                "reasons": ["retrieval_unavailable"],
                "retrieval": {"repair": {"phase": "rebuilding; rm -rf /"}},
            }
        )
        == module.UNRECOGNIZED_REASON
    )
    assert (
        module.unready_reason(
            {"cutover": {"components": {"/etc/passwd": "waiting"}}}
        )
        == module.UNRECOGNIZED_REASON
    )


_WARMING_READY = {
    "status": "not_ready",
    "reasons": ["retrieval_unavailable"],
    "retrieval": {"state": "unavailable", "repair": {"phase": "rebuilding"}},
}


class _WarmingClient:
    """A live worker on the right release that is not ready yet."""

    def __init__(self, *args, **kwargs):
        pass

    async def get(self, path):
        if path == "/health":
            return _FakeResponse(200, {"version": "1.2.3"})
        return _FakeResponse(503, _WARMING_READY)

    async def post(self, path, json=None):
        return _FakeResponse(
            200, {"ok": True, "snapshot": "advanced", "revalidated": True}
        )

    async def aclose(self):
        pass


def test_the_real_cold_readiness_loop_records_what_the_worker_is_waiting_on(
    tmp_path, monkeypatch
):
    """The recorder is wired into the production loop, not only unit-tested.

    Without this a refactor could drop the call site and leave every handoff
    record saying only that the budget ran out.
    """
    import httpx

    module = _manager()
    monkeypatch.setattr(httpx, "AsyncClient", _WarmingClient)
    # The fake client ignores its transport; keep SSL setup outside the loop budget.
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: None)

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)

        async def spawn(command, *, standby=False):
            runtime.child = _FakeChild()

        runtime._spawn = spawn
        with pytest.raises(TimeoutError):
            await runtime.start({"python": sys.executable, "version": "1.2.3"}, timeout=0.3)
        assert runtime.replacement_waiting == "retrieval_unavailable (repair: rebuilding)"

    asyncio.run(scenario())


def test_the_real_promotion_readiness_loop_records_what_the_worker_is_waiting_on(
    tmp_path, monkeypatch
):
    module = _manager()
    monkeypatch.setattr(module, "_descendants", lambda **kwargs: {})

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime.standby = _FakeChild()
        runtime.standby_client = _WarmingClient()
        with pytest.raises(RuntimeError, match="readiness"):
            await runtime.promote_standby(migrated=False, timeout=0.3)
        # The promotion was accepted, so this is the serving worker's own
        # account of what it is still doing.
        assert runtime.promotion_record["snapshot"] == "advanced"
        assert runtime.replacement_waiting == "retrieval_unavailable (repair: rebuilding)"

    asyncio.run(scenario())


def test_recording_what_a_replacement_waits_on_never_raises(tmp_path):
    """The note is an observation; a malformed answer must not fail a handoff."""
    module = _manager()

    class _Unparseable:
        status_code = 503

        def json(self):
            raise ValueError("not JSON")

    class _Unexpected:
        status_code = 500

        def json(self):
            raise AssertionError("a non-readiness status must not be parsed")

    runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
    runtime.replacement_waiting = "unreachable"
    runtime._note_replacement_waiting(_Unparseable())
    runtime._note_replacement_waiting(_Unexpected())
    runtime._note_replacement_waiting(object())
    # Unchanged, and nothing raised.
    assert runtime.replacement_waiting == "unreachable"


def test_a_replacement_that_exits_before_readiness_still_fails_promptly(tmp_path):
    """A longer wait is only for a live candidate that has not finished warming."""
    import time as _time

    module = _manager()

    class _ExitedChild:
        pid = 4242
        returncode = 1

    async def scenario():
        runtime = module.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)

        async def spawn(command, *, standby=False):
            runtime.child = _ExitedChild()

        runtime._spawn = spawn
        started = _time.monotonic()
        with pytest.raises(RuntimeError, match="exited before readiness"):
            await runtime.start({"python": sys.executable, "version": "1.2.3"}, timeout=300)
        assert _time.monotonic() - started < 5

    asyncio.run(scenario())


def test_admission_during_the_longer_wait_stays_bounded_and_explicit(tmp_path):
    """Pausing already answers an outlasting request; it never queues unbounded.

    `ServiceIngress._queue` gives a paused request `queue_timeout` seconds and
    then replies that it was not dispatched, so the longer replacement wait
    needs no change of admission answer.
    """
    from evermatter.service_ingress import IngressLimits, ServiceIngress

    module = _manager()

    async def scenario():
        ingress = ServiceIngress(IngressLimits(queue_timeout=0.05))
        ingress.resume("old-upstream")
        runtime = _SlowReplacementRuntime(ready_after=0.6)
        runtime.standby_capable = False
        target = {"python": sys.executable, "version": "1.2.3"}
        manager = module.Supervisor(
            module.private_directory(tmp_path / "managed"),
            initial_target=target,
            ingress=ingress,
            runtime=runtime,
            identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
            transition_timeout=0.3,
            cold_start_timeout=3.0,
            cold_start_floor=0.0,
        )
        waiting = asyncio.Event()
        original = runtime._await_readiness

        async def observed(timeout):
            waiting.set()
            await original(timeout)

        runtime._await_readiness = observed
        upgrade = asyncio.create_task(manager.upgrade(target))
        await asyncio.wait_for(waiting.wait(), 5)

        sent: list[dict] = []

        async def receive():
            return {
                "type": "http.request",
                "body": b'{"jsonrpc":"2.0","id":"call-9","method":"tools/call"}',
                "more_body": False,
            }

        async def send(message):
            sent.append(message)

        await asyncio.wait_for(
            ingress(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/mcp",
                    "raw_path": b"/mcp",
                    "query_string": b"",
                    "headers": [(b"host", b"service.example")],
                },
                receive,
                send,
            ),
            2,
        )
        body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        error = json.loads(body)
        assert error["id"] == "call-9"
        # Bounded by the queue budget and explicit about not being dispatched --
        # and the queue answer, not "worker unavailable": ingress stays paused.
        assert error["error"]["message"] == "Request not dispatched: queue wait timed out"
        result = await asyncio.wait_for(upgrade, 5)
        assert result["ok"] is True
        await ingress.aclose()

    asyncio.run(scenario())


def test_the_operator_polling_deadline_covers_the_warm_patience_and_cold_start_budgets(monkeypatch):
    """The client must not report failure while the supervisor legitimately waits."""
    from evermatter import service_upgrade

    module = _manager()
    monkeypatch.delenv(module.STANDBY_WARM_ENV, raising=False)
    monkeypatch.delenv(module.COLD_START_ENV, raising=False)
    budget = service_upgrade._transition_budget()
    # The warm, then the drain retries' patience window, which equals it.
    assert budget >= 2 * module.standby_warm_budget() + module.cold_start_window()
    monkeypatch.setenv(module.COLD_START_ENV, "900")
    assert service_upgrade._transition_budget() >= budget + 600
    monkeypatch.setenv(module.STANDBY_WARM_ENV, "900")
    assert service_upgrade._transition_budget() >= budget + 600 + 2 * 600


def test_a_successful_handoff_reports_how_long_the_replacement_took(tmp_path):
    async def scenario():
        manager, ingress, runtime, target = _slow_supervisor(tmp_path, ready_after=0.3)
        result = await manager.upgrade(target)
        assert result["ok"] is True
        ready_after = result["handoff"]["ready_after_ms"]
        assert ready_after >= 250, ready_after
        assert ready_after <= result["handoff"]["unavailable_ms"]

    asyncio.run(scenario())


def test_old_operator_cannot_stop_worker_with_enrolled_upload_cleanup(tmp_path, monkeypatch):
    """A separately installed old operator must not bypass downgrade preparation."""
    module = _manager()
    from evermatter import state_migration

    monkeypatch.setattr(module, "required_lifecycle_state_compatibility_ids", lambda: (
        state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID,
    ))
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        result = await manager.upgrade(target)
        assert not result["ok"]
        assert "compatible managed upgrade operator" in result["error"]
        assert runtime.pid == 100
        assert runtime.events == ingress.events == []
        assert manager.records.pending() is None
    asyncio.run(scenario())


@pytest.mark.parametrize(
    "drift", ["legacy-outgoing", "legacy-target", "supervisor-mismatch", "before-drain", "after-drain", "on-resume"],
)
def test_upload_cleanup_preserves_the_serving_workers_placement(tmp_path, monkeypatch, drift):
    module = _manager()
    from evermatter import state_migration
    from evermatter.vault import shipped_schema_target

    cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
    monkeypatch.setattr(module, "required_lifecycle_state_compatibility_ids", lambda: (cancellation,))

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        stop, directory = module.managed_stop, manager.records.directory
        if drift == "legacy-target":
            monkeypatch.chdir(tmp_path)
        vault, other, state = tmp_path / "vault", tmp_path / "other", tmp_path / "state"
        for root in (vault, other):
            schema = shipped_schema_target(root)
            schema.mkdir(parents=True)
            (schema / "SKILL.md").touch()
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(other if drift == "supervisor-mismatch" else vault))
        monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
        environment = tmp_path / "service.env"
        def place(root):
            environment.write_text(f"EVERMATTER_VAULT_PATH={root}\nEVERMATTER_STATE_ROOT={state}\n")
        place(other if drift == "before-drain" else vault)
        launch = module.WorkerRuntime(
            directory / stop.WORKER_SOCKET_NAME, host="127.0.0.1", port=1, environment_file=environment,
        )
        runtime.prove_transition_environment = launch.prove_transition_environment
        runtime.pin_transition_environment = launch.pin_transition_environment
        placement = stop.worker_placement(vault, state)
        active = {"python": sys.executable, "version": "2.0.0"}
        if drift != "legacy-outgoing":
            active["stop_reservation_protocol"] = stop.PROTOCOL
            worker = stop.register_worker(
                directory / stop.WORKER_SOCKET_NAME, repair_key="", placement=placement,
            )
            runtime.pid = worker.pid
        if drift not in {"legacy-outgoing", "legacy-target"}:
            target["stop_reservation_protocol"] = stop.PROTOCOL
        manager.records.accept(active)
        manager.phase = "ready"
        cleaned = False
        runtime.standby_capable = True
        runtime.uses_store_catalogue = lambda: True

        def cleanup_required(candidate):
            assert candidate == target
            return not cleaned

        def migration_required(candidate):
            if not cleaned:
                raise ValueError("old target refuses pending cancellation state")
            return False, "declared_none"

        async def cleanup(source, timeout):
            nonlocal cleaned
            assert runtime.pid == 0
            assert source == active
            assert manager.records.pending()["phase"] == "preparing"
            assert manager.records.active() == active
            if drift == "after-drain":
                place(other)
            runtime.events.append("cleanup")
            cleaned = True

        start = runtime.start

        async def start_at_placement(candidate, timeout):
            if drift != "legacy-outgoing":
                owned = launch._owned_child_environment(None)
                assert owned["EVERMATTER_VAULT_PATH"] == str(vault)
                assert owned["EVERMATTER_STATE_ROOT"] == str(state)
                assert owned[stop.EXPECTED_PLACEMENT_ENV] == placement
                assert manager.records.pending()["worker_placement"] == placement
            return await start(candidate, timeout)

        runtime.cancellation_cleanup_required = cleanup_required
        runtime.migration_required = migration_required
        runtime.cleanup_cancellations = cleanup
        runtime.start = start_at_placement
        if drift == "on-resume":
            runtime.failure = "start"
        result = await manager.upgrade(target, lifecycle_state_compatibility=[cancellation])
        if drift == "supervisor-mismatch":
            assert not result["ok"] and "supervisor uses a different vault or state directory" in result["error"]
            assert "offline launcher maintenance" in result["error"]
            assert runtime.events == ingress.events == []
            assert runtime.pid == worker.pid and manager.phase == "ready"
            assert manager.records.pending() is None and stop.read_intent(directory) is None
            return
        if drift == "before-drain":
            assert not result["ok"] and "different vault or state directory" in result["error"]
            assert runtime.events == ["inspect"] and ingress.events == []
            assert manager.records.active() == active and manager.phase == "ready"
            assert manager.records.pending() is None and stop.read_intent(directory) is None
            return
        if drift == "on-resume":
            assert not result["ok"] and stop.read_intent(directory) is None
            assert manager.records.pending()["worker_placement"] == placement
            runtime.failure = None
            runtime.events.clear()
            ingress.events.clear()
            place(other)
            refused = await manager.upgrade(None, resume=True, lifecycle_state_compatibility=[cancellation])
            assert not refused["ok"] and "different vault or state directory" in refused["error"]
            assert runtime.events == ["inspect"] and ingress.events == []
            place(vault)
            result = await manager.upgrade(None, resume=True, lifecycle_state_compatibility=[cancellation])
        assert result["ok"], result
        if drift != "on-resume":
            assert runtime.events == ["inspect", "stop", "cleanup", "inspect", "start"]
            assert result["handoff"]["upload_cleanup"] == "complete"
        expected_active = target if drift == "legacy-outgoing" else {**target, "worker_placement": placement}
        assert manager.records.active() == expected_active
        assert manager.records.pending() is None
        assert ingress.events[-1] == ("resume", "new-upstream")
    asyncio.run(scenario())


def test_failed_downgrade_cleanup_retains_active_recovery_interpreter(tmp_path, monkeypatch):
    """A partial cleanup keeps compatible recovery and never starts the old target."""
    module = _manager()
    from evermatter import state_migration

    cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
    monkeypatch.setattr(module, "required_lifecycle_state_compatibility_ids", lambda: (cancellation,))
    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        active = {"python": sys.executable, "version": "2.0.0"}
        manager.records.accept(active)
        runtime.cancellation_cleanup_required = lambda _: True

        async def failed_cleanup(source, timeout):
            assert source == active
            assert runtime.pid == 0
            raise OSError("directory flush failed")

        runtime.cleanup_cancellations = failed_cleanup
        result = await manager.upgrade(target, lifecycle_state_compatibility=[cancellation])
        assert not result["ok"]
        assert runtime.pid == 0
        assert "start" not in runtime.events
        assert manager.records.active() == active
        assert manager.records.pending()["phase"] == "failed"
        assert manager.phase == "recovery-required"
        assert ingress.events[-1] == "unavailable"
    asyncio.run(scenario())


def test_cancellation_cleanup_does_not_relax_another_format_admission(tmp_path, monkeypatch, candidate_runtime):
    """Temporary-upload cleanup cannot make a reader that lacks another recorded format compatible."""
    from evermatter import state_migration

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    state_migration.require_vault_state_ready(vault)
    state_migration.record_collections_sqlite_only(vault, authority_check=lambda: True)
    state_migration.record_held_upload_cancellation_compatibility(vault, authority_check=lambda: True, active=True)
    runtime, actual = candidate_runtime
    actual["supported_state_compatibility"] = [item for item in actual["supported_state_compatibility"]
        if item not in {state_migration.COLLECTIONS_SQLITE_ONLY_COMPATIBILITY_ID,
                        state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID}]
    target = asyncio.run(runtime.inspect({"python": sys.executable, "version": "1.2.3"}))
    with pytest.raises(ValueError, match="other required state formats"):
        runtime.cancellation_cleanup_required(target)
    assert state_migration.COLLECTIONS_SQLITE_ONLY_COMPATIBILITY_ID in state_migration.recorded_descriptor_ids(vault)


def test_restarting_an_older_active_worker_omits_a_newer_targets_lifecycle_arguments(tmp_path, candidate_runtime):
    """A refused upgrade must not leave a crashed older worker unable to parse its restart command."""
    from evermatter import state_migration

    runtime, actual = candidate_runtime
    cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
    actual["version"] = "1.0.0"  # a release from before the lifecycle argument: its probe reports none
    older = asyncio.run(runtime.inspect({"python": sys.executable, "version": "1.0.0"}))
    actual.update(version="1.2.3", lifecycle_formats=[cancellation])
    newer = asyncio.run(runtime.inspect({"python": sys.executable, "version": "1.2.3"}))
    commands = []

    async def spawn(command, **kwargs):
        commands.append(command)
        raise RuntimeError("spawn captured")

    runtime._spawn = spawn
    for target in (older, newer):
        with pytest.raises(RuntimeError, match="spawn captured"):
            asyncio.run(runtime.start(target, timeout=1))
    assert "--lifecycle-state-compatibility" not in commands[0]
    assert commands[1][commands[1].index("--lifecycle-state-compatibility") + 1] == cancellation


def _clear_upgrade_budget_settings(monkeypatch, module):
    for variable in (
        module.STANDBY_WARM_ENV, module.COLD_START_ENV,
        module.UPGRADE_STOP_GRACE_ENV, module.UPGRADE_STOP_PROOF_ENV,
    ):
        monkeypatch.delenv(variable, raising=False)


def test_a_long_drain_leaves_the_stop_and_the_migrator_their_own_budgets(tmp_path, monkeypatch):
    """Fails when the stop or the migrator only gets what the drain left of the cutover."""
    module = _manager()
    _clear_upgrade_budget_settings(monkeypatch, module)

    async def scenario():
        manager, ingress, runtime, target = _supervisor(tmp_path)
        manager.transition_timeout = 1.0
        migrations = []

        async def long_drain(timeout):
            ingress.events.append("drain")
            await asyncio.sleep(0.8)  # most of the cutover, as a drain of its whole attempt
            return True

        async def migrate(target, timeout):
            migrations.append(timeout)
            await _Runtime.migrate(runtime, target, timeout)

        ingress.drain = long_drain
        runtime.migrate = migrate
        result = await manager.upgrade(target)
        assert result["ok"] is True, result
        [stop] = runtime.stops
        assert stop["kill_after"] == module.DEFAULT_UPGRADE_STOP_GRACE_SECONDS
        assert stop["timeout"] == stop["kill_after"] + module.DEFAULT_UPGRADE_STOP_PROOF_SECONDS
        assert migrations == [module.MIGRATION_SECONDS]
        # Ingress stays paused through the stop's proof window, never refused.
        assert ingress.events == ["pause", "drain", "detach", ("resume", "new-upstream")]

    asyncio.run(scenario())


def test_only_the_upgrades_stopping_step_may_escalate(tmp_path):
    """Fails when a stop sized against the unit's stop timeout, or a failure path's, sends SIGKILL."""
    module = _manager()

    def escalating(runtime):
        return [stop["kill_after"] is not None for stop in runtime.stops]

    async def scenario():
        for name in ("store", "failed", "restart"):
            (tmp_path / name).mkdir(mode=0o700)
        # The stop before a store-default migration.
        manager, _, runtime, target = _store_default_supervisor(tmp_path / "store")
        assert (await manager.upgrade(target))["ok"] is True
        assert escalating(runtime) == [True, False]
        # The failure path's second attempt after a replacement fails.
        manager, _, runtime, target = _supervisor(tmp_path / "failed")
        runtime.failure = "start"
        assert (await manager.upgrade(target))["ok"] is False
        assert escalating(runtime) == [True, False]
        # The in-place restart of a worker that exited on its own.
        runtime = _ExitedRuntime()
        manager, _ = _restarting_supervisor(tmp_path / "restart", runtime, lambda: 0.0)
        assert await manager.restart_worker() is None
        assert escalating(runtime) == [False]
        assert runtime.stops[0]["timeout"] == module.STOP_ALLOWANCE_SECONDS

    asyncio.run(scenario())


def test_an_out_of_range_stop_setting_warns_once_and_uses_its_default(tmp_path, monkeypatch, caplog):
    """Fails when a typo in the unit's environment file stops the supervisor or is silently honoured."""
    module = _manager()
    monkeypatch.setenv(module.UPGRADE_STOP_GRACE_ENV, "1")
    monkeypatch.setenv(module.UPGRADE_STOP_PROOF_ENV, "forever")
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        manager, *_ = _supervisor(tmp_path)
    warnings = [record.getMessage() for record in caplog.records if record.name == module.__name__]
    assert len(warnings) == 2, warnings
    grace = next(warning for warning in warnings if module.UPGRADE_STOP_GRACE_ENV in warning)
    proof = next(warning for warning in warnings if module.UPGRADE_STOP_PROOF_ENV in warning)
    assert "5" in grace and "120" in grace
    assert "10" in proof and "600" in proof
    budgets = manager.status()["budgets"]
    assert budgets["stop_grace_floor_seconds"] == 10.0
    assert budgets["stop_proof_seconds"] == 60.0
    monkeypatch.setenv(module.UPGRADE_STOP_GRACE_ENV, "30")
    monkeypatch.setenv(module.UPGRADE_STOP_PROOF_ENV, "600")
    assert module.upgrade_stop_grace_floor() == 30.0
    assert module.upgrade_stop_proof_window() == 600.0


def test_the_polling_client_waits_out_a_proof_window_the_unit_raised(tmp_path, monkeypatch):
    """Fails when the operator reports failure while the supervisor still waits inside its budgets."""
    from evermatter import service_upgrade

    module = _manager()
    _clear_upgrade_budget_settings(monkeypatch, module)
    manager = module.Supervisor(
        module.private_directory(tmp_path / "managed"),
        initial_target={"python": sys.executable, "version": "1.2.3"},
        ingress=_Ingress(),
        runtime=_Runtime(),
        identity={"unit": "sample.service", "invocation": "abc", "boot": "boot"},
        stop_proof=600.0,
    )
    stopping = {**manager.status(), "phase": "upgrading", "transition": "raised"}
    # What this client would allow on its own, as it does for an older supervisor.
    own = service_upgrade._transition_budget({"phase": "upgrading"})
    target = {"python": sys.executable, "version": "1.2.4"}
    now = [1_000.0]
    monkeypatch.setattr(service_upgrade.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service_upgrade.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    ready_at = now[0] + own + 300  # inside the raised proof window's extra 540 s

    def control(_runtime_dir, _request):
        if now[0] < ready_at:
            return stopping
        return {
            "phase": "ready",
            "active": dict(target),
            "last_transition": {"transition": "raised", "ok": True},
        }

    monkeypatch.setattr(service_upgrade, "control", control)
    result = service_upgrade._wait_for_target(
        tmp_path, target, {"accepted": True, "transition": "raised"}, interval=5.0
    )
    assert result["phase"] == "ready"


def test_the_polling_client_computes_the_budgets_an_older_supervisor_does_not_report(tmp_path, monkeypatch):
    """Fails when a status without budgets shortens the deadline or ignores this client's own settings."""
    from evermatter import service_upgrade

    module = _manager()
    _clear_upgrade_budget_settings(monkeypatch, module)
    manager, *_ = _supervisor(tmp_path)
    older = {"phase": "upgrading"}
    assert service_upgrade._transition_budget(older) == service_upgrade._transition_budget(manager.status())
    default = service_upgrade._transition_budget(older)
    monkeypatch.setenv(module.UPGRADE_STOP_PROOF_ENV, "600")
    assert service_upgrade._transition_budget(older) == default + 540
