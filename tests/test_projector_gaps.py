"""The projector uses the short moments that overlapping saves leave the vault boundary free.

Each test drives one pass of the real projector on the real store. Only the runner that sends a step
to the store is the test's own, so the test says when the boundary is free. Where no other thread takes
part, time moves only while the projector pauses, so a test counts asks and never waits.
"""

from __future__ import annotations

import threading
import time

import pytest
import test_managed_collections_migration as managed_suite
import test_vault_store_migration as migration_suite
import test_vault_store_projector as projector_suite
from test_vault_store_projector import NOTES, commit, put, rows

from evermatter import writer_lease
from evermatter.vault_store import projector, write

coordinator_url = managed_suite.coordinator_url
vault = migration_suite.vault
stored = projector_suite.stored
writer = projector_suite.writer

NEW = f"{NOTES}/Tide table.md"
BODY = b"# Tide table\n"


class Clock:
    """The projector's time, which moves only while it pauses."""

    def __init__(self):
        self.now = 1_000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


class Boundary:
    """A runner whose boundary is free at each ask for which ``free`` says so; it counts the asks."""

    def __init__(self, writer, free):
        self.writer, self.free = writer, free
        self.asks = self.jobs = 0

    def __call__(self, work):
        self.asks += 1
        if not self.free(self.asks):
            raise projector.BoundaryBusy("a save has the vault boundary")
        work(self.writer)
        self.jobs += 1


@pytest.fixture
def paced(stored, writer, monkeypatch):
    """Build a projector and its boundary, on a clock that the projector's own pauses move."""
    clock = Clock()
    monkeypatch.setattr(projector, "time", clock)

    class Stop(threading.Event):
        def wait(self, timeout=None):
            clock.now += timeout
            return self.is_set()

    def build(free):
        boundary = Boundary(writer, free)
        projecting = projector.Projector(stored, run=boundary)
        projecting._stop = Stop()
        return projecting, boundary

    return build


def queued(root):
    return [path for (path,) in rows(root, "SELECT path FROM store_projection_queue ORDER BY path")]


def test_one_pass_writes_every_file_in_the_gaps_between_saves(stored, writer, paced):
    """One busy answer that ends the pass, so that each file waits for a poll that meets a gap.

    The pauses of all the steps together outlast the bound of one step, which a bound for the pass
    as a whole would not survive."""
    pages = {f"{NOTES}/Tide {number}.md": f"# Tide {number}\n".encode() for number in range(8)}
    commit(writer, puts=tuple(write.PagePut(rel, body) for rel, body in pages.items()))
    between = 25
    projecting, boundary = paced(lambda ask: ask % between == 0)
    assert between * projector.BUSY_POLL_SECONDS < projector.BUSY_WAIT_SECONDS

    report = projecting.run_pass()

    assert (report.projected, report.busy) == (len(pages), False)
    assert {rel: (stored / rel).read_bytes() for rel in pages} == pages
    assert queued(stored) == []
    assert boundary.asks == boundary.jobs * between
    assert boundary.asks * projector.BUSY_POLL_SECONDS > projector.BUSY_WAIT_SECONDS


def test_a_boundary_that_stays_busy_ends_the_pass_with_the_file_still_queued(stored, writer, paced):
    """A pass that asks without an end while a long job keeps the boundary."""
    commit(writer, **put(NEW, BODY))
    projecting, boundary = paced(lambda ask: False)

    report = projecting.run_pass()

    assert report.busy and report.settled == 0 and report.deferred == {}
    assert queued(stored) == [NEW] and not (stored / NEW).exists()
    assert 1 < boundary.asks <= projector.BUSY_WAIT_SECONDS / projector.BUSY_POLL_SECONDS + 2


def test_a_projector_with_nothing_to_write_never_asks(paced):
    """A projector that asks for the boundary, and so wakes the store, with an empty queue."""
    projecting, boundary = paced(lambda ask: False)

    for _ in range(3):
        assert not projecting.run_pass().busy

    assert boundary.asks == 0


def test_a_stop_ends_the_asking(stored, writer, paced):
    """A stop that waits until the busy boundary's bound has passed."""
    commit(writer, **put(NEW, BODY))

    def stop_at_the_third_ask(ask):
        if ask == 3:
            projecting._stop.set()
        return False

    projecting, boundary = paced(stop_at_the_third_ask)

    assert projecting.run_pass().busy
    assert boundary.asks == 3 and queued(stored) == [NEW]


def test_a_save_that_waits_goes_before_the_file(stored, writer):
    """A projector that asks so often that it takes the boundary from a save that waited longer.

    One save holds the boundary and a second one waits for it. The file's turn comes after both."""
    order: list[str] = []
    first_has_it, asked_beside_first, asked_beside_second = (threading.Event() for _ in range(3))
    manager = writer_lease.active_manager()

    def first_save():
        with manager.mutation_guard(stored, operation="test_first_save"):
            first_has_it.set()
            assert asked_beside_first.wait(30), "the projector asked while the second save waited"
            order.append("first save")

    def second_save():
        with manager.mutation_guard(stored, operation="test_second_save"):
            assert asked_beside_second.wait(30), "the projector asked again"
            order.append("second save")

    def run(work):
        try:
            with projector._holding_boundary(stored, "test_projection"):
                work(writer)
                order.append("file")
        except projector.BoundaryBusy:
            (asked_beside_second if order else asked_beside_first).set()
            raise

    commit(writer, **put(NEW, BODY))
    saves = [threading.Thread(target=save, daemon=True) for save in (first_save, second_save)]
    saves[0].start()
    assert first_has_it.wait(30)
    saves[1].start()
    boundary = manager._mutation_coordinator_for(stored)
    for _ in range(600):
        if boundary.waiter_count():
            break
        time.sleep(0.05)
    assert boundary.waiter_count(), "the second save waits for the boundary"

    report = projector.Projector(stored, run=run).run_pass()
    for save in saves:
        save.join(30)

    assert (report.projected, report.busy) == (1, False)
    assert list(dict.fromkeys(order)) == ["first save", "second save", "file"]
    assert (stored / NEW).read_bytes() == BODY
