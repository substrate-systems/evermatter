"""Rehearse the first save, restart, image upgrade, return and recovery on unmodified Cloud images.

Set STORE_CANDIDATE and STORE_UPGRADE to two different, qualified Cloud digests (sha256 followed by
a colon and the hex digest). Start the manual workflow from a branch containing this scenario.

    gh workflow run cloud-rehearsal.yml --ref main -f mode=store-lifecycle -f store_candidate="$STORE_CANDIDATE" -f store_upgrade="$STORE_UPGRADE"

Expect each start to report store mode and read every earlier save. Recovery must keep the original
store and fence generation, acquire a higher writer token and accept another save. Only the runner's
new volumes and local restic repository participate. No capability patch or migration key is used.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from cellctl.manifests import CellManifestSpec, render_backup_job, render_restore_job

from .mcp_client import MeasuredSession, ToolResult
from .shell import run
from .store_measure import held, mcp, refusal, retried
from .store_measure_docker import Arm, Docker, Volumes, run_wrapped, translate

# Read the current grant without opening another coordinator or requesting a lease.
WRITER = """
import json, sqlite3
from pathlib import Path
from evermatter import cloud_cell
try:
    from evermatter import embedded_lease
except ImportError:  # an image up to 0.267.0
    from evermatter import cell_lease as embedded_lease
from evermatter.collection_store import authority
root = Path('/data/vault')
marker = authority.parse_marker(root, authority.read_marker(root))
db = sqlite3.connect(embedded_lease.database_path(root).as_uri() + '?mode=ro', uri=True)
row = db.execute('SELECT f.store_id, f.generation, l.fencing_token FROM lease_collection_store_fences f '
                 'JOIN leases l USING(vault_id) WHERE f.vault_id=? AND l.holder IS NOT NULL '
                 'AND l.expires_at > unixepoch()', (cloud_cell.configured_cell_id(),)).fetchone()
if not row or row[:2] != (marker['store_id'], marker['collection_store_fence']['generation']):
    raise RuntimeError('the active writer and store disagree')
print(json.dumps(row))
"""


class Cell(Arm):
    creating = False

    def spec(self, *, key: tuple[str, str] | None = None) -> CellManifestSpec:
        if key is not None:
            raise ValueError("the fresh cell must start without a migration key")
        return replace(super().spec(), store_create=self.creating, store_create_ref=True, store_backup_checks=True,
                       enforce_pod_templates=True)


async def save(session: MeasuredSession, stage: str, note: dict[str, str], *, seconds: float = 60.0) -> None:
    """Save `note`. The store can answer busy just after a cell is ready, so a busy save is sent again for `seconds`.
    Any other refusal fails the proof at once, by its name."""
    began, attempts = time.monotonic(), 0

    async def attempt() -> ToolResult:
        nonlocal attempts
        attempts += 1
        result = await session.governed_write(note)
        if refusal(result) not in ("ok", "COLLECTION_STORE_BUSY"):
            raise RuntimeError(f"{stage} failed to save: {refusal(result)}")
        return result

    result = await retried(attempt, seconds=seconds)
    if result.is_error or result.error_code:
        raise RuntimeError(f"{stage} failed to save: {refusal(result)}")
    if attempts > 1:
        print(f"{stage} saved after {attempts - 1} busy answers in {time.monotonic() - began:.1f} s", flush=True)


async def start_and_save(cell: Cell, stage: str, pages: dict[str, str]) -> tuple[str, int, int]:
    if cell.start(ready_timeout=600)["mode"] != "store":
        raise RuntimeError(f"{stage} did not reach store readiness")
    async with mcp(cell) as session:
        title = f"Sample {stage}"
        marker = secrets.token_hex(16)
        await save(session, stage, {"title": title, "content": f"# {title}\n\n## Observations\n\n- [sample] {marker} #sample\n"})
        pages[title] = marker
        for page, expected in pages.items():
            # A cell that has just started can refuse a title until its index is built.
            give_up = time.monotonic() + 90
            while True:
                reply = await session.call("read_page", {"page": page})
                if not (reply.is_error or reply.error_code) and expected in json.dumps(reply.structured):
                    break
                if time.monotonic() > give_up:
                    raise RuntimeError(f"{stage} failed to recover a page")
                await asyncio.sleep(2)
    writer = run(["docker", "exec", cell.serving, "python3", "-c", WRITER])
    store, generation, token = json.loads(writer.stdout.strip().splitlines()[-1])
    cell.stop()
    print(f"{stage} saved and read all pages", flush=True)
    return store, generation, token


def recovery_job(cell: Cell, repo: str, *, snapshot: str | None = None) -> str:
    kind = "restore" if snapshot else "backup"
    spec = held(cell.spec(), kind)
    storage = {"bucket_name": "rehearsal", "endpoint": "https://objects.rehearsal.invalid"}
    job = (render_restore_job(spec, snapshot_id=snapshot, **storage) if snapshot else
           render_backup_job(spec, retention="none", **storage))
    pod = job["spec"]["template"]["spec"]
    flags, env, argv = translate(pod, pod["containers"][0], secrets_by_name=cell.secrets(spec),
                                 volumes=Volumes(claims={spec.pvc_name: cell.data}),
                                 env_override={"RESTIC_REPOSITORY": "/repo"})
    outcome = run_wrapped(cell.docker, cell.docker.name(kind), cell.image,
                          [*flags, "--network", "none", "-v", f"{repo}:/repo"], env, argv, timeout=900)
    if outcome["exit"]:
        raise RuntimeError(f"{kind} failed")
    return outcome["termination"].split()[0] if not snapshot else snapshot


async def rehearse(docker: Docker, candidate: str, upgrade: str) -> None:
    if candidate == upgrade:
        raise ValueError("choose a distinct upgrade image")
    for image in (candidate, upgrade):
        if not re.fullmatch(r"ghcr\.io/substrate-systems/evermatter@sha256:[0-9a-f]{64}", image):
            raise ValueError("supply the digest of a qualified Cloud image")
        run(["docker", "pull", image])
    pages: dict[str, str] = {}
    cell = Cell(docker, "source", candidate, env={})
    cell.creating = True
    first = await start_and_save(cell, "first", pages)
    cell.creating = False
    for stage, image in (("restart", candidate), ("upgrade", upgrade), ("return", candidate)):
        cell.image = image
        current = await start_and_save(cell, stage, pages)
        if current[:2] != first[:2]:
            raise RuntimeError(f"{stage} changed the store or its fence")
    repo = docker.volume("repository")
    cell.own(repo)
    snapshot = recovery_job(cell, repo)
    restored = Cell(docker, "restored", candidate, cell_id=cell.cell_id, token=cell.token,
                    backup_password=cell.backup_password, env={})
    recovery_job(restored, repo, snapshot=snapshot)
    after = await start_and_save(restored, "recovery", pages)
    if after[:2] != current[:2] or after[2] <= current[2]:
        raise RuntimeError("recovery failed to advance the original store's writer token")
    print("Recovery kept the store and advanced the writer token")


def main() -> None:
    repository = "ghcr.io/substrate-systems/evermatter@"
    with tempfile.TemporaryDirectory() as workdir:
        docker = Docker(secrets.token_hex(6), Path(workdir))
        try:
            asyncio.run(rehearse(docker, repository + os.environ["STORE_CANDIDATE"],
                                 repository + os.environ["STORE_UPGRADE"]))
        finally:
            docker.cleanup()


if __name__ == "__main__":
    main()
