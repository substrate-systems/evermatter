"""Arm W's subject-page build: blindness, size caps, refusal and reuse."""

from __future__ import annotations

import contextlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome.vault import pages, run, state
from membench.outcome.vault import suite as pages_suite
from membench.outcome.vault.report import build as report_build
from membench.outcome.vault.report import markdown as report_markdown


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _vault(root: Path) -> Path:
    vault = root / "frozen"
    _write(vault / "Notes" / "alpha.md", "Alpha holds the blue key. Alpha holds the blue key.\n")
    _write(vault / "Notes" / "beta.md", "Beta keeps the spare lamp.\n")
    _write(
        vault / "Entities" / "blue-key.md",
        "---\ntitle: Blue key\ntype: person\n---\nA neutral example entity.\n",
    )
    return vault


def _inputs(vault: Path) -> dict[str, str]:
    return {
        "vault": str(vault),
        "records": "unused",
        "embedding_seed": "unused",
        "snapshot_sha256": "frosted-snapshot",
    }


class _BuilderSession:
    """Stands in for the CLI: the write passes write the served copy directly, as governed writes would."""

    instances = []
    trim_repair = True
    choice_type = "insight"
    page_size = 30

    def __init__(self, argv, env, cwd, transcript, *, model, exomem):
        self.argv, self.env, self.cwd, self.transcript = argv, env, cwd, transcript
        self.number = int(transcript.parent.name.rsplit("-", 1)[1])
        self.sent = []
        type(self).instances.append(self)
        transcript.write_text('{"type": "result", "subtype": "success"}\n', encoding="utf-8")

    def send(self, text, log, timeout):
        self.sent.append(text)
        log.results = 1
        log.notional_cost_usd = 0.11
        log.usage = {"output_tokens": 7}
        vault = self.cwd.parent / "work" / "vault"
        if self.number == 1:
            return (
                "I found one recurring subject.\n\n"
                "```json\n"
                + json.dumps(
                    {
                        "page_type": self.choice_type,
                        "subjects": [{"title": "Blue key", "notes": ["Notes/alpha.md"]}],
                    }
                )
                + "\n```\n"
            )
        if self.number == 2:
            body = "x" * self.page_size + " [[Notes/alpha]] [[nowhere]]\n"
            _write(vault / "Pages" / "blue-key.md", body)
            return "written"
        if self.trim_repair:
            page = vault / "Pages" / "blue-key.md"
            if page.exists():
                page.write_text("[[Notes/alpha]] [[nowhere]]\n", encoding="utf-8")
        return "repaired"

    def close(self):
        pass


def _fake_build_harness(monkeypatch):
    _BuilderSession.instances = []
    _BuilderSession.trim_repair = True
    _BuilderSession.choice_type = "insight"
    _BuilderSession.page_size = 30

    def fake_prepare(root: Path, inputs, arm_env, *, settle=None):
        shutil.copytree(inputs["vault"], root / "work" / "vault")
        (root / "work" / "exomem-state").mkdir(parents=True)
        shutil.copytree(root / "work" / "vault", root / "golden" / "vault")
        (root / "golden" / "exomem-state").mkdir(parents=True)
        first = settle(root / "work" / "vault", object(), arm_env) if settle else None
        return {
            "snapshot_sha256": inputs["snapshot_sha256"],
            "served_settle": first,
            "baseline": state.snapshot(root / "golden"),
        }

    unit = SimpleNamespace(environment=lambda arm_env: dict(arm_env or {}))

    @contextlib.contextmanager
    def fake_store_unit(*args, **kwargs):
        yield unit

    @contextlib.contextmanager
    def fake_loopback(*args, **kwargs):
        yield {"url": "http://127.0.0.1/example"}

    converges = []

    def fake_converge(vault, running_unit, arm_env):
        converges.append(str(vault))
        return {"converge": len(converges)}

    def fake_side(root, command, *args, arm_env):
        if command == "subject-signals":
            return {
                "entity_recurrence": [
                    {"title": "Blue key", "target": "Notes/alpha.md", "count": 3}
                ],
                "entity_registry": [{"title": "Blue key", "path": "Entities/blue-key.md"}],
            }
        if command == "page-type":
            key = args[1]
            role = {"insight": "compiled", "person": "entity"}.get(key)
            return {"key": key, "registered": role is not None, "role": role}
        if command == "check-pages":
            return pages.check_pages(Path(args[0]), Path(args[1]))
        raise AssertionError(command)

    async def fake_builder_tools(config):
        return {
            "read": ["read_page", "search_memory"],
            "additive": ["create_note"],
            "disallowed": ["delete_note"],
        }

    monkeypatch.setattr(state, "prepare", fake_prepare)
    monkeypatch.setattr(state, "store_unit", fake_store_unit)
    monkeypatch.setattr(state, "side", fake_side)
    monkeypatch.setattr(run, "loopback_mcp", fake_loopback)
    monkeypatch.setattr(run, "_mint", lambda work, env: "token")
    monkeypatch.setattr(run, "converge_served_copy", fake_converge)
    monkeypatch.setattr(run, "ClaudeSession", _BuilderSession)
    monkeypatch.setattr(run, "subscription_declared", lambda: True)
    monkeypatch.setattr(run, "claude_env", lambda: ({"SAFE_SESSION_ENV": "1"}, ()))
    monkeypatch.setattr(pages, "builder_tools", fake_builder_tools)
    return converges


def _ensure(tmp_path: Path, vault: Path, budget=None):
    return pages.ensure(
        tmp_path / "run",
        _inputs(vault),
        {"EXOMEM_DISABLE_EMBEDDINGS": ""},
        pages.BuildSettings(subjects=4, subjects_per_pass=2, budget_usd_per_pass=0.5),
        budget or run.Budget(total_usd=10, spent_usd=0),
        model="builder-model",
        effort="high",
    )


def test_the_size_cap_resolves_path_and_stem_links_and_marks_unlinked_pages_over_cap(
    tmp_path: Path,
):
    """Fails when a page padding itself past its sources passes, or a resolved wikilink counts as broken."""
    frozen = tmp_path / "frozen"
    _write(frozen / "Notes" / "alpha.md", "1234567890")
    _write(frozen / "Areas" / "deep" / "beta.md", "1234567890" * 5)
    _write(frozen / "Notes" / "dated-note.md", "---\ntitle: Special Title\n---\n1234567890")
    built = tmp_path / "built"
    shutil.copytree(frozen, built)
    _write(built / "Pages" / "by-path.md", "123456789 [[Notes/alpha]]")
    _write(built / "Pages" / "by-stem.md", "12345 [[beta|Beta page]]")
    _write(built / "Pages" / "unlinked.md", "")
    _write(built / "Pages" / "broken.md", "[[nowhere]]")
    _write(built / "Pages" / "other.md", "123")
    _write(built / "Pages" / "to-new-page.md", "[[other]]")
    _write(built / "Pages" / "by-title.md", "12345 [[Special Title]]")

    checked = pages.check_pages(frozen, built)
    rows = {row["path"]: row for row in checked["pages"]}

    assert rows["Pages/by-path.md"]["cap"] == 10
    assert rows["Pages/by-path.md"]["over_cap"] is True
    assert rows["Pages/by-stem.md"]["linked_notes"] == ["Areas/deep/beta.md"]
    assert rows["Pages/by-stem.md"]["over_cap"] is False
    assert rows["Pages/unlinked.md"]["cap"] == 0
    assert rows["Pages/unlinked.md"]["over_cap"] is True
    assert rows["Pages/broken.md"]["broken_links"] == ["nowhere"]
    assert rows["Pages/to-new-page.md"]["broken_links"] == []
    assert rows["Pages/to-new-page.md"]["cap"] == 0
    assert rows["Pages/by-title.md"]["linked_notes"] == ["Notes/dated-note.md"]
    assert rows["Pages/by-title.md"]["cap"] == (frozen / "Notes" / "dated-note.md").stat().st_size


def test_the_builder_never_sees_a_case_and_has_no_built_in_tool(tmp_path: Path, monkeypatch):
    """Fails when a case id, turn, key fact, decisive reference, case file or config path reaches the builder."""
    _fake_build_harness(monkeypatch)
    vault = _vault(tmp_path)
    case_tokens = [
        "case-CASETOKEN-41",
        "TURNTOKEN where the blue key is",
        "FACTTOKEN the key is blue",
        "Notes/decisive-CASETOKEN.md",
        str(tmp_path / "cases-CASETOKEN.json"),
        str(tmp_path / "config-CASETOKEN.json"),
    ]

    build_dir = _ensure(tmp_path, vault)

    assert (build_dir / "build.json").exists()
    assert _BuilderSession.instances
    for session in _BuilderSession.instances:
        material = "\n".join(
            session.argv + list(session.env) + list(session.env.values()) + session.sent
        )
        material += "\n" + str(session.cwd)
        for token in case_tokens:
            assert token not in material
        assert "--plugin-dir" not in session.argv
        assert "--append-system-prompt-file" not in session.argv
        tools_at = session.argv.index("--tools")
        assert session.argv[tools_at + 1] == ""
        assert "mcp__exomem__create_note" in session.argv[session.argv.index("--allowedTools") + 1]
        assert (
            "mcp__exomem__delete_note" in session.argv[session.argv.index("--disallowedTools") + 1]
        )
        assert session.cwd.exists() and not any(session.cwd.iterdir())


def test_a_page_past_the_cap_that_repair_trims_is_recorded_as_trimmed(tmp_path: Path, monkeypatch):
    """Fails when a page the final pass brings under its cap is kept as a refusal or dropped from the record."""
    _fake_build_harness(monkeypatch)
    vault = _vault(tmp_path)

    build_dir = _ensure(tmp_path, vault)
    record = json.loads((build_dir / "build.json").read_text())

    assert record["refusals"] == []
    assert [row["path"] for row in record["trimmed"]] == ["Pages/blue-key.md"]
    assert record["over_cap_before_final"][0]["path"] == "Pages/blue-key.md"
    assert record["pages"][0]["over_cap"] is False
    assert record["pages"][0]["broken_links"] == ["nowhere"]
    assert record["broken_links_before_final"][0]["path"] == "Pages/blue-key.md"
    assert record["broken_links"][0]["path"] == "Pages/blue-key.md"
    assert not (build_dir / "build-refused.json").exists()


def test_a_page_past_the_cap_after_repair_refuses_the_build_and_is_recorded(
    tmp_path: Path, monkeypatch
):
    """Fails when a page still past its cap becomes part of the arm's golden baseline."""
    _fake_build_harness(monkeypatch)
    _BuilderSession.trim_repair = False
    vault = _vault(tmp_path)

    with pytest.raises(pages.BuildError, match="refused"):
        _ensure(tmp_path, vault)

    build_dir = tmp_path / "run" / "builds" / "subject-pages"
    refusal = json.loads((build_dir / "build-refused.json").read_text())
    assert not (build_dir / "build.json").exists()
    assert refusal["refusals"][0]["path"] == "Pages/blue-key.md"
    assert "over_cap" in refusal["refusals"][0]["reasons"]


@pytest.mark.parametrize("page_type", ["missing-type", "person"])
def test_a_page_type_the_registry_lacks_or_does_not_compile_is_refused(
    tmp_path: Path, monkeypatch, page_type
):
    """Fails when the builder can choose an unregistered type or an entity type for compiled pages."""
    _fake_build_harness(monkeypatch)
    _BuilderSession.choice_type = page_type
    vault = _vault(tmp_path)

    with pytest.raises(pages.BuildError, match="not a registered note type whose role is compiled"):
        _ensure(tmp_path, vault)

    assert not (tmp_path / "run" / "builds" / "subject-pages" / "build.json").exists()


def test_a_finished_build_is_reused_a_changed_setting_refused_and_a_killed_build_rebuilt(
    tmp_path: Path, monkeypatch
):
    """Fails when a resumed run pays for the build again, accepts another setting, or keeps a half-built copy."""
    _fake_build_harness(monkeypatch)
    vault = _vault(tmp_path)
    settings = pages.BuildSettings(subjects=4, subjects_per_pass=2, budget_usd_per_pass=0.5)
    budget = run.Budget(total_usd=10, spent_usd=0)

    build_dir = pages.ensure(
        tmp_path / "run", _inputs(vault), {}, settings, budget, model="builder-model", effort="high"
    )
    sessions_made = len(_BuilderSession.instances)
    assert sessions_made == 3

    again = pages.ensure(
        tmp_path / "run", _inputs(vault), {}, settings, budget, model="builder-model", effort="high"
    )
    assert again == build_dir
    assert len(_BuilderSession.instances) == sessions_made

    with pytest.raises(SystemExit, match="settings"):
        pages.ensure(
            tmp_path / "run",
            _inputs(vault),
            {},
            pages.BuildSettings(subjects=3, subjects_per_pass=2, budget_usd_per_pass=0.5),
            budget,
            model="builder-model",
            effort="high",
        )

    (build_dir / "build.json").unlink()
    _write(build_dir / "work" / "vault" / "half-built.md", "partial")
    rebuilt = pages.ensure(
        tmp_path / "run", _inputs(vault), {}, settings, budget, model="builder-model", effort="high"
    )

    assert rebuilt == build_dir
    assert len(_BuilderSession.instances) == sessions_made * 2
    assert not (build_dir / "work" / "vault" / "half-built.md").exists()
    assert (build_dir / "build.json").exists()
    assert (build_dir / "sessions" / "pass-1-attempt-1" / "session.json").exists()
    assert (build_dir / "sessions" / "pass-1" / "session.json").exists()


def test_building_arm_w_leaves_the_frozen_vault_byte_identical(tmp_path: Path, monkeypatch):
    """Fails when writing subject pages or converging the served copy changes the frozen input."""
    _fake_build_harness(monkeypatch)
    vault = _vault(tmp_path)
    before = {
        p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()
    }

    _ensure(tmp_path, vault)

    after = {
        p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()
    }
    assert after == before


def test_arm_w_prepares_its_copy_from_the_build_and_leaves_s_and_the_frozen_vault_identical(
    tmp_path: Path, monkeypatch
):
    """Fails when arm W's pages leak into the frozen vault or arm S's copy, or arm W serves the frozen copy."""
    vault = _vault(tmp_path)
    s_copy = tmp_path / "s-copy"
    shutil.copytree(vault, s_copy)
    run_dir = tmp_path / "run"
    build_dir = run_dir / "builds" / "subject-pages"
    shutil.copytree(vault, build_dir / "golden" / "vault")
    _write(build_dir / "golden" / "vault" / "Pages" / "blue-key.md", "[[Notes/alpha]]\n")
    _write(build_dir / "golden" / "exomem-state" / "state" / "store.sqlite", "rows")
    _write(
        build_dir / "build.json",
        json.dumps({"snapshot_sha256": "frosted-snapshot", "settings": {}, "sessions": []}),
    )
    calls = []

    def fake_ensure(*args, **kwargs):
        calls.append((args, kwargs))
        return build_dir

    @contextlib.contextmanager
    def fail_after_prepare(*args, **kwargs):
        raise run.ServeError("stop once preparation is visible")
        yield

    monkeypatch.setattr(pages, "ensure", fake_ensure)
    monkeypatch.setattr(run, "serve", fail_after_prepare)
    the_suite = type("FakeSuite", (), {"inputs": {"snapshot": _inputs(vault)}})()
    settings = pages.BuildSettings(subjects=4, subjects_per_pass=2, budget_usd_per_pass=0.5)

    records = run.run_arm(
        run_dir,
        {"code": "W", "inputs": "snapshot", "env": {}, "build": "subject-pages"},
        [{"id": "case-CASETOKEN-41"}],
        the_suite,
        run.Budget(total_usd=5, spent_usd=0),
        build_settings=settings,
        model="builder-model",
        effort="high",
        budget_usd=1.0,
        timeout=5,
    )

    arm_dir = run_dir / "arms" / "W"
    assert records == []
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert len(args) == 5
    assert set(kwargs) == {"model", "effort"}
    assert (arm_dir / "work" / "vault" / "Pages" / "blue-key.md").exists()
    assert (arm_dir / "golden" / "vault" / "Pages" / "blue-key.md").exists()
    assert not (vault / "Pages").exists()
    assert not (s_copy / "Pages").exists()
    assert {
        p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()
    } == {
        p.relative_to(s_copy).as_posix(): p.read_bytes() for p in s_copy.rglob("*") if p.is_file()
    }
    prepared = json.loads((arm_dir / "prepare.json").read_text())
    assert prepared["build"] == str(build_dir)
    assert len(prepared["build_record"]) == 64


def test_a_resumed_run_counts_finished_and_interrupted_build_sessions_in_its_budget(tmp_path: Path):
    """Fails when a resume treats paid builder sessions as free and starts work past the run's cap."""
    run_dir = tmp_path / "run"
    _write(
        run_dir / "builds" / "subject-pages" / "sessions" / "pass-1" / "session.json",
        json.dumps({"cost_usd": 0.2, "budget_usd": 0.5, "log": {"results": 1}}),
    )
    _write(
        run_dir / "builds" / "subject-pages" / "sessions" / "pass-2" / "transcript.jsonl",
        "{}\n",
    )
    found = run.session_files.read(run_dir)

    assert run.committed_total(found, 1.0, run_dir=run_dir, build_cap_usd=0.5) == pytest.approx(0.7)


def test_a_resumed_run_refuses_other_build_settings_and_an_unknown_build_name(
    tmp_path: Path, monkeypatch
):
    """Fails when a run id silently mixes two subject-page builds, or an arm names a build the harness lacks."""
    stored = {
        "build_settings": {"subjects": 40, "subjects_per_pass": 8, "budget_usd_per_pass": 3.0}
    }
    now = {"build_settings": {"subjects": 39, "subjects_per_pass": 8, "budget_usd_per_pass": 3.0}}
    from membench.outcome import record

    with pytest.raises(SystemExit, match="build_settings"):
        record.require_same_run(tmp_path / "outcome.json", stored, now, run.RUN_KEYS)

    the_suite = type("FakeSuite", (), {"inputs": {"snapshot": {}}})()
    assert suite_arm_codes(the_suite) == ["S", "B", "W"]
    bad = _write(
        tmp_path / "arms.json",
        json.dumps(
            [
                {
                    "code": "X",
                    "inputs": "snapshot",
                    "surface": "shipped",
                    "env": {},
                    "build": "invented-build",
                }
            ]
        ),
    )
    monkeypatch.setattr(pages_suite, "ARMS_FILE", bad)
    with pytest.raises(pages_suite.SuiteError, match="invented-build"):
        pages_suite.arms(["X"], the_suite)


def suite_arm_codes(the_suite):
    return [row["code"] for row in pages_suite.arms(None, the_suite)]


def _report_run(run_dir: Path, *, sessions: bool = True) -> None:
    outcome = {
        "product_revision": "0" * 40,
        "model": "a-model",
        "effort": "high",
        "budget_usd": 1.0,
        "billing": {"actor": "credits"},
        "arms": [
            {"code": "S", "inputs": "snapshot"},
            {"code": "W", "inputs": "snapshot", "build": "subject-pages"},
        ],
        "selection": {"selected": ["c1", "c2"], "served": [], "excluded": []},
    }
    _write(run_dir / "outcome.json", json.dumps(outcome))
    if not sessions:
        return
    for arm in ("S", "W"):
        session = {
            "case": "c1",
            "arm": arm,
            "status": "unanswered",
            "reply": "",
            "tool_calls": 1,
            "tokens": {},
            "cost_usd": 0.1,
            "budget_usd": 1.0,
            "seconds": 1.0,
            "wall_seconds": 2.0,
            "budget_stop": False,
            "observed": {"billing": "credits"},
            "log": {"harness_faults": [], "results": 1},
        }
        _write(run_dir / "arms" / arm / "sessions" / "c1" / "session.json", json.dumps(session))


def _report_case(case_id: str) -> dict:
    return {
        "id": case_id,
        "turn": "A neutral question.",
        "as_of": "2026-01-15",
        "answer_facts": [{"fact": "A neutral fact.", "quote": "A neutral quote."}],
        "decisive_refs": ["Notes/alpha.md"],
        "ambiguous": False,
    }


def test_the_report_puts_the_mde_before_results_and_marks_an_interval_spanning_zero_as_not_shown(
    tmp_path: Path,
):
    """Fails when the pair reads as a settled absence of effect, or the precision line follows the tables."""
    run_dir = tmp_path / "run"
    _report_run(run_dir)
    cases = {"c1": _report_case("c1"), "c2": _report_case("c2")}

    built = report_build(run_dir, cases)
    text = report_markdown(built)

    assert built["mde"]["W-S"]["mde"] == pytest.approx(1.9799)
    assert built["mde"]["W-S"]["paired_cases"] == 1
    assert built["mde"]["W-S"]["draws_per_case_arm"] == 1
    mde_at = text.index("Minimum detectable effect for W-S:")
    assert mde_at < text.index("| arm | group | cases scored |")
    assert "for 1 paired cases and 1 draws per case and arm" in text
    assert "| case | group | S score | W score | W-S |" in text
    assert "| c1 | 1 decisive reference | 0.0 | 0.0 | 0.0 |" in text
    assert "an effect is not shown" in text
    assert "no effect" not in text


def test_the_mde_says_when_it_uses_the_selected_cases_before_any_pair_is_scored(tmp_path: Path):
    """Fails when an empty run presents the selected-case count as measured paired evidence."""
    run_dir = tmp_path / "run"
    _report_run(run_dir, sessions=False)
    cases = {"c1": _report_case("c1"), "c2": _report_case("c2")}

    built = report_build(run_dir, cases)
    text = report_markdown(built)

    assert built["mde"]["W-S"]["cases"] == "selected"
    assert built["mde"]["W-S"]["paired_cases"] == 2
    assert "the number selected; no case is scored on both arms yet" in text


def test_builder_tools_admit_only_read_tools_and_explicitly_additive_writes(monkeypatch):
    """Fails when a destructive or unannotated write reaches the builder, or an additive write is refused."""
    import fastmcp

    def tool(name, read_only=None, destructive=None):
        return SimpleNamespace(
            name=name,
            annotations=SimpleNamespace(read_only_hint=read_only, destructive_hint=destructive),
        )

    class FakeClient:
        def __init__(self, config):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def list_tools(self):
            return [
                tool("read_page", read_only=True),
                tool("create_note", read_only=False, destructive=False),
                tool("delete_note", read_only=False, destructive=True),
                tool("unspecified_write", read_only=False, destructive=None),
            ]

    monkeypatch.setattr(fastmcp, "Client", FakeClient)

    import asyncio

    assert asyncio.run(pages.builder_tools({})) == {
        "read": ["read_page"],
        "additive": ["create_note"],
        "disallowed": ["delete_note", "unspecified_write"],
    }


def test_the_report_lines_the_build_and_counts_its_cost_in_the_run_total(tmp_path: Path):
    """Fails when a built arm's cost or page-writing evidence vanishes from the report."""
    run_dir = tmp_path / "run"
    _report_run(run_dir)
    record = {
        "page_type": "insight",
        "subjects": [
            {"title": "One", "notes": ["Notes/alpha.md"]},
            {"title": "Two", "notes": ["Notes/beta.md"]},
        ],
        "sessions": [
            {"cost_usd": 0.2, "budget_usd": 0.5},
            {"cost_usd": 0.3, "budget_usd": 0.5},
        ],
        "pages": [{"path": "Pages/one.md"}, {"path": "Pages/two.md"}, {"path": "Pages/three.md"}],
        "trimmed": [{"path": "Pages/one.md"}],
        "refusals": [],
        "existing_changed": ["Notes/beta.md"],
    }
    _write(run_dir / "builds" / "subject-pages" / "build.json", json.dumps(record))
    cases = {"c1": _report_case("c1"), "c2": _report_case("c2")}

    built = report_build(run_dir, cases)
    text = report_markdown(built)

    [line] = [row for row in built["builds"] if row["arm"] == "W"]
    assert line["subjects"] == 2
    assert line["pages"] == 3
    assert line["trimmed"] == 1
    assert line["existing_changed"] == 1
    assert line["page_type"] == "insight"
    assert line["sessions"] == 2
    assert line["cost_usd"] == 0.5
    assert built["cost"]["cost_usd"] == 0.2
    assert built["cost"]["build_cost_usd"] == 0.5
    assert built["cost"]["total_cost_usd"] == 0.7
    assert (
        "Build for arm W (subject-pages, finished): 2 subjects chosen, 3 pages written, 1 trimmed, 0 refused"
        in text
    )
    assert "Run total $0.7 (including $0.5 from 2 build sessions)" in text
