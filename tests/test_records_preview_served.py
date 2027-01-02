"""The import preview without a collection on a vault that its running service serves (start-records-from-saved-files).

A store vault commits and reads its collections on the service's store thread, which `runtime.route_with_proof` picks
per request. `served_call` goes through that route, as an MCP client's call does; a test that binds its own writer never
reaches it.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_collection_store_service import Service, _until
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name

from evermatter import writer_lease
from evermatter.collection_store import connection, import_draft, importer, runtime, typed_storage

EXPORT = "id,name,fee\n" + "".join(f"{n},Member {n},{n % 3}\n" for n in range(101, 113))


def saved(root: Path, name: str, content: str) -> str:
    """A saved export under Evidence, where the importer reads a preserved file."""
    path = f"Knowledge Base/Evidence/club/{name}"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return path


def preview(root: Path, source_ref: str, **request) -> dict:
    return served_call(root, "record_memory", action="import",
                       import_request={"mode": "preview", "source_ref": source_ref, **request})


def test_a_preview_without_a_collection_drafts_the_create_on_a_served_store_vault(service):
    reply = preview(service.root, saved(service.root, "members.csv", EXPORT))

    assert reply["rows"]["total"] == 12
    assert reply["draft"]["operation"] == "create" and reply["draft"]["key"]["field"] == "id"


def test_a_preview_sent_while_a_starting_service_opens_its_store_waits_for_the_store(service, monkeypatch):
    """Defect: a preview sent while a starting service still opened its store answered that no collection store serves
    this vault, with no retry, though the same call ran once the store had opened."""
    root = service.root
    source = saved(root, "members.csv", EXPORT)
    service.stop()
    opened = threading.Event()
    open_store = runtime.StoreServer._open
    monkeypatch.setattr(runtime.StoreServer, "_open", lambda server: (opened.wait(10), open_store(server))[1])
    restarted = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: runtime.served(root))
        assert runtime._server(root.resolve()).runtime is None  # the store is still opening
        threading.Timer(0.3, opened.set).start()

        assert preview(root, source)["rows"]["total"] == 12
    finally:
        opened.set()
        restarted.stop()


def send(root: Path, route: dict) -> dict:
    """Send one drafted call as the preview spelled it, through the served route."""
    from evermatter.operation_entries import unspell_call

    tool, arguments = route["tool"], route["args"]
    if tool != "record_memory":
        tool, arguments = unspell_call(tool, arguments, "public")
    return served_call(root, tool, **arguments)


def keep(root: Path, name: str, content: str, **request) -> str:
    """A saved export kept as Records by its drafted calls, as an agent keeps it; returns the collection id."""
    return kept_from(root, preview(root, saved(root, name, content), **request)["draft"])


def kept_from(root: Path, draft: dict) -> str:
    """Send a preview's drafted create and start calls, and drive the import to its end; returns the collection id."""
    send(root, draft["create"])
    return finished(root, draft["start"])


def refresh(root: Path, route: dict) -> str:
    """Send a refresh's preview, then the start of the same request."""
    assert send(root, route)["mapping"]["findings"] == []
    arguments = route["args"].get("arguments") or route["args"]
    request = {**arguments["import_request"], "mode": "start"}
    return finished(root, {"tool": "record_memory", "args": {
        "action": "import", "collection": arguments["collection"], "import_request": request}})


def finished(root: Path, start: dict) -> str:
    """Send a start call and drive its import to the end; returns the collection id."""
    job = send(root, start)
    cid = start["args"].get("collection") or start["args"]["arguments"]["collection"]
    deadline = time.monotonic() + 30
    while True:
        status = served_call(root, "record_memory", action="import", collection=cid,
                             import_request={"mode": "status", "continuation": job["continuation"]})
        if status["state"] != "running" or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert status["state"] == "complete", status
    return cid


def wide(columns, rows=3):
    """One answer per question, each different from every other."""
    return [{"id": n, **{f"q{i:03d}": f"{i}/{n}" for i in range(1, columns)}} for n in range(rows)]


def keep_whole(root, draft):
    """Send a draft and each preview for the rest, as its `next` says: `{collection id: draft}`."""
    drafts = {kept_from(root, draft): draft}
    while "keep_the_rest" in draft["left_out"]:
        draft = send(root, draft["left_out"]["keep_the_rest"])["draft"]
        drafts[kept_from(root, draft)] = draft
    return drafts


def joined(root, collection_ids):
    """The rows of several collections joined by id; a column that two of them hold is a fault."""
    found = {}
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        for cid in collection_ids:
            for _key, values in typed_storage.collection_values(reader, cid):
                row = found.setdefault(values["id"], {})
                assert not (set(row) & set(values)) - {"id"}
                row.update(values)
    return found


def test_a_file_of_300_columns_goes_whole_into_collections_with_one_key(service):
    """Defect: every column after the 64th was lost, with no way to keep it."""
    table = wide(300)
    drafts = keep_whole(service.root, preview(service.root, saved(service.root, "answers.json", json.dumps(table)))["draft"])
    assert [len(draft["fields"]) for draft in drafts.values()] == [128, 128, 46]
    assert joined(service.root, drafts) == {row["id"]: row for row in table}
    assert ["left_out.keep_the_rest" in draft["next"] for draft in drafts.values()] == [True, True, False]

    # A newer export: changed answers, one more person, and no new question.
    newer = [{**row, **{f"q{i:03d}": f"{i}/new" for i in (2, 130, 290)}} if row["id"] == 1 else row for row in wide(300, rows=4)]
    reply = preview(service.root, saved(service.root, "answers-newer.json", json.dumps(newer)))["draft"]
    assert "extension" not in reply and "create" not in reply and "No saved import maps" not in reply["next"]
    refreshes = [reply["refresh"], *(one["preview"] for one in reply["further_refreshes"])]
    titles = [draft["title"] for draft in drafts.values()]
    assert len(refreshes) == 3 and all(title in reply["next"] for title in titles)
    for call in refreshes:
        refresh(service.root, call)
    assert joined(service.root, drafts) == {row["id"]: row for row in newer}


def test_a_newer_export_with_one_more_column_offers_that_column_alone(service):
    """Defect: the other collections' columns were offered to each collection as ones that no saved import maps."""
    drafts = keep_whole(service.root, preview(service.root, saved(service.root, "answers.json", json.dumps(wide(300))))["draft"])
    newer = [{"id": row["id"], "extra": f"e{row['id']}", **row} for row in wide(300)]

    reply = preview(service.root, saved(service.root, "answers-newer.json", json.dumps(newer)))["draft"]

    assert "No saved import maps 1 path of this file" in reply["next"]
    extended = send(service.root, reply["extension"])["draft"]
    assert list(extended["added_fields"]) == ["extra"] and extended["left_out"]["beyond_128"] == []
    assert len(extended["left_out"]["kept_elsewhere"]) == 200 and extended["left_out"]["kept_elsewhere_count"] == 254
    send(service.root, extended["revise"])
    finished(service.root, extended["start"])
    assert joined(service.root, drafts) == {row["id"]: row for row in newer}


def test_a_column_that_the_first_draft_was_told_to_take_is_not_kept_twice(service):
    table = wide(200)
    path = saved(service.root, "answers.json", json.dumps(table))
    first = preview(service.root, path, mapping={"rows": "[]", "fields": {"verdict": "q190"}})["draft"]
    drafts = keep_whole(service.root, first)
    assert joined(service.root, drafts) == {
        row["id"]: {**{name: value for name, value in row.items() if name != "q190"}, "verdict": row["q190"]} for row in table}
    last = list(drafts.values())[-1]
    assert last["left_out"]["kept_elsewhere"] == ["q190"] and first["title"] in last["left_out"]["kept_elsewhere_says"]


@pytest.fixture
def kept(service):
    """The first export of the club's members, kept as Records."""
    return keep(service.root, "members-2026-11.csv", EXPORT)


def slow_resolution(monkeypatch, seconds: float) -> None:
    """Resolving the saved file takes `seconds`, as it can on a loaded host."""
    resolve = importer.resolve_source

    def slow(*args, **kwargs):
        time.sleep(seconds)
        return resolve(*args, **kwargs)

    monkeypatch.setattr(importer, "resolve_source", slow)


def test_a_slow_source_resolution_leaves_the_search_its_own_time(service, kept, monkeypatch):
    """Defect: resolving the file used the preview's second, so the search never ran and a duplicate was drafted."""
    newer = saved(service.root, "members-2026-12.csv", EXPORT.replace("Member", "Player"))
    slow_resolution(monkeypatch, importer.PREVIEW_HOLD_SECONDS)

    collections = preview(service.root, newer)["collections"]

    assert collections["partial"] is False
    assert [entry["collection_id"] for entry in collections["listed"]] == [kept]


def test_a_search_that_does_not_finish_drafts_no_collection_and_gives_the_call_again(service, kept, monkeypatch):
    newer = saved(service.root, "members-2026-12.csv", EXPORT.replace("Member", "Player"))
    slow_resolution(monkeypatch, importer.PREVIEW_HOLD_SECONDS)
    monkeypatch.setattr(import_draft, "LOOKUP_SECONDS", 0.0, raising=False)

    reply = preview(service.root, newer)

    assert reply["collections"]["partial"] is True
    assert "create" not in reply["draft"] and "did not finish" in reply["draft"]["none"]
    request = reply["draft"]["retry"]["args"].get("import_request") or reply["draft"]["retry"]["args"]["arguments"][
        "import_request"]
    assert request == {"mode": "preview", "source_ref": newer}
    own = reply["draft"]["own_collection"]["args"]
    assert (own.get("import_request") or own["arguments"]["import_request"])["draft"] == "create"


def test_a_collection_that_holds_the_ids_leads_the_reply_and_no_create_is_drafted(service, kept):
    """Defect: the reply named a collection that holds the file's ids beside a ready create, and agents sent the create."""
    plan = saved(service.root, "training.csv",
                 "member,name,kind\n" + "".join(f"{n},Member {n},k{n % 2}\n" for n in range(101, 113)))

    reply = preview(service.root, plan)

    [entry] = reply["collections"]["listed"]
    assert entry["collection_id"] == kept and "create" not in reply["draft"]
    assert reply["draft"]["extension"] == entry["extension"]["preview"] and entry["title"] in reply["draft"]["next"]
    # An agent with a reason to keep the rows apart asks for the create, and gets it.
    assert send(service.root, reply["draft"]["own_collection"])["draft"]["operation"] == "create"


def test_ids_that_match_by_accident_offer_no_call_and_the_create_is_drafted(service):
    """Defect: sequential ids match every list that numbers its rows, so countries were offered as the venues' collection."""
    keep(service.root, "countries.csv", "id,name\n" + "".join(f"{n},Country {n}\n" for n in range(1, 21)))

    reply = preview(service.root, saved(service.root, "venues.csv", "id,name\n1,Pool\n2,Hall\n3,Track\n4,Gym\n"))

    [entry] = reply["collections"]["listed"]
    assert (entry["matching"], entry["agreement"]) == (
        4, {"compared_on": ["name"], "agreeing_on": [], "compared": 4, "agreeing": 0})
    assert entry["refresh"] == [] and "extension" not in entry
    assert reply["draft"]["operation"] == "create"


def test_the_list_of_collections_that_hold_the_ids_is_capped_and_counts_the_rest(service, monkeypatch):
    monkeypatch.setattr(import_draft, "LISTED_COLLECTIONS", 2)
    for name in ("loans-a.csv", "loans-b.csv", "loans-c.csv"):
        keep(service.root, name, "id,title\n1,Atlas\n2,Herbal\n", draft="create")

    reply = preview(service.root, saved(service.root, "loans-d.csv", "id,title\n1,Atlas\n2,Herbal\n"))
    found = reply["collections"]

    assert (len(found["listed"]), found["more"]) == (2, 1)
    # Three separate lists of the same columns: a refresh of each would write one person's loans into another's list.
    assert "further_refreshes" not in reply["draft"] and reply["draft"]["next"].count("through its saved import") == 1


def test_ids_that_match_without_an_identifying_field_to_compare_do_not_lead_the_reply(service):
    """Defect: the agreement check counted a row as the same row when no shared field identifies a row (none shared, or
    a flag that agrees by chance), so the reply led with a refresh that would clear or rename stored rows."""
    countries = keep(service.root, "countries.csv",
                     "id,name,active\n" + "".join(f"{n},Country {n},{'true' if n % 3 else 'false'}\n" for n in range(1, 21)))

    # Fixtures share the ids and no other field.
    fixtures = preview(service.root, saved(service.root, "fixtures.csv",
                                           "id,home,away\n1,Pool,Hall\n2,Hall,Track\n3,Track,Gym\n4,Gym,Pool\n"))
    [entry] = fixtures["collections"]["listed"]
    assert entry["collection_id"] == countries and entry["agreement"]["compared"] == 0
    assert entry["refresh"] and "extension" in entry  # listed with its calls, as a hint
    assert fixtures["draft"]["operation"] == "create"

    # Venues share `active`, whose two values agree by chance, and `name`, which identifies a row and never agrees.
    venues = preview(service.root, saved(service.root, "venues.csv",
                                         "id,name,active\n1,Venue 1,true\n2,Venue 2,true\n3,Venue 3,false\n4,Venue 4,true\n"))
    [entry] = venues["collections"]["listed"]
    assert entry["agreement"] == {"compared_on": ["name"], "agreeing_on": [], "compared": 4, "agreeing": 0}
    assert entry["refresh"] == [] and "extension" not in entry
    assert venues["draft"]["operation"] == "create"


def test_a_second_file_whose_rows_agree_on_an_identifying_field_leads_with_the_extension(service):
    hives = keep(service.root, "hives.json", '{"apiary": {"hives": [' + ",".join(
        f'{{"hive_id": {301 + n}, "label": "Site {n // 2} {n}", "boxes": {2 + n % 3}}}' for n in range(16)) + "]}}",
                 mapping={"rows": "apiary.hives[]"})

    checks = preview(service.root, saved(service.root, "season-checks.json", '{"apiary": {"checks": [' + ",".join(
        f'{{"hive_id": {301 + n}, "label": "Site {n // 2} {n}", "treated": {"true" if n % 2 else "false"}, '
        f'"honey_kg": {10 + n}.5}}' for n in range(17)) + "]}}"), mapping={"rows": "apiary.checks[]"})

    [entry] = checks["collections"]["listed"]
    assert entry["collection_id"] == hives
    assert entry["agreement"] == {"compared_on": ["label"], "agreeing_on": ["label"], "compared": 16, "agreeing": 16}
    assert "create" not in checks["draft"] and checks["draft"]["extension"] == entry["extension"]["preview"]


def test_the_collection_whose_rows_agree_is_listed_though_others_hold_more_of_the_ids(service, monkeypatch):
    """Defect: the search kept the collections holding the most ids before it compared rows, so where several numbered
    lists held these ids, the one that holds these rows fell off the list and a second collection was drafted."""
    monkeypatch.setattr(import_draft, "LISTED_COLLECTIONS", 2)
    for name in ("teams.csv", "rooms.csv", "lockers.csv"):
        keep(service.root, name, "id,name\n" + "".join(f"{n},{name[:-4]} {n}\n" for n in range(1, 21)), draft="create")
    venues = keep(service.root, "venues.csv", "id,name\n1,Pool\n2,Hall\n3,Track\n", draft="create")

    reply = preview(service.root, saved(service.root, "venues-new.csv", "id,name\n1,Pool\n2,Hall\n3,Track\n4,Gym\n"))

    assert reply["collections"]["listed"][0]["collection_id"] == venues
    assert "create" not in reply["draft"]


def test_an_extension_draft_from_a_read_the_limit_cut_short_counts_at_least(service, monkeypatch):
    """Defect: the survey used the preview's second, the draft read only its first rows, and it reported those rows'
    counts as the file's: every row read matched, so it said no row would be inserted, and the start inserted most."""
    loans = keep(service.root, "loans.csv", "id,title\n" + "".join(f"{n},Book {n}\n" for n in range(1, 601)))
    newer = saved(service.root, "loans-full.csv",
                  "id,title,branch\n" + "".join(f"{n},Book {n},b{n % 4}\n" for n in range(1, 3001)))
    survey = importer._surveyed

    def slow_survey(*args, **kwargs):
        survey(*args, **kwargs)
        time.sleep(importer.PREVIEW_HOLD_SECONDS)  # the survey of a large file reaches the deadline

    monkeypatch.setattr(importer, "_surveyed", slow_survey)

    draft = served_call(service.root, "record_memory", action="import", collection=loans, import_request={
        "mode": "preview", "source_ref": newer, "format": "csv", "draft": "revise",
        "mapping": {"fields": {"id": {"from": "id", "type": "integer"}}}})["draft"]

    rows = draft["rows"]
    assert rows["read"] < 3000 and draft["from"].endswith("within the time limit")
    assert (rows["match_stored"], rows["would_insert"]) == (None, None)
    assert rows["match_stored_at_least"] == rows["read"] and rows["would_insert_at_least"] == 0
    assert "insert" in draft["next"]  # the agent is told that the import inserts rows this preview did not count


def kept_as(root: Path, lifecycle: str) -> str:
    """The club's members kept as Records, then revised to `lifecycle`; returns the collection id."""
    draft = preview(root, saved(root, "members-2026-11.csv", EXPORT))["draft"]
    members = kept_from(root, draft)
    created = draft["create"]["args"].get("manifest_text") or draft["create"]["args"]["arguments"]["manifest_text"]
    guards = served_call(root, "record_memory", action="inspect", collection=members)["lifecycle_guards"]
    served_call(root, "record_memory", action="revise", collection=members, why=f"set {lifecycle}", **guards,
                manifest_text=created.replace("lifecycle: active", f"lifecycle: {lifecycle}"))
    return members


def test_a_retired_collection_is_listed_with_its_lifecycle_and_never_leads(service):
    """Defect: after the agent retired a collection, the next preview of the same export led with its refresh and
    drafted no create, so the rows could only go back into the retired collection."""
    members = kept_as(service.root, "archived")

    reply = preview(service.root, saved(service.root, "members-2026-12.csv", EXPORT))

    assert "create" in reply["draft"]
    [entry] = reply["collections"]["listed"]
    assert (entry["collection_id"], entry["lifecycle"]) == (members, "archived")
    assert entry["refresh"] == [] and "extension" not in entry


def test_a_collection_whose_lifecycle_is_another_live_status_leads(service):
    """Defect: the preview offered calls only to the lifecycle `active`, so a collection whose lifecycle is another
    live status, such as `published`, was listed with no call and the preview drafted a second collection."""
    members = kept_as(service.root, "published")

    reply = preview(service.root, saved(service.root, "members-2026-12.csv", EXPORT))

    assert "create" not in reply["draft"]
    [entry] = reply["collections"]["listed"]
    assert (entry["collection_id"], entry["lifecycle"]) == (members, "published")
    assert reply["draft"]["refresh"] == entry["refresh"][0]["preview"]
