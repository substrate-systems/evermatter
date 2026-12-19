"""Shape of scripts/activation_lexical_latency.py at a toy scale.

The harness's numbers are workstation evidence, not a CI gate; this only
proves it runs end to end, reports both shapes, and that the bounded shape
keeps the budget and still puts the named page first.
"""

from __future__ import annotations

import importlib.util
import math
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "activation_lexical_latency.py"
SPEC = importlib.util.spec_from_file_location("activation_lexical_latency", SCRIPT)
assert SPEC is not None
assert SPEC.loader is not None
harness = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = harness
SPEC.loader.exec_module(harness)

from evermatter import working_set_runtime  # noqa: E402


def test_percentile_is_nearest_rank() -> None:
    samples = [float(value) for value in range(1, 21)]
    assert harness.percentile(samples, 0.50) == 10.0
    assert harness.percentile(samples, 0.95) == 19.0
    assert harness.percentile([], 0.95) == 0.0


def test_the_harness_reports_both_shapes_after_reclaiming_a_stale_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    stale = tmp_path / (harness.SCRATCH_PREFIX + "abandoned")
    stale.mkdir()
    os.utime(stale, (1, 1))
    for key in ("EVERMATTER_STATE_ROOT", "EVERMATTER_WRITER_LEASE_STATE_DIR", "EVERMATTER_DISABLE_EMBEDDINGS"):
        monkeypatch.setenv(key, "")
    report = harness.run(pages=160, turns=3, repeat=1, turn_words=150, seed=4)

    assert not stale.exists()
    assert report["pages"] == 160
    assert set(report) >= {"unbounded", "bounded"}
    bounded = report["bounded"]
    assert bounded["samples"] == 3
    assert bounded["named_page_first"] == 1.0
    assert 0 < bounded["mean_units_kept"] <= working_set_runtime.ACTIVATION_LEXICAL_MAX_TERMS
    assert bounded["mean_units_dropped"] > 0
    assert report["unbounded"]["mean_units_kept"] is None


def test_timing_the_store_leaves_the_callers_vault_and_release_settings_intact(monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter.collection_store import capability

    released = capability.RELEASED
    monkeypatch.setenv(harness.OPERATOR_ENV, "test-operator")
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_URL", raising=False)
    original_vault = os.environ.get("EVERMATTER_VAULT_PATH")

    report = harness.run(pages=24, turns=1, repeat=1, turn_words=12, seed=4, arm="store")

    assert report["bounded"]["lexical.query.match.recorded"] == 1
    assert report["bounded"]["lexical.query.cpu_p95_ms"] > 0
    assert len(report["conditions"]["none"]["raw"][0]["bounded"]["ranking_sha256"]) == 64
    assert report["bounded"]["cold.lexical.query.cpu_recorded"] == 1
    assert report["bounded"]["cold.lexical.query.postings.cpu_recorded"] == 1
    assert os.environ.get("EVERMATTER_VAULT_PATH") == original_vault
    assert "EVERMATTER_WRITER_LEASE_URL" not in os.environ
    assert os.environ[harness.OPERATOR_ENV] == "test-operator"
    assert capability.RELEASED == released


def test_file_uploads_ignore_the_callers_writer_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    # A refused topology fails before any network call if the upload guard inherits it.
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", "invalid")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")

    report = harness.run(pages=24, turns=1, repeat=1, turn_words=12, seed=4, contentions=("upload2",))

    loads = list(report["conditions"]["upload2"]["raw"][0]["load"].values())
    assert all(not load["uploads_failed"] for load in loads), loads
    assert [load["uploads_completed"] for load in loads] == [2, 2]
    assert len(report["builds"]) == 2
    assert os.environ["EVERMATTER_WRITER_LEASE_TOPOLOGY"] == "invalid"


def test_shared_rare_words_sit_on_other_anchors_never_together(tmp_path: Path) -> None:
    """`shared` spreads each rare word to other anchors, but only the named
    page holds both of its words, so the case still has one right answer."""
    paths, named = harness.build_vault(tmp_path, 80, seed=4, shared=2)
    words = {rel: set((tmp_path / rel).read_text(encoding="utf-8").split()) for rel in paths}

    def holders(word: str) -> set[str]:
        return {rel for rel, held in words.items() if word in held}

    for rel, (first, second) in named.items():
        assert holders(first) & holders(second) == {rel}
        assert len(holders(first)) <= 3 and len(holders(second)) <= 3
    assert max(len(holders(first)) for first, _second in named.values()) == 3


@pytest.mark.parametrize(("script", "shared"), [("latin", 3), ("japanese", 0)])
def test_the_harness_reports_its_harder_cases(
    monkeypatch: pytest.MonkeyPatch, script: str, shared: int
) -> None:
    """Rare words shared with other anchors, and a turn of long unspaced runs:
    both run end to end and the bounded shape keeps the unit budget. How often
    the named page comes first is what the case measures, so only the
    Japanese case, whose names are unique, pins it."""
    for key in ("EVERMATTER_STATE_ROOT", "EVERMATTER_WRITER_LEASE_STATE_DIR", "EVERMATTER_DISABLE_EMBEDDINGS"):
        monkeypatch.setenv(key, "")
    report = harness.run(
        pages=160, turns=3, repeat=1, turn_words=150, seed=4, script=script, shared=shared
    )

    assert (report["script"], report["shared"]) == (script, shared)
    bounded = report["bounded"]
    assert bounded["samples"] == 3
    assert 0.0 <= bounded["named_page_first"] <= 1.0
    assert 0 < bounded["mean_units_kept"] <= working_set_runtime.ACTIVATION_LEXICAL_MAX_TERMS
    if script == "japanese":
        assert bounded["named_page_first"] == 1.0


def test_the_harness_times_a_short_common_turn_warm_and_cold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Twelve head words and no name: the turn the budget keeps whole. Both
    shapes run, nothing is named, and the bounded shape also reports a p95
    with its term-frequency cache emptied before every turn."""
    for key in ("EVERMATTER_STATE_ROOT", "EVERMATTER_WRITER_LEASE_STATE_DIR", "EVERMATTER_DISABLE_EMBEDDINGS"):
        monkeypatch.setenv(key, "")
    report = harness.run(pages=160, turns=3, repeat=1, turn_words=12, seed=4, common=True)

    assert report["common_turn"] is True
    bounded = report["bounded"]
    assert bounded["samples"] == 3
    assert bounded["named_page_first"] is None
    assert bounded["cold_p95_ms"] is not None and bounded["cold_p95_ms"] > 0
    assert bounded["cold.lexical.query.cpu_recorded"] == 3
    raw = report["conditions"]["none"]["raw"][0]["bounded"]
    assert raw["ranking_sha256"] == raw["cold_ranking_sha256"]
    assert bounded["mean_units_kept"] == working_set_runtime.ACTIVATION_LEXICAL_MAX_TERMS
    assert report["unbounded"]["cold_p95_ms"] is None


@pytest.mark.parametrize("change", ["score", "order"])
def test_the_cold_digest_detects_score_or_rank_drift(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    cold = False

    def clear() -> None:
        nonlocal cold
        cold = True

    def measure(*args):
        hits = [("a", 1.0), ("b", 1.0)]
        if cold:
            hits = [("a", math.nextafter(1.0, 2.0)), hits[1]] if change == "score" else hits[::-1]
        return hits, "available", harness._Turn(0, 1, 1, 1, None, {}, {})

    monkeypatch.setattr(harness, "_measure", measure)
    arm = harness._Arm(Path(), {}, [], 2, lambda *_: None, lambda: None, {}, clear)
    metrics = harness._time_shape(arm, [("query", "a")], 1, bounded=True)
    assert metrics["cold_ranking_sha256"] != metrics["ranking_sha256"]


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs the kernel's view of open files")
def test_the_held_file_check_names_a_file_held_outside_scratch_by_its_resolved_path(tmp_path: Path) -> None:
    """Native code opens files that the Python audit never sees. The kernel's view of the process
    still names a file held outside scratch, through a symlink, while the scratch's own files and the
    listing of the directories above it stay quiet."""
    scratch, outside = tmp_path / "scratch", tmp_path / "outside"
    scratch.mkdir()
    outside.mkdir()
    (outside / "held.db").write_bytes(b"x")
    (scratch / "link.db").symlink_to(outside / "held.db")
    (scratch / "own.db").write_bytes(b"x")
    audit = harness.ReadAudit()
    audit.confine(scratch)
    try:
        os.listdir(scratch.parent)
        descriptors = [os.open(scratch / name, os.O_RDONLY) for name in ("link.db", "own.db")]
        audit.sample_held()
        for descriptor in descriptors:
            os.close(descriptor)
    finally:
        audit.release()

    held = audit.report_held()
    assert {"path": str((outside / "held.db").resolve()), "kind": "descriptor"} in held
    assert not [item for item in held if item["path"].startswith(str(scratch.resolve()))]
    assert audit.report() == []
