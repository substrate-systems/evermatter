"""What the large import's search rule judges, and how the run reads it (design D10 of `scale-agent-led-imports`).

Pure decisions, the scripts that run in the pod against a stub of the product package, and scripted readings.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cloud_rehearsal import large_import, large_import_fixture
from cloud_rehearsal import large_import_search as search
from cloud_rehearsal.report import StepFailure

PAGE = "Knowledge Base/Sources/a.md"
NOW = 10_000.0


def _filed(seconds_before, page=PAGE, *, text=True):
    return {page: search.Filed("notes/a.md", NOW - seconds_before, text)}


def _state(*, late=None, first=None, judged=1, **extra):
    return {"judged": judged, "out_of_order": late or {}, "looked_again": first if first is not None else late or {},
            "waiting": 0, "released": 0, "waiting_without_exact_row": 0, "meaning": None, **extra}


def _reading(point=None, **changes):
    return {"at_seconds": 5.0, "point": point, "unread": None, "due": 1, "late": [], "late_by_state": {}, "meaning": None, **changes}


SETTLED = [_reading("notes settle"), _reading("media settle")]
POINTS = ("notes settle", "media settle")


# --- the census ----------------------------------------------------------------------------


@pytest.mark.parametrize("state", [search.HIDDEN, search.NO_EXACT_ROW, search.UNREADABLE])
def test_a_page_filed_301_seconds_before_the_reading_and_not_in_order_fails_and_says_why(state):
    judged = search.judge_reading(_state(late={PAGE: state}), _filed(301), NOW)

    assert [(row["page"], row["state"]) for row in judged["late"]] == [(PAGE, state)]
    problems = search.check_census([_reading(**judged), *SETTLED], POINTS)
    assert len(problems) == 1 and state in problems[0]


def test_a_page_filed_299_seconds_before_the_reading_fails_nothing():
    judged = search.judge_reading(_state(late={PAGE: search.NO_EXACT_ROW}), _filed(299), NOW)

    assert judged["late"] == [] and judged["due"] == 0
    assert search.check_census([_reading(**judged), *SETTLED], POINTS) == []


def test_a_page_that_was_late_while_files_were_filed_fails_also_when_the_next_reading_finds_it_in_order():
    late = _reading(**search.judge_reading(_state(late={PAGE: search.HIDDEN}), _filed(400), NOW))
    recovered = _reading(**search.judge_reading(_state(), _filed(400), NOW))

    assert search.check_census([late, recovered, *SETTLED], POINTS)
    assert search.check_census([recovered, *SETTLED], POINTS) == []


def test_a_page_that_the_second_look_finds_in_order_is_counted_and_not_late():
    judged = search.judge_reading(_state(first={PAGE: search.UNREADABLE}, late={}), _filed(400), NOW)

    assert judged["late"] == [] and judged["second_look"] == 1


def test_an_artifacts_page_is_not_judged_by_the_text_census():
    judged = search.judge_reading(_state(late={PAGE: search.HIDDEN}), _filed(400, text=False), NOW)

    assert judged["late"] == [] and judged["due"] == 0


@pytest.mark.parametrize("state", [None, {"unread": "the custody could not be proved"}])
def test_an_unread_reading_judges_nothing_and_is_null(state):
    judged = search.judge_reading(state, _filed(400), NOW)

    assert judged["unread"] and judged["late"] is None and judged["due"] is None and judged["waiting"] is None


def test_a_reading_that_looked_at_fewer_pages_than_were_filed_is_unread_and_not_clean():
    assert "0 pages" in search.judge_reading(_state(judged=0), _filed(400), NOW)["unread"]


def test_an_unread_reading_fails_at_a_settle_point_and_is_a_gap_elsewhere():
    unread = search.judge_reading(None, {}, NOW)
    between = [*SETTLED, _reading(**unread)]
    at_settle = [_reading("notes settle", **unread), SETTLED[1]]

    assert search.check_census(between, POINTS) == []
    assert search.census_gaps(between) == [{"at_seconds": 5.0, "why": unread["unread"]}]
    assert "notes settle" in search.check_census(at_settle, POINTS)[0]
    assert "media settle" in search.check_census(SETTLED[:1], POINTS)[0]  # a settle point that was never read


def test_a_page_counts_as_filed_at_the_end_of_the_call_after_which_the_run_lists_it_and_keeps_that_time():
    filed, seen = {}, set()
    texts = {"_Imports/i/a.md": "a.md", "_Imports/i/b.md": "b.md"}

    search.note_filed(filed, seen, {"_Imports/i/a.md": "A.md", "_Imports/i/x.dat": "X.md"}, texts, 100.0)
    search.note_filed(filed, seen, {"_Imports/i/a.md": "A.md", "_Imports/i/b.md": "B.md"}, texts, 200.0)

    assert filed == {"A.md": search.Filed("a.md", 100.0, True), "X.md": search.Filed("_Imports/i/x.dat", 100.0, False),
                     "B.md": search.Filed("b.md", 200.0, True)}
    assert seen == {"_Imports/i/a.md", "_Imports/i/x.dat", "_Imports/i/b.md"}


# --- the sampled words ---------------------------------------------------------------------


def _sample(**changes):
    return search.Sample(**{"folder": "notes", "original": "notes/a.md", "word": "w", "page": PAGE, "filed_at": 100.0, **changes})


@pytest.mark.parametrize("changes, words", [
    ({"found_after": 301.0, "state": search.HIDDEN}, "hidden"),
    ({"found_after": None, "state": search.NO_EXACT_ROW}, "no_exact_row"),
    ({"found_after": None, "state": None}, "unread"),
    ({"page": None, "filed_at": None}, "never listed"),
])
def test_a_sample_that_was_not_found_in_time_fails_and_says_what_the_page_was(changes, words):
    problems = search.check_samples([_sample(**changes)])

    assert len(problems) == 1 and "notes/a.md" in problems[0] and words in problems[0]


def test_a_sample_found_within_300_seconds_passes_and_no_samples_at_all_do_not():
    assert search.check_samples([_sample(found_after=300.0)]) == []
    assert search.check_samples([])


# --- the restarts --------------------------------------------------------------------------


def _pod(span, name, *, restarts=0, reason=None, final=False, unread=None):
    return {"span": span, "pod": name, "restarts": restarts, "reason": reason, "final": final, "unread": unread}


def test_a_restart_fails_and_a_pod_that_an_upload_or_a_discard_replaced_does_not():
    ends = ["notes upload", "notes discard"]
    clean = [_pod(0, "p0", final=True), _pod(1, "p1"), _pod(1, "p1", final=True), _pod(2, "p2", final=True)]

    assert search.check_restarts(clean, ends) == []
    assert search.pods_report(clean, ends) == {
        "served": [{"pod": name, "restarts": 0, "reason": None} for name in ("p0", "p1", "p2")],
        "replaced_on_purpose": [{"pod": "p0", "by": "notes upload"}, {"pod": "p1", "by": "notes discard"}]}
    assert "p1" in search.check_restarts([*clean[:2], _pod(1, "p1", restarts=1, final=True), clean[3]], ends)[0]
    assert "OOMKilled" in search.check_restarts([*clean[:3], _pod(2, "p2", reason="OOMKilled", final=True)], ends)[0]


def test_a_pod_that_nothing_replaced_on_purpose_is_a_restart():
    (problem,) = search.check_restarts([_pod(0, "p0"), _pod(0, "p9", final=True)], [])

    assert "p9" in problem


def test_restarts_that_could_not_be_read_at_the_end_of_a_pod_pass_nothing():
    unread = [_pod(0, None, restarts=None, final=True, unread="no pod")]

    assert search.check_restarts([_pod(0, "p0"), *unread], [])
    assert search.check_restarts([_pod(0, "p0")], [])  # the last look at the pod is missing
    assert search.check_restarts([], [])


# --- meaning search ------------------------------------------------------------------------


def _meaning(left, eligible=100):
    return {"eligible": eligible, "covered": eligible - left, "not_covered": left}


@pytest.mark.parametrize("settled, first, second, passes", [
    (_meaning(50), _meaning(40), _meaning(30), True), (_meaning(0), _meaning(0), _meaning(0), True),
    (_meaning(50), _meaning(30), _meaning(30), True),  # all progress came in the first hour
    (_meaning(50), _meaning(50), _meaning(49), True),  # slow
    (_meaning(50), _meaning(50), _meaning(50), False), (_meaning(30), _meaning(20), _meaning(50), False),
    (None, _meaning(50), _meaning(30), True), (None, _meaning(50), _meaning(50), False),
    (_meaning(50), None, _meaning(30), True), (None, None, _meaning(0), False), (_meaning(50), _meaning(30), None, False),
    (_meaning(0, eligible=0), None, _meaning(0, eligible=0), False)])
def test_meaning_search_must_make_some_progress_or_owe_no_page(settled, first, second, passes):
    assert (search.check_meaning(settled, first, second) == []) is passes


def test_the_projected_finish_is_what_is_left_over_what_the_hour_gained_and_null_without_a_gain():
    assert search.projected_finish_hours(_meaning(50), _meaning(30), 3600) == 1.5
    assert search.projected_finish_hours(_meaning(50), _meaning(30), 600) == 0.25
    assert search.projected_finish_hours(_meaning(50), _meaning(50), 3600) is None
    assert search.projected_finish_hours(None, _meaning(50), 3600) is None


# --- evidence that decides nothing ---------------------------------------------------------


def _tick(label, age=None, scopes=()):
    return {"label": label, "ready": {"retrieval": {"catalogue_unchanged_seconds": age, "lagging_scopes": list(scopes)}}}


def test_a_checkpoint_that_stood_still_for_a_long_time_is_reported_and_fails_nothing():
    rows = [_tick("notes.paging", 7_000.0, ["kb"]), _tick("notes.paging", 9_000.0), _tick("cell.observe", 9_500.0, ["kb"]),
            {"label": "notes.paging", "cell_error": "CommandFailed"}]

    assert search.checkpoint_age(rows) == {
        "longest_unchanged_seconds": 7_000.0, "ticks_with_a_reported_lag": 1, "ticks_with_readiness": 2}
    assert search.checkpoint_age([])["longest_unchanged_seconds"] is None
    assert search.check_census(SETTLED, POINTS) == []


def test_each_repair_pass_is_listed_with_its_kind_cause_refusal_and_result():
    def event(name, **fields):
        return json.dumps({"ts": "t", "event": f"lexical_repair_{name}", "fields": fields})

    log = "\n".join([
        event("finished", kind="full", result="published", duration_s=9.0), "not json", "[]",
        event("started", kind="catch_up", paths=3, causes="catalogue_lag"),
        event("finished", kind="catch_up", result="declined", declined_for="too_many_paths", duration_s=1.5),
        event("started", kind="full", paths=0, causes="pass_declined")])

    assert [(p["kind"], p["causes"], p["declined_for"], p["result"]) for p in search.repair_passes(log)] == [
        ("full", None, None, "published"), ("catch_up", "catalogue_lag", "too_many_paths", "declined"),
        ("full", "pass_declined", None, None)]
    assert search.repair_passes("no events") == []


def test_memory_is_reported_by_kind_with_the_current_value_the_peak_and_the_limit():
    rows = [{"memory_kinds": {"anon": 5, "file": 9}, "memory_current": 14, "memory_peak": 20, "memory_limit": 50},
            {"memory_kinds": {"anon": 7, "file": 2}, "memory_current": 9, "memory_peak": 21, "memory_limit": 50}, {}]

    found = search.memory_by_kind(rows)

    assert found["anon"] == {"current": 7, "peak": 7} and found["file"] == {"current": 2, "peak": 9}
    assert found["slab"] == {"current": None, "peak": None}
    assert found["total"] == {"current": 9, "peak": 21, "limit": 50}


# --- the scripts in the pod ----------------------------------------------------------------


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


STUB = {
    # A new process reads a vault as `nested` until it binds the vault's own layout, and a cell's vault may be `root`.
    "layout": """
BOUND = []
def bind(root): BOUND.append(root)
""",
    "adoption_run": """
import json
from pathlib import Path
from evermatter import layout
class AdoptionRunStore:
    def __init__(self, root):
        assert layout.BOUND == [root], 'the layout of the vault is not bound'
    def load(self, run_id): return json.loads((Path(__file__).parents[1] / 'world.json').read_text())['runs'][run_id]
""",
    "derived_receipts": """
import json
from pathlib import Path
from types import SimpleNamespace
CALLS = []
def snapshot_pending_visibility(root, *, limit, footprint_only):
    assert limit == 1 and footprint_only is True
    world = json.loads((Path(__file__).parents[1] / 'world.json').read_text())
    looks = world['custody']
    look = looks[min(len(CALLS), len(looks) - 1)]
    CALLS.append(1)
    found = SimpleNamespace(outcome=look.get('outcome', 'complete'), paths=frozenset(look.get('after', {})))
    if 'missing' not in look:
        found.after_hashes = look.get('after', {})
    return found
""",
    "lexstore": """
import json
from pathlib import Path
CALLS = []
def page_content_hashes(root, rel_paths):
    world = json.loads((Path(__file__).parents[1] / 'world.json').read_text())
    looks = world['rows']
    rows = looks[min(len(CALLS), len(looks) - 1)]
    CALLS.append(1)
    return {path: rows.get(path) for path in rel_paths}
""",
    "recall_migration": """
import json, os
from pathlib import Path
from types import SimpleNamespace
def _world(): return json.loads((Path(__file__).parents[1] / 'world.json').read_text())
def disk_status(root):
    assert os.environ['EVERMATTER_DISABLE_EMBEDDINGS']
    return {'serving': {'sidecar': 'serving'}, 'building': {'sidecar': 'building'} if 'building' in _world() else None}
def _eligible_pages(root):
    for path, mtime in _world()['eligible'].items():
        yield root / path, SimpleNamespace(rel_path=path, mtime=mtime)
""",
    "embeddings": """
import json
from pathlib import Path
from types import SimpleNamespace
def get_embedding_index(root, *, path=None):
    world = json.loads((Path(__file__).parents[1] / 'world.json').read_text())
    name = 'serving' if path is None else Path(path).name
    return SimpleNamespace(path=Path('/state/serving'), file_mtimes=lambda: world[name])
""",
}


@pytest.fixture
def pod(tmp_path):
    """Runs a script of the pod with the local Python, against a stub product and a small vault."""
    package = tmp_path / "stub" / "evermatter"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    for name, source in STUB.items():
        (package / f"{name}.py").write_text(source)
    vault = tmp_path / "vault"
    vault.mkdir()

    def execute(script, *args, files=(), **world):
        for name, text in dict(files).items():
            (vault / name).write_text(text)
        (tmp_path / "stub" / "world.json").write_text(json.dumps({"custody": [{}], "eligible": {}, "serving": {}, **world}))
        before = sorted(vault.iterdir())
        done = subprocess.run([sys.executable, "-c", script.replace("/data/vault", str(vault)), *args], capture_output=True,
                              text=True, check=True, timeout=60, env={**os.environ, "PYTHONPATH": str(tmp_path / "stub")})
        assert sorted(vault.iterdir()) == before  # the scripts write nothing
        return json.loads(done.stdout)

    return execute


def _runs(*pages):
    return {"r1": {"outcomes": {f"_Imports/i/{page}": {"status": "applied", "target_path": page} for page in pages}}}


ASK = json.dumps({"runs": ["r1"], "paths": [], "meaning": True})


def test_the_filed_script_lists_the_page_of_each_original_and_leaves_out_what_was_not_filed(pod):
    runs = _runs("a.md")
    runs["r1"]["outcomes"]["_Imports/i/bad.md"] = {"status": "failed", "code": "X"}

    assert pod(large_import.FILED_SCRIPT, "r1", runs=runs, rows=[{}]) == {"_Imports/i/a.md": "a.md"}


def test_the_state_script_names_each_page_that_is_not_in_order_with_its_reason(pod):
    files = {name: name for name in ("exact.md", "released.md", "hidden.md", "deleted.md", "changed.md", "norow.md")}
    rows = {name: _hash(name) for name in files} | {"changed.md": _hash("old"), "gone.md": _hash("gone")}
    del rows["norow.md"]
    after = {"released.md": _hash("released.md"), "hidden.md": _hash("another text"), "deleted.md": None, "norow.md": _hash("norow.md")}

    found = pod(large_import.STATE_SCRIPT, ASK, files=files, runs=_runs(*files, "gone.md"), rows=[rows], custody=[{"after": after}])

    assert found["out_of_order"] == {"hidden.md": search.HIDDEN, "deleted.md": search.HIDDEN, "changed.md": search.NO_EXACT_ROW,
                                     "norow.md": search.NO_EXACT_ROW, "gone.md": search.UNREADABLE}
    assert found["looked_again"] == found["out_of_order"] and found["judged"] == 7
    assert (found["waiting"], found["released"], found["waiting_without_exact_row"]) == (4, 1, 1)


def test_the_state_script_looks_once_more_at_a_page_that_was_not_in_order(pod):
    found = pod(large_import.STATE_SCRIPT, ASK, files={"a.md": "a"}, runs=_runs("a.md"), rows=[{}, {"a.md": _hash("a")}])

    assert found["out_of_order"] == {} and found["looked_again"] == {"a.md": search.NO_EXACT_ROW}


@pytest.mark.parametrize("custody", [[{"missing": True}], [{"outcome": "unprovable"}], [{}, {"outcome": "unprovable"}]])
def test_custody_that_cannot_be_read_leaves_the_reading_unread_and_never_reads_as_nothing_waits(pod, custody):
    found = pod(large_import.STATE_SCRIPT, ASK, files={"a.md": "a"}, runs=_runs("a.md"), rows=[{}], custody=custody)

    assert found["unread"] and "out_of_order" not in found


def test_an_overflow_of_the_custody_is_read_like_a_complete_one(pod):
    found = pod(large_import.STATE_SCRIPT, ASK, files={"a.md": "a"}, runs=_runs("a.md"), rows=[{"a.md": _hash("a")}],
                custody=[{"outcome": "overflow", "after": {"a.md": _hash("a"), "b.md": None}}])

    assert found["out_of_order"] == {} and found["waiting"] == 2


def test_a_page_with_current_vectors_that_still_waits_is_not_covered(pod):
    found = pod(large_import.STATE_SCRIPT, ASK, runs=_runs(), rows=[{}], custody=[{"after": {"waits.md": None}}],
                eligible={"covered.md": 1.5, "waits.md": 2.5, "old.md": 3.5, "none.md": 4.5},
                serving={"covered.md": 1.5, "waits.md": 2.5, "old.md": 1.0}, building={"old.md": 3.5})

    assert found["meaning"] == {"eligible": 4, "covered": 1, "not_covered": 3, "current_in_building": 1}


def test_the_state_script_answers_for_one_page_without_the_walk_of_the_eligible_pages(pod):
    ask = json.dumps({"runs": [], "paths": ["a.md"], "meaning": False})

    found = pod(large_import.STATE_SCRIPT, ask, files={"a.md": "a"}, runs={}, rows=[{}])

    assert found["out_of_order"] == {"a.md": search.NO_EXACT_ROW} and found["meaning"] is None


def test_the_sample_script_reads_the_memory_by_kind_and_leaves_a_missing_kind_unknown(tmp_path):
    (tmp_path / "memory.stat").write_text("anon 10\nfile 20\nkernel 30\nslab 40\nshmem 60\nanon_thp 99\n")
    script = large_import.SAMPLE_SCRIPT.replace("cg = '/sys/fs/cgroup/'", f"cg = {str(tmp_path) + '/'!r}")

    sample = json.loads(subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=60).stdout)

    assert sample["memory_kinds"] == {"anon": 10, "file": 20, "kernel": 30, "slab": 40, "shmem": 60}
    assert search.memory_by_kind([sample])["sock"] == {"current": None, "peak": None}
    assert sample["memory_anon"] == 10


# --- the run: its order, its clocks and its background readings ----------------------------


class Clock:
    """Stands for the runner's clock. The wait that ends first moves it, so an hour takes no time and tasks keep their order."""

    def __init__(self):
        self.now, self.ends = 1_000.0, []

    async def wait(self, watch, seconds):
        end = self.now + max(0.0, seconds)
        self.ends.append(end)
        try:
            while not watch._stopping.is_set():
                for _ in range(5):  # the other tasks go on to their own waits
                    await asyncio.sleep(0)
                if end == min(self.ends):
                    self.now = max(self.now, end)
                    return
        finally:
            self.ends.remove(end)

    def monotonic(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()

    async def at_once(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(large_import, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=time.sleep))
    monkeypatch.setattr(large_import.asyncio, "to_thread", at_once)
    monkeypatch.setattr(large_import.Watch, "pause", lambda watch, seconds: clock.wait(watch, seconds))
    return clock


def _plan(clock, minutes=325, **changes):
    return large_import.LargeImportPlan(sizing=None, ceiling=1, reserve=1, cli_image="x", deadline=clock.now + minutes * 60,
                                        free_bytes=0, **changes)


def _watch(clock, monkeypatch, answer, *, client=None, **plan):
    """A watch whose readings of the pod come from `answer(script, args)`."""
    monkeypatch.setattr(large_import, "exec_json", lambda _ctx, script, *args, **_kwargs: answer(script, args))
    monkeypatch.setattr(large_import, "pod_health", lambda _ctx: {
        "pod": "p", "containers": [{"name": "exomem", "restarts": 0, "last_termination_reason": None}]})
    made = _plan(clock, **plan)
    made.watch = large_import.Watch(None, made, client or Searches(lambda *_: {}))
    return made.watch


def _folder(name="notes"):
    specs = [large_import_fixture.Spec("a.md", "note", 1, large_import_fixture.FILED_TEXT, marked=True, sample="lonelyword")]
    entries = [large_import_fixture.Entry("a.md", 1, "x", large_import_fixture.FILED_TEXT)]
    folder = large_import.Folder(name, None, specs, entries, "x", True, "marked phrase")
    folder.import_id, folder.proof = "i", "p"
    return folder


class Searches:
    """An agent whose searches answer from a function of the query, with every call kept."""

    def __init__(self, answer):
        self.answer, self.asked, self.where = answer, [], ""

    async def call(self, name, arguments, **_kwargs):
        self.asked.append((name, arguments))
        found = self.answer(name, arguments)
        if isinstance(found, Exception):
            raise found
        return found, 0.5

    def stats(self):
        return {}


def test_a_sample_is_searched_from_the_end_of_its_file_call_until_its_page_is_a_hit(clock, monkeypatch):
    start = clock.now
    agent = Searches(lambda *_: {"hits": [{"path": PAGE}] if clock.now >= start + 40 else []})
    watch = _watch(clock, monkeypatch, lambda script, args: {"_Imports/i/a.md": PAGE}, client=agent)

    async def run():
        watch.begin_folder(_folder())
        await watch.call_ended("r1", clock.now)
        async with watch.searching("notes"):
            while clock.now < start + 100:
                await watch.pause(1)

    asyncio.run(run())

    (sample,) = watch.samples
    assert 40 <= sample.found_after <= 60 and sample.state is None and sample.searches > 1
    assert {arguments["query"] for _, arguments in agent.asked} == {"lonelyword"}
    assert search.check_samples(watch.samples) == []


def test_a_sample_that_is_late_reads_whether_its_page_was_hidden_or_had_no_exact_row(clock, monkeypatch):
    def answer(script, args):
        if script == large_import.FILED_SCRIPT:
            return {"_Imports/i/a.md": PAGE}
        assert json.loads(args[0]) == {"runs": [], "paths": [PAGE], "meaning": False}
        return _state(late={PAGE: search.HIDDEN})

    watch = _watch(clock, monkeypatch, answer, client=Searches(lambda *_: StepFailure("search_memory failed: WARMING")))

    async def run():
        watch.begin_folder(_folder())
        await watch.call_ended("r1", clock.now)
        async with watch.searching("notes"):
            await watch.pause_until(clock.now + 301)

    asyncio.run(run())

    (sample,) = watch.samples
    assert sample.found_after is None and sample.state == search.HIDDEN and "WARMING" in sample.error
    assert "hidden" in search.check_samples(watch.samples)[0]


def test_a_run_object_that_could_not_be_read_fails_the_census_and_is_read_again_after_the_next_call(clock, monkeypatch):
    answers = iter([StepFailure("no pod"), {"_Imports/i/a.md": PAGE}])
    asked = []

    def answer(script, args):
        asked.append(args)
        found = next(answers)
        if isinstance(found, Exception):
            raise found
        return found

    watch = _watch(clock, monkeypatch, answer)

    async def run():
        watch.begin_folder(_folder())
        await watch.call_ended("r1", 5.0)
        await watch.call_ended("r2", 9.0)

    asyncio.run(run())

    assert asked == [("r1",), ("r1", "r2")] and watch.filed[PAGE].at == 9.0
    assert any("run object" in problem for problem in watch.criteria()["census"])


def test_a_text_file_that_no_run_lists_fails_the_census(clock, monkeypatch):
    watch = _watch(clock, monkeypatch, lambda *_: {})
    watch.begin_folder(_folder())

    assert any("1 text files" in problem for problem in watch.criteria()["census"])


def test_a_reading_is_taken_every_ten_minutes_and_starts_its_clock_before_the_script(clock, monkeypatch):
    starts = []

    def answer(script, args):
        starts.append(clock.now)
        clock.now += 50
        return _state(judged=5)

    watch = _watch(clock, monkeypatch, answer)
    watch.run_ids = ["r1"]
    begin = clock.now

    async def run():
        task = asyncio.create_task(watch.run())
        while clock.now < begin + 2_000:
            await watch.pause(10)
        await watch.stop(task)

    asyncio.run(run())

    assert [at - begin for at in starts[:3]] == [600, 1200, 1800]
    assert [reading["at_seconds"] for reading in watch.readings] == [round(at - begin, 1) for at in starts]


def test_a_periodic_reading_that_fails_is_kept_as_unread_and_the_next_one_still_runs(clock, monkeypatch):
    answers = iter([StepFailure("the pod is stopped"), _state(judged=5)])

    def answer(script, args):
        found = next(answers, None) or _state(judged=5)
        if isinstance(found, Exception):
            raise found
        return found

    watch = _watch(clock, monkeypatch, answer)
    watch.run_ids = ["r1"]

    async def run():
        task = asyncio.create_task(watch.run())
        while len(watch.readings) < 2:
            await watch.pause(10)
        await watch.stop(task)

    asyncio.run(run())

    assert "stopped" in watch.readings[0]["unread"] and watch.readings[1]["unread"] is None


def test_periodic_readings_that_break_off_fail_the_census_and_keep_the_report(clock, monkeypatch):
    watch = _watch(clock, monkeypatch, lambda *_: {"judged": 5})  # a reply that lacks what the judging reads
    watch.run_ids = ["r1"]

    async def run():
        task = asyncio.create_task(watch.run())
        await watch.pause(700)
        await watch.stop(task)

    asyncio.run(run())

    assert any("ended early" in problem for problem in watch.criteria()["census"]) and watch.report()["readings"] == []


@pytest.mark.parametrize("smoke, hour", [(False, 3600), (True, 600)])
def test_the_observation_reads_at_one_and_at_two_hours_after_the_last_file_call(clock, monkeypatch, smoke, hour):
    ended = clock.now
    clock.now += 500  # the settle point and the discard

    def answer(script, args):
        left = 50 if clock.now < ended + 2 * hour else 20
        return _state(judged=5, meaning=_meaning(left)) if script == large_import.STATE_SCRIPT else {"status": 7}

    watch = _watch(clock, monkeypatch, answer, smoke=smoke)
    watch.last_call_ended, watch.run_ids = ended, ["r1"]
    out = {"phases": {}}

    asyncio.run(large_import.observe(watch.plan, out, SimpleNamespace(label=""), watch))

    points = {reading["point"]: reading["at_seconds"] + watch.started - ended for reading in watch.readings}
    assert points == {search.FIRST_HOUR: hour, search.SECOND_HOUR: 2 * hour}
    assert watch.criteria()["meaning_search"] == [] and watch.report()["index_queues_at_the_end"] == {"status": 7}
    stalled = {"meaning": _meaning(20)}
    watch.readings.insert(0, {**watch.readings[0], **stalled, "point": search.settle_point("media")})
    assert watch.criteria()["meaning_search"], "the last settle point is the start"
    assert watch.report()["meaning"]["projected_finish_hours"] == round(20 / 30 * hour / 3600, 2)


@pytest.mark.parametrize("minutes, points", [
    (129, {search.FIRST_HOUR: 60, search.TIME_SHORT: 119}),
    (69, {search.TIME_SHORT: 59}),
    (5, {search.TIME_SHORT: 0}),
])
def test_an_observation_that_the_deadline_cuts_short_reads_as_long_as_it_can_and_says_so(clock, monkeypatch, minutes, points):
    """Catches a run that filed everything, saw that the time was two minutes short, and watched the cell for none of it."""
    watch = _watch(clock, monkeypatch, lambda script, _: _state(judged=5) if script == large_import.STATE_SCRIPT else {"status": 7}, minutes=minutes)
    ended = watch.last_call_ended = clock.now
    watch.run_ids = ["r1"]

    with pytest.raises(StepFailure, match=f"{points[search.TIME_SHORT]} of 120 minutes"):
        asyncio.run(large_import.observe(watch.plan, {"phases": {}}, SimpleNamespace(label=""), watch))

    report = watch.report()
    assert {reading["point"]: round((reading["at_seconds"] + watch.started - ended) / 60) for reading in report["readings"]} == points
    assert report["index_queues_at_the_end"] == {"status": 7} and not report["criteria"]["meaning_search"]["passed"]


def test_the_default_deadline_holds_the_observation_after_three_hours_of_filing(clock, monkeypatch):
    watch = _watch(clock, monkeypatch, lambda *_: _state(judged=5))
    clock.now += 195 * 60
    watch.last_call_ended = clock.now

    asyncio.run(large_import.observe(watch.plan, {"phases": {}}, SimpleNamespace(label=""), watch))

    assert len(watch.readings) == 2


@pytest.fixture
def folder_run(clock, monkeypatch):
    """`run_folder` with each step that needs a cluster scripted; returns what happened, in order, with its time."""
    events = []
    folder = _folder()

    async def generate(*_args):
        return folder

    def step(name, result=None):
        async def run(*_args, **_kwargs):
            events.append((name, clock.now))
            return result
        return run

    def answer(script, args):
        if script == large_import.FILED_SCRIPT:
            return {"_Imports/i/a.md": PAGE}
        if script == large_import.STATE_SCRIPT:
            events.append(("reading", clock.now))
            return _state()
        return {"status": 3}

    def replies(name, arguments):
        if name == "read_page":
            events.append(("open", arguments["page"]))
            return {"path": PAGE, "body": "Remember marked phrase."}
        if arguments["query"] == "marked phrase":
            events.append(("recall", clock.now))
        return {"hits": [{"path": PAGE, "ref": None}]}

    agent = Searches(replies)
    watch = _watch(clock, monkeypatch, answer, client=agent)

    async def page_stage(_ctx, _agent, plan, _folder):
        await plan.watch.call_ended("r1", clock.now)
        events.append(("last file call", clock.now))
        clock.now += 20  # the status reads after the last call
        return {"manifest_proof": [], "filing": [], "no_space_failure": [], "compact_reply": []}

    for name, stub in (("generate", generate), ("upload", step("upload", {})), ("prove_stage", step("proof", [])),
                       ("page_stage", page_stage), ("discard", step("discard", ([], []))),
                       ("check_sources", step("sources", [])), ("keep_cell_app_logs", step("logs", {}))):
        monkeypatch.setattr(large_import, name, stub)
    monkeypatch.setattr(large_import, "enospc_count", lambda *_: None)
    folder.consumed = 1

    def run():
        out = {"phases": {}, "folders": {}}
        criteria = asyncio.run(large_import.run_folder(None, agent, watch.plan, out, SimpleNamespace(label=""), "notes", {}))
        return criteria, out

    return SimpleNamespace(run=run, events=events, watch=watch, agent=agent, folder=folder)


def test_the_folder_settles_and_is_judged_before_its_leftovers_are_discarded(folder_run):
    criteria, out = folder_run.run()

    names = [name for name, _ in folder_run.events if name not in ("logs", "proof")]
    assert names == ["upload", "last file call", "reading", "recall", "open", "discard", "sources"]
    at = dict(folder_run.events)
    assert at["last file call"] + 300 < at["reading"] < at["last file call"] + 310
    assert folder_run.watch.readings[0]["point"] == "notes settle"
    assert folder_run.watch.pod_spans == ["notes upload", "notes discard"]
    assert not any(criteria.values()) and "index_drained" not in criteria
    assert out["folders"]["notes"]["index_queues"] == {"status": 3}  # queues that are not empty decide nothing


def test_the_marked_file_is_searched_after_the_settle_point_and_opened_by_its_path(folder_run):
    criteria, _ = folder_run.run()

    at = dict(folder_run.events)
    assert at["recall"] > at["last file call"] + 300 and at["open"] == PAGE
    assert criteria["recall"] == []


@pytest.mark.parametrize("opened", [StepFailure("read_page failed: NOT_FOUND"), {"body": "another page"}])
def test_a_marked_hit_that_does_not_open_fails_recall(folder_run, opened):
    answer = folder_run.agent.answer
    folder_run.agent.answer = lambda name, arguments: opened if name == "read_page" else answer(name, arguments)

    criteria, _ = folder_run.run()

    assert len(criteria["recall"]) == 1 and "path" in criteria["recall"][0]


def test_a_settle_point_that_could_not_be_read_fails_the_census(folder_run, monkeypatch):
    def unreachable(_ctx, script, *_args, **_kwargs):
        if script == large_import.STATE_SCRIPT:
            raise StepFailure("the pod did not answer")
        return {"_Imports/i/a.md": PAGE}

    monkeypatch.setattr(large_import, "exec_json", unreachable)

    folder_run.run()

    assert any("notes settle" in problem for problem in folder_run.watch.criteria()["census"])


def test_filing_starts_the_clock_when_the_call_ended_and_not_when_the_run_was_read(clock, monkeypatch):
    def answer(script, args):
        clock.now += 33  # the read of the run object takes time
        return {"_Imports/i/a.md": PAGE}

    watch = _watch(clock, monkeypatch, answer)
    folder = _folder("media")
    watch.begin_folder(folder)
    called = clock.now

    class Agent:
        where = ""

        async def import_op(self, kind, **fields):
            clock.now += 7
            return {"run_id": "r1", "filing": "stopped", "stop": {}, "progress": {"filed": 1}}, 7.0

        async def call(self, *_args, **_kwargs):
            return {"stage": {"stage": "i", "proof": "p"}}, 0.1

    asyncio.run(large_import.file_pages(Agent(), watch.plan, folder))

    assert watch.filed[PAGE].at == called + 7 == watch.last_call_ended


def test_the_kernel_log_is_saved_on_a_pass_too(monkeypatch, tmp_path):
    (tmp_path / "diagnostics").mkdir()
    commands = []

    def run(command, **_kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout="kernel line\n", stderr="")

    async def folder(_ctx, _agent, plan, _out, _sampler, name, _space):
        plan.watch.last_call_ended = large_import.time.monotonic()
        return {"sources": []}

    async def observe(*_args):
        return None

    async def none(*_args, **_kwargs):
        return {}

    async def volume(_ctx):
        return {"pvc_request": "17Gi", "pvc_request_bytes": 17 * large_import_fixture.GIB, "cell_row_storage_gib": 17}

    sizing = large_import_fixture.Sizing(1, 1, 17, 1, 1, False, True, "", 1, 1)
    plan = large_import.LargeImportPlan(sizing=sizing, ceiling=1, reserve=1, cli_image="x", deadline=time.monotonic() + 60, free_bytes=0)
    ctx = SimpleNamespace(report=SimpleNamespace(stages={"large_import": {}}, environment={}), a=SimpleNamespace(cell_id="c", session=None),
                          stack=SimpleNamespace(workdir=tmp_path), resolver=None, browser=None, substrate=SimpleNamespace(redirect_uri=""))
    for name, stub in (("run", run), ("run_folder", folder), ("observe", observe), ("first_session", none), ("volume_state", volume),
                       ("keep_cell_app_logs", none), ("TenantClient", lambda *_: None), ("exec_json", lambda *_a, **_k: [1, 1]),
                       ("read_cell", lambda _ctx: None), ("save_cell_logs", lambda _ctx: None)):
        monkeypatch.setattr(large_import, name, stub)
    monkeypatch.setattr(large_import.Watch, "criteria", lambda _self: {"census": []})

    asyncio.run(large_import.run_large_import(ctx, plan))

    out = ctx.report.stages["large_import"]
    assert out["verdict"] == "pass"
    assert (tmp_path / "diagnostics" / "runner-dmesg.txt").read_text() == "kernel line\n"
    assert out["runner_kernel_log"]["returncode"] == 0 and any("dmesg" in command for command in commands)


def test_a_pod_is_looked_at_until_it_is_replaced_and_a_pod_between_two_jobs_is_not(clock, monkeypatch):
    watch = _watch(clock, monkeypatch, lambda *_: _state())
    names = iter(["old", "old", "between", "new"])
    monkeypatch.setattr(large_import, "pod_health", lambda _ctx: {
        "pod": next(names), "containers": [{"name": "exomem", "restarts": 0, "last_termination_reason": None}]})

    async def run():
        with contextlib.suppress(ZeroDivisionError):
            async with watch.replacing("notes upload"):
                await watch.look_at_pod()  # the upload still runs, and the old pod serves on
                await watch.look_at_pod()  # a pod that is there for a moment only
                raise ZeroDivisionError
        await watch.look_at_pod(final=True)

    asyncio.run(run())

    assert [(row["span"], row["pod"], row["final"]) for row in watch.pods] == [(0, "old", True), (0, "old", False), (1, "new", True)]
    assert search.check_restarts(watch.pods, watch.pod_spans) == []


# --- the step summary ----------------------------------------------------------------------


def test_the_summary_shows_the_search_criteria_and_what_the_readings_found(capsys):
    path = Path(__file__).parents[1] / "summarize.py"
    spec = importlib.util.spec_from_file_location("summarize", path)
    summarize = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(summarize)
    run = {"verdict": "fail", "mode": "full", "search": {
        "criteria": {"census": {"passed": False, "problems": ["1 page late | hidden"], "problem_count": 1}},
        "readings": [_reading("notes settle")], "gaps": [{"at_seconds": 3.0, "why": "stopped"}],
        "samples": [{"found_after_seconds": 12.0}, {"found_after_seconds": None}],
        "pods": {"served": [{"pod": "p"}], "replaced_on_purpose": []},
        "meaning": {"after_first_hour": _meaning(5), "after_second_hour": None, "projected_finish_hours": None}}}

    summarize.large_import({"stages": {"large_import": run}})
    summarize.large_import({"stages": {"large_import": {}}})  # a run that ended before the first reading

    printed = capsys.readouterr().out
    assert "| cell | census | False | 1 page late \\| hidden |" in printed
    assert "1 of 2" in printed and "1 gaps" in printed and "unknown" in printed
