from __future__ import annotations

import json
from collections import Counter

import pytest
from user_cost import plan, run

CATALOGUE = {
    "notes": 600, "seed": 7, "mode": "store",
    "pages": [{"path": f"Knowledge Base/Notes/Insights/tool-{i}.md", "title": f"Tool {i} of the shed",
               "line": f"Tool {i} hangs on this hook."} for i in range(600)]
    + [{"path": f"Knowledge Base/Sources/book-{i}.md", "title": f"Book {i}"} for i in range(30)],
    "collections": [{"name": "Plant beds", "key": "bed", "text": "plant", "number": "height", "rows": 200},
                    {"name": "Tool loans", "key": "loan", "text": "tool", "number": "days", "rows": 200}],
    "words": [f"{a}{b}" for a in ("oak", "fern", "rake", "saw", "moss", "path", "gate", "shelf", "lamp", "rope")
              for b in ("", "wood", "land", "side", "ing", "er", "house", "yard")],
    "vectors": 1400,
}


def _made(**changes):
    return plan.make(CATALOGUE, 7, burst_each=50, **changes)


def test_same_catalogue_and_seed_give_the_same_bytes(tmp_path):
    catalogue = tmp_path / "store.json"
    catalogue.write_text(json.dumps(CATALOGUE), encoding="utf-8")
    call = ["--catalogue", str(catalogue), "--burst", "50"]
    for name, seed in (("a", "7"), ("b", "7"), ("c", "8")):
        assert plan.main([*call, "--seed", seed, "--out", str(tmp_path / name)]) == 0
    first, second, other = ((tmp_path / name).read_bytes() for name in "abc")
    assert first and first == second != other
    # A plan is never written over.
    assert plan.main([*call, "--seed", "7", "--out", str(tmp_path / "a")]) == 2


@pytest.mark.parametrize("made", [_made(), plan.for_pairs(CATALOGUE, 7, 100)])
def test_no_request_twice_and_every_kind_there(made):
    assert {line["kind"] for line in made} == set(plan.KINDS)
    assert [line["n"] for line in made] == list(range(1, len(made) + 1))
    assert len({json.dumps([line["tool"], line["arguments"]], sort_keys=True) for line in made}) == len(made)
    queries = [line["arguments"]["query"] for line in made if line["kind"] == "search"]
    assert {len(query.split()) for query in queries} == {1, 3}
    # Another limit would not make a query new: its vector is cached.
    assert len({frozenset(query.split()) for query in queries}) == len(queries)


def test_phases_have_what_the_order_says():
    made = _made()
    by_phase = {phase: [line for line in made if line["phase"] == phase] for phase in plan.PHASES}
    assert Counter(line["kind"] for line in by_phase["warm"]) == dict.fromkeys(plan.READING, 3)
    assert Counter(line["kind"] for line in by_phase["saves"]) == dict.fromkeys(plan.SAVING, 20)
    assert not by_phase["idle"]
    burst = by_phase["burst"]
    assert Counter(line["caller"] for line in burst) == dict.fromkeys(range(4), 50)
    assert {line["kind"] for line in burst} == set(plan.READING)
    # The four callers send together, five times a second, so that a fast arm has its 60 s of load too.
    assert [line["at_ms"] for line in burst] == [turn * 200 for turn in range(50) for _ in range(4)]
    assert plan.BURST_EACH * plan.BURST_GAP_MS == 60_000
    hour = by_phase["hour"]
    assert len(hour) == 60 and set(Counter(line["kind"] for line in hour).values()) == {8, 9}
    times = [line["at_ms"] for line in hour]
    assert times == sorted(times) and 0 <= times[0] and times[-1] < 3_600_000
    gaps = [after - before for before, after in zip(times, times[1:], strict=False)]
    # Clumps of a few, and at least a minute without a request between two of them.
    assert all(gap <= 6_000 or gap >= 60_000 for gap in gaps)
    assert sum(gap >= 60_000 for gap in gaps) >= 10 and sum(gap <= 6_000 for gap in gaps) >= 25


def test_the_default_plan_fits_into_the_default_phases():
    """Catches saves that come too slowly for their phase: each run would then be worth nothing."""
    made = plan.make(CATALOGUE, 7)
    for phase, seconds in run.PHASES.items():
        assert max((line["at_ms"] for line in made if line["phase"] == phase), default=0) < seconds * 1000, phase


def test_a_short_hour_holds_its_requests_and_changes_none_of_them(tmp_path):
    catalogue = tmp_path / "store.json"
    catalogue.write_text(json.dumps(CATALOGUE), encoding="utf-8")
    call = ["--catalogue", str(catalogue), "--seed", "7", "--burst", "50", "--pace", "5"]
    assert plan.main([*call, "--out", str(tmp_path / "long")]) == 0
    assert plan.main([*call, "--hour-seconds", "300", "--out", str(tmp_path / "short")]) == 0
    long, short = ([json.loads(line) for line in (tmp_path / name).read_text().splitlines()] for name in ("long", "short"))
    times = [line["at_ms"] for line in short if line["phase"] == "hour"]
    assert len(times) == 5 and times == sorted(times) and times[-1] < 300_000
    bare = lambda lines: [{**line, "at_ms": None} for line in lines]  # noqa: E731
    assert bare(long) == bare(short)
    assert plan.main([*call, "--hour-seconds", "0", "--out", str(tmp_path / "none")]) == 2


def test_a_weight_of_zero_leaves_a_kind_out_and_changes_no_other_request():
    mix = {**plan.DEFAULT_MIX, "recall": 0, "edit": 0}
    made = _made(mix=mix)
    assert {line["kind"] for line in made} == set(plan.KINDS) - {"recall", "edit"}
    of = lambda lines: [line["arguments"] for line in lines if line["kind"] == "note"]  # noqa: E731
    assert of(made)[:8] == of(_made())[:8]
    # 60 requests, weights 2:1:1 -> 30, 15, 15.
    mix = {**dict.fromkeys(plan.KINDS, 0), "search": 2, "note": 1, "page_read": 1}
    hour = Counter(line["kind"] for line in _made(mix=mix) if line["phase"] == "hour")
    assert hour == {"search": 30, "note": 15, "page_read": 15}


@pytest.mark.parametrize("mix", [{}, {"search": 1}, dict.fromkeys(plan.KINDS, 0), {**plan.DEFAULT_MIX, "x": 1},
                                 {**plan.DEFAULT_MIX, "note": -1}, {**plan.DEFAULT_MIX, "note": None}])
def test_a_mix_that_is_no_mix_is_refused(mix):
    with pytest.raises(plan.PlanError):
        plan.check_mix(mix)


def test_a_catalogue_that_is_too_small_is_refused_and_never_repeats():
    small = {**CATALOGUE, "pages": CATALOGUE["pages"][:20]}
    with pytest.raises(plan.PlanError, match="page_read"):
        plan.make(small, 7, burst_each=600)


def test_the_product_takes_the_shapes():
    """Each request passes the model of its public tool, or is a passthrough of the surface."""
    from evermatter import public_surface, public_tools

    checked = set()
    for line in _made():
        if line["tool"] in public_tools.TOOLS:
            public_tools.TOOLS[line["tool"]].model.model_validate(line["arguments"])
        else:
            assert line["tool"] in public_surface.PASSTHROUGH_COMMANDS.values()
        checked.add(line["tool"])
    assert checked == set(plan.TOOLS.values())


def test_observations_go_to_pages_that_cite_no_source_and_edits_to_the_others_too():
    """Catches a plan whose observations Rust gives back one by one, so that no arm measures a save in Rust."""
    pages = [{**page, "cites": place % 2 == 0} for place, page in enumerate(CATALOGUE["pages"])]
    cites = {page["title"]: page["cites"] for page in pages}
    made = plan.make({**CATALOGUE, "pages": pages}, 7, burst_each=1)
    on = {kind: {cites[line["arguments"]["note"]] for line in made if line["kind"] == kind} for kind in ("observation", "edit")}
    assert on["observation"] == {False} and True in on["edit"]
    with pytest.raises(plan.PlanError, match="cite no Source"):
        plan.make({**CATALOGUE, "pages": [{**page, "cites": True} for page in pages]}, 7, burst_each=1)


def test_no_client_recalls_so_often_that_the_advice_of_a_recap_falls_due():
    """Catches a plan whose recalls Python keeps for itself, because each reply is too full for the advice that it owes."""
    from evermatter import episode_nudge

    clients = Counter(line.get("client") for line in _made() if line["kind"] == "recall")
    assert None not in clients and len(clients) > 1
    # Two of them may be asked again in the warm-up before the advice falls due.
    assert max(clients.values()) + 2 < episode_nudge.EPISODE_NUDGE_ACTIVATIONS
    assert not any("client" in line for line in _made() if line["kind"] != "recall")


def test_saves_go_to_pages_that_nothing_reads_and_an_edit_changes_a_sentence_of_the_page():
    made = _made()
    pages = {page["title"]: page for page in CATALOGUE["pages"]}
    title = {page["path"]: page["title"] for page in CATALOGUE["pages"]}
    read = {title.get(line["arguments"]["page"], line["arguments"]["page"]) for line in made if line["kind"] == "page_read"}
    changed = [line["arguments"] for line in made if line["kind"] in ("observation", "edit")]
    assert changed and not read & {arguments["note"] for arguments in changed}
    assert not any(arguments["note"].startswith("Book") for arguments in changed)
    edits = [arguments for arguments in changed if "old_text" in arguments]
    # The title stays: a page that gets another name moves its links too, and that is another job.
    assert edits and all(edit["old_text"] == pages[edit["note"]]["line"] and edit["old_text"] in edit["new_text"]
                         for edit in edits)
    without = {**CATALOGUE, "pages": [{"path": page["path"], "title": page["title"]} for page in CATALOGUE["pages"]]}
    with pytest.raises(plan.PlanError, match="edited"):
        plan.make(without, 7, burst_each=1)
