"""Private context seam for committing one curation witness with a leaf batch."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class PendingWitness:
    vault_root: Path
    path: Path
    content: str
    finalize: Callable[[list[Any], str, Mapping[str, str]], str | None] | None = None
    ready: bool = False
    consumed: bool = False
    native_core: tuple[str, ...] | None = None
    before_publication: Callable[[], None] | None = None


_ACTIVE: ContextVar[PendingWitness | None] = ContextVar(
    "exomem_curation_atomic_witness", default=None
)


@contextmanager
def atomic_witness(
    vault_root: Path,
    path: Path,
    content: str,
    *,
    finalize: Callable[[list[Any], str, Mapping[str, str]], str | None] | None = None,
    before_publication: Callable[[], None] | None = None,
) -> Iterator[PendingWitness]:
    state = PendingWitness(
        vault_root=Path(vault_root).resolve(),
        path=Path(path),
        content=content,
        finalize=finalize,
        before_publication=before_publication,
    )
    token: Token[PendingWitness | None] = _ACTIVE.set(state)
    try:
        yield state
    finally:
        _ACTIVE.reset(token)


def pending_for(vault_root: Path | None) -> PendingWitness | None:
    state = _ACTIVE.get()
    if state is None or state.consumed or vault_root is None:
        return None
    try:
        if Path(vault_root).resolve() != state.vault_root:
            return None
    except OSError:
        return None
    return state


def bind_native_core(vault_root: Path, writes: list[Any]) -> None:
    """Let the native owner identify its complete core before witness finalization."""
    state = pending_for(vault_root)
    if state is not None:
        state.native_core = tuple(write.path.relative_to(vault_root).as_posix() for write in writes)


def augment_batch(
    writes: list[Any],
    *,
    vault_root: Path | None,
    planned_write: Callable[..., Any],
    landed: Mapping[str, str] | None = None,
) -> tuple[list[Any], PendingWitness | None]:
    """Add the pending witness to a leaf's batch, once its finalizer says the effect stands.

    ``landed`` maps a path to the hash of the bytes that the same commit lands there without a
    planned write (a store-mode page move). The finalizer reads it; the batch never commits it.
    """
    state = pending_for(vault_root)
    if state is None:
        return writes, None
    if any(Path(write.path) == state.path for write in writes):
        raise RuntimeError("curation witness target collides with a leaf write")
    content = (
        state.finalize(writes, state.content, landed or {})
        if state.finalize is not None
        else state.content
    )
    if content is None and not state.ready:
        return writes, None
    content = state.content if content is None else content
    state.content = content
    return [*writes, planned_write(path=state.path, content=content, create_only=True)], state


def publication_hook(state: PendingWitness | None) -> Callable[[], None] | None:
    """The owner's write that the witnessed batch runs before its first install, or None.

    The owner's write is a batch of its own, so it runs with this seam suspended: inside the seam it
    would try to carry this witness too.
    """
    if state is None or state.before_publication is None:
        return None
    write = state.before_publication

    def run() -> None:
        with suspended():
            write()

    return run


@contextmanager
def suspended() -> Iterator[None]:
    """Keep an owner's auxiliary batch from consuming its caller's pending witness.

    A move's intent record is such a batch: inside the seam it would be offered the witness.
    """
    token = _ACTIVE.set(None)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def render_with_after(content: str, after: list[dict[str, Any]]) -> str:
    value = json.loads(content)
    value["after"] = after
    basis = {key: value[key] for key in value if key not in {"result_digest", "committed_at"}}
    value["result_digest"] = hashlib.sha256(
        json.dumps(
            basis,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def mark_consumed(state: PendingWitness | None) -> None:
    """The batch committed the witness, and so the step's write: a later wait of the step's call
    for the boundary is no longer capped by its deadline (`writer_lease.note_call_committed`)."""
    if state is not None:
        from . import writer_lease

        state.consumed = True
        writer_lease.note_call_committed()
