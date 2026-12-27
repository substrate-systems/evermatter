"""The pack's neighbours come from the store's own rows, for the packed pages alone.

A resolver over every page of the vault grew with the vault, and each commit made a deep search build it again.
The neighbours stay what they were with it: `_as_before` keeps that function, and drawn vaults compare the two.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from _vault_backend import (
    _BACKEND,
    _lease_environment,
    backend_writer,
    initialize_backend,
    prepare_vault,
)
from _vault_backend import coordinator_url as coordinator_url
from test_governance_egress import _external, _reset_caches, write_rule, write_scope

from evermatter import (
    context_pack,
    corpus_aware,
    epistemic_graph,
    find,
    held_fs,
    recall_policy,
    source_corrections,
)
from evermatter import vault as vault_module
from evermatter.collection_store import preview
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import derivation, link_names, read, write

KB = "Knowledge Base"
HIDDEN = f"{KB}/Notes/Patterns"
CLOSED = f"{KB}/Notes/Attic"
#: Few names, so that pages share them; spellings that differ in case, in Unicode form, and by one more suffix.
NAMES = ("alder", "Alder", "birch", "Birch-tree", "cedar.md", "caf\u00e9", "cafe\u0301", "v1.2 plan", "elm")
TITLES = ("Alder", "River notes", "RIVER NOTES", "Garden / plan", "Caf\u00e9", "elm", "Old mill", "x: y")
FOLDERS = (f"{KB}/Notes", f"{KB}/Notes/Deep", f"{KB}/Entities", HIDDEN, CLOSED, "Reference", "Reference/Deep")
RAW = f"{KB}/Records/Harvest/Items"
READERS = {
    "owner": (library_scope, None),
    "external": (lambda: request_scope(_external()), None),
    "external, for the rule's purpose": (lambda: request_scope(_external("marketing")), "marketing"),
}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coordinator_url: str):  # noqa: F811
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    token = _BACKEND.set("store")
    root = tmp_path / "vault"
    initialize_backend(root)
    yield root
    _BACKEND.reset(token)


def _text(title: str | None, body: str, **front: object) -> str:
    lines = [] if title is None else [f"title: {title!r}"]
    return "\n".join(["---", "type: insight", *lines, *(f"{k}: {v}" for k, v in front.items()), "---", "", body, ""])


def _prepare(root: Path) -> None:
    """Store mode as a started service leaves it: opening the writer gives each stored path its name key."""
    prepare_vault(root)
    with backend_writer(root):
        pass


def _file(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def _commit(root: Path, **change: tuple) -> None:
    with backend_writer(root):
        write.commit(preview.bound_writer(root), write.StoreChange(write.Origin.GOVERNED, "a drawn edit", **change))


def _pages(root: Path, paths: list[str]):
    return [page for path in paths if (page := find._CACHE.get(root / path, root)) is not None]


def _as_before(root: Path, pages, limit: int, purpose: str | None) -> tuple[list[tuple], int, list[str]]:
    """The neighbours as the pack took them from a resolver over every page, without the text it shows for each."""
    visible = egress.reader_view(root, purpose=purpose)
    replaced = source_corrections.silence(root)
    packed = {corpus_aware._canon(page.rel_path) for page in pages}
    view = {} if visible is None else {"visible": visible}
    found: dict[str, tuple[str, set, set]] = {}

    def touch(target: str, page: str, direction: str) -> None:
        if replaced.covers(target) or not recall_policy.is_recall_candidate(root, root / target):
            return
        if visible is not None and not visible(target):
            return
        canon = corpus_aware._canon(target)
        if canon not in packed:
            _path, directions, linked = found.setdefault(canon, (target, set(), set()))
            directions.add(direction)
            linked.add(page)

    resolver = vault_module.WikilinkResolver(root)
    for page in pages:
        for target in find._outbound_wikilink_paths(page, root, resolver, **view):
            touch(target, page.rel_path, "out")
        with egress.proven_withheld_scope(reuse=True):
            inbound = vault_module.find_inbound_wikilinks(root, page.rel_path, **view)
        for link in inbound:
            touch(link.path, page.rel_path, "in")
    ranked = sorted(found.values(), key=lambda entry: (-len(entry[2]), -len(entry[1]), entry[0]))
    return [
        (path, "both" if len(directions) > 1 else next(iter(directions)), sorted(linked))
        for path, directions, linked in ranked[:limit]
    ], max(0, len(ranked) - limit), []


def _superseded_as_before(root: Path, pages, purpose: str | None) -> list[dict]:
    visible = egress.reader_view(root, purpose=purpose)
    resolver = vault_module.WikilinkResolver(root)
    held = {corpus_aware._canon(page.rel_path): page.rel_path for page in pages}
    return [
        {"from": page.rel_path, "to": held[canon], "kind": "supersession"}
        for page in pages for raw in page.superseded_by
        for path in epistemic_graph.frontmatter_link_paths(raw, root, resolver=resolver, visible=visible)
        if (canon := corpus_aware._canon(path)) in held and held[canon] != page.rel_path
    ]


def _now(root: Path, pages, limit: int, purpose: str | None):
    """What the pack finds, in a process that may not read every page for it."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("the pack built a resolver over every page")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(vault_module.WikilinkResolver, "_build", refuse)
        patch.setattr(find, "_RESOLVER_CACHE", {})
        neighbours, dropped, incomplete = context_pack._neighborhood(
            root, pages, limit, under_strip=lambda _path: False, purpose=purpose
        )
        superseded = context_pack._supersession_edges(root, pages, lambda: False, purpose=purpose)
    return ([(item["path"], item["direction"], item["referenced_by"]) for item in neighbours], dropped, incomplete), superseded


def _drawn_link(draw: random.Random, paths: list[str]) -> str:
    path = draw.choice(paths)
    page = path.removesuffix(".md")
    target = draw.choice((
        page, page, page.removeprefix(f"{KB}/"), page.rsplit("/", 1)[-1], page.rsplit("/", 1)[-1], path,
        page.rsplit("/", 1)[-1].upper(), "/".join(page.split("/")[-2:]), draw.choice(TITLES), draw.choice(TITLES),
        f"{KB}/Notes/Left/{draw.choice(NAMES)}", f"Notes/Left/{draw.choice(NAMES)}", "left behind", "nothing here",
        f"/{page}/", f"{page.rsplit('/', 1)[0]}/", "", "#part", "Notes/Never/was",
    ))
    return f"[[{target}{draw.choice(('', '', '#part', '|shown', '#part|shown'))}]]"


def _drawn_page(draw: random.Random, paths: list[str]) -> str:
    front: dict[str, object] = {}
    if draw.random() < 0.3:
        left = draw.choice((f"{KB}/Notes/Left/{draw.choice(NAMES)}.md", f"{KB}/Notes/left behind.md", draw.choice(paths)))
        front["moved_from"] = f"[{{path: {left!r}, at: '2025-01-01'}}]"
    if draw.random() < 0.3:
        front["superseded_by"] = f"{_drawn_link(draw, paths)!r}"
    if draw.random() < 0.3:
        front["exomem_id"] = f"{draw.getrandbits(128):032x}"
    links = [_drawn_link(draw, paths) for _ in range(draw.randint(0, 7))]
    return _text(draw.choice((None, *TITLES)), f"Water. {' and '.join(links)} `[[alder]]`", **front)


def _drawn_vault(root: Path, draw: random.Random) -> tuple[list[str], set[str]]:
    """The page paths of a drawn vault, and the readers from which its rule withholds the pages in `HIDDEN`."""
    # Store mode keeps no two paths that differ only in case or in Unicode form.
    drawn = (f"{draw.choice(FOLDERS)}/{draw.choice(NAMES)}.md" for _ in range(34))
    paths = sorted({held_fs.vault_name_key(path): path for path in drawn}.values())
    for path in paths:
        _file(root, path, _drawn_page(draw, paths))
    # A raw item is no page of recall, but its name and its title still make a link to a page ambiguous.
    for title in draw.sample(TITLES, 2):
        _file(root, f"{RAW}/{draw.choice(NAMES)}.md", _text(title, "A raw item."))
    (root / KB / "_access.yaml").write_text("excluded:\n  - Notes/Attic\n", encoding="utf-8")
    write_scope(root)
    by_purpose = draw.random() < 0.5
    write_rule(
        root, ceiling=egress.LEVEL_NONE, extra="purpose: marketing\npurpose_condition: matches\n" if by_purpose else "",
    )
    _reset_caches()
    _prepare(root)
    return paths, {reader for reader, (_scope, purpose) in READERS.items() if reader != "owner" and (purpose or not by_purpose)}


def _compare(root: Path, draw: random.Random, paths: list[str], refused: set[str], seen: dict[str, int]) -> None:
    for reader, (scope, purpose) in READERS.items():
        for limit in (3, 100):
            with scope(), read.request_snapshot(root):
                pages = _pages(root, draw.sample(paths, min(5, len(paths))))
                now = _now(root, pages, limit, purpose)
                assert now == (_as_before(root, pages, limit, purpose), _superseded_as_before(root, pages, purpose)), reader
            seen["shown"] += len(now[0][0])
            seen["dropped"] += now[0][1]
            seen["superseded"] += len(now[1])
            for path, *_ in now[0][0]:
                assert not path.startswith((CLOSED, HIDDEN) if reader in refused else CLOSED), reader


@pytest.mark.parametrize("seed", range(6))
def test_drawn_vaults_keep_their_neighbours_and_their_order(store: Path, seed: int, monkeypatch) -> None:
    """Catches a name that the keyed read misses, so that a link starts or stops naming a page, before and after saves,
    moves and deletes, and while the rows of a saved page still wait."""
    draw = random.Random(seed)
    paths, refused = _drawn_vault(store, draw)
    seen = dict.fromkeys(("shown", "dropped", "superseded"), 0)
    for _ in range(3):
        _compare(store, draw, paths, refused, seen)

    owned = [path for path in paths if path.startswith(KB)]
    gone, moved, *edited = draw.sample(owned, 6)
    fresh = f"{KB}/Notes/Fresh/{draw.choice(NAMES)}.md"
    for waits in (False, True):
        with monkeypatch.context() as patch:
            if waits:
                patch.setattr(derivation, "SLICE_SECONDS", 0)
                _commit(store, puts=tuple(write.PagePut(path, _drawn_page(draw, paths).encode()) for path in edited))
            else:
                _commit(
                    store, deletes=(write.PageDelete(gone),), moves=(write.PageMove(moved, fresh),),
                    puts=tuple(write.PagePut(path, _drawn_page(draw, paths).encode()) for path in edited[:2]),
                )
                paths = sorted({*paths, fresh} - {gone, moved})
            with read.snapshot(store) as view:
                assert bool(derivation.underived_parsed(view.connection, None, "a check", lambda *_: 1)) is waits
            for _ in range(3):
                _compare(store, draw, paths, refused, seen)
    assert seen["shown"] and seen["dropped"], "the drawn vault proves nothing"


def test_a_raw_item_with_the_title_of_a_page_still_makes_the_link_ambiguous(store: Path) -> None:
    """The item has no row that holds its title, so only its file can say that two pages carry the title."""
    page, target, item = f"{KB}/Notes/first.md", f"{KB}/Notes/second.md", f"{RAW}/one.md"
    _file(store, page, _text("First", "See [[River notes]] and [[Old mill]]."))
    _file(store, target, _text("River notes", "Slow water."))
    _file(store, f"{KB}/Notes/third.md", _text("Old mill", "A wheel."))
    _file(store, item, _text("River notes", "A raw item."))
    _prepare(store)

    with library_scope(), read.request_snapshot(store):
        found, _superseded = _now(store, _pages(store, [page]), 10, None)

    assert [path for path, *_ in found[0]] == [f"{KB}/Notes/third.md"]


def test_rows_that_an_older_build_left_unfinished_leave_the_neighbours_unknown(store: Path, monkeypatch) -> None:
    """Catches a pack that reads half-derived rows as proof that a page links to nothing."""
    from evermatter.vault_store import rederive

    page = f"{KB}/Notes/first.md"
    _file(store, page, _text("First", "See [[second]]."))
    _file(store, f"{KB}/Notes/second.md", _text("Second", "Water."))
    _prepare(store)
    monkeypatch.setattr(rederive, "owner_schema_behind", lambda _conn, required_version=None: True)

    with library_scope(), read.request_snapshot(store):
        found, _superseded = _now(store, _pages(store, [page]), 10, None)

    assert found == ([], 0, [context_pack.OUTBOUND_INCOMPLETE_TRUNCATION, context_pack.INBOUND_INCOMPLETE_TRUNCATION])


def test_the_pages_read_for_a_pack_do_not_grow_with_the_vault(store: Path, monkeypatch) -> None:
    """The resolver of a pack holds the pages that its links can name, and no other page of the vault."""
    page = f"{KB}/Notes/first.md"
    _file(store, page, _text("First", "See [[second]], [[Third page]] and [[Reference/Deep/fourth]]."))
    named = [f"{KB}/Notes/second.md", f"{KB}/Notes/other name.md", "Reference/Deep/fourth.md"]
    for path, title in zip(named, ("Second", "Third page", "Fourth"), strict=True):
        _file(store, path, _text(title, "Water."))
    for at in range(60):
        _file(store, f"{KB}/Notes/filler-{at}.md", _text(f"Filler {at}", "Stone."))
        _file(store, f"Reference/filler-{at}.md", _text(f"Stone {at}", "Stone."))
    _prepare(store)
    held: list[set[str]] = []
    made = vault_module.WikilinkResolver.from_entries.__func__

    def record(cls, root, entries):
        resolver = made(cls, root, entries)
        held.append({candidate.path for group in resolver.candidates_by_key.values() for candidate in group})
        return resolver

    monkeypatch.setattr(vault_module.WikilinkResolver, "from_entries", classmethod(record))
    with library_scope(), read.request_snapshot(store):
        found, _superseded = _now(store, _pages(store, [page]), 10, None)

    assert held == [set(named)]
    assert [path for path, *_ in found[0]] == sorted(named[:2])


def _named(root: Path, page: str, *others: str) -> tuple[list[str], list[dict]]:
    """The pages that the links of `page` name for the current reader, and the replaced-by links among the pages."""
    with read.request_snapshot(root):
        (neighbours, _dropped, incomplete), superseded = _now(root, _pages(root, [page, *others]), 10, None)
    assert incomplete == []
    return [path for path, *_ in neighbours], superseded


@pytest.mark.parametrize("link", ["second", "River notes"])
@pytest.mark.parametrize("folder", ("_trash/Notes", ".obsidian"))
def test_a_page_outside_the_vault_scope_does_not_share_a_name(store: Path, link: str, folder: str) -> None:
    """A page in the trash has no catalogue row; one in a skipped folder has a row that says it is out of scope."""
    page, target = f"{KB}/Notes/first.md", f"{KB}/Notes/second.md"
    _file(store, page, _text("First", f"See [[{link}]]."))
    _file(store, target, _text("River notes", "Slow water."))
    _file(store, f"{KB}/{folder}/second.md", _text("River notes", "Older water."))
    _prepare(store)

    with library_scope():
        assert _named(store, page) == ([target], [])


def test_a_waiting_delete_and_a_waiting_new_title_count_as_they_are_stored(store: Path, monkeypatch) -> None:
    """The rows still hold the deleted page and the old title, which would blur the first two links."""
    page, reader = f"{KB}/Notes/first.md", f"{KB}/Notes/reader.md"
    kept, gone, still, retitled = (f"{KB}/Notes/{name}.md" for name in ("kept", "gone", "still", "retitled"))
    _file(store, page, _text("First", "See [[Slow stream]] and [[River notes]]."))
    _file(store, reader, _text("Reader", "See [[Old mill]]."))
    for path, title in {kept: "Slow stream", gone: "Slow stream", still: "River notes", retitled: "River notes"}.items():
        _file(store, path, _text(title, "Water."))
    _prepare(store)
    with library_scope():
        assert _named(store, page) == ([], [])
    monkeypatch.setattr(derivation, "SLICE_SECONDS", 0)

    _commit(store, deletes=(write.PageDelete(gone),), puts=(write.PagePut(retitled, _text("Old mill", "Water.").encode()),))

    with read.snapshot(store) as view:
        assert set(derivation.underived_parsed(view.connection, None, "a check", lambda *_: 1)) >= {gone, retitled}
    with library_scope():
        assert _named(store, page) == ([kept, still], [])
        assert _named(store, reader) == ([retitled], [])


def test_a_hidden_page_does_not_blur_a_replaced_by_link(store: Path) -> None:
    page, target = f"{KB}/Notes/first.md", f"{KB}/Notes/second.md"
    _file(store, page, _text("First", "Water.", superseded_by="'[[second]]'"))
    _file(store, target, _text("Second", "Water."))
    _file(store, f"{HIDDEN}/second.md", _text("Another", "Water."))
    write_scope(store)
    write_rule(store, ceiling=egress.LEVEL_NONE)
    _reset_caches()
    _prepare(store)

    with library_scope():
        assert _named(store, page, target)[1] == []
    with request_scope(_external()):
        assert _named(store, page, target)[1] == [{"from": page, "to": target, "kind": "supersession"}]


def test_a_raw_item_whose_file_is_gone_does_not_blur_a_link(store: Path) -> None:
    page, target, item = f"{KB}/Notes/first.md", f"{KB}/Notes/second.md", f"{RAW}/second.md"
    _file(store, page, _text("First", "See [[second]]."))
    _file(store, target, _text("River notes", "Slow water."))
    _file(store, item, _text("One", "A raw item."))
    _prepare(store)
    with library_scope():
        assert _named(store, page) == ([], [])

    (store / item).unlink()

    with library_scope():
        assert _named(store, page) == ([target], [])


@pytest.mark.parametrize("link", ["/ second", "second /#part", "/ second.md"])
def test_blanks_beside_a_slash_leave_the_name_as_it_is(store: Path, link: str) -> None:
    page, target = f"{KB}/Notes/first.md", f"{KB}/Notes/second.md"
    _file(store, page, _text("First", f"See [[{link}]]."))
    _file(store, target, _text("River notes", "Slow water."))
    _prepare(store)

    with library_scope(), read.request_snapshot(store):
        pages = _pages(store, [page])
        found = _now(store, pages, 10, None)
        assert found[0] == _as_before(store, pages, 10, None)
    assert [path for path, *_ in found[0][0]] == [target]


def test_a_pack_makes_one_resolver_and_stops_at_its_deadline(store: Path, monkeypatch) -> None:
    page, target, linked = (f"{KB}/Notes/{name}.md" for name in ("first", "second", "third"))
    _file(store, page, _text("First", "See [[third]].", superseded_by="'[[River notes]]'"))
    _file(store, target, _text("River notes", "Slow water."))
    _file(store, linked, _text("Third", "A wheel."))
    for at in range(6):
        _file(store, f"{RAW}/item-{at}.md", _text(f"Item {at}", "A raw item."))
    _prepare(store)
    hits = [find.Hit(path=path, type=None, scope=None, title=path, updated="", excerpt="") for path in (page, target)]
    real, asked, clock = link_names._file_title, [], [0.0]

    def title(path: Path) -> str | None:
        asked.append(path)
        clock[0] += 1.0
        return real(path)

    monkeypatch.setattr(link_names, "_file_title", title)
    monkeypatch.setattr(context_pack, "_monotonic", lambda: clock[0])
    with library_scope(), read.request_snapshot(store):
        whole = context_pack.assemble_pack(store, hits)
        assert len(asked) == 6
        clock[0] = 0.0
        cut = context_pack.assemble_pack(store, hits, deadline=3.0)

    assert [item["path"] for item in whole["neighborhood"]] == [linked]
    assert whole["contradictions"]["superseded"] == [{"from": page, "to": target, "kind": "supersession"}]
    assert len(asked) == 6 + 3
    assert cut["neighborhood"] == [] and context_pack.DEADLINE_TRUNCATION in cut["truncation"]


def test_a_resolver_from_entries_is_the_one_that_grew_page_by_page(tmp_path: Path) -> None:
    """Each bucket is sorted once at the end, and must stand as it does when every page is added in turn."""
    draw = random.Random(3)
    entries = [
        (f"{draw.choice(FOLDERS)}/{draw.choice(NAMES)}{draw.choice(('.md', '.md', ' b.md', '.MD', ''))}", draw.choice((None, " ", *TITLES)))
        for _ in range(300)
    ]
    # The order of the paths and that of the names without `.md` differ here.
    entries += [("Reference/alder b/alder.md", "Elm"), ("Reference/alder.md", "Elm")]
    entries = [*dict(entries).items()]

    made = vault_module.WikilinkResolver.from_entries(tmp_path, entries)
    grown = vault_module.WikilinkResolver.from_entries(tmp_path, ())
    for path, title in entries:
        grown._add_entry(path, *vault_module._keyed_title(title))

    for name in ("full_paths", "kb_stripped", "stems", "titles", "candidates_by_key", "link_index"):
        assert getattr(made, name) == getattr(grown, name), name
