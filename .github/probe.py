"""One row, in a list without a natural key: refused as busy, redeemed, the answer lost, then sent again directly."""
import asyncio
import json
import shutil
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT
from fastmcp import Client
from test_collection_store_service import DAILY_PATH, DAILY_TEXT
from test_collection_store_service import service as service  # noqa: F401
from test_kept_save_answers import refuse_the_answer, state
from test_single_purpose_tools_mcp import _call
from test_write_intake import _mcp_server

from evermatter import command_surface
from evermatter.collection_store import runtime

pytestmark = pytest.mark.timeout(300)
LISTS = {"the row fills the key": (DAILY_TEXT, {"title": "Firewood", "count": 4}),
         "the row leaves the key blank": (DAILY_TEXT.replace("natural_key: [title]", "natural_key: [count]"), {"title": "Firewood"})}


def short(reply):
    e = reply.get("error")
    if e:
        return json.dumps({"ERROR": e.get("code"), "message": e.get("message", "")[:260], "kept": bool(e.get("kept"))})
    return json.dumps({k: v for k, v in reply.items() if k in ("user_summary", "outcome", "status", "state", "committed", "id", "redeemed", "text")}, default=str)[:500]


@pytest.mark.parametrize("key", list(LISTS))
@pytest.mark.parametrize("login", ["one login", "a scope for each session"])
@pytest.mark.parametrize("case", ["same words, same session", "same words, new session", "other reason, same session",
                                  "corrected while redeemed, same session", "control: two rows sent directly",
                                  "control: same row, other reason, no refusal"])
def test_row(service, monkeypatch, tmp_path, case, login, key):  # noqa: F811
    TEXT, ITEM = LISTS[key]
    if key != "the row fills the key" and login != "one login":
        pytest.skip("one login is enough")
    schema = Path("Knowledge Base/_Schema")
    shutil.copytree(FIXTURE_VAULT / schema, service.root / schema, dirs_exist_ok=True)
    server = _mcp_server(monkeypatch, tmp_path)
    if login == "one login":
        monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "principal:test")

    def note(name, reply):
        print("PROBE  ", name, "->", short(reply))
        return reply

    async def scenario():
        async with Client(server) as a, Client(server) as b:
            print(f"\nPROBE [{key}; {login}] {case}")
            made = await _call(a, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": DAILY_PATH, "manifest_text": TEXT, "why": "start the list"}})
            assert "error" not in made, short(made)
            row = {"collection": "Daily", "item": ITEM, "why": "log the day"}
            if case.startswith("control"):
                note("one", await _call(a, "add_record", row))
                note("two", await _call(a, "add_record", row if "two rows" in case else {**row, "why": "bought today"}))
            else:
                real = runtime.StoreServer.call
                first_row = {**row, "item": {**ITEM, "title": "Firewod"}} if case.startswith("corrected") else row

                def busy(self, *args, **kwargs):
                    if kwargs.get("read_only"):
                        return real(self, *args, **kwargs)
                    raise self._busy_refusal(
                        "the collection store did not take this request within the intake wait", "intake")

                monkeypatch.setattr(runtime.StoreServer, "call", busy)
                first = await _call(a, "add_record", first_row)
                monkeypatch.setattr(runtime.StoreServer, "call", real)
                note("first", first)
                if not (first.get("error") or {}).get("kept"):
                    print("PROBE   first keys", list(first), str(first)[:700])
                    return
                sent = {"ref": first["error"]["kept"]["ref"]}
                if case.startswith("corrected"):
                    sent["overrides"] = {"item": ITEM}
                with monkeypatch.context() as patch:
                    refuse_the_answer(patch)
                    note("redeem, answer refused", await _call(a, "manage_memory", {
                        "operation": "review.redeem_save", "arguments": sent}))
                again = {**row, "why": "bought today"} if case.startswith("other reason") else row
                note("the row again", await _call(b if "new session" in case else a, "add_record", again))
            q = await _call(a, "query_records", {"collection": "Daily"})
            print("PROBE   ROWS NOW", len(q.get("rows", [])), "" if "rows" in q else short(q), "intake", state(service.root))

    asyncio.run(scenario())
