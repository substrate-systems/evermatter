"""A vault with no graph state gets its first link graph from the drain, not from the next save.

A new install on existing notes, a moved or restored vault and lost state all start like this. The
drain read "no graph state" as nothing to do, so a recall reported the recorded positions as
unavailable until somebody saved a page. The other half matters as much: the build happens once,
also where it finds no typed line or no page, and a build that fails is retried under the backoff.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import INSIGHTS, _page, _seed, _topics, _write
from test_domain_profiles import _set_budgets

from evermatter import (
    commands,
    context_catalogue,
    deferred_index,
    delete_file,
    epistemic_graph,
    file_watcher,
    find_corpus,
    graph_drain,
    graph_sync,
    index_sync,
    lexstore,
    note,
    recover_from_trash,
    serving_vault,
    state_migration,
    unit_corrections,
    writer_lease,
)

pytestmark = pytest.mark.timeout(900)  # a wait below ends on its event; this bounds only one that never comes

TURN = "Which glaze firing schedule suits the kiln this week?"
POSITION = "I prefer a slow cool below 600 degrees for the kiln glaze firing"
RULE = "Name the source of every firing schedule."
PROFILE = "Fires stoneware for a small pottery class."


@pytest.fixture(autouse=True)
def _drain_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_GRAPH_DRAIN", raising=False)
    for name in serving_vault.READ_ONLY_ENVS:
        monkeypatch.delenv(name, raising=False)
    yield
    graph_drain.stop()
    graph_drain._DEBT.clear()


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The start time of every whole-vault build."""
    started: list[float] = []
    real = epistemic_graph.EpistemicGraphIndex.rebuild_all

    def counted(self):
        started.append(time.monotonic())
        return real(self)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "rebuild_all", counted)
    return started


@pytest.fixture
def every_build(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """As `builds`, with the builds that a save registers: they enter one call further in."""
    started: list[float] = []
    real = epistemic_graph.EpistemicGraphIndex._rebuild_all_off_boundary

    def counted(self, **options):
        started.append(time.monotonic())
        return real(self, **options)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", counted)
    return started


def _wait(predicate, timeout: float = 600.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _available(root: Path) -> bool:
    return epistemic_graph.EpistemicGraphIndex(root).available()


def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph_drain, "DEBOUNCE_SECONDS", 0.01)
    monkeypatch.setattr(graph_drain, "RETRY_SECONDS", 0.02)
    monkeypatch.setattr(graph_drain, "IDLE_POLL_SECONDS", 0.02)


def _count_passes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Every read of the debt by the running drain: at least one for each round."""
    rounds: list[bool] = []
    real = graph_drain._pending

    def counted(root: Path) -> bool:
        rounds.append(real(root))
        return rounds[-1]

    monkeypatch.setattr(graph_drain, "_pending", counted)
    return rounds


def _typed_pages(vault: Path) -> None:
    _page(vault, "glaze-firing-schedule", body=f"Glaze firing schedule for the kiln.\n\n- [preference] {POSITION} ^cool\n")
    _page(vault, "studio-standing-rules", "stance: true\n", body=f"- [rule] {RULE} ^source\n")
    assert graph_sync.classify_epoch(vault).kind == "legacy"
    assert not epistemic_graph.sidecar_path(vault).exists()


def test_a_recall_holds_positions_the_stance_and_the_profile_after_the_start_without_a_save(
    vault: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float]
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # The replacement check's own time limit is not under test, and a loaded machine exceeds it.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    _write(
        vault, "Knowledge Base/_Schema/source-taxonomy.yaml",
        "schema_version: 1\ndomains:\n  kiln: {label: Kiln, path_label: Kiln, description: Glaze firing in the kiln.}\n",
    )
    _write(
        vault, "Knowledge Base/Profiles/kiln-profile.md",
        f"---\ntype: profile\nstatus: active\ntopics: [kiln]\n---\n\n# kiln-profile\n\n- [fact] {PROFILE} ^class\n",
    )
    _set_budgets(vault)  # the word-match floor of a small vault
    _typed_pages(vault)
    lexstore.ensure_fresh(vault)
    early = _activate(vault, turn=TURN, max_chars=8000)
    assert early["positions"]["state"] == "unavailable", "a recall may come before the build"

    graph_drain.start(vault)

    assert _wait(lambda: _available(vault)), "the drain never built the first graph"
    packet = _activate(vault, turn=TURN, max_chars=8000)
    assert packet["positions"]["state"] == "ready", packet["positions"]
    assert [item["text"] for item in packet["positions"]["items"]] == [POSITION]
    assert packet["stance"]["state"] == "ready", packet["stance"]
    assert RULE in str(packet["stance"])
    assert packet["domain_profiles"]["state"] == "ready", packet["domain_profiles"]
    assert PROFILE in str(packet["domain_profiles"])
    assert len(builds) == 1


@pytest.mark.parametrize("pages", [0, 2], ids=["empty", "no_typed_line"])
def test_a_vault_with_nothing_typed_is_built_once_over_many_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float], pages: int
) -> None:
    """The fear behind "no graph is no debt": an empty result that reads as still missing would poll forever."""
    _fast(monkeypatch)
    (tmp_path / "Knowledge Base").mkdir()
    for number in range(pages):
        _page(tmp_path, f"plain-{number}")
    rounds = _count_passes(monkeypatch)

    graph_drain.start(tmp_path)

    assert _wait(lambda: _available(tmp_path) and rounds[-1:] == [False])
    settled = len(rounds)
    assert _wait(lambda: len(rounds) >= settled + 20)
    assert not any(rounds[settled:])
    assert len(builds) == 1


def test_a_failing_first_build_backs_off_and_reads_still_work(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _fast(monkeypatch)
    monkeypatch.setattr(graph_drain, "RETRY_SECONDS", 0.2)
    _typed_pages(vault)
    lexstore.ensure_fresh(vault)
    attempts: list[float] = []

    def fail(_self):
        attempts.append(time.monotonic())
        raise RuntimeError("the build stopped")

    with monkeypatch.context() as patch, caplog.at_level(logging.INFO):
        patch.setattr(epistemic_graph.EpistemicGraphIndex, "rebuild_all", fail)
        graph_drain.start(vault)
        assert _wait(lambda: len(attempts) >= 4)
        packet = _activate(vault, turn=TURN, max_chars=8000)
        assert packet["positions"]["state"] == "unavailable"
        assert "glaze-firing-schedule" in str(packet)
        assert deferred_index.graph_full_rebuild_pending(vault) is not None
        graph_drain.stop(timeout=30)

    gaps = [later - earlier for earlier, later in zip(attempts, attempts[1:], strict=False)]
    assert gaps[1] >= 0.4 and gaps[2] >= 0.8, "each retry waits twice as long as the one before"
    said = [record for record in caplog.records if record.getMessage().startswith("full graph convergence failed")]
    assert len(said) == len(attempts), "each attempt says why it failed"
    assert all("the build stopped" in record.getMessage() for record in said)
    assert [bool(record.exc_info) for record in said] == [True] + [False] * (len(said) - 1), "one traceback a run"

    graph_drain.start(vault)
    assert _wait(lambda: _available(vault)), "the next build that can finish must still run"


def test_a_read_only_vault_gets_its_first_graph_and_no_file_changes(
    vault: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float]
) -> None:
    """Nobody can save there, so without this build its positions would stay unavailable for good."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 600.0)
    _fast(monkeypatch)
    _typed_pages(vault)
    lexstore.ensure_fresh(vault)
    monkeypatch.setenv(serving_vault.READ_ONLY_ENV, "1")
    before = {path: path.read_bytes() for path in vault.rglob("*") if path.is_file()}

    graph_drain.start(vault)

    assert _wait(lambda: _available(vault))
    packet = _activate(vault, turn=TURN, max_chars=8000)
    assert [item["text"] for item in packet["positions"]["items"]] == [POSITION]
    assert {path: path.read_bytes() for path in vault.rglob("*") if path.is_file()} == before
    assert len(builds) == 1


@pytest.mark.parametrize("stopped_build", [False, True], ids=["no_state", "marker_of_a_stopped_build"])
def test_with_the_drain_off_nothing_is_built_and_the_dreamer_does_not_wait(
    vault: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float], stopped_build: bool
) -> None:
    """The dreamer waits while graph debt stands, so debt that nobody here pays would stop it for good."""
    _typed_pages(vault)
    if stopped_build:
        deferred_index.mark_graph_full_rebuild(vault, generation=0)
    monkeypatch.setenv("EVERMATTER_DISABLE_GRAPH_DRAIN", "1")

    assert graph_drain.start(vault) is None

    assert graph_drain.debt_pending(vault) is False
    assert builds == []


def test_the_same_failure_after_a_publication_by_another_route_is_a_new_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _typed_pages(vault)

    def fail(_self):
        raise OSError(28, "No space left on device")

    def attempt() -> logging.LogRecord:
        caplog.clear()
        deferred_index.mark_graph_full_rebuild(vault, generation=0)
        with monkeypatch.context() as patch:
            patch.setattr(epistemic_graph.EpistemicGraphIndex, "rebuild_all", fail)
            epistemic_graph.converge_full_graph_marker(vault)
        [record] = [each for each in caplog.records if each.name == epistemic_graph.log.name and each.levelno >= logging.WARNING]
        assert "No space left" in record.getMessage()
        return record

    assert attempt().exc_info
    assert not attempt().exc_info
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    epistemic_graph.sidecar_path(vault).unlink()
    assert attempt().exc_info


def _graph_pages(root: Path) -> set[str]:
    with closing(sqlite3.connect(f"file:{epistemic_graph.sidecar_path(root)}?mode=ro", uri=True)) as conn:
        return {Path(path).stem for (path,) in conn.execute("SELECT path FROM graph_nodes WHERE kind = 'file'")}


def _settled(root: Path) -> bool:
    """What a reader and the background worker go by: the graph answers and owes nothing."""
    return _available(root) and not graph_drain.debt_pending(root)


def _page_arrives_unwatched(root: Path) -> None:
    _page(root, "glaze-firing-schedule", body=f"- [preference] {POSITION} ^cool\n")
    assert _settled(root), "no event names the page, so nothing knows about it yet"


def _save(root: Path, title: str = "Garden beans") -> None:
    note.note(
        root, title=title, note_type="insight",
        content=f"{title}, see [[glaze-firing-schedule]].\n\n## Observations\n\n- [fact] {title} grow in the garden bed ^bed\n",
    )


@pytest.mark.parametrize("first_act", ["save", "deletion"])
def test_a_page_that_arrives_unwatched_after_the_first_build_joins_the_graph_at_the_first_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_act: str
) -> None:
    """No event names it, and the graph reads as available, so only the save can bring it in."""
    _fast(monkeypatch)
    old_page = _page(tmp_path, "old-kiln-log")
    graph_drain.start(tmp_path)
    assert _wait(lambda: _settled(tmp_path))
    _page_arrives_unwatched(tmp_path)

    if first_act == "save":
        _save(tmp_path)
    else:
        delete_file.delete_file(tmp_path, path=old_page, confirm=True)

    assert _wait(lambda: _settled(tmp_path))
    assert _graph_pages(tmp_path) == {
        "glaze-firing-schedule", *(["old-kiln-log", "Garden beans"] if first_act == "save" else [])
    }


def test_the_graph_does_not_read_settled_while_the_first_save_still_owes_its_whole_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The forced order: the drain is done with the saved page before the save's own whole build may start."""
    _fast(monkeypatch)
    (tmp_path / "Knowledge Base").mkdir()
    graph_drain.start(tmp_path)
    assert _wait(lambda: _settled(tmp_path))
    _page_arrives_unwatched(tmp_path)
    when_settled: list[set[str]] = []
    rounds = _count_passes(monkeypatch)
    real = epistemic_graph.EpistemicGraphIndex._rebuild_all_off_boundary

    def after_the_drain(self, **options):
        if threading.current_thread() is not graph_drain._thread:
            seen = len(rounds)
            assert _wait(lambda: len(rounds) >= seen + 5)
            if _settled(tmp_path):
                when_settled.append(_graph_pages(tmp_path))
        return real(self, **options)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", after_the_drain)
    _save(tmp_path)

    assert _wait(lambda: _settled(tmp_path))
    for pages in [*when_settled, _graph_pages(tmp_path)]:
        assert {"glaze-firing-schedule", "Garden beans"} <= pages


def test_the_whole_build_a_first_save_owes_stays_owed_until_one_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast(monkeypatch)
    (tmp_path / "Knowledge Base").mkdir()
    graph_drain.start(tmp_path)
    assert _wait(lambda: _settled(tmp_path))
    _page_arrives_unwatched(tmp_path)
    failed: list[bool] = []

    def full_disk(_self, **_options):
        failed.append(threading.current_thread() is graph_drain._thread)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", full_disk)
        _save(tmp_path)
        _save(tmp_path, "Garden peas")
        assert _wait(lambda: failed.count(True) >= 2 or _settled(tmp_path))
        assert graph_drain.debt_pending(tmp_path) is True, "nothing would ever bring the arrived page in"
        assert "glaze-firing-schedule" not in _graph_pages(tmp_path)

    assert _wait(lambda: _settled(tmp_path))
    assert {"glaze-firing-schedule", "Garden beans", "Garden peas"} <= _graph_pages(tmp_path)


def test_the_whole_build_a_first_deletion_owes_survives_the_next_save_while_no_drain_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next save's record names only its own page, and repairing that page must not end the older debt.

    The next server follows file events, but no event named the page that arrived before it started.
    """
    _fast(monkeypatch)
    old_page = _page(tmp_path, "old-kiln-log")
    graph_drain.start(tmp_path)
    assert _wait(lambda: _settled(tmp_path))
    _page_arrives_unwatched(tmp_path)
    graph_drain.stop(timeout=30)

    def full_disk(_self, **_options):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", full_disk)
        delete_file.delete_file(tmp_path, path=old_page, confirm=True)
        _save(tmp_path)
    assert deferred_index.graph_full_rebuild_pending(tmp_path) is not None, "as where no graph exists"

    monkeypatch.setattr(find_corpus, "file_events_serve", lambda _root, _scope: True)
    graph_drain.start(tmp_path)

    assert _wait(lambda: _settled(tmp_path))
    assert _graph_pages(tmp_path) == {"glaze-firing-schedule", "Garden beans"}


def _as_request(root: Path, act) -> None:
    """Run `act` as a command or a tool call does: it may answer while its graph work is still pending."""
    def leaf(_vault_root: Path, **_kwargs: object) -> dict[str, object]:
        act()
        writer_lease.mark_active_mutation_committed()
        return {"status": "committed", "mutated": True}

    writer_lease.get_manager().invoke(SimpleNamespace(name="remember", read_only=False, leaf=leaf), (root,), {})


def _in_background(_root: Path, act) -> None:
    """Run `act` as the file watcher and a server's receipt-owned fan-out do: nobody waits for its graph."""
    with graph_sync.standalone_join_waived():
        act()


def _served_once(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server's drain ran here until it had nothing left to do, and stopped before anybody saved."""
    _fast(monkeypatch)
    rounds = _count_passes(monkeypatch)
    graph_drain.start(root)
    assert _wait(lambda: len(rounds) >= 5 and not rounds[-1])
    graph_drain.stop(timeout=30)


def _stopped_before_its_first_build(root: Path, monkeypatch: pytest.MonkeyPatch, meanwhile=lambda: None) -> None:
    """A server's drain raised the marker of its first build and was in that build when the server stopped."""
    _fast(monkeypatch)
    building = threading.Event()

    def cut_off(_self, **_options):
        building.set()
        graph_drain._stop.wait(600)
        raise RuntimeError("the server stopped")

    with monkeypatch.context() as patch:
        patch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", cut_off)
        graph_drain.start(root)
        assert building.wait(600)
        meanwhile()
        graph_drain.stop(timeout=60)
    assert not graph_drain.running()
    assert deferred_index.graph_full_rebuild_pending(root) is not None
    assert not epistemic_graph.sidecar_path(root).exists()


def _trash_from_an_earlier_vault(root: Path, stem: str) -> str:
    """A page in the trash of a vault that was copied here, so no graph state of the deletion came along."""
    earlier = root.with_name(f"{root.name}-earlier")
    page = _write(earlier, f"{INSIGHTS}/{stem}.md", f"---\ntype: insight\nstatus: draft\n---\n\n# {stem}\n")
    deleted = delete_file.delete_file(earlier, path=page, confirm=True)
    shutil.copytree(earlier / "Knowledge Base/_trash", root / "Knowledge Base/_trash")
    return deleted.trash_path


def _become(root: Path, monkeypatch: pytest.MonkeyPatch, process: str) -> None:
    """Make this process one that runs no graph drain: a command, or a server without one."""
    server = process != "command"
    # The suite holds every vault's rebuilds to the test's lifetime, as a server does; a command holds none.
    graph_sync.rebuild_coordinator(root).bind_shutdown(threading.Event() if server else None)
    if process == "server_with_the_drain_off":
        monkeypatch.setenv("EVERMATTER_DISABLE_GRAPH_DRAIN", "1")
    elif process == "server_whose_drain_died":
        with monkeypatch.context() as patch:
            patch.setattr(graph_drain, "_run", lambda _root: None)
            graph_drain.start(root).join(60)
    elif process == "server_whose_drain_could_not_start":
        def no_thread_left(_thread: threading.Thread) -> None:
            raise RuntimeError("can't start new thread")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", no_thread_left)
            with pytest.raises(RuntimeError):
                graph_drain.start(root)


@pytest.mark.parametrize(
    ("process", "act", "caller"),
    [
        ("command", "save", _as_request),
        ("command", "deletion", _as_request),
        ("command", "write_without_graph_input", _as_request),
        ("server_with_the_drain_off", "save", _as_request),
        ("server_with_the_drain_off", "save", _in_background),
        ("server_with_the_drain_off", "deletion", _as_request),
        ("server_whose_drain_died", "save", _as_request),
        ("server_whose_drain_could_not_start", "save", _as_request),
    ],
)
def test_where_no_drain_runs_the_first_act_builds_the_graph_as_if_none_had_been_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_build: list[float], process: str, act: str, caller
) -> None:
    """The graph that an earlier server built takes no build away from the act and leaves no marker behind it."""
    old_page = _page(tmp_path, "old-kiln-log")
    unread = tmp_path / "Knowledge Base/_trash/slab-roller.md"
    unread.parent.mkdir()
    unread.write_text("# slab-roller\n", encoding="utf-8")
    _served_once(tmp_path, monkeypatch)
    _become(tmp_path, monkeypatch, process)
    _page(tmp_path, "glaze-firing-schedule", body=f"- [preference] {POSITION} ^cool\n")
    every_build.clear()

    acts = {
        "save": lambda: _save(tmp_path),
        "deletion": lambda: delete_file.delete_file(tmp_path, path=old_page, confirm=True),
        "write_without_graph_input": lambda: index_sync.upsert_after_write(tmp_path, [unread]),
    }
    caller(tmp_path, acts[act])

    assert graph_sync.drain_active_rebuilds(timeout=600), "the wait of a command before it exits"
    assert deferred_index.graph_full_rebuild_pending(tmp_path) is None
    if act == "write_without_graph_input":
        assert every_build == []
        return
    assert len(every_build) == 1
    pages = {"glaze-firing-schedule", *(["old-kiln-log", "Garden beans"] if act == "save" else [])}
    assert _settled(tmp_path)
    assert _graph_pages(tmp_path) == pages

    every_build.clear()
    monkeypatch.delenv("EVERMATTER_DISABLE_GRAPH_DRAIN", raising=False)
    _served_once(tmp_path, monkeypatch)
    assert every_build == [], "a later drain finds no whole build left to pay"
    assert _graph_pages(tmp_path) == pages


@pytest.mark.parametrize(
    ("process", "act"),
    [
        ("command", "deletion"),
        ("command", "restore"),
        ("command", "evidence"),
        ("server_with_the_drain_off", "deletion"),
        ("server_with_the_drain_off", "restore"),
        ("server_with_the_drain_off", "evidence"),
        ("server_whose_drain_died", "deletion"),
        ("server_whose_drain_could_not_start", "deletion"),
    ],
)
@pytest.mark.parametrize("queued_meanwhile", [False, True], ids=["alone", "after_a_deletion_during_the_build"])
def test_the_first_act_after_a_server_stopped_in_its_first_build_builds_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_build: list[float], process: str, act: str,
    queued_meanwhile: bool,
) -> None:
    """No drain runs here to pay the marker which that server left, so the act may not leave the build to one."""
    root = tmp_path / "vault"
    old_page = _page(root, "old-kiln-log")
    _page(root, "glaze-firing-schedule", body=f"- [preference] {POSITION} ^cool\n")
    trash_path = _trash_from_an_earlier_vault(root, "slab-roller")
    other_page = _page(root, "old-wheel-log")
    _stopped_before_its_first_build(root, monkeypatch, *([
        lambda: _as_request(root, lambda: delete_file.delete_file(root, path=other_page, confirm=True))
    ] if queued_meanwhile else []))
    _become(root, monkeypatch, process)
    every_build.clear()

    _as_request(root, {
        "deletion": lambda: delete_file.delete_file(root, path=old_page, confirm=True),
        "restore": lambda: recover_from_trash.recover_from_trash(root, trash_path=trash_path),
        "evidence": lambda: commands.op_preserve_evidence(
            root, scope="Kiln", category="Logs", filename="firing.txt", content="Cone six at noon."
        ),
    }[act])

    assert graph_sync.drain_active_rebuilds(timeout=600), "the wait of a command before it exits"
    assert len(every_build) == 1
    assert deferred_index.graph_full_rebuild_pending(root) is None
    # The record that the deletion in the server queued stays for a later drain, as behind any marker.
    assert _available(root) if queued_meanwhile else _settled(root)
    pages = _graph_pages(root)
    assert "glaze-firing-schedule" in pages
    assert ("old-wheel-log" in pages) == (not queued_meanwhile)
    assert ("old-kiln-log" in pages, "slab-roller" in pages) == (act != "deletion", act == "restore")
    assert any("firing" in page and page != "glaze-firing-schedule" for page in pages) == (act == "evidence")


def test_after_its_own_failed_build_a_command_leaves_the_marker_as_after_any_failed_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that cannot finish is not tried again by every later command."""
    old_pages = [_page(tmp_path, f"old-kiln-log-{number}") for number in range(3)]
    _stopped_before_its_first_build(tmp_path, monkeypatch)
    _become(tmp_path, monkeypatch, "command")
    attempts: list[int] = []

    def full_disk(_self, **_options):
        attempts.append(1)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_off_boundary", full_disk)
        for page in old_pages:
            _as_request(tmp_path, lambda page=page: delete_file.delete_file(tmp_path, path=page, confirm=True))
            assert graph_sync.drain_active_rebuilds(timeout=600)
            assert len(attempts) == 1
            assert deferred_index.graph_full_rebuild_pending(tmp_path) is not None


def test_a_server_without_a_drain_leaves_the_marker_to_its_file_watcher_while_that_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_build: list[float]
) -> None:
    old_pages = [_page(tmp_path, f"old-kiln-log-{number}") for number in range(2)]
    _stopped_before_its_first_build(tmp_path, monkeypatch)
    _become(tmp_path, monkeypatch, "server_with_the_drain_off")
    every_build.clear()
    died = threading.Event()
    watcher = file_watcher.FileWatcher(tmp_path)
    monkeypatch.setattr(watcher, "_run_reconcile", died.wait)
    watcher._start_reconcile_thread()
    try:
        _as_request(tmp_path, lambda: delete_file.delete_file(tmp_path, path=old_pages[0], confirm=True))
        assert every_build == []
        assert deferred_index.graph_full_rebuild_pending(tmp_path) is not None
    finally:
        died.set()
        watcher._reconcile_thread.join(60)

    _as_request(tmp_path, lambda: delete_file.delete_file(tmp_path, path=old_pages[1], confirm=True))
    assert len(every_build) == 1
    assert _available(tmp_path)
    assert not _graph_pages(tmp_path) & {Path(page).stem for page in old_pages}


@pytest.mark.parametrize(
    ("built", "act"),
    [(True, "save"), (True, "deletion"), (False, "deletion"), (False, "restore"), (False, "evidence")],
)
def test_the_first_real_command_after_a_server_stopped_builds_the_graph_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built: bool, act: str
) -> None:
    root = tmp_path / "vault"
    shutil.copytree(Path(epistemic_graph.__file__).parent / "_scaffold/_Schema", root / "Knowledge Base/_Schema")
    assert state_migration.bootstrap_fresh_state(root)
    old_page = _page(root, "old-kiln-log")
    trash_path = _trash_from_an_earlier_vault(root, "slab-roller")
    (_served_once if built else _stopped_before_its_first_build)(root, monkeypatch)
    _page(root, "glaze-firing-schedule", body=f"- [preference] {POSITION} ^cool\n")
    arguments = {
        "save": [
            "remember", "--title", "Garden beans", "--field", "note_type=insight", "--content",
            "Garden beans, see [[glaze-firing-schedule]].\n\n## Observations\n\n- [fact] Beans grow in the bed ^bed\n",
        ],
        "deletion": ["manage_memory_file", "--operation", "delete", "--path", old_page, "--confirm"],
        "restore": ["manage_memory_file", "--operation", "recover", "--trash-path", trash_path],
        "evidence": [
            "preserve_evidence", "--scope", "Kiln", "--category", "Logs", "--filename", "firing.txt",
            "--content", "Cone six at noon.",
        ],
    }

    command = subprocess.run(
        [sys.executable, "-m", "evermatter", *arguments[act], "--json"],
        env={**os.environ, "EVERMATTER_VAULT_PATH": str(root)}, cwd=tmp_path, capture_output=True, text=True,
    )

    assert command.returncode == 0, command.stdout + command.stderr
    assert deferred_index.graph_full_rebuild_pending(root) is None
    saved = graph_sync.read_checkpoint(root)
    assert saved is not None
    assert graph_sync.acknowledged_checkpoint(root) == graph_sync.GraphBuildOutcome.covering(saved)
    pages = _graph_pages(root)
    assert "glaze-firing-schedule" in pages
    assert ("Garden beans" in pages, "slab-roller" in pages) == (act == "save", act == "restore")
    assert ("old-kiln-log" in pages) == (act != "deletion")
    assert any("firing" in page and page != "glaze-firing-schedule" for page in pages) == (act == "evidence")


def test_a_page_joins_its_topic_in_a_managed_server_when_the_recall_came_before_the_build(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build moves no page, so nothing but the publication can ask for the membership edges."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _fast(monkeypatch)
    _seed(vault)
    lexstore.ensure_fresh(vault)

    def topics() -> tuple[str, ...]:
        with closing(context_catalogue.ContextCatalogue(vault)) as catalogue:
            return _topics(catalogue).get("dock-roster", ())

    _activate(vault, turn="Which quay mooring lines are rated?", max_chars=8000)
    assert topics() == ()
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)

    graph_drain.start(vault)

    assert _wait(lambda: topics() == ("harbour",))


def test_a_restart_adopts_the_first_graph_and_does_not_build_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float]
) -> None:
    _fast(monkeypatch)
    _typed_pages(vault)
    graph_drain.start(vault)
    assert _wait(lambda: _available(vault))
    graph_drain.stop(timeout=30)
    epistemic_graph.clear_publication_memos()
    epistemic_graph.clear_snapshot_proofs()
    rounds = _count_passes(monkeypatch)

    graph_drain.start(vault)

    assert _wait(lambda: len(rounds) >= 20)
    assert not any(rounds)
    assert _available(vault) is True
    assert len(builds) == 1
