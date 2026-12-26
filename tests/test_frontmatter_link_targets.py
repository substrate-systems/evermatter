"""A frontmatter link reaches the page that a body link with the same text reaches.

A `root` vault writes each link as its shortest unique text, in frontmatter too. The graph once read a
frontmatter link as a literal path, so such an edge ended at a page that no vault holds.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_root_links import UNIT, _write_markdown, root_vault  # noqa: F401
from test_root_store import stored_root  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import rows, settle_to_the_end

from evermatter import (
    audit,
    commands,
    context_pack,
    epistemic_graph,
    evolution,
    graph_sync,
    relation_queue,
    review_context,
)
from evermatter import find as find_module
from evermatter import vault as vault_module
from evermatter.collection_store import preview
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import rederive, write

HANDBOOK = "Sources/Articles/2026-12-23-pump-handbook.md"
ARTICLE_CHECKLIST = "Sources/Articles/seal-checklist.md"
PAPER_CHECKLIST = "Sources/Papers/seal-checklist.md"
TARGETS = {HANDBOOK: "Pump handbook", ARTICLE_CHECKLIST: "Seal steps", PAPER_CHECKLIST: "Seal study"}
#: Each written text, and the page that it names. None is a text that names no single page.
WRITTEN = {
    "[[2026-12-23-pump-handbook]]": HANDBOOK,
    "[[2026-12-23-pump-handbook|the handbook]]": HANDBOOK,
    "[[Pump handbook]]": HANDBOOK,
    "[[Papers/seal-checklist]]": PAPER_CHECKLIST,
    "[[Sources/Articles/2026-12-23-pump-handbook]]": HANDBOOK,
    "[[{managed}Sources/Articles/2026-12-23-pump-handbook]]": HANDBOOK,
    "[[seal-checklist]]": None,
    "[[valve-atlas]]": None,
    "2026-12-23-pump-handbook": None,
}


def _page(title: str, *fields: str, body: str = UNIT) -> str:
    return "\n".join(("---", f"title: {title}", "type: insight", "status: active", *fields, "---", "", body))


def _reader(managed: str, kind: str, number: int) -> str:
    return f"{managed}Entities/Concepts/{kind}-{number}.md"


def _pages(managed: str) -> dict[str, str]:
    """The targets, and for each written text one page that writes it in a field and one that writes it in its body."""
    pages = {f"{managed}{path}": _page(title) for path, title in TARGETS.items()}
    for number, raw in enumerate(WRITTEN):
        text = raw.format(managed=managed)
        pages[_reader(managed, "field", number)] = _page(f"Field {number}", f"sources: [{json.dumps(text)}]")
        pages[_reader(managed, "reverse", number)] = _page(f"Reverse {number}", f"superseded_by: {json.dumps(text)}")
        pages[_reader(managed, "body", number)] = _page(f"Body {number}", body=f"{UNIT}\nSee {text}.\n")
    return pages


def _rebuild(root: Path) -> None:
    """Rebuild the file graph, after any rebuild that a write started has ended."""
    for _ in range(60):
        try:
            epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
            return
        except graph_sync.GraphRebuildInProgress:
            time.sleep(1)
    raise AssertionError("another rebuild of the graph did not end")


def _put(root: Path, pages: dict[str, str]) -> None:
    write.commit(preview._BOUND.get()[1], write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, text.encode()) for rel, text in pages.items()),
    ))


def _refresh(root: Path, path: str, *, created: bool = False) -> None:
    """Follow one page's write or removal, as the watcher does."""
    find_module.clear_cache()
    epistemic_graph.EpistemicGraphIndex(root).refresh_paths(
        [root / path], created_paths=[root / path] if created else (),
    )
    graph_sync.await_active_rebuild(root)


def _delete(root: Path, paths: list[str]) -> None:
    write.commit(preview._BOUND.get()[1], write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=tuple(write.PageDelete(rel) for rel in paths),
    ))


def _file_rows(root: Path, sql: str, *arguments) -> list[tuple]:
    with closing(sqlite3.connect(f"file:{epistemic_graph.sidecar_path(root)}?mode=ro", uri=True)) as graph:
        return graph.execute(sql, arguments).fetchall()


def _edges(read, root: Path, source: str) -> list[tuple[str, str]]:
    sql = (
        "SELECT src_key, dst_key FROM graph_edges "
        "WHERE source_path = ? AND origin IN ('frontmatter', 'wikilink')"
    )
    return [(src.removeprefix("file:"), dst.removeprefix("file:")) for src, dst in read(root, sql, source)]


def _assert_every_text_reaches_its_page(read, root: Path, managed: str) -> None:
    for number, (raw, named) in enumerate(WRITTEN.items()):
        text = raw.format(managed=managed).strip("[]").split("|")[0]
        expected = f"{managed}{named}" if named else f"{text}.md"
        field, reverse, body = (_reader(managed, kind, number) for kind in ("field", "reverse", "body"))
        assert _edges(read, root, field) == [(field, expected)], raw
        assert _edges(read, root, reverse) == [(expected, reverse)], raw
        assert _edges(read, root, body) == ([(body, expected)] if named else []), raw


@pytest.fixture(params=["root", "nested"])
def file_vault(request) -> tuple[Path, str]:
    """A file-mode vault of each layout, and the managed folder's prefix in its paths."""
    if request.param == "root":
        return request.getfixturevalue("root_vault"), ""
    return request.getfixturevalue("vault"), "Knowledge Base/"


def test_a_frontmatter_link_reaches_the_page_of_a_body_link_in_each_layout(file_vault) -> None:
    root, managed = file_vault
    for path, text in _pages(managed).items():
        _write_markdown(root, path, text)
    _rebuild(root)
    _assert_every_text_reaches_its_page(_file_rows, root, managed)


def test_a_frontmatter_link_reaches_the_page_of_a_body_link_in_store_mode(stored_root: Path) -> None:  # noqa: F811
    _put(stored_root, _pages(""))
    _assert_every_text_reaches_its_page(rows, stored_root, "")


SECRET = "tags: [secret]"
OPEN_GASKETS = "Sources/Articles/gasket-table.md"
HELD_GASKETS = "Sources/Papers/gasket-table.md"
HELD_FLANGES = "Sources/Papers/flange-notes.md"
GOVERNED = {
    OPEN_GASKETS: _page("Open gaskets"),
    HELD_GASKETS: _page("Held gaskets", SECRET),
    HELD_FLANGES: _page("Held flanges", SECRET),
    "Insights/field-shared.md": _page("Field shared", 'sources: ["[[gasket-table]]"]'),
    "Insights/body-shared.md": _page("Body shared", body=f"{UNIT}\nSee [[gasket-table]].\n"),
    "Insights/field-held.md": _page("Field held", 'sources: ["[[flange-notes]]"]'),
    "Insights/field-path.md": _page("Field path", 'sources: ["[[Papers/flange-notes]]"]'),
}


NAMES = ("field-shared", "body-shared", "field-held", "field-path")


def _answers(root: Path) -> dict[str, tuple[list[str], str]]:
    """For each reader page, the ends of its links in this caller's graph answer, and the whole answer."""
    found = {}
    for name in NAMES:
        answer = commands.op_graph_context(root, path=f"Insights/{name}.md", depth=1)
        ends = [
            edge["dst_key"].removeprefix("file:") for edge in answer["edges"]
            if edge["origin"] in ("frontmatter", "wikilink")
        ]
        found[name] = ends, json.dumps(answer, sort_keys=True)
    return found


def _assert_a_withheld_page_reads_as_an_absent_one(root: Path, remove) -> None:
    """`remove` takes the withheld pages out of the vault: no answer to a restricted caller changes with them."""
    with library_scope():
        owner = _answers(root)
    # Two pages have the shared name. The graph answer leaves out an edge to a page that no vault holds.
    assert {name: ends for name, (ends, _) in owner.items()} == {
        "field-shared": [], "body-shared": [], "field-held": [HELD_FLANGES], "field-path": [HELD_FLANGES],
    }
    with request_scope(EXTERNAL):
        withheld = _answers(root)
    assert {name: ends for name, (ends, _) in withheld.items()} == {
        "field-shared": [OPEN_GASKETS], "body-shared": [OPEN_GASKETS], "field-held": [], "field-path": [],
    }
    remove([HELD_GASKETS, HELD_FLANGES])
    with request_scope(EXTERNAL):
        absent = _answers(root)
    assert withheld == absent


def test_a_restricted_caller_reads_a_withheld_target_as_an_absent_one(root_vault: Path) -> None:  # noqa: F811
    for path, text in GOVERNED.items():
        _write_markdown(root_vault, path, text)
    restrict_external(root_vault, 'tags: ["secret"]')
    _rebuild(root_vault)

    def remove(paths):
        for path in paths:
            (root_vault / path).unlink()
        _rebuild(root_vault)

    _assert_a_withheld_page_reads_as_an_absent_one(root_vault, remove)


def test_a_restricted_caller_reads_a_withheld_target_as_an_absent_one_in_store_mode(
    stored_root: Path,  # noqa: F811
) -> None:
    restrict_external(stored_root, 'tags: ["secret"]')
    _put(stored_root, GOVERNED)
    _assert_a_withheld_page_reads_as_an_absent_one(stored_root, lambda paths: _delete(stored_root, paths))


LATE = {
    "Insights/late-name.md": _page("Late name", 'sources: ["[[valve-atlas]]"]'),
    "Insights/late-path.md": _page("Late path", 'sources: ["[[Papers/valve-atlas]]"]'),
}
ATLAS = "Sources/Papers/valve-atlas.md"


def _late_ends(read, root: Path) -> list[str]:
    return [_edges(read, root, path)[0][1] for path in LATE]


def test_a_frontmatter_link_follows_its_page_as_the_page_arrives_and_leaves(root_vault: Path) -> None:  # noqa: F811
    """The end of a path is no key of a page's name, so the link's own row must bring its page back for derivation."""
    for path, text in LATE.items():
        _write_markdown(root_vault, path, text)
    _rebuild(root_vault)
    assert _late_ends(_file_rows, root_vault) == ["valve-atlas.md", "Papers/valve-atlas.md"]
    _write_markdown(root_vault, ATLAS, _page("Atlas of valves"))
    _refresh(root_vault, ATLAS, created=True)
    assert _late_ends(_file_rows, root_vault) == [ATLAS, ATLAS]
    (root_vault / ATLAS).unlink()
    _refresh(root_vault, ATLAS)
    assert _late_ends(_file_rows, root_vault) == ["valve-atlas.md", "Papers/valve-atlas.md"]


def test_a_frontmatter_link_follows_its_page_as_the_page_arrives_and_leaves_in_store_mode(
    stored_root: Path,  # noqa: F811
) -> None:
    _put(stored_root, LATE)
    assert _late_ends(rows, stored_root) == ["valve-atlas.md", "Papers/valve-atlas.md"]
    _put(stored_root, {ATLAS: _page("Atlas of valves")})
    assert _late_ends(rows, stored_root) == [ATLAS, ATLAS]
    _delete(stored_root, [ATLAS])
    assert _late_ends(rows, stored_root) == ["valve-atlas.md", "Papers/valve-atlas.md"]


def _derive_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Derive graph rows as the build before did: every frontmatter link is the path that it writes."""
    read_links = epistemic_graph._frontmatter_field_links
    monkeypatch.setattr(epistemic_graph, "_frontmatter_field_links", lambda value: [
        epistemic_graph.FrontmatterLink(link.target, False) for link in read_links(value)
    ])
    monkeypatch.setattr(epistemic_graph, "SCHEMA_VERSION", epistemic_graph.SCHEMA_VERSION - 1)
    monkeypatch.setattr(rederive, "OWNER_SCHEMA_VERSION", rederive.FRONTMATTER_LINKS_OWNER_VERSION - 1)


def test_a_file_graph_of_the_build_before_is_rebuilt_at_start(
    root_vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    for path, text in _pages("").items():
        _write_markdown(root_vault, path, text)
    with monkeypatch.context() as before:
        _derive_as_before(before)
        _rebuild(root_vault)
    field = _reader("", "field", 0)
    assert _edges(_file_rows, root_vault, field) == [(field, "2026-12-23-pump-handbook.md")]

    graph = epistemic_graph.EpistemicGraphIndex(root_vault)
    assert not graph.available()
    assert graph.recover_startup_graph(False)
    _assert_every_text_reaches_its_page(_file_rows, root_vault, "")


def test_a_store_of_the_build_before_serves_and_is_renewed_by_the_background_pass(
    stored_root: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    writer = preview._BOUND.get()[1]
    with monkeypatch.context() as before:
        _derive_as_before(before)
        _put(stored_root, _pages(""))
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                   (str(rederive.FRONTMATTER_LINKS_OWNER_VERSION - 1), rederive.OWNER_SCHEMA))
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
    field, body = _reader("", "field", 0), _reader("", "body", 0)
    assert rederive.owner_schema_behind(writer.connection)
    assert _edges(rows, stored_root, field) == [(field, "2026-12-23-pump-handbook.md")]
    with library_scope():
        answer = commands.op_graph_context(stored_root, path=body, depth=1)
    assert HANDBOOK in {edge["dst_key"].removeprefix("file:") for edge in answer["edges"]}

    settle_to_the_end(stored_root, writer)
    assert not rederive.owner_schema_behind(writer.connection)
    _assert_every_text_reaches_its_page(rows, stored_root, "")


FIRST, SECOND = "Insights/v1/seal-interval.md", "Insights/v2/seal-interval.md"
CHAIN = {
    HANDBOOK: _page("Pump handbook"),
    FIRST: _page("Seal interval, first", 'superseded_by: "[[v2/seal-interval]]"').replace(
        "status: active", "status: superseded"
    ),
    SECOND: _page(
        "Seal interval, second", 'supersedes: ["[[v1/seal-interval]]"]', 'sources: ["[[2026-12-23-pump-handbook]]"]'
    ),
}


@pytest.fixture
def chain(root_vault: Path):  # noqa: F811
    """A page and its successor, which share a file name, and the successor's source. Short links name them."""
    for path, text in CHAIN.items():
        _write_markdown(root_vault, path, text)
    _rebuild(root_vault)
    with library_scope():
        find_module.shared_resolver(root_vault)  # as a warm service holds it
        yield root_vault, [find_module._CACHE.get(root_vault / path, root_vault) for path in (FIRST, SECOND)]


def test_the_supersession_chain_follows_short_links(chain) -> None:
    root, _pages_ = chain
    for path in (FIRST, SECOND):
        timelines = evolution.evolution_for_path(root, path=path)["timelines"]
        assert [version["path"] for version in timelines[0]["versions"]] == [FIRST, SECOND]


def test_a_context_pack_lists_the_supersession_of_a_short_link(chain) -> None:
    root, pages = chain
    assert context_pack._supersession_edges(root, pages, lambda: False) == [
        {"from": FIRST, "to": SECOND, "kind": "supersession"}
    ]


def test_the_supersession_check_finds_no_fault_in_short_links(chain) -> None:
    root, pages = chain
    assert audit._check_supersession_integrity(root, pages) == []


def test_the_derivation_check_finds_the_root_that_short_links_share(chain) -> None:
    root, _pages_ = chain
    cited = {name: f"Insights/{name}.md" for name in ("seal-wear", "seal-heat")}
    for name, path in cited.items():
        _write_markdown(root, path, _page(name, 'sources: ["[[2026-12-23-pump-handbook]]"]'))
    direct, _raw = audit._derivation_direct_sources(
        root, [find_module._CACHE.get(root / path, root) for path in (HANDBOOK, *cited.values())],
        lambda: find_module.shared_resolver(root),
    )
    assert {tuple(sources) for sources in direct.values() if sources} == {(audit._relevance_canon(HANDBOOK),)}


def test_a_review_names_the_source_page_of_a_short_link(chain) -> None:
    root, pages = chain
    section = review_context._provenance_section(
        root, {**pages[1].frontmatter, "evidence": ["[[Sources/Articles/missing-scan.pdf]]", "[[]]"]},
        ref_resolver=review_context._ReferenceResolver(root),
    )
    assert [(row["path"], row["exists"]) for row in section["sources"]] == [(HANDBOOK, True)]
    assert [(row["path"], row["exists"]) for row in section["evidence"]] == [
        ("Sources/Articles/missing-scan.pdf", False)
    ]


def test_a_relation_suggestion_names_the_source_page_of_a_short_link(chain) -> None:
    root, _pages_ = chain
    found = epistemic_graph.suggest_relations(root, path=SECOND, limit=30)["candidates"]
    assert {item["to"] for item in found if item["method"] == "frontmatter_sources"} == {HANDBOOK}


def test_the_review_queue_names_that_page_without_a_walk_of_the_vault(chain, monkeypatch) -> None:
    """The queue runs in the background for many pages, so it takes the page that the graph found."""
    root, pages = chain

    def walk(*_args, **_kwargs):
        raise AssertionError("the review queue walked the vault")

    monkeypatch.setattr(vault_module, "walk_vault_md", walk)
    found = relation_queue._page_candidates(root, pages[1], limit_per_page=30)
    assert [item["to"] for item in found if item["method"] == "frontmatter_sources"] == [HANDBOOK]


def test_a_note_cites_the_source_page_of_a_short_link(chain) -> None:
    root, pages = chain
    assert find_module._listed_sources(root, pages[1]) == [HANDBOOK]
    assert find_module._cites_source(root, pages[1], HANDBOOK)
