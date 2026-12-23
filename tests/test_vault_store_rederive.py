"""A store-mode commit that changes the schema overlay is settled by a background job.

OpenSpec make-vault-store-canonical D2 and task 2.4. The vault is the migration suite's generated
vault in store mode, with the store's writer bound as the store thread holds it. The projector has
its own suite, so ``project`` stands in for it: it puts each queued file on disk, which the job
waits for. The job is driven one batch at a time, as the store thread's tick drives it. Each case
compares the rows with what the owners derive from the files (``verify.derive_expected``), which is
how migration proves its own rows.
"""

from __future__ import annotations

import functools
import hashlib
import json
import multiprocessing
import os
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
from hard_kill import KILLED, kill_self
from test_collection_store_runtime import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    migrate_apply,
    rollback_apply,
    vault,
)
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import commits_since

from evermatter import (
    commands,
    epistemic_graph,
    foreground_priority,
    lexstore,
    note_types,
    semantic_index,
    sensitivity_classes,
    write_intake,
    writer_lease,
)
from evermatter import find as find_module
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import connector_boundary, page_admission
from evermatter.vault_store import (
    derivation,
    derive,
    migrate,
    mode,
    projection,
    read,
    rederive,
    resident_catalogue,
    sensitivity_lineage,
    verify,
    write,
)
from evermatter.vocabulary import instances

POLICY = "Knowledge Base/_access.yaml"
PROFILES = "Knowledge Base/_Schema/traversal-profiles.yaml"
READ_ONLY_NOTES = "readonly:\n  - Notes/\n"
GAMMA = "Knowledge Base/Notes/Gamma.md"
GAMMA_TEXT = (
    b"---\ntitle: Gamma\ntype: note\n---\n# Gamma\n\nThe harbour master keeps the tide ledger.\n"
)


def rows(root, sql, *arguments):
    """Rows of the store's tables, read whole: an unguarded reader, which the store guard would deny these tables."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def tier(root, rel):
    sql = "SELECT access_tier FROM graph_nodes WHERE path = ? AND kind = 'file'"
    return rows(root, sql, rel)[0][0]


def revision(root):
    return rows(root, "SELECT revision FROM store_mode")[0][0]


def test_unit_links_report_lag_until_the_older_store_finishes_backfill(
    stored, writer, monkeypatch,  # noqa: F811
):
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "relationship evidence", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\nRefer to [[Beta#^signal]].\n"),
            write.PagePut(BETA, b"# Beta\n\n- [rule] A signal. ^signal\n"),
        ),
    ))
    graph = epistemic_graph.EpistemicGraphIndex(stored)
    assert graph.unit_links(ALPHA).total == 1

    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = '5' WHERE key = ?", (rederive.OWNER_SCHEMA,))
        tx.execute("DROP TABLE graph_unit_links")
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    assert graph.unit_links(ALPHA).state == "lag"
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert graph.unit_links(ALPHA).total is None
    settle_to_the_end(stored, writer)
    assert graph.unit_links(ALPHA).total == 1

    # An older writer advances the ordinary graph generation without proving the new projection.
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE graph_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'generation'")
    assert graph.unit_links(ALPHA).state == "lag"
    assert mode.status(stored)["registry"] == mode.UNKNOWN
    settle_to_the_end(stored, writer)
    assert graph.unit_links(ALPHA).total == 1
    assert mode.status(stored)["registry"] == rederive.CURRENT


def test_the_owner_pass_creates_anchor_requests_aliases_and_names_on_a_stage_2_store(
    stored, writer, monkeypatch,  # noqa: F811
):
    from evermatter import audit

    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import the page and its existing block names.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\n[[Beta#^lamp]]\n"),
            write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n\n"
                          b"## Claim\n- id: carriage\n- category: rule\n\nClose the carriage. ^lamp\n"),
        ),
    ))
    anchor_objects = {
        "store_unit_anchor_requests": "table",
        "store_unit_anchor_requests_due": "index",
        "store_unit_aliases": "table",
        "store_unit_aliases_by_unit": "index",
        "store_unit_block_names": "table",
        "store_unit_referrer_reviews": "table",
        "store_unit_referrer_reviews_subject": "index",
    }
    collection_objects = (
        "SELECT name, type, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' "
        "AND name NOT IN (SELECT name FROM store_mode_objects) ORDER BY name"
    )
    with writer.handle.transaction() as tx:
        tx.execute("DROP TABLE store_unit_anchor_requests")
        tx.execute("DROP TABLE store_unit_aliases")
        tx.execute("DROP TABLE store_unit_block_names")
        tx.execute("DROP TABLE store_unit_referrer_reviews")
        tx.executemany("DELETE FROM store_mode_objects WHERE name = ?", [(name,) for name in anchor_objects])
        tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                   (str(rederive.UNIT_LINKS_OWNER_VERSION), rederive.OWNER_SCHEMA))
    before = rows(stored, collection_objects)
    collection_version = schema.schema_version(writer.connection)

    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    registered = dict(rows(stored, "SELECT name, type FROM store_mode_objects"))
    assert {name: registered.get(name) for name in anchor_objects} == anchor_objects

    settle_to_the_end(stored, writer)
    assert mode.status(stored)["owner_schema"] == "current"
    assert schema.schema_version(writer.connection) == collection_version
    assert rows(stored, collection_objects) == before
    [conflict] = [finding for finding in audit._check_relationship_orphans(stored) if finding.path == BETA]
    assert conflict.meta["block_name"] == "lamp" and conflict.meta["referring_links"]["total"] == 1


@contextmanager
def store_writer(root):
    """A second store writer, once a fixture's is closed, as a restarted service opens one."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        yield CollectionWriter(root, handle)


def commit_policy(bound, root, text):
    """The access policy changes as a governed binary does: the file is durable, then the store
    records it."""
    (root / POLICY).write_text(text)
    body = text.encode()
    write.commit(
        bound,
        write.StoreChange(
            write.Origin.GOVERNED,
            "policy",
            binaries=(write.BinaryRecord(POLICY, hashlib.sha256(body).hexdigest(), len(body)),),
        ),
    )


def project(bound, root):
    """What the projector does for each queued intent: make the file say what the store says, then
    clear it."""
    queued = bound.connection.execute(
        "SELECT path, operation FROM store_projection_queue"
    ).fetchall()
    for rel, operation in queued:
        if operation == "write":
            body, mtime_ns = bound.connection.execute(
                "SELECT body, mtime_ns FROM store_pages WHERE path = ?", (rel,)
            ).fetchone()
            target = projection.write_file(root, rel, body, durable=False)
            # The file carries the page's own mtime, so a cold derivation of the files can equal
            # the stored rows.
            os.utime(target, ns=(mtime_ns, mtime_ns))
        elif operation == "delete":
            (root / rel).unlink(missing_ok=True)
        else:
            raise AssertionError(f"this suite projects writes only, not {operation}")
    with bound.handle.transaction() as tx:
        tx.execute("DELETE FROM store_projection_queue")


def settle_to_the_end(root, bound, limit=50):
    """Run the job as the tick does, one batch per call, until it reports done; return each
    outcome."""
    outcomes = []
    for _ in range(limit):
        outcomes.append(rederive.settle(root, bound))
        if outcomes[-1] in (rederive.DONE, rederive.IDLE):
            return outcomes
    raise AssertionError(f"the job did not finish in {limit} batches: {outcomes}")


def assert_cold_derivation(root, tmp_path):
    """Every derived table equals what the owners derive from the files now, and the stamps
    agree."""
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(root, expected)
    # A whole-table comparison attaches the derivation, which the store guard refuses on a governed reader.
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        comparison = verify.compare_tables(reader, expected)
        assert [difference.describe() for difference in comparison.differences] == []
        live = dict(reader.execute("SELECT key, value FROM graph_meta"))
    with closing(sqlite3.connect(expected)) as cold:
        cold_stamps = dict(cold.execute("SELECT key, value FROM graph_meta"))
    stamps = ("core_registry_version", "extension_registry_hash", "traversal_profile_hash")
    assert {key: live.get(key) for key in stamps} == {key: cold_stamps.get(key) for key in stamps}


@pytest.mark.parametrize("interrupted", [False, True])
def test_legacy_evidence_hashes_refresh_after_a_store_upgrade(vault, monkeypatch, interrupted):  # noqa: F811
    """An old store must retire NULL hashes, report warming, then reuse unchanged originals."""
    from duplicate_fixtures import legacy_evidence_filing
    from test_vault_store_migration import build_indexes

    from evermatter import duplicates, freshness, lexstore

    original = b"original retained by an earlier store"
    rel = legacy_evidence_filing(vault, original)
    before = (vault / rel).read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    derive_payload = duplicates.derive_page_payload
    with monkeypatch.context() as earlier:
        earlier.setattr(rederive, "OWNER_SCHEMA_VERSION", 2)
        earlier.setattr(duplicates, "derive_page_payload", lambda path, raw: None if path == rel else derive_payload(path, raw))
        freshness.clear()
        lexstore.clear_stores()
        build_indexes(vault)
        assert migrate_apply(vault) == 0
        assert rows(vault, "SELECT payload_hash FROM pages WHERE path = ?", rel) == [(None,)]
        if interrupted:
            # An old pass already derived this page without a payload hash; its cursor has no version.
            with store_writer(vault) as bound, bound.handle.transaction() as tx:
                tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
                tx.execute(
                    "INSERT INTO store_meta(key, value) VALUES (?, ?)",
                    (rederive.PASS, json.dumps({"target": revision(vault), "after": rel})),
                )
    lexstore.clear_stores()

    assert mode.status(vault)["registry"] == mode.UNKNOWN
    assert lexstore.payload_candidates(vault, digest) is None
    with store_writer(vault) as bound:
        assert rederive.pending(bound.connection, vault) == rederive.READY
        settle_to_the_end(vault, bound)

    assert mode.status(vault)["registry"] == rederive.CURRENT
    hit = duplicates.find_duplicate(vault, sha256=digest, lane=duplicates.EVIDENCE, protected=False).hit
    assert hit is not None and hit.path == rel
    assert (vault / rel).read_bytes() == before
    assert (vault / hit.payload.artifact_path).read_bytes() == original
    assert not lexstore.full_rebuild_in_flight(vault)


def test_a_store_migrated_under_an_older_lexical_schema_answers_the_duplicate_index_once_the_pass_settles(
    vault, monkeypatch  # noqa: F811
):
    """After a lexical schema bump the owner pass must stamp the store, or its index answers None for good."""
    from duplicate_fixtures import legacy_evidence_filing
    from test_vault_store_migration import build_indexes

    from evermatter import duplicates, freshness, lexstore

    original = b"original kept by a store migrated before the schema bump"
    rel = legacy_evidence_filing(vault, original)
    digest = hashlib.sha256(original).hexdigest()
    with monkeypatch.context() as earlier:
        # The build that migrated the vault: one lexical schema and one owner generation older.
        earlier.setattr(lexstore, "SCHEMA_VERSION", lexstore.SCHEMA_VERSION - 1)
        earlier.setattr(rederive, "OWNER_SCHEMA_VERSION", rederive.OWNER_SCHEMA_VERSION - 1)
        freshness.clear()
        lexstore.clear_stores()
        build_indexes(vault)
        assert migrate_apply(vault) == 0
    lexstore.clear_stores()

    assert mode.status(vault)["owner_schema"] == "behind"
    assert lexstore.payload_candidates(vault, digest) is None
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    with store_writer(vault) as bound:
        assert rederive.settle(vault, bound) == rederive.ADVANCED
        with monkeypatch.context() as rollback:
            rollback.setattr(lexstore, "SCHEMA_VERSION", lexstore.SCHEMA_VERSION - 1)
            rollback.setattr(rederive, "OWNER_SCHEMA_VERSION", rederive.OWNER_SCHEMA_VERSION - 1)
            assert mode.status(vault)["owner_schema"] == "behind"
        settle_to_the_end(vault, bound)

    assert mode.status(vault)["owner_schema"] == "current"
    assert lexstore.payload_candidates(vault, digest) == (rel,)
    lookup = duplicates.find_duplicate(vault, sha256=digest, lane=duplicates.EVIDENCE, protected=False)
    assert lookup.available and lookup.hit is not None and lookup.hit.path == rel


def test_rollback_after_foreground_derivation_rebuilds_an_older_catalogue(stored, writer, monkeypatch):  # noqa: F811
    assert mode.status(stored)["owner_schema"] == "current"
    with monkeypatch.context() as upgrade:
        upgrade.setattr(lexstore, "SCHEMA_VERSION", lexstore.SCHEMA_VERSION + 1)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Create a note before the upgrade pass.",
            puts=(write.PagePut(GAMMA, GAMMA_TEXT),),
        ))
        assert rows(stored, "SELECT title FROM pages WHERE path = ?", GAMMA) == [("Gamma",)]

    assert mode.status(stored)["owner_schema"] == "behind"
    result = commands.op_find(
        stored, mode="keyword", graph=False, filters={"page.capture_date": {"$eq": "2020-03-14"}},
    )
    assert result["notice"] and result["lag"]["registry"] == mode.UNKNOWN
    settle_to_the_end(stored, writer)
    assert mode.status(stored)["owner_schema"] == "current"


@pytest.mark.parametrize(
    ("old_stamp", "schema_16_shape"),
    [(True, False), (True, True), (False, True)],
    ids=["stamp-only", "without-schema-17-columns", "current-stamp-over-schema-16-shape"],
)
def test_a_store_with_a_current_owner_version_and_an_old_lexical_catalogue_answers_once_the_pass_settles(
    vault, old_stamp, schema_16_shape  # noqa: F811
):
    """A store that a lexical-16 build migrated and a later build only settled keeps its stamp or its page
    shape, so its lexical readers answer None for good unless either one makes the owner state behind."""
    from duplicate_fixtures import legacy_evidence_filing
    from test_vault_store_migration import build_indexes

    from evermatter import duplicates, freshness, lexstore

    original = b"original kept by a store that a lexical-16 build migrated"
    rel = legacy_evidence_filing(vault, original)
    digest = hashlib.sha256(original).hexdigest()
    freshness.clear()
    lexstore.clear_stores()
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with store_writer(vault) as bound, bound.handle.transaction() as tx:
        if old_stamp:
            tx.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(lexstore.SCHEMA_VERSION - 1),)
            )
        if schema_16_shape:
            # Schema 17 added these two columns; their indexes go first, as SQLite refuses to drop an indexed column.
            for index in ("pages_payload_hash", "pages_source_url"):
                tx.execute(f"DROP INDEX {index}")
            for column in ("payload_hash", "source_url"):
                tx.execute(f"ALTER TABLE pages DROP COLUMN {column}")
    lexstore.clear_stores()

    assert mode.status(vault)["owner_schema"] == "behind"
    assert lexstore.payload_candidates(vault, digest) is None
    with store_writer(vault) as bound:
        settle_to_the_end(vault, bound)

    assert mode.status(vault)["owner_schema"] == "current"
    assert lexstore.payload_candidates(vault, digest) == (rel,)
    lookup = duplicates.find_duplicate(vault, sha256=digest, lane=duplicates.EVIDENCE, protected=False)
    assert lookup.available and lookup.hit is not None and lookup.hit.path == rel


def test_a_policy_commit_returns_before_its_rows_and_the_job_then_matches_a_cold_derivation(
    stored, writer, tmp_path  # noqa: F811
):
    """A write that waits for the whole vault's rows, or a job that leaves the tiers it should
    settle."""
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert tier(stored, ALPHA) == "read-write"
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)

    behind = mode.status(stored)
    assert behind["registry"] == rederive.REBUILDING
    assert behind["registry_target_revision"] == revision(stored)
    assert behind["registry_revision"] < behind["registry_target_revision"]
    assert tier(stored, ALPHA) == "read-write", "the commit derived with the policy on the disk"

    settle_to_the_end(stored, writer)

    settled = mode.status(stored)
    assert settled["registry"] == rederive.CURRENT
    assert settled["registry_revision"] == behind["registry_target_revision"]
    assert tier(stored, ALPHA) == tier(stored, BETA) == "readonly"
    assert_cold_derivation(stored, tmp_path)


def test_a_registry_page_commit_settles_the_graph_stamps_that_a_cold_derivation_gives(
    stored, writer, tmp_path  # noqa: F811
):
    """A traversal profile that the commit stored and rows that still carry the old profile's
    hash."""
    old = rows(stored, "SELECT value FROM graph_meta WHERE key = 'traversal_profile_hash'")[0][0]
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "profiles", puts=(write.PagePut(PROFILES, b"profiles: {}\n"),)
        ),
    )
    project(writer, stored)
    assert mode.status(stored)["registry"] == rederive.REBUILDING

    settle_to_the_end(stored, writer)

    new = rows(stored, "SELECT value FROM graph_meta WHERE key = 'traversal_profile_hash'")[0][0]
    assert new != old
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert_cold_derivation(stored, tmp_path)


def test_a_page_outside_the_overlay_leaves_the_registry_state_current(stored, writer):  # noqa: F811
    """A job that runs a whole-vault pass for every commit, as it cannot tell an overlay page from
    a note."""
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "note", puts=(write.PagePut(GAMMA, GAMMA_TEXT),)),
    )
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE


def test_a_kept_registry_version_is_no_overlay_change(stored, writer):  # noqa: F811
    """A whole-vault pass for each registry save, which keeps the prior version in the history
    folder that no loader reads."""
    kept = "Knowledge Base/_Schema/history/traversal-profiles/20261110T120000Z-0a1b2c3d.yaml"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "kept", puts=(write.PagePut(kept, b"profiles: {}\n"),)
        ),
    )
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE


LANGUAGE = "Knowledge Base/_Schema/semantic-language-registry.yaml"
SIGHTING = {"lantern_sighting": {"description": "A lantern seen from the pier"}}
PROTOCOL_PAGE = "Knowledge Base/Notes/Drill.md"
PROTOCOL_TEXT = b"---\ntitle: Drill\ntype: note\n---\n# Drill\n\n## Protocol\n\nRing the bell twice.\n"


def commit_language(bound, categories, kinds):
    """A save of the semantic-language overlay (JSON is YAML, so the loader reads it as written)."""
    body = json.dumps({"schema_version": 1, "categories": categories, "kinds": kinds}).encode()
    write.commit(
        bound,
        write.StoreChange(write.Origin.GOVERNED, "language", puts=(write.PagePut(LANGUAGE, body),)),
    )


def test_a_semantic_language_category_save_runs_the_pass(stored, writer, tmp_path):  # noqa: F811
    """A store that treats every semantic-language save as heading data and skips the pass that a
    category change needs."""
    commit_language(writer, SIGHTING, {})
    project(writer, stored)

    assert mode.status(stored)["registry"] == rederive.REBUILDING
    settle_to_the_end(stored, writer)
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert_cold_derivation(stored, tmp_path)


def test_a_kind_save_starts_no_pass_and_keeps_the_rows_a_cold_derivation_gives(
    stored, writer, tmp_path  # noqa: F811
):
    """A whole-vault pass for a save that changes no stored row, or rows that come to depend on
    the vault's kinds while the save that changes them skips the pass."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "note", puts=(write.PagePut(PROTOCOL_PAGE, PROTOCOL_TEXT),)
        ),
    )
    commit_language(writer, SIGHTING, {})
    project(writer, stored)
    settle_to_the_end(stored, writer)

    commit_language(writer, SIGHTING, {"protocol": {"description": "A fixed procedure"}})
    project(writer, stored)

    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE
    assert_cold_derivation(stored, tmp_path)


TAXONOMY = "Knowledge Base/_Schema/source-taxonomy.yaml"


def commit_source_kinds(bound, kinds):
    """A save of the source taxonomy overlay, as a capture of a new kind writes it: ``kinds`` maps
    each key to its label."""
    body = "schema_version: 1\nsource_kinds:\n" + "".join(
        f"  {key}:\n    label: {label}\n    path_label: {label}\n" for key, label in kinds.items()
    )
    write.commit(
        bound,
        write.StoreChange(write.Origin.GOVERNED, "kinds", puts=(write.PagePut(TAXONOMY, body.encode()),)),
    )


def test_a_save_that_only_adds_a_source_kind_starts_no_pass_and_keeps_the_rows_a_cold_derivation_gives(
    stored, writer, tmp_path  # noqa: F811
):
    """Defect that this guards: a pass over every page of the vault, in batches on the one store thread,
    for each capture that registers a new kind, though a kind is a label that no derived row reads."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "note", puts=(write.PagePut(PROTOCOL_PAGE, PROTOCOL_TEXT),)
        ),
    )
    commit_source_kinds(writer, {"field-notebook": "Field notebook"})
    project(writer, stored)
    commit_source_kinds(writer, {"field-notebook": "Field notebook", "ship-log": "Ship log"})
    project(writer, stored)

    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE
    assert_cold_derivation(stored, tmp_path)


@pytest.mark.parametrize("second", [
    pytest.param({"journal": "Field notebook"}, id="a-kind-is-renamed"),
    pytest.param({"journal": "Field notebook", "ship-log": "Ship log"}, id="a-kind-is-renamed-beside-an-added-one"),
    pytest.param({"field-notebook": "Field journal", "ship-log": "Ship log"}, id="a-kind-is-edited-beside-an-added-one"),
])
def test_a_source_kind_save_that_renames_or_edits_a_kind_still_runs_the_pass(
    stored, writer, tmp_path, second  # noqa: F811
):
    """Defect that this guards: a save that skips the pass for every change of a label registry, so that a kind
    that pages already use changes under them and the rows keep the old one."""
    commit_source_kinds(writer, {"field-notebook": "Field notebook"})
    project(writer, stored)
    settle_to_the_end(stored, writer)

    commit_source_kinds(writer, second)
    project(writer, stored)

    assert mode.status(stored)["registry"] == rederive.REBUILDING
    settle_to_the_end(stored, writer)
    assert_cold_derivation(stored, tmp_path)


def test_a_domain_tie_commit_derives_no_page_again_and_reads_at_once(stored, writer):  # noqa: F811
    """A whole-vault pass for each tie save, though a tie only ranks its entry at request time."""
    from evermatter import vocabulary_topics
    from evermatter.governance.principal import library_scope

    tie = vocabulary_topics.registry_path(stored).relative_to(stored).as_posix()
    body = (
        b"schema_version: 1\nentries:\n  supports-health:\n    description: Support claims come from care\n"
        b"    attributes: {registry: relations, key: supports, topics: [health]}\n"
    )
    write.commit(
        writer, write.StoreChange(write.Origin.GOVERNED, "tie", puts=(write.PagePut(tie, body),))
    )

    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE
    with library_scope():
        ties = vocabulary_topics.registers(stored, ["health"])["health"].ties
    assert [(t.registry, t.key) for t in ties] == [("relations", "supports")]


def test_a_registry_overlay_that_a_binding_puts_in_the_review_folder_is_an_overlay_change(
    stored, writer  # noqa: F811
):
    """A note-type overlay that the vault's binding places among the relation review records: its
    loader reads it, but its save left the rows of the old registry current, like a review."""
    reviews = "Knowledge Base/_Schema/relation-reviews"
    overlay = f"{reviews}/active-note-types.yaml"
    public = {
        "namespace": "Knowledge Base/_Schema/public",
        "history": "public",
        "overrides": {note_types.SPEC.stem: {"overlay": overlay}},
    }
    vocabulary = {"public": public, "private": {}, "destinations": {}, "selections": {}}
    # An armed boundary protects at least one scope, so the vault gets one before the binding.
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    scopes = stored / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "capture.yaml").write_text(
        f'governance_version: 1\nid: {scope}\npaths: ["Capture/**"]\n', encoding="utf-8"
    )
    connector_boundary.publish_requirement(
        stored,
        connector_boundary.Snapshot(
            revision="",
            default_denied_scope_ids=frozenset({scope}),
            clients=(),
            capture_paths=("Knowledge Base/Capture",),
            vocabulary=vocabulary,
        ),
    )
    assert instances.match_overlay(stored, note_types.SPEC, overlay) is not None
    review = write.PagePut(f"{reviews}/0a1b2c3d.json", b'{"decision": "reviewed_none"}\n')
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "review", puts=(review,)))
    assert mode.status(stored)["registry"] == rederive.CURRENT, "a review record is no input"

    note_type = b"types:\n  meeting-note:\n    role: compiled\n    folder: Notes/Meetings\n"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "note types", puts=(write.PagePut(overlay, note_type),)
        ),
    )
    assert mode.status(stored)["registry"] == rederive.REBUILDING
    assert rederive.settle(stored, writer) == rederive.WAITING


def test_each_batch_of_a_pass_moves_the_store_revision(stored, writer):  # noqa: F811
    """A reader cache keyed on the store revision that keeps serving the rows a pass has since
    changed."""
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    before = revision(stored)

    outcomes = settle_to_the_end(stored, writer)

    assert outcomes[-1] == rederive.DONE
    assert revision(stored) == before + len(outcomes)
    assert mode.status(stored)["registry"] == rederive.CURRENT


def test_the_job_waits_until_the_projector_has_put_the_overlay_file_on_disk(
    stored, writer  # noqa: F811
):
    """Rows derived from the old policy file on disk and recorded as current, while the new one is
    still queued."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "profiles", puts=(write.PagePut(PROFILES, b"profiles: {}\n"),)
        ),
    )
    assert rederive.settle(stored, writer) == rederive.WAITING
    waiting = mode.status(stored)
    assert (waiting["registry"], waiting["registry_waiting_on_paths"]) == (rederive.REBUILDING, 1)
    project(writer, stored)
    assert rederive.settle(stored, writer) != rederive.WAITING
    assert mode.status(stored)["registry_waiting_on_paths"] == 0


def test_a_held_overlay_file_keeps_the_job_waiting_and_status_counts_it(
    stored, writer  # noqa: F811
):
    """A held edit of a registry file that keeps the vault rebuilding with nothing in status that
    says what it waits for."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "profiles", puts=(write.PagePut(PROFILES, b"profiles: {}\n"),)
        ),
    )
    project(writer, stored)
    with writer.handle.transaction() as tx:
        tx.execute(
            "INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', 'now')", (PROFILES,)
        )

    assert rederive.settle(stored, writer) == rederive.WAITING
    waiting = mode.status(stored)
    assert (waiting["registry"], waiting["registry_waiting_on_paths"]) == (rederive.REBUILDING, 1)


def test_a_commit_between_two_batches_is_not_blocked_and_its_page_is_derived_by_the_new_policy(
    stored, writer, tmp_path, monkeypatch  # noqa: F811
):
    """A write that waits for the job to finish, or a page written mid-pass that the pass then
    misses."""
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    during = revision(stored)

    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "note", puts=(write.PagePut(GAMMA, GAMMA_TEXT),)),
    )
    project(writer, stored)
    assert commits_since(stored, during) == 1, "the write committed while the pass was part way"
    assert mode.status(stored)["registry"] == rederive.REBUILDING

    settle_to_the_end(stored, writer, limit=200)

    assert tier(stored, GAMMA) == "readonly"
    assert_cold_derivation(stored, tmp_path)


def test_a_second_overlay_commit_during_a_pass_restarts_it_at_the_new_target(
    stored, writer, tmp_path, monkeypatch  # noqa: F811
):
    """A pass that finishes for the old overlay and records the new revision as reflected."""
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    commit_policy(writer, stored, "readonly:\n  - Notes/\n  - Sources/\n")
    second_overlay = revision(stored)
    project(writer, stored)

    settle_to_the_end(stored, writer, limit=200)

    assert mode.status(stored)["registry_revision"] == second_overlay
    assert_cold_derivation(stored, tmp_path)


BULK = "Knowledge Base/Notes/Bulk"


def commit_bulk_pages(bound, root, count):
    """``count`` linked notes in one commit, written to disk and derived, so a pass has several batches."""
    puts = tuple(
        write.PagePut(
            f"{BULK}/Page {number:03d}.md",
            f"---\ntitle: Bulk {number:03d}\ntype: note\n---\n# Bulk {number:03d}\n\nSee [[Bulk {number + 1:03d}]].\n".encode(),
        )
        for number in range(count)
    )
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "bulk notes", puts=puts))
    project(bound, root)
    derivation.drain(root, bound)


def resident_rows(root):
    """The catalogue rows that the resident resolver stands over now, or None when none stands at the store's triple."""
    with read.snapshot(root) as view:
        held = resident_catalogue.held(root, read.vault_triple(view.connection, view.revision))
    return None if held is None else held[0]


@pytest.mark.parametrize(
    ("resident", "builds"), [("warm", 0), ("cold", 1)], ids=["current-resolver-reused", "built-once"],
)
def test_a_pass_builds_the_graph_resolver_once_not_once_per_batch(
    stored, writer, monkeypatch, resident, builds  # noqa: F811
):
    """Defect that this guards: every batch read every page's path and title and built the resolver
    over them, so a pass over a big vault did one full build per batch. A pass builds at most one: none
    when the catalogue resolver that the last commit left still stands at the store's triple."""
    commit_bulk_pages(writer, stored, 200)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    if resident == "cold":
        resident_catalogue.forget(stored)
    else:
        assert resident_rows(stored) is not None, "the commits left no resolver, so this proved nothing"
    from_entries = vault_module.WikilinkResolver.from_entries
    built = []

    def counted(vault_root, entries):
        built.append(vault_root)
        return from_entries(vault_root, entries)

    monkeypatch.setattr(vault_module.WikilinkResolver, "from_entries", staticmethod(counted))

    # Sample the vault count on this connection so the check follows its actual SQL.
    sample = []
    writer.connection.set_trace_callback(sample.append)
    try:
        read.vault_triple(writer.connection, 0)
    finally:
        writer.connection.set_trace_callback(None)
    assert sample, "the baseline count must be visible to the trace"
    recounts = []
    writer.connection.set_trace_callback(lambda sql: recounts.append(sql) if sql in sample else None)
    try:
        outcomes = settle_to_the_end(stored, writer)
    finally:
        writer.connection.set_trace_callback(None)

    assert outcomes[-1] == rederive.DONE and len(outcomes) > 3, "the pass must span several batches"
    assert len(built) == builds
    assert len(recounts) <= builds, "a matching resolver already has the vault page count"


def test_a_page_committed_between_two_batches_resolves_for_the_batches_that_follow(
    stored, writer, tmp_path, monkeypatch  # noqa: F811
):
    """Defect that this guards: a resolver carried from one batch to the next that misses a commit
    between them, so a later batch derives a link to the new page as unresolved. The new page sorts
    inside the first batch's range, so no later batch derives it and only the commit's own delta
    can tell the carried resolver about it."""
    linker = "Knowledge Base/Notes/zz-linker.md"
    arrival = "Knowledge Base/Notes/Late Arrival.md"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "linker",
            puts=(write.PagePut(linker, b"---\ntitle: Linker\ntype: note\n---\n# Linker\n\nSee [[Late Arrival]].\n"),),
        ),
    )
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    first_batch = [path for (path,) in rows(stored, "SELECT path FROM store_pages WHERE path < ? ORDER BY path", linker)]
    assert arrival < first_batch[-1]
    monkeypatch.setattr(rederive, "BATCH_PAGES", len(first_batch))
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert resident_rows(stored) is not None, "the first batch left no resolver, so this proved nothing"

    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "arrival",
            puts=(write.PagePut(arrival, b"---\ntitle: Late Arrival\ntype: note\n---\n# Late Arrival\n"),),
        ),
    )
    project(writer, stored)
    settle_to_the_end(stored, writer)

    resolved = rows(stored, "SELECT dst_key FROM graph_edges WHERE source_path = ? AND raw_target = ?", linker, "Late Arrival")
    assert resolved == [(f"file:{arrival}",)]
    assert_cold_derivation(stored, tmp_path)
    assert resident_rows(stored) == {
        path: title for path, title in rows(stored, "SELECT path, title FROM pages WHERE in_vault = 1")
    }


@pytest.mark.parametrize("change", ["commit", "unowned removal"])
def test_parser_progress_becomes_unknown_when_the_page_set_may_change(stored, monkeypatch, change):  # noqa: F811
    """A parser batch must neither publish the old total nor recount the vault for progress."""
    paths = [f"Aa External/{number}.md" for number in range(3)]
    for path in paths:
        (stored / path).parent.mkdir(exist_ok=True)
        (stored / path).write_text("# A published page\n", encoding="utf-8")
    with store_writer(stored) as bound:
        write.commit(bound, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "publish", refresh=tuple(paths)))
        monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)
        monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
        assert rederive.settle(stored, bound) == rederive.ADVANCED
        initial = read.parser_pass_now(stored)
        assert initial.pages_done == 1 and initial.pages_total >= len(paths)
        if change == "commit":
            write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "add a page", puts=(
                write.PagePut(GAMMA, GAMMA_TEXT),
            )))
        else:
            (stored / paths[1]).unlink()
        assert rederive.settle(stored, bound) == rederive.ADVANCED
        progress = read.parser_pass_now(stored)
        assert progress.state == read.PASS_RUNNING
        assert progress.pages_done is None and progress.pages_total is None


def test_the_store_threads_tick_derives_one_batch_per_call_and_asks_to_come_back_at_once_until_done(
    stored, writer, monkeypatch  # noqa: F811
):
    """A tick that never reaches the job, or one that asks to wait a second between every batch of
    a big vault."""
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)

    @contextmanager
    def checkout(root, handle):
        yield writer

    # The store thread's checkout needs a lease manager; this suite holds the writer itself, as
    # the thread does.
    monkeypatch.setattr(preview, "preview_store", checkout)
    thread = SimpleNamespace(
        root=stored,
        runtime=SimpleNamespace(path=connection.store_path(stored), reader_pool=lambda: None),
        _idle_released=lambda: False,
        _write=lambda method, *arguments: method(*arguments),
        _registry_yield_since=None,
        _aside=lambda: False,
    )
    thread._registry_batch_yields = functools.partial(runtime.StoreServer._registry_batch_yields, thread)

    waits = [runtime.StoreServer._registry_tick(thread) for _ in range(200)]
    first_idle = waits.index(runtime.IMPORT_IDLE_SECONDS)

    assert set(waits[:first_idle]) == {0.0}, "each batch but the last asks to run again at once"
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert tier(stored, ALPHA) == "readonly"


#: What one page of a batch costs in the cases below, as a large page does, so a whole batch outlasts a slice.
SLOW_PAGE_SECONDS = 0.15


def filler_pages(bound, root, count):
    """``count`` more stored pages, derived and on disk, so a pass over the vault fills more than one batch."""
    from evermatter.vault_store import derivation

    puts = tuple(
        write.PagePut(f"Knowledge Base/Notes/Filler {number:03d}.md",
                      f"---\ntitle: Filler {number}\ntype: note\n---\n# Filler {number}\n\nA page.\n".encode())
        for number in range(count)
    )
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "filler", puts=puts))
    project(bound, root)
    derivation.drain(root, bound)


def test_a_request_sent_during_a_registry_batch_is_taken_within_the_slice_not_after_the_whole_batch(
    stored, writer, monkeypatch  # noqa: F811
):
    """Defect: a registry batch derived all its pages in one go however long each took, so a save sent during it
    waited for the whole batch, long enough to be queued or answered busy. A batch now ends between its pieces once
    a request waits, and after one derivation slice when none does."""
    from evermatter.vault_store import derivation

    filler_pages(writer, stored, rederive.BATCH_PAGES + 8)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    started, derived = threading.Event(), []
    rederive_pages = derive.rederive_pages

    def slow_pages(tx, root, rels, **options):
        started.set()
        time.sleep(SLOW_PAGE_SECONDS * len(rels))
        derived.extend(rels)
        return rederive_pages(tx, root, rels, **options)

    @contextmanager
    def checkout(root, handle):
        yield writer

    monkeypatch.setattr(derive, "rederive_pages", slow_pages)
    monkeypatch.setattr(preview, "preview_store", checkout)
    thread = SimpleNamespace(
        root=stored,
        runtime=SimpleNamespace(path=connection.store_path(stored), reader_pool=lambda: None),
        _idle_released=lambda: False,
        _registry_yield_since=None,
        _owner=foreground_priority.store_thread_owner(stored),
        _requests=deque(),
        # No lease handoff and no writer at the vault boundary: only the store thread's queue wants it.
        manager=SimpleNamespace(_store_handoff=False,
                                _mutation_coordinator_for=lambda root: SimpleNamespace(waiter_count=lambda: 0)),
    )
    thread._registry_batch_yields = functools.partial(runtime.StoreServer._registry_batch_yields, thread)
    thread._aside = functools.partial(runtime.StoreServer._aside, thread)
    sent = []

    def send_a_save():
        if started.wait(10):
            sent.append(time.monotonic())
            thread._requests.append("a save")

    # The writer belongs to the thread that opened it, so the tick runs here, as on the store thread.
    sender = threading.Thread(target=send_a_save)
    sender.start()
    wait = runtime.StoreServer._registry_tick(thread)
    returned = time.monotonic()
    sender.join(10)

    assert sent, "the tick never started its batch"
    assert wait == 0.0, "the stopped batch asks to run again at once"
    assert returned - sent[0] < derivation.SLICE_SECONDS, f"the save waited {returned - sent[0]:.2f} s for the batch"
    assert 0 < len(derived) < rederive.BATCH_PAGES

    thread._requests.clear()
    derived.clear()
    began = time.monotonic()
    assert runtime.StoreServer._registry_tick(thread) == 0.0
    took = time.monotonic() - began

    # With no request waiting, a batch still ends near its slice, at the page cost its writer measured.
    assert 0 < len(derived) < rederive.BATCH_PAGES
    assert took < 2 * derivation.SLICE_SECONDS, f"a batch held the thread {took:.2f} s"


def test_a_batch_that_stops_for_a_request_resumes_after_its_last_page_and_derives_each_page_once(
    stored, writer, tmp_path, monkeypatch  # noqa: F811
):
    """Defect that this guards: a batch stopped part way that records its whole selection as derived, so the pass
    skips the pages after its last piece or reports itself done, or one that derives a page again."""
    # A ceiling above the vault's page count: the first batch selects every page, fewer than its ceiling.
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1000)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
        pages = [row[0] for row in reader.execute(
            "SELECT path FROM store_pages "
            f"UNION SELECT path FROM {lexstore.lexical_source(reader, 'pages')} "
            "UNION SELECT path FROM identities ORDER BY path"
        )]
    assert len(pages) > 1
    derived = []
    rederive_pages = derive.rederive_pages

    def recording(tx, root, rels, **options):
        derived.append(list(rels))
        return rederive_pages(tx, root, rels, **options)

    monkeypatch.setattr(derive, "rederive_pages", recording)
    outcomes = []
    for _ in range(len(pages) + 1):
        # Every batch meets a waiting request: each ends after its first piece.
        outcomes.append(rederive.settle(stored, writer, deadline=time.monotonic() + 60, stop=lambda: True))
        if outcomes[-1] != rederive.ADVANCED:
            break

    assert len(derived[0]) == rederive.PIECE_PAGES and outcomes[0] == rederive.ADVANCED, "it stopped after one piece"
    assert outcomes[-1] == rederive.DONE
    assert [rel for piece in derived for rel in piece] == pages
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert_cold_derivation(stored, tmp_path)


def test_each_piece_of_a_batch_derives_from_the_catalogue_that_the_pieces_before_it_left(
    stored, writer, tmp_path, monkeypatch  # noqa: F811
):
    """Defect that this guards: a later piece of a batch that derives from the catalogue resolver that the batch
    started at. A link to a page that an earlier piece dropped then still resolves, and the catalogue kept after
    the batch still holds that page."""
    gone, linker = "Aa External/Gone.md", "Knowledge Base/Notes/zz-linker.md"
    (stored / gone).parent.mkdir()
    (stored / gone).write_text("# Gone\n", encoding="utf-8")
    write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "publish", refresh=(gone,)))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "linker", puts=(
        write.PagePut(linker, b"---\ntitle: Linker\ntype: note\n---\n# Linker\n\nSee [[Gone]].\n"),
    )))
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    edge = "SELECT dst_key FROM graph_edges WHERE source_path = ? AND raw_target = ?"
    resolved = rows(stored, edge, linker, "Gone")
    assert len(resolved) == 1 and resolved[0][0].endswith(gone), "the link never resolved, so this proved nothing"
    assert resident_rows(stored) is not None, "the batch starts from no kept catalogue, so this proved nothing"
    # The pass derives the unowned page from its file, which is gone. One batch selects every page.
    (stored / gone).unlink()
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1000)
    monkeypatch.setattr(rederive, "PIECE_PAGES", 1)
    monkeypatch.setattr(rederive, "_pages_that_fit", lambda writer, seconds: 1)
    derived = []
    rederive_pages = derive.rederive_pages

    def recording(tx, root, rels, **options):
        derived.extend(rels)
        return rederive_pages(tx, root, rels, **options)

    monkeypatch.setattr(derive, "rederive_pages", recording)

    # One page per piece, and the batch stops once the linker has derived.
    outcome = rederive.settle(stored, writer, deadline=time.monotonic() + 60, stop=lambda: linker in derived)

    assert outcome == rederive.ADVANCED and gone in derived[:-1] and derived[-1] == linker
    assert resolved[0] not in rows(stored, edge, linker, "Gone")
    assert settle_to_the_end(stored, writer)[-1] == rederive.DONE
    assert_cold_derivation(stored, tmp_path)
    assert resident_rows(stored) == {
        path: title for path, title in rows(stored, "SELECT path, title FROM pages WHERE in_vault = 1")
    }


def test_a_parser_batch_that_stops_early_counts_only_the_pages_it_derived(stored, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a batch that stopped after its first piece reported every page it had selected,
    not the pages it derived, as the parser pass's progress."""
    monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)

    assert rederive.settle(stored, writer, deadline=time.monotonic() + 60, stop=lambda: True) == rederive.ADVANCED

    progress = read.parser_pass_now(stored)
    assert progress.pages_done == rederive.PIECE_PAGES < progress.pages_total


class Clock:
    """A clock that only the work moves: each derivation costs ``fixed`` once and ``page`` for each page."""

    def __init__(self, monkeypatch, fixed: float, page: float) -> None:
        self.now, self.pieces = 1000.0, []

        def cost(tx, root, rels, **options):
            self.now += fixed + page * len(rels)
            self.pieces.append(len(rels))
            return derive.ResolverDelta((), (), catalogue=({}, None), fixed_seconds=fixed)

        monkeypatch.setattr(rederive, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(derive, "rederive_pages", cost)


def test_a_piece_has_four_pages_or_more_and_leaves_the_fixed_cost_out_of_a_pages_cost(
    stored, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a pace that divides the whole derivation by its pages. After a piece of one page it
    finds that not one more page fits, so the pass goes on one page per batch."""
    clock = Clock(monkeypatch, fixed=0.25, page=0.0625)
    paths = [f"page {number:02d}" for number in range(rederive.BATCH_PAGES)]

    def batch(slice_seconds, stop=None) -> list[int]:
        clock.pieces.clear()
        with writer.handle.transaction() as tx:
            derived, _ = rederive._derive_pieces(
                tx, stored, writer, paths, (0, 0, ""), deadline=clock.now + slice_seconds, stop=stop,
            )
        assert derived == sum(clock.pieces)
        return list(clock.pieces)

    # Nothing is measured yet: four pages, then the four that fit beside the fixed cost in the half second left.
    writer.handle.registry_pace = None
    assert batch(1.0) == [4, 4]
    assert batch(1.0) == [12]
    assert batch(0.0625) == [4], "a busy store still moves the pass"
    assert batch(1.0, stop=lambda: True) == [12], "a waiting request ends the batch after its piece"
    # Three more pages would fit, but a piece of fewer than four does not pay for the fixed cost.
    writer.handle.registry_pace = None
    assert batch(0.9375) == [4]


def test_a_derivation_reports_the_cost_of_the_registries_and_the_resolver_as_fixed(stored, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a cost that no page adds to and that the derivation leaves in its pages' cost."""
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(derive, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def costs(owner, name, seconds):
        real = getattr(owner, name)

        def slow(*arguments, **options):
            clock.now += seconds
            return real(*arguments, **options)

        monkeypatch.setattr(owner, name, slow)

    costs(epistemic_graph, "producer_type_basis", 1.0)
    costs(epistemic_graph, "graph_registry_stamps", 2.0)
    costs(sensitivity_lineage, "claim_rules", 4.0)
    costs(sensitivity_classes, "held_keys", 8.0)
    costs(derive._Derivation, "_resolver_entries", 16.0)
    costs(derive, "prepare_lexical_page", 100.0)

    with writer.handle.transaction() as tx:
        delta = derive.rederive_pages(tx, stored, [ALPHA, BETA])

    assert delta.fixed_seconds == 31.0 and clock.now >= 1200.0


def test_the_owner_objects_are_compared_once_per_writer_and_again_when_one_is_missing(
    stored, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a comparison in every batch, or one that a writer never makes again, which leaves a
    store without an object that another process dropped."""
    filler_pages(writer, stored, 20)
    with writer.handle.transaction() as tx:
        rederive._set(tx, rederive.OWNER_SCHEMA, str(rederive.OWNER_SCHEMA_VERSION - 1))
    calls = []
    create = rederive._create_owner_objects
    monkeypatch.setattr(rederive, "_create_owner_objects", lambda tx, root: calls.append(1) or create(tx, root))
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    writer.handle.owner_objects_cookie = None  # as a writer that has not compared them yet
    for _ in range(3):
        assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert len(calls) == 1

    with writer.handle.transaction() as tx:
        tx.execute("DROP TABLE prior_paths")
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert len(calls) == 2
    assert rows(stored, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'prior_paths'") == [(1,)]


def _settle_and_die(environment, root, nth):
    """The job in a fresh interpreter that the operating system kills inside its ``nth`` batch."""
    os.environ.clear()
    os.environ.update(environment)
    rederive.BATCH_PAGES = 1
    seen = []

    def trace(statement):
        if statement.startswith("INSERT INTO store_meta"):
            seen.append(statement)
            if len(seen) == nth:
                kill_self()

    with store_writer(root) as batch_writer:
        batch_writer.handle.connection.set_trace_callback(trace)
        while rederive.settle(root, batch_writer) != rederive.IDLE:
            pass
    os._exit(0)


def test_a_kill_inside_a_batch_leaves_the_rows_behind_the_store_and_the_next_start_resumes(
    stored, tmp_path  # noqa: F811
):
    """Rows ahead of the recorded revision, or a restart that begins again or skips the pages that
    the kill cut."""
    with store_writer(stored) as before_kill:
        commit_policy(before_kill, stored, READ_ONLY_NOTES)
        project(before_kill, stored)
    child = multiprocessing.get_context("spawn").Process(
        target=_settle_and_die, args=(dict(os.environ), stored, 2)
    )
    child.start()
    child.join(180)
    assert child.exitcode == KILLED

    status = mode.status(stored)
    assert status["registry"] == rederive.REBUILDING
    cursor = rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
    assert cursor, "the first batch committed its cursor before the kill"
    derived = {
        rel: value
        for rel, value in rows(
            stored, "SELECT path, access_tier FROM graph_nodes WHERE kind = 'file'"
        )
        if rel in (ALPHA, BETA)
    }
    assert "read-write" in derived.values(), "the killed batch's rows were never committed"
    with closing(sqlite3.connect(connection.store_path(stored))) as database:
        assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)

    with store_writer(stored) as restarted:
        settle_to_the_end(stored, restarted, limit=200)

    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert tier(stored, ALPHA) == tier(stored, BETA) == "readonly"
    assert_cold_derivation(stored, tmp_path)


def test_a_failure_in_a_batch_rolls_back_its_rows_and_its_cursor(
    stored, writer, monkeypatch  # noqa: F811
):
    """A batch whose rows commit without its cursor, so the next run derives them again over a
    moved state."""
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    commit_policy(writer, stored, READ_ONLY_NOTES)
    project(writer, stored)
    real = derive.rederive_pages
    calls = []

    def failing(tx, root, paths, **keywords):
        delta = real(tx, root, paths, **keywords)
        calls.append(paths)
        if len(calls) == 2:
            raise RuntimeError("the batch failed after its rows were written")
        return delta

    monkeypatch.setattr(derive, "rederive_pages", failing)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    cursor = rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
    resident = resident_rows(stored)
    assert resident is not None, "the first batch left no resolver, so this proved nothing"
    with pytest.raises(RuntimeError, match="the batch failed"):
        rederive.settle(stored, writer)
    assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS) == cursor
    # The failed batch derived on forks, so the resolver that the next batch reuses is untouched.
    assert resident_rows(stored) == resident
    assert mode.status(stored)["registry"] == rederive.REBUILDING


def test_migration_records_the_overlay_as_reflected_and_rollback_removes_every_key(
    stored, tmp_path  # noqa: F811
):
    """Keys that outlive store mode, so a later migration reads a pass of another vault life."""
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.KEYS[1] in dict(rows(stored, "SELECT key, value FROM store_meta"))
    assert rollback_apply(stored, tmp_path / "export") == 0
    kept = dict(rows(stored, "SELECT key, value FROM store_meta"))
    assert not set(rederive.KEYS) & set(kept)


def test_a_pass_over_an_unknown_state_keeps_its_target_when_a_commit_lands(
    stored, writer, monkeypatch  # noqa: F811
):
    """A pass that restarts at the new head on every commit, so it never finishes on a vault that
    is written to."""
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
    assert mode.status(stored)["registry"] == mode.UNKNOWN

    def cursor():
        found = rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
        return json.loads(found[0][0])

    assert rederive.settle(stored, writer) == rederive.ADVANCED
    began = cursor()
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "note", puts=(write.PagePut(GAMMA, GAMMA_TEXT),)),
    )
    project(writer, stored)
    assert rederive.settle(stored, writer) == rederive.ADVANCED

    assert cursor()["target"] == began["target"] < revision(stored)
    assert cursor()["after"] > began["after"]
    settle_to_the_end(stored, writer, limit=200)
    settled = mode.status(stored)
    assert (settled["registry"], settled["registry_revision"]) == (
        rederive.CURRENT,
        began["target"],
    )


@pytest.mark.parametrize("legacy_cursor", [False, True], ids=["older-generation", "legacy-cursor"])
def test_an_owner_upgrade_restarts_an_older_pass_and_resumes_its_own_generation(
    stored, tmp_path, monkeypatch, legacy_cursor,  # noqa: F811
):
    """An old cursor must not skip pre-cursor pages in a newly empty projection or expose partial exclusions."""
    target_generation = rederive.OWNER_SCHEMA_VERSION
    # Version 2 shipped page admission without unit/title projections; deriving this from the target hid that collision.
    old_generation = 2
    assert target_generation > old_generation
    positive = {"unit.dimension": {"$eq": "attribution"}}
    dependent = [
        positive,
        {"$not": positive},
        {"unit.dimension": {"$ne": "attribution"}},
        {"$or": [positive, {"unit.kind": {"$eq": "decision"}}]},
    ]

    def search(filters, *, query="", result_level="unit", limit=100):
        return commands.op_ask_memory(
            stored, query=query, mode="keyword", scope="kb-only", result_level=result_level,
            filters=filters, graph=False, limit=limit, detail="full",
        )["hits"]

    with store_writer(stored) as upgrading:
        write.commit(upgrading, write.StoreChange(
            write.Origin.GOVERNED, "notes", puts=(
                write.PagePut(ALPHA, b"# Alpha\n\n## Claim\n- asserted_by: Survey team\n\nThe beacon is lit.\n"),
                write.PagePut(BETA, b"# Beta\n\n## Claim\n- asserted_by: Survey team\n\nThe tide is rising.\n"),
                write.PagePut(GAMMA, ("# Gamma\n\n" + "\n".join(
                    f"## Claim\n- id: noise-{n}\n\nThe signal is steady {n}. See [[Alpha]].\n" for n in range(24)
                )).encode()),
            ),
        ))
        project(upgrading, stored)
        expected = [{hit["unit_ref"] for hit in search(expression)} for expression in dependent]
        assert len(expected[0]) == 2
        inbound_before = commands.op_list_inbound_links(stored, target=ALPHA)["count"]
        assert inbound_before > 0
        with upgrading.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                       (str(old_generation), rederive.OWNER_SCHEMA))
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
            prefix = tx.execute("SELECT COUNT(*) FROM store_pages WHERE path <= ?", (ALPHA,)).fetchone()[0]
        monkeypatch.setattr(rederive, "BATCH_PAGES", prefix)
        with monkeypatch.context() as older:
            older.setattr(rederive, "OWNER_SCHEMA_VERSION", old_generation)
            assert rederive.settle(stored, upgrading) == rederive.ADVANCED
        with upgrading.handle.transaction() as tx:
            cursor = json.loads(tx.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.PASS,)).fetchone()[0])
            assert cursor["after"] == ALPHA
            if legacy_cursor:
                cursor.pop("owner_schema", None)
            else:
                cursor["owner_schema"] = old_generation
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(cursor), rederive.PASS))
            tx.execute("DROP TABLE unit_row_keys")
            tx.execute("DROP TABLE title_fts")
            tx.execute("DROP TABLE wikilink_keys")
            # Version 2 had no trigger on this table; a later owner's trigger reads the column, which blocks the drop.
            for (trigger,) in tx.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'graph_dependencies'"
            ).fetchall():
                tx.execute(f'DROP TRIGGER "{trigger}"')
            tx.execute("ALTER TABLE graph_dependencies DROP COLUMN body_link")
            tx.execute("DROP INDEX idx_graph_edges_raw_target")
            tx.execute("ALTER TABLE graph_edges DROP COLUMN raw_target")
        legacy_write = "Knowledge Base/Notes/Upgrade write.md"
        write.commit(upgrading, write.StoreChange(
            write.Origin.GOVERNED, "note", puts=(write.PagePut(
                legacy_write, b"# Upgrade write\n\n## Claim\n\nA write during background upgrade. See [[Alpha]].\n",
            ),),
        ))
        # The store lacks the pass's graph columns, yet the write derives its edges at once.
        assert rows(stored, "SELECT COUNT(*) FROM graph_edges WHERE source_path = ?", legacy_write)[0][0] > 0
        write.commit(upgrading, write.StoreChange(
            write.Origin.GOVERNED, "note", deletes=(write.PageDelete(legacy_write),),
        ))
        project(upgrading, stored)
        find_module.clear_cache()  # The new build has no hot results from the old process.

        assert rederive.settle(stored, upgrading) == rederive.ADVANCED
        assert rows(stored, "SELECT DISTINCT parent_path FROM unit_row_keys") == [(ALPHA,)]
        assert rederive.owner_schema_behind(upgrading.connection)
        assert commands.op_list_inbound_links(stored, target=ALPHA)["count"] == inbound_before
        for expression in dependent:
            with pytest.raises(find_module.RetrievalIndexWarming):
                search(expression)
        for query in ("", "beacon"):
            with pytest.raises(find_module.RetrievalIndexWarming):
                search(positive, query=query, result_level="page")
        assert search(None)
        assert search({"unit.dimension": {"$eq": "kind"}})
        with pytest.raises(find_module.RetrievalIndexWarming):
            search({"$or": [
                {"unit.dimension": {"$eq": "currency"}}, {"unit.kind": {"$eq": "claim"}},
            ]})
        resumed_from = rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
        first_revision = rows(stored, "SELECT revision FROM unit_revisions WHERE parent_path = ?", ALPHA)
        original_collection_schema = schema.schema_version(upgrading.connection)

    # Reopening the writer represents an interruption after the batch and its cursor committed.
    with store_writer(stored) as restarted:
        assert rederive.settle(stored, restarted) == rederive.ADVANCED
        resumed = rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
        assert json.loads(resumed[0][0])["after"] > json.loads(resumed_from[0][0])["after"]
        assert rows(stored, "SELECT revision FROM unit_revisions WHERE parent_path = ?", ALPHA) == first_revision
        monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
        settle_to_the_end(stored, restarted, limit=200)
        assert not rederive.owner_schema_behind(restarted.connection)
        assert schema.schema_version(restarted.connection, ceiling=original_collection_schema) == original_collection_schema
        for expression, wanted in zip(dependent, expected, strict=True):
            assert {hit["unit_ref"] for hit in search(expression)} == wanted
        assert len(search(positive, limit=2)) == len(search({"$not": positive}, limit=2)) == 2
    assert_cold_derivation(stored, tmp_path)


def test_an_overlay_revision_that_is_not_a_number_reads_unknown_until_a_pass_settles_it(
    stored, writer  # noqa: F811
):
    """A damaged record that reads as no overlay change, which marks stale rows as current."""
    with writer.handle.transaction() as tx:
        tx.execute(
            "UPDATE store_meta SET value = 'damaged' WHERE key = ?", (rederive.OVERLAY_REVISION,)
        )
    assert mode.status(stored)["registry"] == mode.UNKNOWN

    settle_to_the_end(stored, writer, limit=200)

    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert rederive.settle(stored, writer) == rederive.IDLE


def test_an_admission_only_upgrade_restarts_a_pass_before_its_old_cursor(stored, writer, monkeypatch):  # noqa: F811
    previous = page_admission.FACTS_VERSION - 1
    parser = semantic_index.PARSER_VERSION
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE page_admission SET facts_version = ?", (previous,))
        rederive._set(tx, rederive.ADMISSION_VERSION, str(previous))
        rederive._set(tx, rederive.PASS, json.dumps({
            "target": revision(stored), "after": "zzzz", **rederive._generation(), "admission_version": previous,
        }))

    assert rederive.pending(writer.connection, stored) == rederive.READY
    assert rederive.read(writer.connection).parser_version == parser
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.ADMISSION_VERSION) == [(str(previous),)]
    assert rows(stored, "SELECT 1 FROM page_admission WHERE facts_version = ?", page_admission.FACTS_VERSION)

    monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
    settle_to_the_end(stored, writer)
    assert rows(stored, "SELECT DISTINCT facts_version FROM page_admission") == [(page_admission.FACTS_VERSION,)]
    assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.ADMISSION_VERSION) == [
        (str(page_admission.FACTS_VERSION),),
    ]
    assert rederive.settle(stored, writer) == rederive.IDLE


def test_project_filters_cannot_return_a_cached_miss_during_a_partial_upgrade(stored, writer, monkeypatch):  # noqa: F811
    declaration = b'---\ntype: note\nproject: [[" harbour "]]\n---\n\nA harbour note.\n'
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Create two matching notes.",
        puts=(write.PagePut(ALPHA, declaration), write.PagePut(BETA, declaration)),
    ))
    project(writer, stored)
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE pages SET projects_json = '[]' WHERE path IN (?, ?)", (ALPHA, BETA))
        before_beta = tx.execute(
            "SELECT COUNT(*) FROM (SELECT path FROM store_pages UNION SELECT path FROM pages "
            "UNION SELECT path FROM identities) WHERE path < ?", (BETA,),
        ).fetchone()[0]

    def ask():
        return commands.op_ask_memory(
            stored, query="", mode="keyword", scope="kb-only", result_level="page",
            projects=["harbour"], limit=10, graph=False,
        )["hits"]

    assert ask() == []
    # A change to the membership rule moves the admission generation, and the parser stays the same.
    monkeypatch.setattr(page_admission, "FACTS_VERSION", page_admission.FACTS_VERSION + 1)
    status = mode.status(stored)
    assert status["admission_version"] == page_admission.FACTS_VERSION - 1
    assert status["required_admission_version"] == page_admission.FACTS_VERSION
    assert status["parser_version"] == status["required_parser_version"]
    with pytest.raises(find_module.RetrievalIndexWarming):
        ask()
    monkeypatch.setattr(rederive, "BATCH_PAGES", before_beta)
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    with pytest.raises(find_module.RetrievalIndexWarming):
        ask()

    monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
    settle_to_the_end(stored, writer)
    assert {hit["path"] for hit in ask()} == {ALPHA, BETA}
    assert mode.status(stored)["admission_version"] == page_admission.FACTS_VERSION


def test_category_search_is_partial_until_an_older_store_has_its_new_rows(stored):  # noqa: F811
    def ask():
        return commands.op_ask_memory(
            stored, query="", mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.category": {"$eq": "constraint"}}, limit=10, graph=False,
        )

    with store_writer(stored) as upgrading:
        write.commit(upgrading, write.StoreChange(
            write.Origin.GOVERNED, "Record a constraint.",
            puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [requirement, constraint] Encrypt exports.\n"),),
        ))
        project(upgrading, stored)
        with upgrading.handle.transaction() as tx:
            tx.execute("DROP TABLE unit_categories")
            tx.execute("DROP TABLE graph_unit_categories")
            tx.executemany("UPDATE store_meta SET value = ? WHERE key = ?", [
                (str(rederive.SENSITIVITY_LINEAGE_OWNER_VERSION), rederive.OWNER_SCHEMA),
                (str(semantic_index.PARSER_VERSION - 1), rederive.PARSER_VERSION),
            ])

    with store_writer(stored) as restarted:
        during = ask()
        assert "re-reading stored pages" in during["notice"]
        assert "no matches so far" in during["user_summary"]
        settle_to_the_end(stored, restarted)
        assert any(hit.get("categories") == ["requirement", "constraint"] for hit in ask()["hits"])
        assert rows(stored, "SELECT category_key FROM graph_unit_categories WHERE path = ?", ALPHA) == [("constraint",)]


def test_a_parser_pass_leaves_project_filters_answering(stored, writer, monkeypatch):  # noqa: F811
    """A parser bump does not change the membership rule, so a project search reads through its pass as before.

    The admission generation is the one that gates a project match; refusing on the parser would make
    every future parser change refuse every project search until its background pass ended.
    """
    declaration = b'---\ntype: note\nproject: [[" harbour "]]\n---\n\nA harbour note.\n'
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Create two matching notes.",
        puts=(write.PagePut(ALPHA, declaration), write.PagePut(BETA, declaration)),
    ))
    project(writer, stored)

    def ask(**filters):
        return commands.op_ask_memory(
            stored, query="", mode="keyword", scope="kb-only", result_level="page",
            limit=10, graph=False, **filters,
        )["hits"]

    monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)
    status = mode.status(stored)
    assert status["parser_version"] != status["required_parser_version"]
    assert status["admission_version"] == status["required_admission_version"]
    # The shortcut and the filter expression read the same membership.
    assert {hit["path"] for hit in ask(projects=["harbour"])} == {ALPHA, BETA}
    assert {hit["path"] for hit in ask(filters={"page.project": {"$contains": "harbour"}})} == {ALPHA, BETA}


@pytest.mark.parametrize("legacy_cursor", [False, True], ids=["older-parser", "legacy-cursor"])
def test_parser_upgrade_rederives_stored_units_before_reporting_current(
    stored, tmp_path, monkeypatch, legacy_cursor,  # noqa: F811
):
    """A future parser upgrade must not turn valid stored units or a cached miss into an exact empty answer: reads
    answer meanwhile, as partial, and a decision that rests on the stored rows still refuses."""
    previous = semantic_index.PARSER_VERSION
    future = previous + 1
    before_cursor = "Knowledge Base/Notes/Aardvark.md"
    after_cursor = "Knowledge Base/Notes/Zulu.md"
    text = b"# Alpha\n\n## Claim\n- id: first\n\nThe beacon is lit.\n\n## Claim\n\nThe tide is rising.\n"

    def ask(query=""):
        return commands.op_ask_memory(
            stored, query=query, mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.kind": {"$eq": "claim"}}, limit=2, graph=False,
        )

    initial = mode.status(stored)
    with store_writer(stored) as upgrading:
        assert rederive.pending(upgrading.connection, stored) == rederive.IDLE
        write.commit(upgrading, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(
            write.PagePut(ALPHA, text), write.PagePut(BETA, b"# Beta\n\nSee [[Alpha#first]].\n"),
        )))
        project(upgrading, stored)
        assert len(ask()["hits"]) == 2
        inbound = commands.op_list_inbound_links(stored, target=ALPHA)["count"]
        assert inbound > 0
        with upgrading.handle.transaction() as tx:
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
            prefix = tx.execute("SELECT COUNT(*) FROM store_pages WHERE path <= ?", (ALPHA,)).fetchone()[0]
        monkeypatch.setattr(rederive, "BATCH_PAGES", prefix)
        assert rederive.settle(stored, upgrading) == rederive.ADVANCED
        with upgrading.handle.transaction() as tx:
            cursor = json.loads(tx.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.PASS,)).fetchone()[0])
            if legacy_cursor:
                cursor.pop("parser_version", None)
            else:
                cursor["parser_version"] = previous
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(cursor), rederive.PASS))
        assert ask("no matching words")["hits"] == []  # Cache a legitimate miss before the upgrade.
        monkeypatch.setattr(semantic_index, "PARSER_VERSION", future)

        assert mode.status(stored)["parser_pass"] == {"state": "running", "pages_done": None, "pages_total": None}
        for query in ("no matching words", ""):
            during = ask(query)
            assert during["hits"] == [] and "no matches so far" in during["user_summary"]
            assert "re-reading stored pages" in during["notice"]
        assert initial["parser_version"] == initial["required_parser_version"] == previous
        assert rederive.pending(upgrading.connection, stored) == rederive.READY
        assert read.owned_bytes(stored, ALPHA) == text
        assert "Alpha.md" in read.listing(stored, "Knowledge Base/Notes", True).pages
        assert commands.op_list_inbound_links(stored, target=ALPHA)["count"] == inbound
        assert lexstore.get_store(stored).heading_unit_counts(["claim"]) is None
        with read.snapshot(stored) as snapshot:
            view = epistemic_graph.GraphView(stored, snapshot.connection)
            with pytest.raises(OpError) as refused:
                view.indexed_units("missing-parent#missing-unit")
            assert getattr(refused.value, "code", None) == read.DERIVED_BEHIND
        objects = rows(stored, "SELECT name, sql FROM sqlite_master ORDER BY name")
        assert rederive.settle(stored, upgrading) == rederive.ADVANCED
        assert rows(stored, "SELECT name, sql FROM sqlite_master ORDER BY name") == objects
        status = mode.status(stored)
        assert status["owner_schema"] == "current"
        assert status["parser_version"] == previous
        assert status["required_parser_version"] == future
        progress = status["parser_pass"]
        assert progress["pages_done"] == prefix < progress["pages_total"]
        reached = ask()
        assert len(reached["hits"]) == 2 and "re-reading stored pages" in reached["notice"]
        first = json.loads(rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)[0][0])
        assert first["after"] == ALPHA
        assert first["parser_version"] == future
        write.commit(upgrading, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(
            write.PagePut(ALPHA, text.replace(b"lit", b"bright")),
            write.PagePut(before_cursor, b"# Aardvark\n\n## Claim\n\nAn earlier note.\n"),
            write.PagePut(after_cursor, b"# Zulu\n\n## Claim\n\nA later note.\n"),
        ), deletes=(write.PageDelete(BETA),)))
        project(upgrading, stored)
        # A commit on both sides of the cursor invalidates the counts for the rest of the pass.
        assert mode.status(stored)["parser_pass"] == {"state": "running", "pages_done": None, "pages_total": None}
        commit_policy(upgrading, stored, READ_ONLY_NOTES)
        project(upgrading, stored)
        first_revision = rows(stored, "SELECT revision FROM unit_revisions WHERE parent_path = ?", ALPHA)

    with store_writer(stored) as restarted:
        assert rederive.settle(stored, restarted) == rederive.ADVANCED
        resumed = json.loads(rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)[0][0])
        assert resumed["after"] > first["after"]
        assert resumed["target"] == first["target"]
        assert mode.status(stored)["parser_pass"] == {"state": "running", "pages_done": None, "pages_total": None}
        assert rows(stored, "SELECT revision FROM unit_revisions WHERE parent_path = ?", ALPHA) == first_revision
        monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
        settle_to_the_end(stored, restarted, limit=200)
        assert mode.status(stored)["parser_version"] == future
        assert mode.status(stored)["registry"] == rederive.REBUILDING
        assert rederive.pending(restarted.connection, stored) == rederive.READY
        assert ask()["hits"], "ordinary overlay lag stays a notice after parser qualification"
        settle_to_the_end(stored, restarted, limit=200)
    assert mode.status(stored)["registry"] == rederive.CURRENT
    assert_cold_derivation(stored, tmp_path)


@pytest.fixture
def served_store(tmp_path, monkeypatch):
    """The store thread's own objects over a store in store mode that holds no pages: a real
    lease manager and runtime, and the thread's real ``_write``."""
    root = tmp_path / "bare-vault"
    (root / "Knowledge Base").mkdir(parents=True)
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(
            url="https://lease.example",
            vault_id="vault",
            replica_id="local",
            state_dir=tmp_path / "lease",
            idle_release_seconds=1,
            ttl_seconds=3,
        ),
        client=Client(),
    )
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute(
                "INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                "VALUES (1, 'store', 5, 'now', 'test')"
            )
            migrate.create_owner_schema(tx)
            lexstore.create_catalogue_schema(tx)
            lexstore.stamp_catalogue_schema(tx)
            rederive.record_derived_from_files(tx, 5)
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    # The state manifest of a real migration is another suite's subject; this one needs the answer.
    monkeypatch.setattr(mode, "store_mode_for_reads", lambda _root: True)
    thread = SimpleNamespace(
        root=root,
        runtime=runtime.CollectionStoreRuntime(root, manager, authority_check=lambda: True),
        _idle_released=lambda: False,
        _registry_yield_since=None,
        _owner=foreground_priority.store_thread_owner(root),
        manager=manager,
        _requests=deque(),
    )
    thread._write = functools.partial(runtime.StoreServer._write, thread)
    thread._registry_batch_yields = functools.partial(runtime.StoreServer._registry_batch_yields, thread)
    thread._aside = functools.partial(runtime.StoreServer._aside, thread)
    yield thread
    if thread.runtime._handle is not None:
        thread.runtime._handle.close()
    manager._stop.set()


@pytest.mark.parametrize("parser_stamp", [None, "damaged"], ids=["missing", "malformed"])
def test_an_unqualified_parser_stamp_owes_a_full_pass_even_when_no_pages_exist(served_store, parser_stamp):
    """An empty older store that silently declares its semantic projection current."""
    root = served_store.root
    with store_writer(root) as bound:
        with bound.handle.transaction() as tx:
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.PARSER_VERSION,))
            if parser_stamp is not None:
                tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)",
                           (rederive.PARSER_VERSION, parser_stamp))
        assert rederive.pending(bound.connection, root) == rederive.READY
        assert rederive.read(bound.connection).parser_version is None
        assert rederive.settle(root, bound) == rederive.DONE
        assert rederive.pending(bound.connection, root) == rederive.IDLE
        assert rederive.read(bound.connection).parser_version == semantic_index.PARSER_VERSION


def test_idle_registry_ticks_leave_the_commit_generation_and_the_idle_clock_alone(served_store):
    """A tick with nothing to derive that takes the vault's mutation boundary every second, which
    advances the commit generation and keeps the lease from ever idle-releasing."""
    manager = served_store.runtime.manager
    manager._last_activity_monotonic -= 10
    clock = manager._last_activity_monotonic
    generation = writer_lease.read_commit_generation(served_store.root)

    waits = [runtime.StoreServer._registry_tick(served_store) for _ in range(3)]

    assert waits == [runtime.IMPORT_IDLE_SECONDS] * 3
    assert writer_lease.read_commit_generation(served_store.root) == generation
    assert manager._last_activity_monotonic == clock


def test_a_registry_tick_runs_a_batch_once_the_overlay_is_on_disk_and_not_before(served_store):
    """A tick that never derives the pages, or one that derives them before the projector has put
    the overlay file on disk."""
    root = served_store.root
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute(
                "UPDATE store_meta SET value = '6' WHERE key = ?", (rederive.OVERLAY_REVISION,)
            )
            tx.execute(
                "INSERT INTO store_projection_queue(path, revision, operation, queued_at) "
                "VALUES (?, 6, 'write', 'now')",
                (PROFILES,),
            )
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        before = rederive.read(reader)
    assert before.state != rederive.CURRENT

    assert runtime.StoreServer._registry_tick(served_store) == runtime.DERIVED_RETRY_SECONDS
    # A batch takes no vault boundary, so the registry state, not the commit generation, says one ran.
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert rederive.read(reader) == before
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("DELETE FROM store_projection_queue")

    runtime.StoreServer._registry_tick(served_store)

    with closing(connection.open_reader(connection.store_path(root))) as reader:
        assert rederive.read(reader).state == rederive.CURRENT


@pytest.fixture
def owed_pass(served_store):
    """A store whose rows owe a pass (the overlay is on disk), and the intake of its vault, which has a
    save between its durable insert and its count, as a save does while it waits for the thread."""
    root = served_store.root
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = '6' WHERE key = ?", (rederive.OVERLAY_REVISION,))
    drainer = write_intake.prepare(root)
    drainer._load()  # what the drainer's start does: until it has read the count, it reports a backlog
    assert not drainer.has_backlog()
    yield served_store, drainer
    write_intake.stop(root)


def registry_state(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return rederive.read(reader).state


def test_a_registry_batch_waits_for_the_saves_in_the_write_intake_and_runs_when_none_wait(owed_pass):
    """Defect that this guards: a batch that starts in the gap between two saves of the intake, so the next save
    waits for the whole batch."""
    served, drainer = owed_pass
    drainer.begin_insert()

    waits = runtime.StoreServer._registry_tick(served)

    assert waits == runtime.IMPORT_IDLE_SECONDS
    assert registry_state(served.root) != rederive.CURRENT
    drainer.end_insert()
    runtime.StoreServer._registry_tick(served)
    assert registry_state(served.root) == rederive.CURRENT


def test_a_pass_still_finishes_while_saves_keep_arriving(owed_pass, monkeypatch):
    """Defect that this guards: a pass that waits for an empty intake, so a vault that saves without pause never
    reflects its registry change."""
    served, drainer = owed_pass
    monkeypatch.setattr(runtime, "REGISTRY_YIELD_SECONDS", 0.05)
    drainer.begin_insert()  # a save is always waiting

    runtime.StoreServer._registry_tick(served)
    assert registry_state(served.root) != rederive.CURRENT
    time.sleep(0.1)
    runtime.StoreServer._registry_tick(served)

    assert registry_state(served.root) == rederive.CURRENT
