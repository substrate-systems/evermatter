"""Sensitivity lineage: a class that a page names reaches every item that discloses the page, under a policy that
selects pages by class, and an item whose classes the store cannot prove is withheld, never read as unclassified.

OpenSpec derive-sensitivity-lineage. Each test runs in store mode with a policy whose one scope selects
`sensitivity: ["health"]` and withholds it from the external caller. The page names, titles and classes are
invented.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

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
from evermatter.collection_store import connection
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


def settle_lineage(root, bound):
    """Run the store thread's lineage ticks until nothing is due."""
    for _ in range(60):
        if sensitivity_lineage.settle(root, bound) != rederive.ADVANCED:
            return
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


def test_a_memory_ref_claim_reaches_the_page_that_holds_the_identity(stored, writer):  # noqa: F811
    """Defect: a citation written as a memory ref, the form a save records, is not resolved to its page."""
    restrict_external(stored, HEALTH)
    identity = memory_refs.new_id()
    labelled, _ = memory_refs.add_id_to_markdown(LABELLED.decode(), identity)
    commit(writer, {CLINIC: labelled.encode()})
    commit(writer, {SUMMARY: note(
        f'title: Visit Summary\ntype: note\nsources: ["{memory_refs.memory_ref(identity)}"]\n',
    )})

    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY]) == {SUMMARY}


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
        assert sentence in memory_settings._state_sentences(stored, view)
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
    monkeypatch.setattr(sensitivity_lineage, "_read", lambda conn, keys: lineage_reads.append(keys) or real_read(conn, keys))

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
    monkeypatch.setattr(sensitivity_lineage, "_read", lambda conn, keys: lineage_reads.append(len(keys)) or real_read(conn, keys))

    assert withheld_from_external(stored, [CLINIC, *list(walks)[:2]]) == {CLINIC}
    few = len(lineage_reads)
    lineage_reads.clear()
    assert withheld_from_external(stored, [CLINIC, *walks]) == {CLINIC}

    assert len(lineage_reads) == few
    assert sum(lineage_reads) >= len(walks) + 1


FOLLOW_UP = "33333333-3333-4333-8333-333333333333"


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
