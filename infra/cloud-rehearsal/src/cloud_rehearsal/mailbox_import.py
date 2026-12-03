"""Measure the cell volume while the Home import path files an invented mailbox."""

from __future__ import annotations

import asyncio
import hashlib
import mailbox
import time
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING

from cellctl.imports import job_name

from .home_import import (
    FAIL,
    PASS,
    POLL_SECONDS,
    REGISTER_TIMEOUT_S,
    check_no_client_file_call,
    read_filing,
    restart_cell,
    send_fixture,
)
from .large_import import (
    IMPORT_JOB_PHASE,
    IMPORT_JOB_SAMPLE_SECONDS,
    SAMPLE_SECONDS,
    Agent,
    Sampler,
    volume_state,
    wait_index,
)
from .large_import_fixture import GIB
from .mcp_client import TenantClient
from .report import StepFailure, StepRecord

if TYPE_CHECKING:
    from .home_import import HomeImportPlan
    from .scenarios import Context

MESSAGES = 1000
MESSAGE_BODY = "An invented mailbox message for the cell volume rehearsal.\n" * 1152
FILING_TIMEOUT = 1800


def write_mailbox(path: Path, count: int) -> dict[str, int | str]:
    """Write one deterministic fixture without holding the archive in memory."""
    box = mailbox.mbox(path)
    try:
        for number in range(1, count + 1):
            message = EmailMessage()
            message.set_unixfrom("From sender@example.invalid Thu Jan  1 00:00:00 2026")
            message["From"] = "sender@example.invalid"
            message["To"] = "recipient@example.invalid"
            message["Date"] = "Thu, 01 Jan 2026 00:00:00 +0000"
            message["Message-ID"] = f"<rehearsal-{number}@example.invalid>"
            message["Subject"] = f"Volume rehearsal message {number}"
            message.set_content(f"Message {number}\n\n{MESSAGE_BODY}")
            box.add(message)
        box.flush()
    finally:
        box.close()
    with path.open("rb") as handle:
        return {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
                "messages": count}


async def run_mailbox_import(ctx: Context, plan: HomeImportPlan, volume_gib: int) -> None:
    from .scenarios import first_session

    out = ctx.report.stages["home_import"]
    out.update(mode="mailbox", verdict=None, findings=[])
    folder = plan.root / "mailbox"
    folder.mkdir(parents=True)
    out["fixture"] = await asyncio.to_thread(write_mailbox, folder / "archive.mbox", MESSAGES)
    before = out["volume_before"] = await volume_state(ctx)
    if (before["pvc_storage_class"] != ctx.report.stages["platform"]["cell_class"]
            or before["pvc_request_bytes"] != volume_gib * GIB):
        raise StepFailure("the mailbox rehearsal did not get its dedicated cell volume")

    sampler = Sampler(ctx, sample_import_job=True)
    sampler.label = "baseline"
    baseline = await asyncio.to_thread(sampler.read)
    sampler.rows.append(baseline)
    if baseline.get("volume_used") is None:
        raise StepFailure("the cell volume could not be read before the import")
    sampler.label = IMPORT_JOB_PHASE
    task = asyncio.create_task(sampler.run())
    problems = out["findings"]
    try:
        import_id = out["import_id"] = await send_fixture(ctx, plan, folder, out)
        sampler.label = "staged"
        sampler.rows.append(await asyncio.to_thread(sampler.read))
        sampler.label = "filing"
        client = ctx.a.client = TenantClient(ctx.resolver, ctx.browser, ctx.a.session, ctx.substrate.redirect_uri)
        await first_session(client, StepRecord(0, "mailbox_import"))
        agent = Agent(client)
        out["restart_to_register"] = await restart_cell(ctx)
        started = time.monotonic()
        while time.monotonic() - started < FILING_TIMEOUT:
            view = out["filing_view"] = await read_filing(agent, import_id)
            if view.get("state") == "done":
                break
            if view.get("state") == "unknown" and time.monotonic() - started > REGISTER_TIMEOUT_S:
                break
            await asyncio.sleep(POLL_SECONDS)
        progress = (out.get("filing_view") or {}).get("progress") or {}
        expected = {"filed": MESSAGES + 1, "failed": 0, "remaining": 0, "skipped_duplicates": 0, "left_out": 0}
        if ((out.get("filing_view") or {}).get("state") != "done"
                or any(progress.get(key) != value for key, value in expected.items())):
            problems.append(f"the cell did not file the mailbox and all {MESSAGES} messages: {progress}")
        else:
            sampler.rows.append(await asyncio.to_thread(sampler.read))
            sampler.label = "indexing"
            out["index_queues"] = await wait_index(ctx)
            sampler.rows.append(await asyncio.to_thread(sampler.read))
            if out["index_queues"]["state"] != "drained":
                problems.append("the index queues did not drain before the rehearsal deadline")
        problems.extend(check_no_client_file_call(list(agent.stats()["calls"])))
        if await volume_state(ctx) != before:
            problems.append("the cell volume changed during the rehearsal")
    finally:
        await sampler.stop(task)
        samples = sorted(sampler.rows, key=lambda row: row["at"])
        expected_job = job_name(out["import_id"], "import") if out.get("import_id") else None
        covered = [row for row in samples if row.get("volume_used") is not None and (
            row["label"] != IMPORT_JOB_PHASE or row.get("import_job") == expected_job)]
        usage = [row["volume_used"] for row in covered if row["label"] != "baseline"]
        maximum = max(usage, default=None)
        peak = out["volume_peak"] = {
            "source": "statvfs(/data) in the runtime and import Job; sampled lower bound",
            "delay_between_samples_seconds": {"import_job": IMPORT_JOB_SAMPLE_SECONDS, "runtime": SAMPLE_SECONDS},
            "baseline_used_bytes": baseline["volume_used"],
            "max_observed_used_bytes": maximum,
            "samples": [{key: value for key, value in row.items() if key in (
                "at", "label", "volume_reader", "import_job", "volume_used", "volume_total", "cell_error", "job_error")}
                for row in samples],
        }
        peak["max_observed_increase_bytes"] = maximum - baseline["volume_used"] if maximum is not None else None
        if maximum is not None and maximum <= baseline["volume_used"]:
            problems.append("the samples show no increase over the pre-import volume reading")
        total = baseline["volume_total"]
        if any(row["volume_total"] != total for row in covered):
            problems.append("the filesystem size changed between volume readings")
        phases = [IMPORT_JOB_PHASE, "staged", "filing"]
        if "index_queues" in out:
            phases.append("indexing")
        for phase in phases:
            if not any(row["label"] == phase for row in covered):
                problems.append(f"the cell volume was unreadable throughout {phase}")
    out["verdict"] = FAIL if problems else PASS
