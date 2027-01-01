"""What the activation index and the context catalogue list in a store-mode vault.

A page is listed as soon as its commit returns, not when the projector writes its file. The vault
is the migration suite's generated vault, in store mode, with no projector: a committed page has no
file until a test writes one.
"""

from __future__ import annotations

import json
import threading

import pytest
import test_merged_page_names_in_use as people
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import NEW, put, stored, writer  # noqa: F401

from evermatter import (
    activation_manifest,
    context_catalogue,
    entity_candidates,
    find,
    record_governance,
    reserved_paths,
    working_set_index,
    working_set_runtime,
)
from evermatter.vault_store import mode, write

ARCHIVED = "Knowledge Base/_archive/Gamma Old.md"
TRASHED = "Knowledge Base/_trash/Gamma Gone.md"
PAGE = b"---\ntitle: Gamma\ntype: note\n---\n# Gamma\n\nA page that only the store holds.\n"
INSIGHT = "Knowledge Base/Notes/Insights/Tide Table.md"
INSIGHT_V1 = b"---\ntype: insight\nstatus: active\n---\n\n# Tide Table\n\nFirst reading.\n"
INSIGHT_V2 = INSIGHT_V1.replace(b"First", b"Second")
OTHER = f"{people.PEOPLE}/Wren Oakes.md"
DELTA = "Knowledge Base/Entities/Delta.md"
DELTA_LINKING_ALPHA = (
    b"---\ntitle: Delta\ntype: entity\nentity_type: person\n---\n# Delta\n\nSee [[Alpha]] for more.\n"
)
ALPHA_WITH_ALIAS = (
    b"---\ntitle: Alpha\ntype: note\naliases: [Alpha Prime]\n---\n# Alpha\n\n"
    b"An edit that only the store holds.\n"
)


def current_index(root):
    """The index as recall_context gets it: refreshed to the stamp of the vault's current state."""
    stamp = working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))
    state, index, stale = working_set_runtime.ensure_index(root, freshness_stamp=stamp)
    assert (state, stale) == (working_set_runtime.READY, False)
    return index, stamp


def test_a_page_is_listed_as_soon_as_it_is_committed(stored, writer):  # noqa: F811
    """A profile or a map omitted a just-saved page while it reported ready and current: the index
    listed pages by walking the disk, and the page's file did not exist yet."""
    stamp = current_index(stored)[1]
    # The catalogue is warm, as a running service holds it.
    context_catalogue.ensure_unlisted(stored, freshness_stamp=stamp)
    write.commit(writer, put(NEW, PAGE))
    assert not (stored / NEW).exists()

    index, stamp = current_index(stored)
    assert index.resolve_names(["Gamma"]) == {"gamma": (NEW,)}
    _state, catalogue, _unlisted = context_catalogue.ensure_unlisted(stored, freshness_stamp=stamp)
    assert NEW in {entry.path for entry in catalogue.entries()}


@pytest.mark.parametrize("remembered_container", [False, True], ids=["container-proof", "connector-membership"])
def test_activation_packet_keeps_stored_evidence_without_waiting_for_a_file_candidate(
    stored, writer, monkeypatch, remembered_container,  # noqa: F811
):
    from evermatter import context_refs, document_containers, readiness, request_budget
    from evermatter import vault as vault_module
    from evermatter.cli_ops import OpError
    from evermatter.governance import connector_boundary, egress
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault_store import read

    write.commit(writer, put(NEW, PAGE))
    file_path = "Reference/Unverified member.md"
    outside = stored / file_path
    outside.parent.mkdir()
    header = b"title: Unverified member" if remembered_container else b"container_member: unresolved"
    outside.write_bytes(b"---\n" + header + b"\n---\nPrivate candidate bytes.\n")
    assert not (stored / NEW).exists()
    assert read.serves(stored, NEW) and not read.serves(stored, file_path)
    who = owner_principal(surface="rest")
    if remembered_container:
        monkeypatch.setattr(vault_module, "STAT_GENERATION_TRUSTED", True)
        monkeypatch.setattr(vault_module, "GENERATION_RACY_WINDOW_NS", 0)
        assert document_containers.parent_for_path(stored, file_path) is None
        assert document_containers._remembered_unclaimed(stored.resolve(), file_path)
        ceiling = connector_boundary.Snapshot("fixture", frozenset({"protected-scope"}), (), ())
        monkeypatch.setattr(connector_boundary, "snapshot", lambda *a, **k: ceiling)

    started, release = threading.Event(), threading.Event()
    build = reserved_paths._build_baseline_identity_catalogue
    join = reserved_paths.await_identity_catalogue_warm

    def held_build(root, **kwargs):
        started.set()
        assert release.wait(30)
        return build(root, **kwargs)

    def unexpected_join(*args, **kwargs):
        pytest.fail("the mixed packet joined the held file inventory build")

    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    monkeypatch.setattr(reserved_paths, "_build_baseline_identity_catalogue", held_build)
    monkeypatch.setattr(reserved_paths, "await_identity_catalogue_warm", unexpected_join)
    reserved_paths.schedule_identity_catalogue_warm(stored, defer_projections=True)
    try:
        assert started.wait(10)
        with pytest.raises(OpError, match="MUTATION_WARMING"), reserved_paths.without_identity_catalogue_wait():
            egress.content_permits(stored, file_path, who)

        units = [
            {"ref": f"{context_refs.vault_ref(path)}#unit-evidence", "role": "constraints",
             "text": text, "provenance": {"path": path, "level": "unit"}}
            for path, text in [(NEW, "Stored evidence."), (file_path, "Private candidate bytes.")]
        ]
        packet = {"anchors": [{"ref": NEW, "path": NEW, "status": "resolved"}], "units": units,
                  "pointers": [], "roles": [], "ambiguity": [], "missing": [], "abstained": False}
        with request_scope(who), read.request_snapshot(stored), request_budget.bound_to(50):
            guarded = egress.guard_working_set(stored, packet, egress.AnnotatedHits(hits=[]))
            keep = egress.content_permits_filter(stored, who)
            assert keep(NEW) and not keep(file_path)
            admission = egress.admission_of(egress.content_admission(stored, who))
            assert admission.decide(file_path, True) == (False, False)
        assert guarded is not None and not guarded["abstained"]
        assert [unit["text"] for unit in guarded["units"]] == ["Stored evidence."]
        assert guarded["missing"] == [] and file_path not in json.dumps(guarded)
        assert not reserved_paths.identity_catalogue_ready(stored)
    finally:
        release.set()
        join(stored, 10)


def test_an_edit_that_only_the_store_holds_replaces_the_entry_that_the_old_file_gave(
    stored, writer, monkeypatch  # noqa: F811
):
    """The old file keeps its stat, so a stored page keyed on the file's stat would reuse the entry
    that the old bytes gave, in the index and in the catalogue."""
    # The fixture's files are seconds old, inside the window that stops a file's entry being reused
    # (the window reads the change time too, which back-dating a file cannot move).
    monkeypatch.setattr(working_set_index, "_RACY_WINDOW_NS", 0)
    index, stamp = current_index(stored)
    assert index.resolve_names(["Alpha Prime"]) == {}
    context_catalogue.ensure_unlisted(stored, freshness_stamp=stamp)
    write.commit(writer, put(ALPHA, ALPHA_WITH_ALIAS))
    assert b"Alpha Prime" not in (stored / ALPHA).read_bytes()

    index, stamp = current_index(stored)
    assert index.resolve_names(["Alpha Prime"]) == {"alpha prime": (ALPHA,)}
    _state, catalogue, _unlisted = context_catalogue.ensure_unlisted(stored, freshness_stamp=stamp)
    [entry] = [entry for entry in catalogue.entries() if entry.path == ALPHA]
    assert "An edit that only the store holds." in entry.description


def test_the_index_lists_a_stored_page_by_the_walks_folder_rule(stored, writer):  # noqa: F811
    """An archived page stays listed, as its file would be, and a page under a skipped folder stays
    out. The find corpus's folder rule would drop the first."""
    write.commit(writer, put(ARCHIVED, PAGE))
    write.commit(writer, put(TRASHED, PAGE.replace(b"Gamma", b"Gamma Gone")))

    names = current_index(stored)[0].resolve_names(["Gamma", "Gamma Gone"])
    assert names == {"gamma": (ARCHIVED,)}


def test_a_background_built_index_follows_the_store_revision_while_the_projections_wait(
    stored, writer, monkeypatch  # noqa: F811
):
    """A rehearsal answered the working set as stale and left out a link while projections were queued.
    The lag is the background build's, which reads the store: the build ends with the link in place
    while the projector has still written nothing."""
    monkeypatch.setattr(working_set_runtime, "_managed", lambda: True)
    monkeypatch.setattr(reserved_paths, "identity_catalogue_ready", lambda _root: True)

    def ensure():
        stamp = working_set_runtime._key_text(find.FreshnessSnapshot(stored).projection_key("kb"))
        return working_set_runtime.ensure_index(stored, freshness_stamp=stamp)

    ensure()
    working_set_runtime.join_builds(stored)
    state, _index, stale = ensure()
    assert (state, stale) == (working_set_runtime.READY, False)
    write.commit(writer, put(DELTA, DELTA_LINKING_ALPHA))
    assert mode.projections_queued(stored) and not (stored / DELTA).exists()

    state, _index, _stale = ensure()
    assert state == working_set_runtime.READY  # stale until the build lands, which can be before this call
    working_set_runtime.join_builds(stored)

    state, index, stale = ensure()
    assert (state, stale) == (working_set_runtime.READY, False)
    assert mode.projections_queued(stored)
    [anchor] = [anchor for anchor in index.anchors() if anchor.path == DELTA]
    assert ALPHA in anchor.neighbourhood


def test_the_activation_census_lists_a_page_that_only_the_store_holds(stored, writer):  # noqa: F811
    """The census walked the Knowledge Base folder, so a page whose file the projector had not
    written was missing from the activation snapshot."""
    write.commit(writer, put(INSIGHT, INSIGHT_V1))
    write.commit(writer, put(INSIGHT, INSIGHT_V2))
    assert not (stored / INSIGHT).exists()

    census = activation_manifest.build_census(stored)

    assert census.by_path[INSIGHT].source_hash == activation_manifest.baseline_hash(
        INSIGHT_V2.decode()
    )


def test_the_record_link_walk_indexes_a_page_that_only_the_store_holds(stored, writer):  # noqa: F811
    """A bare title in a record's link field resolved against the pages that have a file: a page
    saved a moment ago was withheld as if it did not exist."""
    write.commit(writer, put(NEW, PAGE))
    assert not (stored / NEW).exists()
    links = record_governance._LinkProjector.create(stored, None)

    assert links._walk_candidate_index() is True

    assert links.resolver.title_key_for_path(NEW) == "gamma"


@pytest.fixture
def reads(monkeypatch):
    seen = []
    read = entity_candidates.read_guarded_text

    def counted(root, path, *args, **kwargs):
        seen.append(path.relative_to(root).as_posix())
        return read(root, path, *args, **kwargs)

    monkeypatch.setattr(entity_candidates, "read_guarded_text", counted)
    return seen


def _merge_in_store(root, writer):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(people.KEPT, people._kept().encode()),
            write.PagePut(people.ARCHIVED, people._person("Bryony", people.MERGED_ID, status="archived").encode()),
        ),
        deletes=(write.PageDelete(people.MERGED),),
    ))


def test_a_name_is_looked_up_in_the_index_and_answers_with_live_pages_only(stored, writer, reads):  # noqa: F811
    """A create that reads the file of every entity, a merged page that still answers for its name from the archive or
    from a stale index, and a page whose name only a commit after the last build shows."""
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut(people.KEPT, people._kept(merged=False).encode()),
        write.PagePut(people.MERGED, people._person("Bryony", people.MERGED_ID).encode()),
        write.PagePut(OTHER, people._person("Wren Oakes", "00000000-0000-4000-8000-0000000000c2").encode()),
    )))
    working_set_index.WorkingSetIndex(stored).rebuild()

    assert entity_candidates.claimed_names(stored, ["Bryony", "Wren  Oakes"]) == {
        "Bryony": (people.MERGED,), "Wren  Oakes": (OTHER,),
    }
    reads.clear()
    assert entity_candidates.resolve_entity_candidate(stored, name="Bryony")["candidates"][0]["path"] == people.MERGED
    assert set(reads) == {people.MERGED}

    _merge_in_store(stored, writer)

    for _state in ("index behind", "index built"):
        reads.clear()
        found = entity_candidates.resolve_entity_candidate(stored, name="Bryony")
        assert [(item["path"], item["matched_by"]) for item in found["candidates"]] == [(people.KEPT, "alias")], _state
        assert OTHER not in reads
        assert entity_candidates.claimed_names(stored, ["Bryony"]) == {"Bryony": (people.KEPT,)}, _state
        working_set_index.WorkingSetIndex(stored).rebuild()
    # The guard against withheld names still knows the archived page by its name.
    assert set(working_set_index.WorkingSetIndex(stored).resolve_names(["Bryony"])["bryony"]) == {people.KEPT, people.ARCHIVED}
