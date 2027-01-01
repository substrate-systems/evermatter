"""An entry `Notes/<X>` of `_access.yaml` holds at both places of a `root` vault that it can mean: `Notes/<X>/`, and
`<X>/`, where the pages are while a registry names the area. So no save of a registry opens a folder.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_root_selectors import KB, _forget, _page, _write
from test_root_selectors import _clear_caches as _clear_caches
from test_root_selectors import root_vault as root_vault

from evermatter import (
    access,
    approvals_frame,
    commands,
    epistemic_graph,
    homes,
    layout,
    read_engine_recall_units,
    save_state_rows,
)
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
#: A home with the name of the managed folder, and each set of homes that a vault can have beside it.
OLD_NAME = {"label": KB, "attributes": {"folder": f"Notes/{KB}", "topics": ["old"]}}
OLD_NAME_TEXT = f"\n  old-name:\n    label: {KB}\n    attributes: {{folder: Notes/{KB}, topics: [old]}}\n"
HOME_SETS = {
    "none": NO_HOMES, "the folder": HOMES_TEXT, "the old name": NO_HOMES.replace(" {}\n", OLD_NAME_TEXT),
    "both": HOMES_TEXT.rstrip("\n") + OLD_NAME_TEXT,
}
#: An entry, and a page that it holds below the folder that a relayout moved the vault out of.
OLD_PAGES = (
    ("Notes/Diary", f"{KB}/Notes/Diary/old.md"),
    ("Notes/Diary", f"{KB}/Diary/old.md"),
    ("Diary", f"{KB}/Notes/Diary/old.md"),
    ("Notes/Insights", f"{KB}/Notes/Insights/old.md"),
    ("Insights", f"{KB}/Notes/Insights/old.md"),
)


@pytest.fixture
def moved_vault(root_vault: Path) -> Path:
    """`root_vault` as a relayout leaves it, which moved it out of the managed folder."""
    _move(root_vault)
    return root_vault


def _move(vault: Path) -> None:
    _write(vault, "_Schema/relayout-record.yaml", "schema_version: 1\nrelayouts: {}\n")
    layout.bind(vault)
    _forget()


def _write_homes(vault: Path, text: str) -> None:
    homes.registry_path(vault).write_text(text, encoding="utf-8")
    assert homes.load(vault).findings == ()  # The next call that reads the homes.


def _identities(vault: Path, text: str) -> tuple[str, str]:
    """The identity of the access file with `text`, and the one that a release before gave it."""
    _write(vault, "_access.yaml", text)
    before = layout.fold_selector_identity(hashlib.sha256(text.encode()).hexdigest())
    snapshot = access.publication_policy_snapshot(vault)
    assert snapshot is not None and snapshot.fingerprint == access.policy_fingerprint(vault)
    return snapshot.fingerprint, before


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
    before, after = (NO_HOMES, HOMES_TEXT) if first else (HOMES_TEXT, NO_HOMES)
    _write_homes(root_vault, before)
    _write(root_vault, "_access.yaml", "excluded:\n  - Notes/Diary\n")
    page = PLACES[0 if first else 1]
    assert (access.access_tier(root_vault, page), "Diary" in _areas()) == (access.TIER_EXCLUDED, not first)

    _write_homes(root_vault, after)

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
    assert approvals_frame._stated(root_vault)["readonly"] == ["Notes/Diary", "Diary"]
    assert save_state_rows._layout(root_vault)["curated"] == ["Diary", "Notes/Diary"]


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


@pytest.mark.parametrize("folder", ["Notes/Diary", "Diary"])
def test_an_entry_is_reported_only_when_it_closes_neither_of_its_places(root_vault: Path, folder: str) -> None:
    """The letter case of an entry counts at both places, whether or not a registry names the area."""
    _write(root_vault, f"{folder}/today.md", "Today.")
    for entry, reported in (("Notes/Diary", False), ("Notes/diary", True), ("Notes/Elsewhere", False)):
        _write(root_vault, "_access.yaml", f"excluded:\n  - {entry}\n")
        assert (access.unread_rules(root_vault) is not None) is reported, entry


def test_an_index_from_before_counts_as_current_only_where_no_entry_reads_differently(root_vault: Path) -> None:
    for changed in ("excluded:\n  - Notes/Diary\n", "readonly:\n  - Notes/Diary/Old\n"):
        now, before = _identities(root_vault, changed)
        assert now != before
    for same in ("excluded:\n  - Diary\n", "excluded:\n  - Notes/Sources\n", "readonly:\n  - Notes\n"):
        now, before = _identities(root_vault, same)
        assert now == before


@pytest.mark.parametrize("tier", [access.TIER_EXCLUDED, access.TIER_READONLY])
def test_a_page_at_its_old_place_stays_closed_when_a_tool_changes_the_homes(moved_vault: Path, tier: str) -> None:
    pages = (f"{KB}/Notes/Insights/old.md", f"{KB}/Notes/Diary/old.md")
    for page in pages:
        _write(moved_vault, page, _page("Old"))
    _write(moved_vault, "_access.yaml", f"{tier}:\n  - Notes/Insights\n  - Diary\n")

    def tiers() -> list[str]:
        return [access.access_tier(moved_vault, page) for page in pages]

    _save_homes(moved_vault, {"upsert": {"diary": HOME}})
    assert tiers() == [tier, tier]
    _save_homes(moved_vault, {"upsert": {"old-name": OLD_NAME}})
    assert (tiers(), KB in _areas()) == ([tier, tier], True)
    _save_homes(moved_vault, {"remove": ["diary", "old-name"]})
    assert (tiers(), _areas() & {KB, "Diary"}) == ([tier, tier], set())


@pytest.mark.parametrize("tier", [access.TIER_EXCLUDED, access.TIER_READONLY])
@pytest.mark.parametrize(("entry", "page"), OLD_PAGES)
def test_an_entry_holds_a_page_at_its_old_place_whatever_homes_there_are(
    moved_vault: Path, entry: str, page: str, tier: str
) -> None:
    _write(moved_vault, "_access.yaml", f"{tier}:\n  - {entry}\n")

    held = {}
    for name, text in HOME_SETS.items():
        _write_homes(moved_vault, text)
        below = access.matches_below([entry], page.removesuffix("old.md"))
        held[name] = access.access_tier(moved_vault, page), below is not False

    assert held == dict.fromkeys(HOME_SETS, (tier, True))


@pytest.mark.parametrize(
    ("name", "unmoved"),
    [
        ("Sources", access.TIER_APPEND_ONLY),  # The product uses the name too.
        ("Base\N{SUPERSCRIPT TWO}", access.TIER_READ_WRITE),  # A rule compares the name as `Base2`.
    ],
)
def test_an_entry_holds_a_page_at_its_old_place_whatever_the_old_folder_is_called(
    root_vault: Path, monkeypatch: pytest.MonkeyPatch, name: str, unmoved: str
) -> None:
    page = f"{name}/Notes/Diary/old.md"
    _write(root_vault, "_access.yaml", "excluded:\n  - Diary\n")
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", name)
    layout.bind(root_vault)
    assert access.access_tier(root_vault, page) == unmoved

    _move(root_vault)

    assert access.access_tier(root_vault, page) == access.TIER_EXCLUDED
    assert access.matches_below(["Diary"], f"{name}/Notes/Diary/") is None
    assert access.access_tier(root_vault, f"{name}/Articles/page.md") == unmoved


def test_an_index_from_before_a_moved_vault_held_each_old_place_is_not_current(root_vault: Path) -> None:
    _write_homes(root_vault, HOME_SETS["the old name"])
    unmoved, _before = _identities(root_vault, "excluded:\n  - Notes/Diary\n")

    _move(root_vault)

    assert access.policy_fingerprint(root_vault) != unmoved
    for text in ("excluded:\n  - Diary\n", "readonly:\n  - Notes/Insights\n"):
        now, before = _identities(root_vault, text)
        assert now != before
    now, before = _identities(root_vault, "excluded: []\n")
    assert now == before


def test_a_nested_vault_reads_an_entry_as_written() -> None:
    values = ("Notes/Diary", "Diary")

    assert layout.tier_selectors(values) is values
    assert access.tier_in({"excluded": ["Notes/Diary"], "readonly": []}, "Diary/today.md") == access.TIER_READ_WRITE
