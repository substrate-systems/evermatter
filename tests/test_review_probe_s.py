"""Round 4 probe: a search that the worker cut short ranks the same pages in another order, or holds other ones (S)."""
import json

import pytest

from evermatter import commands, read_door
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled

CUT = read_door.mark({"kind": read_door.CUT_SEARCH})


def wire(*pages, notice=None):
    hits = [{"path": f"Knowledge Base/Notes/{page}.md", "type": "note", "title": page} for page in pages]
    reply = {"user_summary": getattr(commands, "_search_hit_summary", lambda n: f"Found {n} pages.")(len(hits)), "hits": hits, **({"notice": notice} if notice else {})}
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


@pytest.mark.parametrize("name", ["fewer", "another order", "one other page"])
def test_s1(name):
    engine = {"fewer": "abc", "another order": "cab", "one other page": "abd"}[name]
    worker = {"fewer": "ab", "another order": "abc", "one other page": "abc"}[name]
    for notice in (commands._SEARCH_NOTICE_WARMING, commands._SEARCH_NOTICE_DEGRADED):
        found = settled(judge(wire(*worker, notice=notice), wire(*engine), ([CUT], []), lets_go=lambda _name: True), moved=False, marked=True, again=False)
        print(f"S1 {name}: {found.verdict} forbids {forbidding(found.verdict, found.classes)[:4]} asks again {asks_again(found)}")
