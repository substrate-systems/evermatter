"""Prove that sensitive output and its currency proof become visible together."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from exomem.vault_store import (
    lineage_bindings,
    lineage_pending,
    lineage_receipts,
    page_sensitivity,
    sensitivity_flow,
)


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE store_pages (path TEXT PRIMARY KEY, revision INTEGER NOT NULL)")
    conn.execute("CREATE INDEX store_pages_meta ON store_pages(path, revision)")
    lineage_pending.create_schema(conn)
    lineage_receipts.create_schema(conn)
    page_sensitivity.create_schema(conn)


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
    source = ("source.md", 4)
    subject = ("citer.md", "citer")
    classified = frozenset({"health"})
    classes = page_sensitivity.Classes(classified, classified)
    result = page_sensitivity.Result("citer", ("citer.md", 7), classes)
    with closing(sqlite3.connect(database)) as writer, closing(sqlite3.connect(database)) as reader:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            _schema(writer)
            writer.executemany("INSERT INTO store_pages VALUES (?, ?)", [source, result.version])
            intent = _intent(writer, 0, "citer", work=(source,))
            assert not lineage_pending.prove_work(writer, intent)
            assert not page_sensitivity.publish(writer, intent=intent, snapshot=intent, results=[result], inputs=[source])
        reader.execute("BEGIN")
        assert page_sensitivity.current(reader, [subject]) == {}

        with writer:
            lineage_receipts.track(writer, [source])
            lineage_receipts.finish_local(writer, [source])
            assert lineage_receipts.settle(writer)
            assert lineage_pending.prove_work(writer, intent)
            assert page_sensitivity.publish(writer, intent=intent, snapshot=intent, results=[result], inputs=[source])
        assert page_sensitivity.current(reader, [subject]) == {}
        reader.commit()
        reader.execute("BEGIN")
        assert page_sensitivity.current(reader, [subject]) == {subject: page_sensitivity.Current(classes, intent)}


def test_changed_output_or_input_version_keeps_the_intent_pending():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        conn.executemany("INSERT INTO store_pages VALUES (?, ?)", [("source.md", 6), ("citer.md", 8)])
        intent = _intent(conn, 0, "citer")
        unclassified = page_sensitivity.Classes(frozenset(), frozenset())
        current = page_sensitivity.Result("citer", ("citer.md", 8), unclassified)
        old = page_sensitivity.Result("citer", ("citer.md", 7), unclassified)

        assert not page_sensitivity.publish(conn, intent=intent, snapshot=0, results=[current], inputs=[("source.md", 6)])
        assert not page_sensitivity.publish(conn, intent=intent, snapshot=intent, results=[old], inputs=[("source.md", 6)])
        assert not page_sensitivity.publish(conn, intent=intent, snapshot=intent, results=[current], inputs=[("source.md", 5)])
        assert lineage_pending.pending_members(conn, ["citer"]) == {"citer"}

        assert page_sensitivity.publish(conn, intent=intent, snapshot=intent, results=[current], inputs=[("source.md", 6)])
        assert page_sensitivity.current(conn, [("citer.md", "citer")]) == {
            ("citer.md", "citer"): page_sensitivity.Current(unclassified, intent),
        }


def test_completed_later_members_are_current_while_the_oldest_intent_stalls():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        conn.executemany("INSERT INTO store_pages VALUES (?, ?)", [("old.md", 1), ("middle.md", 3), ("latest.md", 5)])
        oldest = _intent(conn, 0, "old")
        middle = _intent(conn, oldest, "middle")
        latest = _intent(conn, middle, "latest")
        classes = page_sensitivity.Classes(frozenset({"financial"}), frozenset())
        subjects = [("old.md", "old"), ("middle.md", "middle"), ("latest.md", "latest")]
        for generation, version, identity in [(middle, ("middle.md", 3), "middle"), (latest, ("latest.md", 5), "latest")]:
            result = page_sensitivity.Result(identity, version, classes)
            assert page_sensitivity.publish(conn, intent=generation, snapshot=latest, results=[result], inputs=[])
        assert conn.execute("SELECT watermark FROM lineage_head").fetchone() == (0,)
        assert set(page_sensitivity.current(conn, subjects)) == set(subjects[1:])

        result = page_sensitivity.Result("old", ("old.md", 1), classes)
        assert page_sensitivity.publish(conn, intent=oldest, snapshot=latest, results=[result], inputs=[])
        assert conn.execute("SELECT watermark FROM lineage_head").fetchone() == (latest,)
        assert set(page_sensitivity.current(conn, subjects)) == set(subjects)


def test_restoring_a_retired_page_gives_it_a_fresh_class_generation():
    subject = ("report.md", "report")
    classes = page_sensitivity.Classes(frozenset({"health"}), frozenset())
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        conn.execute("INSERT INTO store_pages VALUES ('report.md', 4)")
        original = _intent(conn, 0, "report")
        result = page_sensitivity.Result("report", ("report.md", 4), classes)
        assert page_sensitivity.publish(conn, intent=original, snapshot=original, results=[result], inputs=[])

        conn.execute("DELETE FROM store_pages WHERE path = 'report.md'")
        retired = _intent(conn, original, "report")
        tombstone = page_sensitivity.Result("report", ("report.md", None), None)
        assert page_sensitivity.publish(conn, intent=retired, snapshot=retired, results=[tombstone], inputs=[])
        assert page_sensitivity.current(conn, [subject]) == {}

        conn.execute("INSERT INTO store_pages VALUES ('report.md', 9)")
        restored = _intent(conn, retired, "report")
        result = page_sensitivity.Result("report", ("report.md", 9), classes)
        assert page_sensitivity.publish(conn, intent=restored, snapshot=restored, results=[result], inputs=[])
        assert page_sensitivity.current(conn, [subject]) == {subject: page_sensitivity.Current(classes, restored)}


def _calculated(flow: sensitivity_flow.Flow, members: list[str]) -> tuple[page_sensitivity.Result, ...]:
    for _ in range(len(members) * 4):
        if flow.advance():
            return flow.results(members)
    pytest.fail("Sensitivity calculation did not converge.")


def test_removal_recomputes_a_cycle_and_preserves_the_floor_and_mask():
    health = frozenset({"health"})
    financial = frozenset({"financial"})
    pages = {
        "source": sensitivity_flow.Page(("source.md", 1), own=health, mask=health),
        "first": sensitivity_flow.Page(("first.md", 2), floor=financial),
        "second": sensitivity_flow.Page(("second.md", 3)),
        "mask": sensitivity_flow.Page(("mask.md", 4), mask=health),
    }
    bindings = [
        lineage_bindings.Binding("first", "source", "source"),
        lineage_bindings.Binding("first", "cycle", "second"),
        lineage_bindings.Binding("second", "cycle", "first"),
        lineage_bindings.Binding("mask", "cites", "second"),
    ]
    members = list(pages)
    before = {result.identity: result.classes for result in _calculated(sensitivity_flow.Flow(pages, bindings, {}), members)}
    assert before["source"] == page_sensitivity.Classes(health, frozenset())
    assert before["second"] == page_sensitivity.Classes(health | financial, health | financial)
    assert before["mask"] == page_sensitivity.Classes(financial, health | financial)

    pages["source"] = sensitivity_flow.Page(("source.md", 5), mask=health)
    after = {result.identity: result.classes for result in _calculated(sensitivity_flow.Flow(pages, bindings, {}), members)}
    assert after["first"] == after["second"] == after["mask"] == page_sensitivity.Classes(financial, financial)


def test_unresolved_inputs_publish_an_unknown_proof_without_hiding_a_proven_empty_page():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        _schema(conn)
        members = ("unverified", "citer", "safe", "waiting", "wait-citer", "known")
        pages = {identity: sensitivity_flow.Page((f"{identity}.md", 1)) for identity in members}
        conn.executemany("INSERT INTO store_pages VALUES (?, ?)", [page.version for page in pages.values()])
        conn.execute("INSERT INTO store_pages VALUES ('known-input.md', 1)")
        bindings = [
            lineage_bindings.Binding("unverified", "unverified", None),
            lineage_bindings.Binding("citer", "cites", "unverified"),
            lineage_bindings.Binding("safe", "cites", "retired"),
            lineage_bindings.Binding("waiting", "cites", "pending-input"),
            lineage_bindings.Binding("wait-citer", "cites", "waiting"),
            lineage_bindings.Binding("known", "cites", "known-input"),
        ]
        prep = lineage_pending.Preparation(0, "verify-citations")
        lineage_pending.begin_preparation(conn, prep)
        lineage_pending.stage_bindings(conn, prep, [lineage_bindings.Change(binding) for binding in bindings])
        for _ in members:
            if lineage_pending.advance_preparation(conn, prep):
                break
        intent = lineage_pending.activate(conn, prep)
        classes = frozenset({"financial"})
        flow = sensitivity_flow.Flow(
            pages, lineage_bindings.current(conn, members), {"retired": frozenset(), "known-input": classes},
        )
        with pytest.raises(ValueError, match="still pending"):
            flow.results(list(pages))
        results = _calculated(flow, list(pages))
        assert page_sensitivity.publish(
            conn, intent=intent, snapshot=intent, results=results, inputs=[("retired.md", None), ("known-input.md", 1)],
        )
        assert lineage_pending.pending_members(conn, list(pages)) == {"waiting", "wait-citer"}
        known = page_sensitivity.current(conn, [(page.version[0], identity) for identity, page in pages.items()])
        assert known == {
            ("safe.md", "safe"): page_sensitivity.Current(page_sensitivity.Classes(frozenset(), frozenset()), intent),
            ("known.md", "known"): page_sensitivity.Current(page_sensitivity.Classes(classes, classes), intent),
        }
