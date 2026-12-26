"""A skill write reaches the next recall, or that recall says its listing may be behind.

OpenSpec skill-lifecycle, D3. A file-mode vault is served in process in a managed runtime with the owner's map warm, as
the running service serves it: a recall lists the catalogue's stored rows and leaves every fold to a background pass.
The background passes are switched off for each step under test, so only the write's own fold can bring the rows
forward. The store-mode steps reuse the store's own fixture, where the derivation step folds a skill write.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import test_store_mode_skill_fold as store
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_relation_endpoints import _served
from test_store_mode_skill_fold import served, stored  # noqa: F401, F811 - the store-mode fixtures
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency

from evermatter import (
    commands,
    context_views,
    readiness,
    skills_context,
    vault_skills,
    working_set_runtime,
)
from evermatter import context_catalogue as cc
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

KB = "Knowledge Base"
NAME = "fern-watering"
SKILL = f"{KB}/Skills/{NAME}/SKILL.md"
MOVED = f"{KB}/Skills/fern-care/SKILL.md"
KEPT = f"{KB}/Skills/house-style/SKILL.md"
DESCRIPTION = "Use when the person asks how often to water a fern."
TURN = "how often should I water my fern"
OWNER = principal.owner_principal(surface="library")
#: Recalls that may pass before the owner's map is held: the first builds the catalogue, a later one the map.
WARM_TURNS = 8


def _skill_page(name: str, description: str, keys: str = "") -> str:
    return f"---\nname: {name}\ndescription: {description}\n{keys}---\n\n# {name}\n\n1. Feel the soil first.\n"


def _recall(root: Path, call, *, compact: bool = False) -> dict:
    """The skills block of the next recall: the reply an agent reads, or the whole packet's block with its state."""
    if compact:
        block = call("recall_context", {"turn": TURN, "max_chars": 4000}).get("skills") or {}
    else:
        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
        with principal.request_scope(OWNER):
            block = invoke_command(command, root, turn=TURN, max_chars=4000).get("skills") or {}
    working_set_runtime.join_builds(root)
    return block


def _listed(block: dict) -> dict[str, str]:
    """Each skill the block offers, with a line or by name alone, and its summary."""
    lines = {item["name"]: item.get("summary", "") for item in block.get("items", []) if item.get("kind") == vault_skills.KIND_SKILL}
    named = {name: "" for name in (block.get("names") or {}).get(vault_skills.KIND_SKILL, [])}
    return {**named, **lines}


def _create(call, rel: str, description: str) -> dict:
    return call("manage_memory", {"operation": "files.create", "arguments": {
        "path": rel, "content": "1. Feel the soil first.\n",
        "frontmatter": {"name": rel.split("/")[-2], "description": description},
    }})


def _set_fields(call, rel: str, fields: dict) -> dict:
    return call("edit_note", {"note": rel, "why": "The owner changed the skill.", "action": "set_fields", "fields": fields})


@pytest.fixture
def files_served(tmp_path, monkeypatch):
    """A file-mode vault with one skill, in a managed runtime, its catalogue built and the owner's map held."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    root, call = _served(tmp_path, monkeypatch)
    page = root / KEPT
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_skill_page("house-style", "Use when the person writes a report."), encoding="utf-8")
    working_set_runtime.reset_caches_for_tests()
    cc.reset_behind_for_tests()
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()
    readiness.manage_runtime()
    try:
        for _turn in range(WARM_TURNS):
            block = _recall(root, call)
            if context_views._OWNER_MAPS and "house-style" in _listed(block):
                break
        assert context_views._OWNER_MAPS, "the owner's map was never held"
        assert block.get("state") == "ready", block
        # From here on no background pass folds the catalogue: a recall serves what the write itself folded.
        monkeypatch.setattr(cc, "_fold_all", lambda *_args, **_kw: {"generation": 0, "changed": False})
        monkeypatch.setattr(cc, "keep_current", lambda *_args, **_kw: True)
        yield root, call
        working_set_runtime.join_builds(root)
    finally:
        readiness.unmanage_runtime()
        cc.reset_behind_for_tests()


def test_a_created_skill_is_listed_on_the_next_recall(files_served):
    root, call = files_served

    _create(call, SKILL, DESCRIPTION)

    block = _recall(root, call)
    assert block["state"] == "ready", block
    assert _listed(block).get(NAME) == DESCRIPTION


def test_an_edited_description_is_listed_on_the_next_recall(files_served):
    root, call = files_served
    _create(call, SKILL, DESCRIPTION)

    _set_fields(call, SKILL, {"description": "Use when a fern's fronds turn brown."})

    block = _recall(root, call)
    assert block["state"] == "ready", block
    assert _listed(block).get(NAME) == "Use when a fern's fronds turn brown."


def test_a_skill_switched_to_explicit_only_leaves_the_next_recall(files_served):
    """The owner's key must hold at once: an agent offered the skill a turn later runs what the owner kept back."""
    root, call = files_served
    _create(call, SKILL, DESCRIPTION)
    assert NAME in _listed(_recall(root, call))

    _set_fields(call, SKILL, {"disable-model-invocation": True})

    block = _recall(root, call)
    assert NAME not in _listed(block), block
    assert block["state"] == "ready", block


def test_a_moved_skill_is_listed_once_and_a_deleted_one_not_at_all(files_served):
    root, call = files_served
    _create(call, SKILL, DESCRIPTION)
    assert NAME in _listed(_recall(root, call))

    call("manage_memory", {"operation": "files.move", "arguments": {"old_path": SKILL, "new_path": MOVED}})
    rows = {path: name for path, name, _class in cc.ContextCatalogue(root).skill_file_rows()}
    assert SKILL not in rows and rows.get(MOVED) == NAME
    assert list(_listed(_recall(root, call))).count(NAME) == 1

    call("manage_memory_file", {"operation": "delete", "path": MOVED, "confirm": True})
    block = _recall(root, call)
    assert NAME not in _listed(block), block
    assert block["state"] == "ready", block


def test_a_fold_that_fails_leaves_the_write_saved_and_the_next_recall_says_behind(files_served, monkeypatch):
    """A listing that cannot show a committed write must say so; a `ready` one tells the agent the skill does not exist."""
    root, call = files_served
    real_commit = cc._Fold.commit

    def commit_while_locked(plan, conn, **keywords):
        if SKILL in plan.new:
            raise sqlite3.OperationalError("database is locked")  # the sidecar write answers this as unavailable
        return real_commit(plan, conn, **keywords)

    monkeypatch.setattr(cc._Fold, "commit", commit_while_locked)

    _create(call, SKILL, DESCRIPTION)

    assert (root / SKILL).is_file()
    block = _recall(root, call)
    assert block["state"] == skills_context.BEHIND, block
    assert "house-style" in _listed(block)
    # The compact reply an agent reads drops the block's state, so the note itself must reach it, naming the read tool.
    assert "read_page(" in _recall(root, call, compact=True).get("note", ""), block

    # The next fold that covers the page clears the flag.
    monkeypatch.setattr(cc._Fold, "commit", real_commit)
    cc.fold_paths(root, [SKILL])
    block = _recall(root, call)
    assert block["state"] == "ready", block
    assert _listed(block).get(NAME) == DESCRIPTION


def test_a_recall_before_the_catalogue_is_built_says_behind_instead_of_listing_nothing(tmp_path, monkeypatch):
    """On a cold start the agent must not read the missing listing as a vault with no skills."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    root, call = _served(tmp_path, monkeypatch)
    working_set_runtime.reset_caches_for_tests()
    readiness.manage_runtime()
    try:
        block = _recall(root, call)
    finally:
        readiness.unmanage_runtime()

    assert block["state"] == skills_context.BEHIND, block
    assert block["items"] == [] and block["note"], block

# --- Store mode ---------------------------------------------------------------------------------


def _store_edit(root, writer, field: str, value) -> None:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "edit_memory")
    with store._store_thread(root, writer), principal.request_scope(OWNER):
        invoke_command(command, root, path=store.SKILL, why="The owner changed the skill.",
                       operation={"kind": "patch_frontmatter", "field": field, "value": value})


def test_a_store_mode_description_edit_is_listed_on_the_next_recall(served):  # noqa: F811 - the imported fixture
    root, writer = served
    store._create_skill(root, writer)
    store._whole_fold(root)

    _store_edit(root, writer, "description", "Use when the harbour tide turns.")
    store._settle(root, writer)

    block = store._recall(root)["skills"]
    assert block["state"] == "ready", block
    assert {item["name"]: item["summary"] for item in block["items"]}.get(store.NAME) == "Use when the harbour tide turns."


def _queue_unsettled(root, writer, monkeypatch, **arguments) -> None:
    """A write whose derivation is still queued: committed, with no drain after it."""
    with monkeypatch.context() as patch:
        patch.setattr(store.derivation, "drain", lambda *_args, **_kwargs: None)
        with store._store_thread(root, writer), principal.request_scope(store.OWNER):
            invoke_command(store._command("manage_memory_file"), root, **arguments)


@pytest.mark.parametrize(("queued", "expected"), [
    ({"operation": "move", "old_path": store.SKILL, "new_path": store.MOVED}, skills_context.BEHIND),
    # A file beside the skill: in its folder, but not its SKILL.md.
    ({"operation": "create", "path": store.SKILL.replace("SKILL.md", "references/tides.md"), "content": "Spring tides.\n"},
     "ready"),
])
def test_a_store_mode_recall_that_stops_waiting_says_behind_only_for_a_skill_write(
    served, monkeypatch, queued, expected,  # noqa: F811 - the store-mode fixture
):
    """A request that answers before a skill write is derived may list the skill as it was; lag on other pages must
    not mark the listing behind, which is never `unchanged` and so resends the whole listing on every recall."""
    root, writer = served
    store._create_skill(root, writer)
    store._whole_fold(root)
    assert store._recall(root)["skills"]["state"] == "ready"

    _queue_unsettled(root, writer, monkeypatch, **queued)
    # The request's door stops waiting for those writes, and no store thread here catches them up.
    monkeypatch.setattr(store.derivation, "holds_back", lambda _conn, _revision: True)

    block = store._recall(root)["skills"]
    assert block["state"] == expected, block
    assert store.NAME in _listed(block), block


def test_a_skill_page_still_owed_to_the_catalogue_lists_as_behind(files_served):
    """After an upgrade's migration marks every skill row pending, a listing without them must not say `ready`."""
    root, call = files_served
    _create(call, SKILL, DESCRIPTION)
    with cc.ContextCatalogue(root)._connect() as conn:
        conn.execute("INSERT OR IGNORE INTO pending (path, reason) VALUES (?, ?)", (SKILL, cc.PENDING_DEFERRED))

    assert _recall(root, call)["state"] == skills_context.BEHIND
