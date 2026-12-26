"""The mutation boundary around a save of one registry: the leaf takes it, not the dispatcher."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    commands,
    context_roles,
    document_forms,
    project_binding,
    project_keys,
    promotions,
    registry_history,
    save_door,
    save_route,
    vault,
    writer_lease,
)
from evermatter.collection_store import preview
from evermatter.governance.principal import library_scope
from evermatter.vocabulary import registry

SPEC = document_forms.SPEC
WHY = "An invented form."


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with library_scope():
        yield


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "vault"
    (made / "Knowledge Base").mkdir(parents=True)
    return made


@pytest.fixture
def manager(tmp_path: Path) -> writer_lease.LeaseManager:
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "writer-state"))


@pytest.fixture
def held(root: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Whether the thread holds the boundary where a save starts, which the native save core asks, and at each batch."""
    seen: list[tuple[str, bool]] = []
    run, write = save_route.run, vault.batch_atomic_write

    def note(where: str) -> None:
        seen.append((where, manager._mutation_coordinator_for(root).current_thread_holds_boundary()))

    def started(*given: Any, **named: Any) -> Any:
        note("start")
        return run(*given, **named)

    def written(*given: Any, **named: Any) -> Any:
        note("batch")
        return write(*given, **named)

    monkeypatch.setattr(save_route, "run", started)
    monkeypatch.setattr(vault, "batch_atomic_write", written)
    return seen


def _call(manager: writer_lease.LeaseManager, root: Path, key: str, **arguments: Any) -> Any:
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "schema_memory")
    return manager.invoke(command, (root,), arguments, idempotency_key=key, read_only=False)


def _save(manager: writer_lease.LeaseManager, root: Path, key: str) -> Any:
    return _call(manager, root, f"save-{key}", subject=SPEC.name, operation="save", why=WHY,
                 proposal={"upsert": {key: {"label": "An invented label"}}},
                 expected_hash=registry.load(SPEC, root).content_hash)


@pytest.mark.parametrize("wide", [False, True])
def test_a_save_and_a_restore_start_with_the_boundary_free_and_commit_under_it(
    root: Path, manager: writer_lease.LeaseManager, held: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    _save(manager, root, "tide-table")
    assert "tide-table" in registry.load(SPEC, root).entries
    _call(manager, root, "back", subject=SPEC.name, operation="restore", why=WHY,
          version=registry_history.versions(root, stem=SPEC.stem)[0]["version"],
          expected_hash=registry.load(SPEC, root).content_hash)
    assert "tide-table" not in registry.load(SPEC, root).entries
    assert [is_held for where, is_held in held if where == "start"] == [wide, wide]
    batches = [is_held for where, is_held in held if where == "batch"]
    assert len(batches) >= 2 and all(batches)


@pytest.mark.parametrize("wide", [False, True])
def test_a_binding_starts_with_the_boundary_free_and_commits_under_it(
    root: Path, manager: writer_lease.LeaseManager, held: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    monkeypatch.setattr(project_binding, "batch_atomic_write", lambda *given, **named: vault.batch_atomic_write(*given, **named))
    listed = root / project_keys.registry_relpath(root)
    listed.parent.mkdir(parents=True)
    listed.write_text("projects:\n  atlas:\n    folder: Atlas\n", encoding="utf-8")
    target = "example.org/tools/lantern"
    _call(manager, root, "bind", operation="bind-project", project="atlas", target=target)
    assert target in listed.read_text(encoding="utf-8")
    _call(manager, root, "unbind", operation="unbind-project", target=target)
    assert target not in listed.read_text(encoding="utf-8")
    assert held == [("start", wide), ("batch", True)] * 2


def test_a_save_reads_the_registry_again_once_it_holds_the_boundary(
    root: Path, manager: writer_lease.LeaseManager, held: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another writer commits between the start of a save and its boundary. The save must not write over it."""
    overlay, run = SPEC.overlay(root), save_route.run
    other = "schema_version: 1\nentries:\n  net-plan:\n    label: Net plan\n"

    def overtaken(*given: Any, **named: Any) -> Any:
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text(other, encoding="utf-8")
        registry.invalidate(root, path=overlay)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    with pytest.raises(registry.RegistryError, match="STALE_REGISTRY"):
        _save(manager, root, "tide-table")
    assert overlay.read_text(encoding="utf-8") == other
    assert held == [("start", False)]


def test_a_save_that_takes_no_boundary_itself_keeps_the_dispatchers(
    root: Path, manager: writer_lease.LeaseManager, held: list[tuple[str, bool]],
) -> None:
    _call(manager, root, "roles", subject="context-roles", operation="save-roles", why="An invented cue.",
          proposal={"schema_version": 1, "roles": {"constraints": {"add_cues": ["ceiling"]}}},
          expected_hash=context_roles.load_roles(root).roles_hash)
    assert held[0] == ("start", True)
    assert all(is_held for _where, is_held in held)


def test_a_busy_boundary_after_a_save_of_the_engine_loses_no_record_of_a_new_key(
    root: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new form would never be asked about again, because the engine's save left the record to a step that another
    writer held up. The old versions can wait: every later save removes them."""
    def busy(*_given: Any, **_named: Any) -> Any:
        raise RuntimeError("another writer holds the boundary")

    recorded: list[tuple[Any, ...]] = []
    monkeypatch.setattr(promotions, "record_registry", lambda _root, spec, added, rendered, *, version: recorded.append(
        (spec.name, added, rendered, version)))
    monkeypatch.setattr(preview, "bound_writer", lambda _root: object())
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)
    monkeypatch.setattr(manager, "mutation_guard", busy)
    save_door._follow_registry(root, {"name": SPEC.name, "added": ["tide-table"], "rendered": "entries: {}\n", "version": "v1"})
    assert recorded == [(SPEC.name, ("tide-table",), "entries: {}\n", "v1")]
