"""Prove the frozen build, benchmark custody, pairing and subject-page coverage."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome import billing, workspace
from membench.outcome.vault import __main__ as vault_main
from membench.outcome.vault import compare, pages, report, run, state, suite
from recall_parity.reach import snapshot_digest

SUBJECTS = [{"title": f"Sample {n}", "notes": ["Notes/alpha.md"]} for n in range(4)]
ARM_ENV = {"EVERMATTER_DISABLE_EMBEDDINGS": ""}
PAGE = "Pages/sample-1.md"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _json(path: Path, data: object) -> Path:
    return _write(path, json.dumps(data))


def _inputs(root: Path) -> dict[str, str]:
    vault = root / "frozen"
    _write(vault / "Notes" / "alpha.md", "Alpha is the source. " * 20)
    _write(vault / "Knowledge Base" / "_Schema" / "project-keys.yaml", "{}\n")
    records = _write(root / "records.sqlite", "rows")
    seed = root / "seed"
    _write(seed / "vectors", "seed")
    return {
        "vault": str(vault),
        "records": str(records),
        "embedding_seed": str(seed),
        "snapshot_sha256": snapshot_digest(vault),
    }


def _tool_events(tool: str, argument: dict, result: dict, *, id_: str = "t") -> list[dict]:
    return [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": tool, "id": id_, "input": argument},
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": id_, "content": json.dumps(result)},
                ]
            },
        },
    ]


def _transcript(path: Path, events: list[dict]) -> None:
    _write(path, "".join(json.dumps(event) + "\n" for event in events))


def _build_harness(monkeypatch, *, over_cap=1, mutate=None, create=True):
    sessions = []
    removed = []
    unit = SimpleNamespace(environment=lambda env: env, operator="local-operator")

    def prepare(root, inputs, arm_env, *, settle):
        assert arm_env == ARM_ENV
        for tree in ("work", "golden"):
            shutil.copytree(inputs["vault"], root / tree / "vault")
            _write(root / tree / "exomem-state" / "store", "prepared rows")
        return {
            "snapshot_sha256": inputs["snapshot_sha256"],
            "source": suite.frozen_identity(inputs),
        }

    @contextlib.contextmanager
    def store_unit(work, *_args):
        heat = work / "exomem-state" / state.working_set_heat.SIDECAR_NAME
        with contextlib.closing(sqlite3.connect(heat, isolation_level=None)) as connection:
            connection.execute("CREATE TABLE recent(page TEXT)")
            connection.execute("INSERT INTO recent VALUES ('builder read')")
        _write(work / "exomem-state" / state.review_state.STATE_FILENAME, "builder stamp")
        yield unit

    @contextlib.contextmanager
    def loopback(*_args, **_kwargs):
        yield {"url": "http://127.0.0.1/mcp"}

    async def builder_tools(_config):
        return {
            "read": ["read_page"],
            "additive": ["create_note"] if create else [],
            "disallowed": ["edit_note"],
        }

    def side(root, command, *args, arm_env):
        if command == "subject-signals":
            return {"entity_registry": []}
        if command == "page-type":
            return {"key": "insight", "role": "compiled"}
        assert command == "remove-page"
        assert arm_env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] == unit.operator
        vault, path, _expected_hash = args
        (Path(vault) / path).unlink()
        removed.append(path)
        return {"path": path, "trash_path": None}

    class BuilderSession:
        def __init__(self, argv, env, cwd, transcript, **_kwargs):
            self.argv, self.env, self.cwd, self.transcript = argv, env, cwd, transcript
            self.config = (cwd.parent / "mcp-builder.json").read_text()
            sessions.append(self)

        def send(self, prompt, log, _timeout):
            self.prompt = prompt
            log.results = 1
            log.init = {"apiKeySource": "none"}
            init = {"type": "system", "subtype": "init", **log.init}
            if len(sessions) == 1:
                _transcript(
                    self.transcript,
                    [
                        init,
                        {
                            "type": "result",
                            "subtype": "success",
                            "total_cost_usd": 0.1,
                            "structured_output": {"page_type": "insight", "subjects": SUBJECTS},
                        },
                    ],
                )
                return "Selected subjects"
            vault = self.cwd.parent / "work" / "vault"
            if mutate:
                _write(vault / mutate, "Changed serving input")
            events = [init]
            for n in range(4):
                path = f"Pages/sample-{n}.md"
                body = "additional detail " * 80 if n < over_cap else "short"
                _write(vault / path, "---\ntype: insight\n---\n" + body + " [[Notes/alpha]]")
                events.extend(
                    _tool_events(
                        "mcp__exomem__create_note",
                        {"type": "insight", "title": f"Sample {n}"},
                        {
                            "diagnostics": {
                                "operational": {"path": path, "state": "committed", "mutated": True}
                            }
                        },
                        id_=str(n),
                    )
                )
            _transcript(
                self.transcript,
                events + [{"type": "result", "subtype": "success", "total_cost_usd": 0.1}],
            )
            return "Saved subjects"

        def close(self):
            return 0

    monkeypatch.setattr(state, "prepare", prepare)
    monkeypatch.setattr(state, "store_unit", store_unit)
    monkeypatch.setattr(state, "side", side)
    monkeypatch.setattr(run, "converge_served_copy", lambda *_, **_options: {"changed_views": 0})
    monkeypatch.setattr(run, "loopback_mcp", loopback)
    monkeypatch.setattr(run, "_mint", lambda *_: None)
    monkeypatch.setattr(run, "ClaudeSession", BuilderSession)
    monkeypatch.setenv(billing.ENV_VAR, "subscription")
    monkeypatch.setattr(workspace, "admit_disk", lambda *_: None)
    monkeypatch.setattr(
        run.record,
        "checkout_state",
        lambda **_: {"product_revision": "a" * 40, "product_dirty": False, "product_tags": []},
    )
    # This harness never starts an actor and pytest may itself live below a checkout.
    monkeypatch.setattr(run, "refuse_unsafe_out_dir", lambda path: path)
    monkeypatch.setattr(pages, "builder_tools", builder_tools)
    return sessions, removed


def _build(root, monkeypatch, **kwargs):
    monkeypatch.setattr(workspace, "RUN_ROOT", root / "out")
    _sessions, removed = _build_harness(monkeypatch, **kwargs)
    inputs = _inputs(root)
    built = pages.build_pages(
        inputs,
        ARM_ENV,
        pages.BuildSettings(4, 4, 0.5),
        model="builder",
        effort="high",
        total_budget_usd=1.0,
    )
    return built, inputs, removed


def test_build_publishes_once_from_governed_receipts_without_changing_originals(
    tmp_path, monkeypatch
):
    built, inputs, removed = _build(tmp_path, monkeypatch)
    directory, receipt = pages.checked_build("subject-pages", built.name)
    assert built == directory
    assert receipt["source"] == suite.frozen_identity(inputs)
    turn = state.turn_rows(built / "golden")
    assert list(turn.values()) == [{"recent": []}]
    assert removed == ["Pages/sample-0.md"]
    assert {row["path"] for row in receipt["pages"]} == {f"Pages/sample-{n}.md" for n in (1, 2, 3)}
    assert (built / "golden" / "vault" / "Notes" / "alpha.md").read_bytes() == (
        Path(inputs["vault"]) / "Notes" / "alpha.md"
    ).read_bytes()

    for _draw in ("first", "second"):
        with pages.working_copy(built, receipt) as work:
            assert pages.golden_digest(work) == receipt["golden_sha256"]
            with pytest.raises(pages.BuildError, match="another draw is serving"):
                with pages.working_copy(built, receipt):
                    pytest.fail("another draw must not acquire this build")
            _write(work / "vault" / PAGE, "mutable work")
    assert not work.exists()

    @contextlib.contextmanager
    def inspect_copy(_arm, work, _call):
        assert (work / "vault" / PAGE).read_bytes() == (
            built / "golden" / "vault" / PAGE
        ).read_bytes()
        raise run.ServeError("stop after verifying the restored bytes")
        yield

    monkeypatch.setattr(run, "serve", inspect_copy)
    the_suite = SimpleNamespace(inputs={"snapshot": inputs})
    arm = {
        "code": "W",
        "inputs": "snapshot",
        "env": ARM_ENV,
        "build": "subject-pages",
        "pages_digest": built.name,
    }
    for draw in ("first", "second"):
        run_dir = tmp_path / draw
        assert (
            run.run_arm(
                run_dir,
                arm,
                [{"id": "sample"}],
                the_suite,
                run.Budget(5, 0),
                budget_usd=1,
            )
            == []
        )
        assert (run_dir / "arms" / "W" / "prepare.json").is_file()

    _write(Path(inputs["embedding_seed"]) / "vectors", "different seed")
    with pytest.raises(
        pages.BuildError, match="rebuild subject pages from this arm's frozen inputs"
    ):
        run.run_arm(
            tmp_path / "changed",
            arm,
            [{"id": "sample"}],
            the_suite,
            run.Budget(5, 0),
            budget_usd=1,
        )


@pytest.mark.parametrize("filename", ["records.sqlite", "seed/vectors"])
def test_source_draw_refuses_replaced_input_before_any_session(tmp_path, monkeypatch, filename):
    inputs = _inputs(tmp_path)
    identity = suite.frozen_identity(inputs)
    _write(tmp_path / filename, "replaced after preflight")
    _build_harness(monkeypatch)
    for _ in range(2):  # Fresh preparation and a retry using its receipt must both refuse.
        with pytest.raises(state.RestoreError, match="frozen identity"):
            run.run_arm(
                tmp_path / "run",
                suite.primary_arm(),
                [{"id": "sample"}],
                SimpleNamespace(inputs={"snapshot": inputs}),
                run.Budget(5, 0),
                input_identity=identity,
                budget_usd=1,
            )


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"over_cap": 2}, "more than a quarter"),
        ({"mutate": "Notes/alpha.md"}, "existing serving files changed"),
        ({"mutate": "Knowledge Base/_Schema/project-keys.yaml"}, "existing serving files changed"),
        ({"create": False}, "no create_note tool"),
    ],
)
def test_build_refuses_before_mutating_an_invalid_copy(tmp_path, monkeypatch, kwargs, reason):
    with pytest.raises(pages.BuildError, match=reason):
        _build(tmp_path, monkeypatch, **kwargs)
    (staged,) = (tmp_path / "out" / "pages").iterdir()
    receipt = json.loads((staged / "build-refused.json").read_text())
    assert "removals" not in receipt


@pytest.mark.parametrize("target", ["vault/Pages/sample-1.md", "exomem-state/store", "record"])
def test_checked_build_refuses_byte_changes_even_with_same_size_and_timestamp(
    tmp_path,
    monkeypatch,
    target,
):
    built, _, _ = _build(tmp_path, monkeypatch)
    if target == "record":
        path = built / "build.json"
        path.write_text(path.read_text().replace('"builder"', '"changed"', 1))
    else:
        path = built / "golden" / target
        stat = path.stat()
        path.write_bytes(b"X" + path.read_bytes()[1:])
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(SystemExit, match="digest|differ"):
        pages.checked_build("subject-pages", built.name)


def test_build_and_input_verification_refuse_symlinks(tmp_path, monkeypatch):
    built, inputs, _ = _build(tmp_path, monkeypatch)
    (built / "golden" / "exomem-state" / "link").symlink_to(tmp_path / "records.sqlite")
    with pytest.raises(SystemExit, match="symlink"):
        pages.checked_build("subject-pages", built.name)
    (Path(inputs["embedding_seed"]) / "link").symlink_to(tmp_path / "records.sqlite")
    with pytest.raises(suite.SuiteError, match="symlink"):
        suite.frozen_identity(inputs)


def test_wikilinks_in_code_and_to_other_new_pages_do_not_add_cap(tmp_path):
    inputs = _inputs(tmp_path)
    prepared = Path(inputs["vault"])
    copy = Path(shutil.copytree(prepared, tmp_path / "copy"))
    _write(copy / "Pages" / "target.md", "[[Notes/alpha]]")
    _write(copy / "Pages" / "linker.md", "[[target]] and `[[Notes/alpha]]`")
    row = pages.check_pages(prepared, copy)["over_cap"][0]
    assert row["path"] == "Pages/linker.md"
    assert row["cap"] == 0
    assert not row["broken_links"]


def test_build_never_opens_case_data_or_passes_inherited_case_variables(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    config = _json(
        tmp_path / "config-PRIVATE.json",
        {
            "inputs": {"snapshot": _inputs(tmp_path)},
            "case_files": [str(tmp_path / "sealed-PRIVATE.json")],
            "heldout": [str(tmp_path / "sealed-PRIVATE.json")],
        },
    )
    # The file's absence proves that the builder did not try to open it.
    monkeypatch.setenv(suite.CONFIG_ENV, str(config))
    monkeypatch.setenv("EXOMEM_OUTCOME_SET", "PRIVATE")
    monkeypatch.setenv("OTHER_INHERITED_VARIABLE", "PRIVATE")
    monkeypatch.setattr(vault_main, "admit_disk", lambda: None)
    sessions, _ = _build_harness(monkeypatch)
    args = vault_main.parser().parse_args(["build-pages", "--total-budget-usd", "6"])
    assert vault_main.dispatch(args) == 0
    for session in sessions:
        material = " ".join(
            [
                *session.argv,
                *session.env,
                *session.env.values(),
                session.prompt,
                session.config,
                str(session.cwd),
                *(str(path) for path in session.cwd.rglob("*")),
            ]
        )
        assert "PRIVATE" not in material
    assert "--json-schema" in sessions[0].argv
    assert (
        "mcp__exomem__create_note"
        in sessions[0].argv[sessions[0].argv.index("--disallowedTools") + 1]
    )


def test_builder_refuses_case_file_inside_frozen_input(tmp_path):
    inputs = _inputs(tmp_path)
    case_file = Path(inputs["vault"]) / "sealed.json"
    config = _json(
        tmp_path / "config.json",
        {
            "inputs": {"snapshot": inputs},
            "heldout": [str(case_file)],
        },
    )
    with pytest.raises(suite.SuiteError, match="outside the frozen inputs"):
        suite.load_build_inputs("snapshot", config)


def test_selection_uses_the_same_impact_bytes_the_manifest_verifies(tmp_path):
    case = {
        "id": "sample",
        "turn": "Sample turn",
        "as_of": "2026-01-01",
        "answer_facts": [{"fact": "Sample fact"}],
        "decisive_refs": ["Notes/alpha.md"],
        "ambiguous": False,
    }
    case_file = _json(tmp_path / "cases.json", [case])
    capture = {
        "case": "sample",
        "ref": "Notes/alpha.md",
        "A": False,
        "found": False,
        "unmapped": False,
    }
    impact = _json(tmp_path / "impact.json", {"S": [capture]})
    config = _json(
        tmp_path / "config.json",
        {
            "case_files": [str(case_file)],
            "impact": [{"file": str(impact), "arm": "S"}],
        },
    )
    loaded = suite.load(config)
    _json(impact, {"S": [{**capture, "found": True}]})
    assert suite.select(loaded)[0] == [case]
    assert suite.select(suite.load(config))[1][0]["id"] == "sample"


def test_comparison_preflights_both_arms_without_opening_a_decision_set(tmp_path, monkeypatch):
    built, inputs, _ = _build(tmp_path, monkeypatch)
    cases = [
        {"id": case, "ambiguous": ambiguous, "decisive_refs": ["Notes/alpha.md"]}
        for case, ambiguous in [("selected", False), ("served", False), ("ambiguous", True)]
    ]
    captures = [
        {
            "case": case["id"],
            "ref": "Notes/alpha.md",
            "found": case["id"] == "served",
            "A": False,
            "unmapped": False,
        }
        for case in cases
    ]
    loaded = suite.Suite(Path("invented.json"), {"snapshot": inputs}, cases, impact=captures)
    assert all("build" not in arm for arm in suite.arms(None, loaded))
    monkeypatch.setattr(run, "RUN_ROOT", tmp_path)
    monkeypatch.setattr(run, "require_family_release", lambda: None)
    monkeypatch.setattr(run, "decision_gate", lambda: pytest.fail("read the decision receipt"))
    monkeypatch.setattr(suite, "load", lambda: loaded)
    monkeypatch.setattr(run.record, "cli_version", lambda: "cli")
    monkeypatch.setattr(
        run.record, "product_record", lambda _run_dir: {"exomem_version": "test-version"}
    )
    plays = []

    def play(_run, arm, chosen, *_args, **_kwargs):
        if arm["code"] == "W":
            with pytest.raises(SystemExit, match="another invocation owns run"):
                run.run(
                    _run.name,
                    codes=["W"],
                    case_ids=None,
                    limit=None,
                    total_budget_usd=1.0,
                    comparison_draw=built.name,
                )
        plays.append((arm["code"], [case["id"] for case in chosen]))
        return []

    monkeypatch.setattr(run, "run_arm", play)
    run.run("dev", codes=["S"], case_ids=None, limit=None, total_budget_usd=1.0)
    run.run(
        "explicit", codes=["S"], case_ids=["selected", "served"], limit=None, total_budget_usd=1.0
    )
    with pytest.raises(SystemExit, match="no subject-pages build record"):
        run.run(
            "missing-build",
            codes=["S"],
            case_ids=None,
            limit=None,
            total_budget_usd=1.0,
            comparison_draw="0" * 64,
        )
    for code in ("S", "W"):
        draw = run.run(
            f"compare-{code}",
            codes=[code],
            case_ids=None,
            limit=None,
            total_budget_usd=1.0,
            comparison_draw=built.name,
        )
        manifest = json.loads((draw / "outcome.json").read_text())
        assert manifest["comparison_draw"] == built.name
        assert manifest["gate"] is None
        assert manifest["selection"]["served"][0]["id"] == "served"
        assert manifest["selection"]["excluded"][0]["id"] == "ambiguous"
    assert plays == [
        ("S", ["selected"]),
        ("S", ["selected", "served"]),
        ("S", ["selected", "served"]),
        ("W", ["selected", "served"]),
    ]
    with pytest.raises(SystemExit, match="omit --decision-run"):
        run.run(
            "invalid",
            codes=["S"],
            case_ids=None,
            limit=None,
            total_budget_usd=1.0,
            comparison_draw=built.name,
            decision_run=True,
        )


def _draw(
    root: Path,
    run_id: str,
    arm: str,
    scores: list[float],
    *,
    build=None,
    change=None,
):
    arm_row = {"code": arm, "inputs": "snapshot", "env": ARM_ENV, "surface": "shipped"}
    if arm == "W":
        arm_row.update(build="subject-pages", pages_digest=build["digest"])
    outcome = {
        "product_revision": "a" * 40,
        "exomem_version": "0.1",
        "product_dirty": False,
        "cli": "cli",
        "model": "model",
        "effort": "high",
        "prompt": "same",
        "worthwhile_effect": 0.1,
        "budget_usd": 1.0,
        "total_budget_usd": 5.0,
        "timeout": 5,
        "billing": {"actor": "subscription"},
        "decision_run": False,
        "comparison_draw": build["digest"] if build else None,
        "digests": {"config": "configuration", "case:0:synthetic.json": "keys"},
        "input_digests": {
            "snapshot": build["source"]
            if build
            else {
                "records": "r",
                "snapshot_sha256": "frozen",
                "embedding_seed": "seed",
            },
        },
        "arms": [arm_row],
        "selection": {
            "selected": [f"c{n}" for n in range(len(scores) - 1)],
            "served": [{"id": f"c{len(scores) - 1}", "reason": "previously served"}],
            "excluded": [],
        },
        **(change or {}),
    }
    run_dir = root / "runs" / "vault" / run_id
    _json(run_dir / "outcome.json", outcome)
    data = {
        "run": run_id,
        "product_revision": outcome["product_revision"],
        "worthwhile_effect": outcome["worthwhile_effect"],
        "digests": outcome["digests"],
        "bootstrap_seed": 17,
        "judge": {"backend": "codex"},
        "incomplete": [],
        "cases": [
            {
                "case": f"c{n}",
                "arm": arm,
                "model_reported": "model-version-a",
                "score": s,
                "contradicted": n if arm == "W" else 0,
                "group": suite.SERVED_GROUP if n == len(scores) - 1 else report.HEADLINE,
            }
            for n, s in enumerate(scores)
        ],
    }
    _json(run_dir / "report.json", data)
    return run_dir


def test_comparison_requires_release_and_rejects_mismatched_or_incomplete_draws(
    tmp_path, monkeypatch
):
    built, _, _ = _build(tmp_path, monkeypatch)
    receipt = json.loads((built / "build.json").read_text())
    root = workspace.RUN_ROOT
    monkeypatch.setattr(run, "RUN_ROOT", root)
    _draw(
        root,
        "s1",
        "S",
        [0.2, 0.3, 0.8, 0.7],
        build=receipt,
        change={"product_revision": receipt["product_revision"]},
    )
    _draw(
        root,
        "w1",
        "W",
        [0.2, 0.3, 0.8, 0.7],
        build=receipt,
        change={"product_revision": receipt["product_revision"]},
    )
    with pytest.raises(SystemExit, match="release"):
        compare.compare(["s1"], ["w1"])
    monkeypatch.setattr(run, "require_family_release", lambda: None)
    _draw(root, "dev", "S", [0.2, 0.3, 0.8, 0.7], build=receipt, change={"comparison_draw": None})
    with pytest.raises(SystemExit, match="must be a development --comparison-draw"):
        compare.compare(["dev"], ["w1"])
    text = compare.compare(["s1"], ["w1"])
    assert "instrument evidence" in text
    assert "inconclusive" in text
    assert "W-S contradicted facts per case" in text
    assert f"| {suite.SERVED_GROUP} | 1 |" in text
    with pytest.raises(SystemExit, match="equal numbers"):
        compare.compare(["s1", "s1"], ["w1"])
    with pytest.raises(SystemExit, match="distinct run ids"):
        compare.compare(["s1", "s1"], ["w1", "w2"])
    changed = {"snapshot": {**receipt["source"], "embedding_seed": "different"}}
    _draw(
        root,
        "w2",
        "W",
        [0.4, 0.5],
        build=receipt,
        change={
            "product_revision": receipt["product_revision"],
            "input_digests": changed,
        },
    )
    with pytest.raises(SystemExit, match="input_digests"):
        compare.compare(["s1"], ["w2"])

    report_path = root / "runs" / "vault" / "w1" / "report.json"
    data = json.loads(report_path.read_text())
    for model in (None, "model-version-b"):
        data["cases"][0]["model_reported"] = model
        _json(report_path, data)
        with pytest.raises(SystemExit, match="observed actors"):
            compare.compare(["s1"], ["w1"])
    for row in data["cases"]:
        row["model_reported"] = "model-version-b"
    _json(report_path, data)
    with pytest.raises(SystemExit, match="model_reported"):
        compare.compare(["s1"], ["w1"])
    data["cases"].append(data["cases"][0])
    _json(report_path, data)
    with pytest.raises(SystemExit, match="duplicate"):
        compare.compare(["s1"], ["w1"])


def test_pre_run_mde_is_sensitivity_and_more_draws_do_not_increase_case_count():
    one = compare.mde(cases=100, draws=1, paired_sd=[0.2])
    two = compare.mde(cases=100, draws=2, paired_sd=[0.2])
    assert "| 0.2 | 0.0560 | 32 |" in one
    assert one.splitlines()[1:] == two.splitlines()[1:]
    assert "detectability is unknown" in one
    assert "10 percentage points" in one


def test_coverage_counts_a_successful_page_read_and_exact_decisive_link(tmp_path, monkeypatch):
    built, _, _ = _build(tmp_path, monkeypatch)
    receipt = json.loads((built / "build.json").read_text())
    root = workspace.RUN_ROOT
    run_dir = _draw(
        root,
        "w1",
        "W",
        [0],
        build=receipt,
        change={"product_revision": receipt["product_revision"]},
    )
    session = run_dir / "arms" / "W" / "sessions" / "c0"
    _json(
        session / "session.json",
        {
            "case": "c0",
            "arm": "W",
            "status": "unanswered",
            "tool_calls": 1,
            "tokens": {},
            "cost_usd": 0.1,
            "budget_usd": 1.0,
            "seconds": 1.0,
            "wall_seconds": 1.0,
            "budget_stop": False,
            "observed": {"billing": "subscription"},
            "log": {"results": 1},
        },
    )
    transcript = session / "transcript.jsonl"
    _transcript(transcript, [])
    case = {
        "id": "c0",
        "decisive_refs": ["Notes/alpha.md"],
        "answer_facts": [{"fact": "sample"}],
        "ambiguous": False,
    }
    assert report.build(run_dir, {"c0": case})["cases"][0]["opened_subject_page"] is None
    _transcript(
        transcript,
        _tool_events("mcp__exomem__search_memory", {"query": PAGE}, {"path": PAGE})
        + [{"type": "result"}],
    )
    assert report.build(run_dir, {"c0": case})["cases"][0]["opened_subject_page"] is False
    _transcript(
        transcript, _tool_events("mcp__exomem__read_page", {"page": "Sample 1"}, {"path": PAGE})
    )
    result = report.build(run_dir, {"c0": case})
    assert result["cases"][0]["pages_link_decisive"] is True
    assert result["cases"][0]["opened_subject_page"] is True
    assert "1/1 opened a subject page" in report.markdown(result)
    assert result["builds"][0]["billing"] == receipt["billing"]
    assert "notional on subscription" in report.markdown(result)


def test_comparison_report_names_served_cases_a_budget_stop_left_unplayed(tmp_path):
    run_dir = _draw(tmp_path, "planned", "S", [0.2, 0.3], change={"comparison_draw": "build"})
    assert report.build(run_dir, {})["arms"]["S"]["never_played"] == ["c0", "c1"]


@pytest.mark.parametrize("declaration", [None, "credits"])
def test_builder_never_starts_on_implicit_or_credit_billing(tmp_path, monkeypatch, declaration):
    sessions, _ = _build_harness(monkeypatch)
    if declaration is None:
        monkeypatch.delenv(billing.ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(billing.ENV_VAR, declaration)
    with pytest.raises(pages.BuildError, match="=subscription"):
        pages.build_pages(
            _inputs(tmp_path),
            ARM_ENV,
            pages.BuildSettings(),
            model="builder",
            effort="high",
            total_budget_usd=6,
        )
    assert not sessions


def test_builder_preserves_its_login_without_parent_session_handles(tmp_path, monkeypatch):
    login = str(tmp_path / "login")
    monkeypatch.setenv(billing.ENV_VAR, "subscription")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", login)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sample-subscription-token")
    for key in (
        "EXAMPLE_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CODEX_THREAD_ID",
        "EXAMPLE_CASE_SESSION_ID",
        "EXOMEM_OUTCOME_CONFIG",
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_MESSAGING_TOKEN",
    ):
        monkeypatch.setenv(key, "private-parent")
    direct = pages.builder_session_env()
    assert direct["CLAUDE_CONFIG_DIR"] == login
    assert direct["CLAUDE_CODE_OAUTH_TOKEN"] == "sample-subscription-token"
    assert "private-parent" not in direct.values()


@pytest.mark.parametrize(("overrun_pass", "total"), [(1, 2.0), (2, 0.6)])
def test_overrun_keeps_the_actual_cost_without_publishing(
    tmp_path, monkeypatch, overrun_pass, total
):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    sessions, _ = _build_harness(monkeypatch)

    class OverrunSession(run.ClaudeSession):
        def send(self, prompt, log, timeout):
            result = super().send(prompt, log, timeout)
            if len(sessions) == overrun_pass:
                events = [json.loads(line) for line in self.transcript.read_text().splitlines()]
                events[-1]["total_cost_usd"] = 0.6
                _transcript(self.transcript, events)
            return result

    monkeypatch.setattr(run, "ClaudeSession", OverrunSession)
    with pytest.raises(pages.BuildError, match="exceeded"):
        pages.build_pages(
            _inputs(tmp_path),
            ARM_ENV,
            pages.BuildSettings(4, 4, 0.5),
            model="builder",
            effort="high",
            total_budget_usd=total,
        )
    assert len(sessions) == overrun_pass
    (staged,) = (tmp_path / "out" / "pages").iterdir()
    assert not (staged / "build.json").exists()
    refusal = json.loads((staged / "build-refused.json").read_text())
    assert refusal["budget_committed_usd"] == pytest.approx(0.6 if overrun_pass == 1 else 0.7)
    assert refusal["sessions"][-1]["cost_usd"] == 0.6


@pytest.mark.parametrize(
    ("cost_fields", "status", "reason"),
    [
        (None, 0, "exactly one terminal result"),
        ({}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": None}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": True}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": -0.01}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": float("nan")}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": float("inf")}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": "0"}, 0, "finite nonnegative cost"),
        ({"total_cost_usd": 0.60}, 7, "exited with status 7"),
        ({"total_cost_usd": 0, "subtype": "error_during_execution"}, 0, "incomplete cost"),
        ({"total_cost_usd": 0, "subtype": "error_during_execution"}, 7, "incomplete cost"),
        ({"total_cost_usd": 0, "subtype": "error_from_a_newer_cli"}, 0, "incomplete cost"),
    ],
)
def test_builder_refuses_unaccounted_spend_and_keeps_failed_pass(
    tmp_path,
    monkeypatch,
    cost_fields,
    status,
    reason,
):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    sessions, _ = _build_harness(monkeypatch)

    class UnverifiedSession(run.ClaudeSession):
        def send(self, prompt, log, timeout):
            result = super().send(prompt, log, timeout)
            init, terminal = map(json.loads, self.transcript.read_text().splitlines())
            terminal.pop("total_cost_usd")
            if cost_fields is None:
                log.results = 0
                _transcript(self.transcript, [])
            else:
                _transcript(self.transcript, [init, {**terminal, **cost_fields}])
            return result

        def close(self):
            return status

    monkeypatch.setattr(run, "ClaudeSession", UnverifiedSession)
    with pytest.raises(pages.BuildError, match=reason):
        pages.build_pages(
            _inputs(tmp_path),
            ARM_ENV,
            pages.BuildSettings(4, 4, 0.5),
            model="builder",
            effort="high",
            total_budget_usd=0.5,
        )

    assert len(sessions) == 1
    (staged,) = (tmp_path / "out" / "pages").iterdir()
    refusal = json.loads((staged / "build-refused.json").read_text())
    expected_cost = 0.60 if cost_fields == {"total_cost_usd": 0.60} else None
    debit = 0.5 if expected_cost is None else expected_cost
    assert refusal["budget_committed_usd"] == debit
    (failed,) = refusal["sessions"]
    assert failed["status"] == "failed"
    assert failed["cost_usd"] == expected_cost
    assert failed["spend_verified"] is (expected_cost is not None)
    assert failed["budget_debit_usd"] == debit
    assert json.loads((staged / "sessions" / "pass-1" / "session.json").read_text()) == failed


def test_changed_billing_source_keeps_the_full_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    sessions, _ = _build_harness(monkeypatch)

    class ChangedBilling(run.ClaudeSession):
        def send(self, prompt, log, timeout):
            reply = super().send(prompt, log, timeout)
            init, terminal = map(json.loads, self.transcript.read_text().splitlines())
            _transcript(
                self.transcript, [init, {**init, "apiKeySource": "ANTHROPIC_API_KEY"}, terminal]
            )
            return reply

    monkeypatch.setattr(run, "ClaudeSession", ChangedBilling)
    with pytest.raises(pages.BuildError, match="billing context"):
        pages.build_pages(
            _inputs(tmp_path),
            ARM_ENV,
            pages.BuildSettings(4, 4, 0.5),
            model="builder",
            effort="high",
            total_budget_usd=1,
        )
    (session,) = sessions
    receipt = json.loads((session.cwd.parent / "build-refused.json").read_text())
    assert receipt["budget_committed_usd"] == 0.5
    assert receipt["sessions"][0]["cost_usd"] is None


def test_interrupted_builder_keeps_the_exact_prelaunch_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    sessions, _ = _build_harness(monkeypatch)
    cap = 1.23456789
    observed = {}

    class Interrupted(run.ClaudeSession):
        def __init__(self, argv, env, cwd, transcript, **kwargs):
            observed.update(json.loads((transcript.parent / "session.json").read_text()))
            super().__init__(argv, env, cwd, transcript, **kwargs)

        def send(self, *_args):
            raise KeyboardInterrupt

    monkeypatch.setattr(run, "ClaudeSession", Interrupted)
    with pytest.raises(KeyboardInterrupt):
        pages.build_pages(
            _inputs(tmp_path),
            ARM_ENV,
            pages.BuildSettings(4, 4, cap),
            model="builder",
            effort="high",
            total_budget_usd=cap,
        )
    (session,) = sessions
    assert float(session.argv[session.argv.index("--max-budget-usd") + 1]) == cap
    assert observed["budget_debit_usd"] == cap
    assert observed["cost_usd"] is None
    refusal = json.loads((session.cwd.parent / "build-refused.json").read_text())
    assert refusal["budget_committed_usd"] == cap
    assert refusal["sessions"][0]["cost_usd"] is None


def test_source_archive_cannot_inherit_a_clean_product_revision(tmp_path):
    with pytest.raises(SystemExit, match="product"):
        run.record.checkout_state(tmp_path, require_checkout=True)


def _hide_exclude(repo, home):
    _write(repo / "module.py", "value = 1")
    _write(repo / ".git" / "info" / "exclude", "module.py\n")


def _hide_global_exclude(repo, home):
    _write(repo / "module.py", "value = 1")
    _write(home / "ignore", "module.py\n")
    subprocess.run(
        ["git", "config", "core.excludesFile", str(home / "ignore")], cwd=repo, check=True
    )


def _hide_untracked_setting(repo, home):
    subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=repo, check=True)
    _write(repo / "module.py", "value = 1")


def _hide_assume_unchanged(repo, home):
    _write(repo / "tracked.py", "value = 2")
    subprocess.run(
        ["git", "update-index", "--assume-unchanged", "tracked.py"], cwd=repo, check=True
    )


@pytest.mark.parametrize(
    "hide", [_hide_exclude, _hide_global_exclude, _hide_untracked_setting, _hide_assume_unchanged]
)
def test_locally_hidden_product_change_invalidates_the_comparison(tmp_path, monkeypatch, hide):
    repo, home = tmp_path / "product", tmp_path / "home"
    home.mkdir()
    _write(repo / "tracked.py", "value = 1")
    _write(repo / ".gitignore", "build/\n")
    for args in (
        ["init", "--quiet"],
        ["add", "."],
        ["-c", "user.name=Sample", "-c", "user.email=sample@example.invalid"]
        + ["-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    _write(repo / "build" / "generated.py", "value = 3")
    assert not run.record.checkout_state(repo, require_checkout=True)["product_dirty"]
    hide(repo, home)
    assert run.record.checkout_state(repo, require_checkout=True)["product_dirty"]
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    assert run.record.checkout_state(repo, require_checkout=True)["product_dirty"]


@pytest.mark.parametrize(("cost", "total"), [(0, 0.5), (0.13454, 0.63451)])
def test_builder_debits_verified_cost_at_full_precision(tmp_path, monkeypatch, cost, total):
    monkeypatch.setattr(workspace, "RUN_ROOT", tmp_path / "out")
    sessions, _ = _build_harness(monkeypatch)

    class ReportedCostSession(run.ClaudeSession):
        def send(self, prompt, log, timeout):
            result = super().send(prompt, log, timeout)
            if len(sessions) == 1:
                init, terminal = map(json.loads, self.transcript.read_text().splitlines())
                _transcript(self.transcript, [init, {**terminal, "total_cost_usd": cost}])
            return result

    monkeypatch.setattr(run, "ClaudeSession", ReportedCostSession)
    args = (_inputs(tmp_path), ARM_ENV, pages.BuildSettings(4, 4, 0.5))
    if cost:
        with pytest.raises(pages.BuildError, match="total budget refuses subject pages pass 2"):
            pages.build_pages(*args, model="builder", effort="high", total_budget_usd=total)
        assert len(sessions) == 1
        (staged,) = (tmp_path / "out" / "pages").iterdir()
        receipt = json.loads((staged / "build-refused.json").read_text())
        assert receipt["budget_committed_usd"] == cost
    else:
        built = pages.build_pages(*args, model="builder", effort="high", total_budget_usd=total)
        assert len(sessions) == 2
        receipt = json.loads((built / "build.json").read_text())
        assert receipt["total_cost_usd"] == 0.1
    assert receipt["sessions"][0]["spend_verified"] is True
    assert receipt["sessions"][0]["cost_usd"] == cost


def test_builder_keeps_status_of_an_exited_child(tmp_path):
    import sys

    child = run.ClaudeSession(
        [sys.executable, "-c", "raise SystemExit(7)"],
        {},
        tmp_path,
        tmp_path / "session.jsonl",
        model="builder",
        exomem=True,
    )
    assert child.close() == 7
