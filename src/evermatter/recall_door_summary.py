"""The installed service's daily recall door summary: each door's p95 and count, and the hook's ready share.

It reads the service's own call ledger and the hook's own outcome log, and reports. It never gates and
never writes: the release it describes has already shipped. A maintainer reads it before arming a door
of the recall ratchet (``scripts/recall_ratchet.py``).

The doors, the ledger rows that stand for each, the hook's on-time states and the window all come from
the request latency contract's ``recall-door-series`` reference.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# The canary's own probe calls are not client traffic.
from .recall_canary import CANARY_CLIENT_NAME

CONTRACT_FILE = Path(__file__).with_name("request_latency_contract.json")
HOOK_EVENT = "nudge fired"


def _series(contract: dict[str, Any]) -> dict[str, Any]:
    return contract["references"]["recall-door-series"]


def _window_seconds(contract: dict[str, Any], doors: list[dict[str, Any]]) -> int:
    """The longest window among the doors' live bars: the bars are judged over it, so the summary uses it too."""
    bars = {bar["id"]: bar for bar in contract["bars"]}
    windows = [bars[bar]["window_seconds"] for door in doors for bar in door.get("live_bars", ())]
    return max(windows)


def _p95(values: list[float]) -> float | None:
    """The nearest-rank p95, the definition the live bars use."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _rows(path: Path) -> Iterable[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _instant(value: object) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def ledger_doors(ledger: Path, doors: list[dict[str, Any]], *, start: float, end: float) -> dict[str, Any]:
    """Each ledger-measured door's p95 and count over [start, end); a missing or partial ledger says so."""
    measured = [door for door in doors if door.get("ledger") and door["surface"] != "hook"]
    keys = {(door["ledger"]["tool"], door["ledger"]["rendering"]): door["id"] for door in measured}
    durations: dict[str, list[float]] = {door["id"]: [] for door in measured}
    if not ledger.is_file():
        return {"coverage": "unavailable", "doors": {door["id"]: None for door in measured}}
    oldest = None
    for row in _rows(ledger):
        at = _instant(row.get("ts_utc"))
        if at is None:
            continue
        oldest = at if oldest is None else min(oldest, at)
        if not start <= at < end or row.get("client_name") == CANARY_CLIENT_NAME:
            continue
        door = keys.get((row.get("tool"), row.get("rendering")))
        duration = row.get("total_ms", row.get("duration_ms"))
        if door and isinstance(duration, int | float):
            durations[door].append(float(duration))
    # A ledger that starts inside the window lost its older rows to rotation, or the service is new.
    coverage = "complete" if oldest is not None and oldest <= start else "partial"
    return {"coverage": coverage, "doors": durations}


def _door(door: dict[str, Any], values: list[float] | None, bars: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One door's p95 and count, and each live bar's outcome; too few samples leaves a bar unjudged (None)."""
    p95 = _p95(values) if values else None
    judged = []
    for bar_id in door.get("live_bars", ()):
        bar = bars[bar_id]
        met = None
        if p95 is not None and len(values or ()) >= bar["min_samples"]:
            met = p95 < bar["threshold_ms"] if bar["comparison"] == "<" else p95 <= bar["threshold_ms"]
        judged.append({"bar": bar_id, "threshold_ms": bar["threshold_ms"], "min_samples": bar["min_samples"],
                       "met": met})
    state = "unavailable" if values is None else ("measured" if values else "no-samples")
    return {"door": door["id"], "state": state, "samples": None if values is None else len(values),
            "p95_ms": None if p95 is None else round(p95, 1), "live_bars": judged}


def hook_share(logs: list[Path], door: dict[str, Any], *, start: float, end: float) -> dict[str, Any]:
    """The share of prompts whose session fetch was on time, from the hook's own outcome lines."""
    ready, prompts, read = 0, 0, 0
    for log in logs:
        if not log.is_file():
            continue
        read += 1
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            stamp, _, rest = line.partition(f" {HOOK_EVENT} | ")
            if not rest:
                continue
            try:
                # The hook writes local wall-clock time without a zone.
                at = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            state = next((part.split("=", 1)[1] for part in rest.split() if part.startswith("session=")), None)
            if not start <= at < end or state is None:
                continue
            prompts += 1
            ready += state in door["ready_states"]
    if not read:
        return {"door": door["id"], "state": "unavailable", "prompts": None, "ready_share": None,
                "live_ready_share": door["live_ready_share"], "met": None}
    share = ready / prompts if prompts else None
    return {"door": door["id"], "state": "measured" if prompts else "no-samples", "prompts": prompts,
            "ready_share": None if share is None else round(share, 4), "live_ready_share": door["live_ready_share"],
            "met": None if share is None else share >= door["live_ready_share"]}


def summarize(ledger: Path, hook_logs: list[Path], *, contract: dict[str, Any] | None = None,
              now: float | None = None) -> dict[str, Any]:
    """The daily summary: what it measured, over which window, from which source."""
    contract = contract or json.loads(CONTRACT_FILE.read_text(encoding="utf-8"))
    doors = _series(contract)["doors"]
    end = time.time() if now is None else now
    window = _window_seconds(contract, doors)
    start = end - window
    summary = ledger_doors(ledger, doors, start=start, end=end)
    bars = {bar["id"]: bar for bar in contract["bars"]}
    by_id = {door["id"]: door for door in doors}
    hook = next(door for door in doors if door["surface"] == "hook")
    return {
        "mode": "recall-door-summary",
        "window": {"seconds": window, "start_utc": dt.datetime.fromtimestamp(start, dt.UTC).isoformat(),
                   "end_utc": dt.datetime.fromtimestamp(end, dt.UTC).isoformat()},
        "sources": {"doors": "the service's call ledger, canary calls excluded",
                    "hook": "the hook's own outcome log"},
        "ledger_coverage": summary["coverage"],
        "doors": [_door(by_id[door], values, bars) for door, values in summary["doors"].items()],
        "hook": hook_share(hook_logs, hook, start=start, end=end),
        "gates": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ledger", type=Path, help="the service's ledger.jsonl (default: this host's call ledger)")
    parser.add_argument("--hook-log", type=Path, action="append", default=[],
                        help="a hook outcome log, evermatter-retrieve-nudge.log; repeat for each client home")
    args = parser.parse_args(argv)
    if args.ledger is None:
        from .call_ledger import ledger_path

        args.ledger = ledger_path()
    print(json.dumps(summarize(args.ledger, args.hook_log), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
