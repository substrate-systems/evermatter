"""Sensitivity lineage reads a link that gives the last parts of a path as a reader does: `[[Spring/visit]]` names
`Notes/Clinic/Spring/visit.md`, so the item that cites it holds its classes.

OpenSpec derive-sensitivity-lineage, "A claim names every stored item that answers to its lookup keys". The policy
is the one of `test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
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
    cites,
    classes,
    delete,
    note,
    reads_as_fresh,
    settle_lineage,
    withheld_from_external,
)
from test_vault_store_migration import build_indexes, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import kbdir, sensitivity_classes
from evermatter.governance import store
from evermatter.governance.principal import request_scope
from evermatter.vault_store import rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

#: Two folders below `Notes`, so `Spring/visit` is neither the page's path in the vault nor its path in the store.
CLINIC = "Knowledge Base/Notes/Clinic"
SPRING, SUMMER, AUTUMN, WINTER = (f"{CLINIC}/{season}/visit.md" for season in ("Spring", "Summer", "Autumn", "Winter"))
SCAN, REMOVED_SCAN = f"{CLINIC}/Scans/chart.png", f"{CLINIC}/Scans/sketch.png"
#: A page, and a page in another folder whose path ends in the first page's path below the managed root.
TOWN_PLAN, GARDEN_PLAN = "Knowledge Base/Notes/Town/plan.md", "Knowledge Base/Projects/Garden/Notes/Town/plan.md"
PLAIN = note("title: Harbour Walk\ntype: note\n")
GARDEN = note(f"title: Garden Plan\ntype: note\n{HEALTH}\n")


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
        # Obsidian ignores letter case and one `.md` extension.
        f"{notes}/Spelling.md": cites("Spelling", "spring/Visit.MD"),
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


@contextmanager
def earlier_release(monkeypatch, root, bound):
    """Store and derive as the release before the trailing paths did, then leave the claim-rules digest that it left."""
    def leave(digest):
        with bound.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?", (digest, sensitivity_lineage.DIGEST))

    with monkeypatch.context() as earlier:
        # It gave an item no trailing path as a name, and it gave a full path the key of its part below the root too.
        earlier.setattr(sensitivity_lineage, "NAME_RULE", 1, raising=False)
        earlier.setattr(sensitivity_lineage, "_trailing", lambda key: {key}, raising=False)
        earlier.setattr(sensitivity_lineage, "_full_path", lambda text: False, raising=False)
        leave(sensitivity_lineage.claim_rules(root).digest())
        yield
        leave(sensitivity_lineage.claim_rules(root).digest().rpartition(":")[2])


def finish_upgrade(root, bound):
    """Run the store thread's lineage ticks and registry batches until both are idle; the registry passes that ended."""
    finished = 0
    for _ in range(60):
        lineage, registry = sensitivity_lineage.settle(root, bound), rederive.settle(root, bound)
        finished += registry == rederive.DONE
        if lineage == registry == rederive.IDLE:
            return finished
    raise AssertionError(f"the upgrade still had work due after 60 rounds: {lineage}, {registry}")


@pytest.mark.parametrize("pass_left_half_done", [False, True])
def test_a_store_of_an_earlier_release_derives_its_lineage_again_once(
    stored, writer, monkeypatch, pass_left_half_done,  # noqa: F811
):
    """Defect: a store that an earlier release derived keeps serving the citing pages after the upgrade, or the upgrade
    withholds a page that cites nothing private. The first holds also when the earlier release stopped in the middle of
    a registry pass, and for removed items."""
    restrict_external(stored, HEALTH)
    notes = "Knowledge Base/Notes"
    citers = {
        SUMMARY: cites("Visit Summary", "Spring/visit"),
        DIGEST: cites("Visit Digest", "Scans/chart.png"),
        REVIEW: cites("Visit Review", "Autumn/visit"),
        f"{notes}/Sketch.md": cites("Sketch", "Scans/sketch.png"),
    }
    open_pages = {
        OPEN: PLAIN,
        TOWN_PLAN: note("title: Town Plan\ntype: note\n"),
        f"{notes}/Route.md": cites("Route", TOWN_PLAN.removesuffix(".md")),
        # A removed health page had the title `TCP/IP`. A title is no path, so its last part names nothing.
        f"{notes}/Addresses.md": cites("Addresses", "ip"),
    }
    pages = [*citers, TWIN, *open_pages]
    protocols = f"{notes}/Protocols.md"
    with earlier_release(monkeypatch, stored, writer):
        record_scan(stored, writer)
        record_scan(stored, writer, REMOVED_SCAN)
        commit(writer, {
            SPRING: note(
                f"title: Spring Visit\ntype: note\n{HEALTH}\n", f"![[Scans/chart.png]]\n\n![[{REMOVED_SCAN}]]\n",
            ),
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

    # Until every page is derived, a caller under the class scope gets the retry outcome, and the owner reads as before.
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, pages)
    assert classes(stored, SPRING) == ("health",)

    # The new naming rule starts no registry pass. A pass that was left half done starts again and ends once.
    assert finish_upgrade(stored, writer) == int(pass_left_half_done)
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


def test_the_upgrade_gives_an_unchanged_row_no_earlier_version(served, writer, monkeypatch):  # noqa: F811
    """Defect: the upgrade reads the key that a full path no longer gives as a claim that the row dropped, and the
    row's history takes the classes of a page that the row never named."""
    restrict_external(served, HEALTH)
    with earlier_release(monkeypatch, served, writer):
        commit(writer, {TOWN_PLAN: note("title: Town Plan\ntype: note\n"), GARDEN_PLAN: GARDEN})
        append_linked_record(served, writer, TOWN_PLAN.removesuffix(".md"))

    finish_upgrade(served, writer)
    (row_id,) = writer.connection.execute("SELECT row_id FROM item_rows WHERE item_key = ?", (FOLLOW_UP,)).fetchone()
    items = [row[0] for row in writer.connection.execute(
        "SELECT key FROM sensitivity_items WHERE key IN (?, ?)",
        (sensitivity_lineage.row_key(row_id), sensitivity_lineage.history_key(row_id)),
    )]
    assert items == [sensitivity_lineage.row_key(row_id)], "the row has no history that holds an earlier claim"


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
