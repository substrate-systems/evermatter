"""A save that replaces a whole registry refuses when the saved file does not load, and leaves its bytes."""

from __future__ import annotations

import hashlib
import importlib
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    activation_conventions,
    context_roles,
    entity_types,
    project_keys,
    relation_registry,
    semantic_language_registry,
    traversal_profiles,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope
from evermatter.vocabulary import registry as vocabulary_registry


@pytest.fixture(autouse=True)
def owner_library_scope() -> Iterator[None]:
    with library_scope():
        yield


def _entities(root: Path):
    return entity_types.save_registry(
        root, entity_types.empty_proposal(), observed_ids=(),
        expected_hash=vocabulary_registry.load(entity_types.SPEC, root).content_hash,
    )


def _relations(root: Path):
    return relation_registry.save_registry(
        root, relation_registry.empty_proposal(), expected_hash=relation_registry.load_registry(root).extension_hash,
    )


def _language(root: Path):
    return semantic_language_registry.save_registry(
        root, semantic_language_registry.empty_proposal(),
        expected_hash=semantic_language_registry.load_registry(root).content_hash,
    )


def _roles(root: Path, **restore):
    return context_roles.save_roles(
        root, {"schema_version": 1, "roles": {}}, expected_hash=context_roles.load_roles(root).roles_hash, **restore,
    )


def _conventions(root: Path, **restore):
    return activation_conventions.save_conventions(
        root, {"schema_version": 1}, expected_hash=activation_conventions.load_conventions(root).content_hash, **restore,
    )


def _profiles(root: Path):
    return traversal_profiles.save_profiles(
        root, {"schema_version": 1, "profiles": {}}, expected_hash=traversal_profiles.load_profiles(root).content_hash,
    )


SAVES = {
    "entity-types.yaml": _entities, "relation-registry.yaml": _relations,
    "semantic-language-registry.yaml": _language, "context-roles.yaml": _roles,
    "activation-conventions.yaml": _conventions, "traversal-profiles.yaml": _profiles,
}


def _saved(root: Path, name: str, text: str) -> Path:
    path = root / "Knowledge Base" / "_Schema" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("damage", ["schema_version: 1\nopened: 2026-02-31\n", "note: [open\n"], ids=["date", "syntax"])
@pytest.mark.parametrize("name", SAVES)
def test_a_whole_registry_save_refuses_over_a_file_that_does_not_load(tmp_path: Path, name: str, damage: str) -> None:
    path = _saved(tmp_path, name, damage)

    with pytest.raises(vocabulary_registry.RegistryError, match=f"{name} cannot be read.*Correct the file") as refused:
        SAVES[name](tmp_path)

    assert "2026" not in str(refused.value) and "[open" not in str(refused.value)
    assert path.read_text(encoding="utf-8") == damage


@pytest.mark.parametrize("save", [_roles, _conventions])
def test_a_restore_replaces_a_file_that_does_not_load(tmp_path: Path, save) -> None:
    name = "context-roles.yaml" if save is _roles else "activation-conventions.yaml"
    path = _saved(tmp_path, name, "note: [open\n")

    save(tmp_path, rendered="schema_version: 1\n", operation="restore")

    assert path.read_text(encoding="utf-8") == "schema_version: 1\n"


def test_a_move_back_to_project_folders_refuses_without_the_project_registry(tmp_path: Path, monkeypatch) -> None:
    plan = importlib.import_module("evermatter.relayout.plan")  # the package gives this name to the function
    facts = SimpleNamespace(managed={}, outside={}, unreadable=(), unreadable_outside=())
    audit = {"link_images": {}, "inverse_edits": {}, "part_moves": {}}
    inventory = SimpleNamespace(managed=(), read_facts=lambda: facts, prior_layout_move=lambda: (None, (), audit))
    monkeypatch.setattr(plan, "open_inventory", lambda root: nullcontext(inventory))
    path = tmp_path / "_Schema" / "project-keys.yaml"
    path.parent.mkdir()
    path.with_name("vault-layout.yaml").write_text("layout: root\n", encoding="utf-8")
    path.write_text("opened: 2026-02-31\nprojects: {}\n", encoding="utf-8")
    before = path.read_bytes()

    with pytest.raises(OpError, match="project-keys.yaml cannot be read") as refused:
        plan.plan(tmp_path, "nested")

    assert refused.value.code == "RELAYOUT_PROJECT_KEYS_UNREADABLE"
    assert path.read_bytes() == before
    path.write_text("filename_style: slug\n", encoding="utf-8")
    project_keys.require_readable_registry(tmp_path)
    path.unlink()
    project_keys.require_readable_registry(tmp_path)


def test_the_hash_of_a_damaged_profile_file_is_the_hash_of_its_bytes(tmp_path: Path) -> None:
    """The refusal above comes from the damage, not from a stale hash."""
    _saved(tmp_path, "traversal-profiles.yaml", "note: [open\n")
    assert traversal_profiles.load_profiles(tmp_path).content_hash == hashlib.sha256(b"note: [open\n").hexdigest()


def test_the_refusal_names_a_kept_version_only_where_one_is_kept(tmp_path: Path) -> None:
    for name, save in SAVES.items():
        _saved(tmp_path, name, "note: [open\n")
        with pytest.raises(vocabulary_registry.RegistryError) as refused:
            save(tmp_path)
        assert ("restore a kept version" in str(refused.value)) == (name != "traversal-profiles.yaml"), name
