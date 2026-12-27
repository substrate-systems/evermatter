"""Governed SQL over copies of the caller's collections (OpenSpec add-governed-sql-queries).

Every case calls the dispatcher that MCP, REST and the CLI share, with the store preview bound, so a
statement travels the agent's route: argument validation, the store dispatch, the catalogue, discovery,
admission, the copy and the sandbox. Answers are compared with a reference that Python computes from the
rows the fixture wrote, never with another SQL engine's answer.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest
from test_collection_rollups import manifest
from test_collection_row_reference_queries import FIELDS, K1, K2, K3
from test_collection_row_reference_queries import world as world  # noqa: F401
from test_collection_row_references import (
    DIARY,
    NORTH,
    SITES,
    SKILLS,
    YARD,
    create,
    diary_text,
    row,
    sites_text,
    skills_text,
)
from test_collection_store_derived import derived as derived  # noqa: F401
from test_collection_store_service import _coordinator_unreachable
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_writer import CID, manifest_path
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope

from evermatter import commands
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection as store_connection
from evermatter.collection_store import field_admission, ownership, tokens, typed_storage
from evermatter.collection_store import runtime as store_runtime
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import (
    RequestPrincipal,
    normalize_audience,
    owner_principal,
    request_scope,
)
from evermatter.query_engine import governed_sql, runtime, sql_copy, sql_policy, sql_worker
from evermatter.writer_lease import LeaseCoordinatorClient, invoke_command

# The SQL mode refuses on a Python that cannot turn off SQLite's double-quoted strings, so nothing here can run.
pytestmark = pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
OWNER = owner_principal(surface="mcp")
DIARY_ROWS = {K1: {"title": "day one", "site": "North-Field", "hours": 3, "leave": True},
              K2: {"title": "day two", "site": "East-Gate", "hours": 6, "leave": False},
              K3: {"title": "day three", "hours": 1, "leave": True}}
SITE_ROWS = {NORTH: {"code": "North-Field", "name": "North field"}, YARD: {"code": "south-yard", "name": "South yard"}}
W1, W2, W3 = (f"00000000-0000-4000-8000-0000000000d{n}" for n in (1, 2, 3))
HIDDEN = "00000000-0000-4000-8000-0000000000d9"
WORK_ROWS = {W1: {"id": "w1", "amount": 9007199254740993, "share": 1.0, "site": "North-Field",
                  "start": "2026-03-01T10:00:00+02:00", "utc_offset": "+02:00"},
             W2: {"id": "w2", "amount": 3, "share": 0.5, "start": "2026-03-01T09:30:00Z", "utc_offset": "+00:00"},
             W3: {"id": "w3", "amount": 6, "share": 10**29, "start": "2026-03-02T01:00:00+02:00",
                  "utc_offset": "+02:00"}}


@pytest.fixture(autouse=True)
def owner():
    with request_scope(OWNER):
        yield


@pytest.fixture(autouse=True)
def sql_config(tmp_path, monkeypatch):
    """Use an explicit opt-in except when testing the setting itself."""
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
    return config


def sql(store, statement, who=OWNER, **query):
    """One SQL call through the dispatcher every surface shares."""
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(who), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, action="query",
                              query={"version": 1, "sql": statement, **query})


def refused(store, statement, who=OWNER, **query):
    with pytest.raises(OpError) as error:
        sql(store, statement, who, **query)
    return error.value.as_public_dict()


def test_a_join_through_a_reference_and_a_window_match_the_python_reference(world):
    """An inner join on ``site__ref`` and a running total over the joined rows, as the owner reads them."""
    result = sql(world, 'SELECT d.title, s.name, d.hours, sum(d.hours) OVER (ORDER BY d.title) AS running '
                        'FROM Diary AS d JOIN Sites AS s ON s.item_key = d.site__ref ORDER BY d.title')
    by_code = {site["code"]: site for site in SITE_ROWS.values()}
    joined = sorted((row["title"], by_code[row["site"]]["name"], row["hours"])
                    for row in DIARY_ROWS.values() if row.get("site") in by_code)
    running = [sum(hours for _, _, hours in joined[:end + 1]) for end in range(len(joined))]
    assert result["rows"] == [[*row, total] for row, total in zip(joined, running, strict=True)]
    assert [column["name"] for column in result["columns"]] == ["title", "name", "hours", "running"]
    assert [column["type"] for column in result["columns"]] == ["string", "string", "integer", "expression"]
    diary = next(source for source in result["sources"] if source["ref"] == f"ref:{DIARY}")
    # day two names a site no row has: the inner join drops it, and the copy counts it.
    assert diary["unresolved"] == {"site__ref": 1} and not result["has_more"]


def test_a_statement_over_a_hidden_collection_refuses_like_one_over_a_missing_collection(world):
    """A common table expression that reads a collection the caller cannot read, and a direct read of it."""
    write_scope(world.root, paths="Records/Sites/**")
    write_rule(world.root, ceiling=0)
    for template in ("WITH a AS (SELECT * FROM {}) SELECT count(*) FROM a", "SELECT code FROM {}"):
        hidden = refused(world, template.format("Sites"), _external())
        missing = refused(world, template.format("Nowhere"), _external())
        # The candidates rank the caller's own names against the misspelling, so only they may differ.
        assert ({**hidden, "allowed": []}, hidden["expected"]) == (
            json.loads(json.dumps({**missing, "allowed": []}).replace("Nowhere", "Sites")), "no such table: Sites")
        assert not {"code", "name", f"ref:{SITES}"} & set(hidden["allowed"])
    assert sql(world, "SELECT count(*) FROM Sites")["rows"] == [[2]]


def test_the_hidden_collection_was_readable_before_its_rule(world):
    """The twin above means something only if the other audience reads Sites until the rule hides it."""
    assert sql(world, "SELECT count(*) FROM Sites", _external())["rows"] == [[2]]
    write_scope(world.root, paths="Records/Sites/**")
    write_rule(world.root, ceiling=0)
    assert refused(world, "SELECT count(*) FROM Sites", _external())["code"] == "QUERY_SQL_INVALID"


def test_a_write_is_refused_by_name_and_changes_nothing(world):
    for statement, construct in (("DELETE FROM Diary", "DELETE"), ("PRAGMA table_info(Diary)", "PRAGMA"),
                                 ("SELECT load_extension('x')", "load_extension"),
                                 ("QUERY PLAN SELECT 1", "EXPLAIN")):
        error = refused(world, statement)
        assert (error["code"], error["at"]) == ("QUERY_UNSUPPORTED", "sql") and construct in error["expected"], error
    assert sql(world, "SELECT count(*) FROM Diary")["rows"] == [[3]]


def test_pragma_style_cte_names_do_not_grant_access_to_sqlite_pragma_tables(world):
    statement = "WITH pragma_plan AS (SELECT 1) SELECT count(*) FROM pragma_plan"
    assert sql(world, statement)["rows"] == [[1]]

    error = refused(world, "SELECT count(*) FROM pragma_compile_options")
    assert error["code"] == "QUERY_UNSUPPORTED" and "pragma_compile_options" in error["expected"]


def test_a_title_that_names_a_table_valued_pragma_is_queryable_only_by_alias(world):
    text = manifest(fields={"id": "{type: string, required: true}"}, summary=False,
                    cid=CID, title="pragma_compile_options")
    world.create_collection("Knowledge Base/Records/Compile Labels/_collection.md", text,
                            why="create", scaffold=False)
    world.append_record(CID, item={"id": "ordinary-value"}, item_key=W1, why="record")
    assert sql(world, f'SELECT id FROM "ref:{CID}"')["rows"] == [["ordinary-value"]]

    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        result = invoke_command(command, world.root, action="query",
                                query={"version": 1, "describe": {"relation": f"ref:{CID}"}})
    assert result["relation"]["names"] == [f"ref:{CID}"]


def test_a_title_that_names_a_non_eponymous_module_is_queryable(world):
    text = manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=CID, title="RTree")
    world.create_collection("Knowledge Base/Records/RTree/_collection.md", text, why="create", scaffold=False)
    world.append_record(CID, item={"id": "tree"}, item_key=W1, why="record")
    assert sql(world, "SELECT id FROM RTree")["rows"] == [["tree"]]


def test_an_unknown_function_is_refused_by_name(world):
    error = refused(world, "SELECT undefined_function()")
    assert error["code"] == "QUERY_UNSUPPORTED" and "undefined_function" in error["expected"]


def test_a_statement_does_not_return_rows_after_result_encoding_crosses_its_deadline(world, monkeypatch):
    wire_bytes = governed_sql.wire_bytes
    deadline_expired = runtime.Deadline.expired
    encoding_finished = False

    def encode(value):
        nonlocal encoding_finished
        size = wire_bytes(value)
        if isinstance(value, dict) and value.get("rows"):
            encoding_finished = True
        return size

    def expired(deadline):
        return runtime.QueryError("QUERY_TIMEOUT") if encoding_finished else deadline_expired(deadline)

    monkeypatch.setattr(governed_sql, "wire_bytes", encode)
    monkeypatch.setattr(runtime.Deadline, "expired", expired)
    error = refused(world, "SELECT 1")
    assert error["code"] == "QUERY_COST_LIMIT" and "encoding" in error["expected"]


def test_an_unrepresentable_field_name_does_not_break_other_columns(world):
    odd_name = json.dumps("ordinary\x00name")
    text = manifest(fields={"id": "{type: string, required: true}", odd_name: "{type: string}"},
                    summary=False, cid=CID, title="Flexible fields")
    world.create_collection("Knowledge Base/Records/Flexible fields/_collection.md", text,
                            why="create", scaffold=False)
    world.append_record(CID, item={"id": "ordinary-value"}, item_key=W1, why="record")
    assert sql(world, 'SELECT id FROM "Flexible fields"')["rows"] == [["ordinary-value"]]

    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        result = invoke_command(command, world.root, action="query",
                                query={"version": 1, "describe": {"relation": "Flexible fields"}})
    assert [column["name"] for column in result["relation"]["columns"]] == ["item_key", "id"]


def test_a_misspelled_column_names_the_close_one(world):
    error = refused(world, "SELECT huors FROM Diary")
    assert error["code"] == "QUERY_SQL_INVALID" and "hours" in error["allowed"]


def test_a_misspelled_double_quoted_column_is_refused_not_read_as_text(world):
    """SQLite by default reads an unknown double-quoted name as a string, and this statement would then count 0."""
    error = refused(world, 'SELECT count(*) FROM Diary WHERE "huors" > 2')
    assert error["code"] == "QUERY_SQL_INVALID" and "hours" in error["allowed"], error


def test_a_python_that_cannot_turn_off_double_quoted_strings_refuses_sql(world, monkeypatch):
    monkeypatch.setattr(sql_policy, "STRICT_NAMES", False)
    error = refused(world, "SELECT count(*) FROM Diary")
    assert error["code"] == "QUERY_UNAVAILABLE" and "Python 3.12" in json.dumps(error), error


def test_a_reference_join_reads_what_the_dotted_path_reads(world):
    """``LEFT JOIN`` on ``site__ref`` and the JSON grammar's ``site.name`` path name the same site for each row."""
    joined = sql(world, "SELECT d.title, s.name FROM Diary AS d LEFT JOIN Sites AS s ON s.item_key = d.site__ref")
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        dotted = invoke_command(command, world.root, action="query", collection=DIARY,
                                query={"version": 1, "select": ["title", "site.name"]})
    assert sorted(map(tuple, joined["rows"])) == sorted(
        (row["title"], row.get("site.name")) for row in dotted["rows"])


def test_a_statement_can_join_one_collection_by_alias_and_title(world):
    result = sql(world, f'SELECT a.code, b.name FROM "ref:{SITES}" AS a '
                        'JOIN Sites AS b ON a.item_key = b.item_key ORDER BY a.code')
    assert result["rows"] == [[row["code"], row["name"]]
                              for row in sorted(SITE_ROWS.values(), key=lambda row: row["code"])]


def test_a_title_query_still_answers_when_an_unrelated_write_follows_its_routing_proof(world, monkeypatch):
    with preview_store(world.root, world.handle):
        routing = ownership.current(world.root, conn=world.connection, private=True)
    world.append_record(DIARY, item={"title": "day four", "hours": 2},
                        item_key="00000000-0000-4000-8000-0000000000a4", why="record")
    monkeypatch.setattr(type(world), "collection_proof", lambda _: routing)
    answer = sql(world, "SELECT name FROM Sites ORDER BY name")
    assert answer["rows"] == [["North field"], ["South yard"]]


def test_a_title_query_uses_the_manifest_revision_in_its_read_snapshot(world, monkeypatch):
    with preview_store(world.root, world.handle):
        routing = ownership.current(world.root, conn=world.connection, private=True)
    guard = world.inspect_collection(SITES)["lifecycle_guards"]
    world.revise_collection(SITES, manifest_text=sites_text().replace("title: Sites", "title: Trail Sites"),
                            why="rename", **guard)
    monkeypatch.setattr(type(world), "collection_proof", lambda _: routing)
    assert sql(world, 'SELECT name FROM "Trail Sites" ORDER BY name')["rows"] == [["North field"], ["South yard"]]
    assert refused(world, "SELECT name FROM Sites")["code"] == "QUERY_SQL_INVALID"


@pytest.mark.parametrize("name", (f"ref:{SITES}", "Sites"), ids=("alias", "title"))
def test_qualified_and_literal_names_with_the_same_spelling_find_their_own_relations(world, name):
    title = f"main.{name}"
    world.create_collection("Knowledge Base/Records/Qualified Name/_collection.md",
                            manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=CID,
                                     title=title), why="create", scaffold=False)
    assert sql(world, f'SELECT count(*) FROM main."{name}"')["rows"] == [[len(SITE_ROWS)]]
    assert sql(world, f'SELECT count(*) FROM main."{name}:text"')["rows"] == [[len(SITE_ROWS)]]
    assert sql(world, f'SELECT count(*) FROM "{title}"')["rows"] == [[0]]


def test_common_table_expressions_and_set_operations_match_the_python_reference(world):
    result = sql(world, "WITH long AS (SELECT title FROM Diary WHERE hours > 2) "
                        "SELECT title FROM Diary EXCEPT SELECT title FROM long "
                        "UNION ALL SELECT name FROM Sites ORDER BY 1")
    expected = sorted([row["title"] for row in DIARY_ROWS.values() if row["hours"] <= 2]
                      + [site["name"] for site in SITE_ROWS.values()])
    assert [row[0] for row in result["rows"]] == expected
    recursive = sql(world, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5) "
                           "SELECT sum(x) FROM n")
    assert recursive["rows"] == [[15]] and recursive["sources"] == []


@pytest.fixture
def work(world):
    """A Work collection beside the world's: amounts, instants with their offsets and a reference to Sites."""
    fields = {"id": "{type: string, required: true}", "amount": "{type: integer}", "share": "{type: number}",
              "start": "{type: datetime, offset: utc_offset}", "utc_offset": "{type: string}",
              "site": f"{{type: string, references: {{collection: {SITES}}}}}"}
    world.create_collection(manifest_path(), manifest(fields=fields, summary=False), why="create", scaffold=False)
    for key, item in WORK_ROWS.items():
        world.append_record(CID, item=item, item_key=key, why="record")
    return world


def test_a_mixed_summary_stops_deciding_rows_at_the_query_deadline(store, monkeypatch):
    """A summary census can spend the budget before the copy sees its first row."""
    from evermatter.collection_store.governance import OperationAuthorization

    text = manifest(fields={"id": "{type: string, required: true}"}, summary=True)
    store.create_collection(manifest_path(), text, why="summary", scaffold=False)
    for key in (W1, W2, W3):
        store.append_record(CID, item={"id": key}, item_key=key, why="record")
    write_scope(store.root, paths="Unrelated/**")
    scope = store.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [{collections.record_ref(CID, W1)}]\n")
    write_rule(store.root, ceiling=0)
    decide = OperationAuthorization.decision
    visits = set()

    def decide_one(operation, subject, *args, **kwargs):
        if subject.row_id is not None:
            visits.add(subject.row_id)
        return decide(operation, subject, *args, **kwargs)

    monkeypatch.setattr(OperationAuthorization, "decision", decide_one)
    # The first row can also represent a uniform release. The second distinct row proves the census began.
    monkeypatch.setattr(runtime.Deadline, "expired",
                        lambda self: runtime.QueryError("QUERY_TIMEOUT") if len(visits) >= 2 else None)
    assert refused(store, "SELECT id FROM Work", _external())["code"] == "QUERY_COST_LIMIT"
    assert len(visits) == 2


def test_a_row_hidden_from_the_caller_never_reaches_an_expression(work):
    """A hidden row whose amount overflows ``abs`` would stop the statement if it were copied."""
    work.append_record(CID, item={"id": "hidden", "amount": -9223372036854775808}, item_key=HIDDEN, why="record")
    statement = "SELECT count(*) FROM Work WHERE abs(amount) > 0"
    assert refused(work, statement)["code"] == "QUERY_SQL_INVALID"  # the owner reads the row: integer overflow
    write_scope(work.root, paths=f"Records/Work/Items/{HIDDEN}.md")
    write_rule(work.root, ceiling=0)
    assert sql(work, statement, _external())["rows"] == [[len(WORK_ROWS)]]


def test_a_copy_cached_for_one_principal_never_answers_another(work):
    """The owner's cached copy of Work, then another audience from whom one row is hidden."""
    first = sql(work, "SELECT id FROM Work ORDER BY id")
    again = sql(work, "SELECT id FROM Work ORDER BY id")
    assert [source["cached"] for source in (*first["sources"], *again["sources"])] == [False, True]
    assert again["rows"] == first["rows"] == [[row["id"]] for row in sorted(WORK_ROWS.values(), key=lambda r: r["id"])]
    write_scope(work.root, paths=f"Records/Work/Items/{W1}.md")
    write_rule(work.root, ceiling=0)
    other = sql(work, "SELECT id FROM Work ORDER BY id", _external())
    assert other["rows"] == [[row["id"]] for key, row in sorted(WORK_ROWS.items(), key=lambda r: r[1]["id"])
                             if key != W1]
    assert sql(work, "SELECT id FROM Work ORDER BY id")["rows"] == first["rows"]


def test_a_rule_written_after_a_copy_hides_its_row_from_the_next_statement(work):
    """A copy made for this audience must not outlive the rule that withholds one of its rows."""
    statement = "SELECT id FROM Work ORDER BY id"
    sql(work, statement, _external())
    # A restricted copy holds markers, which depend on pages that no store basis covers, so none is kept.
    assert sql(work, statement, _external())["sources"][0]["cached"] is False
    write_scope(work.root, paths=f"Records/Work/Items/{W1}.md")
    write_rule(work.root, ceiling=0)
    for _ in range(2):  # mixed release: neither statement may answer from, or leave, a cached copy
        after = sql(work, statement, _external())
        assert after["rows"] == [["w2"], ["w3"]] and after["sources"][0]["cached"] is False


def test_an_expression_reads_the_marker_of_a_hidden_reference_and_never_its_name(work):
    """An expression gives a stored text back in pieces, so the copy holds the marker before the statement runs."""
    texts = {"r1": "See: [[quiet-otter]] today", "r2": "Notes/Withheld/quiet-otter.md today", "r3": "See [[no-such-page]]"}
    for number, (name, text) in enumerate(texts.items()):
        work.append_record(CID, item={"id": name, "utc_offset": text}, item_key=f"00000000-0000-4000-8000-0000000000e{number}",
                           why="record")
    lonely = work.root / "Knowledge Base/Notes/lonely.md"  # A path counts from a folder that the caller can see.
    lonely.parent.mkdir(parents=True, exist_ok=True)
    lonely.write_text("---\ntype: insight\n---\n# Lonely\n\nText.\n", encoding="utf-8")
    write_scope(work.root, paths="Notes/Withheld/**")
    write_rule(work.root, ceiling=0)
    where = "FROM Work WHERE id LIKE 'r%' ORDER BY id"
    statements = (f"SELECT id, utc_offset {where}", f"SELECT substr(utc_offset, 8, 19) {where}",
                  f"SELECT replace(utc_offset, '[', '') {where}", f"SELECT length(utc_offset) {where}",
                  f"SELECT instr(utc_offset, 'quiet') {where}", f"SELECT hex(utc_offset) {where}",
                  "SELECT group_concat(substr(utc_offset, 1, 9)) FROM Work WHERE utc_offset LIKE '%otter%'")
    guest = _external()
    absent = [sql(work, statement, guest)["rows"] for statement in statements]
    page = work.root / "Knowledge Base/Notes/Withheld/quiet-otter.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\n---\n# Hidden\n\nText.\n", encoding="utf-8")

    assert [sql(work, statement, guest)["rows"] for statement in statements] == absent
    marker = "[unavailable]"
    assert absent[0] == [["r1", f"See: {marker} today"], ["r2", f"{marker} today"], ["r3", f"See {marker}"]]
    assert absent[4] == [[0], [0], [0]] and absent[6] == [[None]]
    # A copy that another question could reuse would keep a marker for a page that is released later.
    assert sql(work, statements[0], guest)["sources"][0]["cached"] is False
    assert sql(work, statements[0])["rows"] == [[name, text] for name, text in texts.items()]


def test_a_retracted_row_leaves_the_copy(world):
    statement = "SELECT title FROM Diary ORDER BY title"
    sql(world, statement)
    version, payload = world.connection.execute(
        "SELECT row_version,payload_hash FROM items WHERE collection_id=? AND item_key=?", (DIARY, K2)).fetchone()
    guard = world.inspect_collection(DIARY)["lifecycle_guards"]["expected_container_hash"]
    world.retract_record(DIARY, item_key=K2, why="cancelled", expected_container_hash=guard,
                         expected_item_version=tokens.item_version(DIARY, K2, version, payload))
    assert sql(world, statement)["rows"] == [["day one"], ["day three"]]


def test_a_cached_copy_follows_a_visible_change(world):
    sql(world, "SELECT code FROM Sites")
    assert sql(world, "SELECT code FROM Sites")["sources"][0]["cached"] is True
    world.append_record(SITES, item={"code": "east-gate", "name": "East gate"},
                        item_key="00000000-0000-4000-8000-0000000000a3", why="record")
    after = sql(world, "SELECT code FROM Sites ORDER BY code")
    assert [row[0] for row in after["rows"]] == ["North-Field", "east-gate", "south-yard"]
    assert after["sources"][0]["cached"] is False


def test_cold_and_cached_reads_preserve_fields_named_like_internal_row_ids(store):
    fields = {name: "{type: string, required: true}" for name in ("id", "r", "rowid", "_rowid_", "oid")}
    store.create_collection(manifest_path(), manifest(fields=fields, summary=False), why="create", scaffold=False)
    store.append_record(CID, item={"id": "first", "r": "green", "rowid": "red", "_rowid_": "red-2", "oid": "red-3"},
                        item_key=W1, why="record")
    store.append_record(CID, item={"id": "second", "r": "red", "rowid": "green", "_rowid_": "green-2", "oid": "green-3"},
                        item_key=W2, why="record")
    statement = "SELECT r, rowid, _rowid_, oid FROM Work ORDER BY id"
    expected = [["green", "red", "red-2", "red-3"], ["red", "green", "green-2", "green-3"]]
    cold = sql(store, statement)
    warm = sql(store, statement)
    assert cold["rows"] == warm["rows"] == expected
    assert [cold["sources"][0]["cached"], warm["sources"][0]["cached"]] == [False, True]


def test_a_generated_column_name_does_not_displace_a_declared_name(store):
    fields = {name: "{type: string, required: true}" for name in ("id", "Name", "name", "Name#3")}
    store.create_collection(manifest_path(), manifest(fields=fields, summary=False), why="create", scaffold=False)
    store.append_record(CID, item={"id": "first", "Name": "upper", "name": "lower", "Name#3": "declared"},
                        item_key=W1, why="record")
    result = sql(store, "SELECT * FROM Work")
    names = [column["name"] for column in result["columns"]]
    assert len({name.casefold() for name in names}) == len(names)
    actual = dict(zip(names, result["rows"][0], strict=True))
    assert actual["Name#3"] == "declared" and {"lower", "upper"} <= set(actual.values())


def test_a_copy_that_times_out_while_syncing_its_cache_leaves_no_reusable_copy(world, monkeypatch):
    deadline_expired = runtime.Deadline.expired
    sync = os.fsync
    synced = False

    def finish_after_deadline(descriptor):
        nonlocal synced
        sync(descriptor)
        synced = True

    def expired(deadline):
        return runtime.QueryError("QUERY_TIMEOUT") if synced else deadline_expired(deadline)

    statement = "SELECT code FROM Sites ORDER BY code"
    with monkeypatch.context() as scoped:
        scoped.setattr(sql_copy.os, "fsync", finish_after_deadline)
        scoped.setattr(runtime.Deadline, "expired", expired)
        assert refused(world, statement)["code"] == "QUERY_COST_LIMIT" and synced
    assert sql(world, statement)["sources"][0]["cached"] is False


def test_a_copy_published_over_a_current_one_after_its_check_is_never_read(world, monkeypatch):
    """A call found its copy current, then another call still at an older basis published its copy at the same
    path before the first one read it: the statement answered from the older copy, without the newer row."""
    directory = Path(f"{world.handle.path}.sql-copies")
    statement = "SELECT code FROM Sites ORDER BY code"
    sql(world, statement)
    (slot,) = directory.glob("*.sqlite")
    older = slot.read_bytes()
    world.append_record(SITES, item={"code": "east-gate", "name": "East gate"},
                        item_key="00000000-0000-4000-8000-0000000000a3", why="record")
    current = sql(world, statement)["rows"]
    published = []
    opened = sql_copy.Sandbox.__init__

    def traced(sandbox, *args, **kwargs):
        opened(sandbox, *args, **kwargs)

        def publish_older(action, *_):
            # The other call publishes as every call does: a whole file renamed over the slot. The copy's
            # first attachment compiles before it opens the file, and the sandbox seals its own authorizer later.
            if action == sqlite3.SQLITE_ATTACH and not published:
                part = directory / "older.part"
                part.write_bytes(older)
                published.append(os.replace(part, slot))
            return sqlite3.SQLITE_OK

        sandbox.connection.set_authorizer(publish_older)

    monkeypatch.setattr(sql_copy.Sandbox, "__init__", traced)
    assert sql(world, statement)["rows"] == current and published


def test_the_copy_cache_keeps_to_its_byte_bound_by_dropping_the_oldest_copy(world, monkeypatch):
    directory = Path(f"{world.handle.path}.sql-copies")
    sql(world, "SELECT code FROM Sites")
    first = {entry.name: entry.stat().st_size for entry in directory.iterdir()}
    monkeypatch.setattr(sql_copy, "CACHE_BYTES", sum(first.values()))
    # A copy that a crash left unpublished counts against the bound like any other file.
    leftover = directory / "interrupted.part"
    leftover.write_bytes(b"\0" * sql_copy.CACHE_BYTES)
    os.utime(leftover, (0, 0))
    sql(world, "SELECT title FROM Diary")
    kept = {entry.name: entry.stat().st_size for entry in directory.iterdir()}
    assert sum(kept.values()) <= sql_copy.CACHE_BYTES and not set(first) & set(kept)
    assert sql(world, "SELECT code FROM Sites")["sources"][0]["cached"] is False


def test_a_reference_whose_target_the_caller_cannot_read_has_no_column(work):
    """Hiding Sites after a copy of Work's ``site__ref``: the column goes with the target, as if never declared."""
    assert sql(work, "SELECT count(site__ref) FROM Work", _external())["rows"] == [[1]]
    write_scope(work.root, paths="Records/Sites/**")
    write_rule(work.root, ceiling=0)
    gone = refused(work, "SELECT count(site__ref) FROM Work", _external())
    assert (gone["code"], gone["expected"]) == ("QUERY_SQL_INVALID", "no such column: site__ref")
    assert "site__ref" not in gone["allowed"]
    assert "site__ref" not in [column["name"] for column in sql(work, "SELECT * FROM Work", _external())["columns"]]


def test_a_reference_to_a_row_the_caller_cannot_read_reads_like_one_to_no_row(world):
    """Day one names a site hidden from the other audience, day two a site no row has: both read NULL alike."""
    statement = "SELECT title, site__ref FROM Diary ORDER BY title"
    assert sql(world, statement)["rows"] == [["day one", NORTH], ["day three", None], ["day two", None]]
    write_scope(world.root, paths="Unrelated/**")
    scope = world.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [{collections.record_ref(SITES, NORTH)}]\n")
    write_rule(world.root, ceiling=0)
    hidden = sql(world, statement, _external())
    assert hidden["rows"] == [["day one", None], ["day three", None], ["day two", None]]
    assert hidden["sources"][0]["unresolved"] == {"site__ref": 2}


def test_a_reference_whose_target_key_is_withheld_has_no_column(store):
    """Sites whose code is a location: another audience gets no ``site__ref``, as for a reference never declared."""
    create(store, SITES, sites_text().replace("code: {type: string, required: true}",
                                              "code: {type: string, required: true, classification: location}"),
           "Sites")
    create(store, SKILLS, skills_text(), "Skills")
    create(store, DIARY, diary_text(FIELDS), "Diary")
    row(store, SITES, NORTH, {"code": "North-Field", "name": "North field"})
    row(store, DIARY, K1, {"title": "day one", "site": "North-Field", "hours": 3})
    assert sql(store, "SELECT site__ref FROM Diary")["rows"] == [[NORTH]]
    withheld = refused(store, "SELECT site__ref FROM Diary", _external())
    undeclared = refused(store, "SELECT hours__ref FROM Diary", _external())
    # The candidates rank the caller's own names against the misspelling, so only they may differ.
    assert {**withheld, "allowed": []} == json.loads(
        json.dumps({**undeclared, "allowed": []}).replace("hours__ref", "site__ref"))
    assert "site__ref" not in withheld["allowed"]


@pytest.mark.parametrize(("statement", "construct"), [
    ("CREATE TABLE copy(a)", "CREATE"),
    ("ATTACH DATABASE 'other.sqlite' AS other", "ATTACH"),
    ("SELECT randomblob(8)", "randomblob"),
    ("BEGIN", "BEGIN"),
    ("VACUUM", "SELECT"),
])
def test_a_statement_that_is_not_a_plain_select_is_refused_by_name(world, statement, construct):
    error = refused(world, statement)
    assert (error["code"], error["at"]) == ("QUERY_UNSUPPORTED", "sql") and construct in error["expected"], error


def test_runaway_recursion_and_a_cartesian_join_stop_at_the_cost_bound(world):
    for statement in ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n",
                      "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 100000) "
                      "SELECT count(*) FROM n AS a, n AS b, Diary"):
        error = refused(world, statement)
        assert (error["code"], error["at"]) == ("QUERY_COST_LIMIT", "sql") and "analytics" in error["repair"]


def test_a_short_statement_that_compiles_to_a_huge_program_is_refused_as_a_cost_limit(world):
    # Each level reads the one below twice, so the compiled program doubles per level while the text stays short.
    levels = ["c0 AS NOT MATERIALIZED (SELECT hours AS a FROM Diary)"] + [
        f"c{n} AS NOT MATERIALIZED (SELECT (SELECT a FROM c{n - 1}) a UNION ALL SELECT (SELECT a FROM c{n - 1}))"
        for n in range(1, 16)]
    statement = f"WITH {', '.join(levels)} SELECT * FROM c15"
    assert len(statement) < 2000
    for mode in ("compose", "execute"):
        error = refused(world, statement, mode=mode)
        assert (error["code"], error["at"]) == ("QUERY_COST_LIMIT", "sql") and "Simplify" in error["repair"], error


def _doubling_levels(depth: int, base: str) -> str:
    """Each level reads the one below twice. A hint keeps every read inline, so the parse tree doubles per level."""
    levels = [f"c0 AS NOT MATERIALIZED ({base})"] + [
        f"c{n} AS NOT MATERIALIZED (SELECT (SELECT a FROM c{n - 1}) a UNION ALL SELECT (SELECT a FROM c{n - 1}))"
        for n in range(1, depth)]
    return f"WITH {', '.join(levels)} SELECT * FROM c{depth - 1}"


@pytest.fixture
def workers(monkeypatch):
    """Every worker process that a call starts, to show that none outlives its call."""
    started = []
    opened = sql_worker.subprocess.Popen

    def record(*args, **kwargs):
        process = opened(*args, **kwargs)
        process.given_env, process.given_cwd = kwargs["env"], kwargs["cwd"]
        started.append(process)
        return process

    monkeypatch.setattr(sql_worker.subprocess, "Popen", record)
    return started


#: The backstop, the worker's kill grace and two seconds for starting and removing the process on a loaded machine.
_KILLED_BY = runtime.WALL_BACKSTOP_MS / 1000 + sql_worker.KILL_GRACE_SECONDS + 2.0


@pytest.fixture
def short_budget(monkeypatch):
    """The suite widens the profiles' deadlines; these cases need the shipped wall-clock backstop."""
    for profile in ("interactive", "analytics"):
        monkeypatch.setitem(runtime.PROFILES[profile], "timeout_ms", 500)


# Over a table, SQLite's own cap on references to one table usually ends the doubling and says so; on a loaded
# machine the wall-clock kill can come first. Only a base that names no table must reach the kill.
@pytest.mark.parametrize(("base", "codes"), [("SELECT 1 AS a", {"QUERY_COST_LIMIT"}),
                                             ("SELECT hours AS a FROM Diary", {"QUERY_COST_LIMIT", "QUERY_SQL_INVALID"})],
                         ids=["table-free", "over-a-table"])
def test_a_statement_whose_compile_grows_without_bound_is_refused_within_the_wall_clock_backstop(
        world, workers, short_budget, base, codes):
    # The text is short and the program limit never applies: SQLite copies the parse tree per reference first.
    statement = _doubling_levels(40, base)
    assert len(statement) < 4000
    for mode in ("compose", "execute"):
        started = time.monotonic()
        error = refused(world, statement, mode=mode)
        assert (error["code"] in codes) and error["at"] == "sql", error
        assert time.monotonic() - started < _KILLED_BY
    assert workers and all(process.poll() is not None for process in workers)
    assert not any(Path(process.given_cwd).exists() for process in workers)


def test_one_function_call_over_a_long_value_is_refused_within_the_wall_clock_backstop(world, workers, short_budget):
    # One instr call is one virtual-machine step, so no progress check can stop it; the process is killed.
    statement = "SELECT instr(printf('%.900000c', 'a'), printf('%.450000c', 'a') || 'b')"
    started = time.monotonic()
    error = refused(world, statement)
    assert (error["code"], error["at"]) == ("QUERY_COST_LIMIT", "sql"), error
    assert time.monotonic() - started < _KILLED_BY
    assert workers and all(process.poll() is not None for process in workers)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux exposes a running child's limits through prlimit")
def test_the_worker_keeps_a_stricter_inherited_file_size_limit(workers):
    import resource

    limits = runtime.QueryLimits(profile="interactive")
    previous = resource.getrlimit(resource.RLIMIT_FSIZE)
    inherited = limits.max_temp_bytes // 2
    if previous[0] != resource.RLIM_INFINITY:
        inherited = min(inherited, previous[0])
    with sql_worker.Worker(limits, runtime.Deadline(limits.timeout_ms)) as worker:
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (inherited, previous[1]))
            worker.directory  # Start the worker while the parent has the stricter soft limit.
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, previous)
        soft, _ = resource.prlimit(workers[-1].pid, resource.RLIMIT_FSIZE)
        assert soft == inherited


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the file-size limit is enforced and tested on Linux")
def test_a_sort_that_spills_past_the_temp_store_cap_is_refused(world, monkeypatch, workers, short_budget):
    monkeypatch.setitem(runtime.PROFILES["analytics"], "max_temp_bytes", 1024 * 1024)
    error = refused(world, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 80000) "
                           "SELECT x, printf('%.600c', 'y') FROM n ORDER BY 2 DESC, 1", execution_profile="analytics")
    assert (error["code"], error["at"]) == ("QUERY_COST_LIMIT", "sql"), error
    # The file-size limit stopped it, not the wall-clock kill that would also end the statement.
    assert "byte cap" in error["expected"], error
    assert workers and all(process.poll() is not None for process in workers)


@pytest.mark.parametrize("line", ["not json", "[]", '{"outcome": "done"}',
                                  '{"outcome": "done", "cpu_ms": 0}', '{"outcome": "refused", "cpu_ms": 0}',
                                  '{"outcome": "crash", "cpu_ms": 0}', '{"outcome": "other", "cpu_ms": 0}',
                                  '{"outcome": "done", "cpu_ms": NaN}', '{"outcome": "done", "cpu_ms": -1}'])
def test_a_reply_that_is_no_reply_of_the_protocol_ends_the_worker_instead_of_being_trusted(line):
    assert sql_worker._decode(line, "execute") is None


@pytest.mark.skipif(os.name != "posix", reason="stopping a process group is a POSIX signal")
def test_closing_a_worker_that_does_not_leave_does_not_hold_the_caller(monkeypatch):
    stopped = []

    def stop_instead_of_kill(process):
        stopped.append(process)
        os.killpg(process.pid, signal.SIGSTOP)

    limits = runtime.QueryLimits(profile="interactive")
    worker = sql_worker.Worker(limits, runtime.Deadline(limits.timeout_ms))
    worker.directory  # starts the process
    monkeypatch.setattr(sql_worker, "_terminate", stop_instead_of_kill)
    started = time.monotonic()
    closing = Thread(target=worker.close, daemon=True)
    closing.start()
    try:
        closing.join(sql_worker.TEARDOWN_SECONDS + 2.0)
        assert not closing.is_alive() and time.monotonic() - started < sql_worker.TEARDOWN_SECONDS + 2.5
    finally:
        for process in stopped:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def test_the_worker_holds_no_environment_of_the_service(world, monkeypatch, workers):
    monkeypatch.setenv("EXOMEM_TEST_SECRET", "must-not-reach-the-worker")
    reply = sql(world, "SELECT 1 AS one")
    assert reply["rows"] == [[1]]
    assert workers and all("EXOMEM_TEST_SECRET" not in process.given_env for process in workers)


def test_a_cost_refusal_under_analytics_names_a_narrower_statement_instead(world, monkeypatch):
    # The deadline is shortened only to keep the test fast; the fix text depends on the profile, not its bound.
    monkeypatch.setitem(runtime.PROFILES["analytics"], "timeout_ms", 200)
    error = refused(world, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n",
                    execution_profile="analytics")
    assert error["code"] == "QUERY_COST_LIMIT"
    assert "Filter in the statement" in error["repair"] and "analytics" not in error["repair"]


def test_the_result_stops_at_its_row_cap_and_refuses_one_row_past_its_byte_cap(world):
    many = sql(world, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 1500) "
                      "SELECT x FROM n")
    assert (many["returned"], many["has_more"], many["rows"][-1]) == (1000, True, [1000])
    error = refused(world, "SELECT printf('%.70000c', 'x')")
    assert error["code"] == "QUERY_RESULT_TOO_LARGE"


def test_a_page_cut_by_the_byte_cap_leaves_room_for_its_sources(world):
    reply = sql(world, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 1000) "
                       "SELECT x, printf('%.60c', 'x'), d.title, d.hours, d.leave, s.code, s.name "
                       "FROM n, Diary AS d JOIN Sites AS s ON s.item_key = d.site__ref")
    assert reply["has_more"] is True and 0 < reply["returned"] < 1000
    assert runtime.wire_bytes(reply) <= runtime.MAX_RESULT_BYTES


class _InThisProcess:
    """The worker's requests answered by the worker's own code in this process, so a test can change that code."""

    def __init__(self, limits, deadline) -> None:
        self._directory = tempfile.TemporaryDirectory(prefix="evermatter-sql-test-")
        self._worker = sql_worker._Worker()
        self._worker.start(address_space=0, file_bytes=0, cpu_ms=1e6, wall_ms=1e6,
                           pragmas=list(store_connection.QUERY_MEMORY_PRAGMAS))

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self._directory.cleanup()

    @property
    def directory(self) -> Path:
        return Path(self._directory.name)

    def call(self, method: str, **arguments) -> dict:
        arguments.update(cpu_ms=1e6, wall_ms=1e6)
        reply = {"outcome": "done", **getattr(self._worker, method)(**json.loads(json.dumps(arguments)))}
        return json.loads(json.dumps(reply))


def in_this_process(monkeypatch) -> None:
    monkeypatch.setattr(sql_worker, "_limit_resources", lambda *_args: [])
    monkeypatch.setattr(sql_worker, "Worker", _InThisProcess)


def test_a_column_only_a_join_reads_is_copied_and_one_no_tracer_sees_is_refused(world, monkeypatch):
    statement = "SELECT a.title FROM Diary AS a JOIN Diary AS b USING (item_key) ORDER BY a.title"
    assert sql(world, statement)["rows"] == [["day one"], ["day three"], ["day two"]]
    # The authorizer reports no read of a USING column; with the program scan off too, no tracer sees it.
    # The scan runs in the worker process, so the worker's own code runs in this process for the case.
    in_this_process(monkeypatch)
    monkeypatch.setattr(sql_policy, "program_reads", lambda *_args: iter(()))
    error = refused(world, statement)
    assert (error["code"], error["at"]) == ("QUERY_UNSUPPORTED", "sql") and "item_key" in error["message"]


def test_each_mode_answers_without_running_what_it_does_not_need(world):
    statement = "SELECT d.title, s.name FROM Diary AS d JOIN Sites AS s ON s.item_key = d.site__ref"
    composed = sql(world, statement, mode="compose")
    assert "rows" not in composed and [column["name"] for column in composed["columns"]] == ["title", "name"]
    assert {source["ref"]: source["columns"] for source in composed["sources"]} == {
        f"ref:{DIARY}": ["title", "site__ref"], f"ref:{SITES}": ["item_key", "name"]}
    preview = sql(world, statement, mode="preview")
    assert preview["visit_charge"] == 5 and preview["cpu_ms"] == "unknown"
    assert preview["reference_visits"] == "unknown" and "rows" not in preview
    assert sql(world, statement, mode="dry_run")["admitted"] is True
    plan = sql(world, statement, mode="explain")["plan"]
    assert plan and all(set(step) == {"id", "parent", "detail"} for step in plan)


def test_execute_keeps_the_statement_labels_when_aliases_repeat(world):
    statement = "SELECT " + ", ".join(f"{value} AS title" for value in range(8))
    result = sql(world, statement)
    assert [column["name"] for column in result["columns"]] == ["title"] * 8
    assert result["rows"] == [list(range(8))]


def test_describe_lists_the_relations_a_page_at_a_time_and_one_relation_with_its_join_keys(world, monkeypatch):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")

    def describe(request, **options):
        with preview_store(world.root, world.handle):
            return invoke_command(command, world.root, action="query",
                                  query={"version": 1, "describe": request, **options})

    first = describe({})
    names = {relation["title"]: relation["names"] for relation in first["relations"]}
    assert names == {"Diary": [f"ref:{DIARY}"], "Sites": [f"ref:{SITES}"], "Skills": [f"ref:{SKILLS}"]}
    assert first["dialect"]["name"] == "sqlite" and first["has_more"] is False
    rows = {relation["ref"]: relation["rows"] for relation in first["relations"]}
    assert rows == {f"ref:{DIARY}": 3, f"ref:{SITES}": 2, f"ref:{SKILLS}": 1}
    monkeypatch.setattr(governed_sql, "DESCRIBE_PAGE", 1)
    one = describe({})
    assert one["has_more"] is True and "next" not in one
    rest = describe({"after": one["next_cursor"]})
    assert [relation["ref"] for relation in rest["relations"]] == [relation["ref"] for relation in first["relations"][1:2]]
    diary = describe({"relation": "diary"}, execution_profile="analytics")["relation"]
    assert diary["names"] == [f"ref:{DIARY}", "Diary"]
    assert {"name": "site__ref", "type": "item_key", "joins": f"ref:{SITES}"} in diary["columns"]
    error = describe_refused(world, {"relation": "Diarie"})
    assert error["code"] == "QUERY_VALUE_INVALID" and "Diary" in error["allowed"]


def test_describe_lists_the_collections_after_one_whose_count_exceeds_its_budget(world, monkeypatch):
    monkeypatch.setattr(governed_sql, "ROW_CAP", 2)
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        result = invoke_command(command, world.root, action="query", query={"version": 1, "describe": {}})
    rows = {relation["ref"]: relation["rows"] for relation in result["relations"]}
    assert rows == {f"ref:{DIARY}": "unknown", f"ref:{SITES}": 2, f"ref:{SKILLS}": 1}
    assert not result["has_more"]


def test_describe_keeps_the_ref_and_later_collections_when_a_title_exceeds_a_page(store):
    ids = [f"00000000-0000-4000-8000-{index:012d}" for index in range(1, 4)]
    oversized = "é" * (runtime.MAX_RESULT_BYTES // 2 + 4096)
    for path, cid, title in zip(("First", "Large", "Last"), ids, ("First", oversized, "Last"), strict=True):
        store.create_collection(
            f"Knowledge Base/Records/{path}/_collection.md",
            manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=cid, title=title),
            why="create", scaffold=False,
        )
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(store.root, store.handle):
        first = invoke_command(command, store.root, action="query", query={"version": 1, "describe": {}})
        assert [relation["ref"] for relation in first["relations"]] == [f"ref:{ids[0]}"]
        second = invoke_command(command, store.root, action="query", query={
            "version": 1, "describe": {"after": first["next_cursor"]},
        })

    assert runtime.wire_bytes(second) <= runtime.MAX_RESULT_BYTES
    large, last = second["relations"]
    assert large["ref"] == f"ref:{ids[1]}" and large["names"] == [large["ref"]]
    assert large["title"] is None and large["title_note"]
    assert last["ref"] == f"ref:{ids[2]}" and last["title"] == "Last"
    assert second["has_more"] is False


def test_describe_keeps_the_reason_when_an_unavailable_relations_title_is_too_large(store, monkeypatch):
    from evermatter.collection_store import capability

    large_id = "00000000-0000-4000-8000-000000000001"
    short_id = "00000000-0000-4000-8000-000000000002"
    oversized = "é" * (runtime.MAX_RESULT_BYTES // 2 + 4096)
    for path, cid, title in (("Large", large_id, oversized), ("Short", short_id, "Short")):
        store.create_collection(
            f"Knowledge Base/Records/{path}/_collection.md",
            manifest(fields={"id": "{type: string, required: true}"}, cid=cid, title=title),
            why="create", scaffold=False,
        )
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED - {capability.RECORDS_SUMMARY_V1})
    with preview_store(store.root, store.handle):
        page = governed_sql.run(store, {"version": 1, "describe": {}}, production=True)

    assert runtime.wire_bytes(page) <= runtime.MAX_RESULT_BYTES
    large, short = page["unavailable_relations"]
    assert large["ref"] == f"ref:{large_id}" and large["title"] is None
    assert short["ref"] == f"ref:{short_id}" and short["title"] == "Short"
    assert large["reason"] == short["reason"] and capability.RECORDS_SUMMARY_V1 in short["reason"]
    assert page["has_more"] is False


def describe_refused(store, request):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with pytest.raises(OpError) as error, preview_store(store.root, store.handle):
        invoke_command(command, store.root, action="query", query={"version": 1, "describe": request})
    return error.value.as_public_dict()


def test_a_supported_personal_install_can_query_without_config(world, sql_config, monkeypatch):
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    monkeypatch.delenv("EVERMATTER_HOSTED_CELL", raising=False)
    sql_config.unlink()
    if not sql_worker.ENFORCES_LIMITS:
        assert refused(world, "SELECT 1")["code"] == "QUERY_UNAVAILABLE"
        return
    assert sql(world, "SELECT 1")["rows"] == [[1]]
    sql_config.write_text('{"collections": {}}')
    assert sql(world, "SELECT 1")["rows"] == [[1]]


@pytest.mark.parametrize("cell", ["EVERMATTER_CLOUD_CELL", "EVERMATTER_HOSTED_CELL"])
def test_a_managed_cell_requires_explicit_sql_opt_in(sql_config, monkeypatch, cell):
    monkeypatch.setenv(cell, "1")
    assert governed_sql.setting()["on"] is True
    sql_config.unlink()
    assert governed_sql.setting()["default"] == "off"
    assert governed_sql.availability_error().code == "QUERY_UNAVAILABLE"


@pytest.mark.parametrize("feature", ["limits", "strict_names"])
def test_a_missing_runtime_guarantee_keeps_the_default_off(sql_config, monkeypatch, feature):
    sql_config.unlink()
    if feature == "limits":
        monkeypatch.setattr(sql_worker, "ENFORCES_LIMITS", False)
    else:
        monkeypatch.setattr(sql_policy, "STRICT_NAMES", False)
    assert governed_sql.setting()["on"] is False
    assert governed_sql.setting()["default"] == "off"


@pytest.mark.parametrize("enforced", [False, True])
def test_an_opt_out_stops_sql_but_leaves_the_json_grammar(world, sql_config, monkeypatch, enforced):
    monkeypatch.setattr(sql_worker, "ENFORCES_LIMITS", enforced)
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    error = refused(world, "SELECT 1")
    assert error["code"] == "QUERY_UNAVAILABLE"
    assert '{"collections": {"sql_queries": true}}' in error["repair"]
    assert ("memory" in error["repair"]) is not enforced
    command = next(command for command in commands.COMMANDS if command.name == "schema_memory")
    with preview_store(world.root, world.handle):
        chapter = invoke_command(command, world.root, operation="inspect", subject="query-engine", name="sql")
    assert chapter["setting"]["on"] is False
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        rows = invoke_command(command, world.root, action="query", collection=DIARY,
                              query={"version": 1, "select": ["title"]})["rows"]
    assert len(rows) == 3


def test_a_damaged_config_cannot_reopen_a_cached_query(world, sql_config):
    statement = "SELECT title FROM Diary"
    sql(world, statement)
    assert sql(world, statement)["sources"][0]["cached"]
    for damaged in ('{"collections": {"sql_queries": false', '[]', '{"collections": null}', '{"other": 1e400}',
                    '{"collections":{"sql_queries":false},"collections":{}}',
                    '{"collections":{"sql_queries":false,"sql_queries":true}}', '{"other":NaN}'):
        sql_config.write_text(damaged)
        assert refused(world, statement)["code"] == "QUERY_UNAVAILABLE"
    # Python refuses this integer with a hint to change an interpreter limit; the agent gets a cause it can repeat.
    sql_config.write_text('{"other": ' + "9" * 5000 + "}")
    found = refused(world, statement)
    assert "too long to read" in found["message"] and "set_int_max_str_digits" not in found["message"], found


@pytest.mark.skipif(sys.platform != "linux", reason="The local Linux service can use a config symlink")
def test_a_config_symlink_with_a_missing_target_keeps_sql_off(world, sql_config):
    sql_config.unlink()
    sql_config.symlink_to(sql_config.with_name("unavailable.json"))
    assert refused(world, "SELECT 1")["code"] == "QUERY_UNAVAILABLE"


@pytest.mark.skipif(sys.platform != "linux", reason="The local Linux service can use a config symlink")
def test_a_config_folder_symlink_with_a_missing_target_keeps_sql_off(world, sql_config, monkeypatch):
    """Defect: a config folder that links to a missing target read as a new install, so SQL turned on by default
    although the owner's file, with its opt-out, was only out of reach."""
    folder = sql_config.parent / "linked"
    folder.symlink_to(sql_config.parent / "unavailable")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(folder / "config.json"))
    assert refused(world, "SELECT 1")["code"] == "QUERY_UNAVAILABLE"


def test_an_unreadable_config_says_so_and_a_settings_write_cannot_erase_its_opt_out(world, sql_config):
    """Defect: a mode or other settings write read a damaged config as empty and replaced it, dropping the owner's
    SQL opt-out so SQL came back on; and the refusal told the owner to set a value the file already held."""
    from evermatter import mode

    damaged = '{"collections": {"sql_queries": false},}'
    sql_config.write_text(damaged)
    with pytest.raises(ValueError, match="cannot be read"):
        mode.write_mode("quiet")
    assert sql_config.read_text() == damaged
    found = refused(world, "SELECT 1")
    assert found["code"] == "QUERY_UNAVAILABLE" and "cannot be read" in found["message"]
    assert "line 1, column" in found["message"], "the refusal must name the cause, not a fixed guess"
    assert "sets" not in found["repair"] and "repairs that file" in found["repair"]
    assert governed_sql.setting()["unreadable"]


@pytest.mark.skipif(sys.platform != "linux", reason="The local Linux service can use a config symlink")
def test_a_settings_write_through_a_config_symlink_keeps_the_link(world, sql_config):
    """Defect: a settings write replaced the config symlink with a regular file, so the owner's file was no longer
    read and its later opt-out had no effect."""
    from evermatter import mode

    target = sql_config.with_name("owner.json")
    target.write_text('{"collections": {"sql_queries": false}}')
    sql_config.unlink()
    sql_config.symlink_to(target)
    mode.write_mode("quiet")
    assert sql_config.is_symlink() and json.loads(target.read_text())["collections"] == {"sql_queries": False}
    assert refused(world, "SELECT 1")["code"] == "QUERY_UNAVAILABLE"


def test_a_statement_beside_a_collection_or_shaping_argument_is_refused_before_it_runs(world):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    for extra in ({"collection": DIARY}, {"limit": 5}):
        with pytest.raises(OpError) as error, preview_store(world.root, world.handle):
            invoke_command(command, world.root, action="query", query={"version": 1, "sql": "SELECT 1"}, **extra)
        found = error.value.as_public_dict()
        assert found["code"] == "QUERY_ARGUMENT_CONFLICT" and next(iter(extra)) in found["repair"]
    with pytest.raises(OpError) as error, preview_store(world.root, world.handle):
        invoke_command(command, world.root, action="query",
                       query={"version": 1, "sql": "SELECT 1", "select": ["title"]})
    assert error.value.as_public_dict()["code"] == "QUERY_ARGUMENT_CONFLICT"


def test_values_sqlite_cannot_hold_exactly_read_null_and_are_counted(work):
    """2^53+1 stays an exact integer, 1.0 stays a real, and a 30-digit number reads NULL and is counted."""
    result = sql(work, "SELECT id, amount, share, typeof(share) FROM Work ORDER BY id")
    assert result["rows"] == [["w1", 9007199254740993, 1.0, "real"], ["w2", 3, 0.5, "real"], ["w3", 6, None, "null"]]
    work_source = result["sources"][0]
    assert work_source["inexact"] == {"id": 0, "amount": 0, "share": 1}


def test_instants_order_by_their_moment_and_day_by_their_local_date(work):
    """10:00 at +02:00 comes before 09:30 UTC; 01:00 at +02:00 on 2 March is 1 March in UTC and 2 March locally."""
    result = sql(work, "SELECT id, start, start__day FROM Work ORDER BY start")
    assert result["rows"] == [["w1", "2026-03-01T08:00:00.000000Z", "2026-03-01"],
                              ["w2", "2026-03-01T09:30:00.000000Z", "2026-03-01"],
                              ["w3", "2026-03-01T23:00:00.000000Z", "2026-03-02"]]
    exact = sql(work, 'SELECT start FROM "Work:text" WHERE item_key = ?'.replace("?", f"'{W1}'"))
    assert exact["rows"] == [["2026-03-01T10:00:00+02:00"]]


@pytest.mark.parametrize("encoding", [typed_storage.TYPED_V1, typed_storage.TYPED_V2])
def test_a_migrated_collection_reads_what_its_row_files_read(work, encoding):
    """Each encoding decodes its own way; the copy of each holds the values the json-v1 rows hold."""
    statement = "SELECT id, amount, share, start, start__day FROM Work ORDER BY start"
    before = sql(work, statement)
    assert typed_storage.collection_encoding(work.connection, CID) == typed_storage.JSON_V1
    while typed_storage.collection_encoding(work.connection, CID) != encoding:
        assert work.migrate_typed_encoding(CID, limit=500, encoding=encoding) != "failed"
    after = sql(work, statement)
    assert (after["rows"], after["sources"][0]["inexact"]) == (before["rows"], before["sources"][0]["inexact"])


def test_two_collections_with_one_title_answer_only_to_their_aliases(world):
    """A second collection titled Sites: the title names neither, and each alias names its own rows."""
    other = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    text = sites_text().replace(SITES, other)
    world.create_collection("Knowledge Base/Records/Sites Two/_collection.md", text, why="declare", scaffold=False)
    error = refused(world, "SELECT count(*) FROM Sites")
    assert error["code"] == "QUERY_SQL_INVALID"
    both = sql(world, f'SELECT (SELECT count(*) FROM "ref:{SITES}"), (SELECT count(*) FROM "ref:{other}")')
    assert both["rows"] == [[2, 0]]


def test_a_title_that_sql_text_cannot_hold_leaves_its_alias_and_every_other_relation_answering(world):
    """SQL text cannot hold a NUL, so a title with one names no relation, and creating it must not fail a call."""
    notes = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    world.create_collection("Knowledge Base/Records/Notes/_collection.md",
                            manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=notes,
                                     title='"Bad\\0Title"'), why="create", scaffold=False)
    assert sql(world, f'SELECT count(*) FROM "ref:{notes}"')["rows"] == [[0]]
    assert sql(world, "SELECT count(*) FROM Diary")["rows"] == [[3]]
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        page = invoke_command(command, world.root, action="query", query={"version": 1, "describe": {}})
    listed = next(relation for relation in page["relations"] if relation["ref"] == f"ref:{notes}")
    assert listed["names"] == [f"ref:{notes}"], listed


def test_a_link_array_unnests_with_json_each_and_a_withheld_page_reads_like_no_link(world):
    """Each link that ``json_each`` unnests is the link the JSON grammar returns; a page another audience cannot
    read leaves that audience's rows as if the link were never written."""
    notes = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    fields = {"id": "{type: string, required: true}", "related": "{type: array, items: {type: link}}",
              "page": "{type: link}"}
    world.create_collection("Knowledge Base/Records/Notes/_collection.md",
                            manifest(fields=fields, summary=False, cid=notes, title="Notes"), why="create",
                            scaffold=False)
    for page in ("Private/Secret Plan", "Notes/Open Page"):
        target = world.root / f"Knowledge Base/{page}.md"
        target.parent.mkdir(parents=True)
        target.write_text(f"# {page.rsplit('/', 1)[-1]}\n")
    world.append_record(notes, item={"id": "both", "related": ["[[Private/Secret Plan]]", "[[Notes/Open Page]]"],
                                     "page": "[[Private/Secret Plan]]"}, item_key=W1, why="record")
    world.append_record(notes, item={"id": "open", "related": ["[[Notes/Open Page]]"], "page": "[[Notes/Open Page]]"},
                        item_key=W2, why="record")
    statement = ("SELECT n.id, j.value FROM Notes AS n, json_each(n.related) AS j ORDER BY n.id, j.key")
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")

    def both_routes(who):
        unnested = sql(world, statement, who)["rows"]
        pages = sql(world, "SELECT id, page FROM Notes ORDER BY id", who)["rows"]
        with request_scope(who), preview_store(world.root, world.handle):
            typed = invoke_command(command, world.root, action="query", collection=notes,
                                   query={"version": 1, "select": ["id", "related", "page"]})["rows"]
        assert unnested == [[row["id"], link] for row in sorted(typed, key=lambda row: row["id"])
                            for link in row.get("related", [])]
        assert pages == [[row["id"], row.get("page")] for row in sorted(typed, key=lambda row: row["id"])]
        return unnested, pages

    owner_rows, owner_pages = both_routes(OWNER)
    assert len(owner_rows) == 3 and owner_pages[0][1] is not None
    write_scope(world.root, paths="Private/**")
    write_rule(world.root, ceiling=0)
    other_rows, other_pages = both_routes(_external())
    assert len(other_rows) == 2 and other_pages[0] == ["both", None]
    assert "Secret" not in json.dumps(sql(world, statement, _external()))


def test_sql_notes_an_owner_link_returned_as_text_inside_an_object(world):
    collection = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    fields = {
        "id": "{type: string, required: true}",
        "meta": "{type: object, properties: {page: {type: link}}}",
    }
    world.create_collection(
        "Knowledge Base/Records/Field Notes/_collection.md",
        manifest(fields=fields, summary=False, cid=collection, title="Field Notes"),
        why="create",
        scaffold=False,
    )
    link = "[[Unwritten field plan]]"
    world.append_record(collection, item={"id": "sample", "meta": {"page": link}}, item_key=W1, why="record")
    statement = 'SELECT meta FROM "Field Notes"'
    owner_result = sql(world, statement)
    assert json.loads(owner_result["rows"][0][0]) == {"page": link}
    assert owner_result["links_without_page"]["values"] == [link]
    restricted = sql(world, 'SELECT "meta.page" FROM "Field Notes"', _external())
    assert restricted["rows"] == [[None]]
    assert "links_without_page" not in restricted


def test_a_link_nested_in_an_object_reads_like_a_top_level_link_in_members_and_text(world):
    """A member column and the :text relation showed a link one level down as stored: JSON-quoted, and also for
    an audience that cannot read its page, where a top-level link reads absent."""
    notes = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    fields = {"id": "{type: string, required: true}",
              "meta": "{type: object, properties: {n: {type: integer}, page: {type: link}}}"}
    world.create_collection("Knowledge Base/Records/Notes/_collection.md",
                            manifest(fields=fields, summary=False, cid=notes, title="Notes"), why="create",
                            scaffold=False)
    for page in ("Private/Secret Plan", "Notes/Open Page"):
        target = world.root / f"Knowledge Base/{page}.md"
        target.parent.mkdir(parents=True)
        target.write_text(f"# {page.rsplit('/', 1)[-1]}\n")
    world.append_record(notes, item={"id": "both", "meta": {"n": 1, "page": "[[Private/Secret Plan]]"}},
                        item_key=W1, why="record")
    world.append_record(notes, item={"id": "open", "meta": {"n": 2, "page": "[[Notes/Open Page]]"}},
                        item_key=W2, why="record")
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(world.root, world.handle):
        typed = invoke_command(command, world.root, action="query", collection=notes,
                               query={"version": 1, "select": ["id", "meta"]})["rows"]
    owner = sql(world, "SELECT id, meta FROM Notes ORDER BY id")["rows"]
    assert [[key, json.loads(meta)] for key, meta in owner] == [[row["id"], row["meta"]]
                                                                for row in sorted(typed, key=lambda row: row["id"])]
    write_scope(world.root, paths="Private/**")
    write_rule(world.root, ceiling=0)
    members = sql(world, 'SELECT id, "meta.n", "meta.page" FROM Notes ORDER BY id', _external())["rows"]
    assert members == [["both", 1, None], ["open", 2, "[[Notes/Open Page]]"]]
    assert "Secret" not in json.dumps(sql(world, 'SELECT * FROM "Notes:text"', _external()))


def test_a_withheld_field_and_member_are_absent_columns_for_the_recipient(store):
    """A location field, the field that depends on it and a location member are no columns for a recipient
    without a release; the released member of the same object is its own column."""
    from test_collection_field_admission import GUEST
    from test_collection_field_admission import create as create_located

    create_located(store)
    owner_columns = [column["name"] for column in sql(store, "SELECT * FROM Work")["columns"]]
    assert {"place", "label", "mixed"} <= set(owner_columns)
    guest_columns = [column["name"] for column in sql(store, "SELECT * FROM Work", GUEST)["columns"]]
    assert not {"place", "label", "mixed", "mixed.private"} & set(guest_columns)
    assert "mixed.metric" in guest_columns
    assert sql(store, 'SELECT "mixed.metric" FROM Work ORDER BY 1', GUEST)["rows"] == [[1], [2]]
    for name in ("place", "label"):
        error = refused(store, f"SELECT {name} FROM Work", GUEST)
        assert (error["code"], error["expected"]) == ("QUERY_SQL_INVALID", f"no such column: {name}")
    text = sql(store, 'SELECT * FROM "Work:text"', GUEST)
    assert "invented-place" not in json.dumps(text) and "private" not in json.dumps(text)


@pytest.mark.query_deadline
def test_a_call_costs_the_relations_it_names_not_every_collection_in_the_vault(store):
    """Under the shipped interactive budget, each call the first of its kind: a statement that names no relation,
    one that names one, and describe's pages, which list every relation once in ref order. A call that decided
    every collection ran past the budget at this count."""
    cids = [f"00000000-0000-4000-8000-{index:012d}" for index in range(150)]
    for index, cid in enumerate(cids):
        store.create_collection(f"Knowledge Base/Records/Many {index}/_collection.md",
                                manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=cid,
                                         title=f"Many {index}"), why="create", scaffold=False)
    store.append_record(cids[7], item={"id": "seven"}, item_key=W1, why="record")
    assert sql(store, "SELECT 1")["rows"] == [[1]]
    assert sql(store, 'SELECT id FROM "Many 7"')["rows"] == [["seven"]]
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    listed, request = [], {}
    while request is not None:
        with preview_store(store.root, store.handle):
            page = invoke_command(command, store.root, action="query", query={"version": 1, "describe": request})
        listed += [relation["ref"] for relation in page["relations"]]
        request = {"after": page["next_cursor"]} if page["has_more"] else None
    assert listed == [f"ref:{cid}" for cid in sorted(cids)]


def test_collections_hidden_after_a_full_describe_page_read_as_the_end_of_the_list(store, monkeypatch):
    """A page holding exactly as many relations as a page holds, with only hidden collections after it, must say
    has_more: false, as for a vault without them; anything else tells the reader that hidden collections exist."""
    readable = [f"11111111-1111-4111-8111-{index:012d}" for index in range(2)]
    hidden = [f"ffffffff-ffff-4fff-8fff-{index:012d}" for index in range(3)]
    for prefix, cids in (("Open", readable), ("Hidden", hidden)):
        for index, cid in enumerate(cids):
            store.create_collection(f"Knowledge Base/Records/{prefix} {index}/_collection.md",
                                    manifest(fields={"id": "{type: string, required: true}"}, summary=False,
                                             cid=cid, title=f"{prefix} {index}"), why="create", scaffold=False)
    write_scope(store.root, paths="Records/Hidden */**")
    write_rule(store.root, ceiling=0)
    monkeypatch.setattr(governed_sql, "DESCRIBE_PAGE", 2)
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(_external()), preview_store(store.root, store.handle):
        page = invoke_command(command, store.root, action="query", query={"version": 1, "describe": {}})
    assert [relation["ref"] for relation in page["relations"]] == [f"ref:{cid}" for cid in readable]
    assert page["has_more"] is False and "next_cursor" not in page


@pytest.mark.query_deadline
def test_a_reader_who_cannot_read_most_collections_still_pages_through_describe(store, monkeypatch):
    """Collections the reader cannot read sort first and each costs CPU to decide; together they pass the
    interactive budget. Each page ends on its share of the budget, even with nothing listed yet, and no reply
    names a hidden collection, so the reader reaches its own relations instead of a time-limit refusal."""
    import time

    hidden = [f"00000000-0000-4000-8000-{index:012d}" for index in range(60)]
    readable = [f"ffffffff-ffff-4fff-8fff-{index:012d}" for index in range(2)]
    for index, cid in enumerate(hidden):
        store.create_collection(f"Knowledge Base/Records/Hidden {index}/_collection.md",
                                manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=cid,
                                         title=f"Hidden {index}"), why="create", scaffold=False)
    for index, cid in enumerate(readable):
        store.create_collection(f"Knowledge Base/Records/Open {index}/_collection.md",
                                manifest(fields={"id": "{type: string, required: true}"}, summary=False, cid=cid,
                                         title=f"Open {index}"), why="create", scaffold=False)
    write_scope(store.root, paths="Records/Hidden */**")
    write_rule(store.root, ceiling=0)
    build = governed_sql.Catalogue.build

    def costly(self, cid):
        # Deciding a collection costs this much thread CPU, which the deadline measures; 60 pass the budget.
        spent = time.thread_time()
        while time.thread_time() - spent < 0.005:
            pass
        return build(self, cid)

    monkeypatch.setattr(governed_sql.Catalogue, "build", costly)
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    listed, pages, request = [], [], {}
    while request is not None:
        with request_scope(_external()), preview_store(store.root, store.handle):
            page = invoke_command(command, store.root, action="query", query={"version": 1, "describe": request})
        pages.append(page)
        listed += [relation["ref"] for relation in page["relations"]]
        request = {"after": page["next_cursor"]} if page["has_more"] else None
    assert listed == [f"ref:{cid}" for cid in readable] and len(pages) > 1
    assert not any(cid in json.dumps(page) for page in pages for cid in hidden)
    with request_scope(OWNER), preview_store(store.root, store.handle), \
            pytest.raises(OpError) as refused:
        invoke_command(command, store.root, action="query",
                       query={"version": 1, "describe": {"after": pages[0]["next_cursor"]}})
    assert "QUERY_CURSOR_INVALID" in str(refused.value)


def test_a_field_an_import_mapping_classifies_becomes_an_absent_column_for_a_reader_who_read_it(store):
    """A recipient reads ``alias``; the owner's import then maps a location into it. The next statement sees
    no such column, as for a field never declared, and ``SELECT *`` leaves it out."""
    from copy import deepcopy

    from test_collection_field_admission import GUEST
    from test_collection_store_importer import MAPPING, WORKOUT_FIELDS, ndjson, run, setup, start

    fields = WORKOUT_FIELDS + ("    place: {type: object, classification: location, properties: {label: {type: string}}}\n"
                               "    alias: {type: string}\n")
    setup(store, ndjson([{"id": "one", "kind": "invented", "duration_s": 10, "metrics": {"calories": 7, "distance_m": 1},
                          "start": "2026-03-01T00:00:00+00:00", "place": {"label": "invented-place"}}]), fields=fields)
    assert sql(store, "SELECT alias FROM Workouts", GUEST)["rows"] == []
    mapping = deepcopy(MAPPING)
    mapping["fields"].update(place="place", alias="place.label")
    mapping["coverage"]["place"] = {"classification": "location", "subtree": True}
    start(store, OWNER, mapping=mapping)
    run(store)
    error = refused(store, "SELECT alias FROM Workouts", GUEST)
    assert (error["code"], error["expected"]) == ("QUERY_SQL_INVALID", "no such column: alias")
    every = sql(store, "SELECT * FROM Workouts", GUEST)
    assert every["rows"] and not {"alias", "place"} & {column["name"] for column in every["columns"]}
    assert "invented-place" not in json.dumps(every)


def test_a_timeout_names_the_step_that_ran_out_and_a_fix_the_request_accepts(world, monkeypatch):
    """Resolving a statement's relations and listing them each run out of time before any copy starts."""
    monkeypatch.setattr(runtime.Deadline, "expired", lambda _self: runtime.QueryError("QUERY_TIMEOUT"))
    statement = refused(world, "SELECT title FROM Diary")
    assert statement["code"] == "QUERY_COST_LIMIT" and statement["expected"].startswith("resolving the relations")
    assert "execution_profile analytics" in statement["repair"]
    listing = describe_refused(world, {})
    assert (listing["code"], listing["at"]) == ("QUERY_COST_LIMIT", "describe")
    assert listing["expected"].startswith("listing the relations") and "execution_profile" not in listing["repair"]


def test_a_row_only_read_copies_no_stored_values(world, monkeypatch):
    insert = sql_copy.Sandbox.insert
    copied = []

    def observe(sandbox, name, columns, rows):
        copied.extend(value for row in rows for value in row)
        insert(sandbox, name, columns, rows)

    monkeypatch.setattr(sql_copy.Sandbox, "insert", observe)
    assert sql(world, "SELECT count(*) FROM Diary")["rows"] == [[len(DIARY_ROWS)]]
    assert copied == [None] * len(DIARY_ROWS)
    copied.clear()
    assert sql(world, 'SELECT count(*) FROM "Diary:text"')["rows"] == [[len(DIARY_ROWS)]]
    assert copied == [None] * len(DIARY_ROWS)


def test_a_row_only_natural_join_does_not_create_a_join_key(world, monkeypatch):
    plan_for = field_admission.resolve

    def without_keys(operation, stored, *args, **kwargs):
        return replace(plan_for(operation, stored, *args, **kwargs), item_key_withheld=True)

    monkeypatch.setattr(field_admission, "resolve", without_keys)
    # Diary and Sites have no common field once the shared key is withheld.
    statement = "SELECT count(*) FROM Diary NATURAL JOIN Sites"
    assert sql(world, statement)["rows"] == [[len(DIARY_ROWS) * len(SITE_ROWS)]]


def test_a_row_only_natural_join_with_a_cte_uses_only_declared_names(world):
    statement = f'WITH one("ref:{DIARY}:rows") AS (VALUES (1)) SELECT count(*) FROM Diary NATURAL JOIN one'
    assert sql(world, statement)["rows"] == [[len(DIARY_ROWS)]]


def test_a_preview_charges_nothing_for_a_count_a_cached_copy_answers(world):
    """``count(*)`` reads no column; the copy fills one, and the preview prices that copy, cached or not."""
    first = sql(world, "SELECT count(*) FROM Sites")
    assert first["rows"] == [[2]] and sql(world, "SELECT count(*) FROM Sites")["sources"][0]["cached"] is True
    assert sql(world, "SELECT count(*) FROM Sites", mode="preview")["visit_charge"] == 0


def test_query_records_sends_a_statement_without_a_collection_to_the_query_route(tmp_path, monkeypatch):
    """A statement read as a request for the collection inventory, or refused for its missing collection."""
    from test_command_surface_typed_refusals import _serve

    _, call = _serve(tmp_path, monkeypatch)
    answer = call("query_records", {"options": {"query": {"version": 1, "sql": "SELECT 1"}}})
    # This vault keeps its collections in files: the query route refuses, naming the read that still works.
    assert answer["error"]["code"] == "QUERY_UNAVAILABLE" and "filters" in answer["error"]["message"], answer


def test_query_records_with_sql_refuses_an_exact_title_selector(tmp_path, monkeypatch):
    from test_command_surface_typed_refusals import _serve

    _, call = _serve(tmp_path, monkeypatch)
    answer = call("query_records", {"title": "Example", "options": {"query": {"version": 1, "sql": "SELECT 1"}}})
    assert answer["error"]["code"] == "QUERY_ARGUMENT_CONFLICT"
    assert "Remove title" in answer["error"]["message"]


def test_a_statement_without_a_collection_answers_while_the_store_thread_is_busy(service):
    from test_records_reads_last_commit import store_thread_held

    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with store_thread_held(store_runtime._server(service.root)):
        answer = invoke_command(command, service.root, action="query",
                                query={"version": 1, "sql": "SELECT title FROM Work"})
    assert answer["rows"] == [["Canonical"]]


@pytest.mark.parametrize("joined, costly", [(True, False), (False, False), (True, True)],
                         ids=["joined", "unrelated", "late-retry"])
def test_a_write_during_sql_invalidates_only_a_join_contributor(service, monkeypatch, joined, costly):
    from test_collection_store_service import call, sqlite_text

    text = sqlite_text().replace(CID, HIDDEN).replace("title: Work", "title: Places")
    call(service.root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Places"),
         manifest_text=text, why="join target")

    copied, release = Event(), Event()
    execute = sql_worker.Worker.call

    def wait_after_copy(worker, method, **arguments):
        if method == "execute":
            if costly:
                # Each attempt fits on its own. Together they exceed the request's CPU budget.
                deadline = runtime.current_deadline()
                deadline.charge_cpu(deadline.cpu_ms * 0.6)
            if not joined:
                assert not copied.is_set(), "an unrelated append forced the read to start over"
            copied.set()
            assert release.wait(15)
        return execute(worker, method, **arguments)

    monkeypatch.setattr(sql_worker.Worker, "call", wait_after_copy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        statement = "SELECT a.title, b.title FROM Work a CROSS JOIN Places b" if joined else "SELECT title FROM Work"
        answer = pool.submit(call, service.root, "record_memory", action="query",
                             query={"version": 1, "sql": statement})
        try:
            assert copied.wait(10)
            with pytest.raises(OpError) as busy:
                call(service.root, "record_memory", action="query", query={"version": 1, "sql": "SELECT 1"})
            assert busy.value.code == "QUERY_BUSY"
            call(service.root, "record_memory", action="append", collection=HIDDEN,
                 item={"title": "Later"}, why="add a row during the read")
        finally:
            release.set()
        if costly:
            with pytest.raises(OpError) as expired:
                answer.result(timeout=15)
            assert expired.value.code == "QUERY_COST_LIMIT"
        else:
            assert answer.result(timeout=15)["rows"] == ([["Canonical", "Later"]] if joined else [["Canonical"]])


@pytest.mark.parametrize("title", ["Work", "Works"])
def test_a_title_change_rechecks_both_rows_and_suggestions(service, monkeypatch, title):
    """A rename invalidates both a successful title lookup and a suggestion to correct Works to Work."""
    from test_collection_store_service import call, sqlite_text

    guards = call(service.root, "record_memory", action="inspect", collection=CID)["lifecycle_guards"]
    discovered, release = Event(), Event()
    discover = governed_sql.discover

    def wait_for_title(*args):
        try:
            return discover(*args)
        finally:
            discovered.set()
            assert release.wait(15)

    monkeypatch.setattr(governed_sql, "discover", wait_for_title)
    with ThreadPoolExecutor(max_workers=1) as pool:
        answer = pool.submit(call, service.root, "record_memory", action="query", query={
            "version": 1, "sql": f"SELECT title FROM {title}"})
        try:
            assert discovered.wait(10)
            text = sqlite_text().replace("title: Work", "title: Works")
            call(service.root, "record_memory", action="revise", collection=CID, manifest_text=text,
                 why="rename during discovery", **guards)
        finally:
            release.set()
        if title == "Work":
            with pytest.raises(OpError) as missing:
                answer.result(timeout=15)
            assert missing.value.code == "QUERY_SQL_INVALID"
        else:
            assert answer.result(timeout=15)["rows"] == [["Canonical"]]


@pytest.mark.parametrize("change", ["advance", "discard"])
def test_an_open_import_member_invalidates_the_sql_release_without_a_store_commit(derived, change):
    from test_collection_store_derived import at, run_jobs, samples

    from evermatter.collection_store import derived_rows

    day = "2026-11-01"
    writer, _ = derived("live", {f"samples/{day}.json": samples(
        (day, at(day, *((f"{hour:02d}:00", hour) for hour in range(9)))))})
    path = writer.handle.path
    run_jobs(writer, max_batches=1)
    with store_connection.store_reader(path) as reader:
        snapshot = store_connection.SnapshotHandle(path, reader, writer.handle, own_reader=True)
        reader.execute("BEGIN")
        snapshot.pinned_commit = store_connection.pin_commit(reader)

        def releasable():
            with store_connection.store_reader(path) as fresh:
                fresh.execute("BEGIN")
                assert store_connection.pin_commit(fresh) == snapshot.pinned_commit
                return snapshot.release_contributors_current(fresh)

        with snapshot.tracks_release(), preview_store(writer.root, snapshot):
            answer = commands.op_record_memory(writer.root, action="query",
                                               query={"version": 1, "sql": "SELECT count(*) FROM Samples"})
        assert answer["rows"] == [[3]] and releasable()
        if change == "advance":
            run_jobs(writer, max_batches=1)
        else:
            # A replacement file for the same store can be empty before the first member finishes.
            with closing(sqlite3.connect(derived_rows.path(path))) as replacement, replacement:
                replacement.execute("DELETE FROM derived_progress")
                replacement.execute("DELETE FROM derived_collections")
        assert not releasable()


def test_disabled_sql_refuses_while_the_store_thread_is_busy(service, sql_config):
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    entered, release = Event(), Event()

    def occupy_store():
        entered.set()
        assert release.wait(10)

    server = store_runtime._server(service.root)
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with ThreadPoolExecutor(max_workers=1) as pool:
        occupied = pool.submit(server.call, occupy_store)
        try:
            assert entered.wait(5)
            with pytest.raises(OpError) as refusal:
                invoke_command(command, service.root, action="query", query={"version": 1, "sql": "SELECT 1"})
            assert refusal.value.code == "QUERY_UNAVAILABLE"
            assert '{"collections": {"sql_queries": true}}' in refusal.value.as_public_dict()["repair"]
        finally:
            release.set()
            occupied.result(timeout=10)


def test_disabled_sql_refuses_when_the_coordinator_is_unavailable(service, sql_config, monkeypatch):
    sql_config.write_text(json.dumps({"collections": {"sql_queries": False}}))
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with monkeypatch.context() as outage:
        outage.setattr(LeaseCoordinatorClient, "status", _coordinator_unreachable)
        with pytest.raises(OpError) as refusal:
            invoke_command(command, service.root, action="query", query={"version": 1, "describe": {}})
    assert refusal.value.code == "QUERY_UNAVAILABLE"
    assert '{"collections": {"sql_queries": true}}' in refusal.value.as_public_dict()["repair"]


def test_withheld_key_has_no_sql_column_or_text_relation(world, monkeypatch):
    guest = _external()
    plan_for = field_admission.resolve

    def field_plan(operation, stored, *args, **kwargs):
        plan = plan_for(operation, stored, *args, **kwargs)
        if operation.who.audience_id == guest.audience_id and stored.collection_id == DIARY:
            return replace(plan, item_key_withheld=True)
        return plan

    # This fixture supplies the same field plan as a legacy ordered key whose natural key is withheld.
    monkeypatch.setattr(field_admission, "resolve", field_plan)
    assert [K1] in sql(world, "SELECT item_key FROM Diary")["rows"]
    visible = sql(world, "SELECT title FROM Diary ORDER BY title", guest)
    assert ["day one"] in visible["rows"]
    assert refused(world, "SELECT item_key FROM Diary", guest)["expected"] == "no such column: item_key"
    assert refused(world, 'SELECT * FROM "Diary:text"', guest)["code"] == "QUERY_SQL_INVALID"


def test_another_collection_with_the_same_columns_and_row_key_contributes_no_rows(store):
    fields = {"id": "{type: string, required: true}"}
    for cid, title, value in ((CID, "Primary", "first"), (SITES, "Other", "second")):
        store.create_collection(f"Knowledge Base/Records/{title}/_collection.md",
                                manifest(fields=fields, summary=False, cid=cid, title=title),
                                why="create", scaffold=False)
        store.append_record(cid, item={"id": value}, item_key=W1, why="record")
    assert sql(store, "SELECT id FROM Other")["rows"] == [["second"]]
    assert sql(store, 'SELECT id FROM "Primary"')["rows"] == [["first"]]


def test_permission_revocation_prevents_reuse_of_an_existing_target_copy(world):
    guest = _external()
    statement = "SELECT d.title, s.name FROM Diary AS d JOIN Sites AS s ON s.item_key = d.site__ref"
    assert sql(world, statement, guest)["rows"] == [["day one", "North field"]]
    repeated = sql(world, statement, guest)
    assert not any(source["cached"] for source in repeated["sources"])
    write_scope(world.root, paths="Records/Sites/**")
    write_rule(world.root, ceiling=0)
    refusal = refused(world, statement, guest)
    assert refusal["code"] == "QUERY_SQL_INVALID"
    assert "Sites" not in refusal["allowed"]


def test_a_hidden_integer_cannot_overflow_the_callers_sum(store):
    fields = {"id": "{type: string, required: true}", "amount": "{type: integer}"}
    store.create_collection(
        "Knowledge Base/Records/Totals/_collection.md",
        manifest(fields=fields, summary=False, cid=CID, title="Totals"),
        why="invented fixture", scaffold=False,
    )
    amount = 2 ** 62
    guest = _external()
    statement = "SELECT sum(amount) FROM Totals"
    store.append_record(CID, item={"id": "visible", "amount": amount}, item_key=W1, why="record")
    assert sql(store, statement, guest)["rows"] == [[amount]]

    # Each term is exact on its own. Their sum exceeds SQLite's signed integer range.
    store.append_record(CID, item={"id": "hidden", "amount": amount}, item_key=K1, why="record")
    assert refused(store, statement)["expected"] == "integer overflow"
    write_scope(store.root, paths=f"Records/Totals/Items/{K1}.md")
    write_rule(store.root, ceiling=0)
    assert sql(store, statement, guest)["rows"] == [[amount]]


def test_a_withheld_edge_cannot_extend_recursive_reachability(store):
    fields = {"origin": "{type: string, required: true}", "destination": "{type: string, required: true}"}
    store.create_collection(
        "Knowledge Base/Records/Edges/_collection.md",
        manifest(fields=fields, summary=False, cid=CID, title="Edges", natural_key="origin"),
        why="invented fixture", scaffold=False,
    )
    store.append_record(CID, item={"origin": "root", "destination": "branch"}, item_key=W1, why="record")
    store.append_record(CID, item={"origin": "relay", "destination": "terminal"}, item_key=K1, why="record")
    statement = (
        "WITH RECURSIVE reach(node) AS (SELECT 'root' UNION "
        "SELECT e.destination FROM Edges AS e JOIN reach AS r ON e.origin = r.node) "
        "SELECT node FROM reach ORDER BY node"
    )
    guest = _external()
    absent = sql(store, statement, guest)["rows"]
    absent_plan = sql(store, statement, guest, mode="explain")["plan"]
    assert absent == [["branch"], ["root"]]

    store.append_record(CID, item={"origin": "branch", "destination": "relay"}, item_key=K2, why="record")
    assert sql(store, statement)["rows"] == [["branch"], ["relay"], ["root"], ["terminal"]]
    write_scope(store.root, paths=f"Records/Edges/Items/{K2}.md")
    write_rule(store.root, ceiling=0)
    assert sql(store, statement, guest)["rows"] == absent
    assert sql(store, statement, guest, mode="explain")["plan"] == absent_plan


def test_two_uniform_recipients_each_get_a_new_copy_for_each_statement(world):
    first, second = (
        RequestPrincipal(audience_id=normalize_audience(subject=subject, issuer="https://example.invalid"),
                         surface="mcp")
        for subject in ("first-reader", "second-reader")
    )
    statement = "SELECT title FROM Diary ORDER BY title"
    first_cold = sql(world, statement, first)
    assert first_cold["sources"][0]["cached"] is False
    assert sql(world, statement, first)["sources"][0]["cached"] is False

    second_cold = sql(world, statement, second)
    assert second_cold["sources"][0]["cached"] is False
    assert second_cold["rows"] == first_cold["rows"] == [["day one"], ["day three"], ["day two"]]
    assert sql(world, statement, second)["sources"][0]["cached"] is False


def test_a_derived_rebuild_that_finishes_before_release_invalidates_an_unknown_count(derived):
    """Defect: a derived lookup that refused while its rows rebuilt left no release witness, so a describe
    that reported ``rows: unknown`` was still released after the rebuild finished without a store commit."""
    from test_collection_store_derived import finish

    from evermatter.collection_store import derived_rows
    from evermatter.collection_store.writer import CollectionWriter

    writer, job = derived("rebuild-release")
    assert finish(writer, job)["state"] == "complete"
    root, path = writer.root, writer.handle.path
    writer.handle.close()
    for suffix in ("", "-wal", "-shm"):
        derived_rows.path(path).with_name(derived_rows.FILENAME + suffix).unlink(missing_ok=True)
    with store_connection.open_writer(path, lease_check=lambda: True) as handle:
        restarted = CollectionWriter(root, handle)
        with preview_store(root, handle):
            assert derived_rows.step(root, restarted) not in {"done", "idle"}
        with store_connection.store_reader(path) as reader:
            snapshot = store_connection.SnapshotHandle(path, reader, handle, own_reader=True)
            reader.execute("BEGIN")
            snapshot.pinned_commit = store_connection.pin_commit(reader)
            with snapshot.tracks_release(), preview_store(root, snapshot):
                described = commands.op_record_memory(root, action="query",
                                                      query={"version": 1, "describe": {"relation": "Samples"}})
            assert described["relation"]["rows"] == "unknown"
            with preview_store(root, handle):
                for _ in range(16):
                    if derived_rows.step(root, restarted) in {"done", "idle"}:
                        break
                else:
                    raise AssertionError("the rebuild did not settle")
            with store_connection.store_reader(path) as fresh:
                fresh.execute("BEGIN")
                assert store_connection.pin_commit(fresh) == snapshot.pinned_commit
                assert not snapshot.release_contributors_current(fresh)


#: Columns that target() or assess() read and the release position need not compare, each with its reason.
_POSITION_EQUIVALENTS = {
    # The position compares plan_hash, and target() refuses a plan_json whose hash differs.
    ("query_projection_mappings", "plan_json"),
    # The position compares layout_hash, which the published layout is verified against.
    ("typed_encoding_mappings", "layout_json"),
    # target() discards a rollup's flagged-row count; only its identity, name, state and definition matter.
    ("rollup_definitions", "flagged"),
    # An import log entry never changes once written, and the position compares the log's last sequence.
    ("import_members", "row_count_after"),
    ("import_members", "job_id"),
    ("import_members", "member_sha256"),
    ("import_members", "rows_digest"),
    ("import_members", "accepted"),
    ("import_members", "rejected"),
}


def test_the_release_position_compares_every_column_that_target_and_assess_read(derived):
    """Defect: target() or assess() starts reading a column that the release position does not compare, so a
    reply that column shaped is released after it changes without a row commit."""
    from test_collection_store_derived import finish
    from test_collection_store_importer import run as run_jobs

    from evermatter.collection_store import derived_rows

    def reads(conn, call):
        seen = set()

        def record(action, table, column, database, trigger):
            if action == sqlite3.SQLITE_READ and column:
                seen.add((table, column))
            return sqlite3.SQLITE_OK

        conn.set_authorizer(record)
        try:
            call()
        finally:
            conn.set_authorizer(None)
        return seen

    def unmatched(conn, cid):
        goal = derived_rows.target(conn, cid)
        contract = None if goal is None else goal.contract
        read = reads(conn, lambda: derived_rows.target(conn, cid))
        read |= reads(conn, lambda: actions.append(derived_rows.assess(conn, conn, "derived", cid, contract).action))
        # The branches a settled fixture does not reach: a finished member and a revert to the row floor.
        read |= reads(conn, lambda: derived_rows._logs(conn, cid, 1, {"job": "", "sha256": "", "tally": {
            "rows_digest": "", "accepted": 0, "rejected": 0}}))
        read |= reads(conn, lambda: derived_rows._rollups_ready(conn, cid))
        return read - reads(conn, lambda: derived_rows.release_positions(conn, conn, "derived", [cid]))

    writer, job = derived("position-inputs")
    actions = []
    for advance in (lambda: run_jobs(writer, max_batches=1), lambda: finish(writer, job)):
        advance()
        path = writer.handle.path
        with closing(store_connection.open_query_reader(path)) as conn:
            assert derived_rows.attach(conn, path)
            [cid] = [row[0] for row in conn.execute("SELECT collection_id FROM collections WHERE derived=1")]
            missing = unmatched(conn, cid)
        assert missing <= _POSITION_EQUIVALENTS, missing - _POSITION_EQUIVALENTS
    assert actions == ["live", "ready"]


def test_a_foreign_derived_file_reads_as_absent_at_release_as_at_attach(derived):
    """Defect: a derived file that another store wrote reads as absent when the query attaches it, but the release
    check read it as a changed position, so every SQL answer was withheld until the writer replaced the file."""
    from test_collection_store_derived import finish

    from evermatter.collection_store import derived_rows

    writer, job = derived("foreign-file")
    assert finish(writer, job)["state"] == "complete"
    path = writer.handle.path
    writer.handle.close()
    found = derived_rows.path(path)
    for suffix in ("", "-wal", "-shm"):
        found.with_name(derived_rows.FILENAME + suffix).unlink(missing_ok=True)
    with closing(sqlite3.connect(found)) as foreign:
        foreign.executescript("CREATE TABLE derived_collections(collection_id TEXT); "
                              "CREATE TABLE derived_meta(key TEXT, value TEXT); "
                              "INSERT INTO derived_meta VALUES ('store_id', 'another-store');")
    with closing(store_connection.open_query_reader(path)) as conn:
        assert not derived_rows.attach(conn, path)
        [cid] = [row[0] for row in conn.execute("SELECT collection_id FROM collections WHERE derived=1")]
        positions = derived_rows.release_positions(conn, None, "main", [cid])
        conn.execute("BEGIN")
        assert derived_rows.positions_current(conn, path, positions)


def test_the_settings_tool_refuses_an_unreadable_config_with_its_own_code_and_no_path(world, sql_config):
    """Defect: the settings tool cut the config refusal at its first colon, so an agent got an argument error that
    named the owner's absolute config path, or on Windows only its drive letter."""
    from evermatter import memory_settings

    from evermatter import prominence_preferences

    sql_config.write_text('{"collections": {"sql_queries": false},}')
    before = prominence_preferences.inspect(world.root)
    with pytest.raises(OpError) as error, request_scope(owner_principal()):
        # A setting kept in the vault comes first, so a late refusal would follow its write.
        memory_settings.op_memory_settings(world.root, change={"involvement": "light", "link_suggestions": "off"},
                                           context="coding")
    found = error.value.as_public_dict()
    assert found["code"] == "SETTINGS_CONFIG_UNREADABLE" and str(sql_config) not in json.dumps(found)
    assert "repairs" in found["message"]
    assert prominence_preferences.inspect(world.root) == before, "the refusal said nothing changed, but it did"


@pytest.fixture
def runs(store):
    """A Runs collection whose lengths are text in several spellings and whose minutes are numbers."""
    fields = {"id": "{type: string, required: true}", "length": "{type: string}", "minutes": "{type: number}",
              "steps": "{type: string}"}
    store.create_collection("Knowledge Base/Records/Runs/_collection.md",
                            manifest(fields=fields, summary=False, cid=CID, title="Runs"),
                            why="invented fixture", scaffold=False)
    for key, item in ((W1, {"id": "a", "length": "1:30:00", "minutes": 90, "steps": "1200"}),
                      (W2, {"id": "b", "length": "45 min", "minutes": 45, "steps": "3.5e2"}),
                      (W3, {"id": "c", "length": "unknown", "minutes": 0.5})):
        store.append_record(CID, item=item, item_key=key, why="record")
    return store


@pytest.mark.parametrize("statement", [
    "SELECT sum(length) FROM Runs", "SELECT avg(length) FROM Runs", "SELECT TOTAL(length) FROM Runs",
    "SELECT id, sum(length) OVER (ORDER BY id) FROM Runs", "SELECT sum(DISTINCT length) FROM Runs",
    "SELECT sum(length) FILTER (WHERE id = 'b') FROM Runs", "SELECT id, avg(length) FROM Runs GROUP BY id",
    "WITH l AS (SELECT length FROM Runs) SELECT sum(length) FROM l", 'SELECT sum(length) FROM "Runs:text"',
])
def test_a_total_over_text_that_is_no_number_is_refused(runs, statement):
    """SQLite reads the three lengths as 1, 45 and 0, so it would answer with a number that nobody recorded."""
    error = refused(runs, statement)
    assert (error["code"], error["at"]) == ("QUERY_SQL_INVALID", "sql")
    assert "text that is not a number" in error["expected"] and "CAST" in error["repair"]
    total = error["expected"].partition(" reads ")[0]
    assert total in statement and "(" in total and total[-1] == ")"


def test_a_total_over_numbers_and_over_text_that_is_a_number_is_exact(runs):
    result = sql(runs, "SELECT sum(minutes), avg(minutes), sum(steps), total(steps), avg(steps), "
                       "sum(length) FILTER (WHERE id = 'z'), total(length) FILTER (WHERE id = 'z') FROM Runs")
    assert result["rows"] == [[135.5, 135.5 / 3, 1550.0, 1550.0, 775.0, None, 0.0]]
    assert sql(runs, 'SELECT sum(minutes) FROM "Runs:text"')["rows"] == [[135.5]]
    # The repair that the refusal names: the statement itself turns each spelling into minutes.
    assert sql(runs, "SELECT sum(CASE id WHEN 'a' THEN 60 * substr(length, 1, 1) + substr(length, 3, 2) "
                     "WHEN 'b' THEN substr(length, 1, 2) + 0 END) FROM Runs")["rows"] == [[135]]


def test_a_checked_total_keeps_the_callers_names_and_bounds(runs):
    """The check around a total shows in no result name, plan or bound, and a name that quotes the total finds it."""
    result = sql(runs, 'SELECT "sum(minutes)" * 2 AS twice, avg( minutes ) FROM '
                       '(SELECT id, minutes, sum(minutes) FROM Runs)')
    assert [column["name"] for column in result["columns"]] == ["twice", "avg( minutes )"]
    assert result["rows"][0][0] == 271.0
    assert [column["name"] for column in sql(runs, "SELECT sum(minutes) FROM Runs")["columns"]] == ["sum(minutes)"]
    assert "__is_number" not in json.dumps(sql(runs, "SELECT sum(minutes) FROM Runs GROUP BY id", mode="explain"))
    # The check is the worker's own: a caller cannot call it.
    assert "__is_number" in refused(runs, "SELECT __is_number(minutes) FROM Runs")["message"]
    # With the check around each total, this statement is longer than the bound that the caller's own text meets.
    assert sql(runs, f"SELECT {', '.join(['sum(minutes)'] * 1000)} FROM Runs")["rows"] == [[135.5] * 1000]


@pytest.fixture
def odd_names(store):
    """A collection whose title reads like a total, with text lengths of which one is no number."""
    store.create_collection("Knowledge Base/Records/Kilometres/_collection.md",
                            manifest(fields={"id": "{type: string, required: true}", "length": "{type: string}",
                                             "minutes": "{type: number}"},
                                     summary=False, cid=CID, title="Running total (km)"),
                            why="invented fixture", scaffold=False)
    for key, name, length, minutes in ((W1, "a", "12", 90), (W2, "b", "unknown", 45), (W3, "c", "7", 0.5)):
        store.append_record(CID, item={"id": name, "length": length, "minutes": minutes}, item_key=key, why="record")
    return store


@pytest.mark.parametrize(("statement", "columns", "rows"), [
    ('SELECT id, minutes FROM "Running total (km)" ORDER BY id', ["id", "minutes"], [["a", 90], ["b", 45], ["c", 0.5]]),
    ('SELECT total(minutes) FROM "Running total (km)" AS r', ["total(minutes)"], [[135.5]]),
    ('SELECT r.id FROM (SELECT id, sum(minutes) FROM "Running total (km)" GROUP BY id) r ORDER BY r."SUM(minutes)"',
     ["id"], [["c"], ["b"], ["a"]]),
    ("""SELECT id, sum(minutes) AS 'Total (min)' FROM "Running total (km)" GROUP BY id ORDER BY "Total (min)" DESC""",
     ["id", "Total (min)"], [["a", 90], ["b", 45], ["c", 0.5]]),
    ("""SELECT id, sum(minutes) AS 'Sum(minutes)' FROM "Running total (km)" GROUP BY id ORDER BY "sum(minutes)" DESC""",
     ["id", "Sum(minutes)"], [["a", 90], ["b", 45], ["c", 0.5]]),
    ('SELECT id, avg(minutes) AS "sum(minutes)" FROM "Running total (km)" GROUP BY id HAVING sum(minutes) > 1 '
     'ORDER BY "sum(minutes)"', ["id", "sum(minutes)"], [["b", 45], ["a", 90]]),
], ids=["title", "title-and-total", "implied-name", "alias", "alias-as-the-total", "alias-of-another-total"])
def test_a_name_that_reads_like_a_total_is_still_only_a_name(odd_names, statement, columns, rows):
    """Defect: every quoted name that read like a total was rewritten, so a title or an alias was no longer found."""
    found = sql(odd_names, statement)
    assert ([column["name"] for column in found["columns"]], found["rows"]) == (columns, rows)


def test_a_window_total_reads_only_the_rows_that_its_own_filter_keeps(odd_names):
    """Defect: SQLite computes a window total's argument for each row, so text that the FILTER leaves out was refused."""
    ref = f'"ref:{CID}"'
    call = "sum(length) FILTER (WHERE length <> 'unknown') OVER (ORDER BY id)"
    found = sql(odd_names, f"SELECT id, {call} FROM {ref}")
    assert ([column["name"] for column in found["columns"]], found["rows"]) == (["id", call],
                                                                              [["a", 12.0], ["b", 12.0], ["c", 19.0]])
    error = refused(odd_names, f"SELECT id, sum(length) FILTER (WHERE id <> 'a') OVER (ORDER BY id) FROM {ref}")
    assert error["code"] == "QUERY_SQL_INVALID" and "text that is not a number" in error["expected"]


@pytest.mark.parametrize("alias", ["[" * 1500 + "(", "__is_number" + "_" * 250, "total (km)"],
                         ids=["brackets", "underscores", "a-total"])
def test_no_name_of_the_caller_ends_the_request_or_shows_the_check(odd_names, alias):
    """Defect: one alias ran the rewriting out of stack, one made the check's name too long for SQLite, and a common
    table expression named like a total showed the check in the plan."""
    statement = f'WITH "{alias}" AS (SELECT id, sum(minutes) FROM "ref:{CID}" GROUP BY id) ' \
                f'SELECT r.id, k."sum(minutes)" AS "{alias}" FROM "ref:{CID}" r ' \
                f'JOIN "{alias}" k ON k."sum(minutes)" = r.minutes ORDER BY r.id'
    found = sql(odd_names, statement)
    assert ([column["name"] for column in found["columns"]], found["rows"]) == (["id", alias],
                                                                              [["a", 90], ["b", 45], ["c", 0.5]])
    plan = json.dumps(sql(odd_names, statement, mode="explain")["plan"])
    assert "/*__is_number" not in plan and "sum( " not in plan and "total( " not in plan


def test_a_blank_text_is_no_part_of_a_total(odd_names):
    """A person leaves a cell blank: an average that counted it as 0 would be too low."""
    cells = f"""(SELECT CASE id WHEN 'a' THEN '' WHEN 'b' THEN '  ' ELSE '4' END AS cell FROM "ref:{CID}")"""
    assert sql(odd_names, f"SELECT sum(cell), total(cell), avg(cell) FROM {cells}")["rows"] == [[4.0, 4.0, 4.0]]
    # A blank read as 0.0 would turn the exact integer sum into a rounded one.
    exact = f"""SELECT sum(v) FROM (SELECT 9007199254740993 AS v UNION ALL SELECT '' FROM "ref:{CID}")"""
    assert sql(odd_names, exact)["rows"] == [[9007199254740993]]
    nothing = f"SELECT sum(cell), avg(cell), total(cell) FROM {cells} WHERE cell <> '4'"
    assert sql(odd_names, nothing)["rows"] == [[None, None, 0.0]]


def test_the_contract_says_which_reads_of_text_are_not_checked():
    """A caller that knows only the refusal would trust each other number over text."""
    said = governed_sql.sql_contract()["totals"]
    assert "min, max and comparisons over text" in said and "CAST" in said


def test_a_percentage_over_the_name_of_a_count_is_answered(odd_names):
    """Defect: a quoted name that was the argument of a total was rewritten, so a correct statement was refused."""
    found = sql(odd_names, 'SELECT id, 100.0 * "count(*)" / n AS pct FROM (SELECT id, count(*), sum(count(*)) OVER () '
                           f'AS n FROM "ref:{CID}" GROUP BY id) ORDER BY id')
    assert found["rows"] == [["a", 100 / 3], ["b", 100 / 3], ["c", 100 / 3]]
    found = sql(odd_names, 'SELECT "round(minutes, 1)", mean FROM (SELECT round(minutes, 1), avg(round(minutes, 1)) '
                           f'OVER () AS mean FROM "ref:{CID}") ORDER BY 1')
    assert found["rows"] == [[0.5, 135.5 / 3], [45.0, 135.5 / 3], [90.0, 135.5 / 3]]
