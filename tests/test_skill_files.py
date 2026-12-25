"""A skill's folder files reach an agent as the caller may read them, in a file-mode and a store-mode vault."""

from __future__ import annotations

from pathlib import Path

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import prepare_vault
from _vault_backend import vault_backend as vault_backend
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import commands, list_directory, reserved_paths, skill_block, skill_files
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

FOLDER = "Knowledge Base/Skills/plan-a-trip"
SKILL = f"{FOLDER}/SKILL.md"
CHECKLIST = f"{FOLDER}/references/checklist.md"
SCRIPT = f"{FOLDER}/scripts/book.py"
SECRET = f"{FOLDER}/references/private.md"


def _put(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill_folder(vault: Path, *, extra: tuple[str, ...] = ()) -> None:
    _put(vault, SKILL, "---\nname: plan-a-trip\ndescription: Use when planning a trip.\n---\n\n# Plan a trip\n\n1. Check [[references/checklist]].\n")
    _put(vault, CHECKLIST, "# Checklist\n\n- passport\n")
    _put(vault, SCRIPT, "print('book')\n")
    for rel in extra:
        _put(vault, rel, "# Extra\n")
    prepare_vault(vault)


def _files(vault: Path, caller=None, **options) -> skill_files.FolderFiles:
    with principal.request_scope(caller or principal.owner_principal(surface="library")):
        return skill_files.list_files(vault, SKILL, **options)


def test_a_skills_folder_files_are_listed_by_relative_path_with_a_ref_that_opens(vault: Path) -> None:
    _skill_folder(vault)

    listed = _files(vault)

    assert [(file.path, file.ref) for file in listed.files] == [
        ("references/checklist.md", CHECKLIST), ("scripts/book.py", SCRIPT),
    ]
    assert (listed.omitted, listed.exact) == (0, True)
    read_memory = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    with principal.request_scope(principal.owner_principal(surface="library")):
        opened = invoke_command(read_memory, vault, path=listed.files[0].ref)
    assert "passport" in str(opened)


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_skill_read_carries_its_files_and_a_folder_with_none_carries_no_field(vault: Path) -> None:
    _skill_folder(vault)
    _put(vault, "Knowledge Base/Skills/lone/SKILL.md", "---\nname: lone\ndescription: Use alone.\n---\n\n# Lone\n")

    with principal.request_scope(principal.owner_principal(surface="library")):
        with_files = skill_block.for_page(vault, SKILL, {"name": "plan-a-trip", "description": "d"}, "body")
        without = skill_block.for_page(vault, "Knowledge Base/Skills/lone/SKILL.md", {"name": "lone", "description": "d"}, "body")

    assert [file["path"] for file in with_files["files"]] == ["references/checklist.md", "scripts/book.py"]
    assert not {"files", "files_omitted"} & without.keys()


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_file_egress_withholds_is_neither_listed_nor_counted(vault: Path) -> None:
    _skill_folder(vault, extra=(SECRET,))
    _withhold(vault, SECRET, ceiling=0)

    outside = _files(vault, _external(), limit=1)
    owner = _files(vault)

    assert [file.path for file in outside.files] == ["references/checklist.md"]
    assert outside.omitted == 1
    assert SECRET in [file.ref for file in owner.files]


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_folder_that_changes_while_it_is_listed_says_so_and_is_no_folder_without_files(vault: Path, monkeypatch) -> None:
    """Catches a skill that seems to have no files because a file moved during the listing. A folder that is withheld
    from the caller still reads as one without files, so the mark tells nobody of it."""
    def changed(*_args, **_options):
        raise reserved_paths.ReservedPathLeafError("IDENTITY_CHANGED")

    _skill_folder(vault)
    folder = SKILL.rpartition("/")[0]
    assert _files(vault).files
    with monkeypatch.context() as moving:
        moving.setattr(reserved_paths, "list_generic_tree", changed)
        with pytest.raises(skill_files.FolderUnread):
            _files(vault)
        with (principal.request_scope(principal.owner_principal(surface="library")),
              pytest.raises(list_directory.ListDirectoryError) as told):
            list_directory.list_directory(vault, path=folder, recursive=True)
    assert told.value.as_dict() == {"code": "NOT_FOUND", "reason": f"path does not exist: {folder}"}
    _withhold(vault, SKILL, CHECKLIST, SCRIPT, ceiling=0)
    assert _files(vault, _external()).files == ()


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_long_folder_lists_the_first_files_in_path_order_and_counts_the_rest(vault: Path) -> None:
    _skill_folder(vault, extra=tuple(f"{FOLDER}/references/ref-{n:03}.md" for n in range(skill_files.BLOCK_FILES + 3)))

    listed = _files(vault)

    paths = [file.path for file in listed.files]
    assert len(paths) == skill_files.BLOCK_FILES
    assert paths == sorted(paths, key=lambda path: (path.lower(), path))
    assert listed.omitted == 5


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_skill_inside_the_folder_keeps_its_files_to_itself(vault: Path) -> None:
    """A nested skill is its own skill: listing its references under the outer one offers files the outer body never names."""
    _skill_folder(vault, extra=(f"{FOLDER}/visas/references/forms.md",))
    _put(vault, f"{FOLDER}/visas/SKILL.md", "---\nname: visas\ndescription: Use when a trip needs a visa.\n---\n\n# Visas\n")

    listed = _files(vault)

    assert [file.path for file in listed.files] == ["references/checklist.md", "scripts/book.py"]
    assert (listed.omitted, listed.exact) == (0, True)


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_file_read_page_cannot_open_is_marked_binary_with_no_ref(vault: Path) -> None:
    _skill_folder(vault)
    image = vault / FOLDER / "assets/map.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4)

    with principal.request_scope(principal.owner_principal(surface="library")):
        block = skill_block.for_page(vault, SKILL, {"name": "plan-a-trip", "description": "d"}, "body")

    assert block["files"] == [
        {"path": "assets/map.png", "binary": True, "size": image.stat().st_size},
        {"path": "references/checklist.md", "ref": CHECKLIST, "size": (vault / CHECKLIST).stat().st_size},
        {"path": "scripts/book.py", "ref": SCRIPT, "size": (vault / SCRIPT).stat().st_size},
    ]
