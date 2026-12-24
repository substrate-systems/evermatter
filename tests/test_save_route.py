"""What the status says of the save core. `native/test_save_route.py` holds the route itself, with the engine."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import __main__ as cli
from evermatter import (
    commands,
    corpus_aware,
    metrics,
    mode,
    public_surface,
    read_engine_client,
    resource_status,
    save_protocol,
    save_route,
    vault,
)
from evermatter.collection_store import connection
from evermatter.governance import policy
from evermatter.governance.principal import owner_principal, request_scope

PORTED = (
    "add_observation", "add_plan_item", "add_record", "change_records", "create_note", "edit_note", "edit_plan_item", "edit_record",
    "manage_memory_file", "save_episode", "save_evidence", "save_source", "supersede_note",
)


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(metrics, "_REGISTRY", metrics.MetricsRegistry())
    return tmp_path


@pytest.fixture
def sound_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' own interpreter may bundle one that the route refuses."""
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)


@pytest.fixture
def all_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A release that lets every ported command be switched on."""
    monkeypatch.setattr(save_route, "_OPEN", PORTED)


def _states() -> list[str]:
    return [save_route.state(command) for command in ("add_observation", "save_episode")]


def test_every_command_is_off_until_someone_switches_it_on(sound_sqlite: None) -> None:
    """Catches a release that sends saves to the core on a machine where nobody asked for it."""
    assert sorted(save_route.commands()) == list(PORTED)
    assert [save_route.state(command) for command in PORTED] == ["off"] * len(PORTED)


def test_no_setting_sends_another_command_than_add_observation_to_the_core(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """Catches a save that the core makes for a command which this release does not trust it with: through the
    environment, a config file that another release left, or the grouped command that also carries the open one."""
    for command in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    mode.config_path().write_text(json.dumps({save_route.CONFIG_KEY: dict.fromkeys(PORTED, "on")}), "utf-8")
    sent = []

    def asked(_manager, _root, public, *_wire, **_keys):
        sent.append(public)
        raise save_route._Passed("asked")

    monkeypatch.setattr(save_route, "_save", asked)
    for name, carried in save_route._CARRIED.items():
        for public in carried:
            monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_, public=public: (public, {}))
            leaf = SimpleNamespace(name=name, leaf=lambda _root, public=public: f"{public} is made here")
            made = save_route.run(SimpleNamespace(), leaf, (tmp_path,), {}, key=None, public_key=None)
            assert made == (f"{public} is made here", None)
    assert sent == ["add_observation"]

    assert save_route.status()["commands"] == {
        **dict.fromkeys(PORTED, {"state": "off", "reason": "not_open"}), "add_observation": {"state": "on"}}
    with pytest.raises(SystemExit) as refused:
        cli.main(["save-core", "on", "add_observation", "create_note"])
    assert refused.value.code == 2 and "keeps create_note in the service" in capsys.readouterr().err
    assert cli.main(["save-core", "off"]) == 0
    assert not any(map(save_route.is_on, PORTED))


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


def test_the_status_says_what_the_serving_process_counted(
    state_dir: Path, sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a status that shows its own process's zeros for the service's saves, and one that fails on the count of
    a command that only a later release sends."""
    monkeypatch.setenv("EVERMATTER_SAVE_CORE_SAVE_EPISODE", "on")
    off, on = {"state": "off"}, {"state": "on"}
    assert resource_status.collect()["save_core"] == {
        "as_of": None, "commands": {**dict.fromkeys(PORTED, off), "save_episode": on}}

    for labels, saves in ((("save_episode", {"by": "core"}), 3), (("save_episode", {"by": "python", "reason": "no_lease"}), 1),
                          (("a_later_command", {"by": "core"}), 9)):
        metrics.inc_counter(save_route.SAVES_METRIC, {"command": labels[0], **labels[1]}, saves)
    for took in (8, 30, 40):
        metrics.observe_duration_ms(save_route.TURN_METRIC, took, {"command": "save_episode"})
    metrics.save_snapshot(state_dir)

    said = resource_status.collect()["save_core"]
    assert said["as_of"] == int(metrics.snapshot_path(state_dir).stat().st_mtime)
    unused = {**off, "core": 0, "python": {}, "turn_ms": None}
    assert said["commands"] == {
        **dict.fromkeys(PORTED, unused),
        "save_episode": {**on, "core": 3, "python": {"no_lease": 1},
                         "turn_ms": {"saves": 3, "mean": 26.0, "p50_below": 50, "max_below": 50}},
    }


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


@pytest.mark.parametrize(("pages", "placeless", "asked"), [(2, "", 3), (9, "", 1 + save_route._ASKS_AGAIN), (2, "Page 0.md", 2)],
                         ids=["found", "too many", "a page without a place"])
def test_the_core_is_asked_again_with_the_places_that_it_lacked(pages: int, placeless: str, asked: int) -> None:
    """Catches a first save after a start that the core never makes, one that is sent on under a new token and so could
    stand twice, one whose later ask has nobody to confirm it at its commit, and one that asks for places for ever."""
    lacking, asks = [f"Page {number}.md" for number in range(pages)], []

    def confirm(_fencing_token: int) -> str:
        return "a policy"

    def save(
        _command: str, _wire: dict, *, token: str, budget_ms: int, state: dict[str, dict], confirm: object,
    ) -> save_protocol.SaveReply:
        asks.append((token, budget_ms, confirm))
        assert state["file"] == held, "a later ask lost the file of the save"
        if missing := [page for page in lacking if page not in state]:
            return save_protocol.SaveReply(save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=missing[:1])
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    held, known = {"path": "a staged file"}, dict[str, dict]()

    def state(_owners: tuple[str, ...], pages: list[str]) -> dict[str, dict]:
        known.update({page: {} for page in pages if page != placeless})
        return {**known}

    route = SimpleNamespace(client=SimpleNamespace(save=save), state=state)
    reply = save_route._ask(route, "add_observation", {}, "a token", {"state": {"file": held}}, confirm)

    assert (reply.status == save_protocol.SAVED) is (asked == pages + 1 and not placeless)
    assert len(asks) == asked
    assert {(token, asker) for token, _budget, asker in asks} == {("a token", confirm)}
    assert max(budget for _token, budget, _asker in asks) <= save_route.BUDGET_MS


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
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_source", arguments))
    monkeypatch.setattr(save_route, "_save", save)
    monkeypatch.setitem(save_route._FILED, "save_source", hold)
    command = SimpleNamespace(name="capture_source", leaf=leaf)

    answer, terminal = save_route.run(None, command, (tmp_path,), {"files": ["an upload"]}, key=None, public_key=None)

    assert (answer, terminal is not None) == ("a reply", by == "core")
    assert steps == {"core": ["held", "core", "followed a reply", "let go"],
                     "core refused": ["held", "core", "python", "let go"],
                     "only python": ["held", "python", "let go"]}[by]


def test_a_text_holds_no_file_and_is_compared_after_its_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a text that the core stored beside one that the person has already, with no word of it."""
    steps: list[object] = []

    def save(*_arguments: object, file: object, **_named: object) -> dict:
        steps.append(("core", file))
        return {"warnings_count": 1, "leaf_result": {"source": {"path": "Sources/boats.md", "warnings": ["a name was cut"]}}}

    def compared(_root: Path, **draft: str) -> list[str]:
        steps.append(draft)
        return ["near to another"]

    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_source")
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_source", arguments))
    monkeypatch.setattr(save_route, "_save", save)
    monkeypatch.setattr(corpus_aware, "capture_warnings", compared)
    monkeypatch.setitem(save_route._FILED, "save_source", lambda *_arguments: pytest.fail("nothing is to be held"))
    command = SimpleNamespace(name="capture_source", leaf=None)

    answer, terminal = save_route.run(
        None, command, (tmp_path,), {"title": "Boats", "content": "Nine boats."}, key=None, public_key=None)

    assert steps == [("core", None), {"self_path": "Sources/boats.md", "title": "Boats", "body": "Nine boats."}]
    assert answer["source"]["warnings"] == ["a name was cut", "near to another"]
    assert terminal is not None and terminal["warnings_count"] == 2
