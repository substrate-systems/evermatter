"""The mutation boundary around a move: the leaf takes it, not the dispatcher, and looks at both of its ends under it."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import commands, move_file, save_route, writer_lease
from evermatter.governance.principal import library_scope

OLD, NEW = "Knowledge Base/Notes/Insights/Rope walk.md", "Knowledge Base/Notes/Insights/Ropes/Rope walk.md"
TEXT = "---\ntype: insight\n---\n\n# Rope walk\n\nThe walk is long.\n"


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with library_scope():
        yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def manager(vault: Path) -> writer_lease.LeaseManager:
    (vault / OLD).parent.mkdir(parents=True, exist_ok=True)
    (vault / OLD).write_text(TEXT, encoding="utf-8")
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=vault.parent / "writer-state"))


def _ask(manager: writer_lease.LeaseManager, vault: Path, key: str, **arguments: Any) -> Any:
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "manage_memory_file")
    return manager.invoke(command, (vault,), arguments, idempotency_key=key, read_only=False)


def _move(manager: writer_lease.LeaseManager, vault: Path, key: str, to: str = NEW) -> Any:
    return _ask(manager, vault, key, operation="move", old_path=OLD, new_path=to)


def _watch(
    monkeypatch: pytest.MonkeyPatch, manager: writer_lease.LeaseManager, vault: Path, *places: tuple[Any, str],
) -> list[tuple[str, bool]]:
    """Whether the thread holds the boundary at each call of these functions."""
    seen: list[tuple[str, bool]] = []

    def watched(where: str, call: Any) -> Any:
        def noted(*given: Any, **named: Any) -> Any:
            seen.append((where, manager._mutation_coordinator_for(vault).current_thread_holds_boundary()))
            return call(*given, **named)

        return noted

    for module, name in places:
        monkeypatch.setattr(module, name, watched(name, getattr(module, name)))
    return seen


@pytest.mark.parametrize("wide", [False, True])
def test_a_move_starts_with_the_boundary_free_and_is_made_under_it(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    seen = _watch(monkeypatch, manager, vault, (save_route, "run"), (commands, "_resolve_memory_identifier"),
                  (move_file, "move_file"))
    _move(manager, vault, "one")
    assert seen == [("run", wide), ("_resolve_memory_identifier", True), ("move_file", True)]
    assert (vault / NEW).is_file() and not (vault / OLD).exists()


def test_a_call_that_another_one_overtook_finds_the_page_gone(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other call commits between the start of the first and its boundary. The page must stand at one path."""
    run, errors = save_route.run, []
    elsewhere = NEW.replace("Rope walk", "Long walk")

    def other() -> None:
        try:
            with library_scope():
                _move(manager, vault, "other", elsewhere)
        except Exception as error:  # noqa: BLE001 - the assertion below shows it
            errors.append(error)

    def overtaken(*given: Any, **named: Any) -> Any:
        monkeypatch.setattr(save_route, "run", run)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(60)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    try:
        _move(manager, vault, "first")
    except ValueError as error:
        assert "NOT_FOUND" in str(error)
    assert errors == []
    standing = [page for page in vault.rglob("*.md") if "# Rope walk" in page.read_text(encoding="utf-8").splitlines()]
    assert len(standing) == 1
