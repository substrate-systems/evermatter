"""The gate arithmetic and the phase budgets of the `store-mode-measure` rehearsal mode.

The store-on-Cloud plan's go/no-go list defines the gates: G2 pairs a store arm with two main arms, G3 is
the restore check, G5 compares idle CPU, G6 models backup bytes and G7 compares peak RSS with each limit.
G1 is judged offline from the inputs a job records. Every function here is pure. A job computes its
verdicts from its own measured report, and only the verdict names leave the job in clear text.

A verdict is one of the names below. `incomplete` says that a series was missing or too short, so the gate
was not judged; it never passes.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from statistics import NormalDist
from typing import Any

PASS = "pass"
FAIL = "fail"
#: G2: the store arm misses a read budget that both main arms miss too.
OLD_DEBT = "old_debt"
INCOMPLETE = "incomplete"
#: G6: one cost component is within the bound and the other is not, so the verdict depends on the month's mix.
MIX_DEPENDENT = "mix_dependent"
#: G1 is computed offline after L0; the job records its inputs only.
INPUTS_RECORDED = "inputs_recorded"

# The plan's G2 rule names a 95% interval. 300 rounds make the Student t quantile differ from z by under 0.5%.
Z_95 = NormalDist().inv_cdf(0.975)
#: G6: the plan's bound on store-mode backup bytes, as a multiple of file mode on the same vault.
G6_BOUND = 2.0
#: G7: the plan's bound on peak RSS, as a share of each limit.
G7_SHARE = 0.75


@dataclass(frozen=True)
class Interval:
    mean: float
    low: float
    high: float
    n: int


def interval(values: Sequence[float]) -> Interval | None:
    """The mean and its 95% interval, or None below two values."""

    if len(values) < 2:
        return None
    mean = statistics.fmean(values)
    half = Z_95 * statistics.stdev(values) / math.sqrt(len(values))
    return Interval(mean, mean - half, mean + half, len(values))


def complete_rounds(series: Mapping[str, Sequence[float | None]]) -> dict[str, list[float]]:
    """Each arm's values from the rounds in which every arm has one; a failed measurement is None."""

    arms = list(series)
    rounds = zip(*(series[arm] for arm in arms), strict=True)
    kept = [values for values in rounds if all(value is not None for value in values)]
    return {arm: [values[index] for values in kept] for index, arm in enumerate(arms)}


def aa_rule(store: Sequence[float], main_a: Sequence[float], main_b: Sequence[float]) -> dict[str, Any]:
    """G2's A/A rule over paired rounds: the upper bound of the store-minus-main-A interval must not exceed
    the upper bound of the main-B-minus-main-A interval."""

    if not len(store) == len(main_a) == len(main_b):
        raise ValueError("the A/A rule pairs rounds: every series needs one value per round")
    excess = interval([s - a for s, a in zip(store, main_a, strict=True)])
    spread = interval([b - a for b, a in zip(main_b, main_a, strict=True)])
    if excess is None or spread is None:
        return {"verdict": INCOMPLETE, "rounds": len(store)}
    return {"verdict": PASS if excess.high <= spread.high else FAIL, "rounds": len(store),
            "store_minus_main_a": asdict(excess), "main_b_minus_main_a": asdict(spread)}


def percentile(values: Sequence[float], rank: float) -> float:
    """The nearest-rank percentile."""

    ordered = sorted(values)
    return ordered[max(0, math.ceil(rank / 100 * len(ordered)) - 1)]


def bar_verdict(values: Sequence[float], bar: Mapping[str, Any]) -> dict[str, Any]:
    """One series against a latency-contract bar: its percentile, comparison, threshold and minimum samples."""

    if bar["comparison"] != "<=":
        raise ValueError(f"bar {bar['id']} compares with {bar['comparison']!r}; only '<=' is implemented")
    if len(values) < bar["min_samples"]:
        return {"verdict": INCOMPLETE, "samples": len(values), "bar": bar["id"]}
    value = percentile(values, bar["percentile"])
    return {"verdict": PASS if value <= bar["threshold_ms"] else FAIL, "samples": len(values), "bar": bar["id"],
            "percentile_ms": value}


def holds_in_window(records: Sequence[Sequence[Any]], since: dt.datetime, until: dt.datetime) -> list[float]:
    """The boundary holds of mutation-journal records `[ts_utc, boundary_hold_ms]` stamped within the window.

    A record without a hold (a refusal before the boundary) or with an unreadable stamp is not a sample.
    """

    kept = []
    for stamp, hold_ms in records:
        try:
            moment = dt.datetime.fromisoformat(str(stamp))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        if since <= moment <= until and isinstance(hold_ms, int | float) and not isinstance(hold_ms, bool):
            kept.append(float(hold_ms))
    return kept


def budget_with_old_debt(store: Sequence[float], main_a: Sequence[float], main_b: Sequence[float],
                         bar: Mapping[str, Any]) -> dict[str, Any]:
    """G2's read budgets: a store arm within the bar passes; a miss that both main arms share is old debt."""

    arms = {"store": bar_verdict(store, bar), "main_a": bar_verdict(main_a, bar), "main_b": bar_verdict(main_b, bar)}
    if arms["store"]["verdict"] in (PASS, INCOMPLETE):
        verdict = arms["store"]["verdict"]
    elif arms["main_a"]["verdict"] == FAIL and arms["main_b"]["verdict"] == FAIL:
        verdict = OLD_DEBT
    else:
        verdict = FAIL
    return {"verdict": verdict, "arms": arms}


def combine(verdicts: Sequence[str]) -> str:
    """A gate made of checks: any failure fails it; else any unjudged check leaves it incomplete.

    Old debt passes the gate; the gate's report keeps each check, so the debt stays visible.
    """

    if FAIL in verdicts:
        return FAIL
    if INCOMPLETE in verdicts or not verdicts:
        return INCOMPLETE
    return PASS


def restore_gate(facts: Mapping[str, bool | None]) -> str:
    """G3: every restore check holds. A check that could not run (None) leaves the gate incomplete."""

    values = list(facts.values())
    if False in values:
        return FAIL
    return INCOMPLETE if None in values or not values else PASS


def idle_gate(store: Sequence[float], file_a: Sequence[float], file_b: Sequence[float]) -> dict[str, Any]:
    """G5 over the idle windows' mean CPU: the mean store-minus-file-A difference must not exceed the largest
    file-B-minus-file-A difference in any window.

    The A/A difference is taken in absolute value: an A/A spread is symmetric, and a signed largest
    difference would make the bound depend on which file arm is named A.
    """

    if not len(store) == len(file_a) == len(file_b):
        raise ValueError("the idle windows pair the arms: every series needs one value per window")
    if not store:
        return {"verdict": INCOMPLETE, "windows": 0}
    excess = statistics.fmean(s - a for s, a in zip(store, file_a, strict=True))
    spread = max(abs(b - a) for b, a in zip(file_b, file_a, strict=True))
    return {"verdict": PASS if excess <= spread else FAIL, "windows": len(store),
            "mean_store_minus_file_a": excess, "largest_file_b_minus_file_a": spread}


def ladder_fit(points: Sequence[tuple[float, float]]) -> tuple[float, float] | None:
    """Least squares of added backup bytes on writes since the last backup: (fixed bytes, bytes per write)."""

    if len({writes for writes, _ in points}) < 2 or any(size < 0 for _, size in points):
        return None
    mean_x = statistics.fmean(x for x, _ in points)
    mean_y = statistics.fmean(y for _, y in points)
    slope = (sum((x - mean_x) * (y - mean_y) for x, y in points)
             / sum((x - mean_x) ** 2 for x, _ in points))
    fixed_bytes = mean_y - slope * mean_x
    if fixed_bytes < 0 or slope < 0:
        return None  # The monthly estimate needs both fitted costs to be non-negative.
    return fixed_bytes, slope


def backup_cost_gate(store: Sequence[tuple[float, float]], file: Sequence[tuple[float, float]], *,
                     store_markdown_share: float | None) -> dict[str, Any]:
    """G6: modelled backup bytes a cell-month in store mode at most `G6_BOUND` times file mode.

    Monthly bytes are fixed bytes per backup times backups a month plus bytes per write times writes a month.
    Both terms are linear with non-negative weights, so the bound holds for every month's mix exactly when it
    holds for each component, and fails for every mix when both components miss it. No production figure
    enters the verdict.

    Above the bound, the store arm's Markdown share of its changed bytes routes the remedy: when projected
    Markdown makes up most of the excess, L2 waits for task 6.2, otherwise for a backup-churn fix.
    """

    store_fit, file_fit = ladder_fit(store), ladder_fit(file)
    if store_fit is None or file_fit is None:
        return {"verdict": INCOMPLETE}
    components = {}
    for index, name in enumerate(("fixed_bytes_per_backup", "bytes_per_write")):
        bound = G6_BOUND * file_fit[index]
        components[name] = {"store": store_fit[index], "file": file_fit[index],
                            "within": store_fit[index] <= bound, "excess": store_fit[index] - bound}
    within = [component["within"] for component in components.values()]
    verdict = PASS if all(within) else FAIL if not any(within) else MIX_DEPENDENT
    result: dict[str, Any] = {"verdict": verdict, "bound": G6_BOUND, "components": components}
    if verdict != PASS:
        # The per-write component is where projection writes Markdown; it routes when it misses.
        missed = components["bytes_per_write"] if not components["bytes_per_write"]["within"] \
            else components["fixed_bytes_per_backup"]
        if store_markdown_share is None:
            result["route"] = INCOMPLETE
        else:
            markdown_bytes = store_markdown_share * missed["store"]
            result["route"] = "wait_for_6_2" if markdown_bytes > missed["excess"] / 2 else "backup_churn_fix"
    return result


def memory_gate(runs: Mapping[str, Mapping[str, float | None]]) -> dict[str, Any]:
    """G7: each run's peak RSS at most `G7_SHARE` of its limit. A run with no peak is incomplete."""

    rows = {}
    for name, run in runs.items():
        peak, limit = run.get("peak_rss_bytes"), run.get("limit_bytes")
        rows[name] = {**run, "verdict": INCOMPLETE if peak is None or limit is None
                      else PASS if peak <= G7_SHARE * limit else FAIL}
    return {"verdict": combine([row["verdict"] for row in rows.values()]), "share": G7_SHARE, "runs": rows}


class BudgetExceeded(RuntimeError):
    """A phase ran past its budget. The job fails its own budget check before the step's timeout."""


@dataclass
class PhaseRun:
    name: str
    budget_seconds: float
    clock: Callable[[], float]
    started: float | None = None
    ended: float | None = None
    overran: bool = False

    def remaining(self) -> float:
        """Seconds left in the budget; a wait inside the phase passes it as its own timeout."""

        assert self.started is not None
        return max(0.0, self.started + self.budget_seconds - self.clock())

    def expired(self) -> bool:
        return self.remaining() <= 0

    def check(self) -> None:
        """Stop the phase once its budget is spent."""

        if self.expired():
            self.overran = True
            raise BudgetExceeded(f"phase {self.name} ran past its budget")


@dataclass
class PhaseClock:
    """The job's phases and their budgets in minutes, in the order they run."""

    budgets_minutes: Mapping[str, float]
    clock: Callable[[], float] = time.monotonic
    runs: dict[str, PhaseRun] = field(default_factory=dict)

    @contextmanager
    def phase(self, name: str) -> Iterator[PhaseRun]:
        run = PhaseRun(name, self.budgets_minutes[name] * 60, self.clock)
        self.runs[name] = run
        run.started = self.clock()
        try:
            yield run
        except BudgetExceeded:
            run.overran = True
            raise
        finally:
            run.ended = self.clock()
        if run.ended - run.started > run.budget_seconds:
            run.overran = True
            raise BudgetExceeded(f"phase {name} ran past its budget")

    def report(self) -> dict[str, Any]:
        """Each phase's budget and elapsed time, and a verdict: `pass`, `overrun`, or `not_run`."""

        phases = {}
        for name, minutes in self.budgets_minutes.items():
            run = self.runs.get(name)
            if run is None or run.started is None:
                phases[name] = {"budget_seconds": minutes * 60, "verdict": "not_run"}
                continue
            elapsed = (run.ended if run.ended is not None else self.clock()) - run.started
            phases[name] = {"budget_seconds": minutes * 60, "elapsed_seconds": elapsed,
                            "verdict": "overrun" if run.overran else PASS}
        verdicts = {phase["verdict"] for phase in phases.values()}
        overall = "overrun" if "overrun" in verdicts else "not_run" if "not_run" in verdicts else PASS
        return {"verdict": overall, "phases": phases}
