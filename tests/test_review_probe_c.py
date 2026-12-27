"""A recall that both readers cut alike, equal in every field but the id that each recall mints for its receipt."""
import asyncio
import json

from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import ask, connector, recall  # noqa: F401
from test_read_door_shadow import halves, recalled, mcp  # noqa: F401
from test_recall_reply_fits import _packet as large_packet

from evermatter import read_door
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import Read, Shadow, asks_again, compare as judge, forbidding, settled


def pair(ask, connector, **more):  # noqa: F811
    replies, marks = [], []
    for _ in range(2):
        how, reply, _ = connector(large_packet(**more), sampled=True)
        assert how == "served", how
        replies.append(reply)
        marks.append(list(getattr(ask.attempts[-1], "fit_marks", [])))
    return replies, marks


def test_r1_two_equal_cut_recalls(ask, connector, shadow):  # noqa: F811
    replies, marks = pair(ask, connector)
    bare = [{name: value for name, value in one.items() if name != "served_context_id"} for one in replies]
    print("R1 cut:", replies[0].get("omitted"), "| equal but for the minted id:", bare[0] == bare[1] and replies[0] != replies[1],
          "| ids:", *(one.get("served_context_id", "none")[:6] for one in replies))
    first = settled(judge(mcp(replies[0]), mcp(replies[1]), (marks[0], marks[1]), recall=True), moved=False, marked=True, again=False)
    second = settled(judge(mcp(replies[0]), mcp(replies[1]), (marks[0], marks[1]), recall=True), moved=False, marked=True, again=True)
    print("R1 first pair:", first.verdict, first.classes, "asks again:", asks_again(first), "| second pair:", second.verdict)
    control = judge(mcp(bare[0]), mcp(bare[1]), (marks[0], marks[1]), recall=True)
    print("R1 the same pair without the id and its witness:", control.verdict)
    shadow.keep([Read("activate_context", compared=second, input=str(n)) for n in range(1000)], [])
    status = shadow.summary()["activate_context"]
    print("R1 after 1000 such recalls:", status["same"], status["blocks_a_switch"])
    assert second.verdict == "same"


def test_r2_through_the_two_halves(ask, connector, monkeypatch, request):  # noqa: F811
    replies, marks = pair(ask, connector)
    recalled = request.getfixturevalue('recalled')
    print('R2 ids', *(one.get('served_context_id', 'none')[:6] for one in replies))
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks[0], raising=False)

    def engine(attempt):
        attempt.command = read_door.RECALL
        if hasattr(attempt, "fit_marks"):
            attempt.fit_marks = marks[1]
            attempt.context_receipt = {"identifier": replies[1]["served_context_id"], "values": {}}
        return mcp(replies[1])

    from evermatter import served_context
    if hasattr(served_context, "comparison_receipt"):
        monkeypatch.setattr(served_context, "comparison_receipt", lambda *_a, **_k: True)
    recalled.answer = engine
    recalled.again = (200, mcp(replies[0]))
    asyncio.run(recalled.read(mcp(replies[0]), tool="recall_context", arguments={"turn": "Find agate."}))
    status = recalled.counted("activate_context")
    print("R2 worker asked again:", len(recalled.repeats), "| answers", status["answers"], "same", status["same"]["count"],
          "not compared:", status["not_compared"])
    assert status["same"]["count"] == 1
