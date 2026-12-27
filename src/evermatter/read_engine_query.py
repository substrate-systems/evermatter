"""A cell's worker owns the text encoder. The read engine asks for one query before opening its snapshots."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any

BLOCK_ROWS_ENV = "EVERMATTER_READ_ENGINE_CELL_BLOCK_ROWS"
#: Leave the rest of the door's budget for reading the store, or for handing the command back.
WAIT_SECONDS = 0.25
_LOCAL_SLOT = threading.Lock()


def block_rows() -> int | None:
    """The operator can lower the worker's bound for the engine. Without a grant the worker serves the read."""
    from . import cloud_cell, embedding_index

    if cloud_cell.resource_policy() != "service-v1":
        return None
    try:
        rows = int(os.environ.get(BLOCK_ROWS_ENV, ""))
    except ValueError:
        return None
    return rows if 0 < rows <= embedding_index.EmbeddingIndex.DISK_BLOCK_ROWS else None


def encode(root: Path, request: dict[str, Any]) -> list[float] | None:
    """On the worker's control thread. A cold encoder, a busy slot or an unfinished build leaves the read to Python."""
    from . import embeddings, index_paths, readiness, recall_migration, recall_space, runtime_resources

    # Both ends of the Unix socket use the same monotonic clock.
    until = request["until"]
    if time.monotonic() >= until or block_rows() is None or readiness.should_defer("embeddings"):
        return None
    recall = request["recall"]
    fingerprint = request["fingerprint"]

    def current() -> bool:
        # The door cannot see the worker's migration job. Check its state on both sides of the encode.
        return bool(
            fingerprint and recall_space.resident_fingerprint(embeddings.MODEL_NAME) == fingerprint
            and recall_migration.building_sidecar(root) is None
            and not recall_migration.coverage_unchecked(root)
            and index_paths.sidecar_path(root).name == request["file"]
            and time.monotonic() < until
        )

    if not current() or (recall and not embeddings.activation_encoder_is_shared()):
        return None
    try:
        with runtime_resources.model_execution(wait=False):
            vector = (embeddings.embed_activation_query_if_loaded(request["text"]) if recall
                      else embeddings.embed_query_if_loaded(request["text"]))
    except runtime_resources.ModelBusyError:
        return None
    if vector is None or time.monotonic() >= until or not current():
        return None
    return vector.tolist()


def _worker_vector(root: Path, request: dict[str, Any], until: float) -> list[float] | None:
    """Answer in the serving worker when the engine has no separate Python door."""
    if time.monotonic() >= until or not _LOCAL_SLOT.acquire(blocking=False):
        return None
    result: Future[list[float] | None] = Future()

    def run() -> None:
        try:
            vector = encode(root, {**request, "until": until})
        except Exception:  # noqa: BLE001 - a model error may contain the query
            vector = None
        finally:
            # A late inference still holds the slot until it leaves the model.
            _LOCAL_SLOT.release()
        result.set_result(vector)

    try:
        threading.Thread(target=run, name="read-engine-encode", daemon=True).start()
    except RuntimeError:
        _LOCAL_SLOT.release()
        return None
    try:
        vector = result.result(timeout=max(0.0, until - time.monotonic()))
    except TimeoutError:
        return None
    return vector if time.monotonic() < until else None


def answers(
    vectors: dict[str, Any], args: dict[str, Any], until: float, other: Callable[[str, Any], Any] | None,
    *, worker_root: Path | None = None,
) -> Callable[[str, Any], Any]:
    """Answer only for this request's own text. A recall can also ask the door about due items."""
    from .read_door_process import DOOR

    recall = "turn" in args
    sidecar = vectors["sidecar"]
    request = {
        "text": args.get("turn" if recall else "query"), "recall": recall,
        "fingerprint": sidecar["fingerprint"][1], "file": sidecar["file"],
    }
    # The engine may retry once after its word index warms. Never queue another encode for that retry.
    sent = False
    vector: list[float] | None = None

    def answer(question: str, about: Any) -> Any:
        nonlocal sent, vector
        if question != "query_vector":
            return other(question, about) if other else None
        if not sent:
            sent = True
            expires = min(until, time.monotonic() + WAIT_SECONDS)
            if DOOR.link is not None:
                vector = DOOR.link.query_vector(request, expires)
            elif worker_root is not None:
                vector = _worker_vector(worker_root, request, expires)
        return vector

    return answer
