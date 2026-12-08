"""A filtering caller's sidecar readers take its page cut before they rank, count or cap.

OpenSpec join-page-visibility-in-the-store, D9. The embedding sidecar and the working-set index apply the request's
page cut inside their own read methods. A withheld page then takes no top-k slot of a vector search, no top-n slot of a
write's overlap advisory and no place in an anchor's neighbourhood, and no page that the store holds costs the caller a
release decision of its own. Each restricted answer must be the one that the same caller gets once the withheld pages
are deleted.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_embeddings import Encoder, catch_up, encoder, index_of  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_page_cut import SECRET_TAG, note, store_vault
from test_vault_store_readers import EXTERNAL
from test_vault_store_visibility_parity import delete_pages

from evermatter import corpus_aware, working_set, working_set_index, working_set_resolve
from evermatter.governance import egress
from evermatter.governance.principal import request_scope
from evermatter.vault_store import read


def source(title, body, front=""):
    return f"---\ntitle: {title}\ntype: source\n{front}---\n\n{body}\n"


def stored_pages(root):
    with read.snapshot(root) as view:
        return view.page_paths()


def test_a_filtering_callers_vector_readers_rank_as_if_better_matching_withheld_pages_were_absent(vault, encoder, monkeypatch):
    """Each withheld page matches the query better than any released page. Ranked before the cut, they took the chunk
    search's top-k slots, and a reader that dropped them after served fewer hits. The unit search decided each parent
    page in Python before it ranked; the cut decides a stored parent by a set lookup, with the same hits."""
    released = {
        f"Knowledge Base/Notes/Orchard/Quince {n}.md": note(
            f"Quince {n}", "Quince bramble" + " orchard" * n + f".\n\n- [constraint] Quince bramble{' ladder' * n}. ^q{n}"
        )
        for n in range(4)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Bramble {n:02d}.md": note(
            f"Bramble {n:02d}", f"Quince bramble quince bramble.\n\n- [constraint] Quince bramble. ^b{n}", SECRET_TAG
        )
        for n in range(12)
    }
    store_vault(vault, released, withheld)
    catch_up(vault)
    query = Encoder()(["quince bramble"], is_query=True)[0]
    asked = []
    release_filter = egress.page_release_filter

    def counted_release_filter(*arguments, **keywords):
        decide = release_filter(*arguments, **keywords)
        if decide is None:
            return None

        def deciding(path):
            asked.append(path)
            return decide(path)

        return deciding

    monkeypatch.setattr(egress, "page_release_filter", counted_release_filter)

    def ranked():
        with request_scope(EXTERNAL), read.request_snapshot(vault):
            index = index_of(vault)
            chunks = [path for path, *_rest in index.select_chunks(query, 4)]
            units = [hit.parent_path for hit in index.search_semantic_units(query, 4)]
        return chunks, units

    present_chunks, present_units = ranked()
    decided = set(asked) & stored_pages(vault)
    delete_pages(vault, withheld)
    catch_up(vault)
    absent_chunks, absent_units = ranked()

    assert len(present_chunks) == 4 and set(present_chunks) <= released.keys()
    assert present_chunks == absent_chunks
    assert present_units and set(present_units) <= released.keys()
    assert present_units == absent_units
    assert decided == set()


def anchor_decisions(monkeypatch):
    """The paths that activation's anchor filter asks the caller's view about, one by one."""
    asked, deciding = [], []
    anchor_visible, view_call = working_set_resolve.anchor_visible, egress.ReaderView.__call__

    def counted_anchor_visible(row, visible):
        deciding.append(row)
        try:
            return anchor_visible(row, visible)
        finally:
            deciding.pop()

    def counted_call(view, rel_path):
        if deciding:
            asked.append(rel_path)
        return view_call(view, rel_path)

    monkeypatch.setattr(working_set_resolve, "anchor_visible", counted_anchor_visible)
    monkeypatch.setattr(egress.ReaderView, "__call__", counted_call)
    return asked


def test_a_filtering_callers_activation_reads_anchors_as_if_the_withheld_pages_were_absent(vault, monkeypatch):
    """Two released entities share a name, so the turn is ambiguous between them, and a withheld namesake must take no
    place among the choices. Each entity also links withheld pages: counted in its neighbourhood, they told the caller
    how many pages it may not see. The cut decides each stored anchor by a set lookup, so the caller's view decides no
    page that the store holds."""
    people = "Knowledge Base/Entities/People/Harbour Pilot.md"
    guild = "Knowledge Base/Entities/Organizations/Harbour Pilot.md"
    released = {
        people: "---\ntitle: Harbour Pilot\ntype: entity\nentity_type: person\n---\n\n"
                "The pilot reads [[Tide 0]] and [[Ledger 0]] [[Ledger 1]] [[Ledger 2]].\n",
        guild: "---\ntitle: Harbour Pilot\ntype: entity\nentity_type: organization\n---\n\n"
               "The guild keeps [[Tide 1]] and [[Ledger 3]] [[Ledger 4]].\n",
        **{f"Knowledge Base/Notes/Harbour/Tide {n}.md": note(f"Tide {n}", f"Tide table {n}.") for n in range(2)},
    }
    withheld = {
        "Knowledge Base/Entities/Places/Harbour Pilot.md":
            f"---\ntitle: Harbour Pilot\ntype: entity\nentity_type: place\n{SECRET_TAG}---\n\nThe pilot station.\n",
        **{
            f"Knowledge Base/Notes/Shed/Ledger {n}.md": note(f"Ledger {n}", f"Ledger page {n}.", SECRET_TAG)
            for n in range(5)
        },
    }
    store_vault(vault, released, withheld)
    asked = anchor_decisions(monkeypatch)

    def activated():
        working_set_index.WorkingSetIndex(vault).rebuild()
        with request_scope(EXTERNAL), read.request_snapshot(vault):
            packet = working_set.compile_packet(
                vault, turn="What do we know about the harbour pilot?", max_chars=8000, freshness_key="k",
            )
        return packet["ambiguity"], [anchor["ref"] for anchor in packet["anchors"]]

    present = activated()
    decided = set(asked) & stored_pages(vault)
    delete_pages(vault, withheld)
    absent = activated()

    assert {choice["ref"] for choice in present[0]} == {people, guild}
    assert present == absent
    assert decided == set()


def test_a_filtering_writers_overlap_advisory_ranks_as_if_better_matching_withheld_pages_were_absent(vault, encoder):
    """Each withheld source repeats the draft word for word. Ranked before the cut, they took every chunk slot of the
    sweep and every near-duplicate slot of the advisory, so a write warned only about pages the writer may not see. The
    advisory that `add` runs names the released near-duplicates that a vault without the withheld ones names."""
    draft = "The quince hedge by the orchard gate needs pruning before the first frost of the year"
    released = {
        f"Knowledge Base/Sources/Hedge/Quince Hedge {n}.md": source("Quince Hedge", "Lantern " * n + draft + ".")
        for n in range(1, 3)
    }
    withheld = {
        f"Knowledge Base/Sources/Shed/Quince Hedge {n:02d}.md": source("Quince Hedge", draft + ".", SECRET_TAG)
        for n in range(16)
    }
    store_vault(vault, released, withheld)
    catch_up(vault)

    def advised():
        with request_scope(EXTERNAL):
            cosines = corpus_aware._best_cosine_per_file(vault, title="Quince Hedge", body=draft + ".")
            found = corpus_aware.detect_duplicates(
                vault, title="Quince Hedge", body=draft + ".", types_filter=["source"], precomputed=cosines,
            )
        return set(cosines), [candidate.path for candidate in found]

    present_scored, present = advised()
    delete_pages(vault, withheld)
    catch_up(vault)
    _absent_scored, absent = advised()

    assert not present_scored & withheld.keys()
    assert present == absent == sorted(released, key=lambda path: int(path[-4]))
