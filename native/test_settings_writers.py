"""The Rust core changes the settings files as Python does, beside Python's writers of the same files.

Two vaults get the same calls of `memory_settings` and `configure_memory`. In one of them each change goes to the engine's
test binary first, as `save_settings` sends it, and in the other Python makes it. Then every file, its rights, the rows of
the vocabulary index and the reply have to be the same. Other tests have both programs write one file at once, end the
engine at each point of a change, lose its answer, or plant a fault that the comparison has to see.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_settings_writers.py``. It builds the
engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import itertools
import json
import os
import random
import stat
import subprocess
import sys
import threading
import time
import types
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from filelock import FileLock
from test_review_state_parity import binary  # noqa: F401

from evermatter import (
    commands,
    deferred_index,
    envelope,
    held_fs,
    memory_settings,
    metrics,
    mode,
    owner_state_files,
    prominence,
    prominence_preferences,
    read_gate,
    reporting_detail,
    review_state,
    save_protocol,
    save_route,
    save_settings,
    state_paths,
    time_zone_setting,
    vocabulary_review_index,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import RequestPrincipal, request_scope
from evermatter.init import init_vault
from evermatter.vocabulary_notifications import PROJECTION_FAMILIES

#: Without the plugin `conftest` there is no such fixture, and no test then writes in the state folder of this account.
pytestmark = [pytest.mark.usefixtures("_isolate_state_root", "fixed"), pytest.mark.timeout(600),
              pytest.mark.skipif(sys.platform != "linux", reason="the engine takes these locks on Linux only")]

DRIVER = "settings::tests::answer_the_frames"
FRAMES, ANSWERS = "EVERMATTER_SETTING_FRAMES", "EVERMATTER_SETTING_ANSWERS"
PERSON = RequestPrincipal("principal:alice", surface="mcp")
CONTEXTS = prominence.CONTEXTS
#: The name in the count of each kind of change.
OPERATIONS = ("involvement", "time_zone", "reporting_detail", "permission", "notice")
ZONES = ["Europe/Tallinn", "America/New_York", "UTC"]
FAMILY, OTHER_FAMILY = sorted(PROJECTION_FAMILIES)[0], review_state.EPISODE_BACKLOG


# --- the two sides ------------------------------------------------------------------------------


class Core:
    """A route whose client gives each frame to the engine's test binary."""

    def __init__(self, program: str, folder: Path) -> None:
        self.program, self.folder, self.numbers = program, folder, itertools.count()
        self.client, self.said = self, []
        #: What the engine gets and what the caller hears: the change, and the answer.
        self.sent: Callable[[dict[str, Any]], dict[str, Any]] = lambda change: change
        self.heard_back: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] = lambda change, answer: answer
        self.at: tuple[str, str] | None = None
        self.stopped: Callable[[], None] = lambda: None
        self.budget = 1.0

    def is_silent(self) -> bool:
        return False

    def heard(self, reason: str | None) -> None:
        self.said.append(reason)

    def setting(self, change: dict[str, Any], *, budget_ms: int) -> dict[str, Any]:
        assert budget_ms == save_settings.BUDGET_MS
        change = self.sent(json.loads(json.dumps(change)))
        answers = self.answers({"id": "s1", "op": "setting", "until_ns": int((read_gate.boot_clock() + self.budget) * 1e9), "change": change})
        if answers:
            assert (answers[0].pop("id"), answers[0].pop("op")) == ("s1", "setting")
        return self.heard_back(change, answers[0] if answers else {"status": save_protocol.UNSETTLED, "reason": "engine_exit"})

    def answers(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        given = self.folder / f"frames-{next(self.numbers)}.json"
        given.write_text(json.dumps({"frames": [frame], "at": self.at}), encoding="utf-8")
        reader, writer = os.pipe()
        found = []
        with subprocess.Popen(  # noqa: S603
                [self.program, "--exact", DRIVER, "--ignored", "--nocapture"], pass_fds=(writer,), stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, env={**os.environ, FRAMES: str(given), ANSWERS: str(writer)}) as process:
            os.close(writer)
            with os.fdopen(reader) as lines:
                for line in lines:
                    if (said := json.loads(line)) == "stopped":
                        self.stopped()
                        assert process.stdin
                        process.stdin.write(b"\n")
                        process.stdin.flush()
                    else:
                        found.append(said)
        given.unlink()
        return found


class Twin:
    """A vault, with the settings of its person and a machine's config of its own."""

    def __init__(self, folder: Path, core: Core | None = None) -> None:
        folder.mkdir()
        self.core, self.vault, self.config = core, folder / "vault", folder / "machine.json"
        init_vault(self.vault)
        state_paths.ensure_vault_state_dir(self.vault)
        self.store = review_state.ReviewStateStore(self.vault)
        self.state = state_paths.vault_state_dir(self.vault)
        with contextlib.closing(deferred_index._connect(self.vault, create=True)) as conn, conn:
            vocabulary_review_index._ensure_schema(conn)

    @contextlib.contextmanager
    def here(self, command: str = "memory_settings") -> Iterator[None]:
        with pytest.MonkeyPatch.context() as patch, request_scope(PERSON), contextlib.ExitStack() as stack:
            patch.setenv("EVERMATTER_CONFIG_PATH", str(self.config))
            if self.core is not None:
                patch.setattr(save_route, "_route", lambda root: self.core)
                stack.enter_context(save_settings.serving(command, self.vault))
            stack.enter_context(prominence.request_scope(self.vault))  # as each call of a service has it
            yield

    def call(self, command: str, **given: Any) -> Any:
        """The reply, or the code and the text of the refusal."""
        with self.here(command):
            try:
                if command == "memory_settings":
                    return memory_settings.op_memory_settings(self.vault, **given)
                if given["action"] != "inspect":
                    given = {"expected_revision": prominence_preferences.inspect(self.vault)["revision"], **given}
                return commands.op_configure_memory(self.vault, **given)
            except OpError as error:
                return {"refused": error.code, "text": str(error)}

    def files(self) -> dict[str, tuple[int, bytes]]:
        """Each file beside the store with its rights, and one name for the vault in both. What a killed process leaves is
        no setting."""
        found = [self.config, *(each for each in self.state.rglob("*") if each.is_file())]
        return {os.path.relpath(each, self.vault.parent if each == self.config else self.state):
                (stat.S_IMODE(each.stat().st_mode), each.read_bytes().replace(self.state.name.encode(), b"this vault"))
                for each in found if each.exists() and not _is_staged(each) and ".sqlite" not in each.name}

    def rows(self) -> dict[str, Any]:
        """The vocabulary index without the numbers of its files, and whether it describes the state of now."""
        with contextlib.closing(deferred_index._connect(self.vault, create=True)) as conn, conn:
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'vocabulary_review%' AND name NOT LIKE '%_meta'")]
            return {"is_fresh": vocabulary_review_index._fresh(conn, self.store.path),
                    **{table: sorted(map(repr, map(tuple, conn.execute(f"SELECT * FROM {table}")))) for table in tables}}  # noqa: S608 -- its own tables

    def all(self) -> dict[str, Any]:
        return {"files": self.files(), "rows": self.rows()}

    def leftovers(self) -> list[Path]:
        return [each for each in (*self.state.rglob("*"), *self.vault.parent.iterdir()) if _is_staged(each)]


def _is_staged(file: Path) -> bool:
    return file.name.endswith(".tmp") or held_fs.is_publish_temporary(file.name)


@pytest.fixture
def fixed(monkeypatch):
    """One clock and one line of numbers for both sides, which `step` sets before a call."""
    memory_settings._SHOWN.clear()
    metrics.reset()
    for name in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    now = {"step": 0}
    for name in ("set_disposition", "remove_disposition"):
        real = getattr(review_state.ReviewStateStore, name)

        def at_the_step(self, *args, _real=real, **more):
            return _real(self, *args, **{"now": dt.datetime(2026, 7, 10, 12, tzinfo=dt.UTC) + dt.timedelta(minutes=now["step"]), **more})

        monkeypatch.setattr(review_state.ReviewStateStore, name, functools.wraps(real)(at_the_step))
    monkeypatch.setattr(prominence_preferences, "uuid", types.SimpleNamespace(
        UUID=uuid.UUID, uuid4=lambda: uuid.UUID(int=(4 << 76) + (2 << 62) + now["step"])))
    yield now
    memory_settings._SHOWN.clear()


@pytest.fixture
def twins(binary, tmp_path) -> tuple[Twin, Twin]:  # noqa: F811
    """The one whose changes go to the core, and the one whose changes Python makes."""
    return Twin(tmp_path / "ours", Core(binary, tmp_path)), Twin(tmp_path / "theirs")


def both(twins: tuple[Twin, Twin], now: dict[str, int], command: str, **given: Any) -> Any:
    """One call on both sides, which answer alike and hold the same after it."""
    now["step"] += 1
    ours, theirs = (twin.call(command, **given) for twin in twins)
    assert json.dumps(ours, default=str) == json.dumps(theirs, default=str), (command, given)
    assert twins[0].all() == twins[1].all(), (command, given)
    return ours


def counted(metric: str, label: str) -> Counter[tuple[str, str]]:
    """How often each operation was counted with each value of the label."""
    found: Counter[tuple[str, str]] = Counter()
    for entry in metrics.snapshot()["counters"]:
        if entry["name"] == metric and label in entry["labels"]:
            found[entry["labels"]["operation"], entry["labels"][label]] += entry["value"]
    return found


def read_back() -> Counter[str]:
    found: Counter[str] = Counter()
    for (_, what), count in counted(save_route.READ_BACK_METRIC, "found").items():
        found[what] += count
    return found


#: A call for each kind of change, after which the file is there, and one that takes the setting away again.
KINDS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "involvement": ({"change": {"involvement": "light"}, "context": CONTEXTS[0]}, {"reset": ["involvement"], "context": CONTEXTS[0]}),
    "time_zone": ({"change": {"time_zone": ZONES[0]}}, {"reset": ["time_zone"]}),
    "reporting_detail": ({"change": {"reporting_detail": "technical"}}, {"reset": ["reporting_detail"]}),
    "permission": ({"change": {"link_suggestions": "off"}}, {"reset": ["link_suggestions"]}),
    "notice": ({"change": {"notices": {FAMILY: "quiet"}}, "why": "noise: too many"}, {"reset": ["notices"]}),
}


def prepared(*twins: Twin) -> None:
    """A config that Python wrote, since the core leaves the first one to Python."""
    for twin in twins:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("EVERMATTER_CONFIG_PATH", str(twin.config))
            with mode.changed_config() as data:
                data.update(schema=1, other={"kept": ["as it is", 1.5, None]})


def file_of(twin: Twin, kind: str) -> Path:
    if kind == "permission":
        return twin.config
    if kind == "notice":
        return twin.store.path
    folder = {"involvement": prominence_preferences._DIRECTORY, "time_zone": time_zone_setting._DIRECTORY,
              "reporting_detail": reporting_detail._DIRECTORY}[kind]
    with request_scope(PERSON):
        return owner_state_files.path(twin.vault, folder, owner_state_files.identity(), unavailable="no folder", create=True)


def content(file: Path) -> bytes | None:
    return file.read_bytes() if file.exists() else None


# --- the same as Python -------------------------------------------------------------------------


def test_each_setting_is_changed_and_taken_away_as_in_python(twins, fixed):
    """Catches another byte, right, row or reply, and a kind of change that the core never makes."""
    prepared(*twins)
    for change, reset in KINDS.values():
        for given in (change, reset, change):
            both(twins, fixed, "memory_settings", **given)
    for action in ({"action": "set", "prominence": "maximal"}, {"action": "set", "prominence": "off", "context": CONTEXTS[1]},
                   {"action": "clear", "context": CONTEXTS[1]}, {"action": "clear", "context": CONTEXTS[1]}, {"action": "inspect"}):
        both(twins, fixed, "configure_memory", **action)
    made = counted(save_route.SAVES_METRIC, "by")
    assert {operation: made[operation, "core"] for operation in OPERATIONS} == {
        "involvement": 6, "time_zone": 3, "reporting_detail": 3, "permission": 3, "notice": 3}
    assert set(read_back()) == {save_settings.EQUAL}
    assert not twins[0].leftovers()


def drawn(draw: random.Random) -> tuple[str, dict[str, Any]]:
    """One call: some settings changed or reset at once, now and then a wrong or an unchanged one."""
    levels, context = [*memory_settings.INVOLVEMENT_MEANING], draw.choice([None, *CONTEXTS])
    if draw.random() < 0.25:
        if draw.random() < 0.3:
            return "configure_memory", {"action": "clear", "context": context or CONTEXTS[0]}
        return "configure_memory", {"action": "set", "prominence": draw.choice(levels), "context": context}
    values: dict[str, Callable[[], Any]] = {
        "involvement": lambda: draw.choice(levels),
        "notices": lambda: {family: draw.choice([*memory_settings.NOTICE_MEANING])
                            for family in draw.sample(sorted(review_state.registered_families()), draw.randint(1, 3))},
        "time_zone": lambda: draw.choice([*ZONES, "Nowhere/Land"]),
        "reporting_detail": lambda: draw.choice([*reporting_detail.CHOICES]),
        **{name: functools.partial(draw.choice, [*envelope.RANGES[kind]]) for name, (kind, _) in memory_settings._ENVELOPE_SETTINGS.items()},
    }
    names = draw.sample([*values], draw.choice([1, 1, 2, 3]))
    if draw.random() < 0.3:
        return "memory_settings", {"reset": names, "context": context or CONTEXTS[1]}
    why = draw.choice([None, "noise: too many of these", "the person said 'enough' ä", "wrong-target: not mine"])
    return "memory_settings", {"change": {name: values[name]() for name in names}, "context": context, "why": why}


@pytest.mark.parametrize("seed", range(4))
def test_drawn_calls_leave_what_python_leaves(twins, fixed, seed):
    draw = random.Random(seed)  # noqa: S311 -- invented cases, no secret
    prepared(*twins)
    refused = 0
    for _ in range(60):
        command, given = drawn(draw)
        refused += "refused" in both(twins, fixed, command, **given)
    # A call that Python refuses for its second setting.
    assert "refused" in both(twins, fixed, "memory_settings", change={"reporting_detail": "technical", "time_zone": "Nowhere/Land"})
    made = counted(save_route.SAVES_METRIC, "by")
    print(f"{refused} refused,", sorted(made.items()), sorted(counted(save_route.SAVES_METRIC, "reason").items()))
    assert all(made[operation, "core"] >= 3 for operation in OPERATIONS)
    assert set(read_back()) == {save_settings.EQUAL}
    assert refused < 30


@pytest.mark.parametrize(("text", "by"), [
    ('{"envelope": {"link_acceptance": "off"},\n  "other": 1}\n', {"spelling": 1}),
    ('{\n  "schema": 1,\n  "n": 123456789012345678901234567890\n}', {"spelling": 1}),
    ('{"other": 1, "other": 2}', {}),  # Python refuses the call
    ('{\n  "other": 1.5e-07,\n  "envelope": {\n    "link_acceptance": "off"\n  },\n  "schema": 1\n}', {"core": 1}),
], ids=["by hand", "a large number", "a repeated name", "an order of its own"])
def test_a_config_that_python_would_spell_otherwise_is_left_to_python(twins, fixed, text, by):
    """Catches a rewrite of the person's own file that is not the rewrite of Python."""
    for twin in twins:
        twin.config.write_text(text, encoding="utf-8")
    both(twins, fixed, "memory_settings", change={"structure_suggestions": "off"})
    made, left = counted(save_route.SAVES_METRIC, "by"), counted(save_route.SAVES_METRIC, "reason")
    assert {"core": made["permission", "core"]} | {reason: count for (_, reason), count in left.items()} == {"core": 0, **by}


def test_an_early_record_of_one_level_is_brought_up_by_python(twins, fixed):
    early = json.dumps({"schema": 1, "prominence": "light", "change_id": str(uuid.UUID(int=(4 << 76) + (2 << 62)))}, separators=(",", ":"))
    for twin in twins:
        file_of(twin, "involvement").write_text(early, encoding="utf-8")
    both(twins, fixed, "configure_memory", action="set", prominence="off")
    assert counted(save_route.SAVES_METRIC, "reason") == {("involvement", "spelling"): 1}


def test_the_vocabulary_index_follows_the_core_s_change(twins, fixed):
    """Catches an index that goes on warming after the core's change, or that holds the earlier choice."""
    for action in ("quiet", "normal", "off"):
        both(twins, fixed, "memory_settings", change={"notices": {FAMILY: action}})
        assert twins[0].rows()["is_fresh"]
    assert counted(save_route.SAVES_METRIC, "by")["notice", "core"] == 3


# --- two writers of one file --------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_python_and_the_core_keep_each_other_out(twins, fixed, kind):
    """Catches a lock that only one of them takes: each finds the other's change whole, before or after its own."""
    ours, _ = twins
    prepared(ours)
    change, _reset = KINDS[kind]
    file, began = file_of(ours, kind), threading.Event()
    before = content(file)
    lock = {"notice": lambda: ours.store.locked(), "permission": lambda: FileLock(file.with_name(f".{file.name}.lock"))}.get(
        kind, lambda: FileLock(file.parent / ".lock"))

    def waits() -> None:
        began.set()
        with lock():
            seen.append(content(file))

    seen: list[bytes | None] = []
    threads: list[threading.Thread] = []

    def stopped() -> None:
        thread = threading.Thread(target=waits)
        thread.start()
        threads.append(thread)
        assert began.wait(10)
        time.sleep(0.3)
        assert not seen, "Python came in while the core held the lock"

    ours.core.at, ours.core.stopped = ("stop", "staged"), stopped
    ours.core.budget = 30.0
    assert "refused" not in ours.call("memory_settings", **change)
    threads[0].join(30)
    assert seen and seen[0] not in (None, before)
    ours.core.at, ours.core.budget = None, 0.3
    now = content(file)
    with lock():
        frame_answers = []
        ours.core.heard_back = lambda change, answer: frame_answers.append(answer) or answer

        def asks() -> None:
            with ours.here():
                sent = {"kind": "single", "place": save_settings.place(file, file.parent / ".lock"), "name": kind, "value": "x", "is_compact": True}
                if kind == "permission":
                    sent = {"kind": "permission", "place": save_settings.place(*mode.config_place()), "expected": save_settings.digest(now),
                            "class": "link_acceptance", "value": "advisory"}
                elif kind == "notice":
                    sent = {"kind": "notice", "place": save_settings.review_place(ours.store), "rules": save_settings.review_rules(),
                            "expected": save_settings.digest(now), "asked": {"family": FAMILY, "now": "2026-07-11T00:00:00+00:00", "choice": None}}
                assert save_settings.ask(sent) is None

        thread = threading.Thread(target=asks)
        thread.start()
        thread.join(30)
        assert [answer["reason"] for answer in frame_answers] == ["state_busy" if kind == "notice" else "busy"]
        assert content(file) == now


def at_once(*writers: Callable[[], None]) -> None:
    """Run the writers side by side, and raise what one of them raises."""
    failed: list[BaseException] = []

    def run(writer: Callable[[], None]) -> None:
        try:
            with request_scope(PERSON):
                writer()
        except BaseException as error:  # noqa: BLE001 -- raised below, in the test's own thread
            failed.append(error)

    threads = [threading.Thread(target=run, args=(writer,)) for writer in writers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(300)
    if failed:
        raise failed[0]


def patiently(change: Callable[[], Any]) -> Any:
    """A caller that looks again and asks again, as the refusals tell it to."""
    while True:
        try:
            return change()
        except mode.ConfigBusy:
            pass
        except OpError as error:
            assert error.code in ("PREFERENCE_CONFLICT", "MUTATION_BUSY"), error


@pytest.mark.parametrize("kind", ["involvement", "permission", "notice"])
def test_no_change_is_lost_while_both_programs_write_one_file(twins, fixed, monkeypatch, kind):
    """Catches a writer that puts back what the other one had replaced."""
    ours, _ = twins
    prepared(ours)
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(ours.config))
    monkeypatch.setattr(save_route, "_route", lambda root: ours.core)
    monkeypatch.setattr(prominence_preferences, "uuid", uuid)
    each, turns, is_over = 60, [], threading.Event()

    if kind == "involvement":
        def change(context: str, value: str) -> None:
            patiently(lambda: prominence_preferences.set_preference(
                ours.vault, value, prominence_preferences.inspect(ours.vault)["revision"], context=context))

        def held(context: str) -> str | None:
            return prominence_preferences.inspect(ours.vault)["contexts"].get(context)

        names, values = CONTEXTS, ("light", "off")
    elif kind == "permission":
        def change(name: str, value: str) -> None:
            patiently(lambda: envelope.set_disposition(name, value))

        def held(name: str) -> str | None:
            return json.loads(ours.config.read_bytes())["envelope"].get(name)

        names, values = ("link_acceptance", "structural_suggestions"), ("advisory", "off")
    else:
        def change(family: str, value: str) -> None:
            patiently(lambda: ours.store.set_disposition(family, value, why="too_frequent: both"))

        def held(family: str) -> str | None:
            return ours.store.load()["dispositions"].get(family, {}).get("disposition")

        names, values = (FAMILY, OTHER_FAMILY), ("quiet", "off")

    def by_the_core() -> None:
        try:
            with save_settings.serving("memory_settings", ours.vault):
                for number in range(each):
                    change(names[0], values[number % 2])
                    turns.append("core")
                    assert held(names[0]) == values[number % 2], "the core's change is gone"
        finally:
            is_over.set()

    def by_python() -> None:
        """Change at once after the core's writer, or let some of its changes pass first, so that changes meet and the core makes
        some, however fast the machine is."""
        draw = random.Random(20270101)  # noqa: S311 -- no secret
        for number in itertools.count():
            change(names[1], values[number % 2])
            turns.append("python")
            assert held(names[1]) == values[number % 2], "Python's change is gone"
            until = turns.count("core") + draw.choice([0, 1, 2])
            while turns.count("core") < until and not is_over.wait(0.001):
                pass
            if is_over.is_set():
                return

    at_once(by_the_core, by_python)
    made = counted(save_route.SAVES_METRIC, "by")[kind, "core"]
    switched = sum(one != two for one, two in itertools.pairwise(turns))
    print(f"{made} of {each} by the core, {switched} times another writer than before, read back {dict(read_back())}, "
          f"left to Python {dict(counted(save_route.SAVES_METRIC, 'reason'))}")
    assert made >= 10 and switched >= 20, "the writers did not meet"
    assert save_settings.DIFFERENT not in read_back()
    if kind == "permission":
        assert json.loads(ours.config.read_bytes())["other"] == {"kept": ["as it is", 1.5, None]}


def test_a_reader_sees_a_whole_value_while_both_programs_write_it(twins, fixed, monkeypatch):
    ours, _ = twins
    monkeypatch.setattr(save_route, "_route", lambda root: ours.core)
    is_over = threading.Event()
    with request_scope(PERSON):
        time_zone_setting.set_zone(ours.vault, ZONES[0])

    def by_the_core() -> None:
        try:
            with save_settings.serving("memory_settings", ours.vault):
                for number in range(40):
                    time_zone_setting.set_zone(ours.vault, ZONES[number % 2])
        finally:
            is_over.set()

    def by_python() -> None:
        for number in itertools.count():
            time_zone_setting.set_zone(ours.vault, ZONES[1 + number % 2])
            if is_over.wait(0.005):
                return

    def reads() -> None:
        file = file_of(ours, "time_zone")
        while not is_over.is_set():
            assert json.loads(file.read_bytes())[time_zone_setting.SETTING] in ZONES

    at_once(by_the_core, by_python, reads)
    assert counted(save_route.SAVES_METRIC, "by")["time_zone", "core"] >= 10
    assert save_settings.DIFFERENT not in read_back()


@pytest.mark.parametrize("kind", ["involvement", "permission", "notice"])
def test_a_file_that_changes_before_the_core_has_the_lock_is_left_to_python(twins, fixed, kind):
    """Catches a core that changes another file than the one that Python read, and so a comparison with the wrong text."""
    prepared(*twins)
    change, _ = KINDS[kind]
    ours, theirs = twins

    def other(twin: Twin) -> None:
        plain = Twin.__new__(Twin)
        plain.__dict__ = {**twin.__dict__, "core": None}
        if kind == "involvement":
            return  # Python refuses the call then, which `test_no_change_is_lost…` repeats
        if kind == "permission":
            plain.call("memory_settings", change={"saving_without_asking": "off"})
        else:
            plain.call("memory_settings", change={"notices": {OTHER_FAMILY: "quiet"}})

    def sent(asked: dict[str, Any]) -> dict[str, Any]:
        if kind == "involvement":
            return {**asked, "expected": "0" * 64}
        token = save_settings._SERVED.set(None)
        try:
            other(ours)
        finally:
            save_settings._SERVED.reset(token)
        return asked

    ours.core.sent = sent
    fixed["step"] += 1
    other(theirs)
    replies = [twin.call("memory_settings", **change) for twin in twins]
    assert "refused" not in replies[0]
    assert ours.files() == theirs.files()
    assert counted(save_route.SAVES_METRIC, "reason") == {(kind, "moved"): 1}


def test_a_later_writer_keeps_what_it_wrote(twins, fixed):
    """Catches a comparison that takes the next writer's file for a fault of the core, and puts the older text back."""
    ours, _ = twins
    prepared(ours)

    def heard_back(change: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        with mode.changed_config() as data:
            data["later"] = True
        return answer

    ours.core.heard_back = heard_back
    ours.call("memory_settings", **KINDS["permission"][0])
    held = json.loads(ours.config.read_bytes())
    assert held["later"] is True and held["envelope"] == {"link_acceptance": "off"}
    assert read_back() == {save_settings.LATER: 1}


@pytest.mark.parametrize("kind", ["involvement", "time_zone", "reporting_detail"])
def test_a_reset_by_another_session_right_after_the_core_s_change_stands(twins, fixed, kind):
    """Catches a comparison that takes the missing file for a fault of the core, writes the setting again, and turns the
    switch off."""
    ours, _ = twins
    change, reset = KINDS[kind]
    file = file_of(ours, kind)
    assert not file.exists(), "control: the core makes the file"

    def heard_back(asked: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        assert file.exists() and answer["marks"]["before"] is None
        with pytest.MonkeyPatch.context() as patch:  # another session, whose change Python makes
            patch.setattr(save_settings, "ask", lambda _change: None)
            memory_settings.op_memory_settings(ours.vault, **reset)
        assert not file.exists()
        return answer

    ours.core.heard_back = heard_back
    ours.call("memory_settings", **change)
    assert not file.exists()
    assert read_back() == {save_settings.LATER: 1}
    assert not save_settings._WRONG and counted(save_route.SAVES_METRIC, "reason") == {}


# --- a core that ends, that nobody hears, or that is wrong --------------------------------------


@pytest.mark.parametrize("is_reset", [False, True], ids=["change", "reset"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_core_that_dies_at_any_point_leaves_one_change(binary, tmp_path, fixed, kind, is_reset):  # noqa: F811
    """Catches a half file, a change that is lost or made twice, and a lock that stays taken."""
    change, reset = KINDS[kind]
    takes_away = is_reset and kind in ("involvement", "time_zone", "reporting_detail")
    points = {"begun": False, "locked": False, "read": False,
              **({} if takes_away else {"written": False, "staged": False, "renamed": True}), "flushed": True}
    for point, is_new in points.items():
        pair = Twin(tmp_path / f"ours-{point}", Core(binary, tmp_path)), Twin(tmp_path / f"theirs-{point}")
        prepared(*pair)
        if is_reset:
            both(pair, fixed, "memory_settings", **change)
        ours, theirs = pair
        file = file_of(ours, kind)
        before, left = content(file), []

        def heard_back(_change, answer, file=file, left=left):
            left.append((content(file), answer["status"]))
            return answer

        ours.core.at, ours.core.heard_back = ("die", point), heard_back
        both(pair, fixed, "memory_settings", **(reset if is_reset else change))
        after = content(file)
        assert before != after
        assert left[0] == (after if is_new else before, save_protocol.UNSETTLED), point
        assert len(ours.leftovers()) <= (point in ("written", "staged")), point
        ours.core.at = None
        both(pair, fixed, "memory_settings", **(change if is_reset else reset))  # the next change goes on as ever


@pytest.mark.parametrize("kind", KINDS)
def test_an_answer_that_is_lost_changes_nothing_of_the_outcome(twins, fixed, kind):
    """Catches a change that counts as refused, or that is made twice, because nobody heard that it was made."""
    prepared(*twins)
    twins[0].core.heard_back = lambda change, answer: {"status": save_protocol.UNSETTLED, "reason": "timeout"}
    for given in (*KINDS[kind], KINDS[kind][0]):
        both(twins, fixed, "memory_settings", **given)
        assert twins[0].rows()["is_fresh"] == twins[1].rows()["is_fresh"]
    assert counted(save_route.SAVES_METRIC, "reason") == {(kind, "timeout"): 3}


def test_a_frame_that_comes_late_changes_nothing(twins, fixed):
    prepared(*twins)
    twins[0].core.budget = -1.0
    for kind, (change, _) in KINDS.items():
        both(twins, fixed, "memory_settings", **change)
        assert counted(save_route.SAVES_METRIC, "reason")[kind, "late" if kind == "notice" else "busy"] == 1


def another_value(change: dict[str, Any]) -> dict[str, Any]:
    """The same change with another value, as a core would make it that reads the frame wrongly."""
    if change["kind"] == "notice":
        choice = change["asked"]["choice"]
        return {**change, "asked": {**change["asked"], "choice": {**choice, "reason": review_state.DEFAULT_REASON}}}
    return {**change, "value": f"{change['value']}x"}


@pytest.mark.parametrize("fault", ["another value", "nothing written"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_wrong_change_is_seen_and_made_right(twins, fixed, monkeypatch, kind, fault):
    """Catches a comparison, this file's or the product's, that lets a wrong file pass."""
    ours, theirs = twins
    prepared(*twins)
    change, _ = KINDS[kind]
    file = file_of(ours, kind)

    def idle(asked: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        """The answer of a core that says that it made the change, and did not."""
        mark = save_settings.held(file)[1]
        return {"status": save_protocol.SAVED, "digest": "0" * 64, "marks": {"before": mark, "after": mark}, "reply": {}}

    if fault == "another value":
        ours.core.sent = another_value
    else:
        ours.core.heard_back = idle
        monkeypatch.setattr(ours.core, "answers", lambda frame: [])
    with monkeypatch.context() as blind:
        blind.setattr(save_settings, "found", lambda *_: save_settings.EQUAL)
        fixed["step"] += 1
        for twin in twins:
            twin.call("memory_settings", **change)
    assert ours.files() != theirs.files(), "this file's own comparison sees no fault"
    for twin in twins:
        file_of(twin, kind).unlink(missing_ok=True)
    prepared(*twins)
    metrics.reset()
    withdrawn: list[str] = []  # the real one writes the switch to the config of this side alone
    monkeypatch.setattr(save_settings, "_withdraw", lambda command: (withdrawn.append(command), save_settings._WRONG.discard(command)))
    both(twins, fixed, "memory_settings", **change)
    assert withdrawn == ["memory_settings"]
    assert read_back() == {save_settings.DIFFERENT: 1}
    assert counted(save_route.SAVES_METRIC, "reason") == {(kind, "differs"): 1}
