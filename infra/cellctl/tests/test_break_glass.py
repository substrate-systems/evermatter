"""The break-glass reaper's pass and cellctl's overdue-binding alert (task 4.8, D6 amendment).

Admission and the real API server are proved in test_k3s_integration.py. These cases pin the
decisions a pass makes over what it lists, because a wrong one either keeps an opening alive past its
TTL or restarts a cell that is still in use.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from cellctl import alerts, reconcile
from cellctl.break_glass import (
    BreakGlassSettings,
    OpeningBinding,
    expires_at,
    overdue_bindings,
    reap_once,
    run_reaper,
    ttl_of,
)
from cellctl.main import build_break_glass_settings
from cellctl.reconcile import ClusterConfig

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
# An example format: the chart renders its own pattern into the environment (_break-glass.tpl).
SETTINGS = BreakGlassSettings(
    role="exomem-break-glass-cell", ttl_label="exomem.io/break-glass-ttl", ttl_pattern=re.compile(r"[0-9]+[smh]"),
    max_ttl=timedelta(minutes=55), overdue_after=timedelta(minutes=5),
)


def binding(namespace: str, name: str, *, age: timedelta, ttl: str | None = "30m") -> OpeningBinding:
    return OpeningBinding(namespace=namespace, name=name, created_at=NOW - age, ttl=ttl)


class FakeGateway:
    def __init__(self, bindings: list[OpeningBinding]) -> None:
        self.bindings = bindings
        self.pods_deleted: list[str] = []
        self.deleted: list[tuple[str, str]] = []
        self.fail_pods_in: set[str] = set()
        self.fail_delete_once = False

    def list_break_glass_bindings(self, role: str, ttl_label: str) -> list[OpeningBinding]:
        assert (role, ttl_label) == (SETTINGS.role, SETTINGS.ttl_label)
        return [b for b in self.bindings if (b.namespace, b.name) not in self.deleted]

    def delete_pods_in_namespace(self, namespace: str) -> None:
        if namespace in self.fail_pods_in:
            raise RuntimeError("api unavailable")
        self.pods_deleted.append(namespace)

    def delete_break_glass_binding(self, namespace: str, name: str) -> None:
        if self.fail_delete_once:
            self.fail_delete_once = False
            raise RuntimeError("reaper stopped between its two calls")
        self.deleted.append((namespace, name))


@pytest.mark.parametrize(
    ("ttl", "seconds"),
    [("45m", 2700), ("3000s", 3000), ("0s", 0), ("56m", 3300), ("1h", 3300)],
    ids=["minutes", "seconds", "zero", "over the bound", "an hour"],
)
def test_a_ttl_reads_as_written_and_never_above_the_bound(ttl: str, seconds: int) -> None:
    assert ttl_of(binding("ns", "b", age=timedelta(0), ttl=ttl), SETTINGS) == timedelta(seconds=seconds)


@pytest.mark.parametrize("ttl", [None, "", "soon", "1.5h", "-5m", "45", "45 m"])
def test_a_missing_or_unreadable_ttl_ends_the_opening_at_once(ttl: str | None) -> None:
    # Admission refuses these, so a binding that has one reached the cluster another way.
    opening = binding("ns", "b", age=timedelta(seconds=1), ttl=ttl)
    assert expires_at(opening, SETTINGS) == opening.created_at


# A deployment whose pattern admits every Go duration: the reader, not the pattern, decides what each means.
ANY_GO_TEXT = BreakGlassSettings(
    role=SETTINGS.role, ttl_label=SETTINGS.ttl_label, ttl_pattern=re.compile(r"\S*"), max_ttl=timedelta(days=1),
)


@pytest.mark.parametrize(
    ("ttl", "seconds"),
    [
        ("1h30m", 5400), ("90m", 5400), ("1m30s", 90),
        ("1.5h", 5400), (".5m", 30), ("1.m", 60), ("1.25s", 1.25),
        ("1500ms", 1.5), ("250us", 0.00025), ("250\u00b5s", 0.00025), ("250\u03bcs", 0.00025), ("2000000000ns", 2),
    ],
    ids=["two terms", "one term", "minutes and seconds", "fraction", "no integer part", "no fraction digits",
         "fraction of a second", "milliseconds", "microseconds", "micro sign", "Greek mu", "nanoseconds"],
)
def test_a_ttl_of_several_terms_or_a_fraction_reads_as_go_reads_it(ttl: str, seconds: float) -> None:
    assert ttl_of(binding("ns", "b", age=timedelta(0), ttl=ttl), ANY_GO_TEXT) == timedelta(seconds=seconds)


@pytest.mark.parametrize(
    "ttl",
    ["5", "m", ".m", "1.2.3h", "5x", "1h 30m", "1h-30m", "30mh", "1h30", "+5m", "-5m", "\u0663m",
     "9999999999999h"],
    ids=["no unit", "no number", "no digit at all", "two dots", "unknown unit", "space between terms",
         "sign inside", "unit with no number", "trailing number", "plus sign", "minus sign", "Arabic digit",
         "above Go's limit"],
)
def test_a_ttl_outside_go_syntax_ends_the_opening_at_once_even_where_the_pattern_admits_it(ttl: str) -> None:
    # Go's duration() errors on each, so admission refuses the value; the last one is also valid text that
    # a clamp to the bound would have kept alive for an hour.
    assert ttl_of(binding("ns", "b", age=timedelta(0), ttl=ttl), ANY_GO_TEXT) == timedelta(0)


def test_the_reaper_reads_a_ttl_only_in_the_format_the_chart_passes() -> None:
    # A deployment whose pattern allows minutes only: a value in seconds is a valid duration, but
    # admission would refuse it, so it ends the opening at once.
    minutes_only = BreakGlassSettings(role=SETTINGS.role, ttl_label=SETTINGS.ttl_label,
                                      ttl_pattern=re.compile(r"[0-9]+m"), max_ttl=SETTINGS.max_ttl)
    assert ttl_of(binding("ns", "b", age=timedelta(0), ttl="45m"), minutes_only) == timedelta(minutes=45)
    assert ttl_of(binding("ns", "b", age=timedelta(0), ttl="3000s"), minutes_only) == timedelta(0)


def test_the_last_expired_binding_restarts_the_namespace_and_a_live_one_prevents_it() -> None:
    gateway = FakeGateway([
        binding("exo-cell-alone", "gone", age=timedelta(minutes=31)),
        binding("exo-cell-busy", "gone", age=timedelta(minutes=31)),
        binding("exo-cell-busy", "next", age=timedelta(minutes=2)),
        binding("exo-cell-fresh", "live", age=timedelta(minutes=2)),
    ])

    report = reap_once(gateway, SETTINGS, NOW)

    assert gateway.pods_deleted == ["exo-cell-alone"]
    assert sorted(gateway.deleted) == [("exo-cell-alone", "gone"), ("exo-cell-busy", "gone")]
    assert report.restarted_namespaces == ["exo-cell-alone"] and report.deleted_bindings == 2


def test_a_pass_that_stops_between_its_two_calls_repeats_both_on_the_next_pass() -> None:
    gateway = FakeGateway([binding("exo-cell-a", "b", age=timedelta(minutes=31))])
    gateway.fail_delete_once = True

    first = reap_once(gateway, SETTINGS, NOW)
    assert gateway.deleted == [] and first.failed_namespaces == ["exo-cell-a"]
    assert gateway.pods_deleted == ["exo-cell-a"]

    reap_once(gateway, SETTINGS, NOW + timedelta(seconds=30))
    assert gateway.deleted == [("exo-cell-a", "b")]
    assert gateway.pods_deleted == ["exo-cell-a", "exo-cell-a"]


def test_a_namespace_whose_pods_cannot_be_deleted_keeps_its_binding_and_blocks_no_other() -> None:
    gateway = FakeGateway([
        binding("exo-cell-a", "b", age=timedelta(minutes=31)),
        binding("exo-cell-z", "b", age=timedelta(minutes=31)),
    ])
    gateway.fail_pods_in = {"exo-cell-a"}

    reap_once(gateway, SETTINGS, NOW)

    assert gateway.deleted == [("exo-cell-z", "b")]


def test_the_overdue_check_waits_out_the_grace_the_chart_sets() -> None:
    bindings = [
        binding("exo-cell-a", "late", age=timedelta(minutes=30 + 6)),
        binding("exo-cell-a", "within-grace", age=timedelta(minutes=30 + 4)),
        binding("exo-cell-a", "live", age=timedelta(minutes=2)),
    ]
    assert [b.name for b in overdue_bindings(bindings, SETTINGS, NOW)] == ["late"]


def test_the_reaper_loop_survives_a_failed_pass_and_still_beats() -> None:
    class Gateway(FakeGateway):
        calls = 0

        def list_break_glass_bindings(self, role: str, ttl_label: str) -> list[OpeningBinding]:
            Gateway.calls += 1
            if Gateway.calls == 1:
                raise RuntimeError("api unavailable")
            return super().list_break_glass_bindings(role, ttl_label)

    gateway = Gateway([binding("exo-cell-a", "b", age=timedelta(minutes=31))])
    beats: list[int] = []
    run_reaper(
        gateway, SETTINGS, timedelta(seconds=30),
        heartbeat=lambda: beats.append(1), clock=lambda: NOW, sleep=lambda seconds: None,
        stop=lambda: len(beats) >= 2,
    )

    assert beats == [1, 1] and gateway.deleted == [("exo-cell-a", "b")]


class _OverdueGateway:
    def __init__(self) -> None:
        self.bindings: list[OpeningBinding] | None = []
        self.reads = 0

    def list_break_glass_bindings(self, role: str, ttl_label: str) -> list[OpeningBinding]:
        self.reads += 1
        if self.bindings is None:
            raise RuntimeError("api unavailable")
        return self.bindings

    def read_secret_value(self, namespace: str, name: str, key: str) -> str:
        return "https://receiver.example/alerts/token"


async def test_a_binding_past_its_grace_raises_the_alert_and_deleting_it_resolves_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, bool]] = []
    monkeypatch.setattr(alerts, "deliver", lambda url, *, alert, active, observed_at: sent.append((alert, active)))
    cluster = _OverdueGateway()
    config = ClusterConfig(object_storage_bucket="b", break_glass=SETTINGS,
                           alert_delivery_secret=("exomem-platform", "exomem-hosted-alert-delivery", "url"))
    memory = reconcile.LoopMemory()
    overdue = binding("exo-cell-a", "b", age=timedelta(minutes=30 + 6))

    async def check_at(seconds: int) -> None:
        await reconcile._break_glass_alert(cluster, config, NOW + timedelta(seconds=seconds), memory)

    await check_at(0)  # nothing listed: a first, quiet state
    cluster.bindings = [overdue]
    await check_at(10)  # inside the interval: not read again
    assert cluster.reads == 1
    await check_at(70)
    cluster.bindings = None
    await check_at(140)  # an unreadable list neither raises nor resolves
    cluster.bindings = [overdue]
    await check_at(210)  # the same state again: folded
    cluster.bindings = []
    await check_at(280)

    assert sent == [(alerts.BREAK_GLASS_OVERDUE_ALERT, False), (alerts.BREAK_GLASS_OVERDUE_ALERT, True),
                    (alerts.BREAK_GLASS_OVERDUE_ALERT, False)]


def test_the_settings_come_from_the_environment_the_chart_renders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CELLCTL_BREAK_GLASS_ROLE", "some-role")
    monkeypatch.setenv("CELLCTL_BREAK_GLASS_TTL_LABEL", "example.test/ttl")
    monkeypatch.setenv("CELLCTL_BREAK_GLASS_TTL_PATTERN", "^[0-9]+m$")
    monkeypatch.setenv("CELLCTL_BREAK_GLASS_MAX_TTL_SECONDS", "1200")
    monkeypatch.setenv("CELLCTL_BREAK_GLASS_OVERDUE_SECONDS", "90")

    assert build_break_glass_settings(overdue_check=True) == BreakGlassSettings(
        role="some-role", ttl_label="example.test/ttl", ttl_pattern=re.compile("^[0-9]+m$"),
        max_ttl=timedelta(seconds=1200), overdue_after=timedelta(seconds=90))
    assert build_break_glass_settings(overdue_check=False).overdue_after is None
    monkeypatch.delenv("CELLCTL_BREAK_GLASS_ROLE")
    with pytest.raises(ValueError, match="CELLCTL_BREAK_GLASS_ROLE is required"):
        build_break_glass_settings(overdue_check=False)
