"""Advisory latency observations from the existing public boundaries.

The bounded content-free ring and disk readers share one summarizer. Bars come
from the packaged contract; retained or unreadable traffic is never a census.
Observation failures cannot change the request that produced them.

The installed judge (`Judge`) is the durable half: it replays the call ledger into
one verdict for each sub-second command, and keeps a miss open until it ends.
"""

from __future__ import annotations

import collections
import json
import logging
import math
import os
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .request_latency_contract import LatencyBar, LatencyContract, load_contract

if TYPE_CHECKING:
    from .public_surface import PublicSurface

log = logging.getLogger("exomem.latency_watch")


def _bar(bar_id: str, contract: LatencyContract | None = None) -> LatencyBar | None:
    try:
        return (contract or load_contract()).bar(bar_id)
    except Exception:  # noqa: BLE001 - malformed contract disables observation only
        return None


# Compatibility exports resolve the old watch values from their sole source.
_ORDINARY = _bar("watch-ordinary")
_DEEP = _bar("watch-deep")
RECALL_P90_CEILING_MS = _ORDINARY.threshold_ms if _ORDINARY else None
DEEP_RECALL_P90_CEILING_MS = _DEEP.threshold_ms if _DEEP else None
MIN_SAMPLES = _ORDINARY.min_samples if _ORDINARY else None
WINDOW_SECONDS = _ORDINARY.window_seconds if _ORDINARY else None
STARTUP_GRACE_SECONDS = 600.0
REPORT_INTERVAL_SECONDS = 3600.0
SWEEP_SECONDS = 600.0
"""How long a key may go without a verdict when only fast calls arrive."""
RING_SIZE = 2048
DOMINANT_SPANS = 5
WATCHED_TOOLS = frozenset(_ORDINARY.operations if _ORDINARY else ())
EVENT = "latency_ceiling_exceeded"


@dataclass(frozen=True, slots=True)
class Sample:
    """One observed call. Content-free by construction: no argument value, path,
    query or excerpt can be stored here because no field exists to hold one."""

    at: float
    tool: str
    client: str
    deep: bool
    total_ms: float | None
    spans: tuple[tuple[str, float], ...]

    bar_id: str | None
    surface: str
    boundary: str
    profile: str
    population: str
    reference: str
    outcome: str
    source: str
    correlated: bool
    invalid_timing: bool
    excluded: bool


#: Every value of `deep` that means "yes". The live path reads it from the real
#: arguments; the doctor recovers it from the ledger's digest of the same value,
#: so the two must agree on exactly this set (`_deep_argument_digests`).
DEEP_TRUE_VALUES: tuple[Any, ...] = (True, "1", "true", "True", "TRUE", "yes", "Yes", "YES")


def deep_flag(arguments: Any) -> bool:
    """Whether a call's real arguments asked for a deep recall.

    Read from the arguments while the call still has them: the ledger reduces
    every value to a length and a hash, so this is the one point where `deep`
    is a boolean and not a digest. The string spellings in `DEEP_TRUE_VALUES`
    count, since a connector may send one; anything else is not deep.
    """
    if not isinstance(arguments, dict):
        return False
    value = arguments.get("deep")
    if value is True:
        return True
    return isinstance(value, str) and value in DEEP_TRUE_VALUES


def ceiling_for(tool: str, deep: bool) -> float | None:
    bar = _bar("watch-deep" if tool == "ask_memory" and deep else "watch-ordinary")
    return bar.threshold_ms if bar else None


def _timing(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        milliseconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return milliseconds if math.isfinite(milliseconds) and milliseconds >= 0 else None


def _top_spans(spans: Iterable[Any] | None) -> tuple[tuple[str, float], ...]:
    out: list[tuple[str, float]] = []
    for span in spans or ():
        if not isinstance(span, dict):
            continue
        name = span.get("name")
        if not isinstance(name, str) or not name:
            continue
        ms = _timing(span.get("ms"))
        if ms is not None:
            out.append((name, ms))
    out.sort(key=lambda item: -item[1])
    return tuple(out[:DOMINANT_SPANS])


@lru_cache(maxsize=1)
def _registered_operations() -> frozenset[str]:
    from .commands import COMMANDS, PRODUCT_COMMANDS
    from .public_tools import TOOLS

    # The public wire names are the MCP surface's closed tool registry; without them a
    # per-tool bar such as `cancel-uploads-warm` could never label a live call.
    return frozenset(command.name for command in (*COMMANDS, *PRODUCT_COMMANDS)) | frozenset(TOOLS)


def make_sample(
    *,
    at: float,
    tool: str,
    client: str | None,
    deep: bool,
    total_ms: Any,
    spans: Iterable[Any] | None,
    bar_id: str | None = None,
    surface: str | None = None,
    boundary: str | None = None,
    profile: str | None = None,
    population: str | None = None,
    reference: str | None = None,
    outcome: str = "ok",
    source: str = "live-ring",
    correlated: bool = False,
    excluded: bool = False,
    contract: LatencyContract | None = None,
    trusted_tool: bool = False,
) -> Sample:
    # Registry names are trusted metadata; an unknown request name can contain content.
    # The canary sets `trusted_tool`: its case loader admits only a closed set of tool tokens.
    if not trusted_tool and tool not in _registered_operations():
        tool = "unknown-operation"
    if bar_id is None:
        try:
            bar = (contract or load_contract()).observation_bar(surface=surface or "mcp", tool=tool, deep=deep)
        except Exception:  # noqa: BLE001 - unavailable contract is not a caller failure
            bar = None
    else:
        bar = _bar(bar_id, contract)
    # Producer aliases are closed codes from the existing ledger and activation log.
    canonical_outcome = (
        {"success": "ok", "served": "ok"}.get(outcome, outcome)
        if isinstance(outcome, str)
        else "unknown"
    )
    return Sample(
        at=float(at),
        tool=str(tool),
        client=str(client or "unknown"),
        deep=bool(deep),
        total_ms=_timing(total_ms),
        spans=_top_spans(spans),
        bar_id=bar.id if bar else bar_id,
        surface=surface or (bar.surface if bar else "unknown"),
        boundary=boundary or (bar.boundary.id if bar else "unknown"),
        profile=profile or (bar.profile if bar else "unknown"),
        population=population or (bar.population if bar else "unknown"),
        reference=reference or (bar.reference if bar else "unknown"),
        outcome=canonical_outcome,
        source=source,
        correlated=bool(correlated),
        invalid_timing=total_ms is not None and _timing(total_ms) is None,
        excluded=excluded,
    )


def _key(sample: Sample) -> tuple:
    return (
        sample.tool,
        sample.client,
        sample.deep,
        sample.bar_id,
        sample.surface,
        sample.boundary,
        sample.profile,
        sample.population,
        sample.reference,
        sample.source,
    )


def nearest_rank(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile of an ascending list (non-empty); every latency report and gate uses it."""
    rank = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return sorted_values[rank - 1]


def summarize(
    samples: Iterable[Sample],
    *,
    now: float,
    window_seconds: float | None = None,
    min_samples: int | None = None,
    coverage: dict[str, Any] | None = None,
    contract: LatencyContract | None = None,
) -> list[dict[str, Any]]:
    """Independent bar populations, with explicit unknown and partial evidence."""
    source_coverage = coverage or getattr(samples, "coverage", {})
    grouped: dict[tuple, list[Sample]] = collections.defaultdict(list)
    for sample in samples:
        bar = _bar(sample.bar_id, contract) if sample.bar_id else None
        window = window_seconds or (bar.window_seconds if bar else WINDOW_SECONDS)
        if window is None or not math.isfinite(sample.at) or not now - window <= sample.at <= now:
            continue
        grouped[_key(sample)].append(sample)
    out = []
    for _group_key, group in sorted(grouped.items(), key=lambda item: str(item[0])):
        sample = group[0]
        bar = _bar(sample.bar_id, contract) if sample.bar_id else None
        included = [
            item
            for item in group
            if not item.excluded
            and bar
            and item.outcome in bar.outcome_inclusion
            and item.total_ms is not None
        ]
        values = sorted(item.total_ms for item in included)
        unknown = sum(
            item.total_ms is None and not item.invalid_timing and not item.excluded
            for item in group
        )
        invalid = sum(item.invalid_timing for item in group)
        unknown_outcomes = sum(
            item.outcome not in (bar.outcome_inclusion if bar else ()) for item in group
        )
        matches = bool(
            bar
            and sample.surface == bar.surface
            and sample.boundary == bar.boundary.id
            and sample.profile == bar.profile
            and sample.population == bar.population
            and sample.reference == bar.reference
            and bar.covers(sample.tool, sample.deep)
        )
        ceiling = bar.threshold_ms if bar else None
        percentile = nearest_rank(values, bar.percentile) if values and bar else None
        breach = bool(
            matches
            and ceiling is not None
            and percentile is not None
            and len(values) >= (min_samples or bar.min_samples)
            and (percentile >= ceiling if bar.comparison == "<" else percentile > ceiling)
        )
        info = dict(source_coverage)
        info.setdefault("population", "retained" if sample.source == "live-ring" else "read-source")
        info.setdefault("oldest_retained_at", min(item.at for item in group))
        info.setdefault("evictions", None if sample.source == "live-ring" else 0)
        partial = bool(
            info.get("partial_reads")
            or info.get("failed_reads")
            or info.get("malformed_rows")
            or info.get("unknown_window_rows")
            or info.get("observation_failures")
            or info.get("evictions") is None
            or info.get("evictions", 0) > 0
        )
        if not matches:
            verdict = "unavailable"
        elif ceiling is None:
            verdict = "pending"
        elif breach:
            verdict = "failed"
        elif unknown or invalid or unknown_outcomes:
            verdict = "unavailable"
        elif len(values) < (min_samples or bar.min_samples):
            verdict = "insufficient"
        elif partial:
            verdict = "partial"
        else:
            verdict = "observed-within-bar"
        by_name: dict[str, list[float]] = collections.defaultdict(lambda: [0.0, 0])
        for item in included:
            if ceiling is None or item.total_ms <= ceiling:
                continue
            for name, ms in item.spans:
                by_name[name][0] += ms
                by_name[name][1] += 1
        dominant = sorted(by_name.items(), key=lambda kv: (-kv[1][0], kv[0]))[:DOMINANT_SPANS]
        out.append(
            {
                "tool": sample.tool,
                "client": sample.client,
                "deep": sample.deep,
                "contract_revision": contract.revision if contract else contract_revision(),
                "bar_id": sample.bar_id,
                "surface": sample.surface,
                "boundary": sample.boundary,
                "boundary_start": bar.boundary.start if bar else None,
                "boundary_end": bar.boundary.end if bar else None,
                "profile": sample.profile,
                "population": sample.population,
                "reference": sample.reference,
                "source": sample.source,
                "window_seconds": window_seconds or (bar.window_seconds if bar else None),
                "min_samples": min_samples or (bar.min_samples if bar else None),
                "outcome_inclusion": list(bar.outcome_inclusion) if bar else [],
                "requirement": bar.requirement if bar else None,
                "establishment": bar.establishment if bar else "unavailable",
                "samples": len(values),
                "eligible_known_timings": len(values),
                "observed": len(group),
                "errors": sum(item.outcome == "error" for item in group),
                "refusals": sum(item.outcome == "refused" for item in group),
                "abstentions": sum(item.outcome == "abstained" for item in group),
                "unknown_timings": unknown,
                "invalid_timings": invalid,
                "unknown_outcomes": unknown_outcomes,
                "excluded": sum(
                    item.excluded or bar is not None and item.outcome not in bar.outcome_inclusion
                    for item in group
                ),
                "unavailable_joins": sum(not item.correlated for item in group),
                "p50_ms": round(nearest_rank(values, 50), 3) if values else None,
                "p90_ms": round(nearest_rank(values, 90), 3) if values else None,
                "p95_ms": round(nearest_rank(values, 95), 3) if values else None,
                "percentile": bar.percentile if bar else None,
                "percentile_ms": round(percentile, 3) if percentile is not None else None,
                "comparison": bar.comparison if bar else None,
                "ceiling_ms": ceiling,
                "breach": breach,
                "verdict": verdict,
                "coverage": info,
                "dominant_spans": [
                    {"name": name, "ms": round(ms), "calls": int(calls)}
                    for name, (ms, calls) in dominant
                ],
            }
        )
    return out


def contract_revision() -> str | None:
    try:
        return load_contract().revision
    except Exception:  # noqa: BLE001 - observation must stay advisory
        return None


class Watch:
    """The bounded ring plus the once-per-interval breach event."""

    def __init__(self, *, started_at: float | None = None, clock=time.time) -> None:
        self._clock = clock
        self._started_at = float(clock() if started_at is None else started_at)
        self._ring: collections.deque[Sample] = collections.deque(maxlen=RING_SIZE)
        self._lock = threading.Lock()
        self._reported: dict[tuple[str, str, bool], float] = {}
        self._seen: dict[tuple[str, str, bool], int] = {}
        self._swept: dict[tuple, float] = {}
        self._evicted: dict[tuple, list[float]] = {}
        self.failures = 0

    @property
    def started_at(self) -> float:
        return self._started_at

    def observe(
        self,
        *,
        tool: str,
        client: str | None,
        deep: bool,
        total_ms: Any,
        spans: Iterable[Any] | None = None,
        at: float | None = None,
        **metadata,
    ) -> None:
        """Record one terminal. Never raises; unknown timing remains unknown."""
        try:
            self._observe(
                tool=tool,
                client=client,
                deep=deep,
                total_ms=total_ms,
                spans=spans,
                at=at,
                **metadata,
            )
        except Exception:  # noqa: BLE001 - the watch must never break a call
            self.record_failure()

    def record_failure(self) -> None:
        with self._lock:
            self.failures += 1

    def _observe(self, *, tool, client, deep, total_ms, spans, at, **metadata) -> None:
        if not metadata and tool not in WATCHED_TOOLS:
            return
        now = float(self._clock() if at is None else at)
        if not math.isfinite(now):
            raise ValueError("Invalid observation timestamp")
        sample = make_sample(
            at=now, tool=tool, client=client, deep=deep, total_ms=total_ms, spans=spans, **metadata
        )
        key = _key(sample)
        bar = _bar(sample.bar_id) if sample.bar_id else None
        with self._lock:
            if len(self._ring) == RING_SIZE:
                lost = self._ring[0]
                entry = self._evicted.setdefault(_key(lost), [0, lost.at, lost.at])
                entry[0] += 1
                entry[1] = min(entry[1], lost.at)
                entry[2] = max(entry[2], lost.at)
            self._ring.append(sample)
            seen = self._seen[key] = self._seen.get(key, 0) + 1
            swept = self._swept.get(key)
            due = swept is not None and now - swept >= SWEEP_SECONDS
            if swept is None or due:
                self._swept[key] = now
        # Preserve the cheap conditional sweep: fast calls do not scan the ring.
        slow = bool(
            bar
            and bar.threshold_ms is not None
            and sample.total_ms is not None
            and (
                sample.total_ms >= bar.threshold_ms
                if bar.comparison == "<"
                else sample.total_ms > bar.threshold_ms
            )
        )
        if slow or bar and seen == bar.min_samples or due:
            self._maybe_report(sample, now)

    def _eligible(self, now: float) -> list[Sample]:
        grace_until = self._started_at + STARTUP_GRACE_SECONDS
        with self._lock:
            return [sample for sample in self._ring if sample.at >= grace_until]

    def verdicts(
        self, *, now: float | None = None, client: str | None = None
    ) -> list[dict[str, Any]]:
        """Figures per (tool, client, deep) for the window, startup grace applied."""
        current = float(self._clock() if now is None else now)
        eligible = self._eligible(current)
        with self._lock:
            evicted = {key: list(value) for key, value in self._evicted.items()}
        rows = []
        groups: dict[tuple, list[Sample]] = collections.defaultdict(list)
        for sample in eligible:
            if client is None or sample.client == str(client or "unknown"):
                groups[_key(sample)].append(sample)
        for key, samples in groups.items():
            bar = _bar(samples[0].bar_id) if samples[0].bar_id else None
            floor = (
                max(self._started_at + STARTUP_GRACE_SECONDS, current - bar.window_seconds)
                if bar
                else current
            )
            losses = evicted.get(key)
            count = (
                0
                if losses is None or losses[2] < floor
                else (int(losses[0]) if losses[1] >= floor else None)
            )
            rows.extend(
                summarize(
                    samples,
                    now=current,
                    coverage={
                        "population": "retained",
                        "evictions": count,
                        "evictions_since_start": int(losses[0]) if losses else 0,
                        "eviction_window_known": count is not None,
                        "observation_failures": self.failures if client is None else None,
                    },
                )
            )
        return sorted(
            rows, key=lambda row: (row["tool"], row["client"], row["deep"], str(row["bar_id"]))
        )

    def breaches(self, *, client: str | None, now: float | None = None) -> list[dict[str, Any]]:
        """This one client's breaches. An unnamed client is the `unknown` bucket,
        never every client: a bootstrap must not report another client's slowness."""
        wanted = str(client or "unknown")
        return [row for row in self.verdicts(now=now, client=wanted) if row["breach"]]

    def _maybe_report(self, sample: Sample, now: float) -> None:
        key = _key(sample)
        with self._lock:
            last = self._reported.get(key)
        if last is not None and now - last < REPORT_INTERVAL_SECONDS:
            return
        for row in self.verdicts(now=now, client=sample.client):
            if (
                row["tool"] != sample.tool
                or row["bar_id"] != sample.bar_id
                or row["boundary"] != sample.boundary
                or not row["breach"]
            ):
                continue
            with self._lock:
                # Check-and-set under the lock: two request threads crossing
                # the ceiling together must produce one event, not two.
                last = self._reported.get(key)
                if last is not None and now - last < REPORT_INTERVAL_SECONDS:
                    return
                self._reported[key] = now
            from .log_events import log_event

            log_event(
                log,
                logging.WARNING,
                EVENT,
                fields={key: value for key, value in row.items() if key != "client"},
            )
            return


def _deep_argument_digests() -> frozenset[str]:
    """The digests the ledger writes for every `deep` value that means yes, so a
    row's deep flag is recoverable from its shape without any value ever being
    stored, and classified exactly as the live path classified the call."""
    import hashlib

    from .call_ledger import canonical_json

    return frozenset(
        hashlib.sha256(canonical_json({"v": value})).hexdigest() for value in DEEP_TRUE_VALUES
    )


class SourceRead(list[Sample]):
    """Samples and read coverage from one independent persisted boundary."""

    def __init__(self) -> None:
        super().__init__()
        self.coverage = {
            "population": "read-source",
            "evictions": 0,
            "read_segments": 0,
            "failed_reads": 0,
            "partial_reads": 0,
            "malformed_rows": 0,
            "unknown_window_rows": 0,
            "rows_read": 0,
        }


def _row_time(row: dict) -> float | None:
    try:
        return datetime.fromisoformat(str(row.get("ts_utc"))).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _row_deep(row: dict, deep_digests: frozenset[str]) -> bool:
    """The row's `deep` flag; a row from before the flag holds only the argument's digest."""
    args = row.get("args")
    shape = args.get("deep") if isinstance(args, dict) else None
    return row.get("deep") is True or isinstance(shape, dict) and shape.get("sha256") in deep_digests


def _row_sample(
    row: Any, *, deep_digests: frozenset[str], activation: bool = False
) -> Sample | None:
    if not isinstance(row, dict):
        return None
    tool = "activate_context" if activation else row.get("tool")
    if not isinstance(tool, str):
        return None
    at = _row_time(row)
    if at is None:
        return None
    return make_sample(
        at=at,
        tool=tool,
        client=row.get("client") if activation else row.get("client_name"),
        deep=_row_deep(row, deep_digests),
        total_ms=row.get("duration_ms") if activation else row.get("total_ms"),
        spans=row.get("spans"),
        surface="activation" if activation else "rest" if row.get("transport") == "rest" else "mcp",
        outcome=row.get("outcome", "unknown"),
        source="activation-log" if activation else "call-ledger",
        correlated=bool(row.get("request_id") and row.get("request_id") != "unknown"),
        boundary=row.get("latency_boundary", "activation-leaf-legacy") if activation else None,
    )


def _read_sources(
    paths: Iterable[Path], *, now: float, window_seconds: float | None, activation: bool = False
) -> SourceRead:
    out = SourceRead()
    deep_digests = _deep_argument_digests()
    window = window_seconds or WINDOW_SECONDS
    if window is None:
        out.coverage["failed_reads"] += 1
        return out
    for file in paths:
        try:
            # Stream each segment independently; one unreadable segment cannot hide older rows.
            with file.open("r", encoding="utf-8") as handle:
                out.coverage["read_segments"] += 1
                for line in handle:
                    if not line.strip():
                        continue
                    out.coverage["rows_read"] += 1
                    try:
                        row = json.loads(line)
                    except ValueError:
                        out.coverage["malformed_rows"] += 1
                        continue
                    try:
                        sample = _row_sample(row, deep_digests=deep_digests, activation=activation)
                    except (TypeError, ValueError, OverflowError):
                        out.coverage["malformed_rows"] += 1
                        continue
                    if sample is None:
                        out.coverage["unknown_window_rows"] += 1
                    elif now - window <= sample.at <= now:
                        out.append(sample)
        except (OSError, UnicodeError):
            out.coverage["failed_reads"] += 1
            out.coverage["partial_reads"] += 1
    return out


def samples_from_ledger(
    path: Path, *, archive_dir: Path | None, now: float, window_seconds: float | None = None
) -> SourceRead:
    paths = [path]
    failed_scan = False
    try:
        paths.extend(archive_generations_newest_first(archive_dir))
    except OSError:
        failed_scan = True
    out = _read_sources(paths, now=now, window_seconds=window_seconds)
    if failed_scan:
        out.coverage["failed_reads"] += 1
    out.coverage["archive_scan_failed"] = failed_scan
    return out


def samples_from_activations(path: Path, *, now: float) -> SourceRead:
    paths = [path]
    rotated = path.with_name(path.name + ".1")
    if rotated.exists():
        paths.append(rotated)
    out = _read_sources(paths, now=now, window_seconds=None, activation=True)
    out.coverage["retention_loss"] = (
        None  # Only one prior generation exists; older loss is unknown.
    )
    return out


def archive_generations_newest_first(archive_dir: Path | None) -> list[Path]:
    """Archived ledger segments, newest first, placed by the `sequence` their
    first row carries.

    The archive is content-addressed, so neither the filename nor the file
    mtime says anything about age (a restore, a copy without `-p`, or a
    container rebuild rewrites every mtime). The rows carry the order, and
    the first row of a segment is enough to place it: the same rule
    `obs_cli._ledger_archive_generations` applies for `evermatter logs`.
    """
    if archive_dir is None:
        return []
    if not archive_dir.exists():
        return []
    placed: list[tuple[int, Path]] = []
    # These filenames are the ledger rotation protocol, not inferred vocabulary.
    for candidate in archive_dir.iterdir():
        if not candidate.name.startswith("ledger-") or not candidate.name.endswith(".jsonl"):
            continue
        try:
            with candidate.open("r", encoding="utf-8", errors="replace") as handle:
                first = handle.readline().strip()
            sequence = int(json.loads(first)["sequence"]) if first else 0
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            sequence = 0
        placed.append((sequence, candidate))
    return [path for _sequence, path in sorted(placed, key=lambda item: -item[0])]


_WATCH = Watch()

#: The boundary-hold bar's id and the one tool token its samples carry: a hold belongs to no tool, and the
#: operation that held it rides as the span that names the dominant operations of a breach.
HOLD_BAR_ID = "governed-write-hold"
HOLD_TOOL = "governed-write"
#: The holds' own ring: a governed write's holds neither evict the calls' samples nor reach a client's bootstrap.
_HOLDS = Watch()


def observe_hold(vault_root: Path, *, operation: str, holder_kind: str, hold_ms: float) -> None:
    """Feed one released boundary hold to the governed-write hold bar.

    `mutation_lock` calls it beside `evermatter_boundary_hold_ms`. The histogram mixes every holder and keeps
    no window, so the bar takes the same hold here, with its population: a store-mode vault's governed
    write. Never raises; a mode that cannot be read counts as an observation failure, never as a hold
    that was within the bar.
    """
    try:
        # "command" is the holder kind of a governed write in the boundary's protocol; the other kinds
        # (background, graph, reserved-state, ...) are other populations with no bar yet.
        if holder_kind != "command":
            return
        from .vault_store import mode

        if not mode.store_mode_for_reads(vault_root):
            return
        _HOLDS.observe(
            tool=HOLD_TOOL, client=None, deep=False, total_ms=hold_ms,
            spans=({"name": operation, "ms": hold_ms},), bar_id=HOLD_BAR_ID, source="hold-ring",
            trusted_tool=True,
        )
    except Exception:  # noqa: BLE001 - observation must not change a mutation
        _HOLDS.record_failure()


def holds() -> Watch:
    """The ring of governed-write holds, read by the doctor beside the calls' ring."""
    return _HOLDS


# ------------------------------------------------------------------- the installed judge
#
# Each sub-second command is judged from its real calls in the call ledger (change
# `judge-core-commands-on-the-installed-service`, design D1 and D2). A name is the internal command, the
# public name and the deep flag. Under one name, each implementation that served calls keeps evidence of its
# own (a "side"), so the calls of one neither reset nor cover those of another. A side's calls form blocks. A
# block that confirms a miss opens the side's one item, and `_clean` says which block closes it. All state is
# a replay of ledger rows, so a restart loses nothing. Design D5 lists each place that leaves a count out.

JUDGE_BAR_ID = "core-live"
JUDGE_DEEP_BAR_ID = "core-live-deep"
#: The contract bar whose operations are the sub-second class. No other list holds a command's class.
CLASS_BAR_ID = "programme-public-warm"
_CORE_LIVE = _bar(JUDGE_BAR_ID)
#: D1's block rule. The judge's bar gives the limit, the calls of a full block, and how long a block
#: and its evidence last.
BLOCK_CALLS = _CORE_LIVE.min_samples if _CORE_LIVE else None
#: The slow calls that a full block may hold. With one more, its p95 is not below the limit.
CLEAN_SLOW = BLOCK_CALLS - math.ceil(BLOCK_CALLS * _CORE_LIVE.percentile / 100) if _CORE_LIVE else None
EARLY_CALLS = 20
EARLY_SLOW = 5
BLOCK_SLOW = 8
SLOW_SPREAD_SECONDS = 600.0
#: Clean blocks without a miss between them before the alert of a command that Python serves arms (D2).
ARM_BLOCKS = 3
#: The states of a judged name (D1). Only `_clean` evidence reads `met`. The last two before `not known yet` are for
#: the hook's fetches alone: the service was fast enough and the hook still gave up, or a clean block follows a
#: fortnight that held too many fetches without an answer in time.
VERDICTS = (  # nosemgrep: ep-word-set -- the judge's closed states.
    "slow", "slow in bursts", "met", "just under the mark", "late at the hook", "recovering", "not known yet",
)
CLOSING_RULE = (
    f"An item closes by itself after a full block of {BLOCK_CALLS} calls with at most {CLEAN_SLOW} slow ones, "
    "all served as the slow calls were. "
    "Calls just after a start are judged apart, so a miss there needs such a block of them. "
    "An item for calls that the core handed to Python also closes after such a block of the core's own "
    "calls with no counted call handed over meanwhile."
)
JUDGE_INTERVAL_SECONDS = 60.0
JUDGE_STATE_FILENAME = "latency-judge.json"
#: The items that the owner closed by name, with the time of each closing.
JUDGE_CLOSED_FILENAME = "latency-judge-closed.json"
#: The states that ask nobody to act. `doctor` warns about each other one.
QUIET_VERDICTS = ("met", "recovering", "not known yet")  # nosemgrep: ep-word-set -- three of the judge's closed states.
_STATE_VERSION = 3
_DAY_SECONDS = 86_400
#: Spans that hold the whole call, its whole body or an unnamed remainder, so none names a stage of it.
_NOT_STAGES = ("command.leaf", "command.body", "spans.overflow")
#: The time of a call at the core before the core refused it. The caller waited for it, and it ended before the
#: clock of the row's total started.
_REFUSED_SPAN = "door.pass."
#: The spans whose thread CPU is the call's work. The rest of its wall time is waiting.
_WORK_SPANS = ("command.leaf", "command.postfilter")
_SERVED_BY = {  # nosemgrep: ep-word-dict -- the closed `implementation` values of a ledger row, in words.
    "python": "served by Python",
    "core": "served by the core",
    "fallback": "served by Python after the core refused",
}
# nosemgrep: ep-word-set -- the closed fields of an open item that the bootstrap block carries.
_ITEM_FIELDS = (
    "deep", "implementation", "calls", "slow", "since", "since_calls", "since_slow", "longest_stage",
    "work_ms", "waiting_ms", "last_good_release", "says",
)


class _Fetch(NamedTuple):
    """A judged kind of the retrieve hook's fetches. Its names stand beside no agent's calls."""

    #: The name of its time in the service.
    served: str
    #: The name of the mark on what the hook saw: the share whose context arrived before it gave up. The share is the
    #: percentile of the judge's bar, and a chat or prompt without its context counts as a slow call does.
    arrival: str
    when: str
    #: Whether a miss of that mark opens an item.
    opens_item: bool


_FETCH_COMMAND = "activate_context"
#: By the kind that the row's `hook_fetch` states. A call that names no such fetch has a row and no verdict.
_FETCHES = {  # nosemgrep: ep-word-dict -- two of the closed kinds of `hook_cadence_carrier.FETCHES`.
    "start": _Fetch("chat start fetch", "chat start arrival", "at the start of a chat", True),
    "prompt": _Fetch("prompt fetch", "prompt arrival", "at a prompt", False),
}
_ARRIVALS = {fetch.arrival: fetch for fetch in _FETCHES.values()}
_HOOK_NAMES = (*(fetch.served for fetch in _FETCHES.values()), *_ARRIVALS)
#: How long the judge waits for word of a fetch. The hook tells it for a day (`hook_cadence_carrier.TOLD_SECONDS`).
_UNTOLD_SECONDS = 2 * _DAY_SECONDS
#: How long an end can still come again once the hook knows that a service has it: from another chat's request that
#: carried it too and whose row is written later.
_HEARD_SECONDS = 3600
#: The slow commands that the compact advisory names after the one it says.
NAMED_ITEMS = 4


def _named(item: dict) -> str:
    return item["command"] + (" (deep)" if item["deep"] else "")


class _Call(NamedTuple):
    at: float
    command: str
    public: str
    deep: bool
    implementation: str
    release: str | None
    startup: bool
    total_ms: float
    slow: bool
    cpu_ms: float | None = None
    stages: tuple[tuple[str, float], ...] = ()
    #: Whether nobody knows how the call ended. Only a fetch of the hook can say so.
    unknown: bool = False


class _Told(NamedTuple):
    """What one row of the hook says of its judged fetches. A row that says nothing of one still tells the time,
    and with it which fetches nobody will tell of any more."""

    at: float
    implementation: str
    release: str | None
    startup: bool
    #: The kind and the id of the row's own fetch, when that is one.
    own: tuple[str, str] | None
    #: The ends of earlier ones: the kind, the id, whether it arrived, the time the hook waited, and when it was made.
    told: tuple[tuple[str, str, bool, float, float], ...]
    #: The id of the request that tells them, and the earlier requests, of any kind, that were answered in time.
    by: str | None
    answered: tuple[str, ...]


@lru_cache(maxsize=1)
def sub_second_commands() -> frozenset[str]:
    bar = _bar(CLASS_BAR_ID)
    return frozenset(bar.operations if bar else ())


def _judged_call(row: dict, at: float, deep_digests: frozenset[str]) -> _Call | None:
    """A ledger row as the judge counts it; None for a row outside the sub-second class or a probe's.

    A call that failed within the limit did not do the command's work, so it is no sign of recovery."""
    from .public_surface import PASSTHROUGH_COMMANDS
    from .recall_canary import CANARY_CLIENT_NAME

    command, total, bar = row.get("tool"), _timing(row.get("total_ms")), _bar(JUDGE_BAR_ID)
    if (
        total is None
        or bar is None
        or not isinstance(command, str)
        or command not in sub_second_commands()
        or row.get("outcome") not in bar.outcome_inclusion
        or row.get("probe")
        or row.get("client_name") == CANARY_CLIENT_NAME
    ):
        return None
    public = str(row.get("rendering") or PASSTHROUGH_COMMANDS.get(command, command))
    if row.get("transport") == "rest":
        fetch = _FETCHES.get((row.get("hook_fetch") or {}).get("for"))
        if fetch is None:
            return None
        public = fetch.served
    deep = _row_deep(row, deep_digests)
    spans = [span for span in row.get("spans") or () if isinstance(span, dict)]
    total += sum(
        _timing(span.get("ms")) or 0 for span in spans if str(span.get("name")).startswith(_REFUSED_SPAN)
    )
    slow = total >= _limit_ms(command, deep)
    # nosemgrep: ep-word-set -- two of the ledger's closed outcomes.
    if row["outcome"] in ("error", "refused") and not slow:
        return None
    cpu = {
        span.get("name"): _timing(span["fields"].get("thread_cpu_us"))
        for span in spans
        if span.get("name") in _WORK_SPANS and isinstance(span.get("fields"), dict)
    }
    return _Call(
        at=at,
        command=command,
        public=public,
        deep=deep,
        implementation=str(row.get("implementation") or "python"),
        release=row.get("release"),
        startup=row.get("startup") is True,
        total_ms=total,
        slow=slow,
        cpu_ms=(
            sum(cpu.get(name) or 0 for name in _WORK_SPANS) / 1000
            if cpu.get("command.leaf") is not None
            else None
        ),
        stages=_top_spans(span for span in spans if span.get("name") not in _NOT_STAGES),
    )


def _told_fetches(row: dict, at: float) -> _Told | None:
    """What a row says of the hook's judged fetches; None for a row that no hook wrote."""
    from .hook_cadence_carrier import ANSWERED

    note = row.get("hook_fetch")
    if not isinstance(note, dict):
        return None
    own = (note["for"], note["id"]) if note.get("for") in _FETCHES and note.get("id") else None
    told = tuple(
        (end["for"], end["id"], end["outcome"] == "arrived", end["ms"], at - end["ago_s"])
        for end in note.get("told") or () if end["for"] in _FETCHES
    )
    return _Told(
        at, str(row.get("implementation") or "python"), row.get("release"), row.get("startup") is True, own, told,
        note.get("id"), tuple(end["id"] for end in note.get("told") or () if end["outcome"] in ANSWERED),
    )


def _limit_ms(command: str, deep: bool) -> float:
    deep_bar = _bar(JUDGE_DEEP_BAR_ID)
    if deep and deep_bar and deep_bar.covers(command, True):
        return deep_bar.threshold_ms
    return _bar(JUDGE_BAR_ID).threshold_ms


def _rows_from_end(path: Path, chunk: int = 65_536) -> Iterator[tuple[int, float, dict]]:
    """A ledger file's rows, last first, read only as far back as the caller takes them."""
    with path.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        partial = b""
        while position:
            step = min(chunk, position)
            position -= step
            handle.seek(position)
            lines = (handle.read(step) + partial).split(b"\n")
            # The first piece may be the end of a line that starts in the chunk before.
            partial = lines.pop(0) if position else b""
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                    yield int(row["sequence"]), datetime.fromisoformat(row["ts_utc"]).timestamp(), row
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue


def _ledger_from_end(path: Path, archive_dir: Path) -> Iterator[tuple[int, float, dict]]:
    """The rows of the live ledger file and then of its archives, last first, each row once."""

    def files() -> Iterator[Path]:
        yield path
        # Listed once the live file is read, so a rotation during the read leaves no gap.
        yield from archive_generations_newest_first(archive_dir)

    floor = math.inf
    for file in files():
        for sequence, at, row in _rows_from_end(file):
            if sequence < floor:  # else that rotation moved a row which this read already has
                floor = sequence
                yield sequence, at, row


def _calls_after(
    path: Path, archive_dir: Path, after: int, oldest: float, *, look_back: bool
) -> tuple[int, list[_Call | _Told], bool]:
    """The newest sequence, what the judge counts of the rows past sequence `after`, oldest first, and with
    `look_back` whether a service's judge can have counted calls from before `oldest`."""
    digests = _deep_argument_digests()
    top, calls, rows = 0, [], _ledger_from_end(path, archive_dir)
    for sequence, at, row in rows:
        top = top or sequence
        if sequence <= after:
            break
        if at < oldest:
            return top, calls[::-1], look_back and _judged_before((at, row), rows, digests)
        calls += (found for found in (_judged_call(row, at, digests), _told_fetches(row, at)) if found)
    return top, calls[::-1], False


def _judged_before(
    first: tuple[float, dict], rows: Iterator[tuple[int, float, dict]], digests: frozenset[str]
) -> bool:
    """Whether the rows from `first` back hold a judged call of the HTTP service, which alone stores a state."""
    for at, row in chain([first], ((at, row) for _, at, row in rows)):
        if "implementation" not in row:  # a row from before there was a judge
            return False
        if row.get("transport") != "stdio" and _judged_call(row, at, digests) is not None:
            return True
    return False


def _judged_key(command: str, public: str, deep: bool, implementation: str) -> str:
    return json.dumps([command, public, deep, implementation])


def _still_served(command: str, public: str) -> bool:
    """Whether a call can still come under this name, so that its calls can close its item."""
    from .public_surface import public_surface

    return command in sub_second_commands() and (public in _HOOK_NAMES or public in public_surface().tools_for(command))


def _enough_slow(block: dict) -> bool:
    """Whether a block holds the slow calls of a miss. Without the ten minutes between them it is a burst."""
    return block["early"] >= EARLY_SLOW or block["slow"] >= BLOCK_SLOW


def _clean(block: dict) -> bool:
    """A full block whose p95 is below the limit: only this reads `met`, ends a miss or counts towards arming.

    A call whose end nobody knows can have been slow, so it counts against the block."""
    return block["calls"] >= BLOCK_CALLS and block["slow"] + block.get("unknown", 0) <= CLEAN_SLOW


def _just_under(block: dict) -> bool:
    """A full block whose p95 is not below the limit, with too few slow calls for a miss."""
    return block["calls"] >= BLOCK_CALLS and CLEAN_SLOW < block["slow"] and not _enough_slow(block)


def _ended(block: dict) -> dict:
    """What a block without a confirmed miss leaves for the verdict."""
    return {name: block.get(name, 0) for name in ("calls", "slow", "early", "until", "unknown")}


def _is_open(name: dict, implementation: str) -> bool:
    """Whether a side's miss is an item: the core's and a refused call's at once, Python's once it held its bar.
    The mark on the fetches at a prompt opens none yet."""
    side, fetch = name["sides"][implementation], _ARRIVALS.get(name["public"])
    if fetch and not fetch.opens_item:
        return False
    return bool(side["misses"]) and (implementation != "python" or side["held"])


def _end_closed(side: dict, closed_at: float) -> bool:
    """End the misses that a side had when the owner closed its item; whether there was one. Its counts stay."""
    kept = {phase: miss for phase, miss in side["misses"].items() if miss["at"] > closed_at}
    ended, side["misses"] = len(kept) < len(side["misses"]), kept
    return ended


def _miss(block: dict, standing: dict | None, at: float) -> dict:
    """A confirmed miss. One that stood already keeps its date and the calls since then."""
    timed, stages = block["timed"], block["stages"]
    return (standing or {"at": at, "since_calls": 0, "since_slow": 0}) | {
        "calls": block["calls"],
        "slow": block["slow"],
        "unknown": block.get("unknown", 0),
        "longest_stage": max(stages, key=stages.get) if stages else None,
        "work_ms": round(block["cpu_ms"] / timed) if timed else None,
        "waiting_ms": round(block["wait_ms"] / timed) if timed else None,
    }


def _first_day(now: float) -> int:
    """The first day of the evidence window. Days count whole, so the window's oldest calls are never left out."""
    return int((now - _bar(JUDGE_BAR_ID).window_seconds) // _DAY_SECONDS)


def _counted(side: dict, now: float) -> dict[str, int]:
    """A side's calls in the evidence window, whatever became of their blocks."""
    days = [counts for day, counts in side["days"].items() if int(day) >= _first_day(now)]
    return {"calls": sum(calls for calls, _ in days), "slow": sum(slow for _, slow in days)}


def _unknown(side: dict, now: float) -> int:
    """Those of a side's calls in the evidence window whose end nobody knows."""
    return sum(count for day, count in side.get("unknown", {}).items() if int(day) >= _first_day(now))


def _unjudged(name: dict, implementation: str, now: float, since: float | None) -> str | None:
    """Why no call decides about this side's item any more; None while its calls decide, or while nothing shows
    that they do not."""
    if not _still_served(name["command"], name["public"]):
        return "no call can come under this name any more"
    return _replaced(name, implementation, now, since)


def _replaced(name: dict, implementation: str, now: float, since: float | None) -> str | None:
    """Why this side serves the name no longer; None while it does, or while that is unknown.

    A missing row says that no call came only from `since` on, when each call got its row (None: not now)."""
    window, recent = _bar(JUDGE_BAR_ID).window_seconds, name["recent"]
    if since is None:
        return None
    if now - max(name["sides"][implementation]["called_at"], since) > window:
        return f"no such call was counted for {window / _DAY_SECONDS:g} days"
    # So a core that is switched off shows, and Python once the core serves everything.
    if len(recent) == BLOCK_CALLS and implementation not in recent:
        return f"the last {BLOCK_CALLS} counted calls had no such call"
    return None


def _served_by(implementation: str) -> str:
    return _SERVED_BY.get(implementation, f"served by {implementation}")


def _says(row: dict) -> str:
    """An open item in words, for the doctor and for an agent that talks to a person."""
    name, arrival = _label(row), row["public"] in _ARRIVALS
    when = " just after a start" if row["startup"] else ""
    detail = [_served_by(row["implementation"])]
    if row["longest_stage"]:
        detail.append(f"longest stage {row['longest_stage']}")
    if row["work_ms"] is not None:
        detail.append(
            f"average {row['work_ms'] / 1000:.1f} s work and "
            f"{row['waiting_ms'] / 1000:.1f} s waiting"
        )
    if row.get("unknown"):
        detail.append(f"the end of {row['unknown']} is unknown")
    parts = [
        f"The context {_ARRIVALS[row['public']].when} is missing here{when}: {row['slow']} of {row['calls']} times it "
        f"did not arrive before the hook gave up ({', '.join(detail)})."
        if arrival else
        f"{name} is slow here{when}: {row['slow']} of {row['calls']} calls took "
        f"{row['limit_ms'] / 1000:g} s or more ({', '.join(detail)}).",
        f"Found on {row['since'][:10]}; "
        + (
            f"{row['since_slow']} of {row['since_calls']} such calls counted since "
            + ("did not arrive." if arrival else "were slow.")
            if row["since_calls"] else "no such call was counted since."
        ),
    ]
    if row["last_good_release"]:
        good = row["last_good_implementation"]
        other = "" if good == row["implementation"] else f", {_served_by(good)}"
        parts.append(f"It last met the limit on release {row['last_good_release']}{other}.")
    else:
        parts.append("No release is known to have met the limit here.")
    if row["unjudged"]:
        parts.append(
            f"It is no longer judged: {row['unjudged']}. "
            f"The owner can run `evermatter logs close-item '{name}'`."
        )
    elif not row["counting"]:
        parts.append("The call ledger is off, so new calls are not counted.")
    return " ".join(parts)


@lru_cache(maxsize=1)
def _only_command(surface: PublicSurface) -> dict[str, str]:
    """Each public name that stands for one command alone, with that command."""
    from .commands import PRODUCT_COMMANDS

    commands: dict[str, list[str]] = {}
    for command in PRODUCT_COMMANDS:
        for public in surface.tools_for(command.name):
            commands.setdefault(public, []).append(command.name)
    return {public: named[0] for public, named in commands.items() if len(named) == 1}


def _name(row: dict) -> str:
    """The public name, and the command too unless this name stands for it alone. A name that several commands
    share carries it, such as that of a door, and so does a name that is gone. So no two names read the same."""
    from .public_surface import public_surface

    if row["public"] in _HOOK_NAMES:
        return row["public"]
    alone = _only_command(public_surface()).get(row["public"]) == row["command"]
    return row["public"] if alone else f"{row['public']} ({row['command']})"


def _callable_name(tool: str) -> str:
    """The name, or the names, that an agent calls for `tool`, which a sample keeps under its command's own name."""
    from .public_surface import public_surface

    return ", ".join(public_surface().tools_for(tool))


def _label(row: dict) -> str:
    """A name in words: `_name_key` for a reader, and the target of `close-item`."""
    return _name(row) + (" (deep)" if row["deep"] else "")


def _rows(name: dict, now: float, since: float | None) -> list[dict[str, Any]]:
    """One name's state and the counts behind it. A name that is slow has a row for each side with a miss;
    a name without evidence that gets no more calls has none.

    Evidence lasts 14 days, and an open item until a closing rule ends it. While the ledger is off
    (`since` is None) nothing else is known, and its counts are None, not zero."""
    window, sides, recent = _bar(JUDGE_BAR_ID).window_seconds, name["sides"], name["recent"]
    reading = since is not None
    served = {served_by: _counted(side, now) for served_by, side in sides.items()} if reading else {}
    calls, slow = (
        sum(counts[key] for counts in served.values()) if reading else None for key in ("calls", "slow")
    )
    row = {
        "command": name["command"], "public": name["public"], "deep": name["deep"], "open": False,
        "limit_ms": None if name["public"] in _ARRIVALS else _limit_ms(name["command"], name["deep"]),
        "counting": reading,
        # Every call of the last 14 days, so that no block hides a slow one.
        "recent_calls": calls, "recent_slow": slow,
        "served": {served_by: counts for served_by, counts in served.items() if counts["calls"]},
    }
    if name["public"] in _ARRIVALS:
        row["recent_unknown"] = sum(_unknown(side, now) for side in sides.values()) if reading else None
    # What serves most of the name's last calls comes first; on a tie, what served the newest one.
    order = sorted(sides, key=lambda by: (recent.count(by), sides[by]["called_at"]), reverse=True)

    # Only an item outlasts the calls of its side. Other evidence is too old after 14 days, whether or not calls
    # were counted since. Of a side that serves the name no longer it decides nothing: nobody waits for it, and
    # the counts above still hold its slow calls.
    serving = [
        by for by in order
        if reading and now - sides[by]["called_at"] <= window and _replaced(name, by, now, since) is None
    ]
    missed = [by for by in order if _is_open(name, by) or sides[by]["misses"] and by in serving]
    if missed:
        return [_miss_row(row, name, served_by, now, since) for served_by in missed]

    blocks = [
        (served_by, phase, block)
        for served_by in serving
        for phase in ("steady", "start")
        for block in (sides[served_by]["blocks"].get(phase), sides[served_by]["last"].get(phase))
        if block and now - block["until"] <= window
    ]
    for verdict, shows in (("slow in bursts", _enough_slow), ("just under the mark", _just_under)):
        for served_by, phase, block in blocks:
            if shows(block):
                return [row | {
                    "verdict": verdict, "implementation": served_by, "startup": phase == "start",
                    "calls": block["calls"], "slow": block["slow"],
                }]
    steady = sides[order[0]]["last"].get("steady")
    if steady and _clean(steady) and (order[0], "steady", steady) in blocks:
        return [row | {
            "verdict": "recovering" if name["public"] in _ARRIVALS and not _share_held(row) else "met",
            "implementation": order[0], "calls": steady["calls"], "slow": steady["slow"],
        }]
    if not calls and not _still_served(name["command"], name["public"]):
        return []
    return [row | {"verdict": "not known yet", "calls": calls, "slow": slow}]


def _share_held(row: dict) -> bool:
    """Whether the share of an arrival mark over the last 14 days, which a reader sees beside its state, holds it."""
    known = row["recent_calls"] - row["recent_unknown"]
    return (known - row["recent_slow"]) * 100 >= known * _CORE_LIVE.percentile


def _miss_row(row: dict, name: dict, implementation: str, now: float, since: float | None) -> dict[str, Any]:
    sides = name["sides"]
    phase = "steady" if "steady" in sides[implementation]["misses"] else "start"
    miss = sides[implementation]["misses"][phase]
    # A side that never met the limit points at the release on which another one did.
    good = next((by for by in (implementation, *sides) if sides[by]["good"]), None)
    row = row | {key: value for key, value in miss.items() if key != "at"} | {
        "verdict": "slow", "implementation": implementation, "startup": phase == "start",
        "open": _is_open(name, implementation),
        "since": datetime.fromtimestamp(miss["at"], UTC).isoformat(timespec="seconds"),
        "last_good_release": sides[good]["good"] if good else None, "last_good_implementation": good,
        "unjudged": _unjudged(name, implementation, now, since),
    }
    return row | {"says": _says(row)} if row["open"] else row


class Judge:
    """Each sub-second command's state, replayed from the call ledger."""

    def __init__(self, state: dict | None = None, *, lost: str | None = None) -> None:
        state = state or {"lost": lost}
        self.sequence: int = state.get("sequence", 0)
        self.names: dict[str, dict] = state.get("names", {})
        #: The hook's judged fetches by id whose end is not told yet, until no word of them can come any more.
        self.fetches: dict[str, dict] = state.get("fetches", {})
        #: The counted ones by id whose end can be told again: when they were made, which request told of them last,
        #: and when the hook was known to have its answer.
        self.told: dict[str, dict] = state.get("told", {})
        #: When the service's judge began this state, and what was wrong with the one before it.
        #: Without a time, no service keeps it (`serve`).
        self.began: float | None = state.get("began")
        self.lost: str | None = state.get("lost")
        #: Whether the service's last pass found the ledger on, and when it was first on again after it was off.
        self.counting: bool | None = state.get("counting")
        self.counted_since: float | None = state.get("counted_since")
        #: Whether the state changed since it was last stored.
        self.unsaved = False
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: Path) -> Judge:
        """The stored state, or an empty one, which the ledger then fills."""
        try:
            state = json.loads(path.read_bytes())
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            return cls(lost="could not be read")
        if isinstance(state, dict) and state.get("version") == _STATE_VERSION:
            return cls(state)
        return cls(lost="was of another version")

    def save(self, path: Path) -> None:
        from .call_ledger import write_whole

        with self._lock:
            state = {
                "version": _STATE_VERSION, "sequence": self.sequence, "began": self.began, "lost": self.lost,
                "counting": self.counting, "counted_since": self.counted_since, "names": self.names,
                "fetches": self.fetches, "told": self.told,
            }
            data = json.dumps(state).encode()
        write_whole(path, data)
        self.unsaved = False

    def serve(self, *, now: float | None = None) -> None:
        """One pass of the service: `catch_up`, and what only the process that stores the state can note.

        That is whether the ledger is on for the service's own calls, for a reader can run with another
        environment. It is also what a lost state took with it, for only a service ever had one."""
        from .call_ledger import enabled

        now, counting = time.time() if now is None else now, enabled()
        with self._lock:
            if counting != self.counting:
                if counting and self.counting is False:
                    self.counted_since = now
                self.counting, self.unsaved = counting, True
        older = self.catch_up(now=now, look_back=self.began is None)
        if self.began is None:
            with self._lock:
                # Without older rows this read has every call again, so nothing is lost.
                self.began, self.lost, self.unsaved = now, (self.lost or "was missing") if older else None, True

    def catch_up(self, *, now: float | None = None, look_back: bool = False) -> bool:
        """Count the ledger rows past the last one read. With `look_back`, True when a service's judge can have
        counted calls that a first read leaves out.

        A first read goes back no further than a block can last."""
        from . import call_ledger

        now = time.time() if now is None else now
        path, bar = call_ledger.ledger_path(), _bar(JUDGE_BAR_ID)
        if bar is None or not path.exists():
            return False
        newest = next(_rows_from_end(path), None)
        if newest is None or newest[0] == self.sequence:
            return False
        # A ledger that starts over numbers from one again, so all of it is new.
        after = self.sequence if newest[0] > self.sequence else 0
        oldest = -math.inf if after else now - bar.window_seconds
        top, calls, older = _calls_after(path, call_ledger.archive_dir(), after, oldest, look_back=look_back)
        closed = _closed_by_owner()
        with self._lock:
            for found in calls:
                for call in self._arrivals(found) if isinstance(found, _Told) else (found,):
                    self._count(call, closed)
            self.sequence, self.unsaved = top, True
        return older

    def _rows_since(self, now: float) -> float | None:
        """From when on each call has a row, so that a missing row says that no call came; None while the
        ledger is off for the service. This process's own setting counts only where no service stored one."""
        from . import call_ledger

        if not (call_ledger.enabled() if self.counting is None else self.counting):
            return None
        return max(self.counted_since or self.began or 0.0, self._failed_at(now))

    @staticmethod
    def _failed_at(now: float) -> float:
        """When a call last got no row because the write failed; zero for never."""
        from . import call_ledger

        try:
            failed = call_ledger.last_append_failure()
        except OSError:  # nobody can tell
            return now
        return failed.timestamp() if failed else 0.0

    def coverage(self, now: float) -> str | None:
        """Which calls the counts of the last 14 days may miss, in words; None when they miss none."""
        if self.began is None and self.lost is None:
            return "No service judges calls here: only this check reads them, and only those of the last 14 days."
        gap = max(self.counted_since or 0.0, self._failed_at(now))
        if self.counting is False or now - gap > _bar(JUDGE_BAR_ID).window_seconds:
            return None
        return (
            f"Calls up to {datetime.fromtimestamp(gap, UTC).date()} can be missing from these counts, "
            "because the call ledger was off or a write to it failed."
        )

    def restarted(self, now: float) -> str | None:
        """What a lost state file took with it, for as long as evidence lasts; None when nothing is lost."""
        if self.lost is None:
            return None
        if self.began is None:  # no service has begun again yet, and only its first pass finds what is gone
            return (
                f"The latency judge's state file {self.lost}, so this check reads only the last 14 days of "
                "calls. A running service writes a new file within a minute of its next call."
            )
        if now - self.began > _bar(JUDGE_BAR_ID).window_seconds:
            return None
        return (
            f"The latency judge's state file {self.lost}, so the judge began again on "
            f"{datetime.fromtimestamp(self.began, UTC).date()} from the last 14 days of calls. "
            "Older items are gone, and Python must meet the limit in "
            f"{ARM_BLOCKS} full blocks again before a slow name that it serves gets an item. "
            "Whether the call ledger was off before that day is no longer known."
        )

    def _arrivals(self, row: _Told) -> list[_Call]:
        """The judged fetches whose end this row tells, each once, and those whose end is not told in time, which
        stay unknown.

        A fetch without a row of its own never reached a service, so it counts for what served the row that tells of
        it. The word can also come before the row, when the hook gave up and the service still worked. A told end is
        kept only while it can come again: the hook tells it until a request that carried it was answered in time."""
        calls = []

        def ended(fetch: dict, **end: Any) -> None:
            calls.append(_Call(
                at=fetch["at"], command=_FETCH_COMMAND, public=_FETCHES[fetch["for"]].arrival, deep=False,
                implementation=fetch["implementation"], release=fetch["release"], startup=fetch["startup"], **end,
            ))

        seen = {"implementation": row.implementation, "release": row.release, "startup": row.startup}
        for kind, name, arrived, waited_ms, at in row.told:
            if name not in self.told:
                ended(self.fetches.pop(name, None) or {"for": kind, "at": at, **seen},
                      total_ms=waited_ms, slow=not arrived)
            self.told[name] = {"at": at, "by": row.by, "heard": None}
        if row.own and row.own[1] not in self.told:
            self.fetches.setdefault(row.own[1], {"for": row.own[0], "at": row.at, **seen})
        for name, fetch in list(self.fetches.items()):
            fetch["at"] = min(fetch["at"], row.at)  # a clock that ran ahead wrote a later time
            if row.at - fetch["at"] > _UNTOLD_SECONDS:
                ended(self.fetches.pop(name), total_ms=0.0, slow=False, unknown=True)
        for name, told in list(self.told.items()):
            if told["by"] in row.answered:
                told["heard"] = row.at
            told.update(at=min(told["at"], row.at), heard=told["heard"] and min(told["heard"], row.at))
            if row.at - told["at"] > _UNTOLD_SECONDS or told["heard"] and row.at - told["heard"] > _HEARD_SECONDS:
                del self.told[name]
        return calls

    def _count(self, call: _Call, closed: dict[str, float] | None = None) -> None:
        window, served_by = _bar(JUDGE_BAR_ID).window_seconds, call.implementation
        name = self.names.setdefault(json.dumps([call.command, call.public, call.deep]), {
            "command": call.command, "public": call.public, "deep": call.deep, "recent": [], "sides": {},
        })
        name["recent"] = [*name["recent"], served_by][-BLOCK_CALLS:]
        side = name["sides"].setdefault(served_by, {
            "called_at": call.at, "days": {}, "blocks": {}, "last": {}, "misses": {},
            "good": None, "streak": 0, "held": False,
        })
        # A closing ends what came before it, so a miss after it is a new one, also when a replay reads both.
        closed_at = closed.get(_judged_key(call.command, call.public, call.deep, served_by)) if closed else None
        if closed_at is not None and closed_at < call.at:
            _end_closed(side, closed_at)
        is_slow = call.slow
        # The end of a fetch can be told after that of a later one.
        side["called_at"] = max(side["called_at"], call.at)
        today, first = str(int(call.at // _DAY_SECONDS)), _first_day(call.at)
        side["days"] = {day: counts for day, counts in side["days"].items() if int(day) >= first}
        counts = side["days"].setdefault(today, [0, 0])
        counts[0] += 1
        counts[1] += is_slow
        if call.unknown:
            unknown = {day: count for day, count in side.get("unknown", {}).items() if int(day) >= first}
            side["unknown"] = unknown | {today: unknown.get(today, 0) + 1}

        phase = "start" if call.startup else "steady"
        miss = side["misses"].get(phase)
        if miss and not call.unknown:
            miss["since_calls"] += 1
            miss["since_slow"] += is_slow
        block = side["blocks"].pop(phase, None)
        # While a miss stands, its block waits until it is full. A command with few calls could not recover otherwise.
        if block and not miss and call.at - block["since"] > window:
            side["last"][phase] = _ended(block)
            block = None
        block = block or {
            "since": call.at, "calls": 0, "slow": 0, "early": 0, "first_slow": None, "release": call.release,
            "cpu_ms": 0.0, "wait_ms": 0.0, "timed": 0, "stages": {},
        }
        block.update(calls=block["calls"] + 1, until=max(block.get("until", call.at), call.at))
        if call.unknown:
            block["unknown"] = block.get("unknown", 0) + 1
        if block["release"] != call.release:
            block["release"] = None  # calls of two releases say of neither that it met the limit
        confirmed = False
        if is_slow:
            block["slow"] += 1
            block["early"] += block["calls"] <= EARLY_CALLS
            if block["first_slow"] is None:
                block["first_slow"] = call.at
            if call.cpu_ms is not None:
                block["timed"] += 1
                block["cpu_ms"] += call.cpu_ms
                block["wait_ms"] += max(call.total_ms - call.cpu_ms, 0.0)
            for stage, ms in call.stages:
                block["stages"][stage] = block["stages"].get(stage, 0.0) + ms
            confirmed = _enough_slow(block) and call.at - block["first_slow"] >= SLOW_SPREAD_SECONDS
        if confirmed:
            side["misses"][phase] = _miss(block, miss, call.at)
            side["last"].pop(phase, None)
            if phase == "steady":
                side["streak"] = 0
        elif block["calls"] >= BLOCK_CALLS:
            side["last"][phase] = _ended(block)
            if _clean(block):
                self._recovered(name, served_by, phase, block)
        else:
            side["blocks"][phase] = block

    def _recovered(self, name: dict, served_by: str, phase: str, block: dict) -> None:
        """What a clean block ends: the side's own miss, and for the core also that of the calls it refused."""
        side, refused = name["sides"][served_by], name["sides"].get("fallback")
        if phase == "steady":
            side["good"] = block["release"] or side["good"]
            side["streak"] += 1
            side["held"] = side["held"] or side["streak"] >= ARM_BLOCKS
        side["misses"].pop(phase, None)
        # No counted call was refused during this block, so the refusals ended: a block of their own would never fill.
        # A block that began before the ledger was on again shows nothing of the kind.
        if served_by == "core" and refused and max(refused["called_at"], self.counted_since or 0.0) < block["since"]:
            refused["misses"].pop(phase, None)

    def drop_closed(self, closed: dict[str, float]) -> bool:
        """End each item that the owner closed after it opened, for a side without a later call; True when there
        was one."""
        gone = False
        with self._lock:
            for name in self.names.values():
                for served_by, side in name["sides"].items():
                    key = _judged_key(name["command"], name["public"], name["deep"], served_by)
                    if key in closed:
                        gone = _end_closed(side, closed[key]) or gone
            self.unsaved = self.unsaved or gone
        return gone

    def called(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """The rows of the names that had calls: open items first, the oldest one leading."""
        if _bar(JUDGE_BAR_ID) is None:
            return []
        now = time.time() if now is None else now
        since = self._rows_since(now)
        with self._lock:
            rows = [row for name in self.names.values() for row in _rows(name, now, since)]
        return sorted(
            rows, key=lambda row: (not row["open"], row["since"] if row["open"] else "", row["public"], _name_key(row))
        )

    def verdicts(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """The rows of `called`, and one for each served name of a sub-second command without calls."""
        from .commands import PRODUCT_COMMANDS
        from .public_surface import public_surface

        if _bar(JUDGE_BAR_ID) is None:
            return []
        now = time.time() if now is None else now
        counting, deep_bar = self._rows_since(now) is not None, _bar(JUDGE_DEEP_BAR_ID)
        rows, none = self.called(now=now), 0 if counting else None
        named, surface = {_name_key(row) for row in rows}, public_surface()
        for command in sorted(sub_second_commands() & {command.name for command in PRODUCT_COMMANDS}):
            for public in (*surface.tools_for(command), *(_HOOK_NAMES if command == _FETCH_COMMAND else ())):
                for deep in (False, True) if deep_bar and deep_bar.covers(command, True) else (False,):
                    row = {
                        "command": command, "public": public, "deep": deep, "open": False,
                        "verdict": "not known yet", "counting": counting, "calls": none, "slow": none,
                        "recent_calls": none, "recent_slow": none, "served": {},
                    }
                    if public in _ARRIVALS:
                        row["recent_unknown"] = none
                    if _name_key(row) not in named:
                        rows.append(row)
        with self._lock:
            untold = collections.Counter(_FETCHES[fetch["for"]].arrival for fetch in self.fetches.values())
        arrivals = {row["public"]: row["verdict"] for row in rows if row["public"] in _ARRIVALS}
        for row in rows:
            if row["public"] in _ARRIVALS:
                row["not_told_yet"] = untold[row["public"]]
            fetch = next((fetch for fetch in _FETCHES.values() if fetch.served == row["public"]), None)
            # The service's own time does not show that a fetch was in time. Only its arrival does.
            if fetch and row["verdict"] == "met" and (arrival := arrivals[fetch.arrival]) != "met":
                row["verdict"] = arrival if arrival in QUIET_VERDICTS else "late at the hook"
        return rows


def _name_key(row: dict) -> tuple[str, str, bool]:
    """What the judge keeps apart. Rows are matched and counted by this key, and never by a shorter one."""
    return row["command"], row["public"], row["deep"]


def _closed_by_owner() -> dict[str, float]:
    from . import call_ledger

    try:
        closed = json.loads((call_ledger.ledger_dir() / JUDGE_CLOSED_FILENAME).read_bytes())
        return {str(key): float(at) for key, at in closed.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def close_item(name: str) -> tuple[bool, str]:
    """Close the open items under a name that no call decides about any more, for the owner; whether it did, and why.

    The serving process holds the judge's state, so the closing goes into a file which its next pass reads."""
    from . import call_ledger

    now = time.time()
    items = [row for row in judged(now=now).called(now=now) if row["open"]]
    named = [row for row in items if _label(row) == name]
    gone = [row for row in named if row["unjudged"]]
    if not named:
        listed = ", ".join({_name_key(row): _label(row) for row in items}.values()) or "none"
        return False, f"No open item has the name {name!r}. Open items: {listed}."
    if not gone and not named[0]["counting"]:
        return False, (
            f"The call ledger is off, so nothing shows whether {name} still gets such calls. "
            "While it is off, only the item of a name that is gone can be closed."
        )
    if not gone:
        window = _bar(JUDGE_BAR_ID).window_seconds / _DAY_SECONDS
        return False, (
            f"Calls still decide about {name}. The owner can close its item once {window:g} counted days, "
            f"or its last {BLOCK_CALLS} counted calls, have no such call. {CLOSING_RULE}"
        )
    closed = _closed_by_owner() | {
        _judged_key(*_name_key(row), row["implementation"]): now for row in gone
    }
    call_ledger.write_whole(call_ledger.ledger_dir() / JUDGE_CLOSED_FILENAME, json.dumps(closed).encode())
    kept = "".join(f" {row['says']}" for row in named if not row["unjudged"])
    return True, f"Closed the item of {name}. A running service drops it within a minute.{kept}"


def judged(*, now: float) -> Judge:
    """The doctor's view: the stored judge brought up to date with the ledger, and not stored back."""
    from . import call_ledger

    judge = Judge.load(call_ledger.ledger_dir() / JUDGE_STATE_FILENAME)
    judge.catch_up(now=now)
    judge.drop_closed(_closed_by_owner())
    return judge


def core_summary(rows: list[dict[str, Any]]) -> str:
    """The rows in words: each open item, each other name that is slow or just under the mark, every slow call of
    the names whose state does not show it, the calls that the core refused, the totals, and the marks on what the
    hook saw."""
    parts = [] if all(row["counting"] for row in rows) else ["The call ledger is off, so no new call is judged."]
    parts += [row["says"] for row in rows if row["open"]]
    # The first row of a mark is that of what serves most of its fetches.
    arrivals = {row["public"]: row for row in reversed(rows) if row["public"] in _ARRIVALS}
    rows = [row for row in rows if row["public"] not in _ARRIVALS]

    def listed(head: str, chosen: dict[tuple[str, str, bool], tuple[str, int, int]]) -> None:
        if chosen:
            names = (f"{label} ({some} of {calls} calls)" for label, some, calls in chosen.values())
            parts.append(f"{head}: {', '.join(names)}.")

    for verdict, head in (
        ("slow", f"Slow, without an item because Python has not met the limit in {ARM_BLOCKS} full blocks yet"),
        ("slow in bursts", "Slow in bursts"),
        ("just under the mark", "Just under the mark"),
        ("not known yet", "Not known yet, with slow calls so far"),
    ):
        listed(head, {
            _name_key(row): (_label(row), row["slow"], row["calls"])
            for row in rows if row["verdict"] == verdict and not row["open"] and row["slow"]
        })
    # A block decides a state, and other slow calls stand beside it. These counts hold them all.
    listed("Slow calls in the last 14 days, all of them", {
        _name_key(row): (_label(row), row["recent_slow"], row["recent_calls"])
        for row in rows if row["verdict"] != "not known yet" and row["recent_slow"]
    })
    listed("Refused by the core in the last 14 days", {
        _name_key(row): (_label(row), row["served"]["fallback"]["calls"], row["recent_calls"])
        for row in rows if "fallback" in row["served"]
    })
    # One name, one state, also when two implementations missed. No name is folded into another, so none hides.
    states = collections.Counter({_name_key(row): row["verdict"] for row in rows}.values())
    parts.append(f"Names of sub-second commands: {', '.join(f'{states[verdict]} {verdict}' for verdict in VERDICTS)}.")
    parts += [_arrival_line(arrivals[name], fetch) for name, fetch in _ARRIVALS.items() if name in arrivals]
    return " ".join(parts)


def _arrival_line(row: dict[str, Any], fetch: _Fetch) -> str:
    """The mark on one kind of the hook's fetches, with its counts. A fetch whose end is unknown stands apart: it is
    neither one that arrived nor one that did not."""
    said = (
        f"The context {fetch.when} must arrive before the hook gives up in at least {_CORE_LIVE.percentile:g}% of the "
        f"cases: {row['verdict'].replace('slow', 'missed')}"
        + (", which opens no item yet" if row["verdict"] == "slow" and not fetch.opens_item else "")
    )
    if row["recent_calls"] is None:
        return f"{said}."
    known, unknown = row["recent_calls"] - row["recent_unknown"], row["recent_unknown"] + row["not_told_yet"]
    counted = f"{known - row['recent_slow']} of {known} known ones arrived in the last 14 days" if known else (
        "no end of such a fetch is known in the last 14 days")
    return f"{said}; {counted}" + (f", and the end of {unknown} more is unknown." if unknown else ".")


#: The serving process's judge, once its thread has read the stored state.
_JUDGE: Judge | None = None


def run_judge(stop: threading.Event) -> None:
    """The service's judge thread: read the new ledger rows, store the state, and wait."""
    global _JUDGE
    from . import call_ledger

    path = call_ledger.ledger_dir() / JUDGE_STATE_FILENAME
    # The stored items are told at once; the first pass over the ledger may take a while.
    _JUDGE = judge = Judge.load(path)
    while True:
        try:
            judge.serve()
            judge.drop_closed(_closed_by_owner())
            if judge.unsaved or not path.exists():
                judge.save(path)
        except Exception:  # noqa: BLE001 - the judge is advisory; the next pass reads the same rows
            log.warning("latency judge pass failed", exc_info=True)
        if stop.wait(JUDGE_INTERVAL_SECONDS):
            return


def open_items() -> list[dict[str, Any]]:
    """The open items, from memory. A process without a judge thread has none to tell."""
    if _JUDGE is None:
        return []
    return [row for row in _JUDGE.called() if row["open"]]


def core_line(block: list[dict[str, Any]], breach_pointer: str) -> str:
    """What the always-served bootstrap core says: the first slow command and how many more, else where
    the breach detail is. It names, and the section says: the core has a hard byte ceiling."""
    item = next((row for row in block if "says" in row), None)
    if item is None:
        return breach_pointer
    more = f" +{item['others']}" if item["others"] else ""
    # Without the door in front of a command: both together do not fit the ceiling.
    command = item["command"].removesuffix(")").rpartition("(")[2]
    return f"slow: {_named(item | {'command': command})}{more}; section=diagnostics_reading"


def observe(**kwargs: Any) -> None:
    """Module entry point used beside the ledger write. Never raises."""
    try:
        _WATCH.observe(**kwargs)
    except Exception:  # noqa: BLE001 - belt and braces: even a bad kwarg must not escape
        _WATCH.record_failure()


def bootstrap_block(
    client: str | None, *, now: float | None = None, full: bool = False
) -> list[dict[str, Any]] | None:
    """The judge's open items, which every client is told, then this client's own recall breaches;
    None when there are neither. The full profiles list every item; the others say the oldest one and
    name the next few, so the advisory does not grow with the number of slow commands."""
    try:
        items = [
            {"command": _name(row), **{key: row[key] for key in _ITEM_FIELDS}}
            for row in open_items()
        ]
        rows = [
            row | {"tool": _callable_name(row["tool"])} for row in _WATCH.breaches(client=client, now=now)
        ]
    except Exception:  # noqa: BLE001 - a watch failure never breaks a bootstrap
        return None
    if not rows and not items:
        return None
    if full:
        return items + [{key: value for key, value in row.items() if key != "client"} for row in rows]
    if items:
        first, *others = items
        names = [_named(item) for item in items]
        # Two implementations can miss under one name.
        also = [
            name if names.count(name) == 1 else f"{name}, {item['implementation']}"
            for name, item in zip(names[1:], others, strict=True)
        ]
        items = [{
            "command": first["command"], "deep": first["deep"], "says": first["says"],
            "others": len(others), "also_slow": also[:NAMED_ITEMS],
        }]
    # Advisory fields are closed protocol fields in the agent-bootstrap contract.
    return items + [
        {key: row[key] for key in (
            "tool", "deep", "samples", "p50_ms", "p90_ms", "ceiling_ms",
            "bar_id", "contract_revision", "source",
        )}
        for row in rows
    ]


def reset(*, started_at: float | None = None, clock=time.time) -> Watch:
    """Replace the process watch (tests, and a service that re-seeds its clock)."""
    global _WATCH, _JUDGE
    _JUDGE = None
    _WATCH = Watch(started_at=started_at, clock=clock)
    return _WATCH


def current() -> Watch:
    return _WATCH
