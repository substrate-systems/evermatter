"""What a search and a recall read beside the store, brought up in the worker of a service on a private copy.

This runs in the isolated worker only when search and recall have time. Each step reports its result, duration and
memory. The first search would otherwise load vectors inside its request.

Python has three clocks within a recall that the engine has not: six seconds for one over REST, one second for the
standing rules and 0.4 for the list of collections. What does not fit is left out of Python's reply alone. ``unhurried``
gives all three time enough, so the comparison does not show what the live worker leaves out there.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

#: Where the worker says how far it is, where the replay names a file that is still behind, and where it calls for all of
#: this in a service that began without the model. In the command's own namespace.
BROUGHT, WANTED, CALLED = Path("/srv/brought-up.json"), Path("/srv/wanted"), Path("/srv/called")
#: How long one of these steps may take, and how long the same file is not brought up again.
STEP_SECONDS, AGAIN_SECONDS = float(os.environ.get("REPLAY_STEP_SECONDS", "4800")), 600.0
#: The model lies in this machine's cache, which is read-only here and never fetches. It is the one the copy's vectors are of.
MODELS = {
    "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "EVERMATTER_MODEL_ARTIFACT_URL": "off", "EVERMATTER_DEVICE": "cpu",
    "EVERMATTER_RECALL_REEMBED": "off", "EVERMATTER_SEMANTIC_SEGMENTS": "1",
}
OFF = ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_CLIP")


def tell(file: Path, text: str) -> None:
    new = file.with_suffix(".new")
    new.write_text(text)
    new.replace(file)


def want(reason: str) -> None:
    """Ask the worker to bring up what this reason of the engine names. Called by the replay."""
    tell(WANTED, reason)


def when_called(root: Path) -> None:
    """In a worker that began without the model: wait for the replay's call, then work with it. Every reader of these
    settings looks at the moment it reads, and a worker without the model counts its embeddings as ready."""
    while not CALLED.exists():
        time.sleep(2)
    os.environ.update(MODELS)
    for name in OFF:
        os.environ.pop(name, None)
    unhurried(180.0)
    bring_up(root)


def bring_up(root: Path) -> None:
    """The model first, because the index encodes its changed entries only with a model that is loaded. Then the index of
    what exists with its catalogue, the corpus, the names and the vectors. A step that fails is said, and the next one
    begins. Afterwards bring up again what the replay names."""
    from evermatter import due_state
    from evermatter.governance.principal import library_scope

    # Each row that a thread reads lets the interpreter go, and beside a busy thread it then waits this long for it.
    sys.setswitchinterval(0.0002)
    steps: dict[str, str] = {}

    def step(name: str, work) -> None:
        began, steps[name] = time.monotonic(), "under way"
        tell(BROUGHT, json.dumps({"over": False, "steps": steps}))
        with contextlib.suppress(OSError):
            Path("/proc/self/clear_refs").write_text("5")  # the highest use of memory counts from here
        try:
            with library_scope():
                said = work(root)
        except Exception as error:  # noqa: BLE001 - said, and the requests show what it means
            said = f"FAILED: {type(error).__name__} {getattr(error, 'code', '')}".strip()
        steps[name] = f"{said} after {time.monotonic() - began:.0f} s, at most {_held()} MB"

    for name, work in (("model", _model), ("index", _index), ("corpus", _corpus), ("names", _names), ("vectors", _vectors)):
        step(name, work)
    tell(BROUGHT, json.dumps({"over": True, "steps": steps}))
    done: dict[str, float] = {}
    while True:
        with contextlib.suppress(OSError):
            reason = WANTED.read_text()
            WANTED.unlink()
            name, work = ("due rows", lambda root: due_state.reconcile(root) and "read again") if reason == "due_state_behind" else ("index", _whole_index)
            if time.monotonic() - done.get(name, -AGAIN_SECONDS) >= AGAIN_SECONDS:
                step(name, work)
                done[name] = time.monotonic()
                tell(BROUGHT, json.dumps({"over": True, "steps": steps}))
        time.sleep(2)


def _held() -> int:
    """The most memory that this process held since the last reset, in MB."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        return int(Path("/proc/self/status").read_text().split("VmHWM:", 1)[1].split()[0]) // 1024
    return 0


def _model(_root: Path) -> str:
    from evermatter import embeddings

    if os.environ.get(OFF[0]):
        return "left out"
    embeddings.embed_texts(["lamp"], is_query=True)
    return "there" if embeddings.activation_fingerprint() else "there, but not for the index"


def _index_lag(root: Path) -> str:
    """What of the index of what exists, or of the catalogue that mirrors it, is behind, or nothing."""
    from evermatter import context_catalogue, working_set_index

    with contextlib.closing(working_set_index.WorkingSetIndex(root)) as index, contextlib.closing(context_catalogue.ContextCatalogue(root)) as catalogue:
        if index.store_unread():
            return "the index"
        return "" if catalogue.mirrored_activation_token() == json.dumps(list(index.token())) else "the catalogue"


def _index(root: Path) -> str:
    """The service's own way after a save: its background slot builds the index, and then folds the catalogue to it. When
    that has not come to an end after a third of the time, both are built here from every page."""
    from evermatter import working_set_runtime

    began = asked = time.monotonic()
    if not (lag := _index_lag(root)):
        return "current as it was"
    working_set_runtime.schedule_after_write(root)
    while (lag := _index_lag(root)) and time.monotonic() - began < STEP_SECONDS / 3:
        if time.monotonic() - asked > AGAIN_SECONDS:
            working_set_runtime.schedule_after_write(root)
            asked = time.monotonic()
        time.sleep(5)
    return _whole_index(root) if lag else "current"


def _whole_index(root: Path) -> str:
    from evermatter import context_catalogue, find, working_set_index, working_set_runtime

    stamp = working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))
    working_set_index.WorkingSetIndex(root).rebuild(freshness_stamp=stamp)
    context_catalogue._fold_all(root, stamp, "not_built")
    lag = _index_lag(root)
    return f"built whole, but {lag} is behind" if lag else "built whole"


def _corpus(root: Path) -> str:
    """The service's own warm-up publishes it. While that lasts, a search ranks without vectors."""
    from evermatter import readiness, semantic_contract

    end = time.monotonic() + STEP_SECONDS
    while semantic_contract.borrow_link_snapshot(root)[0] is None or readiness.should_defer("embeddings"):
        if time.monotonic() > end:
            return "NOT there"
        time.sleep(1)
    return "there"


def _names(root: Path) -> str:
    """The index of names that links are resolved with, and the one that tells whether a method is still in force. A
    recall only borrows them."""
    from evermatter import find
    from evermatter.vault_store import read as store_read

    end = time.monotonic() + STEP_SECONDS / 4
    while find.borrow_query_resolver(root, schedule_rebuild=False) is None:
        if time.monotonic() > end:
            return "NOT there"
        find.await_query_resolver_build(root, 60)
        time.sleep(1)
    if find.recall_resolver_snapshot_at_checkpoint(root, store_read.recall_checkpoint(root, "vault")) is None:
        find.recall_resolver_snapshot(root)
    return "there"


def _vectors(root: Path) -> str:
    from evermatter import embeddings

    if os.environ.get(OFF[0]):
        return "left out"
    embeddings.get_embedding_index(root).all_vectors()
    return "there" if embeddings.resident_page_scorer(root) else "NOT there"


def unhurried(seconds: float) -> None:
    """Give the three clocks of a recall time enough."""
    from evermatter import records_digest, request_budget

    for name, value in (("ACTIVATION_DOOR_BUDGET_SECONDS", seconds), ("STANDING_RULES_MAX_SECONDS", 30.0)):
        assert hasattr(request_budget, name), f"request_budget.{name} has another name now"
        setattr(request_budget, name, value)
    settings_for = records_digest.settings_for

    def settings(vault_root):
        found = settings_for(vault_root)
        return None if found is None else dataclasses.replace(found, deadline_s=30.0)

    records_digest.settings_for = settings


def names() -> tuple[tuple[object, tuple[str, ...]], ...]:
    """Every name of the release that this file needs, for the check before the start."""
    from evermatter import (
        context_catalogue,
        due_state,
        embedding_index,
        embeddings,
        find,
        readiness,
        records_digest,
        request_budget,
        semantic_contract,
        working_set_index,
        working_set_runtime,
    )
    from evermatter.governance import principal
    from evermatter.vault_store import read

    return (
        (working_set_runtime, ("schedule_after_write", "_key_text")), (due_state, ("reconcile",)), (principal, ("library_scope",)),
        (working_set_index.WorkingSetIndex, ("store_unread", "token", "rebuild", "close")), (context_catalogue, ("_fold_all",)),
        (context_catalogue.ContextCatalogue, ("mirrored_activation_token", "close")), (semantic_contract, ("borrow_link_snapshot",)),
        (find, ("FreshnessSnapshot", "borrow_query_resolver", "await_query_resolver_build", "recall_resolver_snapshot",
                "recall_resolver_snapshot_at_checkpoint")), (read, ("recall_checkpoint",)), (readiness, ("should_defer",)),
        (embeddings, ("embed_texts", "get_embedding_index", "resident_page_scorer", "activation_fingerprint")),
        (embedding_index.EmbeddingIndex, ("all_vectors",)), (records_digest, ("settings_for",)),
        (request_budget, ("ACTIVATION_DOOR_BUDGET_SECONDS", "STANDING_RULES_MAX_SECONDS")),
    )
