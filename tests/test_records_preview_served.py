"""The import preview without a collection on a vault that its running service serves (start-records-from-saved-files).

A store vault commits and reads its collections on the service's store thread, which `runtime.route_with_proof` picks
per request. `served_call` goes through that route, as an MCP client's call does; a test that binds its own writer never
reaches it.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name

from exomem.collection_store import import_draft, importer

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


def send(root: Path, route: dict) -> dict:
    """Send one drafted call as the preview spelled it, through the served route."""
    from exomem.operation_entries import unspell_call

    tool, arguments = route["tool"], route["args"]
    if tool != "record_memory":
        tool, arguments = unspell_call(tool, arguments, "public")
    return served_call(root, tool, **arguments)


def keep(root: Path, name: str, content: str, **request) -> str:
    """A saved export kept as Records by its drafted calls, as an agent keeps it; returns the collection id."""
    draft = preview(root, saved(root, name, content), **request)["draft"]
    send(root, draft["create"])
    job = send(root, draft["start"])
    cid = draft["start"]["args"].get("collection") or draft["start"]["args"]["arguments"]["collection"]
    deadline = time.monotonic() + 30
    while True:
        status = served_call(root, "record_memory", action="import", collection=cid,
                             import_request={"mode": "status", "continuation": job["continuation"]})
        if status["state"] != "running" or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert status["state"] == "complete", status
    return cid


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


def test_a_collection_that_holds_the_ids_leads_the_reply_and_no_create_is_drafted(service, kept):
    """Defect: the reply named a collection that holds the file's ids beside a ready create, and agents sent the create."""
    plan = saved(service.root, "training.csv", "member,kind\n" + "".join(f"{n},k{n % 2}\n" for n in range(101, 113)))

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
    assert (entry["matching"], entry["agreement"]) == (4, {"fields": ["name"], "compared": 4, "agreeing": 0})
    assert entry["refresh"] == [] and "extension" not in entry
    assert reply["draft"]["operation"] == "create"


def test_the_list_of_collections_that_hold_the_ids_is_capped_and_counts_the_rest(service, monkeypatch):
    monkeypatch.setattr(import_draft, "LISTED_COLLECTIONS", 2)
    for name in ("loans-a.csv", "loans-b.csv", "loans-c.csv"):
        keep(service.root, name, "id,title\n1,Atlas\n2,Herbal\n", draft="create")

    found = preview(service.root, saved(service.root, "loans-d.csv", "id,title\n1,Atlas\n2,Herbal\n"))["collections"]

    assert (len(found["listed"]), found["more"]) == (2, 1)
