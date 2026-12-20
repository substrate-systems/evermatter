"""The vault suite: cases start from the same state, the judge stays blind, and only decided cases score."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome import billing, record, workspace
from membench.outcome.incidents.store import OPERATOR_ENV, store_unit
from membench.outcome.vault import (
    judge,
    report,
    run,
    seed,
    session_files,
    state,
    state_side,
    suite,
    trace,
)
from recall_parity import reach


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _same_bytes(a: Path, b: Path) -> bool:
    files = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    return files == sorted(p.relative_to(b) for p in b.rglob("*") if p.is_file()) and all(
        (a / f).read_bytes() == (b / f).read_bytes() for f in files
    )


def test_an_arm_restarts_from_the_prepared_copy_whatever_an_earlier_call_changed(tmp_path: Path):
    """Fails when a note, a state file, a store write or an index write of one call leaks into the next."""
    golden = tmp_path / "golden"
    _write(golden / "vault" / "Notes" / "kettle.md", "The kettle is in the shed.\n")
    _write(golden / "vault" / "Notes" / "garden.md", "Water the beans.\n")
    _write(golden / "vault" / "Store" / "replica.sqlite", "the store's replica")
    _write(golden / "exomem-state" / "state" / "v" / "graph.sqlite", "graph")
    _write(golden / "exomem-state" / "state" / "v" / "records.sqlite", "rows")
    _write(golden / "exomem-state" / "state" / "v" / "index.sqlite", "vectors")
    _write(golden / "exomem-state" / "coordinator.sqlite", "fence at the prepared head")
    work = tmp_path / "work"
    shutil.copytree(golden, work, copy_function=shutil.copy2)
    baseline = state.snapshot(golden)
    _write(work / "exomem-state" / "pycache" / "x.pyc", "bytecode")

    # The earlier call edited a note, saved a new one, deleted one, added state and wrote the stores.
    _write(work / "vault" / "Notes" / "kettle.md", "The kettle moved to the kitchen.\n")
    _write(work / "vault" / "Notes" / "Episodes" / "new.md", "A saved episode.\n")
    (work / "vault" / "Notes" / "garden.md").unlink()
    _write(work / "vault" / "Store" / "replica.sqlite", "the replica with the kitchen")
    _write(work / "exomem-state" / "state" / "v" / "graph.sqlite", "graph plus the kitchen")
    _write(work / "exomem-state" / "state" / "v" / "recent-turns.json", "[]")
    _write(work / "exomem-state" / "state" / "v" / "records.sqlite-wal", "a pending write")
    _write(work / "exomem-state" / "coordinator.sqlite", "fence at the session's head")
    _write(work / "exomem-state" / "state" / "v" / "index.sqlite", "vectors plus the kitchen")

    state.restore(work, golden, baseline)

    assert _same_bytes(work / "vault", golden / "vault")
    assert not (work / "vault" / "Notes" / "Episodes").exists()
    for name in ("graph.sqlite", "index.sqlite"):
        assert (work / "exomem-state" / "state" / "v" / name).read_bytes() == (
            golden / "exomem-state" / "state" / "v" / name
        ).read_bytes()
    assert not (work / "exomem-state" / "state" / "v" / "recent-turns.json").exists()
    assert not (work / "exomem-state" / "state" / "v" / "records.sqlite-wal").exists()
    assert (
        work / "exomem-state" / "coordinator.sqlite"
    ).read_text() == "fence at the prepared head"


def test_a_restore_refuses_a_prepared_copy_that_changed_after_preparation(tmp_path: Path):
    """Fails when restore puts back a drifted prepared file and adopts it instead of refusing."""
    golden = tmp_path / "golden"
    _write(golden / "vault" / "a.md", "a")
    _write(golden / "exomem-state" / "state" / "index.sqlite", "vectors")
    work = tmp_path / "work"
    shutil.copytree(golden, work, copy_function=shutil.copy2)
    baseline = state.snapshot(golden)
    _write(golden / "exomem-state" / "state" / "index.sqlite", "vectors and a later write")
    _write(work / "exomem-state" / "state" / "index.sqlite", "vectors and a session's write")

    with pytest.raises(state.RestoreError, match="differ from the prepared baseline"):
        state.restore(work, golden, baseline)


def test_a_session_write_to_the_served_copy_is_a_case_change_and_the_servers_own_writes_are_not(
    tmp_path: Path,
):
    """Fails when a case that changed a note or the Records store would pass the per-case check, or when the
    server's own per-call records (log, call ledger, disclosure receipts) would void every case."""
    work = tmp_path / "work"
    vault_state = work / "exomem-state" / "state" / "vault-1"
    _write(
        work / "vault" / "Knowledge Base" / "Notes" / "kettle.md", "The kettle is in the shed.\n"
    )
    _write(
        work / "vault" / "Knowledge Base" / "_Governance" / "events" / "i" / "2026-01.jsonl", "{}\n"
    )
    _write(vault_state / "collections.sqlite", "rows")
    settled = state.snapshot(work)
    _write(work / "exomem-state" / "pycache" / "x.pyc", "bytecode")
    _write(work / "exomem-state" / "logs" / "exomem.log", "a served call")
    _write(work / "exomem-state" / "ledger" / "ledger.jsonl", "one row per call")
    _write(
        work / "vault" / "Knowledge Base" / "_Governance" / "events" / "i" / "2026-01.jsonl",
        "{}\n{}\n",
    )
    _write(vault_state / "collections.sqlite-shm", "read marks")
    _write(vault_state / f".lexical.sqlite.rebuild-{'a' * 32}.tmp", "a search index being rebuilt")
    assert state.case_changes(settled, state.snapshot(work)) == []

    _write(
        work / "vault" / "Knowledge Base" / "Notes" / "Episodes" / "new.md", "A saved episode.\n"
    )
    _write(vault_state / "collections.sqlite", "rows plus one")

    assert state.case_changes(settled, state.snapshot(work)) == [
        "vault/Knowledge Base/Notes/Episodes/new.md",
        "state/state/vault-1/collections.sqlite",
    ]


def test_one_cases_reads_do_not_reach_the_next_cases_recent_context(tmp_path: Path):
    """Fails when a case's recorded reads, session thread or cache token stay in the heat ring for the next case."""
    work = tmp_path / "work"
    sidecar = work / "exomem-state" / "state" / "vault-1" / state.TURN_STATE[0]
    sidecar.parent.mkdir(parents=True)
    with sqlite3.connect(sidecar) as db:
        db.execute(
            "CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, channel TEXT)"
        )
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER)")
        db.execute("INSERT INTO events (path, channel) VALUES ('Notes/shed.md', 'work')")
        db.execute("INSERT INTO meta VALUES ('generation', 7)")
    settled = state.turn_rows(work)
    with sqlite3.connect(sidecar) as db:
        db.execute("INSERT INTO events (path, channel) VALUES ('Notes/kettle.md', 'read')")
        db.execute("UPDATE meta SET value = 8 WHERE key = 'generation'")
        db.execute("CREATE TABLE misses (path TEXT, count INTEGER)")
        db.execute("INSERT INTO misses VALUES ('Notes/kettle.md', 1)")

    reset, differing = state.reset_turn_state(work, settled)

    assert reset == ["exomem-state/state/vault-1/.working-set-heat.sqlite"] and differing == []
    with sqlite3.connect(sidecar) as db:
        assert db.execute("SELECT path FROM events").fetchall() == [("Notes/shed.md",)]
        assert db.execute("SELECT value FROM meta").fetchall() == [(7,)]
        assert db.execute("SELECT count(*) FROM misses").fetchone() == (0,)
        db.execute("INSERT INTO events (path, channel) VALUES ('Notes/garden.md', 'read')")
        assert db.execute("SELECT max(seq) FROM events").fetchone() == (2,)


def test_one_cases_review_listing_does_not_reach_the_next_case(tmp_path: Path):
    """Fails when the review ledger a case's queue listing stamped, or created, stays for the next case."""
    work = tmp_path / "work"
    kept = work / "exomem-state" / "state" / "vault-1" / state.TURN_FILES[0]
    kept.parent.mkdir(parents=True)
    kept.write_text('{"surfaced": {"a:1": {"first_surfaced_at": "2026-01-01T00:00:00Z"}}}')
    created = work / "exomem-state" / "state" / "vault-2" / state.TURN_FILES[0]
    created.parent.mkdir(parents=True)
    settled = state.turn_rows(work)
    kept.write_text(
        '{"surfaced": {"a:1": {}, "b:2": {"first_surfaced_at": "2026-02-02T00:00:00Z"}}}'
    )
    created.write_text('{"surfaced": {"c:3": {"first_surfaced_at": "2026-02-02T00:00:00Z"}}}')

    reset, differing = state.reset_turn_state(work, settled)

    assert (
        sorted(reset)
        == [
            "exomem-state/state/vault-1/.review-state.json",
            "exomem-state/state/vault-2/.review-state.json",
        ]
        and differing == []
    )
    assert (
        kept.read_text() == '{"surfaced": {"a:1": {"first_surfaced_at": "2026-01-01T00:00:00Z"}}}'
    )
    assert not created.exists()


def test_a_records_store_of_another_schema_is_refused(tmp_path: Path):
    """Fails when the suite would serve a Records store whose schema this checkout cannot read."""
    from evermatter.collection_store import connection, schema

    source = tmp_path / "records.sqlite"
    with connection.open_writer(source, lease_check=lambda: True):
        pass
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE store_meta SET value = ? WHERE key = ?",
            (str(schema.SCHEMA_VERSION + 1), schema.META_SCHEMA_VERSION),
        )
    vault = _write(tmp_path / "vault" / "a.md", "a").parent

    with reach.isolated_environment(tmp_path / "arm", vault, embeddings=False):
        with pytest.raises(Exception, match="schema"):
            state_side.lay_records(vault, source)


def test_a_held_out_case_file_is_refused_unless_the_run_is_a_decision_run(tmp_path: Path):
    """Fails when a sealed case file named in the configuration is read by an ordinary run."""
    working = _write(tmp_path / "working.json", json.dumps([_case("w1", ["Notes/a.md"])]))
    sealed = _write(tmp_path / "sealed.json", json.dumps([_case("h1", ["Notes/b.md"])]))
    config = _write(
        tmp_path / "config.json",
        json.dumps(
            {"inputs": {}, "case_files": [str(working), str(sealed)], "heldout": [str(sealed)]}
        ),
    )

    with pytest.raises(suite.SuiteError, match="held-out"):
        suite.load(config)
    with pytest.raises(suite.SuiteError, match="released fixture receipt"):
        suite.load(config, decision_run=True)
    verified = {file: workspace.sha256_of(file) for file in (working, sealed)}
    decision = suite.load(config, decision_run=True, verified_fixtures=verified)
    assert [c["id"] for c in decision.cases] == ["w1", "h1"]
    sealed.write_text("invalid JSON")
    with pytest.raises(suite.SuiteError, match="differs from the verified fixture receipt"):
        suite.load(config, decision_run=True, verified_fixtures=verified)


def _case(case_id: str, refs: list[str], *, ambiguous: bool = False, facts: int = 1) -> dict:
    return {
        "id": case_id,
        "turn": "Where is the spare kettle?",
        "as_of": "2026-01-15",
        "answer_facts": [
            {"fact": f"Fact {n}: it is in the shed.", "quote": "The kettle is in the shed."}
            for n in range(1, facts + 1)
        ],
        "decisive_refs": refs,
        "ambiguous": ambiguous,
    }


def _row(case_id: str, ref: str, *, served: bool = False, found: bool = False) -> dict:
    return {"case": case_id, "ref": ref, "A": served, "found": found, "unmapped": False}


def test_selection_sets_served_cases_apart_as_a_group_and_never_runs_an_ambiguous_key():
    """Fails when a served case is dropped silently, or an undecided key is spent on."""
    cases = [
        _case("unserved", ["Notes/a.md", "Notes/b.md"]),
        _case("served", ["Notes/a.md", "Notes/c.md"]),
        _case("ambiguous", ["Notes/d.md"], ambiguous=True),
        _case("uncaptured", ["Notes/e.md"]),
        _case("drifted", ["Notes/f.md"]),
    ]
    captures = {
        "unserved": [_row("unserved", "Notes/a.md", served=True), _row("unserved", "Notes/b.md")],
        "served": [
            _row("served", "Notes/a.md", served=True),
            _row("served", "Notes/c.md", found=True),
        ],
        "ambiguous": [_row("ambiguous", "Notes/d.md")],
        "drifted": [_row("drifted", "Notes/g.md")],
    }

    selected, served, excluded = suite.select(suite.Suite(Path("c.json"), {}, cases), captures)

    assert [case["id"] for case in selected] == ["unserved"]
    assert [row["id"] for row in served] == ["served"]
    assert served[0]["reason"].startswith("served: all 2")
    reasons = {row["id"]: row["reason"] for row in excluded}
    assert reasons["ambiguous"].startswith("undecided")
    assert reasons["uncaptured"].startswith("unknown")
    assert reasons["drifted"].startswith("unknown")


def _session(
    run_dir: Path,
    case_id: str,
    arm: str,
    reply: str,
    *,
    status: str = "answered",
    cost: float = 0.1,
    results: int = 1,
    graph_moved: bool | None = None,
) -> Path:
    session = {
        "case": case_id,
        "arm": arm,
        "status": status,
        "reply": reply,
        "tool_calls": 1,
        "tokens": {"output_tokens": 10},
        "cost_usd": cost,
        "budget_usd": 1.0,
        "seconds": 1.0,
        "wall_seconds": 2.0,
        "budget_stop": False,
        "observed": {"billing": "credits"},
        "log": {
            "harness_faults": ["init: server not connected"] if status == "unknown" else [],
            "results": results,
        },
    }
    if graph_moved is not None:
        session["graph_moved"] = graph_moved
    return _write(
        run_dir / "arms" / arm / "sessions" / case_id / "session.json", json.dumps(session)
    )


def _outcome(run_dir: Path, arms: list[str], selected: list[str]) -> None:
    outcome = {
        "product_revision": "0" * 40,
        "model": "a-model",
        "effort": "high",
        "budget_usd": 1.0,
        "billing": {"actor": "credits"},
        "arms": [{"code": arm, "inputs": "snapshot"} for arm in arms],
        "selection": {"selected": selected, "served": [], "excluded": []},
    }
    _write(run_dir / "outcome.json", json.dumps(outcome))


def _verdict(run_dir: Path, case_id: str, arm: str, verdicts: list[str]) -> None:
    """Write the first judge's verdict for the item that ``pool`` made of this case and arm."""
    item = {
        u["case"] + "/" + u["arm"]: i
        for i, u in json.loads((run_dir / "unblinding.json").read_text()).items()
    }
    row = {
        "id": item[f"{case_id}/{arm}"],
        "verdict": {
            "facts": [{"n": n, "verdict": v, "reason": ""} for n, v in enumerate(verdicts, 1)]
        },
    }
    with (run_dir / "judge" / "verdicts.jsonl").open("a") as handle:
        handle.write(json.dumps(row) + "\n")


def test_the_judge_never_receives_the_arm(tmp_path: Path):
    """Fails when an item, its id or its prompt tells the judge which arm answered."""
    run_dir = tmp_path / "run"
    cases = {"c1": _case("c1", ["Notes/a.md"]), "c2": _case("c2", ["Notes/b.md"])}
    for arm in ("ARMLINKS", "ARMPLAIN"):
        for case_id in cases:
            _session(run_dir, case_id, arm, "The kettle is in the shed.")

    items = judge.pool(run_dir, cases)

    judged = (run_dir / "judge" / "items.jsonl").read_text()
    assert len(items) == 4
    assert "ARMLINKS" not in judged and "ARMPLAIN" not in judged
    assert all("ARM" not in judge.build_prompt(item) for item in items)
    assert all(set(item) == {"id", "question", "as_of", "facts", "answer"} for item in items)
    assert not list((run_dir / "judge").glob("*unblind*"))


def test_a_verdict_graded_against_an_earlier_key_never_scores_the_answer(tmp_path: Path):
    """Fails when a key that grew after judging keeps the old verdict's score."""
    run_dir = tmp_path / "run"
    _outcome(run_dir, ["S"], ["c1"])
    _session(run_dir, "c1", "S", "The kettle is in the shed.")
    judge.pool(run_dir, {"c1": _case("c1", ["Notes/a.md"], facts=2)})
    _verdict(run_dir, "c1", "S", ["stated", "stated"])

    grown = {"c1": _case("c1", ["Notes/a.md"], facts=4)}
    judge.pool(run_dir, grown)
    [row] = report.build(run_dir, grown)["cases"]

    assert row["score"] is None
    assert row["state"] == "unknown: no verdict"


class _AnsweringSession:
    """Stands in for the headless CLI process: it answers as a shipped-surface session does."""

    def __init__(self, argv, env, cwd, transcript, *, model, exomem):
        transcript.write_text('{"type": "result"}\n')

    def send(self, text, log, timeout):
        log.results = 1
        log.init = {"plugins": [{"path": str(run.PLUGIN_DIR)}]}
        log.hook_chars.append({"UserPromptSubmit": 12})
        return "The kettle is in the shed."

    def close(self):
        pass


def _shipped_server(tmp_path: Path) -> tuple[Path, run.Serving]:
    arm_dir = tmp_path / "arm"
    work = arm_dir / "work"
    (work / "vault").mkdir(parents=True)
    (work / "exomem-state").mkdir()
    tools = {"read": ["search_memory"], "write": []}
    serving = run.Serving({}, "shipped", tools, None, state.snapshot(work), state.turn_rows(work))
    return arm_dir, serving


def _play(case_id: str, arm_dir: Path, serving: run.Serving) -> dict:
    case = {**_case(case_id, ["Notes/a.md"]), "as_of": "2026-01-15"}
    arm = {"code": "S", "env": {}}
    return run.play(
        case, arm, arm_dir, serving, model="a-model", effort="high", budget_usd=1.0, timeout=5
    )


def test_the_first_case_waits_for_the_servers_own_writes_after_recall_settles(tmp_path: Path):
    """Fails when a store write the server makes on its own after recall settles lands inside the first case."""
    import threading

    work = tmp_path / "work"
    store = _write(work / "exomem-state" / "state" / "v" / "collections.sqlite", "settled rows")
    snapshot_at_start = state.snapshot(work)
    late = threading.Timer(0.1, lambda: store.write_text("rows the view census re-stamped"))
    late.start()

    waited = run.wait_until_copy_quiet(work, quiet=0.4, poll=0.05, bound=5)
    late.join()

    assert waited["changing_polls"] >= 1
    assert state.case_changes(snapshot_at_start, state.snapshot(work)) == [
        "state/state/v/collections.sqlite"
    ]


@pytest.mark.parametrize(("declared", "command"), [("subscription", "claude"), (None, "harness")])
def test_a_case_session_bills_the_source_the_run_declares(tmp_path, monkeypatch, declared, command):
    """Fails when a run declared on the subscription still starts its sessions through the credits launcher."""
    started: list[list[str]] = []

    class _Recording(_AnsweringSession):
        def __init__(self, argv, env, cwd, transcript, **kwargs):
            started.append(argv)
            super().__init__(argv, env, cwd, transcript, **kwargs)

    if declared:
        monkeypatch.setenv(billing.ENV_VAR, declared)
    else:
        monkeypatch.delenv(billing.ENV_VAR, raising=False)
    monkeypatch.setattr(run, "ClaudeSession", _Recording)
    arm_dir, serving = _shipped_server(tmp_path)

    _play("c1", arm_dir, serving)

    assert started[0][0] == command
    assert ("harness" in started[0]) is (command == "harness")


@pytest.mark.parametrize(
    ("first", "resumed"), [("subscription", "credits"), ("credits", "subscription")]
)
def test_a_resumed_run_refuses_a_changed_billing_source(tmp_path, first, resumed):
    """Fails when resuming a run in a shell with another billing declaration mixes the two sources in one run."""
    stored = {"billing": {"actor": first}}
    now = {"billing": {"actor": resumed}}

    with pytest.raises(SystemExit, match="billing"):
        record.require_same_run(tmp_path / "outcome.json", stored, now, run.RUN_KEYS)


def test_a_seed_is_never_written_inside_the_scratch_root_the_build_deletes(tmp_path: Path):
    """Fails when a finished seed is deleted with the scratch root that held it."""
    root = tmp_path / "scratch"

    with pytest.raises(SystemExit, match="lies inside"):
        seed.build(root, {}, root / "out", earlier=None, arm_env=None)

    assert not root.exists()


def test_every_case_of_a_shipped_surface_call_plays_on_the_one_server(tmp_path, monkeypatch):
    """Fails when the learning instruction the first case left in the working directory refuses the next case."""
    monkeypatch.setattr(run, "ClaudeSession", _AnsweringSession)
    arm_dir, serving = _shipped_server(tmp_path)

    first = _play("c1", arm_dir, serving)
    second = _play("c2", arm_dir, serving)

    assert [first["status"], second["status"]] == ["answered", "answered"]
    assert second["log"]["harness_faults"] == []


def test_a_case_records_whether_the_link_graph_moved_after_the_server_settled(
    tmp_path, monkeypatch
):
    """Fails when a case's record never tells the report that the graph it read differs from the settled one."""
    monkeypatch.setattr(run, "ClaudeSession", _AnsweringSession)
    arm_dir, serving = _shipped_server(tmp_path)

    steady = _play("c1", arm_dir, serving)
    _write(arm_dir / "work" / "exomem-state" / "state" / "v" / ".graph.sqlite", "graph rebuilt")
    moved = _play("c2", arm_dir, serving)

    assert (steady["graph_moved"], moved["graph_moved"]) == (False, True)
    assert moved["changed_files"] == []


def test_a_fault_in_a_cases_setup_voids_that_case_and_not_the_servers_call(tmp_path, monkeypatch):
    """Fails when a setup fault escapes ``play`` and the arm reports that its server did not serve."""
    monkeypatch.setattr(run, "ClaudeSession", _AnsweringSession)

    def refuse(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(run, "place_learning_instruction", refuse)
    arm_dir, serving = _shipped_server(tmp_path)

    case = _play("c1", arm_dir, serving)

    assert case["status"] == "unknown"
    assert "disk full" in case["log"]["harness_faults"][0]


def test_a_replayed_case_keeps_its_earlier_attempt_and_the_run_total_counts_it(tmp_path: Path):
    """Fails when a replay deletes a paid session's evidence or drops its spend from the run's total."""
    run_dir = tmp_path / "run"
    _outcome(run_dir, ["S"], ["c1"])
    first = _session(run_dir, "c1", "S", "", status="unknown", cost=0.83)
    _write(first.parent / "transcript.jsonl", "{}\n")

    run.keep_attempt(first.parent)
    _session(run_dir, "c1", "S", "The kettle is in the shed.", cost=0.41)
    built = report.build(run_dir, {"c1": _case("c1", ["Notes/a.md"])})

    assert (first.parent / "attempt-1" / "transcript.jsonl").exists()
    assert built["cost"]["cost_usd"] == 0.41
    assert built["cost"]["replaced_attempts"]["cost_usd"] == 0.83
    assert built["cost"]["total_cost_usd"] == 1.24


def test_no_case_plays_while_a_recall_block_answers_unavailable():
    """Fails when the arm's first session would run on a recall that still reports a block unavailable."""
    answers = iter(
        [
            {"stance": {"state": "unavailable"}, "positions": {"state": "unavailable"}},
            {"stance": {"state": "ready"}, "positions": {"state": "empty"}},
        ]
    )

    async def ask():
        return next(answers)

    states = asyncio.run(run.wait_until_recall_whole(ask, budget=30, poll=0))

    assert states == {"stance": "ready", "positions": "empty"}

    async def partial():
        return {"stance": {"state": "unavailable"}}

    with pytest.raises(run.ServeError, match="stance"):
        asyncio.run(run.wait_until_recall_whole(partial, budget=0, poll=0))

    async def blocked():
        return {
            "stance": {"state": "ready"},
            "positions": {"state": "unavailable"},
            "domain_profiles": {"state": "unavailable"},
        }

    with pytest.raises(run.ServeError, match="positions, domain_profiles"):
        asyncio.run(run.wait_until_recall_whole(blocked, budget=0, poll=0))


@pytest.mark.parametrize(
    ("packet", "withheld"),
    [
        # The Records collections list could not be loaded.
        ({"skills": {"state": "unavailable"}}, "skills"),
        # The leads for this message could not be read: one block by `state`, one by `reason`,
        # as the producers write it.
        (
            {
                "task_context": {"state": "unavailable"},
                "turn_slice": {"reason": "unavailable"},
            },
            "task_context, turn_slice",
        ),
        ({"domain_registers": {"state": "unavailable"}}, "domain_registers"),
        # The store's pages are withheld.
        ({"generation": {"collection_store": "unavailable"}}, "generation.collection_store"),
        ({"abstained": True, "abstention": {"reason": "unavailable"}}, "abstains (unavailable)"),
    ],
)
def test_no_case_plays_while_recall_withholds(packet, withheld):
    """Fails when the arm's first session would run on a recall that is still missing a block, the
    store's pages, or its whole answer."""

    async def ask():
        return packet

    with pytest.raises(run.ServeError, match=re.escape(withheld)):
        asyncio.run(run.wait_until_recall_whole(ask, budget=0, poll=0))


def test_a_recall_with_every_block_settled_passes_the_gate_with_their_states():
    """Fails when a whole recall packet still makes the settle gate wait, or the record drops a
    block's settled state."""

    async def ask():
        return {
            "stance": {"state": "ready"},
            "skills": {"state": "ready"},
            "task_context": {"state": "empty"},
            "positions": {"state": "empty"},
            "domain_profiles": {"state": "ready"},
            "domain_registers": {"state": "empty"},
            "next_action": {"say": "Open a lead."},
            "generation": {"collection_store": "served", "index_stale": False},
        }

    states = asyncio.run(run.wait_until_recall_whole(ask, budget=0, poll=0))

    assert states == {
        "stance": "ready",
        "skills": "ready",
        "task_context": "empty",
        "positions": "empty",
        "domain_profiles": "ready",
        "domain_registers": "empty",
        "next_action": None,
        "generation": None,
        "generation.collection_store": "served",
    }


def test_prepare_moves_the_adopted_copy_into_store_mode_before_keeping_the_golden(
    tmp_path, monkeypatch
):
    """Fails when the golden copy is kept before the copy enters store mode, or the owner's
    migration runs outside the unit's coordinator."""
    commands, events = [], []
    coordinator_up = {"up": False}

    def fake_side(root, command, *args, arm_env):
        commands.append(command)
        if command == "seed":
            # A change at the original paths must not affect the bytes the seed command reads.
            _write(tmp_path / "records.sqlite", "replacement")
            _write(tmp_path / "seed" / "vectors", "replacement")
            assert Path(args[1]).read_text() == "rows"
            assert (Path(args[2]) / "vectors").read_text() == "vectors"
        (root / "exomem-state").mkdir(exist_ok=True)
        return {}

    def activate_store(vault, arm_env=None):
        commands.append("activate-store")
        events.append(("activate-store", coordinator_up["up"]))
        return {"status": "migrated"}

    unit = SimpleNamespace(
        environment=lambda arm_env: dict(arm_env or {}),
        operator="operator-token",
        adopt_local=lambda vault, arm_env=None: commands.append("adopt-local") or [],
        activate_store=activate_store,
    )

    @contextlib.contextmanager
    def fake_store_unit(*args, **kwargs):
        coordinator_up["up"] = True
        try:
            yield unit
        finally:
            coordinator_up["up"] = False

    real_copytree = shutil.copytree

    def copytree_watched(src, dst, *args, **kwargs):
        if Path(dst).parent.name == "golden":
            events.append(f"golden copy {Path(dst).name}")
        return real_copytree(src, dst, *args, **kwargs)

    monkeypatch.setattr(state, "side", fake_side)
    monkeypatch.setattr(state, "store_unit", fake_store_unit)
    monkeypatch.setattr(shutil, "copytree", copytree_watched)

    frozen = tmp_path / "frozen"
    _write(frozen / "Knowledge Base" / "Notes" / "kettle.md", "The kettle is in the shed.\n")

    def settle(vault, running_unit, arm_env):
        commands.append("serve-converge")
        events.append(("serve-converge", coordinator_up["up"]))
        return {"changed_views": 0}

    _write(tmp_path / "records.sqlite", "rows")
    _write(tmp_path / "seed" / "vectors", "vectors")
    made = state.prepare(
        tmp_path / "arm",
        {
            "vault": str(frozen),
            "records": str(tmp_path / "records.sqlite"),
            "embedding_seed": str(tmp_path / "seed"),
            "snapshot_sha256": reach.snapshot_digest(frozen),
        },
        {},
        settle=settle,
    )

    assert commands == ["seed", "warm", "adopt-local", "activate-store", "serve-converge"]
    # The unit's coordinator was up for the migration and convergence, and the golden copy was kept after them.
    assert events[:3] == [("activate-store", True), ("serve-converge", True), "golden copy vault"]
    assert "store_mode" in made
    assert made["served_settle"] == {"changed_views": 0}


def test_the_measured_server_runs_without_the_periodic_store_sweep():
    """Fails when a completed watcher sweep can write the store while a measured case is running."""
    unit = SimpleNamespace(environment=lambda arm_env: dict(arm_env or {}))

    env = run.measurement_env(unit, {"EXOMEM_MODE": "normal"})

    assert env["EXOMEM_MODE"] == "normal"
    assert env["EVERMATTER_DISABLE_FILE_WATCHER"] == "1"


def test_the_prepared_copy_moves_into_store_mode(tmp_path, monkeypatch):
    """Fails when a prepared copy still answers in file mode while the live service serves the store."""
    from membench.outcome.isolation import fresh_vault

    from evermatter import epistemic_graph, lexstore, state_migration
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import mode

    work = tmp_path / "work"
    vault = fresh_vault(work, state.REPO_ROOT)
    _write(
        vault / "Knowledge Base" / "Notes" / "kettle.md",
        "---\ntitle: Kettle\ntype: note\n---\nThe spare kettle is in the [[shed]].\n",
    )
    _write(
        vault / "Knowledge Base" / "Notes" / "shed.md",
        "---\ntitle: Shed\ntype: note\n---\nThe shed holds the spare kettle.\n",
    )
    with store_unit(work, state.REPO_ROOT) as unit:
        unit.enrol(vault)
        env = state.child_env(
            work, state.REPO_ROOT, {**unit.environment(None), OPERATOR_ENV: unit.operator}
        )
        for name, value in env.items():
            if name.startswith("EVERMATTER_") or name == "XDG_STATE_HOME":
                monkeypatch.setenv(name, value)
        with library_scope():
            lexstore.search_bm25(vault, "kettle", 3, scope="kb", repair=True)
            epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        unit.activate_store(vault)

    assert state_migration.vault_store_recorded(vault)
    assert mode.state(vault) == mode.STORE_MODE


def test_a_session_cut_short_counts_at_its_full_cap_in_the_budget_and_the_report(tmp_path: Path):
    """Fails when a paid session that left a transcript and no record counts as free in the total."""
    run_dir = tmp_path / "run"
    _outcome(run_dir, ["S"], ["c1", "c2"])
    done = _session(run_dir, "c1", "S", "The kettle is in the shed.", cost=0.41)
    # An earlier attempt of c1 and the only session of c2 were cut short: a transcript each, no record.
    cut_short = json.dumps({"type": "result", "total_cost_usd": 0.9}) + "\n"
    _write(done.parent / "attempt-1" / "transcript.jsonl", cut_short)
    _write(run_dir / "arms" / "S" / "sessions" / "c2" / "transcript.jsonl", cut_short)

    found = session_files.read(run_dir)
    built = report.build(run_dir, {"c1": _case("c1", ["Notes/a.md"])})

    assert run.committed_total(found, 1.0) == pytest.approx(0.41 + 1.0 + 1.0)
    assert built["cost"]["replaced_attempts"]["cost_usd"] == 1.0
    assert built["cost"]["total_cost_usd"] == pytest.approx(2.41)
    assert built["cost"]["total_partial"]
    assert "1 interrupted sessions left no record and count at their $1 cap" in report.markdown(
        built
    )


def test_no_session_starts_that_could_pass_the_runs_total_budget():
    """Fails when a run can spend past its total cap, or counts a session that reported no cost as free."""
    budget = run.Budget(total_usd=2.0, spent_usd=0.0)
    budget.add({"cost_usd": 0.4, "budget_usd": 1.0, "log": {"results": 1}})
    assert budget.admits(1.0)

    budget.add({"cost_usd": 0.0, "budget_usd": 1.0, "log": {"results": 0}})

    assert budget.spent_usd == pytest.approx(1.4)
    assert not budget.admits(1.0)


def test_a_link_graph_rebuilt_after_the_server_settled_changes_the_signature_and_a_read_does_not(
    tmp_path: Path,
):
    """Fails when a rebuild that gives later cases another graph goes unseen, or a plain read looks like one."""
    work = tmp_path / "work"
    graph = work / "exomem-state" / "state" / "vault-1" / ".graph.sqlite"
    _write(graph, "graph without links")
    _write(work / "exomem-state" / "state" / "vault-1" / "records.sqlite", "rows")
    settled = state.graph_signature(state.snapshot(work))

    _write(graph.with_name(graph.name + "-shm"), "read marks")
    _write(work / "exomem-state" / "state" / "vault-1" / "records.sqlite", "rows and one")
    assert state.graph_signature(state.snapshot(work)) == settled

    _write(graph, "graph with the links the rebuild found")
    assert state.graph_signature(state.snapshot(work)) != settled


def test_the_report_names_the_cases_that_saw_a_link_graph_that_moved(tmp_path: Path):
    """Fails when a run whose cases saw different graphs reads as one graph, or an old session reads as unmoved."""
    run_dir = tmp_path / "run"
    _outcome(run_dir, ["S"], ["c1", "c2", "c3"])
    _session(run_dir, "c1", "S", "The kettle is in the shed.", graph_moved=False)
    _session(run_dir, "c2", "S", "The kettle is in the shed.", graph_moved=True)
    _session(run_dir, "c3", "S", "The kettle is in the shed.")
    cases = {c: _case(c, ["Notes/a.md"]) for c in ("c1", "c2", "c3")}

    built = report.build(run_dir, cases)

    assert built["arms"]["S"]["graph_moved"] == ["c2"]
    assert built["graph_unrecorded"] == 1
    text = report.markdown(built)
    assert "link graph changed after the server settled for 1 cases (c2)" in text
    assert "1 sessions recorded no link graph signature" in text


def test_the_report_line_for_a_server_start_carries_the_recall_settle(tmp_path: Path):
    """Fails when the start line drops the recall settle's seconds or the states it settled with."""
    run_dir = tmp_path / "run"
    _outcome(run_dir, ["S"], ["c1"])
    _session(run_dir, "c1", "S", "The kettle is in the shed.")
    _write(
        run_dir / "arms" / "S" / "serving.jsonl",
        json.dumps(
            {
                "start_seconds": 30.0,
                "warm_seconds": 10.0,
                "search_warm_seconds": 12.0,
                "recall_settle_seconds": 5.0,
                "recall_states": {"stance": "ready", "positions": "empty"},
                "start_changed": ["state/logs/exomem.log"],
                "fault": None,
            }
        )
        + "\n",
    )

    built = report.build(run_dir, {"c1": _case("c1", ["Notes/a.md"])})

    assert built["servings"]["S"] == [
        {
            "start_seconds": 30.0,
            "warm_seconds": 10.0,
            "search_warm_seconds": 12.0,
            "recall_settle_seconds": 5.0,
            "recall_states": {"stance": "ready", "positions": "empty"},
            "start_changed_files": 1,
            "fault": None,
        }
    ]
    assert "then recall blocks 5.0 s as stance ready, positions empty" in report.markdown(built)


def test_the_headline_is_the_cases_that_need_two_or_more_references(tmp_path: Path):
    """Fails when one-reference cases dilute the headline, or a selected case that never played goes uncounted."""
    run_dir = tmp_path / "run"
    cases = {
        "two": _case("two", ["Notes/a.md", "Notes/b.md"], facts=2),
        "one": _case("one", ["Notes/c.md"]),
        "unplayed": _case("unplayed", ["Notes/d.md", "Notes/e.md"]),
    }
    _outcome(run_dir, ["S"], ["two", "one", "unplayed"])
    _session(run_dir, "two", "S", "Half right.")
    _session(run_dir, "one", "S", "Right.")
    judge.pool(run_dir, cases)
    _verdict(run_dir, "two", "S", ["stated", "contradicted"])
    _verdict(run_dir, "one", "S", ["stated"])

    built = report.build(run_dir, cases)

    groups = built["arms"]["S"]["groups"]
    assert built["headline"] == report.HEADLINE
    assert groups[report.HEADLINE]["mean_fact_share"] == 0.5
    assert groups[report.HEADLINE]["contradicted_per_case"] == 1
    assert groups["1 decisive reference"]["mean_fact_share"] == 1.0
    assert built["arms"]["S"]["never_played"] == ["unplayed"]
    assert {row["case"]: row["contradicted"] for row in built["cases"]} == {"two": 1, "one": 0}
    assert "better" not in report.markdown(built) and "worse" not in report.markdown(built)


def test_an_ambiguous_case_is_undecided_even_when_its_session_was_judged():
    """Fails when an undecided key's answer enters an arm's score."""
    case = _case("c1", ["Notes/a.md"], ambiguous=True)
    session = {
        "arm": "S",
        "status": "answered",
        "tool_calls": 2,
        "tokens": {},
        "cost_usd": 0.2,
        "seconds": 3.0,
        "budget_stop": False,
        "log": {"harness_faults": []},
    }
    verdict = {"facts": [{"n": 1, "verdict": "stated", "reason": "says the shed"}]}

    row = report.case_row(session, case, verdict)

    assert row["score"] is None
    assert row["state"].startswith("undecided")


def test_a_reference_named_past_the_display_excerpt_still_marks_its_step(tmp_path: Path):
    """Fails when the first-wrong-step marks read the cut excerpt and miss a reference late in a long result."""
    run_dir = tmp_path / "run"
    session = _session(run_dir, "c1", "S", "The key hangs by the door.")
    long_result = "x" * trace.RESULT_CHARS + " Notes/Shed key.md"
    events = [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "search_memory",
                        "input": {"query": "key"},
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": long_result}]
            },
        },
    ]
    _write(session.parent / "transcript.jsonl", "".join(json.dumps(e) + "\n" for e in events))

    shown = trace.show(run_dir, _case("c1", ["Notes/Shed key.md"]), "S")

    assert "first named in a result: step 1" in shown


@pytest.mark.parametrize(
    "link",
    [
        "[[Where the shed key hangs|the key note]]",
        "[[shed-key]]",
        "[[where the shed key hangs#Spare]]",
    ],
)
def test_a_page_the_agent_read_that_links_to_a_reference_marks_that_step(tmp_path: Path, link: str):
    """Fails when a decisive page that a read page links to, in a form the product resolves, counts as never
    found."""
    vault = tmp_path / "vault"
    _write(
        vault / "Knowledge Base/Notes/shed-key.md",
        "---\ntitle: Where the shed key hangs\n---\n# Where the shed key hangs\n",
    )
    steps = [
        {
            "kind": "tool",
            "tool": "read_page",
            "input": {"page": "Notes/garden.md"},
            "result": json.dumps({"body": f"See {link} before locking up."}),
        },
    ]

    found = trace.marks(steps, _case("c1", ["Knowledge Base/Notes/shed-key.md"]), vault)

    assert found == {"Knowledge Base/Notes/shed-key.md": {"seen": 1, "opened": None}}


def test_a_link_inside_a_code_span_does_not_mark_the_page_found(tmp_path: Path):
    """Fails when link text quoted in code, which the product never follows, counts as finding the page."""
    vault = tmp_path / "vault"
    _write(
        vault / "Knowledge Base/Notes/shed-key.md",
        "---\ntitle: Where the shed key hangs\n---\n# Where the shed key hangs\n",
    )
    steps = [
        {
            "kind": "tool",
            "tool": "read_page",
            "input": {"page": "Notes/garden.md"},
            "result": json.dumps(
                {"body": "Write links as `[[Where the shed key hangs]]` in notes."}
            ),
        },
    ]

    found = trace.marks(steps, _case("c1", ["Knowledge Base/Notes/shed-key.md"]), vault)

    assert found == {"Knowledge Base/Notes/shed-key.md": {"seen": None, "opened": None}}


def test_a_rerun_after_a_killed_preparation_prepares_again(tmp_path: Path, monkeypatch):
    """Fails when a copy that a killed preparation left half built makes the rerun of the same run id refuse."""
    run_dir = tmp_path / "run"
    arm_dir = run_dir / "arms" / "S"
    _write(arm_dir / "work" / "vault" / "half-copied.md", "partial")
    _write(arm_dir / "golden" / "vault" / "half-copied.md", "partial")
    seen = {}

    def prepare(root: Path, inputs, arm_env, *, settle=None):
        seen["left over"] = (root / "work").exists() or (root / "golden").exists()
        raise state.RestoreError("stop after the check")

    monkeypatch.setattr(state, "prepare", prepare)
    the_suite = type("FakeSuite", (), {"inputs": {"snapshot": {}}})()

    with pytest.raises(state.RestoreError, match="stop after the check"):
        run.run_arm(
            run_dir,
            {"code": "S", "inputs": "snapshot", "env": {}},
            [_case("c1", ["Notes/Shed key.md"])],
            the_suite,
            run.Budget(total_usd=5, spent_usd=0),
            budget_usd=1,
        )

    assert seen == {"left over": False}


def test_a_file_removed_while_the_copy_is_listed_is_left_out(tmp_path: Path, monkeypatch):
    """Fails when a lock holder's note that the server removes mid-listing stops the snapshot of the copy."""
    _write(tmp_path / "state" / "kept.sqlite", "rows")
    gone = _write(tmp_path / "state" / "leases" / "holder.json", "{}")
    real_lstat = Path.lstat

    def lstat(path: Path):
        if path == gone:
            path.unlink()
        return real_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)

    assert state.tree(tmp_path) == {
        "state/kept.sqlite": (4, real_lstat(tmp_path / "state" / "kept.sqlite").st_mtime_ns)
    }
