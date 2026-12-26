"""An entry `Notes/<X>` of `_access.yaml` holds at both places of a `root` vault that it can mean: `Notes/<X>/`, and
`<X>/`, where the pages are while a registry names the area. So no save of a registry opens a folder.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_root_selectors import KB, _page, _write
from test_root_selectors import _clear_caches as _clear_caches
from test_root_selectors import root_vault as root_vault

from evermatter import access, commands, epistemic_graph, homes, layout, read_engine_recall_units
from evermatter.governance.principal import library_scope, owner_principal, request_scope

HOME = {"label": "Diary", "attributes": {"folder": "Notes/Diary", "topics": ["days"]}}
NO_HOMES = "schema_version: 1\nentries: {}\n"
HOMES_TEXT = NO_HOMES.replace(
    " {}", "\n  diary:\n    label: Diary\n    attributes: {folder: Notes/Diary, topics: [days]}")
#: The two places of a page of `Notes/Diary`.
PLACES = ("Notes/Diary/today.md", "Diary/today.md")
#: Each way to write the entry, and the tier that it gives.
ENTRIES = {
    "excluded": ("excluded:\n  - Notes/Diary\n", access.TIER_EXCLUDED),
    "excluded, with the managed folder in front": (f"excluded:\n  - {KB}/Notes/Diary\n", access.TIER_EXCLUDED),
    "readonly": ("readonly:\n  - Notes/Diary\n", access.TIER_READONLY),
}


def _save_homes(vault: Path, change: dict) -> None:
    """A tool saves the registry of homes, beside a current index, which a removal counts the pages of the home in."""
    with library_scope():
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    with request_scope(owner_principal(surface="mcp")):
        inspected = commands.op_schema_memory(vault, subject="homes", operation="inspect")
        saved = commands.op_schema_memory(
            vault, subject="homes", operation="save", proposal=change, expected_hash=inspected["content_hash"],
            why="keep the days together",
        )
    assert saved["valid"] is True, saved


def _tiers(vault: Path) -> set[str]:
    return {access.access_tier(vault, page) for page in PLACES}


def _areas() -> frozenset[str]:
    areas = layout.selector_areas()
    assert areas is not None
    return areas.names


@pytest.mark.parametrize("entry", ENTRIES)
def test_a_folder_stays_closed_when_a_tool_adds_a_home_for_it(root_vault: Path, entry: str) -> None:
    text, tier = ENTRIES[entry]
    _write(root_vault, PLACES[0], _page("Today"))
    _write(root_vault, "_access.yaml", text)
    assert (access.access_tier(root_vault, PLACES[0]), "Diary" in _areas()) == (tier, False)

    _save_homes(root_vault, {"upsert": {"diary": HOME}})

    assert (_tiers(root_vault), "Diary" in _areas()) == ({tier}, True)


@pytest.mark.parametrize("entry", ENTRIES)
def test_a_folder_stays_closed_when_a_tool_removes_its_home(root_vault: Path, entry: str) -> None:
    text, tier = ENTRIES[entry]
    _save_homes(root_vault, {"upsert": {"diary": HOME}})
    _write(root_vault, "_access.yaml", text)
    assert (access.access_tier(root_vault, PLACES[1]), "Diary" in _areas()) == (tier, True)

    _save_homes(root_vault, {"remove": ["diary"]})

    assert (_tiers(root_vault), "Diary" in _areas()) == ({tier}, False)


@pytest.mark.parametrize("first", [True, False], ids=["the file gains the home", "the file loses the home"])
def test_a_folder_stays_closed_when_the_registry_file_is_written_over(root_vault: Path, first: bool) -> None:
    def write_over(text: str) -> None:
        homes.registry_path(root_vault).write_text(text, encoding="utf-8")
        homes.load(root_vault)  # The next call that reads the homes.

    before, after = (NO_HOMES, HOMES_TEXT) if first else (HOMES_TEXT, NO_HOMES)
    write_over(before)
    _write(root_vault, "_access.yaml", "excluded:\n  - Notes/Diary\n")
    page = PLACES[0 if first else 1]
    assert (access.access_tier(root_vault, page), "Diary" in _areas()) == (access.TIER_EXCLUDED, not first)

    write_over(after)

    assert (_tiers(root_vault), "Diary" in _areas()) == ({access.TIER_EXCLUDED}, first)


def test_an_entry_below_notes_closes_no_folder_that_the_product_owns(root_vault: Path) -> None:
    _write(root_vault, "_access.yaml", "excluded:\n  - Notes/Sources\n  - Notes/entities/People\n  - Notes\n")

    assert access.access_tier(root_vault, "Notes/Sources/page.md") == access.TIER_EXCLUDED
    assert access.access_tier(root_vault, "Sources/Articles/page.md") == access.TIER_APPEND_ONLY
    assert access.access_tier(root_vault, "Entities/People/page.md") == access.TIER_READ_WRITE
    assert access.access_tier(root_vault, "Diary/today.md") == access.TIER_READ_WRITE


def test_every_question_about_a_folder_gives_the_answer_of_its_pages(root_vault: Path) -> None:
    _write(root_vault, "_access.yaml", "readonly:\n  - Notes/Diary\n")

    assert access.matches_below(["Notes/Diary"], "Diary/") is True
    assert access.matches_below(["Notes/Diary/Old"], "Diary/") is None
    assert access.matches_below(["Notes/Diary"], "Notes/Diary/") is True
    assert read_engine_recall_units._session(root_vault)["closed_folders"] == ["Notes/Diary", "Diary"]


def test_a_tool_keeps_an_entry_at_both_places(root_vault: Path) -> None:
    _write(root_vault, "_access.yaml", "excluded:\n  - Notes/Diary\n")

    def refusal(text: str) -> str | None:
        with request_scope(owner_principal(surface="mcp")):
            return access.rules_refusal(root_vault, "_access.yaml", text)

    assert refusal("excluded:\n  - Notes/Diary\n  - Later\n") is None
    assert refusal("excluded:\n  - Notes/Diary\n  - Diary\n") is None
    assert refusal("excluded:\n  - Notes\n  - Diary\n") is None
    assert "no longer closes" in str(refusal("excluded:\n  - Diary\n"))
    assert "no longer closes" in str(refusal("excluded:\n  - Notes\n"))


def test_an_index_from_before_counts_as_current_only_where_no_entry_reads_differently(root_vault: Path) -> None:
    def identity(text: str) -> tuple[str, str]:
        _write(root_vault, "_access.yaml", text)
        before = layout.fold_selector_identity(hashlib.sha256(text.encode()).hexdigest())
        snapshot = access.publication_policy_snapshot(root_vault)
        assert snapshot is not None and snapshot.fingerprint == access.policy_fingerprint(root_vault)
        return snapshot.fingerprint, before

    for changed in ("excluded:\n  - Notes/Diary\n", "readonly:\n  - Notes/Diary/Old\n"):
        now, before = identity(changed)
        assert now != before
    for same in ("excluded:\n  - Diary\n", "excluded:\n  - Notes/Sources\n", "readonly:\n  - Notes\n"):
        now, before = identity(same)
        assert now == before


def test_a_nested_vault_reads_an_entry_as_written() -> None:
    values = ("Notes/Diary", "Diary")

    assert layout.tier_selectors(values) is values
    assert access.tier_in({"excluded": ["Notes/Diary"], "readonly": []}, "Diary/today.md") == access.TIER_READ_WRITE
