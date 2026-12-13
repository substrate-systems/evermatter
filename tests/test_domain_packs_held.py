"""A held pack part is a review item: it shows the versions and the calls that resolve it, and only the record clears it."""

from __future__ import annotations

import json

import pytest
from domain_pack_support import files_of, in_store, settled, write_folder  # noqa: F401
from test_collection_store_service import service as service  # noqa: F401
from test_domain_packs_install import (
    BOOKS_PAGE,
    MY_BOOKS_FIELDS,
    confirmed_install,
    create_collection,
    manifest_of,
)

from evermatter import attention, audit, commands, review_context, review_state
from evermatter.domain_packs import held
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs.errors import PackError
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

pytestmark = pytest.mark.timeout(300)


@pytest.fixture(autouse=True)
def owner_library():
    with library_scope():
        yield


def held_mapped_books(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS, "book_key")
    confirmed_install(service, source, {"books": {"map": mine}})
    return source


def test_moved_collection_review_never_compares_the_replacement_at_its_old_path(vault, tmp_path, monkeypatch):
    from test_domain_packs_switch import MY_NOTES, install, my_notes

    from evermatter import memory_refs

    identity = my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    original = vault / MY_NOTES
    moved = original.parent.with_name("Moved") / original.name
    original.parent.rename(moved.parent)
    my_notes(vault)
    original.write_text(original.read_text().replace("My notes", "An unrelated collection"))
    ref = "evermatter://review/pack/note-pack/notes"

    def comparison():
        opened = commands.op_review_item_context(vault, ref)
        return opened["item"]["reasons"][0]["meta"]["diff"]["base_to_yours"]

    monkeypatch.setattr(memory_refs, "owners_without_walk", lambda *_: None)
    assert comparison().get("unreadable")

    def verified(_root, reference):
        assert reference == memory_refs.memory_ref(identity)
        return (moved.relative_to(vault).as_posix(),)

    monkeypatch.setattr(memory_refs, "owners_without_walk", verified)
    assert any("My notes" in line for line in comparison()["lines"])


def test_a_held_part_is_one_review_item_with_both_versions_and_the_calls_that_resolve_it(service, tmp_path, monkeypatch):  # noqa: F811
    held_mapped_books(service, tmp_path)

    def unexpected_read(*_args, **_kwargs):
        pytest.fail("a held-only worklist opened the corpus or a kept archive")

    with monkeypatch.context() as listing:
        listing.setattr(audit, "_parse_all", unexpected_read)
        listing.setattr(held, "_pack_lines", unexpected_read)
        report = attention.attention(service.root, categories=[held.CATEGORY])
    assert len(report.items) == 1
    item = report.items[0]
    assert "diff" not in item.reasons[0]["meta"]
    detail = commands.op_review_item_context(service.root, item.ref, expected_fingerprint=item.fingerprint)["item"]
    meta = detail["reasons"][0]["meta"]
    assert meta["part"] == "books" and meta["pack"] == "reading-list"
    # The pack's text declares an optional field that the user's collection lacks, so it is a removal from the pack's text to theirs.
    lines = meta["diff"]["base_to_yours"]["lines"]
    assert any("My books" in line for line in lines)
    assert any("author" in line and line.startswith("-") for line in lines)
    assert meta["diff"]["base_to_pack"]["lines"] == []
    for verb in ("take_pack", "keep_mine", "accept_differences"):
        assert verb in item.proposed_fix
    assert "pack.preview" in item.proposed_fix and "pack.install" in item.proposed_fix

    # A pending file edit can withhold the whole public reply. The comparison itself must use the canonical revision.
    projection = service.root / BOOKS_PAGE
    projection.write_text(projection.read_text().replace("My books", "Pending edit"))
    assembled = review_context.assemble(service.root, ref=item.ref, expected_fingerprint=item.fingerprint)
    assert assembled["item"]["reasons"][0]["meta"]["diff"]["base_to_yours"]["lines"] == lines


def test_a_dismissed_item_leaves_the_part_held_and_only_a_resolution_clears_it(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    report = attention.attention(service.root, categories=["pack_part_held"])
    assert [item.categories for item in report.items] == [["pack_part_held"]]

    review_state.apply_for_item(service.root, report.items[0], action="dismiss", why="test")

    assert pack_record.read(service.root, "reading-list").entry.parts["books"].held is not None
    assert len(held.findings(service.root)[0]) == 1
    confirmed_install(service, source, {"books": {"accept_differences": True}})
    assert held.findings(service.root) == ([], None)


def test_a_restricted_reader_cannot_open_an_owner_held_item(service, tmp_path):  # noqa: F811
    held_mapped_books(service, tmp_path)
    owner_item = attention.attention(service.root, categories=[held.CATEGORY]).items[0]

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        assert attention.attention(service.root, categories=[held.CATEGORY]).items == []
        with pytest.raises(ValueError, match="REVIEW_ITEM_NOT_FOUND"):
            commands.op_review_item_context(service.root, owner_item.ref, expected_fingerprint=owner_item.fingerprint)


def test_a_limited_worklist_and_keyed_context_build_only_the_selected_holds(vault, monkeypatch):
    stored = pack_record.read(vault, "reading-list")
    entry = pack_record.PackRecord("reading-list", "1.0.0", pack_record.INSTALLED, "", {}, [],
                                   pack_record.source_rel("reading-list", "1.0.0"))
    for number in range(64):
        part = f"skill-{number:02}"
        entry.parts[part] = pack_record.PartRecord(part, "skill", pack_record.CREATED, f"Knowledge Base/Skills/{part}/SKILL.md",
                                                   held={"reason": "edited_by_you"})
    stored.entry = entry
    pack_record.write(vault, stored)
    built = []
    render = held._finding

    def track(pack, part):
        built.append(part.id)
        return render(pack, part)

    monkeypatch.setattr(held, "_finding", track)
    shown = attention.attention(vault, categories=[held.CATEGORY], limit=1)
    assert shown.shown == 1 and shown.meta["coverage"][held.CATEGORY] == "partial"
    assert shown.total is None and shown.truncated is None and held.CATEGORY not in shown.summary
    first = shown.items[0]
    assert built == ["skill-00"] and first.ref.endswith("/reading-list/skill-00")

    second = commands.op_review_memory(vault, mode="attention", limit=1, continuation=shown.meta["continuation"])
    assert second["total"] is None and second["items"][0]["ref"].endswith("/reading-list/skill-01")
    built.clear()
    opened = commands.op_review_item_context(vault, first.ref, expected_fingerprint=first.fingerprint)
    assert opened["item"]["ref"] == first.ref and set(built) == {"skill-00"}

    result = commands.op_triage_memory(vault, ref=first.ref, expected_fingerprint=first.fingerprint, action="dismiss", why="test")
    assert result["ref"] == first.ref
    next_item = attention.attention(vault, categories=[held.CATEGORY], limit=1).items[0]
    assert next_item.ref.endswith("/reading-list/skill-01")
    commands.op_triage_memory(vault, item_id=second["items"][0]["id"], action="dismiss", why="test")
    built.clear()
    still_open = attention.attention(vault, categories=[held.CATEGORY], limit=1)
    assert still_open.items[0].ref.endswith("/reading-list/skill-02")
    assert built == ["skill-02"] and still_open.total is None

    commands.op_triage_memory(vault, ref=first.ref, expected_fingerprint=first.fingerprint, action="reopen")
    built.clear()
    dismissed = attention.attention(vault, categories=[held.CATEGORY], state="dismissed", limit=1)
    assert [item.ref for item in dismissed.items] == [next_item.ref]
    assert built == ["skill-01"] and dismissed.total == 1
    assert dismissed.all_total == 64 and dismissed.state_summary["open"] == 63


def test_an_unreadable_pack_record_keeps_review_totals_unknown(vault):
    record_path = vault / pack_record.record_rel("reading-list")
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text('{"packs": []}')

    report = attention.attention(vault, categories=[held.CATEGORY]).as_dict()

    assert report["shown"] == 0 and report["total"] is None and report["truncated"] is None
    assert report["meta"]["coverage"][held.CATEGORY] == "unknown"
    assert "Restore it from a backup" in report["note"]


def test_a_valid_hold_can_be_opened_when_its_sibling_is_unreadable(service, tmp_path, monkeypatch):  # noqa: F811
    held_mapped_books(service, tmp_path)
    path = service.root / pack_record.record_rel("reading-list")
    document = json.loads(path.read_text())
    document["pack"]["parts"]["unrelated"] = []
    path.write_text(json.dumps(document))
    report = attention.attention(service.root, categories=[held.CATEGORY])
    assert report.total is None and report.shown == 1
    assert report.meta["coverage"][held.CATEGORY] == "unknown"
    reads = []
    original = pack_record.read_document

    def read(root, key):
        reads.append(key)
        return original(root, key)

    monkeypatch.setattr(pack_record, "read_document", read)
    item = report.items[0]
    opened = commands.op_review_item_context(service.root, item.ref, expected_fingerprint=item.fingerprint)
    assert reads == [pack_record.record_key("reading-list")]
    assert opened["item"]["reasons"][0]["meta"]["diff"]["base_to_yours"]["lines"]


def test_a_malformed_confirmed_plan_reports_record_recovery(service, tmp_path):  # noqa: F811
    held_mapped_books(service, tmp_path)
    path = service.root / pack_record.record_rel("reading-list")
    data = json.loads(path.read_bytes())
    data["pack"]["plan"] = []
    path.write_text(json.dumps(data))

    with pytest.raises(PackError) as refused:
        commands.op_review_item_context(service.root, "evermatter://review/pack/reading-list/books")

    assert refused.value.code == "PACK_RECORD_UNREADABLE"


def test_take_pack_adds_only_the_optional_fields_validate_accepts_and_holds_the_rest(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    mine = pack_record.read(service.root, "reading-list").entry.parts["books"].target
    _manifest, before = manifest_of(service, mine)

    result = confirmed_install(service, source, {"books": {"take_pack": True}})

    _manifest, after = manifest_of(service, mine)
    assert "author" not in before and "author" in after
    # Nothing the user declared moves: the revise adds fields and leaves the title and the natural key as they were.
    assert "book_key: {type: string, required: true}" in after and "title: My books" in after
    # The reference field is no optional field validate accepts on its own, so only its difference stays held.
    assert result["held"] == ["books"]
    assert pack_record.read(service.root, "reading-list").entry.parts["books"].held["blocking"] == ["last_session:missing"]


def test_keep_mine_with_a_blocking_difference_records_the_base_and_leaves_the_part_held(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    mine = pack_record.read(service.root, "reading-list").entry.parts["books"].target
    _manifest, before = manifest_of(service, mine)

    result = confirmed_install(service, source, {"books": {"keep_mine": True}})

    assert manifest_of(service, mine)[1] == before
    assert result["held"] == ["books"]
    books = pack_record.read(service.root, "reading-list").entry.parts["books"]
    assert books.held is not None and books.base_version == "1.0.0"


def test_a_held_part_too_long_to_compare_says_so_and_does_not_run_the_diff():
    from evermatter.domain_packs import held

    long = [f"line {number}" for number in range(held.DIFF_INPUT_LINES + 1)]

    shown = held._diff(long, [*long, "more"], "reading")

    assert (shown["lines"] == [] and f"{held.DIFF_INPUT_LINES} lines" in shown["unreadable"]
            and "compare both versions in full" in shown["unreadable"])
