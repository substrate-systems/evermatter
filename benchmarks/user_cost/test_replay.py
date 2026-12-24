"""The replayer over a recording of a real service, with the real engine.

``PYTHONPATH=src:benchmarks:native:tests python -m pytest -p conftest benchmarks/user_cost/test_replay.py``
"""

from __future__ import annotations

import copy
import itertools
import json
import shutil
import sqlite3
import struct
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from user_cost import record, replay
from user_cost.test_record import Made, engine, lay_out, made  # noqa: F401 - a fixture

from evermatter import save_protocol

pytestmark = pytest.mark.timeout(600, method="signal")

STORE = "collections.sqlite"


@contextmanager
def playing(recording: Path, box: Any = None, *, is_open: bool = True) -> Iterator[replay.ReplayArm]:
    arm = replay.ReplayArm(recording, engine(), lay_out=lay_out)
    if not is_open:
        arm.gate = lambda _open, token=1: type(arm).gate(arm, False, token)  # type: ignore[method-assign]
    arm.start(box or record.Plain())
    try:
        yield arm
    finally:
        arm.stop()


def changed(made: Made, folder: Path, change: Callable[[list[dict[str, Any]]], Any]) -> Path:  # noqa: F811
    """A copy of the recording whose frames ``change`` was given to edit."""
    out = folder / "recording"
    shutil.copytree(made.out, out)
    lines = list(record.lines(out / record.FRAMES))
    change(lines)
    (out / record.FRAMES).write_text("".join(record.compact(line) + "\n" for line in lines), encoding="utf-8")
    return out


def by_kind(made: Made, **wanted: Any) -> dict[str, int]:  # noqa: F811
    """The last request of each kind that Rust served."""
    return {one["kind"]: one["n"] for one in made.lines(record.REQUESTS) if one["by"] == "rust"}


def ask(arm: replay.ReplayArm, made: Made, n: int) -> dict[str, Any]:  # noqa: F811
    return arm.ask(next(one for one in made.requests if one["n"] == n))


def of(lines: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    return [line for line in lines if line["n"] == n]


def test_each_kind_is_replayed_equal_and_what_python_served_is_named_with_its_reason(made):  # noqa: F811
    then = {one["n"]: one for one in made.lines(record.REQUESTS)}
    with playing(made.out) as arm:
        assert set(arm.processes()) == {"engine"}
        answers = {one["n"]: arm.ask(one) for one in made.requests}
        facts = arm.facts()
    for n, answer in answers.items():
        if then[n]["by"] == "rust":
            assert (answer["status"], answer["by"], answer["why"]) == ("ok", "rust", None), (n, then[n]["kind"], answer["why"])
            assert answer["reply"]
        else:
            assert answer == {"status": "refused", "by": None, "why": then[n]["why"], "reply": None}
    assert {then[n]["kind"] for n, one in answers.items() if one["status"] == "ok"} == {
        "page_read", "records_query", "search", "recall", "observation"}
    refused = {(then[n]["kind"], one["why"]) for n, one in answers.items() if one["status"] == "refused"}
    assert refused >= {("page_read", "name_unresolved"), ("note", "not_ported")}
    # The recorder said beforehand which fields the replay would have to write anew. Only a store that was filled again
    # can look the same by its stamp, so a count may be smaller, and no other field may be written.
    assert set(facts["rewritten"]) <= set(made.about["rewritten"])
    assert {"files.collections.sqlite", "gate.lock", "gate.state", "token"} <= set(facts["rewritten"])
    assert all(facts["rewritten"][name] <= made.about["rewritten"][name] for name in facts["rewritten"])
    assert set(facts["engine_ns"]) == {n for n, one in answers.items() if one["status"] == "ok"}
    assert facts["omitted"] == list(replay.OMITTED) and facts["engine_sha256"] == facts["recorded_engine_sha256"]


def test_the_engine_says_what_its_page_vectors_take(made):  # noqa: F811
    """Without it one row of the first question has no number, in any measurement."""
    with playing(made.out) as arm:
        found = arm.vectors()
    # The invented vault has no encoder, so its vectors take nothing. A real answer names what the engine does hold.
    assert found["held"] == found["engine"]["page_vectors"]["bytes"] == 0
    assert found["engine"]["page_words"]["state"] == "ready" and found["engine"]["page_words"]["bytes"] > 0


def test_a_changed_letter_a_lost_frame_and_a_lost_answer_each_fail_their_request(made, tmp_path):  # noqa: F811
    kinds = by_kind(made)
    recall = next(line["n"] for line in made.lines(record.FRAMES) if line["n"] and line["frame"]["op"] == "recall" and line["answers"])

    def change(lines: list[dict[str, Any]]) -> None:
        read = of(lines, kinds["page_read"])[-1]
        text = record.compact(read["reply"]["reply"])
        assert "thumb" in text
        read["reply"]["reply"] = json.loads(text.replace("thumb", "thumq", 1))
        lines.remove(of(lines, kinds["records_query"])[-1])
        assert len(of(lines, kinds["observation"])) > 1
        lines.remove(of(lines, kinds["observation"])[0])
        of(lines, recall)[-1]["answers"].clear()

    with playing(changed(made, tmp_path, change)) as arm:
        assert ask(arm, made, kinds["page_read"])["why"].startswith("differs at $.reply")
        assert ask(arm, made, kinds["records_query"])["why"] == "no_frame"
        assert ask(arm, made, kinds["observation"])["why"] == "a_frame_is_missing"
        lost = ask(arm, made, recall)
        assert (lost["status"], lost["by"], lost["reply"]) == ("failed", None, None) and lost["why"] == "the engine asked 'due_rows', which has no recorded answer"
        assert ask(arm, made, kinds["search"])["status"] == "ok"


def test_the_engines_questions_get_the_recorded_answers(made, tmp_path):  # noqa: F811
    """Another answer gives another recall, so the replay asks the engine and does not only repeat what it was told."""
    recall = next(line["n"] for line in made.lines(record.FRAMES) if line["n"] and line["frame"]["op"] == "recall" and line["answers"])

    def change(lines: list[dict[str, Any]]) -> None:
        for told in of(lines, recall)[-1]["answers"]:
            told["answer"]["covers"] = None

    with playing(made.out) as arm:
        assert ask(arm, made, recall)["status"] == "ok"
    with playing(changed(made, tmp_path, change)) as arm:
        assert ask(arm, made, recall) == {"status": "failed", "by": None, "why": "due_state_behind", "reply": None}


def test_a_gate_that_stays_closed_makes_every_request_fail(made):  # noqa: F811
    served = [one["n"] for one in made.lines(record.REQUESTS) if one["by"] == "rust"]
    assert len(served) > 5
    with playing(made.out, is_open=False) as arm:
        answers = {n: ask(arm, made, n) for n in served}
    assert {one["status"] for one in answers.values()} == {"failed"}, answers
    assert all(one["why"] and one["by"] is None for one in answers.values())


def test_two_replays_after_two_restores_give_the_same_in_any_order_and_from_several_threads(made):  # noqa: F811
    with playing(made.out) as arm:
        first = {one["n"]: arm.ask(one) for one in made.requests}
    with playing(made.out) as arm, ThreadPoolExecutor(4) as threads:
        backwards = [one["n"] for one in reversed(made.requests)]
        second = dict(zip(backwards, threads.map(lambda n: ask(arm, made, n), backwards), strict=True))
    assert Counter(one["status"] for one in first.values())["ok"] > 5
    for n, one in first.items():
        other = second[n]
        assert (one["status"], one["why"]) == (other["status"], other["why"]), n
        assert replay.first_difference(replay.comparable({"reply": one["reply"]}), replay.comparable({"reply": other["reply"]})) is None


def test_a_later_request_that_comes_first_does_not_take_the_store_from_an_earlier_one(made):  # noqa: F811
    """Four callers send at one moment. When the store changed between two of their requests, the threads decide which of
    them comes first, and a store that goes back makes the run worthless."""
    served = [one for one in made.lines(record.REQUESTS) if one["by"] == "rust"]
    late = served[-1]
    early = [one for one in served if one["phase"] == late["phase"] and one["state"] < late["state"]]
    assert early
    with playing(made.out) as arm, ThreadPoolExecutor(1 + len(early)) as threads:
        first = threads.submit(ask, arm, made, late["n"])
        time.sleep(0.3)
        others = [threads.submit(ask, arm, made, one["n"]) for one in early]
        assert {one.result()["status"] for one in (first, *others)} == {"ok"}
        assert arm.facts()["went_back"] == 0


def test_each_save_leaves_the_recorded_store_and_two_in_a_row_do_not_hinder_each_other(made, tmp_path):  # noqa: F811
    saves = [one["n"] for one in made.requests if one["kind"] == "observation"]
    assert len(saves) == 2

    def change(lines: list[dict[str, Any]]) -> None:
        left = of(lines, saves[0])[-1]["left"]
        fresh = tmp_path / "left.sqlite"
        record.unfold(made.out / record.BLOBS, left[STORE], fresh)
        with closing(sqlite3.connect(fresh)) as link:
            assert link.execute("UPDATE store_pages SET sha256 = 'another' WHERE path LIKE '%log.md'").rowcount == 1
            link.commit()
        left[STORE] = record.Blobs(tmp_path / "recording" / record.BLOBS).keep_store(fresh)

    with playing(made.out) as arm:
        for n in (*saves, *saves, *reversed(saves)):
            answer = ask(arm, made, n)
            assert answer["status"] == "ok", answer["why"]
        assert arm.facts()["restores"] >= 5  # the first save can meet the store that `start` restored
    with playing(changed(made, tmp_path, change)) as arm:
        assert ask(arm, made, saves[0])["why"].startswith("the store differs at store_pages.sha256")
        assert ask(arm, made, saves[1])["status"] == "ok"


def test_a_restore_writes_only_the_pages_that_differ_and_a_step_back_gives_a_new_schema_number(made):  # noqa: F811
    blobs = made.out / record.BLOBS

    def number(arm: replay.ReplayArm) -> int:
        with closing(sqlite3.connect(f"{(arm.store / STORE).as_uri()}?mode=ro", uri=True)) as link:
            return link.execute("PRAGMA schema_version").fetchone()[0]

    def differ(one: str, other: str) -> int:
        """How many pages of ``other`` have another content than in ``one``: a content has one place."""
        places = [[at for (at,) in struct.iter_unpack("<I", (blobs / name).read_bytes())] for name in (one, other)]
        return sum(before != after for before, after in itertools.zip_longest(*places) if after is not None)

    with playing(made.out) as arm:
        first, wrote = number(arm), 0
        for state in range(1, len(arm.states)):
            before, now = (arm.states[one]["store"] for one in (state - 1, state))
            expected = sum(differ(before[name], now[name]) for name in now)
            count = arm.facts()["pages_written"]
            with arm._at_state(state, None):  # noqa: SLF001
                assert arm.facts()["pages_written"] - count == expected
                for name in now:
                    whole = record.unfold(blobs, now[name], arm.runtime / "whole").read_bytes()
                    assert (arm.store / name).read_bytes() == whole, name
                assert number(arm) == first
            wrote += expected
        assert wrote > 0 == arm.facts()["went_back"]
        with arm._at_state(0, None):  # noqa: SLF001
            assert number(arm) == first + replay.STEP_BACK and arm.facts()["went_back"] == 1
            assert arm.health(), "a run whose engine loaded twice would count"
        assert ask(arm, made, by_kind(made)["recall"])["status"] == "ok"


def test_a_store_file_can_get_smaller_and_one_that_is_open_is_left_alone(tmp_path):
    source, target = tmp_path / "source.sqlite", tmp_path / STORE
    blobs = record.Blobs(tmp_path / record.BLOBS)
    blobs.folder.mkdir()
    with closing(sqlite3.connect(source)) as link:
        link.execute("PRAGMA journal_mode = WAL")
        link.execute("CREATE TABLE planes(name)")
        kept = []
        for change in ("INSERT INTO planes VALUES (randomblob(90000))", "DELETE FROM planes"):
            link.execute(change)
            link.commit()
            link.execute("VACUUM")
            record.copy_store(source, blobs.fresh())
            kept.append(blobs.keep_store(blobs.folder / "fresh"))
    large, small = kept
    for name in (large, small):
        replay.put_store(blobs.folder, name, target)
        assert record.sha256(target) == name
    assert target.stat().st_size < 9000
    with closing(sqlite3.connect(target)) as reader:
        reader.execute("SELECT count(*) FROM planes").fetchall()
        with pytest.raises(replay.Differs, match="collections.sqlite is still open"):
            replay.put_store(blobs.folder, large, target)


def test_a_read_whose_store_moved_under_it_may_have_met_the_state_before_or_after(made, tmp_path):  # noqa: F811
    after_a_save = next(one for one in reversed(made.lines(record.REQUESTS)) if one["kind"] == "page_read" and one["by"] == "rust")
    assert after_a_save["state"] > 0
    for moved, status in ((True, "ok"), (False, "failed")):
        recording = changed(made, tmp_path / status, lambda lines: None)
        told = [{**one, "state": one["state"] - 1, "moved": moved} if one["n"] == after_a_save["n"] else one
                for one in made.lines(record.REQUESTS)]
        (recording / record.REQUESTS).write_text("".join(record.compact(one) + "\n" for one in told), encoding="utf-8")
        with playing(recording) as arm:
            assert ask(arm, made, after_a_save["n"])["status"] == status


def test_a_save_whose_store_was_not_kept_is_refused(made, tmp_path):  # noqa: F811
    n = by_kind(made)["observation"]
    recording = changed(made, tmp_path, lambda lines: [line.update(store=None) for line in of(lines, n)])
    with playing(recording) as arm:
        assert ask(arm, made, n) == {"status": "refused", "by": None, "why": replay.NOT_REPLAYED, "reply": None}


#: The engine's clock of the day runs ahead. Its boot clock, by which a lease ends, does not.
AHEAD = """
#define _GNU_SOURCE
#include <dlfcn.h>
#include <sys/time.h>
#include <time.h>
#define SECONDS (40L * 86400)
int clock_gettime(clockid_t which, struct timespec *at) {
    int (*real)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    int told = real(which, at);
    if (which == CLOCK_REALTIME || which == CLOCK_REALTIME_COARSE) at->tv_sec += SECONDS;
    return told;
}
int gettimeofday(struct timeval *at, void *zone) {
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    at->tv_sec = now.tv_sec;
    at->tv_usec = now.tv_nsec / 1000;
    return 0;
}
time_t time(time_t *at) {
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    if (at) *at = now.tv_sec;
    return now.tv_sec;
}
"""


@pytest.mark.skipif(shutil.which("cc") is None, reason="no C compiler for the engine's clock")
def test_a_replay_forty_days_later_gives_the_same(made, tmp_path, monkeypatch):  # noqa: F811
    (tmp_path / "ahead.c").write_text(AHEAD)
    ahead = tmp_path / "ahead.so"
    subprocess.run(["cc", "-shared", "-fPIC", "-o", ahead, tmp_path / "ahead.c", "-ldl"], check=True)
    box = SimpleNamespace(popen=lambda command, env, **more: subprocess.Popen(command, env={**env, "LD_PRELOAD": str(ahead)}, **more))
    today, days = save_protocol.new_token, 40 * 86_400_000 << 80
    monkeypatch.setattr(save_protocol, "new_token", lambda: f"{int(today(), 16) + days:032x}")
    with playing(made.out, box) as arm:
        for one in made.requests:
            answer = arm.ask(one)
            assert answer["status"] in ("ok", "refused"), (one["n"], one["kind"], answer["why"])
            if one["kind"] == "observation":
                with closing(sqlite3.connect(arm.store / STORE)) as link:
                    at = link.execute("SELECT max(at) FROM store_audit").fetchone()[0]
                assert at > time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 39 * 86_400)), "the clock ran as ever"


# -- the parts, without an engine ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("one", "other", "path"), [
    ({"a": [1, {"b": "x"}]}, {"a": [1, {"b": "x"}]}, None),
    ({"a": [1, {"b": "x"}]}, {"a": [1, {"b": "y"}]}, "$.a[1].b"),
    ({"a": 1}, {"a": 1.0}, "$.a"),
    ({"a": 1}, {"a": True}, "$.a"),
    ({"a": None}, {}, "$.a"),
    ({}, {"a": None}, "$.a"),
    ({"a": [1]}, {"a": [1, 2]}, "$.a[1]"),
    ({"a": 1, "b": 2}, {"b": 2, "a": 1}, "$ (the order of its keys)"),
])
def test_the_first_difference_has_a_path(one, other, path):
    assert replay.first_difference(one, other) == path


def test_only_the_named_fields_of_a_frame_change(made, tmp_path):  # noqa: F811
    vault = Path(made.about["vault"])
    if not vault.exists():
        lay_out(made.folder, "store", record.PLACE)
    seen = set()
    for line in made.lines(record.FRAMES):
        if line["n"] is None:
            continue
        frame = line["frame"]
        before = copy.deepcopy(frame)
        found, names = replay.rewritten(frame, vault, tmp_path, "f" * 32)
        assert frame == before, "the recorded frame itself was changed"
        seen |= set(names)
        for path in replay.FIELDS.values():
            for side in (found, before):
                if (holder := replay._at(side, path[:-1])) and path[-1] in holder:  # noqa: SLF001
                    holder[path[-1]] = None
        assert replay.first_difference(found, before) is None
    assert {"gate.lock", "gate.state", "token"} <= seen
    old = str(Path(frame["store"]["gate"]["lock"]).parent)
    with pytest.raises(replay.Differs, match=r"\$\.args\.folder names the folder of the service"):
        replay.rewritten({**frame, "args": {"folder": f"{old}/other"}}, vault, tmp_path)


def stores(folder: Path, *second: str) -> tuple[Path, Path]:
    made_files = folder / "one.sqlite", folder / "two.sqlite"
    for file, more in zip(made_files, ((), second), strict=True):
        with closing(sqlite3.connect(file)) as link:
            link.executescript(
                "CREATE TABLE store_pages(path TEXT PRIMARY KEY, body BLOB, mtime_ns INTEGER);"
                "CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT);"
                f"INSERT INTO store_pages VALUES ('Saw.md', 'Cut', {len(more)});"
                f"INSERT INTO store_meta VALUES ('revision_token', '{file.name}'), ('core.result.{'b' if more else 'a'}', 'x');"
                + ";".join(more))
    return made_files


@pytest.mark.parametrize(("change", "found"), [
    ("SELECT 1", None),
    ("UPDATE store_pages SET body = 'Cat'", "store_pages.body of ('Saw.md',)"),
    ("UPDATE store_meta SET value = 'y' WHERE key LIKE 'core%'", "store_meta.value of ('core.result.TOKEN',)"),
    ("INSERT INTO store_pages VALUES ('Vice.md', 'Hold', 1)", "store_pages: only the replay has the row ('Vice.md',)"),
    ("DELETE FROM store_pages", "store_pages: only the recording has the row ('Saw.md',)"),
    ("CREATE TABLE odd(a)", "odd: only one store has this table"),
])
def test_two_stores_differ_in_nothing_but_times_draws_and_the_token(tmp_path, change, found):
    one, two = stores(tmp_path, change)
    assert replay.store_difference(one, two, "result.a", "result.b") == (found and found.replace("result.TOKEN", "TOKEN"))


def test_two_stores_without_a_table_are_not_equal(tmp_path):
    files = tmp_path / "one.sqlite", tmp_path / "two.sqlite"
    for file in files:
        sqlite3.connect(file).close()
    assert replay.store_difference(*files, "a", "b") == "no table at all"


def test_what_the_arm_leaves_out_is_named_once_each():
    parts = [one["part"] for one in replay.OMITTED]
    assert len(parts) == len(set(parts)) > 5 and all(one["what"] for one in replay.OMITTED)
