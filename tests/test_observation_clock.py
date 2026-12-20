"""An event, effective interval and observation can all have different dates."""

from pathlib import Path

import pytest
from test_observe_memory import PAGE, _page_hash, _page_source, _write_page

from evermatter import commands, semantic_index


def test_the_observation_has_its_own_clock_through_a_category_edit(tmp_path: Path) -> None:
    page = _write_page(tmp_path, source=_page_source(
        "## Timeline event\n- category: fact\n- id: annual\n- occurred_at: 2025-11-18\n\nFirst frost."
    ))
    original = semantic_index.current_parent_index_state(tmp_path, PAGE).document.units[0]
    change = dict(
        path=PAGE, unit_ref=original.unit_ref, expected_fingerprint=original.fingerprint,
        expected_hash=_page_hash(page), category="fact", content=original.content,
        observed_at="2026-03-01", observed_at_precision="month",
        reason="The witness reviewed the log later.",
    )
    preview = commands.op_observe_memory(tmp_path, operation="validate", **change)
    commands.op_observe_memory(
        tmp_path, operation="update", **change,
        transition_token=preview["semantic"]["transition_token"],
    )
    edited = semantic_index.current_parent_index_state(tmp_path, PAGE).document.units[0]
    commands.op_observe_memory(
        tmp_path, path=PAGE, operation="update", category=["fact", "constraint"],
        content=edited.content, unit_ref=edited.unit_ref, expected_hash=_page_hash(page),
        expected_fingerprint=edited.fingerprint, reason="Record both roles.",
    )
    [result] = commands.op_read_memory(tmp_path, path=PAGE, units=True)["units"]
    assert result["unit_ref"] == original.unit_ref
    assert result["occurred_at"] == "2025-11-18"
    assert result["observed_at"] == "2026-03-01" and result["observed_at_precision"] == "month"
    assert not result.get("as_of")


def test_a_new_observation_retains_the_effective_date_separately(tmp_path: Path) -> None:
    _write_page(tmp_path)
    commands.op_observe_memory(
        tmp_path, path=PAGE, category="fact", kind="record", content="The ferry began service.",
        as_of="2026-01-01", observed_at="2026-04-17",
    )
    [entry] = commands.op_read_memory(tmp_path, path=PAGE, units=True)["units"]
    assert entry["as_of"] == "2026-01-01"
    assert entry["observed_at"] == "2026-04-17" and entry["observed_at_precision"] == "day"


@pytest.mark.parametrize("operation", ["validate", "add"])
@pytest.mark.parametrize("observed_at", [None, "2026-04-17"])
def test_observation_precision_is_checked_before_the_save(tmp_path: Path, operation: str, observed_at: str | None) -> None:
    page = _write_page(tmp_path)
    before = _page_hash(page)
    with pytest.raises(ValueError, match="observed_at"):
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation=operation, category="fact", kind="record",
            content="The ferry began service.",
            observed_at=observed_at, observed_at_precision="month",
        )
    assert _page_hash(page) == before


def test_closing_the_interval_keeps_the_observation_and_redating_replaces_its_precision(tmp_path: Path) -> None:
    _write_page(tmp_path, source=_page_source(
        "## Observations\n\n- [fact] The late ferry stops here. ^stop\n"
    ))

    def change(**dates):
        [before] = commands.op_read_memory(tmp_path, path=PAGE, units=True)["units"]
        commands.op_observe_memory(tmp_path, path=PAGE, operation="update", unit=before["id"], **dates)
        [after] = commands.op_read_memory(tmp_path, path=PAGE, units=True)["units"]
        assert after["unit_ref"] == before["unit_ref"] and after["text"] == before["text"]
        return after

    change(observed_at="2025-01-01", observed_at_precision="year")
    closed = change(until="2026-02-01")
    assert closed["observed_at"] == "2025-01-01" and closed["observed_at_precision"] == "year"
    assert change(observed_at="2025-12-24")["observed_at_precision"] == "day"
    cleared = change(observed_at="")
    assert cleared["until"] == "2026-02-01"
    assert "observed_at" not in cleared and "observed_at_precision" not in cleared


def test_cli_date_survives_a_rest_read_and_an_mcp_edit(tmp_path, monkeypatch, capsys):
    from test_cli_core_ops import _run
    from test_command_surface_typed_refusals import _serve
    from test_rest_api import _client

    root, call = _serve(tmp_path, monkeypatch)
    _write_page(root, rel="Knowledge Base/Notes/Insights/Timetable.md", source=(
        "---\ntitle: Timetable\ntype: insight\nstatus: active\n---\n# Timetable\n"
    ))
    _write_page(root, source=_page_source("# Observe\n\nSee [[Timetable]]."))
    code, out, err = _run([
        "observe_memory", PAGE, "--operation", "add", "--category", "fact",
        "--content", "The ferry began service.", "--kind", "record",
        "--as-of", "2026-01-01", "--observed-at", "2026-04-01", "--observed-at-precision", "month", "--json",
    ], capsys)
    assert code == 0, (out, err)
    client = _client(root, monkeypatch, EVERMATTER_REST_API_KEY="fixture")
    response = client.post(
        "/api/read_memory", json={"path": PAGE, "units": True}, headers={"Authorization": "Bearer fixture"},
    )
    assert response.status_code == 200, response.text
    [entry] = response.json()["data"]["units"]
    assert entry["observed_at"] == "2026-04-01" and entry["observed_at_precision"] == "month"
    [before] = call("read_page", {"page": PAGE, "part": "units"})["units"]
    result = call("edit_note", {
        "note": PAGE, "why": "The original log gives the day.", "action": "edit_observation",
        "observation": before["id"], "observed_at": "2026-04-17",
    })
    assert not result.get("error"), result
    [after] = call("read_page", {"page": PAGE, "part": "units"})["units"]
    assert after["observed_at"] == "2026-04-17" and after["observed_at_precision"] == "day"
    assert after["as_of"] == "2026-01-01" and after["unit_ref"] == before["unit_ref"]


def test_a_precision_alone_is_refused_for_its_missing_date_not_for_missing_content(tmp_path: Path) -> None:
    page = _write_page(tmp_path, source=_page_source(
        "## Timeline event\n- category: fact\n- id: annual\n- occurred_at: 2025-11-18\n\nFirst frost."
    ))
    unit = semantic_index.current_parent_index_state(tmp_path, PAGE).document.units[0]
    with pytest.raises(ValueError, match="observed_at_precision needs observed_at"):
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="update", unit_ref=unit.unit_ref,
            expected_fingerprint=unit.fingerprint, expected_hash=_page_hash(page),
            observed_at_precision="month", reason="The witness reviewed the log later.",
        )
