"""The identity census and the corpus that a change of a few pages moves, against a full build of the same pages.

A save moves both by the pages that it changed. A page that the save did not name can change with them: one that
shares an identity with a changed page, or that links to it. The changes are drawn, so that such pages meet in
chains that no single example holds.
"""

from __future__ import annotations

import contextlib
import dataclasses
import random
from collections.abc import Mapping
from types import SimpleNamespace

import pytest

from evermatter import (
    prior_claims,
    relation_registry,
    semantic_contract,
    semantic_language_registry,
)
from evermatter.semantic_contract import StableIdentityCensus, StableIdentityEntry

KB = "Knowledge Base"
IDENTITIES = [f"00000000-0000-4000-8000-00000000000{number}" for number in range(1, 5)]
#: Few paths and fewer identities, so that pages often share one. Some differ in case, in a blank or only in their
#: folder. The reference scan leaves out `_archive/`, a page in `trash/` only owns references, and `Journal/` is not
#: managed.
PAGES = [
    f"{KB}/Notes/alpha.md", f"{KB}/Notes/alpha .md", f"{KB}/Notes/beta.md", f"{KB}/Notes/Beta.md",
    f"{KB}/Entities/alpha.md", f"{KB}/Entities/gamma.md", "Journal/delta.md",
]
APART = [f"{KB}/_archive/old.md", f"{KB}/trash/gone.md", f"{KB}/trash/Gone.md", f"{KB}/trash/Notes/alpha.md"]


def fields(value, *left_out):
    return {item.name: getattr(value, item.name) for item in dataclasses.fields(value) if item.name not in left_out}


def full_census(identities):
    """The census of `identities` (path to identity or None) as a build from nothing makes it."""
    apart = {path for path in identities if semantic_contract._is_reference_only_path(path)}
    return StableIdentityCensus(
        tuple(StableIdentityEntry(path, held) for path, held in identities.items() if path not in apart),
        tuple(StableIdentityEntry(path, held) for path, held in identities.items() if path in apart),
    )


def census_chain(rng, moves):
    """Move one census by drawn changes, and compare each step with a full build. Returns what the draws met."""
    held, census, met = {}, full_census({}), set()
    for _ in range(moves):
        folds = rng.random() < 0.3
        drawn = {
            path: None if rng.random() < 0.35 else SimpleNamespace(
                path=path, identity=(identity := rng.choice([None, *IDENTITIES])) or path,
                identity_kind="exomem_id" if identity else "path",
            )
            for path in rng.sample([*PAGES, *APART], rng.choice([1, 1, 1, 2, 4]))
        }
        before = census
        kept = {name: dict(value) if isinstance(value, Mapping) else value for name, value in fields(census).items()}
        refs = dict(census._canonical_refs_by_path)
        census = census.with_pages(drawn, casefold_paths=folds)

        spelled = {path.casefold() for path in drawn}
        held = {
            path: identity for path, identity in held.items()
            if path not in drawn and not (folds and path.casefold() in spelled)
        }
        held |= {
            path: page.identity if page.identity_kind == "exomem_id" else None
            for path, page in drawn.items() if page is not None
        }
        assert fields(census) == fields(full_census(held)), drawn
        assert fields(before) == kept, "a census that a reader may hold changed"
        met |= {
            "a page that the change does not name lost its reference" if refs[path] else
            "a page that the change does not name gained its reference"
            for path, ref in census._canonical_refs_by_path.items()
            if path not in drawn and path in refs and refs[path] != ref
        }
        met |= {"nothing changed"} if census is before else set()
    return met


CENSUS_CASES = {
    "a page that the change does not name lost its reference",
    "a page that the change does not name gained its reference",
    "nothing changed",
}


def test_a_moved_identity_census_is_the_one_that_a_full_build_gives():
    """Defect that this guards: a save gives a page the identity of a second page, and the second page keeps the
    reference that now names two pages, or stays without one after the first page is gone."""
    assert census_chain(random.Random(20), 3000) == CENSUS_CASES


#: Links by path, file name, title, anchor, a path or name that a page left, a folder, and to no page.
LINKS = [
    f"{KB}/Notes/alpha .md", f"{KB}/Old/left#^unit", "alpha", "Beta", "beta.md", f"{KB}/Notes/alpha", "Notes/beta", "Entities/alpha.md", "Notes/alpha#^unit", "#^unit",
    "First Title", "Area/Second", f"{KB}/Old/left", "left", f"{KB}/Notes/", "Journal/delta", "nowhere", f"{KB}/nowhere",
]
TITLES = ["First Title", "Area/Second", "alpha", "gamma", "Nowhere"]


def drawn_page(rng):
    lines = [f"title: {rng.choice(TITLES)}", "type: insight", f"status: {rng.choice(['active', 'superseded'])}"]
    if identity := rng.choice([None, None, *IDENTITIES]):
        lines.append(f"exomem_id: {identity}")
    if rng.random() < 0.4:
        lines.append(f"moved_from:\n- path: {KB}/Old/left.md")
    for field in ("superseded_by", "sources", "related"):
        if rng.random() < 0.25:
            lines.append(f'{field}:\n- "[[{rng.choice(LINKS)}]]"')
    links = "".join(f"- {rng.choice(['supports', 'refines'])} [[{rng.choice(LINKS)}]]\n" for _ in range(rng.randrange(4)))
    return "---\n" + "\n".join(lines) + f"\n---\n\n- [claim] Wording {rng.randrange(3)}. ^unit\n\n## Relations\n{links}"


#: What holds the same facts in another form, or the store that the corpus was read from.
NOT_COMPARED = {"resolver_link_index", "obsidian_rule", "prior_claims", "registry", "identity_census"}


def assert_same_corpus(moved, full, why):
    for name, expected in fields(full, *NOT_COMPARED).items():
        assert getattr(moved, name) == expected, (name, why)
    assert fields(moved.identity_census) == fields(full.identity_census), why


def corpus_chain(rng, moves, root, moving):
    """Save, move and delete drawn pages in one corpus, and compare each step with a full build of its pages.

    Within `moving(claims)` no full build runs, and the index of the vault holds `claims`. Returns how the steps
    reached a page that they do not name."""
    registry = relation_registry.core_registry()
    claims = prior_claims.PriorClaims(root, False, [])

    def full(states, census, claims):
        return semantic_contract._context_from_state_map(
            root, states, registry, census, writer_visibility=None, prior_claims=claims,
        )

    texts, states, corpus, met = {}, {}, full({}, full_census({}), claims), set()
    for _ in range(moves):
        drawn = {
            path: None if rng.random() < 0.3 else drawn_page(rng) for path in rng.sample(PAGES, rng.choice([1, 1, 2, 3]))
        }
        kind = rng.random() if texts else 1.0
        some = rng.choice(sorted(texts) or PAGES)
        if kind < 0.25:
            # A move: the same page leaves one path and comes to another.
            drawn = {some: None, rng.choice([path for path in PAGES if path != some]): texts[some]}
        elif kind < 0.6:
            # An edit below the frontmatter, so the claims on the paths that pages left stay as the index has them.
            drawn = {some: "---\n".join([*texts[some].split("---\n")[:2], drawn_page(rng).split("---\n")[2]])}
        indexed = claims
        claims = claims.with_pages({path: None if text is None else text.encode() for path, text in drawn.items()})
        changed = {
            path: None if text is None else semantic_contract.build_page_state(root, path, text)
            for path, text in drawn.items()
        }
        before = corpus
        with moving(indexed):
            corpus = corpus.with_pages(changed, prior_claims=None if 0.25 <= kind < 0.6 else claims)
        for path, text in drawn.items():
            for table, value in ((texts, text), (states, changed[path])):
                table.pop(path, None)
                if value is not None:
                    table[path] = value
        census = full_census({
            path: page.identity if page.identity_kind == "exomem_id" else None for path, page in states.items()
        })
        assert_same_corpus(corpus, full(states, census, claims), drawn)
        for fact in {*corpus.relation_facts} - {*before.relation_facts}:
            if fact.authored_path not in drawn:
                followed = corpus.prior_claims is None and fact.raw_target.startswith(f"{KB}/Old/")
                met.add("by a path that the edited page left" if followed else "by another link")
    return met


@pytest.fixture
def moving(monkeypatch):
    """A context in which the corpus may only move: a full build of the census or of the corpus fails the test."""
    # `beta.md` and `Beta.md` are two pages here, on each platform.
    monkeypatch.setenv("EVERMATTER_CASEFOLD_PATHS", "0")

    def refuse(*_arguments, **_keywords):
        raise AssertionError("a change of a few pages built everything again")

    @contextlib.contextmanager
    def context(indexed):
        with monkeypatch.context() as patch:
            patch.setattr(prior_claims, "current", lambda _root: indexed)
            patch.setattr(semantic_contract, "_context_from_state_map", refuse)
            patch.setattr(StableIdentityCensus, "__post_init__", refuse)
            yield

    return context


def test_a_moved_corpus_is_the_one_that_a_full_build_gives(tmp_path, moving):
    """Defect that this guards: a page comes to a path or a title that another page's link names, or leaves it, and
    that link stays as it was in the facts or in the maps by page, so a check of the next save judges a vault that no
    build would give."""
    (tmp_path / KB).mkdir()
    assert corpus_chain(random.Random(11), 300, tmp_path, moving) == {
        "by another link", "by a path that the edited page left",
    }


def test_a_commit_moves_the_census_to_the_one_that_a_walk_of_the_files_gives(tmp_path):
    """Defect that this guards: the corpus that follows a commit keeps an owner that went to the trash or to the
    archive, or misses one that came back, so a reference resolves to no page or to the wrong one."""
    rng, registry = random.Random(11), relation_registry.core_registry()
    # One spelling of each name, so that the test holds on a file system that folds case.
    paths = list({path.casefold(): path for path in (*PAGES, *APART)}.values())
    (tmp_path / KB).mkdir()
    corpus = semantic_contract._build_corpus_context_with_census(tmp_path)[0]
    for _ in range(40):
        drawn = rng.sample(paths, rng.choice([1, 2, 3]))
        for rel in drawn:
            page = tmp_path / rel
            page.parent.mkdir(parents=True, exist_ok=True)
            if rng.random() < 0.35:
                page.unlink(missing_ok=True)
            else:
                page.write_text(drawn_page(rng), encoding="utf-8")
        corpus = semantic_contract._reconcile_markdown_delta(
            tmp_path, corpus, tuple(drawn), relation_definitions=registry,
            language=semantic_language_registry.load_registry(tmp_path),
        )
        walked = semantic_contract._build_corpus_context_with_census(tmp_path)[0]
        assert fields(corpus.identity_census) == fields(walked.identity_census), drawn


@pytest.mark.parametrize("folder", ["trash", "_trash"])
def test_a_page_in_the_trash_is_no_page_of_the_followed_corpus(tmp_path, folder):
    """Defect that this guards: after a deletion in a vault of files, the service takes the deleted page for a page of the
    vault, or its identity for one in use, until the next full build."""
    kept, gone = f"{KB}/Notes/alpha.md", f"{KB}/{folder}/gone.md"
    for rel in (kept, gone):
        (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / kept).write_text("# Alpha\n", encoding="utf-8")
    corpus = semantic_contract._build_corpus_context_with_census(tmp_path)[0]
    (tmp_path / gone).write_text(f"---\nexomem_id: {IDENTITIES[0]}\n---\n\n# Gone\n", encoding="utf-8")

    followed = semantic_contract._reconcile_markdown_delta(
        tmp_path, corpus, (gone,), relation_definitions=relation_registry.core_registry(),
        language=semantic_language_registry.load_registry(tmp_path),
    )

    walked = semantic_contract._build_corpus_context_with_census(tmp_path)[0]
    assert set(followed.pages) == set(walked.pages) == {kept}
    assert fields(followed.identity_census) == fields(walked.identity_census)


def test_the_work_of_one_saved_page_does_not_grow_with_the_vault(tmp_path, monkeypatch):
    """Defect that this guards: each save reads every entry of the census and every fact of the corpus again, so the
    answer to a saved page comes later the more pages a vault has. The same page is saved into a small and into a
    larger vault, and as many facts are read and put into maps for it in both."""
    (tmp_path / KB).mkdir()
    registry = relation_registry.core_registry()
    author = semantic_contract.RelationFact.__dict__["authored_path"]
    work = {"authors read": 0, "facts put into maps": 0, "census builds": 0}

    def read_author(fact):
        work["authors read"] += 1
        return author.__get__(fact)

    def page(number):
        text = f"---\ntitle: Page {number}\ntype: insight\nstatus: active\n---\n\n## Relations\n- supports [[Page 0]]\n"
        return semantic_contract.build_page_state(tmp_path, f"{KB}/Notes/page-{number}.md", text)

    def work_of_a_save(pages):
        states = {state.path: state for state in map(page, range(pages))}
        corpus = semantic_contract._context_from_state_map(
            tmp_path, states, registry, StableIdentityCensus.from_states(states.values()), writer_visibility=None,
        )
        link_maps, build = semantic_contract._link_maps, StableIdentityCensus.__post_init__

        def counted_maps(facts, held):
            work["facts put into maps"] += len(facts)
            return link_maps(facts, held)

        def counted_build(census):
            work["census builds"] += 1
            build(census)

        work.update(dict.fromkeys(work, 0))
        with monkeypatch.context() as patch:
            patch.setattr(semantic_contract.RelationFact, "authored_path", property(read_author, author.__set__))
            patch.setattr(semantic_contract, "_link_maps", counted_maps)
            patch.setattr(StableIdentityCensus, "__post_init__", counted_build)
            moved = corpus.with_pages({f"{KB}/Notes/page-new.md": page("new")}, prior_claims=None)
        assert len(moved.relation_facts) == pages + 1
        return dict(work)

    small = work_of_a_save(10)
    assert small["facts put into maps"] == 1 and small["census builds"] == 0
    assert work_of_a_save(200) == small
