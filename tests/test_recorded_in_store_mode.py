"""`recorded_in` over a store-mode vault (`type-links-to-collections` task 1.3).

A manifest page reaches the store-mode corpus as the view file its collection publishes at the
manifest path, and a restricted writer sees only the pages its policy releases. These cases run the
real store corpus build for the migrated vault that holds a Records and a Planning collection.
"""

from __future__ import annotations

import pytest
from test_collection_store_migration import PLANNING, WORK
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_recorded_in_relation import _corpus
from test_semantic_connectivity_lane import _OBS, _source
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL

from evermatter import relation_barrier, relation_registry
from evermatter import semantic_contract as sc
from evermatter.governance import egress
from evermatter.governance.principal import request_scope
from evermatter.vault_store import write

NOTE = "Knowledge Base/Notes/Publishing log.md"
MANIFESTS = (WORK, PLANNING)


def _link(manifest: str) -> str:
    return manifest.removesuffix(".md")


def _commit_note(writer, *relations: tuple[str, str]) -> None:  # noqa: F811
    edges = "".join(f"- {relation} [[{_link(manifest)}]]\n" for relation, manifest in relations)
    text = _source(title="Publishing log", body=_OBS + "## Relations\n" + edges)
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "recorded_in store test",
            puts=(write.PagePut(NOTE, text.encode()),),
        ),
    )


def test_recorded_in_resolves_to_a_records_and_a_planning_manifest_and_qualifies(
    stored,  # noqa: F811
    writer,  # noqa: F811
) -> None:
    _commit_note(writer, *(("recorded_in", manifest) for manifest in MANIFESTS))

    corpus = sc.build_corpus_context(stored)

    facts = corpus.outbound[NOTE]
    assert {fact.resolved_target_path for fact in facts} == set(MANIFESTS)
    for fact in facts:
        assert fact.target_status == "resolved"
        assert fact.target_page_type == "collection"
        assert sc.qualify_relation(fact, registry=corpus.registry, corpus=corpus).qualifies


def _outcomes(note_corpus, registry, *, prior):
    [fact, *_] = sc.writer_authored_facts(note_corpus.pages[NOTE], note_corpus)
    refusal = relation_barrier.evaluate(
        note_corpus.pages[NOTE], note_corpus, prior=None, prior_corpus=prior, operation="create"
    ).refusal
    return (
        fact.target_status,
        sc.qualify_relation(fact, registry=registry, corpus=note_corpus).reasons,
        None if refusal is None else [option["key"] for option in refusal.options],
    )


@pytest.mark.parametrize("relation", ["recorded_in", "relates_to"])
def test_a_writer_without_access_to_a_view_gets_the_outcome_of_a_vault_without_the_collection(
    stored,  # noqa: F811
    writer,  # noqa: F811
    relation,
) -> None:
    registry = relation_registry.core_registry()
    with request_scope(EXTERNAL):
        prior = sc.build_corpus_context(stored)
    _commit_note(writer, (relation, WORK))
    with request_scope(EXTERNAL):
        # The store releases a collection's view to the external audience only by an explicit grant.
        assert not egress.visible_page_filter(stored)(WORK)
        restricted = sc.build_corpus_context(stored)
        withheld = _outcomes(restricted, registry, prior=prior)
    # The same corpus as the owner reads it, less the manifest page.
    owner = sc.build_corpus_context(stored)
    assert owner.outbound[NOTE][0].target_status == "resolved"
    kept = [state for path, state in owner.pages.items() if path != WORK]
    absent = _outcomes(
        _corpus(stored, registry, *kept),
        registry,
        prior=_corpus(stored, registry, *(state for state in kept if state.path != NOTE)),
    )

    assert withheld[0] == "unresolved"
    assert withheld == absent
