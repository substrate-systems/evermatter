"""Relationship-filter series on the disposable reference corpus and a served store."""

from __future__ import annotations

import atexit
import json
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path

# A full reference store can take longer to publish than an interactive mutation allows.
PUBLISH_SECONDS = 120
JOIN_SECONDS = 10


def endpoint_pairs(paths: list[str]) -> Iterator[tuple[int, int]]:
    """One edge per sixteen pages. Both ends are compiled unit pages."""
    for index in range(0, len(paths) - 2, 16):
        yield index, index + 2


def prepare_store(root: Path, profile: dict, stack: ExitStack) -> Callable[[Path], None]:
    import activation_lexical_latency as fixture

    from evermatter import __main__ as cli
    from evermatter import epistemic_graph, graph_sync, records, vault, writer_lease
    from evermatter.collection_store import runtime
    from evermatter.governance import principal
    from evermatter.init import init_vault
    from evermatter.kbdir import Layout
    from evermatter.vault_store import relationships

    base = root.with_name(root.name + "-coordinator")
    base.mkdir(exist_ok=True, parents=True)
    url = fixture._start_coordinator(base, stack)
    stack.enter_context(fixture._settings(
        EVERMATTER_WRITER_LEASE_URL=url, EVERMATTER_WRITER_LEASE_TOPOLOGY="single-host",
        EVERMATTER_WRITER_LEASE_VAULT_ID="latency", EVERMATTER_WRITER_LEASE_REPLICA_ID="service",
        EVERMATTER_WRITER_LEASE_TOKEN="lease", EVERMATTER_WRITER_LEASE_PREFERRED="1",
        EVERMATTER_WRITER_LEASE_TTL="30",
    ))
    stack.callback(fixture._stop_writer)

    def stop_writer() -> None:
        manager = writer_lease._MANAGERS.get(writer_lease.LeaseConfig.from_env())
        fixture._stop_writer()
        if manager is not None:
            atexit.unregister(manager.close)

    with principal.library_scope():
        init_vault(root, vault_layout=Layout.NESTED)
        # The fixture declares its one collection, so the plan list that a new vault starts with goes.
        shutil.rmtree(root / "Knowledge Base" / "Planning", ignore_errors=True)
        records.create_collection(root, fixture.COLLECTION_PATH, fixture.COLLECTION_MANIFEST,
                                  why="Prepare the reference search.")
        stop_writer()
        with fixture._settings(**{fixture.OPERATOR_ENV: fixture.OPERATOR_SECRET}):
            if cli._collections_main(["migrate", "--vault", str(root), "--apply"]):
                raise ValueError("reference-collections-migration-failed")

    def serve(vault_root: Path) -> None:
        graph_sync.await_active_rebuild(root)
        epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
        stop_writer()
        with fixture._settings(**{fixture.OPERATOR_ENV: fixture.OPERATOR_SECRET}):
            if cli._store_mode_main(["migrate", "--vault", str(root), "--apply",
                                     "--why", "Prepare the reference search."]):
                raise ValueError("reference-store-migration-failed")
        stop_writer()
        manager = writer_lease.start_server_lifecycle()
        server = runtime._server(root)
        def finish_store() -> None:
            try:
                manager.close(deadline=time.monotonic() + PUBLISH_SECONDS)
            finally:
                server.thread.join(JOIN_SECONDS)
                writer_lease._MANAGERS.pop(manager.config, None)
                atexit.unregister(manager.close)

        stack.callback(finish_store)
        if not server.await_open():
            raise ValueError("reference-store-unavailable")
        if profile["dimension_origin"] != "stored":
            return

        paths = json.loads((root / "reference-corpus.json").read_text())
        identities, edges = [], []
        for source, target in endpoint_pairs(paths):
            identities.extend(relationships.UnitIdentity(f"point-{i}", paths[i], "binding")
                              for i in (source, target))
            edges.append(relationships.Relationship(
                f"edge-{source}", f"point-{source}", "derived_from", f"point-{target}"
            ))

        def commit() -> None:
            with manager.mutation_guard(root, operation="prepare_dimension_reference"):
                vault.batch_atomic_write(
                    (), vault_root=vault_root, _relationship_change=relationships.Change(
                        actor="owner", identities=tuple(identities), added=tuple(edges),
                        reason="Prepare the reference search.",
                    ),
                )

        server.call(commit)

    return serve
