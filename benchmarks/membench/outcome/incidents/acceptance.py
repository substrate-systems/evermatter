"""Play the acceptance journeys on one release candidate and write the evidence a release cut reads.

    PYTHONPATH=benchmarks:src python -m membench.outcome.incidents.acceptance --checkout . --sha <commit> \\
        --budget-usd 5 --out /tmp/acceptance

The acceptance journeys are the journey cases that say ``acceptance: true``. Each runs as its own run of the
incidents runner, on the checkout as arm ``candidate``, with Claude Code as the actor and Evermatter's MCP tools as
its only surface. One Claude login signs in the actor and the blind judge.

Each journey plays once. One play of a real agent can miss, so this run decides nothing about the release: the release
cut settles each journey over the runs of its source (``scripts/release_evidence.py``, ``settle_journeys``).

``summary.json`` in ``--out`` gives each journey one status (``STATUSES``):

- ``passed``: every step passed.
- ``failed``: a step failed, whatever stopped the play later.
- ``timed-out``: a session or the play ran out of time. A product that hangs looks the same.
- ``harness-fault``: the runner could not grade the journey (a crash, an expired login, a judge error).
- ``cap-reached``: the spend cap stopped the journey.
- ``unavailable``: the model provider did not serve the journey: an outage, a network fault or a usage limit.

``--out`` also gets ``journeys/``, one file per journey with each step's verdict and checks. Those files and the summary
are public: they hold no cost, no raw session stream and no fault text, and they give a usage limit of the account the
same name as an outage.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from ..faults import UNSERVED
from . import journey, spend
from .__main__ import STEPS_FILE, load_cases

#: The summary's layout version; a reader refuses another.
SCHEMA = 1
#: The arm name the runner records for the candidate.
ARM = "candidate"
ACTOR, SURFACE = "claude", "mcp"
#: How long one play may run, in seconds. The runner bounds each turn itself; this bounds the whole play.
PLAY_TIMEOUT_SECONDS = 60 * 60
#: How long a stopped runner may take to end its own server.
STOP_WAIT_SECONDS = 60

#: A journey's status after its play; release_evidence.py reads exactly these.
STATUSES = ("passed", "failed", "timed-out", "harness-fault", "cap-reached", "unavailable")


def classify(record: dict | None, kept: dict | None, exit_code: int | None) -> tuple[str, list[str]]:
    """One play's status and its failed steps, from the runner's structured record.

    ``record`` is the unit's result line, ``kept`` its steps and ``exit_code`` the runner's (None when the play
    timed out). Only fields the runner sets read here; no model output does.
    """
    steps = (kept or {}).get("steps", [])
    failed = [step["session"] for step in steps if step["status"] == "failed"]
    if failed:
        return "failed", failed
    if exit_code is None:
        return "timed-out", []
    if record is None:
        return "harness-fault", []
    fault_classes = {record.get("fault_class"), *(step.get("fault_class") for step in steps)}
    if "timeout" in fault_classes:
        return "timed-out", []
    if fault_classes.intersection(UNSERVED):
        return "unavailable", []
    if record.get("cap_stop"):
        return "cap-reached", []
    if record.get("passed") is True:
        return "passed", []
    return "harness-fault", []


def read_play(run_root: Path) -> tuple[dict | None, dict | None, dict | None]:
    """The play's result line, its steps and the run's spend; None for any the runner did not write.

    A play that was killed left no result line, and its unit's ``STEPS_FILE`` holds the steps it had graded.
    """
    results = run_root / "results.jsonl"
    lines = results.read_text().splitlines() if results.exists() else []
    record = json.loads(lines[-1]) if lines else None
    ended = run_root / "units" / record["unit"] / record["journey"] if record and record.get("journey") else None
    graded = [ended] if ended else sorted(run_root.glob(f"units/*/{STEPS_FILE}"))
    kept = json.loads(graded[0].read_text()) if graded and graded[0].exists() else None
    manifest = run_root / "manifest.json"
    spent = json.loads(manifest.read_text()).get("spend") if manifest.exists() else None
    return record, kept, spent


def public_steps(kept: dict | None) -> list[dict]:
    """Each step as the public evidence keeps it: the fields named here and no other (see the module's docstring)."""
    return [
        {
            **{key: step.get(key) for key in ("step", "session", "status", "checks")},
            "fault_class": "unavailable" if step.get("fault_class") in UNSERVED else step.get("fault_class"),
            "expected_vs_observed": [
                entry for entry in step.get("expected_vs_observed") or () if entry.get("check") != "judge"
            ],
        }
        for step in (kept or {}).get("steps", [])
    ]


def play(case_id: str, cap: spend.SpendCap, args: argparse.Namespace) -> dict:
    """Play one journey once through the incidents runner, under what the cap leaves; the journey's evidence entry."""
    if cap.refusal():
        return {"id": case_id, "status": "cap-reached", "failed_steps": []}
    run_root, budget = args.out / case_id, cap.remaining()
    argv = [
        sys.executable,
        "-m",
        "membench.outcome.incidents",
        "--arm",
        f"{ARM}={args.checkout}",
        "--actor",
        ACTOR,
        "--surface",
        SURFACE,
        "--repeats",
        "1",
        "--case",
        case_id,
        "--run-root",
        str(run_root),
        "--budget-usd",
        f"{budget:.6f}",
    ]
    with run_root.with_name(run_root.name + ".log").open("w") as handle:
        # A kill skips the runner's own clean-up and leaves its server running, so a stop comes first.
        runner = subprocess.Popen(argv, cwd=args.checkout, stdout=handle, stderr=subprocess.STDOUT)  # noqa: S603
        try:
            exit_code: int | None = runner.wait(timeout=PLAY_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            exit_code = None
        finally:
            if runner.poll() is None:
                runner.terminate()
                try:
                    runner.wait(timeout=STOP_WAIT_SECONDS)
                except subprocess.TimeoutExpired:
                    runner.kill()
                    runner.wait()
    record, kept, spent = read_play(run_root)
    cap.merge(spent, budget)
    status, failed = classify(record, kept, exit_code)
    public = args.out / "journeys"
    public.mkdir(exist_ok=True)
    (public / f"{run_root.name}.json").write_text(json.dumps(public_steps(kept), indent=1) + "\n")
    return {
        "id": case_id,
        "status": status,
        "failed_steps": failed,
        "exit_code": exit_code,
        "steps": (kept or {}).get("counts"),
        "model": (record or {}).get("model"),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m membench.outcome.incidents.acceptance")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--sha", required=True, help="the candidate commit; the checkout must be at it")
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.checkout, args.out = args.checkout.resolve(), args.out.resolve()
    head = subprocess.run(  # noqa: S603, S607 - fixed git argv
        ["git", "-C", str(args.checkout), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if head != args.sha:
        raise SystemExit(f"--sha {args.sha}: the checkout is at {head}")
    args.out.mkdir(parents=True, exist_ok=False)
    os.environ.setdefault(
        "PYTHONPATH", f"{args.checkout / 'benchmarks'}{os.pathsep}{args.checkout / 'src'}"
    )
    cap = spend.SpendCap(args.budget_usd)
    journeys = [
        play(case["id"], cap, args)
        for case in load_cases(None)
        if journey.is_journey(case) and case.get("acceptance")
    ]
    if not journeys:
        raise SystemExit("no case is an acceptance journey, so nothing could be verified")
    result = {
        "schema": SCHEMA,
        "sha": args.sha,
        "actor": ACTOR,
        "surface": SURFACE,
        "model": next((entry["model"] for entry in journeys if entry.get("model")), None),
        "journeys": journeys,
    }
    (args.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"sha": args.sha, **{entry["id"]: entry["status"] for entry in journeys}}))


if __name__ == "__main__":
    main()
