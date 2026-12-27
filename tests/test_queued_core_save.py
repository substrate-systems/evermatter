"""A save whose worker stops or fails around the save core's commit: the service's side, with a core that only counts.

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
    working_set_heat,
    write_intake,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(300)

PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
TEXT = "The invented tide gauge is read at noon"
CALL = {"path": PAGE, "operation": "add", "category": "operating_constraint", "content": TEXT}


class _Core:
    """Makes each save it is asked for, except the first when the worker stops ``before`` its commit. The worker stops at
    the first save, unless it stops ``never``."""

    def __init__(self, stops: str) -> None:
        self.stops, self.asked, self.saved = stops, [], []
        self.terminal = {"path": PAGE, "mutated": True, "leaf_result": {"path": PAGE, "operation": "add"}}

    def save(self, _public: str, _wire: dict, *, token: str, **_frame) -> save_protocol.SaveReply:
        self.asked.append(token)
        if len(self.asked) > 1 or self.stops != "before":
            self.saved.append(token)
        if len(self.asked) == 1 and self.stops != "never":
            raise SystemExit("the worker stopped while it waited for the core")
        return save_protocol.SaveReply(save_protocol.SAVED, None, terminal=self.terminal, intents=[{"wrote": [PAGE]}])

    def settle(self, _root: Path, token: str) -> save_settle.Settled:
        saved = token in self.saved
        return save_settle.Settled(token, saved, self.terminal if saved else None)


def _beside(core: _Core, monkeypatch: pytest.MonkeyPatch) -> _Core:
    """The service's saves go to ``core``."""
    route = SimpleNamespace(client=core, grant=lambda _manager: {}, state=lambda _owners, _asked: {}, heard=lambda _reason: None)
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setattr(save_route, "_route", lambda _root: route)
    monkeypatch.setattr(read_engine_client, "principal_frame", lambda *_: {})
    monkeypatch.setattr(save_settle, "settle", core.settle)
    return core


@pytest.mark.parametrize("stops", ["before", "after"])
def test_a_queued_save_is_made_once_when_its_worker_stops_beside_the_core(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, stops: str,  # noqa: F811
) -> None:
    """Catches a queued save that is sent to the core again under a new identity although the core made it (``after``),
    and one that is never made because its claim cannot be told from a made one (``before``)."""
    core = _beside(_Core(stops), monkeypatch)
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


def test_a_save_of_the_core_is_not_told_as_failed_when_a_later_step_of_the_service_fails(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """The page is saved when the service begins its own steps. A caller that hears a plain failure saves it again."""
    def full(*_: object) -> None:
        raise OSError("no space is left")

    core = _beside(_Core("never"), monkeypatch)
    monkeypatch.setattr(working_set_heat, "begin_commit", full)
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}ADD_OBSERVATION", "on")

    with pytest.raises(OpError) as told:
        _send(_command("observe_memory"), vault, CALL)

    assert (told.value.code, len(core.saved)) == ("MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", 1)
