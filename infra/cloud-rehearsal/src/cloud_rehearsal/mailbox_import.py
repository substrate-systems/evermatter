"""Measure the cell volume while the Home import path files an invented mailbox."""

from __future__ import annotations

import asyncio
import hashlib
import mailbox
import random
import struct
import subprocess
import time
import zlib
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
    DRAIN_POLLS,
    DRAIN_SECONDS,
    IMPORT_JOB_PHASE,
    IMPORT_JOB_SAMPLE_SECONDS,
    SAMPLE_SECONDS,
    Agent,
    Sampler,
    exec_json,
    is_drained,
    volume_state,
)
from .large_import_fixture import GIB
from .mcp_client import TenantClient
from .report import StepFailure, StepRecord
from .shell import CommandFailed

if TYPE_CHECKING:
    from .home_import import HomeImportPlan
    from .scenarios import Context

MESSAGES = 1000
#: Mail is mostly short text, and a few attachments hold most of its bytes. Message text decides how long the
#: cell indexes, so a fixture of long text would measure the index queue and not the mailbox.
WORDS = ("harbour", "ledger", "orchard", "signal", "timber", "window", "copper", "meadow", "engine", "letter",
         "valley", "kitchen", "compass", "ribbon", "station", "garden", "lantern", "bridge", "market", "winter")
WORDS_PER_MESSAGE = (40, 400)
#: The importer gives a photo a Source and an original of its own, so each one takes space twice, as in real mail.
PHOTO_EVERY = 5
PHOTO_SIDE = 288  # about 250 kB, because noise does not compress
FILING_TIMEOUT = 1800
INDEX_OBSERVATION_SECONDS = 75 * 60

# Open the store directly in read-only mode so the probe never starts a second writer lease.
# An unread store supplies no queue counts.
INDEX_OBSERVATION = """import contextlib, json, sqlite3
from pathlib import Path
from evermatter import deferred_index

vault = Path('/data/vault')
tables = deferred_index._QUEUE_TABLES
path = deferred_index.store_path(vault)
with contextlib.closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=1)) as conn:
    conn.execute('BEGIN')
    # The store owns these table names. No name or value comes from the fixture.
    counts = {name: conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
              for name, table in tables.items()}
    counts['graph_rebuild'] = int(conn.execute('SELECT 1 FROM maintenance_state WHERE key = ?',
        (deferred_index._GRAPH_FULL_REBUILD_KEY,)).fetchone() is not None)
    retries = {code: {'count': count, 'max_attempts': maximum} for code, count, maximum in conn.execute(
        f'SELECT failure_code, count(*), max(attempt_count) FROM {tables["semantic"]} '
        'WHERE retry_revision = revision AND failure_code IS NOT NULL GROUP BY failure_code')}
print(json.dumps({'counts': counts, 'semantic_retries': retries}))
"""


async def observe_index(ctx: Context, *, deadline: float | None) -> dict:
    """Keep the queue history for the same interval that the disk sampler observes."""
    started = time.monotonic()
    stop_at = started + INDEX_OBSERVATION_SECONDS
    if deadline is not None:
        stop_at = min(stop_at, deadline)
    observations = []
    last_counts = None
    state = "timed_out"
    while time.monotonic() < stop_at:
        try:
            observation = await asyncio.to_thread(exec_json, ctx, INDEX_OBSERVATION, attempts=1)
        except (CommandFailed, StepFailure, ValueError, subprocess.TimeoutExpired) as error:
            observation = {"counts": {"unread": None}, "read_error": str(error)[:300]}
        now = time.monotonic()
        observations.append({"at_seconds": round(now - started, 1), **observation})
        last_counts = observation["counts"]
        if now >= stop_at:
            break
        recent_counts = [reading["counts"] for reading in observations[-DRAIN_POLLS:]]
        if is_drained(recent_counts):
            state = "drained"
            break
        await asyncio.sleep(min(DRAIN_SECONDS, stop_at - now))
    return {"state": state, "seconds": round(time.monotonic() - started, 1), "polls": len(observations),
            "budget_seconds": round(max(0.0, stop_at - started), 1),
            "last_counts": last_counts, "observations": observations}


def noise_png(source: random.Random) -> bytes:
    """A valid photo of invented noise."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + source.randbytes(PHOTO_SIDE * 3) for _ in range(PHOTO_SIDE))
    header = struct.pack(">IIBBBBB", PHOTO_SIDE, PHOTO_SIDE, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, 0))
            + chunk(b"IEND", b""))


def write_mailbox(path: Path, count: int) -> dict[str, int | str]:
    """Write one deterministic fixture without holding the archive in memory."""
    box = mailbox.mbox(path)
    photos = 0
    try:
        for number in range(1, count + 1):
            message = EmailMessage()
            message.set_unixfrom("From sender@example.invalid Thu Jan  1 00:00:00 2026")
            message["From"] = "sender@example.invalid"
            message["To"] = "recipient@example.invalid"
            message["Date"] = "Thu, 01 Jan 2026 00:00:00 +0000"
            message["Message-ID"] = f"<rehearsal-{number}@example.invalid>"
            message["Subject"] = f"Volume rehearsal message {number}"
            invented = random.Random(number)
            text = " ".join(invented.choices(WORDS, k=invented.randint(*WORDS_PER_MESSAGE)))
            message.set_content(f"Message {number}\n\n{text}\n")
            if number % PHOTO_EVERY == 0:
                photos += 1
                message.add_attachment(noise_png(invented), maintype="image", subtype="png",
                                       filename=f"invented-{number}.png")
                message.set_boundary(f"invented-boundary-{number}")  # a random one would change the fixture's hash
            box.add(message)
        box.flush()
    finally:
        box.close()
    with path.open("rb") as handle:
        return {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
                "messages": count, "photos": photos}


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
        items = MESSAGES + out["fixture"]["photos"]
        expected = {"filed": items + 1, "failed": 0, "remaining": 0, "skipped_duplicates": 0, "left_out": 0}
        if ((out.get("filing_view") or {}).get("state") != "done"
                or any(progress.get(key) != value for key, value in expected.items())):
            problems.append(f"the cell did not file the mailbox and all {items} messages and photos: {progress}")
        else:
            sampler.rows.append(await asyncio.to_thread(sampler.read))
            sampler.label = "indexing"
            out["index_queues"] = await observe_index(ctx, deadline=plan.mailbox_deadline)
            sampler.rows.append(await asyncio.to_thread(sampler.read))
            if out["index_queues"]["state"] != "drained":
                problems.append("the index queues did not drain before the rehearsal deadline")
        problems.extend(check_no_client_file_call(list(agent.stats()["calls"])))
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
    try:
        async with asyncio.timeout(60):
            after = await volume_state(ctx)
    except (CommandFailed, StepFailure, TimeoutError, ValueError, subprocess.TimeoutExpired) as error:
        problems.append(f"the final cell volume could not be verified: {type(error).__name__}")
    else:
        if after != before:
            problems.append("the cell volume changed during the rehearsal")
    out["verdict"] = FAIL if problems else PASS
