"""A page names the collection that holds its entries (`type-links-to-collections`).

`recorded_in` is the one relation whose object endpoints name collections, so it is the one
relation that may target a collection's manifest page. The qualification and visibility cases
build page states in process; the commit and refusal cases go through the public tools over an
initialized vault.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, LEDGER_MANIFEST_TEXT
from test_generic_relation_barrier import _anchored, _create
from test_generic_relation_barrier import _source as _captured_source
from test_relation_endpoints import _entity, _page_path
from test_semantic_connectivity_lane import _OBS, _contracts, _source

from exomem import (
    relation_barrier,
    relation_registry,
    semantic_contract,
    semantic_language_registry,
)

MANIFEST_LINK = "Records/Publications/_collection"
NOTE_PATH = "Knowledge Base/Notes/Insights/page.md"


def _extended() -> relation_registry.RelationRegistry:
    return relation_registry.load_registry(
        proposal={
            "schema_version": 1,
            "extensions": {
                "vault.logged_in": {
                    "parent": "recorded_in",
                    "description": "Is logged in a collection",
                }
            },
        }
    )


def _state(tmp_path: Path, path: str, text: str, registry: relation_registry.RelationRegistry):
    return semantic_contract.build_page_state(
        tmp_path,
        path,
        text,
        relation_registry=registry,
        language_registry=semantic_language_registry.core_registry(),
        review_fingerprint="review-v1",
    )


def _corpus(tmp_path: Path, registry: relation_registry.RelationRegistry, *states):
    return semantic_contract.SemanticCorpusContext.from_states(
        tmp_path,
        states,
        registry=registry,
        identity_census=semantic_contract.StableIdentityCensus(
            tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in states)
        ),
    )


def _note(tmp_path: Path, body: str, registry=None):
    registry = registry or relation_registry.core_registry()
    return _state(tmp_path, NOTE_PATH, _source(body=_OBS + body), registry)


def _manifest(tmp_path: Path, registry=None):
    registry = registry or relation_registry.core_registry()
    return _state(tmp_path, LEDGER_COLLECTION_PATH, LEDGER_MANIFEST_TEXT, registry)


def _qualification(tmp_path: Path, relation: str, registry=None):
    registry = registry or relation_registry.core_registry()
    note = _note(tmp_path, f"## Relations\n- {relation} [[{MANIFEST_LINK}]]\n", registry)
    corpus = _corpus(tmp_path, registry, note, _manifest(tmp_path, registry))
    [fact] = corpus.outbound[note.path]
    assert fact.target_status == "resolved"
    return semantic_contract.qualify_relation(fact, registry=registry, corpus=corpus)


def test_a_recorded_in_edge_to_a_manifest_qualifies(tmp_path: Path) -> None:
    assert _qualification(tmp_path, "recorded_in").qualifies


def test_a_vault_extension_of_recorded_in_qualifies_through_the_inherited_endpoints(
    tmp_path: Path,
) -> None:
    assert _qualification(tmp_path, "vault.logged_in", _extended()).qualifies


def test_another_relation_to_a_manifest_stays_ineligible(tmp_path: Path) -> None:
    result = _qualification(tmp_path, "supports")

    assert not result.qualifies
    assert result.reasons == ("ineligible_target",)


def _disposition(tmp_path: Path, note):
    registry = relation_registry.core_registry()
    # Another governed page keeps the first-page carve-out from connecting the note.
    elsewhere = _state(
        tmp_path,
        "Knowledge Base/Notes/Patterns/elsewhere.md",
        _source(title="Elsewhere", page_type="pattern"),
        registry,
    )
    others = (elsewhere, _manifest(tmp_path))
    return semantic_contract.evaluate(
        before=None,
        after=note,
        operation="create",
        mode="precommit",
        before_contracts=_contracts(),
        after_contracts=_contracts(),
        before_corpus=_corpus(tmp_path, registry, *others),
        after_corpus=_corpus(tmp_path, registry, note, *others),
    ).relation_disposition


def test_only_a_typed_edge_to_a_manifest_connects_a_page(tmp_path: Path) -> None:
    prose = _disposition(tmp_path, _note(tmp_path, f"See [[{MANIFEST_LINK}]] for the entries.\n"))
    typed = _disposition(
        tmp_path, _note(tmp_path, f"## Relations\n- recorded_in [[{MANIFEST_LINK}]]\n")
    )

    assert not prose.satisfied
    assert typed.satisfied
    assert typed.qualifying_signal == "typed"


def test_a_withheld_manifest_reads_like_an_absent_one(tmp_path: Path) -> None:
    registry = relation_registry.core_registry()
    manifest = _manifest(tmp_path)
    outcomes = []
    for relation in ("recorded_in", "relates_to"):
        note = _note(tmp_path, f"## Relations\n- {relation} [[{MANIFEST_LINK}]]\n")
        per_corpus = []
        for states in ((note, manifest), (note,)):
            corpus = replace(
                _corpus(tmp_path, registry, *states),
                writer_visibility=lambda path: path != manifest.path,
            )
            [fact] = semantic_contract.writer_authored_facts(note, corpus)
            refusal = relation_barrier.evaluate(
                note,
                corpus,
                prior=None,
                prior_corpus=_corpus(tmp_path, registry, *states[1:]),
                operation="create",
            ).refusal
            qualification = semantic_contract.qualify_relation(
                fact, registry=registry, corpus=corpus
            )
            per_corpus.append(
                (
                    fact.target_status,
                    qualification.reasons,
                    None if refusal is None else [option["key"] for option in refusal.options],
                )
            )
        withheld, absent = per_corpus
        assert withheld == absent
        outcomes.append(withheld)
    assert outcomes[0][0] == "unresolved"
    assert "recorded_in" not in outcomes[1][2]


def _served_with_collection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault, call, _anchor = _anchored(tmp_path, monkeypatch)
    manifest = vault / LEDGER_COLLECTION_PATH
    (manifest.parent / "Entries").mkdir(parents=True)
    manifest.write_text(LEDGER_MANIFEST_TEXT, encoding="utf-8")
    return vault, call


def _advisory_codes(reply: dict) -> set[str]:
    return {item["code"] for item in (reply.get("semantic_advisory") or {}).get("findings", [])}


def test_a_note_that_names_its_collection_commits_with_no_endpoint_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served_with_collection(tmp_path, monkeypatch)
    source = _captured_source(call, "Collection")

    written = _create(call, "Publishing log", source, f"recorded_in [[{MANIFEST_LINK}]]")

    assert written["diagnostics"]["operational"]["state"] == "committed", written
    # The writer spells a link with the page's full path.
    assert f"- recorded_in [[Knowledge Base/{MANIFEST_LINK}]]" in (
        vault / _page_path(written)
    ).read_text(encoding="utf-8")
    assert "endpoint_mismatch" not in _advisory_codes(written)


def test_a_generic_edge_from_a_note_to_a_collection_is_refused_with_recorded_in_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call = _served_with_collection(tmp_path, monkeypatch)

    refused = _create(
        call,
        "Publishing log",
        _captured_source(call, "Collection"),
        f"relates_to [[{MANIFEST_LINK}]]",
    )

    assert refused["error"]["code"] == "GENERIC_RELATION_REFUSED"
    assert refused["diagnostics"]["error"]["options"][0]["key"] == "recorded_in"


def test_a_generic_edge_from_an_entity_to_a_collection_is_refused_with_recorded_in_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call = _served_with_collection(tmp_path, monkeypatch)

    refused = _entity(
        call,
        "concept",
        "Ledger",
        relations=[{"kind": "relates_to", "target": LEDGER_COLLECTION_PATH.removesuffix(".md")}],
    )

    assert refused["error"]["code"] == "GENERIC_RELATION_REFUSED"
    assert refused["diagnostics"]["error"]["options"][0]["key"] == "recorded_in"


def test_recorded_in_stays_off_the_menu_for_two_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call, anchor = _anchored(tmp_path, monkeypatch)

    refused = _create(
        call, "Crane", _captured_source(call, "Collection"), f"relates_to [[{anchor}]]"
    )

    options = [option["key"] for option in refused["diagnostics"]["error"]["options"]]
    assert options
    assert "recorded_in" not in options


def test_recorded_in_to_a_person_commits_with_an_endpoint_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call = _served_with_collection(tmp_path, monkeypatch)
    person = _page_path(_entity(call, "person", "Ben Quay")).removesuffix(".md")

    written = _create(
        call, "Publishing log", _captured_source(call, "Collection"), f"recorded_in [[{person}]]"
    )

    assert written["diagnostics"]["operational"]["state"] == "committed", written
    assert "endpoint_mismatch" in _advisory_codes(written)
