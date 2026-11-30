"""Every form a writer uses to name a page resolves to that page in a Records link field.

The pages are invented. Their titles carry the punctuation real titles carry: an em dash, parentheses and a comma.
"""

from test_collection_link_values import ALPHA, K1, K2, K3, LOG, append, link_warnings, page, stored
from test_collection_link_values import world as world  # noqa: F401 - the fixture, by name
from test_collection_store_writer import store as store  # noqa: F401
from test_records_bulk_upsert import EVIDENCE, _evidence

from exomem import vault, working_set_index
from exomem.governance.principal import owner_principal, request_scope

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
    assert stored(world, K3)["page"] == "Plain note"


def test_a_title_that_names_one_page_still_resolves_after_other_writes(world):
    append(world, {"page": "Alpha"}, key=K1)
    _pages(world.root)
    result = append(world, {"page": COMMA}, key=K2)
    assert not link_warnings(result)
    assert stored(world, K2)["page"] == f"exomem://memory/{COMMA_ID}"
    assert stored(world, K1)["page"] == f"exomem://memory/{ALPHA}"


def _no_corpus_and_a_capped_walk(world, monkeypatch):
    """A vault larger than the walk's cap, while the published corpus cannot be borrowed (index warming, lock busy)."""
    from exomem import record_governance, semantic_contract

    for index in range(6):
        page(world.root, f"Notes/Filler/Page {index}.md", f"Filler {index}", f"6666666{index}-6666-4666-8666-666666666666")
    _pages(world.root)
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot",
                        lambda root, declined=None: (None, semantic_contract.LOCK_BUSY))
    monkeypatch.setattr(record_governance, "_INTERNAL_LINK_INDEX_RAW_CANDIDATES", 2)


def _build_page_names(root):
    index = working_set_index.WorkingSetIndex(root)
    index.rebuild(freshness_stamp="test")
    index.close()


def test_a_title_past_the_cold_walk_cap_resolves_from_the_page_name_index(world, monkeypatch):
    """A vault larger than the cold walk's cap must not turn an existing page into 'names no page'."""
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    _build_page_names(world.root)
    result = append(world, {"page": COMMA}, key=K2)
    assert not link_warnings(result)
    assert stored(world, K2)["page"] == f"exomem://memory/{COMMA_ID}"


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
    assert stored(world, K2)["page"] == COMMA


def test_a_withheld_page_in_the_page_name_index_answers_like_a_missing_one(world, monkeypatch):
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    page(world.root, "Private/Secret.md", "Secret", "77777777-7777-4777-8777-777777777777")
    (world.root / "Knowledge Base/_access.yaml").write_text('excluded: ["Private/Secret.md"]\n')
    _build_page_names(world.root)
    hidden = append(world, {"page": "Secret"}, key=K1)
    missing = append(world, {"page": "Absent"}, key=K2)
    assert [w.replace("Secret", "X") for w in link_warnings(hidden)] == [
        w.replace("Absent", "X") for w in link_warnings(missing)] != []
    assert stored(world, K1)["page"] == "Secret"


def test_a_page_the_index_still_lists_under_its_old_title_is_not_resolved_by_it(world, monkeypatch):
    """The stored index lags an edit; a retitled page must not take the ref of a title it no longer bears."""
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    page(world.root, "Notes/Research/Home/workshop-log.md", "Workshop log", "88888888-8888-4888-8888-888888888888")
    _build_page_names(world.root)
    page(world.root, "Notes/Research/Home/workshop-log.md", "Garage log", "88888888-8888-4888-8888-888888888888")
    result = append(world, {"page": "Workshop log"}, key=K2)
    assert stored(world, K2)["page"] == "Workshop log"
    assert any("could not be checked now" in w for w in link_warnings(result))


def test_a_bulk_write_looks_its_titles_up_in_one_batch(world, monkeypatch):
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    _build_page_names(world.root)
    batches = []
    real = working_set_index.WorkingSetIndex.resolve_names
    monkeypatch.setattr(working_set_index.WorkingSetIndex, "resolve_names",
                        lambda self, names: batches.append(list(names)) or real(self, names))
    _evidence(world.root)
    guards = world.inspect_collection(LOG)["lifecycle_guards"]
    rows = [{"item": {"label": "01", "page": COMMA}}, {"item": {"label": "02", "page": DASHED}},
            *({"item": {"label": f"1{index}", "page": f"Filler {index}"}} for index in range(6))]
    with request_scope(owner_principal()):
        result = world.bulk_upsert_records(LOG, rows=rows, why="import", source=EVIDENCE,
                                           expected_container_hash=guards["expected_container_hash"])
    assert not link_warnings(result)
    titles = {COMMA, DASHED, *(f"Filler {index}" for index in range(6))}
    [batch] = [batch for batch in batches if titles & set(batch)]
    assert titles <= set(batch)


GAUGE = "Harbour master’s tide log — Pier 4"
GAUGE_REL = "Knowledge Base/Notes/Research/Home/tide-gauge-log.md"
GAUGE_ID = "99999999-9999-4999-8999-999999999999"


def test_the_page_name_index_resolves_exactly_what_the_warm_resolver_resolves(world, monkeypatch):
    """The stored name map also lists a page under its aliases and folded spellings, which the warm resolver does not
    key; a write must not store a ref for those only because the corpus could not be borrowed."""
    _no_corpus_and_a_capped_walk(world, monkeypatch)
    (world.root / GAUGE_REL).write_text(
        f"---\nexomem_id: {GAUGE_ID}\ntitle: {GAUGE}\naliases: [Pier log]\n---\n# {GAUGE}\n"
    )
    _build_page_names(world.root)
    values = [
        GAUGE,  # the exact title
        GAUGE_REL,  # the path
        "tide-gauge-log",  # the stem
        "Pier log",  # an alias
        GAUGE.replace("’", "'"),  # a punctuation variant
        GAUGE.upper(),  # a case variant
    ]
    # The alias and the punctuation variant reach the page through the name map, so the write must reject them.
    names = working_set_index.WorkingSetIndex(world.root)
    listed = names.resolve_names(values[3:5])
    names.close()
    assert all(GAUGE_REL in paths for paths in listed.values()) and len(listed) == 2

    warm = vault.WikilinkResolver(world.root)
    for index, value in enumerate(values):
        canonical, warning = vault.normalize_wikilink(value, world.root, resolver=warm)
        warm_resolves = warning is None and canonical == GAUGE_REL.removesuffix(".md")
        key = f"00000000-0000-4000-8000-0000000000d{index}"
        append(world, {"page": value}, key=key)
        written = stored(world, key)["page"]
        assert (written == f"exomem://memory/{GAUGE_ID}") is warm_resolves, (value, written)
        assert written in (value, f"exomem://memory/{GAUGE_ID}")
