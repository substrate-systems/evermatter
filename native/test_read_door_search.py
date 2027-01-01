"""Search through the read door: a real managed service, and the engine's own answer to what the door never asks it.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_search.py``.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest
import test_read_door_service as pages
from read_door_service import result_of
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

from evermatter import access, find, kbdir, read_door_search, read_engine_client, speech_terms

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
        "the newest pages": ("served", search(service, "")),
        "the newest pages of a kind": ("served", search(service, "", types=["insight"], limit=1)),
        "the newest pages of a project": ("served", search(service, "", projects=["harbor"])),
        "deep": ("served", search(service, "policy", deep=True)),
        "deep, with every detail": ("served", search(service, "policy", detail="full", deep=True)),
        "deep, without a hit": ("served", search(service, "gannet", deep=True)),
        "a list of units": ("served", search(service, "", options={"kinds": ["observation"]})),
        "the first unit of a list": ("served", search(service, "", limit=1, options={"kinds": ["observation"]})),
        "a list of units, deep": ("unit_search_unported", search(service, "", options={"kinds": ["observation"]}, deep=True)),
        "units by a word": ("served", search(service, "wait", options={"result_level": "unit"})),
        "units by a word, deep": ("unit_search_unported", search(service, "wait", options={"result_level": "unit"}, deep=True)),
        "a list of units with a word": ("served", search(service, "wait", options={"kinds": ["observation"], "mode": "keyword"})),
        "the categories in use": ("served", search(service, "", options={"list_categories": True})),
        "the numbers of a category": ("served", search(service, "", options={"list_categories": True, "categories": ["fact"]})),
        "the categories in use, deep": ("unit_search_unported", search(service, "", options={"list_categories": True}, deep=True)),
        "a short list of a category": ("served", search(service, "", options={"categories": ["operating constraint"]})),
        "deep, with its neighbourhood": (
            "graph_enrich_unported", search(service, "policy", deep=True, options={"graph_enrich": True})),
        "a rerank": ("reranker", search(service, "policy", options={"rerank": True})),
        "a project": ("served", search(service, "policy", projects=["harbor"])),
        "a project, deep": ("projects_unported", search(service, "policy", projects=["harbor"], deep=True)),
        "a value that no search returned": ("refused", search(service, "policy", more="rp1.invented")),
        "a stranger": ("not_owner", search(service, "policy", stranger=True)),
        "a stranger who asks for the newest pages": ("not_owner", search(service, "", stranger=True)),
    }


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


def test_the_listed_names_stand_beside_a_transcript_from_either_process(service):
    """Catches a transcript that the door sends on without the vault's names, or without a word that their list is broken."""
    vault = service.root / "vault"
    talk = f"{kbdir.managed_root(vault).name}/Evidence/harbor/talks/briefing.m4a"
    page, terms = vault / f"{talk}.md", speech_terms.registry_path(vault)
    page.parent.mkdir(parents=True, exist_ok=True)
    (vault / talk).write_bytes(b"\x00talk")
    page.write_text(
        f"---\ntype: source\nsource_type: other\ncaptured: 2026-07-02\nmedia_type: audio\nevidence_file: {talk}\n"
        "extracted_by: faster-whisper:large-v3+timed\n---\n\n# Briefing\n\n## Extracted text\n\n"
        "[01:40] The dredjer blocks the channel.\n", encoding="utf-8")
    service.running()
    ask = search(service, "dredjer channel")
    service.until(lambda: "blocks the channel" in ask().text, 120)
    calls = {
        "a search": ("served", ask),
        "a read": ("served", lambda: service.post_mcp("read_page", {"page": page.relative_to(vault).as_posix()}, service.owner)),
    }
    listed = "schema_version: 1\nentries:\n  term-00: {label: Dredjer Vane}\n"
    terms.parent.mkdir(parents=True, exist_ok=True)
    # The valid list comes last and stays: it changes only a reply that holds a recording's words.
    for text, sign in ((listed.replace("}", ""), '"unchecked":true'), (listed, "Dredjer Vane")):
        terms.write_text(text, encoding="utf-8")
        pages.followed(service, terms)
        replies = same_from_both(service, calls, ON, ready=names_read(service))
        for name, reply in replies.items():
            assert sign in reply[2].replace("\\", "").replace(" true", "true"), (name, reply[2][:2000])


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
    ({"query": "kelp", "projects": ["harbor"], "deep": True}, {}),
    ({"query": "kelp", "projects": []}, {}),
    ({"query": "links kelp counted grew twice"}, {"auto_rerank": True}),
    ({"query": "kelp"}, {"auto_rerank": True, "embeddings": True}),
    ({"query": "kelp"}, {"auto_rerank": True}),
    ({"query": ""}, {"auto_rerank": True, "embeddings": True}),
    ({"query": "kelp", "categories": ["finding"]}, {}),
    ({"query": "kelp", "categories": ["finding"], "detail": "full"}, {"embeddings": True}),
    ({"list_categories": True}, {"embeddings": True}),
    ({"list_categories": True, "deep": True}, {}),
    ({"query": "links kelp counted grew twice", "rerank": False}, {"auto_rerank": True}),
    ({"query": "links kelp counted grew twice", "result_level": "unit"}, {"auto_rerank": True}),
])
def test_the_door_asks_the_engine_everything_but_what_it_refuses(vault_root, engine, monkeypatch, args, state):  # noqa: F811
    """Catches a search that the door takes from the engine although the engine answers it, and one that waits for a
    refusal that was known."""
    monkeypatch.setattr(find, "auto_rerank_allowed_by_policy", lambda: bool(state))
    if state.get("embeddings"):
        monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    else:
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    options = {name: args[name] for name in ("deep", "graph_enrich", "rerank", "categories", "list_categories", "result_level")
               if name in args}
    public = {name: args[name] for name in ("query", "projects", "detail") if name in args} | ({"options": options} if options else {})
    asker = read_engine_client.ReadEngineClient(engine[1])
    asker.reopen_store(1)
    found = engine_search(asker, vault_root, public, **state)
    known = read_door_search.known_refusal(args)
    # No worker holds this vault's gate. So a search that the engine takes ends at the closed store, and one that it does not
    # take ends before that: at its arguments, at the reranker, or at the vectors that this vault has none of.
    reasons = ("store_closed",) if known is None else ("args_unported", "reranker", "vector_lane")
    assert (found.status, found.reason in reasons) == ("not_served", True), (args, found.reason)


OVER_REST = "ask_memory_rest"
REST_SETTING = "EVERMATTER_READ_DOOR_ASK_MEMORY_REST"


@pytest.fixture(scope="module")
def rest_service(tmp_path_factory, built_engine):  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("door-rest-search"), built_engine) as service:
        service.running()
        service.owner = service.token()
        service.page = pages.created(service, "Veldrin chart", "Veldrin shows the channel.")
        yield service


def hook(service, query, **more):
    arguments = {"query": query, "detail": "compact", "limit": 3, "mode": "hybrid", **more}
    return lambda: service.post_rest("search_memory", arguments)


def test_the_rest_switch_serves_and_counts_only_the_hook_path(rest_service):
    service = rest_service
    ask = hook(service, "veldrin")
    service.running()
    alone = ask()
    assert alone.status_code == 200
    assert alone.json()["data"]["hits"][0]["path"] == service.page["path"]

    service.running(**{REST_SETTING: "shadow", **SHADOW})
    assert service.through(ask)[1] == ""
    found = compared(service, OVER_REST, ask, "same", "differs")["this_release"]
    assert found["differs"]["count"] == 0
    handed_back(service, "search_rest_args_unported", hook(service, "veldrin", mode="keyword"), OVER_REST)

    service.running(**{REST_SETTING: "on"})
    served, way = pages.in_time(service, ask)
    assert way == "served" and served.content == alone.content
    def local_hook():
        return service.ask(
            "POST", f"http://127.0.0.1:{service.local_port}/api/search_memory",
            json={"query": "veldrin", "detail": "compact", "limit": 3, "mode": "hybrid"},
            headers={"Authorization": f"Bearer {service.owner}"},
        )

    local, way = pages.in_time(service, local_hook)
    assert way == "served" and local.content == alone.content
    assert service.through(search(service, "veldrin"))[1] == ""
    assert service.through(lambda: service.post_rest("ask_memory", {"query": "veldrin"}))[1] == ""


@pytest.mark.parametrize(("word", "text", "shown", "way"), [
    ("Quavren", "[[Veldrin chart]] by Quavren", "[[Knowledge Base/Notes/Insights/Veldrin chart", "served"),
    ("Corvelin", "[quay](https://a.example) by Corvelin", "](https://a.example)", "search_rest_links_unported"),
    ("Ravensil", "Ravensil points to [the harbour office](https://charts.example/ravensil)", None, "served"),
], ids=["a page of the vault", "an address that no record can name", "a link that the preview leaves out"])
def test_a_rest_search_shows_a_link_only_where_a_record_names_its_page(rest_service, word, text, shown, way):
    """Catches a link that leaves over REST although the door could not decide whether its page may be named."""
    service = rest_service
    service.running(**{REST_SETTING: "on"})
    page = pages.created(service, f"{word} pennant", f"{text}.")
    ask = hook(service, word.lower(), limit=1)
    service.until(lambda: page["path"] in ask().text, 120)
    reply, found = pages.in_time(service, ask)
    [hit] = reply.json()["data"]["hits"]
    assert (found, hit["path"]) == (way, page["path"]), hit
    links = [part for part in ("[[", "](") if part in hit["excerpt"]]
    assert shown in hit["excerpt"] if shown else not links, hit
    if shown and found == "served":
        service.closed([service.page["path"]])
        try:
            # Only the door sees this decision, and only about the page that the link names.
            assert pages.in_time(service, ask)[1] == "withheld"
        finally:
            service.closed(None)


def test_a_withheld_or_deleted_page_cannot_leave_in_a_rest_search(rest_service):
    service = rest_service
    service.running(**{REST_SETTING: "on"})
    title = "Ostraven sounding"
    path = pages.created(service, title, "Ostraven keeps a depth log.")["path"]
    ask = hook(service, "ostraven", limit=1)
    service.until(lambda: path in ask().text, 120)
    assert pages.in_time(service, ask)[1] == "served"

    service.closed([path])
    try:
        # Only the door sees this decision. Its fallback proves it checked the hit's release record.
        assert pages.in_time(service, ask)[1] == "withheld"
    finally:
        service.closed(None)

    managed = kbdir.managed_root(service.root / "vault")
    rules = managed / access.ACCESS_FILENAME
    relative = str((service.root / "vault" / path).relative_to(managed))
    rules.write_text(f"excluded: [{relative!r}]\n", encoding="utf-8")
    try:
        withheld, way = pages.in_time(service, ask)
        assert way == "governance" and path not in withheld.text and title not in withheld.text
    finally:
        rules.unlink()
    pages.followed(service, rules)
    assert pages.in_time(service, ask)[1] == "served"

    deleted = service.post_rest("manage_memory_file", {"operation": "delete", "path": path, "confirm": True})
    assert deleted.status_code == 200 and deleted.json()["success"], deleted.text
    service.until(lambda: path not in ask().text, 120)
    # The worker answers without the page at once. The engine waits until the rows that the delete left are derived.
    service.until(lambda: pages.in_time(service, ask)[1] != "derivation_behind", 120)
    gone, way = pages.in_time(service, ask)
    assert way == "served" and gone.json()["data"]["hits"] == []


def test_the_next_page_of_a_search_is_served(service):
    """Catches a door that sends each value to continue by to the worker, though the engine cut the page before it."""
    service.running(**ON)
    titles = {f"Dunlin sounding {n}" for n in range(2)}
    for title in sorted(titles):
        pages.created(service, title, "Dunlin counts the shoals.")

    def asked(**more):
        response, way = pages.in_time(service, search(service, "dunlin", limit=1, **more))
        wire = result_of(response)["structuredContent"]
        return way, wire.get("result", wire)

    way, first = asked()
    assert way == "served" and first["more_may_match"] is True, first
    way, second = asked(more=first["continuation"])
    assert way == "served", (way, second)
    assert {first["hits"][0]["title"], second["hits"][0]["title"]} == titles


@pytest.mark.parametrize("deleted", [False, True], ids=["withheld", "deleted"])
def test_a_unit_hit_still_needs_its_parent_at_release(service, deleted):
    service.running(**ON)
    marker = "Fesklin" if deleted else "Tervoll"
    page = pages.created(service, f"{marker} sounding", f"{marker} measures the flume.")
    ask = search(service, "", limit=1, options={"kinds": ["observation"]})
    control, way = pages.in_time(service, ask)
    wire = result_of(control)["structuredContent"]
    assert way == "served" and wire.get("result", wire)["hits"][0]["parent_path"] == page["path"], wire

    vault = service.root / "vault"
    managed = kbdir.managed_root(vault)
    governance = managed / "_Governance"
    aside = service.root / marker
    relative = (vault / page["path"]).relative_to(managed).as_posix()
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    moves = {}
    for kind, body in (
        ("scopes", f'id: {scope}\nname: Closed\npaths: [{json.dumps(relative)}]\n'),
        ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\n'
                  f'audience: {"external" if deleted else "owner"}\nceiling: 0\n'),
    ):
        folder = aside / kind
        folder.mkdir(parents=True)
        (folder / "closed.yaml").write_text("governance_version: 1\n" + body, encoding="utf-8")
        moves[governance / kind] = folder
    if deleted:
        tombstones = governance / "deletion-tombstones"
        moves[tombstones] = aside / tombstones.name
        assert service.run(
            "import json, os; from pathlib import Path; from evermatter.governance import lifecycle\n"
            f"*rules, marker = moves = {[(str(place), str(away)) for place, away in moves.items()]!r}\n"
            "for place, away in rules: os.rename(away, place)\n"
            "begun = lifecycle.begin_deletion(Path(os.environ['EVERMATTER_VAULT_PATH']), "
            f"source_rel={page['path']!r}, trash_rel={str(managed.relative_to(vault) / '_trash' / 'Fesklin.md')!r})\n"
            "for place, away in moves: os.rename(place, away)\n"
            "print(json.dumps(begun.governed))"
        ) is True

    # A release decision on the parent is needed even when its only name in the reply is on the unit.
    with service.meanwhile(moves):
        response, way = pages.in_time(service, ask)
        assert way == "withheld"
        assert marker not in response.text, response.text


def test_a_search_by_person_checks_each_hit_at_release(tmp_path, built_engine):  # noqa: F811
    """The same face row can outlive a page or a change to who may see it."""
    with store_mode_service(tmp_path, built_engine) as service:
        service.running(**ON)
        service.owner = service.token()
        # A normal save publishes the queue schema the engine needs to prove intake is settled.
        pages.created(service, "Soundings log", "The slipway survey was filed.")
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a+X0AAAAASUVORK5CYII=")
        saved = service.ask(
            "POST", f"http://127.0.0.1:{service.local_port}/upload", headers={"authorization": f"Bearer {service.owner}"},
            data={"scope": "inlet", "category": "image"}, files={"file": ("Slipway.png", png, "image/png")})
        assert saved.status_code == 201, saved.text
        original = saved.json()["path"]
        page = saved.json()["sidecar_path"]
        service.run(
            "import os\nfrom contextlib import closing\nfrom pathlib import Path\n"
            "from evermatter import face_store\n"
            "root = Path(os.environ['EVERMATTER_VAULT_PATH'])\n"
            "with closing(face_store.connect_people(root)) as people, people:\n"
            "    people.execute(\"INSERT INTO groups VALUES (1, '', x'', 1)\")\n"
            "    people.execute(\"INSERT INTO people VALUES (1, 'Iskava', 'iskava')\")\n"
            "    people.execute('INSERT INTO group_people VALUES (1, 1)')\n"
            "with closing(face_store.connect_index(root)) as index:\n"
            "    face_store.record_opt_in(index, at='2025-03-01', surface='cli')\n"
            "    with index:\n"
            "        index.execute(\"INSERT INTO faces (page, x, y, width, height, score, model_id, vector, group_id) "
            f"VALUES (?, 0, 0, 1, 1, 1, '', x'', 1)\", ({original!r},))\n"
            "print('null')")
        ask = search(service, "", people=["Iskava"], detail="full", options={"scope": "vault"})
        service.until(lambda: original in ask().text, 120)
        # The worker shows the picture before its page has a file. The engine answers when the file is there.
        service.until(lambda: pages.in_time(service, ask)[1] != "projection_behind", 120)
        shown, way = pages.in_time(service, ask)
        assert way == "served", (way, shown.text)
        body = result_of(shown)["structuredContent"]
        assert body.get("result", body)["hits"][0]["path"] == page

        root = service.root / "vault"
        governance = kbdir.managed_root(root) / "_Governance"
        aside = service.root / "face-search-release"
        for folder, body in (
            ("scopes", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Closed picture\npaths: [{page!r}]\n'),
            ("rules", 'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
                      'audience: owner\nceiling: 0\n'),
        ):
            (aside / folder).mkdir(parents=True)
            (aside / folder / "picture.yaml").write_text("governance_version: 1\n" + body, encoding="utf-8")
        rules = {governance / kind: aside / kind for kind in ("scopes", "rules")}
        with service.meanwhile(rules):
            closed, way = pages.in_time(service, ask)
            assert way == "withheld" and original not in closed.text

        # A rule for another audience permits beginning a deletion without withholding the live page from its owner.
        rule = aside / "rules" / "picture.yaml"
        rule.write_text(rule.read_text(encoding="utf-8").replace("audience: owner", "audience: external"), encoding="utf-8")
        marker = governance / "deletion-tombstones"
        moves = {**rules, marker: aside / marker.name}
        assert service.run(
            "import json, os\nfrom pathlib import Path\nfrom evermatter.governance import lifecycle\n"
            f"*rules, marker = moves = {[(str(place), str(away)) for place, away in moves.items()]!r}\n"
            "root = Path(os.environ['EVERMATTER_VAULT_PATH'])\n"
            "for place, away in rules: os.rename(away, place)\n"
            f"begun = lifecycle.begin_deletion(root, source_rel={page!r}, trash_rel='Knowledge Base/_trash/Slipway.png.md')\n"
            "for place, away in moves: os.rename(place, away)\n"
            "print(json.dumps(begun.governed))") is True
        with service.meanwhile(moves):
            deleted, way = pages.in_time(service, ask)
            assert way == "withheld" and original not in deleted.text

        def held() -> list[str]:
            """The face files that the engine keeps open, removed ones too."""
            entries = Path(f"/proc/{service.pid('engine')}/fd").iterdir()
            return [name for name in (os.readlink(entry) for entry in entries if entry.is_symlink()) if "/faces/" in name]

        again, way = pages.in_time(service, ask)
        assert way == "served" and held(), (way, again.text)
        removed = service.post_mcp("manage_memory", {"operation": "faces.delete", "arguments": {}}, service.owner)
        body = result_of(removed)["structuredContent"]
        assert body.get("result", body)["deletion"] == "deleted", removed.text
        assert held() == []


def test_a_unicode_question_releases_a_link_by_its_record(service):
    """The rendered title differs from its stored path, so the door needs the linked page's record."""
    service.running(**ON)
    title = "Who keeps the Velqen ledger?"
    path = pages.created(service, title, "The ledger is secured.")["path"]
    # The first matching stem must be beside the link for the excerpt to show it whole.
    pages.created(service, "Azranel register", f"Café velqen was recorded beside [[{path.removesuffix('.md')}]].")
    ask = search(service, "cafe\u0301 velqen", limit=1)
    reply, way = pages.in_time(service, ask)
    assert way == "served" and f"[[{title}]]" in reply.text
    service.closed([path])
    try:
        _, way = pages.in_time(service, ask)
        assert way == "withheld"
    finally:
        service.closed(None)
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{path.removeprefix('Knowledge Base/')!r}]\n", encoding="utf-8")
    try:
        closed, way = pages.in_time(service, ask)
        assert way != "served" and title not in closed.text
    finally:
        rules.unlink()
    pages.followed(service, rules)
