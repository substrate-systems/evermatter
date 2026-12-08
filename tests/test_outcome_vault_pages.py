"""Arm W's frozen subject-page input: build checks, cap enforcement, pairing and blindness."""

from __future__ import annotations

import contextlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome import workspace
from membench.outcome.vault import __main__ as vault_main
from membench.outcome.vault import compare, pages, run, state
from membench.outcome.vault.report import build as report_build
from membench.outcome.vault.report import markdown as report_markdown


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _vault(root: Path) -> Path:
    vault = root / "frozen"
    _write(vault / "Notes" / "alpha.md", "Alpha holds the blue key. " * 8)
    _write(vault / "Notes" / "beta.md", "Beta keeps the spare lamp. " * 8)
    return vault


def _inputs(vault: Path) -> dict[str, str]:
    return {
        "vault": str(vault),
        "records": "unused",
        "embedding_seed": "unused",
        "snapshot_sha256": "frosted-snapshot",
    }


class _BuilderSession:
    instances = []
    write_plan = None
    choose_subjects = None
    modify_existing = False
    repair = True

    def __init__(self, argv, env, cwd, transcript, *, model, exomem):
        self.argv, self.env, self.cwd, self.transcript = argv, env, cwd, transcript
        self.number = int(transcript.parent.name.rsplit("-", 1)[1])
        self.sent = []
        self.mcp_config = (transcript.parent.parent.parent / "mcp-builder.json").read_text()
        type(self).instances.append(self)
        transcript.write_text('{"type": "result", "subtype": "success"}\n', encoding="utf-8")

    def send(self, text, log, timeout):
        self.sent.append(text)
        log.results = 1
        log.notional_cost_usd = 0.11
        log.usage = {"output_tokens": 7}
        vault = self.cwd.parent / "work" / "vault"
        if self.number == 1:
            subjects = self.choose_subjects or [{"title": "Blue key", "notes": ["Notes/alpha.md"]}]
            return (
                "```json\n" + json.dumps({"page_type": "insight", "subjects": subjects}) + "\n```\n"
            )
        if self.number == 2:
            if self.modify_existing:
                with (vault / "Notes" / "alpha.md").open("a", encoding="utf-8") as handle:
                    handle.write("builder changed this")
            plan = self.write_plan or {
                "Pages/blue-key.md": "small [[Notes/alpha]]\n",
            }
            for relative, body in plan.items():
                _write(vault / relative, body)
            rows_file = self.cwd.parent / "work" / "exomem-state" / "store-rows.json"
            rows = json.loads(rows_file.read_text())
            rows["pages"].extend(plan)
            rows_file.write_text(json.dumps(rows), encoding="utf-8")
            return "written"
        if self.repair:
            for page in (vault / "Pages").glob("*.md"):
                page.write_text(
                    page.read_text(encoding="utf-8").replace("[[nowhere]]", "[[Notes/beta]]"),
                    encoding="utf-8",
                )
        return "repaired"

    def close(self):
        pass


def _fake_build_harness(monkeypatch, *, real_env: bool = False):
    _BuilderSession.instances = []
    _BuilderSession.write_plan = None
    _BuilderSession.choose_subjects = None
    _BuilderSession.modify_existing = False
    _BuilderSession.repair = True

    def fake_prepare(root: Path, inputs, arm_env, *, settle=None):
        shutil.copytree(inputs["vault"], root / "work" / "vault")
        (root / "work" / "exomem-state").mkdir(parents=True)
        _write(root / "work" / "exomem-state" / "store-rows.json", json.dumps({"pages": []}))
        shutil.copytree(root / "work" / "vault", root / "golden" / "vault")
        shutil.copytree(root / "work" / "exomem-state", root / "golden" / "exomem-state")
        first = settle(root / "work" / "vault", object(), arm_env) if settle else None
        return {
            "snapshot_sha256": inputs["snapshot_sha256"],
            "served_settle": first,
            "baseline": state.snapshot(root / "golden"),
        }

    class FakeUnit:
        def __init__(self):
            self.active = False
            self.operator = "operator-token"

        def environment(self, arm_env):
            return dict(arm_env or {})

    unit = FakeUnit()

    @contextlib.contextmanager
    def fake_store_unit(*args, **kwargs):
        unit.active = True
        try:
            yield unit
        finally:
            unit.active = False

    @contextlib.contextmanager
    def fake_loopback(*args, **kwargs):
        yield {"url": "http://127.0.0.1/example"}

    converges = []

    def fake_converge(vault, running_unit, arm_env):
        if running_unit is unit:
            assert unit.active
        converges.append(str(vault))
        return {"converge": len(converges), "changed": False}

    def fake_side(root, command, *args, arm_env):
        if command == "subject-signals":
            return {"entity_recurrence": [], "entity_registry": []}
        if command == "page-type":
            return {"key": args[1], "registered": args[1] == "insight", "role": "compiled"}
        if command == "remove-page":
            assert unit.active
            assert arm_env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] == "operator-token"
            page = Path(args[0]) / args[1]
            page.unlink()
            rows_file = root / "exomem-state" / "store-rows.json"
            rows = json.loads(rows_file.read_text())
            rows["pages"] = [row for row in rows["pages"] if row != args[1]]
            rows_file.write_text(json.dumps(rows), encoding="utf-8")
            return {"method": "delete_file", "path": args[1], "trash_path": None, "warnings": []}
        raise AssertionError(command)

    async def fake_builder_tools(config):
        return {
            "read": ["read_page", "search_memory"],
            "additive": ["create_note"],
            "disallowed": ["delete_note", "update_note"],
            "create_note_rewrites": False,
        }

    monkeypatch.setattr(state, "prepare", fake_prepare)
    monkeypatch.setattr(state, "store_unit", fake_store_unit)
    monkeypatch.setattr(state, "side", fake_side)
    monkeypatch.setattr(run, "loopback_mcp", fake_loopback)
    monkeypatch.setattr(run, "_mint", lambda work, env: "token")
    monkeypatch.setattr(run, "converge_served_copy", fake_converge)
    monkeypatch.setattr(run, "ClaudeSession", _BuilderSession)
    monkeypatch.setattr(run, "subscription_declared", lambda: True)
    if not real_env:
        monkeypatch.setattr(run, "claude_env", lambda: ({"SAFE_SESSION_ENV": "1"}, ()))
    monkeypatch.setattr(pages, "builder_tools", fake_builder_tools)
    return converges


def _build(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "run-root")
    return pages.build_pages(
        _inputs(_vault(tmp_path)),
        {"EXOMEM_DISABLE_EMBEDDINGS": ""},
        pages.BuildSettings(subjects=4, subjects_per_pass=4, budget_usd_per_pass=0.5),
        model="builder-model",
        effort="high",
    )


def test_build_pages_writes_a_digest_addressed_frozen_input(tmp_path: Path, monkeypatch):
    _fake_build_harness(monkeypatch)
    built = _build(monkeypatch, tmp_path)
    record = json.loads((built / "build.json").read_text())

    assert built.parent == tmp_path / "run-root" / "pages"
    assert built.name == record["digest"] == pages.golden_digest(built / "golden")
    assert (built / "golden" / "vault" / "Pages" / "blue-key.md").exists()
    assert not (built / "work").exists()
    assert not (built / "prepared-vault").exists()
    assert record["settings"]["subjects"] == 4
    assert record["snapshot_sha256"] == "frosted-snapshot"
    assert record["model"] == "builder-model"
    assert record["effort"] == "high"
    assert record["page_type"] == "insight"
    assert record["pages"][0]["path"] == "Pages/blue-key.md"
    assert record["sessions"]
    assert record["total_cost_usd"] > 0
    assert record["prepare"]["snapshot_sha256"] == "frosted-snapshot"
    assert record["converges"]["final"]
    assert len(record["product_revision"]) == 40


def _frozen_build(root: Path, *, extra: bool = True) -> tuple[Path, str]:
    directory = root / "pages" / "pending"
    shutil.copytree(directory.parent.parent / "frozen", directory / "golden" / "vault")
    if extra:
        _write(directory / "golden" / "vault" / "Pages" / "subject.md", "[[Notes/alpha]]\n")
    _write(directory / "golden" / "exomem-state" / "state.sqlite", "rows")
    digest = pages.golden_digest(directory / "golden")
    target = root / "pages" / digest
    directory.rename(target)
    _write(
        target / "build.json",
        json.dumps(
            {"digest": digest, "snapshot_sha256": "frosted-snapshot", "pages": [], "sessions": []}
        ),
    )
    return target, digest


def test_checked_build_refuses_missing_mismatched_and_tampered_inputs(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "run-root")
    _vault(tmp_path / "run-root")
    with pytest.raises(SystemExit, match="no digest in the configuration"):
        pages.checked_build("subject-pages", None)
    with pytest.raises(SystemExit, match="no subject-pages build record"):
        pages.checked_build("subject-pages", "0" * 64)

    build_dir, digest = _frozen_build(tmp_path / "run-root")
    assert pages.checked_build("subject-pages", digest)[0] == build_dir

    record = json.loads((build_dir / "build.json").read_text())
    record["digest"] = "1" * 64
    (build_dir / "build.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(SystemExit, match="not the configured"):
        pages.checked_build("subject-pages", digest)
    record["digest"] = digest
    (build_dir / "build.json").write_text(json.dumps(record), encoding="utf-8")
    _write(build_dir / "golden" / "vault" / "Notes" / "tampered.md", "changed")
    with pytest.raises(SystemExit, match="recomputes"):
        pages.checked_build("subject-pages", digest)


def test_two_arm_preparations_copy_the_same_pages_without_a_builder(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "run-root")
    _vault(tmp_path / "run-root")
    build_dir, digest = _frozen_build(tmp_path / "run-root")
    calls = []
    monkeypatch.setattr(run, "ClaudeSession", lambda *args, **kwargs: calls.append(args))

    @contextlib.contextmanager
    def stop_after_prepare(*args, **kwargs):
        raise run.ServeError("stop once preparation is visible")
        yield

    monkeypatch.setattr(run, "serve", stop_after_prepare)
    the_suite = SimpleNamespace(
        inputs={"snapshot": _inputs(tmp_path / "run-root" / "frozen")},
        builds={"subject-pages": digest},
    )
    arm = {"code": "W", "inputs": "snapshot", "env": {}, "build": "subject-pages"}
    for run_id in ("first", "second"):
        records = run.run_arm(
            tmp_path / run_id,
            arm,
            [{"id": "case-1"}],
            the_suite,
            run.Budget(total_usd=5, spent_usd=0),
            model="model",
            effort="high",
            budget_usd=1.0,
            timeout=5,
        )
        assert records == []
        work = tmp_path / run_id / "arms" / "W" / "work"
        assert (work / "vault" / "Pages" / "subject.md").read_bytes() == (
            build_dir / "golden" / "vault" / "Pages" / "subject.md"
        ).read_bytes()
        assert not (tmp_path / run_id / "arms" / "W" / "golden").exists()
    assert calls == []


def test_builder_tools_admit_only_read_tools_and_create_note(monkeypatch):
    import asyncio

    import fastmcp

    def tool(name, read_only=None, schema=None):
        return SimpleNamespace(
            name=name,
            annotations=SimpleNamespace(read_only_hint=read_only),
            inputSchema=schema or {},
        )

    class FakeClient:
        schema = {}

        def __init__(self, config):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def list_tools(self):
            return [
                tool("read_page", True),
                tool("create_note", False, self.schema),
                tool("delete_note", False),
                tool("unspecified"),
            ]

    monkeypatch.setattr(fastmcp, "Client", FakeClient)
    assert asyncio.run(pages.builder_tools({})) == {
        "read": ["read_page"],
        "additive": ["create_note"],
        "disallowed": ["delete_note", "unspecified"],
        "create_note_rewrites": False,
    }
    FakeClient.schema = {"properties": {"path": {"type": "string"}}}
    assert asyncio.run(pages.builder_tools({}))["create_note_rewrites"] is True


def test_no_create_note_or_an_existing_note_change_refuses_the_build(tmp_path: Path, monkeypatch):
    converges = _fake_build_harness(monkeypatch)

    async def no_create(config):
        return {
            "read": ["read_page"],
            "additive": [],
            "disallowed": ["delete_note"],
            "create_note_rewrites": False,
        }

    monkeypatch.setattr(pages, "builder_tools", no_create)
    with pytest.raises(pages.BuildError, match="no create_note"):
        _build(monkeypatch, tmp_path)

    monkeypatch.undo()
    converges = _fake_build_harness(monkeypatch)
    _BuilderSession.modify_existing = True
    with pytest.raises(pages.BuildError, match="existing notes changed"):
        _build(monkeypatch, tmp_path / "second")
    assert converges is not None


def _four_subjects():
    return [{"title": f"Subject {number}", "notes": ["Notes/alpha.md"]} for number in range(4)]


def _four_page_plan(over_cap: int) -> dict[str, str]:
    plan = {}
    for number in range(4):
        body = "x" * 500 if number < over_cap else "small"
        plan[f"Pages/subject-{number}.md"] = body + " [[Notes/alpha]]\n"
    return plan


def test_one_over_cap_page_of_four_is_removed_and_the_store_stays_consistent(
    tmp_path: Path, monkeypatch
):
    converges = _fake_build_harness(monkeypatch)
    _BuilderSession.choose_subjects = _four_subjects()
    _BuilderSession.write_plan = _four_page_plan(1)

    built = _build(monkeypatch, tmp_path)
    record = json.loads((built / "build.json").read_text())

    assert [row["path"] for row in record["removals"]] == ["Pages/subject-0.md"]
    assert not (built / "golden" / "vault" / "Pages" / "subject-0.md").exists()
    rows = json.loads((built / "golden" / "exomem-state" / "store-rows.json").read_text())
    assert "Pages/subject-0.md" not in rows["pages"]
    assert len(record["pages"]) == 3
    assert record["converges"]["removal"]["changed"] is False
    assert len(converges) >= 3


def test_two_over_cap_pages_of_four_refuse_the_build(tmp_path: Path, monkeypatch):
    _fake_build_harness(monkeypatch)
    _BuilderSession.choose_subjects = _four_subjects()
    _BuilderSession.write_plan = _four_page_plan(2)

    with pytest.raises(pages.BuildError, match="more than a quarter"):
        _build(monkeypatch, tmp_path)

    stagings = list((tmp_path / "run-root" / "pages").glob(".building-*"))
    assert len(stagings) == 1
    refusal = json.loads((stagings[0] / "build-refused.json").read_text())
    assert len(refusal["removals"]) == 2
    assert not (tmp_path / "run-root" / "pages" / refusal.get("digest", "none")).exists()


def test_a_page_link_adds_no_cap_and_is_not_broken(tmp_path: Path):
    frozen = tmp_path / "frozen"
    _write(frozen / "Notes" / "alpha.md", "1234567890")
    built = tmp_path / "built"
    shutil.copytree(frozen, built)
    _write(built / "Pages" / "target.md", "123")
    _write(built / "Pages" / "linker.md", "[[target]]")

    checked = pages.check_pages(frozen, built)
    linker = next(row for row in checked["pages"] if row["path"] == "Pages/linker.md")
    assert linker["linked_notes"] == []
    assert linker["cap"] == 0
    assert linker["broken_links"] == []


def test_final_pass_skips_when_clean_and_create_only_prompt_has_no_trim_instruction(
    tmp_path: Path, monkeypatch
):
    _fake_build_harness(monkeypatch)
    built = _build(monkeypatch, tmp_path)
    record = json.loads((built / "build.json").read_text())
    assert record["final_pass"] == "skipped"
    assert len(_BuilderSession.instances) == 2

    monkeypatch.undo()
    _fake_build_harness(monkeypatch)
    _BuilderSession.write_plan = {"Pages/blue-key.md": "small [[Notes/alpha]] [[nowhere]]\n"}
    built = _build(monkeypatch, tmp_path / "broken")
    record = json.loads((built / "build.json").read_text())
    assert record["final_pass"] == "ran"
    repair_prompt = _BuilderSession.instances[-1].sent[0]
    assert "create_note cannot write a new version" in repair_prompt
    assert "trim every over-cap page" not in repair_prompt


def _pair_run(
    root: Path, run_id: str, scores: list[float], *, revision="rev", snap="snap", effect=0.1
):
    run_dir = root / "runs" / "vault" / run_id
    outcome = {
        "product_revision": revision,
        "worthwhile_effect": effect,
        "input_digests": {"snapshot": {"records": "r", "snapshot_sha256": snap}},
        "arms": [{"code": "S"}],
        "selection": {
            "selected": [f"c{n}" for n in range(len(scores))],
            "served": [],
            "excluded": [],
        },
    }
    report = {
        "worthwhile_effect": effect,
        "cases": [
            {"case": f"c{n}", "arm": "S", "score": score, "contradicted": 0}
            for n, score in enumerate(scores)
        ],
    }
    _write(run_dir / "outcome.json", json.dumps(outcome))
    _write(run_dir / "report.json", json.dumps(report))


def test_mde_calculates_from_baseline_scores_and_refuses_without_a_report(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(run, "RUN_ROOT", tmp_path / "root")
    _pair_run(tmp_path / "root", "base", [0.2, 0.8])
    text = compare.mde(["base"], cases=10, draws=2)
    import statistics

    expected = 2.80 * (2**0.5) * statistics.stdev([0.2, 0.8]) / (20**0.5)
    assert f"minimum detectable effect: {round(expected, 4)}" in text
    assert "sd_paired assumed √2 × the baseline's per-case score SD" in text
    assert "smallest worthwhile effect: 0.1" in text
    _pair_run(tmp_path / "root", "unreported", [0.1, 0.2])
    (tmp_path / "root" / "runs" / "vault" / "unreported" / "report.json").unlink()
    with pytest.raises(SystemExit, match="run report first"):
        compare.mde(["unreported"], cases=10, draws=2)


def test_compare_pairs_draws_formats_and_refuses_mismatched_run_identity(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(run, "RUN_ROOT", tmp_path / "root")
    _pair_run(tmp_path / "root", "a1", [0.2, 0.4])
    _pair_run(tmp_path / "root", "a2", [0.4, 0.6])
    _pair_run(tmp_path / "root", "b1", [0.3, 0.5])
    text = compare.compare(["a1", "a2"], ["b1"])
    assert text.splitlines()[0] == "instrument evidence, not a decision run"
    assert "paired minimum detectable effect:" in text
    assert "| c0 | 0.3 | 0.3 | 0.0 | 2 | 1 |" in text
    assert "paired mean difference:" in text
    assert "an effect is not shown" in text

    _pair_run(tmp_path / "root", "other", [0.3, 0.5], snap="different")
    with pytest.raises(SystemExit, match="frozen input digests"):
        compare.compare(["a1"], ["other"])
    _pair_run(tmp_path / "root", "otherrev", [0.3, 0.5], revision="different")
    with pytest.raises(SystemExit, match="product revision"):
        compare.compare(["a1"], ["otherrev"])


def test_compare_refuses_a_run_with_more_than_one_arm(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run, "RUN_ROOT", tmp_path / "root")
    _pair_run(tmp_path / "root", "single", [0.2, 0.4])
    _pair_run(tmp_path / "root", "multi", [0.3, 0.5])
    outcome_file = tmp_path / "root" / "runs" / "vault" / "multi" / "outcome.json"
    outcome = json.loads(outcome_file.read_text())
    outcome["arms"] = [{"code": "S"}, {"code": "W"}]
    outcome_file.write_text(json.dumps(outcome), encoding="utf-8")

    with pytest.raises(SystemExit, match="only single-arm runs"):
        compare.compare(["single"], ["multi"])


def test_report_carries_subject_page_coverage_per_case(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "root")
    build_dir = tmp_path / "root" / "pages" / "d"
    record = {
        "digest": "d",
        "pages": [{"path": "Pages/subject.md", "linked_notes": ["Notes/alpha.md"]}],
        "sessions": [],
    }
    _write(build_dir / "build.json", json.dumps(record))
    _write(
        build_dir / "golden" / "vault" / "Pages" / "subject.md",
        "---\nexomem_id: 123e4567-e89b-42d3-a456-426614174000\n---\nSubject body\n",
    )
    run_dir = tmp_path / "root" / "runs" / "vault" / "run"
    outcome = {
        "product_revision": "0" * 40,
        "model": "model",
        "effort": "high",
        "budget_usd": 1.0,
        "billing": {"actor": "credits"},
        "arms": [
            {"code": "W", "inputs": "snapshot", "build": "subject-pages", "pages_digest": "d"}
        ],
        "selection": {"selected": ["c1"], "served": [], "excluded": []},
    }
    _write(run_dir / "outcome.json", json.dumps(outcome))
    session = {
        "case": "c1",
        "arm": "W",
        "status": "unanswered",
        "tool_calls": 1,
        "tokens": {},
        "cost_usd": 0.1,
        "budget_usd": 1.0,
        "seconds": 1.0,
        "wall_seconds": 1.0,
        "budget_stop": False,
        "observed": {"billing": "credits"},
        "log": {"harness_faults": [], "results": 1},
    }
    _write(run_dir / "arms" / "W" / "sessions" / "c1" / "session.json", json.dumps(session))
    _write(
        run_dir / "arms" / "W" / "sessions" / "c1" / "transcript.jsonl",
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t",
                            "name": "read_page",
                            "input": {"page": "123e4567-e89b-42d3-a456-426614174000"},
                        }
                    ]
                },
            }
        )
        + "\n",
    )
    case = {
        "id": "c1",
        "turn": "neutral",
        "as_of": "2026-01-01",
        "answer_facts": [{"fact": "fact"}],
        "decisive_refs": ["Notes/alpha.md"],
        "ambiguous": False,
    }
    built = report_build(run_dir, {"c1": case})
    row = built["cases"][0]
    assert row["pages_link_decisive"] is True
    assert row["opened_subject_page"] is True
    from membench.outcome.vault.report import _links_decisive

    assert _links_decisive({"linked_notes": ["Notes/alpha.md"]}, ["Other/alpha.md"]) is False
    text = report_markdown(built)
    assert "Subject-page coverage: 1/1" in text
    assert "| c1 | W |" in text


def test_builder_blindness_in_the_real_environment(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("EXOMEM_OUTCOME_X", "EXOMEMARKER")
    config = _write(
        tmp_path / "config-CONFIGMARKER.json",
        json.dumps(
            {
                "inputs": {"snapshot": _inputs(_vault(tmp_path))},
                "case_files": [str(tmp_path / "cases-CASEFILEMARKER.json")],
                "builds": {},
            }
        ),
    )
    _write(
        tmp_path / "cases-CASEFILEMARKER.json",
        json.dumps(
            [
                {
                    "id": "case-CASETOKEN-41",
                    "turn": "TURNTOKEN where the blue key is",
                    "as_of": "2026-01-01",
                    "answer_facts": [{"fact": "FACTTOKEN the key is blue"}],
                    "decisive_refs": ["Notes/decisive-CASETOKEN.md"],
                    "ambiguous": False,
                }
            ]
        ),
    )
    monkeypatch.setenv("EVERMATTER_OUTCOME_VAULT_CONFIG", str(config))
    monkeypatch.setenv("EVERMATTER_OUTCOME_ROOT", str(tmp_path / "outcome-ROOTMARKER"))
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "run-root")
    _fake_build_harness(monkeypatch, real_env=True)

    args = SimpleNamespace(
        inputs="snapshot",
        subjects=4,
        subjects_per_pass=4,
        budget_usd_per_pass=0.5,
        model="builder-model",
        effort="high",
    )
    assert vault_main.cmd_build_pages(args) == 0
    markers = [
        "EXOMEMARKER",
        "CONFIGMARKER",
        "CASEFILEMARKER",
        "CASETOKEN",
        "TURNTOKEN",
        "FACTTOKEN",
        "ROOTMARKER",
    ]
    assert _BuilderSession.instances
    for session in _BuilderSession.instances:
        material = "\n".join(
            session.argv + list(session.env) + list(session.env.values()) + session.sent
        )
        material += "\n" + str(session.cwd) + "\n" + session.mcp_config
        material += "\n" + "\n".join(str(path) for path in session.cwd.rglob("*"))
        for marker in markers:
            assert marker not in material
        assert not any(
            key.startswith(("EVERMATTER_OUTCOME_", "EXOMEM_OUTCOME_")) for key in session.env
        )


def test_building_leaves_the_frozen_vault_byte_identical(tmp_path: Path, monkeypatch):
    _fake_build_harness(monkeypatch)
    vault = _vault(tmp_path)
    before = {
        p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()
    }
    _build(monkeypatch, tmp_path)
    after = {
        p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()
    }
    assert after == before
