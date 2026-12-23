"""A restricted caller's filter, sort, group and count over saved rows read the marked text, never the stored one.

A filter that ran on the stored text would confirm a hidden name letter by letter. So each probe is asked twice, with
the right letters and with wrong ones, and both must answer alike, in a vault without the page and in one that
withholds it.
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
import test_records_title_lookup as titles
from test_collection_rollups import manifest
from test_collection_store_derived import DERIVED, finish
from test_collection_store_derived import derived as derived  # noqa: F401
from test_collection_store_importer import manifest_text
from test_collection_store_writer import CID, manifest_path
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope

from evermatter import commands, item_keys
from evermatter.cli_ops import OpError
from evermatter.collection_store.preview import preview_store
from evermatter.collection_store.row_labels import RowLabels
from evermatter.governance import connector_boundary, egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import reference_resolution, reference_rows, runtime, sql_policy
from evermatter.writer_lease import invoke_command

OWNER = owner_principal(surface="mcp")
TEXTS = {"r1": "See [[Withheld/quiet-otter]] today", "r2": "Notes/Withheld/quiet-otter.md today", "r3": "A plain text"}


def _rows(store, who, **query) -> dict[str, Any]:
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(who), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, action="query", **{"collection": CID, **query})


def _typed(store, who, where=None, **query) -> dict[str, Any]:
    return _rows(store, who, query={"version": 1, **({} if where is None else {"where": where}), **query})


def _shown(reply) -> Any:
    """What a reply tells, without the instant it was read at and the continuation's signature."""
    if isinstance(reply, dict):
        return {name: _shown(value) for name, value in reply.items()
                if name not in {"as_of", "row_ages", "next_cursor", "continuation", "generated_at", "rendered"}}
    return [_shown(value) for value in reply] if isinstance(reply, list) else reply


def _page(root: Path, name: str) -> None:
    page = root / "Knowledge Base/Notes" / name
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\n---\n# A page\n\nText.\n", encoding="utf-8")


@pytest.fixture
def noted(store):  # noqa: F811
    fields = {"id": "{type: string, required: true}", "note": "{type: string}"}
    text = manifest(fields=fields, summary=False).removesuffix("---\n") + "indexes:\n  by_note:\n    keys: [{field: note}]\n---\n"
    with request_scope(OWNER):
        store.create_collection(manifest_path(), text, why="create", scaffold=False)
        for number, (name, note) in enumerate(TEXTS.items()):
            store.append_record(CID, item={"id": name, "note": note},
                                item_key=f"00000000-0000-4000-8000-0000000000e{number}", why="record")
    _page(store.root, "lonely.md")  # A path counts from a folder that the caller can see.
    write_scope(store.root, paths="Notes/Withheld/**")
    write_rule(store.root, ceiling=0)
    return store


def _typed_probes(letters: str, name: str) -> list[dict[str, Any]]:
    field = "note"
    wheres = [{"field": field, "op": "startswith", "value": f"See [[Withheld/{letters}"},
              {"field": field, "op": "contains", "value": letters},
              {"field": field, "op": "icontains", "value": letters.upper()},
              {"field": field, "op": "eq", "value": f"See [[Withheld/{name}]] today"},
              {"field": field, "op": "in", "value": [f"Notes/Withheld/{name}.md today", "x"]}]
    count = {"aggregates": {"n": {"op": "count"}}}
    return [*({"where": where} for where in wheres), *({"where": where, **count} for where in wheres),
            *({"where": where, "mode": "preview"} for where in wheres[:1]),
            {"aggregates": {"n": {"op": "count", "where": wheres[1]}}}]


def _flat_probes(letters: str, name: str) -> list[dict[str, Any]]:
    column = "note"
    return [{"filters": [{"column": column, "op": "contains", "value": letters}]},
            {"filters": [{"column": column, "op": "eq", "value": f"See [[Withheld/{name}]] today"}]},
            {"filters": [{"column": column, "op": "contains", "value": letters}], "aggregate": "count"}]


def test_a_typed_filter_confirms_no_letter_of_a_hidden_name(noted):
    guest = _external()
    right, wrong = _typed_probes("quiet-o", "quiet-otter"), _typed_probes("quiet-x", "quiet-xtter")
    absent = [_shown(_typed(noted, guest, **probe)) for probe in right]
    assert absent == [_shown(_typed(noted, guest, **probe)) for probe in wrong]
    _page(noted.root, "Withheld/quiet-otter.md")
    assert [_shown(_typed(noted, guest, **probe)) for probe in right] == absent
    assert [row["id"] for row in _typed(noted, OWNER, **right[0])["rows"]] == ["r1"]
    marked = {"field": "note", "op": "startswith", "value": "See [una"}
    assert [row["id"] for row in _typed(noted, guest, marked, select=["id"])["rows"]] == ["r1"]
    plain = _typed(noted, guest, {"field": "note", "op": "contains", "value": "plain"}, select=["id"])
    assert set(plain) == set(_typed(noted, OWNER, {"field": "note", "op": "contains", "value": "plain"}, select=["id"]))
    assert [row["id"] for row in plain["rows"]] == ["r3"]


def test_an_equality_keeps_its_index_where_the_marked_text_cannot_change_it(noted, monkeypatch):
    """A scan of every row for each equality made a query on a larger collection run out of its time."""
    guest = _external()

    def test(op, value):
        return {"field": "note", "op": op, "value": value}

    def kept(who, where):
        return [row["id"] for row in _typed(noted, who, where, select=["id"])["rows"]]

    hidden, plain, read = TEXTS["r1"], TEXTS["r3"], "See [unavailable] today"
    for _ in range(2):  # The page is absent, then withheld.
        assert kept(guest, test("eq", plain)) == kept(guest, test("in", [plain, "none"])) == ["r3"]
        assert kept(guest, test("ne", plain)) == ["r1", "r2"]
        assert kept(guest, test("eq", hidden)) == kept(guest, test("in", [hidden])) == []
        assert kept(guest, test("ne", hidden)) == kept(guest, {"field": "note", "op": "exists"}) == ["r1", "r2", "r3"]
        assert kept(guest, test("eq", read)) == kept(guest, test("in", [plain, read]))[:1] == ["r1"]
        _page(noted.root, "Withheld/quiet-otter.md")
    scans = []
    scan = reference_rows.run
    monkeypatch.setattr(reference_rows, "run", lambda *args, **kwargs: scans.append(1) or scan(*args, **kwargs))
    assert (kept(guest, test("eq", plain)), scans) == (["r3"], [])
    assert (kept(guest, test("eq", read)), scans) == (["r1"], [1])


def test_a_typed_sort_and_a_typed_group_read_the_marked_text(noted):
    guest = _external()
    order = {"select": ["id", "note"], "order_by": [{"field": "note", "direction": "asc", "nulls": "last"}]}
    groups = {"group_by": [{"field": "note"}], "aggregates": {"n": {"op": "count"}}}
    absent = [_shown(_typed(noted, guest, **query)) for query in (order, groups)]
    _page(noted.root, "Withheld/quiet-otter.md")
    assert [_shown(_typed(noted, guest, **query)) for query in (order, groups)] == absent
    # "[" sorts after every capital and before every small letter, so the row's place follows the marker.
    assert [row["id"] for row in absent[0]["rows"]] == ["r3", "r1", "r2"]
    assert [row["id"] for row in _typed(noted, OWNER, **order)["rows"]] == ["r3", "r2", "r1"]
    first = _typed(noted, guest, **order, page={"limit": 2})
    rest = _typed(noted, guest, **order, page={"limit": 2, "after": first["next_cursor"]})
    assert [row["id"] for row in (*first["rows"], *rest["rows"])] == ["r3", "r1", "r2"]
    assert "quiet" not in str(absent)


def test_a_flat_filter_and_a_flat_sort_read_the_marked_text(noted):
    guest = _external()
    right, wrong = _flat_probes("quiet-o", "quiet-otter"), _flat_probes("quiet-x", "quiet-xtter")
    sort = {"sort_by": "note", "filters": [{"column": "id", "op": "contains", "value": "r"}]}
    told = [_shown(_rows(noted, guest, **probe)) for probe in wrong]
    assert [_total(_rows(noted, guest, **probe)) for probe in right] == [_total(_rows(noted, guest, **probe)) for probe in wrong]
    order = [row["id"] for row in _rows(noted, guest, **sort)["rows"]]
    _page(noted.root, "Withheld/quiet-otter.md")
    for probe, before in zip(wrong, told, strict=True):
        assert _shown(_rows(noted, guest, **probe)) == before
    assert [_total(_rows(noted, guest, **probe)) for probe in right] == [0, 0, 0]
    assert [row["id"] for row in _rows(noted, guest, **sort)["rows"]] == order == ["r3", "r1", "r2"]
    assert [_total(_rows(noted, OWNER, **probe)) for probe in right] == [2, 1, 2]


def test_a_timeline_reads_the_marked_text(noted):
    guest = _external()

    def spans(who, op, value, **query):
        reply = _rows(noted, who, timeline={"field": "note", "value": {"op": op, "value": value}}, **query)
        return [span["value"] for span in reply["spans"]]

    for _ in range(2):  # The page is absent, then withheld.
        for letter in "ox":
            assert spans(guest, "startswith", f"See [[Withheld/quiet-{letter}") == []
            by_row = [{"column": "note", "op": "contains", "value": f"quiet-{letter}"}]
            assert spans(guest, "contains", " ", filters=by_row) == []
        assert spans(guest, "startswith", "See [una") == ["See [unavailable] today"]
        _page(noted.root, "Withheld/quiet-otter.md")
    assert spans(OWNER, "startswith", "See [[Withheld/quiet-o") == [TEXTS["r1"]]


def test_an_exact_title_that_names_a_hidden_page_finds_no_row(store):  # noqa: F811
    with request_scope(OWNER):
        titles.create(store, CID, "Archive")
        titles.add(store, CID, "First", TEXTS["r1"])
        titles.add(store, CID, "Second", TEXTS["r3"])
    _page(store.root, "Withheld/quiet-otter.md")
    write_scope(store.root, paths="Notes/Withheld/**")
    write_rule(store.root, ceiling=0)
    found = [len(titles.lookup(store, who=who, title=title)["matches"])
             for who in (OWNER, _external()) for title in (TEXTS["r1"], TEXTS["r3"])]
    assert found == [1, 1, 0, 1]
    right, wrong = (_shown(titles.lookup(store, who=_external(), title=title))
                    for title in (TEXTS["r1"], TEXTS["r1"].replace("otter", "xtter")))
    assert right == wrong


def test_a_guess_in_a_row_reads_the_same_for_a_withheld_and_an_absent_page(store):  # noqa: F811
    """A row's own field can hold the path of a page outside the managed root, which its writer only guesses."""
    names = ("path", "source_path", "note")
    guesses = {f"{name}{ending}": {name: f"Private/closed/plan{ending}"} for name in names for ending in ("", ".md")}
    with request_scope(OWNER):
        fields = {name: "{type: string}" for name in ("id", *names)} | {"files": "{type: array, items: {type: string}}"}
        store.create_collection(manifest_path(), manifest(fields=fields, summary=False), why="create", scaffold=False)
        for number, (name, item) in enumerate(guesses.items()):
            store.append_record(CID, item={"id": name, **item}, item_key=f"00000000-0000-4000-8000-0000000000e{number}", why="record")
        # No later pass takes an entry from a list that the row's reader left whole.
        lists = {"path": "Private/closed", "files": ["plan.md", "README.md", "Notes/Alpha", "Notes/lonely", "and/or", "plain"]}
        store.append_record(CID, item={"id": "lists", **lists}, item_key="00000000-0000-4000-8000-0000000000f0", why="record")
    sheet = "Knowledge Base/Notes/sheet.csv"
    _page(store.root, "lonely.md")
    (store.root / sheet).write_text("\n".join(["id,path", *(f"{name},{next(iter(item.values()))}" for name, item in guesses.items())]))
    write_scope(store.root, paths="**/closed/**")
    write_rule(store.root, ceiling=0)
    data = next(command for command in commands.COMMANDS if command.name == "query_data")

    def replies():
        equal = {"field": "path", "op": "eq", "value": "Private/closed/plan.md"}
        with request_scope(_external()):
            table = invoke_command(data, store.root, path=sheet)
        return [_shown(reply) for reply in (
            _rows(store, _external()), _typed(store, _external()), _typed(store, _external(), equal), table,
            _rows(store, _external(), aggregate="distinct:path"))]

    absent = replies()
    page = store.root / "Private/closed/plan.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: insight\n---\n# A page\n\nText.\n", encoding="utf-8")
    assert replies() == absent
    for reply in absent[:2]:
        [row] = [row for row in reply["rows"] if row["id"] == "lists"]
        assert {name: row[name] for name in lists} == lists
        reply["rows"].remove(row)
    for reply in (absent[1], absent[3]):
        assert {row["id"]: next(row[name] for name in names if row.get(name)) for row in reply["rows"]} == {
            name: "[unavailable]" if name.endswith(".md") else "Private/closed/plan" for name in guesses}


@pytest.mark.parametrize("command, around", [
    ("record_memory", lambda row: {"rows": [row]}),
    ("record_memory", lambda row: {"revisions": [{"prior": {"values": row}}]}),
    ("query_data", lambda row: {"rows": [row]}),
    ("read_memory", lambda row: {"path": "Knowledge Base/Records/gone.md", "store_row": row}),
    ("activate_context", lambda row: {"subject_records": {"entries": [{"newest": [{"values": row}]}]}}),
])
@pytest.mark.parametrize("there", [False, True])
def test_no_later_pass_changes_what_the_reader_of_a_row_decided(store, command, around, there):  # noqa: F811
    """The answer also prints a visible page that links a hidden one by its bare name, which the row holds too."""
    for name in ("Withheld/quiet-otter.md", "Withheld/Alpha note.md", *(["../../Private/closed/plan.md"] if there else [])):
        _page(store.root, name)
    linking = store.root / "Knowledge Base/Notes/linking.md"
    linking.write_text("---\ntype: insight\nsources: ['[[Alpha note]]']\n---\n# A page\n\nBeside [[Alpha note]].\n", encoding="utf-8")
    write_scope(store.root, paths='**/closed/**", "**/Withheld/**')
    write_rule(store.root, ceiling=0)
    row = {"path": "Private/closed", "files": ["plan.md", "Notes/Alpha", "and/or"], "source": "Alpha note",
           "sources": ["Alpha note", "plain"], "whole": "Private/closed/plan.md",
           "map": {"Knowledge Base/Notes/Withheld/quiet-otter.md": "why", "Notes/linking": "kept"},
           "linked": {"[[Withheld/quiet-otter]]": "why"}}
    with request_scope(_external()), preview_store(store.root, store.handle):
        [read] = egress.stored_values_by_view(store.root, rows=True)([row])
        beside = {"page": {"path": "Knowledge Base/Notes/linking.md", "sources": ["Alpha note"]}}
        texts = [egress.reference_text(values, None) for values in (row, {**read, "linked": row["linked"]}, read)]
        kept = connector_boundary.overwrites_hidden_references(store.root, [
            (texts[0], texts[0]), (texts[1], texts[2]), (texts[0], texts[2])])
        answer = egress._postfilter(command, {**around(read), **beside}, store.root,
                                    request_kwargs={"path": "Knowledge Base/Records/gone.md"})
    assert kept == [False, True, True], "a write puts the marker over a key that the caller could not read"
    assert read == {**row, "whole": "[unavailable]", "map": {"[unavailable]": "why", "Notes/linking": "kept"},
                    "linked": {"[unavailable]": "why"}}
    assert {name: answer[name] for name in around(read)} == around(read)


def _total(reply) -> int:
    if reply.get("aggregate") is not None:
        return reply["aggregate"]["count"]
    return reply["total_matched"]


@pytest.fixture
def sql_on(monkeypatch, tmp_path):
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))


@pytest.fixture
def import_keyed(derived, sql_on):  # noqa: F811
    """Import rows of one field and their place, whose item keys spell that field."""
    def build(field, values, kind="string"):
        fields = (f"  natural_key: [{field}]\n  fields:\n    {field}: {{type: {kind}, required: true}}\n"
                  "    place: {type: integer}\n")
        text = manifest_text(DERIVED, "Notes seen", fields).replace(
            "lifecycle: active\n", "lifecycle: active\nview_mode: summary\nderived: true\n")
        document = {"days": [{"day": "2026-11-01", "values": list(values)}]}
        writer, job = derived("keyed", {"samples/notes.json": document}, text=text, mapping={
            "rows": "days[].values[]", "fields": {field: {"from": "$value", "source_type": "string"}, "place": "$index"},
            "coverage": {source: {"classification": None} for source in ("$value", "$index")}})
        assert finish(writer, job)["state"] == "complete"
        _page(writer.root, "lonely.md")
        write_scope(writer.root, paths="Notes/Withheld/**")
        write_rule(writer.root, ceiling=0)
        return writer
    return build


@pytest.fixture
def keyed(import_keyed):
    return import_keyed("note", TEXTS.values())


def _spelled(value: Any) -> list[str]:
    """What the item keys in an answer say when a caller decodes them."""
    found = []
    for token in re.findall(r"[0-9a-v]{8,512}", str(value)):
        with contextlib.suppress(ValueError):
            found.append(item_keys.unspell(token).decode("utf-8", "replace"))
    return found


@pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
def test_an_item_key_spells_no_hidden_name(keyed):
    """An ordered item key is its natural key in another alphabet, so a caller can read it back."""
    guest = _external()
    asks = {
        "typed": {"query": {"version": 1, "select": ["place", "item_key"]}},
        "sql": {"query": {"version": 1, "sql": f'SELECT item_key, substr(item_key, 9) AS rest FROM "ref:{DERIVED}"'}},
    }

    def told(who):
        return {label: _shown(_rows(keyed, who, collection=None if label == "sql" else DERIVED, **ask))
                for label, ask in asks.items()}

    absent = told(guest)
    _page(keyed.root, "Withheld/quiet-otter.md")
    assert told(guest) == absent
    for label, reply in absent.items():
        assert "quiet" not in str(_spelled(reply)), label
        assert "quiet" in str(_spelled(told(OWNER)[label])), label
    keys = {row["place"]: row["item_key"] for row in absent["typed"]["rows"]}
    assert (keys[0], keys[1]) == ("[unavailable]",) * 2
    assert _spelled(keys[2]) == ["\x01A plain text\x00"]


@pytest.mark.parametrize("value", [
    "quiet-otter", "Withheld/quiet-otter", "[[quiet-otter]]", "Knowledge Base/Notes/Withheld/quiet-otter.md"])
def test_no_answer_gives_the_item_key_of_a_link(import_keyed, value):
    """A link field names a page by its bare name, which nothing in the decoded key shows to be a link."""
    linked = import_keyed("page", [value, "lonely"], kind="link")
    asks = {
        "flat": {"collection": DERIVED},
        "typed": {"collection": DERIVED, "query": {"version": 1, "select": ["place", "page"]}},
        "typed-key": {"collection": DERIVED, "query": {"version": 1, "select": ["place", "item_key"]}},
        "typed-order": {"collection": DERIVED, "query": {"version": 1, "select": ["place"], "order_by": [{"field": "item_key"}]}},
        "sql": {"collection": None, "query": {"version": 1, "sql": f'SELECT * FROM "ref:{DERIVED}"'}},
        "sql-key": {"collection": None, "query": {"version": 1, "sql": f'SELECT substr(item_key, 9) FROM "ref:{DERIVED}"'}},
    }

    def told(who):
        found = {}
        for label, ask in asks.items():
            try:
                found[label] = _shown(_rows(linked, who, **ask))
            except OpError as error:
                found[label] = error.code
        return found

    absent = told(_external())
    _page(linked.root, "Withheld/quiet-otter.md")
    withheld = told(_external())
    assert withheld == absent
    assert "quiet" not in str(withheld) + str(_spelled(withheld))
    assert (withheld["typed-key"], withheld["typed-order"]) == ("QUERY_FIELD_UNAVAILABLE",) * 2
    assert "quiet" in str(_spelled(told(OWNER)["typed-key"]))


def test_the_label_of_a_row_gives_no_link_to_a_hidden_page(store):  # noqa: F811
    text = manifest(fields={"page": "{type: link, required: true}"}, natural_key="page", summary=False)
    key = "00000000-0000-4000-8000-0000000000e1"
    with request_scope(OWNER):
        store.create_collection(manifest_path(), text, why="create", scaffold=False)
        store.append_record(CID, item={"page": "quiet-otter"}, item_key=key, why="record")
    write_scope(store.root, paths="Notes/Withheld/**")
    write_rule(store.root, ceiling=0)

    def labels(who):
        with request_scope(who), store.read_collection(CID, facade_profile="records"):
            flat = RowLabels(store)(("records", CID, key))()
        with request_scope(who), runtime.read_session(store.root, store.handle.path) as session:
            return flat, reference_resolution.row_labeller(session)(("records", CID, key))()

    assert labels(OWNER) == ("quiet-otter",) * 2
    assert labels(_external()) == (key,) * 2


def test_a_key_that_was_cut_to_its_limit_tells_that_its_text_is_not_whole():
    long = "See [[Withheld/" + "quiet-otter-" * 40
    key = item_keys.spell(item_keys.ordered_key([("integer", 7), ("string", long)], lambda: long))
    assert item_keys.SPELLED.fullmatch(key)
    assert item_keys.spelled_text(key) is None
    assert item_keys.spelled_text(key[:-1] + "!") == ""


@pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
def test_a_refused_statement_suggests_no_title_that_holds_a_hidden_name(store, sql_on):  # noqa: F811
    text = manifest(fields={"id": "{type: string, required: true}"}, title='"[[Withheld/quiet-otter-by-the-lake]]"', summary=False)
    with request_scope(OWNER):
        store.create_collection(manifest_path(), text, why="create", scaffold=False)
    _page(store.root, "lonely.md")
    _page(store.root, "Withheld/quiet-otter-by-the-lake.md")
    write_scope(store.root, paths="Notes/Withheld/**")
    write_rule(store.root, ceiling=0)

    def refused(who, letters):
        with pytest.raises(OpError) as error:
            _rows(store, who, collection=None, query={"version": 1, "sql": f'SELECT * FROM "{letters}"'})
        return str(error.value.as_public_dict())

    guess, other = "quiet-otter-by-the-lak", "xxxxx-xxxxx-xx-xxx-xxx"
    assert refused(_external(), guess).replace(guess, "") == refused(_external(), other).replace(other, "")
    assert "quiet-otter-by-the-lake" in refused(OWNER, guess)
