"""What the large import's search rule judges (design D10 of `scale-agent-led-imports`): can a person find what was filed?

Pure functions. They take what `large_import.Watch` read and return problems, or evidence that decides nothing. A value
that could not be read is None: it is never counted as zero, and it passes nothing.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

FIND_SECONDS = 300  # a filed page must be found this long after the end of the `file` call that filed it

# What `large_import.STATE_SCRIPT` says of a page: the closed result set of that script.
IN_ORDER = "in_order"
HIDDEN = "hidden"  # the word index holds the page's exact text, but the page waits and search does not release it
NO_EXACT_ROW = "no_exact_row"  # the word index holds no row for the page, or the row of another text
UNREADABLE = "unreadable"  # the page's file could not be read

FIRST_HOUR, SECOND_HOUR = "after_first_hour", "after_second_hour"
TIME_SHORT = "when_the_time_ran_out"  # the last reading of an observation that the deadline cut short
MEMORY_KINDS = ("anon", "file", "kernel", "slab", "sock", "shmem")  # the kernel's own keys in memory.stat
LISTED_PAGES = 50  # late pages that one reading lists in the report; the diagnostics hold all of them


def settle_point(folder: str) -> str:
    return f"{folder} settle"


# --- the census ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Filed:
    """A Source page that a `file` call filed: the original it came from, and the end of that call on the runner's clock."""

    original: str
    at: float
    text: bool


def note_filed(filed: dict[str, Filed], seen: set[str], found: Mapping[str, str], texts: Mapping[str, str], at: float) -> None:
    """Add the originals that a run object lists for the first time. `texts` maps a staged text file to its fixture path."""
    for original, page in found.items():
        if original not in seen:
            seen.add(original)
            filed.setdefault(page, Filed(texts.get(original, original), at, original in texts))


def judge_reading(state: Mapping[str, Any] | None, filed: Mapping[str, Filed], started: float) -> dict[str, Any]:
    """One reading of the state script against the pages that were due when it started."""
    due = {page: item for page, item in filed.items() if started - item.at > FIND_SECONDS}
    why = "no reply" if state is None else state.get("unread")
    if why is None and state["judged"] < len(due):
        why = f"the reading looked at {state['judged']} pages and {len(due)} were due"
    if why is not None:
        return {"unread": why, **dict.fromkeys(("due", "late", "late_by_state", "second_look", "waiting", "released",
                                                "waiting_without_exact_row", "meaning"))}
    texts = {page: item for page, item in due.items() if item.text}
    late = [{"page": page, "original": texts[page].original, "state": reason, "filed_seconds_before": round(started - texts[page].at, 1)}
            for page, reason in sorted(state["out_of_order"].items()) if page in texts]
    return {"unread": None, "due": len(texts), "late": late, "late_by_state": dict(Counter(row["state"] for row in late)),
            "second_look": sum(1 for page in state["looked_again"] if page in texts),
            **{key: state[key] for key in ("waiting", "released", "waiting_without_exact_row", "meaning")}}


def check_census(readings: Sequence[Mapping[str, Any]], settle_points: Iterable[str]) -> list[str]:
    """No page is late in any reading, and each settle point was read."""
    problems = []
    for reading in readings:
        if reading["late"]:
            examples = ", ".join(f"{row['original']} ({row['state']})" for row in reading["late"][:3])
            problems.append(f"{len(reading['late'])} of {reading['due']} text pages were late at {reading['at_seconds']:.0f} s"
                            f" {reading['late_by_state']}: {examples}")
    for point in settle_points:
        taken = [reading for reading in readings if reading["point"] == point]
        if not taken:
            problems.append(f"no reading was taken at the point '{point}'")
        elif taken[-1]["unread"] is not None:
            problems.append(f"the reading at the point '{point}' could not be taken: {taken[-1]['unread']}")
    return problems


def census_gaps(readings: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The readings that could not be taken. Between settle points the next reading judges the same pages again."""
    return [{"at_seconds": reading["at_seconds"], "why": reading["unread"]} for reading in readings if reading["unread"] is not None]


# --- the sampled words ---------------------------------------------------------------------


@dataclass
class Sample:
    """A text file with a word that no other file holds, and when a search for the word returned its page."""

    folder: str
    original: str
    word: str
    page: str | None = None
    filed_at: float | None = None
    found_after: float | None = None  # seconds from the end of its `file` call to the reply that had the page
    state: str | None = None  # what the page was once the sample was late; None when that was not read
    state_error: str | None = None
    searches: int = 0
    error: str | None = None  # the last search that failed

    def late(self, now: float) -> bool:
        return self.filed_at is not None and (now - self.filed_at if self.found_after is None else self.found_after) > FIND_SECONDS


def check_samples(samples: Sequence[Sample]) -> list[str]:
    problems = [] if samples else ["no file was sampled"]
    for sample in samples:
        if sample.filed_at is None:
            problems.append(f"{sample.original}: the run object never listed the sampled file as filed")
        elif sample.found_after is None or sample.found_after > FIND_SECONDS:
            when = "not found" if sample.found_after is None else f"found only after {sample.found_after:.0f} s"
            problems.append(f"{sample.original}: its word was {when}; its page was {sample.state or 'unread'}")
    return problems


# --- the restarts --------------------------------------------------------------------------


def check_restarts(looks: Sequence[Mapping[str, Any]], span_ends: Sequence[str]) -> list[str]:
    """The cell's container never restarted. A span ends when an upload or a discard replaces the pod on purpose.

    Each span needs a last look at its pod that could be read, because only that one shows a restart late in the span.
    """
    problems = []
    for span in range(len(span_ends) + 1):
        inside = [look for look in looks if look["span"] == span]
        until = f"before the {span_ends[span]}" if span < len(span_ends) else "at the end of the run"
        names = list(dict.fromkeys(look["pod"] for look in inside if look["pod"] is not None))
        if len(names) > 1:
            problems.append(f"the pod was replaced {until} by no upload and no discard: {' then '.join(names)}")
        for name in names:
            own = [look for look in inside if look["pod"] == name]
            restarts = max((look["restarts"] or 0 for look in own), default=0)
            reasons = sorted({look["reason"] for look in own if look["reason"]})
            if restarts or reasons:
                problems.append(f"the cell's container in {name} restarted {restarts} times; termination reasons {reasons}")
        last = next((look for look in reversed(inside) if look["final"]), None)
        if last is None or last["unread"] is not None or last["restarts"] is None:
            problems.append(f"the restart count {until} could not be read: {last['unread'] if last else 'no last look at the pod'}")
    return problems


def pods_report(looks: Sequence[Mapping[str, Any]], span_ends: Sequence[str]) -> dict[str, Any]:
    pods: dict[str, dict[str, Any]] = {}
    last_of_span: dict[int, str] = {}
    for look in looks:
        if look["pod"] is None:
            continue
        row = pods.setdefault(look["pod"], {"pod": look["pod"], "restarts": None, "reason": None})
        if look["restarts"] is not None:
            row["restarts"] = max(row["restarts"] or 0, look["restarts"])
        row["reason"] = look["reason"] or row["reason"]
        last_of_span[look["span"]] = look["pod"]
    return {"served": list(pods.values()),
            "replaced_on_purpose": [{"pod": last_of_span.get(span), "by": by} for span, by in enumerate(span_ends)]}


# --- meaning search ------------------------------------------------------------------------


def check_meaning(settled: Mapping[str, Any] | None, first: Mapping[str, Any] | None, second: Mapping[str, Any] | None) -> list[str]:
    """Meaning search made some progress from the last settle point to the end of the second hour, or it owes no page.

    The pace decides nothing: words must be found within minutes, and meaning may take hours. Without a reading at the
    settle point, the reading after the first hour is the start.
    """
    start = first if settled is None else settled
    if start is None or second is None:
        return [f"the pages that meaning search covers were not read {point}"
                for point, found in (("before the second hour", start), ("after the second hour", second)) if found is None]
    if not start["eligible"] or not second["eligible"]:
        return ["the reading found no page that meaning search should cover, after files were filed"]
    before, after = start["not_covered"], second["not_covered"]
    if after < before or after == 0:
        return []
    return [f"meaning search made no progress: it did not cover {before} eligible pages at the start and {after} after the second hour"]


def projected_finish_hours(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None, hour_seconds: float) -> float | None:
    """The hours until every page is covered at the pace of the second hour; None when that hour gained no page."""
    if first is None or second is None:
        return None
    gained = first["not_covered"] - second["not_covered"]
    return round(second["not_covered"] / gained * hour_seconds / 3600, 2) if gained > 0 else None


# --- evidence that decides nothing ---------------------------------------------------------


def checkpoint_age(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """How long the word index's stored checkpoint stood still while files were filed and readiness reported a lag.

    Rows arrive while the checkpoint stands still, so an old one does not mean that a page is missing.
    """
    read = [found for row in rows if row["label"].endswith(".paging") and (found := (row.get("ready") or {}).get("retrieval"))]
    lagging = [found for found in read if found.get("lagging_scopes")]
    ages = [found["catalogue_unchanged_seconds"] for found in lagging if found.get("catalogue_unchanged_seconds") is not None]
    return {"longest_unchanged_seconds": max(ages, default=None), "ticks_with_a_reported_lag": len(lagging),
            "ticks_with_readiness": len(read)}


def memory_by_kind(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int | None]]:
    """The newest and the highest reading of each kind in `memory.stat`, and the cgroup's own total, peak and limit."""

    def values(read) -> list[int]:
        return [value for row in rows if (value := read(row)) is not None]

    def newest(found: list[int]) -> int | None:
        return found[-1] if found else None

    kinds = {kind: values(lambda row, kind=kind: (row.get("memory_kinds") or {}).get(kind)) for kind in MEMORY_KINDS}
    return {**{kind: {"current": newest(found), "peak": max(found, default=None)} for kind, found in kinds.items()},
            "total": {"current": newest(values(lambda row: row.get("memory_current"))),
                      "peak": max(values(lambda row: row.get("memory_peak")), default=None),
                      "limit": newest(values(lambda row: row.get("memory_limit")))}}


def repair_passes(log_text: str) -> list[dict[str, Any]]:
    """Each repair pass of the word index in the cell's JSON-lines log: its kind, cause, refusal and result.

    One worker runs one pass at a time, so a finish belongs to the start before it. A field that the kept part of the log
    does not hold is None: the cause of a pass whose start was cut off, the result of a pass that had not finished.
    """
    passes: list[dict[str, Any]] = []
    running: dict[str, Any] | None = None
    for line in log_text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        fields = record.get("fields") if isinstance(record, dict) else None
        if not isinstance(fields, dict) or record.get("event") not in ("lexical_repair_started", "lexical_repair_finished"):
            continue
        started = record["event"] == "lexical_repair_started"
        if started or running is None or running["kind"] != fields.get("kind"):
            running = {"at": record.get("ts"), "kind": fields.get("kind"), "causes": fields.get("causes"),
                       "declined_for": None, "result": None, "seconds": None}
            passes.append(running)
        if not started:
            running.update(declined_for=fields.get("declined_for"), result=fields.get("result"), seconds=fields.get("duration_s"))
            running = None
    return passes
