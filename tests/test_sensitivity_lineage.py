"""Sensitivity lineage: a class that a page names reaches every item that discloses the page, under a policy that
selects pages by class, and an item whose classes the store cannot prove is withheld, never read as unclassified.

OpenSpec derive-sensitivity-lineage. Each test runs in store mode with a policy whose one scope selects
`sensitivity: ["health"]` and withholds it from the external caller. The page names, titles and classes are
invented.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from functools import partial
from types import SimpleNamespace

import pytest
from test_governance_egress import SCOPE_ID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_pass import run_pass
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import doctor, memory_refs, memory_settings, sensitivity_classes
from evermatter.collection_store import connection, preview, runtime
from evermatter.governance import egress, membership, policy, store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import (
    derivation,
    read,
    rederive,
    scope_pass,
    sensitivity_lineage,
    write,
)

pytestmark = pytest.mark.timeout(400)

HEALTH = 'sensitivity: ["health"]'
CLINIC = "Knowledge Base/Notes/Clinic Visit.md"
SUMMARY = "Knowledge Base/Notes/Visit Summary.md"
DIGEST = "Knowledge Base/Notes/Visit Digest.md"
REVIEW = "Knowledge Base/Notes/Visit Review.md"
TWIN = "Knowledge Base/Notes/Visit Twin.md"
LINKER = "Knowledge Base/Notes/Visit Links.md"
OPEN = "Knowledge Base/Notes/Harbour Walk.md"
OWNER = owner_principal()


def note(frontmatter: str, body: str = "A note.\n") -> bytes:
    return f"---\n{frontmatter}---\n\n{body}".encode()


LABELLED = note("title: Clinic Visit\ntype: note\nsensitivity: [Health]\n")
UNLABELLED = note("title: Clinic Visit\ntype: note\n")


def withheld_from_external(root, paths):
    """The paths that the external caller's release decision withholds, read as a request reads them."""
    with request_scope(EXTERNAL), policy.request_policy_snapshot(), read.request_snapshot(root):
        levels = egress.path_levels(root, egress.release_basis(root), list(paths))
    return {path for path, level in levels.items() if level < egress.RELEASE_FLOOR}


def classes(root, path):
    """The page's proven classes as the owner's kernel reads them; None when the store cannot prove them."""
    return sensitivity_lineage.page_classes(root, path)


def settle_once(root, bound):
    """One lineage batch. The store thread looks for work through a guarded reader first, so each batch checks here that
    the reader may read all that the look reads, and that it answers as the writer does."""
    with connection.store_reader(connection.store_path(root), bound.handle.readers) as reader:
        assert sensitivity_lineage.pending(reader, root) == sensitivity_lineage.pending(bound.connection, root)
    return sensitivity_lineage.settle(root, bound)


def settle_lineage(root, bound):
    """Run the store thread's lineage batches until nothing is due."""
    for _ in range(60):
        if settle_once(root, bound) != rederive.ADVANCED:
            return
    raise AssertionError("lineage still had work due after 60 ticks")


def store_thread(root, bound, monkeypatch, *, aside=lambda: False):
    """The store thread's lineage tick, over the writer that the test holds and that writer's pool of guarded readers.
    `aside` says whether a request waits."""
    @contextmanager
    def checkout(*_arguments):
        yield bound

    monkeypatch.setattr(preview, "preview_store", checkout)
    thread = SimpleNamespace(
        root=root, _idle_released=lambda: False, _aside=aside,
        runtime=SimpleNamespace(path=connection.store_path(root), reader_pool=lambda: bound.handle.readers),
    )
    thread._window_stop = partial(runtime.StoreServer._window_stop, thread)
    return partial(runtime.StoreServer._lineage_tick, thread)


def tick_until_it_waits(tick, caplog):
    """Tick for as long as the thread asks to come back at once; how long it asks to wait then. No tick may fail."""
    caplog.clear()
    for _ in range(60):
        wait = tick()
        assert not [entry.exc_info for entry in caplog.records if entry.name == runtime.__name__], caplog.text
        if wait:
            return wait
    raise AssertionError("lineage still had work due after 60 ticks")


def reads_as_fresh(root):
    found = sensitivity_lineage.compare_with_fresh(root)
    assert found["missing_count"] == 0, found
    assert found["extra_count"] == 0, found
    return found


@pytest.mark.parametrize(
    ("citer", "body"),
    [
        ("sources by title", note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n')),
        ("sources by path", note('title: Visit Summary\ntype: note\nsources: ["[[Notes/Clinic Visit]]"]\n')),
        ("a body relation", note("title: Visit Summary\ntype: note\n", "## Relations\n\n- cites [[Clinic Visit]]\n")),
        ("an evidence field", note('title: Visit Summary\ntype: note\nevidence: ["[[Clinic Visit]]"]\n')),
    ],
)
def test_a_note_that_cites_a_labelled_page_is_withheld_with_it(stored, writer, citer, body):  # noqa: F811
    """Defect: a summary, digest or excerpt of a health page reaches a caller from whom the page itself is withheld."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: body,
        LINKER: note("title: Visit Links\ntype: note\n", "See [[Clinic Visit]].\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })

    assert classes(stored, CLINIC) == ("health",)
    assert classes(stored, SUMMARY) == ("health",), citer
    # A plain link names a page without disclosing it, so it carries no class.
    assert classes(stored, LINKER) == ()
    assert withheld_from_external(stored, [CLINIC, SUMMARY, LINKER, OPEN]) == {CLINIC, SUMMARY}
    reads_as_fresh(stored)


#: A unit's citation names its page's ref and the unit's fingerprint, the form the skill tells agents to cite.
UNIT = "#unit-" + "ab" * 32


@pytest.mark.parametrize(("form", "cites"), [
    ("sources", lambda ref: (f'sources: ["{ref}"]\n', "A note.\n")),
    ("sources by unit", lambda ref: (f'sources: ["{ref}{UNIT}"]\n', "A note.\n")),
    ("sources by anchor", lambda ref: (f'sources: ["{ref}#^visit"]\n', "A note.\n")),
    ("evidence by unit", lambda ref: (f'evidence: ["{ref}{UNIT}"]\n', "A note.\n")),
    ("supersedes by anchor", lambda ref: (f'supersedes: ["{ref}#^visit"]\n', "A note.\n")),
    ("body relation by unit", lambda ref: ("", f"## Relations\n\n- cites [[{ref}{UNIT}]]\n")),
])
def test_a_memory_ref_claim_reaches_the_page_that_holds_the_identity(stored, writer, form, cites):  # noqa: F811
    """Defect: a citation written as a memory ref, the form a save records, is not resolved to its page; a ref that
    names a unit or an anchor of the page names nothing, so the citing note escapes the page's class."""
    restrict_external(stored, HEALTH)
    identity = memory_refs.new_id()
    labelled, _ = memory_refs.add_id_to_markdown(LABELLED.decode(), identity)
    commit(writer, {CLINIC: labelled.encode()})
    frontmatter, body = cites(memory_refs.memory_ref(identity))
    commit(writer, {
        SUMMARY: note(f"title: Visit Summary\ntype: note\n{frontmatter}", body),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })

    assert classes(stored, SUMMARY) == ("health",), form
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}


def test_a_class_travels_every_hop_and_both_ways_along_a_symmetric_relation(stored, writer):  # noqa: F811
    """Defect: a digest of a summary of a health page, or a page that a duplicate names from the other side, escapes."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        DIGEST: note("title: Visit Digest\ntype: note\n", "## Relations\n\n- refines [[Notes/Visit Summary]]\n"),
        REVIEW: note('title: Visit Review\ntype: note\nevidence: ["[[Visit Digest]]"]\n'),
        # The twin states the symmetric relation; the review, which holds the class, states nothing.
        TWIN: note("title: Visit Twin\ntype: note\n", "## Relations\n\n- duplicates [[Visit Review]]\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })

    for path in (SUMMARY, DIGEST, REVIEW, TWIN):
        assert classes(stored, path) == ("health",), path
    assert withheld_from_external(stored, [CLINIC, SUMMARY, DIGEST, REVIEW, TWIN, OPEN]) == {
        CLINIC, SUMMARY, DIGEST, REVIEW, TWIN,
    }
    reads_as_fresh(stored)


def test_a_reverse_bound_field_gives_the_class_to_the_page_it_names(stored, writer):  # noqa: F811
    """Defect: `superseded_by` states that the named page replaces this one, so that page discloses this one's
    content; reading the field forwards gives the class to the wrong page."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsensitivity: [health]\nsuperseded_by: ["[[Clinic Visit]]"]\n'),
    })

    assert classes(stored, CLINIC) == ("health",)
    assert withheld_from_external(stored, [CLINIC]) == {CLINIC}


def test_a_claim_written_before_its_target_resolves_when_the_target_arrives(stored, writer):  # noqa: F811
    """Defect: a note saved before the page it cites never learns that page's class."""
    restrict_external(stored, HEALTH)
    commit(writer, {SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n')})
    assert classes(stored, SUMMARY) == ()

    commit(writer, {CLINIC: LABELLED})

    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}
    reads_as_fresh(stored)


def test_a_citer_that_shares_a_name_with_its_source_inherits_the_class(stored, writer):  # noqa: F811
    """The citer's own name can mask a second, classified match for the same claim."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Clinic Visit\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
    })

    assert withheld_from_external(stored, [CLINIC, SUMMARY]) == {CLINIC, SUMMARY}


def test_a_moved_or_deleted_source_keeps_classifying_its_citer(stored, writer):  # noqa: F811
    """Defect: a move, a deletion or a new page at the old name releases a note that still discloses the source."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Notes/Clinic Visit]]"]\n'),
    })
    moved = "Knowledge Base/Archive/Clinic Visit.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "move", moves=(write.PageMove(CLINIC, moved),),
    ))
    assert classes(stored, SUMMARY) == ("health",)

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(moved),)))
    assert classes(stored, SUMMARY) == ("health",)

    # A namesake at the removed name holds no class, and the retired name keeps the citer restricted.
    commit(writer, {CLINIC: UNLABELLED})
    settle_lineage(stored, writer)
    assert classes(stored, CLINIC) == ()
    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY, CLINIC]) == {SUMMARY}


@pytest.mark.parametrize(
    ("claim", "labelled"),
    [
        ("a symmetric body relation",
         note("title: Clinic Visit\ntype: note\nsensitivity: [health]\n", "## Relations\n\n- duplicates [[Visit Twin]]\n")),
        ("a reverse-bound field",
         note('title: Clinic Visit\ntype: note\nsensitivity: [health]\nsuperseded_by: ["[[Visit Twin]]"]\n')),
    ],
)
def test_a_deleted_page_keeps_classifying_the_page_that_its_own_claim_named(stored, writer, claim, labelled):  # noqa: F811
    """Defect: deleting a labelled page releases the page that its `duplicates` line or `superseded_by` field named,
    though that page still discloses the deleted page's content."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: labelled, TWIN: note("title: Visit Twin\ntype: note\n"), OPEN: note("title: Harbour Walk\ntype: note\n")})
    assert classes(stored, TWIN) == ("health",), claim

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete the original", deletes=(write.PageDelete(CLINIC),)))
    settle_lineage(stored, writer)
    assert classes(stored, TWIN) == ("health",), claim
    assert withheld_from_external(stored, [TWIN, OPEN]) == {TWIN}

    # The deleted page's claim still names whatever answers to the twin's name, as a citer's claim on a retired name does.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete the twin", deletes=(write.PageDelete(TWIN),)))
    commit(writer, {TWIN: note("title: Visit Twin\ntype: note\n", "A rewritten twin.\n")})
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [TWIN, OPEN]) == {TWIN}
    reads_as_fresh(stored)


def test_a_remigrated_store_keeps_the_class_of_a_deleted_source(stored, tmp_path):  # noqa: F811
    from test_vault_store_migration import rollback_apply

    from evermatter.collection_store.writer import CollectionWriter

    restrict_external(stored, HEALTH)
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        bound = CollectionWriter(stored, handle)
        commit(bound, {
            CLINIC: LABELLED,
            SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
            OPEN: note("title: Harbour Walk\ntype: note\n"),
        })
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "delete source", deletes=(write.PageDelete(CLINIC),),
        ))
        assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}

    assert rollback_apply(stored, tmp_path / "export") == 0
    assert migrate_apply(stored) == 0

    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}


def test_moving_a_labelled_page_writes_the_same_lineage_rows_with_more_citers(stored, writer, monkeypatch):  # noqa: F811
    """A move can keep existing citation edges, so its work needs no per-citer writes."""
    restrict_external(stored, HEALTH)
    groups = []
    for label, count in (("Hill", 2), ("River", 24)):
        source = f"Knowledge Base/Notes/{label} Clinic.md"
        target = f"Knowledge Base/Archive/{label} Clinic.md"
        citers = {
            f"Knowledge Base/Notes/{label} Summary {n}.md": note(
                f'title: {label} Summary {n}\ntype: note\nsources: ["[[Notes/{label} Clinic]]"]\n'
            ) for n in range(count)
        }
        commit(writer, {source: note(f"title: {label} Clinic\ntype: note\nsensitivity: [Health]\n"), **citers})
        groups.append((source, target, list(citers)))

    derive_pages = sensitivity_lineage.derive_pages
    lineage_rows = []

    def count_lineage_rows(tx, *args, **kwargs):
        before = tx.total_changes
        derive_pages(tx, *args, **kwargs)
        lineage_rows.append(tx.total_changes - before)

    monkeypatch.setattr(sensitivity_lineage, "derive_pages", count_lineage_rows)
    for source, target, citers in groups:
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "move", moves=(write.PageMove(source, target),),
        ))
        assert withheld_from_external(stored, [target, *citers]) == {target, *citers}

    ordinary_move, hub_move = lineage_rows
    assert 0 < ordinary_move == hub_move


def test_a_removed_label_releases_its_citers_at_the_next_recheck(stored, writer):  # noqa: F811
    """Defect: a citer stays withheld after its only source lost the label (question 2), or is released before
    the recheck that proves it no longer holds the class."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        TWIN: note("title: Visit Twin\ntype: note\n", "## Relations\n\n- duplicates [[Visit Summary]]\n"),
    })
    commit(writer, {CLINIC: UNLABELLED})

    # Until the recheck runs, the citers keep the class: restrict-only.
    assert classes(stored, SUMMARY) == ("health",)
    settle_lineage(stored, writer)

    assert classes(stored, SUMMARY) == classes(stored, TWIN) == ()
    assert withheld_from_external(stored, [CLINIC, SUMMARY, TWIN]) == set()
    reads_as_fresh(stored)


def test_a_cycle_with_no_label_left_releases_while_other_pages_keep_changing(stored, writer, monkeypatch):  # noqa: F811
    """The recheck must finish across saves and discard the cycle's former class after both labels go."""
    restrict_external(stored, HEALTH)
    duplicate = "## Relations\n\n- duplicates [[Clinic Visit]]\n"
    twin = "title: Visit Twin\ntype: note\n"
    citers = {
        f"Knowledge Base/Notes/Follow-up {index}.md": note(
            f'title: Follow-up {index}\ntype: note\nsources: ["[[Visit Twin]]"]\n',
        )
        for index in range(6)
    }
    commit(writer, {CLINIC: LABELLED, TWIN: note(twin + "sensitivity: [health]\n", duplicate), **citers})
    reads_as_fresh(stored)
    assert withheld_from_external(stored, [CLINIC, TWIN, *citers]) == {CLINIC, TWIN, *citers}

    monkeypatch.setattr(sensitivity_lineage, "TICK_ITEMS", 2)
    commit(writer, {CLINIC: UNLABELLED, TWIN: note(twin, duplicate)})
    assert withheld_from_external(stored, citers) == set(citers)

    for edit in range(len(citers) + 4):
        commit(writer, {OPEN: note("title: Harbour Walk\ntype: note\n", f"Tide reading {edit}.\n")})
        if sensitivity_lineage.settle(stored, writer) != rederive.ADVANCED:
            break
    else:
        pytest.fail("recheck did not settle while ordinary saves continued")

    assert withheld_from_external(stored, [CLINIC, TWIN, *citers, OPEN]) == set()
    reads_as_fresh(stored)


@pytest.mark.parametrize("labelled", [False, True], ids=["nothing-holds-it", "one-label-holds-it"])
def test_a_recheck_reads_the_citers_of_its_cone_and_not_every_holder_for_each(labelled):
    """Defect: a recheck whose work grows with the square of the items that hold the class. One page that many cite
    then keeps the store thread for as long as a save may wait, and longer."""
    def recheck(size):
        """`size` pages that cite each other in a ring, half of which cite item 1, and one holder that cites none of them."""
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
            sensitivity_lineage.create_schema(conn, temp=True)
            sensitivity_lineage.create_outside_tables(conn, temp=True)
            ring, apart = range(2, size + 2), size + 2
            edges = [(page, page + 1 if page <= size else 2, page, "ring") for page in ring]
            edges += [(page, 1, page, "hub") for page in ring if page % 2]
            conn.executemany("INSERT INTO sensitivity_edges VALUES (?, ?, ?, ?)", edges)
            conn.executemany("INSERT INTO sensitivity_support VALUES (?, 'health', ?)", [
                *((item, sensitivity_lineage.CITED) for item in (1, *ring)), (apart, sensitivity_lineage.OWN),
                *([(2, sensitivity_lineage.OWN)] if labelled else [])])
            steps = []
            batch = SimpleNamespace(tx=conn, changed=set())
            conn.set_progress_handler(lambda: steps.append(1), 100)
            sensitivity_lineage._recheck_one(batch, 1, "health")
            conn.set_progress_handler(None, 0)
            holders = {item for (item,) in conn.execute("SELECT DISTINCT item_id FROM sensitivity_support")}
            return len(steps), holders, set(ring), apart

    small, *_ = recheck(200)
    large, holders, ring, apart = recheck(800)

    assert holders == ({apart} | ring if labelled else {apart})
    assert large < 6 * small, f"four times the items took {large / small:.1f} times the work"


def test_removing_an_own_label_keeps_the_class_while_a_cited_source_still_holds_it(stored, writer):  # noqa: F811
    """Removing the citer's own label can expose it if the stored proof conflates own and cited support."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: note("title: Visit Summary\ntype: note\nsensitivity: [health]\n")})
    source = 'title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'
    commit(writer, {SUMMARY: note(source + "sensitivity: [health]\n")})

    commit(writer, {SUMMARY: note(source)})
    assert withheld_from_external(stored, [CLINIC, SUMMARY]) == {CLINIC, SUMMARY}
    settle_lineage(stored, writer)
    assert classes(stored, SUMMARY) == ("health",)


def test_only_the_owner_removes_a_class_label(stored, writer):  # noqa: F811
    """Defect: a restricted writer lifts the restriction on a page, and on every note that cites it, by deleting its
    label (question 2)."""
    restrict_external(stored, HEALTH)

    with request_scope(EXTERNAL), pytest.raises(sensitivity_classes.SensitivityError) as refused:
        sensitivity_classes.require_owner_removal(stored, ["Health"], [], item=CLINIC)
    assert refused.value.code == sensitivity_classes.REMOVAL_CODE
    assert "health" in refused.value.reason

    with request_scope(EXTERNAL):
        # Adding a label, or keeping it, is any writer's to make.
        sensitivity_classes.require_owner_removal(stored, [], ["health"], item=CLINIC)
        sensitivity_classes.require_owner_removal(stored, ["health"], ["Health"], item=CLINIC)
    with request_scope(OWNER):
        sensitivity_classes.require_owner_removal(stored, ["health"], [], item=CLINIC)


def test_an_unproven_page_is_withheld_and_never_read_as_unclassified(stored, writer):  # noqa: F811
    """Defect: a label that names no registered class, or YAML that does not parse, reads as "no class"."""
    restrict_external(stored, HEALTH)
    unregistered = "Knowledge Base/Notes/Odd Label.md"
    broken = "Knowledge Base/Notes/Broken Header.md"
    commit(writer, {
        unregistered: note("title: Odd Label\ntype: note\nsensitivity: [not-a-registered-class]\n"),
        broken: b"---\ntitle: [Broken Header\nsensitivity: [health\n---\n\nThe header does not parse.\n",
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Odd Label]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })

    assert classes(stored, unregistered) == (sensitivity_classes.UNKNOWN,)
    assert classes(stored, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    assert withheld_from_external(stored, [unregistered, broken, SUMMARY, OPEN]) == {unregistered, broken, SUMMARY}


def test_the_classes_of_many_pages_are_those_of_each_page(stored, writer):  # noqa: F811
    """Defect: the batch reads a page as classified, or as unclassified, where the page's own lookup does not."""
    restrict_external(stored, HEALTH)
    unregistered = "Knowledge Base/Notes/Odd Label.md"
    labelled = "Knowledge Base/Notes/Labelled.md"
    commit(writer, {
        unregistered: note("title: Odd Label\ntype: note\nsensitivity: [not-a-registered-class]\n"),
        labelled: note("title: Labelled\ntype: note\nsensitivity: [health]\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    absent = "Knowledge Base/Notes/Absent.md"
    pages = "SELECT path, sha256 FROM store_pages WHERE path IN (?, ?, ?)"
    current = dict(writer.connection.execute(pages, (unregistered, labelled, OPEN))) | {absent: "0" * 64}

    for contents in (current, current | {labelled: "0" * 64}):  # the second decides other bytes than the stored ones
        with request_scope(EXTERNAL), read.request_snapshot(stored):
            many = sensitivity_lineage.classes_of_pages(stored, contents)
        with request_scope(EXTERNAL), read.request_snapshot(stored):
            each = {path: sensitivity_lineage.page_classes(stored, path, content) for path, content in contents.items()}
        assert many == each == sensitivity_lineage.classes_of_pages(stored, contents)
        assert many[OPEN] == () and many[absent] is None and many[unregistered] == (sensitivity_classes.UNKNOWN,)
        assert many[labelled] == (("health",) if contents is current else None)


def test_a_filtering_read_refuses_while_the_store_cannot_prove_lineage(stored, writer):  # noqa: F811
    """Defect: a filtering read answers from lineage that the store has not finished deriving."""
    restrict_external(stored, HEALTH)
    commit(writer, {OPEN: note("title: Harbour Walk\ntype: note\n")})
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = '0' WHERE key = ?", (sensitivity_lineage.READY,))

    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, [OPEN])
    # The unfenced owner reads as before.
    with request_scope(OWNER), read.request_snapshot(stored):
        assert egress.path_levels(stored, egress.release_basis(stored), [OPEN])[OPEN] == egress.LEVEL_FULL


def test_a_batch_reads_a_page_whose_label_waits_for_derivation_as_unproven(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the batch gives a page the classes from before a save that still waits for its derivation."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    run_pass(stored, writer, scope_pass.Retry())
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {CLINIC: LABELLED})
    current = dict(writer.connection.execute(
        "SELECT path, sha256 FROM store_pages WHERE path IN (?, ?, ?)", (CLINIC, SUMMARY, OPEN)))

    with request_scope(EXTERNAL), read.request_snapshot(stored):
        assert sensitivity_lineage.classes_of_pages(stored, current) == {CLINIC: None, SUMMARY: None, OPEN: ()}


def test_a_label_waiting_for_derivation_withholds_its_citers_and_releases_nothing(stored, writer, monkeypatch):  # noqa: F811
    """Defect: between a save that labels a page and its derivation, its citers are read from lineage that lacks
    the new class."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    run_pass(stored, writer, scope_pass.Retry())
    assert withheld_from_external(stored, [CLINIC, SUMMARY, OPEN]) == set()

    # The commit queues its derivation and nothing derives it yet.
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {CLINIC: LABELLED})

    assert withheld_from_external(stored, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}


@pytest.mark.parametrize("another_edit_pending", [False, True])
def test_a_body_edit_to_a_cited_page_adds_no_refusal(stored, writer, monkeypatch, another_edit_pending):  # noqa: F811
    """Defect: every save to a hub withholds or refuses its citers until it is derived, though no class can grow."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    pending = {CLINIC: note("title: Clinic Visit\ntype: note\n", "A longer note about the visit.\n")}
    if another_edit_pending:
        pending[OPEN] = note("title: Harbour Walk\ntype: note\n", "Added the route.\n")
    commit(writer, pending)

    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
        reader.execute("BEGIN")
        assert sensitivity_lineage.overlay(reader, stored) == sensitivity_lineage.Overlay(None, frozenset())


def test_the_receipt_separates_a_matching_class_from_a_limit_on_this_caller(stored, writer):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, OPEN: UNLABELLED})
    with request_scope(OWNER), policy.request_policy_snapshot(), read.request_snapshot(stored):
        owner = sensitivity_classes.disclosure(stored, CLINIC)
        unrelated = sensitivity_classes.disclosure(stored, OPEN)
    assert owner["matching_class_scopes"] == [SCOPE_ID] and owner["classes_restrict"] is False
    assert unrelated["matching_class_scopes"] == [] and unrelated["classes_restrict"] is False
    with request_scope(EXTERNAL), policy.request_policy_snapshot(), read.request_snapshot(stored):
        restricted = sensitivity_classes.disclosure(stored, CLINIC)
        public = sensitivity_classes.disclosure(stored, OPEN)
    assert restricted["classes_restrict"] is True and restricted["your_ceiling"] == 0
    assert public["classes_restrict"] is False
    assert SCOPE_ID not in json.dumps(restricted) and "matching_class_scopes" not in restricted


def test_an_alias_that_activates_a_stored_claim_invalidates_its_proof():
    from evermatter import relation_registry

    def rules(aliases):
        registry = relation_registry.load_registry(proposal={"schema_version": 1, "extensions": {
            "science.quotes": {"parent": "cites", "description": "Quotes a result", "aliases": aliases},
        }})
        return sensitivity_lineage.ClaimRules(registry)

    before, after = rules([]), rules(["quotes_result"])
    assert not before.inherits("quotes_result") and after.inherits("quotes_result")
    assert before.digest() != after.digest()


def test_a_pending_heading_can_make_an_existing_citation_private(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Intake Report]]"]\n')})
    assert not withheld_from_external(stored, [SUMMARY])
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: note("type: note\nsensitivity: [health]\n", "# Intake Report\n")})
        assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}


def test_deletion_before_derivation_keeps_the_new_class(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: UNLABELLED, SUMMARY: note('type: note\nsources: ["[[Clinic Visit]]"]\n')})
    assert not withheld_from_external(stored, [SUMMARY])
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "remove the source", deletes=(write.PageDelete(CLINIC),),
        ))
        assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}
    assert classes(stored, SUMMARY) == ("health",)


def test_deleting_a_citer_while_its_source_waits_for_indexing_keeps_the_next_citer_private(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        DIGEST: note('title: Visit Digest\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
    })
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
        assert withheld_from_external(stored, [SUMMARY, DIGEST]) == {SUMMARY, DIGEST}
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(SUMMARY),),
        ))
        assert withheld_from_external(stored, [DIGEST]) == {DIGEST}
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [DIGEST]) == {DIGEST}
    assert classes(stored, DIGEST) == ("health",)
    reads_as_fresh(stored)


def back_off(writer, path, attempts=1):  # noqa: F811
    """Record that indexing `path` failed, so its save waits for a retry that no drain in the test reaches."""
    with writer.handle.transaction() as tx:
        tx.execute(
            "UPDATE store_derivation_queue SET attempts = ?, failed_code = 'failed', retry_at = '9999-12-31T00:00:00Z' "
            "WHERE path = ?", (attempts, path),
        )


def retry_now(writer, path):  # noqa: F811
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_derivation_queue SET retry_at = NULL WHERE path = ?", (path,))


def test_a_system_delete_while_saves_wait_retires_the_known_classes_and_leaves_no_unknown_marker(stored, writer, monkeypatch):  # noqa: F811
    """Defect: system code that removes a stale part page while other saves wait for indexing leaves an unknown
    marker under the part's names, which withholds every note that cites the part until the owner assesses it."""
    from evermatter.vault_store import batch

    restrict_external(stored, HEALTH)
    part = "Knowledge Base/Notes/Visit Part.md"
    citing_part = note('title: Visit Part\ntype: note\nsources: ["[[Clinic Visit]]"]\n')
    commit(writer, {
        CLINIC: UNLABELLED,
        part: citing_part,
        DIGEST: note('title: Visit Digest\ntype: note\nsources: ["[[Visit Part]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED, part: citing_part + b"Extracted again.\n"})
        batch.commit_batch(writer, [], vault_root=stored, lifecycle=batch.Lifecycle(
            deletes=(write.PageDelete(part, absent_ok=True),),
        ))
        assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)

    assert classes(stored, DIGEST) == ("health",)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert view["retired_unreadable_names"] == 0
    reads_as_fresh(stored)


def test_a_delete_while_a_labelled_save_backs_off_keeps_the_next_citer_withheld_until_it_is_indexed(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a delete retires a page's classes while the label that its source just gained waits for a retry, so
    the note that cites the deleted page is released without that class for good."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        DIGEST: note('title: Visit Digest\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
    back_off(writer, CLINIC)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(SUMMARY),)))
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert view["removals_waiting"] == [{"removed": SUMMARY, "waits_for": [CLINIC]}]
    assert CLINIC in sensitivity_lineage.owner_sentence(view)

    retry_now(writer, CLINIC)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, DIGEST) == ("health",)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(stored)


def test_a_file_removed_while_the_page_that_embeds_it_fails_to_index_keeps_its_citer_withheld(stored, writer, monkeypatch):  # noqa: F811
    """Defect: removing a file retires the classes it holds now, while the label that its embedding page just gained
    waits after failed indexing attempts, so the note that cites the file is released without that class."""
    restrict_external(stored, HEALTH)
    binary = CHART
    record_file(stored, writer, binary)
    commit(writer, {
        CLINIC: note("title: Clinic Visit\ntype: note\n", f"![[{binary}]]\n"),
        SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["[[{binary}]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == set()
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: note("title: Clinic Visit\ntype: note\nsensitivity: [Health]\n", f"![[{binary}]]\n")})
    back_off(writer, CLINIC, attempts=derivation.ATTEMPTS)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "remove chart", binary_deletes=(write.BinaryDelete(binary),),
    ))
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert view["removals_waiting"] == [{"removed": binary, "waits_for": [CLINIC]}]

    retry_now(writer, CLINIC)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}


CHART, PLAN = "Knowledge Base/Notes/chart.png", "Knowledge Base/Notes/plan.png"
EMBEDS = f"![[{CHART}]]\n"


def record_file(root, bound, path):
    raw = b"fixture image"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(raw)
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "record file",
        binaries=(write.BinaryRecord(path, hashlib.sha256(raw).hexdigest(), len(raw)),),
    ))


def remove_file(bound, *pages):
    """Remove the chart, and `pages` in the same change."""
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "remove chart", deletes=tuple(map(write.PageDelete, pages)),
        binary_deletes=(write.BinaryDelete(CHART),),
    ))


def forget(bound, mark):
    with bound.handle.transaction() as tx:
        tx.execute("DELETE FROM store_meta WHERE key = ?", (mark,))


def behind_a_failing_save(root, bound, monkeypatch):
    """The page that embeds the file has a new label, and that save cannot be indexed yet."""
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(bound, {CLINIC: note(f"title: Clinic Visit\ntype: note\n{HEALTH}\n", EMBEDS)})
    back_off(bound, CLINIC)
    remove_file(bound)

    def indexed():
        retry_now(bound, CLINIC)
        derivation.drain(root, bound)
    return indexed


def before_the_first_pass_ends(root, bound, _monkeypatch):
    """The registry pass still derives the vault, as after a new migration."""
    commit(bound, {CLINIC: note(f"title: Clinic Visit\ntype: note\n{HEALTH}\n", EMBEDS)})
    settle_lineage(root, bound)
    forget(bound, sensitivity_lineage.READY)
    remove_file(bound, CLINIC)
    derivation.drain(root, bound)
    return lambda: rederive_all(root, bound)


def during_the_naming_pass(root, bound, monkeypatch):
    """An update to a new naming rule names every item again, and the save still cannot be indexed."""
    forget(bound, sensitivity_lineage.NAME_PROOF)
    return behind_a_failing_save(root, bound, monkeypatch)


def rederive_all(root, bound):
    with bound.handle.transaction() as tx:
        rederive.record_overlay_change(tx, tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0])
    for _ in range(60):
        if rederive.settle(root, bound) == rederive.IDLE:
            return
    raise AssertionError("the registry pass did not end")


@pytest.mark.parametrize("removed", [behind_a_failing_save, before_the_first_pass_ends, during_the_naming_pass])
def test_the_store_thread_settles_a_removed_file_that_had_to_wait(
    stored, writer, monkeypatch, caplog, removed,  # noqa: F811
):
    """Defect: a file is removed while its class cannot be proven. Once nothing else is due, the store thread plans the
    removal on its guarded reader, which refuses the raw read of the pages that own the file. So every tick fails, and
    the file's removal, each later one and the owner's settings wait for good."""
    restrict_external(stored, HEALTH)
    record_file(stored, writer, CHART)
    commit(writer, {
        CLINIC: note("title: Clinic Visit\ntype: note\n", EMBEDS),
        SUMMARY: cites("Visit Summary", CHART),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(stored, writer)
    tick = store_thread(stored, writer, monkeypatch)

    unblock = removed(stored, writer, monkeypatch)
    assert sensitivity_lineage.figures(writer.connection)["removals_pending"], "the file's removal waits"
    tick_until_it_waits(tick, caplog)
    assert sensitivity_lineage._name_position(writer.connection) is None, "the naming pass ends before the removal"
    unblock()
    assert tick_until_it_waits(tick, caplog) == runtime.SCOPES_IDLE_SECONDS, "nothing is left to do"

    found = sensitivity_lineage.figures(writer.connection)
    assert (found["state"], found["removals_pending"]) == ("settled", 0)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    assert classes(stored, SUMMARY) == ("health",)


@pytest.mark.parametrize(("part", "plan_proven"), [
    ("_spread_removals", True), ("_derive_binaries", False), ("_resolve_removals", True),
])
def test_a_part_of_a_lineage_batch_that_fails_leaves_the_others_stored(
    stored, writer, monkeypatch, part, plan_proven,  # noqa: F811
):
    """Defect: one part that fails at every tick rolls back what the other parts of the same batch derived. Or a removal
    resolves although a part that it could depend on failed."""
    restrict_external(stored, HEALTH)
    record_file(stored, writer, CHART)
    commit(writer, {
        CLINIC: note("title: Clinic Visit\ntype: note\n", EMBEDS), SUMMARY: cites("Visit Summary", CHART),
    })
    settle_lineage(stored, writer)
    behind_a_failing_save(stored, writer, monkeypatch)()
    settle_page = "Knowledge Base/Notes/Harbour Walk.md"
    record_file(stored, writer, PLAN)
    commit(writer, {settle_page: note("title: Harbour Walk\ntype: note\n", f"![[{PLAN}]]\n")})
    tick = store_thread(stored, writer, monkeypatch)

    def broken(*_arguments):
        raise sqlite3.DatabaseError("a part that fails")

    with monkeypatch.context() as failing:
        failing.setattr(sensitivity_lineage, part, broken)
        assert [tick() for _ in range(3)] == [runtime.IMPORT_RETRY_SECONDS] * 3
    assert (sensitivity_lineage.file_classes(stored, PLAN) is not None) == plan_proven
    assert sensitivity_lineage.figures(writer.connection)["removals_pending"] == 1
    assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}

    settle_lineage(stored, writer)
    assert sensitivity_lineage.file_classes(stored, PLAN) == ()
    assert sensitivity_lineage.figures(writer.connection)["removals_pending"] == 0
    assert classes(stored, SUMMARY) == ("health",)


def test_the_naming_pass_gives_way_to_a_request_only_after_its_minimum(stored, writer, monkeypatch, caplog):  # noqa: F811
    """Defects: a request that is sent while an update names the stored items waited for the whole part of the pass;
    then, with a request always waiting, each part ended after one item and the pass took hours."""
    commit(writer, {CLINIC: LABELLED, SUMMARY: cites("Visit Summary", "Clinic Visit")})
    settle_lineage(stored, writer)
    forget(writer, sensitivity_lineage.NAME_PROOF)
    items = [row[0] for row in writer.connection.execute("SELECT item_id FROM sensitivity_items ORDER BY item_id")]
    assert len(items) > 2
    tick = store_thread(stored, writer, monkeypatch, aside=lambda: True)

    monkeypatch.setattr(runtime, "VIEWS_WINDOW_MIN_SECONDS", 0.0)
    assert tick() == 0.0
    assert sensitivity_lineage._name_position(writer.connection) == (0, items[0]), "past its minimum a part ends"
    monkeypatch.setattr(runtime, "VIEWS_WINDOW_MIN_SECONDS", 60.0)
    assert tick() == 0.0
    step, _after = sensitivity_lineage._name_position(writer.connection) or (99, None)
    assert step > 0, "within its minimum a part goes on beside the request"
    tick_until_it_waits(tick, caplog)
    assert sensitivity_lineage._name_position(writer.connection) is None


def cites(title: str, cited: str) -> bytes:
    return note(f'title: {title}\ntype: note\nsources: ["[[{cited}]]"]\n')


def delete(writer, path):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(path),)))


def test_deleting_the_citer_of_a_deleted_page_before_the_tick_keeps_the_class_on_the_next_citer(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a page is deleted while its source's new label waits for a retry. The label is indexed, and the page
    that cited the deleted one is deleted before the lineage tick runs. That delete trusts stored lineage, which the
    first removal has yet to settle, so the note that cites it ends without the class."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: cites("Visit Summary", "Clinic Visit"),
        DIGEST: cites("Visit Digest", "Visit Summary"),
        REVIEW: cites("Visit Review", "Visit Digest"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(stored, writer)  # no debt row is left, so only the pending removal makes lineage unfinished
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
    back_off(writer, CLINIC)
    delete(writer, SUMMARY)
    derivation.drain(stored, writer)
    retry_now(writer, CLINIC)
    derivation.drain(stored, writer)
    delete(writer, DIGEST)
    settle_lineage(stored, writer)

    assert classes(stored, REVIEW) == ("health",)
    assert withheld_from_external(stored, [REVIEW, OPEN]) == {REVIEW}
    reads_as_fresh(stored)


def test_two_deletes_pass_a_new_label_through_the_live_page_between_them(stored, writer, monkeypatch):  # noqa: F811
    """Defect: two pages are deleted while a label waits for a retry, and a live page cites the first and is cited by
    the second. Resolving both reads the live page before it takes the first page's new class, so the note that cites
    the second deleted page ends without it."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: cites("Visit Summary", "Clinic Visit"),
        DIGEST: cites("Visit Digest", "Visit Summary"),
        REVIEW: cites("Visit Review", "Visit Digest"),
        LINKER: cites("Visit Links", "Visit Review"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
    back_off(writer, CLINIC)
    delete(writer, SUMMARY)
    delete(writer, REVIEW)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [DIGEST, LINKER, OPEN]) == {DIGEST, LINKER}

    retry_now(writer, CLINIC)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, DIGEST) == ("health",)
    assert classes(stored, LINKER) == ("health",)
    assert withheld_from_external(stored, [DIGEST, LINKER, OPEN]) == {DIGEST, LINKER}
    reads_as_fresh(stored)


def test_a_page_that_keeps_failing_to_index_does_not_hold_an_unrelated_deletion(stored, writer, monkeypatch):  # noqa: F811
    """Defect: one page that keeps failing to index holds every pending removal, so the store withholds the citers of
    each page deleted meanwhile for as long as that page fails, and names no page that the owner could fix."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: cites("Visit Summary", "Clinic Visit"),
        DIGEST: cites("Visit Digest", "Visit Summary"),
        TWIN: note("title: Visit Twin\ntype: note\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {TWIN: note("title: Visit Twin\ntype: note\n", "An edit that keeps failing.\n")})
    back_off(writer, TWIN, attempts=derivation.ATTEMPTS)
    delete(writer, SUMMARY)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)

    assert withheld_from_external(stored, [DIGEST, OPEN]) == set()
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert (view["removals_pending"], view["removals_waiting"]) == (0, [])


def test_a_change_that_labels_a_source_and_deletes_its_citer_keeps_the_next_citer_withheld(stored, writer, monkeypatch):  # noqa: F811
    """Defect: one change labels a source and deletes the page that cites it. The delete reads stored lineage before
    the label's save joins the queue, so the note that cites the deleted page is released without the class."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: cites("Visit Summary", "Clinic Visit"),
        DIGEST: cites("Visit Digest", "Visit Summary"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(stored, writer)
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "label and delete",
            puts=(write.PagePut(CLINIC, LABELLED),), deletes=(write.PageDelete(SUMMARY),),
        ))
        assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, DIGEST) == ("health",)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(stored)


def test_many_deletes_that_share_one_small_cone_resolve_one_by_one(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the bound on what removed names reach counts each removal's items apart, so several deletes cited by one
    note wait for an unrelated page that fails to index, and the owner's view names no page that holds them."""
    restrict_external(stored, HEALTH)
    removed = [SUMMARY, REVIEW, LINKER]
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: cites("Visit Summary", "Clinic Visit"),
        REVIEW: cites("Visit Review", "Clinic Visit"),
        LINKER: cites("Visit Links", "Clinic Visit"),
        DIGEST: note('title: Visit Digest\ntype: note\nsources: ["[[Visit Summary]]", "[[Visit Review]]", '
                     '"[[Visit Links]]"]\n'),
        TWIN: note("title: Visit Twin\ntype: note\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(stored, writer)
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {TWIN: note("title: Visit Twin\ntype: note\n", "An edit that keeps failing.\n")})
    back_off(writer, TWIN, attempts=derivation.ATTEMPTS)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "delete", deletes=tuple(write.PageDelete(path) for path in removed),
    ))
    with monkeypatch.context() as bounded:
        # No cone fits, so every removal waits for the whole queue and names the page that holds it.
        bounded.setattr(sensitivity_lineage, "OVERLAY_ITEMS", 0)
        with request_scope(OWNER):
            view = sensitivity_lineage.owner_view(stored)
        assert view["removals_waiting"] == [{"removed": path, "waits_for": [TWIN]} for path in sorted(removed)]
        assert TWIN in sensitivity_lineage.owner_sentence(view)
    with monkeypatch.context() as bounded:
        # One note cites all three removed pages: more removals than the bound, but a cone of one item.
        bounded.setattr(sensitivity_lineage, "OVERLAY_ITEMS", len(removed) - 1)
        settle_lineage(stored, writer)
        with request_scope(OWNER):
            view = sensitivity_lineage.owner_view(stored)
    assert (view["removals_pending"], view["removals_waiting"]) == (0, [])
    assert classes(stored, DIGEST) == ("health",)
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}


def test_a_file_removed_while_its_embedding_page_waits_keeps_its_citer_class_across_a_rollback(stored, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a file is removed while the label of the page that embeds it waits for indexing. A rollback empties the
    lineage debt that held the removal, so after a new migration the note that cites the file loses the class."""
    import hashlib

    from test_vault_store_migration import rollback_apply

    from evermatter.collection_store.writer import CollectionWriter

    restrict_external(stored, HEALTH)
    binary = "Knowledge Base/Notes/chart.png"
    raw = b"fixture image"
    (stored / binary).parent.mkdir(parents=True, exist_ok=True)
    (stored / binary).write_bytes(raw)
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        bound = CollectionWriter(stored, handle)
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "record chart",
            binaries=(write.BinaryRecord(binary, hashlib.sha256(raw).hexdigest(), len(raw)),),
        ))
        commit(bound, {
            CLINIC: note("title: Clinic Visit\ntype: note\n", f"![[{binary}]]\n"),
            SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["[[{binary}]]"]\n'),
            OPEN: note("title: Harbour Walk\ntype: note\n"),
        })
        settle_lineage(stored, bound)
        with monkeypatch.context() as paused:
            paused.setattr(derivation, "committed", lambda *_arguments: None)
            commit(bound, {CLINIC: note("title: Clinic Visit\ntype: note\nsensitivity: [Health]\n", f"![[{binary}]]\n")})
        back_off(bound, CLINIC)
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "remove chart", binary_deletes=(write.BinaryDelete(binary),),
        ))
        assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}

    assert rollback_apply(stored, tmp_path / "export") == 0
    assert migrate_apply(stored) == 0
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        settle_lineage(stored, CollectionWriter(stored, handle))

    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    exported = (tmp_path / "export" / "sensitivity-removals.jsonl").read_text()
    assert [json.loads(line)["pending"]["binary"] for line in exported.splitlines()] == [binary]


def test_a_delete_builds_no_filtering_read_overlay_in_its_transaction(stored, writer, monkeypatch):  # noqa: F811
    """Defect: each delete while saves wait for indexing builds a whole filtering-read overlay inside its write
    transaction, so a burst of system deletes holds the writer for that work each time."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: UNLABELLED, SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n')})
    built = []
    real = sensitivity_lineage.overlay
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: LABELLED})
        paused.setattr(sensitivity_lineage, "overlay", lambda *arguments, **keywords: built.append(1) or real(
            *arguments, **keywords))
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(SUMMARY),)))
    assert built == []


def test_only_the_owner_changes_which_relations_carry_a_class(served):  # noqa: F811
    """Defect: a writer other than the owner lifts the class from every note that cites a labelled page, by saving a
    relation registry in which the citing relation no longer carries it."""
    from evermatter.governance.principal import RequestPrincipal

    restrict_external(served, HEALTH)
    save = quotes_inherit(served)
    before = sensitivity_lineage.claim_rules(served).digest()

    with request_scope(RequestPrincipal(audience_id="assistant", surface="mcp")), pytest.raises(
        sensitivity_classes.SensitivityError,
    ) as refused:
        save()
    assert refused.value.code == sensitivity_classes.REMOVAL_CODE
    assert sensitivity_lineage.claim_rules(served).digest() == before

    with request_scope(OWNER):
        save()
    assert sensitivity_lineage.claim_rules(served).inherits("quotes_result")


def quotes_inherit(root):
    """A relation registry save that adds an extension under `cites`, so its alias carries a class."""
    from evermatter import relation_registry
    from evermatter.vocabulary import registry as vocabulary_registry

    proposal = relation_registry.saved_document(root)
    proposal.setdefault("extensions", {})["science.quotes"] = {
        "parent": "cites", "description": "Quotes a result", "aliases": ["quotes_result"],
    }
    expected = vocabulary_registry.load(relation_registry.SPEC, root).content_hash
    return lambda: relation_registry.save_registry(root, proposal, expected_hash=expected, why="quotes inherit")


def test_an_owner_connector_fenced_from_a_class_cannot_remove_it(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: an owner connector whose deny list fences the health scope removes a class label, and so releases
    items that its own deny list withholds from it. A claim-rule change asks the same question (`owner_must_make`)."""
    from granted_writer import grant_writer

    from evermatter.governance.principal import OWNER_AUDIENCE

    restrict_external(served, HEALTH)
    inbox = "Knowledge Base/Notes/Inbox"
    (served / inbox).mkdir(parents=True, exist_ok=True)
    fenced = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Notes/**", "_Schema/**"],
                          capture_paths=[inbox], protected=[SCOPE_ID],
                          assign_public_vocabulary=True)(OWNER_AUDIENCE)
    assert egress.caller_restricted(served, principal=fenced), "the fence must restrict the owner connector"
    def remove():
        sensitivity_classes.require_owner_removal(served, ["health"], [], item=CLINIC)

    with request_scope(fenced), pytest.raises(sensitivity_classes.SensitivityError) as refused:
        remove()
    assert refused.value.code == sensitivity_classes.REMOVAL_CODE

    with request_scope(OWNER):
        remove()


def test_a_registry_pass_that_gives_a_note_a_class_moves_the_release_identity(served, writer):  # noqa: F811
    """Defect: a registry pass gives an unchanged note a class and leaves the pages stamp, so a kept release verdict
    that allowed the note keeps matching the restricted caller's identity."""
    restrict_external(served, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note("title: Visit Summary\ntype: note\n", "## Relations\n\n- quotes_result [[Clinic Visit]]\n"),
    })
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == ()

    def identity():
        with request_scope(EXTERNAL), policy.request_policy_snapshot(), read.request_snapshot(served):
            return sensitivity_lineage.pages_stamp(served)

    before = identity()
    from evermatter.vault_store import projector

    with request_scope(OWNER):
        quotes_inherit(served)()
    # The registry pass waits until the projector has put the saved registry on disk; then it derives every page.
    projector.Projector(served, run=lambda step: step(writer)).run_pass()
    while rederive.settle(served, writer) == rederive.ADVANCED:
        pass
    settle_lineage(served, writer)

    assert classes(served, SUMMARY) == ("health",)
    assert identity() != before


def test_replacing_a_deleted_page_before_indexing_cannot_erase_the_retired_class(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: note('type: note\nsources: ["[[Clinic Visit]]"]\n')})
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(CLINIC),),
        ))
        commit(writer, {CLINIC: UNLABELLED})
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [CLINIC, SUMMARY]) == {SUMMARY}
    reads_as_fresh(stored)


def test_a_pending_claim_on_a_retired_name_withholds_unchanged_citers(stored, writer, monkeypatch):  # noqa: F811
    """A pending page can gain a retired class before its unchanged citer's stored classification moves."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note("title: Visit Summary\ntype: note\n"),
        TWIN: note('title: Visit Twin\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "retire the source", deletes=(write.PageDelete(CLINIC),),
    ))
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n')})

    assert withheld_from_external(stored, [SUMMARY, TWIN, OPEN]) == {SUMMARY, TWIN}


def test_a_class_that_spreads_across_two_pending_pages_withholds_unchanged_citers(stored, writer, monkeypatch):  # noqa: F811
    """A new claim can name a page whose label is also pending, leaving an unchanged citer's old proof stale."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: UNLABELLED,
        SUMMARY: note("title: Visit Summary\ntype: note\n"),
        TWIN: note('title: Visit Twin\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
    })

    assert withheld_from_external(stored, [CLINIC, SUMMARY, TWIN, OPEN]) == {CLINIC, SUMMARY, TWIN}


def test_a_pending_name_resolves_a_classified_reverse_claim_and_withholds_its_citers(stored, writer, monkeypatch):  # noqa: F811
    """A pending name can give an unchanged citer a class through a reverse claim it did not write."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: note('title: Clinic Visit\ntype: note\nsensitivity: [health]\nsuperseded_by: ["[[Next Appointment]]"]\n'),
        SUMMARY: note("title: Visit Summary\ntype: note\n"),
        TWIN: note('title: Visit Twin\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    assert withheld_from_external(stored, [SUMMARY, TWIN, OPEN]) == set()

    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {SUMMARY: note("title: Next Appointment\ntype: note\n")})

    assert withheld_from_external(stored, [SUMMARY, TWIN, OPEN]) == {SUMMARY, TWIN}


def test_failed_pages_also_count_toward_the_filtering_read_limit(stored, writer, monkeypatch):  # noqa: F811
    """A failed backlog let one restricted read parse the entire store despite the overlay limit."""
    from test_vault_store_derivation_queue import record_failures

    restrict_external(stored, HEALTH)
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)
    commit(writer, {f"Knowledge Base/Notes/Walk {n}.md": note(f"title: Walk {n}\ntype: note\n")
                    for n in range(derivation.UNDERIVED_CAP)})
    record_failures(writer, derivation.ATTEMPTS)
    commit(writer, {CLINIC: LABELLED})
    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
        reader.execute("BEGIN")
        assert sensitivity_lineage.overlay(reader, stored).unsettled is not None
        assert not derivation.over_cap(reader)


def test_a_filtering_read_checks_pending_pages_in_statements_that_do_not_grow_with_them(stored, writer, monkeypatch):  # noqa: F811
    """Defect: each page that waits for derivation costs every filtering read its own statements, so a burst of
    saves slows each restricted read until the store derives them."""
    restrict_external(stored, HEALTH)
    walks = [f"Knowledge Base/Notes/Walk {n}.md" for n in range(8)]
    commit(writer, {CLINIC: LABELLED, **{path: note(f"title: Walk {n}\ntype: note\n") for n, path in enumerate(walks)}})
    monkeypatch.setattr(derivation, "committed", lambda *_arguments: None)

    def overlay_statements(pending):
        # Each pending page cites the labelled page and the next walk, so each could pass a class along. Each carries
        # an identity and the mark of a record writer, so each could be a copy of record text.
        commit(writer, {path: note(
            f'title: Walk {n}\ntype: note\nexomem_id: {memory_refs.new_id()}\n'
            f'sources: ["[[Clinic Visit]]", "[[Walk {(n + 1) % pending}]]"]\n',
            f"<!-- exomem-record-id: {memory_refs.new_id()} -->\n",
        ) for n, path in enumerate(walks[:pending])})
        with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
            reader.execute("BEGIN")
            sensitivity_lineage.overlay(reader, stored)  # the registries load once per process
            ran = []
            reader.set_trace_callback(ran.append)
            found = sensitivity_lineage.overlay(reader, stored)
            reader.set_trace_callback(None)
        assert found.unsettled is None and set(walks[:pending]) <= found.withheld
        return len(ran)

    assert overlay_statements(2) == overlay_statements(8)


def test_a_file_outside_the_store_takes_no_class_from_a_page_that_names_it_only_in_frontmatter(stored, writer):  # noqa: F811
    """Such a file takes the classes of the pages whose text names it. A frontmatter link gives it none, and it
    takes none away from a relation line that names the same file."""
    scan = "Knowledge Base/Evidence/Documents/chart-scan.pdf"
    fields = f'title: Clinic Visit\ntype: note\nsensitivity: [health]\nevidence: ["[[{scan}]]"]\n'
    commit(writer, {CLINIC: note(fields)})
    assert sensitivity_lineage.file_classes(stored, scan) == ()
    commit(writer, {CLINIC: note(fields, f"## Relations\n\n- supports [[{scan}]]\n")})
    assert sensitivity_lineage.file_classes(stored, scan) == ("health",)


def test_a_file_holds_the_classes_of_its_page_and_of_the_pages_that_embed_it(stored, writer):  # noqa: F811
    """Defect: the scan of a labelled Source, or a frame of a labelled video, downloads to a caller from whom the
    Source page is withheld."""
    restrict_external(stored, HEALTH)
    video = "Knowledge Base/Evidence/Video/clip.mp4"
    frame = "Knowledge Base/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"
    commit(writer, {
        f"{video}.md": note("title: Clinic Recording\ntype: source\nsensitivity: [health]\n"),
        frame: note(f"title: Frame\ntype: source\nparent_media: {video}\n"),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    compiled = policy.load(stored)

    assert sensitivity_lineage.file_classes(stored, video) == ("health",)
    assert classes(stored, frame) == ("health",)
    class_scopes = compiled.class_scope_ids
    assert class_scopes <= membership.evaluate_path_only(stored, video, compiled).scope_ids
    assert not class_scopes & membership.evaluate_path_only(stored, "Knowledge Base/Notes/harbour.png", compiled).scope_ids
    assert withheld_from_external(stored, [frame, OPEN]) == {frame}


def test_the_owner_sees_what_lineage_cannot_prove_and_the_doctor_compares_it(stored, writer):  # noqa: F811
    """Defect: a page withheld for a mistyped label, or a claim that names nothing, stays invisible to the owner."""
    restrict_external(stored, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        "Knowledge Base/Notes/Odd Label.md": note("title: Odd Label\ntype: note\nsensitivity: [helth]\n"),
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visti]]", "[[Clinic Visit]]"]\n'),
    })

    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(stored)
    assert view["state"] == "settled"
    assert view["unreadable_labels"] == 1
    assert view["unreadable_label_items"] == ["Knowledge Base/Notes/Odd Label.md"]
    assert view["claims_naming_nothing_items"] == [{"item": SUMMARY, "names": "Clinic Visti"}]
    sentence = sensitivity_lineage.owner_sentence(view)
    assert sentence is not None and "1 names or cites a sensitivity label that cannot be read" in sentence
    with request_scope(OWNER):
        assert sentence in memory_settings._state(stored, view)[0]
    # The counts name withheld items, so a filtered caller is shown none.
    with request_scope(EXTERNAL):
        assert sensitivity_lineage.owner_view(stored) is None

    check = doctor._check_sensitivity_lineage(stored)
    assert check.status == "pass", check
    assert check.details["missing_count"] == check.details["extra_count"] == 0


def test_the_doctor_fails_when_stored_lineage_lacks_a_class(stored, writer):  # noqa: F811
    """Defect: stored lineage that lost a class goes unnoticed, and the item reaches a filtered caller."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n')})
    with closing(sqlite3.connect(connection.store_path(stored))) as raw, raw:
        raw.execute(
            "DELETE FROM sensitivity_support WHERE item_id = (SELECT item_id FROM sensitivity_items WHERE key = ?)",
            (SUMMARY,),
        )

    check = doctor._check_sensitivity_lineage(stored)

    assert check.status == "fail"
    assert check.details["missing"] == [{"item": SUMMARY, "classes": ["health"]}]


def test_a_policy_without_a_class_scope_reads_no_lineage(stored, writer, monkeypatch):  # noqa: F811
    """Defect: every filtering read pays for lineage, or refuses while lineage is unsettled, under a policy that
    selects no class."""
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\ntags: [private]\n"),
    })
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = '0' WHERE key = ?", (sensitivity_lineage.READY,))
    lineage_reads = []
    real_read = sensitivity_lineage._read
    monkeypatch.setattr(sensitivity_lineage, "_read", lambda conn, root, keys: lineage_reads.append(keys) or real_read(conn, root, keys))

    restrict_external(stored, 'tags: ["private"]')
    assert withheld_from_external(stored, [CLINIC, SUMMARY, OPEN]) == {OPEN}
    assert lineage_reads == []

    # The same read under a class policy reads lineage, so the empty list above is not a patch that missed.
    (stored / "Knowledge Base" / "_Governance" / "scopes" / "secret.yaml").write_text(
        f"governance_version: 1\nid: {SCOPE_ID}\nname: Secret\n{HEALTH}\n"
    )
    with pytest.raises(store.LineageUnsettled):
        withheld_from_external(stored, [CLINIC, SUMMARY, OPEN])


def test_a_release_decision_reads_lineage_in_statements_that_do_not_grow_with_its_pages(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a filtering read over many pages runs one lineage statement per page."""
    restrict_external(stored, HEALTH)
    walks = {f"Knowledge Base/Notes/Walk {n}.md": note(f"title: Walk {n}\ntype: note\n") for n in range(60)}
    commit(writer, {CLINIC: LABELLED, **walks})
    lineage_reads = []
    real_read = sensitivity_lineage._read
    monkeypatch.setattr(sensitivity_lineage, "_read", lambda conn, root, keys: lineage_reads.append(len(keys)) or real_read(conn, root, keys))

    assert withheld_from_external(stored, [CLINIC, *list(walks)[:2]]) == {CLINIC}
    few = len(lineage_reads)
    lineage_reads.clear()
    assert withheld_from_external(stored, [CLINIC, *walks]) == {CLINIC}

    assert len(lineage_reads) == few
    assert sum(lineage_reads) >= len(walks) + 1


FOLLOW_UP = "33333333-3333-4333-8333-333333333333"


def test_history_finishes_beside_saves_and_settled_lineage(served, writer, monkeypatch):  # noqa: F811
    """A save before every turn used to send the preceding history back to its first event."""
    from test_collection_store_summary import summary_text
    from test_collection_store_writer import CID

    from evermatter import structured_collections as collections
    from evermatter.collection_store import history

    early, late = memory_refs.new_id(), memory_refs.new_id()
    restrict_external(served, HEALTH)
    with request_scope(OWNER):
        for cid, name in ((early, "Early"), (late, "Late")):
            writer.create_collection(f"Knowledge Base/Records/{name}/_collection.md",
                                     summary_text().replace(CID, cid).replace("title: Work", f"title: {name}"),
                                     why="create", scaffold=False)
        for number in range(12):
            writer.append_record(early, item={"title": f"Entry {number}"}, why=f"add {number}")
        last = writer.append_record(late, item={"title": "Count", "count": 0}, item_key=FOLLOW_UP, why="start")
    settle_lineage(served, writer)
    manifest = writer._projection_manifest(early)
    path = history.main_path(manifest)
    expected = history.render_page(writer.connection, served, manifest, path)[1]
    later = {p for p, in writer.connection.execute("SELECT path FROM projection_state WHERE collection_id=?", (late,))}
    assert len(later) == 3 and "add 11" in expected
    writer.handle.release_cache.clear()
    monkeypatch.setattr(history, "WALK_BATCH", 2)
    # Charge the long history alone. A turn lasts one batch of its events, whatever the machine's speed.
    clock, project = [], history.PageContext._project

    def counted(context, txn, *args):
        if txn["collection_id"] == early:
            clock.append(txn["txn_id"])
        return project(context, txn, *args)

    monkeypatch.setattr(history.PageContext, "_project", counted)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: len(clock) * runtime.STARVED_WALK_SECONDS))
    after, refused, published = None, False, set()
    for number in range(1, 60):
        with request_scope(OWNER):
            if clock and not refused:
                with pytest.raises(collections.CollectionError, match="STALE_RECORD"):
                    writer.update_record(late, item_key=FOLLOW_UP, changes={"count": number}, why="stale",
                                         expected_container_hash=last["after_container_hash"], expected_item_version="old")
                refused = True
            last = writer.update_record(late, item_key=FOLLOW_UP, changes={"count": number}, why="recount",
                                        expected_container_hash=last["after_container_hash"],
                                        expected_item_version=last["after_item_hash"])
        settle_lineage(served, writer)
        pause = runtime.StoreServer._window_stop(SimpleNamespace(_aside=lambda: True), runtime.STARVED_WALK_SECONDS)
        with request_scope(OWNER):
            after = writer.reconcile_views(limit=1, after=after, pending_only=True, pause=pause)["next_path"]
        if (served / path).is_file() and (served / path).read_text() == expected:
            break
        published.update(p for p in later if (served / p).is_file())
    assert refused and published == later
    assert (served / path).read_text() == expected


def test_save_after_lineage_verifies_only_the_new_event(served, writer, monkeypatch):  # noqa: F811
    from test_collection_store_writer import CID

    from evermatter.collection_store import history

    restrict_external(served, HEALTH)
    with request_scope(OWNER):
        for number in range(5):
            writer.append_record(CID, item={"title": f"Entry {number}"}, why="add")
    settle_lineage(served, writer)
    checked, verify = [], history.verify_event

    def counted(conn, txn, **options):
        checked.append(txn["why"])
        return verify(conn, txn, **options)

    monkeypatch.setattr(history, "verify_event", counted)
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Another entry"}, why="next")
    assert checked == ["next"]


def test_a_class_inherited_between_turns_withdraws_an_earlier_event(served, writer, monkeypatch):  # noqa: F811
    from test_collection_store_writer import CID

    from evermatter.collection_store import history

    source = "Knowledge Base/Sources/Survey.md"
    fields = f"title: Survey\ntype: source\nexomem_id: {memory_refs.new_id()}\n"
    restrict_external(served, HEALTH)
    commit(writer, {source: note(fields)})
    settle_lineage(served, writer)
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Result"}, item_key=FOLLOW_UP, sources=(source,), why="survey result")
        writer.append_record(CID, item={"title": "Next"}, why="other entry")
    settle_lineage(served, writer)
    manifest = writer._projection_manifest(CID)
    path = history.main_path(manifest)
    cache = writer.handle.release_cache
    original = history.PageContext(writer.connection, served, manifest)
    assert "survey result" in original.render_many([path])[path][1]
    monkeypatch.setattr(history, "WALK_BATCH", len(list(history.transactions(writer.connection, CID))) - 1)
    context = history.PageContext(writer.connection, served, manifest, cache=cache)
    context.pause = lambda: True
    with pytest.raises(history.Paused):
        context.window(path)
    key = (CID, context.epoch, context.policy.fingerprint, context.readers(path))
    partial = cache.history_windows[key]
    commit(writer, {source: note(fields + HEALTH + "\n")})
    settle_lineage(served, writer)
    fresh = history.PageContext(writer.connection, served, manifest)
    resumed = history.PageContext(writer.connection, served, manifest, cache=cache)
    assert cache.history_windows[key] == partial and resumed.lineage_epoch != context.lineage_epoch
    assert "survey result" not in fresh.render_many([path])[path][1]
    assert resumed.render_many([path]) == fresh.render_many([path])
    assert resumed.window(path) == fresh.window(path)


def test_a_row_with_incomplete_recorded_source_facts_is_withheld(served, writer):  # noqa: F811
    from test_collection_store_writer import CID

    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    scan = "Knowledge Base/Sources/Clinic Scan.md"
    # A legacy Source has readable bytes but no identity with which to bind its incarnation.
    commit(writer, {scan: note("title: Clinic Scan\ntype: source\n")})
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Unassessed follow-up"}, item_key=FOLLOW_UP, sources=(scan,),
                             why="capture")
    assert writer.connection.execute(
        "SELECT dependency_current_complete FROM audit_effects WHERE item_key = ?", (FOLLOW_UP,),
    ).fetchone() == (0,)
    settle_lineage(served, writer)

    with request_scope(EXTERNAL):
        released = record_memory(served, "query", collection=CID)
    assert "Unassessed follow-up" not in str(released)
    assert released["total_matched"] > 0


def test_a_pending_history_companion_withholds_only_past_versions(served, writer, monkeypatch):  # noqa: F811
    from test_collection_store_writer import CID

    from evermatter.cli_ops import OpError
    from evermatter.collection_store import governance, history
    from evermatter.record_memory import record_memory

    scan = "Knowledge Base/Sources/Clinic Scan.md"
    source = f"title: Clinic Scan\ntype: source\nexomem_id: {memory_refs.new_id()}\n"
    restrict_external(served, HEALTH)
    commit(writer, {scan: note(source)})
    with request_scope(OWNER):
        first = writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP,
                                     sources=(scan,), why="capture")
        settle_lineage(served, writer)
        writer.update_record(CID, item_key=FOLLOW_UP, changes={"title": "Harbour follow-up"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="correct")
    settle_lineage(served, writer)
    manifest = writer._projection_manifest(CID)
    cache = governance.ReleaseCache(writer.connection)

    def render():
        return history.render_page(writer.connection, served, manifest, history.main_path(manifest), cache=cache)[1]

    assert FOLLOW_UP in render()
    with request_scope(EXTERNAL):
        assert "Clinic follow-up" in str(record_memory(served, "history", collection=CID, item_key=FOLLOW_UP))
    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {scan: note(source + HEALTH + "\n")})
        with request_scope(EXTERNAL):
            assert "Harbour follow-up" in str(record_memory(served, "query", collection=CID))
            with pytest.raises(OpError, match="RECORD_NOT_FOUND"):
                record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)
        assert FOLLOW_UP not in render()


def test_a_row_that_binds_a_labelled_page_is_withheld_and_keeps_its_earlier_versions_withheld(served, writer):  # noqa: F811
    """Defect: a Records row whose source is a health page reaches a caller from whom the page is withheld; or a
    row that drops the source shows that caller its earlier versions, which were derived from the page."""
    from test_collection_store_writer import CID

    from evermatter.cli_ops import OpError
    from evermatter.record_memory import record_memory

    scan = "Knowledge Base/Sources/Clinic Scan.md"  # a row's source is a preserved Sources page
    restrict_external(served, HEALTH)
    commit(writer, {scan: note(f"title: Clinic Scan\ntype: source\nexomem_id: {memory_refs.new_id()}\n{HEALTH}\n")})
    settle_lineage(served, writer)
    with request_scope(OWNER):  # the owner writes; a write outside a request is the filtered floor's
        first = writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP,
                                     sources=(scan,), why="capture")
    settle_lineage(served, writer)
    with request_scope(EXTERNAL):
        query = record_memory(served, "query", collection=CID)
    assert "Clinic follow-up" not in str(query)
    assert query["total_matched"] >= 1, "the caller still reads the collection's other rows"

    with request_scope(OWNER):
        writer.update_record(CID, item_key=FOLLOW_UP, changes={"title": "Harbour follow-up"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="correct")
    settle_lineage(served, writer)
    with request_scope(EXTERNAL):
        query = record_memory(served, "query", collection=CID)
        # The history holds a version that the health source derived, so the caller gets the withheld row's answer.
        with pytest.raises(OpError, match="RECORD_NOT_FOUND"):
            record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)
    assert "Harbour follow-up" in str(query), "the current version holds no class, so the caller reads it"
    with request_scope(OWNER):
        history = record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)
    assert "Clinic follow-up" in str(history), "the owner reads every version"


def test_a_rebuild_keeps_the_former_collection_floor_on_row_history(served, writer):  # noqa: F811
    """A rebuild can lose the history restriction when an earlier row got its class only from the collection floor."""
    from test_collection_store_writer import CID, manifest_text

    from evermatter.cli_ops import OpError
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    declaration = manifest_text()
    with request_scope(OWNER):
        guards = writer.inspect_collection(CID)["lifecycle_guards"]
        writer.revise_collection(CID, manifest_text=declaration.replace("title: Work", "title: Work\n" + HEALTH),
                                 why="protect new records", **guards)
        first = writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, why="capture")
        assert first["sensitivity"]["classes"] == ["health"]
        settle_lineage(served, writer)
        writer.update_record(CID, item_key=FOLLOW_UP, changes={"title": "Harbour follow-up"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="correct")
        guards = writer.inspect_collection(CID)["lifecycle_guards"]
        writer.revise_collection(CID, manifest_text=declaration, why="retire the collection floor", **guards)
        settle_lineage(served, writer)
        reads_as_fresh(served)

    with request_scope(EXTERNAL), pytest.raises(OpError, match="RECORD_NOT_FOUND"):
        record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)

    with request_scope(OWNER), writer.handle.transaction() as txn:
        sensitivity_lineage.rebuild(txn, served)
    with request_scope(OWNER):
        settle_lineage(served, writer)
    # This is the class proof that collection history uses to admit an earlier row version.
    (history_classes,) = writer.connection.execute(
        f"SELECT {sensitivity_lineage.row_classes_sql('r.row_id', 'r.row_version', history=True)} FROM item_rows r "
        "WHERE r.collection_id = ? AND r.item_key = ?", (CID, FOLLOW_UP),
    ).fetchone()
    assert sensitivity_lineage.decoded(history_classes) == ("health",)
    with request_scope(EXTERNAL):
        query = record_memory(served, "query", collection=CID)
        assert "Harbour follow-up" in str(query)
        with pytest.raises(OpError, match="RECORD_NOT_FOUND"):
            record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)


@pytest.mark.parametrize("encoding", ["json-v1", "typed-v1"])
def test_a_rebuild_keeps_row_history_subject_to_its_old_link_declaration(served, writer, encoding):  # noqa: F811
    from test_collection_store_writer import CID, manifest_text

    from evermatter.cli_ops import OpError
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, OPEN: note("title: Harbour Walk\ntype: note\n")})
    retained = manifest_text().replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    about: {type: link}\n",
    )
    with request_scope(OWNER):
        guards = writer.inspect_collection(CID)["lifecycle_guards"]
        writer.revise_collection(CID, manifest_text=retained.replace("type: link}", "type: link, relation: cites}"),
                                 why="declare a source link", **guards)
        if encoding != "json-v1":
            assert writer.migrate_typed_encoding(CID, encoding=encoding) == "ready"
        first = writer.append_record(CID, item={"title": "Clinic follow-up", "about": "[[Clinic Visit]]"},
                                     item_key=FOLLOW_UP, why="capture")
        settle_lineage(served, writer)
        writer.update_record(CID, item_key=FOLLOW_UP, changes={"title": "Harbour follow-up", "about": "[[Harbour Walk]]"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="correct")
        guards = writer.inspect_collection(CID)["lifecycle_guards"]
        writer.revise_collection(CID, manifest_text=retained, why="retire the source link", **guards)
        settle_lineage(served, writer)
        with writer.handle.transaction() as txn:
            sensitivity_lineage.rebuild(txn, served)
        settle_lineage(served, writer)

    with request_scope(EXTERNAL):
        assert "Harbour follow-up" in str(record_memory(served, "query", collection=CID))
        with pytest.raises(OpError, match="RECORD_NOT_FOUND"):
            record_memory(served, "history", collection=CID, item_key=FOLLOW_UP)
    with request_scope(OWNER):
        assert "Clinic follow-up" in str(record_memory(served, "history", collection=CID, item_key=FOLLOW_UP))


def test_an_inserted_row_withholds_its_existing_citers_until_lineage_settles(served, writer):  # noqa: F811
    """An existing citation may name a new Records row before the store has derived an edge to it."""
    from test_collection_store_writer import CID

    from evermatter import structured_collections

    source = "Knowledge Base/Sources/Clinic Scan.md"
    cited = structured_collections.record_ref(CID, FOLLOW_UP)
    restrict_external(served, HEALTH)
    commit(writer, {
        source: note(f"title: Clinic Scan\ntype: source\n{HEALTH}\n"),
        SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["{cited}"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(served, writer)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == set()

    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP,
                             sources=(source,), why="capture")

    assert sensitivity_lineage.row_debt(writer.connection, limit=1)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
    settle_lineage(served, writer)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}


def test_an_owner_rename_of_a_citer_writes_its_new_name_into_no_page_a_restricted_reader_reads(served, writer):  # noqa: F811
    """Defect: the rename's link repair writes the new name of a note that only inherits a class into a page that a
    restricted reader reads, so that reader learns what the owner renamed the note to."""
    from evermatter import move_file
    from evermatter.governance.principal import library_scope

    restrict_external(served, HEALTH)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n", "See [[Visit Summary]].\n"),
    })
    settle_lineage(served, writer)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}

    with library_scope():
        move_file.move_file(served, old_path=SUMMARY, new_path="Knowledge Base/Notes/Visit Recap.md")

    kept = read.owned_bytes(served, OPEN)
    assert b"[[Visit Summary]]" in kept
    assert b"Visit Recap" not in kept


def test_the_owner_reads_items_whose_classes_the_store_cannot_prove_in_a_served_vault(served, writer):  # noqa: F811
    """Defect: the store thread hands the owner a release filter too, so the owner loses a page that names an
    unregistered class, or a page that cites one, as a filtered caller does."""
    restrict_external(served, HEALTH)
    unregistered = "Knowledge Base/Notes/Odd Label.md"
    commit(writer, {
        unregistered: note("title: Odd Label\ntype: note\nsensitivity: [not-a-registered-class]\n"),
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Odd Label]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    settle_lineage(served, writer)

    with request_scope(OWNER), policy.request_policy_snapshot(), read.request_snapshot(served):
        levels = egress.path_levels(served, egress.release_basis(served), [unregistered, SUMMARY, OPEN])
    assert {path for path, level in levels.items() if level < egress.RELEASE_FLOOR} == set()
    assert withheld_from_external(served, [unregistered, SUMMARY, OPEN]) == {unregistered, SUMMARY}


def test_a_fenced_records_writer_writes_a_row_that_holds_no_class(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a client that the host fences from the health scope and lets write the collection is refused its own
    new row, because the row's classes stay unproven until the store thread's row tick derives them."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter.governance import connector_boundary
    from evermatter.governance.principal import OWNER_AUDIENCE

    restrict_external(served, HEALTH)
    # Capture requires path-only membership. The existing Records projections carry row membership.
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    settle_lineage(served, writer)  # every stored row is proven, so only the new row can be unproven
    assert connector_boundary.write_ceiling(served, recorder) is not None, "the fence must confine the recorder"
    assert egress.caller_restricted(served, principal=recorder)

    with request_scope(recorder):
        appended = writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, why="capture")

    assert appended["outcome"] == "committed"


def test_a_fenced_records_writer_is_not_held_back_by_another_collections_backlog(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: rows that wait for lineage in another collection refuse a fenced writer's new row as "collection was
    not found", because the write counted the whole vault's backlog against its own proof budget."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID, OTHER

    from evermatter.collection_store import writer as collection_writer
    from evermatter.governance.principal import OWNER_AUDIENCE

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    settle_lineage(served, writer)
    # A budget of one row makes the owner's two new rows in another collection a backlog past it.
    monkeypatch.setattr(collection_writer, "BULK_UPSERT_MAX_ROWS", 1)
    with request_scope(OWNER):
        for item_key, title in (("44444444-4444-4444-8444-444444444444", "Tide table"),
                                ("55555555-5555-4555-8555-555555555555", "Ferry timetable")):
            writer.append_record(OTHER, item={"title": title}, item_key=item_key, why="capture")
    assert len(sensitivity_lineage.row_debt(writer.connection, limit=3)) == 2

    with request_scope(recorder):
        appended = writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, why="capture")

    assert appended["outcome"] == "committed"


def test_a_fenced_records_writer_retries_while_its_collections_rows_wait_for_lineage(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced writer whose collection holds rows that wait for lineage is told the collection does not
    exist, so it gives up on a write that the same request, sent a moment later, commits."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter.cli_ops import OpError
    from evermatter.governance.principal import OWNER_AUDIENCE

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    settle_lineage(served, writer)
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Tide table"}, item_key="44444444-4444-4444-8444-444444444444",
                             why="capture")

    with request_scope(recorder), pytest.raises(OpError) as refused:
        writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, why="capture")
    assert (refused.value.code, refused.value.details["status"]) == ("COLLECTION_STORE_BUSY", "retryable")

    settle_lineage(served, writer)
    with request_scope(recorder):
        appended = writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, why="capture")
    assert appended["outcome"] == "committed"


def test_a_row_that_its_proven_class_withholds_refuses_a_fenced_writer_alike_while_lineage_is_unsettled(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: while a backlog leaves the vault's lineage unsettled, a fenced writer is told to retry a write to a
    collection that holds a row its proven class withholds, and outside that window the same write is refused as
    "collection was not found": the difference tells the writer that the collection holds rows it may not read."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID, OTHER

    from evermatter import structured_collections
    from evermatter.cli_ops import OpError
    from evermatter.governance.principal import OWNER_AUDIENCE

    scan = "Knowledge Base/Sources/Clinic Scan.md"
    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    commit(writer, {scan: note(f"title: Clinic Scan\ntype: source\nexomem_id: {memory_refs.new_id()}\n{HEALTH}\n")})
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, sources=(scan,),
                             why="capture")
    settle_lineage(served, writer)
    # With a bound of no rows, one owed row anywhere leaves the vault's lineage unsettled for a filtering caller.
    monkeypatch.setattr(sensitivity_lineage, "OVERLAY_ITEMS", 0)

    def fenced_append():
        with request_scope(recorder), pytest.raises((OpError, structured_collections.CollectionError)) as refused:
            writer.append_record(CID, item={"title": "Harbour follow-up"},
                                 item_key="66666666-6666-4666-8666-666666666666", why="capture")
        return refused.value.code

    assert fenced_append() == "COLLECTION_NOT_FOUND"
    with request_scope(OWNER):
        writer.append_record(OTHER, item={"title": "Tide table"}, item_key="44444444-4444-4444-8444-444444444444",
                             why="capture")
    with closing(connection.open_reader(connection.store_path(served), governed=False)) as reader:
        reader.execute("BEGIN")
        assert sensitivity_lineage.overlay(reader, served).unsettled is not None

    assert fenced_append() == "COLLECTION_NOT_FOUND"


TIDES = "| Title | Count |\n|-------|------:|\n| High water | 2 |\n| Low water | 2 |\n"


def test_a_fenced_import_waits_while_its_collections_rows_wait_for_lineage(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: while rows of its collection wait for lineage, a fenced writer's import start is refused as
    "collection was not found", and its running job pauses as authority_lost ("the login or access ended"), so a job
    that a later tick could continue waits for a continuation that the person must send. Once the rows are proven,
    the resumed batch never commits: binding its rows' Sources after their proof owes them again, so the batch's own
    authority check pauses it for lineage on every tick."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter import auth_sessions
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import importer
    from evermatter.governance.principal import OWNER_AUDIENCE
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    # The granted principal has no login of its own; the job's login check is not under test here.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    # A Source with an identity: rows read from a file without one have unknown classes, which a fenced writer
    # may not hold.
    tides = "Knowledge Base/Sources/Harbour Tides.md"
    commit(writer, {tides: note(f"title: Harbour Tides\ntype: source\nexomem_id: {memory_refs.new_id()}\n", TIDES)})
    settle_lineage(served, writer)
    request = {"source_ref": tides, "format": "markdown-table", "mapping": {
        "table": 0, "fields": {"title": "Title", "count": {"from": "Count", "type": "integer"}}, "on_invalid": "skip",
        "coverage": {name: {"classification": None} for name in ("Title", "Count")}}}

    def owner_row(item_key, title):
        with request_scope(OWNER):
            writer.append_record(CID, item={"title": title}, item_key=item_key, why="capture")

    def ask(**body):
        with request_scope(recorder):
            return record_memory(served, "import", collection=CID, import_request=body)

    owner_row("44444444-4444-4444-8444-444444444444", "Tide table")
    with pytest.raises(OpError) as refused:
        ask(mode="start", **request)
    assert (refused.value.code, refused.value.details.get("status")) == ("COLLECTION_STORE_BUSY", "retryable")

    settle_lineage(served, writer)
    job = ask(mode="start", **request)
    owner_row("55555555-5555-4555-8555-555555555555", "Ferry timetable")
    importer.run_jobs(served)
    paused = ask(mode="status", continuation=job["continuation"])
    assert (paused["state"], paused["reason"], paused["error"]["code"]) == (
        "partial", "store_unavailable", "IMPORT_LINEAGE_PENDING")
    assert "sensitivity class" in paused["message"]

    settle_lineage(served, writer)
    importer.run_jobs(served)
    done = ask(mode="status", continuation=job["continuation"])
    assert (done["state"], done["rows"]["imported"]) == ("complete", 2)


def test_a_fenced_import_from_a_file_with_no_identity_is_refused_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced writer's import from a file with no memory identity (a raw CSV or spreadsheet, or Markdown
    without frontmatter) binds a job whose batches fail as "collection was not found": rows read from such a file
    have unknown classes, which a fenced writer may not hold. The start must refuse and say what to change, while
    the owner's import of the same file still binds."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter import auth_sessions, commands
    from evermatter.cli_ops import OpError
    from evermatter.governance.principal import OWNER_AUDIENCE
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    # The granted principal has no login of its own; the job's login check is not under test here.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    with request_scope(OWNER):
        tides = commands.op_preserve_evidence(served, "harbour", "tides", "tides.md", TIDES)["path"]
    settle_lineage(served, writer)
    start = {"mode": "start", "source_ref": tides, "format": "markdown-table", "mapping": {
        "table": 0, "fields": {"title": "Title", "count": {"from": "Count", "type": "integer"}}, "on_invalid": "skip",
        "coverage": {name: {"classification": None} for name in ("Title", "Count")}}}

    with request_scope(recorder), pytest.raises(OpError) as refused:
        record_memory(served, "import", collection=CID, import_request=start)
    assert (refused.value.code, refused.value.details["retryable"]) == ("SOURCE_IDENTITY_REQUIRED", False)
    assert "saved as a Source" in refused.value.message

    with request_scope(OWNER):
        owned = record_memory(served, "import", collection=CID, import_request=start)
    # Old debt, also before class policies: under an armed connector boundary the start's status reads partial.
    assert (owned["source_ref"], owned["error"]) == (tides, None)  # the owner's start binds a job from the file


def test_a_fenced_append_that_cites_a_source_with_no_identity_is_refused_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced writer's append that cites a Source with no memory identity is refused as "collection was
    not found", which names neither the cause nor the fix: the row's classes would be unknown."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter import structured_collections
    from evermatter.governance.principal import OWNER_AUDIENCE

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    scan = "Knowledge Base/Sources/Clinic Scan.md"
    commit(writer, {scan: note("title: Clinic Scan\ntype: source\n")})
    settle_lineage(served, writer)

    with request_scope(recorder), pytest.raises(structured_collections.CollectionError) as refused:
        writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, sources=(scan,),
                             why="capture")
    assert refused.value.code == "SOURCE_IDENTITY_REQUIRED"


def test_a_fenced_bulk_row_that_cites_a_source_with_no_identity_is_rejected_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced writer's bulk upsert whose row cites a Source with no memory identity is refused whole as
    "collection was not found", which names neither the row, the cause nor the fix."""
    from granted_writer import grant_writer
    from test_collection_store_writer import CID

    from evermatter.governance.principal import OWNER_AUDIENCE
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                            capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                            assign_public_vocabulary=True)(OWNER_AUDIENCE)
    scan = "Knowledge Base/Sources/Clinic Scan.md"
    commit(writer, {scan: note("title: Clinic Scan\ntype: source\n")})
    settle_lineage(served, writer)
    # A fenced writer's own inspect guards only the rows it can read, so the guard comes from the owner.
    with request_scope(OWNER):
        guard = writer.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]

    with request_scope(recorder):
        result = record_memory(served, "bulk_upsert", collection=CID, rows=[{"item": {"title": "Harbour follow-up"}}],
                               source=scan, on_reject="skip", why="capture", expected_container_hash=guard)
    assert [(row["outcome"], row["code"]) for row in result["rows"]] == [("rejected", "SOURCE_IDENTITY_REQUIRED")]


TIDES_KEY = "44444444-4444-4444-8444-444444444444"


def fenced_recorder(vault_root, tmp_path, monkeypatch):
    """A client that the host fences from the health scope and lets write the Records collections."""
    from granted_writer import grant_writer

    from evermatter.governance.principal import OWNER_AUDIENCE

    return grant_writer(vault_root, tmp_path, monkeypatch, writable_paths=["Records/**"],
                        capture_paths=["Knowledge Base/Records/Inbox"], protected=[SCOPE_ID],
                        assign_public_vocabulary=True)(OWNER_AUDIENCE)


def owner_guards(store_writer, cid):
    """A fenced writer's own inspect guards only the rows it can read, so a guard for the whole collection comes
    from the owner."""
    with request_scope(OWNER):
        return store_writer.inspect_collection(cid)["lifecycle_guards"]


def test_an_owner_revision_that_changes_no_row_input_leaves_every_row_proven(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: every manifest revision owes a lineage proof for every row of its collection, so a description edit
    makes a large collection's rows wait, and past the overlay's bound every filtering read in the vault refuses."""
    from test_collection_store_writer import CID, manifest_text

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    with request_scope(OWNER):
        tides = writer.append_record(CID, item={"title": "Tide table"}, item_key=TIDES_KEY, why="capture")
    settle_lineage(served, writer)
    # Two revisions leave the row's last proof two manifest versions behind.
    for marker in ("first", "second"):
        with request_scope(OWNER):
            writer.revise_collection(CID, manifest_text=manifest_text().replace(
                "title: Work", f"title: Work\ndescription: {marker} description"), why="describe",
                **owner_guards(writer, CID))
    assert sensitivity_lineage.row_debt(writer.connection, limit=100) == []

    # A fenced update of that row proves it in its own write, however many revisions passed since its last proof.
    with request_scope(recorder):
        updated = writer.update_record(
            CID, item_key=TIDES_KEY, changes={"title": "Tide tables"}, why="correct",
            expected_container_hash=owner_guards(writer, CID)["expected_container_hash"],
            expected_item_version=tides["after_item_hash"])
    assert updated["outcome"] == "committed"


def test_a_fenced_write_that_owes_more_row_proofs_than_one_write_settles_is_refused_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced revision that owes a proof for more rows than one write may prove is told to retry, and each
    retry rolls the debt back with the write, so the store thread never proves those rows and the retry never ends."""
    from test_collection_store_writer import CID, manifest_text

    from evermatter import structured_collections
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import writer as collection_writer

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Tide table"}, item_key=TIDES_KEY, why="capture")
    settle_lineage(served, writer)
    # A budget of one row stands in for a collection with more rows than one write may prove.
    monkeypatch.setattr(collection_writer, "BULK_UPSERT_MAX_ROWS", 1)
    # A new inheriting link field owes a proof for every row of the collection.
    linked = manifest_text().replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    about: {type: link, relation: cites}\n")

    def fenced_revision():
        with request_scope(recorder), pytest.raises((OpError, structured_collections.CollectionError)) as refused:
            writer.revise_collection(CID, manifest_text=linked, why="declare a source link", **owner_guards(writer, CID))
        return refused.value.code, (refused.value.details or {}).get("retryable")

    assert fenced_revision() == ("RESTRICTED_WRITE_TOO_LARGE", False)
    settle_lineage(served, writer)
    assert fenced_revision() == ("RESTRICTED_WRITE_TOO_LARGE", False)
    with request_scope(OWNER):  # the repair that the refusal names
        revised = writer.revise_collection(CID, manifest_text=linked, why="declare a source link",
                                           **owner_guards(writer, CID))
    assert revised["outcome"] == "committed"


def test_a_fenced_row_save_that_declares_a_field_proves_the_rows_that_the_field_owes(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """A save that declares a field in its row's transaction owes the proofs of the declaration before it writes the
    row, and settles them there, as the declaration's own transaction did."""
    from test_collection_store_writer import CID, manifest_text

    from evermatter import structured_collections
    from evermatter.collection_store import record_inputs

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Tide table"}, item_key=TIDES_KEY, why="capture")
    settle_lineage(served, writer)
    linked = manifest_text().replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    about: {type: link, relation: cites}\n")
    with request_scope(OWNER):
        path = writer.manifest_text(CID)[0].path
    declared = structured_collections.parse_manifest_bytes(served, path, linked.encode())
    revision = {"manifest_text": linked, "why": "declare a source link", **owner_guards(writer, CID)}

    with request_scope(recorder), record_inputs.declaring(declared, revision):
        appended = writer.append_record(CID, item={"title": "Harbour log"}, why="capture")

    assert appended["outcome"] == "committed"
    with request_scope(OWNER):
        assert "about" in writer.manifest_text(CID)[0].schema.fields


@pytest.mark.parametrize("saves_waiting", [False, True])
def test_deleting_a_page_whose_classes_are_unknown_keeps_its_citers_withheld(stored, writer, monkeypatch, saves_waiting):  # noqa: F811
    """Defect: deleting a page whose label cannot be read releases the notes that cite it, though they may still
    disclose a class that the label named."""
    restrict_external(stored, HEALTH)
    unregistered = "Knowledge Base/Notes/Odd Label.md"
    commit(writer, {
        unregistered: note("title: Odd Label\ntype: note\nsensitivity: [not-a-registered-class]\n"),
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Odd Label]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    with monkeypatch.context() as paused:
        if saves_waiting:
            # An unrelated save still waits for indexing, so the delete cannot read final lineage.
            paused.setattr(derivation, "committed", lambda *_arguments: None)
            commit(writer, {OPEN: note("title: Harbour Walk\ntype: note\n", "Added the route.\n")})
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(unregistered),)))
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)

    assert classes(stored, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}


def test_a_fenced_write_to_a_collection_that_holds_a_row_with_unknown_sources_is_refused_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: once the owner saves a row whose sources the store cannot assess, every fenced write to its collection
    is refused as "collection was not found", which names neither the cause nor the repair."""
    from test_collection_store_writer import CID

    from evermatter import structured_collections
    from evermatter.cli_ops import OpError

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    scan = "Knowledge Base/Sources/Clinic Scan.md"
    # A legacy Source has readable bytes but no identity with which to bind its incarnation.
    commit(writer, {scan: note("title: Clinic Scan\ntype: source\n")})
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Unassessed follow-up"}, item_key=FOLLOW_UP, sources=(scan,),
                             why="capture")
    settle_lineage(served, writer)

    with request_scope(recorder), pytest.raises((OpError, structured_collections.CollectionError)) as refused:
        writer.append_record(CID, item={"title": "Tide table"}, item_key=TIDES_KEY, why="capture")
    assert (refused.value.code, (refused.value.details or {}).get("retryable")) == ("ROW_SOURCES_UNKNOWN", False)


def before_lineage_upgrade(writer):  # noqa: F811
    # The store as a build without lineage left it: no lineage table and no debt trigger.
    with writer.handle.transaction() as tx:
        for kind, name in tx.execute("SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'table') "
                                     "AND name LIKE 'sensitivity_%' ORDER BY type = 'table'").fetchall():
            tx.execute(f"DROP {kind.upper()} {name}")


def test_deletion_before_the_first_lineage_batch_protects_the_remaining_citer(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: note('type: note\nsources: ["[[Clinic Visit]]"]\n')})
    before_lineage_upgrade(writer)
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(CLINIC),),
        ))
    with writer.handle.transaction() as tx:
        sensitivity_lineage.create_outside_tables(tx)
        sensitivity_lineage.create_schema(tx)
        sensitivity_lineage.rebuild(tx, stored)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}
    assert classes(stored, SUMMARY) == ("health",)


def test_a_fenced_write_retries_while_the_store_has_yet_to_create_its_lineage_tables(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: before the owner pass creates the lineage tables, a filtering read answers with the retry outcome and
    a fenced write with "collection was not found", so the writer gives up on a write that the pass makes possible."""
    from test_collection_store_writer import CID

    from evermatter.cli_ops import OpError

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    before_lineage_upgrade(writer)

    with request_scope(recorder), pytest.raises(OpError) as refused:
        writer.append_record(CID, item={"title": "Tide table"}, item_key=TIDES_KEY, why="capture")
    assert (refused.value.code, refused.value.details["status"]) == ("COLLECTION_STORE_BUSY", "retryable")


def test_a_removed_page_whose_label_cannot_be_read_is_listed_and_only_the_owner_can_assess_its_name(served, writer):  # noqa: F811
    """Defect: once a page whose label cannot be read is deleted, every later note that cites its title is withheld
    for good. The owner's settings list nothing to fix, and no call can change what the removed name holds."""
    from evermatter.cli_ops import OpError

    restrict_external(served, HEALTH)
    odd = "Knowledge Base/Notes/Odd Label.md"
    commit(writer, {
        odd: note("title: Odd Label\ntype: note\nsensitivity: [not-a-registered-class]\n"),
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Odd Label]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(odd),)))
    later = "Knowledge Base/Notes/Later Note.md"
    commit(writer, {
        "Knowledge Base/Notes/Odd Label Rewritten.md": note("title: Odd Label\ntype: note\n"),
        later: note('title: Later Note\ntype: note\nsources: ["[[Odd Label]]"]\n'),
    })
    settle_lineage(served, writer)
    assert withheld_from_external(served, [SUMMARY, later, OPEN]) == {SUMMARY, later}

    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(served)
    removed = {entry["item"]: entry for entry in view.get("retired_unreadable_items", [])}.get(odd, {})
    name = next(row for row in removed["names"] if row["name"] == "odd label" and row["citers"])
    assert name["citers"] == 2 and name["assessed"] is None

    # A caller with limits may not decide what the removed page held: an empty list would release its citers.
    assessment = {"sensitivity_lineage": {name["name_id"]: ["health"]}}
    with request_scope(EXTERNAL), pytest.raises(OpError) as refused:
        memory_settings.op_memory_settings(served, change=assessment)
    assert refused.value.code == sensitivity_classes.REMOVAL_CODE
    settle_lineage(served, writer)
    assert classes(served, later) == (sensitivity_classes.UNKNOWN,)

    with request_scope(OWNER):
        memory_settings.op_memory_settings(served, change=assessment)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == classes(served, later) == ("health",)
    with request_scope(OWNER):
        assert sensitivity_lineage.owner_view(served)["inheriting_unreadable"] == 0
    reads_as_fresh(served)


ODD = "Knowledge Base/Notes/Odd Label.md"
CHAIN = "Knowledge Base/Notes/Chain Note.md"


def remove_a_page_whose_label_names_no_class(served, writer):  # noqa: F811
    restrict_external(served, HEALTH)
    commit(writer, {
        ODD: note("title: Odd Label\ntype: note\nsensitivity: [helth]\n"),
        SUMMARY: note('title: Visit Summary\ntype: note\nsources: ["[[Odd Label]]"]\n'),
        CHAIN: note('title: Chain Note\ntype: note\nsources: ["[[Visit Summary]]"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(ODD),)))
    settle_lineage(served, writer)


def retired_entries(served):  # noqa: F811
    with request_scope(OWNER):
        return {entry["item"]: entry for entry in sensitivity_lineage.owner_view(served).get("retired_unreadable_items", [])}


def cited_name(entry):
    return next(row for row in entry["names"] if row["name"] == "odd label" and row["citers"])


def assess(served, assigned, *, name_id=None):  # noqa: F811
    if name_id is None:
        name_id = cited_name(retired_entries(served)[ODD])["name_id"]
    with request_scope(OWNER):
        memory_settings.op_memory_settings(served, change={"sensitivity_lineage": {name_id: assigned}})


def test_the_owner_sees_which_removed_page_left_a_name_and_what_its_label_said(served, writer):  # noqa: F811
    """Defect: the listing gives bare names, so the owner assesses blind. It hides the removed page, its unreadable
    label and which names that one page left."""
    from evermatter import prominence_preferences
    from evermatter.cli_ops import OpError

    remove_a_page_whose_label_names_no_class(served, writer)
    left = {key.removeprefix("\x00") for (key,) in writer.connection.execute(
        "SELECT DISTINCT lookup_key FROM sensitivity_retired WHERE class = ?", (sensitivity_classes.UNKNOWN,))}

    removed = retired_entries(served).get(ODD)
    assert removed is not None and removed["label"] == ["helth"]
    assert {name["name"] for name in removed["names"]} == left
    assert all(name["assessed"] is None for name in removed["names"])

    # An assessment releases citers, so it never shares a call with another setting that could fail after it.
    revision = prominence_preferences.inspect(served)["revision"]
    with request_scope(OWNER), pytest.raises(OpError) as mixed:
        memory_settings.op_memory_settings(
            served, change={"sensitivity_lineage": {cited_name(removed)["name_id"]: []}, "involvement": "light"})
    assert mixed.value.code == memory_settings.LINEAGE_ALONE_CODE
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    assert prominence_preferences.inspect(served)["revision"] == revision


def test_the_owner_can_redo_an_assessment_and_each_one_is_recorded(served, writer):  # noqa: F811
    """Defect: an assessment cannot be redone. Once the owner assesses a name, a second assessment of the same name is
    refused as unlisted, so a mistaken empty list releases its citers for good, and nothing records who decided it."""
    remove_a_page_whose_label_names_no_class(served, writer)

    assess(served, [])
    # The citers keep the marker until the recheck lifts it: nothing is released inside the owner's call.
    assert classes(served, SUMMARY) == classes(served, CHAIN) == (sensitivity_classes.UNKNOWN,)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == classes(served, CHAIN) == ()

    assess(served, ["health"])
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == classes(served, CHAIN) == ("health",)

    assess(served, [])
    assert classes(served, SUMMARY) == classes(served, CHAIN) == ("health",)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == classes(served, CHAIN) == ()

    name = cited_name(retired_entries(served)[ODD])
    assert name["assessed"]["classes"] == [] and name["assessed"]["by"] == OWNER.audience_id
    recorded = [(json.loads(prior), json.loads(given), actor) for prior, given, actor in writer.connection.execute(
        f"SELECT prior, assessed, actor FROM {sensitivity_lineage.ASSESSMENTS} WHERE name_id = ? ORDER BY seq",
        (name["name_id"],))]
    assert recorded == [([sensitivity_classes.UNKNOWN], [], OWNER.audience_id),
                        ([], ["health"], OWNER.audience_id),
                        (["health"], [], OWNER.audience_id)]
    reads_as_fresh(served)


def test_repeated_removal_of_the_same_path_keeps_each_unknown_source_separate(served, writer):  # noqa: F811
    from evermatter.cli_ops import OpError

    remove_a_page_whose_label_names_no_class(served, writer)
    first = cited_name(retired_entries(served)[ODD])["name_id"]
    commit(writer, {ODD: note("title: Odd Label\ntype: note\nsensitivity: [helth]\n")})
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(ODD),)))
    settle_lineage(served, writer)
    with request_scope(OWNER):
        page = sensitivity_lineage.owner_view(served, limit=1)
        assert page["more"]
        following = memory_settings.op_memory_settings(served, more=page["more"])["sensitivity_lineage"]
        assert following["more"] is None
        entries = page["retired_unreadable_items"] + following["retired_unreadable_items"]
    names = {cited_name(entry)["name_id"] for entry in entries if entry["item"] == ODD}
    assert len(names) == 2 and first in names
    second, = names - {first}
    other_names = {name["name_id"]: [] for entry in entries for name in entry["names"] if name["name_id"] not in names}
    if other_names:
        with request_scope(OWNER):
            memory_settings.op_memory_settings(served, change={"sensitivity_lineage": other_names})
    assess(served, [], name_id=first)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    with request_scope(OWNER):
        outstanding = sensitivity_lineage.owner_view(served, limit=1)
        assert cited_name(outstanding["retired_unreadable_items"][0])["name_id"] == second
    with pytest.raises(OpError, match="list"):
        assess(served, None, name_id=second)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    assess(served, [], name_id=second)
    settle_lineage(served, writer)
    assert classes(served, SUMMARY) == ()
    assess(served, {"unknown": True}, name_id=first)
    assert classes(served, SUMMARY) == (sensitivity_classes.UNKNOWN,)
    settle_lineage(served, writer)
    assert classes(served, CHAIN) == (sensitivity_classes.UNKNOWN,)
    with request_scope(OWNER):
        page = sensitivity_lineage.owner_view(served, limit=1)
        following = sensitivity_lineage.owner_view(served, limit=1, more=page["more"])
        assert following["more"] is None
        listed = [cited_name(group["retired_unreadable_items"][0]) for group in (page, following)]
        assert [name["name_id"] for name in listed] == [first, second]
        decisions = {name["name_id"]: name["assessed"] for name in listed}
        assert decisions[first]["unknown"] is True and decisions[second]["classes"] == []
        assert decisions[first]["by"] == OWNER.audience_id and decisions[first]["at"]
    exported = {row["name_id"]: row for row in sensitivity_lineage.removal_evidence(writer.connection)}
    assert exported[first]["removal_id"] != exported[second]["removal_id"]
    log = sensitivity_lineage.assessments(writer.connection)
    assert [row["name_id"] for row in log if row["name_id"] in names] == [first, second, first]
    reads_as_fresh(served)


def test_a_fenced_import_that_meets_a_row_with_unknown_sources_pauses_by_name(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a fenced import whose collection gains a row with unknown sources pauses as "the login or access
    ended", and its continuation answers with a retryable refusal, so the person retries a job that only the
    owner can unblock."""
    from test_collection_store_writer import CID

    from evermatter import auth_sessions, structured_collections
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import importer
    from evermatter.record_memory import record_memory

    restrict_external(served, HEALTH)
    recorder = fenced_recorder(served, tmp_path, monkeypatch)
    # The fenced principal has no login of its own; the job's login check is not under test here.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    tides = "Knowledge Base/Sources/Harbour Tides.md"
    scan = "Knowledge Base/Sources/Clinic Scan.md"
    commit(writer, {
        tides: note(f"title: Harbour Tides\ntype: source\nexomem_id: {memory_refs.new_id()}\n", TIDES),
        # A legacy Source has readable bytes but no identity with which to bind its incarnation.
        scan: note("title: Clinic Scan\ntype: source\n"),
    })
    settle_lineage(served, writer)

    def ask(**body):
        with request_scope(recorder):
            return record_memory(served, "import", collection=CID, import_request=body)

    job = ask(mode="start", source_ref=tides, format="markdown-table", mapping={
        "table": 0, "fields": {"title": "Title", "count": {"from": "Count", "type": "integer"}}, "on_invalid": "skip",
        "coverage": {name: {"classification": None} for name in ("Title", "Count")}})
    with request_scope(OWNER):
        unassessed = writer.append_record(CID, item={"title": "Unassessed follow-up"}, item_key=FOLLOW_UP,
                                          sources=(scan,), why="capture")
    settle_lineage(served, writer)
    importer.run_jobs(served)
    paused = ask(mode="status", continuation=job["continuation"])
    assert (paused["state"], paused["reason"], (paused["error"] or {}).get("code")) == (
        "partial", "authority_lost", "ROW_SOURCES_UNKNOWN")
    assert "owner" in paused["message"]
    with pytest.raises((OpError, structured_collections.CollectionError)) as refused:
        ask(mode="start", continuation=job["continuation"])
    assert (refused.value.code, (refused.value.details or {}).get("retryable")) == ("ROW_SOURCES_UNKNOWN", False)

    # The owner repairs the row by dropping the Source it cannot assess, and the same continuation resumes the job.
    with request_scope(OWNER):
        writer.update_record(CID, item_key=FOLLOW_UP, changes={"title": "Assessed follow-up"}, why="correct",
                             expected_item_version=unassessed["after_item_hash"],
                             expected_container_hash=owner_guards(writer, CID)["expected_container_hash"])
    settle_lineage(served, writer)
    assert ask(mode="start", continuation=job["continuation"])["state"] == "running"
    importer.run_jobs(served)
    done = ask(mode="status", continuation=job["continuation"])
    assert (done["state"], done["error"]) == ("complete", None)
