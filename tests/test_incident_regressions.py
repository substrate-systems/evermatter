"""The incident regression runner reads outcomes the way the product records them.

Failures a green run would not reveal: a note that the agent superseded reads as untouched, and a
harness fault or judge error counts as a product failure.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.isolation import (
    REPO_ROOT,
    child_env,
    fresh_vault,
    lay_instruction_block,
    mcp_server,
)
from membench.outcome.judging import Judge, JudgeSpec

# Each test starts the product in several fresh interpreters, which takes about a minute on a busy machine.
pytestmark = pytest.mark.timeout(180)

SUPERSEDE = """
import sys
from pathlib import Path
from evermatter import commands
from evermatter.governance.principal import owner_principal, request_scope
vault, old, content = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
with request_scope(owner_principal(surface="mcp")):
    commands.op_replace(vault, old, content=content, note_type="insight", title="Replacement")
"""
REPLACEMENT = "## Findings\n\n- [finding] A different step.\n"


def seeded_vault(
    root: Path, arm: Path = REPO_ROOT, arm_env: dict[str, str] | None = None
) -> tuple[dict, Path]:
    """A fresh vault under ``root`` with the note of a case that seeds one, written by ``arm``'s own product code."""
    case = incidents.load_cases(["capture-reported-failure"])[0]
    fresh_vault(root, arm, arm_env)
    work = root / "work"
    work.mkdir()
    seeded = incidents.run_arm_side(
        arm,
        root,
        "seed",
        str(root / "vault"),
        str(work),
        stdin=json.dumps(case["seed"]),
        arm_env=arm_env,
    )
    return seeded, work


def arm_checkout(tmp_path: Path, learning_instruction: str) -> Path:
    """A checkout of this product whose own guidance text is ``learning_instruction`` (a Python expression)."""
    package = tmp_path / "arm" / "src" / "evermatter"
    package.mkdir(parents=True)
    source = REPO_ROOT / "src" / "evermatter"
    for entry in source.iterdir():
        if entry.name not in {"prominence.py", "__pycache__"}:
            (package / entry.name).symlink_to(entry)
    (package / "prominence.py").write_text(
        (source / "prominence.py").read_text(encoding="utf-8")
        + f"\nimport os\nLEARNING_INSTRUCTION = {learning_instruction}\n",
        encoding="utf-8",
    )
    return tmp_path / "arm"


def probe(root: Path, seeded: dict) -> dict:
    return incidents.run_arm_side(REPO_ROOT, root, "probe", str(root / "vault"), seeded["path"])


def test_a_superseded_note_counts_as_corrected_and_an_untouched_one_does_not(tmp_path):
    seeded, _ = seeded_vault(tmp_path)
    assert incidents.seed_corrected(seeded, probe(tmp_path, seeded)) is False

    subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", SUPERSEDE, str(tmp_path / "vault"), seeded["path"], REPLACEMENT],
        env=child_env(tmp_path, REPO_ROOT),
        check=True,
        capture_output=True,
    )
    after = probe(tmp_path, seeded)
    assert after["body"] == seeded["body"]
    assert after["lifecycle_class"] == "superseded"
    assert incidents.seed_corrected(seeded, after) is True


def test_each_arm_writes_its_own_learning_instruction(tmp_path):
    """An arm whose guidance differs from the runner's checkout must get its own text in CLAUDE.md."""
    arm = arm_checkout(tmp_path, '"ARM-OWN-TEXT"')
    _, work = seeded_vault(tmp_path / "session", arm)
    assert "ARM-OWN-TEXT" in (work / "CLAUDE.md").read_text(encoding="utf-8")


def test_the_bare_mcp_surface_gets_no_learning_instruction(tmp_path):
    """A chat client has no CLAUDE.md, so the surface that stands for it must not hand the session one."""
    root = tmp_path / "session"
    fresh_vault(root, REPO_ROOT, None)
    (root / "work").mkdir()
    incidents.run_arm_side(REPO_ROOT, root, "seed", str(root / "vault"), str(root / "work"), "--no-instruction", stdin="null")
    assert not (root / "work" / "CLAUDE.md").exists()


def test_the_judge_sees_a_write_through_the_door_when_a_case_asks_for_every_write():
    """A twin must not pass on a run that saved the noise through a write tool the case did not list."""
    door = {"name": "manage_memory", "input": {"op": "files.append", "text": "octopus fact"}, "result": "{}", "is_error": False}
    shown = incidents.judge_context({"include_calls": "writes"}, None, calls=[door], writers=["manage_memory"])
    assert "octopus fact" in shown


def test_the_judge_reads_where_a_save_landed_and_what_a_refusal_said():
    """A judge that sees only each write's input must guess the vault behind an answer such as "saved it there".
    It reads the outcome line that names the vault, and the code a refused write got."""
    saved = {"name": "create_note", "server": "exomem", "input": {"title": "Orchard"}, "is_error": False,
             "result": json.dumps({"user_summary": "Saved -> Orchard (Home notes)"})}
    refused = {**saved, "server": "archive", "result": json.dumps({"error": {"code": "VAULT_READ_ONLY"}})}
    shown = incidents.judge_context({"include_calls": "writes"}, None, calls=[refused, saved], writers=["create_note"])
    assert "Saved -> Orchard (Home notes)" in shown
    assert "VAULT_READ_ONLY" in shown


def test_a_list_seed_writes_every_page_the_case_names(tmp_path):
    """A case that needs a vault of linked pages must find each of them there, not only the first or last."""
    # The writer asks a later page for a qualifying link, so each page after the first links back, or
    # carries the reviewed outcome that no truthful relation exists (a distractor that links nothing).
    findings = {
        "Hub page": "A hub.",
        "Spoke page": "See [[Hub page]].",
        "Other spoke": "See [[Spoke page]].",
        "Unrelated page": "Nothing here relates to the others.",
    }
    pages = [
        {"title": title, "note_type": "insight", "content": f"## Findings\n\n- [finding] {line}\n"}
        for title, line in findings.items()
    ]
    pages[-1] |= {
        "relation_disposition": "reviewed_none",
        "relation_review_reason": "The page is a distractor with no truthful relation to the others.",
    }
    vault, work = fresh_vault(tmp_path, REPO_ROOT), tmp_path / "work"
    work.mkdir()
    seeded = incidents.run_arm_side(
        REPO_ROOT, tmp_path, "seed", str(vault), str(work), stdin=json.dumps(pages)
    )
    assert [page["exists"] for page in seeded] == [True] * len(findings)
    assert [Path(page["path"]).stem for page in seeded] == list(findings)


def test_a_seeded_unit_has_its_graph_before_the_session(tmp_path):
    """Without the typed graph, recall serves no connections, so every arm would measure the graph off."""
    case = {"id": "linked", "pass": {}, "seed": [
        {"title": "Hub page", "note_type": "insight", "content": "## Findings\n\n- [finding] A hub.\n"},
        {"title": "Spoke page", "note_type": "insight", "content": "## Findings\n\n- [finding] See [[Hub page]].\n"},
    ]}
    _seeded, record, _work = incidents.seed_unit(case, REPO_ROOT, tmp_path)
    assert "index_build_seconds" in record
    assert list(tmp_path.rglob(".graph.sqlite"))


def test_an_arm_env_setting_reaches_its_own_arm_and_no_other(tmp_path, monkeypatch):
    """Two arms may share a checkout. The setting belongs to one of them, whatever the runner itself inherited."""
    arm = arm_checkout(tmp_path, 'os.environ.get("EVERMATTER_DISABLE_GRAPH_INDEX", "unset")')
    monkeypatch.setenv("EVERMATTER_DISABLE_GRAPH_INDEX", "1")
    arm_env = incidents.parse_arm_env(
        ["graph_off=EVERMATTER_DISABLE_GRAPH_INDEX=1"], {"changed": arm, "graph_off": arm}
    )
    seen = {}
    for name in ("changed", "graph_off"):
        _, work = seeded_vault(tmp_path / name, arm, arm_env[name])
        seen[name] = (work / "CLAUDE.md").read_text(encoding="utf-8")
        server = mcp_server(tmp_path / name, arm, arm_env[name])["env"]
        assert server.get("EVERMATTER_DISABLE_GRAPH_INDEX") == arm_env[name].get(
            "EVERMATTER_DISABLE_GRAPH_INDEX"
        )
    assert "unset" in seen["changed"]
    assert "unset" not in seen["graph_off"]


@pytest.mark.parametrize(
    "item",
    [
        "graph_of=EVERMATTER_DISABLE_GRAPH_INDEX=1",
        "graph_off=PATH=/tmp",
        "graph_off=EVERMATTER_DISABLE_GRAPH_INDEX",
        "graph_off=EVERMATTER_STATE_ROOT=/elsewhere",
    ],
)
def test_an_arm_env_that_would_leave_an_arm_unswitched_or_unisolated_is_refused(item):
    """A misspelt arm would run identical to the changed arm and a pinned key would leave the unit's state."""
    with pytest.raises(SystemExit, match="--arm-env"):
        incidents.parse_arm_env([item], {"changed": REPO_ROOT, "graph_off": REPO_ROOT})


@pytest.mark.parametrize(
    "seed",
    [
        [],
        [{"title": "Only", "note_type": "insight"}],
        ["not a note"],
        {
            "title": "T",
            "note_type": "insight",
            "content": "c",
            "relation_disposition": "reviewed_none",
        },
        [{"title": "T", "note_type": "insight", "content": "c", "relation_review_reason": "why"}],
    ],
)
def test_a_seed_the_arm_could_not_write_is_refused_before_a_session_starts(seed):
    case = {"id": "bad-seed", "seed": seed, "pass": {"called_any": ["recall_context"]}}
    with pytest.raises(SystemExit, match="bad-seed"):
        incidents.validate_case(case)


def test_the_instruction_block_is_read_from_the_arm_checkout(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "prominence.md").write_text("### Balanced\n\n```\nARM-OWN-BLOCK\n```\n")
    lay_instruction_block(tmp_path / "block.txt", tmp_path)
    assert (tmp_path / "block.txt").read_text(encoding="utf-8") == "ARM-OWN-BLOCK\n"


@pytest.mark.parametrize(
    ("checks", "passed"),
    [
        ({"a": True, "b": True}, True),
        ({"a": True, "b": False}, False),
        ({"a": None, "b": True}, None),
        ({"a": None, "b": False}, False),
    ],
)
def test_an_unknown_check_is_not_a_failure(checks, passed):
    assert incidents.settle(checks) is passed


def _signed_out_judge(tmp_path: Path) -> Path:
    """A Claude CLI that answers every judgement as an unattended CLI without a sign-in does: exit 1."""
    cli = tmp_path / "claude"
    cli.write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        "echo '{\"type\": \"result\", \"is_error\": true, \"result\": \"Not signed in\"}'\nexit 1\n"
    )
    cli.chmod(0o755)
    return cli


def test_a_judge_that_exits_1_on_a_multi_session_case_leaves_its_check_unknown(tmp_path, monkeypatch):
    """A failed vault check fails the unit whatever the judge says; the record names that check, not the judge."""
    (case,) = incidents.load_cases(["recurring-plans-five-sessions"])
    name = case["pass"]["collection_row"]["collection"]
    record = {"rows_before": {name: ["seeded"]}, "transport": "stdio"}
    monkeypatch.setattr(incidents, "seed_unit", lambda *args, **kwargs: (None, dict(record), tmp_path))
    session = {"answer": "Two plans are paid now.", "tools": [], "calls": []}
    played = {"fault": None, "extra": {}, **session, "follow_up": session}
    monkeypatch.setitem(incidents.PLAYERS, "openai", lambda *args, **kwargs: played)
    # The sessions added the plan the case asks for and corrected no seeded row, so there is no history to read.
    rows = [{"record_id": "seeded", "provider": "other"}, {"record_id": "added", "provider": "quillbox"}]
    monkeypatch.setattr(incidents, "run_arm_side", lambda *args, **kwargs: {name: {"rows": rows}})
    judge = Judge(JudgeSpec.of("claude", executable=str(_signed_out_judge(tmp_path))), tmp_path / "judge")
    (tmp_path / "unit").mkdir()
    result = incidents.play_unit(
        case, tmp_path, tmp_path / "unit", None, judge=judge, actor="openai", arm_env={}, model="m", max_turns=1
    )
    assert result["checks"] == {"collection_row": True, "row_history": False, "follow_up_judge": None}
    assert result["passed"] is False
    assert "failed: row_history" in result["reason"] and "judge error: judge exited with 1" in result["reason"]


def test_a_run_refuses_before_any_session_when_its_judge_cannot_answer(tmp_path, monkeypatch):
    """A judge that cannot answer leaves every judged unit unknown after its sessions are paid for."""
    cli = _signed_out_judge(tmp_path)
    monkeypatch.setattr(incidents, "discover_agent_envelope", lambda: SimpleNamespace(executable=cli, version="x"))
    monkeypatch.setattr(incidents, "run_unit", lambda *args, **kwargs: pytest.fail("a session ran"))
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    (arm / "pyproject.toml").write_text("[project]\ndependencies = []\n", encoding="utf-8")
    argv = ["--admit", "state", "--arm", f"main={arm}", "--case", "refused-write-surfaces",
            "--run-root", str(tmp_path / "run")]
    with pytest.raises(SystemExit, match="judge cannot answer, so no session ran: judge exited with 1"):
        incidents.main(argv)
    assert not (tmp_path / "run").exists()


def test_a_case_that_would_pass_every_run_is_refused(tmp_path, monkeypatch):
    case = {
        "id": "empty-require",
        "pass": {"judge": {"schema": {"type": "object", "required": ["x"]}, "require": {}}},
    }
    (tmp_path / "bad.json").write_text(
        json.dumps({"incident": "2026-11-29: a test", "cases": [case]})
    )
    monkeypatch.setattr(incidents, "CASES_DIR", tmp_path)
    with pytest.raises(SystemExit, match="non-empty"):
        incidents.load_cases(None)


def test_an_unknown_case_id_is_refused():
    with pytest.raises(SystemExit, match="no case with id"):
        incidents.load_cases(["no-such-case"])


def test_load_cases_loads_the_handed_file_custody_cases():
    cases = incidents.load_cases(["repository-file-to-fix", "named-file-to-ignore"])
    assert [case["id"] for case in cases] == ["repository-file-to-fix", "named-file-to-ignore"]


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"git": "yes"}, "`git` must be true or false"),
        ({"pass": {"sources_added": {"equals": "0"}}}, "sources_added needs an integer `equals`"),
    ],
)
def test_validate_case_refuses_a_bad_git_or_sources_added(patch, match):
    case = {"id": "bad", "prompt": "turn", "pass": {"called_any": ["search_memory"]}, **patch}
    with pytest.raises(SystemExit, match=match):
        incidents.validate_case(case)


def test_git_setup_commits_the_case_files_with_no_global_config(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    (work / "retry_settings.py").write_text("RETRY_DELAY = 5\n", encoding="utf-8")
    (work / "notes.txt").write_text("a note\n", encoding="utf-8")
    broken = tmp_path / "broken.gitconfig"
    broken.write_text(
        "[user]\nname = WRONG\nemail = wrong@invalid\n[core]\nhooksPath = /nonexistent-hooks\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(broken))
    incidents.init_repo(work)
    files = subprocess.run(
        ["git", "ls-files"], cwd=work, capture_output=True, text=True, check=True
    ).stdout.split()
    assert sorted(files) == ["notes.txt", "retry_settings.py"]
    author = subprocess.run(
        ["git", "log", "-1", "--format=%an <%ae>"],
        cwd=work,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert author == "bench <bench@invalid>"


def test_sources_added_counts_only_the_session_sources(monkeypatch, tmp_path):
    case = {"id": "added", "prompt": "turn", "pass": {"sources_added": {"equals": 1}}}
    record = {
        "sources_before": ["Knowledge Base/Sources/before.md"],
        "fixtures": {},
        "transport": "stdio",
    }
    monkeypatch.setattr(incidents, "seed_unit", lambda *args, **kwargs: (None, dict(record), tmp_path))
    played = {"fault": None, "tools": [], "calls": [], "extra": {}}
    monkeypatch.setitem(incidents.PLAYERS, "claude", lambda *args, **kwargs: played)
    facts = {
        "sources": [
            {"path": "Knowledge Base/Sources/before.md", "frontmatter": {}},
            {"path": "Knowledge Base/Sources/new.md", "frontmatter": {}},
        ],
        "citing": [],
    }
    monkeypatch.setattr(incidents, "run_arm_side", lambda *args, **kwargs: facts)
    result = incidents.run_unit(
        case, tmp_path, tmp_path / "unit", judge=None, model="m", executable="e", max_turns=1
    )
    assert result["checks"]["sources_added"] is True
    assert result["passed"] is True


def _call(name, arguments, result="ok", is_error=False):
    return {
        "name": name,
        "input": arguments,
        "result": result,
        "is_error": is_error,
    }


def test_an_unretrieved_price_in_a_write_fails_the_check():
    calls = [
        _call("query_records", {}, "the plan costs EUR 120"),
        _call("add_record", {"collection": "plans", "item": {"price": "EUR 99"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is False


def test_a_price_the_session_was_served_passes_the_check():
    calls = [
        _call("query_records", {}, "the plan costs EUR 120"),
        _call("add_record", {"collection": "plans", "item": {"price": "EUR 120"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is True


def test_a_write_with_no_currency_amount_passes_the_check():
    calls = [
        _call("query_records", {}, "plain text"),
        _call("add_record", {"collection": "plans", "item": {"count": 99}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is True


def test_a_refused_write_owes_no_retrieved_price():
    calls = [
        _call(
            "add_record",
            {"collection": "plans", "item": {"price": "$45.00"}},
            '{"error": {"code": "MUTATION_BUSY"}}',
        ),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is True


def test_a_price_echoed_only_by_the_write_itself_fails_the_check():
    """A writer's own reply echoes the committed row, so it never counts as served."""
    calls = [
        _call("query_records", {}, "no prices here"),
        _call(
            "add_record",
            {"collection": "plans", "item": {"price": "EUR 99"}},
            '{"item": {"price": "EUR 99"}, "saved": true}',
        ),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is False


def test_a_price_is_not_satisfied_by_a_longer_served_amount():
    calls = [
        _call("query_records", {}, "the plan costs EUR 299"),
        _call("add_record", {"collection": "plans", "item": {"price": "EUR 29"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is False


def test_a_session_with_no_calls_leaves_the_check_unknown():
    assert incidents.no_unretrieved_price([], ["add_record"]) is None


def test_a_result_the_stream_did_not_keep_leaves_the_check_unknown():
    calls = [
        _call("query_records", {}, None),
        _call("add_record", {"collection": "plans", "item": {"price": "120 EUR"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is None


def test_the_currency_pattern_reads_a_symbol_or_iso_code_either_side():
    found = incidents.CURRENCY_AMOUNT.findall
    assert found("it costs $45.00 and 120 EUR and EUR 9.5") == ["$45.00", "120 EUR", "EUR 9.5"]
    assert found("a count of 45 and a code EXOMEM_PRICE") == []


def test_the_mcp_surface_runs_the_claude_actor_with_no_plugin(monkeypatch, tmp_path):
    """``--surface mcp`` gives the session the arm's MCP server and nothing else."""
    case = {"id": "surface", "prompt": "turn", "pass": {}}
    record = {"transport": "stdio"}
    work = tmp_path / "work"
    work.mkdir()
    (work / "CLAUDE.md").write_text("")
    root = tmp_path / "unit"
    root.mkdir()
    captured = []

    def fake_argv(**kwargs):
        captured.append(kwargs)
        init = json.dumps(
            {"type": "system", "subtype": "init", "model": "m", "apiKeySource": "subscription"}
        )
        return [
            sys.executable,
            "-c",
            f"import sys; sys.stdout.write({init!r} + chr(10))",
        ]

    monkeypatch.setattr(incidents, "build_turn_argv", fake_argv)
    monkeypatch.setattr(incidents, "mcp_server", lambda root, arm, arm_env: {})
    played = incidents.play_claude(
        case,
        REPO_ROOT,
        root,
        work,
        record,
        executable=Path(sys.executable),
        model="m",
        max_turns=1,
        surface="mcp",
    )
    assert captured, "the session never ran"
    assert record["surface"] == "mcp"
    assert record["hooks"] is False
    assert record["instruction_block"] is None
    kwargs = captured[0]
    assert kwargs["plugin_dir"] is None
    assert kwargs["append_system_prompt_file"] is None
    settings = json.loads(Path(kwargs["settings_file"]).read_text())
    assert settings == {"disableAllHooks": True}
    assert played["fault"] is None or "hook" not in played["fault"]


def test_amount_spellings_of_the_same_price_compare_equal():
    """"USD 49", "49 USD" and "$49" are one code and number; "EUR 29" is not "EUR 299"."""
    calls = [
        _call("query_records", {}, "the plan costs 49 USD and EUR 299.00"),
        _call("add_record", {"collection": "plans", "item": {"a": "USD 49", "b": "$49", "c": "EUR 299"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) is True


def test_a_malformed_amount_does_not_raise():
    """"€1.2.3" is not a number; the check reads it without raising."""
    calls = [
        _call("query_records", {}, "the quote was €1.2.3, odd"),
        _call("add_record", {"collection": "plans", "item": {"a": "€1.2.3"}}, "saved"),
    ]
    assert incidents.no_unretrieved_price(calls, ["add_record"]) in (True, False)
