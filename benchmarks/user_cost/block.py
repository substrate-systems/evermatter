"""The arms of a set, side by side on one machine, each in its own box and begun some minutes after the one before.

`python -m user_cost.block`. The order turns by one place with each block, so over the blocks every arm stands at every
place. An arm that fails does not end the others. When the last one has its last sample, the kernel's share that could
be taken back is read for all of them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import arms, run

#: An arm that stands twice in a set shows how much two runs of the same thing differ. Its two places lie apart.
SETS = {
    "store": ("worker", "worker-lean", "service", "mix", "engine", "worker", "worker-lean"),
    "files": ("cell", "cell-lean", "cell", "cell-lean"),
}


def turned(name: str, block: int) -> list[tuple[str, int, bool]]:
    """The arms of a set in the order of this block: the arm, its place from 1, and whether it is its second run."""
    places = SETS[name]
    turn = (block - 1) % len(places)
    order = places[turn:] + places[:turn]
    return [(arm, place + 1, arm in order[:place]) for place, arm in enumerate(order)]


def met(out: Path, names: list[str]) -> list[str]:
    """The pairs of runs whose bursts met. Each then ran on processors that the other used as well."""
    bursts = []
    for name in names:
        try:
            told = json.loads((out / name / "run.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        bursts += [(phase["begin"], phase["end"], name) for phase in told["phases"] if phase["name"] == "burst"]
    bursts.sort()
    return [f"{one} and {two}" for (_, end, one), (begin, _, two) in zip(bursts, bursts[1:], strict=False) if begin < end]


def too_late(plan: Path, seconds: dict[str, float]) -> str | None:
    """Why no run of this plan can be whole: a request that is due after its phase is not sent."""
    latest: dict[str, float] = {}
    for line in plan.read_text(encoding="utf-8").splitlines():
        request = json.loads(line)
        latest[request["phase"]] = max(latest.get(request["phase"], 0.0), request["at_ms"] / 1000)
    for phase, at in latest.items():
        if phase not in run.CUT and at > seconds.get(phase, at):
            return f"a request of {phase} is due after {at:g} s, and the phase has {seconds[phase]:g} s"
    return None


def main(argv: list[str] | None = None) -> int:
    made = run.parser("python -m user_cost.block")
    made.add_argument("--set", choices=sorted(SETS), required=True)
    made.add_argument("--stores", type=Path, required=True, help="the folder that user_cost.stores built")
    made.add_argument("--minutes-apart", type=float, default=4.0)
    given = made.parse_args(argv)
    if "engine" in SETS[given.set] and given.recording is None:
        made.error("the set `store` holds the arm `engine`, which needs --recording")
    if refusal := too_late(given.plan, given.phase_seconds):
        made.error(refusal)
    run.make_out(given.out)
    shared = ["--block", given.block, "--store", given.stores, "--plan", given.plan, "--out", given.out,
              "--engine", given.engine, "--engine-memory-mb", given.engine_memory_mb,
              "--door-memory-mb", given.door_memory_mb,
              "--phase-seconds", ",".join(f"{name}={seconds}" for name, seconds in given.phase_seconds.items())]
    for option in ("recording", "encoder"):
        if getattr(given, option) is not None:
            shared += [f"--{option}", getattr(given, option)]
    order = turned(given.set, given.block)
    codes = run.beside([
        ((place - 1) * given.minutes_apart * 60,
         [*map(str, shared), "--arm", arm, "--order", str(place), *(["--again"] if again else [])])
        for arm, place, again in order])
    names = [run.run_name(arm, given.block, place, again) for arm, place, again in order]
    print(json.dumps({"block": given.block, "set": given.set, "runs": dict(zip(names, codes, strict=True)),
                      "bursts_met": met(given.out, names)}))
    return 0 if not any(codes) else 1


assert set(arms.NAMES) == {arm for places in SETS.values() for arm in places}

if __name__ == "__main__":
    sys.exit(main())
