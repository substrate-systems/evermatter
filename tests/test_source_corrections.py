"""A correction changes current custody without changing historical originals."""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace

import pytest
import yaml
from test_belongs_to import stage_files  # noqa: F401

from evermatter import (
    access,
    add,
    artifact_recovery,
    client_artifacts,
    commands,
    compile_proposal,
    corpus_aware,
    delete_file,
    memory_refs,
    preserve,
    reserved_paths,
    set_frontmatter_field,
    source_closure,
    source_corrections,
    speech_attach,
    vault_portability,
)
from evermatter import vault as vault_module
from evermatter.governance.principal import owner_principal, request_scope


def test_editing_a_transcribed_recording_points_transcript_correction_at_reprocess(vault, monkeypatch):
    payload = b"fake audio bytes, no container"
    binary = vault / "Knowledge Base" / "Evidence" / "Audio" / "interview.m4a"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(payload)
    relative = binary.relative_to(vault).as_posix()
    commands.op_process_media(vault, path=relative, operation="process")
    monkeypatch.setattr(speech_attach, "container_duration", lambda _path: 120.0)
    segments = [
        {"start": 0.0, "end": 4.0, "text": "Welcome back to the show."},
        {"start": 4.0, "end": 9.0, "text": "Thanks for having me."},
        {"start": 9.0, "end": 14.0, "text": "Let us start with the move."},
    ]
    commands.op_process_media(
        vault, path=relative, operation="attach-speech",
        binary_sha256=hashlib.sha256(payload).hexdigest(), binary_size=len(payload),
        segments=segments, engine="whisper-large-v3 + pyannote-3.1",
    )
    page = binary.with_name(binary.name + ".md").relative_to(vault).as_posix()

    with pytest.raises(set_frontmatter_field.SetFrontmatterError) as caught:
        set_frontmatter_field.set_frontmatter_field(
            vault, path=page, field="title", value="Corrected interview title", why="Fix the title.",
        )

    assert caught.value.code == "APPEND_ONLY"
    reason = caught.value.reason
    assert f'manage_memory(operation="media.reprocess", arguments={{"path": "{relative}"' in reason
    assert '"languages": [' in reason
    assert '"multilingual": true' in reason
    assert '"tracks"' in reason
    assert reason.index("media.reprocess") < reason.index("save_source")


def test_editing_a_plain_text_source_keeps_the_save_source_correction(vault, source_schema):
    old = add.add(vault, source_schema, source_type="session", title="Session notes", content="The first account.")

    with pytest.raises(set_frontmatter_field.SetFrontmatterError) as caught:
        set_frontmatter_field.set_frontmatter_field(
            vault, path=old.path, field="title", value="Corrected session notes", why="Fix the title.",
        )

    assert caught.value.code == "APPEND_ONLY"
    expected = (
        "To correct this Source, call save_source with no files (a text Source passes its text as content again), "
        'the corrected title, kind and url, and options.correction = {"supersedes": '
        f'"{old.ref}", "expected_hash": "<its content_hash from read_page>", '
        '"reason": "<what was wrong>"}. A correction keeps every field it leaves out (url "" removes the url) and '
        "keeps the stored original."
    )
    assert caught.value.reason.endswith(expected)
    assert "media.reprocess" not in caught.value.reason


def test_a_refused_delete_of_a_recap_says_how_to_leave_a_part_out(vault, source_schema):
    """A person asks to forget one thing, and the assistant tries to delete the recap that holds it. A refusal that
    names no way on ends the attempt there, and the next chat brings the thing back."""
    recap = add.add(
        vault, source_schema, source_type="episode", title="Odile and Bram", content="Odile sings. Bram bakes.",
        extra_frontmatter={"summary": "Two people.", "episode": "ep-" + "5" * 32, "episode_digest": "d" * 64},
    )

    with pytest.raises(delete_file.DeleteFileError) as caught:
        delete_file.delete_file(vault, path=recap.path, confirm=True)

    assert caught.value.code == "APPEND_ONLY"
    assert "call save_source with no files" in caught.value.reason
    assert f'options.correction = {{"supersedes": "{recap.ref}"' in caught.value.reason
    assert caught.value.reason.endswith("stays stored: tell the person that.")

    add.add(
        vault, source_schema, source_type="session", title="Bram", content="Bram bakes.",
        correction={
            "supersedes": recap.ref, "reason": "Asked to leave a part out.",
            "expected_hash": vault_module.content_hash((vault / recap.path).read_text(encoding="utf-8")),
        },
    )
    with pytest.raises(delete_file.DeleteFileError) as again:
        delete_file.delete_file(vault, path=recap.path, confirm=True)
    assert "A later text has replaced it" in again.value.reason
    # The later text may be an ordinary correction that still holds the part, so the way on is that one.
    assert "read_page on this page opens it" in again.value.reason
    assert "save_source" not in again.value.reason


def test_following_a_refused_delete_leaves_the_part_in_no_field_of_the_later_text(vault, source_schema):
    """A correction keeps the fields a call leaves out, so the refusal names each one that this page holds."""
    old = commands.op_capture_source(
        vault, source_schema, title="Lessons", content="Odile sings. Bram bakes.", source_kind="odile-notes",
        why_captured="Odile asked for it.", tags=["odile"], projects=["odile-choir"], url="https://example.com/odile",
        domain="odile", document_form="odile-letter",
    )["source"]
    text = (vault / old["path"]).read_text(encoding="utf-8")

    with pytest.raises(delete_file.DeleteFileError) as caught:
        delete_file.delete_file(vault, path=old["path"], confirm=True)
    named = caught.value.reason.split("unless you pass them: ")[1].split(". ")[0].split(", ")
    without = {
        "source_kind": "session", "why": "", "tags": [], "projects": [], "url": "", "domain": "music", "document_form": "",
    }
    assert set(named) == set(without)
    assert len(named) == len(add.correction_carry(text))

    later = commands.op_capture_source(
        vault, source_schema, title="Lessons", content="Bram bakes.",
        correction={
            "supersedes": old["ref"], "reason": "Asked to leave a part out.",
            "expected_hash": vault_module.content_hash(text),
        },
        **{"why_captured" if name == "why" else name: without[name] for name in named},
    )["source"]
    assert "odile" not in later["path"].lower()
    assert "odile" not in (vault / later["path"]).read_text(encoding="utf-8").lower()


def test_a_refused_delete_of_an_older_page_without_kept_fields_names_none(vault, source_schema):
    page = add.add(vault, source_schema, source_type="session", title="Lessons", content="Odile sings.")
    text = (vault / page.path).read_text(encoding="utf-8")
    (vault / page.path).write_text(
        "".join(line for line in text.splitlines(keepends=True) if not line.startswith(("source_type:", "domain:", "tags:"))),
        encoding="utf-8",
    )
    assert not add.correction_carry((vault / page.path).read_text(encoding="utf-8"))

    with pytest.raises(delete_file.DeleteFileError) as caught:
        delete_file.delete_file(vault, path=page.path, confirm=True)

    assert "unless you pass them" not in caught.value.reason
    assert "}. The earlier text then leaves" in caught.value.reason


def test_a_refused_delete_reads_no_kept_recording(vault, monkeypatch):
    """A kept file can be larger than the memory of the machine, and only a page can be corrected."""
    path = "Knowledge Base/Evidence/claim/lesson.mp4"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_bytes(b"\x00\x01video")
    monkeypatch.setattr(source_corrections, "_captured_source", lambda *_: pytest.fail("the file was read"))

    with pytest.raises(delete_file.DeleteFileError) as caught:
        delete_file.delete_file(vault, path=path, confirm=True)

    assert caught.value.reason.endswith("Deletions are forbidden — supersede instead.")


@pytest.mark.parametrize("hindrance", ["evidence", "a kept file", "a read-only folder", "a caller who may not correct"])
def test_a_refused_delete_names_no_way_that_this_page_or_caller_does_not_have(vault, source_schema, monkeypatch, hindrance):
    page = add.add(vault, source_schema, source_type="session", title="Session notes", content="The account.")
    path = page.path
    if hindrance == "evidence":
        path = "Knowledge Base/Evidence/claim/receipt.md"
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text("# Receipt\n\nThe receipt for the kettle.\n", encoding="utf-8")
    elif hindrance == "a kept file":
        text = (vault / path).read_text(encoding="utf-8")
        (vault / path).write_text(text.replace("---\n", "---\nevidence_file: Knowledge Base/Evidence/scan.pdf\n", 1), encoding="utf-8")
    elif hindrance == "a read-only folder":
        monkeypatch.setattr(access, "writable_reason", lambda _root, rel: "read-only" if rel == path else None)
    else:
        monkeypatch.setattr(source_corrections, "can_record", lambda _root, _reference: False)

    with pytest.raises(delete_file.DeleteFileError) as caught:
        delete_file.delete_file(vault, path=path, confirm=True)

    assert caught.value.code == "APPEND_ONLY"
    assert caught.value.reason.endswith("Deletions are forbidden — supersede instead.")


def test_correction_preserves_history_and_selects_current_consumers(vault, source_schema, monkeypatch):
    old = add.add(vault, source_schema, source_type="session", title="First transcript", content="A timestamp is 09:01.")
    historical = (vault / old.path).read_bytes()
    corrected = add.add(
        vault, source_schema, source_type="session", title="Correct transcript", content="The timestamp is 09:02.",
        correction={"supersedes": old.path, "expected_hash": vault_module.content_hash(historical.decode()), "reason": "Original timestamp restored"},
    )
    assert (vault / old.path).read_bytes() == historical
    metadata, _, _ = vault_module.parse_frontmatter((vault / corrected.path).read_text())
    assert metadata["supersedes"] == old.ref
    current = source_corrections.resolve_current(vault, old.path)
    assert current.selected_path == corrected.path
    assert current.selected_ref == corrected.ref
    assert "09:02" in current.source
    assert current.as_dict()["requested_ref"] == old.ref
    receipt = source_corrections.receipt_root(vault) / f"{memory_refs.parse_memory_ref(old.ref)}.json"
    entry = json.loads(receipt.read_text())
    assert entry["new_ref"] == corrected.ref
    assert reserved_paths.classify_logical(receipt.relative_to(vault).as_posix()).descriptor_id == "source-corrections"
    assert vault_portability.classify_artifact(receipt.relative_to(vault).as_posix()).artifact_class == vault_portability.ArtifactClass.CANONICAL

    compiled = f'---\ntype: insight\nsources: ["{old.ref}"]\n---\n\n# A conclusion\n'
    closure = source_closure.prepare_source_closure(vault, compiled, destination="Knowledge Base/Notes/Insights/conclusion.md")
    assert closure.inspection.resolved_paths == (corrected.path,)
    assert {write.path for write in closure.backref_writes} == {vault / corrected.path}
    assert receipt.relative_to(vault).as_posix() in {guard.target for guard in closure.required_guards}
    monkeypatch.setattr(corpus_aware, "suggest_related", lambda *args, **kwargs: [])
    proposal = compile_proposal.propose_compilation(vault, sources=[old.path.removesuffix(".md")])
    assert proposal["suggested_sources"] == [corrected.path.removesuffix(".md")]
    assert proposal["suggested_title"] == "Correct transcript"
    assert "09:02" in proposal["source_excerpts"][0]["excerpt"]
    assert "09:01" not in proposal["source_excerpts"][0]["excerpt"]

    # Extraction and back-reference workers can still update supported historical metadata.
    historical_text, historical_guard = vault_module.read_guarded_text(vault, vault / old.path)
    updated = vault_module.append_frontmatter_list_item(historical_text, "ingested_into", "[[Knowledge Base/Notes/Insights/prior-note]]")
    vault_module.batch_atomic_write([vault_module.PlannedWrite(vault / old.path, updated, guard=historical_guard)], vault_root=vault)
    assert source_corrections.resolve_current(vault, old.path).selected_ref == corrected.ref


def test_custody_page_follows_correction_but_artifact_path_stays_exact(vault, source_schema, tmp_path):
    historical_bytes = b"---\ninvalid: [\n---\nhistorical transcript\r\n"
    current_bytes = b"---\ninvalid: [\n---\ncorrect transcript\r\n"
    staged = tmp_path / "transcript.md"
    staged.write_bytes(historical_bytes)
    old = add.add(vault, source_schema, source_type="session", title="Historical recording", content="", artifact=add.SourceArtifact(staged, "transcript.md"))
    old_page = (vault / old.path).read_bytes()
    staged.write_bytes(current_bytes)
    current = add.add(
        vault, source_schema, source_type="session", title="Current recording", content="", artifact=add.SourceArtifact(staged, "transcript.md"),
        correction={"supersedes": old.path, "expected_hash": vault_module.content_hash(old_page.decode()), "reason": "Restore exact original"},
    )
    who = owner_principal(surface="mcp")
    with request_scope(who):
        with artifact_recovery.stage(vault, old.path, who) as (copied, descriptor):
            assert reserved_paths.read_held(copied, 0, copied.size) == current_bytes
            assert descriptor["path"] == current.artifact_path
        with artifact_recovery.stage(vault, old.artifact_path, who) as (copied, descriptor):
            assert reserved_paths.read_held(copied, 0, copied.size) == historical_bytes
            assert descriptor["path"] == old.artifact_path
    assert (vault / old.path).read_bytes() == old_page
    assert (vault / old.artifact_path).read_bytes() == historical_bytes

    context = vault_portability.PortabilityContext(
        cell_id="cell-test", vault_id="vault-test", operation_id="correction-export",
        created_at="2026-10-26T12:00:00+00:00", operator_authorized=True,
        lifecycle_state="quiesced", routing_stopped=True, active_mutations=0,
        background_writers_stopped=True, reads_allowed=True,
    )
    exported = vault_portability.export_quiesced_vault(vault, tmp_path / "exports", context=context)
    restored = tmp_path / "restored"
    vault_portability.prepare_restore(exported.archive_path, restored, context=replace(context, lifecycle_state="restore-staging"))
    assert source_corrections.resolve_current(restored, old.path).selected_ref == current.ref
    assert (restored / old.path).read_bytes() == old_page
    assert (restored / old.artifact_path).read_bytes() == historical_bytes
    assert (restored / current.artifact_path).read_bytes() == current_bytes


def test_stale_hash_and_parallel_corrections_leave_no_orphan(vault, source_schema):
    old = add.add(vault, source_schema, source_type="session", title="Original", content="Original body")
    before = {path for path in (vault / "Knowledge Base/Sources").rglob("*.md")}
    with pytest.raises(ValueError, match="SOURCE_CORRECTION_STALE"):
        add.add(vault, source_schema, source_type="session", title="Stale replacement", content="Correct body", correction={"supersedes": old.path, "expected_hash": "0" * 64, "reason": "Restore original"})
    assert {path for path in (vault / "Knowledge Base/Sources").rglob("*.md")} == before
    correction = {"supersedes": old.path, "expected_hash": vault_module.content_hash((vault / old.path).read_text()), "reason": "Restore original"}

    def capture(title):
        try:
            return add.add(vault, source_schema, source_type="session", title=title, content="Correct body", correction=correction)
        except (ValueError, vault_module.CreateOnlyConflict):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(copy_context().run, capture, title) for title in ("Correction one", "Correction two")]
        results = [call.result() for call in calls]
    assert sum(result is not None for result in results) == 1
    assert len({path for path in (vault / "Knowledge Base/Sources").rglob("*.md")} - before) == 1
    assert len(list(source_corrections.receipt_root(vault).glob("*.json"))) == 1


@pytest.mark.parametrize("failure", ["withheld", "missing", "malformed", "cycle"])
def test_invalid_or_withheld_successor_is_content_free(vault, source_schema, failure):
    old = add.add(vault, source_schema, source_type="session", title="Public original", content="Historical body")
    new = add.add(vault, source_schema, source_type="session", title="Sensitive replacement", content="Sensitive current body", correction={"supersedes": old.path, "expected_hash": vault_module.content_hash((vault / old.path).read_text()), "reason": "Sensitive correction reason"})
    receipt = source_corrections.receipt_root(vault) / f"{memory_refs.parse_memory_ref(old.ref)}.json"
    if failure == "missing":
        (vault / new.path).unlink()
    elif failure == "malformed":
        receipt.write_text("{invalid json")
    elif failure == "cycle":
        entry = json.loads(receipt.read_text())
        entry.update(new_ref=old.ref, new_path=old.path)
        receipt.write_text(json.dumps(entry))

    def allowed(path):
        return failure != "withheld" or path != new.path

    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as caught:
        source_corrections.resolve_current(vault, old.path, authorize_path=allowed)
    assert str(caught.value) == "SOURCE_UNAVAILABLE: source is unavailable"
    compiled = f'---\ntype: insight\nsources: ["{old.path}"]\n---\n# Conclusion\n'
    closure = source_closure.inspect_source_closure(vault, compiled, authorize_path=allowed)
    assert not closure.closed
    assert closure.resolved == ()


def test_legacy_identity_requires_explicit_repair(vault, source_schema):
    path = vault / "Knowledge Base/Sources/Sessions/legacy.md"
    path.write_text("---\ntype: source\n---\n# Historical original\n")
    with pytest.raises(ValueError, match="SOURCE_CORRECTION_ID_REQUIRED"):
        add.add(vault, source_schema, source_type="session", title="Correction", content="Correct body", correction={"supersedes": path.relative_to(vault).as_posix(), "expected_hash": vault_module.content_hash(path.read_text()), "reason": "Restore original"})
    assert not any(key in path.read_text() for key in memory_refs.IDENTITY_KEYS)


def test_legacy_markdown_source_receipt_replays_and_original_cannot_claim_identity(vault, source_schema, tmp_path, monkeypatch):
    original = b"---\ntype: source\nsource_identity: malformed-untrusted-value\n---\nOriginal Markdown\n"

    def stage(file, _budget, **kwargs):
        staged = tmp_path / "original.md"
        staged.write_bytes(original)
        digest, size = add.artifact_identity(staged)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=staged, size=size, sha256=digest,
            content_type="text/markdown", filename="original.md",
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    inputs = {
        "source_schema": source_schema, "title": "Legacy original", "source_type": "session",
        "files": [{"file_id": "original", "file_name": "original.md", "mime_type": "text/markdown", "download_url": "https://files.example/original"}],
        "adoption": {"key": "legacy-original", "trigger": "selected", "selected_file_id": "original"},
    }
    captured = client_artifacts.capture_source_artifacts(vault, **inputs)
    receipt = captured["files"][0]["adoption"]
    artifact = vault / receipt["stored_path"]
    page = vault / receipt["page_path"]
    artifact, legacy = _legacy_markdown_pair(vault, artifact, page)

    replay = client_artifacts.capture_source_artifacts(vault, **inputs)
    assert replay["files"][0]["outcome"] == "replayed"
    assert replay["files"][0]["adoption"]["page_path"] == legacy.relative_to(vault).as_posix()
    who = owner_principal(surface="mcp")
    with request_scope(who):
        with artifact_recovery.stage(vault, artifact.relative_to(vault).as_posix(), who) as (copied, _):
            assert reserved_paths.read_held(copied, 0, copied.size) == original
        captured_identity = add.add(
            vault, source_schema, title="Independent capture", source_type="session", content="Trusted authored text",
            source_identity={"system": "archive", "record_id": "independent", "revision": "one"},
        )
    assert captured_identity.capture_outcome == "created"


def _legacy_original(vault, source_schema, tmp_path, original, *, title="Legacy original"):
    staged = tmp_path / "legacy.md"
    staged.write_bytes(original)
    result = add.add(vault, source_schema, content="", title=title, source_type="session", artifact=add.SourceArtifact(staged, "legacy.md"))
    artifact = vault / result.artifact_path
    page = vault / result.path
    legacy_artifact, legacy_page = _legacy_markdown_pair(vault, artifact, page)
    return replace(result, path=legacy_page.relative_to(vault).as_posix(), artifact_path=legacy_artifact.relative_to(vault).as_posix())


def _legacy_markdown_pair(vault, artifact, page):
    legacy_artifact = artifact.with_suffix("") if artifact.name.endswith((".md.bin", ".md.txt")) else artifact
    legacy_page = preserve._sidecar_path(legacy_artifact, protected=True)
    metadata, body, _ = vault_module.parse_frontmatter(page.read_text())
    metadata["evidence_file"] = legacy_artifact.relative_to(vault).as_posix()
    # A legacy `.md` original was never classified for extraction.
    metadata.pop("media_type", None)
    metadata.pop("extracted_by", None)
    if "artifact_adoption" in metadata:
        metadata["artifact_adoption"]["stored_path"] = legacy_artifact.relative_to(vault).as_posix()
        metadata["artifact_adoption"]["page_path"] = legacy_page.relative_to(vault).as_posix()
    if artifact != legacy_artifact:
        artifact.rename(legacy_artifact)
    if page != legacy_page:
        page.rename(legacy_page)
    legacy_page.write_text("---\n" + yaml.safe_dump(metadata, sort_keys=False) + "---\n" + body)
    return legacy_artifact, legacy_page


def test_legacy_original_uuid_cannot_redirect_canonical_source(vault, source_schema, tmp_path):
    victim = add.add(vault, source_schema, title="Trusted original", content="Trusted content", source_type="session")
    original = f"---\ntype: source\nexomem_id: {memory_refs.parse_memory_ref(victim.ref)}\n---\nUploaded bytes\n".encode()
    captured = _legacy_original(vault, source_schema, tmp_path, original)
    before = {path: path.read_bytes() for path in vault.rglob("*.md")}
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        add.add(vault, source_schema, title="Attempted redirect", content="Other text", source_type="session", correction={"supersedes": captured.artifact_path, "expected_hash": hashlib.sha256(original).hexdigest(), "reason": "Correct the upload"})
    assert {path: path.read_bytes() for path in vault.rglob("*.md")} == before
    assert source_corrections.resolve_current(vault, victim.path).selected_ref == victim.ref
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        source_corrections.resolve_current(vault, captured.artifact_path)
    corrected = add.add(vault, source_schema, title="Correct wrapper", content="Correct original", source_type="session", correction={"supersedes": captured.path, "expected_hash": vault_module.content_hash((vault / captured.path).read_text()), "reason": "Correct the captured Source"})
    assert source_corrections.resolve_current(vault, captured.path).selected_ref == corrected.ref


@pytest.mark.parametrize("deny_occupant", [False, True])
def test_renamed_successor_uses_identity_when_hint_is_reused(vault, source_schema, deny_occupant):
    old = add.add(vault, source_schema, title="Earlier original", content="Earlier content", source_type="session")
    current = add.add(vault, source_schema, title="Current original", content="Current content", source_type="session", correction={"supersedes": old.path, "expected_hash": vault_module.content_hash((vault / old.path).read_text()), "reason": "Restore original"})
    renamed = (vault / current.path).with_name("renamed-current.md")
    (vault / current.path).rename(renamed)
    unrelated = add.add(vault, source_schema, title="Current original", content="Unrelated content", source_type="session")
    assert unrelated.path == current.path

    def authorize(path):
        return not deny_occupant or path != unrelated.path

    resolved = source_corrections.resolve_current(vault, old.path, authorize_path=authorize)
    assert resolved.selected_path == renamed.relative_to(vault).as_posix()
    assert resolved.selected_ref == current.ref
    assert "Current content" in resolved.source
    assert resolved.guard.target == renamed.relative_to(vault).as_posix()


def test_duplicate_canonical_uuid_cannot_publish_a_correction(vault, source_schema):
    old = add.add(vault, source_schema, title="Canonical original", content="Original text", source_type="session")
    source = (vault / old.path).read_text()
    duplicate = (vault / old.path).with_name("duplicate-original.md")
    duplicate.write_text(source)
    before = {path: path.read_bytes() for path in vault.rglob("*.md")}
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        add.add(vault, source_schema, title="Correction", content="Correct text", source_type="session", correction={"supersedes": old.path, "expected_hash": vault_module.content_hash(source), "reason": "Restore original"})
    assert {path: path.read_bytes() for path in vault.rglob("*.md")} == before


def test_legacy_custody_skips_an_unrelated_occupied_companion_name(vault, source_schema, tmp_path):
    original = b"# Legacy original\nExact historical bytes.\n"
    captured = _legacy_original(vault, source_schema, tmp_path, original)
    unrelated = add.add(vault, source_schema, title="Legacy original notes", content="Unrelated page", source_type="session")
    assert vault / unrelated.path == preserve._sidecar_path(vault / captured.artifact_path, protected=False)
    who = owner_principal(surface="mcp")
    with request_scope(who):
        with artifact_recovery.stage(vault, captured.artifact_path, who) as (copied, _):
            assert reserved_paths.read_held(copied, 0, copied.size) == original


def test_utf16_markdown_capture_keeps_bytes_outside_page_indexes_and_extracts_its_text(vault, source_schema, tmp_path):
    from evermatter import epistemic_graph, extract

    original = "---\ntype: source\n---\n# Original Ω\r\n".encode("utf-16")
    staged = tmp_path / "original.md"
    staged.write_bytes(original)
    captured = add.add(vault, source_schema, title="UTF16 document", content="", source_type="session", artifact=add.SourceArtifact(staged, "original.md", "text/markdown; charset=utf-16"), expected_sha256=hashlib.sha256(original).hexdigest())
    assert captured.artifact_path.endswith(".md.txt")
    assert captured.path == captured.artifact_path + ".md"
    assert (vault / captured.artifact_path).read_bytes() == original
    metadata, _, _ = vault_module.parse_frontmatter((vault / captured.path).read_text())
    assert (metadata["media_type"], metadata["extracted_by"]) == ("text", "pending")
    assert "# Original Ω" in extract.extract_text(vault / captured.artifact_path).text
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    who = owner_principal(surface="mcp")
    with request_scope(who):
        with artifact_recovery.stage(vault, captured.path, who) as (copied, descriptor):
            assert reserved_paths.read_held(copied, 0, copied.size) == original
            assert descriptor["file_name"] == "original.md"
            assert descriptor["mime_type"] == "text/markdown; charset=utf-16"


@pytest.mark.parametrize("content_type", ["text/plain\r\nX-Injected: 1", "x" * 256])
def test_original_content_type_keeps_recovery_header_bounds(vault, source_schema, tmp_path, content_type):
    staged = tmp_path / "original.md"
    staged.write_bytes(b"# Original\n")
    captured = add.add(vault, source_schema, title="Original headers", content="", source_type="session", artifact=add.SourceArtifact(staged, "original.md", content_type))
    who = owner_principal(surface="mcp")
    with request_scope(who), pytest.raises(artifact_recovery.RecoveryUnavailable):
        with artifact_recovery.stage(vault, captured.path, who):
            pytest.fail("invalid MIME reached original delivery")


@pytest.mark.parametrize("name", ["ref", "title", "unknown", "stale"])
def test_a_corrected_source_is_found_before_the_save_holds_other_saves(vault, source_schema, monkeypatch, name):
    """Defect: a correction looked its Source up under the save lock, by a walk of the vault, so one refused correction
    held up every other save for as long as that walk took."""
    from test_write_no_loss import _mcp, _mcp_call

    from evermatter import mutation_lock, page_names

    old = add.add(vault, source_schema, source_type="session", title="Harbour talk", content="The talk began at 09:01.")
    text = (vault / old.path).read_text(encoding="utf-8")
    under_lock: list[str] = []

    def watch(module, function):
        original = getattr(module, function)

        def watched(root, value, *args, **kwargs):
            if mutation_lock.current_thread_holds_boundary():
                under_lock.append(value)
            return original(root, value, *args, **kwargs)

        monkeypatch.setattr(module, function, watched)

    watch(page_names, "resolve_page")
    watch(memory_refs, "resolve_identifier")
    named = {"title": "Harbour talk", "unknown": "No such talk"}.get(name, old.ref)
    reply = _mcp_call(_mcp(monkeypatch), "save_source", {
        "title": "Harbour talk", "source_kind": "session", "content": "The talk began at 09:02.",
        "options": {"correction": {
            "supersedes": named, "reason": "The time was wrong.",
            "expected_hash": "0" * 64 if name == "stale" else vault_module.content_hash(text),
        }},
    })

    assert ("error" in reply) == (name in ("unknown", "stale")), reply
    # A page path answers from one file; a ref or a title is what walks the vault.
    assert named not in under_lock
    if "error" in reply:
        assert under_lock == []
        assert ("SOURCE_UNAVAILABLE" if name == "unknown" else "SOURCE_CORRECTION_STALE") in str(reply)


def test_a_source_that_changes_after_it_was_found_is_not_corrected(vault, source_schema, monkeypatch):
    """The page is found before the save holds the lock, so the hash the caller read is checked again under it."""
    from test_write_no_loss import _mcp, _mcp_call

    old = add.add(vault, source_schema, source_type="session", title="Harbour talk", content="The talk began at 09:01.")
    text = (vault / old.path).read_text(encoding="utf-8")
    prepare, calls = source_corrections.prepare_correction, []

    def change_after_the_first(root, value):
        plan = prepare(root, value)
        if not calls:
            (vault / old.path).write_text(text.replace("09:01", "09:03"), encoding="utf-8")
        calls.append(value)
        return plan

    monkeypatch.setattr(source_corrections, "prepare_correction", change_after_the_first)
    reply = _mcp_call(_mcp(monkeypatch), "save_source", {
        "title": "Harbour talk", "source_kind": "session", "content": "The talk began at 09:02.",
        "options": {"correction": {
            "supersedes": old.ref, "expected_hash": vault_module.content_hash(text), "reason": "The time was wrong."}},
    })

    assert "SOURCE_CORRECTION_STALE" in str(reply["error"])
    assert not source_corrections.receipt_root(vault).exists() or not list(source_corrections.receipt_root(vault).iterdir())


@pytest.mark.usefixtures("stage_files")
def test_corrections_keep_replace_and_clear_file_links(vault, source_schema):
    from test_belongs_to import FIRST, SECOND, SURVEY, handle, note

    from evermatter.governance.principal import library_scope

    with library_scope():
        first, second, survey = [note(vault, slug, title) for slug, title in
                                 (("pilot", FIRST), ("crew", SECOND), ("plan", SURVEY))]
        path = None

        def correct(title, targets, **arguments):
            nonlocal path
            if path:
                arguments["correction"] = {"supersedes": path, "reason": "Correct the chart",
                                           "expected_hash": vault_module.content_hash((vault / path).read_text())}
            reply = commands.op_capture_source(vault, source_schema, title=title, source_kind="session", **arguments)
            path = reply["source"]["path"] if reply.get("text_only") else reply["files"][0]["page"]
            fields = vault_module.parse_frontmatter((vault / path).read_text())[0]
            assert fields.get("belongs_to", []) == [f"[[{target[:-3]}]]" for target in targets]
            for target in (first, second, survey):
                inbound = commands.op_list_inbound_links(vault, target)["inbound"]
                assert [row["path"] for row in inbound] == ([path] if target in targets else [])
            return reply

        correct("Chart", [first, second], files=[handle("chart.pdf")], belongs_to=[FIRST, SECOND])
        assert "linked_to" not in correct("Soundings", [first, second])
        correct("Log", [first, second], content="A new sounding.")
        correct("Record", [first, second], files=[handle("log.md")])
        missed = correct("Correction", [first, second], belongs_to=["Unknown berth"])
        assert "Unknown berth" in missed["not_linked"][0] and "linked_to" not in missed
        changed = correct("Revision", [survey], content="Revised.", belongs_to=[SURVEY, "Unknown berth"])
        assert changed["linked_to"] == [SURVEY] and changed["not_linked"]
        correct("Final", [], content="Final.", belongs_to=[])


def test_a_correction_carries_a_hidden_link_without_reporting_it(vault, source_schema, tmp_path, monkeypatch):
    import datetime as dt
    import shutil

    from conftest import initialize_vault_state_offline
    from test_belongs_to import FIRST, note
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import duplicates, temporal
    from evermatter.governance.principal import library_scope

    with library_scope():
        hidden = note(vault, "pilot", FIRST, tags=["secret"])
        saved = commands.op_capture_source(vault, source_schema, title="Chart", source_kind="session",
                                           content="Soundings.", belongs_to=[FIRST])
    path = saved["source"]["path"]
    other = shutil.copytree(vault, tmp_path / "without-link")
    page = other / path
    page.write_text("".join(line for line in page.read_text().splitlines(True) if not line.startswith("belongs_to:")))
    initialize_vault_state_offline(other, source="isolated correction comparison")
    monkeypatch.setattr(temporal, "now", lambda: dt.datetime(2026, 12, 1, tzinfo=dt.UTC))
    monkeypatch.setattr(memory_refs, "new_id", lambda: "00000000-0000-4000-8000-0000000000c2")

    def correct(root):
        return commands.op_capture_source(
            root, source_schema, title="Correction", source_kind="session", content="Updated soundings.",
            correction={"supersedes": path, "reason": "Correct the chart",
                        "expected_hash": vault_module.content_hash((root / path).read_text())})

    # This writer cannot publish correction receipts. The refusal must tell it nothing about the old links.
    refusals = []
    for root in (vault, other):
        restrict_external(root, 'tags: ["secret"]')
        with request_scope(EXTERNAL):
            assert duplicates.withheld(root, hidden)
            with pytest.raises(ValueError, match="WRITE_REFUSED") as refusal:
                correct(root)
            refusals.append(str(refusal.value))
    assert refusals[0] == refusals[1]

    # A writer who can publish the correction copies, but never announces, the earlier link.
    with library_scope():
        reply = correct(vault)
        assert reply == correct(other)
    successor = reply["source"]["path"]
    assert hidden[:-3] in (vault / successor).read_text()
    assert hidden[:-3] not in (other / successor).read_text()
    assert FIRST not in str(reply) and hidden[:-3] not in str(reply)
