"""A skill written, moved, deleted or imported in a store-mode vault reaches the next recall.

OpenSpec skills-work-like-native-skills, D1. The vault is the migration suite's generated vault in
store mode, served in a managed runtime with the owner's map warm. The store thread is played by a
drain in its own context: the owner, with its writer bound. No recall runs between a skill's write
and the recall that must reflect it, so only the derivation step that settles the write can have
brought the context catalogue forward: a recall schedules a whole-vault fold, and answers before it.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import timedelta

import pytest
import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import commands, context_views, readiness, vault_skills, working_set_runtime
from evermatter import context_catalogue as cc
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault_store import derivation, importer
from evermatter.writer_lease import invoke_command

stored = read_write.stored

OWNER = principal.owner_principal(surface="library")
NAME = "tide-check"
SKILL = f"Knowledge Base/Skills/{NAME}/SKILL.md"
MOVED = "Knowledge Base/Skills/tide-watch/SKILL.md"
SKILL_FRONTMATTER = {"name": NAME, "description": "Use when a passage depends on the harbour tide."}
SKILL_BODY = "# Tide check\n\n1. Read the harbour tide table before you sail.\n"
TURN = "how do I check the harbour tide before sailing"
#: Recalls that may pass before the owner's map is held: the first builds the index, a later one the map.
WARM_TURNS = 8


def _command(name):
    return next(command for command in commands.PRODUCT_COMMANDS if command.name == name)


def _recall(root) -> dict:
    with principal.request_scope(OWNER):
        packet = invoke_command(_command("activate_context"), root, turn=TURN)
    # The recall's own background work ends before the next step, so no fold it scheduled lands later.
    working_set_runtime.join_builds(root)
    return packet


def _listed(packet) -> list[str]:
    """Every skill name the recall's catalogue offers, with a line or by name alone."""
    block = packet.get("skills") or {}
    lines = [item["name"] for item in block.get("items", []) if item.get("kind") == vault_skills.KIND_SKILL]
    return lines + list((block.get("names") or {}).get(vault_skills.KIND_SKILL, []))


def _skill_rows(root) -> dict[str, str]:
    """The catalogue's `SKILL.md` rows as they are stored now: path to skill name."""
    catalogue = cc.ContextCatalogue(root)
    try:
        return {path: name for path, name, _class in catalogue.skill_file_rows()}
    finally:
        catalogue.close()


@contextmanager
def _store_thread(root, writer):
    """The store thread's context: the owner, with the store's writer bound."""
    token = preview._BOUND.set((root.resolve(), writer, False))
    try:
        with principal.library_scope():
            yield
    finally:
        preview._BOUND.reset(token)


def _settle(root, writer) -> None:
    """The store thread's next turn: it derives what the commits queued, as a reader waits for."""
    with _store_thread(root, writer):
        derivation.drain(root, writer)


def _manage(root, writer, **arguments) -> dict:
    with _store_thread(root, writer), principal.request_scope(OWNER):
        result = invoke_command(_command("manage_memory_file"), root, **arguments)
    _settle(root, writer)
    return result


def _create_skill(root, writer) -> None:
    _manage(root, writer, operation="create", path=SKILL, content=SKILL_BODY, frontmatter=dict(SKILL_FRONTMATTER))


def _whole_fold(root) -> None:
    """The background pass a recall schedules: it brings the catalogue to the vault before a step under test."""
    assert not cc._fold_all(root, "", "test").get("unavailable")


@pytest.fixture
def served(stored):  # noqa: F811
    """The store-mode vault in a managed runtime, its catalogue built and the owner's map held."""
    working_set_runtime.reset_caches_for_tests()
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()
    readiness.manage_runtime()
    try:
        with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
            writer = CollectionWriter(stored, handle)
            for _turn in range(WARM_TURNS):
                _recall(stored)
                if context_views._OWNER_MAPS:
                    break
            assert context_views._OWNER_MAPS, "the owner's map was never held"
            assert cc.ContextCatalogue(stored).built()
            assert NAME not in _listed(_recall(stored))
            yield stored, writer
            working_set_runtime.join_builds(stored)
    finally:
        readiness.unmanage_runtime()


def test_a_new_skill_is_offered_on_the_next_recall(served):
    root, writer = served

    _create_skill(root, writer)

    rows = _skill_rows(root)
    assert _listed(_recall(root)).count(NAME) == 1
    assert rows.get(SKILL) == NAME


def test_a_moved_skill_is_listed_at_its_new_path_only(served):
    root, writer = served
    _create_skill(root, writer)
    _whole_fold(root)
    assert _skill_rows(root).get(SKILL) == NAME

    _manage(root, writer, operation="move", old_path=SKILL, new_path=MOVED)

    rows = _skill_rows(root)
    assert _listed(_recall(root)).count(NAME) == 1
    # A page with an identity keeps its ref when it moves, so the paths show the move, not the refs.
    assert SKILL not in rows and rows.get(MOVED) == NAME


def test_a_deleted_skill_leaves_the_catalogue(served):
    root, writer = served
    _create_skill(root, writer)
    _whole_fold(root)
    assert _skill_rows(root).get(SKILL) == NAME

    _manage(root, writer, operation="delete", path=SKILL, confirm=True)

    rows = _skill_rows(root)
    assert NAME not in _listed(_recall(root))
    assert NAME not in rows.values()


def test_an_imported_skill_is_offered_on_the_next_recall(served):
    root, writer = served
    page = root / SKILL
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\nname: {NAME}\ndescription: {SKILL_FRONTMATTER['description']}\n---\n{SKILL_BODY}", encoding="utf-8"
    )

    report = importer.Importer(root, run=lambda work: work(writer)).import_paths([SKILL])
    _settle(root, writer)

    assert SKILL in report.imported
    rows = _skill_rows(root)
    assert _listed(_recall(root)).count(NAME) == 1
    assert rows.get(SKILL) == NAME


def test_a_fold_that_fails_lands_on_the_derivation_retry(served, monkeypatch):
    """A fold that the sidecar gives up on fails its intent, and the queue's retry after the backoff lands it."""
    root, writer = served
    real_commit = cc._Fold.commit
    locked = [True]
    tried: list[str] = []

    def commit_while_locked(plan, conn, **keywords):
        if SKILL in plan.new and locked[0]:
            tried.append(SKILL)
            raise sqlite3.OperationalError("database is locked")  # the sidecar write answers this as unavailable
        return real_commit(plan, conn, **keywords)

    monkeypatch.setattr(cc._Fold, "commit", commit_while_locked)

    # The write's batch fails, and so does each retry of its path while the sidecar stays locked.
    _create_skill(root, writer)

    assert tried
    assert SKILL not in _skill_rows(root)
    queued = read_write.rows(root, "SELECT failed_code FROM store_derivation_queue WHERE path = ?", SKILL)
    assert queued == [(derivation.FAILED,)]

    locked[0] = False
    later = derivation._now() + timedelta(seconds=derivation.MAX_RETRY_SECONDS)
    monkeypatch.setattr(derivation, "_now", lambda: later)
    _settle(root, writer)

    rows = _skill_rows(root)
    assert read_write.rows(root, "SELECT path FROM store_derivation_queue WHERE path = ?", SKILL) == []
    assert _listed(_recall(root)).count(NAME) == 1
    assert rows.get(SKILL) == NAME


def test_a_catalogue_that_cannot_open_leaves_the_page_derived_and_owed_to_the_whole_fold(served, monkeypatch):
    """A shut sidecar must not hold back the skill page's search and graph rows, which a failed batch would."""
    root, writer = served
    real_connect = cc.ContextCatalogue._connect
    monkeypatch.setattr(cc.ContextCatalogue, "_connect", lambda self: None)

    _create_skill(root, writer)

    assert read_write.rows(root, "SELECT path FROM store_derivation_queue WHERE path = ?", SKILL) == []

    monkeypatch.setattr(cc.ContextCatalogue, "_connect", real_connect)
    _whole_fold(root)

    assert _skill_rows(root).get(SKILL) == NAME
