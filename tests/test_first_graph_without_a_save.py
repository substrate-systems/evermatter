"""A vault with no graph state gets its first link graph from the drain, not from the next save.

A new install on existing notes, a moved or restored vault and lost state all start like this. The
drain read "no graph state" as nothing to do, so a recall reported the recorded positions as
unavailable until somebody saved a page. The other half matters as much: the build happens once,
also where it finds no typed line or no page, and a build that fails is retried under the backoff.
"""

from __future__ import annotations

import logging
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _page, _write
from test_domain_profiles import _set_budgets

from evermatter import (
    context_catalogue,
    deferred_index,
    epistemic_graph,
    graph_drain,
    graph_sync,
    lexstore,
    serving_vault,
    unit_corrections,
    working_set_index,
)

pytestmark = pytest.mark.timeout(180)  # a wait below may take a minute on a loaded machine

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


def _wait(predicate, timeout: float = 60.0) -> bool:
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

    graph_drain.start(vault)

    assert _wait(lambda: _available(vault)), "the drain never built the first graph"
    # A running service folds these two from the graph on its own; neither builds a graph.
    working_set_index.WorkingSetIndex(vault).rebuild()
    with closing(context_catalogue.ContextCatalogue(vault)) as catalogue:
        catalogue.rebuild()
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
    assert _wait(lambda: len(rounds) >= settled + 50)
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
    assert len(said) == 1 and said[0].exc_info, "one failure is said once, with its traceback, not at each retry"

    graph_drain.start(vault)
    assert _wait(lambda: _available(vault)), "the next build that can finish must still run"


@pytest.mark.parametrize("switch", ["drain_off", "read_only"])
def test_a_server_that_does_not_drain_or_serves_read_only_builds_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch, builds: list[float], switch: str
) -> None:
    """The dreamer waits while graph debt stands, so debt that nobody here pays would stop it for good."""
    _typed_pages(vault)
    monkeypatch.setenv(
        "EVERMATTER_DISABLE_GRAPH_DRAIN" if switch == "drain_off" else serving_vault.READ_ONLY_ENV, "1"
    )

    _fast(monkeypatch)
    rounds = _count_passes(monkeypatch)

    if switch == "drain_off":
        assert graph_drain.start(vault) is None
    else:
        assert graph_drain.start(vault) is not None
        assert _wait(lambda: len(rounds) >= 20)

    assert not any(rounds)
    assert graph_drain.debt_pending(vault) is False
    assert builds == []
    assert deferred_index.graph_full_rebuild_pending(vault) is None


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
