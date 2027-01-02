"""What the status says of the save core. `native/test_save_route.py` holds the route itself, with the engine."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import os
import sqlite3
import threading
import time
import typing
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from pydantic import BaseModel

from evermatter import __main__ as cli
from evermatter import (
    access,
    activation_manifest,
    cli_ops,
    client_artifacts,
    commands,
    corpus_aware,
    durable_write,
    held_uploads,
    kbdir,
    metrics,
    mode,
    mutation_lock,
    private_state,
    public_surface,
    read_engine_client,
    read_gate,
    resource_status,
    save_audit,
    save_door,
    save_protocol,
    save_route,
    save_settings,
    save_settle,
    save_state_files,
    save_watch,
    semantic_contract,
    vault,
    write_intake,
    write_intake_inputs,
    write_intake_kept,
    write_intake_pins,
    write_intake_sweep,
    writer_lease,
)
from evermatter.collection_store import connection, runtime
from evermatter.edit_operations import normalize_edit_surface_arguments
from evermatter.governance import catalog_publication, policy
from evermatter.governance import store as governance_store
from evermatter.governance.principal import owner_principal, request_scope

PORTED = (
    "add_observation", "add_plan_item", "add_record", "change_records", "connect_memory", "create_note", "edit_note", "edit_plan_item",
    "edit_record", "manage_memory_file", "manage_packs", "save_episode", "save_evidence", "save_source", "schema_memory",
    "supersede_note",
)
#: What this release lets a service switch on. The rows taken back stay here.
OPEN = (
    "add_observation", "add_plan_item", "add_record", "connect_memory", "create_note", "edit_note", "edit_plan_item", "edit_record",
    "manage_memory_file", "manage_packs", "save_episode", "save_evidence", "save_source", "schema_memory", "supersede_note",
)
#: The commands that change settings files, which are no saves of the store.
SETTINGS = save_settings.COMMANDS
#: The operation that stands for each command of the write door: one that the daily audit has a rule for, if it has any.
OPERATION = {
    public: next((name for name in save_route._operations(public) if name in save_audit.JUDGED), save_route._operations(public)[0])
    for public in {*save_route._OPERATIONS.values()}
}


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(metrics, "_REGISTRY", metrics.MetricsRegistry())
    return tmp_path


@pytest.fixture
def sound_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' own interpreter may bundle one that the route refuses."""
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setenv(save_audit.SETTING, "on")


@pytest.fixture
def all_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A release that lets every ported command be switched on, and whose audit has a rule for each."""
    monkeypatch.setattr(save_route, "_OPEN", PORTED)
    monkeypatch.setattr(save_route, "not_ready", dict)


def _spelled(public: str) -> tuple[str, dict[str, Any]]:
    """A call of ``public`` without arguments, as the registry spells it."""
    if public in OPERATION:
        return public_surface.DOORS["write"], {"operation": OPERATION[public], "arguments": {}}
    return public, {"action": "replace_text"} if public == "edit_note" else {}


def _states() -> list[str]:
    return [save_route.state(command) for command in ("add_observation", "save_episode")]


def test_every_command_is_off_until_someone_switches_it_on(sound_sqlite: None) -> None:
    """Catches a release that sends saves to the core on a machine where nobody asked for it."""
    assert sorted(save_route.commands()) == list(PORTED)
    assert {save_route.state(command) for command in (*PORTED, *SETTINGS)} == {"off"}


@pytest.fixture
def sent_to_the_core(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], set[str]]:
    """The commands whose next save goes to the core, by one save of each through every tool that carries it."""
    sent: list[str] = []

    def asked(_manager, _root, public, *_wire, **_keys):
        sent.append(public)
        raise save_route._Passed("asked")

    def save_each(root: Path) -> set[str]:
        sent.clear()
        for name, carried in save_route._CARRIED.items():
            for public in carried:
                monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_, public=public: _spelled(public))
                leaf = SimpleNamespace(name=name, leaf=lambda _root, public=public: f"{public} is made here")
                made = save_route.run(SimpleNamespace(), leaf, (root,), {}, key=None, public_key=None)
                assert made == (f"{public} is made here", None)
        return {*sent}

    monkeypatch.setattr(save_route, "_save", asked)
    return save_each


@pytest.mark.parametrize("way", ["the environment", "the config file", "the command"])
@pytest.mark.parametrize("command", OPEN)
def test_a_switch_sends_the_saves_of_its_own_command_and_of_no_other(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str, way: str,
    sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a kind of save that goes to the core because another one was switched on, in the release as it ships: the
    grouped tools carry several commands, and nobody has asked for the others here."""
    assert sent_to_the_core(tmp_path) == set()
    if way == "the environment":
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    elif way == "the config file":
        mode.config_path().write_text(json.dumps({save_route.CONFIG_KEY: {command: "on"}}), "utf-8")
    else:
        assert cli.main(["save-core", "on", command]) == 0
    assert sent_to_the_core(tmp_path) == {command}
    assert [ported for ported, found in save_route.status()["commands"].items() if found["state"] == "on"] == [command]
    assert cli.main(["save-core", "off", command]) == 0
    assert sent_to_the_core(tmp_path) == set()


def test_no_setting_sends_a_command_to_the_core_that_the_release_does_not_open(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, capsys,
    sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a save that the core makes for a command which this release does not trust it with: through the
    environment, a config file that another release left, or the grouped command that also carries an open one."""
    for command in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    mode.config_path().write_text(json.dumps({save_route.CONFIG_KEY: dict.fromkeys(PORTED, "on")}), "utf-8")
    assert sent_to_the_core(tmp_path) == {*OPEN}

    assert save_route.status()["commands"] == {
        **dict.fromkeys(PORTED, {"state": "off", "reason": "not_open"}), **dict.fromkeys(OPEN, {"state": "on"}),
        **dict.fromkeys(SETTINGS, {"state": "off"})}
    for closed in sorted({*PORTED} - {*OPEN}):
        with pytest.raises(SystemExit) as refused:
            cli.main(["save-core", "on", "add_observation", closed])
        assert refused.value.code == 2 and f"keeps {closed} in the service" in capsys.readouterr().err
    assert cli.main(["save-core", "off"]) == 0
    assert not any(map(save_route.is_on, PORTED))


@pytest.mark.parametrize("opened", [OPEN, PORTED], ids=["this release", "a release that opens them all"])
def test_one_word_stops_every_command_from_the_next_save_on(
    tmp_path: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, opened: tuple[str, ...],
    sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a command that goes on to the core after ``off``, or whose saves nobody audits.

    The environment says ``on`` for each, as on a machine whose service got its start values before the withdrawal."""
    if opened != OPEN:
        monkeypatch.setattr(save_route, "_OPEN", opened)
        monkeypatch.setattr(save_route, "not_ready", dict)
    for command in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    assert sent_to_the_core(tmp_path) == {*opened}
    monkeypatch.setenv(save_audit.SETTING, "off")
    assert sent_to_the_core(tmp_path) == set()
    monkeypatch.setenv(save_audit.SETTING, "on")
    assert cli.main(["save-core", "off"]) == 0
    assert sent_to_the_core(tmp_path) == set()
    assert cli.main(["save-core", "on", "edit_record", "save_episode"]) == 0
    assert sent_to_the_core(tmp_path) == {"edit_record", "save_episode"}


@pytest.mark.parametrize("command", SETTINGS)
def test_a_settings_command_asks_the_core_by_its_own_switch(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, command: str, sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a settings command that goes to the core with another one's switch or after ``off``, and one that is sent
    as a save of the store."""
    def asked() -> dict[str, tuple[str, Path] | None]:
        made = {}
        for name in SETTINGS:
            leaf = SimpleNamespace(name=name, leaf=lambda _root, name=name: made.update({name: save_settings._SERVED.get()}))
            assert save_route.run(SimpleNamespace(), leaf, (tmp_path,), {}, key=None, public_key=None) == (None, None)
        assert sent_to_the_core(tmp_path) == set() and not save_settings.is_served()
        return made

    nobody = dict.fromkeys(SETTINGS)
    assert asked() == nobody
    assert cli.main(["save-core", "on", command]) == 0
    assert asked() == {**nobody, command: (command, tmp_path.resolve())}
    assert cli.main(["save-core", "off"]) == 0
    assert asked() == nobody


@pytest.mark.parametrize("held", [False, True], ids=["config-free", "config-held"])
def test_a_setting_that_the_core_wrote_wrongly_turns_its_switch_off(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, held: bool,
) -> None:
    """Catches a switch that stays on after a wrong change, and a core that gets the next change while the config file is
    held. The other settings command keeps its switch."""
    monkeypatch.setattr(save_settings, "_WRONG", set())
    command, other = SETTINGS
    assert cli.main(["save-core", "on", command, other]) == 0
    change, theirs = {"kind": "permission"}, {"digest": save_settings.digest(b"wrong"), "marks": {"before": None, "after": None}}
    switch = save_route.switch
    if held:
        monkeypatch.setattr(save_route, "switch", lambda *_: (_ for _ in ()).throw(TimeoutError()))
    with save_settings.serving(command, tmp_path):
        assert save_settings.found(change, theirs, b"right", (b"wrong", None)) == save_settings.DIFFERENT
    assert save_route.is_on(command) is held and save_route.is_on(other)

    monkeypatch.setattr(save_route, "switch", switch)
    with save_settings.serving(command, tmp_path):
        assert save_settings.is_served() is not held
    with save_settings.serving(other, tmp_path):
        assert save_settings.is_served()
    assert not save_route.is_on(command) and save_route.is_on(other) and not save_settings._WRONG


@pytest.mark.parametrize(("before", "after", "found"), [
    pytest.param(None, [1, 2], save_settings.LATER, id="another writer took the new file away"),
    pytest.param([1, 1], [1, 2], save_settings.LATER, id="another writer took the changed file away"),
    pytest.param(None, None, save_settings.DIFFERENT, id="the core made no file"),
    pytest.param([1, 1], None, save_settings.DIFFERENT, id="the core took the file away"),
])
def test_a_missing_settings_file_is_a_fault_only_where_the_core_left_none(
    monkeypatch: pytest.MonkeyPatch, before: list[int] | None, after: list[int] | None, found: str,
) -> None:
    """Catches a right change of the core whose switch goes off because another session took the setting back at once."""
    monkeypatch.setattr(save_settings, "_WRONG", set())
    answer = {"digest": save_settings.digest(b"right"), "marks": {"before": before, "after": after}}
    assert save_settings.found({"kind": "permission"}, answer, b"right", (None, None)) == found


@pytest.mark.parametrize("command", PORTED)
def test_a_release_opens_one_command_with_its_name_and_a_rule_of_the_audit(
    tmp_path: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str,
    sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a command that needs more than these two, one that opens another one with it, and one that the core gets
    although no audit would ever see what it did wrong."""
    monkeypatch.setattr(save_route, "_OPEN", (command,))
    for ported in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{ported.upper()}", "on")
    judged = _spelled(command)[1].get("operation", command)
    monkeypatch.setitem(save_audit.JUDGED, judged, save_audit.Judged(("action",), ()))
    assert sent_to_the_core(tmp_path) == {command}
    monkeypatch.delitem(save_audit.JUDGED, judged)
    assert sent_to_the_core(tmp_path) == set()


def test_a_command_is_switched_without_a_restart(
    sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """Catches a switch that only a new process follows, one that a restart with the old environment takes back, and
    a config file whose ``off`` cannot be read and that so leaves the core on."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_SAVE_EPISODE", "on")
    assert _states() == ["off", "on"]
    config = mode.config_path()
    config.write_text('{"mode": "quiet"}', "utf-8")

    assert cli.main(["save-core", "off"]) == 0
    assert _states() == ["off", "off"]
    assert cli.main(["save-core", "on", "add_observation"]) == 0
    assert _states() == ["on", "off"]
    assert mode.read_config()["mode"] == "quiet"

    config.write_text('{"save_core": ', "utf-8")
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_ADD_OBSERVATION", "on")
    assert _states() == ["off", "off"]
    assert cli.main(["save-core", "off"]) == 1
    assert "nothing was changed" in capsys.readouterr().err


def test_another_setting_written_at_the_same_time_brings_no_switch_back(
    sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a service that read the config file before the owner's ``off``, and writes its older copy after it."""
    save_route.switch(["save_episode"], "on")
    read = threading.Event()
    replace, off = durable_write.replace_text, []

    def slowly(target: Path, text: str) -> None:
        if not read.is_set():
            read.set()
            owner = threading.Thread(target=lambda: off.append(save_route.switch(["save_episode"], "off")))
            owner.start()
            owner.join(0.5)
            off.append(owner)
        replace(target, text)

    monkeypatch.setattr(durable_write, "replace_text", slowly)
    mode.write_mode("quiet")
    next(each for each in off if isinstance(each, threading.Thread)).join(10)
    assert (mode.read_config()["mode"], _states()) == ("quiet", ["off", "off"])


def test_no_command_is_on_with_a_sqlite_that_two_writers_can_damage(
    state_dir: Path, all_open: None, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """Catches a core that commits beside a service whose SQLite has the WAL-reset bug, and a status that hides it."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_SAVE_EPISODE", "on")
    monkeypatch.setattr(connection.sqlite3, "sqlite_version_info", (3, 50, 4))
    assert _states() == ["off", "refused"]
    assert save_route.status()["commands"]["save_episode"] == {"state": "refused", "reason": "sqlite_version"}
    assert cli.main(["save-core", "on", "add_observation"]) == 1
    assert "3.51.3" in capsys.readouterr().err
    assert _states() == ["off", "refused"]


def test_saves_stay_in_python_without_the_audit(
    state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    command = "add_observation"
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    monkeypatch.delenv(save_audit.SETTING)
    assert not save_route.is_on(command)
    assert cli.main(["save-core", "on", command]) == 1
    assert save_audit.SETTING in capsys.readouterr().err
    assert save_route.CONFIG_KEY not in mode.read_config()

    monkeypatch.setenv(save_audit.SETTING, "on")
    assert cli.main(["save-core", "on", command]) == 0
    assert save_route.is_on(command)
    # A config file outlives the process that switched the command on.
    monkeypatch.setenv(save_audit.SETTING, "off")
    assert save_route.status()["commands"][command] == {"state": "refused", "reason": "audit_off"}
    monkeypatch.setenv(save_audit.SETTING, "on")
    monkeypatch.setattr(save_audit.cloud_cell, "cloud_mode_enabled", lambda: True)
    assert not save_route.is_on(command)
    assert cli.main(["save-core", "off"]) == 0
    assert save_route.state(command) == "off"


@pytest.mark.parametrize(("tool", "wire"), [
    ("add_observation", {"note": "Tide log", "category": "finding", "text": "The gauge stuck"}),
    ("edit_note", {"action": "link_observation", "note": "Tide log", "span": "The gauge stuck", "why": "Seen again"}),
])
def test_a_save_with_links_reaches_the_core_in_the_words_of_its_tool(tool: str, wire: dict) -> None:
    """Catches links in the words of the grouped command, which the core refuses, so Python makes each such save."""
    wire = {**wire, "links": [{"relation": "supports", "page": "Harbor rota"}]}
    command, leaf = public_surface.public_surface().tools[tool].translate(dict(wire), public_surface._CONTEXT)

    grouped = next(entry for entry in commands.COMMANDS if entry.name == command)
    assert public_surface.spelled(grouped, leaf) == (tool, wire)


_HASH, _PAGE_ID = "0" * 64, "b3k7q2x.7mna"
_CREATED = {"title": "Tide log", "content": "The gauge stuck.", "note_type": "insight"}


_SWAP = {"kind": "replace_string", "old_string": "a", "new_string": "b"}


@pytest.mark.parametrize(("operation", "is_carried"), [
    (_SWAP, True),
    ({**_SWAP, "replace_all": True}, True),
    ({"kind": "batch_replace", "edits": [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "d", "replace_all": True}]}, True),
    ({"kind": "edit_section", "heading": "Tides", "new_string": "Low"}, True),
    ({"kind": "edit_section", "heading": "Tides", "new_string": "Low", "section_position": "replace", "create_missing": True}, True),
    ({"kind": "replace_tags", "tags": ["tide"]}, True),
    ({**_SWAP, "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone"}, True),
    ({**_SWAP, "tags": ["tide"]}, False),
    ({**_SWAP, "expected_hash": _HASH}, False),
    ({**_SWAP, "relation_disposition": "accepted"}, False),
    ({**_SWAP, "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone", "relation_review_hash": _HASH}, False),
])
def test_an_edit_as_the_dispatcher_makes_it_has_the_words_of_its_tool(operation: dict[str, Any], is_carried: bool) -> None:
    """Catches a default that the dispatcher wrote into an edit and that counts as said: no edit then reaches the core. And a
    guard that counts as such a default: a stale edit is then saved over a newer page."""
    grouped = next(entry for entry in commands.PRODUCT_COMMANDS if entry.name == "edit_memory")
    leaf = normalize_edit_surface_arguments({"path": "Tide log", "why": "Seen again", "operation": operation})
    assert leaf["validate_only"] is leaf["operation"]["validate_only"] is False  # no caller said it
    tool, wire = public_surface.spelled(grouped, leaf)
    assert (tool == "edit_note") is is_carried
    assert not is_carried or wire["note"] == "Tide log"


@pytest.mark.parametrize(("name", "leaf", "is_carried"), [
    ("edit_memory", {"path": "Tide log", "operation": {"kind": "replace_string", "old_string": "a", "new_string": "b"}}, True),
    ("edit_memory", {"path": "Tide log", "operation": {
        "kind": "replace_string", "old_string": "a", "new_string": "b", "expected_hash": _HASH}}, False),
    ("edit_memory", {"path": "Tide log", "operation": {"kind": "replace_tags", "tags": ["tide"], "expected_hash": _HASH}}, False),
    ("edit_memory", {"path": _PAGE_ID, "operation": {"kind": "replace_tags", "tags": ["tide"], "expected_hash": _PAGE_ID}}, True),
    ("edit_memory", {"path": "Tide log", "operation": {"kind": "replace_tags", "tags": ["tide"], "expected_hash": _PAGE_ID}}, False),
    ("observe_memory", {"operation": "update", "path": "Tide log", "unit": "gauge", "content": "It stuck"}, True),
    ("observe_memory", {"operation": "update", "path": "Tide log", "unit": "gauge", "content": "It stuck", "expected_hash": _HASH}, False),
    ("observe_memory", {"operation": "supersede", "path": "Tide log", "unit": "gauge", "content": "It stuck", "expected_hash": _HASH}, False),
    ("observe_memory", {"operation": "update", "path": "Tide log", "unit": "gauge", "unit_ref": "rope", "content": "It stuck"}, False),
    ("remember", _CREATED, True),
    ("remember", {**_CREATED, "draft_id": "one", "draft_hash": _HASH, "draft_token": "two"}, False),
    ("remember", {**_CREATED, "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone"}, True),
    ("remember", {**_CREATED, "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone",
                  "relation_review_hash": _HASH}, False),
    ("remember", {**_CREATED, "relation_disposition": "accepted"}, False),
])
def test_a_call_that_says_more_than_its_tool_can_is_pythons(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, name: str, leaf: dict[str, Any], is_carried: bool,
) -> None:
    """Catches a guard that is dropped on the way to the core: a stale edit is then saved over a newer page, and a text
    that nobody reviewed is saved as a reviewed one."""
    grouped = next(entry for entry in commands.PRODUCT_COMMANDS if entry.name == name)
    assert (public_surface.spelled(grouped, leaf)[0] is not None) is is_carried

    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(save_route, "not_ready", dict)
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    counted: list[str] = []
    monkeypatch.setattr(save_route.metrics, "inc_counter", lambda _name, labels: counted.append(labels["reason"]))
    command = SimpleNamespace(name=name, leaf=functools.wraps(grouped.leaf)(lambda *_, **__: "python"))
    made, _ = save_route.run(SimpleNamespace(), command, (Path(),), leaf, key=None, public_key=None)
    assert (made, counted) == (("core", []) if is_carried else ("python", ["args_unported"]))


def test_the_core_is_told_the_policy_that_stands_now_and_whether_python_would_still_write(tmp_path: Path) -> None:
    """Catches a save that lands under a policy that was withdrawn after its request began, one beside a machine that
    took the lease over, and one into a store that this process may not write any more."""
    refusals: list[Exception] = []

    def admit(fencing_token: int) -> None:
        assert fencing_token == 7
        if refusals:
            raise refusals.pop()

    root = tmp_path / "vault"
    rule = policy.governance_root(root) / "rules/broken.yaml"
    rule.parent.mkdir(parents=True)
    served = SimpleNamespace(door_state=lambda: ("store", "instance", 7), _admit=admit)
    manager = SimpleNamespace(_collection_store=served)
    with policy.request_policy_snapshot():
        began = read_engine_client.governance_digest(root)
        assert save_route._confirm(manager, root, 7) == began
        rule.write_text("[", encoding="utf-8")
        now = save_route._confirm(manager, root, 7)
        assert now != began
    assert read_engine_client.governance_digest(root) == now, "the policy that the request keeps is not what stands now"
    # What the runtime's own check raises: a lease taken over, a folder that was replaced, a head that is no commit's.
    refusals.append(connection.CollectionStoreError("COLLECTION_STORE_CUSTODY_UNVERIFIED", "the folder was replaced"))
    with pytest.raises(connection.CollectionStoreError):
        save_route._confirm(manager, root, 7)
    served.door_state = lambda: None
    with pytest.raises(save_route._Passed):
        save_route._confirm(manager, root, 7)
    manager._collection_store = None
    with pytest.raises(save_route._Passed):
        save_route._confirm(manager, root, 7)


def test_python_saves_where_the_processes_of_one_computer_share_the_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new local vault brings its own lease, which another open chat may ask for at any time. No core holds it then."""
    from evermatter import embedded_lease

    asked: list[str] = []
    route = save_route.Route(tmp_path, tmp_path / "engine.sock")
    manager = SimpleNamespace(store_grant=lambda: asked.append("the lease"))
    monkeypatch.setattr(embedded_lease, "_LOCAL", object())
    with pytest.raises(save_route._Passed) as shared:
        route.grant(manager)
    assert (shared.value.args, asked) == (("shared_lease",), [])

    monkeypatch.setattr(embedded_lease, "_LOCAL", None)
    with pytest.raises(save_route._Passed) as alone:
        route.grant(manager)
    assert (alone.value.args, asked) == (("no_lease",), ["the lease"])


def test_the_folder_of_the_journals_is_made_to_last_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a loss of power right after a vault's first save that takes the folder with the journal of that save, so that
    nobody finds the file it placed, and a wait for the disk at every later save."""
    synced: list[Path] = []
    disk_errors = [OSError("the disk is full")]

    def sync(folder: Path) -> None:
        if disk_errors:
            raise disk_errors.pop()
        synced.append(folder)

    root, path = tmp_path / "vault", tmp_path / "state" / "store.sqlite"
    root.mkdir()
    path.parent.mkdir()
    path.write_bytes(b"")
    journal = path.with_name("save-core")
    monkeypatch.setattr(connection, "store_path", lambda _root: path)
    monkeypatch.setattr(read_gate, "frame_paths", lambda *_: {})
    monkeypatch.setattr(save_door, "serve", lambda *_: None)
    monkeypatch.setattr(private_state, "sync_directory", sync)
    route = save_route.Route(root, tmp_path / "core.sock")
    route.client = SimpleNamespace(is_open=True, grant=lambda **_frame: None)
    place = SimpleNamespace(lock_path=tmp_path / "vault.lock", metadata_path=tmp_path / "vault.json")
    manager = SimpleNamespace(store_grant=lambda: (("store", "instance", 7), time.time() + 60),
                              _mutation_coordinator_for=lambda _root: place,
                              config=SimpleNamespace(enabled=False, state_dir=tmp_path / "lease"))

    with pytest.raises(OSError, match="the disk is full"):
        route.grant(manager)
    assert not journal.exists(), "the next grant would take the folder for one that lasts"
    route.grant(manager)
    assert journal.is_dir()
    assert synced == [path.parent]
    route.grant(manager)
    assert synced == [path.parent]


@pytest.mark.parametrize(("size", "passed"), [
    (None, "unkeyed"), (str(vault.LOG_ROTATE_BYTES_DEFAULT), "unkeyed"), ("soon", "unkeyed"), ("4096", "log_rotation"),
])
def test_python_saves_where_the_owner_chose_another_size_for_the_log(
    size: str | None, passed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a log that the core rotates at the shipped size and Python at the owner's, so that lines move twice or never."""
    monkeypatch.delenv("EVERMATTER_LOG_ROTATE_BYTES", raising=False)
    if size is not None:
        monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", size)
    with request_scope(owner_principal(surface="mcp")), pytest.raises(save_route._Passed) as refused:
        save_route._request(SimpleNamespace(), tmp_path, "add_observation", "token", {}, key=None, public_key=None)
    assert str(refused.value) == passed


@pytest.fixture
def before_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], str]:
    """Why the route keeps a save of the named command from the core, in a vault that is sound but for what a test breaks."""
    monkeypatch.setattr(writer_lease, "active_mutation_trace", lambda: ("request", "remember", "none"))
    monkeypatch.setattr(save_route, "_route", lambda _root: SimpleNamespace(grant=lambda _manager: {}))
    monkeypatch.setattr(save_route.save_rebuild, "activation", lambda _root, _command: "opening")
    monkeypatch.setattr(save_route.save_rebuild, "admit", lambda *_args: True)
    monkeypatch.setattr(read_engine_client, "governance_digest", lambda _root: "a policy")

    def state(*_: object, **__: object) -> None:
        raise save_route._Passed("the core is asked")

    monkeypatch.setattr(save_route, "_state", state)
    manager = SimpleNamespace(
        _mutation_coordinator_for=lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: False))

    def why(command: str) -> str:
        with request_scope(owner_principal(surface="mcp")), pytest.raises(save_route._Passed) as passed:
            save_route._request(manager, tmp_path, command, "token", {}, key="key", public_key=None)  # type: ignore[arg-type]
        return str(passed.value)

    assert [why(command) for command in GATED] == ["the core is asked"] * len(GATED)
    return why


def test_python_saves_a_page_where_nobody_can_take_the_census_of_the_folders(
    before_the_page: Callable[[str], str], tmp_path: Path,
) -> None:
    """Catches a vault with an alias of a folder in which the core plans each save of a page, only to give it back at the
    commit: its owner waits for both writers at every save."""
    (tmp_path / "elsewhere").mkdir()
    notes = vault.kb_root(tmp_path) / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "Alias").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert [why(command) for why in (before_the_page,) for command in GATED] == [
        "folders_unsafe", "the core is asked", *["folders_unsafe"] * 3]


class Walks(list):
    """The walks of a vault, and its commit generation."""

    generation = 1


@pytest.fixture
def watched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], tuple[Any, Walks]]:
    """The check of the files of a save of a page or a row, and the walks that it makes."""
    from evermatter import save_state_notes, save_state_records
    from evermatter.governance import artifact_census

    registry = vault.kb_root(tmp_path) / "_Schema/invented.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("entries: {}\n", encoding="utf-8")
    walks, walk = Walks(), artifact_census.vault_listing
    monkeypatch.setattr(artifact_census, "vault_listing", lambda *a, **k: walks.append(a) or walk(*a, **k))
    monkeypatch.setattr(writer_lease, "commit_mark", lambda _root: SimpleNamespace(generation=walks.generation))
    named = {"collection": kbdir.managed_join("Records/Boats/_collection.md")}
    looks = {"page": functools.partial(save_state_notes.watch, tmp_path), "row": functools.partial(save_state_records.watch, tmp_path),
             "row of a named collection": functools.partial(save_state_records.watch, tmp_path, named)}
    return lambda of: (looks[of](), walks)


@pytest.mark.parametrize("of", ["page", "row"])
def test_the_files_of_a_save_are_walked_before_the_core_holds_the_store(watched, tmp_path: Path, of: str) -> None:
    """Catches a walk of the whole vault while every other writer waits for the save, and a save that no longer hears that
    a file or a registry changed beside the store."""
    beside = vault.kb_root(tmp_path) / ("Loose.md" if of == "page" else "Records/Odd shelf/_collection.md")
    beside.parent.mkdir(parents=True, exist_ok=True)
    stands, walks = watched(of)
    stands.look_again()
    looked = len(walks)
    assert stands() and len(walks) == looked, "the core waited for a walk"

    walks.generation = 2  # a writer of the vault committed, so only a walk can tell
    assert stands() and len(walks) == looked + 1
    stands.look_again()
    looked = len(walks)
    assert stands() and len(walks) == looked

    registry = vault.kb_root(tmp_path) / "_Schema/invented.yaml"
    kept = registry.read_bytes()
    registry.write_bytes(kept + b"# another\n")
    assert not stands() and len(walks) == looked, "a changed registry is found without a walk"
    registry.unlink()
    assert not stands()

    stands, _ = watched(of)
    beside.write_text("---\ntitle: Loose\n---\n", encoding="utf-8")
    stands.look_again()
    assert not stands(), "a file that another program put there before the core was asked"


def test_a_look_that_cannot_read_the_store_gives_the_save_to_python(tmp_path: Path) -> None:
    """Defect: the person gets the store's own error for a save that Python could have made."""
    answers = iter([["a page"]])

    def look() -> object:
        try:
            return next(answers)
        except StopIteration:
            raise connection.CollectionStoreUnavailable("the store is opening", "Try again.") from None

    stands = save_watch.Watch(tmp_path, look, lambda: (), lambda: ())
    assert not stands.look_again()


@pytest.mark.parametrize("of", ["page", "row", "row of a named collection"])
@pytest.mark.parametrize("folder", ["_Schema", "_Schema/packs"])
def test_a_new_registry_shows_after_the_look_at_the_files(watched, tmp_path: Path, of: str, folder: str) -> None:
    """Catches a row or a page that is stored under rules that somebody had replaced before its commit."""
    folder = vault.kb_root(tmp_path) / folder
    folder.mkdir(exist_ok=True)
    stands, _ = watched(of)
    assert stands.look_again() and stands()
    (folder / "another.yaml").write_text("entries: {}\n", encoding="utf-8")
    assert not stands()


@pytest.mark.parametrize(("others", "asked", "walks_inside"), [(0, 1, 0), (1, 2, 0), (2, 3, 0), (9, 3, 1)])
def test_a_save_that_waited_behind_others_looks_at_the_files_outside_its_turn(
    watched, others: int, asked: int, walks_inside: int,
) -> None:
    """Catches a walk of the vault that every other writer waits for when several people save at once, and a save that is
    sent round for as long as others save."""
    stands, walks = watched("page")
    asks, inside, stated = [], 0, {"file": {"staged": "an upload"}, "lifecycle": {"asked": "a place in the bin"}}

    def save(*_: object, budget_ms: int, state: object, looked_at: int | None = None, **_others: object) -> save_protocol.SaveReply:
        nonlocal inside
        asks.append(budget_ms)
        assert state == stated, "the file of the save got lost on the way round"
        walks.generation += len(asks) <= others  # the save that had the turn before this one
        if looked_at not in (None, walks.generation):
            return save_protocol.SaveReply(save_protocol.REFUSED, save_protocol.LOOKED_BEFORE)
        before = len(walks)
        assert stands()
        inside = len(walks) - before
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    route = SimpleNamespace(client=SimpleNamespace(save=save))
    reply = save_route._ask(route, "add_observation", {}, "a token", {"state": stated}, None, None, stands)
    assert (reply.status, len(asks), inside) == (save_protocol.SAVED, asked, walks_inside)
    assert max(asks) <= save_route.BUDGET_MS


def test_the_state_is_read_ahead_only_once_no_save_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a reading of the whole state that takes the processor from other saves, and one that never comes."""
    monkeypatch.setattr(save_route, "_FOLLOWED_SECONDS", 0.05)
    monkeypatch.setattr(save_route, "commands", lambda: ("create_note",))
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    running, read = save_route._Running(), threading.Event()
    monkeypatch.setattr(save_route, "_RUNNING", running)
    route = SimpleNamespace(_stale=threading.Event(), state=lambda _owners: read.set())
    with running.one():
        threading.Thread(target=save_route.Route._keep_fresh, args=(route,), daemon=True).start()
        save_route.Route.saved(route)
        with running.one():
            pass
        assert not read.wait(0.4), "the state was read while a save ran"
    assert read.wait(5)


def test_a_save_waits_for_no_more_of_the_reading_ahead_than_what_has_begun(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a reading of the whole state in one go, for which a save that comes meanwhile waits."""
    monkeypatch.setattr(save_route, "_FOLLOWED_SECONDS", 0.05)
    monkeypatch.setattr(save_route, "commands", lambda: ("create_note",))
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    running, begun, done = save_route._Running(), threading.Event(), []
    monkeypatch.setattr(save_route, "_RUNNING", running)

    def state(owners: tuple[str, ...]) -> None:
        done.extend(owners)
        begun.set()
        time.sleep(0.2)

    route = SimpleNamespace(_stale=threading.Event(), state=state)
    threading.Thread(target=save_route.Route._keep_fresh, args=(route,), daemon=True).start()
    save_route.Route.saved(route)
    assert begun.wait(5)
    with running.one():
        time.sleep(0.5)
        assert len(done) == 1, "another part was read while the save ran"
    until = time.monotonic() + 5
    while len(done) < len(save_route._PORTED["create_note"]) and time.monotonic() < until:
        time.sleep(0.02)
    assert sorted(done) == sorted(save_route._PORTED["create_note"])


def test_a_short_look_sends_no_save_round(watched) -> None:
    """Catches a row that waits again behind each other save, for the sake of files that take no walk to look at."""
    stands, walks = watched("row of a named collection")
    asks = []

    def save(*_: object, budget_ms: int, **others: object) -> save_protocol.SaveReply:
        asks.append(others)
        walks.generation += 1
        assert stands()
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    route = SimpleNamespace(client=SimpleNamespace(save=save))
    reply = save_route._ask(route, "add_record", {}, "a token", {"state": {}}, None, None, stands)
    assert reply.status == save_protocol.SAVED
    assert len(asks) == 1 and "looked_at" not in asks[0]
    assert walks and all(directory == kbdir.managed_join("_Schema") for _root, directory in walks)


@pytest.mark.parametrize("needs", ["a title", "a title that the files do not settle", "nothing"])
def test_a_row_gets_the_files_that_its_link_may_name_once_the_core_asks(monkeypatch: pytest.MonkeyPatch, needs: str) -> None:
    """Catches a walk of the vault for a row without such a link, a link that is stored as if no file had its name, a later
    ask that lost the rest of the row's state, and a core that is asked for ever."""
    from evermatter import save_state_links

    walks, asks = [], []
    monkeypatch.setattr(save_state_links, "loose", lambda _root, titles: walks.append(titles) or {"Quay.md": "Quay"})
    began = {"record": {"trail": "as it began"}, "links": {"layout": "as it began", "loose": None}}

    def save(*_: object, state: dict[str, dict], **__: object) -> save_protocol.SaveReply:
        asks.append(state)
        if needs != "nothing" and (state["links"]["loose"] is None or needs != "a title"):
            return save_protocol.SaveReply(save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=["[[Quay]]"])
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    route = SimpleNamespace(client=SimpleNamespace(save=save), root=Path(), titles="those of the last save")
    reply = save_route._ask(route, "add_record", {}, "a token", {"state": began}, None, None)
    assert (reply.status == save_protocol.SAVED) is (needs != "a title that the files do not settle")
    assert walks == ([] if needs == "nothing" else ["those of the last save"])
    assert asks[0] == began
    assert asks[1:] == [{**began, "links": {"layout": "as it began", "loose": {"Quay.md": "Quay"}}}] * len(walks)


def test_what_follows_an_earlier_save_waits_for_the_next_one(watched, tmp_path: Path) -> None:
    """Catches a second save of one person that is sent round by the writing of the first one's files, which moves the commit
    generation at each step, until the vault is walked inside its turn."""
    from evermatter.vault_store import projector

    stands, _ = watched("page")

    def save(*_: object, **__: object) -> save_protocol.SaveReply:
        with pytest.raises(projector.BoundaryBusy), projector._holding_boundary(tmp_path, "the next step"):
            pass
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    with projector._holding_boundary(tmp_path, "a step"):
        pass
    route = SimpleNamespace(client=SimpleNamespace(save=save))
    assert save_route._ask(route, "add_observation", {}, "a token", {}, None, None, stands).status == save_protocol.SAVED
    with projector._holding_boundary(tmp_path, "a step after the save"):
        pass


def test_saves_without_a_pause_do_not_keep_the_files_of_earlier_ones_back(tmp_path: Path, monkeypatch) -> None:
    """Catches files that stay old, and a person's edits that wait, for as long as the saves of several people overlap."""
    now = [100.0]
    monkeypatch.setattr(mutation_lock, "time", SimpleNamespace(**{**vars(mutation_lock.time), "monotonic": lambda: now[0]}))
    boundary = writer_lease.active_manager()._mutation_coordinator_for(tmp_path)
    turned, held_back, longest = [], 0.0, 0.0
    with contextlib.ExitStack() as saves:
        for _ in range(60):  # a save begins at each half second, and none ends
            saves.enter_context(boundary.coming())
            turned.append(boundary.waiter_count() == 0)
            held_back = 0.0 if turned[-1] else held_back + 0.5
            longest = max(longest, held_back)
            now[0] += 0.5
    assert longest <= mutation_lock.COMING_HOLDS_SECONDS and not turned[0]
    assert any(all(turned[at:at + 3]) for at in range(len(turned))), "no turn is long enough for work that asks each second"
    assert boundary.waiter_count() == 0


@pytest.mark.skipif(os.name == "nt", reason="the signal between processes is a POSIX shared lock")
def test_a_save_on_its_way_raises_no_signal_to_other_processes(tmp_path: Path) -> None:
    """Catches a sign that hides the core's own wait: while this process holds the signal, it cannot see who else does."""
    boundary = writer_lease.active_manager()._mutation_coordinator_for(tmp_path)
    state = mutation_lock._state_for(boundary.lock_path)

    def background() -> None:
        with contextlib.suppress(cli_ops.OpError), boundary.hold(timeout_seconds=1.0, holder_kind="background"):
            pass

    seen = []
    # Another handle holds the lock, as the core does, so the background work asks for it again and again.
    with closing(mutation_lock._open_lock_handle(boundary.lock_path)) as core, boundary.coming():
        mutation_lock.fcntl.flock(core.fileno(), mutation_lock.fcntl.LOCK_EX)
        thread = threading.Thread(target=background)
        thread.start()
        while thread.is_alive():
            seen.append(state.signal_handle is not None)
            thread.join(0.02)
    assert len(seen) > 5 and not any(seen)


def test_a_save_whose_files_changed_is_not_put_to_the_core(watched, tmp_path: Path) -> None:
    """Catches a turn that the core takes in vain while the others wait."""
    stands, _ = watched("page")
    (vault.kb_root(tmp_path) / "Loose.md").write_text("---\ntitle: Loose\n---\n", encoding="utf-8")
    reply = save_route._ask(SimpleNamespace(client=None), "add_observation", {}, "a token", {}, None, None, stands)
    assert (reply.status, reply.reason) == (save_protocol.REFUSED, "conflict")


#: A save of a page, of a row, and of what Python stores without a look at the manifest or the corpus.
GATED = ("add_observation", "add_record", "save_episode", "save_source", "save_evidence")


@pytest.mark.parametrize(("rules", "passed"), [
    ("excluded: [Private]\n", "excluded_pages"), ("readonly: [Archive]\n", "the core is asked"),
])
def test_python_saves_for_a_vault_that_excludes_a_folder(
    rules: str, passed: str, before_the_page: Callable[[str], str], tmp_path: Path,
) -> None:
    """Catches a core that links a new page to one in an excluded folder, or that takes a name for held or ambiguous
    because a page there has it. Python lets no name lead to such a page, and the core reads the names of every page."""
    path = access.access_config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rules, encoding="utf-8")
    assert [before_the_page(command) for command in GATED] == [passed] * len(GATED)


def test_python_refuses_a_page_while_nobody_can_read_the_activation_manifest(
    before_the_page: Callable[[str], str], tmp_path: Path,
) -> None:
    """Catches a page that the core saves while Python's own save would refuse it for the manifest."""
    path = activation_manifest.manifest_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[an invented list that never ends")
    with pytest.raises(activation_manifest.ActivationManifestError):
        activation_manifest.load_manifest(tmp_path)
    assert [before_the_page(command) for command in GATED] == ["activation_manifest"] + ["the core is asked"] * 4


def test_python_refuses_pages_and_sources_while_the_governance_catalog_does_not_open(
    before_the_page: Callable[[str], str], tmp_path: Path,
) -> None:
    """Catches a page or a source that the core saves and that a catalog which must hold it never hears of."""
    path = governance_store.sidecar_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"An invented text where the catalog should be." * 40)
    with pytest.raises(catalog_publication.CatalogPublicationError, match="cannot be opened"):
        catalog_publication.prepare_planned_markdown_batch(tmp_path, writes=())
    assert [before_the_page(command) for command in GATED] == [
        "governance_catalog", "the core is asked", *["governance_catalog"] * 3]


def test_a_page_goes_to_the_core_while_the_corpus_is_not_read_yet(
    before_the_page: Callable[[str], str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a save that waits after a start, or after a wide change, for a corpus that only Python's own save judges by,
    and a save that pays for the walk of the vault by which that corpus is found."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    monkeypatch.setattr(runtime, "on_store_thread", lambda _root: True)
    semantic_contract.reset_corpus_context_cache()

    def built(*_given: object, **_more: object) -> None:
        raise AssertionError("the route asked for the corpus")

    monkeypatch.setattr(semantic_contract, "_build_corpus_context_with_census", built)
    assert [before_the_page(command) for command in GATED] == ["the core is asked"] * len(GATED)


def test_the_status_says_what_the_serving_process_counted(
    state_dir: Path, sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a status that shows its own process's zeros for the service's saves, and one that fails on the count of
    a command that only a later release sends."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_SAVE_EPISODE", "on")
    off, on = {"state": "off"}, {"state": "on"}
    assert resource_status.collect()["save_core"] == {
        "as_of": None, "commands": {**dict.fromkeys((*PORTED, *SETTINGS), off), "save_episode": on}, "not_ready": save_route.not_ready()}

    # The count without an operation is of an earlier release.
    for labels, saves in ((("save_episode", {"by": "core"}), 2), (("save_episode", {"operation": "save_episode", "by": "core"}), 1),
                          (("save_episode", {"operation": "save_episode", "by": "python", "reason": "no_lease"}), 1),
                          (("edit_note", {"operation": "edit_note set_tags", "by": "core"}), 2),
                          (("edit_note", {"operation": "edit_note replace_text", "by": "core"}), 4),
                          (("edit_note", {"operation": "edit_note replace_text", "by": "python", "reason": "no_lease"}), 1),
                          (("memory_settings", {"operation": "notice", "by": "core"}), 2),
                          (("memory_settings", {"operation": "notice", "by": "python", "reason": "differs"}), 1),
                          (("a_later_command", {"operation": "a_later_command", "by": "core"}), 9)):
        metrics.inc_counter(save_route.SAVES_METRIC, {"command": labels[0], **labels[1]}, saves)
    for operation, found, files in (("notice", "equal", 2), ("notice", "different", 1), ("timezone", "equal", 5)):
        metrics.inc_counter(save_route.READ_BACK_METRIC, {"command": "memory_settings", "operation": operation, "found": found}, files)
    for took in (8, 30, 40):
        metrics.observe_duration_ms(save_route.TURN_METRIC, took, {"command": "save_episode"})
    metrics.observe_duration_ms(save_route.HANDED_BACK_METRIC, 12, {"command": "save_episode"})
    metrics.save_snapshot(state_dir)

    said = resource_status.collect()["save_core"]
    assert said["as_of"] == int(metrics.snapshot_path(state_dir).stat().st_mtime)
    unused = {**off, "core": 0, "python": {}, "operations": {}, "turn_ms": None, "handed_back_ms": None}
    assert said["commands"] == {
        **dict.fromkeys(PORTED, unused),
        "configure_memory": {**unused, "read_back": {}},
        "memory_settings": {**unused, "core": 2, "python": {"differs": 1}, "operations": {"notice": {"core": 2, "python": {"differs": 1}}},
                            "read_back": {"notice": {"equal": 2, "different": 1}, "timezone": {"equal": 5}}},
        "edit_note": {**unused, "core": 6, "python": {"no_lease": 1}, "operations": {
            "edit_note set_tags": {"core": 2, "python": {}}, "edit_note replace_text": {"core": 4, "python": {"no_lease": 1}}}},
        "save_episode": {**on, "core": 3, "python": {"no_lease": 1}, "operations": {"save_episode": {"core": 3, "python": {"no_lease": 1}}},
                         "turn_ms": {"saves": 3, "mean": 26.0, "p50_below": 50, "max_below": 50},
                         "handed_back_ms": {"saves": 1, "mean": 12.0, "p50_below": 25, "max_below": 25}},
    }
    counts = "3 saves by the core, 1 by Python (no_lease 1), each 12.0 ms later on average because the core was asked first"
    edits = ("edit_note: off, 6 saves by the core, 1 by Python (no_lease 1); edit_note replace_text 4 by the core, 1 by Python; "
             "edit_note set_tags 2 by the core, 0 by Python")
    settings = ("memory_settings: off, 2 saves by the core, 1 by Python (differs 1); notice 2 by the core, 1 by Python; "
                "read back notice 1 different, 2 equal; timezone 5 equal")
    lines = save_route.lines(said)
    assert sorted(lines) == [edits, settings, f"save_episode: on, {counts}"]
    # After its switch went off, the owner still sees that the core saved here.
    said["commands"]["save_episode"]["state"] = "off"
    assert sorted(save_route.lines(said)) == [edits, settings, f"save_episode: off, {counts}"]


def test_a_command_whose_saves_the_audit_cannot_judge_is_shown_as_not_ready(
    state_dir: Path, sound_sqlite: None, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a clean audit that is read as proof for a save that no rule of it judges, a switch that does not say which saves
    the service goes on making, and one that calls this a failure: a script would then stop, though the command is on."""
    lacking = save_route.not_ready()
    assert {*PORTED} - lacking.keys() == {"save_episode", "add_plan_item", "edit_plan_item"}
    assert lacking["add_observation"] == ["replaces", "why"]
    assert "fill_row" in lacking["edit_note"] and "replace_text" not in lacking["edit_note"]
    assert lacking["add_record"] == ["new_collection", "held", "sensitivity", "options"]
    assert (lacking["create_note"], lacking["change_records"]) == (["vocabulary_decision"], ["records.retract"])
    assert {*lacking["manage_memory_file"]} == {
        "files.delete.recursive", "files.delete.allow_curated", "files.move.fields", "files.move.promotion_reason", "files.move.validate_only"}
    assert lacking["manage_packs"] == ["pack.export.to"]
    assert {*lacking["connect_memory"]} == {
        f"connections.create_entity.{name}" for name in ("entity_family", "registry_scope", "facets", "ref")}
    assert {*lacking["schema_memory"]} == {
        *(f"schema.save.{name}" for name in ("name", "registry_scope", "review", "vocabulary_ref", "vocabulary_fingerprint")),
        "schema.restore.registry_scope", "schema.restore.review"}
    assert (lacking["save_source"], lacking["save_evidence"]) == (["upload", "sensitivity"], ["upload", "sensitivity", "options"])

    assert cli.main(["save-core", "on", "add_record", "save_episode"]) == 0
    assert ("\nadd_record: the service goes on making the saves with new_collection, held, sensitivity, options, because the daily audit "
            "has no rule for them\n") in capsys.readouterr().out
    record, recap = sorted(save_route.lines(save_route.status()))
    assert "the service makes new_collection, held, sensitivity, options itself, because the daily audit has no rule for it" in record
    assert "no rule" not in recap


#: The edits that the audit judges by their requests, so the core may make them.
JUDGED_EDITS = (
    "replace_text", "replace_section append", "replace_section prepend", "replace_section replace", "set_tags", "set_fields",
    "edit_observation", "edit_observation links", "supersede_observation", "link_observation",
)


@pytest.mark.parametrize("operation", save_route._ACCEPTED["edit_note"])
def test_the_core_gets_only_the_edits_that_the_audit_judges(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    """Catches a kind of edit that the core makes wrong each day while every audit is clean, because none has a rule for it."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_EDIT_NOTE", "on")
    action, _, more = operation.partition(" ")
    wire = {"action": action, **({"links": []} if more == "links" else {"position": more} if more else {})}
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: ("edit_note", wire))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    leaf = SimpleNamespace(name="edit_memory", leaf=lambda *_: "python")
    made, _ = save_route.run(SimpleNamespace(), leaf, (Path(),), {}, key=None, public_key=None)
    assert made == ("core" if operation in JUDGED_EDITS else "python")


def _declared(command: str) -> Iterator[str]:
    """The arguments that the registry declares for the saves of ``command``, and the parts of one that has a model."""
    def models(annotation: Any) -> list[type[BaseModel]]:
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return [annotation]
        return [model for part in typing.get_args(annotation) for model in models(part)]

    for name, field in save_route.arguments(command).items():
        parts = [part for model in models(field.annotation) for part in model.model_fields]
        yield from (f"{name}.{part}" for part in parts) if parts else (name,)


@pytest.mark.parametrize("command", save_audit.JUDGED)
def test_each_argument_of_a_command_is_judged_or_named_or_left_to_python(command: str) -> None:
    """Catches a new argument that goes to the core while no audit ever says that it did not look at it."""
    rule = save_audit.JUDGED[command]
    told = (*rule.arguments, *rule.named, *rule.left_to_python)
    assert sorted(told) == sorted(_declared(command))
    assert {f"request.{name}" for name in rule.named} <= {*save_audit.NOT_COMPARED}


@pytest.mark.parametrize(("command", "name", "value"), [
    *((command, name, {}) for command, rule in save_audit.JUDGED.items()
      for name in dict.fromkeys(each.partition(".")[0] for each in rule.left_to_python) if name != "new_collection"),
    *((command, "colour", "red") for command in save_audit.JUDGED),  # an argument that the table does not know yet
])
def test_the_core_gets_no_save_with_an_argument_that_the_audit_has_no_rule_for(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str, name: str, value: Any,
) -> None:
    """Catches a wrong save that no audit can see, because what was wrong is in an argument that no rule reads."""
    public = save_route._OPERATIONS.get(command, command)
    monkeypatch.setattr(save_route, "_OPEN", (public,))
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{public.upper()}", "on")
    monkeypatch.setattr(save_route, "arguments", lambda each, known=save_route.arguments: {**known(each), "colour": "declared"})
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    door = next(door for door, carried in save_route._CARRIED.items() if public in carried)

    def made(**more: Any) -> tuple[str, list[str]]:
        tool, wire = _spelled(public)
        wire = {**wire, **more} if public == command else {"operation": command, "arguments": more}
        monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (tool, wire))
        counted: list[str] = []
        monkeypatch.setattr(save_route.metrics, "inc_counter", lambda _name, labels: counted.append(labels["reason"]))
        by, _ = save_route.run(SimpleNamespace(), SimpleNamespace(name=door, leaf=lambda *_: "python"), (Path(),), {},
                               key=None, public_key=None)
        return by, counted

    assert made(**{name: value}) == ("python", ["argument_unproven"])
    assert made(**{name: None}) == made(**dict.fromkeys(save_audit.JUDGED[command].named, "x")) == ("core", [])


def test_python_makes_the_saves_that_the_audit_could_mostly_not_judge(
    tmp_path: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches an operation that stays with the core although each night's audit judges almost none of its saves, and one that takes
    the other operations of its command along."""
    for command in ("edit_note", "create_note"):
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    assert sent_to_the_core(tmp_path) == {"edit_note", "create_note"}
    edit = save_audit.operation_of("edit_note", _spelled("edit_note")[1])
    given_back = {edit}
    monkeypatch.setattr(save_audit, "mostly_unjudged", lambda root: given_back if root == tmp_path.resolve() else set())
    assert sent_to_the_core(tmp_path) == {"create_note"}
    given_back = {"edit_note supersede_observation"} - {edit}
    assert sent_to_the_core(tmp_path) == {"edit_note", "create_note"}


def test_the_switch_names_a_command_that_the_audits_gave_back(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a switch that says "on" for a command whose saves all stay with the service, and one that fails, blames a command
    or says nothing because it cannot tell which vault is meant."""
    line = ("edit_note set_tags: the service goes on making all these saves, because the daily audits could judge fewer than half of "
            "them by their requests\n")
    asked = []
    monkeypatch.setattr(save_audit, "mostly_unjudged", lambda root: asked.append(root) or frozenset({"edit_note set_tags", "create_note"}))
    monkeypatch.setattr(vault, "resolve_local_vault", lambda: tmp_path)
    assert cli.main(["save-core", "on", "edit_note", "add_plan_item"]) == 0
    assert (line in capsys.readouterr().out, asked) == (True, [tmp_path])
    assert cli.main(["save-core", "off", "edit_plan_item"]) == 0
    assert line not in capsys.readouterr().out

    def unknown() -> Path:
        raise RuntimeError("this is no vault")

    for resolve in (lambda: None, unknown):
        monkeypatch.setattr(vault, "resolve_local_vault", resolve)
        assert cli.main(["save-core", "on", "edit_plan_item"]) == 0
        _on, said, rest = capsys.readouterr().out.split("\n")
        assert "EVERMATTER_VAULT_PATH" in said and "edit_plan_item" not in said and not rest
        assert cli.main(["save-core", "off", "edit_plan_item"]) == 0
        assert capsys.readouterr().out.count("\n") == 1


@pytest.mark.reads_repository_docs
def test_the_scope_names_every_form_that_stays_in_python() -> None:
    """Catches a form that the release holds back and that the scope, where its date stands, does not name."""
    repository = Path(__file__).parents[1]
    scope, = (repository / "openspec" / "changes").rglob("*move-the-evermatter-core-to-rust/core-scope.md")
    rows = [row.split("|") for row in scope.read_text(encoding="utf-8").splitlines() if row.startswith("|")]
    held = [what for _, what, state, *_ in rows if state.strip().startswith("Python")]
    assert {(command, name) for command, names in save_route.not_ready().items() for name in names
            if not any(f"`{command}`" in what and f"`{name}`" in what for what in held)} == set()


def test_every_command_that_a_release_opens_has_a_rule_of_the_audit() -> None:
    """Catches a release that opens a command without a rule: the switch says "on", and the core gets none of its saves."""
    for command in save_route._OPEN:
        operations = {*save_route._operations(command)}
        assert operations - {*save_route._unjudged_operations(command)}, f"the core gets no operation of {command}"


def test_a_save_tells_the_audit_first_since_when_this_release_makes_saves(
    tmp_path: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches saves of this release that the audit takes for those of another one, and a save that fails over that note."""
    monkeypatch.setattr(save_route, "_ANNOUNCED", set())
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}EDIT_NOTE", "on")
    tokens, noted = [], save_audit.note_release
    monkeypatch.setattr(save_route.save_protocol, "new_token", lambda made=save_route.save_protocol.new_token: tokens.append(
        save_audit._release_since(tmp_path.resolve())) or made())

    def refused(_root: Path) -> None:
        raise OSError("no room")

    monkeypatch.setattr(save_audit, "note_release", refused)
    assert sent_to_the_core(tmp_path) == {"edit_note"}
    monkeypatch.setattr(save_audit, "note_release", noted)
    assert sent_to_the_core(tmp_path) == {"edit_note"}
    assert tokens[0] is None and tokens[-1] is not None


@pytest.mark.parametrize(("name", "public", "wire", "proven"), [
    ("edit_memory", "edit_note", {"action": "replace_section", "heading": "Tides", "new_text": "Low"}, "replace_section append"),
    ("edit_memory", "edit_note", {"action": "replace_section", "heading": "Tides", "new_text": "Low", "position": "replace"},
     "replace_section replace"),
    ("observe_memory", "edit_note", {"action": "remove_observation", "observation": "x"}, "remove_observation"),
    ("record_memory", "add_record", {"collection": "Harbor works", "item": {}, "new_collection": {"title": "Harbor works"}},
     "new_collection"),
    ("plan_memory", "edit_plan_item", {"plan_item": "x", "status": "done"}, "status"),
    ("manage_memory_file", "manage_memory_file", {"operation": "files.move", "arguments": {}}, "files.move"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_python_makes_an_operation_that_no_real_request_proved(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, name: str, public: str, wire: dict, proven: str,
) -> None:
    """Catches a kind of edit that goes to the core because real requests of another kind of the same command were equal."""
    monkeypatch.setattr(save_route, "_OPEN", (public,))
    monkeypatch.setattr(save_route, "not_ready", dict)
    monkeypatch.setenv(f"EVERMATTER_SAVE_CORE_{public.upper()}", "on")
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (public, wire))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})

    def counted() -> int:
        return sum(entry["value"] for entry in metrics.snapshot()["counters"]
                   if entry["labels"] == {"command": public, "operation": save_audit.operation_of(public, wire), "by": "python",
                                          "reason": "operation_unproven"})

    def made() -> tuple[str, int]:
        before, leaf = counted(), SimpleNamespace(name=name, leaf=lambda *_: "python")
        by, _ = save_route.run(SimpleNamespace(), leaf, (Path(),), {}, key=None, public_key=None)
        return by, counted() - before

    assert made() == ("core", 0)
    accepted = save_route._ACCEPTED[public]
    monkeypatch.setitem(save_route._ACCEPTED, public, tuple(each for each in accepted if each != proven))
    assert made() == ("python", 1)
    monkeypatch.setitem(save_route._ACCEPTED, public, (proven,))
    assert made() == ("core", 0)


def test_an_operation_without_its_proof_holds_back_no_other_one(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a rare operation that keeps every save of its command with Python, and one that goes to the core with the rest."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_EDIT_NOTE", "on")
    monkeypatch.setitem(save_route._ACCEPTED, "edit_note", tuple(
        each for each in save_route._ACCEPTED["edit_note"] if each != "set_tags"))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    edits = [{"action": "replace_text", "old_text": "Low", "new_text": "High"}, {"action": "set_tags", "tags": ["tide"]}]
    made = []
    for wire in edits:
        monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_, wire=wire: ("edit_note", {"note": "Tide log", **wire}))
        leaf = SimpleNamespace(name="edit_memory", leaf=lambda *_: "python")
        made.append(save_route.run(SimpleNamespace(), leaf, (Path(),), {}, key=None, public_key=None)[0])
    assert made == ["core", "python"]


@pytest.mark.parametrize(("command", "request_", "operation"), [
    ("edit_note", {"action": "replace_section", "position": None}, "edit_note replace_section append"),
    ("edit_note", {"action": "an invented one"}, "edit_note"),
    ("edit_note", {"action": ["set_tags"]}, "edit_note"),
    ("edit_note", None, "edit_note"),
    ("manage_memory_file", {"operation": "files.move", "arguments": {}}, "manage_memory_file files.move"),
    ("manage_memory_file", {"operation": "files.move"}, "manage_memory_file"),
    ("manage_memory_file", {"operation": "an invented one", "arguments": {}}, "manage_memory_file"),
    ("create_note", {"title": "x"}, "create_note"),
    ("save_source", {"content": "x"}, "save_source text"),
    ("save_source", {"files": [{"file_id": "x"}]}, "save_source files"),
    ("save_evidence", {"text": "x", "files": []}, "save_evidence text"),
    ("save_evidence", {"files": [{"file_id": "x"}]}, "save_evidence files"),
    ("edit_plan_item", {"changes": {"title": "x"}, "status": None}, "edit_plan_item changes"),
    ("edit_plan_item", {"changes": {"title": "x"}, "status": "done"}, "edit_plan_item status"),
])
def test_a_save_counts_under_a_name_that_this_release_knows(command: str, request_: Any, operation: str) -> None:
    """Catches a word of a caller that becomes a label of the counts, and a request without a form that ends the save."""
    assert save_audit.operation_of(command, request_) == operation


def test_every_edit_that_a_caller_can_ask_for_has_a_name_in_the_list_of_the_accepted_ones() -> None:
    """Catches an action that Python makes for each caller, because its name is missing here or written otherwise."""
    actions = public_surface.public_surface().tools["edit_note"].model.model_fields["action"].annotation.__args__
    assert {each.split()[0] for each in save_route._ACCEPTED["edit_note"]} == set(actions)


def test_an_append_to_a_file_stays_with_python() -> None:
    """Catches the one ported change of a file without a proven way back that goes to the core with the four others."""
    files = {operation for operation, public in save_route._OPERATIONS.items() if public == "manage_memory_file"}
    assert files - {*save_route._ACCEPTED["manage_memory_file"]} == {"files.append"}


@pytest.mark.parametrize(("command", "operation", "arguments", "maker"), [
    ("manage_memory_file", "files.delete", {"path": "Papers/Bell.md", "confirm": True}, "core"),
    ("manage_memory_file", "files.delete", {"path": "Papers", "confirm": True, "recursive": True}, "argument_unproven"),
    ("manage_memory_file", "files.delete", {"path": "Papers/Bell.md", "confirm": True, "allow_curated": True}, "argument_unproven"),
    ("manage_memory_file", "files.recover", {"trash_path": "Bin/Bell.md", "restore_path": "Papers/Bell.md"}, "core"),
    ("manage_memory_file", "files.move", {"old_path": "Papers/Bell.md", "new_path": "Papers/Horn.md"}, "core"),
    ("manage_memory_file", "files.move", {"old_path": "Papers/Bell.md", "new_path": "Papers/Horn.md", "validate_only": True}, "argument_unproven"),
    ("manage_memory_file", "files.classify", {"path": "Papers/Bell.md", "sensitivity": ["identity"]}, "core"),
    ("manage_memory_file", "files.append", {"path": "Papers/Bell.md", "content": "x"}, "operation_unproven"),
    ("manage_packs", "pack.export", {"pack": "bells", "selection": {}}, "core"),
    ("manage_packs", "pack.export", {"pack": "bells", "selection": {}, "to": "out"}, "argument_unproven"),
    ("schema_memory", "schema.save", {"subject": "bells", "proposal": {}, "expected_hash": "none", "why": "New."}, "core"),
    ("schema_memory", "schema.save", {"subject": "bells", "proposal": {}, "registry_scope": "own"}, "argument_unproven"),
    ("schema_memory", "schema.restore", {"subject": "bells", "version": "1", "expected_hash": "none", "why": "Old."}, "core"),
    ("schema_memory", "schema.restore", {"subject": "bells", "version": "1", "review": "seen"}, "argument_unproven"),
    ("schema_memory", "schema.bind_project", {"project": "bells", "target": "/srv/bells"}, "core"),
    ("schema_memory", "schema.unbind_project", {"target": "/srv/bells"}, "core"),
])
def test_the_core_gets_the_saves_of_the_write_door_that_have_a_rule(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str, operation: str, arguments: dict, maker: str,
) -> None:
    """Catches a deletion, a move or an export in a form that no rule of the audit reads, and that the core makes nevertheless
    in the release as it ships, and one with a rule that the core never gets."""
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    counted: list[str] = []
    monkeypatch.setattr(save_route.metrics, "inc_counter", lambda _name, labels: counted.append(labels["reason"]))
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (
        public_surface.DOORS["write"], {"operation": operation, "arguments": arguments}))
    made = save_route.run(SimpleNamespace(), SimpleNamespace(name=command, leaf=lambda *_: "python"), (Path(),), {},
                          key=None, public_key=None)[0]
    assert (made, counted) == (("core", []) if maker == "core" else ("python", [maker]))


@pytest.mark.parametrize(("operation", "more", "asked"), [
    ("retract", {"item_id": "a.b"}, True), ("discard", {"held": "x"}, False), ("bulk_upsert", {"rows": []}, False)])
def test_the_core_gets_the_operations_of_the_write_door_that_it_ports(
    sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch, operation: str, more: dict, asked: bool,
) -> None:
    """Catches an operation that reaches the core under the name of another one, and a call that the core gets in a
    spelling that no caller of the door can send."""
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    sent, leaf = [], functools.wraps(command.leaf)(lambda *_, **__: "python")
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_CHANGE_RECORDS", "on")
    monkeypatch.setattr(save_route, "_save", lambda _manager, _root, public, wire, *_, **__: sent.append((public, wire)) or {"leaf_result": "core"})
    given = {"collection": "Harbor works", "why": "An invented reason.", **more}

    made, _ = save_route.run(
        SimpleNamespace(), SimpleNamespace(name=command.name, leaf=leaf), (Path(),), {"action": operation, **given}, key=None, public_key=None)

    assert (made, sent) == (("core", [("change_records", {"operation": f"records.{operation}", "arguments": given})]) if asked
                            else ("python", []))


@pytest.mark.parametrize(("command", "door", "wire"), [
    ("change_records", "record_memory", {"operation": "records.retract", "arguments": {"collection": "Harbor works", "why": "Twice."}}),
    ("manage_memory_file", "manage_memory_file", {"operation": "files.recover", "arguments": {"path": "Notes/Bell.md"}}),
])
def test_the_core_gets_an_operation_of_the_write_door_without_the_arguments_that_have_no_rule(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str, door: str, wire: dict,
) -> None:
    """Catches a release that opens such an operation, and then sends the core a save with an argument that no rule of the
    audit reads: the write door carries the operation's arguments in one of its own."""
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    monkeypatch.setattr(save_route, "_OPEN", (command,))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    monkeypatch.setitem(save_audit.JUDGED, wire["operation"], save_audit.Judged((*wire["arguments"],), ("detail",)))
    counted: list[str] = []
    monkeypatch.setattr(save_route.metrics, "inc_counter", lambda _name, labels: counted.append(labels["reason"]))
    own = f"{wire['operation']}."
    lacking = [name.removeprefix(own) for name in save_route.not_ready()[command] if name.startswith(own)]
    assert lacking and {*wire["arguments"]}.isdisjoint(lacking)

    def made(**more: Any) -> str:
        monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (
            public_surface.DOORS["write"], {**wire, "arguments": {**wire["arguments"], **more}, "detail": "full"}))
        return save_route.run(SimpleNamespace(), SimpleNamespace(name=door, leaf=lambda *_: "python"), (Path(),), {},
                              key=None, public_key=None)[0]

    for name in lacking:
        assert (made(**{name: "x"}), counted.pop()) == ("python", "argument_unproven")
    assert (made(), counted) == ("core", [])


def test_each_operation_of_the_write_door_is_judged_by_a_rule_of_its_own(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a rule for one operation that speaks for the others of its command too: an operation that no audit judges then
    goes to the core, and so does an argument that the rule of another operation reads."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_MANAGE_MEMORY_FILE", "on")
    monkeypatch.setattr(save_route, "_OPEN", ("manage_memory_file",))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})
    monkeypatch.setattr(save_audit, "JUDGED", {
        "files.delete": save_audit.Judged(("path", "confirm"), ()),
        "files.recover": save_audit.Judged(("trash_path",), ()),
        "files.append": save_audit.Judged(("path", "content"), ()),  # this release does not accept it
    })
    counted: list[str] = []
    monkeypatch.setattr(save_route.metrics, "inc_counter", lambda _name, labels: counted.append(labels["reason"]))

    def made(operation: str, **given: Any) -> str:
        monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (
            public_surface.DOORS["write"], {"operation": operation, "arguments": given}))
        by = save_route.run(SimpleNamespace(), SimpleNamespace(name="manage_memory_file", leaf=lambda *_: "python"), (Path(),), {},
                            key=None, public_key=None)[0]
        return counted.pop() if counted else by

    assert made("files.delete", path="Notes/Bell.md", confirm=True) == "core"
    assert made("files.recover", trash_path="Bin/Bell.md") == "core"
    assert made("files.recover", path="Notes/Bell.md") == "argument_unproven"
    for unproven in ("files.move", "files.classify", "files.append"):
        assert made(unproven, path="Notes/Bell.md") == "operation_unproven"
    lacking = save_route.not_ready()["manage_memory_file"]
    assert lacking[:2] == ["files.move", "files.classify"] and "files.append" not in lacking
    assert {"files.recover.path", "files.delete.recursive"} <= {*lacking} and "files.delete.path" not in lacking


@pytest.mark.parametrize(("pages", "placeless", "asked"), [(2, "", 3), (9, "", 1 + save_route._ASKS_AGAIN), (2, "Page 0.md", 2)],
                         ids=["found", "too many", "a page without a place"])
def test_the_core_is_asked_again_with_the_places_that_it_lacked(pages: int, placeless: str, asked: int) -> None:
    """Catches a first save after a start that the core never makes, one that is sent on under a new token and so could
    stand twice, one whose later ask has nobody to confirm it at its commit, and one that asks for places for ever."""
    lacking, asks = [f"Page {number}.md" for number in range(pages)], []

    def confirm(_fencing_token: int) -> str:
        return "a policy"

    def place(_moves: object, _until: float) -> tuple[str, None]:
        return "all", None

    def save(
        _command: str, _wire: dict, *, token: str, budget_ms: int, state: dict[str, dict], confirm: object, place: object,
    ) -> save_protocol.SaveReply:
        asks.append((token, budget_ms, confirm, place))
        assert state["file"] == held, "a later ask lost the file of the save"
        if missing := [page for page in lacking if page not in state]:
            return save_protocol.SaveReply(save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=missing[:1])
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    held, known = {"path": "a staged file"}, dict[str, dict]()

    def state(_owners: tuple[str, ...], pages: list[str], _files: object) -> dict[str, dict]:
        known.update({page: {} for page in pages if page != placeless})
        return {**known}

    route = SimpleNamespace(client=SimpleNamespace(save=save), state=state)
    reply = save_route._ask(route, "add_observation", {}, "a token", {"state": {"file": held}}, confirm, place)

    assert (reply.status == save_protocol.SAVED) is (asked == pages + 1 and not placeless)
    assert len(asks) == asked
    assert {(token, asker, placer) for token, _budget, asker, placer in asks} == {("a token", confirm, place)}
    assert max(budget for _token, budget, *_asker in asks) <= save_route.BUDGET_MS


def test_a_governance_store_that_another_write_locks_sends_the_save_to_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a save that is refused before Python tried it, and a core that waits in its transaction for an answer
    that never comes. The store tells of its lock with a cut, which is no `Exception`."""
    def busy(*_: object, **__: object) -> str:
        raise governance_store.GovernanceStoreBusy

    route = SimpleNamespace(state=busy, client=SimpleNamespace(save=lambda *_, **__: save_protocol.SaveReply(
        save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=["Page.md"])))
    assert save_route._ask(route, "add_observation", {}, "a token", {}, busy, busy).reason == save_protocol.UNPLACED
    assert save_protocol._confirmed({"op": "confirm", "fencing_token": 1}, busy, None)["holds"] is False
    monkeypatch.setattr(save_route, "_request", busy)
    with pytest.raises(save_route._Passed, match="^error$"):
        save_route._save(SimpleNamespace(), Path(), "add_observation", {}, "a token", key="key", public_key=None)


@pytest.mark.parametrize("by", ["core", "core refused", "only python"])
def test_the_files_of_a_save_are_held_once_around_both_writers(
    by: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches an upload that is claimed twice when the core gives its save back, a file that is let go before Python
    has kept it, and a save of the core after which nobody does the late steps of a file."""
    steps: list[str] = []
    file = None if by == "only python" else {"path": "a staged file"}

    @contextmanager
    def hold(_manager: object, root: Path, wire: Mapping[str, object]) -> Iterator[save_route.Filed]:
        assert (root, wire["files"]) == (tmp_path.resolve(), ["an upload"])
        steps.append("held")
        yield save_route.Filed(file, lambda terminal: steps.append(f"followed {terminal['leaf_result']}"))
        steps.append("let go")

    def save(*_arguments: object, file: object, **_named: object) -> dict:
        assert file == {"path": "a staged file"}
        steps.append("core")
        if by == "core refused":
            raise save_route._Passed("page_unported")
        return {"leaf_result": "a reply"}

    def leaf(_root: Path, **_arguments: object) -> str:
        steps.append("python")
        return "a reply"

    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_source")
    monkeypatch.setattr(save_route, "not_ready", dict)
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_source", arguments))
    monkeypatch.setattr(save_route, "_save", save)
    monkeypatch.setitem(save_route._FILED, "save_source", hold)
    command = SimpleNamespace(name="capture_source", leaf=leaf)

    answer, terminal = save_route.run(None, command, (tmp_path,), {"files": ["an upload"]}, key=None, public_key=None)

    assert (answer, terminal is not None) == ("a reply", by == "core")
    assert steps == {"core": ["held", "core", "followed a reply", "let go"],
                     "core refused": ["held", "core", "python", "let go"],
                     "only python": ["held", "python", "let go"]}[by]


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("marked", [False, True])
def test_a_preview_setting_change_gives_the_photo_back_before_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool, changed: bool,
) -> None:
    """Catches a page that asks for a preview, or does not, against the setting that holds at its commit."""
    from evermatter import media_engines

    route = SimpleNamespace(heard=lambda reason: None)
    manager = SimpleNamespace(idempotency=SimpleNamespace(core_refused=lambda key: None))
    monkeypatch.setattr(save_route, "_request", lambda *_args, **_kwargs: (route, {"state": {}}, mock.Mock(return_value=True)))
    monkeypatch.setattr(save_route, "_confirm", lambda *_args: "the policy")
    monkeypatch.setattr(save_settle, "stands", lambda *_args: False)

    def ask(_route, _public, _wire, _token, frame, confirm, _place, _files):
        assert (frame["state"]["file"]["preview_requested_sha256"] is not None) == marked
        monkeypatch.setattr(media_engines, "preview_generation_enabled", lambda: marked != changed)
        # The core gives a save back as a conflict, with nothing placed, when it is told no policy.
        assert confirm(1) == (None if changed else "the policy")
        return save_protocol.SaveReply(save_protocol.REFUSED, "conflict")

    monkeypatch.setattr(save_route, "_ask", ask)
    wire = {"title": "Winch", "source_kind": "app-note", "files": ["an upload"]}
    state = {"path": "a held upload", "preview_requested_sha256": "ab" * 32 if marked else None}
    with pytest.raises(save_route._Passed, match="^conflict$"):
        save_route._save(manager, tmp_path, "save_source", wire, "a token", key="key", public_key=None, file=state)


@pytest.mark.parametrize("available", [True, False])
def test_a_text_holds_no_file_and_is_compared_after_its_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, available: bool,
) -> None:
    """Catches a text that the core stored beside one that the person has already, with no word of it."""
    steps: list[object] = []

    def save(*_arguments: object, file: object, **_named: object) -> dict:
        steps.append(("core", file))
        return {"warnings_count": 1, "leaf_result": {"source": {"path": "Sources/boats.md", "warnings": ["a name was cut"]}}}

    def compared(_root: Path, **draft: str) -> list[str]:
        steps.append(draft)
        if not available:
            raise OSError("comparison failed after the commit")
        return ["near to another"]

    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_source")
    monkeypatch.setattr(save_route, "not_ready", dict)
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_source", arguments))
    monkeypatch.setattr(save_route, "_save", save)
    monkeypatch.setattr(corpus_aware, "capture_warnings", compared)
    monkeypatch.setitem(save_route._FILED, "save_source", lambda *_arguments: pytest.fail("nothing is to be held"))
    command = SimpleNamespace(name="capture_source", leaf=None)

    answer, terminal = save_route.run(
        None, command, (tmp_path,), {"title": "Boats", "content": "Nine boats."}, key=None, public_key=None)

    assert steps == [("core", None), {"self_path": "Sources/boats.md", "title": "Boats", "body": "Nine boats."}]
    expected = ["a name was cut", "near to another"] if available else ["a name was cut"]
    assert answer["source"]["warnings"] == expected
    assert terminal is not None and terminal["warnings_count"] == len(expected)


@pytest.mark.parametrize(("lacking", "unjudged", "reason"), [
    ({"save_evidence": ["files"]}, frozenset(), "operation_unproven"),
    ({"save_evidence": ["category"]}, frozenset(), "argument_unproven"),
    ({"save_evidence": ["title"]}, frozenset({"save_evidence files"}), "audit_unjudged"),
    ({"save_evidence": ["title"]}, frozenset({"save_evidence text"}), None),
    ({"save_evidence": ["title"]}, frozenset(), None),
])
def test_a_file_of_several_goes_to_the_core_only_where_the_audit_judges_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lacking: dict[str, list[str]], unjudged: frozenset[str], reason: str | None,
) -> None:
    """Catches a call of several files that takes a way of its own past the checks that a call of one file meets."""
    passed: list[str] = []
    manager = SimpleNamespace(idempotency=SimpleNamespace(settled_parts=lambda _key: {}))
    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_evidence")
    monkeypatch.setattr(save_route, "not_ready", lambda: lacking)
    if reason == "operation_unproven":
        monkeypatch.delitem(save_audit.JUDGED, "save_evidence")
    monkeypatch.setattr(save_route.save_audit, "mostly_unjudged", lambda _root: unjudged)
    monkeypatch.setattr(save_route, "_count_passed", lambda _public, _wire, why, _began: passed.append(str(why)))
    monkeypatch.setattr(save_route, "_save", lambda *_arguments, **_named: {"leaf_result": "a reply"})
    wire = {"scope": "Harbor watch", "category": "Lamp logs", "title": None, "files": ["an upload"]}

    made = save_route._save_part(
        manager, tmp_path, "save_evidence", 1, wire, {"path": "a held upload"}, "args_unported", key="key", public_key=None)

    assert (made, passed) == ((None, [reason]) if reason else ({"leaf_result": "a reply"}, []))
@pytest.mark.parametrize("saved", [[], [0]])
def test_a_batch_with_a_file_that_stands_without_its_save_is_unknown(tmp_path: Path, saved: list[int]) -> None:
    """Catches a file that is in the vault twice, and a first file that is saved again because the second one stands."""
    store = writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite")

    def interrupted() -> None:
        files = [{"name": name, "status": None} for name in ("winch.csv", "anchor.csv", "rope.csv")]
        store.begin_parts("batch", len(files))
        store.name_parts("batch", files)
        for index in range(len(saved) + 1):
            assert store.ask_part("batch", index, save_protocol.new_token())
        raise save_settle.not_known()

    with pytest.raises(save_settle.Pending):
        store.run("batch", "digest", interrupted)
    store = writer_lease.IdempotencyStore(store.path)

    def settle(named: str) -> save_settle.Settled:
        parts = {index: save_settle.Settled(file["token"], index in saved, {} if index in saved else None, left=() if index in saved else (f"Evidence/{file['name']}",))
                 for index, file in enumerate(json.loads(named)) if file is not None}
        return save_settle.Settled(named, False, parts=parts, left=("Evidence/winch.csv",))

    for hold, code in ((lambda: None, "MUTATION_ACKNOWLEDGEMENT_PENDING"), (None, "MUTATION_OUTCOME_UNKNOWN")):
        for _ in range(2):
            with pytest.raises(cli_ops.OpError) as refused:
                store.run("batch", "digest", lambda: pytest.fail("saved again"), settle=settle, unknown_hold=hold)
            assert refused.value.code == code


@pytest.mark.parametrize("key", [None, "key"])
def test_a_file_that_stands_after_a_silent_core_is_not_saved_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None,
) -> None:
    """Catches a save that goes on in this process while the file that its core placed stays in the vault."""
    manager = SimpleNamespace(idempotency=SimpleNamespace(core_refused=lambda _key: pytest.fail("the claim must stay open")))
    monkeypatch.setattr(save_route, "_request", lambda *_args, **_kwargs: (
        SimpleNamespace(heard=lambda _reason: None), {"state": {}}, mock.Mock(return_value=True)))
    monkeypatch.setattr(save_route, "_ask", lambda *_args: save_protocol.SaveReply(save_protocol.UNSETTLED, "silent"))
    monkeypatch.setattr(save_settle, "settle", lambda _root, token, _made: save_settle.Settled(token, False, left=("Evidence/winch.csv",)))
    wire = {"title": "Winch", "source_kind": "app-note", "files": ["an upload"]}
    with pytest.raises(cli_ops.OpError) as refused:
        save_route._save(manager, tmp_path, "save_source", wire, "a token", key=key, public_key=None, file={"path": "a held upload"})
    # Without a key there is no claim that keeps a resend back, so its answer asks for none.
    assert refused.value.code == ("MUTATION_OUTCOME_UNKNOWN" if key is None else "MUTATION_ACKNOWLEDGEMENT_PENDING")
    assert key is not None or refused.value.details["left_files"] == ["Evidence/winch.csv"]


@pytest.mark.parametrize("position", [0, 1])
def test_a_pending_batch_claim_settles_parts_before_reopening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, position: int,
) -> None:
    path = tmp_path / "state" / "idempotency.sqlite"
    store = writer_lease.IdempotencyStore(path)
    tokens = [save_protocol.new_token(), save_protocol.new_token()]

    def interrupted() -> None:
        files = [{"name": name, "status": None} for name in ("winch.csv", "anchor.csv")]
        store.begin_parts("batch", len(files))
        store.name_parts("batch", files)
        for index in range(position + 1):
            assert store.ask_part("batch", index, tokens[index])
            if index != position:
                store.core_refused("batch")
        raise save_settle.not_known()

    with pytest.raises(save_settle.Pending):
        store.run("batch", "digest", interrupted)

    store = writer_lease.IdempotencyStore(path)
    asked = []

    def settle(_root: Path, token: str) -> save_settle.Settled:
        asked.append(token)
        return save_settle.Settled(token, True, {"saved": token})

    def unavailable(_named: str) -> save_settle.Settled:
        raise save_settle.not_known()

    with pytest.raises(save_settle.Pending):
        store.run("batch", "digest", lambda: pytest.fail("settlement is still unavailable"), settle=unavailable)

    def finish() -> dict:
        assert asked == tokens[:position + 1]
        recovered = store.settled_parts("batch")
        assert [part.result for part in recovered.values()] == [{"saved": token} for token in asked]
        return {"files": ["winch", "anchor"]}

    monkeypatch.setattr(save_settle, "settle", settle)
    answer = store.run("batch", "digest", finish, settle=functools.partial(save_settle.settle_claim, tmp_path))
    assert answer == {"files": ["winch", "anchor"]}
    assert store.run("batch", "digest", lambda: pytest.fail("the batch already finished"))["files"] == answer["files"]


def test_batch_custody_remains_with_the_same_call_after_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("invented owner",))
    files = [held_uploads.hold(tmp_path, io.BytesIO(name.encode()), lane="evidence", filename=name,
                              content_type="text/plain", max_bytes=1024)["file"]
             for name in ("winch.txt", "anchor.txt")]
    with pytest.raises(save_settle.Pending), write_intake_inputs.borrow_source(
        tmp_path, files, lane="evidence", batch_key="batch",
    ) as borrowed:
        assert [artifact.path.read_bytes() for artifact in borrowed.files.values()] == [b"winch.txt", b"anchor.txt"]
        raise save_settle.not_known()

    with write_intake_inputs.borrow_source(tmp_path, files, lane="evidence", batch_key="other") as other:
        assert other.files == {}
    with write_intake_inputs.borrow_source(tmp_path, files, lane="evidence", batch_key="batch") as retry:
        assert [artifact.path.read_bytes() for artifact in retry.files.values()] == [b"winch.txt", b"anchor.txt"]
        for index, artifact in retry.files.items():
            retry.refusals[index] = {"outcome": "stored", "file_id": artifact.file_id}
    assert all(held_uploads.live(tmp_path, file["download_url"]) is None for file in files)
    with write_intake_inputs.borrow_source(tmp_path, files, lane="evidence", batch_key="batch") as finished:
        assert finished.files == {}


def test_refused_batch_uploads_can_be_kept_by_intake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("invented owner",))
    file = held_uploads.hold(tmp_path, io.BytesIO(b"winch"), lane="source", filename="winch.txt",
                            content_type="text/plain", max_bytes=1024)["file"]
    with write_intake_pins.deferral():
        with write_intake_inputs.borrow_source(tmp_path, [file], batch_key="batch"):
            pass
        [waiting] = write_intake_pins.waiting()
        assert waiting.path.read_bytes() == b"winch"
        assert waiting.reference == file["download_url"]
    assert held_uploads.live(tmp_path, file["download_url"]) is not None


class _Batch:
    """A call of several uploads whose claim is real and whose core is this class."""

    def __init__(self, root: Path, state: Path, landed: dict[str, dict[str, object]], *names: str) -> None:
        self.root, self.path, self.names = root, state / "idempotency.sqlite", names
        self.landed = landed  # what the store holds, by token
        self.store = writer_lease.IdempotencyStore(self.path)
        self.files = [held_uploads.hold(root, io.BytesIO(b"part\n" + name.encode()), lane="evidence", filename=name,
                                        content_type="text/csv", max_bytes=1024)["file"] for name in names]
        self.asked: list[int] = []
        self.gives_back: set[int] = set()
        #: The files whose save the core never made, and did not say so.
        self.loses: set[int] = set()

    def row(self, index: int) -> dict[str, object]:
        held = b"part\n" + self.names[index].encode()
        return {"file_id": self.files[index]["file_id"], "outcome": "stored", "stored_path": f"Evidence/{self.names[index]}",
                "size": len(held), "hash": hashlib.sha256(held).hexdigest(), "content_type": "text/csv"}

    def terminal(self, index: int) -> dict[str, object]:
        return {"leaf_result": {"files": [self.row(index)]}}

    def settle(self, named: str) -> save_settle.Settled:
        return save_settle.settle_claim(self.root, named)

    def ask(self, index: int, _call: Mapping[str, object], file: object, _reason: str) -> dict[str, object] | None:
        """`save_route._save_part`, with a core that does what this call says."""
        if (settled := self.store.settled_parts("batch").get(index)) is not None:
            return settled.result
        if file is None:  # this process keeps it, so the core is not asked
            return None
        self.asked.append(index)
        if index in self.gives_back:
            return None
        token = save_protocol.new_token()
        try:
            assert self.store.ask_part("batch", index, token)
        except sqlite3.Error:  # the core was never asked
            return None
        if index in self.loses:
            raise save_settle.not_known()
        self.landed[token] = self.terminal(index)
        self.store.core_refused("batch")
        return self.terminal(index)

    def held(self) -> object:
        return save_state_files.hold_evidence(
            SimpleNamespace(idempotency=self.store), self.root,
            {"scope": "Harbor watch", "category": "Lamp logs", "files": self.files}, key="batch")

    def save(self, python: Callable[[int], object], end: Callable[[], object] = lambda: None) -> list[object]:
        """What the leaf's loop does: it puts each file to the core, and keeps one that comes back itself."""
        with self.held() as filed, filed.parts(self.ask):
            made = []
            for index in range(len(self.files)):
                leaf = write_intake_inputs.saved_by_core(self.root, index, None)
                made.append(python(index) if leaf is None else leaf["files"][0])
            end()
            return made

    def run(self, **options: object) -> list[object]:
        """One attempt of the call, in a process of its own, whose files are the core's."""
        self.store, self.asked = writer_lease.IdempotencyStore(self.path), []
        return self.store.run(
            "batch", "digest", lambda: self.save(lambda _index: pytest.fail("Python saved")), settle=self.settle, **options)

    def claim(self) -> tuple[str, list[bool] | None] | None:
        """The claim's state, and which files it names."""
        with closing(sqlite3.connect(self.path)) as conn:
            row = conn.execute("SELECT state, core_parts FROM mutations WHERE key = 'batch'").fetchone()
        return row and (row[0], None if row[1] is None else [file is not None for file in json.loads(row[1])])

    def custody(self) -> list[str]:
        return sorted(path.name for path in held_uploads._store(self.root).glob("*.claimed*"))


@pytest.fixture
def batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Batch]:
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("invented owner",))
    monkeypatch.setattr(save_state_files, "_follow_evidence_part", lambda *_arguments: None)
    landed: dict[str, dict[str, object]] = {}
    monkeypatch.setattr(save_settle, "settle",
                        lambda _root, token: save_settle.Settled(token, token in landed, landed.get(token)))
    (tmp_path / "vault").mkdir()
    return functools.partial(_Batch, tmp_path / "vault", tmp_path / "state", landed)


def test_a_batch_that_python_continues_is_never_run_again_after_a_stop(
    batch: Callable[..., _Batch], tmp_path: Path,
) -> None:
    """Catches a retry that saves a file of Python's own a second time: its claim named the core's part alone."""
    call = batch("winch.csv", "anchor.csv")
    call.gives_back = {1}
    left = tmp_path / "left by a stop" / "idempotency.sqlite"

    def python(index: int) -> str:
        assert (index, call.claim()) == (1, ("executing", None))
        left.parent.mkdir()
        with closing(sqlite3.connect(call.path)) as conn, closing(sqlite3.connect(left)) as copy:
            conn.backup(copy)
        return "kept by Python"

    assert call.store.run("batch", "digest", lambda: call.save(python)) == [call.row(0), "kept by Python"]
    # The process that made the copy's claim has no lock beside the copy, so it is dead there.
    again = writer_lease.IdempotencyStore(left)
    for _ in range(2):
        with pytest.raises(cli_ops.OpError) as unknown:
            again.run("batch", "digest", lambda: pytest.fail("the call ran again"),
                      settle=lambda _token: pytest.fail("nothing is left to settle"))
        assert unknown.value.code == "MUTATION_OUTCOME_UNKNOWN"


def test_a_file_that_the_core_gives_back_leaves_each_later_file_to_python(batch: Callable[..., _Batch]) -> None:
    """Catches a core's part after one of Python's own: its token would let a retry run Python's part again."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    call.gives_back = {0, 2}
    reasons = []
    ask = call.ask

    def asked(index: int, wire: Mapping[str, object], file: object, reason: str) -> dict[str, object] | None:
        reasons.append((file is None, reason))
        return None if file is None else ask(index, wire, file, reason)

    call.ask = asked
    assert call.store.run("batch", "digest", lambda: call.save(lambda index: index)) == [0, 1, 2]
    assert reasons == [(False, "args_unported"), (True, "claimed_before"), (True, "claimed_before")]


def test_files_that_are_saved_already_answer_without_their_uploads(
    batch: Callable[..., _Batch], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a retry after the uploads' hour that gets a part of the answer, or saves a file again."""
    call = batch("winch.csv", "anchor.csv")

    def lost() -> None:
        raise save_settle.not_known()

    with pytest.raises(save_settle.Pending):
        call.store.run("batch", "digest", lambda: call.save(lambda _index: pytest.fail("Python saved"), lost))
    assert (call.claim(), len(call.custody())) == (("executing", [True, True]), 2)

    later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
    monkeypatch.setattr(held_uploads, "_now", lambda: later)
    held_uploads.hold(call.root, io.BytesIO(b"another"), lane="evidence", filename="bell.csv", content_type="text/csv", max_bytes=1024)
    assert all(held_uploads.live(call.root, file["download_url"]) is None for file in call.files)

    assert call.run() == [call.row(0), call.row(1)]
    assert (call.asked, call.custody()) == ([], [])


class _Stop(BaseException):
    """The process ends here."""


def _stopped_before(call: _Batch, last: int) -> None:
    """Leave the claim of ``call`` as a process does that ends when it comes to the file ``last``."""
    ask = call.ask

    def asked(index: int, *arguments: object) -> dict[str, object] | None:
        if index == last:
            raise _Stop
        return ask(index, *arguments)

    call.ask = asked
    with pytest.raises(_Stop):
        call.store.run("batch", "digest", lambda: call.save(lambda index: index))
    call.ask, call.store = ask, writer_lease.IdempotencyStore(call.path)


def test_a_retry_before_the_sweep_goes_on_after_the_last_stored_file(batch: Callable[..., _Batch]) -> None:
    """Catches a retry that saves a stored file again, or that no longer gets the rest of its call saved."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    _stopped_before(call, 1)
    assert call.claim() == ("executing", [True, False, False])

    assert call.run() == [call.row(0), call.row(1), call.row(2)]
    assert call.asked == [1, 2]


@pytest.mark.parametrize("by", ["the core", "Python"])
def test_a_retry_after_the_sweep_is_answered_as_after_a_dead_call_of_python(batch: Callable[..., _Batch], by: str) -> None:
    """Catches a swept call of several files that is run again, or whose claim still names a file."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    call.gives_back = set() if by == "the core" else {0}
    _stopped_before(call, 1)
    assert call.claim() == ("executing", [True, False, False] if by == "the core" else None)

    store = call.store
    named = store.open_token("batch")
    assert (named is None) == (by == "Python")
    with store._connect() as conn:
        row = store._claim_row(conn, "batch")
    with store.dead_claim("batch", row) as holder:
        assert holder is not None
        assert store.settle_dead_claim("batch", holder, None, None if named is None else call.settle(named), input_kept=False)

    assert call.claim() == ("completed", None)  # with "outcome unknown" as its answer
    with pytest.raises(cli_ops.OpError) as unknown:
        call.run()
    assert (unknown.value.code, call.asked) == ("MUTATION_OUTCOME_UNKNOWN", [])


def test_the_sweep_puts_back_the_uploads_that_no_save_stored(
        batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches uploads that no call can use after the sweep ended the claim that had them."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    call.loses = {1}
    with pytest.raises(save_settle.Pending):
        call.run()
    assert [held_uploads.live(call.root, file["download_url"]) for file in call.files] == [None] * 3
    named = call.store.open_token("batch")

    write_intake_sweep._restore_unsaved(call.root, "batch", named, call.settle(named).parts)

    assert [held_uploads.live(call.root, file["download_url"]) is not None for file in call.files] == [False, True, True]
    again = held_uploads.redeem(call.root, call.files[2]["download_url"], lane="evidence")
    assert again.path.read_bytes() == b"part\nrope.csv"


def test_the_sweep_does_what_follows_each_stored_file_of_a_dead_call(
        batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the stored files of a call that nobody sends again: nobody reads them, and their uploads count against the
    quota until their hour ends. One that fails must not cost the next one its work."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    with monkeypatch.context() as dying:
        dying.setattr(client_artifacts, "_release_staged", lambda *_arguments, **_named: None)  # it gives nothing back
        _stopped_before(call, 2)
    named = call.store.open_token("batch")
    captured = write_intake_kept.Capture(
        "preserve_artifacts", {"scope": "Harbor watch", "category": "Lamp logs", "files": call.files}, "leaf", None,
        write_intake.principal_record(owner_principal(surface="library")), None, "batch", None, "attempt").encode()
    followed: list[tuple[str, str]] = []

    def saved(_root: Path, reply: save_protocol.SaveReply) -> dict[str, object]:
        if reply.terminal == call.terminal(0):
            raise OSError("the log is full")
        return reply.terminal

    monkeypatch.setattr(save_door, "follow_saved", saved)
    monkeypatch.setattr(save_state_files, "_follow_evidence_part", lambda _manager, _root, _wire, _title, row, artifact:
                        followed.append((row["stored_path"], artifact.filename)))
    assert len(call.custody()) == 3

    write_intake_sweep._follow_parts(call.root, "batch", captured, json.loads(named), call.settle(named).parts)

    assert followed == [("Evidence/anchor.csv", "anchor.csv")]
    assert len(call.custody()) == 2


@pytest.mark.parametrize("ended_by", ["a retry", "the sweep"])
@pytest.mark.parametrize("stop", ["between two uploads", "before the first file"])
def test_a_process_that_dies_before_its_first_file_leaves_the_uploads_usable(
        batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch, stop: str, ended_by: str) -> None:
    """Catches uploads that nobody can use, and that count against the quota, until their hour ends: the claim of a call
    that had taken them did not say so before the core was asked for its first file."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    redeem = held_uploads.redeem

    def redeemed(root: Path, reference: str, **options: object) -> object:
        if stop == "between two uploads" and reference == call.files[1]["download_url"]:
            raise _Stop
        return redeem(root, reference, **options)

    with monkeypatch.context() as dying:
        dying.setattr(held_uploads, "redeem", redeemed)
        # A process that is gone gives nothing back.
        dying.setattr(client_artifacts, "_release_staged", lambda *_arguments, **_named: None)
        _stopped_before(call, 0)
    assert len(call.custody()) == (1 if stop == "between two uploads" else 3)
    assert call.claim() == ("executing", [False, False, False])

    if ended_by == "a retry":
        call.store = writer_lease.IdempotencyStore(call.path)
        assert call.run() == [call.row(0), call.row(1), call.row(2)]
        assert (call.asked, call.custody()) == ([0, 1, 2], [])
        return
    named = call.store.open_token("batch")
    write_intake_sweep._restore_unsaved(call.root, "batch", named, call.settle(named).parts)
    assert call.custody() == []
    assert all(held_uploads.live(call.root, file["download_url"]) is not None for file in call.files)


def test_a_call_whose_uploads_cannot_be_held_is_a_claim_of_pythons_own(
        batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a retry that saves the files of such a call twice: its claim said that the core had them to save."""
    call = batch("winch.csv", "anchor.csv")

    def python() -> str:
        with call.held() as filed:
            assert (filed.state, filed.parts, call.claim()) == (None, None, ("executing", None))
        return "saved by Python"

    monkeypatch.setattr(save_state_files, "_SLOTS", threading.BoundedSemaphore(1))
    with save_state_files._SLOTS:
        assert call.store.run("batch", "digest", python) == "saved by Python"


def test_a_file_first_stored_by_a_retry_is_known_to_the_next_retry(batch: Callable[..., _Batch]) -> None:
    """Catches the second stop of a call, after which only the first attempt's names were known."""
    call = batch("winch.csv", "anchor.csv", "rope.csv")
    for lost, asked in ((1, [0, 1]), (2, [1, 2])):
        call.loses = {lost}
        with pytest.raises(save_settle.Pending):
            call.run()
        assert call.asked == asked
    call.loses = set()

    assert call.run() == [call.row(0), call.row(1), call.row(2)]
    assert call.asked == [2]


def test_a_retry_that_finds_no_room_for_its_uploads_leaves_the_call_to_the_next(
    batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches the answer "send the same call again" to a call that then reads as unknown, though nothing was saved."""
    call = batch("winch.csv", "anchor.csv")
    call.loses = {0}
    with pytest.raises(save_settle.Pending):
        call.run()
    call.loses = set()

    with monkeypatch.context() as full:
        full.setattr(save_state_files, "_SLOTS", threading.BoundedSemaphore(1))
        with save_state_files._SLOTS:
            for _ in range(2):
                with pytest.raises(save_settle.Pending):
                    call.run()
                assert (call.claim(), call.asked) == (("executing", [False, False]), [])

    assert call.run() == [call.row(0), call.row(1)]
    assert call.asked == [0, 1]


def test_a_claim_names_no_file_once_python_saves_whatever_became_of_the_last_write(
    batch: Callable[..., _Batch], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a write of a token that landed and still failed: a retry would settle it, and save Python's files again."""
    call = batch("winch.csv", "anchor.csv")
    write, claims = call.store._write_parts, []

    def lands_and_fails(key: str, parts: list[dict[str, object] | None] | None) -> None:
        before = call.store._attempts[key].core_parts
        write(key, parts)
        if parts is not None and any(parts):
            call.store._attempts[key].core_parts = before
            assert call.claim() == ("executing", [True, False])
            raise sqlite3.OperationalError("an invented fault after the write")

    def python(index: int) -> int:
        claims.append(call.claim())
        return index

    monkeypatch.setattr(call.store, "_write_parts", lands_and_fails)
    assert call.store.run("batch", "digest", lambda: call.save(python)) == [0, 1]
    assert claims == [("executing", None)] * 2


@pytest.mark.parametrize("python_first", [False, True])
def test_a_retry_refused_before_its_first_file_names_the_files_that_are_saved(
        batch: Callable[..., _Batch], python_first: bool) -> None:
    """Catches a refusal that reads as "nothing was saved" while a file of the call stands in the vault."""
    call = batch("winch.csv", "anchor.csv")
    _stopped_before(call, 1)

    def refused() -> None:
        with call.held() as filed, filed.parts(call.ask):
            if python_first:
                call.store.python_part("batch")
            raise cli_ops.OpError("INVALID_CATEGORY", "The category is closed.", "Name an open category.",
                                  details={"open_categories": ["Tide tables", "Buoy notes"]})

    with pytest.raises(cli_ops.OpError) as named:
        call.store.run("batch", "digest", refused, settle=call.settle, commit_observed=lambda: True)
    assert named.value.details["open_categories"] == ["Tide tables", "Buoy notes"]
    assert (named.value.code, named.value.message) == ("INVALID_CATEGORY", "The category is closed.")
    assert named.value.details["fate"] == "Already saved: winch.csv. The other files of this call are not saved."
    if python_first:
        return  # what the claim is then is the case of `test_a_claim_names_no_file_once_python_saves`
    assert call.claim() == ("executing", [True, False])

    assert call.run() == [call.row(0), call.row(1)]
    assert call.asked == [1]


def test_a_retry_that_fails_early_never_takes_a_stored_original_for_an_upload(batch: Callable[..., _Batch]) -> None:
    """Catches an original of the vault that is given to the queued writes, or removed, as an upload that was not stored."""
    call = batch("winch.csv", "anchor.csv")

    def lost() -> None:
        raise save_settle.not_known()

    with pytest.raises(save_settle.Pending):
        call.store.run("batch", "digest", lambda: call.save(lambda _index: pytest.fail("Python saved"), lost))
    original = call.root / "Evidence" / "winch.csv"
    original.parent.mkdir()
    original.write_bytes(b"part\nwinch.csv")
    call.store = writer_lease.IdempotencyStore(call.path)

    def fails() -> None:
        with call.held() as filed, filed.parts(call.ask):
            raise RuntimeError("an invented fault before the first file")

    with write_intake_pins.deferral():
        with pytest.raises(RuntimeError, match="an invented fault"):
            call.store.run("batch", "digest", fails, settle=call.settle)
        assert write_intake_pins.waiting() == []
    assert original.read_bytes() == b"part\nwinch.csv"


@pytest.mark.parametrize("names", [("winch.csv", "winch.html"), ("winch.csv", "winch.csv")], ids=["a kind", "the same bytes"])
def test_a_batch_that_python_keeps_whole_never_enters_the_batch_custody(batch: Callable[..., _Batch], names: tuple[str, str]) -> None:
    """Catches uploads that a refused call could not leave with its queued write, as every other call does."""
    call = batch(*names)

    def held() -> None:
        with call.held() as filed:
            assert (filed.state, filed.parts, write_intake_inputs.current_source_attempt(call.root)) == (None, None, None)
            assert call.custody() == []
            assert all(held_uploads.live(call.root, file["download_url"]) is not None for file in call.files)
            assert not call.store.batch_open("batch")

    call.store.run("batch", "digest", held)
