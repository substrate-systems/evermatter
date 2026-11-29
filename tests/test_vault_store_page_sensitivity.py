"""Prove that sensitive output and its currency proof become visible together."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from exomem.vault_store import lineage_pending, lineage_receipts, page_sensitivity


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
