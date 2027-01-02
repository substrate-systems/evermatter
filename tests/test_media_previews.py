"""Persisted previews follow the original from worker claim to inline release."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
from test_cloud_video_frames import codec_video as codec_video
from test_image_view import _call, _photo, _upload
from test_image_view import served as served
from test_media_store import selected_store as selected_store
from test_pooled_media_processing import _drain

from evermatter import (
    artifact_recovery,
    extract,
    media_jobs,
    media_previews,
    media_processing,
    media_store,
    media_worker,
    request_budget,
)

pytestmark = [
    pytest.mark.frame_codecs,
    pytest.mark.skipif(os.name != "posix", reason="the codec child requires POSIX resource limits"),
]


@pytest.fixture(autouse=True)
def enable_preview_worker(monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.delenv("KB_MCP_DISABLE_MEDIA_EXTRACTION", raising=False)


def _capture_preview_original(vault, filename, data, *, protected=False):
    from evermatter import preserve
    from evermatter.governance.principal import library_scope

    with library_scope():
        return preserve.preserve_stream(
            vault, scope="Archive", category="Documents", filename=filename,
            stream=io.BytesIO(data), text="A stored document.", raw_protection=protected,
        )


@pytest.mark.parametrize("pages", [1, 3])
def test_pdf_preview_draws_only_the_first_page_in_the_child(vault, served, monkeypatch, pages):
    import sys

    from PIL import Image

    from evermatter.media_preview_child import MAX_SIDE

    pytest.importorskip("pypdfium2")
    mcp, _ = served
    original = io.BytesIO()
    with Image.new("RGB", (640, 800), "red") as first, Image.new("RGB", (800, 640), "blue") as later:
        first.save(original, "PDF", save_all=True, append_images=[later] * (pages - 1))
    captured = _capture_preview_original(vault, "report.pdf", original.getvalue())
    monkeypatch.setitem(sys.modules, "pypdfium2", None)

    result = _call(mcp, {"kind": "preview", "path": captured.path})
    assert result.structured_content["status"] == "available"
    assert [block.type for block in result.content] == ["text", "image"]
    image = result.content[1]
    assert image.mime_type == "image/jpeg"
    assert len(image.data) < media_previews.MAX_RECORD_BYTES
    with Image.open(io.BytesIO(base64.b64decode(image.data))) as shown:
        assert 0 < shown.width < shown.height <= MAX_SIDE
        red, green, blue = shown.getpixel((shown.width // 2, shown.height // 2))
        assert red > 200 and green < 50 and blue < 50

    alias = _call(mcp, {"kind": "preview", "path": captured.sidecar_path})
    assert alias.structured_content == result.structured_content
    with Image.open(io.BytesIO(base64.b64decode(alias.content[1].data))) as again:
        assert again.size == shown.size
        red, green, blue = again.getpixel((again.width // 2, again.height // 2))
        assert red > 200 and green < 50 and blue < 50


@pytest.mark.parametrize("layout", ["ordinary", "older"])
def test_a_preview_by_its_page_opens_no_unrelated_page(vault, source_schema, served, monkeypatch, layout):
    """A page beside the Source that looked like its companion made one preview read every stored Source."""
    from test_source_corrections import _legacy_markdown_pair

    from evermatter import add, reserved_paths, source_capture
    from evermatter.governance.principal import library_scope
    from evermatter.preserve import _sidecar_path

    mcp, _ = served
    name = "report.txt" if layout == "ordinary" else "report.md"
    with library_scope():
        saved = add.add(
            vault, source_schema, content="", title="A report", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(b"Stored attachment"), name, "text/plain"),
        )
    original, page = vault / saved.artifact_path, vault / saved.path
    if layout == "older":  # An older release named the page of a Markdown original differently.
        original, page = _legacy_markdown_pair(vault, original, page)
    beside = _sidecar_path(page, protected=False)
    selected, neighbour, stored = (path.relative_to(vault).as_posix() for path in (page, beside, original))
    assert not beside.exists()
    beside.write_text("---\ntype: [note\n---\n\n# A damaged page\n", encoding="utf-8")

    def unexpected(*args, **kwargs):
        pytest.fail("one preview read every stored Source")

    opened = []
    read = reserved_paths.read_generic_bytes

    def recorded(root, relative, *args, **kwargs):
        opened.append(str(relative))
        return read(root, relative, *args, **kwargs)

    monkeypatch.setattr(source_capture, "canonical_pages", unexpected)
    monkeypatch.setattr(reserved_paths, "read_generic_bytes", recorded)
    by_page = _call(mcp, {"kind": "preview", "path": selected}).structured_content
    assert by_page["path"] == stored
    assert selected in opened and neighbour not in opened


def test_a_preview_gives_up_on_a_markdown_original_too_large_to_be_a_page(vault, source_schema, served, monkeypatch):
    """A stored Markdown original shares its suffix with a page, so asking for its preview read all of it into memory."""
    from test_source_corrections import _legacy_markdown_pair

    from evermatter import add, reserved_paths
    from evermatter.governance.principal import library_scope

    mcp, _ = served
    with library_scope():
        saved = add.add(
            vault, source_schema, content="", title="A report", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(b"# A long report\n" * 64), "report.md", "text/plain"),
        )
    original, _page = _legacy_markdown_pair(vault, vault / saved.artifact_path, vault / saved.path)
    stored = original.relative_to(vault).as_posix()
    refused = []
    read = reserved_paths.read_generic_bytes

    def recorded(root, relative, *args, **kwargs):
        try:
            return read(root, relative, *args, **kwargs)
        except reserved_paths.ReservedPathLeafError as error:
            refused.append((str(relative), kwargs.get("max_bytes"), error.code))
            raise

    monkeypatch.setattr(artifact_recovery, "_MAX_NAMED_PAGE_BYTES", 512)
    monkeypatch.setattr(reserved_paths, "read_generic_bytes", recorded)
    reply = _call(mcp, {"kind": "preview", "path": stored}).structured_content
    assert reply["path"] == stored and "Previews are unavailable for .md files." in reply["reason"]
    assert (stored, 512, "INPUT_TOO_LARGE") in refused


def test_the_preview_child_inherits_no_server_secret(monkeypatch):
    """The process that draws an untrusted file held the server's signing key and upload token in its environment."""
    seen = {}

    def run(command, *, stdout, env, **kwargs):
        seen.update(env)
        stdout.write(b"\xff\xd8drawn\xff\xd9")

    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sekret")
    monkeypatch.setattr(media_previews.subprocess, "run", run)
    assert media_previews._decode(io.BytesIO(b"%PDF"), "pdf", ".pdf", 4096, time.monotonic() + 60)
    assert seen["TMPDIR"] and not [name for name in seen if name.startswith("EVERMATTER_")]


def test_a_pdf_preview_past_the_slots_answers_busy_not_missing(vault, monkeypatch):
    import threading

    from evermatter import commands
    from evermatter.governance.principal import owner_principal, request_scope

    captured = _capture_preview_original(vault, "report.pdf", b"%PDF-1.7 invalid contents")
    monkeypatch.setattr(artifact_recovery, "_SLOTS", threading.BoundedSemaphore(1))
    artifact_recovery._SLOTS.acquire()  # another read holds the only slot
    for path in (captured.path, captured.sidecar_path):
        with request_scope(owner_principal()), pytest.raises(ValueError, match="ORIGINAL_BUSY"):
            commands.op_read_media(vault, media="preview", path=path)


def test_a_pdf_preview_waits_for_the_picture_that_is_being_drawn(vault, monkeypatch):
    """Defect: a PDF and a large picture are drawn at once, and together they pass the memory of the service."""
    from evermatter import commands, image_view
    from evermatter.governance.principal import owner_principal, request_scope

    captured = _capture_preview_original(vault, "report.pdf", b"%PDF-1.7 invalid contents")
    monkeypatch.setattr(artifact_recovery, "request_deadline",
                        lambda: time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS + 0.1)
    with image_view._DECODE, request_scope(owner_principal()), pytest.raises(ValueError, match="ORIGINAL_BUSY"):
        commands.op_read_media(vault, media="preview", path=captured.path)


@pytest.mark.parametrize(("left", "answer"), [(0.4, "ORIGINAL_BUSY"), (60, "took too long")])
def test_a_drawing_cut_short_by_the_wait_says_that_a_retry_can_succeed(vault, monkeypatch, left, answer):
    """Defect: a PDF whose turn came late answers that it cannot be shown, although the next read shows it."""
    from evermatter.governance.principal import owner_principal, request_scope

    captured = _capture_preview_original(vault, "report.pdf", b"%PDF-1.7 invalid contents")
    monkeypatch.setattr(artifact_recovery, "request_deadline",
                        lambda: time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS + left)
    monkeypatch.setattr(media_previews, "_decode", _run_out_of_time)
    with request_scope(owner_principal()):
        if left < 1:
            with pytest.raises(artifact_recovery.RecoveryBusy):
                media_previews.show(vault, captured.path)
        else:
            assert answer in media_previews.show(vault, captured.path)[0]["reason"]


def _run_out_of_time(*_args, **_kwargs):
    raise subprocess.TimeoutExpired("codec", 1)


def test_a_pdf_that_would_draw_into_the_release_reserve_answers_busy(vault, monkeypatch):
    from evermatter import reserved_paths
    from evermatter.governance.principal import owner_principal, request_scope

    captured = _capture_preview_original(vault, "report.pdf", b"%PDF-1.7 invalid contents")
    deadline = time.monotonic() + 2 * request_budget.DELIVERY_RESERVE_SECONDS
    draw_finishes_at = deadline - 0.1

    def draw(_source, _kind, _suffix, _inline_bytes, draw_deadline):
        if draw_deadline < draw_finishes_at:
            raise subprocess.TimeoutExpired("codec", 1)
        # A drawing that uses the reserve leaves the subsequent custody check past the deadline.
        clock = SimpleNamespace(**(vars(time) | {"monotonic": lambda: deadline + 1}))
        monkeypatch.setattr(reserved_paths, "time", clock)
        return b"\xff\xd8drawn\xff\xd9"

    # Without a bound request budget, the draw asks for its own deadline after staging.
    deadlines = iter((deadline, deadline + request_budget.DELIVERY_RESERVE_SECONDS))
    monkeypatch.setattr(artifact_recovery, "request_deadline", lambda: next(deadlines))
    monkeypatch.setattr(media_previews, "_decode", draw)
    with request_scope(owner_principal()), pytest.raises(artifact_recovery.RecoveryBusy):
        media_previews.show(vault, captured.path)


@pytest.mark.parametrize("case", ["encrypted", "damaged", "empty", "oversized", "missing library"])
def test_pdf_preview_reports_why_it_is_unavailable(vault, served, tmp_path, monkeypatch, case):
    from _identity_pdf import make_pdf

    from evermatter import image_view

    if case != "missing library":
        pytest.importorskip("pypdfium2")
    reason = case
    if case == "damaged":
        original = b"%PDF-1.7 invalid contents"
    elif case == "empty":
        original = make_pdf(tmp_path / "empty.pdf", []).read_bytes()
        reason = "no pages"
    elif case == "encrypted":
        pytest.importorskip("pypdf")
        original = make_pdf(tmp_path / "locked.pdf", password="secret").read_bytes()
    else:
        original = make_pdf(tmp_path / "report.pdf").read_bytes()
    if case == "oversized":
        monkeypatch.setattr(image_view, "MAX_ORIGINAL_BYTES", len(original) - 1)
        reason = "too large"
    if case == "missing library":
        (tmp_path / "pypdfium2.py").write_text(
            "import resource, signal\n"
            "for limit in (resource.RLIMIT_DATA, resource.RLIMIT_AS, resource.RLIMIT_FSIZE):\n"
            "    assert resource.getrlimit(limit)[0] != resource.RLIM_INFINITY\n"
            "assert signal.getitimer(signal.ITIMER_REAL)[0] > 0\n"
            "raise ImportError('PDF support is absent')\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
        reason = "this server cannot draw PDFs"

    mcp, _ = served
    captured = _capture_preview_original(vault, "document.pdf", original)
    result = _call(mcp, {"kind": "preview", "path": captured.path})
    assert result.structured_content["status"] == "unavailable"
    assert reason.lower() in result.structured_content["reason"].lower()
    assert [block.type for block in result.content] == ["text"]


def test_pdf_preview_does_not_disclose_a_tombstone_or_text_only_release(vault, monkeypatch):
    from test_governance_egress import _external, write_rule, write_scope

    from evermatter import commands
    from evermatter.governance import egress, lifecycle
    from evermatter.governance.principal import request_scope

    captured = _capture_preview_original(vault, "report.pdf", b"%PDF-1.7 invalid contents")
    write_scope(vault, paths="Knowledge Base/Evidence/**")
    write_rule(vault, ceiling=egress.LEVEL_EXCERPT)
    reader = _external()

    def unexpected(*args, **kwargs):
        pytest.fail("a withheld original reached a preview codec")

    monkeypatch.setattr(media_previews, "_decode", unexpected)
    with request_scope(reader), pytest.raises(artifact_recovery.RecoveryUnavailable) as missing:
        commands.op_read_media(vault, media="preview", path="Knowledge Base/Evidence/missing.pdf")
    with request_scope(reader):
        assert egress.release_level_for(vault, captured.path) == egress.LEVEL_EXCERPT
        for path in (captured.path, captured.sidecar_path):
            with pytest.raises(artifact_recovery.RecoveryUnavailable) as refused:
                commands.op_read_media(vault, media="preview", path=path)
            assert str(refused.value) == str(missing.value)

    write_rule(vault, ceiling=egress.LEVEL_FULL)
    with request_scope(reader):
        assert egress.release_allows_download(vault, captured.path)
    # Only a restricting rule makes a deletion leave its marker, which then outlives the rule.
    write_rule(vault, ceiling=egress.LEVEL_EXCERPT)
    lifecycle.begin_deletion(vault, source_rel=captured.path, trash_rel="Knowledge Base/_trash/report.pdf")
    write_rule(vault, ceiling=egress.LEVEL_FULL)
    assert lifecycle.is_tombstoned(vault, captured.path)
    with request_scope(reader):
        for path in (captured.path, captured.sidecar_path):
            with pytest.raises(artifact_recovery.RecoveryUnavailable) as refused:
                commands.op_read_media(vault, media="preview", path=path)
            assert str(refused.value) == str(missing.value)


@pytest.mark.parametrize("suffix", ["wav", "txt", "docx"])
def test_formats_without_a_preview_name_the_format_and_offer_download(vault, served, suffix):
    mcp, _ = served
    captured = _capture_preview_original(vault, f"attachment.{suffix}", b"Stored attachment")
    result = _call(mcp, {"kind": "preview", "path": captured.path})
    assert result.structured_content["status"] == "unavailable"
    assert suffix in result.structured_content["reason"].lower()
    assert "download_files" in result.structured_content["reason"]
    assert [block.type for block in result.content] == ["text"]


@pytest.mark.parametrize("suffix", ["pdf", "txt"])
def test_preview_does_not_disclose_a_protected_format_to_a_restricted_caller(vault, monkeypatch, suffix):
    from test_shared_original_custody_workflow import _grant, _stream

    from evermatter import commands
    from evermatter.governance.principal import RequestPrincipal, request_scope

    original = b"Stored attachment"
    captured = _capture_preview_original(vault, f"protected.{suffix}", original, protected=True)
    reader = RequestPrincipal("external", surface="mcp", issuer_family="test-issuer")

    def unexpected(*args, **kwargs):
        pytest.fail("a restricted caller reached a preview codec")

    monkeypatch.setattr(media_previews, "_decode", unexpected)
    with request_scope(reader), pytest.raises(artifact_recovery.RecoveryUnavailable) as missing:
        commands.op_read_media(vault, media="preview", path=f"Knowledge Base/Evidence/missing.{suffix}")
    for grant_download in (False, True):
        if grant_download:
            _grant(vault, "01ARZ3NDEKTSV4RRFFQ69G5FD0", captured.path, reader)
        with request_scope(reader):
            if grant_download:
                assert _stream(vault, captured.path, reader) == original
            for path in (captured.path, captured.sidecar_path):
                with pytest.raises(artifact_recovery.RecoveryUnavailable) as refused:
                    commands.op_read_media(vault, media="preview", path=path)
                assert type(refused.value) is type(missing.value)
                assert str(refused.value) == str(missing.value)


@pytest.mark.parametrize("kind", ["image", "video"])
def test_a_worker_persists_one_preview_and_mcp_shows_it_without_decoding(
    vault, served, request, monkeypatch, kind,
):
    from PIL import Image

    mcp, client = served
    filename, original, content_type = (
        ("preview-color-swatch.jpg", _photo(1600, 900, orientation=6, taken="2020:01:01 12:00:00",
                                           comment=b"comment from original"), "image/jpeg")
        if kind == "image" else ("sample.mp4", request.getfixturevalue("codec_video").read_bytes(), "video/mp4")
    )
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "frames,previews")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")

    def unexpected(*args, **kwargs):
        pytest.fail("preview requested extraction, decoding at read time, or alias discovery")

    monkeypatch.setattr(extract, "extract_text", unexpected)
    path = _upload(client, filename, original, content_type)
    store = media_jobs.MediaJobStore(vault)
    assert store.get_by_binary(vault / path) is None
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    claimed = store.claim_next()
    assert claimed is not None and claimed.media_type == media_jobs.PREVIEW_MEDIA_TYPE
    assert worker._process(claimed).state == "complete"
    store.complete(claimed)
    assert store.claim_next() is None

    digest = hashlib.sha256(original).hexdigest()
    jpeg = media_previews.read(vault, path, digest)
    assert jpeg is not None
    assert media_previews.read(vault, path, "0" * 64) is None
    assert (vault / path).read_bytes() == original

    monkeypatch.setattr(media_previews, "_decode", unexpected)
    with monkeypatch.context() as direct_path:
        direct_path.setattr(artifact_recovery, "_resolve", unexpected)
        result = _call(mcp, {"kind": "preview", "path": path})
    alias = _call(mcp, {"kind": "preview", "path": claimed.sidecar_path.relative_to(vault).as_posix()})
    [image] = [item for item in result.content if item.type == "image"]
    assert image.mime_type == "image/jpeg"
    assert base64.b64decode(image.data) == jpeg
    assert alias.structured_content == result.structured_content
    assert alias.content[1].data == image.data
    with Image.open(io.BytesIO(jpeg)) as shown:
        assert max(shown.size) <= 512
        assert not shown.getexif()
        assert "comment" not in shown.info
        if kind == "image":
            assert shown.height > shown.width
    media_processing.reconcile_media(vault, path)
    assert store.claim_next() is None
    assert media_previews.read(vault, path, digest) == jpeg


def test_replaced_and_removed_filing_never_serves_stale_pixels(vault, served, monkeypatch):
    from evermatter import index_sync, state_paths

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    monkeypatch.setattr(extract, "extract_text", lambda *args, **kwargs: extract.ExtractResult(
        text="Original extraction completed.", media_type="image", engine="test",
    ))
    original = _photo(900, 600)
    path = _upload(client, "photo.jpg", original, "image/jpeg")
    media_processing.reconcile_media(vault, path)
    assert _drain(vault) == ["complete", "complete"]
    digest = hashlib.sha256(original).hexdigest()
    preview = media_previews.read(vault, path, digest)
    assert preview is not None

    replacement = _photo(600, 900)
    (vault / path).write_bytes(replacement)
    media_processing.reconcile_media(vault, path)
    result = _call(mcp, {"kind": "preview", "path": path})
    assert result.structured_content["status"] == "unavailable"
    assert [block.type for block in result.content] == ["text"]

    assert _drain(vault) == ["complete", "complete"]
    replacement_digest = hashlib.sha256(replacement).hexdigest()
    index_sync.drop_media_residue(vault, [path])
    assert media_previews.read(vault, path, replacement_digest) not in (None, preview)
    assert media_previews.read(vault, path, digest) is None
    root = state_paths.vault_state_dir(vault) / media_previews.STORE
    [record] = list(root.glob("*/*.json"))
    assert record.stat().st_size <= 64 * 1024

    # Crash after removing the original, before its index fan-out.
    (vault / path).unlink()
    result = _call(mcp, {"kind": "preview", "path": path})
    assert result.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"
    assert all(block.type != "image" for block in result.content)
    assert record.exists()
    media_processing.reconcile_all_media(vault)
    assert not record.exists()


def test_a_grant_to_download_raw_bytes_does_not_release_derived_pixels(vault, served, monkeypatch):
    from test_shared_original_custody_workflow import _grant, _stream

    from evermatter import commands, preserve
    from evermatter.artifact_recovery import RecoveryUnavailable
    from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

    mcp, _client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    monkeypatch.setattr(extract, "extract_text", lambda *args, **kwargs: extract.ExtractResult(
        text="Original extraction completed.", media_type="image", engine="test",
    ))
    original = _photo(900, 600)
    with library_scope():
        captured = preserve.preserve_stream(
            vault, scope="Archive", category="Photos", filename="sample.jpg",
            stream=io.BytesIO(original), raw_protection=True, media_pending=True,
        )
    media_processing.reconcile_media(vault, captured.path)
    assert _drain(vault) == ["complete", "complete"]
    result = _call(mcp, {"kind": "preview", "path": captured.path})
    assert result.structured_content["status"] == "available"

    reader = RequestPrincipal("external", surface="mcp", issuer_family="test-issuer")
    _grant(vault, "01ARZ3NDEKTSV4RRFFQ69G5FD0", captured.path, reader)

    def unexpected_lookup(*args):
        pytest.fail("a caller denied derived pixels reached preview storage")

    monkeypatch.setattr(media_previews, "read", unexpected_lookup)
    with request_scope(reader):
        assert _stream(vault, captured.path, reader) == original
        with pytest.raises(RecoveryUnavailable) as refused:
            commands.op_read_media(vault, media="preview", path=captured.path)
        with pytest.raises(RecoveryUnavailable) as missing:
            commands.op_read_media(vault, media="preview", path="Knowledge Base/Sources/missing.jpg")
    assert str(refused.value) == str(missing.value)


@pytest.mark.parametrize("session", ["unverified-external", "expired-owner"])
def test_a_raw_preview_denial_keeps_the_original_evicted(
    vault, served, selected_store, monkeypatch, session,
):
    from dataclasses import replace

    from test_governance_egress import _verified_external_session
    from test_media_store import _offload

    from evermatter import commands, media_store, originals, preserve
    from evermatter.governance.principal import (
        RequestPrincipal,
        library_scope,
        owner_principal,
        request_scope,
    )

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    original = _photo(900, 600)
    with library_scope():
        captured = preserve.preserve_stream(
            vault, scope="Archive", category="Photos", filename="sample.jpg",
            stream=io.BytesIO(original), raw_protection=True, media_pending=True,
        )
    media_processing.reconcile_media(vault, captured.path)
    assert _drain(vault)
    assert media_previews.read(vault, captured.path, hashlib.sha256(original).hexdigest()) is not None
    path = vault / captured.path
    _offload(vault, path)
    assert media_store.evict(vault, path)
    assert originals.evicted(vault, captured.path)

    reader = RequestPrincipal("external", surface="mcp", issuer_family="test-issuer",
                              authorization_session_id="unverified-session")
    if session == "expired-owner":
        _, context = _verified_external_session()
        owner = owner_principal(surface="mcp")
        reader = replace(owner, issuer_family=context.issuer_family, verified_authorization_session=replace(
            context, principal_id=owner.audience_id, expires_at=1,
        ))
    with request_scope(reader), pytest.raises(artifact_recovery.RecoveryUnavailable):
        commands.op_read_media(vault, media="preview", path=captured.path)

    assert originals.evicted(vault, captured.path)


@pytest.mark.parametrize("drift", [
    "access", "binding", "binding_teardown", "after_pixel_check", "malformed_before_hold", "malformed_during_release",
])
def test_a_live_change_during_lookup_prevents_release(vault, served, monkeypatch, drift):
    from test_access_read_paths import _write_cfg

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    monkeypatch.setattr(extract, "extract_text", lambda *args, **kwargs: extract.ExtractResult(
        text="Original extraction completed.", media_type="image", engine="test",
    ))
    original = _photo(900, 600)
    path = _upload(client, "sample.jpg", original, "image/jpeg")
    reconciled = media_processing.reconcile_media(vault, path)
    assert _drain(vault) == ["complete", "complete"]
    read = media_previews.read

    def rebind_companion():
        sidecar = reconciled.sidecar_path
        content = sidecar.read_text(encoding="utf-8")
        digest = hashlib.sha256(original).hexdigest()
        assert digest in content
        sidecar.write_text(content.replace(digest, "0" * 64), encoding="utf-8")

    def malform_companion():
        reconciled.sidecar_path.write_text("---\ninvalid: !!bool unexpected\n---\n")

    if drift == "malformed_before_hold":
        malform_companion()

    if drift == "after_pixel_check":
        from evermatter import access

        is_excluded = access.refuse_if_excluded

        def change_after_check(root, selected):
            answer = is_excluded(root, selected)
            if selected == path and reading_preview:
                _write_cfg(vault, 'excluded:\n  - "Evidence"\n')
            return answer

        monkeypatch.setattr(access, "refuse_if_excluded", change_after_check)
    elif drift == "binding_teardown":
        hold_original = media_store.hold_original

        @contextmanager
        def rebind_on_close(*args, **kwargs):
            with hold_original(*args, **kwargs) as held:
                yield held
            rebind_companion()

        monkeypatch.setattr(media_store, "hold_original", rebind_on_close)
    reading_preview = False

    def drift_during_lookup(*args):
        nonlocal reading_preview
        jpeg = read(*args)
        assert jpeg is not None
        reading_preview = True
        if drift == "access":
            _write_cfg(vault, 'excluded:\n  - "Evidence"\n')
        elif drift == "binding":
            rebind_companion()
        elif drift == "malformed_during_release":
            malform_companion()
        return jpeg

    monkeypatch.setattr(media_previews, "read", drift_during_lookup)
    result = _call(mcp, {"kind": "preview", "path": path})
    assert result.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"
    assert all(block.type != "image" for block in result.content)


@pytest.mark.parametrize("replacement_during", ["lookup", "teardown", "busy_pin_cleanup"])
def test_pooled_preview_refuses_a_resident_replacement(vault, served, tmp_path, monkeypatch, replacement_during):
    from test_shared_originals import _pooled_capture

    mcp, _ = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    captured = _pooled_capture(vault, tmp_path, monkeypatch, "pooled-swatch.jpg", _photo(900, 600))
    path = captured.artifact_path
    assert not (vault / path).exists()
    media_processing.reconcile_media(vault, path)
    assert _drain(vault) == ["complete"]
    assert any(block.type == "image" for block in _call(mcp, {"kind": "preview", "path": path}).content)
    replacement = _photo(600, 900)
    if replacement_during == "lookup":
        read = media_previews.read

        def replace_during_lookup(*args):
            jpeg = read(*args)
            assert jpeg is not None
            (vault / path).write_bytes(replacement)
            return jpeg

        monkeypatch.setattr(media_previews, "read", replace_during_lookup)
    elif replacement_during == "teardown":
        hold_original = media_store.hold_original

        @contextmanager
        def replace_on_close(*args, **kwargs):
            with hold_original(*args, **kwargs) as held:
                yield held
            (vault / path).write_bytes(replacement)

        monkeypatch.setattr(media_store, "hold_original", replace_on_close)
    else:
        require_current = artifact_recovery.require_current
        connect = media_jobs.MediaJobStore._connect
        ledger = media_jobs.MediaJobStore(vault)
        refusing = False

        def replace_before_release(*args, **kwargs):
            nonlocal refusing
            (vault / path).write_bytes(replacement)
            refusing = True
            return require_current(*args, **kwargs)

        def busy_pin_cleanup(*args, **kwargs):
            nonlocal refusing
            if refusing:
                refusing = False
                with closing(sqlite3.connect(ledger.path, timeout=0)) as holder, holder:
                    holder.execute("BEGIN IMMEDIATE")
                    with closing(sqlite3.connect(ledger.path, timeout=0)) as contender, contender:
                        contender.execute("BEGIN IMMEDIATE")
            return connect(*args, **kwargs)

        monkeypatch.setattr(artifact_recovery, "require_current", replace_before_release)
        monkeypatch.setattr(media_jobs.MediaJobStore, "_connect", busy_pin_cleanup)

    result = _call(mcp, {"kind": "preview", "path": path})

    assert all(block.type != "image" for block in result.content)
    assert result.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"


def test_a_hanging_codec_times_out_after_extraction_has_published(vault, served, monkeypatch):
    import subprocess
    import sys

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    monkeypatch.setattr(extract, "extract_text", lambda *args, **kwargs: extract.ExtractResult(
        text="Original extraction completed.", media_type="image", engine="test",
    ))
    path = _upload(client, "preview-timeout-fixture.jpg", _photo(900, 600), "image/jpeg")
    reconciled = media_processing.reconcile_media(vault, path)
    run = subprocess.run
    captured_timeouts = []

    def hang(command, **kwargs):
        assert command[command.index("-m") + 1] == "evermatter.media_preview_child"
        assert kwargs["stdin"].seekable()
        assert "Original extraction completed." in reconciled.sidecar_path.read_text()
        captured_timeouts.append(kwargs["timeout"])
        return run([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)

    assert media_previews.DECODE_SECONDS == 15
    monkeypatch.setattr(media_previews, "DECODE_SECONDS", 0.2)
    monkeypatch.setattr(subprocess, "run", hang)
    assert _drain(vault) == ["complete", "complete"]
    [timeout] = captured_timeouts
    assert 0 < timeout <= 0.2
    result = _call(mcp, {"kind": "preview", "path": path})
    assert result.structured_content["status"] == "unavailable"
    assert [block.type for block in result.content] == ["text"]


def test_enabling_previews_does_not_queue_old_filings_in_a_broad_pass(vault, served, monkeypatch):
    _mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    path = _upload(client, "preview-sweep-fixture.jpg", _photo(900, 600), "image/jpeg")
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    media_processing.reconcile_all_media(vault)
    store = media_jobs.MediaJobStore(vault)
    assert store.get_by_binary(vault / path, media_type=media_jobs.PREVIEW_MEDIA_TYPE) is None


def test_previews_are_a_default_only_where_the_owner_runs_the_server():
    from evermatter import media_engines

    assert media_engines.PREVIEWS in media_engines.deployed_engines({})
    hosted = media_engines.deployed_engines({"EVERMATTER_HOSTED_CELL": "1"})
    assert hosted == media_engines.deployed_engines({}) - {media_engines.PREVIEWS}
    assert media_engines.deployed_engines({"EVERMATTER_HOSTED_CELL": "1", "EVERMATTER_MEDIA_ENGINES": "previews"}) == {"previews"}


def test_inline_debug_keeps_stored_previews_but_admits_no_preview_work(vault, served, monkeypatch):
    from evermatter import media_engines

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    older = _upload(client, "preview-inline-stored-fixture.jpg", _photo(900, 600), "image/jpeg")
    assert _drain(vault) == ["complete"]

    monkeypatch.setenv("EVERMATTER_MEDIA_WORKER_MODE", "inline")
    assert media_engines.status()[media_engines.PREVIEWS] == media_engines.UNAVAILABLE
    fresh = _upload(client, "preview-inline-fresh-fixture.jpg", _photo(600, 900), "image/jpeg")
    assert media_jobs.MediaJobStore(vault).get_by_binary(
        vault / fresh, media_type=media_jobs.PREVIEW_MEDIA_TYPE,
    ) is None
    assert _call(mcp, {"kind": "preview", "path": older}).structured_content["status"] == "available"


def test_busy_preview_retries_by_itself_after_extraction(vault, served, monkeypatch):
    import time
    from types import SimpleNamespace

    from evermatter.cli_ops import OpError
    from evermatter.writer_lease import get_manager

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    extractions = []

    def extract_image(*args, **kwargs):
        extractions.append(1)
        return extract.ExtractResult(text="Original extraction completed.", media_type="image", engine="test")

    monkeypatch.setattr(extract, "extract_text", extract_image)
    path = _upload(client, "preview-busy-fixture.jpg", _photo(900, 600), "image/jpeg")
    store = media_jobs.MediaJobStore(vault)
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    ordinary = store.claim_next()
    assert ordinary is not None and ordinary.do_ocr
    assert worker._process(ordinary).state == "handoff"
    worker._drain_parent_results()
    assert "Original extraction completed." in ordinary.sidecar_path.read_text()
    assert store.get_by_binary(vault / path) is None

    now = time.time()
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(media_jobs, "time", clock)
    first = store.claim_next()
    assert first is not None and first.media_type == media_jobs.PREVIEW_MEDIA_TYPE
    manager = get_manager()
    consistency_guard = manager.consistency_guard

    def contended(root, **kwargs):
        if kwargs.get("operation") == "media_preview_publish":
            raise OpError("MUTATION_BUSY", "a writer holds the vault", details={"status": "retryable"})
        return consistency_guard(root, **kwargs)

    with monkeypatch.context() as busy:
        busy.setattr(manager, "consistency_guard", contended)
        assert worker._process(first).state == "complete"
    store.complete(first)
    pending = store.get(first.id)
    assert pending is not None and pending.attempts == 1 and pending.state == media_jobs.PENDING
    assert store.claim_next() is None
    now += media_jobs.RETRY_FIRST_SECONDS
    second = store.claim_next()
    assert second is not None and second.id == first.id and second.attempts == 2
    assert worker._process(second).state == "complete"
    store.complete(second)
    assert store.claim_next() is None and extractions == [1]
    assert _call(mcp, {"kind": "preview", "path": path}).structured_content["status"] == "available"


def test_eviction_preserves_the_preview_for_a_proved_read(vault, served, selected_store, monkeypatch):
    from test_governance_egress import (
        _external,
        _gov_dir,
        _reset_governance_caches,
        _verified_external_session,
        write_broken_policy,
        write_rule,
        write_scope,
    )
    from test_media_store import _offload

    from evermatter import commands, index_sync, media_store, originals
    from evermatter.governance.principal import request_scope

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "ocr,previews")
    monkeypatch.setattr(extract, "extract_text", lambda *args, **kwargs: extract.ExtractResult(
        text="Original extraction completed.", media_type="image", engine="test",
    ))
    original = _photo(900, 600)
    path = _upload(client, "sample.jpg", original, "image/jpeg")
    media_processing.reconcile_media(vault, path)
    assert _drain(vault)
    digest = hashlib.sha256(original).hexdigest()
    jpeg = media_previews.read(vault, path, digest)
    assert jpeg is not None
    _offload(vault, vault / path)
    assert media_store.evict(vault, vault / path)
    assert originals.evicted(vault, path)
    index_sync.drop_media_residue(vault, [path])
    media_processing.reconcile_all_media(vault)
    assert media_previews.read(vault, path, digest) == jpeg

    write_broken_policy(vault)
    _reset_governance_caches()
    refused = _call(mcp, {"kind": "preview", "path": path})
    assert refused.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"
    assert originals.evicted(vault, path)

    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=5)
    _reset_governance_caches()
    with request_scope(_external()), pytest.raises(artifact_recovery.RecoveryUnavailable):
        commands.op_read_media(vault, media="preview", path=path)
    assert originals.evicted(vault, path)

    write_rule(vault, ceiling=5, extra="kind: org_cap\n")
    _reset_governance_caches()
    session, _ = _verified_external_session()
    with request_scope(session), pytest.raises(artifact_recovery.RecoveryUnavailable):
        commands.op_read_media(vault, media="preview", path=path)
    assert originals.evicted(vault, path)

    (_gov_dir(vault) / "scopes" / "00-semantic.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC2\ntypes: ["source"]\n', encoding="utf-8",
    )
    _reset_governance_caches()
    with request_scope(session), pytest.raises(artifact_recovery.RecoveryUnavailable):
        commands.op_read_media(vault, media="preview", path=path)
    assert originals.evicted(vault, path)

    result = _call(mcp, {"kind": "preview", "path": path})
    [image] = [item for item in result.content if item.type == "image"]
    assert base64.b64decode(image.data) == jpeg


def test_an_empty_policy_keeps_an_unavailable_connector_from_hydrating(
    vault, served, selected_store, tmp_path, monkeypatch,
):
    from test_governance_egress import (
        SCOPE_ID,
        _external,
        _gov_dir,
        _reset_governance_caches,
        write_scope,
    )
    from test_media_store import _offload

    from evermatter import commands, media_store, originals
    from evermatter.governance import connector_boundary, policy
    from evermatter.governance.principal import request_scope

    _mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    path = _upload(client, "sample.jpg", _photo(900, 600), "image/jpeg")
    assert _drain(vault)
    _offload(vault, vault / path)
    assert media_store.evict(vault, vault / path)

    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    config = tmp_path / "connector.json"
    config.write_text(json.dumps({
        "version": 1, "default_denied_scope_ids": [SCOPE_ID], "clients": [],
    }))
    monkeypatch.setenv(connector_boundary.CONFIG_ENV, str(config))
    reader = _external()
    assert connector_boundary.ceiling(vault, reader).denied == {SCOPE_ID}
    [scope] = (_gov_dir(vault) / "scopes").glob("*.yaml")
    scope.unlink()
    _reset_governance_caches()
    assert policy.load(vault).empty
    with pytest.raises(connector_boundary.BoundaryUnavailable):
        connector_boundary.snapshot(vault)

    with request_scope(reader), pytest.raises(artifact_recovery.RecoveryUnavailable):
        commands.op_read_media(vault, media="preview", path=path)
    assert originals.evicted(vault, path)


def test_an_original_path_that_became_a_folder_never_hydrates_descendants(vault, served, selected_store, monkeypatch):
    from evermatter import media_store, originals

    mcp, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    path = _upload(client, "former-photo.jpg", _photo(900, 600), "image/jpeg")
    folder = vault / path
    folder.unlink()
    folder.mkdir()
    child = folder / "nested-photo.jpg"
    child.write_bytes(_photo(600, 900))
    assert media_processing.reconcile_media(vault, child) is not None
    media_store.offload(vault, child)
    assert media_store.evict(vault, child)
    assert originals.evicted(vault, child)

    result = _call(mcp, {"kind": "preview", "path": path})

    assert result.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"
    assert originals.evicted(vault, child)


@pytest.mark.parametrize("removal", ["watcher_event", "deletion_fanout"])
def test_removal_retires_a_preview_when_an_original_becomes_a_directory(
    vault, served, selected_store, monkeypatch, removal,
):
    from evermatter import file_watcher, index_sync

    _, client = served
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    original = _photo(900, 600)
    relative = _upload(client, "directory-replacement.jpg", original, "image/jpeg")
    assert _drain(vault)
    digest = hashlib.sha256(original).hexdigest()
    assert media_previews.read(vault, relative, digest) is not None
    path = vault / relative
    path.unlink()
    path.mkdir()

    if removal == "watcher_event":
        watcher = file_watcher.FileWatcher(vault)
        watcher._record(path, deleted=True)
        watcher._flush()
    else:
        index_sync.delete_after_remove(vault, [relative])

    assert path.is_dir()
    assert media_previews.read(vault, relative, digest) is None


@pytest.mark.parametrize("fault", [None, "missing codec", "damaged", "oversized"])
def test_default_photo_preview_settles_independently_of_the_original(vault, monkeypatch, tmp_path, fault):
    from evermatter import image_view, media_engines

    monkeypatch.delenv(media_engines.ENGINES_ENV, raising=False)
    original = b"damaged image" if fault == "damaged" else _photo(900, 600)
    if fault == "oversized":
        monkeypatch.setattr(image_view, "MAX_ORIGINAL_BYTES", len(original) - 1)
    if fault == "missing codec":
        (tmp_path / "PIL.py").write_text("raise ImportError('codec unavailable')\n", encoding="utf-8")
        monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)

    captured = _capture_preview_original(vault, "photo.jpg", original)
    binary, page = vault / captured.path, vault / captured.sidecar_path
    before = page.read_bytes()
    store = media_jobs.MediaJobStore(vault)
    claim = store.claim_next()
    assert claim is not None and claim.media_type == media_jobs.PREVIEW_MEDIA_TYPE
    media_worker.MediaWorker(vault, execution_mode="process")._process(claim)

    settled = store.get(claim.id)
    assert settled is not None and settled.state == media_jobs.COMPLETED and settled.attempts == 1
    assert (settled.last_error is None) == (fault is None)
    jpeg = media_previews.read(vault, captured.path, claim.preview_sha256)
    assert (jpeg is not None) == (fault is None)
    assert binary.read_bytes() == original and page.read_bytes() == before
    media_processing.reconcile_all_media(vault)
    assert store.claim_next() is None
