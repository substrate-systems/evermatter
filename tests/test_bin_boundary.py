"""The mutation boundary around a delete and a recovery: the leaf takes it, not the dispatcher, and asks everything under it."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import commands, delete_file, recover_from_trash, save_route, writer_lease
from evermatter.governance.principal import library_scope

FOLDER = "Shed papers"
TEXT = "# Example rope list\n\nThree ropes hang in the invented shed.\n"


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with library_scope():
        yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def manager(vault: Path) -> writer_lease.LeaseManager:
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=vault.parent / "writer-state"))


def _call(manager: writer_lease.LeaseManager, vault: Path, key: str, **arguments: Any) -> Any:
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "manage_memory_file")
    return manager.invoke(command, (vault,), arguments, idempotency_key=key, read_only=False)


def _paper(manager: writer_lease.LeaseManager, vault: Path, name: str, text: str = TEXT) -> str:
    made = _call(manager, vault, f"create {name}", operation="create", path=f"{FOLDER}/{name}.md", content=text, parents=True)
    return made["path"]


def _entries(vault: Path) -> list[str]:
    return sorted(path.relative_to(vault).as_posix() for path in vault.rglob("_trash/*/*.md"))


@pytest.mark.parametrize("wide", [False, True])
def test_a_delete_and_a_recovery_start_with_the_boundary_free_and_are_made_under_it(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    """Catches a call that the core is never asked for because the dispatcher holds the boundary, and a check outside it."""
    path = _paper(manager, vault, "Example rope list")
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    seen: list[tuple[str, bool]] = []

    def watched(where: str, call: Any) -> Any:
        def noted(*given: Any, **named: Any) -> Any:
            seen.append((where, manager._mutation_coordinator_for(vault).current_thread_holds_boundary()))
            return call(*given, **named)

        return noted

    monkeypatch.setattr(save_route, "run", watched("start", save_route.run))
    monkeypatch.setattr(delete_file, "delete_file", watched("delete", delete_file.delete_file))
    monkeypatch.setattr(recover_from_trash, "recover_from_trash", watched("recover", recover_from_trash.recover_from_trash))
    _call(manager, vault, "one", operation="delete", path=path, confirm=True)
    [entry] = _entries(vault)
    _call(manager, vault, "two", operation="recover", trash_path=entry)
    assert seen == [("start", wide), ("delete", True), ("start", wide), ("recover", True)]
    assert (vault / path).read_text(encoding="utf-8") == TEXT
    assert _entries(vault) == []


def test_a_delete_that_a_new_link_overtook_is_refused_and_moves_nothing(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other call commits between the start of the first and its boundary. Its link must not break in silence."""
    path = _paper(manager, vault, "Example rope list")
    run, errors = save_route.run, []

    def other() -> None:
        try:
            with library_scope():
                _paper(manager, vault, "Example shed plan", "# Example shed plan\n\nSee [[Example rope list]].\n")
        except Exception as error:  # noqa: BLE001 - the assertion below shows it
            errors.append(error)

    def overtaken(*given: Any, **named: Any) -> Any:
        monkeypatch.setattr(save_route, "run", run)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(60)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    with pytest.raises(ValueError, match="INBOUND_LINKS"):
        _call(manager, vault, "first", operation="delete", path=path, confirm=True)
    assert errors == []
    assert (vault / path).read_text(encoding="utf-8") == TEXT
    assert _entries(vault) == []
