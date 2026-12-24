"""Processor time of two arms, compared request by request.

Two arms stand ready, each in a box of its own. Each request goes to both, one after the other, and the first place
changes with each pair of a kind. The processor time of a request is that of the whole box, from the call until the box
is quiet again, less what the box uses when nobody asks. That idle rate is measured before the first and after the last
request, and the mean of the two counts.

``compare(ask, cpu, requests, *, arms, quiet)``:

- ``ask``: a mapping from the arm to ``function(request) -> {"status", "by", "why", "reply"}``, as ``Arm.ask`` is. In place
  of ``by`` and ``why`` it can give a function ``who``, which is asked for both when the time of the request is taken.
- ``cpu``: a mapping from the arm to ``function() -> int``, the processor time of its box so far, in nanoseconds.
- ``requests``: lines of a plan; ``user_cost.plan --for-pairs`` writes one.
- ``arms``: two names. To compare an arm with itself, give two boxes of it two names, such as ``worker`` and
  ``worker-again``. One name given twice sends each request twice to one box, and the second meets the cache of the first.
- ``quiet``: ``function(arm, saving) -> bool``. It returns True when the box is quiet, and False when it gave up. With
  ``saving`` it waits for the work after a save as well. ``settled(cpu)`` makes such a function.

``summary`` calculates the result again from the lines alone. The ratio is the ratio of the means, second arm over first
arm, and not the mean of the ratios. Its interval holds 95% of 2,000 draws of the pairs, with a fixed seed. Up to five
unknown pairs of a hundred are left out and counted, and the ratio stands beside it with each of them at its worst.

``python -m user_cost.pairs --arms worker mix --store STORES --plan pairs-plan.jsonl --engine FILE --out OUT`` starts the
two arms, compares them, and adds the lines to ``OUT/pairs.jsonl`` and what it knows of the two boxes to
``OUT/pairs-arms.jsonl``. ``worker-again`` is a second box of ``worker``.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import random
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

SAVING = frozenset({"observation", "note", "edit"})
DRAWS = 2_000
SEED = 7
#: A difference counts when it is over one part in ten and the interval does not hold 1.
REAL_OVER = 10
#: At most this many of a hundred pairs may be unknown. Then the ratio is that of the others, and a difference is real only
#: when it stays on its side with every unknown time set to the worst one that was seen, for either arm.
UNKNOWN_OF_100 = 5

#: Ends the name of a second box of an arm.
AGAIN = "-again"

Quiet = Callable[[str, bool], bool]


def now() -> int:
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def settled(
    cpu: Mapping[str, Callable[[], int]], *, look: float = 0.05, calm: float = 0.25, calm_after_save: float = 2.0,
    share: float = 0.03, limit: float = 120.0, clock: Callable[[], int] = now, sleep: Callable[[float], None] = time.sleep,
) -> Quiet:
    """A box is quiet when it used at most ``share`` of one processor for ``calm`` seconds, or ``calm_after_save``.

    After ``limit`` seconds it gives up. ``share`` has to lie over the idle rate of the box: ``compare`` prints that rate.
    """
    def quiet(arm: str, saving: bool) -> bool:
        span = int((calm_after_save if saving else calm) * 1e9)
        begun = clock()
        looks = [(begun, cpu[arm]())]
        while clock() - begun < limit * 1e9:
            sleep(look)
            looks.append((clock(), cpu[arm]()))
            # The newest look that is at least one span old.
            while len(looks) > 1 and looks[-1][0] - looks[1][0] >= span:
                looks.pop(0)
            passed = looks[-1][0] - looks[0][0]
            if passed >= span and looks[-1][1] - looks[0][1] <= share * passed:
                return True
        return False

    return quiet


def compare(
    ask: Mapping[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]], cpu: Mapping[str, Callable[[], int]],
    requests: Iterable[Mapping[str, Any]], *, arms: Sequence[str], quiet: Quiet, idle_seconds: float = 10.0,
    clock: Callable[[], int] = now, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """The pairs as lines of ``pairs.jsonl``, the result for each kind, and the idle rate of each arm."""
    first_arm, second_arm = arms
    sides = (first_arm, second_arm)

    def idle_rates() -> list[float | None]:
        # Both boxes over the same time; two names of one box give one rate twice.
        calm = [quiet(arm, True) for arm in sides]
        begun, before = clock(), [cpu[arm]() for arm in sides]
        sleep(idle_seconds)
        after, passed = [cpu[arm]() for arm in sides], clock() - begun
        return [(new - old) / passed if ok and passed > 0 else None
                for ok, old, new in zip(calm, before, after, strict=True)]

    def one(side: int, request: Mapping[str, Any]) -> dict[str, Any]:
        arm = sides[side]
        used, begun = cpu[arm](), clock()
        answer = ask[arm](request)
        answered = clock()
        calm = quiet(arm, request["kind"] in SAVING)
        ended, used = clock(), cpu[arm]() - used
        by, why = answer["who"]() if "who" in answer else (answer.get("by"), answer.get("why"))
        if answer["status"] != "ok":
            # A request that was not served did not do the work, so its time compares with nothing.
            why, used = f"{answer['status']}: {why or 'no reason given'}", None
        elif not calm:
            why, used = "the box did not get quiet", None
        return {"used": used, "passed": ended - begun, "wall": answered - begun, "by": by, "why": why}

    before = idle_rates()
    taken: list[tuple[str, int, int, dict[int, dict[str, Any]]]] = []
    turns: dict[str, int] = defaultdict(int)
    for request in requests:
        kind = request["kind"]
        first = turns[kind] % 2
        turns[kind] += 1
        taken.append((kind, turns[kind], first, {side: one(side, request) for side in (first, 1 - first)}))
    after = idle_rates()
    rates = [None if old is None or new is None else (old + new) / 2 for old, new in zip(before, after, strict=True)]
    lines = []
    for kind, pair, first, looks in taken:
        both = [looks[0], looks[1]]
        lines.append({
            "kind": kind, "pair": pair, "first": sides[first], "arms": list(sides),
            "cpu": [None if look["used"] is None or rate is None else round(look["used"] - rate * look["passed"])
                    for look, rate in zip(both, rates, strict=True)],
            "wall": [look["wall"] for look in both], "by": [look["by"] for look in both],
            "why": [look["why"] or (None if rate is not None else "the idle rate of the box is unknown")
                    for look, rate in zip(both, rates, strict=True)],
        })
    return {
        "arms": list(sides), "pairs": lines, "kinds": summary(lines),
        "idle": [{"arm": arm, "before": old, "after": new, "used": rate}
                 for arm, old, new, rate in zip(sides, before, after, rates, strict=True)],
    }


def summary(lines: Iterable[Mapping[str, Any]], *, draws: int = DRAWS, seed: int = SEED) -> dict[str, dict[str, Any]]:
    """The result for each kind, from the lines of one couple of arms."""
    kinds: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    couples = set()
    for line in lines:
        kinds[line["kind"]].append(line)
        couples.add(tuple(line["arms"]))
    if len(couples) > 1:
        raise ValueError(f"pairs of more than one couple of arms: {sorted(couples)}")
    return {kind: _of_kind(rows, draws, f"{seed}:{kind}") for kind, rows in kinds.items()}


def _of_kind(rows: list[Mapping[str, Any]], draws: int, seed: str) -> dict[str, Any]:
    costs = [row["cpu"] for row in rows]
    unknown = sum(None in cost for cost in costs)
    singles = [cost[1] / cost[0] for cost in costs if None not in cost and cost[0] > 0]
    out: dict[str, Any] = {
        "pairs": len(rows), "unknown": unknown, "mean": [None, None], "ratio": None, "interval": None,
        "lowest": min(singles, default=None), "highest": max(singles, default=None), "real": None, "why_not": None,
        "with_unknown": None,
        "rust": [sum(row["by"][side] == "rust" for row in rows) / len(rows) for side in (0, 1)],
    }
    known = [cost for cost in costs if None not in cost]
    for side in (0, 1):
        if len(known) == len(costs) or all(cost[side] is not None for cost in costs):
            out["mean"][side] = sum(cost[side] for cost in costs) / len(costs)
    if unknown * 100 > UNKNOWN_OF_100 * len(rows) or not known:
        # So many could be the slow requests of one arm.
        out["why_not"] = f"the processor time of {unknown} of {len(rows)} pairs is unknown"
        return out
    if unknown:
        # The two ends: each unknown time as bad as the worst one seen for one arm and as good as the best for the other.
        ends = []
        for worse in (0, 1):
            fill = [(max if side == worse else min)(cost[side] for cost in known) for side in (0, 1)]
            sums = [sum(fill[side] if cost[side] is None else cost[side] for cost in costs) for side in (0, 1)]
            ends.append(sums[1] / sums[0] if sums[0] > 0 else None)
        out["with_unknown"] = ends
        out["mean"] = [sum(cost[side] for cost in known) / len(known) for side in (0, 1)]
        costs = known
    if min(out["mean"]) <= 0:
        out["why_not"] = "a mean is not over the idle rate"
        return out
    out["ratio"] = out["mean"][1] / out["mean"][0]
    rng = random.Random(seed)
    ratios = []
    for _ in range(draws):
        drawn = rng.choices(costs, k=len(costs))
        below = sum(cost[0] for cost in drawn)
        if below <= 0:
            out["why_not"] = "the mean of a draw is not over the idle rate"
            return out
        ratios.append(sum(cost[1] for cost in drawn) / below)
    ratios.sort()
    low, high = ratios[int(draws * 0.025)], ratios[draws - 1 - int(draws * 0.025)]
    out["interval"] = [low, high]
    # In whole numbers, so that exactly 10% is not over 10%.
    first, second = (sum(cost[side] for cost in costs) for side in (0, 1))
    out["real"] = abs(second - first) * REAL_OVER > first and not low <= 1 <= high
    if out["real"] and unknown:
        out["real"] = all(end is not None and (end > 1) == (second > first) and end != 1 for end in out["with_unknown"])
    return out


# -- the program -------------------------------------------------------------------------------------------------------


def _stand(given: argparse.Namespace, name: str, box: Any) -> Any:
    """The arm in its box, warm and at rest. A run warms it with its own plan; here no request of the plan may come twice."""
    from . import run, stores

    arm = run.arm_for(given, name.removesuffix(AGAIN), box.name)
    arm.start(box)
    if getattr(arm, "root", None) is not None:
        stores.warm(arm)
        stores.rest(arm.root, alive=arm.processes)
    return arm


def measure(given: argparse.Namespace) -> bool:
    """Compare the two arms and write what was found. False when something of an arm was not as it should be."""
    from . import arms, encoder, run
    from . import box as boxes

    names = tuple(given.arms)
    for folder in (given.out, boxes.WORK):
        run.on_a_disk(folder)
    boxed: dict[str, Any] = {}
    stood: dict[str, Any] = {}
    model = encoder.small() if given.encoder is None else given.encoder
    told: dict[str, Any] = {"arms": list(names), "commit": arms.commit(), "began": run.utc(), "machine": run.machine(),
                            "plan_sha256": run.sha256(given.plan), "engine_sha256": run.sha256(given.engine),
                            "encoder": encoder.label(model), "encoder_sha256": encoder.sha256(model), "why_not": []}
    try:
        for name in names:
            boxed[name] = boxes.make(f"pairs-{name}")
            stood[name] = _stand(given, name, boxed[name])
        began = {name: run.identities(arm.processes()) for name, arm in stood.items()}
        told["settings"] = {name: arms.switches(arm.processes()) for name, arm in stood.items()}

        def ask(name: str, request: Mapping[str, Any]) -> dict[str, Any]:
            arm = stood[name]
            # The reading of the counters of `mix` is work of its box that no user asks for.
            mixed = getattr(arm, "mixed", False)
            return arms.settled(argparse.Namespace(ask=functools.partial(arm.ask, later=True)) if mixed else arm, request)[0]

        cpu = {name: box.reader.cpu for name, box in boxed.items()}
        requests = [json.loads(line) for line in given.plan.read_text(encoding="utf-8").splitlines() if line]
        found = compare({name: functools.partial(ask, name) for name in names}, cpu, requests, arms=names,
                        quiet=settled(cpu, share=given.share), idle_seconds=given.idle_seconds)
        told["idle"] = found["idle"]
        for name, arm in stood.items():
            told["why_not"] += [f"{name}: {why}" for why in (arm.health() if hasattr(arm, "health") else [])]
            if run.identities(arm.processes()) != began[name]:
                told["why_not"].append(f"{name}: its processes changed")
        # Pairs that do not count stay, under a name that the report does not read.
        for line in found["pairs"]:
            run.add_line(given.out / ("pairs-void.jsonl" if told["why_not"] else "pairs.jsonl"), line)
        told["kinds"] = {kind: {key: row[key] for key in ("pairs", "unknown", "ratio", "interval", "real", "why_not")}
                         for kind, row in found["kinds"].items()}
    except BaseException as error:  # noqa: BLE001 - what is known is written in any case
        told["why_not"].append(f"broke off: {type(error).__name__}: {str(error)[:600]}")
        if not isinstance(error, Exception):
            raise
    finally:
        for name in names:
            try:
                if name in stood:
                    stood[name].stop()
            finally:
                if name in boxed:
                    boxed[name].close()
        run.add_line(given.out / "pairs-arms.jsonl", {**told, "ended": run.utc()})
    print(json.dumps({name: told.get(name) for name in ("arms", "idle", "kinds", "why_not")}), flush=True)
    return not told["why_not"]


def main(argv: list[str] | None = None) -> int:
    from . import arms, run
    from . import box as boxes

    argv = sys.argv[1:] if argv is None else argv
    parser = run.shared("python -m user_cost.pairs")
    parser.add_argument("--arms", nargs=2, required=True, metavar=("FIRST", "SECOND"))
    parser.add_argument("--store", type=Path, required=True, help="the folder that user_cost.stores built")
    parser.add_argument("--idle-seconds", type=float, default=60.0, help="how long the idle rate is measured, twice")
    parser.add_argument("--share", type=float, default=0.03, help="of one processor: under it a box is quiet")
    given = parser.parse_args(argv)
    known = [name.removesuffix(AGAIN) for name in given.arms]
    if set(known) - set(arms.NAMES) or given.arms[0] == given.arms[1]:
        parser.error(f"--arms takes two different names of {', '.join(arms.NAMES)}, each also with {AGAIN} behind it")
    if len({arms.MODES[name] for name in known}) != 1:
        parser.error("the two arms serve the vault in two forms, and only arms of one form are compared")
    if "engine" in known and given.recording is None:
        parser.error("the arm `engine` needs --recording, of the plan of the pairs")
    run.make_out(given.out)
    if os.geteuid() == 0:  # the arms and what is written belong to the ordinary user, as in a run
        return boxes.run_as_user([sys.executable, "-m", "user_cost.pairs", *argv], env=boxes.environment()).wait()
    return 0 if measure(given) else 1


if __name__ == "__main__":
    sys.exit(main())
