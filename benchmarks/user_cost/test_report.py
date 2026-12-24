"""The report from small made-up runs. Memory is in bytes as small as 900, so that each result can be worked out by hand.

The node: 100,000 bytes less 1,000 of shared weights, and a backup job of 100. A charge of 900 gives 99,000 / 1,000 = 99
cells, one of 400 gives 99,000 / 500 = 198.
"""

from __future__ import annotations

import copy
import hashlib
import json
from fractions import Fraction
from pathlib import Path

import pytest
from user_cost import plan, report

S = 1_000_000_000
PHASES = {"warm": (10, 20), "hour": (20, 3620), "burst": (3620, 3680), "saves": (3680, 3740), "idle": (3740, 7340)}
CHARGES = {"worker": 1_000, "worker-lean": 900, "service": 1_200, "mix": 1_500, "engine": 400, "cell": 1_400,
           "cell-lean": 1_000}
DOOR = 100
STORE = ("worker", "worker-lean", "service", "mix", "engine", "worker", "worker-lean")
FILES = ("cell", "cell-lean", "cell", "cell-lean")
NODE = {
    "memory": 100_000, "cores": 1_000, "disk_cells": 1_000, "shared_weights": 1_000, "job": {"memory": 100, "cores": 0.5},
    "request": {"cores": 0.5}, "least": {"memory": 50, "cores": 0.5},
    "sources": dict.fromkeys(("memory", "cores", "disk_cells", "shared_weights", "job", "request", "least"), "made up"),
}


def _reply(kind, words="the rake"):
    return {"title": "Shed", "body": words} if kind == "page_read" else {"hits": [], "note": words}


class Made:
    """Run folders in the agreed form."""

    def __init__(self, folder: Path):
        self.folder, self.lines = folder, []

    def run(self, arm, block=1, *, again=False, charge=None, order=1, door=DOOR, held=0, notes=3000, rust=100,
            replies=None, more=None, files=None, manifest=None, broke=False, encoder="served", samples=None):
        name = f"{block}-{order}-{arm}{'-again' if again else ''}"
        root = self.folder / name
        (root / "replies").mkdir(parents=True)
        charge = CHARGES[arm] if charge is None else charge
        roles = {"mix": ["launcher", "worker", "door", "engine"], "engine": ["engine"]}.get(arm, ["worker"])
        private = {"door": door, "engine": 50}
        run = {
            "form": 1, "arm": arm, "block": block, "order": order, "again": again, "commit": "c0", "engine_sha256": None,
            "python": "3.13", "notes": notes, "seed": 7, "mode": report.SET_OF[arm], "store_sha256": f"s-{arm[:4] == 'cell'}",
            "encoder": encoder, "encoder_sha256": f"e-{encoder}", "machine": {}, "cgroup": 1, "inclusive": 2_000,
            "limits": {}, "facts": {}, "processes": [{"role": role, "pid": n, "began": 0} for n, role in enumerate(roles, 1)],
            "phases": [{"name": phase, "begin": a * S, "end": b * S} for phase, (a, b) in PHASES.items()],
            "started": 0, "ready": 4 * S, "first_answer": 5 * S, "cpu_to_first_answer": 3 * S,
            "vectors": {"held": held, "on_disk": 10}, "served": {}, "valid": True, "why_not": [], **(more or {}),
        }
        look = {"anon": 0, "shmem": 0, "kernel": 0, "file": 30, "current": 1_800, "same": 0, "gap": S // 10}
        rows = samples if samples is not None else [
            {**look, "t": a * S + S, "last": b * S - S, "charge": charge if phase == "burst" else 300}
            for phase, (a, b) in PHASES.items()]
        requests = []
        for n, kind in enumerate(("page_read", "search") * 50, 1):
            text = json.dumps((replies or {}).get(n, _reply(kind)))
            (root / "replies" / f"{n}.json").write_text(text)
            requests.append({"n": n, "phase": "burst", "kind": kind, "begin": 0, "end": 1, "status": "ok",
                             "by": "rust" if arm in ("mix", "engine") and (n + 1) // 2 <= rust / 2 else "python",
                             "why": None, "bytes": len(text), "reply": hashlib.sha256(text.encode()).hexdigest()[:16]})
        contents = {
            "run.json": run, "samples.jsonl": rows, "stat.jsonl": [],
            # Half a processor in the first 300 s of the hour, a tenth in its rest, nothing after it.
            "cpu.jsonl": [{"t": t * S, "cpu": round(cpu * S)} for t, cpu in
                          ((10, 0), (20, 0), (320, 150), (3620, 480), (3680, 480), (3740, 480), (7340, 487))],
            "processes.jsonl": [{"t": 3650 * S, "role": role, "pid": n, "parent": 0, "command": [], "pss": 70,
                                 "private": private.get(role, 60), "rss": 0, "anonymous": 0, "rollup": {}, "cpu": 0}
                                for n, role in enumerate(roles, 1)],
            "requests.jsonl": requests, **(files or {}),
        }
        for file, content in contents.items():
            text = json.dumps(content) if file == "run.json" else "".join(json.dumps(line) + "\n" for line in content)
            (root / file).write_text(text)
        hashes = {path.name: report.sha256(path) for path in root.iterdir() if path.is_file()}
        line = {"run": name, "arm": arm, "block": block, "order": order, "again": again, "commit": run["commit"],
                "engine_sha256": None, "plan_sha256": f"p-{notes}", "switches": {"worker": {"MALLOC_ARENA_MAX": "2"}},
                "began": "2026-01-01T00:00:00Z", **(manifest or {})}
        self.lines.append({**line, "state": "began"})
        if not broke:
            self.lines.append({**line, "state": "ended", "ended": "x", "switches_same_at_end": True, "valid": run["valid"],
                               "why_not": run["why_not"], "files": hashes})
        return self

    def block(self, block=1, arms=STORE, without=(), change=None, **every):
        seen = set()
        for order, arm in enumerate(arms, 1):
            again = arm in seen
            seen.add(arm)
            if arm not in without:
                self.run(arm, block, again=again, order=order, **{**every, **(change or {}).get((arm, again), {}),
                                                                  **(change or {}).get(arm, {})})
        return self

    def done(self) -> Path:
        self.folder.mkdir(exist_ok=True)
        (self.folder / "manifest.jsonl").write_text("".join(json.dumps(line) + "\n" for line in self.lines))
        return self.folder


def _node(tmp_path, **changes):
    path = tmp_path / "node.json"
    path.write_text(json.dumps({**copy.deepcopy(NODE), **changes}))
    return report.read_node(path)


def _report(tmp_path, folders, pairs=(), node=None, **more):
    return report.make(report.load(folders), node or _node(tmp_path), list(pairs), **more)


def _three(tmp_path, arms=STORE, name="set", **every):
    made = Made(tmp_path / name)
    for block in (1, 2, 3):
        made.block(block, arms, **every)
    return made.done()


def _decision(found, question):
    return next(row for row in found["decisions"] if row["question"] == question)


# ------------------------------------------------------------ rules at their limits


@pytest.mark.parametrize(("lean", "engine", "door", "lean_held", "engine_held", "row"), [
    # (900 + 100) / (700 + 100) is exactly 1.25, which is not under 25% more.
    (900, 700, DOOR, 0, 0, "d"),
    (900, 701, DOOR, 0, 0, "b"),
    # Without vectors: (900 - 100 + 100) / (701 - 81 + 100) = 900 / 720 = 1.25, so b does not hold; with 80 it does.
    (900, 701, DOOR, 100, 81, "d"),
    (900, 701, DOOR, 100, 80, "b"),
    # 1,500 / 750 is exactly twice, and with a door of 250 it is 1,500 / 1,000, exactly 50% more.
    (1_400, 650, 250, 0, 0, "c"),
    (1_400, 651, 250, 0, 0, "d"),
    (1_400, 650, 251, 0, 0, "d"),
])
def test_first_question_on_both_sides_of_each_limit(tmp_path, lean, engine, door, lean_held, engine_held, row):
    change = {"worker-lean": {"charge": lean, "held": lean_held}, "engine": {"charge": engine, "held": engine_held},
              "mix": {"door": door}}
    decision = _decision(_report(tmp_path, [_three(tmp_path, change=change)]), "1")
    assert (decision["row"], decision["why_undecided"]) == (row, [])
    assert [block["row"] for block in decision["sizes"]["3000"]] == [row] * 3


@pytest.mark.parametrize(("term", "limits"), [
    # worker-lean has 99 cells by memory. Processor: cores / (0.5 + 0.5).
    ("memory", {"cores": 99.5, "disk_cells": 100}),
    ("processor", {"cores": 98.5, "disk_cells": 100}),
    ("disk", {"cores": 1_000, "disk_cells": 98}),
    # Less memory brings no cell when another term is as small.
    ("processor", {"cores": 99, "disk_cells": 100}),
])
def test_each_term_is_the_smallest_in_turn(tmp_path, term, limits):
    found = _report(tmp_path, [_three(tmp_path)], node=_node(tmp_path, **limits))
    lean = found["sizes"]["3000"]["arms"]["worker-lean"]["cells"]
    assert lean["term"] == term and lean["cells"] == lean[term] and lean["memory"] == 99
    assert lean["processor"] == Fraction(str(limits["cores"])) and lean["disk"] == limits["disk_cells"]
    decision = _decision(found, "1")
    # With 99.5 processors the engine, which has 198 cells by memory, comes to 99.5: under 25% more.
    assert decision["row"] == ("b" if term == "memory" else "a")


@pytest.mark.parametrize(("lean", "row"), [(1_100, "yes"), (1_101, "no")])
def test_second_question(tmp_path, lean, row):
    # (1,400 + 100) / (1,100 + 100) is exactly 1.25.
    found = _report(tmp_path, [_three(tmp_path, FILES, change={"cell-lean": {"charge": lean}})])
    assert _decision(found, "2")["row"] == row
    assert _decision(found, "1")["row"] is None


@pytest.mark.parametrize(("mix", "row"), [(1_051, "no"), (1_050, "else"), (1_020, "else"), (900, "else")])
def test_third_question_needs_fewer_cells_than_both_runs(tmp_path, mix, row):
    change = {("worker", False): {"charge": 1_000}, ("worker", True): {"charge": 1_050}, "mix": {"charge": mix}}
    decision = _decision(_report(tmp_path, [_three(tmp_path, change=change)]), "3")
    assert decision["row"] == row
    # What it costs in memory stands beside it, against the twins of 1,000 and 1,050.
    costs = decision["costs"]
    assert costs is None if row == "no" else (costs["lowest"], costs["highest"]) == (mix - 1_050, mix - 1_000)


def test_the_least_request_counts_when_the_charge_is_under_it(tmp_path):
    node = _node(tmp_path, least={"memory": 890, "cores": 0})
    assert report.cells(node, 400)["memory"] == 100 and report.cells(node, 890)["memory"] == 100
    assert report.cells(node, 400, job=False)["memory"] == Fraction(99_000, 890)


# ---------------------------------------------------------------------- undecided


def test_twin_runs_on_two_sides_of_a_limit(tmp_path):
    change = {("worker-lean", True): {"charge": 899}, "engine": {"charge": 700}}
    decision = _decision(_report(tmp_path, [_three(tmp_path, change=change)]), "1")
    assert decision["row"] is None and decision["answer"] == "undecided"
    assert "twin runs fall into the rows b and d" in decision["sizes"]["3000"][0]["why"]


def test_three_blocks_in_two_rows(tmp_path):
    made = Made(tmp_path / "set").block(1).block(2).block(3, change={"engine": {"charge": 880}})
    decision = _decision(_report(tmp_path, [made.done()]), "1")
    assert decision["row"] is None and [block["row"] for block in decision["sizes"]["3000"]] == ["c", "c", "b"]
    assert decision["why_undecided"] == ["the blocks fall into the rows b, c"]


def test_two_blocks_are_too_few(tmp_path):
    decision = _decision(_report(tmp_path, [Made(tmp_path / "set").block(1).block(2).done()]), "1")
    assert decision["row"] is None and "2 whole blocks" in decision["why_undecided"][0]


def test_a_missing_arm(tmp_path):
    made = Made(tmp_path / "set").block(1).block(2).block(3, without=("engine",))
    decision = _decision(_report(tmp_path, [made.done()]), "1")
    assert decision["row"] is None and decision["why_undecided"] == [
        "2 whole blocks at 3000 notes, and 3 are needed", "block 3 does not count: engine has 0 of 1 runs"]


def test_a_block_with_a_void_run_is_made_again_and_all_whole_blocks_count(tmp_path):
    void = {"engine": {"more": {"valid": False, "why_not": ["another process ran"]}, "charge": 880}}
    made = Made(tmp_path / "set").block(1).block(2, change=void).block(3).block(4)
    decision = _decision(_report(tmp_path, [made.done()]), "1")
    assert (decision["row"], decision["why_undecided"]) == ("c", [])
    assert decision["remarks"] == ["block 2 does not count: 2-5-engine is not valid"]
    # A fourth whole block with another answer counts as the first three do.
    more = Made(tmp_path / "more").block(1).block(2).block(3).block(4, change={"engine": {"charge": 880}})
    assert _decision(_report(tmp_path, [more.done()]), "1")["row"] is None


def test_a_missing_mix_leaves_only_the_door_unknown(tmp_path):
    change = {"engine": {"charge": 880}}
    under = _report(tmp_path, [_three(tmp_path, without=("mix",), change=change)])
    # Row b holds before anything asks for the door.
    assert _decision(under, "1")["row"] == "b"
    over = _report(tmp_path, [_three(tmp_path, name="other", without=("mix",))])
    assert _decision(over, "1")["row"] is None
    assert _decision(over, "1")["why_undecided"][1].endswith("a number that a rule needs is unknown: mix has 0 of 1 runs")


def test_a_run_that_is_not_valid_is_shown_with_its_reasons_and_decides_nothing(tmp_path):
    change = {("worker-lean", True): {"more": {"valid": False, "why_not": ["another process ran"]}}}
    made = Made(tmp_path / "set").block(1).block(2).block(3, change=change)
    made.run("engine", 4, order=1, broke=True)
    found = _report(tmp_path, [made.done()])
    words = report.render(found)
    assert "3-7-worker-lean-again: another process ran" in words and "4-1-engine: the run broke off" in words
    assert _decision(found, "1")["row"] is None
    assert found["sizes"]["3000"]["arms"]["worker-lean"]["runs"] == 5
    assert found["manifests"][0]["runs"] == found["manifests"][0]["used"] == 22


def test_another_number_of_notes_never_decides_and_can_undo(tmp_path):
    here = _three(tmp_path)
    same = _three(tmp_path, name="same", notes=10_000)
    other = _three(tmp_path, name="other", notes=10_000, change={"engine": {"charge": 880}})
    assert _decision(_report(tmp_path, [here, same]), "1")["row"] == "c"
    decision = _decision(_report(tmp_path, [here, other]), "1")
    assert decision["row"] is None and decision["why_undecided"] == ["at 10000 notes the row is b, at 3000 notes c"]
    assert [block["row"] for block in decision["sizes"]["10000"]] == ["b"] * 3
    assert _decision(_report(tmp_path, [same]), "1")["row"] is None
    # A smaller vault is shown and undoes nothing. A larger one without a row is named.
    small = _three(tmp_path, name="small", notes=300, change={"engine": {"charge": 880}})
    decision = _decision(_report(tmp_path, [here, small]), "1")
    assert decision["row"] == "c" and [block["row"] for block in decision["sizes"]["300"]] == ["b"] * 3
    void = Made(tmp_path / "void").block(1, notes=10_000, without=("engine",)).done()
    decision = _decision(_report(tmp_path, [here, void]), "1")
    assert decision["row"] == "c"
    assert decision["remarks"] == ["block 1 at 10000 notes says nothing: engine has 0 of 1 runs"]


def test_memory_alone_says_twice_and_the_processor_stands_in_the_way(tmp_path):
    # By memory 99 and 198 cells. By the processor 98.5 for both.
    found = _report(tmp_path, [_three(tmp_path)], node=_node(tmp_path, cores=98.5))
    decision = _decision(found, "1")
    assert decision["row"] == "a" and decision["in_the_way"].endswith("the processor request of a cell, not Rust.")
    assert decision["in_the_way"] in report.render(found)
    # A little under twice by memory, or a full stack that is worth it: no such words.
    near = _three(tmp_path, name="near", change={"engine": {"charge": 401}})
    assert _decision(_report(tmp_path, [near], node=_node(tmp_path, cores=98.5)), "1")["in_the_way"] is None
    assert _decision(_report(tmp_path, [_three(tmp_path, name="far")]), "1")["in_the_way"] is None


def test_other_limits_of_a_node_are_printed_and_decide_nothing(tmp_path):
    outlooks = [{"name": "more memory", "source": "a design", "change": {"memory": 199_000}},
                {"name": "a smaller request", "source": "a wish", "change": {"request.cores": 0.25}}]
    folder = _three(tmp_path)
    plain, found = (_report(tmp_path, [folder], node=_node(tmp_path, cores=100, **more)) for more in ({}, {"outlooks": outlooks}))
    assert plain["decisions"] == found["decisions"]
    engine = found["sizes"]["3000"]["arms"]["engine"]
    # 198,000 / 500 by memory, but 100 / 1 by the processor; 100 / 0.75 with the smaller request.
    assert engine["outlooks"]["more memory"]["memory"] == 396 and engine["outlooks"]["more memory"]["cells"] == 100
    assert engine["outlooks"]["a smaller request"]["cells"] == Fraction(400, 3)
    assert "a smaller request (a wish)" in report.render(found) and "| engine | 100.00 | processor | 133.33 |" in report.render(found)
    for wrong in ({"name": "x", "source": "y", "change": {"speed": 1}}, {"name": "x", "change": {"memory": 1}}):
        with pytest.raises(report.ReportError):
            _node(tmp_path, outlooks=[wrong])


def test_null_is_unknown_and_never_zero(tmp_path):
    look = {"t": 11 * S, "last": 7_330 * S, "file": 0, "current": 0, "same": 0, "gap": 0}
    void = {"engine": {"samples": [{**look, "charge": 400}, {**look, "charge": None}]}}
    found = _report(tmp_path, [_three(tmp_path, change=void)])
    engine = next(run for run in found["runs"] if run["arm"] == "engine")
    assert engine["charge"] is None and not engine["valid"] and _decision(found, "1")["row"] is None
    # Unknown vectors matter only where a rule needs them.
    unknown = {"more": {"vectors": {"held": None, "on_disk": None}}}
    far = _report(tmp_path, [_three(tmp_path, name="far", change={"engine": unknown})])
    near = _report(tmp_path, [_three(tmp_path, name="near", change={"engine": {**unknown, "charge": 880}})])
    assert _decision(far, "1")["row"] == "c" and _decision(near, "1")["row"] is None
    assert far["sizes"]["3000"]["engine"]["without_vectors"] is None
    node = _node(tmp_path, disk_cells=None)
    assert report.cells(node, 400)["cells"] is None and report.cells(node, 400)["memory"] == 198
    assert "| disk_cells | unknown | made up |" in report.render(_report(tmp_path, [_three(tmp_path, name="n")], node=node))


# ------------------------------------------------------------------- the encoder


def test_the_cost_of_the_encoder_is_added_once_twice_and_not_at_all(tmp_path):
    cost = {"worker": {"tiny": [1], "served": [2], "more": 200}, "engine": {"tiny": [1], "served": [2], "more": 70},
            "encoder_sha256": "x"}
    small = _three(tmp_path, encoder="tiny-1024")
    found = _report(tmp_path, [small], encoder_cost=cost)
    sums = {arm: (row["charge"], row["sum"]) for arm, row in found["sizes"]["3000"]["arms"].items()}
    assert sums == {"worker": (1_000, 1_200), "worker-lean": (900, 1_100), "service": (1_200, 1_400), "mix": (1_500, 1_770),
                    "engine": (400, 470)}
    # The rules take the sum: 1,200 / 570 is over twice, and with the door 1,200 / 670 is over 1.5.
    first = _decision(found, "1")["sizes"]["3000"][0]["each"][0]
    assert first["ratio"] == Fraction(1_200, 570) and _decision(found, "1")["row"] == "c"
    assert "(sum)" in report.render(found)
    # With the served encoder there is nothing to add, even when the file is given.
    served = _report(tmp_path, [_three(tmp_path, name="served")], encoder_cost=cost)
    assert served["sizes"]["3000"]["arms"]["mix"]["sum"] == 1_500 and "(sum)" not in report.render(served)


def test_the_small_encoder_without_its_cost_decides_nothing(tmp_path):
    found = _report(tmp_path, [_three(tmp_path, encoder="tiny-1024"), _three(tmp_path, FILES, "files", encoder="tiny-1024")])
    assert [row["row"] for row in found["decisions"]] == [None] * 3
    assert all("--encoder-cost" in row["why_undecided"][0] for row in found["decisions"])
    assert "no question can be decided" in report.render(found)
    unknown = {"worker": {"more": None}, "engine": {"more": 70}}
    found = _report(tmp_path, [tmp_path / "set"], encoder_cost=unknown)
    assert _decision(found, "1")["row"] is None and found["sizes"]["3000"]["arms"]["engine"]["sum"] == 470


# -------------------------------------------------------------- what is an error


def test_a_recording_among_the_runs_is_none_of_them(tmp_path):
    """Catches a report that stops because the recorder wrote into the manifest of the runs, as it does for its hashes."""
    made = Made(tmp_path / "set").block()
    line = {"run": "recording", "arm": "recording", "block": None, "order": None, "again": False, "commit": "c0"}
    made.lines = [{**line, "state": "began"}, {**line, "state": "ended", "valid": True, "files": {"frames.jsonl": "x"}},
                  *made.lines]
    (tmp_path / "set/recording").mkdir()
    loaded = report.load([made.done()])
    assert len(loaded["runs"]) == len(STORE) == loaded["manifests"][0]["runs"]


@pytest.mark.parametrize(("change", "words"), [
    ({"more": {"commit": "c1"}}, "more than one commit"),
    ({"encoder": "tiny-1024"}, "more than one encoder"),
    ({"more": {"store_sha256": "another"}}, "more than one store"),
    ({"more": {"encoder_sha256": "another"}}, "more than one encoder"),
    ({"notes": 10_000}, "more than one number of notes"),
    ({"manifest": {"plan_sha256": "other"}}, "more than one plan"),
])
def test_runs_that_differ_are_never_mixed(tmp_path, change, words):
    with pytest.raises(report.ReportError, match=words):
        report.load([_three(tmp_path, change={"engine": change})])


def test_each_machine_builds_its_own_store_from_the_same_seed(tmp_path):
    made = Made(tmp_path / "set")
    for block in (1, 2, 3):
        made.block(block, more={"store_sha256": f"store-{block}"})
    found = _report(tmp_path, [made.done()])
    assert found["built"]["store_sha256"] == ["store-1", "store-2", "store-3"] and _decision(found, "1")["row"] == "c"
    assert "store store-1, store-2, store-3" in report.render(found)


def test_the_manifest_is_checked_first(tmp_path):
    folder = Made(tmp_path / "set").block().done()
    assert report.load([folder])["manifests"][0]["runs"] == 7
    assert len(report.load(sorted(path for path in folder.iterdir() if path.is_dir()))["runs"]) == 7
    with pytest.raises(report.ReportError, match="1-5-engine is in the manifest and not among the runs"):
        report.load([path for path in folder.iterdir() if path.is_dir() and path.name != "1-5-engine"])
    (folder / "1-5-engine" / "samples.jsonl").write_text("{}\n")
    (folder / "1-5-engine" / "replies" / "3.json").unlink()
    (folder / "1-5-engine" / "replies" / "4.json").write_text("{}")
    (folder / "9-1-mix").mkdir()
    with pytest.raises(report.ReportError) as error:
        report.load([folder])
    for words in ("samples.jsonl is changed", "replies/3.json is missing", "replies/4.json is changed",
                  "9-1-mix is among the runs and not in the manifest"):
        assert words in str(error.value)


@pytest.mark.parametrize("change", [{"memory": "much"}, {"sources": {}}, {"job": {"memory": 1}}, {"cores": True}])
def test_a_node_without_a_limit_or_a_source_is_refused(tmp_path, change):
    with pytest.raises(report.ReportError):
        _node(tmp_path, **change)


# ---------------------------------------------------------------- the numbers of a run


def test_a_line_that_stands_for_forty_looks_counts_as_forty(tmp_path):
    rows = [{"t": 11 * S, "last": 15 * S, "charge": 500, "file": 1, "current": 9, "same": 39, "gap": S // 10},
            # It began in the hour and goes on into the burst, so it is a look at both.
            {"t": 3_000 * S, "last": 3_650 * S, "charge": 700, "file": 5, "current": 9, "same": 0, "gap": 3 * S},
            {"t": 3_700 * S, "last": 7_300 * S, "charge": 600, "file": 1, "current": 9, "same": 0, "gap": 0},
            # After the last phase: not part of the run's result.
            {"t": 8_000 * S, "last": 8_000 * S, "charge": 9_000, "file": 1, "current": 9, "same": 0, "gap": 0}]
    made = Made(tmp_path / "set").run("worker", samples=rows).done()
    run = report.load([made])["runs"][0]
    assert run["looks"] == 43 and run["gap"] == 3 * S
    assert (run["charge"], run["peak_phase"]) == (700, "hour")
    assert {name: phase["charge"] for name, phase in run["phases"].items()} == {
        "warm": 500, "hour": 700, "burst": 700, "saves": 600, "idle": 600}


def test_processor_time_and_the_box_at_one_time(tmp_path):
    files = {"processes.jsonl": [
        # Two sweeps. Each process has its highest at another time, and the box never held 90 + 80.
        {"t": 100 * S, "role": "worker", "pid": 1, "pss": 90, "private": 80}, {"t": 101 * S, "role": "door", "pid": 2, "pss": 10, "private": 5},
        {"t": 200 * S, "role": "worker", "pid": 1, "pss": 20, "private": 10}, {"t": 201 * S, "role": "door", "pid": 2, "pss": 80, "private": 70}]}
    run = report.load([Made(tmp_path / "set").run("mix", files=files).done()])["runs"][0]
    assert run["phases"]["hour"]["pss"] == 100 and run["phases"]["hour"]["private"] == {"door": 70, "worker": 80}
    assert run["phases"]["burst"]["pss"] is None
    # 480 s in the 3,600 s of the hour; 150 s in its busiest five minutes; 7 s in the idle hour.
    assert run["cores"] == {"hour": Fraction(480, 3_600), "busiest": Fraction(1, 2)}
    assert run["phases"]["idle"]["cpu_seconds"] == 7
    assert (run["first_answer_seconds"], run["first_answer_cpu_seconds"]) == (5, 3)


def test_the_value_of_a_secret_is_kept_back(tmp_path):
    switches = {"worker": {"EVERMATTER_CLOUD_CELL_TOKEN": "a-token-of-the-run", "EVERMATTER_CPU_THREADS": "1"}}
    made = Made(tmp_path / "set").block(change={"worker": {"manifest": {"switches": switches}, "more": {"facts": switches}}})
    found = _report(tmp_path, [made.done()])
    for words in (report.render(found), json.dumps(report._plain(found))):
        assert "a-token-of-the-run" not in words and "EVERMATTER_CLOUD_CELL_TOKEN" in words
    assert "EVERMATTER_CPU_THREADS=1" in report.render(found)


def test_twins_couples_engine_and_on_demand(tmp_path):
    change = {("worker-lean", True): {"charge": 1_000}, "engine": {"held": 150}}
    size = _report(tmp_path, [_three(tmp_path, change=change)])["sizes"]["3000"]
    lean = [row for row in size["twins"] if row["arm"] == "worker-lean"]
    assert [(row["block"], row["gap"], row["share"]) for row in lean] == [(b, 100, Fraction(1, 9)) for b in (1, 2, 3)]
    couple = next(row for row in size["couples"] if (row["first"], row["base"]) == ("engine", "worker-lean"))
    # 1,000 / 500 and 1,100 / 500, each in three blocks.
    assert couple["cells"] == {"lowest": 2, "median": Fraction(21, 10), "highest": Fraction(11, 5), "count": 6}
    assert couple["memory"] == {"lowest": -600, "median": -550, "highest": -500, "count": 6}
    engine = size["engine"]
    assert (engine["alone"], engine["without_vectors"], engine["with_door"]) == (400, 250, 500)
    # At 10% awake: 99,000 / (400 + 95 + 100) and 99,000 / (95 + 100).
    assert size["on_demand"]["rows"][0] == {"awake": Fraction(1, 10), "with_engine": Fraction(99_000, 595),
                                            "python_alone": Fraction(99_000, 195)}


# ------------------------------------------------------------------ requests and pairs


@pytest.mark.parametrize(("rust", "counts"), [(94, False), (95, True)])
def test_a_kind_under_95_percent_does_not_count_as_rust(rust, counts):
    requests = [{"kind": "search", "by": "rust" if n < rust else "python"} for n in range(100)]
    row = report.served([{"arm": "mix", "valid": True, "requests": requests}])["mix"]["search"]
    assert row["share"] == Fraction(rust, 100) and row["is_rust"] is counts


def test_nobody_is_named_for_a_burst_and_the_burst_is_shown(tmp_path):
    """Catches a kind that loses its place because four callers asked at once, one that keeps it although Python answered,
    and a burst in which Rust gave most back and the report says nothing of it."""
    several = {"kind": "search", "by": None, "why": report.SEVERAL}
    alone = [{"kind": "search", "by": "rust", "why": None}] * 19 + [{"kind": "search", "by": "python", "why": "slots"}]
    row = report.served([{"arm": "mix", "valid": True, "requests": [several] * 100 + alone}])["mix"]["search"]
    assert (row["rust"], row["all"], row["is_rust"]) == (19, 20, True)
    # The replayer names nobody for what the engine did not serve, and that is not Rust's.
    not_served = {"kind": "search", "by": None, "why": "not_ported"}
    assert report.served([{"arm": "engine", "valid": True, "requests": [*alone, not_served]}])["engine"]["search"]["all"] == 21

    more = {"served": {"burst": {"rust": 30, "python": 90}},
            "facts": {"unsent": {"burst": 1100}, "given_back": {"burst": {"slots": 80, "saves_pending": 10}}}}
    words = report.render(_report(tmp_path, [_three(tmp_path, change={"mix": {"more": more}})]))
    assert "| 1-4-mix | 100 | 1100 | 25.0% | saves_pending 10, slots 80 |" in words


@pytest.mark.parametrize(("freed", "row"), [(50, "c"), (51, None)])
def test_memory_that_the_kernel_takes_back_must_not_count(tmp_path, freed, row):
    """Catches a decision on a charge of which over 5% was only kept for later."""
    read = lambda size: {"more": {"facts": {"kernel_reclaimable": {"bytes": size}}}}  # noqa: E731
    folder = _three(tmp_path, change={arm: read(CHARGES[arm] * freed // 1000) for arm in set(STORE)} | {
        "worker": read(freed), "service": {"more": {"facts": {"kernel_reclaimable": {"bytes": None, "why": "not root"}}}}})
    found = _report(tmp_path, [folder])
    decision = _decision(found, "1")
    assert decision["row"] == row and any("taken back" in why for why in decision["why_undecided"]) == (row is None)
    words = report.render(found)
    assert "is not checked, in: 1-3-service, 2-3-service, 3-3-service." in words and "| 5.0% |" in words or row is None


def test_a_wrong_reply_takes_its_kind_out_and_noise_of_python_does_not(tmp_path):
    noisy = {n: _reply("search", f"spelled {n}") for n in (4, 6)}
    change = {
        "mix": {"replies": {3: _reply("page_read", "another text"), 4: _reply("search", "spelled so"),
                            8: _reply("search", "only here")}},
        # What two Python runs answer in two ways is not Rust's doing.
        ("worker", True): {"replies": noisy},
    }
    found = _report(tmp_path, [_three(tmp_path, change=change)], _pairs({"page_read": 2, "search": 2}))
    page, search = (found["wrong_replies"]["mix"][kind] for kind in ("page_read", "search"))
    # The other arms are held against worker too, and answered as it did.
    assert {arm: kinds["page_read"]["wrong"] for arm, kinds in found["wrong_replies"].items()} == {
        "mix": 3, "service": 0, "worker-lean": 0}
    assert (page["wrong"], page["same"], page["compared"]) == (3, 147, 150)
    assert page["examples"][0]["n"] == 3 and "truth" in page["examples"][0]["classes"]
    assert (search["python_differs"], search["wrong"], search["same"]) == (3, 3, 144)
    kinds = found["processor"][0]["kinds"]
    assert kinds["page_read"]["not_rust"] == ["3 wrong replies"]
    assert "| mix | page_read | 150 | 147 | 0 | 3 | 0 | out |" in report.render(found)


def test_python_noise_excuses_only_the_same_place_and_never_a_page_that_python_does_not_name():
    def judged(one, two, mine):
        replies = {"w": one, "x": two, "m": mine}
        requests = {name: {"n": 1, "status": "ok", "reply": json.dumps(reply)} for name, reply in replies.items()}
        report_reply = pytest.MonkeyPatch()
        report_reply.setattr(report, "_reply", lambda run, n: replies[run["name"]])
        try:
            return report._judge({"name": "m"}, requests["m"], [({"name": name}, requests[name]) for name in ("w", "x")])
        finally:
            report_reply.undo()

    base = {"note": "a rake", "count": 1, "hits": [{"path": "Notes/rake.md"}]}
    assert judged(base, {**base, "note": "the rake"}, {**base, "note": "one rake"})[0] == "python_differs"
    # The twins differ in the note. That says nothing about the count.
    verdict, classes = judged(base, {**base, "note": "the rake"}, {**base, "note": "one rake", "count": 2})
    assert verdict == "wrong" and any("count" in name for name in classes)
    # Two runs of Python that name two pages do not allow a third one.
    other = {**base, "hits": [{"path": "Notes/saw.md"}]}
    verdict, classes = judged(base, other, {**base, "hits": [{"path": "Notes/secret.md"}]})
    assert verdict == "wrong" and "governance" in classes


def test_the_hash_of_a_saved_page_is_no_difference_and_its_name_is():
    """Catches an edit that counts as wrong because its page holds another second, and one of another page that does not."""
    def judged(mine, kind="edit"):
        replies = {"w": {"id": "abcdefg.aaaa", "after_hash": "1", "path": "Notes/rake.md"}, "m": mine}
        requests = {name: {"n": 1, "kind": kind, "status": "ok", "reply": json.dumps(reply)} for name, reply in replies.items()}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(report, "_reply", lambda run, n: replies[run["name"]])
            return report._judge({"name": "m"}, requests["m"], [({"name": "w"}, requests["w"])])[0]

    assert judged({"id": "abcdefg.bbbb", "after_hash": "2", "path": "Notes/rake.md"}) == "same"
    assert judged({"id": "gfedcba.aaaa", "after_hash": "1", "path": "Notes/rake.md"}) == "wrong"
    assert judged({"id": "abcdefg.bbbb", "after_hash": "2", "path": "Notes/saw.md"}) == "wrong"
    # A read has no such excuse: both arms read one version of the page.
    assert judged({"id": "abcdefg.bbbb", "after_hash": "1", "path": "Notes/rake.md"}, "page_read") == "wrong"


def test_what_a_search_finds_while_an_arm_still_loads_is_not_judged():
    """Catches an arm that is out because its index was ready at another moment of the warm-up than Python's."""
    def judged(phase, kind):
        runs = [{"run": arm, "arm": arm, "set": "store", "block": 1, "valid": True, "folder": "x", "requests": [
            {"n": 1, "phase": phase, "kind": kind, "status": "ok", "reply": arm}]} for arm in ("worker", "mix")]
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(report, "_reply", lambda run, n: {"hits": [{"path": f"Notes/{run['arm']}.md"}]})
            row = report.judge_replies(runs)[0]["mix"][kind]
        return row["wrong"], row["not_compared"]

    assert judged("warm", "search") == judged("warm", "recall") == (0, 1)
    assert judged("hour", "search") == judged("warm", "page_read") == (1, 0)


def test_too_much_noise_leaves_a_kind_unknown():
    row = {"compared": 100, "same": 95, "python_differs": 5, "wrong": 0, "not_compared": 0}
    assert report.reply_verdict(row) == "in"
    assert report.reply_verdict({**row, "same": 94, "python_differs": 6}) == "unknown"
    assert report.reply_verdict({**row, "same": 94, "wrong": 1}) == "out"
    assert report.reply_verdict({**row, "compared": 0, "same": 0, "python_differs": 0}) == "unknown"


def test_how_long_a_caller_waited():
    requests = [{"kind": "search", "phase": "hour", "status": "ok", "begin": 10, "end": 10 + wait} for wait in range(1, 101)]
    requests.append({"kind": "search", "phase": "hour", "status": "failed", "begin": 0, "end": 10**9})
    row = report.latency([{"arm": "cell", "requests": requests}])["cell"]["search"]["hour"]
    assert row == {"count": 100, "middle": 50, "p95": 95}
    # The replayer restores the store between two requests, and that time is not the engine's.
    asked = [{"n": 7, "kind": "search", "phase": "hour", "status": "ok", "begin": 0, "end": 9_000}]
    found = report.latency([{"arm": "engine", "facts": {"engine_ns": {"7": 40}}, "requests": asked}])
    assert found["engine"]["search"]["hour"]["middle"] == 40


def _pairs(times, arms=("worker", "mix"), count=20):
    return [{"kind": kind, "pair": pair, "first": arms[pair % 2], "arms": list(arms), "cpu": [S // 1_000, int(time * S / 1_000)],
             "wall": [1, 1], "by": ["python", "rust"], "why": [None, None]} for kind, time in times.items()
            for pair in range(1, count + 1)]


def test_seconds_for_a_thousand_requests_of_the_mix(tmp_path):
    folder = Made(tmp_path / "set").block().done()
    lines = _pairs({"search": 0.5, "note": 2.0})
    mix = {**dict.fromkeys(plan.KINDS, 0), "search": 3, "note": 1}
    couple = _report(tmp_path, [folder], lines, mix=mix)["processor"][0]
    # 1 ms each in the worker; 750 at 0.5 ms and 250 at 2 ms in the mix.
    assert couple["seconds_for_1000"] == [1, Fraction(875, 1_000)]
    assert couple["kinds"]["search"]["real"] and couple["kinds"]["note"]["ratio"] == 2
    # A kind of the mix without pairs makes the sum unknown.
    found = _report(tmp_path, [folder], lines)
    assert found["processor"][0]["seconds_for_1000"] == [None, None] and found["mix_invented"]
    words = report.render(found)
    assert "invented" in words and "| recall | 0 | unknown |" in words


# ------------------------------------------------------------------------- the whole


def test_parts_of_python(tmp_path):
    def point(name, anonymous, tracer, objects, encoder):
        rest = anonymous - tracer - objects
        return {"name": name, "smaps_rollup": {"anonymous_bytes": anonymous},
                "tracemalloc": {"overhead_bytes": tracer, "current_bytes": objects},
                "derived": {"model_native_bytes": encoder, "unreturned_allocator_bytes": rest - encoder}}
    shares = {"cell": {"points": [point("import", 200, 20, 100, 0), point("first_governed_write", 1_000, 90, 300, 400)]}}
    rows = {row["part"].split(":")[0].split(",")[0]: row for row in report.python_parts(shares)}
    assert [row["frees_when_gone"] for row in rows.values()] == [400, 200, 180, 130]
    imports = rows["interpreter and imports"]
    assert imports["frees_now"] is None and imports["frees_when_gone"] == 180
    # The four parts are the memory less the tracer's: 1,000 - 90.
    assert sum(row["frees_when_gone"] for row in rows.values()) == 910
    words = report.render(_report(tmp_path, [Made(tmp_path / "set").block().done()], shares=shares))
    assert "| interpreter and imports | - |" in words


def test_the_command_takes_runs_without_pairs_and_says_so(tmp_path):
    """Catches a report that asks for pairs before any were made. A file that is named and missing is an error still."""
    _node(tmp_path)
    call = [str(_three(tmp_path)), "--node", str(tmp_path / "node.json")]
    assert report.main([*call, "--out", str(tmp_path / "out")]) == 0
    assert json.loads((tmp_path / "out" / "report.json").read_text())["processor"] == []
    assert "No pairs." in (tmp_path / "out" / "report.md").read_text()
    assert report.main([*call, "--pairs", str(tmp_path / "none.jsonl"), "--out", str(tmp_path / "other")]) == 2


def test_the_command_writes_both_files_with_the_same_numbers(tmp_path, capsys):
    store, files = _three(tmp_path), _three(tmp_path, FILES, "files")
    _node(tmp_path)
    (tmp_path / "pairs.jsonl").write_text("".join(json.dumps(line) + "\n" for line in _pairs({"search": 0.5})))
    call = [str(store), str(files), "--pairs", str(tmp_path / "pairs.jsonl"), "--node", str(tmp_path / "node.json"),
            "--price", "198"]
    assert report.main([*call, "--out", str(tmp_path / "out")]) == 0
    assert "a full stack is worth a design" in capsys.readouterr().out
    found = json.loads((tmp_path / "out" / "report.json").read_text())
    engine = found["sizes"]["3000"]["arms"]["engine"]
    assert (engine["whole_cells"], engine["price_of_a_cell"]) == (198, 1)
    words = (tmp_path / "out" / "report.md").read_text()
    for expected in ("the manifest names 21 runs, and 21 are used", "| a | the smallest term of worker-lean",
                     "admission count", "was not measured", "made up", "Encoder unloaded when idle", "no upper limit"):
        assert expected in words
    (store / "1-1-worker" / "run.json").write_text("{}")
    assert report.main([*call, "--out", str(tmp_path / "other")]) == 2 and not (tmp_path / "other").exists()
