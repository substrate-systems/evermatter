"""A note's identity may sit under `exomem_id` or `evermatter_id`, and a reference may carry either scheme.

This release only reads both names. The writer still emits `exomem_id` and new references still carry `exomem://`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

import pytest

from exomem import (
    audit,
    compiled_history,
    context_refs,
    memory_refs,
    retained_inputs,
    review_state,
    source_custody,
    vocabulary_notifications,
    vocabulary_workflow,
)
from exomem.episode_recovery import EpisodeInputOwner
from exomem.get_page import GetResult
from exomem.governance import egress, lifecycle, membership, policy
from exomem.governance.principal import owner_principal, request_scope
from exomem.vault import content_hash
from exomem.vocabulary_state import VocabularyState

NOTES = "Knowledge Base/Notes"


def _note(*lines: str) -> str:
    fields = "".join(f"{line}\n" for line in lines)
    return f"---\ntype: insight\ncreated: 2026-07-09\n{fields}---\n\n# Page\n"


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_notes_with_either_identity_key_resolve_in_either_scheme_and_a_conflict_resolves_nowhere(
    tmp_path: Path, scheme: str
) -> None:
    vault = tmp_path / "vault"
    (vault / NOTES).mkdir(parents=True)
    ids = {name: memory_refs.new_id() for name in ("old", "new", "both", "left", "right")}
    pages = {
        "old": _note(f"exomem_id: {ids['old']}"),
        "new": _note(f"evermatter_id: {ids['new']}"),
        "both": _note(f"exomem_id: {ids['both']}", f"evermatter_id: {ids['both'].upper()}"),
        "conflict": _note(f"exomem_id: {ids['left']}", f"evermatter_id: {ids['right']}"),
    }
    for name, text in pages.items():
        (vault / NOTES / f"{name}.md").write_text(text, encoding="utf-8")
    index = memory_refs.ReferenceIndex(vault)
    index.rebuild_all()

    for name in ("old", "new", "both"):
        reference = f"{scheme}://memory/{ids[name]}"
        assert memory_refs.resolve_identifier(vault, reference) == f"{NOTES}/{name}.md"
        assert memory_refs.resolve_identifier_read_only(vault, reference) == f"{NOTES}/{name}.md"

    # The conflicting note stays in the index under its path with no identity, so neither value names it.
    with sqlite3.connect(index.path) as connection:
        row = connection.execute(
            "SELECT exomem_id, status FROM identities WHERE path=?", (f"{NOTES}/conflict.md",)
        ).fetchone()
    assert row == (None, "conflict")
    for value in (ids["left"], ids["right"]):
        for resolve in (memory_refs.resolve_identifier, memory_refs.resolve_identifier_read_only):
            with pytest.raises(memory_refs.ReferenceError):
                resolve(vault, f"{scheme}://memory/{value}")

    findings = [
        finding
        for finding in audit._check_reference_identity(vault)
        if finding.path == f"{NOTES}/conflict.md"
    ]
    assert [finding.meta["kind"] for finding in findings] == ["conflict"]
    assert "Keep one value" in findings[0].proposed_fix


def test_the_writer_emits_the_old_key_and_leaves_a_note_that_already_has_an_identity_alone() -> (
    None
):
    identity = memory_refs.new_id()

    written, written_id = memory_refs.add_id_to_markdown(
        "---\ntype: insight\n---\n\n# Page\n", identity
    )
    assert f"exomem_id: {identity}" in written and written_id == identity

    already_new = f"---\nevermatter_id: {identity}\n---\n\n# Page\n"
    assert memory_refs.add_id_to_markdown(already_new) == (already_new, identity)

    conflicting = (
        f"---\nexomem_id: {identity}\nevermatter_id: {memory_refs.new_id()}\n---\n\n# Page\n"
    )
    with pytest.raises(memory_refs.ReferenceError) as caught:
        memory_refs.add_id_to_markdown(conflicting)
    assert caught.value.code == "IDENTITY_CONFLICT"


@pytest.mark.parametrize(
    ("frontmatter", "status"),
    [
        ({}, "missing"),
        ({"exomem_id": None}, "missing"),
        ({"evermatter_id": "not-a-uuid"}, "malformed"),
        ({"exomem_id": "not-a-uuid", "evermatter_id": "not-a-uuid"}, "malformed"),
        ({"exomem_id": "not-a-uuid", "evermatter_id": memory_refs.new_id()}, "conflict"),
    ],
)
def test_a_note_without_a_usable_identity_has_no_id(frontmatter: dict, status: str) -> None:
    identity = memory_refs.read_identity(frontmatter)
    assert (identity.status, identity.id) == (status, None)


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_memory_reference_in_either_scheme_is_found_in_text_that_leaves_the_vault(
    scheme: str,
) -> None:
    # Output gating finds references by this pattern, so a scheme it missed would pass a withheld page's ref.
    identity = memory_refs.new_id()
    matches = context_refs.ARTIFACT_REFERENCE_TOKEN.findall(
        f"See {scheme}://memory/{identity} for more."
    )
    assert matches == [f"{scheme}://memory/{identity}"]
    assert memory_refs.parse_memory_ref(matches[0]) == identity


def test_new_references_still_carry_the_old_scheme() -> None:
    assert memory_refs.memory_ref(memory_refs.new_id()).startswith("exomem://memory/")


def _vault_with_page(tmp_path: Path, identity: str) -> tuple[Path, str]:
    vault = tmp_path / "vault"
    (vault / NOTES).mkdir(parents=True)
    path = f"{NOTES}/Withheld page.md"
    (vault / path).write_text(_note(f"exomem_id: {identity}"), encoding="utf-8")
    memory_refs.ReferenceIndex(vault).rebuild_all()
    return vault, path


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_reference_in_either_scheme_reaches_its_page_through_each_reader_family(
    tmp_path: Path, scheme: str
) -> None:
    identity = memory_refs.new_id()
    vault, path = _vault_with_page(tmp_path, identity)
    path_ref = f"{scheme}://vault/{quote(path)}"

    # A memory reference names the page by id, so either scheme reaches one custody manifest.
    manifest = source_custody.manifest_path(vault, f"{scheme}://memory/{identity}")
    assert manifest.name == f"{identity}.json"
    assert memory_refs.resolve_identifier_read_only(vault, path_ref) == path
    # The guard must recognise every reference the resolver follows, or a withheld page leaks by it.
    assert egress._names_withheld(path_ref, frozenset({path}))


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_policy_scope_selects_a_page_that_it_names_in_either_scheme(scheme: str) -> None:
    identity = memory_refs.new_id()
    scope = policy.Scope(id="private", source="test", refs=(f"{scheme}://memory/{identity}",))
    page = membership.MetadataSubject(
        path=f"{NOTES}/page.md", refs=(memory_refs.memory_ref(identity),)
    )

    assert membership._scope_matches(scope, page)


def flip_the_emitted_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    """Emit references in the new scheme, as the release that flips the writer will."""
    new_scheme = context_refs.SCHEMES[1]
    monkeypatch.setattr(context_refs, "SCHEME", new_scheme)
    monkeypatch.setattr(memory_refs, "REF_PREFIX", f"{new_scheme}://{memory_refs.NAMESPACE}")
    # Set at import from `SCHEME`, so the flip of `SCHEME` above does not reach it.
    monkeypatch.setattr(
        vocabulary_workflow,
        "REVIEW_PREFIX",
        f"{new_scheme}://{vocabulary_workflow.REVIEW_NAMESPACE}",
    )


def test_after_the_scheme_flips_readers_still_read_stored_old_scheme_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = memory_refs.new_id()
    vault, path = _vault_with_page(tmp_path, identity)
    flip_the_emitted_scheme(monkeypatch)
    assert memory_refs.memory_ref(identity).startswith(f"{context_refs.SCHEMES[1]}://")
    assert context_refs.vault_ref(path).startswith(f"{context_refs.SCHEMES[1]}://")

    stored_page = f"exomem://memory/{identity}"
    stored_path = f"exomem://vault/{quote(path)}"
    assert memory_refs.is_canonical_ref(stored_page)
    assert memory_refs.resolve_identifier_read_only(vault, stored_page) == path
    assert memory_refs.resolve_identifier_read_only(vault, stored_path) == path
    assert egress._names_withheld(stored_path, frozenset({path}))


def test_a_page_deleted_before_the_scheme_flips_stays_forgotten_in_either_scheme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = memory_refs.new_id()
    vault, path = _vault_with_page(tmp_path, identity)
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True)
    (governance / "rules").mkdir()
    # A restricting rule governs the deletion, so it leaves the tombstone that readers check.
    (governance / "scopes/notes.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Notes\npaths: ["Notes/**"]\n'
    )
    (governance / "rules/notes-external.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 0\n'
    )
    lifecycle.begin_deletion(vault, source_rel=path, trash_rel="Knowledge Base/_trash/page.md")

    flip_the_emitted_scheme(monkeypatch)
    tombstones = lifecycle.tombstoned_paths(vault)

    for scheme in context_refs.SCHEMES:
        assert lifecycle.is_tombstoned_in(tombstones, f"{scheme}://memory/{identity}")


def test_after_the_scheme_flips_a_page_keeps_its_history_and_its_review_decisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, related = memory_refs.new_id(), memory_refs.new_id()

    def keys() -> tuple[str, ...]:
        target = memory_refs.memory_ref(page)
        return (
            target,
            compiled_history.history_dir(target),
            review_state.item_id(target),
            review_state.item_id(target, partition="unit"),
            review_state.fingerprint(
                target_ref=target,
                categories=["stale"],
                reasons=[],
                related_refs=[memory_refs.memory_ref(related)],
            ),
        )

    before = keys()
    flip_the_emitted_scheme(monkeypatch)
    after = keys()

    assert after[0] != before[0]
    assert after[1:] == before[1:]


def test_after_the_scheme_flips_a_vocabulary_item_keeps_one_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = memory_refs.new_id()

    def item() -> vocabulary_workflow.WorkItem:
        target = memory_refs.memory_ref(page)
        return vocabulary_workflow.make_item(
            family="relation-type/v1",
            signal="generic-pair",
            targets={target: "a1"},
            evidence=[vocabulary_workflow.Evidence(target, "a1", "origin:1")],
            registry_hashes={"relations": "r1"},
            projection_status="current",
        )

    observed = item()
    VocabularyState(tmp_path).observe(observed)
    flip_the_emitted_scheme(monkeypatch)
    flipped = item()
    session = owner_principal(surface="library").with_authorization_session("conversation")
    with request_scope(session):
        vocabulary_notifications.take_advisory(tmp_path, [flipped])

    assert flipped.ref != observed.ref
    assert flipped.fingerprint == observed.fingerprint
    items = review_state.ReviewStateStore(tmp_path).load()["vocabulary"]["items"]
    assert list(items) == [observed.ref]


def test_after_the_scheme_flips_an_episode_input_recorded_before_it_reads_and_digests_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "---\ntype: source\n---\n\n# Recap\n"
    page = GetResult(
        "Sources/recap.md", {"type": "source"}, "# Recap\n", text, content_hash(text), 0.0
    )
    recorded_page = memory_refs.memory_ref(memory_refs.new_id())
    recorded_unit = f"{recorded_page}#unit-1"

    def digests() -> tuple[str, str]:
        canonical, _ = retained_inputs.parse_reference(recorded_page)
        parent, unit_ref = retained_inputs.parse_reference(recorded_unit)
        whole = EpisodeInputOwner._page_evidence(page, canonical, None)
        unit = EpisodeInputOwner._page_evidence(
            page, parent, None, unit_ref=unit_ref, unit_fingerprint="fingerprint-1"
        )
        return whole["digest"], unit["digest"]

    before = digests()
    flip_the_emitted_scheme(monkeypatch)

    assert digests() == before


def test_the_id_backfill_skips_a_note_whose_identity_key_is_empty(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / NOTES).mkdir(parents=True)
    (vault / NOTES / "empty.md").write_text(_note("exomem_id:"), encoding="utf-8")

    planned = memory_refs.backfill_ids(vault)

    assert planned["would_update"] == []
    assert planned["skipped"] == [{"path": f"{NOTES}/empty.md", "reason": "empty exomem_id"}]


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_the_retrieve_hook_counts_a_page_read_by_a_reference_in_either_scheme(scheme: str) -> None:
    # The hook cannot import the package, so it keeps its own copy of the scheme pair.
    from exomem._hooks import exomem_retrieve_nudge as hook

    reference = f"{scheme}://memory/{memory_refs.new_id()}"

    assert hook._tool_refs("mcp__exomem__read_page", {"page": reference}) == [reference]
