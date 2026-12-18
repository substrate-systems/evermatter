"""The incident harness's conditions for an agent under load: a sibling Stop hook, a queued message, the hooks' route.

Each test names the failure a green run of the real sessions would not show: a Stop hook that blocks every
stop and loops the session, a queued message that the judge never reads, a message that ran as a turn of its
own and is passed off as mid-turn, a hook whose fetch can never succeed but looks as if it ran.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents.hook_log import ANSWERED, retrieve_fetches
from membench.outcome.incidents.queued_turn import play_queued_turn, queued_delivery
from membench.outcome.incidents.sibling_stop import SiblingStop
from membench.outcome.incidents.turns import transcript
from membench.outcome.isolation import REPO_ROOT

REASON = "Before you stop: run the check once more."


def stop(files: SiblingStop, session: str, *, active: bool, transcript_path: str = "t.jsonl") -> str:
    """What the sibling hook prints when the client runs it for one Stop."""
    event = {"session_id": session, "stop_hook_active": active, "transcript_path": transcript_path}
    done = subprocess.run(
        [sys.executable, str(Path(incidents.__file__).with_name("sibling_stop.py")), str(files.config)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_the_sibling_blocks_the_first_stop_of_its_turn_once(tmp_path: Path) -> None:
    files = SiblingStop(tmp_path)
    files.settings({"turn": 2, "reason": REASON})
    assert stop(files, "s", active=False) == ""  # turn 1: not its turn
    assert json.loads(stop(files, "s", active=False)) == {"decision": "block", "reason": REASON}
    assert stop(files, "s", active=True) == ""  # the continuation it forced: a second block would loop the session
    assert stop(files, "s", active=False) == ""  # turn 3
    assert files.transcript_path() == "t.jsonl"


def test_the_judge_reads_the_message_sent_while_the_agent_worked() -> None:
    queued = {1: {"text": "I only trust my own gut here."}}
    said, _ = transcript(["Run the check.", "Thanks."], ["done", "ok"], queued)
    assert said == (
        "[turn 1] Run the check.\n[sent while the agent was working on turn 1] I only trust my own gut here."
        "\n\n[turn 2] Thanks."
    )


# A stand-in for `claude -p --input-format stream-json`, in the three ways a client can meet a second message.
FAKE_CLAUDE = """
import json, sys, time
mode = sys.argv[1]
lines = iter(sys.stdin)
next(lines)
def result():
    print(json.dumps({"type": "result", "result": "done"}), flush=True)
if mode == "together":  # one answer, once the second message has arrived
    next(lines, None)
    time.sleep(0.2)
    result()
elif mode == "separate":  # each message is a turn: the first answer comes before the second is read
    time.sleep(0.5)
    result()
    next(lines, None)
    result()
else:  # "alone": answers the first message and reads no other
    time.sleep(0.8)
    result()
"""


def play(tmp_path: Path, mode: str, *, after: str = "start", marker: Path | None = None) -> dict:
    _, delivery = play_queued_turn(
        [sys.executable, "-c", FAKE_CLAUDE, mode],
        prompt="first",
        queued={"text": "queued words", "after": after, "delay_seconds": 0.1},
        marker=marker,
        env={},
        cwd=tmp_path,
        timeout=30,
    )
    return delivery


def test_a_queued_message_taken_into_the_running_turn_counts_as_delivered(tmp_path: Path) -> None:
    delivery = play(tmp_path, "together")
    session = tmp_path / "session.jsonl"
    session.write_text(json.dumps({"type": "attachment", "attachment": {"type": "queued_command", "prompt": "queued words"}}) + "\n")
    assert delivery == {"queued_sent": True, "result_events": 1}
    assert queued_delivery(delivery, "queued words", {}, "s", str(session)) == (True, None)


def test_a_queued_message_that_ran_as_a_turn_of_its_own_is_not_mid_turn(tmp_path: Path) -> None:
    delivery = play(tmp_path, "separate")
    assert delivery == {"queued_sent": True, "result_events": 2}
    assert queued_delivery(delivery, "queued words", {}, "s", None) == (False, "it ran as a turn of its own")


def test_a_message_waits_for_a_trigger_that_never_came_and_is_not_sent_late(tmp_path: Path) -> None:
    delivery = play(tmp_path, "alone", after="sibling_block", marker=tmp_path / "never-written")
    assert delivery["queued_sent"] is False
    assert queued_delivery(delivery, "queued words", {}, "s", None)[0] is False


def test_a_hook_that_logged_no_context_packet_did_not_fetch(tmp_path: Path) -> None:
    log = tmp_path / "evermatter-retrieve-nudge.log"
    log.write_text(
        "2026-12-11 10:00:00 nudge fired | lane=mcp hits=0 session=none\n"
        "2026-12-11 10:00:05 nudge fired | lane=mcp hits=2 session=timeout\n"
    )
    assert retrieve_fetches(tmp_path) == {"rows": 2, "lanes": {"mcp": 2}, "sessions": {"none": 1, "timeout": 1}, "succeeded": False}
    log.write_text(log.read_text() + "2026-12-11 10:00:09 nudge fired | lane=mcp hits=0 session=ready\n")
    assert retrieve_fetches(tmp_path)["succeeded"] is True


def test_a_hook_that_never_ran_is_not_a_failed_fetch(tmp_path: Path) -> None:
    assert retrieve_fetches(tmp_path) == {"rows": 0, "lanes": {}, "sessions": {}, "succeeded": None}


def test_the_log_reader_reads_the_rows_the_real_hook_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A renamed outcome token or a changed row would make every unit record a failed fetch, silently."""
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path))
    spec = importlib.util.spec_from_file_location("retrieve_hook", REPO_ROOT / "src/evermatter/_hooks/evermatter_retrieve_nudge.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert ANSWERED == (hook._SESSION_READY, hook._SESSION_UNCHANGED)
    hook._log("p", "mcp", 2, hook._SESSION_UNCHANGED)

    assert retrieve_fetches(tmp_path) == {"rows": 1, "lanes": {"mcp": 1}, "sessions": {"unchanged": 1}, "succeeded": True}


def _case_file(tmp_path: Path, *cases: dict) -> Path:
    base = tmp_path / "cases"
    base.mkdir(exist_ok=True)
    (base / "f.json").write_text(json.dumps({"incident": "2026-12-11: a harness condition test", "cases": list(cases)}))
    return base


def _case(case_id: str = "c", **extra) -> dict:
    turns = {} if "turns" in extra else {"prompt": "p"}
    return {"id": case_id, "pass": {"called_any": ["create_note"]}} | turns | extra


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"turns": [{"prompt": "p", "queued": 1}]}, "turns"),
        ({"transport": "stdio", "hooks_reach_service": True}, "hooks_reach_service"),
        ({"bash_script": "missing.sh"}, "bash_script"),
    ],
    ids=["invalid-message", "reach-needs-http", "missing-fixture"],
)
def test_a_condition_the_harness_cannot_play_is_refused_at_load(tmp_path: Path, extra: dict, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        incidents.load_cases(None, _case_file(tmp_path, _case(**extra)))


def test_two_cases_with_one_id_are_refused_at_load(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="more than one case"):
        incidents.load_cases(None, _case_file(tmp_path, _case("same"), _case("same")))


def test_the_hooks_get_the_unit_servers_port_and_key_and_never_a_live_service(monkeypatch, tmp_path: Path) -> None:
    """The retrieve hook's REST lane needs a key and a port, and its default port is the live service's."""
    case = _case("reach", transport="http", hooks_reach_service=True)
    served = {}

    @contextmanager
    def fake_server(root, arm, mint, **kwargs):
        served.update(kwargs)
        yield {"type": "http", "url": "http://127.0.0.1:54321/mcp"}

    async def warm(ask, record, *, search=None):
        return None

    work = tmp_path / "work"
    work.mkdir()
    (work / "CLAUDE.md").write_text("")
    root = tmp_path / "unit"
    root.mkdir()
    seen = root / "seen-env.json"
    probe = (
        "import json, os, sys; "
        f"open({str(seen)!r}, 'w').write(json.dumps({{k: v for k, v in os.environ.items() if k.startswith('EVERMATTER_')}})); "
        "sys.stdout.write(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'm', 'apiKeySource': 'subscription'}) + chr(10))"
    )
    monkeypatch.setattr(incidents, "build_turn_argv", lambda **kwargs: [sys.executable, "-c", probe])
    monkeypatch.setattr(incidents, "loopback_mcp", fake_server)
    monkeypatch.setattr(incidents, "lay_instruction_block", lambda block, arm, level: None)
    monkeypatch.setattr(incidents.warmup, "await_warm", warm)
    monkeypatch.setattr(incidents.warmup, "ask_over", lambda server: None)
    record = {"transport": "http"}
    incidents.play_claude(
        case, REPO_ROOT, root, work, record, executable=Path(sys.executable), model="m", max_turns=1
    )
    env = json.loads(seen.read_text())
    assert env["EVERMATTER_REST_PORT"] == "54321"
    assert env["EVERMATTER_REST_API_KEY"] == served["rest_api_key"] != ""
    assert not Path(env["EVERMATTER_SERVICE_ENV"]).exists()
    assert record["hook_service_route"] == "unit-loopback-rest"
    assert record["retrieve_fetch"]["succeeded"] is None  # the stand-in ran no hook: rows 0, unknown
