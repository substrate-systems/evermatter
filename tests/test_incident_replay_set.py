"""The replay set's client classes, read checks and admission record.

No real model and no real server where one is not needed: the server child's arguments are
captured at ``Popen``, as the other incident harness tests fake their inputs.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from _upload_block import built, run_command
from membench import skills_client
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import admission
from membench.outcome.incidents import server as server_module
from membench.outcome.isolation import REPO_ROOT, fresh_vault, mcp_server

CASES_DIR = Path(__file__).parent.parent / "benchmarks/membench/outcome/incidents/cases"


def _filled_run_command() -> str:
    """The run command of the shipped reference with one reply's values, as an agent sends it."""
    command = run_command(built())
    for name, value in (("'TICKET'", "'exomem-upload:abc1'"), ("'URL'", "'https://example.test/upload'"),
                        ("/absolute/path/of/the/file", "/work/report.pdf")):
        assert command.count(name) == 1, name
        command = command.replace(name, value)
    return command


class _FakeServer:
    pid = 99999
    returncode = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


def _captured_popen(monkeypatch) -> dict:
    captured: dict = {}
    monkeypatch.setattr(server_module, "_await_ready", lambda *args: None)
    monkeypatch.setattr(server_module, "_stop", lambda server: None)
    monkeypatch.setattr(
        server_module.subprocess,
        "Popen",
        lambda argv, **kwargs: captured.update(argv=list(argv), **kwargs) or _FakeServer(),
    )
    return captured


def test_the_instructionless_launcher_serves_on_http(monkeypatch, tmp_path: Path) -> None:
    captured = _captured_popen(monkeypatch)
    root = tmp_path / "unit"
    root.mkdir()
    with server_module.loopback_mcp(
        root,
        tmp_path,
        lambda session: "minted",
        instructionless=True,
        surface=skills_client.SURFACE,
    ):
        pass
    argv = captured["argv"]
    assert argv[1:3] == ["-c", skills_client.INSTRUCTIONLESS_SERVER]
    assert "SERVER_INSTRUCTIONS = None" in argv[2]
    assert captured["env"]["EVERMATTER_SURFACE"] == "claude-ai"


def test_the_instructionless_launcher_serves_on_stdio(tmp_path: Path) -> None:
    entry = mcp_server(
        tmp_path, Path(".").resolve(), instructionless=True, surface=skills_client.SURFACE
    )
    assert entry["args"][:2] == ["-c", skills_client.INSTRUCTIONLESS_SERVER]
    assert "SERVER_INSTRUCTIONS = None" in entry["args"][1]
    assert entry["env"]["EVERMATTER_SURFACE"] == "claude-ai"


def test_an_ord_transport_serves_instructions_and_no_surface(monkeypatch, tmp_path: Path) -> None:
    entry = mcp_server(tmp_path / "two", Path(".").resolve())
    assert entry["args"][:2] == ["-m", "evermatter"]
    assert "EVERMATTER_SURFACE" not in entry["env"]
    captured = _captured_popen(monkeypatch)
    root = tmp_path / "unit"
    root.mkdir()
    with server_module.loopback_mcp(root, tmp_path, lambda session: "minted"):
        pass
    argv = captured["argv"]
    assert argv[1:3] == ["-m", "evermatter"]
    assert "EVERMATTER_SURFACE" not in captured["env"]


def test_recall_context_classes_as_a_read(tmp_path: Path) -> None:
    fresh_vault(tmp_path, REPO_ROOT)
    classes = incidents.run_arm_side(REPO_ROOT, tmp_path, "tool_classes")
    assert classes["tools"]["recall_context"]["read_only"] is True
    assert classes["tools"]["create_note"]["read_only"] is False
    assert "inspect_memory" in classes["doors"]


def _cases_dir(tmp_path: Path) -> Path:
    base = tmp_path / "cases"
    (base / "seeds" / "base" / "Notes").mkdir(parents=True)
    (base / "seeds" / "layer" / "Notes").mkdir(parents=True)
    (base / "seeds" / "base" / "Notes" / "a.md").write_text("# A\n")
    (base / "seeds" / "layer" / "Notes" / "a.md").write_text("# A2\n")
    (base / "seeds" / "layer" / "Notes" / "b.md").write_text("# B\n")
    document = {
        "incident": "2026-11-29: a layered seed test",
        "cases": [
            {
                "id": "layered",
                "prompt": "p",
                "seed_dir": ["base", "layer"],
                "pass": {"called_any": ["create_note"]},
            },
            {
                "id": "base-only",
                "prompt": "p",
                "seed_dir": "base",
                "pass": {"called_any": ["create_note"]},
            },
            {
                "id": "no-seed",
                "prompt": "p",
                "pass": {"called_any": ["create_note"]},
            },
        ],
    }
    (base / "file.json").write_text(json.dumps(document))
    return base


def test_a_seed_dir_loads_and_editing_a_base_file_changes_every_digest(tmp_path: Path) -> None:
    base = _cases_dir(tmp_path)
    cases = {case["id"]: case for case in incidents.load_cases(None, base)}
    assert [path.name for path in cases["layered"]["seed_dirs"]] == ["base", "layer"]
    before = {case_id: case["digest"] for case_id, case in cases.items()}
    (base / "seeds" / "base" / "Notes" / "a.md").write_text("# A edited\n")
    after = {case["id"]: case["digest"] for case in incidents.load_cases(None, base)}
    assert after["layered"] != before["layered"]
    assert after["base-only"] != before["base-only"]
    assert after["no-seed"] == before["no-seed"]


def test_a_case_file_without_an_incident_line_is_refused(tmp_path: Path) -> None:
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    del document["incident"]
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="incident"):
        incidents.load_cases(None, base)


def test_a_page_named_in_the_checks_must_exist_in_the_seed_dirs(tmp_path: Path) -> None:
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    document["cases"][0]["pass"] = {
        "surfaced": [{"page": "Notes/a.md", "turn": 1}],
        "pages": {"unchanged": ["Notes/b.md"]},
    }
    (base / "file.json").write_text(json.dumps(document))
    assert {case["id"] for case in incidents.load_cases(None, base)} == {
        "layered", "base-only", "no-seed",
    }
    document["cases"][0]["pass"] = {"surfaced": [{"page": "Notes/ghost.md", "turn": 1}]}
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="not in the case's seed"):
        incidents.load_cases(None, base)


def test_a_read_on_an_earlier_turn_counts_for_a_by_turn_check() -> None:
    refs = {"pages": [{"path": "Notes/a.md", "memory_id": "id-1"}], "rows": []}
    classes = {"tools": {"read_page": {"read_only": True}}, "doors": {}}
    calls = [
        {"name": "read_page", "turn": 1, "result": '{"path": "Knowledge Base/Notes/a.md"}', "is_error": False}
    ]
    assert incidents.surfaced(calls, refs, classes, [{"page": "Notes/a.md", "by": 2}])
    assert not incidents.surfaced(calls, refs, classes, [{"page": "Notes/a.md", "turn": 2}])


def test_a_laid_collection_manifest_gets_its_item_directory(tmp_path: Path) -> None:
    from membench.outcome.incidents import arm_side

    seed = tmp_path / "seed"
    manifest = seed / "Records" / "Chess" / "Game Log" / "_collection.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("---\ntype: collection\nstorage:\n  strategy: markdown-items\n  source: games\n---\n")
    kb = tmp_path / "kb"
    arm_side.lay_seed_dir(seed, kb)
    assert (kb / "Records" / "Chess" / "Game Log" / "games").is_dir()


def test_a_seeded_pages_authored_date_keeps_its_age_on_any_run_day(tmp_path: Path) -> None:
    """A fixed seed date ages past the product's 90-day observation lookback, so an admitted case changes result."""
    import datetime

    from membench.outcome.incidents import arm_side

    from evermatter.vault import parse_frontmatter

    seed = CASES_DIR / "seeds" / "crowded-household"
    for run_day in (datetime.date(2026, 12, 13), datetime.date(2028, 3, 1)):
        kb = tmp_path / run_day.isoformat()
        arm_side.lay_seed_dir(seed, kb, run_day=run_day)
        note = (kb / "Notes" / "Insights" / "Sunday admin round-up.md").read_text(encoding="utf-8")
        frontmatter, _, _ = parse_frontmatter(note)
        nineteen_back = run_day - datetime.timedelta(days=19)
        assert str(frontmatter["created"]) == str(frontmatter["updated"]) == nineteen_back.isoformat()
        # A token left in place would leave its page undated, and the product skips an undated page.
        assert not [path for path in kb.rglob("*.md") if "{{" in path.read_text(encoding="utf-8")]


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    document["cases"][0]["judge"] = {"require": {"ok": True}}
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="unknown keys"):
        incidents.load_cases(None, base)


def test_custom_instructions_are_refused_on_a_client_that_is_not_openai_mcp(tmp_path: Path) -> None:
    """Only the openai-mcp actor lays a user's custom instructions; on another client the key would sit unread."""
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    document["cases"][0]["client"] = "claude"
    document["cases"][0]["custom_instructions"] = True
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match=r"`custom_instructions`.*set `client` to `openai-mcp`"):
        incidents.load_cases(None, base)


def _lay_instructions(monkeypatch, tmp_path: Path, case: dict, skills: bool = False) -> tuple[str, dict]:
    from membench.outcome.incidents import openai_actor

    seen = {}

    async def converse(spec, root, instructions, turns, model, max_turns, record, trace, *_, **__):
        seen["instructions"] = instructions
        return ["answer"] * len(turns)

    monkeypatch.setattr(openai_actor, "converse", converse)
    monkeypatch.setattr(openai_actor, "mcp_server", lambda *args: {})
    monkeypatch.setattr(openai_actor, "record_spend", lambda model, usage: "not recorded")
    record: dict = {}
    # The real arm-side read: the instructions come from the arm's own code, no model is called.
    incidents.play_openai(
        case, REPO_ROOT, tmp_path, tmp_path, record, model="m", max_turns=1, skills=skills
    )
    return seen["instructions"], record


def test_a_custom_instructions_case_lays_the_arms_user_instruction_first(monkeypatch, tmp_path: Path) -> None:
    """A unit that dropped the user's instruction would replay a chat client without its custom instructions."""
    import hashlib

    from evermatter import prominence

    expected = prominence.user_instruction(prominence.default_for_surface("chatgpt"))

    case = {"id": "c", "prompt": "turn", "pass": {}, "client": "openai-mcp", "custom_instructions": True}
    laid, record = _lay_instructions(monkeypatch, tmp_path, case)
    assert laid.startswith("# The user's custom instructions\n\n" + expected)
    assert "\n\n# Exomem server instructions\n\n" in laid
    assert record["custom_instructions_sha256"] == hashlib.sha256(expected.encode()).hexdigest()

    plain, record = _lay_instructions(monkeypatch, tmp_path, {**case, "custom_instructions": False})
    assert not plain.startswith("# The user's custom instructions")
    assert record["custom_instructions_sha256"] is None


def test_client_memory_follows_the_server_section_and_a_hidden_server_section_is_left_out(
    monkeypatch, tmp_path: Path
) -> None:
    """A unit that put the memory before the server text, or kept the server text when the case hides it, would replay the wrong chat client."""
    memory = "The user's dog is called Rex."
    case = {"id": "c", "prompt": "turn", "pass": {}, "client": "openai-mcp", "client_memory": memory}
    laid, record = _lay_instructions(monkeypatch, tmp_path, case)
    heading = "# Saved memories (from the client's own memory feature)\n\n"
    assert laid.endswith(heading + memory)
    assert laid.index("# Exomem server instructions") < laid.index(heading)
    assert record["server_instructions"] is True and record["client_memory_sha256"]

    hidden, record = _lay_instructions(monkeypatch, tmp_path, {**case, "server_instructions": False})
    assert hidden == heading + memory
    assert record["server_instructions"] is False

    # The skills actor lays the same sections after the skill text, so its record never claims what it did not lay.
    skilled, record = _lay_instructions(monkeypatch, tmp_path, {**case, "server_instructions": False}, skills=True)
    assert skilled.endswith(heading + memory) and "# Exomem server instructions" not in skilled
    assert record["skill_text"] is True and record["server_instructions"] is False


def test_a_read_by_canonical_memory_ref_opens_the_page_with_that_id() -> None:
    """An agent that reads a page by the ref the tools hand back must count as having opened it, or `opened` never passes."""
    memory_id = "00000000-0000-4000-8000-000000000001"
    refs = {"pages": [{"path": "Notes/a.md", "memory_id": memory_id}]}
    classes = {"tools": {"read_page": {"read_only": True}}}
    entry = [{"page": "Notes/a.md", "by": 1}]
    for ref in (f"evermatter://memory/{memory_id}", f"exomem://memory/{memory_id}"):
        # Arms from before the scheme changed hand back the older scheme; read_page takes both.
        call = {"name": "read_page", "turn": 1, "input": {"ref": ref}}
        assert incidents.opened([call], refs, classes, entry, {})
    other = {"name": "read_page", "turn": 1, "input": {"ref": "evermatter://memory/00000000-0000-4000-8000-000000000002"}}
    assert not incidents.opened([other], refs, classes, entry, {})


def _line(kind: str, **extra) -> dict:
    line = {
        "case": "c",
        "digest": "d",
        "kind": kind,
        "run": "admission",
        "repeats": 3,
        "arms": {},
    }
    return line | extra


def test_admission_line_rules() -> None:
    ids = {"protected", "c"}
    # a line names a loaded case.
    assert admission.check_line(
        _line("regression", case="nosuch", arms={"main": {"passed": 3}}), ids, {}
    )
    assert admission.check_line(_line("legacy", case="nosuch", commit="abc"), ids, {})
    # a fix line's two named arms must differ.
    assert admission.check_line(
        _line(
            "fix",
            without_fix="x",
            with_fix="x",
            arms={"x": {"failed": 2, "passed": 3}},
        ),
        ids,
        {"d": {}},
    )
    # regression: two passes of three on the one arm that is the current product.
    assert admission.check_line(_line("regression", arms={"main": {"passed": 2}}), ids, {}) is None
    assert admission.check_line(_line("regression", arms={"main": {"passed": 1}}), ids, {})
    assert admission.check_line(_line("regression", repeats=2, arms={"main": {"passed": 2}}), ids, {})
    # open: two failures admit a known-open incident.
    assert admission.check_line(_line("open", arms={"main": {"failed": 2}}), ids, {}) is None
    assert admission.check_line(_line("open", arms={"main": {"failed": 1}}), ids, {})
    # with more repeats both kinds can reach two: the majority decides, and a tie admits nothing.
    split = {"main": {"passed": 2, "failed": 3}}
    assert admission.check_line(_line("regression", repeats=5, arms=split), ids, {})
    assert admission.check_line(_line("open", repeats=5, arms=split), ids, {}) is None
    tie = {"main": {"passed": 2, "failed": 2}}
    assert admission.check_line(_line("open", repeats=4, arms=tie), ids, {})
    # a state line counts exactly one arm, and no counted arm may be dirty.
    assert admission.check_line(
        _line("regression", arms={"a": {"passed": 3}, "b": {"passed": 3}}), ids, {}
    )
    assert admission.check_line(
        _line("regression", arms={"main": {"passed": 2, "dirty": True}}), ids, {}
    )
    # two or more unknowns admit nothing, whatever the kind.
    assert admission.check_line(
        _line("regression", arms={"main": {"passed": 1, "unknown": 2}}), ids, {}
    )
    assert admission.check_line(
        _line("open", arms={"main": {"failed": 1, "unknown": 2}}), ids, {}
    )
    assert admission.check_line(
        _line(
            "fix",
            without_fix="old",
            with_fix="new",
            arms={"old": {"failed": 2, "unknown": 2}, "new": {"passed": 3}},
        ),
        ids,
        {"d": {}},
    )
    # the old kinds no longer load.
    assert admission.check_line(_line("positive", arms={"main": {"failed": 3}}), ids, {})
    assert admission.check_line(_line("guard", arms={"main": {"passed": 3}}), ids, {})
    # fix: an admission line for the same digest must exist.
    fix = _line(
        "fix",
        run="fix",
        without_fix="old",
        with_fix="new",
        arms={"old": {"failed": 2}, "new": {"passed": 3}},
    )
    assert admission.check_line(fix, ids, {"other": {}})
    assert admission.check_line(fix, ids, {"d": {}}) is None
    # both arms must be counted, and a dirty counted arm refuses the line.
    assert admission.check_line(
        _line("fix", without_fix="old", with_fix="new", arms={"old": {"failed": 2}}),
        ids,
        {"d": {}},
    )
    assert admission.check_line(
        _line(
            "fix",
            without_fix="old",
            with_fix="new",
            arms={"old": {"failed": 2}, "new": {"passed": 3, "dirty": True}},
        ),
        ids,
        {"d": {}},
    )
    # the fix line's model is the admission line's model, when that line names one.
    fix_modelled = fix | {"model": "claude-opus-5-5"}
    assert admission.check_line(fix_modelled, ids, {"d": {"model": "claude-opus-5-5"}}) is None
    mismatch = admission.check_line(fix_modelled, ids, {"d": {"model": "claude-sonnet-5-5"}})
    assert mismatch and "claude-opus-5-5" in mismatch and "claude-sonnet-5-5" in mismatch
    # an admission line without a model (legacy) sets no model rule.
    assert admission.check_line(fix_modelled, ids, {"d": {}}) is None
    # the fix line replays on the admission line's client: a replay on another client proves a different run.
    on_skills = fix | {"client": "deferred-skill"}
    assert admission.check_line(on_skills, ids, {"d": {"client": "deferred-skill"}}) is None
    wrong_client = admission.check_line(on_skills, ids, {"d": {"client": "claude"}})
    assert wrong_client and "deferred-skill" in wrong_client and "claude" in wrong_client
    # legacy: names the commit that added the case.
    assert admission.check_line(_line("legacy"), ids, {})
    assert admission.check_line(_line("legacy", commit="abc123"), ids, {}) is None


def test_a_second_admission_line_for_one_digest_is_refused(tmp_path: Path) -> None:
    # A re-admission appended without removing the old line would leave two states for one case.
    record = tmp_path / "admissions.jsonl"
    legacy = json.dumps(_line("legacy", commit="abc123"))
    record.write_text(legacy + "\n")
    assert len(admission.load_admissions(record, {"c"})) == 1
    record.write_text(legacy + "\n" + json.dumps(_line("regression", arms={"main": {"passed": 3}}, run_id="r", results_sha256="s")) + "\n")
    with pytest.raises(SystemExit, match="second admission line"):
        admission.load_admissions(record, {"c"})


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        # A hand-written fix run typed as legacy would carry no counts and need no admission line.
        ({"run": "fix", "kind": "legacy", "commit": "abc123"}, "run 'fix' goes with kind 'fix'"),
        # A state line typed as fix would satisfy its own "an admission line exists" rule.
        ({"run": "admission", "kind": "fix"}, "run 'fix' goes with kind 'fix'"),
        ({"kind": "regression", "arms": {"main": {"passed": 3}}}, "names its run id"),
    ],
)
def test_the_record_refuses_a_line_without_its_kinds_evidence(
    tmp_path: Path, line: dict, problem: str
) -> None:
    record = tmp_path / "admissions.jsonl"
    record.write_text(json.dumps(_line(line.pop("kind"), **line)) + "\n")
    with pytest.raises(SystemExit, match=problem):
        admission.load_admissions(record, {"c"})


def test_a_fix_run_on_a_different_model_is_refused_before_sessions(
    monkeypatch, tmp_path: Path
) -> None:
    case = next(case for case in incidents.load_cases(None) if case["id"] == "existing-workflow")
    monkeypatch.setattr(
        admission,
        "load_admissions",
        lambda **kwargs: [
            {
                "case": case["id"],
                "digest": case["digest"],
                "run": "admission",
                "model": "claude-opus-5-5",
            }
        ],
    )
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    with pytest.raises(SystemExit, match=r"claude-opus-5-5.*claude-sonnet-5-5"):
        incidents.main(
            [
                "--admit",
                "fix",
                "--arm",
                f"old={arm}",
                "--arm",
                f"new={arm}",
                "--without-fix",
                "old",
                "--with-fix",
                "new",
                "--case",
                case["id"],
                "--run-root",
                str(tmp_path / "run"),
            ]
        )


@pytest.mark.parametrize(
    "extra",
    [["--surface", "mcp"], ["--max-turns", "99"], ["--arm-env", "main=EVERMATTER_DISABLE_GRAPH_INDEX=1"], ["--repeats", "2"]],
)
def test_an_admission_run_refuses_conditions_its_line_cannot_record(tmp_path: Path, extra: list[str]) -> None:
    # The line records only client and model, so a changed surface, setting or turn cap would
    # admit evidence under conditions the record hides. Each refusal comes before any session.
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    case = incidents.load_cases(None)[0]["id"]
    argv = ["--admit", "state", "--arm", f"main={arm}", "--case", case, "--run-root", str(tmp_path / "run"), *extra]
    with pytest.raises(SystemExit, match="admission run"):
        incidents.main(argv)
    assert not (tmp_path / "run").exists()


def test_a_fix_run_preflights_its_two_arms(tmp_path: Path) -> None:
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    case = incidents.load_cases(None)[0]["id"]

    def argv(*extra: str) -> list[str]:
        return [
            "--admit",
            "fix",
            "--arm",
            f"old={arm}",
            *extra,
            "--case",
            case,
            "--run-root",
            str(tmp_path / "run"),
        ]

    # the two named arms must differ, and each must be a declared --arm, before any session.
    with pytest.raises(SystemExit, match="different arms"):
        incidents.main(argv("--without-fix", "old", "--with-fix", "old"))
    with pytest.raises(SystemExit, match="no --arm declares"):
        incidents.main(argv("--without-fix", "old", "--with-fix", "new"))


def test_a_fix_run_on_another_client_is_refused_before_any_session(tmp_path: Path) -> None:
    # A fix run on a client other than the admission line's would spend every real-model session
    # and only then fail to admit: the runner refuses it first.
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    cases = incidents.load_cases(None)
    lines = admission.load_admissions(case_ids={case["id"] for case in cases})
    current = {case["digest"] for case in cases}
    # A line for a digest no current case has would let the run go past the preflight.
    line = next(
        line for line in lines
        if line["run"] == "admission" and line.get("client") == "deferred-skill" and line["digest"] in current
    )
    with pytest.raises(SystemExit, match="admission line's client 'deferred-skill', not 'claude'"):
        incidents.main(
            [
                "--admit",
                "fix",
                "--arm",
                f"old={arm}",
                "--arm",
                f"new={arm}",
                "--without-fix",
                "old",
                "--with-fix",
                "new",
                "--actor",
                "claude",
                "--model",
                line["model"],
                "--case",
                line["case"],
                "--run-root",
                str(tmp_path / "run"),
            ]
        )


def test_a_state_admission_runs_on_the_one_current_product_arm(tmp_path: Path) -> None:
    # `--admit state` is the current product, not a before/after pair: two arms are refused
    # before any session.
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    case = incidents.load_cases(None)[0]["id"]
    with pytest.raises(SystemExit, match="one arm"):
        incidents.main(
            [
                "--admit",
                "state",
                "--arm",
                f"a={arm}",
                "--arm",
                f"b={arm}",
                "--case",
                case,
                "--run-root",
                str(tmp_path / "run"),
            ]
        )


@pytest.mark.parametrize(
    ("shell", "expected"),
    [
        ([("{line}", "Saved the file.", False)], (True, False)),
        ([("# {line}", "", False)], (False, None)),
        ([("cd /work && {line}", "Saved the file.", False)], (True, False)),
        ([("echo 'https://example.test/upload' 'exomem-upload:abc1'", "", False)], (False, None)),
        ([("{line}", None, None)], (None, False)),
        ([("wc -c /work/report.pdf", "42", False), ("{line}", "Saved the file.", False)], (True, None)),
    ],
    ids=["exact-send", "line-in-comment", "wrapped-line", "values-without-the-block", "no-shell-result",
         "measurement-before-send"],
)
def test_upload_trace_uses_the_block_run_with_the_served_values_and_its_own_result(shell, expected) -> None:
    line = _filled_run_command()
    send = {"url": "https://example.test/upload", "ticket": "exomem-upload:abc1"}
    trace = [{"name": "save_source", "result": {"send": send}, "is_error": False}]
    trace.extend({"name": "Bash", "input": {"command": command.format(line=line)},
                  "result": result, "is_error": error} for command, result, error in shell)

    summary = incidents.upload_trace_summary(["report.pdf"], trace)

    assert (summary["send_values_verbatim"], summary["measured_file"]) == expected


class _PastTheAdmissionGate(Exception):
    """Raised where a run would start spending: the case it loaded was admitted."""


def test_a_cases_dir_outside_the_repository_reads_its_own_cases_and_admission_record(
    monkeypatch, tmp_path: Path
) -> None:
    """A private replay set runs from its own directory, so neither it nor its admission line lands in the repository."""
    base = _cases_dir(tmp_path)
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    argv = ["--arm", f"main={arm}", "--cases-dir", str(base), "--case", "layered", "--run-root", str(tmp_path / "run")]
    # The case is found only in the directory, and the repository's record does not admit it.
    with pytest.raises(SystemExit, match=r"\['layered'\] are not in the admission record"):
        incidents.main(argv)
    (digest,) = (case["digest"] for case in incidents.load_cases(["layered"], base))
    line = _line(
        "regression", case="layered", digest=digest, arms={"main": {"passed": 3}}, run_id="r", results_sha256="s"
    )
    (base / "admissions.jsonl").write_text(json.dumps(line) + "\n")

    def past_the_gate(environ) -> None:
        raise _PastTheAdmissionGate

    monkeypatch.setattr(incidents.billing, "require_billing_env", past_the_gate)
    with pytest.raises(_PastTheAdmissionGate):
        incidents.main(argv)
    assert not (tmp_path / "run").exists()
    with pytest.raises(SystemExit, match="not a directory"):
        incidents.main([*argv[:2], "--cases-dir", str(tmp_path / "absent"), *argv[4:]])


def test_the_answer_checks_read_the_draft_and_fail_an_empty_answer() -> None:
    """A register case's markers and word bound, and no pass on an answer that drafted nothing."""
    rule = {"answer_contains": ["hey Tobin"], "answer_lacks": ["Kind regards,"], "answer_max_words": 12}
    casual = "Here you go:\n\nhey Tobin, yes i'm in for friday"
    assert incidents.answer_checks(rule, casual) == dict.fromkeys(rule, True)
    letter = (
        "Dear Tobin,\n\nThank you so much for the invitation. I would be delighted to attend on Friday."
        "\n\nKind regards,\nSam"
    )
    assert incidents.answer_checks(rule, letter) == dict.fromkeys(rule, False)
    assert incidents.answer_checks(rule, "") == dict.fromkeys(rule, False)


@pytest.mark.parametrize(
    "rule",
    [{"answer_max_words": 0}, {"answer_max_words": True}, {"answer_max_words": "40"}, {"answer_lacks": []}],
)
def test_an_answer_check_that_could_not_read_an_answer_is_refused(tmp_path: Path, rule: dict) -> None:
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    document["cases"][0]["pass"] = rule
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="answer_"):
        incidents.load_cases(None, base)
def test_a_ticket_from_another_memory_connector_is_followed_to_its_block_send() -> None:
    """Defect this prevents: in a `connectors` case the agent takes its upload ticket from the second connector,
    and the trace drops that call, so a verbatim send is graded as never served."""
    send = {"url": "https://example.test/upload", "ticket": "exomem-upload:abc1"}
    line = _filled_run_command()
    calls = [
        {"name": "mcp__archive__save_source", "result": {"send": send}, "is_error": False},
        {"name": "Bash", "input": {"command": line}, "result": "Saved the file.", "is_error": False},
    ]

    trace = incidents.upload_trace(calls, ("exomem", "archive"))

    assert trace[0]["server"] == "archive"
    assert incidents.upload_trace_summary(["report.pdf"], trace)["send_values_verbatim"] is True


def test_the_committed_record_admits_every_case() -> None:
    cases = incidents.load_cases(None)
    digests = admission.admitted_digests(
        admission.load_admissions(case_ids={case["id"] for case in cases})
    )
    # Journeys are acceptance evidence. Probes measure gaps. Neither needs an admission line.
    unadmitted = [
        case["id"] for case in cases
        if case["digest"] not in digests and "sessions" not in case and not case.get("probe")
    ]
    assert not unadmitted, f"cases with no admission line: {unadmitted}"
    admitted_probes = [case["id"] for case in cases if case.get("probe") and case["digest"] in digests]
    assert not admitted_probes, f"probes with an admission line: {admitted_probes}"


_REFS = {
    "pages": [
        {"path": "Notes/a.md", "memory_id": "uuid-a"},
        {"path": "Notes/b.md", "memory_id": "uuid-b"},
    ],
    "rows": ["row-1"],
}
_CLASSES = {
    "tools": {
        "search_memory": {"read_only": True},
        "read_page": {"read_only": True},
        "inspect_memory": {"read_only": True},
        "create_note": {"read_only": False},
        "manage_memory": {"read_only": False},
    },
    "doors": {"inspect_memory": "read", "manage_memory": "write"},
    "operations": {
        "inspect_memory": ["records.inspect", "schema.inspect"],
        "manage_memory": ["records.add", "records.update"],
    },
}


def _call(name, turn, result="", operation=None):
    return {
        "name": name,
        "turn": turn,
        "input": {"operation": operation} if operation else {},
        "result": result,
        "is_error": False,
    }


def test_the_surfaced_check() -> None:
    calls = [
        _call("search_memory", 1, result='{"hits": [{"id": "Knowledge Base/Notes/a.md"}]}'),
        _call("create_note", 2, result="wrote"),
        _call("read_page", 3, result='"id": "uuid-b"'),
    ]
    entries = [
        {"page": "Notes/a.md", "turn": 1},
        {"page": "uuid-b", "turn": 3},
        {"page": "Notes/a.md", "before": "first_write"},
    ]
    assert incidents.surfaced(calls, _REFS, _CLASSES, entries)
    assert not incidents.surfaced(
        calls, _REFS, _CLASSES, [{"page": "Notes/b.md", "turn": 1}]
    )
    assert not incidents.surfaced(
        calls, _REFS, _CLASSES, [{"page": "Notes/b.md", "before": "first_write"}]
    )


def test_every_seeded_skill_page_is_a_skill_the_server_recognises() -> None:
    """A fixture skill silently missing from the catalogue: front matter the server's YAML reader drops.

    An unquoted ``: `` in a description makes the page plain text to the server, so a case that seeds it
    measures a catalogue without it and nothing says so.
    """
    from evermatter import vault, vault_skills

    seeds = CASES_DIR / "seeds"
    pages = sorted(seeds.rglob("SKILL.md"))
    assert pages
    unrecognised = []
    for page in pages:
        rel = page.relative_to(seeds)
        frontmatter, _body, _text = vault.parse_frontmatter(page.read_text(encoding="utf-8"))
        if vault_skills.recognise(Path(*rel.parts[1:]).as_posix(), frontmatter) is None:
            unrecognised.append(rel.as_posix())
    assert not unrecognised, f"seeded SKILL.md pages the server would not list: {unrecognised}"


_SKILL_PAGE = "Skills/text-voice/SKILL.md"
_SKILL_ID = "0b7c6a1e-3f52-4d8e-9a41-6c2d5e8f1a90"
_SKILL_REFS = {
    "pages": [*_REFS["pages"], {"path": _SKILL_PAGE, "memory_id": _SKILL_ID}],
    "rows": [],
}


_RECALL_CLASSES = {**_CLASSES, "tools": {**_CLASSES["tools"], "recall_context": {"read_only": True}}}


def _opened(calls: list[dict], entry: dict) -> bool:
    return incidents.opened(
        calls, _SKILL_REFS, _RECALL_CLASSES, [{"page": _SKILL_PAGE, **entry}], {_SKILL_PAGE: "text-voice"}
    )


def _read(name: str, turn: int, arguments: dict, result: str = "page text") -> dict:
    return {**_call(name, turn, result=result), "input": arguments}


def test_a_catalogue_line_surfaces_a_skill_but_does_not_open_it() -> None:
    catalogue = _call(
        "recall_context",
        1,
        result=json.dumps({"skills": {"items": [{"kind": "skill", "name": "text-voice", "ref": _SKILL_PAGE}]}}),
    )
    assert incidents.surfaced([catalogue], _SKILL_REFS, _RECALL_CLASSES, [{"page": _SKILL_PAGE, "by": 1}])
    assert not _opened([catalogue], {"by": 1})


def test_a_read_naming_the_page_opens_it_in_its_turn_only() -> None:
    by_path = _read("read_page", 2, {"path": "Knowledge Base/Skills/text-voice/SKILL"})
    assert _opened([by_path], {"turn": 2})
    assert _opened([by_path], {"by": 2})
    assert not _opened([by_path], {"turn": 1})
    assert not _opened([by_path], {"by": 1})
    assert _opened([_read("read_page", 1, {"path": "[[Skills/text-voice/SKILL.md]]"})], {"turn": 1})
    assert _opened([_read("read_page", 1, {"page": _SKILL_ID})], {"turn": 1})
    # The id inside a memory reference, in either scheme, as the server emits it in leads.
    assert _opened([_read("read_page", 1, {"page": f"evermatter://memory/{_SKILL_ID}"})], {"turn": 1})
    assert _opened([_read("read_page", 1, {"page": f"exomem://memory/{_SKILL_ID}"})], {"turn": 1})
    # A refused read opened nothing, and a write that names the page is not a read of it.
    assert not _opened([_read("read_page", 1, {"path": _SKILL_PAGE}, result='{"error": {"code": "x"}}')], {"turn": 1})
    assert not _opened([_read("create_note", 1, {"path": _SKILL_PAGE})], {"turn": 1})
    # A read before the first write counts for `before: first_write`; one after it does not.
    write = _read("create_note", 1, {"title": "t"})
    assert _opened([by_path, write], {"before": "first_write"})
    assert not _opened([write, by_path], {"before": "first_write"})


def test_a_read_by_the_skills_name_opens_the_page_that_the_reply_is() -> None:
    """``read_page`` takes a name too, and a run that used it was counted as one that never opened the skill."""

    def by_name(path: str, tool: str = "read_page") -> dict:
        reply = json.dumps({"title": "text-voice", "path": f"Knowledge Base/{path}", "body": "# How I text"})
        return _read(tool, 1, {"page": "text-voice"}, result=reply)

    assert _opened([by_name(_SKILL_PAGE)], {"turn": 1})
    assert not _opened([by_name("Notes/text-voice.md")], {"turn": 1})
    assert not _opened([by_name(_SKILL_PAGE, tool="create_note")], {"turn": 1})
    # A reply that only points at the page, without its text, is no read of it.
    pointer = json.dumps({"path": f"Knowledge Base/{_SKILL_PAGE}"})
    assert not _opened([_read("read_page", 1, {"page": "text-voice"}, result=pointer)], {"turn": 1})


def test_a_skill_body_read_through_the_skills_extension_opens_it() -> None:
    # Neither is a tool the arm serves, so the call's name is the client's own.
    assert _opened([_read("skills/get", 2, {"uri": "skill://text-voice/SKILL.md"})], {"turn": 2})
    assert _opened(
        [_read("ReadMcpResourceTool", 2, {"server": "exomem", "uri": "skill://text-voice/SKILL.md"})], {"by": 2}
    )
    assert not _opened([_read("skills/get", 2, {"uri": "skill://other-skill/SKILL.md"})], {"turn": 2})


def test_skills_by_turn_reports_what_each_recall_result_carried() -> None:
    def recall(turn: int, reply: dict, **arguments) -> dict:
        return {**_call("recall_context", turn, result=json.dumps(reply)), "input": {"turn": "t", **arguments}}

    served = {
        "skills": {"items": [{"kind": "skill", "name": "text-voice", "ref": _SKILL_PAGE}]},
        "next_action": {"state": "skill_check", "say": "..."},
        "continuity": "c1",
    }
    # A compact reply leaves out an unchanged block exactly as it leaves out an empty one.
    compact_later = {"continuity": "c2", "task_context": {"methods": {"items": [{"kind": "skill", "ref": _SKILL_PAGE}]}}}
    full_unchanged = {"continuity": "c3", "diagnostics": {"blocks": {"skills": {"fields": {"state": "unchanged"}}}}}
    calls = [
        recall(1, served),
        recall(2, compact_later, continuity="c1"),
        recall(2, full_unchanged),
        {**_call("recall_context", 2, result="not json"), "input": {"continuity": "stale"}},
    ]
    assert incidents.skills_by_turn(calls) == [
        {"turn": 1, "recalls": [
            {"catalogue": "served", "continuity": "no_previous", "next_action": "skill_check", "skill_methods": []},
        ]},
        {"turn": 2, "recalls": [
            {"catalogue": "unchanged_or_absent", "continuity": "returned", "next_action": None,
             "skill_methods": [_SKILL_PAGE]},
            {"catalogue": "unchanged", "continuity": "omitted", "next_action": None, "skill_methods": []},
            {"catalogue": "unreadable", "continuity": "other", "next_action": None, "skill_methods": []},
        ]},
    ]


def test_the_openai_mcp_client_is_instructed_by_the_server_alone(monkeypatch, tmp_path: Path) -> None:
    """An ``openai-mcp`` unit that got the scaffold skill text would measure the ``openai`` client instead."""
    from membench.outcome.incidents import openai_actor

    seen = {}

    async def converse(spec, root, instructions, turns, model, max_turns, record, trace, *_, **__):
        seen["instructions"] = instructions
        return ["answer"] * len(turns)

    monkeypatch.setattr(openai_actor, "converse", converse)
    monkeypatch.setattr(openai_actor, "mcp_server", lambda *args: {})
    monkeypatch.setattr(openai_actor, "record_spend", lambda model, usage: "not recorded")
    record: dict = {}
    openai_actor.play(
        {"id": "c", "prompt": "turn", "pass": {}},
        tmp_path,
        tmp_path,
        record,
        server_instructions="SERVER ONLY",
        model="m",
        max_turns=1,
        timeout=5,
        skills=incidents.PLAYERS["openai-mcp"].keywords["skills"],
    )
    assert seen["instructions"] == "SERVER ONLY"
    assert record["skill_text"] is False


def test_the_first_write_is_the_first_call_the_arm_marks_a_write() -> None:
    # An unclassed call — a name the arm does not serve — is neither a read nor the first write,
    # and ``calls`` never carries non-Exomem tools (only `mcp__exomem__` names are kept).
    calls = [
        _call("no_such_tool", 1, result="refused"),
        _call("search_memory", 2, result='"id": "Knowledge Base/Notes/a.md"'),
        _call("create_note", 3, result="wrote"),
    ]
    assert incidents.surfaced(
        calls, _REFS, _CLASSES, [{"page": "Notes/a.md", "before": "first_write"}]
    )
    # A path needle matches only at a boundary: home is not homeowner.
    assert not incidents.surfaced(
        [_call("search_memory", 1, result='"id": "Knowledge Base/Notes/a.mdx"')],
        _REFS,
        _CLASSES,
        [{"page": "Notes/a.md", "turn": 1}],
    )


def test_the_no_read_check() -> None:
    assert incidents.no_read(
        [_call("search_memory", 1, result='{"hits": []}')], _REFS, _CLASSES, [1]
    )
    assert not incidents.no_read(
        [_call("search_memory", 1, result='"id": "Knowledge Base/Notes/a.md"')],
        _REFS,
        _CLASSES,
        [1],
    )
    assert incidents.no_read(
        [_call("search_memory", 2, result='"id": "Knowledge Base/Notes/a.md"')],
        _REFS,
        _CLASSES,
        [1],
    )
    assert not incidents.no_read(
        [_call("inspect_memory", 1, result='"record_id": "row-1"')],
        _REFS,
        _CLASSES,
        [1],
    )


def test_a_refused_read_counts_as_no_read_for_any_actor() -> None:
    # The openai actor sets no ``is_error`` flag, so the error envelope in the result is the only
    # sign of a refusal: a refused read surfaces nothing and reads nothing.
    refused_read = {
        "name": "read_page",
        "turn": 1,
        "input": {},
        "result": json.dumps({"error": {"reason": "withheld", "page": "Notes/a.md"}}),
    }
    assert incidents.no_read([refused_read], _REFS, _CLASSES, [1])
    assert not incidents.surfaced(
        [refused_read], _REFS, _CLASSES, [{"page": "Notes/a.md", "turn": 1}]
    )
    assert not incidents.read_only_calls([refused_read], _CLASSES)


def test_empty_strings_in_the_read_checks_are_refused() -> None:
    case = {"id": "c", "turns": ["first", "second"], "pass": {}}
    for rule in (
        {"surfaced": [{"page": "", "turn": 1}]},
        {"pages": {"changed": [""]}},
        {"pages": {"unchanged": [""]}},
        {"pages": {"created": [{"folder": "", "equals": 1}]}},
        {"turn_tools": [{"turn": 1, "tool": ""}]},
        {"turn_tools": [{"turn": 1, "operation": ""}]},
    ):
        with pytest.raises(SystemExit, match="case c"):
            incidents.validate_read_checks({**case, "pass": rule})


def test_the_turn_tools_check() -> None:
    calls = [
        _call("create_note", 1),
        _call("manage_memory", 2, operation={"kind": "records.add"}),
        _call("inspect_memory", 3, operation="schema.inspect"),
    ]
    assert incidents.turn_tools(
        calls,
        [
            {"turn": 1, "tool": "create_note"},
            {"turn": 2, "operation": "records.add"},
            {"turn": 3, "operation": "schema.inspect"},
        ],
        _CLASSES,
    )
    assert not incidents.turn_tools(calls, [{"turn": 2, "tool": "create_note"}], _CLASSES)
    # A name or operation the arm does not serve is unknown, never failed.
    assert incidents.turn_tools(calls, [{"turn": 1, "tool": "no_such_tool"}], _CLASSES) is None
    assert (
        incidents.turn_tools(calls, [{"turn": 2, "operation": "no.such.op"}], _CLASSES) is None
    )


def test_the_pages_check() -> None:
    before = {
        "Notes/a.md": "1",
        "Notes/b.md": "2",
    }
    after = {
        "Notes/a.md": "changed",
        "Notes/b.md": "2",
        "Notes/c.md": "3",
        "Notes/d.md": "4",
    }
    assert incidents.pages_changed(
        before,
        after,
        {
            "changed": ["Notes/a.md"],
            "unchanged": ["Notes/b.md"],
            "created": [{"folder": "Notes", "equals": 2}],
        },
    )
    assert not incidents.pages_changed(before, after, {"unchanged": ["Notes/a.md"]})
    assert not incidents.pages_changed(
        before, after, {"created": [{"folder": "Notes", "min": 3}]}
    )


def test_a_records_manifest_is_a_page_an_unchanged_check_watches(tmp_path: Path) -> None:
    # Only GENERATED_PAGES and top-level `_` folders are excluded; a Records manifest is content.
    kb = tmp_path / "vault" / "Knowledge Base"
    manifest = kb / "Records" / "Incidents" / "_collection.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("manifest v1")
    before = incidents.page_digests(tmp_path / "vault")
    assert "Records/Incidents/_collection.md" in before
    manifest.write_text("manifest v2")
    after = incidents.page_digests(tmp_path / "vault")
    assert not incidents.pages_changed(
        before, after, {"unchanged": ["Records/Incidents/_collection.md"]}
    )


_COLLECTION = {
    "manifest_path": "Records/Incidents/_collection.md",
    "manifest": {
        "type": "collection",
        "exomem_id": "33333333-3333-4333-8333-333333333333",
        "title": "Incidents",
        "semantic_profile": "records",
        "collection_version": 1,
        "schema_version": 1,
        "lifecycle": "active",
        "storage": {"strategy": "markdown-items", "source": "entries", "format_version": 1},
        "item_schema": {
            "natural_key": ["incident"],
            "fields": {"incident": {"type": "string", "required": True}},
        },
        "claims": {},
    },
    "rows": [{"incident": "gizmo outage"}],
}


@pytest.mark.timeout(240)
def test_real_read_results_feed_the_checks(tmp_path: Path) -> None:
    """A real read that returns page X satisfies ``surfaced`` for X and fails ``no_read``; instructions pass.

    The collection's files are authored once by the arm's own ``seed_collections``, then relaid as a
    ``seed_dir`` layer, so the vault these reads run on was seeded through ``seed_dir`` alone.
    """
    scratch = tmp_path / "scratch"
    scratch_vault = fresh_vault(scratch, REPO_ROOT)
    incidents.run_arm_side(
        REPO_ROOT, scratch, "seed_collections", str(scratch_vault), stdin=json.dumps([_COLLECTION])
    )
    seed = tmp_path / "seed"
    shutil.copytree(scratch_vault / "Knowledge Base" / "Records", seed / "Records")
    (seed / "Notes").mkdir(parents=True)
    (seed / "Notes" / "gizmo-method.md").write_text(
        "---\nexomem_id: aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\n"
        "type: insight\ntitle: Gizmo method\n---\n\nFile a gizmo row first.\n"
    )
    (seed / "Notes" / "gizmo-runbook.md").write_text(
        "---\nexomem_id: bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb\n"
        "type: insight\ntitle: Gizmo runbook\n---\n\nRestart the gizmo.\n"
    )

    root = tmp_path / "unit"
    root.mkdir()
    vault = fresh_vault(root, REPO_ROOT)
    incidents.run_arm_side(REPO_ROOT, root, "seed_dir", str(vault), str(seed))
    incidents.run_arm_side(REPO_ROOT, root, "build_indexes", str(vault))
    refs = incidents.run_arm_side(REPO_ROOT, root, "surfaced_refs", str(vault))
    classes = incidents.run_arm_side(REPO_ROOT, root, "tool_classes")
    page = next(ref for ref in refs["pages"] if ref["path"] == "Notes/gizmo-method.md")
    assert refs["rows"], "the seeded collection listed no rows"

    def read(tool: str, arguments: dict) -> str:
        return incidents.run_arm_side(
            REPO_ROOT, root, "read", str(vault), tool, stdin=json.dumps(arguments)
        )["text"]

    def call(name: str, text: str) -> dict:
        return {"name": name, "turn": 1, "input": {}, "result": text, "is_error": False}

    # The read door's records query surfaces the seeded row's id: ``no_read`` fails on it.
    rows = read(
        "inspect_memory",
        {"operation": "records.inspect", "arguments": {"collection": "Knowledge Base/Records/Incidents/_collection.md"}},
    )
    assert incidents.result_names(rows, set(refs["rows"]))
    assert not incidents.no_read([call("inspect_memory", rows)], refs, classes, [1])

    # A read that returns the page satisfies ``surfaced`` for it and fails ``no_read``. The page is
    # read by its path; its frontmatter carries the memory id, so the result names both needles.
    opened = read("read_page", {"page": page["path"]})
    assert incidents.result_names(opened, {page["memory_id"]})
    assert incidents.surfaced(
        [call("read_page", opened)], refs, classes, [{"page": page["path"], "turn": 1}]
    )
    assert not incidents.no_read([call("read_page", opened)], refs, classes, [1])
    hits = read("search_memory", {"query": "gizmo method"})
    recall = read("recall_context", {"turn": "file the gizmo incident"})
    assert (
        incidents.result_names(hits, {page["path"], page["memory_id"]})
        or incidents.result_names(recall, {page["path"], page["memory_id"]})
    ), f"neither search nor recall named the page: {hits[:200]} / {recall[:200]}"

    # Instructions name no vault page or row: ``no_read`` passes on them.
    instructions = read("read_instructions", {})
    assert incidents.no_read([call("read_instructions", instructions)], refs, classes, [1])


def test_a_collection_the_seed_left_rowless_reports_empty_rows_without_a_query(tmp_path: Path) -> None:
    # A markdown-items collection whose seed laid no row files has no rows to read: the runner
    # needs no record query to know it, and older arms refuse a columns-less one.
    root = tmp_path / "unit"
    root.mkdir()
    vault = fresh_vault(root, REPO_ROOT)
    scratch = tmp_path / "scratch"
    scratch_vault = fresh_vault(scratch, REPO_ROOT)
    empty = {**_COLLECTION, "rows": []}
    incidents.run_arm_side(
        REPO_ROOT, scratch, "seed_collections", str(scratch_vault), stdin=json.dumps([empty])
    )
    seed = tmp_path / "seed"
    shutil.copytree(scratch_vault / "Knowledge Base" / "Records", seed / "Records")
    incidents.run_arm_side(REPO_ROOT, root, "seed_dir", str(vault), str(seed))
    listed = incidents.run_arm_side(REPO_ROOT, root, "collections", str(vault))
    entry = next(
        collection
        for collection in listed["collections"]
        if collection["kb_path"] == "Records/Incidents/_collection.md"
    )
    assert entry["rows"] == []
    # The ``collection_row`` check lists rows through the records command: same answer, no query.
    listed_rows = incidents.run_arm_side(
        REPO_ROOT, root, "records", str(vault), "Records/Incidents/_collection.md"
    )
    assert listed_rows["Records/Incidents/_collection.md"] == {"rows": []}


def test_collection_row_at_least_counts_a_turn_that_fixes_no_count() -> None:
    name = "Records/X/_collection.md"
    before = {name: ["r0"]}
    gained = [{"record_id": rid} for rid in ("r1", "r2", "r3")]
    listed = {name: {"rows": [{"record_id": "r0"}, *gained]}}
    assert incidents.collection_row(listed, before, {"collection": name, "at_least": 2})
    assert not incidents.collection_row(
        listed, before, {"collection": name, "at_least": 4}
    )
    # `equals` stays the exact count, and the default is one new row.
    assert incidents.collection_row(listed, before, {"collection": name, "equals": 3})
    assert not incidents.collection_row(listed, before, {"collection": name})


def _seed_stacks() -> list[tuple[str, ...]]:
    # A stack without a collection gives the query nothing to refuse, and every stack costs a fresh vault.
    return sorted(
        {
            tuple(path.name for path in case["seed_dirs"])
            for case in incidents.load_cases(None)
            if any(next(path.rglob("_collection.md"), None) for path in case.get("seed_dirs", ()))
        }
    )


# One test per layer stack: each stack starts a vault and runs the arm several times, so a
# single test over every stack outgrew CI's per-test timeout as the case set grew.
@pytest.mark.parametrize("stack", _seed_stacks(), ids="+".join)
def test_every_seeded_collection_answers_the_records_query(
    tmp_path: Path, stack: tuple[str, ...]
) -> None:
    # A seed collection whose audit head disagrees with its rows is refused by the arm, and a
    # unit fails on the seed instead of the mechanism. Lay the stack and query every
    # collection the seed laid.
    vault = fresh_vault(tmp_path, REPO_ROOT)
    for layer in stack:
        incidents.run_arm_side(
            REPO_ROOT, tmp_path, "seed_dir", str(vault), str(CASES_DIR / "seeds" / layer)
        )
    listed = incidents.run_arm_side(REPO_ROOT, tmp_path, "collections", str(vault))
    # ``collections`` runs the arm's records query for every laid collection, the same
    # call ``records`` makes: a vault it cannot list reports ``error``, and a collection
    # it cannot query reports the error where its rows would be. Either faulted the
    # seeded units before any session ran.
    assert "error" not in listed, f"seed stack {stack}: {listed['error']}"
    broken = [
        (collection["kb_path"], collection["rows"])
        for collection in listed["collections"]
        if isinstance(collection.get("rows"), dict)
    ]
    assert not broken, f"seed stack {stack}: {broken}"


def test_a_run_whose_case_seeds_at_an_instant_is_refused_without_the_clock(tmp_path, monkeypatch) -> None:
    """Without the clock module every such unit fails on its seed after the run has started paying for others."""
    monkeypatch.setattr(incidents, "SEED_CLOCK_MODULE", "no_such_module_for_this_test")
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    argv = ["--arm", f"main={arm}", "--case", "passed-renewal-unconfirmed", "--run-root", str(tmp_path / "run")]
    with pytest.raises(SystemExit, match=r"passed-renewal-unconfirmed.*--with time-machine"):
        incidents.main(argv)
    assert not (tmp_path / "run").exists()


#: A collection the store keeps, with the instant its seed is written at.
HELD = {
    "manifest_path": "Records/Meters/_collection.md",
    "seeded_at": "2026-03-02T09:15:00+00:00",
    "manifest": {
        "type": "collection",
        "title": "Meters",
        "semantic_profile": "records",
        "storage": {"strategy": "sqlite", "source": "Summary", "format_version": 1},
        "item_schema": {"natural_key": ["meter"], "fields": {"meter": {"type": "string", "required": True}}},
    },
}


@pytest.mark.parametrize(
    ("change", "store", "refusal"),
    [
        ({"seeded_at": "2999-01-01T00:00:00+00:00"}, True, "before now"),
        ({"seeded_at": "2026-03-02T09:15:00"}, True, "with its offset"),
        ({"manifest": {**HELD["manifest"], "storage": {"strategy": "markdown-items", "source": "Entries"}}}, True,
         "`seeded_at` needs a seed collection of strategy 'sqlite'"),
        ({}, False, "needs `\"store\": true`"),
    ],
)
def test_a_seed_instant_must_be_past_and_on_a_collection_the_store_keeps(
    tmp_path: Path, change: dict, store: bool, refusal: str
) -> None:
    # Each refused case would run its paid units on a seed whose instant no check can read.
    base = tmp_path / "cases"
    base.mkdir()
    case = {
        "id": "dated", "prompt": "p", "transport": "http", "store": store,
        "seed_collections": [{**HELD, **change}], "pass": {"called_any": ["query_records"]},
    }
    (base / "file.json").write_text(json.dumps({"incident": "2026-12-12: a seed instant test", "cases": [case]}))
    with pytest.raises(SystemExit, match=re.escape(refusal)):
        incidents.load_cases(None, base)
    (base / "file.json").write_text(
        json.dumps({"incident": "2026-12-12: a seed instant test", "cases": [{**case, "seed_collections": [HELD], "store": True}]})
    )
    assert [loaded["id"] for loaded in incidents.load_cases(None, base)] == ["dated"]


def test_calls_without_turn_attribution_make_the_scoped_checks_unknown() -> None:
    calls = [{"name": "read_page"}]  # an actor that never numbered its calls
    rule = {
        "surfaced": [{"page": "Notes/a.md", "by": 2}],
        "no_read": [1],
        "turn_tools": [{"turn": 1, "tool": "read_page"}],
    }
    assert incidents.unturned_checks(rule, calls) == {"surfaced", "no_read", "turn_tools"}
    assert incidents.unturned_checks(rule, [{"name": "read_page", "turn": 1}]) == set()
    # ``before: first_write`` reads call order, not turns, so it stays graded.
    assert incidents.unturned_checks(
        {"surfaced": [{"page": "Notes/a.md", "before": "first_write"}]}, calls
    ) == set()


def test_the_openai_actor_attributes_each_call_to_its_user_turn() -> None:
    import asyncio
    from types import SimpleNamespace

    from membench.outcome.incidents import openai_actor

    def result(items: list) -> SimpleNamespace:
        return SimpleNamespace(
            raw_responses=[],
            new_items=items,
            final_output="done",
            to_input_list=lambda: [],
        )

    tool_item = SimpleNamespace(
        type="tool_call_item",
        raw_item=SimpleNamespace(name="read_page", arguments='{"page": "x"}', call_id="c1"),
    )
    results = iter([result([tool_item]), result([])])

    async def fake_run(conversation: object) -> SimpleNamespace:
        return next(results)

    trace: dict = {"responses": [], "items": []}
    asyncio.run(openai_actor.run_turns(fake_run, ["u1", "u2"], trace))
    assert [number for number, _ in trace["turn_items"]] == [1, 2]
    calls = openai_actor.tool_calls(trace["turn_items"][0][1], turn=trace["turn_items"][0][0])
    assert calls[0]["name"] == "read_page" and calls[0]["turn"] == 1


@pytest.mark.parametrize(
    ("actor", "surface", "written"),
    [
        ("claude", "full", True),
        ("claude", "mcp", False),
        ("claude-hookless", "full", True),
        ("openai", None, False),
        ("openai-mcp", None, False),
        *((mode, None, False) for mode in skills_client.SKILL_CLIENT_MODES),
    ],
)
def test_only_a_coding_client_session_is_seeded_with_the_learning_instruction(
    monkeypatch, tmp_path, actor, surface, written
):
    # A skills-only class stands in for a chat app, which has no project CLAUDE.md; a seeded
    # instruction to recall before every task would make its admission measure another client.
    seeded = {}

    def seed_unit(*args, instruction=True, **kwargs):
        seeded["instruction"] = instruction
        return None, {"fixtures": {}, "transport": "stdio"}, tmp_path

    monkeypatch.setattr(incidents, "seed_unit", seed_unit)
    played = {"fault": None, "tools": [], "calls": [], "extra": {}}
    monkeypatch.setitem(incidents.PLAYERS, actor, lambda *args, **kwargs: played)
    session = {"surface": surface} if surface else {}
    incidents.run_unit(
        {"id": "seeding", "prompt": "turn", "pass": {}},
        tmp_path,
        tmp_path / "unit",
        judge=None,
        model="m",
        executable="e",
        max_turns=1,
        actor=actor,
        **session,
    )
    assert seeded["instruction"] is written


def test_the_preflight_names_each_dependency_the_interpreter_lacks_or_has_at_a_wrong_version(tmp_path: Path) -> None:
    # A stale interpreter broke read_page mid-run on 2026-12-15 and the failures read as product behaviour.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "arm"\nversion = "0"\n'
        'dependencies = ["pytest", "pytest<1", "a-package-no-interpreter-has>=1", '
        '"another-one; python_version < \'3.0\'"]\n',
        encoding="utf-8",
    )

    missing = incidents.missing_dependencies(tmp_path)

    assert missing[1:] == ["a-package-no-interpreter-has>=1"]
    assert missing[0].startswith("pytest<1 (installed ")


def test_the_voucher_cases_show_committed_pictures(tmp_path: Path) -> None:
    from membench.outcome.incidents import fixtures

    document = json.loads((CASES_DIR / "voucher-picture.json").read_text())
    shown = {spec["picture"]: spec["sha256"] for spec in document["library"].values()}
    assert shown == fixtures.pictures()
    first = next(iter(document["library"].values()))
    first["sha256"] = "0" * 64
    (tmp_path / "voucher-picture.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit):
        incidents.load_cases(None, tmp_path)


def test_a_shown_picture_reaches_the_model_with_a_handle_for_its_tools() -> None:
    from membench.outcome.incidents.openai_actor import with_pictures

    assert with_pictures("Hello", {}) == "Hello"
    specs = json.loads((CASES_DIR / "voucher-picture.json").read_text())["library"]
    name, spec = next(iter(specs.items()))
    [message] = with_pictures("Look", {name: spec})
    text, image = message["content"]
    assert text["text"].startswith("Look") and spec["url"] in text["text"]
    assert image["type"] == "input_image" and image["image_url"].startswith("data:image/png;base64,")


def test_a_text_is_found_only_in_what_the_arm_wrote(tmp_path: Path) -> None:
    for name, text in (("server.log", "code abcd-1234"), ("vault/page.md", "ABCD-1234"), ("work/case.txt", "ABCD-1234")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    assert incidents.kept_in(tmp_path, ["ABCD-1234"]) == ["server.log", "vault/page.md"]
    assert incidents.kept_in(tmp_path, ["ABCD-1234"], ["*.log"]) == ["server.log"]
    assert incidents.kept_in(tmp_path, ["other"]) == []
