"""Store mode for a fixture vault: the shipped lease coordinator on a loopback port, and the capability that makes init enrol a store.

A store-mode vault keeps its pages and rows in `collections.sqlite`, which is what the engine reads. Its
writer holds a lease from a coordinator, so a fixture child starts the shipped coordinator app on a
loopback port, as the product's own store-mode tests do, and ends it with the child. Loads the product.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

BEARER = "lease"
OPERATOR_ENV = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
OPERATOR = "operator-credential-scoreboard"
START_BOUND_SECONDS = 10.0


@contextmanager
def store_mode(work: Path) -> Iterator[str]:
    """Serve a coordinator, point the vault's writer lease at it, and release the default store-mode capability."""
    import uvicorn

    from evermatter import writer_lease
    from evermatter.collection_store import capability
    from evermatter.lease_coordinator import create_app

    # The default-store capability ships dark, so a fresh init stays file mode unless this process releases it.
    capability.RELEASED = capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1}
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    listener.bind(("127.0.0.1", 0))
    app = create_app(database=work / "coordinator.sqlite", bearer_token=BEARER, operator_token=OPERATOR)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", lifespan="off", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + START_BOUND_SECONDS
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the lease coordinator did not start")
        time.sleep(0.01)
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    os.environ.update({
        "EVERMATTER_WRITER_LEASE_URL": url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "conformance", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": BEARER, "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
        "EVERMATTER_WRITER_LEASE_TTL": "10", OPERATOR_ENV: OPERATOR,
    })
    try:
        yield url
    finally:
        # The writer's lease manager stops before the coordinator it renews against.
        manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
        if manager is not None:
            manager.close()
        server.should_exit = True
        thread.join(START_BOUND_SECONDS)
        listener.close()
