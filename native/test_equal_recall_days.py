"""Compare whole recalls across the boundaries of the owner's agenda.

For a longer sweep, set EVERMATTER_DAY_SEEDS to comma-separated integers and
EVERMATTER_DAY_REQUESTS to the number of requests per store.
Set EVERMATTER_DAY_EDGE to an ISO date to replay a particular calendar boundary.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import random
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import test_recall_day_parity as day
import test_recall_parity as recall
from test_agenda import AGREED
from test_recall_day_hunt import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    hunt,
    packets,
    release,
    runtime_dir,
    vault_root,
)

pytestmark = pytest.mark.parametrize("engine", [1 << 30], indirect=True)

# The offsets include half-hour clock changes, midnight gaps and opposite sides of the date line.
ZONES = (None, "Australia/Lord_Howe", "America/Santiago", "Asia/Kathmandu", "Pacific/Kiritimati", "Etc/GMT+12")
MONTH_STARTS = (dt.date(2028, 3, 1), dt.date(2029, 1, 1), dt.date(2030, 5, 1), dt.date(2030, 9, 1))


def _populate(hunt, pick: random.Random, edge: dt.date, zone: str | None) -> None:  # noqa: F811
    plan = day.followed(day.dated_plan(), day._FOLLOW, day._FIELDS).replace("strategy: markdown-items", "strategy: sqlite")
    visits = day.visits().replace("ends: finishes", "ends: finishes, due: due").replace(
        "    phase: {type: string}", "    due: {type: datetime}\n    phase: {type: string}")
    plans, records = [], []
    for number in range(pick.randint(13, 23)):
        start = edge + dt.timedelta(days=pick.choice((-8, -2, -1, 0, 1, 6, 7, 8)))
        finish = start + dt.timedelta(days=pick.choice((0, 1, 3, 8)))
        item = {"title": f"Lantern {number} · ☃", **pick.choice((
            AGREED, {"status": "waiting"}, {"status": "candidate"}, {"status": "cancelled"},
        ))}
        item.update({name: value.isoformat() for name, value in (
            ("window_start", start), ("window_end", finish), ("deadline", start),
        ) if pick.randrange(2)})
        if pick.randrange(2):
            item.update(who=pick.choice(("me", "programme")), snooze_until=finish.isoformat(), snooze_note="After frost")
        plans.append(item)

        local = dt.datetime.combine(start, dt.time(), ZoneInfo(zone or "UTC"))
        instant = local.astimezone(dt.UTC) + dt.timedelta(microseconds=pick.choice((-1, 0, 1)))
        clock = dt.timezone(dt.timedelta(minutes=pick.choice((-210, 0, 345))))
        written = instant.astimezone(clock).isoformat()
        visit = {"title": f"Lantern visit {number}", "phase": "cancelled" if pick.randrange(4) == 0 else "booked"}
        visit.update({name: value for name, value in (
            ("begins", written), ("finishes", finish.isoformat()), ("due", written),
        ) if pick.randrange(2)})
        if "begins" not in visit:
            visit["due"] = written
        records.append(visit)

    hunt.ledger(plan, "Lantern Plan", plans, day.CID)
    hunt.ledger(visits, "Lantern Visits", records, day.VISITS)
    assert (hunt.counts["collections"], hunt.counts["rows"]) == (2, len(plans) + len(records))


@pytest.mark.parametrize("seed", [int(seed) for seed in os.environ.get("EVERMATTER_DAY_SEEDS", "1489").split(",")])
def test_generated_day_recalls_match_python(hunt, seed: int, tmp_path: Path, request):  # noqa: F811
    pick = random.Random(seed)
    edge_override = os.environ.get("EVERMATTER_DAY_EDGE")
    edges = (dt.date.fromisoformat(edge_override),) if edge_override else MONTH_STARTS
    edge = pick.choice(edges)
    home = pick.choice(ZONES[1:])
    count = int(os.environ.get("EVERMATTER_DAY_REQUESTS", "8"))
    wrong = []

    async def scenario() -> None:
        await asyncio.to_thread(_populate, hunt, pick, edge, home)
        await hunt.settle({f"{day.PEOPLE}/Tavin Rill.md": day._person("Tavin Rill", day.key(1600))})
        for index in range(count):
            hunt.zone = pick.choice(ZONES) if index % 2 else home
            date = edge + dt.timedelta(days=pick.choice((-1, 0, 0, 1)))
            midnight = dt.datetime.combine(date, dt.time(), ZoneInfo(hunt.zone or "UTC"))
            hunt.now = midnight.astimezone(dt.UTC) + dt.timedelta(seconds=pick.choice((-1, 0, 1)))
            args = {"turn": "What is due, planned, overdue or waiting?", "max_chars": pick.choice((
                500, 900, 1_500, 3_000, 8_000, 40_000,
            ))}
            python, engine = await hunt.ask(args)  # noqa: F811
            if engine is not None and (found := recall.difference(python, engine)):
                wrong.append(f"request {index}, {hunt.now.isoformat()}, {hunt.zone}, {args}\n{found}")

    hunt.run(scenario)
    counts = dict(sorted(hunt.counts.items()))
    print(f"seed {seed}, {count} requests: {counts}")
    request.node.user_properties.append(("day_recall_counts", counts))
    assert hunt.counts["served"] and "refused:None" not in counts, counts
    assert sum(value for key, value in counts.items() if key == "served" or key.startswith("refused:")) == count
    if wrong:
        report = tmp_path / "day-recall-differences.txt"
        report.write_text("\n\n".join(wrong), encoding="utf-8")
        pytest.fail(f"{len(wrong)} differences for seed {seed}, full report in {report}\n{wrong[0]}")
