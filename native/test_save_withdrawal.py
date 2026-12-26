"""A release drill through the live save route, the owner switch and a new worker."""

from __future__ import annotations

import json
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from test_read_door_service import created, store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import FAULTS, INTAKE, _made, _observe, _times, _until_none_waits, open_every_command

from evermatter import save_route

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


def test_owner_off_during_a_save_and_restart_during_its_rebuild(tmp_path, built_engine):  # noqa: F811
    with store_mode_service(tmp_path / "cell", built_engine) as service:
        open_every_command(service)
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        faults = FAULTS.replace('"involvement", "stuck"), []', '"involvement", "stuck", "owner-off"), []')
        (packages / "save_faults.py").write_text(faults + WITHDRAWAL)
        service.start(**ON)
        service.owner, service.intake = service.token(), service.run(INTAKE)
        page = created(service, "Invented tide checks", "Keep a list of tide observations.")["path"]
        created(service, "Invented tide chart", "A chart of high water.")

        observations = []
        def core_accepted() -> bool:
            before = _made(service)["core"]
            statement = f"The chart was compared at invented station {len(observations)}."
            _observe(service, page, statement, key=f"opening-{len(observations)}")
            observations.append(statement)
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
        assert _times(service, page, lost) == 1

        held = service.root / "hold-repair"
        held.touch()
        (service.root / "fault").write_text("owner-off")
        statement = "The operator withdrew the engine during its save."
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(_observe, service, page, statement, "withdrawn-save") for _ in range(2)]
            for call in calls:
                try:
                    call.result()
                except httpx.HTTPError:
                    # A lost connection is retried below with the same save key.
                    pass
        off = service.root / "off-time"
        assert off.exists(), "the withdrawal must happen inside core confirmation"
        _observe(service, page, "Python saved while the repair was held.", key="python-next")
        elapsed = time.monotonic() - float(off.read_text())
        assert elapsed < 5, f"Python's next save took {elapsed:.3f}s from off"
        _observe(service, page, statement, key="withdrawn-save")
        assert _times(service, page, statement) == 1
        assert _times(service, page, "Python saved while the repair was held.") == 1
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
        for text in [*observations, lost, statement, "Python saved while the repair was held."]:
            assert _times(service, page, text) == 1
        print(json.dumps({"drill": "live-off-restart", "distinct_saves": len(observations) + 3,
                          "audit_rows": finished["audit_end"] - finished["audit_start"],
                          "next_python_seconds": elapsed}))
