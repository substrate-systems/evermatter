"""A skill written, moved, deleted or imported in a store-mode vault reaches the next recall.

OpenSpec skills-work-like-native-skills, D1. The vault is the migration suite's generated vault in
store mode, served in a managed runtime with the owner's map warm. The store thread is played by a
drain in its own context: the owner, with its writer bound. No recall runs between a skill's write
and the recall that must reflect it, so only the derivation step that settles the write can have
brought the context catalogue forward: a recall schedules a whole-vault fold, and answers before it.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from threading import Event

import pytest
import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import (
    commands,
    context_views,
    readiness,
    skills_extension,
    vault_skills,
    working_set_index,
    working_set_runtime,
)
from evermatter import context_catalogue as cc
from evermatter.collection_store import connection, preview, runtime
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


def test_a_skills_list_waits_for_an_acknowledged_create_to_derive(served, monkeypatch):
    root, writer = served
    with monkeypatch.context() as store_thread, _store_thread(root, writer), principal.request_scope(OWNER):
        store_thread.setattr(runtime, "on_store_thread", lambda vault_root: vault_root == root)
        invoke_command(
            _command("manage_memory_file"), root, operation="create", path=SKILL,
            content=SKILL_BODY, frontmatter=dict(SKILL_FRONTMATTER),
        )
    assert read_write.rows(root, "SELECT path FROM store_derivation_queue WHERE path = ?", SKILL) == [(SKILL,)]

    waiting = Event()
    caught_up = derivation.caught_up

    def wait_for_derivation(*args, **kwargs):
        waiting.set()
        return caught_up(*args, **kwargs)

    # The fixture plays the managed store thread. It drains once the reader is waiting.
    monkeypatch.setattr(runtime, "drains", lambda vault_root: vault_root == root)
    monkeypatch.setattr(derivation, "caught_up", wait_for_derivation)
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 20.0)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(skills_extension.list_skills, root, OWNER, None)
        assert waiting.wait(5), "the skill list answered before the queued write could derive"
        _settle(root, writer)
        skills = result.result(timeout=25)["skills"]

    assert [skill["frontmatter"]["name"] for skill in skills].count(NAME) == 1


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
    """Contention during schema preparation keeps the intent queued for retry."""
    root, writer = served
    # No wait for this lock alone: the retry below waits as usual for a background fold that writes at that moment.
    with (monkeypatch.context() as at_once, closing(sqlite3.connect(cc.sidecar_path(root))) as locked, locked):
        at_once.setattr(cc, "NAMED_FOLD_BUSY_MS", 0)
        locked.execute("DROP INDEX entries_stance")
        locked.execute("BEGIN IMMEDIATE")
        _create_skill(root, writer)

    assert SKILL not in _skill_rows(root)
    queued = read_write.rows(root, "SELECT failed_code FROM store_derivation_queue WHERE path = ?", SKILL)
    assert queued == [(derivation.FAILED,)]

    later = derivation._now() + timedelta(seconds=derivation.MAX_RETRY_SECONDS)
    monkeypatch.setattr(derivation, "_now", lambda: later)
    _settle(root, writer)

    rows = _skill_rows(root)
    assert read_write.rows(root, "SELECT path FROM store_derivation_queue WHERE path = ?", SKILL) == []
    assert _listed(_recall(root)).count(NAME) == 1
    assert rows.get(SKILL) == NAME


@pytest.mark.parametrize(
    ("sidecar", "reader"),
    [(cc.ContextCatalogue, "_connect"), (working_set_index.WorkingSetIndex, "anchor_rows_by_id")],
    ids=["catalogue", "activation"],
)
def test_an_unreadable_sidecar_leaves_the_page_derived_and_owed_to_the_whole_fold(served, monkeypatch, sidecar, reader):
    """An unreadable projection leaves the skill for the whole fold without delaying the page's derived rows."""
    root, writer = served
    with monkeypatch.context() as unavailable:
        unavailable.setattr(sidecar, reader, lambda *_args, **_kwargs: None)
        _create_skill(root, writer)

    assert read_write.rows(root, "SELECT path FROM store_derivation_queue WHERE path = ?", SKILL) == []
    assert SKILL not in _skill_rows(root)
    _whole_fold(root)

    assert _skill_rows(root).get(SKILL) == NAME
