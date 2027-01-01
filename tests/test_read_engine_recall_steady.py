"""What the frames of recalls keep from one request to the next."""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import date
from pathlib import Path

import pytest
from _vault_backend import (
    _BACKEND,
    _lease_environment,
    initialize_backend,
    prepare_vault,
    write_page,
)
from _vault_backend import coordinator_url as coordinator_url

from evermatter import (
    capabilities,
    read_engine_recall_state,
    read_engine_recall_steady,
    working_set_anaphora,
    working_set_currency,
)
from evermatter.governance.principal import library_scope

SCHEMA = "Knowledge Base/_Schema"


@pytest.fixture
def store_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coordinator_url: str) -> Path:  # noqa: F811
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    token = _BACKEND.set("store")
    vault = tmp_path / "vault"
    try:
        initialize_backend(vault)
        page = vault / "Knowledge Base" / "Notes" / "kiln.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("---\ntype: note\n---\n\n# Kiln\n\nBisque firing.\n", encoding="utf-8")
        prepare_vault(vault)
        yield vault
    finally:
        _BACKEND.reset(token)


def test_a_frame_holds_what_the_vault_the_settings_and_the_surface_say_now(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a frame that keeps a registry's, a setting's or another surface's words, so that recalls follow them
    until the service restarts."""
    surface = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True,
        product_commands=("activate_context", "read_memory", "search_memory"))

    def built() -> dict:
        with library_scope(), capabilities.active_surface(surface):
            return read_engine_recall_state.recall_frame_state(store_vault, {"turn": "kiln firing"})

    def steady(state: dict) -> list:
        parts = state["parts"]
        return [state["placement"], state["leads"], state["map"], parts["positions"], parts["skills"], parts["packet"]]

    # More of them than one read lists.
    for at in range(40):
        write_page(store_vault, f"{SCHEMA}/history/source-taxonomy/{at:02}.yaml", b"schema_version: 1\n")
    seen = [built()]
    write_page(store_vault, f"{SCHEMA}/history/source-taxonomy/40.yaml", b"schema_version: 1\n")
    assert built()["placement"] is seen[0]["placement"], "nothing was kept, or a file that no registry reads counts"
    write_page(store_vault, f"{SCHEMA}/activation-conventions.yaml",
               b"schema_version: 1\nbudgets:\n  positions_max_chars: 1300\n")
    seen.append(built())
    write_page(store_vault, f"{SCHEMA}/source-taxonomy.yaml",
               b"schema_version: 1\ndomains:\n  pottery: {label: Pottery}\n")
    seen.append(built())
    monkeypatch.setenv("EVERMATTER_ACTIVATION_SKILLS", "off")
    seen.append(built())
    surface = dataclasses.replace(surface, tool_shape="public")
    seen.append(built())
    kept = [steady(state) for state in (*seen, built())]
    changes = ("convention", "registry", "setting", "surface")
    lost = [change for change, before, after in zip(changes, kept, kept[1:-1], strict=False) if before == after]
    assert not lost, "a change did not reach the frame"
    monkeypatch.setattr(read_engine_recall_steady, "_basis", lambda _root, _pages: None)
    assert steady(built()) == kept[-1] == kept[-2]


def test_the_day_of_a_frame_is_never_kept(store_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a kept part that holds the day of the first recall, so that a dated line never starts or ends there."""
    today = date(2026, 11, 20)
    monkeypatch.setattr(working_set_currency, "owner_day", lambda _root: today)

    def days() -> dict[str, str]:
        with library_scope():
            parts = read_engine_recall_state.recall_frame_state(store_vault, {"turn": "kiln firing"})["parts"]
        return {name: part["session"]["today"] for name, part in parts.items() if "session" in (part or {})}

    first = days()
    assert first.keys() == {"stance", "standing_rules", "positions", "domain_profiles", "fitting_lines"}
    assert set(first.values()) == {"2026-11-20"}
    today = date(2026, 11, 21)
    assert set(days().values()) == {"2026-11-21"}


def test_the_words_of_a_turn_are_written_again_only_when_one_of_them_is_another(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a frame that keeps the words of before a change, and one that writes the same words for each recall."""

    def language() -> str:
        with library_scope():
            return read_engine_recall_state.recall_frame_state(store_vault, {"turn": "kiln firing"})["language"]

    before = language()
    assert language() is before
    write_page(store_vault, f"{SCHEMA}/activation-conventions.yaml",
               b"schema_version: 1\nreferential:\n  add_filler: [kiln]\n")
    assert "kiln" in json.loads(language())["filler"]
    monkeypatch.setattr(working_set_anaphora, "_COORDINATORS", frozenset({"plus"}))
    assert json.loads(language())["grammar"]["coordinators"] == ["plus"]
    monkeypatch.setattr(working_set_currency, "_DEADLINE_CUE", re.compile("due", re.IGNORECASE))
    assert json.loads(language())["deadline"] == "due"
