"""Tier 2 filesystem-parity ops: create/list/move/delete/append/frontmatter/links.

Covers happy paths plus the discipline guards — Sources/Evidence append-only,
read-only-tree refusal (subtrees marked `readonly` in `_access.yaml`, a hard
refusal with no override), inbound-wikilink safety on delete/move.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from evermatter import append_to_file as append_module
from evermatter import cli_ops, commands, relation_review
from evermatter import create_directory as mkdir_module
from evermatter import create_file as create_file_module
from evermatter import delete_directory as rmdir_module
from evermatter import delete_file as delete_module
from evermatter import get_frontmatter as get_fm_module
from evermatter import get_page as get_module
from evermatter import list_directory as list_dir_module
from evermatter import list_inbound_links as inbound_module
from evermatter import list_trash as list_trash_module
from evermatter import move_file as move_module
from evermatter import preserve as preserve_module
from evermatter import recover_from_trash as recover_module
from evermatter import set_frontmatter_field as set_fm_module
from evermatter import vault as vault_module

TODAY = dt.date(2026, 5, 24)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _mark_readonly(vault: Path, folder: str) -> None:
    """Mark a top-level folder read-only via _access.yaml (the de-identified
    replacement for the old hardcoded curated-tree list)."""
    (vault / "Knowledge Base" / "_access.yaml").write_text(
        f"readonly:\n  - {folder}\n", encoding="utf-8"
    )


# ---------------- create_file ----------------


def test_create_file_writes_file_with_frontmatter(vault: Path) -> None:
    result = create_file_module.create_file(
        vault,
        path="Knowledge Base/Identity/Career.md",
        content="# Career\n\nCanonical career facts.\n",
        frontmatter={"type": "identity", "scope": "career"},
        today=TODAY,
    )
    written = vault / "Knowledge Base" / "Identity" / "Career.md"
    assert written.exists()
    assert result.path == "Knowledge Base/Identity/Career.md"
    text = _read(written)
    assert text.startswith("---\n")
    assert "type: identity" in text
    assert "scope: career" in text
    assert "created: \"2026-05-24\"" in text
    assert "updated: \"2026-05-24\"" in text
    assert "# Career" in text


def test_create_file_direct_leaf_canonicalizes_reviewed_none_hyphen_alias(vault: Path) -> None:
    path = "Knowledge Base/Notes/Insights/direct-alias.md"
    content = "# Direct alias\n\n## Observations\n\n- [constraint] Keep retries bounded.\n"
    frontmatter = {"type": "insight", "title": "Direct alias", "status": "active"}
    validation = create_file_module.create_file(
        vault,
        path=path,
        content=content,
        frontmatter=frontmatter,
        today=TODAY,
        validate_only=True,
    )

    result = create_file_module.create_file(
        vault,
        path=path,
        content=content,
        frontmatter=frontmatter,
        today=TODAY,
        draft_id=validation.draft_id,
        draft_hash=validation.draft_hash,
        draft_token=validation.draft_token,
        relation_disposition="reviewed-none",
        relation_review_hash=validation.draft_hash,
        relation_review_reason="No honest relation exists in this fixture corpus.",
    )

    assert result.creation is not None
    artifact = relation_review.review_artifact_path(vault, validation.draft_id)
    assert json.loads(artifact.read_text(encoding="utf-8"))["kind"] == "reviewed_none"


def test_create_file_without_frontmatter_writes_verbatim(vault: Path) -> None:
    create_file_module.create_file(
        vault,
        path="Knowledge Base/Templates/note-template.md",
        content="raw body, no frontmatter\n",
        today=TODAY,
    )
    text = _read(vault / "Knowledge Base" / "Templates" / "note-template.md")
    assert text == "raw body, no frontmatter\n"


def test_create_file_refuses_when_exists(vault: Path) -> None:
    create_file_module.create_file(
        vault, path="Knowledge Base/Identity/x.md", content="a\n", today=TODAY
    )
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault, path="Knowledge Base/Identity/x.md", content="b\n", today=TODAY
        )
    assert exc.value.code == "FILE_EXISTS"


def test_create_file_overwrite_replaces(vault: Path) -> None:
    create_file_module.create_file(
        vault, path="Knowledge Base/Identity/x.md", content="a\n", today=TODAY
    )
    create_file_module.create_file(
        vault,
        path="Knowledge Base/Identity/x.md",
        content="b\n",
        overwrite=True,
        today=TODAY,
    )
    assert _read(vault / "Knowledge Base" / "Identity" / "x.md") == "b\n"


def test_create_file_refuses_sources(vault: Path) -> None:
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault,
            path="Knowledge Base/Sources/Articles/x.md",
            content="x",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_create_file_refuses_evidence(vault: Path) -> None:
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault,
            path="Knowledge Base/Evidence/foo/bar.md",
            content="x",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_create_file_refuses_readonly_tree(vault: Path) -> None:
    _mark_readonly(vault, "Reference")
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault,
            path="Reference/something.md",
            content="x",
            today=TODAY,
        )
    assert exc.value.code == "READONLY_PROTECTED"
    assert not (vault / "Reference" / "something.md").exists()


def test_create_file_allow_curated_does_not_override_readonly(vault: Path) -> None:
    """`readonly` (_access.yaml) is a HARD refusal — `allow_curated=true` must
    NOT bypass it (unlike the legacy curated-tree guard, which it could)."""
    _mark_readonly(vault, "Reference")
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault,
            path="Reference/scratch.md",
            content="x\n",
            allow_curated=True,
            today=TODAY,
        )
    assert exc.value.code == "READONLY_PROTECTED"
    assert not (vault / "Reference" / "scratch.md").exists()


def test_create_file_path_escape_guarded(vault: Path) -> None:
    with pytest.raises(create_file_module.CreateFileError) as exc:
        create_file_module.create_file(
            vault, path="../escape.md", content="x", today=TODAY
        )
    assert exc.value.code == "INVALID_PATH"


def test_create_file_refuses_escape_out_of_knowledge_base(vault: Path) -> None:
    """Governed writes stay under Knowledge Base/: a `..` that escapes KB to a
    vault-root sibling is refused, and a bare path is rooted under KB rather than
    written to the vault root. Regression for the audit's KB-boundary finding."""
    for escape in (
        "Knowledge Base/../outside.md",
        "Knowledge Base/Notes/Insights/../../../escape-deep.md",
        "Knowledge Base\\..\\out.md",
    ):
        with pytest.raises(create_file_module.CreateFileError) as exc:
            create_file_module.create_file(vault, path=escape, content="x", today=TODAY)
        assert exc.value.code == "INVALID_PATH", escape
    # No stray file landed at the vault root (outside Knowledge Base/).
    assert not (vault / "outside.md").exists()
    assert not (vault / "escape-deep.md").exists()
    assert not (vault / "out.md").exists()
    # A bare KB-relative path is rooted UNDER Knowledge Base/, not the vault root.
    create_file_module.create_file(vault, path="Identity/bare.md", content="x", today=TODAY)
    assert (vault / "Knowledge Base" / "Identity" / "bare.md").exists()
    assert not (vault / "Identity" / "bare.md").exists()


def test_create_file_logs_to_log_md(vault: Path) -> None:
    create_file_module.create_file(
        vault,
        path="Knowledge Base/Identity/index.md",
        content="# Identity\n",
        frontmatter={"type": "index"},
        today=TODAY,
    )
    log = _read(vault / "Knowledge Base" / "log.md")
    assert "## [2026-05-24] create_file | ./Knowledge Base/Identity/index" in log


# ---------------- list_directory ----------------


def test_list_directory_lists_kb_root(vault: Path) -> None:
    result = list_dir_module.list_directory(vault, path="Knowledge Base")
    names = {e.name for e in result.entries}
    # Fixture has Sources, Notes, Entities, _Schema, index.md, log.md
    assert "Sources" in names
    assert "Notes" in names
    assert "index.md" in names


def test_list_directory_empty_path_lists_vault_root(vault: Path) -> None:
    result = list_dir_module.list_directory(vault, path="")
    names = {e.name for e in result.entries}
    assert "Knowledge Base" in names


def test_list_directory_surfaces_frontmatter_type(vault: Path) -> None:
    result = list_dir_module.list_directory(
        vault, path="Knowledge Base/Notes/Insights"
    )
    md_files = [e for e in result.entries if e.type == "file"]
    insight_entry = next(
        e for e in md_files
        if e.name == "progressive-disclosure-without-mode-fragmentation.md"
    )
    assert insight_entry.frontmatter_type == "insight"


def test_list_directory_recursive(vault: Path) -> None:
    result = list_dir_module.list_directory(
        vault, path="Knowledge Base/Notes", recursive=True
    )
    paths = {e.path for e in result.entries}
    # Recursive walk surfaces nested files
    assert any(p.endswith("/engine-architecture.md") for p in paths)


def test_list_directory_refuses_nonexistent(vault: Path) -> None:
    with pytest.raises(list_dir_module.ListDirectoryError) as exc:
        list_dir_module.list_directory(vault, path="Knowledge Base/Nope")
    assert exc.value.code == "NOT_FOUND"


# ---------------- create_directory ----------------


def test_create_directory_makes_folder(vault: Path) -> None:
    result = mkdir_module.create_directory(
        vault, path="Knowledge Base/Identity", today=TODAY
    )
    assert (vault / "Knowledge Base" / "Identity").is_dir()
    assert result.created is True


def test_create_directory_idempotent(vault: Path) -> None:
    mkdir_module.create_directory(
        vault, path="Knowledge Base/Identity", today=TODAY
    )
    result = mkdir_module.create_directory(
        vault, path="Knowledge Base/Identity", today=TODAY
    )
    assert result.created is False


def test_create_directory_parents_creates_intermediate(vault: Path) -> None:
    mkdir_module.create_directory(
        vault, path="Knowledge Base/Identity/Sub/Deeper", today=TODAY
    )
    assert (vault / "Knowledge Base" / "Identity" / "Sub" / "Deeper").is_dir()


def test_create_directory_refuses_readonly_tree(vault: Path) -> None:
    _mark_readonly(vault, "Reference")
    with pytest.raises(mkdir_module.CreateDirectoryError) as exc:
        mkdir_module.create_directory(
            vault, path="Reference/new-section", today=TODAY
        )
    assert exc.value.code == "READONLY_PROTECTED"
    assert not (vault / "Reference" / "new-section").exists()


# ---------------- move_file ----------------


def test_move_file_relocates(vault: Path) -> None:
    src_rel = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    dst_rel = "Knowledge Base/Notes/Insights/moved-insight.md"
    result = move_module.move_file(
        vault, old_path=src_rel, new_path=dst_rel, today=TODAY
    )
    assert not (vault / src_rel).exists()
    assert (vault / dst_rel).exists()
    assert result.new_path == dst_rel


def test_move_file_updates_inbound_wikilinks(vault: Path) -> None:
    # Set up: drop a file that wikilinks to a known insight.
    referrer_path = vault / "Knowledge Base" / "Notes" / "Insights" / "referrer.md"
    referrer_path.write_text(
        "---\ntype: insight\nstatus: draft\ncreated: 2026-05-23\n"
        "updated: 2026-05-23\ntags: []\n---\n"
        "# Referrer\n\nSee [[Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation]] for context.\n",
        encoding="utf-8",
    )
    src_rel = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    dst_rel = "Knowledge Base/Notes/Insights/renamed-disclosure.md"
    result = move_module.move_file(
        vault, old_path=src_rel, new_path=dst_rel, today=TODAY
    )
    assert result.wikilinks_updated >= 1
    referrer_text = _read(referrer_path)
    assert "renamed-disclosure" in referrer_text
    assert "progressive-disclosure-without-mode-fragmentation" not in referrer_text


def test_link_survives_two_moves_through_an_uppercase_extension(vault: Path) -> None:
    directory = "Knowledge Base/Notes"
    first, middle, last = (f"{directory}/{name}" for name in ("Weather.md", "WeatherLog.MD", "Forecast.md"))
    (vault / first).write_text("# Weather\n")
    referrer = vault / directory / "Garden.md"
    referrer.write_text("# Garden\n\n[[Notes/Weather]]\n")
    move_module.move_file(vault, old_path=first, new_path=middle, today=TODAY)
    move_module.move_file(vault, old_path=middle, new_path=last, today=TODAY)
    assert "[[Notes/Forecast]]" in _read(referrer)


def test_move_keeps_the_markdown_capture_beside_its_notes(vault: Path) -> None:
    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    new = captured.path.replace("/logs/", "/orchard/")
    page = captured.sidecar_path.replace("/logs/", "/orchard/")
    move_module.move_file(vault, old_path=captured.sidecar_path, new_path=page, today=TODAY)
    assert (vault / new).read_bytes() == b"# Rain\n"
    assert not (vault / captured.path).exists()
    fields, _, _ = vault_module.parse_frontmatter(_read(vault / page))
    assert fields["governance_companion"]["artifact_path"] == new


def test_move_keeps_an_appended_markdown_original_with_its_notes(vault: Path) -> None:
    """Defect: an append to the original refused every later move of the pair."""
    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    append_module.append_to_file(vault, path=captured.path, content="Second shower.\n", today=TODAY)
    original = (vault / captured.path).read_bytes()
    assert original != b"# Rain\n"
    notes = _read(vault / captured.sidecar_path)
    new = captured.path.replace("/logs/", "/orchard/")
    page = captured.sidecar_path.replace("/logs/", "/orchard/")
    move_module.move_file(vault, old_path=captured.sidecar_path, new_path=page, today=TODAY)
    assert (vault / new).read_bytes() == original
    assert not (vault / captured.path).exists() and not (vault / captured.sidecar_path).exists()
    moved, _, _ = vault_module.parse_frontmatter(_read(vault / page))
    recorded, _, _ = vault_module.parse_frontmatter(notes)
    # The move repoints the note and keeps the digest it recorded at capture.
    assert moved["governance_companion"] == {**recorded["governance_companion"], "artifact_path": new}


def test_move_takes_a_markdown_capture_note_alone_when_its_original_is_gone(vault: Path) -> None:
    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    (vault / captured.path).unlink()
    page = captured.sidecar_path.replace("/logs/", "/orchard/")
    move_module.move_file(vault, old_path=captured.sidecar_path, new_path=page, today=TODAY)
    assert (vault / page).is_file() and not (vault / captured.sidecar_path).exists()
    assert not (vault / captured.path.replace("/logs/", "/orchard/")).exists()


def test_a_kept_link_to_a_moved_markdown_original_resolves_to_its_capture(vault: Path) -> None:
    """Defect: a move that kept links left a link to the original's old path resolving to nothing."""
    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    referrer = vault / "Knowledge Base/Notes/Weather.md"
    before = f"# Weather\n\n[[{captured.path[:-3]}]]\n"
    referrer.write_text(before)
    original = captured.path.replace("/logs/", "/orchard/")
    move_module.move_file(vault, old_path=captured.path, new_path=original, update_wikilinks=False, today=TODAY)
    assert _read(referrer) == before and (vault / original).read_bytes() == b"# Rain\n"
    (link,) = vault_module.find_body_wikilinks(_read(referrer))
    _, warning, physical = vault_module._normalize_wikilink(link.group(1), vault)
    assert warning is None
    assert physical.path == captured.sidecar_path.replace("/logs/", "/orchard/")
    # Moved back, the original stands at its old path again, and its note no longer claims that path.
    move_module.move_file(vault, old_path=original, new_path=captured.path, update_wikilinks=False, today=TODAY)
    _, warning, physical = vault_module._normalize_wikilink(link.group(1), vault)
    assert warning is None
    assert physical.path == captured.path


def test_a_moved_markdown_original_refuses_a_path_another_page_claims(vault: Path) -> None:
    """Defect: the original took a path another page had moved from, so the rewritten links opened that page."""
    claimed = "Knowledge Base/Evidence/garden/logs/rain.md"
    (vault / claimed).parent.mkdir(parents=True)
    (vault / claimed).write_text("---\ntitle: Rain\n---\n# Rain\n")
    move_module.move_file(
        vault, old_path=claimed, new_path=claimed.replace("/logs/", "/barn/"), update_wikilinks=False, today=TODAY
    )
    captured = preserve_module.preserve(
        vault, scope="garden", category="orchard", filename="rain.md", content="# Field rain\n", today=TODAY
    )
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(vault, old_path=captured.path, new_path=claimed, today=TODAY)
    assert refused.value.code == "DEST_EXISTS" and "reserved" in refused.value.reason
    assert (vault / captured.path).read_bytes() == b"# Field rain\n"


def test_an_original_that_recorded_its_own_move_may_move_back(vault: Path) -> None:
    """Defect risk: an original moved before pairs kept lineage claims its old path, which its own move takes."""
    captured = preserve_module.preserve(
        vault,
        scope="garden",
        category="orchard",
        filename="rain.md",
        content="---\nmoved_from:\n- path: Knowledge Base/Evidence/garden/logs/rain.md\n---\n# Rain\n",
        today=TODAY,
    )
    old = captured.path.replace("/orchard/", "/logs/")
    move_module.move_file(vault, old_path=captured.path, new_path=old, today=TODAY)
    assert (vault / old).is_file() and not (vault / captured.path).exists()


def test_a_protected_original_moved_back_takes_its_kept_links_again(vault: Path) -> None:
    """Defect: a protected note kept claiming its original's path after a move back, so the link opened the note."""
    original, _note = _field_log(vault)
    referrer = vault / "Knowledge Base/Notes/Weather.md"
    referrer.write_text(f"# Weather\n\n[[{original[:-3]}]]\n")
    away = original.replace("garden/", "orchard/")
    for old, new in ((original, away), (away, original)):
        move_module.move_file(vault, old_path=old, new_path=new, update_wikilinks=False, today=TODAY)
    (link,) = vault_module.find_body_wikilinks(_read(referrer))
    _, warning, physical = vault_module._normalize_wikilink(link.group(1), vault)
    assert warning is None
    assert physical.path == original


def test_moving_a_protected_note_without_its_original_names_the_original(vault: Path) -> None:
    """Defect: the refusal named no file, so the owner could not tell what to restore."""
    original, note = _field_log(vault)
    (vault / original).unlink()
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(vault, old_path=note, new_path=note.replace("garden/", "orchard/"), today=TODAY)
    assert refused.value.code == "MISSING_ORIGINAL"
    assert original in refused.value.reason


def test_a_protected_note_whose_original_is_no_file_is_not_told_to_restore_it(vault: Path) -> None:
    """Defect: a folder at the original's path drew "restore it", a step that cannot clear the refusal."""
    original, note = _field_log(vault)
    (vault / original).unlink()
    (vault / original).mkdir()
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(vault, old_path=note, new_path=note.replace("garden/", "orchard/"), today=TODAY)
    assert refused.value.code == "MOVE_FAILED"
    assert original in refused.value.reason and "restore" not in refused.value.reason


def test_a_refused_capture_half_keeps_the_vault_code_out_of_the_reason(vault: Path) -> None:
    """Defect: a refusal told the agent to make a path "one ordinary file (NOT_A_FILE)", a code it cannot act on."""
    original, note = _field_log(vault)
    (vault / original).unlink()
    (vault / original).mkdir()
    destination = note.replace("garden/", "orchard/")
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(vault, old_path=note, new_path=destination, today=TODAY)
    assert refused.value.code == "MOVE_FAILED" and original in refused.value.reason
    assert "NOT_A_FILE" not in refused.value.reason and refused.value.diagnostics == "NOT_A_FILE"
    with pytest.raises(cli_ops.OpError) as served:
        commands.op_move_file(vault, old_path=note, new_path=destination)
    assert served.value.details == {"diagnostics": "NOT_A_FILE"} and "NOT_A_FILE" not in served.value.message


def test_an_unreadable_markdown_original_keeps_the_vault_code_out_of_the_reason(vault: Path) -> None:
    """Defect: a link at the original's path drew its vault code in the reason text."""
    original, note = _field_log(vault)
    kept = vault / "Knowledge Base/Evidence/garden/kept.md"
    kept.write_bytes((vault / original).read_bytes())
    (vault / original).unlink()
    (vault / original).symlink_to(kept)
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(vault, old_path=note, new_path=note.replace("garden/", "orchard/"), today=TODAY)
    assert refused.value.code == "MOVE_FAILED" and original in refused.value.reason
    assert refused.value.diagnostics and refused.value.diagnostics not in refused.value.reason
    assert f"{original}, could not be read" in refused.value.reason and ",." not in refused.value.reason


def test_a_markdown_original_that_is_no_text_stops_the_move_naming_it(vault: Path) -> None:
    """Defect: the move crashed with IDENTITY_CENSUS_PAGE_UNREADABLE, a code that names no step to take."""
    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    (vault / captured.path).write_bytes(b"# Rain \xff\xfe\n")
    with pytest.raises(move_module.MoveFileError) as refused:
        move_module.move_file(
            vault,
            old_path=captured.sidecar_path,
            new_path=captured.sidecar_path.replace("/logs/", "/orchard/"),
            today=TODAY,
        )
    assert refused.value.code == "MOVE_FAILED"
    assert captured.path in refused.value.reason and "UTF-8 text" in refused.value.reason
    assert (vault / captured.path).read_bytes() == b"# Rain \xff\xfe\n" and (vault / captured.sidecar_path).is_file()


def test_a_restricted_undo_of_a_capture_move_keeps_the_original_path_it_vacates(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a restricted undo kept the note's vacated path but not the original's, so a link to it broke."""
    from evermatter.governance import egress

    captured = preserve_module.preserve(
        vault, scope="garden", category="logs", filename="rain.md", content="# Rain\n", today=TODAY
    )
    original = captured.path.replace("/logs/", "/orchard/")
    note = captured.sidecar_path.replace("/logs/", "/orchard/")
    move_module.move_file(vault, old_path=captured.path, new_path=original, today=TODAY)
    referrer = vault / "Knowledge Base/Notes/Weather.md"
    referrer.write_text(f"# Weather\n\n[[{original[:-3]}]]\n")
    with monkeypatch.context() as restricted:
        restricted.setattr(egress, "caller_restricted", lambda _root, **_kw: True)
        restricted.setattr(egress, "restricted_release_filter", lambda _root, **_kw: lambda _path: True)
        move_module.move_file(
            vault, old_path=note, new_path=captured.sidecar_path, update_wikilinks=False, undo_lineage=True, today=TODAY
        )
    assert (vault / captured.path).read_bytes() == b"# Rain\n"
    (link,) = vault_module.find_body_wikilinks(_read(referrer))
    _, warning, physical = vault_module._normalize_wikilink(link.group(1), vault)
    assert warning is None
    assert physical.path == captured.sidecar_path


def _field_log(vault: Path, suffix: str = ".md", *, legacy: bool = False) -> tuple[str, str]:
    import hashlib

    from evermatter import memory_refs
    from evermatter.governance import raw_protection

    name = f"{raw_protection.PREFIX}rain"
    original = f"Knowledge Base/Evidence/garden/{name}{suffix}"
    (vault / original).parent.mkdir(parents=True)
    data = b"# Field log\n"
    (vault / original).write_bytes(data)
    note = original[:-3] + "-notes.md" if legacy else original + ".md"
    (vault / note).write_text(raw_protection.protect(
        f"---\n{memory_refs.ID_FIELD}: {memory_refs.new_id()}\n---\n# Rain\n",
        artifact_path=original, digest=hashlib.sha256(data).hexdigest(),
    ))
    return original, note


def test_move_keeps_original_and_companion_links_distinct(vault: Path) -> None:
    """Resolve each rewritten link as a fresh reader, including the append-only referrer."""
    original, note = _field_log(vault)
    destination = note.replace("garden/", "orchard/")
    pages = {
        "Notes/Weather": original,
        "Notes/Rain": original[:-3],
        "Evidence/Other": note + "|log",
    }
    for leaf, target in pages.items():
        (vault / f"Knowledge Base/{leaf}.md").write_text(f"# Weather\n\n[[{target}]]\n")
    preview = move_module.move_file(vault, old_path=note, new_path=destination, today=TODAY, preview=True)
    move_module.move_file(vault, old_path=note, new_path=destination, today=TODAY, preview_digest=preview.preview_digest)
    resolver = vault_module.WikilinkResolver(vault)
    for leaf in pages:
        text = _read(vault / f"Knowledge Base/{leaf}.md")
        (link,) = vault_module.find_body_wikilinks(text)
        _, warning, physical = vault_module._normalize_wikilink(link.group(1).partition("|")[0], vault, resolver=resolver)
        assert warning is None
        assert physical.path == (destination if leaf == "Evidence/Other" else destination[:-3])


def test_move_keeps_an_extensionless_link_to_the_original_through_two_folder_changes(vault: Path) -> None:
    original, note = _field_log(vault, ".MD")
    referrer = vault / "Knowledge Base/Notes/Weather.md"
    referrer.write_text(f"# Weather\n\n[[{original[:-3]}]]\n")
    for folder in ("orchard", "grove"):
        destination = f"Knowledge Base/Evidence/{folder}/{Path(note).name}"
        move_module.move_file(vault, old_path=note, new_path=destination, today=TODAY)
        (link,) = vault_module.find_body_wikilinks(_read(referrer))
        _, warning, physical = vault_module._normalize_wikilink(link.group(1), vault)
        assert warning is None
        assert physical.path == destination[:-3]
        note = destination


def test_move_keeps_links_in_place_when_both_pages_share_a_resolver_key(vault: Path) -> None:
    original, note = _field_log(vault, ".MD")
    referrer = vault / "Knowledge Base/Notes/Weather.md"
    before = f"# Weather\n\n[[{original}]] [[{original[:-3]}]] [[{note}|log]]\n"
    referrer.write_text(before)
    with pytest.raises(move_module.MoveFileError) as error:
        move_module.move_file(vault, old_path=note, new_path=note.replace("garden/", "orchard/"), today=TODAY)
    assert error.value.code == "AMBIGUOUS_PATH"
    assert _read(referrer) == before
    assert (vault / note).exists() and (vault / original).exists()
    # The refusal's advice must work: renaming either file meets the same refusal.
    assert "update_wikilinks=false" in error.value.reason
    move_module.move_file(
        vault, old_path=note, new_path=note.replace("garden/", "orchard/"), update_wikilinks=False, today=TODAY
    )
    assert _read(referrer) == before
    assert (vault / original.replace("garden/", "orchard/")).read_bytes() == b"# Field log\n"


def test_move_refuses_to_leave_an_immutable_note_pointing_at_a_vacated_original(vault: Path) -> None:
    original, note = _field_log(vault)
    before = _read(vault / note) + f"\n[[{original}]]\n"
    (vault / note).write_text(before)
    with pytest.raises(move_module.MoveFileError) as error:
        move_module.move_file(vault, old_path=note, new_path=note.replace("garden/", "orchard/"), today=TODAY)
    assert error.value.code == "APPEND_ONLY"
    assert _read(vault / note) == before
    assert (vault / original).read_bytes() == b"# Field log\n"


def test_move_by_original_keeps_a_legacy_companion_name(vault: Path) -> None:
    original, note = _field_log(vault, legacy=True)
    destination = original.replace("garden/", "orchard/")
    move_module.move_file(vault, old_path=original, new_path=destination, today=TODAY)
    assert (vault / note.replace("garden/", "orchard/")).is_file()
    assert (vault / destination).read_bytes() == b"# Field log\n"


def test_move_file_rewrites_wikilinks_with_anchor(vault: Path) -> None:
    """Refs like `[[Knowledge Base/Foo#section]]` should be rewritten on move.

    Regression: the old `_rewrite_wikilinks` compared the raw target (including
    `#anchor`) against the path-only `old_full`, so anchored refs were never
    rewritten and `find_inbound_wikilinks` didn't even queue the files. Caught
    during the 2026-05-28 KB recategorization sweep.
    """
    referrer_path = vault / "Knowledge Base" / "Notes" / "Insights" / "anchor-referrer.md"
    referrer_path.write_text(
        "---\ntype: insight\nstatus: draft\ncreated: 2026-05-28\n"
        "updated: 2026-05-28\ntags: []\n---\n"
        "# Anchor Referrer\n\n"
        "See [[Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation"
        "#Mechanism|the mechanism]] and [[Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation"
        "#Mechanism]] (stripped form).\n",
        encoding="utf-8",
    )
    src_rel = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    dst_rel = "Knowledge Base/Notes/Insights/anchor-renamed-disclosure.md"
    result = move_module.move_file(
        vault, old_path=src_rel, new_path=dst_rel, today=TODAY
    )
    # Both refs (full + stripped form) must have been rewritten.
    assert result.wikilinks_updated >= 2, result.as_dict()
    text = _read(referrer_path)
    # New target path + anchor preserved on both forms.
    assert (
        "[[Knowledge Base/Notes/Insights/anchor-renamed-disclosure#Mechanism|the mechanism]]"
        in text
    )
    assert (
        "[[Notes/Insights/anchor-renamed-disclosure#Mechanism]]" in text
    )
    # No stale references to the old slug.
    assert "progressive-disclosure-without-mode-fragmentation" not in text


def test_move_file_refuses_sources(vault: Path) -> None:
    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path="Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md",
            new_path="Knowledge Base/Notes/Insights/moved.md",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


_SOURCE_REL = "Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md"


def test_promoting_a_source_into_evidence_carries_bytes_verbatim(vault: Path) -> None:
    """A Source that becomes proof-bearing can be filed into its case.

    Source-vs-Evidence is a judgement about purpose, made at capture time when
    the answer is often unknowable — a receipt is reference material until the
    appliance fails. Refusing the move left re-capture through `preserve` as the
    only route, duplicating a file whose whole point is to be singular.
    """
    dst_rel = "Knowledge Base/Evidence/warranty-2026/2026-05-04-best-egcg-supplements.md"
    before = (vault / _SOURCE_REL).read_text(encoding="utf-8")

    result = move_module.move_file(
        vault,
        old_path=_SOURCE_REL,
        new_path=dst_rel,
        update_wikilinks=False,
        today=TODAY,
        promotion_reason="supports the warranty claim opened 2026-05",
    )

    assert result is not None
    # The lineage entry naming the path the page left is its only byte change.
    head, fence, body = before.partition("\n---\n")
    lineage = f"\nmoved_from:\n- path: {_SOURCE_REL}"
    assert (vault / dst_rel).read_text(encoding="utf-8") == head + lineage + fence + body
    assert not (vault / _SOURCE_REL).exists()
    log = (vault / "Knowledge Base" / "log.md").read_text(encoding="utf-8")
    assert "supports the warranty claim opened 2026-05" in log


def test_product_surface_passes_the_promotion_reason_through(vault: Path) -> None:
    """The reason must survive the product command, not just the leaf.

    `op_manage_memory_file` routes operation="move" to `op_move_file`. Adding
    the parameter only to the leaf left the promotion unreachable from MCP: the
    router dropped it, so every promotion arrived reasonless and was refused.
    """
    from evermatter import commands

    result = commands.op_manage_memory_file(
        vault,
        operation="move",
        old_path=_SOURCE_REL,
        new_path="Knowledge Base/Evidence/warranty-2026/promoted.md",
        update_wikilinks=False,
        promotion_reason="warranty claim opened 2026-05",
    )

    assert result is not None
    assert (vault / "Knowledge Base/Evidence/warranty-2026/promoted.md").exists()


def test_promotion_requires_a_stated_reason(vault: Path) -> None:
    """Reclassifying to proof-bearing is a judgement that must be recorded."""
    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=_SOURCE_REL,
            new_path="Knowledge Base/Evidence/warranty-2026/x.md",
            update_wikilinks=False,
            today=TODAY,
        )
    assert exc.value.code == "PROMOTION_REASON_REQUIRED"
    assert (vault / _SOURCE_REL).exists()


def test_evidence_is_never_demoted_even_with_a_reason(vault: Path) -> None:
    """A case scope must stay complete; removing an item changes what it claims."""
    evidence_rel = "Knowledge Base/Evidence/case-a/receipt.md"
    (vault / evidence_rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / evidence_rel).write_text("receipt bytes\n", encoding="utf-8")

    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=evidence_rel,
            new_path="Knowledge Base/Sources/Other/receipt.md",
            update_wikilinks=False,
            today=TODAY,
            promotion_reason="turns out it was just reference",
        )

    assert exc.value.code == "APPEND_ONLY"
    assert "complete" in exc.value.reason
    assert (vault / evidence_rel).exists()


def test_outside_content_still_routes_through_the_capture_writers(vault: Path) -> None:
    """Landing content from a non-append-only tree still goes via add/preserve."""
    note_rel = "Knowledge Base/Notes/Insights/not-evidence.md"
    (vault / note_rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / note_rel).write_text("---\ntype: insight\n---\n# X\n", encoding="utf-8")

    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=note_rel,
            new_path="Knowledge Base/Evidence/case-a/not-evidence.md",
            update_wikilinks=False,
            today=TODAY,
            promotion_reason="should not matter",
        )

    assert exc.value.code == "APPEND_ONLY"
    assert "preserve" in exc.value.reason


def test_move_repoints_an_evidence_back_reference_and_keeps_every_other_byte(
    vault: Path,
) -> None:
    """Defect: moving a note that Evidence names in `ingested_into` refuses APPEND_ONLY."""
    note_rel = "Knowledge Base/Notes/food/trial.md"
    (vault / note_rel).parent.mkdir(parents=True)
    (vault / note_rel).write_text("---\ntype: note\n---\n\nTrial.\n", encoding="utf-8")
    captured = preserve_module.preserve(
        vault, scope="food", category="receipts", filename="receipt.txt", content="milk"
    )
    sidecar = vault / captured.sidecar_path
    before = vault_module.append_frontmatter_list_item(
        sidecar.read_text(encoding="utf-8"),
        "ingested_into",
        "[[Knowledge Base/Notes/food/trial]]",
    )
    sidecar.write_text(before, encoding="utf-8")

    preview = move_module.move_file(
        vault,
        old_path=note_rel,
        new_path="Knowledge Base/Notes/garden/trial.md",
        today=TODAY,
        preview=True,
    )
    result = move_module.move_file(
        vault,
        old_path=note_rel,
        new_path="Knowledge Base/Notes/garden/trial.md",
        today=TODAY,
        preview_digest=preview.preview_digest,
    )

    assert captured.sidecar_path in result.files_touched
    assert sidecar.read_text(encoding="utf-8") == before.replace(
        "Notes/food/trial", "Notes/garden/trial"
    )


def test_move_still_refuses_a_link_in_an_evidence_body(vault: Path) -> None:
    """Defect: the back-reference exception also rewrites captured Evidence content."""
    note_rel = "Knowledge Base/Notes/food/trial.md"
    (vault / note_rel).parent.mkdir(parents=True)
    (vault / note_rel).write_text("---\ntype: note\n---\n\nTrial.\n", encoding="utf-8")
    captured = preserve_module.preserve(
        vault, scope="food", category="receipts", filename="receipt.txt", content="milk"
    )
    sidecar = vault / captured.sidecar_path
    before = vault_module.append_frontmatter_list_item(
        sidecar.read_text(encoding="utf-8"),
        "ingested_into",
        "[[Knowledge Base/Notes/food/trial]]",
    ) + "\nSee [[Knowledge Base/Notes/food/trial]].\n"
    sidecar.write_text(before, encoding="utf-8")

    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=note_rel,
            new_path="Knowledge Base/Notes/garden/trial.md",
            today=TODAY,
        )

    assert exc.value.code == "APPEND_ONLY"
    assert sidecar.read_text(encoding="utf-8") == before
    assert (vault / note_rel).is_file()


def test_move_refuses_an_evidence_page_that_would_keep_a_link_to_the_old_path(vault: Path) -> None:
    """Defect: an escaped back-reference matched the link count, so a body link kept the old path."""
    note_rel = "Knowledge Base/Notes/food/trial.md"
    (vault / note_rel).parent.mkdir(parents=True)
    (vault / note_rel).write_text("---\ntype: note\n---\n\nTrial.\n", encoding="utf-8")
    captured = preserve_module.preserve(
        vault, scope="food", category="receipts", filename="receipt.txt", content="milk"
    )
    sidecar = vault / captured.sidecar_path
    text = sidecar.read_text(encoding="utf-8")
    escaped = 'ingested_into:\n  - "[[Knowledge Base/Notes/food/tri\\x61l]]"\n'
    before = text.replace("ingested_into: []\n", escaped, 1) + "\nSee [[Knowledge Base/Notes/food/trial]].\n"
    sidecar.write_text(before, encoding="utf-8")

    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=note_rel,
            new_path="Knowledge Base/Notes/garden/trial.md",
            today=TODAY,
        )

    assert exc.value.code == "APPEND_ONLY"
    assert sidecar.read_text(encoding="utf-8") == before


def test_move_file_allows_intra_sources_relocation(vault: Path) -> None:
    """Relocating WITHIN Sources/ (e.g. into a themed sub-folder) is allowed.

    Rule 2 protects content immutability, not file location — the bytes are
    carried verbatim. This is the sanctioned path for organizing Sources/.
    """
    src_rel = "Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md"
    dst_rel = "Knowledge Base/Sources/Articles/Health/2026-05-04-best-egcg-supplements.md"
    result = move_module.move_file(
        vault,
        old_path=src_rel,
        new_path=dst_rel,
        update_wikilinks=False,
        today=TODAY,
    )
    assert not (vault / src_rel).exists()
    assert (vault / dst_rel).exists()
    assert result.new_path == dst_rel


def test_move_file_refuses_into_sources_from_outside(vault: Path) -> None:
    """Moving a non-source file INTO Sources/ is still forbidden (use `add`)."""
    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault,
            old_path=(
                "Knowledge Base/Notes/Insights/"
                "progressive-disclosure-without-mode-fragmentation.md"
            ),
            new_path="Knowledge Base/Sources/Articles/smuggled-in.md",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_move_file_refuses_when_dest_exists(vault: Path) -> None:
    src_rel = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    dst_rel = "Knowledge Base/Notes/Patterns/locked-cryptographic-contract-with-rfc-citations.md"
    with pytest.raises(move_module.MoveFileError) as exc:
        move_module.move_file(
            vault, old_path=src_rel, new_path=dst_rel, today=TODAY
        )
    assert exc.value.code == "DEST_EXISTS"


# ---------------- delete_file ----------------


def test_delete_file_requires_confirm(vault: Path) -> None:
    # Drop a fresh test file (must be orphan, in editable area).
    target = vault / "Knowledge Base" / "Notes" / "Insights" / "scratch.md"
    target.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Scratch\n",
        encoding="utf-8",
    )
    with pytest.raises(delete_module.DeleteFileError) as exc:
        delete_module.delete_file(
            vault,
            path="Knowledge Base/Notes/Insights/scratch.md",
            confirm=False,
            today=TODAY,
        )
    assert exc.value.code == "UNCONFIRMED"


def test_delete_file_refuses_when_inbound_links_exist(vault: Path) -> None:
    # Wire up an explicit [[...]] wikilink to the target.
    referrer = vault / "Knowledge Base" / "Notes" / "Insights" / "referrer.md"
    referrer.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Referrer\n\nLinks to [[Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation]].\n",
        encoding="utf-8",
    )
    with pytest.raises(delete_module.DeleteFileError) as exc:
        delete_module.delete_file(
            vault,
            path=(
                "Knowledge Base/Notes/Insights/"
                "progressive-disclosure-without-mode-fragmentation.md"
            ),
            confirm=True,
            today=TODAY,
        )
    assert exc.value.code == "INBOUND_LINKS"


def test_delete_file_force_orphan_overrides(vault: Path) -> None:
    referrer = vault / "Knowledge Base" / "Notes" / "Insights" / "referrer.md"
    referrer.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Referrer\n\n[[Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation]]\n",
        encoding="utf-8",
    )
    target = (
        vault
        / "Knowledge Base"
        / "Notes"
        / "Insights"
        / "progressive-disclosure-without-mode-fragmentation.md"
    )
    delete_module.delete_file(
        vault,
        path=str(target.relative_to(vault).as_posix()),
        confirm=True,
        force_orphan=True,
        today=TODAY,
    )
    assert not target.exists()


def test_delete_file_refuses_sources(vault: Path) -> None:
    with pytest.raises(delete_module.DeleteFileError) as exc:
        delete_module.delete_file(
            vault,
            path="Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md",
            confirm=True,
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_delete_file_happy_path_for_orphan(vault: Path) -> None:
    # Create a file with no inbound links, then trash it.
    target = vault / "Knowledge Base" / "Notes" / "Insights" / "throwaway.md"
    target.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Throwaway\n",
        encoding="utf-8",
    )
    result = delete_module.delete_file(
        vault,
        path="Knowledge Base/Notes/Insights/throwaway.md",
        confirm=True,
        today=TODAY,
    )
    # Original gone, trash copy present, meta sidecar present
    assert not target.exists()
    assert result.inbound_link_count == 0
    assert result.trash_path.startswith("Knowledge Base/_trash/")
    trash_abs = vault / result.trash_path
    assert trash_abs.exists()
    assert (trash_abs.parent / f"{trash_abs.name}.meta.json").exists()


def test_delete_file_refuses_already_trashed(vault: Path) -> None:
    # First trash a file, then try to trash the trash entry.
    target = vault / "Knowledge Base" / "Notes" / "Insights" / "x.md"
    target.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n# X\n",
        encoding="utf-8",
    )
    first = delete_module.delete_file(
        vault, path="Knowledge Base/Notes/Insights/x.md",
        confirm=True, today=TODAY,
    )
    with pytest.raises(delete_module.DeleteFileError) as exc:
        delete_module.delete_file(
            vault, path=first.trash_path, confirm=True, today=TODAY,
        )
    assert exc.value.code == "ALREADY_TRASHED"


def test_delete_file_expected_dead_inbound_ignores_listed_referrers(vault: Path) -> None:
    # Two files in a chain: a → b. Trash b normally requires force_orphan,
    # but expected_dead_inbound=[a] should let it through without it.
    target = vault / "Knowledge Base" / "Notes" / "Insights" / "b.md"
    target.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n# B\n",
        encoding="utf-8",
    )
    referrer = vault / "Knowledge Base" / "Notes" / "Insights" / "a.md"
    referrer.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# A\n\nLinks to [[Knowledge Base/Notes/Insights/b]].\n",
        encoding="utf-8",
    )
    result = delete_module.delete_file(
        vault,
        path="Knowledge Base/Notes/Insights/b.md",
        confirm=True,
        expected_dead_inbound=["Knowledge Base/Notes/Insights/a.md"],
        today=TODAY,
    )
    assert not target.exists()
    assert result.inbound_link_count == 0
    assert result.inbound_ignored_count == 1


# ---------------- append_to_file ----------------


def test_append_to_file_adds_content(vault: Path) -> None:
    target = vault / "Knowledge Base" / "Notes" / "appendable.md"
    target.write_text("existing line\n", encoding="utf-8")
    result = append_module.append_to_file(
        vault,
        path="Knowledge Base/Notes/appendable.md",
        content="new line\n",
        today=TODAY,
    )
    assert _read(target) == "existing line\nnew line\n"
    assert result.bytes_appended > 0


def test_append_to_file_keeps_a_crlf_page_crlf(vault: Path) -> None:
    target = vault / "Knowledge Base" / "Notes" / "appendable.md"
    target.write_bytes(b"existing line\r\nlast line")
    append_module.append_to_file(
        vault,
        path="Knowledge Base/Notes/appendable.md",
        content="new line\n",
        today=TODAY,
    )
    assert target.read_bytes() == b"existing line\r\nlast line\r\nnew line\r\n"


def test_append_to_file_refuses_sources(vault: Path) -> None:
    with pytest.raises(append_module.AppendError) as exc:
        append_module.append_to_file(
            vault,
            path="Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md",
            content="x\n",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


# ---------------- get_frontmatter ----------------


def test_get_frontmatter_returns_fm_dict(vault: Path) -> None:
    result = get_fm_module.get_frontmatter(
        vault,
        path="Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md",
    )
    assert result.has_frontmatter is True
    assert result.frontmatter.get("type") == "insight"


# ---------------- set_frontmatter_field ----------------


def test_set_frontmatter_field_changes_value_and_bumps_updated(vault: Path) -> None:
    path = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    result = set_fm_module.set_frontmatter_field(
        vault,
        path=path,
        field="status",
        value="active",
        why="reaffirm active",
        today=TODAY,
    )
    text = _read(vault / path)
    assert "status: active" in text
    assert "updated: 2026-05-24" in text
    # Body still intact (H1 + section headers preserved)
    assert "# Progressive disclosure" in text or "Progressive disclosure" in text
    assert result.field == "status"


def test_set_frontmatter_field_accepts_crlf_frontmatter(vault: Path) -> None:
    path = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    absolute = vault / path
    absolute.write_bytes(absolute.read_bytes().replace(b"\n", b"\r\n"))

    result = set_fm_module.set_frontmatter_field(
        vault,
        path=path,
        field="status",
        value="active",
        why="reaffirm active on a Windows-authored page",
        today=TODAY,
    )

    assert result.field == "status"
    assert "status: active" in absolute.read_text(encoding="utf-8")
    assert "updated: 2026-05-24" in absolute.read_text(encoding="utf-8")


def test_set_frontmatter_field_requires_why(vault: Path) -> None:
    path = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    with pytest.raises(set_fm_module.SetFrontmatterError) as exc:
        set_fm_module.set_frontmatter_field(
            vault, path=path, field="status", value="active", why="", today=TODAY
        )
    assert exc.value.code == "INVALID_SET"


def test_set_frontmatter_field_refuses_sources(vault: Path) -> None:
    with pytest.raises(set_fm_module.SetFrontmatterError) as exc:
        set_fm_module.set_frontmatter_field(
            vault,
            path="Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements.md",
            field="tags",
            value=["x"],
            why="why",
            today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_set_frontmatter_field_rejects_setting_updated(vault: Path) -> None:
    path = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    with pytest.raises(set_fm_module.SetFrontmatterError) as exc:
        set_fm_module.set_frontmatter_field(
            vault, path=path, field="updated", value="2099-01-01", why="why",
            today=TODAY,
        )
    assert exc.value.code == "INVALID_SET"


# ---------------- list_inbound_links ----------------


def test_list_inbound_links_finds_matches(vault: Path) -> None:
    referrer = vault / "Knowledge Base" / "Notes" / "Insights" / "referrer.md"
    referrer.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Referrer\n\nLinks to [[Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation]].\n",
        encoding="utf-8",
    )
    result = inbound_module.list_inbound_links(
        vault,
        target="Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md",
    )
    assert result.count >= 1
    inbound_paths = {hit["path"] for hit in result.inbound}
    assert any("referrer" in p for p in inbound_paths)


# ---------------- delete_directory ----------------


def test_delete_directory_trashes_empty_dir(vault: Path) -> None:
    empty = vault / "Knowledge Base" / "Scratch" / "today"
    empty.mkdir(parents=True)
    result = rmdir_module.delete_directory(
        vault, path="Knowledge Base/Scratch/today", confirm=True, today=TODAY,
    )
    assert not empty.exists()
    assert result.trash_path.startswith("Knowledge Base/_trash/")
    assert (vault / result.trash_path).is_dir()


def test_delete_directory_refuses_unconfirmed(vault: Path) -> None:
    (vault / "Knowledge Base" / "Scratch" / "x").mkdir(parents=True)
    with pytest.raises(rmdir_module.DeleteDirectoryError) as exc:
        rmdir_module.delete_directory(
            vault, path="Knowledge Base/Scratch/x", confirm=False, today=TODAY,
        )
    assert exc.value.code == "UNCONFIRMED"


def test_delete_directory_refuses_non_empty_without_recursive(vault: Path) -> None:
    d = vault / "Knowledge Base" / "Scratch" / "today"
    d.mkdir(parents=True)
    (d / "file.md").write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n# x\n",
        encoding="utf-8",
    )
    with pytest.raises(rmdir_module.DeleteDirectoryError) as exc:
        rmdir_module.delete_directory(
            vault, path="Knowledge Base/Scratch/today", confirm=True, today=TODAY,
        )
    assert exc.value.code == "NOT_EMPTY"


def test_delete_directory_recursive_trashes_whole_tree(vault: Path) -> None:
    d = vault / "Knowledge Base" / "Scratch" / "today"
    d.mkdir(parents=True)
    (d / "file.md").write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n# x\n",
        encoding="utf-8",
    )
    result = rmdir_module.delete_directory(
        vault, path="Knowledge Base/Scratch/today",
        confirm=True, recursive=True, today=TODAY,
    )
    assert not d.exists()
    assert result.file_count == 1
    assert (vault / result.trash_path / "file.md").exists()


def test_delete_directory_refuses_sources(vault: Path) -> None:
    with pytest.raises(rmdir_module.DeleteDirectoryError) as exc:
        rmdir_module.delete_directory(
            vault, path="Knowledge Base/Sources/Articles",
            confirm=True, recursive=True, today=TODAY,
        )
    assert exc.value.code == "APPEND_ONLY"


def test_delete_directory_refuses_when_external_inbound_exists(vault: Path) -> None:
    d = vault / "Knowledge Base" / "Scratch" / "x"
    d.mkdir(parents=True)
    (d / "inside.md").write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n# inside\n",
        encoding="utf-8",
    )
    # External referrer (lives outside the doomed tree).
    referrer = vault / "Knowledge Base" / "Notes" / "Insights" / "ref.md"
    referrer.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "[[Knowledge Base/Scratch/x/inside]]\n",
        encoding="utf-8",
    )
    with pytest.raises(rmdir_module.DeleteDirectoryError) as exc:
        rmdir_module.delete_directory(
            vault, path="Knowledge Base/Scratch/x",
            confirm=True, recursive=True, today=TODAY,
        )
    assert exc.value.code == "INBOUND_LINKS"


# ---------------- list_trash + recover_from_trash + sidecar cleanup ----------------


def _trash_a_file(vault: Path, rel: str) -> tuple[str, str]:
    """Helper: trash a fixture file, return (trash_path, meta_path)."""
    abs_path = vault / rel
    if not abs_path.exists():
        abs_path.write_text(
            "---\ntype: insight\nstatus: draft\ncreated: 2026-05-23\n"
            "updated: 2026-05-23\ntags: []\n---\n# x\n",
            encoding="utf-8",
        )
    result = delete_module.delete_file(
        vault, path=rel, confirm=True, today=TODAY,
    )
    return result.trash_path, result.trash_meta_path


def test_delete_file_response_surfaces_meta_path(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/m1.md"
    tp, mp = _trash_a_file(vault, rel)
    assert tp.startswith("Knowledge Base/_trash/")
    assert mp.endswith(".meta.json")
    assert (vault / mp).exists()


def test_list_trash_returns_entries_with_original_paths(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/lt-target.md"
    _trash_a_file(vault, rel)
    result = list_trash_module.list_trash(vault)
    assert result.count >= 1
    matching = [e for e in result.entries if e.original_path == rel]
    assert len(matching) == 1
    e = matching[0]
    assert e.kind == "file"
    assert e.trashed_at  # nonempty ISO string
    assert e.trash_path.startswith("Knowledge Base/_trash/")
    assert e.meta_path.endswith(".meta.json")


def test_list_trash_surfaces_orphan_sidecars(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/orphan-target.md"
    tp, mp = _trash_a_file(vault, rel)
    # Delete the trashed file but leave the sidecar — simulates legacy state
    (vault / tp).unlink()
    result = list_trash_module.list_trash(vault)
    assert mp in result.orphan_sidecars


def test_recover_from_trash_restores_to_original(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/rec-target.md"
    tp, mp = _trash_a_file(vault, rel)
    assert not (vault / rel).exists()
    result = recover_module.recover_from_trash(
        vault, trash_path=tp, today=TODAY,
    )
    assert result.restored_path == rel
    assert (vault / rel).exists()
    # Sidecar removed
    assert not (vault / mp).exists()


def test_recover_from_trash_refuses_existing_dest(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/dup-target.md"
    tp, _ = _trash_a_file(vault, rel)
    # Recreate the original path so recovery would overwrite
    (vault / rel).write_text("# new version\n", encoding="utf-8")
    with pytest.raises(recover_module.RecoverError) as exc:
        recover_module.recover_from_trash(vault, trash_path=tp, today=TODAY)
    assert exc.value.code == "DEST_EXISTS"


def test_recover_from_trash_to_custom_path(vault: Path) -> None:
    rel = "Knowledge Base/Notes/Insights/cp-target.md"
    tp, _ = _trash_a_file(vault, rel)
    custom = "Knowledge Base/Notes/Insights/cp-renamed.md"
    result = recover_module.recover_from_trash(
        vault, trash_path=tp, restore_path=custom, today=TODAY,
    )
    assert result.restored_path == custom
    assert (vault / custom).exists()
    assert not (vault / rel).exists()


def test_recover_from_trash_refuses_non_trash_paths(vault: Path) -> None:
    with pytest.raises(recover_module.RecoverError) as exc:
        recover_module.recover_from_trash(
            vault,
            trash_path=(
                "Knowledge Base/Notes/Insights/"
                "progressive-disclosure-without-mode-fragmentation.md"
            ),
            today=TODAY,
        )
    assert exc.value.code == "NOT_IN_TRASH"


def test_move_file_from_trash_also_removes_sidecar(vault: Path) -> None:
    """Regression: move_file out of _trash/ used to orphan the .meta.json."""
    rel = "Knowledge Base/Notes/Insights/mv-target.md"
    tp, mp = _trash_a_file(vault, rel)
    move_module.move_file(
        vault, old_path=tp, new_path=rel, today=TODAY,
    )
    assert (vault / rel).exists()
    assert not (vault / mp).exists(), "sidecar should be removed when moving out of trash"


# ---------------- get extension auto-append bug fix ----------------


def test_get_does_not_append_md_when_extension_present(vault: Path) -> None:
    """Regression: `get` used to append .md unconditionally, so trash
    sidecars (.meta.json) couldn't be read through the MCP."""
    rel = "Knowledge Base/Notes/Insights/ga-target.md"
    tp, mp = _trash_a_file(vault, rel)
    # Reading a .meta.json should succeed without .md being appended
    result = get_module.get_page(vault, path=mp)
    assert result.path == mp
    assert "original_path" in result.content


# ---------------- list_inbound_links extras ----------------


def test_list_inbound_links_returns_empty_for_unreferenced(vault: Path) -> None:
    # Create an orphan file and confirm inbound is empty.
    target = vault / "Knowledge Base" / "Notes" / "Insights" / "totally-orphan-xyz123.md"
    target.write_text(
        "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
        "# Orphan\n",
        encoding="utf-8",
    )
    result = inbound_module.list_inbound_links(
        vault,
        target="Knowledge Base/Notes/Insights/totally-orphan-xyz123.md",
    )
    assert result.count == 0


# ---------------- Tier 2 registration gating (EVERMATTER_DISABLE_TIER2) ----------------

# The grouped commands that only the tier-2 switch registers. The typed tools and the two doors
# list some of them as operations, so the switch is read on the commands a server registers.
TIER2_COMMANDS = {
    command.name for command in commands.product_commands_for("mcp") if command.tier == 2
}


def _server_view(monkeypatch: pytest.MonkeyPatch) -> tuple[set[str], set[str], set[str]]:
    """Build the FastMCP server; return its listed tools, the door operations, and the registered tier-2 commands.

    build_server() calls load_dotenv(override=True); neutralize it so the repo
    `.env` can't clobber the test's EVERMATTER_VAULT_PATH / EVERMATTER_DISABLE_TIER2.
    """
    import asyncio

    from evermatter import server as server_module

    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    mcp = server_module.build_server(require_auth=False)
    listed = {tool.name: tool for tool in asyncio.run(mcp.list_tools(run_middleware=False))}
    operations = {
        operation for door in ("inspect_memory", "manage_memory")
        for operation in listed[door].parameters["properties"]["operation"]["enum"]
    }
    registered = {name for name in TIER2_COMMANDS if asyncio.run(mcp.get_tool(name)) is not None}
    return set(listed), operations, registered


_TIER1_TOOLS = {
    "search_memory", "read_page", "create_note", "save_source", "edit_note", "list_review_items",
    "inspect_memory", "manage_memory",
}


def test_tier2_registered_by_default(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_TIER2", raising=False)
    names, operations, registered = _server_view(monkeypatch)
    # Tier 1 read/write ops are always present...
    assert _TIER1_TOOLS <= names
    # ...and so are the Tier 2 escape hatches when the flag is unset.
    assert TIER2_COMMANDS <= registered
    assert {"dataset.query", "media.video"} <= operations


def test_tier2_dropped_when_disabled(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_TIER2", "1")
    names, operations, registered = _server_view(monkeypatch)
    # Tier 1 stays fully registered: only the escape hatches drop.
    assert _TIER1_TOOLS <= names
    tier1_shared = {
        command.name for command in commands.product_commands_for("mcp", expose_tier2=False)
    }
    assert registered.isdisjoint(TIER2_COMMANDS - tier1_shared)
    assert not {"dataset.query", "media.video"} & operations


def test_excluded_frontmatter_fields_are_refused(vault: Path) -> None:
    """The schema excludes `confidence`/`decay_at`/`expires_at`; the writers must
    enforce that, not just document it. Regression for the audit's confidence-float
    finding (edit_memory(field='confidence') previously persisted 0.99)."""
    import asyncio

    from evermatter import server as server_module

    mcp = server_module.build_server(require_auth=False)
    note = vault / "Knowledge Base" / "Notes" / "Insights" / "conf.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("---\ntype: insight\n---\n# C\n\nBody.\n", encoding="utf-8")
    rel = "Knowledge Base/Notes/Insights/conf.md"

    refusal = asyncio.run(mcp.call_tool(
        "edit_note",
        {"note": rel, "why": "x", "action": "set_fields", "fields": {"confidence": 0.99}},
        run_middleware=True,
    ))
    assert refusal.structured_content["error"]["code"] == "EXCLUDED_FIELD"
    assert "confidence" not in note.read_text(encoding="utf-8")

    # create_file with an excluded key in its frontmatter dict is refused too.
    with pytest.raises(create_file_module.CreateFileError) as ce:
        create_file_module.create_file(
            vault, path="Notes/Insights/decay.md",
            content="x", frontmatter={"type": "insight", "decay_at": "2030-01-01"},
            today=TODAY,
        )
    assert ce.value.code == "EXCLUDED_FIELD"


def test_semantic_create_marks_generated_index_and_log_as_derived_auxiliaries(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import semantic_writes

    path = "Knowledge Base/Notes/Insights/derived-auxiliaries.md"
    content = "# Derived auxiliaries\n\n## Observations\n\n- [constraint] Keep generated output sealed.\n"
    frontmatter = {"type": "insight", "title": "Derived auxiliaries", "status": "active"}
    validation = create_file_module.create_file(
        vault, path=path, content=content, frontmatter=frontmatter,
        today=TODAY, validate_only=True,
    )
    captured: dict[str, object] = {}

    class _Committed:
        def as_dict(self):
            return {}

        def receipt_warnings(self):
            return []

    def commit(root, **kwargs):
        captured.update(kwargs)
        return _Committed()

    monkeypatch.setattr(semantic_writes, "commit_creation", commit)
    create_file_module.create_file(
        vault, path=path, content=content, frontmatter=frontmatter,
        today=TODAY, draft_id=validation.draft_id, draft_hash=validation.draft_hash,
        draft_token=validation.draft_token,
    )

    derived = captured["derived_auxiliary_writes"]
    assert {role for role, _write in derived} == {"index", "operation-log"}
    assert {(write.path.name) for _role, write in derived} >= {"index.md", "log.md"}
