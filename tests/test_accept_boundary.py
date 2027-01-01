"""The mutation boundary around an accepted relation: the leaf takes it, not the dispatcher, and checks the suggestion under it."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from test_new_entity_boundary import manager, owner  # noqa: F401 - fixtures
from test_relation_queue_commands import _first_item, _group_hash, _offered, _seed

from evermatter import commands, edit, relation_queue, save_route, writer_lease
from evermatter.governance.principal import library_scope

BULLET = "[[Knowledge Base/Notes/Insights/birch]]"


@pytest.fixture
def asked(vault: Path) -> dict[str, Any]:
    _seed(vault)
    item = _first_item(vault)
    return {"operation": "accept-relation", "ref": item["ref"], "path": item["from"], "why": "The text says so.",
            "expected_hash": _group_hash(vault, "acorn.md"), "expected_fingerprint": item["fingerprint"],
            "requested_relation": _offered(item)}


def _accept(manager: writer_lease.LeaseManager, vault: Path, asked: dict[str, Any], key: str) -> Any:  # noqa: F811
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "connect_memory")
    return manager.invoke(command, (vault,), dict(asked), idempotency_key=key, read_only=False)


def _lines(vault: Path, relation: str) -> list[str]:
    text = (vault / "Knowledge Base/Notes/Insights/acorn.md").read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.startswith("- ") and relation in line and BULLET in line]


@pytest.mark.parametrize("wide", [False, True])
def test_an_accept_starts_with_the_boundary_free_and_checks_and_edits_under_it(
    vault: Path, manager: writer_lease.LeaseManager, asked: dict[str, Any], monkeypatch: pytest.MonkeyPatch, wide: bool,  # noqa: F811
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
    monkeypatch.setattr(relation_queue, "choose", watched("checked", relation_queue.choose))
    monkeypatch.setattr(edit, "edit", watched("made", edit.edit))
    _accept(manager, vault, asked, "one")
    assert seen == [("start", wide), ("checked", True), ("made", True)]
    assert len(_lines(vault, asked["requested_relation"])) == 1


def test_an_accept_that_another_one_overtook_writes_no_second_line(
    vault: Path, manager: writer_lease.LeaseManager, asked: dict[str, Any], monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """The other call commits between the start of the first and its boundary."""
    run, errors = save_route.run, []

    def other() -> None:
        try:
            with library_scope():
                _accept(manager, vault, asked, "other")
        except Exception as error:  # noqa: BLE001 - the assertion below shows it
            errors.append(error)

    def overtaken(*given: Any, **named: Any) -> Any:
        monkeypatch.setattr(save_route, "run", run)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(60)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    with pytest.raises(ValueError, match="REVIEW_ITEM"):
        _accept(manager, vault, asked, "first")
    assert errors == []
    assert len(_lines(vault, asked["requested_relation"])) == 1
