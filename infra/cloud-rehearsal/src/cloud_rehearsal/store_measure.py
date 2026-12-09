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
from cellctl.export_layout import PAUSE, staging_claim_name
from cellctl.manifests import render_backup_job, render_export_job, render_restore_job
from markdown_it import MarkdownIt
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from . import build, images
from . import store_measure_gates as gates
from .mcp_client import MeasuredSession, ToolResult
from .shell import run
from .store_measure_docker import (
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
#: The plan's phase budgets in minutes, in the order each job runs them (store-on-Cloud plan, section 4).
#: Job B: the plan's five idle windows of three minutes fill its 15-minute idle budget exactly, so the idle
#: phase takes one more minute from the stack phase, which has no cluster to stand up here.
BUDGETS: dict[str, dict[str, float]] = {
    "a": {"stack_and_builds": 45, "vault_copies": 25, "write_pairs": 45, "reads_under_load": 15},
    "b": {"stack": 39, "build": 10, "vault_and_migration": 20, "backup_ladder": 30, "idle_windows": 16,
          "restore": 15},
    "c": {"stack": 35, "build": 10, "vault": 15, "cell_init_full": 15, "cell_init_125m": 15, "job_memory": 20},
}
LATENCY_CONTRACT = images.REPO_ROOT / "src/evermatter/request_latency_contract.json"
HOLD_BAR = "governed-write-hold"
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
        arm = Arm(self.docker, label, image, **kwargs)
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


def quiet_round(arms: Sequence[Arm]) -> bool:
    before = {arm.label: arm.cpu_usec() for arm in arms}
    started = time.monotonic()
    states = {arm.label: arm.probe.ask({"op": "state"}) for arm in arms}
    time.sleep(max(0.0, QUIET_SAMPLE_SECONDS - (time.monotonic() - started)))
    after = {arm.label: arm.cpu_usec() for arm in arms}
    rates = cpu_fraction(before, after, time.monotonic() - started)
    return all(queues_empty(states[arm.label]) and rates[arm.label] < QUIET_MILLICORES for arm in arms)


def wait_quiescent(arms: Sequence[Arm], phase: gates.PhaseRun) -> None:
    """Until every arm has an empty projection queue, no pending derivation or index work, and no busy CPU."""

    while not quiet_round(arms):
        phase.check()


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
    wait_quiescent([seed], phase)
    # The first start builds every index, the recall sidecar's vectors included: the vault's one-time cost.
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
        wait_quiescent(arms, phase)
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
                wait_quiescent(arms, phase)
                after = {arm.label: arm.cpu_usec() for arm in arms}
                for arm in arms:
                    series[arm.label]["cpu_usec"].append(after[arm.label] - before[arm.label])
        holds = store.probe.ask({"op": "holds"})
    report["write_pairs"] = series
    report["store_holds_ms"] = hold_values(holds, since)
    with job.phase("reads_under_load") as phase:
        report["reads"] = await reads_under_load(job, arms, phase)
    return g2(report)


def hold_values(reply: Mapping[str, Any], since: dt.datetime) -> list[float] | None:
    """The store arm's governed-write holds logged since `since`; None when the log could not be read."""

    if "holds" not in reply:
        return None
    kept = []
    for stamp, hold_ms in reply["holds"]:
        try:
            moment = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        if moment >= since and isinstance(hold_ms, int | float):
            kept.append(float(hold_ms))
    return kept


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
    # The hold bar's samples live in the serving process's own ring (`latency_watch.holds`), which no route or
    # tool exposes. The app log is no substitute: whether a hold is logged depends on its level rules, so a
    # percentile over logged holds would judge a biased sample. The check stays unjudged until such a hook exists.
    holds = report.get("store_holds_ms")
    checks["store_hold"] = {"verdict": gates.INCOMPLETE, "bar": HOLD_BAR,
                            "reason": "no product hook reads the serving process's governed-write hold ring",
                            "logged_command_holds": None if holds is None else len(holds)}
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


def backup(job: Job, arm: Arm, clone: str, repo: str, *, timeout: float) -> dict[str, Any]:
    """cellctl's hourly backup Job over a hot clone, against a local restic repository; the bytes it added."""

    spec = held(arm.spec(), "backup")
    rendered = render_backup_job(spec, bucket_name="rehearsal", endpoint="https://objects.rehearsal.invalid",
                                 claim_name=CELL_DIRECTORY_CLAIM, retention="hourly")
    pod = rendered["spec"]["template"]["spec"]
    flags, env, argv = translate(pod, pod["containers"][0], secrets_by_name=arm.secrets(spec),
                                 volumes=Volumes(claims={CELL_DIRECTORY_CLAIM: clone}),
                                 env_override={"RESTIC_REPOSITORY": "/repo"})
    before = du_bytes(job.docker, arm.image, repo)
    outcome = run_wrapped(job.docker, job.docker.name(f"{arm.label}-backup"), arm.image, [*flags, "-v", f"{repo}:/repo"],
                          env, argv, timeout=timeout)
    if outcome["exit"] != 0:
        raise RuntimeError(f"the backup of {arm.label} exited {outcome['exit']}")
    # The Job's termination message: the snapshot id, then the used and total bytes and the census lines.
    snapshot = outcome["termination"].split()[0]
    return {"snapshot": snapshot, "added_bytes": du_bytes(job.docker, arm.image, repo) - before,
            "seconds": outcome["seconds"]}


async def ladder(job: Job, arm: Arm, phase: gates.PhaseRun) -> dict[str, Any]:
    repo = job.docker.volume(f"{arm.label}-repo")
    arm.own(repo)
    clone = job.docker.volume(f"{arm.label}-clone")
    steps = []
    arm.clone(clone)
    listing = arm.listing(clone)
    first = backup(job, arm, clone, repo, timeout=phase.remaining())
    written = 0
    async with mcp(arm) as session:
        for writes in job.settings.ladder:
            for _ in range(writes):
                phase.check()
                await write(session, f"{arm.label}-ladder", written)
                written += 1
            wait_quiescent([arm], phase)
            job.docker.remove_volume(clone)
            clone = job.docker.volume(f"{arm.label}-clone")
            arm.clone(clone)
            new_listing = arm.listing(clone)
            taken = backup(job, arm, clone, repo, timeout=phase.remaining())
            steps.append({"writes": writes, **taken, "changed_bytes": changed_bytes(listing, new_listing)})
            listing = new_listing
    job.docker.remove_volume(clone)
    return {"full_backup_bytes": first["added_bytes"], "backups": steps, "repo": repo}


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


async def restore_check(job: Job, store: Arm, repo: str, phase: gates.PhaseRun) -> dict[str, Any]:
    """The last acknowledged page and row, a hot clone at once (commits may sit only in its WAL), the
    product's restore into a new claim, then the restored cell: page, row, fence generation and a write."""

    facts: dict[str, bool | None] = {"page": None, "row": None, "fence_equals_marker": None, "write": None}
    marker = f"restore-{secrets.token_hex(6)}"
    detail: dict[str, Any] = {}
    async with mcp(store) as session:
        page = await session.governed_write({
            "title": f"Restore page {marker}",
            "content": f"# Restore page {marker}\n\n## Observations\n\n- [measure] restore marker {marker} #measure\n"})
        row = await retried(lambda: session.call("add_record", {
            "collection": ROW_COLLECTION, "item": {"marker": marker}, "new_collection": {"natural_key": ["marker"]},
            "why": "The store-mode measurement's restore check: the last acknowledged row before a hot clone."}))
        # A queued row is accepted, not yet acknowledged: the row counts once a read on the source returns it.
        deadline = time.monotonic() + ROW_ACKNOWLEDGE_SECONDS
        row_acknowledged = False
        while not row.is_error and row.error_code is None and time.monotonic() < deadline:
            if await row_found(session, marker):
                row_acknowledged = True
                break
            await asyncio.sleep(1.0)
    detail["acknowledged"] = {"page": page.error_code or "ok", "row": "ok" if row_acknowledged else
                              row.error_code or ("TOOL_ERROR" if row.is_error else "not_visible")}
    clone = job.docker.volume("store-final-clone")
    store.clone(clone)
    taken = backup(job, store, clone, repo, timeout=phase.remaining())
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
        found = await session.call("read_page", {"page": f"Restore page {marker}"})
        facts["page"] = marker in json.dumps(found.structured) if page.error_code is None else None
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
        wait_quiescent([file_a, file_b, store], phase)
    with job.phase("backup_ladder") as phase:
        report["ladder"] = {"file_a": await ladder(job, file_a, phase), "store": await ladder(job, store, phase)}
    with job.phase("idle_windows") as phase:
        arms = [file_a, file_b, store]
        wait_quiescent(arms, phase)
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


def export_pause(job: Job, arm: Arm, volume: str, phase: gates.PhaseRun) -> dict[str, Any]:
    """cellctl's export pause Job on a stopped store-mode volume: it drains the store, then stages the export."""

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
    job.docker.remove_volume(staging)
    return job_outcome(outcome, container)


def job_outcome(outcome: Mapping[str, Any], container: Mapping[str, Any]) -> dict[str, Any]:
    """A Job run's exit, peaks and time against its rendered limit; a failed run keeps its termination message,
    which the Job writes content-free."""

    return {**{key: outcome[key] for key in ("exit", "peak_rss_bytes", "cgroup_peak_bytes", "seconds")},
            "limit_bytes": memory_bytes(container["resources"]["limits"]["memory"]),
            "termination": outcome["termination"] if outcome["exit"] else None}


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
        memory["export_pause_drain"] = export_pause(job, full, kept, phase)
        memory["operator_preparer"] = operator_preparer(job, full, scratch, phase)
        memory["import_release"] = {"peak_rss_bytes": None, "limit_bytes": None,
                                    "not_run": "needs the Cloud import client's archive and an https origin"}
    report["job_memory"] = memory
    runs = {}
    for name in ("cell_init_full", "cell_init_125m"):
        for action in ("migration", "rollback"):
            init = report[name][action]["init"]
            runs[f"{name}_{action}"] = {"peak_rss_bytes": init["peak_rss_bytes"], "limit_bytes": init_limit(full)}
    for name, value in memory.items():
        runs[name] = {"peak_rss_bytes": value["peak_rss_bytes"] if value.get("exit", 0) == 0 else None,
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
                                         "idle_window_seconds": settings.idle_window_seconds}})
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
