"""Unit date precision: the closed pack, the one history rule, and a unit's edge read back through `find`.

The end-to-end cases write real pages to a temporary vault, rebuild the graph and read the
result through `find`, with the graph clock fixed so each date is a literal.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from evermatter import (
    currency_boundary,
    date_precision,
    epistemic_graph,
    lexstore,
    referent_runtime,
    semantic_units,
)
from evermatter import find as find_module

KB = "Knowledge Base"
ADA = f"{KB}/Entities/People/Ada.md"
TODAY = date(2026, 11, 30)


# --------------------------------------------------------------------------
# The pack and the history rule
# --------------------------------------------------------------------------


def test_the_shipped_precisions_are_a_closed_set_that_only_until_may_bound() -> None:
    assert set(date_precision.precisions()) == {"day", "month", "year", "on_or_before"}
    assert date_precision.default().key == "day"
    assert date_precision.keys_for("as_of") == ("day", "month", "year")
    assert date_precision.keys_for("until") == ("day", "month", "year", "on_or_before")
    assert date_precision.accepts("until", "on_or_before")
    assert not date_precision.accepts("as_of", "on_or_before")
    assert not date_precision.accepts("until", "fortnight")
    assert not date_precision.accepts("until", None)


@pytest.mark.parametrize(
    ("until", "precision", "first_history_day"),
    [
        ("2026-11-27", None, date(2026, 11, 28)),
        ("2026-11-27", "day", date(2026, 11, 28)),
        ("2026-11-27", "month", date(2026, 11, 1)),
        ("2026-11-27", "year", date(2026, 1, 1)),
        ("2026-11-27", "on_or_before", date(2026, 11, 27)),
        ("2026-12-31", "day", date(2027, 1, 1)),
        ("9999-12-31", "day", None),
        ("9999-12-31", "year", date(9999, 1, 1)),
        ("2026-11-27", "no-such-precision", date(2026, 11, 28)),
        ("2026-11-27", ["month"], date(2026, 11, 28)),
        ("not a date", "month", None),
        (None, "year", None),
    ],
)
def test_history_starts_by_the_precision_of_the_end(until, precision, first_history_day) -> None:
    assert date_precision.history_start(until, precision) == first_history_day


def test_a_unit_is_history_on_its_first_history_day_and_not_the_day_before() -> None:
    assert date_precision.is_history("2026-11-29", "day", TODAY)
    assert not date_precision.is_history("2026-11-30", "day", TODAY)
    assert date_precision.is_history("2026-11-30", "month", TODAY)
    assert not date_precision.is_history("2026-12-31", "month", TODAY)
    assert date_precision.is_history("2026-11-30", "on_or_before", TODAY)
    assert not date_precision.is_history("2026-12-01", "on_or_before", TODAY)
    assert not date_precision.is_history("not a date", "year", TODAY)


@pytest.mark.parametrize(
    ("provenance", "expected"),
    [
        ({"until": "2026-12-05"}, [date(2026, 12, 6)]),
        ({"until": "2026-12-05", "until_precision": "month"}, [date(2026, 12, 1)]),
        ({"until": "2026-12-05", "until_precision": "year"}, []),
        ({"until": "2027-03-05", "until_precision": "year"}, [date(2027, 1, 1)]),
        ({"until": "2026-12-05", "until_precision": "on_or_before"}, [date(2026, 12, 5)]),
        ({"until": "2026-11-30", "until_precision": "on_or_before"}, []),
    ],
)
def test_a_cached_packet_is_refreshed_on_the_day_the_end_makes_it_history(provenance, expected) -> None:
    assert currency_boundary.boundaries(provenance, today=TODAY) == expected


# --------------------------------------------------------------------------
# The unit rows
# --------------------------------------------------------------------------


def _parse(*rows: str):
    text = "## Timeline event\n- id: stint\n" + "".join(f"- {row}\n" for row in rows) + "\nA stint at a place.\n"
    return semantic_units.parse_semantic_units(text, path="Notes/stint.md")


def test_a_unit_keeps_its_dates_strict_and_states_each_precision() -> None:
    document = _parse("as_of: 2019-01-01", "as_of_precision: year", "until: 2021-03-31", "until_precision: on_or_before")

    assert not document.errors and not document.warnings
    unit = document.units[0]
    assert (unit.as_of, unit.as_of_precision) == ("2019-01-01", "year")
    assert (unit.until, unit.until_precision) == ("2021-03-31", "on_or_before")


def test_a_date_that_names_only_a_year_is_still_refused() -> None:
    document = _parse("until: 2021", "until_precision: year")

    assert [error.code for error in document.errors] == ["invalid_rich_until"]
    assert document.units[0].until is None and document.units[0].until_precision is None


def test_an_unknown_precision_is_refused_with_the_values_the_row_takes() -> None:
    document = _parse("until: 2021-03-31", "until_precision: fortnight")

    assert [error.code for error in document.errors] == ["invalid_rich_until_precision"]
    assert "day, month, year, on_or_before" in document.errors[0].remediation
    assert document.units[0].until_precision is None


def test_on_or_before_is_refused_on_as_of() -> None:
    document = _parse("as_of: 2019-01-01", "as_of_precision: on_or_before")

    assert [error.code for error in document.errors] == ["invalid_rich_as_of_precision"]
    assert "day, month, year" in document.errors[0].remediation
    assert "on_or_before" not in document.errors[0].remediation


def test_a_precision_with_no_date_is_a_warning_so_clearing_a_date_stays_writable() -> None:
    document = _parse("until_precision: month")

    assert not document.errors
    assert [warning.code for warning in document.warnings] == ["until_precision_without_date"]


@pytest.mark.parametrize(
    ("rows", "code", "expected"),
    [
        (("until: 2021-03-15", "until_precision: month"), "until_precision_date_mismatch", "2021-03-31"),
        (("until: 2021-03-15", "until_precision: year"), "until_precision_date_mismatch", "2021-12-31"),
        (("until: 2024-02-10", "until_precision: month"), "until_precision_date_mismatch", "2024-02-29"),
        (("as_of: 2019-06-15", "as_of_precision: month"), "as_of_precision_date_mismatch", "2019-06-01"),
        (("as_of: 2019-06-15", "as_of_precision: year"), "as_of_precision_date_mismatch", "2019-01-01"),
    ],
)
def test_a_month_or_year_that_its_date_does_not_close_is_a_warning_naming_the_date(rows, code, expected) -> None:
    document = _parse(*rows)

    assert not document.errors
    assert [warning.code for warning in document.warnings] == [code]
    assert expected in document.warnings[0].message and expected in document.warnings[0].remediation
    # The warning never rewrites the unit: the date stays as written.
    assert rows[0].split(": ")[1] in (document.units[0].until, document.units[0].as_of)


@pytest.mark.parametrize(
    "rows",
    [
        ("until: 2021-03-31", "until_precision: month"),
        ("until: 2021-12-31", "until_precision: year"),
        ("as_of: 2019-06-01", "as_of_precision: month"),
        ("as_of: 2019-01-01", "as_of_precision: year"),
        ("until: 2021-03-15", "until_precision: day"),
        ("until: 2021-03-15", "until_precision: on_or_before"),
        ("until: 2021-03-15",),
    ],
)
def test_a_date_that_closes_its_period_or_names_a_day_warns_of_nothing(rows) -> None:
    document = _parse(*rows)

    assert not document.errors and not document.warnings


def test_a_unit_serves_each_date_with_the_default_precision_when_it_states_none() -> None:
    unit = _parse("as_of: 2019-01-01", "until: 2021-03-31").units[0]

    assert date_precision.record(unit, TODAY) == {
        "as_of": "2019-01-01", "as_of_precision": "day",
        "until": "2021-03-31", "until_precision": "day", "history": True,
    }


# --------------------------------------------------------------------------
# A unit's edge, read back through find
# --------------------------------------------------------------------------


class _Clock(date):
    @classmethod
    def today(cls):
        return cls(TODAY.year, TODAY.month, TODAY.day)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _person(vault: Path, name: str, units: str = "") -> None:
    _write(
        vault, f"{KB}/Entities/People/{name}.md",
        f"---\ntype: entity\nentity_type: person\nstatus: active\nupdated: 2026-09-01\n---\n\n# {name}\n\n"
        f"## Summary\n\n- [fact] {name} is a person. ^p-1\n\n{units}",
    )


def _stint(anchor: str, target: str, **rows: str) -> str:
    metadata = "".join(f"- {key}: {value}\n" for key, value in rows.items())
    return (
        f"## Timeline event\n- id: {anchor}\n- relations: kin_of: [[{KB}/Entities/People/{target}]]\n"
        f"{metadata}\nAda and {target} are relatives, recorded as {anchor}.\n\n"
    )


# Each relative is related to Ada by one unit; the name says how that unit ends.
_RELATIVES = {
    "Ended": {"until": "2026-11-29"},
    "EndsToday": {"until": "2026-11-30"},
    "EndedAMonth": {"until": "2026-11-30", "until_precision": "month"},
    "EndsNextMonth": {"until": "2026-12-31", "until_precision": "month"},
    "EndedAYear": {"until": "2026-12-31", "until_precision": "year"},
    "EndsNextYear": {"until": "2027-12-31", "until_precision": "year"},
    "BoundedToday": {"until": "2026-11-30", "until_precision": "on_or_before"},
    "BoundedTomorrow": {"until": "2026-12-01", "until_precision": "on_or_before"},
    "NoEnd": {"as_of": "2019-01-01", "as_of_precision": "year"},
}


@pytest.fixture
def ada_vault(tmp_path: Path):
    vault = tmp_path / "vault"
    _person(vault, "Ada", "".join(_stint(name.lower(), name, **rows) for name, rows in _RELATIVES.items()))
    for name in _RELATIVES:
        _person(vault, name)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(epistemic_graph, "date", _Clock)
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        edges = {
            hit.path.rsplit("/", 1)[-1].removesuffix(".md"): hit.as_dict()["relation_match"]
            for hit in find_module.find(vault, query="", relations=["kin_of"], relation_of=ADA, limit=30)
        }
    return vault, edges


@pytest.mark.parametrize(
    ("relative", "history"),
    [
        ("Ended", True),
        ("EndsToday", False),
        ("EndedAMonth", True),
        ("EndsNextMonth", False),
        ("EndedAYear", True),
        ("EndsNextYear", False),
        ("BoundedToday", True),
        ("BoundedTomorrow", False),
        ("NoEnd", False),
    ],
)
def test_the_find_relation_filter_returns_each_edge_marked_history_by_its_end(ada_vault, relative, history) -> None:
    _, edges = ada_vault

    assert relative in edges, "an ended edge must still be returned"
    assert edges[relative].get("history", False) is history


def test_an_ended_relationship_stays_readable_with_its_dates_and_is_not_current(ada_vault) -> None:
    _, edges = ada_vault

    assert set(edges) == set(_RELATIVES)
    ended = edges["Ended"]
    assert ended["relation_type"] == "kin_of" and ended["counterpart"] == ADA
    assert (ended["until"], ended["until_precision"], ended["history"]) == ("2026-11-29", "day", True)
    assert "history" not in edges["EndsToday"]


def test_an_edge_carries_the_precision_its_unit_states(ada_vault) -> None:
    _, edges = ada_vault

    assert (edges["EndedAMonth"]["until"], edges["EndedAMonth"]["until_precision"]) == ("2026-11-30", "month")
    assert (edges["BoundedToday"]["until"], edges["BoundedToday"]["until_precision"]) == ("2026-11-30", "on_or_before")
    assert (edges["NoEnd"]["as_of"], edges["NoEnd"]["as_of_precision"]) == ("2019-01-01", "year")
    assert "until" not in edges["NoEnd"]


@pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")
def test_a_find_result_carries_each_precision_beside_its_date(ada_vault) -> None:
    vault, _ = ada_vault
    lexstore.ensure_fresh(vault)

    hits = find_module.find(
        vault, query="recorded as noend", result_level="unit", graph=False, mode="keyword", limit=30,
    )
    unit = next(hit.as_dict() for hit in hits if hit.unit_ref.endswith("Ada.md#noend"))

    assert (unit["as_of"], unit["as_of_precision"]) == ("2019-01-01", "year")
    assert "until" not in unit and "until_precision" not in unit


@pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")
def test_a_plain_iso_unit_shows_the_day_precision_it_always_had(ada_vault) -> None:
    vault, _ = ada_vault
    lexstore.ensure_fresh(vault)

    hits = find_module.find(
        vault, query="recorded as ended", result_level="unit", graph=False, mode="keyword", limit=30,
    )
    unit = next(hit.as_dict() for hit in hits if hit.unit_ref.endswith("Ada.md#ended"))

    assert (unit["until"], unit["until_precision"]) == ("2026-11-29", "day")
    assert "as_of_precision" not in unit


def test_a_value_no_reader_accepts_degrades_to_a_day_and_never_stops_the_read(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _person(vault, "Ada", (
        _stint("badprecision", "Birch", until="2021-03-31", until_precision="fortnight")
        + _stint("baddate", "Cedar", until="2021", until_precision="year")
        + _stint("lonely", "Dogwood", until_precision="month")
    ))
    for name in ("Birch", "Cedar", "Dogwood"):
        _person(vault, name)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    edges = {
        hit.path.rsplit("/", 1)[-1].removesuffix(".md"): hit.as_dict()["relation_match"]
        for hit in find_module.find(vault, query="", relations=["kin_of"], relation_of=ADA, limit=10)
    }

    assert set(edges) == {"Birch", "Cedar", "Dogwood"}
    assert (edges["Birch"]["until_precision"], edges["Birch"]["history"]) == ("day", True)
    assert not {"until", "until_precision", "history"} & set(edges["Cedar"])
    assert not {"until", "until_precision", "history"} & set(edges["Dogwood"])


def test_a_current_relation_to_a_page_outweighs_an_ended_one(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _person(vault, "Ada", (
        _stint("before", "Birch", until="2021-03-31")
        + _stint("again", "Birch", as_of="2023-05-01")
    ))
    _person(vault, "Birch")
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    hits = find_module.find(vault, query="", relations=["kin_of"], relation_of=ADA, limit=10)

    assert [hit.path for hit in hits] == [f"{KB}/Entities/People/Birch.md"]
    match = hits[0].as_dict()["relation_match"]
    assert "history" not in match and match["as_of"] == "2023-05-01"


# --------------------------------------------------------------------------
# Every reader that serves a relation marks the ended one as history
# --------------------------------------------------------------------------

BIRCH = f"{KB}/Entities/People/Birch.md"
CEDAR = f"{KB}/Entities/People/Cedar.md"


@pytest.fixture
def kin_vault(tmp_path: Path) -> Path:
    """Ada was a relative of Birch until 2021 and is one of Cedar: one link shape, one ended. The clock is real."""
    vault = tmp_path / "vault"
    _person(vault, "Ada", _stint("former", "Birch", until="2021-03-31") + _stint("current", "Cedar", as_of="2023-05-01"))
    for name in ("Birch", "Cedar"):
        _person(vault, name)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    return vault


def test_the_graph_neighbours_of_a_page_mark_the_ended_relation_as_history(kin_vault) -> None:
    neighbors = epistemic_graph.EpistemicGraphIndex(kin_vault).neighbors_for([ADA])

    kin = {neighbor.other_rel: neighbor.history for neighbor in neighbors if neighbor.relation_type == "kin_of"}
    assert kin == {BIRCH: True, CEDAR: False}


def test_an_ended_relation_corroborates_no_referent_of_the_present(kin_vault) -> None:
    facts = referent_runtime._edge_facts(
        kin_vault, anchors=[ADA], entity_paths=frozenset({BIRCH, CEDAR}), graph=True, anchor_cap=10,
    )

    assert {fact.candidate_path for fact in facts if fact.typed} == {CEDAR}


def test_the_taught_doubt_about_a_relation_is_a_belief_unit_that_assesses_it() -> None:
    """The skill's own example must commit: a refused example teaches agents to put doubt in the relation unit."""
    text = (
        "## Timeline event\n- id: worked-together\n"
        "- relations: colleague_of: [[Owner page]], evidenced_by: [[2025-03-14 call notes]]\n"
        "- as_of: 2019-01-01\n- as_of_precision: year\n- until: 2021-06-30\n- until_precision: month\n\n"
        "Worked together at a previous employer.\n\n"
        "## Belief\n- credence_holder: Owner name\n- credence: likely\n"
        "- relations: assesses: [[#worked-together]]\n\n"
        "The owner thinks they worked together at that employer, and is not certain.\n"
    )

    document = semantic_units.parse_semantic_units(text, path=ADA)

    assert not document.errors and not document.warnings
    relation, belief = document.units
    assert (relation.until, relation.until_precision) == ("2021-06-30", "month")
    assert [(item.kind, item.target) for item in belief.relations] == [("assesses", "[[#worked-together]]")]


@pytest.mark.parametrize(
    ("bounds", "lifecycle", "through", "expected"),
    [
        ({"as_of": "2026-03-01"}, "live", "2026-03-01", "applicable"),
        ({"as_of": "2026-03-01"}, "superseded", "2026-03-01", "indeterminate"),
        ({"as_of": "2026-03-01"}, "pending", "2026-05-01", "indeterminate"),
        ({"as_of": "2026-03-01"}, "abandoned", "2026-05-01", "indeterminate"),
        ({"until": "2026-04-20"}, "live", "2026-04-01", "indeterminate"),
        ({"until": "2026-04-20"}, "live", "2026-04-21", "outside"),
        ({"observed_at": "2026-04-01"}, "live", "2026-04-02", "indeterminate"),
        ({"as_of": "2026-01-01", "until": "2026-04-20", "until_precision": "on_or_before"},
         "live", "2026-03-01", "indeterminate"),
    ],
)
def test_a_partial_interval_cannot_prove_a_previous_fact(bounds, lifecycle, through, expected):
    assert date_precision.interval_at(date.fromisoformat(through), bounds, lifecycle=lifecycle) == expected


def test_a_period_anchor_is_not_an_exact_start_or_end():
    dates = {"as_of": "2024-02-01", "as_of_precision": "month",
             "until": "2024-04-30", "until_precision": "month"}
    expected = {
        "2024-01-31": "outside", "2024-02-01": "indeterminate", "2024-02-28": "indeterminate",
        "2024-02-29": "applicable", "2024-04-01": "applicable",
        "2024-04-02": "indeterminate", "2024-04-30": "indeterminate", "2024-05-01": "outside",
    }
    for day, state in expected.items():
        assert date_precision.interval_at(date.fromisoformat(day), dates, lifecycle="retired") == state


def test_observation_month_is_independent_of_the_event_and_changes_only_the_fingerprint():
    rows = ("occurred_at: 2025-11-18", "as_of: 2025-08-01", "observed_at: 2026-03-01")
    day = _parse(*rows)
    month = _parse(*rows, "observed_at_precision: month")
    assert not month.errors, month.errors
    exact, coarse = day.units[0], month.units[0]
    assert exact.unit_ref == coarse.unit_ref and exact.fingerprint != coarse.fingerprint
    assert date_precision.stated(exact)["observed_at_precision"] == "day"
    assert date_precision.stated(coarse) == {
        "as_of": "2025-08-01", "as_of_precision": "day",
        "observed_at": "2026-03-01", "observed_at_precision": "month",
    }
    assert coarse.occurred_at == "2025-11-18"


@pytest.mark.parametrize("rows", [
    ("observed_at_precision: year",),
    ("observed_at: 2026-03-02", "observed_at_precision: month"),
    ("observed_at: 2026-03-01", "observed_at_precision: on_or_before"),
    ("observed_at: 2026-02-29",),
])
def test_an_invalid_observation_date_cannot_be_saved(rows):
    assert any("observed_at" in error.code for error in _parse(*rows).errors)
