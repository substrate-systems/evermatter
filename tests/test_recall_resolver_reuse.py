"""The resident recall resolver serves on when the store's checkpoint moved and no page's name did.

A registry batch moves the checkpoint of the whole corpus. The next reader misses on it, reads the current entries and
compares them with the maps that it holds. It may keep the maps only when a build from the entries gives the same ones.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import CLAIM, EVIDENCE, PAGES, end_registry_pass
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401

from evermatter import find
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import WikilinkResolver
from evermatter.vault_store import read, rederive, write

ROOT = Path("/nonexistent-vault")
ENTRIES = [
    ("Knowledge Base/Notes/Beacon.md", "Beacon"),
    ("Knowledge Base/Notes/Hidden/Beacon.md", "The Old Beacon"),
    ("Knowledge Base/Notes/Quay.md", None),
    ("Harbour Log.md", "Beacon"),
]


def maps(resolver):
    return (
        set(resolver.full_paths), set(resolver.kb_stripped), dict(resolver.stems), dict(resolver.titles),
        dict(resolver.candidates_by_key), dict(resolver.link_index),
    )


def changed(position, entry):
    return [*ENTRIES[:position], *([entry] if entry else []), *ENTRIES[position + 1:]]


@pytest.mark.parametrize(("entries", "holds"), [
    (list(reversed(ENTRIES)), True),
    (changed(0, ("Knowledge Base/Notes/Beacon.md", "  Beacon ")), True),
    (changed(0, ("Knowledge Base/Notes/Beacon.md", "beacon")), False),
    (changed(0, ("Knowledge Base/Notes/Beacon.md", None)), False),
    (changed(2, ("Knowledge Base/Notes/Quay.md", "Quay")), False),
    (changed(2, ("Knowledge Base/Notes/Pier.md", None)), False),
    (changed(2, None), False),
    ([*ENTRIES, ("Knowledge Base/Notes/Pier.md", None)], False),
    ([], False),
], ids=["other order", "padded title", "title case", "title gone", "title added", "path moved", "page gone",
        "page added", "no page"])
def test_the_maps_hold_a_build_exactly_when_the_build_gives_the_same_maps(entries, holds):
    resident = WikilinkResolver.from_entries(ROOT, ENTRIES)
    assert resident.holds_build_of(entries) is holds
    assert (maps(resident) == maps(WikilinkResolver.from_entries(ROOT, entries))) is holds


def test_a_patched_resolver_holds_the_build_of_the_pages_that_it_was_patched_to():
    resident = WikilinkResolver.from_entries(ROOT, ENTRIES)
    resident._remove_entry("Knowledge Base/Notes/Quay.md")
    resident._add_entry("Knowledge Base/Notes/Pier.md", "pier", "Pier")
    entries = changed(2, ("Knowledge Base/Notes/Pier.md", "Pier"))
    assert not resident.holds_build_of(ENTRIES)
    assert resident.holds_build_of(entries)
    assert maps(resident) == maps(WikilinkResolver.from_entries(ROOT, entries))


def test_maps_made_under_another_managed_root_hold_no_build(monkeypatch):
    """The short form of a path leaves the managed root's name out, so it follows a change of that name."""
    resident = WikilinkResolver.from_entries(ROOT, ENTRIES)
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", "Library")
    assert maps(resident) != maps(WikilinkResolver.from_entries(ROOT, ENTRIES))
    assert not resident.holds_build_of(ENTRIES)


def test_only_a_published_resolver_without_a_requests_claims_serves_on():
    resident = WikilinkResolver.from_entries(ROOT, ENTRIES)
    token = resident.publication = object()
    resident._prior_claims, resident.folder_memo = object(), {"folders": frozenset({"Notes"})}
    copy = find._resident_build(((), resident, token), ENTRIES)
    assert copy is not resident and copy.publication is token and maps(copy) == maps(resident)
    assert copy._prior_claims is None and not copy.folder_memo, "what was read beside the maps is read again"
    assert resident._prior_claims is not None, "a reader at the older checkpoint keeps its resolver"

    assert find._resident_build(None, ENTRIES) is None
    untold = WikilinkResolver.from_entries(ROOT, ENTRIES)
    assert find._resident_build(((), untold, None), ENTRIES) is None, "no token would tell of a patch in place"
    assert find._resident_build(((), resident, token), ENTRIES[1:]) is None
    resident.bound_claims = object()
    assert find._resident_build(((), resident, token), ENTRIES) is None
    resident.bound_claims = None
    resident._add_entry(*ENTRIES[2])  # a patch in place drops the token
    assert find._resident_build(((), resident, token), ENTRIES) is None


@pytest.fixture
def builds(monkeypatch):
    """The entries of each resolver built from entries."""
    built, real = [], WikilinkResolver.from_entries.__func__

    def counted(cls, root, entries):
        built.append(list(entries))
        return real(cls, root, built[-1])

    monkeypatch.setattr(WikilinkResolver, "from_entries", classmethod(counted))
    return built


def resolver_in_a_request(root):
    with request_scope(owner_principal(surface="library")), read.request_snapshot(root):
        return find.recall_resolver_snapshot(root)


def read_and_count(root, builds):
    """The resolver of a new request, and how many builds that request made. The store's own work builds others."""
    builds.clear()
    return resolver_in_a_request(root), len(builds)


def resolver_after_a_commit(root, bound, builds):
    """The resolver that one build publishes after a commit, which leaves a registry pass work to do."""
    write.commit(bound, put(CLAIM, PAGES[CLAIM].encode()))
    find.clear_cache()
    first, built = read_and_count(root, builds)
    assert built == 1
    return first


def registry_batch(root, bound):
    """One batch of a registry pass: it moves the store's revision and changes no page."""
    with bound.handle.transaction() as tx:
        rederive._set(tx, rederive.OVERLAY_REVISION, str(read.current_revision(root)))
    before = read.current_revision(root)
    assert rederive.settle(root, bound) == rederive.ADVANCED
    assert read.current_revision(root) != before


def test_a_registry_batch_keeps_the_maps_and_a_renamed_page_does_not(stored, writer, builds):
    """Defect: a whole build after each batch of a pass that changes no name, or maps that outlive a rename."""
    first = resolver_after_a_commit(stored, writer, builds)
    for _batch in range(2):
        registry_batch(stored, writer)
        kept, built = read_and_count(stored, builds)
        assert not built, "a batch that changes no page's name builds no resolver"
        assert kept.publication is first.publication and maps(kept) == maps(first)
    end_registry_pass(writer)

    write.commit(writer, put(EVIDENCE, PAGES[EVIDENCE].replace("title: Tide Evidence", "title: Tide Proof").encode()))
    registry_batch(stored, writer)
    renamed = resolver_in_a_request(stored)
    assert renamed.publication is not first.publication
    find.clear_cache()
    assert maps(renamed) == maps(resolver_in_a_request(stored)) != maps(first)


def test_an_exclusion_takes_a_name_out_of_the_maps_and_its_removal_brings_the_name_back(stored, writer, builds):
    """The entries leave out what the access file excludes, for every caller, so the kept maps hold no build of them.

    A registry batch lands with each edit of the file, as a pass can run while the owner edits it."""
    first = resolver_after_a_commit(stored, writer, builds)
    name = CLAIM.removesuffix(".md")

    def candidates(resolver):
        return {found.path for group in resolver.candidates_by_key.values() for found in group}

    assert name in first.full_paths and CLAIM in candidates(first)
    access_file = stored / "Knowledge Base" / "_access.yaml"

    access_file.write_text(f"excluded:\n  - {CLAIM.removeprefix('Knowledge Base/')}\n", encoding="utf-8")
    registry_batch(stored, writer)
    excluded, built = read_and_count(stored, builds)
    assert built == 1
    assert set(excluded.full_paths) == set(first.full_paths) - {name}
    assert candidates(excluded) == candidates(first) - {CLAIM}
    registry_batch(stored, writer)
    kept, built = read_and_count(stored, builds)
    assert not built and maps(kept) == maps(excluded)

    access_file.unlink()
    registry_batch(stored, writer)
    back, built = read_and_count(stored, builds)
    assert built == 1 and maps(back) == maps(first)


def test_a_resolver_replaced_during_the_comparison_is_not_the_one_that_serves_on(stored, writer, builds, monkeypatch):
    """Defect: a save patches the resident maps while a reader compares them, and the reader publishes them as current."""
    first = resolver_after_a_commit(stored, writer, builds)
    registry_batch(stored, writer)
    real = WikilinkResolver.holds_build_of

    def patched_meanwhile(self, entries):
        held = real(self, entries)
        identity, _resolver, _token = find._RECALL_RESOLVER_CACHE[stored]
        other = self.fork()
        other._add_entry("Knowledge Base/Notes/Landed Meanwhile.md", "landed meanwhile", "Landed Meanwhile")
        other.publication = object()
        find._RECALL_RESOLVER_CACHE[stored] = (identity, other, other.publication)
        return held

    monkeypatch.setattr(WikilinkResolver, "holds_build_of", patched_meanwhile)
    seen, built = read_and_count(stored, builds)
    assert built == 1, "the reader builds from the entries of its own snapshot"
    assert maps(seen) == maps(first)


def test_a_vaults_maps_never_serve_another_vault(tmp_path, monkeypatch):
    """Two vaults hold the same page paths under other titles, and each reader asks in turn."""
    from evermatter import freshness, lexstore

    monkeypatch.setenv("EVERMATTER_DISABLE_RESOLVER_WARM", "1")
    roots = []
    for name in ("one", "two"):
        root = tmp_path / name
        page = root / "Knowledge Base/Notes/Beacon.md"
        page.parent.mkdir(parents=True)
        page.write_text(f"---\ntitle: Beacon {name}\n---\nA light.\n")
        roots.append(root)
    find.clear_cache()
    try:
        for _turn in range(2):
            for root in roots:
                titles = set(find.recall_resolver_snapshot(root).titles)
                assert titles == {f"beacon {root.name}"}
                find._RECALL_RESOLVER_CHECKPOINTS.pop(root, None)
    finally:
        freshness.clear()
        lexstore.clear_stores()
        find.clear_cache()
