"""A read answers the same on the snapshot route as on the store thread's queue, shape by shape.

OpenSpec serve-records-reads-from-the-last-commit, design D3. Each case runs one read on the queue
route and on the snapshot route at one commit and compares the normalised replies. `ROUTE` declares
which route a case takes today and the exit that keeps it off the snapshot route; a stage that moves
a shape flips its row, and a stage that forgets one fails here. Invented names only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest
from test_collection_store_service import CID, call, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_records_reads_last_commit import hold_a_candidate, with_spans


@dataclass(frozen=True)
class Shape:
    name: str
    tool: str
    arguments: dict
    #: The exit reason that keeps this shape on the queue today, or None when the snapshot route serves it.
    exit: str | None
    #: What a stage that moves the shape runs first, such as holding a candidate.
    setup: object = None


QUERY = dict(action="query", collection=CID, columns=["title"], limit=10)
SHAPES = [
    Shape("filtered page", "record_memory",
          {**QUERY, "filters": [{"column": "title", "op": "eq", "value": "Canonical"}]}, exit=None),
    Shape("held candidate", "record_memory", QUERY, exit="held_candidates", setup=hold_a_candidate),
    Shape("system fields inside the query", "record_memory",
          {**QUERY, "filters": [{"column": "item_version", "op": "gte", "value": 1}]}, exit="system_fields"),
    Shape("inventory", "record_memory", {"action": "inspect"}, exit="not_a_snapshot_class"),
    Shape("describe", "record_memory", {"action": "describe"}, exit="not_a_snapshot_class"),
    Shape("inspect", "record_memory", {"action": "inspect", "collection": CID}, exit="not_a_snapshot_class"),
    Shape("title lookup", "record_memory", {"action": "find_title", "title": "Canonical"},
          exit="not_a_snapshot_class"),
    Shape("plan-progress review", "review_memory", {"mode": "plan-progress"}, exit="not_a_snapshot_class"),
]


#: What differs between two runs of one read: its diagnostics (timings and ids) and its clock reading.
VOLATILE = frozenset({"diagnostics", "generated_at"})


def normalised(reply):
    """The reply without what differs between two runs of one read, a rendered JSON text read as the data it holds."""
    if isinstance(reply, dict):
        return {key: normalised(value) for key, value in reply.items() if key not in VOLATILE}
    if isinstance(reply, list):
        return [normalised(item) for item in reply]
    if isinstance(reply, str) and reply.startswith(("{", "[")):
        try:
            return normalised(json.loads(reply))
        except ValueError:
            return reply
    return reply


def run(root, server, monkeypatch, shape, route):
    """Run one shape on the named route and report the route that answered it, read from its spans."""
    with monkeypatch.context() as forced:
        if route == "queue":
            forced.setattr(server, "read_beside", lambda work, *, initial=None, **_: server.call(
                work, wake_maintenance=False, read_only=True, initial=initial))
        else:
            forced.setattr(server, "has_competing_work", lambda: True)
        reply, spans = with_spans(lambda: call(root, shape.tool, **shape.arguments))
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    beside = names.get("store.read_beside")
    answered = "snapshot" if beside is not None and beside["fields"]["served"] else "queue"
    exits = sorted(name.removeprefix("store.read_exit.") for name in names if name.startswith("store.read_exit."))
    return reply, answered, exits


@pytest.mark.parametrize("shape", SHAPES, ids=lambda shape: shape.name)
def test_a_read_answers_the_same_on_both_routes(service, monkeypatch, shape):
    root, server = service.root, runtime._server(service.root)
    if shape.setup is not None:
        shape.setup(root)
    queued, queue_route, _ = run(root, server, monkeypatch, shape, "queue")
    beside, beside_route, exits = run(root, server, monkeypatch, shape, "snapshot")

    assert queue_route == "queue"
    assert normalised(beside) == normalised(queued)
    assert beside_route == ("queue" if shape.exit else "snapshot"), f"{shape.name} moved: flip its exit to None"
    assert exits == ([shape.exit] if shape.exit else []), "the read names the exit that keeps it on the queue"
