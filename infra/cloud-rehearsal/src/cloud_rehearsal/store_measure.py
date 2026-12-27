"""`exomem-cloud-rehearsal store-mode-measure`: the measurement behind the store-on-Cloud go/no-go gates.

Three jobs, each one workflow job on a GitHub-hosted runner:

- **A, pairing (G2):** main A and main B run the main image in file mode, and the store arm runs the branch
  image after cell-init migrates it. Each round waits until all three arms are quiescent, writes one page to
  each in rotating order, and records each write's latency and its cgroup CPU through quiescence. Then reads
  interleave across the arms while each takes writes at 5 a minute and a page written beside it for its sweep.
- **B, backup, restore and idle (G3, G5, G6):** file A, file B and a store arm on the branch image. The file
  arm and the store arm take hot-clone backups after 1, 10 and 150 writes; five idle windows measure the three
  cells' CPU; the product's `cell-restore` restores the store arm's last hot clone into a new claim, which must
  serve the last acknowledged page and row, show a fence generation equal to its marker's and commit a write.
- **C, time and memory (G1 inputs, G7):** cell-init's migration and rollback, each to Ready, at the chart's
  CPU limit on the full vault and at 125m on a small one; then the export pause's drain and the operator
  preparer under their Job limits.

Every phase has the plan's budget. A phase that spends it stops and fails the job's own budget check, so a
slow job never reaches the workflow's timeout. The report holds every measured figure and leaves the job only
as `age` ciphertext to the dispatch's recipient. The log and the step summary carry verdicts only.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import os
import random
import re
import secrets
import shlex
import shutil
import tempfile
import time
import traceback
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from cellctl.export_layout import ARCHIVE_BOUND, PAUSE, staging_claim_name
from cellctl.imports import ImportRow
from cellctl.manifests import (
    BackupRetention,
    render_backup_job,
    render_export_job,
    render_import_job,
    render_restore_job,
)
from markdown_it import MarkdownIt
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from . import build, images, tls
from . import store_measure_gates as gates
from .mcp_client import MeasuredSession, ToolResult
from .shell import run, wait_for
from .store_measure_docker import (
    ARM_ENV,
    PAIRED_ARM_ENV,
    Arm,
    Docker,
    Volumes,
    cpu_fraction,
    du_bytes,
    memory_bytes,
    queues_empty,
    run_failed,
    run_wrapped,
    translate,
)

SCHEMA = "exomem-store-mode-measure-report-v1"
#: Phase budgets in minutes, in the order each job runs them (store-on-Cloud plan, section 4). The vault
#: phases, and job C's full-size cell-init phase, are above the plan's: at the load target, an arm's catalogue
#: build and each new process's start work outlast the plan's vault phases before the arm is quiescent. Job B: the plan's five idle windows of three minutes fill its 15-minute
#: idle budget exactly, so the idle phase takes one more minute from the stack phase, which has no cluster here.
BUDGETS: dict[str, dict[str, float]] = {
    "a": {"stack_and_builds": 45, "vault_copies": 40, "write_pairs": 45, "reads_under_load": 15},
    "b": {"stack": 39, "build": 10, "vault_and_migration": 40, "backup_ladder": 30, "idle_windows": 16,
          "restore": 15},
    "c": {"stack": 35, "build": 10, "vault": 25, "cell_init_full": 30, "cell_init_125m": 15, "job_memory": 20},
}
LATENCY_CONTRACT = images.REPO_ROOT / "src/evermatter/request_latency_contract.json"
HOLD_BAR = "governed-write-hold"
HOLD_SOURCE = "store arm mutation journal (logs/mutations.jsonl), boundary_hold_ms of the write pairs' window"
FIRST_READ_BAR = "store-load-owner-first-read"
LATER_READ_BAR = "store-load-caller-later-read"
OPERATOR_EXPORT_RUNBOOK = images.REPO_ROOT / "docs/runbooks/cloud-operator-export.md"
#: The load target's shape (make-vault-store-canonical tasks.md): 20,000 pages and about 120,000 edges, with
#: 10,000 pages linking to one page. Six links a page give the edges; two Sources cited in turn give the hub.
LINKS_PER_PAGE = 6
HUB_SOURCES = 2
# An arm is quiescent when its queues are empty and its cgroup uses less CPU than this over a second. The
# chart's idle figure is 14-28m (values.yaml, cellResources); a sweep, projection or derivation runs far above.
QUIET_MILLICORES = 60.0
QUIET_SAMPLE_SECONDS = 1.0
#: Plan §4, job A: each arm takes writes at 5 a minute while the reads run, and the sweeps run live.
LOAD_WRITE_SECONDS = 12.0
SWEEP_DROP_SECONDS = 60.0
# A recipient is an age X25519 public key: `age1` and 58 bech32 characters. A format check only.
RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
CELL_DIRECTORY_CLAIM = "rehearsal-clone"
ROW_COLLECTION = "Restore checks"
ROW_ACKNOWLEDGE_SECONDS = 120
#: Each job's arm environment. Job C pairs no arms: it times cell-init and the Jobs, so it keeps embeddings on.
JOB_ARM_ENV: dict[str, Mapping[str, str]] = {"a": PAIRED_ARM_ENV, "b": PAIRED_ARM_ENV, "c": ARM_ENV}


@dataclass
class Settings:
    job: str
    recipient: str
    report: Path
    workdir: Path
    pages: int = 20_000
    small_pages: int = 2_000
    rounds: int = 300
    read_seconds: float = 600
    ladder: tuple[int, ...] = (1, 10, 150)
    idle_windows: int = 5
    idle_window_seconds: float = 180
    main_image: str | None = None
    branch_image: str | None = None
    main_source: Path | None = None
    run_id: str = field(default_factory=lambda: secrets.token_hex(4))


@dataclass
class Job:
    settings: Settings
    docker: Docker
    clock: gates.PhaseClock
    report: dict[str, Any] = field(default_factory=dict)
    arms: list[Arm] = field(default_factory=list)

    def log(self, message: str) -> None:
        # Phase names and verdicts only: a measured figure never reaches the log.
        print(f"store-mode-measure job {self.settings.job.upper()}: {message}", flush=True)

    @contextlib.contextmanager
    def phase(self, name: str):
        self.log(f"phase {name} started")
        try:
            with self.clock.phase(name) as phase:
                yield phase
        finally:
            run = self.clock.runs.get(name)
            self.log(f"phase {name}: {'overrun' if run is not None and run.overran else 'ended'}")

    def arm(self, label: str, image: str, **kwargs: Any) -> Arm:
        arm = Arm(self.docker, label, image, env=dict(JOB_ARM_ENV[self.settings.job]), **kwargs)
        self.arms.append(arm)
        return arm


def contract_bar(bar_id: str) -> dict[str, Any]:
    """A bar of the request-latency contract, which holds every latency budget once."""

    bars = json.loads(LATENCY_CONTRACT.read_text(encoding="utf-8"))["bars"]
    return next(bar for bar in bars if bar["id"] == bar_id)


# --- images -------------------------------------------------------------------------------------------------


def branch_image(job: Job) -> str:
    """This checkout's cell image with the Cloud store capability released."""

    settings = job.settings
    base = settings.branch_image
    if base is None:
        base = f"{build.CELL_REPOSITORY}:{settings.run_id}-branch"
        build.build_cell_image(base, labels=_image_labels(job))
    tag = f"{build.CELL_REPOSITORY}:{settings.run_id}-branch-store-cloud"
    build.release_store_cloud(settings.run_id, settings.workdir, base, tag)
    return tag


def main_image(job: Job) -> str:
    settings = job.settings
    if settings.main_image is not None:
        return settings.main_image
    if settings.main_source is None:
        raise ValueError("job A needs --main-image or --main-source")
    tag = f"{build.CELL_REPOSITORY}:{settings.run_id}-main"
    build.build_cell_image(tag, labels=_image_labels(job), source=settings.main_source)
    return tag


def _image_labels(job: Job) -> list[str]:
    from .infra import docker_labels

    return docker_labels(job.settings.run_id, image=True)


# --- the cell's MCP endpoint --------------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def mcp(arm: Arm) -> AsyncIterator[MeasuredSession]:
    """One session on the arm's own bearer, kept for a phase, as a connector keeps its connection."""

    headers = {"Authorization": f"Bearer {arm.token}"}
    async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(120.0)) as http, \
            streamable_http_client(arm.url, http_client=http) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield MeasuredSession(session, initialize_seconds=0.0)


def note(label: str, index: int) -> dict[str, str]:
    title = f"Measured write {label} {index:05d} {secrets.token_hex(3)}"
    body = (f"# {title}\n\nA page written by the store-mode measurement, sized like a short note, with prose "
            "for the lexical index and a few observations for the derived rows.\n\n## Observations\n\n"
            + "".join(f"- [measure] observation {item} of write {index} #measure\n" for item in range(4)))
    return {"title": title, "content": body}


async def write(session: MeasuredSession, label: str, index: int) -> tuple[float | None, str | None]:
    """One governed write: its latency, or None and the error code it was refused with."""

    result: ToolResult = await session.governed_write(note(label, index))
    if result.is_error or result.error_code is not None:
        return None, result.error_code or "TOOL_ERROR"
    return result.seconds * 1000, None


# --- quiescence -----------------------------------------------------------------------------------------------


def busy_reasons(state: Mapping[str, Any], millicores: float) -> list[str]:
    """What keeps an arm from being quiet: `queues` (projection, derivation or index work), `cpu`, both or none."""

    return [*(["queues"] if not queues_empty(state) else []), *(["cpu"] if millicores >= QUIET_MILLICORES else [])]


def quiet_round(arms: Sequence[Arm]) -> dict[str, list[str]]:
    """Each arm's busy reasons over one sampled second; every list empty means all arms are quiet."""

    before = {arm.label: arm.cpu_usec() for arm in arms}
    started = time.monotonic()
    states = {arm.label: arm.probe.ask({"op": "state"}) for arm in arms}
    time.sleep(max(0.0, QUIET_SAMPLE_SECONDS - (time.monotonic() - started)))
    after = {arm.label: arm.cpu_usec() for arm in arms}
    rates = cpu_fraction(before, after, time.monotonic() - started)
    return {arm.label: busy_reasons(states[arm.label], rates[arm.label]) for arm in arms}


def wait_quiescent(arms: Sequence[Arm], phase: gates.PhaseRun, record: dict[str, Any] | None = None) -> None:
    """Until every arm has an empty projection queue, no pending derivation or index work, and no busy CPU.

    `record` adds up the waits' seconds and, per arm and reason, the sampled rounds the arm was busy, so that a
    report names the arm and the condition that held a phase, also when the wait spends the phase's budget.
    """

    record = {} if record is None else record
    busy = record.setdefault("busy_rounds", {})
    started = time.monotonic()
    try:
        while True:
            reasons = quiet_round(arms)
            record["rounds"] = record.get("rounds", 0) + 1
            for label, found in reasons.items():
                counts = busy.setdefault(label, {"queues": 0, "cpu": 0})
                for reason in found:
                    counts[reason] += 1
            if not any(reasons.values()):
                return
            phase.check()
    finally:
        record["seconds"] = record.get("seconds", 0.0) + time.monotonic() - started


def quiescence(job: Job, phase: str) -> dict[str, Any]:
    """The report's record of a phase's quiescence waits."""

    return job.report.setdefault("quiescence", {}).setdefault(phase, {})


# --- shared setup ---------------------------------------------------------------------------------------------


def restore_point_id() -> str:
    """A key's id: the restore point's restic snapshot id. cell-init checks its format and consumes it once;
    the restore point itself is cellctl's, outside this measurement."""

    return secrets.token_hex(32)


def seeded_volume(job: Job, image: str, pages: int, phase: gates.PhaseRun, *, label: str) -> Arm:
    """A cell whose vault holds the synthetic pages, started once so that every index is built, then stopped."""

    seed = job.arm(label, image)
    seed.init(timeout=phase.remaining())  # cell-init creates the vault the pages then go into
    record = job.report.setdefault("vaults", {})[label] = seed.seed(pages, links=LINKS_PER_PAGE, sources=HUB_SOURCES)
    started = time.monotonic()
    record["start"] = start_measured(job, seed, phase)
    wait_quiescent([seed], phase, record.setdefault("quiescence", {}))
    # The first start builds every index (dense recall is off in every arm): the vault's one-time cost.
    record["seconds_to_quiescent"] = time.monotonic() - started
    seed.stop()
    return seed


def copy_arm(job: Job, seed: Arm, label: str, image: str, **kwargs: Any) -> Arm:
    """A new claim holding the seed's volume, for the same cell."""

    arm = job.arm(label, image, cell_id=seed.cell_id, token=seed.token, backup_password=seed.backup_password,
                  **kwargs)
    seed.copy_to(arm.data)
    return arm


def start_measured(job: Job, arm: Arm, phase: gates.PhaseRun, *, key: tuple[str, str] | None = None) -> dict:
    started = arm.start(key=key, ready_timeout=phase.remaining())
    started.pop("init_output", None)  # the cell's own output; diagnostics stay out of the report
    return started


# --- job A ----------------------------------------------------------------------------------------------------


async def job_a(job: Job) -> dict[str, Any]:
    settings, report = job.settings, job.report
    with job.phase("stack_and_builds"):
        main, branch = main_image(job), branch_image(job)
    with job.phase("vault_copies") as phase:
        seed = seeded_volume(job, main, settings.pages, phase, label="seed")
        main_a, main_b = copy_arm(job, seed, "main-a", main), copy_arm(job, seed, "main-b", main)
        store = copy_arm(job, seed, "store", branch)
        seed.docker.remove_volume(seed.data)
        report["starts"] = {"main_a": start_measured(job, main_a, phase), "main_b": start_measured(job, main_b, phase),
                            "store": start_measured(job, store, phase, key=("migrate", restore_point_id()))}
        arms = [main_a, main_b, store]
        wait_quiescent(arms, phase, quiescence(job, "vault_copies"))
    series = {arm.label: {"latency_ms": [], "cpu_usec": [], "errors": []} for arm in arms}
    with job.phase("write_pairs") as phase:
        since = dt.datetime.now(dt.UTC)
        async with contextlib.AsyncExitStack() as stack:
            sessions = {arm.label: await stack.enter_async_context(mcp(arm)) for arm in arms}
            for index in range(settings.rounds):
                phase.check()
                order = arms[index % 3:] + arms[: index % 3]
                before = {arm.label: arm.cpu_usec() for arm in arms}
                for arm in order:
                    latency, error = await write(sessions[arm.label], arm.label, index)
                    series[arm.label]["latency_ms"].append(latency)
                    if error is not None:
                        series[arm.label]["errors"].append(error)
                wait_quiescent(arms, phase, quiescence(job, "write_pairs"))
                after = {arm.label: arm.cpu_usec() for arm in arms}
                for arm in arms:
                    series[arm.label]["cpu_usec"].append(after[arm.label] - before[arm.label])
        until = dt.datetime.now(dt.UTC)
        holds = store.probe.ask({"op": "holds"})
    report["write_pairs"] = series
    report["store_holds_ms"] = gates.holds_in_window(holds["holds"], since, until) if "holds" in holds else None
    with job.phase("reads_under_load") as phase:
        report["reads"] = await reads_under_load(job, arms, phase)
    return g2(report)


async def reads_under_load(job: Job, arms: Sequence[Arm], phase: gates.PhaseRun) -> dict[str, Any]:
    """Reads interleaved across the arms, each arm taking writes at 5 a minute and a page beside it a minute.

    Each query is read once by every arm before the next; a query's first read by an arm is its first read
    after the warm-up, and every later pass gives later reads. Pairs of reads share their query and pass.
    """

    rng = random.Random(7)
    queries = [f"Note {rng.randrange(job.settings.pages)} about topic" for _ in range(200)]
    reads = {arm.label: {"first_ms": [], "later_ms": [], "errors": []} for arm in arms}
    deadline = time.monotonic() + min(job.settings.read_seconds, phase.remaining() - 60)
    next_write = next_drop = time.monotonic()
    writes = 0
    async with contextlib.AsyncExitStack() as stack:
        sessions = {arm.label: await stack.enter_async_context(mcp(arm)) for arm in arms}
        index = 0
        while time.monotonic() < deadline:
            phase.check()
            if time.monotonic() >= next_write:
                for arm in arms:
                    await write(sessions[arm.label], f"{arm.label}-load", writes)
                writes, next_write = writes + 1, next_write + LOAD_WRITE_SECONDS
            if time.monotonic() >= next_drop:
                for arm in arms:
                    arm.probe.ask({"op": "drop", "stem": f"beside-{arm.label}-{index}"})
                next_drop += SWEEP_DROP_SECONDS
            query, later = queries[index % len(queries)], index >= len(queries)
            order = arms[index % 3:] + arms[: index % 3]
            for arm in order:
                started = time.perf_counter()
                result = await sessions[arm.label].call("search_memory", {"query": query})
                elapsed = (time.perf_counter() - started) * 1000
                failed = result.is_error or result.error_code is not None
                reads[arm.label]["later_ms" if later else "first_ms"].append(None if failed else elapsed)
                if failed:
                    reads[arm.label]["errors"].append(result.error_code or "TOOL_ERROR")
            index += 1
    return {"queries_read": index, "load_writes_per_arm": writes, "arms": reads}


def g2(report: Mapping[str, Any]) -> dict[str, Any]:
    pairs = report["write_pairs"]
    checks: dict[str, Any] = {}
    for measure in ("latency_ms", "cpu_usec"):
        kept = gates.complete_rounds({arm: pairs[arm][measure] for arm in ("store", "main-a", "main-b")})
        checks[f"write_{measure}"] = gates.aa_rule(kept["store"], kept["main-a"], kept["main-b"])
    if pairs["store"]["errors"] and not (pairs["main-a"]["errors"] or pairs["main-b"]["errors"]):
        checks["store_write_errors"] = {"verdict": gates.FAIL}
    # The store arm's mutation journal records each governed mutation's boundary hold, the population the
    # serving process's hold ring takes; the probe reads it from the arm's own log directory.
    holds = report.get("store_holds_ms")
    checks["store_hold"] = ({"verdict": gates.INCOMPLETE, "bar": HOLD_BAR, "reason": "the mutation journal was unreadable"}
                            if holds is None else gates.bar_verdict(holds, contract_bar(HOLD_BAR)))
    checks["store_hold"]["source"] = HOLD_SOURCE
    reads = report["reads"]["arms"]
    for series, bar in (("first_ms", FIRST_READ_BAR), ("later_ms", LATER_READ_BAR)):
        kept = gates.complete_rounds({arm: reads[arm][series] for arm in ("store", "main-a", "main-b")})
        checks[f"read_{series}_budget"] = gates.budget_with_old_debt(
            kept["store"], kept["main-a"], kept["main-b"], contract_bar(bar))
        checks[f"read_{series}_aa"] = gates.aa_rule(kept["store"], kept["main-a"], kept["main-b"])
    return {"G2": {"verdict": gates.combine([check["verdict"] if check["verdict"] != gates.OLD_DEBT else gates.PASS
                                              for check in checks.values()]),
                   "old_debt": [name for name, check in checks.items() if check["verdict"] == gates.OLD_DEBT],
                   "checks": checks}}


# --- job B ----------------------------------------------------------------------------------------------------


def classify(path: str) -> str:
    """A changed file's share of a backup: Markdown in the vault, the state directory's files, or other."""

    if path.startswith("/data/vault/") and path.endswith(".md"):
        return "markdown"
    if path.startswith("/data/host/"):
        return "state"
    return "other"


def changed_bytes(before: Mapping[str, Sequence[int]], after: Mapping[str, Sequence[int]]) -> dict[str, int]:
    """Bytes of the files that a clone holds new or changed since the previous clone, by class."""

    totals = {"markdown": 0, "state": 0, "other": 0}
    for path, (size, mtime) in after.items():
        if list(before.get(path, ())) != [size, mtime]:
            totals[classify(path)] += size
    return totals


def held(spec: Any, kind: str) -> Any:
    """The spec inside a hold that starts now: cellctl renders a backup or restore Job only inside one."""

    return replace(spec, hold_kind=kind, hold_started_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))


def backup(job: Job, arm: Arm, clone: str, repo: str, *, retention: BackupRetention,
           timeout: float) -> dict[str, Any]:
    """Run cellctl's backup Job over a hot clone against a local restic repository."""

    spec = held(arm.spec(), "backup")
    rendered = render_backup_job(spec, bucket_name="rehearsal", endpoint="https://objects.rehearsal.invalid",
                                 claim_name=CELL_DIRECTORY_CLAIM, retention=retention)
    pod = rendered["spec"]["template"]["spec"]
    flags, env, argv = translate(pod, pod["containers"][0], secrets_by_name=arm.secrets(spec),
                                 volumes=Volumes(claims={CELL_DIRECTORY_CLAIM: clone}),
                                 env_override={"RESTIC_REPOSITORY": "/repo"})
    outcome = run_wrapped(job.docker, job.docker.name(f"{arm.label}-backup"), arm.image, [*flags, "-v", f"{repo}:/repo"],
                          env, argv, timeout=timeout)
    if outcome["exit"] != 0:
        raise RuntimeError(f"the backup of {arm.label} exited {outcome['exit']}")
    # The Job's termination message: the snapshot id, then the used and total bytes and the census lines.
    snapshot = outcome["termination"].split()[0]
    return {"snapshot": snapshot, "seconds": outcome["seconds"]}


async def ladder(job: Job, arm: Arm, phase: gates.PhaseRun) -> dict[str, Any]:
    repo = job.docker.volume(f"{arm.label}-repo")
    arm.own(repo)
    clone = job.docker.volume(f"{arm.label}-clone")
    steps = []
    arm.clone(clone)
    listing = arm.listing(clone)
    empty_bytes = du_bytes(job.docker, arm.image, repo)
    # Pruning a previous snapshot can hide bytes that the new backup added.
    backup(job, arm, clone, repo, retention="none", timeout=phase.remaining())
    previous_bytes = du_bytes(job.docker, arm.image, repo)
    full_backup_bytes = previous_bytes - empty_bytes
    written = 0
    async with mcp(arm) as session:
        for writes in job.settings.ladder:
            for _ in range(writes):
                phase.check()
                await write(session, f"{arm.label}-ladder", written)
                written += 1
            wait_quiescent([arm], phase, quiescence(job, "backup_ladder"))
            job.docker.remove_volume(clone)
            clone = job.docker.volume(f"{arm.label}-clone")
            arm.clone(clone)
            new_listing = arm.listing(clone)
            taken = backup(job, arm, clone, repo, retention="none", timeout=phase.remaining())
            repository_bytes = du_bytes(job.docker, arm.image, repo)
            steps.append({"writes": writes, **taken, "added_bytes": repository_bytes - previous_bytes,
                          "changed_bytes": changed_bytes(listing, new_listing)})
            previous_bytes = repository_bytes
            listing = new_listing
    job.docker.remove_volume(clone)
    return {"full_backup_bytes": full_backup_bytes, "backups": steps, "repo": repo}


def markdown_share(steps: Sequence[Mapping[str, Any]]) -> float | None:
    changed = [step["changed_bytes"] for step in steps]
    total = sum(sum(value.values()) for value in changed)
    return None if total == 0 else sum(value["markdown"] for value in changed) / total


async def retried(call: Callable[[], Any], *, seconds: float = 120.0) -> ToolResult:
    """A call repeated while it is refused, up to `seconds`. A cell that has just started or that is cutting a
    hot clone refuses with a transient code such as COLLECTION_STORE_BUSY; the natural key makes a repeated
    row the same row."""

    deadline = time.monotonic() + seconds
    while True:
        result = await call()
        if (result.error_code is None and not result.is_error) or time.monotonic() > deadline:
            return result
        await asyncio.sleep(2.0)


async def row_found(session: MeasuredSession, marker: str) -> bool:
    listed = await session.call("query_records", {"collection": ROW_COLLECTION,
                                                  "filters": [{"column": "marker", "value": marker}]})
    return any(row.get("marker") == marker for row in listed.structured.get("rows") or [])


def refusal(result: ToolResult) -> str:
    return result.error_code or ("TOOL_ERROR" if result.is_error else "ok")


async def restore_check(job: Job, store: Arm, repo: str, phase: gates.PhaseRun) -> dict[str, Any]:
    """The last acknowledged page and row, a hot clone at once (commits may sit only in its WAL), the
    product's restore into a new claim, then the restored cell: page, row, fence generation and a write."""

    facts: dict[str, bool | None] = {"page": None, "row": None, "fence_equals_marker": None, "write": None}
    marker = f"restore-{secrets.token_hex(6)}"
    detail: dict[str, Any] = {}
    async with mcp(store) as session:
        # The marker stands in the body alone: a refusal can repeat the title that was asked for.
        title = f"Restore page {secrets.token_hex(6)}"
        page = await session.governed_write({
            "title": title, "content": f"# {title}\n\n## Observations\n\n- [measure] restore marker {marker} #measure\n"})
        page_path = page.structured.get("path")
        row = await retried(lambda: session.call("add_record", {
            "collection": ROW_COLLECTION, "item": {"marker": marker}, "new_collection": {"natural_key": ["marker"]},
            "why": "The store-mode measurement's restore check: the last acknowledged row before a hot clone."}))
        # A queued page or row is accepted, not yet acknowledged: it counts once a read on the source returns it.
        deadline = time.monotonic() + ROW_ACKNOWLEDGE_SECONDS
        page_acknowledged = False
        while page_path and not page.is_error and page.error_code is None and time.monotonic() < deadline:
            if marker in (await session.call("read_page", {"page": page_path})).text():
                page_acknowledged = True
                break
            await asyncio.sleep(1.0)
        deadline = time.monotonic() + ROW_ACKNOWLEDGE_SECONDS
        row_acknowledged = False
        while not row.is_error and row.error_code is None and time.monotonic() < deadline:
            if await row_found(session, marker):
                row_acknowledged = True
                break
            await asyncio.sleep(1.0)
    detail["acknowledged"] = {name: "ok" if seen else "not_visible" if refusal(saved) == "ok" else refusal(saved)
                              for name, saved, seen in (("page", page, page_acknowledged), ("row", row, row_acknowledged))}
    detail["page_state"] = page.structured.get("state")
    clone = job.docker.volume("store-final-clone")
    store.clone(clone)
    taken = backup(job, store, clone, repo, retention="hourly", timeout=phase.remaining())
    restored = job.arm("restored", store.image, cell_id=store.cell_id, token=store.token,
                       backup_password=store.backup_password)
    spec = held(restored.spec(), "restore")
    rendered = render_restore_job(spec, bucket_name="rehearsal", endpoint="https://objects.rehearsal.invalid",
                                  snapshot_id=taken["snapshot"])
    pod = rendered["spec"]["template"]["spec"]
    flags, env, argv = translate(pod, pod["containers"][0], secrets_by_name=restored.secrets(spec),
                                 volumes=Volumes(claims={spec.pvc_name: restored.data}),
                                 env_override={"RESTIC_REPOSITORY": "/repo"})
    outcome = run_wrapped(job.docker, job.docker.name("restore"), store.image, [*flags, "-v", f"{repo}:/repo"],
                          env, argv, timeout=phase.remaining())
    detail["restore_exit"] = outcome["exit"]
    if outcome["exit"] != 0:
        return {"facts": facts, "detail": detail}
    detail["start"] = start_measured(job, restored, phase)
    async with mcp(restored) as session:
        if page_acknowledged:
            by_path = await retried(lambda: session.call("read_page", {"page": page_path}))
            facts["page"] = marker in by_path.text()
            # A cell that has just started refuses titles until its title index is built. That wait is measured, not judged.
            asked = time.monotonic()
            first = await session.call("read_page", {"page": title})
            by_title = await retried(lambda: session.call("read_page", {"page": title}))
            detail["restored_page"] = {
                "by_path": refusal(by_path), "by_title_at_once": refusal(first), "by_title": refusal(by_title),
                "title_has_body": marker in by_title.text(), "title_seconds": time.monotonic() - asked,
                "stored": restored.probe.ask({"op": "page", "path": page_path})}
        facts["row"] = await row_found(session, marker) if row_acknowledged else None
        after = await retried(lambda: session.governed_write(note("restored", 0)))
        facts["write"] = after.error_code is None and not after.is_error
        detail["restored_write"] = after.error_code or ("TOOL_ERROR" if after.is_error else "ok")
    fence = restored.probe.ask({"op": "fence"})
    if "fence_generation" in fence and fence.get("marker_generation") is not None:
        facts["fence_equals_marker"] = fence["fence_generation"] == fence["marker_generation"]
    detail["fence"] = fence
    return {"facts": facts, "detail": detail}


async def job_b(job: Job) -> dict[str, Any]:
    settings, report = job.settings, job.report
    with job.phase("stack"):
        run(["docker", "info", "--format", "{{.CgroupVersion}}"])
    with job.phase("build"):
        branch = branch_image(job)
    with job.phase("vault_and_migration") as phase:
        seed = seeded_volume(job, branch, settings.pages, phase, label="seed")
        file_a, file_b = copy_arm(job, seed, "file-a", branch), copy_arm(job, seed, "file-b", branch)
        store = copy_arm(job, seed, "store", branch)
        job.docker.remove_volume(seed.data)
        report["starts"] = {"file_a": start_measured(job, file_a, phase), "file_b": start_measured(job, file_b, phase),
                            "store": start_measured(job, store, phase, key=("migrate", restore_point_id()))}
        wait_quiescent([file_a, file_b, store], phase, quiescence(job, "vault_and_migration"))
    with job.phase("backup_ladder") as phase:
        report["ladder"] = {"file_a": await ladder(job, file_a, phase), "store": await ladder(job, store, phase)}
    with job.phase("idle_windows") as phase:
        arms = [file_a, file_b, store]
        wait_quiescent(arms, phase, quiescence(job, "idle_windows"))
        windows: dict[str, list[float]] = {arm.label: [] for arm in arms}
        for _ in range(settings.idle_windows):
            before, started = {arm.label: arm.cpu_usec() for arm in arms}, time.monotonic()
            time.sleep(settings.idle_window_seconds)
            phase.check()
            rates = cpu_fraction(before, {arm.label: arm.cpu_usec() for arm in arms}, time.monotonic() - started)
            for arm in arms:
                windows[arm.label].append(rates[arm.label])
        report["idle_millicores"] = windows
    with job.phase("restore") as phase:
        report["restore"] = await restore_check(job, store, report["ladder"]["store"]["repo"], phase)
    ladders = report["ladder"]
    points = {arm: [(step["writes"], step["added_bytes"]) for step in ladders[arm]["backups"]] for arm in ladders}
    return {
        "G3": {"verdict": gates.restore_gate(report["restore"]["facts"]), "facts": report["restore"]["facts"]},
        "G5": gates.idle_gate(windows["store"], windows["file-a"], windows["file-b"]),
        "G6": gates.backup_cost_gate(points["store"], points["file_a"],
                                     store_markdown_share=markdown_share(ladders["store"]["backups"])),
    }


# --- job C ----------------------------------------------------------------------------------------------------


def migrate_and_roll_back(job: Job, arm: Arm, phase: gates.PhaseRun, *, keep: str | None = None) -> dict[str, Any]:
    """cell-init's migration, then its rollback, each to Ready on the arm's CPU limit. With `keep`, the stopped
    store-mode volume is first copied to that volume, for the Job memory runs."""

    migrated = start_measured(job, arm, phase, key=("migrate", restore_point_id()))
    arm.stop()
    if keep is not None:
        arm.copy_to(keep)
    rolled_back = start_measured(job, arm, phase, key=("rollback", restore_point_id()))
    arm.stop()
    return {"pages": job.report["vaults"][arm.label]["pages"], "cpu_limit": arm.spec().resources.cpu_limit,
            "migration": migrated, "rollback": rolled_back}


def init_limit(arm: Arm) -> int:
    pod, init, _ = arm.pod(arm.spec())
    return memory_bytes(init["resources"]["limits"]["memory"])


def export_pause(job: Job, arm: Arm, volume: str, phase: gates.PhaseRun) -> tuple[dict[str, Any], str, str]:
    """cellctl's export pause Job on a stopped store-mode volume: it drains the store, then stages the export.
    Returns the run, the staging volume and the export id, which the import release packs."""

    spec = arm.spec()
    item = SimpleNamespace(export_id=str(uuid.uuid4()), protected=False)
    rendered = render_export_job(spec, item, PAUSE, deadline_seconds=int(phase.remaining()))
    pod = rendered["spec"]["template"]["spec"]
    container = pod["containers"][0]
    staging = job.docker.volume("export-staging")
    arm.own(staging)
    flags, env, argv = translate(pod, container, secrets_by_name=arm.secrets(spec),
                                 volumes=Volumes(claims={spec.pvc_name: volume, staging_claim_name(item.export_id): staging}))
    outcome = run_wrapped(job.docker, job.docker.name("export-pause"), arm.image, flags, env, argv,
                          timeout=phase.remaining())
    return job_outcome(outcome, container), staging, item.export_id


def job_outcome(outcome: Mapping[str, Any], container: Mapping[str, Any]) -> dict[str, Any]:
    """A Job run's exit, peaks and time against its rendered limit; a failed run keeps its termination message,
    which the Job writes content-free."""

    return {**{key: outcome[key] for key in ("exit", "peak_rss_bytes", "cgroup_peak_bytes", "seconds")},
            "limit_bytes": memory_bytes(container["resources"]["limits"]["memory"]),
            "termination": outcome["termination"] if outcome["exit"] else None}


# The pack step's archive, unzipped and encrypted as a restore import: the export's ZIP from the product's own
# streamer, its tree without the export manifest (the shape the product's import-release test restores), and the
# Cloud import client's tar and age encryption. Prints the counts and digest the import request declares.
IMPORT_ARCHIVE = r'''
import hashlib, json, sys, zipfile
from pathlib import Path
from evermatter import cloud_export_steps, cloud_import_client, vault_portability
from evermatter.cli_progress import Progress
export_id, cell_id, max_bytes, recipient = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
out = Path("/out")
zipped, tree, ciphertext = out / "export.zip", out / "tree", out / "archive.age"
with zipped.open("wb") as sink:
    cloud_export_steps.stream_staged_export(Path("/data/vault"), Path("/staging") / cloud_export_steps.EXPORT_DIR, sink,
                                            export_id=export_id, cell_id=cell_id, max_bytes=max_bytes)
with zipfile.ZipFile(zipped) as archive:
    archive.extractall(tree)
zipped.unlink()
(tree / vault_portability.MANIFEST_NAME).unlink()
progress = Progress()
plan = cloud_import_client._inventory(tree, None, include_hidden=True, use_gitignore=False, progress=progress)
cloud_import_client._ciphertext(tree, ciphertext, recipient, None, plan, progress)
with ciphertext.open("rb") as stream:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
print(json.dumps({"files": plan.files, "bytes": plan.bytes, "ciphertext_bytes": ciphertext.stat().st_size,
                  "ciphertext_sha256": digest}))
'''
# Serves the archive over https with the run's leaf certificate, on the import's own network.
ARCHIVE_SERVER = r'''
import functools, http.server, ssl, sys
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="/archive")
server = http.server.ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/tls/leaf.pem", "/tls/leaf.key")
server.socket = context.wrap_socket(server.socket, server_side=True)
print("serving", flush=True)
server.serve_forever()
'''
ARCHIVE_HOST = "archive.rehearsal.test"
ARCHIVE_PORT = 8443
# Whether the import wrote its release intent: the claim it carried was admitted and released after the swap.
RELEASE_INTENT = (
    "import sys; from pathlib import Path; from evermatter.vault_store import import_release; "
    "print(Path('/data/.restore-prior-' + sys.argv[1], import_release.INTENT_NAME).is_file())"
)


def import_job(job: Job, arm: Arm, image: str, rendered: Mapping[str, Any], name: str, phase: gates.PhaseRun,
               flags: Sequence[str] = ()) -> tuple[dict[str, Any], Mapping[str, Any]]:
    pod = rendered["spec"]["template"]["spec"]
    container = pod["containers"][0]
    spec_flags, env, argv = translate(pod, container, secrets_by_name=arm.secrets(arm.spec()),
                                      volumes=Volumes(claims={arm.spec().pvc_name: arm.data}))
    return run_wrapped(job.docker, job.docker.name(name), image, [*spec_flags, *flags], env, argv,
                       timeout=phase.remaining()), container


def archive_server(job: Job, image: str, archive: str, network: str, pki: tls.RehearsalPki) -> str:
    leaf = pki.leaves[ARCHIVE_HOST]
    directory = pki.ca_path.parent
    (directory / "leaf.pem").write_text(leaf.cert_pem, encoding="ascii")
    (directory / "leaf.key").write_text(leaf.key_pem, encoding="ascii")
    (directory / "leaf.key").chmod(0o600)
    name = job.docker.name("archive-server")
    # Root reads the run's private key directory; the server runs nothing of the cell.
    job.docker.start(name, image, ["--network", network, "--network-alias", ARCHIVE_HOST, "--user", "0:0",
                                   "--read-only", "-v", f"{archive}:/archive:ro", "-v", f"{directory}:/tls:ro"],
                     {}, ["python3", "-c", ARCHIVE_SERVER, str(ARCHIVE_PORT)])
    wait_for(lambda: "serving" in run(["docker", "logs", name], check=False).stdout, timeout=120, interval=1.0,
             description="the archive server to listen")
    return name


def import_release(job: Job, source: Arm, kept: str, staging: str, export_id: str,
                   phase: gates.PhaseRun) -> dict[str, Any]:
    """cellctl's import Job releasing a store claim, under its Job limit: the store-mode volume's Cloud export,
    restored into a new file-mode claim of the same cell, from an https origin the cell's image trusts."""

    target = job.arm("import-target", source.image, cell_id=source.cell_id, token=source.token,
                     backup_password=source.backup_password)
    target.init(timeout=phase.remaining())  # cell-init creates the file-mode vault the import replaces
    pki = tls.make_pki(job.settings.workdir / "import", (ARCHIVE_HOST,))
    trusted = build.trust_rehearsal_ca(source.image, pki.ca_path, job.settings.workdir, run_id=job.settings.run_id)
    # The render reads only the row's id, request, protection and grant; the states are the controller's.
    item = ImportRow(import_id=str(uuid.uuid4()), cell_id=target.cell_id, kind="restore", declared_bytes=0,
                     declared_files=0, requested_state="import", created_at=dt.datetime.now(dt.UTC))
    spec = held(target.spec(), "import")
    prepared, _ = import_job(job, target, trusted, render_import_job(spec, item, "prepare",
                             deadline_seconds=int(phase.remaining())), "import-prepare", phase)
    if prepared["exit"] != 0:
        return {"exit": prepared["exit"], "peak_rss_bytes": None, "limit_bytes": None, "stage": "prepare",
                "termination": prepared["termination"]}
    recipient = json.loads(prepared["termination"])["recipient"]
    archive = job.docker.volume("import-archive")
    source.own(archive)
    packed = json.loads(job.docker.helper(
        source.image, [f"{kept}:/data:ro", f"{staging}:/staging:ro", f"{archive}:/out"],
        ["python3", "-c", IMPORT_ARCHIVE, export_id, source.cell_id, str(ARCHIVE_BOUND), recipient],
        user="10001:10001", timeout=phase.remaining()).strip().splitlines()[-1])
    item = replace(item, declared_bytes=packed["bytes"], declared_files=packed["files"],
                   ciphertext_bytes=packed["ciphertext_bytes"], ciphertext_sha256=packed["ciphertext_sha256"])
    network = job.docker.network("import")
    server = archive_server(job, source.image, archive, network, pki)
    try:
        rendered = render_import_job(spec, item, "import", deadline_seconds=int(phase.remaining()),
                                     url=f"https://{ARCHIVE_HOST}:{ARCHIVE_PORT}/archive.age")
        outcome, container = import_job(job, target, trusted, rendered, "import", phase, ["--network", network])
    finally:
        job.docker.remove(server)
        job.docker.remove_network(network)
        job.docker.remove_volume(archive)
    released = None
    if outcome["exit"] == 0:
        released = job.docker.helper(source.image, [f"{target.data}:/data:ro"],
                                     ["python3", "-c", RELEASE_INTENT, item.import_id]).strip() == "True"
    return {**job_outcome(outcome, container), "released": released, "declared_files": packed["files"]}


def preparer_pod(image: str, timeout_seconds: int) -> dict[str, Any]:
    """The operator preparer's Pod, as the operator export runbook's command gives it to `kubectl run`.

    The runbook is the preparer's only definition, so the run reads its bash block with a CommonMark parser
    and its arguments with a shell lexer, and fills only the two variables an operator sets.
    """

    blocks = [token.content for token in MarkdownIt("commonmark").parse(
        OPERATOR_EXPORT_RUNBOOK.read_text(encoding="utf-8")) if token.type == "fence" and "run vault-prepare" in token.content]
    if len(blocks) != 1:
        raise ValueError(f"the operator export runbook shows {len(blocks)} preparer commands, not one")
    overrides = [arg for arg in shlex.split(blocks[0]) if arg.startswith("--overrides=")]
    if len(overrides) != 1:
        raise ValueError("the preparer command has no single --overrides argument")
    text = overrides[0].removeprefix("--overrides=")
    text = text.replace("$EXPORT_IMAGE", image).replace("$PREPARE_TIMEOUT_SECONDS", str(timeout_seconds))
    return json.loads(text)["spec"]


def operator_preparer(job: Job, arm: Arm, volume: str, phase: gates.PhaseRun) -> dict[str, Any]:
    pod = preparer_pod(arm.image, int(phase.remaining()))
    container = pod["containers"][0]
    claim = pod["volumes"][0]["persistentVolumeClaim"]["claimName"]
    flags, env, argv = translate(pod, container, secrets_by_name={}, volumes=Volumes(claims={claim: volume}))
    outcome = run_wrapped(job.docker, job.docker.name("preparer"), arm.image, flags, env, argv,
                          timeout=phase.remaining())
    return job_outcome(outcome, container)


async def job_c(job: Job) -> dict[str, Any]:
    settings, report = job.settings, job.report
    with job.phase("stack"):
        run(["docker", "info", "--format", "{{.CgroupVersion}}"])
    with job.phase("build"):
        branch = branch_image(job)
    with job.phase("vault") as phase:
        full = seeded_volume(job, branch, settings.pages, phase, label="full")
        small = seeded_volume(job, branch, settings.small_pages, phase, label="small")
    kept = job.docker.volume("store-copy")
    full.own(kept)
    with job.phase("cell_init_full") as phase:
        report["cell_init_full"] = migrate_and_roll_back(job, full, phase, keep=kept)
    with job.phase("cell_init_125m") as phase:
        small.cpu_limit = "125m"
        report["cell_init_125m"] = migrate_and_roll_back(job, small, phase)
    memory: dict[str, Any] = {}
    with job.phase("job_memory") as phase:
        scratch = job.docker.volume("preparer-scratch")
        full.own(scratch)
        full.docker.helper(full.image, [f"{kept}:/source:ro", f"{scratch}:/target"], ["sh", "-c", "cp -a /source/. /target/"])
        memory["export_pause_drain"], staging, export_id = export_pause(job, full, kept, phase)
        memory["operator_preparer"] = operator_preparer(job, full, scratch, phase)
        if memory["export_pause_drain"]["exit"] == 0:
            memory["import_release"] = import_release(job, full, kept, staging, export_id, phase)
        else:
            memory["import_release"] = {"peak_rss_bytes": None, "limit_bytes": None, "not_run": "the export pause failed"}
        job.docker.remove_volume(staging)
    report["job_memory"] = memory
    runs = {}
    for name in ("cell_init_full", "cell_init_125m"):
        for action in ("migration", "rollback"):
            init = report[name][action]["init"]
            runs[f"{name}_{action}"] = {"peak_rss_bytes": init["peak_rss_bytes"], "limit_bytes": init_limit(full)}
    for name, value in memory.items():
        # An import that carried no claim to release did not run what G7 names, so its peak is not a sample.
        measured = value.get("exit", 0) == 0 and value.get("released", True) is not False
        runs[name] = {"peak_rss_bytes": value["peak_rss_bytes"] if measured else None,
                      "limit_bytes": value["limit_bytes"]}
    inputs = [{"vault": name, "pages": report[name]["pages"], "cpu_limit": report[name]["cpu_limit"],
               "action": action, "seconds_to_ready": report[name][action]["seconds_to_ready"],
               "seconds_with_catalogue_progress": report[name][action]["seconds_with_catalogue_progress"],
               "mode": report[name][action]["mode"], "last_outcome": report[name][action]["last_outcome"]}
              for name in ("cell_init_full", "cell_init_125m") for action in ("migration", "rollback")]
    return {"G1": {"verdict": gates.INPUTS_RECORDED, "inputs": inputs}, "G7": gates.memory_gate(runs)}


# --- the run --------------------------------------------------------------------------------------------------

JOBS: dict[str, Callable[[Job], Any]] = {"a": job_a, "b": job_b, "c": job_c}


def encrypt(plain: Path, recipient: str, target: Path) -> None:
    run(["age", "--encrypt", "--recipient", recipient, "--output", str(target), str(plain)])


def verdict_lines(job: str, gate_results: Mapping[str, Any], budgets: Mapping[str, Any], error: str | None) -> list[str]:
    lines = [f"store-mode-measure job {job.upper()}"]
    if JOB_ARM_ENV[job].get("EVERMATTER_DISABLE_EMBEDDINGS") == "1":
        lines.append("- embeddings: off in all arms. The measurements exclude vector catch-up.")
        if job == "a":
            lines.append("- recall timings: lexical search only.")
    else:
        lines.append("- embeddings: on. Startup timing ends at readiness and excludes post-start vector catch-up.")
    for name, result in gate_results.items():
        route = f" (route: {result['route']})" if isinstance(result, dict) and "route" in result else ""
        lines.append(f"- {name}: {result['verdict']}{route}")
    lines.append(f"- phase budgets: {budgets['verdict']}")
    for name, phase in budgets["phases"].items():
        lines.append(f"  - {name}: {phase['verdict']}")
    if error is not None:
        lines.append(f"- harness: error ({error})")
    return lines


async def measure(settings: Settings) -> int:
    if not RECIPIENT.fullmatch(settings.recipient):
        print("store-mode-measure: report_recipient is not an age public key (age1...)", flush=True)
        return 2
    settings.workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    job = Job(settings, Docker(settings.run_id, settings.workdir), gates.PhaseClock(BUDGETS[settings.job]))
    gate_results: dict[str, Any] = {}
    error: str | None = None
    job.report.update({"schema": SCHEMA, "job": settings.job, "started_at": dt.datetime.now(dt.UTC).isoformat(),
                       "configuration": {"pages": settings.pages, "small_pages": settings.small_pages,
                                         "rounds": settings.rounds, "read_seconds": settings.read_seconds,
                                         "ladder": list(settings.ladder), "idle_windows": settings.idle_windows,
                                         "idle_window_seconds": settings.idle_window_seconds,
                                         "arm_environment": dict(JOB_ARM_ENV[settings.job])}})
    try:
        gate_results = await JOBS[settings.job](job)
    except gates.BudgetExceeded:
        error = None  # the budget report names the phase
    except Exception as failure:  # noqa: BLE001 - recorded in the encrypted report, named in the log
        error = run_failed(failure)
        job.report["error"] = {"type": error, "traceback": traceback.format_exc(limit=12)}
    finally:
        for arm in job.arms:
            with contextlib.suppress(Exception):
                arm.stop()
        try:
            job.docker.cleanup()
        except Exception as failure:  # noqa: BLE001 - the report still encrypts; the log names the failure
            job.log(f"cleanup: error ({run_failed(failure)})")
    budgets = job.clock.report()
    job.report.update({"phases": budgets, "gates": gate_results,
                       "finished_at": dt.datetime.now(dt.UTC).isoformat()})
    with tempfile.TemporaryDirectory(prefix="store-measure-report-") as private:
        plain = Path(private) / "report.json"
        plain.write_text(json.dumps(job.report, indent=2, default=str), encoding="utf-8")
        settings.report.parent.mkdir(parents=True, exist_ok=True)
        encrypt(plain, settings.recipient, settings.report)
    lines = verdict_lines(settings.job, gate_results, budgets, error)
    print("\n".join(lines), flush=True)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    if error is not None:
        return 2
    judged = [result["verdict"] for result in gate_results.values()]
    passed = all(verdict in (gates.PASS, gates.INPUTS_RECORDED) for verdict in judged) and gate_results
    return 0 if passed and budgets["verdict"] == gates.PASS else 1


def add_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("store-mode-measure", help="measure store mode on Cloud cells for the go/no-go gates")
    parser.add_argument("--job", choices=sorted(JOBS), required=True)
    parser.add_argument("--report-recipient", required=True, help="age public key the report is encrypted to")
    parser.add_argument("--report", type=Path, required=True, help="where the encrypted report is written")
    parser.add_argument("--workdir", type=Path, default=None)
    parser.add_argument("--main-source", type=Path, default=None, help="job A: a checkout of main to build")
    parser.add_argument("--main-image", default=None, help="job A: a built main image instead of --main-source")
    parser.add_argument("--branch-image", default=None, help="a built branch image instead of this checkout")
    # A reduced run for a local proof; the workflow takes the plan's values.
    parser.add_argument("--pages", type=int, default=20_000)
    parser.add_argument("--small-pages", type=int, default=2_000)
    parser.add_argument("--rounds", type=int, default=300)
    parser.add_argument("--read-seconds", type=float, default=600)
    parser.add_argument("--ladder", default="1,10,150")
    parser.add_argument("--idle-windows", type=int, default=5)
    parser.add_argument("--idle-window-seconds", type=float, default=180)


def main(args: argparse.Namespace) -> int:
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="store-measure-"))
    settings = Settings(
        job=args.job, recipient=args.report_recipient, report=args.report, workdir=workdir, pages=args.pages,
        small_pages=args.small_pages, rounds=args.rounds, read_seconds=args.read_seconds,
        ladder=tuple(int(value) for value in args.ladder.split(",")), idle_windows=args.idle_windows,
        idle_window_seconds=args.idle_window_seconds, main_image=args.main_image, branch_image=args.branch_image,
        main_source=args.main_source,
    )
    try:
        return asyncio.run(measure(settings))
    finally:
        if args.workdir is None:
            shutil.rmtree(workdir, ignore_errors=True)
