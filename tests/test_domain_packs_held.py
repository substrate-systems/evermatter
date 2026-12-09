"""A held pack part is a review item: it shows the versions and the calls that resolve it, and only the record clears it."""

from __future__ import annotations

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

from evermatter import attention, review_state
from evermatter.domain_packs import held
from evermatter.domain_packs import record as pack_record

pytestmark = pytest.mark.timeout(300)


def held_mapped_books(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS, "book_key")
    confirmed_install(service, source, {"books": {"map": mine}})
    return source


def test_a_held_part_is_one_review_item_with_both_versions_and_the_calls_that_resolve_it(service, tmp_path):  # noqa: F811
    held_mapped_books(service, tmp_path)

    found, coverage = held.findings(service.root)

    assert coverage is None and len(found) == 1
    item = found[0]
    assert item.category == "pack_part_held" and item.meta["part"] == "books" and item.meta["pack"] == "reading-list"
    # The pack's text declares an optional field that the user's collection lacks, so it is a removal from the pack's text to theirs.
    assert any("author" in line and line.startswith("-") for line in item.meta["diff"]["base_to_yours"]["lines"])
    assert item.meta["diff"]["base_to_pack"]["lines"] == []
    for verb in ("take_pack", "keep_mine", "accept_differences"):
        assert verb in item.proposed_fix
    assert "pack.preview" in item.proposed_fix and "pack.install" in item.proposed_fix


def test_a_dismissed_item_leaves_the_part_held_and_only_a_resolution_clears_it(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    report = attention.attention(service.root, categories=["pack_part_held"])
    assert [item.categories for item in report.items] == [["pack_part_held"]]

    review_state.apply_for_item(service.root, report.items[0], action="dismiss", why="test")

    assert pack_record.read(service.root).pack("reading-list").parts["books"].held is not None
    assert len(held.findings(service.root)[0]) == 1
    confirmed_install(service, source, {"books": {"accept_differences": True}})
    assert held.findings(service.root) == ([], None)


def test_take_pack_adds_only_the_optional_fields_validate_accepts_and_holds_the_rest(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    mine = pack_record.read(service.root).pack("reading-list").parts["books"].target
    _manifest, before = manifest_of(service, mine)

    result = confirmed_install(service, source, {"books": {"take_pack": True}})

    _manifest, after = manifest_of(service, mine)
    assert "author" not in before and "author" in after
    # Nothing the user declared moves: the revise adds fields and leaves the title and the natural key as they were.
    assert "book_key: {type: string, required: true}" in after and "title: My books" in after
    # The reference field is no optional field validate accepts on its own, so only its difference stays held.
    assert result["held"] == ["books"]
    assert pack_record.read(service.root).pack("reading-list").parts["books"].held["blocking"] == ["last_session:missing"]


def test_keep_mine_with_a_blocking_difference_records_the_base_and_leaves_the_part_held(service, tmp_path):  # noqa: F811
    source = held_mapped_books(service, tmp_path)
    mine = pack_record.read(service.root).pack("reading-list").parts["books"].target
    _manifest, before = manifest_of(service, mine)

    result = confirmed_install(service, source, {"books": {"keep_mine": True}})

    assert manifest_of(service, mine)[1] == before
    assert result["held"] == ["books"]
    books = pack_record.read(service.root).pack("reading-list").parts["books"]
    assert books.held is not None and books.base_version == "1.0.0"
