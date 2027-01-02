"""A save whose worker stops or fails around the save core's commit: the service's side, with a core that only counts.

`native/test_save_route.py` stops a real worker of a real service at the same points.
"""

from __future__ import annotations

import contextlib
import json
import uuid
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
    mutation_terminal,
    read_engine_client,
    save_door,
    save_protocol,
    save_rebuild,
    save_route,
    save_settle,
    working_set_heat,
    write_intake,
    write_intake_sweep,
    write_intake_unknown,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import local_owner_principal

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
    monkeypatch.setenv("EVERMATTER_SAVE_AUDIT", "on")
    route = SimpleNamespace(client=core, grant=lambda _manager: {}, state=lambda _owners, _asked, _files: {}, heard=lambda _reason: None)
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setattr(save_route, "_route", lambda _root: route)
    monkeypatch.setattr(save_rebuild, "admit", lambda *_: True)  # no service holds this vault's store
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
    followed: list[save_protocol.SaveReply] = []
    monkeypatch.setattr(save_door, "follow_saved", lambda _root, reply: followed.append(reply) or reply.terminal)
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
    # Python itself makes the save that the core did not make, so nothing of the core is to follow then.
    assert len(followed) == len(core.saved), "what follows a commit of the core is left out, or is done twice"


def test_a_save_of_the_core_is_not_told_as_failed_when_a_later_step_of_the_service_fails(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """The page is saved when the service begins its own steps. A caller that hears a plain failure saves it again."""
    attempted = []

    def full(*_: object) -> None:
        attempted.append(True)
        raise OSError("no space is left")

    core = _beside(_Core("never"), monkeypatch)
    core.terminal = mutation_terminal.committed_terminal(
        core.terminal["leaf_result"], request_id=str(uuid.uuid4()), receipt_id=None, idempotency_key="the-same-save")
    monkeypatch.setattr(working_set_heat, "begin_commit", full)
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}ADD_OBSERVATION", "on")

    call = {**CALL, "idempotency_key": "the-same-save"}
    first, repeat = [_send(_command("observe_memory"), vault, call) for _ in range(2)]
    assert attempted == [True]
    assert first["path"] == repeat["path"] == PAGE
    assert repeat["replayed"] and len(core.saved) == 1


class _Silent(_Core):
    """Makes the save and dies before its answer, while the store cannot be asked either."""

    def __init__(self) -> None:
        super().__init__("never")
        self.terminal = {**mutation_terminal.committed_terminal(
            {"path": PAGE, "operation": "add"}, request_id="the-first-call", receipt_id=None, idempotency_key=None),
            "path": PAGE}
        self.settled = 0

    def save(self, *asked, **frame) -> save_protocol.SaveReply:
        super().save(*asked, **frame)
        return save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_gone")

    def settle(self, _root: Path, token: str, _made=()) -> save_settle.Settled:
        self.settled += 1
        if self.settled == 1:
            raise save_settle.not_known()
        return save_settle.Settled(token, True, self.terminal, [{"wrote": [PAGE]}])


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """What the log of the saves and the heat of the pages have heard."""
    heats: list[tuple[str, str]] = []
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(
        working_set_heat, "append", lambda _root, events: heats.extend((event.path, event.origin) for event in events))

    def told() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        log = tmp_path / "logs" / "writes.jsonl"
        lines = [json.loads(line) for line in log.read_text("utf-8").splitlines()] if log.exists() else []
        return [(line["written_path"], line["tool"]) for line in lines], heats

    return told


@pytest.mark.parametrize("ended_by", ["the retry", "the sweep"])
def test_a_save_whose_call_never_learned_of_the_commit_is_still_logged_once(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, heard, ended_by: str,  # noqa: F811
) -> None:
    """Catches a save that stands and that neither the log of the saves nor the heat of its page ever hears of, because
    its retry is answered from the stored result alone. A second retry must not log it again."""
    core = _beside(_Silent(), monkeypatch)
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}ADD_OBSERVATION", "on")
    call = {**CALL, "idempotency_key": "the-tide-gauge"}

    with pytest.raises(OpError) as told:
        _send(_command("observe_memory"), vault, call)
    assert (told.value.code, heard()) == ("MUTATION_ACKNOWLEDGEMENT_PENDING", ([], []))

    if ended_by == "the sweep":
        write_intake_sweep.sweep(vault, managers[0])
        assert core.settled == 2, "the sweep did not end the claim"
    replies = [_send(_command("observe_memory"), vault, call) for _ in range(2)]

    assert [reply["replayed"] for reply in replies] == [True, True]
    assert (len(core.saved), core.settled) == (1, 2)
    assert heard() == ([(PAGE, "observe_memory")], [(PAGE, "observe_memory")])


def test_a_queued_save_that_its_row_ends_is_logged_as_the_command_of_the_row(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, heard,  # noqa: F811
) -> None:
    """The pass over the queued rows has no call of its own, so it can only name the command that the row holds. Without
    it the log takes an observation for an edit, which is not logged."""
    core, token = _beside(_Silent(), monkeypatch), save_protocol.new_token()
    core.settled = 1
    assert save_settle.claim(managers[0].idempotency, "the-replay", "digest", token)
    monkeypatch.setattr(write_intake_unknown, "settle", lambda *_args, **_more: True)  # no row stands in the queue here
    row = {"id": "0" * 32, "generation": 0, "command": "observe_memory", "replay_key": "the-replay",
           "principal": json.dumps(write_intake.principal_record(local_owner_principal(surface="mcp")))}

    assert write_intake_unknown.settle_by_claims(vault, row) == "applied"

    assert heard() == ([(PAGE, "observe_memory")], [(PAGE, "observe_memory")])
