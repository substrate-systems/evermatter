"""The engine's `review_state::apply` writes the bytes and gives the reply that `ReviewStateStore.apply` does.

Both sides get the same invented file, decision and clock. Python saves in a vault of this test, the engine's test
binary answers from a folder of the same files. A call that Python refuses has to be refused by the engine, by name.

Run it with ``PYTHONPATH=tests pytest -p conftest native/test_review_state_parity.py``. It builds
the engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "benchmarks"))

from write_conformance import planned  # noqa: E402

from evermatter import review_state, state_paths  # noqa: E402

DRIVER = "review_state::tests::apply_the_cases"
ITEM, OTHER, SIGNAL = "a1" * 12, "b2" * 12, "c3" * 12
NOW = "2026-07-10T12:30:00+00:00"
#: The limits that decide when retention runs: Python's own, and small ones, so that a small file reaches it.
LIMITS = ({}, {"_COMPACT_RECORD_THRESHOLD": 3}, {"_COMPACT_BYTE_THRESHOLD": 200})
OWN, FEW, SHORT = range(3)
RANDOM_CASES = 600


class Case(NamedTuple):
    name: str
    stored: bytes | None
    decision: dict[str, Any]
    limits: int = OWN
    #: The engine's refusal, and the code that Python raises, or none where Python answers.
    refused: tuple[str, str | None] | None = None


def decide(action: str = "dismiss", **more: Any) -> dict[str, Any]:
    return {"review_id": ITEM, "fingerprint": SIGNAL, "action": action, "until": None, "why": None,
            "origin": "manual", "family": None, "now": NOW, **more}


def state(version: Any = 4, **sections: Any) -> dict[str, Any]:
    return {"version": version, "records": {}, "dispositions": {}, "adaptation_resets": {}, "surfaced": {}, "stats": {},
            "promotions": {}, "vocabulary": {"items": {}, "decisions": {}, "notifications": {}}, **sections}


def stored(payload: Any, **style: Any) -> bytes:
    return (json.dumps(payload, **{"indent": 2, "sort_keys": True, "ensure_ascii": False, **style}) + "\n").encode()


def record(action: str = "dismiss", **more: Any) -> dict[str, Any]:
    return {"item_id": ITEM, "fingerprint": SIGNAL, "action": action, "until": None, "why": None,
            "reason": "unspecified", "origin": "manual", "updated_at": "2026-01-02T03:04:05Z", **more}


def snoozed(until: Any) -> dict[str, Any]:
    return {f"{OTHER}:{SIGNAL}": record("snooze", until=until)}


def shown(*stamps: Any) -> dict[str, Any]:
    return {f"{OTHER}:seen{place}": {"first_surfaced_at": stamp, "surface": "review"} for place, stamp in enumerate(stamps)}


def named() -> list[Case]:
    """One case for each rule of the port, and each refusal."""
    old, many = "2024-01-01T00:00:00Z", {f"{OTHER}:{n}": record() for n in range(4)}
    full = {**many, f"{ITEM}:{SIGNAL}": record(), f"{ITEM}:other": record("snooze", until="2026-08-01"), f"{ITEM}0:x": record()}
    scanned = {"compaction_scan": {"at": "2026-07-10T01:00:00Z", "records": 6, "surfaced": 1}}
    invalid = ("state_invalid", "REVIEW_STATE_INVALID")
    unread = ("state_unreadable", "REVIEW_STATE_INVALID")
    week = {"records": {**many, **snoozed("2026-W10-1")}}
    cases = [
        Case("no_file", None, decide()),
        Case("no_file_reopen", None, decide("reopen")),
        *(Case(f"action_{action}", stored(state(records=full)), decide(action, until="2026-09-01" if action == "snooze" else None))
          for action in review_state.VALID_ACTIONS),
        Case("action_spelled", None, decide(" DisMiss\n")),
        Case("expired_snooze_kept", stored(state(records={**many, **snoozed("2026-04-11")})), decide(), FEW),
        Case("expired_snooze_dropped", stored(state(records={**many, **snoozed("2026-04-10")})), decide(), FEW),
        Case("expired_snooze_below_the_threshold", stored(state(records=snoozed("2020-01-01"))), decide()),
        Case("snooze_until_as_a_number", stored(state(records={**many, **snoozed(20200101)})), decide(), FEW),
        Case("snooze_until_as_a_week", stored(state(**week)), decide(), FEW),
        Case("snooze_until_nothing", stored(state(records={**many, **snoozed("one day")})), decide(), FEW),
        Case("snooze_compact", None, decide("snooze", until="20260901")),
        Case("snooze_week", None, decide("snooze", until="2026-W40-3")),
        *(Case(f"clock_{place}", stored(state(records={**many, **snoozed("2026-04-11")})), decide(now=now), FEW)
          for place, now in enumerate(("2026-07-11T01:30:00+05:30", "2026-07-10T20:30:00-04:00", "2026-07-10T23:59:59.000120+00:00"))),
        Case("ledger_in_another_zone", stored(state(records=many, surfaced=shown(
            "2025-06-05T17:59:59+05:30", "2025-06-05T18:00:00+05:30", "2025-06-05T12:30:00Z", "2025-06-05", "soon", None, 7))), decide(), FEW),
        Case("ledger_of_a_standing_decision", stored(state(records=many, surfaced={
            f"{OTHER}:0": {"first_surfaced_at": old}, f"{OTHER}:9": {"first_surfaced_at": old}, "odd": [old]})), decide(), FEW),
        Case("recoveries", stored(state(records=many, vocabulary={
            "items": {}, "decisions": {}, "notifications": {}, "recoveries": {"a": {"state": "current"}, "b": {"state": "open"}}})), decide(), FEW),
        Case("scan_not_repeated", stored(state(records={**many, **snoozed("2020-01-01")}, stats=scanned)), decide("competing"), FEW),
        Case("scan_after_a_day", stored(state(records={**many, **snoozed("2020-01-01")}, stats=scanned)),
             decide(now="2026-07-11T01:00:00+00:00"), FEW),
        Case("scan_after_growth", stored(state(records={**many, **snoozed("2020-01-01")}, stats={
            "compaction_scan": {**scanned["compaction_scan"], "records": 5}})), decide(), FEW),
        # Eleven rows are not more than ten and a tenth of ten: Python's float is a little above eleven.
        Case("scan_at_the_growth_limit", stored(state(records={**many, **snoozed("2020-01-01")}, surfaced=shown(*[None] * 11), stats={
            "compaction_scan": {**scanned["compaction_scan"], "surfaced": 10}})), decide(), FEW),
        Case("scan_marker_is_text", stored(state(records=many, stats={"compaction_scan": "yes"})), decide(), FEW),
        Case("a_long_file", stored(state(records=snoozed("2020-01-01"), promotions={"p": {"text": "x" * 1_100_000}})), decide()),
        Case("one_byte_short", stored(state(records=snoozed("2020-01-01"), promotions={"p": {"text": "x" * 1_000_000}})), decide()),
        *(Case(f"version_{version}", stored({"version": version, "records": {
            f"{OTHER}:1": {"action": "dismiss", "why": "False-Positive : the pier is new"}, f"{OTHER}:2": {"why": "see: the log", "origin": None},
            f"{OTHER}:3": {"why": 5}, f"{OTHER}:4": {"why": None, "reason": None}, f"{OTHER}:5": "no record"}}), decide()) for version in (1, 2, 3)),
        *(Case(f"version_as_{version}", stored(state(version)), decide()) for version in (True, 1.0, 4.0)),
        Case("unknown_keys", stored(state(records={f"{OTHER}:1": record(colour="red", deep=[{"b": 1, "a": [[], {}]}])}, later={"z": 1e-7, "y": -0.0})), decide()),
        Case("odd_sections", stored(state(dispositions=[], surfaced=None, stats=3, promotions="x", adaptation_resets=False)), decide()),
        Case("a_repeated_key", b'{"version": 1, "records": {"a": 1, "a": {"why": "handled: x"}}, "version": 4, "vocabulary": '
             b'{"items": {}, "decisions": {}, "notifications": {}}}', decide()),
        Case("numbers", stored(state(records={}, later=[10**30, 1e16, 1e22, 1.5e300, 0.1, 123456789.125, -7])), decide()),
        Case("escapes", stored(state(later="\x00\x1f\x7f\u2028\t\\\"/\U0001f9ed"), ensure_ascii=True), decide()),
        Case("reason_with_an_emoji", None, decide(why="  handled: the ferry left \U0001f6a2\u200d\u2693\ufe0f \u00a0\n")),
        *(Case(f"why_{place}", None, decide(why=why)) for place, why in enumerate(
            ("", " \t", "too-frequent: daily", "TOO_FREQUENT:", ": handled", "handled", "handled : x", "han dled: x", "\x1fdeferred\x1c: x"))),
        *(Case(f"origin_{origin}", None, decide(origin=origin, family="stale_review")) for origin in ("manual", "automatic", "robot")),
        Case("family_empty", None, decide(family="")),
        Case("until_empty", None, decide(until="")),
        Case("id_in_capitals", None, decide(review_id=f" {ITEM.upper()} ")),
        Case("replaced", stored(state(records={f"{ITEM}:{SIGNAL}": record(family="old", colour="red")})), decide(why="deferred: later")),
        # Refusals that Python shares.
        Case("no_action", None, decide("archive"), refused=("action", "INVALID_REVIEW_ACTION")),
        Case("until_without_snooze", None, decide(until="2026-09-01"), refused=("action", "INVALID_REVIEW_ACTION")),
        *(Case(f"snooze_{place}", None, decide("snooze", until=until), refused=("snooze_date", "INVALID_SNOOZE_DATE"))
          for place, until in enumerate((None, "", "2026-02-30", "tomorrow", "2026-9-1", "2026-W60-1", " 2026-09-01"))),
        Case("no_reference", None, decide(review_id="harbor"), refused=("reference", "INVALID_REVIEW_REFERENCE")),
        *(Case(f"damaged_{place}", raw, decide(), refused=unread) for place, raw in enumerate(
            (b"", b"{", b'{"version": 4 "records": {}}', b'{"version": 4, "records": {},}', b"\xff\xfe{}", b"\xef\xbb\xbf{}", stored(state())[:-9]))),
        *(Case(f"no_state_{place}", raw, decide(), refused=invalid) for place, raw in enumerate(
            (b"[]", b"4", stored(state(5)), stored(state(0)), stored(state("4")), stored({"records": {}}), stored(state(records=[])),
             stored(state(vocabulary=None)), stored(state(vocabulary={"items": {}})),
             stored(state(vocabulary={"items": {}, "decisions": {}, "notifications": {}, "recoveries": []}))))),
        # Refusals of the engine alone: Python answers.
        Case("not_a_number", b'{"version": 1, "records": {}, "later": NaN}', decide(), refused=("state_unreadable", None)),
        Case("past_the_floats", b'{"version": 1, "records": {}, "later": 1e999}', decide(), refused=("state_unreadable", None)),
        Case("nested_deep", stored(state(1, later=json.loads("[" * 300 + "]" * 300))), decide(), refused=("state_unreadable", None)),
        Case("ledger_compact_stamp", stored(state(records=many, surfaced=shown("20250101T000000Z"))), decide(), FEW, ("stamp_spelling", None)),
        Case("marker_count_is_text", stored(state(records=many, stats={"compaction_scan": {"records": "5"}})), decide(), FEW, ("compaction_marker", None)),
    ]
    assert len({case.name for case in cases}) == len(cases)
    return cases


def invented(seed: int) -> Case:
    """A file and a decision that the port has to take, drawn from the shapes that Python writes or tolerates."""
    draw = random.Random(seed)  # noqa: S311 -- invented cases, no secret
    pick = draw.choice
    ids, signals = [f"{n:024x}" for n in range(4)], [f"{n:024x}" for n in range(90, 94)]
    def day() -> str:
        return (dt.date(2026, 7, 10) - dt.timedelta(days=draw.randrange(-60, 600))).isoformat()
    def stamp() -> str:
        return f"{day()}T{draw.randrange(24):02}:{draw.randrange(60):02}:07{pick(['', '.5', '.000009'])}{pick(['Z', '+00:00', '+05:30', '-11:00', ''])}"
    def why() -> str | None:
        code = pick([*review_state.REASON_CODES, "See", "False-positive", " HANDLED "])
        return pick([None, f"{code}: {pick(['the tide log', 'été', '船が出た', chr(0x1F6A2), 'a: b', ''])}", "no code", " padded "])
    def held() -> Any:
        made = {"item_id": pick(ids), "action": pick(["dismiss", "snooze", "snooze", "competing", "odd", 3]), "until": pick([None, day(), "soon"]),
                "why": why(), "updated_at": stamp(), **pick([{}, {"origin": "automatic", "reason": "handled"}]), **pick([{}, {"later": [1.5, None, True]}])}
        return pick([made] * 9 + [["odd"]])
    version = pick([1, 2, 3, 4, 4, 4])
    payload = state(version, records={f"{pick(ids)}:{pick(signals)}": held() for _ in range(draw.randrange(9))},
                    surfaced={f"{pick(ids)}:{pick(signals)}": {"first_surfaced_at": pick([stamp(), stamp(), None])} for _ in range(draw.randrange(9))},
                    stats=pick([{}, {"compaction_scan": {"at": pick([stamp(), "2026-07-10T01:00:00Z"]), "records": draw.randrange(9), "surfaced": draw.randrange(9)}}]))
    if draw.random() < 0.3:
        payload["vocabulary"]["recoveries"] = {str(n): {"state": pick(["current", "open"])} for n in range(3)}
    for name in draw.sample(sorted(set(payload) - {"version", "records"}), draw.randrange(4) if version < 4 else 0):
        del payload[name]
    action = pick(sorted(review_state.VALID_ACTIONS))
    clock = f"2026-07-1{draw.randrange(3)}T{draw.randrange(24):02}:15:00{pick(['', '.250000'])}{pick(['+00:00', '+13:45', '-08:00'])}"
    decision = decide(action, review_id=pick(ids), fingerprint=pick(signals), until=day() if action == "snooze" else None, why=why(),
                      origin=pick(["manual", "automatic"]), family=pick([None, "stale_review"]), now=clock)
    style = pick([{}, {"indent": None}, {"ensure_ascii": True}, {"indent": "\t", "sort_keys": False}])
    return Case(f"invented_{seed}", None if draw.random() < 0.03 else stored(payload, **style), decision, draw.randrange(3))


def rules() -> dict[str, Any]:
    """`review_state::Rules`, each value from the constant that Python's `apply` reads now."""
    of = review_state
    return {
        "schema_version": of.SCHEMA_VERSION, "readable_schema_versions": sorted(of._READABLE_SCHEMA_VERSIONS),
        "state_read_limit": of._STATE_READ_LIMIT, "action_state": of._ACTION_STATE, "snooze": "snooze", "reopen": "reopen",
        "standing": sorted(word for word in of._RECORDING_ACTIONS if of._is_standing({"action": word})),
        "reason_codes": of.REASON_CODES, "default_reason": of.DEFAULT_REASON,
        "origins": of.ORIGINS, "manual": of.MANUAL, "automatic": of.AUTOMATIC, "review_prefix": of.REVIEW_PREFIX, "recovered": "current",
        "snooze_retention_days": of._SNOOZE_RETENTION_DAYS, "ledger_retention_days": of._LEDGER_RETENTION_DAYS,
        "compact_byte_threshold": of._COMPACT_BYTE_THRESHOLD, "compact_record_threshold": of._COMPACT_RECORD_THRESHOLD,
        "compact_rescan_growth": of._COMPACT_RESCAN_GROWTH,
        "compact_rescan_after_seconds": int(of._COMPACT_RESCAN_AFTER.total_seconds()),
    }


def is_kept(case: str, theirs: dict[str, Any]) -> bool:
    """Whether retention left the old snooze of the case where it was."""
    return b'"2020-01-01"' in theirs[case][0]


def python(store: review_state.ReviewStateStore, case: Case) -> tuple[bytes, str] | str:
    """The new file and the reply, or the code that Python raises."""
    store.path.unlink(missing_ok=True)
    if case.stored is not None:
        store.path.write_bytes(case.stored)
    asked = {**case.decision, "now": dt.datetime.fromisoformat(case.decision["now"])}
    try:
        reply = store.apply(asked.pop("review_id"), asked.pop("fingerprint"), **asked)
    except ValueError as error:
        return str(error).partition(":")[0]
    return store.path.read_bytes(), json.dumps(reply, ensure_ascii=False)


def difference(case: Case, theirs: tuple[bytes, str] | str, folder: Path) -> str | None:
    """What the engine made otherwise than Python, or none."""
    made, reply = folder / f"{case.name}.made", (folder / f"{case.name}.reply").read_text(encoding="utf-8")
    if case.refused is not None:
        name, code = case.refused
        held = theirs if isinstance(theirs, str) else None
        wanted = json.dumps({"refused": name})
        return None if (reply, held, made.exists()) == (wanted, code, False) else f"{case.name}: {reply}, Python {held}, wanted {case.refused}"
    if isinstance(theirs, str) or not made.exists():
        return f"{case.name}: the engine {reply}, Python {theirs if isinstance(theirs, str) else 'answers'}"
    if (ours := made.read_bytes()) != theirs[0]:
        at = next((n for n, (one, two) in enumerate(zip(ours, theirs[0], strict=False)) if one != two), min(len(ours), len(theirs[0])))
        return f"{case.name}: byte {at}: the engine {ours[max(at - 60, 0):at + 40]!r}, Python {theirs[0][max(at - 60, 0):at + 40]!r}"
    return None if reply == theirs[1] else f"{case.name}: the engine {reply}, Python {theirs[1]}"


@pytest.fixture(scope="module")
def binary(tmp_path_factory) -> str:
    if named := os.environ.get(planned.BINARY):
        return named
    target = os.environ.get("CARGO_TARGET_DIR") or str(tmp_path_factory.mktemp("cargo-target"))
    built = subprocess.run(  # noqa: S603
        ["cargo", "test", "--no-run", "--locked", "--message-format=json", "--manifest-path",  # noqa: S607
         str(HERE / "read-engine/Cargo.toml")],
        check=True, stdout=subprocess.PIPE, text=True, env={**os.environ, "CARGO_TARGET_DIR": target},
    )
    made = [json.loads(line) for line in built.stdout.splitlines()]
    return next(each["executable"] for each in made if each.get("executable") and each["profile"]["test"])


@pytest.mark.timeout(600)
def test_a_decision_writes_the_bytes_that_python_writes(binary, tmp_path, monkeypatch):
    """Catches a wrong byte in the new file or in the reply, a row that retention drops or keeps on one side alone, a
    call that the engine takes although Python refuses it, and a proof that compared nothing."""
    vault, folder = tmp_path / "vault", tmp_path / "cases"
    vault.mkdir()
    folder.mkdir()
    state_paths.ensure_vault_state_dir(vault)
    store = review_state.ReviewStateStore(vault)
    cases, theirs, limits = [*named(), *map(invented, range(RANDOM_CASES))], {}, []
    for place, changed in enumerate(LIMITS):
        with monkeypatch.context() as patch:
            for constant, value in changed.items():
                patch.setattr(review_state, constant, value)
            limits.append(rules())
            theirs.update({case.name: python(store, case) for case in cases if case.limits == place})
    # A second decision on a file that Python just wrote, as the next one of a vault is.
    for case in [case for case in cases if case.refused is None and case.limits == OWN]:
        again = Case(f"{case.name}_again", theirs[case.name][0], decide("reopen" if len(case.name) % 2 else "competing", why="deferred: \u00e9"))
        cases.append(again)
        theirs[again.name] = python(store, again)
    for case in cases:
        if case.stored is not None:
            (folder / f"{case.name}.state").write_bytes(case.stored)
    (folder / "cases.json").write_text(json.dumps([limits, [
        {"name": case.name, "rules": case.limits, "decision": case.decision} for case in cases]]), encoding="utf-8")
    subprocess.run([binary, "--exact", DRIVER, "--ignored", "--nocapture"], check=True,  # noqa: S603
                   env={**os.environ, "EVERMATTER_REVIEW_CASES": str(folder)})

    # The cases of a repeated scan are what their names say.
    assert is_kept("scan_not_repeated", theirs) and is_kept("scan_at_the_growth_limit", theirs)
    assert not is_kept("scan_after_a_day", theirs) and not is_kept("scan_after_growth", theirs)

    found = [text for case in cases if (text := difference(case, theirs[case.name], folder))]
    assert not found, f"{len(found)} of {len(cases)} differ:\n" + "\n".join(found[:20])
    compared = [case for case in cases if case.refused is None]
    dropped = sum(b'"compaction": {' in theirs[case.name][0] for case in compared)
    print(f"{len(compared)} decisions compared, {dropped} of them after retention dropped a row, {len(cases) - len(compared)} refusals")
    assert len(compared) >= RANDOM_CASES + 50
    assert dropped >= 100
    # The comparison sees one wrong byte.
    last = compared[-1]
    made = folder / f"{last.name}.made"
    whole = bytearray(made.read_bytes())
    whole[len(whole) // 2] ^= 1
    made.write_bytes(whole)
    assert "byte" in (difference(last, theirs[last.name], folder) or "")
