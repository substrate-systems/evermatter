"""The mutation boundary around a new entity: the leaf takes it, not the dispatcher, and looks for its name under it."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import commands, link, save_route, writer_lease
from evermatter.governance.principal import library_scope

NAME = "Example Print Studio"
ENTITY = {"operation": "create-entity", "entity_type": "organization", "name": NAME,
          "summary": "An invented workshop that prints field guides."}


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with library_scope():
        yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def manager(vault: Path) -> writer_lease.LeaseManager:
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=vault.parent / "writer-state"))


def _create(manager: writer_lease.LeaseManager, vault: Path, key: str) -> Any:
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "connect_memory")
    return manager.invoke(command, (vault,), dict(ENTITY), idempotency_key=key, read_only=False)


def _pages(vault: Path) -> list[Path]:
    return [page for page in vault.rglob("*.md") if f"# {NAME}" in page.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("wide", [False, True])
def test_a_new_entity_starts_with_the_boundary_free_and_is_made_under_it(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch, wide: bool,
) -> None:
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    seen: list[tuple[str, bool]] = []

    def watched(where: str, call: Any) -> Any:
        def noted(*given: Any, **named: Any) -> Any:
            seen.append((where, manager._mutation_coordinator_for(vault).current_thread_holds_boundary()))
            return call(*given, **named)

        return noted

    monkeypatch.setattr(save_route, "run", watched("start", save_route.run))
    monkeypatch.setattr(link, "link", watched("made", link.link))
    _create(manager, vault, "one")
    assert seen == [("start", wide), ("made", True)]
    assert len(_pages(vault)) == 1


def test_a_call_that_another_one_overtook_finds_the_entity_of_the_other(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other call commits between the start of the first and its boundary. The name must have one page."""
    run, errors = save_route.run, []

    def other() -> None:
        try:
            with library_scope():
                _create(manager, vault, "other")
        except Exception as error:  # noqa: BLE001 - the assertion below shows it
            errors.append(error)

    def overtaken(*given: Any, **named: Any) -> Any:
        monkeypatch.setattr(save_route, "run", run)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(60)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    with pytest.raises(ValueError, match="ENTITY_EXISTS"):
        _create(manager, vault, "first")
    assert errors == []
    assert len(_pages(vault)) == 1
