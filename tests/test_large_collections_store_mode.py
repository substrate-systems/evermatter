"""Collections above the file mode's bound of 2,000 item files.

The store takes a save in a collection of any such size, for the owner and for a restricted caller, and it still
refuses each caller that cannot see every row. A collection whose rows are files keeps the bound, also in a vault in
store mode, and its refusal says so.
"""

from __future__ import annotations

import json
import uuid
from contextlib import closing, nullcontext

import pytest
from test_collection_store_governance import _record_writer
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import SCOPE_ID
from test_managed_collections_migration import OPERATOR_SECRET
from test_records_bulk_upsert import EVIDENCE, _evidence
from test_vault_store_migration import OPERATOR, build_indexes, migrate_apply
from test_vault_store_served import (  # noqa: F401 - fixtures
    call,
    coordinator_url,
    store_thread,
    vault,
)

from evermatter import __main__ as cli
from evermatter import record_formats, record_governance
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, legacy_import
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.plan_memory import plan_memory
from evermatter.record_memory import record_memory
from evermatter.vault import PATH_GUARD_LIMIT, PathGuardError

pytestmark = pytest.mark.timeout(140)

BIG = "Knowledge Base/Records/Big/_collection.md"
BIG_ID = "7c1f0c52-3a5e-4d0b-9f7e-51a2b0c4d6e8"
PLAN = {"kind": "outcome", "status": "active", "lifecycle": "active", "priority": "none",
        "commitment": "committed", "horizon": "week", "health": "unknown"}


def fill(store, monkeypatch, profile, count, view="items"):
    """Store ``count`` invented rows, 500 in one commit. The bulk route serves Records only, so a plan borrows it."""
    path = manifest_path(profile)
    text = manifest_text(profile).replace("lifecycle: active\n", f"lifecycle: active\nview_mode: {view}\n", 1)
    store.create_collection(path, text, why="create", scaffold=False)
    _evidence(store.root)
    select = type(store)._collection
    with monkeypatch.context() as patch:
        patch.setattr(type(store), "_collection", lambda self, selector, **_kw: select(self, selector))
        for start in range(0, count, 500):
            store.bulk_upsert_records(
                CID, why="fill", source=EVIDENCE, expected_container_hash=store.current_guards(CID)[0],
                rows=[{"item": {"title": f"Row {number:05}", **(PLAN if profile == "planning" else {})}}
                      for number in range(start, min(count, start + 500))])
    assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (count,)


def guards(saved, key):
    return {key: saved[key], "expected_container_hash": saved["after_container_hash"],
            "expected_item_version": saved["after_item_hash"], "why": "change one row"}


def restricted(store, tmp_path, monkeypatch, profile, *, hidden=None):
    """A caller that the policy governs and that may write this collection, beside a scope that it cannot read."""
    who = _record_writer(store, tmp_path, monkeypatch)
    scopes = store.root / "Knowledge Base/_Governance/scopes"
    if profile == "planning":
        writable = scopes / "record-writes.yaml"
        writable.write_text(writable.read_text().replace("Records/**", "Planning/**"))
    (scopes / "protected.yaml").write_text(
        f'governance_version: 1\nid: {SCOPE_ID}\npaths: ["{hidden or f"{profile.title()}/Work/Items/hidden.md"}"]\n')
    return who


@pytest.mark.parametrize("caller", ["owner", "restricted"])
@pytest.mark.parametrize("profile", ["records", "planning"])
@pytest.mark.parametrize("count", [2_001, 5_000])
def test_a_stored_collection_of_any_size_takes_saves(store, tmp_path, monkeypatch, count, profile, caller):
    fill(store, monkeypatch, profile, count)
    # A save that walked the rows' folder would meet more files than the file mode lists.
    items = (store.root / manifest_path(profile)).parent / "Items"
    items.mkdir(parents=True, exist_ok=True)
    for number in range(2_001):
        (items / f"{number}.md").touch()
    who = (owner_principal(surface="mcp") if caller == "owner"
           else restricted(store, tmp_path, monkeypatch, profile))
    memory, key = (record_memory, "item_key") if profile == "records" else (plan_memory, "plan_id")
    with preview_store(store.root, store.handle), request_scope(who):
        added = memory(store.root, "append" if profile == "records" else "add", collection=CID,
                       item={"title": "New", **(PLAN if profile == "planning" else {})}, why="add one row")
        memory(store.root, "update", collection=CID, changes={"title": "Newer"}, **guards(added, key))
    assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (count + 1,)


@pytest.mark.parametrize("caller", ["owner", "restricted"])
@pytest.mark.parametrize("count", [2_001, 5_000])
def test_a_stored_collection_of_any_size_gives_up_a_row(store, tmp_path, monkeypatch, count, caller):
    # Only a collection without one file per row can remove a row, at any size.
    fill(store, monkeypatch, "records", count, view="summary")
    who = (owner_principal(surface="mcp") if caller == "owner"
           else restricted(store, tmp_path, monkeypatch, "records"))
    with preview_store(store.root, store.handle), request_scope(who):
        added = record_memory(store.root, "append", collection=CID, item={"title": "New"}, why="add one row")
        record_memory(store.root, "retract", collection=CID, **guards(added, "item_key"))
    assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (count,)


@pytest.mark.parametrize("profile", ["records", "planning"])
def test_a_hidden_row_in_a_large_stored_collection_still_refuses_the_caller(store, tmp_path, monkeypatch, profile):
    fill(store, monkeypatch, profile, 2_001)
    path, = store.connection.execute("SELECT view_path FROM items ORDER BY row_id DESC LIMIT 1").fetchone()
    who = restricted(store, tmp_path, monkeypatch, profile, hidden=path.removeprefix("Knowledge Base/"))
    memory, action = (record_memory, "append") if profile == "records" else (plan_memory, "add")
    with preview_store(store.root, store.handle), request_scope(who), pytest.raises(OpError) as refused:
        memory(store.root, action, collection=CID, why="add one row",
               item={"title": "New", **(PLAN if profile == "planning" else {})})
    assert refused.value.code == "COLLECTION_NOT_FOUND"
    assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (2_001,)


def seed_files(root, count):
    """A Records collection of its own whose ``count`` invented rows are files, as an outside tool writes them."""
    path = root / BIG
    (path.parent / "Items").mkdir(parents=True)
    path.write_text(manifest_text().replace(CID, BIG_ID))
    manifest = collections.load_manifest(root, path)
    for number in range(count):
        key = str(uuid.UUID(int=(4 << 76) | (8 << 60) | number))
        (path.parent / "Items" / f"{key}.md").write_text(
            record_formats.render_markdown_item(manifest, {"title": f"Row {number:05}"}, key, ""))


def migrate(root):
    """Move the collections that can move, and then the vault, as an owner's migration does."""
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, OPERATOR_SECRET)
        cli._collections_main(["migrate", "--vault", str(root), "--apply"])
    build_indexes(root)
    assert migrate_apply(root) == 0


def in_the_store(root):
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute("SELECT count(*) FROM items WHERE collection_id = ?", (BIG_ID,)).fetchone()[0]


@pytest.mark.parametrize("mode", ["files", "store"])
def test_a_collection_kept_in_files_refuses_a_save_over_its_bound_by_name(vault, mode, monkeypatch):  # noqa: F811
    """The refusal says the number and the move that lifts it, as a vault in this mode makes that move."""
    monkeypatch.setattr(record_formats, "_MAX_ITEM_FILES", 3)
    seed_files(vault, 4)
    if mode == "store":
        # The migration leaves a collection that it cannot read in files, and the save then takes the file route.
        with monkeypatch.context() as unreadable:
            unreadable.setattr(record_formats, "_MAX_RAW_ITEM_ENTRIES", 3)
            migrate(vault)
        assert in_the_store(vault) == 0
    with store_thread(vault) if mode == "store" else nullcontext(), pytest.raises(OpError) as refused:
        call(vault, "record_memory", action="append", collection=BIG, item={"title": "New"}, why="add one row")
    assert refused.value.code == "RECORD_ITEM_LIMIT"
    assert "more than 3 files and folders" in refused.value.message
    said = json.dumps(refused.value.as_public_dict())
    assert ("maintenance.collections" if mode == "store" else "evermatter collections migrate") in said
    assert len(list((vault / BIG).parent.joinpath("Items").iterdir())) == 4


def test_a_collection_over_the_file_bound_moves_into_the_store_and_grows(vault):  # noqa: F811
    """The refusal above names this move, so it has to take the very collection that the file mode no longer reads."""
    seed_files(vault, 2_001)
    migrate(vault)
    assert in_the_store(vault) == 2_001
    with store_thread(vault):
        call(vault, "record_memory", action="append", collection=BIG, item={"title": "New"}, why="add one row")
    assert in_the_store(vault) == 2_002


def test_the_move_refuses_a_folder_over_its_own_bound_with_that_number(tmp_path, monkeypatch):
    monkeypatch.setattr(record_formats, "_MAX_ITEM_FILES", 1)
    monkeypatch.setattr(record_formats, "_MAX_RAW_ITEM_ENTRIES", 2)
    seed_files(tmp_path, 3)
    manifest = collections.load_manifest(tmp_path, tmp_path / BIG)
    with pytest.raises(collections.CollectionError) as refused:
        legacy_import._import_adapter(tmp_path, manifest).read()
    assert refused.value.code == "RECORD_ITEM_LIMIT" and refused.value.details["maximum"] == 2
    assert "until at most 2 files" in refused.value.details["remediation"]


def test_the_same_collection_below_the_bound_moves_into_the_store_and_grows(vault):  # noqa: F811
    seed_files(vault, 3)
    migrate(vault)
    assert in_the_store(vault) == 3
    with store_thread(vault):
        call(vault, "record_memory", action="append", collection=BIG, item={"title": "New"}, why="add one row")
    assert in_the_store(vault) == 4


def test_only_the_entry_limit_of_a_folder_becomes_the_item_limit(tmp_path):
    with pytest.raises(PathGuardError) as refused:
        record_governance._item_census(tmp_path, "../outside")
    assert refused.value.code != PATH_GUARD_LIMIT
