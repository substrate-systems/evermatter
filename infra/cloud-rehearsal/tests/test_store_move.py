"""The store-move mode's own decisions: what a wrong edit would otherwise show only after its long run on a cluster."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import runpy
import sys
from types import SimpleNamespace

import pytest
from cellctl.manifests import STORE_MIGRATION_ANNOTATION, UPGRADE_TARGET_ANNOTATION

from cloud_rehearsal import build, store_move
from cloud_rehearsal.__main__ import _parser, main
from cloud_rehearsal.report import StepFailure, StepRecord


def test_the_flag_runs_alone(capsys) -> None:
    assert _parser().parse_args(["run", "--store-move"]).store_move is True
    with pytest.raises(SystemExit):
        main(["run", "--store-move", "--release"])
    assert "runs alone; remove" in capsys.readouterr().err


def test_every_proof_needs_only_earlier_ones() -> None:
    seen: set[int] = set()
    for number, _proof, needs in store_move.PROOFS:
        assert set(needs) <= seen
        seen.add(number)


def test_the_settings_are_what_cellctl_parses() -> None:
    settings = dict(item.split("=", 1) for item in store_move.store_settings(named=["a", "b"], back=["c"], at_once=["a"], retry={"b": "f0"}))
    assert {name: json.loads(value) for name, value in settings.items()} == {
        "CELLCTL_STORE_MIGRATION_CELL_IDS": ["a", "b"], "CELLCTL_STORE_MIGRATION_ROLLBACK_CELL_IDS": ["c"],
        "CELLCTL_STORE_MIGRATION_IMMEDIATE_CELL_IDS": ["a"], "CELLCTL_STORE_MIGRATION_RETRY_AFTER": {"b": "f0"}}


def row(kind: str | None, minute: int) -> dict:
    return {"hold_kind": kind, "hold_started_at": dt.datetime(2030, 1, 1, 0, minute, tzinfo=dt.UTC)}


def subject(*holds: store_move.Hold) -> store_move.StoreMove:
    async def wait_cell(*_args, **_kwargs) -> dict:
        return {}

    ctx = SimpleNamespace(wait_cell=wait_cell)
    return store_move.StoreMove(ctx, store_move.HoldWatch(ctx, holds=list(holds)))


def check(moves: store_move.StoreMove, **expected) -> StepRecord:
    record = StepRecord(14, "check")
    asyncio.run(moves.one_hold(record, SimpleNamespace(label="B", cell_id="b"), 0, **expected))
    return record


def test_the_watch_counts_a_hold_once_and_keeps_what_an_ending_hold_clears() -> None:
    watch = store_move.HoldWatch(SimpleNamespace())
    first = watch.note("B", row("upgrade", 1))
    assert first is not None and watch.note("B", row("upgrade", 1)) is first
    watch.read(first, {UPGRADE_TARGET_ANNOTATION: "v2", STORE_MIGRATION_ANNOTATION: "migrate:f0"})
    watch.read(first, {})
    assert (first.target, first.store_action) == ("v2", "migrate:f0")
    assert watch.note("B", row(None, 1)) is None
    assert watch.note("B", row("upgrade", 2)) is not first
    assert len(watch.of(SimpleNamespace(label="B"))) == 2


def test_a_hold_that_moves_the_cell_on_its_own_image_passes() -> None:
    hold = store_move.Hold("B", "upgrade", "1", "v1", "v1", "migrate", True)
    assert check(subject(hold), image="v1", keeps_image=True, action="migrate").evidence["B_holds"][0]["keeps_image"] is True


@pytest.mark.parametrize("holds", [
    # A second attempt, an attempt on the old image, a move without a restore point, and a restored cell.
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", True), store_move.Hold("B", "upgrade", "2", "v2", "v2", "migrate", True)],
    [store_move.Hold("B", "upgrade", "1", "v1", "v1", "migrate", True)],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", False)],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", True), store_move.Hold("B", "restore", "2")],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", None, False)],
])
def test_a_hold_that_is_not_the_one_asked_for_fails(holds) -> None:
    with pytest.raises(StepFailure):
        check(subject(*holds), image="v2", keeps_image=False, action="migrate")


@pytest.mark.parametrize(("action", "released"), [("release", True), ("withhold", False)])
def test_the_image_script_sets_the_capability(tmp_path, monkeypatch, action, released) -> None:
    package = tmp_path / "evermatter" / "collection_store"
    package.mkdir(parents=True)
    (tmp_path / "evermatter" / "__init__.py").touch()
    start = "frozenset()" if released else "frozenset({VAULT_STORE_CLOUD_V1})"
    (package / "capability.py").write_text(f"VAULT_STORE_CLOUD_V1 = 'cloud'\nRELEASED = {start}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "evermatter", raising=False)
    monkeypatch.setattr(sys, "argv", ["script", action])
    runpy.run_path(str(build.RELEASE_STORE_CLOUD_MODULE), run_name="__main__")
    assert ("cloud" in runpy.run_path(str(package / "capability.py"))["RELEASED"]) is released
