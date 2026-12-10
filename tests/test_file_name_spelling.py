"""A note whose file name holds a character that NFKC changes can be read, edited, observed and listed.

Full-width brackets and punctuation (`（RRF）`), and a decomposed (NFD) name copied from a Mac,
stay in a file name as they were typed. Every door that opens a page by its path used to turn
the name into its NFKC form first, so a note named that way read fine but could not take an
edit or an observation, and one such file made its whole folder fail to list. Trashing a note
also follows its physical name, as reading it does.
"""

from __future__ import annotations

import os
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path

import pytest

from evermatter import commands, delete_file
from evermatter import vault as vault_module
from evermatter.governance import lifecycle
from evermatter.governance.principal import library_scope

INSIGHTS = "Knowledge Base/Notes/Insights"
FAILURES = "Knowledge Base/Notes/Failures"
SEED_PAGE = "rrf-fusion-beats-score-normalization.md"
FULLWIDTH_BRACKETS = "検索の気づき（RRF）.md"
FAILURE_BODY = (
    "## Observations\n\n- [finding] The cold start stampedes the cache.\n\n"
    "## Relations\n\n- supports [[Knowledge Base/Notes/Failures/cache-stampede-on-cold-start]]\n"
)
DECOMPOSED_KANA = unicodedata.normalize("NFD", "データ品質の失敗.md")


def _copy_page_as(vault: Path, folder: str, name: str) -> str:
    """Copy a fixture note under `name` and return its vault-relative path."""
    shutil.copyfile(vault / INSIGHTS / SEED_PAGE, vault / folder / name)
    return f"{folder}/{name}"


def _decomposed_page(vault: Path) -> str:
    rel = _copy_page_as(vault, FAILURES, DECOMPOSED_KANA)
    composed = vault / FAILURES / unicodedata.normalize("NFC", DECOMPOSED_KANA)
    if composed.exists():
        pytest.skip("requires a Unicode-normalization-sensitive filesystem")
    return rel


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def test_a_note_named_with_fullwidth_brackets_takes_an_observation(vault: Path) -> None:
    rel = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)

    commands.op_observe_memory(
        vault, path=rel, category="finding", content="The fused rank held on a second corpus."
    )

    assert "The fused rank held on a second corpus." in (vault / rel).read_text(encoding="utf-8")
    assert unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS) not in _names(vault / INSIGHTS)


def test_a_note_named_with_fullwidth_brackets_takes_a_section_edit(vault: Path) -> None:
    rel = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)

    commands.op_edit_memory(
        vault,
        path=rel,
        why="record a follow-up",
        operation={
            "kind": "edit_section",
            "heading": "Follow-up",
            "new_string": "Checked again on a second corpus.",
            "create_missing": True,
        },
    )

    assert "Checked again on a second corpus." in (vault / rel).read_text(encoding="utf-8")
    assert unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS) not in _names(vault / INSIGHTS)


def test_a_folder_lists_a_note_named_with_fullwidth_brackets(vault: Path) -> None:
    _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)

    listed = commands.op_list_directory(vault, path=INSIGHTS)

    names = [entry["name"] for entry in listed["entries"]]
    assert FULLWIDTH_BRACKETS in names
    assert SEED_PAGE in names


def test_an_edit_refuses_a_directory_path_beside_an_equivalent_page_name(vault: Path) -> None:
    rel = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)
    folder = f"{INSIGHTS}/{unicodedata.normalize('NFKC', FULLWIDTH_BRACKETS)}"
    (vault / folder).mkdir()
    before = (vault / rel).read_bytes()

    with pytest.raises(ValueError, match="NOT_FOUND"):
        commands.op_edit_memory(vault, path=folder, why="add a follow-up", operation={
            "kind": "edit_section", "heading": "Follow-up", "new_string": "Another finding.", "create_missing": True,
        })

    assert (vault / rel).read_bytes() == before


def test_browse_overview_measures_each_page_using_its_listed_name(vault: Path) -> None:
    folder = f"{INSIGHTS}/Archive"
    (vault / folder).mkdir()
    spellings = (FULLWIDTH_BRACKETS, unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS))
    for name, size in zip(spellings, (24, 72), strict=True):
        (vault / folder / name).write_bytes(b"Content " * (size // 8))

    reply = commands.op_browse_memory(vault, path=folder)

    assert reply["totals"]["markdown"] == 2
    assert {row["path"]: row["bytes"] for row in reply["largest"]} == dict(zip(spellings, (24, 72), strict=True))


def test_a_decomposed_name_takes_a_write_at_the_path_that_read_returned(vault: Path) -> None:
    rel = _decomposed_page(vault)
    composed_rel = unicodedata.normalize("NFC", rel)
    read_path = commands.op_read_memory(vault, path=composed_rel)["path"]

    commands.op_observe_memory(
        vault, path=read_path, category="finding", content="The decomposed name kept its spelling."
    )

    assert _names(vault / FAILURES).count(DECOMPOSED_KANA) == 1
    assert unicodedata.normalize("NFC", DECOMPOSED_KANA) not in _names(vault / FAILURES)
    assert "The decomposed name kept its spelling." in (vault / rel).read_text(encoding="utf-8")


def test_moving_a_fullwidth_named_note_onto_its_own_path_renames_it_to_the_nfkc_spelling(vault: Path) -> None:
    rel = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)

    moved = commands.op_move_file(vault, old_path=rel, new_path=rel)

    nfkc_name = unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS)
    assert moved["new_path"] == f"{INSIGHTS}/{nfkc_name}"
    assert nfkc_name in _names(vault / INSIGHTS)
    assert FULLWIDTH_BRACKETS not in _names(vault / INSIGHTS)


def test_renaming_a_note_within_its_folder_keeps_the_folders_spelling(vault: Path) -> None:
    requested = f"{INSIGHTS}/Planning（draft）"
    other = unicodedata.normalize("NFKC", requested)
    (vault / requested).mkdir()
    (vault / other).mkdir()
    source = _copy_page_as(vault, requested, FULLWIDTH_BRACKETS)

    moved = commands.op_move_file(vault, old_path=source, new_path=source)

    name = unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS)
    assert moved["new_path"] == f"{requested}/{name}"
    assert _names(vault / requested) == [name]
    assert _names(vault / other) == []


def test_a_move_does_not_create_an_ambiguous_spelling_of_another_page(vault: Path) -> None:
    target = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)
    start = f"{INSIGHTS}/{SEED_PAGE}"
    original = (vault / target).read_bytes()

    with pytest.raises(ValueError, match="DEST_EXISTS: destination already exists"):
        commands.op_move_file(vault, old_path=start, new_path=target)

    assert (vault / start).is_file() and (vault / target).read_bytes() == original
    assert not (vault / unicodedata.normalize("NFKC", target)).exists()


def test_a_title_with_fullwidth_punctuation_gets_a_name_that_nfkc_leaves_alone(vault: Path) -> None:
    title = "検索の失敗：再現（２回目）！"

    created = commands.op_remember(
        vault, title=title, content=FAILURE_BODY, note_type="failure", suggestions=False
    )

    rel = created["path"]
    name = rel.rsplit("/", 1)[-1]
    assert unicodedata.normalize("NFKC", name) == name
    assert (vault / rel).is_file()
    assert commands.op_read_memory(vault, path=rel)["frontmatter"]["title"] == title
    commands.op_observe_memory(
        vault, path=rel, category="finding", content="A second look found the same stampede."
    )
    assert name in [entry["name"] for entry in commands.op_list_directory(vault, path=FAILURES)["entries"]]


def test_a_second_save_of_a_title_is_numbered_beside_an_older_file_named_with_fullwidth_brackets(
    vault: Path,
) -> None:
    # An earlier build named the first note by the title as typed, full-width brackets included.
    older = _copy_page_as(vault, FAILURES, "検索の失敗（再現）.md")

    created = commands.op_remember(
        vault, title="検索の失敗（再現）", content=FAILURE_BODY, note_type="failure", suggestions=False
    )

    # Two names with one NFKC form in a folder make both notes answer AMBIGUOUS_PATH.
    assert created["path"] == f"{FAILURES}/検索の失敗(再現)-2.md"
    assert commands.op_read_memory(vault, path=older)["path"] == older
    assert commands.op_read_memory(vault, path=created["path"])["path"] == created["path"]


def test_a_move_to_a_name_whose_nfkc_form_adds_a_folder_is_refused(vault: Path) -> None:
    rel = f"{INSIGHTS}/{SEED_PAGE}"

    with pytest.raises(ValueError, match="INVALID_PATH"):
        commands.op_move_file(vault, old_path=rel, new_path=f"{INSIGHTS}/A／B.md")

    assert (vault / rel).is_file()
    assert not (vault / INSIGHTS / "A").exists()


def test_a_move_cannot_replace_the_requested_folder_with_its_compatibility_spelling(vault: Path) -> None:
    source = f"{INSIGHTS}/{SEED_PAGE}"
    requested = f"{INSIGHTS}/Planning（draft）"
    other = unicodedata.normalize("NFKC", requested)
    (vault / requested).mkdir()
    (vault / other).mkdir()

    with pytest.raises(ValueError, match="INVALID_PATH: choose a destination folder"):
        commands.op_move_file(vault, old_path=source, new_path=f"{requested}/destination.md")

    assert (vault / source).is_file()
    assert not list((vault / requested).iterdir()) and not list((vault / other).iterdir())


def test_a_note_open_uses_the_requested_folder_spelling(vault: Path) -> None:
    requested = f"{INSIGHTS}/Planning（draft）"
    other = unicodedata.normalize("NFKC", requested)
    (vault / requested).mkdir()
    (vault / other).mkdir()
    rel = _copy_page_as(vault, requested, "summary.md")
    other_rel = _copy_page_as(vault, other, "summary.md")
    _copy_page_as(vault, requested, "local（draft）.md")
    _copy_page_as(vault, other, "other.md")
    body = (vault / other_rel).read_text(encoding="utf-8") + "\nOther folder's draft.\n"
    (vault / other_rel).write_text(body, encoding="utf-8")

    names = {entry["name"] for entry in commands.op_list_directory(vault, path=requested)["entries"]}
    assert names == {"summary.md", "local（draft）.md"}
    read = commands.op_read_memory(vault, path=rel)
    assert "Other folder's draft." not in read["body"]
    commands.op_observe_memory(vault, path=rel, category="finding", content="Checked the requested draft.")

    assert "Checked the requested draft." in (vault / rel).read_text(encoding="utf-8")
    assert (vault / other_rel).read_text(encoding="utf-8") == body


def test_delete_refuses_both_spellings_of_ambiguous_leaves(vault: Path) -> None:
    requested = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)
    other = _copy_page_as(vault, INSIGHTS, unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS))
    before = {path: (vault / path).read_bytes() for path in (requested, other)}

    for path in before:
        with pytest.raises(ValueError, match="AMBIGUOUS_PATH"):
            commands.op_delete(vault, path=path, confirm=True)

    assert {path: (vault / path).read_bytes() for path in before} == before


def test_delete_previews_and_trashes_the_file_in_the_requested_folder(vault: Path) -> None:
    requested = f"{INSIGHTS}/Planning（draft）"
    other = unicodedata.normalize("NFKC", requested)
    (vault / requested).mkdir()
    (vault / other).mkdir()
    source = _copy_page_as(vault, requested, FULLWIDTH_BRACKETS)
    twin = _copy_page_as(vault, other, unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS))
    (vault / twin).write_text("Leave this folder's page here.\n", encoding="utf-8")
    kept_bytes = (vault / source).read_bytes()
    now = datetime.fromisoformat("2026-01-02T03:04:05")

    preview = delete_file.delete_file(vault, path=source, confirm=True, validate_only=True, now=now)
    result = delete_file.delete_file(vault, path=source, confirm=True, expected_hash=preview.content_hash, now=now)

    assert result.path == preview.result.path == source
    assert result.trash_path == preview.result.trash_path
    assert (vault / result.trash_path).read_bytes() == kept_bytes
    assert (vault / twin).read_text(encoding="utf-8") == "Leave this folder's page here.\n"
    assert not (vault / source).exists()

    occupied = (vault / source).with_name(unicodedata.normalize("NFKC", FULLWIDTH_BRACKETS))
    occupied.write_text("The original name is occupied.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="DEST_EXISTS"):
        commands.op_recover_from_trash(vault, trash_path=result.trash_path)
    occupied.unlink()

    restored = commands.op_recover_from_trash(vault, trash_path=result.trash_path)

    assert restored["restored_path"] == source
    assert (vault / source).read_bytes() == kept_bytes
    assert (vault / twin).read_text(encoding="utf-8") == "Leave this folder's page here.\n"


def test_delete_rollback_restores_the_original_spelling(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import graph_sync

    source = _copy_page_as(vault, INSIGHTS, FULLWIDTH_BRACKETS)
    before = (vault / source).read_bytes()

    def failed_checkpoint(_transition):
        raise OSError("temporary checkpoint write failure")

    monkeypatch.setattr(graph_sync.GraphLifecycleTransition, "publish_checkpoint", failed_checkpoint)
    with pytest.raises(ValueError, match="GRAPH_SYNC_CHECKPOINT_FAILED"):
        commands.op_delete(vault, path=source, confirm=True)

    assert (vault / source).read_bytes() == before
    assert not (vault / unicodedata.normalize("NFKC", source)).exists()


@pytest.mark.parametrize("nested_file_exists", [False, True])
def test_a_name_that_nfkc_turns_into_a_folder_path_is_not_addressable(vault: Path, nested_file_exists: bool) -> None:
    """A separator introduced by normalisation must never read or write another page."""
    rel = _copy_page_as(vault, INSIGHTS, "Ａ／Ｂ.md")
    before = (vault / rel).read_bytes()
    nested = vault / INSIGHTS / "A" / "B.md"
    if nested_file_exists:
        nested.parent.mkdir()
        nested.write_text("---\ntype: insight\n---\n\n## Observations\n\n- [note] A different note.\n", encoding="utf-8")
    nested_before = nested.read_bytes() if nested_file_exists else None
    with pytest.raises(ValueError, match="UNSAFE_NAME.*Rename the file on disk"):
        commands.op_read_memory(vault, path=rel)

    with pytest.raises(ValueError, match="UNSAFE_NAME.*Rename the file on disk"):
        commands.op_observe_memory(vault, path=rel, category="finding", content="A follow-up.")
    with pytest.raises(ValueError, match="UNSAFE_NAME.*Rename the file on disk"):
        commands.op_edit_memory(
            vault,
            path=rel,
            why="record a follow-up",
            operation={"kind": "edit_section", "heading": "Follow-up", "new_string": "A follow-up.", "create_missing": True},
        )

    assert (vault / rel).read_bytes() == before
    assert (nested.read_bytes() if nested.exists() else None) == nested_before
    with library_scope():
        listed = commands.op_list_directory(vault, path=INSIGHTS)
        names = {entry["name"] for entry in listed["entries"]}
        assert "Ａ／Ｂ.md" not in names and SEED_PAGE in names
        assert "partial" in listed["outcome"]
        assert listed["diagnostics"]["skipped_entries"] == [{
            "name": "Ａ／Ｂ.md", "path": rel, "code": "UNSAFE_NAME",
        }]
        assert "Some names must be renamed before Evermatter can read them. The overview is partial." in (
            commands.op_browse_memory(vault, path=INSIGHTS)["warnings"]
        )


def test_separator_variants_are_reported_as_unsafe_names(vault: Path) -> None:
    # Folding the leaves introduces components that the ordinary path parser refuses.
    names = ("／a.md", "a／／b.md", "a／..／b.md", "label ／ b.md")
    unsafe = {name: _copy_page_as(vault, INSIGHTS, name) for name in names}
    (vault / INSIGHTS / "a").mkdir()
    ordinary = [
        _copy_page_as(vault, INSIGHTS, "a.md"),
        _copy_page_as(vault, f"{INSIGHTS}/a", "b.md"),
        _copy_page_as(vault, INSIGHTS, "b.md"),
    ]

    with library_scope():
        for path in unsafe.values():
            with pytest.raises(ValueError, match="UNSAFE_NAME.*Rename the file on disk"):
                commands.op_read_memory(vault, path=path)
        listing = commands.op_list_directory(vault, path=INSIGHTS, recursive=True)

    assert set(ordinary) <= {entry["path"] for entry in listing["entries"]}
    assert "partial" in listing["outcome"]
    assert {entry["name"]: (entry["path"], entry["code"])
            for entry in listing["diagnostics"]["skipped_entries"]} == {
        name: (path, "UNSAFE_NAME") for name, path in unsafe.items()
    }


def test_separator_variants_of_reserved_paths_are_hidden(vault: Path) -> None:
    names = (
        "_Governance／private.md",
        "／_Governance／private.md",
        "Notes／..／_Governance／private.md",
        "_Governance／..／ordinary.md",
        "_Governance.／private.md",
    )
    protected = {_copy_page_as(vault, "Knowledge Base", name) for name in names}

    with library_scope():
        listing = commands.op_list_directory(vault, path="Knowledge Base")
        for path in protected:
            with pytest.raises(ValueError, match="NOT_FOUND"):
                commands.op_read_memory(vault, path=path)

    assert not protected.intersection(entry["path"] for entry in listing["entries"])
    assert "diagnostics" not in listing
    assert "outcome" not in listing


def test_a_filename_from_a_title_turns_fullwidth_punctuation_into_its_nfkc_form() -> None:
    # The full-width colon becomes the reserved colon, which the sanitiser then removes.
    assert vault_module.sanitize_title_filename("検索の気づき：再現（RRF）") == "検索の気づき 再現(RRF)"


def test_a_project_folder_named_with_fullwidth_brackets_is_refused_with_the_spelling_to_use() -> None:
    from evermatter.project_keys import InvalidProjectFolderError, require_portable_folder

    with pytest.raises(InvalidProjectFolderError) as refused:
        require_portable_folder("研究（2026）")
    assert "'研究(2026)'" in str(refused.value)


def test_a_filename_from_a_title_that_nfkc_leaves_alone_is_unchanged() -> None:
    assert vault_module.sanitize_title_filename("データ品質の失敗 Café") == "データ品質の失敗 Café"


def test_a_filename_stays_nfkc_stable_when_a_dropped_character_joins_a_mark_to_its_base() -> None:
    # U+200B sits between "e" and the combining acute accent; dropping it lets the two compose.
    name = vault_module.sanitize_title_filename("cafe​́ notes")

    assert unicodedata.normalize("NFKC", name) == name


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="requires unprivileged POSIX permissions",
)
@pytest.mark.parametrize("tombstoned", [False, True])
def test_one_unreadable_entry_does_not_hide_the_rest_of_its_folder(
    vault: Path, monkeypatch: pytest.MonkeyPatch, tombstoned: bool,
) -> None:
    locked = vault / INSIGHTS / "locked-note.md"
    locked.write_text("---\ntype: insight\n---\n\nbody\n", encoding="utf-8")
    if tombstoned:
        monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({f"{INSIGHTS}/{locked.name}"}))
    locked.chmod(0)
    try:
        with library_scope():
            listed = commands.op_list_directory(vault, path=INSIGHTS)
    finally:
        locked.chmod(0o644)

    names = [entry["name"] for entry in listed["entries"]]
    assert SEED_PAGE in names
    assert locked.name not in names
    if tombstoned:
        assert "outcome" not in listed and "diagnostics" not in listed
    else:
        assert [item["name"] for item in listed["diagnostics"]["skipped_entries"]] == [locked.name]
        assert listed["outcome"].startswith("This listing is partial")
        assert "skipped_entries" not in listed["outcome"]
