"""What the frames of recalls keep from one request to the next."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import write_page
from test_activation_door_fill_wait import store_vault  # noqa: F401

from evermatter import capabilities, read_engine_recall_state, read_engine_recall_steady
from evermatter.governance.principal import library_scope

SCHEMA = "Knowledge Base/_Schema"


def test_a_frame_holds_what_the_vault_the_settings_and_the_surface_say_now(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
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
    surface = dataclasses.replace(surface, product_commands=("activate_context", "search_memory"))
    seen.append(built())
    kept = [steady(state) for state in (*seen, built())]
    assert all(one != next_ for one, next_ in zip(kept[:-2], kept[1:-1], strict=True)), "a change did not reach the frame"
    monkeypatch.setattr(read_engine_recall_steady, "_basis", lambda _root, _pages: None)
    assert steady(built()) == kept[-1] == kept[-2]
