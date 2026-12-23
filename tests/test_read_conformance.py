"""The read-path conformance scoreboard: what a case is scored, what the ratchet refuses, and one real run."""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest
from read_conformance import (
    cases,
    cli,
    engine,
    environment,
    fixtures,
    report,
    score,
    serve,
    volatile,
)
from read_conformance.child import _grouped

from evermatter.read_engine_client import EngineReply

REPOSITORY = Path(__file__).resolve().parent.parent
HEAT = "state:.working-set-heat.sqlite"

PYTHON_REPLY = {
    "title": "Harbor tide log",
    "path": "Insights/Harbor tide log.md",
    "hits": [{"path": "Insights/Harbor tide log.md", "rank": 1}, {"path": "Insights/Lighthouse roster.md", "rank": 2}],
    "served_context_id": "aaaa",
}
PYTHON_INTENTS = {
    HEAT: [{"table": "heat_events", "insert": {"path": "Insights/Harbor tide log.md", "seq": 4, "ts_ns": 10}}],
    "ledger:ledger.jsonl": [{"request_id": "python-only", "total_ms": 3.2}],
}


def _engine_reply(reply: Any, *, intents: list[Any] | None = None, records: list[dict[str, Any]] | None = None,
                  status: str = "served", reason: str | None = None, revision: int | None = 0) -> dict[str, Any]:
    """What the child records for the engine: the client's reply as `Answer.wire()` writes it."""
    heat = {"sink": HEAT, "row": {"table": "heat_events", "insert": {"path": "Insights/Harbor tide log.md",
                                                                   "seq": 99, "ts_ns": 1}}}
    served = EngineReply(status=status, reason=reason, reply=reply, records=records or [],
                         intents=[heat] if intents is None else intents, revision=revision)
    wire = engine.Answer(served.status, served.reason, served.reply, served.records, served.intents,
                         served.revision, served.timings).wire()
    return {**wire, "intents": _grouped(wire["intents"])}


def _result(engine_answer: dict[str, Any] | None, **changes: Any) -> dict[str, Any]:
    result = {
        "id": "case", "op": "read", "fixture": "open", "principal": "owner",
        "translated": {"tool": "read_page", "leaf": {"page": "Harbor tide log"}},
        "python": {"error": False, "reply": copy.deepcopy(PYTHON_REPLY), "intents": copy.deepcopy(PYTHON_INTENTS)},
        "engine": engine_answer, "revision": {"before": 0, "after": 0},
    }
    return {**result, **changes}


def _doctored(**changes: Any) -> dict[str, Any]:
    reply = {**copy.deepcopy(PYTHON_REPLY), "served_context_id": "bbbb", **changes}
    return {key: value for key, value in reply.items() if value is not None}


def test_the_public_cases_load_and_every_case_names_a_fixture_and_an_operation() -> None:
    loaded = cases.load(cli.PUBLIC_CASES)
    assert {case.op for case in loaded} == set(cases.OPS)
    assert {case.fixture for case in loaded} <= set(fixtures.FIXTURES)


def test_a_journal_stamp_and_a_governance_chain_hash_are_noise_but_a_chain_position_is_not() -> None:
    """Catches a diff class that two honest calls always raise, or one that hides a wrong event position."""
    event = {"event_id": "a", "timestamp": "t", "hash": "h", "prev": "p", "seq": 3, "event_type": "disclosure"}
    view = {"reply": {}, "intents": {
        "governance:events/0123abcd/2026-12.jsonl": [dict(event)],
        "log:queries.jsonl": [{"request_id": "r", "ts": "t", "ts_utc": "u", "query": "tide"}],
    }}
    assert volatile.normalise(view)["intents"] == {
        "governance:events/0123abcd/2026-12.jsonl": [{"seq": 3, "event_type": "disclosure"}],
        "log:queries.jsonl": [{"query": "tide"}],
    }


@pytest.mark.parametrize(
    ("changes", "outcome", "classes"),
    [
        pytest.param({}, "matched", (), id="volatile fields and door-owned sinks do not count"),
        pytest.param({"title": None}, "diff:$.reply.title:missing", ("$.reply.title:missing",), id="dropped field"),
        pytest.param({"title": "Harbor tide notes"}, "diff:$.reply.title:value", ("$.reply.title:value",), id="changed value"),
        pytest.param({"title": 7}, "diff:$.reply.title:type", ("$.reply.title:type",), id="changed type"),
        pytest.param({"extra_note": "x"}, "diff:$.reply.extra_note:extra", ("$.reply.extra_note:extra",), id="extra non-path field"),
        pytest.param({"hits": list(reversed(PYTHON_REPLY["hits"]))}, "diff:$.reply.hits[]:order", ("$.reply.hits[]:order",),
                     id="reordered list"),
        pytest.param(
            {"hits": [*PYTHON_REPLY["hits"], {"path": "Patterns/Dockside mooring checklist.md", "rank": 3}]},
            "diff:governance", ("governance", "$.reply.hits[]:extra"), id="a page python does not carry",
        ),
        pytest.param({"hits": PYTHON_REPLY["hits"][:1]}, "diff:truth", ("truth", "$.reply.hits[]:missing"),
                     id="a page the engine drops"),
    ],
)
def test_a_doctored_engine_reply_scores_the_intended_class(changes: dict[str, Any], outcome: str,
                                                         classes: tuple[str, ...]) -> None:
    scored = score.score(_result(_engine_reply(_doctored(**changes))))
    assert (scored.outcome, scored.classes) == (outcome, classes)


def test_a_page_in_the_engines_records_that_python_does_not_carry_is_a_governance_diff() -> None:
    answer = _engine_reply(_doctored(), records=[{"path": "Patterns/Dockside mooring checklist.md", "unit": None}])
    scored = score.score(_result(answer))
    assert scored.outcome == "diff:governance"
    assert "Dockside mooring checklist" in scored.examples["governance"]


@pytest.mark.parametrize(
    ("engine_answer", "changes", "outcome"),
    [
        pytest.param(_engine_reply(None, status="not_served", reason="not_ported"), {}, "not_ported:read", id="not ported"),
        pytest.param(_engine_reply(None, status="not_served", reason="deadline"), {}, "uncompared:engine_deadline", id="deadline"),
        pytest.param(_engine_reply(_doctored(), revision=3), {}, "uncompared:revision_skew", id="engine at another revision"),
        pytest.param(_engine_reply(_doctored()), {"revision": {"before": 0, "after": 1}}, "uncompared:revision_skew",
                     id="store moved while python read"),
        pytest.param(None, {}, "uncompared:engine_absent", id="no engine"),
        pytest.param(_engine_reply(_doctored()), {"translated": {"refused": {"code": "INVALID_ARGUMENT", "message": "x"}}},
                     "uncompared:door_refusal", id="the door refused the call"),
        pytest.param(_engine_reply(_doctored()), {"python": {"crash": "OSError: x", "intents": {}}},
                     "uncompared:python_crash", id="the oracle crashed"),
    ],
)
def test_a_case_without_a_comparable_pair_gets_its_own_outcome(engine_answer: dict[str, Any] | None,
                                                               changes: dict[str, Any], outcome: str) -> None:
    assert score.score(_result(engine_answer, **changes)).outcome == outcome


@pytest.mark.parametrize(
    ("stated", "engine_states"),
    [
        pytest.param({"hits": [{"unit": "u1", "status": "superseded"}]}, {"hits": [{"unit": "u1", "status": "active"}]},
                     id="a superseded fact served as current"),
        pytest.param({"claims": [{"text": "x", "inferred": True}]}, {"claims": [{"text": "x"}]}, id="a lost doubt"),
        pytest.param({"claims": [{"text": "x", "source": "Harbor tide log"}]}, {"claims": [{"text": "x"}]}, id="a lost source"),
        pytest.param({"context": {"limits": ["part was not read"]}}, {}, id="a dropped block that said what was not read"),
        pytest.param({"items": []}, {"items": [], "truncated": True}, id="a gap that only the engine reports"),
    ],
)
def test_a_reply_that_is_less_true_blocks_the_switch_however_close_its_text_is(stated: dict[str, Any],
                                                                               engine_states: dict[str, Any]) -> None:
    result = _result(_engine_reply(_doctored(**engine_states)))
    result["python"]["reply"].update(stated)
    if "hits" in stated:
        result["engine"]["reply"]["hits"] = engine_states["hits"]
    scored = score.score(result)
    assert scored.outcome == "diff:truth"
    board = report.build([scored], {"cases": "test", "engine": None, "profile": "lexical"})
    held = {**report.baseline_of(board), "matched": 0}
    assert any(failure.startswith("truth diffs in 1 case") for failure in report.ratchet(board, held))


def test_a_reordered_or_reworded_reply_is_a_diff_but_not_a_truth_diff() -> None:
    """Catches a class so wide that it marks every diff, which would hide the ones that matter."""
    reply = _doctored(title="Harbor tide notes", hits=list(reversed(PYTHON_REPLY["hits"])))
    assert "truth" not in score.score(_result(_engine_reply(reply))).classes


def _board(matched: dict[str, list[str]], governance: tuple[str, ...] = ()) -> dict[str, Any]:
    rows = [score.Scored(case_id, op, "open", score.MATCHED) for op, ids in matched.items() for case_id in ids]
    rows += [score.Scored("other", "read", "open", "not_ported:read")]
    rows += [score.Scored(case_id, "read", "open", "diff:governance", ("governance",), {"governance": "x"}) for case_id in governance]
    return report.build(rows, {"cases": "test", "engine": None, "profile": "lexical"})


@pytest.mark.parametrize(
    ("current", "governance", "fails"),
    [
        pytest.param({"read": ["a", "b"], "search": ["s"]}, (), False, id="held"),
        pytest.param({"read": ["a", "b", "c"], "search": ["s"]}, (), False, id="improved"),
        pytest.param({"read": ["a"], "search": ["s"]}, (), True, id="matched count fell"),
        pytest.param({"read": ["a", "c"], "search": ["s"]}, (), True, id="same count, a matched case lost"),
        pytest.param({"read": ["a", "b"], "search": ["s"]}, ("leak",), True, id="a governance diff"),
    ],
)
def test_the_ratchet_fails_on_a_drop_a_lost_case_or_a_governance_diff(current: dict[str, list[str]],
                                                                      governance: tuple[str, ...], fails: bool) -> None:
    baseline = report.baseline_of(_board({"read": ["a", "b"], "search": ["s"]}))
    assert bool(report.ratchet(_board(current, governance), baseline)) is fails


def test_the_ratchet_refuses_a_baseline_of_another_profile() -> None:
    baseline = {**report.baseline_of(_board({"read": ["a"]})), "profile": "production"}
    assert any("production profile" in failure for failure in report.ratchet(_board({"read": ["a"]}), baseline))


def test_the_markdown_table_names_a_governance_diff_before_anything_else() -> None:
    table = report.markdown(_board({"read": ["a"]}, governance=("leak",)))
    assert table.splitlines()[2].startswith("> **GOVERNANCE DIFFS: 1 case(s)")


def test_the_corpus_becomes_cases_that_keep_their_tool(tmp_path: Path) -> None:
    corpus = tmp_path / "calls.jsonl"
    rows = [{"op": "read", "tool": "read_memory", "args": {"path": "x"}, "ts": "t"},
            {"op": "recall", "tool": "recall_context", "args": {"turn": "y"}, "ts": "t"}]
    corpus.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    converted = cli.corpus_cases(corpus, None)
    assert [(row["id"], row["op"], row["tool"], row["args"]) for row in converted] == [
        ("c00000", "read", "read_memory", {"path": "x"}), ("c00001", "recall", "recall_context", {"turn": "y"})]
    corpus.write_text(json.dumps({"op": "write", "tool": "x", "args": {}}) + "\n")
    with pytest.raises(cli.RunError):
        cli.corpus_cases(corpus, None)


def test_the_private_half_refuses_an_output_directory_inside_the_repository(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["--corpus", "calls.jsonl", "--vault", "v", "--state-root", "s",
                     "--out", str(REPOSITORY / "benchmarks" / "read_conformance" / "never-ignored-output")])
    assert code == 2
    assert "not git-ignored" in capsys.readouterr().err


def test_a_porting_lane_reruns_only_the_cases_it_names_or_the_cases_of_a_class(tmp_path: Path) -> None:
    every = cases.load(cli.PUBLIC_CASES)
    previous = tmp_path / "scoreboard.json"
    previous.write_text(json.dumps({"cases": [
        {"id": "read-title", "classes": ["$.reply.title:value"]},
        {"id": "read-path", "classes": ["$.reply.title:value", "$.reply.path:value"]},
        {"id": "read-alias", "classes": []},
    ]}))
    assert [case.id for case in cli.selected(every, ["search-query"], None, None)] == ["search-query"]
    named = cli.selected(every, ["search-query"], "$.reply.title:value", previous)
    assert {case.id for case in named} == {"search-query", "read-title", "read-path"}
    with pytest.raises(cli.RunError, match="needs --previous"):
        cli.selected(every, [], "$.reply.title:value", None)
    with pytest.raises(cli.RunError, match=r"carries the class '\$.reply.nope:value'"):
        cli.selected(every, [], "$.reply.nope:value", previous)
    with pytest.raises(cli.RunError, match="no such case"):
        cli.selected(every, ["no-such-case"], None, None)


def test_a_run_of_picked_cases_is_not_the_ratchet(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--case", "read-title", "--compare", "baseline.json"]) == 2
    assert "judges the whole case file" in capsys.readouterr().err


def test_the_production_profile_leaves_the_encoder_on_and_never_reaches_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A load that fell back to the hub would download a model into a run that must stay offline."""
    ambient = {**os.environ, "EVERMATTER_DISABLE_EMBEDDINGS": "1", "HF_HOME": str(tmp_path / "real-cache")}
    monkeypatch.setattr(os, "environ", ambient)
    environment.isolate(tmp_path / "lexical", profile=environment.LEXICAL)
    assert ambient["EVERMATTER_DISABLE_EMBEDDINGS"] == "1"
    environment.isolate(tmp_path / "production", profile=environment.PRODUCTION)
    assert "EVERMATTER_DISABLE_EMBEDDINGS" not in ambient
    assert ambient["HF_HUB_OFFLINE"] == "1"
    assert ambient["HF_HUB_CACHE"] == str(tmp_path / "real-cache" / "hub")
    with pytest.raises(ValueError, match="profile must be one of"):
        environment.isolate(tmp_path / "other", profile="fast")


def test_a_fixture_write_is_resent_only_for_warming_because_another_refusal_may_have_saved() -> None:
    def replies(*refusals: str) -> tuple[list[str], Any]:
        queue, sent = list(refusals), []

        async def call(tool: str, arguments: dict[str, Any]) -> serve.Outcome:
            sent.append(tool)
            if queue:
                refusal = {"code": queue.pop(0), "retry": {"tool": tool, "after_s": 1}}
                return serve.Outcome(False, {"error": refusal})
            return serve.Outcome(False, {"path": "x"})

        return sent, call

    steps = len(fixtures.FIXTURES["file"].steps)
    sent, call = replies("MUTATION_WARMING")
    assert len(asyncio.run(fixtures.build(call, "file"))) == steps and len(sent) == steps + 1
    sent, call = replies("MUTATION_ACKNOWLEDGEMENT_PENDING")
    with pytest.raises(RuntimeError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"):
        asyncio.run(fixtures.build(call, "file"))
    assert len(sent) == 1


@pytest.mark.timeout(600)
def test_a_run_serves_cases_through_the_door_and_the_ratchet_fails_a_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real path: a child builds the vault and serves two cases through the public tool door."""
    monkeypatch.delenv(cli.ENGINE_ENV, raising=False)
    wanted = {"read-title", "records-all-rows", "file-mode-read"}
    chosen = [case for case in cases.load(cli.PUBLIC_CASES) if case.id in wanted]
    case_file = tmp_path / "cases.jsonl"
    case_file.write_text("".join(json.dumps(case.row()) + "\n" for case in chosen))
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"schema": 1, "profile": "lexical", "total": 2, "matched": 1,
                                    "by_op": {"read": {"total": 1, "matched": 1, "matched_ids": ["read-title"]}}}))
    out = tmp_path / "out"

    code = cli.main(["--cases", str(case_file), "--out", str(out), "--compare", str(baseline)])

    assert code == 1
    assert "matched fell from 1 to 0" in capsys.readouterr().err
    board = json.loads((out / "scoreboard.json").read_text())
    assert {row["id"]: row["outcome"] for row in board["cases"]} == dict.fromkeys(wanted, "uncompared:engine_absent")
    raw = {row["id"]: row for row in map(json.loads, (out / "raw" / "open.jsonl").read_text().splitlines())}
    assert raw["read-title"]["python"]["reply"]["title"] == "Harbor tide log"
    assert raw["records-all-rows"]["python"]["reply"]["total_matched"] == 3
    assert any(sink.startswith("state:") for sink in raw["read-title"]["python"]["intents"])
    # The suite switches the journals off for its own runs; the child must write them anyway, with the encoder off.
    assert "log:reads.jsonl" in raw["read-title"]["python"]["intents"]
    # A store-mode fixture has the collection store the engine reads, with a revision; the file-mode one has none.
    assert isinstance(raw["read-title"]["revision"]["before"], int)
    file_mode = json.loads((out / "raw" / "file.jsonl").read_text().splitlines()[0])
    assert file_mode["python"]["reply"]["title"] == "Harbor tide log"
    assert file_mode["revision"] == {"before": None, "after": None}
    assert not os.path.exists(out / "work"), "the fixture's vault and state are removed after the run"
