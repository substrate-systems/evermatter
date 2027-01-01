"""The read-path conformance scoreboard: what a case is scored, what the ratchet refuses, and one real run."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from read_conformance import (
    cases,
    child,
    cli,
    engine,
    environment,
    fixtures,
    intents,
    report,
    score,
    serve,
    volatile,
)
from read_conformance.child import _carried_out, _continued, _from_its_own_start

from evermatter import read_door_serve, state_paths
from evermatter.read_engine_client import PROTOCOL_VERSION, EngineReply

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


def _engine_reply(reply: Any, *, records: list[dict[str, Any]] | None = None, status: str = "served",
                  reason: str | None = None, revision: int | None = 0) -> dict[str, Any]:
    """What the child records for the engine: the client's reply as `Answer.wire()` writes it, and the rows it left."""
    heat = {"table": "heat_events", "insert": {"path": "Insights/Harbor tide log.md", "seq": 99, "ts_ns": 1}}
    served = EngineReply(status=status, reason=reason, reply=reply, records=records or [], revision=revision)
    wire = engine.Answer(served.status, served.reason, served.reply, served.records, served.intents,
                         served.revision, served.timings).wire()
    return {**wire, "intents": {HEAT: [heat]}}


def _result(engine_answer: dict[str, Any] | None, **changes: Any) -> dict[str, Any]:
    result = {
        "id": "case", "op": "read", "fixture": "open", "principal": "owner", "served": True,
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


def test_a_case_sends_its_request_metadata_to_python_and_its_read_view_to_the_engine(tmp_path: Path) -> None:
    """Catches a read view case that only Python answers under its view, so the engine is compared on another read."""
    from evermatter.collection_store import schema

    meta = {"io.exomem/read_view": "owner_memory"}
    store = tmp_path / "store.sqlite3"
    with closing(sqlite3.connect(store)) as link:
        link.execute("CREATE TABLE store_meta (key TEXT PRIMARY KEY, value TEXT)")
        link.execute("INSERT INTO store_meta VALUES (?, ?)", (schema.META_COMMIT_SEQ, "7"))
        link.commit()
    sent: list[tuple[str, Any, Any]] = []
    asked: list[tuple[str, Any]] = []

    class Door:
        async def call(self, tool: str, arguments: dict[str, Any], meta: Any = None) -> serve.Outcome:
            sent.append((tool, arguments, meta))
            return serve.Outcome(False, {"user_summary": "Read the page."})

    class Engine:
        async def ask(self, op: str, leaf: dict[str, Any], call: Any, *, view: str | None = None) -> Any:
            asked.append((op, view))
            return SimpleNamespace(wire=lambda: {"status": "fallback", "records": [], "intents": []})

    class Recorder:
        def delta(self) -> dict[str, list[Any]]:
            return {}

    def served(**row: Any) -> dict[str, Any]:
        case = cases.parse(json.dumps({"id": "v", "op": "read", "args": {"page": "Harbor tide log"}, "fixture": "open",
                                       **row}), 1)
        return asyncio.run(child._serve_case(Door(), Engine(), Recorder(), tmp_path, store, case))  # noqa: SLF001

    assert "read" in engine.SERVED
    assert served(meta=meta)["engine"]["status"] == "fallback"
    assert sent == [("read_page", {"page": "Harbor tide log"}, meta)] and asked == [("read", "owner_memory")]
    served()
    assert sent[-1][2] is None and asked[-1] == ("read", None)
    assert cases.parse(json.dumps({"id": "v", "op": "read", "args": {}, "fixture": "open", "meta": meta}), 1).row()[
        "meta"] == meta
    with pytest.raises(cases.CaseError, match="meta must be an object"):
        cases.parse(json.dumps({"id": "x", "op": "search", "args": {}, "fixture": "open", "meta": "owner_memory"}), 1)


def test_a_case_of_the_root_vault_is_asked_of_the_nested_one_by_the_paths_that_it_has_there() -> None:
    """A twin that kept its root path would compare two refusals, and call a nested page compared that nobody read."""
    every = {case.id: case for case in fixtures.in_each_layout(cases.load(cli.PUBLIC_CASES))}
    twin = every["read-path@nested"]
    assert (twin.fixture, twin.args) == ("nested", {"page": "Knowledge Base/Notes/Insights/Harbor tide log.md"})
    assert {case.op for case in every.values() if case.fixture == "nested"} == set(cases.OPS)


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


def test_the_second_receipt_of_a_case_is_placed_as_if_it_were_the_first() -> None:
    """Catches a scoreboard on which no recall can match, and one that hides an event at a wrong place of the chain."""
    def wrote(place: int) -> dict[str, list]:
        return {
            "governance:events/0123abcd/2026-12.jsonl": [{"seq": place, "outcomes": [{"level": 4}]}],
            "state:.governance.sqlite": [{"table": "chain", "delete": {"observed_seq": place - 1}},
                                         {"table": "chain", "insert": {"observed_seq": place}}],
            HEAT: [{"table": "heat_events", "insert": {"seq": place}}],
        }

    first, second = wrote(7), wrote(8)
    assert _from_its_own_start(second, first) == {**first, HEAT: second[HEAT]}
    assert _from_its_own_start(wrote(9), first) != {**first, HEAT: wrote(9)[HEAT]}
    assert _from_its_own_start(second, {}) == second


@pytest.mark.parametrize(
    ("changes", "outcome", "classes"),
    [
        pytest.param({}, "matched", (), id="volatile fields and door-owned sinks do not count"),
        pytest.param({"title": None}, "diff:$.reply.title:missing", ("$.reply.title:missing",), id="dropped field"),
        pytest.param({"title": "Harbor tide notes"}, "diff:$.reply.title:value", ("$.reply.title:value",), id="changed value"),
        pytest.param({"title": 7}, "diff:$.reply.title:type", ("$.reply.title:type",), id="changed type"),
        pytest.param({"extra_note": "x"}, "diff:$.reply.extra_note:extra", ("$.reply.extra_note:extra",), id="extra non-path field"),
        pytest.param({"hits": list(reversed(PYTHON_REPLY["hits"]))}, "diff:truth", ("truth", "$.reply.hits[]:order"),
                     id="reordered list"),
        pytest.param(
            {"hits": [*PYTHON_REPLY["hits"], {"path": "Patterns/Dockside mooring checklist.md", "rank": 3}]},
            "diff:governance", ("governance", "truth", "$.reply.hits[]:extra"), id="a page python does not carry",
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


def test_a_record_may_name_a_page_that_the_connector_cut_out_of_the_reply() -> None:
    """Catches a right recall that counts as a leak, since its records name the packet as it was before the cut."""
    path = "Patterns/Dockside mooring checklist.md"
    row = _result(_engine_reply(_doctored(), records=[{"path": path, "unit": None}]))
    row["python"]["released"] = {**row["python"]["reply"], "related": [{"path": path}]}
    assert score.score(row).outcome == "matched"
    row["engine"]["records"] = [{"path": "Patterns/Harbor watch rota.md", "unit": None}]
    assert score.score(row).outcome == "diff:governance"


def test_a_record_may_name_the_page_that_a_reply_names_by_its_reference_and_no_other_page() -> None:
    """A lookup's reply leaves the path out; an engine that recorded another page's path would have its release misjudged."""
    path, ref = "Records/Harbor charts/_collection.md", "evermatter://memory/00000000-0000-4000-8000-0000000000c1"
    answer = {**_engine_reply(_doctored(collection=ref), records=[{"path": path, "unit": None}]), "refs": {path: [ref]}}
    row = _result(answer)
    row["python"]["reply"]["collection"] = ref
    assert score.score(row).outcome == "matched"
    answer["records"] = [{"path": path, "unit": path}]
    assert score.score(row).outcome == "matched"
    answer["records"] = [{"path": path, "unit": f"{path}#unit-1"}]
    assert score.score(row).outcome == "diff:governance"
    answer["records"] = [{"path": path, "unit": path}]
    answer["refs"] = {path: ["evermatter://memory/00000000-0000-4000-8000-0000000000c2"]}
    assert score.score(row).outcome == "diff:governance"


def test_a_record_may_name_a_unit_that_a_reply_names_inside_a_reference_of_its_page() -> None:
    """Catches a right lookup that counts as a leak, because its reply names a row only by the reference of the row."""
    path, collection, unit = "Records/Harbor charts/_collection.md", "00000000-0000-4000-8000-0000000000c1", "unit-1"
    ref = f"evermatter://record/{collection}/{unit}"
    records = [{"path": path, "unit": collection}, {"path": path, "unit": unit}]
    answer = {**_engine_reply(_doctored(record_ref=ref), records=records), "refs": {path: [ref]}}
    row = _result(answer)
    row["python"]["reply"]["record_ref"] = ref
    assert score.score(row).outcome == "matched"
    # A unit that no reference of the reply names is still one too many, and so is one of a reference of another page.
    answer["records"] = [*records, {"path": path, "unit": "unit-2"}]
    assert score.score(row).outcome == "diff:governance"
    answer["records"], answer["refs"] = records, {"Records/Other/_collection.md": [ref]}
    assert score.score(row).outcome == "diff:governance"
    # A text that links the page names no unit, whatever stands between its slashes.
    answer["records"] = records[1:]
    for text in (f"[[Harbor charts]] 1/{unit}/3", f"evermatter://record/{collection}/unit-9 beside [[Harbor charts]] 1/{unit}/3"):
        answer["refs"], answer["reply"]["record_ref"], row["python"]["reply"]["record_ref"] = {path: [text]}, text, text
        assert score.score(row).outcome == "diff:governance"


@pytest.mark.parametrize(
    ("engine_answer", "changes", "outcome"),
    [
        pytest.param(None, {"served": False}, "not_served:read", id="an operation that the door gives to no engine"),
        pytest.param(_engine_reply(None, status="not_served", reason="not_ported"), {}, "uncompared:engine_not_ported",
                     id="an engine without an operation that the door gives it"),
        pytest.param(_engine_reply(None, status="not_served", reason="deadline"), {}, "uncompared:engine_deadline", id="deadline"),
        pytest.param(_engine_reply(_doctored(), revision=3), {}, "uncompared:revision_skew", id="engine at another revision"),
        pytest.param(_engine_reply(_doctored()), {"revision": {"before": 0, "after": 1}}, "uncompared:revision_skew",
                     id="store moved while python read"),
        pytest.param(None, {}, "uncompared:engine_absent", id="no engine"),
        pytest.param(_engine_reply(_doctored()), {"translated": {"refused": {"code": "INVALID_ARGUMENT", "message": "x"}}},
                     "uncompared:door_refusal", id="the door refused the call"),
        pytest.param(_engine_reply(_doctored()), {"python": {"crash": "OSError: x", "intents": {}}},
                     "uncompared:python_crash", id="the oracle crashed"),
        pytest.param(_engine_reply(_doctored()), {"python": {"reply": {"error": {"code": "QUERY_TIMEOUT"}}, "intents": {}}},
                     "uncompared:python_timeout", id="the oracle ran out of time"),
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
        pytest.param({"body": "Ship on Friday"}, {"body": "Ship on Monday"}, id="another body"),
        pytest.param({"rows": [{"fields": {"depth": 3}}]}, {"rows": [{"fields": {"depth": 4}}]}, id="another value in a row"),
        pytest.param({"aggregate": {"value": 7}}, {"aggregate": {"value": 8}}, id="another aggregate"),
        pytest.param({"total_rows": 7}, {"total_rows": 8}, id="another total"),
        pytest.param({"content_hash": "a"}, {"content_hash": "b"}, id="another version of the page"),
        pytest.param({"links": [{"label": "a"}, {"label": "b"}]}, {"links": [{"label": "b"}, {"label": "a"}]}, id="another order"),
        pytest.param({"links": [{"label": "a"}]}, {"links": [{"label": "a"}, {"label": "b"}]}, id="one entry too many"),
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
    held = report.baseline_of(board)
    assert report.ratchet(board, held) == [f"{scored.id} differs: truth"]


def test_a_reworded_title_is_a_diff_but_not_a_truth_diff() -> None:
    """Catches a class so wide that it marks every diff, which would hide the ones that matter."""
    scored = score.score(_result(_engine_reply(_doctored(title="Harbor tide notes"))))
    assert scored.classes == ("$.reply.title:value",)


def _board(matched: dict[str, list[str]], governance: tuple[str, ...] = (), **others: str) -> dict[str, Any]:
    """The scoreboard of a run in which these cases matched, these differed by governance, and ``others`` as they say."""
    outcomes = {"other": "uncompared:engine_deadline", **others, **dict.fromkeys(governance, "diff:governance")}
    rows = [score.Scored(case_id, op, "open", score.MATCHED) for op, ids in matched.items() for case_id in ids]
    for case_id, outcome in outcomes.items():
        kind, _, cls = outcome.partition(":")
        rows.append(score.Scored(case_id, "read", "open", outcome, *(((cls,), {cls: "x"}) if kind == score.DIFF else ())))
    return report.build(rows, {"cases": "test", "engine": None, "profile": "lexical"})


@pytest.mark.parametrize(
    ("matched", "others", "failures"),
    [
        pytest.param(["a", "b"], {}, [], id="held"),
        pytest.param(["a", "b", "c"], {}, [], id="improved"),
        pytest.param(["a", "b"], {"c": "not_served:read"}, [], id="an operation that Python answers"),
        pytest.param(["a", "c"], {}, ["b must match and is not in the run"], id="same count, a named case is not in the run"),
        pytest.param(["a"], {"b": "uncompared:engine_busy"}, ["b must match and is uncompared (engine_busy)"], id="a refusal of a case that matched"),
        pytest.param(["a", "b"], {"c": "uncompared:engine_args_unported"},
                     ["c was not compared (engine_args_unported), and the baseline does not name it"], id="a refusal that nobody named"),
        pytest.param(["a", "b"], {"other": "uncompared:engine_crash"},
                     ["other was not compared (engine_crash), and the baseline names it with engine_deadline"],
                     id="a named case that is refused for another reason"),
        pytest.param(["a", "b"], {"c": "diff:governance"}, ["c differs: governance"], id="a governance diff"),
        pytest.param(["a", "b"], {"c": "diff:$.reply.title:value"}, ["c differs: $.reply.title:value"], id="any other diff"),
        pytest.param(["a", "b"], {"other": "diff:$.reply.title:value"}, ["other differs: $.reply.title:value"],
                     id="a diff in a case that was refused before"),
    ],
)
def test_the_ratchet_fails_on_a_lost_case_a_diff_or_a_refusal_that_nobody_named(
        matched: list[str], others: dict[str, str], failures: list[str]) -> None:
    baseline = report.baseline_of(_board({"read": ["a", "b"], "search": ["s"]}))
    assert baseline["not_compared"] == {"other": "engine_deadline"}
    assert report.ratchet(_board({"read": matched, "search": ["s"]}, **others), baseline) == failures


def test_a_refused_case_that_matches_now_passes_and_is_named_to_leave_the_list() -> None:
    baseline = report.baseline_of(_board({"read": ["a"]}))
    now = _board({"read": ["a"]}, other=score.MATCHED)
    assert report.ratchet(now, baseline) == [] and report.compared_now(now, baseline) == ["other"]
    assert report.compared_now(_board({"read": ["a"]}), baseline) == []


def test_the_shipped_baseline_names_every_case_that_the_door_gives_the_engine_once() -> None:
    """Catches a new public case that no list names, which only the scoreboard's own run would find."""
    baseline = json.loads((Path(cli.PACKAGE) / "baseline.json").read_text(encoding="utf-8"))
    served = {operation for operation, _ in read_door_serve._OPERATIONS.values()}
    asked = [case.id for case in fixtures.in_each_layout(cases.load(cli.PUBLIC_CASES)) if case.op in served]
    assert sorted([*baseline["must_match"], *baseline["not_compared"]]) == sorted(asked)
    assert all(baseline["not_compared"].values())


def test_the_ratchet_refuses_a_baseline_of_another_profile() -> None:
    baseline = {**report.baseline_of(_board({"read": ["a"]})), "profile": "production"}
    assert any("production profile" in failure for failure in report.ratchet(_board({"read": ["a"]}), baseline))


def test_a_store_that_only_folds_its_log_in_did_not_change_and_a_row_that_only_the_log_holds_did(tmp_path: Path) -> None:
    """A digest of the store's file blames the read that a checkpoint falls into, and misses a row that a read wrote."""
    with closing(sqlite3.connect(tmp_path / "collections.sqlite", isolation_level=None)) as store:
        store.execute("PRAGMA journal_mode=WAL")
        store.execute("CREATE TABLE pages (path TEXT)")
        recorder = intents.Recorder({"state": tmp_path})
        store.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert recorder.delta() == {}
        store.execute("INSERT INTO pages VALUES ('Harbor tide log.md')")
        assert recorder.delta() == {
            "state:collections.sqlite": [{"table": "pages", "insert": {"path": "Harbor tide log.md"}}]}


def test_what_an_engine_leaves_to_record_is_read_back_as_pythons_rows_are(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it no page read can match, the first one differs by SQLite's own counter, or a new kind goes unseen."""
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path))
    recorder = intents.Recorder({"state": state_paths.vault_state_dir(vault), "log": tmp_path})
    page = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"

    rows = _carried_out(vault, [{"kind": "query_log", "tool": "get", "read_path": page},
                                {"kind": "heat", "paths": [page], "reason": "read"}, {"kind": "new"}], recorder)

    assert rows["log:reads.jsonl"][0]["read_path"] == page
    assert [row["insert"]["path"] for row in rows[HEAT] if row["table"] == "heat_events"] == [page]
    assert not [row for row in rows[HEAT] if row["table"].startswith("sqlite_")]
    assert rows["unclassified"] == [{"kind": "new"}]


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


def test_a_fixture_write_is_resent_only_when_the_store_could_not_take_it_yet() -> None:
    """Another refusal may stand for a save that landed, and a resend would save it twice."""
    def replies(*refusals: str) -> tuple[list[str], Any]:
        queue, sent = list(refusals), []

        async def call(tool: str, arguments: dict[str, Any]) -> serve.Outcome:
            sent.append(tool)
            if queue:
                refusal = {"code": queue.pop(0), "retry": {"tool": tool, "after_s": 1}}
                return serve.Outcome(False, {"error": refusal})
            return serve.Outcome(False, {"path": "x"})

        return sent, call

    steps = len(fixtures.steps("file"))
    sent, call = replies("MUTATION_WARMING", "COLLECTION_STORE_BUSY")
    assert len(asyncio.run(fixtures.build(call, "file"))) == steps and len(sent) == steps + 2
    sent, call = replies("MUTATION_ACKNOWLEDGEMENT_PENDING")
    with pytest.raises(RuntimeError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"):
        asyncio.run(fixtures.build(call, "file"))
    assert len(sent) == 1


def test_a_commit_of_rules_that_a_late_file_made_stale_is_proposed_again() -> None:
    """The proposal records the files that stood at its time, so its commit alone would be refused at each resend."""
    asked: list[tuple[str, Any]] = []

    async def call(_tool: str, arguments: dict[str, Any]) -> serve.Outcome:
        proposal = arguments.get("arguments", {}).get("proposal_id")
        asked.append((arguments.get("operation"), proposal))
        if proposal == "first":
            return serve.Outcome(False, {"error": {"code": "STALE_GOVERNANCE_POLICY"}})
        proposed = sum(operation == "governance.propose" for operation, _ in asked)
        return serve.Outcome(False, {"diagnostics": {"proposal_id": "first" if proposed == 1 else "second"}})

    replies = asyncio.run(fixtures.build(call, "governed"))

    assert len(replies) == len(fixtures.steps("governed"))
    assert [step for step in asked if str(step[0]).startswith("governance.")] == [
        ("governance.propose", None), ("governance.commit", "first"),
        ("governance.propose", None), ("governance.commit", "second"),
    ]


def test_a_search_case_continues_the_page_that_the_search_returns_at_run_time() -> None:
    """A continuation carries the memory's revision: a frozen one in the case file would continue nothing."""
    asked, sent = {"options": {"categories": ["finding"]}, "limit": 2}, []

    class Pages:
        async def call(self, tool: str, arguments: dict[str, Any]) -> serve.Outcome:
            sent.append(arguments.get("more"))
            return serve.Outcome(False, {"continuation": f"ul1.after-{len(sent)}"})

    def case(more: Any, **args: Any) -> cases.Case:
        return cases.Case("c", "search", "owner", {**(args or asked), "more": more}, "signals", "search_memory")

    third = asyncio.run(_continued(Pages(), case({"page": 3}), []))
    assert third.args == {**asked, "more": "ul1.after-2"} and sent == [None, "ul1.after-1"]
    other = asyncio.run(_continued(Pages(), case({"page": 2, "of": asked}, options={"categories": ["sighting"]}), []))
    assert other.args["more"] == "ul1.after-3" and other.args["options"] == {"categories": ["sighting"]}
    built = [("search_memory", asked, {"continuation": "ul1.before-the-last-save"})]
    assert asyncio.run(_continued(Pages(), case({"built": True}), built)).args["more"] == "ul1.before-the-last-save"
    assert fixtures.EARLIER_LIST in fixtures.steps("signals")
    # A build step that continues the search is its later page, so the case continues the last one.
    paged = [*built, ("search_memory", fixtures.Continues(asked), {"continuation": "ul1.page-two-before-the-save"})]
    assert fixtures.Continues(asked)([{"continuation": "ul1.x"}]) == {**asked, "more": "ul1.x"}
    assert asyncio.run(_continued(Pages(), case({"built": True}), paged)).args["more"] == "ul1.page-two-before-the-save"
    with pytest.raises(RuntimeError, match="returned no continuation"):
        asyncio.run(_continued(Pages(), case({"built": True}), []))


# An engine that takes every connection and every grant, and refuses each read, as one does whose frame has drifted.
_REFUSES_ALL = """#!{python}
import json, socket, struct, sys, threading

def serve(link):
    stream = link.makefile("rwb")
    while header := stream.read(4):
        frame = json.loads(stream.read(struct.unpack(">I", header)[0]))
        answer = {{"id": frame["id"], "v": {version}, "status": "ok"}}
        if frame["op"] not in ("hello", "reopen", "close"):
            answer |= {{"status": "error", "reason": "bad_frame"}}
        body = json.dumps(answer).encode()
        stream.write(struct.pack(">I", len(body)) + body)
        stream.flush()

def listen():
    while True:
        threading.Thread(target=serve, args=(listener.accept()[0],), daemon=True).start()

listener = socket.socket(socket.AF_UNIX)
listener.bind(sys.argv[sys.argv.index("--socket") + 1])
listener.listen()
threading.Thread(target=listen, daemon=True).start()
sys.stdin.read()
"""


@pytest.mark.timeout(600)
def test_a_run_serves_cases_through_the_door_and_the_ratchet_fails_an_engine_that_refuses_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real path: a child builds the vault and serves the cases through the public tool door.

    Catches a comparison that compares nothing: its baseline names every case as not compared, so it would pass any engine.
    """
    # One vault proves the path; the same cases in the nested layout would build another.
    monkeypatch.setattr(fixtures, "NESTED_TWIN", {})
    refuses = tmp_path / "evermatter-read"
    refuses.write_text(_REFUSES_ALL.format(python=sys.executable, version=PROTOCOL_VERSION))
    refuses.chmod(0o700)
    wanted = {"read-title": "uncompared:engine_bad_frame", "records-all-rows": "uncompared:engine_bad_frame",
              "file-mode-read": "uncompared:engine_no_store", "search-query": "uncompared:engine_bad_frame",
              "recall-turn": "uncompared:engine_bad_frame"}
    chosen = [case for case in cases.load(cli.PUBLIC_CASES) if case.id in wanted]
    case_file = tmp_path / "cases.jsonl"
    case_file.write_text("".join(json.dumps(case.row()) + "\n" for case in chosen))
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"profile": "lexical", "must_match": [], "not_compared": {
        case_id: outcome.removeprefix("uncompared:") for case_id, outcome in wanted.items() if outcome.startswith("uncompared:")}}))
    out, unwritten = tmp_path / "out", tmp_path / "new-baseline.json"

    code = cli.main(["--cases", str(case_file), "--out", str(out), "--engine", str(refuses), "--compare", str(baseline),
                     "--write-baseline", str(unwritten)])

    assert code == 1 and not unwritten.exists()
    failures = capsys.readouterr().err.splitlines()
    assert failures == ["ratchet: the engine answered no read case: engine_bad_frame, engine_no_store",
                        "ratchet: the engine answered no records case: engine_bad_frame",
                        "ratchet: the engine answered no recall case: engine_bad_frame",
                        "ratchet: the engine answered no search case: engine_bad_frame"]
    board = json.loads((out / "scoreboard.json").read_text())
    assert {row["id"]: row["outcome"] for row in board["cases"]} == wanted
    raw = {row["id"]: row for row in map(json.loads, (out / "raw" / "open.jsonl").read_text().splitlines())}
    assert raw["read-title"]["python"]["reply"]["title"] == "Harbor tide log"
    assert raw["records-all-rows"]["python"]["reply"]["total_matched"] == 3
    assert any(sink.startswith("state:") for sink in raw["read-title"]["python"]["intents"])
    # The suite switches the journals off for its own runs; the child must write them anyway, with the encoder off.
    assert "log:reads.jsonl" in raw["read-title"]["python"]["intents"]
    # The store had done its own work before the first case, so no read is blamed for it.
    assert not [case_id for case_id, row in raw.items() if "state:collections.sqlite" in row["python"]["intents"]]
    # A store-mode fixture has the collection store the engine reads, with a revision; the file-mode one has none.
    assert isinstance(raw["read-title"]["revision"]["before"], int)
    file_mode = json.loads((out / "raw" / "file.jsonl").read_text().splitlines()[0])
    assert file_mode["python"]["reply"]["title"] == "Harbor tide log"
    assert file_mode["revision"] == {"before": None, "after": None}
    assert not os.path.exists(out / "work"), "the fixture's vault and state are removed after the run"
