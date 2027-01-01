"""The acceptance run's status for each journey it plays, its cap and its public evidence.

The release gate reads only the statuses this module writes, so a misread here lets a failed journey ship or blocks a
release on a provider outage. The runner's own records are built by hand here, in the shape it writes them.
"""

from __future__ import annotations

import argparse
import json
import sys
from types import SimpleNamespace

import pytest
from membench.outcome import faults, isolation
from membench.outcome.incidents import acceptance, spend
from membench.outcome.incidents.__main__ import JourneyUnit


def step(session: str, status: str, fault_class: str | None = None) -> dict:
    return {"session": session, "status": status, "fault_class": fault_class}


def test_a_failed_step_is_behaviour_even_when_a_later_session_met_an_outage() -> None:
    # Fails if an outage anywhere in the journey hides a step that had failed.
    kept = {"steps": [step("create", "failed"), step("edit", "unknown", "infrastructure")]}
    record = {"passed": False, "fault_class": None}

    assert acceptance.classify(record, kept, 0) == ("failed", ["create"])


@pytest.mark.parametrize(
    ("record", "kept", "exit_code", "expected"),
    [
        ({"passed": None, "fault_class": "infrastructure"}, [step("a", "passed")], 0, "unavailable"),
        ({"passed": None}, [step("a", "unknown", "infrastructure")], 0, "unavailable"),
        ({"passed": None}, [step("a", "unknown", "quota")], 0, "unavailable"),
        ({"passed": None}, [step("a", "unknown", "timeout")], 0, "timed-out"),
        (None, [step("a", "passed")], None, "timed-out"),
        (None, [step("a", "failed")], None, "failed"),
        ({"passed": None, "cap_stop": "the cap"}, [step("a", "passed")], 0, "cap-reached"),
        ({"passed": None}, [step("a", "unknown", "harness")], 0, "harness-fault"),
        (None, [], 2, "harness-fault"),
        ({"passed": True}, [step("a", "passed")], 0, "passed"),
    ],
    ids=[
        "provider-fault",
        "step-provider-fault",
        "own-quota",
        "turn-timeout",
        "killed",
        "killed-after-a-failure",
        "cap",
        "harness",
        "crash",
        "pass",
    ],
)
def test_each_structured_signal_maps_to_its_status(record, kept, exit_code, expected) -> None:
    # Fails if a signal lands in the wrong class: a hang or a crash read as an outage would let a release proceed.
    assert acceptance.classify(record, {"steps": kept}, exit_code)[0] == expected


@pytest.mark.parametrize("fault_class", ["infrastructure", "quota"])
def test_a_journey_ends_at_the_first_session_the_provider_did_not_serve(fault_class) -> None:
    # Fails if a long outage is retried in every session until the play's time limit, which reads as a product that hangs.
    unit = SimpleNamespace(steps=[step("a", "unknown", fault_class)])

    assert JourneyUnit.before(unit, 1, None) is False


def test_a_spent_cap_records_the_journey_that_it_stopped(tmp_path) -> None:
    # Fails if a spent cap starts another journey, or drops the journey from the evidence.
    entry = acceptance.play("j", spend.SpendCap(0.0), argparse.Namespace(out=tmp_path))

    assert (entry["id"], entry["status"]) == ("j", "cap-reached")


def test_a_play_past_its_time_limit_can_still_stop_its_own_server(monkeypatch, tmp_path) -> None:
    # Fails if the time limit kills the runner: a kill runs no clean-up, so the unit's server lives on.
    runner = tmp_path / "runner"
    runner.write_text(
        f"#!{sys.executable}\nimport pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))\n"
        "try:\n    pathlib.Path('started').touch()\n    time.sleep(60)\nfinally:\n    pathlib.Path('cleaned').touch()\n"
    )
    runner.chmod(0o755)
    monkeypatch.setattr(acceptance.sys, "executable", str(runner))
    monkeypatch.setattr(acceptance, "PLAY_TIMEOUT_SECONDS", 3)

    entry = acceptance.play("j", spend.SpendCap(1.0), argparse.Namespace(out=tmp_path, checkout=tmp_path))

    assert (tmp_path / "started").exists() and (tmp_path / "cleaned").exists()
    assert entry["exit_code"] is None and entry["status"] != "passed"


def test_unknown_spend_counts_against_the_cap() -> None:
    # Fails if sessions with no reported cost, or a run that left no record, let the run spend without end.
    cap = spend.SpendCap(5.0)
    cap.merge({"spent_usd": 1.0, "unknown_sessions": 2}, 5.0)
    assert cap.remaining() == 5.0 - 1.0 - 2 * spend.UNKNOWN_SESSION_USD
    cap.merge(None, cap.remaining())
    assert cap.refusal() and cap.record()["partial"] is True


def test_the_public_evidence_keeps_no_cost_stream_or_fault_text() -> None:
    # Fails if the public artifact can tell the account's limits, expiry or spend.
    kept = {
        "steps": [
            {
                **step("create", "unknown", "quota"),
                "step": 1,
                "checks": {"judge": None},
                "expected_vs_observed": [
                    {"check": "judge", "observed": "SECRET limit resets at noon"},
                    {"check": "listing", "observed": "ready"},
                ],
                "reason": "SECRET harness fault",
                "notional_usd": 12345,
                "calls": ["SECRET"],
                "answer": "SECRET",
            }
        ]
    }
    public = json.dumps(acceptance.public_steps(kept))

    assert "SECRET" not in public and "12345" not in public and "quota" not in public
    assert '"unavailable"' in public and '"listing"' in public


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"type": "assistant", "error": "server_error"}, ("infrastructure", "server_error")),
        ({"type": "assistant", "error": "billing_error"}, ("quota", "billing_error")),
        ({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}, ("quota", "rate_limit")),
        ({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}, None),
        ({"type": "assistant", "error": "authentication_failed"}, None),
    ],
)
def test_only_an_unserved_turn_is_a_service_fault(event, expected) -> None:
    # Fails if an expired login reads as a provider that did not serve the turn, which lets a release through.
    assert faults.service_fault(json.dumps(event)) == expected


def test_the_login_reaches_the_actor_and_not_the_product(tmp_path, monkeypatch) -> None:
    # Fails if the product's own server and helpers inherit the subscription's login.
    monkeypatch.setenv(isolation.OAUTH_TOKEN_VARIABLE, "token")

    assert isolation.claude_env()[0][isolation.OAUTH_TOKEN_VARIABLE] == "token"
    assert isolation.OAUTH_TOKEN_VARIABLE not in isolation.child_env(tmp_path)
