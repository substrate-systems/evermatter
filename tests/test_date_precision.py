"""Unit date precision: the closed pack, the one history rule, and a unit's edge read back through `find`.

The end-to-end cases write real pages to a temporary vault, rebuild the graph and read the
result through `find`, with the graph clock fixed so each date is a literal.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from exomem import currency_boundary, date_precision, epistemic_graph, lexstore, semantic_units
from exomem import find as find_module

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


@pytest.fixture(scope="module")
def ada_vault(tmp_path_factory: pytest.TempPathFactory):
    vault = tmp_path_factory.mktemp("ada") / "vault"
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
