"""The watcher asks again about an outside change whose import met a busy vault boundary.

The importer and the store are the real ones. Only the runner that sends the import to the store
refuses, as `projector.store_thread_runner` does while a save holds the boundary or waits for it.
The dispatch loop runs on the test's thread against a clock that moves only while the loop waits,
so each test counts what the loop asked for and no test waits.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import pytest
import test_managed_collections_migration as managed_suite
import test_vault_store_migration as migration_suite
import test_vault_store_projector as projector_suite
from test_vault_store_migration import ALPHA, BETA
from test_vault_store_projector import NOTES, rows

from evermatter import file_watcher
from evermatter.vault_store import importer, projector, read, write

coordinator_url = managed_suite.coordinator_url
vault = migration_suite.vault
stored = projector_suite.stored
writer = projector_suite.writer

PERSON = b"A person edited this page in an outside editor.\n"
#: More asks than any test here expects: a loop that never ends fails its test instead of hanging.
TOO_MANY = 50


class Clock:
    """The watcher's time, which moves only while its loop waits."""

    def __init__(self):
        self.now = 1_000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


@dataclass(frozen=True)
class Ask:
    at: float
    paths: list[str]
    moves: dict[str, str]
    stopping: bool


class Watched:
    """A watcher with the real importer, whose store work meets ``busy`` refusals first."""

    def __init__(self, root, writer, monkeypatch, *, busy=0):
        self.busy = busy
        self.asks: list[Ask] = []
        self.moved: dict[str, str] = {}
        self.on_ask = lambda number: None
        clock = self.clock = Clock()
        monkeypatch.setattr(file_watcher, "time", clock)
        running = importer.Importer(root, run=self._run)
        self._writer, self._import_paths = writer, running.import_paths
        running.import_paths = self._ask
        watcher = self.watcher = file_watcher.FileWatcher(root, importer=running)

        class Wake(threading.Event):
            def wait(self, timeout=None):
                if not self.is_set():
                    if timeout is None:
                        watcher._stop.set()  # the loop waits for an event, and none comes
                    else:
                        clock.sleep(timeout)
                return self.is_set()

        watcher._wake = Wake()

    def _run(self, work):
        if self.busy:
            self.busy -= 1
            raise projector.BoundaryBusy("a save has the vault boundary")
        work(self._writer)

    def _ask(self, paths, moves=None):
        self.asks.append(
            Ask(self.clock.now, sorted(paths), dict(moves or {}), self.watcher._stop.is_set())
        )
        assert len(self.asks) < TOO_MANY, "the watcher asks without an end"
        report = self._import_paths(paths, moves)
        self.moved.update(report.moved)
        self.on_ask(len(self.asks))
        return report

    def run_until_idle(self):
        """Run the dispatch loop until it waits for an event without a time limit."""
        self.watcher._run_dispatch()


@pytest.fixture
def watched(stored, writer, monkeypatch):
    def build(**options):
        return Watched(stored, writer, monkeypatch, **options)

    return build


def test_an_edit_that_met_a_busy_store_is_imported_without_another_event(stored, watched, caplog):
    """An edit that stays out of the store until the file changes again or the periodic sweep runs."""
    caplog.set_level(logging.INFO, logger=file_watcher.log.name)
    (stored / ALPHA).write_bytes(PERSON)
    watching = watched(busy=6)
    watching.watcher._pend_import(ALPHA)

    watching.run_until_idle()

    assert read.owned_bytes(stored, ALPHA) == PERSON
    assert [ask.paths for ask in watching.asks] == [[ALPHA]] * 7, "one ask for each busy answer, then none"
    assert not any(ask.stopping for ask in watching.asks), "the loop asked, not the stop"
    asked = [ask.at for ask in watching.asks]
    pauses = [later - earlier for earlier, later in zip(asked, asked[1:], strict=False)]
    assert pauses[0] < pauses[1] < pauses[2], "a path that stays busy waits longer"
    assert pauses[-1] == pauses[-2] == max(pauses), "up to a longest pause"
    lines = [record.getMessage() for record in caplog.records if "outside change(s)" in record.getMessage()]
    assert len(lines) == 2, "the log names the busy path once and its import once"


@pytest.mark.parametrize("reason", [importer.CHANGED_WHILE_READ, importer.RENAME_PENDING, write.NOT_OWNED, "EACCES"])
def test_a_path_left_alone_for_another_reason_is_asked_about_once(stored, watched, reason):
    """A file that the store cannot take, asked about again and again with no change to it."""
    watching = watched()
    watching._import_paths = lambda paths, moves: importer.ImportReport(unjudged=dict.fromkeys(paths, reason))
    watching.watcher._pend_import(ALPHA)

    watching.run_until_idle()

    assert len(watching.asks) == 1


def test_a_rename_that_met_a_busy_store_stays_one_rename(stored, watched):
    """An event for the new name alone that imports it as a new page and drops the old page's history.

    A copy with the same bytes appears beside the renamed file, so only the move event tells which
    of the two is the old page."""
    renamed, copy = f"{NOTES}/Beta renamed.md", f"{NOTES}/Beta copy.md"
    body = (stored / BETA).read_bytes()
    (stored / BETA).rename(stored / renamed)
    (stored / copy).write_bytes(body)
    watching = watched(busy=1)
    watching.watcher._note_move(stored / BETA, stored / renamed)
    for rel in (BETA, renamed):
        watching.watcher._pend_import(rel)
    watching.on_ask = lambda number: [watching.watcher._pend_import(rel) for rel in (renamed, copy) if number == 1]

    watching.run_until_idle()

    assert watching.moved == {renamed: BETA}
    moved = rows(stored, "SELECT path, from_path FROM store_audit WHERE operation = 'move' ORDER BY seq")
    assert moved == [(BETA, None), (renamed, BETA)], "one move, which the audit names at both paths"
    assert read.owned_bytes(stored, copy) == body
    assert not read.page_exists(stored, BETA)
    assert watching.asks[1] == Ask(
        watching.asks[1].at, sorted((BETA, renamed, copy)), {renamed: BETA}, stopping=False
    )


def test_a_change_that_only_the_sweep_found_is_asked_about_too(stored, watched):
    """A sweep that meets a busy store and leaves the edit to the next sweep."""
    (stored / ALPHA).write_bytes(PERSON)
    watching = watched(busy=1)

    assert watching.watcher._sweep_store()
    assert read.owned_bytes(stored, ALPHA) != PERSON
    watching.run_until_idle()

    assert read.owned_bytes(stored, ALPHA) == PERSON
    assert [(ask.paths, ask.stopping) for ask in watching.asks] == [([ALPHA], False)]


def test_a_stop_asks_about_a_waiting_path_once_more_and_ends(stored, watched):
    """A stop that forgets the path without an ask, or that waits for the store to be free."""
    (stored / ALPHA).write_bytes(PERSON)
    watching = watched(busy=TOO_MANY)
    watching.on_ask = lambda number: number == 3 and watching.watcher._stop.set()
    watching.watcher._pend_import(ALPHA)

    watching.run_until_idle()

    assert [ask.stopping for ask in watching.asks] == [False, False, False, True]
