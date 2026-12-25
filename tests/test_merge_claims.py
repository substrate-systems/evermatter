"""A page that was merged into another one still counts by its names, and leads to the kept page.

OpenSpec merge-two-pages-in-one-call, tasks A.1, A.2 and A.5. Each test names the failure it catches. The merge
itself has its own module; here the `merged_from` entry stands on the page as the merge writes it.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from evermatter import (
    audit,
    epistemic_graph,
    lexstore,
    memory_refs,
    page_lineage,
    prior_claims,
    title_occupancy,
)
from evermatter import vault as vault_module

KB = "Knowledge Base"
PEOPLE = f"{KB}/Entities/People"
KEPT = f"{PEOPLE}/Bryony Vale.md"
MERGED = f"{PEOPLE}/Bryony.md"
EARLIER = f"{KB}/Notes/Contacts/bryony-draft.md"
IDENTITY = "11111111-2222-4333-8444-555555555555"


def _entry(title: str, path: str, *, identity: str = IDENTITY, paths: tuple[str, ...] = ()) -> dict:
    return page_lineage.MergedPage(identity, title, path, paths, archived=f"{path[:-3]} (archived).md").as_entry()


def _page(title: str, *merged: dict, body: str = "Plain.", kind: str = "insight") -> str:
    lines = ["---", f"title: {json.dumps(title)}", f"type: {kind}", f"exomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, title)}"]
    if merged:
        lines.append(f"merged_from: {json.dumps(list(merged))}")
    return "\n".join([*lines, "---", f"# {title}", "", body, ""])


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _rows(rel: str, *merged: dict) -> list[tuple[str, str, str]]:
    return memory_refs.prior_path_rows(rel, _page("Kept", *merged).encode(), None)


# ---- the rows -------------------------------------------------------------------------------------------------


def test_an_entry_claims_each_address_of_the_merged_page() -> None:
    """A row that is missing for one address, or a path row that a claim row's reader takes for its own."""
    rows = _rows(KEPT, _entry("Bryony", MERGED, paths=(EARLIER,)))

    mark = memory_refs.CLAIM_MARK + MERGED
    assert sorted(rows) == sorted([
        (EARLIER, KEPT, "bryony-draft"),
        (MERGED, KEPT, "Bryony"),
        ("stem:Bryony", KEPT, mark),
        ("title:bryony", KEPT, mark),
        ("base:bryony", KEPT, mark),
        (f"memory:{IDENTITY}", KEPT, mark),
    ])


def test_two_merged_pages_with_one_name_share_the_rows_of_that_name() -> None:
    """A second merged page whose claim the table's key drops, so its folder link leads nowhere."""
    second = f"{KB}/Notes/Contacts/Bryony.md"

    rows = _rows(KEPT, _entry("Bryony", MERGED), _entry("Bryony", second, identity=str(uuid.uuid4())))

    held = {key: memory_refs.claim_paths(mark) for key, _page, mark in rows if memory_refs.claim_paths(mark)}
    assert held["base:bryony"] == held["title:bryony"] == (MERGED, second)


def test_a_malformed_entry_claims_nothing() -> None:
    """An entry without an id or a path that takes a name from a live page."""
    entry = _entry("Bryony", MERGED)

    for broken in ({**entry, "id": "no-id"}, {**entry, "path": ""}, {**entry, "title": 4}):
        assert _rows(KEPT, broken) == []


def test_a_path_that_only_a_relayout_holds_under_the_merged_id_is_claimed(vault: Path) -> None:
    """A relayout before the merge whose old path names the merged page's id, which no live page holds."""
    from evermatter import relayout_record

    before = f"{KB}/Old/Bryony.md"
    record = relayout_record.record_path(vault)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        "schema_version: 1\nrelayouts:\n  layout-1:\n    reverted: false\n    rows:\n"
        f"      - {{exomem_id: {IDENTITY}, old_path: '{before}', new_path: '{MERGED}'}}\n",
        encoding="utf-8",
    )
    _write(vault, KEPT, _page("Bryony Vale", _entry("Bryony", MERGED)))
    memory_refs.ReferenceIndex(vault).rebuild_all()

    assert vault_module.normalize_wikilink(before, vault) == (KEPT.removesuffix(".md"), None)


def test_a_refresh_and_a_rebuild_give_the_same_claim_rows(vault: Path) -> None:
    """Rows that only one of the two writers of the table makes, or that outlive the entry."""
    def rows() -> list[tuple]:
        with closing(sqlite3.connect(memory_refs.ReferenceIndex(vault).path)) as conn:
            return sorted(conn.execute("SELECT prior_path, path, prior_stem FROM prior_paths"))

    _write(vault, KEPT, _page("Bryony Vale"))
    memory_refs.ReferenceIndex(vault).rebuild_all()
    before = rows()
    _write(vault, KEPT, _page("Bryony Vale", _entry("Bryony", MERGED)))
    memory_refs.ReferenceIndex(vault).refresh_paths([vault / KEPT])
    refreshed = rows()
    memory_refs.ReferenceIndex(vault).rebuild_all()

    assert len(refreshed) == len(before) + 5
    assert rows() == refreshed
    _write(vault, KEPT, _page("Bryony Vale"))
    memory_refs.ReferenceIndex(vault).refresh_paths([vault / KEPT])
    assert rows() == before


# ---- one name, every order ------------------------------------------------------------------------------------


class _World:
    """The pages of some people, each standing or merged, as the resolver sees them.

    `layout` gives each person's page its path when it is created, and `target` names the page it is merged into:
    another person, or a kept page of its own.
    """

    def __init__(self, root: Path, layout: str, target: dict[int, int | str]) -> None:
        self.root, self.layout, self.target = root, layout, target
        self.answers: dict[tuple, dict[str, str | None]] = {}

    def path(self, state: tuple, person: int | str) -> str:
        if isinstance(person, str):
            return f"{PEOPLE}/{person} Vale.md"
        order = [who for who, _into in state].index(person)
        return {
            "numbered": f"{PEOPLE}/Bryony{f' {order + 1}' if order else ''}.md",
            "folders": f"{KB}/Notes/Group {person}/Bryony.md",
            "titles": f"{KB}/Notes/person-{person}.md",
            "mixed": f"{KB}/Notes/Group {person}/{('Bryony', 'bryony', 'person')[person - 1]}.md",
        }[self.layout]

    @staticmethod
    def follow(state: tuple, person: int | str) -> int | str:
        into = dict(state)
        while into.get(person, person) != person:
            person = into[person]
        return person

    def steps(self, state: tuple):
        """Each event that can come next, with the state after it."""
        into = dict(state)
        for person in self.target:
            if person not in into:
                yield "create", (*state, (person, person))
                continue
            other = self.target[person]
            if into[person] != person:
                yield "undo", tuple((who, who if who == person else to) for who, to in state)
            elif isinstance(other, str) or into.get(other) == other:
                yield "merge", tuple((who, other if who == person else to) for who, to in state)

    def fits(self, state: tuple, text: str) -> set[int]:
        """The people whose page a link text names while every page stands: the first step of the order with a fit."""
        paths = {who: self.path(state, who).removesuffix(".md") for who, _into in state}
        steps = (
            lambda path: text in (path, path.split("/", 1)[1]),
            lambda path: path.rsplit("/", 1)[1] == text,
            lambda _path: text.lower() == "bryony",
            lambda path: f"/{path}".lower().endswith(f"/{text}".lower()),
        )
        return next((found for fit in steps if (found := {who for who, path in paths.items() if fit(path)})), set())

    def links(self, state: tuple) -> dict[str, str | None]:
        """Each form of a link with the page it opens, or None."""
        if state in self.answers:
            return self.answers[state]
        merged: dict[int | str, list[dict]] = {}
        for person, _into in state:
            if (last := self.follow(state, person)) != person:
                merged.setdefault(last, []).append(
                    _entry("Bryony", self.path(state, person), identity=str(uuid.UUID(int=person)))
                )
        live = {who: "Bryony" for who, to in state if who == to} | {
            to: f"{to} Vale" for to in self.target.values() if isinstance(to, str)
        }
        rows = [row for who, entries in merged.items() for row in _rows(self.path(state, who), *entries)]
        resolver = vault_module.WikilinkResolver.from_entries(
            self.root, [(self.path(state, who), title) for who, title in live.items()]
        )
        resolver.bound_claims = prior_claims.PriorClaims(self.root, False, rows)
        pages = {self.path(state, who).removesuffix(".md"): who for who in live}
        texts = {"Bryony", "bryony", "Bryony 2", "bryony 2"}
        for person, _into in state:
            full = self.path(state, person).removesuffix(".md")
            texts |= {full, full.split("/", 1)[1], "/".join(full.split("/")[-2:]), "/".join(full.split("/")[-2:]).lower()}
        found = {}
        for text in texts:
            canonical, warning = vault_module.normalize_wikilink(text, self.root, resolver=resolver)
            found[text] = None if warning else pages[canonical]
        for page, who in pages.items():
            short = resolver.short_link(page)
            canonical, warning = vault_module.normalize_wikilink(short, self.root, resolver=resolver)
            assert (canonical, warning) == (page, None), (state, who, short)
        self.answers[state] = found
        return found


@pytest.mark.parametrize("target", [
    {1: "Anna", 2: "Bella"},
    {1: "Anna", 2: 1},
    {1: "Anna", 2: "Bella", 3: "Clara"},
    {1: "Anna", 2: 1, 3: "Clara"},
], ids=["two people", "a copy", "three people", "a copy and another person"])
@pytest.mark.parametrize("layout", ["numbered", "folders", "titles", "mixed"])
def test_no_order_of_merges_and_undos_moves_a_link_to_another_person(
    tmp_path: Path, layout: str, target: dict[int, int | str]
) -> None:
    """A claim that wins over a live page, or a live page that wins over a claim: some order of creating, merging
    and undoing then sends an old link to somebody else. The writer of short links must give a link that leads
    to its own page in each state (`_World.links`).

    A link means the people whose page it names. While they all lead to one page it opens that page, else none.
    """
    world = _World(tmp_path, layout, target)
    seen: set[tuple] = set()

    def walk(state: tuple, opened: frozenset[tuple[str, int | str]], left: int) -> None:
        if (state, opened, left) in seen:
            return
        seen.add((state, opened, left))
        if not left:
            return
        for event, after in world.steps(state):
            # In the mixed layout a new page can hold the name in an earlier step of the order, as today.
            known = frozenset() if event == "create" and layout == "mixed" else opened
            found = world.links(after)
            for text, person in known:
                assert found[text] in (None, world.follow(after, person)), (state, event, after, text, person)
            fresh = set()
            for text, page in found.items():
                people = world.fits(after, text)
                lead = {world.follow(after, person) for person in people}
                assert page == (next(iter(lead)) if len(lead) == 1 else None), (state, event, after, text)
                if page is not None:
                    fresh |= {(text, person) for person in people}
            walk(after, known | fresh, left - 1)

    walk((), frozenset(), 6)
    assert len(world.answers) > 4


def test_a_copy_merged_into_its_namesake_makes_the_name_clear_again(tmp_path: Path) -> None:
    """A claim that counts as a page of its own, so the name stays ambiguous although one person is left."""
    world = _World(tmp_path, "folders", {1: "Anna", 2: 1})

    assert world.links(((1, 1), (2, 2)))["Bryony"] is None
    assert world.links(((1, 1), (2, 1)))["Bryony"] == 1


# ---- the readers agree ----------------------------------------------------------------------------------------

SECOND = f"{KB}/Notes/Contacts/Bryony (2).md"
WREN = f"{KB}/Notes/Contacts/Wren.md"
WREN_MERGED = f"{PEOPLE}/Wren.md"
LINKS = {
    # Each form of a link to a merged page, with a second person who holds its title.
    "Bryony": KEPT, "People/Bryony": KEPT, "people/bryony": KEPT,
    MERGED.removesuffix(".md"): KEPT, "bryony-draft": KEPT, EARLIER.removesuffix(".md"): KEPT,
    # That title names two people, and so does a file name that a live page and a merged one had.
    "bryony": None, "Wren": None, "wren": None,
    "Contacts/Wren": WREN, "People/Wren": KEPT,
}
#: The links that only a step after the title opens: an earlier file name, or Obsidian's rule. The prepared lookup
#: and the audit do not take those steps, for a page that stands either.
BEYOND_THE_TITLE = {"bryony-draft", "Contacts/Wren", "People/Bryony", "people/bryony", "People/Wren"}


@pytest.fixture
def namesakes(vault: Path) -> Path:
    """Bryony and a Wren are merged into Bryony Vale; another Bryony and another Wren stand."""
    _write(vault, KEPT, _page(
        "Bryony Vale", _entry("Bryony", MERGED, paths=(EARLIER,)), _entry("Wren", WREN_MERGED, identity=str(uuid.uuid4())),
    ))
    _write(vault, SECOND, _page("Bryony"))
    _write(vault, WREN, _page("Wren"))
    _write(vault, f"{KB}/Notes/links.md", _page("Links", body=" ".join(f"[[{link}]]" for link in LINKS)))
    memory_refs.ReferenceIndex(vault).rebuild_all()
    lexstore.ensure_fresh(vault)
    return vault


def _opened(canonical: str, warning: str | None) -> str | None:
    return None if warning else f"{canonical}.md"


def test_the_resolver_reads_each_form(namesakes: Path) -> None:
    """One link form that finds no claim, or that picks one of two people."""
    found = {link: _opened(*vault_module.normalize_wikilink(link, namesakes)) for link in LINKS}

    assert found == LINKS


def test_a_hidden_kept_page_is_not_named(namesakes: Path) -> None:
    """A link that tells a caller about a page it may not see, or that a hidden page makes ambiguous."""
    def visible(path: str) -> bool:
        return path != KEPT

    for link in ("People/Bryony", MERGED.removesuffix(".md")):
        canonical, warning = vault_module.normalize_wikilink(link, namesakes, visible=visible)
        assert warning is not None and "Vale" not in canonical + warning
    assert _opened(*vault_module.normalize_wikilink("Wren", namesakes, visible=visible)) == WREN


def test_the_writers_corpus_reads_each_form_as_the_resolver_does(namesakes: Path) -> None:
    """A guard that calls a link broken which the resolver opens, or opens one that the resolver refuses."""
    from evermatter import semantic_contract

    corpus = semantic_contract.build_corpus_context(namesakes)
    # A bare name counts its file name and title together there, so the title's second person makes it ambiguous.
    # An earlier file name names no page there, as for a page that was only moved.
    expected = LINKS | {"Bryony": None, "bryony-draft": None}

    found = semantic_contract.resolve_corpus_wikilinks(corpus, LINKS)

    assert {link: answer.path for link, answer in found.items()} == expected


def test_the_prepared_family_lookup_reads_each_form_as_the_resolver_does(namesakes: Path) -> None:
    """A prepared lookup that knows live pages alone, so a relation goes to the second person."""
    store = lexstore.get_store(namesakes)
    links = {link: page for link, page in LINKS.items() if link not in BEYOND_THE_TITLE}

    with closing(sqlite3.connect(store.path)) as conn:
        found = store.family_target_resolutions(
            conn, set(links), admit=lambda _: None, allowed=lambda _: True, proofs={},
        )

    opened = {
        link: f"{answer.canonical}.md" if answer.status == "resolved" else None for link, answer in found.items()
    }
    assert opened == links


def test_the_audit_flags_the_links_that_name_two_people_only(namesakes: Path) -> None:
    """A link through a claim that the audit calls broken, or a name of two people that it calls fine."""
    report = audit.audit(namesakes, categories=["broken_wikilink", "forward_reference"])
    flagged = {
        link for finding in report.findings if finding.path == f"{KB}/Notes/links.md"
        for link in LINKS if f"[[{link}]]" in finding.detail
    }

    assert flagged - BEYOND_THE_TITLE == {link for link, page in LINKS.items() if page is None}


def test_a_name_that_a_claim_and_a_live_page_share_makes_both_homonyms(namesakes: Path) -> None:
    """A restricted read that keeps the graph's answer for a name whose second page it must judge first."""
    resolver = vault_module.WikilinkResolver(namesakes)
    resolver.publication = object()

    assert {KEPT, SECOND, WREN} <= epistemic_graph._homonym_paths(namesakes, resolver, lambda: None)


def test_a_new_page_finds_a_merged_pages_names_taken(namesakes: Path) -> None:
    """A create that takes the name of a merged page without a question, so its links become ambiguous."""
    held = title_occupancy.name_holder(namesakes, lambda: vault_module.WikilinkResolver(namesakes))

    assert held("bryony-DRAFT.md") is False
    assert held("Wren.md", excluding=WREN) is True
    assert held("Bryony.md") is True
    assert held("Bryony.md", excluding=KEPT) is False


def test_a_moved_page_without_a_merge_keeps_the_order_of_today(vault: Path) -> None:
    """A move's earlier file name that counts beside a live name, as only a merged page's does."""
    old = f"{KB}/Notes/Old/Bryony.md"
    _write(vault, KEPT, _page("Bryony Vale").replace("type: insight\n", f"type: insight\nmoved_from: [{{path: '{old}'}}]\n", 1))
    memory_refs.ReferenceIndex(vault).rebuild_all()
    assert _opened(*vault_module.normalize_wikilink("Bryony", vault)) == KEPT

    _write(vault, SECOND, _page("Bryony"))
    memory_refs.ReferenceIndex(vault).rebuild_all()

    assert _opened(*vault_module.normalize_wikilink("Bryony", vault)) == SECOND
