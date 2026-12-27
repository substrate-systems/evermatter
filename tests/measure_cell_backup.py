"""Measure one cell's first snapshot and one day of edits in a fresh local restic repository.

Run explicitly with pytest -s. For N invented notes the first size F is the sum of all repository
file lengths, including the repository header, keys and indexes. D is the increase after replacing
ceil(N/100) notes. F + d*D estimates bytes after d more days of similar changes before any pruning.
Neither file-system block allocation nor provider-specific object versions enter that sum.
"""

from __future__ import annotations

import multiprocessing
import os
import random
import secrets
from pathlib import Path

import pytest
from test_cell_store_backup import _environment, jobs  # noqa: F401
from test_collection_store_preflight import ledger
from test_vault_store_migration import DIAGRAM
from test_vault_store_served import commit, store_thread

from evermatter import cell_backup, cell_init, cell_store
from evermatter.collection_store import capability
from evermatter.governance.principal import library_scope
from evermatter.vault_store import mode, projector, write


def _note(index, day):
    # The same workload on every run, with distinct text that restic cannot deduplicate across notes.
    words = random.Random(2 * index + day).randbytes(480).hex(" ", 8)
    return write.PagePut(f"Knowledge Base/Notes/Entry {index}.md", f"# Entry {index}\n\n{words}\n".encode())


def _write_day(data, count, day):
    path = os.environ["PATH"]
    os.environ.clear()
    os.environ.update(_environment(data), PATH=path)
    root, host = data / "vault", data / "host"
    with library_scope():
        if day == 0:
            assert cell_init.run_cell_init(root, host_root=host).vault_created
            ledger(root)
            for i in range(count):
                note = _note(i, day)
                (root / note.rel).write_bytes(note.body)
            (root / DIAGRAM).write_bytes(random.Random(42).randbytes(8192 * count))
            capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
        key = None if day else f"migrate:{secrets.token_hex(32)}"
        report = cell_store.run_in_cell(root, host_root=host, key=key)
        assert report["mode"] == mode.STORE_MODE, report
        if day:
            with store_thread(root):
                edits = tuple(_note(i, day) for i in range(0, count, 100))
                commit(root, puts=edits)
                projector.store_thread_runner(root)(lambda writer: projector.drain(root, writer))
                for note in edits:
                    assert (root / note.rel).read_bytes() == note.body


@pytest.mark.timeout(900)
@pytest.mark.parametrize("count", (20, 200, 2000))
def test_repository_growth(jobs, count):  # noqa: F811
    manifests, run = jobs
    repo = Path(os.environ["RESTIC_REPOSITORY"])
    sizes = []
    for day in (0, 1):
        # A stopped volume, so neither the store nor the coordinator can change during the file walk.
        cell = multiprocessing.get_context("spawn").Process(target=_write_day, args=(cell_backup.DATA, count, day))
        cell.start()
        cell.join(360)
        if cell.is_alive():
            cell.kill()
            cell.join()
        assert cell.exitcode == 0
        # Both captures run on the same calendar day. Keep both to measure the increment before pruning.
        run(manifests.render_backup_job, retention="none")
        sizes.append(sum(p.stat().st_size for p in repo.rglob("*") if p.is_file()))
    first, second = sizes
    assert 0 < first < second
    print(f"cell backup bytes, notes={count} first={first} second={second} daily={second - first}", flush=True)
