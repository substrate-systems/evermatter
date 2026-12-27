"""Saved SQL views: a formula saved once on a collection and read as a relation by any statement.

Every call goes through the dispatcher that MCP, REST and the CLI share, with the store preview bound, so a save
and a read travel the agent's route: argument validation, the store dispatch, the ordinary revise, governed SQL
discovery under the caller's admission, the copy and the sandbox. Expected rows are computed in Python from the
rows the fixture wrote.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import test_subject_records as ledgers
import yaml
from test_activate_context_maps import _activate
from test_activation_conventions import _override
from test_collection_row_references import (
    NORTH,
    SITES,
    collection_text,
    create,
    revise,
    row,
    sites_text,
)
from test_collection_store_governance import _record_writer
from test_collection_store_writer import store as store  # noqa: F401
from test_context_catalogue import _built
from test_governance_egress import write_rule, write_scope

from evermatter import (
    automatic_collection,
    commands,
    envelope,
    records_digest,
    subject_records,
    vault,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store.preview import preview_store
from evermatter.governance import egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import governed_sql, sql_policy, sql_views
from evermatter.structured_collections import CollectionError
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
OWNER = owner_principal(surface="mcp")
BATCHES = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
ODD = "ffffffff-ffff-4fff-8fff-ffffffffffff"
B1, B2 = "00000000-0000-4000-8000-0000000000e1", "00000000-0000-4000-8000-0000000000e2"
BATCH_ROWS = {B1: {"code": "b1", "flour": 500, "salt": 10, "site": "North-Field"},
              B2: {"code": "b2", "flour": 1000, "salt": 25, "site": "North-Field"}}
FIELDS = ("    code: {type: string, required: true}\n    flour: {type: number}\n    salt: {type: number}\n"
          "    site: {type: string}\n")
YIELD = f'SELECT code, 100.0 * salt / flour AS salt_pct FROM "ref:{BATCHES}" ORDER BY code'
FED = (f'SELECT b.code, s.name FROM "ref:{BATCHES}" AS b JOIN "ref:{SITES}" AS s ON s.code = b.site '
       "ORDER BY b.code")
PAGE = "Knowledge Base/Records/Batches/_collection.md"


@pytest.fixture(autouse=True)
def sql_config(tmp_path, monkeypatch):
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
    return config


def batches_text(extra=""):
    return collection_text(BATCHES, "Batches", "code", FIELDS, extra=extra)


@pytest.fixture
def bakery(store):
    """Batches with two numeric fields, and the Sites they were baked at."""
    create(store, SITES, sites_text(), "Sites")
    create(store, BATCHES, batches_text(), "Batches")
    row(store, SITES, NORTH, {"code": "North-Field", "name": "North field"})
    for key, item in BATCH_ROWS.items():
        row(store, BATCHES, key, item)
    return store


def call(store, who=OWNER, **arguments):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(who), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, **arguments)


def save(store, name, statement, who=OWNER):
    return call(store, who, action="save_view", collection=BATCHES, name=name, sql=statement,
                description=f"the {name} formula")


def select(store, statement, who=OWNER):
    return call(store, who, action="query", query={"version": 1, "sql": statement})


def on_page(store, who, name, **options):
    """The page command ``name`` on the Batches manifest page, as ``who``."""
    command = next(command for command in commands.COMMANDS if command.name == name)
    with request_scope(who), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, path=PAGE, **options)


def refused(function, *arguments, **keywords):
    with pytest.raises(OpError) as error:
        function(*arguments, **keywords)
    return error.value.as_public_dict()


def stored_views(store):
    with store.read_collection(BATCHES) as manifest:
        return {name: {"sql": view["sql"], "reads": {cid: list(columns) for cid, columns in view["reads"].items()}}
                for name, view in manifest.sql_views.items()}


def plant(store, **views):
    """Store ``views`` on Batches as records.save_view would, read sets included, without compiling them: the only
    way a test gets a statement or read set that no save computed, such as a cycle or a read of a withheld field."""
    text = store.manifest_text(BATCHES)[1]
    for name, view in views.items():
        text = automatic_collection.with_entry(text, "views", name, view, "the saved view")
    with sql_views.saving(BATCHES, views):
        revise(store, BATCHES, text)


def test_a_percentage_view_is_saved_and_selected_by_title_alias_and_name(bakery):
    """The saved formula must read back as rows, by `<view>@<title>`, by `<view>@ref:` and by options.view."""
    saved = save(bakery, "yield", YIELD)
    assert saved["view"]["name"] == "yield" and saved["view"]["relation"] == f"yield@ref:{BATCHES}"
    assert stored_views(bakery) == {"yield": {"sql": YIELD, "reads": {BATCHES: ["code", "flour", "salt"]}}}
    expected = [[item["code"], 100.0 * item["salt"] / item["flour"]] for item in BATCH_ROWS.values()]
    by_title = select(bakery, 'SELECT * FROM "yield@Batches"')
    assert by_title["rows"] == expected
    assert select(bakery, f'SELECT * FROM "yield@ref:{BATCHES}"')["rows"] == expected
    by_name = call(bakery, action="query", collection="Batches", view="yield")
    assert (by_name["rows"], by_name["columns"]) == (expected, by_title["columns"])


def test_a_total_inside_a_view_is_checked_and_keeps_its_name(bakery):
    """The view's body runs in the worker too: a total over text there must stop the statement that reads the view."""
    save(bakery, "used", f'SELECT sum(flour) FROM "ref:{BATCHES}"')
    used = call(bakery, action="query", collection="Batches", view="used")
    assert (used["rows"], [column["name"] for column in used["columns"]]) == ([[1500]], ["sum(flour)"])
    assert select(bakery, 'SELECT "sum(flour)" / 2 FROM "used@Batches"')["rows"] == [[750]]
    save(bakery, "sites", f'SELECT sum(site) AS s FROM "ref:{BATCHES}"')
    save(bakery, "flour_and_sites", f'SELECT sum(flour) AS f, sum(site) AS s FROM "ref:{BATCHES}"')
    # One such total in a view refuses each statement that reads the view, also one that reads another column.
    for name, ask in {
        "sites": lambda: call(bakery, action="query", collection="Batches", view="sites"),
        "sites@Batches": lambda: select(bakery, 'SELECT s FROM "sites@Batches"'),
        "flour_and_sites@Batches": lambda: select(bakery, 'SELECT f FROM "flour_and_sites@Batches"'),
    }.items():
        error = refused(ask)
        assert error["code"] == "QUERY_SQL_INVALID" and "text that is not a number" in error["expected"]
        assert name in error["expected"] and "Repair that view" in error["repair"]
        assert "sum(" not in json.dumps(error) and "site)" not in json.dumps(error)


def test_a_save_and_a_dry_run_refuse_a_name_that_each_run_would_refuse(bakery):
    """Defect: a statement that orders a compound by a later SELECT's `"sum(flour)"` was saved, and no read ran it."""
    doubtful = (f'SELECT code, sum(flour) FROM "ref:{BATCHES}" GROUP BY code '
                f'UNION SELECT salt AS "sum(flour)", 9 FROM "ref:{BATCHES}" ORDER BY "sum(flour)"')
    ask = {"action": "query", "query": {"version": 1, "sql": doubtful}}
    found = [refused(save, bakery, "doubtful", doubtful), refused(select, bakery, doubtful),
             refused(call, bakery, **ask | {"query": ask["query"] | {"mode": "dry_run"}})]
    assert {(error["code"], error["expected"], error["repair"]) for error in found} == {
        ("QUERY_SQL_INVALID", '"sum(flour)" can mean a total beside it or another column',
         "Give that total another name with AS, and use that name.")}
    assert stored_views(bakery) == {}


def test_a_view_of_a_collection_whose_title_reads_like_a_total_is_found(store):
    """Defect: a quoted name that read like a total was rewritten, so no statement found this view."""
    create(store, BATCHES, collection_text(BATCHES, "Running total (kg)", "code", FIELDS), "Batches")
    row(store, BATCHES, B1, BATCH_ROWS[B1])
    save(store, "used", f'SELECT sum(flour) FROM "ref:{BATCHES}"')
    assert select(store, 'SELECT "sum(flour)" AS s FROM "used@Running total (kg)"')["rows"] == [[500]]


def test_a_view_run_by_name_pages_like_any_other_query(bakery):
    """A view over a growing collection must read a page at a time, and a page over moved rows must not skip one."""
    save(bakery, "yield", YIELD)
    first = call(bakery, action="query", collection="Batches", view="yield", limit=1)
    assert (first["rows"], first["has_more"]) == ([["b1", 2.0]], True)
    second = call(bakery, action="query", collection="Batches", view="yield", limit=1,
                  continuation=first["continuation"])
    assert (second["rows"], second["has_more"], second.get("continuation")) == ([["b2", 2.5]], False, None)
    row(bakery, BATCHES, "00000000-0000-4000-8000-0000000000e3", {"code": "a0", "flour": 100, "salt": 1})
    error = refused(call, bakery, action="query", collection="Batches", view="yield", limit=1,
                    continuation=first["continuation"])
    assert error["code"] == "STALE_RECORD_SNAPSHOT"
    # A JSON view pages at its own limit, so a limit beside one is refused by name rather than run as a bad query.
    text = bakery.manifest_text(BATCHES)[1]
    revise(bakery, BATCHES, text.replace('views: {"yield"', 'views: {"codes": {"query": {"columns": ["code"]}}, "yield"'))
    error = refused(call, bakery, action="query", collection="Batches", view="codes", limit=1)
    assert error["code"] == "INVALID_RECORD_ARGUMENTS" and "only a SQL view takes limit" in error["message"]


@pytest.mark.parametrize("limit", [governed_sql.ROW_CAP + 1, 10**30])
def test_a_view_limit_past_the_largest_page_is_refused_with_that_page(bakery, limit):
    """Defect: a limit past what SQLite holds reached it and came back as a datatype mismatch, naming nothing to fix."""
    save(bakery, "yield", YIELD)
    error = refused(call, bakery, action="query", collection="Batches", view="yield", limit=limit)
    assert error["code"] == "INVALID_RECORD_QUERY" and f"from 1 to {governed_sql.ROW_CAP}" in error["message"]


def test_a_body_that_names_a_relation_by_title_is_refused_with_its_alias(bakery):
    """A title can be renamed under the view, so the save must send the agent to the alias instead."""
    error = refused(save, bakery, "yield", "SELECT code FROM Batches")
    assert error["code"] == "INVALID_SAVED_VIEW"
    assert error["titles"] == {"Batches": f"ref:{BATCHES}"}
    # The alias as SQL takes it: unquoted, SQLite reads its `:<id>` as a parameter and the next save fails again.
    assert f'Name Batches as "ref:{BATCHES}"' in error["remediation"]
    assert stored_views(bakery) == {}


@pytest.mark.parametrize("send", [save, select], ids=["save", "query"])
def test_an_unquoted_alias_is_refused_with_its_quoted_form(bakery, send):
    """Agents sent the alias unquoted and got a bare syntax error, so every save took three or four calls."""
    statement = f"SELECT code FROM ref:{BATCHES} ORDER BY code"
    error = refused(send, bakery, *(["yield"] if send is save else []), statement)
    assert error["code"] == "QUERY_SQL_INVALID" and error["allowed"][0] == f"ref:{BATCHES}"
    assert f'"ref:{BATCHES}"' in error["repair"]
    assert send(bakery, *(["yield"] if send is save else []), statement.replace(
        f"ref:{BATCHES}", f'"ref:{BATCHES}"')).get("ok", True) is not False


def test_an_invalid_view_name_is_refused_with_a_name_built_from_it(bakery):
    """An agent that named the view in words resent words; a name it can send ends the retry."""
    error = refused(save, bakery, "roast yield", YIELD)
    assert error["code"] == "INVALID_RECORD_ARGUMENTS" and error["example"] == "roast_yield"
    assert "'roast_yield'" in error["message"] and stored_views(bakery) == {}


def test_a_statement_naming_an_unknown_table_is_refused_with_the_hosts_alias(bakery):
    """An agent that guessed the table name needs the one name that reads the collection it saves on."""
    error = refused(save, bakery, "yield", "SELECT code FROM batch")
    assert error["code"] == "QUERY_SQL_INVALID" and error["allowed"][0] == f"ref:{BATCHES}"
    assert f'Batches as "ref:{BATCHES}"' in error["repair"]


def test_a_view_reads_another_view_and_a_cycle_is_refused_by_name(bakery):
    """Nesting must compose, and a view that reads itself through another must end in a named refusal."""
    save(bakery, "yield", YIELD)
    save(bakery, "salty", f'SELECT code FROM "yield@ref:{BATCHES}" WHERE salt_pct > 2.2')
    assert select(bakery, 'SELECT * FROM "salty@Batches"')["rows"] == [["b2"]]
    looped = f'SELECT * FROM "salty@ref:{BATCHES}"'
    plant(bakery, **{"yield": {"sql": looped, "description": "the yield formula",
                               "reads": stored_views(bakery)["yield"]["reads"]}})
    error = refused(select, bakery, 'SELECT * FROM "salty@Batches"')
    assert error["code"] == "QUERY_UNSUPPORTED"
    assert f"salty@Batches -> yield@ref:{BATCHES} -> salty@ref:{BATCHES}" in error["repair"]


def test_a_revise_is_refused_for_a_view_another_view_of_its_collection_reads(bakery):
    """Removing a view that a view beside it reads would break that view silently; the refusal names the reader."""
    save(bakery, "yield", YIELD)
    save(bakery, "salty", f'SELECT code FROM "yield@ref:{BATCHES}" WHERE salt_pct > 2.2')
    assert stored_views(bakery)["salty"]["reads"] == {BATCHES: ["code", "flour", "salt"], f"yield@ref:{BATCHES}": []}
    text = bakery.manifest_text(BATCHES)[1]
    start = text.index('"yield": {')
    without = text[:start] + text[text.index('"salty"'):]
    with pytest.raises(Exception) as error:
        revise(bakery, BATCHES, without)
    assert error.value.code == "SAVED_VIEW_IN_USE" and error.value.details["views"] == ["salty"]
    assert error.value.details["field"] == "views.yield"


def test_a_view_that_reads_a_removed_view_of_another_collection_is_stale_only_to_a_whole_reader(
        bakery, tmp_path, monkeypatch):
    """The nested view's host is read too: a caller it is withheld from sees neither the statement nor staleness."""
    heavy = f'SELECT code FROM "ref:{BATCHES}" WHERE salt > 15'
    call(bakery, action="save_view", collection=SITES, name="heavy", sql=heavy, description="the salty batches")
    saved = save(bakery, "again", f'SELECT * FROM "heavy@ref:{SITES}"')
    assert saved["view"]["reads"] == {BATCHES: ["code", "salt"], SITES: [], f"heavy@ref:{SITES}": []}
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    listed = {view["name"]: view for view in call(bakery, author, action="inspect", collection=BATCHES)["sql_views"]}
    assert "sql" not in listed["again"] and "reads" not in listed["again"]
    revise(bakery, SITES, sites_text())
    stale = refused(select, bakery, 'SELECT * FROM "again@Batches"')
    assert stale["code"] == "SAVED_VIEW_STALE" and f"heavy@ref:{SITES}" in stale["repair"]
    withheld = refused(select, bakery, f'SELECT * FROM "again@ref:{BATCHES}"', author)
    missing = refused(select, bakery, f'SELECT * FROM "gone@ref:{BATCHES}"', author)
    assert withheld == json.loads(json.dumps(missing).replace("gone@", "again@"))


def test_a_view_over_a_withheld_collection_reads_like_a_view_that_does_not_exist(bakery, tmp_path, monkeypatch):
    """Neither the reply nor its candidates may tell the caller that the view reads Sites, or that it exists."""
    save(bakery, "yield", YIELD)
    save(bakery, "fed", FED)
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    # The twin means something only if this caller runs the views that read nothing withheld from it.
    assert select(bakery, 'SELECT count(*) FROM "yield@Batches"', author)["rows"] == [[2]]
    withheld = refused(select, bakery, f'SELECT * FROM "fed@ref:{BATCHES}"', author)
    missing = refused(select, bakery, f'SELECT * FROM "gone@ref:{BATCHES}"', author)
    assert withheld == json.loads(json.dumps(missing).replace("gone@", "fed@"))
    by_name = [refused(call, bakery, author, action="query", collection="Batches", view=name) for name in ("fed", "gone")]
    assert by_name[0] == by_name[1] and by_name[0]["code"] == "SAVED_VIEW_NOT_FOUND"
    assert not {SITES, "Sites", "name"} & set(json.dumps([withheld, by_name]).replace('"', " ").split())
    assert select(bakery, 'SELECT * FROM "fed@Batches"')["rows"] == [["b1", "North field"], ["b2", "North field"]]


def test_inspect_shows_a_statement_only_to_a_caller_from_whom_nothing_it_reads_is_withheld(
        bakery, tmp_path, monkeypatch):
    """A statement can name what a withheld collection holds, so a partial reader sees only its name and description."""
    save(bakery, "yield", YIELD)
    save(bakery, "fed", FED)
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    listed = {who: {view["name"]: view for view in call(bakery, who, action="inspect", collection=BATCHES)["sql_views"]}
              for who in (OWNER, author)}
    assert listed[OWNER]["fed"]["sql"] == FED and listed[OWNER]["fed"]["reads"][SITES] == ["code", "name"]
    assert listed[author]["yield"]["sql"] == YIELD
    assert listed[author]["fed"] == {"name": "fed", "relation": f"fed@ref:{BATCHES}", "description": "the fed formula"}


def test_the_manifest_page_shows_a_statement_only_as_inspect_does(bakery, tmp_path, monkeypatch):
    """Reading `_collection.md` must not hand a partial reader the statement that inspect withholds from it."""
    save(bakery, "yield", YIELD)
    save(bakery, "fed", FED)
    bakery.reconcile_views()
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)

    assert on_page(bakery, OWNER, "get")["frontmatter"]["views"]["fed"]["sql"] == FED
    for options in ({}, {"frontmatter_only": True}, {"include_raw": True}):
        shown = on_page(bakery, author, "get", **options)
        assert shown["frontmatter"]["views"]["fed"] == {"description": "the fed formula"}
        assert shown["frontmatter"]["views"]["yield"]["sql"] == YIELD
        assert SITES not in json.dumps(shown) and "content" not in shown
    # A field edit returns the field's old value, so it must read the views back as `get` does.
    patched = on_page(bakery, author, "edit", why="probe", field="views", value=shown["frontmatter"]["views"],
                      validate_only=True)
    assert patched["old_value"]["fed"] == {"description": "the fed formula"} and SITES not in json.dumps(patched)


def test_a_partial_reader_cannot_overwrite_a_view_it_cannot_run(bakery, tmp_path, monkeypatch):
    """Replacing a view means the saver could compile it; one who cannot would erase what it never saw."""
    save(bakery, "fed", FED)
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    error = refused(save, bakery, "fed", YIELD, author)
    assert error["code"] == "SAVED_VIEW_NAME_TAKEN" and SITES not in json.dumps(error)
    assert stored_views(bakery)["fed"]["sql"] == FED


def released_revise(store, who, change):
    """The revise ``who`` sends after reading the manifest page, with ``change`` applied to the frontmatter it read."""
    page = on_page(store, who, "get")
    front = json.loads(json.dumps(page["frontmatter"]))
    change(front)
    text = "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n" + (page.get("body") or "")
    guards = call(store, who, action="inspect", collection=BATCHES)["lifecycle_guards"]
    return call(store, who, action="revise", collection=BATCHES, manifest_text=text, why="revise", **guards)


def partial_writer(bakery, tmp_path, monkeypatch):
    """A writer of Batches from whom Sites, which `fed` reads, is withheld."""
    save(bakery, "yield", YIELD)
    save(bakery, "fed", FED)
    bakery.reconcile_views()
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    return _record_writer(bakery, tmp_path, monkeypatch)


@pytest.mark.parametrize("change", [
    lambda front: front["views"].update(fed={"sql": YIELD, "description": "the fed formula",
                                             "reads": {BATCHES: ["code", "flour", "salt"]}}),
    lambda front: front["views"].pop("fed"),
    lambda front: front["views"].update(old_fed=front["views"].pop("fed")),
], ids=["altered", "removed", "renamed"])
def test_a_partial_writer_cannot_revise_a_view_whose_statement_it_cannot_see(bakery, tmp_path, monkeypatch, change):
    """A whole-manifest revise is a second way to replace a view; it must refuse as save_view does, naming nothing
    the writer cannot read, or a writer erases a statement it never saw."""
    author = partial_writer(bakery, tmp_path, monkeypatch)
    before = stored_views(bakery)

    error = refused(released_revise, bakery, author, change)

    assert error["code"] == "SAVED_VIEW_NOT_FOUND" and error["field"] == "views.fed"
    assert SITES not in json.dumps(error) and "JOIN" not in json.dumps(error)
    assert stored_views(bakery) == before


def test_a_revise_sent_from_a_partial_writers_page_read_keeps_the_view_it_cannot_see(bakery, tmp_path, monkeypatch):
    """The page read lacks the view's statement and read set, so the revise must carry the stored view forward
    rather than drop it, refuse the parse, or store the description alone."""
    author = partial_writer(bakery, tmp_path, monkeypatch)
    stored = vault.parse_frontmatter(bakery.manifest_text(BATCHES)[1])[0]["views"]["fed"]
    written = json.dumps(stored, ensure_ascii=False)
    assert written in bakery.manifest_text(BATCHES)[1]

    released_revise(bakery, author, lambda front: front["item_schema"]["fields"].update(colour={"type": "string"}))

    manifest, text = bakery.manifest_text(BATCHES)
    assert "colour" in manifest.schema.fields
    assert written in text


def test_a_partial_writers_revise_keeps_a_view_whose_description_links_a_page_it_cannot_see(
    bakery, tmp_path, monkeypatch
):
    """The page read puts the marker over that link, so the revise must take the marked description as the view read."""
    author = partial_writer(bakery, tmp_path, monkeypatch)
    page = bakery.root / "Knowledge Base/Records/Sites/quiet-field.md"
    page.write_text("---\ntype: note\n---\nWithheld.\n", encoding="utf-8")
    stored = vault.parse_frontmatter(bakery.manifest_text(BATCHES)[1])[0]["views"]["fed"]
    plant(bakery, fed={**stored, "description": "fed from [[quiet-field]]"})
    bakery.reconcile_views()
    assert on_page(bakery, author, "get")["frontmatter"]["views"]["fed"] == {"description": "fed from [unavailable]"}

    released_revise(bakery, author, lambda front: front["item_schema"]["fields"].update(colour={"type": "string"}))

    manifest, text = bakery.manifest_text(BATCHES)
    assert "colour" in manifest.schema.fields and "fed from [[quiet-field]]" in text


def test_a_partial_writer_learns_only_that_a_view_it_cannot_read_needs_a_removed_field(bakery, tmp_path, monkeypatch):
    """`fed` alone reads `site`. Removing it must be refused, but a reply naming `fed` or `site` tells the writer
    which withheld statement reads which field."""
    author = partial_writer(bakery, tmp_path, monkeypatch)
    before = stored_views(bakery)

    error = refused(released_revise, bakery, author, lambda front: front["item_schema"]["fields"].pop("site"))

    assert error["code"] == "SAVED_VIEW_IN_USE" and "cannot read" in error["message"]
    shown = json.dumps({key: value for key, value in error.items() if key not in ("request_id", "receipt_id")})
    assert [word for word in ("fed", "site", SITES) if word in shown.lower()] == []
    assert stored_views(bakery) == before


def test_a_replaced_view_runs_its_new_body_in_the_next_call(bakery):
    """No resolution may outlive a call, so a revise of the view shows in the very next statement."""
    save(bakery, "yield", YIELD)
    assert select(bakery, 'SELECT * FROM "yield@Batches"')["rows"][0] == ["b1", 2.0]
    replaced = save(bakery, "yield", YIELD.replace("salt / flour", "flour / salt"))
    assert replaced["view"]["replaced"] is True
    assert select(bakery, 'SELECT * FROM "yield@Batches"')["rows"][0] == ["b1", 5000.0]


@pytest.mark.parametrize("change", ["remove", "retype"])
def test_a_revise_is_refused_for_a_column_its_view_reads(bakery, change):
    """A revise must not break a view of the same collection silently; the refusal names the view."""
    save(bakery, "yield", YIELD)
    text = bakery.manifest_text(BATCHES)[1]
    salt = "    salt: {type: number}\n"
    with pytest.raises(Exception) as error:
        revise(bakery, BATCHES, text.replace(salt, "" if change == "remove" else "    salt: {type: string}\n"))
    assert error.value.code == "SAVED_VIEW_IN_USE" and "yield" in error.value.reason
    assert error.value.details["views"] == ["yield"]


def test_a_deleted_collection_makes_a_view_stale_only_to_the_whole_vault_reader(bakery, tmp_path, monkeypatch):
    """The owner must learn the view broke and why; a caller Sites was withheld from must learn nothing."""
    save(bakery, "fed", FED)
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    bakery.connection.execute("PRAGMA foreign_keys=OFF")
    bakery.connection.execute("DELETE FROM collections WHERE collection_id=?", (SITES,))
    bakery.connection.commit()
    stale = refused(select, bakery, 'SELECT * FROM "fed@Batches"')
    assert stale["code"] == "SAVED_VIEW_STALE" and f"ref:{SITES}" in stale["repair"]
    withheld = refused(select, bakery, f'SELECT * FROM "fed@ref:{BATCHES}"', author)
    missing = refused(select, bakery, f'SELECT * FROM "gone@ref:{BATCHES}"', author)
    assert withheld == json.loads(json.dumps(missing).replace("gone@", "fed@"))


def test_saved_sql_views_follow_the_sql_setting_and_json_views_do_not(bakery, sql_config):
    """With SQL off, a save and a run get governed SQL's own reply; a JSON view still runs."""
    save(bakery, "yield", YIELD)
    text = bakery.manifest_text(BATCHES)[1]
    revise(bakery, BATCHES, text.replace('views: {"yield"', 'views: {"codes": {"query": {"columns": ["code"]}}, "yield"'))
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    for error in (refused(save, bakery, "other", YIELD),
                  refused(call, bakery, action="query", collection="Batches", view="yield")):
        assert error["code"] == "QUERY_UNAVAILABLE" and "collections.sql_queries" in json.dumps(error)
    codes = call(bakery, action="query", collection="Batches", view="codes")
    assert sorted(item["code"] for item in codes["rows"]) == ["b1", "b2"]


@pytest.mark.parametrize("level", ["advisory", "off"])
def test_an_unasked_save_follows_the_capture_setting_and_hands_back_the_view(bakery, level):
    """A view the agent saves unasked is unasked capture: outside silent capture it is proposed, never written."""
    envelope.set_disposition("proactive_capture", level)
    error = refused(call, bakery, action="save_view", collection=BATCHES, name="yield", sql=YIELD,
                    description="the yield formula", automatic=True)
    assert error["code"] == "AUTOMATIC_VIEW_REFUSED" and error["disposition"] == level
    assert error["proposal"] == {"collection": BATCHES, "view": {
        "name": "yield", "sql": YIELD, "description": "the yield formula"}}
    assert ("only if the user asked for it" if level == "off" else "after they confirm") in error["message"]
    assert stored_views(bakery) == {}
    # What the user confirms is the same save without `automatic`.
    assert call(bakery, **error["retry_call"])["view"]["name"] == "yield"
    assert list(stored_views(bakery)) == ["yield"]


def test_an_unasked_save_under_silent_capture_is_saved(bakery):
    envelope.set_disposition("proactive_capture", "silent")
    call(bakery, action="save_view", collection=BATCHES, name="yield", sql=YIELD, description="the yield formula",
         automatic=True)
    assert list(stored_views(bakery)) == ["yield"]


def test_the_thirty_third_view_is_refused(bakery):
    """A collection holds at most 32 saved views, so the save that would add one more is refused."""
    plant(bakery, **{f"v{index}": {"sql": "SELECT 1 AS one", "description": "", "reads": {}} for index in range(32)})
    error = refused(save, bakery, "v32", "SELECT 1 AS one")
    assert error["code"] == "INVALID_SAVED_VIEW" and len(stored_views(bakery)) == 32
    assert save(bakery, "v31", "SELECT 2 AS two")["view"]["replaced"] is True


def test_a_title_with_an_at_sign_names_no_relation_but_its_alias_does(store):
    """A name with @ is only ever a view, so the collection stays reachable by its alias alone."""
    create(store, ODD, collection_text(ODD, "Odd@Title", "code", "    code: {type: string, required: true}\n"),
           "Odd")
    row(store, ODD, B1, {"code": "x"})
    error = refused(select, store, 'SELECT count(*) FROM "Odd@Title"')
    assert error["code"] == "QUERY_SQL_INVALID" and error["allowed"] == []
    assert select(store, f'SELECT count(*) FROM "ref:{ODD}"')["rows"] == [[1]]


def test_a_read_set_naming_a_withheld_field_reads_alike_whether_the_field_exists(bakery, tmp_path, monkeypatch):
    """Staleness is checked against the whole stored manifest, so a read set naming a field of a withheld collection
    would tell a caller whether that field exists. Both views must read as one that does not exist, before any check."""
    body = f'SELECT code FROM "ref:{BATCHES}"'
    plant(bakery, held={"sql": body, "description": "", "reads": {BATCHES: ["code"], SITES: ["name"]}},
          absent={"sql": body, "description": "", "reads": {BATCHES: ["code"], SITES: ["nickname"]}})
    write_scope(bakery.root, paths="Records/Sites/**")
    write_rule(bakery.root, ceiling=0)
    author = _record_writer(bakery, tmp_path, monkeypatch)
    missing = refused(select, bakery, f'SELECT * FROM "gone@ref:{BATCHES}"', author)
    for name in ("held", "absent"):
        reply = refused(select, bakery, f'SELECT * FROM "{name}@ref:{BATCHES}"', author)
        assert reply == json.loads(json.dumps(missing).replace("gone@", f"{name}@"))


#: A SQL view whose read set no save computed: it names a column of Sites that its statement never reads.
PLANTED = {"sql": f'SELECT code FROM "ref:{BATCHES}"', "description": "planted", "reads": {BATCHES: ["code"],
                                                                                            SITES: ["name"]}}
ODD_PAGE = "Knowledge Base/Records/Odd/_collection.md"
UNSAVED = {
    "added": lambda views: views.update(planted=PLANTED),
    "statement": lambda views: views["yield"].update(sql=YIELD.replace("salt / flour", "flour / salt")),
    "read set": lambda views: views["yield"].update(reads={BATCHES: ["code"]}),
}


def owner_views(store, change):
    """The Batches views and manifest text its owner reads, with ``change`` applied to the views."""
    text = store.manifest_text(BATCHES)[1]
    stored = vault.parse_frontmatter(text)[0]["views"]
    views = json.loads(json.dumps(stored))
    change(views)
    for name, entry in views.items():
        if entry != stored.get(name):
            text = automatic_collection.with_entry(text, "views", name, entry, "the saved view")
    return views, text


def odd_text(views):
    return collection_text(ODD, "Odd", "code", FIELDS, extra=f"views: {json.dumps(views)}\n")


WRITES = {
    "revise": lambda store, views, text: call(
        store, action="revise", collection=BATCHES, manifest_text=text, why="probe",
        **call(store, action="inspect", collection=BATCHES)["lifecycle_guards"]),
    "validate": lambda store, views, text: call(store, action="validate", collection=BATCHES, manifest_text=text),
    "field edit": lambda store, views, text: on_page(store, OWNER, "edit", why="probe", field="views", value=views),
    "page write": lambda store, views, text: on_page(store, OWNER, "create_file", content=text, overwrite=True),
}


@pytest.mark.parametrize("change", UNSAVED, ids=list(UNSAVED))
@pytest.mark.parametrize("write", WRITES, ids=list(WRITES))
def test_only_save_view_writes_a_statement_or_a_read_set(bakery, write, change):
    """A read set decides who sees a statement and what goes stale, so only the save that compiled the statement may
    write one: every other write that adds a SQL view or changes its sql or reads is refused, naming the save."""
    save(bakery, "yield", YIELD)
    bakery.reconcile_views()
    before = stored_views(bakery)
    views, text = owner_views(bakery, UNSAVED[change])

    error = refused(WRITES[write], bakery, views, text)

    assert error["code"] == "INVALID_SAVED_VIEW" and "records.save_view" in json.dumps(error)
    assert error.get("field", error.get("details", {}).get("field")) in ("views.planted", "views.yield")
    assert stored_views(bakery) == before


@pytest.mark.parametrize("write", ["validate", "create", "page"])
def test_a_new_manifest_holds_no_sql_view_it_did_not_save(bakery, write):
    """A create or a new manifest page is a write too: the view it brings would run with a read set no save computed."""
    text = odd_text({"planted": PLANTED})
    if write == "validate":
        error = refused(call, bakery, action="validate", manifest_path=ODD_PAGE, manifest_text=text)
    elif write == "create":
        # The store's create, which every surface's create reaches.
        with pytest.raises(CollectionError) as raised:
            create(bakery, ODD, text, "Odd")
        error = {"code": raised.value.code, "message": raised.value.reason, **raised.value.details}
    else:
        error = refused(_new_page, bakery, text)
    assert error["code"] == "INVALID_SAVED_VIEW" and "records.save_view" in json.dumps(error)
    assert error.get("field", error.get("details", {}).get("field")) == "views.planted"


def _new_page(store, text):
    command = next(command for command in commands.COMMANDS if command.name == "create_file")
    with request_scope(OWNER), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, path=ODD_PAGE, content=text)


def test_a_write_keeps_a_saved_view_and_changes_its_description(bakery):
    """Carrying a view unchanged, or changing only what it says it reports, writes no statement or read set."""
    save(bakery, "yield", YIELD)
    _views, text = owner_views(bakery, lambda views: views["yield"].update(description="salt as a share of flour"))
    call(bakery, action="revise", collection=BATCHES, manifest_text=text, why="describe",
         **call(bakery, action="inspect", collection=BATCHES)["lifecycle_guards"])
    with bakery.read_collection(BATCHES) as manifest:
        assert manifest.sql_views["yield"]["description"] == "salt as a share of flour"
    assert stored_views(bakery)["yield"]["sql"] == YIELD


@pytest.mark.parametrize("name", ["_collection.md", "_Collection.md", "_COLLECTION.MD"])
def test_a_manifest_named_in_any_case_withholds_its_saved_views(name):
    # A case-insensitive vault (Windows, macOS) opens the manifest under any spelling of its name; each must withhold.
    from evermatter.query_engine import sql_views

    assert sql_views.on_manifest(f"Records/Batches/{name}")
    assert not sql_views.on_manifest("Records/Batches/notes.md")


def test_a_plain_notes_views_field_is_its_own_to_edit(bakery):
    """Defect: the saved-view checks read the `views` of any page, so a note that lists the boards it tracks, each
    with the query behind it, could not change a query in a field edit: only records.save_view could write one."""
    note = "Knowledge Base/Notes/Boards.md"
    content = "---\ntype: note\nviews:\n  weekly: {sql: SELECT 1, description: the weekly board}\n---\n\nBoards.\n"
    with request_scope(OWNER), preview_store(bakery.root, bakery.handle):
        commands.op_create_file(bakery.root, note, content)
    changed = {"weekly": {"sql": "SELECT 2", "description": "the weekly board"}, "daily": {"sql": "SELECT 3"}}

    command = next(command for command in commands.COMMANDS if command.name == "edit")
    with request_scope(OWNER), preview_store(bakery.root, bakery.handle):
        invoke_command(command, bakery.root, path=note, field="views", value=changed, why="new boards")

    assert vault.parse_frontmatter((bakery.root / note).read_text())[0]["views"] == changed


LEDGER = "Knowledge Base/Records/Ledger/_collection.md"


def ledger_text(views=None):
    """A file collection: its rows live in item pages, so no SQL statement ever runs over it."""
    extra = "" if views is None else f"views: {json.dumps(views)}\n"
    return collection_text(ODD, "Ledger", "code", FIELDS, extra=extra).replace(
        "view_mode: summary\n", "").replace("strategy: sqlite", "strategy: markdown-items")


def file_call(root, **arguments):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(OWNER):
        return invoke_command(command, root, **arguments)


def exported_views(store, who):
    """The SQL views and the text of the pack ``who`` exports of Batches, accepting whatever it lists."""
    selection = {"version": "1.0.0", "title": "Bakery", "description": "Batches and their formulas.",
                 "collections": [PAGE]}
    with request_scope(who), preview_store(store.root, store.handle):
        result = commands.op_manage_packs(store.root, "export", pack="bakery", selection=selection)
        if not result["refused"] and not result["written"]:
            result = commands.op_manage_packs(store.root, "export", pack="bakery", selection=selection,
                                              accept=[item["id"] for item in result["listed"]])
    assert result["written"], result
    from evermatter.domain_packs import format as pack_format

    pack = pack_format.read_zip((store.root / result["path"]).read_bytes())
    text = b"".join(pack.files.values()).decode()
    [part] = [data for name, data in pack.files.items() if name.startswith("collections/")]
    views = (vault.parse_frontmatter(part.decode())[0] or {}).get("views") or {}
    return {name: view for name, view in views.items() if sql_views.is_sql_view(view)}, text


@pytest.mark.parametrize("withheld", [True, False], ids=["sites-withheld-from-what-the-owner-exports", "nothing-withheld"])
def test_a_pack_export_carries_no_sql_view_whoever_exports(bakery, withheld):
    """Defect: export wrote the stored manifest, so a pack of Batches carried `fed`'s statement with the Sites id and
    columns it reads, though a release rule kept Sites out of anything the owner exports. A pack never installs a
    SQL view, so no export carries one. Only a caller from whom nothing is withheld exports (PACK_OWNER_ONLY)."""
    save(bakery, "yield", YIELD)
    save(bakery, "fed", FED)
    bakery.reconcile_views()
    if withheld:
        write_scope(bakery.root, paths="Records/Sites/**")
        write_rule(bakery.root, ceiling=0, audience="owner")
        with request_scope(OWNER):
            assert egress.release_level_for(bakery.root, "Knowledge Base/Records/Sites/_collection.md", record=False) == 0
    views, text = exported_views(bakery, OWNER)
    assert views == {} and SITES not in text and "North" not in text
    assert "SELECT" not in text and "the yield formula" not in text


@pytest.mark.parametrize("write", ["revise", "validate", "create"])
def test_a_file_collection_takes_no_sql_view(tmp_path, write):
    """Governed SQL reads only store collections and save_view saves only there, so a file collection's write that
    brings a SQL view is refused rather than stored with a read set no save computed."""
    root = tmp_path / "files"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    planted = ledger_text({"planted": PLANTED})
    if write == "create":
        error = refused(file_call, root, action="create", manifest_path=LEDGER, manifest_text=planted, why="probe")
    else:
        file_call(root, action="create", manifest_path=LEDGER, manifest_text=ledger_text(), why="declare")
        guards = file_call(root, action="inspect", collection=ODD)["lifecycle_guards"]
        extra = {"why": "probe", **guards} if write == "revise" else {}
        error = refused(file_call, root, action=write, collection=ODD, manifest_text=planted, **extra)
    assert error["code"] == "INVALID_SAVED_VIEW" and error["field"] == "views.planted"
    assert "store" in error["message"]


# --- recall serves each saved view and each unit beside the rows they read --------------------------------------

WEIGHED = FIELDS.replace("flour: {type: number}", "flour: {type: number, unit: gram}")


def recalled(store, monkeypatch, who=OWNER):
    """The `records` block that recall serves ``who`` for a turn that names Batches exactly."""
    monkeypatch.setattr(connection, "store_path", lambda root: store.handle.path)
    lead = {"kind": "collection", "collection_profile": "records", "title": "Batches", "path": PAGE,
            "ref": f"exomem://memory/{BATCHES}", "match": "resolved", "evidence": ["exact_alias"]}
    packet = {"turn_slice": {"items": [lead]}, "budget": {"limit_chars": 6000, "used_chars": 0}}
    with request_scope(who):
        records_digest.for_packet(store.root, packet)
    return packet["records"]


def hook():
    """The hook as Claude Code runs it: a standalone script, loaded from the file the plugin ships."""
    spec = importlib.util.spec_from_file_location(
        "evermatter_retrieve_nudge_saved_views_under_test",
        Path(records_digest.__file__).parent / "_hooks/evermatter_retrieve_nudge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_recall_serves_each_saved_view_with_the_call_that_runs_it_and_the_unit_of_each_value(
        store, monkeypatch, sql_config):
    """Defect: a later session got the rows alone, so it computed a saved formula again by hand or guessed the unit."""
    create(store, BATCHES, collection_text(BATCHES, "Batches", "code", WEIGHED), "Batches")
    for key, item in BATCH_ROWS.items():
        row(store, BATCHES, key, item)
    save(store, "yield", YIELD)
    block = recalled(store, monkeypatch)
    [entry] = block["entries"]
    assert entry["state"] == "ready" and entry["rows"] and entry["units"] == {"flour": "g"}
    [view] = entry["views"]
    assert (view["name"], view["description"]) == ("yield", "the yield formula") and "yield" in entry["summary"]
    # The call that recall names runs the view, for the collection the entry reads.
    assert PAGE in view["call"] and "'yield'" in view["call"]
    ran = call(store, action="query", collection=PAGE, view="yield")
    assert ran["rows"] == [[item["code"], 100.0 * item["salt"] / item["flour"]] for item in BATCH_ROWS.values()]
    # A hook-served agent sees only the rendered line, so it carries the views and the units too.
    [line] = hook()._format_records_block(block, 6000).splitlines()
    assert f'Saved views: yield ("the yield formula"): {view["call"]}' in line and "Units: flour g." in line
    # With the SQL mode off the call would be refused, so recall names no view.
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    [entry] = recalled(store, monkeypatch)["entries"]
    assert entry["rows"] and "views" not in entry and entry["units"] == {"flour": "g"}


def test_recall_lists_only_the_views_whose_statement_the_caller_may_see(bakery, tmp_path, monkeypatch):
    """A view that reads a collection withheld from the caller runs as one that does not exist, so recall never names it."""
    author = partial_writer(bakery, tmp_path, monkeypatch)
    [entry] = recalled(bakery, monkeypatch, author)["entries"]
    assert entry["rows"] and [view["name"] for view in entry["views"]] == ["yield"]
    assert not {"fed", SITES, "Sites"} & set(json.dumps(entry).replace('"', " ").split())
    [entry] = recalled(bakery, monkeypatch)["entries"]
    assert [view["name"] for view in entry["views"]] == ["yield", "fed"]


@pytest.mark.parametrize("lost", ["collection", "saved view"])
def test_recall_never_offers_a_saved_view_that_no_longer_runs(bakery, monkeypatch, lost):
    """Defect: recall offered a view whose read collection or saved view was gone, so the agent ran it, was refused,
    and computed the figure by hand anyway."""
    save(bakery, "yield", YIELD)
    if lost == "collection":
        save(bakery, "broken", FED)
        bakery.connection.execute("PRAGMA foreign_keys=OFF")
        bakery.connection.execute("DELETE FROM collections WHERE collection_id=?", (SITES,))
        bakery.connection.commit()
    else:
        call(bakery, action="save_view", collection=SITES, name="heavy", description="the salty batches",
             sql=f'SELECT code FROM "ref:{BATCHES}" WHERE salt > 15')
        save(bakery, "broken", f'SELECT * FROM "heavy@ref:{SITES}"')
        revise(bakery, SITES, sites_text())
    assert refused(select, bakery, 'SELECT * FROM "broken@Batches"')["code"] == "SAVED_VIEW_STALE"

    [entry] = recalled(bakery, monkeypatch)["entries"]

    assert entry["rows"] and [view["name"] for view in entry["views"]] == ["yield"] and "views_left" not in entry
    assert "broken" not in entry["summary"]


def test_a_ledger_tally_names_the_unit_of_its_sums_and_the_views_over_its_rows(store, monkeypatch, corpus_cache_on):
    """The ledger serves sums and newest rows of a collection, so it is one more path that must carry both."""
    ledgers.build(store, monkeypatch, fields=ledgers.FIELDS.replace("amount: {type: integer,",
                                                                    "amount: {type: integer, unit: hour,"))
    call(store, action="save_view", collection=ledgers.LEDGER, name="minutes",
         sql=f'SELECT label, amount * 60 AS minutes FROM "ref:{ledgers.LEDGER}"', description="each entry in minutes")
    block = _activate(store.root, turn=ledgers.TURN)["subject_records"]
    [entry] = block["entries"]
    assert entry["units"] == {"amount": "h"} and entry["summary"].startswith("Mara Quillon in Tab: amount sums to 80 h ")
    [view] = entry["views"]
    assert view["name"] == "minutes" and "'minutes'" in view["call"] and entry["collection"]["ref"] in view["call"]
    ran = call(store, action="query", collection=entry["collection"]["ref"], view="minutes")
    assert sorted(ran["rows"]) == sorted([label, amount * 60 if amount is not None else None]
                                         for label, _, amount, *_ in ledgers.ROWS)
    [line] = hook()._format_subject_records_block(block, 6000).splitlines()
    assert f'Saved views: minutes ("each entry in minutes"): {view["call"]}' in line and "Units: amount h." in line


def test_recall_serves_the_unit_of_each_value_of_a_file_collection(tmp_path, monkeypatch):
    """A file collection's rows reach recall through another read, which must carry the units as well."""
    root = tmp_path / "files"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    text = ledger_text().replace("    site: {type: string}\n", "    site: {type: string}\n    day: {type: date}\n")
    file_call(root, action="create", manifest_path=LEDGER, why="declare",
              manifest_text=text.replace("flour: {type: number}", "flour: {type: number, unit: gram}"))
    file_call(root, action="append", collection=ODD, why="record",
              item={"code": "b1", "flour": 500, "salt": 10, "day": "2026-11-01"})
    lead = {"kind": "collection", "collection_profile": "records", "title": "Ledger", "path": LEDGER,
            "ref": f"exomem://memory/{ODD}", "match": "resolved", "evidence": ["exact_alias"]}
    packet = {"turn_slice": {"items": [lead]}, "budget": {"limit_chars": 6000, "used_chars": 0}}
    with request_scope(OWNER):
        records_digest.for_packet(root, packet)
    [entry] = packet["records"]["entries"]
    assert entry["rows"][0]["values"]["flour"] == 500 and entry["units"] == {"flour": "g"} and "views" not in entry


#: A description at the length recall keeps: five such views weigh more than the block's room for one collection.
LONG = ("the share of salt in each batch as a percentage of its flour, rounded to one decimal place for the weekly bake "
        "review; a batch with no flour reads as unknown, and a batch still proving counts as not baked")[:200]


def test_five_saved_views_with_long_descriptions_never_crowd_the_rows_out_of_recall(
        store, monkeypatch, corpus_cache_on, sql_config):
    """Defect: five saved views took the room of the collection's rows, so recall served a header with neither."""
    monkeypatch.setattr(connection, "store_path", lambda root: store.handle.path)
    create(store, BATCHES, collection_text(BATCHES, "Batches", "code", WEIGHED), "Batches")
    for key, item in BATCH_ROWS.items():
        row(store, BATCHES, key, item)
    names = [f"yield_{number}" for number in range(5)]
    for name in names:
        call(store, action="save_view", collection=BATCHES, name=name, sql=YIELD, description=LONG)
    # The manifest page a vault holds for the collection, which the turn's title resolves to.
    (store.root / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (store.root / PAGE).write_text(collection_text(BATCHES, "Batches", "code", WEIGHED), encoding="utf-8")
    _built(store.root).close()
    block = _activate(store.root, turn="How are the Batches?")["records"]
    [entry] = block["entries"]
    assert entry["state"] == "ready" and {row["key"] for row in entry["rows"]} == {"b1", "b2"}
    assert [view["name"] for view in entry["views"]] == names and "'yield_0'" in entry["views"][0]["call"]
    [line] = hook()._format_records_block(block, 6000).splitlines()
    assert "Rows, newest first" in line and all(name in line for name in names)
    # In a block too small for both, the rows stay exactly what they are with no saved view at all.
    _override(store.root, {"schema_version": 1, "budgets": {"records_max_chars": 900}})
    [viewed] = _activate(store.root, turn="How are the Batches?")["records"]["entries"]
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    [plain] = _activate(store.root, turn="How are the Batches?")["records"]["entries"]
    assert "views" not in plain and viewed["rows"] and viewed["rows"] == plain["rows"]
    assert viewed.get("views") or viewed.get("views_left") == len(names)


def three_viewed_collections(store, monkeypatch):
    """Batches, Sites and Odd, each with rows and one saved view, `tally`; returns the read of the `records` block
    that recall serves a turn naming all three."""
    monkeypatch.setattr(connection, "store_path", lambda root: store.handle.path)
    named = {BATCHES: "Batches", SITES: "Sites", ODD: "Odd"}
    create(store, BATCHES, collection_text(BATCHES, "Batches", "code", WEIGHED), "Batches")
    create(store, SITES, sites_text(), "Sites")
    create(store, ODD, collection_text(ODD, "Odd", "code", FIELDS), "Odd")
    for key, item in BATCH_ROWS.items():
        row(store, BATCHES, key, item)
        row(store, ODD, key, item)
    row(store, SITES, NORTH, {"code": "North-Field", "name": "North field"})
    for collection in named:
        call(store, action="save_view", collection=collection, name="tally", description=LONG,
             sql=f'SELECT count(*) AS n FROM "ref:{collection}"')

    def rows():
        leads = [{"kind": "collection", "collection_profile": "records", "title": title,
                  "path": f"Knowledge Base/Records/{title}/_collection.md", "ref": f"exomem://memory/{collection}",
                  "match": "resolved", "evidence": ["exact_alias"]} for collection, title in named.items()]
        packet = {"turn_slice": {"items": leads}, "budget": {"limit_chars": 6000, "used_chars": 0}}
        with request_scope(OWNER):
            records_digest.for_packet(store.root, packet)
        return packet["records"]

    return rows


def test_saved_views_on_several_collections_never_cost_another_collections_rows(store, monkeypatch, sql_config):
    """Defect: one saved view on each of three collections a turn named took every row from the first, the lead."""
    rows = three_viewed_collections(store, monkeypatch)
    block = rows()
    viewed = [(entry["state"], entry.get("rows")) for entry in block["entries"]]
    # An entry with no room to name its view still counts it, so the agent never reads "no calculation saved".
    assert all(entry.get("views") or entry.get("views_left") == 1 for entry in block["entries"])
    line = hook()._format_records_block(block, 6000)
    assert "1 saved view not shown." in line or "Saved views: tally" in line
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    plain = rows()["entries"]
    assert viewed == [(entry["state"], entry.get("rows")) for entry in plain] and viewed[0][1]
    assert not any("views_left" in entry or "views" in entry for entry in plain)


def test_a_collection_recall_has_no_room_for_still_counts_its_saved_view(store, monkeypatch, sql_config):
    """Defect: a collection that recall had no room for, even by its header, became a stub that counted no saved
    view, so a later session read it as one with none and computed the view's figure again."""
    rows = three_viewed_collections(store, monkeypatch)
    stubs = []
    # From a block that holds little more than its frame to one that holds every header: every entry counts its view.
    for room in range(200, 1400, 40):
        _override(store.root, {"schema_version": 1, "budgets": {"records_max_chars": room}})
        entries = rows()["entries"]
        assert all(entry.get("views") or entry.get("views_left") == 1 for entry in entries), (room, entries)
        stubs += [entry for entry in entries if entry["state"] == "no_room"]
    assert stubs
    assert "1 saved view not shown." in hook()._format_records_block({"entries": stubs[:1], "omitted": 1}, 6000)


def test_a_ledger_with_no_room_for_its_numbers_still_counts_its_saved_view(store, monkeypatch, corpus_cache_on):
    """Defect: a ledger entry with no room for its numbers became a stub that counted no saved view."""
    ledgers.build(store, monkeypatch)
    call(store, action="save_view", collection=ledgers.LEDGER, name="minutes", description="each entry in minutes",
         sql=f'SELECT label, amount * 60 AS minutes FROM "ref:{ledgers.LEDGER}"')
    packet = {"budget": {"limit_chars": 20_000, "used_chars": 19_600}}
    with request_scope(OWNER):
        subject_records.for_packet(store.root, packet, ledgers.TURN, [
            {"ref": ledgers.MARA_REF, "title": "Mara Quillon", "evidence": ["exact_alias"]}])
    [stub] = packet["subject_records"]["entries"]
    assert stub["state"] == "omitted" and stub["views_left"] == 1
    [line] = hook()._format_subject_records_block(packet["subject_records"], 6000).splitlines()
    assert "1 saved view not shown." in line


def test_a_ledger_that_drops_its_newest_rows_drops_the_units_only_they_served(store, monkeypatch, corpus_cache_on):
    """Defect: a ledger short of room dropped its newest rows and kept the unit of a field only they carried, so the
    reply named a unit that none of its values was read in."""
    fields = ledgers.FIELDS.replace("amount: {type: integer,", "amount: {type: integer, unit: hour,") + (
        "    pause: {type: number, unit: minute}\n")
    ledgers.build(store, monkeypatch, rows=(), ready=False, fields=fields,
                  subject=ledgers.SUBJECT.replace("show: [note]}", "show: [note, pause], recent: 10}"))
    with request_scope(OWNER):
        for number in range(1, 11):
            store.append_record(ledgers.LEDGER, item_key=ledgers.key(f"r{number}"), why="record", item={
                "label": f"r{number}", "person": ledgers.MARA_REF, "amount": 10, "status": "settled",
                "day": f"2026-10-{number:02}", "note": "x" * 400, "pause": 15})
    ledgers._ready(store, ledgers.LEDGER)
    ledgers.publish(store.root)

    [entry] = _activate(store.root, turn=ledgers.TURN)["subject_records"]["entries"]

    assert entry["total"] == {"sum": 100, "rows": 10} and "newest" not in entry
    assert entry["units"] == {"amount": "h"} and "unresolved_units" not in entry


def test_saved_views_never_cost_a_second_ledger_entry_its_newest_rows(store, monkeypatch, corpus_cache_on, sql_config):
    """The ledger places its entries one after another, so a first entry's views must not take a later one's rows."""
    ledgers.build(store, monkeypatch)
    for number in range(5):
        call(store, action="save_view", collection=ledgers.LEDGER, name=f"minutes_{number}", description=LONG,
             sql=f'SELECT label, amount * 60 AS minutes FROM "ref:{ledgers.LEDGER}"')

    def newest():
        block = _activate(store.root, turn="what do Mara and Ivel owe me", max_chars=6000)["subject_records"]
        return block["entries"]

    entries = newest()
    viewed = [(entry["state"], entry.get("newest")) for entry in entries]
    assert all(entry.get("views") or entry.get("views_left") == 5 for entry in entries)
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    assert len(viewed) == 2 and viewed == [(entry["state"], entry.get("newest")) for entry in newest()] and viewed[1][1]


def test_five_saved_views_with_long_descriptions_never_crowd_the_newest_rows_out_of_a_ledger(
        store, monkeypatch, corpus_cache_on):
    """Defect: a ledger short of room dropped its newest rows and kept five long view descriptions."""
    ledgers.build(store, monkeypatch, fields=ledgers.FIELDS.replace("amount: {type: integer,",
                                                                    "amount: {type: integer, unit: hour,"))
    names = [f"minutes_{number}" for number in range(5)]
    for name in names:
        call(store, action="save_view", collection=ledgers.LEDGER, name=name, description=LONG,
             sql=f'SELECT label, amount * 60 AS minutes FROM "ref:{ledgers.LEDGER}"')
    # Room for the newest rows with their ages and ids, and for all five descriptions beside them.
    block = _activate(store.root, turn=ledgers.TURN, max_chars=5000)["subject_records"]
    [entry] = block["entries"]
    assert entry["state"] == "ready" and [row["values"]["note"] for row in entry["newest"]] == [
        "train tickets", "amount to confirm", "lunch"]
    assert [view["name"] for view in entry["views"]] == names and "'minutes_0'" in entry["views"][0]["call"]
    [line] = hook()._format_subject_records_block(block, 6000).splitlines()
    assert all(name in line for name in names) and "2026-11-20" in line
