"""Prove the cell comparison on an installed image and a fresh invented vault."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import tempfile
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import median, quantiles
from uuid import uuid4

PAIR_COUNT = 1000
SIZES = {"small": 32, "middle": 360, "large": 1000}


def seed(root: Path, home: Path, fixture, size: int) -> None:
    from evermatter import cell_init, cell_store, writer_lease
    from evermatter.collection_store import capability
    from evermatter.governance.principal import library_scope
    from evermatter.record_memory import record_memory

    with library_scope():
        cell_init.run_cell_init(root, host_root=home)
        directory = root / "Knowledge Base" / "Notes" / "Insights"
        directory.mkdir(parents=True, exist_ok=True)
        for number in range(size):
            title = f"Water reading {number}"
            (directory / f"{title}.md").write_text(
                f"---\ntitle: {title}\ntype: insight\nstatus: active\nevermatter_id: {uuid4()}\n"
                f"---\n# {title}\n\n## Observations\n\n- [fact] The sample held {number} litres. #sample\n",
                encoding="utf-8",
            )
        path = fixture.LEDGER_COLLECTION_PATH
        record_memory(root, "create", manifest_path=path, scaffold=True,
                      manifest_text=fixture.LEDGER_MANIFEST_TEXT, why="Seed a rehearsal ledger")
        record_memory(root, "append", collection=path, item=fixture.ledger_item(), why="Add a rehearsal record")
        capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
        migrated = cell_store.run_in_cell(root, host_root=home, key="migrate:0123abcd")
        if migrated["last_outcome"] != cell_store.MIGRATED:
            raise RuntimeError("the invented vault did not migrate")
        writer_lease.stop_server_lifecycle()


async def run(name: str, fixture) -> None:
    from evermatter import cell_read_comparison as compare
    from evermatter import cell_read_engine, cell_traffic, commands, read_door, read_door_serve, writer_lease
    from evermatter.cell_read_night import RESTART_READS, Night
    from evermatter.command_surface import _released_projection, mcp_call_arguments
    from evermatter.governance.principal import cloud_owner_principal
    from evermatter.read_engine_supervisor import resident_bytes

    pages = SIZES[name]
    with tempfile.TemporaryDirectory(prefix="cell-comparison-") as directory:
        base = Path(directory)
        vault, home = base / "vault", base / "host"
        home.mkdir()
        cell_id = "abcdefghijklmnop"
        os.environ.update({
            "EVERMATTER_VAULT_PATH": str(vault),
            "EVERMATTER_CONFIG_PATH": str(home / "config.json"),
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(home / "lease"),
            "EVERMATTER_STATE_ROOT": str(home / "state"), "EVERMATTER_CLOUD_CELL": "1",
            "EVERMATTER_CLOUD_CELL_ID": cell_id, "EVERMATTER_CLOUD_CELL_TOKEN": "f" * 64,
            "EVERMATTER_CLOUD_RESOURCE_POLICY": "service-v1", "EVERMATTER_CLOUD_READ_ENGINE": "on",
            "EVERMATTER_READ_DOOR_READ_MEMORY": "shadow", "EVERMATTER_READ_DOOR_RECORD_MEMORY": "shadow",
            "EVERMATTER_DISABLE_EMBEDDINGS": "1", "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1", "EVERMATTER_LOG_DIR": str(base / "logs"),
        })
        await asyncio.to_thread(seed, vault, home, fixture, pages)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        @asynccontextmanager
        async def service(_):
            await asyncio.to_thread(writer_lease.start_server_lifecycle)
            try:
                yield None
            finally:
                await asyncio.to_thread(writer_lease.stop_server_lifecycle)

        traffic = cell_traffic.CellTraffic(home / "traffic.json")
        async with cell_read_engine.lifespan(service, vault)(None):
            worker = compare.Worker(vault, traffic, "rehearsal-image", lambda: cell_read_engine._running,
                                    read_door_serve.serve_cell, cell_id)
            deadline = time.monotonic() + 30
            while not worker.ready() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            if not worker.ready() or not worker.admits():
                raise RuntimeError("the child or its memory protection was unavailable")
            who = cloud_owner_principal(cell_id, surface="mcp")
            by_name = {command.name: command for command in commands.PRODUCT_COMMANDS}
            totals = Counter()
            reads = {command: [] for command in compare.COMMANDS}
            peak = 0

            def paired(command_name: str, number: int) -> None:
                nonlocal peak
                command = by_name[command_name]
                if command_name == compare.PAGE:
                    page = f"Knowledge Base/Notes/Insights/Water reading {number % pages}.md"
                    args = {"path": page}
                else:
                    args = {"action": "query", "collection": fixture.LEDGER_COLLECTION_PATH, "limit": 1}
                    if number % 3 == 1:
                        args["sort_by"] = "slug"
                    elif number % 3 == 2:
                        args["filters"] = [{"column": "slug", "op": "eq", "value": fixture.ledger_item()["slug"]}]
                args = mcp_call_arguments(command, 1, args)

                def render(reply, _):
                    return _released_projection(command, vault, args, reply, omit_rendered=True)

                request = compare.ReadRequest(command, args, who, None, render, worker.owner)
                start = time.monotonic()
                python = worker.python(request)
                middle = time.monotonic()
                engine = worker.engine_copy(request)
                reads[command_name].append(((middle - start) * 1000, (time.monotonic() - middle) * 1000))
                verdict = compare.decide(python, engine, moved=False, delivered=False)
                totals[command_name, verdict.verdict] += 1
                child = worker.engine()
                child_bytes = resident_bytes(child.pid) if child.pid is not None else None
                worker_bytes = resident_bytes(os.getpid())
                if child_bytes is None or worker_bytes is None:
                    raise RuntimeError("a rehearsal memory sample was unavailable")
                sample = worker_bytes + child_bytes
                peak = max(sample, peak)

            for number in range(PAIR_COUNT):
                for command in compare.COMMANDS:
                    await asyncio.to_thread(paired, command, number)
            old_child = worker.engine().pid
            restarted = await worker.restart() and worker.engine().pid != old_child
            restart_counts = Counter()
            if restarted:
                before_restart_counts = totals.copy()
                for number in range(RESTART_READS):
                    for command in compare.COMMANDS:
                        await asyncio.to_thread(paired, command, number)
                restart_counts = totals - before_restart_counts
                totals = before_restart_counts
            # One wake-up after 30 seconds uses the same pacing path as the real night.
            worker.started -= compare.IDLE_SECONDS
            night = Night(worker, now=lambda: datetime(2000, 1, 1, tzinfo=UTC))
            await night.tick()
            first = night.next
            traffic.request_started()
            try:
                await night.tick()
                paced = first > time.monotonic() and night.next == first
            finally:
                traffic.request_finished()
            print(json.dumps({
                "vault_shape": name,
                "counts": [{"command": command, "verdict": verdict, "count": count}
                           for (command, verdict), count in sorted(totals.items())],
                "child_restarted": restarted,
                "after_restart_equal": {command: restart_counts[command, compare.Verdict.SAME]
                                         for command in compare.COMMANDS},
                "paced_and_yielded": paced,
                "summed_process_rss_peak_bytes": peak,
                "copy_median_ms": {command: [median(column) for column in zip(*values, strict=True)]
                                   for command, values in reads.items()},
                "copy_p95_ms": {command: [quantiles(column, n=20, method="inclusive")[-1]
                                          for column in zip(*values, strict=True)]
                                for command, values in reads.items()},
                "route_budget_ms": {command: read_door.budget_ms(command) for command in compare.COMMANDS},
            }, sort_keys=True))
            if not restarted or not paced or any(
                totals[command, compare.Verdict.SAME] != PAIR_COUNT
                or restart_counts[command, compare.Verdict.SAME] != RESTART_READS
                for command in compare.COMMANDS
            ):
                raise SystemExit(1)


def main() -> None:
    import record_fixtures

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape", choices=SIZES)
    asyncio.run(run(parser.parse_args().shape, record_fixtures))


if __name__ == "__main__":
    main()
