"""An agent links a new collection to its parent and stores measured numbers with their units, in the calls it makes.

A child collection used to be created without its link to the parent, because the silent create refused references,
and a measured number landed in prose or in a bare field whose unit nobody could check. These tests drive the Records
facade on a served store, the way `add_record` and `edit_record` reach it.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
import yaml
from test_automatic_collection import WHY
from test_automatic_collection import file_vault as file_vault  # noqa: F401 - the fixture, by name
from test_automatic_collection import (
    silent_capture as silent_capture,  # noqa: F401 - autouse: capture is silent
)
from test_collection_field_admission import GUEST, OWNER
from test_collection_store_governance import _record_writer
from test_collection_store_s1_gate import A_PATH
from test_collection_store_service import _retitle
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_sqlite_only import PATH as SQLITE_PATH
from test_collection_store_sqlite_only import READINGS
from test_collection_store_sqlite_only import SQLITE as SQLITE_MANIFEST
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_governance_egress import write_rule, write_scope

from evermatter import (
    automatic_collection,
    commands,
    envelope,
    measurement_units,
    public_surface,
    public_tools,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import typed_storage, unit_declarations
from evermatter.governance.principal import request_scope
from evermatter.query_engine import sql_policy
from evermatter.vocabulary import registry

CHILD = "Drying runs"
#: SQL and its describe run only where SQLite refuses a misspelled double-quoted name, which Python 3.11 cannot ask.
needs_sql = pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")


def refusal(root, **arguments) -> dict:
    with pytest.raises(OpError) as refused:
        served_call(root, "record_memory", **arguments)
    return refused.value.as_public_dict()


def inspected(root, collection) -> dict:
    return served_call(root, "record_memory", action="inspect", collection=collection)


def rows(root, collection) -> list[dict]:
    return served_call(root, "record_memory", action="query", collection=collection).get("rows", [])


def create_child(root, item, references=None, collection=CHILD):
    declared = {"natural_key": ["run"], **({"references": references} if references is not None else {})}
    return served_call(root, "record_memory", action="append", collection=collection, item=item, why=WHY,
                       new_collection=declared)


def after_setup(call) -> dict:
    """What `call` answers once the create before it has set up its collection, which refuses writes as busy until then."""
    for _ in range(200):
        try:
            answer = call()
        except OpError as busy:
            if busy.as_public_dict().get("code") != "COLLECTION_STORE_BUSY":
                raise
        else:
            if answer.get("code") != "COLLECTION_STORE_BUSY":
                return answer
        time.sleep(0.1)
    raise AssertionError("the collection stayed busy")


@pytest.fixture
def served(service, tmp_path, monkeypatch):
    # The vault's file collection shares the store collection's title until it is retitled, and a title must name one.
    _retitle(service.root, A_PATH, "Notebook")
    # SQL is on by this config, not by the install's default, which another test's environment can turn off.
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
    return service.root


def test_a_child_collection_links_to_its_parent_and_types_measured_fields_in_its_first_call(served):
    receipt = create_child(served, {"run": "r1", "batch": "Canonical", "dried": {"value": "1.50", "unit": "kg"},
                                    "final": {"value": None, "unit": "g"}}, references={"batch": "Work"})

    links = inspected(served, receipt["collection_id"])["references"]
    assert receipt["outcome"] == "committed"
    assert [(link["reference"], link["collection"], link["resolved_rows"]) for link in links] == [("batch", CID, 1)]
    assert [(row["dried"], row.get("final")) for row in rows(served, receipt["collection_id"])] == [(1.5, None)]


def test_a_later_value_in_another_unit_is_stored_in_the_field_unit_and_the_receipt_says_so(served):
    cid = create_child(served, {"run": "r1", "final": {"value": None, "unit": "g"}})["collection_id"]

    receipt = served_call(served, "record_memory", action="append", collection=cid, why=WHY,
                          item={"run": "r2", "final": {"value": 0.9, "unit": "kg"}})

    assert receipt["conversions"] == ["final: stored 900 g from 0.9 kg"]
    assert {row["run"]: row.get("final") for row in rows(served, cid)} == {"r1": None, "r2": 900}


def test_a_first_pressure_reading_sets_the_fields_unit(served):
    receipt = create_child(served, {"run": "r1", "pressure": {"value": 145, "unit": "mmHg"}},
                           collection="Pressure readings")

    assert receipt["outcome"] == "committed"
    found = served_call(served, "record_memory", action="query", collection=receipt["collection_id"])
    assert found["units"]["pressure"] == "mmHg"
    assert [row["pressure"] for row in found["rows"]] == [145]


def test_each_health_unit_and_its_spellings_resolve_to_the_same_symbol():
    spellings = {
        "mmHg": ("mm Hg",), "psi": (),
        "bpm": ("beats per minute", "beats/min", "BPM"), "breaths/min": ("breaths per minute",),
        "mmol/L": ("mmol/l",), "µmol/L": ("umol/L", "umol/l", "µmol/l", "μmol/L"),
        "nmol/L": ("nmol/l",), "pmol/L": ("pmol/l",),
        "g/L": ("g/l",), "g/dL": ("g/dl",), "mg/L": ("mg/l",), "mg/dL": ("mg/dl",), "mg/mL": ("mg/ml",),
        "µg/L": ("µg/l", "ug/L", "ug/l", "mcg/L", "mcg/l", "μg/L", "μg/l"), "ng/mL": ("ng/ml",),
        "mmol/mol": (), "IU": ("iu",), "mIU": (), "IU/L": ("IU/l",), "mIU/L": ("mIU/l",),
        "U/L": ("U/l",), "kg/m²": ("kg/m2",),
    }

    assert {
        (symbol, written): measurement_units.resolve(None, written).symbol
        for symbol, variants in spellings.items() for written in (symbol, *variants)
    } == {(symbol, written): symbol for symbol, variants in spellings.items() for written in (symbol, *variants)}


def test_a_vaults_own_concentration_scale_never_converts_with_the_shipped_one(file_vault):
    # The vault named the quantity before the pack did, with mg/dL as its reference: 1 mg/mL is 100 of it, never 1.
    overlay(file_vault, {"mg-dl": vault_unit("mg/dL", quantity="mass-concentration")})
    manifest = manifest_text().replace("    count: {type: integer}\n", "    level: {type: number, unit: mg-dl}\n")
    commands.op_record_memory(file_vault, "create", manifest_path=manifest_path(), manifest_text=manifest, why=WHY)

    def add(title, unit):
        return commands.op_record_memory(file_vault, "append", collection="Work", why=WHY,
                                         item={"title": title, "level": {"value": "1.00", "unit": unit}})

    add("own", "mg/dL")
    with pytest.raises(OpError) as refused:
        add("shipped", "mg/mL")

    assert refused.value.code == "UNIT_QUANTITY_MISMATCH"
    answer = commands.op_record_memory(file_vault, "query", collection="Work")
    assert {row["title"]: row["level"] for row in answer["rows"]} == {"own": 1}


@pytest.mark.parametrize("own", [
    {"torr": ("mmHg", "1")}, {"cmh2o": ("cmH2O", "1"), "torr": ("mmHg", "1.36")}, {"cmh2o": ("cmH2O", "1")},
    {"torr": ("mmHg", "0.133322")}, {"torr": ("mmHg", "133")},
], ids=["its-reference", "beside-its-reference", "another-unit", "kilopascal-reference-unsaid", "rounded-pascal"])
def test_a_vaults_own_pressure_units_never_convert_with_the_pressure_units_shipped_later(tmp_path, own):
    # Defect: 120 mm Hg, a spelling that only the shipped unit has, was stored as 15999 or 120000 in a vault's mmHg.
    overlay(tmp_path, {key: vault_unit(symbol, quantity="pressure", factor=factor) for key, (symbol, factor) in own.items()})

    for symbol, _factor in own.values():
        local = measurement_units.resolve(tmp_path, symbol)
        assert local.key in own and measurement_units.convert(120, local, local).stored == 120
        for written in ("mm Hg", "psi"):
            with pytest.raises(measurement_units.UnitError) as refused:
                measurement_units.convert(120, measurement_units.resolve(tmp_path, written), local)
            assert refused.value.code == "UNIT_QUANTITY_MISMATCH"


def test_a_vaults_own_pressure_unit_converts_with_the_older_shipped_units_as_before(tmp_path):
    overlay(tmp_path, {"torr": vault_unit("mmHg", quantity="pressure", factor="133")})

    torr, kilopascal = (measurement_units.resolve(tmp_path, name) for name in ("mmHg", "kPa"))
    assert measurement_units.convert(133, kilopascal, torr).stored == 1000


def test_the_shipped_pressure_units_of_health_convert_with_each_other():
    mercury, inch = (measurement_units.resolve(None, name) for name in ("mmHg", "psi"))
    assert measurement_units.convert("1.00", inch, mercury).stored == 51.715


@pytest.mark.parametrize("own", [False, True])
def test_a_concentration_the_vocabulary_lacks_is_never_sent_as_its_amount_alone(tmp_path, own):
    if own:
        overlay(tmp_path, {"unit-of-activity": vault_unit("IU", quantity="activity")})
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(tmp_path, "IU/mL")

    assert "send the unit IU" not in refused.value.reason
    assert "measurement-units.yaml" in refused.value.reason


def test_mass_and_amount_of_substance_in_a_volume_do_not_convert():
    amount = measurement_units.resolve(None, "mmol/L")
    mass = measurement_units.resolve(None, "mg/dL")
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.convert(5, amount, mass)

    assert refused.value.code == "UNIT_QUANTITY_MISMATCH"


@pytest.mark.parametrize("key", ["local-pressure", "millimetre-of-mercury"])
def test_a_vault_pressure_unit_keeps_its_key_and_meaning_after_the_pack_adds_it(tmp_path, key):
    overlay(tmp_path, {key: vault_unit("mmHg", quantity="local-pressure", factor="2")})

    loaded = registry.load(measurement_units.SPEC, tmp_path)
    assert any(finding["code"] == "core_shadowed" for finding in loaded.findings)
    local = measurement_units.resolve(tmp_path, "mmHg")
    assert (local.key, local.quantity, local.factor) == (key, "local-pressure", 2)
    assert measurement_units.shown(tmp_path, {"pressure": local.key}) == {"units": {"pressure": "mmHg"}}


def test_a_value_of_another_quantity_is_refused_and_nothing_is_written(served):
    cid = create_child(served, {"run": "r1", "salt": {"value": 27, "unit": "g"}})["collection_id"]

    error = refusal(served, action="append", collection=cid, why=WHY,
                    item={"run": "r2", "salt": {"value": 27, "unit": "ml"}})

    assert error["code"] == "UNIT_QUANTITY_MISMATCH"
    assert [row["run"] for row in rows(served, cid)] == ["r1"]


@pytest.mark.parametrize("target", ["No such collection", "ref:5b0c1d4e-0000-4000-8000-00000000abcd"])
def test_a_reference_to_a_collection_the_caller_cannot_read_creates_nothing_and_names_nothing(served, target):
    error = refusal(served, action="append", collection=CHILD, why=WHY, item={"run": "r1", "batch": "Canonical"},
                    new_collection={"natural_key": ["run"], "references": {"batch": target}})

    assert error["code"] == "INVALID_REFERENCE_TARGET"
    assert target.removeprefix("ref:") not in str(error)
    assert refusal(served, action="query", collection=CHILD)["code"] == "INVALID_COLLECTION_PATH"


def test_a_reference_field_does_not_count_toward_the_field_bound(served):
    content = {"run": "r1", **{f"note_{index}": "x" for index in range(automatic_collection.MAX_FIELDS - 1)}}

    receipt = create_child(served, {**content, "batch": "Canonical"}, references={"batch": "Work"})

    declared = inspected(served, receipt["collection_id"])["field_release_basis"]["fields"]
    assert receipt["outcome"] == "committed" and len(declared) == automatic_collection.MAX_FIELDS + 1


def test_new_fields_adds_a_field_that_links_to_an_existing_collection(served):
    created = create_child(served, {"run": "r1"})

    receipt = served_call(served, "record_memory", action="append", collection=created["collection_id"], why=WHY,
                          item={"run": "r2", "batch": "Canonical"}, new_fields=["batch"],
                          references={"batch": "Work"})

    assert receipt["outcome"] == "committed"
    links = inspected(served, created["collection_id"])["references"]
    assert [(link["reference"], link["collection"]) for link in links] == [("batch", CID)]


def test_an_unknown_unit_refuses_the_create_with_the_fix(served):
    error = refusal(served, action="append", collection=CHILD, why=WHY, new_collection={"natural_key": ["run"]},
                    item={"run": "r1", "length": {"value": 3, "unit": "furlongs"}})

    assert error["code"] == "UNIT_UNKNOWN" and "add the unit to the vault overlay" in error["message"]


@pytest.mark.parametrize(("value", "source", "target", "stored"), [
    (1.713, "kg", "g", 1713),
    (0.5, "lb", "g", 226.8),
    (350, "°F", "°C", 176.667),
    ("1.50", "kg", "g", 1500),
    (0, "°C", "K", 273.15),
])
def test_a_conversion_is_rounded_once_below_the_source_last_digit(value, source, target, stored):
    converted = measurement_units.convert(
        value, measurement_units.resolve(None, source), measurement_units.resolve(None, target))

    assert converted.stored == stored


@pytest.mark.parametrize("value", ["1" * 61, "1E-400", "1E+308", float("nan"), True])
def test_a_value_out_of_range_is_refused_not_crashed(value):
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.convert(value, measurement_units.resolve(None, "kg"), measurement_units.resolve(None, "mg"))

    assert refused.value.code == "UNIT_VALUE_INVALID"


def test_a_symbol_matches_only_with_its_own_case():
    # Mg is a megagram, mg a milligram: folding a symbol's case would store a value a billion times off.
    assert measurement_units.resolve(None, "mg").key == "milligram"
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, "Mg")

    assert refused.value.code == "UNIT_UNKNOWN"


def weighed(root) -> str:
    """Drying runs whose `salted_gross` the first value declares in grams, with three rows and a `kind` to group by."""
    cid = create_child(root, {"run": "r1", "kind": "a", "salted_gross": {"value": 1500, "unit": "g"}})["collection_id"]
    for run, kind, grams in (("r2", "b", 200), ("r3", "a", 100)):
        # A create finishes setting up its collection in the background, and a write in that window is told to
        # retry; a loaded machine stretches the window, so the helper retries as that reply says.
        for _ in range(200):
            try:
                served_call(root, "record_memory", action="append", collection=cid, why=WHY,
                            item={"run": run, "kind": kind, "salted_gross": grams})
                break
            except OpError as busy:
                if busy.as_public_dict().get("code") != "COLLECTION_STORE_BUSY":
                    raise
                time.sleep(0.1)
    return cid


def asked(root, collection, **arguments) -> dict:
    return served_call(root, "record_memory", action="query", collection=collection, **arguments)


def statement(root, text, **query) -> dict:
    return served_call(root, "record_memory", action="query", query={"version": 1, "sql": text, **query})


def test_a_row_query_names_the_unit_of_each_measured_field_it_returns(served):
    # Defect: 1500 came back as a bare number, so a reader could not tell grams from kilograms.
    cid = weighed(served)

    assert asked(served, cid)["units"] == {"salted_gross": "g"}
    assert "units" not in asked(served, cid, columns=["run"])


def test_a_flat_total_keeps_the_unit_and_a_count_has_none(served):
    # Defect: a sum of grams read as a bare number, or a count of rows read as grams.
    cid = weighed(served)

    assert asked(served, cid, aggregate="sum:salted_gross")["units"] == {"sum": "g"}
    assert asked(served, cid, aggregate="latest:salted_gross")["units"] == {"salted_gross": "g"}
    assert "units" not in asked(served, cid, aggregate="count")


def test_a_total_that_did_not_read_every_value_whole_reaches_the_caller_with_its_note(served):
    # Defect: the check of the reply's shape refused a note beside a number, so the whole query was withheld.
    cid = create_child(served, {"run": "r1", "kind": "45 min"})["collection_id"]

    for function in ("sum", "avg"):
        found = once_published(served, action="query", collection=cid, aggregate=f"{function}:kind")["aggregate"]
        assert (found[function], found["n"]) == (45.0, 1)
        assert "0 left out, 1 read only in part" in found["note"]
    assert asked(served, cid, aggregate="max:kind")["aggregate"] == {"max": 45.0, "n": 1}
    assert "1 read only in part" in asked(served, cid, aggregate="profile")["aggregate"]["dataset_card"]


def test_a_typed_query_names_the_unit_of_its_rows_and_its_totals_and_not_its_counts(served):
    # Defect: the typed grammar's rows and groups never said what unit their numbers were in.
    cid = weighed(served)
    groups = {"version": 1, "group_by": [{"field": "kind"}], "aggregates": {
        "total": {"op": "sum", "field": "salted_gross"}, "runs": {"op": "count"},
        "heaviest": {"op": "max", "field": "salted_gross"}}}

    assert asked(served, cid, query={"version": 1, "select": ["run", "salted_gross"]})["units"] == {"salted_gross": "g"}
    assert asked(served, cid, query=groups)["units"] == {"total": "g", "heaviest": "g"}
    assert "units" not in asked(served, cid, query={"version": 1, "select": ["run"]})


def test_a_path_through_a_reference_names_the_unit_of_the_field_it_reads_in_the_other_collection(served):
    # Defect: a measured field read through a reference lost its unit, which only the target collection declares.
    weighed(served)
    notes = create_child(served, {"run": "n1", "weighing": "r1"}, references={"weighing": CHILD},
                         collection="Run notes")["collection_id"]

    reply = asked(served, notes, query={"version": 1, "select": ["run", "weighing.salted_gross"]})

    assert reply["rows"][0]["weighing.salted_gross"] == 1500
    assert reply["units"] == {"weighing.salted_gross": "g"}


@needs_sql
def test_a_sql_result_names_the_unit_of_a_bare_column_and_none_of_a_computed_one(served):
    # Defect: a column that SQL computes from grams (doubled, summed) kept the unit as if it were still grams.
    cid = weighed(served)
    relation = f'"ref:{cid}"'

    bare = statement(served, f"SELECT run, salted_gross, salted_gross AS mass, salted_gross * 2 AS twice, "
                             f"sum(salted_gross) OVER () AS total FROM {relation}")
    through_a_subquery = statement(served, f"WITH weights AS (SELECT salted_gross AS g FROM {relation}) "
                                           "SELECT g FROM weights")

    assert bare["units"] == {"salted_gross": "g", "mass": "g"}
    assert through_a_subquery["units"] == {"g": "g"}
    assert "units" not in statement(served, f"SELECT run, max(salted_gross) AS top FROM {relation}")


@needs_sql
@pytest.mark.parametrize("other", ["net", "slice", "trays"], ids=["kilograms", "millimetres", "a-plain-number"])
def test_a_union_names_no_unit_where_another_branch_reads_another_unit_or_none(served, other):
    # Defect: SQLite gives a UNION column one branch's declared type, so kilograms, millimetres or a bare count
    # from the other branch were labelled grams.
    grams = weighed(served)
    others = create_child(served, {"run": "k1", "net": {"value": 2, "unit": "kg"}, "slice": {"value": 3, "unit": "mm"},
                                   "trays": 4}, collection="Kilogram runs")["collection_id"]

    mixed = statement(served, f'SELECT salted_gross AS mass FROM "ref:{grams}" '
                              f'UNION ALL SELECT {other} FROM "ref:{others}"')

    assert len(mixed["rows"]) == 4
    assert "mass" not in mixed.get("units", {})


@needs_sql
@pytest.mark.parametrize("sql", [
    'SELECT salted_gross AS mass FROM {t} UNION ALL SELECT salted_gross * 1000 FROM {t}',
    'SELECT salted_gross AS mass FROM {t} UNION ALL SELECT count(*) FROM {t}',
    'SELECT salted_gross AS mass FROM {t} UNION ALL SELECT length(run) FROM {t}',
    'SELECT salted_gross AS mass FROM {t} UNION SELECT salted_gross * 1000 FROM {t} ORDER BY 1',
    'SELECT mass FROM (SELECT salted_gross AS mass FROM {t} UNION ALL SELECT salted_gross * 1000 FROM {t})',
    'WITH RECURSIVE m(mass) AS (SELECT salted_gross FROM {t} UNION ALL SELECT mass * 2 FROM m LIMIT 6) '
    'SELECT mass FROM m',
], ids=["arithmetic", "a-count", "a-function-of-text", "ordered", "in-a-subquery", "recursive"])
def test_a_union_names_no_unit_where_another_branch_computes_its_value(served, sql):
    # Defect: the other branch read only grams, or no number field, so its computed numbers were labelled grams.
    grams = weighed(served)

    mixed = statement(served, sql.format(t=f'"ref:{grams}"'))

    assert mixed["rows"] and "mass" not in mixed.get("units", {})


@needs_sql
def test_a_sql_describe_shows_the_unit_of_each_measured_column(served):
    # Defect: an agent writing SQL against a measured column could not see its unit before running.
    cid = weighed(served)

    described = served_call(served, "record_memory", action="query",
                            query={"version": 1, "describe": {"relation": f"ref:{cid}"}})

    assert {column["name"]: column.get("unit") for column in described["relation"]["columns"]} == {
        "item_key": None, "run": None, "kind": None, "salted_gross": "g"}


def test_describe_shows_a_fields_unit_and_not_the_legacy_units_list_beside_it(served):
    # Defect: an agent read two overlapping unit keys on one field and could not tell which one the writes follow.
    text = (SQLITE_MANIFEST.replace("    count: {type: integer}\n", "    count: {type: number, unit: gram, units: [g]}\n"
                                    "    reach: {type: number, units: [m]}\n"))

    fields = served_call(served, "record_memory", action="validate", manifest_path=SQLITE_PATH,
                         manifest_text=text)["normalized_contract"]["fields"]

    assert (fields["count"]["unit"], "units" in fields["count"]) == ("gram", False)
    assert (fields["reach"]["units"], "unit" in fields["reach"]) == (["m"], False)


def test_a_field_declared_with_a_units_symbol_takes_converted_values(served):
    # Defect: `unit: mm` was refused as not a key, and the agent then dropped units from every field it declared.
    text = SQLITE_MANIFEST.replace("    count: {type: integer}\n", "    count: {type: number, unit: g}\n")
    served_call(served, "record_memory", action="create", manifest_path=SQLITE_PATH, manifest_text=text, why=WHY)

    receipt = served_call(served, "record_memory", action="append", collection=READINGS, why=WHY,
                          item={"title": "one", "count": {"value": 1.2, "unit": "kg"}})

    assert receipt["conversions"] == ["count: stored 1200 g from 1.2 kg"]


def test_a_unit_written_by_a_name_that_is_not_its_symbol_is_refused_with_the_key(served):
    text = SQLITE_MANIFEST.replace("    count: {type: integer}\n", "    count: {type: number, unit: grams}\n")

    error = refusal(served, action="validate", manifest_path=SQLITE_PATH, manifest_text=text)

    assert error["code"] == "UNKNOWN_MEASUREMENT_UNIT" and "'gram'" in error["message"]


@needs_sql
def test_a_unit_the_vocabulary_no_longer_holds_is_reported_as_unresolved_never_as_a_symbol(served, monkeypatch):
    # Defect: a declared unit key shown where a symbol belongs, so the reader takes an unknown unit for a known one.
    cid = weighed(served)
    shipped = measurement_units.units
    # The vocabulary comes from the shipped pack and the vault store, so dropping gram stands for a removed overlay unit.
    monkeypatch.setattr(measurement_units, "units",
                        lambda root: {key: unit for key, unit in shipped(root).items() if key != "gram"})

    flat = asked(served, cid)
    typed = asked(served, cid, query={"version": 1, "select": ["run", "salted_gross"]})
    described = served_call(served, "record_memory", action="query",
                            query={"version": 1, "describe": {"relation": f"ref:{cid}"}})

    assert [(reply.get("units"), reply["unresolved_units"]) for reply in (flat, typed)] == [
        (None, {"salted_gross": "gram"})] * 2
    assert [column.get("unresolved_unit") for column in described["relation"]["columns"]
            if column["name"] == "salted_gross"] == ["gram"]


def once_published(root, **arguments) -> dict:
    """A Records call on a collection a served create just made, which refuses as busy until its publication ends."""
    for _ in range(200):
        try:
            return served_call(root, "record_memory", **arguments)
        except OpError as busy:
            if busy.as_public_dict().get("code") != "COLLECTION_STORE_BUSY":
                raise
            time.sleep(0.1)
    return served_call(root, "record_memory", **arguments)


def readings(root, count: str, *values) -> None:
    """Readings whose `count` field is declared as `count`, holding one row per value."""
    text = SQLITE_MANIFEST.replace("    count: {type: integer}\n", f"    count: {count}\n")
    served_call(root, "record_memory", action="create", manifest_path=SQLITE_PATH, manifest_text=text, why=WHY)
    for index, value in enumerate(values):
        for _ in range(200):
            try:
                served_call(root, "record_memory", action="append", collection=READINGS, why=WHY,
                            item={"title": f"r{index}", "count": value})
                break
            except OpError as busy:
                if busy.as_public_dict().get("code") != "COLLECTION_STORE_BUSY":
                    raise
                time.sleep(0.1)


def revise_count(root, count: str | None) -> dict:
    """Revise Readings so its `count` field is declared as `count`, or has none, every other byte as created."""
    text = SQLITE_MANIFEST.replace("    count: {type: integer}\n", "" if count is None else f"    count: {count}\n")
    guards = inspected(root, READINGS)["lifecycle_guards"]
    return served_call(root, "record_memory", action="revise", collection=READINGS, manifest_text=text, why=WHY,
                       **guards)


def count_unit(root) -> str | None:
    return asked(root, READINGS).get("units", {}).get("count")


@pytest.mark.parametrize("count", ["{type: number, unit: kilogram}", "{type: number}",
                                   "{type: number, units: [kg]}"], ids=["change", "remove", "remove-to-a-list"])
def test_a_populated_fields_unit_is_never_changed_or_removed(served, count):
    # Defect: removing `unit` was never checked, so a field of grams could lose its unit and then take kilograms.
    readings(served, "{type: number, unit: g}", 5)

    with pytest.raises(OpError) as refused:
        revise_count(served, count)

    error = refused.value.as_public_dict()
    assert error["code"] == "UNIT_CHANGE_REFUSED" and "add a new field" in error["message"]
    assert count_unit(served) == "g"


def test_a_unit_removed_and_then_added_back_in_two_revises_never_reaches_the_stored_values(served):
    # The critic's two-step: grams to no unit with a units list naming kg, then kilogram. 5 g must never read as 5 kg.
    readings(served, "{type: number, unit: g}", 5)
    refused = []
    for count in ("{type: number, units: [kg]}", "{type: number, unit: kilogram}"):
        try:
            revise_count(served, count)
        except OpError as error:
            refused.append(error.as_public_dict()["code"])

    assert refused == ["UNIT_CHANGE_REFUSED", "UNIT_CHANGE_REFUSED"]
    assert count_unit(served) == "g" and [row["count"] for row in rows(served, READINGS)] == [5]


@pytest.mark.parametrize("gone", ["retract", "clear", "retract-and-remove-the-field"])
def test_a_unit_stays_fixed_while_only_history_holds_a_value(served, gone):
    # Defect: 5 g retracted, overwritten with nothing, or left behind by a removed field, left no current value, so
    # the field took kilograms and history read the earlier 5 as 5 kg.
    readings(served, "{type: number, unit: g}", 5)
    [row] = served_call(served, "record_memory", action="query", collection=READINGS)["rows"]
    if gone == "clear":
        served_call(served, "record_memory", action="update", collection=READINGS, item_id=row["id"], why=WHY,
                    changes={"count": None})
    else:
        served_call(served, "record_memory", action="retract", collection=READINGS, item_id=row["id"], why=WHY)
    if gone == "retract-and-remove-the-field":
        revise_count(served, None)

    with pytest.raises(OpError) as refused:
        revise_count(served, "{type: number, unit: kilogram}")

    error = refused.value.as_public_dict()
    assert error["code"] == "UNIT_CHANGE_REFUSED"
    # No current row holds a value here, so a refusal that says the field stores values sends the agent to look.
    assert "stores values" not in error["message"] and "history" in error["message"]


@pytest.mark.parametrize("count", ["{type: number}", "{type: number, units: [g]}"], ids=["bare", "units-list"])
def test_a_unit_is_added_to_a_field_only_while_it_holds_no_value(served, count):
    # A units list is free text that any revise rewrites, so it never vouches for the unit of stored values.
    readings(served, count)
    revise_count(served, "{type: number, unit: gram}")
    assert served_call(served, "record_memory", action="append", collection=READINGS, why=WHY,
                       item={"title": "r0", "count": {"value": 0.002, "unit": "kg"}})["conversions"] == [
        "count: stored 2 g from 0.002 kg"]

    with pytest.raises(OpError) as refused:
        revise_count(served, "{type: number, unit: kilogram}")
    assert refused.value.as_public_dict()["code"] == "UNIT_CHANGE_REFUSED"


def test_a_unit_is_not_added_to_a_field_that_holds_values_even_when_its_units_list_names_it(served):
    readings(served, "{type: number, units: [g]}", 5)

    with pytest.raises(OpError) as refused:
        revise_count(served, "{type: number, unit: gram}")

    assert refused.value.as_public_dict()["code"] == "UNIT_CHANGE_REFUSED"
    assert count_unit(served) is None


def test_a_unit_field_that_new_fields_adds_reads_its_history_once_and_decodes_none_of_it(served, monkeypatch):
    # Scale defect: the unit check decoded every current row and every version of the collection, once in the validate
    # pass that reads the silent add's guards and again in its revise, so a long history slowed every measured add.
    cid = create_child(served, {"run": "r1", "note": "first"})["collection_id"]
    for note in ("second", "third"):
        [row] = once_published(served, action="query", collection=cid)["rows"]
        once_published(served, action="update", collection=cid, item_id=row["id"], why=WHY, changes={"note": note})
    questions = []
    real_ever_held, real_decode = unit_declarations.ever_held, typed_storage.decode_row

    def ever_held(conn, collection_id, *args, **options):
        held = real_ever_held(conn, collection_id, *args, **options)

        def question(field):
            statements, decoded = [], []
            conn.set_trace_callback(statements.append)
            try:
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(typed_storage, "decode_row",
                                  lambda *a, **k: decoded.append(field) or real_decode(*a, **k))
                    return held(field)
            finally:
                conn.set_trace_callback(None)
                questions.append({"field": field, "statements": len(statements), "decoded": len(decoded)})
        return question

    monkeypatch.setattr(unit_declarations, "ever_held", ever_held)
    receipt = once_published(served, action="append", collection=cid, why=WHY, new_fields=["mass"],
                             item={"run": "r2", "mass": {"value": 5, "unit": "g"}})

    assert receipt["outcome"] == "committed" and asked(served, cid)["units"] == {"mass": "g"}
    assert [(question["field"], question["decoded"]) for question in questions] == [("mass", 0), ("mass", 0)]
    # The revise reuses the answer its validate pass read, since no write came between them.
    assert questions[0]["statements"] > 0 and questions[1]["statements"] == 0


def test_a_first_row_keeps_its_money_in_its_own_currency():
    """A price in a new collection was the refusal that a new store met most often."""
    field = automatic_collection._field_type({"value": 12.5, "unit": "EUR"})

    assert field == {"type": "number", "unit": "euro"}
    assert measurement_units.resolve(None, "Pound Sterling").symbol == "GBP"
    # A weight and a cup keep their names beside the codes KGS and CUP.
    assert measurement_units.resolve(None, "kgs").key == "kilogram"
    with pytest.raises(measurement_units.UnitError):
        measurement_units.resolve(None, "cup")


def test_an_age_in_years_keeps_its_unit_and_converts_only_to_months():
    year, month, week, day = (measurement_units.resolve(None, name) for name in ("years", "months", "weeks", "days"))

    assert measurement_units.convert(9, year, month).stored == 108
    assert measurement_units.convert(2, week, day).stored == 14
    with pytest.raises(measurement_units.UnitError):
        measurement_units.convert(1, month, day)


@pytest.mark.parametrize(("written", "first"), [("GPB", "GBP"), ("usd", "USD"), ("KG", "kg"), ("calorie", "kcal")])
def test_an_unknown_unit_names_the_unit_that_was_meant(written, first):
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, written)
    assert first in refused.value.candidates


def test_an_ordinary_word_suggests_no_currency_code():
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, "cars")
    assert not [symbol for symbol in refused.value.candidates if len(symbol) == 3 and symbol.isupper()]


def test_no_amount_converts_between_two_currencies():
    currencies = [unit for unit in measurement_units.units(None).values() if unit.quantity.startswith("currency-")]
    euro, dollar = (measurement_units.resolve(None, code) for code in ("EUR", "USD"))

    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.convert(10, dollar, euro)

    assert refused.value.code == "UNIT_QUANTITY_MISMATCH"
    assert len({unit.quantity for unit in currencies}) == len(currencies)
    assert all(unit.quantity == f"currency-{unit.symbol.lower()}" for unit in currencies)


def test_the_refusal_of_an_unknown_unit_names_the_row_that_lands():
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, "glass")

    assert "send the number alone in a field whose name says what it counts" in refused.value.reason


@pytest.mark.parametrize(("text", "says"), [
    ("€/month", "send the unit EUR"), ("EUR/month", "send the unit EUR"), ("€ per month", "send the unit EUR"),
    ("euros/month", "send the unit EUR"), ("EUR per month", "send the unit EUR"), ("km per day", "send the number alone"),
    ("12€", "send the unit EUR"), ("km/day", "send the number alone"),
    ("CUP/month", "send the number alone"), ("metres²", "not a known unit"), ("½ hour", "not a known unit"),
    ("$/year", "three-letter code"), ("$", "three-letter code"), ("£/week", "three-letter code"), ("%month", "not a known unit"),
])
def test_a_rate_or_a_bare_sign_is_never_read_as_the_word_that_is_left(text, says):
    # Defect: folding dropped the sign, so a price of 12.99 for each month was stored as 12.99 months.
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, text)

    assert says in refused.value.reason and "month (mo)" not in refused.value.reason


def test_a_sign_names_its_currency_beside_a_vault_unit_of_the_same_quantity(tmp_path):
    overlay(tmp_path, {"euro-cent": vault_unit("ct", quantity="currency-eur", factor="1/100")})

    with pytest.raises(measurement_units.UnitError, match="send the unit EUR alone"):
        measurement_units.resolve(tmp_path, "€/month")


@pytest.mark.parametrize("written", ["dollars/month", "dollars per month"])
def test_an_unknown_unit_for_each_of_something_says_how_to_add_it_and_how_to_write_money(written):
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, written)

    assert refused.value.code == "UNIT_UNKNOWN"
    assert "three-letter code" in refused.value.reason and "price_per_month" in refused.value.reason
    assert "measurement-units.yaml" in refused.value.reason


def test_a_unit_whose_symbol_or_label_has_a_sign_overlaps_no_word_in_it(tmp_path):
    # Defect: the names of a new unit still folded without their sign, so `€/month` was refused as the month.
    fee = {**vault_unit("$/month", quantity="fee"), "label": "€/month"}
    overlay(tmp_path, {"monthly-fee": fee})

    assert not registry.load(measurement_units.SPEC, tmp_path).findings
    assert {measurement_units.resolve(tmp_path, text).key for text in ("$/month", "€/month")} == {"monthly-fee"}
    assert measurement_units.resolve(tmp_path, "month").shipped


def test_a_vault_row_under_a_shipped_key_is_not_called_shipped(tmp_path):
    overlay(tmp_path, {"week": vault_unit("wk", quantity="time", factor="144000")})
    document = {"entries": {"week": {}}}

    with pytest.raises(registry.RegistryError, match="this vault's own row week .* remove week"):
        measurement_units.SPEC.adapter.put(document, "week", registry.load(measurement_units.SPEC, tmp_path).entries["week"],
                                           existing=True)


def test_a_deprecated_row_under_a_shipped_key_is_reported(tmp_path):
    # Defect: a vault that had once added and removed `year` lost the shipped year without a word.
    overlay(tmp_path, {"year": {**vault_unit("a", quantity="time"), "status": "deprecated"}})

    [finding] = registry.load(measurement_units.SPEC, tmp_path).findings
    assert (finding["path"], finding["severity"]) == ("entries.year", "warning") and "remove year" in finding["detail"]


def test_a_vault_unit_answers_to_a_name_with_a_sign(tmp_path):
    overlay(tmp_path, {"request-rate": {**vault_unit("rps", quantity="rate"), "aliases": ["requests/s"]}})

    assert measurement_units.resolve(tmp_path, "Requests/s").key == "request-rate"


def test_two_signed_symbols_with_distinct_case_each_resolve_to_their_own_unit(tmp_path):
    overlay(tmp_path, {
        "first-rate": vault_unit("MB/s", aliases=["mb/s"]),
        "second-rate": vault_unit("Mb/s"),
    })

    assert registry.load(measurement_units.SPEC, tmp_path).findings == ()
    assert measurement_units.resolve(tmp_path, "MB/s").key == "first-rate"
    assert measurement_units.resolve(tmp_path, "Mb/s").key == "second-rate"


def test_a_case_variant_of_a_symbol_never_reaches_another_unit():
    # Defect: the alias mL folded, so ML, a megalitre, was stored as millilitres, a billion times off.
    assert [measurement_units.resolve(None, text).key for text in ("ml", "mL", "l", "L")] == [
        "millilitre", "millilitre", "litre", "litre"]
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, "ML")

    assert refused.value.code == "UNIT_UNKNOWN"


@pytest.mark.parametrize("named", ["Calorie", "calorie"])
def test_a_calorie_is_never_taken_for_a_kilocalorie(named):
    # Defect: Calorie folded onto kilocalorie, and a calorie is a thousandth of a kilocalorie.
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, named)

    assert refused.value.code == "UNIT_UNKNOWN"
    assert {measurement_units.resolve(None, text).key for text in ("kcal", "kilocalorie")} == {"kilocalorie"}


@pytest.mark.parametrize(("named", "key"), [("cup", "us-cup"), ("tbsp", "us-tablespoon"), ("tsp", "us-teaspoon"),
                                            ("gallons", "us-gallon"), ("fl oz", "us-fluid-ounce")])
def test_a_measure_that_differs_by_country_is_refused_bare_with_the_us_measure_it_could_mean(named, key):
    # Defect: a bare cup or gallon was stored as a US one, and a UK or Australian measure differs by up to a third.
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, named)

    assert refused.value.code == "UNIT_UNKNOWN" and key in refused.value.reason
    assert measurement_units.resolve(None, measurement_units.units(None)[key].symbol).key == key


def overlay(root, entries) -> None:
    path = measurement_units.registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"schema_version": 1, "entries": entries}, allow_unicode=True), encoding="utf-8")
    registry.invalidate(root)


STONE = {"label": "Stone", "attributes": {"symbol": "st", "quantity": "mass", "factor": "635029318/100000000",
                                          "offset": "0"}}


def test_a_vault_adds_a_unit_that_converts_like_a_shipped_one(tmp_path):
    overlay(tmp_path, {"stone": STONE, "megalitre": {"label": "Megalitre", "attributes": {
        "symbol": "ML", "quantity": "volume", "factor": "1000000", "offset": "0"}}})

    assert registry.load(measurement_units.SPEC, tmp_path).findings == ()
    stone = measurement_units.convert(2, measurement_units.resolve(tmp_path, "st"),
                                      measurement_units.resolve(tmp_path, "kg"))
    assert stone.stored == 12.7
    assert [measurement_units.resolve(tmp_path, text).key for text in ("ML", "mL")] == ["megalitre", "millilitre"]


def vault_unit(symbol, label=None, *, quantity="count", factor="1", **fields) -> dict:
    return {**({"label": label} if label else {}), **fields,
            "attributes": {"symbol": symbol, "quantity": quantity, "factor": factor, "offset": "0"}}


@pytest.mark.parametrize(("entry", "text", "taken"), [
    ({"attributes": {**STONE["attributes"], "symbol": "g"}}, "g", "gram"),
    ({"attributes": {**STONE["attributes"], "spellings": ["mL"]}}, "mL", "millilitre"),
    ({"aliases": ["KG"], "attributes": STONE["attributes"]}, "kg", "kilogram"),
    ({"aliases": ["pound"], "attributes": STONE["attributes"]}, "pound", "pound"),
], ids=["symbol", "spelling", "alias-folds-onto-a-symbol", "alias"])
def test_a_vault_unit_that_overlaps_a_shipped_one_keeps_its_text_and_is_a_warning(tmp_path, entry, text, taken):
    # A pack that grows must never put a saved overlay out of force; the vault's own meaning of a text stays.
    overlay(tmp_path, {"stone": {"label": "Stone", **entry}, "sachet": vault_unit("sachet")})

    (finding,) = registry.load(measurement_units.SPEC, tmp_path).findings
    held = measurement_units.units(tmp_path)

    assert (finding["code"], finding["path"], finding["severity"]) == ("core_shadowed", "entries.stone", "warning")
    assert taken in finding["detail"]
    assert {"stone", "sachet", taken} <= set(held)
    assert measurement_units.resolve(tmp_path, text).key == "stone"


@pytest.mark.parametrize(("entries", "refused_key"), [
    ({"stone": {**STONE, "aliases": ["ST"]}}, "stone"),
    ({"ream": vault_unit("rm"), "room": vault_unit("rm")}, "room"),
    ({"ream": vault_unit("rm"), "room": vault_unit("roo", aliases=["RM"])}, "room"),
    ({"ream": vault_unit("rm", factor="0")}, "ream"),
], ids=["alias-folds-onto-its-own-symbol", "one-symbol-twice", "alias-folds-onto-a-vault-symbol", "no-factor"])
def test_a_refused_overlay_row_leaves_every_other_unit_in_force(tmp_path, entries, refused_key):
    overlay(tmp_path, {**entries, "sachet": vault_unit("sachet")})

    (finding,) = registry.load(measurement_units.SPEC, tmp_path).findings
    held = measurement_units.units(tmp_path)

    assert (finding["path"], finding["severity"]) == (f"entries.{refused_key}", "error")
    assert {*entries, "sachet"} - set(held) == {refused_key}
    assert measurement_units.resolve(tmp_path, "g").shipped


def test_a_name_that_two_vault_units_answer_to_is_refused_with_both(tmp_path):
    # Neither is picked: a name that says two units would store a value in one that the writer may not have meant.
    overlay(tmp_path, {"grain": vault_unit("gr", "Small weight"), "carat": vault_unit("ct", "Small weight")})

    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(tmp_path, "small weight")

    assert (refused.value.code, refused.value.candidates) == ("UNIT_AMBIGUOUS", ("ct", "gr"))


#: Shipped symbols that are also a name of another shipped unit, or a word of one: the text says neither.
AMBIGUOUS_SYMBOLS = {"KGS": ("kilogram", "som"), "CUP": ("cuban-peso", "us-cup")}


def test_every_shipped_symbol_and_name_reaches_its_own_unit():
    shipped = measurement_units.units(None)
    reached = {}
    for unit in shipped.values():
        for text in (*unit.exact, unit.key, unit.label, *unit.aliases):
            try:
                reached[unit.key, text] = measurement_units.resolve(None, text).key
            except measurement_units.UnitError as error:
                reached[unit.key, text] = error.candidates

    assert len(shipped) > 100
    assert {named: got for named, got in reached.items() if got != named[0]} == {
        ("som", "KGS"): AMBIGUOUS_SYMBOLS["KGS"], ("cuban-peso", "CUP"): AMBIGUOUS_SYMBOLS["CUP"]}


@pytest.mark.parametrize("named", AMBIGUOUS_SYMBOLS)
def test_a_symbol_that_is_also_another_units_name_is_refused_with_the_names_to_write(named):
    # Defect: 80 KGS was stored as eighty Kyrgyz som, and a CUP as a Cuban peso.
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, named)

    assert (refused.value.code, refused.value.candidates) == ("UNIT_AMBIGUOUS", AMBIGUOUS_SYMBOLS[named])
    assert "write the unit's name" in refused.value.reason
    assert [measurement_units.resolve(None, key).key for key in refused.value.candidates] == [*AMBIGUOUS_SYMBOLS[named]]


@pytest.mark.parametrize(("named", "key"), [("kgs", "kilogram"), ("Kgs", "kilogram"), ("KGs", "kilogram"),
                                            ("Mg", "megagram"), ("mg", "milligram"), ("€", "euro"), ("EUR", "euro")])
def test_a_text_that_one_unit_answers_to_is_taken(tmp_path, named, key):
    overlay(tmp_path, {"megagram": vault_unit("Mg", "Megagram", quantity="mass", factor="1000")})

    assert measurement_units.resolve(tmp_path, named).key == key


@pytest.mark.parametrize(("named", "keys"), AMBIGUOUS_SYMBOLS.items())
def test_a_field_that_declares_one_of_the_two_units_settles_an_ambiguous_symbol(named, keys):
    # Defect: `KGS` in a field in kilograms was refused, though the field had already said which of the two it holds.
    fields = {key: SimpleNamespace(type="number", unit=key) for key in keys}
    values = {key: {"value": 80, "unit": named} for key in keys}

    assert measurement_units.convert_values(None, fields, values) == ({key: 80 for key in keys}, ())

    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.convert_values(None, {"other": SimpleNamespace(type="number", unit="day")},
                                         {"other": {"value": 80, "unit": named}})
    assert (refused.value.code, refused.value.candidates) == ("UNIT_AMBIGUOUS", keys)


def test_an_ambiguous_symbol_lands_in_the_unit_of_a_stored_field_and_is_refused_where_none_is_declared(file_vault):
    def append(collection, unit, **more):
        return commands.op_record_memory(file_vault, "append", collection=collection, why=WHY,
                                         item={"title": unit, "amount": {"value": 80, "unit": unit}}, **more)

    for collection, unit in (("Weights", "kg"), ("Prices", "som")):
        append(collection, unit, new_collection={"natural_key": ["title"]})
        append(collection, "KGS")
        answer = commands.op_record_memory(file_vault, "query", collection=collection)
        assert {row["title"]: row["amount"] for row in answer["rows"]} == {unit: 80, "KGS": 80}

    with pytest.raises(OpError, match="UNIT_AMBIGUOUS"):
        append("Loads", "KGS", new_collection={"natural_key": ["title"]})


def test_a_suggested_unit_is_named_without_a_symbol_that_would_be_refused():
    # Defect: `cup` suggested `cuban-peso (CUP)`, and the retry with `CUP` was refused as ambiguous.
    with pytest.raises(measurement_units.UnitError) as refused:
        measurement_units.resolve(None, "cup")

    assert "cuban-peso, us-cup (US cup);" in refused.value.reason
    assert {measurement_units.resolve(None, named).key for named in refused.value.candidates} == {"cuban-peso", "us-cup"}


def test_an_ambiguous_symbol_in_a_manifest_is_refused_with_the_units_it_could_mean(served):
    error = refusal(served, action="create", manifest_path=SQLITE_PATH, why=WHY,
                    manifest_text=SQLITE_MANIFEST.replace("{type: integer}", "{type: number, unit: KGS}", 1))

    assert error["code"] == "UNKNOWN_MEASUREMENT_UNIT" and "kilogram or som" in error["message"]


def test_a_field_in_a_deprecated_vault_unit_is_never_reread_as_a_shipped_symbol(tmp_path):
    # `wk` was the vault's own key before the pack gave the symbol to `week`: a revise must keep the stored unit.
    overlay(tmp_path, {"wk": vault_unit("work week", quantity="time", factor="144000", status="deprecated")})
    manifest = manifest_text().replace("    count: {type: integer}\n", "    spent: {type: number, unit: wk}\n")

    assert unit_declarations.with_unit_keys(tmp_path, manifest) == manifest


def test_a_vault_that_named_its_units_before_the_pack_did_reads_writes_and_repairs_them(file_vault):
    """Defect: one entry on a symbol that a newer pack ships put every unit of the vault out of force."""
    # As an older pack accepted it: nothing shipped had these symbols or the keys `euro` and `week`.
    overlay(file_vault, {"eur": vault_unit("EUR", quantity="money"), "euro": vault_unit("eu", quantity="money"),
                         "cup": vault_unit("cup", quantity="volume", factor="250"),
                         "week": vault_unit("wk", quantity="time", factor="144000"), "sachet": vault_unit("sachet")})

    def record(action, **arguments):
        return commands.op_record_memory(file_vault, action, **arguments)

    def schema(operation, **arguments):
        return commands.op_schema_memory(file_vault, operation, subject="measurement-units", **arguments)

    def save(proposal):
        return schema("save", proposal=proposal, why=WHY, expected_hash=schema("inspect")["content_hash"])

    def add(title, paid, **more):
        return record("append", collection="Supplies", why=WHY, new_fields=list(more) or None,
                      item={"title": title, "paid": {"value": paid, "unit": "EUR"}, "packs": 2, **more})

    def read():
        answer = record("query", collection="Supplies")
        return answer["units"], answer.get("unresolved_units"), {row["title"]: row["paid"] for row in answer["rows"]}

    manifest = manifest_text().replace("title: Work", "title: Supplies").replace(
        "    count: {type: integer}\n", "    paid: {type: number, unit: eur}\n    packs: {type: number, unit: sachet}\n")
    record("create", manifest_path=manifest_path().replace("Work", "Supplies"), manifest_text=manifest, why=WHY)
    add("tea", 4)

    shown = {"paid": "EUR", "packs": "sachet"}
    assert read() == (shown, None, {"tea": 4})
    findings = {(finding["path"], finding["code"], finding["severity"]) for finding in schema("inspect")["findings"]}
    assert findings == {("entries.eur", "core_shadowed", "warning"), ("entries.cup", "core_shadowed", "warning"),
                        ("entries.euro", "core_shadowed", "warning"), ("entries.week", "core_shadowed", "warning")}
    # A vault's working week of 40 hours keeps its meaning under the key that the pack ships too.
    assert measurement_units.convert(1, measurement_units.resolve(file_vault, "week"),
                                     measurement_units.resolve(file_vault, "hour")).stored == 40

    # A unit that would add an overlap is refused; one beside the overlap, and a change of it, are saved.
    refused = save({"upsert": {"dram": vault_unit("AMD")}})
    assert refused["saved"] is None and [found["path"] for found in refused["findings"]] == ["entries.dram"]
    assert save({"upsert": {"crate": vault_unit("crate"), "cup": {"label": "Metric cup"}}})["saved"]
    assert measurement_units.units(file_vault)["cup"].label == "Metric cup"
    assert "crate" in measurement_units.units(file_vault)

    # The owner takes the rows out: the shipped units apply under their keys, and EUR names the shipped euro.
    repaired = save({"remove": ["euro", "eur", "cup", "week"]})
    assert "the shipped euro applies now" in str(repaired)
    assert schema("inspect")["findings"] == []
    assert measurement_units.resolve(file_vault, "EUR").key == "euro"
    add("rice", 6, shop="corner")
    assert read() == (shown, None, {"tea": 4, "rice": 6})


@pytest.mark.parametrize("attribute", ["symbol", "quantity", "factor", "offset"])
def test_a_units_meaning_never_changes_once_it_exists(tmp_path, attribute):
    # Stored values were converted with these attributes, so a change would silently change what each one means.
    overlay(tmp_path, {"stone": STONE})
    snapshot = registry.load(measurement_units.SPEC, tmp_path)
    changed = {**STONE, "attributes": {**STONE["attributes"], attribute: {"symbol": "stn", "quantity": "weight",
                                                                          "factor": "6", "offset": "1"}[attribute]}}

    with pytest.raises(registry.RegistryError, match="IMMUTABLE_REGISTRY_MEANING"):
        registry.apply_delta(measurement_units.SPEC, snapshot, {"upsert": {"stone": changed}})
    with pytest.raises(registry.RegistryError, match="IMMUTABLE_REGISTRY_MEANING: gram"):
        registry.apply_delta(measurement_units.SPEC, snapshot, {"upsert": {"gram": changed}})


def test_an_integer_field_refuses_a_conversion_that_leaves_a_fraction(served):
    readings(served, "{type: integer, unit: gram}")

    error = refusal(served, action="append", collection=READINGS, why=WHY,
                    item={"title": "r1", "count": {"value": "1.2345", "unit": "kg"}})

    assert error["code"] == "UNIT_FRACTION" and "1234.5" in error["message"]
    assert rows(served, READINGS) == []


def test_an_unknown_unit_on_an_append_or_update_names_the_fields_unit_and_how_to_add_one(served):
    # Defect: only the silent create said how to add a unit; an append or update named the symbol g alone, and stopped.
    readings(served, "{type: number, unit: gram}")
    appended = served_call(served, "record_memory", action="append", collection=READINGS, why=WHY,
                           item={"title": "r1", "count": 5})
    measured = {"value": 3, "unit": "smidgen"}

    errors = [refusal(served, action="append", collection=READINGS, why=WHY, item={"title": "r2", "count": measured}),
              refusal(served, action="update", collection=READINGS, item_key="r1", why=WHY, changes={"count": measured},
                      expected_container_hash=appended["after_container_hash"],
                      expected_item_version=appended["after_item_hash"])]

    for error in errors:
        assert error["code"] == "UNIT_UNKNOWN"
        assert "gram (g)" in error["message"] and "_Schema/measurement-units.yaml" in error["message"]


def test_a_unit_on_a_field_without_one_points_to_a_new_field(served):
    # Defect: the refusal advised a revise adding `unit`, which a field that holds values refuses: a dead end.
    readings(served, "{type: number}", 5)

    error = refusal(served, action="append", collection=READINGS, why=WHY,
                    item={"title": "r9", "count": {"value": 3, "unit": "g"}})

    assert error["code"] == "UNIT_NOT_DECLARED" and "new field" in error["message"]


@pytest.mark.parametrize("mapped", [False, True])
def test_a_reference_to_an_existing_collection_the_caller_cannot_read_is_refused_like_a_missing_one(
        served, tmp_path, monkeypatch, mapped):
    # The refusal must not tell a writer that a collection it cannot read exists.
    write_scope(served, paths="Records/Work/**")
    write_rule(served, ceiling=0)
    author = _record_writer(SimpleNamespace(root=served), tmp_path, monkeypatch)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    errors = []
    for target in ("Work", "No such collection"):
        named = {"collection": target, "key": {"title": "batch", "day": "run"}} if mapped else target
        with request_scope(author), pytest.raises(OpError) as refused:
            writer_lease.invoke_command(command, served, action="append", collection=CHILD, why=WHY,
                                        item={"run": "r1", "batch": "Canonical"},
                                        new_collection={"natural_key": ["run"], "references": {"batch": named}})
        public = refused.value.as_public_dict()
        errors.append({name: value for name, value in public.items() if name not in ("details", "request_id")}
                      | {"details": {name: value for name, value in (refused.value.details or {}).items()
                                     if name not in ("received", "request_id")}})

    withheld, missing = errors
    assert withheld["code"] == "INVALID_REFERENCE_TARGET"
    assert withheld == {**missing, "message": missing["message"].replace("No such collection", "Work")}
    assert CID not in str(withheld)


BATCHES, READINGS_OF = "Batches", "Batch readings"
#: One reading of batch A of the pears; its parent's natural key takes both fields.
READING = {"fruit": "pear", "batch": "A", "hour": 1, "peak": {"value": 56, "unit": "°C"}}
MAPPED = {"batch": {"collection": BATCHES, "key": {"fruit": "fruit", "batch": "batch"}}}


def add_reading(root, references, item=READING):
    return served_call(root, "record_memory", action="append", collection=READINGS_OF, item=item, why=WHY,
                       new_collection={"natural_key": ["fruit", "batch", "hour"], "references": references})


def id_of(root, title) -> str:
    [found] = [entry["collection_id"] for entry in served_call(root, "record_memory", action="inspect")["collections"]
               if entry["title"] == title]
    return found


def refused_reading(root, references, item=READING) -> dict:
    return refusal(root, action="append", collection=READINGS_OF, item=item, why=WHY,
                   new_collection={"natural_key": ["fruit", "batch", "hour"], "references": references})


def titles(root) -> set[str]:
    return {entry["title"] for entry in served_call(root, "record_memory", action="inspect")["collections"]}


@pytest.fixture
def batches(served):
    """A parent whose natural key has two fields, so that naming it alone does not say which row a child means."""
    for batch, out in (("A", 600), ("B", 250)):
        item = {"fruit": "pear", "batch": batch, "dried": out}
        after_setup(lambda item=item: served_call(
            served, "record_memory", action="append", collection=BATCHES, why=WHY, item=item,
            new_collection={"natural_key": ["fruit", "batch"]}))
    return served


def test_a_child_links_by_every_part_of_its_parents_key_in_the_call_that_creates_it(batches):
    receipt = add_reading(batches, MAPPED)

    links = inspected(batches, receipt["collection_id"])["references"]
    assert [link["reference"] for link in links] == ["batch"]
    [row] = served_call(batches, "record_memory", action="query", collection=READINGS_OF,
                        query={"version": 1, "select": ["hour", "batch.dried"]})["rows"]
    assert row["batch.dried"] == 600


def test_a_bare_title_for_a_parent_with_two_key_fields_is_refused_with_a_key_to_check(batches):
    refused = refused_reading(batches, {"batch": BATCHES})

    assert refused["code"] == "UNSUPPORTED_REFERENCE_TARGET" and READINGS_OF not in titles(batches)
    assert json.dumps(MAPPED["batch"]["key"]) in refused["message"]
    assert f'{{"collection": "{id_of(batches, BATCHES)}", "key"' in refused["message"]
    assert "in the same place where you sent the one for 'batch'" in refused["message"]
    # Equal names are a guess, so the reply never offers the mapping as a finished call.
    assert "check that your field holds the same thing" in refused["message"]
    assert not {"send_instead", "retry", "retry_with"} & set(refused)


@pytest.mark.parametrize(("sent", "proposed"), [
    ({"batch": "hour"}, '"key": {"fruit": "fruit", "batch": "batch"}'),
    ({"fruit": "batch"}, '"key": {"fruit": "batch", "batch": "<your field for batch, type string>"}'),
    ({"batch": "note"}, '"key": {"fruit": "fruit", "batch": "batch"}'),
])
def test_a_sent_source_that_cannot_stay_is_not_proposed_again(batches, sent, proposed):
    """Defect: the proposal kept a source of a wrong type, and gave one field to two places."""
    refused = refused_reading(batches, {"batch": {"collection": BATCHES, "key": sent}}, READING | {"note": "x"})

    assert proposed in refused["message"]


@pytest.mark.parametrize(("shape", "proposes"), [("string", True), ("array, items: {type: string}", False)])
def test_a_new_manifest_whose_link_create_refuses_is_refused_by_validate_too(batches, shape, proposes):
    """Defect: validate ran outside the store for a new collection and accepted a link that create then refused."""
    text = SQLITE_MANIFEST.replace("    count: {type: integer}\n", "    count: {type: integer}\n    fruit: {type: string}\n"
                                   f"    batch: {{type: {shape}, references: {{collection: {id_of(batches, BATCHES)}}}}}\n")
    sent = {"manifest_path": SQLITE_PATH, "manifest_text": text}

    for refused in (refusal(batches, action="validate", **sent), refusal(batches, action="create", why=WHY, **sent)):
        assert refused["code"] == "UNSUPPORTED_REFERENCE_TARGET"
        assert ('"key": {"fruit": "fruit", "batch": "batch"}' in refused["message"]) is proposes


def test_a_key_field_of_the_same_name_and_another_type_is_not_proposed(batches):
    refused = refused_reading(batches, {"batch": BATCHES}, READING | {"fruit": 7})

    assert '"fruit": "<your field for fruit, type string>", "batch": "batch"' in refused["message"]


def test_a_parent_whose_key_holds_a_number_is_refused_as_no_target_at_all(served):
    served_call(served, "record_memory", action="append", collection=BATCHES, why=WHY,
                item={"fruit": "pear", "batch": 1, "dried": 600}, new_collection={"natural_key": ["fruit", "batch"]})

    refused = refused_reading(served, {"fruit": BATCHES})

    assert "must be a string, date or datetime" in refused["message"] and "change the reference" not in refused["message"]
    assert "its key is fruit, batch, and 'batch' is number" in refused["message"]


def test_a_child_key_that_leaves_out_a_mapped_field_is_named_in_the_refusal(batches):
    call = {"action": "append", "collection": READINGS_OF, "item": READING, "why": WHY}
    said = {tuple(key): "in the natural key too" in refusal(
        batches, **call, new_collection={"natural_key": key, "references": {"batch": BATCHES}})["message"]
        for key in (["batch", "hour"], ["fruit", "hour"], ["hour"], ["fruit", "batch", "hour"])}

    assert said == {("batch", "hour"): True, ("fruit", "hour"): True, ("hour",): False, ("fruit", "batch", "hour"): False}


def test_a_link_that_cannot_work_is_refused_before_the_person_is_asked_to_confirm(batches):
    """Defect: with capture set to ask first, the proposed create carried the unmapped link and failed once confirmed."""
    envelope.set_disposition("proactive_capture", "advisory")
    unmapped = refused_reading(batches, {"batch": BATCHES})
    asked = refused_reading(batches, MAPPED)

    assert unmapped["code"] == "UNSUPPORTED_REFERENCE_TARGET"
    assert asked["code"] == "AUTOMATIC_CREATION_REFUSED"
    served_call(batches, "record_memory", **asked["retry_call"])
    assert [link["reference"] for link in inspected(batches, id_of(batches, READINGS_OF))["references"]] == ["batch"]


def test_the_add_record_tool_passes_on_a_link_that_maps_every_key_field(batches):
    """Defect: the tool took only a title for each link, so no agent could link to a parent keyed on two fields."""
    tool = public_tools.TOOLS["add_record"]
    wire = tool.model.model_validate({
        "collection": READINGS_OF, "item": READING, "why": WHY,
        "new_collection": {"natural_key": ["fruit", "batch", "hour"], "references": MAPPED}})

    command, leaf = tool.translate(wire.model_dump(exclude_unset=True), public_surface._CONTEXT)  # noqa: SLF001
    receipt = served_call(batches, command, **leaf)

    assert [link["reference"] for link in inspected(batches, receipt["collection_id"])["references"]] == ["batch"]


def test_a_key_field_that_no_field_of_the_row_is_named_after_is_left_for_the_caller(batches):
    item = {"kind": "pear", "batch": "A", "hour": 1}
    refused = refusal(batches, action="append", collection=READINGS_OF, item=item, why=WHY,
                      new_collection={"natural_key": ["kind", "batch", "hour"], "references": {"batch": BATCHES}})

    assert READINGS_OF not in titles(batches)
    assert '"key": {"fruit": "<your field for fruit, type string>", "batch": "batch"}' in refused["message"]


def test_a_new_field_links_by_every_part_of_its_parents_key(batches):
    created = create_child(batches, {"run": "r1", "fruit": "pear"})
    row = {"run": "r2", "fruit": "pear", "batch": "B"}
    refused = after_setup(lambda: refusal(batches, action="append", collection=CHILD, item=row, why=WHY,
                                          new_fields=["batch"], references={"batch": BATCHES}))
    assert json.dumps(MAPPED["batch"]["key"]) in refused["message"]

    served_call(batches, "record_memory", action="append", collection=CHILD, item=row, why=WHY, new_fields=["batch"],
                references=MAPPED)

    assert [link["reference"] for link in inspected(batches, created["collection_id"])["references"]] == ["batch"]


def test_a_new_field_whose_link_cannot_work_is_refused_before_the_person_is_asked_to_confirm(batches):
    """Defect: with capture set to ask first, the person was asked to confirm a field whose link then failed."""
    create_child(batches, {"run": "r1", "fruit": "pear"})
    envelope.set_disposition("proactive_capture", "advisory")
    call = {"action": "append", "collection": CHILD, "item": {"run": "r2", "fruit": "pear", "batch": "B"}, "why": WHY,
            "new_fields": ["batch"]}

    refused = after_setup(lambda: refusal(batches, **call, references={"batch": BATCHES}))
    assert refused["code"] == "UNSUPPORTED_REFERENCE_TARGET"
    asked = refusal(batches, **call, references=MAPPED)
    assert asked["code"] == "AUTOMATIC_FIELDS_REFUSED" and asked["retry_call"]["action"] == "revise"


def test_a_link_sent_for_a_new_collection_that_exists_already_links_the_added_field(batches):
    """Defect: the reference in `new_collection` was dropped without a word, and the field became plain text."""
    created = create_child(batches, {"run": "r1", "fruit": "pear"})

    after_setup(lambda: served_call(
        batches, "record_memory", action="append", collection=CHILD, why=WHY, new_fields=["batch"],
        item={"run": "r2", "fruit": "pear", "batch": "B"}, new_collection={"natural_key": ["run"], "references": MAPPED}))

    assert [link["reference"] for link in inspected(batches, created["collection_id"])["references"]] == ["batch"]


@pytest.mark.parametrize(("kind", "start", "end"), [
    ("string", "2026-03-01", "2026-03-02"), ("datetime", "2026-03-01T08:00:00Z", "2026-03-02T08:00:00Z")])
def test_a_filled_link_takes_the_types_of_the_parents_key_fields(served, kind, start, end):
    """Defect: a text key that reads as a date became a date in the child, so the shown link was refused when filled."""
    text = SQLITE_MANIFEST.replace("natural_key: [title]", "natural_key: [start, end]").replace(
        "    count: {type: integer}\n",
        f"    count: {{type: integer}}\n    start: {{type: {kind}, required: true}}\n    end: {{type: {kind}, required: true}}\n")
    served_call(served, "record_memory", action="create", manifest_path=SQLITE_PATH, manifest_text=text, why=WHY)
    link = after_setup(lambda: described(served, READINGS))["link"]

    receipt = after_setup(lambda: create_child(
        served, {"run": "r1", "start": start, "end": end},
        references={"start": {**link, "key": {"start": "start", "end": "end"}}}))

    child = inspected(served, receipt["collection_id"])
    assert [entry["reference"] for entry in child["references"]] == ["start"]
    assert child["fields"]["end"]["type"] == kind


@pytest.mark.parametrize("target", [
    {"key": {"fruit": "fruit"}}, {"collection": BATCHES, "key": {}}, {"collection": BATCHES, "key": {"fruit": 1}},
    {"collection": BATCHES, "fields": {"fruit": "fruit"}}, ["Batches"], "",
])
def test_a_reference_of_another_shape_is_refused_with_both_shapes(batches, target):
    refused = refused_reading(batches, {"batch": target})

    assert refused["code"] == "INVALID_RECORD_ARGUMENTS" and READINGS_OF not in titles(batches)
    assert '"key": {<its key field>: <field of the row>}' in refused["message"]


def test_a_key_that_names_a_field_the_row_does_not_carry_creates_nothing(batches):
    refused = refused_reading(batches, {"batch": {"collection": BATCHES, "key": {"fruit": "species", "batch": "batch"}}})

    assert "'species'" in refused["message"] and READINGS_OF not in titles(batches)


def described(root, collection, reader=OWNER) -> dict:
    """The parent as an agent reads it, through the public tool that carries `records.describe`."""
    command, leaf = public_surface.public_surface().resolve(
        "inspect_memory", {"operation": "records.describe", "arguments": {"collection": collection}},
        commands.product_commands_for("mcp"), strict=True, passthrough=frozenset())
    with request_scope(reader):
        return writer_lease.invoke_command(command, root, **leaf)


def test_a_described_parent_shows_the_link_that_the_next_call_uses(batches):
    """Defect: describe refused a collection, so an agent learned the parent's key only from its first refused link."""
    parent, read = described(batches, BATCHES), inspected(batches, BATCHES)

    # The views of the last append may finish publishing between the two reads.
    settling = {"diagnostics", "projection"}
    assert parent.keys() == read.keys()
    assert {name: parent[name] for name in parent.keys() - settling} == {name: read[name] for name in read.keys() - settling}
    assert parent["natural_key"] == ["fruit", "batch"]
    assert parent["fields"] == {"fruit": {"type": "string", "required": True},
                                "batch": {"type": "string", "required": True}, "dried": {"type": "number"}}
    assert parent["link"] == {"collection": id_of(batches, BATCHES), "key": {
        "fruit": "<your field for fruit, type string>", "batch": "<your field for batch, type string>"}}
    receipt = add_reading(batches, {"batch": {**parent["link"], "key": {name: name for name in parent["link"]["key"]}}})
    assert [link["reference"] for link in inspected(batches, receipt["collection_id"])["references"]] == ["batch"]


def test_the_link_of_a_parent_with_one_key_field_is_used_as_it_is(served):
    parent = described(served, create_child(served, {"run": "r1", "mass": {"value": 2, "unit": "g"}})["collection_id"])

    assert parent["fields"]["mass"] == {"type": "number", "unit": "gram"}
    receipt = add_reading(served, {"batch": parent["link"]})
    assert [link["reference"] for link in inspected(served, receipt["collection_id"])["references"]] == ["batch"]


def test_a_parent_that_no_link_can_match_shows_its_key_and_no_link(served):
    served_call(served, "record_memory", action="append", collection=BATCHES, why=WHY,
                item={"fruit": "pear", "batch": 1}, new_collection={"natural_key": ["fruit", "batch"]})

    parent = described(served, BATCHES)

    assert parent["natural_key"] == ["fruit", "batch"] and "link" not in parent


def test_a_reader_who_may_not_read_a_key_field_sees_no_key_no_name_of_it_and_no_link(served):
    front = yaml.safe_load(SQLITE_MANIFEST.split("---\n")[1])
    front["item_schema"]["natural_key"].append("orchard")
    front["item_schema"]["fields"]["orchard"] = {"type": "string", "required": True, "classification": "location"}
    served_call(served, "record_memory", action="create", manifest_path=SQLITE_PATH, why=WHY,
                manifest_text="---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n")
    assert "orchard" in described(served, SQLITE_PATH)["natural_key"]

    shown = described(served, SQLITE_PATH, GUEST)

    assert shown["fields"] and not {"natural_key", "link", "lifecycle_guards"} & set(shown)
    assert "orchard" not in json.dumps(shown)
