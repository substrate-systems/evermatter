"""A relocation's move step in a store-mode vault: one store transaction lands the page and its links (D9).

The vault is the migration suite's generated vault in store mode with the store thread's writer
bound, as the lifecycle-writer suite runs it: a page that a commit stores has no file, so every
answer comes from the store. A kill is a `BaseException` that nothing in the step may catch. Pages
are invented; each test names the failure it catches.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import curation, move_file, relocate
from evermatter.governance import principal
from evermatter.vault import parse_frontmatter
from evermatter.vault_store import read, write

AREA = "Knowledge Base/Notes/Research/Harbor"


class _ProcessCut(BaseException):  # noqa: N818 - a process cut is not an error: nothing in the step may catch it
    """The process ends here: nothing after this point of the step runs."""


def _link(rel: str) -> str:
    return f"[[{rel.removeprefix('Knowledge Base/').removesuffix('.md')}]]"


def _put(writer, pages: dict[str, str]) -> None:  # noqa: F811
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "Record the buoy pages.",
            puts=tuple(write.PagePut(path, text.encode("utf-8")) for path, text in pages.items()),
        ),
    )


def _text(root: Path, rel: str) -> str | None:
    """The page as the store holds it, or None when the store holds none at `rel`."""
    try:
        body = read.owned_bytes(root, rel)
    except FileNotFoundError:
        return None
    return None if body is None else body.decode("utf-8")


def _buoy_pages(writer) -> dict[str, str]:  # noqa: F811
    """A research note named apart from its title and a page that links it, both held by the store."""
    note = f"{AREA}/buoy-note-01.md"
    overview = "Knowledge Base/Notes/Insights/Buoy overview.md"
    _put(
        writer,
        {
            note: (
                f"---\nexomem_id: {uuid.uuid4()}\ntype: research-note\nstatus: active\n"
                "created: 2026-04-02\nsources: []\n---\n\n# Buoy reading 1\n\nWhat buoy reading 1 found.\n"
            ),
            overview: (
                f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
                f"sources: []\n---\n\n# Buoy overview\n\n- {_link(note)}\n"
            ),
        },
    )
    return {"note": note, "overview": overview}


def _propose(root: Path, pages: list[str]) -> dict[str, object]:
    proposed = relocate.propose(root, pages=pages)
    while proposed.get("next_action") == "relocate":
        proposed = relocate.propose(root, pages=pages)
    assert proposed.get("sealed"), proposed
    return proposed


def _to_the_end(root: Path, proposed: dict[str, object], first) -> dict[str, object]:  # noqa: ANN001
    result = first()
    while result["phase"] == "executing":
        result = curation.resume(root, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    return result


def _apply(root: Path, proposed: dict[str, object]) -> dict[str, object]:
    return curation.apply(
        root,
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved relocation.",
    )


def _landed(root: Path, run_id: str) -> str:
    plan = curation.CurationStore(root).load_plan(run_id)
    [move] = [step for step in plan["steps"] if step["kind"] == "move"]
    return str(move["args"]["new_path"])


def test_a_store_mode_move_lands_its_links_in_one_transaction(served, writer) -> None:  # noqa: F811
    """The plain run in a store-mode vault.

    It catches a move step that commits the page without its links, which leaves a link dangling
    until a later step.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        result = _to_the_end(served, proposed, lambda: _apply(served, proposed))

    assert result["phase"] == "completed", result
    assert _text(served, pages["note"]) is None
    moved = parse_frontmatter(_text(served, landed))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [pages["note"]]
    assert _link(landed) in _text(served, pages["overview"])
    assert _link(pages["note"]) not in _text(served, pages["overview"])


def _cut_inside_the_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process ends inside the store transaction, after it wrote the move and the link rewrites."""
    real = write._move_page

    def then_cut(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the store's own signature
        real(*arguments, **keywords)
        raise _ProcessCut("inside the store transaction")

    monkeypatch.setattr(write, "_move_page", then_cut)


def _cut_after_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process ends as soon as the store transaction has committed, before the witness."""
    real = move_file._commit_in_store

    def then_cut(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        real(*arguments, **keywords)
        raise _ProcessCut("after the store commit")

    monkeypatch.setattr(move_file, "_commit_in_store", then_cut)


def _cut_after_the_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    def barrier(name: str) -> None:
        if name == "move-after-intent":
            raise _ProcessCut(name)

    monkeypatch.setattr(curation, "_fault_barrier", barrier)


@pytest.mark.parametrize(
    "cut",
    [_cut_after_the_intent, _cut_inside_the_transaction, _cut_after_the_commit],
    ids=["between-intent-and-commit", "inside-the-transaction", "after-the-commit"],
)
def test_a_kill_inside_a_store_mode_move_resumes_to_no_broken_link(
    served, writer, monkeypatch: pytest.MonkeyPatch, cut  # noqa: F811, ANN001
) -> None:
    """A store-mode process that ends between the intent record and the commit, inside the store
    transaction that lands the page and its links, or right after it committed. The store commits
    the rename and the links together, so these stand for the file-mode leaf's `after-rename` and
    mid-batch stages.

    It catches a store-mode kill that blocks as unprovable because the move wrote no intent record,
    a resume that commits the move twice, and one that leaves the linking page on the old path.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        with monkeypatch.context() as cutting:
            cut(cutting)
            with pytest.raises(_ProcessCut):
                _apply(served, proposed)
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved")
    assert _text(served, pages["note"]) is None
    moved = parse_frontmatter(_text(served, landed))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [pages["note"]]
    overview = _text(served, pages["overview"])
    assert overview.count(_link(landed)) == 1 and _link(pages["note"]) not in overview


def test_a_store_mode_resume_after_a_crash_before_the_commit_refuses_a_taken_destination(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A crash between the intent record and the commit, then another session stores a page at the
    move's new path.

    It catches a resume that reads that page as the landed move and rewrites the links to it.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        before = _text(served, pages["overview"])
        with monkeypatch.context() as cutting:
            _cut_after_the_intent(cutting)
            with pytest.raises(_ProcessCut):
                _apply(served, proposed)
        taken = "---\ntype: note\n---\n# Taken\n\nAnother session's page.\n"
        _put(writer, {landed: taken})
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("0 of 1 pages moved, 1 refused")
    [row] = result["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_DEST_EXISTS"
    assert _text(served, pages["overview"]) == before
    assert _text(served, landed) == taken
    assert _text(served, pages["note"]) is not None
