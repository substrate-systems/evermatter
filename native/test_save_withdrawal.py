"""A release drill through the live save route, the owner switch and a new worker."""

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest
from test_managed_collections_migration import loopback_coordinator
from test_read_door_service import LEASE_CREDENTIAL, created, store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_rebuild import PAGE_FAULTS
from test_save_route import FAULTS, INTAKE, _made, _observe, _times, _until_none_waits, open_every_command

from evermatter import save_route, stored_rows
from evermatter.collection_store import connection

COMMAND = "add_observation"
ON = {f"{save_route.SETTING_PREFIX}{COMMAND.upper()}": "on", "EVERMATTER_BUSY_INTAKE_AFTER_SECONDS": "600"}
pytestmark = pytest.mark.timeout(600, method="signal")

# The shared fault harness already kills the engine around its commit and drops
# its reply. Add the owner's switch at the existing commit confirmation seam.
WITHDRAWAL = """
from evermatter import save_rebuild
repair = save_rebuild.stage

def pause_after_closing(writer, command, *args):
    window = save_rebuild._windows(writer.connection).get(command)
    if window and window.audit_end is not None and Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("hold-repair").exists():
        return False
    return repair(writer, command, *args)

save_rebuild.stage = pause_after_closing

def turn_off(point, engine):
    if point == "owner-off":
        save_route.switch(("add_observation",), "off")
        Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("off-time").write_text(str(__import__("time").monotonic()))
    else:
        original_change(point, engine)

original_change, change = change, turn_off
"""

STATUS = """
import json, os
from pathlib import Path
from evermatter import save_rebuild
print(json.dumps(save_rebuild.status(Path(os.environ["EVERMATTER_VAULT_PATH"]))))
"""

PROJECTIONS = """
import json, os, sqlite3
from pathlib import Path
from evermatter import artifact_role_state, due_state
root = Path(os.environ["EVERMATTER_VAULT_PATH"])
due = due_state.load(root)
roles = {}
path = artifact_role_state.store_path(root)
if path.exists():
    with sqlite3.connect(path) as db:
        for table in ("rows", "edges", "aliases"):
            roles[table] = sorted(db.execute(f"SELECT * FROM {table}"))
print(json.dumps({"due": due_state._without_bookkeeping(due) if due else None, "roles": roles}))
"""

_TWIN_PARTS = ("vault", "state", "lease-service")


def _keep_opening(service, opening):
    """Make both arms start at the same path, with the same store and lease witness."""
    service.stop()
    opening.mkdir()
    for part in _TWIN_PARTS:
        shutil.copytree(service.root / part, opening / part, symlinks=True)
    with closing(sqlite3.connect(service.root / "coordinator.sqlite")) as held:
        with closing(sqlite3.connect(opening / "coordinator.sqlite")) as saved:
            held.backup(saved)


def _derived(service, page):
    """Read the whole contents of the fixture page's tables by their natural keys."""
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        raw, columns = stored_rows.read(conn, stored_rows.STORE, dict.fromkeys(PAGE_FAULTS))
    result = {}
    for address, row in raw.items():
        if page in address.key or page in row:
            named = dict(zip(columns[address.sink, address.table], row, strict=True))
            if address.table == "pages":
                named.pop("mtime_ns")  # the twins share bytes and have separate file clocks
            result[address] = named
    return result


def _python_twin(service, opening, candidate, pages, sent):
    rebuilt = {address: row for page in pages for address, row in _derived(service, page).items()}
    assert rebuilt
    projections = service.run(PROJECTIONS)
    assert projections["due"] is not None, "completion must cover a persisted due projection"
    service.stop()
    candidate.mkdir()
    for part in _TWIN_PARTS:
        (service.root / part).rename(candidate / part)
        shutil.copytree(opening / part, service.root / part, symlinks=True)
    with loopback_coordinator(opening, LEASE_CREDENTIAL) as url:
        service.environment["EVERMATTER_WRITER_LEASE_URL"] = url
        try:
            service.start()
            service.owner, service.intake = service.token(), service.run(INTAKE)
            for key, path, text in sent:
                _observe(service, path, text, key)
            _until_none_waits(service)
            assert _made(service)["core"] == 0
            expected = {address: row for page in pages for address, row in _derived(service, page).items()}
            differences = [address for address in rebuilt.keys() | expected.keys()
                           if rebuilt.get(address) != expected.get(address)]
            assert not differences, differences[:10]
            assert projections["roles"] == service.run(PROJECTIONS)["roles"]
            return len(expected), len({address.table for address in expected})
        finally:
            service.stop()


def test_owner_off_during_a_save_and_restart_during_its_rebuild(tmp_path, built_engine):  # noqa: F811
    with store_mode_service(tmp_path / "cell", built_engine) as service:
        open_every_command(service)
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        faults = FAULTS.replace('"involvement", "stuck"), []', '"involvement", "stuck", "owner-off"), []')
        (packages / "save_faults.py").write_text(faults + WITHDRAWAL)
        service.start()
        service.owner, service.intake = service.token(), service.run(INTAKE)
        page = created(service, "Invented tide checks", "Keep a list of tide observations.")["path"]
        chart = created(service, "Invented tide chart", "A chart of high water.")["path"]
        opening = tmp_path / "opening"
        _keep_opening(service, opening)
        service.start(**ON)
        service.owner, service.intake = service.token(), service.run(INTAKE)

        sent = []

        def core_accepted() -> bool:
            before = _made(service)["core"]
            key = f"opening-{len(sent)}"
            statement = f"At invented station {len(sent)}, see [[Invented tide chart]]."
            _observe(service, page, statement, key)
            sent.append((key, page, statement))
            _until_none_waits(service)
            return _made(service)["core"] > before

        service.until(core_accepted, 120)
        windows = service.run(STATUS)
        assert COMMAND in windows, "the route granted Rust a save before recording its opening"
        opened = windows[COMMAND]
        assert opened["state"] == "open"

        lost = "The engine's answer dropped after it saved."
        (service.root / "fault").write_text("lost")
        _observe(service, page, lost, key="lost-answer")
        sent.append(("lost-answer", page, lost))
        assert _times(service, page, lost) == 1
        service.until(core_accepted, 120)

        held = service.root / "hold-repair"
        held.touch()
        (service.root / "fault").write_text("owner-off")
        statement = "The operator withdrew the engine during its save."
        off = service.root / "off-time"
        next_text = "Python saved while the repair was held."
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(_observe, service, page, statement, "withdrawn-save") for _ in range(2)]
            service.until(off.exists, 10)
            reply = _observe(service, chart, next_text, key="python-next")
            elapsed = time.monotonic() - float(off.read_text())
            assert reply.get("state") != "queued", reply
            for call in calls:
                try:
                    call.result()
                except httpx.HTTPError:
                    # A lost connection is retried below with the same save key.
                    pass
        assert elapsed < 5, f"Python's next save took {elapsed:.3f}s from off"
        _observe(service, page, statement, key="withdrawn-save")
        sent.extend((("withdrawn-save", page, statement), ("python-next", chart, next_text)))
        assert _times(service, page, statement) == 1
        assert _times(service, chart, next_text) == 1
        service.until(lambda: service.run(STATUS)[COMMAND]["state"] == "rebuilding", 30)
        owed = service.run(STATUS)[COMMAND]
        assert owed["audit_start"] == opened["audit_start"]
        assert owed["audit_end"] > owed["audit_start"]
        assert owed["completed_at"] is None

        # Hard restart, so coverage cannot come from an orderly shutdown flush.
        worker = service.pid("worker")
        os.kill(worker, signal.SIGKILL)
        service.until(lambda: service.pid("worker") not in (0, worker)
                      and service.get("/health/ready").status_code == 200, 120)
        assert service.run(STATUS)[COMMAND]["audit_end"] == owed["audit_end"]
        held.unlink()
        service.until(lambda: service.run(STATUS)[COMMAND]["state"] == "completed", 120)
        finished = service.run(STATUS)[COMMAND]
        assert finished["audit_end"] == finished["audit_through"]
        for _key, path, text in sent:
            assert _times(service, path, text) == 1
        compared_rows, compared_tables = _python_twin(service, opening, tmp_path / "mixed", (page, chart), sent)
        print(json.dumps({"drill": "live-off-restart", "distinct_saves": len(sent),
                          "audit_rows": finished["audit_end"] - finished["audit_start"],
                          "next_python_seconds": elapsed,
                          "compared_rows": compared_rows, "compared_tables": compared_tables}))
