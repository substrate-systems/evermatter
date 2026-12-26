"""A free, deterministic probe of a continuity case: the stages every planted page reaches before any model reads them.

    PYTHONPATH=benchmarks:src python -m membench.outcome.incidents.continuity_probe CASE --run-root DIR --out FILE

The probe seeds the case's unit as the runner does (the earlier conversation's writes and the generated distractors,
then the indexes), serves it on the loopback server, calls ``recall_context`` with each of the case's turns as the
later conversation's client does, and reads the stage report (``stage_attribution.py``). No actor and no judge run, so
it costs nothing and shows only the stages up to ``surfaced``. A ``late`` case plants its steps after the named turn's
recall, as another client's write that lands while the session is open.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from contextlib import nullcontext
from functools import partial
from pathlib import Path

from fastmcp import Client

from ..isolation import REPO_ROOT
from . import __main__ as runner
from . import continuity, distractor_template, stage_attribution, warmup
from .server import loopback_mcp
from .store import store_unit


async def _recall(server: dict, turn: str) -> tuple[float, str]:
    """One ``recall_context`` call as the client makes it: the seconds it took and its result text."""
    async with Client({"mcpServers": {"exomem": server}}) as client:
        started = time.monotonic()
        result = await client.call_tool(
            "recall_context", {"turn": turn, "response_detail": "full"}, raise_on_error=False
        )
        return time.monotonic() - started, result.content[0].text


def probe(case: dict, arm: Path, root: Path) -> dict:
    """Seed the case's unit under ``root``, recall each turn on the served vault, and return the stage report."""
    unit_started = time.monotonic()
    arm_env = {**case.get("env", {})}
    turns = case["turns"] if "turns" in case else [case["prompt"]]
    with store_unit(root, arm, arm_env) if case.get("store") else nullcontext() as store:
        _, record, work = runner.seed_unit(case, arm, root, arm_env, store, instruction=False)
        arm_side = partial(runner.run_arm_side, arm, root, arm_env=arm_env)
        mint = runner.minter(arm, root, arm_env)
        with loopback_mcp(
            root, arm, mint, remote_owner=case.get("remote_owner", False), arm_env=arm_env
        ) as server:
            warm: dict = {}
            asyncio.run(warmup.await_warm(warmup.ask_over(server), warm))
            served, latencies, replies = [], [], []
            for number, turn in enumerate(turns, 1):
                seconds, text = asyncio.run(_recall(server, turn))
                latencies.append(round(seconds, 2))
                replies.append(text)
                served += stage_attribution.served_ids([{"name": "recall_context", "result": text}])
                late = case["continuity"].get("late")
                if late and late["after_turn"] == number:
                    continuity.plant_late(
                        case, arm_side, root / "vault", work, record["continuity"]
                    )
            stages = continuity.attribute(
                case,
                record["continuity"],
                arm_side,
                root / "vault",
                calls=None,
                served=served,
                judged=None,
                answer=None,
                recall_seconds=latencies,
                replies=replies,
            )
    return {
        "case": case["id"],
        "unit_seconds": round(time.monotonic() - unit_started, 1),
        "warm_seconds": warm.get("warm_seconds"),
        "plant_seconds": record["continuity"]["plant_seconds"],
        "index_build_seconds": record["index_build_seconds"],
        "recall_replies": replies,
        **stages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("case")
    parser.add_argument(
        "--run-root", type=Path, required=True, help="an empty directory the unit is built in"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--arm", type=Path, default=REPO_ROOT, help="the checkout whose product is probed"
    )
    parser.add_argument(
        "--distractors",
        type=int,
        help="plant this many distractors instead of the case's own count",
    )
    parser.add_argument(
        "--no-template",
        action="store_true",
        help="plant the distractors in the unit through the writers, as a run without the template cache does",
    )
    args = parser.parse_args()
    distractor_template.ENABLED = not args.no_template
    (case,) = runner.load_cases([args.case])
    if args.distractors is not None:
        spread = case["continuity"].get("distractors") or {"seed": 0}
        case["continuity"]["distractors"] = {**spread, "count": args.distractors}
    args.run_root.mkdir(parents=True, exist_ok=True)
    report = probe(case, args.arm, args.run_root)
    # The replies are for comparing one run's with another's; the report keeps their sizes.
    args.out.with_suffix(".replies.json").write_text(
        json.dumps(report.pop("recall_replies"), indent=2) + "\n", encoding="utf-8"
    )
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
