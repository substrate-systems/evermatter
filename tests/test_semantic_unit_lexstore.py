"""Semantic-unit records in the rebuildable lexical sidecar."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_catalogue_read_model import (  # noqa: F401
    EXTERNAL,
    engine,
    settled,
    store_commit,
    store_served,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter import find as find_module
from evermatter import freshness, lexstore
from evermatter import vault as vault_module

pytestmark = pytest.mark.skipif(
    not lexstore.fts5_available(), reason="this SQLite build lacks FTS5"
)

_PAGE_ID = "11111111-1111-4111-8111-111111111111"
_PARENT_REF = f"exomem://memory/{_PAGE_ID}"


def _write_page(root: Path, body: str) -> Path:
    path = root / "Knowledge Base" / "Notes" / "units.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "type: insight\n"
        "title: Unit index fixture\n"
        f"exomem_id: {_PAGE_ID}\n"
        "updated: 2026-07-15\n"
        "---\n"
        "# Unit index fixture\n\n"
        f"{body.rstrip()}\n",
        encoding="utf-8",
    )
    return path


def _rows(root: Path) -> list[sqlite3.Row]:
    conn = sqlite3.connect(lexstore.lexical_path(root))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM semantic_units ORDER BY source_order").fetchall()
    finally:
        conn.close()


def _seed(root: Path, paths: list[Path]) -> None:
    entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    freshness.seed(root, "kb", entries)
    freshness.seed(root, "vault", entries)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch):
    freshness.clear()
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    monkeypatch.delenv("EVERMATTER_LEXICAL_BACKEND", raising=False)
    yield
    freshness.clear()
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()


def test_unit_rows_share_parent_generation_and_filter_exact_metadata(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        """\
## Observations
- [config] Same payload mentions decision ^cfg
- [rule] Same payload mentions decision ^rule

## Decision
- category: config
- id: rich-config

Use SQLite for the index.
""",
    )
    _seed(tmp_path, [page])
    lexstore.ensure_fresh(tmp_path)
    current_triple = freshness.triple(tmp_path, "kb")

    category_hits = lexstore.search_semantic_units(
        tmp_path, "", k=10, categories=["config"], scope="kb", freshness=current_triple
    )
    assert category_hits is not None
    assert [(hit.form, hit.category, hit.kind) for hit in category_hits] == [
        ("compact", "config", "observation"),
        ("rich", "config", "decision"),
    ]

    # Kind is governed semantic kind, not an open category or a content mention.
    kind_hits = lexstore.search_semantic_units(
        tmp_path, "", k=10, kinds=["decision"], scope="kb", freshness=current_triple
    )
    assert kind_hits is not None
    assert [(hit.form, hit.category, hit.kind) for hit in kind_hits] == [
        ("rich", "config", "decision")
    ]

    same_text = lexstore.search_semantic_units(tmp_path, "same payload", k=10, scope="kb")
    assert same_text is not None
    assert {hit.category for hit in same_text} == {"config", "rule"}
    assert len({hit.unit_ref for hit in same_text}) == 2

    # Shared rows are selection-free occurrences: the `## Observations` heading
    # is stored as a candidate some instance could recognize, yet no public
    # read above served it.
    rows = _rows(tmp_path)
    assert [(row["form"], row["category_raw"]) for row in rows] == [
        ("rich", "Observations"),
        ("compact", "config"),
        ("compact", "rule"),
        ("rich", "config"),
    ]
    assert {row["record_type"] for row in rows} == {"structural_occurrence"}
    assert {row["parent_path"] for row in rows} == {"Knowledge Base/Notes/units.md"}
    assert {row["parent_ref"] for row in rows} == {_PARENT_REF}
    # Normalized, unlike the file `content_hash` the drift guard uses: a unit's
    # parent source hash is taken over logical Markdown, which `semantic_units`
    # folds to LF before hashing.
    assert {row["parent_source_hash"] for row in rows} == {
        vault_module.content_hash(page.read_text(encoding="utf-8"))
    }
    assert len({row["parent_generation"] for row in rows}) == 1
    assert len(rows[0]["parent_generation"]) == 64
    assert len({row["parser_version"] for row in rows}) == 1
    assert rows[0]["parser_version"] >= 1


def test_allowed_unit_refs_are_applied_before_top_k(tmp_path: Path) -> None:
    _write_page(
        tmp_path,
        """\
- [config] needle needle needle needle ^first
- [config] needle with a deliberately longer lower-ranked body ^second
""",
    )
    all_hits = lexstore.search_semantic_units(
        tmp_path,
        "needle",
        k=10,
        scope="kb",
    )
    assert all_hits is not None and len(all_hits) == 2
    allowed_ref = all_hits[1].unit_ref

    filtered = lexstore.search_semantic_units(
        tmp_path,
        "needle",
        k=1,
        scope="kb",
        allowed_unit_refs={allowed_ref},
    )
    assert filtered is not None
    assert [hit.unit_ref for hit in filtered] == [allowed_ref]


def test_parent_update_replaces_all_unit_rows_in_one_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _write_page(
        tmp_path,
        """\
- [config] oldtoken ^old
- [rule] survivor ^survivor
""",
    )
    _seed(tmp_path, [page])
    lexstore.ensure_fresh(tmp_path)
    assert lexstore.search_semantic_units(tmp_path, "oldtoken", k=10, scope="kb")
    before = _rows(tmp_path)
    before_generation = before[0]["parent_generation"]

    page = _write_page(tmp_path, "- [rule] newtoken ^new\n")
    freshness.on_files_changed(tmp_path, changed=[page])
    lexstore.upsert_after_write(tmp_path, [page])
    current_triple = freshness.triple(tmp_path, "kb")

    assert lexstore.search_semantic_units(tmp_path, "oldtoken", k=10, scope="kb") == []
    assert (
        lexstore.search_semantic_units(
            tmp_path,
            "",
            k=10,
            categories=["config"],
            scope="kb",
            freshness=current_triple,
        )
        == []
    )
    current = lexstore.search_semantic_units(tmp_path, "newtoken", k=10, scope="kb")
    assert current is not None and [hit.category for hit in current] == ["rule"]
    after = _rows(tmp_path)
    assert len(after) == 1
    assert after[0]["parent_generation"] != before_generation

    # Force the replacement insert to abort after the parent delete. SQLite
    # must roll the transaction back, retaining the last complete generation.
    conn = sqlite3.connect(lexstore.lexical_path(tmp_path))
    try:
        conn.execute(
            "CREATE TRIGGER reject_broken_generation BEFORE INSERT ON semantic_units "
            "WHEN NEW.content = 'broken generation' "
            "BEGIN SELECT RAISE(ABORT, 'forced unit insert failure'); END"
        )
        conn.commit()
    finally:
        conn.close()
    page = _write_page(tmp_path, "- [rule] broken generation ^broken\n")
    find_module.clear_cache()
    monkeypatch.setattr(lexstore, "_schedule_repair", lambda _root, **_kwargs: None)
    assert lexstore.get_store(tmp_path).upsert_paths([page]) is False
    assert [row["content"] for row in _rows(tmp_path)] == ["newtoken"]


def test_parent_delete_removes_every_lexical_unit_row(tmp_path: Path) -> None:
    page = _write_page(tmp_path, "- [config] remove me ^gone\n")
    _seed(tmp_path, [page])
    lexstore.ensure_fresh(tmp_path)
    assert lexstore.search_semantic_units(tmp_path, "remove", k=10, scope="kb")

    page.unlink()
    freshness.on_files_changed(tmp_path, deleted=[page])
    lexstore.delete_after_remove(tmp_path, ["Knowledge Base/Notes/units.md"])
    current_triple = freshness.triple(tmp_path, "kb")

    assert _rows(tmp_path) == []
    assert (
        lexstore.search_semantic_units(
            tmp_path,
            "",
            k=10,
            categories=["config"],
            scope="kb",
            freshness=current_triple,
        )
        == []
    )


def test_in_process_unit_rung_matches_the_catalogue_for_cjk_and_folded_queries(
    tmp_path: Path,
) -> None:
    """The unit lane trusts indexed scores only when the in-process rung finds
    the same match set; tokenizer v2 must keep the two sides in step."""
    from types import SimpleNamespace

    contents = {
        "tower": "東京タワーの高さ",
        "minutes": "会議の議事録",
        "delivery": "Zölvarn prüft die Lieferung",
        "plain": "Zolvarn plans the rollout",
    }
    path = _write_page(
        tmp_path,
        "".join(f"- [config] {text} ^{key}\n" for key, text in contents.items()),
    )
    _seed(tmp_path, [path])
    lexstore.ensure_fresh(tmp_path)
    records = {
        key: (None, SimpleNamespace(content=text), index)
        for index, (key, text) in enumerate(contents.items())
    }
    for query, expected in (
        ("東京タワー", {"tower"}),
        ("議事録", {"minutes"}),
        ("zolvarn", {"delivery", "plain"}),
        ("Zölvarn", {"delivery"}),
    ):
        hits = lexstore.search_semantic_units(tmp_path, query, k=10, scope="kb")
        assert hits is not None
        indexed = {
            key for hit in hits for key, text in contents.items() if text in hit.content
        }
        assert indexed == expected, query
        assert find_module._unit_text_match_refs(records, query) == expected, query
        assert set(find_module._python_unit_scores(records, query)) == expected, query


def test_native_admitted_unit_ranking_keeps_the_corpus_outside_the_candidate_filter(store_served, monkeypatch):  # noqa: F811
    """An unrelated admitted unit can move a score, while a withheld unit cannot enter the ranked window."""
    from evermatter import catalogue_native
    from evermatter import catalogue_read_model as crm
    from evermatter.governance.principal import request_scope
    from evermatter.vault_store import read, write

    pytest.importorskip("evermatter_native")
    assert catalogue_native.companion() is not None
    root = store_served
    store = lexstore.get_store(root)
    board = "Knowledge Base/Notes/Board.md"
    inventory = "Knowledge Base/Notes/Inventory.md"
    restricted = "Knowledge Base/Notes/Restricted.md"

    def note(path, lines, tags=""):
        return write.PagePut(path, f"---\ntype: note\n{tags}---\n\n{lines}\n".encode())

    store_commit(root, puts=(
        note(board, "- [config] Semaphore semaphore lantern ^signal\n"
                    "- [config] Semaphore at the harbor gate ^gate\n"
                    "- [config] 東京タワーの高さ ^tower"),
        note(inventory, "- [rule] A quiet hillside ^reference"),
        note(restricted, "- [config] Semaphore semaphore semaphore ^private", "tags: [secret]\n"),
    ))

    def search(mode, allowed_refs=None, limit=2, query="semaphore semaphore"):
        monkeypatch.setenv(crm.ENV, mode)
        if mode != crm.OFF:
            settled(root)
        with request_scope(EXTERNAL), read.request_snapshot(root), store._query_connection() as conn:
            parents = find_module.FreshnessSnapshot(root).admitted_paths("kb", find_module.caller_admission(root))
            assert {board, inventory} <= set(parents)
            assert restricted not in parents
            if mode == crm.NATIVE:
                assert isinstance(parents, crm.AdmittedSet) and crm.uses_native(parents.model)
            statements = []
            conn.set_trace_callback(statements.append)
            try:
                answer = lexstore.search_semantic_units_result(
                    root, query, limit, categories=["config"], rank_query=True,
                    allowed_unit_refs=allowed_refs, allowed_parent_paths=parents,
                    admitted_parent_paths=parents, released_parent_paths=parents,
                )
            finally:
                conn.set_trace_callback(None)
        assert answer.readiness.complete
        assert answer.value
        return answer.value, any("UNIT_FTS MATCH" in statement.upper() for statement in statements)

    def compare(actual, expected):
        assert [hit.unit_ref for hit in actual] == [hit.unit_ref for hit in expected]
        assert [hit.lexical_score for hit in actual] == pytest.approx(
            [hit.lexical_score for hit in expected], rel=1e-9, abs=1e-15,
        )
        assert all(hit.parent_path == board for hit in actual)

    original, used_match = search(crm.OFF)
    assert used_match and len(original) == 2
    native, used_match = search(crm.NATIVE)
    assert not used_match
    compare(native, original)
    assert crm.status(root)["bytes_by_structure"]["unit_postings"] > 0
    selected = {original[-1].unit_ref}
    limited, used_match = search(crm.NATIVE, allowed_refs=selected, limit=1)
    assert not used_match
    compare(limited, original[-1:])

    today_cjk, _used_match = search(crm.OFF, query="東京タワー")
    native_cjk, used_match = search(crm.NATIVE, query="東京タワー")
    assert not used_match
    compare(native_cjk, today_cjk)

    def engine_error(*_args, **_kwargs):
        raise ValueError("unit scorer rejected the selected rows")

    with monkeypatch.context() as broken:
        broken.setattr(catalogue_native.Counts, "rank", engine_error)
        fallback, used_match = search(crm.NATIVE)
    assert used_match
    compare(fallback, original)

    store_commit(root, puts=(note(inventory, "- [rule] Semaphore announces a storm ^reference"),))
    changed, used_match = search(crm.NATIVE)
    assert not used_match
    expected, _ = search(crm.OFF)
    compare(changed, expected)
    assert {hit.lexical_score for hit in changed} != {hit.lexical_score for hit in original}

    parity, used_match = search(crm.PARITY)
    assert used_match
    compare(parity, expected)

    monkeypatch.setenv(crm.MAX_BYTES_ENV, str(sum(settled(root).base_sizes().values())))
    capped, _ = search(crm.NATIVE)
    compare(capped, expected)
    after = crm.status(root)
    assert after["key_evictions"] and not after["bytes_by_structure"].get("unit_postings", 0)
