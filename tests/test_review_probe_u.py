"""Round 4 probe: the words for a number of hits stand in two places; and a summary that counts fewer hits than the list holds (U)."""
import json

import pytest

from evermatter import commands, read_door
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled

CUT = read_door.mark({"kind": read_door.CUT_SEARCH})


def SAID(count):
    return f"Found {count} {'match' if count == 1 else 'matches'}." if count else "Found no matches."


@pytest.mark.parametrize("count", [0, 1, 2, 7])
def test_u1(count):
    hits = [{"path": f"Knowledge Base/Notes/{at}.md", "type": "note", "title": str(at)} for at in range(count)]
    assert commands._agent_search_reply({"hits": hits}, internals=False)["user_summary"] == SAID(count)


def wire(pages, says, notice=None):
    hits = [{"path": f"Knowledge Base/Notes/{page}.md", "type": "note", "title": page} for page in pages]
    reply = {"user_summary": says, "hits": hits, **({"notice": notice} if notice else {})}
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


CASES = {
    "both count fewer, right core": ("ab", SAID(1), "abc", SAID(2)), "only the worker counts fewer": ("ab", SAID(1), "abc", SAID(3)),
    "only the core counts fewer": ("ab", SAID(2), "abc", SAID(2)), "both count all": ("ab", SAID(2), "abc", SAID(3)),
    "same list, the core counts all": ("abc", SAID(2), "abc", SAID(3)), "fewer, the same words": ("ab", SAID(1), "abc", SAID(1))}


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("cut", [True, False])
def test_u2(name, cut):
    mine, says, its, said = CASES[name]
    notice = commands._SEARCH_NOTICE_DEGRADED if cut else None
    found = settled(judge(wire(mine, says, notice), wire(its, said), ([CUT] if cut else [], []), lets_go=lambda _name: True),
                    moved=False, marked=True, again=False)
    print(f"U2 {'cut' if cut else 'whole'} worker, {name}: {found.verdict} forbids {forbidding(found.verdict, found.classes)[:4]} asks again {asks_again(found)}")
    assert found.verdict != "same"
