"""The store lifecycle proof's save, without a cell."""

from __future__ import annotations

import asyncio

import pytest

from cloud_rehearsal import store_lifecycle, store_measure
from cloud_rehearsal.mcp_client import ToolResult

SAVED = ToolResult({"path": "Notes/Sample.md"}, False, 0.0)


def refused(code: str) -> ToolResult:
    return ToolResult({"error": {"code": code}}, True, 0.0)


class Session:
    def __init__(self, *replies: ToolResult) -> None:
        self.replies, self.sent = list(replies), []

    async def governed_write(self, note):
        self.sent.append(note)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(store_measure.asyncio, "sleep", instant)


def test_a_save_refused_while_the_store_is_busy_is_sent_again(capsys):
    """Defect: the store answered busy just after a start, and the proof called the image change failed."""
    session = Session(refused("COLLECTION_STORE_BUSY"), SAVED)
    asyncio.run(store_lifecycle.save(session, "upgrade", {"title": "Sample"}))
    assert session.sent == [{"title": "Sample"}] * 2
    assert "upgrade saved after 1 busy answers" in capsys.readouterr().out


@pytest.mark.parametrize("replies", [
    pytest.param([refused("COLLECTION_STORE_BUSY")], id="busy for too long"),
    pytest.param([refused("WRITER_FENCED"), SAVED], id="another refusal, also one that would pass"),
])
def test_a_save_that_the_proof_may_not_repeat_fails_it_and_names_the_code(replies):
    with pytest.raises(RuntimeError, match=f"upgrade failed to save: {replies[0].error_code}"):
        asyncio.run(store_lifecycle.save(Session(*replies), "upgrade", {"title": "Sample"}, seconds=0))
