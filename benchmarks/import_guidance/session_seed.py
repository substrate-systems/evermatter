"""Runs inside one arm's environment (`PYTHONPATH=<arm checkout>/src`): lays the arm's own starter scaffold in an empty
vault, copies a case's seeded pages into it, and readies the vault's external state.

    python session_seed.py <seed dir> <vault> <product root> [--ready-graph]

The caller pins every state root and the vault path in the environment (`session_close.pinned_env`), so this process
reaches no real state. The scaffold comes from the arm's `init_vault`, so each arm's vault carries that arm's own
`_Schema` and registries; the pages are the same files for both arms.

A seed whose collections keep their rows in the collection store (`storage.strategy: sqlite`) needs that store, or every
Records and plan call on them is refused with `COLLECTION_STORE_REQUIRED`. The caller enrols it: it runs the vault's lease
coordinator, puts the lease settings in this process's environment and hands this process the operator credential
(`OPERATOR_ENV`). With that credential this process lays the seed without those manifests and creates each through the arm's
own owner command, `exomem collections create`, which also enrols the store on the first one. Without it the manifests are
laid as pages, for a reader that never writes a row (`method_check.py`).

A seeded vault has no relation graph, and the product marks nothing from relations while the graph is unknown.
A live vault has one because its writes build it. `--ready-graph` prepares that state before anything reads the seed.
The arm's own `exomem maintain --reconcile` builds derived state without rewriting seed pages.
This process then initializes its recall projection and resolver, adopts the published graph, and proves availability.
Last, it builds the arm's activation index and context catalogue, so the actor's first recall is served warm.
`record_worker.py` prepares the same process state after building its server, before waiting for the graph or reading it.
The process prints one JSON line: the graph state it saw and the seconds it took.
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

#: How long the arm's reconcile and the wait for its graph may take, each. A ceiling, not a wait: both return as soon
#: as they finish. Measured on 2026-11-27 on one development machine: a seed of about 1,750 pages took 140-170 s to
#: reconcile when idle and over 120 s under disk contention, so the ceiling leaves room for a seed of that size on a
#: loaded machine. Measure again on other hardware.
READY_SECONDS = 900.0
READY_INTERVAL = 2.0
#: The owner's operator credential, which the arm requires to enrol the collection store. It reaches this process alone,
#: never the actor's server (`membench.outcome.incidents.store`).
OPERATOR_ENV = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
#: How long one `collections create` may take; a measured create takes seconds, and the first also enrols the store.
CREATE_SECONDS = 300.0


def store_manifests(seed: Path) -> list[Path]:
    """The collection manifests of a seed whose rows live only in the collection store, in a stable order.

    The arm's own parser reads each manifest and the arm's own constant names the strategy, so no word of the
    manifest's text is matched here.
    """
    from evermatter.structured_collections import MANIFEST_FILENAME, SQLITE_STORAGE
    from evermatter.vault import parse_frontmatter

    found = []
    for manifest in sorted(seed.rglob(MANIFEST_FILENAME)):
        meta = parse_frontmatter(manifest.read_text(encoding="utf-8"))[0]
        storage = meta.get("storage")
        if meta.get("type") == "collection" and isinstance(storage, dict) and storage.get("strategy") == SQLITE_STORAGE:
            found.append(manifest)
    return found


def create_store_collection(vault: Path, seed: Path, manifest: Path) -> None:
    """The arm's own owner command for one store collection, as the owner of a store vault runs it offline."""
    from evermatter.kbdir import kb_dirname

    done = subprocess.run(  # noqa: S603 - fixed argv; the interpreter and arm are the runner's own
        [
            sys.executable, "-m", "evermatter", "collections", "create", "--vault", str(vault),
            "--manifest-path", f"{kb_dirname()}/{manifest.relative_to(seed).as_posix()}",
            "--manifest-file", str(manifest), "--why", "seed the vault's collection store",
        ],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=CREATE_SECONDS,
    )
    if done.returncode != 0:
        tail = (done.stderr.strip() or done.stdout.strip())[-400:]
        raise SystemExit(f"creating the store collection {manifest.relative_to(seed).as_posix()} failed: {tail}")


def main(seed: Path, vault: Path, product_root: Path, ready_graph: bool = False) -> dict | None:
    import evermatter

    if not Path(evermatter.__file__).resolve().is_relative_to(product_root / "src"):
        raise SystemExit(f"imported exomem from {evermatter.__file__}, not from {product_root}/src")
    from evermatter.init import init_vault
    from evermatter.kbdir import kb_dirname

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from membench.outcome.incidents.arm_side import lay_seed_dir

    # The case seeds are trees of a `nested` vault. An arm from before the `root` layout takes no layout and makes `nested`.
    layout = {"vault_layout": "nested"} if "vault_layout" in inspect.signature(init_vault).parameters else {}
    init_vault(vault, **layout)
    stored = store_manifests(seed) if os.environ.get(OPERATOR_ENV) else []
    lay_seed_dir(seed, vault / kb_dirname(), skip=stored)
    for manifest in stored:
        create_store_collection(vault, seed, manifest)
    if not ready_graph:
        return None
    started = time.monotonic()
    reconcile()
    prepare_recall(vault)
    state = wait_for_graph(vault)
    return {"graph": state, "catalogue": warm_catalogue(vault), "seconds": round(time.monotonic() - started, 1)}


def warm_catalogue(vault: Path) -> str:
    """Build the arm's activation index and context catalogue on disk, as a live vault's service already has them.

    The actor's own stdio server is a fresh process: without this, its first `recall_context` answers
    `index_warming` while its background pass builds the catalogue, and serves no context or skills catalogue.
    This process is unmanaged, so `ensure` builds both inline and the actor's server opens them warm.
    """
    from evermatter import context_catalogue

    state, _catalogue, _stale = context_catalogue.ensure(vault)
    return state


def reconcile() -> None:
    """The arm's own reconcile, in a process of its own, on the vault that the environment pins.

    It runs before any server of this process is built, and returns once the arm has finished its derived-state work.
    """
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "evermatter", "maintain", "--reconcile", "--json"],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=READY_SECONDS,
    )
    try:
        succeeded = json.loads(done.stdout).get("success") is True
    except ValueError:
        succeeded = False
    if done.returncode != 0 or not succeeded:
        tail = (done.stdout.strip() + " " + done.stderr.strip()).strip()[-400:]
        raise SystemExit(f"the arm's reconcile failed: {tail}")


def open_server(vault: Path) -> Callable[[str, dict], dict]:
    """The arm's own tool server, built in this process on the pinned vault; returns `call(tool, arguments)`."""
    import asyncio

    from evermatter import server as server_module
    from evermatter import state_migration
    from evermatter.governance import principal as principal_module

    state_migration.reset_state_resolution_cache_for_tests()
    state_migration.require_vault_state_ready(vault)
    server_module.load_dotenv = lambda *args, **kwargs: None
    # The server is built before the first write: a write before it fails on the graph rebuild's lifetime.
    mcp = server_module.build_server(require_auth=False)

    def call(tool: str, arguments: dict) -> dict:
        with principal_module.request_scope(principal_module.owner_principal(surface="mcp")):
            result = asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True))
        return json.loads(result.content[0].text)

    return call


def prepare_recall(vault: Path) -> None:
    """Prepare the reconciled fixture's live projection, resolver and graph in this process.

    This prepares required read state without optional model or CPU warm-up.
    Incomplete fixture state fails preparation instead of producing a product score.
    """
    from evermatter import find, freshness, warmup
    from evermatter.epistemic_graph import EpistemicGraphIndex

    projection = freshness.rebaseline(vault)
    if not all(projection.values()):
        failed = ", ".join(scope for scope, ready in projection.items() if not ready)
        raise SystemExit(f"ready_graph fixture preparation failed: no live recall projection for {failed}")
    # Rebaseline replaces event lineage; a cached resolver must rebuild for that exact checkpoint.
    find.evict_resolver_caches(vault)
    warmup.prime_recall_resolver(vault)
    adoption = EpistemicGraphIndex(vault).adopt_published_snapshot()
    if not adoption.adopted:
        raise SystemExit(f"ready_graph fixture preparation failed: published graph adoption reported {adoption.reason}")
    checkpoint = freshness.live_recall_checkpoint(vault, "vault")
    if (
        checkpoint is None
        or find.recall_resolver_snapshot_at_checkpoint(vault, checkpoint) is None
        or not freshness.recall_checkpoint_is_current(vault, "vault", checkpoint)
    ):
        raise SystemExit("ready_graph fixture preparation failed: no current recall checkpoint and resolver")


def wait_for_graph(
    vault: Path,
    seconds: float = READY_SECONDS,
    interval: float = READY_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    *,
    availability: Callable[[], str] | None = None,
) -> str:
    """Prove the arm's graph available, independently of packet shape; stop naming the state last seen."""
    from evermatter.context_catalogue import EDGES_AVAILABLE
    from evermatter.epistemic_graph import EpistemicGraphIndex

    if availability is None:
        availability = partial(EpistemicGraphIndex(vault).availability_state, prove=True)
    deadline = time.monotonic() + seconds
    while True:
        state = availability()
        if state == EDGES_AVAILABLE:
            return state
        if time.monotonic() >= deadline:
            raise SystemExit(f"the relation graph still reported {state!r} after {seconds:g}s: the vault is not ready")
        sleep(interval)


if __name__ == "__main__":
    ready = "--ready-graph" in sys.argv[1:]
    arguments = [item for item in sys.argv[1:] if item != "--ready-graph"]
    outcome = main(Path(arguments[0]), Path(arguments[1]), Path(arguments[2]).resolve(), ready)
    if outcome is not None:
        print(json.dumps(outcome))
