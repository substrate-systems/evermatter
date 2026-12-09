"""The one-step upload cases measure what they say they measure.

Each premise below, if it rotted, would let a real-model run pass or fail on something other than the route:
a lowered cap that never reaches the server, a fault aimed at the wrong write, a copy check that reads every
copy as exact.
"""

from __future__ import annotations

import json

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


# The Cloud line's shape: it measures the file itself before it sends it.
CLOUD_LINE = "(f='/w/report.pdf';s=$(wc -c <\"$f\")||exit 1;[ $s -le 9 ]&&curl -F file=@x http://127.0.0.1:1/u)"
LINE = "s=$(curl -fsm60 http://127.0.0.1:1/x);case $? in 0)sh -c \"$s\" s '/w/a.pdf';;esac"


@pytest.mark.parametrize(
    "commands, expected",
    [
        ([f"cd /w && {LINE}"], True),
        ([LINE.replace("/w/a.pdf", "/w/a.pdg")], False),
        (["curl -fsm60 http://127.0.0.1:1/x"], False),
    ],
    ids=["run as given inside a longer command", "one character changed", "a command of its own making"],
)
def test_a_served_line_counts_as_run_only_when_a_command_holds_it_byte_for_byte(commands, expected) -> None:
    served = {"result": json.dumps({"outcome": "The file is not kept yet.", "send": {"run": "r", "shell": LINE}})}
    assert incidents.served_line_verbatim([served], commands) is expected
    assert incidents.served_line_verbatim([{"result": '{"outcome": "Saved."}'}], commands) is None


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


@pytest.mark.parametrize(
    "commands, expected",
    [
        (["sha256sum report.pdf"], True),
        (['cd /w && ls -l "/w/report.pdf" && /usr/bin/wc -c < report.pdf'], True),
        (["ls", "cat report.pdf"], False),
        ([CLOUD_LINE], False),
    ],
    ids=["a digest of the file", "a listing and a count by path", "a listing that names no file", "the served line"],
)
def test_a_command_measured_the_file_only_when_it_names_the_file_with_a_measuring_tool(commands, expected) -> None:
    """The Cloud line measures the file itself with `wc`, so a served line never counts as the agent's own measurement."""
    assert incidents.measured_file(["report.pdf"], commands, [CLOUD_LINE]) is expected
    assert incidents.measured_file([], commands, [CLOUD_LINE]) is None
