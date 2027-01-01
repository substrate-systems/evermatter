"""The mutation boundary around the classification of a page: the leaf takes it, not the dispatcher, and checks the page
under it."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    classify_page,
    commands,
    pointer_write,
    save_route,
    sensitivity_classes,
    writer_lease,
)
from evermatter.governance.principal import library_scope
from evermatter.vault import kb_root

PAGE = "Sources/Articles/2026-05-04-example-bench-plane.md"
TEXT = "---\ntype: source\ntitle: Example bench plane\n---\n\n# Example bench plane\n\nAn invented tool.\n"


@pytest.fixture(autouse=True)
def owner() -> Iterator[None]:
    with library_scope():
        yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def manager(vault: Path) -> writer_lease.LeaseManager:
    page = kb_root(vault) / PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(TEXT, encoding="utf-8")
    return writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=vault.parent / "writer-state"))


def _page(vault: Path) -> Path:
    return kb_root(vault) / PAGE


def _keys(vault: Path) -> list[str]:
    return list(sensitivity_classes.active_keys(vault)[:2])


def _classify(manager: writer_lease.LeaseManager, vault: Path, key: str, **given: Any) -> Any:
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "manage_memory_file")
    asked = {"operation": "classify", "path": _page(vault).relative_to(vault).as_posix(), "reason": "An invented reason"}
    return manager.invoke(command, (vault,), {**asked, **given}, idempotency_key=key, read_only=False)


@pytest.mark.parametrize("wide", [False, True])
def test_a_classification_starts_with_the_boundary_free_and_is_made_under_it(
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
    monkeypatch.setattr(classify_page, "classify", watched("made", classify_page.classify))
    _classify(manager, vault, "one", sensitivity=_keys(vault)[:1])
    assert seen == [("start", wide), ("made", True)]
    assert f"sensitivity: [{_keys(vault)[0]}]" in _page(vault).read_text(encoding="utf-8")


def test_a_call_that_another_one_overtook_sees_the_page_of_the_other(
    vault: Path, manager: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other call commits between the start of the first and its boundary. The first replaces the other's class."""
    run, errors = save_route.run, []
    one, two = _keys(vault)

    def other() -> None:
        try:
            with library_scope():
                _classify(manager, vault, "other", sensitivity=[one])
        except Exception as error:  # noqa: BLE001 - the assertion below shows it
            errors.append(error)

    def overtaken(*given: Any, **named: Any) -> Any:
        monkeypatch.setattr(save_route, "run", run)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(60)
        return run(*given, **named)

    monkeypatch.setattr(save_route, "run", overtaken)
    reply = _classify(manager, vault, "first", sensitivity=[two])
    assert errors == []
    (span,) = pointer_write.load_record(vault, reply["pointer_write"])["spans"]
    assert one in span["before"] and two in span["after"]
    assert _page(vault).read_text(encoding="utf-8").count("sensitivity:") == 1
