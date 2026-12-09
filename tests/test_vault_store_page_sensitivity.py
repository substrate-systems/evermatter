"""Prove that sensitive output and its currency proof become visible together."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from evermatter.vault_store import (
    lineage_bindings,
    lineage_pending,
    lineage_receipts,
    page_lifetimes,
    page_sensitivity,
    sensitivity_flow,
    sensitivity_inputs,
)
from evermatter.vocabulary import instances


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE store_pages (path TEXT PRIMARY KEY, revision INTEGER NOT NULL, frontmatter_json TEXT, "
                 "body BLOB NOT NULL DEFAULT X'23204e6f74650a', sha256 TEXT NOT NULL DEFAULT 'fixture-hash')")
    conn.execute("CREATE INDEX store_pages_meta ON store_pages(path, revision, frontmatter_json, sha256)")
    conn.execute("CREATE TABLE store_derivation_queue (path TEXT PRIMARY KEY, revision INTEGER)")
    page_lifetimes.create_schema(conn)
    lineage_pending.create_schema(conn)
    lineage_receipts.create_schema(conn)
    page_sensitivity.create_schema(conn)


def _pages(conn: sqlite3.Connection, *versions: page_lifetimes.Stamp) -> None:
    conn.executemany("INSERT INTO store_pages(path, revision) VALUES (?, ?)", [
        (page.path, page.revision) for page in versions if page.path is not None
    ])
    conn.executemany("INSERT INTO store_page_lifetimes VALUES (?, ?, ?)", [
        (page.identity, page.path, page.revision if page.path is None else None) for page in versions
    ])


def _intent(
    tx: sqlite3.Connection, base: int, identity: str, *, work: tuple[lineage_receipts.Receipt, ...] = (),
) -> int:
    prep = lineage_pending.Preparation(base_generation=base, fingerprint=f"write-{identity}")
    lineage_pending.begin_preparation(tx, prep)
    lineage_pending.stage_members(tx, prep, [identity])
    lineage_pending.stage_work(tx, prep, work)
    assert lineage_pending.advance_preparation(tx, prep)
    return lineage_pending.activate(tx, prep)


def test_pinned_read_transitions_from_pending_to_proven_after_the_graph_receipt(tmp_path):
    database = tmp_path / "store.sqlite3"
    source = page_lifetimes.Stamp("source", "source.md", 4)
    receipt = ("source.md", 4)
    subject = ("citer.md", "citer")
    classified = frozenset({"health"})
    classes = page_sensitivity.Classes(classified, classified)
    result = page_sensitivity.Result(page_lifetimes.Stamp("citer", "citer.md", 7), classes)
    with closing(sqlite3.connect(database)) as writer, closing(sqlite3.connect(database)) as reader:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            _schema(writer)
            _pages(writer, source, result.version)
            writer.execute("INSERT INTO store_derivation_queue VALUES (?, ?)", receipt)
            intent = _intent(writer, 0, "citer", work=(receipt,))
            assert lineage_pending.prove_work(writer, intent).proved == 0
            assert not page_sensitivity.publish(writer, intent=intent, snapshot=intent, results=[result], inputs=[source])
        reader.execute("BEGIN")
        assert page_sensitivity.current(reader, [subject]) == {}

        with writer:
            lineage_receipts.finish_local(writer, [receipt])
            assert lineage_receipts.settle(writer)
            assert lineage_pending.prove_work(writer, intent).proved == 1
            assert page_sensitivity.publish(writer, intent=intent, snapshot=intent, results=[result], inputs=[source])
        assert page_sensitivity.current(reader, [subject]) == {}
        reader.commit()
        reader.execute("BEGIN")
        assert page_sensitivity.current(reader, [subject]) == {subject: page_sensitivity.Current(classes, intent)}


def test_changed_output_or_input_version_keeps_the_intent_pending():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        source = page_lifetimes.Stamp("source", "source.md", 6)
        citer = page_lifetimes.Stamp("citer", "citer.md", 8)
        _pages(conn, source, citer)
        intent = _intent(conn, 0, "citer")
        unclassified = page_sensitivity.Classes(frozenset(), frozenset())
        current = page_sensitivity.Result(citer, unclassified)
        old = page_sensitivity.Result(page_lifetimes.Stamp("citer", "citer.md", 7), unclassified)

        assert not page_sensitivity.publish(conn, intent=intent, snapshot=0, results=[current], inputs=[source])
        assert not page_sensitivity.publish(conn, intent=intent, snapshot=intent, results=[old], inputs=[source])
        assert not page_sensitivity.publish(
            conn, intent=intent, snapshot=intent, results=[current], inputs=[page_lifetimes.Stamp("source", "source.md", 5)],
        )
        assert not page_sensitivity.publish(
            conn, intent=intent, snapshot=intent, results=[current], inputs=[page_lifetimes.Stamp("other", "source.md", 6)],
        )
        assert lineage_pending.pending_members(conn, ["citer"]) == {"citer"}

        assert page_sensitivity.publish(conn, intent=intent, snapshot=intent, results=[current], inputs=[source])
        assert page_sensitivity.current(conn, [("citer.md", "citer")]) == {
            ("citer.md", "citer"): page_sensitivity.Current(unclassified, intent),
        }


def test_a_class_proof_names_one_canonical_page_revision_and_representation():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        page = page_lifetimes.Stamp("report", "report.md", 1)
        _pages(conn, page)
        classes = page_sensitivity.Classes(frozenset(), frozenset())
        page_sensitivity.seed_missing(conn, [page_sensitivity.Result(page, classes)])
        assert page_sensitivity.for_representations(conn, {"report.md": "other-hash"}) == {}
        assert page_sensitivity.for_representations(conn, {"report.md": "fixture-hash"}) == {
            "report.md": page_sensitivity.Current(classes, 0),
        }

        conn.execute("UPDATE page_sensitivity SET effective = '[7]' WHERE path = 'report.md'")
        assert page_sensitivity.for_representations(conn, {"report.md": "fixture-hash"}) == {}
        conn.execute("UPDATE page_sensitivity SET effective = '[]' WHERE path = 'report.md'")

        conn.execute("UPDATE store_pages SET revision = 2 WHERE path = 'report.md'")
        assert page_sensitivity.for_representations(conn, {"report.md": "fixture-hash"}) == {}


def test_completed_later_members_are_current_while_the_oldest_intent_stalls():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        versions = [page_lifetimes.Stamp(identity, f"{identity}.md", revision)
                    for identity, revision in [("old", 1), ("middle", 3), ("latest", 5)]]
        _pages(conn, *versions)
        oldest = _intent(conn, 0, "old")
        middle = _intent(conn, oldest, "middle")
        latest = _intent(conn, middle, "latest")
        classes = page_sensitivity.Classes(frozenset({"financial"}), frozenset())
        subjects = [("old.md", "old"), ("middle.md", "middle"), ("latest.md", "latest")]
        for generation, version in zip((middle, latest), versions[1:], strict=True):
            result = page_sensitivity.Result(version, classes)
            assert page_sensitivity.publish(conn, intent=generation, snapshot=latest, results=[result], inputs=[])
        assert conn.execute("SELECT watermark FROM lineage_head").fetchone() == (0,)
        assert set(page_sensitivity.current(conn, subjects)) == set(subjects[1:])

        result = page_sensitivity.Result(versions[0], classes)
        assert page_sensitivity.publish(conn, intent=oldest, snapshot=latest, results=[result], inputs=[])
        assert conn.execute("SELECT watermark FROM lineage_head").fetchone() == (latest,)
        assert set(page_sensitivity.current(conn, subjects)) == set(subjects)


def test_retiring_the_old_identity_at_a_reused_path_preserves_the_replacement():
    classes = page_sensitivity.Classes(frozenset({"health"}), frozenset())
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        previous = page_lifetimes.Stamp("report", "report.md", 4)
        _pages(conn, previous)
        original = _intent(conn, 0, "report")
        result = page_sensitivity.Result(previous, classes)
        assert page_sensitivity.publish(conn, intent=original, snapshot=original, results=[result], inputs=[])

        conn.execute("DELETE FROM store_pages WHERE path = 'report.md'")
        conn.execute("UPDATE store_page_lifetimes SET path = NULL, retired_revision = 8 WHERE identity = 'report'")
        retired = _intent(conn, original, "report")
        replacement = page_lifetimes.Stamp("replacement", "report.md", 9)
        _pages(conn, replacement)
        fresh = _intent(conn, retired, "replacement")
        result = page_sensitivity.Result(replacement, classes)
        assert page_sensitivity.publish(conn, intent=fresh, snapshot=fresh, results=[result], inputs=[])

        tombstone = page_sensitivity.Result(page_lifetimes.Stamp("report", None, 8), None)
        assert page_sensitivity.publish(conn, intent=retired, snapshot=fresh, results=[tombstone], inputs=[])
        assert page_sensitivity.current(conn, [("report.md", "report"), ("report.md", "replacement")]) == {
            ("report.md", "replacement"): page_sensitivity.Current(classes, fresh),
        }


def test_a_source_class_change_invalidates_a_publication_without_a_page_version_change():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        source = page_lifetimes.Stamp("source", "source.md", 4)
        citer = page_lifetimes.Stamp("citer", "citer.md", 7)
        _pages(conn, source, citer)
        original = _intent(conn, 0, "source")
        health = frozenset({"health"})
        classified = page_sensitivity.Classes(health, health)
        assert page_sensitivity.publish(
            conn, intent=original, snapshot=original, results=[page_sensitivity.Result(source, classified)], inputs=[],
        )
        old_proof = page_sensitivity.source_proofs(conn, ["source"])["source"]

        lower = _intent(conn, original, "source")
        dependent = _intent(conn, lower, "citer")
        stale = page_sensitivity.Result(citer, classified)
        assert not page_sensitivity.publish(
            conn, intent=dependent, snapshot=dependent, results=[stale], inputs=[], sources=[old_proof],
        )

        clear = page_sensitivity.Classes(frozenset(), frozenset())
        assert page_sensitivity.publish(
            conn, intent=lower, snapshot=dependent, results=[page_sensitivity.Result(source, clear)], inputs=[],
        )
        assert not page_sensitivity.publish(
            conn, intent=dependent, snapshot=dependent, results=[stale], inputs=[], sources=[old_proof],
        )
        new_proof = page_sensitivity.source_proofs(conn, ["source"])["source"]
        assert new_proof.version == old_proof.version
        assert new_proof.generation != old_proof.generation
        assert page_sensitivity.publish(
            conn, intent=dependent, snapshot=dependent, results=[page_sensitivity.Result(citer, clear)], inputs=[],
            sources=[new_proof],
        )


def _calculated(flow: sensitivity_flow.Flow, members: list[str]) -> tuple[page_sensitivity.Result, ...]:
    for _ in range(len(members) * 4):
        if flow.advance():
            return flow.results(members)
    pytest.fail("Sensitivity calculation did not converge.")


def test_removal_recomputes_a_cycle_and_preserves_the_floor_and_mask():
    health = frozenset({"health"})
    financial = frozenset({"financial"})
    pages = {
        "source": sensitivity_flow.Page(page_lifetimes.Stamp("source", "source.md", 1), own=health, mask=health),
        "first": sensitivity_flow.Page(page_lifetimes.Stamp("first", "first.md", 2), floor=financial),
        "second": sensitivity_flow.Page(page_lifetimes.Stamp("second", "second.md", 3)),
        "mask": sensitivity_flow.Page(page_lifetimes.Stamp("mask", "mask.md", 4), mask=health),
    }
    bindings = [
        lineage_bindings.Binding("first", "source", "source"),
        lineage_bindings.Binding("first", "cycle", "second"),
        lineage_bindings.Binding("second", "cycle", "first"),
        lineage_bindings.Binding("mask", "cites", "second"),
    ]
    members = list(pages)
    before = {result.version.identity: result.classes
              for result in _calculated(sensitivity_flow.Flow(pages, bindings, {}), members)}
    assert before["source"] == page_sensitivity.Classes(health, frozenset())
    assert before["second"] == page_sensitivity.Classes(health | financial, health | financial)
    assert before["mask"] == page_sensitivity.Classes(financial, health | financial)

    pages["source"] = sensitivity_flow.Page(page_lifetimes.Stamp("source", "source.md", 5), mask=health)
    after = {result.version.identity: result.classes
             for result in _calculated(sensitivity_flow.Flow(pages, bindings, {}), members)}
    assert after["first"] == after["second"] == after["mask"] == page_sensitivity.Classes(financial, financial)


def test_a_claim_without_a_target_adds_nothing_and_hides_no_page(tmp_path):
    """An authored claim the writer could not resolve neither adds a class nor hides its lineage (spec: Only
    authorized derivation bindings carry sensitivity classes)."""
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        members = ("unverified", "citer", "safe", "waiting", "wait-citer", "known")
        pages = {identity: sensitivity_flow.Page(page_lifetimes.Stamp(identity, f"{identity}.md", 1))
                 for identity in members}
        known_input = page_lifetimes.Stamp("known-input", "known-input.md", 1)
        retired = page_lifetimes.Stamp("retired", None, 8)
        _pages(conn, known_input, retired, *(page.version for page in pages.values()))
        source_intent = _intent(conn, 0, "known-input")
        classes = frozenset({"financial"})
        assert page_sensitivity.publish(
            conn, intent=source_intent, snapshot=source_intent, inputs=[],
            results=[page_sensitivity.Result(known_input, page_sensitivity.Classes(classes, frozenset()))],
        )
        bindings = [
            lineage_bindings.Binding("unverified", "unverified", None),
            lineage_bindings.Binding("citer", "cites", "unverified"),
            lineage_bindings.Binding("safe", "cites", "retired"),
            lineage_bindings.Binding("waiting", "cites", "pending-input"),
            lineage_bindings.Binding("wait-citer", "cites", "waiting"),
            lineage_bindings.Binding("known", "cites", "known-input"),
        ]
        prep = lineage_pending.Preparation(source_intent, "verify-citations")
        lineage_pending.begin_preparation(conn, prep)
        lineage_pending.stage_bindings(conn, prep, [lineage_bindings.Change(binding) for binding in bindings])
        for _ in members:
            if lineage_pending.advance_preparation(conn, prep):
                break
        intent = lineage_pending.activate(conn, prep)
        boundary = page_sensitivity.source_proofs(conn, ["retired", "known-input", "pending-input"])
        authorized = lineage_bindings.current(conn, members)
        canonical = sensitivity_inputs.load_pages(
            conn, tmp_path, members, instances.DefinitionsSelection(tmp_path, ("categories", "relations")),
            bound={binding.dependent for binding in authorized},
        )
        flow = sensitivity_flow.Flow(canonical, authorized, boundary)
        with pytest.raises(ValueError, match="still pending"):
            flow.results(list(pages))
        results = _calculated(flow, list(pages))
        assert page_sensitivity.publish(
            conn, intent=intent, snapshot=intent, results=results, inputs=[page.version for page in pages.values()],
            sources=list(boundary.values()),
        )
        assert lineage_pending.pending_members(conn, list(pages)) == {"waiting", "wait-citer"}
        known = page_sensitivity.current(conn, [(f"{identity}.md", identity) for identity in members])
        empty = page_sensitivity.Current(page_sensitivity.Classes(frozenset(), frozenset()), intent)
        assert known == {
            ("unverified.md", "unverified"): empty,
            ("citer.md", "citer"): empty,
            # A page retired with no tombstone left while nothing drew on it, so its classes are unknown and
            # "safe" stays unresolved rather than reading as unclassified.
            ("known.md", "known"): page_sensitivity.Current(page_sensitivity.Classes(classes, classes), intent),
        }


def test_canonical_inputs_keep_a_legacy_claim_unknown_even_when_its_title_exists(tmp_path):
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        source = page_lifetimes.Stamp("source", "source.md", 1)
        legacy = page_lifetimes.Stamp("legacy", "legacy.md", 1)
        cited = page_lifetimes.Stamp("cited", "cited.md", 1)
        _pages(conn, source, legacy, cited)
        conn.execute("UPDATE store_pages SET body = ? WHERE path = ?", (
            b"---\ntitle: Source\ntype: note\nsensitivity: [health]\n---\n# Source\n", source.path,
        ))
        conn.execute("UPDATE store_pages SET body = ? WHERE path = ?", (
            b"---\ntype: note\nsources: ['[[Source]]']\n---\n# Legacy\n", legacy.path,
        ))
        conn.execute("UPDATE store_pages SET frontmatter_json = ? WHERE path = ?", (
            '{"sensitivity_mask": ["health"]}', cited.path,
        ))
        prep = lineage_pending.Preparation(0, "bind-cited")
        lineage_pending.begin_preparation(conn, prep)
        binding = lineage_bindings.Binding("cited", "source", "source")
        lineage_pending.stage_bindings(conn, prep, [lineage_bindings.Change(binding)])
        assert lineage_pending.advance_preparation(conn, prep)
        lineage_pending.activate(conn, prep)

        members = ["source", "legacy", "cited"]
        authorized, cursor = lineage_bindings.current_slice(conn, "cited", limit=2)
        assert cursor is None
        inputs = sensitivity_inputs.load_pages(
            conn, tmp_path, members, instances.DefinitionsSelection(tmp_path, ("categories", "relations")),
            bound={binding.dependent for binding in authorized},
        )
        results = {item.version.identity: item.classes for item in _calculated(
            sensitivity_flow.Flow(inputs, authorized, {}), members,
        )}
        assert results == {
            "source": page_sensitivity.Classes(frozenset({"health"}), frozenset()),
            "legacy": None,
            "cited": page_sensitivity.Classes(frozenset(), frozenset({"health"})),
        }
