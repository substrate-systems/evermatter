"""A queued save whose worker stops around the save core's commit: the queue's side, with a core that only counts.

`native/test_save_route.py` stops a real worker of a real service at the same points.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_write_intake import (  # noqa: F401
    _command,
    _hold_and_queue,
    _read_past_busy,
    _send,
    _short_intake_wait,
    drainer,
    managers,
)

from evermatter import (
    read_engine_client,
    save_door,
    save_protocol,
    save_route,
    save_settle,
    write_intake,
)
from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(300)

PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
TEXT = "The invented tide gauge is read at noon"
CALL = {"path": PAGE, "operation": "add", "category": "operating_constraint", "content": TEXT}


class _Core:
    """Makes each save it is asked for, except the first when the worker stops ``before`` its commit."""

    def __init__(self, stops: str) -> None:
        self.stops, self.asked, self.saved = stops, [], []
        self.terminal = {"path": PAGE, "mutated": True, "leaf_result": {"path": PAGE, "operation": "add"}}

    def save(self, _public: str, _wire: dict, *, token: str, **_frame) -> save_protocol.SaveReply:
        self.asked.append(token)
        if len(self.asked) > 1 or self.stops == "after":
            self.saved.append(token)
        if len(self.asked) == 1:
            raise SystemExit("the worker stopped while it waited for the core")
        return save_protocol.SaveReply(save_protocol.SAVED, None, terminal=self.terminal)

    def settle(self, _root: Path, token: str) -> save_settle.Settled:
        saved = token in self.saved
        return save_settle.Settled(token, saved, self.terminal if saved else None)


@pytest.mark.parametrize("stops", ["before", "after"])
def test_a_queued_save_is_made_once_when_its_worker_stops_beside_the_core(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, stops: str,  # noqa: F811
) -> None:
    """Catches a queued save that is sent to the core again under a new identity although the core made it (``after``),
    and one that is never made because its claim cannot be told from a made one (``before``)."""
    core = _Core(stops)
    route = SimpleNamespace(client=core, grant=lambda _manager: {}, state=lambda _owners, _asked: {}, heard=lambda _reason: None)
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setattr(save_route, "_route", lambda _root: route)
    monkeypatch.setattr(read_engine_client, "principal_frame", lambda *_: {})
    monkeypatch.setattr(save_settle, "settle", core.settle)
    monkeypatch.setattr(save_door, "follow_saved", lambda _root, reply: reply.terminal)
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)  # this test drains the queue itself
    (receipt,) = _hold_and_queue(managers[1], vault, lambda: _send(_command("observe_memory"), vault, CALL))
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}ADD_OBSERVATION", "on")

    with contextlib.suppress(SystemExit):
        write_intake._apply(vault, claim_head(vault))
    assert len(core.asked) == 1
    write_intake._apply(vault, claim_head(vault))

    state = _read_past_busy(vault, receipt["queued_write"]["ref"])["queued_write"]["state"]
    here = (vault / PAGE).read_text("utf-8").count(TEXT)
    assert (state, len(core.saved) + here) == ("applied", 1)
