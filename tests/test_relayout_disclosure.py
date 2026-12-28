"""The relayout plan's disclosure diff, read through `evermatter store-mode relayout --plan --full`.

The vault is the generated nested vault of `relayout_fixture.py`, with scopes, an access file,
videos and collection pages added where a case needs them. Every expected value is the
fixture's own arithmetic: which page a scope selects, which page the plan renames, which
folder an access prefix names.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml
from relayout_fixture import (
    GHOST,
    KB,
    RECORD_PAGE,
    RETIRED_LINKER,
    add_container_member_and_companion,
    add_governed_content,
    add_links_from_collection_and_part_pages,
    add_video_with_titled_pages,
    build_nested_vault,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_relayout_plan import PART_PAGE, full_report, tree_state
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external

from evermatter.cli_ops import OpError
from evermatter.governance import lifecycle, raw_protection, receipts
from evermatter.governance import policy as governance_policy
from evermatter.governance.principal import library_scope
from evermatter.relayout import disclosure as disclosure_module
from evermatter.relayout import path_authority, plan, preflight
from evermatter.vault_store import projector, write


@pytest.fixture
def plain_vault(tmp_path: Path) -> Path:
    build_nested_vault(tmp_path)
    return tmp_path


@pytest.fixture
def governed_vault(plain_vault: Path) -> Path:
    add_governed_content(plain_vault)
    return plain_vault


def disclosure_of(capsys, root: Path) -> dict:
    return full_report(capsys, root)["disclosure"]


def scope_named(disclosure: dict, name: str) -> dict:
    (found,) = [item for item in disclosure["scopes"]["items"]["items"] if item["name"] == name]
    return found


def paths_of(sample: list[dict]) -> set[str]:
    return {entry["path"] for entry in sample}


def test_an_interrupted_governed_deletion_blocks_the_planned_move_until_a_reconcile(plain_vault, capsys, monkeypatch):
    from test_governance_receipts import _write_restricting_policy

    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(plain_vault.parent / "writer-state"))
    source = f"{KB}/Notes/Insights/withheld.md"
    (plain_vault / source).write_text("# A held page\n", encoding="utf-8")
    _write_restricting_policy(plain_vault, source.removeprefix(f"{KB}/"))
    with library_scope():
        deletion = lifecycle.begin_deletion(plain_vault, source_rel=source, trash_rel=f"{KB}/_trash/withheld.md")
    assert deletion.tombstone_path is not None and (plain_vault / source).is_file()

    report = full_report(capsys, plain_vault)

    assert {
        "path": source, "new_path": "Insights/withheld.md", "rule": "lifecycle_tombstone", "approval": None,
    } in report["disclosure"]["path_authority"]["changes"]["items"]

    with library_scope():
        receipts.reconcile(plain_vault)  # the step that the refusal of `--apply` names for this file
    assert not full_report(capsys, plain_vault)["disclosure"]["path_authority"]["changes"]["items"]


def test_a_marked_raw_folder_and_a_marked_orphan_page_keep_their_mark(plain_vault, capsys):
    raw_folder = f"{KB}/Sources/Articles/{raw_protection.PREFIX}samples"
    (plain_vault / raw_folder).mkdir(parents=True)
    original = f"{raw_folder}/manual.txt"
    (plain_vault / original).write_bytes(b"Archived original.")
    orphan = f"{KB}/Notes/Insights/{raw_protection.PREFIX}orphan.md"
    (plain_vault / orphan).write_text("---\ntype: insight\ntitle: An old note\n---\n", encoding="utf-8")

    report = full_report(capsys, plain_vault)

    moved = {row["current_path"]: row["new_path"] for row in report["moves"]["folder_only"]["items"]}
    assert raw_protection.marked(moved[original])
    assert raw_protection.marked(moved[orphan])


def test_a_current_raw_release_keeps_its_exact_path_and_hash(plain_vault, capsys):
    original = f"{KB}/Sources/Articles/{raw_protection.PREFIX}table.txt"
    companion = f"{original}.md"
    payload = b"A retained original.\n"
    (plain_vault / original).write_bytes(payload)
    identity = "00000000-0000-4000-8000-000000000912"
    protected = raw_protection.protect(
        f"---\nexomem_id: {identity}\n---\n\n# Original companion\n", artifact_path=original,
        digest=hashlib.sha256(payload).hexdigest(),
    ).encode()
    (plain_vault / companion).write_bytes(protected)
    binding, _, digest = raw_protection.binding(plain_vault, companion)
    grant = plain_vault / KB / "_Governance/grants/release.yaml"
    grant.parent.mkdir(parents=True)
    grant.write_text(yaml.safe_dump({
        "governance_version": 1, "id": "01ARZ3NDEKTSV4RRFFQ69G5FB9", "kind": "raw-artifact",
        "path": companion, "ref": binding["original_ref"], "content_hash": digest,
        "to_audience": "external", "released_at": "2026-01-02T00:00:00Z", "why": "Approved for a supplier.",
        "raw_protection": {
            "version": 1, "artifact_sha256": binding["artifact_sha256"], "revision": binding["revision"],
            "surface": "local", "issuer_family": "fixture", "purpose": None, "includes_location": True,
        },
    }), encoding="utf-8")

    report = full_report(capsys, plain_vault)

    [change] = report["disclosure"]["path_authority"]["changes"]["items"]
    assert change["rule"] == "exact_release_grant" and change["path"] == companion
    assert change["new_path"] == companion.removeprefix(f"{KB}/")

    (plain_vault / original).write_bytes(b"The original changed since approval.\n")
    report = full_report(capsys, plain_vault)
    assert report["disclosure"]["path_authority"]["changes"]["items"] == []


def test_a_vault_with_no_policy_and_no_access_file_reports_none_and_zero_differences(
    plain_vault, capsys
):
    """No policy is a stated state with zero differences, never an unknown that an operator must chase."""
    report = full_report(capsys, plain_vault)
    disclosure = report["disclosure"]

    assert (disclosure["scopes"]["state"], disclosure["access_tiers"]["state"]) == ("none", "none")
    assert disclosure["figures"] == {
        "differences": 0,
        "scopes_changed": 0,
        "tiers_changed": 0,
        "broken_inheritance_edges": 0,
        "untranslatable_selectors": 0,
    }
    assert "Disclosure differences: 0 (" in report["outcome"]


@pytest.fixture
def renamed_note_vault(tmp_path):
    schema = tmp_path / KB / "_Schema"
    schema.mkdir(parents=True)
    (schema / "SKILL.md").write_text("")
    note = tmp_path / KB / "Notes/Insights/old-name.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\ntype: insight\ntitle: A finding\n---\n\n# A finding\n")
    return tmp_path


def test_apply_preflight_names_a_path_ref_to_a_renamed_page(renamed_note_vault):
    restrict_external(renamed_note_vault, f'refs: ["{KB}/Notes/Insights/old-name.md"]')

    with pytest.raises(OpError, match="Replace the untranslatable path selectors") as refused:
        preflight.require_plan(plan(renamed_note_vault))

    assert refused.value.code == "RELAYOUT_PATH_REFERENCE"


def test_apply_preflight_names_a_changed_access_tier(renamed_note_vault):
    (renamed_note_vault / KB / "_access.yaml").write_text('readonly: ["Notes/Insights/old-name.md"]\n')

    with pytest.raises(OpError, match="Resolve the scope or access changes") as refused:
        preflight.require_plan(plan(renamed_note_vault))

    assert refused.value.code == "RELAYOUT_DISCLOSURE_CHANGED"


@pytest.mark.parametrize(
    ("wrapper", "inside", "repair"),
    [
        (KB, KB.lower(), f"First add the new path of the folder {KB.lower()} inside {KB} to each access rule"),
        ("sources", "Reference", "This vault stays in its current layout."),
    ],
)
def test_apply_preflight_refuses_a_managed_folder_whose_name_the_new_root_also_uses(
    renamed_note_vault, monkeypatch, wrapper, inside, repair,
):
    """A page that comes back to its old place could then not be told from one at its new place, so nothing would
    withhold it."""
    (renamed_note_vault / KB).rename(renamed_note_vault / wrapper)
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", wrapper)
    page = renamed_note_vault / wrapper / inside / "page.md"
    page.parent.mkdir()
    page.write_text("# A page\n")

    with pytest.raises(OpError) as refused:
        preflight.require_plan(plan(renamed_note_vault))

    assert refused.value.code == "RELAYOUT_PATH_COLLISION"
    assert f"The managed folder {wrapper} has the name" in str(refused.value) and repair in str(refused.value)


def test_retiring_the_notes_hub_cannot_drop_its_scope(renamed_note_vault, capsys):
    hub = f"{KB}/Notes/index.md"
    (renamed_note_vault / hub).write_text("# Notes\n\nOwner's navigation.\n", encoding="utf-8")
    restrict_external(renamed_note_vault, f'paths: ["{hub}"]')

    report = disclosure_of(capsys, renamed_note_vault)
    assert any(hub in paths_of(scope["leaving_sample"]) for scope in report["scopes"]["items"]["items"])
    with pytest.raises(OpError, match="Resolve the scope or access changes") as refused:
        preflight.require_plan(plan(renamed_note_vault))
    assert refused.value.code == "RELAYOUT_DISCLOSURE_CHANGED"


def test_a_class_scoped_hub_keeps_its_notes_folder(stored, writer):  # noqa: F811
    hub = f"{KB}/Notes/index.md"
    restrict_external(stored, 'sensitivity: ["health"]')
    write.commit(writer, put(hub, b"---\nsensitivity: [health]\n---\n\n# Notes\n"))
    assert not projector.drain(stored, writer)

    planned = plan(stored)
    assert planned.moved[hub] == "Notes/index.md"
    assert planned.kept_in_notes == (hub,)
    assert not planned.retired
    preflight.require_plan(planned)


def test_a_hub_presence_change_checks_the_actual_exact_release_bytes(renamed_note_vault):
    root = renamed_note_vault
    hub = f"{KB}/Notes/index.md"
    dependency = f"{KB}/Notes/Insights/old-name.md"
    approved = b"# Notes\n"
    later = b"# Revised notes\n"
    (root / hub).write_bytes(approved)
    grant = governance_policy.ReleaseGrant(
        id="01ARZ3NDEKTSV4RRFFQ69G5FB2",
        source=f"{KB}/_Governance/grants/hub.yaml",
        path=hub,
        ref="exomem://memory/00000000-0000-4000-8000-000000000001",
        content_hash=hashlib.sha256(approved).hexdigest(),
        to_audience="external",
        released_at="2026-01-02T00:00:00Z",
        why="Release the reviewed navigation page.",
        bridge_scope="review",
        bridge_of=(governance_policy.ReleaseDependency(
            ref="exomem://memory/00000000-0000-4000-8000-000000000002",
            path=dependency,
            content_hash=hashlib.sha256((root / dependency).read_bytes()).hexdigest(),
            restriction_signature="0" * 64,
        ),),
        strip_provenance=(),
    )
    compiled = governance_policy.Policy(fingerprint="fixture", release_grants=(grant,))
    tombstones = lifecycle.tombstone_snapshot(root)
    surviving = {dependency: dependency}

    active = path_authority.compare(root, surviving, (), compiled, tombstones, retired=(hub,))
    assert [(change.path, change.rule) for change in active.changes] == [(hub, path_authority.EXACT_RELEASE)]
    (root / hub).write_bytes(later)
    stale = path_authority.compare(root, surviving, (), compiled, tombstones, retired=(hub,))
    assert not stale.changes and stale.unresolved is None

    (root / hub).unlink()
    reactivated = path_authority.compare(root, surviving, (), compiled, tombstones, restored={hub: approved})
    assert [(change.path, change.rule) for change in reactivated.changes] == [(hub, path_authority.EXACT_RELEASE)]
    still_stale = path_authority.compare(root, surviving, (), compiled, tombstones, restored={hub: later})
    assert not still_stale.changes and still_stale.unresolved is None


def test_a_scope_that_selects_pages_by_path_loses_the_pages_the_plan_renames(
    governed_vault, capsys
):
    """A path glob and a path ref are written against today's names, so a renamed page leaves its scope."""
    disclosure = disclosure_of(capsys, governed_vault)

    renamed = scope_named(disclosure, "renamed")
    assert (renamed["members_before"], renamed["members_after"]) == (2, 0)
    assert renamed["entering"] == 0
    assert paths_of(renamed["leaving_sample"]) == {
        f"{KB}/Notes/Insights/dup-1.md",
        f"{KB}/Notes/Insights/rust-go.md",
    }


def test_a_scope_over_a_renamed_area_keeps_every_member_once_its_paths_are_translated(
    governed_vault, capsys
):
    """A scope over the Insights area and a scope over a project keep their members: the planner translates their paths."""
    (governed_vault / "Insights/Idea.md").unlink()
    disclosure = disclosure_of(capsys, governed_vault)

    for name in ("area", "project"):
        scope = scope_named(disclosure, name)
        assert scope["members_before"] == scope["members_after"] > 0
        assert (scope["entering"], scope["leaving"]) == (0, 0)


def test_a_scope_keeps_an_unmanaged_page_when_its_selector_is_translated(governed_vault, capsys):
    scope_file = governed_vault / KB / "_Governance/scopes/area.yaml"
    scope_file.write_text(scope_file.read_text().replace(f"{KB}/Notes/Insights/**", "Notes/Insights/**"))
    outside = "Notes/Insights/Outside.md"
    page = governed_vault / outside
    page.parent.mkdir(parents=True)
    page.write_text("# Outside the managed folder\n")

    disclosure = disclosure_of(capsys, governed_vault)

    area = scope_named(disclosure, "area")
    # The rule takes in `Insights/` and the folder as written, so the page stays in it.
    assert outside not in paths_of(area["leaving_sample"]) | paths_of(area["entering_sample"])
    assert area["members_before"] <= area["members_after"]


def test_the_plan_counts_a_page_that_a_rule_holds_at_its_other_place_after_the_move(governed_vault, capsys):
    """No registry names `Garden`, so in the root layout a rule for `Notes/Garden/` holds the pages of `Garden/` too."""
    scopes = governed_vault / KB / "_Governance/scopes"
    rest = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
    (scopes / "rest.yaml").write_text(f"governance_version: 1\nid: {rest}\nname: rest\nresidual: true\n")
    garden = (scopes / "area.yaml").read_text().split("paths:")[0]
    (scopes / "area.yaml").write_text(f'{garden}paths: ["Notes/Garden/**"]\nrefs: ["Notes/Garden/Bed.md"]\n')
    pages = {f"{KB}/Notes/Garden/Bed.md", "Garden/Shed.md"}
    for page in pages:
        (governed_vault / page).parent.mkdir(parents=True, exist_ok=True)
        (governed_vault / page).write_text("# A page of the garden\n")

    disclosure = disclosure_of(capsys, governed_vault)

    area, residual = (scope_named(disclosure, name) for name in ("area", "rest"))
    assert (area["members_before"], area["members_after"], area["leaving"]) == (1, 2, 0)
    assert paths_of(area["entering_sample"]) == {"Garden/Shed.md"}
    # The page keeps every scope that it has. The other scope is added.
    assert not pages & paths_of(residual["leaving_sample"])
    assert not [item for item in disclosure["untranslatable_selectors"]["items"] if "Garden" in item["value"]]


def test_the_plan_lists_each_selector_that_names_a_page_whose_name_changes(governed_vault, capsys):
    """The plan reports selectors that lose pages to title naming or partition flattening."""
    disclosure = disclosure_of(capsys, governed_vault)

    listed = {
        (item["field"], item["value"]): item["examples"]
        for item in disclosure["untranslatable_selectors"]["items"]
    }
    assert listed == {
        ("paths", f"{KB}/Notes/Insights/dup-*"): [f"{KB}/Notes/Insights/dup-1.md"],
        ("paths", f"{KB}/Notes/Research/Pricing/*"): [
            f"{KB}/Notes/Research/Pricing/pricing-experiments.md",
            f"{KB}/Notes/Research/Pricing/pricing-model.md",
        ],
        ("refs", f"{KB}/Notes/Insights/rust-go.md"): [f"{KB}/Notes/Insights/rust-go.md"],
    }


def test_a_page_that_moves_without_a_frame_pointer_leaves_the_media_scope_of_its_video(
    governed_vault, capsys
):
    """A frame takes its video page's scopes only while its pointer names the video; an unrepointed one loses them."""
    disclosure = disclosure_of(capsys, governed_vault)

    media = scope_named(disclosure, "media")
    assert paths_of(media["leaving_sample"]) == {f"{GHOST}.frames/frame-001.md"}


def test_an_inheritance_edge_that_breaks_names_its_reason_and_what_the_page_gets_instead(
    governed_vault, capsys
):
    """Only the frame whose video file is missing breaks. A video page that is renamed takes its frames along."""
    disclosure = disclosure_of(capsys, governed_vault)

    broken = {
        item["page"]: (item["reason"], item["effect"])
        for item in disclosure["broken_inheritance_edges"]["items"]
    }
    assert broken == {
        f"{GHOST}.frames/frame-001.md": (
            "frame_pointer_not_repointed",
            "page_takes_its_own_scopes_only",
        ),
    }
    assert disclosure["files_not_evaluated"]["membership_unresolved_after"] == 0


def test_the_frames_of_a_video_with_a_titled_page_keep_inheriting_its_scopes(
    governed_vault, capsys
):
    """A frame inherits from the page named after its video; a title name for that page would cut it off."""
    add_video_with_titled_pages(governed_vault)
    disclosure = disclosure_of(capsys, governed_vault)

    broken = {item["page"] for item in disclosure["broken_inheritance_edges"]["items"]}
    assert broken == {f"{GHOST}.frames/frame-001.md"}
    assert disclosure["files_not_evaluated"]["membership_unresolved_after"] == 0


def test_the_plan_reports_a_frame_whose_parent_page_cannot_move(governed_vault, capsys):
    video = f"{KB}/Notes/Insights/clip.mp4"
    frame = f"{video}.frames/frame.md"
    (governed_vault / video).write_bytes(b"video")
    (governed_vault / f"{video}.md").write_text("# Clip\n", encoding="utf-8")
    collision = governed_vault / KB / "Insights" / "clip.mp4.md"
    collision.parent.mkdir()
    collision.write_text("# Another clip\n", encoding="utf-8")
    (governed_vault / frame).parent.mkdir()
    (governed_vault / frame).write_text(f"---\nparent_media: {video}\n---\n", encoding="utf-8")

    disclosure = disclosure_of(capsys, governed_vault)

    (edge,) = [item for item in disclosure["broken_inheritance_edges"]["items"] if item["page"] == frame]
    assert edge["reason"] == "parent_page_absent_after_the_move"
    assert disclosure["files_not_evaluated"]["membership_unresolved_after"] == 1


def test_the_access_tier_of_a_page_that_the_plan_renames_changes_when_the_prefix_names_the_file(
    governed_vault, capsys
):
    """An access prefix that names a single file stops matching once the file has its title as a name."""
    tiers = disclosure_of(capsys, governed_vault)["access_tiers"]

    assert tiers["state"] == "evaluated"
    assert tiers["files_whose_tier_changes"] == 1
    (change,) = tiers["changes"]
    assert (change["from"], change["to"]) == ("readonly", "read-write")
    assert paths_of(change["sample"]) == {f"{KB}/Notes/Insights/hidden.md"}
    prefixes = tiers["prefixes"]
    assert (prefixes["values"], prefixes["maps"], prefixes["does_not_map"]) == (3, 2, 1)
    (unmapped,) = prefixes["values_that_do_not_map"]["items"]
    assert (unmapped["value"], unmapped["files_after"]) == ("Notes/Insights/hidden.md", 0)
    # The excluded folder keeps its single page, so its tier does not move.
    assert tiers["files_by_tier_today"]["excluded"] == tiers["files_by_tier_after"]["excluded"] == 1


def test_the_report_counts_a_page_that_an_entry_holds_only_after_the_move(governed_vault, capsys):
    """In `root` an entry `Notes/Later` holds `Later/` too, so a page of that top folder changes its tier."""
    access = governed_vault / KB / "_access.yaml"
    access.write_text("excluded:\n  - Notes/Later\n", encoding="utf-8")
    page = governed_vault / KB / "Later" / "page.md"
    page.parent.mkdir()
    page.write_text("---\ntype: insight\ntitle: Page\n---\n", encoding="utf-8")

    (change,) = disclosure_of(capsys, governed_vault)["access_tiers"]["changes"]

    assert (change["from"], change["to"], change["files"]) == ("read-write", "excluded", 1)


def test_a_tier_change_is_counted_for_every_file_while_its_sample_stays_short(
    governed_vault, capsys
):
    """Twenty-five pages lose their read-only tier: the report says 26 files, and lists 20 as a sample."""
    access = governed_vault / KB / "_access.yaml"
    config = yaml.safe_load(access.read_text(encoding="utf-8"))
    for number in range(25):
        name = f"bulk-{number:02d}"
        page = governed_vault / KB / "Notes" / "Insights" / f"{name}.md"
        page.write_text(f"---\ntype: insight\ntitle: Bulk note {number:02d}\n---\n", "utf-8")
        config["readonly"].append(f"Notes/Insights/{name}.md")
    access.write_text(yaml.safe_dump(config), encoding="utf-8")

    tiers = disclosure_of(capsys, governed_vault)["access_tiers"]

    (change,) = tiers["changes"]
    assert (change["from"], change["to"]) == ("readonly", "read-write")
    assert tiers["files_whose_tier_changes"] == change["files"] == 26
    assert (len(change["sample"]), change["sample_limit"]) == (20, 20)


def test_files_that_a_container_or_a_companion_gives_their_scopes_are_not_evaluated(
    governed_vault, capsys
):
    """The plan reads no binding, so path-only scopes for these files would pass as the whole answer."""
    add_container_member_and_companion(governed_vault)
    report = full_report(capsys, governed_vault)
    disclosure = report["disclosure"]
    held = disclosure["files_not_evaluated"]

    # The member's page and its artifact sit in the payload tree; the memo binary is a companion's artifact.
    assert (held["scopes_from_a_document_container"], held["scopes_from_a_companion"]) == (2, 1)
    # Every planned file is evaluated or counted under a reason; none is both.
    outside_files = sum(entry["files"] for entry in report["outside_content"]["entries"]["items"])
    assert disclosure["files_evaluated"] + sum(held.values()) == report["counts"]["files"] + outside_files


def test_the_plan_reports_the_scope_that_loses_a_flattened_partition(governed_vault, capsys):
    report = full_report(capsys, governed_vault)

    partition = scope_named(report["disclosure"], "partition")
    assert (partition["members_before"], partition["members_after"]) == (2, 0)
    assert "o1_flatten" not in report["alternatives"]


def test_a_policy_that_does_not_compile_is_unknown_and_never_an_empty_diff(governed_vault, capsys):
    """An empty difference would tell the operator to proceed on a policy that the plan could not read."""
    broken = governed_vault / KB / "_Governance" / "scopes" / "broken.yaml"
    broken.write_text(": : [\n", encoding="utf-8")

    report = full_report(capsys, governed_vault)

    disclosure = report["disclosure"]
    assert disclosure["scopes"]["state"] == "unknown"
    assert "invalid_yaml" in disclosure["scopes"]["detail"]
    # A compile warning does not block a policy, so it is not the reason given.
    assert "SCOPE_CANNOT_SELECT_MEDIA" not in disclosure["scopes"]["detail"]
    figures = disclosure["figures"]
    assert figures["scopes_changed"] == figures["untranslatable_selectors"] == "unknown"
    assert figures["differences"] == "unknown"
    assert "Disclosure differences: unknown (" in report["outcome"]
    # What does not depend on the policy is still read.
    assert disclosure["access_tiers"]["state"] == "evaluated"
    assert figures["tiers_changed"] == 2
    assert figures["broken_inheritance_edges"] == 1


def test_an_access_file_that_does_not_parse_is_unknown_and_never_all_open(governed_vault, capsys):
    """An unreadable access file must not read as no restriction: the diff is unknown for the tiers."""
    (governed_vault / KB / "_access.yaml").write_text("readonly: [unclosed\n", encoding="utf-8")

    report = full_report(capsys, governed_vault)

    disclosure = report["disclosure"]
    assert disclosure["access_tiers"]["state"] == "unknown"
    assert disclosure["figures"]["tiers_changed"] == "unknown"
    assert disclosure["figures"]["differences"] == "unknown"
    assert "Disclosure differences: unknown (" in report["outcome"]
    # The scopes do not read that file, so they are still evaluated.
    assert disclosure["scopes"]["state"] == "evaluated"
    assert scope_named(disclosure, "area")["entering"] == 1


def test_the_edits_of_collection_and_part_pages_are_listed_apart_and_written_nowhere(
    plain_vault, capsys
):
    """The collection store and the part writer own these pages; the plan names their edits and writes none."""
    add_links_from_collection_and_part_pages(plain_vault)
    before = tree_state(plain_vault)

    report = full_report(capsys, plain_vault)

    assert tree_state(plain_vault) == before
    foreign = report["links_in_collection_and_part_pages"]
    assert foreign["pages_scanned"] == 2
    assert {edit["page"] for edit in foreign["edits"]["items"]} == {RECORD_PAGE, PART_PAGE}
    counts = report["counts"]
    assert counts["link_edits_in_collection_and_part_pages"] == 2
    # The headline count of edits is the pages that Evermatter owns, so these two are not in it.
    assert counts["link_edits"] == 5
    assert "2 more link edits" in report["outcome"]


def test_a_link_to_a_missing_collection_page_is_counted_as_retired_and_not_as_unresolved(
    plain_vault, tmp_path_factory, capsys
):
    """A link into a collection layer that resolves to no page is a retired collection path, not a link to repair."""
    baseline = full_report(capsys, plain_vault)["counts"]["links_unresolved"]
    with_links = tmp_path_factory.mktemp("with_collection_links")
    build_nested_vault(with_links)
    add_links_from_collection_and_part_pages(with_links)

    report = full_report(capsys, with_links)

    assert report["counts"]["links_unresolved"] == baseline
    assert report["counts"]["links_to_retired_collection_paths"] == 2
    assert {item["page"] for item in report["to_retired_collection_paths"]["items"]} == {
        RECORD_PAGE,
        RETIRED_LINKER,
    }


def test_a_class_scope_leaves_every_moved_page_resolved(stored, capsys):  # noqa: F811
    """A move keeps the classes that each file holds, so a class scope must not leave a page unresolved."""
    restrict_external(stored, 'sensitivity: ["health"]')
    capsys.readouterr()  # the migration's own report

    disclosure = disclosure_of(capsys, stored)

    assert disclosure["scopes"]["state"] == "evaluated"
    assert disclosure["files_evaluated"] > 0
    not_evaluated = disclosure["files_not_evaluated"]
    assert (not_evaluated["membership_unresolved_today"], not_evaluated["membership_unresolved_after"]) == (0, 0)
    # The class scope is named as not evaluated, never reported as an evaluated scope with 0 members.
    assert disclosure["scopes"]["not_evaluated_class_scopes"] == ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]
    assert "01ARZ3NDEKTSV4RRFFQ69G5FAV" not in {item["scope"] for item in disclosure["scopes"]["items"]["items"]}
    preflight.require_plan(plan(stored))

def test_a_class_scope_that_a_binding_places_by_path_is_counted(stored, capsys, monkeypatch):  # noqa: F811
    """A registry binding keyed by a class scope places files by path; the plan once crashed on that scope's id."""
    restrict_external(stored, 'sensitivity: ["health"]')
    # A real vault holds path scopes beside its class scopes; with none, the move's policy would be empty.
    (governance_policy.governance_root(stored) / "scopes" / "notes.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nname: Notes\npaths: ["Notes/**"]\n'
    )
    capsys.readouterr()  # the migration's own report
    class_scope = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    real = disclosure_module._assignment

    def bound_to_the_class_scope(*args, **kwargs):
        # Stands in for a configured private binding: building one needs the whole connector-boundary setup.
        _assigned, public = real(*args, **kwargs)
        return (lambda path: frozenset((class_scope,))), public

    monkeypatch.setattr(disclosure_module, "_assignment", bound_to_the_class_scope)

    disclosure = disclosure_of(capsys, stored)

    assert disclosure["scopes"]["not_evaluated_class_scopes"] == [class_scope]
    (placed,) = [item for item in disclosure["scopes"]["items"]["items"] if item["scope"] == class_scope]
    assert placed["members_before"] > 0 and placed["members_after"] > 0
