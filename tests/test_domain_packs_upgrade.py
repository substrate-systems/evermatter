"""Pack upgrade: what a new version does to each part, and what it never does to the user's own."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from domain_pack_support import edited, files_of, in_store, settled, write_folder  # noqa: F401
from test_collection_store_service import service as service  # noqa: F401
from test_domain_packs_install import (
    SKILL_PAGE,
    THE_TITLES,
    confirmed_install,
    front_of,
    listed,
    manifest_of,
    titles,
)

from evermatter import attention, commands, create_file, record_memory, vault, writer_lease
from evermatter.cli_ops import OpError
from evermatter.domain_packs import apply as pack_apply
from evermatter.domain_packs import disable as pack_disable
from evermatter.domain_packs import held, switch
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs import source as pack_source
from evermatter.domain_packs import upgrade as pack_upgrade
from evermatter.domain_packs.errors import PackError
from evermatter.governance.principal import library_scope
from evermatter.save_answer import BUSY_CODE

# An upgrade runs store writes under a real service, so one test takes longer than the suite's 60 second default.
pytestmark = pytest.mark.timeout(300)

SHELF_PAGE = "Knowledge Base/Skills/shelf-review/SKILL.md"
SHELF_SKILL = b"---\nname: shelf-review\ndescription: Use when the user asks what is on their shelf.\n---\n\n# Shelf review\n\nList the rows of [[@books]].\n"
USER_SKILL = "---\nname: my-reading\ndescription: Use when the user logs reading.\n---\n\n# My reading\n\nLog it my way.\n"


def with_shelf_skill(files: dict[str, bytes]) -> dict[str, bytes]:
    """The pack with one more skill part, which a later version may drop."""
    listed_parts = edited(files, "pack.yaml", "  - {id: relations,",
                          "  - {id: shelf, kind: skill, file: skills/shelf/SKILL.md, path: Skills/shelf-review}\n  - {id: relations,")
    return {**listed_parts, "skills/shelf/SKILL.md": SHELF_SKILL}


def at_version(files: dict[str, bytes], version: str) -> dict[str, bytes]:
    return edited(files, "pack.yaml", "version: 1.1.0", f"version: {version}")


def preview_upgrade(service, source, resolutions=None):  # noqa: F811
    from evermatter.domain_packs import plan as pack_plan

    return in_store(service, lambda: pack_plan.preview(service.root, source, resolutions, surface="local"))


def upgrade(service, source, resolutions=None, plan_id=None):  # noqa: F811
    return in_store(service, lambda: pack_upgrade.upgrade(service.root, source, resolutions, plan_id, surface="local"))


def confirmed_upgrade(service, source, resolutions=None):  # noqa: F811
    return upgrade(service, source, resolutions, preview_upgrade(service, source, resolutions)["plan_id"])


def entry_of(service):  # noqa: F811
    return pack_record.read(service.root, "reading-list").entry


def collection_text(service, title: str) -> str:  # noqa: F811
    found = {item["title"]: item["collection_id"] for item in listed(service)}
    return manifest_of(service, found[title])[1]


def schema_of(service, title: str) -> dict:  # noqa: F811
    """The item schema that the collection holds now, read from its manifest, so a test never depends on how the manifest is spelled."""
    return vault.parse_frontmatter(collection_text(service, title), strict=False)[0]["item_schema"]


def edit_skill_page(service, old: str, new: str) -> None:  # noqa: F811
    page = service.root / SKILL_PAGE
    page.write_text(page.read_text().replace(old, new, 1))


def add_book(service, collection_id: str) -> None:  # noqa: F811
    def append():
        with writer_lease.mutation_step("test:a row"):
            record_memory.record_memory(service.root, action="append", collection=collection_id, item={"book_key": "dune", "title": "Dune"},
                                        why="test")

    in_store(service, append)


@contextmanager
def second_revise_busy(**details):
    """Make the store refuse the second collection revise of one upgrade as busy, as it does while it publishes the first."""
    real, calls = pack_apply.revise_collection, []

    def revise(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 2:
            raise OpError(BUSY_CODE, "collection store handoff is in progress", details=details)
        return real(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pack_apply, "revise_collection", revise)
        yield calls


def test_an_untouched_pack_upgrades_in_place_and_the_skill_keeps_its_identity_created_time_and_status(service, tmp_path, monkeypatch):  # noqa: F811
    from evermatter import find

    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    before = front_of(service.root, SKILL_PAGE)
    source = write_folder(tmp_path, files_of("v2"), "v2")

    def unexpected_walk(*_args, **_kwargs):
        pytest.fail("Upgrade preview must not use the writer's disk resolver.")

    with monkeypatch.context() as no_walk:
        no_walk.setattr(find, "writer_resolver_snapshot", unexpected_walk)
        shown = preview_upgrade(service, source)
    assert shown["outcome"].startswith("Upgrading Reading list from 1.0.0 to 1.1.0") and "pack.upgrade" in shown["outcome"]
    assert entry_of(service).version == "1.0.0" and "long-sittings" not in collection_text(service, "Reading sessions")
    # The owner approves the text that the upgrade writes into a collection, so the preview carries it.
    assert any("long-sittings" in item["text"] for item in shown["collections"])

    result = upgrade(service, source, None, shown["plan_id"])

    assert result["outcome"].startswith("Upgraded Reading list from 1.0.0 to 1.1.0") and result["held"] == []
    assert "long-sittings" in collection_text(service, "Reading sessions") and titles(service) == sorted(THE_TITLES)
    page = (service.root / SKILL_PAGE).read_text()
    assert "total pages read" in page
    after = front_of(service.root, SKILL_PAGE)
    assert {key: value for key, value in after.items() if key != "updated"} == {key: value for key, value in before.items() if key != "updated"}
    moved = entry_of(service)
    assert moved.state == "installed" and moved.version == "1.1.0" and {part.base_version for part in moved.parts.values() if part.kind != "vocabulary"} == {"1.1.0"}
    assert (service.root / moved.source).is_file() and (service.root / pack_record.source_rel("reading-list", "1.0.0")).is_file()


@pytest.mark.parametrize(("before", "after"), [
    pytest.param("1.0.0-RC", "1.0.0-rc", id="case-sensitive-version"),
    pytest.param("1.0.0", "1.1.0-" + "7" * 250, id="long-version"),
])
def test_upgrade_keeps_both_sources_for_valid_versions(service, tmp_path, before, after):  # noqa: F811
    first = edited(files_of("v1"), "pack.yaml", "version: 1.0.0", f"version: {before}")
    confirmed_install(service, write_folder(tmp_path, first, "v1"))
    original_path = entry_of(service).source
    second = write_folder(tmp_path, at_version(files_of("v2"), after), "v2")

    confirmed_upgrade(service, second)

    entry = entry_of(service)
    assert entry.source.casefold() != original_path.casefold()
    assert pack_source.read_kept_version(service.root, entry, before).version == before
    assert pack_source.read_kept_version(service.root, entry, after).version == after


def test_a_skill_the_user_edited_is_held_with_both_differences_and_stays_as_it_is_while_the_pack_stays_on(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    original_source = entry_of(service).source
    edit_skill_page(service, "Tell the user the one row you wrote.", "Say nothing.")

    result = confirmed_upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"))

    assert result["held"] == ["reading"] and "reading" in result["outcome"] and "review" in result["outcome"]
    assert "Say nothing." in (service.root / SKILL_PAGE).read_text() and "total pages read" not in (service.root / SKILL_PAGE).read_text()
    assert entry_of(service).parts["reading"].held["reason"] == "edited_by_you"
    assert not front_of(service.root, SKILL_PAGE).get("status")
    with library_scope():
        item = attention.attention(service.root, categories=[held.CATEGORY]).items[0]
        detail = commands.op_review_item_context(service.root, item.ref, expected_fingerprint=item.fingerprint)["item"]
    diff = detail["reasons"][0]["meta"]["diff"]
    assert any("Say nothing" in line for line in diff["base_to_yours"]["lines"])
    assert any("total pages read" in line for line in diff["base_to_pack"]["lines"])
    assert "pack.upgrade" in item.proposed_fix and "take_pack" in item.proposed_fix and "keep_mine" in item.proposed_fix

    (service.root / original_source).unlink()
    with library_scope():
        unavailable = commands.op_review_item_context(service.root, item.ref, expected_fingerprint=item.fingerprint)["item"]
    meta = unavailable["reasons"][0]["meta"]
    assert original_source in meta["diff"]["base_to_pack"]["unreadable"]


def test_an_edit_that_already_equals_the_new_version_becomes_the_new_base_without_a_hold(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    edit_skill_page(service, "Tell the user the one row you wrote.", "Tell the user the one row you wrote, and the total pages read for that book.")

    result = confirmed_upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"))

    assert result["held"] == [] and entry_of(service).parts["reading"].base_version == "1.1.0"


def test_a_collection_change_that_existing_rows_refuse_is_held_and_the_collection_is_left_as_it_is(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    books = next(item["collection_id"] for item in listed(service) if item["title"] == "Books")
    add_book(service, books)
    needs_author = edited(files_of("v2"), "collections/books.md", "author: {type: string}", "author: {type: string, required: true}")

    result = confirmed_upgrade(service, write_folder(tmp_path, needs_author, "v2"))

    assert result["held"] == ["books", "reading"]
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    reason = entry_of(service).parts["books"].held
    assert reason["reason"] == "revise_refused" and "author" in reason["note"]
    assert not schema_of(service, "Books")["fields"]["author"].get("required")
    assert "long-sittings" in collection_text(service, "Reading sessions")
    # The skill links the held Books collection, so its new step waits with it instead of describing rows that Books cannot take.
    skill = entry_of(service).parts["reading"].held
    assert skill["reason"] == "collection_held" and "books" in skill["note"]
    assert "total pages read" not in (service.root / SKILL_PAGE).read_text()


def test_a_collection_the_owner_edited_holds_the_skills_that_link_it_in_the_preview_and_the_upgrade(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    books = next(item["collection_id"] for item in listed(service) if item["title"] == "Books")

    def owner_edits_books():
        _, text = record_memory.collection_manifest(service.root, books)
        owner_text = text.replace("One row per book.", "One row per book I own.")
        guards = record_memory.record_memory(service.root, action="validate", collection=books, manifest_text=owner_text)["lifecycle_guards"]
        with writer_lease.mutation_step("test: owner edit"):
            record_memory.record_memory(service.root, action="revise", collection=books, manifest_text=owner_text, why="owner edit", **guards)

    in_store(service, owner_edits_books)
    pack_changes_books = edited(files_of("v2"), "collections/books.md", "One row per book.", "One row per book you read.")
    source = write_folder(tmp_path, pack_changes_books, "v2")

    shown = preview_upgrade(service, source)
    actions = {item["part"]: item["action"] for item in shown["parts"]}
    assert actions["books"] == "hold" and actions["reading"] == "hold" and actions["sessions"] == "apply"

    result = upgrade(service, source, None, shown["plan_id"])

    assert result["held"] == ["books", "reading"]
    assert "total pages read" not in (service.root / SKILL_PAGE).read_text() and "long-sittings" in collection_text(service, "Reading sessions")


def test_a_new_reference_to_a_retained_compound_key_fails_before_upgrade(service, tmp_path):  # noqa: F811
    from test_domain_packs_switch import NOTES_PACK

    initial = edited(NOTES_PACK, "collections/notes.md", "natural_key: [note_key]", "natural_key: [note_key, mood]")
    initial = edited(initial, "collections/notes.md", "mood: {type: string}", "mood: {type: string, required: true}")
    confirmed_install(service, write_folder(tmp_path, initial, "initial"))
    changed = edited(initial, "pack.yaml", "version: 1.0.0", "version: 1.1.0")
    changed["pack.yaml"] += b"  - {id: replies, kind: collection, file: replies.md, path: Records/Replies}\n"
    changed["replies.md"] = NOTES_PACK["collections/notes.md"].replace(b"Pack notes", b"Replies").replace(
        b"mood: {type: string}", b"note: {type: string, references: {collection: '@notes'}}")
    with pytest.raises(PackError) as refused:
        preview_upgrade(service, write_folder(tmp_path, changed, "next"))
    assert refused.value.code == "UNSUPPORTED_REFERENCE_TARGET"
    assert pack_record.read(service.root, "note-pack").entry.state == "installed"


def test_a_changed_natural_key_is_held_and_says_that_the_version_needs_a_new_collection(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    new_key = edited(files_of("v2"), "collections/books.md", "natural_key: [book_key]", "natural_key: [title]")

    result = confirmed_upgrade(service, write_folder(tmp_path, new_key, "v2"))

    assert result["held"] == ["books", "reading"]  # the reading skill links books, so it waits with it
    assert entry_of(service).parts["books"].held["reason"] == "needs_new_collection"
    assert "needs a new collection" in entry_of(service).parts["books"].held["note"]
    assert schema_of(service, "Books")["natural_key"] == ["book_key"]


def test_a_part_the_new_version_drops_stays_in_the_vault_as_the_users_own_and_is_marked_out_of_the_pack(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, with_shelf_skill(files_of("v1")), "v1"))
    assert (service.root / SHELF_PAGE).is_file()

    shown = preview_upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"))
    assert any(item["part"] == "shelf" and item["action"] == "gone" for item in shown["parts"])
    upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"), None, shown["plan_id"])

    assert (service.root / SHELF_PAGE).is_file()
    assert entry_of(service).parts["shelf"].in_pack is False
    # A part that left the pack is no longer the pack's to switch, so disabling the pack leaves its page as it is.
    in_store(service, lambda: pack_disable.disable(service.root, "reading-list"))
    assert not front_of(service.root, SHELF_PAGE).get("status") and front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()


def test_a_disabled_pack_stays_disabled_and_a_new_skill_arrives_off_until_enable(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    in_store(service, lambda: pack_disable.disable(service.root, "reading-list"))

    confirmed_upgrade(service, write_folder(tmp_path, with_shelf_skill(files_of("v2")), "v2"))

    assert entry_of(service).state == "disabled"
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    assert front_of(service.root, SHELF_PAGE)["status"] == switch.off_status()
    in_store(service, lambda: pack_disable.enable(service.root, "reading-list"))
    assert not front_of(service.root, SKILL_PAGE).get("status") and not front_of(service.root, SHELF_PAGE).get("status")


def test_a_mapped_skill_is_never_changed_by_an_upgrade_and_is_held_when_the_pack_changed_it(service, tmp_path):  # noqa: F811
    create_file.create_file(service.root, path="Knowledge Base/Skills/my-reading/SKILL.md", content="# My reading\n\nLog it my way.\n",
                            frontmatter={"name": "my-reading", "description": "Use when the user logs reading."})
    mine = "Knowledge Base/Skills/my-reading/SKILL.md"
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"), {"reading": {"map": mine}})
    page = (service.root / mine).read_text()

    result = confirmed_upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"))

    assert result["held"] == ["reading"] and (service.root / mine).read_text() == page
    assert entry_of(service).parts["reading"].held["reason"] == "mapped_part_changed"
    with library_scope():
        proposed = held.findings(service.root)[0][0].proposed_fix
    assert "keep_mine" in proposed and "take_pack" not in proposed.split("Use")[-1]


def test_a_held_skill_resolves_through_an_upgrade_that_takes_the_packs_version(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    edit_skill_page(service, "Tell the user the one row you wrote.", "Say nothing.")
    confirmed_upgrade(service, write_folder(tmp_path, files_of("v2"), "v2"))
    before = front_of(service.root, SKILL_PAGE)
    third = write_folder(tmp_path, at_version(files_of("v2"), "1.2.0"), "v3")

    result = confirmed_upgrade(service, third, {"reading": {"take_pack": True}})

    assert result["held"] == [] and "Say nothing." not in (service.root / SKILL_PAGE).read_text()
    assert "total pages read" in (service.root / SKILL_PAGE).read_text()
    assert entry_of(service).parts["reading"].held is None and entry_of(service).version == "1.2.0"
    assert front_of(service.root, SKILL_PAGE)["created"] == before["created"]


def test_keep_mine_at_the_installed_version_records_the_packs_text_as_the_base_and_keeps_the_users_skill(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    edit_skill_page(service, "Tell the user the one row you wrote.", "Say nothing.")
    second = write_folder(tmp_path, files_of("v2"), "v2")
    confirmed_upgrade(service, second)

    from test_domain_packs_install import install

    install(service, second, {"reading": {"keep_mine": True}}, preview_upgrade(service, second, {"reading": {"keep_mine": True}})["plan_id"])

    assert "Say nothing." in (service.root / SKILL_PAGE).read_text()
    assert entry_of(service).parts["reading"].held is None and entry_of(service).parts["reading"].base_version == "1.1.0"
    assert held.findings(service.root) == ([], None)


def test_taking_the_packs_skill_requires_confirmation_again_after_another_edit(service, tmp_path):  # noqa: F811
    from test_domain_packs_install import install

    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    edit_skill_page(service, "Tell the user the one row you wrote.", "Say nothing.")
    second = write_folder(tmp_path, files_of("v2"), "v2")
    confirmed_upgrade(service, second)
    resolutions = {"reading": {"take_pack": True}}
    shown = preview_upgrade(service, second, resolutions)
    assert "total pages read" in shown["skills"][0]["text"]
    edit_skill_page(service, "Say nothing.", "Give my latest reading summary.")

    with pytest.raises(PackError) as refusal:
        install(service, second, resolutions, shown["plan_id"])

    assert refusal.value.code == "PACK_PLAN_CHANGED"
    assert "Give my latest reading summary." in (service.root / SKILL_PAGE).read_text()


def test_upgrade_refuses_a_pack_that_is_not_installed_and_names_pack_install(tmp_path):
    with pytest.raises(PackError) as refusal:
        pack_upgrade.upgrade(tmp_path, write_folder(tmp_path / "src", files_of("v2")), surface="local")

    assert refusal.value.code == "PACK_NOT_INSTALLED" and "pack.install" in refusal.value.fix


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_upgrade_refuses_a_version_that_is_not_higher_and_names_the_installed_one(service, tmp_path, version):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v2"), "installed"))
    record_bytes = (service.root / pack_record.record_rel("reading-list")).read_bytes()

    with pytest.raises(PackError) as refusal:
        upgrade(service, write_folder(tmp_path, files_of(version), "other"))

    assert refusal.value.code == "PACK_VERSION_NOT_HIGHER" and "1.1.0" in refusal.value.reason
    assert (service.root / pack_record.record_rel("reading-list")).read_bytes() == record_bytes


def test_a_stop_between_two_collection_revisions_resumes_without_redoing_the_first(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    both = edited(files_of("v2"), "collections/books.md", "author: {type: string}\n", "author: {type: string}\n    year: {type: string}\n")
    source = write_folder(tmp_path, both, "v2")
    plan_id = preview_upgrade(service, source)["plan_id"]

    with second_revise_busy(retry_after_ms=4000) as calls:
        paused = upgrade(service, source, None, plan_id)
    assert paused["paused"] is True and "pack.upgrade again in about 4 second(s)" in paused["outcome"] and len(calls) == 2
    # An upgrade that creates no collection has no count of new collections to show.
    assert "new collections" not in paused["outcome"] and "busy" in paused["outcome"]

    unfinished = entry_of(service)
    assert unfinished.state == "upgrading" and unfinished.version == "1.1.0" and unfinished.plan_id == plan_id
    assert (service.root / unfinished.source).is_file()
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()

    result = upgrade(service, source, None, plan_id)

    assert result["outcome"].startswith("Upgraded Reading list from 1.0.0 to 1.1.0")
    assert "year" in collection_text(service, "Books") and "long-sittings" in collection_text(service, "Reading sessions")
    assert entry_of(service).state == "installed" and titles(service) == sorted(THE_TITLES)
    assert not front_of(service.root, SKILL_PAGE).get("status")


def test_an_install_of_a_higher_version_names_the_upgrade_operation(service, tmp_path):  # noqa: F811
    from test_domain_packs_install import install

    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))

    with pytest.raises(PackError) as refusal:
        install(service, write_folder(tmp_path, files_of("v2"), "v2"))

    assert refusal.value.code == "PACK_VERSION_DIFFERS" and "pack.upgrade" in refusal.value.fix
    assert entry_of(service).version == "1.0.0"


def test_a_skill_edit_the_page_writer_refuses_holds_the_part_and_the_upgrade_still_finishes(service, tmp_path):  # noqa: F811
    confirmed_install(service, write_folder(tmp_path, files_of("v1"), "v1"))
    # `confidence` is a field that a page create refuses when a pack carries it; the upgrade edits an installed skill by its own route.
    files = edited(files_of("v2"), "skills/reading/SKILL.md", "description: Use when", "confidence: high\ndescription: Use when")

    result = confirmed_upgrade(service, write_folder(tmp_path, files, "v2"))

    assert entry_of(service).state == "installed" and entry_of(service).version == "1.1.0"
    assert result["held"] == ["reading"] or "confidence" not in front_of(service.root, SKILL_PAGE)
