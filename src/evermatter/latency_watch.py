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
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from .request_latency_contract import LatencyBar, LatencyContract, load_contract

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
        surface="activation" if activation else "mcp",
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
# `keep-core-commands-under-their-bar`, design D3 and D4). A key is the internal command, the public
# name, the deep flag and whether the core refused the call. A key's calls form blocks. A block that
# confirms a miss opens the key's one item, and a block that ends without one closes it. All state is
# a replay of ledger rows, so a restart loses nothing and a lost state file is rebuilt from the ledger.

JUDGE_BAR_ID = "core-live"
JUDGE_DEEP_BAR_ID = "core-live-deep"
#: The contract bar whose operations are the sub-second class. No other list holds a command's class.
CLASS_BAR_ID = "programme-public-warm"
#: D3's block rule. The judge's bar gives the limit, the fewest calls that make a verdict and the
#: longest a block lasts.
BLOCK_CALLS = 60
EARLY_CALLS = 20
EARLY_SLOW = 5
BLOCK_SLOW = 8
SLOW_SPREAD_SECONDS = 600.0
#: Full blocks in a row without a miss before the alert of a command that Python serves arms (D4).
ARM_BLOCKS = 3
JUDGE_INTERVAL_SECONDS = 60.0
JUDGE_STATE_FILENAME = "latency-judge.json"
_STATE_VERSION = 1
#: Spans that hold the whole call, its whole body or an unnamed remainder, so none names a stage of it.
_NOT_STAGES = ("command.leaf", "command.body", "spans.overflow")
#: The spans whose thread CPU is the call's work. The rest of its wall time is waiting.
_WORK_SPANS = ("command.leaf", "command.postfilter")
_SERVED_BY = {  # nosemgrep: ep-word-dict -- the closed `implementation` values of a ledger row, in words.
    "python": "served by Python",
    "core": "served by the core",
    "fallback": "served by Python after the core refused",
}
# nosemgrep: ep-word-set -- the closed fields of an open item that the bootstrap block carries.
_ITEM_FIELDS = (
    "deep", "implementation", "calls", "slow", "longest_stage", "work_ms", "waiting_ms",
    "last_good_release", "says",
)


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
    cpu_ms: float | None
    stages: tuple[tuple[str, float], ...]


@lru_cache(maxsize=1)
def sub_second_commands() -> frozenset[str]:
    bar = _bar(CLASS_BAR_ID)
    return frozenset(bar.operations if bar else ())


def _judged_call(row: dict, at: float, deep_digests: frozenset[str]) -> _Call | None:
    """A ledger row as the judge counts it; None for a row outside the sub-second class or a probe's."""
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
    spans = [span for span in row.get("spans") or () if isinstance(span, dict)]
    cpu = {
        span.get("name"): _timing(span["fields"].get("thread_cpu_us"))
        for span in spans
        if span.get("name") in _WORK_SPANS and isinstance(span.get("fields"), dict)
    }
    return _Call(
        at=at,
        command=command,
        public=str(row.get("rendering") or PASSTHROUGH_COMMANDS.get(command, command)),
        deep=_row_deep(row, deep_digests),
        implementation=str(row.get("implementation") or "python"),
        release=row.get("release"),
        startup=row.get("startup") is True,
        total_ms=total,
        cpu_ms=(
            sum(cpu.get(name) or 0 for name in _WORK_SPANS) / 1000
            if cpu.get("command.leaf") is not None
            else None
        ),
        stages=_top_spans(span for span in spans if span.get("name") not in _NOT_STAGES),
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


def _calls_after(
    path: Path, archive_dir: Path, after: int, oldest: float
) -> tuple[int, list[_Call]]:
    """The judged calls of the rows past sequence `after`, oldest first, and the newest sequence."""

    def files() -> Iterator[Path]:
        yield path
        # Listed once the live file is read, so a rotation during the read leaves no gap.
        yield from archive_generations_newest_first(archive_dir)

    digests = _deep_argument_digests()
    top, floor, calls = 0, math.inf, []
    for file in files():
        for sequence, at, row in _rows_from_end(file):
            if sequence >= floor:  # that rotation moved rows which this read already has
                continue
            floor, top = sequence, top or sequence
            if sequence <= after or at < oldest:
                return top, calls[::-1]
            if (call := _judged_call(row, at, digests)) is not None:
                calls.append(call)
    return top, calls[::-1]


def _armed(state: dict) -> bool:
    """Whether a miss of this key opens an item: the core from its switch, Python once it has held its bar."""
    return state["implementation"] != "python" or state["held"]


def _passed(state: dict, phase: str, block: dict) -> None:
    """A block that ended without a confirmed miss ends the miss of its phase."""
    state["misses"].pop(phase, None)
    if phase != "steady":
        return
    # A burst inside ten minutes confirms no miss, and it did not meet the bar either.
    if block["early"] < EARLY_SLOW and block["slow"] < BLOCK_SLOW:
        state["good"] = {"release": block["release"], "at": block["until"]}
    if block["calls"] >= BLOCK_CALLS:
        state["streak"] += 1
        if state["streak"] >= ARM_BLOCKS and state["implementation"] == "python":
            state["held"] = True


def _miss(block: dict) -> dict:
    timed, stages = block["timed"], block["stages"]
    return {
        "calls": block["calls"],
        "slow": block["slow"],
        "longest_stage": max(stages, key=stages.get) if stages else None,
        "work_ms": round(block["cpu_ms"] / timed) if timed else None,
        "waiting_ms": round(block["wait_ms"] / timed) if timed else None,
    }


def _says(row: dict, met_before: bool) -> str:
    """An open item in words, for the doctor and for an agent that talks to a person."""
    name = row["public"] + (" (deep)" if row["deep"] else "")
    when = " just after a start" if row["startup"] else ""
    detail = [_SERVED_BY.get(row["implementation"], row["implementation"])]
    if row["longest_stage"]:
        detail.append(f"longest stage {row['longest_stage']}")
    if row["work_ms"] is not None:
        detail.append(
            f"slow calls average {row['work_ms'] / 1000:.1f} s working and "
            f"{row['waiting_ms'] / 1000:.1f} s waiting"
        )
    if release := row["last_good_release"]:
        good = f"It last met the limit on release {release}."
    elif met_before:
        good = "It met the limit before rows recorded their release."
    else:
        good = "No release has met the limit here yet."
    return (
        f"{name} is slow here{when}: {row['slow']} of {row['calls']} calls took "
        f"{row['limit_ms'] / 1000:g} s or more ({', '.join(detail)}). {good}"
    )


class Judge:
    """Each sub-second command's verdict, replayed from the call ledger."""

    def __init__(self, state: dict | None = None) -> None:
        state = state or {}
        self.sequence: int = state.get("sequence", 0)
        self.keys: dict[str, dict] = state.get("keys", {})
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: Path) -> Judge:
        """The stored state, or an empty one, which the ledger then fills."""
        try:
            state = json.loads(path.read_bytes())
            if state["version"] == _STATE_VERSION:
                return cls(state)
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return cls()

    def save(self, path: Path) -> None:
        from .call_ledger import write_whole

        with self._lock:
            state = {"version": _STATE_VERSION, "sequence": self.sequence, "keys": self.keys}
            data = json.dumps(state).encode()
        write_whole(path, data)

    def catch_up(self, *, now: float | None = None) -> bool:
        """Count the ledger rows past the last one read; True when there were any.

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
        top, calls = _calls_after(path, call_ledger.archive_dir(), after, now - bar.window_seconds)
        with self._lock:
            for call in calls:
                self._count(call)
            self.sequence = top
        return True

    def _count(self, call: _Call) -> None:
        bar = _bar(JUDGE_BAR_ID)
        key = json.dumps([call.command, call.public, call.deep, call.implementation == "fallback"])
        state = self.keys.get(key)
        if state is None:
            state = self.keys[key] = {
                "command": call.command, "public": call.public, "deep": call.deep,
                "implementation": call.implementation, "held": False, "streak": 0,
                "judged_at": None, "opened_at": None, "good": None, "blocks": {}, "misses": {},
            }
        if state["implementation"] != call.implementation:
            # The other implementation's open blocks say nothing about this one. A miss stays.
            state.update(implementation=call.implementation, blocks={}, streak=0)
        phase = "start" if call.startup else "steady"
        block = state["blocks"].pop(phase, None)
        if block and call.at - block["since"] > bar.window_seconds:
            if block["calls"] >= bar.min_samples:
                _passed(state, phase, block)
            block = None
        block = block or {
            "since": call.at, "calls": 0, "slow": 0, "early": 0, "first_slow": None,
            "cpu_ms": 0.0, "wait_ms": 0.0, "timed": 0, "stages": {},
        }
        block.update(calls=block["calls"] + 1, until=call.at, release=call.release)
        confirmed = False
        if call.total_ms >= _limit_ms(call.command, call.deep):
            block["slow"] += 1
            block["early"] += block["calls"] <= EARLY_CALLS
            if block["first_slow"] is None:
                block["first_slow"] = call.at
            if call.cpu_ms is not None:
                block["timed"] += 1
                block["cpu_ms"] += call.cpu_ms
                block["wait_ms"] += max(call.total_ms - call.cpu_ms, 0.0)
            for name, ms in call.stages:
                block["stages"][name] = block["stages"].get(name, 0.0) + ms
            confirmed = (
                block["early"] >= EARLY_SLOW or block["slow"] >= BLOCK_SLOW
            ) and call.at - block["first_slow"] >= SLOW_SPREAD_SECONDS
        if confirmed or block["calls"] >= bar.min_samples:
            state["judged_at"] = call.at
        if confirmed:
            state["misses"][phase] = _miss(block)
            if phase == "steady":
                state["streak"] = 0
        elif block["calls"] >= BLOCK_CALLS:
            _passed(state, phase, block)
        else:
            state["blocks"][phase] = block
        if not state["misses"]:
            state["opened_at"] = None
        elif state["opened_at"] is None and _armed(state):
            state["opened_at"] = call.at

    def verdicts(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """One row for each judged key, and one for each sub-second command without calls.

        A verdict is `miss` (an open item), `met`, `not met yet` (no alert until the command has held
        its bar here) or `unknown` (too few calls lately, or no ledger)."""
        from .call_ledger import enabled
        from .commands import PRODUCT_COMMANDS

        now = time.time() if now is None else now
        bar, ledger = _bar(JUDGE_BAR_ID), enabled()
        rows: list[dict[str, Any]] = []
        with self._lock:
            states = sorted(self.keys.values(), key=lambda state: (state["opened_at"] or now, state["public"]))
            for state in states:
                if bar is None or state["command"] not in sub_second_commands():
                    continue
                if not ledger:
                    verdict = "unknown"
                elif state["opened_at"] is not None:
                    verdict = "miss"
                elif state["judged_at"] is None or now - state["judged_at"] > bar.window_seconds:
                    verdict = "unknown"
                else:
                    verdict = "met" if _armed(state) and not state["misses"] else "not met yet"
                row = {
                    "command": state["command"], "public": state["public"], "deep": state["deep"],
                    "implementation": state["implementation"], "verdict": verdict,
                    "last_good_release": (state["good"] or {}).get("release"),
                }
                miss = state["misses"].get("steady") or state["misses"].get("start")
                if miss and verdict != "unknown":
                    row |= miss | {
                        "startup": "steady" not in state["misses"],
                        "limit_ms": _limit_ms(state["command"], state["deep"]),
                    }
                    if verdict == "miss":
                        row["says"] = _says(row, state["good"] is not None)
                rows.append(row)
        # The class also lists public names; only the commands themselves are waiting for calls.
        called = {row["command"] for row in rows}
        idle = sub_second_commands() & {command.name for command in PRODUCT_COMMANDS}
        rows.extend({"command": command, "verdict": "unknown"} for command in sorted(idle - called))
        return rows


def judged_verdicts(*, now: float) -> list[dict[str, Any]]:
    """The doctor's view: the stored judge brought up to date with the ledger, and not stored back."""
    from . import call_ledger

    judge = Judge.load(call_ledger.ledger_dir() / JUDGE_STATE_FILENAME)
    if call_ledger.enabled():
        judge.catch_up(now=now)
    return judge.verdicts(now=now)


def core_summary(rows: list[dict[str, Any]]) -> str:
    """The verdict rows in words: each open item, each command not met yet with slow calls, the counts."""
    from .call_ledger import enabled

    if not enabled():
        return (
            "The call ledger is off, so no sub-second command is judged here; "
            "only the pull request check protects them."
        )
    parts = [row["says"] for row in rows if "says" in row]
    behind = [
        f"{row['public']}{' (deep)' if row['deep'] else ''} ({row['slow']} of {row['calls']} calls slow)"
        for row in rows
        if row["verdict"] == "not met yet" and "slow" in row
    ]
    if behind:
        parts.append(f"Not met yet: {', '.join(behind)}.")
    # A command has the worst verdict of its keys.
    # nosemgrep: ep-word-set -- the closed verdicts of `Judge.verdicts`, from least to most severe.
    order = ("unknown", "met", "not met yet", "miss")
    commands: dict[str, int] = {}
    for row in rows:
        commands[row["command"]] = max(commands.get(row["command"], 0), order.index(row["verdict"]))
    counts = collections.Counter(order[index] for index in commands.values())
    unknown = ", and only the pull request check protects the unknown ones" if counts["unknown"] else ""
    parts.append(
        f"Sub-second commands: {counts['miss']} slow, {counts['met']} met, "
        f"{counts['not met yet']} not met yet, {counts['unknown']} unknown{unknown}."
    )
    return " ".join(parts)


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
            if call_ledger.enabled() and judge.catch_up():
                judge.save(path)
        except Exception:  # noqa: BLE001 - the judge is advisory; the next pass reads the same rows
            log.warning("latency judge pass failed", exc_info=True)
        if stop.wait(JUDGE_INTERVAL_SECONDS):
            return


def open_items() -> list[dict[str, Any]]:
    """The open items, from memory. A process without a judge thread has none to tell."""
    if _JUDGE is None:
        return []
    return [row for row in _JUDGE.verdicts() if row["verdict"] == "miss"]


def core_line(block: list[dict[str, Any]], breach_pointer: str) -> str:
    """What the always-served bootstrap core says: the first slow command and how many more, else where
    the breach detail is. It names, and the section says: the core has a hard byte ceiling."""
    item = next((row for row in block if "says" in row), None)
    if item is None:
        return breach_pointer
    more = f" +{item['others']}" if item["others"] else ""
    return f"slow: {_named(item)}{more}; section=diagnostics_reading"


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
            {"command": row["public"], **{key: row[key] for key in _ITEM_FIELDS}}
            for row in open_items()
        ]
        rows = _WATCH.breaches(client=client, now=now)
    except Exception:  # noqa: BLE001 - a watch failure never breaks a bootstrap
        return None
    if not rows and not items:
        return None
    if full:
        return items + [{key: value for key, value in row.items() if key != "client"} for row in rows]
    if items:
        first = items[0]
        others = [name for name in dict.fromkeys(map(_named, items)) if name != _named(first)]
        items = [{
            "command": first["command"], "deep": first["deep"], "says": first["says"],
            "others": len(others), "also_slow": others[:NAMED_ITEMS],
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
