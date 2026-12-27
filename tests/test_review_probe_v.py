"""Round 4 probe: real searches; the worker lost a method, the right core did not (V)."""
import json

import pytest
from test_find_budget import QUERY, budget_free, reversing_reranker  # noqa: F401

from evermatter import commands, embeddings, read_door
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


def searched(vault, limit):
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        found = commands._agent_search_reply(commands.op_find(vault, query=QUERY, rerank=True, limit=limit), internals=False)
    finally:
        read_door._LEFT.reset(token)
    return json.loads(json.dumps(found, default=str)), [one for one in marks if one.startswith(("python_", '{"kind": "python_')) or "python_cut" in one]


def wire(reply):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


@pytest.mark.parametrize("limit", [2, 3, 5])
def test_v1(vault, budget_free, reversing_reranker, monkeypatch, limit):  # noqa: F811
    engine, _ = searched(vault, limit)
    again, _ = searched(vault, limit)
    with monkeypatch.context() as patch:
        def broken(_query, _passages):
            raise RuntimeError("scorer crashed")
        patch.setattr(embeddings, "rerank_pairs", broken)
        worker, left = searched(vault, limit)
    for name, reply, marks in (("control, whole worker", again, []), ("the worker's reranker failed", worker, left)):
        found = settled(judge(wire(reply), wire(engine), (marks, []), lets_go=lambda _name: True), moved=False, marked=True, again=False)
        print(f"V1 limit {limit} {name}: marks {marks} notice {str(reply.get('notice'))[:40]!r} | {found.verdict} forbids {forbidding(found.verdict, found.classes)[:6]} asks again {asks_again(found)}"
              f" | {[hit['path'].rsplit('/')[-1] for hit in reply['hits']]} beside {[hit['path'].rsplit('/')[-1] for hit in engine['hits']]}")
