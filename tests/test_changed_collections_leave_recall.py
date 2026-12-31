"""What a Records collection said before it was renamed, archived or given another row leaves the very next recall.

The pages' half of this contract is `test_deleted_pages_leave_recall`. A collection differs from a page twice: a state in
the map may quote one of its rows, whose edit leaves the manifest as it was, and a store has a collection's new manifest
before the file follows. So each case is asked in a vault of files, and in a store before and after its files follow.
"""

from __future__ import annotations

import time
import uuid
from contextlib import closing

import pytest
import test_deleted_pages_leave_recall as pages
from test_deleted_pages_leave_recall import KB, OWNER, Served, _freeze, _recall, _status, _view
from test_governance_egress import _external, _reset_caches
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_relation_endpoints import _served
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency
from test_vault_store_served import store_thread
from test_working_set_withheld_twins import _withhold

from evermatter import context_catalogue, context_views, stored_latest_rows, working_set_index
from evermatter.collection_store import capability, runtime, views
from evermatter.governance import egress, principal
from evermatter.vault_store import derivation, projector

pytestmark = pytest.mark.timeout(300)  # a store with its whole service starts slowly on a busy machine

DOMAIN = "business"
CRANE, DEPOT, ROPE = (f"{KB}/Records/{name}/_collection.md" for name in ("Crane Log", "Depot Stock", "Rope Ledger"))
CRANE_TITLE, HOIST_TITLE, DEPOT_TITLE, ROPE_TITLE = "Crane log", "Hoist register", "Depot stock", "Rope ledger"
LIFTS, HOISTS, STOCK, ROPES = (
    "Lifts by the harbour crane.", "Repairs of the harbour hoist.", "Observations of depot stock.", "Lengths of mooring rope.",
)
CRACKED, REPAIRED = "jib cracked", "jib repaired"


def _ident(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def _manifest(
    strategy: str, title: str, body: str, lifecycle: str = "active", name: str | None = None, fields: str = "",
) -> str:
    return (
        f"---\ntype: collection\nexomem_id: {_ident(name or title)}\ntitle: {title}\n"
        f"topics: [{DOMAIN}]\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: {lifecycle}\n"
        f"storage:\n  strategy: {strategy}\n  source: Items\n  format_version: 1\n"
        "item_schema:\n  natural_key: [observed_on]\n  fields:\n    observed_on: {type: date, required: true}\n"
        f"    status: {{type: string}}\n{fields}---\n\n{body}\n"
    )


class Collections(Served):
    """A vault with Records collections. A store has its whole service, as a background pass reads collections there."""

    live = False

    def run(self, name: str, **arguments):
        result = self.invoke(name, **arguments)
        if self.live:
            self.on_store(lambda writer: derivation.drain(self.root, writer))
        return result

    def on_store(self, work) -> None:
        """Run `work` with the store's writer, as soon as the service's own work leaves it the vault.

        The runner never waits for that itself: it refuses before anything of `work` ran, and its callers ask again.
        """
        run = projector.store_thread_runner(self.root)
        for left in reversed(range(600)):
            try:
                return run(work)
            except projector.BoundaryBusy:
                if not left:
                    raise
                time.sleep(0.05)

    def states_of_files(self):
        """Each state of the collections' files that a recall can meet after a change."""
        yield "the files are written" if not self.live else "the files wait"
        if self.live:
            self.write_files()
            yield "the files followed"

    def write_files(self) -> None:
        if self.live:
            self.on_store(views.drain_pending)

    def manifest(self, *said, **changed) -> str:
        return _manifest("sqlite" if self.live else "markdown-items", *said, **changed)

    def revise(self, path: str, text: str) -> None:
        guards = self.run("record_memory", action="inspect", collection=path)["lifecycle_guards"]
        self.run("record_memory", action="revise", collection=path, manifest_text=text, why="It changed.", **guards)

    def row(self, path: str, status: str) -> None:
        rows = self.run("record_memory", action="query", collection=path)["rows"]
        if not rows:
            self.run("record_memory", action="append", collection=path, why="Seen.", item={
                "observed_on": "2026-07-15", "status": status})
            return
        self.run("record_memory", action="update", collection=path, item_id=rows[0]["id"], why="Seen again.",
                 changes={"status": status})

    def remove(self, path: str) -> None:
        """Take a collection's one row away: a store retracts it, and in a vault of files its file is deleted by hand.

        No row moves the freshness key of a vault of files, so such a deletion alone waits for the next write to it.
        """
        if self.live:
            (row,) = self.run("record_memory", action="query", collection=path)["rows"]
            self.run("record_memory", action="retract", collection=path, item_id=row["id"], why="It never was.")
            return
        (item,) = (self.root / path).with_name("Items").glob("*.md")
        item.unlink()
        pages._watched(self.root)  # the service's file watcher reports it
        self.row(ROPE, "coiled")


@pytest.fixture(params=["files", "store"])
def kept(request, tmp_path, monkeypatch):
    if request.param == "files":
        root, _call = _served(tmp_path, monkeypatch)
        kept = Collections(root)
        _create(kept)
        with pages._managed(root, monkeypatch):
            pages._watched(root)
            yield kept
        return
    root = request.getfixturevalue("stored")
    kept = Collections(root)
    kept.live = True
    monkeypatch.setattr(runtime.StoreServer, "_views_tick", lambda _server: 3600.0)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    with store_thread(root):
        _create(kept)
        with pages._managed(root, monkeypatch):
            yield kept


def _create(kept: Collections) -> None:
    for path, title, body in ((CRANE, CRANE_TITLE, LIFTS), (DEPOT, DEPOT_TITLE, STOCK), (ROPE, ROPE_TITLE, ROPES)):
        kept.run("record_memory", action="create", manifest_path=path, manifest_text=kept.manifest(title, body), why="New.",
                 scaffold=True)
    kept.row(CRANE, CRACKED)
    kept.write_files()


def _listed(packet: dict) -> dict[str, dict[str, tuple]]:
    """What the map and the list of skills and collections say of each collection."""
    return {
        "map": {
            item["path"]: (item["title"], item.get("lifecycle_class"), item["description"])
            for item in packet["map"]["items"] if item["kind"] == "collection"
        },
        "list": {
            CRANE if item["ref"].endswith(_ident(CRANE_TITLE)) else item["ref"]: (item["name"], item["summary"])
            for item in packet["skills"]["items"] if item["kind"] == "collection"
        },
    }


def _state(packet: dict, path: str) -> str:
    (item,) = [item for item in packet["map"]["items"] if item.get("path") == path]
    return str(item.get("state"))


def _views_of(kept: Collections, caller) -> dict[str, tuple[str, str | None]]:
    """The domain map's collections. It answers a restricted caller only once its own fold has run."""
    view = _view(kept.root, context_views.topic_ref(DOMAIN), caller)
    assert CRANE_TITLE not in str(view)
    return _status(view["items"]) if caller is OWNER else {}


def _served_map(packet: dict, caller) -> bool:
    """Whether the reply holds a map. A restricted caller is never served an older one: it hears that the index warms."""
    if "map" in packet:
        return True
    assert caller is not OWNER and packet["abstention"]["reason"] == "index_warming", packet
    return False


@pytest.mark.parametrize("caller", [OWNER, _external()], ids=["owner", "restricted"])
def test_a_renamed_and_an_archived_collection_read_as_they_are_now(kept, monkeypatch, caller):
    """One reply never calls a collection by two names, and an archived one is on no map as a live one."""
    if caller is not OWNER:
        _withhold(kept.root, ROPE, ceiling=0)
        _reset_caches()
    kept.warm()
    before = _listed(_recall(kept.root, "", caller))
    assert before["map"][CRANE][0] == CRANE_TITLE and before["map"][DEPOT][2] == STOCK, "control: the map lists both"
    assert (ROPE in before["map"]) == (caller is OWNER)
    said = []
    with monkeypatch.context() as held:
        _freeze(held)
        kept.revise(CRANE, kept.manifest(HOIST_TITLE, HOISTS, name=CRANE_TITLE))
        kept.revise(DEPOT, kept.manifest(DEPOT_TITLE, STOCK, lifecycle="archived"))

        for files in kept.states_of_files():
            packet, status = _recall(kept.root, "", caller), _views_of(kept, caller)
            assert CRANE_TITLE not in str(packet), files
            assert caller is OWNER or ROPE_TITLE not in str(packet), files
            if _served_map(packet, caller):
                said.append((files, _listed(packet), status))
            held.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
            for turn in ("What is new in the crane log?", "What is new in the depot stock?"):
                assert CRANE_TITLE not in str(_recall(kept.root, turn, caller)["anchors"]), (files, turn)
            held.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")

    kept.warm()
    later = _listed(_recall(kept.root, "", caller)), _views_of(kept, caller)
    for files, listed, status in (*said, ("after the background pass", *later)):
        if files == "the files wait":
            # The release check serves a stored page only as the store renders it now, so nothing names these two yet.
            assert not {CRANE, DEPOT} & (listed["map"].keys() | listed["list"].keys() | status.keys()), files
            continue
        assert (listed["map"][CRANE][0], listed["map"][CRANE][2]) == listed["list"][CRANE] == (HOIST_TITLE, HOISTS), files
        assert DEPOT not in listed["map"] and (caller is not OWNER or status[DEPOT][1] == "retired"), files
        assert (listed, status) == later, files


def test_a_collection_that_a_reader_may_not_see_leaves_its_map_as_it_was(kept, monkeypatch):
    _withhold(kept.root, ROPE, ceiling=0)
    _reset_caches()  # this empties the registry of changes too, and without one no lag of a vault of files can be named
    if not kept.live:
        pages._watched(kept.root)
    kept.warm()
    before = _recall(kept.root, "", _external())
    assert "map" in before and ROPE_TITLE not in str(before), "control"
    _freeze(monkeypatch)

    kept.revise(ROPE, kept.manifest(ROPE_TITLE, HOISTS))

    for files in kept.states_of_files():
        after = _recall(kept.root, "", _external())
        assert after.get("map") == before["map"], (files, after.get("abstention"))


@pytest.mark.parametrize("kept", ["store"], indirect=True)
def test_a_collection_with_a_field_that_a_reader_may_not_read_leaves_its_map_as_it_was(kept, monkeypatch):
    """Catches a waiting manifest that is decided without its fields: the release of its file refuses such a reader."""
    berth = "    berth: {type: string, classification: location}\n"
    kept.revise(ROPE, kept.manifest(ROPE_TITLE, ROPES, fields=berth))
    kept.write_files()
    _withhold(kept.root, DEPOT, ceiling=0)
    _reset_caches()
    kept.warm()
    before = _recall(kept.root, "", _external())
    assert CRANE in _listed(before)["map"] and ROPE_TITLE not in str(before), "control"
    _freeze(monkeypatch)

    kept.revise(ROPE, kept.manifest(ROPE_TITLE, HOISTS, fields=berth))

    for files in kept.states_of_files():
        after = _recall(kept.root, "", _external())
        assert after.get("map") == before["map"], (files, after.get("abstention"))


def test_a_reader_is_told_at_once_of_a_collection_that_it_may_see(kept, monkeypatch):
    """Catches a manifest whose file waits that passes for a hidden one, because the release check gives nobody that file."""
    _withhold(kept.root, ROPE, ceiling=0)
    _reset_caches()
    if not kept.live:
        pages._watched(kept.root)
    kept.warm()
    before = _recall(kept.root, "", _external())
    assert "map" in before and CRANE in _listed(before)["map"], "control"
    _freeze(monkeypatch)

    kept.revise(CRANE, kept.manifest(HOIST_TITLE, HOISTS, name=CRANE_TITLE))

    for files in kept.states_of_files():
        after = _recall(kept.root, "", _external())
        assert "map" not in after and after["abstention"]["reason"] == "index_warming", files


@pytest.mark.parametrize("caller", [OWNER, _external()], ids=["owner", "restricted"])
@pytest.mark.parametrize("change", ["edited", "removed"])
def test_a_state_is_not_said_again_once_its_row_changed(kept, monkeypatch, caller, change):
    """The manifest stays as it was, so only the collection's rows tell that the state is old."""
    if caller is not OWNER:
        _withhold(kept.root, ROPE, ceiling=0)
        _reset_caches()
    kept.warm()
    assert CRACKED in _state(_recall(kept.root, "", caller), CRANE), "control: the row is the state"
    with monkeypatch.context() as held:
        _freeze(held)
        if change == "edited":
            kept.row(CRANE, REPAIRED)
        else:
            kept.remove(CRANE)

        for files in kept.states_of_files():
            for _again in range(2):
                packet = _recall(kept.root, "", caller)
                assert CRACKED not in str(packet), files
                if _served_map(packet, caller) and change == "edited":
                    assert REPAIRED in _state(packet, CRANE), files

    kept.warm()
    state = _state(_recall(kept.root, "", caller), CRANE)
    assert CRACKED not in state and (REPAIRED in state) == (change == "edited")


@pytest.mark.parametrize("kept", ["store"], indirect=True)
def test_a_map_reads_the_rows_of_every_stored_collection_in_one_session(kept, monkeypatch):
    """Catches a read for each line of the map, and a "no state" that is kept after the store refused one read."""
    kept.row(DEPOT, REPAIRED)
    kept.write_files()
    kept.warm()
    opened, close = [], stored_latest_rows._Reader.close

    def refused(*_arguments):
        raise OSError("an invented refusal")

    with monkeypatch.context() as held:
        _reset_caches()
        held.setattr(stored_latest_rows._Reader, "session", refused)
        assert CRACKED not in str(_recall(kept.root, "", OWNER)["map"])
    monkeypatch.setattr(stored_latest_rows._Reader, "close",
                        lambda reader: (opened.append(reader._session is not None), close(reader))[1])
    packet = _recall(kept.root, "", OWNER)
    assert CRACKED in _state(packet, CRANE) and REPAIRED in _state(packet, DEPOT)
    assert opened.count(True) == 1


@pytest.mark.parametrize("kept", ["store"], indirect=True)
def test_a_store_tells_a_changed_collection_from_the_others_before_its_file_follows(kept, monkeypatch):
    """The index signs a stored collection by its manifest's hash, so a comparison of files would take each for changed.

    A recall reads a bounded number of changed pages again, and the unchanged collections would use it up.
    """
    kept.warm()
    _freeze(monkeypatch)

    def changed() -> tuple[dict[str, bool], set[str]]:
        with (
            principal.request_scope(OWNER),
            closing(context_catalogue.ContextCatalogue(kept.root)) as catalogue,
            closing(working_set_index.WorkingSetIndex(kept.root)) as index,
        ):
            index.follow_the_vault(collections=True)
            return context_catalogue.pages_behind(kept.root, catalogue.collection_signatures()), set(index._moved)

    assert changed() == ({}, set())
    kept.revise(CRANE, kept.manifest(HOIST_TITLE, HOISTS, name=CRANE_TITLE))
    for files in kept.states_of_files():
        assert changed() == ({CRANE: True}, {CRANE}), files


def test_the_reference_of_a_collection_is_shown_to_a_caller_who_may_see_it_and_to_no_other(kept):
    """A store has no page row for a collection that was created in it, so its reference looked like that of a gone page."""
    _withhold(kept.root, ROPE, ceiling=0)
    _reset_caches()
    crane, rope, gone = (f"evermatter://memory/{_ident(title)}" for title in (CRANE_TITLE, ROPE_TITLE, "No collection"))

    def shown(text: str, caller) -> str:
        with principal.request_scope(caller):
            return egress.redact_withheld_references(kept.root, text, by_view=True)

    assert shown(f"See {crane} first.", _external()) == f"See {crane} first."
    assert shown(f"See {rope} first.", _external()) == shown(f"See {gone} first.", _external()) == "See [unavailable] first."
    assert shown(f"See {rope} first.", OWNER) == f"See {rope} first."
