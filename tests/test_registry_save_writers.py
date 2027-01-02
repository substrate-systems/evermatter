"""One save of a vocabulary registry, and who holds the vault while it runs.

Each test guards something that a change of the boundary could break. The last ones are seeded runs of two writers through
the real command, against a plain model of what the registries must hold.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import re
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    commands,
    document_forms,
    registry_history,
    review_state,
    sync_providers,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope
from evermatter.vault import PathGuardError
from evermatter.vocabulary import contract, registry

FORMS, PROVIDERS = document_forms.SPEC, sync_providers.SPEC
WHY = "An invented harbor word."
WIDE = "EVERMATTER_WIDE_MUTATION_BOUNDARY"
KEYS = ("tide-table", "net-plan", "keel-log", "oar-list", "sail-chart")
COMMAND = next(item for item in commands.PRODUCT_COMMANDS if item.name == "schema_memory")
ways = pytest.mark.parametrize("wide", [False, True], ids=["narrow", "wide"])


class Writer:
    """A process that saves: its own lease manager on the state folder that all writers share."""

    def __init__(self, folder: Path, patience: float = 30.0) -> None:
        self.root = folder / "vault"
        (self.root / "Knowledge Base").mkdir(parents=True, exist_ok=True)
        self.manager = writer_lease.LeaseManager(
            writer_lease.LeaseConfig(state_dir=folder / "writer-state", mutation_timeout_seconds=patience))

    def ask(self, key: str, **arguments: Any) -> dict[str, Any]:
        with library_scope():
            return self.manager.invoke(COMMAND, (self.root,), arguments, idempotency_key=key, read_only=False)

    def save(self, key: str, proposal: dict[str, Any], expected: str, spec: registry.RegistrySpec = FORMS) -> dict[str, Any]:
        return self.ask(key, subject=spec.name, operation="save", why=WHY, proposal=proposal, expected_hash=expected)

    def restore(self, key: str, version: str, expected: str, spec: registry.RegistrySpec = FORMS) -> dict[str, Any]:
        return self.ask(key, subject=spec.name, operation="restore", why=WHY, version=version, expected_hash=expected)

    def holds_boundary(self) -> bool:
        return self.manager._mutation_coordinator_for(self.root).current_thread_holds_boundary()


def _row(spec: registry.RegistrySpec, key: str, label: str = "An invented label") -> dict[str, Any]:
    attributes = {"attributes": {"evidence": "root-entry", "value": f".{key}/ID"}} if spec is PROVIDERS else {}
    return {"upsert": {key: {"label": label, **attributes}}}


def _load(root: Path, spec: registry.RegistrySpec = FORMS) -> registry.Snapshot:
    with library_scope():
        return registry.load(spec, root)


def _own(root: Path, spec: registry.RegistrySpec = FORMS) -> dict[str, tuple[str, str]]:
    """The label and status of each entry that the vault itself has, read from the file and not from a cache."""
    registry.clear_cache()
    return {key: (entry.label, entry.status) for key, entry in _load(root, spec).entries.items() if entry.origin == "vault"}


def _versions(root: Path, spec: registry.RegistrySpec = FORMS) -> list[str]:
    with library_scope():
        return [kept["version"] for kept in registry_history.versions(root, stem=spec.stem)]


def _set(monkeypatch: pytest.MonkeyPatch, wide: bool) -> None:
    if wide:
        monkeypatch.setenv(WIDE, "1")
    else:
        monkeypatch.delenv(WIDE, raising=False)


# --- the boundary around one save ---------------------------------------------------------------------------------


@ways
@pytest.mark.parametrize("failure", [RuntimeError("a fault"), OSError(28, "the disk is full"), KeyboardInterrupt()],
                         ids=["fault", "disk", "cancel"])
def test_a_save_that_ends_early_gives_the_vault_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: bool, failure: BaseException,
) -> None:
    """Catches a vault that takes no more saves after one save was cancelled or failed, and a save that is half there."""
    _set(monkeypatch, wide)
    first, second = Writer(tmp_path), Writer(tmp_path, patience=2.0)

    def fails(*_given: Any, **_named: Any) -> None:
        assert first.holds_boundary()
        raise failure

    with monkeypatch.context() as broken:
        broken.setattr(registry, "commit", fails)
        with pytest.raises(type(failure)):
            first.save("tide", _row(FORMS, "tide-table"), "none")
    assert not first.holds_boundary()
    assert (_own(first.root), _versions(first.root)) == ({}, [])
    with ThreadPoolExecutor(1) as other:  # another thread, which could not go on under a boundary that was left
        other.submit(second.save, "net", _row(FORMS, "net-plan"), "none").result(timeout=60)
    assert set(_own(first.root)) == {"net-plan"}


@ways
def test_a_save_that_met_a_busy_vault_wrote_nothing_and_lands_once_when_it_is_sent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    """Catches a save that says it was not made although it was, and a key that is used up by a refusal."""
    _set(monkeypatch, wide)
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    first, second = Writer(tmp_path, patience=0.1), Writer(tmp_path)
    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with second.manager.mutation_guard(second.root, request_id="another", operation="another"):
            held.set()
            done.wait(60)

    with ThreadPoolExecutor(1) as other:
        holding = other.submit(hold)
        try:
            assert held.wait(30)
            with pytest.raises(OpError) as refused:
                first.save("tide", _row(FORMS, "tide-table"), "none")
        finally:
            done.set()
        holding.result(timeout=30)
    assert refused.value.code == "MUTATION_BUSY"
    assert refused.value.details["committed"] is False
    assert (_own(first.root), _versions(first.root)) == ({}, [])
    made = first.save("tide", _row(FORMS, "tide-table"), "none")
    again = first.save("tide", _row(FORMS, "tide-table"), "none")
    assert not made.get("replayed") and again["replayed"] is True
    assert set(_own(first.root)) == {"tide-table"} and len(_versions(first.root)) == 1


@ways
@pytest.mark.parametrize("operation", ["save", "restore"])
def test_a_fault_after_the_commit_never_says_that_nothing_was_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: bool, operation: str,
) -> None:
    """Catches a save that is there although its reply says it is not, and a second try that saves once more."""
    _set(monkeypatch, wide)
    writer = Writer(tmp_path)
    writer.save("net", _row(FORMS, "net-plan"), "none")
    (empty,), known = _versions(writer.root), _load(writer.root).content_hash
    commit, build, done = registry.commit, registry._build, threading.Event()

    def committed(*given: Any, **named: Any) -> Any:
        history = commit(*given, **named)
        done.set()
        return history

    def fails(*given: Any, **named: Any) -> Any:
        if done.is_set():
            raise RuntimeError("an invented fault")
        return build(*given, **named)

    def ask() -> dict[str, Any]:
        if operation == "restore":
            return writer.restore("again", empty, known)
        return writer.save("again", _row(FORMS, "tide-table"), known)

    with monkeypatch.context() as broken:
        broken.setattr(registry, "commit", committed)
        broken.setattr(registry, "_build", fails)
        with pytest.raises(Exception) as first:
            ask()
    with pytest.raises(Exception) as second:
        ask()
    assert [told.value.details["committed"] for told in (first, second)] == [True, True]
    assert set(_own(writer.root)) == (set() if operation == "restore" else {"net-plan", "tide-table"})
    assert len(_versions(writer.root)) == 2


@ways
@pytest.mark.parametrize("operation", ["save", "restore"])
def test_a_writer_that_goes_first_makes_the_other_one_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: bool, operation: str,
) -> None:
    """Catches an entry that is lost because a save or a restore wrote over a registry that it had not read. Both
    writers know the same registry. The second one waits for the vault until the first one has saved."""
    _set(monkeypatch, wide)
    first, second = Writer(tmp_path), Writer(tmp_path)
    first.save("net", _row(FORMS, "net-plan"), "none")
    (empty,), known = _versions(first.root), _load(first.root).content_hash
    inside, go_on, commit = threading.Event(), threading.Event(), registry.commit

    def slow(*given: Any, **named: Any) -> Any:
        inside.set()
        assert go_on.wait(60)
        return commit(*given, **named)

    monkeypatch.setattr(registry, "commit", slow)
    with ThreadPoolExecutor(2) as pool:
        winner = pool.submit(first.save, "tide", _row(FORMS, "tide-table"), known)
        assert inside.wait(60)
        late = (pool.submit(second.restore, "back", empty, known) if operation == "restore"
                else pool.submit(second.save, "keel", _row(FORMS, "keel-log"), known))
        assert not late.done()
        go_on.set()
        winner.result(timeout=60)
        with pytest.raises(registry.RegistryError, match="STALE_REGISTRY"):
            late.result(timeout=60)
    assert set(_own(first.root)) == {"net-plan", "tide-table"}
    assert len(_versions(first.root)) == 2


# --- rules of a save, each held by one test ---------------------------------------------------------------------------


def test_an_overlay_that_moved_under_a_save_is_never_written_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a lost entry: an editor, which takes no boundary, saves the file after the save compared its hash."""
    writer, theirs = Writer(tmp_path), "schema_version: 1\nentries:\n  oar-list:\n    label: Oar list\n"
    overlay, capture = FORMS.overlay(writer.root), contract.capture_admission
    writer.save("tide", _row(FORMS, "tide-table"), "none")

    def moved(*given: Any, **named: Any) -> Any:
        overlay.write_text(theirs, encoding="utf-8")
        return capture(*given, **named)

    monkeypatch.setattr(contract, "capture_admission", moved)
    with pytest.raises((PathGuardError, registry.RegistryError, OpError)):
        writer.save("net", _row(FORMS, "net-plan"), _load(writer.root).content_hash)
    assert overlay.read_text(encoding="utf-8") == theirs


def test_a_save_past_the_size_that_the_registry_reads_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a save that leaves an overlay which no later call can read, so that every entry seems gone."""
    writer = Writer(tmp_path)
    writer.save("tide", _row(FORMS, "tide-table"), "none")
    before = FORMS.overlay(writer.root).read_bytes()
    monkeypatch.setattr(registry, "MAX_OVERLAY_BYTES", len(before) + 10)
    with pytest.raises(registry.RegistryError, match="REGISTRY_TOO_LARGE"):
        writer.save("net", _row(FORMS, "net-plan"), _load(writer.root).content_hash)
    assert FORMS.overlay(writer.root).read_bytes() == before


def test_the_reason_of_a_save_stays_on_one_line_of_its_version(tmp_path: Path) -> None:
    """Catches a history that shows a reason in two forms, and a log whose entry breaks at the caller's line end."""
    writer = Writer(tmp_path)
    writer.ask("tide", subject=FORMS.name, operation="save", why=" An invented\n\n  harbor\tword. ",
               proposal=_row(FORMS, "tide-table"), expected_hash="none")
    with library_scope():
        (kept,) = registry_history.versions(writer.root, stem=FORMS.stem)
    assert kept["why"] == WHY


def test_the_oldest_versions_go_and_the_newest_stay(tmp_path: Path) -> None:
    """Catches a history that grows without an end, and one that drops the version that a person would restore."""
    writer, told = Writer(tmp_path), []
    for turn in range(registry_history.HISTORY_KEEP + 3):
        known = _load(writer.root).content_hash
        writer.save(f"turn-{turn}", _row(FORMS, "tide-table", f"Tide table {turn}"), known)
        told.append(_versions(writer.root)[0])
    folder = registry_history.history_dir(writer.root, FORMS.stem)
    assert sorted(path.stem for path in folder.glob("*.yaml")) == told[-registry_history.HISTORY_KEEP:]


def test_a_restore_that_brings_an_entry_back_tells_of_it_as_new(tmp_path: Path) -> None:
    """Catches an entry that is in effect again while the list of recent additions, and its way back, is silent."""
    writer = Writer(tmp_path)

    def told() -> list[tuple[str, str]]:
        ledger = review_state.ReviewStateStore(writer.root).load()["promotions"]
        return sorted((item["key"], item["introduced_version"]) for entry in ledger.values() for item in entry["subjects"])

    writer.save("tide", _row(FORMS, "tide-table"), "none")
    writer.save("gone", {"remove": ["tide-table"]}, _load(writer.root).content_hash)
    (first,) = told()
    back = writer.restore("back", _versions(writer.root)[0], _load(writer.root).content_hash)
    assert _own(writer.root)["tide-table"][1] == "active"
    version = _versions(writer.root)[0]
    assert version in json.dumps(back)
    assert told() == sorted([first, ("tide-table", version)])


def test_the_boundary_names_the_request_that_holds_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a refusal that cannot say which save keeps the vault busy: the leaf takes the boundary by itself."""
    writer, seen, guard = Writer(tmp_path), [], writer_lease.LeaseManager.mutation_guard

    def noted(self: Any, *given: Any, **named: Any) -> Any:
        seen.append((named.get("operation"), named.get("request_id")))
        return guard(self, *given, **named)

    monkeypatch.setattr(writer_lease.LeaseManager, "mutation_guard", noted)
    writer.save("tide", _row(FORMS, "tide-table"), "none")
    named = [request for operation, request in seen if operation == "schema_memory"]
    assert named and all(named)


# --- seeded runs of two writers ------------------------------------------------------------------------------------


Change = Callable[[dict[str, tuple[str, str]]], dict[str, tuple[str, str]]]


def _drawn(draw: random.Random, spec: registry.RegistrySpec, own: dict[str, tuple[str, str]]) -> tuple[dict[str, Any], Change]:
    """A change of the registry, and what it makes of the entries by the rules that a person is told."""
    active = sorted(key for key, (_label, status) in own.items() if status == "active")
    if active and draw.random() < 0.25:
        key = draw.choice(active)
        return {"remove": [key]}, lambda held: {**held, key: (held[key][0], "deprecated")}
    key = draw.choice(KEYS)
    label = f"Invented label {draw.randrange(10_000)}"
    return _row(spec, key, label), lambda held: {**held, key: (label, held.get(key, ("", "active"))[1])}


class _Clock(dt.datetime):
    """A clock that goes on by one second at each look, so that two runs name their versions alike."""

    ticks = 0

    @classmethod
    def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
        cls.ticks += 1
        return dt.datetime(2026, 3, 10, 9, tzinfo=tz) + dt.timedelta(seconds=cls.ticks)


def _plain(reply: Any, folder: Path) -> str:
    """The reply without what is new in every call: ids, the folder, and times."""
    text = json.dumps(reply, default=str, sort_keys=True).replace(str(folder), "FOLDER")
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b[0-9a-f]{32}\b", "ID", text)
    return re.sub(r"\"(\w*(?:_ms|_at|_seconds))\": [^,}]+", r'"\1": 0', text)


def _by_turns(folder: Path, seed: int, steps: int) -> tuple[list[str], dict[str, bytes], int]:
    """Two writers by turns, one of which may know an old registry. Returns replies, files and the changes made."""
    draw, writers = random.Random(seed), [Writer(folder / "place"), Writer(folder / "place")]
    root, replies, made = writers[0].root, [], 0
    states: dict[str, list[dict[str, tuple[str, str]]]] = {spec.name: [{}] for spec in (FORMS, PROVIDERS)}
    hashes = {spec.name: ["none"] for spec in (FORMS, PROVIDERS)}
    for step in range(steps):
        spec, writer = draw.choice((FORMS, PROVIDERS)), draw.choice(writers)
        held, told = states[spec.name], hashes[spec.name]
        is_old = len(told) > 1 and draw.random() < 0.2
        known = draw.choice(told[:-1]) if is_old else told[-1]
        kept = _versions(root, spec)
        if kept and draw.random() < 0.2:
            # The version at `back` holds what the registry was before the last `back + 1` changes.
            back = draw.randrange(len(kept))
            after = held[-2 - back]
            ask = lambda: writer.restore(f"{seed}-{step}", kept[back], known, spec)  # noqa: B023, E731
        else:
            proposal, change = _drawn(draw, spec, held[-1])
            after = change(held[-1])
            ask = lambda: writer.save(f"{seed}-{step}", proposal, known, spec)  # noqa: B023, E731
        try:
            reply = ask()
        except registry.RegistryError as refused:
            assert "STALE_REGISTRY" in str(refused) and known != told[-1], refused
            replies.append(str(refused))
        else:
            assert known == told[-1], "a save that knew an old registry was made"
            replies.append(_plain(reply, folder))
            held.append(after)
            told.append(_load(root, spec).content_hash)
            made += 1
        for other in (FORMS, PROVIDERS):
            assert _own(root, other) == states[other.name][-1], (seed, step, other.name)
    files = {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}
    return replies, {name: text for name, text in files.items() if not name.endswith(".json")}, made


def test_drawn_saves_leave_what_was_asked_and_the_old_way_leaves_the_same_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a lost, doubled or half change over many saves and restores, a save that an old hash let through, and any
    reply or byte that is another one when the old way is switched on."""
    monkeypatch.setattr(registry_history.dt, "datetime", _Clock)
    compared = 0
    for seed in range(4):
        runs = []
        for wide in (False, True):
            _set(monkeypatch, wide)
            _Clock.ticks = 0
            registry.clear_cache()
            runs.append(_by_turns(tmp_path / f"{seed}-{wide}", seed, 14))
        (replies, files, made), (old_replies, old_files, _made) = runs
        assert replies == old_replies, seed
        assert files == old_files, seed
        assert any(name.endswith(".yaml") for name in files)
        compared += made
    assert compared >= 20, "the run compared next to nothing"


@ways
def test_drawn_saves_at_the_same_moment_are_all_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: bool) -> None:
    """Catches an entry that is lost or that nobody asked for, when two writers save two registries at once. A writer
    that was overtaken reads the registry again and asks once more, as an agent does."""
    _set(monkeypatch, wide)
    writers = [Writer(tmp_path), Writer(tmp_path)]
    root, start = writers[0].root, threading.Barrier(4)

    def run(turn: int) -> tuple[dict[tuple[str, str], str], int]:
        draw, asked, overtaken = random.Random(turn), {}, 0
        start.wait(30)
        for step in range(5):
            spec, key = draw.choice((FORMS, PROVIDERS)), f"form-{'abcd'[turn]}{step}"
            for attempt in range(200):
                try:
                    now = _load(root, spec).content_hash
                except PathGuardError as moved:  # the other writer put a new file in place during this read
                    assert moved.code == "PATH_GUARD_CHANGED", moved
                    overtaken += 1
                    continue
                try:
                    writers[turn % 2].save(f"{key}-{attempt}", _row(spec, key, f"Label of {key}"), now, spec)
                    break
                except registry.RegistryError as refused:
                    assert "STALE_REGISTRY" in str(refused), refused
                    overtaken += 1
            else:
                raise AssertionError("a writer never had its turn")
            asked[spec.name, key] = f"Label of {key}"
        return asked, overtaken

    with ThreadPoolExecutor(4) as pool:
        results = [found.result(timeout=120) for found in [pool.submit(run, turn) for turn in range(4)]]
    asked = {place: label for made, _overtaken in results for place, label in made.items()}
    there = {(spec.name, key): label for spec in (FORMS, PROVIDERS) for key, (label, _status) in _own(root, spec).items()}
    assert len(asked) == 20 and there == asked
    assert len(_versions(root)) + len(_versions(root, PROVIDERS)) == 20


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    registry.clear_cache()
    yield
    registry.clear_cache()
