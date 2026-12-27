"""The lifecycle writers move, recover and trash pages through the store in a store-mode vault.

OpenSpec make-vault-store-canonical task 2.5. The vault is the migration suite's generated vault in
store mode, with the writer bound as the store thread binds it. The projector is off unless a test
runs its pass by hand, so a page that a commit stores has no file and every answer comes from the
store.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from collections import Counter
from contextlib import closing

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_bypass_writers import (
    DELTA,
    DELTA_TEXT,
    GAMMA,
    GAMMA_TEXT,
    gamma_rows,
    govern,
    new_files,
    store_delta,
    store_gamma,
    unimported_note,
)
from test_vault_store_migration import DIAGRAM, vault  # noqa: F401
from test_vault_store_rederive import PROFILES, settle_to_the_end
from test_vault_store_write_path import commits_since, planned, revision, store_rows, tree

from evermatter import (
    commands,
    delete_directory,
    delete_file,
    layout,
    move_file,
    recover_from_trash,
    semantic_contract,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance import receipts
from evermatter.governance.principal import (
    library_scope,
    most_restrictive_principal,
    request_scope,
)
from evermatter.vault_store import (
    availability,
    batch,
    derivation,
    held,
    importer,
    mode,
    projection,
    projector,
    read,
    rederive,
    verify,
    write,
)
from evermatter.writer_lease import invoke_command

# The fixtures of the suites that build this vault, re-exported by assignment: a test that takes one
# is then no redefinition of an import.
stored, writer, served = read_write.stored, read_write.writer, write_path.served

MOVED = "Knowledge Base/Notes/Gamma Moved.md"
#: Gamma's bytes after a move: its lineage entry naming the path it left is the only change.
MOVED_TEXT = GAMMA_TEXT.replace("type: note\n", f"type: note\nmoved_from:\n- path: {GAMMA}\n")
EPSILON = "Knowledge Base/Notes/Epsilon.md"
EPSILON_TEXT = "---\ntitle: Epsilon\ntype: note\n---\n# Epsilon\n\nThe ledger is in [[Gamma]].\n"


def race_after_check(monkeypatch, writer, change):
    """Commit ``change`` once, right after the batch checked what it holds: a competing writer."""
    original_check = batch._check_held
    raced = []

    def check_then_race(plan):
        original_check(plan)
        if not raced:
            raced.append(1)
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "race", **change))
            # A competing writer's rows are derived before any later write checks the store: the store
            # thread drains first. This one commits inside the batch's own hold, so it drains here.
            derivation.drain(writer.root, writer)

    monkeypatch.setattr(batch, "_check_held", check_then_race)


def project_by_hand(root):
    """The projector's step as the write-path suite runs it: each stored page becomes its file."""
    with read.snapshot(root) as view:
        for meta in view.pages():
            target = projection.write_file(
                root, meta.path, view.page(meta.path).body, durable=False
            )
            os.utime(target, ns=(meta.mtime_ns, meta.mtime_ns))


def differences_from_a_cold_build(root, tmp_path):
    """Rows that differ from what file mode derives from the same files."""
    project_by_hand(root)
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(root, expected)
    with closing(sqlite3.connect(connection.store_path(root))) as store:
        comparison = verify.compare_tables(store, expected)
    assert comparison.tables, "the comparison must cover tables for this check to mean anything"
    return list(comparison.differences)


def test_a_move_carries_the_rows_and_rewrites_a_stored_linker_without_writing_markdown(served):
    """A move that leaves rows at the old path, misses a linker with no file, or writes Markdown."""
    store_gamma(served)
    store_delta(served)
    rows_before = gamma_rows(served)
    before = tree(served)

    result = move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert result.files_touched == [DELTA]
    assert read.owned_bytes(served, MOVED) == MOVED_TEXT.encode()
    assert not read.page_exists(served, GAMMA)
    assert b"[[Gamma Moved]]" in read.owned_bytes(served, DELTA)
    assert store_rows(served, "SELECT 1 FROM pages WHERE path = ?", GAMMA) == []
    moved_rows = store_rows(served, "SELECT 1 FROM pages WHERE path = ?", MOVED)
    assert len(moved_rows) == len(rows_before["pages"])
    assert store_rows(
        served,
        "SELECT DISTINCT source_path FROM graph_edges WHERE dst_page_key = ?",
        f"file:{MOVED}",
    ) == [(DELTA,)]
    assert new_files(before, served) == set(), "the projector, not the move, writes files"
    assert result.index["upsert_reports"][0]["components"], "the report names the commit's rows"
    assert result.index["delete_report"]["requested_paths"] == [GAMMA]


def test_a_move_of_a_page_that_a_competing_commit_changed_refuses_and_commits_nothing(
    served, writer, monkeypatch
):
    """A move that wins a race against an edit and carries bytes that it never read."""
    store_gamma(served)
    race_after_check(monkeypatch, writer, {"puts": (write.PagePut(GAMMA, b"# Gamma, raced\n"),)})
    before = tree(served)
    start = revision(served)

    with pytest.raises(move_file.MoveFileError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert refused.value.code == "SOURCE_CHANGED"
    assert commits_since(served, start) == 1, "only the competing commit may have committed"
    assert read.owned_bytes(served, GAMMA) == b"# Gamma, raced\n"
    assert not read.page_exists(served, MOVED)
    assert tree(served) == before


def test_a_move_of_a_page_that_gains_a_link_after_the_scan_refuses_and_commits_nothing(
    served, writer, monkeypatch
):
    """A move that rewrote the links it scanned, then left a link that a commit then made dangling."""
    store_gamma(served)
    race_after_check(
        monkeypatch, writer, {"puts": (write.PagePut(EPSILON, EPSILON_TEXT.encode()),)}
    )
    start = revision(served)

    with pytest.raises(move_file.MoveFileError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert refused.value.code == "SOURCE_CHANGED"
    assert "a page now links to it" in refused.value.reason
    assert EPSILON not in refused.value.reason
    assert commits_since(served, start) == 1, "only the competing commit may have committed"
    assert read.owned_bytes(served, GAMMA) == GAMMA_TEXT.encode()
    assert not read.page_exists(served, MOVED)


def test_a_move_onto_a_page_that_a_competing_commit_created_refuses_and_keeps_both(
    served, writer, monkeypatch
):
    """A move that overwrites a page that appeared at its destination after it looked."""
    store_gamma(served)
    race_after_check(monkeypatch, writer, {"puts": (write.PagePut(MOVED, b"# Taken\n"),)})
    start = revision(served)

    with pytest.raises(move_file.MoveFileError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert refused.value.code == "DEST_EXISTS"
    assert commits_since(served, start) == 1, "only the competing commit may have committed"
    assert read.owned_bytes(served, MOVED) == b"# Taken\n"
    assert read.owned_bytes(served, GAMMA) == GAMMA_TEXT.encode()


def test_a_move_whose_bytes_change_stores_them_as_one_move_that_the_projector_renames(
    served, writer
):
    """A page whose self-link a move rewrites, stored with its old bytes, recorded as a delete and
    a new page (which ends the page's life), or left at its old file after the projector runs."""
    self_linked = GAMMA_TEXT + "\nSee also [[Gamma]].\n"
    vault_module.batch_atomic_write(
        [planned(served, GAMMA, self_linked, create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    assert (served / GAMMA).read_bytes() == self_linked.encode()

    move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    moved = read.owned_bytes(served, MOVED)
    assert b"[[Gamma Moved]]" in moved and b"[[Gamma]]" not in moved
    assert store_rows(
        served,
        "SELECT operation, from_path, sha256 FROM store_audit WHERE path = ? ORDER BY revision DESC "
        "LIMIT 1",
        MOVED,
    ) == [("move", GAMMA, hashlib.sha256(moved).hexdigest())]
    report = projecting.run_pass()
    assert (report.held, report.deferred) == (0, {})
    assert not (served / GAMMA).exists()
    assert (served / MOVED).read_bytes() == moved


def test_a_projected_move_needs_nothing_from_the_importer(served, writer):
    """A move whose projection the importer then reads as an outside rename, delete or edit."""
    store_gamma(served)
    store_delta(served)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()

    move_file.move_file(served, old_path=GAMMA, new_path=MOVED)
    projecting.run_pass()
    swept = importer.Importer(served, run=lambda work: work(writer)).sweep()

    assert not (served / GAMMA).exists()
    assert (served / MOVED).read_bytes() == read.owned_bytes(served, MOVED)
    assert (served / DELTA).read_bytes() == read.owned_bytes(served, DELTA)
    assert (swept.imported, swept.moved, swept.removed, swept.held) == ([], {}, [], [])


def test_the_rows_of_a_move_equal_a_cold_derivation_from_the_files(served, tmp_path):
    """Rows that a store move commits and that differ from what file mode derives from the same
    vault: a graph edge still on the old path, or a search row that the move dropped."""
    store_gamma(served)
    store_delta(served)
    move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert differences_from_a_cold_build(served, tmp_path) == []


@pytest.mark.parametrize("removal", ["delete", "move"])
def test_a_typed_link_to_a_page_that_a_commit_removes_lands_as_a_cold_derivation_lands_it(
    served, tmp_path, removal
):
    """A commit that removes a page while its file waits for the projector, and re-derives a page
    that links to it against that file: the link stays a link to a file after the file goes."""
    claim = "Knowledge Base/Notes/Tide Claim.md"
    claim_text = (
        "---\ntitle: Tide Claim\ntype: note\n---\n# Tide Claim\n\n"
        "- supports [[Knowledge Base/Notes/Gamma]]\n"
    )
    store_gamma(served)
    vault_module.batch_atomic_write(
        [planned(served, claim, claim_text, create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    project_by_hand(served)

    if removal == "delete":
        delete_file.delete_file(served, path=GAMMA, confirm=True, force_orphan=True)
    else:
        move_file.move_file(served, old_path=GAMMA, new_path=MOVED, update_wikilinks=False)
    assert (served / GAMMA).is_file(), "the removed page's file waits for the projector"
    (served / GAMMA).unlink()  # the projector's step for the page that the commit removed

    assert differences_from_a_cold_build(served, tmp_path) == []


def test_a_moves_store_reads_do_not_grow_with_its_linking_pages(served, monkeypatch):
    """A move that opens a store snapshot per linking page: its cost grows with the page's links,
    and its reads may mix revisions in one plan."""
    opened = []
    real = connection.store_reader

    def counting(*arguments, **keywords):
        opened.append(1)
        return real(*arguments, **keywords)

    def reads_for_one_move(linkers, source, destination):
        vault_module.batch_atomic_write(
            [planned(served, source, GAMMA_TEXT, create_only=True)]
            + [
                planned(
                    served,
                    f"Knowledge Base/Notes/{destination.rsplit('/', 1)[-1][:-3]} linker {n}.md",
                    f"# Linker {n}\n\nSee [[{source.rsplit('/', 1)[-1][:-3]}]].\n",
                    create_only=True,
                )
                for n in range(linkers)
            ],
            vault_root=served,
            post_commit_fanout=False,
        )
        opened.clear()
        with monkeypatch.context() as patched:
            patched.setattr(connection, "store_reader", counting)
            result = move_file.move_file(served, old_path=source, new_path=destination)
        assert len(result.files_touched) == linkers
        return len(opened)

    # The served vault binds its layout once, as the live cell does when it resolves the vault; that
    # one read of the layout record is not a cost of the move.
    layout.bind(served)
    few = reads_for_one_move(2, "Knowledge Base/Notes/Few.md", "Knowledge Base/Notes/Few2.md")
    many = reads_for_one_move(30, "Knowledge Base/Notes/Many.md", "Knowledge Base/Notes/Many2.md")

    assert few == many


def test_the_corpus_holds_a_page_that_only_the_store_holds_and_sees_its_next_bytes(served):
    """A semantic preflight that judges a move against the projection: it misses a page that has no
    file, or keeps the bytes of a page that a later commit changed."""
    store_gamma(served)
    first = semantic_contract.build_corpus_context(served)
    assert GAMMA in first.pages
    assert not (served / GAMMA).exists()

    vault_module.batch_atomic_write(
        [planned(served, GAMMA, GAMMA_TEXT.replace("harbour", "river"))],
        vault_root=served,
        post_commit_fanout=False,
    )
    second = semantic_contract.build_corpus_context(served)

    assert second.pages[GAMMA].source_hash != first.pages[GAMMA].source_hash
    assert second.pages[GAMMA].source_hash == vault_module.content_hash(
        read.owned_bytes(served, GAMMA).decode("utf-8")
    )


def test_a_validated_move_names_the_hashes_that_its_commit_then_writes(served):
    """A validation that reads a projection (no file: it fails; a stale file: wrong hashes), so a
    caller that binds a plan to it commits other bytes than it validated."""
    store_gamma(served)
    store_delta(served)
    start = revision(served)

    validation = move_file.move_file(served, old_path=GAMMA, new_path=MOVED, validate_only=True)

    assert revision(served) == start, "a validation commits nothing"
    move_file.move_file(served, old_path=GAMMA, new_path=MOVED)
    after = {entry["path"]: entry.get("content_hash") for entry in validation.after}
    assert after[DELTA] == hashlib.sha256(read.owned_bytes(served, DELTA)).hexdigest()
    assert after[MOVED] == hashlib.sha256(read.owned_bytes(served, MOVED)).hexdigest()
    renamed = {entry["path"]: entry for entry in validation.rename_after}
    # Right after the rename the page still holds its source bytes; its lineage entry follows.
    assert renamed[MOVED]["content_hash"] == hashlib.sha256(GAMMA_TEXT.encode()).hexdigest()
    assert renamed[GAMMA] == {"path": GAMMA, "absent": True}


def test_a_governed_page_moves_through_the_store_with_no_tombstone_or_receipt(served):
    """A move of a governed page that refuses as the vault-wide policy check did, or that writes
    the tombstone and receipt that only a trash or a recovery writes, in file mode as here."""
    store_gamma(served)
    govern(served, GAMMA)
    start = revision(served)

    move_file.move_file(served, old_path=GAMMA, new_path=MOVED, validate_only=True)
    assert revision(served) == start
    move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert read.owned_bytes(served, MOVED) == MOVED_TEXT.encode()
    assert not store_rows(served, "SELECT 1 FROM store_pages WHERE path = ?", GAMMA)
    assert not list((served / "Knowledge Base/_Governance").rglob("*.json"))
    assert receipts.event_records(served) == []


def test_the_owner_hears_that_an_unimported_note_keeps_its_link_after_a_move(served):
    """A move that hides from the owner a link it left pointing at the old path."""
    store_gamma(served)
    unimported_note(served)

    with library_scope():
        result = move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert result.warnings == [
        "1 file(s) that the store has not imported yet keep their link to the old path"
    ]
    mine = served / "Knowledge Base/Notes/Mine.md"
    assert "[[Gamma]]" in mine.read_text(encoding="utf-8"), "the move rewrites no file"


def test_a_restricted_mover_hears_of_a_withheld_stored_page_only_that_it_does_not_exist(served):
    """A move that judges whether its source exists from the projection, so a restricted mover
    moves a page withheld from it while the projector has not written the file yet. File mode
    answers that caller as for a missing page, and so does the store; the mover hears nothing
    of the unimported note either."""
    store_gamma(served)
    unimported_note(served)

    with request_scope(most_restrictive_principal(surface="rest")):
        with pytest.raises(move_file.MoveFileError) as refused:
            move_file.move_file(served, old_path=GAMMA, new_path=MOVED)

    assert (refused.value.code, refused.value.reason) == (
        "NOT_FOUND", vault_module.missing_path_reason(GAMMA)
    )
    assert read.page_exists(served, GAMMA) and not read.page_exists(served, MOVED)


def test_a_recovery_after_a_delete_restores_the_page_and_its_rows_and_drops_the_sidecar(
    served, writer
):
    """A recovery that loses the page's rows, leaves the sidecar's record for the importer to find
    as a file with no page, or that validates other semantics than it then commits."""
    store_gamma(served)
    rows_before = gamma_rows(served)
    trashed = delete_file.delete_file(served, path=GAMMA, confirm=True)
    assert read.page_exists(served, trashed.trash_path)
    before = tree(served)

    validation = recover_from_trash.recover_from_trash(
        served, trash_path=trashed.trash_path, validate_only=True
    )
    assert tree(served) == before and read.page_exists(served, trashed.trash_path)
    result = recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert result.restored_path == GAMMA
    assert read.owned_bytes(served, GAMMA) == GAMMA_TEXT.encode()
    assert not read.page_exists(served, trashed.trash_path)
    assert gamma_rows(served) == rows_before
    assert store_rows(
        served, "SELECT 1 FROM store_binaries WHERE path = ?", trashed.trash_meta_path
    ) == []
    assert {**result.semantic, "mutated": False} == validation.semantic
    assert new_files(before, served) == set(), "the projector, not the recovery, changes files"
    report = projector.Projector(served, run=lambda work: work(writer)).run_pass()
    assert (report.held, report.deferred) == (0, {})
    assert not (served / trashed.trash_meta_path).exists()
    assert (served / GAMMA).read_bytes() == GAMMA_TEXT.encode()


def test_a_recovery_of_a_trashed_page_that_a_competing_commit_changed_refuses_and_keeps_it(
    served, writer, monkeypatch
):
    """A recovery that restores bytes it never read, or that half-applies when the store refuses."""
    store_gamma(served)
    trashed = delete_file.delete_file(served, path=GAMMA, confirm=True)
    race_after_check(
        monkeypatch, writer, {"puts": (write.PagePut(trashed.trash_path, b"# Gamma, raced\n"),)}
    )
    start = revision(served)

    with pytest.raises(recover_from_trash.RecoverError) as refused:
        recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert refused.value.code == "PATH_GUARD_CHANGED"
    assert commits_since(served, start) == 1, "only the competing commit may have committed"
    assert read.owned_bytes(served, trashed.trash_path) == b"# Gamma, raced\n"
    assert not read.page_exists(served, GAMMA)
    assert store_rows(
        served, "SELECT 1 FROM store_binaries WHERE path = ?", trashed.trash_meta_path
    ) != [], "the sidecar's record stays with the entry it describes"


def test_a_recovery_onto_a_page_that_now_exists_refuses_and_keeps_both(served):
    """A recovery that overwrites the page that took the trashed page's place."""
    store_gamma(served)
    trashed = delete_file.delete_file(served, path=GAMMA, confirm=True)
    store_gamma(served)
    start = revision(served)

    with pytest.raises(recover_from_trash.RecoverError) as refused:
        recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert refused.value.code == "DEST_EXISTS"
    assert revision(served) == start
    assert read.page_exists(served, trashed.trash_path)


def test_a_recovery_to_a_path_the_store_does_not_own_refuses_in_validation_and_a_held_path_works(
    served,
):
    """A recovery that validates a destination outside the store, so a caller plans on a recovery
    that its commit then refuses, or a refusal whose named action does not recover the page."""
    store_gamma(served)
    trashed = delete_file.delete_file(served, path=GAMMA, confirm=True)
    start = revision(served)

    for validate_only in (True, False):
        with pytest.raises(OpError) as refused:
            recover_from_trash.recover_from_trash(
                served,
                trash_path=trashed.trash_path,
                restore_path="Inbox/Gamma.md",
                validate_only=validate_only,
            )
        assert refused.value.code == availability.PATH_UNOWNED, validate_only
        assert "Inbox/Gamma.md" in refused.value.message

    assert revision(served) == start
    assert read.page_exists(served, trashed.trash_path)
    assert not (served / "Inbox/Gamma.md").exists()
    # The action the refusal names: a destination that the store holds.
    recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path, restore_path=GAMMA)
    assert read.owned_bytes(served, GAMMA) == GAMMA_TEXT.encode()


HARBOUR = "Knowledge Base/Projects/Harbour"
#: The folder size of the folder-trash cases; the latency drill sets it to 200.
FOLDER_PAGES = int(os.environ.get("EVERMATTER_LIFECYCLE_DRILL_PAGES", "40"))


def store_folder(root, pages, folder=HARBOUR, related=False):
    """A folder of stored pages with no files, each linking to the first one inside the folder.

    With ``related``, each page after the first also authors a typed relation to the first."""
    paths = [f"{folder}/Log {n:03d}.md" for n in range(pages)]
    vault_module.batch_atomic_write(
        [
            planned(
                root,
                path,
                f"---\ntitle: Log {n:03d}\ntype: note\n---\n# Log {n:03d}\n\n"
                f"Tide reading {n}, after [[Log 000]].\n"
                + ("\n## Relations\n- relates_to [[Log 000]]\n" if related and n else ""),
                create_only=True,
            )
            for n, path in enumerate(paths)
        ],
        vault_root=root,
        post_commit_fanout=False,
    )
    return paths


def store_outside_linker(root):
    """A stored page outside the folder that links to one page in it."""
    vault_module.batch_atomic_write(
        [planned(root, EPSILON, EPSILON_TEXT.replace("[[Gamma]]", "[[Log 001]]"), create_only=True)],
        vault_root=root,
        post_commit_fanout=False,
    )


def folder_rows(root, folder):
    """Every derived row of the folder's pages, by the column that names the page in each table."""
    below = f"{folder}/%"
    return {
        table: Counter(store_rows(root, f"SELECT * FROM {table} WHERE {column} LIKE ?", below))
        for table, column in (("pages", "path"), ("graph_edges", "source_path"), ("identities", "path"))
    }


def test_a_folder_trash_moves_every_page_under_one_trash_folder_once_its_outside_link_is_waived(
    served,
):
    """A folder trash that counts a link between its own pages, misses the link from outside it,
    leaves a page or its rows at the old paths, or writes Markdown."""
    pages = store_folder(served, FOLDER_PAGES)
    store_outside_linker(served)
    before = tree(served)
    start = revision(served)

    with pytest.raises(delete_directory.DeleteDirectoryError) as refused:
        delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    assert refused.value.code == "INBOUND_LINKS"
    assert "1 external inbound" in refused.value.reason
    assert f"{EPSILON}:" in refused.value.reason and "Log 001.md" in refused.value.reason
    assert revision(served) == start and tree(served) == before

    result = delete_directory.delete_directory(
        served, path=HARBOUR, confirm=True, recursive=True, force_orphan=True
    )

    assert (result.file_count, result.inbound_link_count) == (len(pages), 1)
    trashed = [f"{result.trash_path}/{page[len(HARBOUR) + 1:]}" for page in pages]
    with read.snapshot(served) as view:
        assert view.held_pages(trashed) == frozenset(trashed)
        assert view.held_pages(pages) == frozenset()
    assert folder_rows(served, HARBOUR) == {
        "pages": Counter(), "graph_edges": Counter(), "identities": Counter()
    }
    assert new_files(before, served) == {result.trash_meta_path}, "the projector moves the pages"
    sidecar = json.loads((served / result.trash_meta_path).read_text(encoding="utf-8"))
    assert (sidecar["original_path"], sidecar["file_count_at_trash"]) == (HARBOUR, len(pages))
    assert result.index["components"], "the report names the row work that the commit did"


def test_a_trashed_folder_recovers_with_every_page_and_its_rows(served):
    """A folder round trip that loses a page or its rows, or leaves the sidecar's record for the
    importer to find as a file with no entry."""
    pages = store_folder(served, 5)
    rows_before = folder_rows(served, HARBOUR)

    trashed = delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    recovered = recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert (recovered.kind, recovered.restored_path) == ("directory", HARBOUR)
    with read.snapshot(served) as view:
        assert view.held_pages(pages) == frozenset(pages)
        assert next(view.pages(f"{trashed.trash_path}/"), None) is None
    assert folder_rows(served, HARBOUR) == rows_before
    assert store_rows(
        served, "SELECT 1 FROM store_binaries WHERE path = ?", trashed.trash_meta_path
    ) == []


def test_a_recovered_folder_brings_its_parts_back_when_a_later_step_stops(served, monkeypatch):
    """A folder that the store owns nothing in moves after the commit, also when the next step raises."""
    pages = store_folder(served, 2)
    part = f"{HARBOUR}/.parts/scan.bin"
    (served / part).parent.mkdir(parents=True)
    (served / part).write_bytes(b"one part of a scan")
    trashed = delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    assert not (served / part).exists()
    usual = writer_lease.log_active_mutation_phase

    def stop_once(phase, **fields):
        if phase != "canonical_files_committed":
            return usual(phase, **fields)
        monkeypatch.setattr(writer_lease, "log_active_mutation_phase", usual)
        raise OSError("commit log unavailable")

    monkeypatch.setattr(writer_lease, "log_active_mutation_phase", stop_once)
    with pytest.raises(OSError, match="commit log unavailable"):
        recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    with read.snapshot(served) as view:
        assert view.held_pages(pages) == frozenset(pages)
    assert (served / part).read_bytes() == b"one part of a scan"


def test_a_restricted_caller_is_refused_a_recovery_of_a_trashed_page_as_of_an_absent_entry(served):
    """A caller with no writable scope gets one refusal for a trashed page, whether or not the entry exists.

    File mode gives this caller the same answer; this case pins the two modes together."""
    store_gamma(served)
    govern(served, GAMMA)
    trashed = delete_file.delete_file(served, path=GAMMA, confirm=True)
    before, start = tree(served), revision(served)
    absent = trashed.trash_path.replace("Gamma", "Absent")

    answers = []
    with request_scope(most_restrictive_principal(surface="rest")):
        for path in (trashed.trash_path, absent):
            with pytest.raises(recover_from_trash.RecoverError) as refused:
                recover_from_trash.recover_from_trash(served, trash_path=path)
            answers.append(refused.value.as_dict())

    assert answers == [{"code": "WRITE_REFUSED", "reason": "target is unavailable"}] * 2
    assert revision(served) == start and tree(served) == before
    assert read.page_exists(served, trashed.trash_path) and not read.page_exists(served, GAMMA)


def test_a_restricted_caller_is_refused_a_recovery_of_a_trashed_folder(served):
    """A caller with no writable scope cannot restore a governed folder from the trash.

    The folder's own entry is admitted before any page below it is counted."""
    pages = store_folder(served, 3)
    govern(served, f"{HARBOUR}/**")
    trashed = delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    before, start = tree(served), revision(served)

    with request_scope(most_restrictive_principal(surface="rest")):
        with pytest.raises(recover_from_trash.RecoverError) as refused:
            recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert refused.value.as_dict() == {"code": "WRITE_REFUSED", "reason": "target is unavailable"}
    assert revision(served) == start and tree(served) == before
    with read.snapshot(served) as view:
        assert view.held_pages(pages) == frozenset()


def test_a_projected_folder_trash_and_its_recovery_need_nothing_from_the_importer(served, writer):
    """A folder trash or recovery whose projection the importer then reads as outside renames,
    deletes or edits, or that leaves a page's file in the trash."""
    pages = store_folder(served, 5)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    sweeping = importer.Importer(served, run=lambda work: work(writer))
    projecting.run_pass()

    trashed = delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    projecting.run_pass()
    swept_after_trash = sweeping.sweep()
    in_trash = [f"{trashed.trash_path}/{page[len(HARBOUR) + 1:]}" for page in pages]
    assert not any((served / page).exists() for page in pages)
    assert all((served / page).read_bytes() == read.owned_bytes(served, page) for page in in_trash)

    recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)
    projecting.run_pass()
    swept_after_recovery = sweeping.sweep()

    assert all((served / page).read_bytes() == read.owned_bytes(served, page) for page in pages)
    assert not any((served / page).exists() for page in in_trash)
    assert not (served / trashed.trash_meta_path).exists()
    for swept in (swept_after_trash, swept_after_recovery):
        assert (swept.imported, swept.moved, swept.removed, swept.held) == ([], {}, [], [])


def test_a_folder_trash_where_a_page_changed_after_the_check_refuses_and_commits_nothing(
    served, writer, monkeypatch
):
    """A folder trash that half-applies, or that trashes bytes nobody read, when one page loses a
    race against an edit."""
    pages = store_folder(served, 3)
    race_after_check(monkeypatch, writer, {"puts": (write.PagePut(pages[1], b"# Log, raced\n"),)})
    before = tree(served)
    start = revision(served)

    with pytest.raises(delete_directory.DeleteDirectoryError) as refused:
        delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)

    assert refused.value.code == "PATH_GUARD_CHANGED"
    assert commits_since(served, start) == 1, "only the competing commit may have committed"
    with read.snapshot(served) as view:
        assert view.held_pages(pages) == frozenset(pages)
    assert tree(served) == before, "the refused commit must roll back the sidecar it published"


def test_a_folder_above_the_trash_cap_refuses_and_commits_nothing(served, monkeypatch):
    """A folder trash whose single commit grows without a bound."""
    monkeypatch.setattr(delete_directory, "DIRECTORY_TRANSITION_LIMIT", 3)
    store_folder(served, 4)
    start = revision(served)

    with pytest.raises(delete_directory.DeleteDirectoryError) as refused:
        delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)

    assert refused.value.code == "PATH_GUARD_LIMIT"
    assert revision(served) == start


OVERLAY_BYTES = b"profiles: {}\n"


def test_an_overlay_file_trashed_and_recovered_re_derives_the_registry_each_way(served, writer):
    """A trash of a schema overlay file that the store refuses as a change of kind, or one that
    leaves the derived rows on the old registry: the overlay is a page and its trash entry a
    binary, so the trash deletes one and creates the other, and a recovery does the reverse."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "profiles", puts=(write.PagePut(PROFILES, OVERLAY_BYTES),)
        ),
    )
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    settle_to_the_end(served, writer)
    assert mode.status(served)["registry"] == rederive.CURRENT

    trashed = delete_file.delete_file(served, path=PROFILES, confirm=True)

    assert not read.page_exists(served, PROFILES)
    assert mode.status(served)["registry"] == rederive.REBUILDING
    projecting.run_pass()
    assert not (served / PROFILES).exists()
    assert (served / trashed.trash_path).read_bytes() == OVERLAY_BYTES
    with read.snapshot(served) as view:
        assert view.binary(trashed.trash_path) is not None
    settle_to_the_end(served, writer)
    assert mode.status(served)["registry"] == rederive.CURRENT

    recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert read.owned_bytes(served, PROFILES) == OVERLAY_BYTES
    assert mode.status(served)["registry"] == rederive.REBUILDING
    projecting.run_pass()
    assert (served / PROFILES).read_bytes() == OVERLAY_BYTES
    assert not (served / trashed.trash_path).exists()
    with read.snapshot(served) as view:
        assert view.binary(trashed.trash_path) is None
    settle_to_the_end(served, writer)
    assert mode.status(served)["registry"] == rederive.CURRENT


def test_a_schema_overlay_file_that_is_not_text_comes_back_from_the_trash_byte_for_byte(served, writer):
    """A trash of an overlay file that holds image bytes whose recovery then refuses, so the file
    is gone for good, or restores bytes that differ from the ones trashed."""
    logo = "Knowledge Base/_Schema/assets/logo.png"
    image = b"\x89PNG\r\n\x1a\n\x00\xff\xfe not utf-8"
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "logo", puts=(write.PagePut(logo, image),)),
    )
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()

    trashed = delete_file.delete_file(served, path=logo, confirm=True)
    projecting.run_pass()
    assert (served / trashed.trash_path).read_bytes() == image

    recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)
    projecting.run_pass()

    assert read.owned_bytes(served, logo) == image
    assert (served / logo).read_bytes() == image
    assert not (served / trashed.trash_path).exists()


@pytest.mark.parametrize(
    "reserved",
    ["Knowledge Base/_compiled/history.json", "Knowledge Base/_sources/custody/item.json"],
)
def test_a_trash_of_a_reserved_file_that_is_not_markdown_refuses_as_file_mode_does(
    served, writer, reserved
):
    """A trash of a subsystem's file that the store holds as a page, which the overlay's page-to-binary
    form carries to the trash although file mode refuses it as reserved."""
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "reserved", puts=(write.PagePut(reserved, b"{}\n"),)),
    )
    before, start = tree(served), revision(served)

    with pytest.raises(delete_file.DeleteFileError) as refused:
        delete_file.delete_file(served, path=reserved, confirm=True)

    assert refused.value.code == "RESERVED_PATH"
    assert revision(served) == start and tree(served) == before
    assert read.owned_bytes(served, reserved) == b"{}\n"


def adopting(root, writer):
    """The importer's sweep, which adopts a file that a person put in the store's folders."""
    return importer.Importer(root, run=lambda work: work(writer))


def test_a_move_out_of_the_store_refuses_and_a_copy_then_a_trash_puts_the_file_outside(served, writer):
    """A move of a stored page to a path outside the Knowledge Base that reports the page moved while
    nothing created its file, or advice that leaves the page stored and the sweep holding a delete."""
    store_gamma(served)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    before, start = tree(served), revision(served)

    with pytest.raises(OpError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path="Inbox/Gamma.md")

    assert refused.value.code == availability.PATH_UNOWNED
    assert GAMMA in refused.value.message and "Inbox/Gamma.md" in refused.value.message
    assert revision(served) == start and tree(served) == before
    # The action the refusal names: copy the file, then trash the stored page.
    (served / "Inbox").mkdir()
    shutil.copy2(served / GAMMA, served / "Inbox/Gamma.md")
    delete_file.delete_file(served, path=GAMMA, confirm=True)
    projecting.run_pass()
    swept = adopting(served, writer).sweep()
    assert (swept.imported, swept.moved, swept.removed, swept.held) == ([], {}, [], [])
    assert not read.page_exists(served, GAMMA)
    assert (served / "Inbox/Gamma.md").read_bytes() == GAMMA_TEXT.encode()


def test_a_move_into_the_store_refuses_and_a_file_move_on_disk_is_adopted_by_the_sweep(served, writer):
    """A move of a file from outside the Knowledge Base into it that the store has no record of, or
    advice to move the file that the sweep does not then adopt."""
    outside = served / "Inbox/Loose.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("# Loose\n", encoding="utf-8")
    inside = "Knowledge Base/Notes/Loose.md"
    before, start = tree(served), revision(served)

    with pytest.raises(OpError) as refused:
        move_file.move_file(served, old_path="Inbox/Loose.md", new_path=inside)

    assert refused.value.code == availability.PATH_UNOWNED
    assert "Inbox/Loose.md" in refused.value.message
    assert revision(served) == start and tree(served) == before
    # The action the refusal names: move the file yourself; the sweep adopts it.
    (served / inside).parent.mkdir(parents=True, exist_ok=True)
    os.replace(outside, served / inside)
    adopting(served, writer).sweep()
    assert read.owned_bytes(served, inside) == b"# Loose\n"


def test_a_trash_of_a_file_outside_the_store_refuses_and_works_once_the_sweep_has_adopted_it(
    served, writer
):
    """A trash of a file that the store does not own that moves it to a trash entry with no record
    of what it was, or advice that does not make the file trashable."""
    outside = served / "Inbox/Loose.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("# Loose\n", encoding="utf-8")
    inside = "Knowledge Base/Notes/Loose.md"
    before, start = tree(served), revision(served)

    with pytest.raises(OpError) as refused:
        delete_file.delete_file(served, path="Inbox/Loose.md", confirm=True)

    assert refused.value.code == availability.PATH_UNOWNED
    assert "Inbox/Loose.md" in refused.value.message
    assert revision(served) == start and tree(served) == before
    # The action the refusal names: put the file where the store holds it, then trash it.
    (served / inside).parent.mkdir(parents=True, exist_ok=True)
    os.replace(outside, served / inside)
    adopting(served, writer).sweep()
    trashed = delete_file.delete_file(served, path=inside, confirm=True)
    assert not read.page_exists(served, inside)
    assert read.owned_bytes(served, trashed.trash_path) == b"# Loose\n"


def test_a_move_into_a_reserved_folder_refuses_as_reserved_before_the_store_judges_who_holds_it(served):
    """A move into a subsystem's folder inside the Knowledge Base that the store reports as a path
    it does not hold, when file mode refuses it as reserved and names no way to place it there."""
    store_gamma(served)
    before, start = tree(served), revision(served)

    with pytest.raises(move_file.MoveFileError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path="Knowledge Base/_governance/Gamma.md")

    assert refused.value.code == "RESERVED_PATH"
    assert revision(served) == start and tree(served) == before


@pytest.mark.parametrize(
    "restore",
    ["Knowledge Base/Notes/profiles.yaml", "Knowledge Base/_Schema/traversal-profiles-renamed.yaml"],
    ids=["to a binary path", "inside the overlay folder"],
)
def test_a_move_of_a_schema_overlay_file_refuses_and_a_trash_then_a_recovery_carries_it(
    served, writer, restore
):
    """A move of a schema overlay file that reports the file moved while the store keeps the page at
    the old path, or advice that does not carry the file's bytes to the new path."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "profiles", puts=(write.PagePut(PROFILES, OVERLAY_BYTES),)
        ),
    )
    start = revision(served)

    with pytest.raises(OpError) as refused:
        move_file.move_file(served, old_path=PROFILES, new_path=restore)

    assert refused.value.code == availability.KIND_CHANGE
    assert PROFILES in refused.value.message
    assert revision(served) == start
    assert read.owned_bytes(served, PROFILES) == OVERLAY_BYTES
    # The action the refusal names: trash the file, then recover the entry to the new path.
    trashed = delete_file.delete_file(served, path=PROFILES, confirm=True)
    recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path, restore_path=restore)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    assert not read.page_exists(served, PROFILES)
    assert (served / restore).read_bytes() == OVERLAY_BYTES


def test_a_move_of_a_markdown_page_to_a_name_the_store_holds_as_a_binary_refuses_and_a_markdown_name_works(
    served,
):
    """A move of a page to a file name that would leave its bytes on disk while the store keeps no
    page there, or advice that names a destination the move still refuses."""
    store_gamma(served)
    plain = "Knowledge Base/Notes/Gamma.txt"

    with pytest.raises(OpError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path=plain)

    assert refused.value.code == availability.KIND_CHANGE
    assert GAMMA in refused.value.message and plain in refused.value.message
    # The action the refusal names: a Markdown name.
    move_file.move_file(served, old_path=GAMMA, new_path="Knowledge Base/Notes/Gamma Text.md")
    assert read.page_exists(served, "Knowledge Base/Notes/Gamma Text.md")


def test_a_folder_trash_of_a_reserved_folder_refuses_as_file_mode_does(served, writer):
    """A folder trash that moves a subsystem's pages to the trash because every one of them is
    Markdown, where file mode refuses the folder as reserved."""
    page = "Knowledge Base/_compiled/Summary.md"
    write.commit(
        writer, write.StoreChange(write.Origin.GOVERNED, "reserved", puts=(write.PagePut(page, b"# S\n"),))
    )
    before, start = tree(served), revision(served)

    with pytest.raises(delete_directory.DeleteDirectoryError) as refused:
        delete_directory.delete_directory(
            served, path="Knowledge Base/_compiled", confirm=True, recursive=True
        )

    assert refused.value.code == "RESERVED_PATH"
    assert revision(served) == start and tree(served) == before
    assert read.page_exists(served, page)


def test_a_folder_trash_that_holds_an_overlay_file_refuses_before_its_commit_and_works_after_the_file_goes(
    served, writer
):
    """A folder trash that passes its preflight with a schema overlay file below it and refuses at the
    commit with no action, or a named action that leaves the folder still refused."""
    folder = "Knowledge Base/_Schema/extras"
    overlay, note = f"{folder}/extra.yaml", f"{folder}/Extra.md"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "extras",
            puts=(write.PagePut(overlay, OVERLAY_BYTES), write.PagePut(note, b"# Extra\n")),
        ),
    )
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    before, start = tree(served), revision(served)

    with pytest.raises(OpError) as refused:
        delete_directory.delete_directory(served, path=folder, confirm=True, recursive=True)

    assert refused.value.code == availability.KIND_CHANGE
    assert overlay in refused.value.message
    assert revision(served) == start and tree(served) == before
    delete_file.delete_file(served, path=overlay, confirm=True)  # the action the refusal names
    projecting.run_pass()
    delete_directory.delete_directory(served, path=folder, confirm=True, recursive=True)
    assert not read.page_exists(served, note)


def a_file_below_the_folder(root, name="Draft.md"):
    """A Markdown file on disk below the folder that the store holds no page for."""
    draft = root / HARBOUR / name
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("# Draft\n\nNot imported yet.\n", encoding="utf-8")
    return f"{HARBOUR}/{name}"


def refused_folder_trash(root):
    """The refusal of a folder trash, with the vault shown unchanged by it."""
    before, start = tree(root), revision(root)
    with pytest.raises(OpError) as refused:
        delete_directory.delete_directory(root, path=HARBOUR, confirm=True, recursive=True)
    assert revision(root) == start and tree(root) == before
    return refused.value


def test_a_folder_trash_names_an_unimported_note_and_goes_through_after_the_import_sweep(served, writer):
    """A folder trash that moves the pages and leaves behind a note that nothing has imported,
    while it reports the folder trashed, or a refusal whose named action does not clear it."""
    store_folder(served, 2)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    draft = a_file_below_the_folder(served)

    refused = refused_folder_trash(served)

    assert refused.code == availability.FOLDER_UNSETTLED
    assert draft in refused.message
    adopting(served, writer).sweep()  # the action the refusal names
    trashed = delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    assert not read.page_exists(served, draft)
    assert read.page_exists(served, f"{trashed.trash_path}/Draft.md")


def test_a_folder_trash_names_a_held_file_and_goes_through_once_the_owner_resolves_it(served, writer):
    """A refusal that tells the owner to wait for an import sweep for a file that waits on the
    owner's decision: the sweep never clears a held item, a resolution does."""
    pages = store_folder(served, 2)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    (served / pages[0]).write_text("# Edited by hand\n", encoding="utf-8")
    write.commit(
        writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(pages[0]),))
    )
    assert projecting.run_pass().held == 1

    refused = refused_folder_trash(served)

    assert refused.code == availability.FOLDER_UNSETTLED
    assert pages[0] in refused.message
    adopting(served, writer).sweep()
    assert pages[0] in refused_folder_trash(served).message, "a sweep must not clear a held item"
    (item,) = held.list_held(served)
    held.resolve_held(  # the action the refusal names
        served, pages[0], held.KEEP_STORE, why="the owner's decision", seen=item.item_version, writer=writer
    )
    projecting.run_pass()
    delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    assert not read.page_exists(served, pages[1])


def test_a_folder_trash_names_a_page_file_that_the_projector_has_not_yet_deleted(served, writer):
    """A refusal that calls a stored page's old file an unimported note, when the projector's queued
    delete will remove it and the importer must not adopt it."""
    pages = store_folder(served, 2)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()
    write.commit(
        writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(pages[0]),))
    )

    refused = refused_folder_trash(served)

    assert refused.code == availability.FOLDER_UNSETTLED
    assert pages[0] in refused.message
    projecting.run_pass()  # the action the refusal names
    delete_directory.delete_directory(served, path=HARBOUR, confirm=True, recursive=True)
    assert not read.page_exists(served, pages[1])


def test_a_restricted_caller_is_told_of_no_file_name_when_a_folder_trash_leaves_one_behind(served):
    """A refusal that names an unimported file to a caller who may not read it."""
    store_folder(served, 2)
    a_file_below_the_folder(served)

    with request_scope(most_restrictive_principal(surface="rest")):
        refused = refused_folder_trash(served)

    assert refused.code == availability.FOLDER_UNSETTLED
    assert "Draft" not in refused.message and "Draft" not in refused.remediation


def test_the_rows_of_a_folder_trash_equal_a_cold_derivation_from_the_files(served, tmp_path):
    """Rows that a folder trash commits and that differ from what file mode derives from the same
    vault: an edge into the old folder, or a search row left at an old path."""
    store_folder(served, 5)
    store_outside_linker(served)
    delete_directory.delete_directory(
        served, path=HARBOUR, confirm=True, recursive=True, force_orphan=True
    )

    assert differences_from_a_cold_build(served, tmp_path) == []


@pytest.mark.parametrize("trashed", ["page", "folder"])
def test_the_rows_of_a_recovery_equal_a_cold_derivation_from_the_files(served, tmp_path, trashed):
    """Rows that a store recovery commits and that differ from what file mode derives from the same
    vault: a linking page's edge left unresolved, or a row still at the trash path."""
    if trashed == "page":
        store_gamma(served)
        store_delta(served)
        trash = delete_file.delete_file(served, path=GAMMA, confirm=True, force_orphan=True)
    else:
        store_folder(served, 5)
        store_outside_linker(served)
        trash = delete_directory.delete_directory(
            served, path=HARBOUR, confirm=True, recursive=True, force_orphan=True
        )
    recover_from_trash.recover_from_trash(served, trash_path=trash.trash_path)

    assert differences_from_a_cold_build(served, tmp_path) == []


def test_a_folder_trashs_store_reads_do_not_grow_with_its_pages(served, monkeypatch):
    """A folder trash that opens a store snapshot per page: its cost grows with the folder, and its
    reads may mix revisions in one plan."""
    opened = []
    real = connection.store_reader

    def counting(*arguments, **keywords):
        opened.append(1)
        return real(*arguments, **keywords)

    def reads_for_one_trash(folder, pages):
        store_folder(served, pages, folder=folder)
        opened.clear()
        with monkeypatch.context() as patched:
            patched.setattr(connection, "store_reader", counting)
            result = delete_directory.delete_directory(
                served, path=folder, confirm=True, recursive=True
            )
        assert result.file_count == pages
        return len(opened)

    few = reads_for_one_trash("Knowledge Base/Projects/Few", 2)
    many = reads_for_one_trash("Knowledge Base/Projects/Many", 30)

    assert few == many


def test_a_folder_recoverys_store_reads_do_not_grow_with_its_pages(served, monkeypatch):
    """A folder recovery that resolves each derived page's note type through its own store reader:
    its cost grows with the folder, and each page's type may read another revision of the registry."""
    opened = []
    real = connection.store_reader

    def counting(*arguments, **keywords):
        opened.append(1)
        return real(*arguments, **keywords)

    def reads_for_one_recovery(folder, pages):
        store_folder(served, pages, folder=folder)
        trashed = delete_directory.delete_directory(
            served, path=folder, confirm=True, recursive=True
        )
        opened.clear()
        with monkeypatch.context() as patched:
            patched.setattr(connection, "store_reader", counting)
            recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)
        return len(opened)

    few = reads_for_one_recovery("Knowledge Base/Projects/Few", 2)
    many = reads_for_one_recovery("Knowledge Base/Projects/Many", 30)

    assert few == many


@pytest.mark.parametrize("mode", ["file", "store"])
def test_a_folder_recovery_judges_the_links_between_its_pages_the_same_in_both_modes(
    request, monkeypatch, mode
):
    """A folder recovery on a governed vault resolves each recovered page's relation to a sibling that the
    same recovery restores, in store mode as in file mode (the siblings hold deletion tombstones as the
    pages are judged)."""
    root = request.getfixturevalue("vault" if mode == "file" else "served")
    pages = store_folder(root, 4, related=True)
    govern(root, f"{HARBOUR}/**")
    trashed = delete_directory.delete_directory(root, path=HARBOUR, confirm=True, recursive=True)
    judged = {}
    real = semantic_contract.writer_authored_facts

    def recording(page, corpus):
        facts = real(page, corpus)
        judged[page.path] = sorted(
            (fact.raw_target, fact.target_status, fact.resolved_target_path) for fact in facts
        )
        return facts

    monkeypatch.setattr(semantic_contract, "writer_authored_facts", recording)
    recover_from_trash.recover_from_trash(root, trash_path=trashed.trash_path)

    assert {path: judged[path] for path in pages} == {
        path: [] if path == pages[0] else [("Log 000", "resolved", pages[0])] for path in pages
    }


def test_a_folder_recoverys_whole_corpus_rebuilds_do_not_grow_with_its_pages(served, monkeypatch):
    """A folder recovery that rebuilds the corpus's link resolver or its identity census for each page it
    judges: its cost grows with the square of the folder, 235 ms a page at 4096 pages."""
    resolvers = []
    censuses = []
    real_resolver = vault_module.WikilinkResolver.from_entries.__func__
    real_census = semantic_contract.StableIdentityCensus.__post_init__

    def counting_resolver(cls, *arguments, **keywords):
        resolvers.append(1)
        return real_resolver(cls, *arguments, **keywords)

    def counting_census(self):
        censuses.append(1)
        return real_census(self)

    def rebuilds_for_one_recovery(folder, pages):
        store_folder(served, pages, folder=folder)
        trashed = delete_directory.delete_directory(
            served, path=folder, confirm=True, recursive=True
        )
        resolvers.clear()
        censuses.clear()
        with monkeypatch.context() as patched:
            patched.setattr(
                vault_module.WikilinkResolver, "from_entries", classmethod(counting_resolver)
            )
            patched.setattr(semantic_contract.StableIdentityCensus, "__post_init__", counting_census)
            recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)
        return len(resolvers), len(censuses)

    few = rebuilds_for_one_recovery("Knowledge Base/Projects/Few", 2)
    many = rebuilds_for_one_recovery("Knowledge Base/Projects/Many", 30)

    assert few == many


def test_the_owner_judges_links_over_the_whole_corpus_in_a_bound_store_and_a_restricted_writer_does_not(served):
    """A bound store hands every caller a release filter, the owner's too, so link resolution took the
    restricted branch for the owner (a resolver built over the filtered corpus for each page it judged)
    where file mode takes the owner's: `writer_link_visibility` is `None` for the owner. A caller that no
    surface bound is the fail-closed floor, not the owner, so its links resolve over visible pages only."""
    assert vault_module.writer_link_visibility(served) is None  # the fixture binds the owner for the test
    # `None` lifts that owner, as a call that no surface bound.
    for restricted in (None, most_restrictive_principal(surface="rest")):
        with request_scope(restricted):
            assert vault_module.writer_link_visibility(served) is not None


def test_an_owner_rename_of_a_withheld_page_writes_its_new_name_into_no_page_a_restricted_reader_reads(served):
    """A rename's link repair that writes a withheld page's new name into a linking page that the external audience
    reads in full, so that audience learns what the owner renamed the page to."""
    # Imported here: the readers suite imports this module through the served and binary-writer suites.
    from test_vault_store_readers import EXTERNAL, restrict_external

    restrict_external(served, 'paths: ["Notes/Hidden/**"]')
    secret = "Knowledge Base/Notes/Hidden/Gamma.md"
    renamed = "Knowledge Base/Notes/Hidden/Harbour Plan.md"
    hidden_linker = "Knowledge Base/Notes/Hidden/Ledger.md"
    vault_module.batch_atomic_write([
        planned(served, secret, GAMMA_TEXT, create_only=True),
        planned(served, DELTA, DELTA_TEXT, create_only=True),
        planned(served, hidden_linker, "---\ntitle: Ledger\ntype: note\n---\n# Ledger\n\nSee [[Gamma]].\n",
                create_only=True),
    ], vault_root=served, post_commit_fanout=False)

    with library_scope():
        move_file.move_file(served, old_path=secret, new_path=renamed)

    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    shown = [path for (path,) in store_rows(served, "SELECT path FROM store_pages ORDER BY path")
             if path.endswith(".md") and not path.startswith("Knowledge Base/Notes/Hidden/")]
    assert DELTA in shown
    with request_scope(EXTERNAL):
        external = {path: invoke_command(read_memory, served, path=path, include_raw=True) for path in shown}
    # The page keeps the old name. No page that the audience may see answers it, so the exact text is not served.
    assert read.owned_bytes(served, DELTA) == DELTA_TEXT.encode()
    assert "content" not in external[DELTA] and "[unavailable]" in external[DELTA]["body"]
    assert not [path for path, answer in external.items() if "Harbour Plan" in json.dumps(answer)]
    # The owner keeps the link to the renamed page: the old name resolves through the page's lineage.
    assert store_rows(
        served, "SELECT DISTINCT source_path FROM graph_edges WHERE dst_page_key = ? ORDER BY 1", f"file:{renamed}",
    ) == [(DELTA,), (hidden_linker,)]
    # A linking page that only readers of the renamed page read still gets the new name.
    assert b"[[Harbour Plan]]" in read.owned_bytes(served, hidden_linker)


def test_a_move_that_makes_a_visible_page_withheld_writes_its_new_name_into_no_page_a_restricted_reader_reads(served):
    """A rename whose fields withhold the moved page: the repair judges the frontmatter the move writes,
    so a page the external audience reads keeps the old link rather than learning the new name."""
    from test_vault_store_readers import EXTERNAL, restrict_external

    restrict_external(served, 'types: ["entity"]')
    visible = GAMMA
    renamed = "Knowledge Base/Entities/People/Harbour Plan.md"
    secret_linker = "Knowledge Base/Entities/People/Ledger.md"
    vault_module.batch_atomic_write([
        planned(served, visible, GAMMA_TEXT, create_only=True),
        planned(served, DELTA, DELTA_TEXT, create_only=True),
        planned(
            served,
            secret_linker,
            "---\ntitle: Ledger\ntype: entity\nentity_type: person\n---\n# Ledger\n\nSee [[Gamma]].\n",
            create_only=True,
        ),
    ], vault_root=served, post_commit_fanout=False)

    with library_scope():
        move_file.move_file(served, old_path=visible, new_path=renamed, fields={"type": "entity", "entity_type": "person"})

    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    shown = [path for (path,) in store_rows(served, "SELECT path FROM store_pages ORDER BY path")
             if path.endswith(".md") and path != secret_linker and path != renamed]
    assert DELTA in shown
    with request_scope(EXTERNAL):
        external = {path: invoke_command(read_memory, served, path=path, include_raw=True) for path in shown}
    # The page keeps the old name. No page that the audience may see answers it, so the exact text is not served.
    assert read.owned_bytes(served, DELTA) == DELTA_TEXT.encode()
    assert "content" not in external[DELTA] and "[unavailable]" in external[DELTA]["body"]
    assert not [path for path, answer in external.items() if "Harbour Plan" in json.dumps(answer)]
    # Delta kept the old link, which still resolves to the moved page through its lineage.
    assert store_rows(
        served, "SELECT DISTINCT source_path FROM graph_edges WHERE dst_page_key = ? ORDER BY 1", f"file:{renamed}",
    ) == [(secret_linker,), (DELTA,)]
    # A linking page withheld from the same readers still gets the new name.
    assert b"[[Harbour Plan]]" in read.owned_bytes(served, secret_linker)


def test_a_move_whose_moved_page_has_malformed_frontmatter_writes_its_new_name_into_no_page_a_restricted_reader_reads(
    served,
):
    """A rename whose moved page has unreadable frontmatter: the repair judged it as a page with no selector
    metadata, so a page the external audience reads would take the new name of a page that may be withheld.
    The move's lineage write refuses such a page today; the disclosure judgment fails closed on its own."""
    from test_vault_store_readers import restrict_external

    restrict_external(served, 'types: ["entity"]')
    renamed = "Knowledge Base/Notes/Harbour Plan.md"
    malformed = "---\ntitle: Gamma\ntype: entity\nentity_type: [person\n---\n# Gamma\n\nThe tide ledger.\n"
    vault_module.batch_atomic_write([
        planned(served, GAMMA, malformed, create_only=True),
        planned(served, DELTA, DELTA_TEXT, create_only=True),
    ], vault_root=served, post_commit_fanout=False)

    withholds = move_file._name_withholder(served, GAMMA, renamed, malformed)
    assert withholds is not None and withholds(DELTA, DELTA_TEXT)
    with library_scope(), pytest.raises(move_file.MoveFileError) as refused:
        move_file.move_file(served, old_path=GAMMA, new_path=renamed)
    assert refused.value.code == "INVALID_FRONTMATTER"
    assert read.owned_bytes(served, DELTA) == DELTA_TEXT.encode()


def test_a_move_of_a_binary_to_a_markdown_name_writes_its_new_name_into_no_page_a_restricted_reader_reads(served):
    """A rename of a file that is not Markdown to a Markdown name: the repair judged the destination as a page
    with no selector metadata, though its bytes become a page whose frontmatter may withhold it. The store
    refuses such a move today; the disclosure judgment fails closed on its own."""
    from test_vault_store_readers import restrict_external

    restrict_external(served, 'types: ["entity"]')
    store_delta(served)
    renamed = "Knowledge Base/Notes/Harbour Plan.md"

    withholds = move_file._name_withholder(served, DIAGRAM, renamed, None)
    assert withholds is not None and withholds(DELTA, DELTA_TEXT)
    with library_scope(), pytest.raises(OpError) as refused:
        move_file.move_file(served, old_path=DIAGRAM, new_path=renamed)
    assert refused.value.code == availability.KIND_CHANGE
    assert read.owned_bytes(served, DELTA) == DELTA_TEXT.encode()
