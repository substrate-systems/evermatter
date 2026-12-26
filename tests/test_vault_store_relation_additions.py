"""Registry saves must leave the same rows as a cold derivation, including old relation candidates."""

from __future__ import annotations

import json
import sqlite3

import pytest
from test_vault_store_rederive import (
    READ_ONLY_NOTES,
    assert_cold_derivation,
    commit_policy,
    project,
    settle_to_the_end,
)
from test_vault_store_save_warm import ALPHA, BETA
from test_vault_store_save_warm import store as store

from evermatter import markdown_relations, relation_registry, semantic_contract
from evermatter.vault_store import rederive, relation_additions, sensitivity_lineage, write

REGISTRY = "Knowledge Base/_Schema/relation-registry.yaml"
CITATION = {"parent": "cites", "description": "Quotes the log."}
SUPPORT = {"parent": "supports", "description": "Supports the log."}


def assert_rows(root, tmp_path):
    assert_cold_derivation(root, tmp_path)
    classes = sensitivity_lineage.compare_with_fresh(root)
    assert classes["missing"] == classes["extra"] == classes["unproven"] == [], classes


def overlay(entries):
    return {"schema_version": 1, "extensions": entries}


def save(bound, entries, *pages):
    put = write.PagePut(REGISTRY, json.dumps(overlay(entries)).encode())
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "relations", puts=(put, *pages)))


def test_an_unused_relation_keeps_the_corpus_and_the_claim_proof(
    store, tmp_path, monkeypatch,
):
    """Use the registry writer so the kept version and operation log travel with the overlay."""
    served, writer = store
    assert semantic_contract.publish_store_corpus(served)
    db = writer.connection
    before = rederive.recorded_revisions(db)
    relation_registry.save_registry(served, overlay({"journal.quotes": CITATION}))
    project(writer, served)

    assert rederive.recorded_revisions(db) == before
    assert rederive.settle(served, writer) == rederive.IDLE
    rules = sensitivity_lineage.claim_rules(served)
    assert rules.inherits("journal.quotes")
    assert sensitivity_lineage.unsettled(db, rules.digest()) is None
    assert semantic_contract.advance_corpus_to_audit_point(served)
    resident = semantic_contract.borrow_published_corpus(served)
    assert resident is not None
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    assert resident._corpus.as_dict() == semantic_contract.build_corpus_context(served).as_dict()
    assert_rows(served, tmp_path)


@pytest.mark.parametrize("case", [
    "bullet", "key", "alias", "shadow", "parent", "mixed", "access", "trash", "unit",
])
def test_a_possible_change_runs_the_pass(store, tmp_path, case):
    stored, writer = store
    db = writer.connection
    key = "journal.quotes"
    initial = {
        "alias": {key: CITATION},
        "shadow": {key: {**SUPPORT, "aliases": ["core.cites"]}},
        "parent": {key: SUPPORT},
    }.get(case, {})
    if initial:
        save(writer, initial)
        project(writer, stored)
        settle_to_the_end(stored, writer)
    bullet = {
        "shadow": "core.cites", "parent": key, "bullet": "New-Key", "key": "Journal.Quotes", "trash": "New-Key",
        "unit": "New-Key", "alias": "New-Key",
    }.get(case)
    if case == "key":
        assert semantic_contract.publish_store_corpus(stored)
    if bullet:
        path = "Knowledge Base/trash/Log.md" if case == "trash" else ALPHA
        body = f"# Log\n\n- {bullet} [[Beta]]\n"
        if case == "unit":
            body = "# Log\n\n## Claim\n- relations: New-Key: [[Beta]]\n\nA finding.\n"
        if case == "bullet":
            parse = markdown_relations.parse_markdown_relations
            assert not parse(body, include_legacy=True).relations
            assert parse(body, include_legacy=True, relation_types={"new_key"}).relations
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "log", puts=(write.PagePut(path, body.encode()),),
        ))
        project(writer, stored)
    if case == "key":
        assert semantic_contract.advance_corpus_to_audit_point(stored)
        uses = semantic_contract.resident_relation_uses(stored)
        assert uses and key in uses.names
    else:
        assert semantic_contract.publish_store_corpus(stored)
    before = sensitivity_lineage.claim_rules(stored)
    if case == "access":
        commit_policy(writer, stored, READ_ONLY_NOTES)
    elif case == "mixed":
        save(writer, {key: CITATION}, write.PagePut(BETA, b"# Edited\n"))
    elif case == "shadow":
        save(writer, {key: SUPPORT})
    elif case in ("parent", "key"):
        save(writer, {key: CITATION})
    else:
        save(writer, {key: {**CITATION, "aliases": ["new_key"]}})
    project(writer, stored)
    if case in ("key", "bullet"):
        assert not sensitivity_lineage.claim_rules(stored).registry.findings
    if case == "shadow":
        after = sensitivity_lineage.claim_rules(stored)
        assert before.digest() == after.digest()
        assert not before.inherits("core.cites") and after.inherits("core.cites")
    assert rederive.read(db).state == rederive.REBUILDING
    if case == "access":
        assert not semantic_contract.advance_corpus_to_audit_point(stored)
        assert semantic_contract.publish_store_corpus(stored)
    else:
        assert semantic_contract.advance_corpus_to_audit_point(stored)
    published = semantic_contract.borrow_published_corpus(stored)
    assert published is not None
    assert settle_to_the_end(stored, writer)[-1] == rederive.DONE
    current = semantic_contract.borrow_published_corpus(stored)
    assert current is not None and current._corpus is published._corpus
    if case == "access":
        # The access file itself is a binary. Its sensitivity proof has a separate tick.
        assert sensitivity_lineage.settle(stored, writer) == rederive.DONE
    assert_rows(stored, tmp_path)


def test_stored_unit_and_historical_collection_links_also_count(store):
    root, writer = store
    names = {"journal.quotes"}
    body = json.dumps(overlay({"journal.quotes": CITATION})).encode()
    proof = relation_additions.prepare(writer.connection, root, REGISTRY, body)
    assert proof is not None
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_unit_ids(id, parent_path, anchor) VALUES ('source', ?, 'claim')", (ALPHA,))
        tx.execute(
            "INSERT INTO store_relationships(id, source_unit_id, relation_type, target_page_path, created_revision) "
            "VALUES ('edge', 'source', 'Journal.Quotes', ?, 1)", (BETA,),
        )
        assert not proof.apply(tx, body)
        assert not relation_additions._unused_in_rows(tx, names)
        tx.execute("DELETE FROM store_relationships WHERE id = 'edge'")
        assert relation_additions._unused_in_rows(tx, names)
        schema = {
            "natural_key": ["name"],
            "fields": {"name": {"type": "string"}, "source": {"type": "link", "relation": "journal.quotes"}},
        }
        # A retained edition can bind a link even when no current row carries the spelling.
        tx.execute("SAVEPOINT edition")
        tx.execute(
            "INSERT INTO collection_manifests(collection_id, manifest_version, manifest_text, manifest_hash, "
            "schema_json, txn_id) VALUES ('archive', 1, ?, 'old', ?, 1)",
            ("---\nschema_version: 1\n---\n", json.dumps(schema)),
        )
        assert not relation_additions._unused_in_rows(tx, names)
        tx.execute("ROLLBACK TO edition")
        tx.execute("RELEASE edition")


def test_a_failed_usage_read_keeps_the_pass(store, monkeypatch):
    root, writer = store
    assert semantic_contract.publish_store_corpus(root)

    def failed(*args):
        raise sqlite3.OperationalError("usage index could not be read")

    monkeypatch.setattr(relation_additions, "_unused_in_rows", failed)
    save(writer, {"journal.quotes": CITATION})
    assert rederive.read(writer.connection).state == rederive.REBUILDING
