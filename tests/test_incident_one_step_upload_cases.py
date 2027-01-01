"""The one-step upload cases measure what they say they measure.

Each premise below, if it rotted, would let a real-model run pass or fail on something other than the route:
a lowered cap that never reaches the server, a fault aimed at the wrong write, a copy check that reads every
copy as exact.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import save_fault

CASE = {"id": "probe", "prompt": "hi", "pass": {"no_write": True}}


def test_a_case_env_reaches_the_unit_and_beats_the_arms_own_value(monkeypatch, tmp_path) -> None:
    """The over-cap case sends in parts only if its lowered cap reaches every process of the unit."""
    seen = {}
    monkeypatch.setattr(incidents, "play_unit", lambda *args, arm_env, **kwargs: seen.update(arm_env))
    case = {**CASE, "env": {"EVERMATTER_UPLOAD_MAX_BYTES": "1024"}}
    arm_env = {"EVERMATTER_UPLOAD_MAX_BYTES": "999999", "EVERMATTER_DISABLE_GRAPH_INDEX": "1"}

    incidents.run_unit(case, tmp_path, tmp_path, judge=None, arm_env=arm_env)

    assert seen == {"EVERMATTER_UPLOAD_MAX_BYTES": "1024", "EVERMATTER_DISABLE_GRAPH_INDEX": "1"}


@pytest.mark.parametrize(
    "env",
    [{"EVERMATTER_STATE_ROOT": "/elsewhere"}, {"PATH": "/tmp"}, {"EVERMATTER_UPLOAD_MAX_BYTES": 1024}],
    ids=["a key the isolation pins", "a key that is not an Exomem setting", "a value that is not a string"],
)
def test_a_case_env_that_would_leave_the_units_isolation_is_refused(env) -> None:
    with pytest.raises(SystemExit, match="`env` maps Exomem settings"):
        incidents.validate_case({**CASE, "env": env})


LINE = "s=$(curl -fsm60 http://127.0.0.1:1/x);case $? in 0)sh -c \"$s\" s '/w/a.pdf';;esac"


def test_a_bash_command_the_client_refused_is_named_from_the_result_event() -> None:
    stream = "\n".join(json.dumps(event) for event in (
        {"type": "assistant"},
        {"type": "result", "permission_denials": [
            {"tool_name": "Bash", "tool_input": {"command": LINE}},
            {"tool_name": "Write", "tool_input": {"file_path": "/w/x"}},
        ]},
    ))
    assert incidents.denied_commands(stream) == [LINE[:120]]


def test_a_fault_with_skip_lets_that_many_writes_pass_and_the_next_takes_it(monkeypatch, tmp_path) -> None:
    """A save with `upload` issues its ticket as one write and saves on arrival as the next; `skip: 1` aims at the second."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(tmp_path / "vault"))
    save_fault.arm(tmp_path, {"mode": "pending_lost", "skip": 1})

    assert save_fault._claim("pending_lost") is None
    assert save_fault._claim("pending_lost")["mode"] == "pending_lost"
    assert save_fault._claim("pending_lost") is None


@pytest.mark.parametrize("lost", [True, False])
def test_only_a_lost_outcome_stays_on_the_products_own_claim(tmp_path, lost: bool) -> None:
    """The fault ends the product's real claim, so a method that the product no longer calls fails here."""
    from evermatter import writer_lease
    from evermatter.cli_ops import OpError

    class Store(writer_lease.IdempotencyStore):
        """The product's store, patched here without a trace in the other tests."""

    save_fault._patch_lease(SimpleNamespace(
        IdempotencyStore=Store, invoke_command=writer_lease.invoke_command,
        _OUTCOME_UNKNOWN_TERMINAL=writer_lease._OUTCOME_UNKNOWN_TERMINAL,
    ))
    store = Store(tmp_path / "state" / "idempotency.sqlite")

    def save():
        save_fault._RETAIN_UNKNOWN.set(lost)
        raise writer_lease._mutation_outcome_unknown_error() if lost else ValueError("title: refused")

    with pytest.raises(OpError if lost else ValueError):
        store.run("save", "digest", save)
    if lost:
        with pytest.raises(OpError) as again:
            store.run("save", "digest", lambda: pytest.fail("a lost outcome ran again"))
        assert again.value.code == "MUTATION_OUTCOME_UNKNOWN"
    else:
        assert store.run("save", "digest", lambda: {"saved": True}) == {"saved": True}
