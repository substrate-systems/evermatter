"""A statement carries at most 32 categories, and a raised limit parses again only the pages it changes.

OpenSpec change `raise-the-category-limit`, tasks 1.1, 2.4 and 3.2. The saves go through the real
doors on the fixture vault. The parity table at the end is the Python side of the case that the
Rust parser must answer alike, under the earlier limit of 8 and under 32. The store-mode upgrade has
its own suite, `test_vault_store_category_limit.py`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from evermatter import commands, find, freshness, lexstore, semantic_index, semantic_units
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope

NOTES = "Knowledge Base/Notes/Insights"


def labels(count: int) -> list[str]:
    return [f"c{index}" for index in range(1, count + 1)]


def compact_line(count: int) -> str:
    return f"- [{', '.join(labels(count))}] The gate stays shut at night\n"


def rich_block(count: int) -> str:
    return f"## Decision\n- category: {', '.join(labels(count))}\n\nShip the lamp.\n"


def page_text(title: str, body: str) -> str:
    return f"---\ntitle: {title}\ntype: insight\n---\n\n# {title}\n\n{body}"


def create(vault: Path, name: str, body: str) -> dict:
    """A page save through the create door, with the relation review that a lone page needs."""
    return commands.op_create_file(
        vault, path=f"{NOTES}/{name}.md", content=page_text(name, body),
        relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
    )


# Task 1.1: the constant.


@library_scope()
def test_a_save_of_32_categories_commits_and_33_is_refused_naming_element_33_and_the_limit(vault: Path) -> None:
    created = create(vault, "Thirty-two", compact_line(32))
    assert created["path"] == f"{NOTES}/Thirty-two.md"

    with pytest.raises(ValueError) as refused:
        create(vault, "Thirty-three", compact_line(33))

    message = str(refused.value)
    assert "too_many_categories" in message
    assert "at most 32 categories; 'c33' is element 33" in message
    assert not (vault / NOTES / "Thirty-three.md").exists()


def test_the_compact_and_rich_diagnostics_print_the_limit_of_32() -> None:
    compact = semantic_units.parse_semantic_units(compact_line(33), path="page.md")
    rich = semantic_units.parse_semantic_units(rich_block(33), path="page.md")

    for document in (compact, rich):
        [error] = document.errors
        assert error.code == "too_many_categories"
        assert "at most 32 categories" in error.message
        assert "List at most 32 distinct categories" in error.remediation


def test_observe_saves_a_statement_with_12_categories_in_order(vault: Path) -> None:
    page = vault / NOTES / "Observed.md"
    page.write_text(page_text("Observed", "Existing prose.\n"), encoding="utf-8")

    added = commands.op_observe_memory(
        vault, path=f"{NOTES}/Observed.md", operation="add", category=labels(12), content="The gate stays shut",
    )

    assert added["unit"]["categories"] == labels(12)
    assert f"- [{', '.join(labels(12))}] The gate stays shut ^" in page.read_text(encoding="utf-8")


def test_observe_refuses_a_statement_with_33_categories_naming_element_33(vault: Path) -> None:
    page = vault / NOTES / "Observed.md"
    page.write_text(page_text("Observed", "Existing prose.\n"), encoding="utf-8")
    before = page.read_bytes()

    with pytest.raises(ValueError) as refused:
        commands.op_observe_memory(
            vault, path=f"{NOTES}/Observed.md", operation="add", category=labels(33), content="The gate stays shut",
        )

    assert "at most 32 categories; 'c33' is element 33" in str(refused.value)
    assert page.read_bytes() == before


# Task 3.2: the Python side of the parity case. Each row: the source, then per limit what the parser
# derives: the categories of each unit in order, and the error codes.
NINE = labels(9)
PARITY = {
    "compact line of 9": (compact_line(9), {
        8: ([], ["too_many_categories"]),
        32: ([NINE], []),
    }),
    "rich block of 9": (rich_block(9), {
        # A rich block over the limit keeps its title category.
        8: ([["decision"]], ["too_many_categories"]),
        32: ([NINE], []),
    }),
    "save of 33": (compact_line(33), {
        8: ([], ["too_many_categories"]),
        32: ([], ["too_many_categories"]),
    }),
}


@pytest.mark.parametrize("limit", [8, 32])
@pytest.mark.parametrize("case", sorted(PARITY))
def test_the_parity_case_derives_the_same_units_under_each_limit(monkeypatch, case: str, limit: int) -> None:
    source, expected = PARITY[case]
    monkeypatch.setattr(semantic_units, "MAX_CATEGORIES", limit)

    document = semantic_units.parse_semantic_units(source, path="page.md")

    assert ([list(unit.resolved_categories) for unit in document.units],
            [error.code for error in document.errors]) == expected[limit]


# The text pre-scan that finds the pages a raised limit changes.


@pytest.mark.parametrize(("text", "kept"), [
    (compact_line(9), True),
    (rich_block(9), True),
    ("## Claim\n- Category: " + ", ".join(NINE) + "\n\nShip.\n", True),
    (compact_line(8), False),
    (rich_block(8), False),
    # Commas in prose and in another metadata row are no category list.
    ("One, two, three, four, five, six, seven, eight, nine, ten.\n", False),
    ("## Decision\n- tags: " + ", ".join(NINE) + "\n\nShip.\n", False),
])
def test_the_pre_scan_keeps_a_page_only_for_a_list_longer_than_the_limit(text: str, kept: bool) -> None:
    assert semantic_units.holds_longer_category_list(text, 8) is kept


# Task 2.3: the limit enters no identity.


def test_the_limit_moves_no_generation_or_registry_identity_only_the_units(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = f"{NOTES}/LongCompact.md"
    (vault / NOTES).mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text(page_text("LongCompact", compact_line(9)), encoding="utf-8")

    def state():
        find.clear_cache()
        parent = semantic_index.build_parent_index_state(vault, vault / rel)
        return parent, semantic_index.current_registry_identity(vault)

    with monkeypatch.context() as earlier:
        earlier.setattr(semantic_units, "MAX_CATEGORIES", 8)
        under_8, identity_8 = state()
    under_32, identity_32 = state()

    assert identity_32 == identity_8
    assert (under_32.parent_generation, under_32.parent_source_hash) == (
        under_8.parent_generation, under_8.parent_source_hash,
    )
    assert len(under_32.occurrences) == len(under_8.occurrences) + 1


# Task 2.4: a vault outside the store.


def index(vault: Path) -> None:
    """Bring the lexical catalogue level with the files, as the service's indexer does."""
    walks = {"vault": vault_module.walk_vault_md(vault), "kb": find._walk_md(vault / "Knowledge Base")}
    for scope, paths in walks.items():
        freshness.seed(vault, scope, [(str(path), freshness.stat_signature(path)) for path in paths])
    lexstore.ensure_fresh(vault)


def catalogue_meta(vault: Path, key: str) -> str | None:
    with closing(sqlite3.connect(lexstore.lexical_path(vault))) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def catalogue_categories(vault: Path, rel: str) -> list[list[str]]:
    """Each unit's categories in order, as the catalogue rows hold them."""
    with closing(sqlite3.connect(lexstore.lexical_path(vault))) as conn:
        units = conn.execute(
            "SELECT unit_ref, category_key FROM semantic_units WHERE parent_path = ? ORDER BY unit_ref", (rel,),
        ).fetchall()
        return [
            [primary, *(key for (key,) in conn.execute(
                f"SELECT category_key FROM {lexstore.UNIT_CATEGORIES} "
                "WHERE parent_path = ? AND occurrence_key = ? ORDER BY position", (rel, ref),
            ))]
            for ref, primary in units
        ]


@library_scope()
def test_a_catalogue_built_under_8_parses_again_only_the_pages_with_a_longer_list(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes = vault / NOTES
    notes.mkdir(parents=True, exist_ok=True)
    long_compact, long_rich, short = (f"{NOTES}/{name}.md" for name in ("LongCompact", "LongRich", "Short"))
    (vault / long_compact).write_text(page_text("LongCompact", compact_line(9)), encoding="utf-8")
    (vault / long_rich).write_text(page_text("LongRich", rich_block(9)), encoding="utf-8")
    (vault / short).write_text(page_text("Short", compact_line(3)), encoding="utf-8")
    with monkeypatch.context() as earlier:
        earlier.setattr(semantic_units, "MAX_CATEGORIES", 8)
        index(vault)
        store = lexstore.get_store(vault)
        assert store.rebuild_atomic()
        assert catalogue_meta(vault, lexstore.CATEGORY_LIMIT_META) == "8"
        assert catalogue_categories(vault, long_compact) == []
        assert catalogue_categories(vault, long_rich) == [["decision"]]
    find.clear_cache()

    parsed: list[str] = []
    insert = lexstore.LexicalStore._insert_page

    def recording(self, conn, path, *args, **kwargs):
        parsed.append(Path(path).relative_to(vault).as_posix())
        return insert(self, conn, path, *args, **kwargs)

    reuses: list[str] = []
    reuse = lexstore.LexicalStore._reuse_live_catalog

    def recording_reuse(self, *args, **kwargs):
        counts, basis = reuse(self, *args, **kwargs)
        reuses.append(basis)
        return counts, basis

    monkeypatch.setattr(lexstore.LexicalStore, "_insert_page", recording)
    monkeypatch.setattr(lexstore.LexicalStore, "_reuse_live_catalog", recording_reuse)
    assert store.rebuild_atomic()

    assert reuses == ["current"], "the reconcile starts from a copy of the live catalogue"
    assert sorted(parsed) == sorted([long_compact, long_rich])
    assert catalogue_categories(vault, long_compact) == [NINE]
    assert catalogue_categories(vault, long_rich) == [NINE]
    assert catalogue_categories(vault, short) == [labels(3)]
    assert catalogue_meta(vault, lexstore.CATEGORY_LIMIT_META) == "32"

    parsed.clear()
    assert store.rebuild_atomic()
    assert parsed == [], "a catalogue that records 32 parses no page again for the limit"
