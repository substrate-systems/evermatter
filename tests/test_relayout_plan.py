"""The relayout plan, read through `evermatter store-mode relayout --plan` from a generated nested vault.

Every expected value below is the fixture's own arithmetic or a walk of the generated files,
never the planner's output. The fixture sits in `relayout_fixture.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import traceback
import unicodedata
from pathlib import Path

import pytest
from relayout_fixture import (
    BUNDLE,
    CHART,
    CHART_LINKER,
    KB,
    MEMBER_ARTIFACT,
    MEMO,
    RATE_LINKER,
    RATE_ORIGINAL,
    RATE_PAGE,
    REEL,
    REEL_FRAMES,
    add_attachment_links,
    add_container_member_and_companion,
    add_markdown_original_with_links,
    add_video_with_titled_pages,
    build_nested_vault,
)

from evermatter import __main__ as cli
from evermatter import access, layout, obsidian_links
from evermatter.cli_ops import OpError
from evermatter.relayout import inventory, plan, preflight, repoint

LINK_LAB = f"{KB}/Notes/Procedures/link-lab.md"
SCAN_A = f"{KB}/Evidence/Pricing/a/Scan.md"
PART_SOURCE = f"{KB}/Sources/Articles/2026-05-02-long-article.md"
PART_PAGE = f"{KB}/Sources/Articles/.2026-05-02-long-article.parts/part-02.md"
LIVE_PAGE = f"{KB}/Notes/Insights/Why churn rose"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    build_nested_vault(tmp_path)
    return tmp_path


def run(capsys, root: Path, *flags: str) -> tuple[int, str, str]:
    """The CLI as an operator runs it: exit code, standard output, standard error."""
    code = cli.main(["store-mode", "relayout", "--plan", *flags, "--vault", str(root)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def full_report(capsys, root: Path) -> dict:
    code, out, err = run(capsys, root, "--full")
    assert (code, err) == (0, "")
    return json.loads(out)


def items(listing: dict) -> list:
    return listing["items"]


def all_moves(report: dict) -> list[dict]:
    return items(report["moves"]["renamed"]) + items(report["moves"]["folder_only"])


def move_of(report: dict, current_path: str) -> dict:
    (found,) = [move for move in all_moves(report) if move["current_path"] == current_path]
    return found


def files_below_the_managed_folder(root: Path) -> set[str]:
    """Every file under the managed folder, from os.walk, leaving out the editor's own config folder."""
    found = set()
    for folder, directories, names in os.walk(root / KB):
        directories[:] = [name for name in directories if name != ".obsidian"]
        found.update((Path(folder) / name).relative_to(root).as_posix() for name in names)
    return found


def tree_state(root: Path) -> dict[str, tuple[str | None, int | None]]:
    """Every path with its content digest and modification time, so a touch counts as a write."""
    state: dict[str, tuple[str | None, int | None]] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            state[rel] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        else:
            state[rel] = (None, None)
    return state


# --------------------------------------------------------------------------- #
# The report as a whole
# --------------------------------------------------------------------------- #


def test_root_inventory_keeps_the_former_wrapper_and_other_outside_folders_outside(tmp_path):
    record = tmp_path / "_Schema" / layout.RECORD_NAME
    record.parent.mkdir()
    record.write_text(layout.record_text(layout.Layout.ROOT, ("Reference",)), encoding="utf-8")
    for relative in ("Insights/Brief.md", f"{KB}/Leftover.md", "Reference/Manual.md"):
        path = tmp_path / relative
        path.parent.mkdir()
        path.write_text("# Text\n", encoding="utf-8")

    with inventory.open_inventory(tmp_path) as viewed:
        assert {file.path for file in viewed.managed if file.markdown} == {"Insights/Brief.md"}
        assert viewed.outside[KB].markdown == [f"{KB}/Leftover.md"]
        assert viewed.outside["Reference"].markdown == ["Reference/Manual.md"]


def test_a_fence_behind_repeated_byte_order_marks_is_not_valid_metadata_in_the_facts():
    """The disclosure diff must agree with serving: it withholds such a page, so it is not evaluated as valid."""
    from evermatter.relayout import facts

    marked = b"\xef\xbb\xbf\xef\xbb\xbf---\ntags: [secret]\n---\nBody.\n"
    assert facts.read_fact("Knowledge Base/Notes/a.md", marked).subject.frontmatter_valid is False
    assert facts.read_fact("Knowledge Base/Notes/a.md", b"---\ntags: [secret]\nBody, never closed.\n").subject.frontmatter_valid is False
    assert facts.read_fact("Knowledge Base/Notes/a.md", b"\xef\xbb\xbf---\ntags: [secret]\n---\nBody.\n").subject.frontmatter_valid is True
    assert facts.read_fact("Knowledge Base/Notes/a.md", b"A plain note.\n").subject.frontmatter_valid is True


def test_the_plan_prints_its_outcome_first_and_states_what_the_counts_say(vault, capsys):
    code, out, err = run(capsys, vault)
    report = json.loads(out)
    counts = report["counts"]

    assert (code, err) == (0, "")
    assert next(iter(report)) == "outcome"
    assert out.startswith('{"outcome": "Relayout plan from nested to root')
    assert f"{counts['moved_files']} of {counts['files']} files move" in report["outcome"]
    assert report["outcome"].endswith("This plan wrote nothing.")


def test_every_file_below_the_managed_folder_is_planned_once_and_counted(vault, capsys):
    expected = files_below_the_managed_folder(vault)

    report = full_report(capsys, vault)
    counts = report["counts"]

    assert sorted(move["current_path"] for move in all_moves(report)) == sorted(expected)
    assert counts["files"] == counts["moved_files"] == len(expected)
    assert counts["markdown_files"] == sum(path.endswith(".md") for path in expected)
    assert items(report["hidden_entries_not_planned"]) == [f"{KB}/.obsidian"]


def test_no_two_files_get_the_same_new_path(vault, capsys):
    report = full_report(capsys, vault)

    new_paths = [
        unicodedata.normalize("NFC", move["new_path"]).casefold() for move in all_moves(report)
    ]

    assert len(new_paths) == len(set(new_paths))


def test_planning_writes_no_file_folder_or_timestamp(vault, capsys):
    before = tree_state(vault)

    run(capsys, vault, "--full")

    assert tree_state(vault) == before


def test_a_second_run_prints_the_same_plan_in_the_same_order(vault, capsys):
    first = full_report(capsys, vault)
    second = full_report(capsys, vault)
    # Stage timings are the only value that differs between runs.
    for report in (first, second):
        del report["diagnostics"]["read"]["timings_seconds"]

    assert second == first
    assert list(second) == list(first)


def test_the_counts_agree_with_the_listings_they_summarise(vault, capsys):
    report = full_report(capsys, vault)
    counts = report["counts"]
    moves = all_moves(report)

    assert counts["renamed_files"] == len(items(report["moves"]["renamed"]))
    assert counts["derived_names"] == sum(move["name_class"] == "derived" for move in moves)
    assert counts["fixed_names"] == sum(move["name_class"] == "fixed" for move in moves)
    assert counts["suffixed_names"] == sum(move["number"] > 1 for move in moves)
    assert counts["truncated_names"] == sum(move["truncated"] for move in moves)
    assert counts["corrected_names"] == sum(bool(move["corrections"]) for move in moves)
    assert counts["link_edits"] == len(items(report["link_edits"]))
    assert counts["pointer_edits"] == len(items(report["pointer_edits"]))


def test_a_long_listing_shows_twenty_entries_and_says_how_many_exist(vault, capsys):
    for number in range(30):
        (vault / KB / "Misc" / f"Extra {number:02}.md").write_text("A page.\n", encoding="utf-8")

    _code, short_out, _err = run(capsys, vault)
    short = json.loads(short_out)["moves"]["folder_only"]
    full = full_report(capsys, vault)["moves"]["folder_only"]

    assert full["of"] > 40
    assert (full["showing"], len(full["items"])) == (full["of"], full["of"])
    assert (short["showing"], short["of"], len(short["items"])) == (20, full["of"], 20)
    assert short["items"] == full["items"][:20]


def test_offline_apply_names_inactive_store_mode(vault, capsys):
    before = tree_state(vault)

    assert cli.main(["store-mode", "relayout", "--vault", str(vault), "--apply", "--why", "Move the vault"]) == 1

    assert "VAULT_STORE_NOT_ACTIVE: Activate store mode before relayout." in capsys.readouterr().err
    assert tree_state(vault) == before


def test_relayout_without_the_plan_flag_is_refused_before_it_reads_the_vault(vault, capsys):
    with pytest.raises(SystemExit) as refused:
        cli.main(["store-mode", "relayout", "--vault", str(vault)])

    assert refused.value.code == 2
    assert "--plan" in capsys.readouterr().err


def test_a_vault_already_in_the_root_layout_is_refused_with_what_to_do(vault, capsys):
    (vault / "_Schema").mkdir()
    (vault / "_Schema" / "vault-layout.yaml").write_text("layout: root\n", encoding="utf-8")

    code, out, err = run(capsys, vault)

    assert (code, out) == (1, "")
    first_line, *remediation = err.splitlines()
    assert first_line.startswith("RELAYOUT_NOTHING_TO_DO:")
    assert remediation


def test_a_registry_that_cannot_be_read_in_full_is_reported_in_the_outcome(vault, capsys):
    (vault / KB / "_Schema" / "note-types.yaml").write_text(
        "entries: [unclosed\n", encoding="utf-8"
    )

    report = full_report(capsys, vault)

    assert report["diagnostics"]["registry_findings"] == ["note_types_overlay_unavailable"]
    assert "Needs attention" in report["outcome"]


# --------------------------------------------------------------------------- #
# Names and folders
# --------------------------------------------------------------------------- #


def test_a_title_that_starts_with_a_dot_loses_the_dot_so_the_page_stays_visible(vault, capsys):
    move = move_of(full_report(capsys, vault), f"{KB}/Notes/Insights/hidden.md")

    assert move["new_path"] == "Insights/Hidden idea.md"
    assert move["corrections"] == ["leading_dots"]


def test_a_title_with_link_characters_loses_them_from_the_file_name(vault, capsys):
    move = move_of(full_report(capsys, vault), f"{KB}/Notes/Insights/rust-go.md")

    assert move["new_path"] == "Insights/Rust Go notes.md"
    assert move["corrections"] == ["link_characters"]


def test_two_titles_over_the_byte_cap_are_cut_and_still_get_distinct_names(vault, capsys):
    report = full_report(capsys, vault)

    first = move_of(report, f"{KB}/Notes/Insights/long-a.md")
    second = move_of(report, f"{KB}/Notes/Insights/long-b.md")

    for move in (first, second):
        assert len(Path(move["new_path"]).name.encode("utf-8")) <= 200
        assert move["truncated"] is True
    assert second["new_path"] != first["new_path"]
    assert second["new_path"].endswith(" (2).md")


def test_the_same_title_in_two_areas_takes_a_number_across_the_whole_vault(vault, capsys):
    report = full_report(capsys, vault)

    assert (
        move_of(report, f"{KB}/Notes/Failures/dup-2.md")["new_path"]
        == "Failures/Duplicate title.md"
    )
    assert (
        move_of(report, f"{KB}/Notes/Insights/dup-1.md")["new_path"]
        == "Insights/Duplicate title (2).md"
    )


def test_a_source_page_keeps_its_date_prefix_and_takes_its_title(vault, capsys):
    move = move_of(full_report(capsys, vault), PART_SOURCE)

    assert move["new_path"] == "Sources/Articles/2026-05-02-Long article.md"


def test_a_part_page_follows_its_source_pages_new_name_and_keeps_its_own(vault, capsys):
    move = move_of(full_report(capsys, vault), PART_PAGE)

    assert move["new_path"] == "Sources/Articles/.2026-05-02-Long article.parts/part-02.md"
    assert (move["name_class"], move["fixed_because"]) == ("fixed", "extraction_part")


def test_a_page_named_after_the_file_beside_it_keeps_its_name_whatever_its_title(vault, capsys):
    add_video_with_titled_pages(vault)
    report = full_report(capsys, vault)

    folder = "Sources/Media/reel.mp4.frames"
    # The video, its page, the frames folder and the frame pages keep their names; only the prefix drops.
    page = move_of(report, f"{REEL}.md")
    assert (page["new_path"], page["fixed_because"]) == (
        "Sources/Media/reel.mp4.md",
        "sidecar_of_a_file",
    )
    assert move_of(report, REEL)["new_path"] == "Sources/Media/reel.mp4"
    for name in REEL_FRAMES:
        sidecar = move_of(report, f"{REEL}.frames/{name}.md")
        assert (sidecar["new_path"], sidecar["fixed_because"]) == (
            f"{folder}/{name}.md",
            "sidecar_of_a_file",
        )
        assert move_of(report, f"{REEL}.frames/{name}")["new_path"] == f"{folder}/{name}"


@pytest.mark.parametrize("sidecar", ["manual.md.md", "manual-notes.md"])
def test_the_plan_keeps_a_titled_markdown_original_with_its_sidecar(vault, capsys, sidecar):
    folder = f"{KB}/Sources/Articles"
    (vault / folder / "manual.md").write_text("---\ntype: source\ntitle: Assembly manual\n---\n", encoding="utf-8")
    (vault / folder / sidecar).write_text("---\ntype: source\ntitle: Manual notes\n---\n", encoding="utf-8")

    report = full_report(capsys, vault)

    assert move_of(report, f"{folder}/manual.md")["new_path"] == "Sources/Articles/manual.md"
    assert move_of(report, f"{folder}/{sidecar}")["new_path"] == f"Sources/Articles/{sidecar}"


def test_a_page_in_a_notes_folder_that_no_type_owns_keeps_its_path_and_is_reported(vault, capsys):
    report = full_report(capsys, vault)

    assert (
        move_of(report, f"{KB}/Notes/Misc stuff/Idea.md")["new_path"] == "Notes/Misc stuff/Idea.md"
    )
    assert items(report["unregistered_notes_folders"]) == [{"folder": "Misc stuff", "files": 1}]


def test_a_page_directly_in_notes_moves_to_the_root_and_the_notes_hub_is_retired(vault, capsys):
    """A root vault has no Notes level, so the plan removes the hub and still lists any other navigation page there."""
    notes = vault / KB / "Notes"
    (notes / "Loose thought.md").write_text("---\ntype: insight\ntitle: Loose thought\n---\nOutside its area.\n")
    (notes / "Untyped jotting.md").write_text("A note with no type.\n")
    (notes / "index.md").write_text("# Notes — Index\n")
    (notes / "log.md").write_text("# Notes log\n")
    report = full_report(capsys, vault)

    assert move_of(report, f"{KB}/Notes/Loose thought.md")["new_path"] == "Loose thought.md"
    assert move_of(report, f"{KB}/Notes/Untyped jotting.md")["new_path"] == "Untyped jotting.md"
    assert items(report["retired_pages"]["pages"]) == [f"{KB}/Notes/index.md"]
    assert not [move for move in items(report["moves"]["folder_only"]) if move["current_path"] == f"{KB}/Notes/index.md"]
    assert items(report["kept_in_notes"]["pages"]) == [f"{KB}/Notes/log.md"]
    assert items(report["moved_from_notes"]["pages"]) == [f"{KB}/Notes/Loose thought.md", f"{KB}/Notes/Untyped jotting.md"]
    assert "generated navigation pages that keep a Notes folder at the vault root: 1" in report["outcome"]
    assert report["counts"]["retired_files"] == 1 and "removes the nested Notes hub" in report["outcome"]


def test_no_navigation_page_keeps_a_notes_folder_when_the_hub_is_the_only_one(vault, capsys):
    (vault / KB / "Notes" / "index.md").write_text("# Notes — Index\n")
    report = full_report(capsys, vault)

    assert items(report["retired_pages"]["pages"]) == [f"{KB}/Notes/index.md"]
    assert items(report["kept_in_notes"]["pages"]) == []
    assert report["counts"]["pages_kept_in_notes"] == 0
    assert "keep a Notes folder" not in report["outcome"]


def test_a_link_to_the_retired_hub_that_the_plan_cannot_turn_into_text_is_reported(vault, capsys):
    """A frontmatter link or a link from outside the managed folder to the removed hub would dangle, so the plan says so."""
    notes = vault / KB / "Notes"
    (notes / "index.md").write_text("# Notes — Index\n")
    (notes / "Reader.md").write_text('---\ntype: insight\ntitle: Reader\nrelated: "[[Notes/index]]"\n---\nBody.\n')
    (vault / "Reference" / "Pointer.md").write_text("Start at [[Knowledge Base/Notes/index]].\n")
    report = full_report(capsys, vault)

    failures = report["diagnostics"]["pointer_failures"]
    assert [(failure["page"], failure["value"]) for failure in failures] == [(f"{KB}/Notes/Reader.md", "Notes/index")]
    assert "remove this link first" in failures[0]["reason"]
    (outside,) = [link for link in items(report["outside_content"]["links_into_managed_folder"]) if link["page"] == "Reference/Pointer.md"]
    assert (outside["new_target"], outside["breaks"]) == (None, True)


def test_a_span_edited_after_the_move_keeps_its_edit_when_the_revert_relinks_the_others():
    """The revert finds each unlinked hub span by its place in an untouched page and by its surroundings in an edited one."""
    from dataclasses import asdict

    from evermatter.relayout import repoint, reverse_links
    from evermatter.relayout.links import LinkEdit

    page = "Harbour log.md"
    link = "[[Notes/index|the hub]]"
    original = f"Start here.\n\nFirst read {link} before the trip.\n\nThen after the chart, see {link} again.\n".encode()
    text = original.decode()
    edits = [
        LinkEdit(page, "body", link, "the hub", start, unlinks=True)
        for start in (text.index(link), text.rindex(link))
    ]
    moved, inverse = repoint.prepare(page, original, links=edits, pointers=[])
    image = reverse_links.capture_links(moved, edits, inverse)
    recorded = reverse_links.RecordedLinks.read(page, image, [asdict(edit) for edit in inverse])

    def relinked(body: str) -> str:
        found, lost = recorded.relinks(body.encode(), body)
        assert lost == ()
        return repoint._splice(page, body, found)[0]

    assert relinked(moved.decode()) == text
    assert relinked("A line added later.\n" + moved.decode()) == "A line added later.\n" + text
    both_edited = moved.decode().replace("First read the hub", "First read my own words")
    assert relinked(both_edited) == both_edited.replace("see the hub again", f"see {link} again")
    nearby_edit = moved.decode().replace("before the trip", "after the trip")
    assert recorded.relinks(nearby_edit.encode(), nearby_edit)[1]
    # Two copies of the same surroundings cannot say which span was the unlinked one, so the revert names the page.
    doubled = moved.decode() * 2
    assert recorded.relinks(doubled.encode(), doubled)[1] != ()


def test_the_obsidian_config_location_is_reported_for_each_place_it_can_be(tmp_path, capsys):
    """Where the editor's config sits decides whether its settings survive the move."""

    def vault_with(name: str, *, at_root: bool, in_wrapper: bool) -> Path:
        root = tmp_path / name
        build_nested_vault(root)
        if at_root:
            shutil.copytree(root / KB / ".obsidian", root / ".obsidian")
        if not in_wrapper:
            shutil.rmtree(root / KB / ".obsidian")
        return root

    cases = {
        "managed_root": vault_with("wrapper", at_root=False, in_wrapper=True),
        "vault_root": vault_with("root", at_root=True, in_wrapper=False),
        "both": vault_with("both", at_root=True, in_wrapper=True),
        "absent": vault_with("absent", at_root=False, in_wrapper=False),
    }

    reported = {
        name: full_report(capsys, root)["layout"]["obsidian_config"] for name, root in cases.items()
    }

    assert reported == {name: name for name in cases}


# --------------------------------------------------------------------------- #
# Links
# --------------------------------------------------------------------------- #


def test_each_link_to_a_moved_page_gets_its_file_name_or_its_full_path(vault, capsys):
    report = full_report(capsys, vault)

    edits = [
        (edit["page"], edit["old"], edit["new"], edit["full_path"])
        for edit in items(report["link_edits"])
    ]

    assert edits == [
        (SCAN_A, LIVE_PAGE, "Insights/Why churn rose", True),
        (LINK_LAB, LIVE_PAGE, "Insights/Why churn rose", True),
        # The anchor and the alias stay as the author wrote them.
        (LINK_LAB, "Why churn rose#Findings|churn", "Insights/Why churn rose#Findings|churn", True),
        # `Scan` names two pages. The trailing path `a/Scan` is unique today, but a later page can share it.
        (LINK_LAB, "Pricing/a/Scan", "Evidence/Pricing/a/Scan", True),
        (LINK_LAB, f"{KB}/Scratch", "Scratch", True),
    ]
    assert report["counts"]["links_with_full_path_text"] == 5


def test_a_link_to_a_page_in_a_closed_folder_follows_the_page(vault, capsys):
    """Catches a plan that takes the link for one to no page, because replies leave out a page of a closed folder."""
    page, link = vault / LINK_LAB, f"{KB}/Notes/Productions/Video/launch-clip"
    page.write_text(page.read_text(encoding="utf-8") + f"\n[[{link}]]\n", encoding="utf-8")
    (vault / KB / "_access.yaml").write_text("excluded:\n  - Notes/Productions\n", encoding="utf-8")
    assert not access.is_indexable(vault, f"{link}.md")
    moved = move_of(report := full_report(capsys, vault), f"{link}.md")["new_path"]
    assert [edit["new"] for edit in items(report["link_edits"]) if edit["old"] == link] == [Path(moved).stem]


def test_planned_link_spans_repoint_live_links_and_keep_literal_occurrences(vault):
    raw = (
        f"---\r\nsource: '[[{LIVE_PAGE}]]' # Example [[{LIVE_PAGE}]]\r\n---\r\n\r\n"
        f"Read [[{LIVE_PAGE}]]. Use `[[{LIVE_PAGE}]]` in the example.\r\n"
    ).encode()
    (vault / LINK_LAB).write_bytes(raw)
    draft = plan(vault)
    rewritten = repoint.page_bytes(
        LINK_LAB, raw, links=[edit for edit in draft.links.edits if edit.page == LINK_LAB], pointers=(),
    )

    assert rewritten == (
        f"---\r\nsource: '[[Insights/Why churn rose]]' # Example [[{LIVE_PAGE}]]\r\n---\r\n\r\n"
        f"Read [[Insights/Why churn rose]]. Use `[[{LIVE_PAGE}]]` in the example.\r\n"
    ).encode()


def test_a_rewritten_frontmatter_value_reads_back_as_planned_whatever_its_quoting(vault):
    """A file name beyond the basic character range, or a new name with a quote, once left a page YAML could not read."""
    from evermatter import vault as vault_module

    pdf = f"{KB}/Evidence/Pricing/a/\N{PAGE FACING UP} scan.pdf"
    (vault / f"{KB}/Evidence/Pricing/a/scan.pdf").rename(vault / pdf)
    evidence = (vault / SCAN_A).read_text(encoding="utf-8")
    (vault / SCAN_A).write_text(evidence.replace(f"{KB}/Evidence/Pricing/a/scan.pdf", pdf), encoding="utf-8")
    (vault / f"{KB}/Notes/Insights/dont-panic.md").write_text(
        "---\ntype: insight\ntitle: Don't panic\n---\n\nStay calm.\n", encoding="utf-8",
    )
    link = f"[[{KB}/Notes/Insights/dont-panic]]"
    raw = f"---\nsingle: '{link}'\ndouble: \"see {link}\"\nplain: see {link}\n---\n\nBody.\n".encode()
    (vault / LINK_LAB).write_bytes(raw)

    draft = plan(vault)
    assert draft.pointers.failures == []
    for page, data in ((LINK_LAB, raw), (SCAN_A, (vault / SCAN_A).read_bytes())):
        rewritten = repoint.page_bytes(
            page, data,
            links=[edit for edit in draft.links.edits if edit.page == page],
            pointers=[edit for edit in draft.pointers.edits if edit.page == page],
        )
        fields, _, _ = vault_module.parse_frontmatter(rewritten.decode("utf-8"), strict=True)
        if page == LINK_LAB:
            new = next(edit.new for edit in draft.links.edits if edit.page == page)
            assert "'" in new
            assert fields == {"single": f"[[{new}]]", "double": f"see [[{new}]]", "plain": f"see [[{new}]]"}
        else:
            assert fields["evidence_file"] == "Evidence/Pricing/a/\N{PAGE FACING UP} scan.pdf"


def test_a_plain_frontmatter_value_that_a_new_name_would_change_asks_for_quotes(vault):
    """A plain value cannot escape, and re-quoting it would leave the revert no anchor, so the owner quotes it."""
    raw = f"---\nplain: see [[{KB}/Scratch]] today\n---\n\nBody.\n".encode()
    edit = repoint.LinkEdit(LINK_LAB, "frontmatter", f"{KB}/Scratch", "Plan: Q3", raw.index(b"[[") + 2)

    with pytest.raises(OpError) as refused:
        repoint.page_bytes(LINK_LAB, raw, links=[edit], pointers=())
    assert refused.value.code == "RELAYOUT_FRONTMATTER"
    assert "`plain`" in refused.value.message and "double quotes" in refused.value.message


def test_a_page_whose_frontmatter_does_not_read_fails_the_plan_and_names_the_fix(vault, capsys):
    (vault / f"{KB}/Notes/Insights/dont-panic.md").write_text(
        "---\ntype: insight\ntitle: Don't panic\n---\n\nStay calm.\n", encoding="utf-8",
    )
    (vault / LINK_LAB).write_text(
        f"---\ntitle: Link lab\ntitle: Again\nrelated: \"[[{KB}/Notes/Insights/dont-panic]]\"\n---\n\nBody.\n",
        encoding="utf-8",
    )

    report = full_report(capsys, vault)

    [failure] = [note for note in report["diagnostics"]["pointer_failures"] if note["page"] == LINK_LAB]
    assert failure["field"] == "frontmatter"
    assert "frontmatter does not read" in failure["reason"] and "repeated key" in failure["reason"]


def test_a_frontmatter_value_that_raises_a_key_error_names_its_page_instead_of_crashing_the_plan(vault, capsys):
    """`!!bool maybe` raises KeyError, which the plan did not catch, so it ended in a traceback with no page named."""
    page = f"{KB}/Notes/Insights/maybe-flag.md"
    (vault / page).write_text("---\ntype: insight\ntitle: Maybe flag\nready: !!bool maybe\n---\n\nBody.\n", encoding="utf-8")

    code, out, err = run(capsys, vault)

    assert (code, out) == (1, "")
    assert "RELAYOUT_FRONTMATTER" in err and page in err and "its YAML type cannot hold" in err


def test_one_refusal_names_every_page_whose_frontmatter_does_not_read_inside_and_outside_the_managed_folder(vault, capsys):
    """The plan stopped at the first such page, so an owner with several ran it once per page."""
    inside = f"{KB}/Notes/Insights/maybe-flag.md"
    dated = f"{KB}/Notes/Insights/impossible-date.md"
    outside = "Reference/impossible-date.md"
    (vault / inside).write_text("---\nready: !!bool maybe\n---\n\nBody.\n", encoding="utf-8")
    (vault / dated).write_text("---\nreviewed: 2026-99-99\n---\n\nBody.\n", encoding="utf-8")
    (vault / outside).parent.mkdir(exist_ok=True)
    (vault / outside).write_text("---\nreviewed: 2026-99-99\n---\n\nBody.\n", encoding="utf-8")

    code, _out, err = run(capsys, vault)

    assert code == 1
    assert "(3)" in err
    assert all(page in err for page in (inside, dated, outside))


def test_the_frontmatter_refusal_lists_a_bounded_number_of_pages_and_counts_the_rest(vault, capsys):
    """A vault with thousands of bad pages must not print thousands of lines; the refusal shows the sample limit and the count."""
    from evermatter.relayout.sampled import SAMPLE_LIMIT

    total = SAMPLE_LIMIT + 5
    folder = vault / KB / "Notes" / "Insights"
    for number in range(total):
        (folder / f"flag-{number:03}.md").write_text("---\nready: !!bool maybe\n---\n\nBody.\n", encoding="utf-8")

    code, _out, err = run(capsys, vault)

    assert code == 1
    assert f"({total})" in err and "and 5 more" in err
    assert err.count("its YAML type cannot hold") == SAMPLE_LIMIT


def test_a_refused_value_is_not_quoted_in_the_plan_error():
    """A constructor error quotes the value it refused, and a tagged value can be a credential."""
    from evermatter.relayout import facts

    page = b"---\ntitle: Scan\napi_key: !!int sk-example-not-a-number\n---\n\nBody.\n"
    with pytest.raises(facts.FrontmatterUnread) as refused:
        facts.read_fact("Notes/scan.md", page)
    # A logged traceback prints every chained cause, so the refusal must not carry the quoting error either.
    assert "sk-example" not in "".join(traceback.format_exception(refused.value))


def test_a_quoted_link_is_resolved_by_what_it_reads_as(vault):
    """`''` in a single-quoted value is one apostrophe, so the link names the page and moves with it."""
    from evermatter import vault as vault_module

    (vault / f"{KB}/Notes/Insights/Don't panic.md").write_text(
        "---\ntype: insight\ntitle: Don't panic\n---\n\nStay calm.\n", encoding="utf-8",
    )
    raw = f"---\nrelated: '[[{KB}/Notes/Insights/Don''t panic]]'\n---\n\nBody.\n".encode()
    (vault / LINK_LAB).write_bytes(raw)

    draft = plan(vault)
    [edit] = [edit for edit in draft.links.edits if edit.page == LINK_LAB]
    rewritten = repoint.page_bytes(LINK_LAB, raw, links=[edit], pointers=())

    assert edit.old == f"{KB}/Notes/Insights/Don''t panic"
    fields, _, _ = vault_module.parse_frontmatter(rewritten.decode("utf-8"), strict=True)
    assert fields["related"] == f"[[{edit.new}]]"
    assert "Don't panic" in edit.new


def test_links_to_a_markdown_original_and_to_its_md_md_page_each_keep_naming_their_own_file(
    vault, capsys
):
    add_markdown_original_with_links(vault)
    report = full_report(capsys, vault)

    edits = {
        edit["old"]: edit["new"]
        for edit in items(report["link_edits"])
        if edit["page"] == RATE_LINKER
    }

    # `[[rate-notes.md.md]]` already names the page after the move, so it has no edit.
    assert edits == {
        RATE_ORIGINAL: "rate-notes",
        RATE_PAGE: "rate-notes.md.md",
        "Evidence/Pricing/a/rate-notes": "rate-notes",
    }
    assert report["diagnostics"]["link_self_check_failures"] == []
    assert "planned links that failed the self-check" not in report["outcome"]


def test_a_planned_link_text_that_misses_its_page_is_reported_with_what_the_rule_made_of_it(
    vault, capsys, monkeypatch
):
    """The self-check must say which text failed, for which page, and what Obsidian would open instead."""
    real_forms = obsidian_links.link_forms

    def forms_with_an_unpinned_name(index):
        forms = real_forms(index)
        # A short form that two files satisfy: the writer's guarantee is broken for this page only.
        forms["Insights/Why churn rose.md"] = obsidian_links.LinkForm("Why churn rose")
        return forms

    monkeypatch.setattr(obsidian_links, "link_forms", forms_with_an_unpinned_name)
    report = full_report(capsys, vault)

    failures = report["diagnostics"]["link_self_check_failures"]
    assert len(failures) == 3
    assert failures[0] == {
        "page": SCAN_A,
        "text": LIVE_PAGE,
        "target": f"{LIVE_PAGE}.md",
        "new_target": "Insights/Why churn rose.md",
        "planned_text": "Why churn rose",
        "rule_result": "ambiguous",
        "matches": ["Insights/Why churn rose.md", "_trash/Notes/Insights/Why churn rose.md"],
    }
    assert "planned links that failed the self-check: 3" in report["outcome"]


def test_a_managed_wikilink_keeps_its_unmanaged_target_when_a_new_name_would_steal_it(vault, capsys):
    (vault / KB / "Notes/Insights/new.md").write_text(
        "---\ntype: insight\ntitle: Pricing benchmarks\n---\n\nA different page.\n", encoding="utf-8",
    )

    report = full_report(capsys, vault)

    repointed = [edit for edit in items(report["link_edits"]) if edit["old"] == "Pricing benchmarks"]
    assert [(edit["page"], edit["new"]) for edit in repointed] == [(LINK_LAB, "Reference/Pricing benchmarks")]


def test_embeds_of_a_moved_image_are_resolved_and_the_path_form_is_rewritten(vault, capsys):
    before = full_report(capsys, vault)["counts"]
    add_attachment_links(vault)
    report = full_report(capsys, vault)
    counts = report["counts"]

    chart_edits = [
        (edit["old"], edit["new"], edit["attachment"])
        for edit in items(report["link_edits"])
        if edit["page"] == CHART_LINKER
    ]
    left = report["links_left_as_written"]["unresolved"]

    # The full-path embed would break after the move, so it gets the image's new short text.
    assert chart_edits == [("Notes/Insights/chart.png", "chart.png", True)]
    assert move_of(report, CHART)["new_path"] == "Insights/chart.png"
    assert not [note for note in items(left) if note["page"] == CHART_LINKER]
    # Three live links on the new page: two embeds of the image and a title that holds a dot.
    assert (counts["links_to_attachments"], counts["link_edits_to_attachments"]) == (2, 1)
    assert counts["links"] == before["links"] + 3
    assert counts["links_unresolved"] == before["links_unresolved"]


def test_a_link_inside_code_and_a_path_written_as_plain_text_are_left_alone(vault, capsys):
    counts = full_report(capsys, vault)["counts"]

    # The link page holds 10 live links; its code span repeats an eleventh that must not count.
    assert counts["links"] == 10
    assert counts["link_edits"] == 5


def test_unresolved_ambiguous_and_folder_links_keep_their_bytes_and_are_counted(vault, capsys):
    report = full_report(capsys, vault)
    left = report["links_left_as_written"]
    counts = report["counts"]

    # `Pricing/a/Scan` resolves by its trailing path today (O7), so only the missing page stays open.
    assert [note["text"] for note in items(left["unresolved"])] == ["Missing page"]
    assert [note["text"] for note in items(left["ambiguous"])] == ["Scan"]
    assert [note["text"] for note in items(left["to_folders"])] == [f"{KB}/Notes/Procedures/"]
    assert (counts["links_unresolved"], counts["links_ambiguous"], counts["links_to_folders"]) == (
        1,
        1,
        1,
    )
    assert counts["links_unchanged"] == 1
    assert counts["links_to_pages_outside_the_managed_folder"] == 1


def test_a_link_that_only_its_trailing_path_resolves_is_resolved_today_and_not_named_among_the_alternatives(
    vault, capsys
):
    """The resolver reads a trailing path in both layouts (O7), so the plan moves such a link with its page."""
    report = full_report(capsys, vault)
    trailing = [edit for edit in items(report["link_edits"]) if edit["old"] == "Pricing/a/Scan"]

    assert "Pricing/a/Scan" not in json.dumps(report["alternatives"])
    assert [(edit["page"], edit["new"]) for edit in trailing] == [(LINK_LAB, "Evidence/Pricing/a/Scan")]


def test_edits_in_an_append_only_area_are_counted_apart(vault, capsys):
    report = full_report(capsys, vault)

    per_page = {row["page"]: row for row in items(report["link_edits_per_page"])}

    assert per_page[SCAN_A] == {"page": SCAN_A, "edits": 1, "append_only_area": True}
    assert per_page[LINK_LAB]["append_only_area"] is False
    assert report["counts"]["link_edit_pages"] == 2
    assert report["counts"]["link_edit_pages_in_append_only_areas"] == 1


# --------------------------------------------------------------------------- #
# Pointer fields
# --------------------------------------------------------------------------- #


def test_collection_source_and_template_paths_drop_their_wrapper_prefix(vault, capsys):
    manifest = f"{KB}/Records/Maintenance/_collection.md"
    source = f"{KB}/Records/Maintenance/Entries"
    path = vault / manifest
    path.parent.mkdir(parents=True, exist_ok=True)
    fixture = Path(__file__).parent / "fixtures/records/vehicle-maintenance/_collection.md"
    template = f"{source}/Template.md"
    data = fixture.read_text(encoding="utf-8").replace("source: Events", f"source: {source}")
    data = data.replace("storage:\n", f"templates:\n  - path: {template}\nstorage:\n")
    path.write_text(data, encoding="utf-8")

    report = full_report(capsys, vault)

    assert [item for item in items(report["pointer_edits"]) if item["page"] == manifest] == [
        {"page": manifest, "field": "storage.source", "old": source, "new": "Records/Maintenance/Entries"},
        {"page": manifest, "field": "templates.0.path", "old": template, "new": "Records/Maintenance/Entries/Template.md"},
    ]
    assert path.read_text(encoding="utf-8") == data


def test_pointer_fields_follow_their_files_and_ingested_into_follows_its_page(vault, capsys):
    report = full_report(capsys, vault)

    edits = [
        (edit["page"], edit["field"], edit["old"], edit["new"])
        for edit in items(report["pointer_edits"])
    ]

    assert edits == [
        (
            SCAN_A,
            "evidence_file",
            f"{KB}/Evidence/Pricing/a/scan.pdf",
            "Evidence/Pricing/a/scan.pdf",
        ),
        (
            SCAN_A,
            "ingested_into",
            f"[[{KB}/Notes/Research/Pricing/pricing-experiments]]",
            "[[Research/Pricing experiments]]",
        ),
        (PART_PAGE, "part_of", "../2026-05-02-long-article.md", "../2026-05-02-Long article.md"),
        (
            PART_SOURCE,
            "next_part",
            ".2026-05-02-long-article.parts/part-02.md",
            ".2026-05-02-Long article.parts/part-02.md",
        ),
        (
            f"{KB}/Sources/Media/clip.mp4.frames/frame-001.md",
            "parent_media",
            f"{KB}/Sources/Media/clip.mp4",
            "Sources/Media/clip.mp4",
        ),
    ]
    assert report["counts"]["pointers_left"] == 0
    assert report["diagnostics"]["pointer_failures"] == []


def test_the_paths_of_a_container_binding_and_a_companion_follow_the_files_they_name(vault, capsys):
    add_container_member_and_companion(vault)
    report = full_report(capsys, vault)

    edits = {
        (edit["page"], edit["field"]): (edit["old"], edit["new"])
        for edit in items(report["pointer_edits"])
    }
    member_page = f"{MEMBER_ARTIFACT}.md"
    new_path = {move["current_path"]: move["new_path"] for move in all_moves(report)}

    for key in ("parent_path", "parent_page", "artifact_path"):
        old, new = edits[(member_page, f"container_member.{key}")]
        assert new == new_path[old]
    assert (
        edits[(member_page, "container_member.parent_path")][1]
        == "Evidence/Pricing/bundle/pack.asice"
    )
    assert edits[(member_page, "container_member.artifact_path")][0] == MEMBER_ARTIFACT
    assert edits[(f"{MEMO}.md", "governance_companion.artifact_path")] == (
        MEMO,
        "Evidence/Pricing/b/memo.pdf",
    )
    assert BUNDLE in new_path


# --------------------------------------------------------------------------- #
# Content outside the managed folder
# --------------------------------------------------------------------------- #


def test_links_from_outside_the_managed_folder_are_listed_with_those_that_would_break(
    vault, capsys
):
    report = full_report(capsys, vault)

    links = items(report["outside_content"]["links_into_managed_folder"])

    assert [(link["text"], link["new_target"], link["breaks"]) for link in links] == [
        (LIVE_PAGE, "Insights/Why churn rose.md", True),
        # The trashed page keeps the live page's name, so the bare name is ambiguous after the move.
        ("Why churn rose", "Insights/Why churn rose.md", True),
        ("Pricing experiments", "Research/Pricing experiments.md", False),
    ]
    assert report["counts"]["outside_links_that_break"] == 2


def test_a_new_top_level_name_that_an_outside_folder_already_holds_is_reported(vault, capsys):
    report = full_report(capsys, vault)

    assert items(report["top_level_collisions"]) == [
        {"name": "Insights", "outside_entry": "Insights", "files": 6}
    ]
    assert "Needs attention" in report["outcome"]


def test_an_outside_folder_cannot_take_the_name_of_an_empty_registered_area(vault, capsys):
    (vault / "Patterns").mkdir()

    report = full_report(capsys, vault)

    assert {"name": "Patterns", "outside_entry": "Patterns", "files": 0} in items(report["top_level_collisions"])


def test_a_file_cannot_take_the_destination_of_a_parent_folder(vault, capsys):
    (vault / "Insights").rename(vault / "Outside notes")
    file = f"{KB}/procedures"
    (vault / file).write_bytes(b"A regular file with no extension.")

    report = full_report(capsys, vault)

    blocked = {item["current_path"]: item["also"] for item in items(report["unmappable"])}
    assert blocked[file] == [LINK_LAB]
    assert blocked[LINK_LAB] == [file]
    with pytest.raises(OpError, match="Resolve the placement of") as refused:
        preflight.require_plan(plan(vault))
    assert refused.value.code == "RELAYOUT_UNMAPPABLE"


def test_an_append_only_ingested_link_needs_a_unique_target_identity(vault, capsys):
    source = f"{KB}/Evidence/Pricing/legacy-note.md"
    (vault / source).write_text(
        f"---\ningested_into: ['[[{KB}/Scratch]]']\n---\n\nArchived evidence.\n", encoding="utf-8",
    )

    report = full_report(capsys, vault)

    assert {
        "page": source, "field": "ingested_into", "reason": "target needs a unique memory id", "value": f"[[{KB}/Scratch]]",
    } in report["diagnostics"]["pointer_failures"]


# --------------------------------------------------------------------------- #
# What each owner choice would change
# --------------------------------------------------------------------------- #


def test_the_report_keeps_alternatives_for_names_and_uses_flat_placement(vault, capsys):
    report = full_report(capsys, vault)
    alternatives = report["alternatives"]

    assert "o1_flatten" not in alternatives
    for area, partition, name in (
        ("Productions", "Video", "launch-clip"),
        ("Research", "Pricing", "pricing-experiments"),
    ):
        move = move_of(report, f"{KB}/Notes/{area}/{partition}/{name}.md")
        assert Path(move["new_path"]).parent.as_posix() == area
    per_folder = alternatives["o3_per_folder"]
    assert (per_folder["suffixed_names_vault_wide"], per_folder["suffixed_names_per_folder"]) == (
        2,
        1,
    )
    drift = alternatives["o5_drift"]
    assert (drift["derived_pages"], drift["name_differs_from_title"]) == (11, 6)


def test_the_plan_moves_sources_to_their_kind_and_reports_fixed_name_collisions(vault, capsys):
    kind = f"{KB}/Sources/Articles"
    first, second = f"{kind}/Assembly", f"{kind}/Inspection"
    for folder in (first, second):
        (vault / folder).mkdir()
        (vault / folder / "schematic.png").write_bytes(b"image")
    (vault / first / "index.md").write_text("# Assembly\n", encoding="utf-8")
    (vault / first / "manual.md").write_text("---\ntype: source\ntitle: Assembly manual\n---\n", encoding="utf-8")

    report = full_report(capsys, vault)

    assert move_of(report, f"{first}/index.md")["new_path"] == "Sources/Articles/index.md"
    assert move_of(report, f"{first}/manual.md")["new_path"] == "Sources/Articles/Assembly manual.md"
    unmappable = {entry["current_path"] for entry in items(report["unmappable"])}
    assert {f"{first}/schematic.png", f"{second}/schematic.png"} <= unmappable


def test_a_stored_field_edit_with_or_without_its_place_is_applied():
    """An edit of an earlier release names its field with dots alone. The place of a later one reads back from its JSON."""
    from dataclasses import asdict

    from evermatter.relayout.pointers import PointerEdit

    raw = b"---\ntype: note\nsources:\n  - tide.table: Notes/One.md\n    tide:\n      table: Notes/Two.md\n---\n\nText.\n"
    edits = [PointerEdit("Notes/Page.md", "sources.0.tide.table", "Notes/One.md", "One.md", locator=("sources", 0, "tide.table")),
             PointerEdit("Notes/Page.md", "sources.0.tide.table", "Notes/Two.md", "Two.md", locator=("sources", 0, "tide", "table"))]
    stored = [PointerEdit(**value) for value in json.loads(json.dumps([asdict(edit) for edit in edits]))]
    assert stored == edits
    moved = repoint.page_bytes("Notes/Page.md", raw, links=[], pointers=stored)
    assert moved.replace(b'"', b"") == raw.replace(b"Notes/", b"")

    single = raw.replace(b"    tide:\n      table: Notes/Two.md\n", b"")
    earlier = PointerEdit(page="Notes/Page.md", field="sources.0.tide.table", old="Notes/One.md", new="One.md", target_path=None)
    moved = repoint.page_bytes("Notes/Page.md", single, links=[], pointers=[earlier])
    assert moved.replace(b'"', b"") == single.replace(b"Notes/", b"")
