"""A search without words answers while the catalogue rows of a just-saved page still wait."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import put

from evermatter import commands, find
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import derivation, write

pytestmark = pytest.mark.timeout(300)

FOLDER = "Knowledge Base/Notes/Insights"


def _page(updated: str, *, status: str = "active", title: str = "Harbour note") -> bytes:
    return (
        f"---\ntype: insight\ntitle: {title}\nstatus: {status}\ncreated: 2026-01-01\nupdated: {updated}\n---\n\n"
        f"# {title}\n\nA note about the harbour.\n"
    ).encode()


@pytest.fixture
def waiting(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[CollectionWriter]:  # noqa: F811
    """A store with five dated pages, whose next commits keep their catalogue rows waiting."""
    for day in range(1, 6):
        path = vault / FOLDER / f"harbour-{day}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_page(f"2026-02-0{day}", title=f"Harbour {day}"))
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    find.clear_cache()
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        derivation.drain(vault, writer)
        monkeypatch.setattr(derivation, "SLICE_SECONDS", 0)
        yield writer


def _newest(root: Path, limit: int = 5, **filters: object) -> list[str]:
    reply = commands.op_find(root, query="", mode="keyword", graph=False, limit=limit, scope="kb", **filters)
    hits = reply["hits"] if isinstance(reply, dict) else reply
    return [Path(hit["path"]).stem for hit in hits if Path(hit["path"]).stem.startswith("harbour-")]


def test_a_page_saved_a_moment_ago_takes_the_place_of_its_new_date(waiting, vault) -> None:  # noqa: F811
    assert _newest(vault) == ["harbour-5", "harbour-4", "harbour-3", "harbour-2", "harbour-1"]
    write.commit(waiting, put(f"{FOLDER}/harbour-3.md", _page("2026-02-09", title="Harbour 3")))
    assert _newest(vault) == ["harbour-3", "harbour-5", "harbour-4", "harbour-2", "harbour-1"]
    derivation.drain(vault, waiting)
    assert _newest(vault) == ["harbour-3", "harbour-5", "harbour-4", "harbour-2", "harbour-1"]


def test_the_reply_says_that_saved_pages_may_be_missing(waiting, vault) -> None:  # noqa: F811
    write.commit(waiting, put(f"{FOLDER}/harbour-1.md", _page("2026-02-09", title="Harbour 1")))
    reply = commands.op_ask_memory(vault, query="", mode="keyword", limit=2, scope="kb")
    assert "recently saved pages are not yet in the search" in str(reply)


def test_a_page_that_moved_down_gives_its_place_to_the_next_page(waiting, vault) -> None:  # noqa: F811
    write.commit(waiting, put(f"{FOLDER}/harbour-5.md", _page("2026-01-02", title="Harbour 5")))
    assert _newest(vault, limit=2) == ["harbour-4", "harbour-3"]
    assert _newest(vault) == ["harbour-4", "harbour-3", "harbour-2", "harbour-1", "harbour-5"]


def test_a_page_deleted_a_moment_ago_is_left_out(waiting, vault) -> None:  # noqa: F811
    gone = (write.PageDelete(f"{FOLDER}/harbour-4.md"),)
    write.commit(waiting, write.StoreChange(write.Origin.GOVERNED, "test", deletes=gone))
    assert _newest(vault, limit=2) == ["harbour-5", "harbour-3"]


@pytest.mark.parametrize("day", ["05", "09"], ids=["same date", "newer date"])
@pytest.mark.parametrize(
    ("field", "filters"),
    [
        ((b"type: insight", b"type: failure"), {"types": ["insight"]}),
        ((b"status: active", b"status: superseded"), {"filters": {"page.status": {"$eq": "active"}}}),
    ],
    ids=["type", "status"],
)
def test_a_page_that_left_the_filter_a_moment_ago_is_left_out(waiting, vault, field, filters, day) -> None:  # noqa: F811
    source = _page(f"2026-02-{day}", title="Harbour 5").replace(*field)
    write.commit(waiting, put(f"{FOLDER}/harbour-5.md", source))
    assert _newest(vault, limit=2, **filters) == ["harbour-4", "harbour-3"]
    derivation.drain(vault, waiting)
    assert _newest(vault, limit=2, **filters) == ["harbour-4", "harbour-3"]


def test_a_page_that_still_passes_the_filter_takes_the_place_of_its_new_date(waiting, vault) -> None:  # noqa: F811
    write.commit(waiting, put(f"{FOLDER}/harbour-3.md", _page("2026-02-09", title="Harbour 3")))
    assert _newest(vault, limit=3, types=["insight"]) == ["harbour-3", "harbour-5", "harbour-4"]


def test_a_date_filter_reads_the_new_date(waiting, vault) -> None:  # noqa: F811
    write.commit(waiting, put(f"{FOLDER}/harbour-5.md", _page("2026-01-02", title="Harbour 5")))
    since = {"page.updated": {"$gte": "2026-02-01"}}
    assert _newest(vault, limit=2, filters=since) == ["harbour-4", "harbour-3"]


def test_a_page_that_lost_the_filtered_unit_is_never_shown(waiting, vault) -> None:  # noqa: F811
    units = {"filters": {"unit.category": {"$eq": "fact"}}, "result_level": "page"}
    line = b"\n- [fact] The harbour is deep. ^depth\n"
    write.commit(waiting, put(f"{FOLDER}/harbour-5.md", _page("2026-02-05", title="Harbour 5") + line))
    derivation.drain(vault, waiting)
    assert _newest(vault, limit=2, **units) == ["harbour-5"]
    write.commit(waiting, put(f"{FOLDER}/harbour-5.md", _page("2026-02-09", title="Harbour 5")))
    try:
        shown = _newest(vault, limit=2, **units)
    except find.RetrievalIndexWarming:
        shown = []  # a refusal is allowed here: the page's own fields cannot answer a filter on units
    assert shown == []
