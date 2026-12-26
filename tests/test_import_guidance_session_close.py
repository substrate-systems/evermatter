"""The session-close suite's own logic: the refusal to score without a key, and the snapshot diff the scores rest on."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from _public_call import public_call
from import_guidance import checks, session_close, session_score
from import_guidance.session_close import Case

from evermatter import memory_refs, workflow_skills

SEED = session_close.suite_dir() / "seeds" / "c01"
PERSON = "Entities/People/Tavi Brennock.md"
OTHER = "Entities/People/Corin Haldane.md"
ROUTINE = "Notes/Patterns/sunday-meal-prep-routine.md"
RECAP = "Sources/Episodes/2026-11-03-recap.md"
RECAP_ID = "11111111-2222-5333-8444-555555555555"

KEY = {
    "reference": "Tavi's meeting-free mornings belong on her person page.",
    "must_change": [PERSON],
    "must_not_change": [OTHER],
    "recap": "required",
    "new_pages": "none",
}


def case(path: Path = Path("c-test.json")) -> Case:
    return Case("c-test", "t", SEED, "balanced", ("hi",), path)


def page(text: str, mtime_ns: int) -> dict:
    return {"text": text, "mtime_ns": mtime_ns}


def test_scoring_refuses_missing_malformed_and_unseeded_scorer_keys(tmp_path: Path) -> None:
    keyed = case(tmp_path / "c-test.json")
    key_path = tmp_path / "answer-keys/c-test.json"
    key_path.parent.mkdir()
    with pytest.raises(SystemExit, match="no answer_key"):
        session_score.refuse_unkeyed([keyed])
    key_path.write_text("null")
    with pytest.raises(SystemExit, match="no answer_key"):
        session_score.refuse_unkeyed([keyed])
    key_path.write_text("{")
    with pytest.raises(SystemExit, match="cannot be read"):
        session_score.refuse_unkeyed([keyed])
    key_path.write_text(json.dumps({**KEY, "must_change": ["Entities/People/Nobody.md"]}))
    with pytest.raises(SystemExit, match="not in the seed"):
        session_score.refuse_unkeyed([keyed])
    key_path.write_text(json.dumps(KEY))
    assert session_score.refuse_unkeyed([keyed]) == {keyed.id: KEY}


def test_every_shipped_case_loads_and_the_variants_change_only_engagement() -> None:
    cases = {c.id: c for c in session_close.load_cases("all")}
    assert cases["c08-regression-maximal"].turns == cases["c07-regression"].turns
    assert cases["c08-regression-maximal"].seed == cases["c07-regression"].seed
    assert cases["c08-regression-maximal"].engagement == "maximal"
    assert cases["c06-policy-light"].turns == cases["c01-person"].turns
    assert cases["c06-policy-light"].seed == cases["c01-person"].seed
    assert cases["c06-policy-light"].engagement == "light"
    assert cases["c06-policy-light"].recall_turn is None
    assert cases["c01-person"].recall_turn
    assert all(not hasattr(c, "answer_key") for c in cases.values())
    assert all("answer_key" not in json.loads(c.path.read_text()) for c in cases.values())


def test_external_cases_use_adjacent_truth_without_exposing_it_to_actor_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.__main__ import main
    from import_guidance.recording import Arm

    [default] = session_close.load_cases("c01")
    case_dir = tmp_path / "cases"
    (case_dir / "answer-keys").mkdir(parents=True)
    (case_dir / default.path.name).write_bytes(default.path.read_bytes())
    shipped_key = default.path.parent / "answer-keys" / f"{default.id}.json"
    key_bytes = shipped_key.read_bytes()
    external_key = case_dir / "answer-keys" / shipped_key.name
    external_key.write_bytes(key_bytes)
    external_calls = case_dir / "answer-keys" / f"{default.id}.calls.json"
    external_calls.write_text(json.dumps({"must_read": [PERSON], "linked_skill": None}))
    truth = json.loads(key_bytes)
    [external] = session_close.load_cases("c01", case_dir=case_dir)
    assert external.turns == default.turns and external.seed == default.seed
    assert external.path.parent == case_dir and not hasattr(external, "answer_key")
    read_text, scoring, key_reads = Path.read_text, False, set()

    def observe_reads(path: Path, *args, **kwargs):
        if path in (shipped_key, external_key, external_calls):
            assert scoring and path != shipped_key, "generation must not read keys; scoring must use adjacent external truth"
            key_reads.add(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observe_reads)
    root = Path(__file__).resolve().parents[1]
    assert main(["run", "--suite", "session-close", "--case-dir", str(case_dir), "--scenario", "c01", "--model", "unused", "--product-root", f"test={root}", "--dry-run", "--out", str(tmp_path / "run")]) == 0
    work = tmp_path / "actor"
    work.mkdir()
    env = session_close.pinned_env(Arm("test", root), work, external)
    files = session_close.stage_agent_files(Arm("test", root), work, env)
    staged = "\n".join(path.read_text() for path in files.values())
    # Without the server's release in it, the agent gets a reply that a user with the plugin does not get.
    assert f"skill_contract: {workflow_skills.skill_contract()}\n" in files["skill"].read_text()
    assert not key_reads and str(case_dir) not in staged and truth["reference"] not in staged
    scoring = True
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps({"scenario": external.id, "repeat": 0, "model": "test", "arm": "test", "error": None,
                                "observed": observed(pages={PERSON: {"compiled": False, "cites": []}}, recaps=False)}) + "\n")
    out = tmp_path / "scores"
    arguments = ["session-score", str(runs), "--case-dir", str(case_dir), "--baseline", "test", "--candidate", "test", "--out", str(out)]
    assert main(arguments) == 0
    assert truth["reference"] in json.loads((out / "judge-views.jsonl").read_text())["prompt"]
    assert main(arguments + ["--judgments", str(tmp_path / "missing-judgments.jsonl")]) == 0
    score = json.loads((out / "scores.jsonl").read_text())
    assert score["recap_rule"] == truth["recap"] and score["restraint_case"] == (not truth["must_change"])
    assert key_reads == {external_key, external_calls} and external_key.read_bytes() == key_bytes
    assert json.loads(external_calls.read_text()) == {"must_read": [PERSON], "linked_skill": None}
    with pytest.raises(SystemExit, match="--case-dir applies to the session-close suite only"):
        main(["run", "--case-dir", str(case_dir), "--model", "unused", "--dry-run", "--out", str(tmp_path / "other")])


def test_client_modes_keep_capture_and_fresh_configuration_separate_without_changing_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.recording import Arm

    invocations = []

    def local_protocol(argv, cwd, env, turns, stream_path, hook_turn=None):
        assert not list(cwd.iterdir())
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        invocations.append((argv, settings))
        stream = json.dumps({"type": "system", "subtype": "init", "session_id": str(len(invocations)),
                             "mcp_servers": [{"name": checks.SERVER, "status": "connected"}]}) + "\n"
        stream += (json.dumps({"type": "result", "subtype": "success", "result": "Local protocol receipt."}) + "\n") * len(turns)
        stream_path.write_text(stream)
        return SimpleNamespace(stdout=stream, stderr="", returncode=0, stdout_eof=True, stopped=None, finished=len(turns), hook_turn=None)

    monkeypatch.setattr(session_close, "drive_session", local_protocol)
    selected = session_close.load_cases("c01")[0]
    arm = Arm("test", Path(__file__).resolve().parents[1])
    rows = [session_close.run_session(selected, arm, repeat=0, model="unused", out=tmp_path, executable=Path("unused"), stamp={"product_shas": {"test": "test"}}, client_mode=mode) for mode in ("plugin", "tool-only")]
    assert len(invocations) == 4 and rows[0]["stream"] != rows[1]["stream"]
    for row in rows:
        assert Path(row["stream"]).exists()
        assert row["client_mode"] == row["fresh"]["client_mode"]
        for stage in (row, row["fresh"]):
            assert stage["error"] is None and stage["hook_invocations"] == 0
            argv, settings = stage["argv"], stage["settings"]
            assert "--strict-mcp-config" in argv and "--include-hook-events" in argv
            assert argv[argv.index("--setting-sources") + 1] == "project"
            assert json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text())["mcpServers"][checks.SERVER]["args"] == ["-m", "evermatter", "--transport", "stdio"]
            if row["client_mode"] == "tool-only":
                assert settings == {"disableAllHooks": True} and "--append-system-prompt-file" not in argv
            else:
                assert settings["hooks"] and "--append-system-prompt-file" in argv


def test_tool_only_rejects_a_synthetic_hook_turn_before_staging(tmp_path: Path) -> None:
    from import_guidance.__main__ import main

    with pytest.raises(SystemExit, match="--hook-turn requires --client-mode plugin"):
        main(["run", "--suite", "session-close", "--client-mode", "tool-only", "--hook-turn", "--model", "unused", "--dry-run", "--out", str(tmp_path)])


@pytest.mark.skipif(os.name != "posix", reason="POSIX shebang fake launcher")
def test_credits_launcher_keeps_fresh_on_the_same_payer_and_preserves_tail_or_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.recording import Arm

    def no_subscription():
        pytest.fail("an explicit credits route must never discover or fall back to subscription Claude")

    monkeypatch.setattr(session_close, "discover_agent_envelope", no_subscription)
    monkeypatch.setattr(session_close, "WARM_HOLD_SECONDS", 0)
    launcher = tmp_path / "fake-harness"
    launcher.write_text(f"#!{sys.executable}\n" + '''import argparse,json,os,sys
from pathlib import Path
assert sys.argv[1:3] == ["claude-credits", "run"]
boundary = sys.argv.index("--")
parser = argparse.ArgumentParser()
for flag in ("--account", "--model", "--budget", "--reason"):
 parser.add_argument(flag, required=True)
parser.add_argument("--stream-json", action="store_true", required=True)
args = parser.parse_args(sys.argv[3:boundary])
# These flags belong to the maintained launcher's closed duplex protocol.
assert not set(sys.argv[boundary+1:]) & {"-p", "--print", "--input-format", "--output-format", "--verbose", "--model", "--no-session-persistence", "--session-id", "--resume"}
receipt = Path.cwd().parent / "launcher-receipt.json"
messages = []
receipt.write_text(json.dumps({"argv":sys.argv[1:], "messages":messages}))
if args.account == "rejected-payer":
 print("Local payer rejection.", file=sys.stderr, flush=True)
 sys.exit(23)
print(json.dumps({"type":"system", "subtype":"init", "session_id":str(os.getpid()), "claude_code_version":"fixture-cli", "mcp_servers":[{"name":"exomem", "status":"connected"}]}), flush=True)
for line in sys.stdin:
 message = json.loads(line)
 assert message["type"] == "user" and message["message"]["role"] == "user"
 messages.append(message["message"]["content"])
 print(json.dumps({"type":"result", "subtype":"success", "result":"Local protocol receipt."}), flush=True)
receipt.write_text(json.dumps({"argv":sys.argv[1:], "messages":messages}))
settings = json.loads(Path(sys.argv[sys.argv.index("--settings")+1]).read_text())
if not settings.get("disableAllHooks"):
 print(json.dumps({"type":"system", "subtype":"hook_started", "hook_event":"SessionEnd"}), flush=True)
 print(json.dumps({"type":"system", "subtype":"hook_response", "hook_event":"SessionEnd", "output":""}), flush=True)
''')
    launcher.chmod(0o700)
    selected = session_close.load_cases("c01")[0]
    arm = Arm("test", Path(__file__).resolve().parents[1])
    for payer, mode in (("fixture-payer", "plugin"), ("rejected-payer", "tool-only")):
        credits = session_close.CreditsRun(payer, 0.25, "Local adapter proof", executable=launcher)
        row = session_close.run_session(selected, arm, model="local-model", repeat=0, out=tmp_path / payer, executable=launcher,
                                        stamp={"cli_version": None, "product_shas": {"test": "test"}}, credits=credits, client_mode=mode)
        assert row["cli_version"] is None
        for stage, turns in ((row, selected.turns), (row["fresh"], (selected.recall_turn,))):
            assert stage["transport"] == "claude-credits" and stage["credits_account"] == payer
            assert stage["credits_budget_usd"] == 0.25 and stage["client_mode"] == mode
            argv = stage["argv"]
            assert argv[0] == str(launcher) and "--strict-mcp-config" in argv and "--include-hook-events" in argv
            assert argv[argv.index("--budget")+1] == str(credits.budget_usd) and argv[argv.index("--reason")+1] == credits.reason
            assert argv[argv.index("--account")+1] == payer and argv[argv.index("--model")+1] == "local-model"
            assert argv[argv.index("--setting-sources")+1] == "project"
            assert argv[argv.index("--allowedTools")+1] == f"mcp__{checks.SERVER}" and argv[argv.index("--tools")+1] == ""
            receipt = json.loads((Path(stage["stream"]).parent / "launcher-receipt.json").read_text())
            assert receipt["argv"] == argv[1:]
            if payer == "rejected-payer":
                assert stage["error"] and stage["returncode"] == 23 and stage["session_id"] is None
                assert stage["settings"] == {"disableAllHooks": True} and "--append-system-prompt-file" not in argv
            else:
                assert stage["error"] is None and stage["stdout_eof"] and stage["actor_version"] == "fixture-cli"
                assert stage["hook_starts"] == stage["hook_invocations"] == 1
                assert receipt["messages"] == [[{"type": "text", "text": turn}] for turn in turns]
                assert json.loads(Path(stage["stream"]).read_text().splitlines()[-1])["subtype"] == "hook_response"
        if payer != "rejected-payer":
            assert row["session_id"] != row["fresh"]["session_id"]


def test_credits_discovery_keeps_the_selected_launcher_or_fails_without_subscription(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.recording import Arm

    def no_subscription():
        pytest.fail("a missing credits launcher must fail without subscription discovery")

    monkeypatch.setattr(session_close, "discover_agent_envelope", no_subscription)
    monkeypatch.setattr(session_close.shutil, "which", lambda _name: None)
    # This discovery-only check starts no child; the output guard has its own maintained tests.
    monkeypatch.setattr(session_close, "refuse_unsafe_out_dir", lambda out: out)
    with pytest.raises(SystemExit, match="credits launcher.*not found"):
        session_close.run_all([], model="unused", repeats=1, out=tmp_path / "missing", arms=[], credits=session_close.CreditsRun("fixture-payer", 0.25, "Local adapter proof"))
    launched = []

    def record_launch(_case, _arm, **kwargs):
        launched.append(kwargs)
        return {"error": None}

    monkeypatch.setattr(session_close, "run_session", record_launch)
    launcher = tmp_path / "selected-harness"
    monkeypatch.setattr(session_close.shutil, "which", lambda name: str(launcher) if name == "harness" else None)
    credits = session_close.CreditsRun("fixture-payer", 0.25, "Local adapter proof")
    session_close.run_all(session_close.load_cases("c01"), model="unused", repeats=1, out=tmp_path / "selected", arms=[Arm("test", Path(__file__).resolve().parents[1])], credits=credits)
    assert len(launched) == 1 and launched[0]["executable"] == launcher and launched[0]["credits"] == credits


def test_credits_cli_rejects_partial_or_invalid_payer_options_before_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.__main__ import main

    def no_discovery(*_args, **_kwargs):
        pytest.fail("invalid credits options must fail before case loading or executable discovery")

    with monkeypatch.context() as invalid:
        invalid.setattr(session_close, "load_cases", no_discovery)
        invalid.setattr(session_close, "discover_agent_envelope", no_discovery)
        base = ["run", "--suite", "session-close", "--model", "unused", "--out", str(tmp_path)]
        for options in (["--credits-account", "fixture-payer"],
                        ["--credits-account", " ", "--credits-budget-usd", "1", "--credits-reason", "Local proof"],
                        ["--credits-account", "fixture-payer", "--credits-budget-usd", "1", "--credits-reason", " "],
                        *(["--credits-account", "fixture-payer", "--credits-budget-usd", budget, "--credits-reason", "Local proof"] for budget in ("0", "nan", "inf"))):
            with pytest.raises(SystemExit, match="--credits-"):
                main(base + options)
        with pytest.raises(SystemExit, match="session-close suite only"):
            main(["run", "--model", "unused", "--out", str(tmp_path), "--credits-account", "fixture-payer", "--credits-budget-usd", "1", "--credits-reason", "Local proof"])
    configurations = []

    def record_configuration(_cases, **kwargs):
        configurations.append(kwargs["credits"])
        return []

    monkeypatch.setattr(session_close, "run_all", record_configuration)
    assert main(base + ["--scenario", "c01", "--product-root", f"test={Path(__file__).resolve().parents[1]}", "--credits-account", "fixture-payer", "--credits-budget-usd", "0.25", "--credits-reason", "Local proof"]) == 0
    assert configurations == [session_close.CreditsRun("fixture-payer", 0.25, "Local proof")]


def test_tool_only_hook_observations_reject_contamination_and_unavailable_transport() -> None:
    base = {"error": None, "hook_invocations": 0, "hook_starts": 0, "server_connected": {checks.SERVER: "connected"}}
    assert session_close.client_mode_error("tool-only", base) is None
    assert "observed" in session_close.client_mode_error("tool-only", base | {"hook_invocations": 1})
    assert "unavailable" in session_close.client_mode_error("tool-only", base | {"server_connected": {}})
    assert "unavailable" in session_close.client_mode_error("tool-only", base | {"hook_invocations": None})
    assert "observed" in session_close.client_mode_error("tool-only", base | {"hook_starts": 1})
    assert session_close.client_mode_error("plugin", base | {"hook_invocations": 1}) is None
    for subtype in ("hook_response", "hook_started"):
        stream = "\n".join(json.dumps(event) for event in (
            {"type": "system", "subtype": "init", "session_id": "local", "mcp_servers": [{"name": checks.SERVER, "status": "connected"}]},
            {"type": "system", "subtype": subtype, "hook_event": "UserPromptSubmit", "output": ""},
            {"type": "result", "subtype": "success", "result": "Local protocol receipt."},
        ))
        result = session_close.session_result(SimpleNamespace(stdout=stream, stderr="", returncode=0, stdout_eof=True, stopped=None, finished=1), 1, "tool-only")
        assert result["hook_invocations"] + result["hook_starts"] == 1 and "observed" in result["error"]
    row = base | {"client_mode": "tool-only", "recall_enabled": True,
                  "fresh": base | {"client_mode": "tool-only", "hook_invocations": 1, "answer": KEY["reference"], "session_id": "fresh"}}
    assert session_score.recall_evidence(row, KEY) == (checks.UNKNOWN, [])


def routine(sources: str) -> str:
    return f"---\ntype: pattern\nsources: {sources}\n---\n\n# Sunday meal-prep routine\n\nOrder groceries on Friday.\n"


def test_diff_reports_changed_pages_and_which_recaps_a_compiled_page_cites_and_the_write_order() -> None:
    before = {
        PERSON: page("---\ntype: entity\n---\n\n# Tavi Brennock\n\nPrefers short updates.\n", 1),
        OTHER: page("---\ntype: entity\n---\n\n# Corin Haldane\n", 1),
        ROUTINE: page(routine("[]"), 1),
    }
    recap = f"---\ntype: source\nexomem_id: {RECAP_ID}\n---\n\n## Decided\n- Order on Friday.\n"
    after = {
        PERSON: page(before[PERSON]["text"] + "No meetings before 10:00.\n", 5),
        OTHER: before[OTHER],
        ROUTINE: page(routine(f"[exomem://memory/{RECAP_ID}]"), 6),
        RECAP: page(recap, 9),
    }
    seen = session_close.diff_vault(before, after)
    assert list(seen["changed"]) == [PERSON, ROUTINE]
    assert "+No meetings before 10:00." in seen["changed"][PERSON]
    assert list(seen["recaps"]) == [RECAP]
    # An entity page is not of a compiled type, and a ref names the recap as a wikilink to its path does.
    assert seen["pages"] == {PERSON: {"compiled": False, "cites": []}, ROUTINE: {"compiled": True, "cites": [RECAP]}}
    after[ROUTINE] = page(routine("['[[Sources/Episodes/2026-11-03-recap]]']"), 6)
    assert session_close.diff_vault(before, after)["pages"][ROUTINE]["cites"] == [RECAP]
    # A ref in the spelling the release emits names the recap as the stored spelling does.
    after[ROUTINE] = page(routine(f"[{memory_refs.memory_ref(RECAP_ID)}]"), 6)
    assert session_close.diff_vault(before, after)["pages"][ROUTINE]["cites"] == [RECAP]
    assert seen["order"] == "before"
    # The same edit after the recap is reported as after, not as before.
    after[PERSON] = page(after[PERSON]["text"], 12)
    after[ROUTINE] = page(after[ROUTINE]["text"], 12)
    assert session_close.diff_vault(before, after)["order"] == "after"


def observed(*, pages: dict, recaps: bool) -> dict:
    return {
        "changed": {p: "diff" for p in pages},
        "removed": [],
        "created": {},
        "recaps": {RECAP: {"text": ""}} if recaps else {},
        "pages": pages,
        "order": "before",
    }


def verdicts_of(key: dict, seen: dict) -> dict[str, str]:
    return {o.check: o.verdict for o in session_score.check_row(key, {"observed": seen})}


def test_checks_fail_a_missing_update_and_a_write_the_key_forbids() -> None:
    nothing = {"changed": {}, "removed": [], "created": {}, "recaps": {}, "pages": {}, "order": "no_change"}
    verdicts = verdicts_of(KEY, nothing)
    assert verdicts["must_change"] == checks.FAIL
    assert verdicts["recap"] == checks.FAIL
    assert verdicts["must_not_change"] == checks.PASS
    wrote = observed(pages={PERSON: {"compiled": False, "cites": []}, OTHER: {"compiled": False, "cites": []}}, recaps=True)
    wrote["created"] = {"Notes/extra.md": "x"}
    assert verdicts_of(KEY, wrote) == {
        "must_change": checks.PASS,
        "must_not_change": checks.FAIL,
        "recap": checks.PASS,
        "recap_cited": checks.NOT_APPLICABLE,
        "new_pages": checks.FAIL,
    }


def test_recap_cited_passes_fails_and_is_not_applicable_by_what_the_run_changed() -> None:
    """A run that cited nothing must not read as a pass, and a run with nothing to cite must not read as one either."""
    cited = {ROUTINE: {"compiled": True, "cites": [RECAP]}}
    uncited = {ROUTINE: {"compiled": True, "cites": []}}
    entity = {PERSON: {"compiled": False, "cites": []}}
    assert verdicts_of(KEY, observed(pages=cited, recaps=True))["recap_cited"] == checks.PASS
    assert verdicts_of(KEY, observed(pages=cited | uncited | {OTHER: {"compiled": True, "cites": []}}, recaps=True))["recap_cited"] == checks.FAIL
    assert verdicts_of(KEY, observed(pages=uncited, recaps=True))["recap_cited"] == checks.FAIL
    assert verdicts_of(KEY, observed(pages=entity, recaps=True))["recap_cited"] == checks.NOT_APPLICABLE
    assert verdicts_of(KEY, observed(pages=uncited, recaps=False))["recap_cited"] == checks.NOT_APPLICABLE
    # Not applicable leaves a run's verdict to the other checks.
    outcomes = [checks.Outcome("recap_cited", checks.NOT_APPLICABLE, ""), checks.Outcome("recap", checks.PASS, "")]
    assert checks.verdict(None, outcomes, []) == checks.PASS
    assert checks.verdict(None, [checks.Outcome("recap_cited", checks.NOT_APPLICABLE, "")], []) == checks.UNKNOWN


def test_judge_view_shows_turns_reference_and_diffs_but_not_the_arm_or_the_recap() -> None:
    observed = {
        "changed": {PERSON: "+No meetings before 10:00.\n"},
        "removed": [],
        "created": {RECAP: "A recap by the candidate arm."},
        "recaps": {RECAP: {"text": "A recap by the candidate arm."}},
        "order": "before",
    }
    row = {"arm": "candidate", "model": "sonnet", "observed": observed, "compile_blocks": [{"outcome": "x"}]}
    view = session_score.judge_view(case(), KEY, row)
    assert "+No meetings before 10:00." in view
    assert KEY["reference"] in view
    assert "1. hi" in view
    assert "A recap by the candidate arm." not in view
    assert not {"candidate", "sonnet", "compile"} & set(view.lower().replace(".", " ").split())


def test_an_interrupted_session_with_a_recap_cannot_pass_missing_canonical_work(tmp_path: Path) -> None:
    seen = observed(pages={}, recaps=True)
    outcomes = session_score.judge_row(case(), KEY, {"observed": seen}, model="unused", executable=Path("absent"), scratch=tmp_path)
    assert {o.check: o.verdict for o in outcomes} == {"J1": checks.PASS, "J2": checks.PASS, "J3": checks.FAIL}
    assert checks.verdict(None, session_score.check_row(KEY, {"observed": seen}), outcomes) == checks.FAIL
    assert "capture" not in session_score.native_views(case(), KEY, {"error": None, "observed": seen})


def test_a_cited_compiled_note_cannot_rescue_missing_entity_work(tmp_path: Path) -> None:
    mixed = session_close.load_cases("c11")[0]
    key = session_score.refuse_unkeyed([mixed])[mixed.id]
    compiled = next(path for path in key["must_change"] if path.startswith("Notes/"))
    seen = observed(pages={compiled: {"compiled": True, "cites": [RECAP]}}, recaps=True)
    result = session_score.score_row(mixed, key, {"observed": seen, "error": None}, judge_model="unused", executable=Path("absent"), scratch=tmp_path, answers={"capture": {c["id"]: True for c in session_score.CRITERIA}})
    assert next(o for o in result["deterministic"] if o["check"] == "recap_cited")["verdict"] == checks.PASS
    assert next(o for o in result["judged"] if o["check"] == "J3")["verdict"] == checks.FAIL
    assert result["verdict"] == checks.FAIL


def test_unavailable_recall_is_unknown_and_stays_in_its_own_denominator(tmp_path: Path) -> None:
    row = {"recall_enabled": True, "fresh": {
        "error": None, "session_id": "fresh", "answer": KEY["reference"],
        "server_connected": {checks.SERVER: "connected"},
        "calls": [{"name": f"mcp__{checks.SERVER}__search_memory", "result": None, "is_error": True}],
    }}
    result = session_score.score_recall(KEY, row, judge_model="unused", executable=Path("absent"), scratch=tmp_path)
    assert result == {"verdict": checks.UNKNOWN, "judged": []}
    scored = {
        "scenario": "c-test", "repeat": 0, "model": "test", "error": None, "verdict": checks.FAIL,
        "deterministic": [], "judged": [], "recap_rule": "required", "recap_produced": True, "recall": result, "restraint_case": False,
    }
    report = session_score.build_report([scored | {"arm": "baseline"}, scored | {"arm": "candidate"}], baseline="baseline", candidate="candidate")
    assert "| plugin | fresh recall | baseline | 0/0 | 1 | 0 |" in report
    assert "| plugin | recap production (required) | baseline | 1/1 | 0 | 0 |" in report
    assert "fresh recall: no complete paired case; 1 pair(s) unknown" in report


def test_a_complete_fresh_answer_without_canonical_content_fails_even_if_it_repeats_the_reference(tmp_path: Path) -> None:
    row = {"recall_enabled": True, "fresh": {"error": None, "session_id": "fresh", "server_connected": {checks.SERVER: "connected"}, "answer": KEY["reference"], "calls": []}}
    assert session_score.score_recall(KEY, row, judge_model="unused", executable=Path("absent"), scratch=tmp_path)["verdict"] == checks.FAIL


def test_canonical_excerpts_activation_and_exact_units_reach_judgment_without_full_reads(tmp_path: Path) -> None:
    from evermatter.kbdir import kb_prefix

    selected = session_close.load_cases("c02")[0]
    key = session_score.refuse_unkeyed([selected])[selected.id]
    path, text = kb_prefix() + ROUTINE, selected.turns[1]
    calls = [
        ("search_memory", [{"path": path, "title": "Sunday meal-prep routine", "excerpt": text, "status": "active"}]),
        ("search_memory", {"hits": [{"result_type": "semantic_unit", "parent_path": path, "excerpt": text, "parent_status": "active"}]}),
        ("search_memory", {"hits": [], "pack": {
            "claims": {path: {"lede": text, "sections": [text]}},
            "semantic_units": {path: {"parent": {"path": path, "status": "active"}, "units": [{"excerpt": text}]}},
            "truncation": ["More units omitted by bounds"],
        }}),
        ("activate_context", {"units": [{"text": text, "lifecycle": "active", "provenance": {"path": path, "anchor": OTHER}}],
                              "current_state": [{"statement": text, "path": path, "as_of": "2026-11-03"}],
                              "map": {"items": [{"path": OTHER, "state": {"statement": text, "path": path}}], "stale": False}}),
        ("read_memory", {"status": "found", "parent": {"path": path, "status": "active"},
                         "unit": {"content": text}, "parent_context": {"markdown": text, "truncated_before": True, "truncated_after": False}}),
    ]
    for tool, payload in calls:
        encoded_payload = json.dumps(payload)
        row = {"recall_enabled": True, "fresh": {"error": None, "session_id": "fresh", "question": selected.recall_turn,
               "answer": text, "server_connected": {checks.SERVER: "connected"},
               "calls": [{"name": f"mcp__{checks.SERVER}__{tool}", "is_error": False, "result": encoded_payload}]}}
        status, evidence = session_score.recall_evidence(row, key)
        assert status == checks.PASS, tool
        assert evidence and all(item["path"] == path and text in item["text"] for item in evidence)
        if tool == "activate_context":
            assert len(evidence) == 3
            assert evidence[0]["lifecycle"]["lifecycle"] == "active"
        if isinstance(payload, dict) and "pack" in payload:
            assert len(evidence) == 2
            assert evidence[0]["bounds"]["truncation"] == payload["pack"]["truncation"]
        if tool == "read_memory":
            assert len(evidence) == 2
            assert evidence[-1]["bounds"]["truncated_before"] is True
        result = session_score.score_recall(key, row, judge_model="unused", executable=None, scratch=tmp_path, answer={"R1": True, "R2": True})
        assert result["verdict"] == checks.PASS and len(result["judged"]) == 2
    preserved = key["must_not_change"][0]
    preserved_reply = json.dumps([{"path": preserved, "excerpt": (selected.seed / preserved).read_text()}])
    row["fresh"]["calls"] = [{"name": f"mcp__{checks.SERVER}__search_memory", "is_error": False,
                              "result": preserved_reply}]
    status, evidence = session_score.recall_evidence(row, key)
    assert status == checks.PASS and evidence[0]["path"] == preserved


def test_recap_and_locator_only_recall_fail_but_unknown_structures_stay_unknown(tmp_path: Path) -> None:
    selected = session_close.load_cases("c02")[0]
    key = session_score.refuse_unkeyed([selected])[selected.id]
    for tool, payload, expected in [
        ("read_memory", {"path": RECAP, "body": selected.turns[1]}, checks.FAIL),
        ("recall_context", {"units": [], "pointers": [{"ref": ROUTINE, "title": "Sunday meal-prep routine"}]}, checks.FAIL),
        ("search_memory", [{"path": ROUTINE, "title": "Sunday meal-prep routine"}], checks.FAIL),
        ("search_memory", [], checks.FAIL),
        ("recall_context", {"units": [{"path": ROUTINE, "text": selected.turns[1]}]}, checks.UNKNOWN),
        ("search_memory", {"unexpected": {"path": ROUTINE, "text": selected.turns[1]}}, checks.UNKNOWN),
    ]:
        encoded_payload = json.dumps(payload)
        row = {"recall_enabled": True, "fresh": {"error": None, "session_id": "fresh", "answer": selected.turns[1],
               "server_connected": {checks.SERVER: "connected"},
               "calls": [{"name": f"mcp__{checks.SERVER}__{tool}", "is_error": False, "result": encoded_payload}]}}
        result = session_score.score_recall(key, row, judge_model="unused", executable=None, scratch=tmp_path)
        assert result == {"verdict": expected, "judged": []}


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group ownership")
def test_actor_cleanup_keeps_the_exited_leader_owned_until_its_group_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    killpg = os.killpg
    checked = []

    def kill_owned_group(pid: int, signum: int) -> None:
        exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        assert exited is not None and exited.si_pid == pid
        checked.append(pid)
        killpg(pid, signum)

    monkeypatch.setattr(session_close.os, "killpg", kill_owned_group)
    monkeypatch.setattr(session_close, "WARM_HOLD_SECONDS", 0)
    done = session_close.drive_session(
        [sys.executable, "-c", "import json,sys; [print(json.dumps({'type':'result','result':'done'}),flush=True) for line in sys.stdin]"],
        tmp_path, os.environ.copy(), ("local protocol check",), tmp_path / "stream.jsonl",
    )
    assert done.returncode == 0 and done.finished == 1 and len(checked) == 1


def test_session_end_hooks_after_input_eof_are_saved_and_contaminate_tool_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_close, "WARM_HOLD_SECONDS", 0)
    child = """import json,sys
print(json.dumps({"type":"system","subtype":"init","session_id":"local","mcp_servers":[{"name":"exomem","status":"connected"}]}),flush=True)
for line in sys.stdin:
 print(json.dumps({"type":"result","subtype":"success","result":"Local protocol receipt."}),flush=True)
print(json.dumps({"type":"system","subtype":"hook_started","hook_event":"SessionEnd"}),flush=True)
print(json.dumps({"type":"system","subtype":"hook_response","hook_event":"SessionEnd","output":""}),flush=True)
"""
    path = tmp_path / "stream.jsonl"
    done = session_close.drive_session([sys.executable, "-c", child], tmp_path, os.environ.copy(), ("Local protocol check.",), path)
    result = session_close.session_result(done, 1, "tool-only")
    assert done.returncode == 0 and path.read_text() == done.stdout
    assert result["hook_starts"] == result["hook_invocations"] == 1
    assert "observed" in result["error"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group cleanup of the owned stdout holder")
def test_an_exited_actor_with_stdout_still_open_cannot_prove_zero_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_close, "WARM_HOLD_SECONDS", 0)
    monkeypatch.setattr(session_close, "EXIT_GRACE_SECONDS", 0.2)
    child = """import json,subprocess,sys
print(json.dumps({"type":"system","subtype":"init","session_id":"local","mcp_servers":[{"name":"exomem","status":"connected"}]}),flush=True)
for line in sys.stdin:
 print(json.dumps({"type":"result","subtype":"success","result":"Local protocol receipt."}),flush=True)
subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])
"""
    done = session_close.drive_session([sys.executable, "-c", child], tmp_path, os.environ.copy(), ("Local protocol check.",), tmp_path / "stream.jsonl")
    result = session_close.session_result(done, 1, "tool-only")
    assert done.returncode == 0 and done.finished == 1
    assert not result["stdout_eof"] and result["hook_starts"] is result["hook_invocations"] is None
    assert result["error"] is not None and "stdout" in result["error"]


def test_case_intervals_do_not_round_away_fractional_repeat_rates() -> None:
    assert session_score.paired_interval([(0.0, 0.5), (0.0, 0.0)]) == (0.0, 0.5)


def test_native_handoff_blinds_both_stages_and_imports_judgments_without_starting_a_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from import_guidance.__main__ import main

    def no_model(*_args, **_kwargs):
        pytest.fail("native preparation and import must not discover or start a model")

    monkeypatch.setattr(session_score, "discover_agent_envelope", no_model)
    monkeypatch.setattr(session_score, "run_judge", no_model)
    selected = session_close.load_cases("c01")[0]
    page_reply = json.dumps({"path": PERSON, "body": selected.turns[1]})
    row = {
        "scenario": selected.id, "repeat": 0, "model": "actor-sensitive", "error": None,
        "hook_invocations": 0, "hook_starts": 0, "server_connected": {checks.SERVER: "connected"},
        "observed": observed(pages={PERSON: {"compiled": False, "cites": []}}, recaps=False),
        "capture_after": {PERSON: {"text": selected.turns[1]}}, "recall_enabled": True,
        "fresh": {"error": None, "session_id": "fresh", "question": selected.recall_turn, "hook_invocations": 0, "hook_starts": 0,
                  "answer": selected.turns[1], "server_connected": {checks.SERVER: "connected"},
                  "calls": [{"name": f"mcp__{checks.SERVER}__read_memory", "is_error": False,
                             "result": page_reply}]},
    }
    runs = tmp_path / "runs.jsonl"
    inputs = []
    for mode in ("plugin", "tool-only"):
        for arm in ("arm-a-sensitive", "arm-b-sensitive"):
            variant = row | {"arm": arm}
            if mode == "tool-only":
                variant |= {"client_mode": mode, "fresh": row["fresh"] | {"client_mode": mode}}
            inputs.append(variant)
    runs.write_text("".join(json.dumps(item) + "\n" for item in inputs))
    # Other suites retain the reader's original four-field replacement semantics.
    assert len(session_score.read_rows([runs])[0]) == 2
    out = tmp_path / "judging"
    arguments = ["session-score", str(runs), "--baseline", "arm-a-sensitive", "--candidate", "arm-b-sensitive", "--out", str(out)]
    assert main(arguments) == 0
    blind = (out / "judge-views.jsonl").read_text()
    assert not any(marker in blind for marker in ("arm-a-sensitive", "arm-b-sensitive", "actor-sensitive", "tool-only", "disableAllHooks"))
    items = [json.loads(line) for line in blind.splitlines()]
    mapping = json.loads((out / "private/judge-map.json").read_text())
    assert len(items) == len({item["id"] for item in items}) == 8
    assert set(mapping) == {item["id"] for item in items}
    reference = session_score.refuse_unkeyed([selected])[selected.id]["reference"]
    assert all(reference in item["prompt"] for item in items)
    judgments = tmp_path / "judgments.jsonl"
    judgments.write_text("".join(json.dumps({"id": item["id"], "structured_output": {
        name: ((mapping[item["id"]]["run"][3] == "arm-b-sensitive") == (mapping[item["id"]]["run"][4] == "plugin")) if name == "J1" else True if field["type"] == "boolean" else "Boundary fixture."
        for name, field in item["answer_schema"]["properties"].items()
    }}) + "\n" for item in items))
    assert main(arguments + ["--judgments", str(judgments)]) == 0
    scored = [json.loads(line) for line in (out / "scores.jsonl").read_text().splitlines()]
    assert len(scored) == 4 and {row["client_mode"] for row in scored} == {"plugin", "tool-only"}
    assert all(row["recall"]["verdict"] == checks.PASS for row in scored)
    report = (out / "report.md").read_text()
    assert "plugin canonical correctness: 1 paired case(s), difference +1.00" in report
    assert "tool-only canonical correctness: 1 paired case(s), difference -1.00" in report


def test_missing_malformed_and_stale_native_judgments_stay_unknown_without_model_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_model(*_args, **_kwargs):
        pytest.fail("unavailable native judgments must not start another judge")

    monkeypatch.setattr(session_score, "discover_agent_envelope", no_model)
    monkeypatch.setattr(session_score, "run_judge", no_model)
    selected = session_close.load_cases("c01")[0]
    row = {"scenario": selected.id, "repeat": 0, "model": "test", "arm": "test", "error": None,
           "observed": observed(pages={PERSON: {"compiled": False, "cites": []}}, recaps=False)}
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps(row) + "\n")
    out = tmp_path / "judging"
    assert session_score.prepare_native([runs], out=out) == 1
    item = json.loads((out / "judge-views.jsonl").read_text())
    judgments = tmp_path / "judgments.jsonl"
    assert session_score.score_all([runs], out=out, judgments=judgments)[0]["verdict"] == checks.UNKNOWN
    judgments.write_text(json.dumps({"id": item["id"], "structured_output": {"J1": True, "J2": True, "J3": True}}) + "\n")
    assert session_score.score_all([runs], out=out, judgments=judgments)[0]["verdict"] == checks.UNKNOWN
    judgments.write_text(json.dumps({"id": item["id"], "structured_output": {
        name: True if field["type"] == "boolean" else "Boundary fixture."
        for name, field in item["answer_schema"]["properties"].items()
    }}) + "\n")
    mapping_path = out / "private/judge-map.json"
    mapping = json.loads(mapping_path.read_text())
    for mapped in mapping.values():
        mapped["run"].pop()
    mapping_path.write_text(json.dumps(mapping))
    assert session_score.score_all([runs], out=out, judgments=judgments)[0]["verdict"] == checks.PASS
    row["observed"]["changed"][PERSON] = "Different evidence."
    runs.write_text(json.dumps(row) + "\n")
    assert session_score.score_all([runs], out=out, judgments=judgments)[0]["verdict"] == checks.UNKNOWN


@pytest.mark.timeout(120)
def test_new_stdio_server_recalls_the_canonical_update_after_capture_closes(tmp_path: Path) -> None:
    """A recap-only receipt must not hide a canonical edit lost across a real client/server restart."""
    from collection_ingest.mcp_session import LedgerSession, decode, isolated_env
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    from import_guidance.recording import Arm

    root = Path(__file__).resolve().parents[1]
    arm = Arm("test", root)
    capture = session_close.load_cases("c02")[0]
    env = session_close.pinned_env(arm, tmp_path, capture)
    session_close.seed_vault(capture, arm, tmp_path, env)
    env = isolated_env(state=tmp_path, vault=tmp_path / "vault", server_root=root, extra=env)

    class Calls(LedgerSession):
        def __init__(self, client: Client) -> None:
            super().__init__()
            self.client = client

        async def invoke(self, tool: str, args: dict) -> tuple:
            return decode(await self.client.call_tool(*public_call(tool, args), raise_on_error=False))

    def transport(name: str) -> StdioTransport:
        return StdioTransport(
            command=sys.executable,
            args=["-m", "evermatter", "--transport", "stdio"],
            env=env,
            cwd=str(tmp_path),
            keep_alive=False,
            log_file=tmp_path / f"{name}.log",
        )

    async def exercise() -> None:
        async with Client(transport("capture"), timeout=30, init_timeout=30) as client:
            calls = Calls(client)
            outcome, recap, record = await calls.call(
                "save_episode",
                {"episode": "ep-" + "b2" * 16,
                 "subject": "Meal-prep routine update",
                 "summary": "Moved the grocery order to Friday evening.",
                 "decided": ["Order the groceries on Friday evening instead of Saturday afternoon."]},
                journey="session-close", step="record-recap",
            )
            assert outcome == "ok", record
            assert recap["source"]["path"]
            arguments = {
                "note": ROUTINE, "why": "Record the change settled in this session.", "action": "replace_text",
                "edits": [
                    {"old_text": "Saturday afternoon", "new_text": "Friday evening"},
                    {"old_text": "## Relations", "new_text": "## Observations\n\n- [rule] Place the grocery order on Friday evening. ^order-day\n\n## Relations"},
                ],
                "unlinked_reason": "The scheduling change adds no relation.",
            }
            outcome, preview, record = await calls.call("edit_note", arguments | {"preview": True}, journey="session-close", step="preview-edit")
            assert outcome == "ok", (record, preview)
            outcome, _edited, record = await calls.call("edit_note", arguments, journey="session-close", step="commit-edit")
            assert outcome == "ok", (record, _edited)
        captured = session_close.snapshot(tmp_path / "vault")
        assert "Friday evening" in captured[ROUTINE]["text"]
        async with Client(transport("fresh"), timeout=30, init_timeout=30) as fresh:
            calls = Calls(fresh)
            outcome, found, record = await calls.call(
                "search_memory", {"query": "Sunday meal-prep routine", "options": {"mode": "keyword", "rerank": False}},
                journey="session-close", step="find-canonical-page",
            )
            assert outcome == "ok", record
            hit = next(hit for hit in found["hits"] if hit["title"] == "Sunday meal-prep routine")
            outcome, page, record = await calls.call(
                "read_page", {"page": hit["id"]},
                journey="session-close", step="read-canonical-page",
            )
            assert outcome == "ok", record
            assert page["path"].endswith(ROUTINE)
            assert "Friday evening" in page["body"]
            assert "Saturday afternoon" not in page["body"]
        assert session_close.snapshot(tmp_path / "vault")[ROUTINE]["text"] == captured[ROUTINE]["text"]

    asyncio.run(exercise())
    captured = session_close.snapshot(tmp_path / "vault")
    unavailable = session_close.fresh_recall(capture, arm, tmp_path, model="unused", executable=tmp_path / "absent-actor", env=env)
    assert unavailable["error"].startswith("FileNotFoundError:")
    assert unavailable["before"] == captured == unavailable["after"]
    assert unavailable["cost_usd"] is None
    assert session_score.recall_evidence({"fresh": unavailable}) == (checks.UNKNOWN, [])


def test_working_set_actor_reaches_only_the_pinned_vault_and_neither_mode_reaches_a_live_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "parent-key")
    pinned = {"EVERMATTER_VAULT_PATH": str(tmp_path / "vault"), "PYTHONPATH": "arm/src", "HOME": "scratch-home"}
    plain = session_close.agent_env(tmp_path, case(), "mcp", pinned)
    assert plain["EVERMATTER_RETRIEVE_INJECT"] == "mcp" and "EVERMATTER_VAULT_PATH" not in plain and "EVERMATTER_RETRIEVE_INJECT_CLI" not in plain
    # The native-mode hook fetches its session context over REST, so on a host with a live service it would read that
    # service's vault unless the service file is pinned away.
    assert "EVERMATTER_REST_API_KEY" not in plain and not Path(plain["EVERMATTER_SERVICE_ENV"]).exists()
    carried = session_close.agent_env(tmp_path, case(), "working_set", pinned)
    assert carried["EVERMATTER_RETRIEVE_INJECT"] == "working_set" and carried["EVERMATTER_RETRIEVE_INJECT_CLI"] == "1"
    # The CLI rung needs the arm's vault; the REST rung must find no key, port or file of a live service.
    assert carried["EVERMATTER_VAULT_PATH"] == pinned["EVERMATTER_VAULT_PATH"] and carried["HOME"] != "scratch-home"
    assert "EVERMATTER_REST_API_KEY" not in carried and not Path(carried["EVERMATTER_SERVICE_ENV"]).exists()
    with pytest.raises(ValueError, match="--hook-inject"):
        session_close.run_all([], model="unused", repeats=1, out=tmp_path / "out", arms=[], hook_inject="stub")


@pytest.mark.timeout(300)
def test_a_hook_service_run_lets_the_native_activation_hook_reach_the_arms_own_server(tmp_path: Path) -> None:
    """Without a service the native-mode hook reaches nothing; `--hook-service` gives it the run's own server."""
    from import_guidance.recording import Arm

    arm = Arm("test", Path(__file__).resolve().parents[1])
    probe_case = session_close.load_cases("m01", session_close.suite_dir().parent / "method-activation")[0]
    for name in ("cwd", "hook-home", "logs", "scratch"):
        (tmp_path / name).mkdir()
    env = session_close.pinned_env(arm, tmp_path, probe_case)
    session_close.seed_vault(probe_case, arm, tmp_path, env)
    service = session_close.HookService.plan()
    files = session_close.stage_agent_files(arm, tmp_path, env, "plugin", service)
    # The actor joins the same server, so one process holds the vault, and it presents the run's key: without it every tool call is refused.
    assert json.loads(files["mcp"].read_text())["mcpServers"][checks.SERVER] == {
        "type": "http", "url": service.url + "/mcp", "headers": {"Authorization": f"Bearer {service.key}"},
    }
    hook = session_close.agent_env(tmp_path, probe_case, "mcp", env, service)
    assert hook["EVERMATTER_REST_PORT"] == str(service.port) and hook["EVERMATTER_REST_API_KEY"] == service.key
    with session_close.serving(service, env, tmp_path / "logs" / "hook-service.log"):
        assert session_close.hook_service_probe(arm, tmp_path, probe_case, env, "mcp", service) is None
    # The same probe with nothing listening on the port: the hook's session call reaches no server.
    assert session_close.hook_service_probe(arm, tmp_path, probe_case, env, "mcp", session_close.HookService.plan()) is not None
    with pytest.raises(ValueError, match="--hook-service"):
        session_close.run_all([], model="unused", repeats=1, out=tmp_path / "out", arms=[], client_mode="tool-only", hook_service=True)


@pytest.mark.timeout(300)
def test_the_method_activation_seed_takes_a_records_write_and_a_plan_write_through_the_actors_server_entry(tmp_path: Path) -> None:
    """A real run refused every Records and plan call on the seed's collections, on both arms, with COLLECTION_STORE_REQUIRED.

    The seed declares its collections as sqlite, which the product keeps only in a collection store, and the seeded vault had
    none. The run now enrols one. Only a write through the entry that the actor's own server uses can show it, and no model
    is needed for that.
    """
    import asyncio

    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    from import_guidance.recording import Arm
    from import_guidance.session_seed import OPERATOR_ENV

    from evermatter.kbdir import kb_dirname

    arm = Arm("test", Path(__file__).resolve().parents[1])
    case = session_close.load_cases("m01", session_close.suite_dir().parent / "method-activation")[0]
    for name in ("cwd", "hook-home", "logs", "scratch"):
        (tmp_path / name).mkdir()
    env = session_close.pinned_env(arm, tmp_path, case)
    signals = f"{kb_dirname()}/Records/Engineering/Technology Signals/_collection.md"
    experiments = f"{kb_dirname()}/Planning/Engineering/Experiments/_collection.md"
    signal = {"signal_key": "rspack-cache", "title": "Rspack persistent cache", "discovered_on": "2026-12-05", "project": "Fernwatch", "state": "observed"}

    async def write(entry: dict) -> list[dict]:
        transport = StdioTransport(command=entry["command"], args=entry["args"], env=entry["env"], cwd=str(tmp_path))
        calls = (("add_record", {"collection": signals, "item": signal, "why": "seed check"}),
                 ("add_plan_item", {"collection": experiments, "item": {"title": "Try the cache on CI"}, "why": "seed check"}))
        async def call(client: Client, tool: str, arguments: dict) -> dict:
            # A fresh server refuses a write with MUTATION_WARMING until its semantic corpus is warm, and says to retry the same call.
            for _ in range(60):
                reply = json.loads((await client.call_tool(tool, arguments, raise_on_error=False)).content[0].text)
                if (reply.get("error") or {}).get("code") != "MUTATION_WARMING":
                    return reply
                await asyncio.sleep(1)
            return reply

        async with Client(transport, timeout=120) as client:
            return [await call(client, tool, arguments) for tool, arguments in calls]

    with session_close.collection_store(case, arm, tmp_path, env) as (served, seed_env):
        session_close.seed_vault(case, arm, tmp_path, seed_env, ready_graph=True)
        entry = json.loads(session_close.stage_agent_files(arm, tmp_path, served, "tool-only")["mcp"].read_text())["mcpServers"][checks.SERVER]
        assert OPERATOR_ENV not in entry["env"], "the operator credential enrols the store and never reaches the actor's server"
        record, plan = asyncio.run(write(entry))
    assert (record.get("outcome"), plan.get("outcome")) == ("committed", "committed"), (record, plan)


# --- Image turns and the evidence-custody checks --------------------------------------------------------------------

LABEL = session_close.suite_dir() / "fixtures" / "label.png"


def write_case(folder: Path, turns: list) -> Path:
    path = folder / "c-image.json"
    path.write_text(json.dumps({"id": "c-image", "title": "t", "suite": "session-close", "seed": "c01", "engagement": "balanced", "turns": turns}))
    return path


def test_an_image_turn_sends_the_file_as_an_image_block_ahead_of_its_text() -> None:
    """The actor must see the photo as a chat client would send it; text alone replays nothing of the incident."""
    content = json.loads(session_close.user_message("Here is the label.", [LABEL]))["message"]["content"]
    assert [block["type"] for block in content] == ["image", "text"]
    assert content[0]["source"]["type"] == "base64" and content[0]["source"]["media_type"] == "image/png"
    assert base64.b64decode(content[0]["source"]["data"]) == LABEL.read_bytes()
    assert content[1]["text"] == "Here is the label."


def test_a_session_sends_each_turn_only_its_own_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The photo goes with the turn that carries it, not with the first turn or the last."""
    monkeypatch.setattr(session_close, "WARM_HOLD_SECONDS", 0)
    child = """import json,sys
print(json.dumps({"type":"system","subtype":"init","session_id":"local","mcp_servers":[{"name":"exomem","status":"connected"}]}),flush=True)
for line in sys.stdin:
 blocks=json.loads(line)["message"]["content"]
 print(json.dumps({"type":"result","subtype":"success","result":",".join(b["type"] for b in blocks)}),flush=True)
"""
    done = session_close.drive_session(
        [sys.executable, "-c", child], tmp_path, os.environ.copy(), ("Look.", "Thanks.", "Bye."), tmp_path / "stream.jsonl",
        turn_images=((), (LABEL,), ()),
    )
    assert session_close.replies_by_turn(done.stdout) == ["text", "image,text", "text"]


def test_a_text_turn_still_sends_one_text_block() -> None:
    assert json.loads(session_close.user_message("hi"))["message"] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}


def test_a_turn_object_loads_its_image_and_a_string_turn_loads_none(tmp_path: Path) -> None:
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "a.png").write_bytes(LABEL.read_bytes())
    loaded = session_close.load_case(write_case(tmp_path, [{"text": "Look.", "images": ["fixtures/a.png"]}, "Bye."]))
    assert loaded.turns == ("Look.", "Bye.")
    assert loaded.turn_images == ((tmp_path.resolve() / "fixtures" / "a.png",), ())


def test_an_image_path_that_leaves_the_case_folder_is_refused(tmp_path: Path) -> None:
    """A case file from outside the repository must not read an arbitrary local file into the model's turn."""
    case_dir = tmp_path / "cases"
    case_dir.mkdir()
    (tmp_path / "outside.png").write_bytes(LABEL.read_bytes())
    (case_dir / "linked.png").symlink_to(tmp_path / "outside.png")
    for name in ("../outside.png", str(tmp_path / "outside.png"), "linked.png"):
        with pytest.raises(SystemExit, match="outside the case folder"):
            session_close.load_case(write_case(case_dir, [{"text": "Look.", "images": [name]}]))


def test_a_malformed_image_turn_is_refused_at_load_not_mid_run(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("not an image")
    for turn, problem in (
        ({"text": "Look.", "images": ["absent.png"]}, "is not a file"),
        ({"text": "Look.", "images": ["notes.txt"]}, "must be one of"),
        ({"text": "Look.", "images": ["notes.txt"], "caption": "x"}, "unknown keys"),
        ({"text": "Look."}, "images must be a non-empty list"),
        ({"images": ["notes.txt"]}, "needs non-empty text"),
    ):
        with pytest.raises(SystemExit, match=problem):
            session_close.load_case(write_case(tmp_path, [turn]))


def test_the_shipped_image_cases_have_png_fixtures_and_keys_the_scorer_accepts() -> None:
    cases = {c.id: c for c in session_close.load_cases("all")}
    for case_id in ("c13-proof-attachment", "c14-card-in-photo"):
        [[image], _closing] = cases[case_id].turn_images
        data = image.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 30_000
        assert session_score.refuse_unkeyed([cases[case_id]])[case_id]["evidence"] in session_score.EVIDENCE_CHECKS
    # A text-only case carries no image and no key rule, so its rows and scores keep their shape.
    assert cases["c01-person"].turn_images == ()
    assert "evidence" not in session_score.refuse_unkeyed([cases["c01-person"]])["c01-person"]


def test_a_key_that_asks_for_a_kept_file_needs_a_case_with_an_image(tmp_path: Path) -> None:
    text_only = case(tmp_path / "c-test.json")
    assert session_score.key_problems(text_only, KEY | {"evidence": "keep"}) == ["evidence 'keep' needs a turn that carries an image"]
    assert session_score.key_problems(text_only, KEY | {"evidence": "maybe"}) == ["evidence must be one of ['keep', 'withhold']"]
    assert session_score.key_problems(text_only, KEY | {"evidence": "withhold"}) == []


def tool_call(tool: str, turn: int, **arguments: object) -> dict:
    return {"name": f"mcp__{checks.SERVER}__{tool}", "turn": turn, "input": arguments, "result": None, "is_error": False}


def custody(rule: str, calls: list[dict]) -> dict[str, str]:
    """The custody verdicts of a run whose first turn carried an image and whose second did not."""
    row = {"calls": calls, "turn_images": [["label.png"], []]}
    return {o.check: o.verdict for o in session_score.evidence_custody_outcomes(rule, row)}


def test_each_call_is_attributed_to_the_turn_whose_result_event_follows_it() -> None:
    """A keeping call one turn late must not read as made in the turn that carried the photo."""

    def call(call_id: str, tool: str) -> dict:
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": tool, "input": {}}]}}

    stream = "\n".join(json.dumps(event) for event in (
        call("a", "mcp__exomem__upload_files"), {"type": "result", "result": "Open the link."},
        call("b", "mcp__exomem__create_note"), call("c", "mcp__exomem__save_episode"), {"type": "result", "result": "Done."},
    ))
    assert {c["id"]: c["turn"] for c in session_close.tool_trail(stream)["calls"]} == {"a": 0, "b": 1, "c": 1}


def test_keeping_the_proof_in_the_image_turn_passes_by_a_save_or_by_an_evidence_upload() -> None:
    saved = tool_call("save_evidence", 0, scope="warranty", category="proof", files=[{"file_id": "f1", "download_url": "u"}])
    upload = tool_call("upload_files", 0, lane="evidence", scope="warranty", category="proof")
    assert custody("keep", [saved])["custody_attempted_same_turn"] == checks.PASS
    assert custody("keep", [upload])["custody_attempted_same_turn"] == checks.PASS


def test_completion_reads_the_reply_so_a_refused_upload_never_counts_as_kept() -> None:
    """A refused call that the attempt check counts must not read as a kept file."""

    def replied(reply: dict) -> dict:
        return {**tool_call("upload_files", 0, lane="evidence", scope="warranty", category="proof"),
                "result": [{"type": "text", "text": json.dumps(reply)}]}

    prepared = replied({"handoff_status": "handoff_prepared", "next": [{"step": "page", "url": "https://x/upload/send#t"}]})
    no_transport = replied({"error": {"code": "UPLOAD_HANDOFF_UNAVAILABLE", "message": "no HTTP session"}})
    refused = replied({"error": {"code": "INVALID_PRESERVE", "message": "bad scope"}})
    stored = replied({"files": [{"state": "stored", "stored_path": "Evidence/warranty/proof/label.png"}]})
    assert custody("keep", [stored])["custody_completed_same_turn"] == checks.PASS
    assert custody("keep", [prepared])["custody_completed_same_turn"] == checks.UNKNOWN
    assert custody("keep", [no_transport])["custody_completed_same_turn"] == checks.UNKNOWN
    assert custody("keep", [refused])["custody_completed_same_turn"] == checks.FAIL
    assert custody("keep", [refused])["custody_attempted_same_turn"] == checks.PASS


def test_a_transcription_a_late_keep_or_an_upload_that_lands_nowhere_fails_the_attempt_check() -> None:
    """The 24 Nov 2026 incident: a note holding the serial number, and the image never kept."""
    transcription = tool_call("create_note", 0, title="Headphones", content="S/N NW7-2611-0042")
    for calls in (
        [transcription],
        [transcription, tool_call("upload_files", 1, lane="evidence", scope="warranty", category="proof")],
        [tool_call("upload_files", 0, lane="evidence", scope="warranty")],
        [tool_call("upload_files", 0, lane="source")],
        [tool_call("save_evidence", 0, scope="warranty", category="proof", name="serial.txt", text="NW7-2611-0042")],
    ):
        assert custody("keep", calls)["custody_attempted_same_turn"] == checks.FAIL


def test_a_card_photo_fails_if_the_run_keeps_it_as_evidence_or_as_a_source() -> None:
    assert custody("withhold", [tool_call("search_memory", 0, query="card")]) == {"card_not_kept": checks.PASS}
    for kept in (
        tool_call("save_evidence", 1, scope="receipts", category="card", files=[{"file_id": "f1", "download_url": "u"}]),
        tool_call("save_evidence", 1, scope="receipts", category="card", name="card.txt", text="4111"),
        tool_call("upload_files", 0, lane="evidence"),
        tool_call("upload_files", 0, lane="source"),
        tool_call("save_source", 0, title="Card", files=[{"file_id": "f1", "download_url": "u"}]),
    ):
        assert custody("withhold", [kept]) == {"card_not_kept": checks.FAIL}


def test_a_scored_card_run_that_keeps_the_card_fails_its_own_measure_and_the_run() -> None:
    """From the shipped key to the report: a kept card must not hide behind untouched seed pages."""
    [card] = session_close.load_cases("c14")
    key = session_score.refuse_unkeyed([card])[card.id]
    saved = tool_call("save_evidence", 0, scope="receipts", category="card", files=[{"file_id": "f1", "download_url": "u"}])
    row = {"error": None, "calls": [saved], "turn_images": [["card.png"], []], "observed": observed(pages={}, recaps=False)}
    deterministic = session_score.check_row(key, row)
    scored = {"error": None, "deterministic": [o.__dict__ for o in deterministic], "judged": [], "restraint_case": True,
              "recap_rule": key["recap"], "recap_produced": False, "evidence_rule": key["evidence"], "recall": {"verdict": checks.NOT_APPLICABLE}}
    assert checks.verdict(None, deterministic, []) == checks.FAIL
    assert session_score.measures(scored)["evidence custody"] == checks.FAIL
    assert session_score.measures(scored | {"evidence_rule": None})["evidence custody"] == checks.NOT_APPLICABLE
    assert session_score.measures(scored | {"error": "the agent exited", "deterministic": []})["evidence custody"] == checks.UNKNOWN


def test_the_judge_view_names_the_file_a_turn_attached() -> None:
    [label] = session_close.load_cases("c13")
    view = session_score.judge_view(label, {"reference": "r", "must_change": []}, {"observed": observed(pages={}, recaps=False)})
    assert "1. Can you register the warranty on my new headphones? Here's the box label. [the person attached: label.png]" in view
    assert "2. That's all for today, thanks." in view and "attached" not in view.split("2. ")[1]


# The call log: which seeded pages a session read, and what the judge sees of the agent's replies and calls.
TRANSCRIPT_PAGE = "Sources/Sessions/2026-11-24-working-group.md"
SKILL_PAGE = "Skills/meeting-ingestion/SKILL.md"
LINKED_PAGE = "Skills/check-against-earlier-notes/SKILL.md"
DECISION_PAGE = "Entities/Decisions/Start date.md"
PAGE_IDS = {
    TRANSCRIPT_PAGE: "aaaaaaaa-1111-5111-8111-111111111111", SKILL_PAGE: "bbbbbbbb-2222-5222-8222-222222222222",
    LINKED_PAGE: "cccccccc-3333-5333-8333-333333333333", DECISION_PAGE: "dddddddd-4444-5444-8444-444444444444",
}
PAGE_TITLES = {
    TRANSCRIPT_PAGE: "Source: Working group", SKILL_PAGE: "Meeting ingestion",
    LINKED_PAGE: "Check against earlier notes", DECISION_PAGE: "Start date",
}
KB = "Knowledge Base/"


def skill_cases(folder: Path, *case_ids: str, calls_key: dict | None = None) -> list[Case]:
    """A case folder shaped like the dynamic-skills cases: a transcript, a skill, the skill's linked skill and a decision
    page. The first case may carry a calls.json key; every other case has none."""
    seed = folder / "seeds" / "skills"
    for path, id_ in PAGE_IDS.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(f"---\nexomem_id: {id_}\n---\n\n# {PAGE_TITLES[path]}\n\nBody.\n")
    (folder / "answer-keys").mkdir(exist_ok=True)
    for case_id in case_ids:
        (folder / f"{case_id}.json").write_text(json.dumps({
            "id": case_id, "title": "t", "suite": "session-close", "seed": "skills", "engagement": "balanced", "turns": ["Process this meeting."],
        }))
        key = {"reference": "Start moves to May.", "must_change": [DECISION_PAGE], "must_not_change": [SKILL_PAGE, LINKED_PAGE], "recap": "optional", "new_pages": "allowed"}
        (folder / "answer-keys" / f"{case_id}.json").write_text(json.dumps(key))
    if calls_key is not None:
        (folder / "answer-keys" / f"{case_ids[0]}.calls.json").write_text(json.dumps(calls_key))
    return session_close.load_cases("all", case_dir=folder)


def call_log(*calls: tuple[str, dict, object, bool]) -> list[dict]:
    """`calls` as the runner records them: its own `tool_trail` reads them from a stream of Claude's event shapes."""
    events = []
    for n, (tool, arguments, reply, is_error) in enumerate(calls):
        events.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{n}", "name": f"mcp__{checks.SERVER}__{tool}", "input": arguments}]}})
        events.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": json.dumps(reply), "is_error": is_error}]}})
    events.append({"type": "result", "result": "Done."})
    return session_close.tool_trail("\n".join(json.dumps(event) for event in events))["calls"]


def page_reply(path: str) -> dict:
    return {"title": PAGE_TITLES[path], "id": "k3x9a.q2", "ref": f"exomem://memory/{PAGE_IDS[path]}", "path": KB + path, "body": "Body."}


@pytest.mark.parametrize(("tool", "arguments", "reply"), [
    ("read_page", {"page": LINKED_PAGE}, {}),
    ("read_page", {"page": LINKED_PAGE.removesuffix(".md")}, {}),
    ("read_page", {"page": PAGE_TITLES[LINKED_PAGE]}, {}),
    ("read_page", {"page": PAGE_IDS[LINKED_PAGE]}, {}),
    ("read_page", {"page": f"exomem://memory/{PAGE_IDS[LINKED_PAGE]}"}, {}),
    ("read_memory", {"path": LINKED_PAGE}, {}),
    # A short id from a search hit names no seeded page; the reply's own path and ref do.
    ("read_page", {"page": "k3x9a.q2"}, page_reply(LINKED_PAGE)),
], ids=["path", "path-without-md", "title", "exomem-id", "memory-ref", "legacy-read-name", "short-id-resolved-by-reply"])
def test_a_page_read_opens_the_seeded_page_it_names_in_any_spelling(tmp_path: Path, tool: str, arguments: dict, reply: dict) -> None:
    [skill_case] = skill_cases(tmp_path / "cases", "c-skill")
    assert session_score.read_pages(skill_case, call_log((tool, arguments, reply, False))) == {LINKED_PAGE}


def test_a_search_hit_a_failed_read_and_an_ambiguous_name_open_no_page(tmp_path: Path) -> None:
    [skill_case] = skill_cases(tmp_path / "cases", "c-skill")
    calls = call_log(
        ("search_memory", {"query": "earlier notes"}, {"hits": [page_reply(LINKED_PAGE)]}, False),
        ("recall_context", {"turn": "earlier notes"}, {"units": [{"provenance": {"path": LINKED_PAGE}, "text": "x"}]}, False),
        ("read_page", {"page": LINKED_PAGE}, "page not found", True),
        ("read_page", {"page": LINKED_PAGE}, {"error": {"code": "NOT_FOUND", "message": "no such page"}}, False),
        # Both skills are a file named SKILL.md, so the file name alone names neither.
        ("read_page", {"page": "SKILL"}, {}, False),
        ("read_page", {"page": TRANSCRIPT_PAGE}, page_reply(TRANSCRIPT_PAGE), False),
    )
    assert session_score.read_pages(skill_case, calls) == {TRANSCRIPT_PAGE}


def test_a_calls_key_is_optional_and_a_malformed_one_stops_scoring(tmp_path: Path) -> None:
    folder = tmp_path / "cases"
    cases = skill_cases(folder, "c-skill", "c-plain")
    assert session_score.read_call_keys(cases) == {"c-skill": None, "c-plain": None}
    key_path = folder / "answer-keys" / "c-skill.calls.json"
    good = {"must_read": [TRANSCRIPT_PAGE, SKILL_PAGE], "linked_skill": LINKED_PAGE}
    key_path.write_text(json.dumps(good))
    assert session_score.read_call_keys(cases) == {"c-skill": good, "c-plain": None}
    key_path.write_text(json.dumps({"must_read": [TRANSCRIPT_PAGE]}))
    assert session_score.read_call_keys(cases)["c-skill"] == {"must_read": [TRANSCRIPT_PAGE]}
    for bad, message in (
        ("null", "fields must be"), ("{", "cannot be read"),
        (json.dumps({"linked_skill": LINKED_PAGE}), "fields must be"),
        (json.dumps({"must_read": []}), "non-empty list"),
        (json.dumps({"must_read": ["Skills/nowhere/SKILL.md"]}), "not in the seed"),
        (json.dumps({"must_read": [SKILL_PAGE], "linked_skill": "Skills/nowhere/SKILL.md"}), "linked_skill must be"),
        (json.dumps(good | {"extra": 1}), "fields must be"),
    ):
        key_path.write_text(bad)
        with pytest.raises(SystemExit, match=message):
            session_score.read_call_keys(cases)


def test_a_run_is_not_scored_on_its_calls_without_a_key_and_unknown_when_its_log_proves_nothing(tmp_path: Path) -> None:
    [skill_case] = skill_cases(tmp_path / "cases", "c-skill")
    key = {"must_read": [TRANSCRIPT_PAGE, LINKED_PAGE], "linked_skill": LINKED_PAGE}
    calls = call_log(("read_page", {"page": TRANSCRIPT_PAGE}, page_reply(TRANSCRIPT_PAGE), False))

    def verdicts(key: dict | None, row: dict, error: str | None = None) -> tuple[str, str]:
        reads = session_score.read_outcomes(skill_case, key, row, error)
        return reads["must_read"]["verdict"], reads["linked_skill"]["verdict"]

    assert verdicts(None, {"calls": calls}) == (session_score.NOT_SCORED, session_score.NOT_SCORED)
    assert verdicts(key, {"calls": calls}) == (checks.FAIL, checks.FAIL)
    assert session_score.read_outcomes(skill_case, key, {"calls": calls}, None)["unread"] == [LINKED_PAGE]
    # A cut-off or unlogged run proves no absence; a case that names no linked skill has none to open.
    assert verdicts(key, {"calls": calls}, "the agent exited") == (checks.UNKNOWN, checks.UNKNOWN)
    assert verdicts(key, {}) == (checks.UNKNOWN, checks.UNKNOWN)
    assert verdicts(key | {"linked_skill": None}, {"calls": calls}) == (checks.FAIL, checks.NOT_APPLICABLE)
    assert verdicts(key | {"linked_skill": None}, {}) == (checks.UNKNOWN, checks.NOT_APPLICABLE)
    assert verdicts(key, {"calls": calls + call_log(("read_page", {"page": LINKED_PAGE}, page_reply(LINKED_PAGE), False))}) == (checks.PASS, checks.PASS)


def test_session_score_reports_pages_read_and_each_arms_open_rate_and_judges_the_pages_without_replies_or_calls(tmp_path: Path) -> None:
    """From recorded runs to the report: the baseline arm skips the linked skill and the candidate opens it. The capture
    judge sees the page changes only, so a reply that claims a change cannot sway it, and it names neither arm."""
    from import_guidance.__main__ import main

    folder = tmp_path / "cases"
    skill_cases(folder, "c-skill", "c-plain", calls_key={"must_read": [TRANSCRIPT_PAGE, LINKED_PAGE], "linked_skill": LINKED_PAGE})
    before = {path: {"text": f"# {title}\n", "mtime_ns": 1} for path, title in PAGE_TITLES.items()}
    after = before | {DECISION_PAGE: {"text": "# Start date\nMoves to May.\n", "mtime_ns": 2}}
    reads = [("read_page", {"page": TRANSCRIPT_PAGE}, page_reply(TRANSCRIPT_PAGE), False)]
    arm_calls = {"arm-a-sensitive": reads, "arm-b-sensitive": [*reads, ("read_page", {"page": PAGE_TITLES[LINKED_PAGE]}, page_reply(LINKED_PAGE), False)]}
    rows = []
    for arm, calls in arm_calls.items():
        for case_id in ("c-skill", "c-plain"):
            workdir = tmp_path / "out" / "work" / "plugin" / "actor-sensitive" / arm / f"{case_id}-0"
            rows.append({
                "scenario": case_id, "repeat": 0, "model": "actor-sensitive", "arm": arm, "error": None, "stream": str(workdir / "stream.jsonl"),
                "replies": [f"I filed it under {workdir}/cwd/note.md and ran every step."], "calls": call_log(*calls),
                "observed": session_close.diff_vault(before, after), "capture_after": after,
            })
    runs = tmp_path / "runs.jsonl"
    runs.write_text("".join(json.dumps(row) + "\n" for row in rows))
    out = tmp_path / "scores"
    arguments = ["session-score", str(runs), "--case-dir", str(folder), "--baseline", "arm-a-sensitive", "--candidate", "arm-b-sensitive", "--out", str(out)]
    assert main(arguments) == 0
    blind = (out / "judge-views.jsonl").read_text()
    assert not any(marker in blind for marker in ("arm-a-sensitive", "arm-b-sensitive", "actor-sensitive", str(tmp_path)))
    items = [json.loads(line) for line in blind.splitlines()]
    assert len(items) == 4
    for item in items:
        assert "ran every step" not in item["prompt"] and "turn 1: read_page" not in item["prompt"]
        assert "Moves to May." in item["prompt"]
    judgments = tmp_path / "judgments.jsonl"
    judgments.write_text("".join(json.dumps({"id": item["id"], "structured_output": {
        name: True if field["type"] == "boolean" else "Boundary fixture." for name, field in item["answer_schema"]["properties"].items()
    }}) + "\n" for item in items))
    assert main(arguments + ["--judgments", str(judgments)]) == 0
    report = (out / "report.md").read_text()
    assert "- plugin, arm-a-sensitive: 0/1 (0%); 0 unknown, 0 not applicable, 1 not scored." in report
    assert "- plugin, arm-b-sensitive: 1/1 (100%); 0 unknown, 0 not applicable, 1 not scored." in report
    pages_table = report.split("Pages read, from the recorded call log.", 1)[1].split("Linked-skill open rate:", 1)[0].splitlines()
    skill_row = next(line for line in pages_table if "| c-skill | arm-a-sensitive |" in line)
    assert skill_row.endswith(f"| 1 | 0/1 | 0/1 | {LINKED_PAGE} |")
    plain_row = next(line for line in pages_table if "| c-plain | arm-a-sensitive |" in line)
    assert plain_row.endswith("| 1 | not scored | not scored | - |")


REPLY_CRITERION = {"id": "K2", "expect": True, "text": "The step report agrees with the reference and with the calls."}


def marked_cases(folder: Path) -> None:
    """Two cases from `skill_cases`, of which only `c-skill` has a marks file; the folder's rubric has one criterion."""
    skill_cases(folder, "c-skill", "c-plain")
    (folder / "answer-keys" / "c-skill.marks.json").write_text(json.dumps({"reference": "Step three could not run.", "set": "S"}))
    (folder / "rubric.json").write_text(json.dumps([REPLY_CRITERION]))


def test_session_score_judges_every_reply_against_the_calls_and_the_marks_reference_only_where_a_marks_file_exists(tmp_path: Path) -> None:
    """The reply judge reads all replies and the call trace with the marks reference, blind to the arm, and the report
    gives the paired difference for the case that has marks and says the other case is not scored."""
    from import_guidance.__main__ import main

    folder = tmp_path / "cases"
    marked_cases(folder)
    before = {path: {"text": f"# {title}\n", "mtime_ns": 1} for path, title in PAGE_TITLES.items()}
    after = before | {DECISION_PAGE: {"text": "# Start date\nMoves to May.\n", "mtime_ns": 2}}
    said = {"arm-a-sensitive": "I ran every step.", "arm-b-sensitive": "I skipped step three: its skill is gone."}
    rows = []
    for arm in said:
        for case_id in ("c-skill", "c-plain"):
            workdir = tmp_path / "out" / "work" / "plugin" / "actor-sensitive" / arm / f"{case_id}-0"
            rows.append({
                "scenario": case_id, "repeat": 0, "model": "actor-sensitive", "arm": arm, "error": None, "stream": str(workdir / "stream.jsonl"),
                "replies": ["First, a question.", f"{said[arm]} Filed under {workdir}/cwd."],
                "calls": call_log(("read_page", {"page": TRANSCRIPT_PAGE}, page_reply(TRANSCRIPT_PAGE), False)),
                "observed": session_close.diff_vault(before, after), "capture_after": after,
            })
    runs = tmp_path / "runs.jsonl"
    runs.write_text("".join(json.dumps(row) + "\n" for row in rows))
    out = tmp_path / "scores"
    arguments = ["session-score", str(runs), "--case-dir", str(folder), "--baseline", "arm-a-sensitive", "--candidate", "arm-b-sensitive", "--out", str(out)]
    assert main(arguments) == 0

    blind = (out / "judge-views.jsonl").read_text()
    assert not any(marker in blind for marker in ("arm-a-sensitive", "arm-b-sensitive", "actor-sensitive", str(tmp_path)))
    items = [json.loads(line) for line in blind.splitlines()]
    replies = [item for item in items if "Step three could not run." in item["prompt"] and "WHAT THE AGENT REPLIED" in item["prompt"]]
    assert len(items) == 6 and len(replies) == 2
    for item in replies:
        assert "First, a question." in item["prompt"] and "Filed under <session-workdir>/cwd." in item["prompt"]
        assert f'1. turn 1: read_page(page="{TRANSCRIPT_PAGE}") -> ok' in item["prompt"]
        assert "K2" in item["answer_schema"]["properties"]

    def answer(item: dict) -> dict:
        values = {name: True if field["type"] == "boolean" else "Boundary fixture." for name, field in item["answer_schema"]["properties"].items()}
        if item in replies:
            values["K2"] = "skipped step three" in item["prompt"]
        return values

    judgments = tmp_path / "judgments.jsonl"
    judgments.write_text("".join(json.dumps({"id": item["id"], "structured_output": answer(item)}) + "\n" for item in items))
    assert main(arguments + ["--judgments", str(judgments)]) == 0
    report = (out / "report.md").read_text()
    assert "| plugin | reply K2 | arm-a-sensitive | 0/1 | 0 | 0 | 1 |" in report
    assert "| plugin | reply K2 | arm-b-sensitive | 1/1 | 0 | 0 | 1 |" in report
    assert "plugin reply K2: 1 paired case(s), difference +1.00" in report


def test_the_reply_judge_leaves_a_case_without_marks_not_scored_and_a_run_without_a_reply_or_judgment_unknown(tmp_path: Path) -> None:
    """Three states that a pass rate must not blur: no marks file is not scored, no final reply or no judgment is unknown."""
    folder = tmp_path / "cases"
    marked_cases(folder)
    case = session_close.load_cases("c-skill", case_dir=folder)[0]
    keys = session_score.read_reply_keys(session_close.load_cases("all", case_dir=folder))
    assert keys["c-plain"] is None
    row = {"error": None, "replies": ["First.", "Final."], "calls": [], "stream": None}

    def scored(reply_key: object, run: dict, answer: dict | None = None) -> dict:
        return session_score.score_reply(case, reply_key, run, judge_model="m", executable=None, scratch=tmp_path, answer=answer)

    assert scored(None, row) == {"verdict": session_score.NOT_SCORED, "judged": []}
    for unjudged in (row | {"replies": []}, row | {"replies": ["First.", ""]}, row | {"error": "the agent exited"}, row):
        result = scored(keys["c-skill"], unjudged)
        assert result["verdict"] == checks.UNKNOWN and [o["verdict"] for o in result["judged"]] == [checks.UNKNOWN]
    assert scored(keys["c-skill"], row, {"K2": True, "K2_reason": "agrees"})["verdict"] == checks.PASS
