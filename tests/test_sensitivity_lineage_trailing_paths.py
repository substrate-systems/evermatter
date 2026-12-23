"""Sensitivity lineage reads a link that gives the last parts of a path as a reader does: `[[Spring/visit]]` names
`Notes/Clinic/Spring/visit.md`, so the item that cites it holds its classes.

OpenSpec derive-sensitivity-lineage, "A claim names every stored item that answers to its lookup keys". The policy
is the one of `test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

import hashlib
import json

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

from evermatter import sensitivity_classes
from evermatter.governance import store
from evermatter.governance.principal import request_scope
from evermatter.vault_store import rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

#: Two folders below `Notes`, so `Spring/visit` is neither the page's path in the vault nor its path in the store.
CLINIC = "Knowledge Base/Notes/Clinic"
SPRING, SUMMER, AUTUMN, WINTER = (f"{CLINIC}/{season}/visit.md" for season in ("Spring", "Summer", "Autumn", "Winter"))
SCAN = f"{CLINIC}/Scans/chart.png"
PLAIN = note("title: Harbour Walk\ntype: note\n")


def record_scan(root, bound):
    raw = b"fixture image"
    (root / SCAN).parent.mkdir(parents=True, exist_ok=True)
    (root / SCAN).write_bytes(raw)
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "record scan",
        binaries=(write.BinaryRecord(SCAN, hashlib.sha256(raw).hexdigest(), len(raw)),),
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

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "remove scan", binary_deletes=(write.BinaryDelete(SCAN),),
    ))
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


def test_a_record_that_links_a_trailing_path_is_withheld_with_the_page(served, writer):  # noqa: F811
    """Defect: a Records row whose link field cites a health page by the last parts of its path reaches the caller."""
    from test_collection_store_writer import CID, manifest_text

    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    commit(writer, {SPRING: LABELLED})
    with request_scope(OWNER):
        guards = writer.inspect_collection(CID)["lifecycle_guards"]
        writer.revise_collection(CID, manifest_text=manifest_text().replace(
            "    count: {type: integer}\n", "    count: {type: integer}\n    about: {type: link, relation: cites}\n",
        ), why="declare a source link", **guards)
        writer.append_record(CID, item={"title": "Clinic follow-up", "about": "[[Spring/visit]]"},
                             item_key=FOLLOW_UP, why="capture")
        settle_lineage(served, writer)

    with request_scope(EXTERNAL):
        query = record_memory(served, "query", collection=CID)
    assert "Clinic follow-up" not in str(query)
    assert query["total_matched"] >= 1, "the caller still reads the collection's other rows"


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
    """Defect: a store that an earlier release derived keeps serving the citing pages after the upgrade. That holds
    also when the earlier release stopped in the middle of a registry pass, and for removed items."""
    restrict_external(stored, HEALTH)
    citers = [SUMMARY, DIGEST, REVIEW, TWIN]
    with monkeypatch.context() as earlier:
        # The earlier release gave an item no trailing path as a name.
        earlier.setattr(sensitivity_lineage, "NAME_RULE", 1, raising=False)
        earlier.setattr(sensitivity_lineage, "_trailing", lambda key: {key}, raising=False)
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                       (sensitivity_lineage.claim_rules(stored).digest(), sensitivity_lineage.DIGEST))
        record_scan(stored, writer)
        commit(writer, {
            SPRING: note(f"title: Spring Visit\ntype: note\n{HEALTH}\n", "![[Scans/chart.png]]\n"),
            AUTUMN: LABELLED,
            WINTER: note("title: Winter Visit\ntype: note\nsensitivity: [helth]\n"),
            SUMMARY: cites("Visit Summary", "Spring/visit"),
            DIGEST: cites("Visit Digest", "Scans/chart.png"),
            REVIEW: cites("Visit Review", "Autumn/visit"),
            TWIN: cites("Visit Twin", "Winter/visit"),
            OPEN: PLAIN,
        })
        delete(writer, AUTUMN)
        delete(writer, WINTER)
        settle_lineage(stored, writer)
        assert withheld_from_external(stored, [*citers, OPEN]) == set()
        if pass_left_half_done:
            with writer.handle.transaction() as tx:
                (head,) = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
                rederive.record_overlay_change(tx, head)
                rederive._set(tx, rederive.PASS, json.dumps(
                    {"target": head, "after": "zzzz", **rederive._generation()},
                ))

    # Until the pass ends, a caller under the class scope gets the retry outcome, and the owner reads as before.
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, [*citers, OPEN])
    assert classes(stored, SPRING) == ("health",)

    assert finish_upgrade(stored, writer) == 1
    assert withheld_from_external(stored, [*citers, OPEN]) == set(citers)
    for path in (SUMMARY, DIGEST, REVIEW):
        assert classes(stored, path) == ("health",), path
    assert classes(stored, TWIN) == (sensitivity_classes.UNKNOWN,)
    reads_as_fresh(stored)

    # The owner can assess the name that the citer uses, and the removal counts it.
    with request_scope(OWNER):
        (removed,) = sensitivity_lineage.owner_view(stored)["retired_unreadable_items"]
    assert [name["citers"] for name in removed["names"] if name["name"] == "winter/visit"] == [1]
    (unresolved,) = writer.connection.execute("SELECT unresolved FROM sensitivity_removals").fetchone()
    assert unresolved == len(removed["names"])
