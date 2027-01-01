"""The engine's `review::advisory` and `review::family` decide as the leaf of `decide_review_item` does.

Both sides get the same invented state, call and clock, each in a vault of its own. Python answers through
`commands.op_triage_memory`, the engine through its test binary. A saved decision has to leave the same bytes and give
the same reply, and a refused one has to leave the file alone and carry the name that the case or Python's error calls for.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_advisory_family.py``. It
builds the engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names. As a script,
this file is the Python writer of its own race.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import random
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from test_review_state_parity import LIMITS, NOW, binary, record, rules, state, stored  # noqa: F401
from test_review_state_writers import held_by_a_thread, new_vault, place

from evermatter import (
    commands,
    context_refs,
    corpus_aware,
    deferred_index,
    memory_settings,
    public_tools,
    review_state,
    vocabulary_review_index,
)
from evermatter.cli_ops import OpError
from evermatter.vocabulary_notifications import PROJECTION_FAMILIES

pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(120), pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

DRIVER = "review::advisory::tests::decide_the_calls"
CALLS, WRITES = "EVERMATTER_REVIEW_DECISIONS", "EVERMATTER_REVIEW_WRITES"
SEQUENCES, EACH_WRITER = 320, 50
OWN, FEW, SHORT = range(3)

ITEM, NEXT = "a1" * 12, "a1" * 11 + "a2"
FIRST, SECOND, THIRD = "1" * 24, "2" * 24, "3" * 24
ADVISORY, FAMILY = corpus_aware._WRITE_ADVISORY_REF_PREFIX, review_state.FAMILY_PREFIX
SHIPPED, PLAIN, PROJECTED = review_state.EPISODE_BACKLOG, "overlap", "entity_recurrence"

OWNER = {"kind": "owner", "is_owner": True, "hash": "owner", "unrestricted": True,
         "ceiling": {"denied_scope_ids": [], "read_view_scope": None, "restricts": False}}

#: Python's codes that each refusal of the engine may stand for. The other names come only with a case that states them.
CODES: dict[str, set[str]] = {
    "no_stamp": {"ITEM_NOT_FOUND"}, "action": {"INVALID_REVIEW_ACTION"}, "why_missing": {"INVALID_REVIEW_ACTION"},
    "snooze_date": {"INVALID_SNOOZE_DATE"}, "family": {"INVALID_REVIEW_FAMILY"}, "reason": {"INVALID_REVIEW_REASON"},
    "fingerprint": {"INVALID_REVIEW_FINGERPRINT"},
}


@dataclass(frozen=True)
class Asked:
    kind: str
    call: dict[str, Any]
    now: str = NOW
    who: Any = None
    #: The engine's refusal, and the code that Python raises, or none where Python answers.
    refused: tuple[str, str | None] | None = None


def advisory(action: str = "dismiss", item: str = ADVISORY + ITEM, *, until: str | None = None, why: str | None = "handled: read", **more: Any) -> Asked:
    return Asked("advisory", {"item_id": item, "action": action, "until": until, "why": why}, **more)


def family(action: str = "quiet", name: str = PLAIN, *, ref: str | None = None, until: str | None = None, why: str | None = "too_frequent: daily", **more: Any) -> Asked:
    return Asked("family", {"ref": FAMILY + name if ref is None else ref, "action": action, "until": until, "why": why}, **more)


def shown(*rows: tuple[str, str, Any], **more: Any) -> dict[str, Any]:
    """Stamps: an item, a fingerprint and a time."""
    return {f"{item}:{signal}": {"first_surfaced_at": at, "surface": "write", "origin": "automatic", "family": "overlap", **more} for item, signal, at in rows}


def spelled(asked: Asked) -> dict[str, Any]:
    """The call as the engine gets it: a decision on an item in the words of the public tool."""
    call = {name: value for name, value in asked.call.items() if value is not None}
    if asked.kind == "family":
        return call
    # The tool takes no decision that is spelled otherwise than its own, but the leaf does.
    wire = public_tools._spell_decision(asked.call) or {"review_item": call.pop("item_id"), "decision": call.pop("action"), **call}
    return wire if asked.call["action"] == "reopen" else {**wire, "detail": "full"}


def names() -> dict[str, Any]:
    """`advisory::Names` and `family::Names`, as Python has to give them."""
    return {
        "advisory": {"schemes": context_refs.SCHEMES, "namespace": context_refs.WRITE_ADVISORY_REVIEW, "prefix": ADVISORY,
                     "actions": ["dismiss", "snooze", "reopen"], "dismiss": "dismiss"},
        "family": {"schemes": context_refs.SCHEMES, "namespace": review_state.FAMILY_NAMESPACE, "prefix": FAMILY,
                   "registered": sorted(review_state.registered_families()), "shipped": sorted(review_state.DEFAULT_DISPOSITIONS),
                   "dispositions": review_state.DISPOSITIONS, "normal": "normal"},
    }


@contextlib.contextmanager
def limits(which: int) -> Iterator[None]:
    with contextlib.ExitStack() as stack:
        for constant, value in LIMITS[which].items():
            stack.enter_context(mock.patch.object(review_state, constant, value))
        yield


@contextlib.contextmanager
def clock(now: str) -> Iterator[None]:
    """Python's `review_state` reads this clock."""
    moment = dt.datetime.fromisoformat(now)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> dt.datetime:
            return moment.astimezone(tz)

    module = SimpleNamespace(datetime=Clock, date=dt.date, timedelta=dt.timedelta, time=dt.time, UTC=dt.UTC)
    with mock.patch.object(review_state, "dt", module):
        yield


class Engine:
    """The engine's test binary with some calls."""

    def __init__(self, program: str, folder: Path, calls: list[tuple[str, review_state.ReviewStateStore, Asked]], *,
                 patient: bool = False, which: list[int] | None = None, wait: float | None = None) -> None:
        given = []
        for each in range(len(LIMITS)):
            with limits(each):
                given.append(rules())
        folder.mkdir(exist_ok=True)
        path = folder / f"calls-{time.monotonic_ns()}.json"
        self.answers = path.with_suffix(".answers")
        path.write_text(json.dumps({"answers": str(self.answers), "rules": given, **names(), "calls": [
            {"name": name, "who": OWNER if asked.who is None else asked.who, "place": place(store, wait), "rules": which[n] if which else OWN,
             "now": asked.now, "kind": asked.kind, "call": spelled(asked), "is_patient": patient}
            for n, (name, store, asked) in enumerate(calls)]}), encoding="utf-8")
        self.process = subprocess.Popen([program, "--exact", DRIVER, "--ignored"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,  # noqa: S603
                                        env={**os.environ, CALLS: str(path)})

    def begun(self) -> Engine:
        until = time.monotonic() + 20
        while not (self.answers.exists() and self.answers.read_bytes()):
            assert time.monotonic() < until and self.process.poll() is None
            time.sleep(0.01)
        return self

    def ended(self) -> list[dict[str, Any]]:
        said, _ = self.process.communicate(timeout=100)
        assert self.process.returncode == 0, said.decode()
        return [json.loads(line) for line in self.answers.read_text(encoding="utf-8").split("\n")[1:-1]]


def engine(program: str, store: review_state.ReviewStateStore, *asked: Asked, **more: Any) -> list[dict[str, Any]]:
    return Engine(program, store.vault_root.parent / "asked", [(str(n), store, each) for n, each in enumerate(asked)], **more).ended()


def python(store: review_state.ReviewStateStore, asked: Asked) -> tuple[str | None, str | None]:
    """The reply as text, or the code of Python's refusal."""
    try:
        with clock(asked.now):
            return json.dumps(commands.op_triage_memory(store.vault_root, **asked.call), ensure_ascii=False), None
    except OpError as error:
        return None, error.code
    except ValueError as error:
        return None, str(error).partition(":")[0]


def content(store: review_state.ReviewStateStore) -> bytes | None:
    return store.path.read_bytes() if store.path.exists() else None


def difference(asked: Asked, answer: dict[str, Any], before: bytes | None, theirs: tuple[str | None, str | None], after: bytes | None) -> str | None:
    """What the engine did otherwise than it has to, or none."""
    reply, code = theirs
    if (refused := answer.get("refused")) is not None:
        if answer["file"] != (None if before is None else before.decode(errors="replace")):
            return f"refused as {refused}, and the file changed"
        # Python looks at the stamp first, so a wrong call on an advisory without a good one has its error.
        may_be = CODES.get(refused, set()) | ({"ITEM_NOT_FOUND", "INVALID_REVIEW_FINGERPRINT"} if refused in CODES and asked.kind == "advisory" else set())
        is_right = (refused, code) == asked.refused if asked.refused else code in may_be
        return None if is_right else f"refused as {refused}, Python {code or 'answers'}, wanted {asked.refused}"
    if asked.refused or code:
        return f"saved, Python {code}, wanted {asked.refused}"
    if answer.get("reply") != reply:
        return f"reply {answer.get('reply')}, Python {reply}"
    return None if answer["file"] == (after or b"").decode() else f"file {answer['file']}\nPython {(after or b'').decode()}"


def compare(program: str, folder: Path, runs: dict[str, tuple[bytes | None, list[Asked], int]]) -> Counter[str]:
    """Do each run on both sides. After a refusal both go on from the state before it."""
    ours = {name: new_vault(folder / f"{name}-ours", content) for name, (content, _, _) in runs.items()}
    calls = [(name, ours[name], asked) for name, (_, all_asked, _) in runs.items() for asked in all_asked]
    answers = Engine(program, folder / "asked", calls, which=[runs[name][2] for name, _, _ in calls]).ended()
    assert [answer["name"] for answer in answers] == [name for name, _, _ in calls]
    said, found, left = Counter(), [], iter(answers)
    for name, (raw, all_asked, which) in runs.items():
        theirs = new_vault(folder / f"{name}-theirs", raw)
        for place_of, asked in enumerate(all_asked):
            answer, before = next(left), content(theirs)
            with limits(which):
                given = python(theirs, asked)
            if text := difference(asked, answer, before, given, content(theirs)):
                found.append(f"{name}, call {place_of}, {asked}: {text}")
            said[answer.get("refused", f"saved {asked.kind}")] += 1
            if "refused" in answer and before is not None:
                theirs.path.write_bytes(before)
            elif "refused" in answer:
                theirs.path.unlink(missing_ok=True)
    print(f"{sum(said.values())} calls: {dict(sorted(said.items()))}")
    assert not found, f"{len(found)} differ:\n" + "\n".join(found[:8])
    return said


# --- one case for each rule and each trap -------------------------------------------------------


def named() -> dict[str, tuple[bytes | None, list[Asked], int]]:
    early, late = "2026-07-01T10:00:00Z", "2026-07-02T10:00:00Z"
    once = stored(state(surfaced=shown((ITEM, FIRST, early))))
    twice = shown((ITEM, SECOND, early), (ITEM, FIRST, late))
    many = {f"{NEXT}:{n}": record() for n in range(4)}
    old = {f"{NEXT}:{FIRST}": record("snooze", until="2020-01-01")}
    offered = {PLAIN: {"family": PLAIN, "disposition": "normal", "reason": "unspecified", "why": None, "origin": "automatic", "updated_at": early,
                       "quiet_offered_at": early, "_quiet_offer_carrier": {"result_ref": "z", "fingerprint": FIRST, "review_ref": "a"}}}
    not_found, invalid = ("no_stamp", "ITEM_NOT_FOUND"), "INVALID_REVIEW_ACTION"
    whys = ("handled: the ferry left \U0001f6a2", "intentional: 船が出た", "  deferred: été \u00a0", "see the log", "False-Positive : \"quoted\"\\ \u2028\x00")

    def ledger(rows: dict[str, Any]) -> bytes:
        return stored(state(surfaced=rows))

    advisories = {
        **{f"{action}": (once, [advisory(action, until="2026-09-01" if action == "snooze" else None)] * 2, OWN) for action in ("dismiss", "snooze", "reopen")},
        "in_turn": (once, [advisory(), advisory("snooze", until="2026-09-01"), advisory("reopen"), advisory("reopen", why=None), advisory(why="deferred: later")], OWN),
        "reopen_clears_every_signal": (stored(state(surfaced=twice, records={
            f"{ITEM}:{FIRST}": record(), f"{ITEM}:{THIRD}": record("snooze", until="2027-01-01"), f"{ITEM}0:x": record(), f"{NEXT}:{FIRST}": record()})), [advisory("reopen")], OWN),
        "newest_stamp": (ledger(twice), [advisory()], OWN),
        "newest_in_another_zone": (ledger(shown((ITEM, FIRST, "2026-07-01T23:00:00-04:00"), (ITEM, SECOND, "2026-07-02T02:59:00Z"), (ITEM, THIRD, "2026-07-02T08:00:00+05:30"))), [advisory()], OWN),
        "newest_by_a_microsecond": (ledger(shown((ITEM, FIRST, "2026-07-01T10:00:00.000002Z"), (ITEM, SECOND, "2026-07-01T10:00:00.000001Z"), (ITEM, THIRD, early))), [advisory()], OWN),
        "one_time_twice": (ledger(shown((ITEM, SECOND, "2026-07-01T12:00:00+02:00"), (ITEM, FIRST, early))), [advisory()], OWN),
        "naive_and_day_stamps": (ledger(shown((ITEM, FIRST, "2026-07-01"), (ITEM, SECOND, "2026-07-01T00:00:01"))), [advisory()], OWN),
        "stamps_that_are_none": (ledger({**shown((ITEM, FIRST, early), (ITEM, SECOND, "soon"), (ITEM, THIRD, None)), f"{ITEM}:{'4' * 24}": [late], f"{ITEM}:{'5' * 24}": {}}), [advisory()], OWN),
        "a_like_reference": (ledger(shown((NEXT, SECOND, late), (ITEM + "0", THIRD, late), (ITEM, FIRST, early))), [advisory()], OWN),
        "only_a_like_reference": (ledger(shown((NEXT, SECOND, late), (ITEM + "0", THIRD, late), (ITEM[:-1], THIRD, late))), [advisory(refused=not_found), advisory("reopen", refused=not_found)], OWN),
        "no_file": (None, [advisory(refused=not_found), family(), family("normal")], OWN),
        "no_family_on_the_stamp": (ledger(shown((ITEM, FIRST, early), family=None)), [advisory()], OWN),
        "an_empty_family_on_the_stamp": (ledger(shown((ITEM, FIRST, early), family="")), [advisory()], OWN),
        "references": (once, [advisory(item=item) for item in (
            f" {ADVISORY}{ITEM}\n", f"exomem://review/write-advisory/{ITEM}", f"EVERMATTER://Review/Write-ADVISORY/{ITEM.upper()}")], OWN),
        "whys": (once, [advisory(why=why) for why in whys] + [advisory("snooze", until="2026-08-01", why=None)], OWN),
        "why_missing": (once, [advisory(why=why, refused=("why_missing", invalid)) for why in (None, "", " \t\u00a0")], OWN),
        # The day is the person's, and nobody judges it: a day in the past is an item that is open again at once.
        "until": (once, [advisory("snooze", until=until) for until in ("2020-01-01", "2026-07-10", "2026-07-09", "9999-12-31", "20260901", "2026-W40-3")], OWN),
        "until_refused": (once, [*(advisory("snooze", until=until, refused=("snooze_date", "INVALID_SNOOZE_DATE")) for until in (
            None, "", "tomorrow", "2026-02-30", "2026-09-01T00:00:00Z")), advisory(until="2026-09-01", refused=("action", invalid)),
            advisory("reopen", until="2026-09-01", refused=("action", invalid)), advisory(until="")], OWN),
        "clocks": (once, [advisory("snooze", until="2026-10-25", now=now) for now in (
            "2026-10-25T02:30:00+02:00", "2026-10-25T02:30:00+01:00", "2026-07-11T01:30:00+05:30", "2026-07-09T20:00:00.000120-11:00")], OWN),
        "actions": (once, [advisory(" DisMiss\n"), *(advisory(action, refused=("action", invalid)) for action in ("competing", "accept", ""))], OWN),
        "a_signal_that_is_none": (ledger(shown((ITEM, "seen", early))), [advisory(refused=("fingerprint", "INVALID_REVIEW_FINGERPRINT")), advisory("reopen")], OWN),
        "an_old_stamp_that_retention_drops": (stored(state(records=many, surfaced=shown((ITEM, FIRST, "2024-01-01T00:00:00Z")))), [
            advisory("snooze", until="2026-09-01"), advisory(refused=not_found)], FEW),
        "an_old_stamp_that_a_dismissal_keeps": (stored(state(records=many, surfaced=shown((ITEM, FIRST, "2024-01-01T00:00:00Z")))), [advisory(), advisory()], FEW),
        "a_compact_stamp": (ledger(shown((ITEM, FIRST, "20260701T100000Z"))), [advisory(refused=("stamp_spelling", None))], OWN),
    }
    families = {
        **{f"family_{action}": (once, [family(action)] * 2, OWN) for action in ("quiet", "off", "normal")},
        "family_off_and_on": (stored(state()), [family("off"), family("normal", why=None), family(why="intentional: again"), family("normal", why="handled: loud again")], OWN),
        "family_shipped": (stored(state()), [family("normal", SHIPPED), family("normal", SHIPPED), family("off", SHIPPED), family("quiet", SHIPPED), family("normal", SHIPPED)], OWN),
        "family_references": (stored(state()), [family(ref=ref) for ref in (
            f"\u00a0{FAMILY}{PLAIN} ", f"exomem://review/family/ {PLAIN}", f"Evermatter://REVIEW/Family/{PLAIN}")], OWN),
        "family_unknown": (once, [family(name=name, refused=("family", "INVALID_REVIEW_FAMILY")) for name in (
            PLAIN.upper(), PLAIN.capitalize(), "", "harbor lights", f"{PLAIN}/", PLAIN[:-1])], OWN),
        "family_actions": (once, [family(" QUIET\n"), *(family(action, refused=("action", invalid)) for action in ("dismiss", "snooze", "reopen", "")),
                                  family(until="2026-09-01", refused=("action", invalid)), family("normal", until="2026-09-01", refused=("action", invalid)), family(until="")], OWN),
        "family_reasons": (once, [*(family(why=why) for why in (*whys[:3], whys[4], "TOO-FREQUENT:")), *(family("off", why=why, refused=("reason", "INVALID_REVIEW_REASON")) for why in (
            None, "", "  ", "no code", "unspecified: x", "soon: x")), family("normal", why="no code")], OWN),
        "family_offered": (stored(state(dispositions=offered)), [family(), family("off"), family("normal"), family()], OWN),
        "family_offered_without_a_carrier": (stored(state(dispositions={PLAIN: {**offered[PLAIN], "_quiet_offer_carrier": "text"}})), [family()], OWN),
        "family_offer_that_is_empty": (stored(state(dispositions={PLAIN: {**offered[PLAIN], "quiet_offered_at": ""}})), [family()], OWN),
        "family_offer_that_is_no_text": (stored(state(dispositions={PLAIN: {**offered[PLAIN], "quiet_offered_at": {"b": 1, "a": 2}}})), [family(refused=("offer", None)), family("normal")], OWN),
        "family_row_that_is_none": (stored(state(dispositions={PLAIN: None, SHIPPED: ["odd"]})), [family("normal"), family("normal", SHIPPED), family()], OWN),
        "family_clocks": (stored(state()), [family(action, now=now) for action in ("quiet", "normal") for now in ("2026-10-25T02:30:00+02:00", "2026-07-11T01:30:00.500000+05:30")], OWN),
        "family_with_retention": (stored(state(records={**many, **old})), [family(), family("normal")], FEW),
        "family_with_retention_by_size": (stored(state(records={**many, **old})), [family("normal")], SHORT),
    }
    # A state of an older release, which this very decision brings up to date.
    before = {f"{NEXT}:{FIRST}": {"action": "dismiss", "why": "Handled: long ago"}, f"{NEXT}:{SECOND}": {"why": None}}
    for version in (1, 2, 3):
        older = {"version": version, "records": before, "surfaced": twice, **({"dispositions": offered} if version > 1 else {})}
        advisories[f"version_{version}"] = (stored(older), [advisory(), advisory("reopen")], OWN)
        families[f"family_version_{version}"] = (stored(older), [family(), family("normal")], OWN)
    # A state that no side takes, and one that only Python takes.
    for name, raw, refused in (("damaged", b"{", ("state_unreadable", "REVIEW_STATE_INVALID")), ("newer", stored(state(5)), ("state_invalid", "REVIEW_STATE_INVALID")),
                               ("not_a_number", b'{"version": 4, "later": NaN, ' + once.lstrip(b"{ \n"), ("state_unreadable", None))):
        advisories[name] = (raw, [advisory(refused=refused), family(refused=refused)], OWN)
    return {**advisories, **families}


def test_each_rule_and_each_trap(binary, tmp_path):  # noqa: F811
    """Catches a decision on another signal than Python's, a wrong byte, and a call that only one side takes."""
    said = compare(binary, tmp_path, named())
    assert said["saved advisory"] >= 40 and said["saved family"] >= 40
    assert {"no_stamp", "why_missing", "fingerprint", "family", "reason", "offer", "action", "snooze_date"} <= set(said)


def test_a_reference_to_something_else_is_left_to_python(binary, tmp_path):  # noqa: F811
    """Python takes such a reference elsewhere, or refuses it by its own names."""
    store = new_vault(tmp_path / "vault", stored(state(surfaced=shown((ITEM, FIRST, NOW)))))
    items = (review_state.REVIEW_PREFIX + ITEM, ITEM, FAMILY + PLAIN, ADVISORY + ITEM[:-1], ADVISORY + ITEM + "0", f"{ADVISORY} {ITEM}", ADVISORY + "g" * 24, "", f"other://review/write-advisory/{ITEM}")
    refs = (PLAIN, review_state.REVIEW_PREFIX + PLAIN, ADVISORY + ITEM, "")
    before = content(store)
    said = engine(binary, store, *(advisory(item=item) for item in items), *(family(ref=ref) for ref in refs))
    assert [answer.get("refused") for answer in said] == ["other_reference"] * (len(items) + len(refs))
    assert content(store) == before


# --- drawn from a fixed seed ---------------------------------------------------------------------


def drawn(seed: int) -> tuple[bytes, list[Asked], int]:
    """A state of any release and up to five calls on it."""
    draw = random.Random(seed)  # noqa: S311 -- invented cases, no secret
    pick = draw.choice
    ids, signals = [ITEM, NEXT, ITEM[::-1]], [FIRST, SECOND, THIRD]
    known = [PLAIN, SHIPPED, PROJECTED, "near-duplicate", "stale_review"]

    def day(back: int = -60, to: int = 500) -> str:
        return (dt.date(2026, 7, 10) - dt.timedelta(days=draw.randrange(back, to))).isoformat()

    def stamp() -> str:
        near = pick([f"2026-07-0{draw.randrange(1, 4)}", day()])
        return f"{near}T{draw.randrange(9, 12):02}:{pick(['00', '30'])}:00{pick(['', '', '.5', '.000009'])}{pick(['Z', 'Z', '+00:00', '+01:00', '-11:00', ''])}"

    def why() -> str:
        return f"{pick([*review_state.REASON_CODES, 'See', 'False-positive', ' HANDLED '])}: {pick(['the tide log', 'été', '船が出た', chr(0x1F6A2), 'a: b', ''])}"

    def held() -> Any:
        return pick([{"item_id": ITEM, "action": pick(["dismiss", "snooze", "competing"]), "until": pick([None, day()]), "why": pick([None, why()]), "updated_at": stamp()}] * 9 + [None])

    version = pick([1, 2, 3, 4, 4, 4])
    dispositions = {name: pick([None, {"disposition": pick(["quiet", "off", "normal"]), **pick([{}, {"quiet_offered_at": stamp(), **pick([{}, {
        "_quiet_offer_carrier": {"review_ref": "b", "fingerprint": FIRST}}])}])}]) for name in draw.sample(known, draw.randrange(4))}
    payload = state(version, records={f"{pick(ids)}:{pick(signals)}": held() for _ in range(draw.randrange(7))}, dispositions=dispositions,
                    surfaced={f"{pick([*ids, ITEM, ITEM + '0'])}:{pick([*signals, *signals, 'seen'])}": pick([{"first_surfaced_at": pick([stamp()] * 6 + [None, "soon"]), **pick(
                        [{}, {"family": pick(known)}])}] * 9 + [[]]) for _ in range(draw.randrange(2, 14))})
    for name in draw.sample(sorted(set(payload) - {"version", "records"}), draw.randrange(3) if version < 4 else 0):
        del payload[name]
    asked = []
    for _ in range(draw.randrange(1, 6)):
        now = f"2026-07-1{draw.randrange(3)}T{draw.randrange(24):02}:15:00{pick(['', '.250000'])}{pick(['+00:00', '+13:45', '-08:00'])}"
        if draw.random() < 0.6:
            action = pick([*["dismiss", "snooze"] * 4, "reopen", "reopen", "competing"])
            until = pick([*[day()] * 8, None, "one day"]) if action == "snooze" else pick([None] * 19 + ["2026-09-01"])
            asked.append(advisory(action, ADVISORY + pick([ITEM, ITEM, ITEM, *ids]), until=until, why=pick([*[why()] * 8, None, " no code "]), now=now))
        else:
            asked.append(family(pick([*["quiet", "off", "normal"] * 3, "dismiss"]), pick([*known, *known, "Overlap"]), why=pick([why(), why(), why(), None]), now=now))
    return stored(payload, **pick([{}, {"indent": None}, {"ensure_ascii": True, "sort_keys": False}])), asked, draw.randrange(3)


def test_drawn_states_and_calls(binary, tmp_path):  # noqa: F811
    said = compare(binary, tmp_path, {f"drawn{seed}": drawn(seed) for seed in range(SEQUENCES)})
    saved = said["saved advisory"] + said["saved family"]
    assert said["saved advisory"] >= 200 and said["saved family"] >= 150 and saved < sum(said.values())
    # The comparison sees one wrong byte.
    asked, answer = family(), {"reply": "{}", "file": "abd"}
    assert difference(asked, answer, None, ("{}", None), b"abc") and not difference(asked, answer, None, ("{}", None), b"abd")


# --- who may, and who else writes ----------------------------------------------------------------


def test_only_the_unrestricted_owner_is_served_and_nothing_is_read_for_another(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault", b"no state at all")
    store.path.unlink()
    store.path.mkdir()  # whoever reads this gets another refusal
    ceiling = OWNER["ceiling"]
    others = [({**OWNER, "is_owner": False}, "not_owner"), ({**OWNER, "unrestricted": False}, "connector_boundary"),
              ({key: value for key, value in OWNER.items() if key != "ceiling"}, "connector_boundary"),
              *(({**OWNER, "ceiling": {**ceiling, **more}}, "connector_boundary") for more in ({"restricts": True}, {"denied_scope_ids": ["one scope"]}, {"read_view_scope": "one view"}))]
    began = time.monotonic()
    with held_by_a_thread(store.locked):
        said = engine(binary, store, *(replace(asked, who=who) for who, _ in others for asked in (advisory(), family(), advisory("odd", item=""), family("odd", ref=""))))
    assert [answer["refused"] for answer in said] == [name for _, name in others for _ in range(4)]
    assert time.monotonic() - began < 4
    assert [answer["refused"] for answer in engine(binary, store, advisory(), family())] == ["state_unsafe"] * 2


def test_a_call_that_is_wrong_waits_for_no_lock_and_a_right_one_does(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault", stored(state(surfaced=shown((ITEM, FIRST, NOW)))))
    with held_by_a_thread(store.locked):
        said = engine(binary, store, advisory("odd"), advisory("snooze"), advisory(now="2026-07-10T12:00:00"), family("odd"), family(why=None), family(now="noon"),
                      advisory(), family(), wait=0.2)
    assert [answer["refused"] for answer in said] == ["action", "snooze_date", "clock", "action", "reason", "clock", "state_busy", "state_busy"]


def while_it_waits(program: str, folder: Path, raw: bytes | None, change: Callable[[Path], object]) -> list[tuple[str | None, bytes | None]]:
    """The reply and the file of Python, then of the engine, when `change` replaces the state while a dismissal waits for its lock."""
    ended = []
    for side in ("python", "engine"):
        store, asked, said = new_vault(folder / side, raw), advisory(), []
        with store.locked():
            if side == "engine":
                waiting = Engine(program, folder / "asked", [("0", store, asked)]).begun()
            else:
                thread = threading.Thread(target=lambda store=store, asked=asked, said=said: said.append(python(store, asked)[0]))
                thread.start()
            time.sleep(1)  # the call has read the state, and has only the lock left to wait for
            change(store.path)
        if side == "engine":
            said = [answer.get("reply") for answer in waiting.ended()]
        else:
            thread.join()
        ended.append((said[0], content(store)))
    return ended


SHOWN_AT = "2026-07-01T10:00:00Z"
SEEN = stored(state(surfaced=shown((ITEM, FIRST, SHOWN_AT))))
#: What the state is before a dismissal waits, what another writer makes of it meanwhile, and the records that then stand.
MEANWHILE: dict[str, tuple[bytes | None, bytes | None, list[str] | None]] = {
    "a_newer_stamp": (SEEN, stored(state(surfaced=shown((ITEM, FIRST, SHOWN_AT), (ITEM, SECOND, "2026-07-01T10:00:01Z")))), [f"{ITEM}:{FIRST}"]),
    "an_equal_stamp_in_its_place": (SEEN, stored(state(surfaced=shown((ITEM, SECOND, SHOWN_AT)))), [f"{ITEM}:{FIRST}"]),
    "an_equal_stamp_beside_it": (SEEN, stored(state(surfaced=shown((ITEM, FIRST, SHOWN_AT), (ITEM, SECOND, SHOWN_AT)))), [f"{ITEM}:{FIRST}"]),
    "another_family_in_the_stamp": (SEEN, stored(state(surfaced=shown((ITEM, FIRST, SHOWN_AT), family="near-duplicate"))), [f"{ITEM}:{FIRST}"]),
    "another_decision": (SEEN, stored(state(records={f"{NEXT}:{SECOND}": record("dismiss")})), [f"{ITEM}:{FIRST}", f"{NEXT}:{SECOND}"]),
    "a_file_that_vanishes": (SEEN, None, [f"{ITEM}:{FIRST}"]),
    "a_file_that_appears": (None, SEEN, []),
    "a_file_that_breaks": (SEEN, b"{", None),
}


@pytest.mark.parametrize("case", MEANWHILE)
def test_a_dismissal_is_of_the_stamp_that_was_the_newest_before_the_wait(binary, tmp_path, case):  # noqa: F811
    """Catches a stamp or its family that is read inside the lock, and a state that is not read again there."""
    before, meanwhile, standing = MEANWHILE[case]
    theirs, ours = while_it_waits(binary, tmp_path, before, lambda path: path.unlink() if meanwhile is None else path.write_bytes(meanwhile))
    assert theirs[1] is not None and ours == theirs
    if standing is not None:
        assert sorted(json.loads(theirs[1])["records"]) == standing


def test_two_dismissals_at_once_are_of_what_both_were_shown(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault", SEEN)
    with store.locked():
        both = [Engine(binary, tmp_path / name, [(name, store, advisory(why=f"handled: {name}"))]).begun() for name in ("one", "two")]
        time.sleep(1)
        payload = store.load()
        payload["surfaced"].update(shown((ITEM, SECOND, "2026-07-01T10:00:01Z")))
        store._write(payload)
    said = [json.loads(answer["reply"]) for each in both for answer in each.ended()]
    assert [each["fingerprint"] for each in said] == [FIRST] * 2
    held = store.load()
    assert list(held["records"]) == [f"{ITEM}:{FIRST}"] and set(held["surfaced"]) == {f"{ITEM}:{FIRST}", f"{ITEM}:{SECOND}"}
    assert held["records"][f"{ITEM}:{FIRST}"] in [each["decision"] for each in said]


def test_a_family_is_quieted_as_the_state_is_after_the_wait(binary, tmp_path):  # noqa: F811
    """Catches a disposition that was looked up before the lock."""
    store = new_vault(tmp_path / "vault", SEEN)
    with store.locked():
        waiting = Engine(binary, tmp_path / "asked", [("0", store, family())]).begun()
        time.sleep(0.4)
        payload = store.load()
        payload["dispositions"][PLAIN] = {"disposition": "normal", "quiet_offered_at": "2026-07-01T10:00:01Z"}
        store._write(payload)
    [quieted] = waiting.ended()
    assert json.loads(quieted["reply"])["quiet_offered_at"] == "2026-07-01T10:00:01Z"


def test_another_writer_between_two_decisions_keeps_its_own(binary, tmp_path):  # noqa: F811
    raw = stored(state(surfaced=shown((ITEM, FIRST, "2026-07-01T10:00:00Z"))))
    ours, theirs = new_vault(tmp_path / "ours", raw), new_vault(tmp_path / "theirs", raw)
    now = dt.datetime.fromisoformat("2026-07-10T13:00:00+00:00")
    steps = [advisory(), family(), advisory("reopen"), advisory("snooze", until="2026-08-01"), family("normal")]
    for n, asked in enumerate(steps):
        for store in (ours, theirs):
            store.apply(NEXT, f"{n:024x}", action="dismiss", why="handled: other", now=now)
            store.set_disposition("stale_review", "off", why="handled: other", now=now)
            assert review_state.record_surfaced(store.vault_root, [(ITEM, f"{n + 5:024x}", "near-duplicate")], surface="write", now=now, return_success=True)[1]
        [answer] = engine(binary, ours, asked)
        assert difference(asked, answer, None, python(theirs, asked), content(theirs)) is None
        assert content(ours) == content(theirs)
    held = ours.load()
    assert len([key for key in held["records"] if key.startswith(NEXT)]) == len(steps) and "stale_review" in held["dispositions"]


def raced(writer: int, n: int) -> dict[str, Any] | Asked:
    """A call of one writer: an engine's on what all share, or a Python writer's."""
    draw = random.Random(writer * 1000 + n)  # noqa: S311 -- invented cases, no secret
    now = (dt.datetime(2026, 7, 10, 12, tzinfo=dt.UTC) + dt.timedelta(milliseconds=10 * n + writer)).isoformat()
    item, name = draw.choice([ITEM, NEXT]), draw.choice([PLAIN, PROJECTED, SHIPPED])
    why = f"handled: writer {writer}, call {n}"
    if writer < 2:
        if draw.random() < 0.6:
            action = draw.choice(["dismiss", "dismiss", "snooze", "reopen"])
            return advisory(action, ADVISORY + item, until="2026-09-01" if action == "snooze" else None, why=why, now=now)
        return family(draw.choice(["quiet", "off", "normal"]), name, why=why, now=now)
    kind = draw.choice(["stamp", "stamp", "apply", "family"])
    return {"kind": kind, "item": item, "signal": f"{writer * 1000 + n:024x}", "family": name, "why": why, "now": now}


def python_does(store: review_state.ReviewStateStore, asked: dict[str, Any]) -> None:
    now = dt.datetime.fromisoformat(asked["now"])
    if asked["kind"] == "stamp":
        review_state.record_surfaced(store.vault_root, [(asked["item"], asked["signal"], asked["family"])], surface="write", now=now)
    elif asked["kind"] == "apply":
        store.apply(ITEM[::-1], asked["signal"], action="dismiss", why=asked["why"], now=now)
    else:
        store.set_disposition("stale_review", "quiet", why=asked["why"], now=now)


def python_writer() -> None:
    given = json.loads(Path(os.environ[WRITES]).read_text(encoding="utf-8"))
    store, publish = review_state.ReviewStateStore(Path(given["vault"])), vocabulary_review_index.publish_delta
    made: list[Any] = []

    def noted(*parts: Any, before_signature: Any, after_signature: Any, **more: Any) -> None:
        made.append((before_signature, after_signature))
        publish(*parts, before_signature=before_signature, after_signature=after_signature, **more)

    vocabulary_review_index.publish_delta = noted
    print("ready", flush=True)
    for name, asked in given["calls"]:
        made.clear()
        while True:
            try:
                python_does(store, asked)
                break
            except OpError as refused:  # a busy vault refuses before it writes, and a client sends the same again
                if '"MUTATION_BUSY"' not in str(refused) or made:
                    raise
        for before, after in made:  # none for a stamp that found the lock busy
            print(json.dumps({"name": name, "vocabulary": {"before": before, "after": after}}), flush=True)
        time.sleep(0.005)


def test_a_race_loses_no_decision(binary, tmp_path):  # noqa: F811
    """Each save names the file that it replaced and the one that it made, which gives the order of all. Python alone
    then does the same in that order and has to give every reply and the last file. A dismissal waits for its lock with
    the stamp that was the newest when it was made, so Python is told that stamp, and it has to have been the newest at
    some time since this writer's save before."""
    raw = stored(state(surfaced=shown((ITEM, FIRST, "2026-07-01T10:00:00Z"), (NEXT, SECOND, "2026-07-01T10:00:00Z"))))
    store = new_vault(tmp_path / "shared", raw)
    asked = {f"{writer}:{n}": raced(writer, n) for writer in range(4) for n in range(EACH_WRITER)}
    engines, pythons = [], []
    first = vocabulary_review_index._signature(store.path)
    with store.locked():  # every writer is there before the first one saves
        for writer in range(4):
            mine = [(name, each) for name, each in asked.items() if name.startswith(f"{writer}:")]
            if writer < 2:
                engines.append(Engine(binary, tmp_path / f"asked{writer}", [(name, store, each) for name, each in mine], patient=True).begun())
            else:
                calls = tmp_path / f"writes{writer}.json"
                calls.write_text(json.dumps({"vault": str(store.vault_root), "calls": mine}), encoding="utf-8")
                pythons.append(subprocess.Popen([sys.executable, __file__], stdout=subprocess.PIPE, text=True, env={**os.environ, WRITES: str(calls)}))  # noqa: S603
                assert pythons[-1].stdout.readline() == "ready\n"
    answers = [answer for each in engines for answer in each.ended()]
    assert len(answers) == 2 * EACH_WRITER and all("reply" in answer for answer in answers)
    for process in pythons:
        answers += [json.loads(line) for line in process.communicate(timeout=60)[0].splitlines()]
        assert process.returncode == 0
    after = {tuple(answer["vocabulary"]["before"]): answer for answer in answers}
    assert len(after) == len(answers), "two writers replaced one file"
    alone, at, order = new_vault(tmp_path / "alone", raw), first, []

    def newest() -> dict[str, str | None]:
        return {ADVISORY + item: review_state.last_surfaced_fingerprint(alone.vault_root, item) for item in (ITEM, NEXT)}

    shown_then, since, waited = [newest()], Counter(), 0
    while (answer := after.get(at)) is not None:
        at = tuple(answer["vocabulary"]["after"])
        order.append(answer["name"])
        each, writer = asked[answer["name"]], answer["name"].split(":")[0]
        if isinstance(each, Asked):
            if each.kind == "advisory":
                item, seen = each.call["item_id"], json.loads(answer["reply"])["fingerprint"]
                assert seen in {then[item] for then in shown_then[since[writer]:]}, answer["name"]
                waited += seen != shown_then[-1][item]
                each = replace(each, call={**each.call, "item_id": None, "ref": item, "expected_fingerprint": seen})
            assert python(alone, each) == (answer["reply"], None), answer["name"]
        else:
            python_does(alone, each)
        shown_then.append(newest())
        since[writer] = len(shown_then) - 1
    assert len(order) == len(answers) and at == vocabulary_review_index._signature(store.path)
    turns = sum(one.split(":")[0] != two.split(":")[0] for one, two in zip(order, order[1:], strict=False))
    print(f"{len(order)} saves, {len(asked) - len(order)} stamps that found the lock busy, {turns} times another writer than before, {waited} dismissals of a stamp that was no longer the newest")
    assert turns >= 40 and len(order) >= 2 * EACH_WRITER + 20
    assert content(store) == content(alone)


# --- what the person then sees --------------------------------------------------------------------


def _page(vault: Path, name: str, body: str) -> str:
    path = f"Knowledge Base/Notes/Insights/{name}.md"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_text(f"---\ntype: insight\nstatus: active\ncreated: 2026-08-16\nupdated: 2026-08-16\ntags: []\n---\n## Observations\n\n- [test] {body} ^{name}\n", encoding="utf-8")
    return path


def _files(vault: Path) -> dict[str, bytes]:
    return {str(path.relative_to(vault)): path.read_bytes() for path in vault.rglob("*") if path.is_file()}


def test_a_decided_advisory_stays_away_and_the_other_one_stays(binary, vault, tmp_path):  # noqa: F811
    """With pages: also when one was moved or deleted before the decision, which neither side looks at."""
    page = _page(vault, "harbor-log", "Repeated body.")
    store, now = review_state.ReviewStateStore(vault), "2026-12-01T10:00:00+00:00"
    found = [corpus_aware.DupCandidate(path=_page(vault, name, f"A signal for {name}."), title=name, cosine=0.86) for name in ("tide-table", "pier-notes", "old-chart")]

    def emitted() -> list[Any]:
        standing = [each for each in found if (vault / each.path).exists()]
        return corpus_aware.emitted_write_advisory_groups(vault, self_path=page, groups=[("overlap", standing)])

    def both(asked: Asked) -> dict[str, Any]:
        twin, files = new_vault(tmp_path / f"twin{time.monotonic_ns()}", content(store)), _files(vault)
        [answer] = engine(binary, store, asked)
        assert difference(asked, answer, None, python(twin, asked), content(twin)) is None
        assert _files(vault) == files  # a decision changes no page
        return json.loads(answer["reply"])

    first, second, third = emitted()
    assert both(advisory(item=first.identity.ref, now=now))["fingerprint"] == first.identity.fingerprint
    assert [each.identity for each in emitted()] == [second.identity, third.identity]
    both(advisory("snooze", second.identity.ref, until="2999-01-01", now=now))
    assert [each.identity for each in emitted()] == [third.identity]
    both(advisory("reopen", second.identity.ref, why=None, now=now))
    assert [each.identity for each in emitted()] == [second.identity, third.identity]
    both(advisory("snooze", second.identity.ref, until="2020-01-01", now=now))  # a day in the past hides nothing
    assert [each.identity for each in emitted()] == [second.identity, third.identity]

    (vault / found[2].path).unlink()
    (vault / found[1].path).rename(vault / found[1].path.replace("pier-notes", "pier-notes-moved"))
    for gone in (second, third):
        assert both(advisory(item=gone.identity.ref, now=now))["fingerprint"] == gone.identity.fingerprint
    (vault / found[1].path.replace("pier-notes", "pier-notes-moved")).rename(vault / found[1].path)
    assert emitted() == []

    # A family that is turned off and on again.
    _page(vault, "tide-table", "Another signal.")
    assert len(emitted()) == 1
    both(family("off", now=now))
    assert emitted() == []
    both(family("normal", now=now))
    assert len(emitted()) == 1


def test_a_page_that_went_back_to_its_old_text_is_decided_as_python_does(binary, vault, tmp_path):  # noqa: F811
    """A fault that the engine shares with Python: a stamp says when a signal was *first* seen. After an edit and its
    undoing the newest stamp is the edit's, so the decision lies on it and the advisory that the person saw comes back."""
    page, store = _page(vault, "harbor-log", "Repeated body."), review_state.ReviewStateStore(vault)
    other = corpus_aware.DupCandidate(path=_page(vault, "tide-table", "One."), title="tide table", cosine=0.86)
    seen = []
    for text in ("One.", "Two.", "One."):
        _page(vault, "tide-table", text)
        seen += corpus_aware.emitted_write_advisory_groups(vault, self_path=page, groups=[("overlap", [other])])
    assert seen[0].identity == seen[2].identity != seen[1].identity
    asked, twin = advisory(item=seen[2].identity.ref), new_vault(tmp_path / "twin", content(store))
    [answer] = engine(binary, store, asked)
    assert difference(asked, answer, None, python(twin, asked), content(twin)) is None
    assert json.loads(answer["reply"])["fingerprint"] == seen[1].identity.fingerprint


def test_the_settings_tool_leaves_the_same_state(binary, vault, tmp_path):  # noqa: F811
    """A chat reaches a family through `memory_settings`, which ends in the same `set_disposition` with another reply."""
    ours, theirs = new_vault(tmp_path / "ours", None), review_state.ReviewStateStore(vault)
    theirs.path.unlink(missing_ok=True)
    for action in ("quiet", "off", "normal"):
        for name in (PLAIN, SHIPPED):
            with clock(NOW):
                memory_settings._apply_change(vault, {"notices": {name: action}}, None, "the harbor is loud")
            [answer] = engine(binary, ours, family(action, name, why="intentional: the harbor is loud"))
            assert "reply" in answer and content(ours) == content(theirs)


def test_the_vocabulary_index_is_current_once_python_publishes_the_mark(binary, tmp_path):  # noqa: F811
    ours, theirs = (new_vault(tmp_path / name, None) for name in ("ours", "theirs"))

    def index(store: review_state.ReviewStateStore) -> tuple[bool, list[Any]]:
        with contextlib.closing(deferred_index._connect(store.vault_root, create=True)) as conn:
            return vocabulary_review_index._fresh(conn, store.path), sorted(map(tuple, conn.execute("SELECT family, disposition FROM vocabulary_review_families")))

    for store in (ours, theirs):
        review_state.record_surfaced(store.vault_root, [(ITEM, FIRST, "overlap")], surface="write", now=dt.datetime(2026, 7, 1, tzinfo=dt.UTC))
        assert index(store) == (True, [])
    seen = []
    for asked in (family("off", PROJECTED), advisory(), family("quiet", PLAIN), advisory("reopen"), family("normal", PROJECTED)):
        [answer] = engine(binary, ours, asked)
        assert python(theirs, asked) == (answer["reply"], None)
        assert index(ours)[0] is False
        reply, mark = json.loads(answer["reply"]), answer["vocabulary"]
        changed = (reply["family"],) if asked.kind == "family" and reply["family"] in PROJECTION_FAMILIES else ()
        vocabulary_review_index.publish_delta(
            ours.vault_root, ours.load(), before_signature=tuple(mark["before"]), after_signature=tuple(mark["after"]),
            vocabulary_refs=(), vocabulary_families=changed, vocabulary_review_id=reply["item_id"] if asked.kind == "advisory" else None)
        assert index(ours) == index(theirs) and index(ours)[0] is True
        seen.append(index(ours)[1])
    assert seen[0] == [(PROJECTED, "off")] and seen[-1] == []


if __name__ == "__main__":
    python_writer()
