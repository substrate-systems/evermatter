"""A Records collection that an agent just made is in recall within seconds, while saves of rows still coalesce.

A recall lists the collections that the activation index holds. Two things kept a new one out of it. With files and a
collection store, no step of the create asked for an index build: the commit asks for none, and neither did the file
watcher that sees the declaration land. And where the build was asked for, it and the two that follow it each waited out
the gap that folds a burst of saves into one build. So each case is asked in a vault of files, in one with a collection
store beside the files, and in store mode. Invented collections and rows only.
"""

from __future__ import annotations

import time
from itertools import pairwise
from pathlib import Path

import pytest
import test_deleted_pages_leave_recall as pages
from test_changed_collections_leave_recall import Collections
from test_deleted_pages_leave_recall import OWNER, _recall
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_relation_endpoints import _served
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import (
    vault,  # noqa: F401 - the vault with a collection store beside its files
)
from test_vault_store_served import store_thread

from evermatter import file_watcher, freshness, working_set_runtime
from evermatter.collection_store import capability, runtime, views
from evermatter.vault import walk_vault_md
from evermatter.vault_store import derivation, importer

pytestmark = pytest.mark.timeout(300)  # a store with its whole service starts slowly on a busy machine

#: A gap that no test lives to see the end of: what is built inside it was let through.
GAP = 300.0
SOON = 0.5
FERRY, FERRY_TITLE = f"{pages.KB}/Records/Ferry Runs/_collection.md", "Ferry runs"
BARGE, BARGE_TITLE = f"{pages.KB}/Records/Barge Runs/_collection.md", "Barge runs"


class Vault(Collections):
    """A served vault of one of the three kinds, whose file watcher is driven by hand: it is told of what changed."""

    kind = "files"
    watcher: file_watcher.FileWatcher | None = None

    def run(self, name: str, **arguments):
        # In store mode `Collections.run` derives what the commit queued. Beside files there is nothing to derive.
        return super().run(name, **arguments) if self.kind == "store" else self.invoke(name, **arguments)

    def manifest(self, *said, **changed) -> str:
        self.live = self.kind != "files"  # a vault of files keeps its rows in Markdown
        try:
            return super().manifest(*said, **changed)
        finally:
            self.live = self.kind == "store"

    def files(self) -> dict[Path, tuple]:
        return {page: freshness.stat_signature(page) for page in walk_vault_md(self.root)}

    def save(self, name: str, **arguments) -> set[str]:
        """Run one command, let its files land and report them to the watcher, as the service does; the names changed."""
        before = self.files()
        self.run(name, **arguments)
        if self.kind != "files":
            self.on_store(views.drain_pending)
        after = self.files()
        changed = {page for page in after if after[page] != before.get(page)}
        if self.kind == "files and store":
            for page in changed:
                self.watcher._record(page, deleted=False)
            self.watcher._flush()
        if self.kind == "store":
            # The service's watcher hands the files that landed to the importer, and the store thread derives its pages.
            importer.Importer(self.root, run=self.on_store).import_paths(
                [page.relative_to(self.root).as_posix() for page in changed])
            self.on_store(lambda writer: derivation.drain(self.root, writer))
        return {page.name for page in changed}

    def create(self, path: str, title: str) -> set[str]:
        return self.save("record_memory", action="create", manifest_path=path, why="New.", scaffold=True,
                         manifest_text=self.manifest(title, f"The {title.lower()} of the harbour."))

    def append(self, path: str, day: int) -> set[str]:
        return self.save("record_memory", action="append", collection=path, why="Seen.", item={
            "observed_on": f"2026-07-{day:02d}", "status": "on time"})

    def warm(self, title: str | None = None) -> None:
        """Ask until a recall has a current map, and it lists `title`."""
        for _turn in range(12):
            packet = _recall(self.root, "", OWNER)
            working_set_runtime.join_builds(self.root)
            if packet.get("map") and not packet["map"]["stale"] and (title is None or title in _titles(packet)):
                return
        raise AssertionError(packet["generation"])

    def built(self, seconds: float = 60.0) -> None:
        """Wait for the builds under way; fail when one waits out the gap instead."""
        deadline = time.monotonic() + seconds
        while self.root.absolute() in working_set_runtime._BUILDS:
            assert time.monotonic() < deadline, f"still waiting: {set(working_set_runtime._PENDING[self.root.absolute()])}"
            time.sleep(0.05)


def _titles(packet: dict) -> set[str]:
    """The collections that the packet's map lists; none while the packet has no map yet."""
    return {item["title"] for item in (packet.get("map") or {}).get("items", ()) if item["kind"] == "collection"}


@pytest.fixture(params=["files", "files and store", "store"])
def kept(request, tmp_path, monkeypatch):
    """A managed process over each kind of vault, with one collection that its warm recall lists."""
    monkeypatch.setattr(working_set_runtime, "SOON_COALESCE_SECONDS", SOON)
    if request.param == "files":
        root, _call = _served(tmp_path, monkeypatch)
        yield from _warmed(Vault(root), request.param, monkeypatch)
        return
    root = request.getfixturevalue("stored" if request.param == "store" else "vault")
    monkeypatch.setattr(runtime.StoreServer, "_views_tick", lambda _server: 3600.0)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    with store_thread(root):
        yield from _warmed(Vault(root), request.param, monkeypatch)


def _warmed(kept: Vault, kind: str, monkeypatch):
    kept.kind, kept.live = kind, kind == "store"
    with pages._managed(kept.root, monkeypatch):
        if kind != "store":
            pages._watched(kept.root)
            kept.watcher = file_watcher.FileWatcher(kept.root)
        kept.warm()
        kept.create(BARGE, BARGE_TITLE)
        kept.append(BARGE, 1)
        working_set_runtime.schedule_after_write(kept.root)
        kept.warm(BARGE_TITLE)
        # Each of the three has just ended a build, so each has a gap to wait out.
        assert set(working_set_runtime._JOB_ENDS[kept.root.absolute()]) >= {
            "activation index", "context catalogue", "owner map"}
        monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, str(GAP))
        yield kept
        with working_set_runtime._CACHE_LOCK:  # what still waits out the gap would hold up the end of the test
            working_set_runtime._PENDING.pop(kept.root.absolute(), None)
            working_set_runtime._SLOT_WAKE.notify_all()


@pytest.fixture
def index_builds(kept, monkeypatch) -> list[float]:
    """When each activation index build of the vault started."""
    starts: list[float] = []
    build = working_set_runtime._warm_index

    def counted(*args):
        starts.append(time.monotonic())
        return build(*args)

    monkeypatch.setattr(working_set_runtime, "_warm_index", counted)
    return starts


def test_a_new_collection_is_in_the_next_recall_although_the_gap_has_not_passed(kept, index_builds):
    kept.create(FERRY, FERRY_TITLE)
    kept.built()

    packet = _recall(kept.root, "", OWNER)
    assert _titles(packet) >= {FERRY_TITLE, BARGE_TITLE}
    assert not packet["map"]["stale"], packet["generation"]
    assert len(index_builds) == 1


def test_a_recall_between_the_create_and_its_build_leaves_no_older_map_behind(kept, index_builds, monkeypatch):
    """The recall asked for its map before the index was built: that pass skipped, and it still used up the gap."""
    monkeypatch.setattr(working_set_runtime, "SOON_COALESCE_SECONDS", 4 * SOON)
    kept.create(FERRY, FERRY_TITLE)
    _recall(kept.root, "", OWNER)
    kept.built()

    packet = _recall(kept.root, "", OWNER)
    assert FERRY_TITLE in _titles(packet)
    assert not packet["map"]["stale"], packet["generation"]


def test_a_save_of_rows_asks_for_no_build_that_skips_the_gap(kept, index_builds, monkeypatch):
    asked: list[bool] = []
    schedule = working_set_runtime._schedule_build
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda root, **kwargs: (
        asked.append(kwargs.get("soon", False)), schedule(root, **kwargs))[1])

    for day in range(2, 5):
        written = kept.append(BARGE, day)
        assert kept.kind == "files" or "_collection.md" not in written, "a store keeps the rows out of the declaration"

    assert not any(asked)
    assert index_builds == []
    if kept.kind == "files and store":
        assert asked == [], "beside files a save of a row asked for no build before, and asks for none now"
    if kept.kind == "files":
        # Another device saved a row: its file, and the declaration written again, come in through the watcher.
        asked.clear()
        declaration = kept.root / BARGE
        declaration.write_text(declaration.read_text(encoding="utf-8") + "\nSeen from the quay.\n", encoding="utf-8")
        kept.watcher._record(declaration, deleted=False)
        kept.watcher._flush()
        assert asked == []


def test_many_new_collections_in_a_row_keep_the_short_gap_between_builds(kept, index_builds, monkeypatch):
    monkeypatch.setattr(working_set_runtime, "SOON_COALESCE_SECONDS", 4 * SOON)
    made = {f"Pier {number} tides": f"{pages.KB}/Records/Pier {number}/_collection.md" for number in range(1, 6)}
    for title, path in made.items():
        kept.create(path, title)
    kept.built()

    gaps = [later - earlier for earlier, later in pairwise(index_builds)]
    assert not gaps or min(gaps) >= 0.9 * 4 * SOON, gaps
    assert len(index_builds) <= len(made)
    assert _titles(_recall(kept.root, "", OWNER)) >= set(made)
