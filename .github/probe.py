"""What a repeat does after a redeem that created a list or a row. Prints; asserts nothing."""
import json
import pytest
from test_kept_save_answers import PLAN, ask, kept, service, state  # noqa: F401
import asyncio
from evermatter.collection_store import admission, connection
from evermatter.governance.principal import local_owner_principal, request_scope
from test_write_intake import _mcp_server
from test_collection_store_service import DAILY_PATH, DAILY_TEXT

pytestmark = pytest.mark.timeout(300)

def short(reply):
    e = reply.get("error")
    return json.dumps({"ERROR": e.get("code"), "message": e.get("message", "")[:330], "kept": bool(e.get("kept"))} if e else
                      {k: (v if len(json.dumps(v, default=str)) < 260 else "...") for k, v in reply.items() if k in (
                          "user_summary", "outcome", "status", "state", "mutated", "committed", "id", "redeemed", "warnings", "created_collection")}, default=str)

def tool(server, name, args):
    with request_scope(local_owner_principal(surface="mcp")):
        r = asyncio.run(server.call_tool(name, args, run_middleware=True))
    return r.structured_content or json.loads(r.content[0].text)

def busy_create(monkeypatch, send):
    real = admission.create_new
    def busy(*a, **k):
        raise connection.busy("another collection's create is finishing its publication, so this create saved nothing", lead="Another collection is still being set up, so nothing was saved")
    monkeypatch.setattr(admission, "create_new", busy)
    out = send()
    monkeypatch.setattr(admission, "create_new", real)
    return out

def lists(server, plans=False):
    r = tool(server, "query_plan_items" if plans else "query_records", {})
    return [c.get("title") for c in r.get("collections", [])] or list(r)

@pytest.mark.parametrize("op", ["plans.create", "records.create"])
def test_list(ask, service, monkeypatch, op, capsys, tmp_path):
    args = PLAN if op == "plans.create" else {"manifest_path": DAILY_PATH, "manifest_text": DAILY_TEXT, "why": "start the list"}
    first = busy_create(monkeypatch, lambda: ask(op, **args))
    ref = first["error"]["kept"]["ref"]
    out = [("first", first), ("redeem", ask("review.redeem_save", ref=ref)), ("same redeem again", ask("review.redeem_save", ref=ref)), ("same create again", ask(op, **args))]
    print(f"\nPROBE {op}")
    for n, r in out: print("PROBE  ", n, "->", short(r))
    print("PROBE   rows of the intake", state(service.root), "folders", sorted(str(p.relative_to(service.root)) for p in service.root.rglob("_collection*.md")))

@pytest.mark.parametrize("how", ["an existing list", "a new list"])
def test_row(ask, service, monkeypatch, how, tmp_path):
    server = _mcp_server(monkeypatch, tmp_path)
    if how == "a new list":
        good = {"collection": "Cabin costs", "item": {"title": "Firewood", "cost": 40}, "why": "keep track", "new_collection": {"natural_key": ["title"]}}
        first = busy_create(monkeypatch, lambda: tool(server, "add_record", good))
        over = {}
    else:
        made = ask("records.create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT, why="start the list")
        print("\nPROBE made", short(made))
        good = {"collection": "Daily", "item": {"title": "First day"}, "why": "log the day"}
        first = tool(server, "add_record", {**good, "item": {"title": "First day", "count": "many"}})
        over = {"overrides": {"item": good["item"]}}
    print(f"\nPROBE add_record to {how}")
    print("PROBE   first ->", short(first))
    ref = first["error"]["kept"]["ref"]
    for n, r in (("redeem", ask("review.redeem_save", ref=ref, **over)), ("same redeem again", ask("review.redeem_save", ref=ref, **over)), ("same add_record again", tool(server, "add_record", good))):
        print("PROBE  ", n, "->", short(r))
    q = tool(server, "query_records", {"collection": good["collection"]})
    print("PROBE   rows now", len(q.get("rows", [])), "matched", q.get("total_matched"), "" if "rows" in q else short(q), "intake", state(service.root))
