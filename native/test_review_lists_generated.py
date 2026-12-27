"""A hunt for differences between Python and the engine's `review_state::advisory`, `review_state::family` and `review_state::due`.

One test stands for each difference that was found, and fails until it is gone. `test_drawn_calls_end_as_in_python` draws
states, pages and calls from a fixed seed, in both layouts of a vault, and passes: the engine gives Python's reply and
file, or refuses and leaves the file alone.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_lists_generated.py``. It builds the engine's
test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names. ``EVERMATTER_REVIEW_SEED`` draws from another seed,
and ``EVERMATTER_REVIEW_MINUTES`` goes on with further seeds for that time.
"""

from __future__ import annotations

import collections
import contextlib
import datetime as dt
import json
import os
import random
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import _vault_backend as backend
import pytest
import test_review_advisory_family as fam
import test_review_due_entry as due
from test_managed_collections_migration import loopback_coordinator
from test_review_state_parity import NOW, binary, record, state, stored  # noqa: F401
from test_vault_store_migration import _lease_environment

from evermatter import access, commands, due_state, kbdir, review_state, writer_lease
from evermatter.collection_store import preview
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, write

MINUTES = float(os.environ.get("EVERMATTER_REVIEW_MINUTES", "0"))
pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(170 + 60 * MINUTES), pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

ITEM, NEXT, FIRST, SECOND, THIRD = fam.ITEM, fam.NEXT, fam.FIRST, fam.SECOND, fam.THIRD
STATES, PAGES, SEED = 400, 60, int(os.environ.get("EVERMATTER_REVIEW_SEED", "20260710"))
FAMILIES = ["overlap", review_state.EPISODE_BACKLOG, "entity_recurrence", "near-duplicate", "stale_review"]


# --- the differences ----------------------------------------------------------------------------


def decided_while_a_stamp_comes(program: str, folder: Path, side: str, before: dict[str, Any]) -> tuple[list[str], bool]:
    """The decisions that stand, and whether the call was answered, when a newer signal is stamped while the call waits."""
    store, asked = fam.new_vault(folder / side, stored(state(surfaced=before))), fam.advisory()
    said: list[str | None] = []
    with store.locked():
        if side == "engine":
            waiting = fam.Engine(program, folder / "asked", [("0", store, asked)]).begun()
        else:
            thread = threading.Thread(target=lambda: said.append(fam.python(store, asked)[0]))
            thread.start()
        time.sleep(1)  # the call has begun, and has only the lock left to wait for
        payload = store.load()
        payload["surfaced"].update(fam.shown((ITEM, SECOND, "2026-07-01T10:00:01Z")))
        store._write(payload)
    if side == "engine":
        said = [answer.get("reply") for answer in waiting.ended()]
    else:
        thread.join()
    return sorted(store.load()["records"]), said != [None]


def test_a_decision_stays_on_the_signal_that_was_shown_when_it_was_made(binary, tmp_path):  # noqa: F811
    """A person dismisses the overlap that they were shown. Another save holds the lock at that moment, and it stamps the
    same pair with new text. Python dismisses what the person saw, and the new text is shown later. The engine dismisses
    the new text, which this person has not seen, and it stays away for good."""
    seen = fam.shown((ITEM, FIRST, "2026-07-01T10:00:00Z"))
    theirs, ours = (decided_while_a_stamp_comes(binary, tmp_path, side, seen) for side in ("python", "engine"))
    assert theirs == ([f"{ITEM}:{FIRST}"], True)
    assert ours == theirs


def test_an_advisory_that_was_never_shown_is_not_decided(binary, tmp_path):  # noqa: F811
    """The same moment for an advisory without any stamp. Python says that it has not surfaced and saves nothing. The
    engine waits, takes the stamp that another save makes meanwhile, and reports the dismissal as saved."""
    theirs, ours = (decided_while_a_stamp_comes(binary, tmp_path, side, {}) for side in ("python", "engine"))
    assert theirs == ([], False)
    assert ours == theirs


def test_a_damaged_put_off_is_refused_as_in_python(binary, tmp_path):  # noqa: F811
    """The state holds a put-off of this very item without a day, as after an edit by hand. Python says that the day is
    invalid and changes nothing. The engine replaces the damaged record and reports the new decision as saved."""
    with vault(tmp_path, "nested", {"Harbor claim": due.PAGES["Harbor claim"]}) as world:
        [row] = [row for row in world.rows if row["category"] == due.DATED]
        before = stored(state(records={f"{row['item_id']}:{row['fingerprint']}": record("snooze", until=None)}))
        live = review_state.state_path(world.root)
        live.write_bytes(before)
        live.chmod(0o600)
        with pytest.raises(ValueError, match="INVALID_SNOOZE_DATE"):
            due.triage(world, due.short(row), "dismiss", None, "handled: seen to", due.NOW)
        assert live.read_bytes() == before
        store = due.state_for(world, before)
        [answer] = due.Engine(binary, world, [("0", due.place(store), due.call(due.given(world), due.about("0", row)))]).ended()
        assert "refused" in answer, answer
        assert store.path.read_bytes() == before


def test_a_named_claim_does_not_count_among_its_unnamed_twins(binary, tmp_path):  # noqa: F811
    """A page makes one claim twice, and both are due. Then the first gets an id. Python still finds the unnamed claim as
    the first of its kind, dismisses it, and says that the second is not there any more. The engine counts the named claim
    too. It refuses the claim that stands, and reports the dismissal of the one that is gone as saved."""
    claim = due.claim("The bell rope holds.", "2026-07-01")
    named = due.claim("The bell rope holds.", "2026-07-01", "- id: bell-rope")
    with vault(tmp_path, "nested", {"Harbor twins": due.text("Harbor twins", claim, claim)}) as world:
        rows = [row for row in world.rows if row["category"] == due.DATED]
        assert len(rows) == 2
        page = due.text("Harbor twins", named, claim)
        with backend.backend_writer(world.root):
            write.commit(preview.bound_writer(world.root), write.StoreChange(
                write.Origin.GOVERNED, "a name for the first", puts=(write.PagePut(due.path("Harbor twins"), page.encode()),)))
        world.inputs = world.stated()
        cases = [due.about(str(number), row, wanted=None) for number, row in enumerate(rows)]
        with read.snapshot(world.root):
            stands = [due.item_of_python(world, row) for row in rows]
        assert sorted(stands) == [False, True]
        stores = [due.state_for(world, None) for _ in cases]
        common = due.given(world)
        answers = due.Engine(binary, world, [(case.name, due.place(store), due.call(common, case)) for case, store in zip(cases, stores, strict=True)]).ended()
        assert ["reply" in answer for answer in answers] == stands


def decided_by_python(world: due.World, before: bytes | None, case: due.Case) -> tuple[bytes | None, str]:
    """The state and the reply after the call on the state `before`, or that state and the code that Python raises."""
    live = review_state.state_path(world.root)
    live.unlink(missing_ok=True)
    if before is not None:
        live.write_bytes(before)
        live.chmod(0o600)
    try:
        said = json.dumps(due.triage(world, case.item, case.action, case.until, case.why, case.now), ensure_ascii=False)
    except ValueError as error:
        said = str(error).partition(":")[0]
    after = live.read_bytes() if live.exists() else None
    live.unlink(missing_ok=True)
    return after, said


#: Days of a put-off. Python reads the first ones.
SOUND_DAYS: list[Any] = ["2026-08-01", "2020-01-01", 20260801, "2026-W40-3"]
DAMAGED_DAYS: list[Any] = [None, "", "soon", ["2026-08-01"], [], {}, True, 0, 5, 1.5, "2026-08-01T10:00:00Z"]


def test_a_put_off_anywhere_in_the_category_of_the_page_is_read(binary, tmp_path):  # noqa: F811
    """Python reads the put-off of each item of the page and the category, whatever the call decides. A damaged one refuses it."""
    page = due.text("Harbor pair", due.claim("The bell rope holds."), due.claim("The lamp holds."), due.question("Who rings?"), created="2020-01-02", updated="2020-01-02")
    with vault(tmp_path, "nested", {"Harbor pair": page}) as world:
        rows = [row for row in world.rows if row["category"] == due.DATED]
        [other] = [row for row in world.rows if row["category"] == due.ASKED]
        assert len(rows) == 2
        cases = []
        for number, (held, until, action) in enumerate((held, until, action) for held in (*rows, other) for until in (*SOUND_DAYS, *DAMAGED_DAYS) for action in ("dismiss", "reopen")):
            state_before = stored(state(records={f"{held['item_id']}:{held['fingerprint']}": record("snooze", until=until)}))
            cases.append((due.about(str(number), rows[0], action=action, why="handled: seen to"), state_before, held is not other and until in DAMAGED_DAYS))
        stores, common = [due.state_for(world, before) for _, before, _ in cases], due.given(world)
        answers = due.Engine(binary, world, [(case.name, due.place(store), due.call(common, case)) for (case, _, _), store in zip(cases, stores, strict=True)]).ended()
        wrong = []
        for (case, before, is_damaged), store, answer in zip(cases, stores, answers, strict=True):
            theirs = decided_by_python(world, before, case)
            assert (theirs == (before, "INVALID_SNOOZE_DATE")) == is_damaged, (theirs, before)
            ours = (store.path.read_bytes(), {"snooze_date": "INVALID_SNOOZE_DATE"}.get(answer.get("refused"), answer.get("reply")))
            if ours != theirs:
                wrong.append((case.action, before, answer, theirs[1]))
        assert not wrong, f"{len(wrong)} of {len(cases)} differ:\n" + "\n".join(str(each)[:900] for each in wrong[:4])


# --- drawn states -------------------------------------------------------------------------------

STAMPS: list[Any] = [
    "2026-07-01T10:00:00Z", "2026-07-01T10:00:00", "2026-07-01", "2026-07-01 10:00:00+00:00", "2026-07-01T12:00:00+02:00", "2026-07-01T10:00Z",
    "2026-07-01T10:00:00.1Z", "2026-07-01T10:00:00.1234567Z", "2025-06-05T12:30:00Z", "2025-06-05T12:29:59.999999Z",
    "2026-07-01T10:00:00,5Z", "2026-07-01T24:00:00Z", "2026-07-01T10:00:00z", "2026-07-01T10:00:60Z", "2026-07-01T10:00:00+23:59:59", "2026-07-01T10:00:00+24:00",
    "2026-07-01T10:00:00+0530", "20260701T100000Z", "2026-W27-3", "2026-07-01\u00e910:00:00Z", "2026-07-01Z", "2026-02-29T10:00:00Z", "2024-02-29T23:59:59.999999Z",
    "0001-01-01T00:00:00+23:00", "9999-12-31T23:59:59-23:00", "2026-12-31T23:30:00-01:00", "2027-01-01T00:30:00Z", " 2026-07-01T10:00:00Z", "soon", "",
    None, True, 0, 20260701, 10**30, 1.5, ["2026-07-01"], {}]
DAYS = ["2026-09-01", "2026-07-10", "2026-07-09", "2020-02-29", "2023-02-29", "2100-02-29", "2026-12-31", "9999-12-31", "0001-01-01", "0000-12-31", "20260901",
        "2026-W40-3", "2026-W40", "2026W403", "2026-W53-7", "2025-W53-1", "9999-W52-7", "2026-W10-0", "2026-09-01T00:00:00Z", " 2026-09-01",
        "\uff12\uff10\uff12\uff16-09-01", "2026-9-1", "", " ", "tomorrow", "2026-W4\u00e9", "2026-04-11", "2026-04-10"]
WHYS = ["handled: read", "HANDLED : x", "too-frequent: a", "Too-Frequent\u2003: x", "\u00a0deferred\x85: x", "\x1cintentional\x1f:", "\u200bhandled: x",
        "false-positive: \x00\x01\x1b[31m\x7f\u2028\ufeff", "unspecified: x", "handled\uff1a x", "\u0130ntentional: x", "not a code", ":", "", " \t\u3000",
        "deferred: " + "\u00fc\U0001f6a2e\u0301" * 3000, "handled: a\r\nb\r", "handled: \"\\\"/"]
CLOCKS = [NOW, "2026-07-10T00:00:00+00:00", "2026-07-09T23:59:59.999999+00:00", "2028-02-29T12:00:00+00:00", "2026-12-31T23:30:00-01:00",
          "2027-01-01T00:30:00+14:00", "2026-10-25T02:30:00+01:00", "9999-12-31T23:59:59-05:00", "0003-06-01T00:00:00+00:00"]
#: Values as a file spells them, which `json.dumps` would not write.
SPELLED = ["-0", "-0.0", "1E5", "1e-7", "1e16", "1e22", "123456789012345678901234567890", "-9223372036854775809", "5e-324", "1e400", "NaN", "9" * 4300, "9" * 4301,
           '"\\ud800"', '"\\ud83d\\ude00"', '"\\/\\b"', "[" * 200 + "]" * 200, "01", '"\t"', '{"a": 1, "b": 2, "a": {"y": 1, "x": 2}}']


def drawn_state(seed: int) -> tuple[bytes | None, list[fam.Asked], int]:
    """A state that is mostly whole, and calls on it."""
    draw = random.Random(seed)  # noqa: S311 -- invented cases, no secret
    pick = draw.choice

    def mostly(usual: list[Any], odd: list[Any], share: float = 0.7) -> Any:
        return pick(usual if draw.random() < share else odd)

    def stamp() -> Any:
        return mostly([*STAMPS[:10], *(f"2026-07-0{day}T1{hour}:00:00Z" for day in range(1, 6) for hour in range(3))], STAMPS)

    def key() -> str:
        return f"{mostly([ITEM, NEXT], [ITEM + '0', ITEM[:-1], ITEM.upper(), ''], 0.85)}:{mostly([FIRST, SECOND, THIRD], ['seen', '', 'A' * 24, FIRST + '0', FIRST + ':x'], 0.85)}"

    def held() -> Any:
        row = {"item_id": ITEM, "action": pick(["dismiss", "snooze", "competing"]), "until": mostly(["2026-08-01", "2026-04-11", "2026-04-10", None], [*DAYS, 20200101, True, []]),
               "why": mostly(WHYS[:4], [*WHYS, 5, None, ["handled: x"]]), "updated_at": stamp(), **pick([{}, {}, {"origin": "automatic"}, {"reason": None}])}
        return mostly([row], [None, 5, [], {}, {"action": None, "until": "2020-01-01"}], 0.9)

    def loud() -> Any:
        offered = {"quiet_offered_at": stamp(), "_quiet_offer_carrier": pick([{"z": 1, "a": {"c": 1, "b": 2}}, "x", None])}
        return mostly([{"disposition": pick(["quiet", "off", "normal"]), **pick([{}, offered])}], [None, [], "quiet", {}], 0.85)

    def shown() -> Any:
        return mostly([{"first_surfaced_at": stamp(), "surface": "write", **pick([{}, {"family": mostly(FAMILIES, ["", None, 1, "e\u0301"], 0.8)}])}], [None, [], {}], 0.95)

    scan = {"at": stamp(), "records": mostly(list(range(9)), [None, True, "5", 3.7, -2]), "surfaced": draw.randrange(9)}
    payload = state(mostly([4], [1, 2, 3, 4.0, True, "4", 5], 0.75), records={key(): held() for _ in range(draw.randrange(8))}, surfaced={key(): shown() for _ in range(draw.randrange(1, 10))},
                    dispositions={pick(FAMILIES): loud() for _ in range(draw.randrange(4))}, stats=pick([{}, {}, {"compaction_scan": scan}]))
    if draw.random() < 0.05:
        payload[pick(sorted(payload))] = pick([None, [], {}])
    spelling = pick(SPELLED) if draw.random() < 0.2 else "1"
    text = stored({**payload, "later": "@@"}, **pick([{}, {}, {"indent": None}, {"ensure_ascii": True, "sort_keys": False}])).decode().replace('"@@"', spelling)
    if draw.random() < 0.05:
        text = pick([text.replace("\n", "\r\n"), "\ufeff" + text, text + "\x0c", text[:-9]])
    asked = []
    for _ in range(draw.randrange(1, 6)):
        now, why = mostly([NOW], CLOCKS, 0.6), mostly(WHYS[:4], [*WHYS, None])
        if draw.random() < 0.6:
            action = mostly(["dismiss", "snooze", "reopen"], [" DisMiss\n", "\u00a0snooze\x1f", "competing", "di\u017fmi\u017fs", "\u200bdismiss"], 0.9)
            until = mostly(["2026-09-01"], DAYS, 0.4) if "snooze" in action else mostly([None], DAYS, 0.95)
            head = mostly([fam.ADVISORY], ["ExoMem://Review/WRITE-advisory/", "\u3000" + fam.ADVISORY], 0.8)
            asked.append(fam.advisory(action, head + mostly([ITEM], [NEXT, ITEM.upper(), ITEM + "\x1c", " " + ITEM, ITEM[:-1]], 0.8), until=until, why=why, now=now))
        else:
            head = mostly([fam.FAMILY], [" exomem://REVIEW/family/"], 0.85)
            asked.append(fam.family(mostly(["quiet", "off", "normal"], ["\u2003OFF", "dismiss", ""], 0.9), ref=head + mostly(FAMILIES, [" overlap ", "Overlap", "overlap\x85", ""], 0.85),
                                    until=mostly([None], ["", "2026-09-01"], 0.95), why=why, now=now))
    return (None if draw.random() < 0.02 else text.encode()), asked, draw.randrange(3)


def python_does(store: review_state.ReviewStateStore, asked: fam.Asked) -> str | None:
    """Python's reply, or none for any refusal."""
    try:
        with fam.clock(asked.now):
            return json.dumps(commands.op_triage_memory(store.vault_root, **asked.call), ensure_ascii=False)
    except (ValueError, RuntimeError, TypeError, OverflowError, fam.OpError):
        return None


def compare_states(program: str, folder: Path, first: int) -> tuple[collections.Counter[str], list[Any]]:
    runs = {str(seed): drawn_state(first + seed) for seed in range(STATES)}
    ours = {name: fam.new_vault(folder / f"{name}-ours", raw) for name, (raw, _, _) in runs.items()}
    calls = [(name, ours[name], asked) for name, (_, all_asked, _) in runs.items() for asked in all_asked]
    answers = iter(fam.Engine(program, folder / "asked", calls, which=[runs[name][2] for name, _, _ in calls]).ended())
    said, wrong = collections.Counter(), []
    for name, (raw, all_asked, which) in runs.items():
        theirs = fam.new_vault(folder / f"{name}-theirs", raw)
        for asked in all_asked:
            answer, before = next(answers), fam.content(theirs)
            with fam.limits(which):
                reply = python_does(theirs, asked)
            after = before if "refused" in answer else fam.content(theirs)
            said[f"{asked.kind} {answer.get('refused', 'saved')}"] += 1
            if answer["file"] != (None if after is None else after.decode(errors="replace")) or ("refused" not in answer and answer.get("reply") != reply):
                wrong.append((name, asked, answer, reply))
            if "refused" in answer:  # both go on from the state before it
                theirs.path.unlink(missing_ok=True)
                if before is not None:
                    theirs.path.write_bytes(before)
    return said, wrong


# --- drawn pages --------------------------------------------------------------------------------

#: In each list the first third is ordinary.
TITLES = ["Prediction", "Open Question", "Question", "Hypothesis", "Decision", "question:", "OPEN QUESTION", "Open\u00a0Question", "Open--Question", "\uff31uestion", "Que\u017ftion",
          "QUEST\u0130ON", "Questi\u0301on", "Open Threads", "Observations", "\u8239\u51fa"]
KEYS = ["check_by", "check_by", "Check By", "CHECK__BY", "check - by", "_check_by", "chec\u212a_by", "checkby"]
DUES = ["2026-07-01", "2026-07-01", "2026-07-10", "2026-07-11", "2026-07-09", "2026-7-1", "20260701", "2026-07-01T10:00", "2024-02-29", "2023-02-29", "0001-01-01",
        "9999-12-31", "\u00a02026-07-01\u3000", "'2026-07-01'", "2026-07-01\u200b"]
RELATIONS = ["supports", "relates_to", "resolves", "Resolved By", "evidenced-by", "core.resolves", "Core.Supports", "\uff53upports", "re\u017folves", "\u00a0supports\u2003", "unheard_of", "refutes"]
VERDICTS = ["confirmed", "maybe", "Refuted", "\uff43onfirmed", "confirmed.", "", "0.8", "Partially-Confirmed", "\u00a0confirmed", "un\u200bresolved"]
CATEGORIES = ["finding", "question", "Question", "open question", "finding, QUESTION", "\uff51uestion", "question, question", "1question", "", "question?"]
STATUSES = [None, None, "active", "draft", "archived", "' archived '", "super-seded", "\uff41rchived", "1", "true", "''", "[archived]", "2026-01-01", "archived # not", "~"]
TYPES = ["insight", "insight", "pattern", "failure", "Insight", "' insight '", "source", "[insight]", "1", "true", "", "in\u017fight", "harbor-almanac"]
DATES = ["2026-01-02", "2026-01-02", "2026-01-03", "2026-06-10", "2026-06-11", "2026-06-09T23:30:00-05:00", "2026-06-11T00:30:00+05:00", "'20260102'", "20260102", "2026-01", "0001-01-01", "yesterday", "''",
         "false", "0", "[2026-01-02]", "2026-02-30", "' 2026-01-02 '", "2026-01-02T10:00:00.123456789Z"]
TAGS = [None, None, "[harbor]", "[hub]", "hub", "'#Snapshot'", "[harbor, '##moc']", "[1, 2]", "['# hub']", "{hub: 1}", "[\uff48ub]", "[null, hub]"]
WORDS = ["The north pier holds.", "The lamp fails.", "Der K\u00f6nig z\u00e4hlt.", "e\u0301te\u0301", "\u8239\u304c\u51fa\u305f", "", "a\u2028b", "a\x0bb", "a\x85b", "a\x1cb", "word " * 2000, "`code", "Setext\n==="]
NAMES = ["{}", "{}", "{} caf\u00e9", "{} cafe\u0301", "{} it's", "Quay/{}", "{} #1", "{}\u00a0x"]


ROPE = "The bell rope holds."


def renamed(draw: random.Random, page: str) -> str:
    """The page after one of its equal claims got a name, or lost one."""
    parts = page.split("- check_by: 2026-06-30\n")
    if len(parts) > 1:
        at = draw.randrange(1, len(parts))
        named = parts[at].startswith("- id: rope-")
        parts[at] = parts[at].partition("\n")[2] if named else "- id: rope-new\n" + parts[at]
    return "- check_by: 2026-06-30\n".join(parts)


def drawn_record(draw: random.Random, row: dict[str, Any]) -> tuple[str, Any]:
    """A decision that the state holds for this row, or for an earlier text of its item."""
    signal = row["fingerprint"] if draw.random() < 0.9 else FIRST
    action = draw.choice(["snooze"] * 6 + ["dismiss", "competing", "Snooze", None])
    until = draw.choice(SOUND_DAYS if draw.random() < 0.6 else DAMAGED_DAYS)
    held = {**record(), "item_id": row["item_id"], "fingerprint": signal, "action": action, "until": until}
    return f"{row['item_id']}:{signal}", held if draw.random() < 0.95 else draw.choice([None, [], "snooze"])


def drawn_page(draw: random.Random, number: int) -> str:
    share = draw.choice([0.0, 0.0, 0.0, 0.0, 0.5])

    def pick(values: list[Any]) -> Any:
        return draw.choice(values if draw.random() < share else values[: len(values) // 3])

    parts = []
    for _ in range(draw.randint(1, 4)):
        title = pick(TITLES)
        rows = [f"- {pick(KEYS)}: {pick(DUES)}"] if draw.random() < (0.2 if "uestion" in title else 0.8) else []
        rows += [row for row in (f"- check_by: {pick(DUES)}", f"- verdict: {pick(VERDICTS)}", f"- relations: {pick(RELATIONS)}: [[Harbor claim]]", f"- category: {pick(CATEGORIES)}",
                                 "- id: bell-rope", "- tags: a, b", "- unknown key: 1", "") if draw.random() < 0.08]
        draw.shuffle(rows)
        parts.append("\n".join([f"{draw.choice(['##', '##', '###', '#'])} {title}", *rows, "", pick(WORDS)]))
    if draw.random() < 0.3:  # one claim several times, of which some have a name
        name = draw.choice(["## Prediction", "## Prediction", "## Open Question"])
        for each in range(draw.randint(2, 4)):
            parts.insert(draw.randrange(len(parts) + 1), "\n".join([name, "- check_by: 2026-06-30", *([f"- id: rope-{each}"] if draw.random() < 0.4 else []), "", ROPE]))
    if draw.random() < 0.5:
        parts.append(due.facts(draw.choice([3, 8, 9, 13, 14, 21])))
    if draw.random() < share / 4:
        parts.insert(0, draw.choice([due.SIGNED, "```\n" + due.claim("A fenced claim.") + "\n```", "~~~\n" + due.claim("An open fence.")]))
    page = due.text(f"Drawn page {number}", *parts, id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"drawn {number - (draw.random() < share / 8)}")),
                    type=pick(TYPES), status=pick(STATUSES), tags=pick(TAGS), created=pick(DATES), updated=pick(DATES))
    edits = [page.replace("\n", "\r\n"), page.rstrip("\n"), "\ufeff" + page, unicodedata.normalize("NFD", page), page.replace("\n---\n", "\nstatus: archived\n---\n", 1)]
    return draw.choice(edits) if draw.random() < share / 2 else page


@contextlib.contextmanager
def vault(folder: Path, layout: str, pages: dict[str, str]) -> Iterator[due.World]:
    """A vault in store mode with these pages, and a projection that has each of their units as due."""
    before = kbdir.bound()
    kbdir.bind(kbdir.Managed(kbdir.Layout(layout)))
    with pytest.MonkeyPatch.context() as patch, loopback_coordinator(folder) as url:
        patch.setattr(due, "FOLDER", kbdir.managed_join("Notes/Insights"))
        env = {**_lease_environment(folder, url), "EVERMATTER_STATE_ROOT": str(folder / "state")}
        for name, value in env.items():
            patch.setenv(name, value)
        writer_lease.reset_managers_for_tests()
        token = backend._BACKEND.set("store")
        root = folder / "vault"
        backend.initialize_backend(root)
        (root / due.FOLDER).mkdir(parents=True)
        access.access_config_path(root).write_text("readonly:\n  - Notes/Insights/Closed\n", encoding="utf-8")
        for name, page in pages.items():
            (root / due.path(name)).parent.mkdir(exist_ok=True)
            (root / due.path(name)).write_bytes(page.encode())
        backend.prepare_vault(root)
        try:
            with library_scope():
                world = due.World(root, env, folder)
                world.inputs = world.stated()
                due_state.state_path(root).parent.mkdir(parents=True, exist_ok=True)
                due_state.state_path(root).write_text(json.dumps(due.each_unit(world)), encoding="utf-8")
                world.rows = due.rows_of(due_state.load(root) or {})
                yield world
        finally:
            backend._BACKEND.reset(token)
            writer_lease.reset_managers_for_tests()
            kbdir.bind(before)


def compare_pages(program: str, folder: Path, layout: str, seed: int) -> tuple[collections.Counter[str], list[Any]]:
    draw = random.Random(f"{seed} {layout}")  # noqa: S311 -- invented pages, no secret
    pages = {draw.choice(NAMES).format(f"Drawn page {number}"): drawn_page(draw, number) for number in range(PAGES)}
    pages |= {name: drawn_page(draw, PAGES + number) for number, name in enumerate(["index", "Quay/Log", "Closed/One"])}
    said, wrong = collections.Counter(), []
    with vault(folder, layout, pages) as world:
        # Then pages are edited, moved and deleted, and the projection does not follow.
        changed = draw.sample(sorted(pages), 24)
        puts = {name: renamed(draw, pages[name].replace("2026-07-01", "2026-07-02", 1).replace("The lamp", "A lamp", 1)) + "\nOne more line.\n" for name in changed[:20]}
        puts |= {f"{name} moved": pages[name] for name in changed[20:22]}
        with backend.backend_writer(world.root):
            write.commit(preview.bound_writer(world.root), write.StoreChange(
                write.Origin.GOVERNED, "later edits", puts=tuple(write.PagePut(due.path(name), page.encode()) for name, page in puts.items())))
        for name in changed[20:]:
            backend.delete_page(world.root, due.path(name))
        world.inputs = world.stated()
        doubled = collections.Counter(row["ref"] for row in world.rows)
        cases = []
        for number, row in enumerate(row for row in world.rows if doubled[row["ref"]] == 1):
            now = draw.choice([due.NOW, due.NOW, dt.datetime(2026, 7, 10, tzinfo=dt.UTC), dt.datetime(2026, 7, 9, 23, 59, 59, 999999, tzinfo=dt.UTC),
                               dt.datetime(2026, 7, 11, 1, tzinfo=dt.timezone(dt.timedelta(hours=5))), dt.datetime(2028, 2, 29, 12, tzinfo=dt.UTC)])
            action = draw.choice(["dismiss", "dismiss", " Snooze\n", "reopen"])
            until = draw.choice(["2026-08-15", "2020-01-01", "2026-W40-3"]) if "noo" in action else None
            cases.append(due.about(str(number), row, now=now, action=action, until=until, wanted=None))
        with read.snapshot(world.root):
            stands = {case.name: due.item_of_python(world, case.row or {}, case.now) for case in cases}
        near = collections.defaultdict(list)
        for row in world.rows:
            near[row["path"], row["category"]].append(row)
        before = {}
        for case in cases:
            beside = near[case.row["path"], case.row["category"]]
            rows = [draw.choice([case.row, *beside, *world.rows[:3]]) for _ in range(draw.choice([0, 0, 1, 2]))]
            before[case.name] = stored(state(records=dict(drawn_record(draw, row) for row in rows))) if rows else None
        common, stores = due.given(world), {case.name: due.state_for(world, before[case.name]) for case in cases}
        answers = {answer["name"]: answer for answer in due.Engine(program, world, [(case.name, due.place(stores[case.name]), due.call(common, case)) for case in cases]).ended()}
        for case in cases:
            answer, file = answers[case.name], stores[case.name].path
            how = answer.get("refused", "saved")
            said[f"{layout} {how}"] += 1
            held = file.read_bytes() if file.exists() else None
            if how != "saved":
                is_right = held == before[case.name] and (not stands[case.name] or how in {*due.HANDS_OVER, "snooze_date"})
                if how == "snooze_date" and decided_by_python(world, before[case.name], case)[1] != "INVALID_SNOOZE_DATE":
                    said[f"{layout} snooze_date, and Python decides"] += 1
            else:
                is_right = stands[case.name] and (held, answer["reply"]) == decided_by_python(world, before[case.name], case)
            if not is_right:
                wrong.append((layout, case, answer, stands[case.name]))
    return said, wrong


#: What a run has to meet for each seed that it drew, on average: a single seed may well draw no damaged put-off.
LEAST = {"states": {"advisory saved": 100, "family saved": 100}, "nested": {"nested saved": 15, "nested snooze_date": 1}, "root": {"root saved": 15, "root snooze_date": 1}}


@pytest.mark.parametrize("drawn", LEAST)
def test_drawn_calls_end_as_in_python(binary, tmp_path, drawn):  # noqa: F811
    """Catches a decision with another byte than Python's, one that Python refuses, and a refusal that wrote something."""
    until, met, seeds = time.monotonic() + 60 * MINUTES, collections.Counter(), 0
    while not seeds or time.monotonic() < until:
        seed, folder = SEED + seeds * STATES, tmp_path / str(seeds)  # the states of one seed are those of STATES numbers
        folder.mkdir()
        said, wrong = compare_states(binary, folder, seed) if drawn == "states" else compare_pages(binary, folder, drawn, seed)
        print(f"seed {seed}, {drawn}: {said.total()} calls: {dict(said.most_common())}")
        assert not wrong, f"seed {seed}, {drawn}: {len(wrong)} differ:\n" + "\n".join(str(each)[:900] for each in wrong[:6])
        met, seeds = met + said, seeds + 1
    print(f"{drawn}, {seeds} seeds: {met.total()} calls: {dict(met.most_common())}")
    for kind, least in LEAST[drawn].items():
        assert met[kind] >= least * seeds, f"{kind}: {met[kind]} in {seeds} seeds"
