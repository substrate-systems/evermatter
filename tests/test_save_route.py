"""What the status says of the save core. `native/test_save_route.py` holds the route itself, with the engine."""

from __future__ import annotations

import functools
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import __main__ as cli
from evermatter import (
    access,
    activation_manifest,
    capabilities,
    commands,
    corpus_aware,
    durable_write,
    metrics,
    mode,
    public_surface,
    read_engine_client,
    resource_status,
    save_audit,
    save_protocol,
    save_route,
    save_state,
    save_state_notes,
    save_targets,
    semantic_contract,
    vault,
    writer_lease,
)
from evermatter.collection_store import connection, runtime
from evermatter.governance import catalog_publication, policy
from evermatter.governance import store as governance_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read

PORTED = (
    "add_observation", "add_plan_item", "add_record", "change_records", "create_note", "edit_note", "edit_plan_item", "edit_record",
    "manage_memory_file", "save_episode", "save_evidence", "save_source", "supersede_note",
)
#: What this release lets a service switch on. The captures and the file commands stay here.
OPEN = (
    "add_observation", "add_plan_item", "add_record", "change_records", "create_note", "edit_note", "edit_plan_item", "edit_record", "save_episode",
    "supersede_note",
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
    monkeypatch.setenv(save_audit.SETTING, "on")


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
                wire = {"action": "replace_text"} if public == "edit_note" else {}
                monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_, public=public, wire=wire: (public, wire))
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
        **dict.fromkeys(PORTED, {"state": "off", "reason": "not_open"}), **dict.fromkeys(OPEN, {"state": "on"})}
    with pytest.raises(SystemExit) as refused:
        cli.main(["save-core", "on", "add_observation", "save_source"])
    assert refused.value.code == 2 and "keeps save_source in the service" in capsys.readouterr().err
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
    for command in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")
    assert sent_to_the_core(tmp_path) == {*opened}
    monkeypatch.setenv(save_audit.SETTING, "off")
    assert sent_to_the_core(tmp_path) == set()
    monkeypatch.setenv(save_audit.SETTING, "on")
    assert cli.main(["save-core", "off"]) == 0
    assert sent_to_the_core(tmp_path) == set()
    assert cli.main(["save-core", "on", "add_record", "save_episode"]) == 0
    assert sent_to_the_core(tmp_path) == {"add_record", "save_episode"}


@pytest.mark.parametrize("command", PORTED)
def test_a_release_opens_one_command_with_its_name_alone(
    tmp_path: Path, sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, command: str,
    sent_to_the_core: Callable[[Path], set[str]],
) -> None:
    """Catches a command that needs more than its name in the list, or that opens another one with it."""
    monkeypatch.setattr(save_route, "_OPEN", (command,))
    for ported in PORTED:
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{ported.upper()}", "on")
    assert sent_to_the_core(tmp_path) == {command}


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


class _Claims:
    """The claim of one save, whose write to the disk ends when ``write`` returns."""

    def __init__(self, write: Callable[[], object]) -> None:
        self.write, self.said = write, []

    def ask_core(self, _key: str, _token: str) -> bool:
        held = bool(self.write())
        self.said.append("written")
        return held

    def core_refused(self, _key: str) -> None:
        self.said.append("refused")


def test_what_a_save_needs_is_read_while_its_claim_is_written(
    before_the_page: Callable[[str], str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a save that waits for the disk first and reads afterwards, or the other way round. Each waits here for the
    other to begin."""
    both = threading.Barrier(2, timeout=10)

    def state(*_: object, **__: object) -> None:
        both.wait()
        raise save_route._Passed("both began")

    monkeypatch.setattr(save_route, "_state", state)
    claims = _Claims(lambda: both.wait() is not None)
    manager = SimpleNamespace(
        _mutation_coordinator_for=lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: False), idempotency=claims)
    with request_scope(owner_principal(surface="mcp")), pytest.raises(save_route._Passed, match="both began"):
        save_route._request(manager, tmp_path, "add_observation", "token", {}, key="key", public_key=None)  # type: ignore[arg-type]
    assert claims.said == ["written", "refused"], "Python saves before the claim says that the core cannot"


@pytest.mark.parametrize(("write", "body", "raised", "said"), [
    (lambda: True, None, None, ["written"]),
    (lambda: False, None, "claimed_before", ["written"]),
    (lambda: True, "unstated", "unstated", ["written", "refused"]),
    (lambda: False, "unstated", "unstated", ["written"]),
    (lambda: 1 / 0, None, "division", []),
    (lambda: 1 / 0, "unstated", "unstated", []),
])
def test_no_save_goes_on_before_its_claim_is_written(
    write: Callable[[], object], body: str | None, raised: str | None, said: list[str],
) -> None:
    """Catches a core that hears of a save whose claim does not name it yet: after a crash the caller's retry would save a
    second time. And a claim that Python still counts as the core's, where the core was never asked."""
    claims = _Claims(lambda: time.sleep(0.05) or write())
    with nullcontext() if raised is None else pytest.raises((save_route._Passed, ZeroDivisionError), match=raised):
        with save_route._claim_holds(SimpleNamespace(idempotency=claims), "key", "token"):  # type: ignore[arg-type]
            if body is not None:
                raise save_route._Passed(body)
    assert claims.said == said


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


def test_python_refuses_a_page_while_the_corpus_is_not_read_yet(
    before_the_page: Callable[[str], str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a page that the core saves after a start, or after a wide change, while Python's own save would have its
    caller wait. Where Python would build the corpus itself, it refuses nothing and the route builds none."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    semantic_contract.reset_corpus_context_cache()
    built = []
    build = semantic_contract._build_corpus_context_with_census
    monkeypatch.setattr(
        semantic_contract, "_build_corpus_context_with_census", lambda *given, **more: built.append(1) or build(*given, **more))
    assert before_the_page("add_observation") == "the core is asked" and not built
    monkeypatch.setattr(runtime, "on_store_thread", lambda _root: True)
    assert [before_the_page(command) for command in GATED] == ["corpus_warming"] + ["the core is asked"] * 4
    assert built == [1]
    walked, walk = [], save_state.walk
    monkeypatch.setattr(save_state, "walk", lambda root: walked.append(walk(root)) or walked[-1])
    monkeypatch.setattr(semantic_contract, "corpus_follows", lambda _root, files: files is walked[-1])
    given, state = [], save_route._state
    monkeypatch.setattr(save_route, "_state", lambda *_, files, **__: given.append(files) or state())
    assert before_the_page("add_observation") == "the core is asked"
    assert (built, len(walked)) == ([1], 1), "a corpus that follows the store is asked for no more than that"
    assert given == walked, "the state is read from another walk"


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
    metrics.observe_duration_ms(save_route.HANDED_BACK_METRIC, 12, {"command": "save_episode"})
    metrics.save_snapshot(state_dir)

    said = resource_status.collect()["save_core"]
    assert said["as_of"] == int(metrics.snapshot_path(state_dir).stat().st_mtime)
    unused = {**off, "core": 0, "python": {}, "turn_ms": None, "handed_back_ms": None}
    assert said["commands"] == {
        **dict.fromkeys(PORTED, unused),
        "save_episode": {**on, "core": 3, "python": {"no_lease": 1},
                         "turn_ms": {"saves": 3, "mean": 26.0, "p50_below": 50, "max_below": 50},
                         "handed_back_ms": {"saves": 1, "mean": 12.0, "p50_below": 25, "max_below": 25}},
    }
    counts = "3 saves by the core, 1 by Python (no_lease 1), each 12.0 ms later on average because the core was asked first"
    assert save_route.lines(said) == [f"save_episode: on, {counts}"]
    # After its switch went off, the owner still sees that the core saved here.
    said["commands"]["save_episode"]["state"] = "off"
    assert save_route.lines(said) == [f"save_episode: off, {counts}"]


@pytest.mark.parametrize(("name", "public", "wire", "proven"), [
    ("edit_memory", "edit_note", {"action": "replace_section", "heading": "Tides", "new_text": "Low"}, "replace_section append"),
    ("edit_memory", "edit_note", {"action": "replace_section", "heading": "Tides", "new_text": "Low", "position": "replace"},
     "replace_section replace"),
    ("observe_memory", "edit_note", {"action": "remove_observation", "observation": "x"}, "remove_observation"),
    ("record_memory", "add_record", {"collection": "Harbor works", "item": {}, "new_collection": {"title": "Harbor works"}},
     "new_collection"),
    ("plan_memory", "edit_plan_item", {"plan_item": "x", "status": "done"}, "status"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_python_makes_an_operation_that_no_real_request_proved(
    sound_sqlite: None, monkeypatch: pytest.MonkeyPatch, name: str, public: str, wire: dict, proven: str,
) -> None:
    """Catches a kind of edit that goes to the core because real requests of another kind of the same command were equal."""
    monkeypatch.setenv(f"EVERMATTER_SAVE_CORE_{public.upper()}", "on")
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda *_: (public, wire))
    monkeypatch.setattr(save_route, "_save", lambda *_, **__: {"leaf_result": "core"})

    def counted() -> int:
        return sum(entry["value"] for entry in metrics.snapshot()["counters"]
                   if entry["labels"] == {"command": public, "by": "python", "reason": "operation_unproven"})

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


def test_every_edit_that_a_caller_can_ask_for_has_a_name_in_the_list_of_the_accepted_ones() -> None:
    """Catches an action that Python makes for each caller, because its name is missing here or written otherwise."""
    actions = public_surface.public_surface().tools["edit_note"].model.model_fields["action"].annotation.__args__
    assert {each.split()[0] for each in save_route._ACCEPTED["edit_note"]} == set(actions)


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


@pytest.mark.parametrize("is_old", [False, True], ids=["the same state", "an old state"])
@pytest.mark.parametrize(("pages", "placeless", "asked"), [(2, "", 3), (9, "", 1 + save_route._ASKS_AGAIN), (2, "Page 0.md", 2)],
                         ids=["found", "too many", "a page without a place"])
def test_the_core_is_asked_again_with_the_places_that_it_lacked(pages: int, placeless: str, asked: int, is_old: bool) -> None:
    """Catches a first save after a start that the core never makes, one that is sent on under a new token and so could
    stand twice, one whose later ask has nobody to confirm it at its commit, and one that asks for places for ever."""
    lacking, asks = [f"Page {number}.md" for number in range(pages)], []

    def confirm(_fencing_token: int) -> str:
        return "a policy"

    def place(_moves: object, _until: float) -> tuple[str, None]:
        return "all", None

    def save(
        _command: str, _wire: dict, *, token: str, budget_ms: int, state: dict[str, dict], confirm: object, place: object,
        places: object,
    ) -> save_protocol.SaveReply:
        assert places is unanswered
        asks.append((token, budget_ms, confirm, place))
        assert state["file"] == held, "a later ask lost the file of the save"
        if missing := [page for page in lacking if page not in state["inputs"]]:
            return save_protocol.SaveReply(save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=missing[:1])
        return save_protocol.SaveReply(save_protocol.SAVED, None)

    held, known, read = {"path": "a staged file"}, dict[str, dict](), []

    def state(_owners: tuple[str, ...], pages: list[str], files: object, *, seconds: float) -> dict[str, dict]:
        assert files is None, "a later ask reads the files as they are then"
        assert 0 < seconds <= save_route.BUDGET_MS / 1000, "a later state waits no longer than the save's budget"
        read.append(pages)
        known.update({page: {} for page in pages if page != placeless})
        return {"inputs": {**known}}

    def with_places(stated: dict[str, dict], pages: list[str], *, seconds: float) -> dict[str, dict] | None:
        assert 0 < seconds <= save_route.BUDGET_MS / 1000
        placed = {page: {} for page in pages if page != placeless}
        return None if is_old else {**stated, "inputs": {**stated["inputs"], **placed}}

    unanswered = object()
    route = SimpleNamespace(client=SimpleNamespace(save=save), state=state, with_places=with_places, places=unanswered)
    reply = save_route._ask(route, "add_observation", {}, "a token", {"state": {"inputs": {}, "file": held}}, confirm, place)

    assert len(read) == (asked - 1 if is_old else 0)

    assert (reply.status == save_protocol.SAVED) is (asked == pages + 1 and not placeless)
    assert len(asks) == asked
    assert {(token, asker, placer) for token, _budget, asker, placer in asks} == {("a token", confirm, place)}
    assert max(budget for _token, budget, *_asker in asks) <= save_route.BUDGET_MS


def test_a_save_that_waits_too_long_for_the_state_goes_to_python_and_the_next_one_finds_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a save whose caller waits for a whole read of a large vault, a read that is thrown away with the save that
    left it, and one that still holds the vault's state when the save's own time is over."""
    go_on, states = threading.Event(), []

    def at(_view: object, owners: tuple[str, ...], _asked: tuple[str, ...], _files: object) -> dict[str, dict]:
        if not states:
            assert go_on.wait(30)
        states.append(threading.current_thread() is threading.main_thread())
        return {owner: {} for owner in owners}

    monkeypatch.setattr(save_route.Route, "_keep_fresh", lambda _route: None)
    route = save_route.Route(tmp_path, tmp_path / "no.sock")
    monkeypatch.setattr(route, "_kept", SimpleNamespace(at=at))
    monkeypatch.setattr(read, "snapshot", lambda *_, **__: nullcontext())
    monkeypatch.setattr(save_route, "STATE_SECONDS", 0.05)
    with pytest.raises(save_route._Passed, match="^state_late$"):
        save_route._state(route, "add_observation")
    assert not states
    go_on.set()
    monkeypatch.setattr(save_route, "STATE_SECONDS", 30)
    assert save_route._state(route, "add_observation") == {"inputs": {}, "note": save_state_notes.missing()}
    assert route.state(("inputs",)) == {"inputs": {}}, "a read ahead of the saves has no bound"
    for _ in range(3000):
        if len(states) == 3:
            break
        time.sleep(0.01)
    assert sorted(states) == [False, False, True], "the read that the first save left goes on"


def test_the_state_is_read_with_nothing_of_the_request_that_waits_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a state in the words of one caller's surface, which every later save gets, and a read that finds the store
    view of a request in another thread, which the store refuses once another writer has saved."""
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")
    bound = ContextVar("bound", default=None)
    monkeypatch.setattr(save_route.Route, "_keep_fresh", lambda _route: None)
    route = save_route.Route(tmp_path, tmp_path / "no.sock")
    monkeypatch.setattr(route, "_kept", SimpleNamespace(
        at=lambda *_: {"inputs": {"surface": capabilities.current_active_surface(), "bound": bound.get()}}))
    monkeypatch.setattr(read, "snapshot", lambda *_, **__: nullcontext())
    with capabilities.active_surface(public):
        bound.set("a request's view")
        assert save_route._state(route, "add_observation") == {"inputs": {"surface": None, "bound": None}}


def test_a_service_reads_the_state_before_its_first_save(
    tmp_path: Path, state_dir: Path, sound_sqlite: None, all_open: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a first save that waits for a read of the whole vault, a start that reads a state which no command is on
    for, and one that fails where the service has no engine."""
    read_for, is_read, engine = [], threading.Event(), SimpleNamespace(socket_path=tmp_path / "no.sock")

    def state(_route: save_route.Route, owners: tuple[str, ...]) -> None:
        read_for.append(set(owners))
        is_read.set()

    monkeypatch.setattr(save_route.Route, "state", state)
    monkeypatch.setattr(save_route, "_ROUTES", {})
    monkeypatch.setattr(save_route, "_FOLLOWED_SECONDS", 0)
    monkeypatch.setattr(read_engine_client, "client", lambda: engine)
    save_route.read_ahead(tmp_path)
    assert not save_route._ROUTES
    save_route.switch(["add_observation"], "on")
    save_route.read_ahead(tmp_path)
    assert is_read.wait(30)
    assert read_for == [{"inputs", "note"}]
    monkeypatch.setattr(read_engine_client, "client", lambda: None)
    save_route.read_ahead(tmp_path / "another")


def test_the_core_is_told_the_places_that_it_asks_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a save that goes back to Python for a page that Python can place, places that another save's question gets,
    and a plan that is made again and then commits by the permission of the plan before it."""
    def said(op: str, **more: object) -> dict[str, object]:
        return {**{name: sent[0][name] for name in ("id", "token")}, "op": op, **more}

    def call(frame: dict, _deadline: float, body: bytes | None = None) -> dict[str, object]:
        sent.append(frame)
        return next(core)

    def questions() -> Iterator[dict[str, object]]:
        for page in ("Notes/One.md", "Notes/Two.md"):
            yield said("places", paths=[page])
            yield said("may_write", governance="a policy", targets=[{"kind": "original", "path": page}])
        yield {**said("places", paths=["Notes/One.md"]), "token": "another save"}
        yield said("confirm", fencing_token=1, governance="a policy", within_ms=100, moves=[{"to": "Notes/Two.md"}])
        yield said("save", status=save_protocol.SAVED, terminal={}, revision=2)

    sent, core = [], questions()
    monkeypatch.setattr(save_targets, "allowed", lambda _root, targets: targets)
    client = save_protocol.SaveClient(Path("no.sock"))
    monkeypatch.setattr(client, "_checkout", lambda _deadline: SimpleNamespace(call=call))
    monkeypatch.setattr(client, "_checkin", lambda _connection: None)

    reply = client.save(
        "save_source", {}, token="a token", principal={}, given=SimpleNamespace(ids=[]), budget_ms=1000, store={},
        digests={"governance": "a policy"}, confirm=lambda _fencing_token: "a policy", write_root=Path(),
        place=lambda _moves, _until: ("all", None), places=lambda paths: {path: {"tier": path} for path in paths})

    assert reply.status == save_protocol.SAVED
    placed = [answer.get("places") for answer in sent if answer["op"] == "places"]
    assert placed == [{"Notes/One.md": {"tier": "Notes/One.md"}}, {"Notes/Two.md": {"tier": "Notes/Two.md"}}, None]
    assert sent[-1]["placed"] == "all"


def test_a_governance_store_that_another_write_locks_sends_the_save_to_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a save that is refused before Python tried it, and a core that waits in its transaction for an answer
    that never comes. The store tells of its lock with a cut, which is no `Exception`."""
    def busy(*_: object, **__: object) -> str:
        raise governance_store.GovernanceStoreBusy

    route = SimpleNamespace(state=busy, places=busy, client=SimpleNamespace(save=lambda *_, **__: save_protocol.SaveReply(
        save_protocol.REFUSED, save_protocol.UNPLACED, unplaced=["Page.md"])))
    assert save_route._ask(route, "add_observation", {}, "a token", {"state": {}}, busy, busy).reason == save_protocol.UNPLACED
    assert save_protocol._confirmed({"op": "confirm", "fencing_token": 1}, busy, None)["holds"] is False
    asked = {"op": "places", "id": "s1", "token": "a token"}
    assert save_protocol._placed(busy, asked, {**asked, "paths": ["Page.md"]}) == asked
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
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_source", arguments))
    monkeypatch.setattr(save_route, "_save", save)
    monkeypatch.setitem(save_route._FILED, "save_source", hold)
    command = SimpleNamespace(name="capture_source", leaf=leaf)

    answer, terminal = save_route.run(None, command, (tmp_path,), {"files": ["an upload"]}, key=None, public_key=None)

    assert (answer, terminal is not None) == ("a reply", by == "core")
    assert steps == {"core": ["held", "core", "followed a reply", "let go"],
                     "core refused": ["held", "core", "python", "let go"],
                     "only python": ["held", "python", "let go"]}[by]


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
