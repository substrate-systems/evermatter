"""The connectivity lane — a weaker sibling of the typed-relation predicate.

A weaker lane runs when no typed edge qualifies, so an authored relation of any
family connects a page instead of forcing a reviewed-none round trip.

Two boundaries are deliberate. Frontmatter provenance does not count, mirroring
the relation-debt audit, which also ignores `sources:` — otherwise every
adoption-compiled note would satisfy the gate by construction. Body wikilinks use
the weaker lane only when their outbound target resolves to the existing
connectable set; no per-link relation fact is constructed.

These also pin the three things that must not break — the typed predicate's
meaning, the empty-corpus bootstrap carve-out, and non-vacuity.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import (
    memory_schema,
    relation_barrier,
    relation_registry,
    semantic_contract,
    semantic_language_registry,
)


def _contracts() -> memory_schema.ResolvedMemoryContracts:
    return memory_schema.ResolvedMemoryContracts(
        validation="strict",
        matched_contracts=(("test", "Knowledge Base/_Schema/contracts/test.yaml"),),
        constraints=(),
        conflicts=(),
    )

_SOURCE_PAGE = "Knowledge Base/Sources/Articles/2026-05-04-example-capture.md"

# The minimum-unit gate is a separate, unrelated obligation. Pages under test
# carry one so a `missing_semantic_unit` block cannot be mistaken for a
# relation-disposition block.
_OBS = "## Observations\n\n- [constraint] Keep the boundary explicit.\n\n"


def _source(
    *,
    title: str = "Page",
    page_type: str | None = "insight",
    project: str | None = "atlas",
    status: str = "active",
    extra: str = "",
    body: str = "## Observations\n\n- [constraint] Keep the boundary explicit.\n",
) -> str:
    fields = [f"title: {title}", f"status: {status}"]
    if page_type is not None:
        fields.insert(1, f"type: {page_type}")
    if project is not None:
        fields.append(f"project: {project}")
    if extra:
        fields.extend(extra.rstrip().splitlines())
    return "---\n" + "\n".join(fields) + "\n---\n\n" + body


def _state(tmp_path: Path, rel_path: str, source: str) -> semantic_contract.SemanticPageState:
    return semantic_contract.build_page_state(
        tmp_path,
        rel_path,
        source,
        relation_registry=relation_registry.core_registry(),
        language_registry=semantic_language_registry.core_registry(),
        review_fingerprint="review-v1",
    )


def _corpus(tmp_path: Path, *states) -> semantic_contract.SemanticCorpusContext:
    return semantic_contract.SemanticCorpusContext.from_states(
        tmp_path,
        states,
        registry=relation_registry.core_registry(),
        identity_census=semantic_contract.StableIdentityCensus(
            tuple(
                semantic_contract.StableIdentityEntry(state.path, None)
                for state in states
            )
        ),
    )


def _target(tmp_path: Path) -> semantic_contract.SemanticPageState:
    return _state(
        tmp_path,
        "Knowledge Base/Notes/Patterns/target.md",
        _source(title="Target", page_type="pattern"),
    )


def _captured_source(tmp_path: Path) -> semantic_contract.SemanticPageState:
    return _state(
        tmp_path,
        _SOURCE_PAGE,
        "---\ntype: source\nsource_type: article\ncaptured: 2026-05-04\n"
        "ingested_into: []\n---\n\n# Example capture\n",
    )


def _disposition(tmp_path: Path, page, *others, operation: str = "edit", before=None):
    after_corpus = _corpus(tmp_path, page, *others)
    before_corpus = _corpus(tmp_path, *others) if before is None else after_corpus
    result = semantic_contract.evaluate(
        before=before,
        after=page,
        operation=operation,
        mode="precommit",
        before_contracts=_contracts(),
        after_contracts=_contracts(),
        before_corpus=before_corpus,
        after_corpus=after_corpus,
    )
    return result


# --------------------------------------------------------------------------
# The typed predicate must not change meaning.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ("cites", "evidenced_by", "derived_from", "links_to"))
def test_qualify_relation_still_rejects_every_excluded_family(
    tmp_path: Path, kind: str
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=f"## Relations\n- {kind} [[Target]]\n"),
    )
    corpus = _corpus(tmp_path, page, _target(tmp_path))

    qualified = semantic_contract.qualify_relation(
        corpus.outbound[page.path][0],
        registry=relation_registry.core_registry(),
        corpus=corpus,
    )

    assert not qualified.qualifies
    assert "excluded_family" in qualified.reasons


@pytest.mark.parametrize("kind", ("part_of", "contains", "extends"))
def test_composition_relations_qualify_as_typed_edges(
    tmp_path: Path, kind: str
) -> None:
    """Structural relations are real epistemic edges, not excluded families."""
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=f"## Relations\n- {kind} [[Knowledge Base/Notes/Patterns/target]]\n"),
    )

    result = _disposition(tmp_path, page, _target(tmp_path))

    assert result.relation_disposition.satisfied is True
    assert result.relation_disposition.qualifying_signal == "typed"
    codes = {finding.code for finding in result.findings}
    assert "RELATION_TYPED_EDGE_ABSENT" not in codes


def test_qualify_connectivity_accepts_what_the_typed_lane_excludes(
    tmp_path: Path,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body="## Relations\n- cites [[Target]]\n"),
    )
    corpus = _corpus(tmp_path, page, _target(tmp_path))
    fact = corpus.outbound[page.path][0]

    assert not semantic_contract.qualify_relation(
        fact, registry=relation_registry.core_registry(), corpus=corpus
    ).qualifies
    assert semantic_contract.qualify_connectivity(
        fact, registry=relation_registry.core_registry(), corpus=corpus
    ).qualifies


def test_unregistered_relation_is_advisory_but_never_qualifies(
    tmp_path: Path,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(
            body=(
                _OBS
                + "## Relations\n"
                + "- parent [[Knowledge Base/Notes/Patterns/target]]\n"
            )
        ),
    )
    target = _target(tmp_path)
    corpus = _corpus(tmp_path, page, target)
    fact = corpus.outbound[page.path][0]

    assert not semantic_contract.qualify_relation(
        fact, registry=relation_registry.core_registry(), corpus=corpus
    ).qualifies
    assert not semantic_contract.qualify_connectivity(
        fact, registry=relation_registry.core_registry(), corpus=corpus
    ).qualifies

    result = _disposition(tmp_path, page, target)
    finding = next(
        finding
        for finding in result.findings
        if finding.code == "unregistered_relation"
    )
    assert finding.severity == "warning"
    assert result.relation_disposition.satisfied is False
    assert "RELATION_DISPOSITION_MISSING" in {item.code for item in result.warnings}
    assert result.should_block is False


def test_unregistered_warning_does_not_block_separately_connected_page(
    tmp_path: Path,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(
            body=(
                _OBS
                + "## Relations\n"
                + "- cites [[Knowledge Base/Notes/Patterns/target]]\n"
                + "- parent [[Knowledge Base/Notes/Patterns/target]]\n"
            )
        ),
    )

    result = _disposition(tmp_path, page, _target(tmp_path))
    finding = next(
        finding
        for finding in result.findings
        if finding.code == "unregistered_relation"
    )
    assert finding.severity == "warning"
    assert result.relation_disposition.satisfied is True
    assert result.relation_disposition.qualifying_signal == "connectivity"
    assert result.should_block is False


# --------------------------------------------------------------------------
# What the weaker lane does and does not count.
# --------------------------------------------------------------------------


def test_typed_relation_reports_typed_and_emits_no_typed_edge_warning(
    tmp_path: Path,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body="## Relations\n- refines [[Knowledge Base/Notes/Patterns/target]]\n"),
    )

    result = _disposition(tmp_path, page, _target(tmp_path))

    assert result.relation_disposition.qualifying_signal == "typed"
    codes = {finding.code for finding in result.findings}
    assert "RELATION_TYPED_EDGE_ABSENT" not in codes
    assert "RELATION_AUTHORED_ALL_GENERIC" not in codes


@pytest.mark.parametrize("incoming", (False, True))
def test_generic_authorship_stays_writable_and_visible_beside_incoming_specificity(
    tmp_path: Path, incoming: bool,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + "## Relations\n- relates_to [[Knowledge Base/Notes/Patterns/target]]\n"),
    )
    target = _state(
        tmp_path,
        "Knowledge Base/Notes/Patterns/target.md",
        _source(title="Target", page_type="pattern", body=(
            _OBS + "## Relations\n- supports [[Knowledge Base/Notes/Insights/page]]\n"
            if incoming else _OBS
        )),
    )

    result = _disposition(tmp_path, page, target)

    assert result.should_block is False
    assert result.relation_disposition.qualifying_signal == ("typed" if incoming else "connectivity")
    advisories = [finding for finding in result.warnings if finding.code == "RELATION_AUTHORED_ALL_GENERIC"]
    assert len(advisories) == 1
    assert advisories[0].remediation
    corpus = _corpus(tmp_path, page, target)
    [authored] = semantic_contract.writer_authored_facts(page, corpus)
    assert "generic_relation" in semantic_contract.qualify_relation(
        authored, registry=corpus.registry_for(page.path), corpus=corpus,
    ).reasons


@pytest.mark.parametrize("specific", ("supports", "refines"))
def test_specific_authorship_does_not_receive_all_generic_advice(
    tmp_path: Path, specific: str,
) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + f"## Relations\n- {specific} [[Knowledge Base/Notes/Patterns/target]]\n"),
    )
    result = _disposition(tmp_path, page, _target(tmp_path))
    assert result.relation_disposition.qualifying_signal == "typed"
    assert "RELATION_AUTHORED_ALL_GENERIC" not in {finding.code for finding in result.findings}


def test_specific_extension_of_generic_parent_still_qualifies_through_its_alias(tmp_path: Path) -> None:
    registry = relation_registry.load_registry(proposal={
        "schema_version": 1,
        "extensions": {"research.shares_method": {
            "parent": relation_registry.core_registry().generic_key,
            "description": "Uses the same documented method",
            "aliases": ["shares_method"],
        }},
    })
    path = "Knowledge Base/Notes/Insights/page.md"
    page = semantic_contract.build_page_state(
        tmp_path, path,
        _source(body=_OBS + "## Relations\n- shares_method [[Knowledge Base/Notes/Patterns/target]]\n"),
        relation_registry=registry,
        language_registry=semantic_language_registry.core_registry(),
    )
    target = _target(tmp_path)
    corpus = semantic_contract.SemanticCorpusContext.from_states(
        tmp_path, [page, target], registry=registry,
        identity_census=semantic_contract.StableIdentityCensus(tuple(
            semantic_contract.StableIdentityEntry(state.path, None) for state in (page, target)
        )),
    )
    result = semantic_contract.evaluate(
        before=None, after=page, operation="create", mode="precommit",
        before_contracts=_contracts(), after_contracts=_contracts(),
        before_corpus=_corpus(tmp_path, target), after_corpus=corpus,
    )
    assert result.relation_disposition.qualifying_signal == "typed"
    assert "RELATION_AUTHORED_ALL_GENERIC" not in {finding.code for finding in result.findings}


def test_withheld_generic_target_and_absent_target_have_the_same_quality_feedback(tmp_path: Path) -> None:
    from dataclasses import replace

    page = _state(
        tmp_path, "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + "## Relations\n- relates_to [[Knowledge Base/Notes/Patterns/target]]\n"),
    )
    target = _target(tmp_path)
    results = []
    for states in ((page, target), (page,)):
        corpus = replace(_corpus(tmp_path, *states), writer_visibility=lambda path: path != target.path)
        result = semantic_contract.evaluate(
            before=None, after=page, operation="create", mode="precommit",
            before_contracts=_contracts(), after_contracts=_contracts(),
            before_corpus=corpus, after_corpus=corpus,
        )
        results.append([finding.as_dict() for finding in result.findings if finding.code.startswith("RELATION_")])
    assert results[0] == results[1]
    assert "RELATION_AUTHORED_ALL_GENERIC" not in {finding["code"] for finding in results[0]}


@pytest.mark.parametrize("link", ["guess", "Earlier guess", "Guess"], ids=["stem", "prior-stem", "title"])
def test_a_link_to_a_new_page_counts_the_same_whether_a_withheld_namesake_makes_it_ambiguous(
    tmp_path: Path, link: str
) -> None:
    """A visible page already links the new page, so only a withheld page of its name could leave it unconnected."""
    from dataclasses import replace

    from evermatter import prior_claims

    guess = "Knowledge Base/Notes/Insights/guess.md"
    claims = prior_claims.PriorClaims(tmp_path, False, [("Knowledge Base/Notes/Earlier guess.md", guess, "Earlier guess")])
    page = _state(tmp_path, guess, _source(title="Guess"))
    author = _state(
        tmp_path, "Knowledge Base/Notes/Insights/a.md",
        _source(title="A", body=_OBS + f"## Relations\n- supports [[{link}]]\n"),
    )
    title, stem = ("Guess", "guess") if link != "Earlier guess" else ("Earlier guess", "Earlier guess")
    withheld = _state(
        tmp_path, f"Knowledge Base/Notes/Patterns/{stem}.md", _source(title=title, page_type="pattern")
    )

    def judged(*states: semantic_contract.SemanticPageState, visible) -> list[str]:
        corpus = replace(
            semantic_contract.SemanticCorpusContext.from_states(
                tmp_path, states, registry=relation_registry.core_registry(),
                identity_census=semantic_contract.StableIdentityCensus(
                    tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in states)
                ),
                prior_claims=claims,
            ),
            writer_visibility=visible,
        )
        result = semantic_contract.evaluate(
            before=None, after=page, operation="create", mode="precommit",
            before_contracts=_contracts(), after_contracts=_contracts(),
            before_corpus=corpus, after_corpus=corpus,
        )
        return [finding.code for finding in result.findings]

    hides = lambda path: path != withheld.path  # noqa: E731
    absent = judged(page, author, visible=hides)
    assert judged(page, author, withheld, visible=hides) == absent
    assert "RELATION_DISPOSITION_MISSING" not in absent
    # The owner's own vault does hold the ambiguity, so the owner's answer keeps it.
    assert "RELATION_DISPOSITION_MISSING" in judged(page, author, withheld, visible=None)


def _linked_corpus(tmp_path: Path, pages: int, rows: list) -> semantic_contract.SemanticCorpusContext:
    """Pages that support each other by path, by name and by an earlier name, beside a withheld namesake of the first."""
    from dataclasses import replace

    from evermatter import prior_claims

    folder = "Knowledge Base/Notes/Insights"
    states = [
        _state(tmp_path, f"{folder}/page-{at:02d}.md", _source(title=f"Page {at:02d}", body=_OBS + "## Relations\n" + "".join(
            f"- supports [[{link}]]\n" for link in (
                f"{folder}/page-{(at + 1) % pages:02d}", f"page-{(at + 2) % pages:02d}", f"Old {(at + 3) % pages:02d}", "page-00", "Knowledge Base/Private/page-00.md"))))
        for at in range(pages)
    ]
    withheld = _state(tmp_path, "Knowledge Base/Private/page-00.md", _source(body=_OBS + f"## Relations\n- supports [[{folder}/page-01]]\n"))
    rows.extend((f"Knowledge Base/Notes/Old {at:02d}.md", state.path, f"Old {at:02d}") for at, state in enumerate(states))
    corpus = semantic_contract.SemanticCorpusContext.from_states(
        tmp_path, [*states, withheld], registry=relation_registry.core_registry(),
        identity_census=semantic_contract.StableIdentityCensus(
            tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in (*states, withheld))),
        prior_claims=prior_claims.PriorClaims(tmp_path, False, rows),
    )
    return replace(corpus, writer_visibility=lambda path: path != withheld.path)


def test_a_move_beside_hidden_pages_reads_the_vault_once_however_many_pages_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counts the pages that are derived again and the prior paths that are read, for each side of the move."""
    from evermatter import semantic_writes, vault

    counted = {"pages": 0, "prior paths": 0}

    class Rows(list):
        def __iter__(self):  # noqa: ANN204
            counted["prior paths"] += len(self)
            return super().__iter__()

    derive = semantic_contract._derive_relation_facts

    def deriving(root, states, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        counted["pages"] += len(states)
        return derive(root, states, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "_derive_relation_facts", deriving)

    def work(pages: int) -> dict[str, int]:
        before, after = (_linked_corpus(tmp_path, pages, Rows()) for _ in range(2))
        monkeypatch.setattr(vault, "writer_link_visibility", lambda _root: after.writer_visibility)
        counted.update(dict.fromkeys(counted, 0))
        assert semantic_writes._move_evaluation_pairs(
            old_path=None, new_path=None, changed={}, before_corpus=before, after_corpus=after) == ()
        return dict(counted)

    few, many = work(6), work(24)
    assert few["pages"] == 2 * 6 and many["pages"] == 2 * 24
    assert many["prior paths"] <= 4 * few["prior paths"]


def test_the_facts_of_a_whole_view_are_those_of_each_page_judged_alone(tmp_path: Path) -> None:
    corpus = _linked_corpus(tmp_path, 6, [])
    view = semantic_contract.relations_in_view(corpus, corpus.writer_visibility)
    for page in corpus.pages.values():
        alone = semantic_contract.writer_view_relations(page, corpus)
        assert semantic_contract.writer_view_relations(page, corpus, view=view) == alone
    outbound, inbound, _visible = semantic_contract.writer_view_relations(
        corpus.pages["Knowledge Base/Notes/Insights/page-00.md"], corpus, view=view)
    assert len(outbound) == 5 and len(inbound) == 3 + 6


def test_a_page_judged_alone_has_every_relation_that_can_reach_it(tmp_path: Path) -> None:
    """The links are the ones whose target a hidden page can change: a prior path, a title that a hidden page shares, a
    field that names the source of its relation, a heading, a semantic unit, and the same link written twice."""
    from dataclasses import replace

    from evermatter import prior_claims

    folder = "Knowledge Base/Notes/Insights"
    unit = "## Observations\n\n- [constraint] Keep the boundary explicit. ^rule\n\n"
    other = "- supports [[Elsewhere]]\n- supports [[Nowhere]]\n"
    shown = [
        _state(tmp_path, f"{folder}/harbour.md", _source(title="Harbour tides", body=unit + "## Relations\n- supports [[Lamp]]\n")),
        _state(tmp_path, f"{folder}/lamp.md", _source(title="Lamp", body=unit)),
        _state(tmp_path, f"{folder}/elsewhere.md", _source(title="Elsewhere", body=unit)),
        *(_state(tmp_path, f"{folder}/linker-{at}.md", _source(title=f"Linker {at}", extra=extra, body=_OBS + (
            f"## Relations\n{links}{other}")))
          for at, (extra, links) in enumerate((
              ("", "- supports [[Harbour tides]]\n- supports [[Harbour tides]]\n- refines [[Harbour tides]]\n"),
              ("", "- supports [[Old harbour]]\n- supports [[harbour#Observations]]\n"),
              ("", f"- supports [[{folder}/harbour#^rule]]\n- supports [[HARBOUR|the tides]]\n"),
              ("superseded_by: '[[harbour]]'\nsupersedes:\n  - '[[Lamp]]'", ""),
          ))),
    ]
    hidden = [
        _state(tmp_path, "Knowledge Base/Private/tides.md", _source(title="Harbour tides", body=unit)),
        _state(tmp_path, "Knowledge Base/Private/harbour.md", _source(
            title="Hidden", extra="supersedes: '[[Lamp]]'", body=_OBS + "## Relations\n- supports [[Harbour tides]]\n")),
    ]
    corpus = semantic_contract.SemanticCorpusContext.from_states(
        tmp_path, [*shown, *hidden], registry=relation_registry.core_registry(),
        identity_census=semantic_contract.StableIdentityCensus(
            tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in (*shown, *hidden))),
        prior_claims=prior_claims.PriorClaims(
            tmp_path, False, [("Knowledge Base/Notes/Old harbour.md", f"{folder}/harbour.md", "Old harbour")]),
    )
    corpus = replace(corpus, writer_visibility=lambda path: not path.startswith("Knowledge Base/Private/"))
    view = semantic_contract.relations_in_view(corpus, corpus.writer_visibility)
    for page in shown:
        assert semantic_contract.writer_view_relations(page, corpus) == (
            semantic_contract.writer_view_relations(page, corpus, view=view))
    outbound, inbound, _visible = semantic_contract.writer_view_relations(shown[0], corpus)
    linked = sorted((fact.authored_path[-4], fact.raw_target) for fact in (*outbound, *inbound) if fact.authored_path != shown[0].path)
    assert linked == [
        ("0", "Harbour tides"), ("0", "Harbour tides"), ("0", "Harbour tides"), ("1", "Old harbour"),
        ("1", "harbour#Observations"), ("2", "HARBOUR|the tides"), ("2", f"{folder}/harbour#^rule"), ("3", "harbour"),
    ]


def test_an_edit_beside_hidden_pages_resolves_only_the_links_that_can_reach_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each page that linked to the edited page had all its other relations resolved again, for both sides of the edit."""
    from dataclasses import replace

    from evermatter import vault

    resolved: list[str] = []
    resolve = semantic_contract._resolve_target

    def counting(root, raw_target, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        resolved.append(raw_target)
        return resolve(root, raw_target, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "_resolve_target", counting)
    folder, hidden = "Knowledge Base/Notes/Insights", "Knowledge Base/Private/page.md"
    monkeypatch.setattr(vault, "writer_link_visibility", lambda _root: lambda path: path != hidden)

    def work(pages: int, others: int) -> int:
        linkers = [
            _state(tmp_path, f"{folder}/page-{at:02d}.md", _source(title=f"Page {at:02d}", body=_OBS + "## Relations\n"
                   "- supports [[Target]]\n" + "".join(f"- supports [[Other {at} {n}]]\n" for n in range(others))))
            for at in range(pages)
        ]
        rest = [*linkers, _state(tmp_path, hidden, _source(title="Target"))]
        before = _target(tmp_path)
        after = _state(tmp_path, before.path, _source(title="Target", page_type="pattern", body=_OBS + "One more line.\n"))
        sides = [replace(_corpus(tmp_path, page, *rest), writer_visibility=lambda path: path != hidden) for page in (before, after)]
        resolved.clear()
        result = semantic_contract.evaluate(
            before=before, after=after, operation="edit", mode="precommit", before_contracts=_contracts(),
            after_contracts=_contracts(), before_corpus=sides[0], after_corpus=sides[1],
        )
        assert result.relation_disposition.satisfied
        return len(resolved)

    few, more, bare = work(4, 10), work(8, 10), work(4, 0)
    # The linkers name one target, so each side of the edit resolves it once, however many pages link to it.
    assert few == more == bare == 2, (few, more, bare)


def test_a_restricted_writers_links_resolve_over_one_resolver_however_many_pages_it_judges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restricted writer's recovery builds the corpus's resolver again for every page it judges.

    Its cost then grows with the square of the corpus; the filter still hides the withheld page."""
    from dataclasses import replace

    from evermatter import vault

    builds: list[int] = []
    real = vault.WikilinkResolver.from_entries.__func__

    def counting(cls, *arguments, **keywords):
        builds.append(1)
        return real(cls, *arguments, **keywords)

    monkeypatch.setattr(vault.WikilinkResolver, "from_entries", classmethod(counting))
    shown = _target(tmp_path)
    withheld = _state(
        tmp_path, "Knowledge Base/Notes/Patterns/withheld.md", _source(title="Withheld", page_type="pattern")
    )

    def builds_for(pages: int) -> tuple[int, list[tuple[str, str]]]:
        linkers = [
            _state(
                tmp_path,
                f"Knowledge Base/Notes/Insights/page-{n:02d}.md",
                _source(
                    title=f"Page {n:02d}",
                    body=_OBS + "## Relations\n- relates_to [[Knowledge Base/Notes/Patterns/target]]\n"
                    "- relates_to [[Knowledge Base/Notes/Patterns/withheld]]\n",
                ),
            )
            for n in range(pages)
        ]
        corpus = replace(
            _corpus(tmp_path, shown, withheld, *linkers),
            writer_visibility=lambda path: path != withheld.path,
        )
        builds.clear()
        facts = [fact for page in linkers for fact in semantic_contract.writer_authored_facts(page, corpus)]
        return len(builds), sorted({(fact.raw_target, fact.target_status) for fact in facts})

    few = builds_for(2)
    many = builds_for(12)

    assert few == many
    assert few[1] == [
        ("Knowledge Base/Notes/Patterns/target", "resolved"),
        ("Knowledge Base/Notes/Patterns/withheld", "unresolved"),
    ]


def test_cited_provenance_alone_does_not_satisfy_the_disposition(
    tmp_path: Path,
) -> None:
    """Connectivity mirrors the relation-debt audit, which ignores `sources:`.

    Provenance is a vertical edge to raw material and says nothing about how a
    conclusion relates to other conclusions. Every adoption-compiled note carries
    it by construction, so counting it would make the gate a no-op for exactly the
    bulk-import case that most needs review.
    """
    captured = _captured_source(tmp_path)
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(extra=f'sources: ["[[{_SOURCE_PAGE.removesuffix(".md")}]]"]'),
    )
    corpus = _corpus(tmp_path, page, captured)

    # The Source stays a legal connectivity *target* — that separation is what
    # protects the bootstrap carve-out — but frontmatter origin does not qualify.
    assert captured.path in corpus.connectable_target_paths
    assert captured.path not in corpus.eligible_governed_paths

    result = _disposition(tmp_path, page, captured)
    assert result.relation_disposition.satisfied is False
    assert result.relation_disposition.kind == "missing"


def test_resolved_body_wikilink_satisfies_connectivity_without_a_fact(
    tmp_path: Path,
) -> None:
    """Resolved page-state links qualify by set membership, never as facts."""
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + "This builds on [[Knowledge Base/Notes/Patterns/target]].\n"),
    )
    corpus = _corpus(tmp_path, page, _target(tmp_path))

    assert [target for target, _ in page.body_wikilinks] == [
        "Knowledge Base/Notes/Patterns/target"
    ]
    assert corpus.outbound.get(page.path, ()) == ()

    result = _disposition(tmp_path, page, _target(tmp_path))
    disposition = result.relation_disposition
    assert disposition.kind == "qualifying_relation"
    assert disposition.satisfied is True
    assert disposition.qualifying_signal == "connectivity"
    assert disposition.qualifying_facts == ()
    assert result.should_block is False

    warning = next(
        finding
        for finding in result.findings
        if finding.code == "RELATION_TYPED_EDGE_ABSENT"
    )
    assert warning.severity == "warning"


def test_body_wikilink_to_captured_source_satisfies_connectivity(tmp_path: Path) -> None:
    captured = _captured_source(tmp_path)
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + f"Evidence lives in [[{_SOURCE_PAGE.removesuffix('.md')}]].\n"),
    )

    result = _disposition(tmp_path, page, captured)

    assert result.relation_disposition.satisfied is True
    assert result.relation_disposition.qualifying_signal == "connectivity"
    assert result.relation_disposition.qualifying_facts == ()
    assert result.should_block is False


def test_body_wikilink_to_a_skill_connects_and_the_skill_owes_no_relation(tmp_path: Path) -> None:
    # Fails if a note that links the method it follows is refused as "links to no other page", or if a skill's own
    # save is refused for a relation that a note would have to justify.
    skill = _state(
        tmp_path,
        "Knowledge Base/Skills/fern-watering/SKILL.md",
        "---\nname: fern-watering\ndescription: Water ferns by touch.\n---\n\n1. Feel the soil.\n\n"
        "## Relations\n\n- links_to [[Knowledge Base/Notes/Patterns/target]]\n",
    )
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + f"Method: [[{skill.path.removesuffix('.md')}]].\n"),
    )

    result = _disposition(tmp_path, page, skill, _target(tmp_path))

    assert result.relation_disposition.kind == "qualifying_relation"
    assert result.should_block is False
    saved = _corpus(tmp_path, skill, _target(tmp_path))
    before = _corpus(tmp_path, _target(tmp_path))
    verdict = relation_barrier.evaluate(skill, saved, prior=None, prior_corpus=before, operation="create")
    assert verdict.refusal is None


@pytest.mark.parametrize(
    ("target_path", "target_source"),
    (
        (
            "Knowledge Base/Notes/Other/plain.md",
            _source(title="Plain", page_type=None, project=None),
        ),
        (
            # A skill needs a name and a description; without them the page is no method to link.
            "Knowledge Base/Skills/no-skill/SKILL.md",
            _source(title="Draft", page_type=None, project=None),
        ),
        (
            "Knowledge Base/Notes/Patterns/inactive.md",
            _source(title="Inactive", page_type="pattern", status="draft"),
        ),
    ),
)
def test_body_wikilink_to_non_connectable_or_inactive_page_does_not_connect(
    tmp_path: Path,
    target_path: str,
    target_source: str,
) -> None:
    target = _state(tmp_path, target_path, target_source)
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + f"Points at [[{target_path.removesuffix('.md')}]].\n"),
    )

    result = _disposition(tmp_path, page, target)

    assert target.path not in _corpus(tmp_path, page, target).connectable_target_paths
    assert result.relation_disposition.satisfied is False


def test_ambiguous_body_wikilink_does_not_connect(tmp_path: Path) -> None:
    first = _target(tmp_path)
    second = _state(
        tmp_path,
        "Knowledge Base/Notes/Research/atlas/target.md",
        _source(title="Other target", page_type="research-note"),
    )
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + "Points at [[target]].\n"),
    )

    result = _disposition(tmp_path, page, first, second)

    assert result.relation_disposition.satisfied is False


def test_self_body_wikilink_does_not_connect(tmp_path: Path) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(
            body=(
                _OBS
                + "Points back to [[Knowledge Base/Notes/Insights/page]].\n"
            )
        ),
    )
    target = _target(tmp_path)

    result = _disposition(tmp_path, page, target)

    assert page.path in _corpus(tmp_path, page, target).connectable_target_paths
    assert result.relation_disposition.satisfied is False


# --------------------------------------------------------------------------
# The three things that must not break.
# --------------------------------------------------------------------------


def test_inbound_links_and_backrefs_never_satisfy_connectivity(
    tmp_path: Path,
) -> None:
    """Outbound-only, or a page's own auto-written back-refs make it vacuous."""
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body="No outbound connection at all.\n"),
    )
    citing = _state(
        tmp_path,
        "Knowledge Base/Notes/Patterns/citing.md",
        _source(
            title="Citing",
            page_type="pattern",
            body="Refers to [[Knowledge Base/Notes/Insights/page]].\n",
        ),
    )

    result = _disposition(tmp_path, page, citing)

    assert result.relation_disposition.satisfied is False
    assert result.relation_disposition.kind == "missing"


def test_empty_corpus_bootstrap_survives_a_captured_source(tmp_path: Path) -> None:
    """The cold-start guard: this fails if anyone merges the two target sets."""
    captured = _captured_source(tmp_path)
    first = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/first.md",
        _source(title="First", body=_OBS + "The very first compiled conclusion.\n"),
    )

    result = semantic_contract.evaluate(
        before=None,
        after=first,
        operation="create",
        mode="precommit",
        before_contracts=_contracts(),
        after_contracts=_contracts(),
        before_corpus=_corpus(tmp_path, captured),
        after_corpus=_corpus(tmp_path, first, captured),
    )

    assert result.relation_disposition.kind == "bootstrap"
    assert result.relation_disposition.satisfied is True
    assert result.should_block is False


def test_unresolved_wikilink_does_not_connect(tmp_path: Path) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body="Points at [[Knowledge Base/Notes/Patterns/does-not-exist]].\n"),
    )

    result = _disposition(tmp_path, page, _target(tmp_path))

    assert result.relation_disposition.satisfied is False


def test_wikilink_facts_are_deduped_and_capped_per_page(tmp_path: Path) -> None:
    repeated = "See [[Knowledge Base/Notes/Patterns/target]] again.\n" * 4
    many = "".join(
        f"Link [[Knowledge Base/Notes/Patterns/p{index}]].\n" for index in range(50)
    )
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body=_OBS + repeated + many),
    )

    targets = [target for target, _ in page.body_wikilinks]
    assert len(targets) == len(set(targets)), "duplicate targets must collapse"
    assert len(targets) <= 32, "per-page fact cap must hold"


def test_typed_row_line_does_not_also_emit_a_wikilink_fact(tmp_path: Path) -> None:
    page = _state(
        tmp_path,
        "Knowledge Base/Notes/Insights/page.md",
        _source(body="## Relations\n- refines [[Knowledge Base/Notes/Patterns/target]]\n"),
    )
    corpus = _corpus(tmp_path, page, _target(tmp_path))

    origins = [fact.origin for fact in corpus.outbound[page.path]]
    assert "wikilink" not in origins
    assert len(origins) == 1
