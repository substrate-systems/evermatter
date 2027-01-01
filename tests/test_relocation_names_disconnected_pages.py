"""A move, its undo and a recovery say in `warnings` which pages they leave without a connection.

`Kite` has one connection, `- supports [[Anchor]]`, which connects `Anchor` too. A second page named `Anchor` makes
that link ambiguous, so it counts for neither page. Before the missing link became a warning, such a move was refused.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from _vault_backend import backend_writer, delete_page, page_bytes, prepare_vault, write_page
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend

from evermatter import commands, curation, move_file, recover_from_trash, semantic_contract
from evermatter.governance import egress
from evermatter.governance.principal import library_scope

NOTES = "Knowledge Base/Notes"
ANCHOR, OTHER, TWIN = f"{NOTES}/Insights/Anchor.md", f"{NOTES}/Insights/Other.md", f"{NOTES}/Failures/Anchor.md"
KITE, LONE = f"{NOTES}/Insights/Kite.md", f"{NOTES}/Insights/Lone.md"


def _write(vault: Path, rel: str, *rows: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    title, kind = path.stem, "failure" if "Failures" in rel else "insight"
    relations = "\n## Relations\n" + "".join(f"- {row}\n" for row in rows) if rows else ""
    text = (
        f"---\nexomem_id: {uuid.uuid4()}\ntitle: {title}\ntype: {kind}\nstatus: active\ncreated: 2026-04-01\n---\n\n"
        f"# {title}\n\n## Observations\n- [fact] {title} was settled.\n{relations}"
    )
    path.write_text(text, encoding="utf-8")
    write_page(vault, rel, text.encode())


def _said(*pages: str, count: int | None = None, more: int = 0) -> str:
    """The sentence about `pages`, from its subject's verb on."""
    tail = f" and {more} more" if more else ""
    return (
        f"leaves {count or len(pages)} page(s) without a link that counts as a connection: {', '.join(pages)}{tail}."
    )


def _named(warnings: list[str]) -> list[str]:
    """What the warnings say of disconnected pages, without the subject."""
    return [warning[warning.index("leaves "):] for warning in warnings if "counts as a connection:" in warning]


@pytest.fixture
def pages(vault: Path, vault_backend: str):
    """The pages, in a vault of files and in a store, for the owner."""
    _write(vault, ANCHOR)
    _write(vault, OTHER)
    _write(vault, KITE, "supports [[Anchor]]")
    _write(vault, LONE)
    prepare_vault(vault)
    with backend_writer(vault), library_scope():
        yield vault


def _move(vault: Path, old: str = OTHER, new: str = TWIN, **arguments) -> dict:
    return commands.op_manage_memory_file(vault, operation="move", old_path=old, new_path=new, **arguments)


def test_a_move_and_its_preview_name_the_page_that_loses_its_last_connection(pages: Path) -> None:
    """Defect: the move committed and only its semantic block held the finding. `Lone` had no link before, so the
    move did not take one from it."""
    kite = (pages / KITE).read_bytes()
    for arguments in ({"validate_only": True}, {}):
        assert _named(_move(pages, **arguments)["warnings"]) == [_said(ANCHOR, KITE)]
    assert (pages / KITE).read_bytes() == kite


def test_a_move_that_takes_no_connection_says_nothing(pages: Path) -> None:
    for arguments in ({"validate_only": True}, {}):
        assert _named(_move(pages, new=f"{NOTES}/Failures/Other.md", **arguments)["warnings"]) == []


def test_a_move_names_three_pages_and_the_number_of_all(pages: Path) -> None:
    more = [f"{NOTES}/Insights/Kite {index}.md" for index in range(1, 5)]
    for rel in more:
        _write(pages, rel, "supports [[Anchor]]")

    named = sorted([ANCHOR, KITE, *more])

    assert _named(_move(pages)["warnings"]) == [_said(*named[:3], count=6, more=3)]


def test_a_move_neither_names_nor_counts_a_page_that_the_caller_may_not_see(
    pages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = f"{NOTES}/Insights/Kite 2.md"
    _write(pages, hidden, "supports [[Anchor]]")
    monkeypatch.setattr(egress, "caller_restricted", lambda _root, **_kw: True)
    monkeypatch.setattr(egress, "restricted_release_filter", lambda _root, **_kw: lambda path: path != hidden)

    for arguments in ({"validate_only": True}, {}):
        reply = _move(pages, **arguments)
        assert _named(reply["warnings"]) == [_said(ANCHOR, KITE)]
        assert "Kite 2" not in str(reply)


def _plan(vault: Path, old: str, new: str) -> dict:
    return curation.propose(vault, {"version": 1, "title": "Rename", "steps": [
        {"step_id": "rename", "kind": "move", "args": {"old_path": old, "new_path": new}}]})


def _apply(vault: Path, plan: dict, apply=curation.apply) -> dict:
    return apply(vault, run_id=plan["run_id"], plan_id=plan["plan_id"],
                 expected_plan_fingerprint=plan["plan_fingerprint"], why="Agreed.")


def test_a_plan_and_its_run_name_the_page_that_a_move_step_disconnects(pages: Path) -> None:
    plan = _plan(pages, OTHER, TWIN)
    preview = curation.preview(pages, run_id=plan["run_id"])
    done = _apply(pages, plan)

    assert plan["warnings"] == preview["warnings"] == [f"Step rename {_said(ANCHOR, KITE)}"]
    assert done["phase"] == "completed", done
    assert _named(done["step"]["leaf_result"]["warnings"]) == [_said(ANCHOR, KITE)]


def test_an_undo_names_the_page_that_it_disconnects(pages: Path) -> None:
    """`Kite` gained its connection while the twin of `Anchor` had another name; the undo gives the name back."""
    delete_page(pages, KITE)
    _write(pages, TWIN)
    done = _apply(pages, plan := _plan(pages, TWIN, f"{NOTES}/Failures/Renamed.md"))
    assert done["phase"] == "completed", done
    assert "warnings" not in plan
    _write(pages, KITE, "supports [[Anchor]]")

    undo = curation.propose_compensation(pages, run_id=plan["run_id"])
    undone = _apply(pages, undo, curation.apply_compensation)

    (warning,) = undo["warnings"]
    assert warning.startswith("Step ") and warning.endswith(f" {_said(ANCHOR, KITE)}")
    assert undone["phase"] == "compensated", undone
    assert _named(undone["step"]["leaf_result"]["warnings"]) == [_said(ANCHOR, KITE)]


def test_a_plan_shows_a_restricted_caller_no_page_that_is_hidden_from_it(
    pages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's plan holds the name; another caller who may read the moved page reads the plan without it."""
    plan = _plan(pages, OTHER, TWIN)
    keep = lambda _root, **_kw: lambda path: path != KITE  # noqa: E731
    monkeypatch.setattr(egress, "caller_restricted", lambda _root, **_kw: True)
    monkeypatch.setattr(egress, "restricted_release_filter", keep)
    monkeypatch.setattr(egress, "whole_page_test", keep)

    preview = curation.preview(pages, run_id=plan["run_id"])

    assert preview["binding_manifest"][0]["path"] == OTHER, preview
    assert preview["warnings"] == [f"Step rename {_said(ANCHOR)}"]
    assert "Kite" not in str(preview)


def _recovered(vault: Path, trashed: str) -> tuple[list[str], list[str]]:
    """The warnings of a recovery's validation and of its commit."""
    validated = recover_from_trash.recover_from_trash(vault, trash_path=trashed, validate_only=True)
    reply = commands.op_manage_memory_file(vault, operation="recover", trash_path=trashed)
    return validated.warnings, reply["warnings"]


@pytest.mark.parametrize("page", [LONE, KITE])
def test_a_recovered_page_without_a_connection_gets_the_ordinary_sentence(pages: Path, page: str) -> None:
    trashed = commands.op_delete(pages, page, confirm=True)["trash_path"]

    for warnings in _recovered(pages, trashed):
        assert (semantic_contract.UNLINKED_DETAIL in warnings) is (page == LONE), warnings


def test_a_recovered_folder_names_its_pages_without_a_connection(
    pages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = f"{NOTES}/Insights/Old"
    for name in ("First", "Second"):
        _write(pages, f"{folder}/{name}.md")
    trashed = commands.op_delete(pages, folder, confirm=True, recursive=True)["trash_path"]
    with monkeypatch.context() as restricted:
        restricted.setattr(egress, "caller_restricted", lambda _root, **_kw: True)
        restricted.setattr(egress, "restricted_release_filter", lambda _root, **_kw: lambda path: "Second" not in path)
        seen = recover_from_trash.recover_from_trash(pages, trash_path=trashed, validate_only=True)

    assert _named(seen.warnings) == [_said(f"{folder}/First.md")]
    for warnings in _recovered(pages, trashed):
        assert _named(warnings) == [_said(f"{folder}/First.md", f"{folder}/Second.md")]


def test_a_move_out_of_the_trash_gives_the_warning_of_its_recovery(pages: Path) -> None:
    trashed = commands.op_delete(pages, LONE, confirm=True)["trash_path"]

    assert semantic_contract.UNLINKED_DETAIL in move_file.move_file(pages, old_path=trashed, new_path=LONE).warnings


def test_a_complete_decision_on_a_page_without_an_id_is_dropped_and_the_edit_saves(pages: Path) -> None:
    """Defect: the edit was refused whole for a decision that is optional."""
    text = (pages / LONE).read_text(encoding="utf-8").splitlines(keepends=True)
    without_id = "".join(line for line in text if "exomem_id" not in line)
    (pages / LONE).write_text(without_id, encoding="utf-8")
    write_page(pages, LONE, without_id.encode())
    operation = {
        "kind": "replace_string", "old_string": "was settled", "new_string": "was agreed",
        "relation_disposition": "reviewed_none", "relation_review_reason": "stands alone",
    }

    preview = commands.op_edit_memory(pages, path=LONE, why="correct it", operation=operation, validate_only=True)
    saved = commands.op_edit_memory(pages, path=LONE, why="correct it", operation=operation)

    assert preview["semantic"]["relation_review_fields"] == {"missing": ["exomem_id"]}
    assert "- [fact] Lone was agreed." in page_bytes(pages, LONE).decode()
    assert semantic_contract.UNLINKED_DETAIL in saved["warnings"]
    assert "The page was saved without the reason for having no link: a page needs an id of its own to hold one." in (
        saved["warnings"])
