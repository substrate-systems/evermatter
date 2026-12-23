"""search_memory's ranked searches: an honest first line for a cut page, and the next page.

A ranked search has no true total, so a full page says that more may match and hands back a
`more` value; later pages cut the deep ranking without the hits already shown. Each test names
the one failure that only it catches.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from evermatter import cli_ops, commands, freshness, lexstore, ranked_paging
from evermatter import find as find_module

needs_fts5 = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")

_CONTINUE = "with the same arguments and more set to this reply's continuation for the next"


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


def _lantern_vault(tmp_path: Path, pages: int, *, others: int = 0) -> Path:
    """`pages` notes that mention lanterns, a different number of times each, and `others` that do not."""
    from conftest import initialize_vault_state_offline

    vault = tmp_path / "lanterns"
    vault.mkdir()
    initialize_vault_state_offline(vault, source="ranked paging fixture")
    for page in range(pages):
        _write_note(vault, f"lamp-{page:03d}", " ".join(["lantern"] * (1 + page % 7)) + f" shelf {page}")
    for page in range(others):
        _write_note(vault, f"harbor-{page:03d}", f"harbor rope {page}")
    _refresh(vault)
    return vault


def _write_note(vault: Path, name: str, body: str) -> None:
    path = vault / "Knowledge Base" / "Notes" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    page_id = uuid.uuid5(uuid.NAMESPACE_URL, f"ranked-paging:{name}")
    path.write_text(
        f"---\ntype: insight\ntitle: {name}\nexomem_id: {page_id}\nstatus: active\nupdated: 2026-11-02\n---\n\n"
        f"# {name}\n\n{body}\n",
        encoding="utf-8",
    )


def _refresh(vault: Path) -> None:
    paths = sorted(vault.rglob("*.md"))
    entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    freshness.seed(vault, "kb", [entry for entry in entries if Path(entry[0]).is_relative_to(vault / "Knowledge Base")])
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    find_module.clear_cache()


def _search(vault: Path, *, limit: int, more: str | None = None, query: str = "lantern") -> dict:
    return commands.op_ask_memory(
        vault, query=query, result_level="page", scope="kb-only", mode="keyword", limit=limit,
        continuation=more, graph=False, rerank=False,
    )


def _names(reply: dict) -> list[str]:
    return [Path(hit["path"]).stem for hit in reply["hits"]]


def _deep_ranking(vault: Path, query: str = "lantern") -> list[str]:
    """The ranking a continued page cuts from: the same search at the deepest limit."""
    find_module.clear_cache()
    return _names(_search(vault, limit=ranked_paging.POOL_DEPTH, query=query))


@needs_fts5
def test_later_pages_continue_page_one_with_no_repeat_and_no_gap(tmp_path: Path) -> None:
    """Catches a continued page that repeats a hit already shown or skips one of the ranking."""
    vault = _lantern_vault(tmp_path, pages=30, others=4)
    first = _search(vault, limit=7)
    pages, summaries, more = [], [], first["continuation"]
    while more is not None:
        reply = _search(vault, limit=7, more=more)
        pages.append(_names(reply))
        summaries.append(reply["user_summary"].split(";")[0])
        more = reply.get("continuation")

    later = [name for page in pages for name in page]
    assert later == [name for name in _deep_ranking(vault) if name not in _names(first)]
    assert sorted(_names(first) + later) == [f"lamp-{page:03d}" for page in range(30)]
    assert summaries == [
        "Found 7 more matches, 8 to 14", "Found 7 more matches, 15 to 21", "Found 7 more matches, 22 to 28",
        "Found 2 more matches, 29 to 30",
    ]
    assert reply["user_summary"] == "Found 2 more matches, 29 to 30; these are the last."
    assert reply["more_may_match"] is False and "continuation" not in reply
    # Past the last match there is nothing to do next, and no miss to report.
    assert "next_action" not in reply


@needs_fts5
def test_a_full_page_says_more_may_match_without_a_count(tmp_path: Path) -> None:
    """Catches the first line that counts only the hits returned ("Found 5 matches.") when more match."""
    vault = _lantern_vault(tmp_path, pages=30)

    reply = _search(vault, limit=5)

    assert reply["user_summary"] == "Found 5 matches; more may match."
    move = reply["next_action"]
    assert (move["state"], move["tool"]) == ("more_results", "search_memory")
    assert move["say"].startswith("More may match. Call ") and move["say"].endswith(f"{_CONTINUE} 5.")
    assert (reply["more_may_match"], "total" in reply, "offset" in reply) == (True, False, False)
    assert reply["continuation"].startswith("rp1.")


@needs_fts5
def test_a_page_that_holds_every_match_keeps_its_plain_count(tmp_path: Path) -> None:
    """Catches a "more may match" or a continuation on a reply that already holds every match."""
    vault = _lantern_vault(tmp_path, pages=3, others=5)

    reply = _search(vault, limit=10)

    assert reply["user_summary"] == "Found 3 matches."
    assert reply.get("next_action", {}).get("state") not in ("more_results", "narrow_search")
    assert not {"continuation", "more_may_match", "offset", "list_changed"} & reply.keys()


@needs_fts5
def test_the_deepest_pool_ends_the_pages_and_says_how_to_find_others(tmp_path: Path) -> None:
    """Catches pages that run past the deepest ranking, or a last page that claims nothing more matches."""
    vault = _lantern_vault(tmp_path, pages=106)
    pool_end = "more may match, but this search cannot show more of them."
    replies = [_search(vault, limit=40)]
    while "continuation" in replies[-1]:
        replies.append(_search(vault, limit=40, more=replies[-1]["continuation"]))

    assert [len(reply["hits"]) for reply in replies] == [40, 40, 20]
    assert replies[-1]["user_summary"] == f"Found 20 more matches, 81 to 100; {pool_end}"
    assert replies[-1]["more_may_match"] is True
    assert replies[-1]["next_action"]["state"] == "narrow_search"
    assert "Narrow the query or add a filter" in replies[-1]["next_action"]["say"]
    deepest = _search(vault, limit=100)
    assert deepest["user_summary"] == f"Found 100 matches; {pool_end}"
    assert "continuation" not in deepest and deepest["next_action"]["state"] == "narrow_search"


@needs_fts5
def test_a_save_between_pages_marks_the_changed_ranking(tmp_path: Path) -> None:
    """Catches a continued page that serves a moved ranking as if it had stood still."""
    vault = _lantern_vault(tmp_path, pages=20)
    second = _search(vault, limit=5, more=_search(vault, limit=5)["continuation"])
    _write_note(vault, "lamp-new", "lantern lantern lantern lantern lantern lantern lantern lantern")
    _refresh(vault)

    third = _search(vault, limit=5, more=second["continuation"])

    assert third["list_changed"] is True
    assert third["user_summary"].startswith(
        "The ranking changed since the previous page, so a match may repeat or be missing. "
        "Found 5 more matches, 12 to 16; more may match."
    )
    assert third["next_action"]["say"].endswith("To start over, search again without more.")
    # The page resumes after the last hit shown, in the ranking as it stands now; the new note
    # ranks above that point, so this walk misses it, as the first line says it may.
    ranking = _deep_ranking(vault)
    resume = ranking.index(_names(second)[-1]) + 1
    assert _names(third) == ranking[resume:resume + 5]
    assert "list_changed" not in second


@needs_fts5
def test_a_more_value_from_another_search_or_edited_is_refused_naming_what_to_change(tmp_path: Path) -> None:
    """Catches a continuation that silently pages a different search, or an edited one that is served."""
    vault = _lantern_vault(tmp_path, pages=12, others=12)
    token = _search(vault, limit=4)["continuation"]

    with pytest.raises(cli_ops.OpError) as other:
        _search(vault, limit=4, more=token, query="harbor")
    with pytest.raises(cli_ops.OpError) as edited:
        _search(vault, limit=4, more=token[:-6])

    assert (other.value.code, other.value.message) == (
        "INVALID_CONTINUATION", "This more value continues a different search.",
    )
    assert "same arguments as the first call" in other.value.remediation
    assert (edited.value.code, edited.value.message) == (
        "INVALID_CONTINUATION", "more is not a value that search_memory returned.",
    )


@needs_fts5
def test_a_more_value_passes_the_egress_credential_scrubber_unchanged(tmp_path: Path) -> None:
    """Catches a continuation that the reply's credential scrubber replaces, which leaves nothing to send back."""
    from evermatter.governance import scrubber

    vault = _lantern_vault(tmp_path, pages=30)
    first = _search(vault, limit=10)
    second = _search(vault, limit=10, more=first["continuation"])

    for reply in (first, second):
        scrubbed, blocked = scrubber.scrub_value(reply)
        assert (scrubbed["continuation"], blocked) == (reply["continuation"], False)


@needs_fts5
def test_the_legacy_find_tool_keeps_its_reply(tmp_path: Path) -> None:
    """Catches the ranked paging leaking into callers that never asked for it."""
    vault = _lantern_vault(tmp_path, pages=12)

    hits = commands.op_find(vault, query="lantern", result_level="page", scope="kb-only", mode="keyword", limit=4)

    # The plain list it always returned: the same four notes, in the order search_memory ranks them.
    assert isinstance(hits, list)
    assert [Path(hit["path"]).stem for hit in hits] == _names(_search(vault, limit=4))
    assert all("continuation" not in hit and "more_may_match" not in hit for hit in hits)


@needs_fts5
def test_a_guest_keeps_its_ordinary_ranked_reply(tmp_path: Path) -> None:
    """Catches a page boundary or a next page reaching a caller that may be withheld pages."""
    from evermatter.governance.principal import RequestPrincipal, request_scope

    vault = _lantern_vault(tmp_path, pages=12)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        guest = _search(vault, limit=4)

    assert {"more_may_match", "continuation", "offset", "list_changed"}.isdisjoint(guest)
    assert "more may match" not in guest["user_summary"]
    assert guest.get("next_action", {}).get("state") not in ("more_results", "narrow_search")


_PHOTO = {"path": "Photos/a.jpg.md", "media_type": "image", "media_file": "Photos/a.jpg"}


@pytest.mark.parametrize("paging", [
    pytest.param({"more_may_match": True, "continuation": "rp1.x"}, id="ranked"),
    pytest.param({"total": 9, "total_exact": True, "continuation": "ul1.x"}, id="unit-list"),
])
def test_a_shown_photo_leads_a_cut_page_and_the_next_page_stays_in_continuation(paging: dict) -> None:
    """Catches the paging move and the media move overwriting each other by call order: a page
    that shows a photo always offers it, and the same page without one always offers the next page."""
    from evermatter import read_next_action

    with_photo = read_next_action.move({"hits": [_PHOTO], **paging}, search=True)
    without = read_next_action.move({"hits": [{"path": "Notes/lamp.md"}], **paging}, search=True)

    assert with_photo is not None and with_photo["state"] == "media_view"
    assert without is not None and without["state"] == "more_results"


@pytest.mark.parametrize(("packet", "state"), [
    pytest.param({"hits": [], "total": 0, "total_exact": True}, "search_miss", id="empty-first-list"),
    pytest.param({"hits": [], "more_may_match": False}, "search_miss", id="empty-first-ranked"),
    pytest.param({"hits": [], "total": 4, "total_exact": True, "offset": 4}, None, id="list-past-its-end"),
    pytest.param({"hits": [], "more_may_match": False, "offset": 4}, None, id="ranking-past-its-end"),
])
def test_an_empty_page_reports_a_miss_only_on_the_first_page(packet: dict, state: str | None) -> None:
    """Catches an empty first page that loses its search_miss move, or a page past the last match
    that reports a miss for a search that found matches."""
    from evermatter import read_next_action

    move = read_next_action.move(packet, search=True)

    assert (move and move["state"]) == state


@needs_fts5
def test_a_value_that_inflates_past_its_bound_or_nests_deeply_is_refused(tmp_path: Path) -> None:
    """Catches a decoder that inflates a hostile value whole or lets a deeply nested one crash the call."""
    import base64
    import zlib

    vault = _lantern_vault(tmp_path, pages=6)

    def spelled(raw: bytes) -> str:
        return "rp1." + base64.b32encode(zlib.compress(raw, 9)).decode("ascii").rstrip("=").lower()

    for hostile in (spelled(b"0" * 2_000_000)[:4000], spelled(b"[" * 100_000 + b"]" * 100_000),
                    spelled(b'{"v":1,"s":"' + b"0" * 50_000 + b'"}')):
        with pytest.raises(cli_ops.OpError) as refused:
            _search(vault, limit=2, more=hostile)
        assert refused.value.message == "more is not a value that search_memory returned."


@pytest.mark.parametrize(("incomplete", "summary"), [
    pytest.param(False, "Found 2 more matches, 4 to 5; these are the last.", id="whole-run"),
    pytest.param(True, "Found 2 more matches, 4 to 5; more may match, but this search cannot show more of them.",
                 id="degraded-run"),
])
def test_a_degraded_deep_run_never_says_these_are_the_last(incomplete: bool, summary: str) -> None:
    """Catches a deep run that lost a lane or its deadline ending the pages with "these are the last"."""
    from types import SimpleNamespace

    ranking = [SimpleNamespace(path=f"Notes/lamp-{index}.md") for index in range(5)]
    first = ranked_paging.RankedPage(request="r", page_size=3)
    first.first_page(ranking[:3])
    token = ranked_paging.encode(first.next, "r")
    second = ranked_paging.for_request("r", limit=3, continuation=token)
    second.note_pool(len(ranking))

    page = second.page_of(ranking, incomplete=incomplete)
    reply = ranked_paging.reply_fields(second)

    assert [hit.path for hit in page] == ["Notes/lamp-3.md", "Notes/lamp-4.md"]
    assert reply["more_may_match"] is incomplete and "continuation" not in reply
    assert ranked_paging.summary(len(page), reply) == summary
