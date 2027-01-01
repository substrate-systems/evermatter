"""The original-fixity mode: measure the fixity pass on a Cloud cell, then rehearse the runbook's
"Restore one original" on it (verify-stored-originals tasks 5.1 and 5.2, restore-original-from-operator-offer 3.2).

After provisioning, the mode seeds stored originals and plain notes through the cell's own Evermatter.
It times one table rebuild and two passes inside the runtime pod, takes a backup and shortens the cell's
fixity pass interval. It then loses three originals one after another: a suffix-less filed original, the
pool object that two filings share, and a damaged pool object. For each it runs the runbook's two bash
blocks as written and waits on the cell's own passes. The receipt holds counts, sizes, timings, hashes and
the synthetic fixture's invented paths; it never holds file contents.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cellctl.cell_readiness import (
    CELL_HEALTH_PORT,
    CELL_READINESS_PATH,
    ORIGINALS_MEASURED,
    originals_verdict,
)
from cellctl.manifests import namespace_name
from cellctl.setting_alias import CANONICAL_PREFIX, canonical_name, emitted_name

from . import images
from .report import StepFailure
from .shell import run

if TYPE_CHECKING:
    from .scenarios import Context

DEFAULT_ORIGINALS = 1000
DEFAULT_MEAN_KIB = 512
DEFAULT_NOTES = 2000
# The cell volume is 10 GiB; the seeded bytes sit on it, on the scratch volume and in the backup.
MAX_SEED_BYTES = 2 * 1024**3
SEED_BATCH = 100  # originals per exec, so each stays far inside the 900 s command timeout
SERVER_PASS_TIMEOUT = 900
READINESS_TIMEOUT = 120  # a cached ready answer lives 30 s (server_assets.READINESS_SUCCESS_TTL_SECONDS)
RUNBOOK = images.REPO_ROOT / "docs/runbooks/cloud-operator-restore.md"
RUNBOOK_SECTION = "## Restore one original"
# The line that the runbook's first block ends on when the offer Job succeeded, and its second block's last line.
OFFER_READY = "offer ready"
READINESS_PREFIX = "originals "
# The runbook's KIND takes `file` or `blob`; a preserved original's sidecar binds a `file`.
KIND = "file"
# The cell's fixity pass interval during the run, so each restore waits seconds, not the default hour.
PASS_SECONDS = 20
PASS_SECONDS_SETTING = "EXOMEM_ORIGINAL_FIXITY_PASS_SECONDS"
PASSES_TO_WAIT = 2  # a pass that was already running when the offer landed can miss it
BLOCK_TIMEOUT = 3900  # above the offer Job's own deadline, which the first block's wait follows
ROLLOUT_TIMEOUT = 300
RESTORED_STATES = ("restored", "verified")
DEVIATIONS = (
    "`kubectl` is the runner's, with `KUBECONFIG` and `ADMIN_KUBECONFIG` set to the disposable cluster's admin "
    "kubeconfig, as the export runbook's setup block defines `kubectl`",
    "the blocks run from the checkout root with `CELLCTL_PYTHON` set to this interpreter, which imports cellctl",
    "the rehearsal runs each block in its own bash and stops after the first unless it exits 0, as the operator stops",
    f"the rehearsal sets the cell's fixity pass interval to {PASS_SECONDS} s with `kubectl set env` on its "
    "StatefulSet, which restarts the pod once before the first loss; no block restarts anything",
    "the rehearsal reads the cell's fixity rows, the bytes a filing reads and the cell's readiness by exec, "
    "outside the blocks, to judge them",
    "the rehearsal waits on the cell's own passes between the blocks, which the runbook says to do for up to an hour",
)

# The cell's settings carry EVERMATTER_ names from release 0.206.0 and EXOMEM_ names before it, so the
# in-cell scripts read either.
# Runs inside the cell: governed preserves of random bytes with an exponential size distribution.
SEED = """
import io, json, os, random, sys
from pathlib import Path
from evermatter.governance.principal import library_scope
from evermatter.preserve import preserve_stream
# The largest drawn original: one request's limit, which every release's preserve accepts.
MAX_ORIGINAL_BYTES = 100 * 1024 * 1024
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))
start, stop, mean, category = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
count, total = 0, 0
with library_scope():
    for index in range(start, stop):
        # Seeded by index, so every run draws the same sizes; index 0 is exactly the mean.
        drawn = mean if index == 0 else round(random.Random(index).expovariate(1 / mean))
        size = min(MAX_ORIGINAL_BYTES, max(1, drawn))
        result = preserve_stream(vault, scope='rehearsal', category=category, filename=f'original-{index:05d}.bin',
                                 stream=io.BytesIO(os.urandom(size)), content_type='application/octet-stream')
        count += 1
        total += size
print(json.dumps({'count': count, 'bytes': total}))
"""

# Runs inside the cell: plain notes with no stored original, which the walk reads past.
NOTES = r"""
import json, os, sys
from pathlib import Path
from evermatter.vault import kb_root
folder = kb_root(Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))) / 'Notes' / sys.argv[2]
folder.mkdir(parents=True, exist_ok=True)
for index in range(int(sys.argv[1])):
    (folder / f'note-{index:05d}.md').write_text(f'# Note {index}\n\nA plain note with no stored original.\n')
print(json.dumps({'notes': int(sys.argv[1])}))
"""

# Runs inside the cell: one table rebuild, one pass that may re-hash every original, one default pass.
MEASURE = """
import json, os, sys, time
from pathlib import Path
from evermatter import original_fixity as fixity
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))

def timed(call):
    wall, cpu = time.perf_counter(), time.process_time()
    value = call()
    seconds = time.perf_counter() - wall
    return value, {'seconds': round(seconds, 3), 'cpu_seconds': round(time.process_time() - cpu, 3)}

def pass_record(result, timing):
    read = result.rehashed_bytes + result.changed_bytes
    unverified = fixity.status(vault).get('counts', {}).get(fixity.UNVERIFIED)
    return {**timing, 'bytes_read': read, 'budget_bytes': result.budget_bytes,
            'mib_per_second': round(read / 2**20 / timing['seconds'], 2) if timing['seconds'] else None,
            'outcomes': result.outcomes, 'unreadable': result.unreadable, 'rescheduled': result.rescheduled,
            'unverified_after': unverified}

found, walk_timing = timed(lambda: fixity.walk(vault))
full, full_timing = timed(lambda: fixity.run_pass(vault, budget=int(sys.argv[1])))
full_record = pass_record(full, full_timing)
default, default_timing = timed(lambda: fixity.run_pass(vault))
status = fixity.status(vault)
print(json.dumps({
    'settings': {'read_mib_per_second': fixity.read_rate() / 2**20, 'pass_seconds': fixity.pass_seconds(),
                 'cycle_days': fixity.cycle_seconds() / 86400, 'walk_seconds': fixity.walk_seconds(),
                 'budget_floor_bytes': fixity.BUDGET_FLOOR_BYTES},
    'table_rebuild': {'originals': found, **walk_timing},
    'full_pass_under_read_cap': full_record,
    'default_pass': pass_record(default, default_timing),
    'status': {key: status.get(key) for key in ('state', 'coverage', 'counts')},
}))
"""

# Runs inside the cell: the cases' originals. Two filings share their bytes, one has no suffix, one stands alone.
CASES = """
import hashlib, io, json, os, sys
from pathlib import Path
from evermatter.governance.principal import library_scope
from evermatter.preserve import preserve_stream
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))
size = int(sys.argv[1])
payloads = {'plain': os.urandom(size), 'shared': os.urandom(size), 'pooled': os.urandom(size)}
filings = {'plain': ('plain-original', 'plain'), 'shared_a': ('shared-a.bin', 'shared'),
           'shared_b': ('shared-b.bin', 'shared'), 'pooled': ('pooled-original.bin', 'pooled')}
paths, digests = {}, {}
with library_scope():
    for key, (filename, payload) in filings.items():
        result = preserve_stream(vault, scope='rehearsal', category='fixity-cases', filename=filename,
                                 stream=io.BytesIO(payloads[payload]), content_type='application/octet-stream')
        paths[key] = result.path
        digests[key] = hashlib.sha256(payloads[payload]).hexdigest()
print(json.dumps({'paths': paths, 'digests': digests}))
"""

# Runs inside the cell: the loss. A filed original is deleted, a pool object is deleted, or every byte of a pool
# object is inverted in place, so its size stays and its hash changes.
MUTATE = """
import json, os, stat, sys
from pathlib import Path
from evermatter import original_pool
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))
mode, relative, digest = sys.argv[1:4]
if mode == 'delete-file':
    (vault / relative).unlink()
else:
    target = original_pool.object_path(vault, digest)
    if mode == 'delete-pool-object':
        target.unlink()
    else:
        permissions = stat.S_IMODE(target.stat().st_mode)
        os.chmod(target, permissions | stat.S_IWUSR)
        try:
            with open(target, 'r+b') as handle:
                flipped = handle.read().translate(bytes(range(255, -1, -1)))
                handle.seek(0)
                handle.write(flipped)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            os.chmod(target, permissions)
print(json.dumps({'mode': mode}))
"""

# Runs inside the cell: whether each filing reads the shared pool, and the SHA-256 of the bytes it reads.
READ = """
import hashlib, json, os, sys
from pathlib import Path
from evermatter import originals
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))
found = {}
for relative in sys.argv[1:]:
    pooled = originals.pooled(vault, relative)
    target = pooled.local_path if pooled is not None else vault / relative
    digest = None
    try:
        hasher = hashlib.sha256()
        with open(target, 'rb') as source:
            for chunk in iter(lambda: source.read(1 << 20), b''):
                hasher.update(chunk)
        digest = hasher.hexdigest()
    except OSError:
        pass
    found[relative] = {'pooled': pooled is not None, 'sha256': digest}
print(json.dumps(found))
"""

# Runs inside the cell: the fixity state of each path's rows, from the table that the server's own passes keep.
ROWS = """
import json, os, sqlite3, sys
from pathlib import Path
from evermatter import original_fixity as fixity
vault = Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH']))
connection = sqlite3.connect(f'file:{fixity.table_path(vault)}?mode=ro', uri=True, timeout=5)
print(json.dumps({relative: [row[0] for row in connection.execute('SELECT state FROM originals WHERE path = ?', (relative,))]
                  for relative in sys.argv[1:]}))
"""

# Runs inside the cell: the fixity status, and whether the operator switched fixity off.
STATUS = """
import json, os
from pathlib import Path
from evermatter import original_fixity as fixity
print(json.dumps({'off': fixity.disabled(), 'status': fixity.status(Path((os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH'])))}))
"""

# Runs inside the cell: whether the cell answers ready, and the `originals` block of the answer cellctl reads.
READINESS = """
import json, sys, urllib.error, urllib.request
ready = True
try:
    with urllib.request.urlopen(f'http://127.0.0.1:{sys.argv[1]}{sys.argv[2]}', timeout=10) as reply:
        body = reply.read()
except urllib.error.HTTPError as refused:  # a cell that is not ready still answers with its readiness body
    body, ready = refused.read(), False
print(json.dumps({'ready': ready, 'originals': json.loads(body).get('originals')}))
"""


@dataclass(frozen=True)
class FixityPlan:
    originals: int = DEFAULT_ORIGINALS
    mean_bytes: int = DEFAULT_MEAN_KIB * 1024
    notes: int = DEFAULT_NOTES


def runbook_blocks(text: str) -> list[str]:
    """The two bash blocks of the runbook's "Restore one original" section, in order.

    The runbook fences each block with plain ``` lines and nests none, so a line scan reads it
    without a Markdown parser dependency. A heading counts only outside a fence.
    """

    blocks: list[str] = []
    block: list[str] | None = None
    fenced = section = False
    for line in text.splitlines(keepends=True):
        if fenced:
            if line.strip() == "```":
                fenced = False
                if block is not None:
                    blocks.append("".join(block))
                    block = None
            elif block is not None:
                block.append(line)
        elif line.startswith("```"):
            fenced = True
            block = [] if section and line.strip() == "```bash" else None
        elif line.startswith("## "):
            section = line.strip() == RUNBOOK_SECTION
    if fenced or len(blocks) != 2:
        raise StepFailure(f"the runbook's {RUNBOOK_SECTION!r} section has {len(blocks)} closed bash blocks, not 2")
    return blocks


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1][:300] if lines else ""


def _in_cell(ctx: Context, cell_id: str, script: str, *args: str, what: str) -> Any:
    """Run a script in the cell's runtime container and return the JSON on its last line."""

    pod = ctx.runtime_pod(cell_id)
    if pod is None:
        raise StepFailure(f"the runtime is absent during {what}")
    result = ctx.exec_in(namespace_name(cell_id), pod["metadata"]["name"], "python3", "-c", script, *args,
                         check=False)
    if result.returncode != 0:
        raise StepFailure(f"{what} exited {result.returncode}: {_last_line(result.stderr)}")
    return json.loads(result.stdout.strip().splitlines()[-1])


async def _await_server_pass(ctx: Context, cell_id: str) -> dict:
    """Wait until the cell's own fixity thread has finished the pass it starts with, so it cannot race the damage."""

    pod = ctx.runtime_pod(cell_id)
    if pod is None:
        raise StepFailure("the runtime is absent after the backup")
    # The runtime container, as Context.exec_in names it.
    started = next(entry["state"]["running"]["startedAt"] for entry in pod["status"]["containerStatuses"]
                   if entry["name"] == "exomem")
    started_at = dt.datetime.fromisoformat(started)
    deadline = time.monotonic() + SERVER_PASS_TIMEOUT
    while True:
        answer = _in_cell(ctx, cell_id, STATUS, what="the fixity status read")
        if answer["off"]:
            raise StepFailure("original fixity is off in the cell")
        last = answer["status"].get("last_pass_at")
        if last and dt.datetime.fromisoformat(last) > started_at:
            return answer["status"]
        if time.monotonic() > deadline:
            raise StepFailure(f"the cell's own fixity pass did not finish within {SERVER_PASS_TIMEOUT} s of its start")
        await asyncio.sleep(5)


_UNSET = object()


def _read_readiness(ctx: Context, cell_id: str) -> dict:
    """The cell's readiness answer: whether it answers ready, and its `originals` block."""
    return _in_cell(ctx, cell_id, READINESS, str(CELL_HEALTH_PORT), CELL_READINESS_PATH, what="the readiness read")


async def _await_passes(ctx: Context, cell_id: str, count: int = PASSES_TO_WAIT, *,
                        ready: list[bool] | None = None) -> dict:
    """Wait for the cell's own fixity thread to finish `count` more passes, so one began after the caller's change.

    With `ready`, each poll also samples whether the cell answers ready, and appends the answer to it.
    """

    deadline = time.monotonic() + SERVER_PASS_TIMEOUT
    baseline: Any = _UNSET
    seen: set[str] = set()
    while True:
        answer = _in_cell(ctx, cell_id, STATUS, what="the fixity status read")
        if ready is not None:
            ready.append(_read_readiness(ctx, cell_id)["ready"])
        if answer["off"]:
            raise StepFailure("original fixity is off in the cell")
        last = answer["status"].get("last_pass_at")
        if baseline is _UNSET:
            baseline = last
        elif last and last != baseline:
            seen.add(last)
        if len(seen) >= count:
            return answer["status"]
        if time.monotonic() > deadline:
            raise StepFailure(f"the cell finished {len(seen)} of {count} fixity passes within {SERVER_PASS_TIMEOUT} s")
        await asyncio.sleep(PASS_SECONDS / 4)


def _pod_identity(ctx: Context, cell_id: str) -> dict[str, Any]:
    """What a restart changes: the pod, the container's start time and its restart count."""

    pod = ctx.runtime_pod(cell_id)
    if pod is None:
        raise StepFailure("the runtime is absent")
    # The runtime container, as Context.exec_in names it.
    status = next(entry for entry in pod["status"]["containerStatuses"] if entry["name"] == "exomem")
    return {"uid": pod["metadata"]["uid"], "started_at": status["state"]["running"]["startedAt"],
            "restart_count": status["restartCount"]}


def cell_setting_name(statefulset: dict[str, Any], setting: str) -> str:
    """`setting`, an EXOMEM_ name, under the prefix this cell's manifest uses.

    cellctl chose that prefix from the cell's image release, and its admission policy holds the pod's other
    setting names to it. The cell's own CLOUD_CELL_ID entry shows which one it is, so an old image keeps its names.
    """

    suffix = "CLOUD_CELL_ID"
    for container in statefulset["spec"]["template"]["spec"]["containers"]:
        for entry in container.get("env", []):
            if canonical_name(entry["name"]) == CANONICAL_PREFIX + suffix:
                return emitted_name(setting, entry["name"][: -len(suffix)])
    raise StepFailure("the cell's StatefulSet names no cell ID setting, so its setting prefix is unknown")


def _shorten_pass_interval(ctx: Context, cell_id: str) -> None:
    """Set the cell's pass interval on its StatefulSet and wait for the one restart that this causes."""

    namespace = namespace_name(cell_id)
    name = cell_setting_name(ctx.kube_json("get", "statefulset/cell", "--namespace", namespace), PASS_SECONDS_SETTING)
    ctx.kubectl("set", "env", "statefulset/cell", "--namespace", namespace, f"{name}={PASS_SECONDS}")
    ctx.kubectl("rollout", "status", "statefulset/cell", "--namespace", namespace, f"--timeout={ROLLOUT_TIMEOUT}s")


async def _await_originals(ctx: Context, cell_id: str, unresolved: int, *, ready: list[bool] | None = None) -> dict | None:
    """Read the cell's readiness until its `originals` block counts `unresolved`, or the wait ends.

    With `ready`, each read also appends whether the cell answered ready.
    """

    expected = {"state": ORIGINALS_MEASURED, "unresolved": unresolved}
    deadline = time.monotonic() + READINESS_TIMEOUT
    while True:
        answer = _read_readiness(ctx, cell_id)
        if ready is not None:
            ready.append(answer["ready"])
        seen = answer["originals"]
        if seen == expected or time.monotonic() > deadline:
            return seen
        await asyncio.sleep(5)


def _verdict(originals: dict | None) -> bool | None:
    """cellctl's own reading of the block, as its alert reads it."""

    return originals_verdict(json.dumps({"originals": originals}).encode())


def runbook_env(variables: dict[str, str], kubeconfig: Path) -> dict[str, str]:
    """The environment an operator sets before the blocks: the runbook's variables and the reviewed cellctl Python."""

    return {**os.environ, **variables, "KUBECONFIG": str(kubeconfig), "ADMIN_KUBECONFIG": str(kubeconfig),
            "CELLCTL_PYTHON": sys.executable}


def _run_block(ctx: Context, block: str, variables: dict[str, str]) -> dict:
    """Run one runbook block in its own bash, as an operator pastes it, and report what it printed."""

    if shutil.which("kubectl") is None:
        raise StepFailure("the runbook's blocks need kubectl on the runner")
    env = runbook_env(variables, ctx.stack.k3s.kubeconfig)
    result = run(["bash", "-c", block], cwd=images.REPO_ROOT, env=env, check=False, timeout=BLOCK_TIMEOUT)
    return {"exit_code": result.returncode, "printed": result.stdout.splitlines(),
            "stderr_last_line": _last_line(result.stderr)}


def _printed_originals(printed: list[str]) -> dict | None:
    """The `originals` block that the runbook's second block prints on its last line, or None."""

    if not printed or not printed[-1].startswith(READINESS_PREFIX):
        return None
    try:
        return json.loads(printed[-1][len(READINESS_PREFIX):])
    except ValueError:
        return None


@dataclass(frozen=True)
class Loss:
    """One loss the rehearsal makes and restores: how it is made, which case's original it names, and what it hits."""

    name: str
    mode: str
    asked: str
    affected: tuple[str, ...]


LOSSES = (
    Loss("suffixless_file_deleted", "delete-file", "plain", ("plain",)),
    # Both filings read one pool object, so one restore repairs both.
    Loss("shared_pool_object_deleted", "delete-pool-object", "shared_a", ("shared_a", "shared_b")),
    Loss("pooled_original_damaged", "damage-pool-object", "pooled", ("pooled",)),
)


async def run_original_fixity(ctx: Context, plan: FixityPlan) -> dict:
    """Seed, measure, then lose three originals and restore each by the runbook; the stage fails on any unmet check."""

    owner = ctx.a
    if not owner.cell_id:
        raise StepFailure("the original-fixity mode requires the provisioned synthetic owner")
    cell_id = owner.cell_id
    record: dict[str, Any] = {"state": "RUNNING", "phase": "seed", "cell_id": cell_id, "plan": asdict(plan),
                              "checks": {}, "losses": {}, "runbook_deviations": list(DEVIATIONS)}
    problems: list[str] = []

    def save() -> None:
        ctx.report.stages["original_fixity"]["evidence"] = record

    def check(name: str, passed: bool, *, blocking: bool = True) -> None:
        record["checks"][name] = passed
        save()
        if not passed:
            problems.append(name)
            if blocking:
                raise StepFailure(f"the original-fixity check {name!r} failed")

    save()
    try:
        blocks = runbook_blocks(RUNBOOK.read_text())
        pod = ctx.runtime_pod(cell_id)
        if pod is None:
            raise StepFailure("the synthetic runtime is absent")
        # The runtime container, as Context.exec_in names it.
        container = next(c for c in pod["spec"]["containers"] if c["name"] == "exomem")
        record["cell_resources"] = container.get("resources")
        began = time.monotonic()
        _in_cell(ctx, cell_id, NOTES, str(plan.notes), f"Fixity {ctx.stack.run_id}", what="the note seed")
        seeded = seeded_bytes = 0
        for start in range(0, plan.originals, SEED_BATCH):
            stop = min(plan.originals, start + SEED_BATCH)
            batch = _in_cell(ctx, cell_id, SEED, str(start), str(stop), str(plan.mean_bytes),
                             f"fixity-{start // SEED_BATCH:03d}", what="the original seed")
            seeded += batch["count"]
            seeded_bytes += batch["bytes"]
        record["fixture"] = {"originals": seeded, "bytes": seeded_bytes, "notes": plan.notes,
                             "seed_seconds": round(time.monotonic() - began, 1)}
        check("every_original_seeded", seeded == plan.originals)

        record["phase"] = "measure"
        record["measurement"] = _in_cell(ctx, cell_id, MEASURE, str(seeded_bytes), what="the measurement")
        save()
        check("table_rebuild_found_every_original",
              record["measurement"]["table_rebuild"]["originals"] >= seeded, blocking=False)
        check("full_pass_verified_every_original",
              record["measurement"]["full_pass_under_read_cap"]["outcomes"] == {"verified": seeded}, blocking=False)

        # The cases' originals join the backup, which the offer Job reads. Each is as large as the mean original.
        record["phase"] = "cases"
        cases = _in_cell(ctx, cell_id, CASES, str(plan.mean_bytes), what="the case seed")
        paths, digests = cases["paths"], cases["digests"]
        record["cases"] = {"paths": paths, "digests": digests}
        check("shared_filings_are_two", paths["shared_a"] != paths["shared_b"]
              and digests["shared_a"] == digests["shared_b"])

        record["phase"] = "backup"
        snapshot = await ctx.backup(cell_id)
        check("backup_snapshot_is_64_hex", len(snapshot) == 64)

        record["phase"] = "pass_interval"
        _shorten_pass_interval(ctx, cell_id)
        record["status_after_restart"] = await _await_server_pass(ctx, cell_id)
        await _await_passes(ctx, cell_id)
        every_path = sorted(paths.values())
        before = _in_cell(ctx, cell_id, ROWS, *every_path, what="the case rows")
        check("case_rows_verified_before_any_loss", all(states == ["verified"] for states in before.values()))
        layout = _in_cell(ctx, cell_id, READ, *every_path, what="the case layout")
        check("shared_filings_read_the_pool", layout[paths["shared_a"]]["pooled"] and layout[paths["shared_b"]]["pooled"])
        check("plain_original_is_a_filed_original", not layout[paths["plain"]]["pooled"])
        pod_before = _pod_identity(ctx, cell_id)
        record["pod_before"] = pod_before

        for loss in LOSSES:
            record["phase"] = loss.name
            entry: dict[str, Any] = {}
            record["losses"][loss.name] = entry
            hit = [paths[key] for key in loss.affected]
            digest = digests[loss.asked]
            variables = {"CELL_ID": cell_id, "SNAPSHOT": snapshot, "ORIGINAL": paths[loss.asked], "KIND": KIND,
                         "EXPECTED": digest, "NOT_BEFORE": "1970-01-01T00:00:00+00:00"}
            _in_cell(ctx, cell_id, MUTATE, loss.mode, paths[loss.asked], digest, what=f"the loss {loss.name}")
            await _await_passes(ctx, cell_id)
            entry["readiness_after_loss"] = await _await_originals(ctx, cell_id, len(hit))
            check(f"{loss.name}_readiness_counted_the_loss", entry["readiness_after_loss"]
                  == {"state": ORIGINALS_MEASURED, "unresolved": len(hit)}, blocking=False)

            entry["offer"] = _run_block(ctx, blocks[0], variables)
            save()
            check(f"{loss.name}_offer_ready", entry["offer"]["exit_code"] == 0
                  and OFFER_READY in entry["offer"]["printed"])

            samples: list[bool] = []  # the cell serves throughout: every read while fixity works must answer ready
            await _await_passes(ctx, cell_id, ready=samples)
            await _await_originals(ctx, cell_id, 0, ready=samples)
            entry["ready_samples"] = {"count": len(samples), "not_ready": samples.count(False)}
            check(f"{loss.name}_cell_answered_ready_throughout", bool(samples) and all(samples))
            entry["cleanup"] = _run_block(ctx, blocks[1], variables)
            save()
            check(f"{loss.name}_cleanup_block_exit_zero", entry["cleanup"]["exit_code"] == 0)
            printed = _printed_originals(entry["cleanup"]["printed"])
            entry["readiness_block"] = printed
            check(f"{loss.name}_block_read_no_unresolved_original",
                  printed == {"state": ORIGINALS_MEASURED, "unresolved": 0})

            entry["rows"] = _in_cell(ctx, cell_id, ROWS, *hit, what=f"the rows after {loss.name}")
            check(f"{loss.name}_rows_restored_or_verified",
                  all(states and all(state in RESTORED_STATES for state in states) for states in entry["rows"].values()))
            entry["read"] = _in_cell(ctx, cell_id, READ, *hit, what=f"the restored bytes of {loss.name}")
            check(f"{loss.name}_restored_bytes_hash_to_the_binding",
                  all(read["sha256"] == digest for read in entry["read"].values()))

        record["phase"] = "verify"
        pod_after = _pod_identity(ctx, cell_id)
        record["pod_after"] = pod_after
        check("no_restart_across_the_runbook", pod_after == pod_before)
        record["readiness_after_restore"] = await _await_originals(ctx, cell_id, 0)
        check("readiness_counts_zero_unresolved", _verdict(record["readiness_after_restore"]) is False
              and record["readiness_after_restore"] == {"state": ORIGINALS_MEASURED, "unresolved": 0})
        if problems:
            raise StepFailure(f"the original-fixity checks {problems} failed")
        record["state"] = "PASS"
    except Exception as error:  # noqa: BLE001 - any failure leaves a PARTIAL receipt; cancellation passes through
        record["state"] = "PARTIAL"
        record["error_type"] = type(error).__name__
        # Only the rehearsal's own messages, whose tails of in-cell output come from the synthetic fixture.
        if isinstance(error, StepFailure):
            record["failure"] = str(error)[:400]
        raise StepFailure(f"original fixity stopped during {record['phase']}; inspect the sanitized receipt") from None
    finally:
        save()
    return record
