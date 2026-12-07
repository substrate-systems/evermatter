"""A maintenance job in a store-mode vault leaves the store thread to other requests.

The service starts as a service starts (``store_thread``), so the store thread owns the store's
writer and serves one request at a time. The owner previews a reconcile on the MCP surface and
starts the previewed plan, which runs as a maintenance job. The job pauses at two of its own
checkpoints, with holds of its own before, between and after them. During the first pause the
owner appends a record, queries Records and queries a plan; during the second the owner cancels
the job. A job that keeps the store thread for its whole run refuses each of those requests as
busy, and its record reads ``failed`` while its work still runs.
"""

from __future__ import annotations

import threading
import time

import pytest
from test_collection_store_writer import CID, KEY, OTHER
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import store_thread

from evermatter import capabilities, commands, context_refs, maintenance_jobs, schema, writer_lease
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.governance import lifecycle
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(600)

_DEADLINE_SECONDS = 50.0
#: How long the job stays at a pause when the test does not release it. The pause outlasts the first
#: held-back write's wait (about 5 s), so a request that the job holds back is refused or answered before it ends.
_PAUSE_SECONDS = 45.0
#: How long the job's own dispatch waits for its acknowledgement in this test. The service's own
#: wait is close to a minute; a job that waits for its whole leaf meets this one during a pause.
_JOB_ACKNOWLEDGEMENT_SECONDS = 2.0
#: The conversion needs a shared pool for originals, and this vault has none, so its preview refuses
#: here. ``test_pooled_store_mode`` runs its hold beside the store thread.
_NEEDS_AN_ORIGINAL_POOL = "convert-originals"
#: Its preview answers synchronously, not as a job, and its import holds the store thread through
#: ``served_import``'s own trials (`test_collection_store_served_import`).
_PREVIEWS_SYNCHRONOUSLY = "collections-store"


def _owner(root, tool, **arguments):
    """One command as the owner on the MCP surface, through the dispatcher that admits a job."""
    command = next(item for item in commands.product_commands_for("mcp") if item.name == tool)
    injected = (root, schema.load_source_schema(root)) if command.needs_schema else (root,)
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=(tool,)
    )
    with capabilities.active_surface(descriptor), request_scope(owner_principal(surface="mcp")):
        return writer_lease.invoke_command(command, *injected, **arguments)


def _answered(root, tool, **arguments):
    """The command's result, or the refusal that the caller got."""
    try:
        return _owner(root, tool, **arguments)
    except OpError as refusal:
        return refusal


def _job(root, run_id):
    return _answered(root, "maintain_memory", mode=maintenance_jobs.MODE_STATUS, run_id=run_id)


def _ended(root, run_id):
    """The job once it is no longer running."""
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while (job := _owner(root, "maintain_memory", mode=maintenance_jobs.MODE_STATUS, run_id=run_id))[
        "state"
    ] == maintenance_jobs.RUNNING:
        assert time.monotonic() < deadline, f"the job did not end: {job}"
        time.sleep(0.05)
    return job


def _run_previewed_job(root, mode):
    """Preview ``mode`` and run the previewed plan, each as a maintenance job; the job that wrote, once ended."""
    preview = _owner(root, "maintain_memory", mode=mode, dry_run=True)
    planned = _ended(root, preview["run_id"])
    assert planned["state"] == maintenance_jobs.COMPLETED, planned
    started = _owner(
        root, "maintain_memory", mode=mode, dry_run=False,
        plan_id=planned["receipt"]["result"]["plan_id"], why="run the previewed plan",
    )
    return _ended(root, started["run_id"])


def test_each_maintenance_job_writes_through_the_store_thread_in_a_store_mode_vault(stored):  # noqa: F811
    """Each job's holds write on the store thread while its leaf runs beside it: a hold that left
    a write, or a connection that it opened, on the wrong thread fails the job."""
    modes = sorted(maintenance_jobs.JOB_MODES - {_NEEDS_AN_ORIGINAL_POOL, _PREVIEWS_SYNCHRONOUSLY})
    with store_thread(stored):
        ended = {mode: _run_previewed_job(stored, mode) for mode in modes}

    assert {mode: (job["state"], job["error_code"]) for mode, job in ended.items()} == dict.fromkeys(
        modes, (maintenance_jobs.COMPLETED, None)
    )
    # This vault gives these two jobs pages to write, so their holds ran on the store thread.
    assert all(ended[mode]["receipt"]["committed"] > 0 for mode in ("backfill-ids", "fix"))


def test_a_job_beside_the_store_thread_still_refuses_a_vault_with_a_view_that_the_store_withholds(
    stored, monkeypatch  # noqa: F811
):
    """The store thread's writer proves every collection view fully released before a whole-vault
    job serves the owner. A leaf that skipped that proof beside the store thread would reconcile
    over the view of a record that the owner deleted."""
    # The tombstone set holds the stored spelling of each reference, as lifecycle builds it.
    withdrawn = context_refs.stored(collections.record_ref(CID, KEY))
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: frozenset({withdrawn}))
    with store_thread(stored):
        ended = _run_previewed_job(stored, "reconcile")

    assert (ended["state"], ended["error_code"]) == (maintenance_jobs.COMPLETED, None), ended
    refusal = ended["receipt"]["result"]
    assert (refusal.get("available"), refusal.get("reason")) == (False, "audience_restricted"), refusal


def test_a_reconcile_job_in_a_store_mode_vault_leaves_the_store_thread_to_other_requests(
    stored, monkeypatch  # noqa: F811
):
    first, second = "units", "embeddings"
    armed = threading.Event()
    reached = {first: threading.Event(), second: threading.Event()}
    proceed = {first: threading.Event(), second: threading.Event()}
    real_checkpoint = maintenance_jobs.checkpoint

    def pausing_checkpoint(phase, *args, **kwargs):
        if armed.is_set() and maintenance_jobs.current_run_id() and phase in reached:
            reached[phase].set()
            proceed[phase].wait(_PAUSE_SECONDS)
        return real_checkpoint(phase, *args, **kwargs)

    real_deadline = writer_lease.acknowledgement_budget_deadline

    def job_acknowledgement_deadline(entry=None):
        deadline = real_deadline(entry)
        if maintenance_jobs.current_run_id() is None:
            return deadline
        return min(deadline, (time.monotonic() if entry is None else entry) + _JOB_ACKNOWLEDGEMENT_SECONDS)

    monkeypatch.setattr(maintenance_jobs, "checkpoint", pausing_checkpoint)
    monkeypatch.setattr(writer_lease, "acknowledgement_budget_deadline", job_acknowledgement_deadline)
    answers: dict[str, object] = {}
    with store_thread(stored):
        preview = _owner(stored, "maintain_memory", mode="reconcile", dry_run=True)
        plan_id = _ended(stored, preview["run_id"])["receipt"]["result"]["plan_id"]
        armed.set()
        started = _owner(
            stored, "maintain_memory", mode="reconcile", dry_run=False, plan_id=plan_id, why="heal drift"
        )
        try:
            assert reached[first].wait(_DEADLINE_SECONDS)
            answers["append"] = _answered(
                stored, "record_memory", action="append", collection=CID,
                item={"title": "Appended during the job"}, why="a record write during the job",
            )
            answers["records query"] = _answered(stored, "record_memory", action="query", collection=CID)
            answers["plan query"] = _answered(stored, "plan_memory", action="query", collection=OTHER)
            answers["job at the first pause"] = _job(stored, started["run_id"])
            proceed[first].set()
            assert reached[second].wait(_DEADLINE_SECONDS)
            answers["job at the second pause"] = _job(stored, started["run_id"])
            asked = time.monotonic()
            answers["cancel"] = _answered(
                stored, "maintain_memory", mode=maintenance_jobs.MODE_CANCEL,
                run_id=started["run_id"], why="stop the job",
            )
            cancel_seconds = time.monotonic() - asked
        finally:
            for event in proceed.values():
                event.set()
        ended = _ended(stored, started["run_id"])

    refused = {name: answer.code for name, answer in answers.items() if isinstance(answer, OpError)}
    assert refused == {}
    assert answers["append"]["outcome"] == "committed"
    assert "Appended during the job" in [row["title"] for row in answers["records query"]["rows"]]
    assert "rows" in answers["plan query"]
    # The job's record while its leaf is paused, then after the cancel stopped it.
    assert [answers[f"job at the {pause} pause"]["state"] for pause in ("first", "second")] == [
        maintenance_jobs.RUNNING, maintenance_jobs.RUNNING,
    ]
    assert answers["cancel"]["cancel_requested"] is True
    assert cancel_seconds < 1.0
    assert (ended["state"], ended["error_code"]) == (maintenance_jobs.CANCELLED, maintenance_jobs.CANCEL_CODE)
