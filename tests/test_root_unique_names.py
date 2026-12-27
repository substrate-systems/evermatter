"""In a `root` vault a title-derived page name is held once across the vault, and `nested` keeps its per-folder rule.

Each test runs a writer entry point against a vault that has the `root` layout, as `test_root_writers.py`
does. The names are what a person sees in the file list and what a bare link resolves by, so a test reads
the file names on disk, not the helper that chose them.
"""

from __future__ import annotations

import datetime as dt
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from test_artifact_census_publication import _withhold_from_external
from test_vault_store_readers import EXTERNAL

from evermatter import (
    adoption_run,
    commands,
    curation,
    find,
    lexstore,
    memory_refs,
    relocate,
    title_occupancy,
    vault,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope
from tests.conftest import FIXTURE_VAULT, bind_root_vault, initialize_vault_state_offline

KB = "Knowledge Base"
UNIT = "## Observations\n\n- [finding] The runbook lists the restart order.\n"
BYTE_CAP = 200


@pytest.fixture
def root_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dest = tmp_path / "rootvault"
    shutil.copytree(FIXTURE_VAULT / KB, dest, ignore=shutil.ignore_patterns("Notes"))
    shutil.move(dest / "_Schema", dest / ".exomem" / "schema")
    bind_root_vault(dest, monkeypatch)
    initialize_vault_state_offline(dest, source="root unique names fixture")
    return dest


def _write(vault: Path, title: str, note_type: str = "procedure", **kwargs: object) -> str:
    with library_scope():
        return commands.op_remember(vault, content=UNIT, status="draft", title=title, note_type=note_type, **kwargs)["path"]


def test_titles_that_differ_only_in_case_take_numbers_across_areas(root_vault: Path) -> None:
    """Two areas held `Churn cause` and `churn cause`, and a bare link to either name was ambiguous."""
    first = _write(root_vault, "Churn cause")
    second = _write(root_vault, "churn cause", note_type="insight")
    third = _write(root_vault, "Churn cause", note_type="insight")

    assert [first, second, third] == [
        "Procedures/Churn cause.md",
        "Insights/churn cause (2).md",
        "Insights/Churn cause (3).md",
    ]


def test_a_link_to_each_numbered_page_resolves_to_its_one_file(root_vault: Path) -> None:
    """The point of a vault-wide name: `[[Name]]` reaches a single file, whichever area holds it."""
    from evermatter.vault import WikilinkResolver

    pages = [_write(root_vault, "Retry budget"), _write(root_vault, "retry budget", note_type="insight")]
    resolver = WikilinkResolver(root_vault)

    for page in pages:
        found = resolver.obsidian_match(Path(page).stem)
        assert found is not None and found.path == page


def test_a_hidden_namesake_cannot_change_a_restricted_writers_name_or_link(root_vault: Path) -> None:
    visible = _write(root_vault, "Restart plan")
    withheld = ("Procedures/Sensor plan.md", "Insights/Restart plan.md")
    _withhold_from_external(root_vault, *withheld)
    identity = "132e25a3-88af-44cc-afff-95db379b7508"
    authored = f"Follow [[{visible.removesuffix('.md')}]]."
    # Give the fixture local create authority while keeping the external audience's release filter.
    writer = replace(EXTERNAL, administrative_ingress=True)

    with request_scope(writer):
        before = title_occupancy.TitleCheck(root_vault, None, title="Sensor plan", identity=identity)
        first_path = before.unique_page_path(root_vault / "Insights", "Sensor plan")
        first_link, _ = vault.normalize_body_wikilinks(authored, root_vault)

    for path in withheld:
        hidden = root_vault / path
        hidden.parent.mkdir(parents=True, exist_ok=True)
        hidden.write_text("---\ntags: [secret]\n---\n# Withheld\n", encoding="utf-8")
    find.clear_cache()

    with request_scope(writer):
        can_link = vault.writer_link_visibility(root_vault)
        assert can_link is not None and all(not can_link(path) for path in withheld)
        after = title_occupancy.TitleCheck(root_vault, None, title="Sensor plan", identity=identity)
        assert after.unique_page_path(root_vault / "Insights", "Sensor plan") == first_path
        assert vault.normalize_body_wikilinks(authored, root_vault)[0] == first_link == authored
    assert first_path.name == "Sensor plan (afff95db379b7508).md"


def _names(vault: Path, area: str) -> set[str]:
    return {path.name for path in (vault / area).glob("*.md")}


def test_every_character_a_name_removes_gives_the_same_name_so_each_page_is_numbered(root_vault: Path) -> None:
    """A title that differs from another only in a character the file name drops must not make a second `before after.md`."""
    removed = list('<>:"/\\|?*#[]^`')
    areas = ["procedure", "insight"]
    for index, character in enumerate(removed):
        _write(root_vault, f"before{character}after", note_type=areas[index % 2])

    names = sorted(_names(root_vault, "Procedures") | _names(root_vault, "Insights"))
    expected = ["before after.md", *(f"before after ({number}).md" for number in range(2, len(removed) + 1))]
    assert names == sorted(expected)


def test_a_leading_dot_is_dropped_and_the_name_is_still_held_once(root_vault: Path) -> None:
    """A name that starts with a dot is hidden by Obsidian, so it loses the dots; the plain title then collides."""
    assert _write(root_vault, "..draft plan") == "Procedures/draft plan.md"
    assert _write(root_vault, "draft plan", note_type="insight") == "Insights/draft plan (2).md"


def test_a_multibyte_title_at_the_byte_cap_shrinks_to_fit_its_number(root_vault: Path) -> None:
    """The number counts toward the 200-byte cap, so the title part is cut at a character, not the file name at a byte."""
    title = "é" * 150
    first = _write(root_vault, title)
    second = _write(root_vault, title, note_type="insight")

    assert first == "Procedures/" + "é" * 98 + ".md"
    assert second == "Insights/" + "é" * 96 + " (2).md"
    assert all(len(Path(page).name.encode()) <= BYTE_CAP for page in (first, second))


def test_an_explicit_slug_keeps_its_per_folder_rule(root_vault: Path) -> None:
    """A caller who pins a slug links to it by that name: the same slug is allowed in two areas and takes `-2` in the same folder."""
    pages = [
        _write(root_vault, "Churn cause", slug="churn-cause"),
        _write(root_vault, "Churn cause", note_type="insight", slug="churn-cause"),
        _write(root_vault, "Churn cause", slug="churn-cause"),
    ]

    assert pages == ["Procedures/churn-cause.md", "Insights/churn-cause.md", "Procedures/churn-cause-2.md"]


def test_a_nested_vault_keeps_the_per_folder_dash_number(tmp_path: Path) -> None:
    """Only a `root` vault counts a name across the vault: `nested` allows a name in each folder and numbers with `-2`."""
    nested = tmp_path / "nestedvault"
    shutil.copytree(FIXTURE_VAULT, nested)
    initialize_vault_state_offline(nested, source="nested names fixture")

    pages = [
        _write(nested, "Churn cause"),
        _write(nested, "Churn cause", note_type="insight"),
        _write(nested, "Churn cause"),
    ]

    leaves = [page.removeprefix(f"{KB}/Notes/") for page in pages]
    assert leaves == ["Procedures/Churn cause.md", "Insights/Churn cause.md", "Procedures/Churn cause-2.md"]


def test_a_page_restored_from_trash_into_a_held_name_takes_a_number(root_vault: Path) -> None:
    """The trash holds no name, so a new page may take the freed name; the restored page then numbers, as a new page would."""
    with library_scope():
        original = _write(root_vault, "Retry budget")
        trashed = commands.op_delete(root_vault, path=original, confirm=True, force_orphan=True)
        reused = _write(root_vault, "Retry budget", note_type="insight")
        assert reused == "Insights/Retry budget.md"

        recovered = commands.op_recover_from_trash(root_vault, trash_path=trashed["trash_path"])

    assert recovered["restored_path"] == "Procedures/Retry budget (2).md"
    assert (root_vault / recovered["restored_path"]).is_file()


@pytest.mark.parametrize("namesake", [False, True], ids=["alone", "beside-a-withheld-namesake"])
def test_a_restricted_restore_names_the_page_the_same_whether_a_withheld_page_holds_its_name(
    root_vault: Path, namesake: bool
) -> None:
    """A ` (2)` given to a restricted caller would say that a page it cannot see holds the name."""
    with library_scope():
        original = _write(root_vault, "Retry budget")
        identity = memory_refs.identity_from_markdown((root_vault / original).read_text(encoding="utf-8"))
        trashed = commands.op_delete(root_vault, path=original, confirm=True, force_orphan=True)
        if namesake:
            assert _write(root_vault, "Retry budget", note_type="insight") == "Insights/Retry budget.md"
    _withhold_from_external(root_vault, "Insights/Retry budget.md")

    with request_scope(replace(EXTERNAL, administrative_ingress=True)):
        recovered = commands.op_recover_from_trash(root_vault, trash_path=trashed["trash_path"])

    assert recovered["restored_path"] == f"Procedures/Retry budget ({identity.replace('-', '')[-16:]}).md"
    assert (root_vault / recovered["restored_path"]).is_file()


def test_a_restore_to_a_path_the_caller_chose_keeps_its_refusal(root_vault: Path) -> None:
    """A `restore_path` is the caller's own name for the page, so a held path is refused rather than renamed."""
    with library_scope():
        original = _write(root_vault, "Retry budget")
        trashed = commands.op_delete(root_vault, path=original, confirm=True, force_orphan=True)
        _write(root_vault, "Retry budget")

        with pytest.raises(ValueError, match="DEST_EXISTS"):
            commands.op_recover_from_trash(
                root_vault, trash_path=trashed["trash_path"], restore_path="Procedures/Retry budget.md"
            )


def test_an_import_plan_gives_same_titled_notes_of_different_areas_numbers_the_leaf_keeps(root_vault: Path) -> None:
    """The plan freezes each note's name and the note leaf must land there, or the import fails as stale."""
    from evermatter import adoption_plan
    from evermatter import note as note_module

    destinations = adoption_plan.Destinations(root_vault)
    day = "2026-07-14"
    planned = [
        adoption_plan.plan_note(
            root_vault, {"title": "Entry"}, "# Entry\n\nText.\n", {"note_type": kind}, destinations=destinations, date_iso=day
        )
        for kind in ("insight", "procedure", "insight")
    ]

    assert [note["target_path"] for note in planned] == [
        "Insights/Entry.md",
        "Procedures/Entry (2).md",
        "Insights/Entry (3).md",
    ]
    for note in planned:
        preflight = note_module.note(
            root_vault,
            validate_only=True,
            content=UNIT,
            note_type=note["note_type"],
            title=note["title"],
            status="draft",
            _name_number=note.get("name_number"),
            _path_date=day,
        )
        assert preflight.destination == note["target_path"]


def test_an_entity_takes_a_number_when_a_page_in_another_area_holds_its_name(root_vault: Path) -> None:
    """The entity writer names a page too, so a person called like a note must not make a second `Mira Okafor.md`."""
    note = _write(root_vault, "Mira Okafor")
    with library_scope():
        entity = commands.op_connect_memory(
            root_vault,
            operation="create-entity",
            entity_type="person",
            name="mira okafor",
            summary="Maintains the pump fleet.",
            why_in_kb="She owns the maintenance runbook.",
        )["path"]

    assert note == "Procedures/Mira Okafor.md"
    assert entity == "Entities/People/mira okafor (2).md"


def test_a_restricted_entity_writer_can_create_beside_a_withheld_namesake(root_vault: Path) -> None:
    namesake = "Entities/People/Rowan Vale.md"
    _withhold_from_external(root_vault, namesake)
    withheld = root_vault / namesake
    withheld.parent.mkdir(parents=True, exist_ok=True)
    withheld.write_text("---\ntype: person\ntitle: Rowan Vale\n---\n\nPrivate notes.\n", encoding="utf-8")
    authored = "New contact for pump maintenance."

    with request_scope(replace(EXTERNAL, administrative_ingress=True)):
        can_link = vault.writer_link_visibility(root_vault)
        assert can_link is not None and not can_link(namesake)
        result = commands.op_connect_memory(
            root_vault, operation="create-entity", entity_type="person", name="Rowan Vale",
            summary=authored, why_in_kb="This contact looks after the pump fleet.",
        )

    assert result["path"].startswith("Entities/People/Rowan Vale (")
    assert authored in (root_vault / result["path"]).read_text(encoding="utf-8")
    assert "Private notes." in withheld.read_text(encoding="utf-8")


def test_a_restricted_writer_keeps_the_extension_of_a_markdown_companion(root_vault: Path) -> None:
    folder = root_vault / "Sources/Articles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "table.pdf").write_bytes(b"attachment")
    (folder / "table.pdf.md").write_text("# Table notes\n", encoding="utf-8")
    authored = "Read [[Sources/Articles/table.pdf.md#Table notes|the notes]]."
    _withhold_from_external(root_vault, "Sources/Articles/table.pdf")

    with request_scope(replace(EXTERNAL, administrative_ingress=True)):
        assert vault.normalize_body_wikilinks(authored, root_vault) == (authored, [])


def test_a_page_in_an_unmanaged_folder_holds_no_name_in_file_mode(root_vault: Path) -> None:
    """The resolver walks the whole vault, so the name check counted a page in a folder that the record lists as unmanaged.

    The vault's own files are read-only input, and a note that a person never sees beside them took ` (2)` for nothing.
    """
    (root_vault / "_Schema" / "vault-layout.yaml").write_text("layout: root\nunmanaged:\n  - Personal\n", encoding="utf-8")
    (root_vault / "Personal").mkdir()
    (root_vault / "Personal" / "Plan.md").write_text("Held content.\n", encoding="utf-8")

    taken = _write(root_vault, "Plan", note_type="insight")
    second = _write(root_vault, "plan", note_type="insight")

    assert (taken, second) == ("Insights/Plan.md", "Insights/plan (2).md")


MAINTAIN = next(command for command in commands.PRODUCT_COMMANDS if command.name == "maintain_memory")
EDIT = next(command for command in commands.PRODUCT_COMMANDS if command.name == "edit_memory")
NAME_DRIFT = next(command for command in commands.COMMANDS if command.name == "inspect_name_drift")
RESTRICTED_WRITER = replace(EXTERNAL, administrative_ingress=True)


def _retitled(vault: Path, old_title: str, new_title: str, note_type: str = "procedure") -> str:
    """A page named after `old_title` whose frontmatter now says `new_title`: the file name has drifted."""
    path = _write(vault, old_title, note_type=note_type)
    page = vault / path
    text = page.read_text(encoding="utf-8")
    assert f"title: {old_title}" in text
    page.write_text(text.replace(f"title: {old_title}", f"title: {new_title}"), encoding="utf-8")
    find.clear_cache()
    return path


def _identity(vault: Path, path: str) -> str:
    identity = memory_refs.identity_from_markdown((vault / path).read_text(encoding="utf-8"))
    assert identity
    return identity


def _relocation(vault: Path, *pages: str) -> dict:
    return writer_lease.invoke_command(MAINTAIN, vault, mode="curation", curation_action="relocate", pages=list(pages))


def _apply(vault: Path, plan: dict) -> dict:
    return writer_lease.invoke_command(
        MAINTAIN, vault, mode="curation", curation_action="apply", run_id=plan["run_id"], plan_id=plan["plan_id"],
        expected_plan_fingerprint=plan["plan_fingerprint"], why="the file name follows the title",
    )


def _planned_moves(vault: Path, *pages: str, run_id: str | None = None) -> dict[str, str]:
    """The `from` and `to` of each move that a relocation of `pages`, or the stored plan `run_id`, holds."""
    plan = _relocation(vault, *pages) if run_id is None else writer_lease.invoke_command(
        MAINTAIN, vault, mode="curation", curation_action="preview", run_id=run_id)
    return {move["from"]: move["to"] for move in plan["summary"]["moves"]["shown"]}


@pytest.mark.parametrize("namesake", [False, True], ids=["alone", "beside-a-withheld-namesake"])
def test_a_restricted_relocation_names_the_page_the_same_whether_a_withheld_page_holds_the_title(
    root_vault: Path, namesake: bool
) -> None:
    """A ` (2)` given to a restricted caller would say that a page it cannot see already holds the title."""
    with library_scope():
        if namesake:
            assert _write(root_vault, "Retry budget", note_type="insight") == "Insights/Retry budget.md"
        page = _retitled(root_vault, "Old plan", "Retry budget")
        identity = _identity(root_vault, page)
    _withhold_from_external(root_vault, "Insights/Retry budget.md")

    with request_scope(RESTRICTED_WRITER):
        plan = _relocation(root_vault, page)

    # The caller reads the marker in both cases. The owner sees the name that the plan holds.
    assert [move["to"] for move in plan["summary"]["moves"]["shown"]] == ["[unavailable]"]
    with library_scope():
        moves = _planned_moves(root_vault, run_id=plan["run_id"])
    assert moves == {page: f"Procedures/Retry budget ({identity.replace('-', '')[-16:]}).md"}


LINKED_TITLE = "Review of [[Insights/Harbour budget]]"
PATH_TITLE = "Private/closed/plan.md"


@pytest.mark.parametrize("title", [LINKED_TITLE, PATH_TITLE], ids=["link", "path"])
@pytest.mark.parametrize("held", ["withheld", "absent"])
def test_a_restricted_caller_renames_no_page_whose_title_hides_something_from_them(
    root_vault: Path, held: str, title: str
) -> None:
    """The title names a hidden page. The new file name spelled that name in the plan of a rename, in the list of
    pages whose file name follows no title, and as the page's own name once the caller applied the plan."""
    with library_scope():
        if held == "withheld":
            assert _write(root_vault, "Harbour budget", note_type="insight") == "Insights/Harbour budget.md"
            (root_vault / "Private/closed").mkdir(parents=True)
            (root_vault / "Private/closed/plan.md").write_text("# Plan\n", encoding="utf-8")
        page = _write(root_vault, "Old plan", note_type="procedure")
        text = (root_vault / page).read_text(encoding="utf-8")
        assert "title: Old plan" in text
        (root_vault / page).write_text(
            text.replace("title: Old plan", f'title: "{title}"'), encoding="utf-8",
        )
        find.clear_cache()
        owners = _relocation(root_vault, page)
    _withhold_from_external(root_vault, "Insights/Harbour budget.md", "Private/**")

    with request_scope(RESTRICTED_WRITER):
        planned = _relocation(root_vault, page)
        listing = writer_lease.invoke_command(NAME_DRIFT, root_vault)
        with pytest.raises((OpError, ValueError)) as applied:
            _apply(root_vault, owners)
    row = next(row for row in listing["pages"] if row["current_name"] == "Old plan.md")
    assert row["code"] == relocate.NO_DESTINATION and "planned_name" not in row
    assert not planned["sealed"] and [refused["code"] for refused in planned["summary"]["refused"]["shown"]] == [
        relocate.NO_DESTINATION
    ]
    for shown in (listing, planned, applied.value):
        assert "Harbour" not in str(shown) and "closed" not in str(shown)
    assert egress.TITLE_NOT_READABLE in str(applied.value)
    assert (root_vault / page).is_file()
    with library_scope():
        assert _apply(root_vault, owners)["phase"] == "completed"
    assert not (root_vault / page).is_file()


def test_a_page_renamed_to_a_right_guess_of_its_hidden_title_answers_like_a_wrong_guess(root_vault: Path) -> None:
    """A caller can move a page. "Unchanged" for a page whose name follows its title confirmed the guess."""
    with library_scope():
        page = _write(root_vault, "Old plan", note_type="procedure")
        text = (root_vault / page).read_text(encoding="utf-8").replace("title: Old plan", f'title: "{LINKED_TITLE}"')
        note_type = relocate.note_types.Basis(root_vault).resolve("procedure").require()
        right = relocate.title_stem(root_vault, page, note_type, LINKED_TITLE)
        assert right and right != "Old plan"
        (root_vault / page).unlink()
    _withhold_from_external(root_vault, "Insights/Harbour budget.md", "Private/**")

    def answers(stem: str) -> str:
        named = (root_vault / page).with_name(f"{stem}.md")
        named.write_text(text, encoding="utf-8")
        find.clear_cache()
        with request_scope(RESTRICTED_WRITER):
            summary = _relocation(root_vault, named.relative_to(root_vault).as_posix())["summary"]
            listing = writer_lease.invoke_command(NAME_DRIFT, root_vault)
        named.unlink()
        rows = [(row.get("code"), row.get("reason")) for row in listing["pages"]]
        return str(([(row["code"], row["reason"]) for row in summary["refused"]["shown"]], summary["unchanged"], rows))

    assert answers(right) == answers("Old plan")



@pytest.mark.parametrize("title", [LINKED_TITLE, PATH_TITLE], ids=["link", "path"])
def test_a_restricted_caller_applies_no_plan_that_creates_a_page_with_a_title_they_do_not_read_whole(
    root_vault: Path, title: str
) -> None:
    """The preview of the owner's plan shows the marker in the title. The new page's file name spelled what it hides."""
    step = {"step_id": "s1", "kind": "create-note", "args": {
        "title": title, "note_type": "insight", "content": UNIT, "relation_disposition": "reviewed_none",
        "relation_review_reason": "The fixture has no page to relate it to."}}
    with library_scope():
        plan = writer_lease.invoke_command(
            MAINTAIN, root_vault, mode="curation", curation_action="propose",
            plan={"version": 1, "title": "Add a page", "steps": [step]},
        )
    _withhold_from_external(root_vault, "Insights/Harbour budget.md", "Private/**")

    with request_scope(RESTRICTED_WRITER), pytest.raises((OpError, ValueError)) as applied:
        _apply(root_vault, plan)
    assert egress.TITLE_NOT_READABLE in str(applied.value) and "arbour" not in str(applied.value)
    with library_scope():
        assert _apply(root_vault, plan)["phase"] == "completed"


def test_a_restricted_caller_still_applies_a_rename_whose_title_they_read_whole(root_vault: Path) -> None:
    with library_scope():
        page = _retitled(root_vault, "Old plan", "Retry budget")
    _withhold_from_external(root_vault, "Insights/**")

    with request_scope(RESTRICTED_WRITER):
        assert _apply(root_vault, _relocation(root_vault, page))["phase"] == "completed"
    assert not (root_vault / page).is_file()


def test_a_plan_of_the_owner_names_no_folder_that_a_restricted_caller_cannot_see(root_vault: Path, monkeypatch) -> None:
    """A stored plan can move a visible page to a folder that holds nothing the caller sees. The preview by its id
    printed that place."""
    with library_scope():
        page = _retitled(root_vault, "Old plan", "Retry budget")
        run_id = _relocation(root_vault, page)["run_id"]
    _withhold_from_external(root_vault, "Research/**")
    derived = curation.derived_summary

    def to_a_hidden_folder(plan):
        summary = derived(plan)
        for move in summary["moves"]["shown"]:
            move["to"] = "Research/Secret project/Retry budget.md"
        return summary

    monkeypatch.setattr(curation, "derived_summary", to_a_hidden_folder)
    with request_scope(RESTRICTED_WRITER):
        assert _planned_moves(root_vault, run_id=run_id) == {page: "[unavailable]"}


def test_a_restricted_relocation_in_a_nested_vault_shows_no_number(tmp_path: Path) -> None:
    """A `nested` vault numbers a name that any file of the folder holds, so the number would tell of a hidden page."""
    nested = tmp_path / "nestedvault"
    shutil.copytree(FIXTURE_VAULT, nested)
    initialize_vault_state_offline(nested, source="nested relocation fixture")
    with library_scope():
        hidden = _write(nested, "Retry budget", note_type="procedure")
        page = _retitled(nested, "Old plan", "Retry budget")
    _withhold_from_external(nested, hidden)

    with request_scope(RESTRICTED_WRITER):
        assert _planned_moves(nested, page) == {page: "[unavailable]"}


def test_a_restricted_relocation_keeps_the_name_of_a_page_with_no_identity(root_vault: Path) -> None:
    """Any suffix for a page with no identity would be made up, so the page stays as it is."""
    with library_scope():
        page = _retitled(root_vault, "Old plan", "Retry budget")
        text = (root_vault / page).read_text(encoding="utf-8")
        (root_vault / page).write_text(
            "".join(
                line
                for line in text.splitlines(keepends=True)
                if not line.startswith(tuple(f"{key}:" for key in memory_refs.IDENTITY_KEYS))
            ),
            encoding="utf-8",
        )
        assert memory_refs.identity_from_markdown((root_vault / page).read_text(encoding="utf-8")) is None
    find.clear_cache()

    with request_scope(RESTRICTED_WRITER):
        assert _planned_moves(root_vault, page) == {}


def test_a_relocation_numbers_a_title_that_a_page_in_another_folder_holds(root_vault: Path) -> None:
    """The rename took the per-folder rule, so a second `Retry budget.md` appeared beside the one in `Insights`."""
    with library_scope():
        held = _write(root_vault, "Retry budget", note_type="insight")
        first = _retitled(root_vault, "Old plan", "Retry budget")
        second = _retitled(root_vault, "Older plan", "Retry budget", note_type="insight")

        moves = _planned_moves(root_vault, first, second)

    assert held == "Insights/Retry budget.md"
    # The two pages that this plan renames are in different folders and take distinct names.
    assert moves == {
        first: "Procedures/Retry budget (2).md",
        second: "Insights/Retry budget (3).md",
    }


def test_a_nested_relocation_keeps_the_dash_number(tmp_path: Path) -> None:
    """Only a `root` vault numbers a relocated page ` (2)` and counts the vault: `nested` keeps `-2`."""
    nested = tmp_path / "nestedvault"
    shutil.copytree(FIXTURE_VAULT, nested)
    initialize_vault_state_offline(nested, source="nested relocation fixture")

    with library_scope():
        _write(nested, "Retry budget", note_type="insight")
        page = _retitled(nested, "Old plan", "Retry budget")

        assert _planned_moves(nested, page) == {page: f"{page.rsplit('/', 1)[0]}/Retry budget-2.md"}


def test_a_page_that_holds_its_numbered_name_keeps_it_in_a_relocation(root_vault: Path) -> None:
    """The page's own file name is free for it, or each relocation would number it again."""
    with library_scope():
        _write(root_vault, "Retry budget")
        numbered = _write(root_vault, "Retry budget", note_type="insight")

        assert numbered == "Insights/Retry budget (2).md"
        assert _planned_moves(root_vault, numbered) == {}


@pytest.mark.parametrize("namesake", [False, True], ids=["alone", "beside-a-withheld-namesake"])
def test_a_restricted_retitling_write_suggests_the_same_name_whether_a_withheld_page_holds_it(
    root_vault: Path, namesake: bool
) -> None:
    """The rename that a write suggests goes back to the writer, so a ` (2)` in it would name a withheld page."""
    with library_scope():
        page = _write(root_vault, "Early plan")
        identity = _identity(root_vault, page)
        if namesake:
            _write(root_vault, "Retry budget", note_type="insight")
    _withhold_from_external(root_vault, "Insights/Retry budget.md")

    with request_scope(RESTRICTED_WRITER):
        suggestion = writer_lease.invoke_command(
            EDIT,
            root_vault,
            path=page,
            operation={"kind": "patch_frontmatter", "field": "title", "value": "Retry budget"},
            why="the page was retitled",
            response_detail="full",
        )["structure_suggestion"]

    assert suggestion["planned_name"] == "[unavailable]"
    assert "Rename it with this call" in suggestion["outcome"] and identity[-12:] not in suggestion["outcome"]


ADOPTION_DAY = dt.date(2026, 7, 14)
JOURNAL_RULE = {"path": "Coll/Journal", "adopt_as": "note", "note_type": "insight"}


@pytest.fixture
def journal_vault(root_vault: Path) -> Path:
    """A `root` vault with a legacy folder outside its managed root, holding one Markdown file to adopt as a note."""
    (root_vault / "_Schema" / "vault-layout.yaml").write_text(
        "layout: root\nunmanaged:\n  - Coll\n", encoding="utf-8"
    )
    # Serving the vault again binds the process's managed root from the record, as the service does at start.
    vault.resolve_vault()
    journal = root_vault / "Coll" / "Journal"
    journal.mkdir(parents=True)
    (journal / "entry.md").write_text("---\ntitle: Entry\n---\n# Entry\n\nText.\n", encoding="utf-8")
    assert lexstore.get_store(root_vault).rebuild_atomic()
    return root_vault


def _plan_journal(vault: Path) -> tuple[str, dict]:
    run_id = adoption_run.start(vault, path="Coll", today=ADOPTION_DAY)["run_id"]
    adoption_run.select(vault, run_id=run_id, include=[JOURNAL_RULE])
    planned = adoption_run.plan(vault, run_id=run_id, today=ADOPTION_DAY)
    while planned.get("continuation"):
        planned = adoption_run.plan(vault, run_id=run_id, continuation=planned["continuation"], today=ADOPTION_DAY)
    return run_id, planned


def _apply_journal(vault: Path, run_id: str, plan_id: str) -> dict:
    applied = adoption_run.apply(vault, run_id=run_id, plan_id=plan_id, today=ADOPTION_DAY)
    while applied.get("continuation"):
        applied = adoption_run.apply(
            vault, run_id=run_id, plan_id=plan_id, continuation=applied["continuation"], today=ADOPTION_DAY
        )
    return applied


def _planned_note(planned: dict) -> dict:
    (item,) = planned["plan"]["items"]
    return item["note"]


@pytest.mark.parametrize("namesake", [False, True], ids=["alone", "beside-a-withheld-namesake"])
def test_a_restricted_adoption_names_its_note_the_same_whether_a_withheld_page_holds_the_title(
    journal_vault: Path, namesake: bool
) -> None:
    """A ` (2)` frozen into a restricted caller's plan would say that a page it cannot see holds the title."""
    if namesake:
        with library_scope():
            assert _write(journal_vault, "Entry", note_type="insight") == "Insights/Entry.md"
    _withhold_from_external(journal_vault, "Insights/Entry.md")

    with request_scope(RESTRICTED_WRITER):
        run_id, planned = _plan_journal(journal_vault)
        planned_note = _planned_note(planned)
        applied = _apply_journal(journal_vault, run_id, planned["plan"]["plan_id"])

    identity = planned_note["identity"]
    assert planned_note["target_path"] == f"Insights/Entry ({identity.replace('-', '')[-16:]}).md"
    assert "name_number" not in planned_note
    outcome = applied["outcomes"]["Coll/Journal/entry.md"]["note"]
    assert outcome["target_path"] == planned_note["target_path"]
    written = (journal_vault / outcome["target_path"]).read_text(encoding="utf-8")
    assert memory_refs.identity_from_markdown(written) == identity


@pytest.mark.parametrize("title", [LINKED_TITLE, PATH_TITLE], ids=["link", "path"])
def test_a_restricted_caller_imports_no_file_whose_title_hides_something_from_them(journal_vault: Path, title: str) -> None:
    """An import names the Source and the note after the title of the file, so both paths would show what it hides."""
    (journal_vault / "Coll/Journal/entry.md").write_text(f'---\ntitle: "{title}"\n---\n# Entry\n\nText.\n', encoding="utf-8")
    with library_scope():
        owners_run, owners = _plan_journal(journal_vault)
    _withhold_from_external(journal_vault, "Insights/Harbour budget.md", "Private/**")

    with request_scope(RESTRICTED_WRITER):
        with pytest.raises(adoption_run.AdoptionRunError) as applied:
            _apply_journal(journal_vault, owners_run, owners["plan"]["plan_id"])
        _run_id, planned = _plan_journal(journal_vault)
    assert planned["plan"]["items"] == []
    assert egress.TITLE_NOT_READABLE in str(applied.value) and egress.TITLE_NOT_READABLE in str(planned)
    assert "arbour" not in str(applied.value) and "arbour" not in str(planned)
    with library_scope():
        outcome = _apply_journal(journal_vault, owners_run, owners["plan"]["plan_id"])["outcomes"]["Coll/Journal/entry.md"]
    assert (journal_vault / outcome["note"]["target_path"]).is_file()


def test_the_owner_applies_the_plan_that_a_restricted_caller_made(journal_vault: Path) -> None:
    """The plan records the identity that its name took the suffix from, so the name is the same whoever applies it."""
    with library_scope():
        assert _write(journal_vault, "Entry", note_type="insight") == "Insights/Entry.md"
    _withhold_from_external(journal_vault, "Insights/Entry.md")
    with request_scope(RESTRICTED_WRITER):
        run_id, planned = _plan_journal(journal_vault)

    with library_scope():
        applied = _apply_journal(journal_vault, run_id, planned["plan"]["plan_id"])

    planned_note = _planned_note(planned)
    outcome = applied["outcomes"]["Coll/Journal/entry.md"]
    assert outcome["note"].get("target_path") == planned_note["target_path"], outcome
    written = (journal_vault / planned_note["target_path"]).read_text(encoding="utf-8")
    assert memory_refs.identity_from_markdown(written) == planned_note["identity"]


def test_an_unrestricted_adoption_plan_records_no_identity_and_keeps_its_numbered_name(journal_vault: Path) -> None:
    """Only a name that took the suffix depends on an identity; the owner's plan stays as it was."""
    with library_scope():
        assert _write(journal_vault, "Entry", note_type="insight") == "Insights/Entry.md"
        run_id, planned = _plan_journal(journal_vault)
        applied = _apply_journal(journal_vault, run_id, planned["plan"]["plan_id"])

    planned_note = _planned_note(planned)
    assert "identity" not in planned_note
    assert planned_note["target_path"] == "Insights/Entry (2).md"
    assert applied["outcomes"]["Coll/Journal/entry.md"]["note"]["target_path"] == "Insights/Entry (2).md"
