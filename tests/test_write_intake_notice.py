"""Every owner reply of the serving process carries a count-only `save_notice`.

Each case names the failure that only it catches. The serving process is the one that runs the
intake drainer (the `drainer` fixture); stdio and the CLI run none.
"""

from __future__ import annotations

import sqlite3
import time
import types
from pathlib import Path

import pytest
import test_write_intake
from test_write_no_loss import _mcp, _mcp_call

from evermatter import write_intake, write_intake_notice
from evermatter import write_intake_kept as kept

drainer = test_write_intake.drainer
managers = test_write_intake.managers


def _refuse_plan_item(mcp, item: str) -> dict:
    """An `add_plan_item` that its tool refuses for a wrong type; the intake keeps it."""
    sent = {"collection": "Planning/Roadmap", "item": item, "why": "agreed at the planning review"}
    return _mcp_call(mcp, "add_plan_item", sent)


def _end_every_grace(vault: Path) -> None:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET told_at = told_at - ?", (kept.GRACE_SECONDS + 1,))


def _search(mcp) -> dict:
    """A read's reply, which `search_memory` wraps under `result`."""
    return _mcp_call(mcp, "search_memory", {"query": "north meadow"})["result"]


def test_a_read_carries_the_count_only_notice_once_a_kept_saves_grace_ends(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: only save and recall replies named failed saves, so an agent that only read never
    told the person that a save had failed."""
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    inside_grace = _search(mcp)
    _end_every_grace(vault)

    after_grace = _search(mcp)

    assert "save_notice" not in inside_grace
    assert after_grace["save_notice"] == "1 save failed; see review."


def test_saves_not_confirmed_are_counted_apart_from_failed_ones(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: a save whose outcome nobody can tell was counted as failed, so the person sent
    again a save that may have landed."""
    mcp = _mcp(monkeypatch)
    for item in ("Ship the beta", "Ship the gamma", "Ship the delta"):
        _refuse_plan_item(mcp, item)
    _end_every_grace(vault)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET state = ?, error_code = ? "
                     "WHERE seq = (SELECT MIN(seq) FROM intake)",
                     (write_intake.FAILED, kept.OUTCOME_UNKNOWN))

    notice = _search(mcp)["save_notice"]

    assert notice == "2 saves failed, 1 save not confirmed; see review."


def test_a_dismissal_by_another_process_clears_the_notice_on_the_next_reply(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: the counts were read once per process, so a save dismissed from the CLI stayed on
    every reply until the service restarted."""
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    _end_every_grace(vault)
    assert _search(mcp)["save_notice"] == "1 save failed; see review."
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("DELETE FROM intake")

    cleared = _search(mcp)

    assert "save_notice" not in cleared


def test_a_kept_row_joins_the_notice_when_its_grace_ends_with_no_store_change(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: the counts changed only with the store, so a kept save whose grace ended while
    nothing else was written was never counted."""
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    assert "save_notice" not in _search(mcp)
    later = time.time() + kept.GRACE_SECONDS + 1
    monkeypatch.setattr(write_intake_notice, "time",
                        types.SimpleNamespace(time=lambda: later, monotonic=time.monotonic))

    notice = _search(mcp)["save_notice"]

    assert notice == "1 save failed; see review."


def test_a_full_kept_cap_shows_its_line_alone(vault: Path, managers, drainer, monkeypatch) -> None:
    """Defect: a scope at its kept cap lost every later input with no word to the person until a
    save of theirs was refused."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")

    notice = _search(mcp)["save_notice"]

    assert notice == "Kept saves are full; review them to keep new ones."


def test_a_process_without_the_drainer_adds_no_notice(vault: Path, managers, monkeypatch) -> None:
    """Defect: a stdio server or the CLI told of saves that only the serving process can show
    in review."""
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    _end_every_grace(vault)

    reply = _search(mcp)

    assert "save_notice" not in reply


def test_an_intake_that_cannot_be_read_shows_as_unknown(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: a store the notice could not read gave no notice, which reads as no failed save."""
    mcp = _mcp(monkeypatch)
    path = write_intake.store_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not an intake store")

    notice = _search(mcp)["save_notice"]

    assert notice == "Evermatter could not check for failed saves; see review."


def test_a_first_reply_waiting_for_a_count_refresh_shows_as_unknown(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    mcp = _mcp(monkeypatch)
    with write_intake_notice._counter(vault).lock:
        reply = _search(mcp)

    assert reply["save_notice"] == "Evermatter could not check for failed saves; see review."


def test_an_old_empty_notice_cannot_hide_a_new_failure_during_a_refresh(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    assert "save_notice" not in _search(mcp)
    _end_every_grace(vault)
    with write_intake_notice._counter(vault).lock:
        busy = _search(mcp)

    assert busy["save_notice"] == "Evermatter could not check for failed saves; see review."
    assert _search(mcp)["save_notice"] == "1 save failed; see review."


@pytest.mark.parametrize("upgrade_step", ["receipt projection", "kept counts"])
def test_an_incomplete_receipt_upgrade_cannot_publish_counts(
    vault, managers, drainer, monkeypatch, upgrade_step,
):
    mcp = _mcp(monkeypatch)
    _refuse_plan_item(mcp, "Ship the beta")
    _end_every_grace(vault)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        if upgrade_step == "receipt projection":
            conn.execute("UPDATE intake_scope_progress SET ready = 0")
        else:
            conn.execute("DROP TABLE intake_kept_totals")

    assert _search(mcp)["save_notice"] == "Evermatter could not check for failed saves; see review."
