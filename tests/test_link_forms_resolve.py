"""Every form a writer uses to name a page resolves to that page in a Records link field.

The pages are invented. Their titles carry the punctuation real titles carry: an em dash, parentheses and a comma.
"""

import pytest
from test_collection_link_values import (
    ALPHA,
    K1,
    K2,
    K3,
    _by_label,
    _reply_as,
    append,
    link_warnings,
    page,
    stored,
)
from test_collection_link_values import world as world  # noqa: F401 - the fixture, by name
from test_collection_store_writer import store as store  # noqa: F401

from evermatter import memory_refs
from evermatter.governance.principal import owner_principal

DASHED = "Garden shed — repair and paint review (March 2025)"
COMMA = "Bike service check and brake tuning, 4 March 2025"
DASHED_ID = "44444444-4444-4444-8444-444444444444"
COMMA_ID = "55555555-5555-4555-8555-555555555555"


def _pages(root):
    page(root, f"Notes/Research/Home/{DASHED}.md", DASHED, DASHED_ID)
    page(root, f"Notes/Research/Home/{COMMA}.md", COMMA, COMMA_ID)


def test_a_title_with_a_dash_and_parentheses_resolves(world):
    _pages(world.root)
    result = append(world, {"page": DASHED})
    assert not link_warnings(result)
    assert stored(world)["page"] == f"exomem://memory/{DASHED_ID}"


def test_a_vault_path_with_a_comma_resolves(world):
    _pages(world.root)
    result = append(world, {"page": f"Knowledge Base/Notes/Research/Home/{COMMA}.md"}, key=K2)
    assert not link_warnings(result)
    assert stored(world, K2)["page"] == f"exomem://memory/{COMMA_ID}"


def test_a_page_without_an_identity_keeps_the_value_and_says_it_has_no_stable_id(world):
    """A stored path would break on the page's first rename, and the reference index holds refs only."""
    target = world.root / "Knowledge Base/Notes/Plain note.md"
    target.write_text("---\ntitle: Plain note\n---\n# Plain note\n")
    result = append(world, {"page": "Plain note"}, key=K3)
    [warning] = link_warnings(result)
    assert warning.startswith("LINK_UNRESOLVED") and "has no stable id yet" in warning
    assert "names no page" not in warning
    assert "links_without_page" not in result, "the page exists, so the reply's lead must not say it names none"
    assert stored(world, K3)["page"] == "Plain note"


@pytest.mark.parametrize("link", ["Knowledge Base/Evidence/scan.pdf", "[[Evidence/scan.pdf]]"])
def test_a_link_to_a_file_is_kept_as_written_without_a_warning(world, link):
    file = world.root / "Knowledge Base/Evidence/scan.pdf"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"%PDF-1.4")
    result = append(world, {"page": link})
    assert not link_warnings(result) and "links_without_page" not in result
    assert stored(world)["page"] == link


@pytest.mark.parametrize("link", ["Knowledge Base/Evidence/scan.pdf", "Evidence/scan.pdf", "[[Evidence/scan.pdf]]",
                                  "[[Evidence/scan.pdf|the receipt]]", "[[scan.pdf]]", "scan.pdf",
                                  "exomem://vault/Knowledge%20Base/Evidence/scan.pdf"])
def test_a_link_to_a_captured_file_stores_the_ref_of_its_page(world, link):
    """The page beside the file holds the identity, so the link still opens after both move."""
    file = world.root / "Knowledge Base/Evidence/scan.pdf"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"%PDF-1.4")
    page(world.root, "Evidence/scan.pdf.md", "Scan of the receipt", DASHED_ID)
    result = append(world, {"page": link})
    assert not link_warnings(result) and "links_without_page" not in result
    assert stored(world)["page"] == f"exomem://memory/{DASHED_ID}"
    for name in ("scan.pdf", "scan.pdf.md"):
        (file.parent / name).rename(file.parent / name.replace("scan", "receipt"))
    reply = _reply_as(world, owner_principal())
    assert _by_label(reply)["c1"]["page"] == memory_refs.memory_ref(DASHED_ID)
    assert "links_without_page" not in reply


def test_a_title_that_names_one_page_still_resolves_after_other_writes(world):
    append(world, {"page": "Alpha"}, key=K1)
    _pages(world.root)
    result = append(world, {"page": COMMA}, key=K2)
    assert not link_warnings(result)
    assert stored(world, K2)["page"] == f"exomem://memory/{COMMA_ID}"
    assert stored(world, K1)["page"] == f"exomem://memory/{ALPHA}"


def _no_corpus_and_a_capped_walk(world, monkeypatch):
    """A vault larger than the walk's cap, while the published corpus cannot be borrowed (index warming, lock busy)."""
    from evermatter import record_governance, semantic_contract

    for index in range(6):
        page(world.root, f"Notes/Filler/Page {index}.md", f"Filler {index}", f"6666666{index}-6666-4666-8666-666666666666")
    _pages(world.root)
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot",
                        lambda root, declined=None: (None, semantic_contract.LOCK_BUSY))
    monkeypatch.setattr(record_governance, "_INTERNAL_LINK_INDEX_RAW_CANDIDATES", 2)


def test_a_path_past_the_cold_walk_cap_resolves_by_the_path_alone(world, monkeypatch):
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    result = append(world, {"page": f"Knowledge Base/Notes/Research/Home/{COMMA}.md"}, key=K3)
    assert not link_warnings(result)
    assert stored(world, K3)["page"] == f"exomem://memory/{COMMA_ID}"


def test_a_title_nothing_could_check_says_so_instead_of_naming_no_page(world, monkeypatch):
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    result = append(world, {"page": COMMA}, key=K2)
    [warning] = link_warnings(result)
    assert warning.startswith("LINK_UNRESOLVED") and "could not be checked now" in warning
    assert "names no page" not in warning
    assert "links_without_page" not in result, "the reply's lead would say the value names no page"
    assert stored(world, K2)["page"] == COMMA


def test_a_path_to_a_page_whose_id_another_page_holds_is_stored_as_written_with_a_warning(world):
    """A duplicate identity names no page, so a ref to it would read back unresolved."""
    page(world.root, "Notes/Research/Home/tide-log.md", "Tide log", DASHED_ID)
    page(world.root, "Notes/Research/Home/tide-log copy.md", "Tide log copy", DASHED_ID)
    value = "Knowledge Base/Notes/Research/Home/tide-log.md"
    result = append(world, {"page": value}, key=K2)
    [warning] = link_warnings(result)
    assert warning.startswith("LINK_UNRESOLVED")
    assert "links_without_page" not in result, "the page exists, so the reply's lead must not say it names none"
    assert stored(world, K2)["page"] == value
