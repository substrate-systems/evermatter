"""A new memory starts with one plan list."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from evermatter import cell_init, init, layout, planning, structured_collections
from evermatter.kbdir import managed_root


def _lists(root: Path) -> list[str]:
    layout.bind(root)
    held = managed_root(root)
    return sorted(path.relative_to(held).as_posix() for path in held.rglob("_collection.md"))


def _identity(root: Path) -> str:
    layout.bind(root)
    text = (managed_root(root) / "Planning/Inbox/_collection.md").read_text(encoding="utf-8")
    return next(line for line in text.splitlines() if line.startswith("evermatter_id: "))


def _promise(root: Path) -> dict:
    layout.bind(root)
    manifest = (managed_root(root) / "Planning/Inbox/_collection.md").relative_to(root).as_posix()
    return planning.add(
        root, manifest, item={"title": "Send the slides", "commitment": "committed", "window_end": "2026-03-06"},
        why="The person promised it.",
    )


def test_a_new_memory_takes_a_first_promise_with_one_add(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    report = init.init_vault(root)

    assert _lists(root) == ["Planning/Inbox/_collection.md"]
    assert any(path.endswith("Planning/Inbox/_collection.md") for path in report["created"])
    receipt = _promise(root)
    assert receipt["operation"] == "add" and not receipt.get("warnings")


def test_a_new_cloud_memory_has_the_list_and_a_second_start_adds_none(tmp_path: Path) -> None:
    root = tmp_path / "cell"
    assert cell_init.run_cell_init(root).vault_created
    assert _lists(root) == ["Planning/Inbox/_collection.md"]
    _promise(root)

    shutil.rmtree(managed_root(root) / "Planning")
    assert not cell_init.run_cell_init(root).vault_created
    assert _lists(root) == []


def test_two_new_memories_have_lists_of_their_own(tmp_path: Path) -> None:
    for name in ("one", "two"):
        init.init_vault(tmp_path / name)
    assert _identity(tmp_path / "one") != _identity(tmp_path / "two")


def test_a_removed_list_does_not_come_back(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    init.init_vault(root)
    shutil.rmtree(managed_root(root) / "Planning")
    init.init_vault(root, force=True)
    assert _lists(root) == []


def test_a_write_that_breaks_off_leaves_no_half_a_list(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "memory"
    whole = Path.write_text

    def cut(self: Path, data: str, *args, **kwargs):
        if self.name.startswith("_collection.md"):
            whole(self, data[: len(data) // 2], *args, **kwargs)
            raise OSError("no space")
        return whole(self, data, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", cut)
        with pytest.raises(OSError, match="no space"):
            init.init_vault(root)
    assert _lists(root) == []

    init.init_vault(root, force=True)
    layout.bind(root)
    example = structured_collections.manifest_authoring_contract()["examples"]["planning_work"]["manifest_text"]
    path = (managed_root(root) / "Planning/Inbox/_collection.md").relative_to(root).as_posix()
    text, _ = structured_collections.assign_missing_id(example)
    planning.create_collection(root, path, text, why="The person makes the list that the first init could not.")
    assert _lists(root) == ["Planning/Inbox/_collection.md"]


def test_a_second_setup_at_the_same_time_leaves_the_list_and_its_plan(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    init.init_vault(root)
    _promise(root)
    before = _identity(root)

    assert planning.write_first_collection(root) is None
    assert _identity(root) == before
    assert len(list((managed_root(root) / "Planning/Inbox").rglob("*.md"))) == 2


def test_the_list_appears_only_with_its_items_folder(tmp_path: Path, monkeypatch) -> None:
    """Catches a setup that stops before the items folder and leaves a list that refuses every plan."""
    root = tmp_path / "memory"
    seen, real = [], Path.replace

    def told(self: Path, target):
        if self.name == "_collection.md.partial":
            seen.append([entry.name for entry in self.parent.iterdir() if entry.is_dir()])
        return real(self, target)

    monkeypatch.setattr(Path, "replace", told)
    init.init_vault(root)
    assert seen == [["Items"]]


def test_only_the_first_list_says_that_its_plans_are_the_owners(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    init.init_vault(root)
    layout.bind(root)
    path = managed_root(root) / "Planning/Inbox/_collection.md"
    first = structured_collections.parse_manifest_bytes(root, path.relative_to(root).as_posix(), path.read_bytes())
    example = structured_collections.manifest_authoring_contract()["examples"]["planning_work"]["manifest_text"]

    assert first.title == "Inbox"
    assert first.follow_up is not None and first.follow_up.vault_owner_default
    assert first.follow_up.vault_owner == ("me",)
    assert "vault_owner:" not in example and "vault_owner_default" not in example
