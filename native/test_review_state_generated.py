"""Look for calls where the engine's `review::state` saves or answers otherwise than `ReviewStateStore.apply`.

Each named test is one difference that a generated run of both sides once showed. The generator draws other files and calls from
fixed seeds and passes: both sides make the same bytes and the same reply, or the engine refuses by name.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_state_generated.py``.
"""

from __future__ import annotations

import collections
import contextlib
import datetime as dt
import json
import os
import random
import resource
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_review_state_parity as parity
from test_review_state_parity import (  # noqa: F401
    FEW,
    ITEM,
    LIMITS,
    OTHER,
    Case,
    binary,
    decide,
    record,
    rules,
    state,
    stored,
)
from test_review_state_writers import (
    OLD,
    POINTS,
    Engine,
    new_vault,
    python_code,
    python_process,
    python_saves,
    temporaries,
)

from evermatter import kbdir, review_state, state_paths

pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(180),
              pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

SEEDS, CHAINS, LINKS = range(4000), range(12), 20
TEXTS = ["", " ", "true", "1", "007", "1.50", "-0", "null", "Zoë", "Zoe\u0308", "\u0130stanbul", "\u03a3\u03b1\u03c2", "船が出た", "שלום עולם",
         "\U0001f6a2\u200d\u2693\ufe0f", "line\r\nline", "\x00\x1f\x7f\x85\xa0", "\u2028\u2029\ufeff", "a:b:c", "handled: a: b", "Handled\t: x",
         "FALSE-positive:", "\u212aandled: x", "\u3000handled\u3000: x\u3000", "\\u0041\\\"/", "{[,]}", "[[Quiet Harbor|the pier]]", "x" * 5000]
NUMBERS = [0, -0.0, 1, True, False, -7, 2**53 + 1, 2**63 - 1, 2**63, -(2**63) - 1, 2**64, 10**40, 0.1, 1e-7, 1e16, 1e15, 123456789012345680.0,
           5e-324, 1.7976931348623157e308, 1e22, 9.5e-5, 1 / 3]
ZONES = ["Z", "+00:00", "-00:00", "+05:30", "-11:00", "+14:00", "+23:59", "+05", "+05:30:15", ""]


def drawn_day(draw: random.Random) -> str:
    """A day of the calendar in a form that `date.fromisoformat` reads, or nearly so."""
    near = dt.date(2026, 7, 10) - dt.timedelta(days=draw.choice([draw.randrange(-60, 600), *range(88, 93), *range(398, 403)]))
    day = draw.choice([near, near, near, dt.date(2024, 2, 29), dt.date(2025, 12, 31), dt.date(2026, 1, 1), dt.date(1, 1, 1), dt.date(9999, 12, 31)])
    year, week, weekday = day.isocalendar()
    return draw.choice([day.isoformat()] * 8 + [day.isoformat().replace("-", ""), f"{year:04}-W{week:02}-{weekday}", f"{year:04}W{week:02}{weekday}",
                                              f"{year:04}-W{week:02}", f"{year:04}W{week:02}", f"{year:04}-W53-7", f"{year:04}-W{week:02}{weekday}",
                                              "2025-02-29", "2026-13-01", "2026-7-1", f"{day.isoformat()} ", f"+{day.isoformat()}", "２０２６-01-01"])


def drawn_stamp(draw: random.Random) -> Any:
    clock = draw.choice(["00:00:00", "23:59:59", "12:30:00", "12:30:00.5", "12:29:59.999999", "12:30:00.0000019", "12:30:00,25", "12:30", "12", "24:00:00",
                         "23:59:60", "123000", "12:30:00.", "1:00:00", "12:30:"])
    text = f"{drawn_day(draw)}{draw.choice('TTTTT t_-')}{clock}{'' if clock.endswith(':') else draw.choice(ZONES)}"
    return draw.choice([text] * 12 + [drawn_day(draw), None, "soon", 7, 20250101, True, [text], {"at": text}, "", "2020-01-01T"])


def drawn_value(draw: random.Random, depth: int = 0) -> Any:
    kind = draw.randrange(8 if depth < 4 else 6)
    if kind == 6:
        return [drawn_value(draw, depth + 1) for _ in range(draw.randrange(4))]
    if kind == 7:
        return {draw.choice(TEXTS[:-1]): drawn_value(draw, depth + 1) for _ in range(draw.randrange(4))}
    return draw.choice(TEXTS[:-1]) if kind < 3 else draw.choice(NUMBERS) if kind < 5 else draw.choice([None, True, False])


def drawn_case(seed: int) -> Case:
    """A file, often with odd values, and a call. The spellings of `test_an_old_row_is_dropped_however_its_stamp_is_spelled` stay out: they have that test."""
    draw = random.Random(seed)  # noqa: S311 -- invented cases, no secret
    pick, chance = draw.choice, lambda share: draw.random() < share
    ids = [f"{n:024x}" for n in range(4)] + [ITEM.upper(), f" {ITEM}\n", ITEM]
    signals = [f"{n:024x}" for n in range(90, 93)] + ["", "a:b", "Zoë", "Zoe\u0308", "\U0001f6a2"]

    def odd(usual: Any, share: float = 0.06) -> Any:
        return drawn_value(draw) if chance(share) else usual

    def why() -> str | None:
        return pick([None, f"{pick([*review_state.REASON_CODES, 'See', 'False-positive', ' HANDLED '])}: {pick(TEXTS)}", pick(TEXTS)])

    def held() -> Any:
        made = {"item_id": pick(ids), "fingerprint": pick(signals), "action": odd(pick(["dismiss", "snooze", "snooze", "competing"])),
                "until": odd(drawn_day(draw)), "why": odd(why()), "updated_at": drawn_stamp(draw)}
        made |= pick([{}, {"origin": odd("automatic"), "reason": odd("handled")}]) | ({pick(TEXTS): drawn_value(draw)} if chance(0.2) else {})
        return odd(made)

    version = pick([1, 2, 3, 4, 4, 4, 4, True, 1.0, 2.0, 4.0, 5, "4", None]) if chance(0.4) else 4
    scan = {"at": drawn_stamp(draw), "records": odd(draw.randrange(9)), "surfaced": odd(draw.randrange(9))}
    payload = state(version, records={f"{pick(ids)}:{pick(signals)}": held() for _ in range(draw.randrange(12))},
                    surfaced={f"{pick(ids)}:{pick(signals)}": odd({"first_surfaced_at": drawn_stamp(draw), "surface": "review"}) for _ in range(draw.randrange(12))},
                    stats=pick([{}, {"compaction_scan": scan}, {"compaction_scan": odd(scan, 0.3), "compaction": drawn_value(draw)}]))
    if chance(0.3):
        payload["vocabulary"]["recoveries"] = {str(n): odd({"state": pick(["current", "open", None])}) for n in range(3)}
    for name in sorted(set(payload) - {"version", "records"}):
        if chance(0.05):
            payload[name] = drawn_value(draw)
        elif chance(0.05):
            del payload[name]
    if chance(0.3):
        payload[pick(TEXTS)] = drawn_value(draw)
    action = pick(["dismiss", "dismiss", "snooze", "competing", "reopen", " Dismiss\n", "\x1fREOPEN\x85", "archive"])
    until = drawn_day(draw) if action == "snooze" else pick([None] * 12 + ["", "2026-09-01"])
    # The clock stays off the ends of the calendar, which have a test of their own.
    clock = pick([f"2026-07-1{draw.randrange(3)}", "2025-12-31", "2026-01-01", "2024-02-29", "9999-12-30"])
    clock += f"T{pick(['00:00:00', '23:59:59.999999', '12:30:00', '12:30:00.000001'])}{pick(ZONES[1:-1])}"
    decision = decide(action, review_id=pick(ids), fingerprint=pick(signals), until=until, why=why(), origin=pick(["manual", "automatic", "robot", ""]),
                      family=pick([None, "", "stale_review", pick(TEXTS)]), now=clock)
    style = pick([{}, {}, {"indent": None}, {"ensure_ascii": True}, {"indent": "\t", "sort_keys": False}, {"separators": (" ,\r\n", "\t: ")}])
    raw = None if chance(0.03) else stored(payload, **style)
    if raw and chance(0.04):  # a file that broke off, or with a byte that is not its own
        at = draw.randrange(len(raw))
        raw = raw[:at] + pick([b"", bytes([draw.randrange(256)]) + raw[at + 1:]])
    return Case(f"drawn_{seed}", raw, decision, draw.randrange(3))


class Tally(collections.Counter):
    def __str__(self) -> str:
        return ", ".join(f"{count} {name}" for name, count in self.most_common())


def python(store: review_state.ReviewStateStore, case: Case) -> tuple[bytes, str] | str:
    """`parity.python`, and the name of any other exception."""
    try:
        return parity.python(store, case)
    except Exception as error:  # noqa: BLE001 -- the engine has to refuse whatever Python raises on
        return type(error).__name__


def compared(cases: list[Case], program: str, folder: Path) -> tuple[Tally, list[str]]:
    """Both sides on each case: what happened how often, and each difference."""
    folder.mkdir()
    (folder / "vault").mkdir()
    state_paths.ensure_vault_state_dir(folder / "vault")
    store, theirs, limits = review_state.ReviewStateStore(folder / "vault"), {}, []
    for place, changed in enumerate(LIMITS):
        with pytest.MonkeyPatch.context() as patch:
            for constant, value in changed.items():
                patch.setattr(review_state, constant, value)
            limits.append(rules())
            theirs.update({case.name: python(store, case) for case in cases if case.limits == place})
    for case in cases:
        if case.stored is not None:
            (folder / f"{case.name}.state").write_bytes(case.stored)
    (folder / "cases.json").write_text(json.dumps([limits, [{"name": case.name, "rules": case.limits, "decision": case.decision} for case in cases]]), encoding="utf-8")
    subprocess.run([program, "--exact", parity.DRIVER, "--ignored", "--nocapture"], check=True, stdout=subprocess.DEVNULL,  # noqa: S603
                   env={**os.environ, "EVERMATTER_REVIEW_CASES": str(folder)})
    tally, found = Tally(calls=len(cases)), []
    for case in cases:
        reply = json.loads((folder / f"{case.name}.reply").read_text(encoding="utf-8"))
        if "refused" in reply:
            tally[f"refused {reply['refused']}" + (" with Python" if isinstance(theirs[case.name], str) else " alone")] += 1
        elif text := parity.difference(case, theirs[case.name], folder):
            found.append(text)
        else:
            tally["equal"] += 1
            tally["equal after retention"] += b'"compaction_scan": {' in theirs[case.name][0]
    return tally, found


@pytest.mark.parametrize("layout", kbdir.Layout, ids=lambda layout: layout.name.lower())
def test_drawn_files_and_calls_give_python_s_bytes(binary, tmp_path, layout):  # noqa: F811
    """Passes. Catches a wrong byte in the file or the reply of a drawn call, and a run that compared nothing."""
    with kbdir_bound(layout):
        tally, found = compared([drawn_case(seed) for seed in (SEEDS[::2] if layout is list(kbdir.Layout)[0] else SEEDS[1::2])], binary, tmp_path / "drawn")
    print(tally)
    assert not found, f"{len(found)} differ:\n" + "\n".join(found[:20])
    assert tally["equal"] >= 300 and tally["equal after retention"] >= 100


@contextlib.contextmanager
def kbdir_bound(layout: kbdir.Layout) -> Iterator[None]:
    before = kbdir.bound()
    kbdir.bind(kbdir.Managed(layout))
    try:
        yield
    finally:
        kbdir.bind(before)


def outcome(store: review_state.ReviewStateStore, decision: dict[str, Any]) -> str:
    """Python's reply as text, or the name of what it raises."""
    try:
        return json.dumps(python_saves(store, decision), ensure_ascii=False)
    except Exception as error:  # noqa: BLE001 -- only the same outcome on both files counts
        return type(error).__name__


def chained(seed: int, program: str, folder: Path) -> Tally:
    """Save drawn calls one after another in one file, by the engine and Python in turn, and by Python alone in a twin.

    The engine is killed at a drawn point now and then. The two files have to be equal after each call."""
    draw, folder = random.Random(seed), folder / str(seed)  # noqa: S311 -- invented cases, no secret
    folder.mkdir()
    ours, twin, tally = new_vault(folder / "ours", None), new_vault(folder / "twin", None), Tally()
    start = next(case for n in range(1000) if (case := drawn_case(seed * 1000 + n)).stored and b'"compaction_scan"' in case.stored
                 and "Error" not in outcome_of_load(ours, case.stored))
    twin.path.write_bytes(start.stored)
    for link in range(LINKS):
        decision = drawn_case(seed * 1000 + 500 + link).decision
        who = draw.choice(["python", "engine", "engine", "engine", "killed"])
        point = draw.choice(list(POINTS))
        if who == "python":
            assert outcome(ours, decision) == outcome(twin, decision)
        else:
            answers = Engine(program, ours, decision, at=("die", point) if who == "killed" else None).ended()
            if not answers:
                who = "killed before" if not POINTS[point] else "killed after"
                if POINTS[point]:
                    outcome(twin, decision)
            elif "refused" in answers[0]:  # Python does the work, on both
                who = f"refused {answers[0]['refused']}"
                assert outcome(ours, decision) == outcome(twin, decision)
            else:
                assert answers[0].get("reply") == outcome(twin, decision), f"chain {seed}, call {link}"
        assert ours.path.read_bytes() == twin.path.read_bytes(), f"chain {seed}, call {link}, {who}"
        tally[who] += 1
    return tally


def outcome_of_load(store: review_state.ReviewStateStore, content: bytes) -> str:
    store.path.write_bytes(content)
    try:
        return str(store.load()["version"])
    except Exception as error:  # noqa: BLE001 -- another file is drawn then
        return f"Error {type(error).__name__}"


def test_drawn_chains_of_saves_leave_python_s_file(binary, tmp_path):  # noqa: F811
    """Passes. Catches a save under the locks that is lost, half done or doubled, also when the engine dies in it."""
    tally = sum((chained(seed, binary, tmp_path) for seed in CHAINS), Tally())
    print(Tally(tally))
    assert tally["engine"] >= 40 and tally["python"] >= 10 and tally["killed before"] and tally["killed after"]


# --- the differences: each of these fails today -------------------------------------------------


@pytest.mark.parametrize("content", [None, OLD], ids=["first_file", "replacement"])
def test_a_file_size_limit_is_refused_and_does_not_end_the_engine(binary, tmp_path, content):  # noqa: F811
    """A person whose service runs with a limit on file size (`ulimit -f`) loses the whole engine on the next decision.

    Python ignores SIGXFSZ, so its write fails, it removes its temporary file and it names an error. The engine keeps the
    signal's default, so the write kills the process with no answer, and an empty temporary file stays beside the state
    after each try. The old decisions stay whole."""
    theirs = new_vault(tmp_path / "theirs", content)
    theirs.load()  # both lock files are there before the limit
    with theirs.locked():
        python = python_process(theirs, [decide()], ["0"], tmp_path / "order", alone=True)
        resource.prlimit(python.pid, resource.RLIMIT_FSIZE, (0, 0))
    # The code is 1, or 120 where its words go to a file: under this limit it cannot write those either.
    assert python.wait(30) in (1, 120), "Python refuses"
    assert (theirs.path.read_bytes() if theirs.path.exists() else None) == content
    assert not temporaries(theirs)

    store = new_vault(tmp_path / "ours", content)
    engine = Engine(binary, store, decide(), at=("stop", "read")).stopped()
    resource.prlimit(engine.process.pid, resource.RLIMIT_FSIZE, (0, 0))
    engine.go_on()
    answers = engine.ended()
    assert (store.path.read_bytes() if store.path.exists() else None) == content
    assert engine.process.returncode != -signal.SIGXFSZ, f"the engine died, with {len(temporaries(store))} temporary file left"
    assert answers == [{"name": "0", "refused": "publication"}]
    assert not temporaries(store)


@pytest.mark.parametrize("stamp", ["2020-01-01T12:30:Z", "2020-01-01\u00e912:00:00", "2025-01-01T00:00:00+05:30:00.5", 20200101.12],
                         ids=["colon_before_the_zone", "separator_beyond_ascii", "offset_with_a_fraction", "a_number"])
def test_an_old_row_is_dropped_however_its_stamp_is_spelled(binary, tmp_path, stamp):  # noqa: F811
    """A person sees an old "first shown" entry in the file that Python's cleaning would have dropped, and the report of the
    cleaning counts one entry less.

    `datetime.fromisoformat` reads each of these. The engine takes them for no date, keeps the row and reports success,
    where its rule is to refuse a spelling that Python may read (`stamp_spelling`). Python itself writes none of them, so
    only a file from another tool or an edit by hand has one."""
    rows = {f"{OTHER}:{n}": record() for n in range(4)}
    case = Case("old_row", stored(state(records=rows, surfaced=parity.shown(stamp))), decide(), FEW)
    tally, found = compared([case], binary, tmp_path / "one")
    assert not found, found[0]
    assert tally["equal"] or tally["refused stamp_spelling alone"]


@pytest.mark.parametrize("now", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+05:00"], ids=["last_day", "first_day"])
def test_a_clock_past_the_calendar_is_refused(binary, tmp_path, now):  # noqa: F811
    """A person whose machine has such a clock gets a crash in place of an answer. No decision is lost.

    In UTC the moment lies outside the years 1 to 9999. Python raises OverflowError; the engine panics in `stamp`, though
    it has a refusal for a wrong clock (`clock`)."""
    store = new_vault(tmp_path / "vault")
    with pytest.raises(OverflowError):
        python_code(store, decide(now=now))
    engine = Engine(binary, store, decide(now=now))
    answers = engine.ended()
    assert store.path.read_bytes() == OLD
    assert answers == [{"name": "0", "refused": "clock"}], f"exit code {engine.process.returncode}"


def test_a_clock_in_the_first_year_is_not_answered_where_python_raises(binary, tmp_path):  # noqa: F811
    """A person whose machine has such a clock gets a decision saved that Python would have refused to save.

    When retention is due, Python takes 400 days off the clock and raises OverflowError before it writes. The engine
    counts on below the first day and saves."""
    case = Case("first_year", stored(state(records={f"{OTHER}:{n}": record() for n in range(4)})), decide(now="0001-02-01T00:00:00+00:00"), FEW)
    tally, found = compared([case], binary, tmp_path / "one")
    assert not found, found[0]
    assert sum(count for name, count in tally.items() if name.startswith("refused")) == 1
