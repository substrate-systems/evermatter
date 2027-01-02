"""A store-mode catalogue folds every store write, also in a worker whose `kb` freshness registry is live.

A promoted standby's rebaseline seeds that registry from the disk, and in store mode nothing maintains it
afterwards. A fold that bridged its delta then read "nothing changed" for ever and stamped itself current.
The catalogue instead folds the pages that the store's change log names since its last fold.
"""

from __future__ import annotations

import logging

import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import access, commands, freshness, unit_edges, working_set_runtime
from evermatter import context_catalogue as cc
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, relationships, write

stored = read_write.stored


def _commit(root, change) -> None:
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), change)


def _save(root, summary: str) -> None:
    _commit(root, read_write.put(ALPHA, f"---\ntype: insight\nsummary: {summary}\n---\nBody.\n".encode()))


def _background_fold(root) -> None:
    """The scheduled pass, with the freshness key a request reads at its snapshot."""
    state, _catalogue, _unlisted = cc.ensure_unlisted(
        root, freshness_stamp=str(read.scope_triple(root, "kb")), fold=cc.FOLD_BACKGROUND
    )
    assert state == cc.READY


def _description(root) -> str:
    return next(entry for entry in cc.ContextCatalogue(root).entries() if entry.path == ALPHA).description


def _whole_vault_folds(monkeypatch) -> list[None]:
    """One item for each catalogue update that diffs the whole vault; each runs the real update."""
    folds = []
    update = cc.ContextCatalogue.update

    def recording(self, changed=None, *arguments, **keywords):
        if changed is None:
            folds.append(None)
        return update(self, changed, *arguments, **keywords)

    monkeypatch.setattr(cc.ContextCatalogue, "update", recording)
    return folds


def _folded_once(root, monkeypatch) -> list[None]:
    """A built catalogue whose last fold, the first of the process, diffed the whole vault."""
    monkeypatch.setattr(cc, "_managed", lambda: True)
    _background_fold(root)  # builds the catalogue
    _save(root, "First store write.")
    _background_fold(root)  # the first fold of the process has no point in the log to start from
    folds = _whole_vault_folds(monkeypatch)
    assert _description(root) == "First store write."
    return folds


def test_a_store_write_reaches_the_catalogue_after_a_standby_made_the_kb_registry_live(stored, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cc, "_managed", lambda: True)
    freshness.rebaseline(stored)  # what a promoted standby's warm runs
    assert freshness.is_live(stored, "kb")
    _background_fold(stored)  # builds the catalogue
    _save(stored, "First store write.")
    _background_fold(stored)  # the first fold of the process
    assert _description(stored) == "First store write."

    _save(stored, "Second store write.")
    _background_fold(stored)

    assert _description(stored) == "Second store write."


def test_a_request_with_an_older_snapshot_leaves_the_fold_to_the_background(stored, monkeypatch):  # noqa: F811
    folds = _folded_once(stored, monkeypatch)
    _save(stored, "Visible to the request.")
    with read.request_snapshot(stored):
        stamp = str(read.scope_triple(stored, "kb"))
        _save(stored, "Committed after the request started.")
        state, catalogue, behind = cc.ensure_unlisted(stored, freshness_stamp=stamp)

    working_set_runtime.join_builds(stored)
    assert state == cc.READY and catalogue is not None and behind
    assert _description(stored) == "Committed after the request started."
    assert folds == []


def test_a_relationship_only_commit_refreshes_membership_without_a_page_edit(stored, monkeypatch):  # noqa: F811
    folds = _folded_once(stored, monkeypatch)
    _commit(stored, read_write.put(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"))
    _background_fold(stored)
    assert BETA not in cc.ContextCatalogue(stored).membership_edges().get(ALPHA, ())

    _commit(stored, write.StoreChange(
        write.Origin.GOVERNED, "Link the rule to its topic.",
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),),
            added=(relationships.Relationship("edge-id", "tide-id", "member_of", target_page_path=BETA),),
        ),
    ))
    _background_fold(stored)

    assert BETA in cc.ContextCatalogue(stored).membership_edges()[ALPHA]
    assert folds == []


def test_a_deleted_and_a_moved_page_leave_the_catalogue_without_a_whole_vault_fold(stored, monkeypatch):  # noqa: F811
    """Defect that this guards: in store mode each advance of the catalogue diffed every page of the vault,
    however few had changed. The advance folds the pages that the store's change log names, and the log names
    a deleted page and both ends of a move."""
    folds = _folded_once(stored, monkeypatch)
    moved = "Knowledge Base/Notes/Beta moved.md"
    paths = {entry.path for entry in cc.ContextCatalogue(stored).entries()}
    assert {ALPHA, BETA} <= paths and moved not in paths

    _commit(stored, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(ALPHA),), moves=(write.PageMove(BETA, moved),),
    ))
    _background_fold(stored)

    paths = {entry.path for entry in cc.ContextCatalogue(stored).entries()}
    assert (ALPHA in paths, BETA in paths, moved in paths) == (False, False, True)
    assert folds == [], "the advance diffed the whole vault"


def test_a_policy_change_folds_the_whole_vault_and_logs_that_the_policy_changed(stored, monkeypatch, caplog):  # noqa: F811
    """Defect that this guards: the change log names pages, and an access-policy edit names none, so an
    advance by the log alone would keep the rows that the old policy shaped. The advance diffs the whole vault
    and names the trigger in its log."""
    folds = _folded_once(stored, monkeypatch)
    access.access_config_path(stored).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
    _save(stored, "Second store write.")

    with caplog.at_level(logging.INFO, logger=cc.log.name):
        _background_fold(stored)

    assert len(folds) == 1
    assert "context catalogue folds the whole vault reason=policy_changed" in caplog.text
    assert _description(stored) == "Second store write."


TIDE = "Knowledge Base/Notes/Observations/Tide.md"


def _tide_row(root) -> str:
    return next(entry for entry in cc.ContextCatalogue(root).entries() if entry.path == TIDE).description


def _two_claims(root, store_writer, monkeypatch) -> None:
    """A page with two claims of which neither replaces the other, folded by a server."""
    monkeypatch.setattr(cc, "_managed", lambda: True)
    _background_fold(root)
    write.commit(store_writer, read_write.put(TIDE, (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\nupdated: 2026-07-15\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- category: rule\n- id: nine\n\nThe ferry arrives at nine.\n\n"
        b"## Claim\n- category: rule\n- id: eleven\n\nThe ferry arrives at eleven.\n"
    )))
    _background_fold(root)
    assert _tide_row(root) == "The ferry arrives at nine."


def _mark_replaced(root) -> None:
    """The later claim replaces the earlier one, recorded as a relation alone: the page's bytes stay."""
    before = read_write.stored_body(root, TIDE)
    with library_scope():
        commands.op_observe_memory(
            root, path=TIDE, operation="assess", unit="eleven", reason="The timetable changed.",
            relations=[{"kind": "supersedes", "target": "[[#nine]]"}],
        )
    assert read_write.stored_body(root, TIDE) == before


def test_a_correction_recorded_as_a_relation_alone_reaches_the_row_and_leaves_it_again(served, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: rows were folded again by the page's signature or by the store's page log, and a
    commit of a relation moves neither, so the preview kept stating the replaced claim until the page changed."""
    _two_claims(served, writer, monkeypatch)
    folds = _whole_vault_folds(monkeypatch)
    _mark_replaced(served)
    _background_fold(served)
    assert _tide_row(served) == "The ferry arrives at nine. Later correction: The ferry arrives at eleven."

    ((edge,),) = read_write.rows(
        served, "SELECT id FROM store_relationships WHERE relation_type = 'supersedes' AND retired_revision IS NULL",
    )
    vault_module.batch_atomic_write((), vault_root=served, _relationship_change=relationships.Change(
        actor="owner", retired=(relationships.Retirement(edge),), reason="The claims are about two ferries.",
    ))
    _background_fold(served)
    assert _tide_row(served) == "The ferry arrives at nine."
    assert folds == [], "a relation alone folded the whole vault"


def test_replacements_that_could_not_be_read_are_noted_by_the_next_fold(served, writer, monkeypatch):  # noqa: F811
    """A store that cannot list its relations costs the row its notice for one fold, and no row is lost."""
    _two_claims(served, writer, monkeypatch)
    _mark_replaced(served)
    with monkeypatch.context() as broken:
        def unreadable(*_arguments):
            raise OSError("unreadable")

        broken.setattr(unit_edges, "current_supersessions", unreadable)
        rows = len(cc.ContextCatalogue(served).entries())
        cc.ContextCatalogue(served).rebuild()
        assert _tide_row(served) == "The ferry arrives at nine."
        assert len(cc.ContextCatalogue(served).entries()) == rows

    cc.ContextCatalogue(served).update()
    assert _tide_row(served) == "The ferry arrives at nine. Later correction: The ferry arrives at eleven."
