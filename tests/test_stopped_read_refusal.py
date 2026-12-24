"""A read that the service stops refuses the call that met it, over real stateless HTTP, and ends nothing else.

`ReadBudgetExhausted` is no `Exception`. Past the last boundary of one call it ended the endpoint for every caller.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from _public_call import public_call
from granted_writer import grant_writer
from test_collection_store_writer import manifest_path
from test_governance_egress import write_neutral_class_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import (
    QUOKKA,
    declare_work,
    govern,
    lineage_is_current,
    store_thread,
    stored,  # noqa: F401
    worker_writes,
)

from evermatter import page_names, request_budget, server
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.command_surface import MCP_IDEMPOTENCY_META_KEY
from evermatter.governance import authorization_request, authorization_transport, egress, receipts
from evermatter.governance import principal as principal_module
from evermatter.governance import store as governance_store
from evermatter.governance.principal import owner_principal
from evermatter.vault_store import projector, rederive, sensitivity_lineage
from evermatter.vocabulary import instances

pytestmark = pytest.mark.timeout(300)

PAGE = "Knowledge Base/Notes/index.md"
SAVE = {**QUOKKA, "status": "active", "sensitivity": ["health"],
        "content": QUOKKA["content"].replace("[[Alpha]]", "[[Beta]]")}


def until(done, seconds=60):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "it never came"
        time.sleep(0.02)


def rows(root, sql):
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql).fetchall()


def saved_pages(root):
    return [path for (path,) in rows(root, "SELECT path FROM store_pages WHERE path LIKE '%uokka%census%'")]


@pytest.fixture
def settling(monkeypatch):
    """Whether the store's own pass pays lineage debt. A cleared event leaves each debt open."""
    pays = threading.Event()
    pays.set()
    settle = sensitivity_lineage.settle
    monkeypatch.setattr(sensitivity_lineage, "settle", lambda *args, **kwargs: (
        settle(*args, **kwargs) if pays.is_set() else rederive.WAITING))
    return pays


@pytest.fixture
def endpoint(stored, tmp_path, monkeypatch, settling, request):  # noqa: F811
    """The stateless HTTP endpoint on a class-governed store, and one call to it as the owner or a restricted client."""
    worker_writes(monkeypatch, getattr(request, "param", False))
    govern(stored, "Knowledge Base/Records/Work/**")
    write_neutral_class_scope(stored)
    restricted = grant_writer(
        stored, tmp_path, monkeypatch, protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"], writable_paths=["Notes/**"],
        capture_paths=["Knowledge Base/Notes"], config_dir=tmp_path.parent,
    )("external")
    caller = [owner_principal(surface="mcp")]

    async def active(_bound):
        return True

    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    monkeypatch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "a-key")
    monkeypatch.setattr(principal_module, "resolve_mcp_principal", lambda: caller[0])
    monkeypatch.setattr(principal_module, "resolve_rest_principal", lambda _scope: caller[0])
    for transport in (authorization_request, authorization_transport):
        monkeypatch.setattr(transport, "enforce_credential_rule", lambda *_args, **_kwargs: caller[0])
        monkeypatch.setattr(transport, "verify_authorization_context", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(authorization_transport.auth_sessions, "origin_session_active", active)

    with store_thread(stored), socket.socket() as listener:
        until(lambda: lineage_is_current(stored))
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        app = server.build_server(require_auth=False).http_app(stateless_http=True)
        web = uvicorn.Server(uvicorn.Config(app, log_level="critical", ws="none"))
        thread = threading.Thread(target=lambda: asyncio.run(web.serve(sockets=[listener])), daemon=True)
        thread.start()
        until(lambda: web.started)

        def call(who, name, key=None, **arguments):
            caller[0] = who
            tool, arguments = public_call(name, arguments)
            answer = httpx.post(
                url, timeout=60, headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": tool, "arguments": arguments,
                                 **({"_meta": {MCP_IDEMPOTENCY_META_KEY: key}} if key else {})}},
            )
            assert answer.status_code == 200 and answer.text, f"the endpoint is down: {answer.status_code}"
            (event,) = [line[6:] for line in answer.text.splitlines() if line.startswith("data: ")]
            result = json.loads(event)["result"]
            text = "\n".join(block.get("text", "") for block in result["content"])
            body = result.get("structuredContent") or {}
            return SimpleNamespace(text=text, body=body.get("result", body))

        def rest(who, name, key=None, **arguments):
            caller[0] = who
            headers = {"Authorization": "Bearer a-key", **({"Idempotency-Key": key} if key else {})}
            return httpx.post(url.replace("/mcp", f"/api/{name}"), timeout=60, headers=headers, json=arguments)

        yield SimpleNamespace(
            root=stored, call=call, rest=rest, restricted=restricted, owner=owner_principal(surface="mcp"), settling=settling,
            worker=getattr(request, "param", False),
        )
        web.should_exit = True
        thread.join(15)


def owe_a_page(endpoint):
    """Leave one page in debt, as a changed declaration does until the pass pays it."""
    endpoint.settling.clear()

    def owe(writer):
        writer.connection.execute("BEGIN IMMEDIATE")
        writer.connection.execute("INSERT OR IGNORE INTO sensitivity_owed(key) VALUES (?)", (PAGE,))
        writer.connection.execute("COMMIT")

    projector.store_thread_runner(endpoint.root)(owe)


def pay(endpoint):
    endpoint.settling.set()
    until(lambda: lineage_is_current(endpoint.root))


def refusal(answer):
    assert "error" in answer.body, answer.text
    return answer.body["error"]


def served(answer):
    assert "error" not in answer.body, answer.text
    return answer.body


def assert_saves_once(endpoint, arguments):
    """The refused request, sent again under the same key, saves once. Sent a third time, it returns that save.

    The reply names the page by its path, or by its short id once the page has one. On a busy host a committed save
    can also answer that its content is withheld."""
    for _ in range(2):
        body = served(endpoint.call(endpoint.restricted, "remember", **arguments))
        ((page, raw),) = rows(endpoint.root, "SELECT path, body FROM store_pages WHERE path LIKE '%uokka%census%'")
        names = {page, page_names.identity_from_bytes(endpoint.root, page, bytes(raw)).id}
        assert {body.get("path"), body.get("id")} & names or (body["committed"] and body["withheld"]), body


@pytest.mark.parametrize("endpoint", [False, True], indirect=True, ids=["store-thread-writes", "worker-writes"])
def test_a_restricted_call_beside_an_owed_page_gets_a_retry_and_the_owner_is_served(endpoint):
    """Defect: one page in debt, and a restricted client's save or recall ended the endpoint for every caller. The
    save's own key was then unusable: the same request answered that its outcome was unknown."""
    keyed = {**SAVE, "key": "quokka-census-in-debt"}
    owe_a_page(endpoint)

    refused = endpoint.call(endpoint.restricted, "remember", **keyed)
    error = refusal(refused)
    assert error["code"] == "COLLECTION_STORE_BUSY" and error["retry"], refused.text
    assert error["message"].startswith("Evermatter is still checking which pages it may use for this save.")
    assert "Nothing was saved." in error["message"] and "lineage" not in error["message"]
    paged = refusal(endpoint.call(endpoint.restricted, "read_memory", path=PAGE))
    assert paged["code"] == "RETRIEVAL_INDEX_WARMING" and paged["retry"], paged
    for read, arguments in (
        ("recall_context", {"turn": "quokka census"}), ("search_memory", {"query": "quokka census"}),
    ):
        answer = endpoint.call(endpoint.restricted, read, **arguments)
        assert refusal(answer)["code"] == "QUERY_BUSY", answer.text
        assert "still checking which pages it may show" in answer.text and "Nothing was saved" not in answer.text
    for name, arguments, code in (
        ("remember", {**SAVE, "key": "quokka-census-rest"}, "COLLECTION_STORE_BUSY"),
        ("ask_memory", {"query": "quokka census"}, "QUERY_BUSY"),
    ):
        answer = endpoint.rest(endpoint.restricted, name, **arguments)
        assert answer.json()["error"]["code"] == code, answer.text
    served(endpoint.call(endpoint.owner, "read_memory", path=PAGE))
    assert saved_pages(endpoint.root) == []

    pay(endpoint)
    assert_saves_once(endpoint, keyed)


@pytest.mark.parametrize("stop", ["lock", "budget"])
def test_a_stopped_check_that_no_caller_bounds_refuses_one_call(endpoint, monkeypatch, stop):
    """A check inside a call may set an allowance of its own. A lock or that allowance then stops the check, and the
    call has no checkpoint that would answer."""
    keyed = {**SAVE, "key": f"quokka-census-{stop}"}
    request_gate = sensitivity_lineage.request_gate
    governance_store.open_connection(endpoint.root).close()

    def checks_under_a_bound(root):
        gate = request_gate(root)
        if not gate.filtering:
            return gate
        if stop == "budget":
            raise request_budget.ReadBudgetExhausted
        bound = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=30.0), bound_disclosure=True)
        with (
            closing(sqlite3.connect(governance_store.sidecar_path(endpoint.root), isolation_level=None)) as another,
            request_budget.checking(bound),
        ):
            another.execute("BEGIN IMMEDIATE")
            receipts.label_digest(endpoint.root, "a title")
        raise AssertionError("the lock did not stop the check")

    with monkeypatch.context() as stopped:
        stopped.setattr(sensitivity_lineage, "request_gate", checks_under_a_bound)
        refused = endpoint.call(endpoint.restricted, "remember", **keyed)
        read = endpoint.call(endpoint.restricted, "search_memory", query="quokka census")
    assert refusal(refused)["code"] == "COLLECTION_STORE_BUSY", refused.text
    assert "Nothing was saved." in refused.text
    assert refusal(read)["code"] == {"lock": "QUERY_BUSY", "budget": "AUDIT_BUDGET_EXHAUSTED"}[stop], read.text
    served(endpoint.call(endpoint.owner, "read_memory", path=PAGE))
    assert_saves_once(endpoint, keyed)


@pytest.mark.parametrize("endpoint", [False, True], indirect=True, ids=["store-thread-writes", "worker-writes"])
def test_a_save_whose_reply_filter_is_stopped_never_says_that_nothing_was_saved(endpoint, monkeypatch):
    keyed = {**SAVE, "key": "quokka-census-reply"}
    postfilter, stopped = egress.postfilter, []

    def stops_once(name, result, root, **kwargs):
        if name == "remember" and not stopped:
            stopped.append(name)
            raise governance_store.LineageUnsettled("a page is owed")
        return postfilter(name, result, root, **kwargs)

    with monkeypatch.context() as cut:
        cut.setattr(egress, "postfilter", stops_once)
        answer = endpoint.call(endpoint.restricted, "remember", **keyed)

    assert stopped == ["remember"] and len(saved_pages(endpoint.root)) == 1
    assert "Nothing was saved" not in answer.text
    if endpoint.worker:
        # The worker knows that its save committed, and answers so without the content that it could not check.
        assert answer.body["committed"] is True, answer.text
    else:
        assert refusal(answer)["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING", answer.text
        assert "Send the same request again" in answer.text
    assert_saves_once(endpoint, keyed)


def test_a_stopped_read_around_the_dispatcher_refuses_one_call(endpoint, monkeypatch):
    """The dispatcher has answered. A step of the surface around it, such as a recall's notices of the caller's saves,
    can still stop."""
    from evermatter import page_names, write_intake_recall

    def stops(*_args, **_kwargs):
        raise governance_store.GovernanceStoreBusy

    with monkeypatch.context() as cut:
        cut.setattr(page_names, "name_released_reply", stops)
        answer = endpoint.call(endpoint.owner, "remember", key="quokka-census-notice", **SAVE)
        cut.setattr(write_intake_recall, "read", stops)
        recalled = endpoint.call(endpoint.owner, "recall_context", turn="quokka census")
    assert refusal(recalled)["code"] == "QUERY_BUSY", recalled.text
    assert refusal(answer)["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING", answer.text
    assert "Nothing was saved" not in answer.text and "Send the same request again" in answer.text
    assert len(saved_pages(endpoint.root)) == 1
    served(endpoint.call(endpoint.owner, "read_memory", path=PAGE))


def test_a_stopped_read_outside_the_tool_refuses_one_call(endpoint, monkeypatch):
    """The last boundary: a check that runs around the tool."""
    from evermatter.server import SaveNoticeMiddleware

    async def stops(_self, context, call_next):
        raise request_budget.ReadBudgetExhausted

    with monkeypatch.context() as cut:
        cut.setattr(SaveNoticeMiddleware, "on_call_tool", stops)
        read = endpoint.call(endpoint.owner, "read_memory", path=PAGE)
        save = endpoint.call(endpoint.owner, "remember", **SAVE)
    assert refusal(read)["code"] == "QUERY_TIMEOUT", read.text
    assert refusal(save)["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING", save.text
    assert "Send the same request again" not in save.text  # no key and no scope: a resend may save again
    served(endpoint.call(endpoint.owner, "read_memory", path=PAGE))


def test_a_changed_link_field_leaves_no_file_of_the_collection_in_debt(endpoint):
    """Defect: the manifest and the log of a collection name it, so a changed link field owed each of them as if it
    could be a copy, and every filtering read refused until the pass had derived them again."""
    front, _body, _ = vault_module.parse_frontmatter((endpoint.root / manifest_path()).read_text(), strict=True)
    schema = json.loads(json.dumps(front["item_schema"], default=str))
    endpoint.settling.clear()
    for relation in ("cites", "derived_from"):
        schema["fields"]["about"] = {"type": "link", "relation": relation}
        declare_work(endpoint.root, item_schema=schema)
        assert rows(endpoint.root, "SELECT key FROM sensitivity_owed WHERE key < '/' OR key >= '0'") == []
        answer = endpoint.call(endpoint.restricted, "recall_context", turn="quokka census")
        served(answer)
