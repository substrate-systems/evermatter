"""The replay set's client classes, read checks and admission record.

No real model and no real server where one is not needed: the server child's arguments are
captured at ``Popen``, as the other incident harness tests fake their inputs.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path

import pytest
from membench import skills_client
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import admission
from membench.outcome.incidents import server as server_module
from membench.outcome.isolation import REPO_ROOT, fresh_vault, mcp_server

CASES_DIR = Path(__file__).parent.parent / "benchmarks/membench/outcome/incidents/cases"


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


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    base = _cases_dir(tmp_path)
    document = json.loads((base / "file.json").read_text())
    document["cases"][0]["judge"] = {"require": {"ok": True}}
    (base / "file.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="unknown keys"):
        incidents.load_cases(None, base)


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


def test_a_line_without_counts_is_the_committed_shape(tmp_path: Path) -> None:
    # Measured run counts stay out of the public record: the line states the kind, and the run root keeps the counts.
    record = tmp_path / "admissions.jsonl"
    line = _line("regression", run_id="r", results_sha256="s", arms={"main": {"commit": "abc", "dirty": False}})
    record.write_text(json.dumps(line) + "\n")
    assert admission.load_admissions(record, {"c"}) == [line]


def test_an_admit_run_prints_a_line_without_counts_only_when_its_counts_meet_the_rule() -> None:
    case = {"id": "c", "digest": "d"}
    state = {"main": {"commit": "abc", "dirty": False}}
    fields = {"client": "claude", "model": "m", "repeats": 3, "run_id": "r", "results_sha256": "s", "kind": "regression"}
    met, refused = admission.admit(case, state, {("c", "main"): Counter({True: 2, False: 1})}, {"c"}, {}, **fields)
    assert refused is None
    assert met["arms"] == state
    missed, problem = admission.admit(case, state, {("c", "main"): Counter({True: 1, False: 2})}, {"c"}, {}, **fields)
    assert missed is None
    assert problem and "needs two of three" in problem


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
    line = next(line for line in lines if line["run"] == "admission" and line.get("client") == "deferred-skill")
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


def test_the_committed_record_admits_every_case() -> None:
    cases = incidents.load_cases(None)
    digests = admission.admitted_digests(
        admission.load_admissions(case_ids={case["id"] for case in cases})
    )
    unadmitted = [case["id"] for case in cases if case["digest"] not in digests]
    assert not unadmitted, f"cases with no admission line: {unadmitted}"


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


# Seeding and querying every distinct seed stack through the arm outlasts the default timeout.
@pytest.mark.timeout(240)
def test_every_seeded_collection_answers_the_records_query(tmp_path: Path) -> None:
    # A seed collection whose audit head disagrees with its rows is refused by the arm, and a
    # unit fails on the seed instead of the mechanism. Lay each distinct layer stack the cases
    # use and query every collection the seed laid, once per stack.
    stacks = {
        tuple(path.name for path in case["seed_dirs"])
        for case in incidents.load_cases(None)
        if case.get("seed_dirs")
    }
    for index, stack in enumerate(sorted(stacks)):
        root = tmp_path / f"stack-{index}"
        root.mkdir()
        vault = fresh_vault(root, REPO_ROOT)
        for layer in stack:
            incidents.run_arm_side(
                REPO_ROOT, root, "seed_dir", str(vault), str(CASES_DIR / "seeds" / layer)
            )
        listed = incidents.run_arm_side(REPO_ROOT, root, "collections", str(vault))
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
