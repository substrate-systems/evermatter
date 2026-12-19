"""Pack install: the order it writes in, the identities it resolves, and what a stop leaves behind."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from domain_pack_support import (  # noqa: F401
    edited,
    files_of,
    in_store,
    rendered,
    settled,
    write_folder,
)
from test_collection_store_service import service as service  # noqa: F401

from evermatter import record_memory, vault, writer_lease
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.domain_packs import canonical, switch
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs.errors import PackError
from evermatter.save_answer import BUSY_CODE

# An install runs many store writes under a real service, so one test takes longer than the suite's 60 second default.
pytestmark = pytest.mark.timeout(300)

SKILL_PAGE = "Knowledge Base/Skills/reading-list/SKILL.md"
BOOKS_PAGE = "Knowledge Base/Records/Reading/Books/_collection.md"
PAGES = {
    "books": BOOKS_PAGE,
    "sessions": "Knowledge Base/Records/Reading/Sessions/_collection.md",
    "opinions": "Knowledge Base/Records/Reading/Opinions/_collection.md",
}
THE_TITLES = {"Books", "Reading sessions", "Book opinions"}
MY_BOOKS_FIELDS = "    book_key: {type: string, required: true}\n    title: {type: string, required: true}\n"


RELATIONS_ONLY = (
    b"pack_format: 1\nid: relations-only\nversion: 1.0.0\ntitle: Relations only\ndescription: Adds one relation.\n"
    b"parts:\n  - {id: relations, kind: vocabulary, registry: relations, file: vocabulary/relations.yaml}\n"
)


def preview(service, source, resolutions=None):  # noqa: F811
    return in_store(service, lambda: pack_plan.preview(service.root, source, resolutions, surface="local"))


def install(service, source, resolutions=None, plan_id=None):  # noqa: F811
    return in_store(service, lambda: pack_install.install(service.root, source, resolutions, plan_id, surface="local"))


def confirmed_install(service, source, resolutions=None, *, plan_id=None):  # noqa: F811
    if plan_id is None:
        plan_id = preview(service, source, resolutions)["plan_id"]
    # The store sets up one new collection at a time, so a pack with several takes one rerun for each.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = install(service, source, resolutions, plan_id)
        if not result.get("paused"):
            return result
        time.sleep(0.25)
    pytest.fail("The same confirmed install stayed paused.")


def listed(service) -> list[dict]:  # noqa: F811
    return in_store(service, lambda: record_memory.record_memory(service.root, action="inspect"))["collections"]


def titles(service) -> list[str]:  # noqa: F811
    return sorted(item["title"] for item in listed(service) if item["title"] in THE_TITLES)


def manifest_of(service, collection_id: str):  # noqa: F811
    return in_store(service, lambda: record_memory.collection_manifest(service.root, collection_id))


def front_of(root: Path, page: str) -> dict:
    return vault.parse_frontmatter((root / page).read_text(), strict=False)[0]


def create_collection(service, page: str, title: str, fields: str, key: str) -> str:  # noqa: F811
    manifest = (
        f"---\ntype: collection\ntitle: {title}\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
        f"lifecycle: active\nstorage: {{strategy: sqlite, source: Items, format_version: 1}}\n"
        f"item_schema:\n  natural_key: [{key}]\n  fields:\n{fields}---\n\nMine.\n"
    )

    def create():
        with writer_lease.mutation_step("test:own collection"):
            return record_memory.record_memory(service.root, action="create", why="test", manifest_path=page, manifest_text=manifest)

    created = in_store(service, create)["collection_id"]
    # A preview that maps onto the collection reads it, and a new one answers busy until the store has set it up.
    rendered(service, page)
    return created


@contextmanager
def second_create_refused():
    """Make the store refuse the second collection create of one run as busy, as it does while it publishes the first.

    A context of its own, because ``monkeypatch.undo()`` would also undo the service fixture's release switch.
    """
    real, calls = pack_install._Run._create, []

    def create(self, part, page, leave_out):
        calls.append(part.id)
        if len(calls) == 2:
            raise CollectionStoreError(BUSY_CODE, "runtime is still borrowed")
        return real(self, part, page, leave_out)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pack_install._Run, "_create", create)
        yield calls


def paused_install(service, source, plan_id) -> dict:  # noqa: F811
    """Run install into the busy refusal and return its paused result."""
    paused = install(service, source, None, plan_id)
    assert paused["paused"] is True and "again" in paused["outcome"]
    return paused


def test_a_fresh_install_resolves_references_and_leaves_the_skill_on(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))

    result = confirmed_install(service, source)

    assert result["outcome"].startswith("Installed Reading list 1.0.0")
    found = {item["title"]: item for item in listed(service)}
    assert THE_TITLES <= set(found)
    manifest, _text = manifest_of(service, found["Reading sessions"]["collection_id"])
    assert [item.collection for item in collections.declared_references(manifest.schema)] == [found["Books"]["collection_id"]]
    assert manifest.capture_method == "[[Skills/reading-list/SKILL]]"
    assert not front_of(service.root, SKILL_PAGE).get("status")
    held = pack_record.read(service.root, "reading-list").entry
    assert held.state == "installed" and (service.root / held.source).is_file()


def test_install_without_a_plan_id_writes_nothing_and_names_preview(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))

    with pytest.raises(PackError) as refusal:
        install(service, source)

    assert refusal.value.code == "PACK_PLAN_NOT_CONFIRMED"
    assert "pack.preview" in refusal.value.fix
    assert pack_record.read(service.root, "reading-list").entry is None
    assert titles(service) == []


def test_a_vault_that_changed_after_preview_refuses_the_old_plan_id(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    # Another pack adds the key that this plan would add, so the observed state of its vocabulary target moved.
    relations_only = {"pack.yaml": RELATIONS_ONLY, "vocabulary/relations.yaml": files_of("v1")["vocabulary/relations.yaml"]}
    confirmed_install(service, write_folder(tmp_path, relations_only, "relations-only"))

    with pytest.raises(PackError) as refusal:
        install(service, source, None, plan_id)

    assert refusal.value.code == "PACK_PLAN_CHANGED" and "pack.preview" in refusal.value.fix
    assert pack_record.read(service.root, "reading-list").entry is None


def test_two_additions_that_only_fit_the_registry_separately_fail_at_preview(service, tmp_path):  # noqa: F811
    from evermatter import relation_registry

    path = "vocabulary/relations.yaml"
    initial = {"pack.yaml": RELATIONS_ONLY, path: files_of("v1")[path]}
    confirmed_install(service, write_folder(tmp_path, initial, "initial"))
    manifest = RELATIONS_ONLY.replace(b"id: relations-only", b"id: additions")
    manifest += b"  - {id: extra, kind: vocabulary, registry: relations, file: vocabulary/extra.yaml}\n"
    half = relation_registry.SPEC.cap // 2

    def additions(start, end):
        return ("upsert:\n" + "".join(f"  vault.entry{i}: {{parent: supports, description: One entry {i}}}\n"
                                        for i in range(start, end))).encode()

    files = {"pack.yaml": manifest, path: additions(0, half), "vocabulary/extra.yaml": additions(half, relation_registry.SPEC.cap)}
    with pytest.raises(PackError) as refused:
        preview(service, write_folder(tmp_path, files, "additions"))
    assert refused.value.code == "PACK_VOCABULARY_INVALID"
    assert str(relation_registry.SPEC.cap) in str(refused.value)


def test_installing_the_installed_version_again_changes_nothing(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    confirmed_install(service, source)
    record_bytes = (service.root / pack_record.record_rel("reading-list")).read_bytes()

    again = install(service, source)

    assert "already installed" in again["outcome"]
    assert (service.root / pack_record.record_rel("reading-list")).read_bytes() == record_bytes
    assert titles(service) == sorted(THE_TITLES)


def test_a_preview_after_a_pause_reports_a_busy_store_as_busy_not_as_a_changed_part(service, tmp_path):  # noqa: F811
    # The pause sends the agent back to preview; a store still busy there is no edit of the part that already landed.
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    with second_create_refused():
        paused = paused_install(service, source, plan_id)
    # One collection landed before the pause, so the re-preview below reads a part the run already created.
    assert "1 of 3 new collections are set up" in paused["outcome"]

    def busy(*_args, **_kwargs):
        raise OpError(BUSY_CODE, "collection store handoff is in progress")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(record_memory, "collection_manifest", busy)
        with pytest.raises(OpError) as refusal:
            preview(service, source)

    assert refusal.value.code == BUSY_CODE
    assert preview(service, source)["plan_id"] == plan_id


def test_a_stop_between_two_collections_leaves_the_skill_off_and_a_rerun_creates_no_duplicate(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    with second_create_refused():
        paused = paused_install(service, source, plan_id)

    # A store sets up one new collection at a time, so the pause shows how far the reruns have got. This store names no wait.
    assert "1 of 3 new collections are set up" in paused["outcome"] and "again with the same source and plan_id" in paused["outcome"]
    unfinished = pack_record.read(service.root, "reading-list").entry
    assert unfinished.state == "installing" and unfinished.plan_id == plan_id
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    assert len(titles(service)) == 1

    changed = edited(files_of(), "skills/reading/SKILL.md", "Tell the user the one row you wrote.", "Report all rows.")
    replacement = write_folder(tmp_path, changed, "replacement")
    with pytest.raises(PackError) as refusal:
        preview(service, replacement)
    assert refusal.value.code == "PACK_SOURCE_CHANGED"
    assert preview(service, source)["plan_id"] == plan_id

    record_path = service.root / pack_record.record_rel("reading-list")
    original_record = record_path.read_bytes()
    malformed = json.loads(original_record)
    del malformed["pack"]["plan"]["parts"][0]["action"]
    record_path.write_text(json.dumps(malformed))
    with pytest.raises(PackError) as refusal:
        preview(service, source)
    assert refusal.value.code == "PACK_RECORD_UNREADABLE"

    unknown_action = json.loads(original_record)
    unknown_action["pack"]["plan"]["parts"][0]["action"] = "unknown-action"
    record_path.write_text(json.dumps(unknown_action))
    with pytest.raises(PackError) as refusal:
        preview(service, source)
    assert refusal.value.code == "PACK_RECORD_UNREADABLE"

    incomplete = json.loads(original_record)
    incomplete["pack"]["plan"]["parts"].pop()
    record_path.write_text(json.dumps(incomplete))
    with pytest.raises(PackError) as refusal:
        preview(service, source)
    assert refusal.value.code == "PACK_RECORD_UNREADABLE"

    retargeted = json.loads(original_record)
    changed_part = next(part for part in retargeted["pack"]["plan"]["parts"]
                        if part["kind"] == "collection" and part["action"] == "create")
    changed_part["page"] = "Knowledge Base/Records/Unexpected/_collection.md"
    record_path.write_text(json.dumps(retargeted))
    with pytest.raises(PackError) as refusal:
        preview(service, source)
    assert refusal.value.code == "PACK_RECORD_UNREADABLE"

    unconfirmed_skip = json.loads(original_record)
    changed_part = next(part for part in unconfirmed_skip["pack"]["plan"]["parts"]
                        if part["kind"] == "collection" and part["action"] == "create")
    changed_part["action"] = "skip"
    record_path.write_text(json.dumps(unconfirmed_skip))
    with pytest.raises(PackError) as refusal:
        install(service, source, None, plan_id)
    assert refusal.value.code == "PACK_RECORD_UNREADABLE"
    record_path.write_bytes(original_record)

    skill = service.root / SKILL_PAGE
    original = skill.read_bytes()
    skill.unlink()
    missing = preview(service, source)
    assert missing["plan_id"] is None and missing["needs"][0]["part"] == "reading"
    with pytest.raises(PackError) as refusal:
        install(service, source, None, plan_id)
    assert refusal.value.code == "PACK_PLAN_INCOMPLETE"
    skill.write_bytes(b"---\nname: [unclosed\n---\n")
    malformed = preview(service, source)
    assert malformed["plan_id"] is None and SKILL_PAGE in malformed["needs"][0]["fix"]
    skill.write_bytes(original)

    first = next(part for part in unfinished.parts.values() if part.kind == "collection")
    before = manifest_of(service, first.target)[1]

    def revise_body(text):
        guards = record_memory.record_memory(service.root, action="validate", collection=first.target, manifest_text=text)["lifecycle_guards"]
        with writer_lease.mutation_step("test: revise landed part"):
            record_memory.record_memory(service.root, action="revise", collection=first.target, manifest_text=text,
                                        why="Owner edits while install is paused", **guards)

    changed = before + "\nThe owner added this note.\n"
    in_store(service, lambda: revise_body(changed))
    with pytest.raises(PackError) as refusal:
        install(service, source, None, plan_id)
    assert refusal.value.code == "PACK_PLAN_INCOMPLETE"
    assert "The owner added this note." in manifest_of(service, first.target)[1]
    assert pack_record.read(service.root, "reading-list").entry.parts[first.id].base_hash == first.base_hash
    in_store(service, lambda: revise_body(before))

    result = confirmed_install(service, source, plan_id=plan_id)

    assert result["outcome"].startswith("Installed Reading list 1.0.0")
    assert titles(service) == sorted(THE_TITLES)
    assert pack_record.read(service.root, "reading-list").entry.state == "installed"
    assert not front_of(service.root, SKILL_PAGE).get("status")


def test_a_rerun_adopts_a_collection_that_landed_without_a_record_entry(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    with second_create_refused():
        paused_install(service, source, plan_id)
    # A crash between a create and the record write leaves the collection with no entry; drop the entry to leave exactly that.
    record = pack_record.read(service.root, "reading-list")
    entry = record.entry
    del entry.parts[next(key for key, part in entry.parts.items() if part.kind == "collection" and part.disposition == "created")]
    pack_record.write(service.root, record)
    assert len(titles(service)) == 1

    completed = confirmed_install(service, source, plan_id=plan_id)

    assert completed["outcome"].startswith("Installed Reading list 1.0.0") and titles(service) == sorted(THE_TITLES)


def test_a_rerun_stops_at_a_target_that_holds_something_else_and_names_the_part(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    with second_create_refused() as calls:
        paused_install(service, source, plan_id)
    create_collection(service, PAGES[calls[1]], "Not the pack's", "    other: {type: string, required: true}\n", "other")

    with pytest.raises(Exception) as stopped:  # noqa: B017 - the pipeline reports a failure after a commit as its own uncertain-outcome type
        install(service, source, None, plan_id)

    refusal = stopped.value if isinstance(stopped.value, PackError) else stopped.value.__cause__
    assert isinstance(refusal, PackError) and refusal.code == "PACK_RESUME_UNEXPECTED_TARGET"
    assert refusal.details["part"] == calls[1]
    assert pack_record.read(service.root, "reading-list").entry.state == "installing"


def test_a_mapped_collection_that_drifts_is_held_and_never_revised_and_the_skill_stays_off(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS, "book_key")
    _manifest, before = manifest_of(service, mine)

    result = confirmed_install(service, source, {"books": {"map": mine}})

    assert result["held"] == ["books"]
    assert "skills stay off" in result["outcome"] and "books" in result["outcome"]
    assert manifest_of(service, mine)[1] == before
    entry = pack_record.read(service.root, "reading-list").entry
    assert entry.parts["books"].disposition == "mapped" and entry.parts["books"].held["proposed"]
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    sessions = next(item for item in listed(service) if item["title"] == "Reading sessions")
    sessions_manifest, _text = manifest_of(service, sessions["collection_id"])
    assert [item.collection for item in collections.declared_references(sessions_manifest.schema)] == [mine]


def test_accepting_the_listed_differences_releases_the_part_and_switches_the_skill_on(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS, "book_key")
    confirmed_install(service, source, {"books": {"map": mine}})
    base = pack_record.read(service.root, "reading-list").entry.parts["reading"].base_hash

    result = confirmed_install(service, source, {"books": {"accept_differences": True}})

    assert result["held"] == [] and "may fail to write" in result["outcome"]
    entry = pack_record.read(service.root, "reading-list").entry
    assert entry.parts["books"].held is None and entry.parts["books"].accepted_differences
    assert not front_of(service.root, SKILL_PAGE).get("status")
    # A status is no edit: the page hashes as the pack's text again after the switch wrote it.
    front, body = vault.parse_frontmatter((service.root / SKILL_PAGE).read_text(), strict=False)[:2]
    assert canonical.skill(front, body) == base


def test_a_difference_outside_the_accepted_list_holds_the_part_again(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS, "book_key")
    confirmed_install(service, source, {"books": {"map": mine}})
    confirmed_install(service, source, {"books": {"accept_differences": True}})
    record = pack_record.read(service.root, "reading-list")
    entry = record.entry
    entry.parts["books"].accepted_differences = [key for key in entry.parts["books"].accepted_differences if not key.startswith("author")]

    outcome = in_store(service, lambda: switch.apply(service.root, record, switch.kept_pack(service.root, entry), why="test"))

    assert outcome["held"] == ["books"] and not outcome["on"]
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()


def test_a_status_the_user_set_by_hand_is_never_overwritten(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    confirmed_install(service, source)
    page = service.root / SKILL_PAGE
    page.write_text(page.read_text().replace("\nname:", "\nstatus: mine\nname:", 1))
    record = pack_record.read(service.root, "reading-list")
    entry = record.entry
    entry.state = pack_record.DISABLED

    outcome = in_store(service, lambda: switch.apply(service.root, record, switch.kept_pack(service.root, entry), why="test"))

    assert outcome["left_alone"][0]["status"] == "mine" and outcome["written"] == []
    assert front_of(service.root, SKILL_PAGE)["status"] == "mine"


def reading_skill(tmp_path):
    return write_folder(tmp_path, {
        "pack.yaml": (
            b"pack_format: 1\nid: reading\nversion: 1.0.0\ntitle: Reading\ndescription: Helps with a reading log.\n"
            b"parts:\n  - {id: reading, kind: skill, file: SKILL.md, path: Skills/reading-list}\n"
        ),
        "SKILL.md": b"---\nname: reading\ndescription: Help log reading.\n---\n\nLog a session.\n",
    })


def test_upgrading_a_retained_skill_cannot_take_another_live_name(vault, tmp_path):
    from test_context_catalogue import _built

    source = reading_skill(tmp_path)
    plan_id = pack_plan.preview(vault, source, surface="local")["plan_id"]
    pack_install.install(vault, source, plan_id=plan_id, surface="local")
    other = vault / "Knowledge Base/Skills/other/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\nname: reader\ndescription: Help choose a book.\n---\n\nChoose a book.\n")
    _built(vault).close()
    folder = Path(source["path"])
    for filename, old, new in (("pack.yaml", "1.0.0", "1.1.0"), ("SKILL.md", "name: reading", "name: reader")):
        path = folder / filename
        path.write_text(path.read_text().replace(old, new))
    shown = pack_plan.preview(vault, source, surface="local")
    assert shown["plan_id"] is None and "reader" in shown["needs"][0]["problem"]


@pytest.mark.parametrize("replaced", [True, False])
def test_unreceipted_skill_never_claims_an_owner_copy_or_a_hand_set_status(vault, tmp_path, monkeypatch, replaced):
    from evermatter import memory_refs

    source = reading_skill(tmp_path)
    plan_id = pack_plan.preview(vault, source, surface="local")["plan_id"]

    def pause(*args):
        raise OpError(BUSY_CODE, "stopped after creating the page")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(pack_install._Run, "land", pause)
        assert pack_install.install(vault, source, plan_id=plan_id, surface="local")["paused"]

    page = vault / SKILL_PAGE
    text = page.read_text()
    if replaced:
        page.write_text(text.replace(memory_refs.identity_from_markdown(text), memory_refs.new_id()))
        with pytest.raises(PackError, match="PACK_RESUME_UNEXPECTED_TARGET"):
            pack_install.install(vault, source, plan_id=plan_id, surface="local")
        assert front_of(vault, SKILL_PAGE)["status"] == switch.off_status()
    else:
        page.write_text(text.replace(switch.off_status(), "mine"))
        pack_install.install(vault, source, plan_id=plan_id, surface="local")
        assert front_of(vault, SKILL_PAGE)["status"] == "mine"


def test_file_install_resumes_if_the_status_record_landed_before_the_skill(vault, tmp_path, monkeypatch):
    source = reading_skill(tmp_path)
    plan_id = pack_plan.preview(vault, source, surface="local")["plan_id"]

    def interrupt(root, **arguments):
        # Simulate the file writer stopping after publishing the record but before replacing the skill.
        from evermatter.vault import batch_atomic_write

        batch_atomic_write(arguments["_auxiliary_writes"], vault_root=root)
        raise OpError("TEST_SWITCH_STOP", "test interrupted the status batch")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(switch, "set_frontmatter_field", interrupt)
        with pytest.raises(OpError, match="test interrupted the status batch"):
            pack_install.install(vault, source, plan_id=plan_id, surface="local")

    assert front_of(vault, SKILL_PAGE)["status"] == switch.off_status()
    pending = pack_record.read(vault, "reading").entry
    assert pending.switch_pending == "install"
    # Older file batches could leave the record durable without the original archive.
    kept = vault / pending.source
    original = kept.read_bytes()
    kept.unlink()
    pack_install.install(vault, source, plan_id=plan_id, surface="local")

    assert kept.read_bytes() == original
    assert not front_of(vault, SKILL_PAGE).get("status")
    assert pack_record.read(vault, "reading").entry.switch_pending is None
