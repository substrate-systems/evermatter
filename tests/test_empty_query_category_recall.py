"""Task 1.2 — RED: empty-query direct eligible-path iteration + emission parity.

Pins OpenSpec change ``restore-indexed-category-recall`` decision 3 and the
spec *Empty-Query Category Recall Avoids A Corpus Walk*:

* an empty query against a complete catalog and a safe indexed category plan
  iterates the catalog's eligible parents directly — no Markdown scope walk;
* a non-empty query intersects text candidates with those eligible paths
  without walking the scope merely to rediscover category candidates;
* navigation, access policy, and scene-frame emitted-parent rules stay enforced
  through the indexed path, matching the full-scan oracle.

RED today because ``find`` resolves ``eligible_paths`` via
``_eligible_filter_paths``, which walks and parses every Markdown parent
whenever the plan carries a unit (category/kind) predicate.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from evermatter import find as find_module
from evermatter import freshness, lexstore
from evermatter.structured_filters import compile_filter

needs_fts5 = pytest.mark.skipif(
    not lexstore.fts5_available(), reason="this SQLite build lacks FTS5"
)


@pytest.fixture(autouse=True)
def _fresh_state() -> Any:
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    freshness.clear()
    yield
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    freshness.clear()


def _write_note(root: Path, rel_path: str, body: str, *, status: str = "active") -> Path:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    page_id = uuid.uuid5(uuid.NAMESPACE_URL, f"empty-query-category:{rel_path}")
    path.write_text(
        "---\n"
        "type: insight\n"
        f"title: {path.stem}\n"
        f"exomem_id: {page_id}\n"
        f"status: {status}\n"
        "updated: 2026-07-22\n"
        "---\n\n"
        f"# {path.stem}\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def _seed_live_freshness(root: Path, paths: list[Path]) -> None:
    vault_entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    kb_entries = [
        entry for entry in vault_entries if Path(entry[0]).is_relative_to(root / "Knowledge Base")
    ]
    freshness.seed(root, "kb", kb_entries)
    freshness.seed(root, "vault", vault_entries)


def _forbid_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("indexed category recall must not walk the Markdown scope")

    monkeypatch.setattr(find_module, "_walk_md", forbidden)


@needs_fts5
def test_empty_query_category_hydrates_eligible_parents_without_a_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _write_note(
        tmp_path,
        "Knowledge Base/Notes/eligible.md",
        "- [config] eligible parent ^eligible",
    )
    pages = [target]
    for index in range(20):
        pages.append(
            _write_note(
                tmp_path,
                f"Knowledge Base/Notes/other-{index:03d}.md",
                f"- [observation] not a config candidate {index} ^o{index}",
            )
        )
    _seed_live_freshness(tmp_path, pages)
    lexstore.ensure_fresh(tmp_path)
    _forbid_walk(monkeypatch)

    hits = find_module.find(
        tmp_path,
        query="",
        scope="kb-only",
        mode="keyword",
        graph=False,
        result_level="page",
        categories=["config"],
        limit=20,
    )

    assert [hit.path for hit in hits] == ["Knowledge Base/Notes/eligible.md"]


@needs_fts5
def test_nonempty_query_intersects_text_candidates_with_eligible_paths_no_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _write_note(
        tmp_path,
        "Knowledge Base/Notes/needle-config.md",
        "- [config] shared needle marker ^needle",
    )
    # Same needle, wrong category — must be excluded by the category seed.
    other = _write_note(
        tmp_path,
        "Knowledge Base/Notes/needle-rule.md",
        "- [rule] shared needle marker ^rule",
    )
    _seed_live_freshness(tmp_path, [target, other])
    lexstore.ensure_fresh(tmp_path)
    _forbid_walk(monkeypatch)
    opened: list[str] = []
    original_get = find_module._CACHE.get

    def observed_get(path: Path, root: Path) -> Any:
        opened.append(path.relative_to(root).as_posix())
        return original_get(path, root)

    monkeypatch.setattr(find_module._CACHE, "get", observed_get)

    hits = find_module.find(
        tmp_path,
        query="needle marker",
        scope="kb-only",
        mode="keyword",
        graph=False,
        result_level="page",
        categories=["config"],
        limit=20,
    )

    assert [hit.path for hit in hits] == ["Knowledge Base/Notes/needle-config.md"]
    assert "Knowledge Base/Notes/needle-rule.md" not in opened


@needs_fts5
def test_empty_query_category_recall_emits_parent_and_enforces_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scene-frame child candidate emits its parent video through the indexed
    path, and navigation files never surface — exactly the scan oracle's rules,
    without a corpus walk."""
    parent = tmp_path / "Knowledge Base" / "Evidence" / "clip.mp4.md"
    child = tmp_path / "Knowledge Base" / "Evidence" / "clip.mp4.frames" / "frame.jpg.md"
    nav = tmp_path / "Knowledge Base" / "Evidence" / "index.md"
    parent.parent.mkdir(parents=True, exist_ok=True)
    child.parent.mkdir(parents=True, exist_ok=True)
    parent.write_text(
        "---\ntype: source\nstatus: active\nmedia_type: video\n"
        f"exomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, 'clip-parent')}\n"
        "updated: 2026-07-22\n---\n# Clip\n\n- [config] parent-level candidate ^clip\n",
        encoding="utf-8",
    )
    child.write_text(
        "---\ntype: source\nparent_media: Knowledge Base/Evidence/clip.mp4\n"
        "media_type: image\nstatus: active\n"
        f"exomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, 'clip-frame')}\n"
        "updated: 2026-07-22\n---\n# Frame\n\n- [config] frame-level candidate ^frame\n",
        encoding="utf-8",
    )
    nav.write_text(
        "---\ntype: source\nstatus: active\n---\n# Index\n\n- [config] navigation noise ^nav\n",
        encoding="utf-8",
    )
    _seed_live_freshness(tmp_path, [parent, child, nav])
    lexstore.ensure_fresh(tmp_path)
    _forbid_walk(monkeypatch)

    hits = find_module.find(
        tmp_path,
        query="",
        scope="kb-only",
        mode="keyword",
        graph=False,
        result_level="page",
        categories=["config"],
        limit=20,
    )
    paths = {hit.path for hit in hits}

    # The frame child collapses onto its emitted parent video; the navigation
    # file is excluded regardless of its matching category unit.
    assert "Knowledge Base/Evidence/clip.mp4.md" in paths
    assert "Knowledge Base/Evidence/clip.mp4.frames/frame.jpg.md" not in paths
    assert "Knowledge Base/Evidence/index.md" not in paths


@needs_fts5
def test_a_navigation_page_holds_no_hit_when_stored_metadata_is_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A label that folds to no valid category sends the list to the pages themselves. That path skips
    navigation pages as well, so the list and its total stay the same."""
    pages = [
        _write_note(tmp_path, "Knowledge Base/Notes/lamp.md", "- [config] the lamp is green ^lamp"),
        _write_note(tmp_path, "Knowledge Base/Notes/index.md", "- [config] navigation noise ^nav"),
        _write_note(tmp_path, "Knowledge Base/Notes/odd.md", "- [config] a kettle ^kettle\n- [\u0130x] odd ^odd"),
    ]
    _seed_live_freshness(tmp_path, pages)
    lexstore.ensure_fresh(tmp_path)
    fallbacks: list[int] = []
    original = find_module._hydrate_indexed_unit_records

    def observed(*args: Any, **kwargs: Any) -> Any:
        fallbacks.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(find_module, "_hydrate_indexed_unit_records", observed)

    hits = find_module.find(
        tmp_path,
        query="",
        scope="kb-only",
        mode="keyword",
        graph=False,
        result_level="unit",
        categories=["config"],
        limit=20,
    )

    assert fallbacks
    assert sorted(hit.parent_path for hit in hits) == [
        "Knowledge Base/Notes/lamp.md",
        "Knowledge Base/Notes/odd.md",
    ]


@needs_fts5
def test_indexed_empty_query_recall_matches_the_full_scan_oracle(
    tmp_path: Path,
) -> None:
    """The indexed candidate hits equal the canonical full-scan eligibility
    oracle (``_eligible_filter_paths``) for the same safe category plan."""
    pages = [
        _write_note(tmp_path, "Knowledge Base/Notes/a.md", "- [config] alpha ^a"),
        _write_note(tmp_path, "Knowledge Base/Notes/b.md", "- [config] bravo ^b"),
        _write_note(tmp_path, "Knowledge Base/Notes/c.md", "- [rule] charlie ^c"),
    ]
    _seed_live_freshness(tmp_path, pages)
    lexstore.ensure_fresh(tmp_path)

    oracle = find_module._eligible_filter_paths(
        tmp_path,
        scope="kb",
        plan=compile_filter({"unit.category": {"$eq": "config"}}),
    )
    hits = find_module.find(
        tmp_path,
        query="",
        scope="kb-only",
        mode="keyword",
        result_level="page",
        categories=["config"],
        limit=20,
    )

    assert {hit.path for hit in hits} == {
        path for path in oracle if path.endswith(("a.md", "b.md"))
    }
    assert {hit.path for hit in hits} == {
        "Knowledge Base/Notes/a.md",
        "Knowledge Base/Notes/b.md",
    }


@needs_fts5
def test_nonempty_frame_text_inherits_parent_category_without_a_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text hit on a frame remains eligible when the emitted video parent,
    rather than the child itself, owns the requested category."""
    parent = tmp_path / "Knowledge Base" / "Evidence" / "clip.mp4.md"
    child = tmp_path / "Knowledge Base" / "Evidence" / "clip.mp4.frames" / "frame.jpg.md"
    parent.parent.mkdir(parents=True, exist_ok=True)
    child.parent.mkdir(parents=True, exist_ok=True)
    parent.write_text(
        "---\ntype: source\nstatus: active\nmedia_type: video\n"
        f"exomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, 'query-parent')}\n"
        "updated: 2026-07-22\n---\n# Clip\n\n- [config] parent category ^parent\n",
        encoding="utf-8",
    )
    child.write_text(
        "---\ntype: source\nparent_media: Knowledge Base/Evidence/clip.mp4\n"
        "media_type: image\nstatus: active\n"
        f"exomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, 'query-frame')}\n"
        "updated: 2026-07-22\n---\n# Frame\n\n"
        "- [observation] unique telescope needle on the frame ^frame\n",
        encoding="utf-8",
    )
    _seed_live_freshness(tmp_path, [parent, child])
    lexstore.ensure_fresh(tmp_path)
    _forbid_walk(monkeypatch)

    hits = find_module.find(
        tmp_path,
        query="unique telescope needle",
        scope="kb-only",
        mode="keyword",
        graph=False,
        result_level="page",
        categories=["config"],
        limit=20,
    )

    assert [hit.path for hit in hits] == ["Knowledge Base/Evidence/clip.mp4.md"]


# --- A complete list: search_memory's unit filter search counts and pages every match ----------

_GOAL_FILTER = {"unit.category": {"$eq": "config"}}


def _listing_vault(tmp_path: Path, pages: int, units: int) -> Path:
    """A vault of `pages` pages, each holding `units` config units and one rule unit; page `n` is
    updated on day `n`, so the newest page lists first."""
    from conftest import initialize_vault_state_offline

    vault = tmp_path / "listing"
    vault.mkdir()
    initialize_vault_state_offline(vault, source="complete list fixture")
    for page in range(pages):
        _write_listing_page(vault, page, units, updated=f"2026-{1 + page // 28:02d}-{1 + page % 28:02d}")
    _refresh_catalog(vault)
    return vault


def _write_listing_page(vault: Path, page: int, units: int, *, updated: str) -> None:
    body = "\n".join(f"- [config] listed p{page:03d} u{unit} ^p{page:03d}u{unit}" for unit in range(units))
    path = vault / "Knowledge Base" / "Notes" / f"listed-{page:03d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    page_id = uuid.uuid5(uuid.NAMESPACE_URL, f"complete-list:{page}")
    path.write_text(
        f"---\ntype: insight\ntitle: listed {page:03d}\nexomem_id: {page_id}\nstatus: active\n"
        f"updated: {updated}\n---\n\n# listed {page:03d}\n\n{body}\n- [rule] other p{page:03d} ^r{page:03d}\n",
        encoding="utf-8",
    )


def _refresh_catalog(vault: Path) -> None:
    _seed_live_freshness(vault, sorted(vault.rglob("*.md")))
    lexstore.ensure_fresh(vault)
    find_module.clear_cache()


def _search_page(vault: Path, *, limit: int, more: str | None = None, filters: dict | None = None) -> dict:
    from evermatter import commands

    return commands.op_ask_memory(
        vault, query="", filters=filters or _GOAL_FILTER, scope="kb-only", mode="keyword",
        limit=limit, continuation=more, graph=False,
    )


def _labels(reply: dict) -> list[str]:
    return [hit["excerpt"].removeprefix("listed ") for hit in reply["hits"]]


def _expected_order(pages: int, units: int) -> list[str]:
    return [f"p{page:03d} u{unit}" for page in reversed(range(pages)) for unit in range(units)]


def _walk(vault: Path, *, limit: int) -> tuple[list[str], list[dict]]:
    """Every page of the list, following each reply's continuation."""
    seen: list[str] = []
    replies: list[dict] = []
    more = None
    while True:
        reply = _search_page(vault, limit=limit, more=more)
        replies.append(reply)
        seen.extend(_labels(reply))
        more = reply.get("continuation")
        if more is None:
            return seen, replies


def _token(payload: bytes) -> str:
    import base64

    return "ul1." + base64.b32encode(payload).decode("ascii").rstrip("=").lower()


@needs_fts5
def test_a_cut_list_reports_its_total_and_keeps_todays_first_page(tmp_path: Path) -> None:
    """Catches a total that counts fewer than match or claims an exact count it did not check, a
    first line that is not an outcome, and a first page that differs from the plain search."""
    vault = _listing_vault(tmp_path, pages=12, units=2)
    plain = find_module.find(
        vault, query="", filters=_GOAL_FILTER, scope="kb-only", mode="keyword", graph=False, limit=5,
    )
    find_module.clear_cache()

    reply = _search_page(vault, limit=5)

    assert [hit["excerpt"] for hit in reply["hits"]] == [hit.excerpt for hit in plain]
    # The store counts the candidates without opening them: no fewer than match, so "up to".
    assert (reply["total"], reply["total_exact"]) == (24, False)
    assert reply["user_summary"] == "Found 5 of up to 24 matches."
    move = reply["next_action"]
    assert (move["state"], move["tool"]) == ("more_results", "search_memory")
    assert "more set to this reply's continuation for the next page." in move["say"]
    whole = _search_page(vault, limit=50)
    assert (whole["user_summary"], whole["total"], whole["total_exact"], "continuation" in whole) == (
        "Found 24 matches.", 24, True, False,
    )


@needs_fts5
def test_paging_past_one_hundred_returns_every_match_once_in_order(tmp_path: Path) -> None:
    """Catches the 100-hit ceiling, a page that repeats or skips a unit, and a page out of order."""
    vault = _listing_vault(tmp_path, pages=46, units=5)

    seen, replies = _walk(vault, limit=100)

    assert seen == _expected_order(46, 5)
    assert [(reply["user_summary"], reply["total_exact"]) for reply in replies] == [
        ("Found 100 of up to 230 matches.", False),
        ("Showing matches 101 to 200 of up to 230.", False),
        # The last page read to the list's end, so its count is checked.
        ("Showing matches 201 to 230 of 230.", True),
    ]


@needs_fts5
def test_a_keyword_query_lists_every_literal_match_with_an_exact_total(tmp_path: Path) -> None:
    """Catches a keyword search that loses the complete list, or pages it out of order."""
    vault = _listing_vault(tmp_path, pages=8, units=3)
    more = None
    seen: list[str] = []
    while True:
        reply = commands_op_ask(vault, query="u1", limit=3, more=more)
        seen.extend(_labels(reply))
        more = reply.get("continuation")
        if more is None:
            break

    assert (reply["total"], reply["total_exact"]) == (8, True)
    assert seen == [f"p{page:03d} u1" for page in reversed(range(8))]


def commands_op_ask(vault: Path, *, query: str, limit: int, mode: str = "keyword", more: str | None = None) -> dict:
    from evermatter import commands

    return commands.op_ask_memory(
        vault, query=query, filters=_GOAL_FILTER, scope="kb-only", mode=mode, limit=limit,
        continuation=more, graph=False,
    )


@needs_fts5
@pytest.mark.parametrize("mode", ["hybrid", "vector"])
def test_a_ranked_search_gives_no_total_and_pages_by_rank(tmp_path: Path, mode: str) -> None:
    """Catches a ranked search that reports the whole category as its matches, or that cannot reach
    past its first page: its order has no key to count by, so it continues as a ranked search."""
    vault = _listing_vault(tmp_path, pages=6, units=2)

    first = commands_op_ask(vault, query="listed", limit=2, mode=mode)
    second = commands_op_ask(vault, query="listed", limit=2, mode=mode, more=first["continuation"])

    assert {"total", "total_exact"}.isdisjoint(first) and {"total", "total_exact"}.isdisjoint(second)
    assert first["user_summary"] == "Found 2 matches; more may match."
    assert first["continuation"].startswith("rp1.") and first["next_action"]["state"] == "more_results"
    assert second["user_summary"].startswith("Found 2 more matches, 3 to 4;")
    assert set(_labels(first)).isdisjoint(_labels(second))


@needs_fts5
def test_a_category_with_no_match_keeps_its_miss_move(tmp_path: Path) -> None:
    """Catches an empty first page of a list, `total: 0`, losing the move that says nothing matched."""
    vault = _listing_vault(tmp_path, pages=3, units=1)

    reply = _search_page(vault, limit=5, filters={"unit.category": {"$eq": "goal"}})

    assert (reply["hits"], reply["total"], reply["user_summary"]) == ([], 0, "Found no matches.")
    assert reply["next_action"]["state"] == "search_miss"


@needs_fts5
def test_a_continued_page_opens_only_the_pages_it_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a continued page that reads every parent before its cursor: its work must not grow
    with how far into the list it is."""
    vault = _listing_vault(tmp_path, pages=46, units=5)
    opened: list[str] = []
    unit_metadata = find_module._unit_metadata_records

    def counted(vault_root: Path, parent_paths: Any, **kwargs: Any) -> Any:
        # Pass-through: the real read runs; this only notes which parents a page reads.
        opened.extend(parent_paths)
        return unit_metadata(vault_root, parent_paths, **kwargs)

    first = _search_page(vault, limit=10)
    find_module.clear_cache()
    monkeypatch.setattr(find_module, "_unit_metadata_records", counted)
    deep = _search_page(vault, limit=10, more=first["continuation"])
    for _ in range(18):
        deep = _search_page(vault, limit=10, more=deep["continuation"])
    opened.clear()
    last = _search_page(vault, limit=10, more=deep["continuation"])

    assert last["offset"] == 200 and len(last["hits"]) == 10
    # Ten units live on two or three pages; a page reads those and at most one more, never the 41 before.
    assert len(set(opened)) <= 4, sorted(set(opened))


@needs_fts5
def test_a_save_between_pages_continues_after_the_last_unit_shown_and_says_so(tmp_path: Path) -> None:
    """Catches a continued page that hides that the memory changed under it."""
    vault = _listing_vault(tmp_path, pages=6, units=2)
    first = _search_page(vault, limit=4)
    # The oldest page is saved again with today's date: it moves ahead of the cursor.
    _write_listing_page(vault, 0, 2, updated="2026-12-23")
    _refresh_catalog(vault)

    second = _search_page(vault, limit=4, more=first["continuation"])
    third = _search_page(vault, limit=4, more=second["continuation"])

    assert _labels(first) == ["p005 u0", "p005 u1", "p004 u0", "p004 u1"]
    # The moved page falls before the saved key.
    assert _labels(second) + _labels(third) == ["p003 u0", "p003 u1", "p002 u0", "p002 u1", "p001 u0", "p001 u1"]
    assert (second["list_changed"], third["list_changed"]) == (True, True)
    assert second["user_summary"] == (
        "Showing matches 5 to 8 of up to 12. The memory changed since the first page, "
        "so matches may repeat or be missing."
    )
    assert second["next_action"]["state"] == "more_results"
    assert second["next_action"]["say"].endswith(
        "Search again without more to get the whole list."
    )
    # The last page has nothing to continue, so its move is only the way to include the moved unit.
    assert "continuation" not in third and third["next_action"]["state"] == "list_changed"
    assert third["next_action"]["say"].startswith("The memory changed since the first page.")
    unchanged = _search_page(vault, limit=4, more=_search_page(vault, limit=4)["continuation"])
    assert "list_changed" not in unchanged


@needs_fts5
def test_a_backdated_match_can_repeat_and_the_new_search_gives_the_whole_list(tmp_path: Path) -> None:
    from evermatter import read_door_search, read_engine_client, read_engine_search_state

    vault = _listing_vault(tmp_path, pages=3, units=1)
    first = _search_page(vault, limit=1)
    _write_listing_page(vault, 2, 1, updated="2025-12-31")
    _refresh_catalog(vault)

    second = _search_page(vault, limit=1, more=first["continuation"])
    third = _search_page(vault, limit=1, more=second["continuation"])
    last = _search_page(vault, limit=1, more=third["continuation"])

    assert _labels(first) == _labels(last) == ["p002 u0"]
    assert last["list_changed"] is True
    assert "matches may repeat or be missing" in last["user_summary"]
    assert last["next_action"]["say"].endswith("without more to get the whole list.")
    labels, _ = _walk(vault, limit=1)
    assert labels == ["p001 u0", "p000 u0", "p002 u0"]

    frame = read_engine_search_state._paging(None)
    assert json.loads(frame["list_changed"]) == last["next_action"]
    engine_reply = read_engine_client.EngineReply(
        status="served", reason=None, reply={**last, "user_summary": "The worker's first line."},
    )
    assert read_door_search.packed(vault, engine_reply, [], {}, None) == last


@needs_fts5
def test_a_continuation_from_another_search_is_refused_naming_what_to_change(tmp_path: Path) -> None:
    """Catches a continuation that silently pages a different search."""
    from evermatter import cli_ops

    vault = _listing_vault(tmp_path, pages=6, units=2)
    token = _search_page(vault, limit=4)["continuation"]

    with pytest.raises(cli_ops.OpError) as refused:
        _search_page(vault, limit=4, more=token, filters={"unit.category": {"$eq": "rule"}})

    assert refused.value.code == "INVALID_CONTINUATION"
    assert refused.value.message == "This more value continues a different search."
    assert "same arguments as the first call" in refused.value.remediation


@needs_fts5
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(b"[" * 100_000 + b"]" * 100_000, id="nested"),
        pytest.param(b'{"v":1,"pad":"' + b"a" * 200_000 + b'"}', id="oversized"),
        pytest.param(b"not json", id="garbage"),
    ],
)
def test_a_malformed_continuation_is_refused_as_not_returned(tmp_path: Path, payload: bytes) -> None:
    """Catches a crafted more value that crashes the search (deep nesting, a decompression bomb)
    instead of getting the one refusal that says what to send."""
    from evermatter import cli_ops

    vault = _listing_vault(tmp_path, pages=2, units=1)

    with pytest.raises(cli_ops.OpError) as refused:
        _search_page(vault, limit=1, more=_token(payload))

    assert (refused.value.code, refused.value.message) == (
        "INVALID_CONTINUATION", "more is not a value that search_memory returned.",
    )


@needs_fts5
def test_a_guest_and_the_find_tool_keep_their_ordinary_reply(tmp_path: Path) -> None:
    """Catches a count or a continuation reaching a caller that may be withheld pages, or a reader
    other than search_memory."""
    from evermatter import commands
    from evermatter.governance.principal import RequestPrincipal, request_scope

    vault = _listing_vault(tmp_path, pages=6, units=2)

    found = commands.op_find(vault, query="", filters=_GOAL_FILTER, scope="kb-only", mode="keyword", limit=4)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        guest = _search_page(vault, limit=4)

    for reply in (found, guest):
        envelope = reply if isinstance(reply, dict) else {"hits": reply}
        assert {"total", "total_exact", "continuation"}.isdisjoint(envelope)


@needs_fts5
def test_a_continuation_passes_the_egress_credential_scrubber_unchanged(tmp_path: Path) -> None:
    """Catches a continuation that the reply's credential scrubber replaces with its notice, which
    leaves the agent nothing to send back."""
    from evermatter.governance import scrubber

    vault = _listing_vault(tmp_path, pages=6, units=2)
    reply = _search_page(vault, limit=4)

    scrubbed, blocked = scrubber.scrub_value(reply)

    assert (scrubbed["continuation"], blocked) == (reply["continuation"], False)
