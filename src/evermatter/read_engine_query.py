"""A cell's worker owns the text encoder. The read engine asks for one query before opening its snapshots."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

BLOCK_ROWS_ENV = "EVERMATTER_READ_ENGINE_CELL_BLOCK_ROWS"
#: Leave the rest of the door's budget for reading the store, or for handing the command back.
WAIT_SECONDS = 0.25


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
        vector = (embeddings.embed_activation_query_if_loaded(request["text"]) if recall
                  else embeddings.embed_query_if_loaded(request["text"]))
    except runtime_resources.ModelBusyError:
        return None
    if vector is None or time.monotonic() >= until or not current():
        return None
    return vector.tolist()


def answers(
    vectors: dict[str, Any], args: dict[str, Any], until: float, other: Callable[[str, Any], Any] | None,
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
        if not sent and DOOR.link is not None:
            sent = True
            vector = DOOR.link.query_vector(request, min(until, time.monotonic() + WAIT_SECONDS))
        return vector

    return answer
