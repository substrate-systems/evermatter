"""A read takes its main field under another name; a write never does."""

from __future__ import annotations

import pytest

from evermatter import commands


def _sent(rendering: str, command: str, kind: str, fields: dict) -> dict:
    found = next(r for r in commands._renderings_for(command) if r.name == rendering)
    return found.leaf_fields(kind, fields)


@pytest.mark.parametrize(("rendering", "command", "kind", "sent", "read"), [
    ("read_review", "review_memory", "queued-write", {"receipt_id": "abc"}, {"ref": "abc"}),
    ("read_review", "review_memory", "queued-write", {"write_id": "abc", "limit": 5}, {"ref": "abc", "limit": 5}),
    ("read_review", "review_memory", "item", {"item_id": "abc"}, {"ref": "abc"}),
    ("read_connections", "connect_memory", "suggest-relations", {"page": "Ladder"}, {"path": "Ladder"}),
    ("read_records", "record_memory", "inspect", {"name": "Lent tools"}, {"collection": "Lent tools"}),
    ("check_memory", "maintain_memory", "curation-preview", {"run": "abc"}, {"run_id": "abc"}),
])
def test_a_read_takes_its_main_field_under_another_name(rendering, command, kind, sent, read) -> None:
    """Defect: an agent asked for a saved row by `receipt_id` and was refused, though only one thing could be meant."""
    assert _sent(rendering, command, kind, sent) == read


@pytest.mark.parametrize(("rendering", "command", "kind", "sent"), [
    # Another operation of the tool takes this name, so the agent can mean that one.
    ("read_review", "review_memory", "queued-write", {"state": "open"}),
    # Two names, a list and a second value leave open which one is meant.
    ("read_review", "review_memory", "queued-write", {"receipt_id": "a", "write_id": "b"}),
    ("read_review", "review_memory", "queued-write", {"refs": ["a"]}),
    ("read_review", "review_memory", "queued-write", {"ref": "a", "receipt_id": "b"}),
    # This read has no single field that it is about.
    ("read_connections", "connect_memory", "graph-context", {"page": "Ladder"}),
    # A write can change the wrong thing.
    ("change_records", "record_memory", "create", {"text": "a"}),
])
def test_what_stays_open_is_sent_on_as_it_is(rendering, command, kind, sent) -> None:
    assert _sent(rendering, command, kind, sent) == sent
