"""A promoted worker warms its own request path, not a standby's caches.

Ruling 2026-09-28: a quiet-mode standby keeps skipping its cache warm (the
overlap with the outgoing worker is what quiet mode protects). Instead, once
retrieval is admitted, activation runs ONE internal activation that writes no
activation log, and after the startup drain the embedding matrix is warmed
off the activation thread so nothing waits on it.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import commands, query_log, readiness, server_runtime


@pytest.fixture(autouse=True)
def _fresh_readiness():
    readiness.reset()
    yield
    readiness.reset()


def test_the_request_path_warms_after_admission_and_the_matrix_after_the_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    vault = tmp_path / "vault"
    vault.mkdir()
    calls: list[str] = []
    warm_states: list[str | None] = []
    matrix_warmed = threading.Event()

    class Watcher:
        seeds_recall_projections = True

        def wait_until_seeded(self, timeout=None) -> bool:
            return True

        def finish_startup_recovery(self) -> None:
            calls.append("drain")

        def arm_optional_recovery(self) -> None:
            pass

    def start_compute(_root, **_kwargs) -> None:
        readiness.begin_warm()
        readiness.mark_ready("retrieval_catalog")
        readiness.mark_ready("semantic_corpus")

    monkeypatch.setattr(server_runtime, "_start_compute_runtime", start_compute)
    monkeypatch.setattr(server_runtime, "_start_file_watcher", lambda _root: Watcher())
    monkeypatch.setattr(server_runtime, "_start_graph_drain", lambda _root: None)
    monkeypatch.setattr(server_runtime, "_start_media_worker", lambda _root, **_kw: None)
    monkeypatch.setattr(
        server_runtime, "_warm_request_path", lambda _root: calls.append("request-path")
    )
    monkeypatch.setattr(
        server_runtime,
        "_warm_embedding_matrix",
        lambda _root: (calls.append("matrix"), warm_states.append(readiness.matrix_warm_state()), matrix_warmed.set())[0],
    )
    activation = server_runtime.LocalRuntimeActivation(vault, fallback_seconds=60.0)

    async def exercise() -> None:
        async with activation.lifespan()(SimpleNamespace()):
            activation.start()
            assert matrix_warmed.wait(timeout=5.0)

    asyncio.run(exercise())
    assert calls.index("request-path") < calls.index("drain") < calls.index("matrix")
    assert calls.count("request-path") == 1
    # Readiness already said "running" when the warm began, so a reader never mistakes the gap for an old worker.
    assert warm_states == ["running"]


def test_the_internal_activation_writes_no_activation_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    turns: list[str] = []

    def body(_root, turn, *_args, **kwargs):
        turns.append(turn)
        assert kwargs.get("session") is None and kwargs.get("client") is None
        return {"abstained": True}

    logged: list[object] = []
    monkeypatch.setattr(commands, "_op_activate_context_body", body)
    monkeypatch.setattr(query_log, "log_activation_call", lambda *a, **k: logged.append(a))
    server_runtime._warm_request_path(tmp_path)
    assert len(turns) == 1 and turns[0].strip()
    assert logged == []


def test_a_failed_internal_activation_never_stops_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)

    def body(*_args, **_kwargs):
        raise RuntimeError("cold index")

    monkeypatch.setattr(commands, "_op_activate_context_body", body)
    server_runtime._warm_request_path(tmp_path)


def test_the_matrix_warm_is_skipped_without_embeddings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    from evermatter import embeddings

    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    touched: list[object] = []
    monkeypatch.setattr(embeddings, "get_embedding_index", lambda root: touched.append(root))
    server_runtime._warm_embedding_matrix(tmp_path)
    assert touched == []


@pytest.mark.parametrize("policy,expected", [("legacy", 1), ("service-v1", 0)])
def test_the_matrix_warm_runs_only_for_a_resident_corpus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, expected: int
) -> None:
    from evermatter import embeddings

    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", policy)
    loads: list[str] = []

    class Index:
        def start_corpus_matrix_load(self):
            loads.append(policy)
            return SimpleNamespace(join=lambda: None)

        def matrix_load_held(self):
            return False

        def passage_terms_held(self):
            return True  # left by an older backfill, which this warm did not start

        def matrix_load_failed(self):
            return False

    monkeypatch.setattr(embeddings, "get_embedding_index", lambda _root: Index())
    server_runtime._warm_embedding_matrix(tmp_path)
    assert len(loads) == expected


@pytest.mark.parametrize(
    ("load", "expected"),
    [("loads", "finished"), ("records-failure", "failed"), ("raises", "failed")],
)
def test_the_matrix_warm_publishes_how_it_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: str, expected: str
) -> None:
    """An unattended install waits for this state: joining the load thread ends the wait
    whether the load worked or not, so the index's own failure record decides."""
    from evermatter import embeddings

    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "legacy")

    class Index:
        def start_corpus_matrix_load(self):
            if load == "raises":
                raise RuntimeError("matrix unreadable")
            return SimpleNamespace(join=lambda: None)

        def matrix_load_held(self):
            return False

        def passage_terms_held(self):
            return True  # left by an older backfill, which this warm did not start

        def matrix_load_failed(self):
            return load == "records-failure"

    monkeypatch.setattr(embeddings, "get_embedding_index", lambda _root: Index())
    readiness.set_matrix_warm("running")

    server_runtime._warm_embedding_matrix(tmp_path)

    assert readiness.matrix_warm_state() == expected


def test_a_passage_warm_that_a_stop_holds_publishes_deferred(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unattended install waits while the warm is pending. Fails when a warm that a stop held reports finished,
    so the install goes on with a cold passage matrix."""
    from evermatter import embeddings, managed_stop, passage_evidence, semantic_contract

    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.setattr(semantic_contract, "borrow_published_corpus", lambda _root: object())
    monkeypatch.setattr(passage_evidence, "declared_sources", lambda _root, _publication: ("source",))
    monkeypatch.setattr(managed_stop, "claim_work", lambda: None)

    class Index:
        def prepare_passage_terms(self):
            return None

        def prepare_passage_matrix(self):
            return None

        def matrix_load_held(self):
            return False

        def passage_terms_held(self):
            return False

        def matrix_load_failed(self):
            return False

    monkeypatch.setattr(embeddings, "get_embedding_index", lambda _root: Index())
    readiness.set_matrix_warm("running")

    server_runtime._warm_embedding_matrix(tmp_path)

    assert readiness.matrix_warm_state() == "deferred"


@pytest.mark.parametrize("cause", ["warmup-disabled", "embeddings-disabled", "no-published-passages"])
def test_a_matrix_warm_that_has_nothing_to_load_publishes_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    from evermatter import embeddings, passage_evidence, semantic_contract

    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    if cause == "warmup-disabled":
        monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    if cause == "embeddings-disabled":
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setattr(semantic_contract, "borrow_published_corpus", lambda _root: object())
    monkeypatch.setattr(passage_evidence, "declared_sources", lambda _root, _publication: ())
    monkeypatch.setattr(embeddings, "get_embedding_index", lambda _root: pytest.fail("nothing to load"))
    readiness.set_matrix_warm("running")

    server_runtime._warm_embedding_matrix(tmp_path)

    assert readiness.matrix_warm_state() == "skipped"


def test_the_matrix_warm_creates_no_sidecar_on_a_vault_without_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty sidecar would switch reconcile to unit vectors before any exist."""
    from evermatter import embeddings

    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    sidecar = embeddings.get_embedding_index(vault).path
    assert not sidecar.exists()

    server_runtime._warm_embedding_matrix(vault)

    assert not sidecar.exists()


def test_explicitly_disabled_warmup_does_not_build_request_or_matrix_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import cloud_cell, embeddings

    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(cloud_cell, "resource_policy", lambda: "legacy")
    touched: list[str] = []
    monkeypatch.setattr(
        commands, "_op_activate_context_body", lambda *_args, **_kwargs: touched.append("request")
    )
    monkeypatch.setattr(
        embeddings, "get_embedding_index", lambda _root: touched.append("matrix")
    )

    server_runtime._warm_request_path(tmp_path)
    server_runtime._warm_embedding_matrix(tmp_path)

    assert touched == []
