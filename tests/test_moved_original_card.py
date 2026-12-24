"""The card of a moved original names the original's new path, after every governed move and its undo."""

from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

import pytest
import test_vault_store_migration as store_migration
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401  (the store-mode vault)

from evermatter import (
    memory_refs,
    move_file,
    originals,
    path_variants,
    preserve,
    reclassify_source,
)
from evermatter import vault as vault_module
from evermatter.init import init_vault
from evermatter.vault_store import mode as vault_store_mode
from evermatter.vault_store import projector
from evermatter.vault_store import write as store_write

stored, writer, served = read_write.stored, read_write.writer, write_path.served

EVIDENCE = "Knowledge Base/Evidence"
FILES = {"markdown": ("survey.md", b"# Survey\n\nThe pier was measured.\n"), "binary": ("survey.yaml", b'pier: "measured"\n')}


@pytest.fixture(params=["file", "store"])
def root(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if request.param == "store":
        return request.getfixturevalue("served")
    vault_root = tmp_path / "file-vault"
    init_vault(vault_root)
    return vault_root


@pytest.fixture(params=sorted(FILES))
def original(request: pytest.FixtureRequest, root: Path) -> str:
    """One kept original in `Evidence/Harbour/reviews/`, beside the card that names it."""
    name, data = FILES[request.param]
    kept = preserve.preserve_stream(root, scope="Harbour", category="reviews", filename=name, stream=io.BytesIO(data))
    memory_refs.ReferenceIndex(root).rebuild_all()
    return kept.path


def _named(root: Path, original: str) -> set[str]:
    """Every path that the card beside `original` names its original by."""
    raw = vault_module.served_page_bytes(root, originals.sidecar_key(original))
    assert raw is not None, original
    fields = vault_module.parse_frontmatter(raw.decode(), strict=True)[0]
    named = {fields["governance_companion"]["artifact_path"]}
    return named | {fields[key] for key in originals.SCALAR_POINTERS if key in fields}


def _held(root: Path, rel: str) -> bool:
    return (root / rel).is_file() or (rel.endswith(".md") and vault_module.served_page_bytes(root, rel) is not None)


@pytest.mark.parametrize("half", ["original", "card"])
@pytest.mark.parametrize("folder", ["Harbour/archive", "Harbour/Reviews"])
def test_a_move_and_its_undo_rewrite_the_card(root: Path, original: str, half: str, folder: str) -> None:
    destination = f"{EVIDENCE}/{folder}/{original.rsplit('/', 1)[1]}"

    def ends(old: str, new: str) -> dict[str, str]:
        name = originals.sidecar_key if half == "card" else str
        return {"old_path": name(old), "new_path": name(new)}

    if folder == "Harbour/Reviews":
        # One file cannot respell the folder that it shares: the move says so and changes nothing.
        with pytest.raises(move_file.MoveFileError) as refused:
            move_file.move_file(root, **ends(original, destination))
        assert refused.value.code == "PATH_VARIANT_EXISTS"
        assert _named(root, original) == {original}
        return
    move_file.move_file(root, **ends(original, destination))
    assert _held(root, destination)
    assert _named(root, destination) == {destination}
    move_file.move_file(root, **ends(destination, original), undo_lineage=True)
    assert _named(root, original) == {original}


def test_a_rename_in_letter_case_and_its_undo_rewrite_the_card(root: Path, original: str) -> None:
    folder, name = original.rsplit("/", 1)
    renamed = f"{folder}/{name.capitalize()}"
    move_file.move_file(root, old_path=original, new_path=renamed)
    assert _named(root, renamed) == {renamed}
    move_file.move_file(root, old_path=renamed, new_path=original, undo_lineage=True)
    assert _named(root, original) == {original}


def _filed(original: str, data: bytes) -> dict[str, bytes]:
    """A kept original and the card beside it that names it, as an earlier release filed them."""
    digest = hashlib.sha256(data).hexdigest()
    return {original: data, originals.sidecar_key(original): (
        f"---\ntype: source\nsource_type: other\nexomem_id: {memory_refs.new_id()}\ntitle: Pier survey\n"
        f"evidence_file: {original}\nbinary_sha256: {digest}\nbinary_size: {len(data)}\n"
        f"original_filename: {original.rsplit('/', 1)[1]}\n"
        "governance_companion:\n  version: 1\n  state: classified\n  artifact_class: binary\n"
        f"  artifact_path: {original}\n  artifact_sha256: {digest}\n  artifact_size: {len(data)}\n"
        "  semantics:\n    projects: []\n    tags: []\n    types: []\n    classes: []\n---\n\n# Pier survey\n"
    ).encode()}


def _lay_out(vault_root: Path, files: dict[str, bytes]) -> None:
    for path, data in files.items():
        (vault_root / path).parent.mkdir(parents=True, exist_ok=True)
        (vault_root / path).write_bytes(data)


@pytest.fixture(params=["file", "store"])
def laid_out(request: pytest.FixtureRequest, tmp_path: Path):
    """Lay out files first and then open the vault in the mode under test."""

    def open_with(files: dict[str, bytes]) -> Path:
        if request.param == "store":
            vault_root = request.getfixturevalue("vault")
        else:
            vault_root = tmp_path / "file-vault"
            init_vault(vault_root)
        _lay_out(vault_root, files)
        if request.param == "store":
            store_migration.build_indexes(vault_root)
            return request.getfixturevalue("served")
        memory_refs.ReferenceIndex(vault_root).rebuild_all()
        return vault_root

    return open_with


@pytest.mark.parametrize("kind", sorted(FILES))
def test_a_relocation_and_its_undo_rewrite_the_card(laid_out, request: pytest.FixtureRequest, kind: str) -> None:
    name, data = FILES[kind]
    original = f"Knowledge Base/Sources/Other/{name}"
    root = laid_out(_filed(original, data))

    relocated = reclassify_source.reclassify(
        root, path=originals.sidecar_key(original), source_kind="research-report", reason="It is a report.")

    moved = original.replace("/Other/", f"/{relocated.new_path.split('/')[2]}/")
    assert moved != original and originals.sidecar_key(moved) == relocated.new_path
    assert _held(root, moved) and _named(root, moved) == {moved}
    if vault_store_mode.store_mode_active(root):
        # The running service takes the files away from their old place before a person looks again.
        store_writer = request.getfixturevalue("writer")
        projector.Projector(root, run=lambda work: work(store_writer)).run_pass()
    reclassify_source.revert(root, path=relocated.new_path, reason="It was filed well before.")
    assert _held(root, original) and _named(root, original) == {original}


@pytest.mark.parametrize("kind", sorted(FILES))
def test_a_folder_that_joins_its_other_spelling_rewrites_the_card(
    laid_out, request: pytest.FixtureRequest, tmp_path: Path, kind: str
) -> None:
    (tmp_path / "CASE").mkdir()
    if (tmp_path / "case").exists() or sys.platform != "linux":
        pytest.skip("this volume folds case, so it holds one of the two spellings")
    name, data = FILES[kind]
    original = f"{EVIDENCE}/harbour/{name}"
    split = _filed(original, data)
    root = laid_out({f"{EVIDENCE}/Harbour/chart-{number}.md": b"# Chart\n" for number in range(3)})
    # A migration refuses a split, so one that a store holds came with a later commit.
    _lay_out(root, split)
    if vault_store_mode.store_mode_active(root):
        store_write.commit(request.getfixturevalue("writer"), store_write.StoreChange(
            store_write.Origin.OUTSIDE_EDITOR, "a split that came from outside",
            puts=tuple(store_write.PagePut(path, body) for path, body in split.items() if path.endswith(".md")),
            binaries=tuple(
                store_write.BinaryRecord(path, hashlib.sha256(body).hexdigest(), len(body))
                for path, body in split.items() if not path.endswith(".md")),
        ))

    plan = path_variants.preview(root)
    joining = path_variants.apply(root, plan_id=plan["plan_id"], why="One harbour folder.")
    assert (joining["moved_count"], joining["skipped"]) == (1, []), joining

    joined = original.replace("/harbour/", "/Harbour/")
    assert _held(root, joined) and _named(root, joined) == {joined}
