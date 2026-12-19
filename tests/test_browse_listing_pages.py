"""`browse_memory` list returns bounded pages that resume from a cursor.

An unbounded listing read every file of a folder and decided every entry
twice, so one large folder took minutes and slowed every concurrent call. A
page inspects candidates through one authorized lookahead, and a cursor continues the listing.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evermatter import commands, list_directory
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

_BULK = "Knowledge Base/Notes/Bulk"
_PATH_SCOPE = 'paths: ["Notes/Bulk/*-secret.md"]'
_TAG_SCOPE = 'tags: ["secret"]'


def _write_notes(vault: Path, names: list[str]) -> None:
    folder = vault / _BULK
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / f"{name}.md").write_text(
            f"---\ntype: note\ntitle: {name}\n---\n\nBody of {name}.\n", encoding="utf-8"
        )


def _paths(page: dict) -> list[str]:
    return [entry["path"] for entry in page["entries"]]


def _govern_browse(vault: Path, audience: str, selector: str = _PATH_SCOPE) -> None:
    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "secret.yaml").write_text(
        f"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\n{selector}\n",
        encoding="utf-8",
    )
    (governance / "rules" / f"secret-{audience}.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        f"audience: {audience}\nceiling: 0\n", encoding="utf-8",
    )


def _deny_unrelated_folder_to_owner(vault: Path) -> None:
    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes" / "unrelated.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Unrelated\npaths: ["Notes/Unrelated/**"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "unrelated-owner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
        "audience: owner\nceiling: 0\n", encoding="utf-8",
    )


def test_a_large_folder_returns_one_bounded_page_with_a_cursor(vault: Path) -> None:
    _write_notes(vault, [f"note-{index:04d}" for index in range(201)])

    page = commands.op_browse_memory(vault, path=_BULK, mode="list")

    assert len(page["entries"]) == 200
    assert page["truncated"] is True
    assert page["next_cursor"]


def test_following_cursors_yields_the_whole_listing_once_in_order(vault: Path) -> None:
    _write_notes(vault, [f"note-{index:02d}" for index in range(20)])
    (vault / _BULK / "zeta-folder").mkdir()
    (vault / _BULK / "alpha-folder").mkdir()
    whole = commands.op_list_directory(vault, path=_BULK)

    pages = [commands.op_browse_memory(vault, path=_BULK, mode="list", limit=7)]
    while pages[-1]["truncated"]:
        pages.append(commands.op_browse_memory(
            vault, path=_BULK, mode="list", limit=7, cursor=pages[-1]["next_cursor"]
        ))

    assert [path for page in pages for path in _paths(page)] == _paths(whole)
    assert [len(page["entries"]) for page in pages] == [7, 7, 7, 1]


def test_a_page_that_ends_at_the_last_entry_reports_no_further_page(vault: Path) -> None:
    _write_notes(vault, ["one", "two", "three", "four", "five"])

    page = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=5)

    assert len(page["entries"]) == 5
    assert page["truncated"] is False
    assert page["next_cursor"] is None


def test_an_unsafe_name_is_reported_once_among_paged_entries(vault: Path) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a／b", "z-note"])

    with library_scope():
        first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1)
        assert first["entries"] == []
        assert first["diagnostics"]["skipped_entries"] == [{
            "name": "a／b.md", "path": f"{_BULK}/a／b.md", "code": "UNSAFE_NAME",
        }]
        assert first["next_cursor"]
        last = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1, cursor=first["next_cursor"])
    assert _paths(last) == [f"{_BULK}/z-note.md"]
    assert "diagnostics" not in last
    assert last["next_cursor"] is None

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        restricted = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1)
    assert restricted == last


@pytest.mark.parametrize(("selector", "readable_sibling"), [
    pytest.param(_PATH_SCOPE, True, id="path-scope"),
    pytest.param(_TAG_SCOPE, True, id="tag-scope"),
    pytest.param(_PATH_SCOPE, False, id="only-unsafe-name"),
    pytest.param(_TAG_SCOPE, False, id="only-unsafe-name-under-mixed-policy"),
])
def test_governed_owner_browse_reports_unsafe_names_without_disclosing_them(
    vault: Path, selector: str, readable_sibling: bool,
) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a／b", "z-note"] if readable_sibling else ["a／b"])
    _govern_browse(vault, "external", selector)
    if selector == _TAG_SCOPE and not readable_sibling:
        _deny_unrelated_folder_to_owner(vault)
    expected = [f"{_BULK}/z-note.md"] if readable_sibling else []

    with library_scope():
        whole = commands.op_list_directory(vault, path=_BULK)
        page = commands.op_browse_memory(vault, path=_BULK, mode="list")
        overview = commands.op_browse_memory(vault, path=_BULK)
    for listing in (whole, page):
        assert _paths(listing) == expected
        assert "partial" in listing["outcome"]
        assert "Rename files with unsafe names" in listing["outcome"]
        assert "diagnostics" not in listing
    assert overview["totals"]["files"] == len(expected)
    assert any("partial" in warning for warning in overview["warnings"])

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        page = commands.op_browse_memory(vault, path=_BULK, mode="list")
        if not readable_sibling:
            with pytest.raises(ValueError, match="NOT_FOUND"):
                commands.op_browse_memory(vault, path=_BULK)
            assert _paths(page) == []
            assert "outcome" not in page and "diagnostics" not in page
            whole = commands.op_list_directory(vault, path=_BULK)
            (vault / _BULK / "a／b.md").unlink()
            assert page == commands.op_browse_memory(vault, path=_BULK, mode="list")
            assert whole == commands.op_list_directory(vault, path=_BULK)
            return
        overview = commands.op_browse_memory(vault, path=_BULK)
    assert _paths(page) == [f"{_BULK}/z-note.md"]
    assert "outcome" not in page and "diagnostics" not in page
    assert not overview["warnings"]


@pytest.mark.parametrize(("browse", "options"), [
    pytest.param(commands.op_list_directory, {}, id="direct-list"),
    pytest.param(commands.op_browse_memory, {"mode": "list"}, id="paged-list"),
    pytest.param(commands.op_browse_memory, {}, id="overview"),
])
@pytest.mark.parametrize("selector", [
    pytest.param('paths: ["Notes/Bulk", "Notes/Bulk/**"]', id="folder-scope"),
    pytest.param('paths: ["Notes/Bulk/**"]', id="descendant-scope"),
])
def test_an_external_caller_cannot_distinguish_a_concealed_folder_from_a_missing_one(
    vault: Path, browse, options: dict, selector: str,
) -> None:
    _write_notes(vault, ["a／b"])
    _govern_browse(vault, "external", selector)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        parent = commands.op_browse_memory(vault, path="Knowledge Base/Notes", mode="list")
        with pytest.raises(ValueError) as concealed:
            browse(vault, path=_BULK, **options)
        (vault / _BULK / "a／b.md").unlink()
        (vault / _BULK).rmdir()
        assert parent == commands.op_browse_memory(vault, path="Knowledge Base/Notes", mode="list")
        with pytest.raises(ValueError) as missing:
            browse(vault, path=_BULK, **options)

    assert str(concealed.value) == str(missing.value)
    assert str(missing.value).startswith("NOT_FOUND:")


@pytest.mark.parametrize("selector", [
    pytest.param('paths: ["Notes/Inventory/Screened", "Notes/Inventory/Screened/**"]', id="folder-scope"),
    pytest.param('paths: ["Notes/Inventory/Screened/**"]', id="descendant-scope"),
])
def test_parent_overview_counts_an_authorised_empty_folder_and_hides_a_withheld_tree(
    vault: Path, selector: str,
) -> None:
    scope = "Knowledge Base/Notes/Inventory"
    parent = vault / scope
    (parent / "Open").mkdir(parents=True)
    (parent / "readable.md").write_text("Available note.\n", encoding="utf-8")
    screened = parent / "Screened"
    (screened / "Empty").mkdir(parents=True)
    (screened / "Nested").mkdir()
    (screened / "Nested" / "a／b.md").write_text("Withheld note.\n", encoding="utf-8")
    _govern_browse(vault, "external", selector)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        present = commands.op_browse_memory(vault, path=scope)
        depth_capped = commands.op_browse_memory(vault, path=scope, max_depth=0)
        (screened / "Nested" / "a／b.md").unlink()
        (screened / "Nested").rmdir()
        (screened / "Empty").rmdir()
        screened.rmdir()
        missing = commands.op_browse_memory(vault, path=scope)
        missing_depth_capped = commands.op_browse_memory(vault, path=scope, max_depth=0)

    assert missing["totals"]["dirs"] == 1
    assert missing["totals"]["max_depth_seen"] == 1
    assert missing_depth_capped["tree"][0]["children_omitted"] == 1
    assert present == missing
    assert depth_capped == missing_depth_capped


def test_parent_overview_does_not_count_an_empty_folder_selected_by_a_denied_scope(vault: Path) -> None:
    scope = "Knowledge Base/Notes/Inventory"
    parent = vault / scope
    screened = parent / "Screened"
    screened.mkdir(parents=True)
    (parent / "readable.md").write_text("Available note.\n", encoding="utf-8")
    _govern_browse(vault, "external", 'paths: ["Notes/Inventory/Screened"]')

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        present = commands.op_browse_memory(vault, path=scope, max_depth=0)
        screened.rmdir()
        missing = commands.op_browse_memory(vault, path=scope, max_depth=0)

    assert missing["totals"]["dirs"] == 0
    assert missing["tree"][0]["children_omitted"] == 0
    assert present == missing


def test_an_anonymous_omission_is_reported_on_its_own_page(vault: Path) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a-open", "b／name", "c-open", "d-open"])
    _govern_browse(vault, "external")
    with library_scope():
        first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1)
        second = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1, cursor=first["next_cursor"])
        last = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1, cursor=second["next_cursor"])

    assert _paths(first) + _paths(second) + _paths(last) == [f"{_BULK}/{name}.md" for name in (
        "a-open", "c-open", "d-open",
    )]
    assert "outcome" not in first and "outcome" not in last
    assert "partial" in second["outcome"] and "diagnostics" not in second
    assert "Rename files with unsafe names" in second["outcome"]
    assert last["next_cursor"] is None


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
@pytest.mark.parametrize(("selector", "readable_sibling"), [
    pytest.param(None, True, id="ungoverned"),
    pytest.param(_PATH_SCOPE, True, id="path-scope"),
    pytest.param(_TAG_SCOPE, True, id="tag-scope"),
    pytest.param(_PATH_SCOPE, False, id="only-unreadable-file"),
    pytest.param(_TAG_SCOPE, False, id="only-unreadable-file-under-mixed-policy"),
])
def test_owner_browse_reports_a_file_already_unreadable_when_the_call_starts(
    vault: Path, selector: str | None, readable_sibling: bool,
) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a-locked", "z-note"] if readable_sibling else ["a-locked"])
    if selector is not None:
        _govern_browse(vault, "external", selector)
    if selector == _TAG_SCOPE and not readable_sibling:
        _deny_unrelated_folder_to_owner(vault)
    expected = [f"{_BULK}/z-note.md"] if readable_sibling else []
    locked = vault / _BULK / "a-locked.md"
    try:
        locked.chmod(0)
        with library_scope():
            whole = commands.op_list_directory(vault, path=_BULK)
            page = commands.op_browse_memory(vault, path=_BULK, mode="list")
            overview = commands.op_browse_memory(vault, path=_BULK)
        assert overview["totals"]["files"] == len(expected)
        assert any("partial" in warning for warning in overview["warnings"])
        for listing in (whole, page):
            assert _paths(listing) == expected
            assert "partial" in listing["outcome"]
            assert "Rename" not in listing["outcome"]
            if selector is not None:
                assert "diagnostics" not in listing
    finally:
        locked.chmod(0o644)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
@pytest.mark.parametrize("selector", [_PATH_SCOPE, _TAG_SCOPE], ids=["path-scope", "tag-scope"])
def test_an_owner_policy_denial_does_not_count_as_a_read_failure(vault: Path, selector: str) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["z-note", "a-secret", "b／name-secret"])
    _govern_browse(vault, "owner", selector)
    locked = vault / _BULK / "a-secret.md"
    for path in (locked, vault / _BULK / "b／name-secret.md"):
        path.write_text("---\ntype: note\ntags: [secret]\n---\n\nPrivate note.\n", encoding="utf-8")
    try:
        locked.chmod(0)
        with library_scope():
            whole = commands.op_list_directory(vault, path=_BULK)
            page = commands.op_browse_memory(vault, path=_BULK, mode="list")
            overview = commands.op_browse_memory(vault, path=_BULK)
        for listing in (whole, page):
            assert _paths(listing) == [f"{_BULK}/z-note.md"]
            assert "outcome" not in listing and "diagnostics" not in listing
        assert overview["totals"]["files"] == 1
        assert not overview["warnings"]
        (vault / _BULK / "z-note.md").unlink()
        with library_scope(), pytest.raises(ValueError, match="NOT_FOUND"):
            commands.op_browse_memory(vault, path=_BULK)
    finally:
        locked.chmod(0o644)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
@pytest.mark.parametrize("governed", [False, True])
def test_an_unreadable_selected_entry_does_not_hide_the_next_page(
    vault: Path, monkeypatch: pytest.MonkeyPatch, governed: bool,
) -> None:
    from evermatter import reserved_paths
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a-open", "b-open"])
    if governed:
        governance = vault / "Knowledge Base" / "_Governance"
        (governance / "scopes").mkdir(parents=True, exist_ok=True)
        (governance / "rules").mkdir(parents=True, exist_ok=True)
        (governance / "scopes" / "secret.yaml").write_text(
            'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\npaths: ["Notes/Bulk/*-secret.md"]\n',
            encoding="utf-8",
        )
        (governance / "rules" / "secret-external.yaml").write_text(
            'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
            "audience: external\nceiling: 0\n", encoding="utf-8",
        )
    locked = vault / _BULK / "a-open.md"
    list_tree = reserved_paths.list_generic_tree

    def list_after_permissions_change(root, path, *, select, **kwargs):
        def lock_after_selection(candidates):
            chosen = select(candidates)
            locked.chmod(0)
            return chosen

        return list_tree(root, path, select=lock_after_selection, **kwargs)

    try:
        with monkeypatch.context() as patch, library_scope():
            patch.setattr(reserved_paths, "list_generic_tree", list_after_permissions_change)
            first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1)
    finally:
        locked.chmod(0o644)

    if governed:
        assert _paths(first) == [f"{_BULK}/b-open.md"]
        assert "diagnostics" not in first
        assert "partial" in first["outcome"]
        assert first["truncated"] is False
        assert first["next_cursor"] is None
        return

    assert first["entries"] == []
    assert [entry["name"] for entry in first["diagnostics"]["skipped_entries"]] == [locked.name]
    assert first["truncated"] is True
    assert first["next_cursor"]

    with library_scope():
        second = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1, cursor=first["next_cursor"])

    assert _paths(second) == [f"{_BULK}/b-open.md"]
    assert second["next_cursor"] is None


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
def test_a_refused_name_is_counted_on_one_page_when_the_cursor_stops_short(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page whose last entry could not be shown resumes before it, so a page that counted the refused names up to
    that entry made the next page count them again."""
    from evermatter import reserved_paths
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["a-open", "b:draft", "c-open", "d-open"])
    _govern_browse(vault, "external")
    locked = vault / _BULK / "c-open.md"
    list_tree = reserved_paths.list_generic_tree

    def list_after_permissions_change(root, path, *, select, **kwargs):
        def lock_after_selection(candidates):
            chosen = select(candidates)
            locked.chmod(0)
            return chosen

        return list_tree(root, path, select=lock_after_selection, **kwargs)

    try:
        with monkeypatch.context() as patch, library_scope():
            patch.setattr(reserved_paths, "list_generic_tree", list_after_permissions_change)
            first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=2)
    finally:
        locked.chmod(0o644)
    pages = [first]
    with library_scope():
        while pages[-1]["next_cursor"]:
            pages.append(commands.op_browse_memory(
                vault, path=_BULK, mode="list", limit=2, cursor=pages[-1]["next_cursor"],
            ))

    counted = [page.get("outcome", "").count("leaves out 1 entry whose name breaks") for page in pages]
    assert sum(counted) == 1, pages
    assert "b:draft" not in str(pages)


def test_a_cursor_from_another_listing_is_refused(vault: Path) -> None:
    _write_notes(vault, ["one", "two", "three"])
    cursor = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=1)["next_cursor"]

    with pytest.raises(ValueError, match="INVALID_CURSOR"):
        commands.op_browse_memory(vault, path="Knowledge Base/Notes", mode="list", cursor=cursor)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
@pytest.mark.parametrize("recursive", [False, True])
def test_an_unreadable_directory_does_not_hide_its_readable_siblings(vault: Path, recursive: bool) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["open"])
    locked = vault / _BULK / "locked"
    locked.mkdir()
    # Establish the identity catalogue before changing the child's read permissions.
    with library_scope():
        commands.op_browse_memory(vault, path=_BULK, mode="list")
    locked.chmod(0)
    try:
        with library_scope():
            result = commands.op_browse_memory(vault, path=_BULK, mode="list", recursive=recursive)
    finally:
        locked.chmod(0o700)

    assert _paths(result) == [f"{_BULK}/open.md"]
    assert [entry["name"] for entry in result["diagnostics"]["skipped_entries"]] == [locked.name]


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX read permissions")
def test_recursive_browse_only_reports_failed_directories_on_their_own_page(vault: Path) -> None:
    from evermatter.governance.principal import library_scope

    _write_notes(vault, ["open"])
    locked = [vault / _BULK / name for name in ("closed-a", "closed-b", "closed-c")]
    for path in locked:
        path.mkdir()
    with library_scope():
        commands.op_browse_memory(vault, path=_BULK, mode="list")
        for path in locked:
            path.chmod(0)
        try:
            skipped = []
            entries = []
            cursor = None
            for _ in range(4):
                reply = commands.op_browse_memory(vault, path=_BULK, mode="list", recursive=True, limit=1, cursor=cursor)
                failed_here = [entry["name"] for entry in reply.get("diagnostics", {}).get("skipped_entries", [])]
                assert len(failed_here) + len(reply["entries"]) == 1
                skipped.extend(failed_here)
                entries.extend(_paths(reply))
                cursor = reply["next_cursor"]
        finally:
            for path in locked:
                path.chmod(0o700)

    assert skipped == [path.name for path in locked]
    assert entries == [f"{_BULK}/open.md"]
    assert cursor is None


def test_withheld_entries_neither_shorten_a_page_nor_appear_in_a_cursor(vault: Path) -> None:
    _write_notes(vault, ["a-open", "b-secret", "c-open", "d-secret", "e-open", "f-open", "g-secret", "h-open"])
    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "secret.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\npaths: ["Notes/Bulk/*-secret.md"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "secret-external.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        "audience: external\nceiling: 0\n",
        encoding="utf-8",
    )

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=4)
        second = commands.op_browse_memory(
            vault, path=_BULK, mode="list", limit=4, cursor=first["next_cursor"]
        )

    names = [Path(path).stem for path in _paths(first) + _paths(second)]
    assert names == ["a-open", "c-open", "e-open", "f-open", "h-open"]
    assert len(first["entries"]) == 4
    resumed_after = list_directory.decode_cursor(first["next_cursor"], _BULK, False)
    assert "secret" not in resumed_after[2]


def test_the_owners_page_and_cursor_skip_a_page_whose_deletion_is_pending(vault: Path) -> None:
    """The owner's leaf filters nothing, but egress drops a page being deleted.

    A cursor built from that page would name it to a client that never received it.
    """
    from evermatter.governance import lifecycle

    _write_notes(vault, ["a-open", "b-secret", "c-open", "d-open"])
    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "secret.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\npaths: ["Notes/Bulk/*-secret.md"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "secret-external.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        "audience: external\nceiling: 0\n",
        encoding="utf-8",
    )
    # Governed, so the deletion writes the tombstone that egress honours.
    lifecycle.begin_deletion(
        vault, source_rel=f"{_BULK}/b-secret.md", trash_rel="Knowledge Base/_trash/b-secret.md"
    )

    # The local owner holds whole-corpus authority, so the leaf withholds nothing.
    with request_scope(owner_principal(surface="cli")):
        first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=2)

    assert [Path(path).stem for path in _paths(first)] == ["a-open", "c-open"]
    assert list_directory.decode_cursor(first["next_cursor"], _BULK, False)[2] == f"{_BULK}/c-open.md"


@pytest.mark.skipif(os.name != "posix", reason="counts reads on the POSIX held filesystem")
def test_a_page_reads_only_its_entries_and_one_authorized_lookahead(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import _held_fs_posix

    _write_notes(vault, [f"note-{index:03d}" for index in range(60)])
    reads: list[str] = []
    real_read = _held_fs_posix.PosixHeldFilesystem.read

    def counted_read(self, file, **kwargs):
        reads.append(file.name)
        return real_read(self, file, **kwargs)

    monkeypatch.setattr(_held_fs_posix.PosixHeldFilesystem, "read", counted_read)

    limit = 10
    page = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=limit)

    assert len(page["entries"]) == limit
    assert set(reads) <= {f"note-{index:03d}.md" for index in range(limit + 1)}
    assert len(reads) <= 2 * limit + 1


def test_denied_lookahead_cannot_reveal_a_further_page_or_hide_a_later_allowed_entry(vault: Path) -> None:
    _write_notes(vault, ["a-open", "b-open", "c-denied"])
    (vault / _BULK / "c-denied.md").write_text("---\ncontainer_member: forged\n---\n")

    with request_scope(owner_principal()):
        final = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=2)
        assert final["truncated"] is False
        assert final["next_cursor"] is None
        _write_notes(vault, ["d-open"])
        first = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=2)
        assert first["truncated"] is True
        second = commands.op_browse_memory(vault, path=_BULK, mode="list", limit=2, cursor=first["next_cursor"])
    assert [Path(path).stem for path in _paths(first) + _paths(second)] == ["a-open", "b-open", "d-open"]
