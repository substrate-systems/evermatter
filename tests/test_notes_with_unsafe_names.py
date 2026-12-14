"""A note saved under a name that today's writers refuse is still reached, and one move gives it a safe name.

Before new file names were folded through NFKC, a note titled with a full-width colon (`Plan：notes`)
kept that character in its file name. NFKC turns it into a colon, which no vault name may hold, so every
door refused the note as if it did not exist and a folder listing left it out without saying so. The
end-to-end test drives the real MCP server over a temporary vault holding such a note.
"""

from __future__ import annotations

import asyncio
import shutil
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from fastmcp import Client

from evermatter import call_ledger, commands, layout, page_ids, title_occupancy, writer_lease
from evermatter import server as server_module
from evermatter.governance.principal import library_scope
from evermatter.vault import normalize_wikilink
from tests.conftest import FIXTURE_VAULT, bind_root_vault, initialize_vault_state_offline

INSIGHTS = "Knowledge Base/Notes/Insights"
OLD_NAME = "Plan：notes.md"
OLD = f"{INSIGHTS}/{OLD_NAME}"
SAFE = f"{INSIGHTS}/Plan notes.md"
IDENTITY = "5f0c2a7e-3b1d-4c8e-9a6f-1d2e3c4b5a69"
LINKING = f"{INSIGHTS}/rollout-review.md"
ROLLOUT = f"{INSIGHTS}/percentage-based-feature-flag-rollout.md"


def _write_old_note(vault: Path, folder: str = INSIGHTS) -> bytes:
    """Write the note as a release before the NFKC name rule saved it, with a page that links to it."""
    note = (
        "---\ntype: insight\nstatus: active\ntitle: Plan：notes\n"
        f"evermatter_id: {IDENTITY}\ncreated: 2026-06-14\nupdated: 2026-06-14\ntags: [planning]\n---\n\n"
        "# Plan：notes\n\n## Observations\n\n- [finding] The quokka rollout waits for the second review.\n"
    ).encode()
    (vault / folder / OLD_NAME).write_bytes(note)
    (vault / folder / "rollout-review.md").write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-06-14\nupdated: 2026-06-14\ntags: [planning]\n---\n\n"
        "# Rollout review\n\n## Relations\n\n- supports [[Plan：notes]]\n",
        encoding="utf-8",
    )
    return note


@pytest.fixture
def build(vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    yield lambda: server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


async def _tool(client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(*public_call(name, arguments), raise_on_error=False)
    assert result.structured_content is not None
    return result.structured_content


def test_a_note_named_with_a_fullwidth_colon_is_read_edited_listed_and_moved_to_a_safe_name(build, vault: Path) -> None:
    """Every door refused such a note as missing, so it could not be read, edited, listed or renamed."""
    _write_old_note(vault)
    head = page_ids.id_head(IDENTITY, OLD)

    async def run() -> None:
        async with Client(build()) as client:
            by_path = await _tool(client, "read_page", {"page": OLD})
            assert "quokka rollout" in by_path["body"], by_path
            assert by_path["id"].startswith(f"{head}.")
            by_title = await _tool(client, "read_page", {"page": "Plan：notes"})
            assert by_title["id"] == by_path["id"], by_title
            by_id = await _tool(client, "read_page", {"page": by_path["id"]})
            assert "quokka rollout" in by_id["body"], by_id

            found = await _tool(client, "search_memory", {"query": "quokka rollout"})
            assert [hit["title"] for hit in found["result"]["hits"]] == ["Plan：notes"], found
            listed = await _tool(client, "inspect_memory", {"operation": "files.list", "arguments": {"path": INSIGHTS}})
            assert OLD_NAME in [entry["name"] for entry in listed["entries"]], listed

            edited = await _tool(client, "edit_note", {
                "note": by_path["id"], "action": "replace_text",
                "old_text": "second review", "new_text": "security review", "why": "the review changed",
            })
            assert "error" not in edited, edited
            # The edit lands in the file the note already has: no copy under another name.
            assert "security review" in (vault / OLD).read_text(encoding="utf-8")
            assert not (vault / SAFE).exists()

            # The rescue: moving the note onto its own path gives it the name a new note of its title gets.
            moved = await _tool(client, "manage_memory", {"operation": "files.move", "arguments": {"old_path": OLD, "new_path": OLD}})
            assert moved["user_summary"].startswith(f"Moved {OLD} -> {SAFE} "), moved

            after = await _tool(client, "read_page", {"page": "Plan：notes"})
            assert after["id"].startswith(f"{head}."), after
            assert "security review" in after["body"]

    asyncio.run(run())

    assert not (vault / OLD).exists()
    assert "security review" in (vault / SAFE).read_text(encoding="utf-8")
    assert "title: Plan：notes" in (vault / SAFE).read_text(encoding="utf-8")
    assert "[[Plan notes]]" in (vault / LINKING).read_text(encoding="utf-8")


def test_the_rescue_never_takes_a_name_another_page_holds_and_writers_keep_refusing_the_name(vault: Path) -> None:
    """A rescue that replaced the page already at the safe name, a writer that made a new full-width colon name, or a
    write on the page that failed with a message naming no way out."""
    note = _write_old_note(vault)
    taken = (vault / INSIGHTS / "rrf-fusion-beats-score-normalization.md").read_bytes()
    (vault / SAFE).write_bytes(taken)
    other = ROLLOUT
    rescue = r"move it onto its own path to rename it Plan notes\.md"

    with library_scope():
        with pytest.raises(ValueError, match=r"INVALID_PATH: Rollout：plan\.md holds a character .* use Rollout plan\.md"):
            commands.op_move_file(vault, old_path=other, new_path=f"{INSIGHTS}/Rollout：plan.md")
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: Launch：notes\.md holds a character.*: use Launch notes\.md"):
            commands.op_create_file(vault, path=f"{INSIGHTS}/Launch：notes.md", content="# Launch\n\nBody.\n")
        with pytest.raises(ValueError, match=rf"UNSAFE_PATH: .*cannot be deleted under that name; {rescue}"):
            commands.op_delete(vault, path=OLD, confirm=True)
        with pytest.raises(ValueError, match=rf"UNSAFE_PATH: .*cannot be appended to under that name; {rescue}"):
            commands.op_append_to_file(vault, path=OLD, content="- [finding] One more.\n")
        with pytest.raises(ValueError, match=rf"UNSAFE_PATH: .*if a page already has this name, {rescue}"):
            commands.op_create_file(vault, path=OLD, content="# Plan\n\nBody.\n", overwrite=True)
        assert (vault / OLD).read_bytes() == note
        # The safe name is taken, so the rescue takes the number a new page of that name would take.
        moved = commands.op_move_file(vault, old_path=OLD, new_path=OLD)

    assert moved["new_path"] == f"{INSIGHTS}/Plan notes (2).md", moved
    assert "title: Plan：notes" in (vault / moved["new_path"]).read_text(encoding="utf-8")
    assert (vault / SAFE).read_bytes() == taken
    assert "[[Plan notes (2)]]" in (vault / LINKING).read_text(encoding="utf-8")
    assert (vault / other).is_file() and not (vault / INSIGHTS / "Rollout：plan.md").exists()
    assert sorted(path.name for path in (vault / INSIGHTS).glob("Launch*")) == []


def _write_page(vault: Path, rel: str, title: str, relation: str) -> None:
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text(
        f"---\ntype: insight\nstatus: active\ntitle: {title}\ncreated: 2026-06-14\nupdated: 2026-06-14\n"
        f"tags: [planning]\n---\n\n# {title}\n\n## Observations\n\n- [finding] The guide covers the pilot.\n\n"
        f"## Relations\n\n- supports [[{relation}]]\n",
        encoding="utf-8",
    )


def _rescue_keeps_the_bare_link(vault: Path, folder: str, holder: str) -> None:
    """Rescue the old note in `folder` while a bare link `[[Plan notes]]` reaches `holder`, and check it still does."""
    citing = f"{folder}/pilot-review.md"
    _write_page(vault, citing, "Pilot review", "Plan notes")
    assert normalize_wikilink("Plan notes", vault, strict=True)[0] == holder.removesuffix(".md")

    with library_scope():
        moved = commands.op_move_file(vault, old_path=f"{folder}/{OLD_NAME}", new_path=f"{folder}/{OLD_NAME}")

    assert moved["new_path"] == f"{folder}/Plan notes (2).md", moved
    assert not (vault / folder / "Plan notes.md").exists()
    assert "title: Plan：notes" in (vault / moved["new_path"]).read_text(encoding="utf-8")
    # The bare link still reaches the page it reached before, and the rescued page keeps its own link.
    assert normalize_wikilink("Plan notes", vault, strict=True)[0] == holder.removesuffix(".md")
    assert "- supports [[Plan notes]]" in (vault / citing).read_text(encoding="utf-8")
    assert "[[Plan notes (2)]]" in (vault / folder / "rollout-review.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("style", ["title", "slug"])
@pytest.mark.parametrize(
    ("holder", "title"),
    [
        (f"{INSIGHTS}/planning-guide.md", "Plan notes"),
        ("Knowledge Base/Notes/Patterns/Plan notes.md", "Pattern guide"),
        ("Reference/Plan notes.md", "Pattern guide"),
    ],
    ids=["title", "file-in-another-folder", "file-outside-the-managed-folder"],
)
def test_the_rescue_skips_a_name_that_a_bare_link_reaches(
    vault: Path, monkeypatch: pytest.MonkeyPatch, style: str, holder: str, title: str
) -> None:
    """A rescue that took another page's title, or the file name of a page in another folder or outside the managed
    folder, so a bare link to that page reached the rescued page or became ambiguous. The safe name is title-shaped in
    a slug-style vault too."""
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", style)
    _write_old_note(vault)
    _write_page(vault, holder, title, "percentage-based-feature-flag-rollout")
    _rescue_keeps_the_bare_link(vault, INSIGHTS, holder)


def test_a_restricted_callers_rescue_takes_a_suffix_that_no_withheld_page_decides(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rescue numbered ` (2)` told a caller who cannot see every page that a withheld page holds the name."""
    from evermatter.governance import egress

    _write_old_note(vault)
    taken = vault / INSIGHTS / "rrf-fusion-beats-score-normalization.md"
    (vault / SAFE).write_bytes(taken.read_bytes())
    monkeypatch.setattr(egress, "caller_restricted", lambda _root, **_kw: True)

    with library_scope():
        moved = commands.op_move_file(vault, old_path=OLD, new_path=OLD)

    name = Path(moved["new_path"]).name
    assert name != "Plan notes (2).md", moved
    assert name.startswith("Plan notes (") and name.endswith(").md"), moved


@pytest.mark.parametrize("style", ["title", "slug"])
def test_the_rescue_in_a_root_vault_skips_a_name_that_an_unmanaged_page_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, style: str
) -> None:
    """A `root` vault counted only its owned pages, so a rescue took the file name of a page in a folder that the
    layout record leaves unmanaged, and a bare link to that page became ambiguous."""
    root = tmp_path / "rootvault"
    shutil.copytree(FIXTURE_VAULT / "Knowledge Base", root)
    bind_root_vault(root, monkeypatch)
    (root / "_Schema" / layout.RECORD_NAME).write_text("layout: root\nunmanaged: [Archive]\n", encoding="utf-8")
    initialize_vault_state_offline(root, source="root layout fixture")
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", style)
    folder, holder = "Notes/Insights", "Archive/Plan notes.md"
    _write_old_note(root, folder)
    _write_page(root, holder, "Pattern guide", "percentage-based-feature-flag-rollout")
    assert not title_occupancy.owned_pages(root)(holder)
    _rescue_keeps_the_bare_link(root, folder, holder)


def test_the_rescue_skips_a_name_that_a_moved_page_still_answers_to(vault: Path) -> None:
    """A rescue that took the file name a page left: a bare link to that old name reached the moved page through its
    prior name, and then reached the rescued page instead, because a live name beats a prior one."""
    _write_old_note(vault)
    left = "Knowledge Base/Notes/Patterns/Plan notes.md"
    holder = "Knowledge Base/Notes/Patterns/pattern-guide.md"
    _write_page(vault, left, "Pattern guide", "percentage-based-feature-flag-rollout")
    with library_scope():
        commands.op_move_file(vault, old_path=left, new_path=holder)
    _rescue_keeps_the_bare_link(vault, INSIGHTS, holder)


def test_a_kept_name_in_sources_or_evidence_meets_the_tree_rule_first_and_no_folder_takes_a_kept_name(
    vault: Path,
) -> None:
    """A refusal that named a rename where the retry then failed APPEND_ONLY, or a folder writer that still made a
    name no write door then reached. Evidence allows appends and a move within itself, so only there the rescue holds."""
    evidence = "Knowledge Base/Evidence/warranty-claim"
    (vault / evidence).mkdir(parents=True)
    receipt = f"{evidence}/Receipt：scan.md"
    (vault / receipt).write_text("# Receipt\n\nThe receipt for the kettle.\n", encoding="utf-8")
    source = "Knowledge Base/Sources/Articles/Draft：copy.md"
    (vault / source).write_text("---\ntype: source\n---\n\n# Draft\n\nBody.\n", encoding="utf-8")

    with library_scope():
        for page in (receipt, source):
            with pytest.raises(ValueError, match=r"APPEND_ONLY: .*Deletions are forbidden"):
                commands.op_delete(vault, path=page, confirm=True)
            with pytest.raises(ValueError, match=r"APPEND_ONLY: .*Use `add` for sources or `preserve` for evidence"):
                commands.op_create_file(vault, path=page, content="# Receipt\n\nBody.\n", overwrite=True)
        with pytest.raises(ValueError, match=r"APPEND_ONLY: .*Sources/ which is immutable"):
            commands.op_append_to_file(vault, path=source, content="More.\n")
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: .*move it onto its own path to rename it Receipt scan\.md"):
            commands.op_append_to_file(vault, path=receipt, content="The kettle failed in May.\n")
        with pytest.raises(ValueError, match=r"APPEND_ONLY: destination .* is in Sources/"):
            commands.op_move_file(vault, old_path=ROLLOUT, new_path="Knowledge Base/Sources/Articles/Moved：copy.md")
        moved = commands.op_move_file(vault, old_path=receipt, new_path=receipt)
        commands.op_append_to_file(vault, path=moved["new_path"], content="The kettle failed in May.\n")
        for folder, safe in (("Fold：x", "Fold x"), ("Stage ⒉", "Stage 2")):
            with pytest.raises(ValueError, match=rf"UNSAFE_PATH: {folder} holds .* new folder name may not hold: use {safe}"):
                commands.op_create_file(vault, path=f"{INSIGHTS}/{folder}", kind="dir")
        (vault / "Knowledge Base" / "_access.yaml").write_text("readonly:\n  - Reference\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"READONLY_PROTECTED"):
            commands.op_create_file(vault, path="Reference/Fold：x", kind="dir")

    assert moved["new_path"] == f"{evidence}/Receipt scan.md"
    assert "failed in May" in (vault / evidence / "Receipt scan.md").read_text(encoding="utf-8")
    assert (vault / source).is_file() and (vault / ROLLOUT).is_file()
    assert not (vault / INSIGHTS / "Fold：x").exists() and not (vault / INSIGHTS / "Stage ⒉").exists()


def test_a_listing_counts_the_names_no_door_opens_and_a_folder_that_folds_to_a_trailing_dot_opens(vault: Path) -> None:
    """A listing that left out a literal colon or trailing-dot name without saying so, counted one that aliases a
    protected folder, or a kept folder name that no door opened. `Phase ⒈` folds to `Phase 1.`, a trailing dot,
    so only its name as written is a path."""
    (vault / INSIGHTS / "Ratio:draft.md").write_text("# Ratio\n\nA draft.\n", encoding="utf-8")
    # A full-width backslash becomes a separator: an unsafe name that the listing reports as unreadable.
    (vault / INSIGHTS / "Split＼name.md").write_text("# Split\n\nA draft.\n", encoding="utf-8")
    (vault / INSIGHTS / "Old drafts.").mkdir()
    # A trailing dot that Windows drops makes this name an alias of the governance folder: never counted.
    (vault / "Knowledge Base" / "_Governance.").mkdir()
    (vault / INSIGHTS / "Phase ⒈").mkdir()
    (vault / INSIGHTS / "Phase ⒈" / "brief.md").write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-06-14\nupdated: 2026-06-14\ntags: [planning]\n---\n\n"
        "# Brief\n\n## Observations\n\n- [finding] The wombat pilot starts in spring.\n",
        encoding="utf-8",
    )

    with library_scope():
        listed = commands.op_list_directory(vault, path=INSIGHTS)
        root = commands.op_list_directory(vault, path="Knowledge Base")
        overview = commands.op_browse_memory(vault, path=INSIGHTS)
        page = commands.op_read_memory(vault, path=f"{INSIGHTS}/Phase ⒈/brief.md")
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: the folder Phase ⒈ holds .* move its pages to another folder"):
            commands.op_create_file(vault, path=f"{INSIGHTS}/Phase ⒈/next.md", content="# Next\n\nBody.\n")
        brief = f"{INSIGHTS}/Phase ⒈/brief.md"
        with pytest.raises(ValueError, match=r"INVALID_PATH: brief\.md already has a safe name, but the folder Phase ⒈ "
                                             r"holds .* rename it on disk"):
            commands.op_move_file(vault, old_path=brief, new_path=brief)
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: the folder Phase ⒈ holds .* cannot be deleted under that name; "
                                             r".* rename it on disk"):
            commands.op_delete(vault, path=f"{INSIGHTS}/Phase ⒈", confirm=True, recursive=True)
        # The page's Trash name flattens its path, which ends in a valid name, so the delete lands.
        deleted = commands.op_delete(vault, path=brief, confirm=True)

    # One outcome carries both omissions: the name no door opens and the name counted as breaking the rules.
    assert "1 entry could not be opened" in listed["outcome"], listed
    assert "leaves out 2 entries whose names break the vault's file-name rules" in listed["outcome"], listed
    assert "Ratio" not in str(listed) and "Old drafts" not in str(listed)
    assert any("must be renamed" in warning for warning in overview["warnings"]), overview
    assert "outcome" not in root, root
    assert "Phase ⒈" in [entry["name"] for entry in listed["entries"]], listed
    assert "wombat pilot" in page["body"], page
    assert not (vault / brief).exists() and "wombat pilot" in (vault / deleted["trash_path"]).read_text(encoding="utf-8")
    assert not (vault / INSIGHTS / "Phase ⒈" / "next.md").exists()


@pytest.mark.parametrize("name", ["Draft：held.md", unicodedata.normalize("NFD", "Café held.md")], ids=["kept", "decomposed"])
def test_custody_refuses_moving_or_deleting_a_held_source_with_a_kept_or_decomposed_name(
    vault: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Custody read the page by a spelling that no file on disk has, answered "not held", and let a self-move rename
    a held Source. Custody is simulated: the cell holds the page, so its refusal must come before any name rule."""
    from evermatter import source_custody

    folder = "Knowledge Base/Sources/Articles"
    (vault / folder / name).write_text("---\ntype: source\n---\n\n# Draft\n\nThe held capture.\n", encoding="utf-8")
    names = sorted(path.name for path in (vault / folder).iterdir())
    source = unicodedata.normalize("NFC", f"{folder}/{name}")  # as a person types it
    read: list[str] = []

    def held(_root: Path, markdown: str) -> tuple[str, str]:
        read.append(markdown)
        return source_custody.ERASE_REQUIRED, "this captured Source is held under capture custody"

    monkeypatch.setattr(source_custody, "available", lambda: True)
    monkeypatch.setattr(source_custody, "erase_refusal", held)
    with library_scope():
        with pytest.raises(ValueError, match=source_custody.ERASE_REQUIRED):
            commands.op_move_file(vault, old_path=source, new_path=source)
        with pytest.raises(ValueError, match=source_custody.ERASE_REQUIRED):
            commands.op_delete(vault, path=source, confirm=True)

    assert sorted(path.name for path in (vault / folder).iterdir()) == names
    assert len(read) == 2 and all("The held capture." in markdown for markdown in read)


def test_a_recovery_and_a_supersession_refuse_a_kept_name_and_name_the_way_out(vault: Path) -> None:
    """A recovery that restored a page under a new name that every writer refuses, and a supersession of such a page
    that called it reserved for a subsystem, which named no way out."""
    note = _write_old_note(vault)
    page = f"{INSIGHTS}/launch-brief.md"
    _write_page(vault, page, "Launch brief", "percentage-based-feature-flag-rollout")
    # A page in a folder with such a name goes back to its own former path, even when the caller names that path.
    phase = f"{INSIGHTS}/Phase ⒈/brief.md"
    _write_page(vault, phase, "Phase brief", "percentage-based-feature-flag-rollout")
    replacement = "## Observations\n\n- [finding] The rollout waits for the third review.\n"

    with library_scope():
        trashed = commands.op_delete(vault, path=page, confirm=True)
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: Launch：notes\.md holds .*: use Launch notes\.md"):
            commands.op_recover_from_trash(vault, trash_path=trashed["trash_path"], restore_path=f"{INSIGHTS}/Launch：notes.md")
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: the folder Stage ⒉ holds"):
            commands.op_recover_from_trash(vault, trash_path=trashed["trash_path"], restore_path=f"{INSIGHTS}/Stage ⒉/brief.md")
        restored = commands.op_recover_from_trash(vault, trash_path=trashed["trash_path"])
        phase_trashed = commands.op_delete(vault, path=phase, confirm=True)
        phase_restored = commands.op_recover_from_trash(vault, trash_path=phase_trashed["trash_path"], restore_path=phase)
        with pytest.raises(ValueError, match=r"UNSAFE_PATH: .*cannot be superseded under that name; move it onto its own "
                                             r"path to rename it Plan notes\.md"):
            commands.op_replace(vault, OLD, content=replacement, note_type="insight", title="Plan review")
        moved = commands.op_move_file(vault, old_path=OLD, new_path=OLD)
        replaced = commands.op_replace(vault, moved["new_path"], content=replacement, note_type="insight", title="Plan review")

    assert restored["restored_path"] == page, restored
    assert phase_restored["restored_path"] == phase and (vault / phase).is_file(), phase_restored
    assert not (vault / INSIGHTS / "Launch：notes.md").exists() and not (vault / INSIGHTS / "Stage ⒉").exists()
    assert moved["new_path"] == SAFE and (vault / SAFE).read_bytes() != note
    assert "status: superseded" in (vault / SAFE).read_text(encoding="utf-8"), replaced


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_container_claim_on_a_page_with_a_kept_name_is_read_in_any_spelling(vault: Path, form: str) -> None:
    """The claim check opened the composed spelling as written, missed the decomposed file that a Mac saves, and
    served the page as one that makes no claim, though its forged claim must withhold it."""
    from evermatter.governance import egress
    from evermatter.governance.principal import owner_principal

    name = unicodedata.normalize(form, "Café：notes.md")
    (vault / INSIGHTS / name).write_bytes(b"---\ncontainer_member: forged\n---\n\n# Cafe\n")

    assert not egress.content_permits(vault, f"{INSIGHTS}/{name}", owner_principal())


def test_the_governed_catalog_takes_a_page_with_a_kept_name_and_a_policy_change_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog read such a page by a spelling that no door opens: the schema migration failed naming no page, and
    an owner's policy change over a catalog that held the page failed with an unhandled error."""
    import time
    from contextlib import contextmanager

    import test_governance_schema_migration_plan as migration_tests

    from evermatter.governance import catalog_publication, schema_migration
    from evermatter.governance import tool as governance_tool
    from evermatter.governance.principal import owner_principal, request_scope

    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_CLIP", "EVERMATTER_DISABLE_RANKING"):
        monkeypatch.setenv(name, "1")
    page = "Knowledge Base/Notes/Plan：notes.md"
    with contextmanager(migration_tests._offline_state.__wrapped__)(tmp_path, monkeypatch):
        vault = migration_tests._vault(tmp_path)
        (vault / page).write_text("---\ntype: insight\n---\n\n# Plan：notes\n\nThe quokka rollout.\n", encoding="utf-8")
        now = int(time.time()) - 10  # custody refuses a control record issued in the future
        plan = migration_tests._stage_reviewed_migration(vault, now=now)
        schema_migration.commit_forward_migration(vault, expected_plan_digest=plan.plan_digest, now=now + 2)
        # An edit in place publishes the page's new bytes into the active catalog under the same name.
        with request_scope(owner_principal(surface="mcp")):
            commands.op_edit(vault, path=page, why="Tag the plan", tags=["planning"])
        snapshot = governance_tool._v4_active_policy_snapshot(vault, now=now + 3)
        prepared = catalog_publication.prepare_policy_projection(
            vault, active_snapshot=snapshot, target_policy=snapshot.policy, ready_at=now + 3
        )

    assert plan.item_count == 2
    assert page in {item.item_identity for item in prepared.items}


def test_the_media_census_counts_a_vault_that_holds_a_page_with_a_kept_name(vault: Path) -> None:
    """The census of originals read each page by a spelling that no door opens, so one such page failed the whole
    census and left every original's count incomplete."""
    from evermatter import media_bindings

    _write_old_note(vault)

    assert media_bindings.rebuild(vault)


def test_removing_an_original_with_a_kept_name_from_the_indexes_publishes_the_removal(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With an originals store bound, the eviction check refused the old name and so did its fallback, so the index
    removal after a rescue of such an original failed. The binding is simulated."""
    from evermatter import index_sync, originals

    monkeypatch.setattr(originals, "binding_for", lambda _vault: originals.StoreBinding("store"))

    report = index_sync.delete_after_remove(vault, ["Knowledge Base/Evidence/Plan：scan.pdf"])

    assert report.requested_paths == ("Knowledge Base/Evidence/Plan：scan.pdf",), report


def test_a_folder_lookup_never_runs_the_name_grammar_for_a_decomposed_name_and_once_for_a_full_width_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding a page by its name ran the whole path grammar on every decomposed accented name in the folder on every
    lookup, which made each read in a large folder of such names several times slower."""
    from evermatter import reserved_paths

    folder = vault / INSIGHTS / "Cafés"
    folder.mkdir()
    for index in range(20):
        (folder / unicodedata.normalize("NFD", f"Café {index}.md")).write_text("# Café\n", encoding="utf-8")
        (folder / f"Plan（{index}）.md").write_text("# Plan\n", encoding="utf-8")
    graded: list[str] = []
    grammar = reserved_paths._refused_name
    monkeypatch.setattr(reserved_paths, "_refused_name", lambda name: graded.append(name) or grammar(name))
    target = f"{INSIGHTS}/Cafés/Café 7.md"

    first = reserved_paths.resolve_physical_relative(vault, target)
    after_first = len(graded)
    second = reserved_paths.resolve_physical_relative(vault, target)

    assert first == second == f"{INSIGHTS}/Cafés/" + unicodedata.normalize("NFD", "Café 7.md")
    assert not [name for name in graded if "Caf" in name], graded
    assert len(graded) == after_first, graded[after_first:]
