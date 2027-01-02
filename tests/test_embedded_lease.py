"""A Cloud cell's writers coordinate through a coordinator that each of them embeds (store batch 4, §1).

Each case runs real interpreters on one state root, as the serving container and a Job share one
cell volume. They reach no coordinator but the ones they start themselves.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from test_collection_store_s1_gate import ab as ab  # noqa: F401
from test_collection_store_s1_gate import abc as abc  # noqa: F401

from evermatter import (
    cuda_containment,
    embedded_lease,
    media_worker,
    video_frames_worker,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.lease_coordinator import SQLiteLeaseStore, start_embedded

CELL_ID = "abcdefghijklmnop"
TTL = 2.0

#: One process of a cell: it embeds its coordinator, tries to take the writer lease and prints the answer.
#: With `hold` it keeps the lease until its standard input closes.
CHILD = r"""
import json, sys, time
from pathlib import Path
from evermatter import embedded_lease, writer_lease
from evermatter.cli_ops import OpError

role, vault, hold = sys.argv[1], Path(sys.argv[2]), sys.argv[3] == "hold"
started = time.monotonic()
embedded_lease.embed(role, vault, operator=role in ("init", "import"))
waited = time.monotonic() - started
manager = writer_lease.get_manager()
try:
    record = manager.ensure_writer()
    result = {"held": True, "holder": record.holder}
    manager.start_renewer()
except OpError as error:
    result = {"held": False, "code": error.code}
result["waited"] = waited
print(json.dumps(result), flush=True)
if hold:
    sys.stdin.read()
"""


def cell_environment(state: Path) -> dict[str, str]:
    """A cell's Cloud mode and state roots, with no inherited lease authority."""
    environment = {
        name: value for name, value in os.environ.items()
        if not name.startswith(("EVERMATTER_WRITER_LEASE_", "EVERMATTER_LEASE_COORDINATOR_"))
    }
    environment.update({
        "EVERMATTER_CLOUD_CELL": "1",
        "EVERMATTER_CLOUD_CELL_ID": CELL_ID,
        "EVERMATTER_STATE_ROOT": str(state),
        # The installed cell's home is on its volume. Keep the child's runtime state on the test volume too.
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(state.parent / "lease"),
        "EVERMATTER_WRITER_LEASE_TTL": str(TTL),
    })
    return environment


def start(role: str, vault: Path, state: Path, *, hold: bool) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, role, str(vault), "hold" if hold else "once"],
        env=cell_environment(state), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )


def answer(process: subprocess.Popen) -> dict:
    line = process.stdout.readline()
    assert line, f"the cell process printed nothing (exit {process.poll()})"
    return json.loads(line)


def finish(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.stdin.close()
        process.wait(30)


@pytest.fixture
def cell(tmp_path):
    vault = tmp_path / "data" / "vault"
    vault.mkdir(parents=True)
    return vault, tmp_path / "data" / "host" / "state"


@pytest.mark.parametrize(("first", "second"), [("serve", "export"), ("import", "serve"), ("serve", "serve")])
def test_two_processes_on_one_volume_never_both_hold(cell, first, second):
    """Defect: two processes of one cell both write the store, because each answers its own grant."""
    vault, state = cell
    holder = start(first, vault, state, hold=True)
    try:
        assert answer(holder)["held"] is True
        other = start(second, vault, state, hold=False)
        try:
            refused = answer(other)
        finally:
            finish(other)
        assert refused["held"] is False
        assert refused["code"] == "WRITER_LEASE_REQUIRED"
        # It waited one TTL for the holder to lapse, and the holder renewed through it.
        assert refused["waited"] >= TTL * 0.9
    finally:
        finish(holder)


def test_a_restarted_serve_waits_out_its_killed_predecessors_lease(cell):
    """Defect: a serve restarted after a kill refuses its first writes until the old lease lapses."""
    vault, state = cell
    predecessor = start("serve", vault, state, hold=True)
    assert answer(predecessor)["held"] is True
    predecessor.send_signal(signal.SIGKILL)
    predecessor.wait(10)
    successor = start("serve", vault, state, hold=False)
    try:
        taken = answer(successor)
    finally:
        finish(successor)
    assert taken["held"] is True
    assert taken["holder"].startswith("serve-")
    assert taken["waited"] > 0.2  # it waited for the lapse; it did not release the old holder's grant


def test_each_process_takes_its_own_replica_id(cell):
    """Defect: a restart reuses its predecessor's replica id, so both share one fencing token."""
    vault, state = cell
    holders = []
    for _ in range(2):
        process = start("serve", vault, state, hold=False)
        try:
            holders.append(answer(process)["holder"])
        finally:
            finish(process)
    assert holders[0] != holders[1]


def test_a_restored_state_directory_keeps_its_fence_generation(cell, tmp_path, monkeypatch):
    """Defect: a restore reseeds the coordinator database, so its fence restarts at generation 1."""
    vault, state = cell
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    database = embedded_lease.database_path(vault)
    store = SQLiteLeaseStore(database)
    for generation in range(3):
        _, accepted = store.transition_collection_store_fence(
            CELL_ID, expected_generation=generation, capability=writer_lease.COLLECTION_STORE_CAPABILITY,
            store_id=str(uuid.uuid4()))
        assert accepted
    del store
    # A restore writes the backed-up volume back at the same paths.
    backup = shutil.copytree(tmp_path / "data", tmp_path / "backup")
    shutil.rmtree(tmp_path / "data")
    shutil.copytree(backup, tmp_path / "data")
    # The process opens the restored database; with no store open it holds no grant under that fence.
    process = start("serve", vault, state, hold=False)
    try:
        answer(process)
    finally:
        finish(process)
    assert SQLiteLeaseStore(database).collection_store_fence(CELL_ID)["generation"] == 3


def media_child_environment(vault: Path, monkeypatch) -> dict[str, str]:
    """The environment that the media worker hands its disposable child, taken at the process start."""
    started: list[dict[str, str]] = []
    monkeypatch.setattr(media_worker.subprocess, "Popen", lambda args, **kw: started.append(kw["env"]))
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._gpu_preflight = cuda_containment.Preflight(True)  # the host's GPU is not under test
    worker._launch_child()
    return started[0]


def video_frames_child_environment(vault: Path, monkeypatch) -> dict[str, str]:
    """The environment that the video-frames step hands its child, taken at the process start."""
    started: list[dict[str, str]] = []
    monkeypatch.setattr(video_frames_worker.subprocess, "Popen", lambda args, **kw: started.append(kw["env"]))
    video_frames_worker._launch_child(vault)
    return started[0]


@pytest.mark.parametrize("child_environment", [media_child_environment, video_frames_child_environment])
def test_a_cell_processs_child_holds_no_lease_credential(vault, tmp_path, monkeypatch, child_environment):
    """Defect: a child of a cell process that embedded its coordinator inherits the parent's replica id and
    token, and so holds the parent's lease."""
    cell = {"EVERMATTER_CLOUD_CELL": "1", "EVERMATTER_CLOUD_CELL_ID": CELL_ID,
            "EVERMATTER_STATE_ROOT": str(tmp_path / "cell-state")}
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    coordinator = embedded_lease.embed("serve", vault, env=cell)
    try:
        assert coordinator is not None
        for name, value in cell.items():
            if name.startswith("EVERMATTER_WRITER_LEASE_"):
                monkeypatch.setenv(name, value)  # the serving process's own lease identity, as embed sets it
        child = child_environment(vault, monkeypatch)
    finally:
        coordinator.close()
    assert not any(name.startswith(("EVERMATTER_WRITER_LEASE_", "EVERMATTER_LEASE_COORDINATOR_"))
                   and name != "EVERMATTER_WRITER_LEASE_STATE_DIR" for name in child)
    assert not writer_lease.LeaseConfig.from_env(child).enabled


def test_a_media_child_on_a_coordinated_install_stays_fenced_after_a_failover(vault, tmp_path, monkeypatch):
    """Defect: the media child of a process that embedded no coordinator lost its lease settings, so a child that
    started before a failover kept writing sidecars unfenced while another replica held the lease."""
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)  # this process embedded no coordinator: a non-cell install
    coordinator = start_embedded(tmp_path / "leases.sqlite", bearer_token="writer", operator_token=None)
    try:
        replica = {"EVERMATTER_WRITER_LEASE_URL": coordinator.url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
                   "EVERMATTER_WRITER_LEASE_VAULT_ID": "vault-1", "EVERMATTER_WRITER_LEASE_TOKEN": "writer",
                   "EVERMATTER_WRITER_LEASE_TTL": "1", "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "leases")}
        for name, value in {**replica, "EVERMATTER_WRITER_LEASE_REPLICA_ID": "replica-a"}.items():
            monkeypatch.setenv(name, value)
        writer_lease.LeaseManager(writer_lease.LeaseConfig.from_env()).ensure_writer()
        child = media_child_environment(vault, monkeypatch)

        time.sleep(1.5)  # replica a's lease lapses, and replica b takes the writer role
        writer_lease.LeaseManager(writer_lease.LeaseConfig.from_env(
            {**replica, "EVERMATTER_WRITER_LEASE_REPLICA_ID": "replica-b"})).ensure_writer()
        with pytest.raises(OpError) as refused:
            writer_lease.LeaseManager(writer_lease.LeaseConfig.from_env(child)).ensure_writer()
    finally:
        coordinator.close()
    assert refused.value.code == "WRITER_LEASE_REQUIRED"


def test_outside_a_cell_nothing_is_embedded(tmp_path):
    environment = {"EVERMATTER_STATE_ROOT": str(tmp_path / "state")}
    assert embedded_lease.embed("serve", tmp_path / "vault", env=environment) is None
    assert "EVERMATTER_WRITER_LEASE_URL" not in environment


#: One cell-init process on a copied vault: it embeds a coordinator over a database that does not exist yet
#: and opens the vault's collection store as the operator, the only role that may cut a fence.
OPEN_STORE = r"""
import json, os, sys
from dataclasses import replace
from pathlib import Path
from evermatter import embedded_lease, records, writer_lease
from evermatter.collection_store import admission, capability
from evermatter.governance.principal import library_scope

records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
capability.RELEASED = frozenset({capability.RECORDS_SUMMARY_V1})
root = Path(sys.argv[1])
embedded_lease.embed("init", root, operator=True)
config = writer_lease.LeaseConfig.from_env()
operator = writer_lease.LeaseCoordinatorClient(
    replace(config, token=os.environ["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"]))
try:
    with library_scope(), admission.production_session(root) as session:
        admission.open_store(session, writer_lease.LeaseManager(config), fence_client=operator)
    result = {"opened": True}
except Exception as error:
    result = {"opened": False, "code": str(getattr(error, "code", type(error).__name__))}
print(json.dumps(result), flush=True)
os._exit(0)
"""


def test_a_generation_two_marker_on_a_fresh_coordinator_refuses_and_changes_no_byte(abc, tmp_path):
    """Defect: a cell whose coordinator database is gone cuts a new fence from a later marker, so a stale copy serves."""
    from test_collection_store_s1_gate import file_bytes

    from evermatter.collection_store import authority

    abc.release()
    target = shutil.copytree(abc.root, tmp_path / "generation-two" / "vault")
    marker = authority.parse_marker(target, authority.read_marker(target))
    marker["collection_store_fence"]["generation"] = 2
    authority.marker_path(target).write_text(json.dumps(marker))
    state = tmp_path / "generation-two" / "host" / "state"
    before = file_bytes(target)
    opened = json.loads(subprocess.run(
        [sys.executable, "-c", OPEN_STORE, str(target)], env=cell_environment(state),
        capture_output=True, text=True, timeout=120, check=True).stdout.splitlines()[-1])
    assert opened == {"opened": False, "code": "COLLECTION_STORE_MARKER_CONFLICT"}
    assert file_bytes(target) == before


def test_the_embedded_coordinator_leaves_the_process_log_open_and_free_of_private_text(tmp_path, monkeypatch):
    """Defect: uvicorn's log setup, run for the embedded coordinator, closed the cell's log file, so no fault of a
    cell left a line in it."""
    from evermatter import privacy_log
    from evermatter.log_events import log_event
    from evermatter.logging_config import configure_logging

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    privacy_log.install_hosted_log_redaction()
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    writer = configure_logging(tmp_path / "logs", queued=True)
    logger = logging.getLogger("evermatter.test_cell_lease")
    try:
        coordinator = start_embedded(tmp_path / "leases.sqlite", bearer_token="writer", operator_token=None)
        try:
            log_event(logger, logging.ERROR, "tool_failure", fields={"tool": "read_page", "code": "NOT_FOUND"},
                      content={"message": "no page named Blue Heron Plan"})
            logger.warning("search for %s failed", "blue heron nest")
            try:
                raise ValueError("cannot read Notes/blue-heron.md")
            except ValueError:
                logger.exception("read refused")
        finally:
            coordinator.close()
    finally:
        writer.close()
        root.handlers[:], root.level = handlers, level
    written = (tmp_path / "logs" / "exomem.log").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in written.splitlines()]
    assert [line["fields"] for line in lines if line.get("event") == "tool_failure"] == [
        {"tool": "read_page", "code": "NOT_FOUND"}]
    assert len([line for line in lines if line["logger"] == "evermatter.test_cell_lease"]) == 3
    assert "heron" not in written.casefold()
