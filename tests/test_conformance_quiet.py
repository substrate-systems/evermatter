"""When the conformance runs look at the files of a step: only once the due-state threads have nothing left to do.

A run that looks earlier compares two services in the middle of their work, and names a file that no save wrote.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from read_conformance import coordinator
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401
from write_conformance import child

from evermatter import due_state, due_state_queue


@pytest.mark.parametrize("held", ["an item is worked out", "a payload is written"])
def test_a_step_is_not_looked_at_while_a_due_state_thread_works(served, monkeypatch, held):  # noqa: F811
    due_state.reconcile(served)  # without a projection the thread applies nothing
    due_state_queue.start(served)
    projection = due_state_queue._held(served)
    begun, goes_on = threading.Event(), threading.Event()

    def pause() -> None:
        begun.set()
        assert goes_on.wait(60)

    def changes_the_payload() -> None:
        if held == "an item is worked out":
            pause()
        step = due_state_queue.draining(served)
        step.payload = dict(step.payload)

    def write(root, payload, writes=due_state.write_projection):
        pause()
        return writes(root, payload)

    monkeypatch.setattr(child, "_owed", lambda *_: {name: count for name, count in coordinator.due_state_work().items() if count})
    still = SimpleNamespace(signs=lambda _places: {})  # no file moves

    def looks(seconds: float) -> None:
        asyncio.run(child._quiet(still, served, served, None, seconds))

    try:
        looks(60)  # the start rebuilds a projection that has no covered points
        if held == "a payload is written":
            monkeypatch.setattr(due_state, "write_projection", write)
        assert due_state_queue.offer(served, changes_the_payload)
        assert begun.wait(30)
        # Five looks take half a second.
        with pytest.raises(child.NotQuiet, match="due-state"):
            looks(2)
        goes_on.set()
        looks(60)
        assert projection.done == projection.saved == projection.next_seq > 0
    finally:
        goes_on.set()
        due_state_queue.stop(served)
