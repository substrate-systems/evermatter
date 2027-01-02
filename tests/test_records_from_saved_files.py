"""Records from a saved file (OpenSpec start-records-from-saved-files, tasks 2.1 and 2.2).

Every call goes through the command dispatcher that MCP, REST and the CLI share, on a real temporary collection store,
and every drafted call is sent exactly as the preview returned it, as an agent copies it. The exports are invented: a
club's member list, a training plan about the same members, and lists of venues and countries.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_store_derived import DERIVED
from test_collection_store_derived import derived as derived  # noqa: F401 - the fixture, by name
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_root_store import stored_root as stored_root  # noqa: F401 - the fixture, by name

from evermatter import (
    commands,
    envelope,
    kbdir,
    prominence,
    records,
    structured_collections,
    table_calls,
    vault,
)
from evermatter.collection_store import importer, tokens, typed_storage
from evermatter.collection_store import preview as collection_preview
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.operation_entries import unspell_call
from evermatter.vault_store import mode as store_mode
from evermatter.vault_store import read as store_read
from evermatter.writer_lease import invoke_command
from tests.conftest import bind_root_vault

OWNER = owner_principal(surface="mcp")


@pytest.fixture(autouse=True)
def silent_capture(tmp_path, monkeypatch):
    """The owner's setting at balanced prominence: proactive_capture is silent."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    monkeypatch.delenv("EVERMATTER_SURFACE", raising=False)
    prominence.write_prominence("balanced")
    assert envelope.active()["proactive_capture"] == "silent"
    with request_scope(OWNER):
        yield


def send(store, route):
    """Send one call as the preview spelled it: a grouped command as itself, a public tool through its operation."""
    tool, arguments = route["tool"], route["args"]
    if not any(command.name == tool for command in commands.COMMANDS):
        tool, arguments = unspell_call(tool, arguments, "public")
    command = next(command for command in commands.COMMANDS if command.name == tool)
    with preview_store(store.root, store.handle):
        return invoke_command(command, store.root, **arguments)


def preview(store, source_ref, **request):
    """An import preview without a collection, as the save reply's call sends it."""
    return send(store, {"tool": "record_memory", "args": {
        "action": "import", "import_request": {"mode": "preview", "source_ref": source_ref, **request}}})


def save(store, name, content):
    """A saved export: its bytes under Evidence, where the importer reads a preserved file."""
    path = kbdir.managed_join(f"Evidence/club/{name}")
    target = Path(store.root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def run_import(store, start_route):
    """Send the start call, then drive the job to its end and return its last status."""
    job = send(store, start_route)
    collection = start_route["args"].get("collection") or start_route["args"]["arguments"]["collection"]
    for _ in range(12):
        with preview_store(store.root, store.handle):
            importer.run_jobs(store.root)
        done = send(store, {"tool": "record_memory", "args": {
            "action": "import", "collection": collection,
            "import_request": {"mode": "status", "continuation": job["continuation"]}}})
        if done["state"] != "running":
            return done
    raise AssertionError("the import never finished")


def stored_rows(store, cid):
    return {values["member_id"] if "member_id" in values else values.get("id"): values
            for values in dict(typed_storage.collection_values(store.connection, cid)).values()}


def members(count, *, first=101, fee=12):
    return [{"id": first + n, "name": f"Member {n}", "team": {"name": f"Team {n % 3}"}, "fee": fee,
             "joined": f"2026-01-{n + 1:02d}", "badges": ["swim"]} for n in range(count)]


def club_export(rows):
    return {"club": {"label": "Riverside", "members": rows},
            "venues": [{"code": "pool", "name": "Pool"}, {"code": "hall", "name": "Hall"}]}


def test_an_agent_keeps_an_export_as_records_extends_it_from_a_second_file_and_refreshes_it(store):
    first = save(store, "members-2026-11.json", club_export(members(6)))

    listing = preview(store, first)
    assert [(table["rows_path"], table["rows"]) for table in listing["tables"]["listed"]] == [
        ("club.members[]", 6), ("venues[]", 2)]
    looked = send(store, listing["tables"]["listed"][0]["preview"])
    draft = looked["draft"]
    assert draft["key"]["field"] == "id" and draft["operation"] == "create"
    assert {name: spec["type"] for name, spec in draft["fields"].items()} == {
        "id": "integer", "name": "string", "team_name": "string", "fee": "number", "joined": "string",
        "badges": {"type": "array", "items": {"type": "string"}}}

    created = send(store, draft["create"])
    cid = created["collection_id"]
    assert run_import(store, draft["start"])["state"] == "complete"
    assert len(stored_rows(store, cid)) == 6

    # A person's own field on one row.
    key = next(key for key, values in typed_storage.collection_values(store.connection, cid) if values["id"] == 101)
    version, payload = store.connection.execute(
        "SELECT row_version,payload_hash FROM items WHERE collection_id=? AND item_key=?", (cid, key)).fetchone()
    send(store, {"tool": "record_memory", "args": {
        "action": "update", "collection": cid, "item_key": key, "changes": {"note": "brings the whistle"},
        "new_fields": ["note"], "why": "the person's own note",
        "expected_container_hash": store.inspect_collection(cid)["lifecycle_guards"]["expected_container_hash"],
        "expected_item_version": tokens.item_version(cid, key, version, payload)}})

    # A second file about the same members, in another format and shape: the preview finds the collection. It names
    # the members as the first file does, except one that it spells its own way.
    plan = save(store, "training-plan.csv", "member,name,kind,hours\n" + "".join(
        f"{101 + n},{'Member One' if n == 1 else f'Member {n}'},{'pool' if n % 2 else 'gym'},{n + 1}\n"
        for n in range(6)) + "120,Member X,gym,2\n")
    found = preview(store, plan)
    [match] = found["collections"]["listed"]
    assert (match["collection_id"], match["matching"], match["looked_up"]) == (cid, 6, 7)
    assert match["agreement"] == {"compared_on": ["name"], "agreeing_on": ["name"], "compared": 6, "agreeing": 5}
    extended = send(store, match["extension"]["preview"])["draft"]
    assert extended["operation"] == "revise"
    assert extended["rows"] == {"read": 7, "checked": 7, "match_stored": 6, "match_stored_at_least": None,
                                "would_insert": 1, "would_insert_at_least": None}
    assert "name" in extended["left_out"]["declared_names"]
    assert set(extended["added_fields"]) == {"kind", "hours"}
    send(store, extended["revise"])
    assert run_import(store, extended["start"])["state"] == "complete"

    # A newer export of the first file refreshes through the saved import by name.
    newer = save(store, "members-2026-12.json", club_export(members(6, fee=15)))
    again = send(store, preview(store, newer)["tables"]["listed"][0]["preview"])
    [refresh] = again["collections"]["listed"][0]["refresh"]
    assert refresh["absent"] == []
    request = refresh["preview"]["args"]["import_request"]
    assert run_import(store, {"tool": "record_memory", "args": {
        "action": "import", "collection": cid, "import_request": {**request, "mode": "start"}}})["state"] == "complete"

    rows = stored_rows(store, cid)
    assert len(rows) == 7
    assert rows[101]["fee"] == 15 and rows[101]["note"] == "brings the whistle"
    assert (rows[101]["kind"], rows[101]["hours"]) == ("gym", 1)
    assert rows[102]["name"] == "Member 1"  # the plan's own `name` never overwrote the members' one


@pytest.fixture(params=["nested", "root"])
def any_layout(request, tmp_path, monkeypatch):
    """A collection store on a vault of each layout; `root` is the one a new vault gets."""
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import library_scope

    root = tmp_path / "vault"
    if request.param == "root":
        root.mkdir()
        bind_root_vault(root, monkeypatch)
    else:
        (root / "Knowledge Base").mkdir(parents=True)
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as handle, library_scope():
        yield CollectionWriter(root, handle)


def test_a_saved_table_becomes_records_through_the_drafted_calls_in_either_vault_layout(any_layout):
    """Defect: on a root vault the drafted manifest's `source: Items` read as the vault's top folder, so the preview
    drafted no create: "the drafted manifest is not valid: storage.source must stay under Records"."""
    draft = preview(any_layout, save(any_layout, "loans.csv", "loan_id,title\nL1,Atlas\nL2,Herbal\nL3,Rain\n"))["draft"]

    created = send(any_layout, draft["create"])
    assert run_import(any_layout, draft["start"])["state"] == "complete"
    rows = dict(typed_storage.collection_values(any_layout.connection, created["collection_id"])).values()
    assert sorted(values["loan_id"] for values in rows) == ["L1", "L2", "L3"]


# --- task 2.1: the preview without a collection ---------------------------------------------------------------------


def keep(store, path, **request):
    """Preview one table, create the drafted collection and import it: the three calls of a table that stands alone."""
    draft = preview(store, path, **request)["draft"]
    cid = send(store, draft["create"])["collection_id"]
    assert run_import(store, draft["start"])["state"] == "complete"
    return cid, draft


def test_a_file_with_one_table_goes_on_as_if_the_call_had_named_it(store):
    reply = preview(store, save(store, "fixtures.json", [{"round": n, "home": "Pool"} for n in range(18)]))
    assert [(table["rows_path"], table["rows"]) for table in reply["tables"]["listed"]] == [("[]", 18)]
    assert reply["rows"]["read"] == 18 and reply["draft"]["operation"] == "create"


def test_a_file_without_a_table_says_so(store):
    reply = preview(store, save(store, "labels.json", {"colours": ["red", "green"], "size": 3}))
    assert reply["tables"]["listed"] == [] and "no table" in reply["outcome"] and "draft" not in reply


def test_a_caller_who_may_not_preview_gets_the_refusal_a_preview_with_a_collection_gives(store):
    path = save(store, "fixtures.json", [{"round": n} for n in range(3)])
    cid, _ = keep(store, path)
    reader = RequestPrincipal(audience_id="shared-reader", surface="mcp")
    with request_scope(reader), pytest.raises(Exception) as without_collection:
        preview(store, path)
    with request_scope(reader), pytest.raises(Exception) as with_collection:
        send(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid, "import_request": {
            "mode": "preview", "source_ref": path, "format": "json-document", "mapping": {"rows": "[]"}}}})
    assert type(without_collection.value) is type(with_collection.value)
    assert str(without_collection.value) == str(with_collection.value)


def test_a_newer_export_finds_its_collection_with_the_call_through_its_saved_import(store):
    cid, _ = keep(store, save(store, "loans-1.csv", "id,title,due\n1,Atlas,2026-12-01\n2,Herbal,2026-12-03\n"))
    reply = preview(store, save(store, "loans-2.csv", "id,title,due\n1,Atlas,2026-12-08\n2,Herbal,2026-12-03\n"))
    [match] = reply["collections"]["listed"]
    assert (match["collection_id"], match["matching"]) == (cid, 2)
    assert [entry["absent"] for entry in match["refresh"]] == [[]] and "extension" not in match


def test_a_newer_export_that_leaves_out_an_empty_field_names_it_absent_without_an_extension(store):
    cid, _ = keep(store, save(store, "loans-1.json", [{"id": 1, "title": "Atlas", "note": "torn"}, {"id": 2, "title": "Herbal"}]))
    reply = preview(store, save(store, "loans-2.json", [{"id": 1, "title": "Atlas"}, {"id": 2, "title": "Herbal"}]))
    [match] = reply["collections"]["listed"]
    assert [entry["absent"] for entry in match["refresh"]] == [["note"]] and "extension" not in match


def test_a_refresh_says_which_fields_it_clears_and_on_how_many_matched_rows(store):
    """Defect: a refresh clears each mapped field that a row lacks, and the preview only counted the absent paths."""
    cid, _ = keep(store, save(store, "loans-1.json", [{"id": 1, "title": "Atlas", "note": "torn"},
                                                      {"id": 2, "title": "Herbal"}, {"id": 3, "title": "Maps", "note": "wet"}]))
    newer = save(store, "loans-2.json", [{"id": 1, "title": "Atlas"}, {"id": 2, "title": "Herbal"},
                                         {"id": 3, "title": "Maps", "note": "dry"}])
    [refresh] = preview(store, newer)["collections"]["listed"][0]["refresh"]
    assert (refresh["clears"], refresh["checked"]) == ({"note": 1}, 3)
    request = {**refresh["preview"]["args"]["import_request"], "mode": "start"}
    run_import(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid, "import_request": request}})
    assert "note" not in stored_rows(store, cid)[1]  # what the preview said the refresh would clear, it cleared


def test_another_file_in_the_same_format_row_path_and_id_offers_both_calls(store):
    # In two rows the integer `credits` is unique by accident; the key is the first candidate in column order.
    keep(store, save(store, "modules.csv", "id,name,credits\nm1,Soil,3\nm2,Animals,5\n"))
    reply = preview(store, save(store, "plan.csv", "id,name,kind,hours\nm1,Soil,core,40\nm2,Animals,trip,8\n"))
    [match] = reply["collections"]["listed"]
    assert [entry["absent"] for entry in match["refresh"]] == [["credits"]]
    assert match["extension"]["new_paths"] == ["hours", "kind"]


def test_two_lists_of_one_shape_with_no_equal_id_are_not_matched(store):
    keep(store, save(store, "countries.csv", "id,name\nPT,Portugal\nES,Spain\n"))
    reply = preview(store, save(store, "venues.csv", "id,name\nv1,Pool\nv2,Hall\n"))
    assert reply["collections"]["listed"] == []


# --- task 2.2: one case for each draft rule that branches -----------------------------------------------------------


def drafted(store, rows, name="export.json", **request):
    return preview(store, save(store, name, rows), **request)["draft"]


def test_the_key_passes_over_a_title_unique_by_accident_and_lists_it(store):
    notices = [{"title": f"Notice {n}", "score": n + 0.5, "id": n} for n in range(9)]
    draft = drafted(store, notices)
    assert draft["key"]["field"] == "id" and draft["key"]["other_candidates"] == ["title"]
    assert "can never change" in draft["key"]["note"]


def test_a_draft_with_another_key_candidate_asks_to_check_the_key_in_the_file_before_the_create(store):
    """Defect: one-word titles, unique by accident, took the key from call numbers with spaces, and the draft's next
    asked for no review although a key can never change."""
    draft = drafted(store, "call_no,title,shelf\nQA 76,Dune,A\nPR 6019,Emma,A\nPS 3545,Ulysses,B\n", "catalogue.csv")
    assert {draft["key"]["path"], *draft["key"]["other_candidates"]} == {"call_no", "title"}
    check, send_create = draft["next"].index("natural_key"), draft["next"].index("send the create call")
    assert "call_no" in draft["next"][:check] and "title" in draft["next"][:check] and check < send_create


def test_no_field_that_can_be_the_key_drafts_nothing(store):
    draft = drafted(store, [{"team": "A", "points": 3}, {"team": "A", "points": 3}, {"points": 2}])
    assert "no field can be the key" in draft["none"] and "create" not in draft


def test_a_refresh_with_a_fraction_imports_through_the_saved_import(store):
    cid, draft = keep(store, save(store, "fees-1.json", [{"id": 1, "fee": 12}, {"id": 2, "fee": 9}]))
    assert draft["fields"]["fee"]["type"] == "number"
    newer = save(store, "fees-2.json", [{"id": 1, "fee": 2.5}, {"id": 2, "fee": 9}])
    request = {"mode": "start", "source_ref": newer, "mapping": draft["start"]["args"]["import_request"]["mapping"]}
    done = run_import(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid,
                                                                 "import_request": request}})
    assert done["rows"]["rejected"] == 0 and stored_rows(store, cid)[1]["fee"] == 2.5


def test_a_path_with_mixed_types_is_left_out_and_listed(store):
    draft = drafted(store, [{"id": 1, "size": 4}, {"id": 2, "size": "large"}])
    assert "size" not in draft["fields"] and draft["left_out"]["mixed_types"] == ["size"]


def test_two_paths_that_would_share_a_name_each_keep_their_own(store):
    draft = drafted(store, [{"id": n, "name": f"Class {n}", "teacher": {"name": f"T{n}"}} for n in range(2)])
    assert {name: spec["path"] for name, spec in draft["fields"].items()} == {
        "id": "id", "name": "name", "teacher_name": "teacher.name"}


def test_csv_text_gives_a_type_only_when_every_filled_cell_parses_as_it(store):
    rows = "ref,code,amount,paid,day\n" + "".join(
        f"r{n},{'12a' if n == 3 else '12'},{n}.5,{'true' if n % 2 else 'false'},2026-11-0{n + 1}\n" for n in range(5))
    types = {name: spec["type"] for name, spec in drafted(store, rows, "ledger.csv")["fields"].items()}
    assert types == {"ref": "string", "code": "string", "amount": "number", "paid": "boolean", "day": "date"}


def test_the_fields_a_time_mapping_names_are_declared(store):
    rows = [{"id": n, "kickoff": f"2026-03-0{n + 1}T15:00"} for n in range(2)]
    time_mapping = {"from": [{"instant": "kickoff", "zone": "Europe/Lisbon", "fold": "earlier"}], "instant": "starts_at",
                    "local_date": "match_day"}
    draft = drafted(store, rows, mapping={"rows": "[]", "time": time_mapping})
    assert draft["fields"]["kickoff"]["type"] == "string"  # the text stays as it is
    assert (draft["fields"]["starts_at"]["type"], draft["fields"]["match_day"]["type"]) == ("datetime", "date")


def survey(columns, rows=3):
    """A wide table: one answer per question, each different from every other."""
    return [{"id": n, **{f"q{i:03d}": f"{i}/{n}" for i in range(1, columns)}} for n in range(rows)]


def kept(store, draft):
    """Send a draft's create and start, and return its collection's rows by id."""
    cid = send(store, draft["create"])["collection_id"]
    assert run_import(store, draft["start"])["state"] == "complete"
    return stored_rows(store, cid)


def test_every_column_of_a_file_of_80_columns_is_kept(store):
    table = survey(80)
    draft = drafted(store, table)
    assert len(draft["fields"]) == 80 and draft["left_out"]["beyond_128"] == []
    assert "keep_the_rest" not in draft["left_out"]
    assert kept(store, draft) == {row["id"]: row for row in table}


def test_columns_beyond_what_a_collection_holds_are_named_with_the_call_that_keeps_them(store):
    """`test_records_preview_served.py` sends the further creates: a store without its service takes only the first."""
    table = survey(300)
    draft = drafted(store, table)
    assert structured_collections.MAX_SCHEMA_FIELDS == 128  # the collection's own limit: the import adds none
    left = draft["left_out"]
    assert len(draft["fields"]) == 128 and len(left["beyond_128"]) == 172
    assert "172 columns are not in this draft" in left["beyond_says"]
    held = {row["id"]: {name: row[name] for name in draft["fields"]} for row in table}
    assert kept(store, draft) == held
    rest = send(store, left["keep_the_rest"])["draft"]
    assert rest["key"]["path"] == "id" and rest["title_numbered"] is True
    assert [name for name in rest["fields"] if name != "id"] == left["beyond_128"][:127]


def test_a_file_whose_rows_are_keyed_by_ids_gets_a_short_reply_that_says_so(store):
    """Defect: each id is a column, so the reply listed every one and led through a collection for each 127 of them."""
    table = [{"id": n, **{f"person-{n}-{i:03d}": i for i in range(600)}} for n in range(3)]
    draft = preview(store, save(store, "visits.json", table))["draft"]
    left = draft["left_out"]
    assert len(left["beyond_128"]) == 200 and left["beyond_128_count"] == 1673
    assert "keep_the_rest" not in left and "one row per thing" in left["beyond_says"] and "'person-0-126'" in left["beyond_says"]
    assert "left_out.beyond_says" in draft["next"]
    page = send(store, left["more_columns"])
    assert next(iter(page["fields"])) == "person-0-327" and left["beyond_128"][-1] == "person-0-326"


def test_a_preview_of_more_paths_than_it_follows_says_so_on_its_last_page(store):
    path = save(store, "visits.json", [{"id": n, **{f"p{i:05d}": i for i in range(12_000)}} for n in range(2)])
    first = preview(store, path, mapping={"rows": "[]"})
    assert first["truncated"]["fields"] is True and "more than 10000 paths" in first["paths_left"]["beyond"]
    last = preview(store, path, mapping={"rows": "[]"}, after="p09989")
    assert list(last["fields"])[-1] == "p09998" and last["paths_left"] == {"beyond": first["paths_left"]["beyond"]}
    assert last["truncated"]["fields"] is True


def test_the_further_collection_keeps_the_name_that_the_agent_gave_the_key(store):
    path = save(store, "answers.json", survey(130))
    draft = preview(store, path, mapping={"rows": "[]", "fields": {"person": "id"}}, title="Answers")["draft"]
    rest = send(store, draft["left_out"]["keep_the_rest"])["draft"]
    assert set(rest["fields"]) == {"person", "q128", "q129"} and rest["title"] == "Answers"


def test_the_targets_of_a_time_mapping_have_their_place_in_a_full_collection(store):
    rows = [{**row, "kickoff": f"2026-03-0{n + 1}T15:00"} for n, row in enumerate(survey(140))]
    time_mapping = {"from": [{"instant": "kickoff", "zone": "Europe/Lisbon", "fold": "earlier"}], "instant": "starts_at",
                    "local_date": "match_day"}
    draft = drafted(store, rows, mapping={"rows": "[]", "time": time_mapping})
    assert len(draft["fields"]) == 128 and {"starts_at", "match_day"} <= set(draft["fields"])
    assert draft["left_out"]["beyond_128"][-1] == "kickoff"


def test_a_second_import_under_the_same_key_fills_the_columns_that_the_first_one_left_out(store, monkeypatch):
    """A file that an earlier release cut at its 64th column: the same file, imported again, brings the rest."""
    table = survey(80)
    path = save(store, "export.json", table)
    with monkeypatch.context() as earlier:
        earlier.setattr(importer, "MAX_MAPPED_FIELDS", 64)
        first = preview(store, path)["draft"]
        cid = send(store, first["create"])["collection_id"]
        assert run_import(store, first["start"])["state"] == "complete"
        assert len(stored_rows(store, cid)[1]) == 64
    [match] = preview(store, path)["collections"]["listed"]
    assert len(match["extension"]["new_paths"]) == 16
    extended = send(store, match["extension"]["preview"])["draft"]
    assert len(extended["added_fields"]) == 16 and extended["left_out"]["beyond_128"] == []
    send(store, extended["revise"])
    done = run_import(store, extended["start"])
    assert (done["state"], done["rows"]["inserted"], done["rows"]["updated"]) == ("complete", 0, 3)
    assert stored_rows(store, cid) == {row["id"]: row for row in table}


def test_an_extension_of_a_full_collection_offers_a_further_collection_for_the_rest(store):
    kept(store, drafted(store, survey(120), "first.json"))
    more = [{"id": n, **{f"q{i:03d}": f"{i}/{n}" for i in (1, 2)}, **{f"x{i:02d}": f"x{i}/{n}" for i in range(20)}}
            for n in range(3)]
    path = save(store, "second.json", more)
    [match] = preview(store, path)["collections"]["listed"]
    extended = send(store, match["extension"]["preview"])["draft"]
    assert len(extended["added_fields"]) == 8 and len(extended["left_out"]["beyond_128"]) == 12
    rest = send(store, extended["left_out"]["keep_the_rest"])["draft"]
    assert set(rest["fields"]) == {"id", *(f"x{i:02d}" for i in range(8, 20))}


def test_a_column_that_no_mapping_can_name_is_said_and_the_others_are_kept(store):
    question = "How often " + "and why " * 40
    draft = drafted(store, f"ref,note,{question}\n" + "".join(f"r{n},text {n},yes\n" for n in range(3)), "form.csv")
    assert set(draft["fields"]) == {"ref", "note"}
    assert draft["left_out"]["unnameable"] == [question[:80]]
    assert "rename it in a copy of the file" in draft["left_out"]["unnameable_says"]
    dotted = drafted(store, [{"id": n, "a.b": "x"} for n in range(2)], "dots.json")
    assert dotted["left_out"]["unnameable"] == ["a.b"]


def test_two_tables_of_one_file_draft_two_collections(store):
    path = save(store, "match.json", {"home": {"players": [{"id": n} for n in range(11)]},
                                      "away": {"players": [{"id": n} for n in range(11)]}})
    listed = preview(store, path)["tables"]["listed"]
    drafts = [send(store, table["preview"])["draft"] for table in listed]
    assert len({draft["title"] for draft in drafts}) == 2
    assert len({draft["create"]["args"]["manifest_path"] for draft in drafts}) == 2


def test_a_field_the_agent_names_keeps_its_name_and_path(store):
    rows = [{"id": n, "place": {"name": f"Hall {n}"}, "day": "Mon"} for n in range(2)]
    draft = drafted(store, rows, mapping={"rows": "[]", "fields": {"venue": "place.name"}})
    assert draft["fields"]["venue"]["path"] == "place.name" and "place_name" not in draft["fields"]
    assert "name" not in draft["fields"]


def collection(store, title, fields, natural_key, *, layout="block"):
    """A store collection made by hand, as an owner makes one."""
    cid = f"0b7e3c52-6d1a-4f0e-9b8c-{abs(hash(title)) % 10**12:012d}"
    declared = ("  fields:\n" + "".join(f"    {name}: {{type: {kind}}}\n" for name, kind in fields.items())
                if layout == "block" else
                "  fields: {" + ", ".join(f"{name}: {{type: {kind}}}" for name, kind in fields.items()) + "}\n")
    store.create_collection(
        f"Knowledge Base/Records/{title}/_collection.md",
        f"---\ntype: collection\nexomem_id: {cid}\ntitle: {title}\nsemantic_profile: records\n"
        "collection_version: 1\nschema_version: 1\nlifecycle: active\nstorage:\n"
        "  strategy: markdown-items\n  source: Items\n  format_version: 1\n"
        f"item_schema:\n  natural_key: {json.dumps(natural_key)}\n{declared}---\n",
        why="fixture", scaffold=False,
    )
    return cid


def extend(store, cid, path, mapping):
    return send(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid, "import_request": {
        "mode": "preview", "source_ref": path, "mapping": mapping, "draft": "revise"}}})["draft"]


def test_a_key_of_several_fields_drafts_no_extension(store):
    cid = collection(store, "Slots", {"day": "string", "room": "string"}, ["day", "room"])
    path = save(store, "slots.csv", "day,room,size\nMon,A,3\nTue,B,4\n")
    assert extend(store, cid, path, {})["none"] == "the collection's key has several fields"


def test_a_derived_collection_says_so_and_drafts_no_extension(derived):
    """A derived collection takes export members only, and its refusal says so before any draft is made."""
    writer, _job = derived("no-extension")
    path = save(writer, "days.csv", "day,steps\n2026-11-01,400\n2026-11-02,500\n")
    with request_scope(OWNER), preview_store(writer.root, writer.handle), pytest.raises(Exception) as refused:
        invoke_command(next(command for command in commands.COMMANDS if command.name == "record_memory"), writer.root,
                       action="import", collection=DERIVED,
                       import_request={"mode": "preview", "source_ref": path, "mapping": {"fields": {"day": "day"}}})
    assert "derived" in str(refused.value)


def test_a_manifest_whose_fields_are_not_one_per_line_drafts_no_extension(store):
    cid = collection(store, "Rooms", {"code": "string"}, ["code"], layout="flow")
    path = save(store, "rooms.csv", "code,seats\nA,3\nB,4\n")
    assert "cannot be edited in place" in extend(store, cid, path, {"fields": {"code": "code"}})["none"]


def test_no_candidate_that_matches_a_stored_key_drafts_no_extension(store):
    cid = collection(store, "Rooms", {"code": "string"}, ["code"])
    path = save(store, "rooms.csv", "code,seats\nA,3\nB,4\n")
    draft = extend(store, cid, path, {})
    assert "matches a stored key" in draft["none"] and "revise" not in draft


def test_an_extension_waits_for_a_running_or_paused_import_and_not_for_a_stranded_one(store):
    first = save(store, "modules.csv", "id,name\nm1,Soil\nm2,Animals\n")
    cid, _ = keep(store, first, natural_key="id")
    newer = save(store, "modules-newer.csv", "id,name\nm1,Soil\nm2,Animals II\n")
    job = send(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid, "import_request": {
        "mode": "start", "source_ref": newer, "mapping": "modules"}}})
    plan = save(store, "plan.csv", "id,kind\nm1,core\nm2,trip\n")
    running = extend(store, cid, plan, {"fields": {"id": "id"}})
    assert "running" in running["none"] and running["status"]["args"]["import_request"]["mode"] == "status"
    job_id = job["continuation"].removeprefix("import-job:")
    store.connection.execute("UPDATE import_jobs SET state='partial', reason='time_cap' WHERE job_id=?", (job_id,))
    paused = extend(store, cid, plan, {"fields": {"id": "id"}})
    assert "paused" in paused["none"] and "revise" not in paused
    # A revise moves the manifest on, so the paused job can never continue: it holds nothing back.
    store.connection.execute("UPDATE import_jobs SET binding_json=json_set(binding_json,'$.target.manifest_hash','old') "
                             "WHERE job_id=?", (job_id,))
    assert extend(store, cid, plan, {"fields": {"id": "id"}})["operation"] == "revise"


def test_under_advisory_capture_the_draft_states_the_save_reply_rule_to_propose_it(store):
    """Defect: the draft mapped the capture setting to its own words beside the save reply's rule, and they differed."""
    envelope.set_disposition("proactive_capture", "advisory")
    draft = drafted(store, [{"id": 1}, {"id": 2}])
    assert draft["proactive_capture"] == "advisory"
    assert draft["next"].startswith(table_calls.keep_rule()) and "after they confirm" in draft["next"]


def test_under_advisory_capture_the_create_sent_after_the_person_confirms_is_kept(store):
    """Defect: the drafted create always carried automatic: true, which only silent capture allows, so the create that
    the person confirmed was refused."""
    envelope.set_disposition("proactive_capture", "advisory")
    cid, _draft = keep(store, save(store, "loans.csv", "id,title\n1,Atlas\n2,Herbal\n"))
    assert sorted(row["title"] for row in stored_rows(store, cid).values()) == ["Atlas", "Herbal"]


def test_a_title_that_breaks_a_line_drafts_no_create(store):
    """Defect: the draft took a title with a line separator, which `new_collection` refuses, and the create kept it in
    the manifest, where it starts a second line."""
    draft = preview(store, save(store, "loans.csv", "id,title\n1,Atlas\n2,Herbal\n"), title="Loans\u2028export")["draft"]
    assert "create" not in draft and "title" in draft["none"]


def test_a_key_named_as_a_list_of_one_field_is_taken(store):
    """Defect: a collection's natural_key is a list, so an agent sends that shape, and the preview refused it."""
    path = save(store, "loans.csv", "id,code,title\n1,A1,Atlas\n2,B2,Herbal\n")
    assert preview(store, path, natural_key=["code"])["draft"]["key"]["field"] == "code"


def test_the_start_reply_carries_the_status_call_to_send(store):
    """Defect: the start reply named no status call, so agents guessed one and sent it to the wrong tool."""
    draft = preview(store, save(store, "loans.csv", "id,title\n1,Atlas\n2,Herbal\n"))["draft"]
    send(store, draft["create"])
    started = send(store, draft["start"])
    with preview_store(store.root, store.handle):
        importer.run_jobs(store.root)
    status = send(store, started["status"])
    assert (status["mode"], status["continuation"], status["state"]) == ("status", started["continuation"], "complete")


def test_a_draft_from_a_saved_source_takes_the_original_file_name_as_its_title(store):
    """Defect: a Source keeps its file under a dated slug, and the draft took that slug as the collection's title."""
    path = "Knowledge Base/Sources/Datasets/2026-12-05-loans-export.csv"
    (Path(store.root) / path).parent.mkdir(parents=True, exist_ok=True)
    (Path(store.root) / path).write_text("id,title\n1,Atlas\n2,Herbal\n", encoding="utf-8")
    # The page beside the file, as a Source save writes it.
    (Path(store.root) / f"{path}.md").write_text(
        "---\ntype: source\ntitle: Loans export\nsource_type: dataset-export\n"
        f"evidence_file: {path}\noriginal_filename: loans-2026.csv\n---\n\n# Loans export\n", encoding="utf-8")
    assert preview(store, path)["draft"]["title"] == "loans-2026"


def test_a_draft_whose_read_a_row_that_does_not_parse_stopped_says_so(store):
    """Defect: a read that a malformed row stopped was reported as cut by the time limit."""
    rows = ",".join(json.dumps({"id": n, "name": f"Member {n}"}) for n in range(150))
    reply = preview(store, save(store, "members.json", f"[{rows} oops]"), mapping={"rows": "[]"})
    assert reply["draft"]["from"] == "the first 150 rows: the next row does not parse (IMPORT_SOURCE_MALFORMED)"


def test_a_preview_that_does_not_ask_for_the_extension_drafts_no_revise(store):
    """Defect: every mapping object drafted a revise, so a refresh drafted a second copy of its saved import, and an
    agent checking a mapping of 2 of 6 columns got a revise that added the other 4."""
    cid, _ = keep(store, save(store, "loans-1.csv", "id,title,due,shelf,fine,note\n1,Atlas,2026-12-01,A,0,x\n"
                                                    "2,Herbal,2026-12-03,B,1,y\n"))
    newer = save(store, "loans-2.csv", "id,title,due,shelf,fine,note\n1,Atlas,2026-12-08,A,0,x\n2,Herbal,2026-12-03,B,1,y\n")
    [refresh] = preview(store, newer)["collections"]["listed"][0]["refresh"]
    assert "draft" not in send(store, refresh["preview"])
    checked = send(store, {"tool": "record_memory", "args": {"action": "import", "collection": cid, "import_request": {
        "mode": "preview", "source_ref": newer, "mapping": {"fields": {"id": {"from": "id", "type": "integer"},
                                                                       "title": "title"}}}}})
    assert "draft" not in checked


# --- review follow-ups: the store-bound source guard and the carried-over nested spelling -----------------------------


def _set_store_mode(writer, mode):
    """The rollback's own write, outside the reader's transaction as it is outside its process."""
    with sqlite3.connect(writer.handle.path) as connection:
        connection.execute("UPDATE store_mode SET mode = ? WHERE id = 1", (mode,))
        connection.commit()


def _write_store_pages_back(root, writer):
    """The rollback's file half: every stored page at its own path, with the bytes the store holds."""
    for relative, body in writer.connection.execute("SELECT path, body FROM store_pages"):
        target = Path(root) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(body))


def test_a_source_bound_in_a_store_rollback_window_refuses_as_a_changed_binding(stored_root):
    """Defect: a rollback commits the store's file mode while a held answer still says store; a bound
    caller's source resolution in that window let VAULT_STORE_NOT_ACTIVE escape raw instead of refusing
    like a lost binding."""
    evidence = commands.op_preserve_evidence(
        stored_root, scope="Club", category="Exports", filename="loans.md",
        content="| loan_id | title |\n| --- | --- |\n| L1 | Atlas |\n| L2 | Herbal |\n",
    )
    path = evidence["path"]
    assert store_read.serves(stored_root, path)  # the answer a rollback's committed flip makes stale
    writer = collection_preview._BOUND.get()[1]
    released = SimpleNamespace(allows_file=lambda relative, content_sha256=None: True)

    with store_mode.read_mode_scope(stored_root):  # a request that already holds store mode, as a bound job's does
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_mode SET mode = 'file' WHERE id = 1")
        with pytest.raises(structured_collections.CollectionError, match="IMPORT_SOURCE_NOT_FOUND"):
            importer.resolve_source(stored_root, released, path)


def test_a_bulk_row_s_source_in_a_store_rollback_window_resolves_through_the_current_mode(stored_root):
    """A real rollback writes the pages back before its records agree; the retried read resolves there."""
    evidence = commands.op_preserve_evidence(
        stored_root, scope="Club", category="Exports", filename="loans.md",
        content="| loan_id | title |\n| --- | --- |\n| L1 | Atlas |\n",
    )
    writer = collection_preview._BOUND.get()[1]
    with store_mode.read_mode_scope(stored_root):
        _set_store_mode(writer, "file")
        _write_store_pages_back(stored_root, writer)
        resolved = records._resolve_bulk_source(stored_root, evidence["path"], lambda _relative: True, {})

    assert resolved is not None
    assert resolved.path == evidence["path"]
    assert resolved.guard.leaf_policy == "content"


def test_a_bulk_upsert_whose_store_flip_lands_after_the_source_gate_resolves_the_file(stored_root, monkeypatch):
    """Defect: the gate resolved the stored source, then the rollback landed before the bulk read; the raw
    not-active answer escaped and failed the whole upsert instead of the read running once more in file mode."""
    from test_collection_store_writer import CID, manifest_text

    evidence = commands.op_preserve_evidence(
        stored_root, scope="Club", category="Exports", filename="loans.md",
        content="| loan_id | title |\n| --- | --- |\n| L1 | Atlas |\n",
    )
    writer = collection_preview._BOUND.get()[1]
    writer.create_collection("Records/Work/_collection.md", manifest_text(), why="fixture", scaffold=False)
    real_resolve = records.resolve_preserved_source
    flipped = False

    def resolve_then_flip(root, reference, released):
        nonlocal flipped
        found = real_resolve(root, reference, released)
        if found is not None and not flipped:
            flipped = True
            _set_store_mode(writer, "file")
            _write_store_pages_back(stored_root, writer)
        return found

    monkeypatch.setattr(records, "resolve_preserved_source", resolve_then_flip)
    generation, audit_head = writer.connection.execute(
        "SELECT generation, audit_head FROM collections WHERE collection_id = ?", (CID,)
    ).fetchone()
    expected = tokens.container_hash(CID, generation, audit_head)
    with store_mode.read_mode_scope(stored_root):
        result = writer.bulk_upsert_records(
            CID, rows=[{"item": {"title": "One"}}], why="import",
            expected_container_hash=expected, source=evidence["path"],
        )

    assert flipped
    assert [row["outcome"] for row in result["rows"]] == ["inserted"]
    assert result["counts"]["rejected"] == 0


def test_a_second_not_active_answer_is_the_unsettled_refusal_on_import_and_bulk(stored_root, monkeypatch):
    """The store can activate again between the first refusal and the retry, then roll back again; both
    source paths answer the retryable unsettled refusal rather than the store's raw not-active error."""
    evidence = commands.op_preserve_evidence(
        stored_root, scope="Club", category="Exports", filename="loans.md",
        content="| loan_id | title |\n| --- | --- |\n| L1 | Atlas |\n",
    )
    writer = collection_preview._BOUND.get()[1]
    real_forget = store_mode.forget_read_mode
    real_snapshot = store_read.snapshot

    def reactivate_after_forgetting(root):
        real_forget(root)
        if Path(root) == stored_root:
            _set_store_mode(writer, "store")

    @contextmanager
    def rollback_again_before_snapshot(root, *args, **kwargs):
        if Path(root) == stored_root:
            _set_store_mode(writer, "file")
        with real_snapshot(root, *args, **kwargs) as view:
            yield view

    monkeypatch.setattr(store_mode, "forget_read_mode", reactivate_after_forgetting)
    monkeypatch.setattr(store_read, "snapshot", rollback_again_before_snapshot)
    released = SimpleNamespace(allows_file=lambda relative, content_sha256=None: True)

    with store_mode.read_mode_scope(stored_root):
        _set_store_mode(writer, "file")
        with pytest.raises(structured_collections.CollectionError) as import_refusal:
            importer.resolve_source(stored_root, released, evidence["path"])
    with store_mode.read_mode_scope(stored_root):
        _set_store_mode(writer, "file")
        with pytest.raises(structured_collections.CollectionError) as bulk_refusal:
            records._resolve_bulk_source(stored_root, evidence["path"], lambda _relative: True, {})

    for refusal in (import_refusal.value, bulk_refusal.value):
        assert refusal.code == "IMPORT_SOURCE_UNSETTLED"
        assert refusal.reason == "the vault's storage mode changed while the source was being read"
        assert refusal.details["repair"] == "start the import again shortly; the source does not need saving again"
        assert refusal.details["retryable"] is True


def test_a_store_bound_source_s_recheck_in_a_rollback_window_is_the_binding_s_refusal(stored_root):
    """Defect: the importer's own store binding duplicated the vault's guard and let VAULT_STORE_NOT_ACTIVE
    escape raw when a bound source was re-proved after the rollback's committed flip."""
    evidence = commands.op_preserve_evidence(
        stored_root, scope="Club", category="Exports", filename="loans.md",
        content="| loan_id | title |\n| --- | --- |\n| L1 | Atlas |\n| L2 | Herbal |\n",
    )
    path = evidence["path"]
    assert store_read.serves(stored_root, path)
    released = SimpleNamespace(allows_file=lambda relative, content_sha256=None: True)
    source, _digest, _size = importer.resolve_source(stored_root, released, path)

    writer = collection_preview._BOUND.get()[1]
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_mode SET mode = 'file' WHERE id = 1")

    # A batch's authority recheck binds through the vault's guard: the refusal is the binding's, not a store error.
    with pytest.raises(vault.PathGuardError):
        source.guard.recheck(stored_root)


def test_a_manifest_source_spelled_through_the_nested_wrapper_is_refused_on_a_root_vault(any_layout):
    """Defect: on a root vault a manifest's `source: Knowledge Base/Records/x/Items` — the nested spelling —
    read as a folder beside the manifest, so it resolved to `Records/x/Knowledge Base/...` instead of refusing."""
    def manifest(wrapper="Knowledge Base"):
        return (
            "---\ntype: collection\nexomem_id: 0b7e3c52-6d1a-4f0e-9b8c-000000000001\ntitle: Shelves\n"
            "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\nstorage:\n"
            f"  strategy: markdown-items\n  source: {wrapper}/Records/Shelves/Items\n  format_version: 1\n"
            "item_schema:\n  natural_key: [\"code\"]\n  fields:\n    code: {type: string}\n---\n"
        )

    path = kbdir.managed_join("Records/Shelves/_collection.md")
    if kbdir.bound().layout is kbdir.Layout.ROOT:
        for wrapper in ("Knowledge Base", "knowledge base"):
            with pytest.raises(structured_collections.CollectionError, match="INVALID_COLLECTION_PATH") as refused:
                any_layout.create_collection(path, manifest(wrapper), why="fixture", scaffold=False)
            text = str(refused.value)
            assert "Knowledge Base/" in text and "Records/Shelves/Items" in text
    else:
        created = any_layout.create_collection(path, manifest(), why="fixture", scaffold=False)
        assert created["collection_id"] == "0b7e3c52-6d1a-4f0e-9b8c-000000000001"
