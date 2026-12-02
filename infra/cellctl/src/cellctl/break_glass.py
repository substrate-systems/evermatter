"""Ending break-glass openings (make-cloud-cells-operator-resistant D6 amendment, task 4.8).

An opening is one RoleBinding of the break-glass role in a cell's namespace, labelled with its TTL.
The chart's admission policy (operator-access.yaml) fixes what such a binding may be, and the chart
passes this module the role name, the label's key, the label's format and the TTL bound through the
environment, so none of them is written here.

The reaper (`python -m cellctl.main reap`) runs `reap_once` every period. A binding past its
creation time plus its TTL is expired. In a namespace where every binding has expired, one pass
deletes every pod, then the bindings. Deleting a binding alone would end no open session, because
the API server authorizes an exec stream once, when it opens. The binding is its own marker: a
reaper that stops between the two calls leaves it in place, and the next pass repeats both.

`overdue_bindings` is the check that runs outside the reaper, in cellctl's reconcile pass: it lists
the same bindings read-only, so a stopped reaper shows as an alert.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Protocol

logger = logging.getLogger("cellctl.break_glass")

# Admission reads a label that passes the chart's pattern with CEL's duration(), which takes Go's
# duration syntax (time.ParseDuration). The units, both micro signs and the term shape are a closed
# grammar that Go's specification fixes, so a regex over it checks format, not meaning. The chart's
# pattern picks which of them a label may use.
_GO_DURATION_SECONDS = {
    "ns": Fraction(1, 10**9), "us": Fraction(1, 10**6), "\u00b5s": Fraction(1, 10**6), "\u03bcs": Fraction(1, 10**6),
    "ms": Fraction(1, 10**3), "s": Fraction(1), "m": Fraction(60), "h": Fraction(3600),
}
_GO_DURATION_TERM = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|\u00b5s|\u03bcs|ms|s|m|h)")
# Go refuses a total above its 64-bit nanosecond count, and admission with it.
_GO_DURATION_LIMIT = Fraction(2**63 - 1, 10**9)


@dataclass(frozen=True)
class BreakGlassSettings:
    """What the chart renders for the break-glass objects. `overdue_after` is the overdue check's
    grace and is unset for the reaper, which does not read it."""

    role: str
    ttl_label: str
    # The chart's exomem.breakGlass.ttlPattern, the format admission checks the label with.
    ttl_pattern: re.Pattern[str]
    max_ttl: timedelta
    overdue_after: timedelta | None = None


@dataclass(frozen=True)
class OpeningBinding:
    namespace: str
    name: str
    created_at: datetime
    # The label's value as written, or None when the label is missing.
    ttl: str | None


class BindingGateway(Protocol):
    def list_break_glass_bindings(self, role: str, ttl_label: str) -> list[OpeningBinding]: ...  # pragma: no cover
    def delete_pods_in_namespace(self, namespace: str) -> None: ...  # pragma: no cover
    def delete_break_glass_binding(self, namespace: str, name: str) -> None: ...  # pragma: no cover


@dataclass
class ReapReport:
    deleted_bindings: int = 0
    restarted_namespaces: list[str] = field(default_factory=list)
    failed_namespaces: list[str] = field(default_factory=list)


def _go_duration_seconds(value: str) -> float | None:
    """Seconds in a Go duration, a sequence of terms that each hold a decimal number and a unit, or None
    for any other value: no sign, no space, no bare number, no total above Go's limit."""

    total = Fraction(0)
    position = 0
    while position < len(value):
        term = _GO_DURATION_TERM.match(value, position)
        if term is None:
            return None
        total += Fraction(term[1]) * _GO_DURATION_SECONDS[term[2]]
        position = term.end()
    if position == 0 or total > _GO_DURATION_LIMIT:
        return None
    return float(total)


def ttl_of(binding: OpeningBinding, settings: BreakGlassSettings) -> timedelta:
    """The binding's TTL, never above the bound. A missing label, or one that the chart's pattern
    refuses, ends the opening at once: admission refuses such a value, so the binding reached the
    cluster another way, and access that the policy would have refused must not outlive a pass."""

    if binding.ttl is None or not settings.ttl_pattern.fullmatch(binding.ttl):
        return timedelta(0)
    seconds = _go_duration_seconds(binding.ttl)
    if seconds is None:
        return timedelta(0)
    return min(timedelta(seconds=seconds), settings.max_ttl)


def expires_at(binding: OpeningBinding, settings: BreakGlassSettings) -> datetime:
    return binding.created_at + ttl_of(binding, settings)


def reap_once(gateway: BindingGateway, settings: BreakGlassSettings, now: datetime) -> ReapReport:
    """One pass. A namespace whose bindings have all expired loses its pods, then its bindings. A
    namespace that still holds a live binding loses only its expired ones, so a procedure that
    mints the next opening before the current one ends keeps its pods. A failure in one namespace
    leaves its bindings for the next pass and stops no other namespace's."""

    report = ReapReport()
    by_namespace: dict[str, list[OpeningBinding]] = defaultdict(list)
    for binding in gateway.list_break_glass_bindings(settings.role, settings.ttl_label):
        by_namespace[binding.namespace].append(binding)
    for namespace, bindings in sorted(by_namespace.items()):
        expired = [binding for binding in bindings if expires_at(binding, settings) <= now]
        if not expired:
            continue
        try:
            if len(expired) == len(bindings):
                gateway.delete_pods_in_namespace(namespace)
                report.restarted_namespaces.append(namespace)
            for binding in expired:
                gateway.delete_break_glass_binding(namespace, binding.name)
                report.deleted_bindings += 1
        except Exception as error:  # noqa: BLE001 - the next pass repeats this namespace
            report.failed_namespaces.append(namespace)
            logger.error("break-glass reaper: namespace %s was not fully ended, retrying next pass: %s",
                         namespace, error)
    return report


def overdue_bindings(bindings: list[OpeningBinding], settings: BreakGlassSettings, now: datetime) -> list[OpeningBinding]:
    """Bindings more than the grace past their TTL: a reaper that works has deleted each by then."""

    if settings.overdue_after is None:
        raise ValueError("the overdue check needs the chart's overdue grace")
    return [binding for binding in bindings if now - expires_at(binding, settings) > settings.overdue_after]


def run_reaper(
    gateway: BindingGateway,
    settings: BreakGlassSettings,
    period: timedelta,
    *,
    heartbeat: Callable[[], None],
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
    stop: Callable[[], bool] = lambda: False,
) -> None:
    """Runs `reap_once` every `period` until `stop`. A failed pass is logged and the loop goes on:
    the reaper's only job is to run again."""

    while not stop():
        started = clock()
        try:
            report = reap_once(gateway, settings, started)
            if report.deleted_bindings or report.failed_namespaces:
                logger.info(
                    "break-glass reaper: deleted %d binding(s), restarted pods in %s",
                    report.deleted_bindings, ", ".join(report.restarted_namespaces) or "no namespace",
                )
        except Exception as error:  # noqa: BLE001 - e.g. an unreadable API this period; the next pass retries
            logger.error("break-glass reaper: pass failed, retrying next period: %s", error)
        heartbeat()
        sleep(max(0.0, period.total_seconds() - (clock() - started).total_seconds()))
