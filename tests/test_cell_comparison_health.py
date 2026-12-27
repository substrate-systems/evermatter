"""Only the health listener exposes yesterday's fixed classes and counts."""

import asyncio
import json
import os

import pytest

from evermatter import machine_paths


def test_daily_totals_use_the_health_only_path(tmp_path):
    from starlette.responses import JSONResponse

    from evermatter import cell_read_comparison as compare, cloud_health

    now = [0]
    state = compare.Counters(tmp_path / compare.FILE_NAME, "image-one", clock=lambda: now[0])
    state.observe(compare.PAGE, compare.Decision(compare.Verdict.DIFFERS, ("truth",), True))

    async def ready(_):
        return JSONResponse({"status": "ready"})

    app = cloud_health._ReadinessOnly(ready, comparison=lambda: {"totals": state.daily()})

    async def totals():
        found = []

        async def send(message):
            found.append(message)

        await app({"type": "http", "method": "GET", "path": cloud_health.READINESS_PATH}, None, send)
        assert found[0]["status"] == 200
        payload = json.loads(found[1]["body"])
        assert payload["status"] == "ready"
        return payload[cloud_health.READ_COMPARISON_FIELD]

    assert asyncio.run(totals()) == {"totals": []}
    now[0] += compare.DAY_SECONDS
    expected = {"totals": [{"command": compare.PAGE, "verdict": "differs", "class": "truth", "count": 1}]}
    assert asyncio.run(totals()) == expected
    state.observe(compare.PAGE, compare.Decision(compare.Verdict.SAME))
    assert asyncio.run(totals()) == expected


@pytest.mark.skipif(os.name == "nt", reason="the cell restore runs on Linux")
def test_restore_discards_comparison_state_in_both_homes(tmp_path):
    from evermatter.cell_backup import STATE_EXCLUDES, discard_read_comparison_state
    from evermatter.cell_read_comparison import FILE_NAME
    from evermatter.durable_write import temporary_name

    for name in (machine_paths.NAME, machine_paths.LEGACY_NAME):
        directory = tmp_path / "host" / ".local" / "state" / name / "state" / "invented"
        directory.mkdir(parents=True)
        for file in ("cell-traffic.json", FILE_NAME, temporary_name(FILE_NAME)):
            (directory / file).write_text("{}")
    root = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        discard_read_comparison_state(root)
    finally:
        os.close(root)
    assert FILE_NAME in STATE_EXCLUDES
    assert not list(tmp_path.rglob(f"*{FILE_NAME}*"))
    assert len(list(tmp_path.rglob("cell-traffic.json"))) == 2
