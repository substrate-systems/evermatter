"""``membench outcome vault {select,run,report,trace,seed,build-pages,mde,compare}``: the vault suite's commands.

Also runs as ``python -m membench.outcome.vault`` from the repository root with ``PYTHONPATH=benchmarks:src``.
``EVERMATTER_OUTCOME_VAULT_CONFIG`` names the private configuration (``suite.py``) and ``EVERMATTER_OUTCOME_ROOT`` the
run root, which must lie outside every repository and every directory that holds ``CLAUDE.md`` or ``.claude``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import billing
from ..isolation import ACTOR_EFFORT, ACTOR_MODEL
from ..judging import DECISION_JUDGE, DEFAULT_MODELS, JudgeSpec
from ..workspace import admit_disk
from . import compare as compare_runs
from . import judge, pages, report, run, seed, suite, trace


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive number, not {value}")
    return value


def cmd_select(args: argparse.Namespace) -> int:
    receipt = run.decision_gate() if args.decision_run else None
    the_suite = run.decision_suite(receipt) if receipt is not None else suite.load()
    selected, served, excluded = suite.select(the_suite)
    print(f"selected {len(selected)}: {' '.join(case['id'] for case in selected)}")
    for row in served:
        print(f"{suite.SERVED_GROUP} {row['id']}: {row['reason']}")
    for row in excluded:
        print(f"excluded {row['id']}: {row['reason']}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    admit_disk()
    try:
        run_dir = run.run(
            args.run_id,
            codes=args.arms,
            case_ids=args.case,
            limit=args.limit,
            total_budget_usd=args.total_budget_usd,
            model=args.model,
            effort=args.effort,
            budget_usd=args.budget_usd,
            timeout=args.timeout,
            keep_work=args.keep_work,
            decision_run=args.decision_run,
            comparison_draw=args.comparison_draw,
            worthwhile_effect=args.worthwhile_effect,
        )
    except pages.BuildError as error:
        raise SystemExit(str(error)) from error
    print(f"next: membench outcome vault report --run-id {args.run_id}  ({run_dir})")
    return 0


def cmd_build_pages(args: argparse.Namespace) -> int:
    inputs = suite.load_build_inputs(args.inputs)
    settings = pages.BuildSettings(
        subjects=args.subjects,
        subjects_per_pass=args.subjects_per_pass,
        budget_usd_per_pass=args.budget_usd_per_pass,
    )
    try:
        built = pages.build_pages(
            inputs,
            suite.primary_arm()["env"],
            settings,
            total_budget_usd=args.total_budget_usd,
            model=args.model,
            effort=args.effort,
        )
    except pages.BuildError as error:
        raise SystemExit(str(error)) from error
    digest = json.loads((built / "build.json").read_text())["digest"]
    print(f"built subject pages: {built}")
    print(f'next: set "builds": {{"subject-pages": "{digest}"}} in the configuration')
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    print(compare_runs.compare(args.a, args.b))
    return 0


def cmd_mde(args: argparse.Namespace) -> int:
    print(compare_runs.mde(args.cases, args.draws, args.paired_sd))
    return 0


def changed_digests(stored: dict[str, str], now: dict[str, str]) -> list[str]:
    """The configuration and case files whose digest differs from the run's record."""
    return sorted(name for name in set(stored) | set(now) if stored.get(name) != now.get(name))


def cmd_report(args: argparse.Namespace) -> int:
    receipt = run.decision_gate() if args.decision_run else None
    spec = JudgeSpec.of(args.judge, args.judge_model, args.judge_effort, args.judge_exe)
    if spec.backend == "claude" and billing.declared() != billing.DEFAULT:
        raise SystemExit(f"the judge runs on the subscription; unset {billing.ENV_VAR}")
    if receipt is not None and (spec.backend, spec.model) != DECISION_JUDGE:
        raise SystemExit("use the released decision judge")
    if args.rejudge_sample == spec.backend:
        raise SystemExit(
            f"--rejudge-sample is a second judge, and {spec.backend} is this report's own; name the other backend"
        )
    run_dir = run.run_dir_of(run.check_run_id(args.run_id))
    outcome = json.loads((run_dir / "outcome.json").read_text())
    if bool(outcome.get("decision_run")) != args.decision_run or outcome.get("gate") != receipt:
        raise SystemExit(
            "use the same decision receipt and --decision-run setting as the saved run"
        )
    the_suite = run.decision_suite(receipt) if receipt is not None else suite.load()
    frozen_builds = report.checked_builds(outcome)
    if changed := changed_digests(outcome["digests"], the_suite.digests):
        if receipt is not None:
            raise SystemExit(
                "repeat the decision draw with its released fixtures and configuration"
            )
        # Verdicts are tied to what the judge read, so a changed key is judged again; the report says why.
        print(
            f"changed since the run: {', '.join(changed)}; answers whose key changed are judged again"
        )
    cases = {case["id"]: case for case in the_suite.cases}
    judge.judge(run_dir, spec, cases, args.jobs)
    built = report.build(run_dir, cases, frozen_builds=frozen_builds)
    built["changed_since_run"] = changed
    built["digests"] = the_suite.digests
    text = report.markdown(built)
    (run_dir / "report.md").write_text(text)
    report_file = run_dir / "report.json"
    report_file.write_text(json.dumps(built, indent=2, ensure_ascii=False))
    print(text)
    if args.rejudge_sample:
        # The primary report is on disk first: a sample that fails or refuses cannot cost it, and never changes it.
        built["rejudge_sample"] = judge.rejudge_sample(
            run_dir, JudgeSpec.of(args.rejudge_sample), args.jobs
        )
        report_file.write_text(json.dumps(built, indent=2, ensure_ascii=False))
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    receipt = run.decision_gate() if args.decision_run else None
    run_dir = run.run_dir_of(run.check_run_id(args.run_id))
    outcome = json.loads((run_dir / "outcome.json").read_text())
    if bool(outcome.get("decision_run")) != args.decision_run or outcome.get("gate") != receipt:
        raise SystemExit(
            "use the same decision receipt and --decision-run setting as the saved run"
        )
    the_suite = run.decision_suite(receipt) if receipt is not None else suite.load()
    case = {c["id"]: c for c in the_suite.cases}[args.case]
    arm = next(arm for arm in outcome["arms"] if arm["code"] == args.arm)
    built = report.checked_builds(outcome).get(args.arm)
    vault = (
        built[0] / "golden" / "vault" if built else Path(the_suite.inputs[arm["inputs"]]["vault"])
    )
    verdict = None
    unblinding = run_dir / "unblinding.json"
    if unblinding.exists():
        items = {(u["case"], u["arm"]): i for i, u in json.loads(unblinding.read_text()).items()}
        item = items.get((args.case, args.arm))
        verdict = (
            judge.verdicts_of(run_dir / "judge" / "verdicts.jsonl").get(item) if item else None
        )
    print(trace.show(run_dir, case, args.arm, vault=vault, width=args.width, verdict=verdict))
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    the_suite = suite.load()
    if args.inputs not in the_suite.inputs:
        raise SystemExit(f"the configuration has no inputs {args.inputs!r}")
    admit_disk()
    arm_env = {"EVERMATTER_DISABLE_EMBEDDINGS": ""}
    if args.threads:
        arm_env["EVERMATTER_CPU_THREADS"] = str(args.threads)
    built = seed.build(
        args.root,
        the_suite.inputs[args.inputs],
        args.out,
        earlier=args.earlier,
        arm_env=arm_env,
        keep=args.keep_root,
    )
    print(json.dumps(built, indent=2))
    print(f"next: set inputs {args.inputs!r} embedding_seed to {args.out} in the configuration")
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="membench outcome vault", description=__doc__)
    add(top)
    return top


def add(top: argparse.ArgumentParser) -> None:
    """The vault suite's subcommands on ``top``, so the outcome command group can mount them."""
    sub = top.add_subparsers(dest="vault_command", required=True)

    def held_out(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--decision-run",
            action="store_true",
            help="read the case files the configuration lists as held out",
        )

    p_select = sub.add_parser(
        "select",
        help="print the cases the impact selection keeps, and why it sets the others apart",
    )
    held_out(p_select)
    p_run = sub.add_parser(
        "run", help="play the selected cases on API credits, or on the subscription when declared"
    )
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument(
        "--arms",
        type=lambda s: s.split(","),
        help="comma-separated arm codes from arms.json. The default runs arms without a build "
        "and requires family release for multiple arms. Run W separately. For one baseline use S.",
    )
    p_run.add_argument(
        "--case",
        action="append",
        help="a selected or served case id; repeat for more (default: all selected cases)",
    )
    p_run.add_argument("--limit", type=_positive)
    p_run.add_argument("--model", default=ACTOR_MODEL)
    p_run.add_argument("--effort", default=ACTOR_EFFORT)
    p_run.add_argument(
        "--budget-usd", type=float, default=run.DEFAULT_BUDGET_USD, help="the cap per session"
    )
    p_run.add_argument(
        "--total-budget-usd",
        type=float,
        required=True,
        help="the cap for the whole run id; no session starts that could pass it",
    )
    p_run.add_argument("--timeout", type=float, default=run.SESSION_TIMEOUT_SECONDS)
    p_run.add_argument(
        "--worthwhile-effect",
        type=float,
        default=run.WORTHWHILE_EFFECT,
        help="the smallest per-case score difference the comparison is meant to detect",
    )
    p_run.add_argument(
        "--keep-work", action="store_true", help="keep each arm's working copy after its cases"
    )
    p_run.add_argument(
        "--comparison-draw",
        metavar="BUILD_DIGEST",
        help="play all development groups on one arm with the same checked build named by both arms",
    )
    held_out(p_run)
    p_build = sub.add_parser(
        "build-pages",
        help=f"build arm W's frozen subject pages with {billing.ENV_VAR}=subscription",
    )
    p_build.add_argument("--inputs", default="snapshot", help="the configuration's inputs entry")
    p_build.add_argument("--subjects", type=_positive, default=pages.BuildSettings().subjects)
    p_build.add_argument(
        "--subjects-per-pass", type=_positive, default=pages.BuildSettings().subjects_per_pass
    )
    p_build.add_argument(
        "--budget-usd-per-pass",
        type=float,
        default=pages.BuildSettings().budget_usd_per_pass,
        help="notional subscription budget per pass. The CLI checks between turns.",
    )
    p_build.add_argument(
        "--total-budget-usd",
        type=float,
        required=True,
        help="notional budget for the build. An overrun stops publication.",
    )
    p_build.add_argument("--model", default=ACTOR_MODEL)
    p_build.add_argument("--effort", default=ACTOR_EFFORT)
    p_compare = sub.add_parser("compare", help="pair finished single-arm runs after the fact")
    p_compare.add_argument(
        "--a", nargs="+", required=True, help="arm S run ids; each run is one draw"
    )
    p_compare.add_argument(
        "--b", nargs="+", required=True, help="arm W run ids paired in the same order as S"
    )
    p_mde = sub.add_parser("mde", help="state the effect a planned paired comparison can detect")
    p_mde.add_argument(
        "--paired-sd",
        type=float,
        action="append",
        help="hypothetical SD of paired case differences",
    )
    p_mde.add_argument("--cases", type=_positive, required=True)
    p_mde.add_argument("--draws", type=_positive, required=True)
    p_report = sub.add_parser("report", help="judge the answers and write the report")
    p_report.add_argument("--run-id", required=True)
    p_report.add_argument("--judge", choices=sorted(DEFAULT_MODELS), default="claude")
    p_report.add_argument("--judge-model", help="default is the backend's strongest model")
    p_report.add_argument("--judge-effort")
    p_report.add_argument("--judge-exe", help="path to the judge CLI, when not on PATH")
    p_report.add_argument(
        "--rejudge-sample",
        choices=sorted(DEFAULT_MODELS),
        help="a second judge of the other backend re-judges a seeded sample, for agreement only",
    )
    p_report.add_argument("--jobs", type=int, default=2)
    held_out(p_report)
    p_trace = sub.add_parser("trace", help="print one case's trace to mark its first wrong step")
    p_trace.add_argument("--run-id", required=True)
    p_trace.add_argument("--case", required=True)
    p_trace.add_argument("--arm", default="S")
    p_trace.add_argument("--width", type=int, default=160)
    held_out(p_trace)
    p_seed = sub.add_parser("seed", help="build the semantic-index seed for the configured vault")
    p_seed.add_argument("--inputs", default="snapshot", help="the configuration's inputs entry")
    p_seed.add_argument(
        "--from", dest="earlier", type=Path, help="an earlier seed to bring up to date"
    )
    p_seed.add_argument("--out", type=Path, required=True, help="the new seed's directory")
    p_seed.add_argument(
        "--root", type=Path, required=True, help="a scratch directory for the build"
    )
    p_seed.add_argument("--threads", type=_positive, help="CPU threads for the embedding model")
    p_seed.add_argument("--keep-root", action="store_true")


COMMANDS = {
    "select": cmd_select,
    "run": cmd_run,
    "build-pages": cmd_build_pages,
    "compare": cmd_compare,
    "mde": cmd_mde,
    "report": cmd_report,
    "trace": cmd_trace,
    "seed": cmd_seed,
}


def dispatch(args: argparse.Namespace) -> int:
    return COMMANDS[args.vault_command](args)


def main(argv: list[str] | None = None) -> int:
    return dispatch(parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
