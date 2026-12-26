"""Search through the read door: a real managed service, and the engine's own answer to what the door never asks it.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_search.py``.
"""

from __future__ import annotations

import json

import pytest
import test_read_door_service as pages
from read_door_service import REST_KEY, result_of
from test_read_door_service import (
    answered,
    compared,
    handed_back,
    same_from_both,
    store_mode_service,
)
from test_read_page_parity import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    release,
    runtime_dir,
    vault_root,
)
from test_search_parity import engine_search

from evermatter import access, find, kbdir, read_door_search, read_engine_client

pytestmark = pytest.mark.timeout(1500, method="signal")

SHADOW = {"EVERMATTER_READ_DOOR_ASK_MEMORY": "shadow"}
ON = {**pages.ON, "EVERMATTER_READ_DOOR_ASK_MEMORY": "on"}


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    """A service that holds two linked notes, and two datasets with a value that a search finds."""
    with store_mode_service(tmp_path_factory.mktemp("door-search"), built_engine) as found:
        found.running(**SHADOW)
        found.owner = found.token()
        found.page = pages.created(found, "Retry policy", "Keep retries bounded #reliability")
        pages.created(found, "Backoff policy", "Cap the wait as in [[Retry policy]] #reliability")
        for query, value, *file in (("heron gauge", "4.2", "levels.json", '[{"station": "Heron gauge", "level": 4.2}]'),
                                    ("plover marker", "5.1", "depths.csv", "station,level\nPlover marker,5.1\n")):
            kept = found.ask(
                "POST", f"http://127.0.0.1:{found.local_port}/upload", headers={"authorization": f"Bearer {found.owner}"},
                data={"scope": "harbor", "category": "exports"}, files={"file": tuple(file)})
            assert kept.status_code == 201, kept.text
            found.until(lambda query=query, value=value: value in search(found, query)().text, 120)
        yield found


def search(service, query: str, *, options: dict | None = None, **more):
    """A call that searches as the owner does, or as nobody that the vault knows."""
    stranger = more.pop("stranger", False)
    arguments = {"query": query, **more} | ({"options": options} if options else {})
    token = service.token(local=False) if stranger else service.owner
    return lambda: service.post_mcp("search_memory", arguments, token, local=not stranger)


def names_read(service):
    """Whether the worker has read the vault's names since its start. A search shows a link as it is stored until then.
    A read of a page with a link starts to read them. The excerpt of another search may end inside the link."""
    def ready() -> bool:
        service.post_mcp("read_page", {"page": "Backoff policy"}, service.owner)
        return "[[Retry policy]]" in search(service, "retries")().text

    return ready


def searches(service) -> dict:
    """The searches that the engine answers, and each that goes to the worker by the reason."""
    return {
        "a word": ("served", search(service, "retries")),
        "two pages, one through its link": ("served", search(service, "policy wait")),
        "one hit": ("served", search(service, "policy", limit=1)),
        "nothing": ("served", search(service, "gannet")),
        "a value in a dataset": ("served", search(service, "heron gauge")),
        "a value in a table of text": ("dataset_values", search(service, "plover marker")),
        "every detail": ("served", search(service, "policy", detail="full")),
        "a filter": ("served", search(service, "policy", types=["insight"])),
        "deep": ("served", search(service, "policy", deep=True)),
        "deep, with every detail": ("served", search(service, "policy", detail="full", deep=True)),
        "deep, without a hit": ("served", search(service, "gannet", deep=True)),
        "deep, with its neighbourhood": (
            "graph_enrich_unported", search(service, "policy", deep=True, options={"graph_enrich": True})),
        "a rerank": ("reranker", search(service, "policy", options={"rerank": True})),
        "a project": ("projects_unported", search(service, "policy", projects=["harbor"])),
        "a stranger": ("not_owner", search(service, "policy", stranger=True)),
    }


REST_SETTING = "EVERMATTER_READ_DOOR_ASK_MEMORY_REST"
HOOK = {"query": "policy", "detail": "compact", "limit": 3, "mode": "hybrid"}


def test_the_hooks_search_is_the_workers_rest_reply(service):
    """Compare the whole HTTP body, including field order, links, notices and refusals."""
    def post(path="search_memory", **arguments):
        return lambda: service.post_rest(path, {"query": "policy", **arguments})

    def request(method, *, local=False, **headers):
        port = service.local_port if local else service.port
        return service.ask(method, f"http://127.0.0.1:{port}/api/search_memory", headers=headers, json=HOOK)

    calls = {
        "hook": ("served", post(**HOOK)),
        "local hook": ("served", lambda: request("POST", local=True, authorization=f"Bearer {service.owner}")),
        "old path": ("served", post("ask_memory")),
        "dataset": ("served", post(query="heron gauge")),
        "type": ("served", post(types=["insight"])),
        "limit": ("served", post(limit=1)),
        "full": ("served", post(detail="full")),
        "miss": ("served", post(query="gannet")),
        "date": ("args_unported", post(filters={"page.updated": {"$gte": "2025-01-01"}})),
        "collection": ("not_dispatched", post(collection="harbour")),
        "mode": ("args_unported", post(mode="keyword")),
        "bad parameter": ("not_dispatched", post(unknown=True)),
        "no key": ("not_dispatched", lambda: request("POST")),
    }
    service.running(**{REST_SETTING: "on"})
    assert service.through(search(service, "policy"))[1] == ""

    def get():
        return request("GET", authorization=f"Bearer {REST_KEY}")

    before, way = service.through(get)
    assert way == "" and before.status_code == 405
    replies = same_from_both(service, calls, {REST_SETTING: "on"})
    after = get()
    assert before.status_code == after.status_code and before.content == after.content
    assert replies["no key"][0] == 401
    assert "UNKNOWN_PARAM" in replies["collection"][2] and "UNKNOWN_PARAM" in replies["bad parameter"][2]
    for name in ("hook", "full"):
        hits = json.loads(replies[name][2])["data"]["hits"]
        assert hits and all("path" in hit and "id" not in hit for hit in hits)


def test_the_shadow_compares_rest_searches_under_their_own_name(service):
    service.running(**{REST_SETTING: "shadow"})

    def ask():
        return service.post_rest("search_memory", {**HOOK, "limit": 1})

    found = compared(service, "ask_memory_rest", ask, "same", "differs")
    assert found["same"]["count"] and not found["differs"]["count"], found
    service.fault({"user_summary": "Another answer."})
    try:
        found = compared(service, "ask_memory_rest", ask, "differs")
        assert "truth" in found["blocks_a_switch"], found
    finally:
        service.fault(None)


def test_a_shadowed_search_gets_the_workers_reply_and_is_compared(service):
    """Catches a search that the shadow calls different for what only one process adds, a hit that the door alone keeps
    back, and a status that says a search was compared when the engine never saw it."""
    service.running()
    service.until(names_read(service), 120)
    receipts = pages.receipt_count(service)
    alone = {name: answered(call) for name, (_, call) in searches(service).items()}
    left = pages.receipt_count(service) - receipts
    service.running(**SHADOW)
    service.until(names_read(service), 120)
    receipts = pages.receipt_count(service)
    assert {name: answered(call) for name, (_, call) in searches(service).items()} == alone
    assert pages.receipt_count(service) - receipts == left, "a copy leaves no receipt"
    for name, (way, call) in searches(service).items():
        if way == "served":
            found = compared(service, "ask_memory", call, "same", "differs")
            assert found["differs"]["count"] == 0, (name, found)
        elif way != "not_owner":
            handed_back(service, way, call, "ask_memory")
    found = service.shadow("ask_memory")
    print("== status", json.dumps(found))
    assert found["only_the_door_kept_back"] == 0 and found["not_an_owners_read"]["not_owner"] >= 1, found
    assert {"worker", "budget_2000"} <= found["if_on_ms"].keys()
    assert service.door()["ingress"]["served"] == 0


def test_a_field_that_only_the_engine_gives_a_hit_is_a_difference_with_a_name(service):
    """Catches a judge that shows a difference in a search as an unknown field, so that nobody can say which it is."""
    service.running(**SHADOW)
    service.fault({"hits": [{"path": service.page["path"], "title": "Another title"}]})
    try:
        found = compared(service, "ask_memory", search(service, "retries", limit=1), "differs")
    finally:
        service.fault(None)
    assert "truth" in found["blocks_a_switch"] and "$.reply.hits[].title:value" in found["classes"]["differs"], found
    assert not [name for name in found["classes"]["differs"] if "*" in name], found


def test_a_search_through_the_door_is_the_workers_reply(service):
    """Catches a hit, an order, a citation or a notice that only one of the two processes gives."""
    calls = searches(service)
    service.running()
    receipts = pages.receipt_count(service)
    for _, call in calls.values():
        answered(call)
    left = pages.receipt_count(service) - receipts
    replies = same_from_both(service, calls, ON, ready=names_read(service))
    assert "Retry policy" in replies["a word"][2] and "4.2" in replies["a value in a dataset"][2]
    assert "Retry policy" not in replies["nothing"][2]
    service.running(**ON)
    receipts = pages.receipt_count(service)
    for name, (way, call) in calls.items():
        assert pages.in_time(service, call)[1] == way, name
    assert pages.receipt_count(service) - receipts == left, "the door leaves the receipts that the worker leaves"
    wrong = service.shadow("ask_memory")["this_release"]["differs"]["count"]
    for name in ("a word", "deep"):
        found = compared(service, "ask_memory", calls[name][1], "same", "differs")["this_release"]
        assert found["sampled"] >= 1 and found["differs"]["count"] == wrong, ("a served search and the worker's own", name)


def test_a_folder_that_the_owner_closes_leaves_the_search_at_once(service):
    """Catches a hit that the door sends on from an index that knows no access rule."""
    service.running(**ON)
    ask = search(service, "retries")
    found, way = pages.in_time(service, ask)
    assert way == "served" and "Retry policy" in found.text
    folder = service.page["path"].removeprefix("Knowledge Base/").rpartition("/")[0]
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{folder!r}]\n", encoding="utf-8")
    try:
        closed, way = pages.in_time(service, ask)
        assert way != "served" and "Retry policy" not in closed.text
    finally:
        rules.unlink()
    pages.followed(service, rules)
    again, way = pages.in_time(service, ask)
    assert way == "served" and result_of(again) == result_of(found)


def test_every_search_is_the_workers_while_the_access_file_has_a_fault(service):
    """Catches a search without the warning that the owner gets on each reply then. Only the worker adds it. And a door that
    hands every search back for good once the file had a fault."""
    service.running(**ON)
    calls = {name: call for name, (way, call) in searches(service).items() if way == "served"}
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    for name, call in calls.items():
        assert pages.in_time(service, call)[1] == "served", name
    try:
        for fault in ("mine: 1", ": ["):  # a line that is no rule, and no YAML at all; neither closes a folder
            rules.write_text(f"{fault}\n", encoding="utf-8")
            for name, call in calls.items():
                reply, way = pages.in_time(service, call)
                assert way != "served" and "access_warning" in reply.text, (fault, name, way)
        pages.followed(service, rules)
    finally:
        rules.unlink()
    pages.followed(service, rules)
    for name, call in calls.items():
        assert pages.in_time(service, call)[1] == "served", name


def test_the_title_of_a_closed_page_does_not_leave_in_a_link(service):
    """Catches a title that only a link in an excerpt shows. The hit's own page is open, and the text links the other page
    by its file name, so the title is all that this reply would give away."""
    service.running(**ON)
    title = "Who sets the wait?"
    linked = pages.created(service, title, "Ask the pilot #reliability")["path"].removesuffix(".md")
    assert not linked.endswith(title), "control: the file name leaves out what the title has"
    pages.created(service, "Wait owner", f"Signed off by [[{linked}]] #reliability")
    ask = search(service, "signed off", limit=1)
    found, way = pages.in_time(service, ask)
    assert way == "served" and f"[[{title}]]" in found.text
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{linked.removeprefix('Knowledge Base/') + '.md'!r}]\n", encoding="utf-8")
    try:
        closed, way = pages.in_time(service, ask)
        assert way != "served" and "Wait owner" in closed.text and title not in closed.text
    finally:
        rules.unlink()


@pytest.mark.parametrize(("args", "state"), [
    ({"query": "kelp", "deep": True, "graph_enrich": True}, {}),
    ({"query": "kelp", "rerank": True}, {}),
    ({"query": "kelp", "projects": ["harbor"]}, {}),
    ({"query": "kelp", "projects": []}, {}),
    ({"query": "links kelp counted grew twice"}, {"auto_rerank": True}),
    ({"query": "kelp"}, {"auto_rerank": True, "embeddings": True}),
    ({"query": "kelp"}, {"auto_rerank": True}),
    ({"query": "links kelp counted grew twice", "rerank": False}, {"auto_rerank": True}),
])
def test_the_door_asks_the_engine_everything_but_what_it_refuses(vault_root, engine, monkeypatch, args, state):  # noqa: F811
    """Catches a search that the door takes from the engine although the engine answers it, and one that waits for a
    refusal that was known."""
    monkeypatch.setattr(find, "auto_rerank_allowed_by_policy", lambda: bool(state))
    if state.get("embeddings"):
        monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    else:
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    options = {name: args[name] for name in ("deep", "graph_enrich", "rerank") if name in args}
    public = {name: args[name] for name in ("query", "projects") if name in args} | ({"options": options} if options else {})
    asker = read_engine_client.ReadEngineClient(engine[1])
    asker.reopen_store(1)
    found = engine_search(asker, vault_root, public, **state)
    known = read_door_search.known_refusal(args)
    # No worker holds this vault's gate. So a search that the engine takes ends at the closed store, and one that it does not
    # take ends before that: at its arguments, at the reranker, or at the vectors that this vault has none of.
    reasons = ("store_closed",) if known is None else ("args_unported", "reranker", "vector_lane")
    assert (found.status, found.reason in reasons) == ("not_served", True), (args, found.reason)
