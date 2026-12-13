"""A note's identity may sit under `exomem_id` or `evermatter_id`, and a reference may carry either scheme.

The writer emits `evermatter_id` and `evermatter://`. What an earlier release stored keeps
working, and every key, hash and digest over a reference keeps the bytes it had: these tests spell
that older data out literally.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

import pytest

from evermatter import (
    audit,
    compiled_history,
    context_refs,
    memory_refs,
    page_ids,
    retained_inputs,
    review_state,
    source_custody,
    vocabulary_notifications,
    vocabulary_workflow,
    write_intake_kept,
    write_intake_redeem,
)
from evermatter.episode_recovery import EpisodeInputOwner
from evermatter.get_page import GetResult
from evermatter.governance import egress, lifecycle, membership, policy
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import content_hash
from evermatter.vocabulary_state import VocabularyState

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


def test_the_writer_emits_the_new_key_and_leaves_a_note_that_already_has_an_identity_alone() -> (
    None
):
    identity = memory_refs.new_id()

    written, written_id = memory_refs.add_id_to_markdown(
        "---\ntype: insight\n---\n\n# Page\n", identity
    )
    assert f"evermatter_id: {identity}" in written and written_id == identity
    assert "exomem_id" not in written

    # A note an earlier release wrote keeps its key: the writer adds no second identity beside it.
    already_old = f"---\nexomem_id: {identity}\n---\n\n# Page\n"
    assert memory_refs.add_id_to_markdown(already_old) == (already_old, identity)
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


def test_new_references_carry_the_new_scheme_and_are_stored_in_the_old_one() -> None:
    identity = memory_refs.new_id()

    assert memory_refs.memory_ref(identity) == f"evermatter://memory/{identity}"
    assert context_refs.vault_ref(f"{NOTES}/page.md").startswith("evermatter://vault/")
    # Whatever keys a store by a reference text maps it to this one spelling first.
    assert context_refs.stored(memory_refs.memory_ref(identity)) == f"exomem://memory/{identity}"
    assert context_refs.stored(f"exomem://memory/{identity}") == f"exomem://memory/{identity}"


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


# What the release before this one stored under a page, spelled out. The ids are fixed so that
# each value below is a byte that release wrote; a key that moved would orphan whatever sits
# under it.
PAGE = "5f0c1a2e-7b3d-4c8e-9a14-2d6e8f0b1c3a"
RELATED = "9b2e4d6f-1a3c-4e5b-8c7d-0f1e2d3c4b5a"


def test_a_page_deleted_keeps_its_tombstone_in_the_stored_scheme_and_stays_forgotten_in_either(
    tmp_path: Path,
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

    tombstones = lifecycle.tombstoned_paths(vault)

    assert f"exomem://memory/{identity}" in tombstones
    for scheme in context_refs.SCHEMES:
        assert lifecycle.is_tombstoned_in(tombstones, f"{scheme}://memory/{identity}")


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_page_keeps_the_history_review_decisions_and_short_ids_an_earlier_release_gave_it(
    scheme: str,
) -> None:
    target = f"{scheme}://memory/{PAGE}"
    related = f"{scheme}://memory/{RELATED}"

    assert compiled_history.history_dir(target) == (
        "Knowledge Base/_Compiled/history/"
        "f1b0433ed785859656fb84a9c6149bb2f52530774768a6c49e4a7c8ac0e9840e"
    )
    assert review_state.item_id(target) == "f1b0433ed785859656fb84a9"
    assert review_state.item_id(target, partition="unit") == "3ef906ffa9c0a174da047005"
    assert (
        review_state.fingerprint(
            target_ref=target, categories=["stale"], reasons=[], related_refs=[related]
        )
        == "b1b3895935b6446c0b45b9a7"
    )
    # A short id that a response gave before still names the page and the unit.
    assert page_ids.part_head(target) == "6gyegpw"
    assert page_ids.part_head(f"{target}#unit-1") == "ortfn5i"


def test_a_vocabulary_item_observed_before_keeps_one_key_when_it_is_seen_again(
    tmp_path: Path,
) -> None:
    def item() -> vocabulary_workflow.WorkItem:
        target = memory_refs.memory_ref(PAGE)
        return vocabulary_workflow.make_item(
            family="relation-type/v1",
            signal="generic-pair",
            targets={target: "a1"},
            evidence=[vocabulary_workflow.Evidence(target, "a1", "origin:1")],
            registry_hashes={"relations": "r1"},
            projection_status="current",
        )

    seen_again = item()
    stored_ref = "exomem://review/vocabulary/34dd32be33cddaa0499f3e9c"
    observed = replace(seen_again, ref=stored_ref)
    VocabularyState(tmp_path).observe(observed)
    session = owner_principal(surface="library").with_authorization_session("conversation")
    with request_scope(session):
        vocabulary_notifications.take_advisory(tmp_path, [seen_again])

    assert seen_again.ref == "evermatter://review/vocabulary/34dd32be33cddaa0499f3e9c"
    assert seen_again.fingerprint == observed.fingerprint
    items = review_state.ReviewStateStore(tmp_path).load()["vocabulary"]["items"]
    assert list(items) == [stored_ref]


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_an_episode_input_recorded_before_reads_and_digests_as_it_did(scheme: str) -> None:
    text = "---\ntype: source\n---\n\n# Recap\n"
    page = GetResult(
        "Sources/recap.md", {"type": "source"}, "# Recap\n", text, content_hash(text), 0.0
    )
    recorded_page = f"{scheme}://memory/{PAGE}"
    recorded_unit = f"{recorded_page}#unit-1"

    canonical, _ = retained_inputs.parse_reference(recorded_page)
    parent, unit_ref = retained_inputs.parse_reference(recorded_unit)
    whole = EpisodeInputOwner._page_evidence(page, canonical, None)
    unit = EpisodeInputOwner._page_evidence(
        page, parent, None, unit_ref=unit_ref, unit_fingerprint="fingerprint-1"
    )

    assert whole["digest"] == "aa869c6516ac6e4bfe440d86e7f28a69ad5ff866706df95f9eb80ce3f58e1544"
    assert unit["digest"] == "62041ec27e199887cc7f9f956b8afbc0d4f410a983b4f0bbb981eae7612dfdd6"


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_redeem_sent_again_in_either_scheme_is_the_same_call(scheme: str) -> None:
    key = write_intake_redeem.idempotency_key(f"{scheme}://queued-write/intake-1", {"note_type": None})

    assert key == "redeem:3580791ceb7403e4a5203cc0157885c5a7fba0bf0a4702ed14beb22154cb9bde"


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_save_refused_again_in_either_scheme_finds_the_row_its_first_refusal_kept(scheme: str) -> None:
    arguments = {"title": "Weekly recap", "about": [f"{scheme}://memory/{PAGE}"]}

    # The digest that an earlier release stored for the same arguments in the stored scheme.
    assert write_intake_kept.digest(arguments) == (
        "3d67f8bbdcfe0336f567a0ee87571a6634828abe899c02b9c9c312fc411274b8"
    )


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
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    reference = f"{scheme}://memory/{memory_refs.new_id()}"

    assert hook._tool_refs("mcp__exomem__read_page", {"page": reference}) == [reference]
