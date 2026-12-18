"""The catalogue's change journal names every path a write touched, so recall rereads only those rows.

After a write, recall read every page row, page identity and unit revision of the catalogue again. Now
it keeps the rows of the last snapshot it read and patches them from the paths the journal names. These
tests pin what that patch must never change: a patched state equals a whole read, and a gap the journal
cannot vouch for reads every row again.
"""

from __future__ import annotations

import random
import shutil
import sqlite3
from pathlib import Path

import pytest

from evermatter import call_spans, lexstore


def _catalogue(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    lexstore.create_catalogue_schema(conn)
    return conn


def _write(conn: sqlite3.Connection, *paths: str) -> None:
    for path in paths:
        conn.execute(
            "INSERT INTO pages(path, mtime_ns) VALUES(?, 1) "
            "ON CONFLICT(path) DO UPDATE SET mtime_ns = mtime_ns + 1",
            (path,),
        )


def test_the_journal_names_every_path_that_a_write_touched_since_a_position(tmp_path: Path) -> None:
    conn = _catalogue(tmp_path / "catalogue.sqlite")
    _write(conn, "a.md", "c.md")
    since = lexstore._journal_position(conn)

    _write(conn, "b.md", "a.md")
    conn.execute("DELETE FROM pages WHERE path = 'c.md'")
    conn.execute("UPDATE pages SET path = 'd.md' WHERE path = 'b.md'")
    now = lexstore._journal_position(conn)
    assert sorted(lexstore._changed_paths(conn, since, now)) == ["a.md", "b.md", "c.md", "d.md"]
    assert lexstore._changed_paths(conn, now, now) == []

    # A full-text row or a unit revision moves without its page row.
    conn.execute("INSERT INTO fts(rowid, stemmed) SELECT rowid, 'harbor' FROM pages WHERE path = 'a.md'")
    conn.execute("INSERT INTO unit_revisions(parent_path, revision) VALUES('e.md', 'r1')")
    assert sorted(lexstore._changed_paths(conn, now, lexstore._journal_position(conn))) == ["a.md", "e.md"]


def test_a_copy_vouches_for_a_gap_only_from_a_position_before_it_diverged(tmp_path: Path) -> None:
    live = _catalogue(tmp_path / "live.sqlite")
    _write(live, "a.md")
    before_copy = lexstore._journal_position(live)
    # A copy of the file's bytes keeps its schema version; SQLite's backup API would change it.
    shutil.copyfile(tmp_path / "live.sqlite", tmp_path / "copy.sqlite")
    copy = sqlite3.connect(tmp_path / "copy.sqlite", isolation_level=None)

    # Each catalogue writes its own page at the same journal position.
    _write(live, "b.md")
    after_copy = lexstore._journal_position(live)
    _write(copy, "c.md")
    replaced = lexstore._journal_position(copy)
    assert (after_copy.schema, after_copy.seq) == (replaced.schema, replaced.seq)

    # The copy holds every row up to its copy point, so a reader positioned there misses nothing.
    assert lexstore._changed_paths(copy, before_copy, replaced) == ["c.md"]
    # A reader positioned on the live catalogue after the copy would miss `b.md` there.
    assert lexstore._changed_paths(copy, after_copy, replaced) is None
    _write(copy, "d.md")
    assert lexstore._changed_paths(copy, after_copy, lexstore._journal_position(copy)) is None


def test_a_schema_change_ends_what_the_journal_vouches_for(tmp_path: Path) -> None:
    conn = _catalogue(tmp_path / "catalogue.sqlite")
    _write(conn, "a.md")
    since = lexstore._journal_position(conn)

    # A table replaced by DDL loses its rows without a journal row, so no gap across DDL holds.
    conn.execute("CREATE INDEX pages_title ON pages(title)")
    _write(conn, "b.md")
    assert lexstore._changed_paths(conn, since, lexstore._journal_position(conn)) is None

    # A write without a journal trigger names nothing, so a catalogue that lacks one has no position.
    conn.execute(f"DROP TRIGGER {lexstore._change_trigger('pages', 'UPDATE')}")
    assert lexstore._journal_position(conn) is None


def test_a_position_that_the_journal_bound_dropped_cannot_vouch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lexstore, "_CHANGE_JOURNAL_ROWS", 4)
    conn = _catalogue(tmp_path / "catalogue.sqlite")
    _write(conn, "a.md")
    since = lexstore._journal_position(conn)

    # Each new page journals its page row and its unit revision.
    _write(conn, "b.md")
    assert lexstore._changed_paths(conn, since, lexstore._journal_position(conn)) == ["b.md"]
    _write(conn, "c.md", "d.md")
    assert conn.execute(f"SELECT count(*) FROM {lexstore.CHANGE_JOURNAL}").fetchone() == (4,)
    assert lexstore._changed_paths(conn, since, lexstore._journal_position(conn)) is None


def test_a_restart_names_no_page_and_vouches_for_no_position_before_it(tmp_path: Path) -> None:
    """An erasure restarts the journal. A state kept before it reads whole, so it cannot keep the erased page."""
    conn = _catalogue(tmp_path / "catalogue.sqlite")
    _write(conn, "erased.md", "a.md")
    since = lexstore._journal_position(conn)
    conn.execute("DELETE FROM pages WHERE path = 'erased.md'")

    lexstore._restart_change_journal(conn)

    assert conn.execute(f"SELECT path FROM {lexstore.CHANGE_JOURNAL}").fetchall() == [("",)]
    restarted = lexstore._journal_position(conn)
    assert lexstore._changed_paths(conn, since, restarted) is None
    # A reader positioned at the restart patches forward from it.
    _write(conn, "b.md")
    assert lexstore._changed_paths(conn, restarted, lexstore._journal_position(conn)) == ["b.md"]


def test_rows_patched_after_seeded_writes_equal_a_whole_read(tmp_path: Path) -> None:
    """Edits, renames, deletions and moves in and out of the knowledge base and its raw material.

    After each write the long-lived store patches its rows from the journal. A store that kept nothing
    reads the whole catalogue at the same snapshot, and both must hold the same rows in the same order.
    """
    folders = ["Knowledge Base/Notes", "Knowledge Base/Sources", "Journal"]
    names = [f"page-{index}" for index in range(8)]
    chosen = random.Random(11)
    words = ["harbor", "tide", "gauge", "chain", "buoy", "reef"]
    written: dict[str, Path] = {}

    def write(name: str) -> None:
        if name in written:
            written.pop(name).unlink()
        path = tmp_path / chosen.choice(folders) / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        units = "\n".join(f"- [fact] {' '.join(chosen.choices(words, k=3))}" for _ in range(chosen.randint(0, 3)))
        path.write_text(f"# {chosen.choice(words).title()} {name}\n\n{' '.join(chosen.choices(words, k=12))}\n\n{units}\n")
        written[name] = path

    patched: list[int] = []

    def compare() -> None:
        store = lexstore.get_store(tmp_path)
        conn = store._connect()
        handle = call_spans.MCP_CALL_TOKEN.set("seeded-journal")
        try:
            conn.execute("BEGIN")
            generation = store._snapshot_generation(conn)
            kept = store._catalogue_rows(conn, generation)
            spans = call_spans.pop_call_spans("seeded-journal")
            whole = lexstore.LexicalStore(tmp_path)._catalogue_rows(conn, generation)
        finally:
            call_spans.MCP_CALL_TOKEN.reset(handle)
            call_spans.pop_call_spans("seeded-journal")
            conn.close()
        patched.extend(span["fields"]["patched"] for span in spans if span["name"] == "lexical.catalogue_rows")
        assert list(kept.pages.items()) == list(whole.pages.items())
        assert kept.revisions == whole.revisions

    for name in names[:5]:
        write(name)
    lexstore.ensure_fresh(tmp_path)
    compare()
    for _step in range(14):
        change = chosen.choice(["edit", "edit", "move", "add", "delete"])
        if change == "delete" and len(written) > 2:
            written.pop(chosen.choice(sorted(written))).unlink()
        elif change == "add" and len(written) < len(names):
            write(chosen.choice([name for name in names if name not in written]))
        else:
            write(chosen.choice(sorted(written)))
        lexstore.ensure_fresh(tmp_path)
        compare()
    # The long-lived store read the whole catalogue once, then patched at every step.
    assert patched == [0] + [1] * 14, patched


def test_a_catalogue_read_keeps_every_value_of_its_rows_exact(tmp_path: Path) -> None:
    """Defect: a one-step read of the catalogue that loses a row id above 2**53, an escaped character, a NULL, the
    raw-material flag or an identity, or whose read of a few paths differs from the whole read."""
    conn = _catalogue(tmp_path / "catalogue.sqlite")
    quoted = 'Knowledge Base/Notes/say "hi" \\ back ✓.md'
    raw = lexstore.managed_join("Sources/raw.md")
    unparsed, untexted = "Journal/unparsed.md", "Journal/no text.md"
    big = 2**53 + 1
    conn.executemany(
        "INSERT INTO pages(rowid, path, title, emitted_parent_path, in_vault, in_kb, is_nav, content_hash, updated, "
        "mtime_ns) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
        [
            (big, quoted, 'Café\n"quoted"', None, 1, 1, 0, "hash-a", "2026-01-02"),
            (2, raw, None, quoted, 1, 1, 1, "hash-b", "0000-00-00"),
            (3, unparsed, "Unparsed", None, 1, 0, 0, None, "2026-01-03"),
            (4, untexted, "No text", None, 0, 0, 0, "hash-d", "2026-01-04"),
        ],
    )
    conn.executemany("INSERT INTO fts(rowid, stemmed) VALUES(?, ?)", [(big, "harbor"), (2, "tide"), (3, "gauge reef")])
    # Each page insert drew a random revision for its path; these replace them with known ones.
    conn.execute("DELETE FROM unit_revisions")
    conn.executemany(
        "INSERT INTO unit_revisions(parent_path, revision) VALUES(?, ?)", [(quoted, 'r"1\\'), ("orphan ✓.md", "r2")]
    )
    key = b"k" * 16
    raw_clause, raw_params = lexstore._excluded_rows_clause(navigation=False, raw_material=True)
    context = (key, raw_clause, tuple(raw_params))

    def identity(path: str, content_hash: str | None, text: str | None) -> tuple[bytes, bytes]:
        value = lexstore._page_identity(key, content_hash, text)
        return value, lexstore._framed(path, value)

    pages, revisions = lexstore._read_catalogue_rows(conn, None, context, True)
    assert pages == {
        quoted: lexstore._PageRow('Café\n"quoted"', None, 1, 1, 1, *identity(quoted, "hash-a", None), big, "2026-01-02", 0),
        raw: lexstore._PageRow(None, quoted, 1, 1, 0, *identity(raw, "hash-b", None), 2, "0000-00-00", 1),
        unparsed: lexstore._PageRow("Unparsed", None, 1, 0, 1, *identity(unparsed, None, "gauge reef"), 3, "2026-01-03", 0),
        untexted: lexstore._PageRow("No text", None, 0, 0, 1, None, None, 4, "2026-01-04", 0),
    }
    assert revisions == {
        quoted: ('r"1\\', lexstore._framed(quoted, b'r"1\\')),
        "orphan ✓.md": ("r2", lexstore._framed("orphan ✓.md", b"r2")),
    }

    few = [unparsed, "Journal/gone.md", quoted]
    assert lexstore._read_catalogue_rows(conn, few, context, True) == (
        {path: pages[path] for path in (unparsed, quoted)},
        {quoted: revisions[quoted]},
    )

    # Each row fits SQLite's value limit, but the JSON aggregate of all pages or revisions need not.
    conn.executemany(
        "INSERT INTO unit_revisions(parent_path, revision) VALUES(?, ?)",
        [(f"orphan-{i}.md", "r" * 24) for i in range(32)],
    )
    conn.execute("UPDATE pages SET title = ? WHERE path = ?", ("t" * 330, quoted))
    expected = lexstore._read_catalogue_rows(conn, None, context, True)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 512)
    assert lexstore._read_catalogue_rows(conn, None, context, True) == expected
