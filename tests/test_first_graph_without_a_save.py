"""A vault with no graph state gets its first link graph from the drain, not from the next save.

A new install on existing notes, a moved or restored vault and lost state all start like this. The
drain read "no graph state" as nothing to do, so a recall reported the recorded positions as
unavailable until somebody saved a page. The other half matters as much: the build happens once,
also where it finds no typed line or no page, and a build that fails is retried under the backoff.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _page, _seed, _topics, _write
from test_domain_profiles import _set_budgets

from evermatter import (
    context_catalogue,
    deferred_index,
    delete_file,
    epistemic_graph,
    graph_drain,
    graph_sync,
    lexstore,
    note,
    serving_vault,
    unit_corrections,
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
    real = epistemic_graph.EpistemicGraphIndex._rebuild_all_off_boundary

    def after_the_drain(self, **options):
        if threading.current_thread() is not graph_drain._thread:
            assert _wait(lambda: _settled(tmp_path))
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
    """The next save's record names only its own page, and repairing that page must not end the older debt."""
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
    assert graph_drain.debt_pending(tmp_path) is True

    graph_drain.start(tmp_path)

    assert _wait(lambda: _settled(tmp_path))
    assert _graph_pages(tmp_path) == {"glaze-firing-schedule", "Garden beans"}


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
