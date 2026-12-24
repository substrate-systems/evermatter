from __future__ import annotations

import argparse
import json
import random
import time
from types import SimpleNamespace

import pytest
from user_cost import arms, encoder, pairs, run
from user_cost import box as boxes_module

SECOND = 1_000_000_000


class Boxes:
    """Made-up boxes on a made-up clock: each request costs a known time, and each box idles at a known rate."""

    def __init__(self, cost, *, idle=None, calm=True, answer=None):
        self.time, self.used, self.asked = 0, dict.fromkeys(cost, 0.0), []
        self.cost, self.idle, self.calm, self.answer = cost, idle or {}, calm, answer or {}
        self.waits = []

    def sleep(self, seconds):
        self.time += round(seconds * SECOND)
        for arm in self.used:
            self.used[arm] += seconds * SECOND * self.idle.get(arm, 0)

    def asks(self, arm):
        def ask(request):
            self.asked.append((request["n"], arm))
            self.sleep(0.2)
            self.used[arm] += self.cost[arm](request)
            return {"status": "ok", "by": "python", "why": None, "reply": {}, **self.answer.get(arm, {})}
        return ask

    def quiet(self, arm, saving):
        self.waits.append((arm, saving))
        self.sleep(2 if saving else 0.5)
        return self.calm

    def compare(self, requests, arms):
        return pairs.compare({arm: self.asks(arm) for arm in self.cost},
                             {arm: lambda arm=arm: round(self.used[arm]) for arm in self.cost},
                             requests, arms=arms, quiet=self.quiet, clock=lambda: self.time, sleep=self.sleep)


def _requests(count, kinds=("search",)):
    return [{"n": n, "kind": kind} for n, kind in enumerate((kind for _ in range(count) for kind in kinds), 1)]


def _cost(times):
    """A cost that depends on the request alone, between 10 and 30 ms."""
    return lambda request: times * random.Random(request["n"]).uniform(0.01, 0.03) * SECOND


def test_twice_the_cost_comes_out_as_two_whatever_the_boxes_use_when_idle():
    boxes = Boxes({"worker": _cost(1), "mix": _cost(2)}, idle={"worker": 0.02, "mix": 0.3})
    found = boxes.compare(_requests(40), ("worker", "mix"))
    kind = found["kinds"]["search"]
    assert kind["ratio"] == pytest.approx(2, abs=1e-4) and kind["real"] is True
    assert kind["interval"] == pytest.approx([2, 2], abs=1e-4)
    assert [row["used"] for row in found["idle"]] == pytest.approx([0.02, 0.3])
    # Without the idle rate taken off, 0.7 s at 0.3 would have stood on top of each request.
    assert max(line["cpu"][1] for line in found["pairs"]) < 0.0601 * SECOND


def test_the_same_arm_twice_is_no_difference():
    noise = random.Random(3)
    cost = lambda request: _cost(1)(request) * noise.uniform(0.8, 1.2)  # noqa: E731
    kind = Boxes({"worker": cost, "worker-again": cost}).compare(_requests(100), ("worker", "worker-again"))["kinds"]["search"]
    assert kind["real"] is False and abs(kind["ratio"] - 1) < 0.1
    assert kind["interval"][0] < 1 < kind["interval"][1] and kind["lowest"] < 0.9 and kind["highest"] > 1.1
    one = Boxes({"worker": _cost(1)}).compare(_requests(10), ("worker", "worker"))
    assert one["kinds"]["search"]["ratio"] == 1 and one["pairs"][0]["arms"] == ["worker", "worker"]


def test_one_wild_pair_is_shown_and_does_not_decide():
    wild = lambda request: _cost(1)(request) * (200 if request["n"] == 17 else 1)  # noqa: E731
    kind = Boxes({"worker": _cost(1), "mix": wild}).compare(_requests(100), ("worker", "mix"))["kinds"]["search"]
    assert kind["ratio"] > 1.5 and kind["highest"] == pytest.approx(200, rel=1e-3) and kind["lowest"] == pytest.approx(1)
    assert kind["interval"][0] == pytest.approx(1) and kind["real"] is False


def test_the_first_place_changes_with_each_pair_of_a_kind():
    # Two kinds in turn: by the count of all requests, one kind would always meet the same arm first.
    boxes = Boxes({"worker": _cost(1), "mix": _cost(1)})
    found = boxes.compare(_requests(4, ("search", "note")), ("worker", "mix"))
    for name in ("search", "note"):
        assert [line["first"] for line in found["pairs"] if line["kind"] == name] == ["worker", "mix"] * 2
    assert boxes.asked[:6] == [(1, "worker"), (1, "mix"), (2, "worker"), (2, "mix"), (3, "mix"), (3, "worker")]
    # A save waits for the work after it. The two waits at each end belong to the idle rate.
    assert boxes.waits[2:6] == [("worker", False), ("mix", False), ("worker", True), ("mix", True)]


def test_the_ratio_is_that_of_the_means_and_can_be_calculated_from_the_lines():
    lines = [{"kind": "note", "pair": pair, "first": "worker", "arms": ["worker", "mix"], "cpu": cpu, "wall": [1, 1],
              "by": ["python", by], "why": [None, None]}
             for pair, (cpu, by) in enumerate([([100, 100], "rust"), ([300, 900], "python")], 1)]
    kind = pairs.summary(json.loads(json.dumps(lines)))["note"]
    # (100 + 900) / (100 + 300) = 2.5; the mean of 1 and 3 would be 2.
    assert kind["ratio"] == 2.5 and kind["mean"] == [200, 500]
    assert (kind["lowest"], kind["highest"], kind["rust"]) == (1, 3, [0, 0.5])
    assert pairs.summary(lines) == pairs.summary(lines)
    with pytest.raises(ValueError):
        pairs.summary([*lines, {**lines[0], "arms": ["cell", "cell-lean"]}])


@pytest.mark.parametrize(("second", "real"), [(110, False), (111, True), (90, False), (89, True)])
def test_real_begins_over_ten_percent(second, real):
    lines = [{"kind": "note", "arms": ["worker", "mix"], "cpu": [100, second], "by": ["python", "rust"]}] * 5
    assert pairs.summary(lines)["note"]["real"] is real


@pytest.mark.parametrize(("change", "why"), [
    ({"answer": {"mix": {"status": "failed", "by": None, "why": "gone"}}}, "failed: gone"),
    ({"calm": False}, "the box did not get quiet"),
])
def test_what_was_not_measured_is_unknown_and_never_zero(change, why):
    found = Boxes({"worker": _cost(1), "mix": _cost(1)}, **change).compare(_requests(3), ("worker", "mix"))
    assert all(line["cpu"][1] is None and line["why"][1] == why for line in found["pairs"])
    kind = found["kinds"]["search"]
    assert kind["ratio"] is None and kind["real"] is None and "3 of 3" in kind["why_not"]


def _rows(first, second, unknown):
    known = [[first, second]] * (100 - len(unknown))
    return [{"kind": "note", "arms": ["worker", "mix"], "cpu": cpu, "by": ["python", "rust"]} for cpu in known + unknown]


def test_a_few_unknown_pairs_are_left_out_and_must_not_carry_the_result():
    kind = pairs.summary(_rows(100, 200, [[100, None]] * 5))["note"]
    assert (kind["unknown"], kind["ratio"], kind["real"]) == (5, 2, True) and kind["with_unknown"] == [2, 2]
    six = pairs.summary(_rows(100, 200, [[100, None]] * 6))["note"]
    assert six["ratio"] is None and six["real"] is None and "6 of 100" in six["why_not"]
    # One slow request of the second arm was seen. By the known pairs it costs 0.6 times the first; were the five unknown
    # ones as slow, it would cost more than the first. So nothing is proven.
    known = [[100, 50]] * 94 + [[100, 1_000]]
    rows = [{"kind": "note", "arms": ["worker", "mix"], "cpu": cpu, "by": ["python", "rust"]} for cpu in known]
    assert pairs.summary(rows)["note"]["real"] is True
    kind = pairs.summary(rows + _rows(0, 0, [[100, None]] * 5)[-5:])["note"]
    assert kind["ratio"] == 0.6 and kind["with_unknown"][1] == 1.07 and kind["real"] is False


def test_a_box_is_settled_when_its_processor_rests():
    clock = {"time": 0}
    # Busy for 1.5 s, then at 1% of a processor.
    used = lambda: min(clock["time"], 1.5 * SECOND) + 0.01 * clock["time"]  # noqa: E731
    sleep = lambda seconds: clock.update(time=clock["time"] + round(seconds * SECOND))  # noqa: E731
    quiet = pairs.settled({"worker": used}, clock=lambda: clock["time"], sleep=sleep, limit=20)
    assert quiet("worker", False) and 1.7 * SECOND <= clock["time"] <= 1.8 * SECOND
    clock["time"] = 0
    assert quiet("worker", True) and 3.4 * SECOND <= clock["time"] <= 3.6 * SECOND
    never = pairs.settled({"worker": lambda: clock["time"]}, clock=lambda: clock["time"], sleep=sleep, limit=20)
    assert not never("worker", False)


def test_asking_who_answered_costs_the_arm_nothing():
    """Catches `mix` charged with the reading of its own counters, which no user asks for."""
    boxes = Boxes({"worker": _cost(1), "mix": _cost(1)})

    def who():
        boxes.used["mix"] += SECOND
        return "rust", None

    boxes.answer["mix"] = {"who": who}
    found = boxes.compare(_requests(10), ("worker", "mix"))
    assert found["kinds"]["search"]["ratio"] == pytest.approx(1, abs=1e-6)
    assert all(line["by"] == ["python", "rust"] for line in found["pairs"])


@pytest.mark.parametrize("ill", [[], ["the door rested"]])
def test_the_program_writes_every_pair_and_marks_those_that_do_not_count(tmp_path, monkeypatch, ill):
    """Catches pairs of a broken arm that stand among the good ones, and an arm or a box that stays behind."""
    left = []

    class Stand:
        def __init__(self, name):
            self.name = name

        def start(self, box):
            left.append(self.name)

        def ask(self, request):
            return {"status": "ok", "by": "python", "why": None, "reply": {}}

        def stop(self):
            left.remove(self.name)

        processes = dict

        def health(self):
            return ill if self.name == "mix" else []

    def box(name):
        left.append(name)
        return SimpleNamespace(name=name, reader=SimpleNamespace(cpu=lambda: time.monotonic_ns() // 100),
                               close=lambda: left.remove(name))

    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setattr(run, "arm_for", lambda given, name, place: Stand(name))
    monkeypatch.setattr(boxes_module, "make", box)
    monkeypatch.setattr(run, "on_a_disk", lambda folder: None)
    monkeypatch.setattr(arms, "commit", lambda: "c0")
    monkeypatch.setattr(encoder, "label", lambda model: "small")
    plan = tmp_path / "plan.jsonl"
    plan.write_text("".join(json.dumps(line) + "\n" for line in _requests(2)))
    good = pairs.measure(argparse.Namespace(arms=["worker", "mix"], out=tmp_path, plan=plan, engine=plan, encoder=model,
                                            share=0.03, idle_seconds=0.05))
    assert good == (not ill) and left == []
    name, other = ("pairs-void.jsonl", "pairs.jsonl") if ill else ("pairs.jsonl", "pairs-void.jsonl")
    lines = [json.loads(line) for line in (tmp_path / name).read_text().splitlines()]
    assert [line["pair"] for line in lines] == [1, 2] and not (tmp_path / other).exists()
    (told,) = [json.loads(line) for line in (tmp_path / "pairs-arms.jsonl").read_text().splitlines()]
    assert told["why_not"] == [f"mix: {why}" for why in ill] and [row["arm"] for row in told["idle"]] == ["worker", "mix"]
