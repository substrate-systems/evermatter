"""What a move into the store and a rollback do to each file, tested without a service or a lease.

The command tests live in `test_vault_store_migration.py`; these cover one file at a time.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from evermatter import __main__ as cli
from evermatter import commands, held_fs, lexstore
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope
from evermatter.vault_store import (
    default_migration,
    migrate,
    projection,
    projector,
    read,
    relationship_files,
    relationships,
    rollback,
)

ALPHA = "Knowledge Base/Notes/Alpha.md"
KEEPER = "Knowledge Base/Notes/Keeper.md"
RENAMED = "Knowledge Base/Notes/Harbour keeper.md"
COPY = "Knowledge Base/Notes/Alpha (held).md"
PAGE = b"---\ntitle: Alpha\ntype: note\n---\n\n# Alpha\n\nA harbour walk.\n"
LINES = ["### Stored relationships", "- Incoming supports for page: 1", f"- page \u00b7 supports from {KEEPER}#watch"]


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    (root / ALPHA).parent.mkdir(parents=True)
    (root / ALPHA).write_bytes(PAGE)
    return root


def keep_relations(root, *anchors, target=ALPHA, source=KEEPER):
    """Write the relations file of an absent page of which each unit in ``anchors`` supports ``target``."""
    units = [relationships.UnitIdentity(f"unit-{anchor}", source, anchor) for anchor in anchors]
    far = target if isinstance(target, relationships.UnitIdentity) else None
    end = {"target_page_path": target} if far is None else {"target_unit_id": far.id}
    edges = [
        relationships.BoundRelationship(
            relationships.Relationship(f"edge-{unit.anchor}", unit.id, "supports", **end), unit, far)
        for unit in units
    ]
    (root / relationship_files.path_for(source)).write_bytes(
        b"".join(relationship_files.lines(source, 1, units, edges)))


def loaded(root, page=ALPHA, *, stale=()):
    """The page body that the move would store, after the load named the pages in ``stale`` as out of date."""
    staged = migrate.Staged()
    with connection.staging_store(root.parent / "staged.sqlite") as conn:
        migrate._load_files(root, conn, staged, 1)
        assert staged.stale_blocks == dict(stale)
        return conn.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone()[0]


def refused(root, *pages):
    """The refusal of the load and of the checks, which a move runs before it writes anything."""
    with pytest.raises(OpError) as load:
        loaded(root)
    with pytest.raises(OpError) as checks:
        migrate._refuse_unaccounted_blocks(root, pages or [ALPHA])
    assert (checks.value.code, checks.value.message) == (load.value.code, load.value.message)
    return load.value


@pytest.mark.parametrize(("counted", "held"), [
    ("- Incoming supports for page: 1", ()),
    ("- Incoming supports for page: 3", ("another-watch", "watch")),
    ("- Incoming refines for page: 1", ("watch",)),
    ("- Outgoing supports for page: 1", ("watch",)),
    ("- Incoming supports for walk: 1", ("watch",)),
], ids=["no-relations-file", "more-than-the-files", "another-type", "another-direction", "another-anchor"])
def test_a_block_that_counts_relationships_the_relations_files_lack_is_refused(vault, counted, held):
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, [LINES[0], counted, LINES[2]]))
    if held:
        keep_relations(vault, *held)
    error = refused(vault)
    assert error.code == "VAULT_STORE_RELATIONS_MISSING"
    assert ALPHA in error.message and "stays in files" in error.message
    assert "cannot be accounted for from this vault's" in error.message
    assert "relations files that belong to it" in error.remediation
    assert "evermatter:relations-end" in error.remediation


@pytest.mark.parametrize(("anchor", "source"), [
    ("watch", RENAMED), ("another-watch", KEEPER),
], ids=["renamed-source-page", "changed-source-anchor"])
def test_a_block_that_names_the_other_end_as_it_was_is_reported_and_loads(vault, anchor, source):
    """The store projects a page again when a relationship starts or ends, not when its other end is renamed."""
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, anchor, source=source)
    assert migrate._refuse_unaccounted_blocks(vault, [ALPHA]) == {ALPHA: ALPHA}
    assert loaded(vault, stale={ALPHA: ALPHA}) == PAGE


@pytest.mark.parametrize("copy", [
    COPY, "Knowledge Base/Notes/Alpha (conflicted copy 2026-01-01).md", "Knowledge Base/Notes/ALPHA-2.md",
], ids=["held", "sync-conflict", "other-case"])
def test_a_copy_beside_its_page_is_reported_and_loads(vault, copy):
    """A sync conflict or a held edit leaves the page's bytes, block included, beside the page.

    The store never takes over the conflict copies of Syncthing, whose name holds `.sync-conflict-`.
    """
    for page in (ALPHA, copy):
        (vault / page).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, "watch")
    assert migrate._refuse_unaccounted_blocks(vault, [ALPHA, copy]) == {copy: ALPHA}
    assert loaded(vault, copy, stale={copy: ALPHA}) == PAGE


@pytest.mark.parametrize("locators", [
    ("another-watch",), ("another-watch", "watch"), (),
], ids=["unrelated-locator", "one-matching-locator", "no-locators"])
def test_a_copy_with_locators_must_match_one_of_its_pages_relationships(vault, locators):
    keep_relations(vault, "watch")
    lines = LINES[:2] + [LINES[2].replace("#watch", f"#{anchor}") for anchor in locators]
    (vault / COPY).write_bytes(relationship_files.splice_block(PAGE, lines))
    if locators and "watch" not in locators:
        with pytest.raises(OpError, match="VAULT_STORE_RELATIONS_MISSING"):
            migrate._refuse_unaccounted_blocks(vault, [ALPHA, COPY])
        assert refused(vault, ALPHA, COPY).details == {"pages": [COPY], "count": 1}
    else:
        assert migrate._refuse_unaccounted_blocks(vault, [ALPHA, COPY]) == {COPY: ALPHA}
        assert loaded(vault, COPY, stale={COPY: ALPHA}) == PAGE


def keep_both_directions(root, page):
    """Give ``page``, which is gone, one relationship in each direction; returns the block that it had."""
    walk = relationships.UnitIdentity("unit-walk", page, "walk")
    refines = relationships.BoundRelationship(
        relationships.Relationship("edge-walk", walk.id, "refines", target_page_path=KEEPER), walk, None)
    (root / relationship_files.path_for(page)).write_bytes(
        b"".join(relationship_files.lines(page, 1, [walk], [refines])))
    keep_relations(root, "watch", target=page)
    return [LINES[0], LINES[1], "- Outgoing refines for walk: 1", LINES[2], f"- walk \u00b7 refines to {KEEPER}"]


def held_ends(root, *, stale=()):
    """The ends of each relationship that the store holds once the vault is loaded."""
    staged = migrate.Staged()
    with connection.staging_store(root.parent / "ends.sqlite") as conn:
        migrate._load_files(root, conn, staged, 1)
        assert staged.stale_blocks == dict(stale)
        return [(bound.source.parent_path, bound.source.anchor, bound.relationship.relation_type, bound.target_path)
                for bound in relationships.outgoing_for_paths(conn, (ALPHA, KEEPER))]


ENDS_OF_ALPHA = [(ALPHA, "walk", "refines", KEEPER), (KEEPER, "watch", "supports", ALPHA)]


def test_the_store_holds_the_relationships_of_a_page_that_is_gone(vault):
    keep_both_directions(vault, ALPHA)
    (vault / ALPHA).unlink()
    assert held_ends(vault) == ENDS_OF_ALPHA


@pytest.mark.parametrize("moved", [
    "Knowledge Base/Notes/Beta.md", "Knowledge Base/Walks/Alpha.md", "Knowledge Base/_trash/2026-01-01/Alpha.md",
], ids=["renamed", "another-folder", "trashed"])
def test_a_page_that_a_person_renamed_or_deleted_is_reported_and_loads(vault, moved):
    """The block goes along with the page, and the relations files stay with the path that the page had."""
    block = keep_both_directions(vault, ALPHA)
    (vault / ALPHA).unlink()
    (vault / moved).parent.mkdir(parents=True, exist_ok=True)
    (vault / moved).write_bytes(relationship_files.splice_block(PAGE, block))
    assert migrate._refuse_unaccounted_blocks(vault, [moved]) == {moved: ALPHA}
    assert loaded(vault, moved, stale={moved: ALPHA}) == PAGE
    assert held_ends(vault, stale={moved: ALPHA}) == ENDS_OF_ALPHA


def test_one_gone_page_covers_only_one_block(vault):
    block = keep_both_directions(vault, ALPHA)
    (vault / ALPHA).unlink()
    moved = RENAMED
    extra = moved.replace(".md", " (copy).md")
    for page in (moved, extra):
        (vault / page).write_bytes(relationship_files.splice_block(PAGE, block))

    with pytest.raises(OpError, match="VAULT_STORE_RELATIONS_MISSING"):
        migrate._refuse_unaccounted_blocks(vault, [moved, extra])
    error = refused(vault, moved, extra)
    assert error.details == {"pages": [moved], "count": 1}
    assert "one block" in error.message
    assert "extra copy" in error.remediation

    (vault / moved).write_bytes(PAGE)
    matches = migrate._refuse_unaccounted_blocks(vault, [moved, extra])
    assert migrate._stale_blocks_report(matches)["matched_paths"] == {extra: ALPHA}
    assert held_ends(vault, stale={extra: ALPHA}) == ENDS_OF_ALPHA


def test_a_page_that_is_gone_does_not_cover_a_block_that_names_none_of_its_other_ends(vault):
    """Links to deleted pages are common, so an equal count alone does not show that this page was that one."""
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, "another-watch", target="Knowledge Base/Notes/Gone.md", source=RENAMED)
    error = refused(vault)
    assert error.code == "VAULT_STORE_RELATIONS_MISSING" and ALPHA in error.message


@pytest.mark.parametrize("other", [
    "Knowledge Base/Notes/Beta.md", COPY, "Knowledge Base/Alpha.md",
], ids=["another-name", "longer-name", "another-folder"])
def test_a_block_that_only_an_unrelated_page_covers_is_refused(vault, other):
    """Most pages have an incoming relationship, so the counts of another page prove nothing about this one."""
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    (vault / other).write_bytes(PAGE)
    keep_relations(vault, "another-watch", "watch", target=other)
    error = refused(vault)
    assert error.code == "VAULT_STORE_RELATIONS_MISSING" and ALPHA in error.message


@pytest.mark.parametrize(("page", "other"), [("Alphabet", "Alpha"), ("Week 10", "Week 1"), ("Week 1a", "week 1")])
def test_a_page_whose_name_goes_on_with_a_letter_or_digit_is_no_copy(vault, page, other):
    (vault / ALPHA).unlink()
    page, other = (f"Knowledge Base/Notes/{name}.md" for name in (page, other))
    for path in (page, other):
        (vault / path).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, "watch", target=other)
    assert refused(vault, page, other).details == {"pages": [page], "count": 1}


def test_a_block_that_two_pages_cover_only_together_is_refused(vault):
    """The page is a copy of neither, although the name of each one starts its name."""
    first, second, page = ALPHA, COPY, "Knowledge Base/Notes/Alpha (held) 2.md"
    (vault / second).write_bytes(PAGE)
    (vault / page).write_bytes(relationship_files.splice_block(
        PAGE, [LINES[0], LINES[1], "- Incoming supports for walk: 1", LINES[2]]))
    walk = relationships.UnitIdentity("unit-walk", second, "walk")
    keep_relations(vault, "watch", target=first)
    keep_relations(vault, "another-watch", target=walk, source=RENAMED)
    error = refused(vault, ALPHA, page)
    assert error.code == "VAULT_STORE_RELATIONS_MISSING" and page in error.message


def test_a_copy_in_another_folder_is_refused_until_its_block_is_removed(vault):
    copy = "Knowledge Base/Alpha (held).md"
    for page in (ALPHA, copy):
        (vault / page).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, "watch")
    error = refused(vault, ALPHA, copy)
    assert error.details == {"pages": [copy], "count": 1}
    assert "remove the block" in error.remediation

    (vault / copy).write_bytes(PAGE)
    assert migrate._refuse_unaccounted_blocks(vault, [ALPHA, copy]) == {}
    assert loaded(vault, copy) == PAGE


def test_the_report_of_blocks_that_are_out_of_date_is_a_count_and_the_first_pages():
    pages = [f"Knowledge Base/Notes/{number:03}.md" for number in range(200)]
    report = migrate._stale_blocks_report(dict.fromkeys(pages, ALPHA))
    assert report["count"] == 200
    assert 0 < len(report["pages"]) <= 20 and report["pages"] == pages[: len(report["pages"])]
    assert report["matched_paths"] == dict.fromkeys(report["pages"], ALPHA)


@pytest.mark.parametrize("held", [("watch",), ("another-watch", "watch")], ids=["same", "older-than-the-files"])
def test_a_block_that_the_relations_files_account_for_leaves_the_page_that_a_person_wrote(vault, held):
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    keep_relations(vault, *held)
    assert migrate._refuse_unaccounted_blocks(vault, [ALPHA]) == {}
    assert loaded(vault) == PAGE


def test_every_block_that_the_store_renders_is_accounted_for_by_the_files_it_writes(vault):
    """A copy or backup of a store-mode folder: unit and page targets, an absent target, both directions."""
    watch, walk = (relationships.UnitIdentity(f"unit-{name}", page, name) for page, name in (
        (KEEPER, "watch"), (ALPHA, "walk")))
    edges = [relationships.Relationship(f"edge-{number}", source, kind, unit, page) for number, (source, kind, unit, page) in
             enumerate([(watch.id, "supports", walk.id, None), (watch.id, "refines", None, ALPHA),
                        (watch.id, "supports", None, "Knowledge Base/Notes/Gone.md"), (walk.id, "supports", watch.id, None),
                        (walk.id, "refines", None, ALPHA)])]
    units = {unit.id: unit for unit in (watch, walk)}
    (vault / KEEPER).write_bytes(PAGE)
    for unit in units.values():
        bound = [relationships.BoundRelationship(edge, unit, units.get(edge.target_unit_id))
                 for edge in edges if edge.source_unit_id == unit.id]
        (vault / relationship_files.path_for(unit.parent_path)).write_bytes(
            b"".join(relationship_files.lines(unit.parent_path, 1, [unit], bound)))
    with connection.staging_store(vault.parent / "rendered.sqlite") as conn:
        migrate._load_files(vault, conn, migrate.Staged(), 1)
        for page in (ALPHA, KEEPER):
            rendered = list(relationship_files.projection_lines(conn, page))
            assert len(rendered) >= 5, rendered
            (vault / page).write_bytes(relationship_files.splice_block(PAGE, rendered))
    migrate._refuse_unaccounted_blocks(vault, [ALPHA, KEEPER])
    assert loaded(vault) == PAGE


@pytest.fixture
def checked(vault, monkeypatch):
    """Run the move's checks as its owner, without the lease coordinator that they ask for."""
    monkeypatch.setattr(migrate.availability, "require_supported_lease", lambda: None)

    def run(**options):
        with library_scope():
            return migrate.preflight(vault, creates_store=True, **options)

    return run


def test_the_checks_beside_a_running_service_read_only_the_pages_that_the_index_shows_with_a_block(
    vault, checked, monkeypatch,
):
    """The plan has one minute while requests wait, so it cannot read each page; the move itself does."""
    plain, late = COPY, "Knowledge Base/Notes/Late.md"
    (vault / plain).write_bytes(PAGE)
    projected = relationship_files.splice_block(PAGE, LINES)
    (vault / ALPHA).write_bytes(projected)
    (vault / "Outside.md").write_bytes(projected)  # The index can hold a page that the store does not own.
    keep_relations(vault, "watch")
    lexstore.search_bm25(vault, "harbour", 3, scope="vault", repair=True)
    pages = []
    read_page = migrate.vault.read_disk_bytes_without_pinning
    monkeypatch.setattr(migrate.vault, "read_disk_bytes_without_pinning", lambda path: (
        pages.append(path.name) if path.suffix == ".md" else None) or read_page(path))

    assert checked(while_serving=True)["pages"] == 2
    assert pages == ["Alpha.md"]
    pages.clear()
    checked()
    assert sorted(pages) == ["Alpha (held).md", "Alpha.md"]

    # A page that the index does not know yet is no answer for the plan, and the move refuses it before it starts.
    (vault / late).write_bytes(projected)
    (vault / ALPHA).write_bytes(PAGE)
    (vault / relationship_files.path_for(KEEPER)).unlink()
    checked(while_serving=True)
    with pytest.raises(OpError) as move:
        checked()
    (vault / ALPHA).write_bytes(projected)
    with pytest.raises(OpError) as plan:
        checked(while_serving=True)
    assert move.value.code == plan.value.code == "VAULT_STORE_RELATIONS_MISSING"


def test_the_checks_beside_a_running_service_leave_the_blocks_to_the_move_without_an_index(vault, checked):
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    assert checked(while_serving=True)["pages"] == 1


def test_a_search_for_the_heading_of_a_block_finds_the_page_that_carries_it(vault):
    """The Cloud runbook sends the owner of a cell to this search, because the refusal there names no page."""
    (vault / ALPHA).write_bytes(relationship_files.splice_block(PAGE, LINES))
    (vault / COPY).write_bytes(PAGE)
    with library_scope():
        found = commands.op_ask_memory(vault, query="Stored relationships", rerank=False)
    assert [hit["path"] for hit in found["hits"]] == [ALPHA]


def test_a_rolled_back_vault_with_relations_files_and_no_blocks_loads(vault):
    keep_relations(vault, "watch")
    migrate._refuse_unaccounted_blocks(vault, [ALPHA])
    assert loaded(vault) == PAGE


def test_a_block_between_two_lines_that_would_join_is_refused(vault):
    keep_relations(vault, "watch")
    projected = relationship_files.splice_block(PAGE.rstrip(b"\n"), LINES)
    (vault / ALPHA).write_bytes(projected + b"A line below the block.\n")
    error = refused(vault)
    assert error.code == "VAULT_STORE_RELATIONS_BLOCK_JOINS" and ALPHA in error.message

    # The remedy: an empty line directly after the block.
    (vault / ALPHA).write_bytes(projected + b"\nA line below the block.\n")
    assert loaded(vault) == PAGE.rstrip(b"\n") + b"\nA line below the block.\n"


def test_an_edited_block_names_its_page_and_what_to_do(vault):
    projected = relationship_files.splice_block(PAGE, LINES)
    (vault / ALPHA).write_bytes(projected.replace(b"supports from", b"supports  from"))
    error = refused(vault)
    assert error.code == "RELATIONS_BLOCK_EDITED"
    assert ALPHA in error.message and "run the move again" in error.remediation


EDIT = PAGE + b"An edit that the inspection found.\n"
LATER = PAGE + b"A save that came after it.\n"


@pytest.fixture
def exporting(vault, tmp_path, monkeypatch):
    """Run the export step of a rollback on ``found``; ``during`` runs once the export has read the person's files."""
    destination = tmp_path / "export"
    with connection.staging_store(tmp_path / "store.sqlite") as conn:
        migrate._load_files(vault, conn, migrate.Staged(), 1)
        conn.commit()
        monkeypatch.setattr(read, "snapshot", lambda *_args, **_options: nullcontext(SimpleNamespace(connection=conn)))
        write_file = projection.write_file

        def run(found, during=lambda: None, authority=lambda: None):
            pending = [during]

            def exported(target_root, rel, body, *, durable):
                result = write_file(target_root, rel, body, durable=durable)
                if rel == "export.json" and pending:
                    pending.pop()()
                return result

            monkeypatch.setattr(projection, "write_file", exported)
            report, _ = rollback._export(
                vault, conn, destination, found, why="back to files", revision=1, activation_id="one",
                authority_check=authority)
            return SimpleNamespace(directory=destination, report=report,
                                   summary=json.loads((destination / "export.json").read_bytes()))

        yield SimpleNamespace(run=run, conn=conn, directory=destination)


def projected(conn, page):
    """Record the file at ``page`` as the projector's own."""
    conn.execute("INSERT INTO store_manifest(path, sha256, size, mtime_ns, revision) VALUES (?, ?, 1, 1, 1)",
                 (ALPHA, hashlib.sha256(page.read_bytes()).hexdigest()))


def slots(root):
    return sorted((root / ALPHA).parent.glob(".*.held"))


def test_each_new_folder_of_an_export_is_flushed_before_the_original_is_replaced(vault, exporting, monkeypatch):
    """A power loss after the replacement may not take the export's new folders, and the edit with them."""
    (vault / ALPHA).write_bytes(EDIT)
    flush, flushed = projection._sync_directory, []
    monkeypatch.setattr(projection, "_sync_directory", lambda folder: flushed.append(folder) or flush(folder))
    summaries = []
    exporting.run(rollback.Findings(edited=[ALPHA]), lambda: summaries.append(list(flushed)))
    held = exporting.directory / "held" / ALPHA
    before = summaries[0]
    assert {exporting.directory.parent, *held.parents} - {*exporting.directory.parent.parents} <= {*before}
    # A folder that was there already is not flushed again for a file below it.
    assert before.count(exporting.directory.parent) == 1


def test_a_write_that_need_not_be_durable_flushes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(projection, "_sync_directory", lambda _folder: pytest.fail("flushed"))
    assert projection.write_file(tmp_path, "new/folder/page.md", PAGE, durable=False).read_bytes() == PAGE


def test_a_rollback_keeps_a_save_that_lands_after_it_read_the_edit(vault, exporting):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    done = exporting.run(rollback.Findings(edited=[ALPHA]), lambda: page.write_bytes(LATER))
    assert page.read_bytes() == PAGE
    assert (done.directory / "held" / ALPHA).read_bytes() == EDIT
    assert [path.read_bytes() for path in done.directory.rglob("changed/**/Alpha.md")] == [LATER]
    assert done.summary["changed_during_rollback"] == [ALPHA] and done.report["changed_during_rollback"] == 1
    assert slots(vault) == [] and done.summary["pages_custody"] == {}


def test_a_rollback_keeps_a_save_over_a_page_with_a_relationships_block(vault, exporting):
    page = vault / ALPHA
    page.write_bytes(relationship_files.splice_block(PAGE, LINES))
    projected(exporting.conn, page)
    done = exporting.run(rollback.Findings(projected_blocks=[ALPHA]), lambda: page.write_bytes(LATER))
    assert page.read_bytes() == PAGE
    assert [path.read_bytes() for path in done.directory.rglob("changed/**/Alpha.md")] == [LATER]


@pytest.mark.parametrize("found", ["edited", "projected"])
def test_a_rollback_without_a_later_save_leaves_only_the_stored_page(vault, exporting, found):
    page = vault / ALPHA
    page.write_bytes(EDIT if found == "edited" else relationship_files.splice_block(PAGE, LINES))
    page.chmod(0o640)
    if found == "projected":
        projected(exporting.conn, page)
    done = exporting.run(rollback.Findings(**{"edited" if found == "edited" else "projected_blocks": [ALPHA]}))
    assert page.read_bytes() == PAGE
    if os.name != "nt":
        assert page.stat().st_mode & 0o777 == 0o640
    assert slots(vault) == [] and not (done.directory / "changed").exists()
    assert (done.summary["changed_during_rollback"], done.summary["pages_custody"]) == ([], {})


def test_a_save_after_the_file_moved_keeps_its_path_and_the_stored_page_goes_to_the_export(vault, exporting, monkeypatch):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    take = projector.take_into_custody

    def save_after(filesystem, rel, custody):
        take(filesystem, rel, custody)
        page.write_bytes(LATER)

    monkeypatch.setattr(projector, "take_into_custody", save_after)
    done = exporting.run(rollback.Findings(edited=[ALPHA]))
    assert page.read_bytes() == LATER
    assert (done.directory / "not-installed" / ALPHA).read_bytes() == PAGE
    assert done.summary["not_installed"] == [ALPHA] and slots(vault) == []


def test_a_file_that_returns_at_a_deleted_path_keeps_it(vault, exporting):
    page = vault / ALPHA
    page.unlink()
    done = exporting.run(rollback.Findings(deleted=[ALPHA]), lambda: page.write_bytes(LATER))
    assert page.read_bytes() == LATER
    assert (done.directory / "not-installed" / ALPHA).read_bytes() == PAGE


def test_a_writer_that_still_holds_the_moved_file_keeps_its_bytes(vault, exporting, monkeypatch):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    publish = projector._publish
    with page.open("ab", buffering=0) as editor:
        def write_during(*args, **options):
            # A kill here leaves the bytes in the slot that the export already names.
            named = json.loads((exporting.directory / "export.json").read_bytes())["pages_custody"]
            assert (vault / named[ALPHA]).read_bytes() == EDIT
            editor.write(b"Typed while the page was replaced.\n")
            return publish(*args, **options)

        monkeypatch.setattr(projector, "_publish", write_during)
        done = exporting.run(rollback.Findings(edited=[ALPHA]))
    assert page.read_bytes() == PAGE
    slot = vault / done.summary["pages_custody"][ALPHA]
    assert slot.read_bytes() == EDIT + b"Typed while the page was replaced.\n"


@pytest.mark.parametrize("step", ["take_into_custody", "observe", "_publish"])
def test_a_page_that_cannot_be_installed_goes_back_and_stops_the_rollback(vault, exporting, monkeypatch, step):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    take = projector.take_into_custody

    def refused(*args, **_options):
        if args[1:2] == (ALPHA,) or step == "observe":
            raise held_fs.HeldFsError("IO_REFUSED", "no space")
        return take(*args)

    monkeypatch.setattr(projector, step, refused)
    with pytest.raises(OpError) as error:
        exporting.run(rollback.Findings(edited=[ALPHA]))
    assert error.value.code == "VAULT_STORE_PAGE_REFUSED" and ALPHA in error.value.message
    assert page.read_bytes() == EDIT and slots(vault) == []


@pytest.mark.parametrize("stopped", [
    connection.CollectionStoreError("COLLECTION_STORE_LEASE_LOST", "another process took over"), KeyboardInterrupt(),
], ids=["lost-lease", "interrupt"])
def test_a_page_goes_back_when_the_rollback_stops_after_the_file_moved(vault, exporting, stopped):
    page = vault / ALPHA
    page.write_bytes(EDIT)

    def authority():
        if slots(vault):
            assert not page.exists()
            raise stopped

    with pytest.raises(type(stopped)) as error:
        exporting.run(rollback.Findings(edited=[ALPHA]), authority=authority)
    assert error.value is stopped
    assert page.read_bytes() == EDIT and slots(vault) == []
    assert json.loads((exporting.directory / "export.json").read_bytes())["pages_custody"] == {}


def test_a_refusal_over_a_newer_save_says_that_the_save_stays_and_the_slot_is_older(vault, exporting, monkeypatch):
    page = vault / ALPHA
    page.write_bytes(EDIT)

    def refused(*_args, **_options):
        page.write_bytes(LATER)
        raise held_fs.HeldFsError("IO_REFUSED", "no space")

    monkeypatch.setattr(projector, "_publish", refused)
    with pytest.raises(OpError) as error:
        exporting.run(rollback.Findings(edited=[ALPHA]))
    assert error.value.code == "VAULT_STORE_PAGE_REFUSED"
    assert page.read_bytes() == LATER
    (slot,) = slots(vault)
    assert slot.read_bytes() == EDIT and slot.name in error.value.remediation
    assert "newer" in error.value.remediation and "must stay" in error.value.remediation
    assert "older" in error.value.remediation and "move it back" not in error.value.remediation


def test_a_refusal_after_the_install_does_not_call_the_stores_version_a_newer_save(vault, exporting, monkeypatch):
    """The step after the install can fail too. The file at the path is then the store's, and the edit is in the slot."""
    page = vault / ALPHA
    page.write_bytes(EDIT)

    def refused(*_args):
        assert page.read_bytes() == PAGE
        raise held_fs.HeldFsError("IO_REFUSED", "the disk went away")

    monkeypatch.setattr(projector, "_installed", refused)
    with pytest.raises(OpError) as error:
        exporting.run(rollback.Findings(edited=[ALPHA]))
    assert error.value.code == "VAULT_STORE_PAGE_REFUSED"
    (slot,) = slots(vault)
    assert slot.read_bytes() == EDIT and slot.name in error.value.remediation
    assert "newer, or it is the store's version" in error.value.remediation


@pytest.mark.parametrize("later", [LATER, None], ids=["saved-by-rename", "removed"])
def test_a_file_that_an_editor_replaces_right_after_the_install_does_not_stop_the_rollback(
    vault, exporting, monkeypatch, later,
):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    installed = projector._installed

    def edited(*args):
        assert page.read_bytes() == PAGE
        if later is None:
            page.unlink()
        else:
            (saved := page.with_name("saved.tmp")).write_bytes(later)
            os.replace(saved, page)
        return installed(*args)

    monkeypatch.setattr(projector, "_installed", edited)
    done = exporting.run(rollback.Findings(edited=[ALPHA]))
    assert (page.read_bytes() if page.exists() else None) == later
    assert (done.directory / "not-installed" / ALPHA).read_bytes() == PAGE
    assert done.summary["not_installed"] == [ALPHA] and slots(vault) == []
    assert (done.directory / "held" / ALPHA).read_bytes() == EDIT


def test_a_full_disk_does_not_hide_why_a_page_was_refused(vault, exporting, monkeypatch):
    page = vault / ALPHA
    page.write_bytes(EDIT)

    def full(*_args, **_options):
        raise OSError(errno.ENOSPC, "no space")

    def refused(*_args, **_options):
        monkeypatch.setattr(projection, "write_file", full)
        raise held_fs.HeldFsError("IO_REFUSED", "no space")

    monkeypatch.setattr(projector, "_publish", refused)
    with pytest.raises(OpError) as error:
        exporting.run(rollback.Findings(edited=[ALPHA]))
    assert error.value.code == "VAULT_STORE_PAGE_REFUSED" and ALPHA in error.value.message
    assert page.read_bytes() == EDIT and slots(vault) == []


def test_a_file_deleted_after_the_inspection_returns_as_the_stored_page(vault, exporting):
    page = vault / ALPHA
    page.write_bytes(EDIT)
    done = exporting.run(rollback.Findings(edited=[ALPHA]), page.unlink)
    assert page.read_bytes() == PAGE and done.summary["held_deletes"] == [ALPHA]


@pytest.mark.parametrize(("arguments", "code", "said"), [
    ([], "VAULT_STORE_RELATIONS_JOINED", "VAULT_STORE_RELATIONS_JOINED: the page cannot move. Put one empty line there."),
    (["--json"], "VAULT_STORE_RELATIONS_JOINED",
     "VAULT_STORE_RELATIONS_JOINED: Run `evermatter store-mode migrate --dry-run` in a private terminal, with the service's environment, for details. "
     f"If it finds nothing, {default_migration.OWNER_MOVE_STEPS}, which shows the whole reason."),
    # The dry run does not ask the coordinator, so a pointer to it alone would lead nowhere.
    (["--json"], "WRITER_COORDINATOR_UNAVAILABLE",
     "WRITER_COORDINATOR_UNAVAILABLE: Check the coordinator URL, credentials, and service health; reads remain available."),
], ids=["for-a-person", "for-the-service", "for-the-service-with-a-fixed-remedy"])
def test_the_managed_move_says_what_a_person_can_do_about_a_refusal(tmp_path, monkeypatch, capsys, arguments, code, said):
    """An upgrade shows only this text, so without the remedy a person learns the fault and not the way on."""
    def refuse(_root, *, why):
        raise OpError(code, "the page cannot move.", "Put one empty line there.")

    monkeypatch.setattr(cli, "_run_offline_state_migration", lambda **_options: SimpleNamespace(state_dir=tmp_path))
    monkeypatch.setattr(cli, "_offline_vault_root", lambda _vault: tmp_path)
    monkeypatch.setattr(default_migration, "migrate_by_default", refuse)
    assert cli.main([
        "maintain", "--vault", str(tmp_path), "--migrate-state", "--offline", "--migrate-store-default", *arguments,
    ]) == 1
    shown = capsys.readouterr()
    text = json.loads(shown.out)["error"]["message"] if arguments else shown.err
    assert text.strip().removeprefix("Error: ") == said
