"""Sensitivity lineage reads a link that gives the last parts of a path as a reader does: `[[Spring/visit]]` names
`Notes/Clinic/Spring/visit.md`, so the item that cites it holds its classes.

OpenSpec derive-sensitivity-lineage, "A claim names every stored item that answers to its lookup keys". The policy
is the one of `test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager, nullcontext

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import CLINIC as CLINIC_PAGE
from test_sensitivity_lineage import (
    DIGEST,
    FOLLOW_UP,
    HEALTH,
    LABELLED,
    OPEN,
    OWNER,
    REVIEW,
    SUMMARY,
    TWIN,
    UNLABELLED,
    assess,
    back_off,
    cites,
    classes,
    delete,
    note,
    reads_as_fresh,
    retired_entries,
    settle_lineage,
    settle_once,
    withheld_from_external,
)
from test_vault_store_migration import build_indexes, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, doctor, epistemic_graph, kbdir, memory_refs, sensitivity_classes
from evermatter.governance import store
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, importer, projector, rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

#: Two folders below `Notes`, so `Spring/visit` is neither the page's path in the vault nor its path in the store.
CLINIC = "Knowledge Base/Notes/Clinic"
SPRING, SUMMER, AUTUMN, WINTER = (f"{CLINIC}/{season}/visit.md" for season in ("Spring", "Summer", "Autumn", "Winter"))
SCAN, REMOVED_SCAN = f"{CLINIC}/Scans/chart.png", f"{CLINIC}/Scans/sketch.png"
#: A page, and a page in another folder whose path ends in the first page's path below the managed root.
TOWN_PLAN, GARDEN_PLAN = "Knowledge Base/Notes/Town/plan.md", "Knowledge Base/Projects/Garden/Notes/Town/plan.md"
PLAIN = note("title: Harbour Walk\ntype: note\n")
GARDEN = note(f"title: Garden Plan\ntype: note\n{HEALTH}\n")
#: It embeds one file by a trailing path and the other by its full path.
SPRING_WITH_SCANS = note(
    f"title: Spring Visit\ntype: note\n{HEALTH}\n", f"![[Scans/chart.png]]\n\n![[{REMOVED_SCAN}]]\n",
)
VIDEO = "Knowledge Base/Evidence/Video/clip.mp4"
FRAME = f"{VIDEO}.frames/scene-001.jpg.md"
#: Markdown files on disk that lineage reads and the store does not own.
OUTSIDE = ("Reference/Harbour/Tides/log.md", "Knowledge Base/Records/Harbour/Buoys/log.md")


def record_scan(root, bound, path=SCAN):
    raw = b"fixture image"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(raw)
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "record scan",
        binaries=(write.BinaryRecord(path, hashlib.sha256(raw).hexdigest(), len(raw)),),
    ))


def delete_scan(bound, path=SCAN):
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "remove scan", binary_deletes=(write.BinaryDelete(path),),
    ))


def move(bound, source, target):
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "move", moves=(write.PageMove(source, target),)))


def test_a_citation_by_a_trailing_path_takes_the_class_of_each_page_that_it_fits(stored, writer):  # noqa: F811
    """Defect: a page that cites a health page by the last parts of its path reaches a caller from whom the health
    page is withheld."""
    restrict_external(stored, HEALTH)
    named_by_a_labelled_page = "Knowledge Base/Notes/Town/Harbour/plan.md"
    notes = "Knowledge Base/Notes"
    citers = {
        f"{notes}/Body.md": note("title: Body\ntype: note\n", "## Relations\n\n- cites [[Spring/visit]]\n"),
        f"{notes}/Field.md": cites("Field", "Spring/visit"),
        # Obsidian ignores letter case and one `.md` extension. The reader takes off a second one.
        f"{notes}/Spelling.md": cites("Spelling", "spring/Visit.MD"),
        f"{notes}/Doubled.md": cites("Doubled", "Spring/visit.md.md"),
        # Two pages fit, and only one of them is labelled. A reader resolves this link to none of them.
        f"{notes}/Shared.md": cites("Shared", "Autumn/visit"),
    }
    open_pages = {
        # Part of a folder name is no trailing path, and this longer path fits the open page alone.
        f"{notes}/Cut.md": cites("Cut", "pring/visit"),
        f"{notes}/Longer.md": cites("Longer", "Garden/Autumn/visit"),
        f"{notes}/Garden/Autumn/visit.md": note("title: Garden Visit\ntype: note\n"),
        OPEN: PLAIN,
    }
    commit(writer, {
        SPRING: LABELLED,
        AUTUMN: note('title: Autumn Visit\ntype: note\nsensitivity: [health]\nsuperseded_by: ["[[Harbour/plan]]"]\n'),
        named_by_a_labelled_page: note("title: Harbour Plan\ntype: note\n"),
        **citers,
        **open_pages,
    })

    for path in (*citers, named_by_a_labelled_page):
        assert classes(stored, path) == ("health",), path
    assert withheld_from_external(stored, [*citers, named_by_a_labelled_page, *open_pages]) == {
        *citers, named_by_a_labelled_page,
    }
    reads_as_fresh(stored)


def test_an_image_embedded_by_a_trailing_path_takes_and_gives_the_class(stored, writer):  # noqa: F811
    """Defect: the scan that a health page embeds as `![[Scans/chart.png]]` downloads to a caller from whom the page
    is withheld, and so does the note that cites the scan."""
    restrict_external(stored, HEALTH)
    record_scan(stored, writer)
    commit(writer, {
        SPRING: note(f"title: Spring Visit\ntype: note\n{HEALTH}\n", "![[Scans/chart.png]]\n"),
        SUMMARY: cites("Visit Summary", "Scans/chart.png"),
        OPEN: PLAIN,
    })
    settle_lineage(stored, writer)

    assert sensitivity_lineage.file_classes(stored, SCAN) == ("health",)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    reads_as_fresh(stored)

    delete_scan(writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}


def test_a_move_a_new_page_and_a_delete_change_what_a_trailing_path_names(stored, writer):  # noqa: F811
    """Defect: a page that comes to fit a stored link after the link was written gives the citer no class, or a
    delete releases the citer."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        SUMMER: LABELLED,
        SUMMARY: cites("Visit Summary", "Spring/visit"),
        DIGEST: cites("Visit Digest", "Winter/visit"),
        OPEN: PLAIN,
    })
    citers = [SUMMARY, DIGEST, OPEN]
    assert withheld_from_external(stored, citers) == set()

    move(writer, SUMMER, SPRING)
    assert withheld_from_external(stored, citers) == {SUMMARY}
    commit(writer, {WINTER: note(f"title: Winter Visit\ntype: note\n{HEALTH}\n")})
    assert withheld_from_external(stored, citers) == {SUMMARY, DIGEST}

    # A move away keeps the earlier name, and a delete keeps the class under every name, as for a bare name.
    moved = "Knowledge Base/Archive/visit.md"
    move(writer, SPRING, moved)
    assert withheld_from_external(stored, citers) == {SUMMARY, DIGEST}
    delete(writer, moved)
    delete(writer, WINTER)
    commit(writer, {SPRING: UNLABELLED, WINTER: note("title: Winter Visit\ntype: note\n")})
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [*citers, SPRING, WINTER]) == {SUMMARY, DIGEST}
    reads_as_fresh(stored)


def test_a_citation_by_a_full_path_names_that_page_alone(stored, writer):  # noqa: F811
    """Defect: a page that cites an open page by its full path is withheld, because the path of a health page in
    another folder ends in the same folders and name."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        TOWN_PLAN: note("title: Town Plan\ntype: note\n"),
        GARDEN_PLAN: GARDEN,
        SPRING: LABELLED,
        SUMMARY: cites("Visit Summary", TOWN_PLAN.removesuffix(".md")),
        REVIEW: note("title: Visit Review\ntype: note\n", f"## Relations\n\n- cites [[{TOWN_PLAN}]]\n"),
        DIGEST: cites("Visit Digest", SPRING.removesuffix(".md")),
        # A shorter text fits both plans, so it takes the classes of both.
        TWIN: cites("Visit Twin", "Notes/Town/plan"),
    })
    citers = [SUMMARY, REVIEW, DIGEST, TWIN]
    assert withheld_from_external(stored, citers) == {DIGEST, TWIN}

    # The answer stays when the named page moves, and when it goes.
    away, private_away = "Knowledge Base/Archive/town.md", "Knowledge Base/Archive/visit.md"
    move(writer, TOWN_PLAN, away)
    move(writer, SPRING, private_away)
    assert withheld_from_external(stored, citers) == {DIGEST, TWIN}
    delete(writer, away)
    delete(writer, private_away)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, citers) == {DIGEST, TWIN}

    commit(writer, {TOWN_PLAN: note(f"title: Town Plan\ntype: note\n{HEALTH}\n")})
    assert withheld_from_external(stored, citers) == set(citers)
    reads_as_fresh(stored)


def append_linked_record(root, bound, target):
    from test_collection_store_writer import CID, manifest_text

    with request_scope(OWNER):
        guards = bound.inspect_collection(CID)["lifecycle_guards"]
        bound.revise_collection(CID, manifest_text=manifest_text().replace(
            "    count: {type: integer}\n", "    count: {type: integer}\n    about: {type: link, relation: cites}\n",
        ), why="declare a source link", **guards)
        bound.append_record(CID, item={"title": "Clinic follow-up", "about": f"[[{target}]]"},
                            item_key=FOLLOW_UP, why="capture")
        settle_lineage(root, bound)
    return CID


def test_a_record_that_links_a_trailing_path_is_withheld_with_the_page(served, writer):  # noqa: F811
    """Defect: a Records row whose link field cites a health page by the last parts of its path reaches the caller."""
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    commit(writer, {SPRING: LABELLED})
    collection = append_linked_record(served, writer, "Spring/visit")

    with request_scope(EXTERNAL):
        query = record_memory(served, "query", collection=collection)
    assert "Clinic follow-up" not in str(query)
    assert query["total_matched"] >= 1, "the caller still reads the collection's other rows"


def naming_proof(bound):
    """What the store records about the naming pass, or None."""
    row = bound.connection.execute("SELECT value FROM store_meta WHERE key = 'sensitivity_name_rule'").fetchone()
    return None if row is None else row[0]


def named(bound):
    """Whether the store proves that its lineage follows the naming rule of this release."""
    return naming_proof(bound) is not None and sensitivity_lineage._name_position(bound.connection) is None


@contextmanager
def earlier_release(monkeypatch, *, first_store=None):
    """Save, derive and serve as a release before the trailing paths does. It writes the same rows by its own names, and
    it neither asks for the naming proof nor writes it back. `first_store` has never met a later release."""
    finish, keys_now = sensitivity_lineage._finish, sensitivity_lineage.claim_keys

    def finish_without_the_proof(batch, **kept):
        batch.named = None
        finish(batch, **kept)

    def claim_keys(value):
        keys = keys_now(value)
        if any(key.startswith("\x00") for key in keys):
            return keys  # a ref
        return frozenset(epistemic_graph.dependency_lookup_keys(str(value or "").strip()))

    if first_store is not None:
        with first_store.handle.transaction() as tx:
            for (name,) in tx.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                      "AND name LIKE 'sensitivity_name_rule_%'").fetchall():
                tx.execute(f"DROP TRIGGER {name}")
            tx.execute("DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'")
    with monkeypatch.context() as earlier:
        # It gave an item no trailing path as a name, and it gave a full path the key of its part below the root too.
        earlier.setattr(sensitivity_lineage, "_path_names",
                        lambda path: set(epistemic_graph.dependency_keys_for_page(path, None)))
        earlier.setattr(sensitivity_lineage, "claim_keys", claim_keys)
        earlier.setattr(sensitivity_lineage, "_finish", finish_without_the_proof)
        earlier.setattr(sensitivity_lineage, "_name_position", lambda conn: None)
        yield


def finish_upgrade(root, bound):
    """Run the store thread's lineage ticks and registry batches until both are idle; the registry passes that ended."""
    finished = 0
    for _ in range(300):
        lineage, registry = settle_once(root, bound), rederive.settle(root, bound)
        finished += registry == rederive.DONE
        if lineage == registry == rederive.IDLE:
            return finished
    raise AssertionError(f"the upgrade still had work due after 300 rounds: {lineage}, {registry}")


@pytest.mark.parametrize("pass_left_half_done", [False, True])
def test_a_store_of_an_earlier_release_gets_the_names_of_this_release(
    stored, writer, monkeypatch, pass_left_half_done,  # noqa: F811
):
    """Defect: a store that an earlier release derived keeps serving the citing pages after the upgrade. That holds also
    when the earlier release stopped in the middle of a registry pass, and for removed items."""
    restrict_external(stored, HEALTH)
    notes = "Knowledge Base/Notes"
    citers = {
        SUMMARY: cites("Visit Summary", "Spring/visit"),
        DIGEST: cites("Visit Digest", "Scans/chart.png"),
        REVIEW: cites("Visit Review", "Autumn/visit"),
        f"{notes}/Sketch.md": cites("Sketch", "Scans/sketch.png"),
    }
    route = f"{notes}/Route.md"
    open_pages = {
        OPEN: PLAIN,
        TOWN_PLAN: note("title: Town Plan\ntype: note\n"),
        route: cites("Route", TOWN_PLAN.removesuffix(".md")),
        # A removed health page had the title `TCP/IP`. A title is no path, so its last part names nothing.
        f"{notes}/Addresses.md": cites("Addresses", "ip"),
    }
    pages = [*citers, TWIN, *open_pages]
    protocols = f"{notes}/Protocols.md"
    with earlier_release(monkeypatch, first_store=writer):
        record_scan(stored, writer)
        record_scan(stored, writer, REMOVED_SCAN)
        commit(writer, {
            SPRING: SPRING_WITH_SCANS,
            AUTUMN: LABELLED,
            WINTER: note("title: Winter Visit\ntype: note\nsensitivity: [helth]\n"),
            GARDEN_PLAN: GARDEN,
            protocols: note(f"title: TCP/IP\ntype: note\n{HEALTH}\n"),
            TWIN: cites("Visit Twin", "Winter/visit"),
            **citers,
            **open_pages,
        })
        settle_lineage(stored, writer)
        for path in (AUTUMN, WINTER, protocols):
            delete(writer, path)
        delete_scan(writer, REMOVED_SCAN)
        settle_lineage(stored, writer)
        assert withheld_from_external(stored, pages) == set()
        if pass_left_half_done:
            with writer.handle.transaction() as tx:
                (head,) = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
                rederive.record_overlay_change(tx, head)
                rederive._set(tx, rederive.PASS, json.dumps(
                    {"target": head, "after": "zzzz", **rederive._generation()},
                ))

    # Until every item is named, a caller under the class scope gets the retry outcome, and the owner reads as before.
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, pages)
    assert classes(stored, SPRING) == ("health",)

    # The new naming rule starts no registry pass. A pass that was left half done ends, and its cursor names no
    # category limit, so the pages that it had derived may miss categories: the short pass of the limit follows.
    assert finish_upgrade(stored, writer) == 2 * int(pass_left_half_done)
    # The earlier release also gave the full path in `route` a key that the longer path of a health page fits. The page
    # stays withheld until it is derived again.
    assert withheld_from_external(stored, pages) == {*citers, TWIN, route}
    commit(writer, {route: cites("Route", TOWN_PLAN.removesuffix(".md")) + b"The path by the harbour.\n"})
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, pages) == {*citers, TWIN}
    for path in citers:
        assert classes(stored, path) == ("health",), path
    assert classes(stored, TWIN) == (sensitivity_classes.UNKNOWN,)
    reads_as_fresh(stored)

    # The owner can assess the name that the citer uses, and the removal counts it.
    with request_scope(OWNER):
        (removed,) = sensitivity_lineage.owner_view(stored)["retired_unreadable_items"]
    assert [name["citers"] for name in removed["names"] if name["name"] == "winter/visit"] == [1]
    (unresolved,) = writer.connection.execute(
        "SELECT unresolved FROM sensitivity_removals WHERE unresolved > 0",
    ).fetchone()
    assert unresolved == len(removed["names"])


def seasonal_citers():
    """Pages that cite two pages and two files by a trailing path, which only this release follows."""
    return {
        SUMMARY: cites("Visit Summary", "Spring/visit"),
        DIGEST: cites("Visit Digest", "Scans/chart.png"),
        REVIEW: cites("Visit Review", "Autumn/visit"),
        TWIN: cites("Visit Twin", "Scans/sketch.png"),
    }


def upgrade_again(root, bound, citers):
    """The newer release refuses filtered reads until it has named every item, with no registry pass."""
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(root, [*citers, OPEN])
    assert finish_upgrade(root, bound) == 0
    assert withheld_from_external(root, [*citers, OPEN]) == set(citers)
    assert named(bound)
    assert sensitivity_lineage.compare_with_fresh(root)["missing_count"] == 0


@pytest.mark.parametrize("upgrade", [False, True])
def test_each_kind_of_item_and_each_spelling_gives_its_class_by_a_trailing_path(
    served, writer, monkeypatch, upgrade,  # noqa: F811
):
    """Defect: a page that cites a frame, a file that the store does not own or a Records row's page by a trailing path
    is served, in a new store or after the upgrade."""
    restrict_external(served, HEALTH)
    notes = "Knowledge Base/Notes"
    citers = {
        SUMMARY: cites("Visit Summary", "clip.mp4.frames/scene-001.jpg"),
        DIGEST: cites("Visit Digest", "Tides/log"),
        REVIEW: cites("Visit Review", "Buoys/log"),
        f"{notes}/Upper.md": cites("Upper", "Spring/visit.MD"),
        f"{notes}/Doubled.md": cites("Doubled", "Spring/visit.md.md"),
    }
    row = f"{notes}/Row.md"
    with earlier_release(monkeypatch, first_store=writer) if upgrade else nullcontext():
        for path in OUTSIDE:
            (served / path).parent.mkdir(parents=True, exist_ok=True)
            (served / path).write_bytes(note(f"title: Harbour Log\ntype: note\n{HEALTH}\n"))
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(path,)))
        commit(writer, {
            SPRING: LABELLED,
            f"{VIDEO}.md": note(f"title: Clinic Recording\ntype: source\n{HEALTH}\n"),
            FRAME: note(f"title: Frame\ntype: source\nparent_media: {VIDEO}\n"),
            OPEN: PLAIN,
            **citers,
        })
        append_linked_record(served, writer, "Clinic Visit")
        (view,) = writer.connection.execute(
            "SELECT view_path FROM item_rows WHERE item_key = ?", (FOLLOW_UP,),
        ).fetchone()
        commit(writer, {row: cites("Row", "/".join(view.removesuffix(".md").split("/")[-2:]))})
        with writer.handle.transaction() as tx:  # the page of the row moves, so its earlier path is only a prior name
            tx.execute("UPDATE item_rows SET view_path = ? WHERE item_key = ?",
                       (f"{view.rsplit('/', 1)[0]}/Moved.md", FOLLOW_UP))
        settle_lineage(served, writer)
        if upgrade:
            assert withheld_from_external(served, [*citers, row]) == set(), "the earlier release serves each of them"
    finish_upgrade(served, writer)

    assert withheld_from_external(served, [*citers, row, OPEN]) == {*citers, row}
    assert sensitivity_lineage.compare_with_fresh(served)["missing_count"] == 0


def trash_page(root, bound, _patch):
    with request_scope(OWNER):
        commands.op_delete(root, AUTUMN, confirm=True, force_orphan=True)


def trash_folder(root, bound, _patch):
    with request_scope(OWNER):
        commands.op_delete(root, AUTUMN.rsplit("/", 1)[0], confirm=True, recursive=True, force_orphan=True)


def rename_outside(root, bound, patch):
    """A person moves the file in a file manager, and the importer finds it by its bytes."""
    patch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    projector.Projector(root, run=lambda work: work(bound)).run_pass()
    moved = "Knowledge Base/Archive/visit.md"
    (root / moved).parent.mkdir(parents=True, exist_ok=True)
    (root / AUTUMN).rename(root / moved)
    report = importer.Importer(root, run=lambda work: work(bound)).import_paths([AUTUMN, moved])
    assert report.moved == {moved: AUTUMN}, report


def move_and_remove(root, bound, _patch):
    moved = "Knowledge Base/Archive/visit.md"
    move(bound, AUTUMN, moved)
    derivation.drain(root, bound)
    delete(bound, moved)


@pytest.mark.parametrize("during_the_pass", [False, True])
@pytest.mark.parametrize("leave", [trash_page, trash_folder, rename_outside, move_and_remove])
def test_a_page_that_left_its_path_gives_its_class_to_the_pages_that_cite_that_path(
    served, writer, monkeypatch, leave, during_the_pass,  # noqa: F811
):
    """Defect: a health page goes to the trash or moves. Only its earlier name holds the old path, the upgrade does not
    cut that path, and the page that cites it by a trailing path is served."""
    restrict_external(served, HEALTH)
    with earlier_release(monkeypatch, first_store=writer):
        commit(writer, {AUTUMN: LABELLED, REVIEW: cites("Visit Review", "Autumn/visit"), OPEN: PLAIN})
        settle_lineage(served, writer)
        if not during_the_pass:
            leave(served, writer, monkeypatch)
            derivation.drain(served, writer)
            settle_lineage(served, writer)
        assert withheld_from_external(served, [REVIEW]) == set(), "the earlier release serves the citer"
    if during_the_pass:
        with monkeypatch.context() as slow:
            slow.setattr(sensitivity_lineage, "NAME_ITEMS", 1)
            assert sensitivity_lineage.settle(served, writer) == rederive.ADVANCED
        leave(served, writer, monkeypatch)
        derivation.drain(served, writer)
    upgrade_again(served, writer, {REVIEW: None})
    assert doctor._check_sensitivity_lineage(served).status == "pass", "the old path is still a name of the page"


def test_a_page_that_keeps_failing_stays_unproven_through_the_upgrade(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the upgrade counts a page that cannot be indexed as proven from its new bytes and its old graph rows. A
    delete then keeps no class of what the new bytes cite, and the page that cites it is served."""
    restrict_external(stored, HEALTH)
    with earlier_release(monkeypatch, first_store=writer):
        commit(writer, {
            CLINIC_PAGE: LABELLED,
            SUMMARY: note("title: Visit Summary\ntype: note\n"),
            DIGEST: cites("Visit Digest", "Visit Summary"),
            OPEN: PLAIN,
        })
        settle_lineage(stored, writer)
        with monkeypatch.context() as paused:
            paused.setattr(derivation, "committed", lambda *_arguments: None)
            commit(writer, {SUMMARY: note(
                "title: Visit Summary\ntype: note\n", "## Relations\n\n- cites [[Clinic Visit]]\n",
            )})
        back_off(writer, SUMMARY, attempts=derivation.ATTEMPTS)

    settle_lineage(stored, writer)
    assert named(writer), "a page that fails does not stop the pass"
    assert classes(stored, SUMMARY) is None
    assert withheld_from_external(stored, [SUMMARY, DIGEST, OPEN]) == {SUMMARY, DIGEST}

    delete(writer, SUMMARY)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}


@pytest.mark.parametrize("to_trash", [False, True])
def test_a_label_with_a_date_as_its_key_withholds_that_page_and_its_citers_alone(
    served, writer, to_trash,  # noqa: F811
):
    """Defect: the owner's copy of such a label cannot be written, so the page is never indexed and its delete fails."""
    restrict_external(served, HEALTH)
    commit(writer, {
        TWIN: note("title: Visit Twin\ntype: note\nsensitivity:\n  2026-03-01: health\n"),
        SUMMARY: cites("Visit Summary", "Visit Twin"),
        OPEN: PLAIN,
    })
    settle_lineage(served, writer)
    assert classes(served, TWIN) == (sensitivity_classes.UNKNOWN,)
    assert withheld_from_external(served, [TWIN, SUMMARY, OPEN]) == {TWIN, SUMMARY}

    if to_trash:
        with request_scope(OWNER):
            commands.op_delete(served, TWIN, confirm=True, force_orphan=True)
        derivation.drain(served, writer)
    else:
        delete(writer, TWIN)
    settle_lineage(served, writer)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
    if not to_trash:
        assert "2026" in str(retired_entries(served)[TWIN]), "the owner sees the label that the page had"


@pytest.mark.parametrize(("link", "label"), [
    ("Spring/visit.MD", "[health]"), ("Spring/visit.md.md", "[health]"), ("Spring/visit.MD", "[helth]"),
])
def test_a_removed_page_gives_its_class_to_the_page_that_its_link_with_a_suffix_named(
    stored, writer, monkeypatch, link, label,  # noqa: F811
):
    """Defect: a private page names the page that replaces it by `[[Spring/visit.MD]]` and is removed before the
    upgrade. The earlier release kept that claim with `.md` in its key, so the named page is served."""
    restrict_external(stored, HEALTH)
    with earlier_release(monkeypatch, first_store=writer):
        commit(writer, {
            SPRING: note("title: Spring Visit\ntype: note\n"),
            AUTUMN: note(f'title: Autumn Visit\ntype: note\nsensitivity: {label}\nsuperseded_by: ["[[{link}]]"]\n'),
            OPEN: PLAIN,
        })
        settle_lineage(stored, writer)
        delete(writer, AUTUMN)
        settle_lineage(stored, writer)
        assert withheld_from_external(stored, [SPRING]) == set(), "the earlier release serves the named page"
    upgrade_again(stored, writer, {SPRING: None})


@pytest.mark.parametrize("leaves", [False, True])
def test_a_tick_that_is_out_of_time_stops_between_the_citers_of_one_item(
    stored, writer, monkeypatch, leaves,  # noqa: F811
):
    """Defect: one item that many pages cite holds the store until each of them has its class. Or it leaves in between,
    and the pages that were still to come are served."""
    restrict_external(stored, HEALTH)
    citers = {path: cites(f"Plan {number}", "Spring/visit")
              for number, path in enumerate((SUMMARY, DIGEST, REVIEW, TWIN))}
    with earlier_release(monkeypatch, first_store=writer):
        commit(writer, {SPRING: LABELLED, OPEN: PLAIN, **citers})
        settle_lineage(stored, writer)
        assert withheld_from_external(stored, list(citers)) == set()

    monkeypatch.setattr(sensitivity_lineage, "NAME_CLAIMS", 1)
    linked = [0]
    while linked[-1] < 2:
        assert sensitivity_lineage.settle(stored, writer, deadline=0.0) == rederive.ADVANCED
        linked.append(writer.connection.execute(
            "SELECT COUNT(*) FROM sensitivity_edges WHERE lookup_key = 'spring/visit'",
        ).fetchone()[0])
    assert linked[-2:] == [1, 2], "each tick ends after one citer"
    if leaves:
        delete(writer, SPRING)
        derivation.drain(stored, writer)
    upgrade_again(stored, writer, citers)


def test_a_pass_goes_on_where_it_stopped_and_a_write_of_an_earlier_release_starts_it_again(
    stored, writer, monkeypatch,  # noqa: F811
):
    """Defect: the pass holds the store for the whole vault. Or it stops halfway, the earlier release saves a page by
    its own names, and the next upgrade goes on behind that page and serves the page that cites it."""
    restrict_external(stored, HEALTH)
    winter = "Knowledge Base/Notes/Winter Plans.md"
    citers = {**seasonal_citers(), winter: cites("Winter Plans", "Winter/visit")}
    with earlier_release(monkeypatch, first_store=writer):
        record_scan(stored, writer)
        record_scan(stored, writer, REMOVED_SCAN)
        commit(writer, {SPRING: SPRING_WITH_SCANS, AUTUMN: LABELLED, OPEN: PLAIN, **citers})
        settle_lineage(stored, writer)
        delete(writer, AUTUMN)
        delete_scan(writer, REMOVED_SCAN)
        settle_lineage(stored, writer)

    monkeypatch.setattr(sensitivity_lineage, "NAME_ITEMS", 2)
    reached = []
    for _ in range(3):
        assert sensitivity_lineage.settle(stored, writer) == rederive.ADVANCED
        reached.append(sensitivity_lineage._name_position(writer.connection))
    assert [step for step, _ in reached] == [0, 0, 0]
    assert reached == sorted(reached) and len(set(reached)) == 3, "each tick starts behind the items of the last one"
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, [OPEN])
    check = doctor._check_sensitivity_lineage(stored)
    assert check.details["missing_count"] and check.status == "warn", "the pass that still runs gives those classes"
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert sensitivity_lineage.owner_sentence(view) == (
        "Connectors cannot read pages yet because an update is still checking which pages and files a shortened link "
        "names; they can again once it finishes."
    )

    with earlier_release(monkeypatch):
        commit(writer, {WINTER: note(f"title: Winter Visit\ntype: note\n{HEALTH}\n")})
        assert withheld_from_external(stored, [winter]) == set(), "its names fit no trailing path"
    assert naming_proof(writer) is None
    upgrade_again(stored, writer, citers)


def test_an_upgrade_after_a_revert_names_what_the_earlier_release_wrote(stored, writer, monkeypatch):  # noqa: F811
    """Defect: after a finished pass and a revert, the earlier release names what it saves and removes by its own rule.
    The next upgrade runs no pass and serves the pages that cite those pages and files by a trailing path."""
    restrict_external(stored, HEALTH)
    citers = seasonal_citers()
    commit(writer, {OPEN: PLAIN, **citers})
    settle_lineage(stored, writer)

    with earlier_release(monkeypatch):
        record_scan(stored, writer)
        record_scan(stored, writer, REMOVED_SCAN)
        commit(writer, {SPRING: SPRING_WITH_SCANS, AUTUMN: LABELLED})
        settle_lineage(stored, writer)
        delete(writer, AUTUMN)
        delete_scan(writer, REMOVED_SCAN)
        assert finish_upgrade(stored, writer) == 0
        assert withheld_from_external(stored, [*citers, OPEN]) == set()
    upgrade_again(stored, writer, citers)


@pytest.mark.parametrize("removed", [
    LABELLED,
    # Its class comes from a page whose save still waits, so the delete stores no class, only a removal to resolve.
    cites("Autumn Visit", "Spring Visit"),
    cites("Autumn Visit", "Spring/visit.MD"),
    cites("Autumn Visit", "Spring/visit.md.md"),
])
def test_a_page_that_an_earlier_release_removed_before_it_derived_it_gives_its_class(
    stored, writer, monkeypatch, removed,  # noqa: F811
):
    """Defect: the earlier release saves and deletes a page before it derives the page. It writes only the names that
    the page leaves, so the next upgrade misses them and serves the page that cites it by a trailing path."""
    restrict_external(stored, HEALTH)
    citers = {REVIEW: cites("Visit Review", "Autumn/visit")}
    commit(writer, {OPEN: PLAIN, **citers})
    settle_lineage(stored, writer)

    with earlier_release(monkeypatch), monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {SPRING: note(f"title: Spring Visit\ntype: note\n{HEALTH}\n"), AUTUMN: removed})
        delete(writer, AUTUMN)
    derivation.drain(stored, writer)
    upgrade_again(stored, writer, citers)


def test_each_write_of_this_release_keeps_the_naming_proof(served, writer):  # noqa: F811
    """Defect: a save, a delete or an assessment of this release withdraws the proof. The store then refuses filtered
    reads and names all its items again after each one."""
    restrict_external(served, HEALTH)
    rule = naming_proof(writer)
    assert named(writer), "a new store follows the rule from the start"
    record_scan(served, writer)
    commit(writer, {
        SPRING: SPRING_WITH_SCANS,
        WINTER: note("title: Winter Visit\ntype: note\nsensitivity: [helth]\n"),
        OPEN: PLAIN,
        **seasonal_citers(),
    })
    assert naming_proof(writer) == rule
    settle_lineage(served, writer)
    append_linked_record(served, writer, "Spring/visit")
    assert naming_proof(writer) == rule
    move(writer, SPRING, SUMMER)
    for path in (SUMMER, WINTER):
        delete(writer, path)
        assert naming_proof(writer) == rule, path
    delete_scan(writer)
    assert naming_proof(writer) == rule
    settle_lineage(served, writer)
    assess(served, ["health"], name_id=retired_entries(served)[WINTER]["names"][0]["name_id"])
    settle_lineage(served, writer)
    assert naming_proof(writer) == rule


def test_the_naming_proof_needs_every_trigger(stored, writer):  # noqa: F811
    """Defect: a store whose tables an earlier release created again keeps the proof but not the triggers, so the
    writes of that release leave the proof in place."""
    restrict_external(stored, HEALTH)
    commit(writer, {OPEN: PLAIN})
    triggers = [name for (name,) in writer.connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sensitivity_name_rule_%'",
    )]
    assert len(triggers) == 4
    for name in triggers:
        with writer.handle.transaction() as tx:
            tx.execute(f"DROP TRIGGER {name}")
        upgrade_again(stored, writer, {})


def test_a_batch_that_ends_early_leaves_no_naming_proof(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a batch fails after it wrote an item, its caller commits, and the store still proves the rule."""
    commit(writer, {SPRING: LABELLED})
    assert named(writer)

    def fail(*_arguments, **_named):
        raise RuntimeError("the batch ends early")

    with writer.handle.transaction() as tx, monkeypatch.context() as broken:
        broken.setattr(sensitivity_lineage, "_finish", fail)
        with pytest.raises(RuntimeError, match="ends early"):
            sensitivity_lineage.derive_pages(tx, stored, [SPRING], sensitivity_lineage.stored_page_source(tx))
    assert naming_proof(writer) is None


@pytest.mark.parametrize(("layout", "path", "from_title"), [
    (kbdir.Layout.NESTED, "knowledge base/notes/scans/chart.png", set()),
    # Without a root folder, nothing tells a removed file's path from a title with a slash, so both are cut.
    (kbdir.Layout.ROOT, "notes/scans/chart.png", {"tcp/ip", "ip"}),
])
def test_a_removed_file_gets_its_trailing_paths_under_each_layout(monkeypatch, layout, path, from_title):
    """Defect: in a vault without a root folder, the upgrade leaves a removed file's class under its full path alone,
    and a page that cites the file by a trailing path is served."""
    monkeypatch.setattr(kbdir, "_BOUND", kbdir.Managed(layout))
    assert "scans/chart.png" in sensitivity_lineage._names_of_path(path)
    assert sensitivity_lineage._names_of_path("tcp/ip") == from_title


@pytest.mark.parametrize("upgrade", [False, True])
def test_a_row_gives_its_class_to_each_page_of_its_own_collection_alone(served, writer, upgrade):  # noqa: F811
    """Defect: collections give the page that shows their rows one file name, and each row named its page by it too. So
    the class of one row withheld the page of every collection, and each such page kept a stored link to every row. By
    its path alone, a row would not name a copy of its page, nor the page of a folder that the owner renamed."""
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import CID, manifest_text

    restrict_external(served, HEALTH)
    log, scan = "7d3f0c52-1b7e-4c7a-9a55-2f6f3f1f0a11", "Knowledge Base/Sources/Clinic Scan.md"
    page = "Knowledge Base/Records/Clinic Log/_collection.md"
    commit(writer, {scan: note(f"title: Clinic Scan\ntype: source\nexomem_id: {memory_refs.new_id()}\n{HEALTH}\n")})
    with request_scope(OWNER):
        text = sqlite_text(manifest_text()).replace(CID, log).replace("title: Work", "title: Clinic Log")
        writer.create_collection(page, text, why="log", scaffold=False)
        held = writer.inspect_collection(log)["lifecycle_guards"]["expected_container_hash"]
        writer.bulk_upsert_records(log, rows=[{"item": {"title": "Blood pressure", "count": 1}}], why="capture",
                                   source=scan, expected_container_hash=held)
        settle_lineage(served, writer)
    copy, trashed = page.replace("Clinic Log", "Clinic Log copy"), page.replace("Records", "_trash/2026-12-01")
    renamed = page.replace("Clinic Log", "Visit Log")

    def refresh(*paths):
        write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "outside refresh", refresh=paths))
        settle_lineage(served, writer)

    shown = [page, copy, trashed]
    for path in shown:
        (served / path).parent.mkdir(parents=True)
        (served / path).write_text(text, encoding="utf-8")
    refresh(*shown)

    def pages():
        """The class of the page that shows each collection."""
        return dict(writer.connection.execute(
            "SELECT i.key, s.class FROM sensitivity_items i LEFT JOIN sensitivity_support s USING(item_id) "
            "WHERE i.key LIKE '%/_collection.md'",
        ).fetchall())

    others = dict.fromkeys(pages().keys() - {*shown})
    assert len(others) > 2
    if upgrade:
        with writer.handle.transaction() as tx:
            batch = sensitivity_lineage._Batch(tx)
            for (row,) in tx.execute("SELECT DISTINCT stater FROM sensitivity_claims WHERE target = ? AND reverse = 1",
                                     (page,)).fetchall():
                held = [(key, 1) for (key,) in tx.execute(
                    "SELECT lookup_key FROM sensitivity_claims WHERE stater = ? AND reverse = 1", (row,),
                )]
                sensitivity_lineage._add_claims(batch, row, {
                    (key, 1): page for key in epistemic_graph.dependency_keys_for_page(page, None)
                })
                sensitivity_lineage._drop_claims(batch, row, held)
            sensitivity_lineage._finish(batch)
            tx.execute("DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'")
        assert pages() == dict.fromkeys([*others, *shown], "health"), "an earlier release left it so"
        while not named(writer):
            sensitivity_lineage.settle(served, writer, deadline=0.0)
            now = pages()
            assert {now[path] for path in shown} == {"health"}, "each of them holds the class at every step"
        assert finish_upgrade(served, writer) == 0
    assert pages() == {**others, **dict.fromkeys(shown, "health")}

    (served / copy).parent.rename((served / renamed).parent)
    refresh(copy, renamed)
    assert pages() == {**others, **dict.fromkeys([page, trashed, renamed], "health")}
    reads_as_fresh(served)


def test_a_row_of_a_log_still_names_each_page_of_its_file_name():
    """The text of a log carries no identity of its collection, so a copy of it keeps the classes by the file name."""
    cid, folder = memory_refs.new_id(), "Knowledge Base/Records/Clinic Log"
    log = sensitivity_lineage._shown_claims(cid, f"{folder}/Log.md", f"{folder}/_collection.md")
    copy = sensitivity_lineage.page_names("Knowledge Base/Records/Clinic Log copy/Log.md", "Clinic Log", None, ())
    assert copy & {key for key, _ in log}
    summary = sensitivity_lineage._shown_claims(cid, f"{folder}/_collection.md", f"{folder}/_collection.md")
    other = sensitivity_lineage.page_names("Knowledge Base/Records/Walks/_collection.md", "Walks", memory_refs.new_id(), ())
    assert not other & {key for key, _ in summary}
