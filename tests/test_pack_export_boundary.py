"""The mutation boundary around the export of a pack: the leaf takes it, not the dispatcher."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import commands, save_route, writer_lease
from evermatter.domain_packs import disable, export, operations
from evermatter.governance.principal import owner_principal, request_scope

SKILL = "Knowledge Base/Skills/tide-tables/SKILL.md"
EXPORT = {"action": "export", "pack": "tide-tables", "selection": {
    "version": "1.0.0", "title": "Tide tables", "description": "Keeps the invented tide tables.", "skills": [SKILL]}}


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with request_scope(owner_principal(surface="mcp")):
        yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def manager(vault: Path) -> writer_lease.LeaseManager:
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=vault.parent / "writer-state"))


@pytest.fixture
def seen(vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Where the call was, and whether it held the boundary there."""
    noted: list[tuple[str, bool]] = []

    def watched(where: str, call: Any) -> Any:
        def noting(*given: Any, **named: Any) -> Any:
            noted.append((where, manager._mutation_coordinator_for(vault).current_thread_holds_boundary()))
            return call(*given, **named)

        return noting

    monkeypatch.setattr(save_route, "run", watched("start", save_route.run))
    monkeypatch.setattr(export, "export", watched("export", export.export))
    monkeypatch.setattr(disable, "disable", watched(
        "disable", lambda *_given: {"status": "disabled", "outcome": "Disabled."}))
    return noted


def _call(manager: writer_lease.LeaseManager, vault: Path, arguments: dict[str, Any]) -> Any:
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    return manager.invoke(command, (vault,), dict(arguments), idempotency_key="one", read_only=False)


@pytest.mark.parametrize("wide", [False, True])
def test_an_export_starts_with_the_boundary_free_and_is_written_under_it(
    vault: Path, manager: writer_lease.LeaseManager, seen: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch,
    wide: bool,
) -> None:
    if wide:
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    page = vault / SKILL
    page.parent.mkdir(parents=True)
    page.write_text(
        "---\nname: tide-tables\ndescription: Use when a tide table is kept.\n---\n\n# Tide tables\n\n1. Read the table.\n",
        encoding="utf-8")
    # The invented vault names no owner, so an export lists what it could not check, and writes once that is accepted.
    asked = operations.run(vault, "export", pack=EXPORT["pack"], selection=EXPORT["selection"])
    assert asked["status"] == "needs_acceptance" and asked["listed"]
    seen.clear()
    _call(manager, vault, {**EXPORT, "accept": [item["id"] for item in asked["listed"]]})
    assert seen == [("start", wide), ("export", True)]
    assert (vault / "Knowledge Base/_Packs/exports/tide-tables-1.0.0.zip").is_file()


def test_another_action_still_starts_under_the_boundary(
    vault: Path, manager: writer_lease.LeaseManager, seen: list[tuple[str, bool]],
) -> None:
    _call(manager, vault, {"action": "disable", "pack": "tide-tables"})
    assert [each for each in seen if each[0] == "disable"] == [("disable", True)]
