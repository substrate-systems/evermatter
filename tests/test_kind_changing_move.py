"""A page changes kind in one `files.move` with `fields`.

OpenSpec keep-links-when-entity-pages-change, tasks 2.1-2.8: one test per scenario of the
semantic-write-contract and command-surface deltas. Each test drives the public tool an agent
calls, over an in-process server, except the store-mode test, which drives the move as the store
thread does.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_relation_endpoints import _entity, _save_extension, _served
from test_vault_store_migration import vault  # noqa: F401  (the store-mode vault)

from evermatter import (
    init,
    kbdir,
    layout,
    memory_refs,
    move_file,
    note_types,
    page_lineage,
    pointer_write,
)
from evermatter import vault as vault_module
from evermatter.init import init_vault
from evermatter.vault_store import read

# The store-mode fixtures, re-exported by assignment as the store suites do.
stored, writer, served = read_write.stored, read_write.writer, write_path.served

PROFILE = "Knowledge Base/Notes/Profiles/Cy Dock.md"
PERSON = "Knowledge Base/Entities/People/Cy Dock.md"
AS_PERSON = {"type": "entity", "entity_type": "person"}
BODY = "# Cy Dock\n\n- [rule] Cy Dock takes tea black.\n"
TEA_HABITS = "Knowledge Base/Notes/Insights/Tea habits.md"
#: A page that links to the profile by its path, so a move rewrites the link.
TEA_HABITS_TEXT = (
    "---\ntype: insight\ntitle: Tea habits\nstatus: active\n---\n\n"
    "# Tea habits\n\nSee [[Knowledge Base/Notes/Profiles/Cy Dock]] for how tea is taken.\n"
)


def _profile_text(identity: str, relations: str = "") -> str:
    """A profile note as an earlier writer left it: an identity, `topics` and a body."""
    return (
        "---\n"
        f"exomem_id: {identity}\n"
        "type: profile\n"
        "title: Cy Dock\n"
        "status: active\n"
        "topics: [tea]\n"
        "created: 2026-12-01\n"
        "updated: 2026-12-01\n"
        "---\n\n" + BODY + relations
    )


def _profile(root: Path, *, relations: str = "") -> str:
    """The profile note written in `root`; its id."""
    identity = memory_refs.new_id()
    _page(root, PROFILE, _profile_text(identity, relations))
    return identity


def _area_path(root: Path, kind: str, name: str) -> str:
    """Where the vault's layout files a page of `kind`: its area below the managed root."""
    lay = layout.of(root)
    area = layout.area_folder(note_types.Basis(root).resolve(kind).require(), lay)
    return kbdir.managed_join(f"{area}/{name}", layout=lay)


def _page(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _front(root: Path, rel: str) -> dict:
    front, _body, _block = vault_module.parse_frontmatter((root / rel).read_text(encoding="utf-8"))
    return front


def _preview(call, new_path: str, **arguments) -> dict:
    return call(
        "manage_memory_file",
        {"operation": "move", "old_path": PROFILE, "new_path": new_path, "validate_only": True, **arguments},
    )


def _move(call, new_path: str, old_path: str = PROFILE, **arguments) -> dict:
    return call(
        "manage_memory",
        {
            "operation": "files.move",
            "arguments": {"old_path": old_path, "new_path": new_path, **arguments},
            "detail": "full",
        },
    )


def _refusal(reply: dict) -> str:
    """The refusal text an agent reads: the error's code and message, or an empty string."""
    error = reply.get("error") or {}
    return f"{error.get('code', '')}: {error.get('message', '')} {error.get('remediation', '')}"


def test_a_profile_note_becomes_a_person_entity_and_a_stored_link_follows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    identity = _profile(root)
    _page(root, TEA_HABITS, TEA_HABITS_TEXT)

    # The caller's spellings of the kind; the page stores the registry's keys, as `create_entity` does.
    reply = _move(call, PERSON, fields={"type": "Entity", "entity_type": "People"})

    assert "error" not in reply, reply
    assert not (root / PROFILE).exists()
    front = _front(root, PERSON)
    assert (front["type"], front["entity_type"], front["exomem_id"]) == ("entity", "person", identity)
    assert (root / PERSON).read_text(encoding="utf-8").endswith(BODY)
    linking = (root / TEA_HABITS).read_text(encoding="utf-8")
    assert "[[Knowledge Base/Entities/People/Cy Dock]]" in linking
    assert "Notes/Profiles/Cy Dock" not in linking


def test_the_kind_picks_the_folder_and_the_preview_refuses_what_the_commit_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()
    organisation = "Knowledge Base/Entities/Organizations/Cy Dock.md"

    preview = _preview(call, organisation, fields=AS_PERSON)
    commit = _move(call, organisation, fields=AS_PERSON)

    assert preview["error"]["code"] == commit["error"]["code"] == "KIND_FOLDER_MISMATCH"
    assert "Entities/People/" in commit["error"]["message"]
    assert (root / PROFILE).read_bytes() == before
    assert not (root / organisation).exists()


def test_a_move_without_the_new_kind_is_refused_and_names_files_move_with_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()

    preview = _preview(call, PERSON)
    commit = _move(call, PERSON)

    assert preview["error"]["code"] == commit["error"]["code"]
    for reply in (preview, commit):
        assert "files.move" in _refusal(reply) and "fields" in _refusal(reply), reply["error"]
    assert (root / PROFILE).read_bytes() == before
    assert not (root / PERSON).exists()


def test_an_unregistered_entity_type_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()
    fields = {"type": "entity", "entity_type": "starship"}

    preview = _preview(call, PERSON, fields=fields)
    commit = _move(call, PERSON, fields=fields)

    assert preview["error"]["code"] == commit["error"]["code"] == "ENTITY_TYPE_UNKNOWN"
    assert (root / PROFILE).read_bytes() == before
    assert not (root / PERSON).exists()


def test_a_duplicate_person_is_refused_by_the_name_check_entity_creation_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _entity(call, "person", "Cy Dock")
    created_again = _entity(call, "person", "Cy Dock")
    before = (root / PROFILE).read_bytes()
    elsewhere = "Knowledge Base/Entities/People/Cy Dock profile.md"

    moved = _move(call, elsewhere, fields=AS_PERSON)

    assert moved["error"]["code"] == created_again["error"]["code"] == "ENTITY_EXISTS"
    assert (root / PROFILE).read_bytes() == before
    assert not (root / elsewhere).exists()


def _edit_note_refusal(call, key: str, value) -> str:
    """The code `edit_note` previews for setting `key` on the profile."""
    reply = call(
        "edit_note",
        {"note": PROFILE, "why": "check", "action": "set_fields", "fields": {key: value}, "preview": True},
    )
    return reply["error"]["code"]


def _refused_alike(call, root: Path, new_path: str, fields: dict, code: str) -> dict:
    """Preview and commit a move; both refuse with `code`, and nothing moves."""
    before = (root / PROFILE).read_bytes()
    preview = _preview(call, new_path, fields=fields)
    commit = _move(call, new_path, fields=fields)
    assert preview["error"]["code"] == commit["error"]["code"] == code, (preview, commit)
    assert (root / PROFILE).read_bytes() == before
    assert not (root / new_path).exists()
    return commit


def test_a_key_the_system_owns_is_refused_with_the_code_edit_note_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    for key, value in (
        ("updated", "2020-01-01"),
        ("exomem_id", "another-page"),
        (page_lineage.LINEAGE_FIELD, []),
    ):
        assert _edit_note_refusal(call, key, value) == "INVALID_SET", key
        _refused_alike(call, root, PERSON, {**AS_PERSON, key: value}, "INVALID_SET")


def test_topics_are_left_to_edit_note_which_registers_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    refusal = _refused_alike(call, root, PERSON, {**AS_PERSON, "topics": ["Health"]}, "FIELD_PROTECTED")
    assert "edit_note" in refusal["error"]["message"]


def test_a_schema_excluded_key_is_refused_with_the_code_edit_note_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    assert _edit_note_refusal(call, "confidence", 3) == "EXCLUDED_FIELD"
    refusal = _refused_alike(call, root, PERSON, {**AS_PERSON, "confidence": 3}, "EXCLUDED_FIELD")

    assert "`confidence`" in refusal["error"]["message"]


def test_a_governed_value_is_validated_as_edit_note_validates_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    experiment = _area_path(root, "experiment", "Cy Dock.md")

    refusal = _refused_alike(
        call, root, experiment, {"type": "experiment", "outcome": "it felt right"}, "INVALID_OUTCOME"
    )

    assert "must be exactly one of" in refusal["error"]["message"]


def test_an_alias_another_page_claims_is_refused_on_both_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    _page(
        root,
        "Knowledge Base/Entities/People/Zed Marsh.md",
        "---\ntype: entity\nentity_type: person\ntitle: Zed Marsh\naliases: [Zeddy]\n---\n\n# Zed Marsh\n",
    )
    insight = "Knowledge Base/Notes/Insights/Cy Dock.md"

    assert _edit_note_refusal(call, "aliases", ["Zeddy"]) == "ENTITY_EXISTS"
    for new_path, fields in (
        (PERSON, {**AS_PERSON, "aliases": ["Zeddy"]}),
        (insight, {"type": "insight", "aliases": ["Zeddy"]}),
    ):
        refusal = _refused_alike(call, root, new_path, fields, "ENTITY_EXISTS")
        assert "Zed Marsh" in refusal["error"]["message"]
        assert "identity_decision" not in refusal["error"]["message"]


def test_a_relation_the_new_kinds_scope_refuses_stops_the_move_and_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    saved = _save_extension(
        call,
        "root.profile_basis",
        {"parent": "supports", "description": "Is the basis of, from a profile.", "attributes": {"scope": {"page_types": ["profile"]}}},
    )
    assert "error" not in saved, saved
    _page(
        root,
        "Knowledge Base/Notes/Insights/Tea rule.md",
        "---\ntype: insight\ntitle: Tea rule\nstatus: active\n---\n\n# Tea rule\n\n- [fact] Tea is taken black.\n",
    )
    _profile(root, relations="\n## Relations\n\n- root.profile_basis [[Knowledge Base/Notes/Insights/Tea rule]]\n")
    before = (root / PROFILE).read_bytes()

    preview = _preview(call, PERSON, fields=AS_PERSON)
    commit = _move(call, PERSON, fields=AS_PERSON)

    for reply in (preview, commit):
        assert "root.profile_basis" in _refusal(reply), reply
    assert (root / PROFILE).read_bytes() == before
    assert not (root / PERSON).exists()


def test_a_field_the_new_kind_does_not_declare_is_kept_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    reply = _move(call, PERSON, fields=AS_PERSON)

    assert _front(root, PERSON)["topics"] == ["tea"]
    assert reply["diagnostics"]["undeclared_fields"] == ["topics"]
    assert "`topics`" in reply["user_summary"]


def test_an_inbound_link_the_new_kind_turns_into_debt_is_named_and_the_move_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    saved = _save_extension(
        call,
        "root.refines_note",
        {
            "parent": "refines",
            "description": "Makes a note more precise.",
            "attributes": {"endpoints": {"subject": ["role:compiled"], "object": ["role:compiled"]}},
        },
    )
    assert "error" not in saved, saved
    _profile(root)
    plain = "Knowledge Base/Entities/People/Ana Reef.md"
    _page(
        root,
        plain,
        "---\ntype: entity\nentity_type: person\ntitle: Ana Reef\n---\n\n# Ana Reef\n\n"
        "## Relations\n\n- links_to [[Knowledge Base/Notes/Profiles/Cy Dock]]\n",
    )
    typed = "Knowledge Base/Notes/Insights/Tea detail.md"
    _page(
        root,
        typed,
        "---\ntype: insight\ntitle: Tea detail\nstatus: active\n---\n\n# Tea detail\n\n"
        "- [fact] Cy Dock warms the cup first.\n\n"
        "## Relations\n\n- root.refines_note [[Knowledge Base/Notes/Profiles/Cy Dock]]\n",
    )

    reply = _move(call, PERSON, fields=AS_PERSON)

    assert "error" not in reply, reply
    assert (root / PERSON).exists()
    debt = {(row["path"], row["relation"]) for row in reply["diagnostics"]["inbound_debt"]}
    assert (typed, "root.refines_note") in debt
    assert (plain, "links_to") in debt
    assert "Ana Reef" in reply["user_summary"] and "Tea detail" in reply["user_summary"]
    assert "edit_note" in reply["next_action"] and "`owner_page`" in reply["next_action"]


def test_a_commit_with_the_digest_of_a_preview_with_other_fields_is_unpreviewed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()
    digest = _preview(call, PERSON, fields=AS_PERSON)["preview_digest"]

    other = _move(call, PERSON, fields={**AS_PERSON, "status": "archived"}, preview_digest=digest)
    previewed = _move(call, PERSON, fields=AS_PERSON, preview_digest=digest)

    assert other["error"]["code"] == pointer_write.PREVIEW_REQUIRED
    assert "error" not in previewed, previewed
    assert _front(root, PERSON)["status"] == "active"
    assert before != (root / PERSON).read_bytes()


def test_a_move_back_with_the_recorded_prior_values_restores_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _page(
        root,
        "Knowledge Base/Notes/Insights/Tea rule.md",
        "---\ntype: insight\ntitle: Tea rule\nstatus: active\n---\n\n# Tea rule\n\n- [fact] Tea is taken black.\n",
    )
    identity = _profile(root, relations="\n## Relations\n\n- supports [[Knowledge Base/Notes/Insights/Tea rule]]\n")
    original = _front(root, PROFILE)
    _page(root, TEA_HABITS, TEA_HABITS_TEXT)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    entry = _front(root, PERSON)[page_lineage.LINEAGE_FIELD][-1]

    back = _move(
        call,
        PROFILE,
        old_path=PERSON,
        fields={**entry[page_lineage.PRIOR_FIELDS_KEY], **dict.fromkeys(entry[page_lineage.ABSENT_FIELDS_KEY])},
    )

    assert "error" not in back, back
    assert not (root / PERSON).exists()
    restored = _front(root, PROFILE)
    assert {key: value for key, value in restored.items() if key != page_lineage.LINEAGE_FIELD} == original
    assert restored["exomem_id"] == identity
    assert "[[Knowledge Base/Notes/Profiles/Cy Dock]]" in (root / TEA_HABITS).read_text(encoding="utf-8")


def test_store_mode_moves_the_page_as_file_mode_does(served, tmp_path: Path) -> None:  # noqa: F811
    identity = memory_refs.new_id()
    vault_module.batch_atomic_write(
        [
            vault_module.PlannedWrite(served / PROFILE, _profile_text(identity), create_only=True),
            vault_module.PlannedWrite(served / TEA_HABITS, TEA_HABITS_TEXT, create_only=True),
        ],
        vault_root=served,
        post_commit_fanout=False,
    )
    files = tmp_path / "file-mode"
    init_vault(files)
    _page(files, PROFILE, _profile_text(identity))
    _page(files, TEA_HABITS, TEA_HABITS_TEXT)

    in_store = move_file.move_file(served, old_path=PROFILE, new_path=PERSON, fields=AS_PERSON)
    in_files = move_file.move_file(files, old_path=PROFILE, new_path=PERSON, fields=AS_PERSON)

    assert not read.page_exists(served, PROFILE)
    assert read.owned_bytes(served, PERSON) == (files / PERSON).read_bytes()
    assert read.owned_bytes(served, TEA_HABITS) == (files / TEA_HABITS).read_bytes()
    assert b"[[Knowledge Base/Entities/People/Cy Dock]]" in read.owned_bytes(served, TEA_HABITS)
    assert (in_store.undeclared_fields, in_store.inbound_debt) == (in_files.undeclared_fields, in_files.inbound_debt)


def _set_field(call, fields: dict, **arguments) -> dict:
    return call(
        "edit_note",
        {"note": PROFILE, "why": "change the kind", "action": "set_fields", "fields": fields, **arguments},
    )


def test_set_fields_naming_the_kind_alone_and_the_folder_fields_together_name_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()

    refusal = _set_field(call, AS_PERSON)["error"]

    assert refusal["code"] == "INVALID_ARGUMENT"
    assert "files.move" in refusal["message"]
    assert "'old_path': '<path of the page>'" in refusal["message"]
    assert "'fields': {'type': 'entity', 'entity_type': 'person'}" in refusal["message"]
    assert (root / PROFILE).read_bytes() == before


def test_one_kind_field_that_leaves_the_pages_folder_is_refused_with_the_move_in_preview_and_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()

    for refusal in (
        _set_field(call, {"type": "entity"}, preview=True),
        _set_field(call, {"type": "entity"}),
    ):
        assert "review_token" not in refusal
        error = refusal["error"]
        assert error["code"] == "KIND_CHANGE_NEEDS_MOVE"
        assert "files.move" in error["message"]
        assert f"'old_path': '{PROFILE}'" in error["message"]
        assert "'new_path': 'Knowledge Base/Entities/<folder of the entity type>/Cy Dock.md'" in error["message"]
        assert "'fields': {'type': 'entity', 'entity_type': '<entity type>'}" in error["message"]
        assert "`person` under `Knowledge Base/Entities/People/`" in error["message"]
    assert (root / PROFILE).read_bytes() == before


def test_an_entity_type_on_a_page_that_is_no_entity_is_refused_with_the_move_for_that_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()

    for refusal in (
        _set_field(call, {"entity_type": "person"}, preview=True),
        _set_field(call, {"entity_type": "person"}),
    ):
        error = refusal["error"]
        assert error["code"] == "KIND_CHANGE_NEEDS_MOVE"
        assert f"'new_path': '{PERSON}'" in error["message"]
        assert "'fields': {'type': 'entity', 'entity_type': 'person'}" in error["message"]
    assert (root / PROFILE).read_bytes() == before


def test_an_entity_page_set_to_a_compiled_type_is_told_to_move_to_the_compiled_folder_and_drop_its_entity_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)

    error = call(
        "edit_note",
        {"note": PERSON, "why": "back", "action": "set_fields", "fields": {"type": "profile"}, "preview": True},
    )["error"]

    assert error["code"] == "KIND_CHANGE_NEEDS_MOVE"
    assert f"'old_path': '{PERSON}'" in error["message"]
    assert "'new_path': 'Knowledge Base/Notes/Profiles/Cy Dock.md'" in error["message"]
    assert "'fields': {'type': 'profile', 'entity_type': None}" in error["message"]


def test_one_compiled_type_for_another_inside_its_folder_stays_an_ordinary_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    # The page has no relation; the reason settles that review, so the preview judges only the retype.
    preview = _set_field(call, {"type": "insight"}, preview=True, unlinked_reason="A profile kept on its own.")

    assert "error" not in preview, preview
    assert (preview["old_value"], preview["new_value"]) == ("profile", "insight")
    assert preview["semantic"]["transition_token"]


def test_a_move_whose_type_names_an_entity_type_is_given_the_move_that_files_it_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    # `people` is an alias of the `person` entity type, which is no note type of its own.
    refusal = _move(call, "Knowledge Base/Notes/People/Cy Dock.md", fields={"type": "people"})["error"]

    assert refusal["code"] == "KIND_UNKNOWN"
    assert f"'old_path': '{PROFILE}'" in refusal["message"]
    assert f"'new_path': '{PERSON}'" in refusal["message"]
    assert "'fields': {'type': 'entity', 'entity_type': 'person'}" in refusal["message"]
    assert (root / PROFILE).is_file()
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    assert _front(root, PERSON)["entity_type"] == "person"


def test_set_fields_with_a_type_that_names_an_entity_type_is_given_the_same_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    before = (root / PROFILE).read_bytes()

    for refusal in (_set_field(call, {"type": "people"}, preview=True), _set_field(call, {"type": "people"})):
        assert "review_token" not in refusal
        error = refusal["error"]
        assert error["code"] == "KIND_CHANGE_NEEDS_MOVE"
        assert f"'new_path': '{PERSON}'" in error["message"]
        assert "'fields': {'type': 'entity', 'entity_type': 'person'}" in error["message"]
    assert (root / PROFILE).read_bytes() == before


def test_a_type_that_is_neither_a_note_type_nor_an_entity_type_keeps_its_plain_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    refusal = _move(call, "Knowledge Base/Notes/Gadgets/Cy Dock.md", fields={"type": "gadget"})["error"]

    assert refusal["code"] == "KIND_UNKNOWN"
    assert "files.move" not in refusal["message"]


def test_the_move_call_a_compiled_type_mismatch_names_reaches_the_agent_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    # The preview refuses what its commit refuses, leading with the mismatch and its move.
    error = _set_field(call, {"type": "gadget"}, preview=True)["error"]

    assert error["code"] == "COMPILED_TYPE_MISMATCH"
    assert "\u2026" not in error["message"]
    assert "'fields': {'type': 'entity', 'entity_type': '<type>'}})." in error["message"]


ORGANIZATION = "Knowledge Base/Entities/Organizations/Cy Dock.md"


def test_an_entity_type_that_belongs_in_another_entity_folder_is_refused_with_the_move_to_that_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    before = (root / PERSON).read_bytes()

    def retype(**arguments) -> dict:
        return call(
            "edit_note",
            {
                "note": PERSON,
                "why": "it is an organization",
                "action": "set_fields",
                "fields": {"entity_type": "organization"},
                **arguments,
            },
        )

    for refusal in (retype(preview=True), retype()):
        assert "review_token" not in refusal
        error = refusal["error"]
        assert error["code"] == "KIND_CHANGE_NEEDS_MOVE"
        assert f"'old_path': '{PERSON}'" in error["message"]
        assert f"'new_path': '{ORGANIZATION}'" in error["message"]
        assert "'fields': {'entity_type': 'organization'}" in error["message"]
    assert (root / PERSON).read_bytes() == before
    assert "error" not in _move(call, ORGANIZATION, old_path=PERSON, fields={"entity_type": "organization"})
    assert _front(root, ORGANIZATION)["entity_type"] == "organization"
    assert not (root / PERSON).exists()


def test_an_entity_type_that_stays_in_the_pages_entity_folder_is_not_refused_as_a_kind_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)

    for fields in ({"entity_type": "person"}, {"entity_type": "people"}, {"type": "entity"}):
        reply = call(
            "edit_note",
            {"note": PERSON, "why": "no change of kind", "action": "set_fields", "fields": fields, "preview": True},
        )
        assert reply.get("error", {}).get("code") != "KIND_CHANGE_NEEDS_MOVE", (fields, reply)


def test_an_entity_type_that_no_entity_type_owns_is_refused_on_an_entity_page_with_the_active_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches `edit_note` writing `entity_type: gadget` on a person page: the page then names a
    type the registry does not hold, which `create_entity` and a move both refuse."""
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    before = (root / PERSON).read_bytes()

    for refusal in (
        _set_field(call, {"entity_type": "gadget"}, note=PERSON, preview=True),
        _set_field(call, {"entity_type": "gadget"}, note=PERSON),
    ):
        error = refusal["error"]
        assert error["code"] == "ENTITY_TYPE_UNKNOWN"
        assert "'gadget' is not active" in error["message"]
        assert "'person'" in error["message"] and "'organization'" in error["message"]
    assert (root / PERSON).read_bytes() == before


def test_a_type_that_names_an_entity_type_is_refused_on_an_entity_page_with_the_edit_for_its_entity_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches `edit_note` writing `type: person` on an entity page: the page then has no note type
    the vault knows, though the agent meant its entity type."""
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    untyped = "Knowledge Base/Entities/People/Ben Quay.md"
    _page(
        root,
        untyped,
        f"---\nexomem_id: {memory_refs.new_id()}\ntype: entity\ntitle: Ben Quay\nstatus: active\n"
        "created: 2026-12-01\nupdated: 2026-12-01\n---\n\n# Ben Quay\n",
    )
    held, lacking = (root / PERSON).read_bytes(), (root / untyped).read_bytes()

    for refusal in (
        _set_field(call, {"type": "person"}, note=PERSON, preview=True),
        _set_field(call, {"type": "person"}, note=PERSON),
    ):
        error = refusal["error"]
        assert error["code"] == "KIND_UNKNOWN"
        assert "`type: person` is not a registered note type" in error["message"]
        assert "already holds `entity_type: person`" in error["message"]
    for refusal in (
        _set_field(call, {"type": "person"}, note=untyped, preview=True),
        _set_field(call, {"type": "person"}, note=untyped),
    ):
        error = refusal["error"]
        assert error["code"] == "KIND_UNKNOWN"
        assert "'entity_type': 'person'" in error["message"] and f"{untyped}" in error["message"]
    assert (root / PERSON).read_bytes() == held
    assert (root / untyped).read_bytes() == lacking


def test_a_type_that_is_neither_a_note_type_nor_an_entity_type_is_refused_on_an_entity_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches `edit_note` writing `type: gizmo` on a person page: the page then has no note type the
    vault knows and no kind its entity type could restore."""
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)
    assert "error" not in _move(call, PERSON, fields=AS_PERSON)
    before = (root / PERSON).read_bytes()

    for refusal in (
        _set_field(call, {"type": "gizmo"}, note=PERSON, preview=True),
        _set_field(call, {"type": "gizmo"}, note=PERSON),
    ):
        error = refusal["error"]
        assert error["code"] == "KIND_UNKNOWN"
        assert "`type: gizmo` is not a registered note type, and 'gizmo' names no entity type" in error["message"]
        assert "keeps `type: entity` and its kind in `entity_type`" in error["message"]
        assert "This page's entity type is `person`; leave `type` as it is." in error["message"]
    assert (root / PERSON).read_bytes() == before

    untyped = "Knowledge Base/Entities/People/Ben Quay.md"
    _page(
        root,
        untyped,
        f"---\nexomem_id: {memory_refs.new_id()}\ntype: entity\ntitle: Ben Quay\nstatus: active\n"
        "created: 2026-12-01\nupdated: 2026-12-01\n---\n\n# Ben Quay\n",
    )
    error = _set_field(call, {"type": "gizmo"}, note=untyped)["error"]
    assert error["code"] == "KIND_UNKNOWN"
    assert "`person`" in error["message"] and "`organization`" in error["message"]
    assert "'entity_type': '<entity type>'" in error["message"]


def test_a_move_to_the_folder_the_vaults_layout_gives_the_kind_is_not_refused_for_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served(tmp_path, monkeypatch)
    _profile(root)

    right = _preview(call, _area_path(root, "insight", "Cy Dock.md"), fields={"type": "insight"})
    wrong = _preview(call, _area_path(root, "experiment", "Cy Dock.md"), fields={"type": "insight"})

    assert right.get("error", {}).get("code") != "KIND_FOLDER_MISMATCH", right
    assert wrong["error"]["code"] == "KIND_FOLDER_MISMATCH"
    assert "Notes/Insights/" in wrong["error"]["message"]


def _served_in_root_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A served vault in the `root` layout, where each compiled area is a top-level folder."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    root, call = _served(tmp_path, monkeypatch)
    assert layout.of(root) is kbdir.Layout.ROOT
    return root, call


def test_a_root_vault_moves_a_page_to_the_top_level_folder_of_its_new_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served_in_root_layout(tmp_path, monkeypatch)
    insight = _profile_text(memory_refs.new_id()).replace("type: profile", "type: insight")
    _page(root, "Insights/Cy Dock.md", insight)

    def preview(new_path: str) -> dict:
        return call(
            "manage_memory_file",
            {
                "operation": "move",
                "old_path": "Insights/Cy Dock.md",
                "new_path": new_path,
                "fields": {"type": "profile"},
                "validate_only": True,
            },
        )

    # A profile's declared folder keeps the `Notes/` parent that a root vault has no folder for.
    assert preview("Profiles/Cy Dock.md").get("error", {}).get("code") != "KIND_FOLDER_MISMATCH"
    refusal = preview("Experiments/Cy Dock.md")["error"]
    assert refusal["code"] == "KIND_FOLDER_MISMATCH"
    assert "`Profiles/`" in refusal["message"]


def test_a_root_vault_refuses_a_kind_change_across_folders_and_edits_one_inside_the_areas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = _served_in_root_layout(tmp_path, monkeypatch)
    _page(root, "Profiles/Cy Dock.md", _profile_text(memory_refs.new_id()))

    def retype(note: str, fields: dict, **arguments) -> dict:
        return call(
            "edit_note",
            {"note": note, "why": "change the kind", "action": "set_fields", "fields": fields, "preview": True,
             **arguments},
        )

    entity = retype("Profiles/Cy Dock.md", {"entity_type": "person"})["error"]
    assert entity["code"] == "KIND_CHANGE_NEEDS_MOVE"
    assert "'old_path': 'Profiles/Cy Dock.md'" in entity["message"]
    assert "'new_path': 'Entities/People/Cy Dock.md'" in entity["message"]

    # One compiled type for another stays an edit: both sit in the compiled areas of this vault.
    # The page has no relation; the reason settles that review, so the preview judges only the retype.
    compiled = retype("Profiles/Cy Dock.md", {"type": "insight"}, unlinked_reason="A profile kept on its own.")
    assert "error" not in compiled, compiled
    assert (compiled["old_value"], compiled["new_value"]) == ("profile", "insight")

    assert "error" not in call(
        "manage_memory",
        {
            "operation": "files.move",
            "arguments": {
                "old_path": "Profiles/Cy Dock.md",
                "new_path": "Entities/People/Cy Dock.md",
                "fields": AS_PERSON,
            },
            "detail": "full",
        },
    )
    back = retype("Entities/People/Cy Dock.md", {"type": "profile"})["error"]
    assert back["code"] == "KIND_CHANGE_NEEDS_MOVE"
    assert "'new_path': 'Profiles/Cy Dock.md'" in back["message"]
    assert "'fields': {'type': 'profile', 'entity_type': None}" in back["message"]
