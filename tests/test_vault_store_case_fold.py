"""Store paths fold case: the store holds one spelling of each case key, whatever the filesystem.

OpenSpec make-vault-store-canonical task 10.1 (D15 step 1). The vault is the migration suite's generated
vault, moved into store mode by ``store-mode migrate``. A governed commit refuses a case twin of a path it
newly occupies; an outside edit imports where the person put it; a store that already holds twins stays usable.
The cost test reads the check's own queries on keyed tables of two sizes.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import sqlite3
import sys
from collections import Counter
import unicodedata
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_folder_portability import SPLITS, askable
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    DIAGRAM,
    DIAGRAM_BYTES,
    store_mode,
    vault,
)
from test_vault_store_read_write import put, rows, stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    create_file,
    delete_directory,
    delete_file,
    doctor,
    move_file,
    path_variants,
    preserve,
    recover_from_trash,
    save_state_notes,
    save_state_typed,
    source_taxonomy,
    vocabulary_resolution,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.create_file import CreateFileError
from evermatter.governance.principal import RequestPrincipal, request_scope
from evermatter.vault_portability import PortabilityError, case_twins, check_path_collisions
from evermatter.vault_store import (
    case_check,
    held,
    importer,
    mode,
    name_advice,
    path_keys,
    projector,
    read,
    write,
)

pytestmark = pytest.mark.timeout(300)  # each test first moves a vault into the store, which is slow on Windows

NOTES = "Knowledge Base/Notes"
SPLIT_UPPER, SPLIT_LOWER = f"{NOTES}/Garden/a.md", f"{NOTES}/garden/b.md"
PAIR_UPPER, PAIR_LOWER = f"{NOTES}/X.md", f"{NOTES}/x.md"
BODY = b"---\ntitle: Seed\ntype: note\n---\n# Seed\n\nA page for the case checks.\n"


def sha(body):
    return hashlib.sha256(body).hexdigest()


def revision(root):
    return read.current_revision(root)


def _volume_folds_case(directory: Path) -> bool:
    probe = directory / "Probe-Case"
    probe.write_bytes(b"")
    try:
        return (directory / "probe-case").exists()
    finally:
        probe.unlink()


def needs_two_spellings(directory: Path) -> None:
    """Skip where the volume folds case: it cannot hold two spellings of one name, so making them raises."""
    if _volume_folds_case(directory):
        pytest.skip("this volume folds case, so it cannot hold two spellings of one name")


def refused(store_writer, change):
    with pytest.raises(OpError) as error:
        write.commit(store_writer, change)
    assert error.value.code == case_check.COLLISION
    return str(error.value)


def seed_twins(root):
    """Store the twins that an older build could have written, and drop every key as that build left it.

    An outside-editor commit adds no check, so it writes the pairs that a governed commit refuses; the keys go
    afterwards, as a build without the key table leaves its pages.
    """
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "twins an older build wrote",
            puts=tuple(write.PagePut(rel, BODY) for rel in (PAIR_UPPER, PAIR_LOWER, SPLIT_UPPER, SPLIT_LOWER)),
        ))
        with handle.transaction() as tx:
            tx.execute("DELETE FROM store_path_keys")
            tx.execute("DELETE FROM store_meta WHERE key = ?", (path_keys.META_FOLD,))


# -- the commit -------------------------------------------------------------------------------------


def test_a_governed_create_beside_a_page_that_differs_by_case_is_refused(stored, writer):  # noqa: F811
    """A store that holds `Alpha.md` and `alpha.md` as two pages, which one folding volume would merge."""
    twin = ALPHA.replace("Alpha", "alpha")
    before = revision(stored)

    message = refused(writer, put(twin, b"# Twin\n"))

    assert twin in message and ALPHA in message and "Choose another name" in message
    assert revision(stored) == before
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", twin) == []


def test_a_governed_create_in_a_folder_that_differs_by_case_is_refused(stored, writer):  # noqa: F811
    """A store that splits a folder across two spellings, by a page or by a binary, which one volume merges."""
    folder = NOTES.replace("Notes", "notes")
    binary = write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(f"{folder}/chart.png", sha(b"x"), 1),)
    )
    before = revision(stored)

    for change in (put(f"{folder}/Gamma.md", b"# Gamma\n"), binary):
        assert f"Use `{NOTES}/`" in refused(writer, change)

    assert revision(stored) == before
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{folder}/*") == [(0,)]


def test_two_new_paths_of_one_commit_that_twin_each_other_are_refused(stored, writer):  # noqa: F811
    files = write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(PAIR_UPPER, BODY), write.PagePut(PAIR_LOWER, BODY)),
    )
    folders = write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(write.PagePut(f"{NOTES}/New/n.md", BODY), write.PagePut(f"{NOTES}/new/m.md", BODY)),
    )

    for change in (files, folders):
        refused(writer, change)

    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ? OR path GLOB ?", f"{NOTES}/[Xx].md", f"{NOTES}/[Nn]ew/*") == [(0,)]


def test_a_commit_that_moves_one_page_of_each_spelling_of_a_split_folder_is_refused(stored, writer):  # noqa: F811
    """A pair that the moves copy but do not leave: the old split stays and the commit adds another."""
    held = (f"{NOTES}/Garden/a.md", f"{NOTES}/Garden/c.md", f"{NOTES}/garden/b.md", f"{NOTES}/garden/d.md")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))

    message = refused(writer, write.StoreChange(write.Origin.GOVERNED, "t", moves=(
        write.PageMove(held[0], f"{NOTES}/Moved/Garden/a.md"), write.PageMove(held[2], f"{NOTES}/Moved/garden/b.md"),
    )))

    assert f"`{NOTES}/Moved/Garden/`" in message and f"`{NOTES}/Moved/garden/`" in message


def test_a_case_only_rename_of_a_page_and_of_a_folder_succeed_in_one_commit_each(stored, writer):  # noqa: F811
    """A check that reads the rows before the commit's own statements would refuse the rename of a name to itself."""
    page = f"{NOTES}/alpha.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "rename", moves=(write.PageMove(ALPHA, page),)))
    held = [path for (path,) in rows(stored, "SELECT path FROM store_pages WHERE path GLOB ?", f"{NOTES}/*")]
    binaries = [path for (path,) in rows(stored, "SELECT path FROM store_binaries WHERE path GLOB ?", f"{NOTES}/*")]
    lowered = NOTES.replace("Notes", "notes")

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "rename",
        moves=tuple(write.PageMove(path, path.replace(NOTES, lowered, 1)) for path in held),
        binary_moves=tuple(
            write.BinaryMove(path, path.replace(NOTES, lowered, 1), sha(DIAGRAM_BYTES), len(DIAGRAM_BYTES))
            for path in binaries
        ),
    ))

    assert page in held and DIAGRAM in binaries
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{NOTES}/*") == [(0,)]
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{lowered}/*") == [(len(held),)]
    assert rows(stored, "SELECT COUNT(*) FROM store_binaries WHERE path GLOB ?", f"{lowered}/*") == [(len(binaries),)]


def test_an_outside_editors_commit_adds_a_case_twin_where_the_person_put_it(stored, writer):  # noqa: F811
    """The check guards governed writes only: refusing an outside edit would leave the person's file unsettled."""
    twin = ALPHA.replace("Alpha", "alpha")

    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "an outside edit", puts=(write.PagePut(twin, BODY),)
    ))

    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE lower(path) = lower(?)", ALPHA) == [(2,)]


# -- a store that already holds twins ---------------------------------------------------------------


def test_a_store_that_holds_twins_starts_names_them_and_stays_writable(stored):  # noqa: F811
    seed_twins(stored)
    with sqlite3.connect(connection.store_path(stored)) as old:
        old.execute("DROP INDEX store_path_keys_by_name")
        old.execute("ALTER TABLE store_path_keys DROP COLUMN name_key")
    assert rows(stored, "SELECT COUNT(*) FROM store_path_keys") == [(0,)]

    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        keyed = rows(stored, "SELECT COUNT(*) FROM store_path_keys")
        pages = rows(stored, "SELECT (SELECT COUNT(*) FROM store_pages) + (SELECT COUNT(*) FROM store_binaries)")
        assert set(rows(stored, "SELECT path FROM store_path_keys WHERE name_key = ?", "x")) == {
            (PAIR_UPPER,), (PAIR_LOWER,),
        }
        figure = mode.case_twins_now(stored)
        write.commit(writer, put(SPLIT_LOWER, BODY + b"\nAn edit.\n"))
        write.commit(writer, put(f"{NOTES}/garden/c.md", BODY))
        message = refused(writer, put(f"{NOTES}/GARDEN/d.md", BODY))

    assert keyed == pages
    assert {tuple(pair) for pair in figure["shown"]} == {(PAIR_UPPER, PAIR_LOWER), (f"{NOTES}/Garden", f"{NOTES}/garden")}
    assert figure["count"] == 2 and "path-variants" in figure["fix"]
    assert f"`{NOTES}/GARDEN/` differs only by case from `{NOTES}/Garden/`" in message


def test_a_path_variants_move_and_a_delete_resolve_the_pairs_the_count_names(stored):  # noqa: F811
    seed_twins(stored)
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        assert mode.case_twins_now(stored)["count"] == 2

        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "path variants", moves=(write.PageMove(SPLIT_LOWER, f"{NOTES}/Garden/b.md"),)
        ))
        assert mode.case_twins_now(stored)["count"] == 1

        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(PAIR_LOWER),)))

    assert mode.case_twins_now(stored) == {"count": 0, "shown": [], "as_of": "the last key refresh", "fix": None}
    figures = mode.status(stored)
    assert "unreadable" not in figures, figures["unreadable"]
    assert figures["case_twins"]["count"] == 0


def test_the_twin_that_a_merge_empties_only_on_the_disk_is_removed_by_the_next_merge(served, writer):  # noqa: F811
    """Defect (25 Dec 2026): the merge left the folder, because its file leaves the disk after the move, and no
    later preview named it."""
    needs_two_spellings(served)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    page, moved = f"{NOTES}/Garden/a.md", f"{NOTES}/garden/b.md"
    split = (page, f"{NOTES}/Garden/c.md", moved)
    for rel in split:  # both folders stood on the disk before the vault moved into the store
        (served / rel).parent.mkdir(exist_ok=True)
        (served / rel).write_bytes(BODY)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "a split an older build wrote",
        puts=tuple(write.PagePut(rel, BODY) for rel in split),
    ))
    projecting.run_pass()
    assert (served / moved).is_file()

    first = path_variants.preview(served)
    result = path_variants.apply(served, plan_id=first["plan_id"], why="merge the garden split")
    assert (result["moved_count"], result["removed_folders"]) == (1, [])
    projecting.run_pass()
    assert not (served / moved).exists() and (served / moved).parent.is_dir()

    second = path_variants.preview(served)
    assert (second["move_count"], second["folders"]) == (0, [f"{NOTES}/garden"])
    assert path_variants.apply(served, plan_id=second["plan_id"], why="remove what it left")["removed_folders"] == [
        f"{NOTES}/garden"
    ]
    assert (served / NOTES / "Garden" / "b.md").is_file()


INSIDE_SPLIT = {
    # The folder also differs where the write opens it: a split that a merge of `Garden/` never folds.
    f"{NOTES}/Garden/SUB/d.md": f"`{NOTES}/Garden/SUB/` differs only by case from `{NOTES}/garden/Sub/`",
    # No split holds `Shed/` yet, so the write opens one.
    f"{NOTES}/Shed/Sub/d.md": f"`{NOTES}/Shed/Sub/` differs only by case from `{NOTES}/shed/Sub/`",
    # A merge of the held split opens `Garden/Sub/` while `garden/Sub/` still holds a page.
    f"{NOTES}/Garden/Sub/d.md": None,
}


def test_a_new_folder_is_no_new_split_only_where_it_differs_inside_a_split_the_store_holds(served, writer):  # noqa: F811
    """Defect: a merge of `Garden/` and `garden/` opened `Garden/Sub/` beside `garden/Sub/` and was refused for a split
    the store already held. A relaxation that ignored where the folders differ would let a new split through."""
    held = (f"{NOTES}/Garden/a.md", f"{NOTES}/garden/Sub/b.md", f"{NOTES}/shed/Sub/b.md")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))

    for rel, twin in INSIDE_SPLIT.items():
        validation = read.case_refusal(served, rel)
        if twin is None:
            assert validation is None, rel
            write.commit(writer, put(rel, BODY))
        else:
            assert validation is not None and twin in validation.message, rel
            assert refused(writer, put(rel, BODY)) == str(validation)

    assert rows(served, "SELECT path FROM store_pages WHERE path GLOB ?", f"{NOTES}/*/*/d.md") == [(f"{NOTES}/Garden/Sub/d.md",)]


TWINS = (f"{NOTES}/Twins/X.md", f"{NOTES}/Twins/x.md")


def test_a_folder_that_holds_twins_goes_to_the_trash_and_comes_back_with_both_spellings(served, writer):  # noqa: F811
    """A pair or a split folder that a commit carries counted as a new twin: the folder's trash or recovery is refused."""
    held = (*TWINS, f"{NOTES}/Twins/Garden/a.md", f"{NOTES}/Twins/garden/b.md")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "twins", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))

    trashed = delete_directory.delete_directory(
        served, path=f"{NOTES}/Twins", confirm=True, recursive=True, force_orphan=True
    )
    in_trash = [rel.replace(f"{NOTES}/Twins", trashed.trash_path, 1) for rel in held]
    with read.snapshot(served) as view:
        assert view.held_pages(in_trash) == frozenset(in_trash)
    recovered = recover_from_trash.recover_from_trash(served, trash_path=trashed.trash_path)

    assert (recovered.kind, recovered.restored_path) == ("directory", f"{NOTES}/Twins")
    with read.snapshot(served) as view:
        assert view.held_pages(held) == frozenset(held)


def test_two_twins_trashed_in_one_second_take_trash_names_that_differ_by_more_than_case(served, writer):  # noqa: F811
    """A trash name that another spelling holds read as free: the second delete is refused for a twin."""
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "twins", puts=tuple(write.PagePut(rel, BODY) for rel in TWINS),
    ))
    now = dt.datetime(2026, 1, 2, 3, 4, 5)

    first = delete_file.delete_file(served, path=TWINS[0], confirm=True, force_orphan=True, now=now)
    second = delete_file.delete_file(served, path=TWINS[1], confirm=True, force_orphan=True, now=now)

    assert case_twins([first.trash_path, second.trash_path]) == []
    with read.snapshot(served) as view:
        assert view.held_pages([first.trash_path, second.trash_path]) == frozenset({first.trash_path, second.trash_path})


def test_a_store_without_case_keys_is_not_counted_yet_and_the_doctor_calls_that_no_failure(stored):  # noqa: F811
    """A store that no build with the keys has opened: the count is unknown, and the fix is a restart."""
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("DROP TABLE store_path_keys")

    check = doctor._check_store_case_twins(stored)

    assert mode.case_twins_now(stored) == mode.UNKNOWN
    assert mode.status(stored)["case_twins"] == mode.UNKNOWN
    assert check.status == "warn" and "not counted yet" in check.message
    assert check.remediation == "Restart the service; this check then counts them."


def test_a_build_without_the_key_table_changes_pages_and_the_next_start_catches_up(stored):  # noqa: F811
    """The key table adds no schema revision, so a build without it writes pages that the table never hears of."""
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("DELETE FROM store_path_keys WHERE path = ?", (BETA,))
            tx.execute("INSERT INTO store_path_keys(path, path_key) VALUES ('Knowledge Base/Gone.md', 'wrong')")
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True):
        pass

    assert rows(stored, "SELECT path_key FROM store_path_keys WHERE path = ?", BETA) == [(path_keys.key(BETA),)]
    assert rows(stored, "SELECT COUNT(*) FROM store_path_keys WHERE path = 'Knowledge Base/Gone.md'") == [(0,)]


# -- the migration ----------------------------------------------------------------------------------


def test_a_migration_dry_run_refuses_case_twins_names_them_and_keeps_file_mode(vault, capsys):  # noqa: F811
    folder = vault / NOTES
    needs_two_spellings(folder)
    for name in ("Research Food", "Research food"):
        (folder / name).mkdir()
        (folder / name / "plan.md").write_text(BODY.decode(), encoding="utf-8")
    (folder / "Straße.md").write_text(BODY.decode(), encoding="utf-8")
    (folder / "STRASSE.md").write_text(BODY.decode(), encoding="utf-8")
    capsys.readouterr()

    assert store_mode(vault, "migrate", "--dry-run", operator=False) != 0

    refusal = capsys.readouterr().err
    assert "CASE_COLLISION" in refusal and "3 case twins" in refusal
    assert f"{NOTES}/Research Food" in refusal and f"{NOTES}/Research food" in refusal
    assert "Straße.md" in refusal and "STRASSE.md" in refusal
    assert "path-variants" in refusal and "by hand" in refusal
    assert not mode.store_mode_active(vault)


# -- validation reads the same keys -----------------------------------------------------------------


def test_a_new_name_is_numbered_when_another_spelling_of_the_folder_holds_it(served, writer):  # noqa: F811
    """A binary whose file is not projected yet, named in the other spelling of its folder."""
    held = f"{NOTES}/Chart.png"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(held, sha(b"x"), 1),)
    ))

    named = vault_module.unique_path(served / NOTES.replace("Notes", "notes"), "chart", ".png", vault_root=served)

    assert named.name == "chart-2.png"


def test_a_new_name_is_numbered_when_a_binary_that_nothing_recorded_yet_holds_it(served):  # noqa: F811
    """A binary's bytes land on disk before the importer records them: a store-only listing reads the name as free."""
    folder = served / NOTES
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "chart.png").write_bytes(b"x")

    named = vault_module.unique_path(folder, "chart", ".png", vault_root=served)

    assert named.name == "chart-2.png"


def test_a_create_that_is_steered_into_an_existing_spelling_is_accepted(served, writer):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "twins", puts=(write.PagePut(SPLIT_UPPER, BODY), write.PagePut(SPLIT_LOWER, BODY)),
    ))
    steered = vault_module.respell_new_path(served, f"{NOTES}/GARDEN/d.md")

    assert steered.rsplit("/", 2)[-2] in {"Garden", "garden"}
    write.commit(writer, put(steered, BODY))
    assert rows(served, "SELECT COUNT(*) FROM store_pages WHERE lower(path) LIKE ?", f"{NOTES.lower()}/garden/%") == [(3,)]


def test_an_explicit_path_create_lands_in_the_spelling_of_a_folder_that_only_a_stored_binary_holds(served, writer):  # noqa: F811
    """The projection has not written the binary's file, so the disk shows no such folder; the store does."""
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(f"{NOTES}/Media/x.png", sha(b"x"), 1),)
    ))

    for validate_only in (True, False):
        created = create_file.create_file(
            served, path=f"{NOTES}/media/n.md", content=BODY.decode(), validate_only=validate_only
        )
        assert (created.destination if validate_only else created.path) == f"{NOTES}/Media/n.md"

    assert rows(served, "SELECT path FROM store_pages WHERE lower(path) LIKE '%/n.md'") == [(f"{NOTES}/Media/n.md",)]


def test_an_explicit_path_create_beside_a_page_of_the_other_spelling_of_a_split_folder_is_refused_at_validation(
    served, writer,  # noqa: F811
):
    """The write lands in the folder spelling that holds most pages, where a page of the other spelling is its twin."""
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split",
        puts=(
            write.PagePut(f"{NOTES}/Garden/Foo.md", BODY),
            write.PagePut(f"{NOTES}/garden/b.md", BODY),
            write.PagePut(f"{NOTES}/garden/c.md", BODY),
        ),
    ))
    before = revision(served)
    path = f"{NOTES}/Garden/foo.md"

    for validate_only in (True, False):
        with pytest.raises(CreateFileError) as error:
            create_file.create_file(served, path=path, content=BODY.decode(), validate_only=validate_only)
        assert error.value.code == case_check.COLLISION
        assert f"`{NOTES}/Garden/Foo.md`" in error.value.reason and "Choose another name" in error.value.reason

    assert revision(served) == before
    assert rows(served, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{NOTES}/[Gg]arden/[Ff]oo.md") == [(1,)]


def test_an_explicit_path_move_onto_a_twin_is_refused_and_a_case_only_move_is_not(served, writer):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split",
        puts=(
            write.PagePut(f"{NOTES}/Garden/Foo.md", BODY),
            write.PagePut(f"{NOTES}/garden/b.md", BODY),
            write.PagePut(f"{NOTES}/garden/c.md", BODY),
        ),
    ))
    before = revision(served)

    with pytest.raises(move_file.MoveFileError) as error:
        move_file.move_file(served, old_path=BETA, new_path=f"{NOTES}/Garden/foo.md", validate_only=True)
    assert error.value.code == case_check.COLLISION and "Choose another name" in error.value.reason

    moved = move_file.move_file(served, old_path=ALPHA, new_path=ALPHA.replace("Alpha", "alpha"), validate_only=True)
    assert moved is not None and revision(served) == before


def test_an_upload_refuses_a_name_that_differs_by_case_from_a_stored_one_before_any_bytes_land(served):  # noqa: F811
    first = preserve.preserve(served, scope="Survey", category="records", filename="Tide.txt", content="High tide.")

    with pytest.raises(preserve.PreserveError) as error:
        preserve.preserve(served, scope="Survey", category="records", filename="tide.txt", content="Low tide.")

    assert error.value.code == "ARTIFACT_EXISTS" and first.path in error.value.reason
    assert not (served / first.path.replace("Tide.txt", "tide.txt")).exists()


def test_the_export_check_and_the_census_decide_twins_with_one_function():
    paths = [PAIR_UPPER, PAIR_LOWER, SPLIT_UPPER, SPLIT_LOWER, f"{NOTES}/Straße.md", f"{NOTES}/STRASSE.md", BETA]

    twins = case_twins(paths)

    assert [(twin.is_folder, twin.spellings) for twin in twins] == [
        (False, (f"{NOTES}/STRASSE.md", f"{NOTES}/Straße.md")),
        (False, (PAIR_UPPER, PAIR_LOWER)),
        (True, (f"{NOTES}/Garden", f"{NOTES}/garden")),
    ]
    with pytest.raises(PortabilityError, match="collide"):
        check_path_collisions(paths)
    assert case_twins([ALPHA, BETA, DIAGRAM]) == []


# -- an outside edit --------------------------------------------------------------------------------


def test_an_outside_file_beside_a_stored_page_that_differs_by_case_imports_and_is_counted(stored, writer):  # noqa: F811
    twin, other = f"{NOTES}/alpha.md", f"{NOTES}/Delta.md"
    (stored / twin).write_bytes(BODY.replace(b"Seed", b"Twin"))
    (stored / other).write_bytes(BODY.replace(b"Seed", b"Delta"))

    report = importer.Importer(stored, run=lambda work: work(writer)).import_paths([twin, other])

    assert sorted(report.imported) == sorted([twin, other]) and report.unjudged == {}
    assert mode.case_twins_now(stored)["shown"] == [[ALPHA, twin]]
    assert mode.status(stored)["case_twins"]["count"] == 1


def test_a_case_only_rename_of_one_file_imports_as_a_move_where_the_volume_folds_case(stored, writer, monkeypatch):  # noqa: F811
    """Two names that open one file are what a person's case-only rename leaves on a volume that folds case.

    A hard link stands for them here: the old name still opens the file, which a gone path would not.
    """
    needs_two_spellings(stored)
    monkeypatch.setenv("EVERMATTER_CASEFOLD_PATHS", "1")
    renamed = f"{NOTES}/alpha.md"
    os.link(stored / ALPHA, stored / renamed)

    report = importer.Importer(stored, run=lambda work: work(writer)).import_paths([ALPHA, renamed])

    assert report.moved == {renamed: ALPHA} and report.held == []
    assert rows(stored, "SELECT path FROM store_pages WHERE lower(path) = lower(?)", ALPHA) == [(renamed,)]


def test_a_case_only_rename_then_an_edit_imports_as_an_edit_and_a_new_page_where_the_volume_folds_case(stored, writer, monkeypatch):  # noqa: F811
    """A rename pairs only while the one file holds the stored bytes. An edit before the import breaks that:
    the stored page takes the edit, the new name becomes a page of its own, and the pair is counted."""
    needs_two_spellings(stored)
    monkeypatch.setenv("EVERMATTER_CASEFOLD_PATHS", "1")
    renamed = f"{NOTES}/alpha.md"
    os.link(stored / ALPHA, stored / renamed)
    with open(stored / renamed, "ab") as edit:
        edit.write(b"\nAn edit after the rename.\n")
    edited = sha((stored / ALPHA).read_bytes())

    report = importer.Importer(stored, run=lambda work: work(writer)).import_paths([ALPHA, renamed])

    assert report.moved == {} and sorted(report.imported) == sorted([ALPHA, renamed]) and report.held == []
    assert rows(stored, "SELECT path, sha256 FROM store_pages WHERE lower(path) = lower(?) ORDER BY path", ALPHA) == [
        (ALPHA, edited), (renamed, edited),
    ]
    assert mode.case_twins_now(stored)["count"] == 1


def test_a_same_named_copy_is_a_page_of_its_own_where_the_volume_keeps_case(stored, writer, monkeypatch):  # noqa: F811
    """A copy that differs by case is another file on a volume that keeps case, so it is no rename."""
    needs_two_spellings(stored)
    monkeypatch.setenv("EVERMATTER_CASEFOLD_PATHS", "0")
    copied = f"{NOTES}/alpha.md"
    os.link(stored / ALPHA, stored / copied)

    report = importer.Importer(stored, run=lambda work: work(writer)).import_paths([ALPHA, copied])

    assert report.moved == {} and copied in report.imported
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE lower(path) = lower(?)", ALPHA) == [(2,)]


def test_a_twin_page_is_held_unresolvable_and_never_written_over_the_file_that_the_other_spelling_projected(stored, writer):  # noqa: F811
    """Where the volume folds case, two stored spellings open one file, which a hard link stands for here.

    The importer leaves the twin's path to the projector while its write is queued. The projector finds the
    other spelling's bytes at that path: it holds them as an outside edit and leaves the file and both stored
    pages as they are. Keep-mine would import the other page's bytes as the twin's, and keep-store would write
    the twin over the other page's file, so the hold lists no choice and a resolve refuses both.
    """
    needs_two_spellings(stored)
    twin = f"{NOTES}/alpha.md"
    twin_body = BODY.replace(b"Seed", b"Twin")
    write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "twin", puts=(write.PagePut(twin, twin_body),)))
    os.link(stored / ALPHA, stored / twin)
    projected = (stored / ALPHA).read_bytes()
    alpha_sha = rows(stored, "SELECT sha256 FROM store_pages WHERE path = ?", ALPHA)

    swept = importer.Importer(stored, run=lambda work: work(writer)).sweep()
    report = projector.Projector(stored, run=lambda work: work(writer)).run_pass()

    assert swept.imported == [] and swept.held == [] and swept.moved == {}
    assert rows(stored, "SELECT sha256 FROM store_pages WHERE path = ?", ALPHA) == alpha_sha
    assert report.held == 1 and not report.deferred
    assert (stored / ALPHA).read_bytes() == projected and (stored / twin).read_bytes() == projected
    assert rows(stored, "SELECT path FROM store_held") == [(twin,)]
    assert rows(stored, "SELECT sha256 FROM store_pages WHERE path = ?", twin) == [(sha(twin_body),)]

    (item,) = held.list_held(stored)
    assert item.choices == () and f"`{ALPHA}`" in item.blocked
    for choice in (held.KEEP_MINE, held.KEEP_STORE):
        with pytest.raises(OpError) as refused:
            held.resolve_held(stored, twin, choice, why="keep one", seen=item.item_version, writer=writer)
        assert refused.value.code == case_check.COLLISION
    assert (stored / ALPHA).read_bytes() == projected
    assert rows(stored, "SELECT sha256 FROM store_pages WHERE path = ?", ALPHA) == alpha_sha
    assert rows(stored, "SELECT sha256 FROM store_pages WHERE path = ?", twin) == [(sha(twin_body),)]


def test_a_governed_move_of_the_held_twin_to_a_name_of_its_own_ends_the_hold_and_keeps_both_pages(served, writer):  # noqa: F811
    """The exit from the twin hold. A hard link stands for the one file that both spellings open.

    The shared file holds the other spelling's projection and none of the person's bytes, so the projector
    drops the hold, writes the moved page at its new name from the store and leaves the shared file alone.
    """
    needs_two_spellings(served)
    twin, own_name = f"{NOTES}/alpha.md", f"{NOTES}/Alpha twin.md"
    twin_body = BODY.replace(b"Seed", b"Twin")
    write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "twin", puts=(write.PagePut(twin, twin_body),)))
    os.link(served / ALPHA, served / twin)
    projected = (served / ALPHA).read_bytes()
    alpha_sha = rows(served, "SELECT sha256 FROM store_pages WHERE path = ?", ALPHA)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    importer.Importer(served, run=lambda work: work(writer)).sweep()
    assert projecting.run_pass().held == 1

    move_file.move_file(served, old_path=twin, new_path=own_name, update_wikilinks=False)
    report = projecting.run_pass()

    assert not report.deferred and report.held == 0
    assert rows(served, "SELECT path FROM store_held") == [] and held.list_held(served) == []
    assert rows(served, "SELECT COUNT(*) FROM store_projection_queue") == [(0,)]
    moved = (served / own_name).read_bytes()
    assert b"# Twin\n\nA page for the case checks." in moved
    assert rows(served, "SELECT sha256 FROM store_pages WHERE path = ?", own_name) == [(sha(moved),)]
    assert (served / ALPHA).read_bytes() == projected and (served / twin).read_bytes() == projected
    assert rows(served, "SELECT sha256 FROM store_pages WHERE path = ?", ALPHA) == alpha_sha
    assert mode.case_twins_now(served)["count"] == 0


def test_a_projected_case_only_move_leaves_one_file_and_no_hold(stored, writer):  # noqa: F811
    """Runs only where the filesystem folds case (a macOS or Windows runner): Linux keeps two files."""
    if not _volume_folds_case(stored):
        pytest.skip("this volume keeps case, so a case-only move is two names here")
    renamed = f"{NOTES}/alpha.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "rename", moves=(write.PageMove(ALPHA, renamed),)))

    projecting = projector.Projector(stored, run=lambda work: work(writer))
    report = projecting.run_pass()

    assert not report.deferred and report.held == 0
    assert [name for name in os.listdir(stored / NOTES) if name.lower() == "alpha.md"] == ["alpha.md"]
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]


def test_an_outside_case_only_rename_imports_as_a_move_on_a_volume_that_folds_case(stored, writer):  # noqa: F811
    if not _volume_folds_case(stored):
        pytest.skip("this volume keeps case, so a case-only rename is two names here")
    renamed = f"{NOTES}/alpha.md"
    (stored / ALPHA).rename(stored / renamed)

    report = importer.Importer(stored, run=lambda work: work(writer)).sweep()

    assert report.moved == {renamed: ALPHA} and report.held == []
    assert rows(stored, "SELECT path FROM store_pages WHERE lower(path) = lower(?)", ALPHA) == [(renamed,)]


def test_an_outside_case_only_folder_rename_imports_every_page_as_a_move_on_a_volume_that_folds_case(stored, writer):  # noqa: F811
    """The person renames `Notes` to `notes`: the sweep settles each page of it as a move, and none as a delete."""
    if not _volume_folds_case(stored):
        pytest.skip("this volume keeps case, so a case-only rename is two names here")
    lowered = NOTES.replace("Notes", "notes")
    pages = [path for (path,) in rows(stored, "SELECT path FROM store_pages WHERE path GLOB ? ORDER BY path", f"{NOTES}/*")]
    (stored / NOTES).rename(stored / lowered)

    report = importer.Importer(stored, run=lambda work: work(writer)).sweep()

    assert pages and report.held == [] and report.unjudged == {}
    assert set(pages) <= set(report.moved.values())
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{NOTES}/*") == [(0,)]
    assert rows(stored, "SELECT COUNT(*) FROM store_pages WHERE path GLOB ?", f"{lowered}/*") == [(len(pages),)]
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]


# -- the check's work -------------------------------------------------------------------------------


@pytest.mark.parametrize("closed", ("Notes/Garden/Foo.md", "Notes/Garden"))
def test_a_name_that_differs_by_case_from_a_closed_one_is_refused_without_that_name(served, writer, closed):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=(write.PagePut(f"{NOTES}/Garden/Foo.md", BODY),),
    ))
    kb = NOTES.rsplit("/", 1)[0]
    (served / kb / "_access.yaml").write_text(f"excluded:\n  - {closed}\n", encoding="utf-8")
    path = f"{NOTES}/garden/fOO.md"
    told = []
    for act in (
        lambda: create_file.create_file(served, path=path, content=BODY.decode(), validate_only=True),
        lambda: create_file.create_file(served, path=path, content=BODY.decode()),
        lambda: move_file.move_file(served, old_path=BETA, new_path=path, validate_only=True),
        lambda: move_file.move_file(served, old_path=BETA, new_path=path),
        lambda: write.commit(writer, put(path, BODY)),
    ):
        with pytest.raises((CreateFileError, move_file.MoveFileError, OpError)) as error:
            act()
        told.append(f"{error.value} {vars(error.value)}")

    # A closed page alone leaves its folder open, and an open folder gives a new path its spelling.
    assert "Foo" not in "".join(told)
    assert closed != "Notes/Garden" or "Garden" not in "".join(told)
    assert rows(served, "SELECT COUNT(*) FROM store_pages WHERE lower(path) = ?", path.lower()) == [(1,)]


def keyed(extra_pages):
    """A key table that holds a 200-page folder and ``extra_pages`` more pages, in folders of 100."""
    paths = [f"Archive/Old/p{number}.md" for number in range(200)]
    paths += [f"Folder{number // 100}/n{number}.md" for number in range(extra_pages)]
    db = sqlite3.connect(":memory:")
    for statement in schema.STORE_PATH_KEYS:
        db.execute(statement)
    db.executemany("INSERT INTO store_path_keys(path, path_key) VALUES (?, ?)", [(p, path_keys.key(p)) for p in paths])
    return db


def checked(db, change):
    """The statements and the SQLite steps of one commit's check, run as the commit runs it."""
    statements, steps = [], [0]

    def count():
        steps[0] += 1

    db.set_trace_callback(statements.append)
    db.set_progress_handler(count, 1)
    plan = case_check.plan(db, change)
    path_keys.record(
        db,
        pages=[*(put.rel for put in change.puts), *(move.dst for move in change.moves)],
        binaries=(),
        removed=[move.src for move in change.moves],
    )
    case_check.verify(db, plan, Path())
    db.set_progress_handler(None, 0)
    db.set_trace_callback(None)
    return steps[0], statements


CHANGES = {
    "a create in a new folder": write.StoreChange(
        write.Origin.GOVERNED, "t", puts=(write.PagePut("Fresh/Deep/n.md", b""),)
    ),
    "a move of a 200-page folder": write.StoreChange(
        write.Origin.GOVERNED, "t",
        moves=tuple(write.PageMove(f"Archive/Old/p{n}.md", f"Archive/New/p{n}.md") for n in range(200)),
    ),
}


@pytest.mark.parametrize("name", CHANGES)
def test_the_check_takes_the_same_steps_on_a_larger_store_and_seeks_the_key_index(name):
    small, large = keyed(100), keyed(10_000)

    small_steps, statements = checked(small, CHANGES[name])
    large_steps, _ = checked(large, CHANGES[name])

    assert small_steps == large_steps
    for statement in {s for s in statements if s.lstrip().upper().startswith("SELECT")}:
        plan = [detail for *_, detail in small.execute("EXPLAIN QUERY PLAN " + statement)]
        assert plan and not any(detail.startswith("SCAN") for detail in plan), (statement, plan)


@pytest.mark.parametrize("left_over", ["empty", "with a stray file"])
def test_a_folder_that_only_the_disk_has_is_no_split(served, writer, left_over):  # noqa: F811
    """A merge can leave the emptied half of a split on disk. No page is there, so nothing is left to merge."""
    write.commit(writer, put("Knowledge Base/Notes/Sea Trials/First.md", b"# First\n"))
    emptied = served / "Knowledge Base/Notes/sea-trials"
    emptied.mkdir(parents=True)
    if left_over != "empty":
        (emptied / "stray.txt").write_text("not a page")
    asked = served / "Knowledge Base/Notes/Sea Trials"
    assert vault_module.folder_split_warnings(served, asked) == []
    write.commit(writer, put("Knowledge Base/Notes/sea-trials/Second.md", b"# Second\n"))
    assert "'sea-trials'" in " ".join(vault_module.folder_split_warnings(served, asked))


@pytest.mark.parametrize("kind", ["store", "files"])
def test_a_split_is_named_to_the_owner_alone_and_costs_a_restricted_caller_no_read(
    served, writer, tmp_path, monkeypatch, kind,  # noqa: F811
):
    """Defect: the advice named a withheld folder, and then its time told of one."""
    root = served if kind == "store" else tmp_path / "files"
    for folder in ("Sea Trials", "sea-trials"):
        if kind == "store":
            write.commit(writer, put(f"Knowledge Base/Notes/{folder}/First.md", b"# First\n"))
        else:
            (root / f"Knowledge Base/Notes/{folder}").mkdir(parents=True)
    asked = root / "Knowledge Base/Notes/Sea Trials"
    assert "'sea-trials'" in " ".join(vault_module.folder_split_warnings(root, asked))
    monkeypatch.setattr(read, "snapshot", lambda *_a, **_k: pytest.fail("the store was read"))
    with request_scope(RequestPrincipal(audience_id="external", resolved=True, surface="hosted")):
        assert vault_module.folder_split_warnings(root, asked) == []


def _twin_on_disk(root, twin):
    """What the disk shows beside the stored folder `garden`; the store holds none of it."""
    folder = root / NOTES / "Experiments" / "Garden"
    folder.mkdir(parents=True, exist_ok=True)
    if twin == "with subfolders":
        for name in ("a", "b", "c", "d"):
            (folder / name).mkdir()
    elif twin == "with stray files":
        for number in range(4):
            (folder / f"stray-{number}.txt").write_text("stray", encoding="utf-8")


@pytest.mark.parametrize("registered", [False, True], ids=["", "named by the project registry"])
@pytest.mark.parametrize("twin", ["empty", "with subfolders", "with stray files"])
def test_the_stored_folder_of_a_domain_takes_its_next_note_whatever_the_disk_shows(
    served, writer, monkeypatch, twin, registered  # noqa: F811
):
    """Defect (25 Dec 2026): an empty folder on disk beside the domain's stored one refused every note of the domain."""
    experiments = f"{NOTES}/Experiments"
    write.commit(writer, put(f"{experiments}/garden/first.md", BODY))
    _twin_on_disk(served, twin)
    if registered:
        spellings = vault_module._exact_spellings(served)
        monkeypatch.setattr(vault_module, "_exact_spellings", lambda _root: (spellings[0], frozenset({"Garden"})))

    assert vocabulary_resolution.resolve_notes_domain(served, "garden").destination == "garden"
    for number, asked in enumerate(("garden", "Garden", "GARDEN")):
        lands = vault_module.respell_new_path(served, f"{experiments}/{asked}/next-{number}.md")
        assert lands == f"{experiments}/garden/next-{number}.md"
        write.commit(writer, put(lands, BODY))


def test_a_file_that_only_the_disk_holds_keeps_the_path_it_was_asked_by(served, writer):  # noqa: F811
    write.commit(writer, put(f"{NOTES}/garden/first.md", BODY))
    folder = served / NOTES / "Garden"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "drafted.md").write_text("drafted", encoding="utf-8")

    assert vault_module.respell_new_path(served, f"{NOTES}/Garden/drafted.md") == f"{NOTES}/Garden/drafted.md"
    assert vault_module.respell_new_path(served, f"{NOTES}/Garden/new.md") == f"{NOTES}/garden/new.md"


def test_a_move_follows_the_store_unless_it_only_respells_its_own_folder(served, writer):  # noqa: F811
    for path in ("garden/first.md", "Attic/old.md"):
        write.commit(writer, put(f"{NOTES}/{path}", BODY))
    folder = served / NOTES / "Garden"
    folder.mkdir(parents=True)
    for number in range(3):
        (folder / f"stray-{number}.txt").write_text("stray", encoding="utf-8")

    moved = vault_module.respell_new_path(served, f"{NOTES}/Garden/old.md", replacing=f"{NOTES}/Attic/old.md")
    respelled = vault_module.respell_new_path(
        served, f"{NOTES}/Garden/first.md", replacing=f"{NOTES}/garden/first.md"
    )

    assert moved == f"{NOTES}/garden/old.md"
    assert respelled == f"{NOTES}/Garden/first.md"


@pytest.mark.skipif(sys.platform in {"win32", "darwin"}, reason="needs a case-sensitive volume")
@pytest.mark.parametrize("below", ["sub", "Sub-one"], ids=["other case", "look-alike"])
def test_a_move_into_the_folder_on_disk_takes_the_spelling_below_it_too(served, writer, below):  # noqa: F811
    """A merge left `Garden/Sub/` in the store beside `Garden/sub/` on disk, and the page got no file."""
    stored_below = {"sub": "Sub", "Sub-one": "Sub one"}[below]
    write.commit(writer, put(f"{NOTES}/garden/{stored_below}/p.md", BODY))
    (served / NOTES / "Garden" / below).mkdir(parents=True)
    for number in range(3):
        (served / NOTES / "Garden" / f"stray-{number}.txt").write_text("stray", encoding="utf-8")

    lands = vault_module.respell_new_path(
        served, f"{NOTES}/Garden/{stored_below}/p.md", replacing=f"{NOTES}/garden/{stored_below}/p.md"
    )

    assert lands == f"{NOTES}/Garden/{below}/p.md"


def test_files_that_a_person_adds_to_a_fuller_folder_on_disk_get_no_advice_to_leave_it(served, writer):  # noqa: F811
    write.commit(writer, put(f"{NOTES}/garden/first.md", BODY))
    folder = served / NOTES / "Garden"
    folder.mkdir(parents=True)
    for number in range(3):
        (folder / f"added-{number}.md").write_text("added", encoding="utf-8")

    assert name_advice.folder_advice(served, f"{NOTES}/Garden/added-0.md") == ()


def test_a_domain_folder_that_holds_only_stored_binaries_takes_the_next_note(served, writer):  # noqa: F811
    experiments = f"{NOTES}/Experiments"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        binaries=tuple(write.BinaryRecord(f"{experiments}/{name}/plan.png", sha(b"x"), 1) for name in ("garden", "equipment")),
    ))

    assert vocabulary_resolution.resolve_notes_domain(served, "garden").destination == "garden"
    assert vault_module.respell_new_path(served, f"{experiments}/Garden/next.md") == f"{experiments}/garden/next.md"
    # The state from which the engine saves says the same of a domain that a registry has, and marks the folder.
    assert vocabulary_resolution.resolve_notes_domain(served, "equipment").destination == "equipment"
    assert save_state_typed.domains(served)["places"]["equipment"] == "equipment"
    with read.snapshot(served) as view:
        assert "equipment" in save_state_notes.names_in(served, view, experiments)


def _bays(root: Path, count: int) -> write.PagePut:
    named = "".join(f"  bay{number}: {{label: Bay {number}, path_label: Bay No {number}}}\n" for number in range(count))
    path = source_taxonomy.KIND_SPEC.overlay(root).relative_to(root).as_posix()
    return write.PagePut(path, f"version: 1\ndomains:\n{named}".encode())


def test_a_domain_is_filed_by_a_registry_that_the_disk_does_not_have_yet(served, writer):  # noqa: F811
    """Defect (25 Dec 2026): between the commit of the first registry and its file, a note by its domain was refused."""
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(_bays(served, 1),)))
    source_taxonomy.KIND_SPEC.overlay(served).unlink()  # a new vault brings a registry, so its file is there before

    assert vocabulary_resolution.resolve_notes_domain(served, "bay0").destination == "Bay No 0"
    assert save_state_typed.domains(served)["places"]["bay0"] == "Bay No 0"
    assert "bay0" in save_state_typed.topics(served)


def test_the_folders_of_all_domains_are_read_at_once(served, writer, monkeypatch):  # noqa: F811
    """Catches a state that asks the store once for each domain or folder: a new topic brings a vault a domain."""
    asked = Counter()

    def count(owner: object, name: str) -> None:
        inner = getattr(owner, name)

        def counted(*given, **named):
            asked[name] += 1
            return inner(*given, **named)

        monkeypatch.setattr(owner, name, counted)

    count(read, "snapshot")
    count(vault_module, "stored_names")

    def stated(domains: int, folders: range) -> tuple[dict[str, str], dict[str, int]]:
        pages = (write.PagePut(f"{NOTES}/Experiments/bay{number}/first.md", BODY) for number in folders)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(_bays(served, domains), *pages)))
        save_state_typed.domains(served)  # each registry is now read, so the counts below hold no load of one
        asked.clear()
        return save_state_typed.domains(served)["places"], dict(asked)

    few, first = stated(1, range(1))
    many, then = stated(300, range(240, 300))

    assert few["bay0"] == "bay0"
    assert [many[key] for key in ("bay0", "bay100", "bay299")] == ["bay0", "Bay No 100", "bay299"]
    assert first["snapshot"] and then == first


def test_a_domain_that_the_store_does_not_know_reuses_the_folder_on_disk(served):  # noqa: F811
    (served / NOTES / "Experiments" / "gARDEN").mkdir(parents=True)

    assert vocabulary_resolution.resolve_notes_domain(served, "garden").destination == "gARDEN"


# -- the merge and a binary follow the stored spelling ----------------------------------------------


def _stray_files(root, folder, count=4):
    """Files that are no pages, which only the disk shows under `folder`."""
    (root / folder).mkdir(parents=True, exist_ok=True)
    names = [f"stray-{number}.bin" for number in range(count)]
    for name in names:
        (root / folder / name).write_bytes(name.encode())
    return names


def _store_binary(root, store_writer, rel, body=b"plan"):
    """A binary with its bytes on disk and its record in the store."""
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(body)
    write.commit(store_writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "test", binaries=(write.BinaryRecord(rel, sha(body), len(body)),)
    ))


def _stored_below(root, *folders):
    """Every page and binary path that the store holds below the folders."""
    found = set()
    for folder in folders:
        for table in ("store_pages", "store_binaries"):
            found.update(path for path, in rows(root, f"SELECT path FROM {table} WHERE path GLOB ?", f"{folder}/*"))
    return found


def _on_disk(root, *folders):
    return {
        path.relative_to(root).as_posix()
        for folder in folders for path in (root / folder).rglob("*") if path.is_file()
    }


@pytest.mark.parametrize("held", ["page", "binary"])
@pytest.mark.parametrize("twin", ["Garden", "gar-den"], ids=["other case", "look-alike"])
def test_a_merge_folds_the_files_of_a_folder_on_disk_into_the_stored_spelling(served, writer, held, twin):  # noqa: F811
    """Defect: the fuller folder on disk became canonical, and the stored page was blocked by its own path."""
    needs_two_spellings(served)
    stored_folder, other = f"{NOTES}/garden", f"{NOTES}/{twin}"
    projecting = projector.Projector(served, run=lambda work: work(writer))
    if held == "page":
        kept = f"{stored_folder}/first.md"
        write.commit(writer, put(kept, BODY))
        projecting.run_pass()
    else:
        kept = f"{stored_folder}/plan.bin"
        _store_binary(served, writer, kept)
    strays = _stray_files(served, other)
    before = (served / kept).read_bytes()

    preview = path_variants.preview(served)
    (split,) = preview["splits"]
    assert (split["canonical"], preview["blocked"]) == ("garden", [])
    assert [(move["from"], move["to"]) for move in preview["moves"]] == [
        (f"{other}/{name}", f"{stored_folder}/{name}") for name in strays
    ]
    assert preview["folders"] == [other]

    result = path_variants.apply(served, plan_id=preview["plan_id"], why="merge the garden split")
    projecting.run_pass()

    assert (result["outcome"], result["moved_count"], result["skipped"]) == ("committed", len(strays), [])
    assert result["removed_folders"] == [other] and not (served / other).exists()
    expected = {kept, *(f"{stored_folder}/{name}" for name in strays)}
    assert _on_disk(served, stored_folder, other) == expected
    assert _stored_below(served, stored_folder, other) == expected
    assert (served / kept).read_bytes() == before
    assert path_variants.preview(served)["split_count"] == 0


def test_a_merge_of_two_stored_spellings_ignores_a_fuller_third_one_on_disk(served, writer):  # noqa: F811
    needs_two_spellings(served)
    split = (f"{NOTES}/Garden/a.md", f"{NOTES}/Garden/b.md", f"{NOTES}/garden/c.md")
    (served / NOTES / "Garden").mkdir()
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in split),
    ))
    strays = _stray_files(served, f"{NOTES}/GARDEN")

    preview = path_variants.preview(served)

    assert (preview["splits"][0]["canonical"], preview["blocked"]) == ("Garden", [])
    assert {move["to"] for move in preview["moves"]} == {
        f"{NOTES}/Garden/c.md", *(f"{NOTES}/Garden/{name}" for name in strays)
    }


def test_writes_and_the_merge_agree_where_one_stored_spelling_holds_only_binaries(served, writer):  # noqa: F811
    needs_two_spellings(served)
    write.commit(writer, put(f"{NOTES}/Garden/a.md", BODY))
    for number in range(3):
        _store_binary(served, writer, f"{NOTES}/garden/plan-{number}.png")

    preview = path_variants.preview(served)

    assert (preview["splits"][0]["canonical"], preview["blocked"]) == ("garden", [])
    assert [(move["from"], move["to"]) for move in preview["moves"]] == [(f"{NOTES}/Garden/a.md", f"{NOTES}/garden/a.md")]
    for leaf in ("next.md", "next.png"):
        for asked in ("Garden", "garden"):
            assert vault_module.respell_new_path(served, f"{NOTES}/{asked}/{leaf}") == f"{NOTES}/garden/{leaf}"


@pytest.mark.parametrize("held", ["page", "binary"])
def test_a_picture_moved_or_created_in_a_twin_on_disk_lands_in_the_stored_folder(served, writer, held):  # noqa: F811
    """Defect: the walk of the disk chose the empty twin for a file that is no page."""
    needs_two_spellings(served)
    projecting = projector.Projector(served, run=lambda work: work(writer))
    kept = f"{NOTES}/garden/" + ("first.md" if held == "page" else "plan.bin")
    if held == "page":
        write.commit(writer, put(kept, BODY))
        projecting.run_pass()
    else:
        _store_binary(served, writer, kept)
    strays = {f"{NOTES}/Garden/{name}" for name in _stray_files(served, f"{NOTES}/Garden")}
    _store_binary(served, writer, f"{NOTES}/tulip.png", b"tulip")

    moved = move_file.move_file(served, old_path=f"{NOTES}/tulip.png", new_path=f"{NOTES}/Garden/tulip.png")
    created = create_file.create_file(served, path=f"{NOTES}/Garden/drawing.svg", content="<svg/>")

    assert (moved.new_path, created.path) == (f"{NOTES}/garden/tulip.png", f"{NOTES}/garden/drawing.svg")
    # A moved picture earns its card, which is a page beside it.
    expected = {kept, moved.new_path, created.path, f"{moved.new_path}.md"}
    projecting.run_pass()
    assert _on_disk(served, f"{NOTES}/garden", f"{NOTES}/Garden") == expected | strays
    assert _stored_below(served, f"{NOTES}/garden", f"{NOTES}/Garden") == expected


def test_a_twin_on_disk_that_bars_the_stored_folder_is_named_and_no_file_is_half_moved(served, writer):  # noqa: F811
    """The store holds `garden/`, which has no folder on disk yet, and none can be made beside `Garden/`: a merge or
    a move would record the new paths while the bytes stay behind."""
    needs_two_spellings(served)
    strays = {f"{NOTES}/Garden/{name}" for name in _stray_files(served, f"{NOTES}/Garden")}
    write.commit(writer, put(f"{NOTES}/garden/first.md", BODY))
    before = revision(served)

    preview = path_variants.preview(served)
    with pytest.raises(move_file.MoveFileError) as error:
        move_file.move_file(served, old_path=DIAGRAM, new_path=f"{NOTES}/Garden/diagram.bin")

    assert (preview["splits"][0]["canonical"], preview["moves"]) == ("garden", [])
    assert {row["path"] for row in preview["blocked"]} == strays
    for reason in (error.value.reason, *(row["reason"] for row in preview["blocked"])):
        assert f"{NOTES}/Garden stands on disk" in reason
    assert error.value.code == "PATH_VARIANT_EXISTS"
    assert revision(served) == before and (served / DIAGRAM).is_file()

    # The person follows the advice, and nothing is split any more.
    (served / NOTES / "Garden").rename(served / NOTES / "garden")
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    assert (served / NOTES / "garden" / "first.md").is_file()
    assert path_variants.preview(served)["split_count"] == 0


def test_a_picture_lands_in_the_look_alike_that_only_a_stored_binary_without_its_file_holds(served, writer):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(f"{NOTES}/garden-plans/x.png", sha(b"x"), 1),)
    ))

    assert vault_module.respell_new_path(served, f"{NOTES}/gardenplans/y.png") == f"{NOTES}/garden-plans/y.png"


def test_a_picture_that_exists_as_asked_keeps_its_path(served, writer):  # noqa: F811
    needs_two_spellings(served)
    write.commit(writer, put(f"{NOTES}/garden/first.md", BODY))
    (name, *_rest) = _stray_files(served, f"{NOTES}/Garden")

    assert vault_module.respell_new_path(served, f"{NOTES}/Garden/{name}") == f"{NOTES}/Garden/{name}"
    assert vault_module.respell_new_path(served, f"{NOTES}/Garden/new.png") == f"{NOTES}/garden/new.png"


@pytest.mark.parametrize("leaf", ["p.md", "p.png"])
def test_a_move_that_only_respells_its_own_folder_may_choose_the_one_on_disk(served, writer, leaf):  # noqa: F811
    needs_two_spellings(served)
    source = f"{NOTES}/garden/Sub/{leaf}"
    if leaf == "p.md":
        write.commit(writer, put(source, BODY))
    else:
        _store_binary(served, writer, source)
    (served / NOTES / "Garden" / "sub").mkdir(parents=True)
    _stray_files(served, f"{NOTES}/Garden")

    lands = vault_module.respell_new_path(served, f"{NOTES}/Garden/Sub/{leaf}", replacing=source)

    assert lands == f"{NOTES}/Garden/sub/{leaf}"


@pytest.mark.parametrize("below", ["", "Sub/"], ids=["flat", "nested"])
def test_a_merge_of_a_stored_split_takes_its_binary_along(served, writer, below):  # noqa: F811
    needs_two_spellings(served)
    split = (f"{NOTES}/Garden/a.md", f"{NOTES}/Garden/c.md", f"{NOTES}/Garden/d.md", f"{NOTES}/garden/{below}b.md")
    for rel in split:  # both folders stood on the disk before the vault moved into the store
        (served / rel).parent.mkdir(parents=True, exist_ok=True)
        (served / rel).write_bytes(BODY)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in split),
    ))
    _store_binary(served, writer, f"{NOTES}/garden/{below}plan.bin")
    projecting = projector.Projector(served, run=lambda work: work(writer))
    projecting.run_pass()

    preview = path_variants.preview(served)
    result = path_variants.apply(served, plan_id=preview["plan_id"], why="merge the garden split")
    projecting.run_pass()

    assert (preview["splits"][0]["canonical"], preview["blocked"], result["skipped"]) == ("Garden", [], [])
    expected = {*split[:3], f"{NOTES}/Garden/{below}b.md", f"{NOTES}/Garden/{below}plan.bin"}
    assert _on_disk(served, f"{NOTES}/garden", f"{NOTES}/Garden") == expected
    assert _stored_below(served, f"{NOTES}/garden", f"{NOTES}/Garden") == expected


# -- one function answers which spelling is right ---------------------------------------------------

COMPOSED, DECOMPOSED = (unicodedata.normalize(form, "Café") for form in ("NFC", "NFD"))


def _merge(root, store_writer):
    """One preview, its apply, and the projector's pass that follows."""
    preview = path_variants.preview(root)
    result = path_variants.apply(root, plan_id=preview["plan_id"], why="merge the split")
    projector.Projector(root, run=lambda work: work(store_writer)).run_pass()
    return {**result, "preview": preview}


def _record_without_file(store_writer, rel):
    write.commit(store_writer, write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(rel, sha(b"x"), 1),)
    ))


@pytest.fixture
def empty_case_store(tmp_path):
    """An empty live store for merge checks that do not exercise migration."""
    from conftest import initialize_vault_state_offline

    from evermatter import state_migration
    from evermatter.collection_store import preview
    from evermatter.vault_store import migrate, rederive

    root = tmp_path / "vault"
    (root / NOTES).mkdir(parents=True)
    initialize_vault_state_offline(root, source="folder merge fixture")
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            migrate.create_owner_schema(tx)
            tx.execute(
                "INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                "VALUES (1, 'store', 1, 'now', 'test')"
            )
            rederive.record_derived_from_files(tx, 1)
        state_migration.record_vault_store_compatibility(root, authority_check=lambda: True, active=True)
        store_writer = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), store_writer, False))
        try:
            yield root, store_writer
        finally:
            preview._BOUND.reset(token)


def test_a_blocked_merge_cannot_open_a_new_stored_spelling(empty_case_store):
    root, store_writer = empty_case_store
    needs_two_spellings(root)
    preferred, other = f"{NOTES}/Insights", f"{NOTES}/insights"
    lost = f"{other}/lost.png"
    paths = {f"{other}/a.md", f"{other}/b.md"}
    write.commit(store_writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "test",
        puts=tuple(write.PagePut(rel, BODY) for rel in sorted(paths)),
        binaries=(write.BinaryRecord(lost, sha(b"x"), 1),),
    ))
    projecting = projector.Projector(root, run=lambda work: work(store_writer))
    projecting.run_pass()
    (root / preferred).mkdir(exist_ok=True)
    before = revision(root)
    assert mode.case_twins_now(root)["shown"] == []

    done = _merge(root, store_writer)

    assert "apply" not in done["preview"]
    assert done["preview"]["move_count"] == 0
    assert "Nothing will move" in done["preview"]["message"]
    assert done["outcome"] == "unchanged"
    assert done["moved_count"] == 0
    assert [(row["path"], row["code"]) for row in done["blocked"]] == [(lost, "MISSING_ORIGINAL")]
    assert _stored_below(root, other, preferred) == paths | {lost}
    assert mode.case_twins_now(root)["shown"] == []
    assert _merge(root, store_writer) == done
    assert revision(root) == before

    write.commit(store_writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "test", puts=(write.PagePut(f"{preferred}/c.md", BODY),),
    ))
    projecting.run_pass()
    split = mode.case_twins_now(root)["shown"]
    assert split

    done = _merge(root, store_writer)

    assert done["outcome"] == "partial"
    assert done["moved_count"] == 2
    assert mode.case_twins_now(root)["shown"] == split


def test_an_interrupted_merge_names_its_progress_and_finishes_on_repeat(empty_case_store, monkeypatch):
    from evermatter import maintenance_jobs

    root, store_writer = empty_case_store
    needs_two_spellings(root)
    preferred, other = f"{NOTES}/Insights", f"{NOTES}/insights"
    sources = [f"{other}/a.md", f"{other}/b.md"]
    write.commit(store_writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "test",
        puts=tuple(write.PagePut(rel, BODY) for rel in sources),
    ))
    projector.Projector(root, run=lambda work: work(store_writer)).run_pass()
    (root / preferred).mkdir(exist_ok=True)
    assert mode.case_twins_now(root)["shown"] == []

    holds = []
    in_hold = maintenance_jobs.in_hold

    def busy_at_second_move(root, operation, work):
        if operation == "path_variants_move":
            holds.append(operation)
            if len(holds) == 2:
                raise maintenance_jobs.HoldUnavailable("MUTATION_BUSY", "the vault stayed busy", "retry")
        return in_hold(root, operation, work)

    with monkeypatch.context() as held:
        held.setattr(maintenance_jobs, "in_hold", busy_at_second_move)
        done = _merge(root, store_writer)

    assert done["outcome"] == "partial"
    assert done["moved"] == [{"from": sources[0], "to": f"{preferred}/a.md"}]
    assert [row["path"] for row in done["skipped"]] == sources[1:]
    assert done["stopped"]["code"] == "MUTATION_BUSY"
    assert "repeat the merge" in done["stopped"]["reason"]
    assert mode.case_twins_now(root)["shown"]

    again = _merge(root, store_writer)

    assert again["moved"] == [{"from": sources[1], "to": f"{preferred}/b.md"}]
    assert mode.case_twins_now(root)["shown"] == []


def test_a_merge_keeps_the_empty_folder_of_a_picture_that_the_store_records(served, writer):  # noqa: F811
    """Defect: the clean-up read an empty `garden/` as a left-over, though the store holds a picture there. New
    pictures still steered to it, and `Garden/` then barred it."""
    needs_two_spellings(served)
    recorded = f"{NOTES}/garden/x.png"
    _record_without_file(writer, recorded)
    (served / NOTES / "garden").mkdir()
    strays = _stray_files(served, f"{NOTES}/Garden")

    done = _merge(served, writer)

    [split] = done["preview"]["splits"]
    assert (split["canonical"], done["preview"]["folders"]) == ("garden", [f"{NOTES}/Garden"])
    assert (done["outcome"], done["removed_folders"]) == ("committed", [f"{NOTES}/Garden"])
    assert _on_disk(served, f"{NOTES}/garden", f"{NOTES}/Garden") == {f"{NOTES}/garden/{name}" for name in strays}
    created = create_file.create_file(served, path=f"{NOTES}/Garden/drawing.svg", content="<svg/>")
    assert created.path == f"{NOTES}/garden/drawing.svg" and (served / created.path).is_file()


@pytest.mark.parametrize("held", ["page", "stray"])
def test_a_merge_keeps_the_folder_that_a_committed_move_still_has_to_fill(served, writer, held):  # noqa: F811
    """Defect: the clean-up removed the destination of a move whose rename was pending, so the file stayed at its old
    path and its record named the new one."""
    needs_two_spellings(served)
    source, target = f"{NOTES}/plan.png", f"{NOTES}/garden/plan.png"
    _store_binary(served, writer, source)
    (served / NOTES / "garden").mkdir()
    if held == "page":  # both folders stood on the disk before the store took the page
        (served / NOTES / "Garden").mkdir()
        (served / NOTES / "Garden" / "a.md").write_bytes(BODY)
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "split", puts=(write.PagePut(f"{NOTES}/Garden/a.md", BODY),)
        ))
    else:
        _stray_files(served, f"{NOTES}/Garden")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "move", binary_moves=(write.BinaryMove(source, target, sha(b"plan"), 4),)
    ))

    preview = path_variants.preview(served)
    result = path_variants.apply(served, plan_id=preview["plan_id"], why="merge the split")
    kept = (served / NOTES / "garden").is_dir()
    projector.Projector(served, run=lambda work: work(writer)).run_pass()

    assert kept and f"{NOTES}/garden" not in result["removed_folders"]
    assert (served / target).read_bytes() == b"plan" and not (served / source).exists()
    if held == "page":
        # `Garden/` is the fuller one on disk, so the picture folds into it once its file is there.
        [row] = preview["blocked"]
        assert (row["path"], row["code"]) == (target, "MISSING_ORIGINAL")
        assert _merge(served, writer)["moved_count"] == 1
    assert path_variants.preview(served)["split_count"] == 0
    [folder] = {rel.rsplit("/", 1)[0] for rel in _stored_below(served, f"{NOTES}/garden", f"{NOTES}/Garden")}
    assert (served / folder / "plan.png").read_bytes() == b"plan"


@pytest.mark.parametrize("form", ["declared", "composed"])
@pytest.mark.parametrize("right_holds", ["nothing", "a file"])
def test_a_merge_opens_the_right_spelling_that_only_the_disk_shows(served, writer, form, right_holds):  # noqa: F811
    """Defect: the choice was limited to the spellings that the store holds, so a stored decomposed name stayed
    canonical, no move could reach it, and an export refused the vault for good."""
    needs_two_spellings(served)
    right, other = (COMPOSED, DECOMPOSED) if form == "composed" else ("Insights", "insights")
    held = (f"{NOTES}/{other}/a.md", f"{NOTES}/{other}/Sub/b.md", f"{NOTES}/{other}/c.md")
    (served / NOTES / right).mkdir(exist_ok=True)
    strays = _stray_files(served, f"{NOTES}/{right}", count=1) if right_holds == "a file" else []
    for rel in held:
        (served / rel).parent.mkdir(parents=True, exist_ok=True)
        (served / rel).write_bytes(BODY)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))
    _store_binary(served, writer, f"{NOTES}/{other}/Sub/plan.bin")

    done = _merge(served, writer)
    for _again in range(2):  # the files leave the disk after the moves, so a later merge takes their empty folder
        last = _merge(served, writer)

    [split] = done["preview"]["splits"]
    assert (split["canonical"], done["skipped"], done["moved_count"]) == (right, [], 4)
    assert last["outcome"] == "unchanged" and not (served / NOTES / other).exists()
    expected = {f"{NOTES}/{right}/{leaf}" for leaf in ("a.md", "Sub/b.md", "c.md", "Sub/plan.bin")}
    assert _stored_below(served, f"{NOTES}/{right}", f"{NOTES}/{other}") == expected
    assert _on_disk(served, f"{NOTES}/{right}", f"{NOTES}/{other}") == expected | {
        f"{NOTES}/{right}/{name}" for name in strays
    }
    check_path_collisions([path.relative_to(served).as_posix() for path in served.rglob("*") if path.is_file()])


def test_only_the_merge_opens_a_spelling_beside_the_stored_one(served, writer):  # noqa: F811
    """A person's own move of one file out of a stored folder would leave a split; the merge folds the rest after it."""
    needs_two_spellings(served)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=tuple(write.PagePut(f"{NOTES}/insights/{leaf}.md", BODY) for leaf in ("a", "b")),
    ))
    (served / NOTES / "Insights").mkdir(exist_ok=True)
    before = revision(served)

    with pytest.raises(move_file.MoveFileError) as error:
        move_file.move_file(served, old_path=f"{NOTES}/insights/a.md", new_path=f"{NOTES}/Insights/a.md")

    assert error.value.code == case_check.COLLISION and revision(served) == before


@pytest.mark.parametrize("right, moved", [("Garden", 2), ("garden", 4)])
def test_a_merge_finishes_where_the_other_spelling_holds_a_split_of_its_own(served, writer, right, moved):  # noqa: F811
    """Defect: each move out of `garden/Sub/` was refused for `garden/sub/`, and each one back for the first.

    The fuller spelling is the right one, so the inner split lies once in the folder that folds and once in the
    folder that stays."""
    needs_two_spellings(served)
    held = (
        *(f"{NOTES}/Garden/{name}.md" for name in ("a", "d", "e")),
        f"{NOTES}/garden/Sub/b.md", f"{NOTES}/garden/sub/c.md",
        *(f"{NOTES}/garden/{name}.md" for name in ("f", "g") if right == "garden"),
    )
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))

    done = _merge(served, writer)

    assert (done["outcome"], done["moved_count"], done["skipped"]) == ("committed", moved, [])
    [folder] = {rel.rsplit("/", 1)[0] for rel in _stored_below(served, f"{NOTES}/garden", f"{NOTES}/Garden")
                if rel.endswith(("/b.md", "/c.md"))}
    assert folder.startswith(f"{NOTES}/{right}/")
    assert path_variants.preview(served)["split_count"] == 0


@pytest.mark.parametrize("split", SPLITS)
def test_every_spelling_of_a_stored_split_lands_in_the_folder_that_the_merge_keeps(served, writer, split):  # noqa: F811
    """Defect: a spelling that the split did not hold went to the first of its folders in sorted order."""
    folders, right = SPLITS[split]
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split",
        puts=tuple(
            write.PagePut(f"{NOTES}/{name}/{index}-{number}.md", BODY)
            for index, (name, count) in enumerate(folders.items()) for number in range(count)
        ),
    ))

    [row] = [row for row in path_variants.preview(served)["splits"] if row["canonical"] in folders]
    landed = {
        asked: (
            vault_module.respell_new_path(served, f"{NOTES}/{asked}/new.md"),
            vault_module.respell_new_path(served, f"{NOTES}/{asked}", leaf_is_folder=True),
        )
        for asked in askable(folders)
    }

    assert row["canonical"] == right
    assert landed == {asked: (f"{NOTES}/{right}/new.md", f"{NOTES}/{right}") for asked in landed}


def test_a_merge_takes_the_folder_below_from_the_store_and_not_from_the_disk(served, writer):  # noqa: F811
    """Defect: a page that a merge moved into `Shed/` counted its own `Sub/` as chosen. With more files on disk there,
    the page was sent beside the stored `Shed/sub/` and refused, while the preview called `sub` the right one."""
    needs_two_spellings(served)
    held = (*(f"{NOTES}/Shed/{name}.md" for name in ("x", "y", "z")), f"{NOTES}/Shed/sub/a.md", f"{NOTES}/shed/Sub/b.md")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split", puts=tuple(write.PagePut(rel, BODY) for rel in held),
    ))
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    strays = _stray_files(served, f"{NOTES}/Shed/Sub")

    done = _merge(served, writer)

    assert {(row["parent"], row["canonical"]) for row in done["preview"]["splits"]} == {
        (NOTES, "Shed"), (f"{NOTES}/Shed", "sub"),
    }
    assert {move["to"] for move in done["preview"]["moves"]} == {
        f"{NOTES}/Shed/sub/{name}" for name in ("b.md", *strays)
    }
    assert (done["outcome"], done["moved_count"], done["skipped"]) == ("committed", 1 + len(strays), [])
    assert _stored_below(served, f"{NOTES}/Shed", f"{NOTES}/shed") == {
        *held[:4], *(f"{NOTES}/Shed/sub/{name}" for name in ("b.md", *strays)),
    }


@pytest.mark.parametrize("card", [False, True], ids=["alone", "with its card"])
def test_a_stored_picture_whose_file_is_missing_is_named_and_its_folder_stays(served, writer, card):  # noqa: F811
    """Defect: the merge read the stored pages only. It left the picture's record behind, said that it was done and
    listed no split, while the doctor still counted one."""
    needs_two_spellings(served)
    lost = f"{NOTES}/garden/lost.png"
    # More entries than `garden/` has with its picture and card, so the pictureless folder is the right one.
    held = (*(f"{NOTES}/Garden/{name}.md" for name in ("a", "b", "d", "e")), f"{NOTES}/garden/c.md")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "split",
        puts=tuple(write.PagePut(rel, BODY) for rel in (*held, *([f"{lost}.md"] if card else []))),
        binaries=(write.BinaryRecord(lost, sha(b"x"), 1),),
    ))
    projector.Projector(served, run=lambda work: work(writer)).run_pass()

    first, second = _merge(served, writer), _merge(served, writer)

    left = {lost, f"{lost}.md"} if card else {lost}
    assert first["moved_count"] == 1
    for done in (first, second):
        assert {row["path"] for row in done["preview"]["blocked"]} == left
        assert {row["code"] for row in done["preview"]["blocked"]} == {"MISSING_ORIGINAL"}
        assert [split["canonical"] for split in done["preview"]["splits"]] == ["Garden"]
    assert second["outcome"] == "unchanged" and "next" in second
    assert _stored_below(served, f"{NOTES}/garden") == left


def test_a_refusal_names_the_folder_that_bars_the_stored_one(served, writer):  # noqa: F811
    """Defect: a create in `Garden/` was told to use `Garden`, the spelling that it had asked for."""
    needs_two_spellings(served)
    write.commit(writer, put(f"{NOTES}/garden/first.md", BODY))
    (served / NOTES / "Garden").mkdir()

    refusals, before = [], [revision(served)]
    with pytest.raises(CreateFileError) as created:
        create_file.create_file(served, path=f"{NOTES}/Garden/drawing.svg", content="<svg/>")
    refusals.append((created.value.code, created.value.reason))
    after = [revision(served)]

    write.commit(writer, put("Knowledge Base/Evidence/garden/shared/first.md", BODY))
    (served / "Knowledge Base/Evidence/Garden").mkdir(parents=True)
    before.append(revision(served))
    with pytest.raises(preserve.PreserveError) as preserved:
        preserve.preserve(served, scope="Garden", category="shared", filename="seed.png", content_base64="eA==")
    refusals.append((preserved.value.code, preserved.value.reason))
    after.append(revision(served))

    for (code, reason), barring in zip(refusals, (f"{NOTES}/Garden", "Knowledge Base/Evidence/Garden"), strict=True):
        assert code == "PATH_VARIANT_EXISTS"
        assert f"{barring} stands on disk in place of the stored folder" in reason and "use that spelling" not in reason
    assert after == before
