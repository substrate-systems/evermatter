"""The record that a maintenance job keeps of the pages it wrote survives a crash mid-line."""

from __future__ import annotations

from evermatter.page_journal import PageJournal


def test_a_line_cut_short_by_a_crash_does_not_swallow_the_next_line(vault) -> None:
    journal = PageJournal(vault, "job.jsonl")
    journal.append([{"kind": "rewrite", "path": "Notes/one.md"}])
    with journal.path.open("a", encoding="utf-8") as stream:
        stream.write('{"kind":"rewrite","path":"Notes/tw')  # the process died inside this line

    journal.append([{"kind": "rewrite", "path": "Notes/three.md"}])

    assert [line["path"] for line in journal.lines()] == ["Notes/one.md", "Notes/three.md"]
