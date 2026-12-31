"""A vault folder never holds two children that one portable filesystem would merge.

Each case builds a split, which only a case-sensitive volume can hold.
"""

from __future__ import annotations

import json
import shutil
import sys
import unicodedata
import uuid
from pathlib import Path

import pytest

from evermatter import audit as audit_module
from evermatter import cloud_export, memory_refs, project_keys, vault_portability
from evermatter import preserve as preserve_module
from evermatter import vault as vault_module
from evermatter.create_file import create_file
from evermatter.move_file import MoveFileError, move_file
from evermatter.vault import MISSING_CONTENT_HASH, PathGuardError, PlannedWrite

# Windows and default macOS volumes fold case, so they cannot hold the split these cases build.
pytestmark = pytest.mark.skipif(
    sys.platform in {"win32", "darwin"}, reason="needs a case-sensitive volume"
)

CELL = "abcdefghijklmnop"


def _page(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ntype: note\n---\n\nBody.\n", encoding="utf-8")


def test_a_capture_scope_lands_in_the_existing_folder_spelling(vault: Path) -> None:
    """Defect: scope `food` beside an existing `Food` makes a second folder."""
    existing = vault / "Knowledge Base" / "Evidence" / "Food"
    _page(existing / "old.md")

    result = preserve_module.preserve(
        vault, scope="food", category="receipts", filename="note.txt", content="milk"
    )

    assert result.path.startswith("Knowledge Base/Evidence/Food/receipts/")
    assert not (vault / "Knowledge Base" / "Evidence" / "food").exists()


def test_an_explicit_create_path_lands_in_the_existing_folder_spelling(vault: Path) -> None:
    """Defect: create_file with `Notes/garden/...` beside `Notes/Garden/` makes a second folder."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")

    result = create_file(vault, path="Knowledge Base/Notes/garden/plan.md", content="Plan.\n")

    assert result.path == "Knowledge Base/Notes/Garden/plan.md"
    assert not (notes / "garden").exists()


def test_a_move_destination_lands_in_the_existing_folder_spelling(vault: Path) -> None:
    """Defect: move_file into `Notes/garden/` beside `Notes/Garden/` makes a second folder."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    _page(notes / "plan.md")

    result = move_file(
        vault,
        old_path="Knowledge Base/Notes/plan.md",
        new_path="Knowledge Base/Notes/garden/plan.md",
        update_wikilinks=False,
    )

    assert result.new_path == "Knowledge Base/Notes/Garden/plan.md"
    assert (notes / "Garden" / "plan.md").is_file()
    assert not (notes / "garden").exists()


def test_a_move_into_a_variant_of_its_own_folder_names_the_variant(vault: Path) -> None:
    """Defect: the re-spell lands on the source itself and refuses DEST_EXISTS."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "food" / "trial.md")

    with pytest.raises(MoveFileError) as refused:
        move_file(
            vault,
            old_path="Knowledge Base/Notes/food/trial.md",
            new_path="Knowledge Base/Notes/Food/trial.md",
            update_wikilinks=False,
        )

    assert refused.value.code == "PATH_VARIANT_EXISTS"
    assert "'Knowledge Base/Notes/food'" in refused.value.reason
    assert (notes / "food" / "trial.md").is_file()


def test_the_folder_backstop_refuses_a_new_variant(vault: Path) -> None:
    """Defect: a write that bypasses re-spelling still adds a non-portable folder."""
    _page(vault / "Knowledge Base" / "Notes" / "Garden" / "a.md")
    target = vault / "Knowledge Base" / "Notes" / "garden" / "b.md"

    with pytest.raises(PathGuardError) as refused:
        vault_module.batch_atomic_write(
            [PlannedWrite(path=target, content="x", expected_hash=MISSING_CONTENT_HASH)],
            vault_root=vault,
        )

    assert refused.value.code == "PATH_VARIANT_EXISTS"
    assert "Garden" in refused.value.reason
    assert not target.parent.exists()


def test_an_existing_split_warns_and_does_not_block(vault: Path) -> None:
    """Defect: old drift blocks a capture, or is written to without a word."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    _page(notes / "garden" / "b.md")
    target = notes / "garden" / "c.md"

    vault_module.batch_atomic_write(
        [PlannedWrite(path=target, content="x", expected_hash=MISSING_CONTENT_HASH)],
        vault_root=vault,
    )

    assert target.read_text() == "x"
    warnings = vault_module.folder_split_warnings(vault, target.parent)
    assert len(warnings) == 1 and "'Garden'" in warnings[0] and "path-variants" in warnings[0]


def test_a_capture_into_an_existing_split_lands_in_the_fuller_spelling(vault: Path) -> None:
    """Defect: scope `garden` keeps filling `Evidence/garden/` beside a fuller `Evidence/Garden/`."""
    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c"):
        _page(evidence / "Garden" / "shared" / f"{name}.md")
    _page(evidence / "garden" / "shared" / "d.md")

    result = preserve_module.preserve(
        vault, scope="garden", category="shared", filename="seed.txt", content="tomato"
    )

    assert result.path.startswith("Knowledge Base/Evidence/Garden/shared/")
    assert sorted(p.name for p in (evidence / "garden" / "shared").iterdir()) == ["d.md"]


def test_a_registered_folder_wins_a_split(vault: Path) -> None:
    """Defect: the registry names `Garden`, yet writes pick the side that happens to be fuller."""
    notes = vault / "Knowledge Base" / "Notes" / "Research"
    _page(notes / "Garden" / "a.md")
    for name in ("b", "c"):
        _page(notes / "garden" / f"{name}.md")
    project_keys.register_project_key(vault, "garden")
    assert project_keys.load_project_registry(vault).folder_for("garden") == "Garden"

    assert vault_module.respell_new_path(vault, "Knowledge Base/Notes/Research/garden/new/plan.md") == (
        "Knowledge Base/Notes/Research/Garden/new/plan.md"
    )


def test_an_existing_path_in_a_split_keeps_its_spelling(vault: Path) -> None:
    """Defect: a write to a file that exists under the smaller side forks it into the fuller side."""
    notes = vault / "Knowledge Base" / "Notes"
    for name in ("a", "b"):
        _page(notes / "Garden" / f"{name}.md")
    _page(notes / "garden" / "beds" / "plan.md")

    assert vault_module.respell_new_path(vault, "Knowledge Base/Notes/garden/beds/plan.md") == (
        "Knowledge Base/Notes/garden/beds/plan.md"
    )
    assert vault_module.respell_new_path(vault, "Knowledge Base/Notes/garden/beds/new.md") == (
        "Knowledge Base/Notes/Garden/beds/new.md"
    )


def test_a_split_is_merged_into_its_canonical_spelling_and_exports(vault: Path) -> None:
    """Defect: a split can only be merged file by file, its links break, and its folders stay behind."""
    from evermatter.commands import op_maintain_memory

    kb = vault / "Knowledge Base"
    captured = preserve_module.preserve(
        vault, scope="garden", category="shared", filename="seed.txt", content="tomato"
    ).path
    for name in ("a", "b", "c"):
        _page(kb / "Evidence" / "Garden" / f"{name}.md")
    (kb / "Evidence" / "garden" / "old" / "empty").mkdir(parents=True)
    linking = create_file(
        vault, path="Knowledge Base/Notes/plan.md",
        content=f"---\ntype: note\n---\n\nSee [[{captured.removeprefix('Knowledge Base/')}]].\n",
    ).path

    preview = op_maintain_memory(vault, mode="path-variants")
    assert [split["canonical"] for split in preview["splits"]] == ["Garden"]
    counts = {v["name"]: v["files"] for v in preview["splits"][0]["variants"] if "files" in v}
    assert counts == {"garden": 2}
    assert preview["blocked"] == [] and preview["move_count"] == 1
    assert preview["folders"] == ["Knowledge Base/Evidence/garden"]
    removed = op_maintain_memory(
        vault, mode="path-variants", dry_run=False, plan_id=preview["plan_id"], why="merge the garden split"
    )
    assert removed["outcome"] == "committed" and removed["skipped_count"] == 0

    assert "Knowledge Base/Evidence/garden" in removed["removed_folders"]
    assert not (kb / "Evidence" / "garden").exists()
    assert (vault / captured.replace("/garden/", "/Garden/", 1)).read_text() == "tomato"
    assert "Evidence/Garden/shared/seed.txt" in (vault / linking).read_text()
    assert op_maintain_memory(vault, mode="path-variants")["split_count"] == 0
    vault_portability.check_path_collisions(
        path.relative_to(vault).as_posix() for path in vault.rglob("*") if path.is_file()
    )


def test_one_apply_moves_files_that_share_a_linking_page(vault: Path) -> None:
    """Defect: the first move rewrites a page that the next move also rewrites, so each apply stops after one file."""
    from evermatter import path_variants

    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c"):
        _page(evidence / "Garden" / f"{name}.md")
    for name in ("d", "e"):
        _page(evidence / "garden" / f"{name}.md")
    linking = create_file(
        vault, path="Knowledge Base/Notes/beds.md",
        content="---\ntype: note\n---\n\n[[Evidence/garden/d]] and [[Evidence/garden/e]].\n",
    ).path

    preview = path_variants.preview(vault)
    result = path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the garden split")

    assert result["outcome"] == "committed" and len(result["moved"]) == 2
    text = (vault / linking).read_text()
    assert "Evidence/Garden/d" in text and "Evidence/Garden/e" in text


def test_a_merge_whose_next_preview_finds_the_vault_busy_ends_with_what_it_moved(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure caught: in a file-mode vault a preview that found the vault busy skipped only its own unit, so
    each unit left waited out the busy wait in turn. The merge ends partial after what moved, names every unit
    left as not attempted, and says that the folder clean-up was not attempted."""
    from contextlib import ExitStack

    from test_vault_store_write_path import held_elsewhere

    from evermatter import maintenance_jobs, path_variants

    # A manager reads its wait for the boundary when it is built, so this is set before the first one.
    monkeypatch.setenv("EVERMATTER_MUTATION_TIMEOUT", "0.1")
    monkeypatch.setattr(maintenance_jobs, "BUSY_BUDGET_SECONDS", 0.0)
    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c", "d"):
        _page(evidence / "Garden" / f"{name}.md")
    for name in ("e", "f", "g"):
        _page(evidence / "garden" / f"{name}.md")
    preview = path_variants.preview(vault)
    first, *left = (unit["from"] for unit in preview["moves"])
    assert len(left) == 2
    moving, holders = path_variants._move, []

    with ExitStack() as stack:

        def move_then_hold_the_boundary(root, unit):
            outcome = moving(root, unit)
            if not holders:
                # Taken after the first move committed: the next unit's preview takes the boundary and finds it held.
                holders.append(stack.enter_context(held_elsewhere(root)))
            return outcome

        monkeypatch.setattr(path_variants, "_move", move_then_hold_the_boundary)
        result = path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the garden split")

    assert (result["outcome"], result["moved_count"], result["skipped_count"]) == ("partial", 1, 2)
    assert [(row["path"], row["code"]) for row in result["skipped"]] == [(path, "MUTATION_BUSY") for path in left]
    assert all("not attempted" in row["reason"] for row in result["skipped"])
    assert result["stopped"]["code"] == "MUTATION_BUSY"
    assert "folder clean-up was not attempted" in result["stopped"]["reason"]
    assert (vault / first.replace("garden", "Garden")).is_file() and all((vault / path).is_file() for path in left)


def test_a_merge_receipt_names_where_each_file_landed(vault: Path) -> None:
    """Defect: the receipt names the planned path, though a nested split sent the file elsewhere."""
    from evermatter import path_variants

    notes = vault / "Knowledge Base" / "Notes"
    for name in ("a", "b", "c"):
        _page(notes / "Garden" / f"{name}.md")
    _page(notes / "garden" / "Beds" / "x.md")
    _page(notes / "garden" / "beds" / "y.md")

    preview = path_variants.preview(vault)
    result = path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the garden split")

    assert result["moved"]
    for move in result["moved"]:
        assert (vault / move["to"]).is_file(), move


def test_a_stray_folder_does_not_take_the_writes_of_a_declared_one(vault: Path) -> None:
    """Defect: a stray `notes/` with more direct entries than `Notes/` takes every structured write."""
    kb = vault / "Knowledge Base"
    for index in range(len(list((kb / "Notes").iterdir())) + 3):
        _page(kb / "notes" / f"stray-{index}.md")

    assert vault_module.respell_new_path(vault, "Knowledge Base/Notes/Research/new-idea.md") == (
        "Knowledge Base/Notes/Research/new-idea.md"
    )
    assert vault_module.respell_new_path(vault, "Knowledge Base/notes/Research/new-idea.md") == (
        "Knowledge Base/Notes/Research/new-idea.md"
    )


def test_a_stray_top_level_folder_never_takes_an_undeclared_tree(vault: Path) -> None:
    """Defect: a stray `evidence/` with more entries took the Evidence tree, and the merge moved it there one-way.

    The evidence type now declares its area, so the Records tree stands in: code reads it and no registry declares it.
    """
    from evermatter import path_variants

    kb = vault / "Knowledge Base"
    _page(kb / "Records" / "Depot" / "seed.md")
    for name in ("a", "b", "c"):
        _page(kb / "records" / f"{name}.md")

    later = vault_module.respell_new_path(vault, "Knowledge Base/Records/Depot/later.md")
    preview = path_variants.preview(vault)

    assert later == "Knowledge Base/Records/Depot/later.md"
    [split] = [row for row in preview["splits"] if row["parent"] == "Knowledge Base"]
    assert split["mergeable"] is False and preview["move_count"] == 0 and preview["folders"] == []


def test_the_nfc_spelling_of_a_unicode_split_wins(vault: Path) -> None:
    """Defect: the NFD side wins a split, so writes land where an export refuses every path."""
    composed, decomposed = unicodedata.normalize("NFC", "Café"), unicodedata.normalize("NFD", "Café")
    notes = vault / "Knowledge Base" / "Notes" / "Research"
    _page(notes / composed / "a.md")
    for name in ("b", "c"):
        _page(notes / decomposed / f"{name}.md")

    assert vault_module.respell_new_path(vault, f"Knowledge Base/Notes/Research/{decomposed}/new.md") == (
        f"Knowledge Base/Notes/Research/{composed}/new.md"
    )


def test_a_capture_into_a_split_category_folder_lands_in_the_fuller_spelling(vault: Path) -> None:
    """Defect: a split at the destination's own folder is not steered, so the capture deepens it."""
    evidence = vault / "Knowledge Base" / "Evidence" / "Garden"
    for name in ("a", "b", "c"):
        _page(evidence / "Shared" / f"{name}.md")
    _page(evidence / "shared" / "d.md")

    result = preserve_module.preserve(
        vault, scope="Garden", category="shared", filename="seed.txt", content="tomato"
    )

    assert result.path.startswith("Knowledge Base/Evidence/Garden/Shared/")
    assert sorted(p.name for p in (evidence / "shared").iterdir()) == ["d.md"]


def test_a_split_among_files_the_export_drops_is_left_alone(vault: Path) -> None:
    """Defect: the merge renames a repository branch folder that no export carries, one-way."""
    from evermatter import path_variants

    refs = vault / ".git" / "refs" / "heads"
    for folder, name in (("Foo", "a"), ("foo", "b")):
        (refs / folder).mkdir(parents=True)
        (refs / folder / name).write_text("0" * 40)
    vault_portability.check_path_collisions(
        member.path for member in vault_portability.iter_archive_members(vault)
    )

    preview = path_variants.preview(vault)
    findings = audit_module.audit(vault, categories=["path_variants"]).findings

    assert preview["split_count"] == 0 and preview["move_count"] == 0
    assert not [finding for finding in findings if finding.path.startswith(".git/")]
    assert (refs / "foo" / "b").is_file()


def test_a_file_that_arrives_after_the_preview_stops_the_merge(vault: Path) -> None:
    """Defect: a folder that gained a file after the preview is merged or removed without the owner seeing it."""
    from evermatter import path_variants
    from evermatter.cli_ops import OpError

    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b"):
        _page(evidence / "Garden" / f"{name}.md")
    _page(evidence / "garden" / "c.md")
    preview = path_variants.preview(vault)
    assert preview["folders"] == ["Knowledge Base/Evidence/garden"] and preview["move_count"] == 1
    (evidence / "garden" / "late.txt").write_text("late")

    with pytest.raises(OpError) as refused:
        path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the garden split")
    assert refused.value.code == "STALE_MAINTENANCE_PLAN"
    assert sorted(p.name for p in (evidence / "garden").iterdir()) == ["c.md", "late.txt"]


def test_a_split_merges_a_markdown_capture_whose_original_was_appended(vault: Path) -> None:
    """Defect: an append to the original made the preview block both files, so the split stayed."""
    from evermatter import path_variants
    from evermatter.append_to_file import append_to_file

    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n"
    )
    append_to_file(vault, path=captured.path, content="Second shower.\n")
    original = (vault / captured.path).read_bytes()
    for name in ("a", "b", "c"):
        _page((vault / captured.path).parent.with_name("Logs") / f"{name}.md")
    preview = path_variants.preview(vault)
    assert preview["blocked"] == []
    (unit,) = preview["moves"]
    assert (unit["from"], unit["original"]["from"]) == (captured.sidecar_path, captured.path)
    result = path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the logs split")
    assert result["skipped"] == []
    assert (vault / unit["original"]["to"]).read_bytes() == original
    assert (vault / unit["to"]).is_file() and not (vault / captured.path).exists()


def test_a_protected_original_arriving_after_preview_stops_the_merge(vault: Path) -> None:
    """A descriptor can precede its original. Adding the missing half changes what the owner saw."""
    import hashlib

    from evermatter import memory_refs, path_variants
    from evermatter.cli_ops import OpError
    from evermatter.governance import raw_protection

    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c"):
        _page(evidence / "Garden" / f"{name}.md")
    original = evidence / "garden" / f"{raw_protection.PREFIX}rain.md"
    original.parent.mkdir()
    data = b"# Field log\n"
    companion = original.with_name(original.name + ".md")
    companion.write_text(raw_protection.protect(
        f"---\n{memory_refs.ID_FIELD}: {memory_refs.new_id()}\n---\n# Log\n",
        artifact_path=original.relative_to(vault).as_posix(), digest=hashlib.sha256(data).hexdigest(),
    ))
    preview = path_variants.preview(vault)
    original.write_bytes(data)
    with pytest.raises(OpError) as refused:
        path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the garden split")
    assert refused.value.code == "STALE_MAINTENANCE_PLAN"
    assert original.read_bytes() == data and companion.exists()


def test_a_folder_at_a_protected_originals_path_is_not_told_to_restore_it(vault: Path) -> None:
    """Defect: the merge advised "restore" for a folder at the original's path, a step that cannot clear it."""
    import hashlib

    from evermatter import memory_refs, path_variants
    from evermatter.governance import raw_protection

    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c"):
        _page(evidence / "Garden" / f"{name}.md")
    original = evidence / "garden" / f"{raw_protection.PREFIX}rain.md"
    original.mkdir(parents=True)
    companion = original.with_name(original.name + ".md")
    companion.write_text(raw_protection.protect(
        f"---\n{memory_refs.ID_FIELD}: {memory_refs.new_id()}\n---\n# Log\n",
        artifact_path=original.relative_to(vault).as_posix(), digest=hashlib.sha256(b"# Field log\n").hexdigest(),
    ))

    (blocked,) = path_variants.preview(vault)["blocked"]

    assert blocked["path"] == companion.relative_to(vault).as_posix() and blocked["code"] == "MOVE_FAILED"
    assert original.relative_to(vault).as_posix() in blocked["reason"] and "restore" not in blocked["reason"]


def test_a_link_to_a_folder_at_a_protected_originals_path_is_not_told_to_restore_it(vault: Path) -> None:
    """Defect: the merge advised "restore" for a symbolic link to a folder at the original's path, a step
    that cannot clear it; the move wants one ordinary file there."""
    import hashlib

    from evermatter import memory_refs, path_variants
    from evermatter.governance import raw_protection

    evidence = vault / "Knowledge Base" / "Evidence"
    for name in ("a", "b", "c"):
        _page(evidence / "Garden" / f"{name}.md")
    elsewhere = evidence / "elsewhere"
    elsewhere.mkdir()
    original = evidence / "garden" / f"{raw_protection.PREFIX}rain.md"
    original.parent.mkdir(parents=True, exist_ok=True)
    original.symlink_to(elsewhere, target_is_directory=True)
    companion = original.with_name(original.name + ".md")
    companion.write_text(raw_protection.protect(
        f"---\n{memory_refs.ID_FIELD}: {memory_refs.new_id()}\n---\n# Log\n",
        artifact_path=original.relative_to(vault).as_posix(), digest=hashlib.sha256(b"# Field log\n").hexdigest(),
    ))

    (blocked,) = path_variants.preview(vault)["blocked"]

    assert blocked["path"] == companion.relative_to(vault).as_posix() and blocked["code"] == "MOVE_FAILED"
    assert original.relative_to(vault).as_posix() in blocked["reason"] and "restore" not in blocked["reason"]


def test_deleting_one_side_of_a_split_keeps_the_other_page_reference(vault: Path) -> None:
    """Defect: a delete of `food/a.md` read as `Food/a.md` drops the surviving page's row."""
    notes = vault / "Knowledge Base" / "Notes"
    kept_id, gone_id = memory_refs.new_id(), memory_refs.new_id()
    (notes / "Food").mkdir(parents=True)
    (notes / "food").mkdir()
    (notes / "Food" / "a.md").write_text(f"---\ntype: note\nexomem_id: {kept_id}\n---\n\nKept.\n")
    (notes / "food" / "a.md").write_text(f"---\ntype: note\nexomem_id: {gone_id}\n---\n\nGone.\n")
    index = memory_refs.ReferenceIndex(vault)
    index.rebuild_all()
    (notes / "food" / "a.md").unlink()
    (notes / "food").rmdir()

    assert memory_refs.delete_after_remove(vault, ["Knowledge Base/Notes/food/a.md"])

    # `resolve` would fall back to a scan; drift reads the sidecar rows themselves.
    assert memory_refs.drift(vault) == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Secret Garden/a.md", "secret garden/b.md"),
        ("Caf\u00e9 Garden/a.md", "Cafe\u0301 Garden/b.md"),
        ("Caf\u00e9 Garden.md", "Cafe\u0301 Garden.md"),
        ("Cafe\u0301 Garden.md", "caf\u00e9 garden.md"),
    ],
    ids=["folder-case", "folder-accent", "file-accent", "file-accent-and-case"],
)
def test_the_export_reports_a_collision_code_without_paths(
    first: str, second: str, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the owner learns only EXPORT_FAILED and cannot tell what to fix."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / first)
    _page(notes / second)

    def enumerate_only(root: Path, *_args, **_kwargs):
        vault_portability._enumerate_source(root, vault_portability.PortabilityLimits())

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setattr(cloud_export, "run_export", enumerate_only)
    log = tmp_path / "termination-log"
    status = cloud_export.main(
        ["--export-id", str(uuid.uuid4()), "--part-url", "https://unused.example/part",
         "--part-bytes", "65536", "--max-bytes", "1048576", "--vault", str(vault),
         "--termination-log", str(log)]
    )
    report = json.loads(log.read_text())

    assert status == 1 and report["error"] == "CASE_COLLISION"
    assert "arden" not in log.read_text()


def test_the_audit_finds_case_and_unicode_groups(vault: Path) -> None:
    """Defect: a split folder is invisible until an export fails."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    _page(notes / "garden" / "b.md")
    composed = unicodedata.normalize("NFC", "Café")
    decomposed = unicodedata.normalize("NFD", "Café")
    _page(notes / "Cafés" / f"{composed}.md")
    _page(notes / "Cafés" / f"{decomposed}.md")
    _page(notes / "Tool Kit" / "a.md")
    _page(notes / "Tool+Kit" / "a.md")

    findings = [
        finding
        for finding in audit_module.audit(vault, categories=["path_variants"]).findings
        if finding.category == "path_variants"
    ]

    defects = [f for f in findings if f.meta == {"class": "defect"}]
    candidates = [f for f in findings if f.meta == {"class": "candidate"}]
    assert len(defects) == 2
    assert [f.path.rsplit("/", 1)[-1] for f in candidates] == ["Tool Kit"]


def test_project_key_registration_reuses_an_existing_folder_spelling(vault: Path) -> None:
    """Defect: a new key `orchard-notes` next to a hand-made `ORCHARD NOTES` folder splits it."""
    research = vault / "Knowledge Base" / "Notes" / "Research"
    _page(research / "ORCHARD NOTES" / "a.md")

    key, folder, was_new = project_keys.register_project_key(vault, "orchard-notes")

    assert (key, folder, was_new) == ("orchard-notes", "ORCHARD NOTES", True)
    assert not (research / "Orchard Notes").exists()
    with pytest.raises(ValueError, match="PATH_VARIANT_EXISTS"):
        project_keys.plan_project_keys(
            vault, ["orchard-two"], folders={"orchard-two": "orchard notes"}
        )


def test_a_note_moved_from_an_md_md_path_does_not_reserve_its_originals_name(tmp_path: Path) -> None:
    """Defect: a capture note named `X.md.md` that moved reserved `X.md` too, the name of its own Markdown
    original, so a folder merge refused to put the original back beside its note."""
    from evermatter.prior_claims import PriorClaims

    note = "Knowledge Base/Evidence/Q/Reviews/review.md.md"
    claims = PriorClaims(tmp_path, False, [("Knowledge Base/Evidence/q/reviews/review.md.md", note, "review.md")])

    assert claims.reserving("Knowledge Base/Evidence/Q/Reviews/review.md") == ()
    assert claims.reserving("Knowledge Base/Evidence/q/reviews/review.md.md") == (note,)
    assert claims.reserving("Knowledge Base/Evidence/Q/Reviews/review.md.md") == (note,)


def test_a_page_that_left_an_uppercase_md_path_still_reserves_it(tmp_path: Path) -> None:
    """The vault treats `Note.MD` as a page, so the path it left stays reserved in every spelling."""
    from evermatter.prior_claims import PriorClaims

    page = "Knowledge Base/Notes/Archive/ledger.md"
    claims = PriorClaims(tmp_path, False, [("Knowledge Base/Notes/ledger.MD", page, "ledger.MD")])

    assert claims.reserving("Knowledge Base/Notes/ledger.md") == (page,)
    assert claims.reserving("Knowledge Base/Notes/ledger.MD") == (page,)


# -- one function answers which spelling is right ---------------------------------------------------

COMPOSED, DECOMPOSED = (unicodedata.normalize(form, "Café") for form in ("NFC", "NFD"))


def _merge(vault: Path) -> dict:
    """One preview and its apply."""
    from evermatter import path_variants

    preview = path_variants.preview(vault)
    result = path_variants.apply(vault, plan_id=preview["plan_id"], why="merge the split")
    return {**result, "preview": preview}


@pytest.mark.parametrize(
    ("parent", "right", "other"),
    [("Knowledge Base/Notes", "Insights", "insights"), ("Knowledge Base/Notes/Research", COMPOSED, DECOMPOSED)],
    ids=["declared", "composed"],
)
def test_a_merge_fills_the_right_folder_though_it_is_empty(vault: Path, parent: str, right: str, other: str) -> None:
    """Defect: the clean-up removed an empty spelling without asking whether it is the one that code reads, or the
    one that an export takes."""
    folder = vault / parent
    if (folder / right).is_dir():
        shutil.rmtree(folder / right)  # the shipped vault keeps pages in the declared folder
    (folder / right).mkdir(parents=True)
    _page(folder / other / "a.md")
    _page(folder / other / "b.md")

    done = _merge(vault)

    [split] = done["preview"]["splits"]
    assert (split["canonical"], done["preview"]["folders"]) == (right, [f"{parent}/{other}"])
    assert (done["outcome"], done["moved_count"], done["removed_folders"]) == ("committed", 2, [f"{parent}/{other}"])
    assert sorted(path.name for path in (folder / right).iterdir()) == ["a.md", "b.md"]
    assert not (folder / other).exists()
    assert _merge(vault)["outcome"] == "unchanged"


#: Splits of a folder under Notes: how many pages each spelling holds, and the right one.
SPLITS = {
    "declared": ({"Insights": 1, "INSIGHTS": 3}, "Insights"),
    "composed": ({COMPOSED: 1, DECOMPOSED: 3}, COMPOSED),
    "look-alikes": ({"Garden Beds": 3, "garden-beds": 1}, "Garden Beds"),
    "fuller": ({"garden": 3, "Garden": 1}, "garden"),
}


def askable(names) -> list[str]:
    """Every way that a person can write the name of a split: its spellings, in other letters, separators and forms."""
    joined = {name.replace("-", " ") for name in names}
    return sorted({
        unicodedata.normalize(form, written.replace(" ", separator))
        for name in joined for written in (name, name.lower(), name.upper(), name.title(), name.swapcase())
        for separator in (" ", "-", "_", "") for form in ("NFC", "NFD")
    } | set(names))


@pytest.mark.parametrize("split", SPLITS)
def test_every_spelling_of_a_split_lands_in_the_folder_that_the_merge_keeps(vault: Path, split: str) -> None:
    """Defect: a spelling that the split did not hold went to the first of its folders in sorted order."""
    from evermatter import path_variants

    folders, right = SPLITS[split]
    notes = vault / "Knowledge Base" / "Notes"
    shutil.rmtree(notes / right, ignore_errors=True)  # the shipped vault keeps pages in the declared folder
    for name, count in folders.items():
        for number in range(count):
            _page(notes / name / f"{name}-{number}.md")

    [row] = path_variants.preview(vault)["splits"]
    landed = {
        asked: (
            vault_module.respell_new_path(vault, f"Knowledge Base/Notes/{asked}/new.md"),
            vault_module.respell_new_path(vault, f"Knowledge Base/Notes/{asked}", leaf_is_folder=True),
        )
        for asked in askable(folders)
    }

    assert row["canonical"] == right
    assert landed == {asked: (f"Knowledge Base/Notes/{right}/new.md", f"Knowledge Base/Notes/{right}") for asked in landed}


def test_a_merge_says_which_split_remains_and_what_a_person_does_about_it(vault: Path) -> None:
    """Defect: the apply said that it was done while a split that no merge ends still blocked the export."""
    kb = vault / "Knowledge Base"
    (kb / "Records").mkdir(exist_ok=True)
    _page(kb / "records" / "a.md")
    _page(kb / "Notes" / "Garden" / "a.md")
    _page(kb / "Notes" / "Garden" / "b.md")
    _page(kb / "Notes" / "garden" / "c.md")

    done = _merge(vault)

    assert (done["outcome"], done["moved_count"], done["skipped_count"]) == ("partial", 1, 0)
    [left] = done["remaining_splits"]
    assert (left["parent"], sorted(left["spellings"])) == ("Knowledge Base", ["Records", "records"])
    assert "rename one by hand" in left["reason"] and done["remaining_split_count"] == 1
    assert done["next"] == {"tool": "maintain_memory", "args": {"mode": "path-variants"}}

    (kb / "records" / "a.md").rename(kb / "Records" / "a.md")
    (kb / "records").rmdir()
    _page(kb / "Notes" / "garden" / "d.md")
    after = _merge(vault)
    assert (after["outcome"], after["remaining_splits"], "next" in after) == ("committed", [], False)


def test_an_empty_twin_that_is_not_the_right_spelling_goes(vault: Path) -> None:
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    (notes / "garden" / "old").mkdir(parents=True)

    done = _merge(vault)

    assert (done["preview"]["split_count"], done["preview"]["move_count"]) == (0, 0)
    assert "Knowledge Base/Notes/garden" in done["removed_folders"] and not (notes / "garden").exists()
    assert (notes / "Garden" / "a.md").is_file()


def test_an_empty_twin_at_the_top_that_nothing_declares_is_named_and_kept(vault: Path) -> None:
    """Code reads the undeclared folders of the managed root by exact spelling, so no rule says which one is right."""
    kb = vault / "Knowledge Base"
    (kb / "Records").mkdir(exist_ok=True)
    _page(kb / "records" / "a.md")

    done = _merge(vault)

    [split] = done["preview"]["splits"]
    assert split["mergeable"] is False and "by hand" in split["reason"]
    assert {row["name"] for row in split["variants"]} == {"Records", "records"}
    assert done["outcome"] == "unchanged"
    assert (kb / "Records").is_dir() and (kb / "records" / "a.md").is_file()


def test_a_link_beside_a_folder_is_no_empty_twin(vault: Path) -> None:
    """Defect: every preview listed a link to an empty folder for removal, and the apply kept it with a false reason."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    (notes / "Shed").mkdir()
    (notes / "garden").symlink_to(notes / "Shed", target_is_directory=True)

    done = _merge(vault)

    assert (done["preview"]["folders"], done["kept_folders"]) == ([], [])
    assert (notes / "garden").is_symlink()


@pytest.mark.parametrize("beside", ["nothing", "a picture"])
def test_a_folder_that_holds_a_link_stays_and_the_merge_says_why(vault: Path, beside: str) -> None:
    """Defect: the removal met the link and reported a file that had appeared, though none had."""
    notes = vault / "Knowledge Base" / "Notes"
    _page(notes / "Garden" / "a.md")
    _page(notes / "Garden" / "b.md")
    (notes / "Shed").mkdir()
    (notes / "garden").mkdir()
    (notes / "garden" / "beds").symlink_to(notes / "Shed", target_is_directory=True)
    if beside == "a picture":
        (notes / "garden" / "seed.bin").write_bytes(b"seed")

    done = _merge(vault)

    assert (notes / "garden" / "beds").is_symlink()
    assert (done["removed_folders"], done["preview"]["folders"]) == (
        [], [] if beside == "nothing" else ["Knowledge Base/Notes/garden"]
    )
    assert [row["reason"] for row in done["kept_folders"]] == (
        [] if beside == "nothing" else ["a link is under it; remove the folder by hand"]
    )
    assert (notes / "Garden" / "seed.bin").is_file() is (beside == "a picture")
